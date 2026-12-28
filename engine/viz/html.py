"""Zero-Dependency Interactive Dark-Mode HTML Dashboard Renderer for AIBench-2026 (v5–v10 Apex)."""

from __future__ import annotations

import re
from html import escape
from pathlib import Path
from typing import Any

from engine.viz_common import (
    FONT_SANS_CSS,
    V5_DOMAIN_MAP,
    _APEX_ALL_PILLAR_KEYS,
    _APEX_PILLAR_KEYS,
    _FRONTIER_TIER_KEYS,
    _LEVEL_KEYS,
    _extract_bench_version,
    _extract_run_task_entry,
    _extract_run_task_raw_score,
    _fmt_num,
    _fmt_tokens,
    _get_cat_domains_summary,
    _get_cat_tier_metrics,
    _get_single_report_cat_metrics,
    _get_tiers,
    _get_track_a_stats,
    _get_track_b_stats,
    _has_embedded_visual_report,
    _has_embedded_visual_summary,
    _infer_active_domains_report,
    _infer_active_domains_summary,
    _infer_n_seeds,
    _infer_report_maxima,
    _infer_summary_maxima,
    _infer_task_level_bucket,
    _is_apex_v10,
    _is_cat_summary,
    _is_frontier_v9,
    _order_domains,
    _run_col_label,
    _run_has_ui,
    _safe_float,
    _score_bucket_hex,
    _task_sort_key,
    _tier_apex_pillars,
    _tier_frontier_tiers,
    _tier_has_ui,
    _tier_is_disqualified,
    _tier_iso_badge_text,
    _tier_non_ui_levels,
    _tier_style,
)


def _render_single_cat_summary_html(cat_info: dict[str, Any], active_domains: list[str], is_disq: bool) -> str:
    """Render CAT 2PL-IRT summary & per-domain theta breakdown block on single-scorecard HTML."""
    pdt = cat_info.get("pdt") if isinstance(cat_info.get("pdt"), dict) else {}
    ordered_doms = _order_domains(list(pdt.keys())) if pdt else list(active_domains)
    bank_txt = f"{cat_info['items']:.0f} / {cat_info['bank']} ({cat_info['saved_pct']:.1f}% saved)" if cat_info["bank"] > 0 else f"{cat_info['items']:.0f}"
    dom_rows: list[str] = []
    for d in ordered_doms:
        info = pdt.get(d)
        if not isinstance(info, dict):
            continue
        d_th = 0.0 if is_disq else _safe_float(info.get("theta"), 0.0)
        d_se = _safe_float(info.get("se"), 0.0)
        d_n = _safe_float(info.get("n_items"), 0.0)
        conv = "✓" if info.get("converged") else "…"
        reason = escape(str(info.get("stop_reason") or ""))
        dom_rows.append(
            f"<tr><td><strong>{escape(d)}</strong></td>"
            f"<td><strong>{d_th:.3f}</strong> ± {d_se:.3f}</td>"
            f"<td>{d_n:.0f} ({conv})</td><td>{reason or '—'}</td></tr>"
        )
    dom_tbl = ""
    if dom_rows:
        dom_tbl = (
            "<table><thead><tr><th>Domain</th><th>Ability θ ± SE</th><th>Items</th><th>Stop Reason</th></tr></thead>"
            f"<tbody>{''.join(dom_rows)}</tbody></table>"
        )
    return f"""
  <h2>Adaptive 2PL-IRT CAT Summary</h2>
  <div class="cat-banner">
    <span><strong>Mean θ:</strong> {cat_info['theta']:.3f}</span>
    <span><strong>Mean SE:</strong> {cat_info['se']:.3f}</span>
    <span><strong>Items / Bank:</strong> {escape(bank_txt)}</span>
    <span><strong>CAT Rounds:</strong> {cat_info['rounds']:.0f}</span>
    {f"<span><strong>Stopping:</strong> {escape(cat_info['stopping_reason'])}</span>" if cat_info.get('stopping_reason') else ""}
  </div>
  {dom_tbl}"""


def generate_html_dashboard_v5(report: dict[str, Any], svg_text: str, out_html: Path) -> None:
    """Render single-scorecard dark-mode HTML dashboard supporting arbitrary D domains and full-bank/CAT tasks."""
    active_domains = _infer_active_domains_report(report)
    non_ui_domains = [d for d in active_domains if d != "UI"]
    has_embedded_vis = _has_embedded_visual_report(report, active_domains)
    has_ui = (
        ("UI" in active_domains and bool(report.get("has_ui", True)) and report.get("domain_scores", {}).get("UI") is not None)
        or has_embedded_vis
    )
    is_disq = bool(report.get("disqualified", False)) or report.get("isolation_verified") is False
    non_ui_max, full_max, _, _, tasks = _infer_report_maxima(report, active_domains, non_ui_domains, has_ui)
    cat_info = _get_single_report_cat_metrics(report)

    rows_html: list[str] = []
    n_tasks_rendered = 0
    for dom in active_domains:
        zh, en = V5_DOMAIN_MAP.get(dom, ("", dom))
        dom_lbl = f"{zh} / {en}" if zh else en
        d_tasks = tasks.get(dom)
        if isinstance(d_tasks, dict) and d_tasks:
            ordered_tids = sorted(d_tasks.keys(), key=_task_sort_key)
        else:
            ordered_tids = [f"{dom}-L{lv}" for lv in (1, 2, 3, 4)]
        for tid in ordered_tids:
            n_tasks_rendered += 1
            if dom == "UI" and not has_ui:
                rows_html.append(f"<tr><td><strong>{escape(tid)}</strong></td><td>{escape(dom_lbl)}</td><td><span class='na-chip'>N/A</span></td><td>Track B (Non-UI only)</td></tr>")
                continue
            inf = d_tasks.get(tid, {}) if isinstance(d_tasks, dict) else {}
            raw_sc = float(inf.get("raw_score", inf.get("score", 0.0))) if isinstance(inf, dict) else float(inf)
            sc = 0.0 if is_disq else (float(inf.get("score", 0.0)) if isinstance(inf, dict) else float(inf))
            mx = int(inf.get("max_points", 10)) if isinstance(inf, dict) else 10
            det = escape(str(inf.get("detail", "") if isinstance(inf, dict) else ""))
            sc_disp = f"0.00 / {mx} <span class='muted'>(raw {raw_sc:.2f})</span>" if is_disq else f"{sc:.2f} / {mx}"
            rows_html.append(f"<tr><td><strong>{escape(tid)}</strong></td><td>{escape(dom_lbl)}</td><td>{sc_disp}</td><td>{det}</td></tr>")

    status_pill = '<span class="iso-pill iso-fail">DISQUALIFIED</span>' if is_disq else '<span class="iso-pill iso-ok">ISOLATION VERIFIED</span>'
    cat_block = _render_single_cat_summary_html(cat_info, active_domains, is_disq) if cat_info is not None else ""
    track_sub = f"Track B /{non_ui_max} · Track A /{full_max}" if has_ui else f"Track B /{non_ui_max}"
    ver_s = (
        f"v{_extract_bench_version(report)} Apex"
        if _is_apex_v10(report)
        else (f"v{_extract_bench_version(report)} Frontier" if _is_frontier_v9(report) else f"v{_extract_bench_version(report)}")
    )
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>AIBench-2026 {escape(ver_s)} Scorecard - {escape(str(report.get('evaluated_system', 'Agent')))}</title>
<style>
  body {{ background: #060911; color: #e2e8f0; font-family: {FONT_SANS_CSS}; margin: 0; padding: 28px; }}
  .wrap {{ max-width: 1400px; margin: 0 auto; }}
  .head {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; }}
  .svg-card {{ background: #0b1120; border: 1px solid #1e293b; border-radius: 14px; padding: 12px; overflow-x: auto; margin-bottom: 24px; }}
  .svg-card svg {{ width: 100%; height: auto; display: block; }}
  .cat-banner {{ display: flex; flex-wrap: wrap; gap: 18px; background: #0f172a; border: 1px solid #1e293b; border-radius: 10px; padding: 12px 16px; margin-bottom: 14px; font-size: 13px; color: #cbd5e1; }}
  table {{ width: 100%; border-collapse: collapse; background: #0f172a; border-radius: 12px; overflow: hidden; margin-bottom: 20px; }}
  th, td {{ padding: 10px 14px; border-bottom: 1px solid #1e293b; text-align: left; font-size: 13px; }}
  th {{ background: #162033; color: #f8fafc; }}
  .iso-pill {{ display: inline-block; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; }}
  .iso-ok {{ background: rgba(5, 150, 105, 0.22); border: 1px solid #059669; color: #34d399; }}
  .iso-fail {{ background: rgba(220, 38, 38, 0.22); border: 1px solid #dc2626; color: #f87171; }}
  .na-chip {{ display: inline-block; padding: 2px 7px; border-radius: 6px; background: #1e293b; border: 1px dashed #475569; color: #94a3b8; font-weight: 700; font-size: 11px; }}
  .muted {{ color: #94a3b8; font-size: 12px; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="head">
    <h1>{escape(str(report.get('evaluated_system', 'Evaluated Agent')))}</h1>
    {status_pill}
  </div>
  <div class="svg-card">{svg_text}</div>
  {cat_block}
  <h2>{n_tasks_rendered}-Task Objective Breakdown ({track_sub})</h2>
  <table>
    <thead><tr><th>Task ID</th><th>Domain</th><th>Score</th><th>Diagnostics</th></tr></thead>
    <tbody>{''.join(rows_html)}</tbody>
  </table>
</div>
</body>
</html>"""
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(html, encoding="utf-8")


# ============================================================================
# Interactive Multi-Tier HTML Dashboard Helpers
# ============================================================================

def _render_attribution_html(raw_attr: Any) -> str:
    if not raw_attr or not isinstance(raw_attr, list):
        return ""
    is_cat_attr = any(
        isinstance(item, dict) and ("delta_theta" in item or str(item.get("metric", "")).lower() == "theta")
        for item in raw_attr
    )
    rows: list[str] = []
    for item in raw_attr:
        if not isinstance(item, dict):
            continue
        dp_raw = item.get("delta_points")
        dp = _safe_float(dp_raw, 0.0)
        d_th_raw = item.get("delta_theta")
        dpct = _safe_float(item.get("delta_pct"), 0.0)
        deff = item.get("delta_efficiency", {})
        if isinstance(deff, dict):
            dt_t = deff.get("pts_per_100_tools")
            dt_k = deff.get("pts_per_10k_out_tok")
            t_str = f"{float(dt_t):+.2f} pts/100T" if dt_t is not None else "N/A pts/100T"
            k_str = f"{float(dt_k):+.2f} pts/10kTok" if dt_k is not None else "N/A pts/10kTok"
            eff_str = f"{t_str} · {k_str}"
        else:
            eff_str = _fmt_num(deff, "+.2f", "N/A")
        n_m = item.get("n_matched_seeds")
        n_tag = f" <span class='muted'>(N={int(n_m)})</span>" if n_m is not None else ""
        primary_val = _safe_float(d_th_raw, dp) if is_cat_attr and d_th_raw is not None else dp
        cls = "diff-pos" if primary_val > 0 else ("diff-neg" if primary_val < 0 else "muted")
        trk = str(item.get("track", "track_b")).upper().replace("_", " ")
        if is_cat_attr and d_th_raw is not None:
            d_th = _safe_float(d_th_raw, 0.0)
            delta_cell = f"<td><strong class='{cls}'>{d_th:+.3f} θ</strong><div class='sub'>obs {dp:+.2f} pts</div></td>"
        else:
            delta_cell = f"<td><strong class='{cls}'>{dp:+.2f}</strong></td>"
        rows.append(
            "<tr>"
            f"<td><span class='model-pill'>{escape(str(item.get('model', '')))}</span>{n_tag}</td>"
            f"<td>{escape(str(item.get('baseline_harness', '')))} → <strong>{escape(str(item.get('harness', '')))}</strong></td>"
            f"<td><span class='model-pill'>{escape(trk)}</span></td>"
            f"<td>{_safe_float(item.get('baseline_score'), 0.0):.2f} → <strong>{_safe_float(item.get('score'), 0.0):.2f}</strong></td>"
            f"{delta_cell}"
            f"<td><strong class='{cls}'>{dpct:+.2f} pp</strong></td>"
            f"<td>{escape(eff_str)}</td>"
            "</tr>"
        )
    if not rows:
        return ""
    delta_hdr = "Delta θ / Obs Pts" if is_cat_attr else "Delta Points"
    return f"""
  <h2>Model × Harness Attribution Comparison</h2>
  <div class="tbl-wrap">
    <table>
      <thead>
        <tr><th>Model</th><th>Harness Upgrade</th><th>Track</th><th>Score Shift</th><th>{delta_hdr}</th><th>Delta Pct</th><th>Delta Efficiency</th></tr>
      </thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
  </div>"""


def _render_paired_tests_html(
    raw_pc: Any,
    active_domains: list[str],
    heading: str = "Pairwise Paired Two-Tailed t-Tests (Holm-Bonferroni Adjusted)",
    disqualified_cids: list[str] | None = None,
) -> str:
    if not raw_pc:
        return ""
    entries: list[dict[str, Any]] = []
    if isinstance(raw_pc, list):
        entries = [x for x in raw_pc if isinstance(x, dict)]
    elif isinstance(raw_pc, dict):
        entries = [{"comparison": k, **v} for k, v in raw_pc.items() if isinstance(v, dict)]
    if not entries:
        return ""

    has_welch = any(e.get("welch_p") is not None or str(e.get("track", "")).lower() == "cat_theta" for e in entries)
    rows: list[str] = []
    for item in entries:
        comp = str(item.get("comparison", "Comparison"))
        trk = str(item.get("track", "")).lower()
        is_theta_row = trk == "cat_theta"
        if trk == "track_a":
            trk_badge = " <span class='model-pill'>Track A</span>"
        elif trk == "track_b":
            trk_badge = " <span class='model-pill'>Track B</span>"
        elif trk == "cat_theta":
            trk_badge = " <span class='model-pill'>CAT θ</span>"
        else:
            trk_badge = ""

        n_pairs = int(item.get("n_pairs", 0) or 0)
        md_raw = item.get("mean_diff")
        md = _safe_float(md_raw, 0.0)
        sd_raw = item.get("sd_diff")
        ci_lo_raw = item.get("ci95_low")
        ci_hi_raw = item.get("ci95_high")
        t_raw = item.get("t_stat")
        pv_raw = item.get("p_value")
        ph_raw = item.get("p_holm", pv_raw)
        note = str(item.get("note", ""))

        md_fmt = "+.3f" if is_theta_row else "+.2f"
        sd_fmt = ".3f" if is_theta_row else ".2f"
        md_str = _fmt_num(md_raw, md_fmt, "N/A")
        sd_str = _fmt_num(sd_raw, sd_fmt, "N/A")
        if ci_lo_raw is not None and ci_hi_raw is not None:
            ci_str = f"[{float(ci_lo_raw):{md_fmt}}, {float(ci_hi_raw):{md_fmt}}]"
        else:
            ci_str = "N/A"

        if note == "zero_variance_exact_sign_test":
            t_str = "— <span class='sub'>(sign-test)</span>"
        else:
            t_str = _fmt_num(t_raw, "+.3f", "N/A")

        def _fmt_p(val: Any) -> str:
            if val is None:
                return "N/A"
            fv = float(val)
            return f"{fv:.2e}" if 0.0 < fv < 0.0001 else f"{fv:.4f}"

        p_str = _fmt_p(pv_raw)
        ph_str = _fmt_p(ph_raw)
        if note == "zero_variance_exact_sign_test" and pv_raw is not None:
            p_str = f"{p_str}<div class='sub'>exact sign-test</div>"

        if pv_raw is None or n_pairs < 2:
            sig_badge = '<span class="iso-pill iso-ns">N&lt;2 (UNESTIMABLE)</span>'
        else:
            pv = float(pv_raw)
            ph = float(ph_raw) if ph_raw is not None else pv
            holm_sig = bool(item.get("holm_significant", ph < 0.05))
            if holm_sig:
                sig_badge = '<span class="iso-pill iso-ok">HOLM SIG (p&lt;0.05)</span>'
            elif pv < 0.05:
                sig_badge = '<span class="iso-pill iso-warn">NOMINAL (p&lt;0.05)</span>'
            else:
                sig_badge = '<span class="iso-pill iso-ns">NS</span>'

        welch_cell = ""
        if has_welch:
            wp_raw = item.get("welch_p")
            wph_raw = item.get("welch_p_holm")
            wt_raw = item.get("welch_t")
            wdf_raw = item.get("welch_df")
            if wp_raw is not None:
                sub_parts: list[str] = []
                if wph_raw is not None:
                    sub_parts.append(f"Holm {_fmt_p(wph_raw)}")
                if wt_raw is not None:
                    df_tag = f", df={float(wdf_raw):.1f}" if wdf_raw is not None else ""
                    sub_parts.append(f"t={float(wt_raw):+.2f}{df_tag}")
                sub_html = f"<div class='sub'>{' · '.join(sub_parts)}</div>" if sub_parts else ""
                welch_cell = f"<td><strong>{_fmt_p(wph_raw if wph_raw is not None else wp_raw)}</strong>{sub_html}</td>"
            else:
                welch_cell = "<td><span class='muted'>N/A</span></td>"

        dd_raw = item.get("domain_diffs") or {}
        dd_parts: list[str] = []
        if isinstance(dd_raw, dict):
            ordered = [d for d in active_domains if d in dd_raw] + [d for d in dd_raw if d not in active_domains]
            for d in ordered:
                if dd_raw[d] is None:
                    continue
                dv = float(dd_raw[d])
                dc = "diff-pos" if dv > 0 else ("diff-neg" if dv < 0 else "muted")
                dv_fmt = "+.2f" if is_theta_row else "+.1f"
                dd_parts.append(f"<span>{escape(d)} <strong class='{dc}'>{dv:{dv_fmt}}</strong></span>")
        dd_html = " · ".join(dd_parts) if dd_parts else "<span class='muted'>—</span>"
        diff_cls = ("diff-pos" if md > 0 else ("diff-neg" if md < 0 else "muted")) if md_raw is not None else "muted"

        rows.append(
            "<tr>"
            f"<td><strong>{escape(comp)}</strong>{trk_badge}</td>"
            f"<td>{n_pairs}</td>"
            f"<td><strong class='{diff_cls}'>{md_str}</strong></td>"
            f"<td>{sd_str}</td>"
            f"<td>{ci_str}</td>"
            f"<td>{t_str}</td>"
            f"<td>{p_str}</td>"
            f"<td><strong>{ph_str}</strong></td>"
            f"{welch_cell}"
            f"<td>{sig_badge}</td>"
            f"<td class='wrap-cell'>{dd_html}</td>"
            "</tr>"
        )

    welch_hdr = "<th>Welch p (Holm)</th>" if has_welch else ""
    disq_note = ""
    if disqualified_cids:
        disq_list = ", ".join(f"<code>{escape(c)}</code>" for c in disqualified_cids)
        disq_note = (
            f"<div class='meta' style='margin-bottom:10px;'>Excluded globally disqualified candidate(s) from inferential tests &amp; Holm family: {disq_list}.</div>"
        )
    return f"""
  <h2>{heading}</h2>
  {disq_note}
  <div class="tbl-wrap">
    <table>
      <thead>
        <tr>
          <th>Comparison</th><th>N</th><th>Mean Diff</th><th>SD Diff</th>
          <th>95% CI</th><th>t-stat</th><th>p (raw)</th><th>p (Holm)</th>{welch_hdr}<th>Significance</th><th>Domain Diffs</th>
        </tr>
      </thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
  </div>"""


def _render_failure_taxonomy_html(tiers: list[dict[str, Any]]) -> str:
    keys: list[str] = []
    for t in tiers:
        ft = t.get("failure_taxonomy")
        if isinstance(ft, dict):
            for k in ft:
                if k not in keys:
                    keys.append(k)
    if not keys:
        return ""
    rows: list[str] = []
    for ti, t in enumerate(tiers):
        _, hex_col = _tier_style(t, ti)
        sl = escape(str(t.get("short_label") or t.get("candidate_id") or f"C{ti + 1}"))
        ft = t.get("failure_taxonomy") if isinstance(t.get("failure_taxonomy"), dict) else {}
        cells = []
        for k in keys:
            cnt = int(ft.get(k, 0))
            cls = "iso-fail" if (cnt > 0 and k != "full_pass") else ("iso-ok" if (cnt > 0 and k == "full_pass") else "muted")
            cells.append(f"<td><span class='{cls}'>{cnt}</span></td>")
        rows.append(f"<tr><td><span class='tier-pill' style='border-color:{hex_col};color:{hex_col}'>{sl}</span></td>{''.join(cells)}</tr>")

    hdrs = "".join(f"<th>{escape(k)}</th>" for k in keys)
    return f"""
  <h2>Failure Taxonomy Matrix</h2>
  <div class="tbl-wrap">
    <table>
      <thead><tr><th>Candidate</th>{hdrs}</tr></thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
  </div>"""


def _render_cat_frontier_html(
    summary: dict[str, Any],
    tiers: list[dict[str, Any]],
    cat_domains: list[str],
) -> str:
    """Render 2PL-IRT CAT Frontier table, Per-Domain theta ± SE table (including UI CAT), and interactive item trajectories."""
    bank_size = int(summary.get("bank_size") or max((_get_cat_tier_metrics(t, summary)["bank"] for t in tiers), default=0))
    cat_rows: list[str] = []
    dom_th_rows: list[str] = []
    traj_rows: list[str] = []

    for ti, tier in enumerate(tiers):
        _, hex_col = _tier_style(tier, ti)
        is_disq = _tier_is_disqualified(tier)
        sl = escape(str(tier.get("short_label") or tier.get("candidate_id") or f"C{ti + 1}"))
        badge = f'<span class="tier-pill" style="border-color:{hex_col};color:{hex_col}">{sl}</span>'
        cm = _get_cat_tier_metrics(tier, summary)
        ad = tier.get("adaptive_summary") if isinstance(tier.get("adaptive_summary"), dict) else {}
        ci_th_raw = ad.get("theta_ci95_halfwidth")
        sd_th_raw = cm["sd_theta"]
        th_sd_part = f" ± {float(sd_th_raw):.3f}" if sd_th_raw is not None else " <span class='muted'>(SD N/A)</span>"
        th_ci_part = f"95% CI ±{float(ci_th_raw):.3f}" if ci_th_raw is not None else "95% CI N/A (N&lt;2)"
        se_prop_part = f"<div class='sub'>prop: {cm['se_prop']:.3f}</div>" if cm.get("se_prop") is not None else ""
        iso_txt, _, _ = _tier_iso_badge_text(tier)
        iso_pill = (
            '<span class="iso-pill iso-fail">DISQUALIFIED</span>'
            if is_disq
            else f'<span class="iso-pill iso-ok">{escape(iso_txt)}</span>'
        )
        bnk_i = cm["bank"] or bank_size
        cat_rows.append(
            "<tr>"
            f"<td>{badge}</td>"
            f"<td><strong>{cm['theta']:.3f}</strong>{th_sd_part}<div class='sub'>{th_ci_part}</div></td>"
            f"<td>{cm['se']:.3f}{se_prop_part}</td>"
            f"<td><strong>{cm['obs_pct']:.1f}%</strong></td>"
            f"<td>{cm['items']:.1f} / {bnk_i}</td>"
            f"<td><strong>{cm['saved_pct']:.1f}%</strong></td>"
            f"<td>{cm['rounds']:.1f}</td>"
            f"<td>{iso_pill}</td>"
            "</tr>"
        )

        pdt = cm["pdt"]
        d_cells: list[str] = []
        for dom in cat_domains:
            d_info = pdt.get(dom)
            if dom == "UI" and not _tier_has_ui(tier) and not isinstance(d_info, dict):
                d_cells.append("<td><span class='na-chip' title='Track B only — UI not evaluated'>N/A</span></td>")
            elif isinstance(d_info, dict):
                conv_tag = "✓" if d_info.get("converged") else "…"
                archs = ", ".join(str(a) for a in (d_info.get("archetypes_covered") or []))
                tip = escape(f"stop={d_info.get('stop_reason', '')}; n={d_info.get('n_items', 0)}; archetypes=[{archs}]")
                d_cells.append(
                    f"<td title='{tip}'><strong>{_safe_float(d_info.get('theta'), 0.0):.2f}</strong> "
                    f"<span class='muted'>±{_safe_float(d_info.get('se'), 0.0):.2f} ({_safe_float(d_info.get('n_items'), 0.0):.1f}{conv_tag})</span></td>"
                )
            else:
                d_cells.append("<td><span class='muted'>—</span></td>")
        dom_th_rows.append(f"<tr><td>{badge}</td>{''.join(d_cells)}<td><strong>{cm['theta']:.3f}</strong></td></tr>")

        # Collect interactive item trajectories from runs (including UI & UI-C* when present!)
        seen_run_traj = False
        for r_idx, run in enumerate(tier.get("runs", [])):
            r_disq = bool(run.get("disqualified", False)) or run.get("isolation_verified") is False
            r_ad = run.get("adaptive_summary") if isinstance(run.get("adaptive_summary"), dict) else {}
            r_pdt = r_ad.get("per_domain_theta") if isinstance(r_ad.get("per_domain_theta"), dict) else {}
            seed_lbl = escape(str(run.get("seed", f"s{r_idx + 1}")))
            run_doms = _order_domains(list(cat_domains) + [d for d in r_pdt if d not in cat_domains])
            for dom in run_doms:
                d_obj = r_pdt.get(dom)
                if not isinstance(d_obj, dict):
                    continue
                traj = d_obj.get("trajectory")
                if not isinstance(traj, list):
                    continue
                for step_i, step in enumerate(traj, start=1):
                    if not isinstance(step, dict):
                        continue
                    seen_run_traj = True
                    tid = str(step.get("item_id") or step.get("task_id") or "")
                    arch = str(step.get("archetype", ""))
                    b_v = _safe_float(step.get("b", step.get("difficulty_b", step.get("difficulty"))), 0.0)
                    a_v = _safe_float(step.get("a", step.get("discrimination_a", step.get("discrimination"))), 1.0)
                    raw_sc_v = _safe_float(step.get("raw_score", step.get("score")), 0.0)
                    sc_v = 0.0 if r_disq else _safe_float(step.get("score"), 0.0)
                    mx_v = _safe_float(step.get("max_points"), 10.0)
                    th_after = 0.0 if r_disq else _safe_float(step.get("theta_after", step.get("theta")), 0.0)
                    se_after = _safe_float(step.get("se_after", step.get("se")), 0.0)
                    rd_num = int(step.get("round") or step_i)
                    bg = "#7f1d1d" if r_disq else _score_bucket_hex(sc_v / max(1.0, mx_v))
                    tip_attr = f" title='DISQUALIFIED (raw {raw_sc_v:.1f}/{mx_v:.0f})'" if r_disq else ""
                    traj_rows.append(
                        f"<tr data-cand='{sl}' data-dom='{escape(dom)}'>"
                        f"<td>{badge}</td><td><code>{seed_lbl}</code></td><td>{escape(dom)}</td><td>R{rd_num}</td>"
                        f"<td><strong>{escape(tid)}</strong></td><td><span class='model-pill'>{escape(arch)}</span></td>"
                        f"<td>b={b_v:.1f} · a={a_v:.2f}</td>"
                        f"<td{tip_attr}><span class='score-chip' style='background:{bg}'>{sc_v:.1f}/{mx_v:.0f}</span></td>"
                        f"<td><strong>{th_after:.3f}</strong> ± {se_after:.3f}</td>"
                        "</tr>"
                    )
        if not seen_run_traj and pdt:
            agg_doms = _order_domains(list(cat_domains) + [d for d in pdt if d not in cat_domains])
            for dom in agg_doms:
                d_obj = pdt.get(dom)
                if not isinstance(d_obj, dict):
                    continue
                for step_i, step in enumerate(d_obj.get("trajectory") or [], start=1):
                    if not isinstance(step, dict):
                        continue
                    tid = str(step.get("item_id") or step.get("task_id") or "")
                    arch = str(step.get("archetype", ""))
                    b_v = _safe_float(step.get("b", step.get("difficulty_b", step.get("difficulty"))), 0.0)
                    a_v = _safe_float(step.get("a", step.get("discrimination_a", step.get("discrimination"))), 1.0)
                    raw_sc_v = _safe_float(step.get("raw_score", step.get("score")), 0.0)
                    sc_v = 0.0 if is_disq else _safe_float(step.get("score"), 0.0)
                    mx_v = _safe_float(step.get("max_points"), 10.0)
                    th_after = 0.0 if is_disq else _safe_float(step.get("theta_after", step.get("theta")), 0.0)
                    se_after = _safe_float(step.get("se_after", step.get("se")), 0.0)
                    rd_num = int(step.get("round") or step_i)
                    bg = "#7f1d1d" if is_disq else _score_bucket_hex(sc_v / max(1.0, mx_v))
                    tip_attr = f" title='DISQUALIFIED (raw {raw_sc_v:.1f}/{mx_v:.0f})'" if is_disq else ""
                    traj_rows.append(
                        f"<tr data-cand='{sl}' data-dom='{escape(dom)}'>"
                        f"<td>{badge}</td><td><code>agg</code></td><td>{escape(dom)}</td><td>R{rd_num}</td>"
                        f"<td><strong>{escape(tid)}</strong></td><td><span class='model-pill'>{escape(arch)}</span></td>"
                        f"<td>b={b_v:.1f} · a={a_v:.2f}</td>"
                        f"<td{tip_attr}><span class='score-chip' style='background:{bg}'>{sc_v:.1f}/{mx_v:.0f}</span></td>"
                        f"<td><strong>{th_after:.3f}</strong> ± {se_after:.3f}</td>"
                        "</tr>"
                    )

    dom_hdrs = "".join(f"<th>{escape(d)}</th>" for d in cat_domains)
    traj_block = ""
    if traj_rows:
        traj_block = f"""
  <h2>Interactive CAT Item Administration Trajectory</h2>
  <div class="toolbar">
    <input class="search-inp" id="trajFilterInp" type="text" placeholder="Filter trajectory (candidate, domain, or archetype)" oninput="filterCatTraj()"/>
  </div>
  <div class="tbl-wrap" style="max-height: 440px; overflow-y: auto;">
    <table id="catTrajTable">
      <thead><tr><th>Candidate</th><th>Seed</th><th>Domain</th><th>Round</th><th>Item ID</th><th>Archetype</th><th>IRT Params</th><th>Score</th><th>Post-Item θ ± SE</th></tr></thead>
      <tbody>{''.join(traj_rows)}</tbody>
    </table>
  </div>"""

    return f"""
  <h2>Adaptive 2PL-IRT CAT Ability Frontier (θ ∈ [0.0, 5.5] · Bank={bank_size} Items)</h2>
  <div class="tbl-wrap">
    <table>
      <thead><tr><th>Candidate</th><th>Mean θ ± SD</th><th>Mean SE</th><th>Observed %</th><th>Items / Bank</th><th>Tasks Saved %</th><th>CAT Rounds</th><th>Isolation</th></tr></thead>
      <tbody>{''.join(cat_rows)}</tbody>
    </table>
  </div>

  <h2>Per-Domain 2PL-IRT Ability Breakdown (θ ± SE &amp; Item Count)</h2>
  <div class="tbl-wrap">
    <table>
      <thead><tr><th>Candidate</th>{dom_hdrs}<th>Mean θ</th></tr></thead>
      <tbody>{''.join(dom_th_rows)}</tbody>
    </table>
  </div>
{traj_block}"""


def _render_adaptive_irt_html(
    summary: dict[str, Any],
    tiers: list[dict[str, Any]],
    cat_domains: list[str] | None = None,
) -> str:
    if _is_cat_summary(summary, tiers):
        active_doms = _infer_active_domains_summary(summary)
        non_ui_doms = [d for d in active_doms if d != "UI"]
        doms = cat_domains or _get_cat_domains_summary(summary, tiers, active_doms, non_ui_doms)
        return _render_cat_frontier_html(summary, tiers, doms)

    rows: list[str] = []
    for ti, tier in enumerate(tiers):
        ad = tier.get("adaptive_summary") or tier.get("adaptive_frontier")
        if not isinstance(ad, dict) or not ad:
            continue
        _, hex_col = _tier_style(tier, ti)
        sl = escape(str(tier.get("short_label") or tier.get("candidate_id") or f"C{ti + 1}"))
        theta = _safe_float(ad.get("theta_mean", ad.get("ability_theta")), 0.0)
        se = _safe_float(ad.get("se_mean", ad.get("se_theta")), 0.0)
        items = _safe_float(ad.get("items_administered_mean", ad.get("items_administered")), 0.0)
        acc = _safe_float(ad.get("accuracy_mean", ad.get("accuracy")), 0.0)
        frontier = _safe_float(ad.get("frontier_difficulty_mean", ad.get("frontier_difficulty")), theta)
        reason = escape(str(ad.get("stopping_reason", "convergence")))
        rows.append(
            "<tr>"
            f"<td><span class='tier-pill' style='border-color:{hex_col};color:{hex_col}'>{sl}</span></td>"
            f"<td><strong>{theta:+.3f}</strong> ± {se:.3f}</td>"
            f"<td>{frontier:+.3f}</td>"
            f"<td>{items:.1f}</td>"
            f"<td>{acc * 100.0 if acc <= 1.0 else acc:.1f}%</td>"
            f"<td>{reason}</td>"
            "</tr>"
        )
    top_ad = summary.get("adaptive_summary")
    if not rows and isinstance(top_ad, dict) and top_ad:
        for cid, ad in top_ad.items():
            if not isinstance(ad, dict):
                continue
            theta = _safe_float(ad.get("theta_mean", ad.get("ability_theta")), 0.0)
            se = _safe_float(ad.get("se_mean", ad.get("se_theta")), 0.0)
            items = _safe_float(ad.get("items_administered_mean", ad.get("items_administered")), 0.0)
            acc = _safe_float(ad.get("accuracy_mean", ad.get("accuracy")), 0.0)
            frontier = _safe_float(ad.get("frontier_difficulty_mean", ad.get("frontier_difficulty")), theta)
            reason = escape(str(ad.get("stopping_reason", "convergence")))
            rows.append(
                f"<tr><td><strong>{escape(str(cid))}</strong></td><td>{theta:+.3f} ± {se:.3f}</td><td>{frontier:+.3f}</td><td>{items:.1f}</td><td>{acc * 100.0 if acc <= 1.0 else acc:.1f}%</td><td>{reason}</td></tr>"
            )
    if not rows:
        return ""
    return f"""
  <h2>Adaptive IRT Frontier Summary (θ Ability &amp; Stopping Convergence)</h2>
  <div class="tbl-wrap">
    <table>
      <thead><tr><th>Candidate</th><th>Ability θ ± SE</th><th>Frontier Difficulty</th><th>Items Administered</th><th>Item Accuracy</th><th>Stopping Criterion</th></tr></thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
  </div>"""


def _render_multi_tier_html_v5(summary: dict[str, Any], svg_text: str, out_html: Path) -> None:
    """Render full interactive dark-mode v7.0 HTML dashboard."""
    tiers = _get_tiers(summary)
    active_domains = _infer_active_domains_summary(summary)
    non_ui_domains = [d for d in active_domains if d != "UI"]
    is_apex = _is_apex_v10(summary)
    is_frontier = _is_frontier_v9(summary)
    has_embedded_vis = _has_embedded_visual_summary(summary, tiers, active_domains)
    has_any_ui = ("UI" in active_domains or has_embedded_vis) and any(_tier_has_ui(t) for t in tiers)
    has_mixed_tracks = has_any_ui and any(not _tier_has_ui(t) for t in tiers)
    cat_mode = _is_cat_summary(summary, tiers)
    use_apex_pillars = is_apex and not cat_mode
    use_frontier_tiers = is_frontier and not cat_mode
    lb_tier_keys = (
        (list(_APEX_ALL_PILLAR_KEYS) if has_any_ui else list(_APEX_PILLAR_KEYS))
        if use_apex_pillars
        else (list(_FRONTIER_TIER_KEYS) if use_frontier_tiers else list(_LEVEL_KEYS))
    )
    cat_domains = _get_cat_domains_summary(summary, tiers, active_domains, non_ui_domains) if cat_mode else non_ui_domains
    bank_size = int(summary.get("bank_size") or max((_get_cat_tier_metrics(t, summary)["bank"] for t in tiers), default=0))
    d_cnt = len(active_domains)
    non_ui_max, full_max, dom_max_map = _infer_summary_maxima(summary, tiers, active_domains, non_ui_domains, cat_mode)
    n_seeds = _infer_n_seeds(tiers)
    ver = _extract_bench_version(summary)
    bench_title = escape(str(summary.get("benchmark", f"AIBench-2026 v{ver} Multi-Domain Empirical Suite")))
    disq_cids = [str(c) for c in (summary.get("disqualified_candidates") or [])]

    lb_rows: list[str] = []
    dom_rows: list[str] = []
    run_cols: list[tuple[dict[str, Any], int, dict[str, Any], str]] = []

    for ti, tier in enumerate(tiers):
        _, hex_col = _tier_style(tier, ti)
        is_disq = _tier_is_disqualified(tier)
        tb = _get_track_b_stats(tier, non_ui_domains)
        ta = _get_track_a_stats(tier)
        cm = _get_cat_tier_metrics(tier, summary) if cat_mode else None
        tel = tier.get("telemetry", {})
        lv_map = (
            _tier_apex_pillars(tier, active_domains)
            if use_apex_pillars
            else (_tier_frontier_tiers(tier, active_domains) if use_frontier_tiers else _tier_non_ui_levels(tier, non_ui_domains))
        )
        sl = escape(str(tier.get("short_label") or tier.get("candidate_id") or f"C{ti + 1}"))
        lbl = escape(str(tier.get("label", "")))
        mdl = escape(str(tier.get("model", "")))
        hrn = escape(str(tier.get("harness", "")))
        pills = "".join(f"<span class='model-pill'>{x}</span>" for x in (mdl, hrn) if x)
        badge = f'<span class="tier-pill" style="border-color:{hex_col};color:{hex_col}">{sl}</span>'

        n_seeds_t = int(tier.get("n_seeds", len(tier.get("runs", []))))
        tb_m = 0.0 if is_disq else _safe_float(tb.get("mean"), 0.0)
        tb_s_raw = 0.0 if is_disq else tb.get("std")
        tb_ci_raw = 0.0 if is_disq else tb.get("ci95_halfwidth")
        tb_sd_part = f" ± {float(tb_s_raw):.2f}" if tb_s_raw is not None else " <span class='muted'>(SD N/A)</span>"
        tb_ci_part = f"95% CI ±{float(tb_ci_raw):.2f}" if tb_ci_raw is not None else "95% CI N/A (N&lt;2)"
        tb_pct_m = 0.0 if is_disq else _safe_float(tb.get("pct_mean"), 0.0)
        tb_cell = (
            f"<td data-sort='{tb_m:.4f}'><strong>{tb_m:.2f}</strong>{tb_sd_part}"
            f"<div class='sub'>{tb_pct_m:.2f}% · {tb_ci_part}</div></td>"
        )

        ta_cell = ""
        if has_any_ui:
            if is_disq and ta is not None:
                ta_cell = "<td data-sort='0.0'><strong>0.00 ± 0.00</strong><div class='sub'>DISQUALIFIED</div></td>"
            elif ta is not None:
                ta_m = _safe_float(ta.get("mean"), 0.0)
                ta_s_raw = ta.get("std")
                ta_ci_raw = ta.get("ci95_halfwidth")
                ta_sd_part = f" ± {float(ta_s_raw):.2f}" if ta_s_raw is not None else " <span class='muted'>(SD N/A)</span>"
                ta_ci_part = f"95% CI ±{float(ta_ci_raw):.2f}" if ta_ci_raw is not None else "95% CI N/A (N&lt;2)"
                ta_cell = (
                    f"<td data-sort='{ta_m:.4f}'><strong>{ta_m:.2f}</strong>{ta_sd_part}"
                    f"<div class='sub'>{_safe_float(ta.get('pct_mean'), 0.0):.2f}% · {ta_ci_part}</div></td>"
                )
            else:
                ta_cell = "<td data-sort='NaN'><span class='na-chip' title='Track B Non-UI only'>N/A</span><div class='sub'>Track B only</div></td>"

        theta_cell = ""
        if cm is not None:
            th_v = 0.0 if is_disq else cm["theta"]
            th_sd = 0.0 if is_disq else cm["sd_theta"]
            th_sd_txt = f" ± {float(th_sd):.3f}" if th_sd is not None else " <span class='muted'>(N=1)</span>"
            se_sub = (
                f"SE(p) {cm['se_prop']:.3f}"
                if cm.get("se_prop") is not None
                else ("DISQ" if is_disq else f"SE {cm['se']:.3f}")
            )
            theta_cell = (
                f"<td data-sort='{th_v:.4f}'><strong>{th_v:.3f}</strong>{th_sd_txt}"
                f"<div class='sub'>{se_sub}</div></td>"
            )

        lv_cell_parts: list[str] = []
        for lk in lb_tier_keys:
            info = lv_map.get(lk) or {}
            if info.get("pct_mean") is None or int(info.get("max_points", 1) or 0) == 0:
                lv_cell_parts.append("<td data-sort='NaN'><span class='na-chip' title='No items administered in this band'>-</span></td>")
            else:
                pm_v = 0.0 if is_disq else _safe_float(info.get("pct_mean"), 0.0)
                ps_raw = 0.0 if is_disq else info.get("pct_std")
                ps_part = f" <span class='muted'>±{float(ps_raw):.1f}</span>" if ps_raw is not None else ""
                lv_cell_parts.append(f"<td data-sort='{pm_v:.4f}'>{pm_v:.1f}%{ps_part}</td>")
        lv_cells = "".join(lv_cell_parts)

        iso_txt, _, _ = _tier_iso_badge_text(tier)
        pass_rate = float(tier.get("isolation_pass_rate", 0.0 if is_disq else 1.0))
        if is_disq:
            iso_cell = "<td data-sort='0'><span class='iso-pill iso-fail'>DISQUALIFIED</span></td>"
        elif pass_rate < 1.0:
            iso_cell = f"<td data-sort='{pass_rate:.4f}'><span class='iso-pill iso-warn'>{escape(iso_txt)} ({pass_rate*100:.0f}%)</span></td>"
        else:
            iso_cell = "<td data-sort='1'><span class='iso-pill iso-ok'>VERIFIED (100%)</span></td>"

        turns_m = _safe_float(tel.get("model_turns_mean"), 0.0)
        tools_m = _safe_float(tel.get("tool_calls_mean"), 0.0)
        out_tok_m = _safe_float(tel.get("output_tokens_mean"), 0.0)
        p100_raw = tel.get("points_per_100_tool_calls_mean")
        p10k_raw = tel.get("points_per_10k_output_tokens_mean")
        if is_disq:
            p100_cell = "<td data-sort='0.0'><strong>0.00</strong></td>"
            p10k_cell = "<td data-sort='0.0'><strong>0.00</strong></td>"
        else:
            if p100_raw is None:
                p100_cell = "<td data-sort='NaN'><span class='na-chip' title='0 tool calls'>N/A</span></td>"
            else:
                p100_v = _safe_float(p100_raw, 0.0)
                p100_cell = f"<td data-sort='{p100_v:.4f}'><strong>{p100_v:.2f}</strong></td>"
            if p10k_raw is None:
                p10k_cell = "<td data-sort='NaN'><span class='na-chip' title='0 output tokens'>N/A</span></td>"
            else:
                p10k_v = _safe_float(p10k_raw, 0.0)
                p10k_cell = f"<td data-sort='{p10k_v:.4f}'><strong>{p10k_v:.2f}</strong></td>"

        tracks_attr = "track_a track_b" if ta is not None else "track_b"
        track_attr = "track_a" if ta is not None else "track_b"

        lb_rows.append(
            f"<tr data-track='{track_attr}' data-tracks='{tracks_attr}'>"
            f"<td>{badge}<div class='sub'>{lbl}</div><div class='models-row'>{pills}</div></td>"
            f"<td data-sort='{n_seeds_t}'>{n_seeds_t}</td>"
            f"{theta_cell}{tb_cell}{ta_cell}{lv_cells}"
            f"<td data-sort='{turns_m:.4f}'>{turns_m:.1f}</td>"
            f"<td data-sort='{tools_m:.4f}'>{tools_m:.1f}</td>"
            f"<td data-sort='{out_tok_m:.4f}'>{_fmt_tokens(out_tok_m)}</td>"
            f"{p100_cell}{p10k_cell}{iso_cell}"
            "</tr>"
        )

        dom_cells: list[str] = []
        for dom in active_domains:
            if dom == "UI" and not _tier_has_ui(tier):
                dom_cells.append("<td><span class='na-chip'>N/A</span></td>")
            elif is_disq:
                dom_cells.append("<td><span class='diff-neg'>0.00</span></td>")
            else:
                d_obj = tier.get("domains", {}).get(dom)
                if isinstance(d_obj, dict):
                    ds_raw = d_obj.get("std")
                    ds_part = f" <span class='muted'>±{float(ds_raw):.2f}</span>" if ds_raw is not None else ""
                    dom_cells.append(f"<td>{_safe_float(d_obj.get('mean'), 0.0):.2f}{ds_part}</td>")
                else:
                    dom_cells.append("<td>0.00</td>")
        tb_dom_disp = f"<strong>{tb_m:.2f}" + (f" ± {float(tb_s_raw):.2f}</strong>" if tb_s_raw is not None else "</strong> <span class='muted'>(SD N/A)</span>")
        ta_dom_td = ""
        if has_any_ui:
            if ta is not None and not is_disq:
                tas = ta.get("std")
                ta_dom_disp = f"<strong>{_safe_float(ta.get('mean'), 0.0):.2f}" + (f" ± {float(tas):.2f}</strong>" if tas is not None else "</strong> <span class='muted'>(SD N/A)</span>")
            elif is_disq:
                ta_dom_disp = "<span class='diff-neg'>DISQ</span>"
            else:
                ta_dom_disp = "<span class='na-chip'>N/A</span>"
            ta_dom_td = f"<td>{ta_dom_disp}</td>"
        dom_rows.append(
            f"<tr><td>{badge}</td>{''.join(dom_cells)}<td>{tb_dom_disp}</td>{ta_dom_td}</tr>"
        )

        for r_idx, run in enumerate(tier.get("runs", [])):
            run_cols.append((tier, ti, run, _run_col_label(tier, r_idx, run)))

    dom_headers = "".join(f"<th>{escape(d)}</th>" for d in active_domains)
    run_headers_html = [
        f'<th title="{escape(str(run.get("evaluated_system", col_lbl)))}" style="border-bottom: 2px solid {_tier_style(tier, ti)[1]}">{escape(col_lbl)}</th>'
        for tier, ti, run, col_lbl in run_cols
    ]

    # Collect observed task rows (supports dynamic CAT subsets without fabricating skipped items)
    has_adaptive_runs = cat_mode or any(
        str(r.get("mode", "")).lower() in ("adaptive", "cat_2pl_mfi") or isinstance(r.get("adaptive_summary"), dict)
        for _, _, r, _ in run_cols
    )
    task_rows_html: list[str] = []
    total_matrix_tasks = 0
    for dom in active_domains:
        zh = V5_DOMAIN_MAP.get(dom, ("", ""))[0]
        dom_cell = f"<td title='{escape(zh)}'>{escape(dom)}</td>"
        observed_tids_map: dict[str, int] = {}
        for _, _, run, _ in run_cols:
            d_map = run.get("tasks", {}).get(dom)
            if isinstance(d_map, dict):
                for tid_k, t_obj in d_map.items():
                    mx_v = int(t_obj.get("max_points", 10)) if isinstance(t_obj, dict) else 10
                    observed_tids_map.setdefault(str(tid_k), mx_v)

        if has_adaptive_runs and observed_tids_map:
            ordered_tids = sorted(observed_tids_map.keys(), key=_task_sort_key)
        elif observed_tids_map and any(
            str(t).upper().startswith("APEX-") or (not re.search(r"-L[1-4]$", t))
            for t in observed_tids_map
        ):
            ordered_tids = sorted(observed_tids_map.keys(), key=_task_sort_key)
        else:
            ordered_tids = [f"{dom}-L{lv}" for lv in (1, 2, 3, 4)]
            for lv in (1, 2, 3, 4):
                observed_tids_map.setdefault(f"{dom}-L{lv}", lv * 10)

        for tid in ordered_tids:
            total_matrix_tasks += 1
            max_pts = observed_tids_map.get(tid, 10)
            lv_tag = _infer_task_level_bucket(tid, float(max_pts))
            run_cells: list[str] = []
            for tier, _, run, _ in run_cols:
                r_disq = bool(run.get("disqualified", False)) or run.get("isolation_verified") is False
                r_adapt = str(run.get("mode", "")).lower() in ("adaptive", "cat_2pl_mfi") or isinstance(run.get("adaptive_summary"), dict)
                d_tasks = run.get("tasks", {}).get(dom) if isinstance(run.get("tasks"), dict) else None
                if dom == "UI" and not _run_has_ui(tier, run):
                    run_cells.append('<td title="Track B only — UI not evaluated"><span class="na-chip">N/A</span></td>')
                elif r_adapt and (not isinstance(d_tasks, dict) or tid not in d_tasks):
                    run_cells.append('<td title="Skipped by Adaptive CAT"><span class="na-chip">SKIP</span></td>')
                else:
                    sc, mx, detail = _extract_run_task_entry(run, dom, tid, max_pts)
                    if r_disq:
                        raw_sc = _extract_run_task_raw_score(run, dom, tid, sc)
                        disp_sc = 0.0
                        bg = "#7f1d1d"
                        tip_prefix = f"DISQUALIFIED (effective 0.0; raw pre-disq {raw_sc:.2f}/{mx})"
                        tip = escape(f"{tip_prefix} | {detail}" if detail else tip_prefix)
                    else:
                        disp_sc = sc
                        bg = _score_bucket_hex(sc / max(1.0, float(mx)))
                        tip = escape(detail or f"{sc:.2f}/{mx}")
                    run_cells.append(f'<td title="{tip}"><span class="score-chip" style="background:{bg}">{disp_sc:.1f}</span></td>')
            task_rows_html.append(f"<tr data-level='{lv_tag}' data-domain='{escape(dom)}'><td><strong>{escape(tid)}</strong></td>{dom_cell}<td>{max_pts}</td>{''.join(run_cells)}</tr>")

    trk_b_footer: list[str] = []
    trk_a_footer: list[str] = []
    iso_footer: list[str] = []
    for tier, _, run, _ in run_cols:
        r_disq = bool(run.get("disqualified", False)) or run.get("isolation_verified") is False
        b_val = 0.0 if r_disq else float(run.get("track_b_total", run.get("non_ui_total", 0.0)) or 0.0)
        obs_sub = f"<div class='sub'>{float(run.get('observed_pct', 0.0)):.1f}%</div>" if cat_mode else ""
        trk_b_footer.append(f"<td><strong>{b_val:.1f}</strong>{obs_sub}</td>")
        if has_any_ui:
            if _run_has_ui(tier, run):
                a_val = 0.0 if r_disq else float(run.get("track_a_total", run.get("grand_total", 0.0)) or 0.0)
                trk_a_footer.append(f"<td><strong>{a_val:.1f}</strong></td>")
            else:
                trk_a_footer.append('<td><span class="na-chip">N/A</span></td>')
        iso_footer.append(
            '<td><span class="iso-pill iso-fail">DISQ</span></td>'
            if r_disq
            else '<td><span class="iso-pill iso-ok">OK</span></td>'
        )

    attr_html = _render_attribution_html(summary.get("model_harness_attribution"))
    theta_pc_html = (
        _render_paired_tests_html(
            summary.get("theta_comparisons"),
            active_domains,
            heading="Pairwise CAT Ability (θ) Comparisons (Paired &amp; SE-Propagated Welch)",
            disqualified_cids=disq_cids,
        )
        if cat_mode
        else ""
    )
    paired_html = _render_paired_tests_html(
        summary.get("paired_comparisons"),
        active_domains,
        disqualified_cids=disq_cids,
    )
    tax_html = _render_failure_taxonomy_html(tiers)
    adapt_html = _render_adaptive_irt_html(summary, tiers, cat_domains)

    warnings_raw = summary.get("warnings") or []
    warnings_html = ""
    if isinstance(warnings_raw, list) and warnings_raw:
        warnings_html = (
            "<div class='warn-card'><strong>Statistical &amp; Evaluation Warnings</strong><ul>"
            + "".join(f"<li>{escape(str(w))}</li>" for w in warnings_raw)
            + "</ul></div>"
        )

    notes_raw = summary.get("model_transparency_notes") or []
    notes_html = ""
    if isinstance(notes_raw, list) and notes_raw:
        notes_html = "<h2>Audit &amp; Methodology Notes</h2><div class='info-card'><ul>" + "".join(
            f"<li>{escape(str(n))}</li>" for n in notes_raw
        ) + "</ul></div>"

    cost_sum = summary.get("cost_summary")
    cost_part = ""
    if isinstance(cost_sum, dict) and float(cost_sum.get("cumulative_cost_usd") or 0.0) > 0.0:
        cap_s = f" / cap ${float(cost_sum['max_cost_usd']):.2f}" if cost_sum.get("max_cost_usd") is not None else ""
        cost_part = f" · Spend: ${float(cost_sum['cumulative_cost_usd']):.4f}{cap_s}"

    if cat_mode:
        meta_line = (
            f"{len(tiers)} Candidates · N={n_seeds} Seeds ({len(run_cols)} Runs) · {d_cnt} Active Domains · CAT 2PL-IRT Mode (Bank={bank_size} Items){cost_part}"
        )
    elif has_any_ui:
        meta_line = (
            f"{len(tiers)} Candidates · N={n_seeds} Seeds ({len(run_cols)} Runs) · {d_cnt} Active Domains · {total_matrix_tasks} Tasks (Track B /{non_ui_max} · Track A /{full_max}){cost_part}"
        )
    else:
        meta_line = (
            f"{len(tiers)} Candidates · N={n_seeds} Seeds ({len(run_cols)} Runs) · {d_cnt} Active Domains · {total_matrix_tasks} Tasks (Track B /{non_ui_max}){cost_part}"
        )

    theta_th = '<th class="sortable" onclick="sortLb(this)">Mean θ ⇅</th>' if cat_mode else ""
    ta_lb_th = (
        f'<th class="sortable" onclick="sortLb(this)">{"Track A (Obs Pts)" if cat_mode else f"Track A (/{full_max})"} ⇅</th>'
        if has_any_ui
        else ""
    )
    ta_dom_th = (
        f'<th>{"Track A (Obs Pts)" if cat_mode else f"Track A (/{full_max})"}</th>'
        if has_any_ui
        else ""
    )
    trk_a_footer_tr = (
        f'<tr><td colspan="3"><strong>{"Track A Obs Pts" if cat_mode else f"Track A Total (/{full_max})"}</strong></td>{"".join(trk_a_footer)}</tr>'
        if has_any_ui
        else ""
    )
    lb_heading = (
        "Track B &amp; Track A Summary Leaderboard (Click Numeric Headers to Sort)"
        if has_any_ui
        else "Track B Summary Leaderboard (Click Numeric Headers to Sort)"
    )
    track_toolbar_html = ""
    if has_any_ui:
        b_only_btn = (
            '<button class="btn" onclick="filterTrack(\'track_b_only\', this)">Track B-Only (No UI)</button>'
            if has_mixed_tracks
            else ""
        )
        track_toolbar_html = f"""  <div class="toolbar">
    <button class="btn active" onclick="filterTrack('all', this)">All Candidates</button>
    <button class="btn" onclick="filterTrack('track_a', this)">Track A (+UI) Only</button>
    <button class="btn" onclick="filterTrack('track_b', this)">All Track B</button>
    {b_only_btn}
  </div>"""

    dom_table_title = (
        f"{d_cnt}-Domain Observed Points Breakdown (Mean ± SD)"
        if cat_mode
        else (
            f"{d_cnt}-Domain Empirical Breakdown (Mean ± SD / 100)"
            if all(int(round(dom_max_map.get(d, 100.0))) == 100 for d in active_domains)
            else f"{d_cnt}-Domain Empirical Breakdown (Mean ± SD)"
        )
    )

    lv_th_html = "".join(
        f'<th class="sortable" onclick="sortLb(this)">{lk}% ⇅</th>'
        for lk in lb_tier_keys
    )
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>{bench_title}</title>
<style>
  body {{ background: #060911; color: #e2e8f0; font-family: {FONT_SANS_CSS}; margin: 0; padding: 28px; }}
  .wrap {{ max-width: 1520px; margin: 0 auto; }}
  h1 {{ margin: 0 0 6px; font-size: 24px; color: #f8fafc; }}
  h2 {{ margin: 28px 0 12px; font-size: 17px; color: #f1f5f9; }}
  .meta {{ color: #94a3b8; font-size: 13px; margin-bottom: 18px; }}
  .toolbar {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 14px; }}
  .btn {{ background: #0f172a; color: #cbd5e1; border: 1px solid #334155; border-radius: 8px; padding: 6px 12px; font-size: 12px; font-weight: 600; cursor: pointer; }}
  .btn.active, .btn:hover {{ background: #1e293b; color: #38bdf8; border-color: #38bdf8; }}
  .search-inp {{ background: #0f172a; color: #e2e8f0; border: 1px solid #334155; border-radius: 8px; padding: 6px 10px; font-size: 12px; min-width: 180px; }}
  .svg-card {{ background: #0b1120; border: 1px solid #1e293b; border-radius: 14px; padding: 14px; overflow-x: auto; margin-bottom: 24px; }}
  .svg-card svg {{ width: 100%; height: auto; display: block; }}
  .tbl-wrap {{ overflow-x: auto; border-radius: 12px; border: 1px solid #1e293b; margin-bottom: 22px; }}
  table {{ width: 100%; border-collapse: collapse; background: #0f172a; }}
  th, td {{ padding: 8px 11px; border-bottom: 1px solid #1e293b; text-align: left; font-size: 12.5px; white-space: nowrap; }}
  th {{ background: #162033; color: #f8fafc; font-weight: 700; }}
  th.sortable {{ cursor: pointer; user-select: none; }}
  th.sortable:hover {{ color: #38bdf8; }}
  tr:hover td {{ background: #131c31; }}
  tfoot td {{ background: #162033; border-top: 2px solid #334155; }}
  .tier-pill {{ display: inline-block; padding: 2px 8px; border-radius: 999px; border: 1px solid; font-size: 11px; font-weight: 700; }}
  .models-row {{ display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }}
  .model-pill {{ display: inline-block; padding: 1px 6px; border-radius: 5px; background: #1e293b; border: 1px solid #334155; color: #cbd5e1; font-family: ui-monospace, Consolas, monospace; font-size: 10px; }}
  .iso-pill {{ display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 11px; font-weight: 700; }}
  .iso-ok {{ background: rgba(5, 150, 105, 0.22); border: 1px solid #059669; color: #34d399; }}
  .iso-warn {{ background: rgba(245, 158, 11, 0.22); border: 1px solid #d97706; color: #fbbf24; }}
  .iso-fail {{ background: rgba(220, 38, 38, 0.22); border: 1px solid #dc2626; color: #f87171; }}
  .iso-ns {{ background: rgba(100, 116, 139, 0.2); border: 1px solid #475569; color: #94a3b8; }}
  .na-chip {{ display: inline-block; min-width: 34px; text-align: center; padding: 2px 6px; border-radius: 6px; background: #1e293b; border: 1px dashed #475569; color: #94a3b8; font-weight: 700; font-size: 11px; }}
  .diff-pos {{ color: #34d399; }}
  .diff-neg {{ color: #fb7185; }}
  .wrap-cell {{ white-space: normal; min-width: 240px; line-height: 1.5; }}
  .sub {{ font-size: 11px; color: #94a3b8; margin-top: 2px; }}
  .muted {{ color: #94a3b8; font-size: 12px; }}
  .score-chip {{ display: inline-block; min-width: 38px; text-align: center; padding: 2px 5px; border-radius: 5px; color: #ffffff; font-weight: 700; font-size: 11px; }}
  .info-card {{ background: #0f172a; border: 1px solid #1e293b; border-radius: 12px; padding: 14px 18px; margin-bottom: 22px; }}
  .info-card ul {{ margin: 0; padding-left: 20px; line-height: 1.6; font-size: 13px; color: #cbd5e1; }}
  .warn-card {{ background: rgba(180, 83, 9, 0.16); border: 1px solid #d97706; border-radius: 12px; padding: 12px 18px; margin-bottom: 18px; color: #fde68a; font-size: 13px; }}
  .warn-card ul {{ margin: 6px 0 0; padding-left: 20px; line-height: 1.55; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>{bench_title}</h1>
  <div class="meta">{meta_line}</div>
  {warnings_html}
  <div class="svg-card">{svg_text}</div>
{adapt_html}
  <h2>{lb_heading}</h2>
{track_toolbar_html}
  <div class="tbl-wrap">
    <table id="lbTable">
      <thead>
        <tr>
          <th>Candidate</th>
          <th class="sortable" onclick="sortLb(this)">Seeds ⇅</th>
          {theta_th}<th class="sortable" onclick="sortLb(this)">{"Track B (Obs Pts)" if cat_mode else f"Track B (/{non_ui_max})"} ⇅</th>
          {ta_lb_th}
          {lv_th_html}
          <th class="sortable" onclick="sortLb(this)">Turns ⇅</th>
          <th class="sortable" onclick="sortLb(this)">Tools ⇅</th>
          <th class="sortable" onclick="sortLb(this)">OutTok ⇅</th>
          <th class="sortable" onclick="sortLb(this)">Pts/100T ⇅</th>
          <th class="sortable" onclick="sortLb(this)">Pts/10kT ⇅</th>
          <th class="sortable" onclick="sortLb(this)">Isolation ⇅</th>
        </tr>
      </thead>
      <tbody>{''.join(lb_rows)}</tbody>
    </table>
  </div>

  <h2>{dom_table_title}</h2>
  <div class="tbl-wrap">
    <table>
      <thead>
        <tr><th>Candidate</th>{dom_headers}<th>{"Track B (Obs Pts)" if cat_mode else f"Track B (/{non_ui_max})"}</th>{ta_dom_th}</tr>
      </thead>
      <tbody>{''.join(dom_rows)}</tbody>
    </table>
  </div>
{attr_html}{theta_pc_html}
{paired_html}
{tax_html}

{notes_html}

  <h2>Full {total_matrix_tasks}-Task × {len(run_cols)}-Run Empirical Heatmap</h2>
  <div class="toolbar">
    <button class="btn active" onclick="filterMatrixLevel('ALL', this)">All Levels</button>
    <button class="btn" onclick="filterMatrixLevel('L1', this)">L1</button>
    <button class="btn" onclick="filterMatrixLevel('L2', this)">L2</button>
    <button class="btn" onclick="filterMatrixLevel('L3', this)">L3</button>
    <button class="btn" onclick="filterMatrixLevel('L4', this)">L4</button>
    <input class="search-inp" id="taskFilterInp" type="text" placeholder="Filter domain or task (e.g. EPISTEMIC)" oninput="applyMatrixFilter()"/>
  </div>
  <div class="tbl-wrap">
    <table id="matrixTable">
      <thead><tr><th>Task ID</th><th>Domain</th><th>Max</th>{''.join(run_headers_html)}</tr></thead>
      <tbody>{''.join(task_rows_html)}</tbody>
      <tfoot>
        <tr><td colspan="3"><strong>{"Track B Obs Pts" if cat_mode else f"Track B Total (/{non_ui_max})"}</strong></td>{''.join(trk_b_footer)}</tr>
        {trk_a_footer_tr}
        <tr><td colspan="3"><strong>Isolation</strong></td>{''.join(iso_footer)}</tr>
      </tfoot>
    </table>
  </div>
</div>
<script>
let activeLevel = 'ALL';
function filterTrack(mode, btn) {{
  document.querySelectorAll('.toolbar .btn').forEach(b => {{
    if (b.getAttribute('onclick') && b.getAttribute('onclick').startsWith('filterTrack')) b.classList.remove('active');
  }});
  btn.classList.add('active');
  document.querySelectorAll('#lbTable tbody tr').forEach(tr => {{
    const tracks = (tr.dataset.tracks || tr.dataset.track || '').split(' ');
    let show = true;
    if (mode === 'track_b_only') {{
      show = (tr.dataset.track === 'track_b' && !tracks.includes('track_a'));
    }} else if (mode !== 'all') {{
      show = tracks.includes(mode);
    }}
    tr.style.display = show ? '' : 'none';
  }});
}}
let sortDir = {{}};
function sortLb(thEl) {{
  const trHead = (typeof thEl === 'number') ? document.querySelector('#lbTable thead tr') : thEl.parentElement;
  const colIdx = (typeof thEl === 'number') ? thEl : Array.from(trHead.children).indexOf(thEl);
  const tbody = document.querySelector('#lbTable tbody');
  const rows = Array.from(tbody.querySelectorAll('tr'));
  sortDir[colIdx] = !(sortDir[colIdx] === true);
  const desc = sortDir[colIdx];
  rows.sort((a, b) => {{
    const rawA = a.children[colIdx].dataset.sort;
    const rawB = b.children[colIdx].dataset.sort;
    const va = (rawA === undefined || rawA === '' || rawA === 'NaN') ? Number.NaN : parseFloat(rawA);
    const vb = (rawB === undefined || rawB === '' || rawB === 'NaN') ? Number.NaN : parseFloat(rawB);
    const na = Number.isNaN(va), nb = Number.isNaN(vb);
    if (na && nb) return 0;
    if (na) return 1;
    if (nb) return -1;
    return desc ? (vb - va) : (va - vb);
  }});
  rows.forEach(r => tbody.appendChild(r));
  if (trHead) {{
    Array.from(trHead.children).forEach((th, idx) => {{
      if (!th.classList.contains('sortable')) return;
      const base = th.dataset.label || th.textContent.replace(/\\s*[⇅▲▼]\\s*$/, '');
      th.dataset.label = base;
      th.textContent = base + ' ' + (idx === colIdx ? (desc ? '▼' : '▲') : '⇅');
    }});
  }}
}}
function filterMatrixLevel(lv, btn) {{
  activeLevel = lv;
  document.querySelectorAll('.toolbar .btn').forEach(b => {{
    if (b.getAttribute('onclick') && b.getAttribute('onclick').startsWith('filterMatrixLevel')) b.classList.remove('active');
  }});
  btn.classList.add('active');
  applyMatrixFilter();
}}
function applyMatrixFilter() {{
  const q = (document.getElementById('taskFilterInp').value || '').trim().toUpperCase();
  document.querySelectorAll('#matrixTable tbody tr').forEach(tr => {{
    const lvOk = (activeLevel === 'ALL' || tr.dataset.level === activeLevel);
    const txt = (tr.children[0].textContent + ' ' + tr.dataset.domain).toUpperCase();
    const qOk = (!q || txt.includes(q));
    tr.style.display = (lvOk && qOk) ? '' : 'none';
  }});
}}""" + ("""
function filterCatTraj() {
  const inp = document.getElementById('trajFilterInp');
  if (!inp) return;
  const q = (inp.value || '').trim().toUpperCase();
  document.querySelectorAll('#catTrajTable tbody tr').forEach(tr => {
    tr.style.display = (!q || tr.textContent.toUpperCase().includes(q)) ? '' : 'none';
  });
}""" if cat_mode else "") + """
</script>
</body>
</html>"""
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(html, encoding="utf-8")
