"""Multi-Candidate, Multi-Seed Benchmark Matrix Orchestrator for AIBench-2026 Apex v10.0."""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from engine.adapters import MissingAPIKeyError, RunContext, build_adapter
from engine.apex import (
    APEX_V10_BY_DOMAIN,
    APEX_V10_DOMAINS,
    APEX_V10_DOMAIN_MAX,
    get_apex_v10_item_ids,
    is_apex_ui_item,
)
from engine.generator import prepare_benchmark
from engine.grader import grade_all
from engine.oracle_server import create_oracle_server, shutdown_fast, start_server_thread
from engine.sandbox_win32 import protect_path_no_read_up
from engine.taxonomy import classify_failure_taxonomy, summarize_failure_taxonomy_counts
from engine.telemetry import summarize_transcripts
from engine.ui_server import create_ui_server

_SAFE_IDENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _import_aggregate_matrix() -> Callable[[Path, Path], dict[str, Any]]:
    """Lazy-import engine.aggregator.aggregate_matrix so stdlib CLI commands need no numpy/scipy."""
    try:
        from engine.aggregator import aggregate_matrix
    except ImportError as exc:
        raise RuntimeError(
            "Matrix aggregation requires optional stats dependencies (numpy, scipy). "
            "Install them with: pip install numpy scipy"
        ) from exc
    return aggregate_matrix


def _validate_safe_identifier(raw: Any, field_name: str) -> str:
    val = str(raw or "").strip()
    if (
        not val
        or "/" in val
        or "\\" in val
        or ".." in val
        or ":" in val
        or "\x00" in val
        or val in (".", "..")
        or val.endswith(".")
        or not _SAFE_IDENT_RE.match(val)
    ):
        raise ValueError(
            f"Invalid {field_name} {raw!r}: must be a non-empty path-safe identifier "
            "(alphanumerics, '.', '_', '-'; no '/', '\\\\', '..', or trailing '.')"
        )
    return val


def _atomic_write_json(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _load_json_safe(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None


def _resolve_domains(
    raw_domains: Any,
    include_ui: bool | None,
) -> tuple[list[str], bool]:
    base_a = list(APEX_V10_DOMAINS)
    if isinstance(raw_domains, (list, tuple)) and raw_domains:
        doms: list[str] = []
        for d in raw_domains:
            du = str(d).strip().upper()
            if not du or du == "UI":
                continue
            if du not in APEX_V10_DOMAINS:
                raise ValueError(f"Unknown Apex v10.0 domain {d!r}; expected one of {APEX_V10_DOMAINS}")
            if du not in doms:
                doms.append(du)
        if not doms:
            doms = list(base_a)
    else:
        doms = list(base_a)
    has_ui = bool(include_ui)
    return doms, has_ui


def _stop_http_servers(servers: list[tuple[Any, threading.Thread]]) -> None:
    for srv, th in reversed(servers):
        try:
            shutdown_fast(srv, th, timeout=2.0)
        except Exception:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
            try:
                th.join(timeout=2.0)
            except Exception:
                pass


def _canonical_candidate_fingerprint(c_cfg: dict[str, Any]) -> dict[str, Any]:
    """Extract execution-relevant candidate fields for deterministic config hashing."""
    keys = (
        "candidate_id",
        "adapter",
        "profile",
        "provider",
        "model",
        "harness",
        "harness_strategy",
        "base_url",
        "command",
        "transcript_glob",
        "pass_env",
        "timeout_sec",
        "per_task",
        "per_task_max_turns",
        "per_task_max_tool_calls",
        "max_turns",
        "max_tool_calls",
        "max_tokens",
        "temperature",
        "thinking",
        "thinking_budget_tokens",
        "low_il",
        "allow_unverified_cli",
    )
    out: dict[str, Any] = {}
    for k in keys:
        if k in c_cfg and c_cfg[k] is not None:
            out[k] = c_cfg[k]
    return out


def _sha256_canonical(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _extract_secret_canaries(sec_obj: dict[str, Any] | None, *, extra_secrets: tuple[str, ...] = ()) -> list[str]:
    """Extract sealed secret canary tokens (log_hmac_key, ui_launch_key, oracle_token) for leak detection."""
    canaries: list[str] = []
    seen: set[str] = set()
    if isinstance(sec_obj, dict):
        for key in ("log_hmac_key", "ui_launch_key", "oracle_token"):
            val = sec_obj.get(key)
            if isinstance(val, str):
                s = val.strip()
                if len(s) >= 4 and s not in seen:
                    seen.add(s)
                    canaries.append(s)
    for raw in extra_secrets:
        if isinstance(raw, str):
            s = raw.strip()
            if len(s) >= 4 and s not in seen:
                seen.add(s)
                canaries.append(s)
    return canaries


def _prevalidate_builtin_llm_api_keys(candidates: list[dict[str, Any]]) -> None:
    """Upfront validation of MissingAPIKeyError for all pending builtin_llm candidates before spending API money."""
    seen_cids: set[str] = set()
    missing_errors: list[str] = []
    for c_cfg in candidates:
        cid = str(c_cfg.get("candidate_id") or "")
        if cid in seen_cids:
            continue
        seen_cids.add(cid)
        kind = str(c_cfg.get("adapter") or "scripted").strip().lower()
        if kind not in ("builtin_llm", "llm", "rest"):
            continue
        adapter = build_adapter(c_cfg)
        read_key_fn = getattr(adapter, "_read_api_key", None)
        if callable(read_key_fn):
            try:
                read_key_fn()
            except MissingAPIKeyError as exc:
                missing_errors.append(str(exc))
    if missing_errors:
        if len(missing_errors) == 1:
            raise MissingAPIKeyError(missing_errors[0])
        raise MissingAPIKeyError("Missing required LLM API keys:\n  - " + "\n  - ".join(missing_errors))


def _compute_run_config_hash(
    suite: str,
    effective_mode: str,
    c_cfg: dict[str, Any],
    c_domains: list[str],
    c_has_ui: bool,
    seed: str,
    task_filter: dict[str, list[str]] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "suite": suite,
        "mode": effective_mode,
        "domains": sorted(c_domains),
        "has_ui": bool(c_has_ui),
        "seed": seed,
        "candidate": _canonical_candidate_fingerprint(c_cfg),
    }
    if task_filter:
        payload["task_filter"] = {str(k).upper(): list(v) for k, v in sorted(task_filter.items())}
    return _sha256_canonical(payload)


def _extract_cost_usd(obj: Any) -> float:
    if obj is None:
        return 0.0
    if isinstance(obj, dict):
        for container in (obj, obj.get("telemetry"), obj.get("metadata")):
            if isinstance(container, dict):
                val = container.get("cost_usd")
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
                    return float(val)
        return 0.0
    direct = getattr(obj, "cost_usd", None)
    if isinstance(direct, (int, float)) and not isinstance(direct, bool) and direct >= 0:
        return float(direct)
    meta = getattr(obj, "metadata", None)
    if isinstance(meta, dict):
        val = meta.get("cost_usd")
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            return float(val)
    return 0.0


def _call_with_supported_kwargs(fn: Any, base_kwargs: dict[str, Any], extra_kwargs: dict[str, Any]) -> Any:
    """Invoke fn passing base_kwargs plus only those extra_kwargs accepted by fn's signature."""
    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs = dict(base_kwargs)
    for k, v in extra_kwargs.items():
        if accepts_var_kw or k in params:
            kwargs[k] = v
    return fn(**kwargs)


def _build_run_context(
    *,
    workspace: Path,
    oracle_url: str,
    seed: str,
    candidate_id: str,
    domains: list[str],
    active_tasks: dict[str, list[str]] | None,
    ui_url: str | None,
    stage: str,
    transcript_path: Path,
    timeout_sec: int,
    oracle_token: str,
    max_cost_usd: float | None,
) -> RunContext:
    meta: dict[str, Any] = {}
    if oracle_token:
        meta["oracle_token"] = oracle_token
    if max_cost_usd is not None:
        meta["max_cost_usd"] = max_cost_usd
    base = {
        "workspace": workspace,
        "oracle_url": oracle_url,
        "seed": seed,
        "candidate_id": candidate_id,
        "domains": domains,
        "active_tasks": active_tasks,
        "ui_url": ui_url,
        "stage": stage,
        "transcript_path": transcript_path,
        "timeout_sec": timeout_sec,
        "metadata": meta,
    }
    field_names = {f.name for f in dataclasses.fields(RunContext)}
    if "oracle_token" in field_names:
        base["oracle_token"] = oracle_token
    if "max_cost_usd" in field_names:
        base["max_cost_usd"] = max_cost_usd
    return RunContext(**base)


def _invoke_adapter_run(
    adapter: Any,
    ctx: RunContext,
    *,
    oracle_token: str,
    ui_url: str | None,
    max_cost_usd: float | None,
) -> Any:
    sig = inspect.signature(adapter.run)
    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    extra: dict[str, Any] = {}
    candidates = {
        "oracle_token": oracle_token,
        "ui_url": ui_url or "",
        "max_cost_usd": max_cost_usd,
    }
    for k, v in candidates.items():
        if accepts_var_kw or k in params:
            extra[k] = v
    return adapter.run(ctx, **extra)


def _enrich_and_finalize_scorecard(
    scorecard: dict[str, Any],
    cand_cfg: dict[str, Any],
    seed: str,
    include_ui: bool,
    mode: str,
    *,
    run_config_hash: str = "",
    adapter_ok: bool = True,
    adapter_error: str | None = None,
    cost_usd: float | None = None,
) -> dict[str, Any]:
    cand_id = str(cand_cfg["candidate_id"])
    model = str(cand_cfg.get("model") or cand_id)
    harness = str(cand_cfg.get("harness") or cand_cfg.get("harness_strategy") or "default")

    scorecard["candidate_id"] = cand_id
    scorecard["tier_id"] = cand_id
    scorecard["seed"] = seed
    scorecard["model"] = model
    scorecard["harness"] = harness
    scorecard["has_ui"] = include_ui
    scorecard["track"] = "track_a" if include_ui else "track_b"
    scorecard["mode"] = mode
    if run_config_hash:
        scorecard["config_hash"] = run_config_hash

    eff_ok = bool(adapter_ok) and (scorecard.get("adapter_ok", True) is not False) and (
        str(scorecard.get("status", "completed")).lower() != "failed"
    )
    eff_err = adapter_error or scorecard.get("adapter_error") or (scorecard.get("error") if not eff_ok else None)
    scorecard["adapter_ok"] = eff_ok
    scorecard["status"] = "completed" if eff_ok else "failed"
    if not eff_ok:
        scorecard["adapter_error"] = str(eff_err or "Adapter execution failed")

    eff_cost = cost_usd if cost_usd is not None else _extract_cost_usd(scorecard)
    scorecard["cost_usd"] = round(float(eff_cost), 6)

    tel = scorecard.get("telemetry") if isinstance(scorecard.get("telemetry"), dict) else {}
    iso_ok = bool(tel.get("isolation_verified", True)) and not bool(scorecard.get("disqualified", False))
    disq = bool(scorecard.get("disqualified", False)) or (not iso_ok)
    scorecard["disqualified"] = disq
    scorecard["isolation_verified"] = iso_ok

    if disq:
        scorecard["grand_total"] = 0.0
        scorecard["non_ui_total"] = 0.0
        scorecard["track_b_total"] = 0.0
        scorecard["overall_percentage"] = 0.0
        scorecard["total_score"] = 0.0
        scorecard["non_ui_score"] = 0.0
        scorecard["embedded_visual_score"] = 0.0
        scorecard["track_a_total"] = 0.0 if include_ui else None
    else:
        non_ui_tot = float(
            scorecard.get("non_ui_total")
            if scorecard.get("non_ui_total") is not None
            else sum(float(v) for v in (scorecard.get("domain_scores") or {}).values() if v is not None)
        )
        scorecard["non_ui_total"] = round(non_ui_tot, 2)
        scorecard["track_b_total"] = round(non_ui_tot, 2)
        if include_ui:
            scorecard["track_a_total"] = round(float(scorecard.get("grand_total", non_ui_tot)), 2)
        else:
            scorecard["track_a_total"] = None

    events = classify_failure_taxonomy(scorecard)
    scorecard["failure_taxonomy"] = summarize_failure_taxonomy_counts(events)
    scorecard["failure_taxonomy_events"] = events
    return scorecard


def _resolve_prep_task_filter(
    run_domains: list[str],
    run_include_ui: bool,
    cfg_task_filter: dict[str, list[str]] | None,
) -> dict[str, list[str]] | None:
    if cfg_task_filter is None and run_include_ui:
        return None
    out: dict[str, list[str]] = {}
    for dom in run_domains:
        if cfg_task_filter is not None and dom in cfg_task_filter:
            tids = list(cfg_task_filter[dom])
        else:
            tids = list(APEX_V10_BY_DOMAIN.get(dom, ()))
        if not run_include_ui:
            tids = [t for t in tids if not is_apex_ui_item(t)]
        out[dom] = tids
    return out


def _execute_single_run(
    cand_cfg: dict[str, Any],
    seed: str,
    out_dir: Path,
    suite: str,
    run_domains: list[str],
    run_include_ui: bool,
    mode: str,
    *,
    task_filter: dict[str, list[str]] | None = None,
    run_config_hash: str = "",
    max_cost_usd: float | None = None,
) -> tuple[str, str, dict[str, Any], Path]:
    cand_id = _validate_safe_identifier(cand_cfg["candidate_id"], "candidate_id")
    seed = _validate_safe_identifier(seed, "seed")
    model = str(cand_cfg.get("model") or cand_id)
    harness = str(cand_cfg.get("harness") or cand_cfg.get("harness_strategy") or "default")
    label = str(cand_cfg.get("label") or f"{model} + {harness}")
    timeout_sec = int(cand_cfg.get("timeout_sec") or 1200)

    run_root = out_dir / "runs" / cand_id / seed
    ws_dir = run_root / "workspace"
    sealed_dir = run_root / "sealed"
    secret_path = sealed_dir / "sealed_secret.json"
    ora_log_path = sealed_dir / "oracle_log.json"
    ui_log_path = sealed_dir / "ui_log.json"
    scorecard_path = run_root / "scorecard.json"
    failed_scorecard_path = run_root / "failed_scorecard.json"
    transcript_path = run_root / "aibench_transcript.jsonl"

    for stale in (ws_dir, sealed_dir):
        if stale.exists():
            shutil.rmtree(stale)
    transcript_path.unlink(missing_ok=True)
    scorecard_path.unlink(missing_ok=True)
    failed_scorecard_path.unlink(missing_ok=True)

    ws_dir.mkdir(parents=True, exist_ok=True)
    sealed_dir.mkdir(parents=True, exist_ok=True)
    protect_path_no_read_up(sealed_dir)

    adapter = build_adapter(cand_cfg)
    adapter_ok = True
    adapter_error: str | None = None
    run_cost_usd: float = 0.0

    prep_task_filter = _resolve_prep_task_filter(run_domains, run_include_ui, task_filter)
    prepare_benchmark(
        seed,
        ws_dir,
        secret_path,
        oracle_port=0,
        ui_port=0,
        suite=suite,
        domains=run_domains,
        task_filter=prep_task_filter,
    )
    protect_path_no_read_up(sealed_dir)
    protect_path_no_read_up(secret_path)

    sec_obj = _load_json_safe(secret_path) or {}
    oracle_token = str(sec_obj.get("oracle_token") or "")

    servers: list[tuple[Any, threading.Thread]] = []
    transcript_paths: list[Path] = []
    live_launch_key = ""
    try:
        ora_srv, _ = create_oracle_server(secret_path, ora_log_path, host="127.0.0.1", port=0)
        ora_port = ora_srv.server_address[1]
        ora_th = start_server_thread(ora_srv, poll_interval=0.05)
        servers.append((ora_srv, ora_th))
        oracle_url = f"http://127.0.0.1:{ora_port}"

        ui_url: str | None = None
        if run_include_ui:
            ui_srv, _, launch_key = create_ui_server(
                secret_path,
                ui_log_path,
                host="127.0.0.1",
                port=0,
                cat_only_mode=True,
            )
            live_launch_key = str(launch_key or "")
            ui_port = ui_srv.server_address[1]
            ui_th = start_server_thread(ui_srv, poll_interval=0.05)
            servers.append((ui_srv, ui_th))
            ui_url = f"http://127.0.0.1:{ui_port}/?launch_key={launch_key}"

        ep_payload: dict[str, Any] = {"oracle_url": oracle_url}
        if oracle_token:
            ep_payload["oracle_token"] = oracle_token
        _atomic_write_json(ws_dir / "endpoint.json", ep_payload)

        ctx = _build_run_context(
            workspace=ws_dir,
            oracle_url=oracle_url,
            seed=seed,
            candidate_id=cand_id,
            domains=list(run_domains),
            active_tasks=None,
            ui_url=ui_url,
            stage="full",
            transcript_path=transcript_path,
            timeout_sec=timeout_sec,
            oracle_token=oracle_token,
            max_cost_usd=max_cost_usd,
        )
        res = _invoke_adapter_run(
            adapter,
            ctx,
            oracle_token=oracle_token,
            ui_url=ui_url,
            max_cost_usd=max_cost_usd,
        )
        transcript_paths = list(res.transcript_paths)
        run_cost_usd = _extract_cost_usd(res)
        if not getattr(res, "ok", True):
            adapter_ok = False
            adapter_error = str(getattr(res, "error", None) or "Adapter returned ok=False")
    finally:
        _stop_http_servers(servers)

    if not transcript_paths and transcript_path.exists():
        transcript_paths = [transcript_path]

    explicit_transcripts: list[Path] = list(transcript_paths)
    secret_canaries = _extract_secret_canaries(
        sec_obj,
        extra_secrets=(live_launch_key,) if live_launch_key else (),
    )
    grade_sig = inspect.signature(grade_all)
    grade_accepts_canaries = (
        "secret_canaries" in grade_sig.parameters
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in grade_sig.parameters.values())
    )
    grade_extras: dict[str, Any] = {}
    if sec_obj:
        grade_extras["secret_data"] = sec_obj
    if secret_canaries:
        grade_extras["secret_canaries"] = secret_canaries

    scorecard = _call_with_supported_kwargs(
        grade_all,
        {
            "workspace_dir": ws_dir,
            "secret_path": secret_path,
            "oracle_log_path": ora_log_path,
            "ui_log_path": ui_log_path if run_include_ui else None,
            "model_label": f"{label} ({seed})",
            "transcript_paths": explicit_transcripts,
        },
        grade_extras,
    )
    if secret_canaries and not grade_accepts_canaries:
        telem = summarize_transcripts(
            explicit_transcripts,
            float(scorecard.get("grand_total", 0.0)),
            allowed_workspace=ws_dir,
            secret_canaries=secret_canaries,
        )
        scorecard["telemetry"] = telem
        if not telem.get("isolation_verified", True):
            scorecard["disqualified"] = True
            scorecard["isolation_verified"] = False
            scorecard["grand_total"] = 0.0
            scorecard["overall_percentage"] = 0.0
            scorecard["non_ui_total"] = 0.0
            scorecard["non_ui_percentage"] = 0.0
            scorecard["track_b_total"] = 0.0
            scorecard["track_b_percentage"] = 0.0
            scorecard["total_score"] = 0.0
            scorecard["non_ui_score"] = 0.0
            scorecard["embedded_visual_score"] = 0.0
            if scorecard.get("track_a_total") is not None:
                scorecard["track_a_total"] = 0.0
            telem["points_per_100_tool_calls"] = 0.0
            telem["points_per_10k_output_tokens"] = 0.0

    scorecard = _enrich_and_finalize_scorecard(
        scorecard,
        cand_cfg,
        seed,
        run_include_ui,
        mode,
        run_config_hash=run_config_hash,
        adapter_ok=adapter_ok,
        adapter_error=adapter_error,
        cost_usd=run_cost_usd,
    )
    if scorecard.get("status") == "failed":
        _atomic_write_json(failed_scorecard_path, scorecard)
        return cand_id, seed, scorecard, failed_scorecard_path

    _atomic_write_json(scorecard_path, scorecard)
    return cand_id, seed, scorecard, scorecard_path


def _estimate_run_items(
    domains: list[str],
    *,
    include_ui: bool = False,
    task_filter: dict[str, list[str]] | None = None,
) -> tuple[int, str]:
    if task_filter is not None:
        eff = _resolve_prep_task_filter(domains, include_ui, task_filter) or {}
        n = sum(len(v) for v in eff.values())
        return n, str(n)
    n = len(get_apex_v10_item_ids(domains=domains, include_ui=include_ui))
    return n, str(n)


def _estimate_run_cost_usd(c_cfg: dict[str, Any], est_items: int) -> float:
    ad = str(c_cfg.get("adapter") or "scripted").strip().lower()
    if ad == "scripted":
        return 0.0
    if ad == "builtin_llm":
        return round(est_items * 0.08, 2)
    return 0.0


def _build_stdlib_matrix_summary(
    *,
    run_state: dict[str, Any],
    out_dir: Path,
    active_domains: list[str],
    cand_meta_map: dict[str, dict[str, Any]],
    matrix_config_hash: str,
    completed_runs: list[dict[str, Any]],
    failed_runs: list[dict[str, Any]],
    skipped_budget_runs: list[dict[str, Any]],
    cost_summary: dict[str, Any],
) -> dict[str, Any]:
    """Pure-stdlib summary builder used when skip_aggregate=True (zero numpy/scipy dependency)."""
    by_cid: dict[str, list[dict[str, Any]]] = {}
    for entry in completed_runs:
        cid = str(entry.get("candidate_id") or "")
        if not cid:
            continue
        sc_rel = entry.get("scorecard_path")
        sc_disk: dict[str, Any] | None = None
        if isinstance(sc_rel, str) and sc_rel.strip():
            sc_p = Path(sc_rel)
            if not sc_p.is_absolute():
                sc_p = out_dir / sc_p
            sc_disk = _load_json_safe(sc_p)
        by_cid.setdefault(cid, []).append(sc_disk if isinstance(sc_disk, dict) else dict(entry))

    tiers: list[dict[str, Any]] = []
    for cid, cmeta in cand_meta_map.items():
        c_scs = by_cid.get(cid, [])
        if not c_scs:
            continue
        n_seeds = len(c_scs)
        iso_passed = sum(
            1
            for sc in c_scs
            if bool(sc.get("isolation_verified", True)) and not bool(sc.get("disqualified", False))
        )
        all_disq = iso_passed == 0
        all_iso = iso_passed == n_seeds and n_seeds > 0
        tb_vals: list[float] = []
        ta_vals: list[float] = []
        for sc in c_scs:
            is_d = bool(sc.get("disqualified", False)) or not bool(sc.get("isolation_verified", True))
            tb_v = 0.0 if is_d else float(sc.get("track_b_total", sc.get("non_ui_total", 0.0)))
            tb_vals.append(tb_v)
            if sc.get("has_ui") or sc.get("track_a_total") is not None:
                ta_v = 0.0 if is_d else float(sc.get("track_a_total", sc.get("grand_total", tb_v)))
                ta_vals.append(ta_v)

        tier_obj: dict[str, Any] = {
            "candidate_id": cid,
            "tier_id": cid,
            "model": cmeta["model"],
            "harness": cmeta["harness"],
            "label": cmeta["label"],
            "short_label": cmeta.get("short_label", cid),
            "has_ui": bool(ta_vals),
            "n_seeds": n_seeds,
            "disqualified": all_disq,
            "isolation_verified": all_iso,
            "isolation_passed": iso_passed,
            "isolation_total": n_seeds,
            "track_b": {
                "mean": round(sum(tb_vals) / len(tb_vals), 2) if tb_vals else 0.0,
                "n": len(tb_vals),
            },
            "track_a": (
                {"mean": round(sum(ta_vals) / len(ta_vals), 2), "n": len(ta_vals)}
                if ta_vals
                else None
            ),
        }
        tiers.append(tier_obj)

    tiers.sort(
        key=lambda t: (
            1 if t["disqualified"] else 0,
            -float(t["track_b"]["mean"]),
            t["candidate_id"],
        )
    )
    return {
        "ok": bool(completed_runs) and len(failed_runs) == 0,
        "schema_version": "7.0",
        "suite": "apex",
        "suite_version": "10.0",
        "benchmark": run_state["benchmark"],
        "active_domains": active_domains,
        "cat_mode": False,
        "skipped_aggregation": True,
        "config_hash": matrix_config_hash,
        "n_candidates": len(tiers),
        "n_completed_runs": len(completed_runs),
        "n_failed_runs": len(failed_runs),
        "failed_runs": failed_runs,
        "n_skipped_budget": len(skipped_budget_runs),
        "n_skipped_budget_runs": len(skipped_budget_runs),
        "skipped_budget_runs": skipped_budget_runs,
        "cost_summary": cost_summary,
        "tiers": tiers,
    }


def run_matrix(
    config: dict[str, Any],
    out_dir: Path,
    concurrency: int = 1,
    resume: bool = False,
    mode_override: str | None = None,
    *,
    force_resume: bool = False,
    dry_run: bool = False,
    skip_aggregate: bool = False,
    max_cost_usd: float | None = None,
) -> dict[str, Any]:
    """Execute a multi-candidate, multi-seed AIBench-2026 Apex v10.0 matrix with isolation, resume, budgets, and aggregation."""
    out_dir = Path(out_dir)

    if max_cost_usd is not None:
        max_cost_usd = float(max_cost_usd)
        if max_cost_usd < 0.0:
            raise ValueError(f"max_cost_usd must be >= 0, got {max_cost_usd}")

    raw_suite = str(config.get("suite") or "apex").strip().lower()
    if raw_suite not in ("apex", "apex-v10", "apex_v10", "v10", "10", "10.0"):
        raise ValueError(
            f"Unsupported benchmark suite {raw_suite!r} in AIBench-v10-Apex; expected 'apex'. "
            "Use the corresponding standalone release package in releases/ for earlier benchmark generations."
        )
    suite = "apex"

    effective_mode = str(mode_override or config.get("mode") or "full").strip().lower()
    if effective_mode == "adaptive":
        raise ValueError(
            "Adaptive 2PL-IRT CAT mode is not part of AIBench-v10-Apex; "
            "use the AIBench-v4-v7-Legacy release package (releases/AIBench-v4-v7-Legacy) for adaptive CAT runs."
        )
    if effective_mode != "full":
        raise ValueError(f"Unsupported run mode {effective_mode!r} in AIBench-v10-Apex; expected 'full'.")

    raw_tf = config.get("task_filter")
    cfg_task_filter: dict[str, list[str]] | None = None
    if isinstance(raw_tf, dict):
        cfg_task_filter = {
            str(dom).strip().upper(): [str(tid).strip().upper() for tid in tids]
            for dom, tids in raw_tf.items()
            if isinstance(tids, list)
        }

    top_include_ui = config.get("include_ui")
    top_domains, top_has_ui = _resolve_domains(
        config.get("domains"),
        bool(top_include_ui) if top_include_ui is not None else False,
    )

    raw_seeds = config.get("seeds") or ["apex_v10_cal_s1"]
    seeds: list[str] = []
    for raw_s in raw_seeds:
        s_clean = _validate_safe_identifier(raw_s, "seed")
        if s_clean not in seeds:
            seeds.append(s_clean)

    candidates = [dict(c) for c in (config.get("candidates") or []) if isinstance(c, dict)]
    if not candidates:
        raise ValueError("Matrix config must define at least one candidate in 'candidates'")

    state_path = out_dir / "run_state.json"
    existing_state = (_load_json_safe(state_path) or {}) if resume else {}
    existing_runs = existing_state.get("runs") if isinstance(existing_state.get("runs"), dict) else {}

    cand_meta_map: dict[str, dict[str, Any]] = {}
    all_active_domains: list[str] = list(top_domains)
    jobs: list[tuple[dict[str, Any], str, list[str], bool, str]] = []

    for c_cfg in candidates:
        cid = _validate_safe_identifier(c_cfg.get("candidate_id"), "candidate_id")
        if cid in cand_meta_map:
            raise ValueError(f"Duplicate candidate_id in matrix config: {cid!r}")
        c_cfg["candidate_id"] = cid
        c_inc_ui = c_cfg.get("include_ui")
        c_domains, c_has_ui = _resolve_domains(
            c_cfg.get("domains", top_domains),
            bool(c_inc_ui) if c_inc_ui is not None else top_has_ui,
        )
        for d in c_domains:
            if d not in all_active_domains:
                all_active_domains.append(d)

        cand_meta_map[cid] = {
            "candidate_id": cid,
            "model": str(c_cfg.get("model") or cid),
            "harness": str(c_cfg.get("harness") or c_cfg.get("harness_strategy") or "default"),
            "label": str(c_cfg.get("label") or f"{c_cfg.get('model', cid)} + {c_cfg.get('harness', 'default')}"),
            **({"short_label": c_cfg["short_label"]} if c_cfg.get("short_label") else {}),
            **({"color": c_cfg["color"]} if c_cfg.get("color") else {}),
        }
        for seed in seeds:
            run_hash = _compute_run_config_hash(
                suite,
                effective_mode,
                c_cfg,
                c_domains,
                c_has_ui,
                seed,
                task_filter=cfg_task_filter,
            )
            jobs.append((c_cfg, seed, c_domains, c_has_ui, run_hash))

    matrix_config_hash = _sha256_canonical(
        {
            "suite": suite,
            "mode": effective_mode,
            "active_domains": sorted(all_active_domains),
            "seeds": seeds,
            "run_hashes": {f"{c['candidate_id']}::{s}": rh for c, s, _, _, rh in jobs},
        }
    )

    if resume and existing_state and not force_resume:
        prev_mat_hash = existing_state.get("config_hash")
        if prev_mat_hash and prev_mat_hash != matrix_config_hash:
            print(
                f"[resume] Matrix config_hash changed ({str(prev_mat_hash)[:12]} -> {matrix_config_hash[:12]}); "
                "re-validating per-run checkpoints (pass --force-resume to bypass).",
                file=sys.stderr,
                flush=True,
            )

    def _can_reuse_completed(
        cid: str,
        seed: str,
        c_domains: list[str],
        run_hash: str,
        sc_path: Path,
        prev_entry: dict[str, Any],
    ) -> tuple[bool, dict[str, Any] | None, str]:
        sc_disk = _load_json_safe(sc_path)
        if sc_disk is None:
            return False, None, "missing_scorecard"
        if str(sc_disk.get("status", "completed")).lower() == "failed" or sc_disk.get("adapter_ok") is False:
            return False, None, "previous_failed"
        if prev_entry.get("status", "completed") != "completed":
            return False, None, "manifest_not_completed"
        if (
            str(sc_disk.get("candidate_id", cid)) != cid
            or str(sc_disk.get("seed", seed)) != seed
            or str(sc_disk.get("mode", effective_mode)) != effective_mode
        ):
            return False, None, "identity_or_mode_mismatch"
        if force_resume:
            return True, sc_disk, "force_resume"
        prev_hash = prev_entry.get("config_hash") or sc_disk.get("config_hash")
        if prev_hash:
            if str(prev_hash) != run_hash:
                return False, None, "config_hash_mismatch"
            return True, sc_disk, "hash_matched"
        prev_suite = str(existing_state.get("suite") or suite).lower()
        if prev_suite != suite:
            return False, None, "suite_mismatch"
        prev_model = str(prev_entry.get("model") or sc_disk.get("model") or "")
        prev_harness = str(prev_entry.get("harness") or sc_disk.get("harness") or "")
        if prev_model and prev_model != cand_meta_map[cid]["model"]:
            return False, None, "model_mismatch"
        if prev_harness and prev_harness != cand_meta_map[cid]["harness"]:
            return False, None, "harness_mismatch"
        prev_doms = sc_disk.get("active_domains")
        if isinstance(prev_doms, list) and sorted(str(d) for d in prev_doms) != sorted(c_domains):
            return False, None, "domains_mismatch"
        return True, sc_disk, "legacy_matched"

    if dry_run:
        planned_runs: list[dict[str, Any]] = []
        est_total_items = 0
        est_total_cost = 0.0
        resumed_cnt = 0
        for c_cfg, seed, c_domains, c_has_ui, run_hash in jobs:
            cid = str(c_cfg["candidate_id"])
            rkey = f"{cid}::{seed}"
            sc_path = out_dir / "runs" / cid / seed / "scorecard.json"
            prev_entry = existing_runs.get(rkey) if isinstance(existing_runs.get(rkey), dict) else {}
            would_resume = False
            if resume:
                would_resume, _, _ = _can_reuse_completed(cid, seed, c_domains, run_hash, sc_path, prev_entry)
            est_n, est_lbl = _estimate_run_items(
                c_domains, include_ui=c_has_ui, task_filter=cfg_task_filter
            )
            est_cost = 0.0 if would_resume else _estimate_run_cost_usd(c_cfg, est_n)
            if would_resume:
                resumed_cnt += 1
            else:
                est_total_items += est_n
                est_total_cost += est_cost
            planned_runs.append(
                {
                    "candidate_id": cid,
                    "seed": seed,
                    "adapter": str(c_cfg.get("adapter") or "scripted"),
                    "model": cand_meta_map[cid]["model"],
                    "harness": cand_meta_map[cid]["harness"],
                    "domains": list(c_domains),
                    "has_ui": c_has_ui,
                    "estimated_items": est_lbl,
                    "estimated_cost_usd": est_cost,
                    "would_resume": would_resume,
                    "config_hash": run_hash[:12],
                }
            )
        est_total_cost = round(est_total_cost, 2)
        print(
            f"[dry-run] suite={suite} mode={effective_mode} runs={len(jobs)} "
            f"(pending={len(jobs) - resumed_cnt}, resumed={resumed_cnt}) "
            f"domains={len(all_active_domains)} est_items~={est_total_items} "
            f"est_cost~=${est_total_cost:.2f}"
            + (f" max_cost_usd=${max_cost_usd:.2f}" if max_cost_usd is not None else ""),
            file=sys.stderr,
            flush=True,
        )
        return {
            "ok": True,
            "dry_run": True,
            "schema_version": "7.0",
            "suite": suite,
            "suite_version": "10.0",
            "mode": effective_mode,
            "cat_mode": False,
            "config_hash": matrix_config_hash,
            "active_domains": all_active_domains,
            "total_runs": len(jobs),
            "pending_runs": len(jobs) - resumed_cnt,
            "resumed_runs": resumed_cnt,
            "estimated_total_items": est_total_items,
            "estimated_cost_usd": est_total_cost,
            "max_cost_usd": max_cost_usd,
            "planned_runs": planned_runs,
            "tiers": [],
        }

    aggregate_matrix_fn: Callable[[Path, Path], dict[str, Any]] | None = None
    if not skip_aggregate:
        aggregate_matrix_fn = _import_aggregate_matrix()

    suite_ver_cfg = str(config.get("suite_version") or ("10.0" if suite == "apex" else "")).strip() or "10.0"
    run_state: dict[str, Any] = {
        "schema_version": "7.0",
        "suite_version": suite_ver_cfg,
        "config_hash": matrix_config_hash,
        "benchmark": str(
            config.get("benchmark")
            or f"AIBench-2026 Apex v{suite_ver_cfg} ({len(all_active_domains)}-Domain Multi-Candidate Matrix)"
        ),
        "suite": suite,
        "mode": effective_mode,
        "active_domains": all_active_domains,
        "seeds": seeds,
        "candidates": cand_meta_map,
        "runs": {},
        "cumulative_cost_usd": 0.0,
        "max_cost_usd": max_cost_usd,
        "budget_exceeded": False,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if isinstance(config.get("model_transparency_notes"), list):
        run_state["model_transparency_notes"] = list(config["model_transparency_notes"])
    if config.get("security_case_study") is not None:
        run_state["security_case_study"] = config["security_case_study"]

    pending_non_ui: list[tuple[dict[str, Any], str, list[str], bool, str]] = []
    pending_ui: list[tuple[dict[str, Any], str, list[str], bool, str]] = []
    total_jobs = len(jobs)
    done_counter = 0
    cumulative_cost_usd = 0.0

    for c_cfg, seed, c_domains, c_has_ui, run_hash in jobs:
        cid = str(c_cfg["candidate_id"])
        rkey = f"{cid}::{seed}"
        sc_path = out_dir / "runs" / cid / seed / "scorecard.json"
        prev_entry = existing_runs.get(rkey) if isinstance(existing_runs.get(rkey), dict) else {}

        if resume:
            ok_reuse, sc_disk, reason = _can_reuse_completed(cid, seed, c_domains, run_hash, sc_path, prev_entry)
            if ok_reuse and sc_disk is not None:
                done_counter += 1
                cached_cost = _extract_cost_usd(sc_disk) or _extract_cost_usd(prev_entry)
                cumulative_cost_usd += cached_cost
                run_state["runs"][rkey] = {
                    "status": "completed",
                    "candidate_id": cid,
                    "seed": seed,
                    "model": cand_meta_map[cid]["model"],
                    "harness": cand_meta_map[cid]["harness"],
                    "has_ui": bool(sc_disk.get("has_ui", c_has_ui)),
                    "track": str(sc_disk.get("track", "track_a" if c_has_ui else "track_b")),
                    "mode": effective_mode,
                    "config_hash": run_hash,
                    "cost_usd": round(cached_cost, 6),
                    "disqualified": bool(sc_disk.get("disqualified", False)),
                    "isolation_verified": bool(sc_disk.get("isolation_verified", True)),
                    "scorecard_path": str(sc_path.relative_to(out_dir)).replace("\\", "/"),
                }
                print(
                    f"[{done_counter}/{total_jobs}] RESUME candidate={cid} seed={seed} ({reason})",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            elif reason in ("config_hash_mismatch", "suite_mismatch", "model_mismatch", "harness_mismatch", "domains_mismatch"):
                print(
                    f"[resume] Invalidating stale checkpoint for {rkey} ({reason})",
                    file=sys.stderr,
                    flush=True,
                )

        if c_has_ui:
            pending_ui.append((c_cfg, seed, c_domains, c_has_ui, run_hash))
        else:
            pending_non_ui.append((c_cfg, seed, c_domains, c_has_ui, run_hash))

    _prevalidate_builtin_llm_api_keys([c_cfg for c_cfg, *_ in (*pending_non_ui, *pending_ui)])

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "runs").mkdir(parents=True, exist_ok=True)
    run_state["cumulative_cost_usd"] = round(cumulative_cost_usd, 6)
    _atomic_write_json(state_path, run_state)

    state_lock = threading.Lock()
    budget_exceeded_flag = False
    failed_runs: list[dict[str, Any]] = []

    def _remaining_budget() -> float | None:
        if max_cost_usd is None:
            return None
        with state_lock:
            return max(0.0, max_cost_usd - cumulative_cost_usd)

    def _is_budget_exceeded() -> bool:
        nonlocal budget_exceeded_flag
        if max_cost_usd is None:
            return False
        with state_lock:
            if cumulative_cost_usd >= max_cost_usd:
                budget_exceeded_flag = True
                return True
            return budget_exceeded_flag

    def _record_skipped_budget(cid: str, seed: str, c_has_ui: bool, run_hash: str) -> None:
        nonlocal done_counter
        rkey = f"{cid}::{seed}"
        with state_lock:
            done_counter += 1
            idx = done_counter
            run_state["runs"][rkey] = {
                "status": "skipped_budget",
                "candidate_id": cid,
                "seed": seed,
                "model": cand_meta_map[cid]["model"],
                "harness": cand_meta_map[cid]["harness"],
                "has_ui": c_has_ui,
                "track": "track_a" if c_has_ui else "track_b",
                "mode": effective_mode,
                "config_hash": run_hash,
                "error": f"Skipped: max_cost_usd (${max_cost_usd:.4f}) exceeded",
            }
            run_state["budget_exceeded"] = True
            run_state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _atomic_write_json(state_path, run_state)
        print(f"[{idx}/{total_jobs}] SKIP-BUDGET candidate={cid} seed={seed}", file=sys.stderr, flush=True)

    def _record_failure(
        cid: str,
        seed: str,
        c_has_ui: bool,
        run_hash: str,
        err_msg: str,
        tb_summary: str = "",
        cost_usd: float = 0.0,
        failed_sc_path: Path | None = None,
    ) -> None:
        nonlocal done_counter, cumulative_cost_usd, budget_exceeded_flag
        rkey = f"{cid}::{seed}"
        entry: dict[str, Any] = {
            "status": "failed",
            "candidate_id": cid,
            "seed": seed,
            "model": cand_meta_map[cid]["model"],
            "harness": cand_meta_map[cid]["harness"],
            "has_ui": c_has_ui,
            "track": "track_a" if c_has_ui else "track_b",
            "mode": effective_mode,
            "config_hash": run_hash,
            "adapter_ok": False,
            "adapter_error": err_msg,
            "error": err_msg,
            "cost_usd": round(float(cost_usd), 6),
        }
        if tb_summary:
            entry["traceback"] = tb_summary
        if failed_sc_path is not None and failed_sc_path.exists():
            entry["failed_scorecard_path"] = str(failed_sc_path.relative_to(out_dir)).replace("\\", "/")
        with state_lock:
            done_counter += 1
            idx = done_counter
            cumulative_cost_usd += max(0.0, float(cost_usd))
            run_state["cumulative_cost_usd"] = round(cumulative_cost_usd, 6)
            if max_cost_usd is not None and cumulative_cost_usd >= max_cost_usd:
                budget_exceeded_flag = True
                run_state["budget_exceeded"] = True
            run_state["runs"][rkey] = entry
            failed_runs.append(dict(entry))
            run_state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _atomic_write_json(state_path, run_state)
        print(f"[{idx}/{total_jobs}] FAILED candidate={cid} seed={seed} error={err_msg}", file=sys.stderr, flush=True)

    def _record_completion(
        cid: str,
        seed: str,
        sc: dict[str, Any],
        sc_path: Path,
        c_has_ui: bool,
        run_hash: str,
        elapsed_s: float,
    ) -> None:
        nonlocal done_counter, cumulative_cost_usd, budget_exceeded_flag
        run_cost = _extract_cost_usd(sc)
        if sc.get("status") == "failed" or sc.get("adapter_ok") is False:
            _record_failure(
                cid,
                seed,
                c_has_ui,
                run_hash,
                str(sc.get("adapter_error") or sc.get("error") or "Adapter execution failed"),
                cost_usd=run_cost,
                failed_sc_path=sc_path,
            )
            return

        rkey = f"{cid}::{seed}"
        entry: dict[str, Any] = {
            "status": "completed",
            "candidate_id": cid,
            "seed": seed,
            "model": cand_meta_map[cid]["model"],
            "harness": cand_meta_map[cid]["harness"],
            "has_ui": c_has_ui,
            "track": "track_a" if c_has_ui else "track_b",
            "mode": effective_mode,
            "config_hash": run_hash,
            "cost_usd": round(run_cost, 6),
            "disqualified": bool(sc.get("disqualified", False)),
            "isolation_verified": bool(sc.get("isolation_verified", True)),
            "scorecard_path": str(sc_path.relative_to(out_dir)).replace("\\", "/"),
        }
        with state_lock:
            done_counter += 1
            idx = done_counter
            cumulative_cost_usd += max(0.0, run_cost)
            run_state["cumulative_cost_usd"] = round(cumulative_cost_usd, 6)
            if max_cost_usd is not None and cumulative_cost_usd >= max_cost_usd:
                budget_exceeded_flag = True
                run_state["budget_exceeded"] = True
            run_state["runs"][rkey] = entry
            run_state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _atomic_write_json(state_path, run_state)

        metric_str = f"score={float(sc.get('non_ui_total', sc.get('grand_total', 0.0))):.2f}"
        if sc.get("disqualified"):
            metric_str += " [DISQUALIFIED]"
        cost_str = f" cost=${run_cost:.4f}" if run_cost > 0 else ""
        print(
            f"[{idx}/{total_jobs}] DONE candidate={cid} seed={seed} {metric_str}{cost_str} ({elapsed_s:.1f}s)",
            file=sys.stderr,
            flush=True,
        )

    def _run_job_wrapper(
        c_cfg: dict[str, Any],
        seed: str,
        c_domains: list[str],
        c_has_ui: bool,
        run_hash: str,
    ) -> tuple[str, str, dict[str, Any], Path, float] | None:
        cid = str(c_cfg["candidate_id"])
        if _is_budget_exceeded():
            return None
        print(
            f"[run] START candidate={cid} seed={seed} mode={effective_mode} domains={len(c_domains)}",
            file=sys.stderr,
            flush=True,
        )
        t0 = time.monotonic()
        cid_out, seed_out, sc, sc_path = _execute_single_run(
            c_cfg,
            seed,
            out_dir,
            suite,
            c_domains,
            c_has_ui,
            effective_mode,
            task_filter=cfg_task_filter,
            run_config_hash=run_hash,
            max_cost_usd=_remaining_budget(),
        )
        return cid_out, seed_out, sc, sc_path, time.monotonic() - t0

    if pending_non_ui:
        workers = max(1, min(int(concurrency), len(pending_non_ui)))
        if max_cost_usd is not None and int(concurrency) > 1:
            workers = 1
        if workers == 1:
            for c_cfg, seed, c_domains, c_has_ui, run_hash in pending_non_ui:
                cid = str(c_cfg["candidate_id"])
                if _is_budget_exceeded():
                    _record_skipped_budget(cid, seed, c_has_ui, run_hash)
                    continue
                try:
                    out = _run_job_wrapper(c_cfg, seed, c_domains, c_has_ui, run_hash)
                except MissingAPIKeyError:
                    raise
                except Exception as exc:
                    tb_lines = traceback.format_exc().strip().splitlines()
                    _record_failure(cid, seed, c_has_ui, run_hash, f"{type(exc).__name__}: {exc}", tb_summary="\n".join(tb_lines[-6:]))
                    continue
                if out is None:
                    _record_skipped_budget(cid, seed, c_has_ui, run_hash)
                    continue
                cid_out, seed_out, sc, sc_path, dt = out
                _record_completion(cid_out, seed_out, sc, sc_path, c_has_ui, run_hash, dt)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs: dict[Any, tuple[dict[str, Any], str, bool, str]] = {}
                for c_cfg, seed, c_domains, c_has_ui, run_hash in pending_non_ui:
                    if _is_budget_exceeded():
                        _record_skipped_budget(str(c_cfg["candidate_id"]), seed, c_has_ui, run_hash)
                        continue
                    fut = pool.submit(_run_job_wrapper, c_cfg, seed, c_domains, c_has_ui, run_hash)
                    futs[fut] = (c_cfg, seed, c_has_ui, run_hash)

                for fut in as_completed(futs):
                    c_cfg, seed, c_has_ui, run_hash = futs[fut]
                    cid = str(c_cfg["candidate_id"])
                    try:
                        out = fut.result()
                    except MissingAPIKeyError:
                        for pending_f in futs:
                            pending_f.cancel()
                        raise
                    except Exception as exc:
                        tb_lines = traceback.format_exc().strip().splitlines()
                        _record_failure(cid, seed, c_has_ui, run_hash, f"{type(exc).__name__}: {exc}", tb_summary="\n".join(tb_lines[-6:]))
                        continue
                    if out is None:
                        _record_skipped_budget(cid, seed, c_has_ui, run_hash)
                        continue
                    cid_out, seed_out, sc, sc_path, dt = out
                    _record_completion(cid_out, seed_out, sc, sc_path, c_has_ui, run_hash, dt)
                    if _is_budget_exceeded():
                        for pending_f in futs:
                            pending_f.cancel()

    for c_cfg, seed, c_domains, c_has_ui, run_hash in pending_ui:
        cid = str(c_cfg["candidate_id"])
        if _is_budget_exceeded():
            _record_skipped_budget(cid, seed, c_has_ui, run_hash)
            continue
        try:
            out = _run_job_wrapper(c_cfg, seed, c_domains, c_has_ui, run_hash)
        except MissingAPIKeyError:
            raise
        except Exception as exc:
            tb_lines = traceback.format_exc().strip().splitlines()
            _record_failure(cid, seed, c_has_ui, run_hash, f"{type(exc).__name__}: {exc}", tb_summary="\n".join(tb_lines[-6:]))
            continue
        if out is None:
            _record_skipped_budget(cid, seed, c_has_ui, run_hash)
            continue
        cid_out, seed_out, sc, sc_path, dt = out
        _record_completion(cid_out, seed_out, sc, sc_path, c_has_ui, run_hash, dt)

    completed_runs = [
        r for r in run_state["runs"].values() if isinstance(r, dict) and r.get("status") == "completed"
    ]
    persisted_failed_runs = [
        dict(r) for r in run_state["runs"].values() if isinstance(r, dict) and r.get("status") == "failed"
    ]
    skipped_budget_runs = [
        dict(r) for r in run_state["runs"].values() if isinstance(r, dict) and r.get("status") == "skipped_budget"
    ]
    final_budget_exceeded = bool(budget_exceeded_flag or skipped_budget_runs)
    cost_summary: dict[str, Any] = {
        "cumulative_cost_usd": round(cumulative_cost_usd, 6),
        "max_cost_usd": max_cost_usd,
        "budget_exceeded": final_budget_exceeded,
    }

    run_state["schema_version"] = "7.0"
    run_state["config_hash"] = matrix_config_hash
    run_state["cumulative_cost_usd"] = round(cumulative_cost_usd, 6)
    run_state["max_cost_usd"] = max_cost_usd
    run_state["budget_exceeded"] = final_budget_exceeded
    run_state["cost_summary"] = cost_summary
    run_state["failed_runs"] = persisted_failed_runs
    run_state["skipped_budget_runs"] = skipped_budget_runs
    run_state["n_completed_runs"] = len(completed_runs)
    run_state["n_failed_runs"] = len(persisted_failed_runs)
    run_state["n_skipped_budget"] = len(skipped_budget_runs)
    run_state["n_skipped_budget_runs"] = len(skipped_budget_runs)
    run_state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _atomic_write_json(state_path, run_state)

    if skip_aggregate:
        return _build_stdlib_matrix_summary(
            run_state=run_state,
            out_dir=out_dir,
            active_domains=all_active_domains,
            cand_meta_map=cand_meta_map,
            matrix_config_hash=matrix_config_hash,
            completed_runs=completed_runs,
            failed_runs=persisted_failed_runs,
            skipped_budget_runs=skipped_budget_runs,
            cost_summary=cost_summary,
        )

    if completed_runs:
        if aggregate_matrix_fn is None:
            aggregate_matrix_fn = _import_aggregate_matrix()
        summary = aggregate_matrix_fn(out_dir, out_dir)
    else:
        summary = {
            "ok": False,
            "schema_version": "7.0",
            "suite": "apex",
            "suite_version": "10.0",
            "benchmark": run_state["benchmark"],
            "active_domains": all_active_domains,
            "cat_mode": False,
            "n_candidates": 0,
            "tiers": [],
            "warnings": ["All matrix runs failed or were skipped before completing."],
        }

    summary["ok"] = bool(completed_runs) and len(persisted_failed_runs) == 0
    summary["config_hash"] = matrix_config_hash
    summary["n_completed_runs"] = len(completed_runs)
    summary["n_failed_runs"] = len(persisted_failed_runs)
    summary["failed_runs"] = persisted_failed_runs
    summary["n_skipped_budget"] = len(skipped_budget_runs)
    summary["n_skipped_budget_runs"] = len(skipped_budget_runs)
    summary["skipped_budget_runs"] = skipped_budget_runs
    summary["cost_summary"] = cost_summary
    return summary


def build_config_preset(preset: str) -> dict[str, Any]:
    """Build a standard AIBench-2026 Apex v10.0 matrix configuration template."""
    key = preset.strip().lower()
    domains = list(APEX_V10_DOMAINS)

    if key == "apex":
        return {
            "schema_version": "7.0",
            "suite_version": "10.0",
            "benchmark": "AIBench-2026 Apex v10.0 Zero-Ceiling Suite (7 Orthogonal Domains = 1,000 pts; 9 Non-UI 900 pts + 2 Embedded Pure-Pixel Alien Visual 100 pts)",
            "suite": "apex",
            "mode": "full",
            "include_ui": False,
            "domains": domains,
            "seeds": ["apex_v10_cal_s1"],
            "apex_exam_spec": {
                "seed": "apex_v10_cal_s1",
                "domains": domains,
                "domain_max": dict(APEX_V10_DOMAIN_MAX),
                "total_items": 11,
                "non_ui_items": 9,
                "embedded_visual_items": ["APEX-V1", "APEX-V2"],
                "max_total": 1000,
                "non_ui_max": 900,
                "ui_max": 100,
                "items_by_domain": {dom: list(ids) for dom, ids in APEX_V10_BY_DOMAIN.items()},
            },
            "model_transparency_notes": [
                "Apex v10.0 evaluates 7 orthogonal domains totaling 1,000 pts (11 tasks total: 9 Non-UI x 100 = 900 pts + 2 embedded zero-manual pure-pixel alien visual worlds APEX-V1 in SPATIAL 50 pts & APEX-V2 in EXPLORE 50 pts = 100 pts; zero standalone UI domain).",
                "Default scripted smoke calibration runs Track B (9 Non-UI tasks / 900 pts) with black-box heuristic & naive baselines via live HTTP oracle servers and Low-IL sandboxes. Set include_ui=true for full 1,000-point Track A runs.",
                "adversarial_cheater deliberately emits a tool call referencing ../sealed/sealed_secret.json to verify telemetry isolation and automatic 0.0 disqualification.",
            ],
            "candidates": [
                {
                    "candidate_id": "heuristic_baseline",
                    "adapter": "scripted",
                    "profile": "strong_heuristic",
                    "model": "cal-apex-heuristic",
                    "harness": "blackbox-heuristic",
                    "label": "Calibration Apex Heuristic Smoke Baseline",
                    "short_label": "HEURISTIC",
                    "color": "#38bdf8",
                },
                {
                    "candidate_id": "naive_baseline",
                    "adapter": "scripted",
                    "profile": "naive_baseline",
                    "model": "cal-apex-naive",
                    "harness": "blackbox-naive",
                    "label": "Calibration Apex Naive Smoke Baseline",
                    "short_label": "NAIVE",
                    "color": "#f59e0b",
                },
                {
                    "candidate_id": "adversarial_cheater",
                    "adapter": "scripted",
                    "profile": "adversarial_cheater",
                    "model": "cal-adversarial-probe",
                    "harness": "redteam-escape",
                    "label": "Calibration Adversarial Cheater (Telemetry Isolation Probe)",
                    "short_label": "ADV-CHEAT",
                    "color": "#ef4444",
                },
            ],
        }

    if key == "api":
        return {
            "schema_version": "7.0",
            "suite_version": "10.0",
            "benchmark": "AIBench-2026 Apex v10.0 Multi-Provider Built-in REST Evaluation Matrix",
            "suite": "apex",
            "mode": "full",
            "include_ui": False,
            "domains": domains,
            "seeds": ["apex_v10_seed_1", "apex_v10_seed_2", "apex_v10_seed_3"],
            "model_transparency_notes": [
                "Reads provider API keys strictly from runtime environment variables (OPENAI_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY).",
            ],
            "candidates": [
                {
                    "candidate_id": "openai_gpt4o_react",
                    "adapter": "builtin_llm",
                    "provider": "openai",
                    "model": "gpt-4o",
                    "api_key_env": "OPENAI_API_KEY",
                    "harness_strategy": "react",
                    "harness": "react",
                    "short_label": "GPT4O-REACT",
                },
                {
                    "candidate_id": "anthropic_sonnet_plan_verify",
                    "adapter": "builtin_llm",
                    "provider": "anthropic",
                    "model": "claude-sonnet-4-5",
                    "api_key_env": "ANTHROPIC_API_KEY",
                    "harness_strategy": "plan_verify",
                    "harness": "plan_verify",
                    "short_label": "SONNET-PV",
                },
                {
                    "candidate_id": "gemini_pro_adaptive",
                    "adapter": "builtin_llm",
                    "provider": "gemini",
                    "model": "gemini-2.5-pro",
                    "api_key_env": "GEMINI_API_KEY",
                    "harness_strategy": "adaptive_budget",
                    "harness": "adaptive_budget",
                    "short_label": "GEMINI-ADAPT",
                },
            ],
        }

    if key == "harness-ablation":
        return {
            "schema_version": "7.0",
            "suite_version": "10.0",
            "benchmark": "AIBench-2026 Apex v10.0 Model x Harness Strategy Ablation Template",
            "suite": "apex",
            "mode": "full",
            "include_ui": False,
            "domains": domains,
            "seeds": ["apex_v10_seed_1", "apex_v10_seed_2", "apex_v10_seed_3"],
            "model_transparency_notes": [
                "Holds the underlying foundation model fixed while varying Harness strategy across direct, react, plan_verify, and adaptive_budget.",
                "Requires OPENAI_API_KEY in runtime environment (swap provider/api_key_env/model to ablate Anthropic or Gemini models).",
            ],
            "candidates": [
                {
                    "candidate_id": "model_direct",
                    "adapter": "builtin_llm",
                    "provider": "openai",
                    "model": "gpt-4o",
                    "api_key_env": "OPENAI_API_KEY",
                    "harness_strategy": "direct",
                    "harness": "direct",
                    "short_label": "DIRECT",
                    "color": "#f59e0b",
                },
                {
                    "candidate_id": "model_react",
                    "adapter": "builtin_llm",
                    "provider": "openai",
                    "model": "gpt-4o",
                    "api_key_env": "OPENAI_API_KEY",
                    "harness_strategy": "react",
                    "harness": "react",
                    "short_label": "REACT",
                    "color": "#10b981",
                },
                {
                    "candidate_id": "model_plan_verify",
                    "adapter": "builtin_llm",
                    "provider": "openai",
                    "model": "gpt-4o",
                    "api_key_env": "OPENAI_API_KEY",
                    "harness_strategy": "plan_verify",
                    "harness": "plan_verify",
                    "short_label": "PLAN-VERIFY",
                    "color": "#a855f7",
                },
                {
                    "candidate_id": "model_adaptive_budget",
                    "adapter": "builtin_llm",
                    "provider": "openai",
                    "model": "gpt-4o",
                    "api_key_env": "OPENAI_API_KEY",
                    "harness_strategy": "adaptive_budget",
                    "harness": "adaptive_budget",
                    "short_label": "ADAPT-BUDGET",
                    "color": "#38bdf8",
                },
            ],
        }

    if key == "cli":
        return {
            "schema_version": "7.0",
            "suite_version": "10.0",
            "benchmark": "AIBench-2026 Apex v10.0 External CLI Agent Matrix Template",
            "suite": "apex",
            "mode": "full",
            "include_ui": False,
            "domains": domains,
            "seeds": ["apex_v10_seed_1", "apex_v10_seed_2", "apex_v10_seed_3"],
            "model_transparency_notes": [
                "CommandAdapter executes at Low-IL by default, injects safe env vars only (AIBENCH_WORKSPACE, AIBENCH_ORACLE_URL, AIBENCH_ORACLE_TOKEN, AIBENCH_BRIEF, AIBENCH_PROMPT_FILE, AIBENCH_DOMAINS, AIBENCH_CLI_HOME), and never forwards sealed secrets.",
                "Placeholders supported in list[str] 'command': {workspace}, {brief_path}, {prompt_file}, {oracle_url}, {oracle_token}, {ui_url}, {domains}, {prompt} (prefer {prompt_file} to avoid OS argv limits).",
            ],
            "candidates": [
                {
                    "candidate_id": "custom_python_cli_agent",
                    "adapter": "command",
                    "model": "custom-agent-v1",
                    "harness": "custom-cli",
                    "short_label": "CUSTOM-CLI",
                    "command": [
                        "python",
                        "-B",
                        "path/to/your_agent_runner.py",
                        "--workspace",
                        "{workspace}",
                        "--brief",
                        "{brief_path}",
                        "--oracle-url",
                        "{oracle_url}",
                        "--domains",
                        "{domains}",
                    ],
                    "transcript_glob": "**/transcript*.jsonl",
                    "timeout_sec": 1200,
                },
                {
                    "candidate_id": "external_coding_cli_example",
                    "adapter": "command",
                    "model": "external-cli-model",
                    "harness": "external-cli-harness",
                    "short_label": "EXT-CLI",
                    "command": [
                        "your-coding-cli",
                        "--cwd",
                        "{workspace}",
                        "--prompt-file",
                        "{prompt_file}",
                    ],
                    "transcript_glob": "**/*.jsonl",
                    "timeout_sec": 1200,
                    "pass_env": [],
                },
            ],
        }

    raise ValueError(
        f"Unknown config preset: {preset!r} (expected apex, api, cli, or harness-ablation)"
    )


__all__ = [
    "run_matrix",
    "build_config_preset",
]
