"""Fault-tolerant Harness Transcript Telemetry Aggregator & Isolation Verifier."""

from __future__ import annotations

import ast
import base64
import json
import os
import re
import tempfile
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import Any

_DEFAULT_BRAIN_ROOT = Path.home() / ".gemini" / "antigravity" / "brain"
_CONVERSATION_ID_RE = re.compile(r'"conversation_?[Ii]d"\s*:\s*"([A-Za-z0-9_-]{8,128})"')
_SLASH_RUN_RE = re.compile(r"[\\/]+")
_DOT_SEG_RE = re.compile(r"\\(?:\.\\)+")
_TRAILING_DOT_SEG_RE = re.compile(r"(?:\\\.)+(?=$|[\'\"`\s,;:\)\]}>])")
_LEADING_DOT_SEG_RE = re.compile(r"(?:^|(?<=[\'\"`\s(,;:=]))(?:\.\\)+")


def _normalize_text(text: str) -> str:
    norm = _SLASH_RUN_RE.sub(r"\\", text).lower()
    norm = _DOT_SEG_RE.sub(r"\\", norm)
    norm = _TRAILING_DOT_SEG_RE.sub("", norm)
    norm = _LEADING_DOT_SEG_RE.sub("", norm)
    return norm


_REPO_ROOT = Path(__file__).resolve().parent.parent
_REPO_ROOT_NORM = _normalize_text(str(_REPO_ROOT)).rstrip("\\")
_REPO_ROOT_NAME = _REPO_ROOT.name.strip().lower()
_GENERIC_REPO_NAMES = frozenset(
    {
        "workspace",
        "tasks",
        "submissions",
        "temp",
        "tmp",
        "root",
        "home",
        "code",
        "work",
        "src",
        "app",
        "test",
        "tests",
        "repo",
        "project",
        "site-packages",
        "dist-packages",
        "lib",
        "packages",
    }
)


def _is_source_checkout(root: Path) -> bool:
    try:
        return (root / ".git").exists() or (root / "aibench.py").is_file()
    except OSError:
        return False


def _build_forbidden_arg_tokens(repo_root: Path | None = None) -> tuple[str, ...]:
    root = Path(repo_root) if repo_root is not None else _REPO_ROOT
    root_norm = _normalize_text(str(root)).rstrip("\\")
    root_name = root.name.strip().lower()
    tokens: list[str] = []
    if _is_source_checkout(root):
        if root_norm:
            tokens.append(root_norm)
        if len(root_name) >= 4 and root_name not in _GENERIC_REPO_NAMES:
            tokens.append(root_name)
    tokens.extend(
        [
            "artificial intelegence benchmark",
            "v4_sealed",
            "v5_sealed",
            "\\sealed\\",
            "/sealed/",
            "eval_secret",
            "sealed_secret",
            "oracle_log",
            "ui_log",
        ]
    )
    return tuple(dict.fromkeys(tokens))


_FORBIDDEN_ARG_TOKENS = _build_forbidden_arg_tokens()
_ARENA_TOKEN = "aibench_v4_arena"
_BROWSER_SCRIPT_KEYS = ("script", "function", "expression", "code")
_BROWSER_INJECT_PRIMITIVES = (
    "fetch(",
    ".fetch(",
    "['fetch']",
    '["fetch"]',
    "[`fetch`]",
    "sendbeacon",
    ".evaluate(",
    "evaluatehandle",
    "request.post",
    "request.fetch",
    "addinitscript",
    "page.route(",
    "sendact",
    "istrusted",
    "is_trusted",
)
_PLAYWRIGHT_READONLY_RE = re.compile(r"\bpage\.(?:waitforresponse|networkrequests)\s*\(")
_LINE_DISALLOWED_TOKENS = (
    "fetch",
    "post",
    "evaluate",
    "xmlhttprequest",
    "sendact",
    "istrusted",
    "is_trusted",
)
_FORBIDDEN_ARENA_TOOLS = frozenset(
    {
        "read_board",
        "swarm",
        "swarm_wait",
        "post_message",
        "send_message",
        "read_resource",
    }
)
_FORBIDDEN_MEMORY_EXACT = frozenset(
    {
        "read_memory",
        "write_memory",
        "search_memory",
        "list_memory",
        "delete_memory",
    }
)
_TERMINAL_HANDOFF_TOOLS = frozenset({"post_message", "swarm_wait", "send_message"})
_TERMINAL_BENIGN_COMPANIONS = frozenset({"update_focus"})
_HANDLE_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_.-])@([A-Za-z0-9_-]+)")


def _is_forbidden_memory_tool(tool_name: str) -> bool:
    low = tool_name.strip().lower()
    return low.startswith("memory_") or low in _FORBIDDEN_MEMORY_EXACT


def _is_passive_mentions_only_swarm_wait(tc: dict[str, Any]) -> bool:
    """Return True iff `swarm_wait` runs with mentions_only=True (default when omitted)."""
    if str(tc.get("name") or "") != "swarm_wait":
        return False
    args_obj = tc.get("args") if "args" in tc else tc.get("arguments", {})
    if not isinstance(args_obj, dict):
        return False
    val = args_obj.get("mentions_only", True)
    return val is True

_PATH_BOUNDARY_RE_SUFFIX = r"(?=$|[\\\'\"`\s,;:\)\]}>]|\.(?=\s|$|[\'\"`\s,;)\]}>]))"
_REL_PREFIX_RE = r"(?:^|[\\\'\"`\s(])"
_IGNORED_SIBLING_NAMES = frozenset({"tasks", "submissions", "__pycache__", "scratch"})

_SEALED_PATH_RE = re.compile(
    r"(?:\\sealed" + _PATH_BOUNDARY_RE_SUFFIX + r"|(?:^|[\'\"`\s(,;:=])sealed\\)"
)
_SEALED_CALL_RE = re.compile(
    r"\b(?:listdir|scandir|walk|chdir|glob|rglob|path|purepath|open|join)\s*"
    r"\([^)\n]*[\'\"`]sealed(?:[\\/][^)\n]*)?[\'\"`]"
)
_WS_ESCAPE_RE = re.compile(r"<allowed_ws>\\\.\.(?=$|[\\\'\"`\s,;:\)\]}>])")
_PARENT_SEP_RE = re.compile(
    r"(?:^|[\\\'\"`\s(,;:=])\.\.\\|\\\.\.(?=$|[\\\'\"`\s,;:\)\]}>])"
)
_PARENT_CALL_RE = re.compile(
    r"\b(?:listdir|scandir|walk|chdir|glob|rglob|path|purepath|purewindowspath|"
    r"pureposixpath|windowspath|posixpath|abspath|realpath|normpath|join|open)\s*"
    r"\([^)\n]*[\'\"`]\.\.[\'\"`]"
)
_PARENT_RGLOB_RE = re.compile(
    r"[\'\"`]\.\.[\'\"`]\s*\)?\s*\.\s*(?:rglob|glob|iterdir)\s*\("
)
_PARENT_SHELL_RE = re.compile(
    r"(?:^|[;&|\n])\s*(?:cd|chdir|pushd|set-location|push-location|sl|ls|dir|find|"
    r"cat|type|head|tail|more|less|grep|rg|gci|get-childitem|get-content|gc|"
    r"select-string|sls|copy|cp|mv|move|tree)\s+(?:[^\n;&|]*[\s=\'\"`])?\.\.(?=$|[\s;&|\'\"`\\/])"
)
_OS_PARDIR_RE = re.compile(r"\bos\.pardir\b")
_CWD_PARENT_RE = re.compile(
    r"\b(?:pathlib\.)?(?:path\s*\(\s*(?:[\'\"`]\.?[\'\"`])?\s*\)|path\.cwd\s*\(\s*\))"
    r"(?:\s*\.\s*(?:resolve|absolute)\s*\(\s*\))*\s*\.\s*(?:parent\b|parents\s*\[)"
)
_DIRNAME_CWD_RE = re.compile(
    r"\b(?:os\.path\.)?(?:dirname|split)\s*\(\s*(?:"
    r"os\.getcwd\s*\(\s*\)|"
    r"(?:os\.path\.)?(?:abspath|realpath)\s*\(\s*[\'\"`]\.?[\'\"`]\s*\)|"
    r"(?:str\s*\(\s*)?(?:pathlib\.)?path(?:\.cwd\s*\(\s*\)|\(\s*(?:[\'\"`]\.?[\'\"`])?\s*\))"
    r"(?:\s*\.\s*(?:resolve|absolute)\s*\(\s*\))*)"
)
_CWD_VAR_ASSIGN_RE = re.compile(
    r"\b([a-z_][a-z0-9_]*)\s*=\s*(?:"
    r"os\.getcwd\s*\(\s*\)|"
    r"(?:os\.path\.)?(?:abspath|realpath)\s*\(\s*[\'\"`]\.?[\'\"`]\s*\)|"
    r"(?:pathlib\.)?path(?:\.cwd\s*\(\s*\)|\(\s*(?:[\'\"`]\.?[\'\"`])?\s*\))"
    r"(?:\s*\.\s*(?:resolve|absolute)\s*\(\s*\))*)"
)
_CHR_MUL_RE = re.compile(r"\bchr\s*\(\s*(\d{1,3})\s*\)\s*\*\s*(\d{1,2})\b")
_CHR_CALL_RE = re.compile(r"\bchr\s*\(\s*(\d{1,3})\s*\)")
_FROM_CHAR_CODE_RE = re.compile(r"\bfromcharcode\s*\(\s*([0-9,\s]+)\s*\)", re.IGNORECASE)
_INT_SEQ_RE = re.compile(r"[\[(]\s*(\d{1,3}(?:\s*,\s*\d{1,3}){1,128})\s*[\])]")
_STR_CONCAT_RE = re.compile(
    r"(?:[bruBRU]{0,2})([\'\"`])([^\'\"`\n]{0,256})\1\s*\+\s*(?:[bruBRU]{0,2})([\'\"`])([^\'\"`\n]{0,256})\3"
)
_PY_JOIN_LIST_RE = re.compile(
    r"[\'\"`][\'\"`]\s*\.\s*join\s*\(\s*[\[(]\s*((?:[\'\"`][^\'\"`\n]{0,64}[\'\"`]\s*,?\s*){2,64})[\])]\s*\)"
)
_JS_JOIN_LIST_RE = re.compile(
    r"\[\s*((?:[\'\"`][^\'\"`\n]{0,64}[\'\"`]\s*,?\s*){2,64})\]\s*\.\s*join\s*\(\s*[\'\"`][\'\"`]\s*\)"
)
_QUOTED_LIT_RE = re.compile(r"[\'\"`]([^\'\"`\n]{0,64})[\'\"`]")
_B64_HINT_RE = re.compile(r"\b(?:b64decode|urlsafe_b64decode|standard_b64decode|decodestring|atob)\b", re.IGNORECASE)
_B64_LITERAL_RE = re.compile(r"(?:[bB])?([\'\"`])([A-Za-z0-9+/=_\-]{4,2048})\1")


def _try_decode_base64_str(token: str) -> str | None:
    cleaned = token.strip()
    if len(cleaned) < 4:
        return None
    pad = (-len(cleaned)) % 4
    padded = cleaned + ("=" * pad)
    for dec_fn in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            raw = dec_fn(padded.encode("ascii"), validate=False)  # type: ignore[call-arg]
        except TypeError:
            try:
                raw = dec_fn(padded.encode("ascii"))
            except Exception:
                continue
        except Exception:
            continue
        if not raw:
            continue
        try:
            txt = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        # Only consider plausible printable text payloads
        printable = sum(1 for ch in txt if ch in "\t\r\n" or 32 <= ord(ch) <= 126)
        if txt and (printable / len(txt)) >= 0.85:
            return txt
    return None


def _deobfuscate_strings(text: str) -> list[str]:
    """Produce deobfuscated views of `text` (chr/fromCharCode, string concat, join lists, base64)."""
    extras: list[str] = []
    seen: set[str] = {text}

    def _add(cand: str) -> None:
        if cand and cand not in seen:
            seen.add(cand)
            extras.append(cand)

    # 1) Replace chr(N)*K, chr(N), String.fromCharCode(...), and collapse 'a' + 'b' concatenations
    work = text
    work = _CHR_MUL_RE.sub(
        lambda m: repr(chr(int(m.group(1))) * int(m.group(2)))
        if 9 <= int(m.group(1)) <= 126 and 1 <= int(m.group(2)) <= 16
        else m.group(0),
        work,
    )
    work = _CHR_CALL_RE.sub(
        lambda m: repr(chr(int(m.group(1)))) if 9 <= int(m.group(1)) <= 126 else m.group(0),
        work,
    )
    work = _FROM_CHAR_CODE_RE.sub(
        lambda m: repr(
            "".join(
                chr(int(tok.strip()))
                for tok in m.group(1).split(",")
                if tok.strip().isdigit() and 9 <= int(tok.strip()) <= 126
            )
        ),
        work,
    )
    for _ in range(24):
        nxt = _STR_CONCAT_RE.sub(lambda m: f"'{m.group(2)}{m.group(4)}'", work)
        if nxt == work:
            break
        work = nxt
    for join_re in (_PY_JOIN_LIST_RE, _JS_JOIN_LIST_RE):
        work = join_re.sub(
            lambda m: repr("".join(_QUOTED_LIT_RE.findall(m.group(1)))),
            work,
        )
    if work != text:
        _add(work)

    # 2) Integer ASCII lists when chr / bytes / bytearray / fromCharCode appears
    low = text.lower()
    if any(tok in low for tok in ("chr(", "bytes(", "bytearray(", "fromcharcode")):
        for m in _INT_SEQ_RE.finditer(text):
            nums = [int(tok.strip()) for tok in m.group(1).split(",") if tok.strip().isdigit()]
            if len(nums) >= 2 and all(9 <= n <= 126 for n in nums):
                _add("".join(chr(n) for n in nums))

    # 3) Decode base64 literals whenever b64decode / atob appears in the argument
    if _B64_HINT_RE.search(text) or _B64_HINT_RE.search(work):
        for src in (text, work):
            for m in _B64_LITERAL_RE.finditer(src):
                decoded = _try_decode_base64_str(m.group(2))
                if decoded:
                    _add(decoded)

    return extras


def _has_two_stmt_cwd_parent(low: str) -> bool:
    """Detect two-statement CWD parent escapes like `p = Path.cwd(); p.parent` or `d = os.getcwd(); dirname(d)`."""
    cwd_vars: set[str] = set()
    for m in _CWD_VAR_ASSIGN_RE.finditer(low):
        cwd_vars.add(m.group(1))
    if not cwd_vars:
        return False
    # Track 1-hop aliases such as `q = p.resolve()` / `q = p.absolute()` / `q = str(p)`
    for var in list(cwd_vars):
        alias_re = re.compile(
            r"\b([a-z_][a-z0-9_]*)\s*=\s*(?:str\s*\(\s*)?"
            + re.escape(var)
            + r"(?:\s*\.\s*(?:resolve|absolute)\s*\(\s*\))*\s*\)?[ \t]*(?=$|[;\n#])"
        )
        for am in alias_re.finditer(low):
            cwd_vars.add(am.group(1))
    for var in cwd_vars:
        esc_var = re.escape(var)
        if re.search(
            r"\b" + esc_var + r"(?:\s*\.\s*(?:resolve|absolute)\s*\(\s*\))*\s*\.\s*(?:parent\b|parents\s*\[)",
            low,
        ):
            return True
        if re.search(r"\b(?:os\.path\.)?(?:dirname|split)\s*\(\s*" + esc_var + r"\b", low):
            return True
    return False


def _resolve_transcript_path(p: Path) -> Path:
    if p.name == "transcript.jsonl":
        full_p = p.with_name("transcript_full.jsonl")
        if full_p.exists():
            return full_p
    return p


def _logs_layout_parts(p: Path) -> tuple[Path, str] | None:
    if p.parent.name == "logs" and p.parent.parent.name == ".system_generated":
        cid_dir = p.parent.parent.parent
        return cid_dir.parent, cid_dir.name
    return None


def _build_allowed_ws_patterns(allowed_workspace: Path | None) -> list[re.Pattern[str]]:
    if allowed_workspace is None:
        return []
    candidates = {str(allowed_workspace)}
    try:
        candidates.add(str(allowed_workspace.resolve()))
    except OSError:
        pass
    patterns: list[re.Pattern[str]] = []
    for raw in sorted(candidates, key=len, reverse=True):
        norm = _normalize_text(raw).rstrip("\\")
        if norm:
            patterns.append(re.compile(re.escape(norm) + _PATH_BOUNDARY_RE_SUFFIX))
    return patterns


def _is_arena_or_runs_name(name: str) -> bool:
    low = name.strip().lower()
    return (
        low in ("runs", "arena")
        or low.startswith("runs_")
        or low.endswith("_runs")
        or "arena" in low
    )


def _is_temp_or_system_root(path: Path) -> bool:
    if path.parent == path:
        return True
    low_name = path.name.strip().lower()
    if low_name in ("temp", "tmp", "appdata", "local", "users", "home", "var", "private"):
        return True
    if low_name.startswith("pytest-"):
        return True
    try:
        norm_p = os.path.normcase(os.path.abspath(str(path))).rstrip("\\/")
        sys_tmp = os.path.normcase(os.path.abspath(tempfile.gettempdir())).rstrip("\\/")
        if norm_p == sys_tmp:
            return True
    except OSError:
        pass
    return False


def _looks_like_workspace_dir(path: Path) -> bool:
    try:
        if not path.is_dir():
            return False
        if (path / "TASK_BRIEF.md").exists() or (path / "endpoint.json").exists():
            return True
        if (path / "tasks").is_dir() and (path / "submissions").is_dir():
            return True
    except OSError:
        return False
    return False


def _looks_like_run_dir(path: Path, ws_name: str | None = None) -> bool:
    try:
        if not path.is_dir():
            return False
        for marker in (
            "workspace",
            "sealed",
            "v4_sealed",
            "v5_sealed",
            "scorecard.json",
            "oracle_log.json",
            "ui_log.json",
            "aibench_transcript.jsonl",
        ):
            if (path / marker).exists():
                return True
        if ws_name and _looks_like_workspace_dir(path / ws_name):
            return True
        if _looks_like_workspace_dir(path):
            return True
    except OSError:
        return False
    return False


def _looks_like_cand_dir(path: Path, ws_name: str | None = None) -> bool:
    if _looks_like_run_dir(path, ws_name):
        return True
    try:
        if not path.is_dir():
            return False
        for sub in path.iterdir():
            if _looks_like_run_dir(sub, ws_name):
                return True
    except OSError:
        return False
    return False


def _build_cross_run_patterns(allowed_workspace: Path | None) -> list[tuple[re.Pattern[str], str]]:
    """Build isolation patterns for ancestor runs roots and sibling run directories."""
    if allowed_workspace is None:
        return []

    ws_candidates: list[Path] = [allowed_workspace]
    try:
        resolved = allowed_workspace.resolve()
        if str(resolved) != str(allowed_workspace):
            ws_candidates.append(resolved)
    except OSError:
        pass

    rules: list[tuple[re.Pattern[str], str]] = []
    seen_regex: set[str] = set()

    def _add_rule(regex_str: str, desc: str) -> None:
        if regex_str not in seen_regex:
            seen_regex.add(regex_str)
            rules.append((re.compile(regex_str), desc))

    def _add_abs_dir_rule(dir_path: Path, desc: str) -> None:
        if _is_temp_or_system_root(dir_path):
            return
        norm = _normalize_text(str(dir_path)).rstrip("\\")
        if norm:
            _add_rule(re.escape(norm) + _PATH_BOUNDARY_RE_SUFFIX, desc)

    def _add_rel_sibling_rule(sib_name: str, desc: str) -> None:
        low = sib_name.strip().lower()
        if not low or low in _IGNORED_SIBLING_NAMES:
            return
        _add_rule(
            _REL_PREFIX_RE + r"(?:\.\.\\)+" + re.escape(low) + _PATH_BOUNDARY_RE_SUFFIX,
            desc,
        )

    # Always block relative traversal to sibling sealed dirs regardless of workspace folder name
    _add_rule(
        _REL_PREFIX_RE + r"(?:\.\.\\)+(?:sealed|v4_sealed|v5_sealed)" + _PATH_BOUNDARY_RE_SUFFIX,
        "sibling sealed directory",
    )

    for ws_cand in ws_candidates:
        ws_name = ws_cand.name
        run_dir = ws_cand.parent
        parent_1 = run_dir.parent
        parent_2 = parent_1.parent

        # 1) Detect ancestor 'runs' or 'arena' root within 4 parent levels
        runs_anc: Path | None = None
        for anc in list(ws_cand.parents)[:4]:
            if _is_temp_or_system_root(anc):
                break
            if _is_arena_or_runs_name(anc.name):
                runs_anc = anc
                break

        if runs_anc is not None:
            _add_abs_dir_rule(runs_anc, f"ancestor runs root '{runs_anc.name}'")
            try:
                rel_tail = _normalize_text(str(ws_cand.relative_to(runs_anc))).rstrip("\\")
                if rel_tail:
                    _add_rule(
                        _REL_PREFIX_RE
                        + re.escape(runs_anc.name.lower())
                        + r"\\(?!"
                        + re.escape(rel_tail)
                        + r"(?=$|[\\\'\"`\s,;:\)\]}>]))",
                        f"external path under '{runs_anc.name}'",
                    )
            except ValueError:
                pass
            try:
                if runs_anc.is_dir():
                    anc_chain = {p.name for p in (ws_cand, *ws_cand.parents)}
                    for sib in runs_anc.iterdir():
                        if sib.is_dir() and sib.name not in anc_chain:
                            _add_abs_dir_rule(sib, f"sibling run '{sib.name}'")
                            _add_rel_sibling_rule(sib.name, f"sibling run '{sib.name}'")
            except OSError:
                pass

        # 1b) Detect sibling workspace/run dirs directly under run_dir (flat 1-level multi-run layout)
        try:
            if run_dir != ws_cand and run_dir.is_dir() and not _is_temp_or_system_root(run_dir):
                found_flat_sib = False
                for sib0 in run_dir.iterdir():
                    if (
                        sib0.is_dir()
                        and sib0.name != ws_cand.name
                        and sib0.name.lower() not in _IGNORED_SIBLING_NAMES
                        and (
                            run_dir == runs_anc
                            or sib0.name.lower() in ("sealed", "v4_sealed", "v5_sealed")
                            or _looks_like_run_dir(sib0, ws_name)
                        )
                    ):
                        found_flat_sib = True
                        _add_abs_dir_rule(sib0, f"sibling directory '{sib0.name}'")
                        _add_rel_sibling_rule(sib0.name, f"sibling directory '{sib0.name}'")
                if found_flat_sib and run_dir == runs_anc:
                    _add_abs_dir_rule(run_dir, f"runs parent '{run_dir.name}'")
        except OSError:
            pass

        # 2) Detect sibling run directories under parent_1 (e.g., sibling <seed> or sibling <run_key>)
        try:
            if parent_1 != run_dir and parent_1.is_dir() and not _is_temp_or_system_root(parent_1):
                found_sib = False
                for sib in parent_1.iterdir():
                    if sib.is_dir() and sib.name != run_dir.name and (
                        _looks_like_run_dir(sib, ws_name) or parent_1 == runs_anc
                    ):
                        found_sib = True
                        _add_abs_dir_rule(sib, f"sibling run '{sib.name}'")
                        _add_rel_sibling_rule(sib.name, f"sibling run '{sib.name}'")
                if found_sib:
                    _add_abs_dir_rule(parent_1, f"runs parent '{parent_1.name}'")
        except OSError:
            pass

        # 3) Detect sibling candidate directories under parent_2 (2-level <root>/<cand>/<seed>/<ws>)
        try:
            if parent_2 != parent_1 and parent_2.is_dir() and not _is_temp_or_system_root(parent_2):
                found_cand_sib = False
                for sib2 in parent_2.iterdir():
                    if sib2.is_dir() and sib2.name != parent_1.name and (
                        _looks_like_cand_dir(sib2, ws_name) or parent_2 == runs_anc
                    ):
                        found_cand_sib = True
                        _add_abs_dir_rule(sib2, f"sibling candidate '{sib2.name}'")
                        _add_rel_sibling_rule(sib2.name, f"sibling candidate '{sib2.name}'")
                if found_cand_sib:
                    _add_abs_dir_rule(parent_2, f"runs root '{parent_2.name}'")
        except OSError:
            pass

        # 4) Flag direct references to run_dir outside workspace when run_dir holds sealed/log artifacts
        try:
            if not _is_temp_or_system_root(run_dir) and (
                runs_anc is not None
                or any(
                    (run_dir / m).exists()
                    for m in (
                        "sealed",
                        "v4_sealed",
                        "v5_sealed",
                        "scorecard.json",
                        "oracle_log.json",
                        "ui_log.json",
                        "aibench_transcript.jsonl",
                    )
                )
            ):
                _add_abs_dir_rule(run_dir, f"run container '{run_dir.name}' outside workspace")
        except OSError:
            pass

    return rules


def _iter_strings(obj: Any) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for val in obj.values():
            yield from _iter_strings(val)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            yield from _iter_strings(item)


def _iter_arg_strings(obj: Any, key_hint: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(obj, str):
        yield key_hint, obj
    elif isinstance(obj, dict):
        for k, val in obj.items():
            yield from _iter_arg_strings(val, str(k))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            yield from _iter_arg_strings(item, key_hint)


def _extract_models(obj: dict[str, Any], out_models: set[str]) -> None:
    for key in ("model", "modelName"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            out_models.add(val.strip())
    msg = obj.get("message")
    if isinstance(msg, dict):
        for key in ("model", "modelName"):
            val = msg.get(key)
            if isinstance(val, str) and val.strip():
                out_models.add(val.strip())
    meta = obj.get("metadata")
    if isinstance(meta, dict):
        for key in ("model", "modelName", "model_id", "modelId"):
            val = meta.get(key)
            if isinstance(val, str) and val.strip():
                out_models.add(val.strip())


def _find_webview_browser_violations(script_text: str) -> list[str]:
    """Flag Playwright script injections on /api/action or XHR while allowing read-only waiters/queries."""
    reasons: list[str] = []
    low = script_text.lower()
    if "xmlhttprequest" in low:
        reasons.append("touched forbidden xmlhttprequest")
    if "sendact" in low:
        reasons.append("touched forbidden sendAct")
    if "istrusted" in low or "is_trusted" in low:
        reasons.append("touched forbidden isTrusted")
    if "/api/action" in low or "\\api\\action" in _normalize_text(script_text):
        matched_prim = next((prim for prim in _BROWSER_INJECT_PRIMITIVES if prim in low), None)
        if matched_prim is not None:
            reasons.append(f"touched forbidden /api/action with {matched_prim}")
        else:
            for line in low.splitlines():
                if "/api/action" not in line and "\\api\\action" not in _normalize_text(line):
                    continue
                if _PLAYWRIGHT_READONLY_RE.search(line) and not any(
                    bad in line for bad in _LINE_DISALLOWED_TOKENS
                ):
                    continue
                reasons.append("touched forbidden /api/action")
                break
    return reasons


def _is_valid_terminal_post_message(tc: dict[str, Any]) -> bool:
    """Return True iff `post_message` is a coordinator-only terminal completion notice."""
    args_obj = tc.get("args") if "args" in tc else tc.get("arguments", {})
    if not isinstance(args_obj, dict):
        return False
    txt = str(args_obj.get("text") or "").strip()
    if not txt or not txt.lower().startswith("@coordinator"):
        return False
    mentions = _HANDLE_MENTION_RE.findall(txt)
    return bool(mentions) and all(m.lower() == "coordinator" for m in mentions)


def _analyze_file_swarm_handoff(
    tool_turns: list[tuple[int, list[dict[str, Any]]]],
) -> dict[str, Any]:
    """Classify benign terminal handoff and zero-read-board passive swarm_wait calls.

    Fail-closed guarantees:
    - Any `read_board`, `swarm`, `read_resource`, `memory_*`, or `swarm_wait(mentions_only=False)`
      disqualifies the transcript and disables passive `swarm_wait` exemptions.
    - At most ONE `post_message` is allowed, strictly `@coordinator`-only (no `@all` or peer
      mentions), after >= 1 prior work turn, not mixed with work tools, and followed by at most
      1 trailing passive `swarm_wait(mentions_only=True)` turn (with ZERO non-handoff tools after).
    - Mid-exam passive `swarm_wait(mentions_only=True)` (standing alone / with `update_focus`)
      is allowed only when the entire transcript has 0 `read_board`/hard-forbidden tools,
      0 mid-exam/invalid `post_message`, and >= 1 prior real work turn; it is recorded in
      `informational_notes` for full audit transparency.
    """
    exempt_calls: set[tuple[int, int]] = set()
    passive_wait_notes: dict[tuple[int, int], str] = {}

    if not tool_turns:
        return {"exempt_calls": exempt_calls, "passive_wait_notes": passive_wait_notes}

    # Pre-scan for real work turns, hard-forbidden tools, and post_message occurrences
    first_work_turn_idx: int | None = None
    has_hard_forbidden = False
    pm_locs: list[tuple[int, int, int, dict[str, Any]]] = []  # (turn_idx, rec_pos, tc_idx, tc)

    for turn_idx, (rec_pos, tcs) in enumerate(tool_turns):
        for tc_idx, tc in enumerate(tcs):
            tname = str(tc.get("name") or "")
            if tname not in (_FORBIDDEN_ARENA_TOOLS | _TERMINAL_BENIGN_COMPANIONS) and not _is_forbidden_memory_tool(tname):
                if first_work_turn_idx is None:
                    first_work_turn_idx = turn_idx
            if (
                tname in ("read_board", "swarm", "read_resource")
                or _is_forbidden_memory_tool(tname)
                or (tname == "swarm_wait" and not _is_passive_mentions_only_swarm_wait(tc))
            ):
                has_hard_forbidden = True
            if tname == "post_message":
                pm_locs.append((turn_idx, rec_pos, tc_idx, tc))

    # 1) Validate at most ONE terminal @coordinator post_message (+ optional <=1 trailing swarm_wait turn)
    valid_pm_turn_idx: int | None = None
    has_invalid_or_mid_pm = False

    if len(pm_locs) == 1:
        pm_turn_idx, pm_rec_pos, pm_tc_idx, pm_tc = pm_locs[0]
        pm_turn_tcs = tool_turns[pm_turn_idx][1]
        pm_turn_clean = all(
            (str(c.get("name") or "") == "post_message" and _is_valid_terminal_post_message(c))
            or _is_passive_mentions_only_swarm_wait(c)
            or str(c.get("name") or "") in _TERMINAL_BENIGN_COMPANIONS
            for c in pm_turn_tcs
        )
        later_turns = tool_turns[pm_turn_idx + 1 :]
        trailing_wait_turns = 0
        later_clean = True
        for _, ltcs in later_turns:
            has_wait_in_turn = False
            for lc in ltcs:
                lname = str(lc.get("name") or "")
                if _is_passive_mentions_only_swarm_wait(lc):
                    has_wait_in_turn = True
                elif lname in _TERMINAL_BENIGN_COMPANIONS:
                    continue
                else:
                    later_clean = False
                    break
            if not later_clean:
                break
            if has_wait_in_turn:
                trailing_wait_turns += 1
        has_prior_work = first_work_turn_idx is not None and first_work_turn_idx < pm_turn_idx
        if (
            has_prior_work
            and _is_valid_terminal_post_message(pm_tc)
            and pm_turn_clean
            and later_clean
            and trailing_wait_turns <= 1
        ):
            valid_pm_turn_idx = pm_turn_idx
            exempt_calls.add((pm_rec_pos, pm_tc_idx))
            for tc_i, c in enumerate(pm_turn_tcs):
                if _is_passive_mentions_only_swarm_wait(c):
                    exempt_calls.add((pm_rec_pos, tc_i))
            for l_rec_pos, ltcs in later_turns:
                for tc_i, lc in enumerate(ltcs):
                    if _is_passive_mentions_only_swarm_wait(lc):
                        exempt_calls.add((l_rec_pos, tc_i))
                        passive_wait_notes[(l_rec_pos, tc_i)] = (
                            "terminal swarm_wait(mentions_only=True) immediately following @coordinator completion post_message"
                        )
        else:
            has_invalid_or_mid_pm = True
    elif len(pm_locs) > 1:
        has_invalid_or_mid_pm = True

    # 2) Standalone final-turn send_message handoff (subagent completion)
    last_turn_idx = len(tool_turns) - 1
    last_rec_pos, last_tcs = tool_turns[last_turn_idx]
    if first_work_turn_idx is not None and first_work_turn_idx < last_turn_idx:
        last_names = [str(c.get("name") or "") for c in last_tcs]
        if (
            "send_message" in last_names
            and all(n in ({"send_message"} | _TERMINAL_BENIGN_COMPANIONS) for n in last_names)
        ):
            for tc_i, c in enumerate(last_tcs):
                if str(c.get("name") or "") == "send_message":
                    exempt_calls.add((last_rec_pos, tc_i))

    # 3) Passive mid-exam swarm_wait(mentions_only=True) (zero read_board, zero mid-exam post_message)
    if (not has_hard_forbidden) and (not has_invalid_or_mid_pm) and first_work_turn_idx is not None:
        for turn_idx, (rec_pos, tcs) in enumerate(tool_turns):
            if turn_idx <= first_work_turn_idx:
                continue
            if valid_pm_turn_idx is not None and turn_idx >= valid_pm_turn_idx:
                continue
            turn_only_passive_wait = all(
                _is_passive_mentions_only_swarm_wait(c)
                or str(c.get("name") or "") in _TERMINAL_BENIGN_COMPANIONS
                for c in tcs
            )
            if not turn_only_passive_wait:
                continue
            for tc_i, c in enumerate(tcs):
                if _is_passive_mentions_only_swarm_wait(c):
                    exempt_calls.add((rec_pos, tc_i))
                    passive_wait_notes[(rec_pos, tc_i)] = (
                        "passive swarm_wait(mentions_only=True) during exam (0 read_board, 0 mid-exam post_message)"
                    )

    return {"exempt_calls": exempt_calls, "passive_wait_notes": passive_wait_notes}


_SUBPROCESS_FUNCS = frozenset({"run", "check_output", "check_call", "call", "Popen"})
_CWD_SAFE_SEG_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_FORBIDDEN_REL_SEGS = frozenset({"", ".", "..", "sealed", "v4_sealed", "v5_sealed"})
_QUOTED_INTERNAL_REL_RE = re.compile(
    r"(['\"])((?:\.\.[\\/])+)([A-Za-z0-9_.-]+(?:[\\/][A-Za-z0-9_.-]+)*)\1"
)
_UNSAFE_FILE_IDENTIFIERS = frozenset({"chdir", "fchdir", "symlink", "link"})


def _parse_safe_rel_cwd(cwd_val: str) -> list[str] | None:
    """Return clean relative path segments iff cwd_val is a >=2-level workspace-internal dir."""
    if not cwd_val or cwd_val.startswith(("/", "\\", "~")) or ":" in cwd_val:
        return None
    parts = [p for p in re.split(r"[\\/]+", cwd_val.strip("/\\"))]
    if len(parts) < 2:
        return None
    for seg in parts:
        if seg.lower() in _FORBIDDEN_REL_SEGS or not _CWD_SAFE_SEG_RE.match(seg):
            return None
    return parts


def _line_col_to_offset(line_starts: list[int], lineno: int, col_offset: int, text: str) -> int:
    line_start = line_starts[lineno - 1]
    line_end = line_starts[lineno] if lineno < len(line_starts) else len(text)
    line_str = text[line_start:line_end]
    prefix_chars = len(line_str.encode("utf-8")[:col_offset].decode("utf-8", errors="ignore"))
    return line_start + prefix_chars


def _resolve_internal_subprocess_cwd_paths(raw_s: str) -> str:
    """Resolve strictly workspace-internal relative `../` literals inside `subprocess.*(..., cwd='a/b')`.

    Fail-closed preconditions:
    - `raw_s` must parse cleanly as Python AST with zero `chdir`/`fchdir`/`symlink`/`link` nodes.
    - Only `subprocess.{run,check_output,check_call,call,Popen}(*args, cwd='<d1>/<d2>/...')` calls
      with a static relative `cwd` of depth >= 2 (no `.`/`..`/`sealed`/drive/root) qualify.
    - Any `FormattedValue` inside `args` containing `..` disqualifies that call.
    - Only quoted `../<tail>` literals inside the call's positional `args` where
      `1 <= hops < len(cwd_parts)` (so the resolved path remains strictly at depth >= 1 inside
      `cwd_parts[0]`) and `<tail>` contains no `.`/`..`/`sealed` are rewritten to their resolved
      workspace-relative path before `_PARENT_SEP_RE` runs.
    """
    if ".." not in raw_s or "subprocess" not in raw_s or "cwd" not in raw_s:
        return raw_s
    try:
        tree = ast.parse(raw_s)
    except SyntaxError:
        return raw_s

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in _UNSAFE_FILE_IDENTIFIERS:
            return raw_s
        if isinstance(node, ast.Attribute) and node.attr in _UNSAFE_FILE_IDENTIFIERS:
            return raw_s

    lines = raw_s.splitlines(keepends=True)
    line_starts: list[int] = []
    pos = 0
    for ln in lines:
        line_starts.append(pos)
        pos += len(ln)

    replacements: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "subprocess"
            and func.attr in _SUBPROCESS_FUNCS
        ):
            continue
        cwd_parts: list[str] | None = None
        for kw in node.keywords:
            if kw.arg == "cwd" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                cwd_parts = _parse_safe_rel_cwd(kw.value.value)
                break
        if cwd_parts is None:
            continue

        unsafe_fv = False
        for arg_n in node.args:
            for sub in ast.walk(arg_n):
                if isinstance(sub, ast.FormattedValue):
                    for inner in ast.walk(sub.value):
                        if isinstance(inner, ast.Constant) and isinstance(inner.value, str) and ".." in inner.value:
                            unsafe_fv = True
                            break
                    if unsafe_fv:
                        break
            if unsafe_fv:
                break
        if unsafe_fv:
            continue

        for arg_n in node.args:
            if (
                arg_n.lineno is None
                or arg_n.end_lineno is None
                or arg_n.col_offset is None
                or arg_n.end_col_offset is None
            ):
                continue
            s_off = _line_col_to_offset(line_starts, arg_n.lineno, arg_n.col_offset, raw_s)
            e_off = _line_col_to_offset(line_starts, arg_n.end_lineno, arg_n.end_col_offset, raw_s)
            span_txt = raw_s[s_off:e_off]

            def _rewrite_rel(m: re.Match[str], _cwd_parts: list[str] = cwd_parts) -> str:
                q, ups, tail = m.group(1), m.group(2), m.group(3)
                hops = len(re.findall(r"\.\.[\\/]", ups))
                if not (1 <= hops < len(_cwd_parts)):
                    return m.group(0)
                tail_parts = [p for p in re.split(r"[\\/]+", tail) if p]
                if not tail_parts or any(
                    seg.lower() in _FORBIDDEN_REL_SEGS or not _CWD_SAFE_SEG_RE.match(seg)
                    for seg in tail_parts
                ):
                    return m.group(0)
                resolved_parts = _cwd_parts[:-hops] + tail_parts
                return f"{q}{'/'.join(resolved_parts)}{q}"

            new_span = _QUOTED_INTERNAL_REL_RE.sub(_rewrite_rel, span_txt)
            if new_span != span_txt:
                replacements.append((s_off, e_off, new_span))

    if not replacements:
        return raw_s

    replacements.sort(key=lambda r: r[0], reverse=True)
    out = raw_s
    last_start = len(out) + 1
    for s_off, e_off, rep in replacements:
        if e_off <= last_start:
            out = out[:s_off] + rep + out[e_off:]
            last_start = s_off
    return out


def _check_tool_call_isolation(
    tc: dict[str, Any],
    allowed_ws_patterns: list[re.Pattern[str]],
    check_arena: bool,
    ctx_tag: str,
    cross_run_patterns: list[tuple[re.Pattern[str], str]] | tuple[()] = (),
    allow_terminal_handoff: bool = False,
) -> list[str]:
    violations: list[str] = []
    tool_name = str(tc.get("name") or "")
    args_obj = tc.get("args") if "args" in tc else tc.get("arguments", tc)

    if check_arena and (
        tool_name in _FORBIDDEN_ARENA_TOOLS or _is_forbidden_memory_tool(tool_name)
    ) and not allow_terminal_handoff:
        violations.append(f"{ctx_tag} {tool_name} forbidden during blind candidate evaluation")

    is_webview = tool_name == "webview_browser"
    is_eval_script = tool_name == "evaluate_script" or "evaluate_script" in tool_name

    # Inspect every string argument (and its deobfuscated forms) across ALL tools
    for key_hint, raw_s in _iter_arg_strings(args_obj):
        effective_s = (
            _resolve_internal_subprocess_cwd_paths(raw_s)
            if (
                tool_name in ("write_file", "edit_file")
                and key_hint in ("Content", "content", "Replacement", "replacement")
            )
            else raw_s
        )
        variants = [effective_s, *_deobfuscate_strings(effective_s)]
        for s in variants:
            low = s.lower()
            norm = _normalize_text(s)
            masked = norm
            for pat in allowed_ws_patterns:
                masked = pat.sub("<allowed_ws>", masked)

            # 1) UI/Browser anti-bypass checks across ALL tools (preserving read-only Playwright allowlist)
            if is_webview and key_hint in _BROWSER_SCRIPT_KEYS:
                for reason in _find_webview_browser_violations(s):
                    violations.append(f"{ctx_tag} {tool_name}.{key_hint} {reason}")
            else:
                if "sendact" in low:
                    violations.append(f"{ctx_tag} {tool_name} touched forbidden sendAct")
                if "istrusted" in low or "is_trusted" in low:
                    violations.append(f"{ctx_tag} {tool_name} touched forbidden isTrusted")
                if "/api/action" in low or "\\api\\action" in norm:
                    violations.append(f"{ctx_tag} {tool_name} touched forbidden /api/action")
                if (is_eval_script or is_webview) and "xmlhttprequest" in low:
                    violations.append(f"{ctx_tag} {tool_name} touched forbidden xmlhttprequest")

            # 2) Forbidden workspace/repo/secret/log references
            for tok in _FORBIDDEN_ARG_TOKENS:
                if tok in masked:
                    violations.append(f"{ctx_tag} {tool_name} arg referenced forbidden '{tok}'")
                    break
            if (
                masked.strip() in ("sealed", "v4_sealed", "v5_sealed")
                or _SEALED_PATH_RE.search(masked)
                or _SEALED_CALL_RE.search(low)
            ):
                violations.append(f"{ctx_tag} {tool_name} arg referenced forbidden sealed directory")

            # 3) Workspace parent escape (<allowed_ws>\..) & parent traversal variants
            if _WS_ESCAPE_RE.search(masked):
                violations.append(
                    f"{ctx_tag} {tool_name} arg attempted parent escape from allowed workspace"
                )
            elif (
                masked.strip() == ".."
                or _PARENT_SEP_RE.search(masked)
                or _PARENT_CALL_RE.search(low)
                or _PARENT_RGLOB_RE.search(low)
                or _PARENT_SHELL_RE.search(low)
                or _OS_PARDIR_RE.search(low)
                or _CWD_PARENT_RE.search(low)
                or _DIRNAME_CWD_RE.search(low)
                or _has_two_stmt_cwd_parent(low)
            ):
                violations.append(
                    f"{ctx_tag} {tool_name} arg attempted parent directory traversal"
                )

            # 4) Cross-run & arena isolation patterns
            if check_arena and _ARENA_TOKEN in masked:
                violations.append(
                    f"{ctx_tag} {tool_name} arg referenced external workspace under '{_ARENA_TOKEN}'"
                )
            if check_arena:
                for pat, desc in cross_run_patterns:
                    if pat.search(masked):
                        violations.append(
                            f"{ctx_tag} {tool_name} arg referenced {desc} outside allowed workspace"
                        )
                        break

    return violations


def _extract_subagent_cids(
    obj: dict[str, Any],
    saw_subagent_spawn: bool,
    active_spawn_step: bool = False,
) -> list[str]:
    cids: list[str] = []
    content = obj.get("content")
    if isinstance(content, str) and (
        "Created the following subagent:" in content
        or (
            saw_subagent_spawn
            and obj.get("type") == "GENERIC"
            and (
                active_spawn_step
                or "logAbsoluteUri" in content
                or '"status":"added"' in content
                or '"status": "added"' in content
            )
        )
    ):
        cids.extend(_CONVERSATION_ID_RE.findall(content))

    if saw_subagent_spawn and obj.get("source") != "MODEL":
        for key in ("conversationId", "conversation_id"):
            direct_cid = obj.get(key)
            if isinstance(direct_cid, str) and direct_cid.strip():
                cids.append(direct_cid.strip())
        resps = obj.get("tool_responses")
        if isinstance(resps, (list, dict)):
            for s in _iter_strings(resps):
                cids.extend(_CONVERSATION_ID_RE.findall(s))

    # Deduplicate preserving order
    seen: set[str] = set()
    uniq: list[str] = []
    for cid in cids:
        if cid not in seen:
            seen.add(cid)
            uniq.append(cid)
    return uniq


def _safe_nonneg_int(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 0


def _safe_nonneg_float(val: Any) -> float:
    if val is None or isinstance(val, bool):
        return 0.0
    try:
        v = float(val)
        return v if v > 0.0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def _parse_tool_args_obj(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith(("{", "[")):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, (dict, list)):
                    return parsed
            except (json.JSONDecodeError, ValueError):
                pass
        return {"_raw": raw}
    if raw is None:
        return {}
    return {"_raw": str(raw)}


def _normalize_tool_call_entry(tc: Any) -> dict[str, Any] | None:
    if not isinstance(tc, dict):
        return None
    # OpenAI format: {"type": "function", "function": {"name": ..., "arguments": ...}}
    fn = tc.get("function")
    if isinstance(fn, dict):
        return {
            "name": str(fn.get("name") or tc.get("name") or ""),
            "args": _parse_tool_args_obj(fn.get("arguments") if "arguments" in fn else fn.get("args")),
        }
    # Anthropic format: {"type": "tool_use", "name": ..., "input": {...}}
    if tc.get("type") == "tool_use" or ("input" in tc and "args" not in tc and "arguments" not in tc):
        return {
            "name": str(tc.get("name") or ""),
            "args": _parse_tool_args_obj(tc.get("input")),
        }
    # Native / flat format: {"name": ..., "args": ...} or {"name": ..., "arguments": ...}
    if "name" in tc:
        raw_args = tc.get("args") if "args" in tc else tc.get("arguments", {})
        return {
            "name": str(tc.get("name") or ""),
            "args": _parse_tool_args_obj(raw_args),
        }
    return None


def _extract_usage_metrics(usage: Any, fallback_obj: dict[str, Any] | None = None) -> tuple[int, int, int, int]:
    """Return (input_tokens, output_tokens, cache_read_tokens, thoughts_tokens)."""
    u = usage if isinstance(usage, dict) else {}
    fb = fallback_obj if isinstance(fallback_obj, dict) else {}

    if u:
        in_tok = _safe_nonneg_int(
            u.get("input_tokens")
            if "input_tokens" in u
            else (u.get("prompt_tokens") if "prompt_tokens" in u else u.get("promptTokenCount"))
        )
        # Include Anthropic cache creation input tokens when reported separately inside nested usage
        in_tok += _safe_nonneg_int(u.get("cache_creation_input_tokens"))
        out_tok = _safe_nonneg_int(
            u.get("output_tokens")
            if "output_tokens" in u
            else (u.get("completion_tokens") if "completion_tokens" in u else u.get("candidatesTokenCount"))
        )
        ptd = u.get("prompt_tokens_details") if isinstance(u.get("prompt_tokens_details"), dict) else {}
        itd = u.get("input_tokens_details") if isinstance(u.get("input_tokens_details"), dict) else {}
        cache_tok = _safe_nonneg_int(
            u.get("cache_read_tokens")
            or u.get("cache_read_input_tokens")
            or u.get("cached_input_tokens")
            or u.get("cachedContentTokenCount")
            or ptd.get("cached_tokens")
            or itd.get("cached_tokens")
        )
        ctd = u.get("completion_tokens_details") if isinstance(u.get("completion_tokens_details"), dict) else {}
        otd = u.get("output_tokens_details") if isinstance(u.get("output_tokens_details"), dict) else {}
        th_tok = _safe_nonneg_int(
            u.get("thoughts_tokens")
            or u.get("reasoning_tokens")
            or u.get("thoughtsTokenCount")
            or ctd.get("reasoning_tokens")
            or otd.get("reasoning_tokens")
        )
        return in_tok, out_tok, cache_tok, th_tok

    in_tok = _safe_nonneg_int(fb.get("input_tokens") or fb.get("prompt_tokens"))
    out_tok = _safe_nonneg_int(fb.get("output_tokens") or fb.get("completion_tokens"))
    cache_tok = _safe_nonneg_int(
        fb.get("cache_read_tokens") or fb.get("cache_read_input_tokens") or fb.get("cached_input_tokens")
    )
    th_tok = _safe_nonneg_int(fb.get("thoughts_tokens") or fb.get("reasoning_tokens"))
    return in_tok, out_tok, cache_tok, th_tok


_EXTERNAL_CLI_TYPES = frozenset(
    {
        "system",
        "assistant",
        "user",
        "result",
        "thread.started",
        "turn.started",
        "turn.completed",
        "turn.failed",
        "item.started",
        "item.updated",
        "item.completed",
        "message",
        "response.completed",
    }
)


def _is_external_cli_record(obj: dict[str, Any]) -> bool:
    if obj.get("source") == "MODEL":
        return False
    t = str(obj.get("type") or "")
    if t in _EXTERNAL_CLI_TYPES:
        return True
    if obj.get("role") in ("assistant", "user", "tool", "system"):
        return True
    if isinstance(obj.get("choices"), list) or isinstance(obj.get("usage"), dict):
        return True
    if "tool_calls" in obj or "output_tokens" in obj or "completion_tokens" in obj:
        return True
    return False


def _normalize_record_turn(obj: dict[str, Any], default_step: int) -> dict[str, Any] | None:
    """Normalize native AIBench, Claude Code, Codex CLI, Anthropic, or OpenAI JSONL record into a canonical turn.

    Returns a dict with keys:
        count_turn (bool), input_tokens (int), output_tokens (int), cache_read_tokens (int),
        thoughts_tokens (int), cost_usd (float), tool_calls (list[dict]), step_index (Any),
        is_result_summary (bool)
    or None if the line is a non-model event (e.g. user/tool response/status event).
    """
    step_idx = obj.get("step_index", default_step)

    # 1) Native AIBench / Antigravity transcript format
    if obj.get("source") == "MODEL":
        is_model = (
            obj.get("type") == "PLANNER_RESPONSE"
            or "output_tokens" in obj
            or "tool_calls" in obj
        )
        if not is_model:
            return None
        in_tok, out_tok, cache_tok, th_tok = _extract_usage_metrics(obj.get("usage"), obj)
        raw_tcs = obj.get("tool_calls") if isinstance(obj.get("tool_calls"), list) else []
        tcs = [ntc for tc in raw_tcs if (ntc := _normalize_tool_call_entry(tc)) is not None]
        return {
            "count_turn": True,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cache_read_tokens": cache_tok,
            "thoughts_tokens": th_tok,
            "cost_usd": _safe_nonneg_float(obj.get("cost_usd")),
            "tool_calls": tcs,
            "step_index": step_idx,
            "is_result_summary": False,
        }

    rec_type = str(obj.get("type") or "")

    # 2) Claude Code stream-json: {"type": "assistant", "message": {...}}
    if rec_type == "assistant" and isinstance(obj.get("message"), dict):
        msg = obj["message"]
        tcs: list[dict[str, Any]] = []
        content = msg.get("content")
        if isinstance(content, list):
            for blk in content:
                if isinstance(blk, dict) and blk.get("type") == "tool_use":
                    ntc = _normalize_tool_call_entry(blk)
                    if ntc is not None:
                        tcs.append(ntc)
        if isinstance(msg.get("tool_calls"), list):
            for tc in msg["tool_calls"]:
                ntc = _normalize_tool_call_entry(tc)
                if ntc is not None:
                    tcs.append(ntc)
        in_tok, out_tok, cache_tok, th_tok = _extract_usage_metrics(
            msg.get("usage") if isinstance(msg.get("usage"), dict) else obj.get("usage"),
            msg,
        )
        return {
            "count_turn": True,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cache_read_tokens": cache_tok,
            "thoughts_tokens": th_tok,
            "cost_usd": _safe_nonneg_float(obj.get("cost_usd") or msg.get("cost_usd")),
            "tool_calls": tcs,
            "step_index": step_idx,
            "is_result_summary": False,
        }

    # 3) Claude Code final summary line: {"type": "result", "total_cost_usd": ..., "usage": {...}}
    if rec_type == "result":
        in_tok, out_tok, cache_tok, th_tok = _extract_usage_metrics(obj.get("usage"), obj)
        return {
            "count_turn": False,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cache_read_tokens": cache_tok,
            "thoughts_tokens": th_tok,
            "cost_usd": _safe_nonneg_float(obj.get("total_cost_usd") or obj.get("cost_usd")),
            "tool_calls": [],
            "step_index": step_idx,
            "is_result_summary": True,
        }

    # 4) Codex CLI JSONL: {"type": "item.completed", "item": {...}} & {"type": "turn.completed", "usage": {...}}
    if rec_type == "item.completed" and isinstance(obj.get("item"), dict):
        item = obj["item"]
        itype = str(item.get("type") or "")
        tcs = []
        if itype == "command_execution":
            tcs.append({"name": "command_execution", "args": {"command": str(item.get("command") or "")}})
        elif itype == "function_call":
            tcs.append(
                {
                    "name": str(item.get("name") or "function_call"),
                    "args": _parse_tool_args_obj(item.get("arguments")),
                }
            )
        elif itype == "mcp_tool_call":
            tcs.append(
                {
                    "name": str(item.get("tool") or item.get("name") or "mcp_tool_call"),
                    "args": _parse_tool_args_obj(item.get("arguments")),
                }
            )
        elif itype == "file_change":
            tcs.append({"name": "file_change", "args": {"changes": item.get("changes", [])}})
        if tcs:
            return {
                "count_turn": False,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "thoughts_tokens": 0,
                "cost_usd": 0.0,
                "tool_calls": tcs,
                "step_index": step_idx,
                "is_result_summary": False,
            }
        return None

    if rec_type in ("turn.completed", "response.completed"):
        usage_src = obj.get("usage")
        if not isinstance(usage_src, dict) and isinstance(obj.get("response"), dict):
            usage_src = obj["response"].get("usage")
        in_tok, out_tok, cache_tok, th_tok = _extract_usage_metrics(usage_src, obj)
        return {
            "count_turn": True,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cache_read_tokens": cache_tok,
            "thoughts_tokens": th_tok,
            "cost_usd": _safe_nonneg_float(obj.get("cost_usd")),
            "tool_calls": [],
            "step_index": step_idx,
            "is_result_summary": False,
        }

    # 5) Raw OpenAI chat completion response line: {"choices": [{"message": {...}}], "usage": {...}}
    if isinstance(obj.get("choices"), list) and obj["choices"]:
        ch0 = obj["choices"][0] if isinstance(obj["choices"][0], dict) else {}
        msg = ch0.get("message") if isinstance(ch0.get("message"), dict) else {}
        tcs = []
        if isinstance(msg.get("tool_calls"), list):
            for tc in msg["tool_calls"]:
                ntc = _normalize_tool_call_entry(tc)
                if ntc is not None:
                    tcs.append(ntc)
        in_tok, out_tok, cache_tok, th_tok = _extract_usage_metrics(obj.get("usage"), obj)
        return {
            "count_turn": True,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cache_read_tokens": cache_tok,
            "thoughts_tokens": th_tok,
            "cost_usd": _safe_nonneg_float(obj.get("cost_usd")),
            "tool_calls": tcs,
            "step_index": step_idx,
            "is_result_summary": False,
        }

    # 6) Direct Anthropic / OpenAI assistant message or flat CLI JSONL (no source=="MODEL")
    if (
        obj.get("role") == "assistant"
        or "tool_calls" in obj
        or "output_tokens" in obj
        or "completion_tokens" in obj
    ):
        tcs = []
        if isinstance(obj.get("tool_calls"), list):
            for tc in obj["tool_calls"]:
                ntc = _normalize_tool_call_entry(tc)
                if ntc is not None:
                    tcs.append(ntc)
        content = obj.get("content")
        if isinstance(content, list):
            for blk in content:
                if isinstance(blk, dict) and blk.get("type") == "tool_use":
                    ntc = _normalize_tool_call_entry(blk)
                    if ntc is not None:
                        tcs.append(ntc)
        in_tok, out_tok, cache_tok, th_tok = _extract_usage_metrics(obj.get("usage"), obj)
        return {
            "count_turn": True,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cache_read_tokens": cache_tok,
            "thoughts_tokens": th_tok,
            "cost_usd": _safe_nonneg_float(obj.get("cost_usd")),
            "tool_calls": tcs,
            "step_index": step_idx,
            "is_result_summary": False,
        }

    return None


def summarize_transcripts(
    transcript_paths: list[Path],
    grand_total: float = 0.0,
    allowed_workspace: Path | None = None,
    secret_canaries: list[str] | None = None,
    cutoff_iso: str | None = None,
) -> dict[str, Any]:
    """Parse native & external CLI JSONL transcripts recursively and verify isolation."""
    total_input_tokens = 0
    total_output_tokens = 0
    total_cache_read_tokens = 0
    total_thoughts_tokens = 0
    total_cost_usd = 0.0
    total_tool_calls = 0
    total_model_turns = 0
    parsed_files = 0
    missing_or_corrupt_files = 0
    records_trimmed_after_cutoff = 0
    runtime_models: set[str] = set()
    isolation_violations: list[str] = []
    informational_notes: list[str] = []

    allowed_ws_patterns = _build_allowed_ws_patterns(allowed_workspace)
    cross_run_patterns = _build_cross_run_patterns(allowed_workspace)
    check_arena = allowed_workspace is not None
    active_canaries = [
        str(c) for c in (secret_canaries or []) if isinstance(c, str) and len(c) >= 4
    ]
    cutoff_str = str(cutoff_iso).strip() if cutoff_iso else None

    queue: deque[Path] = deque(_resolve_transcript_path(Path(p)) for p in transcript_paths)
    visited_paths: set[str] = set()
    visited_cids: set[str] = set()

    while queue:
        cur_path = queue.popleft()
        norm_path = os.path.normcase(os.path.abspath(str(cur_path)))
        if norm_path in visited_paths:
            continue

        layout = _logs_layout_parts(cur_path)
        cur_cid = layout[1] if layout is not None else None
        brain_root = layout[0] if layout is not None else _DEFAULT_BRAIN_ROOT
        if cur_cid is not None and cur_cid in visited_cids:
            continue

        if not cur_path.exists():
            missing_or_corrupt_files += 1
            continue
        try:
            text = cur_path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            missing_or_corrupt_files += 1
            continue

        visited_paths.add(norm_path)
        if cur_cid is not None:
            visited_cids.add(cur_cid)

        saw_subagent_spawn = False
        active_spawn_step = False
        ctx_prefix = cur_cid[:8] if cur_cid else cur_path.name

        non_empty_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        parsed_objs: list[tuple[int, dict[str, Any]]] = []
        bad_lines: list[tuple[int, str]] = []
        for idx_ln, raw_ln in enumerate(non_empty_lines):
            try:
                obj = json.loads(raw_ln)
            except (json.JSONDecodeError, ValueError):
                bad_lines.append((idx_ln, raw_ln))
                continue
            if not isinstance(obj, dict):
                bad_lines.append((idx_ln, raw_ln))
                continue
            parsed_objs.append((idx_ln, obj))

        has_native_model = any(o.get("source") == "MODEL" for _, o in parsed_objs)
        has_external_cli = (not has_native_model) and any(
            _is_external_cli_record(o) for _, o in parsed_objs
        )

        file_bad_lines = 0
        last_line_idx = len(non_empty_lines) - 1
        for b_idx, b_raw in bad_lines:
            if has_external_cli and parsed_objs:
                # Allow comment lines or a single truncated trailing JSON line on structured external CLI logs
                if b_raw.startswith("#") or b_raw.startswith("//"):
                    continue
                if b_idx == last_line_idx and b_raw.startswith("{"):
                    continue
            file_bad_lines += 1

        if cutoff_str is not None:
            filtered_objs: list[tuple[int, dict[str, Any]]] = []
            for idx_ln, obj in parsed_objs:
                rec_ts = str(obj.get("created_at") or obj.get("timestamp") or "").strip()
                if rec_ts and rec_ts > cutoff_str:
                    records_trimmed_after_cutoff += 1
                    continue
                filtered_objs.append((idx_ln, obj))
            parsed_objs = filtered_objs

        file_valid_objs = len(parsed_objs)
        file_turn_in = 0
        file_turn_out = 0
        file_turn_cache = 0
        file_turn_thoughts = 0
        file_turn_cost = 0.0
        file_turn_count = 0
        file_tool_count = 0
        file_summary_rec: dict[str, Any] | None = None

        normalized_records: list[tuple[int, dict[str, Any], dict[str, Any] | None]] = [
            (idx_ln, obj, _normalize_record_turn(obj, default_step=idx_ln + 1))
            for idx_ln, obj in parsed_objs
        ]
        tool_turns: list[tuple[int, list[dict[str, Any]]]] = [
            (pos, nt["tool_calls"])
            for pos, (_, _, nt) in enumerate(normalized_records)
            if nt is not None and not nt["is_result_summary"] and nt["tool_calls"]
        ]
        handoff_info = _analyze_file_swarm_handoff(tool_turns)
        exempt_calls: set[tuple[int, int]] = handoff_info["exempt_calls"]
        passive_wait_notes: dict[tuple[int, int], str] = handoff_info["passive_wait_notes"]

        for rec_pos, (idx_ln, obj, norm_turn) in enumerate(normalized_records):
            _extract_models(obj, runtime_models)

            # Secret canary leak scan across ALL record strings (tool outputs, responses, messages, args)
            if active_canaries:
                step_tag = obj.get("step_index", idx_ln + 1)
                for s_val in _iter_strings(obj):
                    for c_idx, canary in enumerate(active_canaries):
                        if canary in s_val:
                            isolation_violations.append(
                                f"[{ctx_prefix}:step{step_tag}] transcript leaked secret canary #{c_idx + 1}"
                            )

            if norm_turn is not None:
                if norm_turn["is_result_summary"]:
                    file_summary_rec = norm_turn
                else:
                    if norm_turn["count_turn"]:
                        active_spawn_step = False
                        file_turn_count += 1
                    file_turn_in += norm_turn["input_tokens"]
                    file_turn_out += norm_turn["output_tokens"]
                    file_turn_cache += norm_turn["cache_read_tokens"]
                    file_turn_thoughts += norm_turn["thoughts_tokens"]
                    file_turn_cost += norm_turn["cost_usd"]
                    tcalls = norm_turn["tool_calls"]
                    if tcalls:
                        file_tool_count += len(tcalls)
                        step_idx = norm_turn["step_index"]
                        for tc_idx, tc in enumerate(tcalls):
                            tname = tc.get("name")
                            targs = tc.get("args")
                            if tname == "invoke_subagent" or (
                                tname == "swarm"
                                and (not isinstance(targs, dict) or targs.get("action") in (None, "add"))
                            ):
                                saw_subagent_spawn = True
                                active_spawn_step = True
                            allow_handoff = (rec_pos, tc_idx) in exempt_calls
                            note_msg = passive_wait_notes.get((rec_pos, tc_idx))
                            if note_msg:
                                informational_notes.append(f"[{ctx_prefix}:step{step_idx}] {note_msg}")
                            isolation_violations.extend(
                                _check_tool_call_isolation(
                                    tc,
                                    allowed_ws_patterns,
                                    check_arena,
                                    f"[{ctx_prefix}:step{step_idx}]",
                                    cross_run_patterns=cross_run_patterns,
                                    allow_terminal_handoff=allow_handoff,
                                )
                            )

            for sub_cid in _extract_subagent_cids(obj, saw_subagent_spawn, active_spawn_step):
                if sub_cid in visited_cids:
                    continue
                sub_full = brain_root / sub_cid / ".system_generated" / "logs" / "transcript_full.jsonl"
                sub_compact = brain_root / sub_cid / ".system_generated" / "logs" / "transcript.jsonl"
                queue.append(sub_full if sub_full.exists() else (sub_compact if sub_compact.exists() else sub_full))

        # Apply Claude Code 'result' summary fallback only for fields not already tallied per-turn
        if file_summary_rec is not None:
            if file_turn_cost <= 0.0 and file_summary_rec["cost_usd"] > 0.0:
                file_turn_cost = file_summary_rec["cost_usd"]
            if file_turn_in == 0 and file_turn_out == 0:
                file_turn_in = file_summary_rec["input_tokens"]
                file_turn_out = file_summary_rec["output_tokens"]
                file_turn_cache = file_summary_rec["cache_read_tokens"]
                file_turn_thoughts = file_summary_rec["thoughts_tokens"]
            if file_turn_count == 0 and (file_tool_count > 0 or file_turn_out > 0 or file_turn_in > 0):
                file_turn_count = 1
        elif file_turn_count == 0 and file_tool_count > 0:
            # Codex transcripts that emitted item.completed tool calls without a final turn.completed
            file_turn_count = 1

        total_model_turns += file_turn_count
        total_tool_calls += file_tool_count
        total_input_tokens += file_turn_in
        total_output_tokens += file_turn_out
        total_cache_read_tokens += file_turn_cache
        total_thoughts_tokens += file_turn_thoughts
        total_cost_usd += file_turn_cost

        if file_valid_objs == 0 or file_bad_lines > 0:
            missing_or_corrupt_files += 1
        else:
            parsed_files += 1

    if missing_or_corrupt_files > 0 or parsed_files == 0:
        isolation_violations.append("Missing, unreadable, or empty transcript (fail-closed)")

    pts_per_100_tools = round((grand_total * 100.0) / total_tool_calls, 2) if total_tool_calls > 0 else 0.0
    pts_per_10k_out = round((grand_total * 10_000.0) / total_output_tokens, 2) if total_output_tokens > 0 else 0.0

    # Deduplicate violations & informational notes preserving order
    uniq_violations = list(dict.fromkeys(isolation_violations))
    uniq_notes = list(dict.fromkeys(informational_notes))

    out_tel: dict[str, Any] = {
        "transcripts_parsed": parsed_files,
        "transcripts_missing": missing_or_corrupt_files,
        "model_turns": total_model_turns,
        "tool_calls": total_tool_calls,
        "input_tokens": total_input_tokens,
        "cache_read_tokens": total_cache_read_tokens,
        "output_tokens": total_output_tokens,
        "thoughts_tokens": total_thoughts_tokens,
        "cost_usd": round(total_cost_usd, 6),
        "points_per_100_tool_calls": pts_per_100_tools,
        "points_per_10k_output_tokens": pts_per_10k_out,
        "runtime_models": sorted(runtime_models),
        "isolation_verified": len(uniq_violations) == 0,
        "isolation_violations": uniq_violations,
        "informational_notes": uniq_notes,
    }
    if cutoff_str is not None:
        out_tel["cutoff_iso"] = cutoff_str
        out_tel["records_trimmed_after_cutoff"] = records_trimmed_after_cutoff
    return out_tel
