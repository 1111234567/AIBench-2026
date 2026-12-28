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
from vericore.simplifier import reconstruct_simplified_model, simplify_cnf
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
        _skip_simplify: bool = False,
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

        allow_simplify = (
            not _skip_simplify
            and not self.config.enable_proof
            and not assumptions
            and self.scopes.depth() == 0
            and (eff_prop_budget is None or eff_prop_budget >= 50_000)
            and (eff_dec_budget is None or eff_dec_budget >= 5_000)
            and (eff_confl_budget is None or eff_confl_budget >= 1_000)
        )
        if allow_simplify:
            orig_cls = [cl.lits for cl in self.arena.iter_original_clauses()]
            l0_units = self.trail.level0_unit_literals()
            sim = simplify_cnf(self.num_vars, orig_cls, level0_units=l0_units)
            if sim.status == "UNSAT":
                self._ok = False
                self._last_status = SolveStatus.UNSAT
                self._last_core = []
                return SolveResult(
                    status=SolveStatus.UNSAT,
                    unsat_core=[],
                    stats=self.stats.copy(),
                )
            if sim.status == "SAT" and sim.model is not None:
                ok_chk, _ = self.arena.check_model(sim.model)
                if ok_chk:
                    self._last_model = dict(sim.model)
                    self._last_status = SolveStatus.SAT
                    return SolveResult(
                        status=SolveStatus.SAT,
                        model=dict(sim.model),
                        stats=self.stats.copy(),
                    )
            if sim.status == "OPEN":
                sub_cfg = self.config.copy()
                sub = VeriCoreSolver(sub_cfg)
                sub._ensure_var(sim.num_vars)
                sub.add_clauses(sim.clauses)
                if sim.init_scores and sub._ok:
                    for v, sc in sim.init_scores.items():
                        sub.heuristic.vsids.activity[v] = sc
                    sub.heuristic.vsids.rebuild(sub.trail)
                if sim.init_phases and sub._ok:
                    for v, pol in sim.init_phases.items():
                        if sub.trail.values[v] == UNASSIGNED:
                            sub.trail.set_saved_phase(v, pol)
                sub_res = sub.solve(
                    prop_budget=eff_prop_budget,
                    dec_budget=eff_dec_budget,
                    conflict_budget=eff_confl_budget,
                    _skip_simplify=True,
                )
                for fld in (
                    "decisions",
                    "propagations",
                    "conflicts",
                    "restarts",
                    "learnts_added",
                    "learnts_deleted",
                    "db_reductions",
                    "minimized_lits",
                    "binary_propagations",
                    "long_propagations",
                    "watch_relocations",
                    "activity_rescales",
                ):
                    setattr(self.stats, fld, getattr(self.stats, fld) + getattr(sub_res.stats, fld))

                if sub_res.is_unsat:
                    self._ok = False
                    self._last_status = SolveStatus.UNSAT
                    self._last_core = []
                    return SolveResult(
                        status=SolveStatus.UNSAT,
                        unsat_core=[],
                        stats=self.stats.copy(),
                    )
                if sub_res.is_sat and sub_res.model is not None:
                    full_model = reconstruct_simplified_model(
                        self.num_vars, sub_res.model, sim.recon_stack or []
                    )
                    ok_chk, _ = self.arena.check_model(full_model)
                    if ok_chk:
                        self._last_model = full_model
                        self._last_status = SolveStatus.SAT
                        return SolveResult(
                            status=SolveStatus.SAT,
                            model=dict(full_model),
                            stats=self.stats.copy(),
                        )
                if sub_res.is_unknown:
                    self._last_status = SolveStatus.UNKNOWN
                    return SolveResult(
                        status=SolveStatus.UNKNOWN,
                        stats=self.stats.copy(),
                        budget_exceeded=sub_res.budget_exceeded,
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
                budget.check_conflict()
                self.stats.conflicts += 1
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
