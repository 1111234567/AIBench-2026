"""Incremental scope stack (push/pop) and assumption / UNSAT-core manager."""

from __future__ import annotations

from typing import Callable

from vericore.clauses import ClauseArena
from vericore.trail import Trail
from vericore.types import ScopeFrame, UNASSIGNED, lit_neg, lit_var


class ScopeManager:
    """Manages nested incremental push()/pop() contexts via activation literals."""

    def __init__(self) -> None:
        self.frames: list[ScopeFrame] = []
        self._active_guard_lits: list[int] = []
        self.retracted_lits: list[int] = []
        self._all_scope_vars: set[int] = set()

    def depth(self) -> int:
        return len(self.frames)

    def current_guard_lit(self) -> int | None:
        if not self.frames:
            return None
        return self.frames[-1].activation_lit

    def active_literals(self) -> list[int]:
        """Return all currently active scope activation literals."""
        return list(self._active_guard_lits)

    def is_scope_var(self, var: int) -> bool:
        return var in self._all_scope_vars

    def push(
        self,
        alloc_var: Callable[[], int],
        clauses_before: int,
        vars_before: int,
    ) -> ScopeFrame:
        """Open a new nested scope guarded by a fresh activation literal."""
        act_var = alloc_var()
        act_lit = act_var
        frame = ScopeFrame(
            depth=len(self.frames) + 1,
            activation_lit=act_lit,
            clauses_before=clauses_before,
            vars_before=vars_before,
        )
        self.frames.append(frame)
        self._active_guard_lits.append(act_lit)
        self._all_scope_vars.add(act_var)
        return frame

    def pop(self) -> ScopeFrame:
        """Close the innermost scope and retract its activation literal."""
        if not self.frames:
            raise IndexError("Cannot pop(): no active scope on stack")
        frame = self.frames.pop()
        act_lit = frame.activation_lit
        if self._active_guard_lits and self._active_guard_lits[-1] == act_lit:
            self._active_guard_lits.pop()
        elif act_lit in self._active_guard_lits:
            self._active_guard_lits.remove(act_lit)
        self.retracted_lits.append(lit_neg(act_lit))
        return frame

    def guard_clause(self, lits: list[int]) -> list[int]:
        """Guard a clause with the negated innermost active scope literal, if any."""
        cur = self.current_guard_lit()
        if cur is None:
            return list(lits)
        neg_act = lit_neg(cur)
        if neg_act in lits:
            return list(lits)
        return list(lits) + [neg_act]


class AssumptionManager:
    """Prepares incremental assumption solves and extracts sound UNSAT cores."""

    def __init__(self, trail: Trail, arena: ClauseArena) -> None:
        self.trail = trail
        self.arena = arena
        self.last_assumptions: list[int] = []
        self.last_core: list[int] = []

    def prepare_solve(
        self,
        new_eff_assumptions: list[int],
        *,
        save_phase: bool = True,
        on_unassign: Callable[[int], None] | None = None,
    ) -> None:
        """Prepare incremental solver state before solving with `new_eff_assumptions`."""
        if self.trail.decision_level > 0:
            self.trail.backtrack(0, save_phase=save_phase, on_unassign=on_unassign)
        self.last_assumptions = list(new_eff_assumptions)
        self.last_core = []

    def extract_unsat_core_from_lit(
        self,
        conflicting_lit: int,
        user_assumptions: list[int],
        scope_mgr: ScopeManager,
    ) -> list[int]:
        """Analyze conflict when assumption `conflicting_lit` is already falsified.

        Walks transitively backwards through reason clauses on the trail to recover
        all original user assumption literals responsible for implying `~conflicting_lit`.
        """
        trail = self.trail
        arena = self.arena
        user_set = set(user_assumptions)
        core: list[int] = []
        core_seen: set[int] = set()

        def _emit(lit: int) -> None:
            if lit in user_set and not scope_mgr.is_scope_var(lit_var(lit)):
                if lit not in core_seen:
                    core_seen.add(lit)
                    core.append(lit)

        _emit(conflicting_lit)

        v_conf = lit_var(conflicting_lit)
        if trail.level(v_conf) == 0:
            # Falsified by root level-0 formula alone: conflicting_lit itself is the core
            self.last_core = core
            return list(core)

        r_cid = trail.reason_of(v_conf)
        if r_cid is not None:
            seen_vars: set[int] = {v_conf}
            stack: list[int] = []
            for lit in arena.get(r_cid).lits:
                rv = lit_var(lit)
                if rv == v_conf or trail.level(rv) == 0 or rv in seen_vars:
                    continue
                seen_vars.add(rv)
                stack.append(rv)
            while stack:
                rv = stack.pop()
                rc = trail.reason_of(rv)
                if rc is None:
                    cand = rv if trail.var_value(rv) == 1 else -rv
                    _emit(cand)
                else:
                    for lit in arena.get(rc).lits:
                        nv = lit_var(lit)
                        if nv == rv or trail.level(nv) == 0 or nv in seen_vars:
                            continue
                        seen_vars.add(nv)
                        stack.append(nv)

        self.last_core = core
        return list(core)

    def extract_unsat_core_from_clause(
        self,
        conflict_cid: int,
        user_assumptions: list[int],
        scope_mgr: ScopeManager,
    ) -> list[int]:
        """Extract sound UNSAT core when BCP conflicts at or below assumption level."""
        trail = self.trail
        arena = self.arena
        user_set = set(user_assumptions)
        core: list[int] = []
        core_seen: set[int] = set()

        def _emit(lit: int) -> None:
            if lit in user_set and not scope_mgr.is_scope_var(lit_var(lit)):
                if lit not in core_seen:
                    core_seen.add(lit)
                    core.append(lit)

        cl0 = arena.get(conflict_cid)
        seen_vars: set[int] = set()
        stack: list[int] = []
        for lit in cl0.lits:
            v = lit_var(lit)
            if trail.level(v) > 0 and v not in seen_vars:
                seen_vars.add(v)
                stack.append(v)

        while stack:
            rv = stack.pop()
            rc = trail.reason_of(rv)
            if rc is None:
                cand = rv if trail.var_value(rv) == 1 else -rv
                _emit(cand)
            else:
                for lit in arena.get(rc).lits:
                    nv = lit_var(lit)
                    if nv == rv or trail.level(nv) == 0 or nv in seen_vars:
                        continue
                    seen_vars.add(nv)
                    stack.append(nv)

        self.last_core = core
        return list(core)

    def normalize_assumptions(self, raw_assumptions: list[int] | None) -> tuple[list[int], list[int] | None]:
        """Deduplicate assumptions and detect direct (a, -a) contradictions immediately."""
        if not raw_assumptions:
            return [], None
        seen: set[int] = set()
        deduped: list[int] = []
        for lit in raw_assumptions:
            iv = int(lit)
            if iv == 0:
                raise ValueError("Assumption literal cannot be 0")
            if -iv in seen:
                return [], [-iv, iv]
            if iv not in seen:
                seen.add(iv)
                deduped.append(iv)
        return deduped, None

    def validate_core_subset(self, core: list[int], user_assumptions: list[int]) -> bool:
        """Verify every literal in `core` belongs to the original user assumption set."""
        uset = set(user_assumptions)
        return all(lit in uset for lit in core)
