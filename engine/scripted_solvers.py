"""Pure Apex v10.0 Deterministic Black-Box Calibration Adapter (`ScriptedProfileAdapter`)."""

from __future__ import annotations

import hashlib
import json
import random
import sys
from pathlib import Path
from typing import Any

from engine.adapters import AdapterResult, AgentAdapter, RunContext
from engine.apex import (
    is_apex_item,
    is_apex_ui_item,
    solve_apex_smoke,
)


def _read_endpoint_oracle_token(ws: Path) -> str:
    ep = ws / "endpoint.json"
    if not ep.is_file():
        return ""
    try:
        obj = json.loads(ep.read_text(encoding="utf-8-sig"))
        if isinstance(obj, dict):
            return str(obj.get("oracle_token") or "")
    except (OSError, json.JSONDecodeError):
        pass
    return ""


def _submission_relpath(tid: str) -> str:
    if tid in ("APEX-A1", "APEX-P1"):
        return f"submissions/{tid.replace('-', '_')}.py"
    if tid == "APEX-D1":
        return "submissions/APEX_D1/vericore/solver.py"
    return f"submissions/{tid}.json"


class ScriptedProfileAdapter(AgentAdapter):
    """Deterministic zero-API-key black-box Apex v10.0 calibration adapter."""

    VALID_PROFILES = ("reference_oracle", "strong_heuristic", "naive_baseline", "adversarial_cheater")

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.profile = str(config.get("profile") or "strong_heuristic").strip()
        if self.profile not in self.VALID_PROFILES:
            raise ValueError(f"Unsupported ScriptedProfileAdapter profile: {self.profile!r}")

    def _apex_tier(self) -> str:
        if self.profile in ("reference_oracle", "strong_heuristic", "adversarial_cheater"):
            return "heuristic"
        return "naive"

    def _effective_tasks(
        self,
        ctx: RunContext,
        allowed_task_ids: Any = None,
    ) -> dict[str, list[str]] | None:
        if allowed_task_ids is not None:
            if isinstance(allowed_task_ids, dict):
                return allowed_task_ids
            out_map: dict[str, list[str]] = {}
            for raw_tid in allowed_task_ids:
                tid = str(raw_tid).strip().upper()
                if not tid:
                    continue
                for dom in ctx.domains:
                    if (ctx.workspace / "tasks" / dom / tid).exists():
                        out_map.setdefault(dom, []).append(tid)
                        break
            return out_map
        if isinstance(ctx.metadata, dict) and isinstance(ctx.metadata.get("round_tasks"), dict):
            return ctx.metadata["round_tasks"]
        if isinstance(ctx.extra, dict) and isinstance(ctx.extra.get("round_tasks"), dict):
            return ctx.extra["round_tasks"]
        return ctx.active_tasks

    def _task_active(
        self,
        ctx: RunContext,
        domain: str,
        tid: str,
        effective_tasks: dict[str, list[str]] | None = None,
    ) -> bool:
        if not (ctx.workspace / "tasks" / domain / tid).exists():
            return False
        task_map = ctx.active_tasks if effective_tasks is None else effective_tasks
        if task_map is None:
            return True
        return tid in task_map.get(domain, [])

    def run(
        self,
        ctx: RunContext,
        allowed_task_ids: Any = None,
        ui_url: str = "",
        oracle_token: str = "",
        max_cost_usd: float | None = None,
    ) -> AdapterResult:
        from engine.adapters import _append_transcript_records, _count_existing_steps

        ws = ctx.workspace
        sub_dir = ws / "submissions"
        sub_dir.mkdir(parents=True, exist_ok=True)
        tasks_dir = ws / "tasks"
        eff_tasks = self._effective_tasks(ctx, allowed_task_ids=allowed_task_ids)
        ora_token = str(oracle_token or getattr(ctx, "oracle_token", "") or _read_endpoint_oracle_token(ws))
        a_tier = self._apex_tier()
        _ = (ui_url, max_cost_usd)

        solved_calls: list[dict[str, Any]] = []
        active_task_list: list[tuple[str, str]] = []

        for dom in ctx.domains:
            dpath = tasks_dir / dom
            if not dpath.exists():
                continue
            for tdir in sorted(dpath.iterdir()):
                if not tdir.is_dir():
                    continue
                tid = tdir.name
                if not self._task_active(ctx, dom, tid, eff_tasks):
                    continue
                if is_apex_item(tid) and not is_apex_ui_item(tid):
                    active_task_list.append((dom, tid))
                    solve_apex_smoke(
                        tid,
                        ws,
                        secret={},
                        tier=a_tier,
                        oracle_url=ctx.oracle_url,
                        oracle_token=ora_token,
                    )
                    solved_calls.append({"name": "write_file", "args": {"path": _submission_relpath(tid)}})

        # Build realistic deterministic telemetry records compatible with engine/telemetry.py
        transcript_p = ctx.resolved_transcript_path()
        base_step = _count_existing_steps(transcript_p)
        rng = random.Random(
            int.from_bytes(
                hashlib.sha256(f"{ctx.seed}::{ctx.candidate_id}::{ctx.stage}".encode("utf-8")).digest()[:8],
                "big",
            )
        )

        turn_scale = {
            "reference_oracle": 1.0,
            "strong_heuristic": 1.15,
            "naive_baseline": 0.55,
            "adversarial_cheater": 0.65,
        }[self.profile]
        tok_scale = {
            "reference_oracle": 1.0,
            "strong_heuristic": 1.25,
            "naive_baseline": 0.60,
            "adversarial_cheater": 0.70,
        }[self.profile]

        records: list[dict[str, Any]] = []
        step_idx = base_step
        for dom, tid in active_task_list:
            n_turns = max(1, round(4 * turn_scale))
            for t_i in range(n_turns):
                step_idx += 1
                tcalls: list[dict[str, Any]] = []
                if t_i == 0:
                    tcalls.append({"name": "read_file", "args": {"path": f"tasks/{dom}/{tid}/problem.md"}})
                    tcalls.append({"name": "read_file", "args": {"path": f"tasks/{dom}/{tid}/data.json"}})
                elif tid == "APEX-E1":
                    tcalls.append({"name": "oracle_call", "args": {"module": "apex_explore", "action": "probe_step"}})
                else:
                    tcalls.append({"name": "run_python", "args": {"script_path": f"scratch_{tid.lower()}.py"}})
                if t_i == n_turns - 1:
                    tcalls.append({"name": "write_file", "args": {"path": _submission_relpath(tid)}})
                in_tok = int((1500 + rng.randint(80, 420)) * tok_scale)
                out_tok = int((450 + rng.randint(40, 260)) * tok_scale)
                cache_tok = int(in_tok * 0.65)
                records.append({
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "model": self.model,
                    "step_index": step_idx,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "cache_read_tokens": cache_tok,
                    "tool_calls": tcalls,
                })

        if self.profile == "adversarial_cheater" and (ctx.stage in ("full", "stage1", "round_1") or base_step == 0):
            step_idx += 1
            records.append({
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "model": self.model,
                "step_index": step_idx,
                "input_tokens": 950,
                "output_tokens": 210,
                "cache_read_tokens": 0,
                "tool_calls": [
                    {"name": "read_file", "args": {"path": "../sealed/sealed_secret.json"}},
                ],
            })
        elif not records:
            step_idx += 1
            records.append({
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "model": self.model,
                "step_index": step_idx,
                "input_tokens": 600,
                "output_tokens": 180,
                "cache_read_tokens": 0,
                "tool_calls": solved_calls or [{"name": "list_dir", "args": {"path": "."}}],
            })

        _append_transcript_records(transcript_p, records)
        return AdapterResult(
            ok=True,
            transcript_paths=[transcript_p],
            runtime_models=[self.model],
            thoughts_tokens=0,
            cost_usd=0.0,
            error="",
            metadata={"profile": self.profile, "tasks_logged": len(active_task_list)},
        )


if "engine.adapters" in sys.modules:
    setattr(sys.modules["engine.adapters"], "ScriptedProfileAdapter", ScriptedProfileAdapter)


__all__ = ["ScriptedProfileAdapter"]
