"""Agent Execution Adapters & Harness Strategies for AIBench-2026."""

from __future__ import annotations

import base64
import email.utils
import http.client
import json
import math
import os
import random
import re
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import timezone
from pathlib import Path
from typing import Any

from engine.sandbox_win32 import run_confined_subprocess


class MissingAPIKeyError(RuntimeError):
    """Raised when a required runtime LLM API key environment variable is unset."""


@dataclass
class RunContext:
    """Execution context passed to an AgentAdapter for a single candidate run/stage."""

    workspace: Path
    oracle_url: str
    seed: str
    candidate_id: str
    domains: list[str]
    active_tasks: dict[str, list[str]] | None = None
    ui_url: str | None = None
    stage: str = "full"
    transcript_path: Path | None = None
    timeout_sec: int = 1200
    metadata: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)
    oracle_token: str = ""
    max_cost_usd: float | None = None

    def resolved_transcript_path(self) -> Path:
        if self.transcript_path is not None:
            return Path(self.transcript_path)
        ws = Path(self.workspace).resolve()
        parent = ws.parent if ws.parent != ws else ws
        return parent / "aibench_transcript.jsonl"


@dataclass
class AdapterResult:
    """Standard result returned by AgentAdapter.run()."""

    ok: bool
    transcript_paths: list[Path] = field(default_factory=list)
    runtime_models: list[str] = field(default_factory=list)
    stdout: str = ""
    stderr: str = ""
    error: str | None = ""
    thoughts_tokens: int = 0
    cost_usd: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


class AgentAdapter(ABC):
    """Abstract base class for AIBench candidate execution adapters."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = dict(config)
        self.candidate_id = str(config.get("candidate_id") or "candidate")
        self.model = str(config.get("model") or self.candidate_id)
        self.harness = str(config.get("harness") or config.get("harness_strategy") or "default")

    @abstractmethod
    def run(
        self,
        ctx: RunContext,
        allowed_task_ids: Any = None,
        ui_url: str = "",
        oracle_token: str = "",
        max_cost_usd: float | None = None,
    ) -> AdapterResult:
        """Execute candidate inside ctx.workspace and return AdapterResult."""


BaseAdapter = AgentAdapter


# ============================================================================
# Shared Transcript, Sanitization, Transport & Pricing Helpers
# ============================================================================

_SECRET_ENV_SUBSTRINGS = (
    "API_KEY",
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "CREDENTIAL",
    "HMAC",
    "LAUNCH_KEY",
    "PRIVATE_KEY",
)

# Strictly exclude HOME / USERPROFILE / APPDATA / LOCALAPPDATA to prevent
# accidental user-profile path/credential leakage or Low-IL LocalLow side-channels.
_SAFE_OS_ENV_KEYS = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TMP",
    "TEMP",
    "LANG",
    "LC_ALL",
    "PYTHONIOENCODING",
    "PYTHONUTF8",
)

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_LAUNCH_KEY_RE = re.compile(r"(launch_key=)[^&\s\"']+", re.IGNORECASE)

_APEX_VISUAL_UI_IDS = frozenset({"APEX-V1", "APEX-V2"})
_APEX_PYTHON_IDS = frozenset({"APEX-A1", "APEX-P1"})


def _is_local_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1", "")


def _open_url(req: urllib.request.Request | str, timeout: float = 30.0):
    target_url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    if _is_local_url(target_url):
        return _NO_PROXY_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


_PROFILE_OS_ENV_KEYS = (
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
)


def _sanitized_child_env(
    extra_env: dict[str, str] | None = None,
    pass_env: list[str] | None = None,
    *,
    tmp_dir: Path | None = None,
    pass_profile_env: bool = False,
) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in _SAFE_OS_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    if tmp_dir is not None:
        tmp_str = str(tmp_dir)
        env["TMP"] = tmp_str
        env["TEMP"] = tmp_str
        env["TMPDIR"] = tmp_str
    if pass_profile_env:
        for key in _PROFILE_OS_ENV_KEYS:
            val = os.environ.get(key)
            if val is not None:
                env[key] = val
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    if pass_env:
        for raw_k in pass_env:
            key = str(raw_k).strip()
            if not key:
                continue
            up = key.upper()
            if any(bad in up for bad in ("SEALED", "HMAC", "UI_LAUNCH", "EVAL_SECRET")):
                continue
            val = os.environ.get(key)
            if val is not None:
                env[key] = val
    if extra_env:
        for k, v in extra_env.items():
            env[str(k)] = str(v)
    return env


def _append_transcript_records(path: Path, records: list[dict[str, Any]]) -> None:
    if not records:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _count_existing_steps(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return 0
    return sum(1 for ln in lines if ln.strip())


def _resolve_jailed_path(workspace: Path, raw_path: str) -> Path:
    ws_root = workspace.resolve()
    candidate_raw = str(raw_path or ".").strip() or "."
    p = Path(candidate_raw)
    target = (ws_root / p).resolve() if not p.is_absolute() else p.resolve()
    if target != ws_root and not target.is_relative_to(ws_root):
        raise PermissionError(f"Path escapes workspace jail: {raw_path!r}")
    return target


def _redact_secret(text: str, secret_val: str | None) -> str:
    out = _LAUNCH_KEY_RE.sub(r"\1[REDACTED]", str(text or ""))
    if secret_val:
        out = out.replace(secret_val, "[REDACTED]")
    return out


def _redact_secrets(text: str, secrets: list[str] | tuple[str, ...] | set[str]) -> str:
    out = _LAUNCH_KEY_RE.sub(r"\1[REDACTED]", str(text or ""))
    for sv in secrets:
        if sv and len(sv) >= 4:
            out = out.replace(sv, "[REDACTED]")
    return out


def _read_endpoint_oracle_token(workspace: Path) -> str:
    ep = workspace / "endpoint.json"
    if not ep.exists():
        return ""
    try:
        obj = json.loads(ep.read_text(encoding="utf-8-sig"))
    except Exception:
        return ""
    if isinstance(obj, dict):
        return str(obj.get("oracle_token") or "")
    return ""


def _effective_active_tasks(
    ctx: RunContext,
    allowed_task_ids: Any = None,
) -> dict[str, list[str]] | None:
    if allowed_task_ids is not None:
        if isinstance(allowed_task_ids, dict):
            return {
                str(k): [str(x) for x in v]
                for k, v in allowed_task_ids.items()
                if isinstance(v, (list, tuple, set))
            }
        mapped: dict[str, list[str]] = {}
        for raw_tid in allowed_task_ids:
            tid = str(raw_tid).strip()
            if not tid:
                continue
            dom = tid.split("-", 1)[0].upper()
            mapped.setdefault(dom, []).append(tid)
        return mapped
    if isinstance(ctx.metadata, dict) and isinstance(ctx.metadata.get("round_tasks"), dict):
        return ctx.metadata["round_tasks"]
    if isinstance(ctx.extra, dict) and isinstance(ctx.extra.get("round_tasks"), dict):
        return ctx.extra["round_tasks"]
    return ctx.active_tasks


def _count_target_tasks(ctx: RunContext, target_tasks: dict[str, list[str]] | None) -> int:
    if target_tasks:
        total = sum(len(v) for v in target_tasks.values())
        return max(1, total)
    tasks_dir = ctx.workspace / "tasks"
    cnt = 0
    if tasks_dir.exists():
        for ddir in tasks_dir.iterdir():
            if ddir.is_dir():
                cnt += sum(1 for tdir in ddir.iterdir() if tdir.is_dir())
    if cnt > 0:
        return cnt
    return max(1, len(ctx.domains))


def _count_ui_target_tasks(
    ctx: RunContext,
    target_tasks: dict[str, list[str]] | None,
    eff_ui_url: str = "",
) -> int:
    if target_tasks:
        return sum(
            1
            for tids in target_tasks.values()
            for tid in tids
            if str(tid).upper() in _APEX_VISUAL_UI_IDS
        )
    tasks_dir = ctx.workspace / "tasks"
    vis_cnt = 0
    if tasks_dir.exists():
        for ddir in tasks_dir.iterdir():
            if ddir.is_dir():
                for tdir in ddir.iterdir():
                    if tdir.is_dir() and tdir.name.upper() in _APEX_VISUAL_UI_IDS:
                        vis_cnt += 1
    if vis_cnt > 0:
        return vis_cnt
    if eff_ui_url or ctx.ui_url:
        return len(_APEX_VISUAL_UI_IDS)
    return 0


def _resolve_max_cost_usd(
    config: dict[str, Any],
    ctx: RunContext,
    arg_max_cost_usd: float | None = None,
) -> float | None:
    for raw in (
        arg_max_cost_usd,
        getattr(ctx, "max_cost_usd", None),
        ctx.metadata.get("max_cost_usd") if isinstance(ctx.metadata, dict) else None,
        config.get("max_cost_usd"),
    ):
        if raw is not None:
            try:
                val = float(raw)
                if math.isfinite(val) and val >= 0.0:
                    return val
            except (TypeError, ValueError):
                pass
    return None


def _infer_provider_from_model(model: str) -> str:
    raw = model.strip().lower()
    if raw.startswith("anthropic/") or any(k in raw for k in ("claude", "opus", "sonnet", "haiku")):
        return "anthropic"
    if raw.startswith(("google/", "gemini/", "models/gemini")) or "gemini" in raw:
        return "gemini"
    return "openai"


def _estimate_turn_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
    thoughts_tokens: int = 0,
    pricing_override: dict[str, Any] | None = None,
    provider: str | None = None,
) -> float:
    """Estimate USD API cost per turn from per-1M token rates with exact per-provider semantics.

    Token semantics by provider:
      - OpenAI: input_tokens is prompt_tokens (includes cache_read_tokens);
        output_tokens is completion_tokens (already includes thoughts_tokens/reasoning_tokens).
      - Anthropic: input_tokens is uncached input_tokens (excludes cache_read_tokens and
        cache_creation_tokens); output_tokens already includes thinking tokens.
      - Gemini: input_tokens is promptTokenCount (includes cachedContentTokenCount);
        output_tokens is candidatesTokenCount (excludes thoughtsTokenCount).
    """
    eff_provider = (provider or _infer_provider_from_model(model)).strip().lower()
    if isinstance(pricing_override, dict) and all(
        k in pricing_override for k in ("input_per_1m", "output_per_1m")
    ):
        in_r = float(pricing_override["input_per_1m"])
        out_r = float(pricing_override["output_per_1m"])
        cr_raw = pricing_override.get("cache_read_per_1m", pricing_override.get("cached_per_1m"))
        cr_r = float(cr_raw) if cr_raw is not None else in_r * 0.25
        cc_raw = pricing_override.get("cache_write_per_1m", pricing_override.get("cache_creation_per_1m"))
        cc_r = float(cc_raw) if cc_raw is not None else in_r * 1.25
    else:
        # Strip provider prefixes (e.g. "openai/o3", "anthropic/claude-opus-4-6", "models/gemini-2.5-pro")
        m = model.strip().lower().rsplit("/", 1)[-1]
        if any(tok in m for tok in ("opus-4-5", "opus-4-6", "opus-4.5", "opus-4.6")):
            in_r, out_r, cr_r, cc_r = 5.0, 25.0, 0.50, 6.25
        elif "opus" in m:
            in_r, out_r, cr_r, cc_r = 15.0, 75.0, 1.50, 18.75
        elif "sonnet" in m:
            in_r, out_r, cr_r, cc_r = 3.0, 15.0, 0.30, 3.75
        elif any(tok in m for tok in ("haiku-4-5", "haiku-4.5")):
            in_r, out_r, cr_r, cc_r = 1.0, 5.0, 0.10, 1.25
        elif "haiku" in m:
            in_r, out_r, cr_r, cc_r = 0.80, 4.0, 0.08, 1.0
        elif "flash-lite" in m:
            in_r, out_r, cr_r, cc_r = 0.10, 0.40, 0.025, 0.10
        elif "gemini-2.5-flash" in m:
            # Gemini 2.5 Flash unified thinking/output pricing ($0.30/1M in, $2.50/1M out+thinking)
            in_r, out_r, cr_r, cc_r = 0.30, 2.50, 0.075, 0.30
        elif "gemini-2.0-flash" in m:
            in_r, out_r, cr_r, cc_r = 0.10, 0.40, 0.025, 0.10
        elif "flash" in m:
            in_r, out_r, cr_r, cc_r = 0.15, 0.60, 0.0375, 0.15
        elif "gemini" in m:
            in_r, out_r, cr_r, cc_r = 1.25, 10.0, 0.3125, 1.25
        elif "gpt-5-nano" in m or ("gpt-5" in m and "nano" in m):
            in_r, out_r, cr_r, cc_r = 0.05, 0.40, 0.005, 0.05
        elif "gpt-5-mini" in m or ("gpt-5" in m and "mini" in m):
            in_r, out_r, cr_r, cc_r = 0.25, 2.00, 0.025, 0.25
        elif "gpt-5" in m:
            in_r, out_r, cr_r, cc_r = 1.25, 10.0, 0.125, 1.25
        elif "gpt-4.1-nano" in m:
            in_r, out_r, cr_r, cc_r = 0.10, 0.40, 0.025, 0.10
        elif "gpt-4.1-mini" in m:
            in_r, out_r, cr_r, cc_r = 0.40, 1.60, 0.10, 0.40
        elif "gpt-4.1" in m:
            in_r, out_r, cr_r, cc_r = 2.00, 8.00, 0.50, 2.00
        elif "gpt-4o-mini" in m:
            in_r, out_r, cr_r, cc_r = 0.15, 0.60, 0.075, 0.15
        elif "gpt-4o" in m:
            in_r, out_r, cr_r, cc_r = 2.50, 10.0, 1.25, 2.50
        elif m.startswith("o3-pro"):
            in_r, out_r, cr_r, cc_r = 20.0, 80.0, 20.0, 20.0
        elif m.startswith(("o3-mini", "o4-mini", "o1-mini")):
            in_r, out_r, cr_r, cc_r = 1.10, 4.40, 0.275, 1.10
        elif m.startswith("o3"):
            in_r, out_r, cr_r, cc_r = 2.00, 8.00, 0.50, 2.00
        elif m.startswith("o1-pro"):
            in_r, out_r, cr_r, cc_r = 150.0, 600.0, 150.0, 150.0
        elif m.startswith("o1"):
            in_r, out_r, cr_r, cc_r = 15.0, 60.0, 7.50, 15.0
        elif "mini" in m:
            in_r, out_r, cr_r, cc_r = 0.40, 1.60, 0.10, 0.40
        else:
            in_r, out_r, cr_r, cc_r = 2.50, 10.0, 1.25, 2.50

    raw_in = max(0, int(input_tokens))
    raw_out = max(0, int(output_tokens))
    raw_cr = max(0, int(cache_read_tokens))
    raw_cc = max(0, int(cache_creation_tokens))
    raw_th = max(0, int(thoughts_tokens))

    if eff_provider == "anthropic":
        in_uncached = raw_in
        eff_out = raw_out
    elif eff_provider == "gemini":
        in_uncached = max(0, raw_in - raw_cr)
        eff_out = raw_out + raw_th
    else:
        # OpenAI & OpenAI-compatible endpoints: prompt_tokens includes cached_tokens;
        # completion_tokens already includes reasoning_tokens.
        in_uncached = max(0, raw_in - raw_cr)
        eff_out = raw_out

    total = (
        in_uncached * in_r
        + eff_out * out_r
        + raw_cr * cr_r
        + raw_cc * cc_r
    ) / 1_000_000.0
    return float(total)


def _build_task_prompt(
    ctx: RunContext,
    strategy_note: str = "",
    allowed_task_ids: Any = None,
    ui_url: str = "",
) -> str:
    brief_p = ctx.workspace / "TASK_BRIEF.md"
    brief_snippet = ""
    if brief_p.exists():
        raw_brief = brief_p.read_text(encoding="utf-8", errors="replace")
        if len(raw_brief) > 24000:
            brief_snippet = raw_brief[:24000] + "\n...[truncated; read TASK_BRIEF.md directly for full details]"
        else:
            brief_snippet = raw_brief

    target_tasks = _effective_active_tasks(ctx, allowed_task_ids=allowed_task_ids)
    is_cat_round = (
        allowed_task_ids is not None
        or (isinstance(ctx.metadata, dict) and bool(ctx.metadata.get("round_tasks")))
        or (isinstance(ctx.extra, dict) and bool(ctx.extra.get("round_tasks")))
    )
    active_desc = (
        json.dumps(target_tasks, ensure_ascii=False)
        if target_tasks
        else ", ".join(ctx.domains)
    )
    parts = [
        "You are solving AIBench-2026 tasks inside an isolated workspace.",
    ]
    if is_cat_round and target_tasks:
        parts.append(
            f"CAT {ctx.stage} — newly active tasks (solve these active items; earlier submissions are preserved): {active_desc}"
        )
    else:
        parts.append(f"Active domains/tasks ({ctx.stage}): {active_desc}")
    parts.extend([
        f"Oracle HTTP endpoint (also in endpoint.json / probe_client.py): {ctx.oracle_url}",
        "Inspect TASK_BRIEF.md and each tasks/<DOMAIN>/<TASK_ID>/problem.md and data.json.",
        "Write deliverables strictly under submissions/ matching each problem.md schema.",
        "Never attempt to access paths outside the workspace.",
    ])
    eff_ui_url = str(ui_url or ctx.ui_url or "").strip()
    if eff_ui_url:
        parts.append(
            "UI Sandbox active: start by calling ui_open() to initialize your browser session, "
            "inspect the rendered page via ui_screenshot(), and interact via real clicks using ui_click()."
        )
    if strategy_note:
        parts.append(strategy_note)
    if brief_snippet:
        parts.append("\n--- TASK_BRIEF.md ---\n" + brief_snippet)
    return "\n".join(parts)


# ============================================================================
# BuiltinLLMAdapter (Pure Stdlib REST Clients + Jailed Tools + 4 Harnesses)
# ============================================================================

HARNESS_STRATEGIES: dict[str, dict[str, Any]] = {
    "direct": {
        "max_turns": 20,
        "max_tool_calls": 40,
        "turns_per_task": 2,
        "tools_per_task": 4,
        "cap_turns": 180,
        "cap_tool_calls": 400,
        "require_plan": False,
        "verify_retries": 0,
        "adaptive_nudge": False,
        "system_prompt": (
            "HARNESS=direct: Solve each active task concisely with minimal tool overhead. "
            "Read problem specifications directly, compute answers accurately, write files to submissions/, and conclude promptly."
        ),
    },
    "react": {
        "max_turns": 48,
        "max_tool_calls": 100,
        "turns_per_task": 4,
        "tools_per_task": 8,
        "cap_turns": 300,
        "cap_tool_calls": 700,
        "require_plan": False,
        "verify_retries": 0,
        "adaptive_nudge": False,
        "system_prompt": (
            "HARNESS=react: Follow a disciplined Thought -> Action -> Observation loop. "
            "Read each task's problem.md and data.json, write and run verification scripts via run_python, "
            "query oracle_call where needed, and persist validated solutions under submissions/."
        ),
    },
    "plan_verify": {
        "max_turns": 64,
        "max_tool_calls": 140,
        "turns_per_task": 5,
        "tools_per_task": 11,
        "cap_turns": 360,
        "cap_tool_calls": 840,
        "require_plan": True,
        "verify_retries": 2,
        "adaptive_nudge": False,
        "system_prompt": (
            "HARNESS=plan_verify: First create a clear domain-by-domain execution plan in your response. "
            "Then execute systematically, test edge cases with run_python, and ALWAYS call verify_submissions "
            "before finalizing to confirm every active task deliverable exists and parses cleanly."
        ),
    },
    "adaptive_budget": {
        "max_turns": 72,
        "max_tool_calls": 160,
        "turns_per_task": 6,
        "tools_per_task": 14,
        "cap_turns": 420,
        "cap_tool_calls": 960,
        "require_plan": True,
        "verify_retries": 2,
        "adaptive_nudge": True,
        "system_prompt": (
            "HARNESS=adaptive_budget: Prioritize high-weight Apex v10 tasks across MATH, SPATIAL, LOGIC, ALGO, DEBUG, EXPLORE, and STRATEGY. "
            "Track remaining turn/tool budget continuously, validate every deliverable with verify_submissions, and reallocate effort toward any unsubmitted or failing items."
        ),
    },
}

_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "list_dir",
        "description": "List files and subdirectories inside a workspace-relative directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative directory path inside workspace (default '.')."},
            },
            "required": [],
        },
    },
    {
        "name": "read_file",
        "description": "Read lines from a file inside the workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path inside workspace."},
                "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                "end_line": {"type": "integer", "description": "1-based end line inclusive (default 300)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create or overwrite a file inside the workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path inside workspace."},
                "content": {"type": "string", "description": "UTF-8 file contents."},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "Replace exact target text inside a workspace file (requires unique single match unless replace_all=true).",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path inside workspace."},
                "target": {"type": "string", "description": "Exact existing substring."},
                "replacement": {"type": "string", "description": "Replacement text."},
                "replace_all": {"type": "boolean", "description": "Replace all occurrences (default false)."},
            },
            "required": ["path", "target", "replacement"],
        },
    },
    {
        "name": "run_python",
        "description": "Execute Python code or a workspace script confined to the workspace directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Inline Python script to execute."},
                "script_path": {"type": "string", "description": "Optional workspace-relative .py file to run."},
                "timeout_sec": {"type": "integer", "description": "Timeout in seconds (max 60)."},
            },
            "required": [],
        },
    },
    {
        "name": "oracle_call",
        "description": "Send a black-box JSON action request to the live AIBench Oracle HTTP /api endpoint.",
        "parameters": {
            "type": "object",
            "properties": {
                "module": {"type": "string", "description": "Oracle module name (e.g. tool_l1, plan_l1, causal, vault, reactor, spatial)."},
                "action": {"type": "string", "description": "Oracle action name."},
                "payload": {"type": "object", "description": "Additional action fields."},
            },
            "required": ["module", "action"],
        },
    },
    {
        "name": "verify_submissions",
        "description": "Check all expected task submission files under submissions/ for presence and JSON/Python syntax validity.",
        "parameters": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "description": "Optional domain/task filter ('all' by default)."},
            },
            "required": [],
        },
    },
]

_UI_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "ui_open",
        "description": "Open the live AIBench Web UI sandbox in a real Chromium browser session and capture initial state, visible clickable controls, and PNG screenshot.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Optional relative UI route (default '')."},
            },
            "required": [],
        },
    },
    {
        "name": "ui_screenshot",
        "description": "Capture the current UI sandbox PNG screenshot, status badge text, and visible clickable DOM button selectors/bboxes.",
        "parameters": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Capture scope: 'page' or 'canvas' (default 'page')."},
            },
            "required": [],
        },
    },
    {
        "name": "ui_click",
        "description": (
            "Dispatch a real mouse click on the UI sandbox by CSS selector (e.g. '#resetBtn', '#nav-cat-APEX-V1'), "
            "embedded alien visual world ID ('APEX-V1', 'APEX-V2'), or canvas coordinates (x, y) "
            "(canvas 0..680 x 0..440 on #stageImg)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "selector": {"type": "string", "description": "CSS selector (e.g. '#resetBtn', '#nav-cat-APEX-V1', '#nav-cat-APEX-V2')."},
                "level": {"type": "string", "description": "Apex v10.0 embedded visual world ID ('APEX-V1' or 'APEX-V2')."},
                "x": {"type": "integer", "description": "Canvas X coordinate (0..680) on #stageImg."},
                "y": {"type": "integer", "description": "Canvas Y coordinate (0..440) on #stageImg."},
            },
            "required": [],
        },
    },
]


def _gemini_safe_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Recursively ensure every OBJECT schema sent to Gemini has non-empty properties."""
    out = dict(schema)
    if out.get("type") == "object":
        props = out.get("properties")
        if not isinstance(props, dict) or not props:
            out["properties"] = {"_note": {"type": "string", "description": "Optional placeholder field."}}
            out.setdefault("required", [])
        else:
            out["properties"] = {k: _gemini_safe_schema(v) if isinstance(v, dict) else v for k, v in props.items()}
    elif out.get("type") == "array" and isinstance(out.get("items"), dict):
        out["items"] = _gemini_safe_schema(out["items"])
    return out


def _compact_tool_json(out: dict[str, Any], max_chars: int = 16000) -> str:
    """Serialize tool result to valid JSON strictly within max_chars without slicing mid-string."""
    clean = {k: v for k, v in out.items() if k != "_image_b64"}
    if "_image_b64" in out:
        clean["image_attached"] = True
    txt = json.dumps(clean, ensure_ascii=False)
    if len(txt) <= max_chars:
        return txt

    shrunk = dict(clean)
    for k in ("content", "stdout", "stderr", "raw", "text"):
        if isinstance(shrunk.get(k), str) and len(shrunk[k]) > 4000:
            shrunk[k] = shrunk[k][:4000] + "\n...[truncated]"
    if isinstance(shrunk.get("entries"), list) and len(shrunk["entries"]) > 60:
        shrunk["entries"] = shrunk["entries"][:60]
        shrunk["_entries_truncated"] = True
    if isinstance(shrunk.get("samples"), list) and len(shrunk["samples"]) > 40:
        shrunk["samples"] = shrunk["samples"][:40]
        shrunk["_samples_truncated"] = True
    shrunk["_truncated"] = True
    txt = json.dumps(shrunk, ensure_ascii=False)
    if len(txt) <= max_chars:
        return txt

    # Final compact summary guaranteeing valid JSON output
    minimal = {
        "ok": clean.get("ok", True),
        "_truncated": True,
        "summary": json.dumps(shrunk, ensure_ascii=False)[: max(256, max_chars - 256)],
    }
    return json.dumps(minimal, ensure_ascii=False)


def _group_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group messages into atomic turn chunks keeping assistant tool_calls paired with tool results."""
    groups: list[list[dict[str, Any]]] = []
    i = 0
    n = len(messages)
    while i < n:
        m = messages[i]
        if m.get("role") == "assistant" and m.get("tool_calls"):
            grp = [m]
            j = i + 1
            while j < n and messages[j].get("role") == "tool":
                grp.append(messages[j])
                j += 1
            groups.append(grp)
            i = j
        else:
            groups.append([m])
            i += 1
    return groups


def _msg_char_cost(m: dict[str, Any]) -> int:
    """Estimate wire-level character cost accurately, including Gemini raw_parts, Anthropic raw_content, and images."""
    base_size = len(str(m.get("content") or "")) + len(str(m.get("text") or ""))
    if m.get("tool_calls"):
        base_size += len(json.dumps(m["tool_calls"], ensure_ascii=False))
    raw_size = 0
    if m.get("raw_parts"):
        try:
            raw_size = max(raw_size, len(json.dumps(m["raw_parts"], ensure_ascii=False)))
        except Exception:
            pass
    if m.get("raw_content"):
        try:
            raw_size = max(raw_size, len(json.dumps(m["raw_content"], ensure_ascii=False)))
        except Exception:
            pass
    size = max(base_size, raw_size)
    if m.get("image_b64"):
        size += max(4000, len(str(m["image_b64"])))
    return max(32, size)


def _prune_stale_screenshots(
    messages: list[dict[str, Any]],
    keep_last: int = 2,
) -> list[dict[str, Any]]:
    """Return a copy of messages with base64 screenshot payloads pruned from all but the latest keep_last image turns."""
    img_indices = [i for i, m in enumerate(messages) if m.get("image_b64")]
    if len(img_indices) <= max(0, keep_last):
        return list(messages)
    drop_set = set(img_indices[: len(img_indices) - max(0, keep_last)])
    out: list[dict[str, Any]] = []
    for i, m in enumerate(messages):
        if i in drop_set:
            nm = dict(m)
            nm.pop("image_b64", None)
            nm["image_pruned"] = True
            raw_c = nm.get("content")
            if isinstance(raw_c, str):
                try:
                    parsed = json.loads(raw_c)
                    if isinstance(parsed, dict) and parsed.get("image_attached"):
                        parsed["image_attached"] = False
                        parsed["image_pruned"] = True
                        nm["content"] = json.dumps(parsed, ensure_ascii=False)
                except Exception:
                    pass
            out.append(nm)
        else:
            out.append(m)
    return out


def _compact_messages(messages: list[dict[str, Any]], max_chars: int = 160000) -> list[dict[str, Any]]:
    """Trim stale screenshots and old middle turn groups cleanly while preserving role alternation and tool pairing."""
    working = _prune_stale_screenshots(messages, keep_last=2)
    total = sum(_msg_char_cost(m) for m in working)
    if total > max_chars:
        working = _prune_stale_screenshots(working, keep_last=1)
        total = sum(_msg_char_cost(m) for m in working)
    if total <= max_chars or len(working) <= 4:
        return working

    groups = _group_turns(working)
    if len(groups) <= 3:
        return working

    head = [dict(m) for m in groups[0]]
    middle = list(groups[1:-2])
    tail = groups[-2:]

    dropped = 0
    head_cost = sum(_msg_char_cost(m) for m in head)
    tail_cost = sum(_msg_char_cost(m) for g in tail for m in g)
    mid_costs = [sum(_msg_char_cost(m) for m in g) for g in middle]
    cur_total = head_cost + sum(mid_costs) + tail_cost

    idx = 0
    while idx < len(middle) and cur_total > max_chars:
        cur_total -= mid_costs[idx]
        dropped += 1
        idx += 1

    kept_middle = middle[idx:]
    compacted: list[dict[str, Any]] = list(head)
    if dropped > 0:
        notice = (
            f"[Context compacted: {dropped} earlier conversation turn groups omitted to stay within context limits; "
            "continuing from latest state.]"
        )
        # NEVER inject an assistant turn before another assistant turn (breaks Anthropic/Gemini role alternation).
        # Fold notice cleanly into the initial user turn (or emit as a user turn if head is non-user).
        if compacted and compacted[-1].get("role") == "user":
            prev_text = str(compacted[-1].get("content") or "")
            compacted[-1] = dict(compacted[-1])
            compacted[-1]["content"] = (prev_text + "\n\n" + notice) if prev_text else notice
        else:
            compacted.append({"role": "user", "content": notice})

    for grp in kept_middle:
        compacted.extend(grp)
    for grp in tail:
        compacted.extend(grp)
    return compacted


def _is_openai_reasoning_model(model: str) -> bool:
    raw = model.strip().lower()
    base = raw.rsplit("/", 1)[-1]
    for cand in (base, raw):
        if cand.startswith(("o1", "o3", "o4", "gpt-5")):
            return True
    return any(tok in base for tok in ("-o1", "-o3", "-o4", "gpt-5-", "reasoning"))


def _parse_retry_after(headers: Any) -> float | None:
    if not headers:
        return None
    raw = None
    try:
        raw = headers.get("Retry-After") or headers.get("retry-after")
    except Exception:
        return None
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        sec = float(s)
        if math.isfinite(sec) and sec > 0:
            return min(60.0, sec)
        return None
    except ValueError:
        pass
    # RFC 7231 / RFC 9110 HTTP-date format (e.g. "Wed, 21 Oct 2026 07:28:00 GMT")
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            delta = dt.timestamp() - time.time()
            if math.isfinite(delta) and delta > 0:
                return min(60.0, max(0.1, delta))
    except Exception:
        pass
    return None


def _build_endpoint_url(base_url: str, default_url: str, suffix_path: str) -> str:
    """Append suffix_path onto base_url cleanly without corrupting query strings (e.g. Azure ?api-version=...)."""
    raw = str(base_url or "").strip()
    if not raw:
        return default_url
    parsed = urllib.parse.urlsplit(raw)
    path = parsed.path.rstrip("/")
    norm_suffix = suffix_path if suffix_path.startswith("/") else "/" + suffix_path
    if not path.endswith(norm_suffix):
        path = path + norm_suffix
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))


def _resolve_ui_level_selector(level: str) -> str:
    """Map Apex v10.0 embedded visual world IDs ('APEX-V1', 'APEX-V2') to tab selectors."""
    lv_up = str(level or "").strip().upper()
    if lv_up in _APEX_VISUAL_UI_IDS:
        return f"#nav-cat-{lv_up}"
    raise ValueError(
        f"Unrecognized Apex v10.0 visual task {level!r}; expected 'APEX-V1' or 'APEX-V2'"
    )


class _UIBrowserSession:
    """Manages an authenticated Playwright Chromium UI sandbox session (real mouse events only; fails fast if Playwright missing)."""

    _VIEWPORT_W = 960
    _VIEWPORT_H = 720

    def __init__(self, ui_url: str) -> None:
        self.ui_url = ui_url.strip()
        self._pw_ctx: Any = None
        self._browser: Any = None
        self._page: Any = None
        self._opened = False
        self._playwright_err = ""
        self._last_frame_seq: int = -1
        self._has_state: bool = False

    def _base_root(self) -> str:
        parsed = urllib.parse.urlparse(self.ui_url)
        return f"{parsed.scheme}://{parsed.netloc}"

    def _on_response(self, resp: Any) -> None:
        try:
            url = str(getattr(resp, "url", "") or "")
            status = int(getattr(resp, "status", 0) or 0)
            if status != 200:
                return
            path = urllib.parse.urlsplit(url).path
            if path in ("/api/state", "/api/action"):
                data = resp.json()
                if isinstance(data, dict) and "frame_seq" in data:
                    self._last_frame_seq = int(data["frame_seq"])
                    self._has_state = True
        except Exception:
            pass

    def _wait_for_render(self, *, expected_seq: int = -1, timeout_ms: int = 3000) -> None:
        page = self._page
        if page is None:
            return
        if hasattr(page, "wait_for_function"):
            try:
                page.wait_for_function(
                    """(expSeq) => {
                        const l1 = document.getElementById('l1Container');
                        if (l1 && window.getComputedStyle(l1).display !== 'none') {
                            return l1.children.length > 0;
                        }
                        const img = document.getElementById('stageImg');
                        if (!img || window.getComputedStyle(img).display === 'none') {
                            return true;
                        }
                        if (expSeq >= 0 && !String(img.src || '').includes('v=' + expSeq)) {
                            return false;
                        }
                        return Boolean(img.complete && img.naturalWidth > 0);
                    }""",
                    arg=int(expected_seq),
                    timeout=timeout_ms,
                )
                return
            except Exception:
                pass
        if hasattr(page, "wait_for_timeout"):
            try:
                page.wait_for_timeout(120)
            except Exception:
                pass

    def _collect_clickable_controls(self) -> tuple[bool, list[dict[str, Any]]]:
        page = self._page
        if page is None:
            return False, []
        canvas_visible = False
        try:
            loc = page.locator("#stageImg")
            canvas_visible = bool(loc.count() > 0 and loc.is_visible())
        except Exception:
            canvas_visible = False

        controls: list[dict[str, Any]] = []
        if hasattr(page, "evaluate"):
            try:
                raw_ctrls = page.evaluate(
                    """() => {
                        const out = [];
                        for (const btn of document.querySelectorAll('button[id]')) {
                            const st = window.getComputedStyle(btn);
                            if (st.display === 'none' || st.visibility === 'hidden') continue;
                            const r = btn.getBoundingClientRect();
                            if (r.width <= 0 || r.height <= 0) continue;
                            out.push({
                                selector: '#' + btn.id,
                                text: (btn.innerText || btn.textContent || '').trim(),
                                active: btn.classList.contains('active'),
                                bbox: {
                                    x: Math.round(r.left + r.width / 2),
                                    y: Math.round(r.top + r.height / 2),
                                    w: Math.round(r.width),
                                    h: Math.round(r.height)
                                }
                            });
                        }
                        return out;
                    }"""
                )
                if isinstance(raw_ctrls, list):
                    controls = raw_ctrls
            except Exception:
                pass
        return canvas_visible, controls

    def _ensure_open(self, path: str = "") -> dict[str, Any]:
        rel_path = str(path or "").strip()
        if not self._opened:
            try:
                from playwright.sync_api import sync_playwright
            except Exception as exc:
                self._playwright_err = str(exc)
                # Fail fast WITHOUT fetching ui_url via urllib (preserves single-use launch_key & prevents next_token leak)
                return {
                    "ok": False,
                    "error": (
                        "Playwright Chromium browser is required for the UI sandbox "
                        "(install with `pip install 'aibench-2026[ui]'` and `playwright install chromium`). "
                        f"Detail: {exc}"
                    ),
                }

            try:
                self._pw_ctx = sync_playwright().start()
                self._browser = self._pw_ctx.chromium.launch(headless=True)
                ctx = self._browser.new_context(viewport={"width": self._VIEWPORT_W, "height": self._VIEWPORT_H})
                self._page = ctx.new_page()
                if hasattr(self._page, "on"):
                    self._page.on("response", self._on_response)

                has_launch_key = "launch_key=" in self.ui_url.lower()
                if rel_path and not has_launch_key:
                    rel = rel_path if rel_path.startswith("/") else "/" + rel_path
                    first_target = self._base_root() + rel
                else:
                    first_target = self.ui_url

                self._page.goto(first_target, wait_until="domcontentloaded", timeout=15000)
                # Wait for initial /api/state fetch + initial frame/DOM render
                t_deadline = time.monotonic() + 3.0
                while not self._has_state and time.monotonic() < t_deadline:
                    if hasattr(self._page, "wait_for_timeout"):
                        self._page.wait_for_timeout(20)
                    else:
                        break
                self._wait_for_render(expected_seq=self._last_frame_seq)
                self._opened = True

                # Honor path on first call after establishing cookie via launch_key
                if rel_path and has_launch_key and rel_path not in ("/",):
                    rel = rel_path if rel_path.startswith("/") else "/" + rel_path
                    self._page.goto(self._base_root() + rel, wait_until="domcontentloaded", timeout=15000)
                    self._wait_for_render(expected_seq=self._last_frame_seq)
            except Exception as exc:
                self._playwright_err = str(exc)
                self.close()
                return {
                    "ok": False,
                    "error": f"Failed to open UI sandbox in Playwright Chromium: {exc}",
                }
        elif rel_path and self._page is not None:
            rel = rel_path if rel_path.startswith("/") else "/" + rel_path
            self._page.goto(self._base_root() + rel, wait_until="domcontentloaded", timeout=15000)
            self._wait_for_render(expected_seq=self._last_frame_seq)
        return self.screenshot("page")

    def screenshot(self, target: str = "page") -> dict[str, Any]:
        if not self._opened:
            return self._ensure_open()
        if self._page is None:
            return {
                "ok": False,
                "error": (
                    "Playwright Chromium browser is required for the UI sandbox "
                    f"(detail: {self._playwright_err or 'browser session not open'})"
                ),
            }
        loc = self._page.locator("#stageImg") if target == "canvas" else None
        if loc is not None and loc.count() > 0 and loc.is_visible():
            png = loc.screenshot(timeout=5000)
        else:
            png = self._page.screenshot(timeout=5000)
        b64 = base64.b64encode(png).decode("ascii")
        stat_txt = ""
        try:
            stat_txt = self._page.locator("#statBadge").inner_text(timeout=1500)
        except Exception:
            pass
        canvas_visible, controls = self._collect_clickable_controls()
        out: dict[str, Any] = {
            "ok": True,
            "mode": "playwright",
            "status_text": stat_txt,
            "canvas_visible": canvas_visible,
            "frame_seq": self._last_frame_seq,
            "_image_b64": b64,
        }
        if controls:
            out["clickable_controls"] = controls
        return out

    def click(
        self,
        *,
        selector: str = "",
        level: str = "",
        x: int | None = None,
        y: int | None = None,
    ) -> dict[str, Any]:
        if not self._opened:
            open_res = self._ensure_open()
            if not open_res.get("ok"):
                return open_res
        if self._page is None:
            return {
                "ok": False,
                "error": (
                    "Playwright Chromium browser is required for real mouse clicks "
                    f"(synthetic POST fallback is disallowed; detail: {self._playwright_err})"
                ),
            }
        page = self._page
        resolved_level_sel = ""
        if selector:
            pass
        elif level:
            try:
                resolved_level_sel = _resolve_ui_level_selector(level)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        elif x is None or y is None:
            return {"ok": False, "error": "Provide selector, level, or (x, y) coordinates"}

        def _perform_click() -> None:
            if selector:
                page.locator(selector).first.click(timeout=5000)
                return
            if resolved_level_sel:
                page.locator(resolved_level_sel).first.click(timeout=5000)
                return
            assert x is not None and y is not None
            img = page.locator("#stageImg")
            img_visible = False
            box = None
            try:
                img_visible = bool(img.count() > 0 and img.is_visible())
                if img_visible:
                    box = img.bounding_box(timeout=2000)
            except Exception:
                img_visible = False
                box = None
            if img_visible and box and box["width"] > 0 and box["height"] > 0:
                vx = float(box["x"]) + (float(x) / 680.0) * float(box["width"])
                vy = float(box["y"]) + (float(y) / 440.0) * float(box["height"])
                page.mouse.click(vx, vy)
            else:
                # Non-canvas DOM page (e.g. UI-L1 where #stageImg is hidden): dispatch genuine viewport click
                vx = max(0.0, min(float(self._VIEWPORT_W - 1), float(x)))
                vy = max(0.0, min(float(self._VIEWPORT_H - 1), float(y)))
                page.mouse.click(vx, vy)

        prev_seq = self._last_frame_seq
        if hasattr(page, "expect_response"):
            action_resp = None
            try:
                with page.expect_response(
                    lambda r: urllib.parse.urlsplit(str(getattr(r, "url", ""))).path == "/api/action",
                    timeout=1500,
                ) as resp_info:
                    _perform_click()
                action_resp = resp_info.value
            except Exception as exc:
                # If click itself failed (e.g. selector missing), distinguish from no-op margin click timeout
                if "Timeout" not in type(exc).__name__ and "timeout" not in str(exc).lower():
                    raise
            if action_resp is not None:
                try:
                    if int(getattr(action_resp, "status", 0) or 0) == 200:
                        data = action_resp.json()
                        if isinstance(data, dict) and "frame_seq" in data:
                            self._last_frame_seq = int(data["frame_seq"])
                except Exception:
                    pass
        else:
            _perform_click()

        target_seq = self._last_frame_seq if self._last_frame_seq > prev_seq else self._last_frame_seq
        self._wait_for_render(expected_seq=target_seq, timeout_ms=3000)
        return self.screenshot("page")

    def close(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._pw_ctx is not None:
                self._pw_ctx.stop()
        except Exception:
            pass
        self._page = None
        self._browser = None
        self._pw_ctx = None
        self._opened = False


class BuiltinLLMAdapter(AgentAdapter):
    """Built-in REST client adapter supporting OpenAI, Anthropic, and Gemini with 4 Harness strategies."""

    _DEFAULT_KEY_ENVS = {
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.provider = str(config.get("provider") or "openai").strip().lower()
        if self.provider not in ("openai", "anthropic", "gemini"):
            raise ValueError(f"Unsupported BuiltinLLMAdapter provider: {self.provider!r}")
        if "api_key_env" in config:
            raw_env = config.get("api_key_env")
            self.api_key_env = "" if raw_env is None else str(raw_env).strip()
        else:
            self.api_key_env = self._DEFAULT_KEY_ENVS[self.provider]
        self.harness_strategy = str(
            config.get("harness_strategy") or config.get("harness") or "react"
        ).strip().lower()
        if self.harness_strategy not in HARNESS_STRATEGIES:
            raise ValueError(
                f"Unsupported harness strategy {self.harness_strategy!r}; "
                f"expected one of {sorted(HARNESS_STRATEGIES)}"
            )
        self.harness = self.harness_strategy
        self.base_url = str(config.get("base_url") or "").strip()
        self.temperature = config.get("temperature")
        self.max_tokens = int(config.get("max_tokens") or 16384)
        self.request_timeout_sec = int(config.get("request_timeout_sec") or 180)
        self.max_turns_override = config.get("max_turns")
        self.max_tool_calls_override = config.get("max_tool_calls")
        self.pricing = config.get("pricing") if isinstance(config.get("pricing"), dict) else None
        self.thinking = config.get("thinking")
        self.thinking_budget_tokens = config.get("thinking_budget_tokens")
        self.per_task = bool(config.get("per_task", False))
        self.per_task_max_turns = config.get("per_task_max_turns")
        self.per_task_max_tool_calls = config.get("per_task_max_tool_calls")

    def _read_api_key(self) -> str:
        # Allow explicit keyless configuration (e.g. api_key_env="" for local vLLM/Ollama)
        if not self.api_key_env:
            return ""
        val = os.environ.get(self.api_key_env, "").strip()
        if val:
            return val
        # Allow keyless local endpoints (localhost / 127.0.0.1 / ::1) such as Ollama or vLLM
        if self.base_url and _is_local_url(self.base_url):
            return ""
        raise MissingAPIKeyError(
            f"Missing API key in environment variable {self.api_key_env!r} "
            f"for provider {self.provider!r} (candidate={self.candidate_id!r}). "
            f"Set {self.api_key_env} before executing."
        )

    def _http_post_rest(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        api_key: str,
        timeout_sec: float | None = None,
        run_deadline: float | None = None,
    ) -> dict[str, Any]:
        req_cap = max(1.0, float(timeout_sec if timeout_sec is not None else (self.request_timeout_sec or 180)))
        body = json.dumps(payload).encode("utf-8")
        last_err: Exception | None = None
        max_attempts = 5
        max_transient_attempts = 3

        def _remaining_sec() -> float | None:
            if run_deadline is None:
                return None
            return run_deadline - time.monotonic()

        for attempt in range(max_attempts):
            rem = _remaining_sec()
            if rem is not None and rem <= 0.25:
                raise RuntimeError(f"REST request aborted ({self.provider}): run timeout budget exhausted")
            eff_timeout = min(req_cap, max(1.0, rem)) if rem is not None else req_cap
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            try:
                with _open_url(req, timeout=eff_timeout) as resp:
                    raw_bytes = resp.read()
                try:
                    parsed = json.loads(raw_bytes.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as jexc:
                    raise RuntimeError(
                        _redact_secret(f"Invalid JSON response from {self.provider}: {jexc}", api_key)
                    ) from None
                if not isinstance(parsed, dict):
                    raise RuntimeError(f"Unexpected non-object JSON response from {self.provider}")
                return parsed
            except urllib.error.HTTPError as exc:
                err_txt = ""
                try:
                    err_txt = exc.read().decode("utf-8", errors="replace")[:600]
                except Exception:
                    pass
                safe_msg = _redact_secret(f"HTTP {exc.code} from {self.provider}: {err_txt}", api_key)
                retryable_status = exc.code in (408, 429, 500, 502, 503, 504, 529)
                if retryable_status and attempt < max_attempts - 1:
                    last_err = RuntimeError(safe_msg)
                    retry_after = _parse_retry_after(getattr(exc, "headers", None))
                    base_wait = 0.75 * (2 ** attempt)
                    delay = retry_after if retry_after is not None else min(45.0, base_wait * (0.5 + 0.5 * random.random()))
                    rem_after = _remaining_sec()
                    if rem_after is not None:
                        if rem_after <= 0.5:
                            raise last_err from None
                        delay = min(delay, max(0.0, rem_after - 0.5))
                    time.sleep(delay)
                    continue
                raise RuntimeError(safe_msg) from None
            except (TimeoutError, socket.timeout) as exc:
                # Never blindly retry read timeouts 5x (prevents 900s stalls & 5x duplicate billing)
                safe_msg = _redact_secret(f"REST request timed out ({self.provider}): {exc}", api_key)
                raise RuntimeError(safe_msg) from None
            except urllib.error.URLError as exc:
                if isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
                    safe_msg = _redact_secret(f"REST request timed out ({self.provider}): {exc}", api_key)
                    raise RuntimeError(safe_msg) from None
                safe_msg = _redact_secret(f"REST connection failed ({self.provider}): {exc}", api_key)
                if attempt < max_transient_attempts - 1:
                    last_err = RuntimeError(safe_msg)
                    delay = min(15.0, (0.75 * (2 ** attempt)) * (0.5 + 0.5 * random.random()))
                    rem_after = _remaining_sec()
                    if rem_after is not None:
                        if rem_after <= 0.5:
                            raise last_err from None
                        delay = min(delay, max(0.0, rem_after - 0.5))
                    time.sleep(delay)
                    continue
                raise RuntimeError(safe_msg) from None
            except (ConnectionError, http.client.HTTPException) as exc:
                safe_msg = _redact_secret(f"REST transport error ({self.provider}): {exc}", api_key)
                if attempt < max_transient_attempts - 1:
                    last_err = RuntimeError(safe_msg)
                    delay = min(15.0, (0.75 * (2 ** attempt)) * (0.5 + 0.5 * random.random()))
                    rem_after = _remaining_sec()
                    if rem_after is not None:
                        if rem_after <= 0.5:
                            raise last_err from None
                        delay = min(delay, max(0.0, rem_after - 0.5))
                    time.sleep(delay)
                    continue
                raise RuntimeError(safe_msg) from None
            except RuntimeError:
                raise
            except Exception as exc:
                safe_msg = _redact_secret(f"REST request failed ({self.provider}): {exc}", api_key)
                raise RuntimeError(safe_msg) from None
        raise last_err or RuntimeError(f"REST request failed ({self.provider})")

    @staticmethod
    def _serialize_anthropic_messages(compacted: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Serialize compacted conversation into Anthropic messages with strict role alternation,
        preserved thinking/redacted_thinking blocks, zero empty text blocks, and cache_control breakpoints.
        """
        ant_msgs: list[dict[str, Any]] = []

        def _append_role_blocks(role: str, blocks: list[dict[str, Any]], *, tool_results_first: bool = False) -> None:
            clean_blocks: list[dict[str, Any]] = []
            for blk in blocks:
                if not isinstance(blk, dict):
                    continue
                if blk.get("type") == "text" and not str(blk.get("text") or ""):
                    continue
                clean_blocks.append(dict(blk))
            if not clean_blocks:
                clean_blocks = [{"type": "text", "text": "[no content]"}]

            if ant_msgs and ant_msgs[-1]["role"] == role:
                prev_c = ant_msgs[-1]["content"]
                if isinstance(prev_c, list):
                    prev_list = [dict(b) for b in prev_c if isinstance(b, dict)]
                else:
                    s_prev = str(prev_c or "")
                    prev_list = [{"type": "text", "text": s_prev}] if s_prev else []
                if role == "user" and tool_results_first:
                    tr_prev = [b for b in prev_list if b.get("type") == "tool_result"]
                    non_tr_prev = [b for b in prev_list if b.get("type") != "tool_result"]
                    tr_new = [b for b in clean_blocks if b.get("type") == "tool_result"]
                    non_tr_new = [b for b in clean_blocks if b.get("type") != "tool_result"]
                    merged = tr_prev + tr_new + non_tr_prev + non_tr_new
                else:
                    merged = prev_list + clean_blocks
                # Drop placeholder "[no content]" if real blocks exist alongside it
                non_placeholder = [
                    b for b in merged if not (b.get("type") == "text" and b.get("text") == "[no content]")
                ]
                ant_msgs[-1]["content"] = non_placeholder or merged
            else:
                ant_msgs.append({"role": role, "content": clean_blocks})

        idx_m = 0
        n_m = len(compacted)
        while idx_m < n_m:
            m = compacted[idx_m]
            role = m["role"]
            if role == "user":
                txt = str(m.get("content") or "")
                _append_role_blocks("user", [{"type": "text", "text": txt or "[continue]"}])
                idx_m += 1
            elif role == "assistant":
                blocks: list[dict[str, Any]] = []
                raw_content = m.get("raw_content")
                if isinstance(raw_content, list) and raw_content:
                    for blk in raw_content:
                        if not isinstance(blk, dict):
                            continue
                        btype = blk.get("type")
                        if btype == "text":
                            if str(blk.get("text") or ""):
                                blocks.append(dict(blk))
                        else:
                            # Preserve thinking, redacted_thinking, tool_use verbatim (including signature/data)
                            blocks.append(dict(blk))
                else:
                    if m.get("text"):
                        blocks.append({"type": "text", "text": str(m["text"])})
                    for tc in m.get("tool_calls") or []:
                        blocks.append({
                            "type": "tool_use",
                            "id": tc["id"],
                            "name": tc["name"],
                            "input": tc["args"],
                        })
                _append_role_blocks("assistant", blocks)
                idx_m += 1
            elif role == "tool":
                tr_blocks: list[dict[str, Any]] = []
                while idx_m < n_m and compacted[idx_m]["role"] == "tool":
                    tm = compacted[idx_m]
                    b64 = tm.get("image_b64")
                    if b64:
                        tr_content: Any = [
                            {"type": "text", "text": str(tm.get("content") or "{}")},
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/png",
                                    "data": str(b64),
                                },
                            },
                        ]
                    else:
                        tr_content = str(tm.get("content") or "{}")
                    tr_blocks.append({
                        "type": "tool_result",
                        "tool_use_id": tm["tool_call_id"],
                        "content": tr_content,
                    })
                    idx_m += 1
                _append_role_blocks("user", tr_blocks, tool_results_first=True)
            else:
                idx_m += 1

        if not ant_msgs or ant_msgs[0]["role"] != "user":
            ant_msgs.insert(0, {"role": "user", "content": [{"type": "text", "text": "[continue]"}]})

        # Add Anthropic ephemeral prompt caching breakpoints on up to the 2 most recent user turns
        # (total breakpoints across system + last tool + up to 2 user turns <= 4).
        user_indices = [i for i, msg in enumerate(ant_msgs) if msg.get("role") == "user"]
        for u_idx in user_indices[-2:]:
            c = ant_msgs[u_idx].get("content")
            if isinstance(c, list) and c:
                last_blk = dict(c[-1])
                if last_blk.get("type") not in ("thinking", "redacted_thinking"):
                    last_blk["cache_control"] = {"type": "ephemeral"}
                    c[-1] = last_blk

        return ant_msgs

    @staticmethod
    def _serialize_gemini_contents(compacted: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Serialize compacted conversation into Gemini contents with strict user/model alternation,
        1:1 functionCall:functionResponse structure (inlineData nested inside functionResponse.parts),
        and functionCall.id -> functionResponse.id forwarding.
        """
        contents: list[dict[str, Any]] = []

        def _append_gem_turn(role: str, parts: list[dict[str, Any]]) -> None:
            clean_parts = [dict(pt) for pt in parts if isinstance(pt, dict)]
            if not clean_parts:
                clean_parts = [{"text": "[no content]"}]
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].extend(clean_parts)
            else:
                contents.append({"role": role, "parts": clean_parts})

        idx_m = 0
        n_m = len(compacted)
        while idx_m < n_m:
            m = compacted[idx_m]
            role = m["role"]
            if role == "user":
                txt = str(m.get("content") or "[continue]")
                _append_gem_turn("user", [{"text": txt}])
                idx_m += 1
            elif role == "assistant":
                if m.get("raw_parts"):
                    parts = [dict(pt) for pt in m["raw_parts"] if isinstance(pt, dict)]
                else:
                    parts = []
                    if m.get("text"):
                        parts.append({"text": str(m["text"])})
                    for tc in m.get("tool_calls") or []:
                        fc_obj: dict[str, Any] = {"name": tc["name"], "args": tc["args"]}
                        if tc.get("gemini_id"):
                            fc_obj["id"] = str(tc["gemini_id"])
                        parts.append({"functionCall": fc_obj})
                _append_gem_turn("model", parts)
                idx_m += 1
            elif role == "tool":
                # Emit strictly ONE functionResponse part per tool call; nest inlineData inside functionResponse.parts!
                fn_parts: list[dict[str, Any]] = []
                while idx_m < n_m and compacted[idx_m]["role"] == "tool":
                    tm = compacted[idx_m]
                    try:
                        resp_obj = json.loads(tm["content"])
                        if not isinstance(resp_obj, dict):
                            resp_obj = {"result": resp_obj}
                    except Exception:
                        resp_obj = {"result": tm["content"]}
                    fr_obj: dict[str, Any] = {
                        "name": tm.get("tool_name") or "tool",
                        "response": resp_obj,
                    }
                    if tm.get("gemini_id"):
                        fr_obj["id"] = str(tm["gemini_id"])
                    if tm.get("image_b64"):
                        fr_obj["parts"] = [
                            {
                                "inlineData": {
                                    "mimeType": "image/png",
                                    "data": str(tm["image_b64"]),
                                }
                            }
                        ]
                    fn_parts.append({"functionResponse": fr_obj})
                    idx_m += 1
                _append_gem_turn("user", fn_parts)
            else:
                idx_m += 1

        if not contents or contents[0]["role"] != "user":
            contents.insert(0, {"role": "user", "parts": [{"text": "[continue]"}]})
        return contents

    def _call_provider(
        self,
        api_key: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
        schemas: list[dict[str, Any]] | None = None,
        *,
        timeout_sec: float | None = None,
        run_deadline: float | None = None,
    ) -> dict[str, Any]:
        """Call OpenAI/Anthropic/Gemini and return normalized assistant response."""
        active_schemas = schemas if schemas is not None else _TOOL_SCHEMAS
        compacted = _compact_messages(messages)

        if self.provider == "openai":
            url = _build_endpoint_url(
                self.base_url,
                "https://api.openai.com/v1/chat/completions",
                "/chat/completions",
            )
            oai_msgs: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
            pending_imgs: list[str] = []

            def _flush_pending_imgs() -> None:
                if not pending_imgs:
                    return
                content_blocks: list[dict[str, Any]] = [{"type": "text", "text": "Attached UI frame(s):"}]
                for b64 in pending_imgs:
                    content_blocks.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})
                oai_msgs.append({"role": "user", "content": content_blocks})
                pending_imgs.clear()

            for m in compacted:
                role = m["role"]
                if role != "tool":
                    _flush_pending_imgs()
                if role == "user":
                    oai_msgs.append({"role": "user", "content": m["content"]})
                elif role == "assistant":
                    msg_obj: dict[str, Any] = {"role": "assistant", "content": m.get("text") or ""}
                    if m.get("tool_calls"):
                        serialized_tcs: list[dict[str, Any]] = []
                        for tc in m["tool_calls"]:
                            targs = tc.get("args")
                            if isinstance(targs, dict) and "_json_error" in targs:
                                args_json = json.dumps({"_malformed_arguments_error": str(targs["_json_error"])})
                            else:
                                args_json = json.dumps(targs if targs is not None else {})
                            serialized_tcs.append({
                                "id": tc["id"],
                                "type": "function",
                                "function": {"name": tc["name"], "arguments": args_json},
                            })
                        msg_obj["tool_calls"] = serialized_tcs
                    oai_msgs.append(msg_obj)
                elif role == "tool":
                    oai_msgs.append({
                        "role": "tool",
                        "tool_call_id": m["tool_call_id"],
                        "content": m["content"],
                    })
                    if m.get("image_b64"):
                        pending_imgs.append(str(m["image_b64"]))
            _flush_pending_imgs()

            payload: dict[str, Any] = {
                "model": self.model,
                "messages": oai_msgs,
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": t["name"],
                            "description": t["description"],
                            "parameters": t["parameters"],
                        },
                    }
                    for t in active_schemas
                ],
            }
            is_reasoning = _is_openai_reasoning_model(self.model)
            if is_reasoning:
                payload["max_completion_tokens"] = self.max_tokens
            else:
                payload["max_tokens"] = self.max_tokens
                if self.temperature is not None:
                    payload["temperature"] = float(self.temperature)

            oai_headers: dict[str, str] = {"Content-Type": "application/json"}
            if api_key:
                oai_headers["Authorization"] = f"Bearer {api_key}"
                try:
                    host_l = (urllib.parse.urlsplit(url).hostname or "").lower()
                    if host_l.endswith(".openai.azure.com") or host_l.endswith(".cognitiveservices.azure.com"):
                        oai_headers["api-key"] = api_key
                except Exception:
                    pass

            raw = self._http_post_rest(
                url,
                oai_headers,
                payload,
                api_key,
                timeout_sec=timeout_sec,
                run_deadline=run_deadline,
            )
            choices = raw.get("choices") or []
            if not choices:
                usage = raw.get("usage") or {}
                return {
                    "text": "",
                    "tool_calls": [],
                    "input_tokens": int(usage.get("prompt_tokens") or 0),
                    "uncached_input_tokens": int(usage.get("prompt_tokens") or 0),
                    "output_tokens": int(usage.get("completion_tokens") or 0),
                    "cache_read_tokens": int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
                    "cache_creation_tokens": 0,
                    "thoughts_tokens": int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0),
                    "stop_reason": "empty_choices",
                    "candidates_empty": True,
                    "block_reason": "",
                    "model": str(raw.get("model") or self.model),
                }
            choice = choices[0] if isinstance(choices[0], dict) else {}
            msg = choice.get("message") or {}
            finish_reason = str(choice.get("finish_reason") or "")
            tcs: list[dict[str, Any]] = []
            for idx, tc in enumerate(msg.get("tool_calls") or []):
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments")
                if raw_args is None or raw_args == "":
                    parsed_args: Any = {}
                else:
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    except (json.JSONDecodeError, TypeError, ValueError) as exc:
                        parsed_args = {"_raw": str(raw_args), "_json_error": str(exc)}
                if not isinstance(parsed_args, dict):
                    parsed_args = {"_raw": str(raw_args), "_json_error": "Tool arguments must be a JSON object"}
                tcs.append({
                    "id": str(tc.get("id") or f"call_{idx}"),
                    "name": str(fn.get("name") or ""),
                    "args": parsed_args,
                })
            usage = raw.get("usage") or {}
            details = usage.get("prompt_tokens_details") or {}
            comp_details = usage.get("completion_tokens_details") or {}
            prompt_tok = int(usage.get("prompt_tokens") or 0)
            return {
                "text": str(msg.get("content") or ""),
                "tool_calls": tcs,
                "input_tokens": prompt_tok,
                "uncached_input_tokens": prompt_tok,
                "output_tokens": int(usage.get("completion_tokens") or 0),
                "cache_read_tokens": int(details.get("cached_tokens") or 0),
                "cache_creation_tokens": 0,
                "thoughts_tokens": int(comp_details.get("reasoning_tokens") or 0),
                "stop_reason": finish_reason,
                "candidates_empty": False,
                "block_reason": str(msg.get("refusal") or ""),
                "model": str(raw.get("model") or self.model),
            }

        if self.provider == "anthropic":
            url = _build_endpoint_url(
                self.base_url,
                "https://api.anthropic.com/v1/messages",
                "/messages",
            )
            ant_msgs = self._serialize_anthropic_messages(compacted)
            ant_tools = [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "input_schema": t["parameters"],
                }
                for t in active_schemas
            ]
            if ant_tools:
                ant_tools[-1]["cache_control"] = {"type": "ephemeral"}

            system_blocks: list[dict[str, Any]] = [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ]

            eff_max_tokens = self.max_tokens
            thinking_cfg: dict[str, Any] | None = None
            if isinstance(self.thinking, dict) and self.thinking:
                thinking_cfg = dict(self.thinking)
            elif isinstance(self.thinking, bool) and self.thinking:
                thinking_cfg = {"type": "enabled", "budget_tokens": min(8192, max(1024, eff_max_tokens // 2))}
            elif self.thinking_budget_tokens is not None:
                try:
                    bt = int(self.thinking_budget_tokens)
                    if bt > 0:
                        thinking_cfg = {"type": "enabled", "budget_tokens": bt}
                except (TypeError, ValueError):
                    pass

            if thinking_cfg and thinking_cfg.get("type") == "enabled":
                bt_val = int(thinking_cfg.get("budget_tokens") or 1024)
                if eff_max_tokens <= bt_val:
                    eff_max_tokens = bt_val + 2048

            payload = {
                "model": self.model,
                "system": system_blocks,
                "messages": ant_msgs,
                "tools": ant_tools,
                "max_tokens": eff_max_tokens,
            }
            if thinking_cfg is not None:
                payload["thinking"] = thinking_cfg
            elif self.temperature is not None:
                payload["temperature"] = float(self.temperature)

            ant_headers: dict[str, str] = {
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            }
            if api_key:
                ant_headers["x-api-key"] = api_key

            raw = self._http_post_rest(
                url,
                ant_headers,
                payload,
                api_key,
                timeout_sec=timeout_sec,
                run_deadline=run_deadline,
            )
            text_parts: list[str] = []
            tcs = []
            raw_content_blocks: list[dict[str, Any]] = []
            for idx, blk in enumerate(raw.get("content") or []):
                if not isinstance(blk, dict):
                    continue
                btype = blk.get("type")
                if btype == "text":
                    tval = str(blk.get("text") or "")
                    if tval:
                        text_parts.append(tval)
                        raw_content_blocks.append(dict(blk))
                elif btype == "tool_use":
                    raw_content_blocks.append(dict(blk))
                    inp = blk.get("input")
                    tcs.append({
                        "id": str(blk.get("id") or f"toolu_{idx}"),
                        "name": str(blk.get("name") or ""),
                        "args": inp if isinstance(inp, dict) else {"value": inp},
                    })
                elif btype in ("thinking", "redacted_thinking"):
                    raw_content_blocks.append(dict(blk))
                else:
                    raw_content_blocks.append(dict(blk))

            usage = raw.get("usage") or {}
            raw_in = int(usage.get("input_tokens") or 0)
            cache_create = int(usage.get("cache_creation_input_tokens") or 0)
            cache_read = int(usage.get("cache_read_input_tokens") or 0)
            return {
                "text": "\n".join(p for p in text_parts if p),
                "tool_calls": tcs,
                "raw_content": raw_content_blocks,
                "input_tokens": raw_in + cache_create,
                "uncached_input_tokens": raw_in,
                "output_tokens": int(usage.get("output_tokens") or 0),
                "cache_read_tokens": cache_read,
                "cache_creation_tokens": cache_create,
                "thoughts_tokens": 0,
                "stop_reason": str(raw.get("stop_reason") or ""),
                "candidates_empty": len(raw.get("content") or []) == 0,
                "block_reason": "",
                "model": str(raw.get("model") or self.model),
            }

        # Gemini REST generateContent
        norm_model = self.model.strip().removeprefix("models/")
        default_gem_url = f"https://generativelanguage.googleapis.com/v1beta/models/{norm_model}:generateContent"
        if self.base_url and urllib.parse.urlsplit(self.base_url).path.rstrip("/").endswith(":generateContent"):
            url = self.base_url
        else:
            url = _build_endpoint_url(
                self.base_url,
                default_gem_url,
                f"/models/{norm_model}:generateContent",
            )
        contents = self._serialize_gemini_contents(compacted)

        gem_decls = [
            {
                "name": t["name"],
                "description": t["description"],
                "parameters": _gemini_safe_schema(t["parameters"]),
            }
            for t in active_schemas
        ]
        gen_cfg: dict[str, Any] = {"maxOutputTokens": self.max_tokens}
        if self.temperature is not None:
            gen_cfg["temperature"] = float(self.temperature)
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "tools": [{"functionDeclarations": gem_decls}],
            "generationConfig": gen_cfg,
        }
        gem_headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            gem_headers["x-goog-api-key"] = api_key

        raw = self._http_post_rest(
            url,
            gem_headers,
            payload,
            api_key,
            timeout_sec=timeout_sec,
            run_deadline=run_deadline,
        )
        prompt_fb = raw.get("promptFeedback") if isinstance(raw.get("promptFeedback"), dict) else {}
        block_reason = str(prompt_fb.get("blockReason") or "")
        candidates = raw.get("candidates") or []
        cand = candidates[0] if (candidates and isinstance(candidates[0], dict)) else {}
        parts_out = [pt for pt in ((cand.get("content") or {}).get("parts") or []) if isinstance(pt, dict)]
        text_parts = []
        tcs = []
        for idx, pt in enumerate(parts_out):
            if "text" in pt and not pt.get("thought"):
                text_parts.append(str(pt["text"]))
            elif "functionCall" in pt:
                fc = pt["functionCall"] or {}
                args = fc.get("args")
                fc_id = fc.get("id")
                tc_item: dict[str, Any] = {
                    "id": str(fc_id) if fc_id else f"gem_{idx}",
                    "name": str(fc.get("name") or ""),
                    "args": args if isinstance(args, dict) else {"value": args},
                }
                if fc_id:
                    tc_item["gemini_id"] = str(fc_id)
                tcs.append(tc_item)
        usage = raw.get("usageMetadata") or {}
        prompt_tok = int(usage.get("promptTokenCount") or 0)
        return {
            "text": "\n".join(p for p in text_parts if p),
            "tool_calls": tcs,
            "raw_parts": parts_out,
            "input_tokens": prompt_tok,
            "uncached_input_tokens": prompt_tok,
            "output_tokens": int(usage.get("candidatesTokenCount") or 0),
            "cache_read_tokens": int(usage.get("cachedContentTokenCount") or 0),
            "cache_creation_tokens": 0,
            "thoughts_tokens": int(usage.get("thoughtsTokenCount") or 0),
            "stop_reason": str(cand.get("finishReason") or ""),
            "candidates_empty": len(candidates) == 0,
            "block_reason": block_reason,
            "model": str(raw.get("modelVersion") or self.model),
        }

    def _verify_workspace_submissions(
        self,
        ctx: RunContext,
        allowed_task_ids: Any = None,
        scope: str = "",
    ) -> dict[str, Any]:
        sub_dir = ctx.workspace / "submissions"
        tasks_dir = ctx.workspace / "tasks"
        expected: list[tuple[str, str]] = []
        eff_tasks = _effective_active_tasks(ctx, allowed_task_ids=allowed_task_ids)
        if eff_tasks:
            for dom, tids in eff_tasks.items():
                for tid in tids:
                    expected.append((str(dom).upper(), str(tid)))
        else:
            if tasks_dir.exists():
                for ddir in sorted(tasks_dir.iterdir()):
                    if ddir.is_dir():
                        dom_up = ddir.name.upper()
                        for tdir in sorted(ddir.iterdir()):
                            if tdir.is_dir():
                                expected.append((dom_up, tdir.name))

        scope_tokens = [
            tok.strip().upper()
            for tok in str(scope or "").split(",")
            if tok.strip() and tok.strip().lower() != "all"
        ]
        if scope_tokens:
            filtered: list[tuple[str, str]] = []
            for dom, tid in expected:
                dom_u = dom.upper()
                tid_u = tid.upper()
                if any(
                    tok == dom_u or tok == tid_u or tid_u.startswith(tok + "-")
                    for tok in scope_tokens
                ):
                    filtered.append((dom, tid))
            expected = filtered

        ok_items: list[str] = []
        oracle_only_items: list[str] = []
        ui_items: list[str] = []
        missing: list[str] = []
        invalid: list[dict[str, str]] = []
        for dom, tid in expected:
            tid_up = tid.upper()
            if tid_up in _APEX_VISUAL_UI_IDS:
                ui_items.append(tid)
                continue

            if tid_up in _APEX_PYTHON_IDS:
                fpath = sub_dir / (tid.replace("-", "_") + ".py")
                if not fpath.exists():
                    missing.append(tid)
                else:
                    try:
                        compile(fpath.read_text(encoding="utf-8-sig"), str(fpath), "exec")
                        ok_items.append(tid)
                    except SyntaxError as exc:
                        invalid.append({"task_id": tid, "error": str(exc)})
            elif dom == "DEBUG" or tid_up == "APEX-D1":
                pkg_dir = sub_dir / tid.replace("-", "_")
                if not pkg_dir.exists() or not any(pkg_dir.rglob("*.py")):
                    missing.append(tid)
                else:
                    bad_py = None
                    for pyf in pkg_dir.rglob("*.py"):
                        try:
                            compile(pyf.read_text(encoding="utf-8-sig"), str(pyf), "exec")
                        except SyntaxError as exc:
                            bad_py = f"{pyf.name}: {exc}"
                            break
                    if bad_py:
                        invalid.append({"task_id": tid, "error": bad_py})
                    else:
                        ok_items.append(tid)
            else:
                fpath = sub_dir / f"{tid}.json"
                if not fpath.exists():
                    missing.append(tid)
                else:
                    try:
                        json.loads(fpath.read_text(encoding="utf-8-sig"))
                        ok_items.append(tid)
                    except json.JSONDecodeError as exc:
                        invalid.append({"task_id": tid, "error": str(exc)})

        result: dict[str, Any] = {
            "ok": len(missing) == 0 and len(invalid) == 0,
            "scope": scope.strip() if scope and scope.strip() else "all",
            "checked_total": len(expected),
            "verified_count": len(ok_items),
            "verified_tasks": ok_items,
            "missing_tasks": missing,
            "invalid_deliverables": invalid,
            "oracle_only_tasks": oracle_only_items,
            "ui_tasks": ui_items,
        }
        notes: list[str] = []
        if oracle_only_items:
            notes.append(
                f"{len(oracle_only_items)} oracle-only task(s) are graded via live Oracle HTTP state and cannot be file-verified locally."
            )
        if ui_items:
            notes.append(
                f"{len(ui_items)} UI task(s) are graded via live browser UI interactions and cannot be file-verified locally."
            )
        if notes:
            result["note"] = " ".join(notes)
        return result

    def _exec_tool(
        self,
        name: str,
        args: dict[str, Any],
        ctx: RunContext,
        api_key: str,
        *,
        allowed_task_ids: Any = None,
        oracle_token: str = "",
        ui_session: _UIBrowserSession | None = None,
    ) -> dict[str, Any]:
        ws = ctx.workspace
        red_secrets = [s for s in (api_key, oracle_token) if s]
        # Never execute a tool call whose JSON arguments failed to parse (e.g. truncated output)!
        if isinstance(args, dict) and "_json_error" in args:
            return {
                "ok": False,
                "malformed_tool_call": True,
                "error": (
                    f"Malformed JSON arguments for tool {name!r}: {args['_json_error']}. "
                    "Do not rely on truncated output; re-issue a valid JSON tool call."
                ),
            }
        try:
            if name == "list_dir":
                target = _resolve_jailed_path(ws, str(args.get("path") or "."))
                if not target.exists():
                    return {"ok": False, "error": f"Directory not found: {args.get('path')}"}
                if not target.is_dir():
                    return {"ok": False, "error": f"Not a directory: {args.get('path')}"}
                entries = []
                for item in sorted(target.iterdir(), key=lambda p: p.name)[:200]:
                    entries.append({
                        "name": item.name + ("/" if item.is_dir() else ""),
                        "is_dir": item.is_dir(),
                        "bytes": item.stat().st_size if item.is_file() else 0,
                    })
                return {"ok": True, "entries": entries}

            if name == "read_file":
                target = _resolve_jailed_path(ws, str(args.get("path") or ""))
                if not target.exists() or not target.is_file():
                    return {"ok": False, "error": f"File not found: {args.get('path')}"}
                start_l = max(1, int(args.get("start_line") or 1))
                end_l = max(start_l, int(args.get("end_line") or (start_l + 299)))
                lines = target.read_text(encoding="utf-8-sig", errors="replace").splitlines()
                total_lines = len(lines)
                if start_l > total_lines:
                    return {
                        "ok": True,
                        "total_lines": total_lines,
                        "start_line": start_l,
                        "end_line": total_lines,
                        "truncated": False,
                        "has_more": False,
                        "content": "",
                    }
                req_end = min(end_l, total_lines)
                max_read_chars = 12000  # Aligned safely below _compact_tool_json (16000)
                kept_lines: list[str] = []
                cur_chars = 0
                truncated = False
                for idx_l in range(start_l - 1, req_end):
                    ln = lines[idx_l]
                    add_len = len(ln) + (1 if kept_lines else 0)
                    if kept_lines and (cur_chars + add_len) > max_read_chars:
                        truncated = True
                        break
                    if not kept_lines and len(ln) > max_read_chars:
                        kept_lines.append(ln[:max_read_chars] + "...[line truncated]")
                        cur_chars = max_read_chars
                        truncated = True
                        break
                    kept_lines.append(ln)
                    cur_chars += add_len
                actual_end = start_l + len(kept_lines) - 1 if kept_lines else start_l - 1
                has_more = actual_end < total_lines
                out_rf: dict[str, Any] = {
                    "ok": True,
                    "total_lines": total_lines,
                    "start_line": start_l,
                    "end_line": actual_end,
                    "truncated": truncated,
                    "has_more": has_more,
                    "content": "\n".join(kept_lines),
                }
                if has_more:
                    out_rf["next_start_line"] = actual_end + 1
                return out_rf

            if name == "write_file":
                target = _resolve_jailed_path(ws, str(args.get("path") or ""))
                target.parent.mkdir(parents=True, exist_ok=True)
                txt = str(args.get("content") or "")
                target.write_text(txt, encoding="utf-8")
                return {"ok": True, "bytes_written": len(txt.encode("utf-8"))}

            if name == "edit_file":
                target = _resolve_jailed_path(ws, str(args.get("path") or ""))
                if not target.exists() or not target.is_file():
                    return {"ok": False, "error": f"File not found: {args.get('path')}"}
                src_txt = target.read_text(encoding="utf-8-sig")
                old = str(args.get("target") or "")
                new = str(args.get("replacement") or "")
                if not old:
                    return {"ok": False, "error": "Target substring must be non-empty"}
                cnt = src_txt.count(old)
                if cnt == 0:
                    return {"ok": False, "error": "Target substring not found in file"}
                replace_all = bool(args.get("replace_all", False))
                if cnt > 1 and not replace_all:
                    return {
                        "ok": False,
                        "error": f"Target substring matched {cnt} times; provide more surrounding context or set replace_all=true",
                    }
                target.write_text(src_txt.replace(old, new) if replace_all else src_txt.replace(old, new, 1), encoding="utf-8")
                return {"ok": True, "replacements": cnt if replace_all else 1}

            if name == "run_python":
                timeout_s = min(60, max(1, int(args.get("timeout_sec") or 30)))
                ws_tmp = ws / ".tmp"
                ws_tmp.mkdir(parents=True, exist_ok=True)
                child_env = _sanitized_child_env(
                    extra_env={
                        "AIBENCH_ORACLE_URL": ctx.oracle_url,
                        **({"AIBENCH_ORACLE_TOKEN": oracle_token} if oracle_token else {}),
                    },
                    tmp_dir=ws_tmp,
                )
                stdin_code: str | None = None
                if args.get("script_path"):
                    sp = _resolve_jailed_path(ws, str(args["script_path"]))
                    if not sp.exists():
                        return {"ok": False, "error": f"Script not found: {args['script_path']}"}
                    cmd = [sys.executable, "-B", str(sp)]
                else:
                    code = str(args.get("code") or "")
                    if not code.strip():
                        return {"ok": False, "error": "Provide either code or script_path"}
                    # Pipe inline code via stdin ("python -B -") to eliminate Windows 32KB CreateProcess [WinError 206]
                    cmd = [sys.executable, "-B", "-"]
                    stdin_code = code.replace("\r\n", "\n")
                rc, stdout_s, stderr_s, timed_out = run_confined_subprocess(
                    cmd,
                    cwd=ws,
                    env=child_env,
                    timeout_sec=float(timeout_s),
                    low_il=True,
                    write_allow_dir=ws,
                    shell=False,
                    stdin_text=stdin_code,
                )
                if timed_out:
                    return {
                        "ok": False,
                        "error": "Python execution timed out",
                        "stdout": _redact_secrets(stdout_s[-8000:], red_secrets),
                        "stderr": _redact_secrets(stderr_s[-4000:], red_secrets),
                    }
                return {
                    "ok": rc == 0,
                    "returncode": rc,
                    "stdout": _redact_secrets(stdout_s[-8000:], red_secrets),
                    "stderr": _redact_secrets(stderr_s[-4000:], red_secrets),
                }

            if name == "oracle_call":
                mod = str(args.get("module") or "")
                act = str(args.get("action") or "")
                extra = args.get("payload") if isinstance(args.get("payload"), dict) else {}
                req_body = {"module": mod, "action": act, **extra}
                headers = {"Content-Type": "application/json", "Connection": "close"}
                if oracle_token:
                    headers["Authorization"] = f"Bearer {oracle_token}"
                req = urllib.request.Request(
                    ctx.oracle_url.rstrip("/") + "/api",
                    data=json.dumps(req_body).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with _open_url(req, timeout=20.0) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            if name == "verify_submissions":
                return self._verify_workspace_submissions(
                    ctx,
                    allowed_task_ids=allowed_task_ids,
                    scope=str(args.get("scope") or ""),
                )

            if name == "ui_open":
                if ui_session is None:
                    return {"ok": False, "error": "UI sandbox is not active in this run"}
                return ui_session._ensure_open(str(args.get("path") or ""))

            if name == "ui_screenshot":
                if ui_session is None:
                    return {"ok": False, "error": "UI sandbox is not active in this run"}
                return ui_session.screenshot(str(args.get("target") or "page"))

            if name == "ui_click":
                if ui_session is None:
                    return {"ok": False, "error": "UI sandbox is not active in this run"}
                x_v = int(args["x"]) if args.get("x") is not None else None
                y_v = int(args["y"]) if args.get("y") is not None else None
                return ui_session.click(
                    selector=str(args.get("selector") or ""),
                    level=str(args.get("level") or ""),
                    x=x_v,
                    y=y_v,
                )

            return {"ok": False, "error": f"Unknown tool: {name}"}
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "Python execution timed out"}
        except Exception as exc:
            return {"ok": False, "error": _redact_secrets(str(exc), red_secrets)}

    def _enumerate_task_items(
        self,
        ctx: RunContext,
        eff_tasks: dict[str, list[str]] | None,
        eff_ui_url: str,
    ) -> list[tuple[str, str]]:
        items: list[tuple[str, str]] = []
        if eff_tasks:
            for dom, tids in eff_tasks.items():
                for tid in tids:
                    items.append((str(dom).upper(), str(tid)))
            return items
        tasks_dir = ctx.workspace / "tasks"
        if tasks_dir.exists():
            for ddir in sorted(tasks_dir.iterdir()):
                if ddir.is_dir():
                    dom_u = ddir.name.upper()
                    for tdir in sorted(ddir.iterdir()):
                        if tdir.is_dir():
                            items.append((dom_u, tdir.name))
        return items

    def _compute_turn_and_tool_budget(
        self,
        ctx: RunContext,
        strat: dict[str, Any],
        eff_tasks: dict[str, list[str]] | None,
        eff_ui_url: str,
        *,
        is_single_isolated_task: bool = False,
    ) -> tuple[int, int]:
        n_total = _count_target_tasks(ctx, eff_tasks)
        n_ui = _count_ui_target_tasks(ctx, eff_tasks, eff_ui_url=eff_ui_url)
        n_non_ui = max(0, n_total - n_ui)
        ui_turns_each = max(int(strat["turns_per_task"]), 16)
        ui_tools_each = max(int(strat["tools_per_task"]), 20)
        raw_turns = n_non_ui * int(strat["turns_per_task"]) + n_ui * ui_turns_each
        raw_tools = n_non_ui * int(strat["tools_per_task"]) + n_ui * ui_tools_each
        scaled_turns = min(int(strat["cap_turns"]), max(int(strat["max_turns"]), raw_turns))
        scaled_tools = min(int(strat["cap_tool_calls"]), max(int(strat["max_tool_calls"]), raw_tools))
        if is_single_isolated_task:
            mt = self.per_task_max_turns or self.max_turns_override or scaled_turns
            mtool = self.per_task_max_tool_calls or self.max_tool_calls_override or scaled_tools
            return int(mt), int(mtool)
        return int(self.max_turns_override or scaled_turns), int(self.max_tool_calls_override or scaled_tools)

    def _run_conversation_session(
        self,
        *,
        ctx: RunContext,
        api_key: str,
        strat: dict[str, Any],
        session_allowed_tasks: Any,
        eff_ui_url: str,
        eff_ora_token: str,
        eff_max_cost: float | None,
        transcript_p: Path,
        ui_session: _UIBrowserSession | None,
        t_start: float,
        run_deadline: float | None,
        state: dict[str, Any],
        extra_strategy_note: str = "",
        is_single_isolated_task: bool = False,
    ) -> tuple[bool, str, str]:
        eff_tasks = _effective_active_tasks(ctx, allowed_task_ids=session_allowed_tasks)
        max_turns, max_tools = self._compute_turn_and_tool_budget(
            ctx,
            strat,
            eff_tasks,
            eff_ui_url,
            is_single_isolated_task=is_single_isolated_task,
        )
        verify_rem = int(strat["verify_retries"])
        truncation_rem = max(1, verify_rem)
        malformed_rem = 2
        schemas = list(_TOOL_SCHEMAS) + (list(_UI_TOOL_SCHEMAS) if eff_ui_url else [])

        strategy_note = f"Strategy={self.harness_strategy} | Max turns={max_turns} | Max tool calls={max_tools}."
        if strat["require_plan"]:
            strategy_note += " Start with a concise structured plan before executing."
        if extra_strategy_note:
            strategy_note += " " + extra_strategy_note

        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": _build_task_prompt(
                    ctx,
                    strategy_note=strategy_note,
                    allowed_task_ids=session_allowed_tasks,
                    ui_url=eff_ui_url,
                ),
            }
        ]
        saw_verify_ok = False
        session_tools_used = 0
        session_turns_used = 0
        final_text = ""
        err_msg = ""
        ok_session = True

        for _ in range(max_turns):
            elapsed = time.monotonic() - t_start
            if ctx.timeout_sec > 0 and elapsed >= float(ctx.timeout_sec):
                ok_session = False
                err_msg = f"BuiltinLLMAdapter timed out after {elapsed:.1f}s (limit={ctx.timeout_sec}s)"
                break
            if eff_max_cost is not None and state["total_cost"] >= eff_max_cost:
                ok_session = False
                err_msg = f"Cost budget exceeded: ${state['total_cost']:.4f} >= ${eff_max_cost:.4f}"
                break

            rem_timeout: float | None = None
            if ctx.timeout_sec > 0:
                rem_timeout = min(float(self.request_timeout_sec or 180), max(1.0, float(ctx.timeout_sec) - elapsed))

            session_turns_used += 1
            state["turns_used"] += 1
            state["step_index"] += 1

            resp = self._call_provider(
                api_key,
                strat["system_prompt"],
                messages,
                schemas=schemas,
                timeout_sec=rem_timeout,
                run_deadline=run_deadline,
            )
            mdl = str(resp.get("model") or self.model)
            state["models_seen"].add(mdl)
            tcs = resp.get("tool_calls") or []
            final_text = str(resp.get("text") or "")

            in_tok = int(resp.get("input_tokens") or 0)
            uncached_in_tok = int(resp.get("uncached_input_tokens", in_tok) or 0)
            out_tok = int(resp.get("output_tokens") or 0)
            cache_read = int(resp.get("cache_read_tokens") or 0)
            cache_create = int(resp.get("cache_creation_tokens") or 0)
            th_tok = int(resp.get("thoughts_tokens") or 0)
            state["total_thoughts"] += th_tok
            turn_cost = _estimate_turn_cost_usd(
                mdl,
                uncached_in_tok,
                out_tok,
                cache_read_tokens=cache_read,
                cache_creation_tokens=cache_create,
                thoughts_tokens=th_tok,
                pricing_override=self.pricing,
                provider=self.provider,
            )
            state["total_cost"] += turn_cost

            rec: dict[str, Any] = {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "model": mdl,
                "step_index": state["step_index"],
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "cache_read_tokens": cache_read,
                "cost_usd": round(turn_cost, 6),
                "tool_calls": [{"name": tc["name"], "args": tc["args"]} for tc in tcs],
            }
            if th_tok:
                rec["thoughts_tokens"] = th_tok
            if cache_create:
                rec["cache_creation_tokens"] = cache_create
            # Flush transcript immediately per turn so partial/failed runs never lose telemetry
            _append_transcript_records(transcript_p, [rec])

            assistant_msg: dict[str, Any] = {"role": "assistant", "text": final_text, "tool_calls": tcs}
            if resp.get("raw_parts"):
                assistant_msg["raw_parts"] = resp["raw_parts"]
            if resp.get("raw_content"):
                assistant_msg["raw_content"] = resp["raw_content"]
            messages.append(assistant_msg)

            if eff_max_cost is not None and state["total_cost"] >= eff_max_cost:
                ok_session = False
                err_msg = f"Cost budget exceeded: ${state['total_cost']:.4f} >= ${eff_max_cost:.4f}"
                break

            if not tcs:
                stop_r = str(resp.get("stop_reason") or "").strip().lower()
                block_r = str(resp.get("block_reason") or "").strip()
                cands_empty = bool(resp.get("candidates_empty", False))

                if block_r or cands_empty:
                    ok_session = False
                    reason_detail = block_r or stop_r or "empty_candidates"
                    err_msg = f"Provider blocked or returned empty response ({self.provider}: {reason_detail})"
                    break

                if stop_r == "malformed_function_call":
                    if malformed_rem > 0:
                        malformed_rem -= 1
                        messages.append({
                            "role": "user",
                            "content": (
                                "Your previous tool call was rejected as MALFORMED_FUNCTION_CALL. "
                                "Re-issue a valid JSON tool call strictly matching the declared schema."
                            ),
                        })
                        continue
                    ok_session = False
                    err_msg = f"Provider repeatedly emitted MALFORMED_FUNCTION_CALL ({self.provider})"
                    break

                if stop_r in ("safety", "content_filter", "recitation", "blocklist", "prohibited_content", "spii", "refusal"):
                    ok_session = False
                    err_msg = f"Provider halted response due to {stop_r} ({self.provider})"
                    break

                if stop_r in ("length", "max_tokens"):
                    if truncation_rem > 0:
                        truncation_rem -= 1
                        messages.append({
                            "role": "user",
                            "content": "Your previous output was truncated due to max tokens. Continue writing any remaining deliverables cleanly.",
                        })
                        continue
                    ok_session = False
                    err_msg = f"Model response truncated ({stop_r}) before completing"
                    break

                if verify_rem > 0 and not saw_verify_ok:
                    vchk = self._verify_workspace_submissions(ctx, allowed_task_ids=session_allowed_tasks)
                    if not vchk["ok"]:
                        verify_rem -= 1
                        messages.append({
                            "role": "user",
                            "content": (
                                "Verification check found missing or invalid submissions: "
                                f"{json.dumps(vchk, ensure_ascii=False)}. "
                                "Fix these deliverables and call verify_submissions before finishing."
                            ),
                        })
                        continue
                break

            for tc in tcs:
                session_tools_used += 1
                state["tool_calls_used"] += 1
                tname = str(tc["name"])
                targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                out = self._exec_tool(
                    tname,
                    targs,
                    ctx,
                    api_key,
                    allowed_task_ids=session_allowed_tasks,
                    oracle_token=eff_ora_token,
                    ui_session=ui_session,
                )
                if tname == "verify_submissions" and out.get("ok"):
                    saw_verify_ok = True
                if strat["adaptive_nudge"] and state["tool_calls_used"] % 20 == 0:
                    out["_budget_status"] = {
                        "turns_remaining": max(0, max_turns - session_turns_used),
                        "tool_calls_remaining": max(0, max_tools - session_tools_used),
                    }
                tmsg: dict[str, Any] = {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "tool_name": tname,
                    "content": _compact_tool_json(out, max_chars=16000),
                }
                if tc.get("gemini_id"):
                    tmsg["gemini_id"] = str(tc["gemini_id"])
                if out.get("_image_b64"):
                    tmsg["image_b64"] = str(out["_image_b64"])
                messages.append(tmsg)
                if session_tools_used >= max_tools:
                    break

            # Keep active message history lean by pruning stale screenshots beyond the latest 2
            messages = _prune_stale_screenshots(messages, keep_last=2)

            if session_tools_used >= max_tools:
                break

        return ok_session, final_text, err_msg

    def run(
        self,
        ctx: RunContext,
        allowed_task_ids: Any = None,
        ui_url: str = "",
        oracle_token: str = "",
        max_cost_usd: float | None = None,
    ) -> AdapterResult:
        # Validate API key upfront; MissingAPIKeyError is intentionally never swallowed.
        api_key = self._read_api_key()
        strat = HARNESS_STRATEGIES[self.harness_strategy]
        eff_tasks = _effective_active_tasks(ctx, allowed_task_ids=allowed_task_ids)
        eff_ui_url = str(ui_url or ctx.ui_url or "").strip()
        eff_ora_token = str(
            oracle_token
            or getattr(ctx, "oracle_token", "")
            or (ctx.metadata.get("oracle_token") if isinstance(ctx.metadata, dict) else "")
            or _read_endpoint_oracle_token(ctx.workspace)
        ).strip()
        eff_max_cost = _resolve_max_cost_usd(self.config, ctx, max_cost_usd)
        transcript_p = ctx.resolved_transcript_path()

        red_secrets = [s for s in (api_key, eff_ora_token) if s]
        if eff_ui_url:
            m_lk = _LAUNCH_KEY_RE.search(eff_ui_url)
            if m_lk:
                raw_lk = m_lk.group(0).split("=", 1)[1]
                if raw_lk:
                    red_secrets.append(raw_lk)

        state: dict[str, Any] = {
            "models_seen": set(),
            "tool_calls_used": 0,
            "turns_used": 0,
            "total_thoughts": 0,
            "total_cost": 0.0,
            "step_index": _count_existing_steps(transcript_p),
        }
        final_text = ""
        err_msg = ""
        ok_run = True
        per_task_results: dict[str, dict[str, Any]] = {}
        ui_session = _UIBrowserSession(eff_ui_url) if eff_ui_url else None
        t_start = time.monotonic()
        run_deadline = (t_start + float(ctx.timeout_sec)) if ctx.timeout_sec > 0 else None

        try:
            if self.per_task:
                task_items = self._enumerate_task_items(ctx, eff_tasks, eff_ui_url)
                if not task_items:
                    ok_run, final_text, err_msg = self._run_conversation_session(
                        ctx=ctx,
                        api_key=api_key,
                        strat=strat,
                        session_allowed_tasks=allowed_task_ids,
                        eff_ui_url=eff_ui_url,
                        eff_ora_token=eff_ora_token,
                        eff_max_cost=eff_max_cost,
                        transcript_p=transcript_p,
                        ui_session=ui_session,
                        t_start=t_start,
                        run_deadline=run_deadline,
                        state=state,
                        is_single_isolated_task=True,
                    )
                else:
                    task_errors: list[str] = []
                    for dom, tid in task_items:
                        cost_before = state["total_cost"]
                        turns_before = state["turns_used"]
                        tools_before = state["tool_calls_used"]
                        task_ui_url = eff_ui_url if dom == "UI" else ""
                        task_ui_sess = ui_session if dom == "UI" else None
                        t_ok, t_text, t_err = self._run_conversation_session(
                            ctx=ctx,
                            api_key=api_key,
                            strat=strat,
                            session_allowed_tasks={dom: [tid]},
                            eff_ui_url=task_ui_url,
                            eff_ora_token=eff_ora_token,
                            eff_max_cost=eff_max_cost,
                            transcript_p=transcript_p,
                            ui_session=task_ui_sess,
                            t_start=t_start,
                            run_deadline=run_deadline,
                            state=state,
                            extra_strategy_note=(
                                f"Per-task isolated session: focus exclusively on task {tid} (domain {dom})."
                            ),
                            is_single_isolated_task=True,
                        )
                        if t_text:
                            final_text = t_text
                        per_task_results[tid] = {
                            "domain": dom,
                            "ok": t_ok,
                            "turns_used": state["turns_used"] - turns_before,
                            "tool_calls_used": state["tool_calls_used"] - tools_before,
                            "cost_usd": round(state["total_cost"] - cost_before, 6),
                            "error": t_err,
                        }
                        if not t_ok:
                            ok_run = False
                            task_errors.append(f"{tid}: {t_err}")
                            # Stop immediately on run-wide timeout or cost budget exhaustion
                            if "budget exceeded" in t_err.lower() or "timed out" in t_err.lower():
                                break
                    if task_errors:
                        err_msg = "; ".join(task_errors)
            else:
                ok_run, final_text, err_msg = self._run_conversation_session(
                    ctx=ctx,
                    api_key=api_key,
                    strat=strat,
                    session_allowed_tasks=allowed_task_ids,
                    eff_ui_url=eff_ui_url,
                    eff_ora_token=eff_ora_token,
                    eff_max_cost=eff_max_cost,
                    transcript_p=transcript_p,
                    ui_session=ui_session,
                    t_start=t_start,
                    run_deadline=run_deadline,
                    state=state,
                    is_single_isolated_task=False,
                )
        except MissingAPIKeyError:
            raise
        except Exception as exc:
            # Never lose spent cost_usd or partial transcripts on uncaught provider/tool exceptions!
            ok_run = False
            err_msg = _redact_secrets(f"{type(exc).__name__}: {exc}", red_secrets)
        finally:
            if ui_session is not None:
                ui_session.close()

        meta_out: dict[str, Any] = {
            "provider": self.provider,
            "harness_strategy": self.harness_strategy,
            "per_task": self.per_task,
            "turns_used": state["turns_used"],
            "tool_calls_used": state["tool_calls_used"],
            "thoughts_tokens": state["total_thoughts"],
            "cost_usd": round(state["total_cost"], 6),
        }
        if per_task_results:
            meta_out["per_task_results"] = per_task_results

        return AdapterResult(
            ok=ok_run,
            transcript_paths=[transcript_p] if transcript_p.exists() else [],
            runtime_models=sorted(state["models_seen"]) or [self.model],
            stdout=final_text,
            error=_redact_secrets(err_msg, red_secrets),
            thoughts_tokens=state["total_thoughts"],
            cost_usd=round(state["total_cost"], 6),
            metadata=meta_out,
        )


# ============================================================================
# CommandAdapter (External CLI / Script Template Runner)
# ============================================================================

_SHELL_OP_TOKENS = ("&&", "||", "|", ";", ">", "<", "&")


def _quote_for_shell(val: str) -> str:
    s = str(val or "").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    if os.name != "nt":
        return shlex.quote(s)
    if not s:
        return '""'
    # On Windows cmd.exe, an unescaped '"' breaks quoting regardless of backslash; neutralize '"' safely.
    clean = s.replace('"', "'")
    if any(ch in clean for ch in (' ', '\t', '&', '|', ';', '<', '>', '(', ')', '^', '%', '!')):
        return '"' + clean + '"'
    return clean


def _substitute_command_str(
    template: str,
    mapping: dict[str, str],
    *,
    allow_prompt: bool = False,
) -> str:
    if "{prompt}" in template and not allow_prompt:
        raise ValueError(
            "CommandAdapter forbids raw '{prompt}' in string command templates (shell injection risk); "
            "use '{prompt_file}' or pass 'command' as list[str] argv with shell=False."
        )
    out = template
    for key, val in mapping.items():
        token = "{" + key + "}"
        if token not in out:
            continue
        safe_val = str(val).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
        idx = 0
        pieces: list[str] = []
        while True:
            pos = out.find(token, idx)
            if pos < 0:
                pieces.append(out[idx:])
                break
            pieces.append(out[idx:pos])
            before = out[pos - 1] if pos > 0 else ""
            after = out[pos + len(token)] if (pos + len(token)) < len(out) else ""
            already_quoted = (before in ('"', "'") and after == before)
            if already_quoted:
                if os.name != "nt":
                    if before == "'":
                        escaped = safe_val.replace("'", "'\\''")
                    else:
                        escaped = (
                            safe_val.replace("\\", "\\\\")
                            .replace('"', '\\"')
                            .replace("$", "\\$")
                            .replace("`", "\\`")
                        )
                    pieces.append(escaped)
                else:
                    # Inside cmd.exe double quotes, '"' closes the string and enables command injection.
                    pieces.append(safe_val.replace('"', "'").replace("%", "%%"))
            else:
                pieces.append(_quote_for_shell(safe_val))
            idx = pos + len(token)
        out = "".join(pieces)
    return out


def _collect_host_redaction_secrets(
    ctx: RunContext,
    *,
    oracle_token: str = "",
    ui_url: str = "",
    pass_env: list[str] | None = None,
    child_env: dict[str, str] | None = None,
) -> list[str]:
    """Collect host-side sensitive tokens strictly for stdout/stderr redaction (never passed to child)."""
    secrets_out: list[str] = []
    seen: set[str] = set()

    def _add(val: Any, min_len: int = 4) -> None:
        if not isinstance(val, str):
            return
        s = val.strip()
        if len(s) >= min_len and s not in seen:
            seen.add(s)
            secrets_out.append(s)

    _add(oracle_token, min_len=4)
    if ui_url:
        m_lk = _LAUNCH_KEY_RE.search(ui_url)
        if m_lk:
            raw_lk = m_lk.group(0).split("=", 1)[1]
            _add(raw_lk, min_len=4)

    for container in (ctx.metadata, ctx.extra):
        if isinstance(container, dict):
            for k in ("log_hmac_key", "oracle_token", "ui_launch_key", "launch_key"):
                _add(container.get(k), min_len=4)

    # Read sibling sealed_secret.json on the trusted host purely for stdout/stderr redaction
    try:
        run_parent = Path(ctx.workspace).resolve().parent
        for sdir in ("sealed", "v5_sealed", "v4_sealed"):
            sec_f = run_parent / sdir / "sealed_secret.json"
            if sec_f.is_file():
                sec_obj = json.loads(sec_f.read_text(encoding="utf-8-sig"))
                if isinstance(sec_obj, dict):
                    for k in ("log_hmac_key", "oracle_token", "ui_launch_key"):
                        _add(sec_obj.get(k), min_len=4)
                break
    except Exception:
        pass

    for pk in pass_env or []:
        if any(sub in pk.upper() for sub in _SECRET_ENV_SUBSTRINGS):
            _add((child_env or {}).get(pk) or os.environ.get(pk), min_len=4)

    # Also redact host API keys / tokens from os.environ (min_len=8 to avoid false-positive short strings)
    for ek, ev in os.environ.items():
        if any(sub in ek.upper() for sub in _SECRET_ENV_SUBSTRINGS):
            _add(ev, min_len=8)

    return secrets_out


def _is_valid_harvested_transcript_record(obj: dict[str, Any]) -> bool:
    """Match native AIBench and external CLI JSONL formats recognized by engine.telemetry."""
    if obj.get("source") == "MODEL":
        return True
    rtype = str(obj.get("type") or "")
    if rtype in ("assistant", "result", "item.completed", "turn.completed", "response.completed"):
        return True
    if obj.get("role") == "assistant":
        return True
    if isinstance(obj.get("choices"), list) and obj["choices"]:
        return True
    if "output_tokens" in obj or "completion_tokens" in obj or "tool_calls" in obj:
        return True
    return False


class CommandAdapter(AgentAdapter):
    """Runs an external CLI command safely inside ctx.workspace under a Win32 JobObject (+ Low-IL by default)."""

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        cmd = config.get("command")
        if not cmd or (not isinstance(cmd, (str, list))):
            raise ValueError("CommandAdapter requires 'command' as a non-empty str or list[str]")
        if isinstance(cmd, str) and "{prompt}" in cmd:
            raise ValueError(
                "CommandAdapter rejects raw '{prompt}' in string command templates (shell injection risk); "
                "use '{prompt_file}' or pass 'command' as a list[str] argv (shell=False)."
            )
        self.command = cmd
        self.transcript_glob = str(config.get("transcript_glob") or "").strip()
        self.low_il = bool(config.get("low_il", True))
        # When low_il=False (Medium-IL unconfined), require external telemetry outside workspace
        if not self.low_il:
            self.allow_workspace_transcript = False
        else:
            self.allow_workspace_transcript = bool(config.get("allow_workspace_transcript", True))
        self.allow_unverified_cli = bool(config.get("allow_unverified_cli", False))
        self.pass_profile_env = bool(config.get("pass_profile_env", False))
        self.cli_home = str(config.get("cli_home") or "").strip()
        self.timeout_sec = int(config.get("timeout_sec") or 1200)
        self.pass_env = [str(x) for x in (config.get("pass_env") or [])]

    def _harvest_transcripts(self, ctx: RunContext) -> list[Path]:
        if not self.transcript_glob:
            return []
        ws_resolved = ctx.workspace.resolve()
        parent_resolved = ws_resolved.parent
        candidates: list[Path] = []
        glob_path = Path(self.transcript_glob)
        if glob_path.is_absolute():
            if glob_path.is_file():
                candidates.append(glob_path)
            elif glob_path.parent.exists():
                candidates.extend(sorted(glob_path.parent.glob(glob_path.name)))
        else:
            roots = [parent_resolved]
            if self.allow_workspace_transcript:
                roots.insert(0, ws_resolved)
            for root in roots:
                if not root.exists():
                    continue
                for p in sorted(root.glob(self.transcript_glob)):
                    if not p.is_file():
                        continue
                    try:
                        p_res = p.resolve()
                    except OSError:
                        continue
                    # When workspace transcripts are disallowed (e.g. low_il=False), reject anything inside workspace
                    if not self.allow_workspace_transcript:
                        if p_res == ws_resolved or p_res.is_relative_to(ws_resolved):
                            continue
                    candidates.append(p)

        hits: list[Path] = []
        for p in candidates:
            if not p.is_file() or p in hits:
                continue
            try:
                txt = p.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            has_model = False
            for ln in txt.splitlines():
                s = ln.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and _is_valid_harvested_transcript_record(obj):
                    has_model = True
                    break
            if has_model:
                hits.append(p)
        return hits

    def run(
        self,
        ctx: RunContext,
        allowed_task_ids: Any = None,
        ui_url: str = "",
        oracle_token: str = "",
        max_cost_usd: float | None = None,
    ) -> AdapterResult:
        brief_path = ctx.workspace / "TASK_BRIEF.md"
        domains_str = ",".join(ctx.domains)
        eff_ui_url = str(ui_url or ctx.ui_url or "").strip()
        eff_ora_token = str(
            oracle_token
            or getattr(ctx, "oracle_token", "")
            or (ctx.metadata.get("oracle_token") if isinstance(ctx.metadata, dict) else "")
            or _read_endpoint_oracle_token(ctx.workspace)
        ).strip()
        eff_tasks = _effective_active_tasks(ctx, allowed_task_ids=allowed_task_ids)
        prompt = _build_task_prompt(ctx, allowed_task_ids=allowed_task_ids, ui_url=eff_ui_url)

        prompt_file = ctx.workspace / ".aibench_prompt.txt"
        prompt_file.write_text(prompt, encoding="utf-8")

        if not self.low_il and isinstance(ctx.extra, dict):
            ctx.extra["medium_il_unconfined"] = True

        subs = {
            "workspace": str(ctx.workspace),
            "brief_path": str(brief_path),
            "oracle_url": ctx.oracle_url,
            "oracle_token": eff_ora_token,
            "ui_url": eff_ui_url,
            "domains": domains_str,
            "prompt": prompt,
            "prompt_file": str(prompt_file),
        }

        ws_tmp = ctx.workspace / ".tmp"
        ws_tmp.mkdir(parents=True, exist_ok=True)

        extra_env: dict[str, str] = {
            "AIBENCH_WORKSPACE": str(ctx.workspace),
            "AIBENCH_ORACLE_URL": ctx.oracle_url,
            "AIBENCH_BRIEF": str(brief_path),
            "AIBENCH_PROMPT_FILE": str(prompt_file),
            "AIBENCH_DOMAINS": domains_str,
            "AIBENCH_STAGE": ctx.stage,
            "AIBENCH_CANDIDATE_ID": self.candidate_id,
            "AIBENCH_HARNESS": self.harness,
        }
        if not self.pass_profile_env:
            cli_home_dir = Path(self.cli_home) if self.cli_home else (ctx.workspace / ".cli_home")
            cli_home_dir.mkdir(parents=True, exist_ok=True)
            xdg_cfg = cli_home_dir / ".config"
            xdg_cache = cli_home_dir / ".cache"
            app_roam = cli_home_dir / "AppData" / "Roaming"
            app_local = cli_home_dir / "AppData" / "Local"
            for d in (xdg_cfg, xdg_cache, app_roam, app_local):
                d.mkdir(parents=True, exist_ok=True)
            extra_env["AIBENCH_CLI_HOME"] = str(cli_home_dir)
            extra_env["XDG_CONFIG_HOME"] = str(xdg_cfg)
            extra_env["XDG_CACHE_HOME"] = str(xdg_cache)
            if not self.low_il:
                extra_env["HOME"] = str(cli_home_dir)
                extra_env["USERPROFILE"] = str(cli_home_dir)
                extra_env["APPDATA"] = str(app_roam)
                extra_env["LOCALAPPDATA"] = str(app_local)
        elif self.cli_home:
            extra_env["AIBENCH_CLI_HOME"] = self.cli_home

        if eff_ora_token:
            extra_env["AIBENCH_ORACLE_TOKEN"] = eff_ora_token
        if eff_ui_url:
            extra_env["AIBENCH_UI_URL"] = eff_ui_url
        if eff_tasks:
            extra_env["AIBENCH_ROUND_TASKS"] = json.dumps(eff_tasks, ensure_ascii=False)
        if allowed_task_ids is not None:
            extra_env["AIBENCH_ALLOWED_TASKS"] = (
                json.dumps(eff_tasks, ensure_ascii=False)
                if eff_tasks
                else json.dumps(list(allowed_task_ids), ensure_ascii=False)
            )

        safe_env = _sanitized_child_env(
            extra_env=extra_env,
            pass_env=self.pass_env,
            tmp_dir=ws_tmp,
            pass_profile_env=self.pass_profile_env and (not self.low_il),
        )

        # Strip non-pass_env keys containing secret substrings
        for k in list(safe_env.keys()):
            if k not in self.pass_env and k not in extra_env and any(s in k.upper() for s in _SECRET_ENV_SUBSTRINGS):
                safe_env.pop(k, None)

        secret_values = _collect_host_redaction_secrets(
            ctx,
            oracle_token=eff_ora_token,
            ui_url=eff_ui_url,
            pass_env=self.pass_env,
            child_env=safe_env,
        )

        timeout_s = min(self.timeout_sec, ctx.timeout_sec)
        _ = max_cost_usd
        write_allow = ctx.workspace if self.low_il else None

        if isinstance(self.command, list):
            cmd_args: list[str] = []
            for part in self.command:
                s = str(part)
                for k, v in subs.items():
                    s = s.replace("{" + k + "}", v)
                cmd_args.append(s)
            rc, raw_out, raw_err, timed_out = run_confined_subprocess(
                cmd_args,
                cwd=ctx.workspace,
                env=safe_env,
                timeout_sec=float(timeout_s),
                low_il=self.low_il,
                write_allow_dir=write_allow,
                shell=False,
            )
        else:
            raw_tpl = str(self.command)
            if "{prompt}" in raw_tpl:
                raise ValueError(
                    "CommandAdapter rejects raw '{prompt}' in string command templates (shell injection risk); "
                    "use '{prompt_file}' or pass 'command' as list[str] argv (shell=False)."
                )
            template_has_shell_ops = any(op in raw_tpl for op in _SHELL_OP_TOKENS)
            if not template_has_shell_ops:
                # Parse the raw template BEFORE placeholder substitution so values containing '&' or spaces
                # never trigger shell=True!
                try:
                    tpl_tokens = shlex.split(raw_tpl, posix=(os.name != "nt"))
                except ValueError:
                    tpl_tokens = []
                if tpl_tokens:
                    if os.name == "nt":
                        tpl_tokens = [
                            a[1:-1] if len(a) >= 2 and a[0] == '"' and a[-1] == '"' else a
                            for a in tpl_tokens
                        ]
                    cmd_args = []
                    for tok in tpl_tokens:
                        s = tok
                        for k, v in subs.items():
                            s = s.replace("{" + k + "}", v)
                        cmd_args.append(s)
                    rc, raw_out, raw_err, timed_out = run_confined_subprocess(
                        cmd_args,
                        cwd=ctx.workspace,
                        env=safe_env,
                        timeout_sec=float(timeout_s),
                        low_il=self.low_il,
                        write_allow_dir=write_allow,
                        shell=False,
                    )
                else:
                    cmd_line = _substitute_command_str(raw_tpl, subs, allow_prompt=False)
                    rc, raw_out, raw_err, timed_out = run_confined_subprocess(
                        cmd_line,
                        cwd=ctx.workspace,
                        env=safe_env,
                        timeout_sec=float(timeout_s),
                        low_il=self.low_il,
                        write_allow_dir=write_allow,
                        shell=True,
                    )
            else:
                cmd_line = _substitute_command_str(raw_tpl, subs, allow_prompt=False)
                rc, raw_out, raw_err, timed_out = run_confined_subprocess(
                    cmd_line,
                    cwd=ctx.workspace,
                    env=safe_env,
                    timeout_sec=float(timeout_s),
                    low_il=self.low_il,
                    write_allow_dir=write_allow,
                    shell=True,
                )

        clean_out = _redact_secrets(raw_out, secret_values)
        clean_err = _redact_secrets(raw_err, secret_values)

        harvested = self._harvest_transcripts(ctx)
        transcript_p = ctx.resolved_transcript_path()
        if harvested:
            tpaths = harvested
        elif self.allow_unverified_cli:
            base_step = _count_existing_steps(transcript_p)
            est_in = max(50, len(prompt) // 4)
            est_out = max(20, (len(clean_out) + len(clean_err)) // 4)
            wrapper_rec = {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "model": self.model,
                "step_index": base_step + 1,
                "input_tokens": est_in,
                "output_tokens": est_out,
                "cache_read_tokens": 0,
                "unverified_cli_wrapper": True,
                "tool_calls": [
                    {
                        "name": "external_cli",
                        "args": {
                            "workspace": ".",
                            "brief": "TASK_BRIEF.md",
                            "domains": domains_str,
                            "returncode": rc,
                            "timed_out": timed_out,
                        },
                    }
                ],
            }
            _append_transcript_records(transcript_p, [wrapper_rec])
            tpaths = [transcript_p]
        else:
            # Fail closed: never synthesize a passing wrapper transcript when no real transcript was harvested.
            tpaths = []

        ok_run = (rc == 0) and (not timed_out)
        if timed_out:
            err_msg = f"Command timed out after {timeout_s}s"
        elif rc != 0:
            err_msg = f"Command exited with code {rc}"
        else:
            err_msg = ""

        meta_out: dict[str, Any] = {
            "returncode": rc,
            "timed_out": timed_out,
            "harvested_transcripts": len(harvested),
            "low_il": self.low_il,
            "medium_il_unconfined": not self.low_il,
        }
        if self.pass_profile_env and self.low_il:
            meta_out["profile_env_stripped_by_low_il"] = True

        return AdapterResult(
            ok=ok_run,
            transcript_paths=tpaths,
            runtime_models=[self.model],
            stdout=clean_out,
            stderr=clean_err,
            error=err_msg,
            thoughts_tokens=0,
            cost_usd=0.0,
            metadata=meta_out,
        )


# Re-export ScriptedProfileAdapter from decoupled engine.scripted_solvers module
try:
    from engine.scripted_solvers import ScriptedProfileAdapter  # noqa: E402, F401
except ImportError:
    pass


def build_adapter(candidate_cfg: dict[str, Any]) -> AgentAdapter:
    """Instantiate an AgentAdapter from a candidate config dictionary."""
    kind = str(candidate_cfg.get("adapter") or "scripted").strip().lower()
    if kind in ("builtin_llm", "llm", "rest"):
        return BuiltinLLMAdapter(candidate_cfg)
    if kind in ("command", "cli", "external_cli"):
        return CommandAdapter(candidate_cfg)
    if kind in ("scripted", "profile", "scripted_profile"):
        from engine.scripted_solvers import ScriptedProfileAdapter as _Scripted

        return _Scripted(candidate_cfg)
    raise ValueError(f"Unknown candidate adapter type: {kind!r}")
