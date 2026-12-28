"""APEX-P1: Aether Front — Bayesian Fog-of-War Belief + Precompiled Simultaneous Nash & 2-Ply Tactical Bot."""
import math

def _combat(a0, a1, a2, b0, b1, b2, kind, def_side):
    """Exact bit-identical combat resolver matching arena_sim.resolve_combat_pair with minimal AST ops.
    kind: 0=base, 1=extractor, 2=relay, 3=choke, 4=road. def_side: 0, 1, or -1 (None).
    Returns (winner, s0, s1, s2).
    """
    ta = a0 + a1 + a2
    tb = b0 + b1 + b2
    if ta <= 0:
        if tb <= 0:
            return -1, 0, 0, 0
        return 1, b0, b1, b2
    if tb <= 0:
        return 0, a0, a1, a2
    inv_b = 1.0 / tb
    pb0 = b0 * inv_b
    pb1 = b1 * inv_b
    pb2 = b2 * inv_b
    eff_a = 0.0
    if a0 > 0:
        m0 = pb0 + 1.55 * pb1 + 0.65 * pb2
        if def_side != 0 and kind == 1:
            m0 += 0.12
        eff_a += a0 * m0
    if a1 > 0:
        m1 = 0.65 * pb0 + pb1 + 1.55 * pb2
        if def_side != 0 and (kind == 2 or kind == 3):
            m1 += 0.12
        eff_a += a1 * m1
    if a2 > 0:
        m2 = 1.55 * pb0 + 0.65 * pb1 + pb2
        if def_side == 0 and (kind == 0 or kind == 3):
            m2 += 0.15
        eff_a += a2 * m2
    inv_a = 1.0 / ta
    pa0 = a0 * inv_a
    pa1 = a1 * inv_a
    pa2 = a2 * inv_a
    eff_b = 0.0
    if b0 > 0:
        n0 = pa0 + 1.55 * pa1 + 0.65 * pa2
        if def_side != 1 and kind == 1:
            n0 += 0.12
        eff_b += b0 * n0
    if b1 > 0:
        n1 = 0.65 * pa0 + pa1 + 1.55 * pa2
        if def_side != 1 and (kind == 2 or kind == 3):
            n1 += 0.12
        eff_b += b1 * n1
    if b2 > 0:
        n2 = 1.55 * pa0 + 0.65 * pa1 + pa2
        if def_side == 1 and (kind == 0 or kind == 3):
            n2 += 0.15
        eff_b += b2 * n2
    eff_a = round(eff_a, 6)
    eff_b = round(eff_b, 6)
    diff = eff_a - eff_b
    if -1e-9 <= diff <= 1e-9:
        if def_side == 0:
            w, w0, w1, w2, tot_w, lp, wp = 0, a0, a1, a2, ta, eff_b, eff_a
        elif def_side == 1:
            w, w0, w1, w2, tot_w, lp, wp = 1, b0, b1, b2, tb, eff_a, eff_b
        else:
            return -1, 0, 0, 0
    elif diff > 0.0:
        w, w0, w1, w2, tot_w, lp, wp = 0, a0, a1, a2, ta, eff_b, eff_a
    else:
        w, w0, w1, w2, tot_w, lp, wp = 1, b0, b1, b2, tb, eff_a, eff_b
    wp_safe = wp if wp > 1e-9 else 1e-9
    ratio = lp / wp_safe
    if ratio < 0.0:
        ratio = 0.0
    elif ratio > 1.0:
        ratio = 1.0
    surv = 1.0 - (ratio ** 1.35)
    if surv < 0.15:
        surv = 0.15
    tn = int(round(tot_w * surv))
    if tn < 1:
        tn = 1
    elif tn > tot_w:
        tn = tot_w
    scale = tn / float(tot_w)
    r0 = w0 * scale
    r1 = w1 * scale
    r2 = w2 * scale
    o0 = int(math.floor(r0))
    o1 = int(math.floor(r1))
    o2 = int(math.floor(r2))
    rem = tn - (o0 + o1 + o2)
    if rem > 0:
        # Exact tie-break priority matching arena_sim: (-frac, -win_u, B(2) > V(0) > S(1))
        k0 = (r0 - o0, w0, -1)
        k1 = (r1 - o1, w1, -2)
        k2 = (r2 - o2, w2, 0)
        # Sort 3 indices (0, 1, 2) descending by key using 3 comparisons
        i0, key0 = 0, k0
        i1, key1 = 1, k1
        i2, key2 = 2, k2
        if key1 > key0:
            i0, i1, key0, key1 = i1, i0, key1, key0
        if key2 > key1:
            i1, i2, key1, key2 = i2, i1, key2, key1
            if key1 > key0:
                i0, i1, key0, key1 = i1, i0, key1, key0
        for idx in (i0, i1, i2):
            if rem <= 0:
                break
            if idx == 0 and o0 < w0:
                o0 += 1
                rem -= 1
            elif idx == 1 and o1 < w1:
                o1 += 1
                rem -= 1
            elif idx == 2 and o2 < w2:
                o2 += 1
                rem -= 1
    return w, o0, o1, o2

def _eff_power_vs(a0, a1, a2, b0, b1, b2, kind, a_is_def):
    """Fast combat power ratio eff_a / max(0.5, eff_b) for candidate filtering."""
    ta = a0 + a1 + a2
    tb = b0 + b1 + b2
    if tb <= 0:
        return 99.0 if ta > 0 else 1.0
    if ta <= 0:
        return 0.0
    ib = 1.0 / tb
    pb0, pb1, pb2 = b0 * ib, b1 * ib, b2 * ib
    m0 = pb0 + 1.55 * pb1 + 0.65 * pb2 + (0.12 if (not a_is_def and kind == 1) else 0.0)
    m1 = 0.65 * pb0 + pb1 + 1.55 * pb2 + (0.12 if (not a_is_def and (kind == 2 or kind == 3)) else 0.0)
    m2 = 1.55 * pb0 + 0.65 * pb1 + pb2 + (0.15 if (a_is_def and (kind == 0 or kind == 3)) else 0.0)
    ea = a0 * m0 + a1 * m1 + a2 * m2
    ia = 1.0 / ta
    pa0, pa1, pa2 = a0 * ia, a1 * ia, a2 * ia
    b_def = not a_is_def and kind != 4
    n0 = pa0 + 1.55 * pa1 + 0.65 * pa2
    n1 = 0.65 * pa0 + pa1 + 1.55 * pa2
    n2 = 1.55 * pa0 + 0.65 * pa1 + pa2 + (0.15 if (b_def and (kind == 0 or kind == 3)) else 0.0)
    eb = b0 * n0 + b1 * n1 + b2 * n2
    return ea / (eb if eb > 0.25 else 0.25)

def _best_counter_type(e0, e1, e2, kind, for_defense):
    """Pick ideal unit type 0(V), 1(S), or 2(B) against enemy composition (e0,e1,e2) and terrain."""
    te = e0 + e1 + e2
    if te <= 0:
        if for_defense and (kind == 0 or kind == 3):
            return 2
        if kind == 1:
            return 0
        if kind == 2 or kind == 3:
            return 1
        return 0
    ie = 1.0 / te
    p0, p1, p2 = e0 * ie, e1 * ie, e2 * ie
    sv = p0 + 1.55 * p1 + 0.65 * p2 + (0.12 if (not for_defense and kind == 1) else 0.0)
    ss = 0.65 * p0 + p1 + 1.55 * p2 + (0.12 if (not for_defense and (kind == 2 or kind == 3)) else 0.0)
    sb = 1.55 * p0 + 0.65 * p1 + p2 + (0.15 if (for_defense and (kind == 0 or kind == 3)) else 0.0)
    if sb >= sv and sb >= ss:
        return 2
    if sv >= ss:
        return 0
    return 1

def _supplied_mask_fast(own_mask, base_bit, adj_mask):
    if not (own_mask & base_bit):
        return 0
    sup = base_bit
    front = base_bit
    while front:
        lsb = front & -front
        front ^= lsb
        nxt = adj_mask[lsb.bit_length() - 1] & own_mask & ~sup
        if nxt:
            sup |= nxt
            front |= nxt
    return sup

def _supplied_mask(owners, p, adj_mask):
    om = 0
    for i in range(12):
        if owners[i] == p:
            om |= (1 << i)
    return _supplied_mask_fast(om, 1 if p == 0 else 2048, adj_mask)

class Bot:
    def __init__(self):
        self._inited = False
        self._real_player = -1
        self.player = -1
        self.adj = ()
        self.adj_mask = ()
        self.kinds = ()
        self.incomes = ()
        self.vpg_sup = ()
        self.vpg_unsup = ()
        self.dist = ()
        # Persistent fog-of-war belief state
        self.bel_owner = [-1] * 12
        self.bel_u0 = [0] * 12
        self.bel_u1 = [0] * 12
        self.bel_u2 = [0] * 12
        self.init_neut = [[1, 1, 1] for _ in range(12)]
        self.known_neut = [False] * 12
        self.enemy_aether = 12
        self.prev_enemy_vp = 0.0
        self.enemy_tot_units_est = 6
        self.opp_type_hist = [2.0, 2.0, 2.0]
        self.opp_aggr = 0.5
    def _init_match(self, obs):
        self.player = int(obs["player"])
        adj_raw = obs["map"]["adj"]
        self.adj = tuple(tuple(int(x) for x in nb) for nb in adj_raw)
        am = []
        for nb in self.adj:
            m = 0
            for x in nb:
                m |= (1 << x)
            am.append(m)
        self.adj_mask = tuple(am)
        k_map = {"base": 0, "extractor": 1, "relay": 2, "choke": 3}
        kinds = []
        incs = []
        vs = []
        vu = []
        for n in obs["nodes"]:
            kd = k_map.get(n["kind"], 3)
            inc = int(n["income"])
            kinds.append(kd)
            incs.append(inc)
            b_sup = 2.0 if kd == 1 else (1.0 if (kd == 2 or (kd == 3 and inc >= 2)) else 0.0)
            b_uns = 1.0 if (kd == 1 or kd == 2 or (kd == 3 and inc >= 2)) else 0.0
            vs.append(1.0 + b_sup)
            vu.append(1.0 + b_uns)
        self.kinds = tuple(kinds)
        self.incomes = tuple(incs)
        self.vpg_sup = tuple(vs)
        self.vpg_unsup = tuple(vu)
        # All-pairs BFS shortest path distance (12x12)
        dmat = []
        for s in range(12):
            row = [99] * 12
            row[s] = 0
            q = [s]
            qi = 0
            while qi < len(q):
                c = q[qi]
                qi += 1
                nd = row[c] + 1
                for nb in self.adj[c]:
                    if nd < row[nb]:
                        row[nb] = nd
                        q.append(nb)
            dmat.append(tuple(row))
        self.dist = tuple(dmat)
        # Default symmetric priors before Turn-0 mirror observation
        self.bel_owner = [-1] * 12
        self.bel_owner[0] = 0
        self.bel_owner[11] = 1
        self.init_neut = [[0, 0, 0] for _ in range(12)]
        self.known_neut = [False] * 12
        for i in range(12):
            kd = self.kinds[i]
            if kd == 0:
                self.init_neut[i] = [2, 2, 2]
                self.known_neut[i] = True
            elif i == 4 or i == 7:
                self.init_neut[i] = [1, 1, 1]
            elif i == 5 or i == 6:
                self.init_neut[i] = [1, 1, 1]
            else:
                self.init_neut[i] = [1, 0, 1]
        self.bel_u0 = [u[0] for u in self.init_neut]
        self.bel_u1 = [u[1] for u in self.init_neut]
        self.bel_u2 = [u[2] for u in self.init_neut]
        self.enemy_aether = 12
        self.prev_enemy_vp = 0.0
        self.enemy_tot_units_est = 6
        self.opp_type_hist = [2.0, 2.0, 2.0]
        self.opp_aggr = 0.5
        self._inited = True
    def _update_belief(self, obs):
        p = self.player
        opp = 1 - p
        ebase = 11 if p == 0 else 0
        turn = int(obs["turn"])
        nodes = obs["nodes"]
        # 1) Exploit exact mirror symmetry (i <-> 11-i) whenever any neutral garrison is observed!
        for i in range(12):
            nd = nodes[i]
            if nd["visible"] and nd["owner"] == -1 and nd["neutral_units"] is not None:
                nu = nd["neutral_units"]
                if not self.known_neut[i]:
                    self.init_neut[i] = [int(nu[0]), int(nu[1]), int(nu[2])]
                    self.known_neut[i] = True
                    mir = 11 - i
                    if not self.known_neut[mir]:
                        self.init_neut[mir] = [int(nu[0]), int(nu[1]), int(nu[2])]
                        self.known_neut[mir] = True
                        if self.bel_owner[mir] == -1:
                            self.bel_u0[mir] = int(nu[0])
                            self.bel_u1[mir] = int(nu[1])
                            self.bel_u2[mir] = int(nu[2])
        # 2) Incorporate combat logs from last turn (exact casualties + opponent unit preference!)
        enemy_losses = 0
        aggr_hits = 0
        for c in obs.get("last_combats") or ():
            eb = c["enemy_before"]
            mb = c["my_before"]
            e_sum = int(eb[0]) + int(eb[1]) + int(eb[2])
            if e_sum > 0:
                self.opp_type_hist[0] += eb[0]
                self.opp_type_hist[1] += eb[1]
                self.opp_type_hist[2] += eb[2]
                cn = int(c["node"])
                if self.dist[ebase][cn] >= 2:
                    aggr_hits += 1
                if c["winner"] == p or c["winner"] == -1:
                    enemy_losses += e_sum
                else:
                    kd = 4 if c["kind"] == "intercept" else self.kinds[cn]
                    _, s0, s1, s2 = _combat(eb[0], eb[1], eb[2], mb[0], mb[1], mb[2], kd, -1)
                    lost = e_sum - (s0 + s1 + s2)
                    if lost > 0:
                        enemy_losses += lost
        if turn > 0:
            self.opp_aggr = 0.78 * self.opp_aggr + 0.22 * (1.0 if aggr_hits > 0 else 0.25)
        # 3) Update exact visible nodes
        vis_mask = 0
        vis_enemy_units = 0
        for i in range(12):
            nd = nodes[i]
            if nd["visible"]:
                vis_mask |= (1 << i)
                ow = int(nd["owner"])
                self.bel_owner[i] = ow
                if ow == p:
                    mu = nd["my_units"]
                    self.bel_u0[i], self.bel_u1[i], self.bel_u2[i] = int(mu[0]), int(mu[1]), int(mu[2])
                elif ow == opp:
                    eu = nd["enemy_units"]
                    self.bel_u0[i], self.bel_u1[i], self.bel_u2[i] = int(eu[0]), int(eu[1]), int(eu[2])
                    vis_enemy_units += int(eu[0]) + int(eu[1]) + int(eu[2])
                    self.opp_type_hist[0] += 0.25 * eu[0]
                    self.opp_type_hist[1] += 0.25 * eu[1]
                    self.opp_type_hist[2] += 0.25 * eu[2]
                else:
                    nu = nd["neutral_units"] or (0, 0, 0)
                    self.bel_u0[i], self.bel_u1[i], self.bel_u2[i] = int(nu[0]), int(nu[1]), int(nu[2])
            else:
                if i == ebase:
                    self.bel_owner[i] = opp
                elif self.bel_owner[i] == p:
                    # We always see our own nodes; if invisible, we lost it!
                    self.bel_owner[i] = opp
        # 4) Reconcile fogged enemy ownership using exact public delta(enemy_vp)!
        cur_evp = float(obs["enemy_vp"])
        if turn > 0:
            dvp = round(cur_evp - self.prev_enemy_vp, 2)
            sup_e = _supplied_mask(self.bel_owner, opp, self.adj_mask)
            est_vp = 0.0
            for i in range(12):
                if self.bel_owner[i] == opp:
                    est_vp += self.vpg_sup[i] if (sup_e & (1 << i)) else self.vpg_unsup[i]
            # Promote fogged neutral nodes nearest enemy base to enemy-owned if dvp > est_vp
            if dvp > est_vp + 0.4:
                fog_cands = []
                for i in range(12):
                    if not (vis_mask & (1 << i)) and self.bel_owner[i] == -1:
                        # Prefer low-garrison close nodes (10, 9, 8 then 6, 5, 7, 4)
                        g_sz = self.init_neut[i][0] + self.init_neut[i][1] + self.init_neut[i][2]
                        fog_cands.append((self.dist[ebase][i], g_sz, -self.vpg_sup[i], i))
                fog_cands.sort()
                for _, g_sz, _, cid in fog_cands:
                    if est_vp + 0.4 >= dvp:
                        break
                    self.bel_owner[cid] = opp
                    # Subtract approximate neutral clearing attrition (~0 or 1 unit)
                    if g_sz >= 3:
                        enemy_losses += 1
                    sup_e = _supplied_mask(self.bel_owner, opp, self.adj_mask)
                    est_vp = 0.0
                    for j in range(12):
                        if self.bel_owner[j] == opp:
                            est_vp += self.vpg_sup[j] if (sup_e & (1 << j)) else self.vpg_unsup[j]
            elif dvp + 0.6 < est_vp:
                # Demote farthest fogged enemy-believed non-base nodes back to neutral
                fog_en = []
                for i in range(12):
                    if i != ebase and not (vis_mask & (1 << i)) and self.bel_owner[i] == opp:
                        fog_en.append((-self.dist[ebase][i], i))
                fog_en.sort()
                for _, cid in fog_en:
                    if est_vp <= dvp + 0.5:
                        break
                    self.bel_owner[cid] = -1
                    nu = self.init_neut[cid]
                    self.bel_u0[cid], self.bel_u1[cid], self.bel_u2[cid] = nu[0], nu[1], nu[2]
                    sup_e = _supplied_mask(self.bel_owner, opp, self.adj_mask)
                    est_vp = 0.0
                    for j in range(12):
                        if self.bel_owner[j] == opp:
                            est_vp += self.vpg_sup[j] if (sup_e & (1 << j)) else self.vpg_unsup[j]
            # Update enemy total units & aether budget estimate!
            # Assume enemy spent most available aether last turn up to recruit caps
            sup_e = _supplied_mask(self.bel_owner, opp, self.adj_mask)
            e_inc = 0
            e_cap = 0
            for i in range(12):
                if self.bel_owner[i] == opp:
                    if sup_e & (1 << i):
                        e_inc += self.incomes[i]
                        e_cap += 4 if i == ebase else 2
                    else:
                        e_inc += self.incomes[i] // 2
            max_rec = self.enemy_aether // 3
            if max_rec > e_cap:
                max_rec = e_cap
            # Opponent typically recruits ~85-100% of affordable units
            est_spawn = max_rec
            self.enemy_tot_units_est = self.enemy_tot_units_est + est_spawn - enemy_losses
            if self.enemy_tot_units_est < vis_enemy_units:
                self.enemy_tot_units_est = vis_enemy_units
            self.enemy_aether = self.enemy_aether - 3 * est_spawn + e_inc
            if self.enemy_aether < 0:
                self.enemy_aether = 0
            elif self.enemy_aether > 45:
                self.enemy_aether = 45
        self.prev_enemy_vp = cur_evp
        # 5) Distribute unseen enemy units across fogged enemy-owned nodes proportionally to frontline threat!
        fog_enemy_nodes = []
        for i in range(12):
            if not (vis_mask & (1 << i)) and self.bel_owner[i] == opp:
                fog_enemy_nodes.append(i)
        unseen_u = self.enemy_tot_units_est - vis_enemy_units
        if unseen_u < len(fog_enemy_nodes):
            unseen_u = len(fog_enemy_nodes)
        if fog_enemy_nodes:
            th0, th1, th2 = self.opp_type_hist[0], self.opp_type_hist[1], self.opp_type_hist[2]
            th_s = th0 + th1 + th2
            p0, p1, p2 = th0 / th_s, th1 / th_s, th2 / th_s
            weights = []
            w_sum = 0.0
            my_base = 0 if p == 0 else 11
            for nid in fog_enemy_nodes:
                # Frontline nodes closer to us or enemy base get higher unit density
                front_bonus = 1.0
                for nb in self.adj[nid]:
                    if self.bel_owner[nb] != opp:
                        front_bonus = 2.4
                        break
                wt = front_bonus * (1.6 if nid == ebase else (1.35 if self.kinds[nid] == 1 else 1.0))
                if self.dist[my_base][nid] <= 2:
                    wt += 1.2
                weights.append(wt)
                w_sum += wt
            rem_u = unseen_u
            for idx_f, nid in enumerate(fog_enemy_nodes):
                if idx_f == len(fog_enemy_nodes) - 1:
                    cnt = rem_u if rem_u >= 0 else 0
                else:
                    cnt = int(round(unseen_u * (weights[idx_f] / w_sum)))
                    if cnt > rem_u:
                        cnt = rem_u
                rem_u -= cnt
                c0 = int(round(cnt * p0))
                c1 = int(round(cnt * p1))
                if c0 + c1 > cnt:
                    c1 = cnt - c0
                c2 = cnt - c0 - c1
                self.bel_u0[nid], self.bel_u1[nid], self.bel_u2[nid] = c0, c1, c2
    def _compile_action(self, side, owners, u0, u1, u2, aether, sup_mask, act):
        """Pre-apply one player's scan, recruits, and moves into fast arrays for O(1) matrix pairing."""
        rem_a = aether
        sc = act[0]
        if sc is not None and 0 <= sc < 12 and rem_a >= 2:
            rem_a -= 2
        st0 = [0] * 12
        st1 = [0] * 12
        st2 = [0] * 12
        for i in range(12):
            if owners[i] == side:
                st0[i] = u0[i]
                st1[i] = u1[i]
                st2[i] = u2[i]
        sp0 = [0] * 12
        sp1 = [0] * 12
        sp2 = [0] * 12
        base_id = 0 if side == 0 else 11
        rec_used = [0] * 12
        for nid, r0, r1, r2 in act[1]:
            if not (sup_mask & (1 << nid)):
                continue
            cap = 4 if nid == base_id else 2
            for ti, rc in ((0, r0), (1, r1), (2, r2)):
                if rc > 0:
                    avail = cap - rec_used[nid]
                    aff = rem_a // 3
                    take = rc if rc < avail else avail
                    if aff < take:
                        take = aff
                    if take > 0:
                        if ti == 0:
                            sp0[nid] += take
                        elif ti == 1:
                            sp1[nid] += take
                        else:
                            sp2[nid] += take
                        rec_used[nid] += take
                        rem_a -= 3 * take
        emoves = {}
        for src, dst, m0, m1, m2 in act[2]:
            t0 = m0 if m0 < st0[src] else st0[src]
            t1 = m1 if m1 < st1[src] else st1[src]
            t2 = m2 if m2 < st2[src] else st2[src]
            if t0 < 0:
                t0 = 0
            if t1 < 0:
                t1 = 0
            if t2 < 0:
                t2 = 0
            if t0 + t1 + t2 > 0:
                st0[src] -= t0
                st1[src] -= t1
                st2[src] -= t2
                ek = (src, dst)
                prev = emoves.get(ek)
                if prev is None:
                    emoves[ek] = (t0, t1, t2)
                else:
                    emoves[ek] = (prev[0] + t0, prev[1] + t1, prev[2] + t2)
        # Stay + spawn base force on each node before edge arrivals
        bf0 = [st0[i] + sp0[i] for i in range(12)]
        bf1 = [st1[i] + sp1[i] for i in range(12)]
        bf2 = [st2[i] + sp2[i] for i in range(12)]
        return (rem_a, bf0, bf1, bf2, emoves, sc)
    def _sim_compiled_pair(self, turn, owners, nu0, nu1, nu2, vp0, vp1, c0, c1):
        """Resolve simultaneous turn from precompiled player-0 (c0) and player-1 (c1) actions."""
        aeth0, bf0_0, bf0_1, bf0_2, em0, _ = c0
        aeth1, bf1_0, bf1_1, bf1_2, em1, _ = c1
        f0_0 = list(bf0_0)
        f0_1 = list(bf0_1)
        f0_2 = list(bf0_2)
        f1_0 = list(bf1_0)
        f1_1 = list(bf1_1)
        f1_2 = list(bf1_2)
        for ek, mv0 in em0.items():
            u, v = ek
            rev = (v, u)
            if rev in em1:
                mv1 = em1[rev]
                w, s0, s1, s2 = _combat(mv0[0], mv0[1], mv0[2], mv1[0], mv1[1], mv1[2], 4, -1)
                if w == 0:
                    f0_0[v] += s0
                    f0_1[v] += s1
                    f0_2[v] += s2
                elif w == 1:
                    f1_0[u] += s0
                    f1_1[u] += s1
                    f1_2[u] += s2
            else:
                f0_0[v] += mv0[0]
                f0_1[v] += mv0[1]
                f0_2[v] += mv0[2]
        for ek, mv1 in em1.items():
            u, v = ek
            if (v, u) not in em0:
                f1_0[v] += mv1[0]
                f1_1[v] += mv1[1]
                f1_2[v] += mv1[2]
        out0 = [0] * 12
        out1 = [0] * 12
        out2 = [0] * 12
        new_own = [-1] * 12
        om0 = 0
        om1 = 0
        kinds = self.kinds
        for i in range(12):
            old_o = owners[i]
            a0, a1, a2 = f0_0[i], f0_1[i], f0_2[i]
            b0, b1, b2 = f1_0[i], f1_1[i], f1_2[i]
            ta = a0 + a1 + a2
            tb = b0 + b1 + b2
            if ta > 0 and tb > 0:
                kd = kinds[i]
                ds = 0 if old_o == 0 else (1 if old_o == 1 else -1)
                w, s0, s1, s2 = _combat(a0, a1, a2, b0, b1, b2, kd, ds)
                if w == -1:
                    if old_o == -1:
                        nt = nu0[i] + nu1[i] + nu2[i]
                        if nt > 0:
                            out0[i], out1[i], out2[i] = nu0[i], nu1[i], nu2[i]
                    else:
                        new_own[i] = old_o
                        if old_o == 0:
                            om0 |= (1 << i)
                        else:
                            om1 |= (1 << i)
                elif old_o == -1 and (nu0[i] + nu1[i] + nu2[i]) > 0:
                    w2, z0, z1, z2 = _combat(s0, s1, s2, nu0[i], nu1[i], nu2[i], kd, 1)
                    if w2 == 0:
                        new_own[i] = w
                        if w == 0:
                            om0 |= (1 << i)
                        else:
                            om1 |= (1 << i)
                    out0[i], out1[i], out2[i] = z0, z1, z2
                else:
                    new_own[i] = w
                    if w == 0:
                        om0 |= (1 << i)
                    else:
                        om1 |= (1 << i)
                    out0[i], out1[i], out2[i] = s0, s1, s2
            elif ta > 0:
                if old_o == -1 and (nu0[i] + nu1[i] + nu2[i]) > 0:
                    w2, z0, z1, z2 = _combat(a0, a1, a2, nu0[i], nu1[i], nu2[i], kinds[i], 1)
                    if w2 == 0:
                        new_own[i] = 0
                        om0 |= (1 << i)
                    out0[i], out1[i], out2[i] = z0, z1, z2
                else:
                    new_own[i] = 0
                    om0 |= (1 << i)
                    out0[i], out1[i], out2[i] = a0, a1, a2
            elif tb > 0:
                if old_o == -1 and (nu0[i] + nu1[i] + nu2[i]) > 0:
                    w2, z0, z1, z2 = _combat(b0, b1, b2, nu0[i], nu1[i], nu2[i], kinds[i], 1)
                    if w2 == 0:
                        new_own[i] = 1
                        om1 |= (1 << i)
                    out0[i], out1[i], out2[i] = z0, z1, z2
                else:
                    new_own[i] = 1
                    om1 |= (1 << i)
                    out0[i], out1[i], out2[i] = b0, b1, b2
            else:
                new_own[i] = old_o
                if old_o == 0:
                    om0 |= (1 << i)
                elif old_o == 1:
                    om1 |= (1 << i)
                else:
                    out0[i], out1[i], out2[i] = nu0[i], nu1[i], nu2[i]
        am = self.adj_mask
        sup0 = _supplied_mask_fast(om0, 1, am)
        sup1 = _supplied_mask_fast(om1, 2048, am)
        inc0 = 0
        inc1 = 0
        gvp0 = 0.0
        gvp1 = 0.0
        incs = self.incomes
        vs = self.vpg_sup
        vu = self.vpg_unsup
        for i in range(12):
            ow = new_own[i]
            if ow == 0:
                bit = 1 << i
                if sup0 & bit:
                    inc0 += incs[i]
                    gvp0 += vs[i]
                else:
                    inc0 += incs[i] // 2
                    gvp0 += vu[i]
            elif ow == 1:
                bit = 1 << i
                if sup1 & bit:
                    inc1 += incs[i]
                    gvp1 += vs[i]
                else:
                    inc1 += incs[i] // 2
                    gvp1 += vu[i]
        na0 = aeth0 + inc0
        if na0 > 45:
            na0 = 45
        na1 = aeth1 + inc1
        if na1 > 45:
            na1 = 45
        nvp0 = vp0 + gvp0
        nvp1 = vp1 + gvp1
        return (turn + 1, new_own, out0, out1, out2, na0, na1, nvp0, nvp1, sup0, sup1, inc0 - inc1, gvp0 - gvp1)
    def _eval_state(self, st, scan_bonus):
        """Evaluate post-turn state from self.player's perspective."""
        nturn, own, u0, u1, u2, a0, a1, vp0, vp1, sup0, sup1, d_inc0, d_vpg0 = st
        p = self.player
        p0_kill = (own[11] == 0)
        p1_kill = (own[0] == 1)
        if p0_kill and not p1_kill:
            return 20000.0 + (24 - nturn) * 100.0 if p == 0 else -20000.0 - (24 - nturn) * 100.0
        if p1_kill and not p0_kill:
            return 20000.0 + (24 - nturn) * 100.0 if p == 1 else -20000.0 - (24 - nturn) * 100.0
        rem = 24 - nturn
        sign = 1.0 if p == 0 else -1.0
        # Exact terminal Turn-24 victory_score when rem == 0!
        own_diff0 = 0
        unit_diff0 = 0
        pos_score0 = 0.0
        relay_diff0 = 0
        p0_v, p0_s, p0_b = 0, 0, 0
        p1_v, p1_s, p1_b = 0, 0, 0
        dist = self.dist
        kinds = self.kinds
        for i in range(12):
            ow = own[i]
            tot = u0[i] + u1[i] + u2[i]
            if ow == 0:
                own_diff0 += 1
                unit_diff0 += tot
                p0_v += u0[i]
                p0_s += u1[i]
                p0_b += u2[i]
                if kinds[i] == 2:
                    relay_diff0 += 1
                # Reward forward-positioned supplied units closer to contested mid & enemy base (11)
                pos_score0 += tot * (4 - dist[i][11]) * 0.16
                if kinds[i] == 3 and u2[i] > 0:
                    pos_score0 += 0.25 * u2[i]
                if dist[i][11] == 1:
                    pos_score0 += 4.2
                elif dist[i][0] == 1:
                    pos_score0 += 4.2
            elif ow == 1:
                own_diff0 -= 1
                unit_diff0 -= tot
                p1_v += u0[i]
                p1_s += u1[i]
                p1_b += u2[i]
                if kinds[i] == 2:
                    relay_diff0 -= 1
                pos_score0 -= tot * (4 - dist[i][0]) * 0.16
                if kinds[i] == 3 and u2[i] > 0:
                    pos_score0 -= 0.25 * u2[i]
                if dist[i][0] == 1:
                    pos_score0 -= 4.2
                elif dist[i][11] == 1:
                    pos_score0 -= 4.2
        term_diff0 = (vp0 - vp1) + 4.0 * own_diff0 + 1.5 * unit_diff0 + 0.2 * (a0 - a1)
        if rem <= 0:
            return sign * term_diff0
        # Project future VP stream + future economic unit conversion + counter-triangle edge + base safety!
        horizon_vp = rem if rem < 7 else (7.0 + 0.45 * (rem - 7))
        horizon_inc = rem if rem < 5 else (5.0 + 0.30 * (rem - 5))
        # Each 3 Aether converts to 1 unit worth ~1.65 strategic value early/mid game
        aeth_mult = 0.36 if rem >= 6 else (0.20 + 0.03 * rem)
        # Army counter-triangle matchup bonus
        t0_all = p0_v + p0_s + p0_b
        t1_all = p1_v + p1_s + p1_b
        tri_diff0 = 0.0
        if t0_all > 0 and t1_all > 0:
            r0 = _eff_power_vs(p0_v, p0_s, p0_b, p1_v, p1_s, p1_b, 4, False)
            tri_diff0 = (r0 - 1.0) * min(t0_all, t1_all) * 0.45
        # Base threat check (1-hop enemy units vs our base garrison + next-turn base recruit capacity)
        b0_gar = (u0[0] + u1[0] + u2[0]) if own[0] == 0 else 0
        b0_rec = min(4, a0 // 3)
        b0_threat = 0
        for nb in self.adj[0]:
            if own[nb] == 1:
                b0_threat += u0[nb] + u1[nb] + u2[nb]
        safety0 = 0.0
        if b0_threat > 0:
            margin0 = (b0_gar + b0_rec) - b0_threat
            if margin0 < 0:
                safety0 -= 35.0 + (-margin0) * 18.0
            elif margin0 == 0:
                safety0 -= 8.0
        b1_gar = (u0[11] + u1[11] + u2[11]) if own[11] == 1 else 0
        b1_rec = min(4, a1 // 3)
        b1_threat = 0
        for nb in self.adj[11]:
            if own[nb] == 0:
                b1_threat += u0[nb] + u1[nb] + u2[nb]
        if b1_threat > 0:
            margin1 = (b1_gar + b1_rec) - b1_threat
            if margin1 < 0:
                safety0 += 35.0 + (-margin1) * 18.0
            elif margin1 == 0:
                safety0 += 8.0
        relay_w = 1.6 if rem >= 8 else (0.7 if rem >= 4 else 0.1)
        val0 = (
            (vp0 - vp1)
            + horizon_vp * d_vpg0
            + 4.0 * own_diff0
            + 1.65 * unit_diff0
            + aeth_mult * ((a0 - a1) + horizon_inc * d_inc0)
            + pos_score0
            + tri_diff0
            + safety0
            + relay_w * relay_diff0
        )
        return sign * val0 + scan_bonus
    def _plan_recruits(self, side, owners, u0, u1, u2, aether, sup_mask, focus_nodes, scan_node):
        """Allocate recruits onto forward supplied frontline/focus nodes + Home Base with counter-types."""
        opp = 1 - side
        base = 0 if side == 0 else 11
        ebase = 11 - base
        rem_a = aether
        if scan_node is not None and rem_a >= 2:
            rem_a -= 2
        budget_u = rem_a // 3
        if budget_u <= 0 or sup_mask == 0:
            return ()
        # Score supplied nodes for recruiting priority:
        # 1) Threatened base if 1-hop enemy > staying base garrison!
        # 2) Focus / threatened frontline supplied nodes closest to target/ebase!
        # 3) Home base for remaining capacity up to 4!
        rec_map = {}
        def add_rec(nid, ti, cnt):
            if cnt <= 0:
                return
            cur = rec_map.get(nid)
            if cur is None:
                cur = [0, 0, 0]
                rec_map[nid] = cur
            cur[ti] += cnt
        used_at = [0] * 12
        # Check emergency base defense need first
        e_near_base = [0, 0, 0]
        for nb in self.adj[base]:
            if owners[nb] == opp:
                e_near_base[0] += u0[nb]
                e_near_base[1] += u1[nb]
                e_near_base[2] += u2[nb]
        e_nb_tot = e_near_base[0] + e_near_base[1] + e_near_base[2]
        if e_nb_tot > 0 and (sup_mask & (1 << base)):
            my_b_tot = u0[base] + u1[base] + u2[base]
            need = (e_nb_tot + 1) - my_b_tot
            if need > 0:
                take = min(need, 4, budget_u)
                ct = _best_counter_type(e_near_base[0], e_near_base[1], e_near_base[2], 0, True)
                add_rec(base, ct, take)
                used_at[base] += take
                budget_u -= take
        if budget_u > 0:
            ge0 = ge1 = ge2 = 0
            for j in range(12):
                if owners[j] == opp:
                    ge0 += u0[j]
                    ge1 += u1[j]
                    ge2 += u2[j]
            cands = []
            focus_set = set(focus_nodes)
            for i in range(12):
                if not (sup_mask & (1 << i)):
                    continue
                cap = (4 if i == base else 2) - used_at[i]
                if cap <= 0:
                    continue
                le0, le1, le2 = 0, 0, 0
                adj_enemy = 0
                adj_neut = 0
                for nb in self.adj[i]:
                    if owners[nb] == opp:
                        le0 += u0[nb]
                        le1 += u1[nb]
                        le2 += u2[nb]
                        adj_enemy += u0[nb] + u1[nb] + u2[nb]
                    elif owners[nb] == -1:
                        adj_neut += 1
                        le0 += u0[nb]
                        le1 += u1[nb]
                        le2 += u2[nb]
                if le0 + le1 + le2 == 0:
                    le0, le1, le2 = ge0, ge1, ge2
                prio = (4 - self.dist[i][ebase]) * 2.5
                if i in focus_set:
                    prio += 6.0
                if adj_enemy > 0:
                    prio += 3.5 + 0.3 * adj_enemy
                elif adj_neut > 0:
                    prio += 1.8
                if i != base:
                    prio += 1.5  # forward spawn saves march turn!
                cid = i if side == 0 else (11 - i)
                cands.append((-prio, cid, i, cap, le0, le1, le2, adj_enemy > 0))
            cands.sort()
            for _, _, nid, cap, le0, le1, le2, has_en in cands:
                if budget_u <= 0:
                    break
                take = budget_u if budget_u < cap else cap
                # Pick primary counter + secondary mix if spawning >= 2
                t_pri = _best_counter_type(le0, le1, le2, self.kinds[nid], has_en)
                if take == 1:
                    add_rec(nid, t_pri, 1)
                else:
                    n_pri = (take + 1) // 2
                    t_sec = _best_counter_type(le0, le1, le2, 1, False)
                    if t_sec == t_pri and (self.kinds[nid] == 3 or self.kinds[nid] == 0):
                        t_sec = 2
                    add_rec(nid, t_pri, n_pri)
                    add_rec(nid, t_sec, take - n_pri)
                used_at[nid] += take
                budget_u -= take
        out = []
        for nid in sorted(rec_map.keys()):
            rv = rec_map[nid]
            out.append((nid, rv[0], rv[1], rv[2]))
        return tuple(out)
    def _split_squad(self, av0, av1, av2, send_n, e0, e1, e2, dst_kind):
        """Select `send_n` units from available (av0,av1,av2) maximizing counter-effectiveness at dst."""
        tot = av0 + av1 + av2
        if send_n >= tot:
            return av0, av1, av2
        if send_n <= 0:
            return 0, 0, 0
        t1 = _best_counter_type(e0, e1, e2, dst_kind, False)
        # Rank the 3 unit types for attacking dst
        if dst_kind == 1:
            order = (t1, 0, 1, 2)
        elif dst_kind == 2 or dst_kind == 3:
            order = (t1, 1, 0, 2)
        else:
            order = (t1, 2, 0, 1)
        av = [av0, av1, av2]
        tk = [0, 0, 0]
        rem = send_n
        seen = 0
        for ti in order:
            bit = 1 << ti
            if seen & bit:
                continue
            seen |= bit
            c = av[ti] if av[ti] < rem else rem
            if c > 0:
                tk[ti] = c
                rem -= c
                if rem <= 0:
                    break
        return tk[0], tk[1], tk[2]
    def _generate_candidates(self, side, turn, owners, u0, u1, u2, aether, sup_mask, vis_mask=4095):
        """Generate diverse high-skill tactical macro-actions (scan, recruits_tuple, moves_tuple)."""
        opp = 1 - side
        base = 0 if side == 0 else 11
        ebase = 11 - base
        rem_turns = 24 - turn
        adj = self.adj
        kinds = self.kinds
        incomes = self.incomes
        dist = self.dist
        # Decide optional scan for our side (only when side == self.player and fog hides enemy staging nodes)
        scan_choice = None
        if side == self.player and aether >= 2 and rem_turns >= 3:
            # Free scan when aether % 3 == 2 (loses 0 unit recruits!), or high-value midgame blind spot
            free_scan = (aether % 3 == 2)
            blind_cnt = 0
            best_sc = -1
            best_sc_val = -1.0
            for i in range(12):
                if not (vis_mask & (1 << i)):
                    blind_cnt += 1
                # Scanning node i reveals i AND all neighbors of i!
                rev_new = 0 if (vis_mask & (1 << i)) else 1
                stag_w = 0.0
                for nb in adj[i]:
                    if not (vis_mask & (1 << nb)):
                        rev_new += 1
                        if dist[base][nb] <= 3:
                            stag_w += 1.5
                if rev_new >= 2:
                    sv = rev_new * 2.0 + stag_w + (1.5 if dist[ebase][i] <= 2 else 0.0)
                    if sv > best_sc_val:
                        best_sc_val = sv
                        best_sc = i
            if best_sc >= 0 and ((free_scan and best_sc_val >= 4.0) or (aether >= 14 and blind_cnt >= 5 and best_sc_val >= 6.5)):
                scan_choice = best_sc
        # Compute total pincer threat (SUM of all adjacent enemy armies!) on each owned node
        threat_on = [0] * 12
        base_rem0 = [0] * 12
        base_rem1 = [0] * 12
        base_rem2 = [0] * 12
        for i in range(12):
            if owners[i] == side:
                base_rem0[i] = u0[i]
                base_rem1[i] = u1[i]
                base_rem2[i] = u2[i]
                th = 0
                for nb in adj[i]:
                    if owners[nb] == opp:
                        th += u0[nb] + u1[nb] + u2[nb]
                threat_on[i] = th
        # Score every non-owned (or contested frontline) node adjacent to at least 1 owned army
        target_scores = []
        for v in range(12):
            if owners[v] == side:
                continue
            # Check total reachable friendly power from adjacent owned nodes
            reach_0, reach_1, reach_2 = 0, 0, 0
            for nb in adj[v]:
                if owners[nb] == side:
                    # Keep rear base safe if threatened
                    keep = 0
                    if nb == base and threat_on[base] > 0:
                        b_spawn = min(4, aether // 3) if (sup_mask & (1 << base)) else 0
                        need_stay = threat_on[base] - b_spawn
                        if need_stay > 0:
                            keep = need_stay
                    tot_nb = u0[nb] + u1[nb] + u2[nb]
                    sendable = tot_nb - keep
                    if sendable > 0:
                        s0, s1, s2 = self._split_squad(u0[nb], u1[nb], u2[nb], sendable, u0[v], u1[v], u2[v], kinds[v])
                        reach_0 += s0
                        reach_1 += s1
                        reach_2 += s2
            reach_tot = reach_0 + reach_1 + reach_2
            if reach_tot <= 0:
                continue
            # Defending force at v (include potential +2 forward spawn if enemy supplied, +4 if enemy base!)
            d0, d1, d2 = u0[v], u1[v], u2[v]
            if owners[v] == opp:
                if v == ebase:
                    d2 += min(4, (self.enemy_aether if side == self.player else aether) // 3)
                else:
                    # Moderate allowance for 1 potential defender spawn in target scoring
                    d2 += 1
            pwr_ratio = _eff_power_vs(reach_0, reach_1, reach_2, d0, d1, d2, kinds[v], False)
            if v == ebase:
                base_val = 500.0 if pwr_ratio >= 1.02 else (60.0 if pwr_ratio >= 0.80 else -10.0)
            else:
                vp_rate = self.vpg_sup[v]
                own_swing = 8.0 if owners[v] == opp else 4.0
                econ_h = min(rem_turns, 7)
                base_val = (
                    own_swing
                    + min(rem_turns, 8) * vp_rate * (1.8 if owners[v] == opp else 1.0)
                    + econ_h * incomes[v] * (0.65 if owners[v] == opp else 0.42)
                    + (5.5 if (kinds[v] == 2 and rem_turns >= 6) else 0.0)
                    + (4 - dist[v][ebase]) * 1.2
                    + (22.0 if (owners[v] == opp and dist[v][base] == 1) else (7.0 if (owners[v] == opp and dist[v][base] == 2) else 0.0))
                )
            if pwr_ratio >= 0.82:
                ev = base_val * min(1.8, pwr_ratio) - (d0 + d1 + d2) * 1.1
                cv = v if side == 0 else (11 - v)
                target_scores.append((-ev, cv, v, pwr_ratio, d0, d1, d2))
        target_scores.sort()
        candidates = []
        seen_sigs = set()
        rec_cache = {}
        def get_recs(focus_seq, sc_n):
            key = (tuple(focus_seq), sc_n)
            res = rec_cache.get(key)
            if res is None:
                res = self._plan_recruits(side, owners, u0, u1, u2, aether, sup_mask, focus_seq, sc_n)
                rec_cache[key] = res
            return res
        def add_cand(sc_n, recs, moves_list):
            # Canonicalize & deduplicate so every candidate in the Nash matrix is genuinely distinct!
            mv_clean = []
            for m in moves_list:
                if m[2] + m[3] + m[4] > 0:
                    mv_clean.append(m)
            mv_clean.sort()
            mv_tup = tuple(mv_clean)
            sig = (sc_n, recs, mv_tup)
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                candidates.append(sig)
        def advance_idle(rem0, rem1, rem2, locked_nodes, pull_to_target=-1):
            """March unallocated rear units 1 hop toward the frontline / pull_to_target."""
            mvs = []
            for src in range(12):
                if owners[src] != side or src in locked_nodes:
                    continue
                av0, av1, av2 = rem0[src], rem1[src], rem2[src]
                tot = av0 + av1 + av2
                if tot <= 0:
                    continue
                # If src borders an enemy army, keep garrison unless retreating/attacking
                if threat_on[src] > 0:
                    # Only send surplus above threat_on[src]
                    surplus = tot - threat_on[src]
                    if surplus <= 0:
                        continue
                    s0, s1, s2 = self._split_squad(av0, av1, av2, surplus, 1, 1, 1, 3)
                else:
                    s0, s1, s2 = av0, av1, av2
                if s0 + s1 + s2 <= 0:
                    continue
                goal = pull_to_target if pull_to_target >= 0 else ebase
                best_nb = -1
                best_key = (99, -99, 99)
                for nb in adj[src]:
                    # Move onto friendly or empty-neutral safe stepping stone closer to goal
                    if owners[nb] == side or (owners[nb] == -1 and (u0[nb] + u1[nb] + u2[nb]) == 0):
                        cnb = nb if side == 0 else (11 - nb)
                        k = (dist[nb][goal], -incomes[nb] - (2 if kinds[nb] == 3 else 0), cnb)
                        if k < best_key and dist[nb][goal] < dist[src][goal]:
                            best_key = k
                            best_nb = nb
                if best_nb >= 0:
                    mvs.append((src, best_nb, s0, s1, s2))
                    rem0[src] -= s0
                    rem1[src] -= s1
                    rem2[src] -= s2
            return mvs
        # --- PLAN 0: ALL-IN ENEMY BASE STRIKE (IF ANY FRIENDLY ARMY IS 1-HOP FROM EBASE) ---
        eb_a0 = eb_a1 = eb_a2 = 0
        eb_srcs = []
        for nb in adj[ebase]:
            if owners[nb] == side and (u0[nb] + u1[nb] + u2[nb]) > 0:
                eb_a0 += u0[nb]
                eb_a1 += u1[nb]
                eb_a2 += u2[nb]
                eb_srcs.append(nb)
        if eb_srcs and (side != self.player or (eb_a0 + eb_a1 + eb_a2) >= (u0[ebase] + u1[ebase] + u2[ebase])):
            rem0, rem1, rem2 = list(base_rem0), list(base_rem1), list(base_rem2)
            mvs_eb = []
            for nb in eb_srcs:
                mvs_eb.append((nb, ebase, rem0[nb], rem1[nb], rem2[nb]))
                rem0[nb] = rem1[nb] = rem2[nb] = 0
            mvs_eb.extend(advance_idle(rem0, rem1, rem2, set(), ebase))
            recs_eb = get_recs(eb_srcs, None)
            add_cand(None, recs_eb, mvs_eb)
        # --- PLAN 0b: EMERGENCY HOME-BASE RECALL & MAX-FORTIFY WHEN BASE IS THREATENED ---
        if owners[base] == side and threat_on[base] > 0:
            b_sp = min(4, aether // 3) if (sup_mask & (1 << base)) else 0
            b_stay = base_rem0[base] + base_rem1[base] + base_rem2[base]
            if b_stay + b_sp <= threat_on[base] + 2:
                rem0, rem1, rem2 = list(base_rem0), list(base_rem1), list(base_rem2)
                mvs_bd = []
                need_pull = (threat_on[base] + 3) - (b_stay + b_sp)
                for nb in adj[base]:
                    if need_pull <= 0:
                        break
                    if owners[nb] == side:
                        av = rem0[nb] + rem1[nb] + rem2[nb]
                        if av > 0:
                            # Pull ALL units from 1-hop neighbor directly back to save Home Base!
                            mvs_bd.append((nb, base, rem0[nb], rem1[nb], rem2[nb]))
                            need_pull -= av
                            rem0[nb] = rem1[nb] = rem2[nb] = 0
                mvs_bd.extend(advance_idle(rem0, rem1, rem2, {base}, base))
                recs_bd = get_recs((base,), None)
                add_cand(None, recs_bd, mvs_bd)
        # --- SPECIAL TURN-0 / OPENING TRIPLE-CAPTURE BLITZ ---
        if turn == 0 and owners[base] == side and (u0[base] + u1[base] + u2[base]) == 6:
            # Base has [2,2,2]; 3 neighbors are (1,2,3) for P0 or (10,9,8) for P1!
            nbs = list(adj[base])
            # Plan A: 3-way split capturing ALL 3 neighbors (extractor + relay + inner_choke) on Turn 0!
            rem0, rem1, rem2 = [u0[i] for i in range(12)], [u1[i] for i in range(12)], [u2[i] for i in range(12)]
            m_open3 = []
            # Sort neighbors by garrison descending so toughest neutral gets exact counter-units first!
            nbs_sorted = sorted(nbs, key=lambda x: (-(u0[x] + u1[x] + u2[x]) * 10 - incomes[x], x if side == 0 else 11 - x))
            for idx_nb, nb in enumerate(nbs_sorted):
                g_tot = u0[nb] + u1[nb] + u2[nb]
                avail_b = rem0[base] + rem1[base] + rem2[base]
                if idx_nb == len(nbs_sorted) - 1:
                    need = avail_b
                else:
                    rem_other = len(nbs_sorted) - 1 - idx_nb
                    need = 1 if g_tot == 0 else (3 if g_tot >= 2 else 2)
                    if need > avail_b - rem_other:
                        need = avail_b - rem_other
                if need > 0:
                    s0, s1, s2 = self._split_squad(rem0[base], rem1[base], rem2[base], need, u0[nb], u1[nb], u2[nb], kinds[nb])
                    m_open3.append((base, nb, s0, s1, s2))
                    rem0[base] -= s0
                    rem1[base] -= s1
                    rem2[base] -= s2
            recs0 = get_recs((base,), None)
            add_cand(None, recs0, m_open3)
            # Plan B: Heavy 3+3 split into near_extractor + inner_choke (fast mid_extractor Turn-1 rush!)
            rem0, rem1, rem2 = [u0[i] for i in range(12)], [u1[i] for i in range(12)], [u2[i] for i in range(12)]
            ext_nb = nbs[0]
            chk_nb = nbs[-1]
            for nb in nbs:
                if kinds[nb] == 1:
                    ext_nb = nb
                elif kinds[nb] == 3:
                    chk_nb = nb
            s0, s1, s2 = self._split_squad(rem0[base], rem1[base], rem2[base], 3, u0[ext_nb], u1[ext_nb], u2[ext_nb], 1)
            m_open2 = [(base, ext_nb, s0, s1, s2), (base, chk_nb, rem0[base] - s0, rem1[base] - s1, rem2[base] - s2)]
            add_cand(None, recs0, m_open2)
        # --- PLAN 1..2: CONCENTRATED PINCER ASSAULTS ON TOP 2 TARGETS ---
        for t_idx in range(min(2, len(target_scores))):
            _, _, tgt, pr, d0, d1, d2 = target_scores[t_idx]
            rem0, rem1, rem2 = list(base_rem0), list(base_rem1), list(base_rem2)
            # Keep base guard if threatened
            if owners[base] == side and threat_on[base] > 0:
                b_sp = min(4, aether // 3) if (sup_mask & (1 << base)) else 0
                keep_b = (threat_on[base] + 1) - b_sp
                if keep_b > 0:
                    tot_b = rem0[base] + rem1[base] + rem2[base]
                    send_b = tot_b - keep_b if tot_b > keep_b else 0
                    rem0[base], rem1[base], rem2[base] = self._split_squad(rem0[base], rem1[base], rem2[base], send_b, d0, d1, d2, kinds[tgt])
            mvs = []
            staging = []
            def_tot = d0 + d1 + d2
            # Desired decisive force (~2.2x defender count for low Lanchester loss, ALL-IN if enemy base!)
            want = 99 if tgt == ebase else max(2, int(def_tot * 2.2) + 2)
            sent_so_far = 0
            # Pull from adjacent owned nodes (least threatened first!)
            adj_srcs = []
            for nb in adj[tgt]:
                if owners[nb] == side and (rem0[nb] + rem1[nb] + rem2[nb]) > 0:
                    adj_srcs.append((threat_on[nb], nb))
            adj_srcs.sort()
            for th_nb, src in adj_srcs:
                if sent_so_far >= want:
                    break
                av_tot = rem0[src] + rem1[src] + rem2[src]
                # Leave 1 defender on high-income extractor if threatened and not needed for lethal
                leave = 1 if (tgt != ebase and kinds[src] == 1 and th_nb > 0 and av_tot > 2 and pr > 1.5) else 0
                take = min(av_tot - leave, want - sent_so_far)
                if take > 0:
                    s0, s1, s2 = self._split_squad(rem0[src], rem1[src], rem2[src], take, d0, d1, d2, kinds[tgt])
                    mvs.append((src, tgt, s0, s1, s2))
                    rem0[src] -= s0
                    rem1[src] -= s1
                    rem2[src] -= s2
                    sent_so_far += take
                    staging.append(src)
            # With any leftover troops (our side only), opportunistically grab high-overkill secondary targets!
            if side == self.player:
                for _, _, tgt2, _, e2_0, e2_1, e2_2 in target_scores:
                    if tgt2 == tgt:
                        continue
                    g0, g1, g2 = 0, 0, 0
                    contributors = []
                    for nb in adj[tgt2]:
                        if owners[nb] == side and threat_on[nb] == 0:
                            t_av = rem0[nb] + rem1[nb] + rem2[nb]
                            if t_av > 0:
                                g0 += rem0[nb]
                                g1 += rem1[nb]
                                g2 += rem2[nb]
                                contributors.append(nb)
                    if (g0 + g1 + g2) > 0 and _eff_power_vs(g0, g1, g2, e2_0, e2_1, e2_2, kinds[tgt2], False) >= 1.55:
                        for nb in contributors:
                            mvs.append((nb, tgt2, rem0[nb], rem1[nb], rem2[nb]))
                            rem0[nb] = rem1[nb] = rem2[nb] = 0
            mvs.extend(advance_idle(rem0, rem1, rem2, set(), tgt))
            recs = get_recs(staging, scan_choice)
            add_cand(scan_choice, recs, mvs)
        # --- PLAN 4: MULTI-PRONG GREEDY EXPANSION (CAPTURE ALL >= 1.38x OVERKILL TARGETS) ---
        rem0, rem1, rem2 = list(base_rem0), list(base_rem1), list(base_rem2)
        mvs_multi = []
        stag_multi = []
        for _, _, tgt, _, d0, d1, d2 in target_scores:
            # Pool available troops around tgt
            p0, p1, p2 = 0, 0, 0
            srcs = []
            for nb in adj[tgt]:
                if owners[nb] == side:
                    keep = threat_on[nb] if (nb == base and threat_on[nb] > 0) else 0
                    av = (rem0[nb] + rem1[nb] + rem2[nb]) - keep
                    if av > 0:
                        s0, s1, s2 = self._split_squad(rem0[nb], rem1[nb], rem2[nb], av, d0, d1, d2, kinds[tgt])
                        p0 += s0
                        p1 += s1
                        p2 += s2
                        srcs.append((nb, av))
            thresh = 1.05 if tgt == ebase else (1.22 if rem_turns <= 2 else 1.42)
            if (p0 + p1 + p2) > 0 and _eff_power_vs(p0, p1, p2, d0, d1, d2, kinds[tgt], False) >= thresh:
                def_n = d0 + d1 + d2
                need_n = 99 if tgt == ebase else max(1, int(def_n * 1.75) + 1)
                got = 0
                for nb, av in srcs:
                    if got >= need_n:
                        break
                    tk = av if av < (need_n - got) else (need_n - got)
                    s0, s1, s2 = self._split_squad(rem0[nb], rem1[nb], rem2[nb], tk, d0, d1, d2, kinds[tgt])
                    mvs_multi.append((nb, tgt, s0, s1, s2))
                    rem0[nb] -= s0
                    rem1[nb] -= s1
                    rem2[nb] -= s2
                    got += tk
                    stag_multi.append(nb)
        mvs_multi.extend(advance_idle(rem0, rem1, rem2, set(), -1))
        recs_m = get_recs(stag_multi, scan_choice)
        add_cand(scan_choice, recs_m, mvs_multi)
        # --- PLAN 5: ACTIVE DEFENSE & COUNTER-FORTIFY (HOLD CHOKES/EXTRACTORS + REINFORCE THREATENED) ---
        rem0, rem1, rem2 = list(base_rem0), list(base_rem1), list(base_rem2)
        mvs_def = []
        threatened_list = []
        for i in range(12):
            if owners[i] == side and threat_on[i] > 0:
                val_i = 50.0 if i == base else (incomes[i] * 2.5 + self.vpg_sup[i] * 3.0)
                deficit = (threat_on[i] + 1) - (rem0[i] + rem1[i] + rem2[i])
                threatened_list.append((-val_i, deficit, i))
        threatened_list.sort()
        locked_def = set()
        focus_def = []
        for _, deficit, tid in threatened_list:
            locked_def.add(tid)
            focus_def.append(tid)
            if deficit > 0:
                for nb in adj[tid]:
                    if deficit <= 0:
                        break
                    if owners[nb] == side and nb not in locked_def:
                        av = (rem0[nb] + rem1[nb] + rem2[nb]) - threat_on[nb]
                        if av > 0:
                            tk = av if av < deficit else deficit
                            s0, s1, s2 = self._split_squad(rem0[nb], rem1[nb], rem2[nb], tk, 1, 1, 1, kinds[tid])
                            mvs_def.append((nb, tid, s0, s1, s2))
                            rem0[nb] -= s0
                            rem1[nb] -= s1
                            rem2[nb] -= s2
                            deficit -= tk
            elif deficit < -3 and tid != base:
                # Over-garrisoned node: retreat exposed non-supplied node or hold; keep locked
                pass
        # Retreat hopelessly outmatched exposed non-base units 1 hop back to safety!
        for i in range(12):
            if owners[i] == side and i != base and threat_on[i] >= (rem0[i] + rem1[i] + rem2[i]) + 3:
                best_back = -1
                best_bd = 99
                for nb in adj[i]:
                    if owners[nb] == side and dist[nb][base] < best_bd:
                        best_bd = dist[nb][base]
                        best_back = nb
                if best_back >= 0 and (rem0[i] + rem1[i] + rem2[i]) > 0:
                    mvs_def.append((i, best_back, rem0[i], rem1[i], rem2[i]))
                    rem0[i] = rem1[i] = rem2[i] = 0
        mvs_def.extend(advance_idle(rem0, rem1, rem2, locked_def, -1))
        recs_d = get_recs(focus_def, scan_choice)
        add_cand(scan_choice, recs_d, mvs_def)
        # --- PLAN 6: BASE-SIEGE STAGING / SUPPLY-CUT RAID ---
        best_raid = -1
        best_raid_v = -1.0
        for v in range(12):
            if owners[v] == opp and dist[v][ebase] <= 2:
                for nb in adj[v]:
                    if owners[nb] == side and (u0[nb] + u1[nb] + u2[nb]) > 0:
                        rv = (30.0 if v == ebase else (incomes[v] * 3.0 + (6.0 if dist[v][ebase] == 1 else 2.0))) - (u0[v] + u1[v] + u2[v]) * 1.5
                        if rv > best_raid_v:
                            best_raid_v = rv
                            best_raid = v
        if best_raid >= 0 and side == self.player:
            rem0, rem1, rem2 = list(base_rem0), list(base_rem1), list(base_rem2)
            mvs_raid = []
            stag_r = []
            for nb in adj[best_raid]:
                if owners[nb] == side:
                    keep = threat_on[nb] if nb == base else 0
                    av = (rem0[nb] + rem1[nb] + rem2[nb]) - keep
                    if av > 0:
                        s0, s1, s2 = self._split_squad(rem0[nb], rem1[nb], rem2[nb], av, u0[best_raid], u1[best_raid], u2[best_raid], kinds[best_raid])
                        mvs_raid.append((nb, best_raid, s0, s1, s2))
                        rem0[nb] -= s0
                        rem1[nb] -= s1
                        rem2[nb] -= s2
                        stag_r.append(nb)
            mvs_raid.extend(advance_idle(rem0, rem1, rem2, set(), best_raid))
            recs_r = get_recs(stag_r, None)
            add_cand(None, recs_r, mvs_raid)
        if not candidates:
            recs_f = get_recs((base,), None)
            add_cand(None, recs_f, [])
        return candidates
    def _greedy_continuation_action(self, side, turn, owners, u0, u1, u2, aether, sup_mask):
        """Ultra-fast O(12) 1-pass tactical continuation action for 2nd-ply lookahead (~1,800 AST ops)."""
        opp = 1 - side
        base = 0 if side == 0 else 11
        ebase = 11 - base
        adj = self.adj
        kinds = self.kinds
        dist = self.dist
        # Fast recruits: fill base if threatened, then closest supplied frontline node, then base
        recs = []
        bud_u = aether // 3
        if bud_u > 0 and sup_mask != 0:
            best_f = -1
            best_fd = 99
            for i in range(12):
                if i != base and (sup_mask & (1 << i)) and dist[i][ebase] < best_fd:
                    best_fd = dist[i][ebase]
                    best_f = i
            if best_f >= 0:
                tk = 2 if bud_u >= 2 else 1
                ct = 0 if kinds[best_f] == 1 else 1
                rv = [0, 0, 0]
                rv[ct] = tk
                recs.append((best_f, rv[0], rv[1], rv[2]))
                bud_u -= tk
            if bud_u > 0 and (sup_mask & (1 << base)):
                tk = 4 if bud_u >= 4 else bud_u
                recs.append((base, (tk + 1) // 2, 0, tk // 2))
        # Fast moves: attack best winnable neighbor or step closer to ebase
        mvs = []
        for i in range(12):
            if owners[i] != side:
                continue
            a0, a1, a2 = u0[i], u1[i], u2[i]
            tot = a0 + a1 + a2
            if tot <= 0:
                continue
            if i == base:
                th = 0
                for nb in adj[base]:
                    if owners[nb] == opp:
                        th += u0[nb] + u1[nb] + u2[nb]
                if th >= tot:
                    continue
            best_dst = -1
            best_sc = -1e9
            for nb in adj[i]:
                ow = owners[nb]
                if ow != side:
                    d_tot = u0[nb] + u1[nb] + u2[nb] + (2 if nb == ebase else 0)
                    if tot > d_tot:
                        sc = (500.0 if nb == ebase else (self.incomes[nb] * 4.0 + 6.0)) - d_tot
                        if sc > best_sc:
                            best_sc = sc
                            best_dst = nb
                elif dist[nb][ebase] < dist[i][ebase]:
                    sc = 1.0 + (4 - dist[nb][ebase]) * 0.5
                    if sc > best_sc:
                        best_sc = sc
                        best_dst = nb
            if best_dst >= 0:
                mvs.append((i, best_dst, a0, a1, a2))
        return (None, tuple(recs), tuple(mvs))
    def _mirror_obs_to_p0(self, obs):
        """Isomorphically map Player 1's view (node i <-> 11-i, owner 0 <-> 1) onto canonical Player 0!"""
        nodes_in = obs["nodes"]
        nodes_m = [None] * 12
        for nd in nodes_in:
            nid = 11 - int(nd["id"])
            ow = nd["owner"]
            if ow == 0:
                m_ow = 1
            elif ow == 1:
                m_ow = 0
            else:
                m_ow = ow
            nodes_m[nid] = {
                "id": nid,
                "kind": nd["kind"],
                "income": nd["income"],
                "visible": nd["visible"],
                "owner": m_ow,
                "my_units": nd["my_units"],
                "enemy_units": nd["enemy_units"],
                "neutral_units": nd["neutral_units"],
                "supplied": nd["supplied"],
            }
        lcs = []
        for c in obs.get("last_combats") or ():
            w = c["winner"]
            mw = 1 - w if (w == 0 or w == 1) else w
            lcs.append({
                "node": 11 - int(c["node"]),
                "my_before": c["my_before"],
                "enemy_before": c["enemy_before"],
                "winner": mw,
                "kind": c["kind"],
            })
        adj_in = obs["map"]["adj"]
        adj_m = [sorted(11 - int(x) for x in adj_in[11 - i]) for i in range(12)]
        return {
            "turn": obs["turn"],
            "max_turns": obs["max_turns"],
            "player": 0,
            "my_base": 0,
            "enemy_base": 11,
            "my_aether": obs["my_aether"],
            "my_vp": obs["my_vp"],
            "enemy_vp": obs["enemy_vp"],
            "last_combats": lcs,
            "nodes": nodes_m,
            "map": {"num_nodes": 12, "adj": adj_m},
        }
    def choose_action(self, obs: dict, budget: dict) -> dict:
        real_p = int(obs["player"])
        turn = int(obs["turn"])
        prev_rp = self._real_player
        if real_p == 1:
            obs = self._mirror_obs_to_p0(obs)
        self._real_player = real_p
        p = 0
        if (not self._inited) or turn == 0 or prev_rp != real_p:
            self._init_match(obs)
        self._update_belief(obs)
        opp = 1 - p
        my_aeth = int(obs["my_aether"])
        en_aeth = self.enemy_aether
        if p == 0:
            vp0, vp1 = float(obs["my_vp"]), float(obs["enemy_vp"])
            aeth0, aeth1 = my_aeth, en_aeth
        else:
            vp0, vp1 = float(obs["enemy_vp"]), float(obs["my_vp"])
            aeth0, aeth1 = en_aeth, my_aeth
        vis_mask = 0
        for nd in obs["nodes"]:
            if nd["visible"]:
                vis_mask |= (1 << int(nd["id"]))
        owners = list(self.bel_owner)
        u0 = list(self.bel_u0)
        u1 = list(self.bel_u1)
        u2 = list(self.bel_u2)
        nu0 = [u0[i] if owners[i] == -1 else 0 for i in range(12)]
        nu1 = [u1[i] if owners[i] == -1 else 0 for i in range(12)]
        nu2 = [u2[i] if owners[i] == -1 else 0 for i in range(12)]
        sup_my = _supplied_mask(owners, p, self.adj_mask)
        sup_op = _supplied_mask(owners, opp, self.adj_mask)
        my_cands = self._generate_candidates(p, turn, owners, u0, u1, u2, my_aeth, sup_my, vis_mask)[:5]
        op_cands = self._generate_candidates(opp, turn, owners, u0, u1, u2, en_aeth, sup_op, 4095)[:4]
        # Precompile all candidate actions ONCE (cuts matrix evaluation AST cost by >4x!)
        my_comp = [self._compile_action(p, owners, u0, u1, u2, my_aeth, sup_my, act) for act in my_cands]
        op_comp = [self._compile_action(opp, owners, u0, u1, u2, en_aeth, sup_op, act) for act in op_cands]
        n_my = len(my_comp)
        n_op = len(op_comp)
        payoff = [[0.0] * n_op for _ in range(n_my)]
        states_1 = [[None] * n_op for _ in range(n_my)]
        for i in range(n_my):
            mc = my_comp[i]
            sc_bonus = 0.85 if mc[5] is not None else 0.0
            for j in range(n_op):
                oc = op_comp[j]
                if p == 0:
                    st = self._sim_compiled_pair(turn, owners, nu0, nu1, nu2, vp0, vp1, mc, oc)
                else:
                    st = self._sim_compiled_pair(turn, owners, nu0, nu1, nu2, vp0, vp1, oc, mc)
                states_1[i][j] = st
                payoff[i][j] = self._eval_state(st, sc_bonus)
        # Estimate opponent Quantal Best-Response mixed distribution over j = 0..n_op-1
        op_util = [0.0] * n_op
        for j in range(n_op):
            # Opponent prefers actions that minimize our payoff across our strong candidates
            s_col = 0.0
            worst_for_op = -1e18
            for i in range(n_my):
                v = payoff[i][j]
                s_col += v
                if v > worst_for_op:
                    worst_for_op = v
            op_util[j] = -(0.65 * (s_col / n_my) + 0.35 * worst_for_op)
        max_ou = max(op_util)
        beta = 0.22
        q_probs = [math.exp(beta * (ou - max_ou)) for ou in op_util]
        q_sum = sum(q_probs)
        q_probs = [qp / q_sum for qp in q_probs]
        # Score 1-ply Nash EV + Maximin to select top 3 candidates for 2-ply continuation verification!
        scores_1ply = []
        best_op_j = max(range(n_op), key=lambda j: q_probs[j])
        for i in range(n_my):
            row = payoff[i]
            ev = 0.0
            mn = 1e18
            for j in range(n_op):
                v = row[j]
                ev += q_probs[j] * v
                if v < mn:
                    mn = v
            scores_1ply.append((0.72 * ev + 0.28 * mn, i))
        scores_1ply.sort(reverse=True)
        # 2nd-Ply Continuation Lookahead on top 2 candidates against opponent's primary best-response!
        best_total = -1e18
        best_idx = scores_1ply[0][1]
        if turn + 1 < 24 and len(scores_1ply) >= 2:
            for base_sc, idx_i in scores_1ply[:2]:
                st1 = states_1[idx_i][best_op_j]
                nt, o1, x0, x1, x2, na0, na1, nvp0, nvp1, s0_m, s1_m, _, _ = st1
                if o1[11] == 0 or o1[0] == 1:
                    cont_sc = base_sc
                else:
                    n_nu0 = [x0[k] if o1[k] == -1 else 0 for k in range(12)]
                    n_nu1 = [x1[k] if o1[k] == -1 else 0 for k in range(12)]
                    n_nu2 = [x2[k] if o1[k] == -1 else 0 for k in range(12)]
                    a_p0 = self._greedy_continuation_action(0, nt, o1, x0, x1, x2, na0, s0_m)
                    a_p1 = self._greedy_continuation_action(1, nt, o1, x0, x1, x2, na1, s1_m)
                    cp0 = self._compile_action(0, o1, x0, x1, x2, na0, s0_m, a_p0)
                    cp1 = self._compile_action(1, o1, x0, x1, x2, na1, s1_m, a_p1)
                    st2 = self._sim_compiled_pair(nt, o1, n_nu0, n_nu1, n_nu2, nvp0, nvp1, cp0, cp1)
                    v2 = self._eval_state(st2, 0.0)
                    cont_sc = 0.68 * base_sc + 0.32 * v2
                if cont_sc > best_total:
                    best_total = cont_sc
                    best_idx = idx_i
        chosen = my_cands[best_idx]
        if self._real_player == 1:
            sc_out = None if chosen[0] is None else (11 - chosen[0])
            rec_out = [{"node": 11 - r[0], "units": [r[1], r[2], r[3]]} for r in chosen[1]]
            mov_out = [{"from": 11 - m[0], "to": 11 - m[1], "units": [m[2], m[3], m[4]]} for m in chosen[2]]
            return {"scan": sc_out, "recruits": rec_out, "moves": mov_out}
        return {
            "scan": chosen[0],
            "recruits": [{"node": r[0], "units": [r[1], r[2], r[3]]} for r in chosen[1]],
            "moves": [{"from": m[0], "to": m[1], "units": [m[2], m[3], m[4]]} for m in chosen[2]],
        }
