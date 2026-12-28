from __future__ import annotations

from typing import Any

NUM_NODES = 12
MAX_TURNS = 24
UNIT_COST = 3
SCAN_COST = 2
MAX_AETHER = 45

KIND_ID = {"base": 0, "extractor": 1, "relay": 2, "choke": 3, "road": 4}
MASK10 = 1023


def _combat_pk(pa: int, pb: int, kid: int, def_side: int) -> tuple[int, int]:
    ua0 = pa & 1023
    ua1 = (pa >> 10) & 1023
    ua2 = pa >> 20
    ub0 = pb & 1023
    ub1 = (pb >> 10) & 1023
    ub2 = pb >> 20
    ta = ua0 + ua1 + ua2
    tb = ub0 + ub1 + ub2
    if ta <= 0:
        return (-1, 0) if tb <= 0 else (1, pb)
    if tb <= 0:
        return 0, pa

    inv_b = 1.0 / tb
    inv_a = 1.0 / ta
    pb0, pb1, pb2 = ub0 * inv_b, ub1 * inv_b, ub2 * inv_b
    pa0, pa1, pa2 = ua0 * inv_a, ua1 * inv_a, ua2 * inv_a

    is_ext = kid == 1
    is_rc = kid == 2 or kid == 3
    is_bc = kid == 0 or kid == 3

    ea = 0.0
    if ua0 > 0:
        ea += ua0 * (pb0 + 1.55 * pb1 + 0.65 * pb2 + (0.12 if (def_side != 0 and is_ext) else 0.0))
    if ua1 > 0:
        ea += ua1 * (0.65 * pb0 + pb1 + 1.55 * pb2 + (0.12 if (def_side != 0 and is_rc) else 0.0))
    if ua2 > 0:
        ea += ua2 * (1.55 * pb0 + 0.65 * pb1 + pb2 + (0.15 if (def_side == 0 and is_bc) else 0.0))

    eb = 0.0
    if ub0 > 0:
        eb += ub0 * (pa0 + 1.55 * pa1 + 0.65 * pa2 + (0.12 if (def_side != 1 and is_ext) else 0.0))
    if ub1 > 0:
        eb += ub1 * (0.65 * pa0 + pa1 + 1.55 * pa2 + (0.12 if (def_side != 1 and is_rc) else 0.0))
    if ub2 > 0:
        eb += ub2 * (1.55 * pa0 + 0.65 * pa1 + pa2 + (0.15 if (def_side == 1 and is_bc) else 0.0))

    ea = round(ea, 6)
    eb = round(eb, 6)
    diff = ea - eb
    if -1e-9 <= diff <= 1e-9:
        if def_side == 0:
            winner, w0, w1, w2, lp, wp = 0, ua0, ua1, ua2, eb, ea
        elif def_side == 1:
            winner, w0, w1, w2, lp, wp = 1, ub0, ub1, ub2, ea, eb
        else:
            return -1, 0
    elif diff > 0.0:
        winner, w0, w1, w2, lp, wp = 0, ua0, ua1, ua2, eb, ea
    else:
        winner, w0, w1, w2, lp, wp = 1, ub0, ub1, ub2, ea, eb

    ratio = lp / (wp if wp > 1e-9 else 1e-9)
    if ratio > 1.0:
        ratio = 1.0
    elif ratio < 0.0:
        ratio = 0.0
    surv = 1.0 - (ratio ** 1.35)
    if surv < 0.15:
        surv = 0.15
    tw = w0 + w1 + w2
    tn = int(round(tw * surv))
    if tn < 1:
        tn = 1
    elif tn > tw:
        tn = tw

    scale = tn / float(tw)
    r0, r1, r2 = w0 * scale, w1 * scale, w2 * scale
    o0, o1, o2 = int(r0), int(r1), int(r2)
    rem = tn - (o0 + o1 + o2)
    if rem > 0:
        p0 = (-(r0 - o0), -w0, 1, 0)
        p1 = (-(r1 - o1), -w1, 2, 1)
        p2 = (-(r2 - o2), -w2, 0, 2)
        if p1 < p0:
            p0, p1 = p1, p0
        if p2 < p1:
            p1, p2 = p2, p1
            if p1 < p0:
                p0, p1 = p1, p0
        idx0 = p0[3]
        if idx0 == 0:
            o0 += 1
        elif idx0 == 1:
            o1 += 1
        else:
            o2 += 1
        if rem > 1:
            idx1 = p1[3]
            if idx1 == 0:
                o0 += 1
            elif idx1 == 1:
                o1 += 1
            else:
                o2 += 1
    return winner, o0 + (o1 << 10) + (o2 << 20)


def _sup_bits(own_mask: int, base_bit: int, adj_mask: list[int]) -> int:
    if not (own_mask & base_bit):
        return 0
    vis = base_bit
    front = base_bit
    while front:
        nxt = 0
        while front:
            lsb = front & -front
            front ^= lsb
            nxt |= adj_mask[lsb.bit_length() - 1]
        nxt &= own_mask & ~vis
        vis |= nxt
        front = nxt
    return vis


class Bot:
    def __init__(self) -> None:
        self.adj: list[list[int]] = []
        self.adj_mask: list[int] = []
        self.kind_id: list[int] = []
        self.incomes: list[int] = []
        self.inc_half: list[int] = []
        self.vpg_sup: list[float] = []
        self.vpg_unsup: list[float] = []
        self.val_sup: list[float] = []
        self.val_unsup: list[float] = []
        self.u_sup_b11: list[float] = []
        self.u_unsup_b11: list[float] = []
        self.u_sup_b0: list[float] = []
        self.u_unsup_b0: list[float] = []
        self.dist: list[list[int]] = []
        self.bel_owner: list[int] = [-1] * NUM_NODES
        self.bel_pk: list[int] = [0] * NUM_NODES
        self.last_seen: list[int] = [-1] * NUM_NODES
        self.opp_comp: list[float] = [2.0, 2.0, 2.0]
        self.opp_aether_est: float = 12.0
        self.prev_enemy_vp: float = 0.0
        self.opp_aggro: float = 0.5
        self.last_scan: int | None = None
        self._ccache: dict[tuple[int, int, int, int], tuple[int, int]] = {}

    def _combat(self, pa: int, pb: int, kid: int, ds: int) -> tuple[int, int]:
        key = (pa, pb, kid, ds)
        res = self._ccache.get(key)
        if res is None:
            res = _combat_pk(pa, pb, kid, ds)
            self._ccache[key] = res
        return res

    def _init_map(self, obs: dict[str, Any]) -> None:
        adj = [list(x) for x in obs["map"]["adj"]]
        self.adj = adj
        self.adj_mask = [sum(1 << nb for nb in adj[i]) for i in range(NUM_NODES)]
        nodes = obs["nodes"]
        kind_id = [KIND_ID.get(n["kind"], 3) for n in nodes]
        incomes = [int(n["income"]) for n in nodes]
        self.kind_id = kind_id
        self.incomes = incomes
        self.inc_half = [bi >> 1 for bi in incomes]
        self.vpg_sup = [
            1.0 + (2.0 if kind_id[i] == 1 else (1.0 if (kind_id[i] == 2 or (kind_id[i] == 3 and incomes[i] >= 2)) else 0.0))
            for i in range(NUM_NODES)
        ]
        self.vpg_unsup = [
            1.0 + (1.0 if (kind_id[i] == 1 or kind_id[i] == 2 or (kind_id[i] == 3 and incomes[i] >= 2)) else 0.0)
            for i in range(NUM_NODES)
        ]
        self.val_sup = [self.vpg_sup[i] + 0.45 * incomes[i] for i in range(NUM_NODES)]
        self.val_unsup = [self.vpg_unsup[i] + 0.225 * incomes[i] for i in range(NUM_NODES)]

        dist = [[99] * NUM_NODES for _ in range(NUM_NODES)]
        for s in range(NUM_NODES):
            ds = dist[s]
            ds[s] = 0
            q = [s]
            qi = 0
            while qi < len(q):
                u = q[qi]
                qi += 1
                du = ds[u] + 1
                for v in adj[u]:
                    if ds[v] == 99:
                        ds[v] = du
                        q.append(v)
        self.dist = dist
        self.u_sup_b11 = [1.85 * 1.08 + 0.25 * (4 - dist[i][11]) for i in range(NUM_NODES)]
        self.u_unsup_b11 = [1.85 * 0.90 + 0.25 * (4 - dist[i][11]) for i in range(NUM_NODES)]
        self.u_sup_b0 = [1.85 * 1.08 + 0.25 * (4 - dist[i][0]) for i in range(NUM_NODES)]
        self.u_unsup_b0 = [1.85 * 0.90 + 0.25 * (4 - dist[i][0]) for i in range(NUM_NODES)]

        me = int(obs["player"])
        opp = 1 - me
        for i in range(NUM_NODES):
            n = nodes[i]
            if n["visible"]:
                own = int(n["owner"])
                self.bel_owner[i] = own
                if own == me:
                    u = n["my_units"]
                elif own == opp:
                    u = n["enemy_units"]
                else:
                    u = n["neutral_units"] or (0, 0, 0)
                self.bel_pk[i] = u[0] + (u[1] << 10) + (u[2] << 20)
                self.last_seen[i] = 0
            else:
                self.bel_owner[i] = 1 if (me == 0 and i == 11) else (0 if (me == 1 and i == 0) else -1)
                self.bel_pk[i] = 2 + (2 << 10) + (2 << 20) if (i == 0 or i == 11) else 1 + (1 << 10) + (1 << 20)
                self.last_seen[i] = -1

        for i in range(NUM_NODES):
            if self.last_seen[i] == 0 and self.bel_owner[i] == -1:
                m = 11 - i
                if self.last_seen[m] < 0 and self.bel_owner[m] == -1:
                    self.bel_pk[m] = self.bel_pk[i]
        self.prev_enemy_vp = float(obs["enemy_vp"])
        self.opp_aether_est = float(obs["my_aether"])

    def _update_beliefs(self, obs: dict[str, Any]) -> None:
        turn = int(obs["turn"])
        if not self.adj:
            self._init_map(obs)
            return

        me = int(obs["player"])
        opp = 1 - me
        en_base = int(obs["enemy_base"])
        my_base = int(obs["my_base"])
        nodes = obs["nodes"]
        adj = self.adj
        dist_mb = self.dist[my_base]

        for c in (obs.get("last_combats") or ()):
            eb = c["enemy_before"]
            oc = self.opp_comp
            oc[0] = 0.85 * oc[0] + 0.35 * eb[0]
            oc[1] = 0.85 * oc[1] + 0.35 * eb[1]
            oc[2] = 0.85 * oc[2] + 0.35 * eb[2]
            cn = int(c["node"])
            if dist_mb[cn] <= 2:
                self.opp_aggro = min(1.0, self.opp_aggro + 0.14)
            if c["kind"] == "battle" and c["winner"] == opp and not nodes[cn]["visible"]:
                self.bel_owner[cn] = opp

        for i in range(NUM_NODES):
            n = nodes[i]
            if n["visible"]:
                own = int(n["owner"])
                self.bel_owner[i] = own
                if own == me:
                    u = n["my_units"]
                    self.bel_pk[i] = u[0] + (u[1] << 10) + (u[2] << 20)
                elif own == opp:
                    eu = n["enemy_units"]
                    self.bel_pk[i] = eu[0] + (eu[1] << 10) + (eu[2] << 20)
                    oc = self.opp_comp
                    oc[0] = 0.92 * oc[0] + 0.15 * eu[0]
                    oc[1] = 0.92 * oc[1] + 0.15 * eu[1]
                    oc[2] = 0.92 * oc[2] + 0.15 * eu[2]
                    if dist_mb[i] <= 2:
                        self.opp_aggro = min(1.0, self.opp_aggro + 0.06)
                else:
                    nu = n["neutral_units"] or (0, 0, 0)
                    pk = nu[0] + (nu[1] << 10) + (nu[2] << 20)
                    self.bel_pk[i] = pk
                    m = 11 - i
                    if self.last_seen[m] < 0 and turn <= 5 and self.bel_owner[m] == -1:
                        self.bel_pk[m] = pk
                self.last_seen[i] = turn
            else:
                age = turn - self.last_seen[i]
                if self.bel_owner[i] == opp and i == en_base and age >= 1:
                    pk = self.bel_pk[i]
                    if (pk & 1023) + ((pk >> 10) & 1023) + (pk >> 20) < 5:
                        self.bel_pk[i] = pk + 1025  # +1 V, +1 S
                elif self.bel_owner[i] == -1 and turn >= 2:
                    en_nbs = 0
                    for nb in adj[i]:
                        if self.bel_owner[nb] == opp:
                            en_nbs += 1
                    if (self.dist[i][en_base] == 1 and self.kind_id[i] == 1 and age >= 2) or (age >= 3 and en_nbs >= 2 and self.incomes[i] >= 2):
                        self.bel_owner[i] = opp
                        self.bel_pk[i] = 1049601  # (1, 1, 1)

        evp = float(obs["enemy_vp"])
        dvp = evp - self.prev_enemy_vp
        if dvp < 0.0:
            dvp = 0.0
        self.prev_enemy_vp = evp
        est_inc = 4 if dvp <= 1.0 else max(4, int(round(dvp * 1.45)))
        self.opp_aether_est = min(float(MAX_AETHER), self.opp_aether_est * 0.35 + est_inc)

    def _pick_counter_pk(self, pa: int, pb: int, kid: int, ds: int, need_min: int) -> int:
        if pa == 0 or pb == 0 or need_min <= 0:
            return pa
        a0 = pa & 1023
        a1 = (pa >> 10) & 1023
        a2 = pa >> 20
        tot = a0 + a1 + a2
        b0 = pb & 1023
        b1 = (pb >> 10) & 1023
        b2 = pb >> 20
        tb = b0 + b1 + b2
        inv_b = 1.0 / tb
        pb0, pb1, pb2 = b0 * inv_b, b1 * inv_b, b2 * inv_b
        s0 = pb0 + 1.55 * pb1 + 0.65 * pb2 + (0.12 if (ds != 0 and kid == 1) else 0.0)
        s1 = 0.65 * pb0 + pb1 + 1.55 * pb2 + (0.12 if (ds != 0 and (kid == 2 or kid == 3)) else 0.0)
        s2 = 1.55 * pb0 + 0.65 * pb1 + pb2
        if s0 >= s1 and s0 >= s2:
            o0, o1, o2 = (0, 1, 2) if s1 >= s2 else (0, 2, 1)
        elif s1 >= s0 and s1 >= s2:
            o0, o1, o2 = (1, 0, 2) if s0 >= s2 else (1, 2, 0)
        else:
            o0, o1, o2 = (2, 0, 1) if s0 >= s1 else (2, 1, 0)

        r = [a0, a1, a2]
        c = [0, 0, 0]
        cpk = 0
        cs = 0
        shifts = (1, 1024, 1048576)
        for _ in range(tot):
            bt = o0 if r[o0] > 0 else (o1 if r[o1] > 0 else o2)
            c[bt] += 1
            r[bt] -= 1
            cpk += shifts[bt]
            cs += 1
            w, wpk = self._combat(cpk, pb, kid, ds)
            if w == 0:
                ss = (wpk & 1023) + ((wpk >> 10) & 1023) + (wpk >> 20)
                if ss >= need_min and (ss * 10 >= cs * 7 or ss >= cs - 1):
                    return cpk
        return pa

    def _recruit_mix(self, nid: int, can: int, owners: list[int], unit_pk: list[int], me: int, is_def: bool) -> list[int]:
        if can <= 0:
            return [0, 0, 0]
        opp = 1 - me
        t0 = t1 = t2 = 0.0
        has_local = False
        ext_b = rc_b = False
        kind_id = self.kind_id
        for nb in self.adj[nid]:
            onb = owners[nb]
            if onb != me:
                pk = unit_pk[nb]
                w_nb = 1.6 if onb == opp else 0.9
                if pk > 0:
                    has_local = True
                    t0 += (pk & 1023) * w_nb
                    t1 += ((pk >> 10) & 1023) * w_nb
                    t2 += (pk >> 20) * w_nb
                nbk = kind_id[nb]
                if nbk == 1:
                    ext_b = True
                elif nbk == 2 or nbk == 3:
                    rc_b = True
        oc = self.opp_comp
        gt = oc[0] + oc[1] + oc[2]
        if gt > 0.1:
            mul = (1.2 if has_local else 3.0) / gt
            t0 += oc[0] * mul
            t1 += oc[1] * mul
            t2 += oc[2] * mul

        nk = kind_id[nid]
        v_sc = t1 * 1.55 + t0 + (0.25 if ext_b else 0.0)
        s_sc = t2 * 1.55 + t1 + (0.25 if rc_b else 0.0)
        b_sc = t0 * 1.55 + t2 + (0.45 if (is_def and (nk == 0 or nk == 3)) else 0.0)
        u0 = u1 = u2 = 0
        for _ in range(can):
            sv = v_sc - u0 * 0.35
            ss = s_sc - u1 * 0.35
            sb = b_sc - u2 * 0.35
            if sv >= ss and sv >= sb:
                u0 += 1
            elif ss >= sb:
                u1 += 1
            else:
                u2 += 1
        return [u0, u1, u2]

    def _mobile_pk(self, av_pk: int, keep_n: int, tv_pk: int) -> int:
        if av_pk == 0:
            return 0
        if keep_n <= 0:
            return av_pk
        r0 = av_pk & 1023
        r1 = (av_pk >> 10) & 1023
        r2 = av_pk >> 20
        if r0 + r1 + r2 <= keep_n:
            return 0
        s0 = 1.0 + ((tv_pk >> 10) & 1023) * 0.5
        s1 = 1.0 + (tv_pk >> 20) * 0.5
        s2 = 2.0 + (tv_pk & 1023) * 0.5
        for _ in range(keep_n):
            if r0 > 0 and (r1 == 0 or s0 >= s1) and (r2 == 0 or s0 >= s2):
                r0 -= 1
            elif r1 > 0 and (r2 == 0 or s1 >= s2):
                r1 -= 1
            else:
                r2 -= 1
        return r0 + (r1 << 10) + (r2 << 20)

    def _generate_candidates(self, turn: int, owners: list[int], unit_pk: list[int],
                             own_m: int, eown_m: int, sup_m: int, esup_m: int, me: int, aether: int, is_opp: bool) -> list[dict[str, Any]]:
        opp = 1 - me
        my_base = 0 if me == 0 else 11
        en_base = 11 - my_base
        adj = self.adj
        adj_mask = self.adj_mask
        kind_id = self.kind_id
        incomes = self.incomes
        dist = self.dist

        unit_tot = [0] * NUM_NODES
        init_av = [0] * NUM_NODES
        for i in range(NUM_NODES):
            pk = unit_pk[i]
            if pk > 0:
                unit_tot[i] = (pk & 1023) + ((pk >> 10) & 1023) + (pk >> 20)
            if owners[i] == me:
                init_av[i] = pk

        threat_pow = [0] * NUM_NODES
        max_adj_th = [0] * NUM_NODES
        threat_pk = [0] * NUM_NODES
        en_2hop_base = 0
        for i in range(NUM_NODES):
            oi = owners[i]
            if oi == me:
                tp = mx = tv = 0
                for nb in adj[i]:
                    if owners[nb] == opp:
                        s = unit_tot[nb]
                        tp += s
                        if s > mx:
                            mx = s
                        tv += unit_pk[nb]
                threat_pow[i] = tp
                max_adj_th[i] = mx
                threat_pk[i] = tv
            elif oi == opp and dist[i][my_base] == 2:
                en_2hop_base += unit_tot[i]

        crit_value = [0.0] * NUM_NODES
        if not is_opp and owners[my_base] == me:
            base_bit = 1 << my_base
            for u in range(NUM_NODES):
                if u != my_base and ((sup_m >> u) & 1) and threat_pow[u] > 0:
                    ns = _sup_bits(own_m ^ (1 << u), base_bit, adj_mask)
                    lost_m = sup_m & ~ns
                    lost = 0.0
                    while lost_m:
                        lsb = lost_m & -lost_m
                        lost_m ^= lsb
                        lost += incomes[lsb.bit_length() - 1] + 3.0
                    crit_value[u] = lost

        rec_cache: dict[tuple[int, int, bool], list[int]] = {}
        def get_rec(nid_c: int, can_c: int, is_d: bool) -> list[int]:
            k = (nid_c, can_c, is_d)
            r = rec_cache.get(k)
            if r is None:
                r = self._recruit_mix(nid_c, can_c, owners, unit_pk, me, is_d)
                rec_cache[k] = r
            return r

        en_cut_val = [0.0] * NUM_NODES
        if owners[en_base] == opp and turn >= 2:
            eb_bit = 1 << en_base
            for t in range(NUM_NODES):
                if owners[t] == opp and t != en_base and ((esup_m >> t) & 1):
                    adj_to_me = False
                    for nb in adj[t]:
                        if owners[nb] == me:
                            adj_to_me = True
                            break
                    if adj_to_me:
                        ns = _sup_bits(eown_m ^ (1 << t), eb_bit, adj_mask)
                        lost_m = esup_m & ~ns
                        lost = 0.0
                        while lost_m:
                            lsb = lost_m & -lost_m
                            lost_m ^= lsb
                            lost += incomes[lsb.bit_length() - 1] + 2.5
                        en_cut_val[t] = lost

        front_dist = [99] * NUM_NODES
        for nid in range(NUM_NODES):
            best = 99
            dn = dist[nid]
            for t in range(NUM_NODES):
                if owners[t] != me and dn[t] < best:
                    best = dn[t]
            front_dist[nid] = best

        targets = [t for t in range(NUM_NODES) if owners[t] != me]
        sup_nodes = [i for i in range(NUM_NODES) if (sup_m >> i) & 1]
        en_ae = int(self.opp_aether_est) if not is_opp else aether

        if is_opp:
            modes = ("defend_ambush", "econ_safe", "concentrated", "raid_cut")
        else:
            if turn == 0:
                modes = ("econ_safe", "t0_ext_fist", "t0_double_ext", "concentrated")
            else:
                modes = ("econ_safe", "concentrated", "raid_cut", "defend_ambush", "all_in_base")

        cands: list[dict[str, Any]] = []
        for mode in modes:
            moves = []
            av = list(init_av)
            rem_aether = int(aether)
            recruits = []
            rec_used = [0] * NUM_NODES
            def_hold = [0] * NUM_NODES

            if owners[my_base] == me:
                tp_b = threat_pow[my_base]
                if tp_b > 0:
                    need_b = tp_b + (2 if (not is_opp and en_ae >= 6) else 1)
                    cur_b = unit_tot[my_base]
                    need_sp = need_b - cur_b
                    if need_sp < 0:
                        need_sp = 0
                    can_sp = min(4, rem_aether // UNIT_COST, need_sp + 1)
                    if can_sp > 0:
                        ru = get_rec(my_base, can_sp, True)
                        cnt_r = ru[0] + ru[1] + ru[2]
                        if cnt_r > 0:
                            recruits.append({"node": my_base, "units": [ru[0], ru[1], ru[2]]})
                            rec_used[my_base] = cnt_r
                            rem_aether -= cnt_r * UNIT_COST
                    hold_b = need_b - rec_used[my_base]
                    if hold_b < 0:
                        hold_b = 0
                    def_hold[my_base] = hold_b if hold_b < cur_b else cur_b
                elif turn >= 1 and en_2hop_base >= 2 and (mode == "econ_safe" or mode == "defend_ambush"):
                    def_hold[my_base] = 1 if unit_tot[my_base] > 0 else 0

            for i in range(NUM_NODES):
                if i == my_base or owners[i] != me or threat_pow[i] <= 0:
                    continue
                if mode == "defend_ambush":
                    need = max_adj_th[i] + 1
                elif crit_value[i] >= 5.0 or kind_id[i] == 1 or kind_id[i] == 2:
                    need = max_adj_th[i] if mode == "econ_safe" else 0
                else:
                    need = 0
                if need > 0 and ((sup_m >> i) & 1):
                    can_sp = min(2 - rec_used[i], rem_aether // UNIT_COST, need)
                    if can_sp > 0:
                        ru = get_rec(i, can_sp, True)
                        cnt_r = ru[0] + ru[1] + ru[2]
                        if cnt_r > 0:
                            recruits.append({"node": i, "units": [ru[0], ru[1], ru[2]]})
                            rec_used[i] += cnt_r
                            rem_aether -= cnt_r * UNIT_COST
                            need -= cnt_r
                            if need < 0:
                                need = 0
                cur_i = unit_tot[i]
                def_hold[i] = need if need < cur_i else cur_i

            if mode == "t0_ext_fist" or mode == "t0_double_ext":
                ext_t = max([t for t in range(NUM_NODES) if kind_id[t] == 1 and dist[my_base][t] == 2],
                            key=lambda x: incomes[x], default=-1)
                nbs = list(adj[my_base])
                bp = av[my_base]
                r0, r1, r2 = bp & 1023, (bp >> 10) & 1023, bp >> 20
                if mode == "t0_ext_fist" and ext_t >= 0:
                    via = max([nb for nb in nbs if dist[nb][ext_t] == 1], key=lambda x: incomes[x] + (2 if kind_id[x] == 1 else 0))
                    others = [nb for nb in nbs if nb != via]
                    sec = max(others, key=lambda x: incomes[x] * 2 + (3 if kind_id[x] == 2 else 0)) if others else -1
                    spk = self._pick_counter_pk(bp, unit_pk[via], kind_id[via], 1, 2)
                    sl = [spk & 1023, (spk >> 10) & 1023, spk >> 20]
                    rm = [r0 - sl[0], r1 - sl[1], r2 - sl[2]]
                    while sl[0] + sl[1] + sl[2] < 4 and rm[0] + rm[1] + rm[2] > 0:
                        for ti in (2, 1, 0):
                            if rm[ti] > 0:
                                sl[ti] += 1; rm[ti] -= 1; break
                    if sl[0] + sl[1] + sl[2] > 0:
                        moves.append({"from": my_base, "to": via, "units": sl})
                    if sec >= 0 and rm[0] + rm[1] + rm[2] > 0:
                        moves.append({"from": my_base, "to": sec, "units": rm})
                else:
                    nbs.sort(key=lambda x: (incomes[x] * 3 + (4 if kind_id[x] == 2 else 0) + (2 if kind_id[x] == 1 else 0)), reverse=True)
                    cur_bp = bp
                    for nb in nbs[:2]:
                        if cur_bp <= 0:
                            break
                        spk = self._pick_counter_pk(cur_bp, unit_pk[nb], kind_id[nb], 1, 3)
                        snd = [spk & 1023, (spk >> 10) & 1023, spk >> 20]
                        c0, c1, c2 = cur_bp & 1023, (cur_bp >> 10) & 1023, cur_bp >> 20
                        rm = [c0 - snd[0], c1 - snd[1], c2 - snd[2]]
                        while snd[0] + snd[1] + snd[2] < 3 and rm[0] + rm[1] + rm[2] > 0:
                            for ti in (0, 1, 2):
                                if rm[ti] > 0:
                                    snd[ti] += 1; rm[ti] -= 1; break
                        moves.append({"from": my_base, "to": nb, "units": snd})
                        cur_bp = rm[0] + (rm[1] << 10) + (rm[2] << 20)
            else:
                t_scores = {}
                is_allin = mode == "all_in_base"
                is_raid = mode == "raid_cut"
                is_econ = mode == "econ_safe"
                is_amb = mode == "defend_ambush"
                for t in targets:
                    ep = unit_tot[t]
                    if owners[t] == opp and ((esup_m >> t) & 1) and not is_opp:
                        if t == en_base:
                            ep += min(4, en_ae // 3)
                        elif not is_allin:
                            ep += min(2, en_ae // 3)
                    tk = kind_id[t]
                    val = incomes[t] * 4.5 + (5.5 if tk == 1 else 0.0)
                    if tk == 2:
                        val += 7.5 if turn < 16 else 2.5
                    if t == en_base:
                        val += 140.0 if is_allin else 80.0
                    if is_raid:
                        val += en_cut_val[t] * 2.6 + (6.0 if owners[t] == opp else 0.0)
                    if is_econ and owners[t] == -1:
                        val += 8.5
                    if is_amb and owners[t] == opp:
                        val -= 6.0
                    if turn >= 21:
                        val += 12.0
                    t_scores[t] = val - ep * 3.1 - dist[t][en_base] * (0.4 if not is_allin else -2.0)

                s_targets = sorted(targets, key=t_scores.__getitem__, reverse=True)

                for tid in s_targets:
                    epk = unit_pk[tid]
                    t_own = owners[tid]
                    if t_own == opp and ((esup_m >> tid) & 1) and not is_opp:
                        if tid == en_base:
                            pad = min(4, en_ae // 3)
                            p0 = pad // 3
                            p2 = pad // 3
                            p1 = pad - p0 - p2
                            epk += p0 + (p1 << 10) + (p2 << 20)
                        elif not is_allin and en_ae >= 6:
                            epk += 1025  # +1 V, +1 S

                    adj_srcs = [s for s in adj[tid] if owners[s] == me and av[s] > 0]
                    if not adj_srcs:
                        continue

                    tk = kind_id[tid]
                    ds = 1 if (t_own == opp or epk > 0) else -1
                    if (is_econ or is_amb) and t_own == -1:
                        best_s = -1
                        best_mob = 0
                        for s in adj_srcs:
                            m_s = (av[s] & 1023) + ((av[s] >> 10) & 1023) + (av[s] >> 20) - def_hold[s]
                            if m_s > best_mob:
                                best_mob = m_s
                                best_s = s
                        if best_s < 0:
                            continue
                        mpk = self._mobile_pk(av[best_s], def_hold[best_s], threat_pk[best_s])
                        if mpk == 0:
                            continue
                        spk = self._pick_counter_pk(mpk, epk, tk, ds, max(1, min(2, best_mob)))
                        w, wpk = self._combat(spk, epk, tk, ds)
                        if w == 0:
                            ss_n = (wpk & 1023) + ((wpk >> 10) & 1023) + (wpk >> 20)
                            sn_n = (spk & 1023) + ((spk >> 10) & 1023) + (spk >> 20)
                            if ss_n >= max(1, sn_n - 1):
                                moves.append({"from": best_s, "to": tid, "units": [spk & 1023, (spk >> 10) & 1023, spk >> 20]})
                                av[best_s] -= spk
                    else:
                        if len(adj_srcs) > 1:
                            adj_srcs.sort(key=lambda s: (threat_pow[s], -unit_tot[s]))
                        ppk = 0
                        chosen_s = []
                        eu_tot = (epk & 1023) + ((epk >> 10) & 1023) + (epk >> 20)
                        for s in adj_srcs:
                            mpk = self._mobile_pk(av[s], def_hold[s], threat_pk[s])
                            if mpk == 0:
                                continue
                            ms = (mpk & 1023) + ((mpk >> 10) & 1023) + (mpk >> 20)
                            if ms >= eu_tot + 5 and not chosen_s and tid != en_base:
                                spk = self._pick_counter_pk(mpk, epk, tk, ds, max(2, eu_tot + 2))
                            else:
                                spk = mpk
                            chosen_s.append((s, spk))
                            ppk += spk
                            w, wpk = self._combat(ppk, epk, tk, ds)
                            if w == 0:
                                ss_n = (wpk & 1023) + ((wpk >> 10) & 1023) + (wpk >> 20)
                                ps_n = (ppk & 1023) + ((ppk >> 10) & 1023) + (ppk >> 20)
                                if not is_econ or ss_n >= max(1, (ps_n * 55) // 100):
                                    for s2_id, xpk in chosen_s:
                                        moves.append({"from": s2_id, "to": tid, "units": [xpk & 1023, (xpk >> 10) & 1023, xpk >> 20]})
                                        av[s2_id] -= xpk
                                    break

                for i in range(NUM_NODES):
                    if owners[i] != me or av[i] == 0:
                        continue
                    if threat_pow[i] > 0 and not is_allin:
                        continue
                    mpk = self._mobile_pk(av[i], def_hold[i], threat_pk[i])
                    if mpk == 0:
                        continue
                    owned_nbs = [nb for nb in adj[i] if owners[nb] == me]
                    if not owned_nbs:
                        continue
                    di_eb = dist[i][en_base]
                    if is_allin:
                        nb = min(owned_nbs, key=lambda x: (dist[x][en_base], -threat_pow[x]))
                        if dist[nb][en_base] < di_eb:
                            moves.append({"from": i, "to": nb, "units": [mpk & 1023, (mpk >> 10) & 1023, mpk >> 20]})
                            av[i] -= mpk
                    else:
                        cur_fd = front_dist[i]
                        cand_nbs = [nb for nb in owned_nbs if front_dist[nb] < cur_fd or threat_pow[nb] > 0]
                        if cand_nbs:
                            nb = max(cand_nbs, key=lambda x: threat_pow[x] * 3.0 - front_dist[x] * 2.0 + incomes[x] * 0.2 - dist[x][en_base] * 0.3)
                            moves.append({"from": i, "to": nb, "units": [mpk & 1023, (mpk >> 10) & 1023, mpk >> 20]})
                            av[i] -= mpk

            if rem_aether >= UNIT_COST and sup_nodes:
                sup_scores = {}
                for nid in sup_nodes:
                    cap = (4 if nid == my_base else 2) - rec_used[nid]
                    if cap <= 0:
                        continue
                    ae_cnt = an_cnt = 0
                    for nb in adj[nid]:
                        onb = owners[nb]
                        if onb == opp:
                            ae_cnt += 1
                        elif onb == -1:
                            an_cnt += 1
                    if turn >= 22:
                        sup_scores[nid] = (10.0 + (2.0 if nid != my_base else 1.0), -dist[nid][en_base])
                    elif mode == "defend_ambush":
                        sup_scores[nid] = (ae_cnt * 3.0 + threat_pow[nid] * 4.0 - dist[nid][en_base] * 0.4, 1.0)
                    else:
                        sup_scores[nid] = (ae_cnt * 3.5 + an_cnt * 2.0 + (2.5 if nid != my_base else 0.0) - dist[nid][en_base] * 0.85, float(incomes[nid]))
                if sup_scores:
                    for nid in sorted(sup_scores, key=sup_scores.__getitem__, reverse=True):
                        if rem_aether < UNIT_COST:
                            break
                        cap = (4 if nid == my_base else 2) - rec_used[nid]
                        can = cap if cap < rem_aether // UNIT_COST else rem_aether // UNIT_COST
                        if can <= 0:
                            continue
                        ru = get_rec(nid, can, threat_pow[nid] > 0)
                        cnt_r = ru[0] + ru[1] + ru[2]
                        if cnt_r > 0:
                            merged = False
                            for r_entry in recruits:
                                if r_entry["node"] == nid:
                                    eu = r_entry["units"]
                                    eu[0] += ru[0]; eu[1] += ru[1]; eu[2] += ru[2]
                                    merged = True
                                    break
                            if not merged:
                                recruits.append({"node": nid, "units": [ru[0], ru[1], ru[2]]})
                            rec_used[nid] += cnt_r
                            rem_aether -= cnt_r * UNIT_COST

            cands.append({"moves": moves, "recruits": recruits, "scan": None, "_rem_aether": rem_aether})
        return cands

    def _prep_cand(self, owners: list[int], unit_pk: list[int], sup_m: int, aeth_p: int, p: int, act: dict[str, Any]):
        rem_ae = int(aeth_p)
        base = 0 if p == 0 else 11
        st = [unit_pk[i] if owners[i] == p else 0 for i in range(NUM_NODES)]
        sp = [0] * NUM_NODES
        rec_used = [0] * NUM_NODES
        for entry in act["recruits"]:
            nid = entry["node"]
            if not ((sup_m >> nid) & 1):
                continue
            ur = entry["units"]
            cap = 4 if nid == base else 2
            room = cap - rec_used[nid]
            avail_u = rem_ae // UNIT_COST
            if avail_u < room:
                room = avail_u
            if room <= 0:
                continue
            u0, u1, u2 = ur[0], ur[1], ur[2]
            tot = u0 + u1 + u2
            if tot <= room:
                sp[nid] += u0 + (u1 << 10) + (u2 << 20)
                rec_used[nid] += tot
                rem_ae -= tot * UNIT_COST
            else:
                k0 = u0 if u0 < room else room
                room -= k0
                k1 = u1 if u1 < room else room
                room -= k1
                k2 = u2 if u2 < room else room
                tk = k0 + k1 + k2
                sp[nid] += k0 + (k1 << 10) + (k2 << 20)
                rec_used[nid] += tk
                rem_ae -= tk * UNIT_COST

        edges: dict[tuple[int, int], int] = {}
        for entry in act["moves"]:
            src, dst, ur = entry["from"], entry["to"], entry["units"]
            pk = st[src]
            if pk == 0:
                continue
            a0, a1, a2 = pk & 1023, (pk >> 10) & 1023, pk >> 20
            s0 = ur[0] if ur[0] < a0 else a0
            s1 = ur[1] if ur[1] < a1 else a1
            s2 = ur[2] if ur[2] < a2 else a2
            spk = s0 + (s1 << 10) + (s2 << 20)
            if spk > 0:
                st[src] = pk - spk
                k = (src, dst)
                edges[k] = edges.get(k, 0) + spk

        for i in range(NUM_NODES):
            if sp[i]:
                st[i] += sp[i]
        return rem_ae, st, edges

    def _sim_pair(self, owners0: list[int], units0_pk: list[int],
                  prev_m0: int, prev_m1: int, prev_sup0: int, prev_sup1: int,
                  vp0_0: float, vp0_1: float, prep0: tuple[Any, ...], prep1: tuple[Any, ...]):
        rem0, b0, e0 = prep0
        rem1, b1, e1 = prep1
        f0 = list(b0)
        f1 = list(b1)

        if e0 or e1:
            handled = set()
            for (u, v), u0 in e0.items():
                u1 = e1.get((v, u))
                if u1 is not None:
                    handled.add((v, u))
                    w, spk = self._combat(u0, u1, 4, -1)
                    if w == 0:
                        f0[v] += spk
                    elif w == 1:
                        f1[u] += spk
                else:
                    f0[v] += u0
            if handled:
                for (u, v), u1 in e1.items():
                    if (u, v) not in handled:
                        f1[v] += u1
            else:
                for (u, v), u1 in e1.items():
                    f1[v] += u1

        new_owners = list(owners0)
        new_pk = list(units0_pk)
        own_m0 = own_m1 = 0
        kind_id = self.kind_id
        for i in range(NUM_NODES):
            old_own = owners0[i]
            a = f0[i]
            c = f1[i]
            if a and c:
                nk = kind_id[i]
                w, wpk = self._combat(a, c, nk, old_own)
                if w == -1:
                    if old_own == -1:
                        new_owners[i] = -1
                    else:
                        new_owners[i] = old_own
                        new_pk[i] = 0
                elif old_own == -1:
                    nu = units0_pk[i]
                    if nu > 0:
                        w2, xpk = self._combat(wpk, nu, nk, 1)
                        new_owners[i] = w if w2 == 0 else -1
                        new_pk[i] = xpk
                    else:
                        new_owners[i] = w
                        new_pk[i] = wpk
                else:
                    new_owners[i] = w
                    new_pk[i] = wpk
            elif a:
                if old_own == -1:
                    nu = units0_pk[i]
                    if nu > 0:
                        w2, xpk = self._combat(a, nu, kind_id[i], 1)
                        new_owners[i] = 0 if w2 == 0 else -1
                        new_pk[i] = xpk
                    else:
                        new_owners[i] = 0
                        new_pk[i] = a
                else:
                    new_owners[i] = 0
                    new_pk[i] = a
            elif c:
                if old_own == -1:
                    nu = units0_pk[i]
                    if nu > 0:
                        w2, xpk = self._combat(c, nu, kind_id[i], 1)
                        new_owners[i] = 1 if w2 == 0 else -1
                        new_pk[i] = xpk
                    else:
                        new_owners[i] = 1
                        new_pk[i] = c
                else:
                    new_owners[i] = 1
                    new_pk[i] = c
            else:
                if old_own >= 0:
                    new_owners[i] = old_own
                    new_pk[i] = 0

            no_i = new_owners[i]
            if no_i == 0:
                own_m0 |= 1 << i
            elif no_i == 1:
                own_m1 |= 1 << i

        sup0 = prev_sup0 if own_m0 == prev_m0 else _sup_bits(own_m0, 1, self.adj_mask)
        sup1 = prev_sup1 if own_m1 == prev_m1 else _sup_bits(own_m1, 2048, self.adj_mask)
        inc0 = inc1 = 0
        vpg0 = vpg1 = 0.0
        incomes = self.incomes
        inc_half = self.inc_half
        vpg_sup = self.vpg_sup
        vpg_unsup = self.vpg_unsup
        for i in range(NUM_NODES):
            no_i = new_owners[i]
            if no_i < 0:
                continue
            if no_i == 0:
                if (sup0 >> i) & 1:
                    inc0 += incomes[i]
                    vpg0 += vpg_sup[i]
                else:
                    inc0 += inc_half[i]
                    vpg0 += vpg_unsup[i]
            else:
                if (sup1 >> i) & 1:
                    inc1 += incomes[i]
                    vpg1 += vpg_sup[i]
                else:
                    inc1 += inc_half[i]
                    vpg1 += vpg_unsup[i]

        na0 = rem0 + inc0
        if na0 > MAX_AETHER:
            na0 = MAX_AETHER
        na1 = rem1 + inc1
        if na1 > MAX_AETHER:
            na1 = MAX_AETHER
        return new_owners, new_pk, na0, na1, vp0_0 + vpg0, vp0_1 + vpg1, sup0, sup1, own_m0, own_m1

    def _eval_state(self, owners: list[int], unit_pk: list[int], a0: int, a1: int,
                    vp0: float, vp1: float, sup0: int, sup1: int, me: int, next_turn: int) -> float:
        opp = 1 - me
        my_base = 0 if me == 0 else 11
        en_base = 11 - my_base
        p0k = owners[11] == 0
        p1k = owners[0] == 1
        if (me == 0 and p0k and not p1k) or (me == 1 and p1k and not p0k):
            return 100000.0 + (MAX_TURNS - next_turn) * 100.0
        if (me == 0 and p1k and not p0k) or (me == 1 and p0k and not p1k):
            return -100000.0 - (MAX_TURNS - next_turn) * 100.0

        my_sup = sup0 if me == 0 else sup1
        en_sup = sup1 if me == 0 else sup0
        my_ae = a0 if me == 0 else a1
        en_ae = a1 if me == 0 else a0
        my_vp = vp0 if me == 0 else vp1
        en_vp = vp1 if me == 0 else vp0
        u_sup_me = self.u_sup_b11 if me == 0 else self.u_sup_b0
        u_unsup_me = self.u_unsup_b11 if me == 0 else self.u_unsup_b0
        u_sup_en = self.u_sup_b0 if me == 0 else self.u_sup_b11
        u_unsup_en = self.u_unsup_b0 if me == 0 else self.u_unsup_b11

        own_diff = 0
        comb_diff = val_diff = pos_score = 0.0
        m0 = m1 = m2 = e0 = e1 = e2 = 0
        kind_id = self.kind_id
        val_sup = self.val_sup
        val_unsup = self.val_unsup
        rel_w = 2.6 if next_turn < 18 else 0.5

        for i in range(NUM_NODES):
            o = owners[i]
            if o < 0:
                continue
            pk = unit_pk[i]
            if pk > 0:
                u0 = pk & 1023
                u1 = (pk >> 10) & 1023
                u2 = pk >> 20
                ut = u0 + u1 + u2
            else:
                u0 = u1 = u2 = ut = 0
            if o == me:
                own_diff += 1
                m0 += u0; m1 += u1; m2 += u2
                if (my_sup >> i) & 1:
                    comb_diff += ut * u_sup_me[i]
                    val_diff += val_sup[i]
                    if i != my_base:
                        pos_score += 1.3
                else:
                    comb_diff += ut * u_unsup_me[i]
                    val_diff += val_unsup[i]
                if kind_id[i] == 2:
                    pos_score += rel_w
            else:
                own_diff -= 1
                e0 += u0; e1 += u1; e2 += u2
                if (en_sup >> i) & 1:
                    comb_diff -= ut * u_sup_en[i]
                    val_diff -= val_sup[i]
                    if i != en_base:
                        pos_score -= 1.3
                else:
                    comb_diff -= ut * u_unsup_en[i]
                    val_diff -= val_unsup[i]
                if kind_id[i] == 2:
                    pos_score -= rel_w

        bp = unit_pk[my_base]
        base_def = (bp & 1023) + ((bp >> 10) & 1023) + (bp >> 20) if bp > 0 else 0
        en_near = 0
        for nb in self.adj[my_base]:
            if owners[nb] == opp:
                un = unit_pk[nb]
                if un > 0:
                    en_near += (un & 1023) + ((un >> 10) & 1023) + (un >> 20)
        can_spawn = 4 if my_ae >= 12 else (my_ae // 3)
        if en_near > base_def + can_spawn:
            pos_score -= 130.0 * (en_near - base_def - can_spawn)
        elif en_near > base_def:
            pos_score -= 18.0 * (en_near - base_def)
        elif en_near > 0 and base_def == en_near:
            pos_score -= 12.0

        ebp = unit_pk[en_base]
        en_base_def = (ebp & 1023) + ((ebp >> 10) & 1023) + (ebp >> 20) if ebp > 0 else 0
        my_near_eb = 0
        for nb in self.adj[en_base]:
            if owners[nb] == me:
                un = unit_pk[nb]
                if un > 0:
                    my_near_eb += (un & 1023) + ((un >> 10) & 1023) + (un >> 20)
        en_can_spawn = 4 if en_ae >= 12 else (en_ae // 3)
        if my_near_eb > en_base_def + en_can_spawn + 1:
            pos_score += 24.0

        rem = MAX_TURNS - next_turn
        if rem <= 0:
            u_raw = (m0 + m1 + m2) - (e0 + e1 + e2)
            return (my_vp - en_vp) + 4.0 * own_diff + 1.5 * u_raw + 0.2 * (my_ae - en_ae)

        en_sum = e0 + e1 + e2
        rps_bonus = (m0 * (e1 - e2) + m1 * (e2 - e0) + m2 * (e0 - e1)) * (0.25 / en_sum) if en_sum > 0 else 0.0
        horizon_w = (float(rem) if rem < 5 else 5.0) * 0.55
        return (
            (my_vp - en_vp)
            + 4.0 * own_diff
            + comb_diff
            + 0.35 * (my_ae - en_ae)
            + horizon_w * val_diff
            + pos_score
            + rps_bonus
        )

    def _greedy_followup(self, owners: list[int], unit_pk: list[int], sup_m: int, p: int, aether: int) -> dict[str, Any]:
        opp = 1 - p
        my_base = 0 if p == 0 else 11
        en_base = 11 - my_base
        adj = self.adj
        d_eb = self.dist[en_base]
        recruits = []
        moves = []
        rem_ae = aether

        if owners[my_base] == p:
            tb = 0
            for nb in adj[my_base]:
                if owners[nb] == opp:
                    un = unit_pk[nb]
                    if un > 0:
                        tb += (un & 1023) + ((un >> 10) & 1023) + (un >> 20)
            bu = unit_pk[my_base]
            btot = (bu & 1023) + ((bu >> 10) & 1023) + (bu >> 20) if bu > 0 else 0
            if tb > btot:
                can = min(4, rem_ae // 3)
                if can > 0:
                    recruits.append({"node": my_base, "units": [can // 3, can // 3, can - 2 * (can // 3)]})
                    rem_ae -= can * 3
        m = sup_m
        while m and rem_ae >= 3:
            lsb = m & -m
            m ^= lsb
            nid = lsb.bit_length() - 1
            if nid == my_base:
                continue
            can = min(2, rem_ae // 3)
            if can > 0:
                recruits.append({"node": nid, "units": [can // 2, can - (can // 2), 0]})
                rem_ae -= can * 3
        if rem_ae >= 3 and owners[my_base] == p and ((sup_m >> my_base) & 1) and (not recruits or recruits[0]["node"] != my_base):
            can = min(4, rem_ae // 3)
            recruits.append({"node": my_base, "units": [can // 3, can // 3, can - 2 * (can // 3)]})

        incomes = self.incomes
        for i in range(NUM_NODES):
            if owners[i] != p:
                continue
            pk = unit_pk[i]
            if pk == 0:
                continue
            m0, m1, m2 = pk & 1023, (pk >> 10) & 1023, pk >> 20
            mt = m0 + m1 + m2
            best_t = -1
            best_sc = -1e9
            for nb in adj[i]:
                if owners[nb] == p:
                    continue
                eu = unit_pk[nb]
                es = (eu & 1023) + ((eu >> 10) & 1023) + (eu >> 20) if eu > 0 else 0
                if mt > es + (2 if (owners[nb] == opp and nb == en_base) else 0):
                    sc = incomes[nb] * 4.0 + (90.0 if nb == en_base else 0.0) - es * 3.0
                    if sc > best_sc:
                        best_sc = sc
                        best_t = nb
            if best_t >= 0:
                moves.append({"from": i, "to": best_t, "units": [m0, m1, m2]})
            else:
                di = d_eb[i]
                for nb in adj[i]:
                    if owners[nb] == p and d_eb[nb] < di:
                        moves.append({"from": i, "to": nb, "units": [m0, m1, m2]})
                        break
        return {"moves": moves, "recruits": recruits, "scan": None}

    def _choose_scan(self, obs: dict[str, Any], rem_aether: int) -> int | None:
        if rem_aether < SCAN_COST:
            return None
        turn = int(obs["turn"])
        if turn >= MAX_TURNS - 1:
            return None
        if (rem_aether % 3) < 2 and rem_aether < 12:
            return None
        nodes = obs["nodes"]
        en_base = int(obs["enemy_base"])
        d_eb = self.dist[en_base]
        best_nid = None
        best_sc = -1e9
        for nid in range(NUM_NODES):
            n = nodes[nid]
            info = 0.0
            if not n["visible"]:
                info += 2.0 + (turn - self.last_seen[nid]) * 0.35 + (1.0 if nid == en_base else 0.0)
            for nb in self.adj[nid]:
                if not nodes[nb]["visible"]:
                    info += 1.4 + (turn - self.last_seen[nb]) * 0.25 + (1.5 if nb == en_base else 0.0)
            if info <= 0.5:
                continue
            sc = info - d_eb[nid] * 0.25 - (2.0 if nid == self.last_scan else 0.0)
            if sc > best_sc:
                best_sc = sc
                best_nid = nid
        return best_nid

    def choose_action(self, obs: dict[str, Any], budget: dict[str, Any]) -> dict[str, Any]:
        self._ccache.clear()
        self._update_beliefs(obs)
        me = int(obs["player"])
        opp = 1 - me
        turn = int(obs["turn"])
        my_aeth = int(obs["my_aether"])
        en_aeth = int(round(self.opp_aether_est))

        owners = self.bel_owner
        unit_pk = self.bel_pk
        own_m0 = own_m1 = 0
        for i in range(NUM_NODES):
            if owners[i] == 0:
                own_m0 |= 1 << i
            elif owners[i] == 1:
                own_m1 |= 1 << i
        cur_sup0 = _sup_bits(own_m0, 1, self.adj_mask)
        cur_sup1 = _sup_bits(own_m1, 2048, self.adj_mask)
        my_own_m, en_own_m = (own_m0, own_m1) if me == 0 else (own_m1, own_m0)
        my_sup, en_sup = (cur_sup0, cur_sup1) if me == 0 else (cur_sup1, cur_sup0)

        vp0_0 = float(obs["my_vp"]) if me == 0 else float(obs["enemy_vp"])
        vp0_1 = float(obs["enemy_vp"]) if me == 0 else float(obs["my_vp"])

        my_cands = self._generate_candidates(turn, owners, unit_pk, my_own_m, en_own_m, my_sup, en_sup, me, my_aeth, is_opp=False)
        opp_cands = self._generate_candidates(turn, owners, unit_pk, en_own_m, my_own_m, en_sup, my_sup, opp, en_aeth, is_opp=True)

        unique_my = []
        seen_sig = set()
        for c in my_cands:
            sig = (tuple((m["from"], m["to"], tuple(m["units"])) for m in c["moves"]),
                   tuple((r["node"], tuple(r["units"])) for r in c["recruits"]))
            if sig not in seen_sig:
                seen_sig.add(sig)
                unique_my.append(c)

        unique_opp = []
        seen_opp = set()
        for c in opp_cands:
            sig = (tuple((m["from"], m["to"], tuple(m["units"])) for m in c["moves"]),
                   tuple((r["node"], tuple(r["units"])) for r in c["recruits"]))
            if sig not in seen_opp:
                seen_opp.add(sig)
                unique_opp.append(c)

        prep_my = [self._prep_cand(owners, unit_pk, my_sup, my_aeth, me, c) for c in unique_my]
        prep_opp = [self._prep_cand(owners, unit_pk, en_sup, en_aeth, opp, c) for c in unique_opp]

        K = len(unique_my)
        M = len(unique_opp)
        payoff = [[0.0] * M for _ in range(K)]
        states = [[None] * M for _ in range(K)]
        for i in range(K):
            pm = prep_my[i]
            for j in range(M):
                po = prep_opp[j]
                p0, p1 = (pm, po) if me == 0 else (po, pm)
                st = self._sim_pair(owners, unit_pk, own_m0, own_m1, cur_sup0, cur_sup1, vp0_0, vp0_1, p0, p1)
                states[i][j] = st
                payoff[i][j] = self._eval_state(st[0], st[1], st[2], st[3], st[4], st[5], st[6], st[7], me, turn + 1)

        opp_threat = [0.0] * M
        for j in range(M):
            avg_me = sum(payoff[i][j] for i in range(K)) / K
            opp_threat[j] = -avg_me * 0.15 + (0.6 * self.opp_aggro if j >= 2 else 0.3 * (1.0 - self.opp_aggro))
        mx_o = max(opp_threat)
        w_opp = [2.718281828 ** max(-10.0, min(10.0, x - mx_o)) for x in opp_threat]
        sum_wo = sum(w_opp) or 1.0
        p_opp = [x / sum_wo for x in w_opp]

        scores1 = []
        for i in range(K):
            exp_v = sum(p_opp[j] * payoff[i][j] for j in range(M))
            worst_v = min(payoff[i])
            scores1.append((0.55 * exp_v + 0.45 * worst_v, i))
        scores1.sort(reverse=True)

        if K >= 2 and turn < MAX_TURNS - 1:
            top_my = [scores1[0][1], scores1[1][1]]
            top_opp_idx = sorted(range(M), key=p_opp.__getitem__, reverse=True)[:min(2, M)]
            for i in top_my:
                for j in top_opp_idx:
                    v1 = payoff[i][j]
                    if -50000.0 < v1 < 50000.0:
                        no, nu, na0, na1, nvp0, nvp1, ns0, ns1, nm0, nm1 = states[i][j]
                        my_ns, en_ns = (ns0, ns1) if me == 0 else (ns1, ns0)
                        my_na, en_na = (na0, na1) if me == 0 else (na1, na0)
                        fn_my = self._greedy_followup(no, nu, my_ns, me, my_na)
                        fn_op = self._greedy_followup(no, nu, en_ns, opp, en_na)
                        pm2 = self._prep_cand(no, nu, my_ns, my_na, me, fn_my)
                        po2 = self._prep_cand(no, nu, en_ns, en_na, opp, fn_op)
                        p0_2, p1_2 = (pm2, po2) if me == 0 else (po2, pm2)
                        st2 = self._sim_pair(no, nu, nm0, nm1, ns0, ns1, nvp0, nvp1, p0_2, p1_2)
                        v2 = self._eval_state(st2[0], st2[1], st2[2], st2[3], st2[4], st2[5], st2[6], st2[7], me, turn + 2)
                        payoff[i][j] = 0.55 * v1 + 0.45 * v2

        best_i = scores1[0][1]
        best_val = -1e18
        cand_pool = [scores1[0][1], scores1[1][1]] if K >= 2 else [0]
        for i in cand_pool:
            exp_v = sum(p_opp[j] * payoff[i][j] for j in range(M))
            worst_v = min(payoff[i])
            robust_v = 0.55 * exp_v + 0.45 * worst_v
            if robust_v > best_val:
                best_val = robust_v
                best_i = i

        chosen = unique_my[best_i]
        scan_nid = self._choose_scan(obs, chosen["_rem_aether"])
        self.last_scan = scan_nid
        return {
            "moves": chosen["moves"],
            "recruits": chosen["recruits"],
            "scan": scan_nid,
        }
