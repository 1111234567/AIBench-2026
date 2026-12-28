"""Zero-Dependency PNG (BitmapCanvas) Renderer for AIBench-2026 (v5–v10 Apex)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from engine.rasterizer import BitmapCanvas
from engine.viz_common import (
    _APEX_ALL_PILLAR_KEYS,
    _APEX_PILLAR_KEYS,
    _CAT_THETA_MAX,
    _FRONTIER_TIER_KEYS,
    _LEVEL_KEYS,
    _apex_pillar_buckets_report,
    _ascii_safe,
    _compute_radar_geometry,
    _deconflict_y,
    _domain_spoke_value_str,
    _draw_polygon_for_values,
    _draw_text_right,
    _extract_bench_version,
    _fit_short_label,
    _fit_text,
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
    _score_bucket_rgb,
    _single_report_apex_heatmap,
    _single_report_frontier_heatmap,
    _single_report_heatmap_buckets,
    _single_report_non_ui_score,
    _text_px_width,
    _tier_apex_pillars,
    _tier_frontier_tiers,
    _tier_has_ui,
    _tier_is_disqualified,
    _tier_iso_badge_text,
    _tier_non_ui_levels,
    _tier_style,
)


def _draw_low_dim_panel_png(
    canvas: BitmapCanvas,
    active_domains: list[str],
    tiers: list[dict[str, Any]],
    cat_mode: bool,
    dom_max_map: dict[str, float],
    single_accent: tuple[int, int, int] | None = None,
) -> None:
    """Render clean horizontal bar gauge panel inside Left Card when D < 3."""
    gx0, gx1 = 152, 566
    gw = gx1 - gx0
    gy_top, gy_bot = 154, 514
    d_cnt = max(1, len(active_domains))
    group_h = (gy_bot - gy_top) // d_cnt
    ticks = (
        [(t_v / _CAT_THETA_MAX, "5.5" if t_v == 5.5 else str(int(t_v))) for t_v in (0.0, 1.0, 2.0, 3.0, 4.0, 5.5)]
        if cat_mode
        else [(p / 100.0, f"{p}%") for p in (0, 25, 50, 75, 100)]
    )
    for frac, lbl in ticks:
        xx = int(round(gx0 + gw * frac))
        canvas.draw_line(xx, gy_top - 10, xx, gy_bot, (35, 48, 68), thick=1.0)
        canvas.draw_text(xx, gy_top - 28, lbl, (148, 163, 184), scale=2, center=True)

    shown = tiers[:6]
    n_t = max(1, len(shown))
    bar_h = max(10, min(28, (group_h - 32) // n_t))
    for d_i, dom in enumerate(active_domains):
        y0 = gy_top + d_i * group_h + 10
        canvas.draw_text(38, y0 + 4, _fit_text(dom, 106, 2), (248, 250, 252), scale=2)
        for ti, tier in enumerate(shown):
            rgb = single_accent if single_accent is not None else _tier_style(tier, ti)[0]
            pct = _radar_tier_values(tier, [dom], cat_mode, dom_max_map)[0]
            by = y0 + ti * (bar_h + 4)
            canvas.fill_rect(gx0, by, gw, bar_h, (24, 34, 54))
            val_tok = _domain_spoke_value_str(tier, dom, cat_mode)
            if pct is None or val_tok == "NA":
                canvas.draw_text(gx1 + 10, by + max(0, (bar_h - 14) // 2), "N/A", (148, 163, 184), scale=2)
            else:
                fw = max(2, int(round(gw * min(1.0, max(0.0, pct) / 100.0)))) if pct > 0.0 else 0
                if fw > 0:
                    canvas.fill_rect(gx0, by, fw, bar_h, rgb)
                tag = f"C{ti + 1}:{val_tok}" if single_accent is None else val_tok
                col_t = (248, 113, 113) if val_tok == "DQ" else (226, 232, 240)
                canvas.draw_text(gx1 + 8, by + max(0, (bar_h - 14) // 2), _fit_text(tag, 76, 2), col_t, scale=2)


def _render_multi_tier_png_v5(summary: dict[str, Any], out_png: Path) -> None:
    """Render 1360x780 dark-mode 3-panel multi-tier empirical chart PNG via BitmapCanvas."""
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
    ver_tag = f"V{ver} APEX" if is_apex else (f"V{ver} FRONTIER" if is_frontier else f"V{ver}")
    d_cnt = len(active_domains)
    non_ui_max, full_max, dom_max_map = _infer_summary_maxima(summary, tiers, active_domains, non_ui_domains, cat_mode)
    bank_size = int(summary.get("bank_size") or max((_get_cat_tier_metrics(t, summary)["bank"] for t in tiers), default=0))

    w, h = 1360, 780
    canvas = BitmapCanvas(w, h, bg_rgb=(7, 11, 20))

    # Header
    if cat_mode:
        title = _fit_text(f"AIBENCH-2026 {ver_tag} CAT 2PL-IRT SUITE ({d_cnt} DOMAINS, N={n_seeds} SEEDS)", w - 48, scale=3)
        sub = f"CAT 2PL-IRT FRONTIER / THETA IN [0, 5.5] / BANK={bank_size} ITEMS / MEAN +- SD"
    else:
        title = _fit_text(f"AIBENCH-2026 {ver_tag} MULTI-TIER SUITE ({d_cnt} DOMAINS, N={n_seeds} SEEDS)", w - 48, scale=3)
        if has_any_ui and has_embedded_vis:
            vis_mx = int(summary.get("embedded_visual_max") or max(0, full_max - non_ui_max) or (100 if is_apex else 60))
            n_non_ui_label = "9 NON-UI" if is_apex else "18 NON-UI"
            sub = f"TRK-B: {n_non_ui_label} (/{non_ui_max}) / TRK-A: +EMBEDDED VISUAL (/{vis_mx} -> /{full_max}) / MEAN +- SD"
        elif has_any_ui:
            sub = f"TRACK B: {len(non_ui_domains)} NON-UI (/{non_ui_max}) / TRACK A: {d_cnt} DOMAINS + UI (/{full_max}) / MEAN +- SD"
        else:
            sub = f"TRACK B: {len(non_ui_domains)} NON-UI DOMAINS (/{non_ui_max}) / MEAN +- SD"
    canvas.draw_text(24, 14, title, (248, 250, 252), scale=3)
    canvas.draw_text(24, 46, _fit_text(sub, w - 48, scale=2), (148, 163, 184), scale=2)

    # 3 Panel Cards
    card_bg = (15, 23, 42)
    card_border = (30, 41, 59)
    cards = ((20, 74, 636, 686), (672, 74, 668, 326), (672, 414, 668, 346))
    for cx0, cy0, cw, ch in cards:
        canvas.fill_rect(cx0, cy0, cw, ch, card_bg)
        canvas.stroke_rect(cx0, cy0, cw, ch, card_border, thick=1)

    # --- Panel 1 (Left): D-Axis Capability Radar (or Horizontal Gauge for D < 3) ---
    if d_cnt < 3:
        p1_hdr = f"{d_cnt}-DOMAIN CAT ABILITY GAUGE (THETA 0..5.5)" if cat_mode else f"{d_cnt}-DOMAIN CAPABILITY GAUGE (% OF MAX)"
    else:
        p1_hdr = f"{d_cnt}-DOMAIN CAT 2PL-IRT FRONTIER (THETA/5.5 X 100)" if cat_mode else f"{d_cnt}-DOMAIN CAPABILITY RADAR (% OF MAX)"
    canvas.draw_text(38, 88, _fit_text(p1_hdr, 600, 2), (226, 232, 240), scale=2)
    shown_tiers = tiers[:6]

    if d_cnt < 3:
        _draw_low_dim_panel_png(canvas, active_domains, shown_tiers, cat_mode, dom_max_map)
    else:
        rcx, rcy, max_r = 338.0, 344.0, 134.0
        n_ax = d_cnt
        ring_specs = (
            [(t_v / _CAT_THETA_MAX * 100.0, "5.5" if t_v == 5.5 else ("" if t_v == 5.0 else str(int(t_v)))) for t_v in (1.0, 2.0, 3.0, 4.0, 5.0, 5.5)]
            if cat_mode
            else [(float(p), str(p)) for p in (20, 40, 60, 80, 100)]
        )
        for ring_pct, ring_lbl in ring_specs:
            ring_col = (51, 65, 85) if ring_pct >= 99.5 else (35, 48, 68)
            rpts = [_radar_vertex(rcx, rcy, max_r, -math.pi / 2 + i * (2 * math.pi / n_ax), ring_pct) for i in range(n_ax)]
            for i in range(n_ax):
                canvas.draw_line(rpts[i][0], rpts[i][1], rpts[(i + 1) % n_ax][0], rpts[(i + 1) % n_ax][1], ring_col, thick=1.0)
            if ring_lbl:
                canvas.draw_text(int(rcx) + 5, int(rcy - max_r * (ring_pct / 100.0)) + 2, ring_lbl, (100, 116, 139), scale=1)

        geom = _compute_radar_geometry(
            active_domains, rcx, rcy, max_r, rx_lbl=162.0, ry_lbl=166.0, y_min=182.0, y_max=510.0, min_gap=38.0
        )
        for sp in geom:
            ang = sp["ang"]
            canvas.draw_line(rcx, rcy, rcx + max_r * math.cos(ang), rcy + max_r * math.sin(ang), (35, 48, 68), thick=1.0)

        for ti in range(len(shown_tiers) - 1, -1, -1):
            tier = shown_tiers[ti]
            rgb, hex_col = _tier_style(tier, ti)
            is_disq = _tier_is_disqualified(tier)
            vals = _radar_tier_values(tier, active_domains, cat_mode, dom_max_map)
            _draw_polygon_for_values(
                canvas,
                None,
                rcx,
                rcy,
                max_r,
                active_domains,
                vals,
                rgb,
                hex_col,
                thick=2.5 if ti == 0 else 1.8,
                dot_r=4.2 if ti == 0 else 3.2,
                fill_alpha=0.14 if not is_disq else 0.06,
            )

        val_tiers = shown_tiers[:4]
        spoke_tokens: list[tuple[dict[str, Any], list[tuple[str, tuple[int, int, int]]], str]] = []
        max_spoke_w = 0
        for sp in geom:
            dom = sp["dom"]
            tokens: list[tuple[str, tuple[int, int, int]]] = []
            for ti, tier in enumerate(val_tiers):
                if ti > 0:
                    tokens.append(("/", (100, 116, 139)))
                rgb, _ = _tier_style(tier, ti)
                tok_s = _domain_spoke_value_str(tier, dom, cat_mode, dom_max_map=dom_max_map, use_pct=is_apex)
                tok_col = (239, 68, 68) if tok_s == "DQ" else ((148, 163, 184) if tok_s == "NA" else rgb)
                tokens.append((tok_s, tok_col))
            tot_str = "".join(t for t, _ in tokens)
            max_spoke_w = max(max_spoke_w, _text_px_width(tot_str, 2))
            spoke_tokens.append((sp, tokens, tot_str))

        # Keep spoke numeric scale 100% uniform across all domains (170px fits e.g. '100/52/19/DQ' at scale=2)
        val_scale = 2 if max_spoke_w <= 170 else 1
        val_step = 6 * val_scale
        for sp, tokens, tot_str in spoke_tokens:
            dom = sp["dom"]
            align = sp["align"]
            ax = int(round(sp["ax"]))
            ay = int(round(sp["ay"]))
            y_name = ay - 12 if align != "center" else (ay - 22 if sp["sa"] < 0 else ay - 10)
            y_scores = y_name + 17

            dom_lbl = _fit_text(dom, 136, scale=2)
            if align == "center":
                canvas.draw_text(ax, y_name, dom_lbl, (226, 232, 240), scale=2, center=True)
            elif align == "left":
                ax = min(ax, 648 - _text_px_width(dom_lbl, 2))
                canvas.draw_text(ax, y_name, dom_lbl, (226, 232, 240), scale=2)
            else:
                ax = max(ax, 28 + _text_px_width(dom_lbl, 2))
                _draw_text_right(canvas, ax, y_name, dom_lbl, (226, 232, 240), scale=2)

            tot_w = _text_px_width(tot_str, scale=val_scale)
            if align == "center":
                sx = max(28, min(648 - tot_w, ax - tot_w // 2))
            elif align == "left":
                sx = max(28, min(ax, 648 - tot_w))
            else:
                sx = max(28, min(648 - tot_w, ax - tot_w))
            cur_x = sx
            for tok, col in tokens:
                canvas.draw_text(cur_x, y_scores, tok, col, scale=val_scale)
                cur_x += len(tok) * val_step

    # Legend box at bottom of Left Card (y = 574 .. 748)
    canvas.fill_rect(32, 574, 612, 174, (10, 16, 30))
    canvas.stroke_rect(32, 574, 612, 174, card_border, thick=1)
    overflow_tag = f" (+{len(tiers) - 6} HTML)" if len(tiers) > 6 else ""
    if cat_mode:
        hdr_leg = f"CAT FRONTIER LEGEND (THETA+-SD / SE(P) / SAV%){overflow_tag}"
    else:
        hdr_leg = f"CANDIDATE LEGEND (TRK-B /{non_ui_max}" + (f" / TRK-A /{full_max}){overflow_tag}" if has_any_ui else f"){overflow_tag}")
    canvas.draw_text(44, 583, _fit_text(hdr_leg, 592, 2), (148, 163, 184), scale=2)

    leg_tiers = shown_tiers[:6]
    two_col = len(leg_tiers) > 5
    row_pitch = 25 if not two_col else 40
    for ti, tier in enumerate(leg_tiers):
        rgb, _ = _tier_style(tier, ti)
        col_i = (ti // 3) if two_col else 0
        row_i = (ti % 3) if two_col else ti
        lx = 44 + col_i * 298
        ly = 609 + row_i * row_pitch
        canvas.fill_rect(lx, ly + 4, 14, 6, rgb)
        canvas.fill_circle(lx + 7.0, float(ly + 7), 3.4, rgb)
        short_lbl = _fit_short_label(str(tier.get("short_label") or tier.get("candidate_id") or f"C{ti + 1}"), 5 if two_col else 11)
        pref_lbl = f"C{ti + 1}:{short_lbl}" if two_col else f"[C{ti + 1}] {short_lbl}"
        if _tier_is_disqualified(tier):
            txt = f"{pref_lbl} DISQ (0.0)" if two_col else f"{pref_lbl} DISQUALIFIED (0.0)"
            col_txt = (248, 113, 113)
        elif cat_mode:
            cm = _get_cat_tier_metrics(tier, summary)
            se_show = cm["se_prop"] if cm["se_prop"] is not None else cm["se"]
            sd_str = _fmt_num(cm["sd_theta"], ".2f", "N/A")
            if two_col:
                txt = f"{pref_lbl} {cm['theta']:.2f} ({se_show:.2f})"
            else:
                txt = f"{pref_lbl} TH:{cm['theta']:.2f}+-{sd_str} SE:{se_show:.2f} SAV:{cm['saved_pct']:.0f}%"
            col_txt = (226, 232, 240)
        elif has_any_ui:
            tb = _get_track_b_stats(tier, non_ui_domains)
            ta = _get_track_a_stats(tier)
            if two_col:
                a_str = f"A:{float(ta['mean']):.0f}" if ta is not None else "A:NA"
                txt = f"{pref_lbl} B:{float(tb['mean']):.0f} {a_str}"
            else:
                a_str = f"A:{float(ta['mean']):.1f}+-{_fmt_num(ta.get('std'), '.1f', 'NA')}" if ta is not None else "A:N/A"
                txt = f"{pref_lbl} B:{float(tb['mean']):.1f}+-{_fmt_num(tb.get('std'), '.1f', 'NA')} {a_str}"
            col_txt = (226, 232, 240)
        else:
            tb = _get_track_b_stats(tier, non_ui_domains)
            if two_col:
                txt = f"{pref_lbl} {float(tb['mean']):.0f} ({float(tb['pct_mean']):.0f}%)"
            else:
                txt = f"{pref_lbl} {float(tb['mean']):.1f}+-{_fmt_num(tb.get('std'), '.1f', 'NA')} ({float(tb['pct_mean']):.1f}%)"
            col_txt = (226, 232, 240)
        max_leg_w = 272 if two_col else 564
        canvas.draw_text(lx + 20, ly, _fit_text(txt, max_leg_w, 2), col_txt, scale=2)

    # --- Panel 2 (Top-Right): Difficulty Decay Curve (+ Optional UI / Embedded Visual Sub-Panel) ---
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
        p2_title = "CAT OBSERVED MASTERY DECAY (L1 -> L4)" + (" + UI THETA" if has_any_ui else " BANDS")
    elif use_apex_pillars:
        p2_title = "APEX PILLARS (THEORY..ARENA)" + (
            f" + EMBEDDED VIS (/{int(round(ui_max_pts))})" if has_any_ui else " (% MEAN +- SD)"
        )
    elif use_frontier_tiers:
        p2_title = "FRONTIER TIER DECAY (F1 -> F2)" + (f" + EMBEDDED VIS (/{int(round(ui_max_pts))})" if has_any_ui else " (PCT MEAN +- SD)")
    else:
        p2_title = "NON-UI DIFFICULTY DECAY (L1 -> L4)" + (f" + UI (/{int(round(ui_max_pts))})" if has_any_ui else " (PCT MEAN +- SD)")
    canvas.draw_text(690, 88, _fit_text(p2_title, 632, 2), (226, 232, 240), scale=2)

    # Inline legend (compact single row with C1..C5 prefix matching bars)
    lx_cur = 690
    for ti, tier in enumerate(shown_tiers[:5]):
        rgb, _ = _tier_style(tier, ti)
        sl = _fit_short_label(str(tier.get("short_label") or f"C{ti + 1}"), 10)
        tag = f"C{ti + 1}:{sl}"
        seg_w = 16 + _text_px_width(tag, 2) + 10
        if lx_cur + seg_w > 1326:
            break
        canvas.fill_rect(lx_cur, 116, 10, 6, rgb)
        canvas.draw_text(lx_cur + 14, 112, tag, (203, 213, 225), scale=2)
        lx_cur += seg_w

    gx0 = 742
    gx1 = 1076 if has_any_ui else 1272
    gy_top, gy_bot = 144, 316
    gh = gy_bot - gy_top
    for yp in (0, 25, 50, 75, 100):
        yy = int(round(gy_bot - gh * (yp / 100.0)))
        canvas.draw_line(gx0, yy, gx1, yy, (35, 48, 68), thick=1.0)
        _draw_text_right(canvas, gx0 - 8, yy - 6, f"{yp}%", (100, 116, 139), scale=2)

    n_dk = len(decay_keys)
    x_span = gx1 - gx0 - 44
    x_pts = [
        int(gx0 + 24 + (k * (x_span / max(1, n_dk - 1)) if n_dk > 1 else x_span / 2.0))
        for k in range(n_dk)
    ]
    endpoints_by_k: dict[int, list[tuple[int, float, float, float]]] = {}
    decay_lvs: list[dict[str, dict[str, Any]]] = []

    for ti, tier in enumerate(shown_tiers):
        rgb, _ = _tier_style(tier, ti)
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

        for idx in range(len(pts_lv) - 1):
            canvas.draw_line(pts_lv[idx][1], pts_lv[idx][2], pts_lv[idx + 1][1], pts_lv[idx + 1][2], rgb, thick=2.1)
        for k, px, py, pm, ps in pts_lv:
            y_hi = gy_bot - gh * (min(100.0, pm + ps) / 100.0)
            y_lo = gy_bot - gh * (max(0.0, pm - ps) / 100.0)
            if y_lo - y_hi >= 1.5:
                canvas.draw_line(px, y_hi, px, y_lo, rgb, thick=1.2)
                canvas.draw_line(px - 3.0, y_hi, px + 3.0, y_hi, rgb, thick=1.2)
                canvas.draw_line(px - 3.0, y_lo, px + 3.0, y_lo, rgb, thick=1.2)
            canvas.fill_circle(px, py, 3.8, rgb)
        if pts_lv:
            last_k, last_px, last_py, last_pm, _ = pts_lv[-1]
            endpoints_by_k.setdefault(last_k, []).append((ti, last_px, last_py, last_pm))

    # Deconflict endpoint labels per level k (prevents collisions at L1/L2/L3 as well as L4)
    for k_lvl, grp in endpoints_by_k.items():
        targets = [(ti, py) for ti, _, py, _ in grp]
        y_map = _deconflict_y(targets, min_gap=16.0, y_min=float(gy_top + 2), y_max=float(gy_bot - 10))
        lbl_x_base = int(round(max(px for _, px, _, _ in grp))) + 9
        for ti, _, _, pm in grp:
            rgb, _ = _tier_style(shown_tiers[ti], ti)
            lbl_s = f"{pm:.1f}%"
            lbl_x = min(lbl_x_base, (1148 if has_any_ui else 1332) - _text_px_width(lbl_s, 2))
            canvas.draw_text(lbl_x, int(round(y_map[ti])) - 6, lbl_s, rgb, scale=2)

    d_cnt_non_ui = max(1, len(non_ui_domains))
    for k, lk in enumerate(decay_keys):
        canvas.draw_text(x_pts[k], 326, lk, (203, 213, 225), scale=2, center=True)
        if cat_mode:
            sub_lv = "(CAT)"
        else:
            ref_mx = int((decay_lvs[0].get(lk, {}).get("max_points") if decay_lvs else 0) or (d_cnt_non_ui * (k + 1) * 10))
            sub_lv = f"({ref_mx})"
        canvas.draw_text(x_pts[k], 344, sub_lv, (148, 163, 184), scale=2, center=True)

    # Optional Track A UI / Embedded Visual sub-panel
    if has_any_ui:
        canvas.draw_line(1152, 138, 1152, 362, (30, 41, 59), thick=1.0)
        ui_panel_ttl = "EMBEDDED VIS" if has_embedded_vis else "TRACK A UI"
        canvas.draw_text(1164, 140, ui_panel_ttl, (226, 232, 240), scale=2)
        ui_sub_hdr = "(THETA / 5.5)" if cat_mode else f"(OUT OF {int(round(ui_max_pts))})"
        canvas.draw_text(1164, 158, _fit_text(ui_sub_hdr, 164, 2), (148, 163, 184), scale=2)
        ui_pitch = min(40, max(28, 175 // max(1, len(shown_tiers[:5]))))
        for ti, tier in enumerate(shown_tiers[:5]):
            rgb, _ = _tier_style(tier, ti)
            ry = 184 + ti * ui_pitch
            if _tier_is_disqualified(tier):
                canvas.draw_text(1164, ry, f"C{ti + 1}: DISQ", (248, 113, 113), scale=2)
                continue
            if cat_mode:
                ui_cat = _get_ui_cat_theta(tier)
                if ui_cat is not None:
                    uth, _ = ui_cat
                    canvas.draw_text(1164, ry, f"C{ti + 1}:TH {uth:4.2f}", rgb, scale=2)
                    canvas.fill_rect(1164, ry + 16, 154, 8, (30, 41, 59))
                    fw = max(2, int(round(154.0 * min(1.0, max(0.0, uth) / _CAT_THETA_MAX)))) if uth > 0.0 else 0
                    if fw > 0:
                        canvas.fill_rect(1164, ry + 16, fw, 8, rgb)
                    continue
            ui_st = _get_ui_stats(tier)
            if ui_st is not None:
                um = float(ui_st.get("mean", 0.0))
                denom_ui = max(1.0, float(ui_st.get("max_points") or ui_max_pts or 100.0))
                canvas.draw_text(1164, ry, f"C{ti + 1}:{um:5.1f}", rgb, scale=2)
                canvas.fill_rect(1164, ry + 16, 154, 8, (30, 41, 59))
                fw = max(2, int(round(154.0 * min(1.0, max(0.0, um) / denom_ui)))) if um > 0.0 else 0
                if fw > 0:
                    canvas.fill_rect(1164, ry + 16, fw, 8, rgb)
            else:
                canvas.draw_text(1164, ry, f"C{ti + 1}: N/A", (148, 163, 184), scale=2)
                canvas.draw_text(1164, ry + 15, "TRK-B ONLY", (100, 116, 139), scale=1)

    # Bottom decay summary strip (fit all C1..C4 cleanly without clipping C4)
    strip_keys = (
        list(_APEX_ALL_PILLAR_KEYS)
        if (use_apex_pillars and has_any_ui)
        else (list(_FRONTIER_TIER_KEYS) if (use_frontier_tiers and has_any_ui) else decay_keys)
    )
    strip_items: list[tuple[tuple[int, int, int], str]] = []
    for ti, tier in enumerate(shown_tiers[:4]):
        rgb, _ = _tier_style(tier, ti)
        lv_toks: list[str] = []
        for lk in strip_keys:
            info = decay_lvs[ti].get(lk) or {}
            if info.get("pct_mean") is None or int(info.get("max_points", 1) or 0) == 0:
                lv_toks.append("-")
            else:
                lv_toks.append(f"{0.0 if _tier_is_disqualified(tier) else float(info['pct_mean']):.0f}")
        strip_items.append((rgb, f"C{ti + 1}:" + "/".join(lv_toks)))

    strip_scale = 2
    strip_gap = 12
    avail_w = 1326 - 690
    tot_w = sum(_text_px_width(seg, strip_scale) for _, seg in strip_items) + strip_gap * max(0, len(strip_items) - 1)
    if tot_w > avail_w:
        strip_gap = 8
        tot_w = sum(_text_px_width(seg, strip_scale) for _, seg in strip_items) + strip_gap * max(0, len(strip_items) - 1)
    if tot_w > avail_w:
        strip_scale = 1
        strip_gap = 12
    sx_cur = 690
    sy_strip = 374 if strip_scale == 2 else 378
    for rgb, seg in strip_items:
        sw = _text_px_width(seg, strip_scale)
        if sx_cur + sw > 1328:
            break
        canvas.draw_text(sx_cur, sy_strip, seg, rgb, scale=strip_scale)
        sx_cur += sw + strip_gap

    # --- Panel 3 (Bottom-Right): Track B / Track A or CAT Frontier Matrix ---
    table_tiers = shown_tiers[:6]
    t_pitch = 19 if len(table_tiers) <= 5 else 17
    bar_pitch = 20 if len(table_tiers) <= 5 else 19
    if cat_mode:
        canvas.draw_text(690, 428, "CAT 2PL-IRT FRONTIER + EFFICIENCY MATRIX", (226, 232, 240), scale=2)
        canvas.draw_text(690, 452, "CAND", (148, 163, 184), scale=2)
        for rx, hdr in ((938, "THETA+-SD"), (1016, "SE(P)"), (1096, "OBS%"), (1190, "ITEMS"), (1260, "SAV%"), (1326, "ISO")):
            _draw_text_right(canvas, rx, 452, hdr, (148, 163, 184), scale=2)
        canvas.draw_line(688, 470, 1328, 470, (51, 65, 85), thick=1.0)

        th_vals: list[float] = []
        obs_vals: list[float] = []
        sav_vals: list[float] = []
        for ti, tier in enumerate(table_tiers):
            rgb, _ = _tier_style(tier, ti)
            is_disq = _tier_is_disqualified(tier)
            cm = _get_cat_tier_metrics(tier, summary)
            ry = 476 + ti * t_pitch
            th_vals.append(cm["theta"])
            obs_vals.append(cm["obs_pct"])
            sav_vals.append(cm["saved_pct"])

            canvas.fill_rect(690, ry + 2, 8, 10, rgb)
            sl = _fit_short_label(str(tier.get("short_label") or f"C{ti + 1}"), 5)
            canvas.draw_text(702, ry, _fit_text(f"C{ti + 1}:{sl}", 104, 2), (248, 250, 252), scale=2)
            row_col = (248, 113, 113) if is_disq else (226, 232, 240)
            sd_disp = _fmt_num(cm["sd_theta"], ".2f", "NA")
            _draw_text_right(canvas, 938, ry, f"{cm['theta']:.2f}+-{sd_disp}", row_col, scale=2)
            # Unified SE across PNG & SVG: display propagated SE (se_prop), or N/A for disqualified
            if is_disq:
                se_str = "N/A"
                se_col = (148, 163, 184)
            else:
                se_disp = cm["se_prop"] if cm["se_prop"] is not None else cm["se"]
                se_str = f"{se_disp:.2f}"
                se_col = (226, 232, 240)
            _draw_text_right(canvas, 1016, ry, se_str, se_col, scale=2)
            _draw_text_right(canvas, 1096, ry, f"{cm['obs_pct']:.1f}%", row_col, scale=2)
            _draw_text_right(canvas, 1190, ry, f"{cm['items']:.0f}/{cm['bank'] or bank_size}", (226, 232, 240), scale=2)
            _draw_text_right(canvas, 1260, ry, f"{cm['saved_pct']:.0f}%", (226, 232, 240), scale=2)
            iso_txt, iso_rgb, _ = _tier_iso_badge_text(tier)
            _draw_text_right(canvas, 1326, ry, iso_txt, iso_rgb, scale=2)

        canvas.draw_line(688, 588, 1328, 588, card_border, thick=1.0)
        bar_specs: list[tuple[int, int, str, list[float | None], float, int, Any]] = [
            (690, 598, "THETA (/5.5)", [float(v) for v in th_vals], 5.5, 88, lambda v: f"{v:.2f}"),
            (906, 598, "OBS ACCURACY %", [float(v) for v in obs_vals], 100.0, 88, lambda v: f"{v:.1f}%"),
            (1122, 598, "ITEMS SAVED %", [float(v) for v in sav_vals], 100.0, 88, lambda v: f"{v:.1f}%"),
        ]
    else:
        p3_title = "TRACK B / TRACK A SCORE + EFFICIENCY MATRIX" if has_any_ui else "TRACK B SCORE + EFFICIENCY MATRIX"
        canvas.draw_text(690, 428, p3_title, (226, 232, 240), scale=2)
        canvas.draw_text(690, 452, "CAND", (148, 163, 184), scale=2)
        cols = [
            (954, f"TRK-B/{non_ui_max}"),
            (1096, f"TRK-A/{full_max}" if has_any_ui else "TOOLS"),
            (1184, "P/100T"),
            (1272, "P/10KT"),
            (1326, "ISO"),
        ]
        for rx, hdr in cols:
            _draw_text_right(canvas, rx, 452, hdr, (148, 163, 184), scale=2)
        canvas.draw_line(688, 470, 1328, 470, (51, 65, 85), thick=1.0)

        tb_vals: list[float | None] = []
        ta_vals: list[float | None] = []
        eff_vals: list[float | None] = []
        tok_eff_vals: list[float | None] = []

        for ti, tier in enumerate(table_tiers):
            rgb, _ = _tier_style(tier, ti)
            is_disq = _tier_is_disqualified(tier)
            ry = 476 + ti * t_pitch
            tb = _get_track_b_stats(tier, non_ui_domains)
            ta = _get_track_a_stats(tier)
            tel = tier.get("telemetry", {})
            tb_m = 0.0 if is_disq else float(tb["mean"])
            tb_s_str = "0.0" if is_disq else _fmt_num(tb.get("std"), ".1f", "NA")
            p100_raw = tel.get("points_per_100_tool_calls_mean")
            p10k_raw = tel.get("points_per_10k_output_tokens_mean")
            p100: float | None = (0.0 if is_disq else (float(p100_raw) if p100_raw is not None else None))
            p10k: float | None = (0.0 if is_disq else (float(p10k_raw) if p10k_raw is not None else None))
            tb_vals.append(tb_m)
            ta_vals.append(0.0 if (is_disq and ta is not None) else (float(ta["mean"]) if ta is not None else None))
            eff_vals.append(p100)
            tok_eff_vals.append(p10k)

            canvas.fill_rect(690, ry + 2, 8, 10, rgb)
            sl = _fit_short_label(str(tier.get("short_label") or f"C{ti + 1}"), 5)
            canvas.draw_text(702, ry, _fit_text(f"C{ti + 1}:{sl}", 104, 2), (248, 250, 252), scale=2)
            _draw_text_right(canvas, 954, ry, f"{tb_m:.1f}+-{tb_s_str}", (248, 113, 113) if is_disq else (226, 232, 240), scale=2)
            if has_any_ui:
                if ta is not None:
                    ta_m = 0.0 if is_disq else float(ta["mean"])
                    ta_s_str = "0.0" if is_disq else _fmt_num(ta.get("std"), ".1f", "NA")
                    _draw_text_right(canvas, 1096, ry, f"{ta_m:.1f}+-{ta_s_str}", (248, 113, 113) if is_disq else (226, 232, 240), scale=2)
                else:
                    _draw_text_right(canvas, 1096, ry, "N/A", (148, 163, 184), scale=2)
            else:
                _draw_text_right(canvas, 1096, ry, f"{float(tel.get('tool_calls_mean', 0.0)):.0f}", (226, 232, 240), scale=2)
            if p100 is None:
                _draw_text_right(canvas, 1184, ry, "N/A", (148, 163, 184), scale=2)
            else:
                _draw_text_right(canvas, 1184, ry, f"{p100:.1f}" if abs(p100) < 100.0 else f"{p100:.0f}", (226, 232, 240), scale=2)
            if p10k is None:
                _draw_text_right(canvas, 1272, ry, "N/A", (148, 163, 184), scale=2)
            else:
                _draw_text_right(canvas, 1272, ry, f"{p10k:.2f}" if abs(p10k) < 100.0 else f"{p10k:.1f}", (226, 232, 240), scale=2)
            iso_txt, iso_rgb, _ = _tier_iso_badge_text(tier)
            _draw_text_right(canvas, 1326, ry, iso_txt, iso_rgb, scale=2)

        canvas.draw_line(688, 588, 1328, 588, card_border, thick=1.0)
        max_tok_eff = max([v for v in tok_eff_vals if v is not None] or [1.0])
        max_tool_eff = max([v for v in eff_vals if v is not None] or [1.0])
        bar_specs = [
            (690, 598, f"TRK-B (/{non_ui_max})", tb_vals, float(non_ui_max), 88, lambda v: f"{v:.1f}"),
            (
                906,
                598,
                f"TRK-A (/{full_max})" if has_any_ui else "PTS/10K TOK",
                ta_vals if has_any_ui else tok_eff_vals,
                float(full_max) if has_any_ui else max_tok_eff,
                88,
                (lambda v: f"{v:.1f}") if has_any_ui else (lambda v: f"{v:.2f}"),
            ),
            (
                1122,
                598,
                "PTS / 100 TOOLS",
                eff_vals,
                max_tool_eff,
                88,
                lambda v: f"{v:.1f}",
            ),
        ]

    for bx0, by0, btitle, vals, max_v, track_w, fmt_fn in bar_specs:
        canvas.draw_text(bx0, by0, btitle, (148, 163, 184), scale=2)
        denom = max_v if max_v > 0.0 else 1.0
        for ti, val in enumerate(vals):
            tier = table_tiers[ti]
            rgb, _ = _tier_style(tier, ti)
            is_disq = _tier_is_disqualified(tier)
            ry = by0 + 22 + ti * bar_pitch
            canvas.draw_text(bx0, ry, f"C{ti + 1}", rgb, scale=2)
            canvas.fill_rect(bx0 + 30, ry + 2, track_w, 10, (30, 41, 59))
            if is_disq:
                canvas.draw_text(bx0 + 30 + track_w + 6, ry, "DISQ", (248, 113, 113), scale=2)
            elif val is None:
                canvas.draw_text(bx0 + 30 + track_w + 6, ry, "N/A", (148, 163, 184), scale=2)
            else:
                fw = max(2, int(round(track_w * min(1.0, val / denom)))) if val > 0.0 else 0
                if fw > 0:
                    canvas.fill_rect(bx0 + 30, ry + 2, fw, 10, rgb)
                canvas.draw_text(bx0 + 30 + track_w + 6, ry, _ascii_safe(fmt_fn(val)), (226, 232, 240), scale=2)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    out_png.write_bytes(canvas.to_png_bytes())


def generate_png_chart_v5(report: dict[str, Any], out_png: Path) -> None:
    """Render 1360x780 single-scorecard 3-panel PNG chart via BitmapCanvas."""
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
    ver_tag = f"V{ver} APEX" if is_apex else (f"V{ver} FRONTIER" if is_frontier else f"V{ver}")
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
    canvas = BitmapCanvas(w, h, bg_rgb=(7, 11, 20))
    accent_rgb = (239, 68, 68) if is_disq else (56, 189, 248)

    canvas.draw_text(24, 14, _fit_text(f"AIBENCH-2026 {ver_tag} CAPABILITY PROFILE ({d_cnt} DOMAINS)", w - 48, 3), (248, 250, 252), scale=3)
    if is_disq:
        sub = f"SYS: {sys_name} / DISQUALIFIED (0.0)"
    else:
        sub = f"SYS: {sys_name} / TRK-B: {tb_tot:.1f}/{non_ui_max}" + (f" / TRK-A: {ta_tot:.1f}/{full_max}" if ta_tot is not None else "")
        if has_embedded_vis and ev_max > 0:
            sub += f" / EMBEDDED VIS: {ev_tot:.1f}/{ev_max}"
        if cat_info is not None:
            sub += f" / THETA:{cat_info['theta']:.2f} SE:{cat_info['se']:.2f}"
    canvas.draw_text(24, 46, _fit_text(sub, w - 48, 2), (148, 163, 184), scale=2)

    card_bg = (15, 23, 42)
    card_border = (30, 41, 59)
    for cx0, cy0, cw, ch in ((20, 74, 636, 686), (672, 74, 668, 292), (672, 382, 668, 378)):
        canvas.fill_rect(cx0, cy0, cw, ch, card_bg)
        canvas.stroke_rect(cx0, cy0, cw, ch, card_border, thick=1)

    if use_cat_radar:
        p1_hdr = f"{d_cnt}-DOMAIN CAT GAUGE (THETA 0..5.5)" if d_cnt < 3 else f"{d_cnt}-AXIS CAT 2PL-IRT RADAR (THETA / 5.5)"
    else:
        p1_hdr = f"{d_cnt}-DOMAIN CAPABILITY GAUGE (% MAX)" if d_cnt < 3 else f"{d_cnt}-AXIS CAPABILITY RADAR (% OF MAX)"
    canvas.draw_text(38, 88, _fit_text(p1_hdr, 600, 2), (226, 232, 240), scale=2)
    pseudo_tier: dict[str, Any] = {
        "short_label": sys_name[:12],
        "has_ui": has_ui,
        "disqualified": is_disq,
        "domains": {d: {"mean": float(scores.get(d, 0.0) or 0.0), "max_points": dom_max_map.get(d, 100.0)} for d in active_domains},
    }
    if cat_info is not None and cat_info["pdt"]:
        pseudo_tier["adaptive_summary"] = {"per_domain_theta": cat_info["pdt"]}
    if d_cnt < 3:
        _draw_low_dim_panel_png(canvas, active_domains, [pseudo_tier], use_cat_radar, dom_max_map, single_accent=accent_rgb)
    else:
        rcx, rcy, max_r = 338.0, 356.0, 146.0
        n_ax = d_cnt
        ring_specs = (
            [(t_v / _CAT_THETA_MAX * 100.0, "5.5" if t_v == 5.5 else ("" if t_v == 5.0 else str(int(t_v)))) for t_v in (1.0, 2.0, 3.0, 4.0, 5.0, 5.5)]
            if use_cat_radar
            else [(float(p), str(p)) for p in (20, 40, 60, 80, 100)]
        )
        for ring_pct, ring_lbl in ring_specs:
            ring_col = (51, 65, 85) if ring_pct >= 99.5 else (35, 48, 68)
            rpts = [_radar_vertex(rcx, rcy, max_r, -math.pi / 2 + i * (2 * math.pi / n_ax), ring_pct) for i in range(n_ax)]
            for i in range(n_ax):
                canvas.draw_line(rpts[i][0], rpts[i][1], rpts[(i + 1) % n_ax][0], rpts[(i + 1) % n_ax][1], ring_col, thick=1.0)
            if ring_lbl:
                canvas.draw_text(int(rcx) + 5, int(rcy - max_r * (ring_pct / 100.0)) + 2, ring_lbl, (100, 116, 139), scale=1)

        geom = _compute_radar_geometry(active_domains, rcx, rcy, max_r, rx_lbl=176.0, ry_lbl=178.0, y_min=168.0, y_max=548.0, min_gap=38.0)
        for sp in geom:
            ang = sp["ang"]
            canvas.draw_line(rcx, rcy, rcx + max_r * math.cos(ang), rcy + max_r * math.sin(ang), (35, 48, 68), thick=1.0)

        vals = _radar_tier_values(pseudo_tier, active_domains, use_cat_radar, dom_max_map)
        _draw_polygon_for_values(canvas, None, rcx, rcy, max_r, active_domains, vals, accent_rgb, "#38bdf8", thick=2.6, dot_r=4.5, fill_alpha=0.22)

        for sp in geom:
            dom = sp["dom"]
            align = sp["align"]
            ax, ay = int(round(sp["ax"])), int(round(sp["ay"]))
            y_name = ay - 12 if align != "center" else (ay - 22 if sp["sa"] < 0 else ay - 10)
            y_sc = y_name + 17
            d_mx = dom_max_map.get(dom, 100.0)
            sc_raw = float(scores.get(dom, 0.0) or 0.0)
            if is_disq:
                sc_str = "DISQ"
            elif dom == "UI" and not has_ui:
                sc_str = "N/A"
            elif use_cat_radar and isinstance(cat_info["pdt"].get(dom), dict) and "theta" in cat_info["pdt"][dom]:
                sc_str = f"TH:{float(cat_info['pdt'][dom]['theta']):.2f}"
            else:
                sc_str = f"{sc_raw:.0f}/{d_mx:.0f}" if abs(d_mx - 100.0) > 1e-6 else f"{sc_raw:.1f}"
            if align == "center":
                canvas.draw_text(ax, y_name, _fit_text(dom, 130, 2), (226, 232, 240), scale=2, center=True)
                canvas.draw_text(ax, y_sc, sc_str, accent_rgb, scale=2, center=True)
            elif align == "left":
                ax = min(ax, 644 - _text_px_width(dom, 2))
                canvas.draw_text(ax, y_name, _fit_text(dom, 130, 2), (226, 232, 240), scale=2)
                canvas.draw_text(ax, y_sc, sc_str, accent_rgb, scale=2)
            else:
                ax = max(ax, 32 + _text_px_width(dom, 2))
                _draw_text_right(canvas, ax, y_name, _fit_text(dom, 130, 2), (226, 232, 240), scale=2)
                _draw_text_right(canvas, ax, y_sc, sc_str, accent_rgb, scale=2)

    canvas.fill_rect(32, 624, 612, 118, (10, 16, 30))
    canvas.stroke_rect(32, 624, 612, 118, card_border, thick=1)
    canvas.draw_text(46, 636, _fit_text(f"SYS: {sys_name}", 580, 2), (248, 250, 252), scale=2)
    a_disp = f"{ta_tot:.1f}/{full_max}" if ta_tot is not None else "N/A"
    if cat_info is not None:
        cat_line = f"CAT THETA: {cat_info['theta']:.3f}  SE: {cat_info['se']:.3f}"
        if cat_info["bank"] > 0:
            cat_line += f"  ITEMS: {cat_info['items']:.0f}/{cat_info['bank']}"
        canvas.draw_text(46, 662, _fit_text(cat_line, 580, 2), (56, 189, 248), scale=2)
        canvas.draw_text(46, 688, _fit_text(f"TRACK B: {tb_tot:.1f}/{non_ui_max}" + (f"   TRACK A: {a_disp}" if has_ui else ""), 580, 2), (203, 213, 225), scale=2)
        iso_y = 714
    elif has_embedded_vis and ev_max > 0:
        vis_names = "APEX-V1 + APEX-V2" if is_apex else "SPATIAL-V3 + EXPLORE-V3"
        canvas.draw_text(46, 662, _fit_text(f"TRK-B: {tb_tot:.1f}/{non_ui_max}   TRK-A: {a_disp}", 580, 2), (203, 213, 225), scale=2)
        canvas.draw_text(46, 688, _fit_text(f"EMBEDDED VIS: {ev_tot:.1f}/{ev_max} ({vis_names})", 580, 2), (56, 189, 248), scale=2)
        iso_y = 714
    else:
        canvas.draw_text(46, 668, _fit_text(f"TRACK B: {tb_tot:.1f}/{non_ui_max}" + (f"   TRACK A: {a_disp}" if has_ui else ""), 580, 2), (203, 213, 225), scale=2)
        iso_y = 700
    iso_lbl = "STATUS: DISQUALIFIED (VIOLATION)" if is_disq else "STATUS: ISOLATION VERIFIED"
    canvas.draw_text(46, iso_y, iso_lbl, (248, 113, 113) if is_disq else (52, 211, 153), scale=2)

    # Panel 2: Difficulty / Frontier Tier / Apex Pillar Curve
    if is_apex:
        a_pillars = _apex_pillar_buckets_report(report, tasks, active_domains, is_disq)
        active_a_keys = [pk for pk in _APEX_ALL_PILLAR_KEYS if int(a_pillars[pk].get("max_points", 0) or 0) > 0]
        if not active_a_keys:
            active_a_keys = list(_APEX_PILLAR_KEYS)
        p2_a_ttl = f"APEX PILLAR PROFILE ({active_a_keys[0]} -> {active_a_keys[-1]})"
        canvas.draw_text(690, 88, _fit_text(p2_a_ttl, 630, 2), (226, 232, 240), scale=2)
        gx0, gx1, gy_top, gy_bot = 746, 1292, 150, 296
        gh = gy_bot - gy_top
        for yp in (0, 25, 50, 75, 100):
            yy = int(round(gy_bot - gh * (yp / 100.0)))
            canvas.draw_line(gx0, yy, gx1, yy, (35, 48, 68), thick=1.0)
            _draw_text_right(canvas, gx0 - 8, yy - 6, f"{yp}%", (100, 116, 139), scale=2)
        n_ak = len(active_a_keys)
        x_pts = [
            int(gx0 + 46 + (i * ((gx1 - gx0 - 92) / max(1, n_ak - 1)) if n_ak > 1 else (gx1 - gx0 - 92) / 2.0))
            for i in range(n_ak)
        ]
        lv_pts_a: list[tuple[int, float, str, float, int]] = []
        for i, pk in enumerate(active_a_keys):
            info = a_pillars[pk]
            mx_v = int(info.get("max_points", 0) or 0)
            pv = 0.0 if is_disq else float(info.get("percentage", 0.0) or 0.0)
            yy = gy_bot - gh * (max(0.0, min(100.0, pv)) / 100.0)
            lv_pts_a.append((x_pts[i], yy, pk, pv, mx_v))
        for i in range(len(lv_pts_a) - 1):
            canvas.draw_line(lv_pts_a[i][0], lv_pts_a[i][1], lv_pts_a[i + 1][0], lv_pts_a[i + 1][1], accent_rgb, thick=2.4)
        for idx_a, (xx, yy, pk, pv, mx_v) in enumerate(lv_pts_a):
            canvas.fill_circle(float(xx), yy, 4.5, accent_rgb)
            steep_rise = idx_a + 1 < len(lv_pts_a) and (lv_pts_a[idx_a + 1][3] - pv) > 35.0 and pv < 75.0
            lbl_y = int(yy) + 10 if (steep_rise and int(yy) + 24 < gy_bot) else (int(yy) - 22)
            canvas.draw_text(xx, lbl_y, f"{pv:.1f}%", accent_rgb, scale=2, center=True)
            canvas.draw_text(xx, gy_bot + 10, pk, (203, 213, 225), scale=2, center=True)
            canvas.draw_text(xx, gy_bot + 28, f"({mx_v})", (148, 163, 184), scale=2, center=True)

        # Panel 3: Apex 7 x 2 Individual Task Score Heatmap
        canvas.draw_text(690, 396, _fit_text(f"{total_obs_tasks}-TASK SCORE HEATMAP ({d_cnt} DOMAINS)", 630, 2), (226, 232, 240), scale=2)
        mx0, my0 = 808, 440
        cw = 250
        ch_h = max(24, min(42, 294 // max(1, d_cnt)))
        canvas.draw_text(mx0 + cw // 2, my0 - 18, "PRIMARY (100)", (148, 163, 184), scale=2, center=True)
        canvas.draw_text(mx0 + cw + cw // 2, my0 - 18, "SECOND / VIS", (148, 163, 184), scale=2, center=True)
        for r_i, dom in enumerate(active_domains):
            ry = my0 + r_i * ch_h
            _draw_text_right(canvas, mx0 - 10, ry + max(2, (ch_h - 14) // 2), _fit_text(dom, 114, 2), (226, 232, 240), scale=2)
            row_items = _single_report_apex_heatmap(tasks, dom, is_disq)
            for c_i in range(2):
                rx = mx0 + c_i * cw
                if c_i >= len(row_items):
                    canvas.fill_rect(rx + 4, ry + 2, cw - 8, ch_h - 4, (30, 41, 59))
                    canvas.stroke_rect(rx + 4, ry + 2, cw - 8, ch_h - 4, (51, 65, 85), thick=1)
                    canvas.draw_text(rx + cw // 2, ry + max(2, (ch_h - 14) // 2), "-", (100, 116, 139), scale=2, center=True)
                    continue
                short_id, sv, mv = row_items[c_i]
                col = (127, 29, 29) if is_disq else _score_bucket_rgb(sv / max(1.0, float(mv)))
                canvas.fill_rect(rx + 4, ry + 2, cw - 8, ch_h - 4, col)
                canvas.draw_text(
                    rx + cw // 2,
                    ry + max(2, (ch_h - 14) // 2),
                    f"{short_id}: {sv:.1f}/{int(round(mv))}",
                    (255, 255, 255),
                    scale=2,
                    center=True,
                )
    elif is_frontier:
        f_tiers = _frontier_tier_buckets_report(report, tasks, active_domains, is_disq)
        active_f_keys = [tk for tk in _FRONTIER_TIER_KEYS if int(f_tiers[tk].get("max_points", 0) or 0) > 0]
        if not active_f_keys:
            active_f_keys = ["F1", "F2"]
        canvas.draw_text(690, 88, f"FRONTIER TIER CURVE ({' -> '.join(active_f_keys)})", (226, 232, 240), scale=2)
        gx0, gx1, gy_top, gy_bot = 746, 1292, 134, 304
        gh = gy_bot - gy_top
        for yp in (0, 25, 50, 75, 100):
            yy = int(round(gy_bot - gh * (yp / 100.0)))
            canvas.draw_line(gx0, yy, gx1, yy, (35, 48, 68), thick=1.0)
            _draw_text_right(canvas, gx0 - 8, yy - 6, f"{yp}%", (100, 116, 139), scale=2)
        n_fk = len(active_f_keys)
        x_pts = [
            int(gx0 + 56 + (i * ((gx1 - gx0 - 112) / max(1, n_fk - 1)) if n_fk > 1 else (gx1 - gx0 - 112) / 2.0))
            for i in range(n_fk)
        ]
        lv_pts: list[tuple[int, float, str, float, int]] = []
        for i, tk in enumerate(active_f_keys):
            info = f_tiers[tk]
            mx_v = int(info.get("max_points", 0) or 0)
            pv = 0.0 if is_disq else float(info.get("percentage", 0.0) or 0.0)
            yy = gy_bot - gh * (max(0.0, min(100.0, pv)) / 100.0)
            lv_pts.append((x_pts[i], yy, tk, pv, mx_v))
        for i in range(len(lv_pts) - 1):
            canvas.draw_line(lv_pts[i][0], lv_pts[i][1], lv_pts[i + 1][0], lv_pts[i + 1][1], accent_rgb, thick=2.4)
        for xx, yy, tk, pv, mx_v in lv_pts:
            canvas.fill_circle(float(xx), yy, 4.5, accent_rgb)
            canvas.draw_text(xx, int(yy) - 18, f"{pv:.1f}%", accent_rgb, scale=2, center=True)
            canvas.draw_text(xx, gy_bot + 14, f"{tk}({mx_v})", (203, 213, 225), scale=2, center=True)

        # Panel 3: Frontier 9 x 3 (F1 / F2 / V3) Heatmap
        f_cols = list(_FRONTIER_TIER_KEYS) if has_embedded_vis else ["F1", "F2"]
        canvas.draw_text(690, 396, _fit_text(f"{total_obs_tasks}-TASK SCORE HEATMAP ({d_cnt} X {'/'.join(f_cols)})", 630, 2), (226, 232, 240), scale=2)
        mx0, my0 = 804, 440
        cw = 504 // len(f_cols)
        ch_h = max(22, min(40, 290 // max(1, d_cnt)))
        for c_i, tk in enumerate(f_cols):
            canvas.draw_text(mx0 + c_i * cw + cw // 2, my0 - 18, tk, (148, 163, 184), scale=2, center=True)
        for r_i, dom in enumerate(active_domains):
            ry = my0 + r_i * ch_h
            _draw_text_right(canvas, mx0 - 10, ry + max(2, (ch_h - 14) // 2), _fit_text(dom, 110, 2), (226, 232, 240), scale=2)
            dom_bk = _single_report_frontier_heatmap(tasks, dom, is_disq)
            for c_i, tk in enumerate(f_cols):
                rx = mx0 + c_i * cw
                sv, mv, cnt_i = dom_bk[tk]
                if cnt_i == 0 or mv <= 0.0:
                    canvas.fill_rect(rx + 3, ry + 2, cw - 6, ch_h - 4, (30, 41, 59))
                    canvas.stroke_rect(rx + 3, ry + 2, cw - 6, ch_h - 4, (51, 65, 85), thick=1)
                    canvas.draw_text(rx + cw // 2, ry + max(2, (ch_h - 14) // 2), "-", (100, 116, 139), scale=2, center=True)
                    continue
                col = (127, 29, 29) if is_disq else _score_bucket_rgb(sv / max(1.0, float(mv)))
                canvas.fill_rect(rx + 3, ry + 2, cw - 6, ch_h - 4, col)
                canvas.draw_text(rx + cw // 2, ry + max(2, (ch_h - 14) // 2), f"{sv:.1f}/{int(round(mv))}", (255, 255, 255), scale=2, center=True)
    else:
        # Panel 2: Decay
        canvas.draw_text(690, 88, "DIFFICULTY GRADIENT CURVE (L1 -> L4)", (226, 232, 240), scale=2)
        gx0, gx1, gy_top, gy_bot = 746, 1292, 134, 304
        gh = gy_bot - gy_top
        for yp in (0, 25, 50, 75, 100):
            yy = int(round(gy_bot - gh * (yp / 100.0)))
            canvas.draw_line(gx0, yy, gx1, yy, (35, 48, 68), thick=1.0)
            _draw_text_right(canvas, gx0 - 8, yy - 6, f"{yp}%", (100, 116, 139), scale=2)

        x_pts = [int(gx0 + 36 + i * ((gx1 - gx0 - 72) / 3.0)) for i in range(4)]
        lv_pts = []
        for i, lk in enumerate(_LEVEL_KEYS):
            info = lv_bk.get(lk) or {}
            mx_v = int(info.get("max_points", 0) or 0)
            if info.get("percentage") is None or mx_v <= 0:
                canvas.draw_text(x_pts[i], gy_bot + 14, f"{lk}(-)", (100, 116, 139), scale=2, center=True)
                continue
            pv = 0.0 if is_disq else float(info.get("percentage", 0.0))
            yy = gy_bot - gh * (max(0.0, min(100.0, pv)) / 100.0)
            lv_pts.append((x_pts[i], yy, lk, pv, mx_v))
        for i in range(len(lv_pts) - 1):
            canvas.draw_line(lv_pts[i][0], lv_pts[i][1], lv_pts[i + 1][0], lv_pts[i + 1][1], accent_rgb, thick=2.4)
        for xx, yy, lk, pv, mx_v in lv_pts:
            canvas.fill_circle(float(xx), yy, 4.5, accent_rgb)
            canvas.draw_text(xx, int(yy) - 18, f"{pv:.0f}%", accent_rgb, scale=2, center=True)
            canvas.draw_text(xx, gy_bot + 14, f"{lk}({mx_v})", (203, 213, 225), scale=2, center=True)

        # Panel 3: Objective Heatmap
        canvas.draw_text(690, 396, _fit_text(f"{total_obs_tasks}-TASK SCORE HEATMAP ({d_cnt} X 4)", 630, 2), (226, 232, 240), scale=2)
        mx0, my0, cw = 804, 440, 126
        ch_h = max(22, min(40, 290 // max(1, d_cnt)))
        for c_i, lk in enumerate(_LEVEL_KEYS):
            canvas.draw_text(mx0 + c_i * cw + cw // 2, my0 - 18, lk, (148, 163, 184), scale=2, center=True)
        for r_i, dom in enumerate(active_domains):
            ry = my0 + r_i * ch_h
            _draw_text_right(canvas, mx0 - 10, ry + max(2, (ch_h - 14) // 2), _fit_text(dom, 110, 2), (226, 232, 240), scale=2)
            dom_bk, _ = _single_report_heatmap_buckets(tasks, dom, is_disq)
            for c_i, lk in enumerate(_LEVEL_KEYS):
                rx = mx0 + c_i * cw
                if dom == "UI" and not has_ui:
                    canvas.fill_rect(rx + 3, ry + 2, cw - 6, ch_h - 4, (30, 41, 59))
                    canvas.stroke_rect(rx + 3, ry + 2, cw - 6, ch_h - 4, (71, 85, 105), thick=1)
                    canvas.draw_text(rx + cw // 2, ry + max(2, (ch_h - 14) // 2), "N/A", (148, 163, 184), scale=2, center=True)
                    continue
                sv, mv, cnt_i = dom_bk[lk]
                if cnt_i == 0 or mv <= 0.0:
                    canvas.fill_rect(rx + 3, ry + 2, cw - 6, ch_h - 4, (30, 41, 59))
                    canvas.stroke_rect(rx + 3, ry + 2, cw - 6, ch_h - 4, (51, 65, 85), thick=1)
                    canvas.draw_text(rx + cw // 2, ry + max(2, (ch_h - 14) // 2), "-", (100, 116, 139), scale=2, center=True)
                    continue
                col = (127, 29, 29) if is_disq else _score_bucket_rgb(sv / max(1.0, float(mv)))
                canvas.fill_rect(rx + 3, ry + 2, cw - 6, ch_h - 4, col)
                canvas.draw_text(rx + cw // 2, ry + max(2, (ch_h - 14) // 2), f"{sv:.0f}/{int(round(mv))}", (255, 255, 255), scale=2, center=True)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    out_png.write_bytes(canvas.to_png_bytes())
