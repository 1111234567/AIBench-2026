"""1-UIP conflict analysis, asserting level computation, and resolution-chain builder."""

from __future__ import annotations

import heapq
from typing import Callable

from vericore.clauses import ClauseArena, compute_clause_lbd
from vericore.minimize import ClauseMinimizer
from vericore.trail import Trail
from vericore.types import ConflictInfo, lit_neg, lit_var


class ConflictAnalyzer:
    """Computes 1-UIP learned clauses, asserting backtrack levels, and proof chains."""

    def __init__(
        self,
        trail: Trail,
        arena: ClauseArena,
        minimizer: ClauseMinimizer | None = None,
    ) -> None:
        self.trail = trail
        self.arena = arena
        self.minimizer = minimizer
        self._seen: list[bool] = [False]
        self._seen_clear: list[int] = []

    def _ensure_capacity(self, num_vars: int) -> None:
        if len(self._seen) <= num_vars:
            self._seen.extend([False] * (num_vars + 1 - len(self._seen)))

    def _clear_seen(self) -> None:
        seen = self._seen
        for v in self._seen_clear:
            seen[v] = False
        self._seen_clear.clear()

    def _mark_seen(self, v: int) -> None:
        if not self._seen[v]:
            self._seen[v] = True
            self._seen_clear.append(v)

    def _complete_resolution_chain(
        self,
        base_chain: list[int],
        kept_vars: set[int],
        extra_vars_to_resolve: list[int],
    ) -> list[int]:
        """Resolve away level-0 and minimized literals in strict descending trail order.

        Each step resolves against `trail.reason[v]` where `v` is the highest trail
        position among remaining unresolved variables, guaranteeing a unique pivot
        and exact resolvent equality with `kept_vars`.
        """
        if not extra_vars_to_resolve:
            return base_chain

        trail = self.trail
        arena = self.arena
        chain = list(base_chain)
        heap: list[tuple[int, int]] = []
        queued: set[int] = set()

        for v in extra_vars_to_resolve:
            if v not in kept_vars and v not in queued:
                pos = trail.position_of(v)
                if pos >= 0 and trail.reason_of(v) is not None:
                    queued.add(v)
                    heapq.heappush(heap, (-pos, v))

        while heap:
            _, v = heapq.heappop(heap)
            r_cid = trail.reason_of(v)
            if r_cid is None:
                continue
            chain.append(r_cid)
            cl = arena.get(r_cid)
            for lit in cl.lits:
                rv = lit_var(lit)
                if rv == v or rv in kept_vars or rv in queued:
                    continue
                rpos = trail.position_of(rv)
                if rpos >= 0 and trail.reason_of(rv) is not None:
                    queued.add(rv)
                    heapq.heappush(heap, (-rpos, rv))

        return chain

    def analyze(
        self,
        conflict_cid: int,
        *,
        enable_minimization: bool = True,
        enable_proof: bool = False,
        on_bump_var: Callable[[int], None] | None = None,
    ) -> ConflictInfo:
        """Perform 1-UIP conflict analysis starting from `conflict_cid`."""
        trail = self.trail
        arena = self.arena
        self._ensure_capacity(trail.num_vars)
        cur_dl = trail.decision_level

        learned: list[int] = [0]  # Placeholder for 1-UIP asserting literal at index 0
        path_c = 0
        pivot_lit: int | None = None
        t_idx = trail.size() - 1
        cid: int | None = conflict_cid

        resolution_chain: list[int] = []
        level0_vars: list[int] = []

        while True:
            assert cid is not None
            cl = arena.get(cid)
            if enable_proof:
                resolution_chain.append(cid)
            if cl.learnt:
                arena.bump_activity(cid)

            pivot_v_skip = lit_var(pivot_lit) if pivot_lit is not None else 0
            for q in cl.lits:
                v = lit_var(q)
                if v == pivot_v_skip or self._seen[v]:
                    continue
                dl = trail.level(v)
                if dl == 0:
                    self._mark_seen(v)
                    level0_vars.append(v)
                    continue
                self._mark_seen(v)
                if on_bump_var is not None:
                    on_bump_var(v)
                if dl >= cur_dl:
                    path_c += 1
                else:
                    learned.append(q)

            # Walk trail backwards until we locate the next seen variable at cur_dl
            while t_idx >= 0:
                cand_lit = trail.entries[t_idx]
                cand_v = lit_var(cand_lit)
                t_idx -= 1
                if self._seen[cand_v]:
                    pivot_lit = cand_lit
                    break

            assert pivot_lit is not None
            pivot_v = lit_var(pivot_lit)
            self._seen[pivot_v] = False
            path_c -= 1
            if path_c <= 0:
                break
            cid = trail.reason_of(pivot_v)
            if cid is None:
                break

        # Place negated 1-UIP literal at learned[0]
        learned[0] = lit_neg(pivot_lit)

        # Recursive clause minimization (and exact proof-antecedent collection)
        minimized_count = 0
        minimized_vars: list[int] = []
        if enable_minimization and self.minimizer is not None and len(learned) > 1:
            learned, minimized_vars = self.minimizer.minimize(
                learned,
                self._seen,
                self._seen_clear,
            )
            minimized_count = len(minimized_vars)

        # Compute asserting backtrack level and place second-highest watch at learned[1]
        if len(learned) == 1:
            bt_level = 0
        else:
            max_idx = 1
            max_dl = trail.lit_level(learned[1])
            for idx in range(2, len(learned)):
                dl_i = trail.lit_level(learned[idx])
                if dl_i > max_dl:
                    max_dl = dl_i
                    max_idx = idx
            if max_idx != 1:
                learned[1], learned[max_idx] = learned[max_idx], learned[1]
            bt_level = max_dl

        lbd = compute_clause_lbd(learned, trail)

        if enable_proof:
            if not resolution_chain:
                resolution_chain = [conflict_cid]
            kept_vars = {lit_var(lit) for lit in learned}
            extra_vars = list(level0_vars) + list(minimized_vars)
            resolution_chain = self._complete_resolution_chain(
                resolution_chain,
                kept_vars,
                extra_vars,
            )

        self._clear_seen()
        return ConflictInfo(
            learned_lits=learned,
            backtrack_level=bt_level,
            lbd=lbd,
            resolution_chain=resolution_chain,
            minimized_count=minimized_count,
            level0_resolved_vars=level0_vars,
        )

    def analyze_level0_conflict(self, conflict_cid: int) -> list[int]:
        """Build exact linear-resolution chain deriving empty clause [] from level-0 conflict."""
        cl = self.arena.get(conflict_cid)
        initial_vars = [lit_var(lit) for lit in cl.lits]
        return self._complete_resolution_chain(
            [conflict_cid],
            set(),
            initial_vars,
        )
