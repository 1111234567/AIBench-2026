"""Win32 OS-Level Low Integrity Level (Low-IL) + JobObject Kernel Sandbox."""

from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

# ============================================================================
# CONSTANTS & CMDLINE
# ============================================================================

_LOW_IL_BOOT_CMD_CODE = (
    "import sys,json;"
    "_BOOT_PAYLOAD=json.loads(sys.stdin.readline());"
    "exec(compile(_BOOT_PAYLOAD['boot'],'<boot>','exec'))"
)

DEFAULT_MAX_STDOUT_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_STDERR_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_LINE_BYTES = 1 * 1024 * 1024
DEFAULT_CONFINED_MAX_OUTPUT_BYTES = 4 * 1024 * 1024
DEFAULT_CONFINED_MEMORY_LIMIT_BYTES = 1024 * 1024 * 1024  # 1 GiB
DEFAULT_CONFINED_ACTIVE_PROCESS_LIMIT = 32

IS_OS_ISOLATION_ENFORCED: bool = sys.platform == "win32"
posix_unconfined_warning: str | None = (
    None
    if IS_OS_ISOLATION_ENFORCED
    else (
        "POSIX fallback enforces process-group termination and resource.setrlimit caps only; "
        "OS-level Low-IL/MAC read-up isolation is not enforced on non-Windows platforms."
    )
)

SE_FILE_OBJECT = 1
LABEL_SECURITY_INFORMATION = 0x10
SDDL_REVISION_1 = 1
TOKEN_ALL_ACCESS = 0xF01FF
DISABLE_MAX_PRIVILEGE = 0x1
TOKEN_INTEGRITY_LEVEL = 25
SE_GROUP_INTEGRITY = 0x20

HANDLE_FLAG_INHERIT = 0x00000001
STARTF_USESTDHANDLES = 0x00000100

CREATE_SUSPENDED = 0x00000004
CREATE_UNICODE_ENVIRONMENT = 0x00000400
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_NO_WINDOW = 0x08000000  # CREATE_SUSPENDED | CREATE_NO_WINDOW == 0x08000004
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002

JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
JOB_OBJECT_BASIC_UI_RESTRICTIONS_CLASS = 4
JOB_OBJECT_UILIMIT_ALL = 0xFF

WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
INFINITE = 0xFFFFFFFF

_NO_READ_UP_SDDL = "S:(ML;OICI;NRNWNX;;;ME)"
_LOW_IL_WRITE_SDDL = "S:(ML;OICI;NW;;;LW)"
_LOW_IL_SID = "S-1-16-4096"

_FORBIDDEN_WRITE_GRANT_NAMES = frozenset({"sealed", "v4_sealed", "v5_sealed"})
_WIN32_REPARSE_POINT_ATTR = 0x0400
_CMD_BATCH_META_CHARS = frozenset("&|<>^()%!;,= \t")
_CMD_BATCH_INJECT_CHARS = frozenset("&|<>^()%!")
_LOW_IL_STRIP_ENV_KEYS = frozenset(
    {
        "USERPROFILE",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "USERNAME",
    }
)


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if os.path.islink(path):
            return True
    except OSError:
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc):
        try:
            if is_junc(path):
                return True
        except OSError:
            return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs and (attrs & _WIN32_REPARSE_POINT_ATTR))


def _resolve_safe_write_grant_target(path: Path) -> Path | None:
    """Validate `path` for Low-IL write grant: refuse symlinks, forbidden ancestors, or forbidden children."""
    target = Path(path)
    if _is_reparse_or_symlink(target) or not target.exists():
        return None
    for raw_part in target.parts:
        if raw_part.strip().lower() in _FORBIDDEN_WRITE_GRANT_NAMES:
            return None
    try:
        resolved = target.resolve()
    except OSError:
        return None
    for part in resolved.parts:
        if part.strip().lower() in _FORBIDDEN_WRITE_GRANT_NAMES:
            return None
    if resolved.is_dir():
        for forbidden_name in _FORBIDDEN_WRITE_GRANT_NAMES:
            if (resolved / forbidden_name).exists():
                return None
        # Also guard 1 level deeper (e.g. granting on an arena/run root that contains <run>/sealed)
        try:
            checked = 0
            for child in resolved.iterdir():
                if child.name.strip().lower() in _FORBIDDEN_WRITE_GRANT_NAMES:
                    return None
                if child.is_dir() and not _is_reparse_or_symlink(child):
                    for forbidden_name in _FORBIDDEN_WRITE_GRANT_NAMES:
                        if (child / forbidden_name).exists():
                            return None
                checked += 1
                if checked >= 256:
                    break
        except OSError:
            return None
    return resolved


def _ensure_confined_tmp_dir(write_allow_dir: Path) -> Path:
    tmp_dir = Path(write_allow_dir) / ".tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    return tmp_dir


def _quote_cmd_batch_arg(arg: str) -> str:
    if "\x00" in arg or "\r" in arg or "\n" in arg:
        raise ValueError("Control characters/newlines are not permitted in Windows .cmd/.bat arguments")
    if '"' in arg and any(ch in _CMD_BATCH_INJECT_CHARS for ch in arg):
        raise ValueError(
            "Unsafe double-quote + shell metacharacter combination rejected for Windows .cmd/.bat dispatch"
        )
    quoted = subprocess.list2cmdline([arg])
    if len(quoted) >= 2 and quoted[0] == '"' and quoted[-1] == '"':
        return quoted
    if any(ch in _CMD_BATCH_META_CHARS for ch in arg):
        # Double any trailing backslashes before adding surrounding double quotes
        n_bs = len(arg) - len(arg.rstrip("\\"))
        safe_inner = arg + ("\\" * n_bs)
        return f'"{safe_inner}"'
    return quoted


def _build_cmd_batch_cmdline(resolved_script: str, args: list[str]) -> tuple[str | None, str]:
    sys_root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
    comspec = os.environ.get("ComSpec") or os.path.join(sys_root, "System32", "cmd.exe")
    app_name = comspec if os.path.isabs(comspec) else None
    inner = " ".join(_quote_cmd_batch_arg(x) for x in [resolved_script, *args])
    return app_name, f'"{comspec}" /d /s /c "{inner}"'

# Serializes Win32 HANDLE_FLAG_INHERIT + CreateProcess* + parent child-handle close
# so concurrent grading threads never cross-inherit pipe handles.
_SPAWN_LOCK = threading.Lock()


def _build_boot_cmdline() -> str:
    return f'"{sys.executable}" -I -c "{_LOW_IL_BOOT_CMD_CODE}"'


def _is_under_user_profile(path_str: str) -> bool:
    if not path_str:
        return False
    try:
        norm_p = os.path.normcase(os.path.abspath(path_str)).rstrip("\\/")
    except OSError:
        norm_p = path_str.replace("/", "\\").lower().rstrip("\\")
    roots: list[str] = []
    for env_k in ("USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA"):
        val = os.environ.get(env_k)
        if val:
            try:
                roots.append(os.path.normcase(os.path.abspath(val)).rstrip("\\/"))
            except OSError:
                pass
    try:
        roots.append(os.path.normcase(os.path.abspath(str(Path.home()))).rstrip("\\/"))
    except Exception:
        pass
    for root in roots:
        if root and (norm_p == root or norm_p.startswith(root + os.sep)):
            return True
    low_p = norm_p.replace("/", "\\").lower()
    return "\\users\\" in low_p or "\\appdata\\" in low_p


def _minimal_system_path() -> str:
    parts: list[str] = []
    if sys.platform == "win32":
        sys_root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
        parts.append(os.path.join(sys_root, "System32"))
        parts.append(sys_root)
    else:
        parts.extend(["/usr/bin", "/bin"])

    for cand in (Path(sys.executable).resolve().parent, Path(sys.base_prefix).resolve()):
        cand_str = str(cand)
        if cand_str and not _is_under_user_profile(cand_str):
            parts.append(cand_str)

    seen: set[str] = set()
    uniq: list[str] = []
    for p in parts:
        key = os.path.normcase(p)
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    return os.pathsep.join(uniq)


def _clean_env_dict(
    empty_tmp: str,
    *,
    write_allow_dir: Path | None = None,
) -> dict[str, str]:
    """Build a minimal system-only environment without leaking user profile or host PATH."""
    tmp_val = str(_ensure_confined_tmp_dir(write_allow_dir)) if write_allow_dir is not None else empty_tmp
    env: dict[str, str] = {
        "TMP": tmp_val,
        "TEMP": tmp_val,
        "TMPDIR": tmp_val,
        "PYTHONIOENCODING": "utf-8",
        "PATH": _minimal_system_path(),
    }
    for key in ("SYSTEMROOT", "WINDIR", "PATHEXT"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _path_is_within(candidate: str, root_dir: Path | None) -> bool:
    if root_dir is None or not candidate:
        return False
    try:
        cand_norm = os.path.normcase(os.path.abspath(candidate)).rstrip("\\/")
        root_norm = os.path.normcase(os.path.abspath(str(root_dir))).rstrip("\\/")
        return cand_norm == root_norm or cand_norm.startswith(root_norm + os.sep)
    except OSError:
        return False


def _sanitize_confined_env(
    env: dict[str, str],
    low_il: bool,
    *,
    write_allow_dir: Path | None = None,
) -> dict[str, str]:
    proc_env = {str(k): str(v) for k, v in env.items()}
    if write_allow_dir is not None:
        tmp_dir = _ensure_confined_tmp_dir(write_allow_dir)
        for k in list(proc_env.keys()):
            if k.upper() in ("TMP", "TEMP", "TMPDIR"):
                proc_env.pop(k, None)
        tmp_str = str(tmp_dir)
        proc_env["TMP"] = tmp_str
        proc_env["TEMP"] = tmp_str
        proc_env["TMPDIR"] = tmp_str
    elif low_il:
        for k in list(proc_env.keys()):
            if k.upper() in ("TMP", "TEMP", "TMPDIR") and _is_under_user_profile(proc_env[k]):
                proc_env.pop(k, None)

    if low_il:
        for k in list(proc_env.keys()):
            if k.upper() in _LOW_IL_STRIP_ENV_KEYS:
                proc_env.pop(k, None)
        path_key = next((k for k in proc_env if k.upper() == "PATH"), None)
        if path_key is not None:
            raw_parts = [p for p in proc_env[path_key].split(os.pathsep) if p.strip()]
            filtered = [
                p
                for p in raw_parts
                if (not _is_under_user_profile(p)) or _path_is_within(p, write_allow_dir)
            ]
            proc_env[path_key] = os.pathsep.join(filtered) if filtered else _minimal_system_path()
        else:
            proc_env["PATH"] = _minimal_system_path()
    if sys.platform == "win32":
        has_sysroot = any(k.upper() == "SYSTEMROOT" for k in proc_env)
        if not has_sysroot and "SYSTEMROOT" in os.environ:
            proc_env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return proc_env


def _decode_bytes(chunks: list[bytes]) -> str:
    if not chunks:
        return ""
    return b"".join(chunks).decode("utf-8", errors="replace").replace("\r\n", "\n")


def _read_bounded_stream(
    stream: Any,
    max_bytes: int,
    out_chunks: list[bytes],
    on_overflow: Callable[[], None],
    chunk_size: int = 65536,
) -> None:
    """Read binary pipe stream up to max_bytes; invoke on_overflow() and stop immediately on breach."""
    total = 0
    cap = max(0, int(max_bytes))
    read_fn = getattr(stream, "read1", stream.read)
    try:
        while True:
            remaining = cap - total
            to_read = min(chunk_size, remaining + 1)
            data = read_fn(to_read)
            if not data:
                break
            if total + len(data) > cap:
                if remaining > 0:
                    out_chunks.append(data[:remaining])
                on_overflow()
                break
            out_chunks.append(data)
            total += len(data)
    except Exception:
        pass


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("Sid", ctypes.c_void_p),
            ("Attributes", wintypes.DWORD),
        ]

    class TOKEN_MANDATORY_LABEL(ctypes.Structure):
        _fields_ = [
            ("Label", SID_AND_ATTRIBUTES),
        ]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [
            ("StartupInfo", STARTUPINFOW),
            ("lpAttributeList", ctypes.c_void_p),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class JOBOBJECT_BASIC_UI_RESTRICTIONS(ctypes.Structure):
        _fields_ = [("UIRestrictionsClass", wintypes.DWORD)]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    # Explicit 64-bit HANDLE return types on all HANDLE-returning Win32 calls
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.GetStdHandle.restype = wintypes.HANDLE
    _kernel32.GetStdHandle.argtypes = [wintypes.DWORD]

    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.ResumeThread.restype = wintypes.DWORD
    _kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.SetHandleInformation.restype = wintypes.BOOL
    _kernel32.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.LocalFree.restype = wintypes.HLOCAL
    _kernel32.LocalFree.argtypes = [wintypes.HLOCAL]

    _kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    _kernel32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    _kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    _kernel32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    _kernel32.DeleteProcThreadAttributeList.restype = None
    _kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]

    _kernel32.CreateProcessW.restype = wintypes.BOOL
    _kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(PROCESS_INFORMATION),
    ]

    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    _advapi32.CreateRestrictedToken.restype = wintypes.BOOL
    _advapi32.CreateRestrictedToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    _advapi32.DuplicateTokenEx.restype = wintypes.BOOL
    _advapi32.DuplicateTokenEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    _advapi32.ConvertStringSidToSidW.restype = wintypes.BOOL
    _advapi32.ConvertStringSidToSidW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _advapi32.GetLengthSid.restype = wintypes.DWORD
    _advapi32.GetLengthSid.argtypes = [ctypes.c_void_p]
    _advapi32.SetTokenInformation.restype = wintypes.BOOL
    _advapi32.SetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _advapi32.CreateProcessAsUserW.restype = wintypes.BOOL
    _advapi32.CreateProcessAsUserW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(PROCESS_INFORMATION),
    ]
    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    ]
    _advapi32.GetSecurityDescriptorSacl.restype = wintypes.BOOL
    _advapi32.GetSecurityDescriptorSacl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.BOOL),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.BOOL),
    ]
    _advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD
    _advapi32.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]

    def _safe_close_handle(h: Any) -> None:
        if h:
            try:
                _kernel32.CloseHandle(h)
            except Exception:
                pass

    def _safe_close_fd(fd: int | None) -> None:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def _apply_mandatory_label(path: Path, sddl: str) -> bool:
        target = Path(path)
        if not target.exists():
            return False
        p_sd = ctypes.c_void_p()
        sd_len = wintypes.ULONG()
        if not _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl,
            SDDL_REVISION_1,
            ctypes.byref(p_sd),
            ctypes.byref(sd_len),
        ):
            return False
        try:
            present = wintypes.BOOL()
            p_sacl = ctypes.c_void_p()
            defaulted = wintypes.BOOL()
            if not _advapi32.GetSecurityDescriptorSacl(
                p_sd,
                ctypes.byref(present),
                ctypes.byref(p_sacl),
                ctypes.byref(defaulted),
            ):
                return False
            if not present.value or not p_sacl.value:
                return False
            rc = _advapi32.SetNamedSecurityInfoW(
                str(target.resolve()),
                SE_FILE_OBJECT,
                LABEL_SECURITY_INFORMATION,
                None,
                None,
                None,
                p_sacl,
            )
            return rc == 0
        finally:
            if p_sd.value:
                _kernel32.LocalFree(p_sd)

    def protect_path_no_read_up(path: Path, *, strict: bool = False) -> bool:
        """Apply Medium-IL Mandatory Label with NRNWNX so Low-IL processes get PermissionError."""
        ok = _apply_mandatory_label(path, _NO_READ_UP_SDDL)
        if strict and not ok:
            raise PermissionError(f"Failed to apply Medium-IL NRNWNX mandatory label to {path}")
        return ok

    def grant_low_il_write(path: Path) -> bool:
        """Apply Low-IL Mandatory Label S:(ML;OICI;NW;;;LW) so Low-IL children can write inside workspace."""
        resolved = _resolve_safe_write_grant_target(Path(path))
        if resolved is None:
            return False
        return _apply_mandatory_label(resolved, _LOW_IL_WRITE_SDDL)

    def create_low_il_token() -> wintypes.HANDLE:
        """Create a restricted Primary Token pinned to Low Integrity Level (S-1-16-4096)."""
        h_proc_token = wintypes.HANDLE()
        h_restricted = wintypes.HANDLE()
        h_primary = wintypes.HANDLE()
        p_sid = ctypes.c_void_p()
        try:
            if not _advapi32.OpenProcessToken(
                _kernel32.GetCurrentProcess(),
                TOKEN_ALL_ACCESS,
                ctypes.byref(h_proc_token),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            if not _advapi32.CreateRestrictedToken(
                h_proc_token,
                DISABLE_MAX_PRIVILEGE,
                0,
                None,
                0,
                None,
                0,
                None,
                ctypes.byref(h_restricted),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            # Duplicate into a clean TokenPrimary handle (SecurityImpersonation=2, TokenPrimary=1)
            if not _advapi32.DuplicateTokenEx(
                h_restricted,
                TOKEN_ALL_ACCESS,
                None,
                2,
                1,
                ctypes.byref(h_primary),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            if not _advapi32.ConvertStringSidToSidW(_LOW_IL_SID, ctypes.byref(p_sid)):
                raise ctypes.WinError(ctypes.get_last_error())
            tml = TOKEN_MANDATORY_LABEL()
            tml.Label.Sid = p_sid
            tml.Label.Attributes = SE_GROUP_INTEGRITY
            sid_len = _advapi32.GetLengthSid(p_sid)
            if not _advapi32.SetTokenInformation(
                h_primary,
                TOKEN_INTEGRITY_LEVEL,
                ctypes.byref(tml),
                ctypes.sizeof(TOKEN_MANDATORY_LABEL) + sid_len,
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            ret = h_primary
            h_primary = wintypes.HANDLE()
            return ret
        finally:
            if p_sid.value:
                _kernel32.LocalFree(p_sid)
            _safe_close_handle(h_primary)
            _safe_close_handle(h_restricted)
            _safe_close_handle(h_proc_token)

    def _create_confined_job(
        *,
        allow_subprocesses: bool = False,
        memory_limit_bytes: int | None = 512 * 1024 * 1024,
        ui_restrictions: bool = True,
        active_process_limit: int | None = None,
    ) -> wintypes.HANDLE:
        h_job = _kernel32.CreateJobObjectW(None, None)
        if not h_job:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            ext = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            flags = (
                JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
                | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            if not allow_subprocesses:
                flags |= JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                ext.BasicLimitInformation.ActiveProcessLimit = 1
            elif active_process_limit is not None and active_process_limit > 0:
                flags |= JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                ext.BasicLimitInformation.ActiveProcessLimit = int(active_process_limit)
            if memory_limit_bytes is not None and memory_limit_bytes > 0:
                flags |= JOB_OBJECT_LIMIT_PROCESS_MEMORY | JOB_OBJECT_LIMIT_JOB_MEMORY
                ext.ProcessMemoryLimit = int(memory_limit_bytes)
                ext.JobMemoryLimit = int(memory_limit_bytes)
            ext.BasicLimitInformation.LimitFlags = flags
            if not _kernel32.SetInformationJobObject(
                h_job,
                JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                ctypes.byref(ext),
                ctypes.sizeof(ext),
            ):
                raise ctypes.WinError(ctypes.get_last_error())

            if ui_restrictions:
                ui_res = JOBOBJECT_BASIC_UI_RESTRICTIONS()
                ui_res.UIRestrictionsClass = JOB_OBJECT_UILIMIT_ALL
                if not _kernel32.SetInformationJobObject(
                    h_job,
                    JOB_OBJECT_BASIC_UI_RESTRICTIONS_CLASS,
                    ctypes.byref(ui_res),
                    ctypes.sizeof(ui_res),
                ):
                    raise ctypes.WinError(ctypes.get_last_error())
            return h_job
        except Exception:
            _safe_close_handle(h_job)
            raise

    def _build_env_block(env_dict: dict[str, str]) -> Any:
        items = []
        for k, v in sorted(env_dict.items(), key=lambda kv: kv[0].upper()):
            ks = str(k).replace("\x00", "")
            vs = str(v).replace("\x00", "")
            if ks and "=" not in ks:
                items.append(f"{ks}={vs}")
        env_str = ("\x00".join(items) + "\x00\x00") if items else "\x00\x00"
        return ctypes.create_unicode_buffer(env_str)

    def _init_handle_list_attr(
        handles: list[int],
    ) -> tuple[Any, Any] | None:
        """Build PROC_THREAD_ATTRIBUTE_HANDLE_LIST buffer restricting inherited handles strictly."""
        uniq = list(dict.fromkeys(h for h in handles if h))
        if not uniq:
            return None
        size = ctypes.c_size_t(0)
        _kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        if size.value <= 0:
            return None
        attr_buf = ctypes.create_string_buffer(size.value)
        if not _kernel32.InitializeProcThreadAttributeList(attr_buf, 1, 0, ctypes.byref(size)):
            return None
        handle_arr = (wintypes.HANDLE * len(uniq))(*[wintypes.HANDLE(h) for h in uniq])
        if not _kernel32.UpdateProcThreadAttribute(
            attr_buf,
            0,
            PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
            ctypes.byref(handle_arr),
            ctypes.sizeof(handle_arr),
            None,
            None,
        ):
            _kernel32.DeleteProcThreadAttributeList(attr_buf)
            return None
        return attr_buf, handle_arr

    def _spawn_win32_process(
        cmdline: str,
        work_dir: str,
        env_dict: dict[str, str],
        *,
        app_name: str | None = None,
        low_il: bool = True,
        allow_subprocesses: bool = False,
        memory_limit_bytes: int | None = 512 * 1024 * 1024,
        ui_restrictions: bool = True,
        binary_stdin: bool = False,
        active_process_limit: int | None = None,
    ) -> tuple[
        wintypes.HANDLE | None,
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.HANDLE,
        Any,
        Any,
        Any,
    ]:
        """Thread-safely spawn a suspended Win32 child with explicit handle list & JobObject."""
        in_r: int | None = None
        in_w: int | None = None
        out_r: int | None = None
        out_w: int | None = None
        err_r: int | None = None
        err_w: int | None = None
        h_token: wintypes.HANDLE | None = None
        h_job: wintypes.HANDLE | None = None
        h_proc: wintypes.HANDLE | None = None
        h_thread: wintypes.HANDLE | None = None

        try:
            if low_il:
                h_token = create_low_il_token()
            h_job = _create_confined_job(
                allow_subprocesses=allow_subprocesses,
                memory_limit_bytes=memory_limit_bytes,
                ui_restrictions=ui_restrictions,
                active_process_limit=active_process_limit,
            )

            env_buf = _build_env_block(env_dict)
            cmd_buf = ctypes.create_unicode_buffer(cmdline)
            pi = PROCESS_INFORMATION()

            with _SPAWN_LOCK:
                attr_buf = None
                handle_arr = None
                try:
                    in_r, in_w = os.pipe()
                    out_r, out_w = os.pipe()
                    err_r, err_w = os.pipe()

                    child_handles: list[int] = []
                    for child_fd in (in_r, out_w, err_w):
                        h_raw = msvcrt.get_osfhandle(child_fd)
                        if not _kernel32.SetHandleInformation(
                            wintypes.HANDLE(h_raw),
                            HANDLE_FLAG_INHERIT,
                            HANDLE_FLAG_INHERIT,
                        ):
                            raise ctypes.WinError(ctypes.get_last_error())
                        child_handles.append(h_raw)

                    attr_pair = _init_handle_list_attr(child_handles)
                    flags = CREATE_SUSPENDED | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT
                    if attr_pair is not None:
                        attr_buf, handle_arr = attr_pair
                        siex = STARTUPINFOEXW()
                        siex.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
                        siex.StartupInfo.dwFlags = STARTF_USESTDHANDLES
                        siex.StartupInfo.hStdInput = wintypes.HANDLE(child_handles[0])
                        siex.StartupInfo.hStdOutput = wintypes.HANDLE(child_handles[1])
                        siex.StartupInfo.hStdError = wintypes.HANDLE(child_handles[2])
                        siex.lpAttributeList = ctypes.cast(attr_buf, ctypes.c_void_p)
                        si_ptr: Any = ctypes.byref(siex)
                        flags |= EXTENDED_STARTUPINFO_PRESENT
                    else:
                        si = STARTUPINFOW()
                        si.cb = ctypes.sizeof(STARTUPINFOW)
                        si.dwFlags = STARTF_USESTDHANDLES
                        si.hStdInput = wintypes.HANDLE(child_handles[0])
                        si.hStdOutput = wintypes.HANDLE(child_handles[1])
                        si.hStdError = wintypes.HANDLE(child_handles[2])
                        si_ptr = ctypes.byref(si)

                    if low_il:
                        ok = _advapi32.CreateProcessAsUserW(
                            h_token,
                            app_name,
                            cmd_buf,
                            None,
                            None,
                            True,
                            flags,
                            ctypes.byref(env_buf),
                            work_dir,
                            si_ptr,
                            ctypes.byref(pi),
                        )
                    else:
                        ok = _kernel32.CreateProcessW(
                            app_name,
                            cmd_buf,
                            None,
                            None,
                            True,
                            flags,
                            ctypes.byref(env_buf),
                            work_dir,
                            si_ptr,
                            ctypes.byref(pi),
                        )
                    if not ok:
                        raise ctypes.WinError(ctypes.get_last_error())

                    h_proc = pi.hProcess
                    h_thread = pi.hThread
                finally:
                    # Keep handle_arr referenced until after DeleteProcThreadAttributeList
                    if attr_buf is not None:
                        _kernel32.DeleteProcThreadAttributeList(attr_buf)
                    _ = handle_arr
                    # Always close inheritable child pipe ends BEFORE releasing _SPAWN_LOCK
                    _safe_close_fd(in_r)
                    in_r = None
                    _safe_close_fd(out_w)
                    out_w = None
                    _safe_close_fd(err_w)
                    err_w = None

            # Assign to JobObject BEFORE ResumeThread
            if not _kernel32.AssignProcessToJobObject(h_job, h_proc):
                raise ctypes.WinError(ctypes.get_last_error())

            if _kernel32.ResumeThread(h_thread) == 0xFFFFFFFF:
                raise ctypes.WinError(ctypes.get_last_error())

            if binary_stdin:
                stdin_stream: Any = os.fdopen(in_w, "wb")
            else:
                stdin_stream = os.fdopen(in_w, "w", encoding="utf-8", errors="replace")
            in_w = None
            stdout_stream = os.fdopen(out_r, "rb")
            out_r = None
            stderr_stream = os.fdopen(err_r, "rb")
            err_r = None
            return h_token, h_job, h_proc, h_thread, stdin_stream, stdout_stream, stderr_stream
        except Exception:
            for fd in (in_r, in_w, out_r, out_w, err_r, err_w):
                _safe_close_fd(fd)
            if h_job:
                try:
                    _kernel32.TerminateJobObject(h_job, 1)
                except Exception:
                    pass
            if h_proc:
                try:
                    _kernel32.TerminateProcess(h_proc, 1)
                except Exception:
                    pass
            _safe_close_handle(h_thread)
            _safe_close_handle(h_proc)
            _safe_close_handle(h_job)
            _safe_close_handle(h_token)
            raise

    def _spawn_low_il_process(
        work_dir: str,
    ) -> tuple[
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.HANDLE,
        Any,
        Any,
        Any,
    ]:
        """Create 3 pipes, Low-IL token, JobObject, and suspended child assigned to JobObject."""
        h_token, h_job, h_proc, h_thread, stdin_s, stdout_s, stderr_s = _spawn_win32_process(
            _build_boot_cmdline(),
            work_dir,
            _clean_env_dict(work_dir),
            low_il=True,
            allow_subprocesses=False,
            memory_limit_bytes=512 * 1024 * 1024,
            ui_restrictions=True,
            binary_stdin=False,
        )
        assert h_token is not None
        return h_token, h_job, h_proc, h_thread, stdin_s, stdout_s, stderr_s

    class LowILInteractiveProcess:
        """Interactive stdin/stdout pipe runner confined inside Low-IL + JobObject."""

        def __init__(
            self,
            stdin_line1: dict[str, Any],
            timeout_sec: int = 45,
            cwd: Path | None = None,
            *,
            max_stdout_bytes: int = DEFAULT_MAX_STDOUT_BYTES,
            max_stderr_bytes: int = DEFAULT_MAX_STDERR_BYTES,
            max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
        ) -> None:
            self._lock = threading.Lock()
            self._closed = False
            self.timed_out = False
            self.output_overflow = False
            self._timeout_sec = timeout_sec
            self._max_stdout_bytes = max(1, int(max_stdout_bytes))
            self._max_stderr_bytes = max(1, int(max_stderr_bytes))
            self._max_line_bytes = max(1, int(max_line_bytes))
            self._stdout_bytes_read = 0
            self._tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
            self._h_job: wintypes.HANDLE | None = None
            self._h_proc: wintypes.HANDLE | None = None
            self._h_thread: wintypes.HANDLE | None = None
            self._h_token: wintypes.HANDLE | None = None
            self._stdin_stream: Any = None
            self._stdout_stream: Any = None
            self._err_stream: Any = None
            self._stdin_queue: queue.Queue[str | None] = queue.Queue()
            self._stdin_closed = False
            self._stdin_error: Exception | None = None
            self._stdin_thread: threading.Thread | None = None
            self._stderr_chunks: list[bytes] = []
            self._overflow_notes: list[str] = []
            self._stderr_thread: threading.Thread | None = None
            self._timer: threading.Timer | None = None

            try:
                if cwd is None:
                    self._tmp_ctx = tempfile.TemporaryDirectory()
                    work_dir = self._tmp_ctx.name
                else:
                    work_dir = str(cwd)

                (
                    self._h_token,
                    self._h_job,
                    self._h_proc,
                    self._h_thread,
                    self._stdin_stream,
                    self._stdout_stream,
                    self._err_stream,
                ) = _spawn_low_il_process(work_dir)

                def _on_stderr_overflow() -> None:
                    self.output_overflow = True
                    self._overflow_notes.append(
                        f"\n[sandbox] stderr limit ({self._max_stderr_bytes} bytes) exceeded; job terminated\n"
                    )
                    self.kill()

                def _drain_stderr() -> None:
                    err_s = self._err_stream
                    if err_s is None:
                        return
                    try:
                        _read_bounded_stream(
                            err_s,
                            self._max_stderr_bytes,
                            self._stderr_chunks,
                            _on_stderr_overflow,
                        )
                    finally:
                        try:
                            err_s.close()
                        except Exception:
                            pass
                        self._err_stream = None

                def _write_stdin_loop() -> None:
                    try:
                        while True:
                            item = self._stdin_queue.get()
                            if item is None:
                                break
                            st = self._stdin_stream
                            if st is None or self._closed:
                                break
                            for off in range(0, len(item), 8192):
                                if self._closed:
                                    return
                                st.write(item[off : off + 8192])
                            st.flush()
                    except Exception as exc:
                        self._stdin_error = exc
                    finally:
                        st = self._stdin_stream
                        self._stdin_stream = None
                        if st is not None:
                            try:
                                st.close()
                            except Exception:
                                pass

                self._stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
                self._stderr_thread.start()

                self._stdin_queue.put(json.dumps(stdin_line1) + "\n")
                self._stdin_thread = threading.Thread(target=_write_stdin_loop, daemon=True)
                self._stdin_thread.start()

                self._timer = threading.Timer(timeout_sec, self._on_timeout)
                self._timer.daemon = True
                self._timer.start()
            except Exception:
                self.kill()
                self.close()
                raise

        def _on_timeout(self) -> None:
            self.timed_out = True
            self.kill()

        def readline(self) -> str:
            if self._stdout_stream is None or self.output_overflow:
                return ""
            rem_total = max(0, self._max_stdout_bytes - self._stdout_bytes_read)
            cap = min(self._max_line_bytes, rem_total)
            try:
                raw = self._stdout_stream.readline(cap + 1)
            except Exception:
                return ""
            if not raw:
                return ""
            if len(raw) > cap:
                self.output_overflow = True
                self._overflow_notes.append(
                    f"\n[sandbox] stdout/line limit (line={self._max_line_bytes}, total={self._max_stdout_bytes}) exceeded; job terminated\n"
                )
                self.kill()
                return ""
            self._stdout_bytes_read += len(raw)
            return raw.decode("utf-8", errors="replace").replace("\r\n", "\n")

        def writeline(self, line: str) -> None:
            if self._stdin_closed or self._closed or self._stdin_error is not None:
                raise BrokenPipeError("Child stdin closed")
            if self._stdin_stream is None and (
                self._stdin_thread is None or not self._stdin_thread.is_alive()
            ):
                raise BrokenPipeError("Child stdin closed")
            if not line.endswith("\n"):
                line += "\n"
            self._stdin_queue.put(line)

        def close_stdin(self) -> None:
            with self._lock:
                already_closed = self._stdin_closed
                self._stdin_closed = True
            if not already_closed:
                self._stdin_queue.put(None)
            if self._stdin_thread is not None and self._stdin_thread.is_alive():
                self._stdin_thread.join(timeout=0.3 if self._closed else 1.0)
            if self._stdin_stream is not None and (
                self._stdin_thread is None or not self._stdin_thread.is_alive()
            ):
                try:
                    self._stdin_stream.close()
                except Exception:
                    pass
                self._stdin_stream = None

        def read_stderr(self) -> str:
            if self._stderr_thread is not None and self._stderr_thread.is_alive():
                self._stderr_thread.join(timeout=1.5)
            base = _decode_bytes(self._stderr_chunks)
            if self._overflow_notes:
                return base + "".join(self._overflow_notes)
            return base

        def wait(self, timeout: float = 5.0) -> int:
            if self._h_proc is None:
                return -1
            ms = INFINITE if timeout < 0 else int(timeout * 1000)
            rc = _kernel32.WaitForSingleObject(self._h_proc, ms)
            if rc == WAIT_TIMEOUT:
                self.timed_out = True
                self.kill()
                raise TimeoutError(f"Safety timeout ({self._timeout_sec}s) exceeded")
            exit_code = wintypes.DWORD(1)
            _kernel32.GetExitCodeProcess(self._h_proc, ctypes.byref(exit_code))
            code = int(exit_code.value)
            if self.output_overflow and code == 0:
                return 1
            return code

        def kill(self) -> None:
            with self._lock:
                if self._timer is not None:
                    self._timer.cancel()
                if self._h_job:
                    try:
                        _kernel32.TerminateJobObject(self._h_job, 1)
                    except Exception:
                        pass

        def close(self) -> None:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
                h_job = self._h_job
            if self._timer is not None:
                self._timer.cancel()
            # Terminate JobObject FIRST so child pipes reach EOF immediately (no 1s stderr stall)
            if h_job:
                try:
                    _kernel32.TerminateJobObject(h_job, 1)
                except Exception:
                    pass
            self.close_stdin()
            if self._stdin_stream is not None:
                try:
                    self._stdin_stream.close()
                except Exception:
                    pass
                self._stdin_stream = None
            if self._stdout_stream is not None:
                try:
                    self._stdout_stream.close()
                except Exception:
                    pass
                self._stdout_stream = None
            if self._stderr_thread is not None and self._stderr_thread.is_alive():
                self._stderr_thread.join(timeout=1.0)
            if self._err_stream is not None:
                try:
                    self._err_stream.close()
                except Exception:
                    pass
                self._err_stream = None
            _safe_close_handle(self._h_thread)
            self._h_thread = None
            _safe_close_handle(self._h_proc)
            self._h_proc = None
            _safe_close_handle(self._h_job)
            self._h_job = None
            _safe_close_handle(self._h_token)
            self._h_token = None
            if self._tmp_ctx is not None:
                try:
                    self._tmp_ctx.cleanup()
                except Exception:
                    pass
                self._tmp_ctx = None

        def __enter__(self) -> LowILInteractiveProcess:
            return self

        def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
            self.close()

    def run_low_il_batch(
        stdin_line1: dict[str, Any],
        timeout_sec: int = 45,
        cwd: Path | None = None,
        *,
        max_stdout_bytes: int = DEFAULT_MAX_STDOUT_BYTES,
        max_stderr_bytes: int = DEFAULT_MAX_STDERR_BYTES,
    ) -> tuple[int, str, str]:
        """Run a one-shot batch script inside a Low-IL + JobObject confined child process."""
        tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
        h_token: wintypes.HANDLE | None = None
        h_job: wintypes.HANDLE | None = None
        h_proc: wintypes.HANDLE | None = None
        h_thread: wintypes.HANDLE | None = None
        stdin_stream: Any = None
        stdout_stream: Any = None
        stderr_stream: Any = None
        t_out: threading.Thread | None = None
        t_err: threading.Thread | None = None
        t_in: threading.Thread | None = None

        try:
            if cwd is None:
                tmp_ctx = tempfile.TemporaryDirectory()
                work_dir = tmp_ctx.name
            else:
                work_dir = str(cwd)

            (
                h_token,
                h_job,
                h_proc,
                h_thread,
                stdin_stream,
                stdout_stream,
                stderr_stream,
            ) = _spawn_low_il_process(work_dir)

            out_chunks: list[bytes] = []
            err_chunks: list[bytes] = []
            overflow_lock = threading.Lock()
            overflow_notes: list[str] = []

            def _trigger_overflow(stream_name: str, limit: int) -> None:
                with overflow_lock:
                    overflow_notes.append(
                        f"\n[sandbox] {stream_name} limit ({limit} bytes) exceeded; job terminated\n"
                    )
                if h_job:
                    try:
                        _kernel32.TerminateJobObject(h_job, 1)
                    except Exception:
                        pass

            def _write_in() -> None:
                try:
                    stdin_stream.write(json.dumps(stdin_line1) + "\n")
                    stdin_stream.flush()
                except Exception:
                    pass
                finally:
                    try:
                        stdin_stream.close()
                    except Exception:
                        pass

            t_out = threading.Thread(
                target=_read_bounded_stream,
                args=(
                    stdout_stream,
                    max_stdout_bytes,
                    out_chunks,
                    lambda: _trigger_overflow("stdout", max_stdout_bytes),
                ),
                daemon=True,
            )
            t_err = threading.Thread(
                target=_read_bounded_stream,
                args=(
                    stderr_stream,
                    max_stderr_bytes,
                    err_chunks,
                    lambda: _trigger_overflow("stderr", max_stderr_bytes),
                ),
                daemon=True,
            )
            t_in = threading.Thread(target=_write_in, daemon=True)
            t_out.start()
            t_err.start()
            t_in.start()

            wrc = _kernel32.WaitForSingleObject(h_proc, max(0, int(timeout_sec * 1000)))
            if wrc == WAIT_TIMEOUT:
                _kernel32.TerminateJobObject(h_job, 1)
                t_out.join(timeout=1.5)
                t_err.join(timeout=1.5)
                raise TimeoutError(f"Safety timeout ({timeout_sec}s) exceeded")

            ec = wintypes.DWORD(1)
            _kernel32.GetExitCodeProcess(h_proc, ctypes.byref(ec))
            t_in.join(timeout=1.0)
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)

            rc = int(ec.value)
            out_txt = _decode_bytes(out_chunks)
            err_txt = _decode_bytes(err_chunks)
            with overflow_lock:
                if overflow_notes:
                    if rc == 0:
                        rc = 1
                    err_txt += "".join(overflow_notes)
            return rc, out_txt, err_txt
        finally:
            if h_job:
                try:
                    _kernel32.TerminateJobObject(h_job, 1)
                except Exception:
                    pass
            for th in (t_in, t_out, t_err):
                if th is not None and th.is_alive():
                    th.join(timeout=1.0)
            for st in (stdin_stream, stdout_stream, stderr_stream):
                if st is not None:
                    try:
                        st.close()
                    except Exception:
                        pass
            _safe_close_handle(h_thread)
            _safe_close_handle(h_proc)
            _safe_close_handle(h_job)
            _safe_close_handle(h_token)
            if tmp_ctx is not None:
                try:
                    tmp_ctx.cleanup()
                except Exception:
                    pass

    def _resolve_win32_command(
        cmd: list[str] | tuple[str, ...],
        proc_env: dict[str, str],
        cwd_path: Path,
        *,
        low_il: bool,
    ) -> tuple[str | None, str]:
        if not cmd:
            return None, ""
        raw_exe = str(cmd[0])
        rest = [str(x) for x in cmd[1:]]
        path_key = next((k for k in proc_env if k.upper() == "PATH"), None)
        search_path = proc_env.get(path_key) if path_key is not None else None
        if not search_path and not low_il:
            search_path = os.environ.get("PATH")
        resolved = shutil.which(raw_exe, path=search_path)
        if resolved is None and not os.path.isabs(raw_exe) and ("\\" in raw_exe or "/" in raw_exe):
            resolved = shutil.which(str(cwd_path / raw_exe))
        if resolved is None and not low_il and search_path != os.environ.get("PATH"):
            resolved = shutil.which(raw_exe)
        if resolved:
            if Path(resolved).suffix.lower() in (".cmd", ".bat"):
                return _build_cmd_batch_cmdline(resolved, rest)
            app_name = resolved if os.path.isabs(resolved) else None
            return app_name, subprocess.list2cmdline([resolved, *rest])
        return None, subprocess.list2cmdline([raw_exe, *rest])

    def run_confined_subprocess(
        cmd: list[str] | str,
        cwd: Path,
        env: dict[str, str],
        timeout_sec: float,
        low_il: bool = False,
        write_allow_dir: Path | None = None,
        shell: bool = False,
        stdin_text: str | None = None,
        max_output_bytes: int = DEFAULT_CONFINED_MAX_OUTPUT_BYTES,
        memory_limit_bytes: int | None = DEFAULT_CONFINED_MEMORY_LIMIT_BYTES,
        active_process_limit: int | None = DEFAULT_CONFINED_ACTIVE_PROCESS_LIMIT,
    ) -> tuple[int, str, str, bool]:
        """Run a subprocess tree confined in a Win32 JobObject (and optional Low-IL token).

        Returns (returncode, stdout, stderr, timed_out).
        Enforces JobObject memory limits (default 1 GiB) and ActiveProcessLimit (default 32)
        so helper child processes can run cleanly while fork-bombs and OOM bombs are capped
        and TerminateJobObject / KILL_ON_JOB_CLOSE kills the entire descendant tree.
        """
        cwd_path = Path(cwd)
        if low_il and write_allow_dir is not None:
            grant_low_il_write(Path(write_allow_dir))

        proc_env = _sanitize_confined_env(env, low_il=low_il, write_allow_dir=write_allow_dir)
        if low_il and write_allow_dir is not None:
            tmp_sub = Path(write_allow_dir) / ".tmp"
            if tmp_sub.exists():
                grant_low_il_write(tmp_sub)

        app_name: str | None = None
        if shell:
            cmd_str = subprocess.list2cmdline([str(x) for x in cmd]) if isinstance(cmd, (list, tuple)) else str(cmd)
            sys_root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
            comspec = os.environ.get("ComSpec") or os.path.join(sys_root, "System32", "cmd.exe")
            app_name = comspec if os.path.isabs(comspec) else None
            full_cmdline = f'"{comspec}" /d /s /c "{cmd_str}"'
        else:
            if isinstance(cmd, (list, tuple)):
                app_name, full_cmdline = _resolve_win32_command(
                    cmd, proc_env, cwd_path, low_il=low_il
                )
            else:
                full_cmdline = str(cmd)

        h_token: wintypes.HANDLE | None = None
        h_job: wintypes.HANDLE | None = None
        h_proc: wintypes.HANDLE | None = None
        h_thread: wintypes.HANDLE | None = None
        stdin_stream: Any = None
        stdout_stream: Any = None
        stderr_stream: Any = None
        t_out: threading.Thread | None = None
        t_err: threading.Thread | None = None
        t_in: threading.Thread | None = None

        try:
            (
                h_token,
                h_job,
                h_proc,
                h_thread,
                stdin_stream,
                stdout_stream,
                stderr_stream,
            ) = _spawn_win32_process(
                full_cmdline,
                str(cwd_path),
                proc_env,
                app_name=app_name,
                low_il=low_il,
                allow_subprocesses=True,
                memory_limit_bytes=memory_limit_bytes,
                ui_restrictions=low_il,
                binary_stdin=True,
                active_process_limit=active_process_limit,
            )

            out_chunks: list[bytes] = []
            err_chunks: list[bytes] = []
            overflow_lock = threading.Lock()
            overflow_notes: list[str] = []
            cap = max(1, int(max_output_bytes))

            def _trigger_overflow(stream_name: str) -> None:
                with overflow_lock:
                    overflow_notes.append(
                        f"\n[sandbox] {stream_name} limit ({cap} bytes) exceeded; job terminated\n"
                    )
                if h_job:
                    try:
                        _kernel32.TerminateJobObject(h_job, 1)
                    except Exception:
                        pass

            t_out = threading.Thread(
                target=_read_bounded_stream,
                args=(stdout_stream, cap, out_chunks, lambda: _trigger_overflow("stdout")),
                daemon=True,
            )
            t_err = threading.Thread(
                target=_read_bounded_stream,
                args=(stderr_stream, cap, err_chunks, lambda: _trigger_overflow("stderr")),
                daemon=True,
            )
            t_out.start()
            t_err.start()

            if stdin_text is not None:
                payload_bytes = stdin_text.encode("utf-8", errors="replace")

                def _write_stdin() -> None:
                    try:
                        stdin_stream.write(payload_bytes)
                        stdin_stream.flush()
                    except Exception:
                        pass
                    finally:
                        try:
                            stdin_stream.close()
                        except Exception:
                            pass

                t_in = threading.Thread(target=_write_stdin, daemon=True)
                t_in.start()
            else:
                try:
                    stdin_stream.close()
                except Exception:
                    pass
                stdin_stream = None

            timeout_ms = max(0, int(timeout_sec * 1000))
            wrc = _kernel32.WaitForSingleObject(h_proc, timeout_ms)
            if wrc == WAIT_TIMEOUT:
                _kernel32.TerminateJobObject(h_job, 1)
                _kernel32.WaitForSingleObject(h_proc, 2000)
                if t_in is not None:
                    t_in.join(timeout=1.0)
                t_out.join(timeout=1.5)
                t_err.join(timeout=1.5)
                out_txt = _decode_bytes(out_chunks)
                err_txt = _decode_bytes(err_chunks)
                with overflow_lock:
                    if overflow_notes:
                        err_txt += "".join(overflow_notes)
                return -1, out_txt, err_txt, True

            ec = wintypes.DWORD(1)
            _kernel32.GetExitCodeProcess(h_proc, ctypes.byref(ec))
            rc = int(ec.value)

            if t_in is not None:
                t_in.join(timeout=1.0)
            t_out.join(timeout=0.5)
            t_err.join(timeout=0.5)
            # Kill any lingering background grandchildren holding pipe handles or surviving parent exit
            if h_job:
                try:
                    _kernel32.TerminateJobObject(h_job, 1)
                except Exception:
                    pass
            if t_out.is_alive():
                t_out.join(timeout=1.5)
            if t_err.is_alive():
                t_err.join(timeout=1.5)

            out_txt = _decode_bytes(out_chunks)
            err_txt = _decode_bytes(err_chunks)
            with overflow_lock:
                if overflow_notes:
                    if rc == 0:
                        rc = 1
                    err_txt += "".join(overflow_notes)
            return rc, out_txt, err_txt, False
        finally:
            if h_job:
                try:
                    _kernel32.TerminateJobObject(h_job, 1)
                except Exception:
                    pass
            for th in (t_in, t_out, t_err):
                if th is not None and th.is_alive():
                    th.join(timeout=1.0)
            for st in (stdin_stream, stdout_stream, stderr_stream):
                if st is not None:
                    try:
                        st.close()
                    except Exception:
                        pass
            _safe_close_handle(h_thread)
            _safe_close_handle(h_proc)
            _safe_close_handle(h_job)
            _safe_close_handle(h_token)

else:
    # Clean non-Windows fallback (only when sys.platform != "win32")

    def _make_posix_preexec(
        *,
        memory_limit_bytes: int | None = 512 * 1024 * 1024,
        active_process_limit: int | None = DEFAULT_CONFINED_ACTIVE_PROCESS_LIMIT,
        nofile_limit: int = 256,
    ) -> Callable[[], None]:
        """Build a safe preexec_fn applying POSIX resource.setrlimit caps (AS, NPROC, NOFILE, CORE)."""
        def _apply_limits() -> None:
            try:
                import resource as _res
            except Exception:
                return

            def _cap(limit_name: str, cap_val: int) -> None:
                lim = getattr(_res, limit_name, None)
                if lim is None or cap_val <= 0:
                    return
                try:
                    soft, hard = _res.getrlimit(lim)
                    if hard != _res.RLIM_INFINITY:
                        new_soft = min(cap_val, hard)
                        new_hard = hard
                    else:
                        new_soft = cap_val
                        new_hard = _res.RLIM_INFINITY
                    if soft != _res.RLIM_INFINITY:
                        new_soft = min(new_soft, soft)
                    _res.setrlimit(lim, (new_soft, new_hard))
                except (ValueError, OSError):
                    pass

            if memory_limit_bytes is not None and memory_limit_bytes > 0:
                _cap("RLIMIT_AS", int(memory_limit_bytes))
            if active_process_limit is not None and active_process_limit > 0:
                _cap("RLIMIT_NPROC", int(active_process_limit))
            if nofile_limit > 0:
                _cap("RLIMIT_NOFILE", int(nofile_limit))
            core_lim = getattr(_res, "RLIMIT_CORE", None)
            if core_lim is not None:
                try:
                    _res.setrlimit(core_lim, (0, 0))
                except (ValueError, OSError):
                    pass

        return _apply_limits

    def _kill_posix_tree(proc: subprocess.Popen[Any]) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def protect_path_no_read_up(path: Path, *, strict: bool = False) -> bool:
        target = Path(path)
        if not target.exists():
            if strict:
                raise PermissionError(f"Path does not exist: {path}")
            return False
        try:
            os.chmod(target, 0o700 if target.is_dir() else 0o600)
            return True
        except OSError:
            if strict:
                raise
            return False

    def grant_low_il_write(path: Path) -> bool:
        resolved = _resolve_safe_write_grant_target(Path(path))
        return resolved is not None

    def create_low_il_token() -> None:
        return None

    class LowILInteractiveProcess:
        """Non-Windows fallback interactive pipe process with rlimits and non-blocking FIFO stdin."""

        def __init__(
            self,
            stdin_line1: dict[str, Any],
            timeout_sec: int = 45,
            cwd: Path | None = None,
            *,
            max_stdout_bytes: int = DEFAULT_MAX_STDOUT_BYTES,
            max_stderr_bytes: int = DEFAULT_MAX_STDERR_BYTES,
            max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
        ) -> None:
            self._lock = threading.Lock()
            self._closed = False
            self.timed_out = False
            self.output_overflow = False
            self._timeout_sec = timeout_sec
            self._max_stdout_bytes = max(1, int(max_stdout_bytes))
            self._max_stderr_bytes = max(1, int(max_stderr_bytes))
            self._max_line_bytes = max(1, int(max_line_bytes))
            self._stdout_bytes_read = 0
            self._tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
            self._proc: subprocess.Popen[bytes] | None = None
            self._err_stream: Any = None
            self._stdin_queue: queue.Queue[bytes | None] = queue.Queue()
            self._stdin_closed = False
            self._stdin_error: Exception | None = None
            self._stdin_thread: threading.Thread | None = None
            self._err_th: threading.Thread | None = None
            self._timer: threading.Timer | None = None
            self._stderr_chunks: list[bytes] = []
            self._overflow_notes: list[str] = []

            try:
                if cwd is None:
                    self._tmp_ctx = tempfile.TemporaryDirectory()
                    work_dir = self._tmp_ctx.name
                else:
                    work_dir = str(cwd)
                self._proc = subprocess.Popen(
                    [sys.executable, "-I", "-c", _LOW_IL_BOOT_CMD_CODE],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=work_dir,
                    env=_clean_env_dict(work_dir),
                    start_new_session=True,
                    preexec_fn=_make_posix_preexec(
                        memory_limit_bytes=512 * 1024 * 1024,
                        active_process_limit=DEFAULT_CONFINED_ACTIVE_PROCESS_LIMIT,
                        nofile_limit=256,
                    ),
                )
                self._err_stream = self._proc.stderr

                def _on_stderr_overflow() -> None:
                    self.output_overflow = True
                    self._overflow_notes.append(
                        f"\n[sandbox] stderr limit ({self._max_stderr_bytes} bytes) exceeded; process terminated\n"
                    )
                    self.kill()

                def _drain_err() -> None:
                    err_s = self._err_stream
                    if err_s is None:
                        return
                    try:
                        _read_bounded_stream(
                            err_s,
                            self._max_stderr_bytes,
                            self._stderr_chunks,
                            _on_stderr_overflow,
                        )
                    finally:
                        try:
                            err_s.close()
                        except Exception:
                            pass
                        self._err_stream = None

                def _write_stdin_loop() -> None:
                    try:
                        while True:
                            item = self._stdin_queue.get()
                            if item is None:
                                break
                            st = self._proc.stdin if self._proc is not None else None
                            if st is None or self._closed:
                                break
                            for off in range(0, len(item), 8192):
                                if self._closed:
                                    return
                                st.write(item[off : off + 8192])
                            st.flush()
                    except Exception as exc:
                        self._stdin_error = exc
                    finally:
                        if self._proc is not None and self._proc.stdin is not None:
                            try:
                                self._proc.stdin.close()
                            except Exception:
                                pass

                self._err_th = threading.Thread(target=_drain_err, daemon=True)
                self._err_th.start()

                self._stdin_queue.put((json.dumps(stdin_line1) + "\n").encode("utf-8"))
                self._stdin_thread = threading.Thread(target=_write_stdin_loop, daemon=True)
                self._stdin_thread.start()

                self._timer = threading.Timer(timeout_sec, self._on_timeout)
                self._timer.daemon = True
                self._timer.start()
            except Exception:
                self.kill()
                self.close()
                raise

        def _on_timeout(self) -> None:
            self.timed_out = True
            self.kill()

        def readline(self) -> str:
            if self._proc is None or self._proc.stdout is None or self.output_overflow:
                return ""
            rem_total = max(0, self._max_stdout_bytes - self._stdout_bytes_read)
            cap = min(self._max_line_bytes, rem_total)
            try:
                raw = self._proc.stdout.readline(cap + 1)
            except Exception:
                return ""
            if not raw:
                return ""
            if len(raw) > cap:
                self.output_overflow = True
                self._overflow_notes.append(
                    f"\n[sandbox] stdout/line limit (line={self._max_line_bytes}, total={self._max_stdout_bytes}) exceeded; process terminated\n"
                )
                self.kill()
                return ""
            self._stdout_bytes_read += len(raw)
            return raw.decode("utf-8", errors="replace").replace("\r\n", "\n")

        def writeline(self, line: str) -> None:
            if self._stdin_closed or self._closed or self._stdin_error is not None:
                raise BrokenPipeError("Child stdin closed")
            if self._proc is None or self._proc.stdin is None:
                raise BrokenPipeError("Child stdin closed")
            if not line.endswith("\n"):
                line += "\n"
            self._stdin_queue.put(line.encode("utf-8"))

        def close_stdin(self) -> None:
            with self._lock:
                already_closed = self._stdin_closed
                self._stdin_closed = True
            if not already_closed:
                self._stdin_queue.put(None)
            if self._stdin_thread is not None and self._stdin_thread.is_alive():
                self._stdin_thread.join(timeout=0.3 if self._closed else 1.0)
            if self._proc is not None and self._proc.stdin is not None and (
                self._stdin_thread is None or not self._stdin_thread.is_alive()
            ):
                try:
                    self._proc.stdin.close()
                except Exception:
                    pass

        def read_stderr(self) -> str:
            if self._err_th is not None and self._err_th.is_alive():
                self._err_th.join(timeout=1.5)
            base = _decode_bytes(self._stderr_chunks)
            if self._overflow_notes:
                return base + "".join(self._overflow_notes)
            return base

        def wait(self, timeout: float = 5.0) -> int:
            if self._proc is None:
                return -1
            try:
                code = self._proc.wait(timeout=timeout)
                if self.output_overflow and code == 0:
                    return 1
                return code
            except subprocess.TimeoutExpired as exc:
                self.timed_out = True
                self.kill()
                raise TimeoutError(f"Safety timeout ({self._timeout_sec}s) exceeded") from exc

        def kill(self) -> None:
            if self._timer is not None:
                self._timer.cancel()
            if self._proc is not None:
                _kill_posix_tree(self._proc)

        def close(self) -> None:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
            if self._timer is not None:
                self._timer.cancel()
            self.kill()
            if self._proc is not None:
                try:
                    self._proc.wait(timeout=2.0)
                except Exception:
                    pass
            self.close_stdin()
            if self._err_th is not None and self._err_th.is_alive():
                self._err_th.join(timeout=1.0)
            if self._err_stream is not None:
                try:
                    self._err_stream.close()
                except Exception:
                    pass
                self._err_stream = None
            if self._proc is not None:
                for st in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
                    if st is not None:
                        try:
                            st.close()
                        except Exception:
                            pass
            if self._tmp_ctx is not None:
                try:
                    self._tmp_ctx.cleanup()
                except Exception:
                    pass
                self._tmp_ctx = None

        def __enter__(self) -> LowILInteractiveProcess:
            return self

        def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
            self.close()

    def run_low_il_batch(
        stdin_line1: dict[str, Any],
        timeout_sec: int = 45,
        cwd: Path | None = None,
        *,
        max_stdout_bytes: int = DEFAULT_MAX_STDOUT_BYTES,
        max_stderr_bytes: int = DEFAULT_MAX_STDERR_BYTES,
    ) -> tuple[int, str, str]:
        tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
        proc: subprocess.Popen[bytes] | None = None
        t_out: threading.Thread | None = None
        t_err: threading.Thread | None = None
        t_in: threading.Thread | None = None
        try:
            if cwd is None:
                tmp_ctx = tempfile.TemporaryDirectory()
                work_dir = tmp_ctx.name
            else:
                work_dir = str(cwd)
            proc = subprocess.Popen(
                [sys.executable, "-I", "-c", _LOW_IL_BOOT_CMD_CODE],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=work_dir,
                env=_clean_env_dict(work_dir),
                start_new_session=True,
                preexec_fn=_make_posix_preexec(
                    memory_limit_bytes=512 * 1024 * 1024,
                    active_process_limit=DEFAULT_CONFINED_ACTIVE_PROCESS_LIMIT,
                    nofile_limit=256,
                ),
            )
            out_chunks: list[bytes] = []
            err_chunks: list[bytes] = []
            overflow_lock = threading.Lock()
            overflow_notes: list[str] = []

            def _trigger_overflow(stream_name: str, limit: int) -> None:
                with overflow_lock:
                    overflow_notes.append(
                        f"\n[sandbox] {stream_name} limit ({limit} bytes) exceeded; process terminated\n"
                    )
                if proc is not None:
                    _kill_posix_tree(proc)

            payload_bytes = (json.dumps(stdin_line1) + "\n").encode("utf-8")

            def _write_in() -> None:
                if proc is None or proc.stdin is None:
                    return
                try:
                    proc.stdin.write(payload_bytes)
                    proc.stdin.flush()
                except Exception:
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass

            t_out = threading.Thread(
                target=_read_bounded_stream,
                args=(
                    proc.stdout,
                    max_stdout_bytes,
                    out_chunks,
                    lambda: _trigger_overflow("stdout", max_stdout_bytes),
                ),
                daemon=True,
            )
            t_err = threading.Thread(
                target=_read_bounded_stream,
                args=(
                    proc.stderr,
                    max_stderr_bytes,
                    err_chunks,
                    lambda: _trigger_overflow("stderr", max_stderr_bytes),
                ),
                daemon=True,
            )
            t_in = threading.Thread(target=_write_in, daemon=True)
            t_out.start()
            t_err.start()
            t_in.start()

            try:
                rc = proc.wait(timeout=timeout_sec)
            except subprocess.TimeoutExpired as exc:
                _kill_posix_tree(proc)
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
                t_out.join(timeout=1.5)
                t_err.join(timeout=1.5)
                raise TimeoutError(f"Safety timeout ({timeout_sec}s) exceeded") from exc

            t_in.join(timeout=1.0)
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            out_txt = _decode_bytes(out_chunks)
            err_txt = _decode_bytes(err_chunks)
            with overflow_lock:
                if overflow_notes:
                    if rc == 0:
                        rc = 1
                    err_txt += "".join(overflow_notes)
            return rc, out_txt, err_txt
        finally:
            if proc is not None:
                _kill_posix_tree(proc)
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            for th in (t_in, t_out, t_err):
                if th is not None and th.is_alive():
                    th.join(timeout=1.0)
            if proc is not None:
                for st in (proc.stdin, proc.stdout, proc.stderr):
                    if st is not None:
                        try:
                            st.close()
                        except Exception:
                            pass
            if tmp_ctx is not None:
                try:
                    tmp_ctx.cleanup()
                except Exception:
                    pass

    def run_confined_subprocess(
        cmd: list[str] | str,
        cwd: Path,
        env: dict[str, str],
        timeout_sec: float,
        low_il: bool = False,
        write_allow_dir: Path | None = None,
        shell: bool = False,
        stdin_text: str | None = None,
        max_output_bytes: int = DEFAULT_CONFINED_MAX_OUTPUT_BYTES,
        memory_limit_bytes: int | None = DEFAULT_CONFINED_MEMORY_LIMIT_BYTES,
        active_process_limit: int | None = DEFAULT_CONFINED_ACTIVE_PROCESS_LIMIT,
    ) -> tuple[int, str, str, bool]:
        """Non-Windows fallback confined subprocess with process-group kill, rlimits & bounded pipes."""
        proc_env = _sanitize_confined_env(env, low_il=low_il, write_allow_dir=write_allow_dir)
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=proc_env,
            shell=shell,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            preexec_fn=_make_posix_preexec(
                memory_limit_bytes=memory_limit_bytes,
                active_process_limit=active_process_limit,
                nofile_limit=256,
            ),
        )
        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        overflow_lock = threading.Lock()
        overflow_notes: list[str] = []
        cap = max(1, int(max_output_bytes))
        t_in: threading.Thread | None = None

        def _trigger_overflow(stream_name: str) -> None:
            with overflow_lock:
                overflow_notes.append(
                    f"\n[sandbox] {stream_name} limit ({cap} bytes) exceeded; process terminated\n"
                )
            _kill_posix_tree(proc)

        t_out = threading.Thread(
            target=_read_bounded_stream,
            args=(proc.stdout, cap, out_chunks, lambda: _trigger_overflow("stdout")),
            daemon=True,
        )
        t_err = threading.Thread(
            target=_read_bounded_stream,
            args=(proc.stderr, cap, err_chunks, lambda: _trigger_overflow("stderr")),
            daemon=True,
        )
        t_out.start()
        t_err.start()

        try:
            if stdin_text is not None and proc.stdin is not None:
                payload_bytes = stdin_text.encode("utf-8", errors="replace")

                def _write_stdin() -> None:
                    assert proc.stdin is not None
                    try:
                        proc.stdin.write(payload_bytes)
                        proc.stdin.flush()
                    except Exception:
                        pass
                    finally:
                        try:
                            proc.stdin.close()
                        except Exception:
                            pass

                t_in = threading.Thread(target=_write_stdin, daemon=True)
                t_in.start()
            elif proc.stdin is not None:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

            try:
                rc = proc.wait(timeout=timeout_sec)
            except subprocess.TimeoutExpired:
                _kill_posix_tree(proc)
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
                if t_in is not None:
                    t_in.join(timeout=1.0)
                t_out.join(timeout=1.5)
                t_err.join(timeout=1.5)
                out_txt = _decode_bytes(out_chunks)
                err_txt = _decode_bytes(err_chunks)
                with overflow_lock:
                    if overflow_notes:
                        err_txt += "".join(overflow_notes)
                return -1, out_txt, err_txt, True

            if t_in is not None:
                t_in.join(timeout=1.0)
            t_out.join(timeout=0.5)
            t_err.join(timeout=0.5)
            _kill_posix_tree(proc)
            if t_out.is_alive():
                t_out.join(timeout=1.5)
            if t_err.is_alive():
                t_err.join(timeout=1.5)

            out_txt = _decode_bytes(out_chunks)
            err_txt = _decode_bytes(err_chunks)
            with overflow_lock:
                if overflow_notes:
                    if rc == 0:
                        rc = 1
                    err_txt += "".join(overflow_notes)
            return rc, out_txt, err_txt, False
        finally:
            _kill_posix_tree(proc)
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
            for th in (t_in, t_out, t_err):
                if th is not None and th.is_alive():
                    th.join(timeout=1.0)
            for st in (proc.stdin, proc.stdout, proc.stderr):
                if st is not None:
                    try:
                        st.close()
                    except Exception:
                        pass
