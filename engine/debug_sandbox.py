"""Low-IL In-Memory Package Overlay & Sandbox Execution Helpers for DEBUG Tasks."""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Any

from engine.common import is_reparse_or_symlink, safe_read_submission_text
from engine.sandbox_runner import build_isolated_boot_script
from engine.sandbox_win32 import run_low_il_batch


def _overlay_candidate_pkg(
    cand_dir: Path,
    original_files: dict[str, str],
) -> tuple[dict[str, str] | None, str | None]:
    """Overlay validated candidate Python package files onto the original baseline tree."""
    if not cand_dir.exists() or not cand_dir.is_dir():
        return None, "Submission directory missing"
    if is_reparse_or_symlink(cand_dir):
        return None, "Illegal symlink/reparse point in submission directory"
    # Require at least one submitted .py matching allowed package paths so unmodified/empty skips score 0
    merged = dict(original_files)
    submitted_count = 0
    for rel in original_files:
        rel_p = Path(rel)
        if ".." in rel_p.parts or rel_p.is_absolute():
            return None, f"Illegal path traversal in submission: {rel}"
        cur = cand_dir
        exists_target = True
        for idx, part in enumerate(rel_p.parts):
            cur = cur / part
            try:
                os.lstat(cur)
            except FileNotFoundError:
                exists_target = False
                break
            except OSError as exc:
                return None, f"Failed stating {rel}: {exc}"
            if is_reparse_or_symlink(cur):
                return None, f"Illegal path traversal/symlink in submission: {rel}"
            if idx == len(rel_p.parts) - 1 and not cur.is_file():
                return None, f"Submission path is not a regular file: {rel}"
        if not exists_target:
            continue
        text, rerr = safe_read_submission_text(cand_dir, rel, max_bytes=2_000_000)
        if rerr or text is None:
            return None, rerr or f"Failed reading {rel}"
        merged[rel] = text
        submitted_count += 1
    if submitted_count == 0:
        return None, f"No valid package files submitted under {cand_dir.name}"
    return merged, None


def make_isolated_debug_runner(import_stmt: str, call_expr: str) -> str:
    """Build a frame-walk-proof harness body executing candidate code on an isolated worker thread."""
    worker_src = (
        "def _run(cases):\n"
        f"    {import_stmt}\n"
        "    parts = []\n"
        "    for inp in cases:\n"
        "        try:\n"
        f"            out_v = {call_expr}\n"
        "            parts.append(_dumps({'case_id': inp['case_id'], 'ok': True, 'out': out_v}))\n"
        "            del out_v\n"
        "        except Exception as exc:\n"
        "            parts.append(_dumps({'case_id': inp['case_id'], 'ok': False, 'err': f'{type(exc).__name__}: {exc}'}))\n"
        "    return '[' + ','.join(parts) + ']'\n"
    )
    return (
        "_wns = {'__builtins__': __builtins__, '_dumps': json.dumps}\n"
        f"exec(compile({worker_src!r}, '<aibench_debug_worker>', 'exec'), _wns)\n"
        "_out_json = run_in_isolated_thread(_wns['_run'], _INIT_DATA)\n"
        "if type(_out_json) is not str:\n"
        "    raise TypeError('Isolated debug worker returned non-str')\n"
        "_PROTO_OUT.write(_NONCE_MARKER + _out_json + '\\n')\n"
        "_PROTO_OUT.flush()\n"
    )


def _run_debug_pkg_sandbox(
    pkg_files: dict[str, str],
    runner_body: str,
    init_data: Any,
    timeout_sec: int = 35,
) -> tuple[Any | None, str | None]:
    """Execute an in-memory MetaPathFinder debug package inside a Win32 Low-IL + JobObject sandbox."""
    nonce = secrets.token_hex(8)
    marker = f"__AIBENCH_DBG_{nonce}__:"
    boot_script = build_isolated_boot_script(
        harness_body=runner_body,
        mode="debug",
        interactive=False,
        marker=marker,
    )
    try:
        rc, out_txt, err_txt = run_low_il_batch(
            {
                "boot": boot_script,
                "pkg_files": pkg_files,
                "init": init_data,
                "marker": marker,
            },
            timeout_sec=timeout_sec,
        )
    except TimeoutError:
        return None, f"Safety timeout ({timeout_sec}s) exceeded"
    except Exception as exc:
        return None, f"Sandbox execution error: {exc}"
    if rc != 0:
        tail = (err_txt or out_txt or "Crash")[-360:]
        return None, f"Runtime/Sandbox error: {tail.strip()}"
    for ln in reversed(out_txt.splitlines()):
        if ln.startswith(marker):
            try:
                return json.loads(ln[len(marker):]), None
            except json.JSONDecodeError as exc:
                return None, f"Malformed sandbox output: {exc}"
    return None, "Candidate package produced no protocol output"


__all__ = [
    "_overlay_candidate_pkg",
    "make_isolated_debug_runner",
    "_run_debug_pkg_sandbox",
]
