"""Recursive learned-clause minimization with abstract decision-level bitmasking."""

from __future__ import annotations

from vericore.clauses import ClauseArena
from vericore.trail import Trail
from vericore.types import lit_var


def _abstract_level_mask(dl: int) -> int:
    """Map decision level `dl` to a 64-bit abstract level bit."""
    return 1 << (dl & 63)


class ClauseMinimizer:
    """Sorensson-Biere recursive learned-clause minimizer with memoized DFS."""

    def __init__(self, trail: Trail, arena: ClauseArena) -> None:
        self.trail = trail
        self.arena = arena
        # Memo states per variable during one minimization pass:
        # 0 = unknown, 1 = removable/in-learned, 2 = poisoned (not redundant)
        self._mark: list[int] = [0]
        self._dirty: list[int] = []
        self.total_calls: int = 0
        self.total_removed: int = 0

    def _ensure_capacity(self, num_vars: int) -> None:
        if len(self._mark) <= num_vars:
            self._mark.extend([0] * (num_vars + 1 - len(self._mark)))

    def _reset_marks(self) -> None:
        marks = self._mark
        for v in self._dirty:
            marks[v] = 0
        self._dirty.clear()

    def _set_mark(self, v: int, val: int) -> None:
        if self._mark[v] == 0:
            self._dirty.append(v)
        self._mark[v] = val

    def _is_redundant(self, start_var: int, abstract_levels: int) -> bool:
        """Return True iff `start_var` can be resolved away using only trail reasons
        terminating in level-0 units or literals already present in the learned clause.
        """
        trail = self.trail
        arena = self.arena
        marks = self._mark

        root_reason = trail.reason_of(start_var)
        if root_reason is None:
            return False

        # Explicit iterative DFS over antecedent implication subgraph
        stack: list[tuple[int, int, list[int]]] = [(start_var, 0, arena.get(root_reason).lits)]
        visited_path: list[int] = [start_var]
        in_path: set[int] = {start_var}

        while stack:
            cur_v, idx, lits = stack[-1]
            if idx >= len(lits):
                stack.pop()
                in_path.discard(cur_v)
                self._set_mark(cur_v, 1)
                continue

            stack[-1] = (cur_v, idx + 1, lits)
            lit = lits[idx]
            v = lit_var(lit)
            if v == cur_v:
                continue
            dl = trail.level(v)
            if dl == 0:
                continue

            mv = marks[v]
            if mv == 1 or v in in_path:
                continue
            if mv == 2:
                for pv in visited_path[1:]:
                    self._set_mark(pv, 2)
                return False

            if (abstract_levels & _abstract_level_mask(dl)) == 0:
                self._set_mark(v, 2)
                for pv in visited_path[1:]:
                    self._set_mark(pv, 2)
                return False

            r_cid = trail.reason_of(v)
            if r_cid is None:
                self._set_mark(v, 2)
                for pv in visited_path[1:]:
                    self._set_mark(pv, 2)
                return False

            in_path.add(v)
            visited_path.append(v)
            stack.append((v, 0, arena.get(r_cid).lits))

        return True

    def minimize(
        self,
        learned: list[int],
        seen: list[bool],
        seen_clear: list[int],
    ) -> tuple[list[int], list[int]]:
        """Eliminate redundant literals from `learned[1:]`.

        Returns `(minimized_learned, removed_vars)` where `removed_vars` lists
        every eliminated variable so proof generation can append their exact reasons.
        """
        _ = (seen, seen_clear)
        self.total_calls += 1
        if len(learned) <= 1:
            return learned, []

        trail = self.trail
        self._ensure_capacity(trail.num_vars)

        # Build abstract decision-level bitmask and mark all initial learned vars as 1
        abstract_levels = 0
        for idx in range(1, len(learned)):
            v = lit_var(learned[idx])
            self._set_mark(v, 1)
            dl = trail.level(v)
            if dl > 0:
                abstract_levels |= _abstract_level_mask(dl)

        kept: list[int] = [learned[0]]
        removed_vars: list[int] = []

        for idx in range(1, len(learned)):
            lit = learned[idx]
            v = lit_var(lit)
            if trail.reason_of(v) is None:
                kept.append(lit)
                continue
            if self._is_redundant(v, abstract_levels):
                removed_vars.append(v)
            else:
                kept.append(lit)

        self._reset_marks()
        self.total_removed += len(removed_vars)
        return kept, removed_vars

    def binary_strengthen(self, learned: list[int], binary_watches: list[list[object]]) -> list[int]:
        """Optional inverse-arc binary strengthening pass for very short learned clauses."""
        if len(learned) <= 2 or len(learned) > 8:
            return learned
        from vericore.types import lit_index, lit_neg
        uip_neg = lit_neg(learned[0])
        idx = lit_index(uip_neg)
        if idx >= len(binary_watches):
            return learned
        implied_by_uip: set[int] = set()
        for w in binary_watches[idx]:
            blocker = getattr(w, "blocker", 0)
            if blocker != 0:
                implied_by_uip.add(blocker)
        if not implied_by_uip:
            return learned
        out = [learned[0]]
        for lit in learned[1:]:
            if lit_neg(lit) not in implied_by_uip:
                out.append(lit)
        return out
