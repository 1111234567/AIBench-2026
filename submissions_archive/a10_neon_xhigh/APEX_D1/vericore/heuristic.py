"""VSIDS activity heap, phase-saving controller, and variable branching heuristic."""

from __future__ import annotations

import random

from vericore.trail import Trail
from vericore.types import (
    DEFAULT_POLARITY,
    DEFAULT_PRNG_SEED,
    DEFAULT_RANDOM_VAR_FREQ,
    DEFAULT_VAR_DECAY,
    UNASSIGNED,
)


class VSIDSHeap:
    """Indexed binary max-heap ordering variables by EVSDIS/VSIDS activity."""

    def __init__(self, var_decay: float = DEFAULT_VAR_DECAY) -> None:
        self.var_decay: float = float(var_decay)
        self.var_inc: float = 1.0
        self.num_vars: int = 0
        self.activity: list[float] = [0.0]
        self.heap: list[int] = []
        self.pos: list[int] = [-1]
        self.rescale_count: int = 0

    def ensure_var(self, var: int) -> None:
        if var <= self.num_vars:
            return
        old_n = self.num_vars
        needed = var - old_n
        self.activity.extend([0.0] * needed)
        self.pos.extend([-1] * needed)
        self.num_vars = var
        for v in range(old_n + 1, var + 1):
            self.insert(v)

    def _higher(self, v1: int, v2: int) -> bool:
        a1 = self.activity[v1]
        a2 = self.activity[v2]
        if a1 != a2:
            return a1 > a2
        return v1 < v2

    def _sift_up(self, idx: int) -> None:
        heap = self.heap
        pos = self.pos
        v = heap[idx]
        while idx > 0:
            parent = (idx - 1) >> 1
            pv = heap[parent]
            if self._higher(v, pv):
                heap[idx] = pv
                pos[pv] = idx
                idx = parent
            else:
                break
        heap[idx] = v
        pos[v] = idx

    def _sift_down(self, idx: int) -> None:
        heap = self.heap
        pos = self.pos
        n = len(heap)
        v = heap[idx]
        while True:
            left = (idx << 1) + 1
            if left >= n:
                break
            right = left + 1
            best = left
            if right < n and self._higher(heap[right], heap[left]):
                best = right
            bv = heap[best]
            if self._higher(bv, v):
                heap[idx] = bv
                pos[bv] = idx
                idx = best
            else:
                break
        heap[idx] = v
        pos[v] = idx

    def contains(self, var: int) -> bool:
        return var <= self.num_vars and self.pos[var] != -1

    def insert(self, var: int) -> None:
        if var > self.num_vars:
            self.ensure_var(var)
            return
        if self.pos[var] != -1:
            return
        idx = len(self.heap)
        self.heap.append(var)
        self.pos[var] = idx
        self._sift_up(idx)

    def pop_max(self) -> int | None:
        if not self.heap:
            return None
        top = self.heap[0]
        last = self.heap.pop()
        self.pos[top] = -1
        if self.heap:
            self.heap[0] = last
            self.pos[last] = 0
            self._sift_down(0)
        return top

    def increase(self, var: int) -> None:
        idx = self.pos[var]
        if idx != -1:
            self._sift_up(idx)

    def bump_var(self, var: int, weight: float = 1.0) -> None:
        """Increase variable activity by `weight * var_inc`, rescaling on overflow."""
        if var > self.num_vars:
            self.ensure_var(var)
        self.activity[var] += self.var_inc * weight
        if self.activity[var] > 1e100:
            self.rescale_activities()
        if self.pos[var] != -1:
            self._sift_up(self.pos[var])

    def decay(self) -> None:
        """Update variable activity increment after a conflict."""
        self.var_inc /= self.var_decay
        if self.var_inc > 1e100:
            self.rescale_activities()

    def rescale_activities(self) -> None:
        """Multiply all activities and `var_inc` by `1e-100` to preserve relative order."""
        scale = 1e-100
        act = self.activity
        for v in range(1, self.num_vars + 1):
            act[v] *= scale
        self.var_inc *= scale
        self.rescale_count += 1

    def rebuild(self, trail: Trail) -> None:
        """Reinsert all unassigned variables into the heap cleanly."""
        self.heap.clear()
        for v in range(1, self.num_vars + 1):
            self.pos[v] = -1
        for v in range(1, self.num_vars + 1):
            if trail.values[v] == UNASSIGNED:
                self.insert(v)

    def top_variables(self, limit: int = 10) -> list[tuple[int, float]]:
        pairs = [(v, self.activity[v]) for v in range(1, self.num_vars + 1)]
        pairs.sort(key=lambda item: (-item[1], item[0]))
        return pairs[:limit]

    def is_empty(self) -> bool:
        return not self.heap


class PhaseController:
    """Manages polarity selection, phase saving, and target-phase bookkeeping."""

    def __init__(
        self,
        default_polarity: bool = DEFAULT_POLARITY,
        enable_phase_saving: bool = True,
    ) -> None:
        self.default_polarity: bool = bool(default_polarity)
        self.enable_phase_saving: bool = bool(enable_phase_saving)
        self.user_polarity: dict[int, bool] = {}
        self.target_phase: dict[int, bool] = {}
        self.best_trail_size: int = 0
        self.restart_hooks_called: int = 0
        self.use_target_rephasing: bool = False
        self._rephase_mode: int = 0

    def set_preferred_polarity(self, var: int, polarity: bool) -> None:
        self.user_polarity[var] = bool(polarity)

    def clear_preferred_polarity(self, var: int) -> None:
        self.user_polarity.pop(var, None)

    def choose_polarity(self, var: int, trail: Trail) -> bool:
        if var in self.user_polarity:
            return self.user_polarity[var]
        if self.use_target_rephasing and self._rephase_mode == 1:
            tp = self.target_phase.get(var)
            if tp is not None:
                return tp
        if self.enable_phase_saving:
            return trail.get_saved_phase(var)
        return self.default_polarity

    def capture_target_phases(self, trail: Trail) -> None:
        """Record current trail polarities whenever a deeper consistent trail is reached."""
        sz = trail.size()
        if sz > self.best_trail_size:
            self.best_trail_size = sz
            for lit in trail.entries:
                v = lit if lit > 0 else -lit
                self.target_phase[v] = (lit > 0)

    def on_restart(self, trail: Trail) -> None:
        """Hook invoked immediately after backtracking to level 0 on a restart."""
        self.restart_hooks_called += 1
        if self.use_target_rephasing:
            # Alternate between saved-phase and target-phase exploration (Kissat-style)
            cycle = self.restart_hooks_called % 6
            if cycle in (1, 2):
                self._rephase_mode = 1
            else:
                self._rephase_mode = 0
        if self.restart_hooks_called % 8 == 0:
            self.best_trail_size = max(trail.size(), self.best_trail_size // 2)


class BranchHeuristic:
    """Combines VSIDSHeap, PhaseController, and deterministic random tie-breaking."""

    def __init__(
        self,
        var_decay: float = DEFAULT_VAR_DECAY,
        default_polarity: bool = DEFAULT_POLARITY,
        enable_phase_saving: bool = True,
        random_var_freq: float = DEFAULT_RANDOM_VAR_FREQ,
        prng_seed: int = DEFAULT_PRNG_SEED,
    ) -> None:
        self.vsids = VSIDSHeap(var_decay=var_decay)
        self.phases = PhaseController(
            default_polarity=default_polarity,
            enable_phase_saving=enable_phase_saving,
        )
        self.random_var_freq: float = float(random_var_freq)
        self._rng = random.Random(int(prng_seed))
        self.decision_disabled: set[int] = set()

    def ensure_var(self, var: int) -> None:
        self.vsids.ensure_var(var)

    def disable_decision(self, var: int) -> None:
        """Prevent variable `var` (e.g. internal scope guard) from being chosen as a decision."""
        self.decision_disabled.add(var)

    def enable_decision(self, var: int) -> None:
        self.decision_disabled.discard(var)

    def on_unassign(self, var: int) -> None:
        if var not in self.decision_disabled:
            self.vsids.insert(var)

    def bump_var(self, var: int, weight: float = 1.0) -> None:
        self.vsids.bump_var(var, weight=weight)

    def decay(self) -> None:
        self.vsids.decay()

    def on_restart(self, trail: Trail) -> None:
        self.phases.on_restart(trail)

    def seed_jeroslow_wang(self, clauses: list[list[int]], trail: Trail) -> None:
        """Seed initial VSIDS activity and saved polarity via two-sided Jeroslow-Wang scores."""
        n = self.vsids.num_vars
        if n <= 0:
            return
        pos_w = [0.0] * (n + 1)
        neg_w = [0.0] * (n + 1)
        for cl in clauses:
            ln = len(cl)
            if ln == 0:
                continue
            w = 2.0 ** (-min(ln, 10))
            for lit in cl:
                if lit > 0:
                    if lit <= n:
                        pos_w[lit] += w
                else:
                    v = -lit
                    if v <= n:
                        neg_w[v] += w
        for v in range(1, n + 1):
            if v in self.decision_disabled:
                continue
            pw = pos_w[v]
            nw = neg_w[v]
            tot = pw + nw
            if tot > 0.0:
                self.vsids.activity[v] = tot + 0.25 * (pw * nw)
                if self.phases.enable_phase_saving:
                    # Only override default polarity when positive/negative weights are not
                    # dominated by all-negative AMO binary exclusion pairs
                    if pw > 0.0 and nw > 0.0 and (nw <= 4.0 * pw):
                        trail.saved_phase[v] = (pw >= nw)
        self.vsids.rebuild(trail)

    def pick_branch_lit(self, trail: Trail) -> int | None:
        """Select the next unassigned decision literal using VSIDS + phase saving."""
        # Occasional deterministic random decision among unassigned variables
        if self.random_var_freq > 0.0 and self.vsids.heap:
            if self._rng.random() < self.random_var_freq:
                cand = self.vsids.heap[self._rng.randrange(len(self.vsids.heap))]
                if cand not in self.decision_disabled and trail.values[cand] == UNASSIGNED:
                    pol = self.phases.choose_polarity(cand, trail)
                    return cand if pol else -cand

        while True:
            v = self.vsids.pop_max()
            if v is None:
                return None
            if v in self.decision_disabled:
                continue
            if trail.values[v] == UNASSIGNED:
                pol = self.phases.choose_polarity(v, trail)
                return v if pol else -v
