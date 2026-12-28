"""Shared Visualization, Formatting, Geometry & Schema Helpers for AIBench-2026 (v4–v10 Apex).

Deduplicates constants and helpers shared across engine/viz/{png,svg,html}.py,
engine/visualizer_v5.py, engine/radar_chart.py, and engine/aggregator.py.
Pure stdlib + engine.rasterizer.BitmapCanvas.
"""

from __future__ import annotations

import math
import re
from typing import Any

from engine.rasterizer import BitmapCanvas

V5_DOMAIN_META: list[tuple[str, str, str]] = [
    ("MATH", "数学结构与不变量", "Math & Invariants"),
    ("SPATIAL", "高维空间与运动拓扑", "Spatial & Kinematics"),
    ("LOGIC", "认知逻辑与对抗博弈", "Logic & Games"),
    ("ALGO", "受限资源与对抗算法", "Algorithms"),
    ("EXPLORE", "黑盒探索与系统逆向", "Black-Box Explore"),
    ("DEBUG", "多文件代码库调试与排障", "Codebase Debug"),
    ("TOOL", "工具契约与Schema演化", "Tool & Drift"),
    ("PLAN", "长程不可逆动态规划", "Dynamic Planning"),
    ("EPISTEMIC", "证据校准与抗注入推理", "Epistemic Guard"),
    ("UI", "状态耦合视觉UI交互", "Visual UI"),
]

V5_DOMAIN_MAP: dict[str, tuple[str, str]] = {k: (zh, en) for k, zh, en in V5_DOMAIN_META}
V5_DOMAIN_MAP["STRATEGY"] = ("战争迷雾战术博弈", "Strategy Arena")
V5_CANONICAL_ORDER: list[str] = [k for k, _, _ in V5_DOMAIN_META]
APEX_V10_CANONICAL_ORDER: list[str] = [
    "MATH",
    "SPATIAL",
    "LOGIC",
    "ALGO",
    "DEBUG",
    "EXPLORE",
    "STRATEGY",
]
_LEVEL_KEYS: list[str] = ["L1", "L2", "L3", "L4"]
_FRONTIER_TIER_KEYS: list[str] = ["F1", "F2", "V3"]
_APEX_PILLAR_KEYS: list[str] = ["THEORY", "SYSTEM", "PHYS", "ARENA"]
_APEX_ALL_PILLAR_KEYS: list[str] = ["THEORY", "SYSTEM", "PHYS", "ARENA", "VIS"]
_APEX_PILLAR_TASKS: dict[str, tuple[str, ...]] = {
    "THEORY": ("APEX-M1", "APEX-M2", "APEX-L1"),
    "SYSTEM": ("APEX-A1", "APEX-A2", "APEX-D1"),
    "PHYS": ("APEX-S1", "APEX-E1"),
    "ARENA": ("APEX-P1",),
    "VIS": ("APEX-V1", "APEX-V2"),
}
_CAT_THETA_MAX: float = 5.5
_FONT_ALLOWED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.%/\\-:()[]+=><!,_ ")

# Cross-platform CJK-safe sans-serif font stacks (macOS PingFang SC, Linux Noto Sans CJK SC, Windows Microsoft YaHei)
FONT_SANS_SVG = "system-ui, -apple-system, Segoe UI, PingFang SC, Noto Sans CJK SC, Microsoft YaHei, sans-serif"
FONT_SANS_CSS = "system-ui, -apple-system, 'Segoe UI', 'PingFang SC', 'Noto Sans CJK SC', 'Microsoft YaHei', sans-serif"

_TIER_STYLE_BY_ID: dict[str, tuple[tuple[int, int, int], str]] = {
    "tier1_hydrogen_xhigh": ((56, 189, 248), "#38bdf8"),
    "tier2_hydrogen_high": ((168, 85, 247), "#a855f7"),
    "tier3_sonnet55_medium": ((16, 185, 129), "#10b981"),
    "tier1_carbon_high": ((56, 189, 248), "#38bdf8"),
    "tier2_flash": ((168, 85, 247), "#a855f7"),
    "tier3_flash_lite": ((234, 179, 8), "#eab308"),
}

_PALETTE: list[tuple[tuple[int, int, int], str]] = [
    ((56, 189, 248), "#38bdf8"),   # Sky Cyan
    ((168, 85, 247), "#a855f7"),   # Violet
    ((16, 185, 129), "#10b981"),   # Emerald
    ((245, 158, 11), "#f59e0b"),   # Amber
    ((251, 113, 133), "#fb7185"),  # Rose
    ((129, 140, 248), "#818cf8"),  # Indigo
    ((45, 212, 191), "#2dd4bf"),   # Teal
    ((251, 146, 60), "#fb923c"),   # Orange
]
_DISQ_COLOR: tuple[tuple[int, int, int], str] = ((239, 68, 68), "#ef4444")


# ============================================================================
# Shared Formatting, Color & Text-Fitting Helpers
# ============================================================================

def _fmt_num(val: Any, fmt: str = ".2f", fallback: str = "—") -> str:
    """Safely format optional numeric metrics that may be None (e.g. when N < 2 or denom == 0)."""
    if val is None:
        return fallback
    try:
        fv = float(val)
        if math.isnan(fv) or math.isinf(fv):
            return fallback
        return format(fv, fmt)
    except (TypeError, ValueError):
        return fallback


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        fv = float(val)
        return default if (math.isnan(fv) or math.isinf(fv)) else fv
    except (TypeError, ValueError):
        return default


def _ascii_safe(text: str) -> str:
    """Normalize text into characters rendered cleanly by FONT_5X7."""
    replacements = (
        ("±", "+-"),
        ("—", "-"),
        ("–", "-"),
        ("×", "X"),
        ("→", "->"),
        ("·", " "),
        ("&", "+"),
        ("|", "/"),
        ("Δ", "D"),
    )
    out = text
    for src, dst in replacements:
        out = out.replace(src, dst)
    out = out.upper()
    return "".join(ch if ch in _FONT_ALLOWED else " " for ch in out)


def _text_px_width(text: str, scale: int = 2) -> int:
    """Return pixel width of ASCII string rendered by BitmapCanvas.draw_text."""
    if not text:
        return 0
    return len(text) * (6 * scale) - scale


def _fit_text(text: str, max_px: int, scale: int = 2) -> str:
    """Truncate ASCII-safe text to stay strictly within max_px."""
    safe = _ascii_safe(text).strip()
    if _text_px_width(safe, scale) <= max_px:
        return safe
    char_step = 6 * scale
    max_chars = max(1, (max_px + scale) // char_step)
    if max_chars <= 3:
        return safe[:max_chars]
    return safe[: max_chars - 2].rstrip() + ".."


def _fit_svg_text(text: str, max_chars: int) -> str:
    """Truncate Unicode text cleanly with ellipsis for bounded SVG slots."""
    s = str(text).strip()
    if len(s) <= max_chars:
        return s
    if max_chars <= 2:
        return s[:max_chars]
    return s[: max_chars - 1].rstrip() + "…"


def _fit_short_label(label: str, max_chars: int = 14) -> str:
    """Abbreviate candidate/tier label cleanly into <= max_chars ASCII chars."""
    safe = _ascii_safe(label).strip()
    if len(safe) <= max_chars:
        return safe
    compact = (
        safe.replace("HYDROGEN", "HYD")
        .replace("CARBON", "CRB")
        .replace("SONNET", "SON")
        .replace("FLASH-LITE", "FL-LT")
        .replace("MEDIUM", "MED")
        .replace("HARNESS", "HRN")
    )
    return compact[:max_chars].rstrip()


def _draw_text_right(
    canvas: BitmapCanvas,
    right_x: int,
    y: int,
    text: str,
    rgb: tuple[int, int, int],
    scale: int = 2,
) -> None:
    """Draw right-aligned ASCII text ending at right_x."""
    safe = _ascii_safe(text)
    canvas.draw_text(right_x - _text_px_width(safe, scale), y, safe, rgb, scale=scale)


def _fmt_tokens(val: float) -> str:
    """Format large token counts concisely."""
    if val >= 1_000_000.0:
        return f"{val / 1_000_000.0:.2f}M"
    if val >= 1_000.0:
        return f"{val / 1_000.0:.1f}K"
    return f"{val:.0f}"


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int] | None:
    """Parse '#rrggbb' or 'rrggbb' hex color string into (r, g, b)."""
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) != 6:
        return None
    try:
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return None


def _normalize_hex_color(hex_color: str) -> tuple[tuple[int, int, int], str] | None:
    """Validate hex color and always return ((r, g, b), '#rrggbb') with leading '#'."""
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) != 6:
        return None
    try:
        rgb = (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return None
    return rgb, f"#{cleaned.lower()}"


def _score_bucket_hex(ratio: float) -> str:
    """Return dark-mode heatmap badge hex color for normalized score ratio in [0, 1]."""
    if ratio >= 0.90:
        return "#059669"
    if ratio >= 0.65:
        return "#0284c7"
    if ratio >= 0.30:
        return "#b45309"
    if ratio > 0.0:
        return "#7f1d1d"
    return "#1e293b"


def _score_bucket_rgb(ratio: float) -> tuple[int, int, int]:
    """Return dark-mode heatmap badge RGB tuple for normalized score ratio in [0, 1]."""
    if ratio >= 0.90:
        return (5, 150, 105)
    if ratio >= 0.65:
        return (2, 132, 199)
    if ratio >= 0.30:
        return (180, 83, 9)
    if ratio > 0.0:
        return (127, 29, 29)
    return (30, 41, 59)


def _deconflict_y(
    items: list[tuple[int, float]],
    min_gap: float,
    y_min: float,
    y_max: float,
) -> dict[int, float]:
    """Adjust vertical label positions to avoid overlap within [y_min, y_max]."""
    ordered = sorted(items, key=lambda pair: pair[1])
    placed: list[tuple[int, float]] = []
    for key, target_y in ordered:
        yy = max(y_min, min(y_max, target_y))
        if placed and yy - placed[-1][1] < min_gap:
            yy = placed[-1][1] + min_gap
        placed.append((key, yy))
    if placed and placed[-1][1] > y_max:
        overflow = placed[-1][1] - y_max
        placed = [(k, y - overflow) for k, y in placed]
        for idx in range(len(placed) - 2, -1, -1):
            if placed[idx + 1][1] - placed[idx][1] < min_gap:
                placed[idx] = (placed[idx][0], placed[idx + 1][1] - min_gap)
        for idx, (k, y) in enumerate(placed):
            placed[idx] = (k, max(y_min, min(y_max, y)))
    return dict(placed)


# ============================================================================
# Shared Domain, Task, Tier & CAT Extraction Helpers
# ============================================================================

def _tier_is_disqualified(tier: dict[str, Any]) -> bool:
    """Return True if a candidate/tier is globally disqualified."""
    if bool(tier.get("disqualified", False)):
        return True
    if "isolation_pass_rate" in tier and float(tier["isolation_pass_rate"]) == 0.0 and int(tier.get("n_seeds", 1)) > 0:
        return True
    if tier.get("isolation_verified") is False:
        runs = tier.get("runs", [])
        if not runs or all(bool(r.get("disqualified", False)) or r.get("isolation_verified") is False for r in runs):
            return True
    return False


def _tier_style(tier: dict[str, Any], idx: int) -> tuple[tuple[int, int, int], str]:
    """Return (RGB, '#rrggbb') color for a tier/candidate, normalizing hex prefixes."""
    if _tier_is_disqualified(tier):
        return _DISQ_COLOR
    tid = str(tier.get("tier_id") or tier.get("candidate_id") or "")
    if tid in _TIER_STYLE_BY_ID:
        return _TIER_STYLE_BY_ID[tid]
    raw_hex = tier.get("color")
    if isinstance(raw_hex, str):
        norm = _normalize_hex_color(raw_hex)
        if norm is not None:
            return norm
    return _PALETTE[idx % len(_PALETTE)]


def _order_domains(raw_domains: list[str], prefer_apex: bool = False) -> list[str]:
    """Order domains by canonical V5 or Apex v10 order while preserving custom domains."""
    seen: list[str] = []
    for d in raw_domains:
        ds = str(d).strip()
        if ds and ds not in seen:
            seen.append(ds)
    if prefer_apex or ("STRATEGY" in seen):
        canonical = [d for d in APEX_V10_CANONICAL_ORDER if d in seen]
        rest_v5 = [d for d in V5_CANONICAL_ORDER if d in seen and d not in canonical]
        extra = [d for d in seen if d not in canonical and d not in rest_v5]
        return canonical + rest_v5 + extra
    canonical = [d for d in V5_CANONICAL_ORDER if d in seen]
    extra = [d for d in seen if d not in V5_CANONICAL_ORDER]
    return canonical + extra


def _infer_task_domain(tid: str, item: Any = None) -> str:
    """Infer canonical domain key from a task entry or task ID prefix."""
    if isinstance(item, dict):
        d_raw = str(item.get("domain") or "").strip()
        if d_raw:
            return d_raw
    if "-" in tid:
        return tid.split("-", 1)[0].strip()
    return ""


def _normalize_tasks_map(raw_tasks: Any) -> dict[str, dict[str, Any]]:
    """Normalize nested {domain: {tid: info}} or flat {tid: info} tasks dicts cleanly."""
    if not isinstance(raw_tasks, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, val in raw_tasks.items():
        ks = str(key)
        if not isinstance(val, dict):
            continue
        if any(f in val for f in ("score", "max_points", "domain", "difficulty", "discrimination", "archetype")):
            dom = _infer_task_domain(ks, val)
            if dom:
                out.setdefault(dom, {})[ks] = val
        else:
            out.setdefault(ks, {})
            for tid, t_obj in val.items():
                out[ks][str(tid)] = t_obj
    return out


def _infer_task_level_bucket(tid: str, max_points: float) -> str:
    """Map task ID or max_points (10/20/30/40) to L1..L4 difficulty bucket."""
    up = str(tid).upper()
    if up.startswith("APEX-"):
        return "L4"
    m = re.search(r"-L([1-4])\b", tid, re.IGNORECASE)
    if m:
        return f"L{m.group(1)}"
    if up.endswith("-F1"):
        return "L3"
    if up.endswith("-F2") or up.endswith("-V3"):
        return "L4"
    if max_points <= 10.0:
        return "L1"
    if max_points <= 20.0:
        return "L2"
    if max_points <= 30.0:
        return "L3"
    return "L4"


def _infer_frontier_tier(tid: str) -> str:
    up = str(tid).strip().upper()
    if up.endswith("-F1"):
        return "F1"
    if up.endswith("-F2"):
        return "F2"
    if up.endswith("-V3"):
        return "V3"
    return ""


def _infer_apex_pillar(tid: str) -> str:
    up = str(tid).strip().upper()
    for pk, members in _APEX_PILLAR_TASKS.items():
        if up in members:
            return pk
    return ""


def _is_embedded_visual_tid(tid: str) -> bool:
    up = str(tid).strip().upper()
    return up.endswith("-V3") or up in ("APEX-V1", "APEX-V2")


def _task_sort_key(tid: str) -> tuple[int, int, str]:
    m_apex_v = re.match(r"^APEX-V(\d+)$", tid, re.IGNORECASE)
    if m_apex_v:
        return (1, int(m_apex_v.group(1)), tid)
    m_apex_n = re.match(r"^APEX-([A-Z]+)(\d+)$", tid, re.IGNORECASE)
    if m_apex_n:
        return (0, int(m_apex_n.group(2)), tid)
    m_l = re.search(r"-L(\d+)$", tid)
    if m_l:
        return (0, int(m_l.group(1)), tid)
    m_f = re.search(r"-F(\d+)$", tid)
    if m_f:
        return (0, int(m_f.group(1)), tid)
    m_v = re.search(r"-V(\d+)$", tid)
    if m_v:
        return (1, int(m_v.group(1)), tid)
    m_c = re.search(r"-C(\d+)$", tid)
    if m_c:
        return (2, int(m_c.group(1)), tid)
    return (3, 0, tid)


def _format_seed_short(seed: str, fallback_idx: int = 0) -> str:
    """Extract concise seed suffix like 's1' from 'v5_seed_1', 'seed-2', 'seed_v4_s3', etc."""
    s = str(seed or "").strip()
    if not s:
        return f"s{fallback_idx + 1}"
    m = re.search(r"(?:seed[_\-]?|s)(\d+)$", s, re.IGNORECASE)
    if m:
        return f"s{m.group(1)}"
    if len(s) <= 10:
        return s
    return f"{s[:4]}..{s[-4:]}"


def _run_col_label(
    tier: dict[str, Any] | str,
    run_idx: int | None = None,
    run: dict[str, Any] | None = None,
) -> str:
    """Format heatmap run column header or concise seed label.

    Supports both:
      - _run_col_label("v5_seed_1") -> "s1"
      - _run_col_label(tier_dict, run_idx, run_dict) -> "<TAG> s1"
    """
    if isinstance(tier, str) and run_idx is None and run is None:
        return _format_seed_short(tier, 0)
    tier_d = tier if isinstance(tier, dict) else {}
    run_d = run if isinstance(run, dict) else {}
    idx = int(run_idx or 0)
    short_lbl = str(tier_d.get("short_label") or tier_d.get("candidate_id") or f"C{idx + 1}")
    tag = short_lbl.split()[0] if short_lbl.split() else "C"
    seed = str(run_d.get("seed", "")).strip()
    s_lbl = _format_seed_short(seed, idx)
    return f"{tag} {s_lbl}"


def _infer_active_domains_report(report: dict[str, Any]) -> list[str]:
    """Infer ordered active domains for a single scorecard report."""
    pref_apex = _is_apex_v10(report)
    raw = report.get("active_domains")
    if isinstance(raw, list) and raw:
        return _order_domains([str(x) for x in raw], prefer_apex=pref_apex)
    found: list[str] = []
    dom_sc = report.get("domain_scores")
    if isinstance(dom_sc, dict):
        for dom, val in dom_sc.items():
            if val is not None and dom not in found:
                found.append(dom)
    for dom, val in _normalize_tasks_map(report.get("tasks")).items():
        if val and dom not in found:
            found.append(dom)
    return _order_domains(found, prefer_apex=pref_apex)


def _get_tiers(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract candidate/tier list from summary dict."""
    tiers = summary.get("tiers")
    if isinstance(tiers, list) and tiers:
        return [t for t in tiers if isinstance(t, dict)]
    cands = summary.get("candidates")
    if isinstance(cands, list) and cands:
        return [c for c in cands if isinstance(c, dict)]
    return []


def _infer_active_domains_summary(summary: dict[str, Any]) -> list[str]:
    """Infer ordered active domains for a multi-tier empirical summary."""
    pref_apex = _is_apex_v10(summary)
    raw = summary.get("active_domains")
    if isinstance(raw, list) and raw:
        return _order_domains([str(x) for x in raw], prefer_apex=pref_apex)
    found: list[str] = []
    for tier in _get_tiers(summary):
        doms = tier.get("domains")
        if isinstance(doms, dict):
            for dom, val in doms.items():
                if val is not None and dom not in found:
                    found.append(dom)
        for run in tier.get("runs", []):
            if not isinstance(run, dict):
                continue
            for key in ("domain_scores", "tasks"):
                sub = run.get(key)
                if isinstance(sub, dict):
                    for dom, val in sub.items():
                        if val is not None and dom not in found:
                            found.append(dom)
    return _order_domains(found, prefer_apex=pref_apex)


def _is_apex_v10(obj: dict[str, Any]) -> bool:
    """Return True if report or multi-tier summary belongs to Apex v10.0."""
    if not isinstance(obj, dict):
        return False
    if str(obj.get("suite", "")).strip().lower() in ("apex", "apex-v10", "apex_v10", "v10"):
        return True
    if str(obj.get("suite_version", "")).strip().startswith("10"):
        return True
    bench = str(obj.get("benchmark", "")).lower()
    if "apex" in bench and "v10" in bench:
        return True
    tasks = _normalize_tasks_map(obj.get("tasks"))
    if tasks and any(
        str(tid).upper().startswith("APEX-")
        for dmap in tasks.values()
        for tid in dmap
    ):
        return True
    for tier in _get_tiers(obj):
        if isinstance(tier.get("apex_pillars"), dict):
            return True
        for run in tier.get("runs", []) if isinstance(tier.get("runs"), list) else []:
            if isinstance(run, dict):
                rt = _normalize_tasks_map(run.get("tasks"))
                if any(str(tid).upper().startswith("APEX-") for dmap in rt.values() for tid in dmap):
                    return True
    return False


def _is_frontier_v9(obj: dict[str, Any]) -> bool:
    """Return True if report or multi-tier summary belongs to Frontier v9.0."""
    if not isinstance(obj, dict) or _is_apex_v10(obj):
        return False
    if str(obj.get("suite", "")).strip().lower() == "frontier":
        return True
    if str(obj.get("suite_version", "")).strip().startswith("9"):
        return True
    if bool(obj.get("has_embedded_visual")):
        return True
    bench = str(obj.get("benchmark", "")).lower()
    if "frontier" in bench and "v9" in bench:
        return True
    tasks = _normalize_tasks_map(obj.get("tasks"))
    if tasks and any(
        _infer_frontier_tier(tid)
        for dmap in tasks.values()
        for tid in dmap
    ):
        return True
    for tier in _get_tiers(obj):
        if isinstance(tier.get("frontier_tiers"), dict) or isinstance(tier.get("embedded_visual"), dict):
            return True
        for run in tier.get("runs", []) if isinstance(tier.get("runs"), list) else []:
            if isinstance(run, dict):
                rt = _normalize_tasks_map(run.get("tasks"))
                if any(_infer_frontier_tier(tid) for dmap in rt.values() for tid in dmap):
                    return True
    return False


def _has_embedded_visual_summary(summary: dict[str, Any], tiers: list[dict[str, Any]], active_domains: list[str]) -> bool:
    """Return True if a summary has embedded pure-pixel visual tasks (no standalone UI domain)."""
    if "UI" in active_domains:
        return False
    if bool(summary.get("has_embedded_visual")) or int(summary.get("embedded_visual_max") or 0) > 0:
        return True
    for t in tiers:
        ev = t.get("embedded_visual")
        if isinstance(ev, dict) and float(ev.get("max_points", 0) or 0) > 0:
            return True
        if bool(t.get("has_ui")) and isinstance(t.get("track_a"), dict):
            return True
    return False


def _has_embedded_visual_report(report: dict[str, Any], active_domains: list[str]) -> bool:
    """Return True if a single scorecard report has embedded visual tasks (SPATIAL-V3 / EXPLORE-V3)."""
    if "UI" in active_domains:
        return False
    if bool(report.get("has_embedded_visual")) or int(report.get("embedded_visual_max") or 0) > 0:
        return True
    if int(report.get("ui_max") or 0) > 0:
        return True
    tasks = _normalize_tasks_map(report.get("tasks"))
    return any(_is_embedded_visual_tid(tid) for dmap in tasks.values() for tid in dmap)


def _extract_bench_version(obj: dict[str, Any]) -> str:
    suite_v = str(obj.get("suite_version", "")).strip()
    suite_name = str(obj.get("suite", "")).strip().lower()
    if suite_v and (suite_name in ("standard", "frontier", "apex") or suite_v in ("8.0", "9.0", "10.0")):
        return suite_v
    if _is_apex_v10(obj):
        return "10.0"
    if _is_frontier_v9(obj):
        return "9.0"
    raw_sv = str(obj.get("schema_version", "")).strip()
    if raw_sv:
        return raw_sv
    match = re.search(r"v(\d+\.\d+)", str(obj.get("benchmark", "")), re.IGNORECASE)
    return match.group(1) if match else "7.0"


def _infer_n_seeds(tiers: list[dict[str, Any]]) -> int:
    if not tiers:
        return 0
    counts = [int(t.get("n_seeds", len(t.get("runs", [])) if isinstance(t.get("runs"), list) else 0)) for t in tiers]
    return max(counts) if counts else 0


def _tier_has_ui(tier: dict[str, Any]) -> bool:
    if "has_ui" in tier:
        return bool(tier["has_ui"])
    if isinstance(tier.get("embedded_visual"), dict) and float(tier["embedded_visual"].get("max_points", 0) or 0) > 0:
        return True
    if "track_a" in tier and tier["track_a"] is None:
        return False
    if isinstance(tier.get("track_a"), dict):
        return True
    doms = tier.get("domains")
    if isinstance(doms, dict):
        if doms.get("UI") is not None:
            return True
    ad = tier.get("adaptive_summary")
    if isinstance(ad, dict) and isinstance(ad.get("per_domain_theta"), dict) and "UI" in ad["per_domain_theta"]:
        return True
    return False


def _run_has_ui(tier: dict[str, Any], run: dict[str, Any]) -> bool:
    if "has_ui" in run:
        return bool(run["has_ui"])
    if bool(run.get("has_embedded_visual")) or int(run.get("embedded_visual_max") or 0) > 0:
        return True
    if str(run.get("track", "")).lower() == "track_b":
        return False
    if run.get("track_a_total") is not None:
        return True
    tasks = run.get("tasks")
    if isinstance(tasks, dict):
        if "UI" in tasks:
            return tasks.get("UI") is not None
        if any(
            _is_embedded_visual_tid(tid)
            for dmap in tasks.values()
            if isinstance(dmap, dict)
            for tid in dmap
        ):
            return True
        return False
    doms = run.get("domain_scores")
    if isinstance(doms, dict):
        return doms.get("UI") is not None
    return _tier_has_ui(tier)


def _infer_summary_maxima(
    summary: dict[str, Any],
    tiers: list[dict[str, Any]],
    active_domains: list[str],
    non_ui_domains: list[str],
    cat_mode: bool,
) -> tuple[int, int, dict[str, float]]:
    """Derive actual non_ui_max, full_max, and per-domain max score map without hardcoding 100*D."""
    dom_max_map: dict[str, float] = {d: 100.0 for d in active_domains}
    embedded_vis_max = float(summary.get("embedded_visual_max") or 0.0)
    if not cat_mode:
        for t in tiers:
            ev = t.get("embedded_visual")
            if isinstance(ev, dict) and ev.get("max_points"):
                embedded_vis_max = max(embedded_vis_max, float(ev["max_points"]))
            doms = t.get("domains")
            if isinstance(doms, dict):
                for d in active_domains:
                    d_obj = doms.get(d)
                    if isinstance(d_obj, dict) and d_obj.get("max_points"):
                        dom_max_map[d] = float(d_obj["max_points"])
            for r in t.get("runs", []):
                if not isinstance(r, dict):
                    continue
                tmap = _normalize_tasks_map(r.get("tasks"))
                r_vis_mx = 0.0
                for d in active_domains:
                    d_t = tmap.get(d)
                    if isinstance(d_t, dict) and d_t:
                        mx_s = sum(float(v.get("max_points", 0) or 0) for v in d_t.values() if isinstance(v, dict))
                        if mx_s > 0.0:
                            dom_max_map[d] = max(dom_max_map[d] if dom_max_map[d] != 100.0 else 0.0, mx_s)
                        for tid, v in d_t.items():
                            if _is_embedded_visual_tid(tid) and isinstance(v, dict):
                                r_vis_mx += float(v.get("max_points", 0) or 0)
                if r_vis_mx > embedded_vis_max:
                    embedded_vis_max = r_vis_mx

    inferred_full_max = int(round(sum(dom_max_map[d] for d in active_domains)))
    if embedded_vis_max > 0.0 and "UI" not in active_domains:
        inferred_tb_max = int(round(max(1.0, sum(dom_max_map[d] for d in non_ui_domains) - embedded_vis_max)))
    else:
        inferred_tb_max = int(round(sum(dom_max_map[d] for d in non_ui_domains)))

    raw_tb = summary.get("non_ui_max")
    raw_full = summary.get("full_max")
    non_ui_max = int(round(float(raw_tb))) if raw_tb and int(round(float(raw_tb))) > 0 else inferred_tb_max
    if non_ui_max == len(non_ui_domains) * 100 and inferred_tb_max != non_ui_max:
        non_ui_max = inferred_tb_max
    full_max = int(round(float(raw_full))) if raw_full and int(round(float(raw_full))) > 0 else inferred_full_max
    if full_max == len(active_domains) * 100 and inferred_full_max != full_max:
        full_max = inferred_full_max
    if not cat_mode:
        tb_cands = [
            int(round(float((t.get("track_b") or {}).get("non_ui_max") or (t.get("track_b") or {}).get("max_total") or 0)))
            for t in tiers
        ]
        if any(tb_cands) and non_ui_max == len(non_ui_domains) * 100 and max(tb_cands) != non_ui_max:
            non_ui_max = max(tb_cands)
        ta_cands = [
            int(round(float((t.get("track_a") or {}).get("max_total") or 0)))
            for t in tiers
            if isinstance(t.get("track_a"), dict)
        ]
        if any(ta_cands) and full_max == len(active_domains) * 100 and max(ta_cands) != full_max:
            full_max = max(ta_cands)
    return non_ui_max, full_max, dom_max_map


def _infer_report_maxima(
    report: dict[str, Any],
    active_domains: list[str],
    non_ui_domains: list[str],
    has_ui: bool,
) -> tuple[int, int, dict[str, float], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Normalize tasks and compute real non_ui_max, full_max, dom_max_map, and level breakdown."""
    tasks = _normalize_tasks_map(report.get("tasks"))
    dom_max_map: dict[str, float] = {d: 100.0 for d in active_domains}
    embedded_vis_max = 0.0
    for d in active_domains:
        d_t = tasks.get(d)
        if isinstance(d_t, dict) and d_t:
            mx_s = sum(float(v.get("max_points", 0) or 0) for v in d_t.values() if isinstance(v, dict))
            if mx_s > 0.0:
                dom_max_map[d] = mx_s
            for tid, v in d_t.items():
                if _is_embedded_visual_tid(tid) and isinstance(v, dict):
                    embedded_vis_max += float(v.get("max_points", 0) or 0)

    inferred_full = int(round(sum(dom_max_map[d] for d in active_domains)))
    if embedded_vis_max > 0.0 and "UI" not in active_domains:
        inferred_tb = int(round(max(1.0, sum(dom_max_map[d] for d in non_ui_domains) - embedded_vis_max)))
    else:
        inferred_tb = int(round(sum(dom_max_map[d] for d in non_ui_domains)))
    non_ui_max = int(round(float(report["non_ui_max"]))) if report.get("non_ui_max") else inferred_tb
    full_max = int(round(float(report["max_total"]))) if report.get("max_total") else (inferred_full if has_ui else non_ui_max)

    eval_doms = active_domains if has_ui else non_ui_domains
    has_non_core_tids = any(
        str(tid).upper().startswith("APEX-") or (not re.search(r"-L[1-4]$", str(tid)))
        for d in eval_doms
        for tid in tasks.get(d, {})
    )
    lv_raw = report.get("level_breakdown")
    if isinstance(lv_raw, dict) and not has_non_core_tids and all(lk in lv_raw for lk in _LEVEL_KEYS):
        lv_bk = dict(lv_raw)
    else:
        lv_bk = {}
        for lk in _LEVEL_KEYS:
            sc_s = 0.0
            mx_s = 0.0
            for d in eval_doms:
                for tid, item in tasks.get(d, {}).items():
                    if isinstance(item, dict):
                        mp = float(item.get("max_points", 10) or 10)
                        if _infer_task_level_bucket(tid, mp) == lk:
                            sc_s += float(item.get("score", 0.0))
                            mx_s += mp
            if mx_s > 0.0:
                lv_bk[lk] = {
                    "score": round(sc_s, 2),
                    "max_points": int(round(mx_s)),
                    "percentage": round(100.0 * sc_s / mx_s, 2),
                }
            elif isinstance(lv_raw, dict) and isinstance(lv_raw.get(lk), dict) and int(lv_raw[lk].get("max_points", 0) or 0) > 0:
                lv_bk[lk] = dict(lv_raw[lk])
            else:
                lv_bk[lk] = {"score": None, "max_points": 0, "percentage": None}
    return non_ui_max, full_max, dom_max_map, lv_bk, tasks


def _compute_radar_geometry(
    domains: list[str],
    cx: float,
    cy: float,
    max_r: float,
    rx_lbl: float,
    ry_lbl: float,
    y_min: float,
    y_max: float,
    min_gap: float = 36.0,
) -> list[dict[str, Any]]:
    """Compute D-axis radar spoke angles and non-overlapping label positions around 360 deg."""
    n = max(3, len(domains))
    specs: list[dict[str, Any]] = []
    right_items: list[tuple[int, float]] = []
    left_items: list[tuple[int, float]] = []

    for idx, dom in enumerate(domains):
        ang = -math.pi / 2.0 + idx * (2.0 * math.pi / n)
        ca, sa = math.cos(ang), math.sin(ang)
        if abs(ca) < 0.18:
            align = "center"
            ax = cx
            ay = cy + (ry_lbl + 4.0) * sa
        elif ca > 0.0:
            align = "left"
            ax = cx + rx_lbl * ca
            ay = cy + ry_lbl * sa
            right_items.append((idx, ay))
        else:
            align = "right"
            ax = cx + rx_lbl * ca
            ay = cy + ry_lbl * sa
            left_items.append((idx, ay))
        specs.append({
            "idx": idx,
            "dom": dom,
            "ang": ang,
            "ca": ca,
            "sa": sa,
            "align": align,
            "ax": ax,
            "ay": ay,
        })

    right_y = _deconflict_y(right_items, min_gap=min_gap, y_min=y_min, y_max=y_max)
    left_y = _deconflict_y(left_items, min_gap=min_gap, y_min=y_min, y_max=y_max)
    for sp in specs:
        idx = sp["idx"]
        if idx in right_y:
            sp["ay"] = right_y[idx]
        elif idx in left_y:
            sp["ay"] = left_y[idx]
    return specs


def _radar_vertex(cx: float, cy: float, max_r: float, ang: float, score_pct: float) -> tuple[float, float]:
    rr = max_r * max(0.0, min(100.0, float(score_pct))) / 100.0
    return (cx + rr * math.cos(ang), cy + rr * math.sin(ang))


def _extract_run_task_entry(
    run: dict[str, Any], dom: str, tid: str, default_max: int
) -> tuple[float, int, str]:
    """Extract (score, max_points, detail) from a run dict supporting nested or flat schemas."""
    tasks_map = _normalize_tasks_map(run.get("tasks"))
    dom_map = tasks_map.get(dom)
    if isinstance(dom_map, dict) and tid in dom_map:
        item = dom_map[tid]
        if isinstance(item, dict):
            return (
                float(item.get("score", 0.0)),
                int(item.get("max_points", default_max)),
                str(item.get("detail", "")),
            )
        if isinstance(item, (int, float)):
            return float(item), default_max, ""
    flat_map = run.get("task_scores")
    if isinstance(flat_map, dict) and tid in flat_map:
        val = flat_map[tid]
        if isinstance(val, dict):
            return float(val.get("score", 0.0)), int(val.get("max_points", default_max)), str(val.get("detail", ""))
        if isinstance(val, (int, float)):
            return float(val), default_max, ""
    return 0.0, default_max, ""


def _extract_run_task_raw_score(
    run: dict[str, Any], dom: str, tid: str, fallback_score: float
) -> float:
    """Extract raw pre-disqualification score when recorded on a task entry, else fallback_score."""
    tasks_map = _normalize_tasks_map(run.get("tasks"))
    dom_map = tasks_map.get(dom)
    if isinstance(dom_map, dict) and isinstance(dom_map.get(tid), dict):
        item = dom_map[tid]
        if item.get("raw_score") is not None:
            return _safe_float(item["raw_score"], fallback_score)
    return fallback_score


def _tier_non_ui_levels(tier: dict[str, Any], non_ui_domains: list[str]) -> dict[str, dict[str, Any]]:
    tb = tier.get("track_b")
    if isinstance(tb, dict) and isinstance(tb.get("levels"), dict):
        return tb["levels"]
    lv_raw = tier.get("levels")
    if isinstance(lv_raw, dict) and all(lk in lv_raw for lk in _LEVEL_KEYS):
        if "UI" not in _infer_active_domains_summary({"tiers": [tier]}):
            return lv_raw
    runs = tier.get("runs", [])
    d_cnt = max(1, len(non_ui_domains))
    out: dict[str, dict[str, Any]] = {}
    for lv_idx, lk in enumerate(_LEVEL_KEYS, start=1):
        max_pts = d_cnt * lv_idx * 10
        if runs:
            scores = []
            for r in runs:
                if bool(r.get("disqualified", False)) or r.get("isolation_verified") is False:
                    scores.append(0.0)
                else:
                    scores.append(
                        sum(_extract_run_task_entry(r, dom, f"{dom}-{lk}", lv_idx * 10)[0] for dom in non_ui_domains)
                    )
            mean_s = sum(scores) / len(scores)
            pcts = [100.0 * s / max(1, max_pts) for s in scores]
            pm = sum(pcts) / len(pcts)
            ps = math.sqrt(sum((p - pm) ** 2 for p in pcts) / max(1, len(pcts) - 1)) if len(pcts) > 1 else 0.0
        elif isinstance(lv_raw, dict) and lk in lv_raw:
            mean_s = float(lv_raw[lk].get("score_mean", 0.0))
            pm = float(lv_raw[lk].get("pct_mean", 0.0))
            ps = float(lv_raw[lk].get("pct_std", 0.0))
            max_pts = int(lv_raw[lk].get("max_points", max_pts))
        else:
            mean_s, pm, ps = 0.0, 0.0, 0.0
        out[lk] = {
            "pct_mean": round(pm, 2),
            "pct_std": round(ps, 2),
            "score_mean": round(mean_s, 2),
            "max_points": max_pts,
        }
    return out


def _get_track_b_stats(tier: dict[str, Any], non_ui_domains: list[str]) -> dict[str, Any]:
    tb = tier.get("track_b")
    if isinstance(tb, dict) and "mean" in tb:
        res = dict(tb)
        res.setdefault("max_total", len(non_ui_domains) * 100)
        if "levels" not in res:
            res["levels"] = _tier_non_ui_levels(tier, non_ui_domains)
        return res
    doms = tier.get("domains", {})
    max_tot = max(1, len(non_ui_domains) * 100)
    m = round(sum(float(doms[d]["mean"]) for d in non_ui_domains if isinstance(doms.get(d), dict)), 2)
    return {
        "max_total": max_tot,
        "mean": m,
        "std": 0.0,
        "min": m,
        "max": m,
        "pct_mean": round(100.0 * m / max_tot, 2),
        "pct_std": 0.0,
        "levels": _tier_non_ui_levels(tier, non_ui_domains),
    }


def _get_track_a_stats(tier: dict[str, Any]) -> dict[str, Any] | None:
    if not _tier_has_ui(tier):
        return None
    ta = tier.get("track_a")
    if isinstance(ta, dict) and "mean" in ta:
        return ta
    gt = tier.get("grand_total")
    return gt if isinstance(gt, dict) and "mean" in gt else None


def _get_ui_stats(tier: dict[str, Any]) -> dict[str, Any] | None:
    if not _tier_has_ui(tier):
        return None
    ui_obj = tier.get("domains", {}).get("UI")
    if isinstance(ui_obj, dict):
        return ui_obj
    ev_obj = tier.get("embedded_visual")
    if isinstance(ev_obj, dict):
        return ev_obj
    ad = tier.get("adaptive_summary")
    if isinstance(ad, dict) and isinstance(ad.get("per_domain_theta"), dict):
        pdt_ui = ad["per_domain_theta"].get("UI")
        if isinstance(pdt_ui, dict):
            return dict(pdt_ui)
    return None


def _frontier_tier_buckets_report(
    report: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    active_domains: list[str],
    is_disq: bool,
) -> dict[str, dict[str, Any]]:
    """Aggregate Frontier v9 single scorecard scores into F1, F2, V3 tiers."""
    raw_tb = report.get("tier_breakdown")
    out: dict[str, dict[str, Any]] = {}
    for tk in _FRONTIER_TIER_KEYS:
        sc_s = 0.0
        mx_s = 0.0
        cnt = 0
        for d in active_domains:
            for tid, item in tasks.get(d, {}).items():
                if _infer_frontier_tier(tid) == tk and isinstance(item, dict):
                    sc_s += 0.0 if is_disq else float(item.get("score", 0.0))
                    mx_s += float(item.get("max_points", 0) or 0)
                    cnt += 1
        if mx_s > 0.0:
            out[tk] = {
                "score": round(sc_s, 2),
                "max_points": int(round(mx_s)),
                "percentage": round(100.0 * sc_s / mx_s, 2),
                "n_tasks": cnt,
            }
        elif isinstance(raw_tb, dict) and isinstance(raw_tb.get(tk), dict) and int(raw_tb[tk].get("max_points", 0) or 0) > 0:
            entry = dict(raw_tb[tk])
            if is_disq:
                entry["score"] = 0.0
                entry["percentage"] = 0.0
            out[tk] = entry
        else:
            out[tk] = {"score": None, "max_points": 0, "percentage": None, "n_tasks": 0}
    return out


def _tier_frontier_tiers(tier: dict[str, Any], active_domains: list[str]) -> dict[str, dict[str, Any]]:
    """Extract or compute F1, F2, V3 tier means/SDs for a Frontier v9 candidate tier."""
    ft_raw = tier.get("frontier_tiers")
    if isinstance(ft_raw, dict) and all(tk in ft_raw for tk in _FRONTIER_TIER_KEYS):
        return ft_raw
    runs = tier.get("runs", [])
    is_disq = _tier_is_disqualified(tier)
    out: dict[str, dict[str, Any]] = {}
    for tk in _FRONTIER_TIER_KEYS:
        scores: list[float] = []
        pcts: list[float] = []
        mx_vals: list[float] = []
        for r in runs:
            if not isinstance(r, dict):
                continue
            r_disq = bool(r.get("disqualified", False)) or r.get("isolation_verified") is False
            tmap = _normalize_tasks_map(r.get("tasks"))
            r_sc = 0.0
            r_mx = 0.0
            for d in active_domains:
                for tid, item in tmap.get(d, {}).items():
                    if _infer_frontier_tier(tid) == tk and isinstance(item, dict):
                        r_sc += 0.0 if r_disq else float(item.get("score", 0.0))
                        r_mx += float(item.get("max_points", 0) or 0)
            if r_mx > 0.0:
                scores.append(r_sc)
                pcts.append(0.0 if r_disq else (100.0 * r_sc / r_mx))
                mx_vals.append(r_mx)
        if not mx_vals:
            out[tk] = {"pct_mean": None, "pct_std": None, "score_mean": None, "max_points": 0}
        else:
            mean_s = 0.0 if is_disq else (sum(scores) / len(scores))
            pm = 0.0 if is_disq else (sum(pcts) / len(pcts))
            ps = (
                0.0
                if is_disq
                else (
                    math.sqrt(sum((p - pm) ** 2 for p in pcts) / max(1, len(pcts) - 1))
                    if len(pcts) > 1
                    else None
                )
            )
            out[tk] = {
                "pct_mean": round(pm, 2),
                "pct_std": round(ps, 2) if ps is not None else None,
                "score_mean": round(mean_s, 2),
                "max_points": int(round(sum(mx_vals) / len(mx_vals))),
            }
    return out


def _apex_pillar_buckets_report(
    report: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    active_domains: list[str],
    is_disq: bool,
) -> dict[str, dict[str, Any]]:
    """Aggregate Apex v10 single scorecard scores into THEORY, SYSTEM, PHYS, ARENA, VIS pillars."""
    _ = report
    out: dict[str, dict[str, Any]] = {}
    for pk in _APEX_ALL_PILLAR_KEYS:
        sc_s = 0.0
        mx_s = 0.0
        cnt = 0
        for d in active_domains:
            for tid, item in tasks.get(d, {}).items():
                if _infer_apex_pillar(tid) == pk and isinstance(item, dict):
                    sc_s += 0.0 if is_disq else float(item.get("score", 0.0))
                    mx_s += float(item.get("max_points", 0) or 0)
                    cnt += 1
        if mx_s > 0.0:
            out[pk] = {
                "score": round(sc_s, 2),
                "max_points": int(round(mx_s)),
                "percentage": round(100.0 * sc_s / mx_s, 2),
                "n_tasks": cnt,
            }
        else:
            out[pk] = {"score": None, "max_points": 0, "percentage": None, "n_tasks": 0}
    return out


def _tier_apex_pillars(tier: dict[str, Any], active_domains: list[str]) -> dict[str, dict[str, Any]]:
    """Extract or compute THEORY, SYSTEM, PHYS, ARENA, VIS pillar means/SDs for an Apex v10 tier."""
    ap_raw = tier.get("apex_pillars")
    if isinstance(ap_raw, dict) and all(pk in ap_raw for pk in _APEX_PILLAR_KEYS):
        return ap_raw
    runs = tier.get("runs", [])
    is_disq = _tier_is_disqualified(tier)
    out: dict[str, dict[str, Any]] = {}
    for pk in _APEX_ALL_PILLAR_KEYS:
        scores: list[float] = []
        pcts: list[float] = []
        mx_vals: list[float] = []
        for r in runs:
            if not isinstance(r, dict):
                continue
            r_disq = bool(r.get("disqualified", False)) or r.get("isolation_verified") is False
            tmap = _normalize_tasks_map(r.get("tasks"))
            r_sc = 0.0
            r_mx = 0.0
            for d in active_domains:
                for tid, item in tmap.get(d, {}).items():
                    if _infer_apex_pillar(tid) == pk and isinstance(item, dict):
                        r_sc += 0.0 if r_disq else float(item.get("score", 0.0))
                        r_mx += float(item.get("max_points", 0) or 0)
            if r_mx > 0.0:
                scores.append(r_sc)
                pcts.append(0.0 if r_disq else (100.0 * r_sc / r_mx))
                mx_vals.append(r_mx)
        if not mx_vals:
            out[pk] = {"pct_mean": None, "pct_std": None, "score_mean": None, "max_points": 0}
        else:
            mean_s = 0.0 if is_disq else (sum(scores) / len(scores))
            pm = 0.0 if is_disq else (sum(pcts) / len(pcts))
            ps = (
                0.0
                if is_disq
                else (
                    math.sqrt(sum((p - pm) ** 2 for p in pcts) / max(1, len(pcts) - 1))
                    if len(pcts) > 1
                    else None
                )
            )
            out[pk] = {
                "pct_mean": round(pm, 2),
                "pct_std": round(ps, 2) if ps is not None else None,
                "score_mean": round(mean_s, 2),
                "max_points": int(round(sum(mx_vals) / len(mx_vals))),
            }
    return out


def _single_report_apex_heatmap(
    tasks: dict[str, dict[str, Any]], dom: str, is_disq: bool
) -> list[tuple[str, float, float]]:
    """Return sorted [(short_id, score, max_points), ...] entries for an Apex v10 domain row."""
    d_t = tasks.get(dom)
    out: list[tuple[str, float, float]] = []
    if isinstance(d_t, dict) and d_t:
        for tid in sorted(d_t.keys(), key=_task_sort_key):
            item = d_t[tid]
            if isinstance(item, dict):
                sc = 0.0 if is_disq else float(item.get("score", 0.0))
                mp = float(item.get("max_points", 100) or 100)
            elif isinstance(item, (int, float)):
                sc = 0.0 if is_disq else float(item)
                mp = 50.0 if _is_embedded_visual_tid(tid) else 100.0
            else:
                continue
            short_id = tid.split("-", 1)[1] if "-" in tid else tid
            out.append((short_id, sc, mp))
    return out


def _single_report_frontier_heatmap(
    tasks: dict[str, dict[str, Any]], dom: str, is_disq: bool
) -> dict[str, tuple[float, float, int]]:
    """Aggregate Frontier v9 domain tasks into F1 / F2 / V3 heatmap cells."""
    d_t = tasks.get(dom)
    buckets: dict[str, list[float]] = {tk: [0.0, 0.0, 0.0] for tk in _FRONTIER_TIER_KEYS}
    if isinstance(d_t, dict) and d_t:
        for tid, item in d_t.items():
            tk = _infer_frontier_tier(str(tid))
            if tk not in buckets:
                continue
            if isinstance(item, dict):
                sc = 0.0 if is_disq else float(item.get("score", 0.0))
                mp = float(item.get("max_points", 0) or 0)
            elif isinstance(item, (int, float)):
                sc = 0.0 if is_disq else float(item)
                mp = 30.0 if tk == "V3" else (40.0 if tk == "F1" else 60.0)
            else:
                continue
            buckets[tk][0] += sc
            buckets[tk][1] += mp
            buckets[tk][2] += 1
    return {tk: (v[0], v[1], int(v[2])) for tk, v in buckets.items()}


def _get_ui_cat_theta(tier: dict[str, Any]) -> tuple[float, float] | None:
    """Return (theta, se) for UI CAT ability if present on tier, else None."""
    if not _tier_has_ui(tier):
        return None
    ad = tier.get("adaptive_summary")
    if isinstance(ad, dict):
        pdt = ad.get("per_domain_theta")
        if isinstance(pdt, dict) and isinstance(pdt.get("UI"), dict) and "theta" in pdt["UI"]:
            return _safe_float(pdt["UI"].get("theta"), 0.0), _safe_float(pdt["UI"].get("se"), 0.0)
    ui_obj = tier.get("domains", {}).get("UI")
    if isinstance(ui_obj, dict) and "theta" in ui_obj:
        return _safe_float(ui_obj.get("theta"), 0.0), _safe_float(ui_obj.get("se"), 0.0)
    return None


def _tier_iso_badge_text(tier: dict[str, Any]) -> tuple[str, tuple[int, int, int], str]:
    """Return (short_tag, rgb, hex) describing tier isolation / disqualification status."""
    if _tier_is_disqualified(tier):
        return "DISQ", (239, 68, 68), "#ef4444"
    runs = tier.get("runs", [])
    if runs:
        ok_cnt = sum(1 for r in runs if not bool(r.get("disqualified", False)) and r.get("isolation_verified", True) is not False)
        if ok_cnt == len(runs):
            return "OK", (52, 211, 153), "#34d399"
        return f"{ok_cnt}/{len(runs)}", (245, 158, 11), "#f59e0b"
    if tier.get("isolation_verified") is False:
        return "FAIL", (239, 68, 68), "#ef4444"
    return "OK", (52, 211, 153), "#34d399"


def _is_cat_summary(summary: dict[str, Any], tiers: list[dict[str, Any]]) -> bool:
    """Detect multi-round 2PL-IRT CAT adaptive summary."""
    if bool(summary.get("cat_mode")):
        return True
    for t in tiers:
        if bool(t.get("cat_mode")):
            return True
        ad = t.get("adaptive_summary")
        if isinstance(ad, dict) and (
            bool(ad.get("cat_mode"))
            or str(ad.get("mode", "")).lower() == "cat_2pl_mfi"
            or "cat_rounds_executed" in ad
            or "bank_size" in ad
        ):
            return True
    return False


def _is_cat_single_report(report: dict[str, Any]) -> bool:
    """Detect whether a single-run scorecard report contains adaptive/CAT 2PL-IRT metadata."""
    ad = report.get("adaptive_summary") or report.get("adaptive_frontier")
    if isinstance(ad, dict) and ad:
        return True
    return str(report.get("mode", "")).strip().lower() in ("cat_2pl_mfi", "adaptive")


def _get_single_report_cat_metrics(report: dict[str, Any]) -> dict[str, Any] | None:
    """Extract adaptive/CAT metrics from a single-run scorecard report, or None if absent."""
    ad = report.get("adaptive_summary") or report.get("adaptive_frontier")
    if not isinstance(ad, dict) or not ad:
        return None
    is_disq = bool(report.get("disqualified", False)) or report.get("isolation_verified") is False
    theta = 0.0 if is_disq else _safe_float(
        ad.get("mean_theta", ad.get("overall_theta", ad.get("ability_theta", ad.get("theta_mean", ad.get("theta"))))),
        0.0,
    )
    se = _safe_float(ad.get("mean_se", ad.get("overall_se", ad.get("se_theta", ad.get("se_mean", ad.get("se"))))), 0.0)
    items = _safe_float(ad.get("items_administered", ad.get("total_items_administered", ad.get("n_items"))), 0.0)
    bank = int(ad.get("bank_size") or ad.get("total_possible_tasks") or 0)
    saved = _safe_float(ad.get("tasks_saved_pct", ad.get("avg_tasks_saved_pct")), 0.0)
    rounds = _safe_float(ad.get("cat_rounds_executed"), 0.0)
    pdt = ad.get("per_domain_theta") if isinstance(ad.get("per_domain_theta"), dict) else {}
    is_cat = bool(
        str(report.get("mode", "")).lower() == "cat_2pl_mfi"
        or str(ad.get("mode", "")).lower() == "cat_2pl_mfi"
        or bool(ad.get("cat_mode"))
        or "bank_size" in ad
        or "cat_rounds_executed" in ad
        or bool(pdt)
    )
    return {
        "is_cat": is_cat,
        "theta": theta,
        "se": se,
        "items": items,
        "bank": bank,
        "saved_pct": saved,
        "rounds": rounds,
        "pdt": pdt,
        "stopping_reason": str(ad.get("stopping_reason") or ad.get("mode") or ""),
    }


def _get_cat_domains_summary(
    summary: dict[str, Any],
    tiers: list[dict[str, Any]],
    active_domains: list[str],
    non_ui_domains: list[str],
) -> list[str]:
    """Return ordered list of ALL domains present in CAT per_domain_theta (including UI when present)."""
    found: list[str] = []
    for t in tiers:
        ad = t.get("adaptive_summary") if isinstance(t.get("adaptive_summary"), dict) else {}
        pdt = ad.get("per_domain_theta") if isinstance(ad.get("per_domain_theta"), dict) else {}
        for d in pdt:
            if d not in found:
                found.append(str(d))
        for r in t.get("runs", []):
            if not isinstance(r, dict):
                continue
            r_ad = r.get("adaptive_summary") if isinstance(r.get("adaptive_summary"), dict) else {}
            r_pdt = r_ad.get("per_domain_theta") if isinstance(r_ad.get("per_domain_theta"), dict) else {}
            for d in r_pdt:
                if d not in found:
                    found.append(str(d))
    if found:
        return _order_domains(found)
    has_any_ui = "UI" in active_domains and any(_tier_has_ui(t) for t in tiers)
    return list(active_domains) if has_any_ui else list(non_ui_domains)


def _get_cat_tier_metrics(tier: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
    """Extract CAT frontier summary metrics for a tier/candidate cleanly."""
    ad = tier.get("adaptive_summary") if isinstance(tier.get("adaptive_summary"), dict) else {}
    is_disq = _tier_is_disqualified(tier)
    theta = 0.0 if is_disq else float(ad.get("overall_theta", ad.get("mean_theta", tier.get("mean_theta", ad.get("theta_mean", ad.get("ability_theta", 0.0))))))
    raw_sd = ad.get("sd_theta", tier.get("sd_theta", ad.get("theta_std")))
    sd_theta: float | None = 0.0 if is_disq else (float(raw_sd) if raw_sd is not None else None)
    se_val = ad.get("mean_se", tier.get("mean_se", ad.get("se_mean", ad.get("se_theta", 0.0))))
    se = float(se_val) if se_val is not None else 0.0
    se_prop_raw = ad.get("overall_se", ad.get("se_propagated", tier.get("overall_se", tier.get("se_propagated"))))
    se_prop: float | None = None if is_disq else (float(se_prop_raw) if se_prop_raw is not None else None)
    obs_pct = 0.0 if is_disq else float(ad.get("observed_pct", tier.get("observed_pct", (tier.get("track_b") or {}).get("pct_mean", 0.0))))
    items = float(ad.get("avg_items_administered", tier.get("avg_items_administered", ad.get("items_administered_mean", 0.0))))
    bank = int(ad.get("bank_size") or tier.get("bank_size") or summary.get("bank_size") or 0)
    saved = float(ad.get("avg_tasks_saved_pct", tier.get("avg_tasks_saved_pct", ad.get("tasks_saved_pct_mean", 0.0))))
    rounds = float(ad.get("cat_rounds_executed_mean", ad.get("cat_rounds_executed", 0.0)))
    pdt = ad.get("per_domain_theta") if isinstance(ad.get("per_domain_theta"), dict) else {}
    return {
        "theta": theta,
        "sd_theta": sd_theta,
        "se": se,
        "se_prop": se_prop,
        "obs_pct": obs_pct,
        "items": items,
        "bank": bank,
        "saved_pct": saved,
        "rounds": rounds,
        "pdt": pdt,
    }


def _radar_tier_values(
    tier: dict[str, Any],
    active_domains: list[str],
    cat_mode: bool,
    dom_max_map: dict[str, float] | None = None,
) -> list[float | None]:
    """Compute 0..100 radar polygon radii using unified 5.5 CAT scale or actual domain max points."""
    is_disq = _tier_is_disqualified(tier)
    doms = tier.get("domains", {})
    ad = tier.get("adaptive_summary") if isinstance(tier.get("adaptive_summary"), dict) else {}
    pdt = ad.get("per_domain_theta") if isinstance(ad.get("per_domain_theta"), dict) else {}
    vals: list[float | None] = []
    for dom in active_domains:
        if is_disq:
            vals.append(0.0)
        elif dom == "UI" and not _tier_has_ui(tier):
            vals.append(None)
        elif cat_mode:
            d_obj = doms.get(dom)
            if isinstance(pdt.get(dom), dict) and "theta" in pdt[dom]:
                th = float(pdt[dom]["theta"])
                vals.append(min(100.0, max(0.0, th / _CAT_THETA_MAX * 100.0)))
            elif isinstance(d_obj, dict) and "theta" in d_obj:
                th = float(d_obj["theta"])
                vals.append(min(100.0, max(0.0, th / _CAT_THETA_MAX * 100.0)))
            elif isinstance(d_obj, dict):
                vals.append(float(d_obj.get("observed_pct_mean", d_obj.get("mean", 0.0))))
            else:
                vals.append(0.0)
        else:
            d_obj = doms.get(dom)
            if isinstance(d_obj, dict):
                d_mx = float(d_obj.get("max_points") or (dom_max_map.get(dom) if dom_max_map else 100.0) or 100.0)
                vals.append(min(100.0, max(0.0, 100.0 * float(d_obj["mean"]) / max(1.0, d_mx))))
            else:
                vals.append(0.0)
    return vals


def _domain_spoke_value_str(
    tier: dict[str, Any],
    dom: str,
    cat_mode: bool,
    dom_max_map: dict[str, float] | None = None,
    use_pct: bool = False,
) -> str:
    """Return compact per-spoke domain metric for PNG/SVG axis readout."""
    if _tier_is_disqualified(tier):
        return "DQ"
    if dom == "UI" and not _tier_has_ui(tier):
        return "NA"
    if cat_mode:
        ad = tier.get("adaptive_summary") if isinstance(tier.get("adaptive_summary"), dict) else {}
        pdt = ad.get("per_domain_theta") if isinstance(ad.get("per_domain_theta"), dict) else {}
        d_obj = tier.get("domains", {}).get(dom)
        if isinstance(pdt.get(dom), dict) and "theta" in pdt[dom]:
            return f"{float(pdt[dom]['theta']):.1f}"
        if isinstance(d_obj, dict) and "theta" in d_obj:
            return f"{float(d_obj['theta']):.1f}"
    d_obj = tier.get("domains", {}).get(dom)
    v = float(d_obj["mean"]) if isinstance(d_obj, dict) else 0.0
    if use_pct:
        d_mx = float(
            (d_obj.get("max_points") if isinstance(d_obj, dict) else None)
            or (dom_max_map.get(dom) if dom_max_map else 100.0)
            or 100.0
        )
        return f"{100.0 * v / max(1.0, d_mx):.0f}"
    return f"{v:.0f}"


def _draw_polygon_for_values(
    canvas: BitmapCanvas | None,
    svg_lines: list[str] | None,
    cx: float,
    cy: float,
    max_r: float,
    domains: list[str],
    values: list[float | None],
    rgb: tuple[int, int, int],
    hex_col: str,
    thick: float,
    dot_r: float,
    fill_alpha: float = 0.14,
) -> None:
    """Draw a D-axis radar polygon skipping None axes cleanly (no fake zero spike)."""
    n = len(domains)
    valid_pts: list[tuple[int, float, float]] = []
    for idx, val in enumerate(values):
        if val is None:
            continue
        ang = -math.pi / 2.0 + idx * (2.0 * math.pi / n)
        px, py = _radar_vertex(cx, cy, max_r, ang, val)
        valid_pts.append((idx, px, py))

    if len(valid_pts) < 2:
        return

    poly_xy = [(px, py) for _, px, py in valid_pts]
    if len(poly_xy) >= 3:
        if canvas is not None:
            canvas.fill_poly(poly_xy, rgb, alpha=fill_alpha)
        if svg_lines is not None:
            pts_str = " ".join(f"{px:.1f},{py:.1f}" for px, py in poly_xy)
            svg_lines.append(f'<polygon points="{pts_str}" fill="{hex_col}" fill-opacity="{fill_alpha:.2f}" stroke="none"/>')

    m = len(valid_pts)
    for k in range(m):
        idx_a, x1, y1 = valid_pts[k]
        idx_b, x2, y2 = valid_pts[(k + 1) % m]
        # Dashed bridge when an axis (e.g. unevaluated UI) lies skipped between idx_a and idx_b
        skipped = ((idx_b - idx_a) % n) > 1
        if canvas is not None:
            canvas.draw_line(x1, y1, x2, y2, rgb, thick=thick, dashed=skipped)
        if svg_lines is not None:
            dash = ' stroke-dasharray="5,4"' if skipped else ""
            svg_lines.append(
                f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{hex_col}" stroke-width="{thick:.1f}"{dash}/>'
            )

    for _, px, py in valid_pts:
        if canvas is not None:
            canvas.fill_circle(px, py, dot_r, rgb)
        if svg_lines is not None:
            svg_lines.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{dot_r:.1f}" fill="{hex_col}" stroke="#0b1120" stroke-width="1.2"/>')


def _single_report_non_ui_score(report: dict[str, Any], non_ui_domains: list[str]) -> float:
    if report.get("track_b_total") is not None:
        return float(report["track_b_total"])
    if report.get("non_ui_total") is not None:
        return float(report["non_ui_total"])
    dom_scores = report.get("domain_scores", {})
    return round(sum(float(dom_scores.get(d, 0.0) or 0.0) for d in non_ui_domains), 2)


def _single_report_heatmap_buckets(
    tasks: dict[str, dict[str, Any]], dom: str, is_disq: bool
) -> tuple[dict[str, tuple[float, float, int]], int]:
    """Aggregate domain tasks into L1..L4 buckets for readable fixed-size heatmap grids."""
    d_t = tasks.get(dom)
    buckets: dict[str, list[float]] = {lk: [0.0, 0.0, 0.0] for lk in _LEVEL_KEYS}
    total_items = 0
    if isinstance(d_t, dict) and d_t:
        for tid, item in d_t.items():
            if isinstance(item, dict):
                sc = 0.0 if is_disq else float(item.get("score", 0.0))
                mp = float(item.get("max_points", 10) or 10)
            elif isinstance(item, (int, float)):
                sc = 0.0 if is_disq else float(item)
                mp = 10.0
            else:
                continue
            lk = _infer_task_level_bucket(str(tid), mp)
            buckets[lk][0] += sc
            buckets[lk][1] += mp
            buckets[lk][2] += 1
            total_items += 1
    else:
        for lv_i, lk in enumerate(_LEVEL_KEYS, start=1):
            buckets[lk] = [0.0, float(lv_i * 10), 1]
            total_items += 1
    return {lk: (v[0], v[1], int(v[2])) for lk, v in buckets.items()}, total_items
