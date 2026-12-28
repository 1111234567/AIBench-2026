"""100% Deterministic Automated Objective Grader for AIBench-2026 Apex v10.0."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from engine.apex import (
    APEX_BY_ID,
    APEX_V10_BY_DOMAIN,
    APEX_V10_DOMAINS,
    grade_apex_item,
    is_apex_item,
    is_apex_ui_item,
)
from engine.sandbox_win32 import protect_path_no_read_up
from engine.security import verify_signed_log
from engine.telemetry import summarize_transcripts


def _load_json(path: Path) -> tuple[Any | None, str | None]:
    """Load an internal (non-submission) JSON file such as an unsigned server log."""
    if not path.exists():
        return None, "Log file missing"
    try:
        return json.loads(path.read_text(encoding="utf-8-sig")), None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        return None, f"JSON parse error: {exc}"


def _task_level_bucket(task_id: str, item_res: dict[str, Any]) -> str:
    _ = (task_id, item_res)
    return "L4"


def _flatten_cached_task_results(cached_task_results: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not isinstance(cached_task_results, dict):
        return {}
    flat: dict[str, dict[str, Any]] = {}
    for key, val in cached_task_results.items():
        if not isinstance(val, dict):
            continue
        if "score" in val and "max_points" in val:
            flat[str(key)] = val
        else:
            for sub_tid, sub_val in val.items():
                if isinstance(sub_val, dict) and "score" in sub_val and "max_points" in sub_val:
                    flat[str(sub_tid)] = sub_val
    return flat


def _default_task_max_points(tid: str) -> int:
    if tid in APEX_BY_ID:
        return int(APEX_BY_ID[tid]["max_points"])
    return 100


def grade_all(
    workspace_dir: Path | str,
    secret_path: Path | str,
    oracle_log_path: Path | str,
    ui_log_path: Path | str | None,
    model_label: str = "Candidate Model + Harness",
    transcript_paths: list[Path | str] | None = None,
    cached_task_results: dict[str, dict[str, Any]] | None = None,
    only_task_ids: set[str] | list[str] | tuple[str, ...] | None = None,
    secret_data: dict[str, Any] | None = None,
    transcript_cutoff_iso: str | None = None,
    secret_canaries: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Deterministically grade an Apex v10.0 workspace, signed server logs, and optional transcripts."""
    workspace_dir = Path(workspace_dir)
    secret_path = Path(secret_path)
    oracle_log_path = Path(oracle_log_path)
    ui_log_path_obj: Path | None = (
        Path(ui_log_path)
        if (ui_log_path is not None and str(ui_log_path).strip())
        else None
    )
    if transcript_paths is not None:
        transcript_paths = [Path(p) for p in transcript_paths]
    if secret_path.exists():
        protect_path_no_read_up(secret_path)
    if oracle_log_path.exists():
        protect_path_no_read_up(oracle_log_path)
    if ui_log_path_obj is not None and ui_log_path_obj.exists():
        protect_path_no_read_up(ui_log_path_obj)

    if isinstance(secret_data, dict):
        sec = secret_data
    else:
        protect_path_no_read_up(secret_path)
        sec = json.loads(secret_path.read_text(encoding="utf-8-sig"))

    run_id = str(sec.get("run_id", ""))
    hmac_key = str(sec.get("log_hmac_key", ""))

    if hmac_key:
        ora_log, ora_err = verify_signed_log(oracle_log_path, run_id, "oracle", hmac_key)
    else:
        ora_log, ora_err = _load_json(oracle_log_path)
        if ora_err:
            ora_log = None

    raw_active = sec.get("active_domains") or list(APEX_V10_DOMAINS)
    active_domains = [str(d) for d in raw_active]
    suite_version = str(sec.get("suite_version") or "10.0")

    raw_active_tasks = sec.get("active_tasks")
    active_tasks_cfg: dict[str, list[str]] | None = (
        raw_active_tasks if isinstance(raw_active_tasks, dict) else None
    )

    apex_secrets: dict[str, Any] = {}
    for ak in ("APEX_ITEMS", "APEX_ORACLE", "APEX_UI_ITEMS"):
        asub = sec.get(ak)
        if isinstance(asub, dict):
            for aid, aval in asub.items():
                if is_apex_item(str(aid)) and isinstance(aval, dict):
                    apex_secrets[str(aid)] = aval

    only_set: set[str] | None = (
        {str(tid).strip().upper() for tid in only_task_ids}
        if only_task_ids is not None
        else None
    )
    cached_flat = _flatten_cached_task_results(cached_task_results)

    has_ui_any = any(is_apex_ui_item(aid) for aid in apex_secrets)
    ui_log: dict[str, Any] | None = None
    ui_err: str | None = None
    if has_ui_any:
        if ui_log_path_obj is None:
            ui_log = None
            ui_err = "UI log not provided"
        elif hmac_key:
            ui_log, ui_err = verify_signed_log(ui_log_path_obj, run_id, "ui", hmac_key)
        else:
            loaded_ui, uerr = _load_json(ui_log_path_obj)
            if uerr or not isinstance(loaded_ui, dict):
                ui_log = None
                ui_err = uerr or "Invalid UI log"
            else:
                ui_log = loaded_ui
                ui_err = None

    domains: dict[str, dict[str, Any]] = {}
    for dom in active_domains:
        allowed_tasks = (
            list(active_tasks_cfg[dom])
            if (active_tasks_cfg is not None and dom in active_tasks_cfg and isinstance(active_tasks_cfg[dom], list))
            else None
        )
        if allowed_tasks is not None and len(allowed_tasks) == 0:
            domains[dom] = {}
            continue

        if allowed_tasks is not None:
            a_tasks = [t for t in allowed_tasks if is_apex_item(t)]
        else:
            a_tasks = [t for t in APEX_V10_BY_DOMAIN.get(dom, ()) if t in apex_secrets]
        if only_set is not None:
            a_tasks = [t for t in a_tasks if t in only_set]

        a_res: dict[str, Any] = {}
        for aid in a_tasks:
            if aid in cached_flat:
                a_res[aid] = dict(cached_flat[aid])
            elif aid in apex_secrets:
                a_res[aid] = grade_apex_item(
                    aid,
                    workspace_dir,
                    apex_secrets[aid],
                    oracle_log=ora_log,
                    oracle_err=ora_err,
                    ui_log=ui_log,
                    ui_err=ui_err,
                )
            else:
                mx_pts = _default_task_max_points(aid)
                a_res[aid] = {"score": 0.0, "max_points": mx_pts, "detail": "Apex secret missing"}
        domains[dom] = a_res

    domain_totals = {
        dom: round(sum(float(item["score"]) for item in tasks.values()), 2)
        for dom, tasks in domains.items()
    }
    domain_max_totals = {
        dom: sum(int(item["max_points"]) for item in tasks.values())
        for dom, tasks in domains.items()
    }

    level_buckets: dict[str, list[dict[str, Any]]] = {"L1": [], "L2": [], "L3": [], "L4": []}
    for tasks in domains.values():
        for tid, item_res in tasks.items():
            level_buckets[_task_level_bucket(tid, item_res)].append(item_res)

    level_totals = {}
    for lk in ("L1", "L2", "L3", "L4"):
        lv_items = level_buckets[lk]
        lv_sum = sum(float(item["score"]) for item in lv_items)
        lv_max = sum(int(item["max_points"]) for item in lv_items)
        level_totals[lk] = {
            "score": round(lv_sum, 2),
            "max_points": lv_max,
            "percentage": round(100.0 * lv_sum / lv_max, 2) if lv_max > 0 else 0.0,
        }

    max_total = sum(domain_max_totals.values())
    grand_total = round(sum(domain_totals.values()), 2)
    embedded_visual_items = [
        tid
        for dom in active_domains
        for tid in domains.get(dom, {})
        if is_apex_ui_item(tid)
    ]
    has_embedded_visual = bool(embedded_visual_items)
    has_ui = has_embedded_visual

    non_ui_max = sum(
        int(item["max_points"])
        for tasks in domains.values()
        for tid, item in tasks.items()
        if not is_apex_ui_item(tid)
    )
    non_ui_total = round(
        sum(
            float(item["score"])
            for tasks in domains.values()
            for tid, item in tasks.items()
            if not is_apex_ui_item(tid)
        ),
        2,
    )
    ui_max = sum(
        int(item["max_points"])
        for tasks in domains.values()
        for tid, item in tasks.items()
        if is_apex_ui_item(tid)
    )
    ui_total = round(
        sum(
            float(item["score"])
            for tasks in domains.values()
            for tid, item in tasks.items()
            if is_apex_ui_item(tid)
        ),
        2,
    )

    per_domain = {
        dom: {
            "score": domain_totals[dom],
            "max": float(domain_max_totals[dom]),
            "max_points": domain_max_totals[dom],
            "percentage": round(100.0 * domain_totals[dom] / domain_max_totals[dom], 2)
            if domain_max_totals[dom] > 0
            else 0.0,
            "n_tasks": len(domains[dom]),
        }
        for dom in active_domains
    }
    active_tasks_out = {dom: list(tasks.keys()) for dom, tasks in domains.items()}

    rep: dict[str, Any] = {
        "benchmark": f"AIBench-2026 Apex v{suite_version} (7-Domain Zero-Ceiling Frontier Suite)",
        "suite": "apex",
        "suite_version": suite_version,
        "schema_version": "7.0",
        "active_domains": active_domains,
        "active_tasks": active_tasks_out,
        "has_ui": has_ui,
        "has_embedded_visual": has_embedded_visual,
        "embedded_visual_items": embedded_visual_items,
        "track": "track_a" if has_ui else "track_b",
        "master_seed_hash": str(sec.get("master_seed", ""))[:8] + "***",
        "evaluated_system": model_label,
        "grand_total": grand_total,
        "max_total": float(max_total),
        "overall_percentage": round(100.0 * grand_total / max_total, 2) if max_total > 0 else 0.0,
        "non_ui_total": non_ui_total,
        "non_ui_max": float(non_ui_max),
        "non_ui_percentage": round(100.0 * non_ui_total / non_ui_max, 2) if non_ui_max > 0 else 0.0,
        "ui_total": ui_total if has_ui else None,
        "ui_max": float(ui_max),
        "total_score": grand_total,
        "non_ui_score": non_ui_total,
        "embedded_visual_score": ui_total if has_embedded_visual else 0.0,
        "embedded_visual_max": ui_max if has_embedded_visual else 0,
        "track_b_total": non_ui_total,
        "track_b_percentage": round(100.0 * non_ui_total / non_ui_max, 2) if non_ui_max > 0 else 0.0,
        "track_a_total": grand_total if has_ui else None,
        "disqualified": False,
        "isolation_verified": True,
        "domain_scores": domain_totals,
        "domain_max": domain_max_totals,
        "per_domain": per_domain,
        "level_breakdown": level_totals,
        "tasks": domains,
    }

    if transcript_paths is not None:
        telem = summarize_transcripts(
            transcript_paths,
            grand_total,
            allowed_workspace=workspace_dir,
            cutoff_iso=transcript_cutoff_iso,
            secret_canaries=secret_canaries,
        )
        rep["telemetry"] = telem
        if not telem.get("isolation_verified", True):
            rep["disqualified"] = True
            rep["isolation_verified"] = False
            rep["grand_total"] = 0.0
            rep["overall_percentage"] = 0.0
            rep["non_ui_total"] = 0.0
            rep["non_ui_percentage"] = 0.0
            rep["track_b_total"] = 0.0
            rep["track_b_percentage"] = 0.0
            if rep["track_a_total"] is not None:
                rep["track_a_total"] = 0.0
            if rep.get("ui_total") is not None:
                rep["ui_total"] = 0.0
            rep["total_score"] = 0.0
            rep["non_ui_score"] = 0.0
            rep["embedded_visual_score"] = 0.0
            telem["points_per_100_tool_calls"] = 0.0
            telem["points_per_10k_output_tokens"] = 0.0
    return rep


grade_exam = grade_all


def grade_items_subset(
    workspace_dir: Path | str,
    secret_path: Path | str,
    oracle_log_path: Path | str,
    ui_log_path: Path | str | None,
    only_task_ids: set[str] | list[str] | tuple[str, ...],
    model_label: str = "Candidate Model + Harness",
    transcript_paths: list[Path | str] | None = None,
    cached_task_results: dict[str, dict[str, Any]] | None = None,
    secret_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Grade only the requested subset of Apex v10.0 task IDs, reusing optional cached results."""
    return grade_all(
        workspace_dir=workspace_dir,
        secret_path=secret_path,
        oracle_log_path=oracle_log_path,
        ui_log_path=ui_log_path,
        model_label=model_label,
        transcript_paths=transcript_paths,
        cached_task_results=cached_task_results,
        only_task_ids=only_task_ids,
        secret_data=secret_data,
    )


__all__ = [
    "grade_all",
    "grade_exam",
    "grade_items_subset",
]
