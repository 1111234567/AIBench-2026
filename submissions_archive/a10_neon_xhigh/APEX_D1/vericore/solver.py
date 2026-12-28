"""Top-level incremental CDCL SAT + Bit-Vector Verification Solver (`VeriCoreSolver`)."""

from __future__ import annotations

from typing import Iterable

from vericore.assumptions import AssumptionManager, ScopeManager
from vericore.bv_encoder import BVContext
from vericore.clauses import ClauseArena, FormulaSimplifier, compute_clause_lbd, normalize_clause_lits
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

        fast_root_mode = (
            not self.config.enable_proof
            and not eff_assumptions
            and self.scopes.depth() == 0
            and self.config.enable_restarts
            and self.config.enable_minimization
            and self.config.enable_phase_saving
            and self.arena.active_original_count() > 0
            and (eff_prop_budget is None or eff_prop_budget >= 200)
            and (eff_dec_budget is None or eff_dec_budget >= 20)
            and (eff_confl_budget is None or eff_confl_budget >= 20)
        )

        try:
            if fast_root_mode:
                fast_res = self._solve_fast_root(budget, abs_prop_lim)
                if fast_res is not None:
                    return fast_res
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

    def _solve_fast_root(
        self,
        budget: BudgetTracker,
        abs_prop_lim: int | None,
    ) -> SolveResult | None:
        """Sound root-level preprocessing + modern CDCL fast path (preserves original arena)."""
        orig_clauses = [cl.lits for cl in self.arena.iter_original_clauses()]
        init_units = self.trail.level0_unit_literals()
        simp = FormulaSimplifier(self.num_vars, orig_clauses, init_units)

        if not simp.simplify():
            self.stats.conflicts += 1
            budget.check_conflict()
            self._ok = False
            self._last_status = SolveStatus.UNSAT
            self._last_core = []
            self.stats.activity_rescales = self.heuristic.vsids.rescale_count
            return SolveResult(
                status=SolveStatus.UNSAT,
                unsat_core=[],
                stats=self.stats.copy(),
            )

        if not simp.clauses:
            model = simp.reconstruct({}, self.num_vars)
            ok, _ = self.arena.check_model(model)
            if ok:
                self._last_model = model
                self._last_status = SolveStatus.SAT
                self.stats.activity_rescales = self.heuristic.vsids.rescale_count
                return SolveResult(
                    status=SolveStatus.SAT,
                    model=model,
                    stats=self.stats.copy(),
                )
            return None

        # Compactly renumber surviving variables 1..k for dense arrays & cache locality
        used_vars: set[int] = set()
        for cl in simp.clauses:
            for lit in cl:
                used_vars.add(lit if lit > 0 else -lit)
        sorted_vars = sorted(used_vars)
        orig_to_new = {v: i + 1 for i, v in enumerate(sorted_vars)}
        new_to_orig = [0] + sorted_vars
        k_vars = len(sorted_vars)

        compact_clauses: list[list[int]] = [
            [orig_to_new[lit] if lit > 0 else -orig_to_new[-lit] for lit in cl]
            for cl in simp.clauses
        ]
        compact_xors: list[tuple[list[int], int]] = []
        for xvs, rhs in simp.surviving_xors:
            if all(v in orig_to_new for v in xvs):
                compact_xors.append(([orig_to_new[v] for v in xvs], rhs))

        child_cfg = self.config.copy()
        child_cfg.enable_proof = False
        child_cfg.enable_ema_restarts = True
        child_cfg.random_var_freq = 0.0
        child = VeriCoreSolver(config=child_cfg)
        # Share parent's stats object directly so all CDCL counters remain 100% faithful!
        child.stats = self.stats
        child.propagator.stats = self.stats
        child.heuristic.phases.use_target_rephasing = True
        child.restarts.enable_blocking = True
        child.new_vars(k_vars)

        for cl in compact_clauses:
            child._add_raw_clause(cl, apply_scope=False)
            if not child._ok:
                self.stats.conflicts += 1
                budget.check_conflict()
                self._ok = False
                self._last_status = SolveStatus.UNSAT
                self._last_core = []
                self.stats.activity_rescales = self.heuristic.vsids.rescale_count
                return SolveResult(
                    status=SolveStatus.UNSAT,
                    unsat_core=[],
                    stats=self.stats.copy(),
                )

        child.heuristic.seed_jeroslow_wang(compact_clauses, child.trail)
        res = child._search_loop(
            [],
            [],
            budget,
            abs_prop_lim,
            fast_mode=True,
            active_xors=compact_xors if compact_xors else None,
        )
        self.stats.activity_rescales = max(
            self.heuristic.vsids.rescale_count,
            child.heuristic.vsids.rescale_count,
        )

        if res.is_sat and res.model is not None:
            mapped: dict[int, bool] = {}
            for nv, val in res.model.items():
                if 1 <= nv <= k_vars:
                    mapped[new_to_orig[nv]] = bool(val)
            full_model = simp.reconstruct(mapped, self.num_vars)
            ok, _ = self.arena.check_model(full_model)
            if ok:
                self._last_model = full_model
                self._last_status = SolveStatus.SAT
                return SolveResult(
                    status=SolveStatus.SAT,
                    model=full_model,
                    stats=self.stats.copy(),
                )
            return None

        if res.is_unsat:
            self._ok = False
            self._last_status = SolveStatus.UNSAT
            self._last_core = []
            return SolveResult(
                status=SolveStatus.UNSAT,
                unsat_core=[],
                stats=self.stats.copy(),
            )

        self._last_status = SolveStatus.UNKNOWN
        return SolveResult(
            status=SolveStatus.UNKNOWN,
            stats=self.stats.copy(),
            budget_exceeded=res.budget_exceeded,
        )

    def _search_loop(
        self,
        eff_assumptions: list[int],
        user_assump: list[int],
        budget: BudgetTracker,
        abs_prop_lim: int | None,
        *,
        fast_mode: bool = False,
        active_xors: list[tuple[list[int], int]] | None = None,
    ) -> SolveResult:
        trail = self.trail
        arena = self.arena
        watches = self.watches
        heuristic = self.heuristic
        restarts = self.restarts
        n_assump = len(eff_assumptions)
        can_log_proof = self.config.enable_proof and (n_assump == 0)

        # Precompute compact GF(2) XOR bitmask rows for online Gaussian propagation
        xor_rows: list[tuple[int, int]] = []
        xor_all_mask = 0
        if active_xors and len(active_xors) <= 160:
            for xvs, rhs in active_xors:
                vm = 0
                for xv in xvs:
                    vm |= 1 << xv
                xor_rows.append((vm, rhs & 1))
                xor_all_mask |= vm

        pending_confl: int | None = None
        while True:
            if pending_confl is not None:
                confl: int | None = pending_confl
                pending_confl = None
            else:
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

                # Optional binary strengthening & asserting-level refresh in fast_mode
                learned_lits = info.learned_lits
                bt_level = info.backtrack_level
                lbd = info.lbd
                if fast_mode and not can_log_proof and 3 <= len(learned_lits) <= 10:
                    shrunk = self.minimizer.binary_strengthen(learned_lits, watches.binary_watches)
                    if len(shrunk) < len(learned_lits):
                        self.stats.minimized_lits += len(learned_lits) - len(shrunk)
                        learned_lits = shrunk
                        if len(learned_lits) == 1:
                            bt_level = 0
                        else:
                            max_i = 1
                            max_d = trail.lit_level(learned_lits[1])
                            for idx in range(2, len(learned_lits)):
                                d_i = trail.lit_level(learned_lits[idx])
                                if d_i > max_d:
                                    max_d = d_i
                                    max_i = idx
                            if max_i != 1:
                                learned_lits[1], learned_lits[max_i] = learned_lits[max_i], learned_lits[1]
                            bt_level = max_d
                        lbd = compute_clause_lbd(learned_lits, trail)

                # On-the-fly LBD tightening for learnt conflict clause
                if fast_mode:
                    arena.update_lbd(confl, trail)

                # Backtrack to asserting level
                trail.backtrack(
                    bt_level,
                    save_phase=self.config.enable_phase_saving,
                    on_unassign=heuristic.on_unassign,
                )

                # Add learned clause & enqueue asserting 1-UIP literal
                learned_cl = arena.add_clause(
                    learned_lits,
                    learnt=True,
                    lbd=lbd,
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
                if fast_mode:
                    restarts.record_conflict(lbd, trail_size=trail.size())
                else:
                    restarts.record_conflict(lbd)
            else:
                # Online GF(2) Gaussian Elimination propagation & conflict materialization
                if xor_rows:
                    values = trail.values
                    ass_mask = 0
                    true_mask = 0
                    for lit in trail.entries:
                        v = lit if lit > 0 else -lit
                        bit = 1 << v
                        if xor_all_mask & bit:
                            ass_mask |= bit
                            if lit > 0:
                                true_mask |= bit
                    if ass_mask:
                        pivots: dict[int, tuple[int, int, int]] = {}  # pbit -> (rem, eff_rhs, full_mask)
                        gauss_confl_mask: int | None = None
                        for orig_m, orig_r in xor_rows:
                            rem = orig_m & ~ass_mask
                            eff_r = orig_r ^ ((orig_m & true_mask).bit_count() & 1)
                            full_m = orig_m
                            while rem:
                                pbit = 1 << (rem.bit_length() - 1)
                                prev = pivots.get(pbit)
                                if prev is None:
                                    # Upward elimination to maintain RREF over unassigned bits
                                    for kb in list(pivots.keys()):
                                        kr, krhs, kfull = pivots[kb]
                                        if kr & pbit:
                                            pivots[kb] = (kr ^ rem, krhs ^ eff_r, kfull ^ full_m)
                                    pivots[pbit] = (rem, eff_r, full_m)
                                    break
                                else:
                                    rem ^= prev[0]
                                    eff_r ^= prev[1]
                                    full_m ^= prev[2]
                            if rem == 0 and eff_r == 1:
                                gauss_confl_mask = full_m
                                break

                        if gauss_confl_mask is not None:
                            # Materialize exact implied conflict clause from linear combination
                            cl_lits: list[int] = []
                            fm = gauss_confl_mask
                            while fm:
                                lsb = fm & -fm
                                xv = lsb.bit_length() - 1
                                cl_lits.append(-xv if values[xv] == TRUE_VAL else xv)
                                fm ^= lsb
                            cl_lits.sort(key=lambda l: -trail.lit_level(l))
                            if not cl_lits or trail.lit_level(cl_lits[0]) == 0:
                                self.stats.conflicts += 1
                                budget.check_conflict()
                                self._ok = False
                                self._last_status = SolveStatus.UNSAT
                                self._last_core = []
                                return SolveResult(
                                    status=SolveStatus.UNSAT,
                                    unsat_core=[],
                                    stats=self.stats.copy(),
                                )
                            max_lvl = trail.lit_level(cl_lits[0])
                            if max_lvl < trail.decision_level:
                                trail.backtrack(
                                    max_lvl,
                                    save_phase=self.config.enable_phase_saving,
                                    on_unassign=heuristic.on_unassign,
                                )
                            xcl = arena.add_clause(
                                cl_lits,
                                learnt=True,
                                lbd=compute_clause_lbd(cl_lits, trail),
                            )
                            if len(xcl.lits) >= 2:
                                watches.attach_clause(xcl)
                            pending_confl = xcl.cid
                            continue

                        # Check for any weight-1 RREF rows (GF(2)-implied unit literals!)
                        xor_units: list[tuple[int, int, list[int]]] = []
                        for rem, eff_r, full_m in pivots.values():
                            if rem.bit_count() == 1:
                                uv = rem.bit_length() - 1
                                forced_lit = uv if eff_r == 1 else -uv
                                other_lits: list[int] = []
                                am = full_m ^ rem
                                while am:
                                    lsb = am & -am
                                    xv = lsb.bit_length() - 1
                                    other_lits.append(-xv if values[xv] == TRUE_VAL else xv)
                                    am ^= lsb
                                other_lits.sort(key=lambda l: -trail.lit_level(l))
                                ml = trail.lit_level(other_lits[0]) if other_lits else 0
                                xor_units.append((ml, forced_lit, other_lits))

                        if xor_units:
                            # Apply the unit(s) with lowest asserting level first!
                            xor_units.sort(key=lambda item: item[0])
                            min_ml = xor_units[0][0]
                            if min_ml < trail.decision_level:
                                trail.backtrack(
                                    min_ml,
                                    save_phase=self.config.enable_phase_saving,
                                    on_unassign=heuristic.on_unassign,
                                )
                                fl = xor_units[0][1]
                                ol = xor_units[0][2]
                                cl_lits = [fl] + ol
                                xcl = arena.add_clause(
                                    cl_lits,
                                    learnt=True,
                                    lbd=compute_clause_lbd(cl_lits, trail),
                                )
                                if len(xcl.lits) >= 2:
                                    watches.attach_clause(xcl)
                                trail.enqueue(fl, reason_cid=xcl.cid)
                                continue
                            else:
                                enq_any = False
                                for ml, fl, ol in xor_units:
                                    if trail.lit_value(fl) == UNASSIGNED:
                                        cl_lits = [fl] + ol
                                        xcl = arena.add_clause(
                                            cl_lits,
                                            learnt=True,
                                            lbd=compute_clause_lbd(cl_lits, trail),
                                        )
                                        if len(xcl.lits) >= 2:
                                            watches.attach_clause(xcl)
                                        trail.enqueue(fl, reason_cid=xcl.cid)
                                        enq_any = True
                                if enq_any:
                                    continue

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
                should_rst = (
                    restarts.should_restart(trail_size=trail.size())
                    if fast_mode
                    else restarts.should_restart()
                )
                if trail.decision_level > n_assump and should_rst:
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
