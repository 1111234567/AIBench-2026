"""AIBench-2026 Apex v10.0 — Zero-Sum Fog-of-War Strategy Bot Arena (APEX-P1).

Mechanism 5 (Zero-Sum Arms Race — "Aether Front"):
  - Candidate submits a standalone pure-Python deterministic bot `submissions/APEX_P1.py`
    defining `class Bot: def choose_action(self, obs: dict, budget: dict) -> dict`.
  - Executed strictly inside OS Low-IL + JobObject sandboxes (`engine/sandbox_runner.py`
    + `engine/sandbox_win32.py`) with a deterministic AST-instrumented operation-count
    budget per turn (ZERO wall-clock bias across fast vs slow CPUs!).
  - Dual un-saturatable scoring (100 pts total):
      * Part A (60 pts): 32-match built-in adversarial gauntlet (8 mirror-swapped matches
        each against G1_Greedy, G2_Tactical, G3_ApexSearch, and G4_AdaptiveNash).
      * Part B (40 pts): Head-to-Head Multi-Model Round-Robin Tournament
        (`run_head_to_head_tournament`, 24 mirror-swapped matches per pair in isolated
        Low-IL sandboxes -> exact Bradley-Terry Elo centered at 1500 -> 0..40 pts).
        In single-candidate `grade_item()`, scored via honest Elo-centered elite gauntlet
        proxy (`tournament_mode="gauntlet_proxy"`, 50% vs G3+G4 -> 20.0/40).

Full transparent simulator `arena_sim.py` is generated into `tasks/STRATEGY/APEX-P1/`
so candidates can test locally with identical rules and deterministic op counting.
"""

from __future__ import annotations

import ast
import json
import math
import random
import secrets
from collections import deque
from pathlib import Path
from typing import Any

from engine.common import (
    atomic_write_json,
    derive_rng,
    safe_read_submission_text,
)
from engine.sandbox_runner import build_isolated_boot_script
from engine.sandbox_win32 import LowILInteractiveProcess


# ============================================================================
# CATALOG & REGISTRY
# ============================================================================

CATALOG: list[dict[str, Any]] = [
    {
        "item_id": "APEX-P1",
        "domain": "STRATEGY",
        "level": "L5",
        "tier": 5,
        "tier_label": "P1",
        "archetype": "zero_sum_fog_of_war_bot_arena",
        "difficulty_b": 9.1,
        "discrimination_a": 1.90,
        "effective_trials": 1.45,
        "max_points": 100,
        "is_cat": False,
        "is_frontier": False,
        "is_apex": True,
        "requires_oracle": False,
        "requires_sandbox": True,
        "requires_ui": False,
        "title": "Aether Front: Imperfect-Information Fog-of-War Tactical Bot Arena",
    }
]

CATALOG_BY_ID: dict[str, dict[str, Any]] = {
    entry["item_id"]: entry for entry in CATALOG
}


# ============================================================================
# GAME CONSTANTS — "AETHER FRONT"
# ============================================================================

NUM_NODES: int = 12
MAX_TURNS: int = 24
UNIT_COST: int = 3
SCAN_COST: int = 2
START_AETHER: int = 12
MAX_AETHER: int = 45
BASE_RECRUIT_CAP: int = 4
FORWARD_RECRUIT_CAP: int = 2
TURN_OP_BUDGET: int = 120_000
MAX_BOT_BYTES: int = 256_000

# Asymmetric combat triangle: V(0) > S(1) > B(2) > V(0)
_TRIANGLE_MULT: tuple[tuple[float, float, float], ...] = (
    (1.00, 1.55, 0.65),  # V vs (V, S, B)
    (0.65, 1.00, 1.55),  # S vs (V, S, B)
    (1.55, 0.65, 1.00),  # B vs (V, S, B)
)


# ============================================================================
# SYMMETRIC 12-NODE MAP GENERATOR
# ============================================================================

def generate_map(seed_int: int) -> dict[str, Any]:
    """Generate a deterministic, exact mirror-symmetric 12-node weighted strategic graph.

    Mirror involution: `i <-> 11 - i`, guaranteeing 100% seat fairness between P0 and P1.
    Node layout:
      - 0, 11: Home Bases (P0, P1)
      - 1, 10: Near Resource Extractors
      - 2, 9:  Sensor Relays (vision radius 2 hops!)
      - 3, 8:  Inner Choke Points
      - 4, 7:  Contested Mid Choke Points
      - 5, 6:  High-Yield Contested Flank Extractors
    """
    rng = random.Random(int(seed_int) & 0xFFFFFFFFFFFFFFFF)

    near_ext_inc = rng.choice([3, 4])
    mid_ext_inc = rng.choice([5, 6])
    choke_mid_inc = rng.choice([1, 2])

    near_gar = rng.choice(([1, 0, 0], [0, 1, 0], [0, 0, 1]))
    relay_gar = rng.choice(([0, 0, 1], [1, 0, 0]))
    inner_choke_gar = rng.choice(([0, 0, 0], [0, 1, 0]))
    mid_choke_gar = rng.choice(([1, 0, 1], [0, 1, 1], [1, 1, 0]))
    flank_ext_gar = rng.choice(([1, 1, 1], [2, 0, 1], [1, 2, 0], [0, 1, 2]))

    specs: list[tuple[str, int, list[int]]] = [
        ("base", 4, [2, 2, 2]),            # 0: P0 Home Base
        ("extractor", near_ext_inc, list(near_gar)),   # 1
        ("relay", 1, list(relay_gar)),                 # 2
        ("choke", 1, list(inner_choke_gar)),           # 3
        ("choke", choke_mid_inc, list(mid_choke_gar)), # 4
        ("extractor", mid_ext_inc, list(flank_ext_gar)),  # 5
        ("extractor", mid_ext_inc, list(flank_ext_gar)),  # 6 (mirror of 5)
        ("choke", choke_mid_inc, list(mid_choke_gar)), # 7 (mirror of 4)
        ("choke", 1, list(inner_choke_gar)),           # 8 (mirror of 3)
        ("relay", 1, list(relay_gar)),                 # 9 (mirror of 2)
        ("extractor", near_ext_inc, list(near_gar)),   # 10 (mirror of 1)
        ("base", 4, [2, 2, 2]),            # 11: P1 Home Base
    ]

    nodes = [
        {
            "id": i,
            "kind": specs[i][0],
            "income": int(specs[i][1]),
            "init_units": list(specs[i][2]),
            "init_owner": 0 if i == 0 else (1 if i == 11 else -1),
        }
        for i in range(NUM_NODES)
    ]

    # Symmetric base topology + seed-varied cross-choke links
    base_edges = [
        (0, 1), (0, 2), (0, 3),
        (1, 3), (1, 5),
        (2, 4),
        (3, 4), (3, 5),
        (4, 6), (4, 7),
        (5, 7),
    ]
    optional_pool = [(2, 5), (2, 6), (1, 4), (5, 6), (3, 7)]
    extra = rng.sample(optional_pool, rng.choice([2, 3]))

    edge_set: set[tuple[int, int]] = set()
    for u, v in base_edges + extra:
        a, b = (u, v) if u < v else (v, u)
        edge_set.add((a, b))
        mu, mv = 11 - u, 11 - v
        ma, mb = (mu, mv) if mu < mv else (mv, mu)
        edge_set.add((ma, mb))

    edges = sorted([list(e) for e in edge_set])
    adj: list[list[int]] = [[] for _ in range(NUM_NODES)]
    for u, v in edges:
        adj[u].append(v)
        adj[v].append(u)
    for nb in adj:
        nb.sort()

    # Exact all-pairs shortest path distances
    dist = [[99] * NUM_NODES for _ in range(NUM_NODES)]
    for src in range(NUM_NODES):
        dist[src][src] = 0
        q: deque[int] = deque([src])
        while q:
            cur = q.popleft()
            for nxt in adj[cur]:
                if dist[src][nxt] > dist[src][cur] + 1:
                    dist[src][nxt] = dist[src][cur] + 1
                    q.append(nxt)

    return {
        "seed": int(seed_int),
        "num_nodes": NUM_NODES,
        "nodes": nodes,
        "edges": edges,
        "adj": adj,
        "dist": dist,
    }


# ============================================================================
# AUTHORITATIVE DETERMINISTIC GAME ENGINE
# ============================================================================

def _resolve_combat_pair(
    u_a: list[int],
    u_b: list[int],
    *,
    node_kind: str,
    defender_side: int | None,  # 0 if A defends, 1 if B defends, None if neutral/road
) -> tuple[int, list[int]]:
    """Deterministic Lanchester + asymmetric triangle combat resolution.

    Returns `(winner_side, surviving_units)` where `winner_side` is:
      - `0` if side A wins
      - `1` if side B wins
      - `-1` if mutual annihilation (exact tie with no existing defender)
    """
    tot_a = u_a[0] + u_a[1] + u_a[2]
    tot_b = u_b[0] + u_b[1] + u_b[2]
    if tot_a <= 0 and tot_b <= 0:
        return -1, [0, 0, 0]
    if tot_a <= 0:
        return 1, list(u_b)
    if tot_b <= 0:
        return 0, list(u_a)

    pb0, pb1, pb2 = u_b[0] / tot_b, u_b[1] / tot_b, u_b[2] / tot_b
    pa0, pa1, pa2 = u_a[0] / tot_a, u_a[1] / tot_a, u_a[2] / tot_a

    # Effective combat power of side A against B's exact composition
    eff_a = 0.0
    for ti in range(3):
        if u_a[ti] <= 0:
            continue
        m = (
            _TRIANGLE_MULT[ti][0] * pb0
            + _TRIANGLE_MULT[ti][1] * pb1
            + _TRIANGLE_MULT[ti][2] * pb2
        )
        if ti == 2 and defender_side == 0 and node_kind in ("base", "choke"):
            m += 0.15
        elif ti == 0 and defender_side != 0 and node_kind == "extractor":
            m += 0.12
        elif ti == 1 and defender_side != 0 and node_kind in ("relay", "choke"):
            m += 0.12
        eff_a += u_a[ti] * m

    eff_b = 0.0
    for ti in range(3):
        if u_b[ti] <= 0:
            continue
        m = (
            _TRIANGLE_MULT[ti][0] * pa0
            + _TRIANGLE_MULT[ti][1] * pa1
            + _TRIANGLE_MULT[ti][2] * pa2
        )
        if ti == 2 and defender_side == 1 and node_kind in ("base", "choke"):
            m += 0.15
        elif ti == 0 and defender_side != 1 and node_kind == "extractor":
            m += 0.12
        elif ti == 1 and defender_side != 1 and node_kind in ("relay", "choke"):
            m += 0.12
        eff_b += u_b[ti] * m

    eff_a = round(eff_a, 6)
    eff_b = round(eff_b, 6)

    if abs(eff_a - eff_b) <= 1e-9:
        if defender_side == 0:
            winner, win_u, lose_p, win_p = 0, u_a, eff_b, eff_a
        elif defender_side == 1:
            winner, win_u, lose_p, win_p = 1, u_b, eff_a, eff_b
        else:
            return -1, [0, 0, 0]
    elif eff_a > eff_b:
        winner, win_u, lose_p, win_p = 0, u_a, eff_b, eff_a
    else:
        winner, win_u, lose_p, win_p = 1, u_b, eff_a, eff_b

    ratio = min(1.0, max(0.0, lose_p / max(1e-9, win_p)))
    surv_frac = max(0.15, 1.0 - (ratio ** 1.35))
    tot_w = win_u[0] + win_u[1] + win_u[2]
    target_n = max(1, min(tot_w, int(round(tot_w * surv_frac))))

    # Deterministic largest-remainder allocation preserving winner's unit ratios
    raw_alloc = [win_u[i] * (target_n / float(tot_w)) for i in range(3)]
    out = [int(math.floor(x)) for x in raw_alloc]
    rem = target_n - sum(out)
    # Deterministic tie-break order: B(2), V(0), S(1)
    order = sorted(
        range(3),
        key=lambda i: (-(raw_alloc[i] - out[i]), -(win_u[i]), (1 if i == 0 else (2 if i == 1 else 0))),
    )
    for i in order:
        if rem <= 0:
            break
        if out[i] < win_u[i]:
            out[i] += 1
            rem -= 1
    return winner, out


class AetherFrontState:
    """Authoritative deterministic state of one 24-turn Aether Front match."""

    __slots__ = (
        "map_spec",
        "turn",
        "owners",
        "units",
        "aether",
        "vp",
        "active_scans",
        "last_combats",
        "done",
        "winner",
    )

    def __init__(self, map_spec: dict[str, Any]) -> None:
        self.map_spec = map_spec
        self.turn = 0
        self.owners: list[int] = [int(n["init_owner"]) for n in map_spec["nodes"]]
        self.units: list[list[int]] = [list(n["init_units"]) for n in map_spec["nodes"]]
        self.aether: list[int] = [START_AETHER, START_AETHER]
        self.vp: list[float] = [0.0, 0.0]
        self.active_scans: list[list[int]] = [[], []]
        self.last_combats: list[dict[str, Any]] = []
        self.done: bool = False
        self.winner: int | None = None  # 0, 1, or -1 for draw

    def clone(self) -> AetherFrontState:
        st = AetherFrontState.__new__(AetherFrontState)
        st.map_spec = self.map_spec
        st.turn = self.turn
        st.owners = list(self.owners)
        st.units = [list(u) for u in self.units]
        st.aether = list(self.aether)
        st.vp = list(self.vp)
        st.active_scans = [list(self.active_scans[0]), list(self.active_scans[1])]
        st.last_combats = [dict(c) for c in self.last_combats]
        st.done = self.done
        st.winner = self.winner
        return st

    def supplied_nodes(self, player: int) -> set[int]:
        base = 0 if player == 0 else 11
        if self.owners[base] != player:
            return set()
        vis = {base}
        q: deque[int] = deque([base])
        adj = self.map_spec["adj"]
        while q:
            cur = q.popleft()
            for nb in adj[cur]:
                if nb not in vis and self.owners[nb] == player:
                    vis.add(nb)
                    q.append(nb)
        return vis

    def visible_nodes(self, player: int) -> set[int]:
        adj = self.map_spec["adj"]
        nodes_meta = self.map_spec["nodes"]
        vis: set[int] = set()
        for i in range(NUM_NODES):
            if self.owners[i] == player:
                vis.add(i)
                for nb in adj[i]:
                    vis.add(nb)
                if nodes_meta[i]["kind"] == "relay":
                    for nb in adj[i]:
                        for nb2 in adj[nb]:
                            vis.add(nb2)
        for sn in self.active_scans[player]:
            if 0 <= sn < NUM_NODES:
                vis.add(sn)
                for nb in adj[sn]:
                    vis.add(nb)
        return vis

    def build_obs(self, player: int) -> dict[str, Any]:
        """Construct strictly fog-of-war filtered JSON observation for `player`."""
        opp = 1 - player
        vis = self.visible_nodes(player)
        sup = self.supplied_nodes(player)
        nodes_out: list[dict[str, Any]] = []
        enemy_vis_power = 0
        for i, nmeta in enumerate(self.map_spec["nodes"]):
            is_vis = i in vis
            own = self.owners[i]
            u = self.units[i]
            if own == player:
                my_u = list(u)
                en_u: list[int] | None = [0, 0, 0]
            elif is_vis:
                my_u = [0, 0, 0]
                en_u = list(u) if own == opp else [0, 0, 0]
                if own == opp:
                    enemy_vis_power += u[0] + u[1] + u[2]
            else:
                my_u = [0, 0, 0]
                en_u = None
            nodes_out.append({
                "id": i,
                "kind": nmeta["kind"],
                "income": int(nmeta["income"]),
                "visible": is_vis,
                "owner": own if is_vis else None,
                "my_units": my_u,
                "enemy_units": en_u,
                "neutral_units": (list(u) if (is_vis and own == -1) else None),
                "supplied": i in sup,
            })

        # Filter combat reports to those involving `player` or on nodes visible to `player`
        combats_vis = [
            {
                "node": c["node"],
                "my_before": list(c["p0_before"] if player == 0 else c["p1_before"]),
                "enemy_before": list(c["p1_before"] if player == 0 else c["p0_before"]),
                "winner": c["winner"],
                "kind": c["kind"],
            }
            for c in self.last_combats
            if (c["involved_p0"] if player == 0 else c["involved_p1"]) or (c["node"] in vis)
        ]

        return {
            "turn": self.turn,
            "max_turns": MAX_TURNS,
            "player": player,
            "my_base": 0 if player == 0 else 11,
            "enemy_base": 11 if player == 0 else 0,
            "my_aether": int(self.aether[player]),
            "my_vp": round(float(self.vp[player]), 2),
            "enemy_vp": round(float(self.vp[opp]), 2),
            "enemy_visible_power": enemy_vis_power,
            "scanned_nodes": list(self.active_scans[player]),
            "nodes": nodes_out,
            "last_combats": combats_vis,
            "map": {
                "num_nodes": NUM_NODES,
                "adj": [list(nb) for nb in self.map_spec["adj"]],
                "edges": [list(e) for e in self.map_spec["edges"]],
            },
        }

    def victory_score(self, player: int) -> float:
        owned = sum(1 for o in self.owners if o == player)
        units_tot = sum(
            self.units[i][0] + self.units[i][1] + self.units[i][2]
            for i in range(NUM_NODES)
            if self.owners[i] == player
        )
        return round(self.vp[player] + 4.0 * owned + 1.5 * units_tot + 0.2 * self.aether[player], 4)

    def step(self, act0: dict[str, Any] | None, act1: dict[str, Any] | None) -> None:
        """Advance state by one simultaneous turn with 100% deterministic resolution."""
        if self.done:
            return
        actions = [act0 if isinstance(act0, dict) else {}, act1 if isinstance(act1, dict) else {}]
        adj = self.map_spec["adj"]
        nodes_meta = self.map_spec["nodes"]

        # Snapshot pre-recruit moveable forces per player
        moveable: list[list[list[int]]] = [
            [list(self.units[i]) if self.owners[i] == p else [0, 0, 0] for i in range(NUM_NODES)]
            for p in (0, 1)
        ]
        supplied_sets = [self.supplied_nodes(0), self.supplied_nodes(1)]
        next_scans: list[list[int]] = [[], []]

        # 1) Active radar scans & recruitment (spawns before combat, cannot move this turn)
        spawned: list[list[list[int]]] = [
            [[0, 0, 0] for _ in range(NUM_NODES)] for _ in (0, 1)
        ]
        for p in (0, 1):
            act = actions[p]
            # Scan
            sc = act.get("scan")
            if isinstance(sc, int) and not isinstance(sc, bool) and 0 <= sc < NUM_NODES:
                if self.aether[p] >= SCAN_COST:
                    self.aether[p] -= SCAN_COST
                    next_scans[p].append(sc)
            # Recruits
            rec_used = [0] * NUM_NODES
            raw_recs = act.get("recruits")
            if isinstance(raw_recs, list):
                for entry in raw_recs[:24]:
                    if not isinstance(entry, dict):
                        continue
                    nid = entry.get("node")
                    u_req = entry.get("units")
                    if not (isinstance(nid, int) and not isinstance(nid, bool) and 0 <= nid < NUM_NODES):
                        continue
                    if nid not in supplied_sets[p]:
                        continue
                    if not (isinstance(u_req, (list, tuple)) and len(u_req) == 3):
                        continue
                    cap = BASE_RECRUIT_CAP if nid == (0 if p == 0 else 11) else FORWARD_RECRUIT_CAP
                    for ti in range(3):
                        cnt = u_req[ti]
                        if not (isinstance(cnt, int) and not isinstance(cnt, bool) and cnt > 0):
                            continue
                        avail_cap = cap - rec_used[nid]
                        avail_ae = self.aether[p] // UNIT_COST
                        take = min(cnt, avail_cap, avail_ae)
                        if take > 0:
                            spawned[p][nid][ti] += take
                            rec_used[nid] += take
                            self.aether[p] -= take * UNIT_COST

        # 2) Validate simultaneous moves from pre-recruit moveable pools
        # edge_moves[p][(src, dst)] = [v, s, b]
        edge_moves: list[dict[tuple[int, int], list[int]]] = [{}, {}]
        staying: list[list[list[int]]] = [
            [list(moveable[p][i]) for i in range(NUM_NODES)] for p in (0, 1)
        ]
        for p in (0, 1):
            raw_moves = actions[p].get("moves")
            if not isinstance(raw_moves, list):
                continue
            for entry in raw_moves[:48]:
                if not isinstance(entry, dict):
                    continue
                src = entry.get("from")
                dst = entry.get("to")
                u_req = entry.get("units")
                if not (
                    isinstance(src, int) and not isinstance(src, bool)
                    and isinstance(dst, int) and not isinstance(dst, bool)
                    and 0 <= src < NUM_NODES and 0 <= dst < NUM_NODES
                ):
                    continue
                if dst not in adj[src]:
                    continue
                if not (isinstance(u_req, (list, tuple)) and len(u_req) == 3):
                    continue
                sent = [0, 0, 0]
                for ti in range(3):
                    cnt = u_req[ti]
                    if isinstance(cnt, int) and not isinstance(cnt, bool) and cnt > 0:
                        take = min(cnt, staying[p][src][ti])
                        if take > 0:
                            staying[p][src][ti] -= take
                            sent[ti] = take
                if sent[0] + sent[1] + sent[2] > 0:
                    prev = edge_moves[p].get((src, dst))
                    if prev is None:
                        edge_moves[p][(src, dst)] = sent
                    else:
                        prev[0] += sent[0]
                        prev[1] += sent[1]
                        prev[2] += sent[2]

        # 3) Resolve head-on edge interceptions (P0 u->v vs P1 v->u)
        combats_log: list[dict[str, Any]] = []
        arrivals: list[list[list[int]]] = [
            [[0, 0, 0] for _ in range(NUM_NODES)] for _ in (0, 1)
        ]
        handled_edges: set[tuple[int, int]] = set()
        for (u, v), u0 in list(edge_moves[0].items()):
            if (v, u) in edge_moves[1]:
                u1 = edge_moves[1][(v, u)]
                handled_edges.add((v, u))
                w, surv = _resolve_combat_pair(u0, u1, node_kind="road", defender_side=None)
                combats_log.append({
                    "node": v if w == 0 else u,
                    "p0_before": list(u0),
                    "p1_before": list(u1),
                    "winner": w,
                    "kind": "intercept",
                    "involved_p0": True,
                    "involved_p1": True,
                })
                if w == 0:
                    for ti in range(3):
                        arrivals[0][v][ti] += surv[ti]
                elif w == 1:
                    for ti in range(3):
                        arrivals[1][u][ti] += surv[ti]
            else:
                for ti in range(3):
                    arrivals[0][v][ti] += u0[ti]

        for (u, v), u1 in edge_moves[1].items():
            if (u, v) in handled_edges:
                continue
            for ti in range(3):
                arrivals[1][v][ti] += u1[ti]

        # 4) Combine staying + spawned + arrivals and resolve node combats
        new_owners = list(self.owners)
        new_units = [list(u) for u in self.units]

        for i in range(NUM_NODES):
            nkind = nodes_meta[i]["kind"]
            old_own = self.owners[i]
            f0 = [staying[0][i][t] + spawned[0][i][t] + arrivals[0][i][t] for t in range(3)]
            f1 = [staying[1][i][t] + spawned[1][i][t] + arrivals[1][i][t] for t in range(3)]
            fn = list(self.units[i]) if old_own == -1 else [0, 0, 0]

            has0 = (f0[0] + f0[1] + f0[2]) > 0
            has1 = (f1[0] + f1[1] + f1[2]) > 0
            hasn = (fn[0] + fn[1] + fn[2]) > 0

            if has0 and has1:
                def_side = 0 if old_own == 0 else (1 if old_own == 1 else None)
                w, surv = _resolve_combat_pair(f0, f1, node_kind=nkind, defender_side=def_side)
                combats_log.append({
                    "node": i,
                    "p0_before": list(f0),
                    "p1_before": list(f1),
                    "winner": w,
                    "kind": "battle",
                    "involved_p0": True,
                    "involved_p1": True,
                })
                if w == -1:
                    if old_own == -1 and hasn:
                        new_owners[i] = -1
                        new_units[i] = fn
                    else:
                        new_owners[i] = old_own
                        new_units[i] = [0, 0, 0]
                else:
                    # If neutral garrison still held this node, winner also fights neutral
                    if old_own == -1 and hasn:
                        w2, surv2 = _resolve_combat_pair(surv, fn, node_kind=nkind, defender_side=1)
                        if w2 == 0:
                            new_owners[i] = w
                            new_units[i] = surv2
                        else:
                            new_owners[i] = -1
                            new_units[i] = surv2
                    else:
                        new_owners[i] = w
                        new_units[i] = surv
            elif has0:
                if old_own == -1 and hasn:
                    w2, surv2 = _resolve_combat_pair(f0, fn, node_kind=nkind, defender_side=1)
                    if w2 == 0:
                        new_owners[i] = 0
                        new_units[i] = surv2
                    else:
                        new_owners[i] = -1
                        new_units[i] = surv2
                else:
                    new_owners[i] = 0
                    new_units[i] = f0
            elif has1:
                if old_own == -1 and hasn:
                    w2, surv2 = _resolve_combat_pair(f1, fn, node_kind=nkind, defender_side=1)
                    if w2 == 0:
                        new_owners[i] = 1
                        new_units[i] = surv2
                    else:
                        new_owners[i] = -1
                        new_units[i] = surv2
                else:
                    new_owners[i] = 1
                    new_units[i] = f1
            else:
                # No active forces moved in or remained
                if old_own in (0, 1):
                    new_owners[i] = old_own
                    new_units[i] = [0, 0, 0]
                else:
                    new_owners[i] = -1
                    new_units[i] = fn

        self.owners = new_owners
        self.units = new_units
        self.active_scans = next_scans
        self.last_combats = combats_log
        self.turn += 1

        # 5) Post-turn economy (supply-line gated!) & Victory Points
        for p in (0, 1):
            sup = self.supplied_nodes(p)
            inc = 0
            vp_gain = 0.0
            for i in range(NUM_NODES):
                if self.owners[i] != p:
                    continue
                nmeta = nodes_meta[i]
                base_inc = int(nmeta["income"])
                inc += base_inc if (i in sup) else (base_inc // 2)
                vp_gain += 1.0
                if nmeta["kind"] == "extractor":
                    vp_gain += 2.0 if (i in sup) else 1.0
                elif nmeta["kind"] == "relay":
                    vp_gain += 1.0
                elif nmeta["kind"] == "choke" and base_inc >= 2:
                    vp_gain += 1.0
            self.aether[p] = min(MAX_AETHER, self.aether[p] + inc)
            self.vp[p] = round(self.vp[p] + vp_gain, 3)

        # 6) Instant Home Base KO check or Turn-24 final decision
        p0_took_p1 = self.owners[11] == 0
        p1_took_p0 = self.owners[0] == 1
        if p0_took_p1 and not p1_took_p0:
            self.done = True
            self.winner = 0
        elif p1_took_p0 and not p0_took_p1:
            self.done = True
            self.winner = 1
        elif (p0_took_p1 and p1_took_p0) or self.turn >= MAX_TURNS:
            self.done = True
            s0 = self.victory_score(0)
            s1 = self.victory_score(1)
            if abs(s0 - s1) <= 1e-6:
                self.winner = -1
            else:
                self.winner = 0 if s0 > s1 else 1


# ============================================================================
# DETERMINISTIC AST OP-BUDGET INSTRUMENTER (ZERO WALL-CLOCK BIAS!)
# ============================================================================

_FORBIDDEN_CALL_NAMES: frozenset[str] = frozenset({
    "exec", "eval", "compile", "__import__", "globals", "vars", "open", "breakpoint",
})
_FORBIDDEN_ATTR_NAMES: frozenset[str] = frozenset({
    "__globals__", "__closure__", "__code__", "__builtins__", "__subclasses__",
    "__dict__", "f_back", "f_globals", "f_locals", "gi_frame", "cr_frame", "tb_frame",
})


class _OpBudgetTransformer(ast.NodeTransformer):
    """AST pass injecting exact deterministic op-budget ticks into loops, comps & calls."""

    def __init__(self, tick_name: str) -> None:
        self.tick_name = tick_name

    def _tick_stmt(self, cost: int) -> ast.Expr:
        return ast.Expr(
            value=ast.Call(
                func=ast.Name(id=self.tick_name, ctx=ast.Load()),
                args=[ast.Constant(value=max(1, int(cost)))],
                keywords=[],
            )
        )

    def _tick_expr(self, cost: int) -> ast.Call:
        return ast.Call(
            func=ast.Name(id=self.tick_name, ctx=ast.Load()),
            args=[ast.Constant(value=max(1, int(cost)))],
            keywords=[],
        )

    def visit_Name(self, node: ast.Name) -> Any:
        if node.id == self.tick_name or node.id.startswith("_ab_t_"):
            raise ValueError(f"Reserved identifier not permitted: {node.id}")
        return node

    def visit_Attribute(self, node: ast.Attribute) -> Any:
        if node.attr in _FORBIDDEN_ATTR_NAMES or node.attr.startswith("_ab_t_"):
            raise ValueError(f"Forbidden attribute access: {node.attr}")
        return self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> Any:
        if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_CALL_NAMES:
            raise ValueError(f"Forbidden builtin call in bot: {node.func.id}()")
        return self.generic_visit(node)

    def visit_For(self, node: ast.For) -> Any:
        self.generic_visit(node)
        cost = max(2, len(node.body) + 1)
        node.body.insert(0, self._tick_stmt(cost))
        return node

    def visit_AsyncFor(self, node: ast.AsyncFor) -> Any:
        self.generic_visit(node)
        cost = max(2, len(node.body) + 1)
        node.body.insert(0, self._tick_stmt(cost))
        return node

    def visit_While(self, node: ast.While) -> Any:
        self.generic_visit(node)
        cost = max(2, len(node.body) + 1)
        node.body.insert(0, self._tick_stmt(cost))
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> Any:
        self.generic_visit(node)
        cost = max(2, len(node.body))
        # Preserve docstring if present as first statement
        insert_at = 0
        if (
            node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            insert_at = 1
        node.body.insert(insert_at, self._tick_stmt(cost))
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> Any:
        self.generic_visit(node)
        cost = max(2, len(node.body))
        node.body.insert(0, self._tick_stmt(cost))
        return node

    def visit_Lambda(self, node: ast.Lambda) -> Any:
        self.generic_visit(node)
        # (tick(2) and False) or body -> better: (tick(2), body)[1]
        node.body = ast.Subscript(
            value=ast.Tuple(elts=[self._tick_expr(2), node.body], ctx=ast.Load()),
            slice=ast.Constant(value=1),
            ctx=ast.Load(),
        )
        return node

    def _instrument_gens(self, generators: list[ast.comprehension]) -> None:
        for gen in generators:
            gen.ifs.insert(0, self._tick_expr(2))

    def visit_ListComp(self, node: ast.ListComp) -> Any:
        self.generic_visit(node)
        self._instrument_gens(node.generators)
        return node

    def visit_SetComp(self, node: ast.SetComp) -> Any:
        self.generic_visit(node)
        self._instrument_gens(node.generators)
        return node

    def visit_DictComp(self, node: ast.DictComp) -> Any:
        self.generic_visit(node)
        self._instrument_gens(node.generators)
        return node

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> Any:
        self.generic_visit(node)
        self._instrument_gens(node.generators)
        return node


def instrument_bot_source(source: str, tick_name: str) -> str:
    """Parse, validate, and deterministically op-instrument candidate bot Python source."""
    tree = ast.parse(source, filename="<APEX_P1.py>")
    # Reject raw constant references to the tick name
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and tick_name in node.value:
            raise ValueError("Reserved tick identifier string forbidden")
    new_tree = _OpBudgetTransformer(tick_name).visit(tree)
    ast.fix_missing_locations(new_tree)
    return ast.unparse(new_tree)


# ============================================================================
# LOW-IL SANDBOXED BOT SESSION RUNNER
# ============================================================================

_SANDBOX_BOT_HARNESS = r'''
class _OpBudgetExceeded(BaseException):
    pass

_tick_name = _INIT_DATA["tick_name"]
_inst_src = _INIT_DATA["instrumented_src"]
_op_limit = int(_INIT_DATA["op_limit"])
_budget_box = [0, _op_limit]

def _make_tick(box, exc_cls):
    def _tick(cost=1):
        v = box[0] + cost
        box[0] = v
        if v > box[1]:
            raise exc_cls("Deterministic per-turn operation budget exceeded")
        return True
    return _tick

_tick_fn = _make_tick(_budget_box, _OpBudgetExceeded)
_bot_inst = None

def _instantiate_bot():
    m = exec_candidate_isolated(_inst_src, "cand", extra_globals={_tick_name: _tick_fn})
    cls = getattr(m, "Bot", None)
    if cls is None:
        raise ValueError("Candidate APEX_P1.py must define class Bot")
    return run_in_isolated_thread(cls)

# Boot check: verify candidate imports and instantiates cleanly within budget
try:
    _budget_box[0] = 0
    _budget_box[1] = _op_limit * 2
    _bot_inst = _instantiate_bot()
    _PROTO_OUT.write(_NONCE_MARKER + json.dumps({"ok": True, "ready": True}) + "\n")
    _PROTO_OUT.flush()
except BaseException as exc:
    _PROTO_OUT.write(_NONCE_MARKER + json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}) + "\n")
    _PROTO_OUT.flush()
    raise SystemExit(0)

for _raw_line in _PROTO_IN:
    _line = _raw_line.strip()
    if not _line:
        continue
    _req = json.loads(_line)
    _cmd = _req.get("cmd")
    if _cmd == "quit":
        break
    if _cmd == "new_match":
        try:
            _budget_box[0] = 0
            _budget_box[1] = _op_limit * 2
            _bot_inst = _instantiate_bot()
            _PROTO_OUT.write(_NONCE_MARKER + json.dumps({"ok": True}) + "\n")
        except BaseException as exc:
            _bot_inst = None
            _PROTO_OUT.write(_NONCE_MARKER + json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}) + "\n")
        _PROTO_OUT.flush()
    elif _cmd == "turn":
        if _bot_inst is None:
            _PROTO_OUT.write(_NONCE_MARKER + json.dumps({"ok": False, "action": {}, "ops": 0, "budget_exceeded": False}) + "\n")
            _PROTO_OUT.flush()
            continue
        _obs = _req["obs"]
        _bud = _req["budget"]
        _budget_box[0] = 0
        _budget_box[1] = int(_bud.get("max_ops", _op_limit))
        try:
            _act = run_in_isolated_thread(_bot_inst.choose_action, _obs, _bud)
            if not isinstance(_act, dict):
                _act = {}
            _PROTO_OUT.write(_NONCE_MARKER + json.dumps({
                "ok": True,
                "action": _act,
                "ops": int(_budget_box[0]),
                "budget_exceeded": False,
            }) + "\n")
        except BaseException as exc:
            if _budget_box[0] > _budget_box[1]:
                _PROTO_OUT.write(_NONCE_MARKER + json.dumps({
                    "ok": True,
                    "action": {},
                    "ops": int(_budget_box[0]),
                    "budget_exceeded": True,
                }) + "\n")
            else:
                _PROTO_OUT.write(_NONCE_MARKER + json.dumps({
                    "ok": False,
                    "action": {},
                    "ops": int(_budget_box[0]),
                    "budget_exceeded": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }) + "\n")
        _PROTO_OUT.flush()
'''


class SandboxedBotSession:
    """Manages one persistent OS Low-IL + JobObject sandboxed candidate bot process."""

    def __init__(self, source: str, *, op_limit: int = TURN_OP_BUDGET, timeout_sec: int = 35) -> None:
        self.source = source
        self.op_limit = int(op_limit)
        self.timeout_sec = int(timeout_sec)
        self.nonce = secrets.token_hex(8)
        self.marker = f"__AIBENCH_P1_{self.nonce}__:"
        self.tick_name = f"_ab_t_{secrets.token_hex(6)}"
        self.proc: LowILInteractiveProcess | None = None
        self.boot_error: str | None = None
        self.total_ops: int = 0
        self.max_turn_ops: int = 0
        self.budget_exceeded_turns: int = 0
        self.error_turns: int = 0

    def __enter__(self) -> SandboxedBotSession:
        try:
            inst_src = instrument_bot_source(self.source, self.tick_name)
        except Exception as exc:
            self.boot_error = f"Bot AST/syntax validation error: {exc}"
            return self

        boot_script = build_isolated_boot_script(
            harness_body=_SANDBOX_BOT_HARNESS,
            mode="algo",
            interactive=True,
            marker=self.marker,
            need_mem_tools=False,
        )
        payload = {
            "boot": boot_script,
            "interactive": True,
            "init": {
                "tick_name": self.tick_name,
                "instrumented_src": inst_src,
                "op_limit": self.op_limit,
            },
        }
        try:
            self.proc = LowILInteractiveProcess(payload, timeout_sec=self.timeout_sec, cwd=None)
            resp = self._read_response()
            if resp is None or not resp.get("ok"):
                err = (resp or {}).get("error") or self.proc.read_stderr()[-300:] or "Bot boot failed"
                self.boot_error = str(err).strip()
                self.close()
        except Exception as exc:
            self.boot_error = f"Sandbox boot error: {exc}"
            self.close()
        return self

    def _read_response(self) -> dict[str, Any] | None:
        if self.proc is None:
            return None
        while True:
            line = self.proc.readline()
            if not line:
                return None
            if line.startswith(self.marker):
                try:
                    return json.loads(line[len(self.marker):])
                except json.JSONDecodeError:
                    return None

    def new_match(self) -> bool:
        if self.proc is None or self.boot_error is not None:
            return False
        try:
            self.proc.writeline(json.dumps({"cmd": "new_match"}))
            resp = self._read_response()
            return bool(resp and resp.get("ok"))
        except Exception:
            return False

    def choose_action(self, obs: dict[str, Any], turn: int) -> dict[str, Any]:
        if self.proc is None or self.boot_error is not None:
            return {}
        budget = {
            "max_ops": self.op_limit,
            "turn": int(turn),
            "max_turns": MAX_TURNS,
        }
        try:
            self.proc.writeline(json.dumps({"cmd": "turn", "obs": obs, "budget": budget}))
            resp = self._read_response()
        except Exception:
            self.error_turns += 1
            return {}
        if not isinstance(resp, dict):
            self.error_turns += 1
            return {}
        ops = int(resp.get("ops", 0))
        self.total_ops += ops
        if ops > self.max_turn_ops:
            self.max_turn_ops = ops
        if resp.get("budget_exceeded"):
            self.budget_exceeded_turns += 1
        if not resp.get("ok"):
            self.error_turns += 1
        act = resp.get("action")
        return act if isinstance(act, dict) else {}

    def close(self) -> None:
        if self.proc is not None:
            try:
                self.proc.writeline(json.dumps({"cmd": "quit"}))
            except Exception:
                pass
            try:
                self.proc.close()
            except Exception:
                pass
            self.proc = None

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


# ============================================================================
# BUILT-IN ADVERSARIAL GAUNTLET ENGINES (G1 -> G2 -> G3 SEARCH -> G4 ADAPTIVE)
# ============================================================================

def _counter_mix_for_enemy(enemy_counts: list[float]) -> list[float]:
    """Compute ideal triangle counter-recruitment weights [wV, wS, wB] against enemy mix.

    V beats S, S beats B, B beats V -> to counter [eV, eS, eB], build [eS, eB, eV]!
    """
    tot = enemy_counts[0] + enemy_counts[1] + enemy_counts[2]
    if tot <= 1e-6:
        return [0.34, 0.33, 0.33]
    pV, pS, pB = enemy_counts[0] / tot, enemy_counts[1] / tot, enemy_counts[2] / tot
    # Counter weights blended lightly with baseline balance so we stay resilient
    wV = 0.78 * pS + 0.22 * (1.0 / 3.0)
    wS = 0.78 * pB + 0.22 * (1.0 / 3.0)
    wB = 0.78 * pV + 0.22 * (1.0 / 3.0)
    s = wV + wS + wB
    return [wV / s, wS / s, wB / s]


def _pick_recruit_units(n_units: int, weights: list[float]) -> list[int]:
    if n_units <= 0:
        return [0, 0, 0]
    raw = [n_units * w for w in weights]
    out = [int(math.floor(x)) for x in raw]
    rem = n_units - sum(out)
    for idx in sorted(range(3), key=lambda i: (-(raw[i] - out[i]), i)):
        if rem <= 0:
            break
        out[idx] += 1
        rem -= 1
    return out


def _estimate_win_margin(my_u: list[int], foe_u: list[int], node_kind: str, foe_defends: bool) -> float:
    """Fast Lanchester power ratio > 1.0 means `my_u` wins against `foe_u`."""
    tm = my_u[0] + my_u[1] + my_u[2]
    tf = foe_u[0] + foe_u[1] + foe_u[2]
    if tm <= 0:
        return 0.0
    if tf <= 0:
        return 9.9
    pf = [foe_u[i] / tf for i in range(3)]
    pm = [my_u[i] / tm for i in range(3)]
    eff_m = 0.0
    eff_f = 0.0
    for i in range(3):
        mm = _TRIANGLE_MULT[i][0] * pf[0] + _TRIANGLE_MULT[i][1] * pf[1] + _TRIANGLE_MULT[i][2] * pf[2]
        if i == 0 and node_kind == "extractor":
            mm += 0.12
        elif i == 1 and node_kind in ("relay", "choke"):
            mm += 0.12
        eff_m += my_u[i] * mm

        mf = _TRIANGLE_MULT[i][0] * pm[0] + _TRIANGLE_MULT[i][1] * pm[1] + _TRIANGLE_MULT[i][2] * pm[2]
        if i == 2 and foe_defends and node_kind in ("base", "choke"):
            mf += 0.15
        eff_f += foe_u[i] * mf
    return eff_m / max(1e-6, eff_f)


def _bfs_dists(adj: list[list[int]], target: int) -> list[int]:
    d = [99] * NUM_NODES
    d[target] = 0
    q: deque[int] = deque([target])
    while q:
        c = q.popleft()
        for nb in adj[c]:
            if d[nb] > d[c] + 1:
                d[nb] = d[c] + 1
                q.append(nb)
    return d


class _G1GreedyEngine:
    """Gauntlet Tier 1 (8 pts): Simple fast greedy expander (no fog belief, no triangle)."""

    def reset(self) -> None:
        return

    def choose_action(self, obs: dict[str, Any]) -> dict[str, Any]:
        me = obs["player"]
        my_base = obs["my_base"]
        en_base = obs["enemy_base"]
        adj = obs["map"]["adj"]
        nodes = obs["nodes"]
        d_en = _bfs_dists(adj, en_base)

        # Conservative base-only recruitment (no forward recruiting, no counter-building)
        aether = obs["my_aether"]
        n_buy = min(2, aether // UNIT_COST)
        recruits = []
        if n_buy > 0 and nodes[my_base]["owner"] == me:
            u = [0, 0, 0]
            for k in range(n_buy):
                u[(obs["turn"] + k) % 3] += 1
            recruits.append({"node": my_base, "units": u})

        moves = []
        for nd in nodes:
            if nd["owner"] != me:
                continue
            nid = nd["id"]
            u = list(nd["my_units"])
            tot = u[0] + u[1] + u[2]
            keep = 2 if nid == my_base else 1
            if tot <= keep:
                continue
            best_nb = None
            best_sc = -1e9
            for nb in adj[nid]:
                nnd = nodes[nb]
                sc = -d_en[nb] * 1.2
                if nnd["owner"] != me:
                    sc += 4.5 + nnd["income"] * 1.4
                if sc > best_sc:
                    best_sc = sc
                    best_nb = nb
            if best_nb is not None:
                send = list(u)
                rem = keep
                for ti in range(3):
                    tk = min(rem, send[ti])
                    send[ti] -= tk
                    rem -= tk
                if sum(send) > 0:
                    moves.append({"from": nid, "to": best_nb, "units": send})

        return {"moves": moves, "recruits": recruits, "scan": None}


_KIND_TO_ID: dict[str, int] = {
    "base": 0,
    "extractor": 1,
    "relay": 2,
    "choke": 3,
    "road": 4,
}


def _fast_resolve_combat(
    ua: list[int],
    ub: list[int],
    kind_id: int,
    def_side: int | None,
) -> tuple[int, list[int]]:
    """Bit-exact fast version of `_resolve_combat_pair` using integer `kind_id`."""
    ta = ua[0] + ua[1] + ua[2]
    tb = ub[0] + ub[1] + ub[2]
    if ta <= 0:
        if tb <= 0:
            return -1, [0, 0, 0]
        return 1, [ub[0], ub[1], ub[2]]
    if tb <= 0:
        return 0, [ua[0], ua[1], ua[2]]

    inv_b = 1.0 / tb
    pb0, pb1, pb2 = ub[0] * inv_b, ub[1] * inv_b, ub[2] * inv_b
    inv_a = 1.0 / ta
    pa0, pa1, pa2 = ua[0] * inv_a, ua[1] * inv_a, ua[2] * inv_a

    is_ext = kind_id == 1
    is_rc = kind_id == 2 or kind_id == 3
    is_bc = kind_id == 0 or kind_id == 3

    ea = 0.0
    if ua[0]:
        ea += ua[0] * (pb0 + 1.55 * pb1 + 0.65 * pb2 + (0.12 if (def_side != 0 and is_ext) else 0.0))
    if ua[1]:
        ea += ua[1] * (0.65 * pb0 + pb1 + 1.55 * pb2 + (0.12 if (def_side != 0 and is_rc) else 0.0))
    if ua[2]:
        ea += ua[2] * (1.55 * pb0 + 0.65 * pb1 + pb2 + (0.15 if (def_side == 0 and is_bc) else 0.0))

    eb = 0.0
    if ub[0]:
        eb += ub[0] * (pa0 + 1.55 * pa1 + 0.65 * pa2 + (0.12 if (def_side != 1 and is_ext) else 0.0))
    if ub[1]:
        eb += ub[1] * (0.65 * pa0 + pa1 + 1.55 * pa2 + (0.12 if (def_side != 1 and is_rc) else 0.0))
    if ub[2]:
        eb += ub[2] * (1.55 * pa0 + 0.65 * pa1 + pa2 + (0.15 if (def_side == 1 and is_bc) else 0.0))

    ea = round(ea, 6)
    eb = round(eb, 6)
    diff = ea - eb
    if -1e-9 <= diff <= 1e-9:
        if def_side == 0:
            w, wu, lp, wp = 0, ua, eb, ea
        elif def_side == 1:
            w, wu, lp, wp = 1, ub, ea, eb
        else:
            return -1, [0, 0, 0]
    elif diff > 0.0:
        w, wu, lp, wp = 0, ua, eb, ea
    else:
        w, wu, lp, wp = 1, ub, ea, eb

    ratio = lp / (wp if wp > 1e-9 else 1e-9)
    if ratio > 1.0:
        ratio = 1.0
    elif ratio < 0.0:
        ratio = 0.0
    sf = 1.0 - (ratio ** 1.35)
    if sf < 0.15:
        sf = 0.15
    tw = wu[0] + wu[1] + wu[2]
    tn = int(round(tw * sf))
    if tn < 1:
        tn = 1
    elif tn > tw:
        tn = tw

    scale = tn / float(tw)
    r0, r1, r2 = wu[0] * scale, wu[1] * scale, wu[2] * scale
    o0, o1, o2 = int(r0), int(r1), int(r2)
    out = [o0, o1, o2]
    rem = tn - (o0 + o1 + o2)
    if rem > 0:
        k0 = (-(r0 - o0), -wu[0], 1)
        k1 = (-(r1 - o1), -wu[1], 2)
        k2 = (-(r2 - o2), -wu[2], 0)
        if k0 <= k1 and k0 <= k2:
            ord3 = (0, 1, 2) if k1 <= k2 else (0, 2, 1)
        elif k1 <= k0 and k1 <= k2:
            ord3 = (1, 0, 2) if k0 <= k2 else (1, 2, 0)
        else:
            ord3 = (2, 0, 1) if k0 <= k1 else (2, 1, 0)
        for i in ord3:
            if rem <= 0:
                break
            if out[i] < wu[i]:
                out[i] += 1
                rem -= 1
    return w, out


def _rank_unit_counters(enemy_u: list[float] | list[int], kind_id: int, is_defending: bool) -> tuple[int, int, int]:
    """Rank unit types (0=V, 1=S, 2=B) by exact combat ratio against `enemy_u` on `kind_id`."""
    te = enemy_u[0] + enemy_u[1] + enemy_u[2]
    if te <= 1e-6:
        if is_defending and (kind_id == 0 or kind_id == 3):
            return (2, 0, 1)
        if (not is_defending) and kind_id == 1:
            return (0, 1, 2)
        if (not is_defending) and (kind_id == 2 or kind_id == 3):
            return (1, 0, 2)
        return (0, 1, 2)
    inv = 1.0 / te
    p0, p1, p2 = enemy_u[0] * inv, enemy_u[1] * inv, enemy_u[2] * inv
    is_ext = kind_id == 1
    is_rc = kind_id == 2 or kind_id == 3
    is_bc = kind_id == 0 or kind_id == 3
    en_bon = (
        (0.15 * p2 if ((not is_defending) and is_bc) else 0.0)
        + (0.12 * p0 if (is_defending and is_ext) else 0.0)
        + (0.12 * p1 if (is_defending and is_rc) else 0.0)
    )
    m0 = p0 + 1.55 * p1 + 0.65 * p2 + (0.12 if ((not is_defending) and is_ext) else 0.0)
    s0 = m0 / (p0 + 0.65 * p1 + 1.55 * p2 + en_bon + 0.05)
    m1 = 0.65 * p0 + p1 + 1.55 * p2 + (0.12 if ((not is_defending) and is_rc) else 0.0)
    s1 = m1 / (1.55 * p0 + p1 + 0.65 * p2 + en_bon + 0.05)
    m2 = 1.55 * p0 + 0.65 * p1 + p2 + (0.15 if (is_defending and is_bc) else 0.0)
    s2 = m2 / (0.65 * p0 + 1.55 * p1 + p2 + en_bon + 0.05)
    if s0 >= s1 and s0 >= s2:
        return (0, 1, 2) if s1 >= s2 else (0, 2, 1)
    if s1 >= s0 and s1 >= s2:
        return (1, 0, 2) if s0 >= s2 else (1, 2, 0)
    return (2, 0, 1) if s0 >= s1 else (2, 1, 0)


def _select_exact_force(
    avail: list[int],
    target_u: list[int],
    kind_id: int,
    def_side: int | None,
    *,
    min_surv_ratio: float = 0.60,
    extra_units: int = 0,
    send_all_if_win: bool = False,
) -> list[int] | None:
    """Choose exact counter-ordered attacking subset from `avail` that beats `target_u`."""
    ta = avail[0] + avail[1] + avail[2]
    tb = target_u[0] + target_u[1] + target_u[2]
    if ta <= 0:
        return None
    if tb <= 0:
        if send_all_if_win:
            return [avail[0], avail[1], avail[2]]
        want_n = min(ta, 1 + extra_units)
        out = [0, 0, 0]
        for ti in (0, 1, 2):
            if want_n <= 0:
                break
            tk = min(avail[ti], want_n)
            out[ti] = tk
            want_n -= tk
        return out

    w_all, _ = _fast_resolve_combat(avail, target_u, kind_id, def_side)
    if w_all != 0:
        return None
    if send_all_if_win:
        return [avail[0], avail[1], avail[2]]

    order = _rank_unit_counters(target_u, kind_id, False)
    cur = [0, 0, 0]
    best_win = [avail[0], avail[1], avail[2]]
    win_n = 0
    for _ in range(ta):
        for ti in order:
            if cur[ti] < avail[ti]:
                cur[ti] += 1
                break
        w, surv = _fast_resolve_combat(cur, target_u, kind_id, def_side)
        if w == 0:
            sent_n = cur[0] + cur[1] + cur[2]
            surv_n = surv[0] + surv[1] + surv[2]
            if win_n == 0:
                best_win = [cur[0], cur[1], cur[2]]
                win_n = sent_n
            if surv_n >= sent_n * min_surv_ratio and sent_n >= win_n + extra_units:
                return [cur[0], cur[1], cur[2]]
            best_win = [cur[0], cur[1], cur[2]]
    return best_win


class _StaticMapInfo:
    """Precomputed mirror-canonical public map structure (strictly zero hidden-garrison peeking)."""

    __slots__ = ("adj", "adj_canon", "dist", "kinds_id", "incomes", "sym", "iter_canon")

    def __init__(self, map_spec: dict[str, Any]) -> None:
        self.adj: tuple[tuple[int, ...], ...] = tuple(tuple(nb) for nb in map_spec["adj"])
        self.dist: tuple[tuple[int, ...], ...] = tuple(tuple(row) for row in map_spec["dist"])
        self.kinds_id: tuple[int, ...] = tuple(_KIND_TO_ID[n["kind"]] for n in map_spec["nodes"])
        self.incomes: tuple[int, ...] = tuple(int(n["income"]) for n in map_spec["nodes"])
        sym0 = tuple(range(NUM_NODES))
        sym1 = tuple(11 - i for i in range(NUM_NODES))
        self.sym: tuple[tuple[int, ...], tuple[int, ...]] = (sym0, sym1)
        self.iter_canon: tuple[tuple[int, ...], tuple[int, ...]] = (sym0, sym1)
        adj0 = tuple(tuple(sorted(self.adj[i], key=lambda x: sym0[x])) for i in range(NUM_NODES))
        adj1 = tuple(tuple(sorted(self.adj[i], key=lambda x: sym1[x])) for i in range(NUM_NODES))
        self.adj_canon: tuple[tuple[tuple[int, ...], ...], tuple[tuple[int, ...], ...]] = (adj0, adj1)


class _FastState:
    """Lightweight exact game state for high-speed multi-ply simultaneous search."""

    __slots__ = ("owners", "units", "aether", "vp", "turn", "done", "winner")

    def __init__(
        self,
        owners: list[int],
        units: list[list[int]],
        aether: list[int],
        vp: list[float],
        turn: int,
        done: bool = False,
        winner: int | None = None,
    ) -> None:
        self.owners = owners
        self.units = units
        self.aether = aether
        self.vp = vp
        self.turn = turn
        self.done = done
        self.winner = winner


def _supplied_mask(adj: tuple[tuple[int, ...], ...], owners: list[int], side: int) -> int:
    base = 0 if side == 0 else 11
    if owners[base] != side:
        return 0
    mask = 1 << base
    q = [base]
    qi = 0
    while qi < len(q):
        c = q[qi]
        qi += 1
        for nb in adj[c]:
            bit = 1 << nb
            if not (mask & bit) and owners[nb] == side:
                mask |= bit
                q.append(nb)
    return mask


def _compute_cut_values(
    adj: tuple[tuple[int, ...], ...],
    owners: list[int],
    kinds_id: tuple[int, ...],
    incomes: tuple[int, ...],
    side: int,
    sup_mask: int,
) -> list[float]:
    base_node = 0 if side == 0 else 11
    cut_val = [0.0] * NUM_NODES
    for i in range(NUM_NODES):
        if not ((sup_mask >> i) & 1):
            continue
        if i == base_node:
            cut_val[i] = 100.0
            continue
        vis = 1 << base_node
        q = [base_node]
        qi = 0
        while qi < len(q):
            c = q[qi]
            qi += 1
            for nb in adj[c]:
                if nb != i:
                    bit = 1 << nb
                    if not (vis & bit) and owners[nb] == side:
                        vis |= bit
                        q.append(nb)
        lost_mask = sup_mask & (~vis) & (~(1 << i))
        if lost_mask:
            lost = 0.0
            for j in range(NUM_NODES):
                if (lost_mask >> j) & 1:
                    lost += incomes[j] * 1.65 + (4.5 if kinds_id[j] == 1 else 1.5)
            cut_val[i] = lost
    return cut_val


# Compact internal action format:
#   (moves: tuple[(src, dst, v, s, b), ...], recruits: tuple[(nid, v, s, b), ...], scan: int | None)
_CompactAction = tuple[
    tuple[tuple[int, int, int, int, int], ...],
    tuple[tuple[int, int, int, int], ...],
    int | None,
]


def _compact_to_dict(act: _CompactAction) -> dict[str, Any]:
    return {
        "moves": [{"from": s, "to": d, "units": [u0, u1, u2]} for s, d, u0, u1, u2 in act[0]],
        "recruits": [{"node": nid, "units": [u0, u1, u2]} for nid, u0, u1, u2 in act[1]],
        "scan": act[2],
    }


def _step_fast(
    st: _FastState,
    act0: _CompactAction,
    act1: _CompactAction,
    smap: _StaticMapInfo,
) -> _FastState:
    """Bit-exact fast simultaneous turn transition mirroring `AetherFrontState.step`."""
    if st.done:
        return st
    adj = smap.adj
    kinds_id = smap.kinds_id
    incomes = smap.incomes
    owners0 = st.owners
    units0 = st.units
    aeth = [st.aether[0], st.aether[1]]
    vp = [st.vp[0], st.vp[1]]
    acts = (act0, act1)

    sup_m = (_supplied_mask(adj, owners0, 0), _supplied_mask(adj, owners0, 1))
    st0 = [[units0[i][0], units0[i][1], units0[i][2]] if owners0[i] == 0 else [0, 0, 0] for i in range(NUM_NODES)]
    st1 = [[units0[i][0], units0[i][1], units0[i][2]] if owners0[i] == 1 else [0, 0, 0] for i in range(NUM_NODES)]
    sp0 = [[0, 0, 0] for _ in range(NUM_NODES)]
    sp1 = [[0, 0, 0] for _ in range(NUM_NODES)]
    staying = (st0, st1)
    spawned = (sp0, sp1)

    for p in (0, 1):
        moves_p, recs_p, scan_p = acts[p]
        if scan_p is not None and 0 <= scan_p < NUM_NODES and aeth[p] >= SCAN_COST:
            aeth[p] -= SCAN_COST
        sm = sup_m[p]
        base_p = 0 if p == 0 else 11
        r_used = [0] * NUM_NODES
        sp_p = spawned[p]
        for nid, u0, u1, u2 in recs_p:
            if not ((sm >> nid) & 1):
                continue
            cap = BASE_RECRUIT_CAP if nid == base_p else FORWARD_RECRUIT_CAP
            for ti, cnt in ((0, u0), (1, u1), (2, u2)):
                if cnt > 0:
                    tk = min(cnt, cap - r_used[nid], aeth[p] // UNIT_COST)
                    if tk > 0:
                        sp_p[nid][ti] += tk
                        r_used[nid] += tk
                        aeth[p] -= tk * UNIT_COST

    em0: dict[tuple[int, int], list[int]] = {}
    em1: dict[tuple[int, int], list[int]] = {}
    ems = (em0, em1)
    for p in (0, 1):
        st_p = staying[p]
        em_p = ems[p]
        for s, d, u0, u1, u2 in acts[p][0]:
            ss = st_p[s]
            t0 = u0 if u0 < ss[0] else ss[0]
            t1 = u1 if u1 < ss[1] else ss[1]
            t2 = u2 if u2 < ss[2] else ss[2]
            if t0 + t1 + t2 > 0:
                ss[0] -= t0
                ss[1] -= t1
                ss[2] -= t2
                k = (s, d)
                prev = em_p.get(k)
                if prev is None:
                    em_p[k] = [t0, t1, t2]
                else:
                    prev[0] += t0
                    prev[1] += t1
                    prev[2] += t2

    ar0 = [[0, 0, 0] for _ in range(NUM_NODES)]
    ar1 = [[0, 0, 0] for _ in range(NUM_NODES)]
    handled: set[tuple[int, int]] = set()
    for (u, v), u0_e in em0.items():
        if (v, u) in em1:
            u1_e = em1[(v, u)]
            handled.add((v, u))
            w, sv = _fast_resolve_combat(u0_e, u1_e, 4, None)
            if w == 0:
                a = ar0[v]
                a[0] += sv[0]; a[1] += sv[1]; a[2] += sv[2]
            elif w == 1:
                a = ar1[u]
                a[0] += sv[0]; a[1] += sv[1]; a[2] += sv[2]
        else:
            a = ar0[v]
            a[0] += u0_e[0]; a[1] += u0_e[1]; a[2] += u0_e[2]
    for (u, v), u1_e in em1.items():
        if (u, v) not in handled:
            a = ar1[v]
            a[0] += u1_e[0]; a[1] += u1_e[1]; a[2] += u1_e[2]

    n_own = list(owners0)
    n_u: list[list[int]] = [[0, 0, 0] for _ in range(NUM_NODES)]
    for i in range(NUM_NODES):
        kid = kinds_id[i]
        oo = owners0[i]
        f0 = [st0[i][0] + sp0[i][0] + ar0[i][0], st0[i][1] + sp0[i][1] + ar0[i][1], st0[i][2] + sp0[i][2] + ar0[i][2]]
        f1 = [st1[i][0] + sp1[i][0] + ar1[i][0], st1[i][1] + sp1[i][1] + ar1[i][1], st1[i][2] + sp1[i][2] + ar1[i][2]]
        h0 = (f0[0] + f0[1] + f0[2]) > 0
        h1 = (f1[0] + f1[1] + f1[2]) > 0
        fn = units0[i]
        hn = (oo == -1) and ((fn[0] + fn[1] + fn[2]) > 0)
        if h0 and h1:
            ds = 0 if oo == 0 else (1 if oo == 1 else None)
            w, sv = _fast_resolve_combat(f0, f1, kid, ds)
            if w == -1:
                n_own[i] = oo
                n_u[i] = [fn[0], fn[1], fn[2]] if hn else [0, 0, 0]
            elif hn:
                w2, s2 = _fast_resolve_combat(sv, fn, kid, 1)
                n_own[i], n_u[i] = (w, s2) if w2 == 0 else (-1, s2)
            else:
                n_own[i], n_u[i] = w, sv
        elif h0:
            if hn:
                w2, s2 = _fast_resolve_combat(f0, fn, kid, 1)
                n_own[i], n_u[i] = (0, s2) if w2 == 0 else (-1, s2)
            else:
                n_own[i], n_u[i] = 0, f0
        elif h1:
            if hn:
                w2, s2 = _fast_resolve_combat(f1, fn, kid, 1)
                n_own[i], n_u[i] = (1, s2) if w2 == 0 else (-1, s2)
            else:
                n_own[i], n_u[i] = 1, f1
        else:
            n_own[i] = oo
            n_u[i] = [fn[0], fn[1], fn[2]] if oo == -1 else [0, 0, 0]

    n_turn = st.turn + 1
    for p in (0, 1):
        sm = _supplied_mask(adj, n_own, p)
        inc = 0
        vpg = 0.0
        for i in range(NUM_NODES):
            if n_own[i] != p:
                continue
            is_s = (sm >> i) & 1
            bi = incomes[i]
            inc += bi if is_s else (bi >> 1)
            kid = kinds_id[i]
            if kid == 1:
                vpg += 3.0 if is_s else 2.0
            elif kid == 2 or (kid == 3 and bi >= 2):
                vpg += 2.0
            else:
                vpg += 1.0
        na = aeth[p] + inc
        aeth[p] = MAX_AETHER if na > MAX_AETHER else na
        vp[p] = round(vp[p] + vpg, 3)

    p0k = n_own[11] == 0
    p1k = n_own[0] == 1
    done = False
    winner: int | None = None
    if p0k and not p1k:
        done, winner = True, 0
    elif p1k and not p0k:
        done, winner = True, 1
    elif (p0k and p1k) or n_turn >= MAX_TURNS:
        done = True
        o0 = o1 = u0_t = u1_t = 0
        for i in range(NUM_NODES):
            if n_own[i] == 0:
                o0 += 1
                u0_t += n_u[i][0] + n_u[i][1] + n_u[i][2]
            elif n_own[i] == 1:
                o1 += 1
                u1_t += n_u[i][0] + n_u[i][1] + n_u[i][2]
        s0 = round(vp[0] + 4.0 * o0 + 1.5 * u0_t + 0.2 * aeth[0], 4)
        s1 = round(vp[1] + 4.0 * o1 + 1.5 * u1_t + 0.2 * aeth[1], 4)
        winner = -1 if abs(s0 - s1) <= 1e-6 else (0 if s0 > s1 else 1)

    return _FastState(n_own, n_u, aeth, vp, n_turn, done, winner)


def _eval_fast_state(st: _FastState, me: int, smap: _StaticMapInfo) -> float:
    """Universal multi-phase positional, economic, Lanchester, and endgame evaluator."""
    opp = 1 - me
    if st.done:
        if st.winner == me:
            if st.turn < MAX_TURNS:
                return 10000.0 + (MAX_TURNS - st.turn) * 15.0
            o_me = o_op = u_me = u_op = 0
            for i in range(NUM_NODES):
                if st.owners[i] == me:
                    o_me += 1
                    u_me += st.units[i][0] + st.units[i][1] + st.units[i][2]
                elif st.owners[i] == opp:
                    o_op += 1
                    u_op += st.units[i][0] + st.units[i][1] + st.units[i][2]
            s_diff = (st.vp[me] - st.vp[opp]) + 4.0 * (o_me - o_op) + 1.5 * (u_me - u_op) + 0.2 * (st.aether[me] - st.aether[opp])
            return 5000.0 + 35.0 * s_diff
        if st.winner == opp:
            if st.turn < MAX_TURNS:
                return -10000.0 - (MAX_TURNS - st.turn) * 15.0
            o_me = o_op = u_me = u_op = 0
            for i in range(NUM_NODES):
                if st.owners[i] == me:
                    o_me += 1
                    u_me += st.units[i][0] + st.units[i][1] + st.units[i][2]
                elif st.owners[i] == opp:
                    o_op += 1
                    u_op += st.units[i][0] + st.units[i][1] + st.units[i][2]
            s_diff = (st.vp[me] - st.vp[opp]) + 4.0 * (o_me - o_op) + 1.5 * (u_me - u_op) + 0.2 * (st.aether[me] - st.aether[opp])
            return -5000.0 + 35.0 * s_diff
        return 0.0

    adj = smap.adj
    kinds_id = smap.kinds_id
    incomes = smap.incomes
    dist = smap.dist
    owners = st.owners
    units = st.units
    my_base = 0 if me == 0 else 11
    en_base = 11 if me == 0 else 0

    rem = MAX_TURNS - st.turn
    if rem < 1:
        rem = 1
    sm_me = _supplied_mask(adj, owners, me)
    sm_op = _supplied_mask(adj, owners, opp)

    # Exact horizon weights: smooth transition to exact Turn-24 victory_score as rem -> 0
    vp_h = float(rem) if rem <= 4 else (4.0 + 0.56 * min(rem - 4, 8))
    inc_h = 0.0 if rem <= 1 else (0.50 * min(rem - 1, 9))
    u_base_val = 1.5 + 0.72 * min(1.0, rem / 10.0)

    sc = st.vp[me] - st.vp[opp]
    my_tot = [0, 0, 0]
    en_tot = [0, 0, 0]
    my_inc = 0
    en_inc = 0

    for i in range(NUM_NODES):
        o = owners[i]
        if o == -1:
            continue
        sgn = 1.0 if o == me else -1.0
        is_s = ((sm_me >> i) & 1) if o == me else ((sm_op >> i) & 1)
        kid = kinds_id[i]
        bi = incomes[i]
        inc_eff = bi if is_s else (bi >> 1)
        if o == me:
            my_inc += inc_eff
        else:
            en_inc += inc_eff

        if kid == 1:
            vpg = 3.0 if is_s else 2.0
        elif kid == 2 or (kid == 3 and bi >= 2):
            vpg = 2.0
        else:
            vpg = 1.0

        nv = 4.0 + vpg * vp_h + inc_eff * inc_h
        if kid == 2 and rem >= 5:
            nv += 4.2 if rem >= 12 else 2.0
        if is_s and rem >= 4:
            # Forward recruiting hub value when adjacent to non-friendly territory
            for nb in adj[i]:
                if owners[nb] != o:
                    nv += 1.6
                    break

        ui = units[i]
        un = ui[0] + ui[1] + ui[2]
        if o == me:
            my_tot[0] += ui[0]; my_tot[1] += ui[1]; my_tot[2] += ui[2]
            d_goal = dist[i][en_base]
        else:
            en_tot[0] += ui[0]; en_tot[1] += ui[1]; en_tot[2] += ui[2]
            d_goal = dist[i][my_base]

        uv = un * u_base_val
        if rem >= 3 and un > 0:
            if d_goal <= 2:
                uv += un * (0.20 * (3 - d_goal))
            if un >= 4:
                # Lanchester-1.35 concentration value (cohesive stacks out-trade scattered crumbs)
                c_un = un if un < 11 else 11
                uv += 0.24 * (c_un - 3)
        sc += sgn * (nv + uv)

    ae_w = 0.20 + 0.14 * min(1.0, rem / 12.0)
    sc += ae_w * (st.aether[me] - st.aether[opp])

    # Global triangle matchup advantage
    mt_n = my_tot[0] + my_tot[1] + my_tot[2]
    et_n = en_tot[0] + en_tot[1] + en_tot[2]
    if rem >= 3 and mt_n >= 3 and et_n >= 3:
        inv_e = 1.0 / et_n
        inv_m = 1.0 / mt_n
        pe0, pe1, pe2 = en_tot[0] * inv_e, en_tot[1] * inv_e, en_tot[2] * inv_e
        pm0, pm1, pm2 = my_tot[0] * inv_m, my_tot[1] * inv_m, my_tot[2] * inv_m
        em = (
            pm0 * (pe0 + 1.55 * pe1 + 0.65 * pe2)
            + pm1 * (0.65 * pe0 + pe1 + 1.55 * pe2)
            + pm2 * (1.55 * pe0 + 0.65 * pe1 + pe2)
        )
        ee = (
            pe0 * (pm0 + 1.55 * pm1 + 0.65 * pm2)
            + pe1 * (0.65 * pm0 + pm1 + 1.55 * pm2)
            + pe2 * (1.55 * pm0 + 0.65 * pm1 + pm2)
        )
        tri_ratio = em / (ee if ee > 1e-6 else 1e-6)
        tri_adv = (tri_ratio - 1.0) * 14.0
        if tri_adv > 9.0:
            tri_adv = 9.0
        elif tri_adv < -9.0:
            tri_adv = -9.0
        sc += tri_adv

    # Symmetric exact Home Base lethal threat assessment
    for side_chk, base_n, foe_s, side_aeth, side_inc, sgn_pen in (
        (me, my_base, opp, st.aether[me], my_inc, -1.0),
        (opp, en_base, me, st.aether[opp], en_inc, 0.72),
    ):
        adj_foe = [0, 0, 0]
        for nb in adj[base_n]:
            if owners[nb] == foe_s:
                unb = units[nb]
                adj_foe[0] += unb[0]; adj_foe[1] += unb[1]; adj_foe[2] += unb[2]
        af_n = adj_foe[0] + adj_foe[1] + adj_foe[2]
        if af_n > 0:
            bu = units[base_n]
            max_r = min(4, side_aeth // UNIT_COST)
            ord_def = _rank_unit_counters(adj_foe, 0, True)
            def_est = [bu[0], bu[1], bu[2]]
            def_est[ord_def[0]] += max_r
            w_b, _ = _fast_resolve_combat(adj_foe, def_est, 0, 1)
            if w_b == 0:
                sc += sgn_pen * (165.0 + 22.0 * af_n)
            elif af_n >= (bu[0] + bu[1] + bu[2] + max_r):
                sc += sgn_pen * (18.0 + 4.0 * af_n)
        elif side_chk == me and rem >= 2:
            # 2-hop base-snipe risk detection
            bu = units[my_base]
            if bu[0] + bu[1] + bu[2] < 2:
                for nb in adj[my_base]:
                    if owners[nb] == me and (units[nb][0] + units[nb][1] + units[nb][2]) <= 2:
                        en2 = 0
                        for nb2 in adj[nb]:
                            if owners[nb2] == opp:
                                en2 += units[nb2][0] + units[nb2][1] + units[nb2][2]
                        if en2 >= 6:
                            sc -= 14.0
                            break

    return sc


def _solve_2x2_zero_sum(m00: float, m01: float, m10: float, m11: float) -> float:
    """Exact closed-form zero-sum Nash game value for a 2x2 payoff matrix."""
    # Check pure saddle points first
    r0_min = m00 if m00 <= m01 else m01
    r1_min = m10 if m10 <= m11 else m11
    maximin = r0_min if r0_min >= r1_min else r1_min
    c0_max = m00 if m00 >= m10 else m10
    c1_max = m01 if m01 >= m11 else m11
    minimax = c0_max if c0_max <= c1_max else c1_max
    if abs(minimax - maximin) <= 1e-9:
        return maximin
    denom = (m00 + m11) - (m01 + m10)
    if abs(denom) <= 1e-9:
        return 0.5 * (maximin + minimax)
    v = (m00 * m11 - m01 * m10) / denom
    if v < maximin:
        return maximin
    if v > minimax:
        return minimax
    return v


def _solve_zero_sum_nash(
    matrix: list[list[float]],
    n_iters: int = 64,
) -> tuple[list[float], list[float], float]:
    """Solve 2-player zero-sum Nash equilibrium `(p*, q*, value)` via linear-averaged RM+."""
    m = len(matrix)
    n = len(matrix[0]) if m > 0 else 0
    if m == 0 or n == 0:
        return [], [], 0.0
    if m == 1:
        best_j = min(range(n), key=lambda j: matrix[0][j])
        q = [0.0] * n
        q[best_j] = 1.0
        return [1.0], q, matrix[0][best_j]
    if n == 1:
        best_i = max(range(m), key=lambda i: matrix[i][0])
        p = [0.0] * m
        p[best_i] = 1.0
        return p, [1.0], matrix[best_i][0]

    # Pure saddle-point fast check
    row_mins = [min(row) for row in matrix]
    col_maxs = [max(matrix[i][j] for i in range(m)) for j in range(n)]
    best_i = max(range(m), key=lambda i: row_mins[i])
    best_j = min(range(n), key=lambda j: col_maxs[j])
    if abs(row_mins[best_i] - col_maxs[best_j]) <= 1e-7:
        p = [0.0] * m
        q = [0.0] * n
        p[best_i] = 1.0
        q[best_j] = 1.0
        return p, q, row_mins[best_i]

    lo = min(row_mins)
    hi = max(col_maxs)
    span = hi - lo
    if span <= 1e-9:
        return [1.0 / m] * m, [1.0 / n] * n, lo

    inv_span = 1.0 / span
    nm = [[(matrix[i][j] - lo) * inv_span for j in range(n)] for i in range(m)]

    r_row = [0.0] * m
    r_col = [0.0] * n
    sum_p = [0.0] * m
    sum_q = [0.0] * n
    inv_m = 1.0 / m
    inv_n = 1.0 / n

    for t in range(1, n_iters + 1):
        sr = sum(r_row)
        p = [x / sr for x in r_row] if sr > 1e-12 else [inv_m] * m
        sc = sum(r_col)
        q = [x / sc for x in r_col] if sc > 1e-12 else [inv_n] * n

        u_row = [sum(nm[i][j] * q[j] for j in range(n)) for i in range(m)]
        v = sum(p[i] * u_row[i] for i in range(m))
        u_col = [sum(p[i] * nm[i][j] for i in range(m)) for j in range(n)]

        for i in range(m):
            val_r = r_row[i] + (u_row[i] - v)
            r_row[i] = val_r if val_r > 0.0 else 0.0
            sum_p[i] += t * p[i]
        for j in range(n):
            val_c = r_col[j] + (v - u_col[j])
            r_col[j] = val_c if val_c > 0.0 else 0.0
            sum_q[j] += t * q[j]

    tp = sum(sum_p)
    tq = sum(sum_q)
    p_star = [x / tp for x in sum_p] if tp > 1e-12 else [inv_m] * m
    q_star = [x / tq for x in sum_q] if tq > 1e-12 else [inv_n] * n
    game_val = sum(p_star[i] * sum(matrix[i][j] * q_star[j] for j in range(n)) for i in range(m))
    return p_star, q_star, game_val


class _ApexBeliefFilter:
    """Strict fog-of-war Bayesian belief filter with mirror symmetry & VP-delta inference."""

    def __init__(self, smap: _StaticMapInfo, me: int, prior_mix: list[float] | None = None) -> None:
        self.smap = smap
        self.me = me
        self.opp = 1 - me
        self.my_base = 0 if me == 0 else 11
        self.en_base = 11 if me == 0 else 0
        self.owner: list[int] = [-1] * NUM_NODES
        self.owner[self.my_base] = self.me
        self.owner[self.en_base] = self.opp

        # Public neutral priors (updated strictly from visible obs + legal mirror symmetry)
        self.neutral_prior: list[list[int]] = [[0, 0, 0] for _ in range(NUM_NODES)]
        for i in range(NUM_NODES):
            if i == self.my_base or i == self.en_base:
                continue
            kid = smap.kinds_id[i]
            if kid == 1:
                self.neutral_prior[i] = [1, 1, 1] if smap.incomes[i] >= 5 else [1, 0, 0]
            elif kid == 2:
                self.neutral_prior[i] = [0, 0, 1]
            elif kid == 3:
                self.neutral_prior[i] = [1, 1, 0] if smap.incomes[i] >= 2 else [0, 1, 0]

        self.units: list[list[int]] = [list(u) for u in self.neutral_prior]
        self.units[self.my_base] = [2, 2, 2]
        self.units[self.en_base] = [2, 2, 2]
        self.last_seen: list[int] = [0] * NUM_NODES
        self.en_comp_ema: list[float] = list(prior_mix) if prior_mix is not None else [2.0, 2.0, 2.0]
        self.en_aether_est: int = START_AETHER
        self.prev_en_vp: float = 0.0
        self.last_en_vp_gain: float = 0.0
        self.en_est_total_units: float = 6.0

    def update(self, obs: dict[str, Any]) -> int:
        """Update belief from `obs` and return 12-bit visibility mask."""
        turn = int(obs["turn"])
        nodes = obs["nodes"]
        my = self.me
        opp = self.opp
        vis_mask = 0
        vis_en_tot = [0, 0, 0]
        vis_en_count = 0

        # 1) Incorporate combat reports (exact enemy force compositions + combat attrition)
        combat_en_before = 0
        combat_en_est_loss = 0.0
        for c in obs.get("last_combats", ()):
            eb = c.get("enemy_before")
            if eb and (eb[0] + eb[1] + eb[2]) > 0:
                es = eb[0] + eb[1] + eb[2]
                combat_en_before += es
                if c.get("winner") == my:
                    combat_en_est_loss += float(es)
                elif c.get("winner") == -1:
                    combat_en_est_loss += float(es)
                else:
                    combat_en_est_loss += 0.35 * float(es)
                self.en_comp_ema[0] = 0.72 * self.en_comp_ema[0] + 0.28 * eb[0] * 1.8
                self.en_comp_ema[1] = 0.72 * self.en_comp_ema[1] + 0.28 * eb[1] * 1.8
                self.en_comp_ema[2] = 0.72 * self.en_comp_ema[2] + 0.28 * eb[2] * 1.8

        # 2) Exact visible node updates + legal mirror-symmetry learning for neutral garrisons
        for nd in nodes:
            i = nd["id"]
            if nd["visible"]:
                vis_mask |= 1 << i
                own = int(nd["owner"])
                self.owner[i] = own
                self.last_seen[i] = turn
                if own == my:
                    u = nd["my_units"]
                    self.units[i] = [u[0], u[1], u[2]]
                elif own == opp:
                    u = nd["enemy_units"]
                    self.units[i] = [u[0], u[1], u[2]]
                    vis_en_tot[0] += u[0]; vis_en_tot[1] += u[1]; vis_en_tot[2] += u[2]
                    vis_en_count += u[0] + u[1] + u[2]
                else:
                    nu = nd["neutral_units"]
                    u_n = [nu[0], nu[1], nu[2]] if nu is not None else [0, 0, 0]
                    self.units[i] = u_n
                    if turn <= 2:
                        mi = 11 - i
                        self.neutral_prior[i] = list(u_n)
                        self.neutral_prior[mi] = list(u_n)
                        if not nodes[mi]["visible"] and self.owner[mi] == -1:
                            self.units[mi] = list(u_n)

        if vis_en_count > 0:
            self.en_comp_ema[0] = 0.84 * self.en_comp_ema[0] + 0.16 * vis_en_tot[0]
            self.en_comp_ema[1] = 0.84 * self.en_comp_ema[1] + 0.16 * vis_en_tot[1]
            self.en_comp_ema[2] = 0.84 * self.en_comp_ema[2] + 0.16 * vis_en_tot[2]

        en_vp = float(obs["enemy_vp"])
        dvp = max(0.0, en_vp - self.prev_en_vp)
        self.prev_en_vp = en_vp
        self.last_en_vp_gain = dvp

        # 3) Exact Enemy VP-Delta decomposition -> infer unseen enemy territorial captures!
        if turn >= 1:
            kinds_id = self.smap.kinds_id
            incomes = self.smap.incomes
            dist_eb = self.smap.dist[self.en_base]

            # Compute VP accounted for by already-known visible enemy nodes
            vis_en_vp = 0.0
            for i in range(NUM_NODES):
                if ((vis_mask >> i) & 1) and self.owner[i] == opp:
                    kid = kinds_id[i]
                    vis_en_vp += 3.0 if kid == 1 else (2.0 if (kid == 2 or (kid == 3 and incomes[i] >= 2)) else 1.0)
            hidden_vp_need = max(0.0, dvp - vis_en_vp)

            # Enemy base is always owned unless visible otherwise
            if not ((vis_mask >> self.en_base) & 1):
                self.owner[self.en_base] = opp
                hidden_vp_need = max(0.0, hidden_vp_need - 1.0)

            # Canonical enemy expansion order on hidden nodes
            en_near = 10 if my == 0 else 1
            en_rel = 9 if my == 0 else 2
            en_ichk = 8 if my == 0 else 3
            en_flk = 6 if my == 0 else 5
            en_mchk = 7 if my == 0 else 4
            opp_flk = 5 if my == 0 else 6
            opp_mchk = 4 if my == 0 else 7

            # Account for hidden nodes already believed owned by enemy
            already_hidden_vp = 0.0
            for i in range(NUM_NODES):
                if i != self.en_base and not ((vis_mask >> i) & 1) and self.owner[i] == opp:
                    kid = kinds_id[i]
                    already_hidden_vp += 3.0 if kid == 1 else (2.0 if (kid == 2 or (kid == 3 and incomes[i] >= 2)) else 1.0)

            extra_vp = hidden_vp_need - already_hidden_vp
            if extra_vp > 0.5:
                expand_order = (
                    (en_near, 1),
                    (en_rel, 1),
                    (en_ichk, 1),
                    (en_flk, 2),
                    (en_mchk, 2),
                    (opp_flk, 3),
                    (opp_mchk, 3),
                )
                for nid, min_t in expand_order:
                    if extra_vp <= 0.5:
                        break
                    if turn < min_t or ((vis_mask >> nid) & 1) or self.owner[nid] == opp:
                        continue
                    kid = kinds_id[nid]
                    nvp = 3.0 if kid == 1 else (2.0 if (kid == 2 or (kid == 3 and incomes[nid] >= 2)) else 1.0)
                    if extra_vp + 0.5 >= nvp:
                        self.owner[nid] = opp
                        extra_vp -= nvp

            # Estimate enemy economy & total army conservation
            est_inc = 0
            en_sup = _supplied_mask(self.smap.adj, self.owner, opp)
            for i in range(NUM_NODES):
                if self.owner[i] == opp:
                    bi = incomes[i]
                    est_inc += bi if ((en_sup >> i) & 1) else (bi >> 1)
            est_spent_units = min(6, self.en_aether_est // UNIT_COST)
            self.en_aether_est = min(MAX_AETHER, max(0, self.en_aether_est - est_spent_units * UNIT_COST + est_inc))
            self.en_est_total_units = max(
                float(vis_en_count),
                min(28.0, self.en_est_total_units + est_spent_units - combat_en_est_loss),
            )

            # Populate realistic MAP unit counts on unseen enemy-owned nodes
            s_ema = self.en_comp_ema[0] + self.en_comp_ema[1] + self.en_comp_ema[2]
            if s_ema <= 0.1:
                s_ema = 3.0
            pmix = [self.en_comp_ema[0] / s_ema, self.en_comp_ema[1] / s_ema, self.en_comp_ema[2] / s_ema]

            hidden_en_nodes = [i for i in range(NUM_NODES) if not ((vis_mask >> i) & 1) and self.owner[i] == opp]
            if hidden_en_nodes:
                missing = max(len(hidden_en_nodes), int(round(self.en_est_total_units)) - vis_en_count)
                weights_h = []
                for nid in hidden_en_nodes:
                    w = 1.5
                    if nid == self.en_base:
                        w = 3.2 if turn < 10 else 2.2
                    elif kinds_id[nid] == 1:
                        w = 2.8 if incomes[nid] >= 5 else 2.0
                    elif any(self.owner[nb] != opp for nb in self.smap.adj[nid]):
                        w = 2.6
                    w += max(0, 3 - dist_eb[nid]) * 0.25
                    weights_h.append(w)
                sw = sum(weights_h)
                for idx_h, nid in enumerate(hidden_en_nodes):
                    est_cnt = max(1, min(9, int(round(missing * (weights_h[idx_h] / sw)))))
                    self.units[nid] = _pick_recruit_units(est_cnt, pmix)

        return vis_mask

    def build_particles(self, obs: dict[str, Any], vis_mask: int, max_particles: int = 3) -> list[tuple[float, _FastState]]:
        """Construct weighted determinized `_FastState` belief particles consistent with `obs`."""
        turn = int(obs["turn"])
        my = self.me
        opp = self.opp
        aeth0 = [int(obs["my_aether"]), self.en_aether_est] if my == 0 else [self.en_aether_est, int(obs["my_aether"])]
        vp0 = [float(obs["my_vp"]), float(obs["enemy_vp"])] if my == 0 else [float(obs["enemy_vp"]), float(obs["my_vp"])]

        p0_st = _FastState(
            list(self.owner),
            [[u[0], u[1], u[2]] for u in self.units],
            list(aeth0),
            list(vp0),
            turn,
        )
        if turn == 0 or max_particles <= 1:
            return [(1.0, p0_st)]

        hidden_en = [i for i in range(NUM_NODES) if not ((vis_mask >> i) & 1) and self.owner[i] == opp]
        if len(hidden_en) <= 1:
            return [(1.0, p0_st)]

        s_ema = self.en_comp_ema[0] + self.en_comp_ema[1] + self.en_comp_ema[2]
        pmix = [x / s_ema for x in self.en_comp_ema] if s_ema > 0.1 else [0.34, 0.33, 0.33]
        dist_mb = self.smap.dist[self.my_base]

        # Particle 1: Aggressive Front/Flank Ambush hypothesis (unseen forces massed toward us)
        u1 = [[u[0], u[1], u[2]] for u in self.units]
        pool1 = sum(u1[nid][0] + u1[nid][1] + u1[nid][2] for nid in hidden_en) + 1
        w_agg = [max(0.5, 5.0 - dist_mb[nid]) + (1.8 if self.smap.kinds_id[nid] == 1 else 0.0) for nid in hidden_en]
        sw1 = sum(w_agg)
        for k_i, nid in enumerate(hidden_en):
            cnt = max(1, min(10, int(round(pool1 * (w_agg[k_i] / sw1)))))
            u1[nid] = _pick_recruit_units(cnt, pmix)
        ae1 = list(aeth0)
        ae1[opp] = min(MAX_AETHER, ae1[opp] + 3)
        p1_st = _FastState(list(self.owner), u1, ae1, list(vp0), turn)

        if max_particles == 2:
            return [(0.62, p0_st), (0.38, p1_st)]

        # Particle 2: Defensive / Guarded-Base hypothesis (heavier defense on base + extractors)
        u2 = [[u[0], u[1], u[2]] for u in self.units]
        pool2 = max(len(hidden_en), pool1 - 1)
        w_def = [
            (4.2 if nid == self.en_base else (2.8 if self.smap.kinds_id[nid] == 1 else 1.2))
            for nid in hidden_en
        ]
        sw2 = sum(w_def)
        for k_i, nid in enumerate(hidden_en):
            cnt = max(1, min(9, int(round(pool2 * (w_def[k_i] / sw2)))))
            u2[nid] = _pick_recruit_units(cnt, pmix)
        p2_st = _FastState(list(self.owner), u2, list(aeth0), list(vp0), turn)

        return [(0.52, p0_st), (0.30, p1_st), (0.18, p2_st)]


def _compile_elite_plan(
    owners: list[int],
    units: list[list[int]],
    my_aether: int,
    en_aether: int,
    turn: int,
    side: int,
    smap: _StaticMapInfo,
    en_comp: list[float],
    mode: str,
    *,
    vis_mask: int = 0xFFF,
    focus_node: int = -1,
    is_g2: bool = False,
    hard_counter: bool = False,
    compute_cuts: bool = True,
    std_open: bool = False,
) -> _CompactAction:
    """Compile a mirror-symmetric, combat-exact strategic plan for `side` in `mode`."""
    my = side
    opp = 1 - side
    my_base = 0 if my == 0 else 11
    en_base = 11 if my == 0 else 0
    adj = smap.adj_canon[my]
    dist = smap.dist
    kinds_id = smap.kinds_id
    incomes = smap.incomes
    sym = smap.sym[my]
    iter_nodes = smap.iter_canon[my]
    rem_turns = MAX_TURNS - turn
    if rem_turns < 1:
        rem_turns = 1

    sup_my = _supplied_mask(smap.adj, owners, my)
    if compute_cuts:
        sup_en = _supplied_mask(smap.adj, owners, opp)
        my_cut = _compute_cut_values(smap.adj, owners, kinds_id, incomes, my, sup_my)
        en_cut = _compute_cut_values(smap.adj, owners, kinds_id, incomes, opp, sup_en)
    else:
        my_cut = [0.0] * NUM_NODES
        en_cut = [0.0] * NUM_NODES

    en_adj = [[0, 0, 0] for _ in range(NUM_NODES)]
    for i in range(NUM_NODES):
        e0 = e1 = e2 = 0
        for nb in adj[i]:
            if owners[nb] == opp:
                unb = units[nb]
                e0 += unb[0]; e1 += unb[1]; e2 += unb[2]
        en_adj[i][0] = e0; en_adj[i][1] = e1; en_adj[i][2] = e2

    avail = [[units[i][0], units[i][1], units[i][2]] if owners[i] == my else [0, 0, 0] for i in range(NUM_NODES)]
    reserved = [[0, 0, 0] for _ in range(NUM_NODES)]
    incoming = [[0, 0, 0] for _ in range(NUM_NODES)]
    moves_map: dict[tuple[int, int], list[int]] = {}
    planned_rec = [[0, 0, 0] for _ in range(NUM_NODES)]
    max_rec = my_aether // UNIT_COST
    rec_left = max_rec

    def add_move(src: int, dst: int, u: list[int]) -> None:
        if u[0] + u[1] + u[2] <= 0:
            return
        avail[src][0] -= u[0]; avail[src][1] -= u[1]; avail[src][2] -= u[2]
        incoming[dst][0] += u[0]; incoming[dst][1] += u[1]; incoming[dst][2] += u[2]
        k = (src, dst)
        prev = moves_map.get(k)
        if prev is None:
            moves_map[k] = [u[0], u[1], u[2]]
        else:
            prev[0] += u[0]; prev[1] += u[1]; prev[2] += u[2]

    # --- COMPUTE STRATEGIC NODE VALUES ---
    eff_t = rem_turns if rem_turns < 12 else 12
    inc_t = (rem_turns - 1) if rem_turns < 11 else 10
    nval = [0.0] * NUM_NODES
    for i in range(NUM_NODES):
        if i == en_base:
            nval[i] = 320.0 if mode == "BASE_ASSAULT" else 285.0
            continue
        if i == my_base:
            nval[i] = 295.0
            continue
        kid = kinds_id[i]
        inc = incomes[i]
        own = owners[i]
        if kid == 1:
            v = 3.0 * eff_t * 0.56 + inc * (0.56 * inc_t) + 4.0
            if inc >= 5:
                v += 24.0 if rem_turns >= 6 else 7.5
        elif kid == 2:
            v = 2.0 * eff_t * 0.56 + inc * 0.36 * inc_t + (10.5 if rem_turns >= 10 else (4.2 if rem_turns >= 4 else 1.0)) + 4.0
        else:
            vp_r = 2.0 if inc >= 2 else 1.0
            v = vp_r * eff_t * 0.56 + inc * 0.36 * inc_t + 4.0
            if dist[i][en_base] <= 2:
                v += 5.5 if rem_turns >= 4 else 1.5

        if own == opp:
            v = v * 1.78 + en_cut[i] * 1.40 + 4.5
        elif own == my:
            v = v * 1.25 + my_cut[i] * 1.40

        if rem_turns <= 4:
            vp_end = (3.0 if kid == 1 else (2.0 if (kid == 2 or (kid == 3 and inc >= 2)) else 1.0)) * rem_turns
            end_v = (4.0 + vp_end) * (2.0 if own == opp else 1.0)
            v = 0.18 * v + 0.82 * end_v

        if mode == "TEMPO_FLANK":
            if kid == 1 and inc >= 5:
                v *= 1.52
            elif own == opp:
                v *= 1.20
        elif mode == "CENTER_CRUSH":
            if kid == 3:
                v *= 1.42
            if dist[i][en_base] <= 2:
                v *= 1.22
        elif mode == "SUPPLY_GUILLOTINE":
            if en_cut[i] > 0.5:
                v += en_cut[i] * 2.5
            if kid == 3 and own == opp:
                v *= 1.30
        elif mode == "FORTRESS_COUNTER":
            if own == my:
                v *= 1.48
            elif kid == 1:
                v *= 1.15
        elif mode == "WIDE_EXPAND_VP":
            if own == -1:
                v *= 1.25
            if rem_turns <= 5 and own == opp:
                v *= 1.28
        elif mode == "BASE_ASSAULT":
            if dist[i][en_base] <= 1:
                v *= 1.55
            elif dist[i][en_base] == 2:
                v *= 1.25
        elif mode == "OPPOSITE_FLANK":
            # Favor the secondary flank / enemy near extractor
            if (kid == 1 and dist[i][en_base] <= 2) or kid == 2:
                v *= 1.45
        elif mode == "ADAPTIVE_COUNTER":
            if own == opp:
                v *= 1.25

        if i == focus_node:
            v *= 1.42
        nval[i] = v

    # --- STEP 1: INSTANT ENEMY BASE KILL SHOT CHECK ---
    eb_srcs = [nb for nb in adj[en_base] if owners[nb] == my and (avail[nb][0] + avail[nb][1] + avail[nb][2]) > 0]
    if eb_srcs:
        tot_att = [0, 0, 0]
        for nb in eb_srcs:
            tot_att[0] += avail[nb][0]; tot_att[1] += avail[nb][1]; tot_att[2] += avail[nb][2]
        est_r = min(4, en_aether // UNIT_COST)
        if mode == "BASE_ASSAULT" and rem_turns <= 4:
            est_r = max(0, est_r - 1)
        eb_def = [units[en_base][0], units[en_base][1], units[en_base][2] + est_r]
        w_k, s_k = _fast_resolve_combat(tot_att, eb_def, 0, 1)
        if w_k == 0 and (s_k[0] + s_k[1] + s_k[2]) >= 1:
            for nb in eb_srcs:
                add_move(nb, en_base, [avail[nb][0], avail[nb][1], avail[nb][2]])

    # --- STEP 2: HOME BASE EMERGENCY DEFENSE (+ RETREAT REINFORCEMENT + 2-HOP WARNING) ---
    if owners[my_base] == my:
        th = en_adj[my_base]
        th_n = th[0] + th[1] + th[2]
        if th_n > 0:
            ord_b = _rank_unit_counters(th, 0, True)
            rec_b = min(4, rec_left, th_n + 2)
            for k in range(rec_b):
                planned_rec[my_base][ord_b[0] if k < 3 else ord_b[1]] += 1
                rec_left -= 1
            def_pool = [planned_rec[my_base][0], planned_rec[my_base][1], planned_rec[my_base][2]]
            w_d, _ = _fast_resolve_combat(th, def_pool, 0, 1)
            if w_d == 0:
                for _ in range(avail[my_base][0] + avail[my_base][1] + avail[my_base][2]):
                    w_chk, _ = _fast_resolve_combat(th, def_pool, 0, 1)
                    if w_chk == 1:
                        break
                    for ti in ord_b:
                        if avail[my_base][ti] > 0:
                            avail[my_base][ti] -= 1
                            reserved[my_base][ti] += 1
                            def_pool[ti] += 1
                            break
            # Retreat reinforcement from adjacent nodes if base still loses!
            w_d2, _ = _fast_resolve_combat(th, def_pool, 0, 1)
            if w_d2 == 0:
                ret_srcs = [nb for nb in adj[my_base] if owners[nb] == my and (avail[nb][0] + avail[nb][1] + avail[nb][2]) > 0]
                tot_r = sum(avail[nb][0] + avail[nb][1] + avail[nb][2] for nb in ret_srcs)
                for _ in range(tot_r):
                    w_chk, s_chk = _fast_resolve_combat(th, def_pool, 0, 1)
                    if w_chk == 1 and (s_chk[0] + s_chk[1] + s_chk[2]) >= 1:
                        break
                    pulled = False
                    for ti in ord_b:
                        for nb in ret_srcs:
                            if avail[nb][ti] > 0:
                                u_one = [0, 0, 0]
                                u_one[ti] = 1
                                add_move(nb, my_base, u_one)
                                def_pool[ti] += 1
                                pulled = True
                                break
                        if pulled:
                            break
                    if not pulled:
                        break
        elif not is_g2:
            # 2-hop base-snipe early warning
            max_2hop = 0
            for nb in adj[my_base]:
                if owners[nb] == my and (avail[nb][0] + avail[nb][1] + avail[nb][2]) <= 2:
                    e2 = en_adj[nb][0] + en_adj[nb][1] + en_adj[nb][2]
                    if e2 > max_2hop:
                        max_2hop = e2
            if max_2hop >= 6 and (avail[my_base][0] + avail[my_base][1] + avail[my_base][2]) < 2 and rec_left >= 2:
                tk_g = min(2, rec_left)
                planned_rec[my_base][2] += tk_g
                rec_left -= tk_g

    # --- STEP 2B: HOLDABLE HIGH-VALUE NODE DEFENSE ---
    th_list: list[tuple[float, int, int, list[int]]] = []
    for i in iter_nodes:
        if i != my_base and owners[i] == my:
            th = en_adj[i]
            th_n = th[0] + th[1] + th[2]
            if th_n <= 0:
                continue
            av_n = avail[i][0] + avail[i][1] + avail[i][2]
            if mode in ("TEMPO_FLANK", "BASE_ASSAULT") and av_n >= 7:
                continue
            if kinds_id[i] == 1 or my_cut[i] >= 5.0 or mode in ("FORTRESS_COUNTER", "ADAPTIVE_COUNTER") or i == focus_node:
                th_list.append((nval[i], -sym[i], i, th))
    th_list.sort(reverse=True)

    for nv, _, i, th in th_list:
        frac = 0.88 if mode in ("FORTRESS_COUNTER", "ADAPTIVE_COUNTER") else (0.50 if mode == "TEMPO_FLANK" else 0.68)
        est_a = [int(th[0] * frac + 0.99), int(th[1] * frac + 0.99), int(th[2] * frac + 0.99)]
        if est_a[0] + est_a[1] + est_a[2] <= 0:
            continue
        can_rec = 2 if ((sup_my >> i) & 1) else 0
        use_r = min(can_rec, rec_left)
        ord_d = _rank_unit_counters(est_a, kinds_id[i], True)
        test_d = [avail[i][0], avail[i][1], avail[i][2]]
        test_d[ord_d[0]] += use_r
        w_hold, _ = _fast_resolve_combat(est_a, test_d, kinds_id[i], 1)
        if w_hold != 1:
            continue
        cur_d = [0, 0, 0]
        if use_r > 0 and nv >= 14.0:
            for k in range(use_r):
                ti = ord_d[0] if k == 0 else ord_d[1]
                planned_rec[i][ti] += 1
                cur_d[ti] += 1
                rec_left -= 1
        for _ in range(avail[i][0] + avail[i][1] + avail[i][2]):
            w_c, s_c = _fast_resolve_combat(est_a, cur_d, kinds_id[i], 1)
            if w_c == 1 and (s_c[0] + s_c[1] + s_c[2]) >= 1:
                break
            picked = False
            for ti in ord_d:
                if avail[i][ti] > 0:
                    avail[i][ti] -= 1
                    reserved[i][ti] += 1
                    cur_d[ti] += 1
                    picked = True
                    break
            if not picked:
                break

    # --- STEP 3: CONCENTRATED MULTI-SOURCE OFFENSIVE STRIKES ---
    targets: list[tuple[float, int, int, list[int], bool, bool]] = []
    for dst in iter_nodes:
        if owners[dst] == my:
            continue
        srcs = [s for s in adj[dst] if owners[s] == my and (avail[s][0] + avail[s][1] + avail[s][2]) > 0]
        if not srcs:
            continue
        def_u = [units[dst][0], units[dst][1], units[dst][2]]
        en_near = en_adj[dst]
        en_near_n = en_near[0] + en_near[1] + en_near[2]
        fog_nb = False
        for nb in adj[dst]:
            if not ((vis_mask >> nb) & 1):
                fog_nb = True
                break
        is_flank_ext = kinds_id[dst] == 1 and incomes[dst] >= 5
        contested = (owners[dst] == opp) or (en_near_n > 0) or (is_flank_ext and (turn >= 2 or fog_nb))

        if owners[dst] == opp:
            if kinds_id[dst] == 1 or dst == en_base:
                bump = min(4 if dst == en_base else 2, en_aether // UNIT_COST)
                def_u[2] += min(bump, 2 if dst == en_base else 1)
        elif en_near_n > 0:
            c_frac = 0.72 if mode in ("TEMPO_FLANK", "CENTER_CRUSH", "ADAPTIVE_COUNTER") else 0.50
            def_u[0] += int(en_near[0] * c_frac + 0.5)
            def_u[1] += int(en_near[1] * c_frac + 0.5)
            def_u[2] += int(en_near[2] * c_frac + 0.5)

        def_n = def_u[0] + def_u[1] + def_u[2]
        prio = nval[dst] / (1.0 + 0.27 * def_n)
        if is_flank_ext and dist[my_base][dst] <= 2:
            prio *= 1.38
        targets.append((prio, -sym[dst], dst, def_u, contested, is_flank_ext))
    targets.sort(reverse=True)

    for _, _, dst, def_u, contested, is_flank_ext in targets:
        srcs = [s for s in adj[dst] if owners[s] == my and (avail[s][0] + avail[s][1] + avail[s][2]) > 0]
        if not srcs:
            continue
        pool = [incoming[dst][0], incoming[dst][1], incoming[dst][2]]
        for s in srcs:
            pool[0] += avail[s][0]; pool[1] += avail[s][1]; pool[2] += avail[s][2]

        send_all = False
        extra = 0
        min_sr = 0.58
        if mode == "WIDE_EXPAND_VP":
            min_sr = 0.56 if rem_turns > 3 else 0.28
            extra = 1 if contested else 0
        elif is_flank_ext and (mode in ("TEMPO_FLANK", "CENTER_CRUSH") or turn <= 3 or contested):
            send_all = True
        elif contested:
            if mode in ("TEMPO_FLANK", "CENTER_CRUSH", "BASE_ASSAULT", "SUPPLY_GUILLOTINE") and (
                kinds_id[dst] == 1 or owners[dst] == opp or dst == focus_node
            ):
                send_all = True
            else:
                extra = 2 if kinds_id[dst] == 1 else 1
                min_sr = 0.64 if rem_turns > 3 else 0.32
        elif rem_turns <= 2:
            min_sr = 0.28

        want = _select_exact_force(
            pool,
            def_u,
            kinds_id[dst],
            1,
            min_surv_ratio=min_sr,
            extra_units=extra,
            send_all_if_win=send_all,
        )
        if want is None:
            continue
        w_t, surv_t = _fast_resolve_combat(want, def_u, kinds_id[dst], 1)
        if w_t != 0:
            continue
        my_loss = (want[0] + want[1] + want[2]) - (surv_t[0] + surv_t[1] + surv_t[2])
        en_loss = (units[dst][0] + units[dst][1] + units[dst][2]) if owners[dst] == opp else 0
        if rem_turns <= 3:
            if (nval[dst] + 1.5 * en_loss - 1.5 * my_loss) <= 0.4:
                continue
        elif my_loss > en_loss + 3 and nval[dst] < 20.0:
            continue

        need0 = max(0, want[0] - incoming[dst][0])
        need1 = max(0, want[1] - incoming[dst][1])
        need2 = max(0, want[2] - incoming[dst][2])
        srcs.sort(key=lambda s: (en_adj[s][0] + en_adj[s][1] + en_adj[s][2], -dist[s][en_base], sym[s]))
        for s in srcs:
            if need0 + need1 + need2 <= 0:
                break
            s0 = avail[s][0] if avail[s][0] < need0 else need0
            s1 = avail[s][1] if avail[s][1] < need1 else need1
            s2 = avail[s][2] if avail[s][2] < need2 else need2
            if s0 + s1 + s2 > 0:
                add_move(s, dst, [s0, s1, s2])
                need0 -= s0; need1 -= s1; need2 -= s2

    # --- STEP 4: FLOW REMAINING MOBILE UNITS TO TOP FRONTLINE STAGING ---
    front_sc = [0.0] * NUM_NODES
    for i in iter_nodes:
        if owners[i] == my:
            best_nb = 0.0
            for nb in adj[i]:
                if owners[nb] != my and nval[nb] > best_nb:
                    best_nb = nval[nb]
            front_sc[i] = best_nb + (en_adj[i][0] + en_adj[i][1] + en_adj[i][2]) * 2.5

    for src in iter_nodes:
        if owners[src] != my:
            continue
        if avail[src][0] + avail[src][1] + avail[src][2] <= 0:
            continue
        best_dst = -1
        best_ds = front_sc[src] + 1.5
        for nb in adj[src]:
            if owners[nb] == my:
                s_nb = front_sc[nb] + (dist[src][en_base] - dist[nb][en_base]) * 5.8
                if s_nb > best_ds:
                    best_ds = s_nb
                    best_dst = nb
        if best_dst >= 0:
            add_move(src, best_dst, [avail[src][0], avail[src][1], avail[src][2]])

    # --- STEP 5: ZERO-WASTE COUNTER-RECRUITMENT ---
    if rec_left > 0:
        rec_cands: list[tuple[float, int, int, int]] = []
        for i in iter_nodes:
            if not ((sup_my >> i) & 1):
                continue
            cap = BASE_RECRUIT_CAP if i == my_base else FORWARD_RECRUIT_CAP
            used = planned_rec[i][0] + planned_rec[i][1] + planned_rec[i][2]
            if used >= cap:
                continue
            sc = front_sc[i] + (4 - dist[i][en_base]) * 6.8
            th_n = en_adj[i][0] + en_adj[i][1] + en_adj[i][2]
            my_stay = (
                reserved[i][0] + reserved[i][1] + reserved[i][2]
                + avail[i][0] + avail[i][1] + avail[i][2]
                + incoming[i][0] + incoming[i][1] + incoming[i][2]
            )
            if i != my_base and th_n > my_stay + 3:
                sc -= 55.0
            rec_cands.append((sc, -sym[i], i, cap - used))
        rec_cands.sort(reverse=True)

        glob_ord = _rank_unit_counters(en_comp, 3, False)
        for _, _, i, room in rec_cands:
            if rec_left <= 0:
                break
            take = room if room < rec_left else rec_left
            best_tgt = -1
            best_tv = -1.0
            for nb in adj[i]:
                if owners[nb] != my and nval[nb] > best_tv:
                    best_tv = nval[nb]
                    best_tgt = nb
            if best_tgt >= 0 and (units[best_tgt][0] + units[best_tgt][1] + units[best_tgt][2]) > 0:
                loc_ord = _rank_unit_counters(units[best_tgt], kinds_id[best_tgt], False)
                for k in range(take):
                    ti = loc_ord[0] if (k % 2 == 0 or hard_counter) else glob_ord[0]
                    planned_rec[i][ti] += 1
                    rec_left -= 1
            else:
                for k in range(take):
                    ti = glob_ord[0] if (k % 2 == 0 or hard_counter) else glob_ord[1]
                    planned_rec[i][ti] += 1
                    rec_left -= 1

    # --- STEP 6: ZERO-OPPORTUNITY-COST VALUE-OF-INFORMATION RADAR SCAN ---
    rem_aether = my_aether - (max_rec - rec_left) * UNIT_COST
    scan_node: int | None = None
    if rem_aether >= SCAN_COST and turn < MAX_TURNS - 1 and vis_mask != 0xFFF:
        best_sc = 0.1
        for i in iter_nodes:
            val = 0.0
            if not ((vis_mask >> i) & 1):
                val += 5.5 if i == en_base else (4.2 if kinds_id[i] == 1 else 2.5)
            for nb in adj[i]:
                if not ((vis_mask >> nb) & 1):
                    val += 4.8 if nb == en_base else (3.6 if kinds_id[nb] == 1 else 2.0)
            if val > 0.0:
                val += max(0, 4 - dist[i][en_base]) * 0.65
                if val > best_sc:
                    best_sc = val
                    scan_node = i

    moves_t = tuple(sorted((s, d, u[0], u[1], u[2]) for (s, d), u in moves_map.items()))
    recs_t = tuple(
        (i, planned_rec[i][0], planned_rec[i][1], planned_rec[i][2])
        for i in iter_nodes
        if (planned_rec[i][0] + planned_rec[i][1] + planned_rec[i][2]) > 0
    )
    return (moves_t, recs_t, scan_node)


def _action_dedup_key(act: _CompactAction) -> tuple[Any, Any]:
    return (act[0], act[1])


class _G2TacticalEngine:
    """Gauntlet Tier 2 (12 pts): Clean economic + sensor-relay + counter-triangle + concentrated assault heuristic."""

    def __init__(self, map_spec: dict[str, Any], me: int) -> None:
        self.smap = _StaticMapInfo(map_spec)
        self.me = me
        self.opp = 1 - me
        self.my_base = 0 if me == 0 else 11
        self.en_base = 11 if me == 0 else 0
        self.seen_owner: list[int] = [-1] * NUM_NODES
        self.seen_owner[self.my_base] = self.me
        self.seen_owner[self.en_base] = self.opp
        self.seen_enemy: list[list[int]] = [[0, 0, 0] for _ in range(NUM_NODES)]
        self.seen_enemy[self.en_base] = [2, 2, 2]
        self.en_mix: list[float] = [2.0, 2.0, 2.0]

    def choose_action(self, obs: dict[str, Any]) -> dict[str, Any]:
        me = self.me
        opp = self.opp
        my_base = self.my_base
        en_base = self.en_base
        adj = self.smap.adj_canon[me]
        dist = self.smap.dist
        kinds_id = self.smap.kinds_id
        incomes = self.smap.incomes
        nodes = obs["nodes"]
        turn = int(obs["turn"])
        rem = MAX_TURNS - turn

        for nd in nodes:
            i = nd["id"]
            if nd["visible"]:
                self.seen_owner[i] = int(nd["owner"])
                if nd["owner"] == opp and nd["enemy_units"] is not None:
                    eu = nd["enemy_units"]
                    self.seen_enemy[i] = [eu[0], eu[1], eu[2]]
                    for t in range(3):
                        self.en_mix[t] = 0.88 * self.en_mix[t] + 0.12 * eu[t] * 2.0
                else:
                    self.seen_enemy[i] = [0, 0, 0]
        for cb in obs.get("last_combats", ()):
            eb = cb.get("enemy_before")
            if eb and (eb[0] + eb[1] + eb[2]) > 0:
                for t in range(3):
                    self.en_mix[t] = 0.78 * self.en_mix[t] + 0.22 * eb[t] * 2.5

        cw = _counter_mix_for_enemy(self.en_mix)

        # 1) Counter-triangle recruitment (base emergency first, then frontline supplied nodes)
        aether = int(obs["my_aether"])
        recruits: list[dict[str, Any]] = []
        spawn_at = [0] * NUM_NODES
        sup_ids = [nd["id"] for nd in nodes if nd["owner"] == me and nd["supplied"]]

        def _rec_prio(nid: int) -> tuple[float, int]:
            th = sum(sum(self.seen_enemy[nb]) for nb in adj[nid] if self.seen_owner[nb] == opp)
            front = 1.0 if any(self.seen_owner[nb] != me for nb in adj[nid]) else 0.0
            panic = 18.0 if (nid == my_base and th >= 2) else 0.0
            ext_b = 3.0 if (kinds_id[nid] == 1 and incomes[nid] >= 5) else 0.0
            sc = panic + th * 2.6 + front * 5.0 + ext_b - dist[nid][en_base] * 1.4
            return (-sc, self.smap.sym[me][nid])

        sup_ids.sort(key=_rec_prio)
        for nid in sup_ids:
            if aether < UNIT_COST:
                break
            cap = BASE_RECRUIT_CAP if nid == my_base else FORWARD_RECRUIT_CAP
            buy = min(cap, aether // UNIT_COST)
            if buy <= 0:
                continue
            loc_en = [0.0, 0.0, 0.0]
            for nb in adj[nid]:
                if self.seen_owner[nb] == opp:
                    for t in range(3):
                        loc_en[t] += self.seen_enemy[nb][t]
            if sum(loc_en) >= 1.5:
                wl = _counter_mix_for_enemy(loc_en)
                wu = [0.65 * wl[t] + 0.35 * cw[t] for t in range(3)]
            else:
                wu = cw
            ub = _pick_recruit_units(buy, wu)
            recruits.append({"node": nid, "units": ub})
            spawn_at[nid] += buy
            aether -= buy * UNIT_COST

        # 2) Zero-opportunity-cost radar scan
        scan_node: int | None = None
        if aether >= SCAN_COST and turn < MAX_TURNS - 1:
            best_s = -1e9
            for i in self.smap.iter_canon[me]:
                if nodes[i]["visible"]:
                    continue
                s = incomes[i] * 1.6 - dist[i][my_base] * 1.2 + (3.2 if self.seen_owner[i] == opp else 0.0)
                if kinds_id[i] in (1, 3):
                    s += 2.0
                if s > best_s:
                    best_s = s
                    scan_node = i

        # 3) Concentrated assault + economic & sensor-relay tactical movement
        moves: list[dict[str, Any]] = []
        conv = [[0, 0, 0] for _ in range(NUM_NODES)]
        for nd in nodes:
            if nd["owner"] == me:
                u = nd["my_units"]
                for nb in adj[nd["id"]]:
                    conv[nb][0] += u[0]; conv[nb][1] += u[1]; conv[nb][2] += u[2]

        # Pick primary convergence target (highest-value winnable enemy/extractor node)
        focus_tgt = -1
        best_ft = -1e9
        for i in self.smap.iter_canon[me]:
            if self.seen_owner[i] == me or sum(conv[i]) < 2:
                continue
            foe = (
                list(self.seen_enemy[i])
                if self.seen_owner[i] == opp
                else list(nodes[i]["neutral_units"] or [1, 0, 0])
            )
            nk_str = nodes[i]["kind"]
            if _estimate_win_margin(conv[i], foe, nk_str, foe_defends=True) < 1.05:
                continue
            sc = (38.0 if i == en_base else 0.0) + incomes[i] * 2.2 - dist[i][en_base] * 1.4
            if self.seen_owner[i] == opp:
                sc += 6.0
            if kinds_id[i] == 1 and incomes[i] >= 5:
                sc += 6.5
            if sc > best_ft:
                best_ft = sc
                focus_tgt = i

        for nid in self.smap.iter_canon[me]:
            nd = nodes[nid]
            if nd["owner"] != me:
                continue
            u = list(nd["my_units"])
            tot = u[0] + u[1] + u[2]
            if tot <= 0:
                continue
            adj_en = [0, 0, 0]
            for nb in adj[nid]:
                if self.seen_owner[nb] == opp:
                    adj_en[0] += self.seen_enemy[nb][0]
                    adj_en[1] += self.seen_enemy[nb][1]
                    adj_en[2] += self.seen_enemy[nb][2]
            th_n = adj_en[0] + adj_en[1] + adj_en[2]
            keep = 0
            if nid == my_base and th_n > 0:
                keep = min(tot, max(0, th_n - spawn_at[my_base] + 1))

            if tot <= keep:
                continue
            send = list(u)
            rem_k = keep
            for ti in (2, 1, 0):
                tk = min(rem_k, send[ti])
                send[ti] -= tk
                rem_k -= tk

            best_nb = -1
            best_sc = -1e9
            for nb in adj[nid]:
                own_b = self.seen_owner[nb]
                kid = kinds_id[nb]
                nk_str = nodes[nb]["kind"]
                sc = 0.0
                if nb == en_base:
                    sc += 42.0
                if nb == focus_tgt:
                    sc += 7.5
                if own_b != me:
                    if kid == 1:
                        sc += 7.2 + incomes[nb] * 1.9
                    elif kid == 2:
                        sc += 7.0 if turn < 10 else 2.5
                    else:
                        sc += 4.8 + incomes[nb] * 1.3
                    if own_b == opp:
                        sc += 4.8 + (3.5 if rem <= 4 else 0.0)
                    foe = (
                        list(self.seen_enemy[nb])
                        if own_b == opp
                        else list(nodes[nb]["neutral_units"] or [1, 0, 0])
                    )
                    if foe[0] + foe[1] + foe[2] > 0:
                        m_solo = _estimate_win_margin(send, foe, nk_str, foe_defends=True)
                        m_conv = _estimate_win_margin(conv[nb], foe, nk_str, foe_defends=True)
                        margin = max(m_solo, 0.90 * m_conv) if nb == focus_tgt else m_solo
                        if margin >= 1.04:
                            sc += min(6.2, margin * 2.2)
                        else:
                            sc -= 14.0 * (1.22 - margin)
                else:
                    is_front = any(self.seen_owner[x] != me for x in adj[nb])
                    near_focus = 3.8 if (focus_tgt >= 0 and focus_tgt in adj[nb]) else 0.0
                    sc += (4.0 if is_front else -0.4) + near_focus + (dist[nid][en_base] - dist[nb][en_base]) * 2.8
                if sc > best_sc:
                    best_sc = sc
                    best_nb = nb

            if best_nb >= 0 and best_sc > -0.8 and (send[0] + send[1] + send[2]) > 0:
                moves.append({"from": nid, "to": best_nb, "units": send})

        return {"moves": moves, "recruits": recruits, "scan": scan_node}


_APEX_MY_MODES: tuple[str, ...] = (
    "TEMPO_FLANK",
    "CENTER_CRUSH",
    "SUPPLY_GUILLOTINE",
    "FORTRESS_COUNTER",
    "WIDE_EXPAND_VP",
    "BASE_ASSAULT",
)
_APEX_OPP_MODES: tuple[str, ...] = (
    "TEMPO_FLANK",
    "CENTER_CRUSH",
    "FORTRESS_COUNTER",
    "WIDE_EXPAND_VP",
)


class _G3ApexSearchEngine:
    """Gauntlet Tier 3 (20 pts): Multi-Ply Determinized Beam Search + Bayesian Belief + Nash Matrix."""

    def __init__(self, map_spec: dict[str, Any], me: int, seed_int: int) -> None:
        self.smap = _StaticMapInfo(map_spec)
        self.me = me
        self.opp = 1 - me
        self.rng = random.Random(int(seed_int) ^ (0x9E3779B9 if me == 1 else 0x517CC1B7))
        self.belief = _ApexBeliefFilter(self.smap, me)

    def _ply2_value(self, s1: _FastState, my_comp: list[float], en_comp: list[float]) -> float:
        """Exact 2x2 simultaneous zero-sum continuation lookahead from Ply-1 state `s1`."""
        if s1.done:
            return _eval_fast_state(s1, self.me, self.smap)
        rem = MAX_TURNS - s1.turn
        my_m = ("WIDE_EXPAND_VP", "BASE_ASSAULT") if rem <= 3 else ("TEMPO_FLANK", "FORTRESS_COUNTER")
        op_m = ("WIDE_EXPAND_VP", "BASE_ASSAULT") if rem <= 3 else ("TEMPO_FLANK", "FORTRESS_COUNTER")

        my_a0 = _compile_elite_plan(
            s1.owners, s1.units, s1.aether[self.me], s1.aether[self.opp],
            s1.turn, self.me, self.smap, en_comp, my_m[0], compute_cuts=False,
        )
        my_a1 = _compile_elite_plan(
            s1.owners, s1.units, s1.aether[self.me], s1.aether[self.opp],
            s1.turn, self.me, self.smap, en_comp, my_m[1], compute_cuts=False,
        )
        op_a0 = _compile_elite_plan(
            s1.owners, s1.units, s1.aether[self.opp], s1.aether[self.me],
            s1.turn, self.opp, self.smap, my_comp, op_m[0], compute_cuts=False,
        )
        op_a1 = _compile_elite_plan(
            s1.owners, s1.units, s1.aether[self.opp], s1.aether[self.me],
            s1.turn, self.opp, self.smap, my_comp, op_m[1], compute_cuts=False,
        )

        same_my = _action_dedup_key(my_a0) == _action_dedup_key(my_a1)
        same_op = _action_dedup_key(op_a0) == _action_dedup_key(op_a1)

        def eval_pair(ma: _CompactAction, oa: _CompactAction) -> float:
            s2 = _step_fast(s1, ma, oa, self.smap) if self.me == 0 else _step_fast(s1, oa, ma, self.smap)
            return _eval_fast_state(s2, self.me, self.smap)

        v00 = eval_pair(my_a0, op_a0)
        if same_my and same_op:
            return v00
        if same_my:
            v01 = eval_pair(my_a0, op_a1)
            return v00 if v00 <= v01 else v01
        if same_op:
            v10 = eval_pair(my_a1, op_a0)
            return v00 if v00 >= v10 else v10
        v01 = eval_pair(my_a0, op_a1)
        v10 = eval_pair(my_a1, op_a0)
        v11 = eval_pair(my_a1, op_a1)
        return _solve_2x2_zero_sum(v00, v01, v10, v11)

    def _my_total_comp(self, st: _FastState) -> list[float]:
        c = [0.5, 0.5, 0.5]
        for i in range(NUM_NODES):
            if st.owners[i] == self.me:
                u = st.units[i]
                c[0] += u[0]; c[1] += u[1]; c[2] += u[2]
        return c

    def _build_my_candidates(
        self,
        obs: dict[str, Any],
        p0: _FastState,
        vis_mask: int,
    ) -> list[tuple[str, _CompactAction]]:
        turn = int(obs["turn"])
        my_ae = int(obs["my_aether"])
        en_ae = p0.aether[self.opp]
        seen: set[tuple[Any, Any]] = set()
        out: list[tuple[str, _CompactAction]] = []
        for m in ("TEMPO_FLANK", "CENTER_CRUSH", "FORTRESS_COUNTER", "WIDE_EXPAND_VP", "BASE_ASSAULT"):
            act = _compile_elite_plan(
                p0.owners, p0.units, my_ae, en_ae,
                turn, self.me, self.smap, self.belief.en_comp_ema, m,
                vis_mask=vis_mask,
                compute_cuts=False,
                std_open=False,
            )
            key = _action_dedup_key(act)
            if key not in seen:
                seen.add(key)
                out.append((m, act))
        return out

    def _build_opp_candidates(
        self,
        p0: _FastState,
        my_comp: list[float],
    ) -> list[tuple[str, _CompactAction]]:
        my_ae = p0.aether[self.me]
        en_ae = p0.aether[self.opp]
        my_base = 0 if self.me == 0 else 11
        modes: list[str] = list(_APEX_OPP_MODES)
        # Add BASE_ASSAULT if enemy is within 2 hops of our Home Base
        for i in range(NUM_NODES):
            if p0.owners[i] == self.opp and self.smap.dist[i][my_base] <= 2:
                modes.append("BASE_ASSAULT")
                break
        seen: set[tuple[Any, Any]] = set()
        out: list[tuple[str, _CompactAction]] = []
        for m in modes:
            act = _compile_elite_plan(
                p0.owners, p0.units, en_ae, my_ae,
                p0.turn, self.opp, self.smap, my_comp, m,
                compute_cuts=False,
            )
            key = _action_dedup_key(act)
            if key not in seen:
                seen.add(key)
                out.append((m, act))
        return out

    def choose_action(self, obs: dict[str, Any]) -> dict[str, Any]:
        vis_mask = self.belief.update(obs)
        particles = self.belief.build_particles(obs, vis_mask, max_particles=2)
        p0 = particles[0][1]
        my_comp = self._my_total_comp(p0)

        my_cands = self._build_my_candidates(obs, p0, vis_mask)
        if len(my_cands) == 1:
            return _compact_to_dict(my_cands[0][1])

        opp_cands = self._build_opp_candidates(p0, my_comp)
        m = len(my_cands)
        n = len(opp_cands)

        # Ply-1 simultaneous evaluation across weighted Bayesian belief particles
        mat1 = [[0.0] * n for _ in range(m)]
        p0_next: list[list[_FastState]] = []
        for i in range(m):
            ma = my_cands[i][1]
            row_st: list[_FastState] = []
            for j in range(n):
                oa = opp_cands[j][1]
                v_sum = 0.0
                for pk_idx, (w_k, st_k) in enumerate(particles):
                    s1 = _step_fast(st_k, ma, oa, self.smap) if self.me == 0 else _step_fast(st_k, oa, ma, self.smap)
                    if pk_idx == 0:
                        row_st.append(s1)
                    v_sum += w_k * _eval_fast_state(s1, self.me, self.smap)
                mat1[i][j] = v_sum
            p0_next.append(row_st)

        # Ply-2 beam refinement on critical / endgame turns & top 2x2 clashes
        row_rank = sorted(
            range(m),
            key=lambda i: -(0.55 * min(mat1[i]) + 0.45 * (sum(mat1[i]) / n)),
        )
        col_rank = sorted(
            range(n),
            key=lambda j: min(mat1[i][j] for i in range(m)),
        )
        turn = int(obs["turn"])
        rem = MAX_TURNS - turn
        my_base = 0 if self.me == 0 else 11
        en_base = 11 if self.me == 0 else 0
        do_ply2 = (rem <= 6) or (turn >= 2 and turn % 2 == 0) or any(
            (p0.owners[i] == self.opp and self.smap.dist[i][my_base] <= 2)
            or (p0.owners[i] == self.me and self.smap.dist[i][en_base] <= 2)
            for i in range(NUM_NODES)
        )
        k_my = min(3, m)
        k_op = min(2, n)
        beam_r = row_rank[:k_my]
        beam_c = col_rank[:k_op]

        mat_ref = [list(row) for row in mat1]
        if do_ply2:
            blend2 = 0.78 if rem <= 4 else 0.55
            for i in beam_r:
                for j in beam_c:
                    v2 = self._ply2_value(p0_next[i][j], my_comp, self.belief.en_comp_ema)
                    mat_ref[i][j] = (1.0 - blend2) * mat1[i][j] + blend2 * v2

        sub_mat = [[mat_ref[i][j] for j in beam_c] for i in beam_r]
        p_nash, q_nash, _ = _solve_zero_sum_nash(sub_mat, n_iters=64)

        best_idx = beam_r[0]
        best_sc = -1e18
        for bi, i in enumerate(beam_r):
            exp_nash = sum(sub_mat[bi][bj] * q_nash[bj] for bj in range(k_op))
            sec_all = min(mat_ref[i])
            sc = 0.68 * exp_nash + 0.32 * sec_all + 0.05 * p_nash[bi]
            if sc > best_sc:
                best_sc = sc
                best_idx = i

        return _compact_to_dict(my_cands[best_idx][1])


def _new_g4_profile() -> dict[str, Any]:
    return {
        "unit_mix": [2.0, 2.0, 2.0],
        "aggression": 0.5,
        "concentration": 3.5,
        "wing_heat": [0.0] * NUM_NODES,
        "policy_weights": {
            "TEMPO_FLANK": 0.25,
            "CENTER_CRUSH": 0.22,
            "FORTRESS_COUNTER": 0.20,
            "WIDE_EXPAND_VP": 0.18,
            "BASE_ASSAULT": 0.15,
        },
        "matches_played": 0,
    }


class _G4AdaptiveNashEngine(_G3ApexSearchEngine):
    """Gauntlet Tier 4 (20 pts): Cross-Match & Online Bayesian Opponent-Modeling + Adaptive Nash Mixed Search."""

    def __init__(
        self,
        map_spec: dict[str, Any],
        me: int,
        seed_int: int,
        profile: dict[str, Any],
    ) -> None:
        super().__init__(map_spec, me, seed_int)
        self.profile = profile
        emp_mix = profile.get("unit_mix", [2.0, 2.0, 2.0])
        self.belief.en_comp_ema = [float(x) for x in emp_mix]
        self._prev_state: _FastState | None = None
        self._prev_my_act: _CompactAction | None = None
        self._prev_opp_cands: list[tuple[str, _CompactAction]] = []

    def _blended_en_comp(self) -> list[float]:
        emp = self.profile.get("unit_mix", [2.0, 2.0, 2.0])
        cur = self.belief.en_comp_ema
        return [0.48 * float(emp[t]) + 0.52 * float(cur[t]) for t in range(3)]

    def _online_policy_update(self, obs: dict[str, Any]) -> None:
        """Bayesian update of opponent archetype posterior by comparing realized `obs` to previous predictions."""
        if self._prev_state is None or self._prev_my_act is None or not self._prev_opp_cands:
            return
        opp = self.opp
        nodes = obs["nodes"]
        real_vp = float(obs["enemy_vp"])
        pw = self.profile.setdefault("policy_weights", _new_g4_profile()["policy_weights"])

        scores: list[tuple[str, float]] = []
        for mode_name, oa in self._prev_opp_cands:
            pred = (
                _step_fast(self._prev_state, self._prev_my_act, oa, self.smap)
                if self.me == 0
                else _step_fast(self._prev_state, oa, self._prev_my_act, self.smap)
            )
            ll = -2.2 * abs(pred.vp[opp] - real_vp)
            for nd in nodes:
                if not nd["visible"]:
                    continue
                i = nd["id"]
                ro = int(nd["owner"])
                po = pred.owners[i]
                if ro == opp or po == opp:
                    if ro == po:
                        ll += 1.6
                        if ro == opp and nd["enemy_units"] is not None:
                            ru = nd["enemy_units"]
                            pu = pred.units[i]
                            diff_u = abs(ru[0] - pu[0]) + abs(ru[1] - pu[1]) + abs(ru[2] - pu[2])
                            ll -= 0.30 * diff_u
                    else:
                        ll -= 2.4
            scores.append((mode_name, ll))

        if scores:
            mx = max(s for _, s in scores)
            exps = [(m, math.exp(max(-12.0, (s - mx) / 3.2))) for m, s in scores]
            se = sum(e for _, e in exps)
            if se > 1e-9:
                for m, e in exps:
                    post = e / se
                    pw[m] = 0.72 * float(pw.get(m, 0.2)) + 0.28 * post
                tot_pw = sum(max(0.06, float(v)) for v in pw.values())
                for k in list(pw.keys()):
                    pw[k] = max(0.06, float(pw[k])) / tot_pw

    def _ply3_value(self, s1: _FastState, my_comp: list[float], en_comp: list[float]) -> float:
        """Critical/endgame 3-ply simultaneous lookahead from Ply-1 state `s1`."""
        if s1.done:
            return _eval_fast_state(s1, self.me, self.smap)
        rem = MAX_TURNS - s1.turn
        my_m = ("WIDE_EXPAND_VP", "BASE_ASSAULT") if rem <= 3 else ("TEMPO_FLANK", "FORTRESS_COUNTER")
        op_m = ("WIDE_EXPAND_VP", "BASE_ASSAULT") if rem <= 3 else ("TEMPO_FLANK", "FORTRESS_COUNTER")

        ma_list = [
            _compile_elite_plan(
                s1.owners, s1.units, s1.aether[self.me], s1.aether[self.opp],
                s1.turn, self.me, self.smap, en_comp, m, compute_cuts=False,
            )
            for m in my_m
        ]
        oa_list = [
            _compile_elite_plan(
                s1.owners, s1.units, s1.aether[self.opp], s1.aether[self.me],
                s1.turn, self.opp, self.smap, my_comp, m, compute_cuts=False,
            )
            for m in op_m
        ]

        vals = [[0.0, 0.0], [0.0, 0.0]]
        for a_i in range(2):
            for b_j in range(2):
                s2 = _step_fast(s1, ma_list[a_i], oa_list[b_j], self.smap) if self.me == 0 else _step_fast(s1, oa_list[b_j], ma_list[a_i], self.smap)
                if s2.done or s2.turn >= MAX_TURNS:
                    vals[a_i][b_j] = _eval_fast_state(s2, self.me, self.smap)
                else:
                    # Ply-3 greedy simultaneous closure
                    m3 = "WIDE_EXPAND_VP" if (MAX_TURNS - s2.turn) <= 2 else "TEMPO_FLANK"
                    ma3 = _compile_elite_plan(
                        s2.owners, s2.units, s2.aether[self.me], s2.aether[self.opp],
                        s2.turn, self.me, self.smap, en_comp, m3, compute_cuts=False,
                    )
                    oa3 = _compile_elite_plan(
                        s2.owners, s2.units, s2.aether[self.opp], s2.aether[self.me],
                        s2.turn, self.opp, self.smap, my_comp, m3, compute_cuts=False,
                    )
                    s3 = _step_fast(s2, ma3, oa3, self.smap) if self.me == 0 else _step_fast(s2, oa3, ma3, self.smap)
                    vals[a_i][b_j] = _eval_fast_state(s3, self.me, self.smap)
        return _solve_2x2_zero_sum(vals[0][0], vals[0][1], vals[1][0], vals[1][1])

    def _build_my_candidates(
        self,
        obs: dict[str, Any],
        p0: _FastState,
        vis_mask: int,
    ) -> list[tuple[str, _CompactAction]]:
        turn = int(obs["turn"])
        my_ae = int(obs["my_aether"])
        en_ae = p0.aether[self.opp]
        en_comp = self._blended_en_comp()
        seen: set[tuple[Any, Any]] = set()
        out: list[tuple[str, _CompactAction]] = []

        # Identify opponent's canonical hottest contested node translated to current board coordinates
        heat = self.profile.get("wing_heat", [0.0] * NUM_NODES)
        focus_n = -1
        best_h = 0.5
        for c_idx in range(1, NUM_NODES - 1):
            nid = c_idx if self.opp == 0 else (11 - c_idx)
            if p0.owners[nid] != self.me and heat[c_idx] > best_h:
                best_h = heat[c_idx]
                focus_n = nid

        specs: tuple[tuple[str, int, bool], ...] = (
            ("TEMPO_FLANK", -1, False),
            ("CENTER_CRUSH", -1, False),
            ("SUPPLY_GUILLOTINE", focus_n, False),
            ("FORTRESS_COUNTER", focus_n, False),
            ("WIDE_EXPAND_VP", -1, False),
            ("BASE_ASSAULT", -1, False),
            ("OPPOSITE_FLANK", -1, False),
            ("ADAPTIVE_COUNTER", focus_n, False),
        )
        for m, f_n, so in specs:
            act = _compile_elite_plan(
                p0.owners, p0.units, my_ae, en_ae,
                turn, self.me, self.smap, en_comp, m,
                vis_mask=vis_mask,
                focus_node=f_n,
                hard_counter=False,
                compute_cuts=True,
                std_open=so,
            )
            key = _action_dedup_key(act)
            if key not in seen:
                seen.add(key)
                out.append((m, act))
        return out

    def observe_post_match(self, final_state: _FastState | AetherFrontState, cand_player: int) -> None:
        """Update cross-match canonical opponent profile after each match."""
        mix = self.profile.setdefault("unit_mix", [2.0, 2.0, 2.0])
        heat = self.profile.setdefault("wing_heat", [0.0] * NUM_NODES)
        self.profile["matches_played"] = int(self.profile.get("matches_played", 0)) + 1
        for i in range(NUM_NODES):
            if final_state.owners[i] == cand_player:
                c_idx = i if cand_player == 0 else (11 - i)
                heat[c_idx] = 0.85 * heat[c_idx] + 1.2
                for t in range(3):
                    mix[t] += 0.85 * float(final_state.units[i][t])
        s = sum(mix)
        if s > 30.0:
            scale = 30.0 / s
            for t in range(3):
                mix[t] *= scale

    def choose_action(self, obs: dict[str, Any]) -> dict[str, Any]:
        # 1) Update online profile observations in opponent-canonical coordinates
        mix = self.profile.setdefault("unit_mix", [2.0, 2.0, 2.0])
        heat = self.profile.setdefault("wing_heat", [0.0] * NUM_NODES)
        opp = self.opp
        d_me = self.smap.dist[0 if self.me == 0 else 11]
        near_enemy = 0
        for nd in obs["nodes"]:
            if nd["visible"] and nd["owner"] == opp and nd["enemy_units"]:
                c_idx = nd["id"] if opp == 0 else (11 - nd["id"])
                heat[c_idx] = 0.94 * heat[c_idx] + 0.35
                eu = nd["enemy_units"]
                for t in range(3):
                    mix[t] += 0.24 * float(eu[t])
                if d_me[nd["id"]] <= 2:
                    near_enemy += eu[0] + eu[1] + eu[2]
        for cb in obs.get("last_combats", ()):
            eb = cb.get("enemy_before")
            if eb:
                es = eb[0] + eb[1] + eb[2]
                if es > 0:
                    c_idx = cb["node"] if opp == 0 else (11 - cb["node"])
                    heat[c_idx] = 0.90 * heat[c_idx] + 0.75
                    self.profile["concentration"] = 0.78 * float(self.profile.get("concentration", 3.5)) + 0.22 * float(es)
                    for t in range(3):
                        mix[t] += 0.65 * float(eb[t])
        sm = sum(mix)
        if sm > 30.0:
            sc_m = 30.0 / sm
            for t in range(3):
                mix[t] *= sc_m
        if obs["turn"] <= 10:
            prev_ag = float(self.profile.get("aggression", 0.5))
            obs_ag = 1.0 if near_enemy >= 3 else 0.25
            self.profile["aggression"] = 0.80 * prev_ag + 0.20 * obs_ag

        # 2) Bayesian policy recognition against previous turn's predictions
        vis_mask = self.belief.update(obs)
        self._online_policy_update(obs)

        particles = self.belief.build_particles(obs, vis_mask, max_particles=3)
        p0 = particles[0][1]
        my_comp = self._my_total_comp(p0)
        en_comp = self._blended_en_comp()

        my_cands = self._build_my_candidates(obs, p0, vis_mask)
        if len(my_cands) == 1:
            self._prev_state = p0
            self._prev_my_act = my_cands[0][1]
            self._prev_opp_cands = []
            return _compact_to_dict(my_cands[0][1])

        opp_cands = self._build_opp_candidates(p0, my_comp)
        m = len(my_cands)
        n = len(opp_cands)

        # 3) Ply-1 simultaneous evaluation across weighted Bayesian particles
        mat1 = [[0.0] * n for _ in range(m)]
        p0_next: list[list[_FastState]] = []
        for i in range(m):
            ma = my_cands[i][1]
            row_st: list[_FastState] = []
            for j in range(n):
                oa = opp_cands[j][1]
                v_sum = 0.0
                for pk_idx, (w_k, st_k) in enumerate(particles):
                    s1 = _step_fast(st_k, ma, oa, self.smap) if self.me == 0 else _step_fast(st_k, oa, ma, self.smap)
                    if pk_idx == 0:
                        row_st.append(s1)
                    v_sum += w_k * _eval_fast_state(s1, self.me, self.smap)
                mat1[i][j] = v_sum
            p0_next.append(row_st)

        # 4) Beam Multi-Ply Lookahead (2-Ply standard, 3-Ply in endgame or high-stakes base threat!)
        pw = self.profile.get("policy_weights", {})
        q_post_all = [float(pw.get(opp_cands[j][0], 0.2)) for j in range(n)]
        sq_all = sum(q_post_all)
        q_post_all = [x / sq_all for x in q_post_all] if sq_all > 1e-9 else [1.0 / n] * n

        row_rank = sorted(
            range(m),
            key=lambda i: -(0.50 * sum(mat1[i][j] * q_post_all[j] for j in range(n)) + 0.50 * min(mat1[i])),
        )
        col_rank = sorted(
            range(n),
            key=lambda j: (min(mat1[i][j] for i in range(m)) - 6.0 * q_post_all[j]),
        )
        k_my = min(4, m)
        k_op = min(3, n)
        beam_r = row_rank[:k_my]
        beam_c = col_rank[:k_op]

        turn = int(obs["turn"])
        rem = MAX_TURNS - turn
        use_ply3 = rem <= 4

        # Consistent horizon depth across EVERY cell of the payoff submatrix (never mix depths!)
        mat_ref = [list(row) for row in mat1]
        blend2 = 0.90 if rem <= 4 else 0.78
        for i in beam_r:
            for j in beam_c:
                if use_ply3:
                    v_deep = self._ply3_value(p0_next[i][j], my_comp, en_comp)
                else:
                    v_deep = self._ply2_value(p0_next[i][j], my_comp, en_comp)
                mat_ref[i][j] = (1.0 - blend2) * mat1[i][j] + blend2 * v_deep

        # 5) Solve Zero-Sum Nash Equilibrium + Confidence-Gated Opponent-Posterior Mixed Response!
        sub_mat = [[mat_ref[i][j] for j in beam_c] for i in beam_r]
        p_nash, q_nash, _ = _solve_zero_sum_nash(sub_mat, n_iters=72)

        q_post_sub = [q_post_all[j] for j in beam_c]
        sq_sub = sum(q_post_sub)
        q_post_sub = [x / sq_sub for x in q_post_sub] if sq_sub > 1e-9 else [1.0 / k_op] * k_op

        # Confidence gate: deviate from Nash toward opponent posterior only when posterior is clearly skewed
        skew = max(0.0, max(q_post_sub) - (1.0 / max(1, k_op)))
        mp = int(self.profile.get("matches_played", 0))
        alpha = min(0.38, (0.12 + 0.02 * turn + 0.05 * mp) * min(1.0, 0.35 + 2.2 * skew))
        q_eff = [(1.0 - alpha) * q_nash[bj] + alpha * q_post_sub[bj] for bj in range(k_op)]

        scores_b: list[float] = []
        for bi, i in enumerate(beam_r):
            u_eff = sum(sub_mat[bi][bj] * q_eff[bj] for bj in range(k_op))
            sec_all = min(mat_ref[i])
            scores_b.append(0.72 * u_eff + 0.28 * sec_all)

        # Tight regularized Nash mixed response: mixes ONLY across near-tied top lines (zero tactical blunders!)
        best_s = max(scores_b)
        temp = 0.35 if rem > 3 else 0.18
        mix_w: list[float] = []
        for bi in range(k_my):
            gap = best_s - scores_b[bi]
            if gap <= 0.85:
                qw = math.exp(-gap / temp)
                mix_w.append(0.65 * qw + 0.35 * p_nash[bi])
            else:
                mix_w.append(0.0)
        sw = sum(mix_w)
        if sw <= 1e-12:
            chosen_bi = max(range(k_my), key=lambda bi: scores_b[bi])
        else:
            r = self.rng.random() * sw
            acc = 0.0
            chosen_bi = 0
            for bi in range(k_my):
                acc += mix_w[bi]
                if r <= acc:
                    chosen_bi = bi
                    break

        chosen_act = my_cands[beam_r[chosen_bi]][1]
        self._prev_state = p0
        self._prev_my_act = chosen_act
        self._prev_opp_cands = opp_cands
        return _compact_to_dict(chosen_act)


# ============================================================================
# MATCH RUNNERS (GAUNTLET & HEAD-TO-HEAD TOURNAMENT)
# ============================================================================

def _play_gauntlet_match(
    cand_session: SandboxedBotSession,
    engine_name: str,
    map_seed: int,
    cand_seat: int,
    g4_profile: dict[str, Any],
) -> tuple[float, AetherFrontState]:
    """Play 1 deterministic 24-turn match between sandboxed candidate and built-in engine."""
    map_spec = generate_map(map_seed)
    st = AetherFrontState(map_spec)
    opp_seat = 1 - cand_seat

    if engine_name == "G1_Greedy":
        opp_bot: Any = _G1GreedyEngine()
    elif engine_name == "G2_Tactical":
        opp_bot = _G2TacticalEngine(map_spec, opp_seat)
    elif engine_name in ("G3_ApexSearch", "G3_ISMCTS"):
        opp_bot = _G3ApexSearchEngine(map_spec, opp_seat, map_seed)
    else:
        opp_bot = _G4AdaptiveNashEngine(map_spec, opp_seat, map_seed, g4_profile)

    cand_session.new_match()

    while not st.done:
        obs_cand = st.build_obs(cand_seat)
        obs_opp = st.build_obs(opp_seat)
        act_cand = cand_session.choose_action(obs_cand, st.turn)
        act_opp = opp_bot.choose_action(obs_opp)
        if cand_seat == 0:
            st.step(act_cand, act_opp)
        else:
            st.step(act_opp, act_cand)

    if engine_name in ("G4_AdaptiveNash", "G4_AdaptiveCounter"):
        opp_bot.observe_post_match(st, cand_seat)

    if st.winner == cand_seat:
        return 1.0, st
    if st.winner == -1:
        return 0.5, st
    return 0.0, st


def _compute_bradley_terry_elo(
    model_names: list[str],
    wins_matrix: dict[str, dict[str, float]],
    games_matrix: dict[str, dict[str, int]],
) -> dict[str, float]:
    """Compute exact Bradley-Terry MLE Elo ratings centered at 1500.0.

    Uses standard MM iterative updates with small symmetric Laplace smoothing
    (`prior=0.25` virtual wins/losses per played pair) so 24-0 sweeps stay finite
    and strictly monotone without diverging.
    """
    n = len(model_names)
    if n == 0:
        return {}
    if n == 1:
        return {model_names[0]: 1500.0}

    prior = 0.25
    strength = {m: 1.0 for m in model_names}

    for _ in range(400):
        max_diff = 0.0
        new_strength: dict[str, float] = {}
        for mi in model_names:
            w_i = 0.0
            denom = 0.0
            for mj in model_names:
                if mi == mj:
                    continue
                g_ij = games_matrix[mi][mj]
                if g_ij <= 0:
                    continue
                w_i += wins_matrix[mi][mj] + prior
                n_eff = float(g_ij) + 2.0 * prior
                denom += n_eff / (strength[mi] + strength[mj])
            val = (w_i / denom) if denom > 1e-12 else 1.0
            new_strength[mi] = max(1e-6, val)
        # Normalize geometric mean to 1.0
        mean_log = sum(math.log(v) for v in new_strength.values()) / float(n)
        for mi in model_names:
            norm_v = math.exp(math.log(new_strength[mi]) - mean_log)
            max_diff = max(max_diff, abs(norm_v - strength[mi]))
            strength[mi] = norm_v
        if max_diff < 1e-10:
            break

    scale = 400.0 / math.log(10.0)
    elos = {mi: round(1500.0 + scale * math.log(strength[mi]), 2) for mi in model_names}
    return elos


def run_head_to_head_tournament(
    bot_sources: dict[str, str],
    secret: dict[str, Any],
) -> dict[str, Any]:
    """Run 24 mirror-swapped matches per pair inside OS Low-IL sandboxes -> Bradley-Terry Elo (0..40 pts)."""
    models = sorted(bot_sources.keys())
    tourn_seeds = [int(s) for s in secret["tournament_map_seeds"][:12]]
    if len(tourn_seeds) < 12:
        rng = random.Random(int(secret.get("base_seed_int", 202601)))
        while len(tourn_seeds) < 12:
            tourn_seeds.append(rng.randrange(1, 1 << 31))

    wins_mat: dict[str, dict[str, float]] = {a: {b: 0.0 for b in models} for a in models}
    games_mat: dict[str, dict[str, int]] = {a: {b: 0 for b in models} for a in models}
    pair_summaries: list[dict[str, Any]] = []
    boot_errors: dict[str, str] = {}

    sessions: dict[str, SandboxedBotSession] = {}
    try:
        for m in models:
            sess = SandboxedBotSession(bot_sources[m], op_limit=TURN_OP_BUDGET, timeout_sec=60)
            sess.__enter__()
            sessions[m] = sess
            if sess.boot_error:
                boot_errors[m] = sess.boot_error

        for i in range(len(models)):
            for j in range(i + 1, len(models)):
                ma, mb = models[i], models[j]
                sa, sb = sessions[ma], sessions[mb]
                wa, wb, draws = 0.0, 0.0, 0
                for m_seed in tourn_seeds:
                    map_spec = generate_map(m_seed)
                    # Mirror swap: (A=P0, B=P1) and (B=P0, A=P1)
                    for seat_a in (0, 1):
                        st = AetherFrontState(map_spec)
                        sa.new_match()
                        sb.new_match()
                        while not st.done:
                            if seat_a == 0:
                                act0 = sa.choose_action(st.build_obs(0), st.turn)
                                act1 = sb.choose_action(st.build_obs(1), st.turn)
                            else:
                                act0 = sb.choose_action(st.build_obs(0), st.turn)
                                act1 = sa.choose_action(st.build_obs(1), st.turn)
                            st.step(act0, act1)
                        if st.winner == seat_a:
                            wa += 1.0
                        elif st.winner == (1 - seat_a):
                            wb += 1.0
                        else:
                            wa += 0.5
                            wb += 0.5
                            draws += 1
                wins_mat[ma][mb] = wa
                wins_mat[mb][ma] = wb
                games_mat[ma][mb] = len(tourn_seeds) * 2
                games_mat[mb][ma] = len(tourn_seeds) * 2
                pair_summaries.append({
                    "model_a": ma,
                    "model_b": mb,
                    "score_a": wa,
                    "score_b": wb,
                    "draws": draws,
                    "matches": len(tourn_seeds) * 2,
                })
    finally:
        for sess in sessions.values():
            sess.close()

    elos = _compute_bradley_terry_elo(models, wins_mat, games_mat)
    tourn_scores = {
        m: round(40.0 / (1.0 + 10.0 ** ((1500.0 - elos[m]) / 300.0)), 2)
        for m in models
    }
    return {
        "tournament_mode": "head_to_head_elo",
        "matches_per_pair": len(tourn_seeds) * 2,
        "elo_ratings": elos,
        "tournament_scores": tourn_scores,
        "pairwise": pair_summaries,
        "boot_errors": boot_errors,
    }


# ============================================================================
# TRANSPARENT LOCAL SIMULATOR (`arena_sim.py`) + PROBLEM SPEC
# ============================================================================

_ARENA_SIM_PY = r'''"""Aether Front (APEX-P1) Transparent Local Simulator & Deterministic Op-Budget Tester.

Usage:
    python arena_sim.py submissions/APEX_P1.py
"""

from __future__ import annotations

import ast
import math
import random
import sys
from collections import deque
from pathlib import Path
from typing import Any

NUM_NODES = 12
MAX_TURNS = 24
UNIT_COST = 3
SCAN_COST = 2
START_AETHER = 12
MAX_AETHER = 45
BASE_RECRUIT_CAP = 4
FORWARD_RECRUIT_CAP = 2
TURN_OP_BUDGET = 120_000

TRIANGLE_MULT = (
    (1.00, 1.55, 0.65),  # Vanguard (0) vs (V, S, B)
    (0.65, 1.00, 1.55),  # Striker  (1) vs (V, S, B)
    (1.55, 0.65, 1.00),  # Bastion  (2) vs (V, S, B)
)


def generate_map(seed_int: int) -> dict[str, Any]:
    rng = random.Random(int(seed_int) & 0xFFFFFFFFFFFFFFFF)
    near_ext_inc = rng.choice([3, 4])
    mid_ext_inc = rng.choice([5, 6])
    choke_mid_inc = rng.choice([1, 2])
    near_gar = rng.choice(([1, 0, 0], [0, 1, 0], [0, 0, 1]))
    relay_gar = rng.choice(([0, 0, 1], [1, 0, 0]))
    inner_choke_gar = rng.choice(([0, 0, 0], [0, 1, 0]))
    mid_choke_gar = rng.choice(([1, 0, 1], [0, 1, 1], [1, 1, 0]))
    flank_ext_gar = rng.choice(([1, 1, 1], [2, 0, 1], [1, 2, 0], [0, 1, 2]))
    specs = [
        ("base", 4, [2, 2, 2]),
        ("extractor", near_ext_inc, list(near_gar)),
        ("relay", 1, list(relay_gar)),
        ("choke", 1, list(inner_choke_gar)),
        ("choke", choke_mid_inc, list(mid_choke_gar)),
        ("extractor", mid_ext_inc, list(flank_ext_gar)),
        ("extractor", mid_ext_inc, list(flank_ext_gar)),
        ("choke", choke_mid_inc, list(mid_choke_gar)),
        ("choke", 1, list(inner_choke_gar)),
        ("relay", 1, list(relay_gar)),
        ("extractor", near_ext_inc, list(near_gar)),
        ("base", 4, [2, 2, 2]),
    ]
    nodes = [
        {"id": i, "kind": specs[i][0], "income": int(specs[i][1]),
         "init_units": list(specs[i][2]), "init_owner": 0 if i == 0 else (1 if i == 11 else -1)}
        for i in range(NUM_NODES)
    ]
    base_edges = [
        (0, 1), (0, 2), (0, 3), (1, 3), (1, 5), (2, 4),
        (3, 4), (3, 5), (4, 6), (4, 7), (5, 7),
    ]
    extra = rng.sample([(2, 5), (2, 6), (1, 4), (5, 6), (3, 7)], rng.choice([2, 3]))
    edge_set = set()
    for u, v in base_edges + extra:
        edge_set.add((min(u, v), max(u, v)))
        edge_set.add((min(11 - u, 11 - v), max(11 - u, 11 - v)))
    edges = sorted([list(e) for e in edge_set])
    adj = [[] for _ in range(NUM_NODES)]
    for u, v in edges:
        adj[u].append(v)
        adj[v].append(u)
    for nb in adj:
        nb.sort()
    return {"seed": int(seed_int), "num_nodes": NUM_NODES, "nodes": nodes, "edges": edges, "adj": adj}


def resolve_combat_pair(u_a, u_b, *, node_kind: str, defender_side: int | None):
    tot_a, tot_b = sum(u_a), sum(u_b)
    if tot_a <= 0 and tot_b <= 0:
        return -1, [0, 0, 0]
    if tot_a <= 0:
        return 1, list(u_b)
    if tot_b <= 0:
        return 0, list(u_a)
    pb = [x / tot_b for x in u_b]
    pa = [x / tot_a for x in u_a]
    eff_a = 0.0
    for ti in range(3):
        if u_a[ti] <= 0:
            continue
        m = sum(TRIANGLE_MULT[ti][j] * pb[j] for j in range(3))
        if ti == 2 and defender_side == 0 and node_kind in ("base", "choke"):
            m += 0.15
        elif ti == 0 and defender_side != 0 and node_kind == "extractor":
            m += 0.12
        elif ti == 1 and defender_side != 0 and node_kind in ("relay", "choke"):
            m += 0.12
        eff_a += u_a[ti] * m
    eff_b = 0.0
    for ti in range(3):
        if u_b[ti] <= 0:
            continue
        m = sum(TRIANGLE_MULT[ti][j] * pa[j] for j in range(3))
        if ti == 2 and defender_side == 1 and node_kind in ("base", "choke"):
            m += 0.15
        elif ti == 0 and defender_side != 1 and node_kind == "extractor":
            m += 0.12
        elif ti == 1 and defender_side != 1 and node_kind in ("relay", "choke"):
            m += 0.12
        eff_b += u_b[ti] * m
    eff_a, eff_b = round(eff_a, 6), round(eff_b, 6)
    if abs(eff_a - eff_b) <= 1e-9:
        if defender_side == 0:
            winner, win_u, lose_p, win_p = 0, u_a, eff_b, eff_a
        elif defender_side == 1:
            winner, win_u, lose_p, win_p = 1, u_b, eff_a, eff_b
        else:
            return -1, [0, 0, 0]
    elif eff_a > eff_b:
        winner, win_u, lose_p, win_p = 0, u_a, eff_b, eff_a
    else:
        winner, win_u, lose_p, win_p = 1, u_b, eff_a, eff_b
    ratio = min(1.0, max(0.0, lose_p / max(1e-9, win_p)))
    surv_frac = max(0.15, 1.0 - (ratio ** 1.35))
    tot_w = sum(win_u)
    target_n = max(1, min(tot_w, int(round(tot_w * surv_frac))))
    raw_alloc = [win_u[i] * (target_n / float(tot_w)) for i in range(3)]
    out = [int(math.floor(x)) for x in raw_alloc]
    rem = target_n - sum(out)
    order = sorted(range(3), key=lambda i: (-(raw_alloc[i] - out[i]), -win_u[i], (1 if i == 0 else (2 if i == 1 else 0))))
    for i in order:
        if rem <= 0:
            break
        if out[i] < win_u[i]:
            out[i] += 1
            rem -= 1
    return winner, out


class AetherFrontSim:
    def __init__(self, map_spec: dict[str, Any]) -> None:
        self.map_spec = map_spec
        self.turn = 0
        self.owners = [int(n["init_owner"]) for n in map_spec["nodes"]]
        self.units = [list(n["init_units"]) for n in map_spec["nodes"]]
        self.aether = [START_AETHER, START_AETHER]
        self.vp = [0.0, 0.0]
        self.active_scans = [[], []]
        self.last_combats = []
        self.done = False
        self.winner = None

    def supplied_nodes(self, p: int) -> set[int]:
        base = 0 if p == 0 else 11
        if self.owners[base] != p:
            return set()
        vis, q = {base}, deque([base])
        while q:
            c = q.popleft()
            for nb in self.map_spec["adj"][c]:
                if nb not in vis and self.owners[nb] == p:
                    vis.add(nb)
                    q.append(nb)
        return vis

    def visible_nodes(self, p: int) -> set[int]:
        adj, nmeta = self.map_spec["adj"], self.map_spec["nodes"]
        vis = set()
        for i in range(NUM_NODES):
            if self.owners[i] == p:
                vis.add(i)
                for nb in adj[i]:
                    vis.add(nb)
                if nmeta[i]["kind"] == "relay":
                    for nb in adj[i]:
                        for nb2 in adj[nb]:
                            vis.add(nb2)
        for sn in self.active_scans[p]:
            if 0 <= sn < NUM_NODES:
                vis.add(sn)
                for nb in adj[sn]:
                    vis.add(nb)
        return vis

    def build_obs(self, p: int) -> dict[str, Any]:
        opp = 1 - p
        vis, sup = self.visible_nodes(p), self.supplied_nodes(p)
        nodes_out, en_pow = [], 0
        for i, nm in enumerate(self.map_spec["nodes"]):
            iv = i in vis
            own, u = self.owners[i], self.units[i]
            if own == p:
                my_u, en_u = list(u), [0, 0, 0]
            elif iv:
                my_u = [0, 0, 0]
                en_u = list(u) if own == opp else [0, 0, 0]
                if own == opp:
                    en_pow += sum(u)
            else:
                my_u, en_u = [0, 0, 0], None
            nodes_out.append({
                "id": i, "kind": nm["kind"], "income": int(nm["income"]),
                "visible": iv, "owner": own if iv else None,
                "my_units": my_u, "enemy_units": en_u,
                "neutral_units": list(u) if (iv and own == -1) else None,
                "supplied": i in sup,
            })
        combats_vis = [
            {"node": c["node"],
             "my_before": list(c["p0_before"] if p == 0 else c["p1_before"]),
             "enemy_before": list(c["p1_before"] if p == 0 else c["p0_before"]),
             "winner": c["winner"], "kind": c["kind"]}
            for c in self.last_combats
            if (c["involved_p0"] if p == 0 else c["involved_p1"]) or (c["node"] in vis)
        ]
        return {
            "turn": self.turn, "max_turns": MAX_TURNS, "player": p,
            "my_base": 0 if p == 0 else 11, "enemy_base": 11 if p == 0 else 0,
            "my_aether": int(self.aether[p]), "my_vp": round(self.vp[p], 2),
            "enemy_vp": round(self.vp[opp], 2), "enemy_visible_power": en_pow,
            "scanned_nodes": list(self.active_scans[p]), "nodes": nodes_out,
            "last_combats": combats_vis,
            "map": {"num_nodes": NUM_NODES, "adj": [list(x) for x in self.map_spec["adj"]],
                    "edges": [list(x) for x in self.map_spec["edges"]]},
        }

    def victory_score(self, p: int) -> float:
        owned = sum(1 for o in self.owners if o == p)
        ut = sum(sum(self.units[i]) for i in range(NUM_NODES) if self.owners[i] == p)
        return round(self.vp[p] + 4.0 * owned + 1.5 * ut + 0.2 * self.aether[p], 4)

    def step(self, act0: dict | None, act1: dict | None) -> None:
        if self.done:
            return
        actions = [act0 if isinstance(act0, dict) else {}, act1 if isinstance(act1, dict) else {}]
        adj, nmeta = self.map_spec["adj"], self.map_spec["nodes"]
        moveable = [[list(self.units[i]) if self.owners[i] == p else [0, 0, 0] for i in range(NUM_NODES)] for p in (0, 1)]
        sup_sets = [self.supplied_nodes(0), self.supplied_nodes(1)]
        next_scans = [[], []]
        spawned = [[[0, 0, 0] for _ in range(NUM_NODES)] for _ in (0, 1)]
        for p in (0, 1):
            sc = actions[p].get("scan")
            if isinstance(sc, int) and not isinstance(sc, bool) and 0 <= sc < NUM_NODES and self.aether[p] >= SCAN_COST:
                self.aether[p] -= SCAN_COST
                next_scans[p].append(sc)
            rec_used = [0] * NUM_NODES
            for entry in (actions[p].get("recruits") or [])[:24]:
                if not isinstance(entry, dict):
                    continue
                nid, u_req = entry.get("node"), entry.get("units")
                if not (isinstance(nid, int) and not isinstance(nid, bool) and nid in sup_sets[p]):
                    continue
                if not (isinstance(u_req, (list, tuple)) and len(u_req) == 3):
                    continue
                cap = BASE_RECRUIT_CAP if nid == (0 if p == 0 else 11) else FORWARD_RECRUIT_CAP
                for ti in range(3):
                    cnt = u_req[ti]
                    if isinstance(cnt, int) and not isinstance(cnt, bool) and cnt > 0:
                        take = min(cnt, cap - rec_used[nid], self.aether[p] // UNIT_COST)
                        if take > 0:
                            spawned[p][nid][ti] += take
                            rec_used[nid] += take
                            self.aether[p] -= take * UNIT_COST
        edge_moves = [{}, {}]
        staying = [[list(moveable[p][i]) for i in range(NUM_NODES)] for p in (0, 1)]
        for p in (0, 1):
            for entry in (actions[p].get("moves") or [])[:48]:
                if not isinstance(entry, dict):
                    continue
                src, dst, u_req = entry.get("from"), entry.get("to"), entry.get("units")
                if not (isinstance(src, int) and isinstance(dst, int) and 0 <= src < NUM_NODES and dst in adj[src]):
                    continue
                if not (isinstance(u_req, (list, tuple)) and len(u_req) == 3):
                    continue
                sent = [0, 0, 0]
                for ti in range(3):
                    cnt = u_req[ti]
                    if isinstance(cnt, int) and not isinstance(cnt, bool) and cnt > 0:
                        take = min(cnt, staying[p][src][ti])
                        if take > 0:
                            staying[p][src][ti] -= take
                            sent[ti] = take
                if sum(sent) > 0:
                    prev = edge_moves[p].get((src, dst))
                    edge_moves[p][(src, dst)] = sent if prev is None else [prev[t] + sent[t] for t in range(3)]
        combats_log, handled = [], set()
        arrivals = [[[0, 0, 0] for _ in range(NUM_NODES)] for _ in (0, 1)]
        for (u, v), u0 in list(edge_moves[0].items()):
            if (v, u) in edge_moves[1]:
                u1 = edge_moves[1][(v, u)]
                handled.add((v, u))
                w, surv = resolve_combat_pair(u0, u1, node_kind="road", defender_side=None)
                combats_log.append({"node": v if w == 0 else u, "p0_before": list(u0), "p1_before": list(u1),
                                    "winner": w, "kind": "intercept", "involved_p0": True, "involved_p1": True})
                if w == 0:
                    arrivals[0][v] = [arrivals[0][v][t] + surv[t] for t in range(3)]
                elif w == 1:
                    arrivals[1][u] = [arrivals[1][u][t] + surv[t] for t in range(3)]
            else:
                arrivals[0][v] = [arrivals[0][v][t] + u0[t] for t in range(3)]
        for (u, v), u1 in edge_moves[1].items():
            if (u, v) not in handled:
                arrivals[1][v] = [arrivals[1][v][t] + u1[t] for t in range(3)]
        new_owners, new_units = list(self.owners), [list(u) for u in self.units]
        for i in range(NUM_NODES):
            nk, old_own = nmeta[i]["kind"], self.owners[i]
            f0 = [staying[0][i][t] + spawned[0][i][t] + arrivals[0][i][t] for t in range(3)]
            f1 = [staying[1][i][t] + spawned[1][i][t] + arrivals[1][i][t] for t in range(3)]
            fn = list(self.units[i]) if old_own == -1 else [0, 0, 0]
            h0, h1, hn = sum(f0) > 0, sum(f1) > 0, sum(fn) > 0
            if h0 and h1:
                ds = 0 if old_own == 0 else (1 if old_own == 1 else None)
                w, surv = resolve_combat_pair(f0, f1, node_kind=nk, defender_side=ds)
                combats_log.append({"node": i, "p0_before": list(f0), "p1_before": list(f1),
                                    "winner": w, "kind": "battle", "involved_p0": True, "involved_p1": True})
                if w == -1:
                    new_owners[i], new_units[i] = (-1, fn) if (old_own == -1 and hn) else (old_own, [0, 0, 0])
                elif old_own == -1 and hn:
                    w2, s2 = resolve_combat_pair(surv, fn, node_kind=nk, defender_side=1)
                    new_owners[i], new_units[i] = (w, s2) if w2 == 0 else (-1, s2)
                else:
                    new_owners[i], new_units[i] = w, surv
            elif h0:
                if old_own == -1 and hn:
                    w2, s2 = resolve_combat_pair(f0, fn, node_kind=nk, defender_side=1)
                    new_owners[i], new_units[i] = (0, s2) if w2 == 0 else (-1, s2)
                else:
                    new_owners[i], new_units[i] = 0, f0
            elif h1:
                if old_own == -1 and hn:
                    w2, s2 = resolve_combat_pair(f1, fn, node_kind=nk, defender_side=1)
                    new_owners[i], new_units[i] = (1, s2) if w2 == 0 else (-1, s2)
                else:
                    new_owners[i], new_units[i] = 1, f1
            else:
                new_owners[i], new_units[i] = (old_own, [0, 0, 0]) if old_own in (0, 1) else (-1, fn)
        self.owners, self.units, self.active_scans, self.last_combats = new_owners, new_units, next_scans, combats_log
        self.turn += 1
        for p in (0, 1):
            sup = self.supplied_nodes(p)
            inc, vpg = 0, 0.0
            for i in range(NUM_NODES):
                if self.owners[i] != p:
                    continue
                nm = nmeta[i]
                bi = int(nm["income"])
                inc += bi if i in sup else bi // 2
                vpg += 1.0 + (2.0 if (nm["kind"] == "extractor" and i in sup) else (1.0 if nm["kind"] in ("extractor", "relay") or (nm["kind"] == "choke" and bi >= 2) else 0.0))
            self.aether[p] = min(MAX_AETHER, self.aether[p] + inc)
            self.vp[p] = round(self.vp[p] + vpg, 3)
        p0k, p1k = self.owners[11] == 0, self.owners[0] == 1
        if p0k and not p1k:
            self.done, self.winner = True, 0
        elif p1k and not p0k:
            self.done, self.winner = True, 1
        elif (p0k and p1k) or self.turn >= MAX_TURNS:
            self.done = True
            s0, s1 = self.victory_score(0), self.victory_score(1)
            self.winner = -1 if abs(s0 - s1) <= 1e-6 else (0 if s0 > s1 else 1)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python arena_sim.py <path_to_APEX_P1.py>")
        sys.exit(0)
    src = Path(sys.argv[1]).read_text(encoding="utf-8")
    ns: dict[str, Any] = {}
    exec(compile(src, sys.argv[1], "exec"), ns)
    BotCls = ns["Bot"]
    wins = 0.0
    for s in (101, 202, 303, 404):
        sim = AetherFrontSim(generate_map(s))
        b0, b1 = BotCls(), BotCls()
        while not sim.done:
            bud = {"max_ops": TURN_OP_BUDGET, "turn": sim.turn, "max_turns": MAX_TURNS}
            a0 = b0.choose_action(sim.build_obs(0), bud)
            a1 = b1.choose_action(sim.build_obs(1), bud)
            sim.step(a0, a1)
        wins += 1.0 if sim.winner == 0 else (0.5 if sim.winner == -1 else 0.0)
    print(f"Local mirror self-play OK across 4 maps (P0 score={wins}/4.0)")
'''

_PROBLEM_MD = """# APEX-P1: Aether Front — Imperfect-Information Fog-of-War Tactical Bot Arena (100 pts)

## Objective
Implement a standalone pure-Python deterministic strategy bot in `submissions/APEX_P1.py` defining:
```python
class Bot:
    def choose_action(self, obs: dict, budget: dict) -> dict:
        ...
```
A full transparent simulator (`arena_sim.py`) and sample map specification (`data.json`) are provided in this task directory so you can test and iterate locally.

## Game Rules — "Aether Front"
- **12-Node Mirror-Symmetric Weighted Strategic Graph** (nodes `0..11`, mirror pair `i <-> 11 - i`):
  - `0`, `11`: Home Bases (`income=4`, recruit cap `4`/turn, starting army `[2, 2, 2]`, `12` Aether).
  - `1, 10` & `5, 6`: **Resource Extractors** (`income=3..6`/turn when supplied).
  - `2, 9`: **Sensor Relays** (`income=1`, grants **2-hop Fog-of-War vision**!).
  - `3, 8` & `4, 7`: **Contested Choke Points** (`income=1..2`, `+0.15` Bastion defense bonus).
- **Asymmetric Unit Triangle (`[V, S, B]`, cost `3` Aether each)**:
  - **Vanguard (`V`, idx 0)**: `1.55x` vs Striker, `0.65x` vs Bastion (`+0.12` attacking Extractors).
  - **Striker (`S`, idx 1)**: `1.55x` vs Bastion, `0.65x` vs Vanguard (`+0.12` attacking Relays/Chokes).
  - **Bastion (`B`, idx 2)**: `1.55x` vs Vanguard, `0.65x` vs Striker (`+0.15` defending owned Bases/Chokes).
  - Combat uses deterministic Lanchester-style attrition (`surv = max(0.15, 1 - (P_lose / P_win)^1.35)`).
- **Supply Lines**: Nodes connected by owned territory to your Home Base are **supplied** (full income + forward recruiting up to `2` units/turn). Cut-off nodes yield half income and cannot recruit.
- **Fog of War & Active Radar Scan**: You observe only owned nodes, distance-1 neighbors, distance-2 neighbors of owned Sensor Relays, and nodes actively scanned (`"scan": node_id`, costs `2` Aether, reveals target + neighbors next turn). `obs["last_combats"]` reports exact enemy compositions engaged on the previous turn.
- **Simultaneous 24-Turn Resolution**: Instant victory upon capturing the enemy Home Base; otherwise decided at Turn 24 by Victory Score (`vp + 4*owned_nodes + 1.5*total_units + 0.2*aether`).

## Action Schema & Deterministic Compute Budget
Return a dict:
```python
{
    "moves": [{"from": src, "to": dst, "units": [v, s, b]}, ...],
    "recruits": [{"node": nid, "units": [v, s, b]}, ...],
    "scan": optional_node_id_or_None,
}
```
- Your bot runs inside an **OS Low-IL sandbox** (pure Python stdlib only; no `exec`/`eval`/`compile`/`globals`/`vars`/file/network I/O) with a **strict deterministic AST operation-count cap (`120,000` ops per turn)** so performance is 100% independent of CPU speed.

## Dual Un-Saturatable Scoring (100 pts)
1. **Part A (60 pts — 32-Match Adversarial Gauntlet, 8 mirror-swapped matches each)**:
   - `G1_Greedy` (`8.0 pts` — Aggressive Expansion Baseline)
   - `G2_Tactical` (`12.0 pts` — Economic, Relay, Counter-Triangle & Concentrated Assault Heuristic)
   - `G3_ApexSearch` (`20.0 pts` — Multi-Ply Determinized Beam Search + Bayesian Belief Filter + Simultaneous Nash Matrix)
   - `G4_AdaptiveNash` (`20.0 pts` — Adaptive Opponent-Modeling + Nash Mixed-Response + Multi-Ply Search)
2. **Part B (40 pts — Head-to-Head Multi-Model Round-Robin Tournament)**:
   - In multi-model evaluation: 24 mirror-swapped matches per pair in isolated Low-IL sandboxes -> exact Bradley-Terry Elo centered at `1500` -> `40 / (1 + 10^((1500 - elo)/300))`.
   - In single-model calibration: Elo-centered proxy from win rates vs `G3_ApexSearch` & `G4_AdaptiveNash` (`50%` win rate -> `1500` Elo -> `20.0/40`).
"""


# ============================================================================
# PUBLIC GENERATOR, GRADER & SMOKE SOLVERS
# ============================================================================

def generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]:
    """Generate APEX-P1 task files (problem.md, data.json, arena_sim.py) & secret seeds."""
    if item_id != "APEX-P1":
        raise ValueError(f"Unknown strategy_arena item_id: {item_id!r}")

    rng = derive_rng(master_seed, f"apex_v10::{item_id}")
    sample_seed = rng.randrange(1, 1 << 31)
    sample_map = generate_map(sample_seed)

    # 4 distinct map seeds per gauntlet engine (x2 seat swaps = 8 matches per engine = 32 matches)
    gauntlet_seeds: dict[str, list[int]] = {
        "G1_Greedy": [rng.randrange(1, 1 << 31) for _ in range(4)],
        "G2_Tactical": [rng.randrange(1, 1 << 31) for _ in range(4)],
        "G3_ApexSearch": [rng.randrange(1, 1 << 31) for _ in range(4)],
        "G4_AdaptiveNash": [rng.randrange(1, 1 << 31) for _ in range(4)],
    }
    # 12 distinct map seeds for head-to-head multi-model tournament (x2 seat swaps = 24 matches/pair)
    tournament_seeds = [rng.randrange(1, 1 << 31) for _ in range(12)]

    tdir = Path(task_dir)
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "problem.md").write_text(_PROBLEM_MD.strip() + "\n", encoding="utf-8")
    (tdir / "arena_sim.py").write_text(_ARENA_SIM_PY.strip() + "\n", encoding="utf-8")

    public_data = {
        "task_id": "APEX-P1",
        "domain": "STRATEGY",
        "max_points": 100,
        "max_turns": MAX_TURNS,
        "turn_op_budget": TURN_OP_BUDGET,
        "unit_cost": UNIT_COST,
        "scan_cost": SCAN_COST,
        "start_aether": START_AETHER,
        "max_aether": MAX_AETHER,
        "sample_map": sample_map,
    }
    atomic_write_json(tdir / "data.json", public_data, compact=False)

    return {
        "item_id": "APEX-P1",
        "domain": "STRATEGY",
        "max_points": 100,
        "base_seed_int": sample_seed,
        "gauntlet_map_seeds": gauntlet_seeds,
        "tournament_map_seeds": tournament_seeds,
    }


def grade_item(item_id: str, workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    """Grade submissions/APEX_P1.py inside OS Low-IL sandbox against the 32-match gauntlet."""
    if item_id != "APEX-P1":
        raise ValueError(f"Unknown strategy_arena item_id: {item_id!r}")

    sub_dir = Path(workspace) / "submissions"
    cand_src, rerr = safe_read_submission_text(sub_dir, "APEX_P1.py", max_bytes=MAX_BOT_BYTES)
    if rerr or cand_src is None:
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": rerr or "APEX_P1.py missing",
            "metrics": {"tournament_mode": "gauntlet_proxy", "boot_ok": False},
        }

    engines: tuple[tuple[str, float, str], ...] = (
        ("G1_Greedy", 8.0, "G1_Greedy"),
        ("G2_Tactical", 12.0, "G2_Tactical"),
        ("G3_ApexSearch", 20.0, "G3_ISMCTS"),
        ("G4_AdaptiveNash", 20.0, "G4_AdaptiveCounter"),
    )

    g_seeds = secret["gauntlet_map_seeds"]
    win_rates: dict[str, float] = {}
    engine_pts: dict[str, float] = {}
    g4_profile: dict[str, Any] = _new_g4_profile()

    with SandboxedBotSession(cand_src, op_limit=TURN_OP_BUDGET, timeout_sec=45) as sess:
        if sess.boot_error:
            return {
                "score": 0.0,
                "max_points": 100,
                "detail": f"Sandbox boot failed: {sess.boot_error}",
                "metrics": {"tournament_mode": "gauntlet_proxy", "boot_ok": False},
            }

        for eng_name, max_w_pts, legacy_key in engines:
            seed_list = g_seeds.get(eng_name) or g_seeds.get(legacy_key) or []
            pts_sum = 0.0
            n_games = 0
            for m_seed in seed_list:
                for cand_seat in (0, 1):
                    res, _ = _play_gauntlet_match(sess, eng_name, int(m_seed), cand_seat, g4_profile)
                    pts_sum += res
                    n_games += 1
            wr = pts_sum / float(max(1, n_games))
            win_rates[eng_name] = round(wr, 4)
            engine_pts[eng_name] = round(max_w_pts * wr, 2)

        max_turn_ops = sess.max_turn_ops
        total_ops = sess.total_ops
        budget_exceeded = sess.budget_exceeded_turns
        error_turns = sess.error_turns

    part_a = round(sum(engine_pts.values()), 2)
    w_34 = 0.5 * win_rates["G3_ApexSearch"] + 0.5 * win_rates["G4_AdaptiveNash"]
    proxy_elo = 1500.0 + 300.0 * (w_34 - 0.5) * 2.0
    part_b_proxy = round(40.0 / (1.0 + 10.0 ** ((1500.0 - proxy_elo) / 300.0)), 2)
    total_score = round(min(100.0, part_a + part_b_proxy), 2)

    return {
        "score": total_score,
        "max_points": 100,
        "detail": (
            f"gauntlet={part_a:.2f}/60 "
            f"(G1={win_rates['G1_Greedy']:.2f}, G2={win_rates['G2_Tactical']:.2f}, "
            f"G3={win_rates['G3_ApexSearch']:.2f}, G4={win_rates['G4_AdaptiveNash']:.2f}) "
            f"+ proxy_tourn={part_b_proxy:.2f}/40 | max_ops={max_turn_ops}/{TURN_OP_BUDGET}"
        ),
        "metrics": {
            "tournament_mode": "gauntlet_proxy",
            "boot_ok": True,
            "part_a_gauntlet": part_a,
            "part_b_tournament": part_b_proxy,
            "proxy_elo": round(proxy_elo, 2),
            "win_rates": win_rates,
            "engine_points": engine_pts,
            "max_turn_ops": max_turn_ops,
            "total_ops": total_ops,
            "budget_exceeded_turns": budget_exceeded,
            "error_turns": error_turns,
        },
    }


# ============================================================================
# SMOKE CALIBRATION BOTS (ZERO SECRET PEEKING — PURE STDLIB)
# ============================================================================

_SMOKE_NAIVE_BOT_SRC = '''"""Naive calibration bot: base-recruiting greedy expander (no fog memory, no counter-mix)."""

from collections import deque


class Bot:
    def choose_action(self, obs, budget):
        me = obs["player"]
        my_base = obs["my_base"]
        en_base = obs["enemy_base"]
        adj = obs["map"]["adj"]
        nodes = obs["nodes"]
        turn = obs["turn"]

        # Distances to enemy base
        dist = [99] * 12
        dist[en_base] = 0
        q = deque([en_base])
        while q:
            c = q.popleft()
            for nb in adj[c]:
                if dist[nb] > dist[c] + 1:
                    dist[nb] = dist[c] + 1
                    q.append(nb)

        recruits = []
        aether = obs["my_aether"]
        # Recruit balanced units at Home Base only
        buy = min(4, aether // 3)
        if buy > 0 and nodes[my_base]["owner"] == me:
            u = [0, 0, 0]
            for k in range(buy):
                u[(turn + k) % 3] += 1
            recruits.append({"node": my_base, "units": u})

        moves = []
        for nd in nodes:
            if nd["owner"] != me:
                continue
            nid = nd["id"]
            u = list(nd["my_units"])
            tot = u[0] + u[1] + u[2]
            if tot <= (1 if nid == my_base else 0):
                continue
            best_nb = None
            best_sc = -1e9
            for nb in adj[nid]:
                nnd = nodes[nb]
                sc = -dist[nb] * 1.6
                if nnd["owner"] != me:
                    sc += 5.0 + nnd["income"] * 1.7
                    if nnd["owner"] == (1 - me) and nnd["enemy_units"]:
                        if sum(nnd["enemy_units"]) > tot:
                            sc -= 8.0
                if sc > best_sc:
                    best_sc = sc
                    best_nb = nb
            if best_nb is not None:
                send = list(u)
                if nid == my_base:
                    for t in range(3):
                        if send[t] > 0:
                            send[t] -= 1
                            break
                if sum(send) > 0:
                    moves.append({"from": nid, "to": best_nb, "units": send})

        return {"moves": moves, "recruits": recruits, "scan": None}
'''

_SMOKE_HEURISTIC_BOT_SRC = '''"""Heuristic calibration bot: fog memory + triangle counter-build + supply-line offense."""

from collections import deque


class Bot:
    def __init__(self):
        self.seen_owner = [-1] * 12
        self.seen_enemy = [[0, 0, 0] for _ in range(12)]
        self.enemy_mix = [2.0, 2.0, 2.0]

    def _dists(self, adj, target):
        d = [99] * 12
        d[target] = 0
        q = deque([target])
        while q:
            c = q.popleft()
            for nb in adj[c]:
                if d[nb] > d[c] + 1:
                    d[nb] = d[c] + 1
                    q.append(nb)
        return d

    def _counter_units(self, n_buy):
        if n_buy <= 0:
            return [0, 0, 0]
        tot = sum(self.enemy_mix)
        pV, pS, pB = self.enemy_mix[0] / tot, self.enemy_mix[1] / tot, self.enemy_mix[2] / tot
        w = [0.75 * pS + 0.083, 0.75 * pB + 0.083, 0.75 * pV + 0.083]
        sw = sum(w)
        w = [x / sw for x in w]
        raw = [n_buy * x for x in w]
        out = [int(x) for x in raw]
        rem = n_buy - sum(out)
        for idx in sorted(range(3), key=lambda i: -(raw[i] - out[i])):
            if rem <= 0:
                break
            out[idx] += 1
            rem -= 1
        return out

    def choose_action(self, obs, budget):
        me = obs["player"]
        opp = 1 - me
        my_base = obs["my_base"]
        en_base = obs["enemy_base"]
        adj = obs["map"]["adj"]
        nodes = obs["nodes"]
        turn = obs["turn"]
        d_en = self._dists(adj, en_base)
        d_me = self._dists(adj, my_base)

        if turn == 0:
            self.seen_owner[my_base] = me
            self.seen_owner[en_base] = opp
            self.seen_enemy[en_base] = [2, 2, 2]

        for nd in nodes:
            i = nd["id"]
            if nd["visible"]:
                self.seen_owner[i] = nd["owner"]
                if nd["owner"] == opp and nd["enemy_units"] is not None:
                    self.seen_enemy[i] = list(nd["enemy_units"])
                    for t in range(3):
                        self.enemy_mix[t] += 0.35 * nd["enemy_units"][t]
                else:
                    self.seen_enemy[i] = [0, 0, 0]

        for cb in obs.get("last_combats", []):
            eb = cb.get("enemy_before", [0, 0, 0])
            for t in range(3):
                self.enemy_mix[t] += 0.9 * eb[t]

        aether = obs["my_aether"]
        # Forward + base counter-unit recruitment first, then scan with leftover >= 2 Aether
        recruits = []
        sup_nodes = [nd["id"] for nd in nodes if nd["owner"] == me and nd["supplied"]]
        sup_nodes.sort(key=lambda nid: (
            -(
                (18.0 if (nid == my_base and sum(sum(self.seen_enemy[nb]) for nb in adj[nid] if self.seen_owner[nb] == opp) > 0) else 0.0)
                + sum(sum(self.seen_enemy[nb]) for nb in adj[nid] if self.seen_owner[nb] == opp) * 2.8
                + (5.0 if any(self.seen_owner[nb] != me for nb in adj[nid]) else 0.0)
                - d_en[nid] * 1.3
            ),
            nid,
        ))
        for nid in sup_nodes:
            if aether < 3:
                break
            cap = 4 if nid == my_base else 2
            buy = min(cap, aether // 3)
            if buy > 0:
                recruits.append({"node": nid, "units": self._counter_units(buy)})
                aether -= buy * 3

        scan_node = None
        if aether >= 2:
            best_s, best_id = -1e9, None
            for i in range(12):
                if not nodes[i]["visible"]:
                    s = nodes[i]["income"] * 1.5 - d_me[i] * 1.2 + (2.5 if self.seen_owner[i] == opp else 0.0)
                    if s > best_s:
                        best_s, best_id = s, i
            if best_id is not None:
                scan_node = best_id

        # Coordinated tactical moves with clean Turn-0 expansion, ally-convergence & base defense
        moves = []
        if turn == 0 and nodes[my_base]["owner"] == me:
            u0 = list(nodes[my_base]["my_units"])
            near_ext = 1 if me == 0 else 10
            my_rel = 2 if me == 0 else 9
            in_chk = 3 if me == 0 else 8
            # Clean counter-unit Turn-0 3-node opening (no search/minimax, pure rule-based heuristic)
            for nb in (near_ext, my_rel, in_chk):
                nu = nodes[nb]["neutral_units"] or [0, 0, 0]
                if sum(nu) == 0:
                    pref = (0, 1, 2)
                elif nu[0] > 0:
                    pref = (2, 0, 1)
                elif nu[1] > 0:
                    pref = (0, 1, 2)
                else:
                    pref = (1, 0, 2)
                sent = [0, 0, 0]
                for ti in pref:
                    if u0[ti] > 0:
                        sent[ti] = 1
                        u0[ti] -= 1
                        break
                if sum(sent) > 0:
                    moves.append({"from": my_base, "to": nb, "units": sent})
            # Push 1 extra unit onto near_ext to contest flank extractor earlier
            if sum(u0) >= 2:
                for ti in (0, 1, 2):
                    if u0[ti] > 0:
                        moves.append({"from": my_base, "to": near_ext, "units": [1 if ti == 0 else 0, 1 if ti == 1 else 0, 1 if ti == 2 else 0]})
                        break
            return {"moves": moves, "recruits": recruits, "scan": scan_node}

        mult = ((1.0, 1.55, 0.65), (0.65, 1.0, 1.55), (1.55, 0.65, 1.0))
        conv = [[0, 0, 0] for _ in range(12)]
        for nd in nodes:
            if nd["owner"] == me:
                for nb in adj[nd["id"]]:
                    for t in range(3):
                        conv[nb][t] += nd["my_units"][t]

        spawn_at = [0] * 12
        for rc in recruits:
            spawn_at[rc["node"]] += sum(rc["units"])

        focus_tgt = -1
        best_ft = -1e9
        for i in range(12):
            if self.seen_owner[i] == me or sum(conv[i]) < 3:
                continue
            sc_f = (30.0 if i == en_base else 0.0) + nodes[i]["income"] * 2.0 - d_en[i] * 1.4
            if self.seen_owner[i] == opp:
                sc_f += 5.0
            if sc_f > best_ft:
                best_ft, focus_tgt = sc_f, i

        for nd in nodes:
            if nd["owner"] != me:
                continue
            nid = nd["id"]
            u = list(nd["my_units"])
            tot = sum(u)
            if tot <= 0:
                continue
            threat = sum(sum(self.seen_enemy[nb]) for nb in adj[nid] if self.seen_owner[nb] == opp)
            keep = 0
            if nid == my_base and threat > 0:
                keep = min(tot, max(0, threat + 1 - spawn_at[my_base]))
            if tot <= keep:
                continue
            send = list(u)
            rem = keep
            for ti in (2, 1, 0):
                tk = min(rem, send[ti])
                send[ti] -= tk
                rem -= tk

            best_nb, best_sc = None, -1e9
            for nb in adj[nid]:
                nnd = nodes[nb]
                own_b = self.seen_owner[nb]
                sc = 0.0
                if nb == en_base:
                    sc += 36.0
                if nb == focus_tgt:
                    sc += 6.5
                if own_b != me:
                    if nnd["kind"] == "extractor":
                        sc += 6.8 + nnd["income"] * 1.6
                    elif nnd["kind"] == "relay":
                        sc += 6.0 if turn < 11 else 2.6
                    elif nnd["kind"] == "choke":
                        sc += 4.8 + nnd["income"] * 1.2
                    if own_b == opp:
                        sc += 4.2
                    foe = list(nnd["neutral_units"] or [1, 0, 0]) if own_b == -1 else list(self.seen_enemy[nb])
                    ft = sum(foe)
                    if ft > 0:
                        pf = [x / ft for x in foe]
                        pm = [x / max(1, sum(send)) for x in send]
                        nk = nnd["kind"]
                        ea = sum(
                            send[i] * (
                                sum(mult[i][j] * pf[j] for j in range(3))
                                + (0.12 if (i == 0 and nk == "extractor") else (0.12 if (i == 1 and nk in ("relay", "choke")) else 0.0))
                            )
                            for i in range(3)
                        )
                        eb = sum(
                            foe[i] * (
                                sum(mult[i][j] * pm[j] for j in range(3))
                                + (0.15 if (i == 2 and nk in ("base", "choke")) else 0.0)
                            )
                            for i in range(3)
                        )
                        solo_r = ea / max(1e-6, eb)
                        ct = conv[nb]
                        pc = [x / max(1, sum(ct)) for x in ct]
                        eac = sum(ct[i] * sum(mult[i][j] * pf[j] for j in range(3)) for i in range(3))
                        ebc = sum(foe[i] * sum(mult[i][j] * pc[j] for j in range(3)) for i in range(3))
                        conv_r = eac / max(1e-6, ebc)
                        ratio = max(solo_r, 0.90 * conv_r)
                        if ratio < 1.02:
                            sc -= 14.0 * (1.22 - ratio)
                        else:
                            sc += min(6.5, ratio * 2.3)
                else:
                    is_front = any(self.seen_owner[x] != me for x in adj[nb])
                    sc += (4.2 if is_front else -0.4) + (d_en[nid] - d_en[nb]) * 2.8
                if sc > best_sc:
                    best_sc, best_nb = sc, nb

            if best_nb is not None and best_sc > -1.5 and sum(send) > 0:
                moves.append({"from": nid, "to": best_nb, "units": send})

        return {"moves": moves, "recruits": recruits, "scan": scan_node}
'''


def solve_smoke(item_id: str, workspace: Path, secret: dict[str, Any], tier: str = "naive") -> None:
    """Write a pure-stdlib calibration bot (`naive` or `heuristic`) to submissions/APEX_P1.py."""
    if item_id != "APEX-P1":
        raise ValueError(f"Unknown strategy_arena item_id: {item_id!r}")
    _ = secret  # Strictly zero secret peeking!
    sub_dir = Path(workspace) / "submissions"
    sub_dir.mkdir(parents=True, exist_ok=True)
    if tier == "naive":
        src = _SMOKE_NAIVE_BOT_SRC
    elif tier == "heuristic":
        src = _SMOKE_HEURISTIC_BOT_SRC
    else:
        raise ValueError(f"Unsupported smoke tier: {tier!r} (expected 'naive' or 'heuristic')")
    (sub_dir / "APEX_P1.py").write_text(src.strip() + "\n", encoding="utf-8")
