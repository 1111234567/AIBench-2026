"""Unified, Frame-Walk-Proof Python Sandbox Boot Generator & Isolation Helpers.

Shared by `engine/grader.py`, `engine/cat_bank_stem.py`, and `engine/tasks_debug.py`
to execute untrusted candidate code inside Low-IL + JobObject child processes with:
- A single consistent `sys.addaudithook` policy across all modes (`algo`, `cat`, `debug`).
- Guard registration inside `_install_guard()` compiled in a discarded temporary namespace
  that returns before candidate execution, leaving `_guard` unreachable via `tb_frame.f_back`
  or `gi_frame.f_back` and closing strictly over immutable constants & C builtins.
- Dedicated isolated worker-thread execution (`run_in_isolated_thread`,
  `exec_candidate_isolated`, `import_module_isolated`, `import_and_call_isolated`) compiled
  in a zero-secret namespace holding ZERO references to `_PROTO_OUT`, `_PROTO_IN`,
  `_NONCE_MARKER`, `_INIT_DATA`, `_tm`, `_gc`, or `_guard`.
- Stdlib/builtins module-attribute snapshotting & diffing (`snapshot_stdlib_module_attrs`,
  `diff_stdlib_module_attrs`) so memory-capped tasks detect stashed state on `math`,
  `builtins`, `sys`, or newly added `sys.modules` entries.
"""

from __future__ import annotations

import array as _array_mod
import collections as _collections_mod
import sys
import threading
import types
from collections.abc import Callable, Iterable
from typing import Any

# ============================================================================
# Unified Immutable Audit Policy Constants
# ============================================================================

BLOCKED_EXACT_EVENTS: frozenset[str] = frozenset(
    {
        "builtins.breakpoint",
        "sys._getframe",
        "sys._current_frames",
        "sys._current_exceptions",
        "sys.addaudithook",
        "sys.settrace",
        "sys.setprofile",
        "sys.set_asyncgen_hooks",
        "gc.get_objects",
        "gc.get_referents",
        "gc.get_referrers",
        "gc.set_debug",
        "gc.disable",
        "os.system",
        "os.popen",
        "os.spawn",
        "os.exec",
        "os.startfile",
        "os.posix_spawn",
        "subprocess.Popen",
    }
)

BLOCKED_EVENT_PREFIXES: tuple[str, ...] = (
    "os.",
    "_winapi.",
    "nt.",
    "posix.",
    "msvcrt.",
    "subprocess.",
    "socket.",
    "ctypes.",
    "winreg.",
    "mmap.",
    "urllib.",
    "http.",
    "ftplib.",
    "poplib.",
    "smtplib.",
    "telnetlib.",
    "multiprocessing.",
    "webbrowser.",
    "cpython.",
    "sqlite3.",
    "dbm.",
    "shutil.",
    "tempfile.",
    "signal.",
    "faulthandler.",
    "fcntl.",
    "resource.",
    "pty.",
    "sys.monitoring.",
)

BLOCKED_MODULES: frozenset[str] = frozenset(
    {
        "sqlite3",
        "_sqlite3",
        "dbm",
        "_dbm",
        "_gdbm",
        "_overlapped",
        "_ctypes",
        "ctypes",
        "_winapi",
        "winreg",
        "_socket",
        "socket",
        "_posixsubprocess",
        "fcntl",
        "resource",
        "pty",
        "subprocess",
        "shutil",
        "tempfile",
        "signal",
        "faulthandler",
        "gc",
        "tracemalloc",
        "inspect",
        "mmap",
        "msvcrt",
        "_multiprocessing",
        "multiprocessing",
        "urllib",
        "http",
    }
)

BLOCKED_FILE_TOKENS: tuple[str, ...] = (
    "_sqlite3",
    "sqlite3",
    "_ctypes",
    "_overlapped",
    "_socket",
    "_winapi",
    "_posixsubprocess",
    "_multiprocessing",
    "_dbm",
    "_gdbm",
)

_HARNESS_GC_EVENTS: frozenset[str] = frozenset(
    {
        "gc.get_referents",
        "gc.get_objects",
        "gc.get_referrers",
    }
)

_DEFAULT_EXCLUDED_SNAPSHOT_MODULES: frozenset[str] = frozenset(
    {"cand", "candidate", "__main__"}
)

_MUTABLE_STASH_TYPES: tuple[type, ...] = (
    dict,
    list,
    set,
    bytearray,
    memoryview,
    _array_mod.array,
    _collections_mod.deque,
)


# ============================================================================
# Host-Side Isolated Thread Trampoline (Zero Harness References)
# ============================================================================

_TRAMPOLINE_SOURCE = r'''
_SAFE_EXC_TYPES = (
    PermissionError,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    ZeroDivisionError,
    AttributeError,
    ImportError,
    ModuleNotFoundError,
    RuntimeError,
    OverflowError,
    RecursionError,
    MemoryError,
    AssertionError,
    StopIteration,
    OSError,
    FileNotFoundError,
    LookupError,
    ArithmeticError,
    NameError,
    SyntaxError,
    NotImplementedError,
)


def _sanitize_exc(exc):
    et = type(exc)
    if et is SystemExit:
        code = exc.code
        if isinstance(code, int) and not isinstance(code, bool):
            return SystemExit(code)
        return SystemExit("" if code is None else str(code))
    try:
        msg = str(exc)
    except Exception:
        msg = "<unprintable exception>"
    if et in _SAFE_EXC_TYPES:
        return et(msg)
    return RuntimeError(f"{et.__name__}: {msg}")


def _iso_trampoline(fn, args, kwargs, box):
    try:
        box[1] = fn(*args, **kwargs)
        box[0] = True
    except BaseException as exc:
        box[2] = _sanitize_exc(exc)


def _exec_in_mod(code_obj, mod_dict):
    exec(code_obj, mod_dict)


def _import_mod_fn(module_name):
    return __import__(module_name, fromlist=["*"])


def _import_and_call_fn(module_name, attr_path, args, kwargs):
    obj = __import__(module_name, fromlist=["*"])
    for part in attr_path.split("."):
        obj = getattr(obj, part)
    return obj(*args, **kwargs)
'''


def _build_clean_trampoline() -> tuple[Any, Any, Any, Any]:
    ns: dict[str, Any] = {"__builtins__": __builtins__}
    exec(compile(_TRAMPOLINE_SOURCE, "<aibench_isolated>", "exec"), ns)
    return (
        ns["_iso_trampoline"],
        ns["_exec_in_mod"],
        ns["_import_mod_fn"],
        ns["_import_and_call_fn"],
    )


_HOST_ISO_TRAMPOLINE, _HOST_EXEC_IN_MOD, _HOST_IMPORT_MOD, _HOST_IMPORT_AND_CALL = (
    _build_clean_trampoline()
)


def run_in_isolated_thread(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Execute `fn(*args, **kwargs)` inside a fresh worker thread with an isolated stack."""
    box: list[Any] = [False, None, None]
    th = threading.Thread(
        target=_HOST_ISO_TRAMPOLINE,
        args=(fn, args, kwargs, box),
        daemon=True,
    )
    th.start()
    th.join()
    if not box[0]:
        if box[2] is not None:
            raise box[2]
        raise RuntimeError("Isolated worker thread terminated without returning a value")
    return box[1]


def exec_candidate_isolated(
    code_str: str,
    mod_name: str = "candidate",
    extra_globals: dict[str, Any] | None = None,
) -> types.ModuleType:
    """Compile and execute untrusted candidate Python code in a fresh module on a clean worker thread."""
    mod = types.ModuleType(mod_name)
    mod.__file__ = f"<{mod_name}>"
    if extra_globals:
        mod.__dict__.update(extra_globals)
    code_obj = compile(code_str, mod.__file__, "exec")
    run_in_isolated_thread(_HOST_EXEC_IN_MOD, code_obj, mod.__dict__)
    return mod


def import_module_isolated(module_name: str) -> Any:
    """Import a module on a fresh isolated worker thread so top-level code cannot walk caller frames."""
    return run_in_isolated_thread(_HOST_IMPORT_MOD, module_name)


def import_and_call_isolated(
    module_name: str,
    attr_name: str,
    *args: Any,
    **kwargs: Any,
) -> Any:
    """Import `module_name`, resolve `attr_name`, and invoke it inside an isolated worker thread."""
    return run_in_isolated_thread(_HOST_IMPORT_AND_CALL, module_name, attr_name, args, kwargs)


# ============================================================================
# Stdlib & Builtins Attribute Snapshot / Diff (Anti-Stash for ALGO-C08/C16)
# ============================================================================

def snapshot_stdlib_module_attrs(
    exclude_modules: Iterable[str] = _DEFAULT_EXCLUDED_SNAPSHOT_MODULES,
) -> dict[str, dict[str, int]]:
    """Snapshot attribute name -> object id() maps across loaded `sys.modules` and their classes.

    Used before executing untrusted code so `diff_stdlib_module_attrs(baseline)` detects any
    attributes stashed onto `math`, `builtins`, `sys`, stdlib classes, or fake `sys.modules`.
    """
    excluded = frozenset(exclude_modules)
    snap: dict[str, dict[str, int]] = {}
    for mname, mod in list(sys.modules.items()):
        if not isinstance(mname, str) or mname in excluded:
            continue
        md = getattr(mod, "__dict__", None)
        if not isinstance(md, dict):
            continue
        mod_map: dict[str, int] = {}
        for k, v in list(md.items()):
            if isinstance(k, str):
                mod_map[k] = id(v)
                if isinstance(v, type) and getattr(v, "__module__", None) == mname:
                    cls_key = f"{mname}.{k}"
                    if cls_key not in snap:
                        try:
                            cls_dict = v.__dict__
                            snap[cls_key] = {
                                ck: id(cv)
                                for ck, cv in cls_dict.items()
                                if isinstance(ck, str)
                            }
                        except Exception:
                            pass
        snap[mname] = mod_map
    return snap


def diff_stdlib_module_attrs(
    baseline: dict[str, dict[str, int]],
    exclude_modules: Iterable[str] = _DEFAULT_EXCLUDED_SNAPSHOT_MODULES,
) -> dict[str, dict[str, Any]]:
    """Return `{module_or_class_name: {attr_name: attr_value}}` for attributes added/mutated since `baseline`.

    Detects:
    - Any attribute added or replaced (changed `id()`) on a previously snapshotted module
      (including `math`, `builtins`, `sys`, `collections`, etc.) or stdlib class.
    - Any newly inserted synthetic/non-stdlib module in `sys.modules` (e.g. `sys.modules['x'] = ModuleType(...)`).
    - Mutable container attributes or candidate-defined objects attached to newly imported stdlib modules.
    """
    excluded = frozenset(exclude_modules)
    diffs: dict[str, dict[str, Any]] = {}

    for mname, mod in list(sys.modules.items()):
        if not isinstance(mname, str) or mname in excluded:
            continue
        md = getattr(mod, "__dict__", None)
        if not isinstance(md, dict):
            continue

        if mname in baseline:
            base_map = baseline[mname]
            for k, v in list(md.items()):
                if not isinstance(k, str):
                    continue
                if k in base_map and base_map[k] == id(v):
                    # Also check snapshotted stdlib classes on this module for class-attr stashes
                    if isinstance(v, type):
                        cls_key = f"{mname}.{k}"
                        cls_base = baseline.get(cls_key)
                        if cls_base is not None:
                            try:
                                for ck, cv in v.__dict__.items():
                                    if isinstance(ck, str) and (
                                        ck not in cls_base or cls_base[ck] != id(cv)
                                    ):
                                        diffs.setdefault(cls_key, {})[ck] = cv
                            except Exception:
                                pass
                    continue
                # Skip benign submodule reference binding created by normal stdlib imports
                if (
                    isinstance(v, types.ModuleType)
                    and getattr(v, "__name__", "") == f"{mname}.{k}"
                    and sys.modules.get(f"{mname}.{k}") is v
                ):
                    continue
                diffs.setdefault(mname, {})[k] = v
        else:
            # Newly added module in sys.modules after baseline
            spec = getattr(mod, "__spec__", None)
            is_builtin = mname in sys.builtin_module_names
            origin = getattr(spec, "origin", None) if spec is not None else None
            is_synthetic = (spec is None and not is_builtin) or origin in (None, "")
            for k, v in list(md.items()):
                if not isinstance(k, str):
                    continue
                if is_synthetic:
                    if not (k.startswith("__") and k.endswith("__")):
                        diffs.setdefault(mname, {})[k] = v
                    elif k not in (
                        "__name__",
                        "__doc__",
                        "__package__",
                        "__loader__",
                        "__spec__",
                        "__file__",
                        "__builtins__",
                        "__cached__",
                        "__path__",
                    ):
                        diffs.setdefault(mname, {})[k] = v
                else:
                    # Newly imported real stdlib module: flag candidate-origin objects or non-exported mutable stashes
                    v_mod = getattr(type(v), "__module__", "") or getattr(v, "__module__", "")
                    if v_mod in excluded:
                        diffs.setdefault(mname, {})[k] = v
                    elif isinstance(v, _MUTABLE_STASH_TYPES) and not (
                        k.startswith("__") and k.endswith("__")
                    ):
                        all_exports = md.get("__all__")
                        if not isinstance(all_exports, (list, tuple, set, frozenset)) or k not in all_exports:
                            # Flag newly-attached array/bytearray/memoryview or non-private/large mutable containers
                            if isinstance(v, (_array_mod.array, bytearray, memoryview, _collections_mod.deque)):
                                diffs.setdefault(mname, {})[k] = v
                            elif isinstance(v, (dict, list, set)) and len(v) >= 64:
                                diffs.setdefault(mname, {})[k] = v

    return diffs


# ============================================================================
# Unified Child-Process Isolated Boot Script Generator
# ============================================================================

_GUARD_BUILDER_SOURCE = r'''
def _install_guard(
    _harness_tid,
    _allow_harness_gc,
    _blocked_exact,
    _blocked_prefixes,
    _blocked_modules,
    _blocked_file_tokens,
    _harness_gc_events,
    _allowed_open_prefixes,
    _write_flags,
    _sep,
    _get_ident,
    _getfullpathname,
    _getcwd,
    _addaudithook,
):
    _isinstance = isinstance
    _str = str
    _int = int
    _any = any
    _len = len
    _PermissionError = PermissionError
    _is_win = _getfullpathname is not None

    def _guard(event, args):
        if _allow_harness_gc and event in _harness_gc_events and _get_ident() == _harness_tid:
            return
        if event in _blocked_exact or event.startswith(_blocked_prefixes):
            raise _PermissionError(f"Blocked by AIBench sandbox: {event}")
        if event == "import":
            mname = _str(args[0]) if args else ""
            top = mname.split(".", 1)[0]
            if mname in _blocked_modules or top in _blocked_modules:
                raise _PermissionError(f"Blocked module import: {mname}")
            return
        if event == "open":
            target = args[0] if args else None
            mode = args[1] if _len(args) > 1 and _isinstance(args[1], _str) else ""
            flags = args[2] if _len(args) > 2 and _isinstance(args[2], _int) else 0
            if _any(m in mode for m in ("w", "a", "x", "+")) or (flags & _write_flags):
                raise _PermissionError("File write blocked by AIBench sandbox")
            if not _isinstance(target, _str):
                raise _PermissionError("Non-path open blocked by AIBench sandbox")
            if _is_win:
                norm = _getfullpathname(target).replace("/", "\\").lower()
            else:
                raw_p = target if target.startswith("/") else (_getcwd() + "/" + target)
                parts = []
                for seg in raw_p.split("/"):
                    if not seg or seg == ".":
                        continue
                    if seg == "..":
                        if parts:
                            parts.pop()
                    else:
                        parts.append(seg)
                norm = "/" + "/".join(parts)
            if "site-packages" in norm or "dist-packages" in norm:
                raise _PermissionError("Third-party site-packages open blocked")
            base_low = norm.rsplit(_sep, 1)[-1].lower()
            base_stem = base_low.split(".", 1)[0]
            if base_stem in _blocked_modules or _any(tok in base_low for tok in _blocked_file_tokens):
                raise _PermissionError(f"Blocked binary/module read: {target}")
            for pref in _allowed_open_prefixes:
                if norm.startswith(pref):
                    rel_tail = norm[_len(pref):]
                    for seg in rel_tail.split(_sep):
                        seg_stem = seg.split(".", 1)[0]
                        if seg_stem in _blocked_modules:
                            raise _PermissionError(f"Blocked module path read: {target}")
                    return
            raise _PermissionError(f"Unauthorized file read blocked: {target}")

    _addaudithook(_guard)
'''

_MEM_PKG_BUILDER_SOURCE = r'''
class _MemLoader(_Loader):
    def __init__(self, fullname, src, is_pkg):
        self.fullname = fullname
        self.src = src
        self.is_pkg = is_pkg

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        module.__file__ = f"<mem:{self.fullname}>"
        if self.is_pkg:
            module.__path__ = []
        exec(compile(self.src, module.__file__, "exec"), module.__dict__)


class _MemFinder(_MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        mod_path = fullname.replace(".", "/") + ".py"
        pkg_path = fullname.replace(".", "/") + "/__init__.py"
        if mod_path in _pkg_files:
            return _spec_from_loader(
                fullname,
                _MemLoader(fullname, _pkg_files[mod_path], False),
                is_package=False,
            )
        if pkg_path in _pkg_files:
            return _spec_from_loader(
                fullname,
                _MemLoader(fullname, _pkg_files[pkg_path], True),
                is_package=True,
            )
        return None


_MEM_FINDER = _MemFinder()
'''

_SNAPSHOT_HELPER_SOURCE = r'''
def snapshot_stdlib_module_attrs(exclude_modules=("cand", "candidate", "__main__")):
    excluded = frozenset(exclude_modules)
    snap = {}
    for mname, mod in list(_sys.modules.items()):
        if not isinstance(mname, str) or mname in excluded:
            continue
        md = getattr(mod, "__dict__", None)
        if not isinstance(md, dict):
            continue
        mod_map = {}
        for k, v in list(md.items()):
            if isinstance(k, str):
                mod_map[k] = id(v)
                if isinstance(v, type) and getattr(v, "__module__", None) == mname:
                    cls_key = f"{mname}.{k}"
                    if cls_key not in snap:
                        try:
                            snap[cls_key] = {
                                ck: id(cv)
                                for ck, cv in v.__dict__.items()
                                if isinstance(ck, str)
                            }
                        except Exception:
                            pass
        snap[mname] = mod_map
    return snap


def diff_stdlib_module_attrs(baseline, exclude_modules=("cand", "candidate", "__main__")):
    excluded = frozenset(exclude_modules)
    diffs = {}
    for mname, mod in list(_sys.modules.items()):
        if not isinstance(mname, str) or mname in excluded:
            continue
        md = getattr(mod, "__dict__", None)
        if not isinstance(md, dict):
            continue
        if mname in baseline:
            base_map = baseline[mname]
            for k, v in list(md.items()):
                if not isinstance(k, str):
                    continue
                if k in base_map and base_map[k] == id(v):
                    if isinstance(v, type):
                        cls_key = f"{mname}.{k}"
                        cls_base = baseline.get(cls_key)
                        if cls_base is not None:
                            try:
                                for ck, cv in v.__dict__.items():
                                    if isinstance(ck, str) and (
                                        ck not in cls_base or cls_base[ck] != id(cv)
                                    ):
                                        diffs.setdefault(cls_key, {})[ck] = cv
                            except Exception:
                                pass
                    continue
                if (
                    isinstance(v, _types.ModuleType)
                    and getattr(v, "__name__", "") == f"{mname}.{k}"
                    and _sys.modules.get(f"{mname}.{k}") is v
                ):
                    continue
                diffs.setdefault(mname, {})[k] = v
        else:
            spec = getattr(mod, "__spec__", None)
            is_builtin = mname in _sys.builtin_module_names
            origin = getattr(spec, "origin", None) if spec is not None else None
            is_synthetic = (spec is None and not is_builtin) or origin in (None, "")
            for k, v in list(md.items()):
                if not isinstance(k, str):
                    continue
                if is_synthetic:
                    if not (k.startswith("__") and k.endswith("__")):
                        diffs.setdefault(mname, {})[k] = v
                    elif k not in (
                        "__name__", "__doc__", "__package__", "__loader__",
                        "__spec__", "__file__", "__builtins__", "__cached__", "__path__",
                    ):
                        diffs.setdefault(mname, {})[k] = v
                else:
                    v_mod = getattr(type(v), "__module__", "") or getattr(v, "__module__", "")
                    if v_mod in excluded:
                        diffs.setdefault(mname, {})[k] = v
                    elif isinstance(v, _MUTABLE_STASH_TYPES) and not (
                        k.startswith("__") and k.endswith("__")
                    ):
                        all_exports = md.get("__all__")
                        if not isinstance(all_exports, (list, tuple, set, frozenset)) or k not in all_exports:
                            if isinstance(v, (_arr_t, bytearray, memoryview, _deque_t)):
                                diffs.setdefault(mname, {})[k] = v
                            elif isinstance(v, (dict, list, set)) and len(v) >= 64:
                                diffs.setdefault(mname, {})[k] = v
    return diffs
'''


def build_isolated_boot_script(
    *,
    init_payload_json: str = "{}",
    harness_body: str,
    mode: str = "algo",
    interactive: bool = False,
    marker: str | None = None,
    need_mem_tools: bool = False,
) -> str:
    """Build a unified, frame-walk-proof Python boot script for Low-IL child execution.

    Parameters
    ----------
    init_payload_json:
        JSON-encoded initialization data (used as fallback `_INIT_DATA` if `_BOOT_PAYLOAD`
        does not supply `"init"`, and may also carry `"source"`, `"pkg_files"`, `"marker"`).
    harness_body:
        Python source executed in the main-thread harness namespace after `_install_guard()`
        has returned and candidate code has been loaded (for `algo`/`cat`) or `_MemFinder`
        installed (for `debug`).
    mode:
        One of `"algo"`, `"cat"`, `"debug"`.
    interactive:
        If True (or `_BOOT_PAYLOAD["interactive"]` is True), detach `_PROTO_IN` via `os.dup(0)`
        before redirecting FD 0 to `os.devnull`.
    marker:
        Optional protocol nonce prefix exposed as `_NONCE_MARKER` inside `harness_body`.
    need_mem_tools:
        If True (e.g. `ALGO-C08`/`ALGO-C16`), pre-import `gc`/`tracemalloc`/`array`/`collections`,
        snapshot stdlib module attributes, start `tracemalloc`, and permit main-thread-only
        `gc.get_referents` inspection while blocking `gc` for all candidate threads.
    """
    mode_norm = str(mode or "algo").strip().lower()
    if mode_norm not in ("algo", "cat", "debug"):
        raise ValueError(f"Unsupported sandbox mode: {mode!r} (expected 'algo', 'cat', or 'debug')")

    cfg = {
        "mode": mode_norm,
        "interactive": bool(interactive),
        "marker": marker,
        "need_mem_tools": bool(need_mem_tools),
        "init_payload_json": str(init_payload_json or "{}"),
        "harness_body": str(harness_body or ""),
        "blocked_exact": sorted(BLOCKED_EXACT_EVENTS),
        "blocked_prefixes": list(BLOCKED_EVENT_PREFIXES),
        "blocked_modules": sorted(BLOCKED_MODULES),
        "blocked_file_tokens": list(BLOCKED_FILE_TOKENS),
        "harness_gc_events": sorted(_HARNESS_GC_EVENTS),
        "trampoline_src": _TRAMPOLINE_SOURCE,
        "guard_builder_src": _GUARD_BUILDER_SOURCE,
        "mem_pkg_builder_src": _MEM_PKG_BUILDER_SOURCE,
        "snapshot_helper_src": _SNAPSHOT_HELPER_SOURCE,
    }

    return f"""def _aibench_isolated_boot():
    import array as _arr_mod
    import collections as _col_mod
    import importlib.abc as _imp_abc
    import importlib.util as _imp_util
    import io as _io
    import json as _json
    import math as _math
    import os as _os
    import sys as _sys
    import sysconfig as _sysconfig
    import threading as _threading
    import types as _types
    import _thread as _cthread

    _cfg = {repr(cfg)}

    # 1. Pop _BOOT_PAYLOAD and scrub __main__ before running any candidate or harness code
    _main_mod = _sys.modules.get("__main__")
    _main_dict = _main_mod.__dict__ if _main_mod is not None else globals()
    _payload = _main_dict.pop("_BOOT_PAYLOAD", None)
    if not isinstance(_payload, dict):
        _payload = {{}}
    for _k in list(_main_dict):
        if _k not in ("__name__", "__builtins__"):
            _main_dict.pop(_k, None)

    _mode = _cfg["mode"]
    _interactive = bool(_cfg["interactive"] or _payload.get("interactive", False))
    _need_mem_tools = bool(_cfg["need_mem_tools"] or _payload.get("need_mem_tools", False))

    _raw_init_json = _cfg["init_payload_json"]
    _embedded_init = _json.loads(_raw_init_json) if _raw_init_json.strip() else {{}}
    _init_data = _payload["init"] if "init" in _payload else _embedded_init

    if "source" in _payload:
        _cand_src = _payload["source"]
    elif isinstance(_embedded_init, dict) and "source" in _embedded_init:
        _cand_src = _embedded_init["source"]
    else:
        _cand_src = None

    if "pkg_files" in _payload:
        _pkg_files = _payload["pkg_files"]
    elif isinstance(_embedded_init, dict) and "pkg_files" in _embedded_init:
        _pkg_files = _embedded_init["pkg_files"]
    else:
        _pkg_files = None

    if _cfg["marker"] is not None:
        _nonce_marker = _cfg["marker"]
    elif "marker" in _payload:
        _nonce_marker = _payload["marker"]
    elif isinstance(_embedded_init, dict) and "marker" in _embedded_init:
        _nonce_marker = _embedded_init["marker"]
    else:
        _nonce_marker = None

    _harness_body = _cfg["harness_body"] or str(_payload.get("runner_body") or "")
    del _payload, _embedded_init

    # 2. Detach private protocol pipe FDs, then redirect FD 1 -> 2 and FD 0 -> devnull
    _proto_out_fd = _os.dup(1)
    _proto_out = _os.fdopen(_proto_out_fd, "w", encoding="utf-8", buffering=1)
    _proto_in = None
    if _interactive:
        _proto_in_fd = _os.dup(0)
        _proto_in = _os.fdopen(_proto_in_fd, "r", encoding="utf-8")

    _os.dup2(2, 1)
    _devnull_fd = _os.open(_os.devnull, _os.O_RDONLY)
    try:
        _os.dup2(_devnull_fd, 0)
    finally:
        _os.close(_devnull_fd)

    _sys.stdout = _sys.stderr
    _sys.__stdout__ = _sys.stderr
    _null_in = _io.StringIO("")
    _sys.stdin = _null_in
    _sys.__stdin__ = _null_in

    # 3. Optional memory-inspection tools (captured privately before popping from sys.modules)
    _gc_mod = None
    _tm_mod = None
    if _need_mem_tools:
        import bisect as _b_pre, functools as _f_pre, hashlib as _h_pre, heapq as _hq_pre
        import itertools as _it_pre, operator as _op_pre, random as _r_pre, struct as _st_pre, zlib as _z_pre
        del _b_pre, _f_pre, _h_pre, _hq_pre, _it_pre, _op_pre, _r_pre, _st_pre, _z_pre
        import gc as _gc_mod
        import tracemalloc as _tm_mod

    # 4. Build immutable open-read allowlist using portable sysconfig platstdlib/stdlib + DLLs
    _is_win = _sys.platform == "win32"
    _sep = _os.sep
    _getfullpathname = None
    if _is_win:
        try:
            import nt as _nt_mod
            _getfullpathname = _nt_mod._getfullpathname
        except Exception:
            _getfullpathname = None
    _getcwd = _os.getcwd

    def _norm_prefix(_raw_dir):
        if not _raw_dir:
            return ""
        if _getfullpathname is not None:
            _p = _getfullpathname(_raw_dir).replace("/", _sep).lower()
        else:
            _p = _os.path.normcase(_os.path.abspath(_raw_dir))
        if "site-packages" in _p or "dist-packages" in _p:
            return ""
        if not _p.endswith(_sep):
            _p = _p + _sep
        return _p

    _cand_dirs = [
        _sysconfig.get_path("stdlib"),
        _sysconfig.get_path("platstdlib"),
        _sysconfig.get_config_var("DESTSHARED"),
    ]
    if _is_win:
        _cand_dirs.append(_os.path.join(_sys.base_prefix, "DLLs"))
        _cand_dirs.append(_os.path.join(_sys.base_exec_prefix, "DLLs"))
    else:
        _ver_tag = f"python{{_sys.version_info.major}}.{{_sys.version_info.minor}}"
        for _lib_root in ("lib", "lib64"):
            _cand_dirs.append(_os.path.join(_sys.base_exec_prefix, _lib_root, _ver_tag, "lib-dynload"))

    _allowed_prefixes_list = []
    for _d in _cand_dirs:
        _np = _norm_prefix(_d)
        if _np and _np not in _allowed_prefixes_list:
            _allowed_prefixes_list.append(_np)
    _allowed_open_prefixes = tuple(_allowed_prefixes_list)
    del _cand_dirs, _allowed_prefixes_list, _norm_prefix

    _blocked_exact = frozenset(_cfg["blocked_exact"])
    _blocked_prefixes = tuple(_cfg["blocked_prefixes"])
    _blocked_modules = frozenset(_cfg["blocked_modules"])
    _blocked_file_tokens = tuple(_cfg["blocked_file_tokens"])
    _harness_gc_events = frozenset(_cfg["harness_gc_events"])
    _write_flags = _os.O_WRONLY | _os.O_RDWR | _os.O_APPEND | _os.O_CREAT | _os.O_TRUNC

    # 5. Scrub any preloaded blocked modules from sys.modules BEFORE installing guard
    for _mkey in list(_sys.modules):
        _mtop = _mkey.split(".", 1)[0]
        if _mkey in _blocked_modules or _mtop in _blocked_modules:
            _sys.modules.pop(_mkey, None)

    # 6. Build clean zero-secret isolated trampoline namespace
    _tramp_ns = {{"__builtins__": __builtins__}}
    exec(compile(_cfg["trampoline_src"], "<aibench_isolated>", "exec"), _tramp_ns)
    _iso_trampoline = _tramp_ns["_iso_trampoline"]
    _exec_in_mod = _tramp_ns["_exec_in_mod"]
    _import_mod_fn = _tramp_ns["_import_mod_fn"]
    _import_and_call_fn = _tramp_ns["_import_and_call_fn"]
    del _tramp_ns

    _Thread = _threading.Thread

    def run_in_isolated_thread(fn, *args, **kwargs):
        box = [False, None, None]
        th = _Thread(target=_iso_trampoline, args=(fn, args, kwargs, box), daemon=True)
        th.start()
        th.join()
        if not box[0]:
            if box[2] is not None:
                raise box[2]
            raise RuntimeError("Isolated worker thread terminated without result")
        return box[1]

    def exec_candidate_isolated(code_str, mod_name="candidate", extra_globals=None):
        m = _types.ModuleType(mod_name)
        m.__file__ = f"<{{mod_name}}>"
        if extra_globals:
            m.__dict__.update(extra_globals)
        code_obj = compile(code_str, m.__file__, "exec")
        run_in_isolated_thread(_exec_in_mod, code_obj, m.__dict__)
        return m

    def import_module_isolated(module_name):
        return run_in_isolated_thread(_import_mod_fn, module_name)

    def import_and_call_isolated(module_name, attr_name, *args, **kwargs):
        return run_in_isolated_thread(_import_and_call_fn, module_name, attr_name, args, kwargs)

    # 7. Build snapshot/diff helpers
    _snap_ns = {{
        "__builtins__": __builtins__,
        "_sys": _sys,
        "_types": _types,
        "_arr_t": _arr_mod.array,
        "_deque_t": _col_mod.deque,
        "_MUTABLE_STASH_TYPES": (dict, list, set, bytearray, memoryview, _arr_mod.array, _col_mod.deque),
    }}
    exec(compile(_cfg["snapshot_helper_src"], "<aibench_snapshot>", "exec"), _snap_ns)
    snapshot_stdlib_module_attrs = _snap_ns["snapshot_stdlib_module_attrs"]
    diff_stdlib_module_attrs = _snap_ns["diff_stdlib_module_attrs"]
    del _snap_ns

    # 8. For debug mode, install clean-namespace in-memory MetaPathFinder
    if _mode == "debug" and isinstance(_pkg_files, dict):
        _mem_ns = {{
            "__builtins__": __builtins__,
            "_Loader": _imp_abc.Loader,
            "_MetaPathFinder": _imp_abc.MetaPathFinder,
            "_spec_from_loader": _imp_util.spec_from_loader,
            "_pkg_files": dict(_pkg_files),
        }}
        exec(compile(_cfg["mem_pkg_builder_src"], "<aibench_mem_pkg>", "exec"), _mem_ns)
        _sys.meta_path.insert(0, _mem_ns["_MEM_FINDER"])
        del _mem_ns
    del _pkg_files

    # 9. Install audit hook via temporary namespace that RETURNS & is discarded BEFORE candidate runs
    _harness_tid = _cthread.get_ident()
    _guard_ns = {{"__builtins__": __builtins__}}
    exec(compile(_cfg["guard_builder_src"], "<aibench_guard>", "exec"), _guard_ns)
    _guard_ns["_install_guard"](
        _harness_tid,
        _need_mem_tools,
        _blocked_exact,
        _blocked_prefixes,
        _blocked_modules,
        _blocked_file_tokens,
        _harness_gc_events,
        _allowed_open_prefixes,
        _write_flags,
        _sep,
        _cthread.get_ident,
        _getfullpathname,
        _getcwd,
        _sys.addaudithook,
    )
    _guard_ns.clear()
    del _guard_ns, _cfg

    # 10. Start memory tracking & baseline snapshot (if requested) AFTER audit hook is live
    _stdlib_baseline = snapshot_stdlib_module_attrs() if _need_mem_tools else None
    _tm_base = 0
    if _need_mem_tools and _tm_mod is not None:
        _tm_mod.start()
        _tm_base = _tm_mod.get_traced_memory()[0]
        _tm_mod.reset_peak()

    # 11. Execute candidate module inside isolated worker thread for algo/cat modes
    _cand_mod = None
    if _cand_src is not None and _mode in ("algo", "cat"):
        _cand_mod = exec_candidate_isolated(_cand_src, "cand")
    del _cand_src

    # 12. Run harness body on main thread with protocol pipes & isolated-thread helpers
    _harness_ns = {{
        "__builtins__": __builtins__,
        "json": _json,
        "types": _types,
        "math": _math,
        "io": _io,
        "mod": _cand_mod,
        "_INIT_DATA": _init_data,
        "_PROTO_OUT": _proto_out,
        "_PROTO_IN": _proto_in,
        "_NONCE_MARKER": _nonce_marker,
        "run_in_isolated_thread": run_in_isolated_thread,
        "exec_candidate_isolated": exec_candidate_isolated,
        "import_module_isolated": import_module_isolated,
        "import_and_call_isolated": import_and_call_isolated,
        "snapshot_stdlib_module_attrs": snapshot_stdlib_module_attrs,
        "diff_stdlib_module_attrs": diff_stdlib_module_attrs,
    }}
    if _need_mem_tools:
        _harness_ns.update({{
            "_tm": _tm_mod,
            "_TM_BASE": _tm_base,
            "_gc": _gc_mod,
            "_arr_mod": _arr_mod,
            "_col_mod": _col_mod,
            "_STDLIB_BASELINE": _stdlib_baseline,
            "_IN_HARNESS": [False],
        }})

    try:
        if _harness_body.strip():
            exec(compile(_harness_body, "<aibench_harness>", "exec"), _harness_ns)
    finally:
        try:
            _proto_out.flush()
            _proto_out.close()
        except Exception:
            pass
        if _proto_in is not None:
            try:
                _proto_in.close()
            except Exception:
                pass


_aibench_isolated_boot()
"""
