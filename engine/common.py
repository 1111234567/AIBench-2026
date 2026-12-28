"""Shared pure-stdlib utilities for AIBench-2026.

Deduplicates deterministic RNG derivation, atomic JSON I/O, anti-symlink/junction
submission loaders, safe type coercions, and HTTP/oracle client helpers across the engine.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import threading
import urllib.parse
import urllib.request
from collections.abc import Iterable
from pathlib import Path
from typing import Any

# Win32 FILE_ATTRIBUTE_REPARSE_POINT bit (NTFS junctions, symlinks, mount points)
_WIN32_REPARSE_POINT_ATTR = 0x0400

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ============================================================================
# Deterministic RNG
# ============================================================================

def derive_rng(master_seed: str, tag: str) -> random.Random:
    """Derive a deterministic stdlib Random instance from SHA-256(master_seed::tag)."""
    digest = hashlib.sha256(f"{master_seed}::{tag}".encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


# ============================================================================
# JSON & Atomic File I/O
# ============================================================================

def load_json(path: Path | str, default: Any = None) -> Any:
    """Load JSON from disk using utf-8-sig, returning `default` if missing or invalid."""
    p = Path(path)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return default


def atomic_write_json(path: Path | str, data: Any, *, compact: bool = False) -> None:
    """Atomically write JSON to `path` via a unique sibling temp file and os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    if compact:
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    else:
        payload = json.dumps(data, indent=2, ensure_ascii=False)
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


# ============================================================================
# Anti-Symlink / Anti-Junction Confined Submission Loaders
# ============================================================================

def is_reparse_or_symlink(path: Path | str) -> bool:
    """Return True if `path` is a POSIX symlink, NTFS symlink, or Win32 reparse point/junction."""
    p = Path(path)
    try:
        if os.path.islink(p):
            return True
    except OSError:
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc):
        try:
            if is_junc(p):
                return True
        except OSError:
            return True
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs and bool(attrs & _WIN32_REPARSE_POINT_ATTR):
        return True
    return False


def _resolve_confined_submission_path(
    sub_dir: Path | str,
    rel_path: str | Path,
) -> tuple[Path | None, str]:
    """Validate that `sub_dir / rel_path` stays strictly inside `sub_dir` with zero links/junctions."""
    base = Path(sub_dir)
    raw_rel_str = str(rel_path)
    if not raw_rel_str or "\x00" in raw_rel_str:
        return None, "Invalid submission path"

    if is_reparse_or_symlink(base):
        return None, "Submission root is a symlink or reparse point"

    if not base.exists() or not base.is_dir():
        return None, "Submission file missing"

    rel_p = Path(rel_path)
    if ".." in rel_p.parts:
        return None, f"Path traversal rejected in submission: {rel_path}"

    if rel_p.is_absolute():
        try:
            rel_p = rel_p.relative_to(base)
        except ValueError:
            return None, f"Absolute path escapes submission directory: {rel_path}"
        if ".." in rel_p.parts:
            return None, f"Path traversal rejected in submission: {rel_path}"

    clean_parts = [part for part in rel_p.parts if part not in ("", ".")]
    if not clean_parts:
        return None, "Invalid submission path"

    # Walk every path component from base down to the target checking symlinks & Win32 reparse points
    cur = base
    for idx, part in enumerate(clean_parts):
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return None, "Submission file missing"
        except OSError as exc:
            return None, f"Submission path stat error: {exc}"

        if is_reparse_or_symlink(cur):
            return None, f"Symlink/reparse point rejected in submission: {rel_path}"

        is_last = idx == len(clean_parts) - 1
        if is_last and not cur.is_file():
            return None, f"Submission path is not a regular file: {rel_path}"
        _ = st

    try:
        base_resolved = base.resolve()
        target_resolved = cur.resolve()
    except OSError as exc:
        return None, f"Submission path resolution error: {exc}"

    if not target_resolved.is_relative_to(base_resolved) or target_resolved == base_resolved:
        return None, f"Resolved path escapes submission directory: {rel_path}"

    return target_resolved, ""


def safe_read_submission_text(
    sub_dir: Path | str,
    rel_path: str | Path,
    max_bytes: int = 2_000_000,
) -> tuple[str | None, str]:
    """Read a UTF-8 submission file safely, rejecting symlinks, NTFS junctions, escapes & oversize files.

    Returns (text, "") on success, or (None, error_message) on failure.
    """
    target, err = _resolve_confined_submission_path(sub_dir, rel_path)
    if err or target is None:
        return None, err or "Submission file missing"

    limit = max(0, int(max_bytes))
    try:
        st = os.lstat(target)
        if is_reparse_or_symlink(target):
            return None, f"Symlink/reparse point rejected in submission: {rel_path}"
        if st.st_size > limit:
            return None, f"Submission file exceeds size limit ({st.st_size} > {limit} bytes)"
        raw = target.read_bytes()
        if len(raw) > limit:
            return None, f"Submission file exceeds size limit ({len(raw)} > {limit} bytes)"
        return raw.decode("utf-8-sig"), ""
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"Submission read error: {exc}"


def safe_load_submission_json(
    sub_dir: Path | str,
    rel_path: str | Path,
    *,
    max_bytes: int = 16_000_000,
) -> tuple[Any | None, str]:
    """Load and parse a JSON submission file safely with anti-symlink/junction & boundary checks.

    Returns (parsed_obj, "") on success, or (None, error_message) on failure.
    """
    txt, err = safe_read_submission_text(sub_dir, rel_path, max_bytes=max_bytes)
    if err or txt is None:
        return None, err or "Submission file missing"
    try:
        return json.loads(txt), ""
    except (json.JSONDecodeError, ValueError) as exc:
        return None, f"JSON parse error: {exc}"


# ============================================================================
# Safe Type Coercions & Scoring Primitives
# ============================================================================

def safe_list(val: Any) -> list[Any]:
    """Return `val` as a list if list/tuple, else empty list."""
    if isinstance(val, list):
        return val
    if isinstance(val, tuple):
        return list(val)
    return []


def safe_dict(val: Any) -> dict[Any, Any]:
    """Return `val` if it is a dict, else empty dict."""
    if isinstance(val, dict):
        return val
    return {}


def safe_int(val: Any, default: int | None = None) -> int | None:
    """Safely convert `val` to int (rejecting booleans and non-finite floats)."""
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if not math.isfinite(val):
            return default
        return int(val)
    try:
        return int(val)
    except (TypeError, ValueError, OverflowError):
        return default


def safe_float(val: Any, default: float | None = None) -> float | None:
    """Safely convert `val` to a finite float (rejecting booleans, NaN, and Inf)."""
    if val is None or isinstance(val, bool):
        return default
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if math.isfinite(f) else default


def f1_score(pred: Iterable[Any] | None, gold: Iterable[Any] | None) -> float:
    """Compute exact set F1 score between `pred` and `gold` (1.0 when both empty)."""
    p = set(pred) if pred is not None else set()
    g = set(gold) if gold is not None else set()
    if not p and not g:
        return 1.0
    if not p or not g:
        return 0.0
    tp = len(p & g)
    return (2.0 * tp) / (len(p) + len(g))


# ============================================================================
# Localhost HTTP / Oracle Client Helpers (No-Proxy)
# ============================================================================

def no_proxy_opener() -> urllib.request.OpenerDirector:
    """Return shared urllib opener bypassing system HTTP/HTTPS proxies for localhost servers."""
    return _NO_PROXY_OPENER


def resolve_workspace_oracle_token(ws_dir: Path | None, explicit_token: str = "") -> str:
    """Resolve oracle bearer token from explicit arg, workspace/endpoint.json, or env var."""
    if explicit_token:
        return str(explicit_token).strip()
    if ws_dir is not None:
        ep = load_json(Path(ws_dir) / "endpoint.json")
        if isinstance(ep, dict):
            tok = str(ep.get("oracle_token") or "").strip()
            if tok:
                return tok
    return str(os.environ.get("AIBENCH_ORACLE_TOKEN", "")).strip()


def http_post_json(
    url: str,
    payload: dict[str, Any],
    timeout: float = 15.0,
    oracle_token: str = "",
) -> dict[str, Any]:
    """POST JSON to a local oracle/API endpoint bypassing proxies, attaching Bearer token if set."""
    target_url = str(url).rstrip("/")
    parsed = urllib.parse.urlsplit(target_url)
    if parsed.path in ("", "/"):
        target_url = target_url + "/api"
    tok = str(oracle_token or os.environ.get("AIBENCH_ORACLE_TOKEN", "")).strip()
    headers = {"Content-Type": "application/json", "Connection": "close"}
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    req = urllib.request.Request(
        target_url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))
