"""AIBench-2026 Apex v10.0: Anti-Saturation Research, PDE, Alien-Visual & Zero-Sum Arena Suite.

Canonical 7-domain, 1,000-point benchmark suite (11 ultra-hard tasks total):
- 9 Non-UI tasks (900 pts, 100 pts each) across 7 orthogonal domains:
  * MATH (200 pts):     APEX-M1 (100), APEX-M2 (100)
  * SPATIAL (100+50):   APEX-S1 (100) + embedded APEX-V1 (50) = 150 pts
  * LOGIC (100 pts):    APEX-L1 (100)
  * ALGO (200 pts):     APEX-A1 (100), APEX-A2 (100)
  * DEBUG (100 pts):    APEX-D1 (100)
  * EXPLORE (100+50):   APEX-E1 (100) + embedded APEX-V2 (50) = 150 pts
  * STRATEGY (100 pts): APEX-P1 (100)
- 2 Embedded Zero-Manual Pure-Pixel Alien Visual Worlds (100 pts, ZERO standalone UI domain):
  * APEX-V1 (50 pts, embedded in SPATIAL)
  * APEX-V2 (50 pts, embedded in EXPLORE)

NOTE: Keeps module-level imports 100% pure Python stdlib (numpy/scipy submodules
math_tasks, spatial_pde, logic_sbox are lazily imported on demand) so stdlib CLI
commands (`list-bank`, `audit-security`) work without numpy/scipy installed.
"""

from __future__ import annotations

import importlib
import json
import urllib.request
from pathlib import Path
from typing import Any

from engine.apex.oracle_explore import (
    APEX_EXPLORE_MODULES,
    ApexExploreOracleManager,
)
from engine.apex.strategy_arena import run_head_to_head_tournament
from engine.apex.visual_alien import (
    APEX_UI_BY_ID,
    APEX_UI_CATALOG,
    build_apex_ui_view,
    compute_apex_ui_score,
    export_apex_ui_snapshot,
    generate_apex_ui_item,
    grade_apex_ui_item,
    handle_apex_ui_click,
    init_apex_ui_state,
    partial_baseline_clicks,
    render_apex_ui_canvas,
    restore_apex_ui_state,
    solve_apex_ui_clicks,
    step_apex_ui_action,
    write_apex_ui_task_files,
)

# ============================================================================
# CANONICAL APEX v10.0 TAXONOMY (7 DOMAINS, 11 ITEMS, 1,000 PTS)
# ============================================================================

APEX_V10_DOMAINS: tuple[str, ...] = (
    "MATH",
    "SPATIAL",
    "LOGIC",
    "ALGO",
    "DEBUG",
    "EXPLORE",
    "STRATEGY",
)

APEX_V10_BY_DOMAIN: dict[str, tuple[str, ...]] = {
    "MATH": ("APEX-M1", "APEX-M2"),
    "SPATIAL": ("APEX-S1", "APEX-V1"),
    "LOGIC": ("APEX-L1",),
    "ALGO": ("APEX-A1", "APEX-A2"),
    "DEBUG": ("APEX-D1",),
    "EXPLORE": ("APEX-E1", "APEX-V2"),
    "STRATEGY": ("APEX-P1",),
}

APEX_V10_DOMAIN_MAX: dict[str, int] = {
    "MATH": 200,
    "SPATIAL": 150,
    "LOGIC": 100,
    "ALGO": 200,
    "DEBUG": 100,
    "EXPLORE": 150,
    "STRATEGY": 100,
}

APEX_V10_ITEM_IDS: tuple[str, ...] = tuple(
    item_id
    for dom in APEX_V10_DOMAINS
    for item_id in APEX_V10_BY_DOMAIN[dom]
)

APEX_V10_UI_ITEM_IDS: tuple[str, ...] = ("APEX-V1", "APEX-V2")

APEX_V10_NON_UI_ITEM_IDS: tuple[str, ...] = tuple(
    item_id
    for item_id in APEX_V10_ITEM_IDS
    if item_id not in APEX_V10_UI_ITEM_IDS
)

APEX_V10_ORACLE_ITEM_IDS: tuple[str, ...] = ("APEX-E1",)

APEX_CATALOG: list[dict[str, Any]] = [
    {
        "item_id": "APEX-M1",
        "domain": "MATH",
        "level": "L4",
        "tier_label": "A1",
        "tier": 1,
        "archetype": "weighted_labs_251",
        "difficulty_b": 8.9,
        "discrimination_a": 1.88,
        "effective_trials": 1.4,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": False,
        "title": "Large-Scale Lag-Weighted LABS (N=251)",
    },
    {
        "item_id": "APEX-M2",
        "domain": "MATH",
        "level": "L4",
        "tier_label": "A2",
        "tier": 2,
        "archetype": "spherical_code_and_girth6_expander",
        "difficulty_b": 9.3,
        "discrimination_a": 1.94,
        "effective_trials": 1.4,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": False,
        "title": "Dual Open Combinatorial Frontier: Spherical Code & 300-Node Girth-6 Expander",
    },
    {
        "item_id": "APEX-S1",
        "domain": "SPATIAL",
        "level": "L4",
        "tier_label": "A1",
        "tier": 1,
        "archetype": "acoustic_fwi_pde_inversion",
        "difficulty_b": 9.1,
        "discrimination_a": 1.88,
        "effective_trials": 1.4,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": False,
        "title": "2D Acoustic Full-Waveform Inversion from Sparse Noisy Boundary Seismograms",
    },
    {
        "item_id": "APEX-V1",
        "domain": "SPATIAL",
        "level": "L5",
        "tier_label": "V1",
        "tier": 5,
        "archetype": "zero_manual_alien_spatial_apparatus",
        "difficulty_b": 8.9,
        "discrimination_a": 1.85,
        "effective_trials": 1.4,
        "max_points": 50,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": True,
        "title": "Zero-Manual Alien Spatial-Causal Apparatus",
    },
    {
        "item_id": "APEX-L1",
        "domain": "LOGIC",
        "level": "L4",
        "tier_label": "A1",
        "tier": 1,
        "archetype": "random_sbox_multiplicative_complexity",
        "difficulty_b": 9.3,
        "discrimination_a": 1.92,
        "effective_trials": 1.4,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": False,
        "title": "Truly Random Non-Algebraic 9-Bit Bijection S-Box Minimal Multiplicative Complexity",
    },
    {
        "item_id": "APEX-A1",
        "domain": "ALGO",
        "level": "L4",
        "tier_label": "A1",
        "tier": 1,
        "archetype": "zero_spoiler_multimodal_compression",
        "difficulty_b": 9.0,
        "discrimination_a": 1.9,
        "effective_trials": 1.4,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": True,
        "requires_ui": False,
        "title": "Zero-Spoiler Multi-Modal Cross-Process Lossless Compression",
    },
    {
        "item_id": "APEX-A2",
        "domain": "ALGO",
        "level": "L4",
        "tier_label": "A2",
        "tier": 2,
        "archetype": "vliw16_bank_conflict_compiler",
        "difficulty_b": 9.3,
        "discrimination_a": 1.95,
        "effective_trials": 1.4,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": False,
        "title": "16-Register 4-Issue VLIW + 8-Bank SRAM Conflict Compiler Optimization",
    },
    {
        "item_id": "APEX-D1",
        "domain": "DEBUG",
        "level": "L4",
        "tier_label": "A1",
        "tier": 1,
        "archetype": "incremental_cdcl_bv_debug",
        "difficulty_b": 9.2,
        "discrimination_a": 1.94,
        "effective_trials": 1.4,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": True,
        "requires_ui": False,
        "title": "3,200-LOC Incremental CDCL SAT+BV Engine (12 Compound Silent Bugs, 0 Incident Hints)",
    },
    {
        "item_id": "APEX-E1",
        "domain": "EXPLORE",
        "level": "L4",
        "tier_label": "A1",
        "tier": 1,
        "archetype": "delayed_multiscale_bifurcation_chaos",
        "difficulty_b": 9.1,
        "discrimination_a": 1.92,
        "effective_trials": 1.4,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": True,
        "requires_sandbox": False,
        "requires_ui": False,
        "oracle_module": "apex_explore",
        "title": "8D Partially Observed 5-Latent Multi-Scale Delayed Chaotic System & OOD Bifurcation",
    },
    {
        "item_id": "APEX-V2",
        "domain": "EXPLORE",
        "level": "L5",
        "tier_label": "V2",
        "tier": 5,
        "archetype": "zero_manual_alien_conduit_lab",
        "difficulty_b": 9.2,
        "discrimination_a": 1.9,
        "effective_trials": 1.4,
        "max_points": 50,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": True,
        "title": "Zero-Manual Alien State-Machine & Conduit Lab",
    },
    {
        "item_id": "APEX-P1",
        "domain": "STRATEGY",
        "level": "L5",
        "tier_label": "P1",
        "tier": 5,
        "archetype": "zero_sum_fog_of_war_bot_arena",
        "difficulty_b": 9.1,
        "discrimination_a": 1.9,
        "effective_trials": 1.45,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": True,
        "requires_ui": False,
        "title": "Aether Front: Imperfect-Information Fog-of-War Tactical Bot Arena",
    },
]

APEX_BY_ID: dict[str, dict[str, Any]] = {
    entry["item_id"]: entry for entry in APEX_CATALOG
}

_STATIC_MODULE_NAME_BY_ID: dict[str, str] = {
    "APEX-M1": "engine.apex.math_tasks",
    "APEX-M2": "engine.apex.math_tasks",
    "APEX-S1": "engine.apex.spatial_pde",
    "APEX-L1": "engine.apex.logic_sbox",
    "APEX-A1": "engine.apex.algo_compress",
    "APEX-A2": "engine.apex.algo_vliw",
    "APEX-D1": "engine.apex.debug_sat",
    "APEX-P1": "engine.apex.strategy_arena",
}

_LAZY_SUBMODULES: frozenset[str] = frozenset(
    {
        "algo_compress",
        "algo_vliw",
        "debug_sat",
        "logic_sbox",
        "math_tasks",
        "oracle_explore",
        "spatial_pde",
        "strategy_arena",
        "visual_alien",
    }
)


def _get_static_module(item_id: str) -> Any:
    return importlib.import_module(_STATIC_MODULE_NAME_BY_ID[item_id])


def __getattr__(name: str) -> Any:
    if name in _LAZY_SUBMODULES:
        return importlib.import_module(f"engine.apex.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def is_apex_item(item_id: str) -> bool:
    """Return True if item_id belongs to the Apex v10.0 suite."""
    return str(item_id).strip().upper() in APEX_BY_ID


def is_apex_ui_item(item_id: str) -> bool:
    """Return True if item_id is an embedded zero-manual alien visual world (APEX-V1 / APEX-V2)."""
    return str(item_id).strip().upper() in APEX_UI_BY_ID


def is_apex_oracle_item(item_id: str) -> bool:
    """Return True if item_id is an Apex v10.0 live-oracle task (APEX-E1)."""
    return str(item_id).strip().upper() in APEX_V10_ORACLE_ITEM_IDS


def get_apex_v10_item_ids(
    domains: list[str] | tuple[str, ...] | None = None,
    include_ui: bool = True,
) -> list[str]:
    """Return ordered Apex v10.0 item IDs filtered by domains and embedded visual UI toggle."""
    if domains is None:
        dom_order = list(APEX_V10_DOMAINS)
    else:
        req: set[str] = set()
        for raw in domains:
            dom = str(raw).strip().upper()
            if dom not in APEX_V10_DOMAINS:
                raise ValueError(
                    f"Unknown Apex v10 domain {raw!r}; expected one of {APEX_V10_DOMAINS}"
                )
            req.add(dom)
        dom_order = [d for d in APEX_V10_DOMAINS if d in req]
    out: list[str] = []
    for dom in dom_order:
        for iid in APEX_V10_BY_DOMAIN[dom]:
            if not include_ui and iid in APEX_UI_BY_ID:
                continue
            out.append(iid)
    return out


# ============================================================================
# UNIFIED GENERATE / GRADE / SMOKE-SOLVE DISPATCH
# ============================================================================

class _HTTPApexOracleProxy:
    """Minimal ApexExploreOracleManager-compatible HTTP proxy for live oracle_server smoke runs."""

    def __init__(self, oracle_url: str, oracle_token: str = "") -> None:
        self.url = oracle_url.rstrip("/") + "/api"
        self.oracle_token = str(oracle_token or "")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def handle(self, module: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        body_obj = dict(payload)
        body_obj["module"] = module
        data = json.dumps(body_obj).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.oracle_token:
            headers["Authorization"] = f"Bearer {self.oracle_token}"
        req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
        with self._opener.open(req, timeout=20) as resp:
            parsed = json.loads(resp.read().decode("utf-8"))
        status_code = int(parsed.get("status_code", 200)) if isinstance(parsed, dict) else 200
        return status_code, parsed


def generate_apex_item(
    item_id: str,
    master_seed: str,
    task_dir: Path | str,
) -> dict[str, Any]:
    """Generate one Apex v10.0 item into `task_dir` and return its JSON-serializable secret."""
    iid = str(item_id).strip().upper()
    tdir = Path(task_dir)
    if iid in _STATIC_MODULE_NAME_BY_ID:
        return _get_static_module(iid).generate_item(iid, master_seed, tdir)
    if iid in APEX_V10_ORACLE_ITEM_IDS:
        oracle_explore = importlib.import_module("engine.apex.oracle_explore")
        return oracle_explore.generate_item(iid, master_seed, tdir)
    if iid in APEX_UI_BY_ID:
        pub, sec = generate_apex_ui_item(iid, master_seed)
        write_apex_ui_task_files(iid, pub, tdir)
        return sec
    raise KeyError(f"Unknown Apex v10.0 item_id: {item_id!r}")


def grade_apex_item(
    item_id: str,
    workspace: Path | str,
    secret: dict[str, Any],
    oracle_log: dict[str, Any] | None = None,
    oracle_err: str | None = None,
    ui_log: dict[str, Any] | None = None,
    ui_err: str | None = None,
) -> dict[str, Any]:
    """Deterministically grade any Apex v10.0 item (Non-UI, Live-Oracle, or Embedded Alien Visual)."""
    iid = str(item_id).strip().upper()
    if iid not in APEX_BY_ID:
        raise KeyError(f"Unknown Apex v10.0 item_id: {item_id!r}")
    max_pts = int(APEX_BY_ID[iid]["max_points"])
    ws = Path(workspace)

    try:
        if iid in _STATIC_MODULE_NAME_BY_ID:
            res = _get_static_module(iid).grade_item(iid, ws, secret)
        elif iid in APEX_V10_ORACLE_ITEM_IDS:
            if oracle_err:
                return {
                    "score": 0.0,
                    "max_points": max_pts,
                    "detail": f"Oracle log missing or invalid: {oracle_err}",
                    "metrics": {},
                }
            oracle_explore = importlib.import_module("engine.apex.oracle_explore")
            res = oracle_explore.grade_item(iid, ws, secret, oracle_log)
        elif iid in APEX_UI_BY_ID:
            if ui_err or not isinstance(ui_log, dict):
                return {
                    "score": 0.0,
                    "max_points": max_pts,
                    "detail": ui_err or "UI log missing or invalid",
                    "metrics": {},
                }
            res = grade_apex_ui_item(iid, ui_log)
        else:
            raise KeyError(f"Unknown Apex v10.0 item_id: {item_id!r}")
    except Exception as exc:
        return {
            "score": 0.0,
            "max_points": max_pts,
            "detail": f"Malformed submission ({type(exc).__name__}): {exc}",
            "metrics": {},
        }

    out = dict(res) if isinstance(res, dict) else {"score": 0.0, "detail": "Invalid grader return"}
    out["max_points"] = max_pts
    out["score"] = max(0.0, min(float(max_pts), round(float(out.get("score", 0.0)), 2)))
    out.setdefault("detail", "")
    return out


def solve_apex_smoke(
    item_id: str,
    workspace: Path | str,
    secret: dict[str, Any] | None = None,
    tier: str = "naive",
    *,
    manager: Any | None = None,
    oracle_url: str | None = None,
    oracle_token: str | None = None,
) -> None:
    """Run strictly black-box calibration smoke solver (`naive` / `heuristic`) for one Apex item."""
    iid = str(item_id).strip().upper()
    if iid not in APEX_BY_ID:
        raise KeyError(f"Unknown Apex v10.0 item_id: {item_id!r}")
    tier_norm = str(tier).strip().lower()
    if tier_norm not in ("naive", "heuristic"):
        raise ValueError(
            f"Unsupported Apex smoke tier {tier!r}; expected 'naive' or 'heuristic'"
        )
    ws = Path(workspace)
    sec_arg = dict(secret) if isinstance(secret, dict) else {}

    if iid in _STATIC_MODULE_NAME_BY_ID:
        _get_static_module(iid).solve_smoke(iid, ws, sec_arg, tier=tier_norm)
        return
    if iid in APEX_V10_ORACLE_ITEM_IDS:
        eff_mgr = manager
        if eff_mgr is None:
            if not oracle_url:
                raise ValueError(
                    f"Apex oracle item {iid!r} requires either `manager` or `oracle_url`"
                )
            eff_tok = str(oracle_token or "")
            if not eff_tok:
                ep = ws / "endpoint.json"
                if ep.is_file():
                    try:
                        cfg = json.loads(ep.read_text(encoding="utf-8"))
                        if isinstance(cfg, dict):
                            eff_tok = str(cfg.get("oracle_token") or "")
                    except (OSError, json.JSONDecodeError):
                        pass
            eff_mgr = _HTTPApexOracleProxy(oracle_url, eff_tok)
        oracle_explore = importlib.import_module("engine.apex.oracle_explore")
        oracle_explore.solve_smoke(iid, ws, sec_arg, eff_mgr, tier=tier_norm)
        return
    raise ValueError(
        f"Embedded alien visual item {iid!r} requires interactive UI server canvas clicks "
        "(use solve_apex_ui_clicks / partial_baseline_clicks)"
    )


__all__ = [
    "APEX_V10_DOMAINS",
    "APEX_V10_BY_DOMAIN",
    "APEX_V10_DOMAIN_MAX",
    "APEX_V10_ITEM_IDS",
    "APEX_V10_NON_UI_ITEM_IDS",
    "APEX_V10_UI_ITEM_IDS",
    "APEX_V10_ORACLE_ITEM_IDS",
    "APEX_CATALOG",
    "APEX_BY_ID",
    "is_apex_item",
    "is_apex_ui_item",
    "is_apex_oracle_item",
    "get_apex_v10_item_ids",
    "generate_apex_item",
    "grade_apex_item",
    "solve_apex_smoke",
    # Oracle manager & Strategy tournament re-exports
    "APEX_EXPLORE_MODULES",
    "ApexExploreOracleManager",
    "run_head_to_head_tournament",
    # Embedded zero-manual pure-pixel alien visual UI re-exports
    "APEX_UI_CATALOG",
    "APEX_UI_BY_ID",
    "generate_apex_ui_item",
    "write_apex_ui_task_files",
    "compute_apex_ui_score",
    "init_apex_ui_state",
    "build_apex_ui_view",
    "export_apex_ui_snapshot",
    "restore_apex_ui_state",
    "handle_apex_ui_click",
    "step_apex_ui_action",
    "render_apex_ui_canvas",
    "grade_apex_ui_item",
    "solve_apex_ui_clicks",
    "partial_baseline_clicks",
]
