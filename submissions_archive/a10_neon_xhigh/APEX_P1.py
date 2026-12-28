"""Aether Front (APEX-P1) Grandmaster Strategy Bot (v2 — Ultra-Lean & High-ELO):
- Mirror-Symmetric Bayesian Fog-of-War Belief Filter + Enemy VP & Composition Reconciliation
- Exact Zero-Casualty Turn-0 Opening & Minimal-Attrition Combat Solver
- Simultaneous 5x3 Payoff Matrix + Selective 2-Ply Threat Continuation + Regret-Matched Adaptive Nash
- Pure Python stdlib only; strictly < 80,000 conservative expression ops (< 25,000 stmts) per turn!
"""

from __future__ import annotations

import math

NUM_NODES = 12
MAX_TURNS = 24
UNIT_COST = 3
SCAN_COST = 2
MAX_AETHER = 45

TRI = (
    (1.00, 1.55, 0.65),
    (0.65, 1.00, 1.55),
    (1.55, 0.65, 1.00),
)


def resolve_combat(u_a, u_b, nk_code, defender_side):
    """Exact replica of arena_sim.resolve_combat_pair (nk_code: 0=base,1=ext,2=relay,3=choke,4=road)."""
    a0, a1, a2 = u_a[0], u_a[1], u_a[2]
    b0, b1, b2 = u_b[0], u_b[1], u_b[2]
    ta = a0 + a1 + a2
    tb = b0 + b1 + b2
    if ta <= 0 and tb <= 0:
        return -1, (0, 0, 0)
    if ta <= 0:
        return 1, (b0, b1, b2)
    if tb <= 0:
        return 0, (a0, a1, a2)

    inv_b = 1.0 / tb
    pb0, pb1, pb2 = b0 * inv_b, b1 * inv_b, b2 * inv_b
    ea = 0.0
    if a0 > 0:
        m = pb0 + 1.55 * pb1 + 0.65 * pb2
        if defender_side != 0 and nk_code == 1:
            m += 0.12
        ea += a0 * m
    if a1 > 0:
        m = 0.65 * pb0 + pb1 + 1.55 * pb2
        if defender_side != 0 and (nk_code == 2 or nk_code == 3):
            m += 0.12
        ea += a1 * m
    if a2 > 0:
        m = 1.55 * pb0 + 0.65 * pb1 + pb2
        if defender_side == 0 and (nk_code == 0 or nk_code == 3):
            m += 0.15
        ea += a2 * m

    inv_a = 1.0 / ta
    pa0, pa1, pa2 = a0 * inv_a, a1 * inv_a, a2 * inv_a
    eb = 0.0
    if b0 > 0:
        m = pa0 + 1.55 * pa1 + 0.65 * pa2
        if defender_side != 1 and nk_code == 1:
            m += 0.12
        eb += b0 * m
    if b1 > 0:
        m = 0.65 * pa0 + pa1 + 1.55 * pa2
        if defender_side != 1 and (nk_code == 2 or nk_code == 3):
            m += 0.12
        eb += b1 * m
    if b2 > 0:
        m = 1.55 * pa0 + 0.65 * pa1 + pa2
        if defender_side == 1 and (nk_code == 0 or nk_code == 3):
            m += 0.15
        eb += b2 * m

    ea = round(ea, 6)
    eb = round(eb, 6)
    diff = ea - eb
    if -1e-9 <= diff <= 1e-9:
        if defender_side == 0:
            w, w0, w1, w2, lp, wp = 0, a0, a1, a2, eb, ea
        elif defender_side == 1:
            w, w0, w1, w2, lp, wp = 1, b0, b1, b2, ea, eb
        else:
            return -1, (0, 0, 0)
    elif diff > 0.0:
        w, w0, w1, w2, lp, wp = 0, a0, a1, a2, eb, ea
    else:
        w, w0, w1, w2, lp, wp = 1, b0, b1, b2, ea, eb

    ratio = lp / (wp if wp > 1e-9 else 1e-9)
    if ratio > 1.0:
        ratio = 1.0
    elif ratio < 0.0:
        ratio = 0.0
    sf = 1.0 - (ratio ** 1.35)
    if sf < 0.15:
        sf = 0.15
    tw = w0 + w1 + w2
    tn = int(round(tw * sf))
    if tn < 1:
        tn = 1
    elif tn > tw:
        tn = tw
    sc = tn / float(tw)
    r0, r1, r2 = w0 * sc, w1 * sc, w2 * sc
    o0, o1, o2 = int(r0), int(r1), int(r2)
    rem = tn - (o0 + o1 + o2)
    if rem > 0:
        out = [o0, o1, o2]
        ws = (w0, w1, w2)
        keys = (
            (-(r0 - o0), -w0, 1, 0),
            (-(r1 - o1), -w1, 2, 1),
            (-(r2 - o2), -w2, 0, 2),
        )
        for _, _, _, idx in sorted(keys):
            if rem <= 0:
                break
            if out[idx] < ws[idx]:
                out[idx] += 1
                rem -= 1
        return w, (out[0], out[1], out[2])
    return w, (o0, o1, o2)


def best_counter(en_u, nk_code, is_def):
    e0, e1, e2 = en_u[0], en_u[1], en_u[2]
    tot = e0 + e1 + e2
    if tot <= 0:
        if is_def and (nk_code == 0 or nk_code == 3):
            return 2
        return 0 if nk_code == 1 else 1
    inv = 1.0 / tot
    p0, p1, p2 = e0 * inv, e1 * inv, e2 * inv
    # Unrolled 3-type evaluation (zero loop overhead!)
    m0 = p0 + 1.55 * p1 + 0.65 * p2 + (0.12 if (not is_def and nk_code == 1) else 0.0)
    b0 = p0 + 0.65 * p1 + 1.55 * p2 + (0.15 * p2 if (not is_def and (nk_code == 0 or nk_code == 3)) else 0.0)
    s0 = m0 / (b0 if b0 > 0.1 else 0.1)

    m1 = 0.65 * p0 + p1 + 1.55 * p2 + (0.12 if (not is_def and (nk_code == 2 or nk_code == 3)) else 0.0)
    b1 = 1.55 * p0 + p1 + 0.65 * p2 + (0.15 * p2 if (not is_def and (nk_code == 0 or nk_code == 3)) else 0.0)
    s1 = m1 / (b1 if b1 > 0.1 else 0.1)

    m2 = 1.55 * p0 + 0.65 * p1 + p2 + (0.15 if (is_def and (nk_code == 0 or nk_code == 3)) else 0.0)
    b2 = 0.65 * p0 + 1.55 * p1 + p2 + (0.15 * p2 if (not is_def and (nk_code == 0 or nk_code == 3)) else 0.0)
    s2 = m2 / (b2 if b2 > 0.1 else 0.1)

    if s0 >= s1 and s0 >= s2:
        return 0
    return 1 if s1 >= s2 else 2


def compute_supplied(owners, adj, base_id, side):
    if owners[base_id] != side:
        return 0
    mask = 1 << base_id
    q = [base_id]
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


class Bot:
    def __init__(self) -> None:
        self.inited = False
        self.adj = None
        self.nk = None
        self.inc = None
        self.dist = None
        self.bel_owner = [-1] * 12
        self.bel_u = [(0, 0, 0)] * 12
        self.init_neu = [None] * 12
        self.en_aether = 12
        self.prev_en_vp = 0.0
        self.en_type_hist = [2.0, 2.0, 2.0]
        self.opp_weights = [1.0, 1.0, 1.0]
        self.prev_turn = -1
        self.prev_en_plans = None
        self.prev_pred_states = None
        self.prev_bel_state = None
        self.prev_my_act = None

    def _init_map(self, obs):
        self.inited = True
        self.adj = tuple(tuple(x) for x in obs["map"]["adj"])
        kmap = {"base": 0, "extractor": 1, "relay": 2, "choke": 3}
        nodes = obs["nodes"]
        self.nk = tuple(kmap.get(n["kind"], 3) for n in nodes)
        self.inc = tuple(int(n["income"]) for n in nodes)
        dist = []
        for s in range(12):
            d = [99] * 12
            d[s] = 0
            q = [s]
            qi = 0
            while qi < len(q):
                c = q[qi]
                qi += 1
                nd = d[c] + 1
                for nb in self.adj[c]:
                    if d[nb] == 99:
                        d[nb] = nd
                        q.append(nb)
            dist.append(tuple(d))
        self.dist = tuple(dist)
        me = obs["player"]
        opp = 1 - me
        self.bel_owner = [-1] * 12
        self.bel_owner[obs["my_base"]] = me
        self.bel_owner[obs["enemy_base"]] = opp
        self.bel_u = [(0, 0, 0)] * 12
        self.bel_u[obs["my_base"]] = (2, 2, 2)
        self.bel_u[obs["enemy_base"]] = (2, 2, 2)
        self.init_neu = [None] * 12
        self.en_aether = 12
        self.prev_en_vp = 0.0
        self.en_type_hist = [2.0, 2.0, 2.0]
        self.opp_weights = [1.0, 1.0, 1.0]
        self.prev_turn = -1
        self.prev_en_plans = None
        self.prev_pred_states = None
        self.prev_bel_state = None
        self.prev_my_act = None

    def _update_belief(self, obs):
        turn = obs["turn"]
        if (not self.inited) or turn == 0 or turn <= self.prev_turn:
            self._init_map(obs)
        me = obs["player"]
        opp = 1 - me
        ebase = obs["enemy_base"]
        nodes = obs["nodes"]
        adj = self.adj

        # Record mirror-symmetric initial neutrals
        for i in range(12):
            n = nodes[i]
            if n["visible"] and n["owner"] == -1 and n["neutral_units"] is not None:
                if self.init_neu[i] is None:
                    nu = tuple(n["neutral_units"])
                    self.init_neu[i] = nu
                    m = 11 - i
                    if self.init_neu[m] is None:
                        self.init_neu[m] = nu
                        if self.bel_owner[m] == -1 and self.bel_u[m] == (0, 0, 0) and m != ebase:
                            self.bel_u[m] = nu

        for c in obs.get("last_combats") or ():
            eb = c.get("enemy_before")
            if eb:
                self.en_type_hist[0] += 0.6 * eb[0]
                self.en_type_hist[1] += 0.6 * eb[1]
                self.en_type_hist[2] += 0.6 * eb[2]

        # Online opponent archetype weight update using CACHED predicted states (0 extra _sim_step calls!)
        if turn > 0 and self.prev_pred_states is not None:
            best_pred = None
            best_w = -1.0
            for j, ns in enumerate(self.prev_pred_states):
                err = 0.0
                no, nu = ns[0], ns[1]
                for i in range(12):
                    ni = nodes[i]
                    if ni["visible"]:
                        if no[i] != ni["owner"]:
                            err += 3.0
                        if ni["owner"] == opp and ni["enemy_units"] is not None:
                            eu = ni["enemy_units"]
                            pu = nu[i] if no[i] == opp else (0, 0, 0)
                            err += 0.35 * (abs(eu[0] - pu[0]) + abs(eu[1] - pu[1]) + abs(eu[2] - pu[2]))
                w = 0.78 * self.opp_weights[j] + 0.22 * math.exp(-0.25 * err)
                self.opp_weights[j] = w
                if w > best_w:
                    best_w = w
                    best_pred = ns
            sw = self.opp_weights[0] + self.opp_weights[1] + self.opp_weights[2]
            if sw > 1e-6:
                inv_sw = 1.0 / sw
                self.opp_weights = [max(0.08, x * inv_sw) for x in self.opp_weights]
            if best_pred is not None:
                self.bel_owner = list(best_pred[0])
                self.bel_u = list(best_pred[1])
                self.en_aether = best_pred[2][opp]

        # Clamp all visible nodes to exact ground truth
        for i in range(12):
            n = nodes[i]
            if n["visible"]:
                own = n["owner"]
                self.bel_owner[i] = own
                if own == me:
                    self.bel_u[i] = tuple(n["my_units"])
                elif own == opp:
                    eu = tuple(n["enemy_units"])
                    self.bel_u[i] = eu
                    self.en_type_hist[0] += 0.15 * eu[0]
                    self.en_type_hist[1] += 0.15 * eu[1]
                    self.en_type_hist[2] += 0.15 * eu[2]
                else:
                    nu = n["neutral_units"]
                    self.bel_u[i] = tuple(nu) if nu is not None else (0, 0, 0)
            elif self.bel_owner[i] == me:
                self.bel_owner[i] = opp
                if self.bel_u[i] == (0, 0, 0):
                    self.bel_u[i] = (1, 1, 0)

        # Reconcile enemy VP delta against hidden enemy-side captures
        en_vp = float(obs["enemy_vp"])
        dvp = en_vp - self.prev_en_vp
        self.prev_en_vp = en_vp
        if turn >= 1:
            en_sup = compute_supplied(self.bel_owner, adj, ebase, opp)
            bel_dvp = 0.0
            for i in range(12):
                if self.bel_owner[i] == opp:
                    nk = self.nk[i]
                    if nk == 1:
                        bel_dvp += 3.0 if (en_sup & (1 << i)) else 2.0
                    elif nk == 2 or (nk == 3 and self.inc[i] >= 2):
                        bel_dvp += 2.0
                    else:
                        bel_dvp += 1.0
            if dvp > bel_dvp + 0.5:
                cand_hid = [i for i in range(12) if (not nodes[i]["visible"]) and self.bel_owner[i] == -1]
                de = self.dist[ebase]
                cand_hid.sort(key=lambda i: (de[i], -self.inc[i]))
                for nid in cand_hid:
                    if bel_dvp >= dvp - 0.4:
                        break
                    self.bel_owner[nid] = opp
                    self.bel_u[nid] = self._sample_en_comp(2)
                    nk = self.nk[nid]
                    bel_dvp += 3.0 if nk == 1 else (2.0 if (nk == 2 or (nk == 3 and self.inc[nid] >= 2)) else 1.0)
            if (not nodes[ebase]["visible"]) and self.bel_owner[ebase] == opp:
                if self.bel_u[ebase] == (0, 0, 0) and turn <= 4:
                    self.bel_u[ebase] = self._sample_en_comp(2)

        self.prev_turn = turn

    def _sample_en_comp(self, cnt):
        h0, h1, h2 = self.en_type_hist
        tot = h0 + h1 + h2
        inv = cnt / tot
        r0, r1, r2 = h0 * inv, h1 * inv, h2 * inv
        o0, o1, o2 = int(r0), int(r1), int(r2)
        rem = cnt - (o0 + o1 + o2)
        if rem > 0:
            out = [o0, o1, o2]
            for idx in sorted((0, 1, 2), key=lambda k: -( (r0, r1, r2)[k] - out[k] )):
                if rem <= 0:
                    break
                out[idx] += 1
                rem -= 1
            return (out[0], out[1], out[2])
        return (o0, o1, o2)

    def _sim_step(self, state, act_me, act_en, me, pre_sup0, pre_sup1):
        """Ultra-fast exact 1-turn simultaneous simulator returning (own, units, ae, vp, nturn, nsup0, nsup1)."""
        owners, units, aether, vp, turn = state
        adj = self.adj
        nk_arr = self.nk
        inc_arr = self.inc

        acts = (act_me, act_en) if me == 0 else (act_en, act_me)
        ae0, ae1 = aether[0], aether[1]
        ae = [ae0, ae1]
        sups = (pre_sup0, pre_sup1)

        sp0 = [[0, 0, 0] for _ in range(12)]
        sp1 = [[0, 0, 0] for _ in range(12)]
        spawns = (sp0, sp1)

        for p in (0, 1):
            mv_list, rec_list, sc_cost = acts[p]
            if sc_cost > 0 and ae[p] >= SCAN_COST:
                ae[p] -= SCAN_COST
            if rec_list:
                rec_used = [0] * 12
                sp_p = spawns[p]
                sup_p = sups[p]
                b_id = 0 if p == 0 else 11
                for nid, r0, r1, r2 in rec_list:
                    if not (sup_p & (1 << nid)):
                        continue
                    avail_cap = (4 if nid == b_id else 2) - rec_used[nid]
                    if avail_cap <= 0:
                        continue
                    spn = sp_p[nid]
                    if r0 > 0:
                        tk = r0 if r0 < avail_cap else avail_cap
                        can = ae[p] // UNIT_COST
                        if can < tk: tk = can
                        if tk > 0:
                            spn[0] += tk; rec_used[nid] += tk; avail_cap -= tk; ae[p] -= tk * UNIT_COST
                    if r1 > 0 and avail_cap > 0:
                        tk = r1 if r1 < avail_cap else avail_cap
                        can = ae[p] // UNIT_COST
                        if can < tk: tk = can
                        if tk > 0:
                            spn[1] += tk; rec_used[nid] += tk; avail_cap -= tk; ae[p] -= tk * UNIT_COST
                    if r2 > 0 and avail_cap > 0:
                        tk = r2 if r2 < avail_cap else avail_cap
                        can = ae[p] // UNIT_COST
                        if can < tk: tk = can
                        if tk > 0:
                            spn[2] += tk; rec_used[nid] += tk; avail_cap -= tk; ae[p] -= tk * UNIT_COST

        st0 = [list(units[i]) if owners[i] == 0 else [0, 0, 0] for i in range(12)]
        st1 = [list(units[i]) if owners[i] == 1 else [0, 0, 0] for i in range(12)]
        em0 = {}
        em1 = {}
        for p, st_p, em_p in ((0, st0, em0), (1, st1, em1)):
            for src, dst, m0, m1, m2 in acts[p][0]:
                ss = st_p[src]
                t0 = m0 if m0 < ss[0] else ss[0]
                t1 = m1 if m1 < ss[1] else ss[1]
                t2 = m2 if m2 < ss[2] else ss[2]
                if t0 + t1 + t2 > 0:
                    ss[0] -= t0; ss[1] -= t1; ss[2] -= t2
                    key = src * 12 + dst
                    prev = em_p.get(key)
                    if prev is None:
                        em_p[key] = [t0, t1, t2]
                    else:
                        prev[0] += t0; prev[1] += t1; prev[2] += t2

        arr0 = [[0, 0, 0] for _ in range(12)]
        arr1 = [[0, 0, 0] for _ in range(12)]
        handled = set()
        for key, u0 in em0.items():
            u = key // 12
            v = key - u * 12
            rkey = v * 12 + u
            u1 = em1.get(rkey)
            if u1 is not None:
                handled.add(rkey)
                w, surv = resolve_combat(u0, u1, 4, None)
                if w == 0:
                    av = arr0[v]; av[0] += surv[0]; av[1] += surv[1]; av[2] += surv[2]
                elif w == 1:
                    au = arr1[u]; au[0] += surv[0]; au[1] += surv[1]; au[2] += surv[2]
            else:
                av = arr0[v]; av[0] += u0[0]; av[1] += u0[1]; av[2] += u0[2]
        for key, u1 in em1.items():
            if key not in handled:
                v = key % 12
                av = arr1[v]; av[0] += u1[0]; av[1] += u1[1]; av[2] += u1[2]

        new_own = list(owners)
        new_u = [(0, 0, 0)] * 12
        for i in range(12):
            oo = owners[i]
            s0 = st0[i]; p0 = sp0[i]; a0 = arr0[i]
            f0 = (s0[0] + p0[0] + a0[0], s0[1] + p0[1] + a0[1], s0[2] + p0[2] + a0[2])
            s1 = st1[i]; p1 = sp1[i]; a1 = arr1[i]
            f1 = (s1[0] + p1[0] + a1[0], s1[1] + p1[1] + a1[1], s1[2] + p1[2] + a1[2])
            h0 = (f0[0] + f0[1] + f0[2]) > 0
            h1 = (f1[0] + f1[1] + f1[2]) > 0
            if not h0 and not h1:
                if oo == -1:
                    new_u[i] = units[i]
                continue
            nk = nk_arr[i]
            fn = units[i] if oo == -1 else (0, 0, 0)
            hn = (oo == -1) and (fn[0] + fn[1] + fn[2] > 0)
            if h0 and h1:
                ds = 0 if oo == 0 else (1 if oo == 1 else None)
                w, surv = resolve_combat(f0, f1, nk, ds)
                if w == -1:
                    if hn:
                        new_own[i] = -1; new_u[i] = fn
                elif hn:
                    w2, s2 = resolve_combat(surv, fn, nk, 1)
                    if w2 == 0:
                        new_own[i] = w; new_u[i] = s2
                    else:
                        new_own[i] = -1; new_u[i] = s2
                else:
                    new_own[i] = w; new_u[i] = surv
            elif h0:
                if hn:
                    w2, s2 = resolve_combat(f0, fn, nk, 1)
                    if w2 == 0:
                        new_own[i] = 0; new_u[i] = s2
                    else:
                        new_own[i] = -1; new_u[i] = s2
                else:
                    new_own[i] = 0; new_u[i] = f0
            else:
                if hn:
                    w2, s2 = resolve_combat(f1, fn, nk, 1)
                    if w2 == 0:
                        new_own[i] = 1; new_u[i] = s2
                    else:
                        new_own[i] = -1; new_u[i] = s2
                else:
                    new_own[i] = 1; new_u[i] = f1

        nturn = turn + 1
        nsup0 = compute_supplied(new_own, adj, 0, 0)
        nsup1 = compute_supplied(new_own, adj, 11, 1)
        inc0 = inc1 = 0
        vpg0 = vpg1 = 0.0
        for i in range(12):
            o = new_own[i]
            if o == 0:
                bi = inc_arr[i]; nk = nk_arr[i]
                if nsup0 & (1 << i):
                    inc0 += bi
                    vpg0 += 3.0 if nk == 1 else (2.0 if (nk == 2 or (nk == 3 and bi >= 2)) else 1.0)
                else:
                    inc0 += bi >> 1
                    vpg0 += 2.0 if (nk == 1 or nk == 2 or (nk == 3 and bi >= 2)) else 1.0
            elif o == 1:
                bi = inc_arr[i]; nk = nk_arr[i]
                if nsup1 & (1 << i):
                    inc1 += bi
                    vpg1 += 3.0 if nk == 1 else (2.0 if (nk == 2 or (nk == 3 and bi >= 2)) else 1.0)
                else:
                    inc1 += bi >> 1
                    vpg1 += 2.0 if (nk == 1 or nk == 2 or (nk == 3 and bi >= 2)) else 1.0
        na0 = ae[0] + inc0
        na1 = ae[1] + inc1
        ae[0] = MAX_AETHER if na0 > MAX_AETHER else na0
        ae[1] = MAX_AETHER if na1 > MAX_AETHER else na1
        return (new_own, new_u, ae, (vp[0] + vpg0, vp[1] + vpg1), nturn, nsup0, nsup1, inc0, inc1, vpg0, vpg1)

    def _eval_state(self, state, me):
        owners, units, aether, vp, turn, sup0, sup1, inc0, inc1, vpg0, vpg1 = state
        opp = 1 - me
        mbase = 0 if me == 0 else 11
        ebase = 11 if me == 0 else 0

        my_kill = owners[ebase] == me
        en_kill = owners[mbase] == opp
        if my_kill and not en_kill:
            return 10000.0 - turn * 10.0
        if en_kill and not my_kill:
            return -10000.0 + turn * 10.0

        my_owned = en_owned = my_ut = en_ut = 0
        for i in range(12):
            o = owners[i]
            if o == me:
                my_owned += 1
                u = units[i]
                my_ut += u[0] + u[1] + u[2]
            elif o == opp:
                en_owned += 1
                u = units[i]
                en_ut += u[0] + u[1] + u[2]

        vs_me = vp[me] + 4.0 * my_owned + 1.5 * my_ut + 0.2 * aether[me]
        vs_en = vp[opp] + 4.0 * en_owned + 1.5 * en_ut + 0.2 * aether[opp]
        if (my_kill and en_kill) or turn >= MAX_TURNS:
            return (vs_me - vs_en) * 80.0

        rem = MAX_TURNS - turn
        adj = self.adj
        nk_arr = self.nk
        inc_arr = self.inc
        dist_e = self.dist[ebase]
        dist_m = self.dist[mbase]
        sup_m = sup0 if me == 0 else sup1
        sup_e = sup1 if me == 0 else sup0
        my_inc, en_inc = (inc0, inc1) if me == 0 else (inc1, inc0)
        my_vpg, en_vpg = (vpg0, vpg1) if me == 0 else (vpg1, vpg0)

        eco_w = 4.2 if rem >= 11 else 0.38 * rem
        vp_w = 4.5 if rem >= 8 else 0.55 * rem
        unit_w = 2.8 + (2.4 if rem >= 15 else 0.16 * rem)

        score = (vp[me] - vp[opp]) * 1.35 + (aether[me] - aether[opp]) * (0.22 + (0.45 if rem >= 11 else 0.04 * rem))
        score += (my_owned - en_owned) * (4.2 if rem <= 4 else 2.2)

        my_pos = en_pos = threat_pen = 0.0
        my_rec_a = aether[me] // 3
        en_rec_a = aether[opp] // 3

        for i in range(12):
            o = owners[i]
            if o == -1:
                continue
            u = units[i]
            ut = u[0] + u[1] + u[2]
            nk = nk_arr[i]
            bi = inc_arr[i]
            bit = 1 << i

            if o == me:
                is_sup = (sup_m & bit) != 0
                if is_sup:
                    if nk == 2 and rem >= 4:
                        my_pos += 3.2
                else:
                    my_pos -= 2.8

                e0 = e1 = e2 = 0
                has_non_me = False
                for nb in adj[i]:
                    onb = owners[nb]
                    if onb != me:
                        has_non_me = True
                        if onb == opp:
                            unb = units[nb]
                            e0 += unb[0]; e1 += unb[1]; e2 += unb[2]
                my_pos += ut * (unit_w + (0.35 if has_non_me else -0.25) + 0.12 * (4 - dist_e[i]))

                if e0 + e1 + e2 > 0:
                    et = e0 + e1 + e2
                    if ut == 0:
                        w0 = 0
                    elif ut >= et * 2 + 2:
                        w0 = 1
                    else:
                        w0, _ = resolve_combat((e0, e1, e2), u, nk, 1)
                    if w0 == 0:
                        cap_def = (4 if i == mbase else 2) if is_sup else 0
                        can_rec = my_rec_a if my_rec_a < cap_def else cap_def
                        if i == mbase:
                            if ut + can_rec >= et * 2 + 2:
                                w1 = 1
                            else:
                                w1, _ = resolve_combat((e0, e1, e2), (u[0], u[1], u[2] + can_rec), nk, 1)
                            threat_pen -= 460.0 if w1 == 0 else (18.0 + 3.0 * can_rec)
                        else:
                            bridge_pen = 7.0 if (dist_m[i] == 1 and my_owned >= 4) else 0.0
                            node_loss = bi * eco_w * 0.65 + (6.5 if nk == 1 else 2.5) + ut * 1.4 + bridge_pen
                            threat_pen -= node_loss * (0.55 if can_rec >= 2 else 0.90)
            else:
                if sup_e & bit:
                    if nk == 2 and rem >= 4:
                        en_pos += 2.6
                else:
                    en_pos -= 2.8

                m0 = m1 = m2 = 0
                for nb in adj[i]:
                    if owners[nb] == me:
                        unb = units[nb]
                        m0 += unb[0]; m1 += unb[1]; m2 += unb[2]
                en_pos += ut * (unit_w + 0.12 * (4 - dist_m[i]))

                if m0 + m1 + m2 > 0:
                    mt = m0 + m1 + m2
                    if ut == 0:
                        w0 = 0
                        st0 = mt
                    elif ut >= mt * 2 + 2:
                        w0 = 1
                        st0 = 0
                    else:
                        w0, surv0 = resolve_combat((m0, m1, m2), u, nk, 1)
                        st0 = surv0[0] + surv0[1] + surv0[2]
                    if w0 == 0:
                        if i == ebase:
                            er = 4 if en_rec_a > 4 else en_rec_a
                            if ut + er >= mt * 2 + 2:
                                w1 = 1
                            else:
                                w1, _ = resolve_combat((m0, m1, m2), (u[0], u[1], u[2] + er), nk, 1)
                            threat_pen += 240.0 if w1 == 0 else 18.0
                        else:
                            threat_pen += (bi * 0.65 + 2.2) * (0.65 if st0 >= 2 else 0.3)

        score += (my_inc - en_inc) * eco_w * 0.65 + (my_vpg - en_vpg) * vp_w + (my_pos - en_pos) + threat_pen
        if rem <= 5:
            blend = (6 - rem) / 6.0
            score = (1.0 - blend) * score + blend * (vs_me - vs_en) * 3.0 + threat_pen * 0.5
        return score

    def _pick_min_force(self, pool, en_u, nk, ds, max_loss):
        p0, p1, p2 = pool[0], pool[1], pool[2]
        ptot = p0 + p1 + p2
        if ptot <= 0:
            return None
        e0, e1, e2 = en_u[0], en_u[1], en_u[2]
        etot = e0 + e1 + e2
        if etot == 0:
            if p0 > 0: return [1, 0, 0]
            if p1 > 0: return [0, 1, 0]
            return [0, 0, 1]
        ct = best_counter(en_u, nk, False)
        # Fast-path exact 0-loss check for 1-unit neutral (2 counter units always 0-loss!)
        if etot == 1 and pool[ct] >= 2:
            sub = [0, 0, 0]; sub[ct] = 2
            w, surv = resolve_combat(sub, en_u, nk, ds)
            if w == 0 and (surv[0] + surv[1] + surv[2]) == 2:
                return sub
        w_all, _ = resolve_combat(pool, en_u, nk, ds)
        if w_all != 0:
            return None
        t2 = (ct + 1) % 3
        t3 = (ct + 2) % 3
        sub = [0, 0, 0]
        # Start near minimum needed size (`max(1, etot)`)
        take_c = pool[ct] if pool[ct] < etot else etot
        sub[ct] = take_c
        best = None
        best_cost = 999.0
        for t in (ct, t2, t3):
            lim = pool[t]
            while sub[t] <= lim:
                if sub[0] + sub[1] + sub[2] > 0:
                    w, surv = resolve_combat(sub, en_u, nk, ds)
                    if w == 0:
                        st = sub[0] + sub[1] + sub[2]
                        loss = st - (surv[0] + surv[1] + surv[2])
                        cost = loss * 4.0 + st * 0.45
                        if cost < best_cost:
                            best_cost = cost
                            best = [sub[0], sub[1], sub[2]]
                        if loss <= max_loss:
                            return best
                if sub[t] == lim:
                    break
                sub[t] += 1
        return best if best is not None else [p0, p1, p2]

    def _gen_turn0_opening(self, state, me):
        """Exact zero-casualty Turn-0 opening: captures near_ext, relay, AND inner_choke cleanly while recruiting 4 counters!"""
        owners, units, aether_pair, _, _ = state
        mbase = 0 if me == 0 else 11
        adj = self.adj
        nk_arr = self.nk
        avail = list(units[mbase])  # [2, 2, 2]
        nbs = list(adj[mbase])
        # Sort adjacent neutrals: extractor first, then relay, then inner_choke (mirror-canonical!)
        nbs.sort(key=lambda nid: (0 if nk_arr[nid] == 1 else (1 if nk_arr[nid] == 2 else 2), -self.inc[nid], nid if me == 0 else (11 - nid)))
        moves = []
        for dst in nbs:
            if owners[dst] == me:
                continue
            en_u = units[dst]
            ds = 1 if (en_u[0] + en_u[1] + en_u[2] > 0) else None
            sub = self._pick_min_force(avail, en_u, nk_arr[dst], ds, max_loss=0)
            if sub is not None:
                avail[0] -= sub[0]; avail[1] -= sub[1]; avail[2] -= sub[2]
                moves.append((mbase, dst, sub[0], sub[1], sub[2]))
        # Send any remaining idle Turn-0 unit from Base (safe Turn 0 & Turn 1!) to near_ext or inner_choke toward mid_ext!
        if avail[0] + avail[1] + avail[2] > 0:
            mid_ext = 5 if me == 0 else 6
            tgt = min(nbs, key=lambda nid: (self.dist[mid_ext][nid], 0 if nk_arr[nid] == 1 else 1, nid if me == 0 else (11 - nid)))
            moves.append((mbase, tgt, avail[0], avail[1], avail[2]))
        # Recruit 4 balanced counter units at Base (V + S + B tailored to mid_ext + mid_choke!)
        rec = []
        cnt = min(4, aether_pair[me] // UNIT_COST)
        if cnt > 0:
            # Strong balanced forward army: 2 Vanguards (attack extractors +0.12), 1 Striker (attack chokes/relays +0.12), 1 Bastion
            u = [0, 0, 0]
            if cnt == 4:
                u = [2, 1, 1]
            else:
                for k in range(cnt):
                    u[k % 3] += 1
            rec.append((mbase, u[0], u[1], u[2]))
        return (moves, rec, 0)

    def _precompute_side_info(self, owners, units, adj, side):
        opp = 1 - side
        en_adj = [(0, 0, 0)] * 12
        en_tot = [0] * 12
        for i in range(12):
            if owners[i] == side:
                e0 = e1 = e2 = 0
                for nb in adj[i]:
                    if owners[nb] == opp:
                        unb = units[nb]
                        e0 += unb[0]; e1 += unb[1]; e2 += unb[2]
                if e0 + e1 + e2 > 0:
                    en_adj[i] = (e0, e1, e2)
                    en_tot[i] = e0 + e1 + e2
        return en_adj, en_tot

    def _gen_plan(self, state, side, mode, sup_mask, en_adj, en_adj_tot):
        owners, units, aether_pair, _, turn = state
        opp = 1 - side
        mbase = 0 if side == 0 else 11
        ebase = 11 if side == 0 else 0
        adj = self.adj
        nk_arr = self.nk
        inc_arr = self.inc
        dist_e = self.dist[ebase]
        rem_turns = MAX_TURNS - turn
        ae = aether_pair[side]

        avail = [list(units[i]) if owners[i] == side else [0, 0, 0] for i in range(12)]
        moves = []

        # 1. EMERGENCY BASE REINFORCEMENT & Defensive reservations!
        en_2hop_base = 0
        dist_m = self.dist[mbase]
        for i in range(12):
            if owners[i] == opp and dist_m[i] <= 2:
                u = units[i]
                en_2hop_base += u[0] + u[1] + u[2]

        # If enemy is adjacent to our Home Base and could capture it even after max base recruits,
        # immediately pull adjacent friendly forces back into Home Base!
        et_base = en_adj_tot[mbase]
        if et_base > 0 and owners[mbase] == side:
            ea_b = en_adj[mbase]
            can_rec_b = min(4, ae // 3) if (sup_mask & (1 << mbase)) else 0
            ct_b = best_counter(ea_b, 0, True)
            cur_def = [avail[mbase][0], avail[mbase][1], avail[mbase][2]]
            cur_def[ct_b] += can_rec_b
            w_b, _ = resolve_combat(ea_b, cur_def, 0, 1)
            if w_b == 0:
                # Pull reinforcements from adj[mbase] until our base holds cleanly!
                helpers = [nb for nb in adj[mbase] if owners[nb] == side and (avail[nb][0] + avail[nb][1] + avail[nb][2]) > 0]
                helpers.sort(key=lambda nb: en_adj_tot[nb])
                for nb in helpers:
                    av_h = avail[nb]
                    moves.append((nb, mbase, av_h[0], av_h[1], av_h[2]))
                    cur_def[0] += av_h[0]; cur_def[1] += av_h[1]; cur_def[2] += av_h[2]
                    av_h[0] = av_h[1] = av_h[2] = 0
                    w_b, _ = resolve_combat(ea_b, cur_def, 0, 1)
                    if w_b == 1:
                        break
                avail[mbase][0] = avail[mbase][1] = avail[mbase][2] = 0
            else:
                # Reserve only what is needed to defend Home Base (leaving surplus free to counter-attack!)
                av_b = avail[mbase]
                at_b = av_b[0] + av_b[1] + av_b[2]
                keep = et_base - can_rec_b + (2 if mode == 2 else 1)
                if keep > 0 and at_b > 0:
                    if keep > at_b:
                        keep = at_b
                    for t in (2, 1, 0):
                        tk = keep if keep < av_b[t] else av_b[t]
                        av_b[t] -= tk
                        keep -= tk
                        if keep <= 0:
                            break

        for i in range(12):
            if owners[i] != side or i == mbase:
                continue
            et = en_adj_tot[i]
            av = avail[i]
            at = av[0] + av[1] + av[2]
            if at <= 0:
                continue
            keep = 0
            is_sup = (sup_mask & (1 << i)) != 0
            if et > 0:
                if mode == 2:
                    keep = (et + 1) >> 1
                elif nk_arr[i] == 1:
                    can_rec = min(2, ae // 3) if is_sup else 0
                    keep = max(1, et - can_rec)
            elif nk_arr[i] == 1 and inc_arr[i] >= 5 and turn >= 2:
                # Guard high-value mid_ext if any enemy is within 2 hops (check 2-hop neighbors directly)
                en_near = False
                for nb in adj[i]:
                    for nb2 in adj[nb]:
                        if owners[nb2] == opp:
                            en_near = True
                            break
                    if en_near:
                        break
                if en_near:
                    keep = 1
            if keep > 0:
                if keep > at:
                    keep = at
                for t in (2, 1, 0):
                    tk = keep if keep < av[t] else av[t]
                    av[t] -= tk
                    keep -= tk
                    if keep <= 0:
                        break
        # Keep a small garrison at Home Base when an enemy stack is 2 hops away!
        if et_base == 0 and en_2hop_base >= 3 and turn >= 3 and owners[mbase] == side:
            av = avail[mbase]
            at = av[0] + av[1] + av[2]
            if at > 0:
                keep = 2 if (en_2hop_base >= 5 or ae < 6) else 1
                if keep > at:
                    keep = at
                for t in (2, 1, 0):
                    tk = keep if keep < av[t] else av[t]
                    av[t] -= tk
                    keep -= tk
                    if keep <= 0:
                        break

        # 2. Score reachable non-owned targets
        targets = []
        en_ae = aether_pair[opp]
        for dst in range(12):
            if owners[dst] == side:
                continue
            has_src = False
            for nb in adj[dst]:
                if owners[nb] == side and (avail[nb][0] + avail[nb][1] + avail[nb][2]) > 0:
                    has_src = True
                    break
            if not has_src:
                continue
            own_d = owners[dst]
            en_u = units[dst] if (own_d == opp or own_d == -1) else (0, 0, 0)
            etot = en_u[0] + en_u[1] + en_u[2]
            nk = nk_arr[dst]
            bi = inc_arr[dst]
            rt10 = rem_turns if rem_turns < 10 else 10
            val = bi * (1.2 + 0.35 * rt10)
            if nk == 1:
                val += 11.5 + 0.85 * rt10
            elif nk == 2:
                val += 9.5 if rem_turns >= 6 else 4.0
            elif nk == 3 and bi >= 2:
                val += 5.0
            if dst == ebase:
                val += 520.0 if mode in (1, 4) else 300.0
            if own_d == opp:
                val += 9.5 + (8.5 if nk == 1 else 0.0)
                if mode == 1:
                    val += 18.0 + (12.0 if dist_e[dst] <= 1 else 0.0)
                elif mode == 3:
                    val += 18.0 if dist_e[dst] == 1 else (11.0 if nk == 1 else 0.0)
                elif mode == 2:
                    val -= 6.0
            else:
                if mode == 4:
                    val += 12.0
                elif mode == 0 and turn <= 3:
                    val += 9.0
            if rem_turns <= 2:
                val += 15.0 if own_d == opp else 9.0

            eff_et = etot + (3.2 if (dst == ebase and en_ae >= 9) else (1.8 if (own_d == opp and en_ae >= 6) else 0.0))
            if mode == 1:
                # Decisive concentrated spearhead: prioritize high-value enemy nodes & big army wipeouts!
                pri = val + (etot * 4.5 if own_d == opp else 0.0) - (0.35 * eff_et)
            else:
                pri = val / (eff_et + 0.9)
            canon = dst if side == 0 else (11 - dst)
            targets.append((pri, -dist_e[dst], canon, dst, own_d, en_u))
        targets.sort(reverse=True)

        # 3. Assign coordinated attacks
        committed = 0
        for _, _, _, dst, own_d, en_u in targets:
            srcs = [nb for nb in adj[dst] if owners[nb] == side and (avail[nb][0] + avail[nb][1] + avail[nb][2]) > 0]
            if not srcs:
                continue
            p0 = p1 = p2 = 0
            for s in srcs:
                av = avail[s]
                p0 += av[0]; p1 += av[1]; p2 += av[2]
            ptot = p0 + p1 + p2
            if ptot <= 0:
                continue
            pool = (p0, p1, p2)
            nk = nk_arr[dst]
            etot = en_u[0] + en_u[1] + en_u[2]
            ds = 1 if (own_d == opp or (own_d == -1 and etot > 0)) else None

            test_en = en_u
            if own_d == opp and en_ae >= 3 and mode != 1:
                est_rec = min(3 if dst == ebase else 1, en_ae // 3)
                if mode == 2:
                    est_rec = min(4 if dst == ebase else 2, en_ae // 3)
                ct_en = best_counter(pool, nk, True)
                te = [en_u[0], en_u[1], en_u[2]]
                te[ct_en] += est_rec
                test_en = (te[0], te[1], te[2])

            w, _ = resolve_combat(pool, test_en, nk, ds)
            if w != 0:
                if dst == ebase and mode in (1, 4):
                    w_raw, _ = resolve_combat(pool, en_u, nk, ds)
                    if w_raw != 0:
                        continue
                else:
                    continue

            if own_d == -1:
                ml = 0 if (turn <= 2 or mode in (0, 2, 4)) else 1
                send_tot = self._pick_min_force(pool, en_u, nk, ds, ml)
                if send_tot is None:
                    continue
            elif mode == 1 and committed == 0:
                send_tot = [p0, p1, p2]
            else:
                te_tot = test_en[0] + test_en[1] + test_en[2]
                if ptot <= te_tot + 3 or dst == ebase:
                    send_tot = [p0, p1, p2]
                else:
                    send_tot = self._pick_min_force(pool, test_en, nk, ds, 1)
                    if send_tot is None:
                        send_tot = [p0, p1, p2]
                    else:
                        ct = best_counter(test_en, nk, False)
                        for t in (ct, 0, 1, 2):
                            if send_tot[t] < pool[t]:
                                send_tot[t] += 1
                                break

            srcs.sort(key=lambda s: (-dist_e[s], en_adj_tot[s], s if side == 0 else (11 - s)))
            r0, r1, r2 = send_tot[0], send_tot[1], send_tot[2]
            for s in srcs:
                if r0 + r1 + r2 <= 0:
                    break
                av = avail[s]
                s0 = av[0] if av[0] < r0 else r0
                s1 = av[1] if av[1] < r1 else r1
                s2 = av[2] if av[2] < r2 else r2
                if s0 + s1 + s2 > 0:
                    av[0] -= s0; av[1] -= s1; av[2] -= s2
                    r0 -= s0; r1 -= s1; r2 -= s2
                    moves.append((s, dst, s0, s1, s2))
            committed += 1

        # 4. Forward idle interior units toward HIGHEST-VALUE frontline/extractor/threatened ally!
        node_order = range(12) if side == 0 else range(11, -1, -1)
        for i in node_order:
            if owners[i] != side:
                continue
            av = avail[i]
            if av[0] + av[1] + av[2] <= 0:
                continue
            on_front = en_adj_tot[i] > 0
            if not on_front:
                for nb in adj[i]:
                    if owners[nb] != side and (inc_arr[nb] >= 3 or owners[nb] == opp):
                        on_front = True
                        break
            if on_front and mode == 2:
                continue
            if (not on_front) or (mode == 1 and en_adj_tot[i] == 0):
                best_nb, best_sc = -1, -1e9
                for nb in adj[i]:
                    if owners[nb] == side:
                        sc = -dist_e[nb] * 3.5 + inc_arr[nb] * 1.4
                        if en_adj_tot[nb] > 0:
                            sc += 7.0 + (4.0 if nk_arr[nb] == 1 else 0.0)
                        for x in adj[nb]:
                            if owners[x] != side:
                                sc += 3.5 + (2.5 if (owners[x] == opp or inc_arr[x] >= 5) else 0.0)
                                break
                        if nb == mbase and en_adj_tot[mbase] > 0:
                            sc += 25.0
                        if nk_arr[nb] == 2 and en_adj_tot[nb] == 0:
                            sc -= 3.5  # don't pile idle armies onto quiet relays!
                        if sc > best_sc:
                            best_sc = sc
                            best_nb = nb
                if best_nb != -1 and (dist_e[best_nb] <= dist_e[i] or en_adj_tot[best_nb] > 0):
                    moves.append((i, best_nb, av[0], av[1], av[2]))
                    av[0] = av[1] = av[2] = 0

        # 5. Smart Counter-Recruiting on supplied nodes
        recruits = []
        if ae >= UNIT_COST and sup_mask != 0:
            sup_nodes = [i for i in range(12) if (sup_mask & (1 << i))]
            def rec_pri(nid):
                p0 = 0 if (nid == mbase and en_adj_tot[nid] > 0) else 1
                p1 = 0 if en_adj_tot[nid] > 0 else 1
                cn = nid if side == 0 else (11 - nid)
                if mode == 1:
                    return (p0, dist_e[nid], p1, -inc_arr[nid], cn)
                return (p0, p1, dist_e[nid], -inc_arr[nid], cn)
            sup_nodes.sort(key=rec_pri)
            for nid in sup_nodes:
                if ae < UNIT_COST:
                    break
                cap = 4 if nid == mbase else 2
                cnt = ae // UNIT_COST
                if cnt > cap:
                    cnt = cap
                if cnt <= 0:
                    continue
                is_def = en_adj_tot[nid] > 0
                if is_def:
                    en_vec = en_adj[nid]
                    t_nk = nk_arr[nid]
                else:
                    best_v = -1
                    en_vec = (0, 0, 0)
                    t_nk = nk_arr[nid]
                    for nb in adj[nid]:
                        if owners[nb] != side:
                            v = inc_arr[nb] * 2 + (10 if owners[nb] == opp else 0)
                            if v > best_v:
                                best_v = v
                                en_vec = units[nb]
                                t_nk = nk_arr[nb]
                    if en_vec == (0, 0, 0):
                        en_vec = (int(self.en_type_hist[0] + 0.5), int(self.en_type_hist[1] + 0.5), int(self.en_type_hist[2] + 0.5))
                ct1 = best_counter(en_vec, t_nk, is_def)
                u = [0, 0, 0]
                if cnt >= 3 and (not is_def) and mode in (0, 4):
                    u[ct1] = cnt - 1
                    u[(ct1 + 1) % 3] += 1
                else:
                    u[ct1] = cnt
                recruits.append((nid, u[0], u[1], u[2]))
                ae -= cnt * UNIT_COST

        return (moves, recruits, 0)

    def _solve_nash_blend(self, M, opp_w):
        K = len(M)
        N = len(M[0])
        mn = mx = M[0][0]
        for row in M:
            for val in row:
                if val < mn: mn = val
                elif val > mx: mx = val
        span = mx - mn
        if span < 1e-6:
            return [1.0 / K] * K

        reg_p = [0.0] * K
        reg_q = [0.0] * N
        sum_p = [0.0] * K
        inv_k = 1.0 / K
        inv_n = 1.0 / N
        p = [inv_k] * K
        q = [inv_n] * N
        inv_span = 1.0 / span

        for _ in range(12):
            ev_p = [0.0] * K
            v = 0.0
            for i in range(K):
                row = M[i]
                s = row[0] * q[0] + row[1] * q[1] + row[2] * q[2]
                ev_p[i] = s
                v += p[i] * s
            ev_q = [0.0, 0.0, 0.0]
            for i in range(K):
                pi = p[i]
                row = M[i]
                ev_q[0] += row[0] * pi
                ev_q[1] += row[1] * pi
                ev_q[2] += row[2] * pi

            sp = 0.0
            for i in range(K):
                r = reg_p[i] + (ev_p[i] - v) * inv_span
                if r > 0.0:
                    reg_p[i] = r; sp += r
                else:
                    reg_p[i] = 0.0
            if sp > 1e-12:
                inv_sp = 1.0 / sp
                p = [reg_p[i] * inv_sp for i in range(K)]
            else:
                p = [inv_k] * K

            sq = 0.0
            for j in range(N):
                r = reg_q[j] + (v - ev_q[j]) * inv_span
                if r > 0.0:
                    reg_q[j] = r; sq += r
                else:
                    reg_q[j] = 0.0
            if sq > 1e-12:
                inv_sq = 1.0 / sq
                q = [reg_q[j] * inv_sq for j in range(N)]
            else:
                q = [inv_n] * N

            for i in range(K):
                sum_p[i] += p[i]

        nash_p = [x / 12.0 for x in sum_p]
        sw = opp_w[0] + opp_w[1] + opp_w[2]
        ow0, ow1, ow2 = opp_w[0] / sw, opp_w[1] / sw, opp_w[2] / sw
        best_br, best_v = 0, -1e18
        for i in range(K):
            row = M[i]
            val = row[0] * ow0 + row[1] * ow1 + row[2] * ow2
            if val > best_v:
                best_v = val; best_br = i
        return [0.72 * nash_p[i] + (0.28 if i == best_br else 0.0) for i in range(K)]

    def _choose_scan(self, obs, leftover_ae):
        turn = obs["turn"]
        if turn == 0 or turn >= MAX_TURNS - 1:
            return None
        nodes = obs["nodes"]
        adj = self.adj
        ebase = obs["enemy_base"]
        mbase = obs["my_base"]
        dist_e = self.dist[ebase]
        dist_m = self.dist[mbase]

        hid_cnt = 0
        for i in range(12):
            if not nodes[i]["visible"]:
                hid_cnt += 1
        if hid_cnt == 0:
            return None
        # Strictly NEVER sacrifice a unit recruit for a scan!
        if leftover_ae < SCAN_COST:
            return None

        best_node, best_val = None, -1.0
        for cand in range(12):
            cov = 0.0
            if not nodes[cand]["visible"]:
                cov += 2.0 + self.inc[cand] * 0.7 + (3.5 if cand == ebase else (4.0 if dist_m[cand] <= 2 else 0.0))
            for nb in adj[cand]:
                if not nodes[nb]["visible"]:
                    cov += 2.0 + self.inc[nb] * 0.7 + (3.5 if nb == ebase else (4.0 if dist_m[nb] <= 2 else (2.0 if dist_e[nb] <= 1 else 0.0)))
            if cov > best_val:
                best_val = cov
                best_node = cand
        return best_node if best_val >= 3.0 else None

    def choose_action(self, obs: dict, budget: dict) -> dict:
        self._update_belief(obs)
        me = obs["player"]
        opp = 1 - me
        turn = obs["turn"]
        adj = self.adj

        aether_pair = [0, 0]
        aether_pair[me] = int(obs["my_aether"])
        aether_pair[opp] = int(self.en_aether)
        vp_pair = (float(obs["my_vp"]), float(obs["enemy_vp"])) if me == 0 else (float(obs["enemy_vp"]), float(obs["my_vp"]))
        state = (list(self.bel_owner), list(self.bel_u), aether_pair, vp_pair, turn)

        pre_sup0 = compute_supplied(state[0], adj, 0, 0)
        pre_sup1 = compute_supplied(state[0], adj, 11, 1)
        sup_me = pre_sup0 if me == 0 else pre_sup1
        sup_en = pre_sup1 if me == 0 else pre_sup0

        # Precompute adjacent threat tables ONCE!
        me_en_adj, me_en_tot = self._precompute_side_info(state[0], state[1], adj, me)
        en_my_adj, en_my_tot = self._precompute_side_info(state[0], state[1], adj, opp)

        # Generate 3 distinct enemy archetype plans (0=Eco/Opening, 1=Spearhead, 2=Fortress/Counter)
        en_plans = [
            self._gen_turn0_opening(state, opp) if turn == 0 else self._gen_plan(state, opp, 0, sup_en, en_my_adj, en_my_tot),
            self._gen_plan(state, opp, 1, sup_en, en_my_adj, en_my_tot),
            self._gen_plan(state, opp, 2, sup_en, en_my_adj, en_my_tot),
        ]
        # Deduplicate enemy plans to avoid redundant _sim_step calls!
        en_sigs = [(tuple(p[0]), tuple(p[1])) for p in en_plans]
        en_map = []
        en_uniq = []
        sig_to_u = {}
        for j, sig in enumerate(en_sigs):
            u_idx = sig_to_u.get(sig)
            if u_idx is None:
                u_idx = len(en_uniq)
                sig_to_u[sig] = u_idx
                en_uniq.append(en_plans[j])
            en_map.append(u_idx)

        # Exact zero-casualty Turn-0 opening!
        chosen_preds = None
        if turn == 0:
            chosen = self._gen_turn0_opening(state, me)
            u_preds = [self._sim_step(state, chosen, ep, me, pre_sup0, pre_sup1) for ep in en_uniq]
            chosen_preds = [u_preds[en_map[0]], u_preds[en_map[1]], u_preds[en_map[2]]]
        else:
            my_plans = []
            seen = set()
            modes = (0, 1, 2, 3) if turn < 18 else (0, 1, 2, 4)
            for mode in modes:
                pl = self._gen_plan(state, me, mode, sup_me, me_en_adj, me_en_tot)
                sig = (tuple(pl[0]), tuple(pl[1]))
                if sig not in seen:
                    seen.add(sig)
                    my_plans.append(pl)

            K = len(my_plans)
            if K == 1:
                chosen = my_plans[0]
                u_preds = [self._sim_step(state, chosen, ep, me, pre_sup0, pre_sup1) for ep in en_uniq]
                chosen_preds = [u_preds[en_map[0]], u_preds[en_map[1]], u_preds[en_map[2]]]
            else:
                M = []
                all_preds = []
                for i in range(K):
                    mp = my_plans[i]
                    u_preds = [self._sim_step(state, mp, ep, me, pre_sup0, pre_sup1) for ep in en_uniq]
                    u_vals = [self._eval_state(st, me) for st in u_preds]
                    m0, m1, m2 = en_map[0], en_map[1], en_map[2]
                    all_preds.append((u_preds[m0], u_preds[m1], u_preds[m2]))
                    M.append((u_vals[m0], u_vals[m1], u_vals[m2]))

                probs = self._solve_nash_blend(M, self.opp_weights)
                best_i = 0
                best_p = probs[0]
                for i in range(1, K):
                    if probs[i] > best_p:
                        best_p = probs[i]; best_i = i
                if best_p >= 0.55:
                    chosen_idx = best_i
                else:
                    h = (turn * 2654435761 + aether_pair[me] * 97 + int(vp_pair[me] * 10) * 31 + int(vp_pair[opp] * 10) * 17) & 0xFFFFFFFF
                    u = ((h ^ (h >> 16)) & 0xFFFF) / 65536.0
                    acc = 0.0
                    chosen_idx = best_i
                    for i in range(K):
                        acc += probs[i]
                        if u <= acc:
                            chosen_idx = i
                            break
                chosen = my_plans[chosen_idx]
                chosen_preds = all_preds[chosen_idx]

        mv_tuples, rec_tuples, _ = chosen
        spent_rec = 0
        for _, r0, r1, r2 in rec_tuples:
            spent_rec += (r0 + r1 + r2) * UNIT_COST
        leftover_ae = int(obs["my_aether"]) - spent_rec
        scan_node = self._choose_scan(obs, leftover_ae)
        sc_cost = SCAN_COST if scan_node is not None else 0

        self.prev_bel_state = state
        self.prev_en_plans = en_plans
        self.prev_pred_states = chosen_preds
        self.prev_my_act = (mv_tuples, rec_tuples, sc_cost)

        return {
            "moves": [{"from": s, "to": d, "units": [u0, u1, u2]} for s, d, u0, u1, u2 in mv_tuples],
            "recruits": [{"node": nid, "units": [r0, r1, r2]} for nid, r0, r1, r2 in rec_tuples],
            "scan": scan_node,
        }
