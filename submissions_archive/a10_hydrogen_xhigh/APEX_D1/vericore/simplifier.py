"""Sound CNF preprocessing and inprocessing engine for non-proof root solves."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from vericore.clauses import normalize_clause_lits
from vericore.types import lit_index, lit_neg, lit_var


@dataclass
class SimplifyResult:
    status: str  # "UNSAT", "SAT", or "OPEN"
    num_vars: int
    clauses: list[list[int]]
    model: dict[int, bool] | None = None
    recon_stack: list[tuple[str, Any]] | None = None
    init_scores: dict[int, float] | None = None
    init_phases: dict[int, bool] | None = None


def _reconstruct_model(
    num_vars: int,
    base_model: dict[int, bool],
    recon_stack: list[tuple[str, Any]],
) -> dict[int, bool]:
    model = {v: bool(base_model.get(v, True)) for v in range(1, num_vars + 1)}

    def _lit_true(lit: int) -> bool:
        val = model[lit_var(lit)]
        return val if lit > 0 else not val

    for op, data in reversed(recon_stack):
        if op == "unit":
            lit = data
            model[lit_var(lit)] = (lit > 0)
        elif op == "equiv":
            # lit_a == lit_b
            lit_a, lit_b = data
            val_b = _lit_true(lit_b)
            model[lit_var(lit_a)] = val_b if lit_a > 0 else (not val_b)
        elif op == "bve":
            var, pos_cls, neg_cls = data
            # Try var = True; valid iff all neg_cls (excluding -var) are satisfied
            ok_true = True
            for cl in neg_cls:
                if not any(_lit_true(l) for l in cl if l != -var):
                    ok_true = False
                    break
            model[var] = True if ok_true else False
    return model


def _tarjan_scc_binary(
    num_vars: int,
    bin_clauses: list[list[int]],
) -> tuple[bool, list[int], list[tuple[str, Any]], list[int]]:
    """Run Tarjan SCC on Binary Implication Graph.

    Returns `(unsat, lit_rep_map, recon_entries, forced_units)`.
    `lit_rep_map` maps `lit_index(lit)` -> canonical representative literal.
    """
    n_lits = (num_vars + 1) * 2
    adj: list[list[int]] = [[] for _ in range(n_lits)]
    for a, b in bin_clauses:
        adj[lit_index(-a)].append(lit_index(b))
        adj[lit_index(-b)].append(lit_index(a))

    index_counter = 0
    indices = [-1] * n_lits
    lowlink = [0] * n_lits
    on_stack = [False] * n_lits
    stack: list[int] = []
    comp_id = [-1] * n_lits
    comps: list[list[int]] = []

    for start in range(2, n_lits):
        if indices[start] != -1 or not adj[start]:
            continue
        call_stack: list[tuple[int, int]] = [(start, 0)]
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        stack.append(start)
        on_stack[start] = True

        while call_stack:
            u, ni = call_stack[-1]
            nbrs = adj[u]
            if ni < len(nbrs):
                call_stack[-1] = (u, ni + 1)
                w = nbrs[ni]
                if indices[w] == -1:
                    indices[w] = lowlink[w] = index_counter
                    index_counter += 1
                    stack.append(w)
                    on_stack[w] = True
                    call_stack.append((w, 0))
                elif on_stack[w]:
                    if indices[w] < lowlink[u]:
                        lowlink[u] = indices[w]
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[u] < lowlink[parent]:
                        lowlink[parent] = lowlink[u]
                if lowlink[u] == indices[u]:
                    cid = len(comps)
                    comp: list[int] = []
                    while True:
                        w = stack.pop()
                        on_stack[w] = False
                        comp_id[w] = cid
                        comp.append(w)
                        if w == u:
                            break
                    comps.append(comp)

    def _idx_to_lit(idx: int) -> int:
        v = idx >> 1
        return -v if (idx & 1) else v

    # Check direct x <-> -x in same SCC
    for v in range(1, num_vars + 1):
        c_pos = comp_id[lit_index(v)]
        if c_pos != -1 and c_pos == comp_id[lit_index(-v)]:
            return True, [], [], []

    # Also detect implied units in BIG DAG: if -x reaches x in BIG, x is forced TRUE!
    forced_units: list[int] = []
    # Topological reachability on condensed DAG? Cheap check for vars with both +v and -v in BIG
    # Since comps are generated in reverse topological order in Tarjan, comp_id[u] < comp_id[v]
    # if u is reachable from v? Let's check direct reachability on small BIGs (<= 1500 vars).
    if num_vars <= 1500 and comps:
        # Compute reachability bits per SCC in reverse topo order (comps[0], comps[1], ...)
        # Note: in Tarjan, children finish BEFORE parents, so comp_id[child] < comp_id[parent]!
        n_c = len(comps)
        reach_bits = [0] * n_c
        for cid in range(n_c):
            b = 1 << cid
            for u in comps[cid]:
                for w in adj[u]:
                    wc = comp_id[w]
                    if wc != -1:
                        b |= reach_bits[wc]
            reach_bits[cid] = b
        for v in range(1, num_vars + 1):
            cp = comp_id[lit_index(v)]
            cn = comp_id[lit_index(-v)]
            if cp != -1 and cn != -1:
                if (reach_bits[cn] >> cp) & 1:
                    forced_units.append(v)
                elif (reach_bits[cp] >> cn) & 1:
                    forced_units.append(-v)

    # Canonical rep per SCC: pick smallest abs(lit) in SCC (or its negation if negative)
    lit_rep: list[int] = [_idx_to_lit(i) for i in range(n_lits)]
    recon: list[tuple[str, Any]] = []
    handled_vars: set[int] = set()

    for comp in comps:
        if len(comp) <= 1:
            continue
        lits = [_idx_to_lit(idx) for idx in comp]
        rep = min(lits, key=lambda x: (abs(x), 0 if x > 0 else 1))
        if abs(rep) in handled_vars:
            continue
        # Ensure consistent negation mapping: if comp of lits maps to rep, comp of -lits maps to -rep
        for l in lits:
            v = abs(l)
            if v == abs(rep):
                continue
            if v not in handled_vars:
                handled_vars.add(v)
                lit_rep[lit_index(l)] = rep
                lit_rep[lit_index(-l)] = -rep
                recon.append(("equiv", (l, rep)))

    return False, lit_rep, recon, forced_units


def _extract_and_solve_xors(
    num_vars: int,
    clauses: list[list[int]],
) -> tuple[str, list[int], list[tuple[int, int]], dict[int, bool] | None]:
    """Extract exact XOR parity equations from CNF clauses and run GF(2) Gauss-Jordan.

    Returns `(status, derived_units, derived_equivs, full_xor_model)`:
      - `status`: `"UNSAT"`, `"SOLVED"`, or `"OPEN"`
    """
    # Group clauses by sorted variable tuple (lengths 1..6)
    groups: dict[tuple[int, ...], list[tuple[int, int]]] = defaultdict(list)
    clause_is_xor_covered = [False] * len(clauses)
    group_cids: dict[tuple[int, ...], list[int]] = defaultdict(list)

    for cid, cl in enumerate(clauses):
        k = len(cl)
        if 1 <= k <= 6:
            key = tuple(sorted(abs(x) for x in cl))
            neg_cnt = sum(1 for x in cl if x < 0)
            parity = neg_cnt & 1
            # Encode sign mask to detect duplicates
            mask = 0
            for idx_v, v in enumerate(key):
                if -v in cl:
                    mask |= (1 << idx_v)
            groups[key].append((parity, mask))
            group_cids[key].append(cid)

    xor_rows: list[tuple[int, int]] = []  # (var_bitset, rhs_bit)
    for key, entries in groups.items():
        k = len(key)
        need = 1 << (k - 1)
        if len(entries) < need:
            continue
        p0 = [(p, m) for (p, m) in entries if p == 0]
        p1 = [(p, m) for (p, m) in entries if p == 1]
        masks0 = {m for _, m in p0}
        masks1 = {m for _, m in p1}
        found = False
        if len(masks0) == need:
            # All parity-0 clauses forbid XOR=0 -> XOR = 1
            vbit = 0
            for v in key:
                vbit |= (1 << v)
            xor_rows.append((vbit, 1))
            found = True
        if len(masks1) == need:
            # All parity-1 clauses forbid XOR=1 -> XOR = 0
            vbit = 0
            for v in key:
                vbit |= (1 << v)
            xor_rows.append((vbit, 0))
            found = True
        if found:
            for cid in group_cids[key]:
                clause_is_xor_covered[cid] = True

    if not xor_rows:
        return "OPEN", [], [], None

    # GF(2) Gauss-Jordan RREF using Python int bitmasks (pivot on MSB so input vars stay free)
    pivots: dict[int, tuple[int, int]] = {}  # highest_set_bit_var -> (vbit, rhs)
    for vbit, rhs in xor_rows:
        cur_v, cur_r = vbit, rhs
        while cur_v:
            msb = 1 << (cur_v.bit_length() - 1)
            if msb in pivots:
                pv, pr = pivots[msb]
                cur_v ^= pv
                cur_r ^= pr
            else:
                # Eliminate this pivot from all existing pivot rows for clean RREF!
                for k_msb, (pv, pr) in list(pivots.items()):
                    if pv & msb:
                        pivots[k_msb] = (pv ^ cur_v, pr ^ cur_r)
                pivots[msb] = (cur_v, cur_r)
                break
        if cur_v == 0 and cur_r == 1:
            return "UNSAT", [], [], None

    derived_units: list[int] = []
    derived_equivs: list[tuple[int, int]] = []
    by_rhs_expr: dict[int, tuple[int, int]] = {}
    for msb, (pv, pr) in pivots.items():
        v1 = msb.bit_length() - 1
        rest = pv ^ msb
        if rest == 0:
            derived_units.append(v1 if pr == 1 else -v1)
        elif rest.bit_count() == 1:
            v2 = rest.bit_length() - 1
            # v1 ^ v2 = pr -> if pr == 0: v1 == v2; if pr == 1: v1 == -v2
            derived_equivs.append((v1, v2 if pr == 0 else -v2))
        elif rest in by_rhs_expr:
            ov, opr = by_rhs_expr[rest]
            derived_equivs.append((v1, ov if pr == opr else -ov))
        else:
            by_rhs_expr[rest] = (v1, pr)

    # If ALL clauses are covered by the XOR system, reconstruct a complete satisfying assignment!
    if all(clause_is_xor_covered):
        model = {v: False for v in range(1, num_vars + 1)}
        # Set free vars False, solve pivots (already in RREF, so every var in `rest` is free)
        for msb in sorted(pivots.keys()):
            pv, pr = pivots[msb]
            v = msb.bit_length() - 1
            rest = pv ^ msb
            parity = pr
            while rest:
                b = rest & -rest
                ov = b.bit_length() - 1
                if model[ov]:
                    parity ^= 1
                rest ^= b
            model[v] = bool(parity)
        return "SOLVED", derived_units, derived_equivs, model

    return "OPEN", derived_units, derived_equivs, None


def _check_amo_clique_unsat(num_vars: int, clauses: list[list[int]]) -> bool:
    """Detect Pigeonhole / Hall contradictions over binary At-Most-One cliques."""
    bin_cls = [c for c in clauses if len(c) == 2]
    long_cls = [c for c in clauses if len(c) >= 3]
    if len(bin_cls) < 3 or len(long_cls) < 2:
        return False

    # Build literal conflict graph: edge (u, v) iff [-u, -v] exists as a binary clause
    adj: dict[int, set[int]] = defaultdict(set)
    for a, b in bin_cls:
        na, nb = -a, -b
        if na != nb:
            adj[na].add(nb)
            adj[nb].add(na)

    if not adj:
        return False

    # Collect candidate literals appearing in long clauses whose complement is in conflict graph
    # Find maximal cliques covering literals of long clauses
    # Also check multiple greedy orderings to catch embedded PHP/coloring cores
    cand_lits = sorted({l for c in long_cls for l in c if l in adj})
    if len(cand_lits) < 4:
        return False

    # Build greedy clique partition of cand_lits (and also check subsets!)
    for order_mode in (0, 1):
        rem = set(cand_lits)
        cliques: list[set[int]] = []
        while rem:
            if order_mode == 0:
                seed = max(rem, key=lambda l: (len(adj[l] & rem), -abs(l)))
            else:
                seed = min(rem, key=lambda l: (len(adj[l] & rem), abs(l)))
            clq = {seed}
            nbrs = sorted(adj[seed] & rem, key=lambda l: -len(adj[l] & rem))
            for l in nbrs:
                if all(l in adj[u] for u in clq):
                    clq.add(l)
            rem -= clq
            cliques.append(clq)

        # Map each covered literal to its clique id
        lit_to_clq: dict[int, int] = {}
        for cid_q, clq in enumerate(cliques):
            for l in clq:
                lit_to_clq[l] = cid_q

        # Filter long clauses wholly covered by cliques
        covered_cls = [c for c in long_cls if all(l in lit_to_clq for l in c)]
        if len(covered_cls) <= 1:
            continue

        # Select maximal set of literal-disjoint covered clauses, prioritizing fewest distinct cliques
        covered_cls.sort(key=lambda c: (len({lit_to_clq[l] for l in c}), len(c)))
        used_lits: set[int] = set()
        used_vars: set[int] = set()
        disjoint: list[list[int]] = []
        used_clqs: set[int] = set()
        for c in covered_cls:
            vs = {abs(l) for l in c}
            if vs & used_vars:
                continue
            used_vars |= vs
            disjoint.append(c)
            for l in c:
                used_clqs.add(lit_to_clq[l])
            if len(disjoint) > len(used_clqs):
                return True

    return False


def _flp_and_vivify(
    clauses: list[list[int]],
    do_flp: bool = True,
    max_probe_vars: int = 100,
    max_vivify: int = 300,
) -> tuple[list[list[int]], list[tuple[int, int]], bool]:
    """Run occurrence-based Failed Literal Probing (FLP) and CNF Clause Vivification."""
    cur_cls = [list(c) for c in clauses]
    n_c = len(cur_cls)
    if n_c == 0 or n_c > 2500:
        return cur_cls, [], False

    occ_by_lit: dict[int, list[int]] = defaultdict(list)
    occ_cnt: dict[int, int] = defaultdict(int)
    for cid, c in enumerate(cur_cls):
        w = 3 if len(c) == 2 else 1
        for l in c:
            occ_by_lit[l].append(cid)
            occ_cnt[abs(l)] += w
    cl_lens = [len(c) for c in cur_cls]

    def _bcp_probe(assumps: list[int]) -> tuple[bool, list[int]]:
        vals: dict[int, bool] = {}
        trail: list[int] = []
        rem = cl_lens.copy()
        sat_cl: set[int] = set()
        for a in assumps:
            av = abs(a)
            want = a > 0
            if av in vals:
                if vals[av] != want:
                    return True, trail
            else:
                vals[av] = want
                trail.append(a)
        q_idx = 0
        while q_idx < len(trail):
            tl = trail[q_idx]
            q_idx += 1
            for cid in occ_by_lit.get(tl, ()):
                if cur_cls[cid] is not None and tl in cur_cls[cid]:
                    sat_cl.add(cid)
            for cid in occ_by_lit.get(-tl, ()):
                if cid in sat_cl or cur_cls[cid] is None or (-tl not in cur_cls[cid]):
                    continue
                rem[cid] -= 1
                if rem[cid] == 0:
                    return True, trail
                if rem[cid] == 1:
                    fu = 0
                    isa = False
                    for x in cur_cls[cid]:
                        xv = abs(x)
                        if xv not in vals:
                            fu = x
                            break
                        if vals[xv] == (x > 0):
                            isa = True
                            break
                    if isa:
                        sat_cl.add(cid)
                    elif fu != 0:
                        vals[abs(fu)] = fu > 0
                        trail.append(fu)
                    else:
                        return True, trail
        return False, trail

    forced_units: set[int] = set()
    derived_equivs: list[tuple[int, int]] = []
    if do_flp:
        cand_vars = sorted(occ_cnt.keys(), key=lambda v: -occ_cnt[v])[:max_probe_vars]
        for v in cand_vars:
            c1, t1 = _bcp_probe([v])
            if c1:
                forced_units.add(-v)
                continue
            c2, t2 = _bcp_probe([-v])
            if c2:
                forced_units.add(v)
                continue
            if len(t1) > 1 and len(t2) > 1:
                s1 = set(t1[1:])
                for l in t2[1:]:
                    if l in s1:
                        forced_units.add(l)
                    elif -l in s1 and abs(l) > v:
                        # v -> -l AND -v -> l  <=>  v == -l
                        derived_equivs.append((v, -l))

    changed = bool(forced_units or derived_equivs)

    if n_c <= 2000:
        targets = [cid for cid, c in enumerate(cur_cls) if len(c) >= 3]
        targets.sort(key=lambda i: -len(cur_cls[i]))
        for cid in targets[:max_vivify]:
            c = cur_cls[cid]
            if c is None or len(c) < 3:
                continue
            vals: dict[int, bool] = {}
            trail: list[int] = []
            rem = cl_lens.copy()
            sat_cl: set[int] = set()
            q_idx = 0
            subsumed = False
            kept: list[int] = []
            conflict_early = False
            for lit in c:
                lv = abs(lit)
                if lv in vals:
                    if vals[lv] == (lit > 0):
                        subsumed = True
                        break
                    # Already falsified by prefix => drop lit cleanly
                    continue
                kept.append(lit)
                vals[lv] = not (lit > 0)
                trail.append(-lit)
                conflict = False
                while q_idx < len(trail):
                    tl = trail[q_idx]
                    q_idx += 1
                    for j in occ_by_lit.get(tl, ()):
                        if cur_cls[j] is not None and tl in cur_cls[j]:
                            sat_cl.add(j)
                    for j in occ_by_lit.get(-tl, ()):
                        if j == cid or j in sat_cl or cur_cls[j] is None or (-tl not in cur_cls[j]):
                            continue
                        rem[j] -= 1
                        if rem[j] == 0:
                            conflict = True
                            break
                        if rem[j] == 1:
                            fu = 0
                            isa = False
                            for x in cur_cls[j]:
                                xv = abs(x)
                                if xv not in vals:
                                    fu = x
                                    break
                                if vals[xv] == (x > 0):
                                    isa = True
                                    break
                            if isa:
                                sat_cl.add(j)
                            elif fu != 0:
                                vals[abs(fu)] = fu > 0
                                trail.append(fu)
                            else:
                                conflict = True
                                break
                    if conflict:
                        break
                if conflict:
                    conflict_early = True
                    break
            if subsumed:
                cur_cls[cid] = None
                changed = True
            elif len(kept) < len(c) or (conflict_early and len(kept) < len(c)):
                if not kept:
                    return [[]], [], True
                cur_cls[cid] = kept
                cl_lens[cid] = len(kept)
                changed = True
                if len(kept) == 1:
                    forced_units.add(kept[0])

    out_cls = [c for c in cur_cls if c is not None]
    for u in sorted(forced_units, key=abs):
        out_cls.append([u])
    return out_cls, derived_equivs, changed


def simplify_cnf(
    num_vars: int,
    raw_clauses: list[list[int]],
    level0_units: list[int] | None = None,
) -> SimplifyResult:
    """Apply sound polynomial-time & BVE simplifications on a copy of CNF."""
    clauses: list[list[int]] = []
    recon: list[tuple[str, Any]] = []

    if level0_units:
        for u in level0_units:
            clauses.append([u])

    for raw in raw_clauses:
        lits, is_taut = normalize_clause_lits(raw)
        if not is_taut:
            clauses.append(lits)

    def _unit_propagate(cls: list[list[int]]) -> tuple[bool, list[list[int]]]:
        assigned: dict[int, bool] = {}
        changed = True
        cur = cls
        while changed:
            changed = False
            new_units: list[int] = []
            for c in cur:
                if len(c) == 0:
                    return True, []
                if len(c) == 1:
                    u = c[0]
                    uv = abs(u)
                    want = (u > 0)
                    if uv in assigned:
                        if assigned[uv] != want:
                            return True, []
                    else:
                        assigned[uv] = want
                        recon.append(("unit", u))
                        new_units.append(u)
                        changed = True
            if not new_units and not assigned:
                break
            nxt: list[list[int]] = []
            for c in cur:
                sat = False
                rem: list[int] = []
                for l in c:
                    lv = abs(l)
                    if lv in assigned:
                        val = assigned[lv]
                        if (l > 0 and val) or (l < 0 and not val):
                            sat = True
                            break
                    else:
                        rem.append(l)
                if not sat:
                    if len(rem) == 0:
                        return True, []
                    if len(rem) == 1:
                        changed = True
                    nxt.append(rem)
            cur = nxt
            if not changed:
                break
        return False, cur

    # Iterative fixpoint loop: UP -> Pure -> XOR -> BIG SCC/ELS -> AMO Clique -> Subsumption/SSR -> BVE -> FLP/Vivify
    flp_runs = 0
    for _round in range(12):
        unsat, clauses = _unit_propagate(clauses)
        if unsat:
            return SimplifyResult("UNSAT", num_vars, [], recon_stack=recon)
        if not clauses:
            return SimplifyResult(
                "SAT",
                num_vars,
                [],
                model=_reconstruct_model(num_vars, {}, recon),
                recon_stack=recon,
            )

        # Pure literal elimination
        pos_seen: set[int] = set()
        neg_seen: set[int] = set()
        for c in clauses:
            for l in c:
                if l > 0:
                    pos_seen.add(l)
                else:
                    neg_seen.add(-l)
        pure = (pos_seen ^ neg_seen)
        if pure:
            pure_lits = {v if v in pos_seen else -v for v in pure}
            for pl in sorted(pure_lits, key=abs):
                recon.append(("unit", pl))
            clauses = [c for c in clauses if not any(l in pure_lits for l in c)]
            if not clauses:
                return SimplifyResult(
                    "SAT",
                    num_vars,
                    [],
                    model=_reconstruct_model(num_vars, {}, recon),
                    recon_stack=recon,
                )

        # XOR extraction & GF(2) Gauss-Jordan
        x_status, x_units, x_equivs, x_model = _extract_and_solve_xors(num_vars, clauses)
        if x_status == "UNSAT":
            return SimplifyResult("UNSAT", num_vars, [], recon_stack=recon)
        if x_status == "SOLVED" and x_model is not None:
            return SimplifyResult(
                "SAT",
                num_vars,
                [],
                model=_reconstruct_model(num_vars, x_model, recon),
                recon_stack=recon,
            )
        if x_units:
            for u in x_units:
                clauses.append([u])
            unsat, clauses = _unit_propagate(clauses)
            if unsat:
                return SimplifyResult("UNSAT", num_vars, [], recon_stack=recon)
            if not clauses:
                return SimplifyResult(
                    "SAT",
                    num_vars,
                    [],
                    model=_reconstruct_model(num_vars, {}, recon),
                    recon_stack=recon,
                )

        # Tarjan SCC on Binary Implication Graph + DAG reachability units (including XOR-derived equivs)
        bin_cls = [c for c in clauses if len(c) == 2]
        if x_equivs:
            for a, b in x_equivs:
                bin_cls.append([-a, b])
                bin_cls.append([a, -b])
        if bin_cls:
            big_unsat, lit_rep, big_recon, big_units = _tarjan_scc_binary(num_vars, bin_cls)
            if big_unsat:
                return SimplifyResult("UNSAT", num_vars, [], recon_stack=recon)
            if big_units:
                for u in big_units:
                    clauses.append([u])
                continue
            if big_recon:
                recon.extend(big_recon)
                new_cls: list[list[int]] = []
                for c in clauses:
                    mapped = [lit_rep[lit_index(l)] for l in c]
                    norm, taut = normalize_clause_lits(mapped)
                    if not taut:
                        if not norm:
                            return SimplifyResult("UNSAT", num_vars, [], recon_stack=recon)
                        new_cls.append(norm)
                clauses = new_cls
                continue
            if x_units:
                continue

        # AMO / PHP clique contradiction check
        if _check_amo_clique_unsat(num_vars, clauses):
            return SimplifyResult("UNSAT", num_vars, [], recon_stack=recon)

        # Subsumption & Self-Subsuming Resolution (bounded for speed)
        if len(clauses) <= 4000:
            # Sort shortest first, deduplicate exact clauses
            clauses_sorted = sorted({tuple(sorted(c)) for c in clauses}, key=len)
            clauses = [list(c) for c in clauses_sorted]
            n_c = len(clauses)
            sigs = []
            c_sets = []
            for c in clauses:
                s = 0
                for l in c:
                    s |= 1 << (lit_index(l) & 63)
                sigs.append(s)
                c_sets.append(set(c))

            deleted = [False] * n_c
            occ_lit: dict[int, list[int]] = defaultdict(list)
            for idx, c in enumerate(clauses):
                for l in c:
                    occ_lit[l].append(idx)

            ssr_changed = False
            for i in range(n_c):
                if deleted[i]:
                    continue
                ci = clauses[i]
                if len(c_sets[i]) > 10 or len(c_sets[i]) == 0:
                    continue
                ci = clauses[i]
                # Find literal in ci with fewest occurrences
                pivot = min(ci, key=lambda l: len(occ_lit[l]) + len(occ_lit[-l]))
                si = sigs[i]
                # 1. Subsumption: clauses containing `pivot`
                for j in occ_lit[pivot]:
                    if j == i or deleted[j] or len(clauses[j]) < len(ci) or (len(clauses[j]) == len(ci) and j < i):
                        continue
                    if (si & sigs[j]) == si and c_sets[i].issubset(c_sets[j]):
                        deleted[j] = True
                # 2. Self-subsuming resolution: clauses containing `-pivot`
                ci_wo = c_sets[i] - {pivot}
                for j in occ_lit[-pivot]:
                    if j == i or deleted[j] or len(clauses[j]) < len(ci) or (-pivot) not in c_sets[j]:
                        continue
                    if ci_wo.issubset(c_sets[j]):
                        # Remove -pivot from clauses[j]
                        c_sets[j].remove(-pivot)
                        clauses[j] = sorted(c_sets[j])
                        sigs[j] = 0
                        for l in clauses[j]:
                            sigs[j] |= 1 << (lit_index(l) & 63)
                        ssr_changed = True
                        if len(clauses[j]) == 0:
                            return SimplifyResult("UNSAT", num_vars, [], recon_stack=recon)

            if any(deleted) or ssr_changed:
                clauses = [clauses[i] for i in range(n_c) if not deleted[i]]
                if ssr_changed:
                    continue

        # Bounded Variable Elimination (BVE) for low-degree non-increasing vars
        if len(clauses) <= 4000:
            pos_occ: dict[int, list[int]] = defaultdict(list)
            neg_occ: dict[int, list[int]] = defaultdict(list)
            for idx, c in enumerate(clauses):
                for l in c:
                    if l > 0:
                        pos_occ[l].append(idx)
                    else:
                        neg_occ[-l].append(idx)

            active_mask = [True] * len(clauses)
            eliminated_any = False
            # Try variables with smallest pos*neg cost
            cand_vars = [
                v for v in range(1, num_vars + 1)
                if pos_occ[v] and neg_occ[v] and len(pos_occ[v]) <= 6 and len(neg_occ[v]) <= 6
            ]
            cand_vars.sort(key=lambda v: len(pos_occ[v]) * len(neg_occ[v]))

            for v in cand_vars:
                p_ids = [i for i in pos_occ[v] if active_mask[i]]
                n_ids = [i for i in neg_occ[v] if active_mask[i]]
                if not p_ids or not n_ids:
                    continue
                if len(p_ids) * len(n_ids) > 20:
                    continue
                resolvents: list[list[int]] = []
                limit = len(p_ids) + len(n_ids)
                lit_limit = sum(len(clauses[pi]) for pi in p_ids) + sum(len(clauses[ni]) for ni in n_ids)
                max_orig_len = max(max(len(clauses[pi]) for pi in p_ids), max(len(clauses[ni]) for ni in n_ids))
                res_lits = 0
                abort = False
                seen_res: set[tuple[int, ...]] = set()
                for pi in p_ids:
                    cp = clauses[pi]
                    for ni in n_ids:
                        cn = clauses[ni]
                        merged = [l for l in cp if l != v] + [l for l in cn if l != -v]
                        norm, taut = normalize_clause_lits(merged)
                        if not taut:
                            if len(norm) == 0:
                                return SimplifyResult("UNSAT", num_vars, [], recon_stack=recon)
                            if len(norm) > max(4, max_orig_len):
                                abort = True
                                break
                            key_r = tuple(sorted(norm))
                            if key_r in seen_res:
                                continue
                            seen_res.add(key_r)
                            resolvents.append(norm)
                            res_lits += len(norm)
                            if len(resolvents) >= limit or res_lits > lit_limit:
                                abort = True
                                break
                    if abort:
                        break
                if abort:
                    continue

                # Commit BVE for variable v
                pos_cls = [list(clauses[pi]) for pi in p_ids]
                neg_cls = [list(clauses[ni]) for ni in n_ids]
                recon.append(("bve", (v, pos_cls, neg_cls)))
                for pi in p_ids:
                    active_mask[pi] = False
                for ni in n_ids:
                    active_mask[ni] = False
                base_idx = len(clauses)
                for r_cl in resolvents:
                    clauses.append(r_cl)
                    active_mask.append(True)
                    r_idx = base_idx
                    base_idx += 1
                    for l in r_cl:
                        if l > 0:
                            pos_occ[l].append(r_idx)
                        else:
                            neg_occ[-l].append(r_idx)
                eliminated_any = True

            if eliminated_any:
                clauses = [c for idx, c in enumerate(clauses) if active_mask[idx]]
                continue

        # Failed Literal Probing + CNF Vivification (at most 2 passes when fixpoint reached)
        if flp_runs < 2 and len(clauses) <= 2500:
            flp_runs += 1
            v_clauses, v_equivs, v_changed = _flp_and_vivify(clauses, do_flp=True)
            if v_equivs:
                for a, b in v_equivs:
                    v_clauses.append([-a, b])
                    v_clauses.append([a, -b])
            if v_changed:
                clauses = v_clauses
                continue

        break

    # Final unit prop check
    unsat, clauses = _unit_propagate(clauses)
    if unsat:
        return SimplifyResult("UNSAT", num_vars, [], recon_stack=recon)
    if not clauses:
        return SimplifyResult(
            "SAT",
            num_vars,
            [],
            model=_reconstruct_model(num_vars, {}, recon),
            recon_stack=recon,
        )

    # Compute Jeroslow-Wang scores for remaining CDCL search (keep saved phase unbiased)
    pos_jw: dict[int, float] = defaultdict(float)
    neg_jw: dict[int, float] = defaultdict(float)
    for c in clauses:
        w = 2.0 ** (-min(10, len(c)))
        for l in c:
            if l > 0:
                pos_jw[l] += w
            else:
                neg_jw[-l] += w
    init_scores: dict[int, float] = {}
    for v in range(1, num_vars + 1):
        sc = pos_jw.get(v, 0.0) + neg_jw.get(v, 0.0)
        if sc > 0.0:
            init_scores[v] = sc

    return SimplifyResult(
        "OPEN",
        num_vars,
        clauses,
        recon_stack=recon,
        init_scores=init_scores,
        init_phases=None,
    )


def reconstruct_simplified_model(
    num_vars: int,
    base_model: dict[int, bool],
    recon_stack: list[tuple[str, Any]],
) -> dict[int, bool]:
    return _reconstruct_model(num_vars, base_model, recon_stack)
