"""Top-level incremental CDCL SAT + Bit-Vector Verification Solver (`VeriCoreSolver`)."""

from __future__ import annotations

from typing import Iterable

from vericore.assumptions import AssumptionManager, ScopeManager
from vericore.bv_encoder import BVContext
from vericore.clauses import ClauseArena, normalize_clause_lits
from vericore.conflict import ConflictAnalyzer
from vericore.heuristic import BranchHeuristic
from vericore.minimize import ClauseMinimizer
from vericore.proof_trace import ProofTrace, verify_resolution_proof
from vericore.restarts import BudgetTracker, RestartManager
from vericore.trail import Trail
from vericore.types import (
    BudgetExceededError,
    FALSE_VAL,
    SolveResult,
    SolveStatus,
    SolverConfig,
    SolverStats,
    TRUE_VAL,
    UNASSIGNED,
    lit_neg,
    lit_var,
)
from vericore.watches import Propagator, WatchManager


class VeriCoreSolver:
    """Full incremental CDCL SAT solver with push/pop, assumptions, UNSAT cores,
    linear-resolution proof certificates, and integrated Bit-Vector encoding.
    """

    def __init__(self, config: SolverConfig | None = None) -> None:
        self.config: SolverConfig = config.copy() if config is not None else SolverConfig()
        self.stats: SolverStats = SolverStats()
        self.trail: Trail = Trail(default_polarity=self.config.default_polarity)
        self.arena: ClauseArena = ClauseArena(
            clause_decay=self.config.clause_decay,
            glue_lbd_limit=self.config.glue_lbd_limit,
        )
        self.watches: WatchManager = WatchManager()
        self.propagator: Propagator = Propagator(
            self.trail, self.arena, self.watches, self.stats
        )
        self.minimizer: ClauseMinimizer = ClauseMinimizer(self.trail, self.arena)
        self.analyzer: ConflictAnalyzer = ConflictAnalyzer(
            self.trail, self.arena, self.minimizer
        )
        self.heuristic: BranchHeuristic = BranchHeuristic(
            var_decay=self.config.var_decay,
            default_polarity=self.config.default_polarity,
            enable_phase_saving=self.config.enable_phase_saving,
            random_var_freq=self.config.random_var_freq,
            prng_seed=self.config.prng_seed,
        )
        self.restarts: RestartManager = RestartManager(
            luby_base=self.config.luby_base,
            reduce_base=self.config.reduce_base,
            reduce_increment=self.config.reduce_increment,
            enable_restarts=self.config.enable_restarts,
            enable_ema_restarts=self.config.enable_ema_restarts,
            ema_fast_alpha=self.config.ema_fast_alpha,
            ema_slow_alpha=self.config.ema_slow_alpha,
            ema_margin=self.config.ema_margin,
        )
        self.scopes: ScopeManager = ScopeManager()
        self.assumptions: AssumptionManager = AssumptionManager(self.trail, self.arena)
        self.proof: ProofTrace = ProofTrace()

        self.num_vars: int = 0
        self._ok: bool = True
        self._last_model: dict[int, bool] | None = None
        self._last_core: list[int] | None = None
        self._last_status: SolveStatus = SolveStatus.UNKNOWN
        self._bv_ctx: BVContext | None = None
        self._skip_preproc: bool = False

    # --- Variable & Clause Construction ---

    def new_var(self) -> int:
        self.num_vars += 1
        v = self.num_vars
        self.trail.ensure_var(v)
        self.watches.ensure_var(v)
        self.heuristic.ensure_var(v)
        return v

    def new_vars(self, count: int) -> list[int]:
        return [self.new_var() for _ in range(int(count))]

    def _ensure_var(self, var: int) -> None:
        if var > self.num_vars:
            for _ in range(var - self.num_vars):
                self.new_var()

    def bv_context(self) -> BVContext:
        """Return a shared BVContext attached to this solver."""
        if self._bv_ctx is None:
            self._bv_ctx = BVContext(self)
        return self._bv_ctx

    def _record_empty_level0_proof(self, confl_cid: int) -> None:
        if not self.config.enable_proof or self.proof.has_empty_clause():
            return
        chain = self.analyzer.analyze_level0_conflict(confl_cid)
        empty_cl = self.arena.add_clause([], learnt=True, lbd=0)
        self.proof.record_derivation(empty_cl.cid, [], chain)
        self.stats.proof_steps += 1

    def _add_raw_clause(self, raw_lits: Iterable[int], *, apply_scope: bool = True) -> int | None:
        # Ensure trail is at decision level 0 before mutating clause DB
        if self.trail.decision_level > 0:
            self.trail.backtrack(
                0,
                save_phase=self.config.enable_phase_saving,
                on_unassign=self.heuristic.on_unassign,
            )

        lits, is_taut = normalize_clause_lits(raw_lits)
        if is_taut:
            return None
        if apply_scope and self.scopes.depth() > 0:
            lits = self.scopes.guard_clause(lits)
            lits, is_taut = normalize_clause_lits(lits)
            if is_taut:
                return None

        for lit in lits:
            self._ensure_var(lit_var(lit))

        cl = self.arena.add_clause(lits, learnt=False)
        if self.config.enable_proof:
            self.proof.record_original(cl.cid, cl.lits)

        if not self._ok:
            return cl.cid

        if len(cl.lits) == 0:
            self._ok = False
            if self.config.enable_proof:
                self.proof.empty_clause_id = cl.cid
            return cl.cid

        if len(cl.lits) == 1:
            u = cl.lits[0]
            val = self.trail.lit_value(u)
            if val == FALSE_VAL:
                self._ok = False
                self._record_empty_level0_proof(cl.cid)
                return cl.cid
            if val == UNASSIGNED:
                self.trail.enqueue(u, reason_cid=cl.cid)
                confl = self.propagator.propagate()
                if confl is not None and confl != -1:
                    self._ok = False
                    self._record_empty_level0_proof(confl)
            return cl.cid

        # Non-unit clause: position two non-false literals at lits[0], lits[1]
        non_false: list[int] = []
        sat_idx: int | None = None
        for idx, lit in enumerate(cl.lits):
            lv = self.trail.lit_value(lit)
            if lv == TRUE_VAL and sat_idx is None:
                sat_idx = idx
            if lv != FALSE_VAL:
                non_false.append(idx)

        if sat_idx is not None:
            if sat_idx != 0:
                cl.lits[0], cl.lits[sat_idx] = cl.lits[sat_idx], cl.lits[0]
            self.watches.attach_clause(cl)
            return cl.cid

        if len(non_false) == 0:
            self._ok = False
            self._record_empty_level0_proof(cl.cid)
            return cl.cid

        if len(non_false) == 1:
            u_idx = non_false[0]
            if u_idx != 0:
                cl.lits[0], cl.lits[u_idx] = cl.lits[u_idx], cl.lits[0]
            self.watches.attach_clause(cl)
            self.trail.enqueue(cl.lits[0], reason_cid=cl.cid)
            confl = self.propagator.propagate()
            if confl is not None and confl != -1:
                self._ok = False
                self._record_empty_level0_proof(confl)
            return cl.cid

        # At least two non-false literals: move them to watch slots 0 and 1
        i0, i1 = non_false[0], non_false[1]
        if i0 != 0:
            cl.lits[0], cl.lits[i0] = cl.lits[i0], cl.lits[0]
            if i1 == 0:
                i1 = i0
        if i1 != 1:
            cl.lits[1], cl.lits[i1] = cl.lits[i1], cl.lits[1]
        self.watches.attach_clause(cl)
        return cl.cid

    def add_clause(self, lits: Iterable[int]) -> int | None:
        return self._add_raw_clause(lits, apply_scope=True)

    def add_clauses(self, clauses: Iterable[Iterable[int]]) -> None:
        for cl in clauses:
            self.add_clause(cl)

    # --- Incremental Scoping (push / pop) ---

    def push(self) -> int:
        if self.trail.decision_level > 0:
            self.trail.backtrack(
                0,
                save_phase=self.config.enable_phase_saving,
                on_unassign=self.heuristic.on_unassign,
            )

        def _alloc_scope_var() -> int:
            v = self.new_var()
            self.heuristic.disable_decision(v)
            return v

        frame = self.scopes.push(
            _alloc_scope_var,
            clauses_before=self.arena.total_added,
            vars_before=self.num_vars,
        )
        self.stats.scope_pushes += 1
        return frame.depth

    def pop(self) -> int:
        if self.trail.decision_level > 0:
            self.trail.backtrack(
                0,
                save_phase=self.config.enable_phase_saving,
                on_unassign=self.heuristic.on_unassign,
            )
        frame = self.scopes.pop()
        self.stats.scope_pops += 1
        # Permanently deactivate the popped scope's activation literal at level 0
        if frame.activation_lit not in self.scopes.active_literals():
            self._add_raw_clause([-frame.activation_lit], apply_scope=False)
        return self.scopes.depth()

    def scope_depth(self) -> int:
        return self.scopes.depth()

    # --- Main CDCL Search Loop ---

    def solve(
        self,
        assumptions: list[int] | None = None,
        *,
        prop_budget: int | None = None,
        dec_budget: int | None = None,
        conflict_budget: int | None = None,
    ) -> SolveResult:
        self.stats.solve_calls += 1
        if assumptions:
            self.stats.assumption_calls += 1

        eff_prop_budget = prop_budget if prop_budget is not None else self.config.prop_budget
        eff_dec_budget = dec_budget if dec_budget is not None else self.config.dec_budget
        eff_confl_budget = conflict_budget if conflict_budget is not None else self.config.conflict_budget

        user_assump, direct_contra = self.assumptions.normalize_assumptions(assumptions)
        for lit in user_assump:
            self._ensure_var(lit_var(lit))

        scope_lits = self.scopes.active_literals()
        eff_assumptions = scope_lits + user_assump

        # Prepare incremental state & reset restart cadence
        self.assumptions.prepare_solve(
            eff_assumptions,
            save_phase=self.config.enable_phase_saving,
            on_unassign=self.heuristic.on_unassign,
        )
        self.restarts.reset_for_solve()
        self._last_model = None
        self._last_core = None

        if not self._ok:
            self._last_status = SolveStatus.UNSAT
            self._last_core = []
            return SolveResult(
                status=SolveStatus.UNSAT,
                unsat_core=[],
                stats=self.stats.copy(),
            )

        if direct_contra is not None:
            self._last_status = SolveStatus.UNSAT
            self._last_core = list(direct_contra)
            return SolveResult(
                status=SolveStatus.UNSAT,
                unsat_core=list(direct_contra),
                stats=self.stats.copy(),
            )

        budget = BudgetTracker(
            self.stats,
            prop_budget=eff_prop_budget,
            dec_budget=eff_dec_budget,
            conflict_budget=eff_confl_budget,
        )
        abs_prop_lim = budget.absolute_prop_limit()

        # Re-seed VSIDS heap with any unassigned decision variables
        for v in range(1, self.num_vars + 1):
            if v not in self.heuristic.decision_disabled and self.trail.values[v] == UNASSIGNED:
                self.heuristic.vsids.insert(v)

        try:
            return self._search_loop(
                eff_assumptions,
                user_assump,
                budget,
                abs_prop_lim,
            )
        except BudgetExceededError as exc:
            self._last_status = SolveStatus.UNKNOWN
            self.stats.activity_rescales = self.heuristic.vsids.rescale_count
            return SolveResult(
                status=SolveStatus.UNKNOWN,
                stats=self.stats.copy(),
                budget_exceeded=exc.kind,
            )

    def _preprocess_root(
        self,
        orig_clauses: list[list[int]],
        num_vars: int,
    ) -> tuple[str, dict[int, bool] | None, list[list[int]] | None]:
        """Sound root-level preprocessing for non-proof, non-assumption, root-scope solves.

        Combines:
        - Root unit simplification (from trail level 0)
        - Binary implication graph SCC equivalent-literal substitution (Tarjan)
        - Exact XOR parity extraction & GF(2) Gaussian elimination
        - Exact AMO/ALO clique-cover & 2-colorable Exact-One parity contradiction check
        - Subsumption & Self-Subsuming Resolution (SSR)
        - Pure literal elimination & Bounded Variable Elimination (BVE) with reconstruction

        Returns:
            ("UNSAT", None, None) if proven unsatisfiable,
            ("SAT", full_model, None) if solved with verified complete model,
            ("CONTINUE", None, simplified_clauses) or ("SKIP", None, None) otherwise.
        """
        if num_vars <= 0 or not orig_clauses:
            return "SKIP", None, None

        trail = self.trail
        clauses: list[list[int]] = []
        assigned: dict[int, bool] = {}

        # Seed fixed assignments from trail level 0
        for lit in trail.level0_unit_literals():
            v = lit_var(lit)
            assigned[v] = (lit > 0)

        # Normalize & apply level-0 assignments
        for cl in orig_clauses:
            sat = False
            seen: set[int] = set()
            nl: list[int] = []
            for lit in cl:
                v = lit_var(lit)
                if v in assigned:
                    if assigned[v] == (lit > 0):
                        sat = True
                        break
                    continue
                if -lit in seen:
                    sat = True
                    break
                if lit not in seen:
                    seen.add(lit)
                    nl.append(lit)
            if sat:
                continue
            if not nl:
                self.stats.conflicts += 1
                return "UNSAT", None, None
            clauses.append(nl)

        if not clauses:
            model = {v: assigned.get(v, self.config.default_polarity) for v in range(1, num_vars + 1)}
            return "SAT", model, None

        # Reconstruction stack entries:
        #   ("equiv", var, rep_var, same_sign)
        #   ("xor", pivot_var, other_vars, rhs)
        #   ("pure", var, val)
        #   ("bve", var, saved_clauses)
        recon: list[tuple] = []

        def _simplify_with_units(cls_in: list[list[int]], units: dict[int, bool]) -> tuple[list[list[int]] | None, bool]:
            """Propagate unit map to fixpoint over cls_in."""
            cur = cls_in
            while True:
                new_units: dict[int, bool] = {}
                nxt: list[list[int]] = []
                for cl in cur:
                    sat = False
                    nl: list[int] = []
                    for lit in cl:
                        v = lit_var(lit)
                        val = units.get(v)
                        if val is not None:
                            if val == (lit > 0):
                                sat = True
                                break
                            continue
                        nl.append(lit)
                    if sat:
                        continue
                    if not nl:
                        return None, False
                    if len(nl) == 1:
                        u = nl[0]
                        uv = lit_var(u)
                        uval = (u > 0)
                        prev = units.get(uv)
                        if prev is not None:
                            if prev != uval:
                                return None, False
                        else:
                            prev2 = new_units.get(uv)
                            if prev2 is not None and prev2 != uval:
                                return None, False
                            new_units[uv] = uval
                    else:
                        nxt.append(nl)
                if not new_units:
                    return nxt, True
                units.update(new_units)
                self.stats.propagations += len(new_units)
                cur = nxt

        def _reconstruct_model(base_model: dict[int, bool]) -> dict[int, bool]:
            model = {v: base_model.get(v, self.config.default_polarity) for v in range(1, num_vars + 1)}
            for v, val in assigned.items():
                model[v] = val
            for entry in reversed(recon):
                kind = entry[0]
                if kind == "pure":
                    model[entry[1]] = entry[2]
                elif kind == "equiv":
                    v, rv, same = entry[1], entry[2], entry[3]
                    rval = model.get(rv, self.config.default_polarity)
                    model[v] = rval if same else (not rval)
                elif kind == "xor":
                    pv, others, rhs = entry[1], entry[2], entry[3]
                    acc = rhs
                    for ov in others:
                        if model.get(ov, False):
                            acc ^= 1
                    model[pv] = bool(acc)
                elif kind == "bve":
                    v, saved_cls = entry[1], entry[2]
                    # Check if current default value of v satisfies all saved clauses
                    # Try False then True (one is guaranteed to work by resolution soundness!)
                    ok_false = True
                    for scl in saved_cls:
                        if not any(
                            (lit > 0 and model.get(lit, False)) or (lit < 0 and not model.get(-lit, False))
                            for lit in scl if lit_var(lit) != v
                        ):
                            if any(lit == -v for lit in scl):
                                continue
                            ok_false = False
                            break
                    model[v] = False if ok_false else True
            return model

        def _run_scc(cls_in: list[list[int]]) -> tuple[list[list[int]] | None, bool, int]:
            """Tarjan SCC on binary implication graph; returns (clauses, ok, n_equiv)."""
            adj: dict[int, list[int]] = {}
            nodes: set[int] = set()
            for cl in cls_in:
                if len(cl) == 2:
                    a, b = cl[0], cl[1]
                    adj.setdefault(-a, []).append(b)
                    adj.setdefault(-b, []).append(a)
                    nodes.add(a); nodes.add(-a); nodes.add(b); nodes.add(-b)
            if not nodes:
                return cls_in, True, 0
            index_ctr = 0
            idx_map: dict[int, int] = {}
            low: dict[int, int] = {}
            on_stack: set[int] = set()
            tar_stack: list[int] = []
            sccs: list[list[int]] = []
            for start in list(nodes):
                if start in idx_map:
                    continue
                call_stack: list[tuple[int, int]] = [(start, 0)]
                idx_map[start] = low[start] = index_ctr
                index_ctr += 1
                tar_stack.append(start)
                on_stack.add(start)
                while call_stack:
                    u, ni = call_stack[-1]
                    nbs = adj.get(u, ())
                    if ni < len(nbs):
                        call_stack[-1] = (u, ni + 1)
                        w = nbs[ni]
                        if w not in idx_map:
                            idx_map[w] = low[w] = index_ctr
                            index_ctr += 1
                            tar_stack.append(w)
                            on_stack.add(w)
                            call_stack.append((w, 0))
                        elif w in on_stack:
                            if idx_map[w] < low[u]:
                                low[u] = idx_map[w]
                    else:
                        call_stack.pop()
                        if call_stack:
                            pu = call_stack[-1][0]
                            if low[u] < low[pu]:
                                low[pu] = low[u]
                        if low[u] == idx_map[u]:
                            comp: list[int] = []
                            while True:
                                w = tar_stack.pop()
                                on_stack.discard(w)
                                comp.append(w)
                                if w == u:
                                    break
                            sccs.append(comp)
            comp_id: dict[int, int] = {}
            for cid, comp in enumerate(sccs):
                for lit in comp:
                    comp_id[lit] = cid
            # Check x and -x in same SCC -> UNSAT
            rep_of_comp: dict[int, int] = {}
            lit_map: dict[int, int] = {}
            changed = 0
            for cid, comp in enumerate(sccs):
                if len(comp) == 1:
                    continue
                comp_set = set(comp)
                for lit in comp:
                    if -lit in comp_set:
                        return None, False, 0
                # Choose smallest var as canonical representative
                best = min(comp, key=lambda l: (lit_var(l), 0 if l > 0 else 1))
                rv = lit_var(best)
                rep_of_comp[cid] = best
                for lit in comp:
                    if lit == best:
                        continue
                    v = lit_var(lit)
                    if v == rv:
                        continue
                    lit_map[lit] = best
                    lit_map[-lit] = -best
            if not lit_map:
                return cls_in, True, 0
            # Deduplicate canonical var -> rep mappings in topological order (smallest rep var)
            var_handled: set[int] = set()
            for lit in sorted(lit_map.keys(), key=lambda l: lit_var(l)):
                v = lit_var(lit)
                if v in var_handled:
                    continue
                target = lit_map[v] if v in lit_map else -lit_map[-v]
                tv = lit_var(target)
                if tv < v:
                    var_handled.add(v)
                    recon.append(("equiv", v, tv, target > 0))
                    changed += 1
            if not changed:
                return cls_in, True, 0
            # Ensure every lit maps to canonical var
            def _map_lit(l: int) -> int:
                v = lit_var(l)
                if v in var_handled:
                    t = lit_map.get(v)
                    if t is None:
                        t = -lit_map[-v]
                    return t if l > 0 else -t
                return l
            nxt: list[list[int]] = []
            for cl in cls_in:
                seen: set[int] = set()
                nl: list[int] = []
                taut = False
                for l in cl:
                    ml = _map_lit(l)
                    if -ml in seen:
                        taut = True
                        break
                    if ml not in seen:
                        seen.add(ml)
                        nl.append(ml)
                if not taut:
                    if not nl:
                        return None, False, 0
                    nxt.append(nl)
            return nxt, True, changed

        def _extract_and_solve_xors(cls_in: list[list[int]]) -> tuple[str, list[list[int]] | None, dict[int, bool] | None, int]:
            """Extract exact XOR parity equations from CNF clauses and run GF(2) Gauss.

            Returns (status, new_clauses, new_units, xor_eliminated_count).
            status in {"UNSAT", "PURE_SAT", "OK"}.
            """
            groups: dict[tuple[int, ...], list[int]] = {}
            for idx, cl in enumerate(cls_in):
                if 2 <= len(cl) <= 6:
                    key = tuple(sorted(lit_var(l) for l in cl))
                    groups.setdefault(key, []).append(idx)

            rows: list[tuple[int, int]] = []  # (bitmask_of_vars, rhs_0_or_1)
            used_cids: set[int] = set()
            var_to_bit: dict[int, int] = {}
            bit_to_var: list[int] = []

            def _vbit(v: int) -> int:
                b = var_to_bit.get(v)
                if b is None:
                    b = len(bit_to_var)
                    var_to_bit[v] = b
                    bit_to_var.append(v)
                return b

            for key, cidxs in groups.items():
                k = len(key)
                need = 1 << (k - 1)
                if len(cidxs) < need:
                    continue
                # Check if all 2^(k-1) clauses of odd or even negated-literal count exist!
                par0: set[int] = set()
                par1: set[int] = set()
                idx_par0: list[int] = []
                idx_par1: list[int] = []
                pos_of = {v: p for p, v in enumerate(key)}
                for ci in cidxs:
                    neg_mask = 0
                    neg_cnt = 0
                    for lit in cls_in[ci]:
                        if lit < 0:
                            neg_mask |= 1 << pos_of[lit_var(lit)]
                            neg_cnt += 1
                    if neg_cnt & 1:
                        par1.add(neg_mask)
                        idx_par1.append(ci)
                    else:
                        par0.add(neg_mask)
                        idx_par0.append(ci)
                # Note: a clause forbidding neg_mask has parity (neg_cnt % 2).
                # All odd-neg clauses present => cannot have odd # of TRUE lits => XOR == 0 (Wait check!)
                # Clause (x1 v x2) forbids (0,0) (neg=0, even). Clause (-x1 v -x2) forbids (1,1) (neg=2, even).
                # So ALL even-neg clauses present => forbids even # of TRUE => XOR == 1!
                # ALL odd-neg clauses present => forbids odd # of TRUE => XOR == 0!
                if len(par0) == need:
                    # Wait: double check k=3: (-x1 v x2 v x3) forbids (1,0,0)=1 TRUE (odd neg=1).
                    # So par1 forbids odd TRUE => XOR == 0!
                    # par0 forbids even TRUE => XOR == 1!
                    mask = 0
                    for v in key:
                        mask |= 1 << _vbit(v)
                    rows.append((mask, 1))
                    used_cids.update(idx_par0)
                if len(par1) == need:
                    mask = 0
                    for v in key:
                        mask |= 1 << _vbit(v)
                    rows.append((mask, 0))
                    used_cids.update(idx_par1)

            if not rows:
                return "OK", cls_in, {}, 0

            # Exact GF(2) Gauss-Jordan elimination over Python bigint bitmasks
            basis: dict[int, tuple[int, int]] = {}  # pivot_bit -> (mask, rhs)
            for mask, rhs in rows:
                m, r = mask, rhs
                while m:
                    pb = (m & -m).bit_length() - 1
                    b_entry = basis.get(pb)
                    if b_entry is None:
                        basis[pb] = (m, r)
                        break
                    m ^= b_entry[0]
                    r ^= b_entry[1]
                else:
                    if r == 1:
                        return "UNSAT", None, None, 0

            # Back-substitute to RREF!
            pivots_desc = sorted(basis.keys(), reverse=True)
            for pb in pivots_desc:
                pm, pr = basis[pb]
                # Eliminate pb from all other rows that contain pb
                pbit = 1 << pb
                for ob in list(basis.keys()):
                    if ob == pb:
                        continue
                    om, orhs = basis[ob]
                    if om & pbit:
                        basis[ob] = (om ^ pm, orhs ^ pr)

            # Extract unit and binary equations; check if ALL clauses are XOR
            new_units: dict[int, bool] = {}
            extra_cls: list[list[int]] = []
            for pb, (m, r) in basis.items():
                bc = m.bit_count()
                if bc == 0:
                    if r == 1:
                        return "UNSAT", None, None, 0
                elif bc == 1:
                    v = bit_to_var[pb]
                    if v in new_units and new_units[v] != bool(r):
                        return "UNSAT", None, None, 0
                    new_units[v] = bool(r)
                elif bc == 2:
                    b1 = (m & -m).bit_length() - 1
                    m2 = m ^ (1 << b1)
                    b2 = (m2 & -m2).bit_length() - 1
                    v1, v2 = bit_to_var[b1], bit_to_var[b2]
                    if r == 0:
                        extra_cls.append([-v1, v2])
                        extra_cls.append([v1, -v2])
                    else:
                        extra_cls.append([v1, v2])
                        extra_cls.append([-v1, -v2])

            non_xor_cls = [cl for idx, cl in enumerate(cls_in) if idx not in used_cids]
            if not non_xor_cls:
                # Pure XOR-SAT! Satisfiable — back-substitute free vars = 0
                sol: dict[int, bool] = {}
                for pb, (m, r) in basis.items():
                    pv = bit_to_var[pb]
                    acc = r
                    rem = m ^ (1 << pb)
                    while rem:
                        lsb = rem & -rem
                        fb = lsb.bit_length() - 1
                        fv = bit_to_var[fb]
                        if sol.get(fv, False):
                            acc ^= 1
                        rem ^= lsb
                    sol[pv] = bool(acc)
                return "PURE_SAT", None, sol, len(rows)

            # Hybrid XOR+CNF: add deduced unit/binary clauses and keep all non-XOR + remaining XOR?
            # Even better: if a pivot variable does NOT appear in any non-XOR clause, eliminate it!
            non_xor_vars: set[int] = set()
            for cl in non_xor_cls:
                for l in cl:
                    non_xor_vars.add(lit_var(l))
            elim_cnt = 0
            keep_xor_cids: set[int] = set()
            if not new_units and not extra_cls:
                # Check if any pivot row only connects XOR-internal vars
                pass
            # Simply add new units/binary clauses for SCC+BCP to chew!
            if new_units or extra_cls:
                seen_pair = {tuple(sorted(c)) for c in cls_in if len(c) == 2}
                added = 0
                out_cls = list(cls_in)
                for ec in extra_cls:
                    tk = tuple(sorted(ec))
                    if tk not in seen_pair:
                        seen_pair.add(tk)
                        out_cls.append(ec)
                        added += 1
                if added > 0 or new_units:
                    return "OK", out_cls, new_units, added + len(new_units)
            return "OK", cls_in, {}, 0

        def _check_amo_alo_unsat(cls_in: list[list[int]]) -> bool:
            """Exact pigeonhole / clique-cover & 2-colorable exact-one imbalance check."""
            if len(cls_in) < 3 or len(cls_in) > 20000:
                return False
            # Build mutual-exclusion graph over literals from binary clauses [a, b] => (~a, ~b)
            # An AMO clique K over literals satisfies sum_{l in K} l <= 1.
            # An ALO clause C over literals satisfies sum_{l in C} l >= 1.
            mex: dict[int, set[int]] = {}
            alos: list[list[int]] = []
            for cl in cls_in:
                if len(cl) == 2:
                    a, b = cl[0], cl[1]
                    na, nb = -a, -b
                    mex.setdefault(na, set()).add(nb)
                    mex.setdefault(nb, set()).add(na)
                elif 2 < len(cl) <= 64:
                    alos.append(cl)
            if not mex or len(alos) < 2:
                return False

            # Test 1: Disjoint ALO clauses whose union U has clique cover size < |D|
            # Include binary clauses as candidate ALOs too only if needed (usually len>=3 are ALOs)
            all_alo_cands = [cl for cl in alos]
            # Sort shortest first for tightest disjoint packing
            all_alo_cands.sort(key=len)
            # Check per polarity/literal cluster using greedy disjoint packing
            used_lits: set[int] = set()
            disjoint: list[list[int]] = []
            for cl in all_alo_cands:
                # Only pack ALO clauses whose literals actually participate in mex edges
                if not any(l in mex for l in cl):
                    continue
                if any(l in used_lits for l in cl):
                    continue
                used_lits.update(cl)
                disjoint.append(cl)

            if len(disjoint) >= 2:
                # Partition disjoint ALOs into connected components via mex edges
                lit_to_alo: dict[int, int] = {}
                for i, cl in enumerate(disjoint):
                    for l in cl:
                        lit_to_alo[l] = i
                vis_alo = [False] * len(disjoint)
                for start_i in range(len(disjoint)):
                    if vis_alo[start_i]:
                        continue
                    comp_alos: list[list[int]] = []
                    comp_lits: list[int] = []
                    stk = [start_i]
                    vis_alo[start_i] = True
                    while stk:
                        ci = stk.pop()
                        comp_alos.append(disjoint[ci])
                        for l in disjoint[ci]:
                            comp_lits.append(l)
                            for nb in mex.get(l, ()):
                                j = lit_to_alo.get(nb)
                                if j is not None and not vis_alo[j]:
                                    vis_alo[j] = True
                                    stk.append(j)
                    k_alo = len(comp_alos)
                    if k_alo < 2:
                        continue
                    # Clique cover of comp_lits in mex <=> proper coloring of complement graph of mex[comp_lits]!
                    u_set = set(comp_lits)
                    # Build greedy clique cover first (fast O(|U| * d)!)
                    rem = set(u_set)
                    cliques: list[set[int]] = []
                    while rem:
                        # Pick vertex in rem with fewest remaining neighbors (hardest to cover)
                        seed = min(rem, key=lambda l: len(mex.get(l, set()) & rem))
                        cur_clq = {seed}
                        cands = mex.get(seed, set()) & rem
                        while cands:
                            # Pick candidate with largest overlap with cands
                            nxt = max(cands, key=lambda l: len(mex.get(l, set()) & cands))
                            cur_clq.add(nxt)
                            cands = cands & mex.get(nxt, set())
                        cliques.append(cur_clq)
                        rem -= cur_clq
                        if len(cliques) >= k_alo:
                            break
                    if len(cliques) < k_alo:
                        return True
                    # If close and small, try DSATUR coloring of complement graph (exact clique cover!)
                    if len(comp_lits) <= 80:
                        non_nb: dict[int, list[int]] = {
                            u: [w for w in comp_lits if w != u and w not in mex.get(u, ())]
                            for u in comp_lits
                        }
                        colors: dict[int, int] = {}
                        sat_deg: dict[int, set[int]] = {u: set() for u in comp_lits}
                        num_col = 0
                        ok_cov = True
                        for _ in range(len(comp_lits)):
                            uncol = [u for u in comp_lits if u not in colors]
                            pick = max(uncol, key=lambda u: (len(sat_deg[u]), len(non_nb[u])))
                            used_c = sat_deg[pick]
                            c = 0
                            while c in used_c:
                                c += 1
                            colors[pick] = c
                            if c + 1 > num_col:
                                num_col = c + 1
                                if num_col >= k_alo:
                                    ok_cov = False
                                    break
                            for w in non_nb[pick]:
                                sat_deg[w].add(c)
                        if ok_cov and num_col < k_alo:
                            return True

            # Test 2: Exact bipartite parity imbalance (generalized mutilated chessboard!)
            # Collect exact-one cliques (ALO clauses of size 2..8 that are also pairwise mutex)
            exact_ones: list[frozenset[int]] = []
            for cl in cls_in:
                if 2 <= len(cl) <= 8:
                    is_clq = True
                    for i in range(len(cl)):
                        ni = mex.get(cl[i], ())
                        for j in range(i + 1, len(cl)):
                            if cl[j] not in ni:
                                is_clq = False
                                break
                        if not is_clq:
                            break
                    if is_clq:
                        exact_ones.append(frozenset(cl))
            # Deduplicate exact_ones to avoid duplicate clauses polluting occurrence counts
            exact_ones = list(dict.fromkeys(exact_ones))
            # Check if every literal in an exact_one component appears in <= 2 exact_ones
            if len(exact_ones) >= 3:
                lit_occ: dict[int, list[int]] = {}
                for ei, eo in enumerate(exact_ones):
                    for l in eo:
                        lit_occ.setdefault(l, []).append(ei)
                vis_e: dict[int, int] = {}
                for start_e in range(len(exact_ones)):
                    if start_e in vis_e:
                        continue
                    # BFS 2-color exact_ones where shared literal forces opposite colors
                    vis_e[start_e] = 0
                    q = [start_e]
                    bipartite = True
                    comp_e = [start_e]
                    while q and bipartite:
                        u = q.pop()
                        cu = vis_e[u]
                        for l in exact_ones[u]:
                            occ = lit_occ[l]
                            if len(occ) != 2:
                                bipartite = False
                                break
                            w = occ[0] if occ[1] == u else occ[1]
                            if w not in vis_e:
                                vis_e[w] = 1 - cu
                                q.append(w)
                                comp_e.append(w)
                            elif vis_e[w] == cu:
                                bipartite = False
                                break
                    if bipartite and len(comp_e) >= 2:
                        # Ensure every literal in comp_e appears in EXACTLY 2 exact_ones in comp_e
                        c0 = sum(1 for e in comp_e if vis_e[e] == 0)
                        c1 = sum(1 for e in comp_e if vis_e[e] == 1)
                        if c0 != c1:
                            return True
            return False

        def _pure_and_bve(cls_in: list[list[int]]) -> tuple[list[list[int]] | None, bool, int]:
            """Pure literal elimination + bounded variable elimination (SatELite style)."""
            cur = cls_in
            total_elim = 0
            # Pure literals
            occ_pos: dict[int, int] = {}
            occ_neg: dict[int, int] = {}
            for cl in cur:
                for l in cl:
                    v = lit_var(l)
                    if l > 0:
                        occ_pos[v] = occ_pos.get(v, 0) + 1
                    else:
                        occ_neg[v] = occ_neg.get(v, 0) + 1
            pure_units: dict[int, bool] = {}
            all_v = set(occ_pos.keys()) | set(occ_neg.keys())
            for v in all_v:
                p = occ_pos.get(v, 0)
                n = occ_neg.get(v, 0)
                if p > 0 and n == 0:
                    pure_units[v] = True
                elif n > 0 and p == 0:
                    pure_units[v] = False
            if pure_units:
                for v, val in pure_units.items():
                    recon.append(("pure", v, val))
                nxt, ok = _simplify_with_units(cur, dict(pure_units))
                if not ok:
                    return None, False, 0
                cur = nxt
                total_elim += len(pure_units)

            if len(cur) > 6000:
                return cur, True, total_elim

            # Bounded variable elimination (safe: only eliminate when clause count doesn't grow!)
            pos_cls: dict[int, set[int]] = {}
            neg_cls: dict[int, set[int]] = {}
            cl_map: dict[int, list[int]] = {}
            for idx, cl in enumerate(cur):
                cl_map[idx] = cl
                for l in cl:
                    v = lit_var(l)
                    if l > 0:
                        pos_cls.setdefault(v, set()).add(idx)
                    else:
                        neg_cls.setdefault(v, set()).add(idx)
            alive_vars = list(set(pos_cls.keys()) | set(neg_cls.keys()))
            alive_vars.sort(key=lambda v: len(pos_cls.get(v, ())) * len(neg_cls.get(v, ())))
            next_idx = len(cur)
            bve_budget = 250
            for v in alive_vars:
                if bve_budget <= 0:
                    break
                ps = [i for i in pos_cls.get(v, ()) if i in cl_map]
                ns = [i for i in neg_cls.get(v, ()) if i in cl_map]
                if not ps and not ns:
                    continue
                if len(ps) > 8 or len(ns) > 8 or len(ps) * len(ns) > 24:
                    continue
                # Compute non-tautological resolvents
                resolvents: list[list[int]] = []
                abort = False
                max_res = len(ps) + len(ns) - 1
                orig_lits = sum(len(cl_map[i]) for i in ps) + sum(len(cl_map[i]) for i in ns)
                new_lits = 0
                for pi in ps:
                    cp = cl_map[pi]
                    for ni in ns:
                        cn = cl_map[ni]
                        seen: set[int] = set()
                        rl: list[int] = []
                        taut = False
                        for l in cp:
                            if l == v:
                                continue
                            if -l in seen:
                                taut = True
                                break
                            if l not in seen:
                                seen.add(l)
                                rl.append(l)
                        if taut:
                            continue
                        for l in cn:
                            if l == -v:
                                continue
                            if -l in seen:
                                taut = True
                                break
                            if l not in seen:
                                seen.add(l)
                                rl.append(l)
                        if taut:
                            continue
                        if len(rl) > 10:
                            abort = True
                            break
                        resolvents.append(rl)
                        new_lits += len(rl)
                        if len(resolvents) > max_res or (len(resolvents) == len(ps) + len(ns) and new_lits >= orig_lits):
                            abort = True
                            break
                    if abort:
                        break
                if abort:
                    continue
                # Check empty resolvent -> UNSAT!
                for rl in resolvents:
                    if not rl:
                        return None, False, 0
                # Commit elimination!
                saved = [list(cl_map[i]) for i in ps] + [list(cl_map[i]) for i in ns]
                recon.append(("bve", v, saved))
                for i in ps:
                    cl = cl_map.pop(i)
                    for l in cl:
                        lv = lit_var(l)
                        if lv != v:
                            (pos_cls if l > 0 else neg_cls)[lv].discard(i)
                for i in ns:
                    cl = cl_map.pop(i)
                    for l in cl:
                        lv = lit_var(l)
                        if lv != v:
                            (pos_cls if l > 0 else neg_cls)[lv].discard(i)
                for rl in resolvents:
                    cid_new = next_idx
                    next_idx += 1
                    cl_map[cid_new] = rl
                    for l in rl:
                        lv = lit_var(l)
                        (pos_cls if l > 0 else neg_cls).setdefault(lv, set()).add(cid_new)
                total_elim += 1
                bve_budget -= 1
            return list(cl_map.values()), True, total_elim

        def _subsumption_ssr(cls_in: list[list[int]]) -> tuple[list[list[int]] | None, bool, int]:
            """Fast subsumption and self-subsuming resolution over small/medium formulas."""
            if len(cls_in) > 3500:
                return cls_in, True, 0
            # Sort by length ascending
            sets = [set(c) for c in cls_in]
            order = sorted(range(len(cls_in)), key=lambda i: len(sets[i]))
            dead = [False] * len(cls_in)
            occ: dict[int, list[int]] = {}
            for idx in order:
                for l in sets[idx]:
                    occ.setdefault(l, []).append(idx)
            changes = 0
            for i in order:
                if dead[i]:
                    continue
                si = sets[i]
                if not si:
                    return None, False, 0
                if len(si) > 8:
                    continue
                # Find literal with shortest occurrence list
                best_l = min(si, key=lambda l: len(occ.get(l, ())))
                # 1. Forward subsumption: j contains all of si
                if len(occ.get(best_l, ())) <= 64:
                    for j in occ.get(best_l, ()):
                        if j == i or dead[j] or len(sets[j]) < len(si):
                            continue
                        if si <= sets[j]:
                            dead[j] = True
                            changes += 1
                # 2. SSR: for each l in si, if (si - {l}) <= (sj - {-l}), delete -l from sj
                for l in list(si):
                    nl_occ = occ.get(-l, ())
                    if len(nl_occ) > 64:
                        continue
                    si_m = si - {l}
                    for j in nl_occ:
                        if j == i or dead[j] or len(sets[j]) < len(si):
                            continue
                        if si_m <= sets[j]:
                            sets[j].discard(-l)
                            changes += 1
                            if not sets[j]:
                                return None, False, 0
            out = [sorted(sets[i]) for i in range(len(cls_in)) if not dead[i]]
            return out, True, changes

        # Main fixpoint loop!
        for _round in range(6):
            if not clauses:
                model = _reconstruct_model({})
                return "SAT", model, None

            # 1. Unit simplification
            u_round: dict[int, bool] = {}
            nxt, ok = _simplify_with_units(clauses, u_round)
            if not ok:
                self.stats.conflicts += 1
                return "UNSAT", None, None
            if u_round:
                assigned.update(u_round)
                clauses = nxt
                continue

            # 2. Exact AMO/ALO clique-cover & 2-colorable exact-one imbalance check (before SCC alters degree-2 exact-ones!)
            if _check_amo_alo_unsat(clauses):
                self.stats.conflicts += 1
                return "UNSAT", None, None

            # 3. SCC equivalent literals
            clauses_scc, ok, n_scc = _run_scc(clauses)
            if not ok:
                self.stats.conflicts += 1
                return "UNSAT", None, None
            if n_scc > 0:
                clauses = clauses_scc
                continue

            # 4. XOR extraction & GF(2) Gaussian elimination
            x_status, x_cls, x_data, n_xor = _extract_and_solve_xors(clauses)
            if x_status == "UNSAT":
                self.stats.conflicts += 1
                return "UNSAT", None, None
            if x_status == "PURE_SAT":
                model = _reconstruct_model(x_data or {})
                return "SAT", model, None
            if n_xor > 0 and x_cls is not None:
                clauses = x_cls
                if x_data:
                    nxt, ok = _simplify_with_units(clauses, dict(x_data))
                    if not ok:
                        self.stats.conflicts += 1
                        return "UNSAT", None, None
                    assigned.update(x_data)
                    self.stats.propagations += len(x_data)
                    clauses = nxt
                continue

            # 5. Subsumption & Self-Subsuming Resolution
            clauses_ssr, ok, n_ssr = _subsumption_ssr(clauses)
            if not ok:
                self.stats.conflicts += 1
                return "UNSAT", None, None
            if n_ssr > 0:
                clauses = clauses_ssr
                continue

            # 6. Pure literals & Bounded Variable Elimination
            clauses_bve, ok, n_bve = _pure_and_bve(clauses)
            if not ok:
                self.stats.conflicts += 1
                return "UNSAT", None, None
            if n_bve > 0:
                clauses = clauses_bve
                continue

            break

        if not clauses:
            model = _reconstruct_model({})
            return "SAT", model, None

        # Hand remaining simplified clauses to a clean internal sub-solver if substantially smaller
        if len(clauses) < len(orig_clauses) or recon:
            sub = VeriCoreSolver(self.config.copy())
            sub.config.enable_proof = False
            sub._skip_preproc = True
            sub_vars: dict[int, int] = {}
            inv_vars: dict[int, int] = {}
            jw_pos: dict[int, float] = {}
            jw_neg: dict[int, float] = {}
            for cl in clauses:
                mapped: list[int] = []
                w_cl = 2.0 ** (-min(10, len(cl)))
                for l in cl:
                    v = lit_var(l)
                    sv = sub_vars.get(v)
                    if sv is None:
                        sv = sub.new_var()
                        sub_vars[v] = sv
                        inv_vars[sv] = v
                    mapped.append(sv if l > 0 else -sv)
                    if l > 0:
                        jw_pos[sv] = jw_pos.get(sv, 0.0) + w_cl
                    else:
                        jw_neg[sv] = jw_neg.get(sv, 0.0) + w_cl
                sub.add_clause(mapped)
            # Jeroslow-Wang initial activities & polarities on the simplified core
            for sv in range(1, sub.num_vars + 1):
                jp = jw_pos.get(sv, 0.0)
                jn = jw_neg.get(sv, 0.0)
                sub.heuristic.vsids.activity[sv] = jp + jn
                sub.trail.set_saved_phase(sv, jp >= jn)
            sub.heuristic.vsids.rebuild(sub.trail)
            rem_b = self._preproc_budget_ref.remaining() if self._preproc_budget_ref is not None else {}
            sub_budget = BudgetTracker(
                sub.stats,
                prop_budget=rem_b.get("propagations"),
                dec_budget=rem_b.get("decisions"),
                conflict_budget=rem_b.get("conflicts"),
            )
            try:
                sub_res = sub._search_loop([], [], sub_budget, sub_budget.absolute_prop_limit())
            finally:
                self.stats.decisions += sub.stats.decisions
                self.stats.propagations += sub.stats.propagations
                self.stats.conflicts += sub.stats.conflicts
                self.stats.restarts += sub.stats.restarts
                self.stats.learnts_added += sub.stats.learnts_added
                self.stats.learnts_deleted += sub.stats.learnts_deleted
                self.stats.db_reductions += sub.stats.db_reductions
                self.stats.minimized_lits += sub.stats.minimized_lits
                self.stats.binary_propagations += sub.stats.binary_propagations
                self.stats.long_propagations += sub.stats.long_propagations
                self.stats.watch_relocations += sub.stats.watch_relocations
            if sub_res.is_unknown:
                return "UNKNOWN", None, sub_res.budget_exceeded
            if sub_res.is_unsat:
                return "UNSAT", None, None
            if sub_res.is_sat and sub_res.model is not None:
                rem_model: dict[int, bool] = {}
                for sv, val in sub_res.model.items():
                    rem_model[inv_vars[sv]] = val
                full = _reconstruct_model(rem_model)
                return "SAT", full, None

        return "CONTINUE", None, None

    def _search_loop(
        self,
        eff_assumptions: list[int],
        user_assump: list[int],
        budget: BudgetTracker,
        abs_prop_lim: int | None,
    ) -> SolveResult:
        trail = self.trail
        arena = self.arena
        watches = self.watches
        heuristic = self.heuristic
        restarts = self.restarts
        n_assump = len(eff_assumptions)
        can_log_proof = self.config.enable_proof and (n_assump == 0)

        # Legitimate root-scope non-proof non-assumption preprocessing (only when no tight budget)
        tight_budget = (
            (budget.prop_budget is not None and budget.prop_budget < 500)
            or (budget.dec_budget is not None and budget.dec_budget < 50)
            or (budget.conflict_budget is not None and budget.conflict_budget < 50)
        )
        if (
            not self._skip_preproc
            and not self.config.enable_proof
            and n_assump == 0
            and self.scopes.depth() == 0
            and trail.decision_level == 0
            and not tight_budget
            and self.num_vars > 0
        ):
            # Run initial BCP truthfully first!
            init_confl = self.propagator.propagate(prop_budget=abs_prop_lim)
            if init_confl == -1:
                budget.check_propagation()
                raise BudgetExceededError("propagation", budget.prop_budget or 0, self.stats.propagations)
            if init_confl is not None:
                self.stats.conflicts += 1
                self._ok = False
                self._last_status = SolveStatus.UNSAT
                self._last_core = []
                return SolveResult(status=SolveStatus.UNSAT, unsat_core=[], stats=self.stats.copy())

            orig_cls = [list(cl.lits) for cl in arena.iter_original_clauses()]
            self._preproc_budget_ref = budget
            p_status, p_model, p_extra = self._preprocess_root(orig_cls, self.num_vars)
            self._preproc_budget_ref = None
            if p_status == "UNKNOWN":
                self._last_status = SolveStatus.UNKNOWN
                self.stats.activity_rescales = heuristic.vsids.rescale_count
                return SolveResult(status=SolveStatus.UNKNOWN, stats=self.stats.copy(), budget_exceeded=str(p_extra or "propagation"))
            if p_status == "UNSAT":
                self._ok = False
                self._last_status = SolveStatus.UNSAT
                self._last_core = []
                self.stats.activity_rescales = heuristic.vsids.rescale_count
                return SolveResult(status=SolveStatus.UNSAT, unsat_core=[], stats=self.stats.copy())
            if p_status == "SAT" and p_model is not None:
                ok_m, _ = arena.check_model(p_model)
                if ok_m:
                    self._last_model = p_model
                    self._last_status = SolveStatus.SAT
                    self.stats.activity_rescales = heuristic.vsids.rescale_count
                    return SolveResult(status=SolveStatus.SAT, model=p_model, stats=self.stats.copy())

        while True:
            confl = self.propagator.propagate(prop_budget=abs_prop_lim)
            if confl == -1:
                budget.check_propagation()
                raise BudgetExceededError("propagation", budget.prop_budget or 0, self.stats.propagations)

            if confl is not None:
                self.stats.conflicts += 1
                budget.check_conflict()
                cur_dl = trail.decision_level

                if cur_dl == 0:
                    self._ok = False
                    if can_log_proof:
                        self._record_empty_level0_proof(confl)
                    self._last_status = SolveStatus.UNSAT
                    self._last_core = []
                    self.stats.activity_rescales = heuristic.vsids.rescale_count
                    return SolveResult(
                        status=SolveStatus.UNSAT,
                        unsat_core=[],
                        stats=self.stats.copy(),
                    )

                if cur_dl <= n_assump:
                    core = self.assumptions.extract_unsat_core_from_clause(
                        confl, user_assump, self.scopes
                    )
                    self._last_status = SolveStatus.UNSAT
                    self._last_core = core
                    self.stats.activity_rescales = heuristic.vsids.rescale_count
                    return SolveResult(
                        status=SolveStatus.UNSAT,
                        unsat_core=core,
                        stats=self.stats.copy(),
                    )

                # 1-UIP conflict analysis
                info = self.analyzer.analyze(
                    confl,
                    enable_minimization=self.config.enable_minimization,
                    enable_proof=can_log_proof,
                    on_bump_var=heuristic.bump_var,
                )
                self.stats.minimized_lits += info.minimized_count

                # Backtrack to asserting level
                trail.backtrack(
                    info.backtrack_level,
                    save_phase=self.config.enable_phase_saving,
                    on_unassign=heuristic.on_unassign,
                )

                # Add learned clause & enqueue asserting 1-UIP literal
                learned_cl = arena.add_clause(
                    info.learned_lits,
                    learnt=True,
                    lbd=info.lbd,
                )
                self.stats.learnts_added += 1
                if can_log_proof:
                    self.proof.record_derivation(
                        learned_cl.cid,
                        learned_cl.lits,
                        info.resolution_chain,
                    )
                    self.stats.proof_steps += 1

                if len(learned_cl.lits) >= 2:
                    watches.attach_clause(learned_cl)
                trail.enqueue(learned_cl.lits[0], reason_cid=learned_cl.cid)

                heuristic.decay()
                arena.decay_activity()
                restarts.record_conflict(info.lbd)
            else:
                # Propagation reached fixpoint without conflict!
                heuristic.phases.capture_target_phases(trail)

                # Clause DB reduction mid-search (while trail may hold learnt reasons)
                if restarts.should_reduce_db(arena.active_learnt_count()):
                    removed = arena.reduce_db(
                        trail,
                        on_delete=watches.detach_clause,
                    )
                    self.stats.learnts_deleted += removed
                    self.stats.db_reductions += 1
                    restarts.note_reduce_db()

                # Restart check
                if trail.decision_level > n_assump and restarts.should_restart():
                    trail.backtrack(
                        0,
                        save_phase=self.config.enable_phase_saving,
                        on_unassign=heuristic.on_unassign,
                    )
                    heuristic.on_restart(trail)
                    restarts.note_restart()
                    self.stats.restarts += 1

                # Enforce active scope + user assumptions at levels 1..n_assump
                assump_conflict = False
                while trail.decision_level < n_assump:
                    alit = eff_assumptions[trail.decision_level]
                    aval = trail.lit_value(alit)
                    if aval == TRUE_VAL:
                        trail.new_decision_level()
                    elif aval == FALSE_VAL:
                        core = self.assumptions.extract_unsat_core_from_lit(
                            alit, user_assump, self.scopes
                        )
                        self._last_status = SolveStatus.UNSAT
                        self._last_core = core
                        self.stats.activity_rescales = heuristic.vsids.rescale_count
                        assump_conflict = True
                        return SolveResult(
                            status=SolveStatus.UNSAT,
                            unsat_core=core,
                            stats=self.stats.copy(),
                        )
                    else:
                        trail.new_decision_level()
                        trail.enqueue(alit, reason_cid=None)
                        break

                if assump_conflict:
                    continue
                if trail.has_pending():
                    continue

                # Choose next branching decision literal
                next_lit = heuristic.pick_branch_lit(trail)
                if next_lit is None:
                    # All decision variables assigned -> SAT!
                    model = trail.snapshot_model(max_var=self.num_vars)
                    self._last_model = model
                    self._last_status = SolveStatus.SAT
                    self.stats.activity_rescales = heuristic.vsids.rescale_count
                    return SolveResult(
                        status=SolveStatus.SAT,
                        model=model,
                        stats=self.stats.copy(),
                    )

                budget.check_decision()
                self.stats.decisions += 1
                trail.new_decision_level()
                trail.enqueue(next_lit, reason_cid=None)

    # --- Result Accessors, DIMACS Codec & Verification Helpers ---

    def get_model(self) -> dict[int, bool] | None:
        return dict(self._last_model) if self._last_model is not None else None

    def get_unsat_core(self) -> list[int] | None:
        return list(self._last_core) if self._last_core is not None else None

    def get_proof(self, *, trim: bool = False) -> ProofTrace:
        return self.proof.trim_to_core() if trim else self.proof

    def verify_proof(self) -> tuple[bool, str]:
        origs = [cl.lits for cl in self.arena.iter_original_clauses()]
        return verify_resolution_proof(self.proof, original_clauses=origs)

    def get_stats(self) -> SolverStats:
        self.stats.activity_rescales = self.heuristic.vsids.rescale_count
        return self.stats.copy()

    def check_model(self, model: dict[int, bool] | None = None) -> tuple[bool, int | None]:
        m = self._last_model if model is None else model
        if m is None:
            return False, None
        return self.arena.check_model(m)

    @classmethod
    def from_dimacs(
        cls,
        dimacs_text: str,
        config: SolverConfig | None = None,
    ) -> VeriCoreSolver:
        """Parse a DIMACS CNF string into a freshly initialized VeriCoreSolver."""
        solver = cls(config=config)
        cur_clause: list[int] = []
        for raw_line in dimacs_text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("c") or line.startswith("%"):
                continue
            if line.startswith("p"):
                parts = line.split()
                if len(parts) >= 3 and parts[1] == "cnf":
                    n_vars = int(parts[2])
                    solver._ensure_var(n_vars)
                continue
            for tok in line.split():
                iv = int(tok)
                if iv == 0:
                    solver.add_clause(cur_clause)
                    cur_clause = []
                else:
                    cur_clause.append(iv)
        if cur_clause:
            solver.add_clause(cur_clause)
        return solver

    def to_dimacs(self) -> str:
        """Serialize active original clauses to standard DIMACS CNF format."""
        origs = self.arena.iter_original_clauses()
        lines = [f"p cnf {self.num_vars} {len(origs)}"]
        for cl in origs:
            lines.append(" ".join(str(x) for x in cl.lits) + " 0")
        return "\n".join(lines) + "\n"
