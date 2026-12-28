"""Zero-Dependency Vector SVG Renderer for AIBench-2026 (v5–v10 Apex)."""

from __future__ import annotations

import math
from html import escape
from pathlib import Path
from typing import Any

from engine.viz_common import (
    FONT_SANS_SVG,
    V5_DOMAIN_MAP,
    _APEX_ALL_PILLAR_KEYS,
    _APEX_PILLAR_KEYS,
    _CAT_THETA_MAX,
    _FRONTIER_TIER_KEYS,
    _LEVEL_KEYS,
    _apex_pillar_buckets_report,
    _compute_radar_geometry,
    _deconflict_y,
    _domain_spoke_value_str,
    _draw_polygon_for_values,
    _extract_bench_version,
    _fit_short_label,
    _fit_svg_text,
    _fmt_num,
    _frontier_tier_buckets_report,
    _get_cat_tier_metrics,
    _get_single_report_cat_metrics,
    _get_tiers,
    _get_track_a_stats,
    _get_track_b_stats,
    _get_ui_cat_theta,
    _get_ui_stats,
    _has_embedded_visual_report,
    _has_embedded_visual_summary,
    _infer_active_domains_report,
    _infer_active_domains_summary,
    _infer_n_seeds,
    _infer_report_maxima,
    _infer_summary_maxima,
    _is_apex_v10,
    _is_cat_summary,
    _is_frontier_v9,
    _radar_tier_values,
    _radar_vertex,
    _score_bucket_hex,
    _single_report_apex_heatmap,
    _single_report_frontier_heatmap,
    _single_report_heatmap_buckets,
    _single_report_non_ui_score,
    _tier_apex_pillars,
    _tier_frontier_tiers,
    _tier_has_ui,
    _tier_is_disqualified,
    _tier_iso_badge_text,
    _tier_non_ui_levels,
    _tier_style,
)


def _draw_low_dim_panel_svg(
    lines: list[str],
    active_domains: list[str],
    tiers: list[dict[str, Any]],
    cat_mode: bool,
    dom_max_map: dict[str, float],
    font_sans: str = FONT_SANS_SVG,
    single_hex: str | None = None,
) -> None:
    """Render clean horizontal bar gauge SVG panel inside Left Card when D < 3."""
    gx0, gx1 = 152.0, 566.0
    gw = gx1 - gx0
    gy_top, gy_bot = 154.0, 514.0
    d_cnt = max(1, len(active_domains))
    group_h = (gy_bot - gy_top) / d_cnt
    ticks = (
        [(t_v / _CAT_THETA_MAX, "5.5" if t_v == 5.5 else str(int(t_v))) for t_v in (0.0, 1.0, 2.0, 3.0, 4.0, 5.5)]
        if cat_mode
        else [(p / 100.0, f"{p}%") for p in (0, 25, 50, 75, 100)]
    )
    for frac, lbl in ticks:
        xx = gx0 + gw * frac
        lines.append(f'<line x1="{xx:.1f}" y1="{gy_top - 10:.1f}" x2="{xx:.1f}" y2="{gy_bot:.1f}" stroke="#1e293b" stroke-width="1"/>')
        lines.append(f'<text x="{xx:.1f}" y="{gy_top - 16:.1f}" text-anchor="middle" fill="#94a3b8" font-family="{font_sans}" font-size="11">{escape(lbl)}</text>')

    shown = tiers[:6]
    n_t = max(1, len(shown))
    bar_h = max(10.0, min(28.0, (group_h - 32.0) / n_t))
    for d_i, dom in enumerate(active_domains):
        y0 = gy_top + d_i * group_h + 10.0
        zh_lbl = V5_DOMAIN_MAP.get(dom, ("", ""))[0]
        lines.append(f'<text x="38" y="{y0 + 16:.1f}" fill="#f8fafc" font-family="{font_sans}" font-size="12" font-weight="700">{escape(dom)}</text>')
        if zh_lbl:
            lines.append(f'<text x="38" y="{y0 + 31:.1f}" fill="#94a3b8" font-family="{font_sans}" font-size="10">{escape(zh_lbl[:8])}</text>')
        for ti, tier in enumerate(shown):
            hex_col = single_hex if single_hex is not None else _tier_style(tier, ti)[1]
            pct = _radar_tier_values(tier, [dom], cat_mode, dom_max_map)[0]
            by = y0 + ti * (bar_h + 4.0)
            lines.append(f'<rect x="{gx0:.1f}" y="{by:.1f}" width="{gw:.1f}" height="{bar_h:.1f}" rx="4" fill="#182236"/>')
            val_tok = _domain_spoke_value_str(tier, dom, cat_mode)
            if pct is None or val_tok == "NA":
                lines.append(f'<text x="{gx1 + 10:.1f}" y="{by + bar_h * 0.72:.1f}" fill="#94a3b8" font-family="{font_sans}" font-size="11">N/A</text>')
            else:
                fw = max(2.0, gw * min(1.0, max(0.0, pct) / 100.0)) if pct > 0.0 else 0.0
                if fw > 0.0:
                    lines.append(f'<rect x="{gx0:.1f}" y="{by:.1f}" width="{fw:.1f}" height="{bar_h:.1f}" rx="4" fill="{hex_col}"/>')
                tag = f"C{ti + 1}: {val_tok}" if single_hex is None else val_tok
                col_t = "#f87171" if val_tok == "DQ" else "#e2e8f0"
                lines.append(f'<text x="{gx1 + 8:.1f}" y="{by + bar_h * 0.72:.1f}" fill="{col_t}" font-family="{font_sans}" font-size="11" font-weight="600">{escape(tag)}</text>')


def _render_multi_tier_svg_v5(summary: dict[str, Any], out_svg: Path) -> str:
    """Render crisp 1360x780 vector SVG equivalent of the multi-tier empirical chart."""
    tiers = _get_tiers(summary)
    active_domains = _infer_active_domains_summary(summary)
    non_ui_domains = [d for d in active_domains if d != "UI"]
    is_apex = _is_apex_v10(summary)
    is_frontier = _is_frontier_v9(summary)
    has_embedded_vis = _has_embedded_visual_summary(summary, tiers, active_domains)
    has_any_ui = ("UI" in active_domains or has_embedded_vis) and any(_tier_has_ui(t) for t in tiers)
    cat_mode = _is_cat_summary(summary, tiers)

    n_seeds = _infer_n_seeds(tiers)
    ver = _extract_bench_version(summary)
    ver_tag = f"v{ver} Apex" if is_apex else (f"v{ver} Frontier" if is_frontier else f"v{ver}")
    d_cnt = len(active_domains)
    non_ui_max, full_max, dom_max_map = _infer_summary_maxima(summary, tiers, active_domains, non_ui_domains, cat_mode)
    bank_size = int(summary.get("bank_size") or max((_get_cat_tier_metrics(t, summary)["bank"] for t in tiers), default=0))
    w, h = 1360, 780
    font_sans = FONT_SANS_SVG

    if cat_mode:
        hdr_title = f"AIBench-2026 {ver_tag} CAT 2PL-IRT Empirical Suite ({d_cnt} Domains · N={n_seeds} Seeds)"
        sub_text = f"2PL-IRT MFI Adaptive Frontier · θ ∈ [0.0, 5.5] · Bank={bank_size} Items · Mean ± SD across N={n_seeds} Seeds"
        p1_title = (
            f"{d_cnt}-Domain CAT Ability Gauge (θ ∈ [0, 5.5] · Bilingual)"
            if d_cnt < 3
            else f"{d_cnt}-Domain CAT 2PL-IRT Frontier (θ / 5.5 × 100 · Bilingual)"
        )
    else:
        hdr_title = f"AIBench-2026 {ver_tag} Multi-Tier Empirical Suite ({d_cnt} Domains · N={n_seeds} Seeds)"
        if has_any_ui and has_embedded_vis:
            vis_mx = int(summary.get("embedded_visual_max") or max(0, full_max - non_ui_max) or (100 if is_apex else 60))
            n_non_ui_lbl = "9 Non-UI" if is_apex else "18 Non-UI"
            sub_text = f"Track B: {n_non_ui_lbl} (/{non_ui_max}) · Embedded Visual (/{vis_mx}) · Track A: {d_cnt} Domains (/{full_max}) · Mean ± SD across N={n_seeds} Seeds"
        elif has_any_ui:
            sub_text = f"Track B: {len(non_ui_domains)} Non-UI Domains (/{non_ui_max}) · Track A: {d_cnt} Domains + Visual UI (/{full_max}) · Mean ± SD across N={n_seeds} Seeds"
        else:
            sub_text = f"Track B: {len(non_ui_domains)} Non-UI Domains (/{non_ui_max}) · Mean ± SD across N={n_seeds} Seeds"
        p1_title = (
            f"{d_cnt}-Domain Capability Gauge (% of Max · Bilingual)"
            if d_cnt < 3
            else f"{d_cnt}-Domain Capability Radar (% of Max · Bilingual)"
        )

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">',
        "<defs>",
        '  <linearGradient id="v5BgGrad" x1="0" y1="0" x2="1" y2="1">',
        '    <stop offset="0%" stop-color="#070b14"/>',
        '    <stop offset="100%" stop-color="#0f172a"/>',
        "  </linearGradient>",
        '  <clipPath id="v5LegClipFull"><rect x="34" y="576" width="606" height="170"/></clipPath>',
        '  <clipPath id="v5LegClipCol0"><rect x="34" y="576" width="298" height="170"/></clipPath>',
        '  <clipPath id="v5LegClipCol1"><rect x="336" y="576" width="304" height="170"/></clipPath>',
        '  <clipPath id="v5P2LegClip"><rect x="684" y="108" width="648" height="28"/></clipPath>',
        '  <clipPath id="v5P2StripClip"><rect x="684" y="364" width="648" height="32"/></clipPath>',
        '  <clipPath id="v5P2UiClip"><rect x="1156" y="136" width="178" height="228"/></clipPath>',
        '  <clipPath id="v5P3NameClip"><rect x="688" y="472" width="150" height="120"/></clipPath>',
        "</defs>",
        f'<rect width="{w}" height="{h}" fill="url(#v5BgGrad)"/>',
        f'<text x="24" y="36" fill="#f8fafc" font-family="{font_sans}" font-size="21" font-weight="700">{escape(hdr_title)}</text>',
        f'<text x="24" y="60" fill="#94a3b8" font-family="{font_sans}" font-size="13">{escape(sub_text)}</text>',
        '<rect x="20" y="74" width="636" height="686" rx="14" fill="#0b1120" stroke="#1e293b" stroke-width="1.5"/>',
        '<rect x="672" y="74" width="668" height="326" rx="14" fill="#0b1120" stroke="#1e293b" stroke-width="1.5"/>',
        '<rect x="672" y="414" width="668" height="346" rx="14" fill="#0b1120" stroke="#1e293b" stroke-width="1.5"/>',
        f'<text x="38" y="102" fill="#e2e8f0" font-family="{font_sans}" font-size="15" font-weight="700">{escape(p1_title)}</text>',
    ]

    shown_tiers = tiers[:6]
    if d_cnt < 3:
        _draw_low_dim_panel_svg(lines, active_domains, shown_tiers, cat_mode, dom_max_map, font_sans)
    else:
        rcx, rcy, max_r = 338.0, 344.0, 134.0
        n_ax = d_cnt
        ring_specs = (
            [(t_v / _CAT_THETA_MAX * 100.0, "5.5" if t_v == 5.5 else ("" if t_v == 5.0 else str(int(t_v)))) for t_v in (1.0, 2.0, 3.0, 4.0, 5.0, 5.5)]
            if cat_mode
            else [(float(p), str(p)) for p in (20, 40, 60, 80, 100)]
        )
        for ring_pct, ring_lbl in ring_specs:
            rpts = [_radar_vertex(rcx, rcy, max_r, -math.pi / 2 + i * (2 * math.pi / n_ax), ring_pct) for i in range(n_ax)]
            pts_str = " ".join(f"{px:.1f},{py:.1f}" for px, py in rpts)
            stroke = "#334155" if ring_pct >= 99.5 else "#1e293b"
            lines.append(f'<polygon points="{pts_str}" fill="none" stroke="{stroke}" stroke-width="1.2"/>')
            if ring_lbl:
                lines.append(f'<text x="{rcx + 5:.1f}" y="{rcy - max_r * (ring_pct / 100.0) + 12:.1f}" fill="#64748b" font-family="{font_sans}" font-size="10">{ring_lbl}</text>')

        geom = _compute_radar_geometry(
            active_domains, rcx, rcy, max_r, rx_lbl=162.0, ry_lbl=166.0, y_min=182.0, y_max=510.0, min_gap=38.0
        )
        for sp in geom:
            ang = sp["ang"]
            lines.append(
                f'<line x1="{rcx:.1f}" y1="{rcy:.1f}" x2="{rcx + max_r * math.cos(ang):.1f}" y2="{rcy + max_r * math.sin(ang):.1f}" stroke="#1e293b" stroke-width="1.2"/>'
            )

        for ti in range(len(shown_tiers) - 1, -1, -1):
            tier = shown_tiers[ti]
            rgb, hex_col = _tier_style(tier, ti)
            is_disq = _tier_is_disqualified(tier)
            vals = _radar_tier_values(tier, active_domains, cat_mode, dom_max_map)
            _draw_polygon_for_values(
                None,
                lines,
                rcx,
                rcy,
                max_r,
                active_domains,
                vals,
                rgb,
                hex_col,
                thick=2.6 if ti == 0 else 1.9,
                dot_r=4.2 if ti == 0 else 3.2,
                fill_alpha=0.14 if not is_disq else 0.06,
            )

        val_tiers = shown_tiers[:4]
        for sp in geom:
            dom = sp["dom"]
            align = sp["align"]
            anchor = "middle" if align == "center" else ("start" if align == "left" else "end")
            ax = sp["ax"]
            ay = sp["ay"]
            y_name = ay - 6 if align != "center" else (ay - 12 if sp["sa"] < 0 else ay + 2)
            y_scores = y_name + 16
            zh_lbl = V5_DOMAIN_MAP.get(dom, ("", ""))[0]
            zh_short = f" ({zh_lbl[:4]})" if zh_lbl else ""
            lines.append(
                f'<text x="{ax:.1f}" y="{y_name:.1f}" text-anchor="{anchor}" fill="#e2e8f0" font-family="{font_sans}" font-size="12" font-weight="700">{escape(dom)}<tspan fill="#94a3b8" font-size="10" font-weight="400">{escape(zh_short)}</tspan></text>'
            )
            tspans = []
            for ti, tier in enumerate(val_tiers):
                if ti > 0:
                    tspans.append('<tspan fill="#64748b">/</tspan>')
                _, hex_col = _tier_style(tier, ti)
                tok_s = _domain_spoke_value_str(tier, dom, cat_mode, dom_max_map=dom_max_map, use_pct=is_apex)
                if tok_s == "DQ":
                    tspans.append('<tspan fill="#ef4444" font-weight="700">DQ</tspan>')
                elif tok_s == "NA":
                    tspans.append('<tspan fill="#94a3b8">N/A</tspan>')
                else:
                    tspans.append(f'<tspan fill="{hex_col}" font-weight="700">{escape(tok_s)}</tspan>')
            lines.append(
                f'<text x="{ax:.1f}" y="{y_scores:.1f}" text-anchor="{anchor}" font-family="{font_sans}" font-size="11">{"".join(tspans)}</text>'
            )

    # Radar legend box (bounded + clipPath so 6-8 long-named candidates never overflow!)
    lines.append('<rect x="32" y="574" width="612" height="174" rx="10" fill="#070d1a" stroke="#1e293b"/>')
    overflow_s = f" · +{len(tiers) - 6} more in HTML" if len(tiers) > 6 else ""
    hdr_leg = (
        f"CAT Frontier Legend — Mean θ ± SD · SE (prop) · Observed % · Saved %{overflow_s}"
        if cat_mode
        else (f"Candidate Legend — Track B (/{non_ui_max})" + (f" · Track A (/{full_max}){overflow_s}" if has_any_ui else overflow_s))
    )
    lines.append(
        f'<text x="46" y="594" fill="#94a3b8" font-family="{font_sans}" font-size="11" font-weight="700" clip-path="url(#v5LegClipFull)">{escape(_fit_svg_text(hdr_leg, 88))}</text>'
    )
    leg_tiers = shown_tiers[:6]
    two_col = len(leg_tiers) > 5
    row_pitch = 25 if not two_col else 40
    for ti, tier in enumerate(leg_tiers):
        _, hex_col = _tier_style(tier, ti)
        col_i = (ti // 3) if two_col else 0
        row_i = (ti % 3) if two_col else ti
        lx = 46 + col_i * 298
        ly = 620 + row_i * row_pitch
        clip_id = ("v5LegClipCol0" if col_i == 0 else "v5LegClipCol1") if two_col else "v5LegClipFull"
        lines.append(f'<line x1="{lx}" y1="{ly - 4}" x2="{lx + 18}" y2="{ly - 4}" stroke="{hex_col}" stroke-width="3"/>')
        lines.append(f'<circle cx="{lx + 9}" cy="{ly - 4}" r="3.4" fill="{hex_col}"/>')
        raw_short = str(tier.get("short_label") or tier.get("candidate_id") or f"C{ti + 1}")
        short_lbl = _fit_svg_text(raw_short, 11 if two_col else 18)
        pref = f"[C{ti + 1}] {short_lbl}"
        if _tier_is_disqualified(tier):
            desc = f"{pref}: DISQUALIFIED (0.0)"
            col_d = "#f87171"
        elif cat_mode:
            cm = _get_cat_tier_metrics(tier, summary)
            se_show = cm["se_prop"] if cm["se_prop"] is not None else cm["se"]
            if two_col:
                desc = f"{pref} · θ={cm['theta']:.2f} SE={se_show:.2f} ({cm['saved_pct']:.0f}%)"
            else:
                desc = f"{pref} · θ={cm['theta']:.2f}±{_fmt_num(cm['sd_theta'], '.2f', 'N/A')} · SE={se_show:.2f} · Obs={cm['obs_pct']:.1f}% · Saved={cm['saved_pct']:.0f}%"
            col_d = "#e2e8f0"
        elif has_any_ui:
            tb = _get_track_b_stats(tier, non_ui_domains)
            ta = _get_track_a_stats(tier)
            if two_col:
                a_str = f"A:{float(ta['mean']):.0f}" if ta is not None else "A:N/A"
                desc = f"{pref} · B:{float(tb['mean']):.0f} · {a_str}"
            else:
                a_str = f"A: {float(ta['mean']):.1f}±{_fmt_num(ta.get('std'), '.1f', 'N/A')}/{full_max}" if ta is not None else "A: N/A (Track B)"
                desc = f"{pref} · B: {float(tb['mean']):.1f}±{_fmt_num(tb.get('std'), '.1f', 'N/A')}/{non_ui_max} · {a_str}"
            col_d = "#e2e8f0"
        else:
            tb = _get_track_b_stats(tier, non_ui_domains)
            if two_col:
                desc = f"{pref} · {float(tb['mean']):.0f}/{non_ui_max} ({float(tb['pct_mean']):.0f}%)"
            else:
                desc = f"{pref} · {float(tb['mean']):.1f} ± {_fmt_num(tb.get('std'), '.1f', 'N/A')}/{non_ui_max} ({float(tb['pct_mean']):.1f}%)"
            col_d = "#e2e8f0"
        max_desc_chars = 38 if two_col else 86
        desc_fit = _fit_svg_text(desc, max_desc_chars)
        fsize_leg = "10.5" if two_col else "11"
        lines.append(
            f'<text x="{lx + 24}" y="{ly}" fill="{col_d}" font-family="{font_sans}" font-size="{fsize_leg}" font-weight="600" clip-path="url(#{clip_id})">{escape(desc_fit)}</text>'
        )

    # Panel 2: Difficulty / Frontier Tier / Apex Pillar Decay Curve (+ Optional Track A UI / Embedded Visual sub-panel)
    ui_max_pts = (
        float(summary.get("embedded_visual_max") or max(0, full_max - non_ui_max) or (100.0 if is_apex else 60.0))
        if has_embedded_vis
        else dom_max_map.get("UI", 100.0)
    )
    use_apex_pillars = is_apex and not cat_mode
    use_frontier_tiers = is_frontier and not cat_mode
    decay_keys = (
        list(_APEX_PILLAR_KEYS)
        if use_apex_pillars
        else (["F1", "F2"] if use_frontier_tiers else list(_LEVEL_KEYS))
    )
    if cat_mode:
        p2_t = "CAT Observed Mastery Decay (L1 → L4)" + (" + UI CAT (θ)" if has_any_ui else " Difficulty Bands")
    elif use_apex_pillars:
        p2_t = "Apex Pillar Profile (THEORY → ARENA)" + (
            f" + Embedded Visual (/{int(round(ui_max_pts))})" if has_any_ui else " (% Mean ± SD)"
        )
    elif use_frontier_tiers:
        p2_t = "Frontier Tier Decay (F1 → F2)" + (f" + Embedded Visual (/{int(round(ui_max_pts))})" if has_any_ui else " (Pct Mean ± SD)")
    else:
        p2_t = "Non-UI Difficulty Decay (L1 → L4)" + (f" + Track A UI (/{int(round(ui_max_pts))})" if has_any_ui else " (Pct Mean ± SD)")
    lines.append(f'<text x="690" y="102" fill="#e2e8f0" font-family="{font_sans}" font-size="15" font-weight="700">{escape(p2_t)}</text>')

    lines.append('<g clip-path="url(#v5P2LegClip)">')
    lx_svg = 690
    for ti, tier in enumerate(shown_tiers[:5]):
        _, hex_col = _tier_style(tier, ti)
        sl = _fit_short_label(str(tier.get("short_label") or f"C{ti + 1}"), 10)
        tag_s = f"C{ti + 1}:{sl}"
        if lx_svg + 20 + len(tag_s) * 7 > 1326:
            break
        lines.append(f'<line x1="{lx_svg}" y1="122" x2="{lx_svg + 14}" y2="122" stroke="{hex_col}" stroke-width="3"/>')
        lines.append(f'<text x="{lx_svg + 19}" y="126" fill="#cbd5e1" font-family="{font_sans}" font-size="11" font-weight="600">{escape(tag_s)}</text>')
        lx_svg += 20 + len(tag_s) * 7 + 12
    lines.append("</g>")

    gx0 = 742
    gx1 = 1076 if has_any_ui else 1272
    gy_top, gy_bot = 144, 316
    gh = gy_bot - gy_top
    for yp in (0, 25, 50, 75, 100):
        yy = gy_bot - gh * (yp / 100.0)
        lines.append(f'<line x1="{gx0}" y1="{yy:.1f}" x2="{gx1}" y2="{yy:.1f}" stroke="#1e293b" stroke-width="1"/>')
        lines.append(f'<text x="{gx0 - 10}" y="{yy + 4:.1f}" text-anchor="end" fill="#64748b" font-family="{font_sans}" font-size="11">{yp}%</text>')

    n_dk = len(decay_keys)
    x_span = gx1 - gx0 - 44
    x_pts = [
        int(gx0 + 24 + (k * (x_span / max(1, n_dk - 1)) if n_dk > 1 else x_span / 2.0))
        for k in range(n_dk)
    ]
    endpoints_by_k: dict[int, list[tuple[int, float, float, float]]] = {}
    decay_lvs: list[dict[str, dict[str, Any]]] = []

    for ti, tier in enumerate(shown_tiers):
        _, hex_col = _tier_style(tier, ti)
        lv_map = (
            _tier_apex_pillars(tier, active_domains)
            if use_apex_pillars
            else (_tier_frontier_tiers(tier, active_domains) if use_frontier_tiers else _tier_non_ui_levels(tier, non_ui_domains))
        )
        decay_lvs.append(lv_map)
        dx = (ti - (len(shown_tiers) - 1) / 2.0) * 4.5
        pts_lv: list[tuple[int, float, float, float, float]] = []
        for k, lk in enumerate(decay_keys):
            info = lv_map.get(lk) or {}
            if info.get("pct_mean") is None or int(info.get("max_points", 1) or 0) == 0:
                continue
            pm = 0.0 if _tier_is_disqualified(tier) else float(info["pct_mean"])
            ps = 0.0 if _tier_is_disqualified(tier) else float(info.get("pct_std") or 0.0)
            px = float(x_pts[k] + dx)
            py = gy_bot - gh * (max(0.0, min(100.0, pm)) / 100.0)
            pts_lv.append((k, px, py, pm, ps))
        if len(pts_lv) >= 2:
            poly_str = " ".join(f"{px:.1f},{py:.1f}" for _, px, py, _, _ in pts_lv)
            lines.append(f'<polyline points="{poly_str}" fill="none" stroke="{hex_col}" stroke-width="2.4"/>')
        for k, px, py, pm, ps in pts_lv:
            y_hi = gy_bot - gh * (min(100.0, pm + ps) / 100.0)
            y_lo = gy_bot - gh * (max(0.0, pm - ps) / 100.0)
            if y_lo - y_hi >= 1.5:
                lines.append(f'<line x1="{px:.1f}" y1="{y_hi:.1f}" x2="{px:.1f}" y2="{y_lo:.1f}" stroke="{hex_col}" stroke-width="1.3"/>')
                lines.append(f'<line x1="{px - 3:.1f}" y1="{y_hi:.1f}" x2="{px + 3:.1f}" y2="{y_hi:.1f}" stroke="{hex_col}" stroke-width="1.3"/>')
                lines.append(f'<line x1="{px - 3:.1f}" y1="{y_lo:.1f}" x2="{px + 3:.1f}" y2="{y_lo:.1f}" stroke="{hex_col}" stroke-width="1.3"/>')
            lines.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3.8" fill="{hex_col}" stroke="#0b1120" stroke-width="1.1"/>')
        if pts_lv:
            last_k, last_px, last_py, last_pm, _ = pts_lv[-1]
            endpoints_by_k.setdefault(last_k, []).append((ti, last_px, last_py, last_pm))

    # Deconflict endpoint labels per level k (0..3) so non-L4 endpoints (e.g. L2 9.1% / 0.0%) never collide
    for k_lvl, grp in endpoints_by_k.items():
        targets = [(ti, py) for ti, _, py, _ in grp]
        y_map = _deconflict_y(targets, min_gap=14.0, y_min=float(gy_top + 4), y_max=float(gy_bot - 6))
        x_base = max(px for _, px, _, _ in grp) + 9.0
        x_cap = 1106.0 if has_any_ui else 1292.0
        lbl_x = min(x_base, x_cap)
        for ti, _, _, pm in grp:
            _, hex_col = _tier_style(shown_tiers[ti], ti)
            lines.append(
                f'<text x="{lbl_x:.1f}" y="{y_map[ti] + 4:.1f}" fill="{hex_col}" font-family="{font_sans}" font-size="11" font-weight="700">{pm:.1f}%</text>'
            )

    d_cnt_non_ui = max(1, len(non_ui_domains))
    for k, lk in enumerate(decay_keys):
        if cat_mode:
            lv_lbl_s = f"{lk} (CAT)"
        else:
            ref_mx = int((decay_lvs[0].get(lk, {}).get("max_points") if decay_lvs else 0) or (d_cnt_non_ui * (k + 1) * 10))
            lv_lbl_s = f"{lk} ({ref_mx})"
        lines.append(f'<text x="{x_pts[k]}" y="338" text-anchor="middle" fill="#cbd5e1" font-family="{font_sans}" font-size="12" font-weight="600">{lv_lbl_s}</text>')

    if has_any_ui:
        lines.append('<line x1="1152" y1="138" x2="1152" y2="362" stroke="#1e293b" stroke-width="1"/>')
        lines.append('<g clip-path="url(#v5P2UiClip)">')
        if cat_mode:
            ui_hdr_s = "Track A UI (θ / 5.5)"
        elif has_embedded_vis:
            ui_hdr_s = f"Embedded Visual (/{int(round(ui_max_pts))})"
        else:
            ui_hdr_s = f"Track A UI (/{int(round(ui_max_pts))})"
        lines.append(f'<text x="1164" y="152" fill="#e2e8f0" font-family="{font_sans}" font-size="12" font-weight="700">{escape(ui_hdr_s)}</text>')
        ui_pitch = min(40, max(28, 175 // max(1, len(shown_tiers[:5]))))
        for ti, tier in enumerate(shown_tiers[:5]):
            _, hex_col = _tier_style(tier, ti)
            ry = 180 + ti * ui_pitch
            if _tier_is_disqualified(tier):
                lines.append(f'<text x="1164" y="{ry}" fill="#ef4444" font-family="{font_sans}" font-size="11" font-weight="700">C{ti + 1}: DISQUALIFIED</text>')
                continue
            if cat_mode:
                ui_cat = _get_ui_cat_theta(tier)
                if ui_cat is not None:
                    uth, use = ui_cat
                    lines.append(
                        f'<text x="1164" y="{ry}" fill="{hex_col}" font-family="{font_sans}" font-size="11" font-weight="700">C{ti + 1}: θ={uth:.2f} ± {use:.2f}</text>'
                    )
                    lines.append(f'<rect x="1164" y="{ry + 6}" width="154" height="8" rx="3" fill="#1e293b"/>')
                    fw = max(2.0, 154.0 * min(1.0, max(0.0, uth) / _CAT_THETA_MAX)) if uth > 0.0 else 0.0
                    if fw > 0.0:
                        lines.append(f'<rect x="1164" y="{ry + 6}" width="{fw:.1f}" height="8" rx="3" fill="{hex_col}"/>')
                    continue
            ui_st = _get_ui_stats(tier)
            if ui_st is not None:
                um = float(ui_st.get("mean", 0.0))
                us_s = _fmt_num(ui_st.get("std"), ".1f", "N/A")
                denom_ui = max(1.0, float(ui_st.get("max_points") or ui_max_pts or 100.0))
                lines.append(f'<text x="1164" y="{ry}" fill="{hex_col}" font-family="{font_sans}" font-size="11" font-weight="700">C{ti + 1}: {um:.1f} ± {us_s}</text>')
                lines.append(f'<rect x="1164" y="{ry + 6}" width="154" height="8" rx="3" fill="#1e293b"/>')
                fw = max(2.0, 154.0 * min(1.0, max(0.0, um) / denom_ui)) if um > 0.0 else 0.0
                if fw > 0.0:
                    lines.append(f'<rect x="1164" y="{ry + 6}" width="{fw:.1f}" height="8" rx="3" fill="{hex_col}"/>')
            else:
                lines.append(f'<text x="1164" y="{ry}" fill="#94a3b8" font-family="{font_sans}" font-size="11" font-weight="700">C{ti + 1}: N/A <tspan font-weight="400">(Track B)</tspan></text>')
        lines.append("</g>")

    # Panel 2 bottom decay summary strip (compact integer % + clipPath to guarantee zero overflow past 1360px)
    strip_keys = (
        list(_APEX_ALL_PILLAR_KEYS)
        if (use_apex_pillars and has_any_ui)
        else (list(_FRONTIER_TIER_KEYS) if (use_frontier_tiers and has_any_ui) else decay_keys)
    )
    strip_parts: list[str] = []
    plain_len = 0
    for ti, tier in enumerate(shown_tiers[:4]):
        _, hex_col = _tier_style(tier, ti)
        lv_toks_s: list[str] = []
        for lk in strip_keys:
            info = decay_lvs[ti].get(lk) or {}
            if info.get("pct_mean") is None or int(info.get("max_points", 1) or 0) == 0:
                lv_toks_s.append("-")
            else:
                lv_toks_s.append(f"{0.0 if _tier_is_disqualified(tier) else float(info['pct_mean']):.0f}")
        vals_str = "/".join(lv_toks_s) + "%"
        seg_plain = f"C{ti + 1}: {vals_str}"
        if ti > 0:
            plain_len += 3
        plain_len += len(seg_plain)
        strip_parts.append(f'<tspan fill="{hex_col}" font-weight="700">C{ti + 1}:</tspan> <tspan fill="#cbd5e1">{vals_str}</tspan>')
    strip_fsize = "10.5" if plain_len > 78 else "11"
    lines.append(
        f'<text x="690" y="382" font-family="{font_sans}" font-size="{strip_fsize}" clip-path="url(#v5P2StripClip)">{" &#160;·&#160; ".join(strip_parts)}</text>'
    )

    # Panel 3: Score / CAT Frontier & Efficiency Matrix
    table_tiers = shown_tiers[:6]
    t_pitch = 19 if len(table_tiers) <= 5 else 17
    bar_pitch = 20 if len(table_tiers) <= 5 else 18
    if cat_mode:
        lines.append(f'<text x="690" y="440" fill="#e2e8f0" font-family="{font_sans}" font-size="15" font-weight="700">CAT 2PL-IRT Frontier &amp; Efficiency Matrix</text>')
        lines.append(f'<text x="690" y="464" fill="#94a3b8" font-family="{font_sans}" font-size="11" font-weight="700">Candidate</text>')
        for rx, hdr in ((932, "Theta ± SD"), (1012, "SE (prop)"), (1090, "Obs %"), (1186, "Items/Bank"), (1258, "Saved"), (1326, "Status")):
            lines.append(f'<text x="{rx}" y="464" text-anchor="end" fill="#94a3b8" font-family="{font_sans}" font-size="11" font-weight="700">{escape(hdr)}</text>')
        lines.append('<line x1="688" y1="472" x2="1328" y2="472" stroke="#334155" stroke-width="1"/>')

        th_vals_s: list[float | None] = []
        obs_vals_s: list[float | None] = []
        sav_vals_s: list[float | None] = []
        for ti, tier in enumerate(table_tiers):
            _, hex_col = _tier_style(tier, ti)
            is_disq = _tier_is_disqualified(tier)
            cm = _get_cat_tier_metrics(tier, summary)
            ry = 490 + ti * t_pitch
            th_vals_s.append(cm["theta"])
            obs_vals_s.append(cm["obs_pct"])
            sav_vals_s.append(cm["saved_pct"])
            sl = _fit_short_label(str(tier.get("short_label") or f"C{ti + 1}"), 10)
            row_col = "#f87171" if is_disq else "#e2e8f0"
            lines.append(f'<rect x="690" y="{ry - 10}" width="8" height="11" rx="2" fill="{hex_col}"/>')
            lines.append(
                f'<text x="704" y="{ry}" fill="#f8fafc" font-family="{font_sans}" font-size="11" font-weight="700" clip-path="url(#v5P3NameClip)">{escape(f"C{ti + 1}: {sl}")}</text>'
            )
            lines.append(f'<text x="932" y="{ry}" text-anchor="end" fill="{row_col}" font-family="{font_sans}" font-size="11">{cm["theta"]:.2f} ± {_fmt_num(cm["sd_theta"], ".2f", "N/A")}</text>')
            if is_disq:
                lines.append(f'<text x="1012" y="{ry}" text-anchor="end" fill="#94a3b8" font-family="{font_sans}" font-size="11">N/A</text>')
            else:
                se_show = cm["se_prop"] if cm["se_prop"] is not None else cm["se"]
                lines.append(f'<text x="1012" y="{ry}" text-anchor="end" fill="#e2e8f0" font-family="{font_sans}" font-size="11">{se_show:.2f}</text>')
            lines.append(f'<text x="1090" y="{ry}" text-anchor="end" fill="{row_col}" font-family="{font_sans}" font-size="11">{cm["obs_pct"]:.1f}%</text>')
            lines.append(f'<text x="1186" y="{ry}" text-anchor="end" fill="#e2e8f0" font-family="{font_sans}" font-size="11">{cm["items"]:.0f} / {cm["bank"] or bank_size}</text>')
            lines.append(f'<text x="1258" y="{ry}" text-anchor="end" fill="#e2e8f0" font-family="{font_sans}" font-size="11">{cm["saved_pct"]:.0f}%</text>')
            iso_txt, _, iso_hex = _tier_iso_badge_text(tier)
            lines.append(f'<text x="1326" y="{ry}" text-anchor="end" fill="{iso_hex}" font-family="{font_sans}" font-size="11" font-weight="700">{escape(iso_txt)}</text>')

        lines.append('<line x1="688" y1="590" x2="1328" y2="590" stroke="#1e293b" stroke-width="1"/>')
        bar_specs_svg: list[tuple[int, int, str, list[float | None], float, float, Any]] = [
            (690, 610, "Theta (/5.5)", th_vals_s, 5.5, 94.0, lambda v: f"{v:.2f}"),
            (906, 610, "Obs Accuracy %", obs_vals_s, 100.0, 94.0, lambda v: f"{v:.1f}%"),
            (1122, 610, "Items Saved %", sav_vals_s, 100.0, 94.0, lambda v: f"{v:.1f}%"),
        ]
    else:
        p3_title_s = "Track B / Track A Score &amp; Efficiency Matrix" if has_any_ui else "Track B Score &amp; Efficiency Matrix"
        lines.append(f'<text x="690" y="440" fill="#e2e8f0" font-family="{font_sans}" font-size="15" font-weight="700">{p3_title_s}</text>')
        lines.append(f'<text x="690" y="464" fill="#94a3b8" font-family="{font_sans}" font-size="11" font-weight="700">Candidate</text>')
        svg_cols = [
            (944, f"Track B (/{non_ui_max})"),
            (1086, f"Track A (/{full_max})" if has_any_ui else "Tools"),
            (1178, "Pts/100T"),
            (1268, "Pts/10kT"),
            (1326, "Status"),
        ]
        for rx, hdr in svg_cols:
            lines.append(f'<text x="{rx}" y="464" text-anchor="end" fill="#94a3b8" font-family="{font_sans}" font-size="11" font-weight="700">{escape(hdr)}</text>')
        lines.append('<line x1="688" y1="472" x2="1328" y2="472" stroke="#334155" stroke-width="1"/>')

        tb_vals_s: list[float | None] = []
        ta_vals_s: list[float | None] = []
        eff_vals_s: list[float | None] = []
        tok_eff_vals_s: list[float | None] = []

        for ti, tier in enumerate(table_tiers):
            _, hex_col = _tier_style(tier, ti)
            is_disq = _tier_is_disqualified(tier)
            ry = 490 + ti * t_pitch
            tb = _get_track_b_stats(tier, non_ui_domains)
            ta = _get_track_a_stats(tier)
            tel = tier.get("telemetry", {})
            tb_m = 0.0 if is_disq else float(tb["mean"])
            tb_s_str = "0.0" if is_disq else _fmt_num(tb.get("std"), ".1f", "N/A")
            p100_raw = tel.get("points_per_100_tool_calls_mean")
            p10k_raw = tel.get("points_per_10k_output_tokens_mean")
            p100: float | None = 0.0 if is_disq else (float(p100_raw) if p100_raw is not None else None)
            p10k: float | None = 0.0 if is_disq else (float(p10k_raw) if p10k_raw is not None else None)
            tb_vals_s.append(tb_m)
            ta_vals_s.append(0.0 if (is_disq and ta is not None) else (float(ta["mean"]) if ta is not None else None))
            eff_vals_s.append(p100)
            tok_eff_vals_s.append(p10k)
            sl = _fit_short_label(str(tier.get("short_label") or f"C{ti + 1}"), 10)
            row_col = "#f87171" if is_disq else "#e2e8f0"

            lines.append(f'<rect x="690" y="{ry - 10}" width="8" height="11" rx="2" fill="{hex_col}"/>')
            lines.append(
                f'<text x="704" y="{ry}" fill="#f8fafc" font-family="{font_sans}" font-size="11" font-weight="700" clip-path="url(#v5P3NameClip)">{escape(f"C{ti + 1}: {sl}")}</text>'
            )
            lines.append(f'<text x="944" y="{ry}" text-anchor="end" fill="{row_col}" font-family="{font_sans}" font-size="11">{tb_m:.1f} ± {tb_s_str}</text>')
            if has_any_ui:
                if ta is not None:
                    ta_m = 0.0 if is_disq else float(ta["mean"])
                    ta_s_str = "0.0" if is_disq else _fmt_num(ta.get("std"), ".1f", "N/A")
                    lines.append(f'<text x="1086" y="{ry}" text-anchor="end" fill="{row_col}" font-family="{font_sans}" font-size="11">{ta_m:.1f} ± {ta_s_str}</text>')
                else:
                    lines.append(f'<text x="1086" y="{ry}" text-anchor="end" fill="#94a3b8" font-family="{font_sans}" font-size="11">N/A</text>')
            else:
                lines.append(f'<text x="1086" y="{ry}" text-anchor="end" fill="#e2e8f0" font-family="{font_sans}" font-size="11">{float(tel.get("tool_calls_mean", 0.0)):.0f}</text>')
            if p100 is None:
                lines.append(f'<text x="1178" y="{ry}" text-anchor="end" fill="#94a3b8" font-family="{font_sans}" font-size="11">N/A</text>')
            else:
                lines.append(f'<text x="1178" y="{ry}" text-anchor="end" fill="#e2e8f0" font-family="{font_sans}" font-size="11">{p100:.1f}</text>')
            if p10k is None:
                lines.append(f'<text x="1268" y="{ry}" text-anchor="end" fill="#94a3b8" font-family="{font_sans}" font-size="11">N/A</text>')
            else:
                lines.append(f'<text x="1268" y="{ry}" text-anchor="end" fill="#e2e8f0" font-family="{font_sans}" font-size="11">{p10k:.2f}</text>')
            iso_txt, _, iso_hex = _tier_iso_badge_text(tier)
            lines.append(f'<text x="1326" y="{ry}" text-anchor="end" fill="{iso_hex}" font-family="{font_sans}" font-size="11" font-weight="700">{escape(iso_txt)}</text>')

        lines.append('<line x1="688" y1="590" x2="1328" y2="590" stroke="#1e293b" stroke-width="1"/>')
        max_tok_s = max([v for v in tok_eff_vals_s if v is not None] or [1.0])
        max_tool_s = max([v for v in eff_vals_s if v is not None] or [1.0])
        bar_specs_svg = [
            (690, 610, f"Track B (/{non_ui_max})", tb_vals_s, float(non_ui_max), 94.0, lambda v: f"{v:.1f}"),
            (
                906,
                610,
                f"Track A (/{full_max})" if has_any_ui else "Pts / 10k OutTok",
                ta_vals_s if has_any_ui else tok_eff_vals_s,
                float(full_max) if has_any_ui else max_tok_s,
                94.0,
                (lambda v: f"{v:.1f}") if has_any_ui else (lambda v: f"{v:.2f}"),
            ),
            (1122, 610, "Pts / 100 Tools", eff_vals_s, max_tool_s, 94.0, lambda v: f"{v:.1f}"),
        ]

    for bx0, by0, btitle, vals, max_v, bw, fmt_fn in bar_specs_svg:
        lines.append(f'<text x="{bx0}" y="{by0}" fill="#94a3b8" font-family="{font_sans}" font-size="11" font-weight="700">{escape(btitle)}</text>')
        denom = max_v if max_v > 0.0 else 1.0
        for ti, val in enumerate(vals):
            tier = table_tiers[ti]
            _, hex_col = _tier_style(tier, ti)
            is_disq = _tier_is_disqualified(tier)
            ry = by0 + 20 + ti * bar_pitch
            lines.append(f'<text x="{bx0}" y="{ry}" fill="{hex_col}" font-family="{font_sans}" font-size="11" font-weight="700">C{ti + 1}</text>')
            lines.append(f'<rect x="{bx0 + 26}" y="{ry - 9}" width="{bw:.0f}" height="10" rx="3" fill="#1e293b"/>')
            if is_disq:
                lines.append(f'<text x="{bx0 + 26 + bw + 6:.0f}" y="{ry}" fill="#ef4444" font-family="{font_sans}" font-size="11" font-weight="700">DISQ</text>')
            elif val is None:
                lines.append(f'<text x="{bx0 + 26 + bw + 6:.0f}" y="{ry}" fill="#94a3b8" font-family="{font_sans}" font-size="11">N/A</text>')
            else:
                fw = max(2.0, bw * min(1.0, val / denom)) if val > 0.0 else 0.0
                if fw > 0.0:
                    lines.append(f'<rect x="{bx0 + 26}" y="{ry - 9}" width="{fw:.1f}" height="10" rx="3" fill="{hex_col}"/>')
                lines.append(f'<text x="{bx0 + 26 + bw + 6:.0f}" y="{ry}" fill="#e2e8f0" font-family="{font_sans}" font-size="11">{escape(fmt_fn(val))}</text>')

    lines.append("</svg>")
    svg_text = "\n".join(lines)
    out_svg.parent.mkdir(parents=True, exist_ok=True)
    out_svg.write_text(svg_text, encoding="utf-8")
    return svg_text


def generate_svg_chart_v5(report: dict[str, Any], out_svg: Path) -> str:
    """Render 1360x780 single-scorecard 3-panel SVG chart for D active domains (including CAT θ/SE)."""
    active_domains = _infer_active_domains_report(report)
    non_ui_domains = [d for d in active_domains if d != "UI"]
    d_cnt = len(active_domains)
    is_apex = _is_apex_v10(report)
    is_frontier = _is_frontier_v9(report)
    has_embedded_vis = _has_embedded_visual_report(report, active_domains)
    has_ui = (
        ("UI" in active_domains and bool(report.get("has_ui", True)) and report.get("domain_scores", {}).get("UI") is not None)
        or has_embedded_vis
    )
    is_disq = bool(report.get("disqualified", False)) or report.get("isolation_verified") is False
    sys_name = str(report.get("evaluated_system", "Evaluated Agent"))
    ver = _extract_bench_version(report)
    ver_tag = f"v{ver} Apex" if is_apex else (f"v{ver} Frontier" if is_frontier else f"v{ver}")
    scores = report.get("domain_scores", {})
    non_ui_max, full_max, dom_max_map, lv_bk, tasks = _infer_report_maxima(report, active_domains, non_ui_domains, has_ui)
    tb_tot = 0.0 if is_disq else _single_report_non_ui_score(report, non_ui_domains)
    ta_tot = (0.0 if is_disq else float(report.get("track_a_total", report.get("grand_total", tb_tot)) or 0.0)) if has_ui else None
    ev_tot = (
        0.0
        if is_disq
        else float(
            report.get("embedded_visual_score")
            if report.get("embedded_visual_score") is not None
            else (report.get("ui_total") or 0.0)
        )
    )
    ev_max = int(report.get("embedded_visual_max") or report.get("ui_max") or max(0, full_max - non_ui_max))
    total_obs_tasks = sum(len(tasks.get(d, {})) for d in active_domains) or (d_cnt * 4)
    cat_info = _get_single_report_cat_metrics(report)
    use_cat_radar = bool(cat_info and cat_info["is_cat"] and cat_info["pdt"])

    w, h = 1360, 780
    font_sans = FONT_SANS_SVG
    accent = "#ef4444" if is_disq else "#38bdf8"
    if is_disq:
        tot_disp = "DISQUALIFIED (0.0)"
    else:
        tot_disp = (
            f"Track B: {tb_tot:.2f}/{non_ui_max} · Track A: {ta_tot:.2f}/{full_max}"
            if ta_tot is not None
            else f"Track B: {tb_tot:.2f}/{non_ui_max}"
        )
        if has_embedded_vis and ev_max > 0:
            tot_disp += f" · Embedded Visual: {ev_tot:.2f}/{ev_max}"
        if cat_info is not None:
            tot_disp += f" · θ={cat_info['theta']:.3f} ± SE {cat_info['se']:.3f}"
    if use_cat_radar:
        p1_ttl = (
            f"{d_cnt}-Domain CAT Ability Gauge (θ ∈ [0, 5.5])"
            if d_cnt < 3
            else f"{d_cnt}-Axis CAT 2PL-IRT Frontier (θ / 5.5)"
        )
    else:
        p1_ttl = (
            f"{d_cnt}-Domain Capability Gauge (% of Max)"
            if d_cnt < 3
            else f"{d_cnt}-Axis Capability Radar (% of Max)"
        )

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">',
        "<defs>",
        '  <linearGradient id="v5SingleBg" x1="0" y1="0" x2="1" y2="1">',
        '    <stop offset="0%" stop-color="#070b14"/>',
        '    <stop offset="100%" stop-color="#0f172a"/>',
        "  </linearGradient>",
        '  <clipPath id="v5SingleStatusClip"><rect x="34" y="626" width="606" height="114"/></clipPath>',
        "</defs>",
        f'<rect width="{w}" height="{h}" fill="url(#v5SingleBg)"/>',
        f'<text x="24" y="36" fill="#f8fafc" font-family="{font_sans}" font-size="21" font-weight="700">AIBench-2026 {escape(ver_tag)} Capability Profile ({d_cnt} Domains)</text>',
        f'<text x="24" y="60" fill="#94a3b8" font-family="{font_sans}" font-size="13">System: {escape(sys_name)} · {escape(tot_disp)}</text>',
        '<rect x="20" y="74" width="636" height="686" rx="14" fill="#0b1120" stroke="#1e293b" stroke-width="1.5"/>',
        '<rect x="672" y="74" width="668" height="292" rx="14" fill="#0b1120" stroke="#1e293b" stroke-width="1.5"/>',
        '<rect x="672" y="382" width="668" height="378" rx="14" fill="#0b1120" stroke="#1e293b" stroke-width="1.5"/>',
        f'<text x="38" y="102" fill="#e2e8f0" font-family="{font_sans}" font-size="15" font-weight="700">{escape(p1_ttl)}</text>',
    ]

    pseudo_tier: dict[str, Any] = {
        "short_label": sys_name[:12],
        "has_ui": has_ui,
        "disqualified": is_disq,
        "domains": {d: {"mean": float(scores.get(d, 0.0) or 0.0), "max_points": dom_max_map.get(d, 100.0)} for d in active_domains},
    }
    if cat_info is not None and cat_info["pdt"]:
        pseudo_tier["adaptive_summary"] = {"per_domain_theta": cat_info["pdt"]}
    if d_cnt < 3:
        _draw_low_dim_panel_svg(lines, active_domains, [pseudo_tier], use_cat_radar, dom_max_map, font_sans, single_hex=accent)
    else:
        rcx, rcy, max_r = 338.0, 356.0, 146.0
        n_ax = d_cnt
        ring_specs = (
            [(t_v / _CAT_THETA_MAX * 100.0, "5.5" if t_v == 5.5 else ("" if t_v == 5.0 else str(int(t_v)))) for t_v in (1.0, 2.0, 3.0, 4.0, 5.0, 5.5)]
            if use_cat_radar
            else [(float(p), str(p)) for p in (20, 40, 60, 80, 100)]
        )
        for ring_pct, ring_lbl in ring_specs:
            rpts = [_radar_vertex(rcx, rcy, max_r, -math.pi / 2 + i * (2 * math.pi / n_ax), ring_pct) for i in range(n_ax)]
            stroke = "#334155" if ring_pct >= 99.5 else "#1e293b"
            lines.append(f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in rpts)}" fill="none" stroke="{stroke}" stroke-width="1.2"/>')
            if ring_lbl:
                lines.append(f'<text x="{rcx + 5:.1f}" y="{rcy - max_r * (ring_pct / 100.0) + 12:.1f}" fill="#64748b" font-family="{font_sans}" font-size="10">{ring_lbl}</text>')

        geom = _compute_radar_geometry(active_domains, rcx, rcy, max_r, rx_lbl=176.0, ry_lbl=178.0, y_min=168.0, y_max=548.0, min_gap=38.0)
        for sp in geom:
            ang = sp["ang"]
            lines.append(f'<line x1="{rcx:.1f}" y1="{rcy:.1f}" x2="{rcx + max_r * math.cos(ang):.1f}" y2="{rcy + max_r * math.sin(ang):.1f}" stroke="#1e293b" stroke-width="1.2"/>')

        vals: list[float | None] = _radar_tier_values(pseudo_tier, active_domains, use_cat_radar, dom_max_map)
        _draw_polygon_for_values(None, lines, rcx, rcy, max_r, active_domains, vals, (56, 189, 248), accent, thick=2.8, dot_r=4.6, fill_alpha=0.22)

        for sp in geom:
            dom = sp["dom"]
            align = sp["align"]
            anchor = "middle" if align == "center" else ("start" if align == "left" else "end")
            ax, ay = sp["ax"], sp["ay"]
            y_name = ay - 6 if align != "center" else (ay - 12 if sp["sa"] < 0 else ay + 2)
            zh_lbl = V5_DOMAIN_MAP.get(dom, ("", ""))[0]
            d_mx = dom_max_map.get(dom, 100.0)
            sc_raw = float(scores.get(dom, 0.0) or 0.0)
            if is_disq:
                sc_str = "DISQ"
            elif dom == "UI" and not has_ui:
                sc_str = "N/A"
            elif use_cat_radar and isinstance(cat_info["pdt"].get(dom), dict) and "theta" in cat_info["pdt"][dom]:
                d_th = float(cat_info["pdt"][dom]["theta"])
                d_se = float(cat_info["pdt"][dom].get("se", 0.0))
                sc_str = f"θ={d_th:.2f}±{d_se:.2f}"
            else:
                sc_str = f"{sc_raw:.1f}/{d_mx:.0f}" if abs(d_mx - 100.0) > 1e-6 else f"{sc_raw:.1f}"
            lines.append(
                f'<text x="{ax:.1f}" y="{y_name:.1f}" text-anchor="{anchor}" fill="#e2e8f0" font-family="{font_sans}" font-size="12" font-weight="700">{escape(dom)} <tspan fill="{accent}">({escape(sc_str)})</tspan></text>'
            )
            if zh_lbl:
                lines.append(f'<text x="{ax:.1f}" y="{y_name + 15:.1f}" text-anchor="{anchor}" fill="#94a3b8" font-family="{font_sans}" font-size="10">{escape(zh_lbl)}</text>')

    # Status strip at bottom of Left Card (includes CAT θ / SE when adaptive_summary is present!)
    lines.append('<rect x="32" y="624" width="612" height="118" rx="10" fill="#070d1a" stroke="#1e293b"/>')
    lines.append('<g clip-path="url(#v5SingleStatusClip)">')
    lines.append(f'<text x="48" y="648" fill="#f8fafc" font-family="{font_sans}" font-size="13" font-weight="700">System: {escape(_fit_svg_text(sys_name, 54))}</text>')
    if cat_info is not None:
        cat_extra = f" · Items: {cat_info['items']:.0f}/{cat_info['bank']} ({cat_info['saved_pct']:.1f}% saved)" if cat_info["bank"] > 0 else ""
        lines.append(
            f'<text x="48" y="672" fill="#38bdf8" font-family="{font_sans}" font-size="12.5" font-weight="700">'
            f'CAT 2PL-IRT Ability: θ = {cat_info["theta"]:.3f} · Mean SE = {cat_info["se"]:.3f}{escape(cat_extra)}</text>'
        )
        ta_part = f'   ·   Track A (+UI): <tspan fill="#38bdf8" font-weight="700">{ta_tot:.2f} / {full_max}</tspan>' if ta_tot is not None else ""
        lines.append(
            f'<text x="48" y="696" fill="#cbd5e1" font-family="{font_sans}" font-size="12.5">'
            f'Track B (Non-UI): <tspan fill="#38bdf8" font-weight="700">{tb_tot:.2f} / {non_ui_max}</tspan>{ta_part}</text>'
        )
        iso_y = 720
    elif has_embedded_vis and ev_max > 0:
        vis_names = "APEX-V1 + APEX-V2" if is_apex else "SPATIAL-V3 + EXPLORE-V3"
        ta_part = f'   ·   Track A (Full): <tspan fill="#38bdf8" font-weight="700">{ta_tot:.2f} / {full_max}</tspan>' if ta_tot is not None else ""
        lines.append(
            f'<text x="48" y="672" fill="#cbd5e1" font-family="{font_sans}" font-size="12.5">'
            f'Track B (Non-UI): <tspan fill="#38bdf8" font-weight="700">{tb_tot:.2f} / {non_ui_max}</tspan>{ta_part}</text>'
        )
        lines.append(
            f'<text x="48" y="696" fill="#38bdf8" font-family="{font_sans}" font-size="12.5" font-weight="700">'
            f'Embedded Visual ({vis_names}): {ev_tot:.2f} / {ev_max}</text>'
        )
        iso_y = 720
    else:
        ta_part = f'   ·   Track A (+UI): <tspan fill="#38bdf8" font-weight="700">{ta_tot:.2f} / {full_max}</tspan>' if ta_tot is not None else ""
        lines.append(
            f'<text x="48" y="682" fill="#cbd5e1" font-family="{font_sans}" font-size="13">'
            f'Track B (Non-UI): <tspan fill="#38bdf8" font-weight="700">{tb_tot:.2f} / {non_ui_max}</tspan>{ta_part}</text>'
        )
        iso_y = 712
    badge_txt = "DISQUALIFIED (ISOLATION VIOLATION)" if is_disq else "ISOLATION VERIFIED"
    badge_col = "#ef4444" if is_disq else "#34d399"
    lines.append(f'<text x="48" y="{iso_y}" fill="{badge_col}" font-family="{font_sans}" font-size="12" font-weight="700">Security Status: {badge_txt}</text>')
    lines.append("</g>")

    if is_apex:
        a_pillars = _apex_pillar_buckets_report(report, tasks, active_domains, is_disq)
        active_a_keys = [pk for pk in _APEX_ALL_PILLAR_KEYS if int(a_pillars[pk].get("max_points", 0) or 0) > 0]
        if not active_a_keys:
            active_a_keys = list(_APEX_PILLAR_KEYS)
        lines.append(
            f'<text x="690" y="102" fill="#e2e8f0" font-family="{font_sans}" font-size="15" font-weight="700">Apex Pillar Profile ({" → ".join(active_a_keys)})</text>'
        )
        gx0, gx1, gy_top, gy_bot = 746, 1292, 150, 296
        gh = gy_bot - gy_top
        for yp in (0, 25, 50, 75, 100):
            yy = gy_bot - gh * (yp / 100.0)
            lines.append(f'<line x1="{gx0}" y1="{yy:.1f}" x2="{gx1}" y2="{yy:.1f}" stroke="#1e293b" stroke-width="1"/>')
            lines.append(f'<text x="{gx0 - 10}" y="{yy + 4:.1f}" text-anchor="end" fill="#64748b" font-family="{font_sans}" font-size="11">{yp}%</text>')
        n_ak = len(active_a_keys)
        x_pts = [
            int(gx0 + 46 + (i * ((gx1 - gx0 - 92) / max(1, n_ak - 1)) if n_ak > 1 else (gx1 - gx0 - 92) / 2.0))
            for i in range(n_ak)
        ]
        act_pts_a: list[tuple[int, float, float, float, int, str]] = []
        for i, pk in enumerate(active_a_keys):
            info = a_pillars[pk]
            mx_v = int(info.get("max_points", 0) or 0)
            pv = 0.0 if is_disq else float(info.get("percentage", 0.0) or 0.0)
            yy = gy_bot - gh * (max(0.0, min(100.0, pv)) / 100.0)
            sc_v = 0.0 if is_disq else float(info.get("score", 0.0) or 0.0)
            act_pts_a.append((x_pts[i], yy, pv, sc_v, mx_v, pk))
        if len(act_pts_a) >= 2:
            lines.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, *_ in act_pts_a)}" fill="none" stroke="{accent}" stroke-width="3"/>')
        for idx_a, (x, y, pv, sc_v, mx_v, pk) in enumerate(act_pts_a):
            lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{accent}" stroke="#ffffff" stroke-width="1.4"/>')
            steep_rise = idx_a + 1 < len(act_pts_a) and (act_pts_a[idx_a + 1][2] - pv) > 35.0 and pv < 75.0
            lbl_y = (y + 18.0) if (steep_rise and (y + 22.0) < gy_bot) else (y - 12.0)
            lines.append(f'<text x="{x:.1f}" y="{lbl_y:.1f}" text-anchor="middle" fill="{accent}" font-family="{font_sans}" font-size="11" font-weight="700">{pv:.1f}%</text>')
            lines.append(f'<text x="{x:.1f}" y="{gy_bot + 20:.1f}" text-anchor="middle" fill="#cbd5e1" font-family="{font_sans}" font-size="12" font-weight="600">{pk}</text>')
            lines.append(f'<text x="{x:.1f}" y="{gy_bot + 36:.1f}" text-anchor="middle" fill="#94a3b8" font-family="{font_sans}" font-size="10.5">{sc_v:.1f}/{mx_v}</text>')

        lines.append(
            f'<text x="690" y="408" fill="#e2e8f0" font-family="{font_sans}" font-size="15" font-weight="700">{total_obs_tasks}-Task Objective Score Heatmap ({d_cnt} Domains)</text>'
        )
        mx0, my0 = 796, 444
        cw = 256
        ch = max(24, min(42, 294 // max(1, d_cnt)))
        lines.append(f'<text x="{mx0 + cw / 2:.1f}" y="{my0 - 10}" text-anchor="middle" fill="#94a3b8" font-family="{font_sans}" font-size="12" font-weight="600">Primary (100)</text>')
        lines.append(f'<text x="{mx0 + cw + cw / 2:.1f}" y="{my0 - 10}" text-anchor="middle" fill="#94a3b8" font-family="{font_sans}" font-size="12" font-weight="600">Second / Embedded Visual</text>')
        for r_i, dom in enumerate(active_domains):
            ry = my0 + r_i * ch
            lines.append(f'<text x="{mx0 - 12}" y="{ry + ch * 0.65:.1f}" text-anchor="end" fill="#e2e8f0" font-family="{font_sans}" font-size="12" font-weight="700">{escape(dom)}</text>')
            row_items = _single_report_apex_heatmap(tasks, dom, is_disq)
            for c_i in range(2):
                rx = mx0 + c_i * cw
                if c_i >= len(row_items):
                    lines.append(f'<rect x="{rx + 4}" y="{ry + 2}" width="{cw - 8}" height="{ch - 4}" rx="5" fill="#1e293b" stroke="#334155" stroke-dasharray="3,2"/>')
                    lines.append(f'<text x="{rx + cw / 2:.1f}" y="{ry + ch * 0.65:.1f}" text-anchor="middle" fill="#64748b" font-family="{font_sans}" font-size="11">-</text>')
                    continue
                short_id, s_val, m_val = row_items[c_i]
                bg = "#7f1d1d" if is_disq else _score_bucket_hex(s_val / max(1.0, float(m_val)))
                lines.append(f'<rect x="{rx + 4}" y="{ry + 2}" width="{cw - 8}" height="{ch - 4}" rx="5" fill="{bg}" stroke="#334155"/>')
                lines.append(f'<text x="{rx + cw / 2:.1f}" y="{ry + ch * 0.65:.1f}" text-anchor="middle" fill="#ffffff" font-family="{font_sans}" font-size="11.5" font-weight="700">{escape(short_id)}: {s_val:.1f} / {int(round(m_val))}</text>')
    elif is_frontier:
        f_tiers = _frontier_tier_buckets_report(report, tasks, active_domains, is_disq)
        active_f_keys = [tk for tk in _FRONTIER_TIER_KEYS if int(f_tiers[tk].get("max_points", 0) or 0) > 0]
        if not active_f_keys:
            active_f_keys = ["F1", "F2"]
        lines.append(f'<text x="690" y="102" fill="#e2e8f0" font-family="{font_sans}" font-size="15" font-weight="700">Frontier Tier Progression ({" → ".join(active_f_keys)})</text>')
        gx0, gx1, gy_top, gy_bot = 746, 1292, 134, 304
        gh = gy_bot - gy_top
        for yp in (0, 25, 50, 75, 100):
            yy = gy_bot - gh * (yp / 100.0)
            lines.append(f'<line x1="{gx0}" y1="{yy:.1f}" x2="{gx1}" y2="{yy:.1f}" stroke="#1e293b" stroke-width="1"/>')
            lines.append(f'<text x="{gx0 - 10}" y="{yy + 4:.1f}" text-anchor="end" fill="#64748b" font-family="{font_sans}" font-size="11">{yp}%</text>')
        n_fk = len(active_f_keys)
        x_pts = [
            int(gx0 + 56 + (i * ((gx1 - gx0 - 112) / max(1, n_fk - 1)) if n_fk > 1 else (gx1 - gx0 - 112) / 2.0))
            for i in range(n_fk)
        ]
        act_pts: list[tuple[int, float, float, float, int, str]] = []
        for i, tk in enumerate(active_f_keys):
            info = f_tiers[tk]
            mx_v = int(info.get("max_points", 0) or 0)
            pv = 0.0 if is_disq else float(info.get("percentage", 0.0) or 0.0)
            yy = gy_bot - gh * (max(0.0, min(100.0, pv)) / 100.0)
            sc_v = 0.0 if is_disq else float(info.get("score", 0.0) or 0.0)
            act_pts.append((x_pts[i], yy, pv, sc_v, mx_v, tk))
        if len(act_pts) >= 2:
            lines.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, *_ in act_pts)}" fill="none" stroke="{accent}" stroke-width="3"/>')
        for x, y, pv, sc_v, mx_v, tk in act_pts:
            lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{accent}" stroke="#ffffff" stroke-width="1.4"/>')
            lines.append(f'<text x="{x:.1f}" y="{y - 10:.1f}" text-anchor="middle" fill="{accent}" font-family="{font_sans}" font-size="11" font-weight="700">{pv:.1f}% ({sc_v:.1f}/{mx_v})</text>')
            lines.append(f'<text x="{x:.1f}" y="{gy_bot + 24:.1f}" text-anchor="middle" fill="#cbd5e1" font-family="{font_sans}" font-size="12" font-weight="600">{tk} ({mx_v})</text>')

        f_cols = list(_FRONTIER_TIER_KEYS) if has_embedded_vis else ["F1", "F2"]
        lines.append(f'<text x="690" y="408" fill="#e2e8f0" font-family="{font_sans}" font-size="15" font-weight="700">{total_obs_tasks}-Task Objective Score Heatmap ({d_cnt} Domains × {" / ".join(f_cols)})</text>')
        mx0, my0 = 786, 444
        cw = 520 // len(f_cols)
        ch = max(22, min(42, 286 // max(1, d_cnt)))
        for c_i, tk in enumerate(f_cols):
            lines.append(f'<text x="{mx0 + c_i * cw + cw / 2:.1f}" y="{my0 - 10}" text-anchor="middle" fill="#94a3b8" font-family="{font_sans}" font-size="12" font-weight="600">{tk} Tier</text>')
        for r_i, dom in enumerate(active_domains):
            ry = my0 + r_i * ch
            lines.append(f'<text x="{mx0 - 12}" y="{ry + ch * 0.65:.1f}" text-anchor="end" fill="#e2e8f0" font-family="{font_sans}" font-size="12" font-weight="700">{escape(dom)}</text>')
            dom_bk = _single_report_frontier_heatmap(tasks, dom, is_disq)
            for c_i, tk in enumerate(f_cols):
                rx = mx0 + c_i * cw
                s_val, m_val, cnt_i = dom_bk[tk]
                if cnt_i == 0 or m_val <= 0.0:
                    lines.append(f'<rect x="{rx + 3}" y="{ry + 2}" width="{cw - 6}" height="{ch - 4}" rx="5" fill="#1e293b" stroke="#334155" stroke-dasharray="3,2"/>')
                    lines.append(f'<text x="{rx + cw / 2:.1f}" y="{ry + ch * 0.65:.1f}" text-anchor="middle" fill="#64748b" font-family="{font_sans}" font-size="11">-</text>')
                    continue
                bg = "#7f1d1d" if is_disq else _score_bucket_hex(s_val / max(1.0, float(m_val)))
                lines.append(f'<rect x="{rx + 3}" y="{ry + 2}" width="{cw - 6}" height="{ch - 4}" rx="5" fill="{bg}" stroke="#334155"/>')
                lines.append(f'<text x="{rx + cw / 2:.1f}" y="{ry + ch * 0.65:.1f}" text-anchor="middle" fill="#ffffff" font-family="{font_sans}" font-size="11" font-weight="700">{s_val:.1f} / {int(round(m_val))}</text>')
    else:
        # Panel 2: L1 -> L4 Decay Curve
        lines.append(f'<text x="690" y="102" fill="#e2e8f0" font-family="{font_sans}" font-size="15" font-weight="700">Difficulty Gradient Curve (L1 → L4)</text>')
        gx0, gx1, gy_top, gy_bot = 746, 1292, 134, 304
        gh = gy_bot - gy_top
        for yp in (0, 25, 50, 75, 100):
            yy = gy_bot - gh * (yp / 100.0)
            lines.append(f'<line x1="{gx0}" y1="{yy:.1f}" x2="{gx1}" y2="{yy:.1f}" stroke="#1e293b" stroke-width="1"/>')
            lines.append(f'<text x="{gx0 - 10}" y="{yy + 4:.1f}" text-anchor="end" fill="#64748b" font-family="{font_sans}" font-size="11">{yp}%</text>')
        x_pts = [int(gx0 + 36 + i * ((gx1 - gx0 - 72) / 3.0)) for i in range(4)]
        act_pts = []
        for i, lk in enumerate(_LEVEL_KEYS):
            info = lv_bk.get(lk) or {}
            mx_v = int(info.get("max_points", 0) or 0)
            if info.get("percentage") is None or mx_v <= 0:
                lines.append(f'<text x="{x_pts[i]}" y="{gy_bot + 24:.1f}" text-anchor="middle" fill="#64748b" font-family="{font_sans}" font-size="12">{lk} (-)</text>')
                continue
            pv = 0.0 if is_disq else float(info.get("percentage", 0.0))
            yy = gy_bot - gh * (max(0.0, min(100.0, pv)) / 100.0)
            sc_v = 0.0 if is_disq else float(info.get("score", 0.0))
            act_pts.append((x_pts[i], yy, pv, sc_v, mx_v, lk))
        if len(act_pts) >= 2:
            lines.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, *_ in act_pts)}" fill="none" stroke="{accent}" stroke-width="3"/>')
        for x, y, pv, sc_v, mx_v, lk in act_pts:
            lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{accent}" stroke="#ffffff" stroke-width="1.4"/>')
            lines.append(f'<text x="{x:.1f}" y="{y - 10:.1f}" text-anchor="middle" fill="{accent}" font-family="{font_sans}" font-size="11" font-weight="700">{pv:.1f}% ({sc_v:.1f}/{mx_v})</text>')
            lines.append(f'<text x="{x:.1f}" y="{gy_bot + 24:.1f}" text-anchor="middle" fill="#cbd5e1" font-family="{font_sans}" font-size="12" font-weight="600">{lk} ({mx_v})</text>')

        # Panel 3: Objective Heatmap Matrix
        lines.append(f'<text x="690" y="408" fill="#e2e8f0" font-family="{font_sans}" font-size="15" font-weight="700">{total_obs_tasks}-Task Objective Score Heatmap ({d_cnt} Domains × 4 Bands)</text>')
        mx0, my0 = 786, 444
        cw = 130
        ch = max(22, min(42, 286 // max(1, d_cnt)))
        for c_i, lk in enumerate(_LEVEL_KEYS):
            lines.append(f'<text x="{mx0 + c_i * cw + cw / 2:.1f}" y="{my0 - 10}" text-anchor="middle" fill="#94a3b8" font-family="{font_sans}" font-size="12" font-weight="600">{lk} Band</text>')
        for r_i, dom in enumerate(active_domains):
            ry = my0 + r_i * ch
            lines.append(f'<text x="{mx0 - 12}" y="{ry + ch * 0.65:.1f}" text-anchor="end" fill="#e2e8f0" font-family="{font_sans}" font-size="12" font-weight="700">{escape(dom)}</text>')
            dom_bk, _ = _single_report_heatmap_buckets(tasks, dom, is_disq)
            for c_i, lk in enumerate(_LEVEL_KEYS):
                rx = mx0 + c_i * cw
                if dom == "UI" and not has_ui:
                    lines.append(f'<rect x="{rx + 3}" y="{ry + 2}" width="{cw - 6}" height="{ch - 4}" rx="5" fill="#1e293b" stroke="#475569" stroke-dasharray="3,2"/>')
                    lines.append(f'<text x="{rx + cw / 2:.1f}" y="{ry + ch * 0.65:.1f}" text-anchor="middle" fill="#94a3b8" font-family="{font_sans}" font-size="11" font-weight="700">N/A</text>')
                    continue
                s_val, m_val, cnt_i = dom_bk[lk]
                if cnt_i == 0 or m_val <= 0.0:
                    lines.append(f'<rect x="{rx + 3}" y="{ry + 2}" width="{cw - 6}" height="{ch - 4}" rx="5" fill="#1e293b" stroke="#334155" stroke-dasharray="3,2"/>')
                    lines.append(f'<text x="{rx + cw / 2:.1f}" y="{ry + ch * 0.65:.1f}" text-anchor="middle" fill="#64748b" font-family="{font_sans}" font-size="11">-</text>')
                    continue
                bg = "#7f1d1d" if is_disq else _score_bucket_hex(s_val / max(1.0, float(m_val)))
                lines.append(f'<rect x="{rx + 3}" y="{ry + 2}" width="{cw - 6}" height="{ch - 4}" rx="5" fill="{bg}" stroke="#334155"/>')
                lines.append(f'<text x="{rx + cw / 2:.1f}" y="{ry + ch * 0.65:.1f}" text-anchor="middle" fill="#ffffff" font-family="{font_sans}" font-size="11" font-weight="700">{s_val:.1f} / {int(round(m_val))}</text>')

    lines.append("</svg>")
    svg_text = "\n".join(lines)
    out_svg.parent.mkdir(parents=True, exist_ok=True)
    out_svg.write_text(svg_text, encoding="utf-8")
    return svg_text
