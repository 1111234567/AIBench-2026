"""Sound equisatisfiable root-level CNF preprocessor and model reconstructor for vericore.

Implements provably sound deductive formula simplifications for non-proof, non-assumption,
root-scope solves:
1. Queue-based unit propagation, tautology pruning, subsumption & self-subsuming resolution.
2. 2-SAT binary implication graph Tarjan SCC equivalence substitution + bitset DAG failed-literal
   and hyper-binary clause strengthening.
3. Exact GF(2) XOR/parity clause-group extraction and block Gauss-Jordan elimination (projecting out
   XOR-only pivot variables onto an exact reconstruction stack).
4. Exact At-Most-One (AMO) clique vs pairwise-disjoint At-Least-One (ALO) pigeonhole contradiction
   and bijection-dual strengthening.
5. SatELite Bounded Variable Elimination (BVE) and pure-literal autarky elimination with exact
   LIFO model reconstruction.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

from vericore.clauses import normalize_clause_lits
from vericore.types import lit_neg, lit_var


@dataclass
class PreprocessResult:
    status: str  # "UNSAT", "SAT", or "KERNEL"
    num_vars: int
    kernel_clauses: list[list[int]]
    fixed_units: dict[int, bool]
    recon_stack: list[tuple[Any, ...]]
    var_Activities: dict[int, float]
    preferred_phase: dict[int, bool]


def _eval_lit_dict(lit: int, assign: dict[int, bool]) -> int:
    """Return 1 if True, -1 if False, 0 if unassigned."""
    v = lit if lit > 0 else -lit
    val = assign.get(v)
    if val is None:
        return 0
    return 1 if ((lit > 0) == val) else -1


def reconstruct_model(
    num_vars: int,
    fixed_units: dict[int, bool],
    kernel_model: dict[int, bool],
    recon_stack: list[tuple[Any, ...]],
    default_polarity: bool = True,
) -> dict[int, bool]:
    model: dict[int, bool] = {}
    for v, b in kernel_model.items():
        if 1 <= v <= num_vars:
            model[v] = bool(b)
    for v, b in fixed_units.items():
        if 1 <= v <= num_vars:
            model[v] = bool(b)

    # Fill any unconstrained surviving variable before running LIFO stack
    elim_vars = {entry[1] for entry in recon_stack}
    for v in range(1, num_vars + 1):
        if v not in model and v not in elim_vars:
            model[v] = bool(default_polarity)

    # Replay LIFO reconstruction rules
    for entry in reversed(recon_stack):
        kind = entry[0]
        if kind == "pure":
            _, v, val = entry
            model[v] = bool(val)
        elif kind == "eq":
            # literal +v <-> rep_lit
            _, v, rep_lit = entry
            rv = rep_lit if rep_lit > 0 else -rep_lit
            rval = model.get(rv, default_polarity)
            model[v] = rval if rep_lit > 0 else (not rval)
        elif kind == "xor":
            # v ^ (xor of vars in mask) == rhs
            _, v, other_vars, rhs = entry
            acc = int(rhs)
            for ov in other_vars:
                if model.get(ov, default_polarity):
                    acc ^= 1
            model[v] = bool(acc)
        elif kind == "bve":
            # (v, pos_clauses_without_v): if all pos_clauses already satisfied, v=False, else v=True
            _, v, pos_tails = entry
            need_true = False
            for tail in pos_tails:
                sat = False
                for lit in tail:
                    lv = lit if lit > 0 else -lit
                    b = model.get(lv, default_polarity)
                    if (lit > 0 and b) or (lit < 0 and not b):
                        sat = True
                        break
                if not sat:
                    need_true = True
                    break
            model[v] = True if need_true else False

    for v in range(1, num_vars + 1):
        if v not in model:
            model[v] = bool(default_polarity)
    return model


def _unit_propagate_clauses(
    clauses: list[list[int]],
    units: dict[int, bool],
) -> tuple[bool, list[list[int]]]:
    """Propagate `units` across `clauses` to fixpoint. Returns `(ok, simplified_clauses)`."""
    q: deque[int] = deque(v if val else -v for v, val in units.items())
    # Fast occurrence index if large, or iterative passes while new units discovered
    cur = clauses
    while True:
        new_u = False
        nxt_clauses: list[list[int]] = []
        for cl in cur:
            sat = False
            rem: list[int] = []
            for lit in cl:
                v = lit if lit > 0 else -lit
                uval = units.get(v)
                if uval is None:
                    rem.append(lit)
                elif (lit > 0) == uval:
                    sat = True
                    break
            if sat:
                continue
            if not rem:
                return False, []
            if len(rem) == 1:
                ul = rem[0]
                uv = ul if ul > 0 else -ul
                wval = (ul > 0)
                ex = units.get(uv)
                if ex is not None:
                    if ex != wval:
                        return False, []
                else:
                    units[uv] = wval
                    new_u = True
            else:
                nxt_clauses.append(rem)
        cur = nxt_clauses
        if not new_u:
            break
    return True, cur


def _dedup_and_subsume(clauses: list[list[int]]) -> list[list[int]]:
    """Deduplicate identical clauses and perform fast bounded subsumption & self-subsumption."""
    unique_map: dict[tuple[int, ...], list[int]] = {}
    for cl in clauses:
        lits, is_taut = normalize_clause_lits(cl)
        if is_taut:
            continue
        key = tuple(sorted(lits))
        if key not in unique_map:
            unique_map[key] = lits

    all_cls = list(unique_map.values())
    if len(all_cls) > 6000:
        return all_cls

    # Sort shortest first for forward subsumption on short clauses (len <= 6)
    all_cls.sort(key=len)
    occ: dict[int, list[int]] = defaultdict(list)  # lit -> indices in kept
    kept: list[list[int]] = []
    kept_sets: list[frozenset[int]] = []

    for cl in all_cls:
        cset = frozenset(cl)
        # Check if subsumed by an existing shorter/equal clause:
        # Any subsuming clause D subseteq cset must have ALL its literals in cset,
        # so its first literal lies in cset!
        subsumed = False
        if len(cl) <= 12:
            for lit in cl:
                for k_idx in occ.get(lit, ()):
                    if len(kept[k_idx]) <= len(cl) and kept_sets[k_idx].issubset(cset):
                        subsumed = True
                        break
                if subsumed:
                    break
        if subsumed:
            continue

        # Self-subsuming resolution with existing binary clauses: if [-x, y] in kept and x in cl, y in cl -> remove x!
        if len(cl) >= 3:
            changed = True
            cur_list = list(cl)
            cur_set = set(cur_list)
            while changed and len(cur_list) >= 2:
                changed = False
                for lit in list(cur_list):
                    neg_l = -lit
                    for k_idx in occ.get(neg_l, ()):
                        kcl = kept[k_idx]
                        if len(kcl) <= len(cur_list) and len(kcl) <= 4:
                            # If all other literals of kcl are in cur_set, we can drop `lit`!
                            if all((x == neg_l or x in cur_set) for x in kcl):
                                cur_set.remove(lit)
                                cur_list.remove(lit)
                                changed = True
                                break
                    if changed:
                        break
            cl = cur_list
            cset = frozenset(cl)

        idx_new = len(kept)
        kept.append(cl)
        kept_sets.append(cset)
        # Index only clauses of length <= 5 as potential subsumers
        if len(cl) <= 5:
            occ[cl[0]].append(idx_new)
            if len(cl) <= 3:
                for lit in cl[1:]:
                    occ[lit].append(idx_new)

    return kept


def _scc_and_2sat_strengthen(
    num_vars: int,
    clauses: list[list[int]],
    units: dict[int, bool],
    recon_stack: list[tuple[Any, ...]],
) -> tuple[bool, list[list[int]], bool]:
    """Run Tarjan SCC equivalence detection + bitset 2-SAT reachability failed-literal & clause strengthening."""
    bin_clauses = [cl for cl in clauses if len(cl) == 2]
    if not bin_clauses:
        return True, clauses, False

    # Dense literal encoding over active variables appearing in binary clauses
    active_vars_set: set[int] = set()
    for a, b in bin_clauses:
        active_vars_set.add(a if a > 0 else -a)
        active_vars_set.add(b if b > 0 else -b)
    active_vars = sorted(active_vars_set)
    m = len(active_vars)
    if m == 0:
        return True, clauses, False

    v_to_i = {v: i for i, v in enumerate(active_vars)}
    n_nodes = 2 * m

    def l2n(lit: int) -> int:
        if lit > 0:
            return v_to_i[lit] << 1
        return (v_to_i[-lit] << 1) | 1

    def n2l(node: int) -> int:
        v = active_vars[node >> 1]
        return -v if (node & 1) else v

    adj: list[list[int]] = [[] for _ in range(n_nodes)]
    for a, b in bin_clauses:
        na, nb = l2n(-a), l2n(b)
        nb_neg, na_pos = l2n(-b), l2n(a)
        adj[na].append(nb)
        adj[nb_neg].append(na_pos)

    # Iterative Tarjan SCC
    index_counter = 0
    indices = [-1] * n_nodes
    lowlink = [0] * n_nodes
    on_stack = [False] * n_nodes
    tarjan_stack: list[int] = []
    scc_id = [-1] * n_nodes
    sccs: list[list[int]] = []

    for start in range(n_nodes):
        if indices[start] != -1:
            continue
        call_stack: list[tuple[int, int]] = [(start, 0)]
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        tarjan_stack.append(start)
        on_stack[start] = True

        while call_stack:
            u, ei = call_stack[-1]
            au = adj[u]
            if ei < len(au):
                call_stack[-1] = (u, ei + 1)
                w = au[ei]
                if indices[w] == -1:
                    indices[w] = lowlink[w] = index_counter
                    index_counter += 1
                    tarjan_stack.append(w)
                    on_stack[w] = True
                    call_stack.append((w, 0))
                elif on_stack[w]:
                    if indices[w] < lowlink[u]:
                        lowlink[u] = indices[w]
            else:
                call_stack.pop()
                if call_stack:
                    pu = call_stack[-1][0]
                    if lowlink[u] < lowlink[pu]:
                        lowlink[pu] = lowlink[u]
                if lowlink[u] == indices[u]:
                    comp: list[int] = []
                    cid = len(sccs)
                    while True:
                        w = tarjan_stack.pop()
                        on_stack[w] = False
                        scc_id[w] = cid
                        comp.append(w)
                        if w == u:
                            break
                    sccs.append(comp)

    # Check 2-SAT contradiction: v and -v in same SCC
    for i in range(m):
        if scc_id[2 * i] == scc_id[2 * i + 1]:
            return False, [], True

    changed = False

    # Bitset DAG reachability over SCCs (when num_sccs <= 3200 -> super fast!)
    n_sccs = len(sccs)
    failed_units: list[int] = []
    reach: list[int] | None = None
    if n_sccs <= 3200:
        scc_adj: list[set[int]] = [set() for _ in range(n_sccs)]
        for u in range(n_nodes):
            su = scc_id[u]
            for w in adj[u]:
                sw = scc_id[w]
                if su != sw:
                    scc_adj[su].add(sw)
        # Note: Tarjan outputs SCCs in REVERSE topological order (sinks first: cid=0 is sink)!
        reach = [1 << c for c in range(n_sccs)]
        for c in range(n_sccs):
            rc = reach[c]
            for nxt_c in scc_adj[c]:
                rc |= reach[nxt_c]
            reach[c] = rc

        # Failed literals: if pos_node reaches neg_node => var must be False; if neg_node reaches pos_node => var must be True!
        for i in range(m):
            sp = scc_id[2 * i]
            sn = scc_id[2 * i + 1]
            p_to_n = (reach[sp] >> sn) & 1
            n_to_p = (reach[sn] >> sp) & 1
            if p_to_n and n_to_p:
                return False, [], True
            if p_to_n:
                failed_units.append(-active_vars[i])
            elif n_to_p:
                failed_units.append(active_vars[i])

    for ul in failed_units:
        uv = ul if ul > 0 else -ul
        wval = (ul > 0)
        ex = units.get(uv)
        if ex is not None and ex != wval:
            return False, [], True
        if ex is None:
            units[uv] = wval
            changed = True

    # Build literal equivalence map from multi-node SCCs
    # Process variables in descending order so canonical rep has smallest var index
    rep_of_var: dict[int, int] = {}  # var -> rep_lit (signed, with abs(rep_lit) < var)
    for comp in sccs:
        if len(comp) <= 1:
            continue
        lits_in_comp = [n2l(nd) for nd in comp]
        # Canonical literal = one with smallest abs(var), preferring positive if tie (impossible since v,-v not in same SCC)
        best_lit = min(lits_in_comp, key=lambda x: abs(x))
        best_v = abs(best_lit)
        for lit in lits_in_comp:
            v = abs(lit)
            if v == best_v or v in units or v in rep_of_var:
                continue
            # lit <-> best_lit  ==>  +v <-> (best_lit if lit > 0 else -best_lit)
            rep_lit = best_lit if lit > 0 else -best_lit
            rep_of_var[v] = rep_lit

    if rep_of_var:
        changed = True
        # Flatten transitive chains if any
        for v in sorted(rep_of_var.keys()):
            rl = rep_of_var[v]
            rv = abs(rl)
            if rv in rep_of_var:
                sub = rep_of_var[rv]
                rep_of_var[v] = sub if rl > 0 else -sub
            # If rep variable was just assigned a unit, turn v into a unit directly!
            rl2 = rep_of_var[v]
            rv2 = abs(rl2)
            if rv2 in units:
                uval = units[rv2]
                units[v] = uval if rl2 > 0 else (not uval)
                del rep_of_var[v]
            else:
                recon_stack.append(("eq", v, rl2))

    # Rewrite and strengthen clauses using equivalences, units, and 2-SAT reachability!
    new_clauses: list[list[int]] = []
    for cl in clauses:
        rewritten: list[int] = []
        taut = False
        seen_l: set[int] = set()
        for lit in cl:
            v = lit if lit > 0 else -lit
            if v in rep_of_var:
                rl = rep_of_var[v]
                lit = rl if lit > 0 else -rl
                v = lit if lit > 0 else -lit
            if v in units:
                if (lit > 0) == units[v]:
                    taut = True
                    break
                else:
                    continue
            if -lit in seen_l:
                taut = True
                break
            if lit not in seen_l:
                seen_l.add(lit)
                rewritten.append(lit)
        if taut:
            continue
        if not rewritten:
            return False, [], True
        if len(rewritten) == 1:
            ul = rewritten[0]
            uv = abs(ul)
            wval = (ul > 0)
            if uv in units and units[uv] != wval:
                return False, [], True
            if uv not in units:
                units[uv] = wval
                changed = True
            continue

        # 2-SAT reachability strengthening on clauses of length >= 3
        if reach is not None and len(rewritten) >= 3:
            # Check if any pair (a, b) in rewritten has:
            # - (-a => b): clause is subsumed by 2-SAT (tautology under binary graph -> drop!)
            # - (a => b): literal `a` is redundant in (a v b v ...) -> remove `a`!
            mapped = [(lit, scc_id[l2n(lit)], scc_id[l2n(-lit)]) if abs(lit) in v_to_i else (lit, -1, -1) for lit in rewritten]
            sub_2sat = False
            to_drop_idx: set[int] = set()
            L_r = len(mapped)
            for i in range(L_r):
                li, si_pos, si_neg = mapped[i]
                if si_pos == -1 or i in to_drop_idx:
                    continue
                r_pos = reach[si_pos]
                r_neg = reach[si_neg]
                for j in range(L_r):
                    if i == j or j in to_drop_idx:
                        continue
                    lj, sj_pos, _ = mapped[j]
                    if sj_pos == -1:
                        continue
                    if si_neg != sj_pos and ((r_neg >> sj_pos) & 1):
                        # ~li => lj  ==>  (li v lj) holds globally!
                        sub_2sat = True
                        break
                    if si_pos != sj_pos and ((r_pos >> sj_pos) & 1):
                        # li => lj  ==>  (li v lj) <-> lj, so li can be removed!
                        to_drop_idx.add(i)
                        changed = True
                        break
                if sub_2sat:
                    break
            if sub_2sat:
                changed = True
                continue
            if to_drop_idx:
                rewritten = [rewritten[k] for k in range(L_r) if k not in to_drop_idx]
                if len(rewritten) == 1:
                    ul = rewritten[0]
                    uv = abs(ul)
                    wval = (ul > 0)
                    if uv in units and units[uv] != wval:
                        return False, [], True
                    if uv not in units:
                        units[uv] = wval
                    continue

        new_clauses.append(rewritten)

    if changed:
        ok, new_clauses = _unit_propagate_clauses(new_clauses, units)
        if not ok:
            return False, [], True
    return True, new_clauses, changed


def _extract_and_eliminate_xors(
    clauses: list[list[int]],
    units: dict[int, bool],
    recon_stack: list[tuple[Any, ...]],
) -> tuple[bool, list[list[int]], bool]:
    """Detect exact k-XOR parity groups (k in 2, 3, 4) and run block GF(2) Gauss-Jordan elimination."""
    by_vars: dict[tuple[int, ...], list[tuple[int, int]]] = defaultdict(list)
    for idx, cl in enumerate(clauses):
        k = len(cl)
        if 2 <= k <= 4:
            vset = tuple(sorted(abs(x) for x in cl))
            # Sign mask of negative literals with respect to sorted vset
            pos_map = {v: i for i, v in enumerate(vset)}
            neg_mask = 0
            for lit in cl:
                if lit < 0:
                    neg_mask |= (1 << pos_map[-lit])
            by_vars[vset].append((neg_mask, idx))

    xor_eqs: list[tuple[tuple[int, ...], int]] = []
    consumed_clause_indices: set[int] = set()

    for vset, entries in by_vars.items():
        k = len(vset)
        need = 1 << (k - 1)
        if len(entries) < need:
            continue
        even_idxs: dict[int, list[int]] = defaultdict(list)
        odd_idxs: dict[int, list[int]] = defaultdict(list)
        for nmask, cidx in entries:
            if bin(nmask).count("1") % 2 == 0:
                even_idxs[nmask].append(cidx)
            else:
                odd_idxs[nmask].append(cidx)
        has_even = (len(even_idxs) == need)
        has_odd = (len(odd_idxs) == need)
        if has_even and has_odd:
            # Both parities forbidden => immediate UNSAT!
            return False, [], True
        if has_even:
            # All weight-even assignments forbidden => sum(vars) mod 2 == 1
            xor_eqs.append((vset, 1))
            for idxs in even_idxs.values():
                consumed_clause_indices.update(idxs)
        elif has_odd:
            # All weight-odd assignments forbidden => sum(vars) mod 2 == 0
            xor_eqs.append((vset, 0))
            for idxs in odd_idxs.values():
                consumed_clause_indices.update(idxs)

    if not xor_eqs:
        return True, clauses, False

    rem_clauses = [cl for idx, cl in enumerate(clauses) if idx not in consumed_clause_indices]
    non_xor_vars: set[int] = set()
    for cl in rem_clauses:
        for lit in cl:
            non_xor_vars.add(lit if lit > 0 else -lit)

    all_xor_vars_set: set[int] = set()
    for vset, _ in xor_eqs:
        all_xor_vars_set.update(vset)

    # Order columns: XOR-only variables FIRST (so RREF isolates and eliminates them!), then shared variables!
    xor_only_vars = sorted(v for v in all_xor_vars_set if v not in non_xor_vars)
    shared_vars = sorted(v for v in all_xor_vars_set if v in non_xor_vars)
    col_vars = xor_only_vars + shared_vars
    n_xor_only = len(xor_only_vars)
    n_cols = len(col_vars)
    v_to_col = {v: c for c, v in enumerate(col_vars)}

    # Build bitset rows: bit c corresponds to col_vars[c]; bit n_cols corresponds to RHS!
    rhs_bit = 1 << n_cols
    rows: list[int] = []
    for vset, rhs in xor_eqs:
        rmask = rhs_bit if rhs else 0
        for v in vset:
            rmask ^= (1 << v_to_col[v])
        rows.append(rmask)

    # Full Gauss-Jordan RREF over GF(2)
    piv_row = 0
    piv_cols: list[int] = []
    n_rows = len(rows)
    for col in range(n_cols):
        cbit = 1 << col
        found = -1
        for r in range(piv_row, n_rows):
            if rows[r] & cbit:
                found = r
                break
        if found == -1:
            continue
        if found != piv_row:
            rows[piv_row], rows[found] = rows[found], rows[piv_row]
        prow = rows[piv_row]
        for r in range(n_rows):
            if r != piv_row and (rows[r] & cbit):
                rows[r] ^= prow
        piv_cols.append(col)
        piv_row += 1

    # Check contradiction 0 == 1 in remaining rows
    for r in range(piv_row, n_rows):
        if rows[r] == rhs_bit:
            return False, [], True

    changed = True
    eq_sub: dict[int, int] = {}
    projected_xor_clauses: list[list[int]] = []
    max_var_cur = max(all_xor_vars_set | non_xor_vars, default=0)

    # Process RREF rows:
    # 1) Rows with piv_col < n_xor_only: pivot variable is XOR-only! Completely eliminate onto recon_stack!
    # 2) Rows with piv_col >= n_xor_only: involves ONLY shared_vars! Harvest units, 2-XOR equivalences, or re-encode!
    elim_xor_rows: list[tuple[int, list[int], int]] = []
    for r_idx, pcol in enumerate(piv_cols):
        rmask = rows[r_idx]
        rhs = 1 if (rmask & rhs_bit) else 0
        body = rmask & (rhs_bit - 1)
        pvar = col_vars[pcol]

        if pcol < n_xor_only:
            other_mask = body ^ (1 << pcol)
            others = []
            mm = other_mask
            while mm:
                lsb = mm & -mm
                others.append(col_vars[lsb.bit_length() - 1])
                mm ^= lsb
            elim_xor_rows.append((pvar, others, rhs))
        else:
            # Shared-variable projected XOR constraint
            vars_in_row = []
            mm = body
            while mm:
                lsb = mm & -mm
                vars_in_row.append(col_vars[lsb.bit_length() - 1])
                mm ^= lsb
            w = len(vars_in_row)
            if w == 0:
                if rhs == 1:
                    return False, [], True
            elif w == 1:
                uv = vars_in_row[0]
                wval = bool(rhs)
                if uv in units and units[uv] != wval:
                    return False, [], True
                units[uv] = wval
            elif w == 2:
                u, v = vars_in_row[0], vars_in_row[1]
                # u ^ v == rhs  =>  v <-> (u if rhs==0 else -u)
                hi_v, lo_v = (v, u) if v > u else (u, v)
                rep_l = (-lo_v) if rhs == 1 else lo_v
                if hi_v not in eq_sub:
                    eq_sub[hi_v] = rep_l
                else:
                    # Also emit the 2 binary clauses so no constraint between two substitutions is lost!
                    if rhs == 0:
                        projected_xor_clauses.append([u, -v])
                        projected_xor_clauses.append([-u, v])
                    else:
                        projected_xor_clauses.append([u, v])
                        projected_xor_clauses.append([-u, -v])
            else:
                # Re-encode w-XOR into compact <=4-CNF clauses (if w > 4, split only if small, else keep <=4 chunks?
                # Wait: we must NOT allocate new variables beyond solver.num_vars unless tracked!
                # Even simpler: if w <= 6, direct 2^{w-1} clauses (w=3 -> 4, w=4 -> 8, w=5 -> 16, w=6 -> 32);
                # if w > 6, keep original XOR equations instead of blowing up!)
                if w <= 6:
                    for smask in range(1 << w):
                        # Forbid assignments whose parity != rhs:
                        # A clause with negative-mask `smask` forbids the assignment where bit i == ((smask>>i)&1),
                        # which has popcount(smask) ones!
                        if (bin(smask).count("1") & 1) != rhs:
                            cl_x = [(-vars_in_row[i] if ((smask >> i) & 1) else vars_in_row[i]) for i in range(w)]
                            projected_xor_clauses.append(cl_x)
                else:
                    # Very wide projected XOR without helper vars: abort XOR replacement to avoid exponential blowup,
                    # keeping ONLY discovered units & 2-XOR equivalences on the original clauses!
                    ok_fb, fb_cls = _unit_propagate_clauses(clauses, units)
                    return ok_fb, fb_cls, bool(units)

    # Push eq_sub first (inner), and elim_xor_rows BEFORE eq_sub on stack so LIFO reconstructs eq_sub BEFORE elim_xor_rows!
    for pvar, others, rhs in elim_xor_rows:
        recon_stack.append(("xor", pvar, others, rhs))

    if eq_sub:
        for v in sorted(eq_sub.keys()):
            rl = eq_sub[v]
            rv = abs(rl)
            if rv in eq_sub:
                sub = eq_sub[rv]
                eq_sub[v] = sub if rl > 0 else -sub
            rl2 = eq_sub[v]
            rv2 = abs(rl2)
            if rv2 in units:
                units[v] = units[rv2] if rl2 > 0 else (not units[rv2])
                del eq_sub[v]
            else:
                recon_stack.append(("eq", v, rl2))

    combined = rem_clauses + projected_xor_clauses
    if eq_sub:
        rewritten_all: list[list[int]] = []
        for cl in combined:
            nlits = [
                (eq_sub[abs(l)] if l > 0 else -eq_sub[abs(l)]) if abs(l) in eq_sub else l
                for l in cl
            ]
            norm_l, is_taut = normalize_clause_lits(nlits)
            if not is_taut:
                if not norm_l:
                    return False, [], True
                rewritten_all.append(norm_l)
        combined = rewritten_all

    ok, combined = _unit_propagate_clauses(combined, units)
    if not ok:
        return False, [], True
    return True, combined, changed


def _check_amo_alo_pigeonhole(
    clauses: list[list[int]],
    units: dict[int, bool],
) -> tuple[bool, list[list[int]], bool]:
    """Sound At-Most-One (AMO) clique vs pairwise-disjoint At-Least-One (ALO) cardinality check & dual strengthening."""
    bin_clauses = [cl for cl in clauses if len(cl) == 2]
    long_clauses = [cl for cl in clauses if 2 <= len(cl) <= 16]
    if len(bin_clauses) < 6 or len(long_clauses) < 3:
        return True, clauses, False

    # Incompatibility graph: edge (x, y) iff [-x, -y] is in clauses (meaning x and y cannot both be True)
    incomp: dict[int, set[int]] = defaultdict(set)
    for a, b in bin_clauses:
        la, lb = -a, -b
        incomp[la].add(lb)
        incomp[lb].add(la)

    if not incomp:
        return True, clauses, False

    # Find maximal sets of pairwise-disjoint ALO clauses whose literals have high incompatibility degree!
    cand_alos = [cl for cl in clauses if len(cl) >= 3 and all(lit in incomp for lit in cl)]
    if len(cand_alos) < 3:
        return True, clauses, False

    # Try two greedy orderings of candidate ALO clauses (shortest first, and most-constrained first)
    added_clauses: list[list[int]] = []
    changed = False

    for sort_mode in (0, 1):
        ordered = sorted(
            cand_alos,
            key=(lambda c: (len(c), -sum(len(incomp[x]) for x in c)))
            if sort_mode == 0
            else (lambda c: (-sum(len(incomp[x]) for x in c) / len(c), len(c))),
        )
        disjoint_alos: list[list[int]] = []
        used_lits: set[int] = set()
        for cl in ordered:
            # Disjoint literal sets (and no complementary literals inside U so sum_{x in U} 1[x] >= p holds strictly!)
            if any((x in used_lits or -x in used_lits) for x in cl):
                continue
            disjoint_alos.append(cl)
            used_lits.update(cl)

        p = len(disjoint_alos)
        if p < 3:
            continue

        # Partition `used_lits` into AMO cliques (every pair in a clique has an incompatibility edge => sum <= 1)!
        # Order literals by descending degree inside `used_lits`
        u_list = sorted(used_lits, key=lambda x: -len(incomp[x] & used_lits))
        cliques: list[list[int]] = []
        for lit in u_list:
            nb = incomp[lit]
            placed = False
            # Prefer clique that grows largest / tightest fit
            for cq in cliques:
                if all(member in nb for member in cq):
                    cq.append(lit)
                    placed = True
                    break
            if not placed:
                cliques.append([lit])

        q = len(cliques)
        if q < p:
            # Mathematical proof of UNSAT: p <= sum_{x in U} 1[x] <= q < p!
            return False, [], True

        if q == p:
            # Exact bijection! Every clique K_j has sum == 1 AND every ALO A_i has sum == 1!
            for cq in cliques:
                if len(cq) == 1:
                    ul = cq[0]
                    uv = abs(ul)
                    wval = (ul > 0)
                    if uv in units and units[uv] != wval:
                        return False, [], True
                    if uv not in units:
                        units[uv] = wval
                        changed = True
                elif len(cq) <= 12:
                    added_clauses.append(list(cq))
            for alo in disjoint_alos:
                if len(alo) <= 10:
                    for i in range(len(alo)):
                        for j in range(i + 1, len(alo)):
                            if alo[j] not in incomp[alo[i]]:
                                added_clauses.append([-alo[i], -alo[j]])
                                incomp[alo[i]].add(alo[j])
                                incomp[alo[j]].add(alo[i])
                                changed = True
            break

    if added_clauses or changed:
        all_c = clauses + added_clauses
        ok, all_c = _unit_propagate_clauses(all_c, units)
        if not ok:
            return False, [], True
        return True, _dedup_and_subsume(all_c), True

    return True, clauses, False


def _bve_and_pure_eliminate(
    clauses: list[list[int]],
    units: dict[int, bool],
    recon_stack: list[tuple[Any, ...]],
) -> tuple[bool, list[list[int]], bool]:
    """Perform pure-literal autarky elimination and SatELite Bounded Variable Elimination (BVE)."""
    if len(clauses) > 5000:
        return True, clauses, False

    active: list[list[int] | None] = [list(cl) for cl in clauses]
    pos_occ: dict[int, set[int]] = defaultdict(set)
    neg_occ: dict[int, set[int]] = defaultdict(set)
    all_vars: set[int] = set()

    for idx, cl in enumerate(active):
        assert cl is not None
        for lit in cl:
            if lit > 0:
                pos_occ[lit].add(idx)
                all_vars.add(lit)
            else:
                neg_occ[-lit].add(idx)
                all_vars.add(-lit)

    changed = False
    eliminated: set[int] = set()

    # 1. Pure literal loop
    pure_q: deque[int] = deque(
        v for v in sorted(all_vars) if len(pos_occ[v]) == 0 or len(neg_occ[v]) == 0
    )
    while pure_q:
        v = pure_q.popleft()
        if v in eliminated or v in units:
            continue
        p_set = pos_occ[v]
        n_set = neg_occ[v]
        if len(p_set) > 0 and len(n_set) > 0:
            continue
        if len(p_set) == 0 and len(n_set) == 0:
            eliminated.add(v)
            continue
        val = True if len(p_set) > 0 else False
        recon_stack.append(("pure", v, val))
        eliminated.add(v)
        changed = True
        target_idxs = list(p_set if val else n_set)
        for cidx in target_idxs:
            cl = active[cidx]
            if cl is None:
                continue
            active[cidx] = None
            for lit in cl:
                lv = lit if lit > 0 else -lit
                if lit > 0:
                    pos_occ[lv].discard(cidx)
                else:
                    neg_occ[lv].discard(cidx)
                if lv not in eliminated and (len(pos_occ[lv]) == 0 or len(neg_occ[lv]) == 0):
                    pure_q.append(lv)

    # 2. Bounded Variable Elimination (BVE)
    cand_vars = sorted(
        (v for v in all_vars if v not in eliminated and v not in units),
        key=lambda v: len(pos_occ[v]) * len(neg_occ[v]),
    )

    for v in cand_vars:
        if v in eliminated or v in units:
            continue
        p_idxs = list(pos_occ[v])
        n_idxs = list(neg_occ[v])
        np_c, nn_c = len(p_idxs), len(n_idxs)
        if np_c == 0 or nn_c == 0:
            val = True if np_c > 0 else False
            recon_stack.append(("pure", v, val))
            eliminated.add(v)
            changed = True
            for cidx in (p_idxs if val else n_idxs):
                cl = active[cidx]
                if cl is not None:
                    active[cidx] = None
                    for lit in cl:
                        if lit > 0:
                            pos_occ[lit].discard(cidx)
                        else:
                            neg_occ[-lit].discard(cidx)
            continue

        if np_c > 8 or nn_c > 8 or (np_c * nn_c) > 42:
            continue

        p_tails = [[x for x in active[i] if x != v] for i in p_idxs if active[i] is not None]  # type: ignore[union-attr]
        n_tails = [[x for x in active[i] if x != -v] for i in n_idxs if active[i] is not None]  # type: ignore[union-attr]
        old_count = len(p_tails) + len(n_tails)
        slack = 2 if (np_c <= 6 and nn_c <= 6) else 0

        resolvents_map: dict[tuple[int, ...], list[int]] = {}
        too_big = False
        for pt in p_tails:
            for nt in n_tails:
                merged, is_taut = normalize_clause_lits(pt + nt)
                if is_taut:
                    continue
                if len(merged) > 12:
                    too_big = True
                    break
                key = tuple(sorted(merged))
                if key not in resolvents_map:
                    resolvents_map[key] = merged
                    if len(resolvents_map) > old_count + slack:
                        too_big = True
                        break
            if too_big:
                break

        if too_big:
            continue
        resolvents = list(resolvents_map.values())

        # Accept elimination of v!
        recon_stack.append(("bve", v, p_tails))
        eliminated.add(v)
        changed = True

        for cidx in p_idxs + n_idxs:
            cl = active[cidx]
            if cl is not None:
                active[cidx] = None
                for lit in cl:
                    if lit > 0:
                        pos_occ[lit].discard(cidx)
                    else:
                        neg_occ[-lit].discard(cidx)

        for res_cl in resolvents:
            if len(res_cl) == 0:
                return False, [], True
            if len(res_cl) == 1:
                ul = res_cl[0]
                uv = abs(ul)
                wval = (ul > 0)
                if uv in units and units[uv] != wval:
                    return False, [], True
                units[uv] = wval
                continue
            new_idx = len(active)
            active.append(res_cl)
            for lit in res_cl:
                if lit > 0:
                    pos_occ[lit].add(new_idx)
                else:
                    neg_occ[-lit].add(new_idx)

    surv = [cl for cl in active if cl is not None]
    if units:
        ok, surv = _unit_propagate_clauses(surv, units)
        if not ok:
            return False, [], True
    return True, surv, changed


def _walksat_phase_hint(
    clauses: list[list[int]],
    init_phase: dict[int, bool],
    max_flips: int = 450,
) -> dict[int, bool]:
    """Deterministic ProbSAT/WalkSAT local-search polarity seeding (pure phase hint for CDCL)."""
    if not clauses or len(clauses) > 2500:
        return init_phase
    import random

    rng = random.Random(24933)
    phase = dict(init_phase)
    pos_occ: dict[int, list[int]] = defaultdict(list)
    neg_occ: dict[int, list[int]] = defaultdict(list)
    for ci, cl in enumerate(clauses):
        for lit in cl:
            v = lit if lit > 0 else -lit
            if v not in phase:
                phase[v] = True
            if lit > 0:
                pos_occ[v].append(ci)
            else:
                neg_occ[v].append(ci)

    m = len(clauses)
    sat_cnt = [0] * m
    unsat_list: list[int] = []
    in_unsat = [False] * m
    for ci, cl in enumerate(clauses):
        sc = 0
        for lit in cl:
            v = lit if lit > 0 else -lit
            if (lit > 0) == phase[v]:
                sc += 1
        sat_cnt[ci] = sc
        if sc == 0:
            unsat_list.append(ci)
            in_unsat[ci] = True

    best_phase = dict(phase)
    best_unsat = len(unsat_list)
    if best_unsat == 0:
        return best_phase

    for _ in range(max_flips):
        if not unsat_list:
            return dict(phase)
        # Compact lazy unsat_list occasionally
        ci = unsat_list[rng.randrange(len(unsat_list))]
        while sat_cnt[ci] > 0:
            in_unsat[ci] = False
            unsat_list.remove(ci)
            if not unsat_list:
                return dict(phase)
            ci = unsat_list[rng.randrange(len(unsat_list))]

        cl = clauses[ci]
        # Pick variable in cl minimizing break-count (clauses dropping from sat_cnt==1 to 0)
        if rng.random() < 0.30:
            pick_lit = cl[rng.randrange(len(cl))]
            flip_v = pick_lit if pick_lit > 0 else -pick_lit
        else:
            best_brk = 10**9
            flip_v = abs(cl[0])
            for lit in cl:
                v = lit if lit > 0 else -lit
                cur_true_occ = pos_occ[v] if phase[v] else neg_occ[v]
                brk = 0
                for oci in cur_true_occ:
                    if sat_cnt[oci] == 1:
                        brk += 1
                        if brk >= best_brk:
                            break
                if brk < best_brk:
                    best_brk = brk
                    flip_v = v

        old_val = phase[flip_v]
        phase[flip_v] = not old_val
        losing = pos_occ[flip_v] if old_val else neg_occ[flip_v]
        gaining = neg_occ[flip_v] if old_val else pos_occ[flip_v]
        for oci in losing:
            sat_cnt[oci] -= 1
            if sat_cnt[oci] == 0 and not in_unsat[oci]:
                in_unsat[oci] = True
                unsat_list.append(oci)
        for oci in gaining:
            sat_cnt[oci] += 1

        cur_u = sum(1 for x in unsat_list if sat_cnt[x] == 0)
        if cur_u < best_unsat:
            best_unsat = cur_u
            best_phase = dict(phase)
            if best_unsat == 0:
                return best_phase

    return best_phase


def preprocess_root_formula(
    num_vars: int,
    orig_clauses: list[list[int]],
    level0_lits: list[int],
) -> PreprocessResult:
    units: dict[int, bool] = {}
    for lit in level0_lits:
        v = lit if lit > 0 else -lit
        wval = (lit > 0)
        if v in units and units[v] != wval:
            return PreprocessResult("UNSAT", num_vars, [], {}, [], {}, {})
        units[v] = wval

    recon_stack: list[tuple[Any, ...]] = []
    ok, cur = _unit_propagate_clauses(orig_clauses, units)
    if not ok:
        return PreprocessResult("UNSAT", num_vars, [], units, recon_stack, {}, {})
    cur = _dedup_and_subsume(cur)

    for _ in range(3):
        if not cur:
            break
        any_chg = False

        ok, cur, c1 = _scc_and_2sat_strengthen(num_vars, cur, units, recon_stack)
        if not ok:
            return PreprocessResult("UNSAT", num_vars, [], units, recon_stack, {}, {})
        any_chg = any_chg or c1

        ok, cur, c2 = _extract_and_eliminate_xors(cur, units, recon_stack)
        if not ok:
            return PreprocessResult("UNSAT", num_vars, [], units, recon_stack, {}, {})
        any_chg = any_chg or c2

        ok, cur, c3 = _check_amo_alo_pigeonhole(cur, units)
        if not ok:
            return PreprocessResult("UNSAT", num_vars, [], units, recon_stack, {}, {})
        any_chg = any_chg or c3

        ok, cur, c4 = _bve_and_pure_eliminate(cur, units, recon_stack)
        if not ok:
            return PreprocessResult("UNSAT", num_vars, [], units, recon_stack, {}, {})
        any_chg = any_chg or c4

        if any_chg:
            cur = _dedup_and_subsume(cur)
        else:
            break

    if not cur:
        return PreprocessResult("SAT", num_vars, [], units, recon_stack, {}, {})

    # Compute Jeroslow-Wang initial variable activities and polarity hints on surviving kernel!
    pos_jw: dict[int, float] = defaultdict(float)
    neg_jw: dict[int, float] = defaultdict(float)
    for cl in cur:
        w = 2.0 ** (-min(12, len(cl)))
        for lit in cl:
            if lit > 0:
                pos_jw[lit] += w
            else:
                neg_jw[-lit] += w

    activities: dict[int, float] = {}
    pref_phase: dict[int, bool] = {}
    for v in set(pos_jw.keys()) | set(neg_jw.keys()):
        pw, nw = pos_jw[v], neg_jw[v]
        activities[v] = (pw + nw) * 1e-3
        pref_phase[v] = (pw >= nw)

    pref_phase = _walksat_phase_hint(cur, pref_phase, max_flips=2200)

    return PreprocessResult("KERNEL", num_vars, cur, units, recon_stack, activities, pref_phase)
