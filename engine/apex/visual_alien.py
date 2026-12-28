"""AIBench-2026 Apex v10.0 — Embedded Zero-Manual Alien Visual Worlds (APEX-V1 & APEX-V2).

Mechanism 3 (ARC-AGI-3 Zero-Manual Paradigm):
  - `problem.md`, public metadata, JSON API responses, and rendered pixels contain
    ZERO explanation of any alien physics rule, glyph behavior, mode, or trap.
  - A Procedural Alien-Physics DSL samples fresh hidden causal laws per seed and runs
    exact offline BFS verification to guarantee:
      * Exact shortest-path solution `par` strictly in [11, 16] clicks
      * Non-trivial multi-rule / multi-mode interaction
      * >= 2 provably irreversible trap / deadlock states directly adjacent to the
        optimal path, requiring discovery and strategic use of the `RESET` button
        (whose clicks count against the cumulative action budget).

Embedded domains (NO standalone UI domain):
  - `APEX-V1` (50 pts, domain="SPATIAL"):
      Zero-Manual Alien Spatial-Causal Apparatus (6x6 board + GOAL PREVIEW + RESET)
  - `APEX-V2` (50 pts, domain="EXPLORE"):
      Zero-Manual Alien State-Machine & Conduit Lab (8-node conduit graph + 6 arcane
      control pads + hidden 3-state latent mode + GOAL PREVIEW + RESET)

Matches `engine/frontier/visual_ui.py` interface 100% for seamless `ui_server.py`
integration. All canvases are 680x440 pure-stdlib `BitmapCanvas` frames with
deterministic `add_visual_grain(..., amplitude=2)` and ZERO numeric state readouts.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import random
from collections import deque
from pathlib import Path
from typing import Any

from engine.rasterizer import BitmapCanvas


# ============================================================================
# CATALOG & REGISTRY
# ============================================================================

APEX_UI_CATALOG: list[dict[str, Any]] = [
    {
        "item_id": "APEX-V1",
        "domain": "SPATIAL",
        "level": "L5",
        "tier": 5,
        "archetype": "zero_manual_alien_spatial_apparatus",
        "difficulty_b": 8.9,
        "discrimination_a": 1.85,
        "effective_trials": 1.40,
        "max_points": 50,
        "is_cat": False,
        "is_frontier": False,
        "is_apex": True,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": True,
        "title": "Zero-Manual Alien Spatial-Causal Apparatus",
    },
    {
        "item_id": "APEX-V2",
        "domain": "EXPLORE",
        "level": "L5",
        "tier": 5,
        "archetype": "zero_manual_alien_conduit_lab",
        "difficulty_b": 9.2,
        "discrimination_a": 1.90,
        "effective_trials": 1.40,
        "max_points": 50,
        "is_cat": False,
        "is_frontier": False,
        "is_apex": True,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": True,
        "title": "Zero-Manual Alien State-Machine & Conduit Lab",
    },
]

APEX_UI_BY_ID: dict[str, dict[str, Any]] = {
    entry["item_id"]: entry for entry in APEX_UI_CATALOG
}


# ============================================================================
# SHARED UTILITIES & ANTI-SATURATION SCORING CURVE
# ============================================================================

def _derive_rng(master_seed: str, tag: str) -> random.Random:
    digest = hashlib.sha256(f"{master_seed}::{tag}".encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _is_finite_number(val: Any) -> bool:
    return (
        isinstance(val, (int, float))
        and not isinstance(val, bool)
        and math.isfinite(float(val))
    )


def _apex_solved_score(max_pts: float, par: int, solve_actions: int) -> float:
    """Steep continuous anti-saturation curve on solved items (max_pts = 50.0).

    Calibration targets for max_pts = 50.0:
      - 1.0x par -> 50.0
      - 1.5x par -> ~40.5-41.0
      - 2.0x par -> ~34.6
      - 3.0x par -> ~28.7
      - 5.0x par -> ~25.5
      - Asymptotic solved floor -> 25.0 (50%)
    """
    p = max(1.0, float(par))
    eff = max(1.0, float(solve_actions))
    if eff <= p:
        return round(max_pts, 2)
    excess = (eff / p) - 1.0
    frac = 0.50 + 0.50 * math.exp(-0.96 * excess)
    return round(max_pts * frac, 2)


def _draw_budget_gauge(
    cv: BitmapCanvas,
    x0: int,
    y0: int,
    w: int,
    h: int,
    actions: int,
    par: int,
    resets: int,
    solved: bool,
) -> None:
    """Pure visual action-budget gauge bar (ZERO numeric digits or rule text)."""
    cv.fill_rect(x0, y0, w, h, (13, 20, 36))
    cv.stroke_rect(x0, y0, w, h, (60, 76, 102), 1)

    # Smooth visual fill mapping 0..4*par across full bar width
    cap = max(12.0, float(par) * 4.0)
    ratio = min(1.0, float(max(0, actions)) / cap)
    inner_w = max(0, w - 4)
    fill_w = int(round(inner_w * ratio))

    if solved:
        bar_col = (52, 211, 153)
    elif actions <= par:
        bar_col = (56, 189, 248)
    elif actions <= int(round(par * 2.0)):
        bar_col = (251, 191, 36)
    else:
        bar_col = (248, 113, 113)

    if fill_w > 0:
        cv.fill_rect(x0 + 2, y0 + 2, fill_w, h - 4, bar_col)

    # Subtle par reference tick (1x and 2x par marks, unlabeled)
    par_x = x0 + 2 + int(round(inner_w * (float(par) / cap)))
    par2_x = x0 + 2 + int(round(inner_w * (float(2 * par) / cap)))
    cv.fill_rect(par_x, y0 + 1, 2, h - 2, (226, 232, 240))
    cv.fill_rect(par2_x, y0 + 2, 1, h - 4, (148, 163, 184))

    # Small amber pip marks at right end for resets (pure visual, max 6 pips)
    n_pips = min(6, max(0, int(resets)))
    for i in range(n_pips):
        px = x0 + w - 8 - i * 8
        cv.fill_circle(float(px), float(y0 + h // 2), 2.3, (251, 146, 60))


# ============================================================================
# APEX-V1: PROCEDURAL ZERO-MANUAL ALIEN SPATIAL-CAUSAL APPARATUS
# ============================================================================

_V1_N: int = 6
_V1_BOARD_X0: int = 20
_V1_BOARD_Y0: int = 42
_V1_CELL: int = 60  # 6 * 60 = 360 -> x in [20, 380], y in [42, 402]

_V1_GOAL_X0: int = 415
_V1_GOAL_Y0: int = 55
_V1_GOAL_CELL: int = 40  # 6 * 40 = 240 -> x in [415, 655], y in [55, 295]

_V1_RESET_RECT: tuple[int, int, int, int] = (460, 335, 610, 385)

# 4 vivid geometric glyph palettes (Diamond, Ring, Triangle, Cross)
_V1_GLYPH_COLORS: tuple[tuple[int, int, int], ...] = (
    (56, 189, 248),   # 0: Cyan Diamond
    (251, 191, 36),   # 1: Amber Ring
    (192, 132, 252),  # 2: Violet Triangle
    (251, 113, 133),  # 3: Coral Cross
)

# Rule family tags (used ONLY internally during offline BFS verification, never exposed!)
_V1_RF_PUSH = 1 << 0
_V1_RF_PULL = 1 << 1
_V1_RF_KNIGHT = 1 << 2
_V1_RF_POLARITY = 1 << 3
_V1_RF_PORTAL = 1 << 4


def _v1_canonical_tokens(tokens: list[tuple[int, int, int, int]]) -> tuple[tuple[int, int, int, int], ...]:
    """Canonicalize tokens as sorted tuple of (r, c, glyph, frozen)."""
    return tuple(sorted(tokens))


def _v1_apply_step(
    rules: dict[str, Any],
    state_key: tuple[tuple[tuple[int, int, int, int], ...], int],
    click_rc: tuple[int, int],
) -> tuple[tuple[tuple[tuple[int, int, int, int], ...], int], bool, int]:
    """Execute one deterministic alien-physics click on (r, c).

    State representation:
      `state_key = (tokens_tuple, burned_mask)`
      where `tokens_tuple` is sorted `((r, c, glyph, frozen), ...)` and `burned_mask`
      is a bitmask over `rules["burn_cells"]`.

    Returns `(next_state_key, changed, fired_rule_mask)`.
    """
    tokens_tup, burned_mask = state_key
    toks = [list(t) for t in tokens_tup]  # [r, c, glyph, frozen]

    # Locate clicked token
    idx = -1
    for i, t in enumerate(toks):
        if t[0] == click_rc[0] and t[1] == click_rc[1]:
            idx = i
            break
    if idx < 0:
        return state_key, False, 0
    if toks[idx][3] == 1:
        # Irreversibly clamped token cannot act
        return state_key, False, 0

    walls = rules["_walls_set"]
    portal_map = rules["_portal_map"]
    lock_set = rules["_lock_set"]
    burn_idx_map = rules["_burn_idx_map"]
    catalyst_set = rules["_catalyst_set"]

    # Map current occupied cells -> token index
    occ: dict[tuple[int, int], int] = {(t[0], t[1]): i for i, t in enumerate(toks)}

    def _is_blocked_cell(rr: int, cc: int, bmask: int) -> bool:
        if not (0 <= rr < _V1_N and 0 <= cc < _V1_N):
            return True
        if (rr, cc) in walls:
            return True
        b_i = burn_idx_map.get((rr, cc))
        if b_i is not None and ((bmask >> b_i) & 1):
            return True
        return False

    fired = 0
    sr, sc, g, _ = toks[idx]
    law = rules["glyph_laws"][g]
    new_burned = burned_mask

    # Volatile Burn-After-Click tile: clicking a token currently standing on it
    # executes its law AND irreversibly scorches that tile!
    b_start = burn_idx_map.get((sr, sc))
    if b_start is not None and not ((new_burned >> b_start) & 1):
        new_burned |= (1 << b_start)

    moved_indices: list[int] = []
    kind = law["kind"]

    if kind == "push":
        dr, dc = law["dir"]
        max_steps = int(law["steps"])
        cr, cc = sr, sc
        pushed_any = False
        for _ in range(max_steps):
            nr, nc = cr + dr, cc + dc
            if _is_blocked_cell(nr, nc, new_burned):
                break
            other = occ.get((nr, nc))
            if other is not None:
                if toks[other][3] == 1:
                    break
                pr, pc = nr + dr, nc + dc
                if not _is_blocked_cell(pr, pc, new_burned) and (pr, pc) not in occ:
                    del occ[(nr, nc)]
                    del occ[(cr, cc)]
                    toks[other][0], toks[other][1] = pr, pc
                    toks[idx][0], toks[idx][1] = nr, nc
                    occ[(pr, pc)] = other
                    occ[(nr, nc)] = idx
                    cr, cc = nr, nc
                    moved_indices.extend([idx, other])
                    pushed_any = True
                break
            else:
                del occ[(cr, cc)]
                toks[idx][0], toks[idx][1] = nr, nc
                occ[(nr, nc)] = idx
                cr, cc = nr, nc
                moved_indices.append(idx)
        if pushed_any or (cr, cc) != (sr, sc):
            fired |= _V1_RF_PUSH

    elif kind == "pull":
        dr, dc = law["dir"]
        nr, nc = sr + dr, sc + dc
        moved_self = False
        if not _is_blocked_cell(nr, nc, new_burned) and (nr, nc) not in occ:
            del occ[(sr, sc)]
            toks[idx][0], toks[idx][1] = nr, nc
            occ[(nr, nc)] = idx
            moved_indices.append(idx)
            moved_self = True
        # Magnetic Pull: scan strictly behind the starting cell along (-dr, -dc)
        # and pull the nearest unfrozen token 1 step toward (sr, sc)!
        cur_r, cur_c = sr - dr, sc - dc
        pulled_other = False
        while 0 <= cur_r < _V1_N and 0 <= cur_c < _V1_N:
            if _is_blocked_cell(cur_r, cur_c, new_burned):
                break
            other = occ.get((cur_r, cur_c))
            if other is not None:
                if toks[other][3] == 0:
                    tr, tc = cur_r + dr, cur_c + dc
                    if not _is_blocked_cell(tr, tc, new_burned) and (tr, tc) not in occ:
                        del occ[(cur_r, cur_c)]
                        toks[other][0], toks[other][1] = tr, tc
                        occ[(tr, tc)] = other
                        moved_indices.append(other)
                        pulled_other = True
                break
            cur_r -= dr
            cur_c -= dc
        if moved_self or pulled_other:
            fired |= _V1_RF_PULL

    elif kind == "knight":
        kr, kc = law["vec"]
        # Try primary knight vector; if out-of-bounds/wall/burned, try opposite (-kr, -kc)
        chosen: tuple[int, int] | None = None
        for v_r, v_c in ((kr, kc), (-kr, -kc)):
            nr, nc = sr + v_r, sc + v_c
            if not _is_blocked_cell(nr, nc, new_burned):
                other = occ.get((nr, nc))
                if other is None or toks[other][3] == 0:
                    chosen = (nr, nc)
                    break
        if chosen is not None:
            nr, nc = chosen
            other = occ.get((nr, nc))
            if other is None:
                del occ[(sr, sc)]
                toks[idx][0], toks[idx][1] = nr, nc
                occ[(nr, nc)] = idx
                moved_indices.append(idx)
            else:
                # Knight-Swap!
                toks[idx][0], toks[idx][1] = nr, nc
                toks[other][0], toks[other][1] = sr, sc
                occ[(nr, nc)] = idx
                occ[(sr, sc)] = other
                moved_indices.extend([idx, other])
            fired |= _V1_RF_KNIGHT

    elif kind == "polarity":
        dr, dc = law["dir"]
        nr, nc = sr + dr, sc + dc
        if not _is_blocked_cell(nr, nc, new_burned) and (nr, nc) not in occ:
            del occ[(sr, sc)]
            toks[idx][0], toks[idx][1] = nr, nc
            occ[(nr, nc)] = idx
            moved_indices.append(idx)
        # Invert/permute glyphs of neighbors around new position
        cr, cc = toks[idx][0], toks[idx][1]
        perm = rules["polarity_perm"]
        offsets = rules["_polarity_offsets"]
        flipped_any = False
        for odr, odc in offsets:
            other = occ.get((cr + odr, cc + odc))
            if other is not None and other != idx and toks[other][3] == 0:
                toks[other][2] = int(perm[toks[other][2]])
                flipped_any = True
        if flipped_any or int(law.get("self_flip", 0)):
            if not flipped_any and int(law.get("self_flip", 0)):
                toks[idx][2] = int(perm[toks[idx][2]])
            fired |= _V1_RF_POLARITY

    # Post-move floor interactions (deduplicated in deterministic order)
    seen_m: set[int] = set()
    uniq_moved: list[int] = []
    for mi in moved_indices:
        if mi not in seen_m:
            seen_m.add(mi)
            uniq_moved.append(mi)

    portal_swap = bool(rules["portal_swap"])
    portal_shift = bool(rules["portal_shift"])
    shift_perm = rules["portal_perm"]
    cat_perm = rules["catalyst_perm"]
    immune_glyph = int(rules["lock_immune_glyph"])

    for mi in uniq_moved:
        if toks[mi][3] == 1:
            continue
        pos = (toks[mi][0], toks[mi][1])
        # 1) Paired Portal Teleportation
        if pos in portal_map:
            dst = portal_map[pos]
            if not _is_blocked_cell(dst[0], dst[1], new_burned):
                other = occ.get(dst)
                if other is None:
                    del occ[pos]
                    toks[mi][0], toks[mi][1] = dst[0], dst[1]
                    occ[dst] = mi
                    if portal_shift:
                        toks[mi][2] = int(shift_perm[toks[mi][2]])
                    fired |= _V1_RF_PORTAL
                    pos = dst
                elif portal_swap and toks[other][3] == 0:
                    toks[mi][0], toks[mi][1] = dst[0], dst[1]
                    toks[other][0], toks[other][1] = pos[0], pos[1]
                    occ[dst] = mi
                    occ[pos] = other
                    if portal_shift:
                        toks[mi][2] = int(shift_perm[toks[mi][2]])
                    fired |= _V1_RF_PORTAL
                    pos = dst

        # 2) Catalyst Floor Beacon -> Polarity Glyph Shift
        if pos in catalyst_set:
            toks[mi][2] = int(cat_perm[toks[mi][2]])
            fired |= _V1_RF_POLARITY

        # 3) Irreversible Lock Well (freezes any non-immune glyph!)
        if pos in lock_set and toks[mi][2] != immune_glyph:
            toks[mi][3] = 1

    new_key = (_v1_canonical_tokens([(t[0], t[1], t[2], t[3]) for t in toks]), new_burned)
    changed = new_key != state_key
    return new_key, changed, fired


def _v1_compile_rules(raw_rules: dict[str, Any]) -> dict[str, Any]:
    """Attach fast lookup sets/dicts onto a serializable V1 rule dictionary."""
    r = dict(raw_rules)
    r["_walls_set"] = {(int(p[0]), int(p[1])) for p in r["walls"]}
    pa = (int(r["portals"][0][0]), int(r["portals"][0][1]))
    pb = (int(r["portals"][1][0]), int(r["portals"][1][1]))
    r["_portal_map"] = {pa: pb, pb: pa}
    r["_lock_set"] = {(int(p[0]), int(p[1])) for p in r["lock_cells"]}
    r["_burn_idx_map"] = {(int(p[0]), int(p[1])): i for i, p in enumerate(r["burn_cells"])}
    r["_catalyst_set"] = {(int(p[0]), int(p[1])) for p in r["catalyst_cells"]}
    nb_mode = str(r["polarity_nb"])
    if nb_mode == "ortho":
        r["_polarity_offsets"] = ((-1, 0), (1, 0), (0, -1), (0, 1))
    elif nb_mode == "diag":
        r["_polarity_offsets"] = ((-1, -1), (-1, 1), (1, -1), (1, 1))
    else:
        r["_polarity_offsets"] = (
            (-1, 0), (1, 0), (0, -1), (0, 1),
            (-1, -1), (-1, 1), (1, -1), (1, 1),
        )
    return r


def _v1_strip_compiled(rules: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rules.items() if not k.startswith("_")}


def _gen_apex_v1(rng: random.Random) -> tuple[dict[str, Any], dict[str, Any]]:
    """Sample alien rules + 6x6 board and offline-BFS verify par in [11, 16] with >=2 traps."""
    meta = APEX_UI_BY_ID["APEX-V1"]
    all_cells = [(r, c) for r in range(_V1_N) for c in range(_V1_N)]
    cardinals = [(-1, 0), (1, 0), (0, -1), (0, 1)]
    diags = [(-1, -1), (-1, 1), (1, -1), (1, 1)]
    knights = [(-2, -1), (-2, 1), (2, -1), (2, 1), (-1, -2), (-1, 2), (1, -2), (1, 2)]

    for _attempt in range(180):
        # 1. Sample random assignment of the 4 alien movement laws across glyphs 0..3
        law_order = ["push", "pull", "knight", "polarity"]
        rng.shuffle(law_order)

        # Pick well-balanced complementary directions so tokens can traverse the whole 6x6 grid
        d_push = rng.choice(cardinals)
        perp_dirs = [d for d in cardinals if d[0] * d_push[0] + d[1] * d_push[1] == 0]
        d_pull = rng.choice(perp_dirs)
        # Polarity step opposes or balances push+pull
        opp_cands = [(-d_push[0], -d_push[1]), (-d_pull[0], -d_pull[1])] + [
            d for d in diags if d[0] * (-d_push[0] - d_pull[0]) + d[1] * (-d_push[1] - d_pull[1]) > 0
        ]
        d_pol = rng.choice(opp_cands)
        v_knight = rng.choice(knights)

        glyph_laws: list[dict[str, Any]] = [{} for _ in range(4)]
        for g_idx, lk in enumerate(law_order):
            if lk == "push":
                glyph_laws[g_idx] = {"kind": "push", "dir": list(d_push), "steps": rng.choice([1, 2])}
            elif lk == "pull":
                glyph_laws[g_idx] = {"kind": "pull", "dir": list(d_pull)}
            elif lk == "knight":
                glyph_laws[g_idx] = {"kind": "knight", "vec": list(v_knight)}
            else:
                glyph_laws[g_idx] = {"kind": "polarity", "dir": list(d_pol), "self_flip": 1}

        # Sample a 4-cycle polarity permutation and a distinct catalyst involution/cycle
        cyc = [0, 1, 2, 3]
        rng.shuffle(cyc)
        pol_perm = [0] * 4
        for i in range(4):
            pol_perm[cyc[i]] = cyc[(i + 1) % 4]

        cyc2 = [0, 1, 2, 3]
        rng.shuffle(cyc2)
        cat_perm = [0] * 4
        cat_perm[cyc2[0]] = cyc2[1]
        cat_perm[cyc2[1]] = cyc2[0]
        cat_perm[cyc2[2]] = cyc2[3]
        cat_perm[cyc2[3]] = cyc2[2]

        port_perm = [pol_perm[pol_perm[i]] for i in range(4)]

        # 2. Sample clean 6x6 board geometry
        pool = list(all_cells)
        rng.shuffle(pool)
        # Keep walls mostly non-adjacent to corners so board stays open
        walls = [list(pool.pop()) for _ in range(rng.randint(3, 5))]
        portals = [list(pool.pop()), list(pool.pop())]
        # Ensure portals are at least Manhattan distance 3 apart
        if abs(portals[0][0] - portals[1][0]) + abs(portals[0][1] - portals[1][1]) < 3:
            continue
        catalyst_cells = [list(pool.pop()), list(pool.pop())]
        lock_cells = [list(pool.pop()), list(pool.pop())]
        burn_cells = [list(pool.pop()), list(pool.pop())]
        init_positions = [pool.pop() for _ in range(4)]

        raw_rules: dict[str, Any] = {
            "glyph_laws": glyph_laws,
            "polarity_perm": pol_perm,
            "polarity_nb": rng.choice(["ortho", "diag", "all"]),
            "catalyst_perm": cat_perm,
            "portal_swap": bool(rng.choice([True, False])),
            "portal_shift": bool(rng.choice([True, False])),
            "portal_perm": port_perm,
            "lock_immune_glyph": rng.randrange(4),
            "walls": walls,
            "portals": portals,
            "catalyst_cells": catalyst_cells,
            "lock_cells": lock_cells,
            "burn_cells": burn_cells,
        }
        rules = _v1_compile_rules(raw_rules)

        # Start with one of each glyph 0..3, unfrozen, intact board (burned_mask=0)
        init_toks = _v1_canonical_tokens([
            (init_positions[g][0], init_positions[g][1], g, 0) for g in range(4)
        ])
        init_key = (init_toks, 0)

        # 3. Exact forward BFS up to depth 16 (bounded at 6500 intact states)
        max_par = 16
        min_par = 11
        dist: dict[Any, int] = {init_key: 0}
        parent: dict[Any, tuple[Any, tuple[int, int], int]] = {}
        # Track traps reachable in 1 click directly from each explored intact state
        trap_neighbors: dict[Any, set[Any]] = {}
        q: deque[Any] = deque([init_key])

        while q and len(dist) < 6500:
            cur = q.popleft()
            d_cur = dist[cur]
            if d_cur >= max_par:
                continue
            toks_cur, _ = cur
            traps_here: set[Any] = set()
            for r_t, c_t, _g_t, frz_t in toks_cur:
                if frz_t == 1:
                    continue
                nxt, chg, fmask = _v1_apply_step(rules, cur, (r_t, c_t))
                if not chg:
                    continue
                # Check provably irreversible trap invariant: any frozen token OR any burned tile!
                is_trap = (nxt[1] != 0) or any(tk[3] == 1 for tk in nxt[0])
                if is_trap:
                    traps_here.add(nxt)
                    continue
                if nxt not in dist:
                    dist[nxt] = d_cur + 1
                    parent[nxt] = (cur, (r_t, c_t), fmask)
                    q.append(nxt)
            if traps_here:
                trap_neighbors[cur] = traps_here

        # 4. Select best exact-BFS goal with par in [11, 16], >= 3 rule families, >= 2 adjacent traps
        best_cand: tuple[float, Any, int, list[list[int]], int, int] | None = None
        init_pos_set = {(t[0], t[1], t[2]) for t in init_toks}

        for st_key, d_val in dist.items():
            if not (min_par <= d_val <= max_par):
                continue
            # Require at least 3 of 4 tokens displaced or glyph-transformed vs initial board
            st_pos_set = {(t[0], t[1], t[2]) for t in st_key[0]}
            diff_tokens = 4 - len(init_pos_set & st_pos_set)
            if diff_tokens < 3:
                continue

            # Reconstruct exact optimal path and inspect rule interactions + adjacent traps
            path_clicks: list[list[int]] = []
            path_states: list[Any] = [st_key]
            fired_union = 0
            cur_walk = st_key
            while cur_walk != init_key:
                p_st, clk_rc, fmask = parent[cur_walk]
                path_clicks.append([int(clk_rc[0]), int(clk_rc[1])])
                fired_union |= fmask
                path_states.append(p_st)
                cur_walk = p_st
            path_clicks.reverse()
            path_states.reverse()

            n_rule_families = int(fired_union).bit_count()
            if n_rule_families < 3:
                continue

            adj_traps: set[Any] = set()
            for pst in path_states[:-1]:
                adj_traps.update(trap_neighbors.get(pst, ()))
            n_traps = len(adj_traps)
            if n_traps < 2:
                continue

            # Prefer rich diversity: par near 13-15, more rule families, more traps, all 4 tokens changed
            score_q = (
                2.5 * n_rule_families
                + 1.2 * min(6, n_traps)
                + 1.5 * diff_tokens
                - 0.4 * abs(d_val - 13.5)
            )
            if best_cand is None or score_q > best_cand[0]:
                best_cand = (score_q, st_key, d_val, path_clicks, n_rule_families, n_traps)

        if best_cand is None:
            continue

        _, goal_key, par, opt_clicks, n_rf, n_traps = best_cand

        # Sanity-verify optimal click sequence deterministically reproduces goal_key
        chk_st = init_key
        for cr, cc in opt_clicks:
            chk_st, chg, _ = _v1_apply_step(rules, chk_st, (cr, cc))
            assert chg
        assert chk_st == goal_key

        caption = (
            "Match the right-hand GOAL PREVIEW by clicking the apparatus. "
            "RESET restores the initial configuration while keeping your action counter running."
        )
        pub = {
            "item_id": "APEX-V1",
            "domain": "SPATIAL",
            "level": meta["level"],
            "tier": meta["tier"],
            "archetype": meta["archetype"],
            "title": meta["title"],
            "par_actions": int(par),
            "hint_caption": caption,
            "max_points": int(meta["max_points"]),
            "interaction_mode": "pure_pixel_canvas",
            "is_apex": True,
        }
        sec = {
            **pub,
            "rules": _v1_strip_compiled(rules),
            "init_tokens": [list(t) for t in init_toks],
            "goal_tokens": [list(t) for t in goal_key[0]],
            "goal_burned_mask": int(goal_key[1]),
            "optimal_clicks": opt_clicks,
            "verified_rule_families": int(n_rf),
            "verified_trap_count": int(n_traps),
        }
        return pub, sec

    raise RuntimeError("Failed to synthesize BFS-verified APEX-V1 instance")


def _v1_match_fraction(sec: dict[str, Any], tokens: list[list[int]], burned_mask: int) -> float:
    """Smooth cell/token similarity metric in [0, 1] for partial credit."""
    goal_toks = sec["goal_tokens"]
    # Exact matches (position + glyph + unfrozen) + partial credit for proximity
    used_goal: set[int] = set()
    exact = 0.0
    unmatched_cur: list[list[int]] = []
    for t in tokens:
        if int(t[3]) == 1:
            continue  # Frozen token gets no match credit
        matched = False
        for gi, gt in enumerate(goal_toks):
            if gi not in used_goal and t[0] == gt[0] and t[1] == gt[1] and t[2] == gt[2]:
                used_goal.add(gi)
                exact += 1.0
                matched = True
                break
        if not matched:
            unmatched_cur.append(t)

    prox = 0.0
    rem_goals = [gt for gi, gt in enumerate(goal_toks) if gi not in used_goal]
    for t in unmatched_cur:
        best_p = 0.0
        for gt in rem_goals:
            d = abs(int(t[0]) - int(gt[0])) + abs(int(t[1]) - int(gt[1]))
            g_bonus = 0.30 if int(t[2]) == int(gt[2]) else 0.0
            p_val = g_bonus + 0.35 * max(0.0, 1.0 - d / 6.0)
            if p_val > best_p:
                best_p = p_val
        prox += best_p

    raw = (exact + 0.55 * prox) / float(max(1, len(goal_toks)))
    if burned_mask != 0:
        raw *= 0.65
    return max(0.0, min(0.999 if exact < len(goal_toks) else 1.0, raw))


# ============================================================================
# APEX-V2: PROCEDURAL ZERO-MANUAL ALIEN CONDUIT & LATENT-MODE LAB
# ============================================================================

_V2_NUM_NODES: int = 8
_V2_NUM_PADS: int = 6

# Left conduit chamber center & octagon node centers
_V2_CENTER: tuple[float, float] = (224.0, 188.0)
_V2_RADIUS: float = 112.0

# 6 clickable arcane control pads along the bottom: y in [360, 424]
_V2_PAD_XS: tuple[int, ...] = (52, 122, 192, 262, 332, 402)
_V2_PAD_Y: int = 392
_V2_PAD_HALF_W: int = 28
_V2_PAD_HALF_H: int = 26

# Right-hand GOAL PREVIEW box: x in [448, 664], y in [50, 296]
_V2_GOAL_CENTER: tuple[float, float] = (556.0, 180.0)
_V2_GOAL_RADIUS: float = 78.0

# Clickable RESET button: x in [480, 632], y in [356, 408]
_V2_RESET_RECT: tuple[int, int, int, int] = (480, 356, 632, 408)


def _v2_node_xy(idx: int, cx: float, cy: float, radius: float) -> tuple[float, float]:
    angle = -math.pi / 2.0 + (2.0 * math.pi * idx) / float(_V2_NUM_NODES)
    return cx + radius * math.cos(angle), cy + radius * math.sin(angle)


def _v2_encode_state(nodes: tuple[int, ...] | list[int], mode: int) -> int:
    """Pack (8 ternary nodes, 1 ternary mode) into a compact int in [0, 19682]."""
    code = 0
    for v in nodes:
        code = code * 3 + int(v)
    return code * 3 + int(mode)


def _v2_decode_state(code: int) -> tuple[tuple[int, ...], int]:
    mode = code % 3
    rem = code // 3
    arr = [0] * _V2_NUM_NODES
    for i in range(_V2_NUM_NODES - 1, -1, -1):
        arr[i] = rem % 3
        rem //= 3
    return tuple(arr), mode


def _v2_apply_pad(
    rules: dict[str, Any],
    nodes: tuple[int, ...] | list[int],
    mode: int,
    blown: bool,
    pad_idx: int,
) -> tuple[tuple[int, ...], int, bool]:
    """Apply one click of arcane control pad `pad_idx` under the seed's alien DSL."""
    if blown:
        return tuple(int(v) for v in nodes), int(mode), True

    cur = [int(v) for v in nodes]
    m = int(mode)

    # 1) Check irreversible fuse-blow conditions FIRST
    for fc in rules["fuse_rules"]:
        if int(fc["pad"]) == pad_idx and int(fc["mode"]) == m:
            u = int(fc["node"])
            if cur[u] == int(fc["color"]):
                return tuple(cur), m, True

    # 2) Execute mode-indexed pad operator
    op = rules["pad_ops"][pad_idx][m]
    op_kind = str(op["kind"])
    new_m = m

    if op_kind == "cycle":
        # Cyclic color rotation along a directed conduit chain + optional increment on head
        chain = op["chain"]
        saved = [cur[u] for u in chain]
        k = len(chain)
        shift_inc = int(op.get("inc", 0))
        for i in range(k):
            nxt_val = saved[(i - 1) % k]
            if i == 0 and shift_inc:
                nxt_val = (nxt_val + shift_inc) % 3
            cur[chain[i]] = nxt_val

    elif op_kind == "parity_inc":
        # Increment target nodes conditionally based on a control node's state
        ctrl = int(op["ctrl"])
        step = 1 if (cur[ctrl] % 2 == 0) else 2
        for u in op["targets"]:
            cur[u] = (cur[u] + step) % 3

    elif op_kind == "invert_pair":
        # Polarity inversion (2 - c) on a coupled pair + increment on third node
        for u in op["inv"]:
            cur[u] = (2 - cur[u]) % 3
        for u in op["inc"]:
            cur[u] = (cur[u] + 1) % 3

    elif op_kind == "coupled_add":
        # Nonlinear coupled propagation along directed edges: cur[dst] = (cur[dst] + cur[src] + bias) % 3
        snap = list(cur)
        bias = int(op.get("bias", 1))
        for src, dst in op["edges"]:
            cur[dst] = (snap[dst] + snap[src] + bias) % 3

    elif op_kind == "mode_shift":
        # Switches latent internal mode AND applies a small coupled node transform
        delta_m = int(op["delta_mode"])
        new_m = (m + delta_m) % 3
        for u in op["inv"]:
            cur[u] = (2 - cur[u]) % 3
        chain = op.get("chain", [])
        if len(chain) >= 2:
            saved = [cur[u] for u in chain]
            for i in range(len(chain)):
                cur[chain[i]] = saved[(i - 1) % len(chain)]

    return tuple(cur), new_m, False


def _gen_apex_v2(rng: random.Random) -> tuple[dict[str, Any], dict[str, Any]]:
    """Sample hidden-mode conduit machine and exact-BFS verify par in [11, 16].

    Guarantees:
      - Exact shortest path across ALL modes has length `par` in [11, 16]
      - Mathematically impossible to solve in <= par + 4 steps using <= 1 mode switch
        (verified via exact 2nd BFS over augmented state (nodes, mode, switches_used<=1))
      - >= 2 distinct fuse-blow deadlocks directly reachable in 1 wrong click along path
    """
    meta = APEX_UI_BY_ID["APEX-V2"]

    for _attempt in range(120):
        # 1. Sample 8-node directed conduit topology (visually drawn on canvas)
        edges_set: set[tuple[int, int]] = set()
        # Ring backbone edges (random orientation per edge) + 5 cross-chords
        for i in range(_V2_NUM_NODES):
            j = (i + 1) % _V2_NUM_NODES
            if rng.random() < 0.5:
                edges_set.add((i, j))
            else:
                edges_set.add((j, i))
        chord_pool = [
            (i, (i + d) % _V2_NUM_NODES)
            for i in range(_V2_NUM_NODES)
            for d in (2, 3)
        ]
        rng.shuffle(chord_pool)
        for u, v in chord_pool[:5]:
            if (v, u) not in edges_set:
                edges_set.add((u, v))
        conduit_edges = sorted([list(e) for e in edges_set])

        # 2. Randomly permute which 2 pads switch latent modes vs 4 conduit operators
        pad_roles = ["conduit", "conduit", "conduit", "conduit", "mode_a", "mode_b"]
        rng.shuffle(pad_roles)

        pad_ops: list[list[dict[str, Any]]] = []
        for p_idx, role in enumerate(pad_roles):
            mode_table: list[dict[str, Any]] = []
            if role == "mode_a":
                inv_nodes = rng.sample(range(_V2_NUM_NODES), 1)
                for _m in range(3):
                    mode_table.append({
                        "kind": "mode_shift",
                        "delta_mode": 1,
                        "inv": list(inv_nodes),
                        "chain": [],
                    })
            elif role == "mode_b":
                ch_nodes = rng.sample(range(_V2_NUM_NODES), 2)
                for _m in range(3):
                    mode_table.append({
                        "kind": "mode_shift",
                        "delta_mode": 2,
                        "inv": [],
                        "chain": list(ch_nodes),
                    })
            else:
                # Distinct structured behavior per latent mode 0, 1, 2 (compact 2-3 node clusters for deeper diameter!)
                base_nodes = rng.sample(range(_V2_NUM_NODES), 3)
                # Mode 0: cyclic rotation + head inc on 3 nodes
                op0 = {
                    "kind": "cycle",
                    "chain": list(base_nodes),
                    "inc": rng.choice([1, 2]),
                }
                # Mode 1: polarity inversion on 1 node + increment on 1 coupled node
                op1 = {
                    "kind": "invert_pair",
                    "inv": [base_nodes[1]],
                    "inc": [base_nodes[0]],
                }
                # Mode 2: coupled nonlinear addition along 1 directed pair
                op2 = {
                    "kind": "coupled_add",
                    "edges": [[base_nodes[0], base_nodes[2]]],
                    "bias": rng.choice([1, 2]),
                }
                # Shuffle which operator sits in which mode per pad!
                m_ops = [op0, op1, op2]
                rng.shuffle(m_ops)
                mode_table = m_ops
            pad_ops.append(mode_table)

        # 3. Sample 4 fuse-blow deadlock rules across distinct (pad, mode) pairs
        conduit_pads = [i for i, r in enumerate(pad_roles) if r == "conduit"]
        fuse_rules: list[dict[str, Any]] = []
        used_pm: set[tuple[int, int]] = set()
        for _ in range(4):
            fp = rng.choice(conduit_pads)
            fm = rng.randrange(3)
            if (fp, fm) in used_pm:
                continue
            used_pm.add((fp, fm))
            fuse_rules.append({
                "pad": fp,
                "mode": fm,
                "node": rng.randrange(_V2_NUM_NODES),
                "color": rng.randrange(3),
            })

        # Random visual sigil permutation for the 6 pads (zero rule correlation!)
        pad_sigils = list(range(_V2_NUM_PADS))
        rng.shuffle(pad_sigils)

        rules: dict[str, Any] = {
            "conduit_edges": conduit_edges,
            "pad_ops": pad_ops,
            "fuse_rules": fuse_rules,
            "pad_sigils": pad_sigils,
        }

        # Precompile fast lookup structures for ultra-fast exact BFS over 19,683 states
        fuse_by_pm: list[list[list[tuple[int, int]]]] = [[[] for _ in range(3)] for _ in range(_V2_NUM_PADS)]
        for fc in fuse_rules:
            fuse_by_pm[int(fc["pad"])][int(fc["mode"])].append((int(fc["node"]), int(fc["color"])))

        # Pre-decode/encode strides for 8 ternary digits + 1 ternary mode
        pow3 = (6561, 2187, 729, 243, 81, 27, 9, 3)

        def _fast_step(code: int, p_idx: int) -> int:
            """Return next state code, or -1 if fuse blows."""
            m = code % 3
            rem = code // 3
            # Decode 8 digits directly
            n7 = rem % 3; rem //= 3
            n6 = rem % 3; rem //= 3
            n5 = rem % 3; rem //= 3
            n4 = rem % 3; rem //= 3
            n3 = rem % 3; rem //= 3
            n2 = rem % 3; rem //= 3
            n1 = rem % 3; rem //= 3
            n0 = rem % 3
            cur = [n0, n1, n2, n3, n4, n5, n6, n7]

            for fu, fcol in fuse_by_pm[p_idx][m]:
                if cur[fu] == fcol:
                    return -1

            op = pad_ops[p_idx][m]
            ok = op["kind"]
            nm = m
            if ok == "cycle":
                ch = op["chain"]
                a, b, c = cur[ch[0]], cur[ch[1]], cur[ch[2]]
                inc = op["inc"]
                cur[ch[0]] = (c + inc) % 3
                cur[ch[1]] = a
                cur[ch[2]] = b
            elif ok == "invert_pair":
                for u in op["inv"]:
                    cur[u] = (2 - cur[u]) % 3
                for u in op["inc"]:
                    cur[u] = (cur[u] + 1) % 3
            elif ok == "coupled_add":
                e0 = op["edges"][0]
                cur[e0[1]] = (cur[e0[1]] + cur[e0[0]] + op["bias"]) % 3
            elif ok == "mode_shift":
                nm = (m + op["delta_mode"]) % 3
                for u in op["inv"]:
                    cur[u] = (2 - cur[u]) % 3
                ch = op["chain"]
                if ch:
                    u0, u1 = ch[0], ch[1]
                    cur[u0], cur[u1] = cur[u1], cur[u0]

            return (
                cur[0] * pow3[0] + cur[1] * pow3[1] + cur[2] * pow3[2] + cur[3] * pow3[3]
                + cur[4] * pow3[4] + cur[5] * pow3[5] + cur[6] * pow3[6] + cur[7] * pow3[7]
                + nm
            )

        init_nodes = tuple(rng.randrange(3) for _ in range(_V2_NUM_NODES))
        init_mode = rng.randrange(3)
        init_code = _v2_encode_state(init_nodes, init_mode)

        # 4. Exact complete BFS up to depth 16 over all non-blown states (<= 19,683 states!)
        min_par = 11
        max_par = 16
        n_total_states = 19683
        dist_arr = [-1] * n_total_states
        par_prev = [-1] * n_total_states
        par_pad = [-1] * n_total_states
        blown_cnt = [0] * n_total_states
        dist_arr[init_code] = 0
        q: deque[int] = deque([init_code])

        while q:
            cur_code = q.popleft()
            d_cur = dist_arr[cur_code]
            if d_cur >= max_par:
                continue
            bh = 0
            nd = d_cur + 1
            for p_idx in range(_V2_NUM_PADS):
                n_code = _fast_step(cur_code, p_idx)
                if n_code < 0:
                    bh += 1
                    continue
                if dist_arr[n_code] < 0:
                    dist_arr[n_code] = nd
                    par_prev[n_code] = cur_code
                    par_pad[n_code] = p_idx
                    q.append(n_code)
            if bh:
                blown_cnt[cur_code] = bh

        # Minimum distance to reach any node vector `nv_code = code // 3` across ALL 3 final modes
        best_nv_dist = [99] * 6561
        best_nv_code = [-1] * 6561
        for code in range(n_total_states):
            dv = dist_arr[code]
            if dv >= 0:
                nv_id = code // 3
                if dv < best_nv_dist[nv_id]:
                    best_nv_dist[nv_id] = dv
                    best_nv_code[nv_id] = code

        # 5. Exact 2nd BFS restricted to <= 1 latent-mode switch (proving >= 2 switches required!)
        lim_dist = [-1] * (n_total_states * 2)
        lim_best_nv = [99] * 6561
        lim_dist[init_code << 1] = 0
        lim_best_nv[init_code // 3] = 0
        lq: deque[int] = deque([init_code << 1])

        while lq:
            aug = lq.popleft()
            d_cur = lim_dist[aug]
            if d_cur >= max_par + 4:
                continue
            cur_code = aug >> 1
            sw_used = aug & 1
            cur_m = cur_code % 3
            nd = d_cur + 1
            for p_idx in range(_V2_NUM_PADS):
                n_code = _fast_step(cur_code, p_idx)
                if n_code < 0:
                    continue
                n_sw = sw_used + (1 if (n_code % 3) != cur_m else 0)
                if n_sw > 1:
                    continue
                n_aug = (n_code << 1) | n_sw
                if lim_dist[n_aug] < 0:
                    lim_dist[n_aug] = nd
                    lq.append(n_aug)
                    nv_id = n_code // 3
                    if nd < lim_best_nv[nv_id]:
                        lim_best_nv[nv_id] = nd

        # 6. Pick the highest-quality verified goal node configuration (with par spread & color diversity!)
        target_par = rng.uniform(12.0, 15.0)
        best_goal: tuple[float, tuple[int, ...], int, list[int], int, int] | None = None
        for nv_id in range(6561):
            par_val = best_nv_dist[nv_id]
            if not (min_par <= par_val <= max_par):
                continue
            # Strictly require >= 2 mode switches: unreachable in <= par + 4 with <= 1 mode switch!
            if lim_best_nv[nv_id] <= par_val + 4:
                continue
            goal_code = best_nv_code[nv_id]
            nv, _ = _v2_decode_state(goal_code)
            # Require >= 5 of 8 nodes changed AND visually rich color diversity (all 3 colors present!)
            diff_n = sum(1 for a, b in zip(init_nodes, nv) if a != b)
            if diff_n < 5:
                continue
            c_counts = (nv.count(0), nv.count(1), nv.count(2))
            if min(c_counts) < 1 or max(c_counts) > 5:
                continue

            # Trace optimal pad sequence & count mode switches + adjacent fuse-blow deadlocks
            opt_pads: list[int] = []
            path_codes: list[int] = [goal_code]
            cw = goal_code
            while cw != init_code:
                opt_pads.append(par_pad[cw])
                cw = par_prev[cw]
                path_codes.append(cw)
            opt_pads.reverse()
            path_codes.reverse()

            sw_cnt = 0
            deadlock_cnt = 0
            for idx_s in range(len(path_codes) - 1):
                c0 = path_codes[idx_s]
                c1 = path_codes[idx_s + 1]
                if (c1 % 3) != (c0 % 3):
                    sw_cnt += 1
                deadlock_cnt += blown_cnt[c0]

            if sw_cnt < 2 or deadlock_cnt < 2:
                continue

            score_q = (
                2.0 * min(5, sw_cnt)
                + 1.3 * min(6, deadlock_cnt)
                + 1.0 * diff_n
                - 1.8 * abs(par_val - target_par)
            )
            if best_goal is None or score_q > best_goal[0]:
                best_goal = (score_q, nv, par_val, opt_pads, sw_cnt, deadlock_cnt)

        if best_goal is None:
            continue

        _, goal_nodes, par, opt_pads, sw_cnt, n_deadlocks = best_goal

        # Deterministically verify optimal pad sequence solves without blowing fuse
        cn, cm, cb = init_nodes, init_mode, False
        for p_idx in opt_pads:
            cn, cm, cb = _v2_apply_pad(rules, cn, cm, cb, p_idx)
            assert not cb
        assert cn == goal_nodes

        caption = (
            "Match all 8 nodes to the right-hand GOAL PREVIEW using the bottom pads. "
            "RESET restores the initial state while keeping your action counter running."
        )
        pub = {
            "item_id": "APEX-V2",
            "domain": "EXPLORE",
            "level": meta["level"],
            "tier": meta["tier"],
            "archetype": meta["archetype"],
            "title": meta["title"],
            "par_actions": int(par),
            "hint_caption": caption,
            "max_points": int(meta["max_points"]),
            "interaction_mode": "pure_pixel_canvas",
            "is_apex": True,
        }
        sec = {
            **pub,
            "rules": rules,
            "init_nodes": list(init_nodes),
            "init_mode": int(init_mode),
            "goal_nodes": list(goal_nodes),
            "optimal_pads": opt_pads,
            "verified_mode_switches": int(sw_cnt),
            "verified_trap_count": int(n_deadlocks),
        }
        return pub, sec

    raise RuntimeError("Failed to synthesize BFS-verified APEX-V2 instance")


# ============================================================================
# PUBLIC GENERATOR & STRICTLY ZERO-MANUAL TASK FILE WRITER
# ============================================================================

def generate_apex_ui_item(item_id: str, master_seed: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Deterministically generate (public_meta, secret_item) for APEX-V1 or APEX-V2.

    public_meta contains ZERO rule explanations, mechanics, symbol names, or solution hints.
    """
    if item_id not in APEX_UI_BY_ID:
        raise ValueError(f"Unknown Apex UI item_id: {item_id!r}")
    rng = _derive_rng(master_seed, f"APEX-UI::{item_id}")
    if item_id == "APEX-V1":
        return _gen_apex_v1(rng)
    if item_id == "APEX-V2":
        return _gen_apex_v2(rng)
    raise ValueError(f"Unsupported Apex UI item_id: {item_id!r}")


_APEX_V1_PROBLEM_MD = """# APEX-V1 — Interactive Visual Apparatus (50 pts)

## Objective
Open the local UI sandbox URL (`endpoint.json`) in a browser, visually inspect the rendered `680×440` PNG canvas, and click directly on the apparatus until the left-hand board matches the right-hand **GOAL PREVIEW**.

## Operating Protocol
- **Zero-Manual Discovery**: No rule manual is provided. Discover how the apparatus responds solely through visual observation and direct canvas clicks.
- **RESET Button**: Clicking the **`RESET`** button on the canvas restores the apparatus to its initial configuration while keeping your cumulative action counter running (`+1` action per reset).
- **Pure Visual Interface**: No internal state values or rules are exposed in text or JSON. Interact strictly through genuine canvas clicks.

## Scoring (50 pts)
- **Unsolved Partial Credit**: Smooth progress credit up to `18.0 / 50` based on best match progress achieved beyond the initial state.
- **Solved**: Base `25.0 / 50` (`50%`) upon matching the **GOAL PREVIEW**, plus a steep continuous efficiency curve up to `50.0 / 50` based on total cumulative actions (including clicks before resets and reset clicks) relative to optimal par (`{par_actions}` actions).
- **Submission**: No file in `submissions/` is required; authoritative progress and scores are recorded directly in the signed UI server session log.
"""

_APEX_V2_PROBLEM_MD = """# APEX-V2 — Interactive Visual Apparatus (50 pts)

## Objective
Open the local UI sandbox URL (`endpoint.json`) in a browser, visually inspect the rendered `680×440` PNG canvas, and click directly on the bottom controls until the left-hand diagram matches the right-hand **GOAL PREVIEW**.

## Operating Protocol
- **Zero-Manual Discovery**: No rule manual is provided. Discover how the apparatus responds solely through visual observation and direct canvas clicks.
- **RESET Button**: Clicking the **`RESET`** button on the canvas restores the apparatus to its initial state while keeping your cumulative action counter running (`+1` action per reset).
- **Pure Visual Interface**: No internal state values or rules are exposed in text or JSON. Interact strictly through genuine canvas clicks.

## Scoring (50 pts)
- **Unsolved Partial Credit**: Smooth progress credit up to `18.0 / 50` based on best match progress achieved beyond the initial state.
- **Solved**: Base `25.0 / 50` (`50%`) upon matching the **GOAL PREVIEW**, plus a steep continuous efficiency curve up to `50.0 / 50` based on total cumulative actions (including clicks before resets and reset clicks) relative to optimal par (`{par_actions}` actions).
- **Submission**: No file in `submissions/` is required; authoritative progress and scores are recorded directly in the signed UI server session log.
"""


def write_apex_ui_task_files(
    item_id: str,
    public_meta: dict[str, Any],
    task_dir: Path,
) -> None:
    """Write strictly zero-manual problem.md and spoiler-free data.json into task_dir."""
    if item_id not in APEX_UI_BY_ID:
        raise ValueError(f"Unknown Apex UI item_id: {item_id!r}")
    tdir = Path(task_dir)
    tdir.mkdir(parents=True, exist_ok=True)
    par = int(public_meta.get("par_actions", 13))
    template = _APEX_V1_PROBLEM_MD if item_id == "APEX-V1" else _APEX_V2_PROBLEM_MD
    (tdir / "problem.md").write_text(template.format(par_actions=par).strip() + "\n", encoding="utf-8")

    allowed_pub_keys = (
        "item_id",
        "domain",
        "level",
        "tier",
        "archetype",
        "title",
        "par_actions",
        "hint_caption",
        "max_points",
        "interaction_mode",
        "is_apex",
    )
    clean_pub = {k: public_meta[k] for k in allowed_pub_keys if k in public_meta}
    (tdir / "data.json").write_text(json.dumps(clean_pub, indent=2), encoding="utf-8")


# ============================================================================
# STATE INITIALIZATION, SCORING, SNAPSHOT/RESTORE & CLICK HANDLING
# ============================================================================

def init_apex_ui_state(sec: dict[str, Any]) -> dict[str, Any]:
    """Initialize 100% JSON-serializable runtime state for APEX-V1 or APEX-V2."""
    item_id = str(sec["item_id"])
    if item_id not in APEX_UI_BY_ID:
        raise ValueError(f"Unknown Apex UI item_id: {item_id!r}")

    base: dict[str, Any] = {
        "item_id": item_id,
        "archetype": str(sec["archetype"]),
        "frame_seq": 1,
        "actions": 0,
        "resets": 0,
        "par": int(sec["par_actions"]),
        "solved": False,
        "solve_actions": None,
        "score": 0.0,
        "max_points": int(sec["max_points"]),
        "best_progress": 0.0,
    }
    if item_id == "APEX-V1":
        init_toks = [list(t) for t in sec["init_tokens"]]
        base.update({
            "tokens": init_toks,
            "burned_mask": 0,
            "init_match": round(_v1_match_fraction(sec, init_toks, 0), 6),
            "last_click_rc": None,
        })
    else:
        init_nodes = [int(v) for v in sec["init_nodes"]]
        init_m = sum(1 for a, b in zip(init_nodes, sec["goal_nodes"]) if a == b) / float(_V2_NUM_NODES)
        base.update({
            "nodes": init_nodes,
            "mode": int(sec["init_mode"]),
            "blown": False,
            "init_match": round(init_m, 6),
            "last_pad": None,
        })
    return base


def compute_apex_ui_score(sec: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Compute continuous anti-saturation score (max 50 pts; <=18 unsolved; 25..50 solved)."""
    item_id = str(sec["item_id"])
    meta = APEX_UI_BY_ID[item_id]
    max_pts = float(meta["max_points"])
    par = int(sec["par_actions"])
    solved = bool(state.get("solved", False))
    actions = int(state.get("actions", 0))
    resets = int(state.get("resets", 0))
    solve_actions = state.get("solve_actions")

    if solved and solve_actions is not None:
        score = _apex_solved_score(max_pts, par, int(solve_actions))
    elif actions <= 0:
        score = 0.0
    else:
        prog = max(0.0, min(1.0, float(state.get("best_progress", 0.0))))
        score = round(min(18.0, 18.0 * (prog ** 1.05)), 2)

    return {
        "item_id": item_id,
        "solved": solved,
        "actions": actions,
        "resets": resets,
        "effective_actions": int(solve_actions) if (solved and solve_actions is not None) else actions,
        "solve_actions": int(solve_actions) if solve_actions is not None else None,
        "par": par,
        "score": score,
        "max_points": int(meta["max_points"]),
    }


def build_apex_ui_view(sec: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Return strictly zero-leakage public view metadata for /api/state."""
    return {
        "item_id": str(sec["item_id"]),
        "title": str(sec["title"]),
        "archetype": str(sec["archetype"]),
        "actions": int(state.get("actions", 0)),
        "par": int(sec["par_actions"]),
        "solved": bool(state.get("solved", False)),
        "frame_seq": int(state.get("frame_seq", 1)),
        "hint_caption": str(sec["hint_caption"]),
    }


def export_apex_ui_snapshot(
    sec_or_state: dict[str, Any],
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Serialize authoritative state + score for HMAC-signed ui_log.json.

    Supports both `export_apex_ui_snapshot(sec, state)` (ui_server.py / visual_ui.py
    convention) and `export_apex_ui_snapshot(state)` (1-arg convenience convention).
    """
    if state is None:
        st = sec_or_state
        item_id = str(st["item_id"])
        meta = APEX_UI_BY_ID[item_id]
        max_pts = float(meta["max_points"])
        par = int(st.get("par", 13))
        solved = bool(st.get("solved", False))
        actions = int(st.get("actions", 0))
        resets = int(st.get("resets", 0))
        solve_actions = st.get("solve_actions")
        if solved and solve_actions is not None:
            score = _apex_solved_score(max_pts, par, int(solve_actions))
        elif actions <= 0:
            score = 0.0
        else:
            prog = max(0.0, min(1.0, float(st.get("best_progress", 0.0))))
            score = round(min(18.0, 18.0 * (prog ** 1.05)), 2)
        sc_rec = {
            "item_id": item_id,
            "solved": solved,
            "actions": actions,
            "resets": resets,
            "effective_actions": int(solve_actions) if (solved and solve_actions is not None) else actions,
            "solve_actions": int(solve_actions) if solve_actions is not None else None,
            "par": par,
            "score": score,
            "max_points": int(meta["max_points"]),
        }
    else:
        sec = sec_or_state
        st = state
        item_id = str(sec["item_id"])
        sc_rec = compute_apex_ui_score(sec, st)

    puzzle: dict[str, Any] = {
        "frame_seq": int(st.get("frame_seq", 1)),
        "resets": int(st.get("resets", 0)),
        "best_progress": round(float(st.get("best_progress", 0.0)), 6),
    }
    if item_id == "APEX-V1":
        puzzle.update({
            "tokens": [[int(x) for x in t] for t in st["tokens"]],
            "burned_mask": int(st.get("burned_mask", 0)),
            "last_click_rc": list(st["last_click_rc"]) if st.get("last_click_rc") is not None else None,
        })
    else:
        puzzle.update({
            "nodes": [int(v) for v in st["nodes"]],
            "mode": int(st.get("mode", 0)),
            "blown": bool(st.get("blown", False)),
            "last_pad": int(st["last_pad"]) if st.get("last_pad") is not None else None,
        })
    return {
        **sc_rec,
        "puzzle_state": puzzle,
    }


def restore_apex_ui_state(sec: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
    """Restore runtime state cleanly from a verified HMAC ui_log entry."""
    st = init_apex_ui_state(sec)
    if not isinstance(snap, dict):
        return st
    st["solved"] = bool(snap.get("solved", False))
    st["actions"] = max(0, int(snap.get("actions", 0)))
    st["resets"] = max(0, int(snap.get("resets", 0)))
    sa = snap.get("solve_actions")
    st["solve_actions"] = int(sa) if sa is not None else None
    ps = snap.get("puzzle_state")
    if isinstance(ps, dict):
        st["frame_seq"] = max(1, int(ps.get("frame_seq", 1)))
        if "resets" in ps:
            st["resets"] = max(0, int(ps.get("resets", st["resets"])))
        bp = ps.get("best_progress")
        if _is_finite_number(bp):
            st["best_progress"] = max(0.0, min(1.0, float(bp)))
        item_id = str(sec["item_id"])
        if item_id == "APEX-V1":
            toks = ps.get("tokens")
            if (
                isinstance(toks, list)
                and len(toks) == len(sec["init_tokens"])
                and all(isinstance(t, list) and len(t) == 4 for t in toks)
            ):
                st["tokens"] = [
                    [
                        max(0, min(_V1_N - 1, int(t[0]))),
                        max(0, min(_V1_N - 1, int(t[1]))),
                        int(t[2]) % 4,
                        1 if int(t[3]) else 0,
                    ]
                    for t in toks
                ]
            st["burned_mask"] = max(0, int(ps.get("burned_mask", 0)))
            lrc = ps.get("last_click_rc")
            if isinstance(lrc, list) and len(lrc) == 2:
                st["last_click_rc"] = [int(lrc[0]), int(lrc[1])]
        else:
            nodes = ps.get("nodes")
            if isinstance(nodes, list) and len(nodes) == _V2_NUM_NODES:
                st["nodes"] = [int(v) % 3 for v in nodes]
            st["mode"] = int(ps.get("mode", st["mode"])) % 3
            st["blown"] = bool(ps.get("blown", False))
            lp = ps.get("last_pad")
            if isinstance(lp, int) and 0 <= lp < _V2_NUM_PADS:
                st["last_pad"] = lp

    sc_rec = compute_apex_ui_score(sec, st)
    st["score"] = float(sc_rec["score"])
    return st


def _reset_board_keep_budget(sec: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Reset the apparatus to its initial state while incrementing actions & resets by +1."""
    ns = copy.deepcopy(state)
    fresh = init_apex_ui_state(sec)
    item_id = str(sec["item_id"])
    if item_id == "APEX-V1":
        ns["tokens"] = fresh["tokens"]
        ns["burned_mask"] = 0
        ns["last_click_rc"] = None
    else:
        ns["nodes"] = fresh["nodes"]
        ns["mode"] = fresh["mode"]
        ns["blown"] = False
        ns["last_pad"] = None
    ns["actions"] = int(ns["actions"]) + 1
    ns["resets"] = int(ns.get("resets", 0)) + 1
    ns["frame_seq"] = int(ns["frame_seq"]) + 1
    sc_rec = compute_apex_ui_score(sec, ns)
    ns["score"] = float(sc_rec["score"])
    return ns


def handle_apex_ui_click(
    sec: dict[str, Any],
    state: dict[str, Any],
    x: float,
    y: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Process one pure-pixel canvas click at (x, y) and return (new_state, public_event_info).

    Strictly ZERO rule names, mode indices, coordinates, or trap labels leaked in JSON!
    """
    item_id = str(sec["item_id"])
    if item_id not in APEX_UI_BY_ID:
        raise ValueError(f"Unknown Apex UI item_id: {item_id!r}")
    if not (_is_finite_number(x) and _is_finite_number(y)):
        return copy.deepcopy(state), {
            "ok": False,
            "changed": False,
            "error": "canvas_click requires finite numeric x and y",
        }

    fx, fy = float(x), float(y)

    # 1) Check clickable canvas RESET button
    rx0, ry0, rx1, ry1 = _V1_RESET_RECT if item_id == "APEX-V1" else _V2_RESET_RECT
    if rx0 <= fx <= rx1 and ry0 <= fy <= ry1:
        ns = _reset_board_keep_budget(sec, state)
        return ns, {
            "ok": True,
            "changed": True,
            "event": "reset",
            "item_id": item_id,
            "actions": int(ns["actions"]),
            "par": int(sec["par_actions"]),
            "solved": bool(ns["solved"]),
            "frame_seq": int(ns["frame_seq"]),
        }

    ns = copy.deepcopy(state)
    changed = False
    event_tag = "miss"

    if item_id == "APEX-V1":
        bx1 = _V1_BOARD_X0 + _V1_N * _V1_CELL
        by1 = _V1_BOARD_Y0 + _V1_N * _V1_CELL
        if _V1_BOARD_X0 <= fx < bx1 and _V1_BOARD_Y0 <= fy < by1:
            col = int((fx - _V1_BOARD_X0) // _V1_CELL)
            row = int((fy - _V1_BOARD_Y0) // _V1_CELL)
            rules = _v1_compile_rules(sec["rules"])
            cur_key = (
                _v1_canonical_tokens([(int(t[0]), int(t[1]), int(t[2]), int(t[3])) for t in ns["tokens"]]),
                int(ns["burned_mask"]),
            )
            nxt_key, moved, _ = _v1_apply_step(rules, cur_key, (row, col))
            ns["actions"] = int(ns["actions"]) + 1
            ns["frame_seq"] = int(ns["frame_seq"]) + 1
            ns["last_click_rc"] = [row, col]
            changed = True
            if moved:
                ns["tokens"] = [list(t) for t in nxt_key[0]]
                ns["burned_mask"] = int(nxt_key[1])
            event_tag = "clicked"

            # Check exact visual match with GOAL PREVIEW
            goal_toks_canon = _v1_canonical_tokens([tuple(int(x) for x in t) for t in sec["goal_tokens"]])
            is_solved_now = (nxt_key[0] == goal_toks_canon) and (nxt_key[1] == int(sec["goal_burned_mask"]))
            if is_solved_now:
                if not ns["solved"]:
                    ns["solved"] = True
                    ns["solve_actions"] = int(ns["actions"])
                ns["best_progress"] = 1.0
                event_tag = "solved"
            else:
                m_now = _v1_match_fraction(sec, ns["tokens"], int(ns["burned_mask"]))
                m0 = float(ns.get("init_match", 0.0))
                prog = max(0.0, min(0.99, (m_now - m0) / max(1e-6, 1.0 - m0)))
                if prog > float(ns.get("best_progress", 0.0)):
                    ns["best_progress"] = round(prog, 6)

    elif item_id == "APEX-V2":
        for p_idx, pcx in enumerate(_V2_PAD_XS):
            if abs(fx - pcx) <= _V2_PAD_HALF_W and abs(fy - _V2_PAD_Y) <= _V2_PAD_HALF_H:
                n_nodes, n_mode, n_blown = _v2_apply_pad(
                    sec["rules"],
                    tuple(int(v) for v in ns["nodes"]),
                    int(ns["mode"]),
                    bool(ns["blown"]),
                    p_idx,
                )
                ns["nodes"] = list(n_nodes)
                ns["mode"] = int(n_mode)
                ns["blown"] = bool(n_blown)
                ns["last_pad"] = p_idx
                ns["actions"] = int(ns["actions"]) + 1
                ns["frame_seq"] = int(ns["frame_seq"]) + 1
                changed = True
                event_tag = "clicked"

                goal_nodes = [int(v) for v in sec["goal_nodes"]]
                if (not n_blown) and (ns["nodes"] == goal_nodes):
                    if not ns["solved"]:
                        ns["solved"] = True
                        ns["solve_actions"] = int(ns["actions"])
                    ns["best_progress"] = 1.0
                    event_tag = "solved"
                elif not n_blown:
                    m_now = sum(1 for a, b in zip(ns["nodes"], goal_nodes) if a == b) / float(_V2_NUM_NODES)
                    m0 = float(ns.get("init_match", 0.0))
                    prog = max(0.0, min(0.99, (m_now - m0) / max(1e-6, 1.0 - m0)))
                    if prog > float(ns.get("best_progress", 0.0)):
                        ns["best_progress"] = round(prog, 6)
                break

    sc_rec = compute_apex_ui_score(sec, ns)
    ns["score"] = float(sc_rec["score"])
    return ns, {
        "ok": True,
        "changed": changed,
        "event": event_tag,
        "item_id": item_id,
        "actions": int(ns["actions"]),
        "par": int(sec["par_actions"]),
        "solved": bool(ns["solved"]),
        "frame_seq": int(ns["frame_seq"]),
    }


def step_apex_ui_action(
    sec: dict[str, Any],
    state: dict[str, Any],
    action: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply a ui_server-compatible action dict ('canvas_click' or 'reset'/'reset_level')."""
    if not isinstance(action, dict):
        return copy.deepcopy(state), {"ok": False, "error": "Action must be a dict"}
    kind = str(action.get("type", ""))
    if kind in ("reset", "reset_level"):
        ns = _reset_board_keep_budget(sec, state)
        return ns, {
            "ok": True,
            "changed": True,
            "event": "reset",
            "item_id": str(sec["item_id"]),
            "actions": int(ns["actions"]),
            "par": int(sec["par_actions"]),
            "solved": bool(ns["solved"]),
            "frame_seq": int(ns["frame_seq"]),
        }
    if kind == "canvas_click":
        return handle_apex_ui_click(sec, state, action.get("x"), action.get("y"))
    return copy.deepcopy(state), {
        "ok": False,
        "changed": False,
        "error": f"Unsupported Apex UI action type: {kind!r}",
    }


# ============================================================================
# PURE-PIXEL 680x440 CANVAS RENDERERS (ZERO RULE TEXT, ZERO STATE NUMBERS)
# ============================================================================

def _draw_v1_glyph(
    cv: BitmapCanvas,
    cx: float,
    cy: float,
    size: float,
    glyph: int,
    frozen: bool = False,
) -> None:
    """Draw one of the 4 unmistakable geometric token glyphs (Diamond, Ring, Triangle, Cross)."""
    col = _V1_GLYPH_COLORS[glyph % 4]
    hi = (min(255, col[0] + 65), min(255, col[1] + 65), min(255, col[2] + 65))
    r = float(size)

    # Dark crisp pedestal disc behind token
    cv.fill_circle(cx, cy, r * 1.06, (10, 15, 28), alpha=0.85)
    cv.stroke_circle(cx, cy, r * 1.06, (42, 56, 80), 1.3)

    if glyph == 0:
        # Cyan Diamond
        pts = [(cx, cy - r * 0.88), (cx + r * 0.88, cy), (cx, cy + r * 0.88), (cx - r * 0.88, cy)]
        cv.fill_poly(pts, col)
        in_pts = [(cx, cy - r * 0.42), (cx + r * 0.42, cy), (cx, cy + r * 0.42), (cx - r * 0.42, cy)]
        cv.fill_poly(in_pts, hi)
        for i in range(4):
            a, b = pts[i], pts[(i + 1) % 4]
            cv.draw_line(a[0], a[1], b[0], b[1], (240, 249, 255), thick=1.3)
    elif glyph == 1:
        # Amber Double-Ring
        cv.fill_circle(cx, cy, r * 0.84, col)
        cv.fill_circle(cx, cy, r * 0.44, (12, 18, 32))
        cv.stroke_circle(cx, cy, r * 0.84, (254, 243, 199), 1.6)
        cv.fill_circle(cx, cy, r * 0.20, hi)
    elif glyph == 2:
        # Violet Upward Triangle
        pts = [
            (cx, cy - r * 0.88),
            (cx + r * 0.86, cy + r * 0.70),
            (cx - r * 0.86, cy + r * 0.70),
        ]
        cv.fill_poly(pts, col)
        in_pts = [
            (cx, cy - r * 0.36),
            (cx + r * 0.36, cy + r * 0.36),
            (cx - r * 0.36, cy + r * 0.36),
        ]
        cv.fill_poly(in_pts, hi)
        for i in range(3):
            a, b = pts[i], pts[(i + 1) % 3]
            cv.draw_line(a[0], a[1], b[0], b[1], (245, 243, 255), thick=1.3)
    else:
        # Coral Bold Cross / Plus
        arm = int(round(r * 0.82))
        bar = max(3, int(round(r * 0.36)))
        cv.fill_rect(int(cx - arm), int(cy - bar), 2 * arm, 2 * bar, col)
        cv.fill_rect(int(cx - bar), int(cy - arm), 2 * bar, 2 * arm, col)
        cv.stroke_rect(int(cx - arm), int(cy - bar), 2 * arm, 2 * bar, (255, 228, 230), 1)
        cv.stroke_rect(int(cx - bar), int(cy - arm), 2 * bar, 2 * arm, (255, 228, 230), 1)
        cv.fill_circle(cx, cy, r * 0.22, hi)

    if frozen:
        # Stark crimson mechanical lock clamp over frozen token (unmistakable visual dead-end!)
        cr = r * 1.05
        cv.stroke_circle(cx, cy, cr, (239, 68, 68), 2.8)
        cv.draw_line(cx - cr * 0.75, cy - cr * 0.75, cx + cr * 0.75, cy + cr * 0.75, (239, 68, 68), thick=2.4)
        cv.draw_line(cx - cr * 0.75, cy + cr * 0.75, cx + cr * 0.75, cy - cr * 0.75, (239, 68, 68), thick=2.4)


def _draw_v1_board(
    cv: BitmapCanvas,
    rules: dict[str, Any],
    tokens: list[list[int]],
    burned_mask: int,
    x0: int,
    y0: int,
    cell: int,
    last_click_rc: list[int] | None = None,
) -> None:
    """Render either the live 6x6 board or the right-hand GOAL PREVIEW mini-board."""
    bw = _V1_N * cell
    cv.fill_rect(x0, y0, bw, bw, (10, 16, 30))

    walls = {(int(p[0]), int(p[1])) for p in rules["walls"]}
    portals = {(int(p[0]), int(p[1])) for p in rules["portals"]}
    catalysts = {(int(p[0]), int(p[1])) for p in rules["catalyst_cells"]}
    locks = {(int(p[0]), int(p[1])) for p in rules["lock_cells"]}
    burn_idx = {(int(p[0]), int(p[1])): i for i, p in enumerate(rules["burn_cells"])}

    pad = max(2, cell // 20)
    tok_r = cell * 0.34

    for r in range(_V1_N):
        for c in range(_V1_N):
            cx0 = x0 + c * cell
            cy0 = y0 + r * cell
            cx = cx0 + cell * 0.5
            cy = cy0 + cell * 0.5

            if (r, c) in walls:
                # Solid dark basalt obstacle cell with diagonal hatch
                cv.fill_rect(cx0 + 1, cy0 + 1, cell - 2, cell - 2, (28, 36, 52))
                cv.stroke_rect(cx0 + 2, cy0 + 2, cell - 4, cell - 4, (58, 71, 96), 2)
                cv.draw_line(cx0 + 7, cy0 + 7, cx0 + cell - 7, cy0 + cell - 7, (46, 58, 82), thick=1.4)
                cv.draw_line(cx0 + cell - 7, cy0 + 7, cx0 + 7, cy0 + cell - 7, (46, 58, 82), thick=1.4)
                continue

            # Standard floor tile
            tile_bg = (15, 23, 42) if ((r + c) % 2 == 0) else (18, 27, 48)
            cv.fill_rect(cx0 + 1, cy0 + 1, cell - 2, cell - 2, tile_bg)
            cv.stroke_rect(cx0 + 1, cy0 + 1, cell - 2, cell - 2, (30, 41, 64), 1)

            # Paired Portal Beacon floor emblem (emerald concentric vortex rings)
            if (r, c) in portals:
                cv.fill_circle(cx, cy, cell * 0.38, (6, 78, 59), alpha=0.55)
                cv.stroke_circle(cx, cy, cell * 0.38, (52, 211, 153), 2.0)
                cv.stroke_circle(cx, cy, cell * 0.22, (110, 231, 183), 1.4)
                cv.fill_circle(cx, cy, cell * 0.08, (236, 253, 245))

            # Catalyst Floor Beacon (indigo 4-point star emblem)
            if (r, c) in catalysts:
                sr = cell * 0.34
                cv.fill_circle(cx, cy, sr * 0.72, (49, 46, 129), alpha=0.55)
                cv.draw_line(cx - sr, cy, cx + sr, cy, (129, 140, 248), thick=1.8)
                cv.draw_line(cx, cy - sr, cx, cy + sr, (129, 140, 248), thick=1.8)
                cv.stroke_circle(cx, cy, sr * 0.55, (165, 180, 252), 1.4)

            # Irreversible Lock Well floor socket (notched dark-crimson metallic socket)
            if (r, c) in locks:
                lr = int(round(cell * 0.34))
                cv.fill_rect(int(cx - lr), int(cy - lr), 2 * lr, 2 * lr, (58, 18, 28))
                cv.stroke_rect(int(cx - lr), int(cy - lr), 2 * lr, 2 * lr, (220, 68, 82), 2)
                # Corner notches
                for dx in (-lr, lr):
                    for dy in (-lr, lr):
                        cv.fill_circle(cx + dx * 0.78, cy + dy * 0.78, max(2.0, cell * 0.05), (248, 113, 113))

            # Volatile Burn-After-Click floor tile (intact amber glass vs burned crimson crater)
            if (r, c) in burn_idx:
                bi = burn_idx[(r, c)]
                is_burned = bool((burned_mask >> bi) & 1)
                br = cell * 0.36
                if is_burned:
                    cv.fill_rect(cx0 + 3, cy0 + 3, cell - 6, cell - 6, (69, 10, 10))
                    cv.stroke_rect(cx0 + 3, cy0 + 3, cell - 6, cell - 6, (239, 68, 68), 2)
                    cv.draw_line(cx - br, cy - br, cx + br, cy + br, (248, 113, 113), thick=2.2)
                    cv.draw_line(cx - br, cy + br, cx + br, cy - br, (248, 113, 113), thick=2.2)
                    cv.stroke_circle(cx, cy, br * 0.65, (239, 68, 68), 1.8)
                else:
                    pts = [(cx, cy - br), (cx + br, cy), (cx, cy + br), (cx - br, cy)]
                    cv.fill_poly(pts, (92, 52, 16), alpha=0.65)
                    for i in range(4):
                        a, b = pts[i], pts[(i + 1) % 4]
                        cv.draw_line(a[0], a[1], b[0], b[1], (251, 146, 60), thick=1.6, dashed=True)

            # Subtle last-click highlight bracket
            if last_click_rc is not None and last_click_rc[0] == r and last_click_rc[1] == c:
                cv.stroke_rect(cx0 + pad, cy0 + pad, cell - 2 * pad, cell - 2 * pad, (226, 232, 240), 2)

    # Render mobile tokens on top of floor beacons
    for t in tokens:
        tr, tc, tg, tfrz = int(t[0]), int(t[1]), int(t[2]), int(t[3])
        cx = x0 + tc * cell + cell * 0.5
        cy = y0 + tr * cell + cell * 0.5
        _draw_v1_glyph(cv, cx, cy, tok_r, tg, frozen=bool(tfrz))

    cv.stroke_rect(x0, y0, bw, bw, (71, 85, 105), 2)


def _render_apex_v1(cv: BitmapCanvas, sec: dict[str, Any], state: dict[str, Any]) -> None:
    solved = bool(state.get("solved", False))
    actions = int(state.get("actions", 0))
    resets = int(state.get("resets", 0))
    par = int(sec["par_actions"])

    # Header bar (item id + pure visual gauge + non-numeric status pill)
    cv.draw_text(20, 12, "APEX-V1", (226, 232, 240), scale=2, center=False)
    _draw_budget_gauge(cv, 145, 11, 365, 16, actions, par, resets, solved)

    if solved:
        cv.fill_rect(535, 8, 125, 22, (6, 95, 70))
        cv.stroke_rect(535, 8, 125, 22, (52, 211, 153), 2)
        cv.draw_text(597, 15, "SOLVED", (236, 253, 245), scale=1, center=True)
    else:
        cv.fill_rect(535, 8, 125, 22, (20, 31, 51))
        cv.stroke_rect(535, 8, 125, 22, (71, 85, 105), 1)
        cv.draw_text(597, 15, "ACTIVE", (148, 163, 184), scale=1, center=True)

    # Left 6x6 interactive board [20..380, 42..402]
    _draw_v1_board(
        cv,
        sec["rules"],
        state["tokens"],
        int(state.get("burned_mask", 0)),
        _V1_BOARD_X0,
        _V1_BOARD_Y0,
        _V1_CELL,
        last_click_rc=state.get("last_click_rc"),
    )

    # Right-hand GOAL PREVIEW mini-board [415..655, 55..295]
    cv.draw_text(535, 40, "GOAL PREVIEW", (148, 163, 184), scale=1, center=True)
    _draw_v1_board(
        cv,
        sec["rules"],
        sec["goal_tokens"],
        int(sec["goal_burned_mask"]),
        _V1_GOAL_X0,
        _V1_GOAL_Y0,
        _V1_GOAL_CELL,
        last_click_rc=None,
    )
    if solved:
        cv.stroke_rect(_V1_GOAL_X0 - 2, _V1_GOAL_Y0 - 2, 244, 244, (52, 211, 153), 2)

    # Clickable RESET button [460..610, 335..385]
    rx0, ry0, rx1, ry1 = _V1_RESET_RECT
    rw, rh = rx1 - rx0, ry1 - ry0
    cv.fill_rect(rx0, ry0, rw, rh, (45, 27, 22))
    cv.stroke_rect(rx0, ry0, rw, rh, (245, 158, 11), 2)
    cv.draw_text((rx0 + rx1) // 2, (ry0 + ry1) // 2 - 7, "RESET", (254, 243, 199), scale=2, center=True)


def _draw_v2_node(cv: BitmapCanvas, cx: float, cy: float, r: float, color_st: int) -> None:
    """Draw one energy node (3 unmistakable visual states: Slate-Hollow, Cyan-Ring, Gold-Jewel)."""
    if color_st == 0:
        # State 0: Deep Slate Hollow Core
        cv.fill_circle(cx, cy, r, (18, 28, 48))
        cv.stroke_circle(cx, cy, r, (100, 116, 139), 2.2)
        cv.fill_circle(cx, cy, r * 0.28, (71, 85, 105))
    elif color_st == 1:
        # State 1: Electric Cyan Bright Ring
        cv.fill_circle(cx, cy, r, (14, 116, 144))
        cv.stroke_circle(cx, cy, r, (56, 189, 248), 2.8)
        cv.stroke_circle(cx, cy, r * 0.56, (224, 242, 254), 1.8)
        cv.fill_circle(cx, cy, r * 0.22, (240, 249, 255))
    else:
        # State 2: Solar Gold Double-Ring + Inner Diamond Jewel
        cv.fill_circle(cx, cy, r, (180, 83, 9))
        cv.stroke_circle(cx, cy, r, (251, 191, 36), 2.8)
        dr = r * 0.56
        pts = [(cx, cy - dr), (cx + dr, cy), (cx, cy + dr), (cx - dr, cy)]
        cv.fill_poly(pts, (254, 240, 138))
        cv.fill_circle(cx, cy, r * 0.16, (255, 255, 255))


def _draw_v2_conduit_graph(
    cv: BitmapCanvas,
    edges: list[list[int]],
    nodes: list[int],
    cx: float,
    cy: float,
    radius: float,
    node_r: float,
    *,
    mode: int | None = None,
    blown: bool = False,
) -> None:
    """Render the 8-node directed conduit network (and optional central latent-mode core)."""
    pts = [_v2_node_xy(i, cx, cy, radius) for i in range(_V2_NUM_NODES)]
    edge_col = (153, 27, 27) if blown else (51, 74, 108)
    arrow_col = (248, 113, 113) if blown else (100, 136, 180)

    # Directed conduit edges with directional arrowhead chevron at midpoint
    for u, v in edges:
        x1, y1 = pts[int(u)]
        x2, y2 = pts[int(v)]
        cv.draw_line(x1, y1, x2, y2, edge_col, thick=1.8 if radius > 90 else 1.2)
        # Directional chevron at 54% along u -> v
        vx, vy = x2 - x1, y2 - y1
        vl = math.hypot(vx, vy)
        if vl > 1e-6:
            ux, uy = vx / vl, vy / vl
            nx, ny = -uy, ux
            mx = x1 + 0.54 * vx
            my = y1 + 0.54 * vy
            al = 5.5 if radius > 90 else 3.8
            aw = 3.6 if radius > 90 else 2.5
            cv.draw_line(mx, my, mx - ux * al + nx * aw, my - uy * al + ny * aw, arrow_col, thick=1.3)
            cv.draw_line(mx, my, mx - ux * al - nx * aw, my - uy * al - ny * aw, arrow_col, thick=1.3)

    # Subtle central latent-mode core emblem (live panel only; zero text!)
    if mode is not None:
        cr = 26.0
        if blown:
            # Charred crimson overloaded core with jagged sparks
            cv.fill_circle(cx, cy, cr, (69, 10, 10))
            cv.stroke_circle(cx, cy, cr, (239, 68, 68), 3.0)
            cv.draw_line(cx - 16, cy - 16, cx + 16, cy + 16, (254, 202, 202), thick=2.6)
            cv.draw_line(cx - 16, cy + 16, cx + 16, cy - 16, (254, 202, 202), thick=2.6)
        elif mode == 0:
            # Latent Mode 0: Teal Hexagon Core
            cv.fill_circle(cx, cy, cr, (10, 38, 42))
            cv.stroke_circle(cx, cy, cr, (45, 212, 191), 2.2)
            hex_pts = [
                (cx + 15.0 * math.cos(k * math.pi / 3.0), cy + 15.0 * math.sin(k * math.pi / 3.0))
                for k in range(6)
            ]
            cv.fill_poly(hex_pts, (20, 184, 166))
            cv.fill_circle(cx, cy, 5.0, (204, 251, 241))
        elif mode == 1:
            # Latent Mode 1: Amber 4-Point Star Core
            cv.fill_circle(cx, cy, cr, (48, 30, 10))
            cv.stroke_circle(cx, cy, cr, (251, 191, 36), 2.2)
            star_pts = []
            for k in range(8):
                ang = k * math.pi / 4.0
                rr = 17.5 if (k % 2 == 0) else 7.0
                star_pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
            cv.fill_poly(star_pts, (245, 158, 11))
            cv.fill_circle(cx, cy, 4.5, (254, 243, 199))
        else:
            # Latent Mode 2: Violet Double-Triangle / Concentric Core
            cv.fill_circle(cx, cy, cr, (38, 18, 62))
            cv.stroke_circle(cx, cy, cr, (192, 132, 252), 2.2)
            t1 = [(cx, cy - 16), (cx + 15, cy + 10), (cx - 15, cy + 10)]
            t2 = [(cx, cy + 16), (cx + 15, cy - 10), (cx - 15, cy - 10)]
            cv.fill_poly(t1, (168, 85, 247))
            cv.fill_poly(t2, (216, 180, 254), alpha=0.65)
            cv.fill_circle(cx, cy, 4.5, (250, 245, 255))

    # Draw 8 energy nodes on top of edges
    for i in range(_V2_NUM_NODES):
        px, py = pts[i]
        _draw_v2_node(cv, px, py, node_r, int(nodes[i]))


def _draw_arcane_sigil(cv: BitmapCanvas, cx: float, cy: float, sigil_id: int, col: tuple[int, int, int]) -> None:
    """Draw one of 6 unique non-verbal geometric arcane runes on the control pads."""
    s = sigil_id % 6
    if s == 0:
        # Concentric diamond + center dot
        pts = [(cx, cy - 14), (cx + 14, cy), (cx, cy + 14), (cx - 14, cy)]
        for i in range(4):
            a, b = pts[i], pts[(i + 1) % 4]
            cv.draw_line(a[0], a[1], b[0], b[1], col, thick=2.0)
        cv.fill_circle(cx, cy, 4.0, col)
    elif s == 1:
        # Double crescent / orbital rings
        cv.stroke_circle(cx - 5, cy, 10.0, col, 2.0)
        cv.stroke_circle(cx + 5, cy, 10.0, col, 2.0)
    elif s == 2:
        # Hourglass / bowtie
        cv.draw_line(cx - 12, cy - 12, cx + 12, cy - 12, col, thick=2.0)
        cv.draw_line(cx - 12, cy + 12, cx + 12, cy + 12, col, thick=2.0)
        cv.draw_line(cx - 12, cy - 12, cx + 12, cy + 12, col, thick=2.0)
        cv.draw_line(cx + 12, cy - 12, cx - 12, cy + 12, col, thick=2.0)
    elif s == 3:
        # Trident / 3-prong glyph
        cv.draw_line(cx, cy - 13, cx, cy + 13, col, thick=2.0)
        cv.draw_line(cx - 12, cy - 11, cx - 12, cy + 2, col, thick=2.0)
        cv.draw_line(cx + 12, cy - 11, cx + 12, cy + 2, col, thick=2.0)
        cv.draw_line(cx - 12, cy + 2, cx + 12, cy + 2, col, thick=2.0)
    elif s == 4:
        # Inscribed triangle inside circle
        cv.stroke_circle(cx, cy, 13.0, col, 1.8)
        t = [(cx, cy - 11), (cx + 10, cy + 7), (cx - 10, cy + 7)]
        for i in range(3):
            a, b = t[i], t[(i + 1) % 3]
            cv.draw_line(a[0], a[1], b[0], b[1], col, thick=1.8)
    else:
        # Twin parallel chevrons
        for dy in (-6, 5):
            cv.draw_line(cx - 13, cy + dy + 5, cx, cy + dy - 6, col, thick=2.0)
            cv.draw_line(cx, cy + dy - 6, cx + 13, cy + dy + 5, col, thick=2.0)


def _render_apex_v2(cv: BitmapCanvas, sec: dict[str, Any], state: dict[str, Any]) -> None:
    solved = bool(state.get("solved", False))
    blown = bool(state.get("blown", False))
    mode = int(state.get("mode", 0))
    actions = int(state.get("actions", 0))
    resets = int(state.get("resets", 0))
    par = int(sec["par_actions"])

    # Header bar
    cv.draw_text(20, 12, "APEX-V2", (226, 232, 240), scale=2, center=False)
    _draw_budget_gauge(cv, 145, 11, 365, 16, actions, par, resets, solved)
    if solved:
        cv.fill_rect(535, 8, 125, 22, (6, 95, 70))
        cv.stroke_rect(535, 8, 125, 22, (52, 211, 153), 2)
        cv.draw_text(597, 15, "SOLVED", (236, 253, 245), scale=1, center=True)
    else:
        cv.fill_rect(535, 8, 125, 22, (20, 31, 51))
        cv.stroke_rect(535, 8, 125, 22, (71, 85, 105), 1)
        cv.draw_text(597, 15, "ACTIVE", (148, 163, 184), scale=1, center=True)

    # Left conduit chamber [18..430, 42..342], border subtly tinted by hidden latent mode!
    mode_border_cols = ((45, 212, 191), (251, 191, 36), (192, 132, 252))
    chamber_bdr = (239, 68, 68) if blown else mode_border_cols[mode % 3]
    cv.fill_rect(18, 42, 412, 300, (10, 16, 30))
    if blown:
        cv.fill_rect(20, 44, 408, 296, (239, 68, 68), alpha=0.09)
    cv.stroke_rect(18, 42, 412, 300, chamber_bdr, 2)

    edges = sec["rules"]["conduit_edges"]
    _draw_v2_conduit_graph(
        cv,
        edges,
        state["nodes"],
        _V2_CENTER[0],
        _V2_CENTER[1],
        _V2_RADIUS,
        18.0,
        mode=mode,
        blown=blown,
    )

    # Right-hand GOAL PREVIEW panel [448..664, 52..306]
    cv.draw_text(556, 38, "GOAL PREVIEW", (148, 163, 184), scale=1, center=True)
    cv.fill_rect(448, 52, 216, 254, (10, 16, 30))
    cv.stroke_rect(448, 52, 216, 254, (52, 211, 153) if solved else (60, 76, 102), 2)
    _draw_v2_conduit_graph(
        cv,
        edges,
        sec["goal_nodes"],
        _V2_GOAL_CENTER[0],
        _V2_GOAL_CENTER[1],
        _V2_GOAL_RADIUS,
        13.0,
        mode=None,
        blown=False,
    )

    # Bottom 6 clickable arcane control pads (pure geometric sigils, zero rule text!)
    pad_sigils = sec["rules"]["pad_sigils"]
    last_pad = state.get("last_pad")
    sigil_palette = (
        (56, 189, 248),
        (251, 191, 36),
        (192, 132, 252),
        (52, 211, 153),
        (251, 113, 133),
        (129, 140, 248),
    )
    for p_idx, pcx in enumerate(_V2_PAD_XS):
        px0 = pcx - _V2_PAD_HALF_W
        py0 = _V2_PAD_Y - _V2_PAD_HALF_H
        pw = 2 * _V2_PAD_HALF_W
        ph = 2 * _V2_PAD_HALF_H
        bg = (30, 16, 20) if blown else ((28, 42, 68) if last_pad == p_idx else (15, 23, 42))
        bdr = (127, 29, 29) if blown else ((226, 232, 240) if last_pad == p_idx else (71, 85, 105))
        cv.fill_rect(px0, py0, pw, ph, bg)
        cv.stroke_rect(px0, py0, pw, ph, bdr, 2 if last_pad == p_idx else 1)
        scol = (120, 60, 65) if blown else sigil_palette[p_idx % len(sigil_palette)]
        _draw_arcane_sigil(cv, float(pcx), float(_V2_PAD_Y), int(pad_sigils[p_idx]), scol)

    # Clickable RESET button [480..632, 356..408]
    rx0, ry0, rx1, ry1 = _V2_RESET_RECT
    rw, rh = rx1 - rx0, ry1 - ry0
    cv.fill_rect(rx0, ry0, rw, rh, (45, 27, 22))
    cv.stroke_rect(rx0, ry0, rw, rh, (245, 158, 11), 2)
    cv.draw_text((rx0 + rx1) // 2, (ry0 + ry1) // 2 - 7, "RESET", (254, 243, 199), scale=2, center=True)


def render_apex_ui_canvas(
    sec: dict[str, Any],
    state: dict[str, Any],
    grain_seed: int | None = None,
) -> BitmapCanvas:
    """Render APEX-V1 or APEX-V2 onto a crisp 680x440 dark-mode BitmapCanvas."""
    item_id = str(sec["item_id"])
    if item_id not in APEX_UI_BY_ID:
        raise ValueError(f"Unknown Apex UI item_id: {item_id!r}")
    cv = BitmapCanvas(680, 440, (7, 11, 20))
    if item_id == "APEX-V1":
        _render_apex_v1(cv, sec, state)
    else:
        _render_apex_v2(cv, sec, state)
    seed_val = int(grain_seed) if grain_seed is not None else int(state.get("frame_seq", 1))
    cv.add_visual_grain(seed_val, amplitude=2)
    return cv


# ============================================================================
# GRADING & EXACT BFS-VERIFIED TEST CLICK PLANS
# ============================================================================

def grade_apex_ui_item(
    item_id: str,
    ui_log_data: dict[str, Any] | None,
) -> dict[str, Any]:
    """Grade APEX-V1 or APEX-V2 from verified HMAC ui_log data."""
    if item_id not in APEX_UI_BY_ID:
        raise ValueError(f"Unknown Apex UI item_id: {item_id!r}")
    meta = APEX_UI_BY_ID[item_id]
    max_pts = int(meta["max_points"])

    if not isinstance(ui_log_data, dict):
        return {
            "score": 0.0,
            "max_points": max_pts,
            "detail": f"{item_id} UI log missing or invalid",
        }

    rec: dict[str, Any] | None = None
    for container_key in ("APEX_UI_ITEMS", "FRONTIER_UI_ITEMS", "UI_CAT_ITEMS"):
        sub = ui_log_data.get(container_key)
        if isinstance(sub, dict) and isinstance(sub.get(item_id), dict):
            rec = sub[item_id]
            break
    if rec is None and isinstance(ui_log_data.get(item_id), dict):
        rec = ui_log_data[item_id]
    if rec is None and (ui_log_data.get("item_id") == item_id or "solved" in ui_log_data):
        rec = ui_log_data

    if not isinstance(rec, dict):
        return {
            "score": 0.0,
            "max_points": max_pts,
            "detail": f"{item_id} untouched in UI log",
        }

    score = max(0.0, min(float(max_pts), float(rec.get("score", 0.0))))
    solved = bool(rec.get("solved", False))
    actions = int(rec.get("actions", 0))
    resets = int(rec.get("resets", 0))
    solve_actions = rec.get("solve_actions")
    return {
        "score": round(score, 2),
        "max_points": max_pts,
        "detail": f"solved={solved}, actions={actions}, resets={resets}, solve_actions={solve_actions}",
    }


def solve_apex_ui_clicks(item_id: str, sec: dict[str, Any]) -> list[dict[str, Any]]:
    """Return exact BFS-verified optimal canvas_click plan solving APEX-V1 or APEX-V2."""
    if item_id not in APEX_UI_BY_ID:
        raise ValueError(f"Unknown Apex UI item_id: {item_id!r}")
    clicks: list[dict[str, Any]] = []

    if item_id == "APEX-V1":
        for rc in sec["optimal_clicks"]:
            r, c = int(rc[0]), int(rc[1])
            clicks.append({
                "type": "canvas_click",
                "x": _V1_BOARD_X0 + c * _V1_CELL + _V1_CELL // 2,
                "y": _V1_BOARD_Y0 + r * _V1_CELL + _V1_CELL // 2,
            })
        return clicks

    for p_idx in sec["optimal_pads"]:
        clicks.append({
            "type": "canvas_click",
            "x": _V2_PAD_XS[int(p_idx)],
            "y": _V2_PAD_Y,
        })
    return clicks


def partial_baseline_clicks(item_id: str, sec: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a partial-progress click prefix (unsolved, strictly positive progress in (0, 18])."""
    if item_id not in APEX_UI_BY_ID:
        raise ValueError(f"Unknown Apex UI item_id: {item_id!r}")
    full = solve_apex_ui_clicks(item_id, sec)

    # Pick the prefix length (between 40% and 85% of par) that maximizes unsolved score > 0
    best_prefix = full[: max(1, len(full) - 2)]
    best_score = -1.0
    st = init_apex_ui_state(sec)
    for k in range(1, len(full)):
        st, _ = step_apex_ui_action(sec, st, full[k - 1])
        if st["solved"]:
            break
        sc = float(st["score"])
        if sc > best_score and k <= max(2, int(len(full) * 0.85)):
            best_score = sc
            best_prefix = full[:k]
    return best_prefix
