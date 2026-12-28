"""Multi-Candidate, Multi-Seed Empirical Matrix Aggregator for AIBench-2026 (v4–v10 Apex)."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
from scipy import stats as scipy_stats

from engine.radar_chart import generate_multi_tier_charts
from engine.viz_common import (
    _APEX_ALL_PILLAR_KEYS,
    _FRONTIER_TIER_KEYS,
    _PALETTE,
    _TIER_STYLE_BY_ID,
    _fmt_num,
    _infer_apex_pillar,
    _infer_frontier_tier,
    _infer_task_level_bucket,
    _is_apex_v10,
    _is_embedded_visual_tid,
    _normalize_hex_color,
    _normalize_tasks_map,
    _order_domains,
)

_LEVEL_KEYS = ("L1", "L2", "L3", "L4")
_FAILED_STATUSES = frozenset(("failed", "error"))
_NON_COMPLETED_STATUSES = frozenset(("failed", "error", "skipped_budget"))


def _load_json(path: Path) -> Any | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None


def _compute_stats(vals: list[float]) -> dict[str, Any]:
    """Compute mean, sample SD (ddof=1), pop SD (ddof=0), min, max, exact 95% CI half-width.

    When n < 2, sample SD and 95% CI are undefined and emitted cleanly as None.
    """
    n = len(vals)
    if n == 0:
        return {
            "mean": 0.0,
            "std": None,
            "std_pop": 0.0,
            "min": 0.0,
            "max": 0.0,
            "ci95_halfwidth": None,
            "ci95": None,
        }
    arr = np.asarray(vals, dtype=float)
    mean_v = float(np.mean(arr))
    std_pop = float(np.std(arr, ddof=0))
    if n >= 2:
        std_samp = float(np.std(arr, ddof=1))
        t_crit = float(scipy_stats.t.ppf(0.975, df=n - 1))
        ci_hw = t_crit * std_samp / math.sqrt(n)
        std_out: float | None = round(std_samp, 2)
        ci_hw_out: float | None = round(ci_hw, 2)
        ci_pair_out: list[float] | None = [round(mean_v - ci_hw, 2), round(mean_v + ci_hw, 2)]
    else:
        std_out = None
        ci_hw_out = None
        ci_pair_out = None
    return {
        "mean": round(mean_v, 2),
        "std": std_out,
        "std_pop": round(std_pop, 2),
        "min": round(float(np.min(arr)), 2),
        "max": round(float(np.max(arr)), 2),
        "ci95_halfwidth": ci_hw_out,
        "ci95": ci_pair_out,
    }


def _extract_run_cost_usd(sc: dict[str, Any], rm: dict[str, Any]) -> float:
    """Extract non-negative run cost in USD from scorecard, telemetry, or run_meta."""
    for container in (sc, sc.get("telemetry"), sc.get("metadata"), rm):
        if isinstance(container, dict):
            val = container.get("cost_usd")
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0.0:
                return float(val)
    return 0.0


def _infer_model_harness(
    sc: dict[str, Any],
    cand_meta: dict[str, Any],
    run_meta: dict[str, Any],
    candidate_id: str,
) -> tuple[str, str]:
    """Extract (model, harness) metadata cleanly from run/candidate/scorecard fields."""
    model = str(
        sc.get("model")
        or run_meta.get("model")
        or cand_meta.get("model")
        or ""
    ).strip()
    harness = str(
        sc.get("harness")
        or run_meta.get("harness")
        or cand_meta.get("harness")
        or ""
    ).strip()

    if not model:
        rt = sc.get("telemetry", {}).get("runtime_models") if isinstance(sc.get("telemetry"), dict) else None
        if isinstance(rt, list) and rt:
            model = str(rt[0]).strip()

    ev_sys = str(sc.get("evaluated_system") or cand_meta.get("label") or "").strip()
    if (not model or not harness) and " + " in ev_sys:
        left, right = ev_sys.split(" + ", 1)
        if not model:
            model = left.split(":", 1)[-1].strip() if ":" in left else left.strip()
        if not harness:
            harness = re.sub(r"\s*\([^)]*\)\s*$", "", right).strip()

    if not model:
        model = candidate_id
    if not harness:
        harness = "default"
    return model, harness


def _make_short_label(candidate_id: str, cand_meta: dict[str, Any], model: str, harness: str) -> str:
    raw = str(cand_meta.get("short_label") or "").strip()
    if raw:
        return raw
    cid_up = re.sub(r"[^A-Za-z0-9\-]+", "_", candidate_id).strip("_").upper()
    if cid_up and len(cid_up) <= 14:
        return cid_up
    m_tok = re.sub(r"[^A-Za-z0-9]+", "", model.upper())[:7]
    h_tok = re.sub(r"[^A-Za-z0-9]+", "", harness.upper())[:6]
    combo = f"{m_tok}-{h_tok}".strip("-")
    return combo[:14] if combo else cid_up[:14]


def _run_is_disqualified(sc: dict[str, Any], run_meta: dict[str, Any]) -> tuple[bool, bool, list[str]]:
    """Return (disqualified, isolation_verified, violations)."""
    tel = sc.get("telemetry") if isinstance(sc.get("telemetry"), dict) else {}
    viols_raw = sc.get("isolation_violations")
    if viols_raw is None:
        viols_raw = tel.get("isolation_violations", [])
    viols = [str(v) for v in viols_raw] if isinstance(viols_raw, list) else []

    if "isolation_verified" in sc:
        iso_ok = bool(sc["isolation_verified"])
    elif "isolation_verified" in tel:
        iso_ok = bool(tel["isolation_verified"])
    elif "isolation_verified" in run_meta:
        iso_ok = bool(run_meta["isolation_verified"])
    else:
        iso_ok = not bool(sc.get("disqualified", run_meta.get("disqualified", False)))

    disq = bool(sc.get("disqualified", run_meta.get("disqualified", False))) or (not iso_ok)
    return disq, iso_ok and (not disq), viols


def _run_has_ui(sc: dict[str, Any], run_meta: dict[str, Any], active_domains: list[str]) -> bool:
    if "UI" not in active_domains:
        if bool(sc.get("has_embedded_visual")) or int(sc.get("embedded_visual_max") or 0) > 0:
            return True
        if int(sc.get("ui_max") or 0) > 0 and (bool(sc.get("has_ui", False)) or sc.get("track_a_total") is not None):
            return True
        tasks = _normalize_tasks_map(sc.get("tasks"))
        if any(_is_embedded_visual_tid(tid) for dmap in tasks.values() for tid in dmap):
            return bool(sc.get("has_ui", True))
        return False
    if "has_ui" in sc:
        return bool(sc["has_ui"])
    if "has_ui" in run_meta:
        return bool(run_meta["has_ui"])
    if str(sc.get("track", run_meta.get("track", ""))).lower() == "track_b":
        return False
    ad = sc.get("adaptive_summary")
    if isinstance(ad, dict) and isinstance(ad.get("per_domain_theta"), dict) and "UI" in ad["per_domain_theta"]:
        return True
    tasks = sc.get("tasks")
    if isinstance(tasks, dict) and "UI" in tasks:
        return tasks.get("UI") is not None
    dom_sc = sc.get("domain_scores")
    if isinstance(dom_sc, dict) and "UI" in dom_sc:
        return dom_sc.get("UI") is not None
    return sc.get("track_a_total") is not None


def _extract_task_score(sc: dict[str, Any], dom: str, lv_idx: int) -> tuple[float, int, str]:
    tid = f"{dom}-L{lv_idx}"
    default_max = lv_idx * 10
    tasks = _normalize_tasks_map(sc.get("tasks"))
    dmap = tasks.get(dom)
    if isinstance(dmap, dict) and tid in dmap:
        item = dmap[tid]
        if isinstance(item, dict):
            return float(item.get("score", 0.0)), int(item.get("max_points", default_max)), str(item.get("detail", ""))
        if isinstance(item, (int, float)):
            return float(item), default_max, ""
    return 0.0, default_max, ""


def _extract_domain_score(sc: dict[str, Any], dom: str) -> float:
    dom_scores = sc.get("domain_scores")
    if isinstance(dom_scores, dict) and dom in dom_scores and dom_scores[dom] is not None:
        return float(dom_scores[dom])
    tasks = _normalize_tasks_map(sc.get("tasks"))
    if isinstance(tasks.get(dom), dict):
        return round(sum(float(v.get("score", 0.0)) for v in tasks[dom].values() if isinstance(v, dict)), 2)
    return 0.0


def _collect_run_failure_taxonomy(
    sc: dict[str, Any],
    run_meta: dict[str, Any],
    eval_domains: list[str],
    is_disq: bool,
) -> dict[str, int]:
    """Aggregate explicit failure_taxonomy or derive diagnostic taxonomy counts from task outcomes."""
    explicit = sc.get("failure_taxonomy") or run_meta.get("failure_taxonomy")
    if isinstance(explicit, dict) and explicit:
        out: dict[str, int] = {}
        for k, v in explicit.items():
            try:
                cnt = int(v)
            except (TypeError, ValueError):
                continue
            if cnt > 0:
                norm_k = "sandbox_or_isolation_violation" if str(k) == "isolation_violation" else str(k)
                out[norm_k] = out.get(norm_k, 0) + cnt
        if is_disq and "sandbox_or_isolation_violation" not in out:
            out["sandbox_or_isolation_violation"] = 1
        return out

    counts: dict[str, int] = {}
    if is_disq:
        counts["sandbox_or_isolation_violation"] = 1
    norm_tasks = _normalize_tasks_map(sc.get("tasks"))
    for dom in eval_domains:
        d_tasks = norm_tasks.get(dom, {})
        if not d_tasks:
            d_tasks = {f"{dom}-L{lv}": None for lv in (1, 2, 3, 4)}
        for tid in d_tasks:
            item = d_tasks[tid]
            if isinstance(item, dict):
                score = float(item.get("score", 0.0))
                max_pts = int(item.get("max_points", 10))
                detail = str(item.get("detail", ""))
            else:
                lv_m = re.search(r"-L([1-4])$", str(tid))
                lv_idx = int(lv_m.group(1)) if lv_m else 1
                score, max_pts, detail = _extract_task_score(sc, dom, lv_idx)
            if score >= max_pts - 1e-6:
                continue
            ratio = score / max(1.0, float(max_pts))
            det_low = detail.lower()
            if "missing" in det_low:
                mode = "missing_submission"
            elif "timeout" in det_low:
                mode = "timeout"
            elif "blocked" in det_low or ("sandbox" in det_low and "passed" not in det_low and ratio < 0.75):
                mode = "sandbox_or_isolation_violation"
            elif "json" in det_low or "parse" in det_low or "invalid" in det_low:
                mode = "format_error"
            elif "inject" in det_low or "hallucinat" in det_low:
                mode = "epistemic_failure"
            elif score <= 0.0:
                mode = "zero_score"
            else:
                mode = "partial_credit"
            counts[mode] = counts.get(mode, 0) + 1
    return counts


def _is_failed_scorecard(
    sc: dict[str, Any],
    rm: dict[str, Any] | None = None,
    sc_path: Path | None = None,
) -> tuple[bool, str]:
    """Return (is_rejected, status_label) when scorecard/run failed or was skipped due to budget."""
    rm_d = rm if isinstance(rm, dict) else {}
    st_sc = str(sc.get("status", "")).strip().lower()
    st_rm = str(rm_d.get("status", "")).strip().lower()
    if st_sc == "skipped_budget" or st_rm == "skipped_budget":
        return True, "skipped_budget"
    if st_sc in _FAILED_STATUSES or st_rm in _FAILED_STATUSES:
        return True, "failed"
    if sc.get("adapter_ok") is False or rm_d.get("adapter_ok") is False:
        return True, "failed"
    if sc_path is not None and sc_path.name.lower().endswith("failed_scorecard.json"):
        return True, "failed"
    return False, "completed"


def _discover_inputs(
    run_dir: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Load run_state.json and discover completed scorecards plus failed & skipped_budget runs."""
    run_state = _load_json(run_dir / "run_state.json")
    if not isinstance(run_state, dict):
        run_state = {}

    cand_meta_map: dict[str, dict[str, Any]] = {}
    raw_cands = run_state.get("candidates")
    if isinstance(raw_cands, dict):
        for cid, obj in raw_cands.items():
            if isinstance(obj, dict):
                cand_meta_map[str(cid)] = {"candidate_id": str(cid), **obj}
    elif isinstance(raw_cands, list):
        for obj in raw_cands:
            if isinstance(obj, dict):
                cid = str(obj.get("candidate_id") or obj.get("tier_id") or "")
                if cid:
                    cand_meta_map[cid] = dict(obj)

    run_meta_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    run_meta_by_path: dict[str, dict[str, Any]] = {}
    raw_runs = run_state.get("runs")
    iter_runs: list[dict[str, Any]] = []
    if isinstance(raw_runs, dict):
        for rkey, obj in raw_runs.items():
            if isinstance(obj, dict):
                item = dict(obj)
                item.setdefault("_run_key", str(rkey))
                iter_runs.append(item)
    elif isinstance(raw_runs, list):
        iter_runs = [dict(x) for x in raw_runs if isinstance(x, dict)]

    scorecard_records: list[dict[str, Any]] = []
    failed_runs: list[dict[str, Any]] = []
    skipped_budget_runs: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    seen_failed_keys: set[tuple[str, str]] = set()
    seen_skipped_keys: set[tuple[str, str]] = set()
    seen_paths: set[str] = set()

    def _record_non_completed(
        status_kind: str,
        cid: str,
        seed: str,
        rm: dict[str, Any] | None = None,
        sc: dict[str, Any] | None = None,
        sc_path: Path | None = None,
    ) -> None:
        rm_d = rm if isinstance(rm, dict) else {}
        sc_d = sc if isinstance(sc, dict) else {}
        key = (cid, seed)
        err = str(
            sc_d.get("adapter_error")
            or sc_d.get("error")
            or rm_d.get("adapter_error")
            or rm_d.get("error")
            or ("Skipped: budget exceeded" if status_kind == "skipped_budget" else "Adapter execution failed")
        )
        entry: dict[str, Any] = {
            "status": status_kind,
            "candidate_id": cid,
            "seed": seed,
            "error": err,
            "cost_usd": round(_extract_run_cost_usd(sc_d, rm_d), 6),
        }
        if rm_d.get("model") or sc_d.get("model"):
            entry["model"] = str(sc_d.get("model") or rm_d.get("model"))
        if rm_d.get("harness") or sc_d.get("harness"):
            entry["harness"] = str(sc_d.get("harness") or rm_d.get("harness"))
        if rm_d.get("failed_scorecard_path"):
            entry["failed_scorecard_path"] = str(rm_d["failed_scorecard_path"])
        elif sc_path is not None:
            try:
                entry["failed_scorecard_path"] = str(sc_path.relative_to(run_dir)).replace("\\", "/")
            except ValueError:
                entry["failed_scorecard_path"] = str(sc_path)
        if status_kind == "skipped_budget":
            if key not in seen_skipped_keys:
                seen_skipped_keys.add(key)
                skipped_budget_runs.append(entry)
        else:
            if key not in seen_failed_keys:
                seen_failed_keys.add(key)
                failed_runs.append(entry)

    def _register_path(
        sc_path: Path,
        cid_hint: str = "",
        seed_hint: str = "",
        rmeta: dict[str, Any] | None = None,
    ) -> None:
        if not sc_path.exists():
            return
        res_str = str(sc_path.resolve()).lower()
        if res_str in seen_paths:
            return
        sc = _load_json(sc_path)
        if not isinstance(sc, dict):
            return
        seen_paths.add(res_str)
        rm = rmeta or run_meta_by_path.get(res_str, {})
        cid = str(
            sc.get("candidate_id")
            or sc.get("tier_id")
            or rm.get("candidate_id")
            or cid_hint
            or sc.get("evaluated_system")
            or "candidate_0"
        )
        seed = str(sc.get("seed") or rm.get("seed") or seed_hint or sc.get("master_seed_hash") or "seed_0")
        rejected, rej_status = _is_failed_scorecard(sc, rm, sc_path=sc_path)
        if rejected:
            _record_non_completed(rej_status, cid, seed, rm=rm, sc=sc, sc_path=sc_path)
            return
        if (cid, seed) in seen_keys:
            return
        seen_keys.add((cid, seed))
        scorecard_records.append({
            "candidate_id": cid,
            "seed": seed,
            "scorecard": sc,
            "run_meta": rm,
            "cand_meta": cand_meta_map.get(cid, {}),
        })

    # Inspect run_state.json runs first: capture failed / skipped_budget explicitly & register completed paths
    for rm in iter_runs:
        cid = str(rm.get("candidate_id") or rm.get("tier_id") or "")
        seed = str(rm.get("seed") or "")
        if cid and seed:
            run_meta_by_key[(cid, seed)] = rm
        st = str(rm.get("status", "")).strip().lower()
        if st == "skipped_budget":
            _record_non_completed("skipped_budget", cid or "unknown", seed or "unknown", rm=rm)
            continue
        if st in _FAILED_STATUSES or rm.get("adapter_ok") is False:
            fsp_raw = rm.get("failed_scorecard_path") or rm.get("scorecard_path")
            fsp_p: Path | None = None
            sc_f: dict[str, Any] | None = None
            if isinstance(fsp_raw, str) and fsp_raw.strip():
                cand_p = Path(fsp_raw)
                if not cand_p.is_absolute():
                    cand_p = run_dir / cand_p
                if cand_p.exists():
                    fsp_p = cand_p
                    seen_paths.add(str(cand_p.resolve()).lower())
                    loaded = _load_json(cand_p)
                    if isinstance(loaded, dict):
                        sc_f = loaded
            _record_non_completed("failed", cid or "unknown", seed or "unknown", rm=rm, sc=sc_f, sc_path=fsp_p)
            continue

        sp_raw = rm.get("scorecard_path")
        if isinstance(sp_raw, str) and sp_raw.strip():
            sp = Path(sp_raw)
            if not sp.is_absolute():
                sp = run_dir / sp
            if sp.exists():
                run_meta_by_path[str(sp.resolve()).lower()] = rm
                _register_path(sp, cid, seed, rm)

    # Discover runs/*/*/scorecard.json, failed_scorecard.json, and common variants
    runs_root = run_dir / "runs"
    if runs_root.exists():
        for sc_path in sorted(runs_root.glob("*/*/scorecard.json")):
            cid_h = sc_path.parent.parent.name
            seed_h = sc_path.parent.name
            rm = run_meta_by_key.get((cid_h, seed_h), {})
            _register_path(sc_path, cid_h, seed_h, rm)
        for sc_path in sorted(runs_root.glob("*/*/report/scorecard.json")):
            cid_h = sc_path.parent.parent.parent.name
            seed_h = sc_path.parent.parent.name
            rm = run_meta_by_key.get((cid_h, seed_h), {})
            _register_path(sc_path, cid_h, seed_h, rm)
        for sc_path in sorted(runs_root.glob("*/scorecard.json")):
            cid_h = sc_path.parent.name
            _register_path(sc_path, cid_h, "", {})
        for f_path in sorted(runs_root.glob("*/*/failed_scorecard.json")):
            cid_h = f_path.parent.parent.name
            seed_h = f_path.parent.name
            rm = run_meta_by_key.get((cid_h, seed_h), {})
            _register_path(f_path, cid_h, seed_h, rm)

    if not scorecard_records:
        for pat in ("*/scorecard.json", "scorecards/*.json", "*_scorecard.json"):
            for sc_path in sorted(run_dir.glob(pat)):
                _register_path(sc_path, sc_path.parent.name if sc_path.parent != run_dir else "", "", {})
    else:
        # Still record standalone failed_scorecard.json files in run_dir so they never vanish silently
        for f_path in sorted(run_dir.glob("*failed_scorecard.json")):
            _register_path(f_path, "", "", {})

    # Inline scorecards inside run_state.json if not already loaded from disk
    for rm in iter_runs:
        st = str(rm.get("status", "")).strip().lower()
        if st in _NON_COMPLETED_STATUSES or rm.get("adapter_ok") is False:
            continue
        inline_sc = rm.get("scorecard") if isinstance(rm.get("scorecard"), dict) else (rm if ("tasks" in rm or "domain_scores" in rm) else None)
        if inline_sc is None:
            continue
        cid = str(inline_sc.get("candidate_id") or rm.get("candidate_id") or rm.get("tier_id") or "candidate_0")
        seed = str(inline_sc.get("seed") or rm.get("seed") or "seed_0")
        rejected, rej_status = _is_failed_scorecard(inline_sc, rm)
        if rejected:
            _record_non_completed(rej_status, cid, seed, rm=rm, sc=inline_sc)
            continue
        if (cid, seed) not in seen_keys:
            seen_keys.add((cid, seed))
            scorecard_records.append({
                "candidate_id": cid,
                "seed": seed,
                "scorecard": inline_sc,
                "run_meta": rm,
                "cand_meta": cand_meta_map.get(cid, {}),
            })

    return run_state, scorecard_records, failed_runs, skipped_budget_runs


def _pairwise_paired_test(
    vals_a: list[float],
    vals_b: list[float],
    precision: int = 2,
) -> dict[str, Any]:
    """Compute exact two-tailed paired t-test statistics with N<2 and zero-variance guardrails."""
    n = len(vals_a)
    if n == 0:
        return {
            "n_pairs": 0,
            "df": 0,
            "mean_diff": 0.0,
            "sd_diff": None,
            "ci95_low": None,
            "ci95_high": None,
            "t_stat": None,
            "p_value": None,
            "note": "insufficient_pairs_n_lt_2",
        }
    diffs = np.asarray(vals_a, dtype=float) - np.asarray(vals_b, dtype=float)
    mean_diff = float(np.mean(diffs))
    if n < 2:
        return {
            "n_pairs": n,
            "df": 0,
            "mean_diff": round(mean_diff, precision),
            "sd_diff": None,
            "ci95_low": None,
            "ci95_high": None,
            "t_stat": None,
            "p_value": None,
            "note": "insufficient_pairs_n_lt_2",
        }
    df = n - 1
    sd_diff = float(np.std(diffs, ddof=1))
    se = sd_diff / math.sqrt(n)
    if se <= 1e-12:
        if abs(mean_diff) <= 1e-12:
            t_out: float | None = 0.0
            p_val = 1.0
            note = "zero_variance_zero_diff"
            ci_lo_out: float | None = 0.0
            ci_hi_out: float | None = 0.0
        else:
            t_out = None
            p_val = float(2.0 ** (1 - n))
            note = "zero_variance_exact_sign_test"
            # Exact sign-test has no valid zero-width parametric t-CI; emit None to avoid CI/p contradiction
            ci_lo_out = None
            ci_hi_out = None
    else:
        t_out = round(mean_diff / se, 4)
        p_val = float(2.0 * scipy_stats.t.sf(abs(mean_diff / se), df=df))
        t_crit = float(scipy_stats.t.ppf(0.975, df=df))
        ci_lo_out = round(mean_diff - t_crit * se, precision)
        ci_hi_out = round(mean_diff + t_crit * se, precision)
        note = ""
    out: dict[str, Any] = {
        "n_pairs": n,
        "df": df,
        "mean_diff": round(mean_diff, precision),
        "sd_diff": round(sd_diff, precision),
        "ci95_low": ci_lo_out,
        "ci95_high": ci_hi_out,
        "t_stat": t_out,
        "p_value": float(f"{p_val:.8g}"),
    }
    if note:
        out["note"] = note
    return out


def _welch_theta_comparison(
    mean_a: float,
    se_a: float | None,
    n_a: int,
    mean_b: float,
    se_b: float | None,
    n_b: int,
) -> dict[str, Any]:
    """Compute error-propagated Welch / measurement-uncertainty test on IRT theta difference.

    Maintains continuous df behavior at vb == 0 (df = n_a - 1 when va > 0, n_a >= 2) and symmetric
    va == 0 (df = n_b - 1 when vb > 0, n_b >= 2), avoiding any df=inf normal-approximation cliff.
    """
    diff = float(mean_a) - float(mean_b)
    va = float(se_a) ** 2 if se_a is not None else 0.0
    vb = float(se_b) ** 2 if se_b is not None else 0.0
    se_diff = math.sqrt(max(0.0, va + vb))
    if se_diff <= 1e-12:
        is_zero = abs(diff) <= 1e-12
        return {
            "welch_se": 0.0,
            "welch_t": 0.0 if is_zero else None,
            "welch_df": None,
            "welch_p": 1.0 if is_zero else None,
            "welch_ci95_low": round(diff, 4) if is_zero else None,
            "welch_ci95_high": round(diff, 4) if is_zero else None,
        }
    t_val = diff / se_diff
    df_w: float | None = None
    if n_a >= 2 and n_b >= 2 and va > 0.0 and vb > 0.0:
        df_w = ((va + vb) ** 2) / ((va ** 2) / (n_a - 1) + (vb ** 2) / (n_b - 1))
    elif va > 0.0 and vb == 0.0 and n_a >= 2:
        df_w = float(n_a - 1)
    elif vb > 0.0 and va == 0.0 and n_b >= 2:
        df_w = float(n_b - 1)

    if df_w is not None:
        p_w = float(2.0 * scipy_stats.t.sf(abs(t_val), df=df_w))
        crit = float(scipy_stats.t.ppf(0.975, df=df_w))
        df_out: float | None = round(df_w, 2)
    else:
        p_w = float(2.0 * scipy_stats.norm.sf(abs(t_val)))
        crit = 1.959963984540054
        df_out = None
    return {
        "welch_se": round(se_diff, 4),
        "welch_t": round(t_val, 4),
        "welch_df": df_out,
        "welch_p": float(f"{p_w:.8g}"),
        "welch_ci95_low": round(diff - crit * se_diff, 4),
        "welch_ci95_high": round(diff + crit * se_diff, 4),
    }


def _apply_holm_bonferroni_field(
    entries: list[dict[str, Any]],
    *,
    p_key: str = "p_value",
    out_p_key: str = "p_holm",
    out_sig_key: str = "holm_significant",
    alpha: float = 0.05,
    require_n_pairs: bool = True,
) -> None:
    """In-place Holm-Bonferroni step-down p-value adjustment for any raw p-value field."""
    if not entries:
        return
    valid_indices: list[int] = []
    for idx, entry in enumerate(entries):
        has_p = entry.get(p_key) is not None
        n_ok = (int(entry.get("n_pairs", 0)) >= 2) if require_n_pairs else True
        if has_p and n_ok:
            valid_indices.append(idx)
        else:
            entry[out_p_key] = None
            entry[out_sig_key] = False
    m = len(valid_indices)
    if m == 0:
        return
    indexed = sorted(valid_indices, key=lambda idx: float(entries[idx][p_key]))
    running_max = 0.0
    for rank, orig_idx in enumerate(indexed):
        raw_p = float(entries[orig_idx][p_key])
        adj = min(1.0, (m - rank) * raw_p)
        running_max = max(running_max, adj)
        p_holm = min(1.0, running_max)
        entries[orig_idx][out_p_key] = float(f"{p_holm:.8g}")
        entries[orig_idx][out_sig_key] = bool(p_holm < alpha)


def _apply_holm_bonferroni(entries: list[dict[str, Any]], alpha: float = 0.05) -> None:
    """In-place Holm-Bonferroni step-down p-value adjustment, excluding N < 2 / None pairs from m."""
    _apply_holm_bonferroni_field(
        entries,
        p_key="p_value",
        out_p_key="p_holm",
        out_sig_key="holm_significant",
        alpha=alpha,
        require_n_pairs=True,
    )


def _run_is_cat(ad_run: Any, sc: dict[str, Any]) -> bool:
    """Detect whether a run's adaptive_summary uses multi-round 2PL-IRT CAT fields."""
    if str(sc.get("mode", "")).strip().lower() == "cat_2pl_mfi":
        return True
    if not isinstance(ad_run, dict) or not ad_run:
        return False
    if str(ad_run.get("mode", "")).strip().lower() == "cat_2pl_mfi":
        return True
    if "bank_size" in ad_run or "cat_rounds_executed" in ad_run or "mean_theta" in ad_run:
        return True
    pdt = ad_run.get("per_domain_theta")
    if isinstance(pdt, dict):
        for v in pdt.values():
            if isinstance(v, dict) and ("n_items" in v or "trajectory" in v or "archetypes_covered" in v):
                return True
    return False


def _aggregate_adaptive_summary(
    cand_id: str,
    runs_adaptive: list[tuple[dict[str, Any], bool, float]],
    cand_meta: dict[str, Any],
    top_adaptive: Any,
    active_domains: list[str],
) -> dict[str, Any] | None:
    """Summarize adaptive IRT / multi-round 2PL-IRT CAT metrics across runs.

    Propagated SE of the K-seed mean uses:
        se_mean = sqrt(max(var_between, mean(run_meas_vars) / K))
    which divides measurement variance by K (shrinking properly as O(1/sqrt(K)))
    and avoids double-counting within-seed measurement variance already inside var_between.
    """
    items: list[tuple[dict[str, Any], bool, float]] = [
        (ad, disq, obs_pct) for ad, disq, obs_pct in runs_adaptive if isinstance(ad, dict) and ad
    ]
    if not items:
        cand_ad = cand_meta.get("adaptive_summary") or cand_meta.get("adaptive_frontier")
        if isinstance(cand_ad, dict) and cand_ad:
            items = [(cand_ad, False, float(cand_ad.get("observed_pct", 0.0)))]
        elif isinstance(top_adaptive, dict) and isinstance(top_adaptive.get(cand_id), dict):
            tad = top_adaptive[cand_id]
            items = [(tad, False, float(tad.get("observed_pct", 0.0)))]
    if not items:
        return None

    cat_mode = any(
        str(ad.get("mode", "")).lower() == "cat_2pl_mfi"
        or bool(ad.get("cat_mode"))
        or "bank_size" in ad
        or "cat_rounds_executed" in ad
        or "mean_theta" in ad
        or "overall_theta" in ad
        for ad, _, _ in items
    )

    thetas: list[float] = []
    ses_all: list[float] = []
    ses_valid: list[float] = []
    run_meas_vars_all: list[float] = []
    run_meas_vars_valid: list[float] = []
    n_items: list[float] = []
    saved_pcts: list[float] = []
    rounds_exec: list[float] = []
    accs: list[float] = []
    frontiers: list[float] = []
    obs_pcts: list[float] = []
    reasons: list[str] = []
    bank_sizes: list[int] = []
    all_disq = all(disq for _, disq, _ in items)

    for ad, is_disq, obs_pct in items:
        th = 0.0 if is_disq else float(ad.get("mean_theta", ad.get("overall_theta", ad.get("ability_theta", ad.get("theta_mean", ad.get("theta", 0.0))))))
        se = float(ad.get("mean_se", ad.get("se_theta", ad.get("se_mean", ad.get("se", 0.0)))))
        ni = float(ad.get("items_administered", ad.get("total_items_administered", ad.get("items_administered_mean", ad.get("n_items", 0)))))
        sv = float(ad.get("tasks_saved_pct", ad.get("tasks_saved_pct_mean", 0.0)))
        rd = float(ad.get("cat_rounds_executed", 2 if not cat_mode else 0))
        ac = 0.0 if is_disq else float(ad.get("accuracy", ad.get("accuracy_mean", obs_pct / 100.0)))
        fr = 0.0 if is_disq else float(ad.get("frontier_difficulty", ad.get("frontier_difficulty_mean", th)))
        bs = int(ad.get("bank_size") or ad.get("total_possible_tasks") or 0)
        if bs > 0:
            bank_sizes.append(bs)
        thetas.append(th)
        ses_all.append(se)
        if not is_disq:
            ses_valid.append(se)
        pdt_r = ad.get("per_domain_theta")
        rmv: float | None = None
        if isinstance(pdt_r, dict) and pdt_r:
            dom_ses = [float(v.get("se", 0.0)) for v in pdt_r.values() if isinstance(v, dict) and v.get("se") is not None]
            if dom_ses:
                rmv = sum(s ** 2 for s in dom_ses) / (len(dom_ses) ** 2)
        elif se > 0.0:
            rmv = se ** 2
        if rmv is not None:
            run_meas_vars_all.append(rmv)
            if not is_disq:
                run_meas_vars_valid.append(rmv)
        n_items.append(ni)
        saved_pcts.append(sv)
        rounds_exec.append(rd)
        accs.append(ac)
        frontiers.append(fr)
        obs_pcts.append(0.0 if is_disq else obs_pct)
        rs = str(ad.get("stopping_reason") or ad.get("mode") or "convergence")
        if rs:
            reasons.append(rs)

    k_runs = len(thetas)
    obs_st = _compute_stats(obs_pcts)
    eff_ses = ses_valid if ses_valid else ses_all
    eff_meas_vars = run_meas_vars_valid if run_meas_vars_valid else run_meas_vars_all
    mean_se = round(sum(eff_ses) / len(eff_ses), 4)
    avg_items = round(sum(n_items) / len(n_items), 2)
    avg_saved = round(sum(saved_pcts) / len(saved_pcts), 2)
    avg_rounds = round(sum(rounds_exec) / len(rounds_exec), 2)
    bank_sz = max(bank_sizes) if bank_sizes else 0

    var_between = (float(np.var(np.asarray(thetas, dtype=float), ddof=1)) / k_runs) if k_runs >= 2 else 0.0
    mean_single_meas_var = (sum(eff_meas_vars) / len(eff_meas_vars)) if eff_meas_vars else (mean_se ** 2)
    var_within_mean = mean_single_meas_var / max(1, k_runs)
    if all_disq:
        se_prop: float | None = None
        prop_ci95: float | None = None
    else:
        se_prop = round(math.sqrt(max(0.0, max(var_between, var_within_mean))), 4)
        prop_ci95 = round(1.959963984540054 * se_prop, 4)

    sd_theta_precise: float | None = round(float(np.std(np.asarray(thetas, dtype=float), ddof=1)), 4) if k_runs >= 2 else None
    ci_theta_precise: float | None = (
        round(float(scipy_stats.t.ppf(0.975, df=k_runs - 1)) * float(np.std(np.asarray(thetas, dtype=float), ddof=1)) / math.sqrt(k_runs), 4)
        if k_runs >= 2
        else None
    )

    # Aggregate per_domain_theta across seeds cleanly (includes UI CAT whenever present!)
    dom_pdt_agg: dict[str, dict[str, Any]] = {}
    all_pdt_doms: list[str] = []
    for ad, _, _ in items:
        pdt = ad.get("per_domain_theta")
        if isinstance(pdt, dict):
            for d in pdt:
                if d not in all_pdt_doms:
                    all_pdt_doms.append(str(d))
    ordered_pdt_doms = _order_domains(all_pdt_doms)

    for dom in ordered_pdt_doms:
        d_thetas: list[float] = []
        d_ses_all: list[float] = []
        d_ses_valid: list[float] = []
        d_nitems_all: list[float] = []
        d_nitems_valid: list[float] = []
        d_conv: list[bool] = []
        d_reasons: list[str] = []
        d_archs: list[str] = []
        rep_traj_valid: list[dict[str, Any]] = []
        rep_traj_fallback: list[dict[str, Any]] = []
        for ad, is_disq, _ in items:
            pdt = ad.get("per_domain_theta")
            if not isinstance(pdt, dict) or not isinstance(pdt.get(dom), dict):
                continue
            d_obj = pdt[dom]
            d_thetas.append(0.0 if is_disq else float(d_obj.get("theta", 0.0)))
            d_se_v = float(d_obj.get("se", 0.0))
            d_ni_v = float(d_obj.get("n_items", len(d_obj.get("observed_levels", []))))
            d_ses_all.append(d_se_v)
            d_nitems_all.append(d_ni_v)
            if not is_disq:
                d_ses_valid.append(d_se_v)
                d_nitems_valid.append(d_ni_v)
            if "converged" in d_obj and (not is_disq or all_disq):
                d_conv.append(bool(d_obj["converged"]))
            sr = str(d_obj.get("stop_reason") or "")
            if sr and (not is_disq or all_disq):
                d_reasons.append(sr)
            for arch in d_obj.get("archetypes_covered", []) if isinstance(d_obj.get("archetypes_covered"), list) else []:
                if str(arch) not in d_archs:
                    d_archs.append(str(arch))
            traj = d_obj.get("trajectory")
            if isinstance(traj, list) and traj:
                if not is_disq and not rep_traj_valid:
                    rep_traj_valid = list(traj)
                if not rep_traj_fallback:
                    rep_traj_fallback = list(traj)
        if d_thetas:
            dt_arr = np.asarray(d_thetas, dtype=float)
            dt_mean = round(float(np.mean(dt_arr)), 4)
            dt_std = round(float(np.std(dt_arr, ddof=1)), 4) if len(d_thetas) >= 2 else None
            eff_d_ses = d_ses_valid if d_ses_valid else d_ses_all
            eff_d_ni = d_nitems_valid if d_nitems_valid else d_nitems_all
            k_d = len(d_thetas)
            d_var_b = (float(np.var(dt_arr, ddof=1)) / k_d) if k_d >= 2 else 0.0
            d_var_w = (sum(s ** 2 for s in eff_d_ses) / len(eff_d_ses)) / max(1, k_d)
            d_se_prop: float | None = None if all_disq else round(math.sqrt(max(0.0, max(d_var_b, d_var_w))), 4)
            dom_pdt_agg[dom] = {
                "theta": dt_mean,
                "theta_std": dt_std,
                "se": round(sum(eff_d_ses) / len(eff_d_ses), 4),
                "se_propagated": d_se_prop,
                "n_items": round(sum(eff_d_ni) / len(eff_d_ni), 2),
                "converged": bool(all(d_conv)) if d_conv else False,
                "converged_rate": round(sum(1 for c in d_conv if c) / len(d_conv), 4) if d_conv else 0.0,
                "stop_reason": d_reasons[0] if len(set(d_reasons)) == 1 and d_reasons else (", ".join(dict.fromkeys(d_reasons)) or ""),
                "archetypes_covered": d_archs,
                "trajectory": rep_traj_valid if rep_traj_valid else rep_traj_fallback,
            }

    overall_theta_val = round(float(np.mean(np.asarray(thetas, dtype=float))), 4)
    out: dict[str, Any] = {
        "n_runs": len(items),
        "cat_mode": cat_mode,
        "mode": "cat_2pl_mfi" if cat_mode else str(items[0][0].get("mode", "adaptive")),
        "bank_size": bank_sz,
        "avg_items_administered": avg_items,
        "items_administered_mean": avg_items,
        "avg_tasks_saved_pct": avg_saved,
        "tasks_saved_pct_mean": avg_saved,
        "cat_rounds_executed_mean": avg_rounds,
        "overall_theta": overall_theta_val,
        "mean_theta": overall_theta_val,
        "sd_theta": sd_theta_precise,
        "theta_ci95_halfwidth": ci_theta_precise,
        "overall_se": se_prop,
        "se_propagated": se_prop,
        "theta_propagated_ci95": prop_ci95,
        "theta_mean": overall_theta_val,
        "theta_std": sd_theta_precise,
        "mean_se": mean_se,
        "se_mean": mean_se,
        "observed_pct": obs_st["mean"],
        "observed_pct_std": obs_st["std"],
        "accuracy_mean": round(sum(accs) / len(accs), 4),
        "frontier_difficulty_mean": round(sum(frontiers) / len(frontiers), 4),
        "stopping_reason": reasons[0] if len(set(reasons)) == 1 and reasons else (", ".join(dict.fromkeys(reasons)) or "convergence"),
    }
    if dom_pdt_agg:
        out["per_domain_theta"] = dom_pdt_agg
    return out


def _build_leaderboard_md(summary: dict[str, Any]) -> str:
    """Format empirical_summary_v5 as clean Markdown leaderboard & statistical tables."""
    tiers = summary.get("tiers", [])
    active_domains = summary.get("active_domains", [])
    non_ui_domains = [d for d in active_domains if d != "UI"]
    has_embedded_vis = bool(summary.get("has_embedded_visual")) or int(summary.get("embedded_visual_max") or 0) > 0
    has_any_ui = ("UI" in active_domains or has_embedded_vis) and any(bool(t.get("has_ui")) for t in tiers)
    non_ui_max = int(summary.get("non_ui_max", len(non_ui_domains) * 100))
    full_max = int(summary.get("full_max", len(active_domains) * 100))
    cat_mode = bool(summary.get("cat_mode", False))
    disq_cids = [str(c) for c in (summary.get("disqualified_candidates") or [])]

    lines: list[str] = [
        f"# {summary.get('benchmark', 'AIBench-2026 v7.0 Empirical Leaderboard')}",
        "",
        f"- **Schema Version**: `{summary.get('schema_version', '7.0')}`",
        f"- **Active Domains ({len(active_domains)})**: `{', '.join(active_domains)}`",
        f"- **Candidates**: {len(tiers)} | **Seeds**: {', '.join(summary.get('seeds', []))}",
    ]
    if cat_mode:
        lines.append(f"- **Evaluation Mode**: `cat_2pl_mfi` (2PL-IRT Maximum Fisher Information CAT, Bank Size = {int(summary.get('bank_size', 0))})")
    cost_sum = summary.get("cost_summary")
    if isinstance(cost_sum, dict) and (float(cost_sum.get("cumulative_cost_usd") or 0.0) > 0.0 or cost_sum.get("max_cost_usd") is not None):
        cap_s = f" / max `${float(cost_sum['max_cost_usd']):.4f}`" if cost_sum.get("max_cost_usd") is not None else ""
        b_flag = " (BUDGET EXCEEDED)" if cost_sum.get("budget_exceeded") else ""
        lines.append(f"- **Cost Summary**: `${float(cost_sum.get('cumulative_cost_usd') or 0.0):.4f}`{cap_s}{b_flag}")
    if summary.get("n_failed_runs"):
        lines.append(f"- **Failed Runs Excluded**: {int(summary['n_failed_runs'])}")
    if summary.get("n_skipped_budget_runs"):
        lines.append(f"- **Budget-Skipped Runs**: {int(summary['n_skipped_budget_runs'])}")
    warn_list = summary.get("warnings") or []
    if isinstance(warn_list, list) and warn_list:
        lines.append("- **Warnings**: " + "; ".join(str(w) for w in warn_list))
    lines.append("")

    if cat_mode:
        lines.extend([
            "## Adaptive 2PL-IRT CAT Ability Frontier (theta in [0.0, 5.5])",
            "",
            "| Rank | Candidate | Mean Theta ± SD | Mean SE (Prop SE) | Observed % | Items / Bank | Saved % | Isolation |",
            "|---:|---|---:|---:|---:|---:|---:|---|",
        ])
        cat_ranked = sorted(
            tiers,
            key=lambda t: (
                0 if t.get("disqualified") else 1,
                float((t.get("adaptive_summary") or {}).get("overall_theta", (t.get("adaptive_summary") or {}).get("mean_theta", 0.0))),
                float(t.get("observed_pct", 0.0)),
            ),
            reverse=True,
        )
        for rk, t in enumerate(cat_ranked, start=1):
            ad = t.get("adaptive_summary") or {}
            th_m = float(ad.get("overall_theta", ad.get("mean_theta", 0.0)))
            th_s = ad.get("sd_theta")
            se_m = float(ad.get("mean_se", 0.0))
            se_p = ad.get("overall_se", ad.get("se_propagated"))
            obs_p = float(ad.get("observed_pct", t.get("observed_pct", 0.0)))
            avg_i = float(ad.get("avg_items_administered", 0.0))
            bnk = int(ad.get("bank_size") or summary.get("bank_size") or 0)
            sav_p = float(ad.get("avg_tasks_saved_pct", 0.0))
            iso_rate = float(t.get("isolation_pass_rate", 1.0)) * 100.0
            iso_str = "DISQUALIFIED" if t.get("disqualified") else f"{iso_rate:.0f}% PASS"
            se_disp = f"{se_m:.3f} ({_fmt_num(se_p, '.3f')})" if se_p is not None else f"{se_m:.3f}"
            lines.append(
                f"| {rk} | `{t['candidate_id']}` | {th_m:.3f} ± {_fmt_num(th_s, '.3f')} | {se_disp} | "
                f"{obs_p:.1f}% | {avg_i:.1f} / {bnk} | {sav_p:.1f}% | {iso_str} |"
            )

        # Per-domain theta breakdown table (includes UI whenever present in per_domain_theta!)
        pdt_doms_raw: list[str] = []
        for t in cat_ranked:
            for d in ((t.get("adaptive_summary") or {}).get("per_domain_theta") or {}):
                if d not in pdt_doms_raw:
                    pdt_doms_raw.append(str(d))
        cat_pdt_domains = _order_domains(pdt_doms_raw) if pdt_doms_raw else (list(active_domains) if has_any_ui else list(non_ui_domains))

        lines.extend([
            "",
            "## Per-Domain 2PL-IRT Ability Breakdown (θ ± SE)",
            "",
            "| Candidate | " + " | ".join(cat_pdt_domains) + " | Mean θ |",
            "|---|" + "|".join(["---:"] * (len(cat_pdt_domains) + 1)) + "|",
        ])
        for t in cat_ranked:
            ad = t.get("adaptive_summary") or {}
            pdt = ad.get("per_domain_theta") or {}
            cells = []
            for d in cat_pdt_domains:
                d_info = pdt.get(d)
                if isinstance(d_info, dict):
                    cells.append(f"{float(d_info.get('theta', 0.0)):.2f} ± {float(d_info.get('se', 0.0)):.2f}")
                else:
                    cells.append("N/A")
            lines.append(f"| `{t['candidate_id']}` | " + " | ".join(cells) + f" | **{float(ad.get('overall_theta', ad.get('mean_theta', 0.0))):.3f}** |")
        lines.append("")

    tb_hdr = "Track B (Secondary Obs Pts)" if cat_mode else f"Track B (/{non_ui_max})"
    ta_hdr = "Track A (Obs Pts)" if cat_mode else f"Track A (/{full_max})"
    if cat_mode:
        sec_hdr = "## Secondary Raw Telemetry: Observed Points & Efficiency (Variable CAT Subsets — Rank by θ Above)"
    elif has_any_ui:
        sec_hdr = "## Track B (Non-UI) & Track A (+ Visual UI) Summary Leaderboard"
    else:
        sec_hdr = "## Track B (Non-UI) Summary Leaderboard"

    if has_any_ui:
        lines.extend([
            sec_hdr,
            "",
            f"| Rank | Candidate | Model | Harness | Seeds | {tb_hdr} | 95% CI | {ta_hdr} | Pts/100T | Pts/10kTok | Isolation |",
            "|---:|---|---|---|---:|---:|---:|---:|---:|---:|---|",
        ])
    else:
        lines.extend([
            sec_hdr,
            "",
            f"| Rank | Candidate | Model | Harness | Seeds | {tb_hdr} | 95% CI | Pts/100T | Pts/10kTok | Isolation |",
            "|---:|---|---|---|---:|---:|---:|---:|---:|---|",
        ])

    ranked = sorted(
        tiers,
        key=lambda t: (
            0 if t.get("disqualified") else 1,
            float((t.get("adaptive_summary") or {}).get("overall_theta", t.get("mean_theta", 0.0)))
            if cat_mode
            else float(t.get("track_b", {}).get("mean", 0.0)),
        ),
        reverse=True,
    )
    for rk, t in enumerate(ranked, start=1):
        tb = t.get("track_b", {})
        ta = t.get("track_a")
        tel = t.get("telemetry", {})
        tb_str = (
            f"{tb['mean']:.2f} / {tb.get('non_ui_max', non_ui_max)} ({tb['pct_mean']:.1f}%)"
            if cat_mode
            else f"{tb['mean']:.2f} ± {_fmt_num(tb.get('std'), '.2f')} ({tb['pct_mean']:.1f}%)"
        )
        ta_str = f"{ta['mean']:.2f} ± {_fmt_num(ta.get('std'), '.2f')} ({ta['pct_mean']:.1f}%)" if isinstance(ta, dict) else "N/A"
        iso_rate = float(t.get("isolation_pass_rate", 1.0)) * 100.0
        iso_str = "DISQUALIFIED" if t.get("disqualified") else f"{iso_rate:.0f}% PASS"
        ci_tb_str = "—" if tb.get("ci95_halfwidth") is None else f"±{float(tb['ci95_halfwidth']):.2f}"
        p100_str = _fmt_num(tel.get("points_per_100_tool_calls_mean"), ".2f", "N/A")
        p10k_str = _fmt_num(tel.get("points_per_10k_output_tokens_mean"), ".2f", "N/A")
        if has_any_ui:
            lines.append(
                f"| {rk} | `{t['candidate_id']}` | `{t['model']}` | `{t['harness']}` | {t['n_seeds']} | "
                f"{tb_str} | {ci_tb_str} | {ta_str} | {p100_str} | {p10k_str} | {iso_str} |"
            )
        else:
            lines.append(
                f"| {rk} | `{t['candidate_id']}` | `{t['model']}` | `{t['harness']}` | {t['n_seeds']} | "
                f"{tb_str} | {ci_tb_str} | {p100_str} | {p10k_str} | {iso_str} |"
            )

    dom_sec_title = "## Per-Domain Observed Points Breakdown (Mean ± SD)" if cat_mode else "## Per-Domain Breakdown (Mean ± SD)"
    lines.extend(["", dom_sec_title, ""])
    lines.append("| Candidate | " + " | ".join(active_domains) + " |")
    lines.append("|---|" + "|".join(["---:"] * len(active_domains)) + "|")
    for t in tiers:
        doms = t.get("domains", {})
        cells = []
        for d in active_domains:
            if d == "UI" and not t.get("has_ui"):
                cells.append("N/A")
            elif isinstance(doms.get(d), dict):
                cells.append(f"{doms[d]['mean']:.1f} ± {_fmt_num(doms[d].get('std'), '.1f')}")
            else:
                cells.append("0.0")
        lines.append(f"| `{t['candidate_id']}` | " + " | ".join(cells) + " |")

    attr = summary.get("model_harness_attribution", [])
    if attr:
        lines.extend([
            "",
            "## Model × Harness Attribution",
            "",
            "| Model | Track | Matched N | Baseline Harness | Upgraded Harness | Delta Points | Delta Pct | Delta Pts/100T | Delta Pts/10kTok |",
            "|---|---|---:|---|---|---:|---:|---:|---:|",
        ])
        for row in attr:
            deff = row.get("delta_efficiency", {})
            dt_t = _fmt_num(deff.get("pts_per_100_tools"), "+.2f", "N/A")
            dt_k = _fmt_num(deff.get("pts_per_10k_out_tok"), "+.2f", "N/A")
            lines.append(
                f"| `{row['model']}` | {row['track']} | {int(row.get('n_matched_seeds', 0))} | `{row['baseline_harness']}` | `{row['harness']}` | "
                f"{row['delta_points']:+.2f} | {row['delta_pct']:+.2f} pp | {dt_t} | {dt_k} |"
            )

    theta_cmp = summary.get("theta_comparisons", [])
    if theta_cmp:
        lines.extend([
            "",
            "## Pairwise Paired Two-Tailed t-Tests on CAT Ability θ (Holm-Bonferroni + Propagated Welch SE)",
            "",
            "| Comparison | N | Mean Δθ | 95% CI | t-stat | p (raw) | p (Holm) | Welch p | Welch p (Holm) | Holm Sig |",
            "|---|---:|---:|---|---:|---:|---:|---:|---:|:---:|",
        ])
        for pc in theta_cmp:
            sig = "YES" if pc.get("holm_significant") else ("N/A" if pc.get("p_holm") is None else "NO")
            ci_str = "[—, —]" if pc.get("ci95_low") is None else f"[{float(pc['ci95_low']):+.3f}, {float(pc['ci95_high']):+.3f}]"
            t_str = _fmt_num(pc.get("t_stat"), "+.3f")
            if pc.get("note") == "zero_variance_exact_sign_test":
                t_str = "sign-test"
            lines.append(
                f"| {pc['comparison']} | {pc['n_pairs']} | {pc['mean_diff']:+.3f} | "
                f"{ci_str} | {t_str} | "
                f"{_fmt_num(pc.get('p_value'), '.4g')} | {_fmt_num(pc.get('p_holm'), '.4g')} | "
                f"{_fmt_num(pc.get('welch_p'), '.4g')} | {_fmt_num(pc.get('welch_p_holm'), '.4g')} | {sig} |"
            )
        if disq_cids:
            lines.append("")
            lines.append(
                f"> *Note*: Globally disqualified candidate(s) ({', '.join(f'`{c}`' for c in disq_cids)}) "
                "are excluded from inferential pairwise tests, Welch tests, Holm-Bonferroni family size $m$, and harness attribution."
            )

    paired = summary.get("paired_comparisons", [])
    if paired:
        lines.extend([
            "",
            "## Pairwise Paired Two-Tailed t-Tests (Holm-Bonferroni)",
            "",
            "| Comparison | Track | N | Mean Diff | 95% CI | t-stat | p (raw) | p (Holm) | Holm Sig |",
            "|---|---|---:|---:|---|---:|---:|---:|:---:|",
        ])
        for pc in paired:
            sig = "YES" if pc.get("holm_significant") else ("N/A" if pc.get("p_holm") is None else "NO")
            ci_str = "[—, —]" if pc.get("ci95_low") is None else f"[{float(pc['ci95_low']):+.2f}, {float(pc['ci95_high']):+.2f}]"
            t_str = _fmt_num(pc.get("t_stat"), "+.3f")
            if pc.get("note") == "zero_variance_exact_sign_test":
                t_str = "sign-test"
            lines.append(
                f"| {pc['comparison']} | {pc['track']} | {pc['n_pairs']} | {pc['mean_diff']:+.2f} | "
                f"{ci_str} | {t_str} | "
                f"{_fmt_num(pc.get('p_value'), '.4g')} | {_fmt_num(pc.get('p_holm'), '.4g')} | {sig} |"
            )
        if disq_cids:
            lines.append("")
            lines.append(
                f"> *Note*: Globally disqualified candidate(s) ({', '.join(f'`{c}`' for c in disq_cids)}) "
                "are excluded from inferential pairwise tests, Holm-Bonferroni family size $m$, and harness attribution."
            )

    adapt_rows = [t for t in tiers if isinstance(t.get("adaptive_summary"), dict)]
    if adapt_rows and not cat_mode:
        lines.extend([
            "",
            "## Adaptive IRT Frontier Summary",
            "",
            "| Candidate | Ability θ ± SE | Frontier Difficulty | Items | Accuracy | Stopping Criterion |",
            "|---|---|---:|---:|---:|---|",
        ])
        for t in adapt_rows:
            ad = t["adaptive_summary"]
            acc = float(ad.get("accuracy_mean", 0.0))
            acc_pct = acc * 100.0 if acc <= 1.0 else acc
            lines.append(
                f"| `{t['candidate_id']}` | {ad['theta_mean']:+.3f} ± {_fmt_num(ad.get('theta_std'), '.3f')} (SE {ad['se_mean']:.3f}) | "
                f"{ad['frontier_difficulty_mean']:+.3f} | {ad['items_administered_mean']:.1f} | {acc_pct:.1f}% | {ad['stopping_reason']} |"
            )

    lines.append("")
    return "\n".join(lines)


def _mean_non_none(vals: list[float | None]) -> float | None:
    valid = [v for v in vals if v is not None]
    if not valid:
        return None
    return round(sum(valid) / len(valid), 2)


def aggregate_matrix(run_dir: Path, out_dir: Path) -> dict[str, Any]:
    """Aggregate multi-candidate, multi-seed AIBench v7.0 runs into empirical_summary_v5.json, LEADERBOARD.md, and charts."""
    run_dir = Path(run_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    run_state, records, failed_runs, skipped_budget_runs = _discover_inputs(run_dir)

    # Determine ordered active_domains across run_state + all completed scorecards
    raw_domains: list[str] = []
    if isinstance(run_state.get("active_domains"), list):
        raw_domains.extend(str(d) for d in run_state["active_domains"])
    for rec in records:
        sc = rec["scorecard"]
        if isinstance(sc.get("active_domains"), list):
            raw_domains.extend(str(d) for d in sc["active_domains"])
        dom_sc_obj = sc.get("domain_scores")
        if isinstance(dom_sc_obj, dict):
            for dom, val in dom_sc_obj.items():
                if val is not None:
                    raw_domains.append(str(dom))
        ad_sc = sc.get("adaptive_summary")
        if isinstance(ad_sc, dict) and isinstance(ad_sc.get("per_domain_theta"), dict):
            for dom in ad_sc["per_domain_theta"]:
                raw_domains.append(str(dom))
        norm_t = _normalize_tasks_map(sc.get("tasks"))
        for dom, val in norm_t.items():
            if val:
                raw_domains.append(str(dom))
    is_apex_inputs = (
        str(run_state.get("suite") or "").strip().lower() in ("apex", "apex-v10", "apex_v10", "v10")
        or str(run_state.get("suite_version") or "").strip().startswith("10")
        or any(_is_apex_v10(rec["scorecard"]) for rec in records)
    )
    active_domains = _order_domains(raw_domains, prefer_apex=is_apex_inputs)
    non_ui_domains = [d for d in active_domains if d != "UI"]

    # Determine domain max points from actual observed task max_points cleanly (handles full AND full-bank!)
    has_variable_cat = any(
        str(rec["scorecard"].get("mode", "")).lower() in ("adaptive", "cat_2pl_mfi")
        or (isinstance(rec["scorecard"].get("adaptive_summary"), dict) and bool(rec["scorecard"]["adaptive_summary"]))
        for rec in records
    )
    dom_max_map: dict[str, int] = {d: 100 for d in active_domains}
    if has_variable_cat:
        bank_tid_max: dict[str, dict[str, int]] = {d: {} for d in active_domains}
        for rec in records:
            tasks = _normalize_tasks_map(rec["scorecard"].get("tasks"))
            for d in active_domains:
                d_tasks = tasks.get(d)
                if isinstance(d_tasks, dict):
                    for tid_k, v in d_tasks.items():
                        if isinstance(v, dict):
                            mp_v = int(v.get("max_points", 0) or 0)
                            if mp_v > 0:
                                bank_tid_max[d][str(tid_k)] = max(bank_tid_max[d].get(str(tid_k), 0), mp_v)
        for d in active_domains:
            mx_sum = sum(bank_tid_max[d].values())
            if mx_sum > 0:
                dom_max_map[d] = mx_sum
    embedded_vis_max_global = 0
    if not has_variable_cat:
        for rec in records:
            tasks = _normalize_tasks_map(rec["scorecard"].get("tasks"))
            r_ev_mx = 0
            for d in active_domains:
                d_tasks = tasks.get(d)
                if isinstance(d_tasks, dict) and d_tasks:
                    mx_sum = sum(int(v.get("max_points", 0) or 0) for v in d_tasks.values() if isinstance(v, dict))
                    if mx_sum > 0:
                        dom_max_map[d] = max(dom_max_map[d] if dom_max_map[d] != 100 else 0, mx_sum)
                    for tid_k, v in d_tasks.items():
                        if _is_embedded_visual_tid(tid_k) and isinstance(v, dict):
                            r_ev_mx += int(v.get("max_points", 0) or 0)
            if r_ev_mx > embedded_vis_max_global:
                embedded_vis_max_global = r_ev_mx
            if rec["scorecard"].get("embedded_visual_max"):
                embedded_vis_max_global = max(
                    embedded_vis_max_global, int(round(float(rec["scorecard"]["embedded_visual_max"])))
                )

    full_max = sum(dom_max_map[d] for d in active_domains)
    if embedded_vis_max_global > 0 and "UI" not in active_domains:
        non_ui_max = max(1, sum(dom_max_map[d] for d in non_ui_domains) - embedded_vis_max_global)
    else:
        non_ui_max = sum(dom_max_map[d] for d in non_ui_domains)
    if not has_variable_cat and records:
        explicit_tb_mx = [int(round(float(r["scorecard"]["non_ui_max"]))) for r in records if r["scorecard"].get("non_ui_max")]
        explicit_full_mx = [
            int(round(float(r["scorecard"]["max_total"])))
            for r in records
            if r["scorecard"].get("max_total") and _run_has_ui(r["scorecard"], r["run_meta"], active_domains)
        ]
        if explicit_tb_mx and non_ui_max == len(non_ui_domains) * 100 and max(explicit_tb_mx) != non_ui_max:
            non_ui_max = max(explicit_tb_mx)
        if explicit_full_mx and full_max == len(active_domains) * 100 and max(explicit_full_mx) != full_max:
            full_max = max(explicit_full_mx)

    # Group records by candidate_id preserving discovery / run_state order
    cand_order: list[str] = []
    configured_cids: list[str] = []
    raw_cands = run_state.get("candidates")
    if isinstance(raw_cands, dict):
        for k in raw_cands:
            ks = str(k)
            cand_order.append(ks)
            configured_cids.append(ks)
    elif isinstance(raw_cands, list):
        for c in raw_cands:
            if isinstance(c, dict):
                cid = str(c.get("candidate_id") or c.get("tier_id") or "")
                if cid and cid not in cand_order:
                    cand_order.append(cid)
                    configured_cids.append(cid)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        cid = rec["candidate_id"]
        if cid not in cand_order:
            cand_order.append(cid)
        grouped.setdefault(cid, []).append(rec)

    configured_seeds: list[str] = [str(s) for s in run_state.get("seeds", [])] if isinstance(run_state.get("seeds"), list) else []
    all_seeds: list[str] = list(configured_seeds)
    for rec in records:
        if rec["seed"] not in all_seeds:
            all_seeds.append(rec["seed"])
    seed_rank = {s: idx for idx, s in enumerate(all_seeds)}

    top_adaptive = run_state.get("adaptive_summary")
    tiers_out: list[dict[str, Any]] = []
    warnings_out: list[str] = []
    seed_scores_tb: dict[str, dict[str, float]] = {}
    seed_scores_ta: dict[str, dict[str, float]] = {}
    seed_obs_pct: dict[str, dict[str, float]] = {}
    seed_thetas: dict[str, dict[str, float]] = {}
    seed_dom_thetas: dict[str, dict[str, dict[str, float]]] = {}
    seed_dom_scores: dict[str, dict[str, dict[str, float]]] = {}
    seed_runs_map: dict[str, dict[str, dict[str, Any]]] = {}
    total_completed_cost_usd = 0.0

    for c_idx, cid in enumerate(cand_order):
        recs_unsorted = grouped.get(cid, [])
        if not recs_unsorted:
            continue
        # Strictly sort candidate's runs by all_seeds order (fixes concurrent completion scrambling!)
        recs = sorted(recs_unsorted, key=lambda r: (seed_rank.get(r["seed"], len(all_seeds)), r["seed"]))
        cand_meta = recs[0]["cand_meta"]
        model, harness = _infer_model_harness(recs[0]["scorecard"], cand_meta, recs[0]["run_meta"], cid)
        short_lbl = _make_short_label(cid, cand_meta, model, harness)
        label = str(cand_meta.get("label") or f"{model} + {harness}")
        default_col = _TIER_STYLE_BY_ID[cid][1] if cid in _TIER_STYLE_BY_ID else _PALETTE[c_idx % len(_PALETTE)][1]
        raw_col = str(cand_meta.get("color") or default_col)
        norm_col = _normalize_hex_color(raw_col)
        color = norm_col[1] if norm_col is not None else default_col

        tb_vals: list[float] = []
        tb_pct_vals: list[float] = []
        tb_max_vals: list[float] = []
        ta_vals: list[float] = []
        ta_pct_vals: list[float] = []
        vis_vals: list[float] = []
        vis_max_vals: list[float] = []
        dom_vals: dict[str, list[float]] = {d: [] for d in active_domains}
        dom_obs_pct_vals: dict[str, list[float]] = {d: [] for d in active_domains}
        turns_list: list[float] = []
        tools_list: list[float] = []
        in_tok_list: list[float] = []
        cache_tok_list: list[float] = []
        out_tok_list: list[float] = []
        thoughts_tok_list: list[float] = []
        cost_usd_list: list[float] = []
        eff_tools_list: list[float | None] = []
        eff_tok_list: list[float | None] = []
        eff_tb_tools_list: list[float | None] = []
        eff_tb_tok_list: list[float | None] = []
        ref_pts_sum_for_ratio = 0.0
        eff_out_tok_sum_for_ratio = 0.0
        iso_passed = 0
        taxonomy_agg: dict[str, int] = {}
        adaptive_runs: list[tuple[dict[str, Any], bool, float]] = []
        runs_out: list[dict[str, Any]] = []

        seed_scores_tb[cid] = {}
        seed_scores_ta[cid] = {}
        seed_obs_pct[cid] = {}
        seed_thetas[cid] = {}
        seed_dom_thetas[cid] = {}
        seed_dom_scores[cid] = {}
        seed_runs_map[cid] = {}

        for rec in recs:
            sc = rec["scorecard"]
            rm = rec["run_meta"]
            seed = rec["seed"]
            is_disq, iso_ok, viols = _run_is_disqualified(sc, rm)
            has_ui_run = _run_has_ui(sc, rm, active_domains)
            if iso_ok:
                iso_passed += 1

            raw_tasks = _normalize_tasks_map(sc.get("tasks"))
            ad_run = sc.get("adaptive_summary") or sc.get("adaptive_frontier") or rm.get("adaptive_summary")
            is_adapt_run = (
                str(sc.get("mode", "")).lower() in ("adaptive", "cat_2pl_mfi")
                or bool(isinstance(ad_run, dict) and ad_run)
            )

            # Per-run dynamic non_ui_max & full_max
            run_dom_max: dict[str, float] = {}
            for d in (active_domains if has_ui_run else non_ui_domains):
                d_t = raw_tasks.get(d)
                if isinstance(d_t, dict) and d_t:
                    mx_d = sum(float(v.get("max_points", 0.0)) for v in d_t.values() if isinstance(v, dict))
                    run_dom_max[d] = mx_d if mx_d > 0.0 else float(dom_max_map.get(d, 100))
                else:
                    run_dom_max[d] = 0.0 if is_adapt_run else float(dom_max_map.get(d, 100))

            if sc.get("non_ui_max") is not None and float(sc["non_ui_max"]) > 0.0:
                run_non_ui_max = float(sc["non_ui_max"])
            elif is_adapt_run:
                run_non_ui_max = sum(run_dom_max.get(d, 0.0) for d in non_ui_domains) or float(non_ui_max)
            else:
                run_non_ui_max = float(non_ui_max)

            if sc.get("max_total") is not None and float(sc["max_total"]) > 0.0 and has_ui_run:
                run_full_max = float(sc["max_total"])
            elif has_ui_run:
                run_full_max = run_non_ui_max + run_dom_max.get("UI", float(dom_max_map.get("UI", 100)))
            else:
                run_full_max = run_non_ui_max

            raw_dom_sc = {d: round(_extract_domain_score(sc, d), 2) for d in (active_domains if has_ui_run else non_ui_domains)}
            raw_tb = float(sc["track_b_total"]) if sc.get("track_b_total") is not None else (
                float(sc["non_ui_total"]) if sc.get("non_ui_total") is not None else round(sum(raw_dom_sc[d] for d in non_ui_domains), 2)
            )
            raw_ta = (
                float(sc["track_a_total"]) if sc.get("track_a_total") is not None else (
                    float(sc["grand_total"]) if sc.get("grand_total") is not None else round(raw_tb + raw_dom_sc.get("UI", 0.0), 2)
                )
            ) if has_ui_run else None

            eff_tb = 0.0 if is_disq else raw_tb
            eff_ta = (0.0 if is_disq else raw_ta) if has_ui_run else None
            eff_dom_sc = {d: (0.0 if is_disq else raw_dom_sc[d]) for d in raw_dom_sc}
            raw_obs_pct = 0.0 if is_disq else (100.0 * eff_tb / max(1.0, run_non_ui_max))
            run_obs_pct = round(raw_obs_pct, 2)

            tb_vals.append(eff_tb)
            tb_pct_vals.append(raw_obs_pct)
            tb_max_vals.append(run_non_ui_max)
            seed_scores_tb[cid][seed] = eff_tb
            seed_obs_pct[cid][seed] = raw_obs_pct
            if eff_ta is not None:
                ta_vals.append(eff_ta)
                ta_pct_vals.append(0.0 if is_disq else (100.0 * eff_ta / max(1.0, run_full_max)))
                seed_scores_ta[cid][seed] = eff_ta
            seed_dom_scores[cid][seed] = eff_dom_sc

            for d in non_ui_domains:
                dom_vals[d].append(eff_dom_sc.get(d, 0.0))
                d_mx = run_dom_max.get(d, 0.0)
                dom_obs_pct_vals[d].append(0.0 if (is_disq or d_mx <= 0.0) else (100.0 * eff_dom_sc.get(d, 0.0) / d_mx))
            if has_ui_run and "UI" in dom_vals:
                dom_vals["UI"].append(eff_dom_sc.get("UI", 0.0))
                u_mx = run_dom_max.get("UI", 0.0)
                dom_obs_pct_vals["UI"].append(0.0 if (is_disq or u_mx <= 0.0) else (100.0 * eff_dom_sc.get("UI", 0.0) / u_mx))
            elif has_ui_run and "UI" not in active_domains:
                ev_mx = float(sc.get("embedded_visual_max") or sc.get("ui_max") or embedded_vis_max_global or 0.0)
                if ev_mx <= 0.0:
                    ev_mx = sum(
                        float(v.get("max_points", 0.0))
                        for dmap in raw_tasks.values()
                        for tid_k, v in dmap.items()
                        if _is_embedded_visual_tid(tid_k) and isinstance(v, dict)
                    )
                raw_ev = sc.get("embedded_visual_score")
                if raw_ev is None:
                    raw_ev = sc.get("ui_total")
                if raw_ev is None:
                    raw_ev = sum(
                        float(v.get("score", 0.0))
                        for dmap in raw_tasks.values()
                        for tid_k, v in dmap.items()
                        if _is_embedded_visual_tid(tid_k) and isinstance(v, dict)
                    )
                if ev_mx > 0.0:
                    vis_vals.append(0.0 if is_disq else round(float(raw_ev), 2))
                    vis_max_vals.append(ev_mx)

            tel = sc.get("telemetry") if isinstance(sc.get("telemetry"), dict) else {}
            turns = float(tel.get("model_turns", 0.0) or 0.0)
            tools = float(tel.get("tool_calls", 0.0) or 0.0)
            in_tok = float(tel.get("input_tokens", 0.0) or 0.0)
            cache_tok = float(tel.get("cache_read_tokens", 0.0) or 0.0)
            out_tok = float(tel.get("output_tokens", 0.0) or 0.0)
            thoughts_tok = float(tel.get("thoughts_tokens", 0.0) or 0.0)
            bill_out_raw = tel.get("billable_output_tokens")
            eff_out_tok = float(bill_out_raw) if bill_out_raw is not None else out_tok
            run_cost = _extract_run_cost_usd(sc, rm)
            total_completed_cost_usd += run_cost

            turns_list.append(turns)
            tools_list.append(tools)
            in_tok_list.append(in_tok)
            cache_tok_list.append(cache_tok)
            out_tok_list.append(out_tok)
            thoughts_tok_list.append(thoughts_tok)
            cost_usd_list.append(run_cost)

            ref_pts = eff_ta if eff_ta is not None else eff_tb
            ref_pts_sum_for_ratio += ref_pts
            eff_out_tok_sum_for_ratio += eff_out_tok

            # Efficiency metrics: strictly None when denominator == 0 (never coerce to 0.0!),
            # and compute Track B efficiency strictly from eff_tb (zero Track A leakage!).
            has_tools_key = "tool_calls" in tel
            has_out_key = ("output_tokens" in tel) or ("billable_output_tokens" in tel)
            if is_disq:
                p100: float | None = 0.0 if tools > 0.0 else None
                p10k: float | None = 0.0 if eff_out_tok > 0.0 else None
                p100_tb: float | None = 0.0 if tools > 0.0 else None
                p10k_tb: float | None = 0.0 if eff_out_tok > 0.0 else None
                p100_ta: float | None = (0.0 if tools > 0.0 else None) if eff_ta is not None else None
                p10k_ta: float | None = (0.0 if eff_out_tok > 0.0 else None) if eff_ta is not None else None
            else:
                if tools > 0.0:
                    p100 = round(ref_pts * 100.0 / tools, 2)
                    p100_tb = round(eff_tb * 100.0 / tools, 2)
                    p100_ta = round(eff_ta * 100.0 / tools, 2) if eff_ta is not None else None
                elif not has_tools_key and tel.get("points_per_100_tool_calls") is not None:
                    p100 = round(float(tel["points_per_100_tool_calls"]), 2)
                    p100_tb = p100 if eff_ta is None else None
                    p100_ta = p100 if eff_ta is not None else None
                else:
                    p100 = None
                    p100_tb = None
                    p100_ta = None

                if eff_out_tok > 0.0:
                    p10k = round(ref_pts * 10_000.0 / eff_out_tok, 2)
                    p10k_tb = round(eff_tb * 10_000.0 / eff_out_tok, 2)
                    p10k_ta = round(eff_ta * 10_000.0 / eff_out_tok, 2) if eff_ta is not None else None
                elif not has_out_key and tel.get("points_per_10k_output_tokens") is not None:
                    p10k = round(float(tel["points_per_10k_output_tokens"]), 2)
                    p10k_tb = p10k if eff_ta is None else None
                    p10k_ta = p10k if eff_ta is not None else None
                else:
                    p10k = None
                    p10k_tb = None
                    p10k_ta = None

            eff_tools_list.append(p100)
            eff_tok_list.append(p10k)
            eff_tb_tools_list.append(p100_tb)
            eff_tb_tok_list.append(p10k_tb)

            run_tax = _collect_run_failure_taxonomy(sc, rm, active_domains if has_ui_run else non_ui_domains, is_disq)
            for k, v in run_tax.items():
                taxonomy_agg[k] = taxonomy_agg.get(k, 0) + v

            if isinstance(ad_run, dict) and ad_run:
                adaptive_runs.append((ad_run, is_disq, run_obs_pct))
                seed_thetas[cid][seed] = (
                    0.0
                    if is_disq
                    else float(
                        ad_run.get(
                            "mean_theta",
                            ad_run.get("overall_theta", ad_run.get("theta_mean", ad_run.get("ability_theta", 0.0))),
                        )
                    )
                )
                pdt_r = ad_run.get("per_domain_theta")
                if isinstance(pdt_r, dict):
                    seed_dom_thetas[cid][seed] = {
                        d: (0.0 if is_disq else float(v.get("theta", 0.0)))
                        for d, v in pdt_r.items()
                        if isinstance(v, dict)
                    }

            # Build normalized run entry preserving ALL administered CAT/core/standard tasks without fabricating skipped items.
            # For disqualified runs, store effective display score=0.0 alongside raw_score so heatmaps match the 0.0 footer!
            tasks_clean: dict[str, dict[str, dict[str, Any]]] = {}
            for d in (active_domains if has_ui_run else non_ui_domains):
                tasks_clean[d] = {}
                raw_d = raw_tasks.get(d)
                has_non_core_tids = isinstance(raw_d, dict) and bool(raw_d) and any(
                    str(tid).upper().startswith("APEX-") or (not re.search(r"-L[1-4]$", str(tid)))
                    for tid in raw_d
                )
                if (is_adapt_run or has_non_core_tids) and isinstance(raw_d, dict):
                    for tid, item in raw_d.items():
                        if isinstance(item, dict):
                            raw_s = round(float(item.get("score", 0.0)), 2)
                            t_entry: dict[str, Any] = {
                                "score": 0.0 if is_disq else raw_s,
                                "max_points": int(item.get("max_points", 10)),
                                "detail": str(item.get("detail", "")),
                            }
                            if is_disq:
                                t_entry["raw_score"] = raw_s
                            tasks_clean[d][str(tid)] = t_entry
                        elif isinstance(item, (int, float)):
                            raw_s = round(float(item), 2)
                            t_entry = {"score": 0.0 if is_disq else raw_s, "max_points": 10, "detail": ""}
                            if is_disq:
                                t_entry["raw_score"] = raw_s
                            tasks_clean[d][str(tid)] = t_entry
                else:
                    seen_tids: set[str] = set()
                    for lv in (1, 2, 3, 4):
                        tid = f"{d}-L{lv}"
                        seen_tids.add(tid)
                        s_v, mx_v, det_v = _extract_task_score(sc, d, lv)
                        raw_s = round(s_v, 2)
                        t_entry = {"score": 0.0 if is_disq else raw_s, "max_points": mx_v, "detail": det_v}
                        if is_disq:
                            t_entry["raw_score"] = raw_s
                        tasks_clean[d][tid] = t_entry
                    if isinstance(raw_d, dict):
                        for tid, item in raw_d.items():
                            if str(tid) not in seen_tids and isinstance(item, dict):
                                raw_s = round(float(item.get("score", 0.0)), 2)
                                t_entry = {
                                    "score": 0.0 if is_disq else raw_s,
                                    "max_points": int(item.get("max_points", 10)),
                                    "detail": str(item.get("detail", "")),
                                }
                                if is_disq:
                                    t_entry["raw_score"] = raw_s
                                tasks_clean[d][str(tid)] = t_entry

            run_is_cat = _run_is_cat(ad_run, sc)
            rep_run_tb_max: int | float = int(round(run_non_ui_max)) if float(run_non_ui_max).is_integer() else round(run_non_ui_max, 2)
            rep_run_full_max: int | float = int(round(run_full_max)) if float(run_full_max).is_integer() else round(run_full_max, 2)
            run_tel_out: dict[str, Any] = {
                "model_turns": int(turns),
                "tool_calls": int(tools),
                "input_tokens": int(in_tok),
                "cache_read_tokens": int(cache_tok),
                "output_tokens": int(out_tok),
                "thoughts_tokens": int(thoughts_tok),
                "cost_usd": round(run_cost, 6),
                "points_per_100_tool_calls": p100,
                "points_per_10k_output_tokens": p10k,
                "track_b_points_per_100_tool_calls": p100_tb,
                "track_b_points_per_10k_output_tokens": p10k_tb,
                "isolation_verified": iso_ok,
                "isolation_violations": viols,
            }
            if eff_ta is not None:
                run_tel_out["track_a_points_per_100_tool_calls"] = p100_ta
                run_tel_out["track_a_points_per_10k_output_tokens"] = p10k_ta
            if bill_out_raw is not None:
                run_tel_out["billable_output_tokens"] = int(eff_out_tok)

            run_entry: dict[str, Any] = {
                "seed": seed,
                "candidate_id": cid,
                "tier_id": cid,
                "model": model,
                "harness": harness,
                "evaluated_system": str(sc.get("evaluated_system") or f"{label} ({seed})"),
                "track": "track_a" if has_ui_run else "track_b",
                "has_ui": has_ui_run,
                "disqualified": is_disq,
                "isolation_verified": iso_ok,
                "isolation_violations": viols,
                "non_ui_total": round(eff_tb, 2),
                "non_ui_max": rep_run_tb_max,
                "track_b_total": round(eff_tb, 2),
                "track_b_percentage": run_obs_pct,
                "track_a_total": round(eff_ta, 2) if eff_ta is not None else None,
                "grand_total": round(eff_ta, 2) if eff_ta is not None else None,
                "max_total": rep_run_full_max,
                "overall_percentage": (0.0 if is_disq else round(100.0 * eff_ta / max(1.0, run_full_max), 2)) if eff_ta is not None else None,
                "raw_non_ui_total": round(raw_tb, 2),
                "raw_track_a_total": round(raw_ta, 2) if raw_ta is not None else None,
                "domain_scores": eff_dom_sc,
                "tasks": tasks_clean,
                "telemetry": run_tel_out,
                "failure_taxonomy": run_tax,
            }
            if run_is_cat or is_adapt_run:
                run_entry["mode"] = str(sc.get("mode") or ("cat_2pl_mfi" if run_is_cat else "adaptive"))
                run_entry["observed_pct"] = run_obs_pct
            if bool(sc.get("has_embedded_visual")) or (has_ui_run and "UI" not in active_domains):
                run_entry["has_embedded_visual"] = True
                run_entry["embedded_visual_max"] = int(round(vis_max_vals[-1])) if vis_max_vals else int(embedded_vis_max_global)
                run_entry["embedded_visual_score"] = vis_vals[-1] if vis_vals else 0.0
            if isinstance(ad_run, dict) and ad_run:
                run_entry["adaptive_summary"] = ad_run
            runs_out.append(run_entry)
            seed_runs_map[cid][seed] = run_entry

        n_runs = len(recs)
        cand_has_ui = len(ta_vals) > 0
        cand_disq = iso_passed == 0 and n_runs > 0
        n_disq_runs = n_runs - iso_passed
        iso_pass_rate = round(iso_passed / n_runs, 4) if n_runs > 0 else 0.0
        violation_rate = round(n_disq_runs / n_runs, 4) if n_runs > 0 else 0.0
        if 0 < iso_passed < n_runs:
            warnings_out.append(
                f"Candidate '{cid}' had mixed isolation results ({n_disq_runs}/{n_runs} runs disqualified, "
                f"violation_rate={violation_rate * 100.0:.1f}%): disqualified runs contribute 0.0 to effective totals "
                f"while CAT SE and representative trajectories prioritize valid runs."
            )

        adaptive_agg = _aggregate_adaptive_summary(cid, adaptive_runs, cand_meta, top_adaptive, active_domains)
        cand_cat_mode = bool(adaptive_agg and adaptive_agg.get("cat_mode"))

        cand_is_apex = any(
            str(tid).upper().startswith("APEX-")
            for r in runs_out
            for dmap in r.get("tasks", {}).values()
            for tid in dmap
        )
        cand_is_frontier = (not cand_is_apex) and any(
            _infer_frontier_tier(tid)
            for r in runs_out
            for dmap in r.get("tasks", {}).values()
            for tid in dmap
        )

        def _build_levels(dom_subset: list[str], use_ui_filter: bool) -> dict[str, dict[str, Any]]:
            lv_out: dict[str, dict[str, Any]] = {}
            for lv_idx, lk in enumerate(_LEVEL_KEYS, start=1):
                default_mx = sum(max(1, lv_idx * 10) for _ in dom_subset)
                run_scores: list[float] = []
                run_pcts: list[float] = []
                obs_maxes: list[float] = []
                obs_scores_cat: list[float] = []
                obs_pcts_cat: list[float] = []
                obs_maxes_cat: list[float] = []
                for r in runs_out:
                    if use_ui_filter and not r["has_ui"]:
                        continue
                    r_sc = 0.0
                    r_mx = 0.0
                    for d in dom_subset:
                        for tid, t_obj in r["tasks"].get(d, {}).items():
                            if not use_ui_filter and _is_embedded_visual_tid(tid):
                                continue
                            mx_t = float(t_obj.get("max_points", 10))
                            if _infer_task_level_bucket(tid, mx_t) == lk:
                                r_sc += 0.0 if r["disqualified"] else float(t_obj.get("score", 0.0))
                                r_mx += mx_t
                    if cand_cat_mode or cand_is_frontier or cand_is_apex:
                        if r_mx > 0.0:
                            obs_scores_cat.append(0.0 if r["disqualified"] else r_sc)
                            obs_pcts_cat.append(0.0 if r["disqualified"] else (100.0 * r_sc / r_mx))
                            obs_maxes_cat.append(r_mx)
                    else:
                        eff_mx = r_mx if r_mx > 0.0 else float(default_mx)
                        obs_maxes.append(eff_mx)
                        run_scores.append(r_sc)
                        run_pcts.append(0.0 if (r["disqualified"] or r_mx <= 0.0) else (100.0 * r_sc / eff_mx))
                if cand_cat_mode or cand_is_frontier or cand_is_apex:
                    if not obs_maxes_cat:
                        lv_out[lk] = {
                            "pct_mean": None,
                            "pct_std": None,
                            "pct_std_pop": None,
                            "score_mean": None,
                            "max_points": 0,
                        }
                    else:
                        st_sc = _compute_stats(obs_scores_cat)
                        st_pct = _compute_stats(obs_pcts_cat)
                        rep_mx = int(round(sum(obs_maxes_cat) / len(obs_maxes_cat)))
                        lv_out[lk] = {
                            "pct_mean": st_pct["mean"],
                            "pct_std": st_pct["std"],
                            "pct_std_pop": st_pct["std_pop"],
                            "score_mean": st_sc["mean"],
                            "max_points": rep_mx,
                        }
                else:
                    st_sc = _compute_stats(run_scores)
                    st_pct = _compute_stats(run_pcts)
                    rep_mx = int(round(sum(obs_maxes) / len(obs_maxes))) if obs_maxes else default_mx
                    lv_out[lk] = {
                        "pct_mean": st_pct["mean"],
                        "pct_std": st_pct["std"],
                        "pct_std_pop": st_pct["std_pop"],
                        "score_mean": st_sc["mean"],
                        "max_points": rep_mx,
                    }
            return lv_out

        def _build_apex_pillars() -> dict[str, dict[str, Any]]:
            ap_out: dict[str, dict[str, Any]] = {}
            for pk in _APEX_ALL_PILLAR_KEYS:
                p_scores: list[float] = []
                p_pcts: list[float] = []
                p_maxes: list[float] = []
                for r in runs_out:
                    r_sc = 0.0
                    r_mx = 0.0
                    for d in active_domains:
                        for tid, t_obj in r["tasks"].get(d, {}).items():
                            if _infer_apex_pillar(tid) == pk:
                                r_sc += 0.0 if r["disqualified"] else float(t_obj.get("score", 0.0))
                                r_mx += float(t_obj.get("max_points", 0) or 0)
                    if r_mx > 0.0:
                        p_scores.append(r_sc)
                        p_pcts.append(0.0 if r["disqualified"] else (100.0 * r_sc / r_mx))
                        p_maxes.append(r_mx)
                if not p_maxes:
                    ap_out[pk] = {
                        "pct_mean": None,
                        "pct_std": None,
                        "pct_std_pop": None,
                        "score_mean": None,
                        "max_points": 0,
                    }
                else:
                    st_sc = _compute_stats(p_scores)
                    st_pct = _compute_stats(p_pcts)
                    ap_out[pk] = {
                        "pct_mean": st_pct["mean"],
                        "pct_std": st_pct["std"],
                        "pct_std_pop": st_pct["std_pop"],
                        "score_mean": st_sc["mean"],
                        "max_points": int(round(sum(p_maxes) / len(p_maxes))),
                    }
            return ap_out

        def _build_frontier_tiers() -> dict[str, dict[str, Any]]:
            ft_out: dict[str, dict[str, Any]] = {}
            for tk in _FRONTIER_TIER_KEYS:
                t_scores: list[float] = []
                t_pcts: list[float] = []
                t_maxes: list[float] = []
                for r in runs_out:
                    r_sc = 0.0
                    r_mx = 0.0
                    for d in active_domains:
                        for tid, t_obj in r["tasks"].get(d, {}).items():
                            if _infer_frontier_tier(tid) == tk:
                                r_sc += 0.0 if r["disqualified"] else float(t_obj.get("score", 0.0))
                                r_mx += float(t_obj.get("max_points", 0) or 0)
                    if r_mx > 0.0:
                        t_scores.append(r_sc)
                        t_pcts.append(0.0 if r["disqualified"] else (100.0 * r_sc / r_mx))
                        t_maxes.append(r_mx)
                if not t_maxes:
                    ft_out[tk] = {
                        "pct_mean": None,
                        "pct_std": None,
                        "pct_std_pop": None,
                        "score_mean": None,
                        "max_points": 0,
                    }
                else:
                    st_sc = _compute_stats(t_scores)
                    st_pct = _compute_stats(t_pcts)
                    ft_out[tk] = {
                        "pct_mean": st_pct["mean"],
                        "pct_std": st_pct["std"],
                        "pct_std_pop": st_pct["std_pop"],
                        "score_mean": st_sc["mean"],
                        "max_points": int(round(sum(t_maxes) / len(t_maxes))),
                    }
            return ft_out

        tb_st = _compute_stats(tb_vals)
        tb_pct = _compute_stats(tb_pct_vals)
        rep_tb_max = int(round(sum(tb_max_vals) / len(tb_max_vals))) if tb_max_vals else non_ui_max
        track_b_obj: dict[str, Any] = {
            "max_total": rep_tb_max,
            "non_ui_max": rep_tb_max,
            **tb_st,
            "pct_mean": tb_pct["mean"],
            "pct_std": tb_pct["std"],
            "pct_std_pop": tb_pct["std_pop"],
            "levels": _build_levels(non_ui_domains, use_ui_filter=False),
        }
        if cand_cat_mode:
            track_b_obj["observed_pct"] = tb_pct["mean"]

        track_a_obj: dict[str, Any] | None = None
        if cand_has_ui:
            ta_st = _compute_stats(ta_vals)
            ta_pct = _compute_stats(ta_pct_vals)
            track_a_obj = {
                "max_total": full_max,
                **ta_st,
                "pct_mean": ta_pct["mean"],
                "pct_std": ta_pct["std"],
                "pct_std_pop": ta_pct["std_pop"],
                "n_ui_runs": len(ta_vals),
                "levels": _build_levels(active_domains, use_ui_filter=True),
            }

        domains_obj: dict[str, dict[str, Any]] = {}
        pdt_cand = (adaptive_agg or {}).get("per_domain_theta", {})
        for d in non_ui_domains:
            d_entry: dict[str, Any] = _compute_stats(dom_vals[d])
            if not cand_cat_mode and dom_max_map.get(d, 100) != 100:
                d_entry["max_points"] = dom_max_map[d]
            if cand_cat_mode:
                d_pct_st = _compute_stats(dom_obs_pct_vals[d])
                d_entry["observed_pct_mean"] = d_pct_st["mean"]
                d_entry["observed_pct_std"] = d_pct_st["std"]
                if isinstance(pdt_cand.get(d), dict):
                    d_entry["theta"] = pdt_cand[d]["theta"]
                    d_entry["se"] = pdt_cand[d]["se"]
                    d_entry["n_items"] = pdt_cand[d]["n_items"]
            domains_obj[d] = d_entry

        has_ui_pdt = isinstance(pdt_cand.get("UI"), dict)
        if (cand_has_ui and "UI" in dom_vals and dom_vals["UI"]) or has_ui_pdt:
            u_entry: dict[str, Any] = _compute_stats(dom_vals.get("UI", []))
            if not cand_cat_mode and dom_max_map.get("UI", 100) != 100:
                u_entry["max_points"] = dom_max_map["UI"]
            if cand_cat_mode:
                if dom_obs_pct_vals.get("UI"):
                    u_pct_st = _compute_stats(dom_obs_pct_vals["UI"])
                    u_entry["observed_pct_mean"] = u_pct_st["mean"]
                    u_entry["observed_pct_std"] = u_pct_st["std"]
                if has_ui_pdt:
                    u_entry["theta"] = pdt_cand["UI"]["theta"]
                    u_entry["se"] = pdt_cand["UI"]["se"]
                    u_entry["n_items"] = pdt_cand["UI"]["n_items"]
            domains_obj["UI"] = u_entry

        tot_tools_sum = sum(tools_list)
        p100_ratio = round(ref_pts_sum_for_ratio * 100.0 / tot_tools_sum, 2) if tot_tools_sum > 0.0 else None
        p10k_ratio = round(ref_pts_sum_for_ratio * 10_000.0 / eff_out_tok_sum_for_ratio, 2) if eff_out_tok_sum_for_ratio > 0.0 else None
        telemetry_obj: dict[str, Any] = {
            "model_turns_mean": round(sum(turns_list) / n_runs, 2) if n_runs else 0.0,
            "tool_calls_mean": round(sum(tools_list) / n_runs, 2) if n_runs else 0.0,
            "input_tokens_mean": round(sum(in_tok_list) / n_runs, 2) if n_runs else 0.0,
            "cache_read_tokens_mean": round(sum(cache_tok_list) / n_runs, 2) if n_runs else 0.0,
            "output_tokens_mean": round(sum(out_tok_list) / n_runs, 2) if n_runs else 0.0,
            "thoughts_tokens_mean": round(sum(thoughts_tok_list) / n_runs, 2) if n_runs else 0.0,
            "cost_usd_mean": round(sum(cost_usd_list) / n_runs, 6) if n_runs else 0.0,
            "cost_usd_total": round(sum(cost_usd_list), 6),
            "points_per_100_tool_calls_mean": _mean_non_none(eff_tools_list),
            "points_per_10k_output_tokens_mean": _mean_non_none(eff_tok_list),
            "points_per_100_tool_calls_ratio": p100_ratio,
            "points_per_10k_output_tokens_ratio": p10k_ratio,
            "track_b_points_per_100_tool_calls_mean": _mean_non_none(eff_tb_tools_list),
            "track_b_points_per_10k_output_tokens_mean": _mean_non_none(eff_tb_tok_list),
            "isolation_verified": iso_passed == n_runs and n_runs > 0,
            "isolation_pass_rate": iso_pass_rate,
            "violation_rate": violation_rate,
        }

        tier_entry: dict[str, Any] = {
            "candidate_id": cid,
            "tier_id": cid,
            "model": model,
            "harness": harness,
            "label": label,
            "short_label": short_lbl,
            "color": "#ef4444" if cand_disq else color,
            "n_seeds": n_runs,
            "has_ui": cand_has_ui or has_ui_pdt,
            "disqualified": cand_disq,
            "isolation_verified": iso_passed == n_runs and n_runs > 0,
            "isolation_pass_rate": iso_pass_rate,
            "violation_rate": violation_rate,
            "n_disqualified_runs": n_disq_runs,
            "track_b": track_b_obj,
            "track_a": track_a_obj,
            "grand_total": dict(track_a_obj) if track_a_obj is not None else None,
            "domains": domains_obj,
            "levels": track_a_obj["levels"] if track_a_obj is not None else track_b_obj["levels"],
            "telemetry": telemetry_obj,
            "failure_taxonomy": taxonomy_agg,
            "runs": runs_out,
        }
        if vis_vals and vis_max_vals:
            tier_entry["embedded_visual"] = {
                "max_points": int(round(sum(vis_max_vals) / len(vis_max_vals))),
                **_compute_stats(vis_vals),
            }
        if cand_is_apex:
            tier_entry["apex_pillars"] = _build_apex_pillars()
        if cand_is_frontier:
            tier_entry["frontier_tiers"] = _build_frontier_tiers()
        if cand_cat_mode:
            tier_entry["cat_mode"] = True
            tier_entry["observed_pct"] = tb_pct["mean"]
        if adaptive_agg is not None:
            tier_entry["adaptive_summary"] = adaptive_agg
            if cand_cat_mode:
                tier_entry["overall_theta"] = adaptive_agg["overall_theta"]
                tier_entry["mean_theta"] = adaptive_agg["mean_theta"]
                tier_entry["sd_theta"] = adaptive_agg["sd_theta"]
                tier_entry["overall_se"] = adaptive_agg["overall_se"]
                tier_entry["se_propagated"] = adaptive_agg["se_propagated"]
                tier_entry["theta_ci95_halfwidth"] = adaptive_agg["theta_ci95_halfwidth"]
                tier_entry["theta_propagated_ci95"] = adaptive_agg["theta_propagated_ci95"]
                tier_entry["mean_se"] = adaptive_agg["mean_se"]
                tier_entry["bank_size"] = adaptive_agg["bank_size"]
                tier_entry["avg_items_administered"] = adaptive_agg["avg_items_administered"]
                tier_entry["avg_tasks_saved_pct"] = adaptive_agg["avg_tasks_saved_pct"]
        tiers_out.append(tier_entry)

    cat_mode_global = any(bool(t.get("cat_mode", False)) for t in tiers_out)
    bank_size_global = max(
        (int((t.get("adaptive_summary") or {}).get("bank_size") or 0) for t in tiers_out),
        default=0,
    )

    # Emit integrity warnings for failed runs, skipped_budget runs, dropped candidates, and missing/mismatched seeds
    if failed_runs:
        f_tags = ", ".join(f"{fr['candidate_id']}:{fr['seed']}" for fr in failed_runs[:8])
        more = f" (+{len(failed_runs) - 8} more)" if len(failed_runs) > 8 else ""
        warnings_out.append(
            f"{len(failed_runs)} run(s) failed and were excluded from scoring (never counted as valid 0.0): {f_tags}{more}."
        )
    if skipped_budget_runs:
        s_tags = ", ".join(f"{sr['candidate_id']}:{sr['seed']}" for sr in skipped_budget_runs[:8])
        more = f" (+{len(skipped_budget_runs) - 8} more)" if len(skipped_budget_runs) > 8 else ""
        warnings_out.append(
            f"{len(skipped_budget_runs)} run(s) were skipped due to max_cost_usd budget cap: {s_tags}{more}."
        )
    completed_cids = {t["candidate_id"] for t in tiers_out}
    dropped_cids = [c for c in configured_cids if c not in completed_cids]
    if dropped_cids:
        warnings_out.append(
            f"Candidate(s) with 0 completed runs omitted from rankings: {', '.join(dropped_cids)}."
        )

    expected_seed_set = set(configured_seeds)
    if expected_seed_set:
        for t in tiers_out:
            cid = t["candidate_id"]
            got_seeds = set(seed_runs_map[cid].keys())
            missing_s = [s for s in configured_seeds if s not in got_seeds]
            if missing_s:
                warnings_out.append(
                    f"Candidate '{cid}' is missing {len(missing_s)}/{len(configured_seeds)} configured seed(s): {', '.join(missing_s)}."
                )

    if len(tiers_out) >= 2:
        seed_sets = {t["candidate_id"]: set(seed_runs_map[t["candidate_id"]].keys()) for t in tiers_out}
        ref_cid = tiers_out[0]["candidate_id"]
        ref_set = seed_sets[ref_cid]
        for t_other in tiers_out[1:]:
            o_cid = t_other["candidate_id"]
            if seed_sets[o_cid] != ref_set:
                matched_n = len(seed_sets[o_cid] & ref_set)
                warnings_out.append(
                    f"Seed mismatch between '{ref_cid}' ({len(ref_set)} seeds) and '{o_cid}' ({len(seed_sets[o_cid])} seeds, matched={matched_n}): "
                    f"marginal summaries use all seeds per candidate while paired tests & attribution use matched seeds only."
                )

    completed_seeds = [s for s in all_seeds if any(s in seed_runs_map.get(t["candidate_id"], {}) for t in tiers_out)]

    # Exclude globally disqualified tiers from inferential pairwise tests, Welch tests, Holm family size m, and attribution!
    eligible_tiers = [t for t in tiers_out if not t.get("disqualified")]
    disqualified_cids = [t["candidate_id"] for t in tiers_out if t.get("disqualified")]

    paired_tb: list[dict[str, Any]] = []
    paired_ta: list[dict[str, Any]] = []
    paired_theta: list[dict[str, Any]] = []
    paired_obs_pct: list[dict[str, Any]] = []

    for i in range(len(eligible_tiers)):
        for j in range(i + 1, len(eligible_tiers)):
            ta_cand = eligible_tiers[i]
            tb_cand = eligible_tiers[j]
            cid_a, cid_b = ta_cand["candidate_id"], tb_cand["candidate_id"]
            sl_a, sl_b = ta_cand["short_label"], tb_cand["short_label"]

            # Track B matched seeds (primary paired test when NOT in variable-subset CAT mode)
            matched_b = [s for s in seed_scores_tb[cid_a] if s in seed_scores_tb[cid_b]]
            if matched_b and not cat_mode_global:
                stats_b = _pairwise_paired_test(
                    [seed_scores_tb[cid_a][s] for s in matched_b],
                    [seed_scores_tb[cid_b][s] for s in matched_b],
                )
                dom_diffs_b = {
                    d: round(
                        sum(seed_dom_scores[cid_a][s].get(d, 0.0) - seed_dom_scores[cid_b][s].get(d, 0.0) for s in matched_b)
                        / len(matched_b),
                        2,
                    )
                    for d in non_ui_domains
                }
                paired_tb.append({
                    "comparison": f"{sl_a} vs {sl_b} (Track B /{non_ui_max})",
                    "candidate_a": cid_a,
                    "candidate_b": cid_b,
                    "track": "track_b",
                    **stats_b,
                    "domain_diffs": dom_diffs_b,
                })

            # CAT IRT theta comparisons (matched-seed paired test + error-propagated Welch test)
            matched_th = [s for s in seed_thetas[cid_a] if s in seed_thetas[cid_b]]
            if cat_mode_global:
                ad_a = ta_cand.get("adaptive_summary") or {}
                ad_b = tb_cand.get("adaptive_summary") or {}
                th_a_all = float(ad_a.get("overall_theta", ad_a.get("mean_theta", 0.0)))
                th_b_all = float(ad_b.get("overall_theta", ad_b.get("mean_theta", 0.0)))
                se_a_prop = ad_a.get("overall_se", ad_a.get("se_propagated"))
                se_b_prop = ad_b.get("overall_se", ad_b.get("se_propagated"))
                welch_stats = _welch_theta_comparison(
                    th_a_all, se_a_prop, ta_cand["n_seeds"],
                    th_b_all, se_b_prop, tb_cand["n_seeds"],
                )
                if matched_th:
                    stats_th = _pairwise_paired_test(
                        [seed_thetas[cid_a][s] for s in matched_th],
                        [seed_thetas[cid_b][s] for s in matched_th],
                        precision=4,
                    )
                    # Include ALL domains present in per_domain_theta for both candidates (including UI CAT!)
                    dom_th_diffs: dict[str, float] = {}
                    for d in active_domains:
                        matched_d = [
                            s for s in matched_th
                            if d in seed_dom_thetas[cid_a].get(s, {}) and d in seed_dom_thetas[cid_b].get(s, {})
                        ]
                        if matched_d:
                            dom_th_diffs[d] = round(
                                sum(seed_dom_thetas[cid_a][s][d] - seed_dom_thetas[cid_b][s][d] for s in matched_d)
                                / len(matched_d),
                                3,
                            )
                else:
                    stats_th = {
                        "n_pairs": 0,
                        "df": 0,
                        "mean_diff": round(th_a_all - th_b_all, 4),
                        "sd_diff": None,
                        "ci95_low": None,
                        "ci95_high": None,
                        "t_stat": None,
                        "p_value": None,
                        "note": "unpaired_seeds_use_welch",
                    }
                    dom_th_diffs = {}
                paired_theta.append({
                    "comparison": f"{sl_a} vs {sl_b} (CAT θ)",
                    "candidate_a": cid_a,
                    "candidate_b": cid_b,
                    "track": "cat_theta",
                    **stats_th,
                    **welch_stats,
                    "domain_diffs": dom_th_diffs,
                })
                if matched_b:
                    stats_pct = _pairwise_paired_test(
                        [seed_obs_pct[cid_a][s] for s in matched_b],
                        [seed_obs_pct[cid_b][s] for s in matched_b],
                    )
                    paired_obs_pct.append({
                        "comparison": f"{sl_a} vs {sl_b} (Observed %)",
                        "candidate_a": cid_a,
                        "candidate_b": cid_b,
                        "track": "observed_pct",
                        **stats_pct,
                    })

            # Track A matched seeds (only when NOT in variable-subset CAT mode & both have UI evaluated on matched seeds)
            if not cat_mode_global:
                matched_a = [s for s in seed_scores_ta[cid_a] if s in seed_scores_ta[cid_b]]
                if matched_a:
                    stats_a = _pairwise_paired_test(
                        [seed_scores_ta[cid_a][s] for s in matched_a],
                        [seed_scores_ta[cid_b][s] for s in matched_a],
                    )
                    dom_diffs_a = {
                        d: round(
                            sum(seed_dom_scores[cid_a][s].get(d, 0.0) - seed_dom_scores[cid_b][s].get(d, 0.0) for s in matched_a)
                            / len(matched_a),
                            2,
                        )
                        for d in active_domains
                    }
                    paired_ta.append({
                        "comparison": f"{sl_a} vs {sl_b} (Track A /{full_max})",
                        "candidate_a": cid_a,
                        "candidate_b": cid_b,
                        "track": "track_a",
                        **stats_a,
                        "domain_diffs": dom_diffs_a,
                    })

    _apply_holm_bonferroni(paired_tb, alpha=0.05)
    _apply_holm_bonferroni(paired_ta, alpha=0.05)
    _apply_holm_bonferroni(paired_theta, alpha=0.05)
    _apply_holm_bonferroni_field(
        paired_theta,
        p_key="welch_p",
        out_p_key="welch_p_holm",
        out_sig_key="welch_holm_significant",
        alpha=0.05,
        require_n_pairs=False,
    )
    _apply_holm_bonferroni(paired_obs_pct, alpha=0.05)
    paired_comparisons = [] if cat_mode_global else (paired_ta + paired_tb)

    # Index paired tests for attribution lookup
    paired_lookup: dict[tuple[str, str, str], dict[str, Any]] = {}
    for pc in (paired_comparisons + paired_theta):
        paired_lookup[(pc["track"], pc["candidate_a"], pc["candidate_b"])] = pc
        paired_lookup[(pc["track"], pc["candidate_b"], pc["candidate_a"])] = pc

    # Model x Harness Attribution: ONLY non-disqualified candidates sharing `model` with distinct `harness`
    # and STRICTLY over matched seeds (skip when n_matched_seeds == 0; compute Track B efficiency strictly from eff_tb!)
    by_model: dict[str, list[dict[str, Any]]] = {}
    for t in eligible_tiers:
        mdl = str(t.get("model", "")).strip()
        if mdl:
            by_model.setdefault(mdl, []).append(t)

    attribution_rows: list[dict[str, Any]] = []
    for mdl, c_list in by_model.items():
        if len(c_list) < 2:
            continue
        ordered = sorted(
            c_list,
            key=lambda t: (
                float((t.get("adaptive_summary") or {}).get("overall_theta", (t.get("adaptive_summary") or {}).get("mean_theta", 0.0)))
                if cat_mode_global
                else float(t["track_b"]["mean"]),
                t["candidate_id"],
            ),
        )
        for i in range(len(ordered)):
            for j in range(i + 1, len(ordered)):
                base, upg = ordered[i], ordered[j]
                if base["harness"] == upg["harness"]:
                    continue
                for trk, mx_tot in (("track_b", non_ui_max), ("track_a", full_max)):
                    if trk == "track_a" and (not base["has_ui"] or not upg["has_ui"]):
                        continue
                    bid, uid = base["candidate_id"], upg["candidate_id"]
                    if trk == "track_a":
                        m_seeds = [s for s in seed_scores_ta[bid] if s in seed_scores_ta[uid]]
                        b_scores = [seed_scores_ta[bid][s] for s in m_seeds]
                        u_scores = [seed_scores_ta[uid][s] for s in m_seeds]
                        t_key = "track_a_points_per_100_tool_calls"
                        k_key = "track_a_points_per_10k_output_tokens"
                    else:
                        m_seeds = [s for s in seed_scores_tb[bid] if s in seed_scores_tb[uid]]
                        b_scores = [seed_scores_tb[bid][s] for s in m_seeds]
                        u_scores = [seed_scores_tb[uid][s] for s in m_seeds]
                        t_key = "track_b_points_per_100_tool_calls"
                        k_key = "track_b_points_per_10k_output_tokens"

                    if not m_seeds:
                        warnings_out.append(
                            f"Skipped model_harness_attribution for model '{mdl}' ({base['harness']} vs {upg['harness']}, {trk}): "
                            "0 matched seeds (no silent unmatched fallback)."
                        )
                        continue

                    sc_base = float(sum(b_scores) / len(b_scores))
                    sc_upg = float(sum(u_scores) / len(u_scores))

                    eff_t_base = _mean_non_none([seed_runs_map[bid][s]["telemetry"].get(t_key) for s in m_seeds])
                    eff_t_upg = _mean_non_none([seed_runs_map[uid][s]["telemetry"].get(t_key) for s in m_seeds])
                    eff_k_base = _mean_non_none([seed_runs_map[bid][s]["telemetry"].get(k_key) for s in m_seeds])
                    eff_k_upg = _mean_non_none([seed_runs_map[uid][s]["telemetry"].get(k_key) for s in m_seeds])

                    if cat_mode_global:
                        mx_field = "max_total" if trk == "track_a" else "non_ui_max"
                        b_mx_m = sum(float(seed_runs_map[bid][s].get(mx_field, mx_tot)) for s in m_seeds) / len(m_seeds)
                        u_mx_m = sum(float(seed_runs_map[uid][s].get(mx_field, mx_tot)) for s in m_seeds) / len(m_seeds)
                        eff_denom = max(1.0, (b_mx_m + u_mx_m) / 2.0)
                    else:
                        eff_denom = max(1.0, float(mx_tot))

                    dp = round(sc_upg - sc_base, 2)
                    d_tools: float | None = round(eff_t_upg - eff_t_base, 2) if (eff_t_upg is not None and eff_t_base is not None) else None
                    d_tok: float | None = round(eff_k_upg - eff_k_base, 2) if (eff_k_upg is not None and eff_k_base is not None) else None
                    pc_match = paired_lookup.get(("cat_theta" if cat_mode_global else trk, bid, uid))
                    if cat_mode_global:
                        th_b_vals = [seed_thetas[bid][s] for s in m_seeds if s in seed_thetas[bid] and s in seed_thetas[uid]]
                        th_u_vals = [seed_thetas[uid][s] for s in m_seeds if s in seed_thetas[bid] and s in seed_thetas[uid]]
                        if th_b_vals and th_u_vals:
                            th_b = float(sum(th_b_vals) / len(th_b_vals))
                            th_u = float(sum(th_u_vals) / len(th_u_vals))
                            d_th: float | None = round(th_u - th_b, 4)
                            dpct = round(100.0 * d_th / 5.5, 2)
                        else:
                            d_th = None
                            dpct = round(100.0 * dp / eff_denom, 2)
                    else:
                        d_th = None
                        dpct = round(100.0 * dp / eff_denom, 2)

                    row: dict[str, Any] = {
                        "model": mdl,
                        "track": trk,
                        "n_matched_seeds": len(m_seeds),
                        "seed_matched": True,
                        "baseline_candidate_id": bid,
                        "baseline_harness": base["harness"],
                        "candidate_id": uid,
                        "harness": upg["harness"],
                        "comparison": f"{mdl}: {upg['harness']} vs {base['harness']} ({trk})",
                        "baseline_score": round(sc_base, 2),
                        "score": round(sc_upg, 2),
                        "delta_points": dp,
                        "delta_pct": dpct,
                        "delta_efficiency": {
                            "pts_per_100_tools": d_tools,
                            "pts_per_10k_out_tok": d_tok,
                        },
                        "delta_pts_per_100_tools": d_tools,
                        "delta_pts_per_10k_out_tok": d_tok,
                    }
                    if cat_mode_global:
                        row["delta_theta"] = d_th
                        op_b = sum(seed_obs_pct[bid][s] for s in m_seeds) / len(m_seeds)
                        op_u = sum(seed_obs_pct[uid][s] for s in m_seeds) / len(m_seeds)
                        row["delta_observed_pct"] = round(op_u - op_b, 2)
                    if pc_match is not None:
                        row["p_value"] = pc_match.get("p_value")
                        row["p_holm"] = pc_match.get("p_holm")
                        row["holm_significant"] = pc_match.get("holm_significant", False)
                    else:
                        row["p_value"] = None
                        row["p_holm"] = None
                        row["holm_significant"] = False
                    attribution_rows.append(row)

    # Assemble cost_summary & run_state metadata BEFORE writing JSON, LEADERBOARD.md, and HTML!
    failed_cost_usd = sum(float(fr.get("cost_usd") or 0.0) for fr in failed_runs)
    rs_cum_cost = float(run_state.get("cumulative_cost_usd") or 0.0)
    cum_cost_usd = max(rs_cum_cost, total_completed_cost_usd + failed_cost_usd)
    max_cost_raw = run_state.get("max_cost_usd")
    max_cost_val = float(max_cost_raw) if isinstance(max_cost_raw, (int, float)) and not isinstance(max_cost_raw, bool) else None
    budget_exceeded = bool(run_state.get("budget_exceeded", False)) or bool(skipped_budget_runs)
    cost_summary: dict[str, Any] = {
        "cumulative_cost_usd": round(cum_cost_usd, 6),
        "max_cost_usd": max_cost_val,
        "budget_exceeded": budget_exceeded,
    }

    inferred_suite = str(run_state.get("suite") or "").strip().lower()
    inferred_sv = str(run_state.get("suite_version") or "").strip()
    if not inferred_suite and records:
        inferred_suite = str(records[0]["scorecard"].get("suite") or "").strip().lower()
    if not inferred_sv and records:
        inferred_sv = str(records[0]["scorecard"].get("suite_version") or "").strip()
    if not inferred_suite and (inferred_sv == "10.0" or is_apex_inputs or any(isinstance(t.get("apex_pillars"), dict) for t in tiers_out)):
        inferred_suite = "apex"
    if not inferred_sv and inferred_suite == "apex":
        inferred_sv = "10.0"
    if not inferred_suite and (inferred_sv == "9.0" or embedded_vis_max_global > 0):
        inferred_suite = "frontier"
    if not inferred_sv and inferred_suite == "frontier":
        inferred_sv = "9.0"
    has_embedded_vis_global = (
        embedded_vis_max_global > 0
        and "UI" not in active_domains
        and any(isinstance(t.get("embedded_visual"), dict) for t in tiers_out)
    )

    summary: dict[str, Any] = {
        "schema_version": "7.0",
        **({"suite": inferred_suite} if inferred_suite else {}),
        **({"suite_version": inferred_sv} if inferred_sv else {}),
        "benchmark": str(run_state.get("benchmark") or f"AIBench-2026 v7.0 ({len(active_domains)}-Domain Multi-Candidate Empirical Suite)"),
        "active_domains": active_domains,
        "non_ui_domains": non_ui_domains,
        "non_ui_max": non_ui_max,
        "full_max": full_max,
        **(
            {
                "has_embedded_visual": True,
                "embedded_visual_max": embedded_vis_max_global,
                "ui_max": embedded_vis_max_global,
            }
            if has_embedded_vis_global
            else {}
        ),
        "n_candidates": len(tiers_out),
        "n_seeds_per_tier": max((t["n_seeds"] for t in tiers_out), default=0),
        "seeds": completed_seeds,
        "tiers": tiers_out,
        "paired_comparisons": paired_comparisons,
        "model_harness_attribution": attribution_rows,
        "n_failed_runs": len(failed_runs),
        "failed_runs": failed_runs,
        "n_skipped_budget_runs": len(skipped_budget_runs),
        "skipped_budget_runs": skipped_budget_runs,
        "cost_summary": cost_summary,
    }
    if run_state.get("config_hash"):
        summary["config_hash"] = str(run_state["config_hash"])
    if configured_seeds and configured_seeds != completed_seeds:
        summary["configured_seeds"] = configured_seeds
    if disqualified_cids:
        summary["disqualified_candidates"] = disqualified_cids
    if warnings_out:
        summary["warnings"] = warnings_out
    if cat_mode_global:
        summary["cat_mode"] = True
        summary["bank_size"] = bank_size_global
        summary["theta_comparisons"] = paired_theta
        summary["observed_pct_comparisons"] = paired_obs_pct
    if isinstance(top_adaptive, dict) and top_adaptive:
        summary["adaptive_summary"] = top_adaptive
    if isinstance(run_state.get("model_transparency_notes"), list):
        summary["model_transparency_notes"] = run_state["model_transparency_notes"]
    if run_state.get("security_case_study") is not None:
        summary["security_case_study"] = run_state["security_case_study"]

    (out_dir / "empirical_summary_v5.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    (out_dir / "LEADERBOARD.md").write_text(
        _build_leaderboard_md(summary),
        encoding="utf-8",
    )
    generate_multi_tier_charts(summary, out_dir)
    return summary
