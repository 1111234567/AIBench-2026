"""Assignment trail, decision-level indexing, reason tracking, and phase persistence."""

from __future__ import annotations

from typing import Callable

from vericore.types import FALSE_VAL, TRUE_VAL, UNASSIGNED, lit_var


class Trail:
    """Tracks variable truth assignments, decision levels, reasons, and propagation queue."""

    def __init__(self, default_polarity: bool = False) -> None:
        self.default_polarity: bool = bool(default_polarity)
        self.num_vars: int = 0
        # Index 0 is unused sentinel; variables are 1..num_vars
        self.values: list[int] = [UNASSIGNED]
        self.levels: list[int] = [-1]
        self.reason: list[int | None] = [None]
        self.trail_pos: list[int] = [-1]
        self.saved_phase: list[bool] = [self.default_polarity]
        self.entries: list[int] = []
        self.trail_lim: list[int] = []
        self.qhead: int = 0

    def ensure_var(self, var: int) -> None:
        """Grow internal arrays to accommodate variable `var` (>= 1)."""
        if var <= self.num_vars:
            return
        needed = var - self.num_vars
        self.values.extend([UNASSIGNED] * needed)
        self.levels.extend([-1] * needed)
        self.reason.extend([None] * needed)
        self.trail_pos.extend([-1] * needed)
        self.saved_phase.extend([self.default_polarity] * needed)
        self.num_vars = var

    @property
    def decision_level(self) -> int:
        return len(self.trail_lim)

    def size(self) -> int:
        return len(self.entries)

    def pending_count(self) -> int:
        return len(self.entries) - self.qhead

    def has_pending(self) -> bool:
        return self.qhead < len(self.entries)

    def next_to_propagate(self) -> int:
        lit = self.entries[self.qhead]
        self.qhead += 1
        return lit

    def var_value(self, var: int) -> int:
        return self.values[var]

    def lit_value(self, lit: int) -> int:
        if lit > 0:
            return self.values[lit]
        return -self.values[-lit]

    def is_assigned(self, var: int) -> bool:
        return self.values[var] != UNASSIGNED

    def is_true(self, lit: int) -> bool:
        return self.lit_value(lit) == TRUE_VAL

    def is_false(self, lit: int) -> bool:
        return self.lit_value(lit) == FALSE_VAL

    def level(self, var: int) -> int:
        return self.levels[var]

    def lit_level(self, lit: int) -> int:
        return self.levels[lit if lit > 0 else -lit]

    def reason_of(self, var: int) -> int | None:
        return self.reason[var]

    def position_of(self, var: int) -> int:
        return self.trail_pos[var]

    def new_decision_level(self) -> int:
        """Push a new decision-level boundary onto trail_lim."""
        self.trail_lim.append(len(self.entries))
        return len(self.trail_lim)

    def enqueue(self, lit: int, reason_cid: int | None = None) -> bool:
        """Assign literal `lit` to TRUE on the trail.

        Returns False if `lit` is already falsified (contradiction), else True.
        """
        v = lit if lit > 0 else -lit
        if v > self.num_vars:
            self.ensure_var(v)
        cur = self.values[v]
        want = TRUE_VAL if lit > 0 else FALSE_VAL
        if cur != UNASSIGNED:
            return cur == want
        self.values[v] = want
        self.levels[v] = len(self.trail_lim)
        self.reason[v] = reason_cid
        self.trail_pos[v] = len(self.entries)
        self.entries.append(lit)
        return True

    def backtrack(
        self,
        target_level: int,
        *,
        save_phase: bool = True,
        on_unassign: Callable[[int], None] | None = None,
    ) -> int:
        """Undo all assignments strictly above `target_level`.

        Returns the number of variables unassigned.
        """
        if target_level < 0:
            target_level = 0
        cur_dl = len(self.trail_lim)
        if cur_dl <= target_level:
            return 0
        cut = self.trail_lim[target_level]
        unassigned = 0
        for idx in range(len(self.entries) - 1, cut - 1, -1):
            lit = self.entries[idx]
            v = lit if lit > 0 else -lit
            if save_phase:
                self.saved_phase[v] = (self.values[v] == TRUE_VAL)
            self.values[v] = UNASSIGNED
            self.levels[v] = -1
            self.reason[v] = None
            self.trail_pos[v] = -1
            if on_unassign is not None:
                on_unassign(v)
            unassigned += 1
        del self.entries[cut:]
        del self.trail_lim[target_level:]
        self.qhead = min(self.qhead, len(self.entries))
        return unassigned

    def level_slice(self, dl: int) -> list[int]:
        """Return all literals assigned at exact decision level `dl`."""
        if dl < 0 or dl > len(self.trail_lim):
            return []
        start = 0 if dl == 0 else self.trail_lim[dl - 1]
        end = self.trail_lim[dl] if dl < len(self.trail_lim) else len(self.entries)
        return list(self.entries[start:end])

    def decision_literal_at(self, dl: int) -> int | None:
        """Return the first literal assigned at decision level `dl` (>= 1), or None."""
        if dl < 1 or dl > len(self.trail_lim):
            return None
        start = self.trail_lim[dl - 1]
        end = self.trail_lim[dl] if dl < len(self.trail_lim) else len(self.entries)
        if start >= end:
            return None
        return self.entries[start]

    def level0_unit_literals(self) -> list[int]:
        """Return all root-level (level-0) literals currently forced on the trail."""
        return self.level_slice(0)

    def level0_propagated_vars(self) -> list[int]:
        """Return variables assigned at level 0 via unit propagation (non-None reason)."""
        end = self.trail_lim[0] if self.trail_lim else len(self.entries)
        out: list[int] = []
        for idx in range(end):
            lit = self.entries[idx]
            v = lit if lit > 0 else -lit
            if self.reason[v] is not None:
                out.append(v)
        return out

    def count_by_level(self) -> dict[int, int]:
        """Return mapping from decision level to number of assigned literals."""
        counts: dict[int, int] = {}
        for dl in range(len(self.trail_lim) + 1):
            start = 0 if dl == 0 else self.trail_lim[dl - 1]
            end = self.trail_lim[dl] if dl < len(self.trail_lim) else len(self.entries)
            counts[dl] = end - start
        return counts

    def snapshot_model(self, max_var: int | None = None) -> dict[int, bool]:
        """Export complete boolean model for variables `1..max_var`."""
        hi = self.num_vars if max_var is None else min(max_var, self.num_vars)
        model: dict[int, bool] = {}
        for v in range(1, hi + 1):
            val = self.values[v]
            if val == TRUE_VAL:
                model[v] = True
            elif val == FALSE_VAL:
                model[v] = False
            else:
                model[v] = bool(self.saved_phase[v])
        return model

    def set_saved_phase(self, var: int, polarity: bool) -> None:
        if var > self.num_vars:
            self.ensure_var(var)
        self.saved_phase[var] = bool(polarity)

    def get_saved_phase(self, var: int) -> bool:
        if var > self.num_vars:
            return self.default_polarity
        return self.saved_phase[var]

    def is_complete(self, max_var: int | None = None) -> bool:
        hi = self.num_vars if max_var is None else min(max_var, self.num_vars)
        for v in range(1, hi + 1):
            if self.values[v] == UNASSIGNED:
                return False
        return True

    def validate_invariants(self) -> list[str]:
        """Check internal consistency of trail arrays, positions, and level boundaries."""
        errors: list[str] = []
        if self.qhead < 0 or self.qhead > len(self.entries):
            errors.append(f"qhead out of bounds: {self.qhead} vs {len(self.entries)}")
        seen: set[int] = set()
        for idx, lit in enumerate(self.entries):
            v = lit_var(lit)
            if v in seen:
                errors.append(f"Duplicate variable {v} on trail at pos {idx}")
            seen.add(v)
            if self.trail_pos[v] != idx:
                errors.append(f"trail_pos mismatch for var {v}: {self.trail_pos[v]} != {idx}")
            expected_val = TRUE_VAL if lit > 0 else FALSE_VAL
            if self.values[v] != expected_val:
                errors.append(f"value mismatch for var {v}: {self.values[v]} != {expected_val}")
        for v in range(1, self.num_vars + 1):
            if v not in seen:
                if self.values[v] != UNASSIGNED:
                    errors.append(f"Off-trail var {v} still has value {self.values[v]}")
                if self.levels[v] != -1:
                    errors.append(f"Off-trail var {v} still has level {self.levels[v]}")
                if self.reason[v] is not None:
                    errors.append(f"Off-trail var {v} still has reason {self.reason[v]}")
        prev_lim = 0
        for dl_idx, lim in enumerate(self.trail_lim):
            if lim < prev_lim or lim > len(self.entries):
                errors.append(f"Invalid trail_lim[{dl_idx}]={lim} (prev={prev_lim})")
            prev_lim = lim
        return errors
