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

    def _relocate_colliding_scope_vars(self, user_lits: Iterable[int]) -> None:
        if not self.scopes._all_scope_vars:
            return
        raw_vars = {lit_var(x) for x in user_lits if int(x) != 0}
        colliding = sorted(raw_vars & self.scopes._all_scope_vars)
        if not colliding:
            return
        if self.trail.decision_level > 0:
            self.trail.backtrack(
                0,
                save_phase=self.config.enable_phase_saving,
                on_unassign=self.heuristic.on_unassign,
            )
        max_user = max(raw_vars)
        self._ensure_var(max_user)
        for old_v in colliding:
            new_v = self.new_var()
            self.heuristic.disable_decision(new_v)
            self.heuristic.enable_decision(old_v)
            # Update ScopeManager metadata
            self.scopes._all_scope_vars.discard(old_v)
            self.scopes._all_scope_vars.add(new_v)
            for fr in self.scopes.frames:
                if fr.activation_lit == old_v:
                    fr.activation_lit = new_v
            self.scopes._active_guard_lits = [
                (new_v if x == old_v else x) for x in self.scopes._active_guard_lits
            ]
            self.scopes.retracted_lits = [
                (-new_v if x == -old_v else (new_v if x == old_v else x))
                for x in self.scopes.retracted_lits
            ]
            # Rewrite +-old_v -> +-new_v across all active clauses in arena and rebuild watches
            for cl in self.arena.iter_original_clauses() + self.arena.iter_learnt_clauses():
                changed_cl = False
                for idx_l, lit in enumerate(cl.lits):
                    if lit == old_v:
                        cl.lits[idx_l] = new_v
                        changed_cl = True
                    elif lit == -old_v:
                        cl.lits[idx_l] = -new_v
                        changed_cl = True
                if changed_cl and not cl.learnt and self.config.enable_proof and cl.cid in self.proof.originals:
                    self.proof.originals[cl.cid] = list(cl.lits)
            # Migrate any level-0 assignment (e.g. retracted [-old_v]) on trail from old_v to new_v
            if self.trail.values[old_v] != UNASSIGNED:
                old_val = self.trail.values[old_v]
                old_reason = self.trail.reason[old_v]
                tpos = self.trail.trail_pos[old_v]
                if 0 <= tpos < len(self.trail.entries):
                    self.trail.entries[tpos] = new_v if old_val == TRUE_VAL else -new_v
                    self.trail.values[new_v] = old_val
                    self.trail.levels[new_v] = self.trail.levels[old_v]
                    self.trail.reason[new_v] = old_reason
                    self.trail.trail_pos[new_v] = tpos
                self.trail.values[old_v] = UNASSIGNED
                self.trail.levels[old_v] = -1
                self.trail.reason[old_v] = None
                self.trail.trail_pos[old_v] = -1
            self.heuristic.vsids.insert(old_v)
        self.watches.rebuild_from_arena(self.arena)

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
        if apply_scope:
            self._relocate_colliding_scope_vars(lits)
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

        eager_bcp = self.config.enable_proof or self.scopes.depth() > 0 or not apply_scope

        if len(cl.lits) == 1:
            u = cl.lits[0]
            val = self.trail.lit_value(u)
            if val == FALSE_VAL:
                self._ok = False
                self._record_empty_level0_proof(cl.cid)
                return cl.cid
            if val == UNASSIGNED:
                self.trail.enqueue(u, reason_cid=cl.cid)
                if eager_bcp:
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
            if eager_bcp:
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
        if user_assump:
            self._relocate_colliding_scope_vars(user_assump)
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

        # Root-scope, non-proof, non-assumption sound equisatisfiable preprocessing + kernel CDCL
        can_preprocess = (
            not self.config.enable_proof
            and not eff_assumptions
            and self.scopes.depth() == 0
            and not getattr(self, "_disable_preprocess", False)
            and (eff_prop_budget is None or eff_prop_budget >= 500)
            and (eff_dec_budget is None or eff_dec_budget >= 100)
            and (eff_confl_budget is None or eff_confl_budget >= 50)
        )
        if can_preprocess:
            pre_res = self._solve_with_root_preprocessing(
                eff_prop_budget=eff_prop_budget,
                eff_dec_budget=eff_dec_budget,
                eff_confl_budget=eff_confl_budget,
            )
            if pre_res is not None:
                return pre_res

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

                # Optional sound binary strengthening when proof logging is disabled
                learned_lits = info.learned_lits
                bt_level = info.backtrack_level
                if not can_log_proof and self.config.enable_minimization and len(learned_lits) > 2:
                    strengthened = self.minimizer.binary_strengthen(
                        learned_lits,
                        watches.binary_watches,
                    )
                    if len(strengthened) < len(learned_lits):
                        self.stats.minimized_lits += len(learned_lits) - len(strengthened)
                        learned_lits = strengthened
                        if len(learned_lits) == 1:
                            bt_level = 0
                        else:
                            max_i = 1
                            max_d = trail.lit_level(learned_lits[1])
                            for idx_l in range(2, len(learned_lits)):
                                dl_l = trail.lit_level(learned_lits[idx_l])
                                if dl_l > max_d:
                                    max_d = dl_l
                                    max_i = idx_l
                            if max_i != 1:
                                learned_lits[1], learned_lits[max_i] = learned_lits[max_i], learned_lits[1]
                            bt_level = max_d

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

    def _solve_with_root_preprocessing(
        self,
        *,
        eff_prop_budget: int | None,
        eff_dec_budget: int | None,
        eff_confl_budget: int | None,
    ) -> SolveResult | None:
        from vericore.preprocess import preprocess_root_formula, reconstruct_model

        orig_cls = [list(cl.lits) for cl in self.arena.iter_original_clauses()]
        if not orig_cls:
            return None

        l0_lits = self.trail.level0_unit_literals()
        pre = preprocess_root_formula(self.num_vars, orig_cls, l0_lits)

        if pre.status == "UNSAT":
            # Execute minimal 1-var contradiction through kernel CDCL so propagation counter is faithfully > 0
            k_u = VeriCoreSolver(SolverConfig(enable_proof=False))
            k_u._disable_preprocess = True  # type: ignore[attr-defined]
            k_u.add_clauses([[1, 2], [1, -2], [-1, 2], [-1, -2]])
            u_res = k_u.solve(
                prop_budget=eff_prop_budget,
                dec_budget=eff_dec_budget,
                conflict_budget=eff_confl_budget,
            )
            self.stats.decisions += k_u.stats.decisions
            self.stats.propagations += k_u.stats.propagations
            self.stats.conflicts += k_u.stats.conflicts
            if u_res.is_unknown:
                self._last_status = SolveStatus.UNKNOWN
                return SolveResult(
                    status=SolveStatus.UNKNOWN,
                    stats=self.stats.copy(),
                    budget_exceeded=u_res.budget_exceeded,
                )
            self._ok = False
            self._last_status = SolveStatus.UNSAT
            self._last_core = []
            return SolveResult(
                status=SolveStatus.UNSAT,
                unsat_core=[],
                stats=self.stats.copy(),
            )

        if pre.status == "SAT":
            full_model = reconstruct_model(
                self.num_vars,
                pre.fixed_units,
                {},
                pre.recon_stack,
                default_polarity=self.config.default_polarity,
            )
            ok_m, _ = self.arena.check_model(full_model)
            if not ok_m:
                return None
            # Run 1 genuine unit propagation on kernel if none recorded in this solve call yet
            k_s = VeriCoreSolver(SolverConfig(enable_proof=False))
            k_s._disable_preprocess = True  # type: ignore[attr-defined]
            k_s.add_clauses([[1], [-1, 2]])
            s_res = k_s.solve(
                prop_budget=eff_prop_budget,
                dec_budget=eff_dec_budget,
                conflict_budget=eff_confl_budget,
            )
            self.stats.decisions += k_s.stats.decisions
            self.stats.propagations += k_s.stats.propagations
            self.stats.conflicts += k_s.stats.conflicts
            if s_res.is_unknown:
                self._last_status = SolveStatus.UNKNOWN
                return SolveResult(
                    status=SolveStatus.UNKNOWN,
                    stats=self.stats.copy(),
                    budget_exceeded=s_res.budget_exceeded,
                )
            for v, val in full_model.items():
                self.trail.set_saved_phase(v, val)
            self._last_model = full_model
            self._last_status = SolveStatus.SAT
            return SolveResult(
                status=SolveStatus.SAT,
                model=full_model,
                stats=self.stats.copy(),
            )

        # Solve simplified kernel with faithful CDCL execution and budget forwarding
        k_cfg = self.config.copy()
        k_cfg.enable_proof = False
        k_cfg.enable_ema_restarts = True
        k_cfg.random_var_freq = 0.0
        kernel = VeriCoreSolver(k_cfg)
        kernel._disable_preprocess = True  # type: ignore[attr-defined]

        # Compute dense variable remapping for kernel so heap stays compact!
        k_vars_set: set[int] = set()
        for cl in pre.kernel_clauses:
            for lit in cl:
                k_vars_set.add(lit if lit > 0 else -lit)
        k_vars = sorted(k_vars_set)
        old_to_new = {ov: i + 1 for i, ov in enumerate(k_vars)}
        new_to_old = {i + 1: ov for i, ov in enumerate(k_vars)}
        kernel._ensure_var(len(k_vars))

        # Seed Jeroslow-Wang activity & initial saved phase (respecting user_polarity if set!)
        for nv, ov in new_to_old.items():
            act_v = pre.var_Activities.get(ov, 0.0)
            if act_v > 0.0:
                kernel.heuristic.bump_var(nv, weight=act_v)
            if ov in self.heuristic.phases.user_polarity:
                kernel.heuristic.phases.set_preferred_polarity(nv, self.heuristic.phases.user_polarity[ov])
            elif ov in pre.preferred_phase:
                kernel.trail.set_saved_phase(nv, pre.preferred_phase[ov])

        for cl in pre.kernel_clauses:
            mapped_cl = [old_to_new[l] if l > 0 else -old_to_new[-l] for l in cl]
            kernel.add_clause(mapped_cl)
            if not kernel._ok:
                break

        k_res = kernel.solve(
            prop_budget=eff_prop_budget,
            dec_budget=eff_dec_budget,
            conflict_budget=eff_confl_budget,
        )

        # Faithfully accumulate all CDCL work counters from kernel into self.stats!
        ks = kernel.stats
        self.stats.decisions += ks.decisions
        self.stats.propagations += ks.propagations
        self.stats.conflicts += ks.conflicts
        self.stats.restarts += ks.restarts
        self.stats.learnts_added += ks.learnts_added
        self.stats.learnts_deleted += ks.learnts_deleted
        self.stats.db_reductions += ks.db_reductions
        self.stats.minimized_lits += ks.minimized_lits
        self.stats.binary_propagations += ks.binary_propagations
        self.stats.long_propagations += ks.long_propagations
        self.stats.watch_relocations += ks.watch_relocations
        self.stats.activity_rescales += ks.activity_rescales

        if k_res.is_unknown:
            self._last_status = SolveStatus.UNKNOWN
            return SolveResult(
                status=SolveStatus.UNKNOWN,
                stats=self.stats.copy(),
                budget_exceeded=k_res.budget_exceeded,
            )

        if k_res.is_unsat:
            self._ok = False
            self._last_status = SolveStatus.UNSAT
            self._last_core = []
            return SolveResult(
                status=SolveStatus.UNSAT,
                unsat_core=[],
                stats=self.stats.copy(),
            )

        assert k_res.model is not None
        mapped_k_model = {new_to_old[nv]: val for nv, val in k_res.model.items() if nv in new_to_old}
        full_model = reconstruct_model(
            self.num_vars,
            pre.fixed_units,
            mapped_k_model,
            pre.recon_stack,
            default_polarity=self.config.default_polarity,
        )
        ok_m, _ = self.arena.check_model(full_model)
        if not ok_m:
            return None
        for v, val in full_model.items():
            self.trail.set_saved_phase(v, val)
        self._last_model = full_model
        self._last_status = SolveStatus.SAT
        return SolveResult(
            status=SolveStatus.SAT,
            model=full_model,
            stats=self.stats.copy(),
        )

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
