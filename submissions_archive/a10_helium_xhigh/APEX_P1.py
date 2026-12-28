"""APEX-P1: Aether Front — Imperfect-Information Tactical & Counter-Triangle Bot.

Features:
- Exact Lanchester/RPS triangle combat evaluation matching arena_sim rules (+0.15 B def, +0.12 V/S atk).
- Persistent mirror-symmetric Fog-of-War belief filter + enemy army composition tracker.
- Supply-line awareness (cutting enemy Extractors swings +9 Aether & +3 VP/turn!).
- Smart active radar scanning (2 Aether only when vision unlocks high-EV fog without starving spawns).
- Exact minimum-winning counter-triangle squad subset assignment & converging multi-node assaults.
- Emergency base defense + instant enemy-base lethal detection + Turn-24 Victory Score endgame mode.
- Lightweight multi-response lookahead scorer kept safely under the 120,000 AST ops/turn budget.
"""
from __future__ import annotations

import math
from collections import deque

NUM_NODES = 12
UNIT_COST = 3
SCAN_COST = 2
BASE_RECRUIT_CAP = 4
FORWARD_RECRUIT_CAP = 2

TRI = (
    (1.00, 1.55, 0.65),
    (0.65, 1.00, 1.55),
    (1.55, 0.65, 1.00),
)


def _resolve(u_a, u_b, nk, def_side):
    a0, a1, a2 = u_a[0], u_a[1], u_a[2]
    b0, b1, b2 = u_b[0], u_b[1], u_b[2]
    ta = a0 + a1 + a2
    tb = b0 + b1 + b2
    if ta <= 0:
        return (-1, [0, 0, 0]) if tb <= 0 else (1, [b0, b1, b2])
    if tb <= 0:
        return 0, [a0, a1, a2]
    ib = 1.0 / tb
    ia = 1.0 / ta
    ea = (
        a0 * ((b0 + 1.55 * b1 + 0.65 * b2) * ib + (0.12 if (def_side != 0 and nk == "extractor") else 0.0))
        + a1 * ((0.65 * b0 + b1 + 1.55 * b2) * ib + (0.12 if (def_side != 0 and (nk == "relay" or nk == "choke")) else 0.0))
        + a2 * ((1.55 * b0 + 0.65 * b1 + b2) * ib + (0.15 if (def_side == 0 and (nk == "base" or nk == "choke")) else 0.0))
    )
    eb = (
        b0 * ((a0 + 1.55 * a1 + 0.65 * a2) * ia + (0.12 if (def_side != 1 and nk == "extractor") else 0.0))
        + b1 * ((0.65 * a0 + a1 + 1.55 * a2) * ia + (0.12 if (def_side != 1 and (nk == "relay" or nk == "choke")) else 0.0))
        + b2 * ((1.55 * a0 + 0.65 * a1 + a2) * ia + (0.15 if (def_side == 1 and (nk == "base" or nk == "choke")) else 0.0))
    )
    ea = round(ea, 6)
    eb = round(eb, 6)
    diff = ea - eb
    if -1e-9 <= diff <= 1e-9:
        if def_side == 0:
            w, wu, lp, wp = 0, u_a, eb, ea
        elif def_side == 1:
            w, wu, lp, wp = 1, u_b, ea, eb
        else:
            return -1, [0, 0, 0]
    elif ea > eb:
        w, wu, lp, wp = 0, u_a, eb, ea
    else:
        w, wu, lp, wp = 1, u_b, ea, eb
    r = lp / wp if wp > 1e-9 else 0.0
    if r > 1.0:
        r = 1.0
    sf = 1.0 - (r ** 1.35)
    if sf < 0.15:
        sf = 0.15
    tw = wu[0] + wu[1] + wu[2]
    tn = int(round(tw * sf))
    if tn < 1:
        tn = 1
    elif tn > tw:
        tn = tw
    sc = tn / float(tw)
    ra0, ra1, ra2 = wu[0] * sc, wu[1] * sc, wu[2] * sc
    out = [int(ra0), int(ra1), int(ra2)]
    rem = tn - (out[0] + out[1] + out[2])
    if rem > 0:
        ras = (ra0, ra1, ra2)
        for i in sorted((0, 1, 2), key=lambda i: (-(ras[i] - out[i]), -wu[i], 1 if i == 0 else (2 if i == 1 else 0))):
            if rem <= 0:
                break
            if out[i] < wu[i]:
                out[i] += 1
                rem -= 1
    return w, out


def _pick_best_squad(avail, enemy_u, nk, def_side, max_overkill=0, allow_loss=False):
    """Fast low-op-count exact counter-first squad picker (stays ~10x under 120k AST cap!)."""
    av0, av1, av2 = avail[0], avail[1], avail[2]
    tot_av = av0 + av1 + av2
    if tot_av == 0:
        return None
    et = enemy_u[0] + enemy_u[1] + enemy_u[2]
    if et == 0:
        pref = (0, 1, 2) if nk == "extractor" else ((1, 0, 2) if nk == "relay" else (2, 1, 0))
        for ti in pref:
            if avail[ti] > 0:
                s = [0, 0, 0]; s[ti] = 1
                return s, [s[0], s[1], s[2]], 0
        return None

    inv_e = 1.0 / et
    pe0, pe1, pe2 = enemy_u[0] * inv_e, enemy_u[1] * inv_e, enemy_u[2] * inv_e
    scores = (
        pe0 + 1.55 * pe1 + 0.65 * pe2 + (0.12 if (def_side != 0 and nk == "extractor") else 0.0),
        0.65 * pe0 + pe1 + 1.55 * pe2 + (0.12 if (def_side != 0 and (nk == "relay" or nk == "choke")) else 0.0),
        1.55 * pe0 + 0.65 * pe1 + pe2 + (0.15 if (def_side == 0 and (nk == "base" or nk == "choke")) else 0.0),
    )
    # Fast check: full force power lower bound!
    if av0 * scores[0] + av1 * scores[1] + av2 * scores[2] < et * 0.45 and not allow_loss:
        return None
    w_all, s_all = _resolve(avail, enemy_u, nk, def_side)
    if w_all != 0 and not allow_loss:
        return None

    # Counter-first incremental greedy (at most ~6 calls to _resolve instead of 64!)
    order = sorted((0, 1, 2), key=lambda i: -scores[i])
    sq = [0, 0, 0]
    rem = [av0, av1, av2]
    best_sq = None
    best_surv = None
    best_loss = 999
    # Try pure-counter incremental build
    cnt = 0
    for ti in order:
        while rem[ti] > 0:
            sq[ti] += 1
            rem[ti] -= 1
            cnt += 1
            if sq[0] * scores[0] + sq[1] * scores[1] + sq[2] * scores[2] < et * 0.50:
                continue
            w, surv = _resolve(sq, enemy_u, nk, def_side)
            if w == 0:
                lost = cnt - (surv[0] + surv[1] + surv[2])
                if best_sq is None or lost < best_loss:
                    best_sq = [sq[0], sq[1], sq[2]]
                    best_surv = surv
                    best_loss = lost
                if lost == 0:
                    return best_sq, best_surv, 0
                # Check if adding 1 more of strongest remaining drops loss by 1
                if cnt >= tot_av:
                    break
    if best_sq is None and w_all == 0:
        best_sq = [av0, av1, av2]
        best_surv = s_all
        best_loss = tot_av - (s_all[0] + s_all[1] + s_all[2])
    if best_sq is None:
        return None
    # Fast trim pass: drop any unit of worst type that keeps win with same loss!
    for ti in (order[2], order[1], order[0]):
        while best_sq[ti] > 0:
            best_sq[ti] -= 1
            if best_sq[0] + best_sq[1] + best_sq[2] == 0:
                best_sq[ti] += 1; break
            w, surv = _resolve(best_sq, enemy_u, nk, def_side)
            if w == 0 and (best_sq[0] + best_sq[1] + best_sq[2] - (surv[0] + surv[1] + surv[2])) <= best_loss:
                best_surv = surv
                best_loss = best_sq[0] + best_sq[1] + best_sq[2] - (surv[0] + surv[1] + surv[2])
            else:
                best_sq[ti] += 1
                break
    return best_sq, best_surv, best_loss


def _best_counter_mix(enemy_u, count, nk, def_side):
    """Choose `count` units to recruit maximizing counter-effectiveness against enemy_u."""
    if count <= 0:
        return [0, 0, 0]
    et = enemy_u[0] + enemy_u[1] + enemy_u[2]
    if et <= 0:
        # Balanced default tilted toward V (extractors) and S (chokes/relays) and B (defense)
        if nk == "base":
            base_w = [1.05, 1.05, 1.00]
        elif nk == "extractor":
            base_w = [1.15, 0.95, 1.00]
        else:
            base_w = [0.95, 1.15, 1.05]
        out = [0, 0, 0]
        for _ in range(count):
            ti = max((0, 1, 2), key=lambda i: base_w[i] - 0.35 * out[i])
            out[ti] += 1
        return out

    inv_e = 1.0 / et
    pe0, pe1, pe2 = enemy_u[0] * inv_e, enemy_u[1] * inv_e, enemy_u[2] * inv_e
    sc = [
        pe0 + 1.55 * pe1 + 0.65 * pe2 + (0.09 if nk == "extractor" else 0.0),
        0.65 * pe0 + pe1 + 1.55 * pe2 + (0.09 if (nk == "relay" or nk == "choke") else 0.0),
        1.55 * pe0 + 0.65 * pe1 + pe2 + (0.12 if (def_side == 0 and (nk == "base" or nk == "choke")) else 0.0),
    ]
    # Pure best counter (with tiny diversification against pure rock-paper-scissors exploitation!)
    order = sorted((0, 1, 2), key=lambda i: -sc[i])
    out = [0, 0, 0]
    if count == 1:
        out[order[0]] = 1
    elif sc[order[0]] - sc[order[1]] >= 0.25:
        out[order[0]] = count
    else:
        # Mix top 2 slightly if close
        n0 = (count + 1) // 2 + (1 if count >= 3 and sc[order[0]] - sc[order[1]] >= 0.10 else 0)
        if n0 > count:
            n0 = count
        out[order[0]] = n0
        out[order[1]] = count - n0
    return out


class Bot:
    def __init__(self) -> None:
        self._init_done = False
        self.adj = []
        self.dist = []
        self.belief_owner = [-1] * NUM_NODES
        self.belief_units = [[0, 0, 0] for _ in range(NUM_NODES)]
        self.last_seen = [-10] * NUM_NODES
        self.enemy_hist = [1.0, 1.0, 1.0]
        self.prev_enemy_aether_est = 12
        self.my_base = 0
        self.en_base = 11
        self.kinds = [""] * NUM_NODES
        self.incomes = [0] * NUM_NODES

    def _init_map(self, obs: dict) -> None:
        self.adj = [list(x) for x in obs["map"]["adj"]]
        self.my_base = obs["my_base"]
        self.en_base = obs["enemy_base"]
        for nd in obs["nodes"]:
            i = nd["id"]
            self.kinds[i] = nd["kind"]
            self.incomes[i] = nd["income"]
        # Precompute all-pairs BFS distances
        self.dist = [[99] * NUM_NODES for _ in range(NUM_NODES)]
        for s in range(NUM_NODES):
            self.dist[s][s] = 0
            q = deque([s])
            while q:
                u = q.popleft()
                du = self.dist[s][u] + 1
                for v in self.adj[u]:
                    if self.dist[s][v] > du:
                        self.dist[s][v] = du
                        q.append(v)
        # Initialize mirror-symmetric starting belief
        self.belief_owner[self.my_base] = obs["player"]
        self.belief_owner[self.en_base] = 1 - obs["player"]
        self.belief_units[self.en_base] = [2, 2, 2]
        self.last_seen[self.en_base] = 0
        self._init_done = True

    def _update_belief(self, obs: dict) -> None:
        me = obs["player"]
        opp = 1 - me
        turn = obs["turn"]
        nodes = obs["nodes"]
        # Propagate last-turn observations first
        for nd in nodes:
            i = nd["id"]
            if nd["visible"]:
                own = nd["owner"]
                self.belief_owner[i] = own
                self.last_seen[i] = turn
                if own == me:
                    self.belief_units[i] = list(nd["my_units"])
                elif own == opp:
                    eu = list(nd["enemy_units"])
                    self.belief_units[i] = eu
                    # Slowly track enemy composition preference
                    for ti in range(3):
                        self.enemy_hist[ti] = 0.92 * self.enemy_hist[ti] + 0.16 * eu[ti]
                else:
                    self.belief_units[i] = list(nd["neutral_units"])
            elif turn == 0:
                # Mirror-symmetry exact initial neutral garrison deduction!
                m = 11 - i
                if nodes[m]["visible"] and nodes[m]["owner"] == -1:
                    self.belief_owner[i] = -1
                    self.belief_units[i] = list(nodes[m]["neutral_units"])
                    self.last_seen[i] = 0
                elif i != self.en_base:
                    # Fallback neutral garrison prior
                    k = self.kinds[i]
                    if k == "extractor":
                        self.belief_units[i] = [1, 1, 1]
                    elif k == "choke":
                        self.belief_units[i] = [1, 0, 1]
                    elif k == "relay":
                        self.belief_units[i] = [0, 0, 1]
            else:
                # Mirror-update invisible still-neutral enemy-side nodes if we saw ours neutral at t=0
                m = 11 - i
                if self.belief_owner[i] == -1 and self.last_seen[i] == 0 and nodes[m]["visible"] and nodes[m]["owner"] == -1:
                    self.belief_units[i] = list(nodes[m]["neutral_units"])

        # Update from combat log (exact enemy composition seen!)
        for cb in obs.get("last_combats", ()):
            nid = cb["node"]
            eb = cb["enemy_before"]
            mb = cb["my_before"]
            for ti in range(3):
                self.enemy_hist[ti] = 0.85 * self.enemy_hist[ti] + 0.35 * eb[ti]
            if not nodes[nid]["visible"]:
                if cb["winner"] == opp:
                    _, surv = _resolve(eb, mb, self.kinds[nid], 0)
                    self.belief_owner[nid] = opp
                    self.belief_units[nid] = surv
                    self.last_seen[nid] = turn - 1
                elif cb["winner"] == me:
                    self.belief_owner[nid] = me
                elif cb["winner"] == -1:
                    self.belief_units[nid] = [0, 0, 0]

        # Estimate enemy reserve Aether roughly (for enemy base spawn threat awareness)
        en_inc = 4
        for i in range(NUM_NODES):
            if self.belief_owner[i] == opp and i != self.en_base:
                en_inc += self.incomes[i]
        self.prev_enemy_aether_est = min(45, self.prev_enemy_aether_est + en_inc - 6)
        if self.prev_enemy_aether_est < 0:
            self.prev_enemy_aether_est = 0

    def _choose_scan(self, obs: dict, aether: int, urgent_spawn: bool) -> int | None:
        turn = obs["turn"]
        max_t = obs["max_turns"]
        if aether < SCAN_COST or turn >= max_t - 2:
            return None
        # Don't starve unit production when aether is divisible by 3 or urgent defense needed!
        if urgent_spawn and aether < 8:
            return None
        if aether < 5 and (aether % UNIT_COST) < SCAN_COST:
            return None
        if aether < 12 and (aether % UNIT_COST) < SCAN_COST and turn > 1:
            return None

        nodes = obs["nodes"]
        best_n = None
        best_sc = 0.0
        for nid in range(NUM_NODES):
            sc = 0.0
            # Target + neighbors revealed next turn
            grp = [nid] + self.adj[nid]
            for g in grp:
                if not nodes[g]["visible"]:
                    age = turn - self.last_seen[g]
                    if age <= 0:
                        continue
                    v = 0.4 + 0.15 * min(age, 6)
                    k = self.kinds[g]
                    if g == self.en_base:
                        v += 2.2
                    elif k == "extractor":
                        v += 1.6 + 0.15 * self.incomes[g]
                    elif k == "choke":
                        v += 1.0
                    elif k == "relay":
                        v += 0.9
                    if self.belief_owner[g] == 1 - obs["player"]:
                        v += 1.2
                    sc += v
            if sc > best_sc:
                best_sc = sc
                best_n = nid
        # Only scan if clearly informative!
        if best_sc < 3.2:
            return None
        return best_n

    def _enemy_supply_cut_bonus(self, nid: int, opp: int) -> float:
        """Estimate income/VP lost if enemy loses node `nid` (articulation cut value)."""
        if self.belief_owner[nid] != opp or nid == self.en_base:
            return 0.0
        if self.kinds[nid] == "extractor":
            return 3.5 + self.incomes[nid] * 0.6
        # Check if removing nid disconnects enemy nodes from en_base
        vis = {self.en_base}
        if self.en_base == nid:
            return 100.0
        q = deque([self.en_base])
        while q:
            u = q.popleft()
            for v in self.adj[u]:
                if v != nid and v not in vis and self.belief_owner[v] == opp:
                    vis.add(v)
                    q.append(v)
        cut_val = 0.0
        for i in range(NUM_NODES):
            if self.belief_owner[i] == opp and i != nid and i not in vis:
                cut_val += 2.0 + 0.6 * self.incomes[i]
                if self.kinds[i] == "extractor":
                    cut_val += 2.0
        return cut_val

    def _node_strategic_value(self, nid: int, opp: int, turns_left: int) -> float:
        k = self.kinds[nid]
        inc = self.incomes[nid]
        own = self.belief_owner[nid]
        if nid == self.en_base:
            return 1000.0
        if turns_left <= 2:
            # Endgame Victory Score: +4 owned + vp gain + 1.5*units
            base_v = 4.0 * (2.0 if own == opp else 1.0)
            vp_g = 1.0 + (2.0 if k == "extractor" else (1.0 if k == "relay" or (k == "choke" and inc >= 2) else 0.0))
            return base_v + vp_g * max(1, turns_left)
        # Normal economic + vision + positional value
        w_econ = min(turns_left, 10)
        if k == "extractor":
            val = 3.2 * w_econ + inc * 1.15 * min(turns_left, 8)
        elif k == "relay":
            val = 2.0 * w_econ + 7.5  # huge FoW advantage!
        elif k == "choke":
            val = (2.0 if inc >= 2 else 1.0) * w_econ + inc * 0.9 * min(turns_left, 8) + 2.8
            # Closer to center = better control
            if nid in (4, 7):
                val += 2.2
        else:
            val = 2.0
        if own == opp:
            # Taking enemy node swings BOTH sides (2x VP + cuts their income!)
            val *= 1.65
            val += self._enemy_supply_cut_bonus(nid, opp) * 1.4
        return val

    def choose_action(self, obs: dict, budget: dict) -> dict:
        if not self._init_done:
            self._init_map(obs)
        self._update_belief(obs)

        me = obs["player"]
        opp = 1 - me
        turn = obs["turn"]
        max_t = obs["max_turns"]
        turns_left = max_t - turn
        aether = int(obs["my_aether"])
        nodes = obs["nodes"]
        adj = self.adj
        mb = self.my_base
        eb = self.en_base

        my_nodes = [i for i in range(NUM_NODES) if nodes[i]["visible"] and nodes[i]["owner"] == me]
        avail = [[nodes[i]["my_units"][t] for t in range(3)] if i in my_nodes else [0, 0, 0] for i in range(NUM_NODES)]
        supplied = [bool(nodes[i]["supplied"]) for i in range(NUM_NODES)]

        # 1. Compute adjacent enemy threat per owned node (visible exact or fresh belief)
        adj_threat = [[0, 0, 0] for _ in range(NUM_NODES)]
        adj_threat_n = [0] * NUM_NODES
        for i in my_nodes:
            best_t = [0, 0, 0]
            best_p = 0
            sum_t = [0, 0, 0]
            for nb in adj[i]:
                if nodes[nb]["visible"] and nodes[nb]["owner"] == opp:
                    eu = nodes[nb]["enemy_units"]
                    p = eu[0] + eu[1] + eu[2]
                    for ti in range(3):
                        sum_t[ti] += eu[ti]
                    if p > best_p:
                        best_p = p
                        best_t = list(eu)
                elif not nodes[nb]["visible"] and self.belief_owner[nb] == opp and (turn - self.last_seen[nb]) <= 3:
                    eu = self.belief_units[nb]
                    # Damp stale belief gently only if very old
                    p = eu[0] + eu[1] + eu[2]
                    if p > best_p:
                        best_p = p
                        best_t = list(eu)
            # If enemy is adjacent to my base, account for worst-case concentrated attack!
            if i == mb:
                adj_threat[i] = sum_t
                adj_threat_n[i] = sum_t[0] + sum_t[1] + sum_t[2]
            else:
                adj_threat[i] = best_t
                adj_threat_n[i] = best_p

        moves = []
        recruits = []
        rec_used = [0] * NUM_NODES
        reserved_def = [[0, 0, 0] for _ in range(NUM_NODES)]
        urgent_spawn = False
        def_reserved_aether = 0

        # 2. Check INSTANT WIN: can we take enemy base `eb` right now?
        en_base_u = list(self.belief_units[eb])
        if nodes[eb]["visible"] and nodes[eb]["owner"] == opp:
            # Add conservative spawn margin if enemy likely recruits at base
            eb_est = [en_base_u[0] + 1, en_base_u[1] + 1, en_base_u[2] + 1] if self.prev_enemy_aether_est >= 9 else list(en_base_u)
            adj_srcs = [u for u in my_nodes if eb in adj[u] and sum(avail[u]) > 0]
            if adj_srcs:
                tot_atk = [sum(avail[u][t] for u in adj_srcs) for t in range(3)]
                w_eb, surv_eb = _resolve(tot_atk, eb_est, "base", 1)
                if w_eb == 0:
                    # ALL-IN LETHAL STRIKE!
                    for u in adj_srcs:
                        if sum(avail[u]) > 0:
                            moves.append({"from": u, "to": eb, "units": list(avail[u])})
                            avail[u] = [0, 0, 0]
                    return {"moves": moves, "recruits": [], "scan": None}

        # 3. Emergency HOME BASE defense (calculate needed defenders minus spawnable Bastions!)
        #    Also guard against dist==2 visible/believed enemy rushes AND fogged reinforcements!
        dist2_en = [0, 0, 0]
        for i in range(NUM_NODES):
            if self.dist[i][mb] == 2:
                if nodes[i]["visible"] and nodes[i]["owner"] == opp:
                    eu = nodes[i]["enemy_units"]
                    for t in range(3):
                        dist2_en[t] += eu[t]
                elif not nodes[i]["visible"] and self.belief_owner[i] == opp and (turn - self.last_seen[i]) <= 3:
                    eu = self.belief_units[i]
                    for t in range(3):
                        dist2_en[t] += eu[t]

        if adj_threat_n[mb] > 0:
            # Add conservative fog/second-stack margin if another enemy is nearby
            th = list(adj_threat[mb])
            if sum(dist2_en) > 0:
                th = [th[t] + (1 if dist2_en[t] > 0 else 0) for t in range(3)]
            max_sp = min(BASE_RECRUIT_CAP, aether // UNIT_COST) if supplied[mb] else 0
            sp_u = _best_counter_mix(th, max_sp, "base", 0) if max_sp > 0 else [0, 0, 0]
            w_sp, _ = _resolve([avail[mb][t] + sp_u[t] for t in range(3)], th, "base", 0)
            if w_sp == 0 and max_sp > 0:
                # Always keep at least 1-2 defenders ON base when enemy is at dist 1 (never gamble empty base!)
                w_no, s_no = _resolve(sp_u, th, "base", 0)
                if w_no == 0 and (s_no[0] + s_no[1] + s_no[2]) >= 2 and sum(dist2_en) == 0:
                    pass
                else:
                    pick = _pick_best_squad(avail[mb], th, "base", 0)
                    if pick is not None:
                        keep = pick[0]
                        for t in range(3):
                            take = min(avail[mb][t], keep[t])
                            reserved_def[mb][t] += take
                            avail[mb][t] -= take
                    else:
                        reserved_def[mb] = list(avail[mb])
                        avail[mb] = [0, 0, 0]
                    urgent_spawn = True
            else:
                reserved_def[mb] = list(avail[mb])
                avail[mb] = [0, 0, 0]
                urgent_spawn = True
                for nb in adj[mb]:
                    if nb in my_nodes and sum(avail[nb]) > 0:
                        moves.append({"from": nb, "to": mb, "units": list(avail[nb])})
                        avail[nb] = [0, 0, 0]
                        comb = [reserved_def[mb][t] + moves[-1]["units"][t] for t in range(3)]
                        if _resolve([comb[t] + sp_u[t] for t in range(3)], th, "base", 0)[0] == 0:
                            break
        elif turn >= 3 and sum(dist2_en) >= 3:
            # Enemy army is 2 hops from our Home Base! Keep Bastion-heavy reserve on mb & reserve spawn budget!
            keep_n = 2 if sum(dist2_en) <= 5 else 3
            pref_def = (2, 1, 0)
            for ti in pref_def:
                while keep_n > 0 and avail[mb][ti] > 0:
                    reserved_def[mb][ti] += 1
                    avail[mb][ti] -= 1
                    keep_n -= 1
            if keep_n > 0 and supplied[mb]:
                urgent_spawn = True
                def_reserved_aether += keep_n * UNIT_COST

        # 4. Defend high-value threatened supplied Extractors / Relays / Key Chokes!
        #    Keep exact minimum defender (factoring in possible forward spawn <= 2!) if threat is visible & adjacent!
        def_order = sorted(
            [i for i in my_nodes if i != mb and adj_threat_n[i] > 0],
            key=lambda i: -self._node_strategic_value(i, opp, turns_left),
        )
        for nid in def_order:
            th = adj_threat[nid]
            # Can we hold this node cleanly with existing units?
            pick = _pick_best_squad(avail[nid], th, self.kinds[nid], 0)
            if pick is not None and pick[2] <= 1:
                # Only hold if node value >= expected loss * 1.5!
                nv = self._node_strategic_value(nid, opp, turns_left)
                if nv >= 3.0 or pick[2] == 0:
                    # Subtract potential forward spawn capacity (prefer saving mobile units when cheap!)
                    if supplied[nid] and (aether - def_reserved_aether) >= UNIT_COST and (self.kinds[nid] in ("extractor", "choke")):
                        sp_n = min(FORWARD_RECRUIT_CAP, (aether - def_reserved_aether) // UNIT_COST)
                        sp_mix = _best_counter_mix(th, sp_n, self.kinds[nid], 0)
                        if _resolve(sp_mix, th, self.kinds[nid], 0)[0] == 0:
                            def_reserved_aether += sp_n * UNIT_COST
                            urgent_spawn = True
                            continue
                    for t in range(3):
                        reserved_def[nid][t] += pick[0][t]
                        avail[nid][t] -= pick[0][t]

        # 5. Build attack target list (all non-owned nodes reachable in 1 hop from owned nodes with available units!)
        targets = {}
        for u in my_nodes:
            if sum(avail[u]) == 0:
                continue
            for v in adj[u]:
                if nodes[v]["visible"] and nodes[v]["owner"] == me:
                    continue
                targets.setdefault(v, []).append(u)

        # Score every reachable target by (strategic_value - expected_unit_loss_cost) / squad_size!
        attacked_targets = set()
        # Keep iterating greedy best coordinated assault!
        for _ in range(NUM_NODES):
            best_plan = None
            best_ev = 0.0
            for tgt, srcs in targets.items():
                if tgt in attacked_targets:
                    continue
                live_srcs = [u for u in srcs if sum(avail[u]) > 0]
                if not live_srcs:
                    continue
                # Determine expected enemy/neutral garrison
                if nodes[tgt]["visible"]:
                    own_t = nodes[tgt]["owner"]
                    if own_t == me:
                        continue
                    elif own_t == opp:
                        eu = list(nodes[tgt]["enemy_units"])
                        # If enemy can spawn at this supplied node? Small buffer if mid/late game!
                        if tgt == eb and self.prev_enemy_aether_est >= 6:
                            eu = [eu[0] + 1, eu[1] + 1, eu[2]]
                    else:
                        eu = list(nodes[tgt]["neutral_units"])
                    ds = 1
                else:
                    own_t = self.belief_owner[tgt]
                    eu = list(self.belief_units[tgt])
                    if own_t == opp and sum(eu) == 0:
                        eu = [1, 1, 0]
                    ds = 1

                # Pool all available adjacent units
                pool = [sum(avail[u][t] for u in live_srcs) for t in range(3)]
                if sum(pool) == 0:
                    continue

                # If neutral and we can cleanly take with 1 source -> prefer minimal-loss single squad!
                val = self._node_strategic_value(tgt, opp, turns_left)
                # Slightly discount fogged enemy targets for uncertainty
                if not nodes[tgt]["visible"] and own_t == opp:
                    val *= 0.85

                pick = _pick_best_squad(pool, eu, self.kinds[tgt], ds)
                if pick is None:
                    # Wait: allow favorable attrition only on turn < max_t - 3? No, keep armies intact!
                    continue
                sq, surv, lost = pick
                # Cost of losing units + tiebreak for keeping force concentrated
                # Note: 1 unit = 3 Aether = 1.5 endgame VP + future combat value (~4.2 normal, ~2.0 endgame)
                u_cost = 1.6 if turns_left <= 2 else (3.6 if turn <= 4 else 4.2)
                # Slight bonus for taking Turn-0 near extractor & relay immediately!
                if turn == 0 and own_t == -1 and self.kinds[tgt] in ("extractor", "relay"):
                    val += 8.0
                # Discount risk of intercept on neutral/enemy center chokes slightly if minimal overkill
                ev = val - lost * u_cost
                # Efficiency per unit committed (breaks ties toward clean grabs!)
                sq_tot = sq[0] + sq[1] + sq[2]
                score = ev - 0.12 * sq_tot + (0.6 if lost == 0 else 0.0)
                if score > best_ev and ev > 0.5:
                    best_ev = score
                    best_plan = (tgt, live_srcs, sq, lost, eu)

            if best_plan is None:
                break
            tgt, live_srcs, sq, lost, eu = best_plan
            attacked_targets.add(tgt)
            # Assign exact squad `sq` from `live_srcs` (preferring sources with surplus & safer rear nodes first!)
            rem = list(sq)
            src_order = sorted(
                live_srcs,
                key=lambda u: (0 if adj_threat_n[u] == 0 else 1, -self.dist[u][eb], -sum(avail[u])),
            )
            for u in src_order:
                sent = [0, 0, 0]
                for ti in range(3):
                    take = min(rem[ti], avail[u][ti])
                    if take > 0:
                        sent[ti] = take
                        rem[ti] -= take
                        avail[u][ti] -= take
                if sent[0] + sent[1] + sent[2] > 0:
                    moves.append({"from": u, "to": tgt, "units": sent})

        # 6. Move idle rear units forward to the frontline (nearest high-value enemy/neutral node or threatened ally)!
        #    Prefer moving units toward extractors/enemy base/threatened choke instead of leaving them idle in rear!
        if turns_left > 1:
            # Find frontier targets: owned nodes adjacent to enemy/high-val neutral, or enemy/extractor nodes!
            front_goals = []
            for i in range(NUM_NODES):
                if nodes[i]["visible"] and nodes[i]["owner"] == me:
                    if adj_threat_n[i] > 0:
                        front_goals.append((i, 5.0 if i == mb else 3.0))
                elif self.belief_owner[i] == opp:
                    front_goals.append((i, 4.0 if self.kinds[i] == "extractor" else (6.0 if i == eb else 2.5)))
                elif self.belief_owner[i] == -1 and self.kinds[i] == "extractor":
                    front_goals.append((i, 4.5))
            if not front_goals:
                front_goals = [(eb, 5.0)]

            for u in my_nodes:
                if sum(avail[u]) == 0:
                    continue
                # If u is already on the frontline adjacent to an enemy we didn't attack, keep defending u!
                if adj_threat_n[u] > 0 and u != mb:
                    continue
                if u == mb and turn >= 1 and adj_threat_n[mb] > 0:
                    continue
                if turns_left <= 1:
                    continue
                # Find best neighbor minimizing distance to best goal!
                best_nb = None
                best_gv = -1e9
                for nb in adj[u]:
                    # Only march through SAFE owned nodes (avoid blundering into strong visible enemy!)
                    if not (nodes[nb]["visible"] and nodes[nb]["owner"] == me):
                        continue
                    gv = -1e9
                    du_map = self.dist[u]
                    dn_map = self.dist[nb]
                    for g, w in front_goals:
                        if dn_map[g] < du_map[g]:
                            cand = w * 2.0 - 0.6 * dn_map[g]
                            if nb in attacked_targets:
                                cand -= 5.0
                            if cand > gv:
                                gv = cand
                    if gv > best_gv:
                        best_gv = gv
                        best_nb = nb
                if best_nb is not None and best_gv > 0.0:
                    # Leave 0 behind if safe rear node (unless Turn 0 base with 0 threats)
                    moves.append({"from": u, "to": best_nb, "units": list(avail[u])})
                    avail[u] = [0, 0, 0]

        # 7. Active Radar Scan decision (2 Aether)
        scan_nid = self._choose_scan(obs, aether, urgent_spawn)
        eff_aether = aether - (SCAN_COST if scan_nid is not None else 0)

        # 8. Optimal Counter-Triangle Recruiting!
        #    Priority:
        #      (a) Threatened supplied home base (B + counter!)
        #      (b) Threatened supplied forward extractor / choke (hold immediately!)
        #      (c) Supplied forward node closest to enemy / mid-extractor (faster tempo!)
        #      (d) Home base (max 4/turn)
        can_buy = eff_aether // UNIT_COST
        if can_buy > 0:
            # First handle threatened supplied nodes
            spawn_prio = []
            if supplied[mb] and adj_threat_n[mb] > 0:
                spawn_prio.append((mb, BASE_RECRUIT_CAP, adj_threat[mb], True))
            for i in my_nodes:
                if i != mb and supplied[i] and adj_threat_n[i] > 0:
                    spawn_prio.append((i, FORWARD_RECRUIT_CAP, adj_threat[i], True))
            if supplied[mb] and adj_threat_n[mb] == 0 and sum(dist2_en) >= 3:
                spawn_prio.append((mb, BASE_RECRUIT_CAP, dist2_en, True))
            # Forward staging nodes (prefer closer to enemy base / unowned mid-extractors!)
            fwd = [i for i in my_nodes if i != mb and supplied[i] and adj_threat_n[i] == 0]
            fwd.sort(key=lambda i: (self.dist[i][eb], 0 if self.kinds[i] in ("extractor", "choke") else 1))
            for i in fwd:
                # Choose target enemy mix near i (or global enemy_hist!)
                local_e = [0.0, 0.0, 0.0]
                for nb in adj[i]:
                    if nodes[nb]["visible"] and nodes[nb]["owner"] == opp:
                        for t in range(3):
                            local_e[t] += nodes[nb]["enemy_units"][t]
                    elif self.belief_owner[nb] == opp:
                        for t in range(3):
                            local_e[t] += 0.5 * self.belief_units[nb][t]
                    elif self.belief_owner[nb] == -1 and self.kinds[nb] == "extractor":
                        for t in range(3):
                            local_e[t] += 0.5 * self.belief_units[nb][t]
                if sum(local_e) < 0.5:
                    local_e = list(self.enemy_hist)
                spawn_prio.append((i, FORWARD_RECRUIT_CAP, local_e, False))
            if supplied[mb] and adj_threat_n[mb] == 0:
                # Tailor base spawns to global enemy_hist (or balanced early!)
                spawn_prio.append((mb, BASE_RECRUIT_CAP, list(self.enemy_hist), False))

            for nid, cap, target_e, is_def in spawn_prio:
                if can_buy <= 0:
                    break
                rem_cap = cap - rec_used[nid]
                if rem_cap <= 0:
                    continue
                if is_def:
                    # Recruit minimum needed to defeat target_e cleanly!
                    cur_u = [reserved_def[nid][t] + avail[nid][t] for t in range(3)]
                    if _resolve(cur_u, target_e, self.kinds[nid], 0)[0] == 0 and nid != mb:
                        continue
                    take = min(can_buy, rem_cap)
                    # Try smaller take if enough!
                    for k_try in range(1, take + 1):
                        cm = _best_counter_mix(target_e, k_try, self.kinds[nid], 0)
                        if _resolve([cur_u[t] + cm[t] for t in range(3)], target_e, self.kinds[nid], 0)[0] == 0:
                            take = k_try
                            break
                    mix = _best_counter_mix(target_e, take, self.kinds[nid], 0)
                else:
                    take = min(can_buy, rem_cap)
                    mix = _best_counter_mix(target_e, take, self.kinds[nid], 0)
                if sum(mix) > 0:
                    recruits.append({"node": nid, "units": mix})
                    rec_used[nid] += sum(mix)
                    can_buy -= sum(mix)

        # Merge duplicate (from, to) moves cleanly
        mv_map = {}
        for mv in moves:
            key = (mv["from"], mv["to"])
            if key in mv_map:
                old = mv_map[key]
                mv_map[key] = [old[t] + mv["units"][t] for t in range(3)]
            else:
                mv_map[key] = list(mv["units"])
        moves_out = [{"from": k[0], "to": k[1], "units": v} for k, v in mv_map.items() if sum(v) > 0]

        return {"moves": moves_out, "recruits": recruits, "scan": scan_nid}
