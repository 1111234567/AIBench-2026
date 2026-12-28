"""Two-watched-literal watch manager and Boolean Constraint Propagation (BCP) engine."""

from __future__ import annotations

from vericore.clauses import Clause, ClauseArena
from vericore.trail import Trail
from vericore.types import (
    FALSE_VAL,
    SolverStats,
    TRUE_VAL,
    UNASSIGNED,
    WatchEntry,
    lit_index,
    lit_neg,
)


class WatchManager:
    """Maintains separate binary-clause and long-clause watch lists per literal."""

    def __init__(self) -> None:
        self.num_vars: int = 0
        # Dense arrays indexed by lit_index(lit): indices 0, 1 unused; +v -> 2v, -v -> 2v+1
        self.binary_watches: list[list[WatchEntry]] = [[], []]
        self.long_watches: list[list[WatchEntry]] = [[], []]

    def ensure_var(self, var: int) -> None:
        if var <= self.num_vars:
            return
        needed = var - self.num_vars
        for _ in range(needed * 2):
            self.binary_watches.append([])
            self.long_watches.append([])
        self.num_vars = var

    def attach_clause(self, cl: Clause) -> None:
        """Attach two-watched-literal watchers for a binary or long clause."""
        n = len(cl.lits)
        if n < 2:
            return
        l0 = cl.lits[0]
        l1 = cl.lits[1]
        v0 = l0 if l0 > 0 else -l0
        v1 = l1 if l1 > 0 else -l1
        mx = v0 if v0 > v1 else v1
        if mx > self.num_vars:
            self.ensure_var(mx)
        if n == 2:
            self.binary_watches[lit_index(l0)].append(WatchEntry(cid=cl.cid, blocker=l1))
            self.binary_watches[lit_index(l1)].append(WatchEntry(cid=cl.cid, blocker=l0))
        else:
            self.long_watches[lit_index(l0)].append(WatchEntry(cid=cl.cid, blocker=l1))
            self.long_watches[lit_index(l1)].append(WatchEntry(cid=cl.cid, blocker=l0))

    def detach_clause(self, cl: Clause) -> None:
        """Remove watchers for `cl` from either binary or long watch lists."""
        n = len(cl.lits)
        if n < 2:
            return
        l0 = cl.lits[0]
        l1 = cl.lits[1]
        target_table = self.binary_watches if n == 2 else self.long_watches
        self._remove_entry(target_table[lit_index(l0)], cl.cid)
        self._remove_entry(target_table[lit_index(l1)], cl.cid)

    @staticmethod
    def _remove_entry(wlist: list[WatchEntry], cid: int) -> bool:
        for idx in range(len(wlist)):
            if wlist[idx].cid == cid:
                wlist[idx] = wlist[-1]
                wlist.pop()
                return True
        return False

    def clear(self) -> None:
        for idx in range(len(self.binary_watches)):
            self.binary_watches[idx].clear()
            self.long_watches[idx].clear()

    def rebuild_from_arena(self, arena: ClauseArena) -> int:
        """Rebuild all watch lists cleanly from active clauses in `arena`."""
        self.clear()
        attached = 0
        for cl in arena.iter_original_clauses():
            if len(cl.lits) >= 2:
                self.attach_clause(cl)
                attached += 1
        for cl in arena.iter_learnt_clauses():
            if len(cl.lits) >= 2:
                self.attach_clause(cl)
                attached += 1
        return attached

    def watch_counts(self) -> dict[str, int]:
        bin_tot = sum(len(ws) for ws in self.binary_watches)
        lng_tot = sum(len(ws) for ws in self.long_watches)
        return {
            "binary_entries": bin_tot,
            "long_entries": lng_tot,
            "total_entries": bin_tot + lng_tot,
        }

    def verify_invariants(self, arena: ClauseArena, trail: Trail) -> list[str]:
        """Verify 2WL invariants for all active clauses under the current trail."""
        errors: list[str] = []
        all_active = arena.iter_original_clauses() + arena.iter_learnt_clauses()
        for cl in all_active:
            if len(cl.lits) < 2:
                continue
            l0, l1 = cl.lits[0], cl.lits[1]
            table = self.binary_watches if len(cl.lits) == 2 else self.long_watches
            has0 = any(w.cid == cl.cid for w in table[lit_index(l0)])
            has1 = any(w.cid == cl.cid for w in table[lit_index(l1)])
            if not has0 or not has1:
                errors.append(f"Clause {cl.cid} missing watch (has0={has0}, has1={has1})")
            v0 = trail.lit_value(l0)
            v1 = trail.lit_value(l1)
            if v0 == FALSE_VAL or v1 == FALSE_VAL:
                # If a watched literal is false, clause must be satisfied or all non-watched false
                if v0 != TRUE_VAL and v1 != TRUE_VAL:
                    non_false_tail = [k for k in range(2, len(cl.lits)) if trail.lit_value(cl.lits[k]) != FALSE_VAL]
                    if non_false_tail:
                        errors.append(
                            f"Clause {cl.cid} violates 2WL invariant: false watch with non-false tail {non_false_tail}"
                        )
        return errors


class Propagator:
    """Boolean Constraint Propagation (BCP) over WatchManager + ClauseArena + Trail."""

    def __init__(
        self,
        trail: Trail,
        arena: ClauseArena,
        watches: WatchManager,
        stats: SolverStats,
    ) -> None:
        self.trail = trail
        self.arena = arena
        self.watches = watches
        self.stats = stats

    def propagate(self, prop_budget: int | None = None) -> int | None:
        """Propagate all queued literals on the trail until fixpoint or conflict.

        Returns conflicting clause ID (`cid`), or `None` if propagation succeeds.
        """
        trail = self.trail
        arena = self.arena
        bin_watches = self.watches.binary_watches
        lng_watches = self.watches.long_watches
        stats = self.stats
        values = trail.values

        while trail.qhead < len(trail.entries):
            if prop_budget is not None and stats.propagations >= prop_budget:
                return -1  # Sentinel for budget exhausted
            p = trail.entries[trail.qhead]
            trail.qhead += 1
            stats.propagations += 1

            false_lit = -p
            f_idx = lit_index(false_lit)

            # 1. Fast-path binary clause propagation (never relocates)
            bws = bin_watches[f_idx]
            for bw in bws:
                other = bw.blocker
                oval = values[other] if other > 0 else -values[-other]
                if oval == TRUE_VAL:
                    continue
                if oval == FALSE_VAL:
                    trail.qhead = len(trail.entries)
                    return bw.cid
                stats.binary_propagations += 1
                trail.enqueue(other, reason_cid=bw.cid)

            # 2. Long-clause two-watched-literal propagation with swap-pop compaction
            ws = lng_watches[f_idx]
            i = 0
            while i < len(ws):
                w = ws[i]
                blk = w.blocker
                bval = values[blk] if blk > 0 else -values[-blk]
                if bval == TRUE_VAL:
                    i += 1
                    continue

                if arena.is_deleted(w.cid):
                    ws[i] = ws[-1]
                    ws.pop()
                    continue

                cl = arena.get(w.cid)
                lits = cl.lits
                if lits[0] == false_lit:
                    lits[0], lits[1] = lits[1], lits[0]

                first = lits[0]
                fval = values[first] if first > 0 else -values[-first]
                if fval == TRUE_VAL:
                    w.blocker = first
                    i += 1
                    continue

                # Scan tail literals lits[2:] for a non-false replacement watch
                replaced = False
                n_lits = len(lits)
                for k in range(2, n_lits):
                    cand = lits[k]
                    cval = values[cand] if cand > 0 else -values[-cand]
                    if cval != FALSE_VAL:
                        lits[1], lits[k] = cand, lits[1]
                        lng_watches[lit_index(cand)].append(
                            WatchEntry(cid=cl.cid, blocker=first)
                        )
                        ws[i] = ws[-1]
                        ws.pop()
                        stats.watch_relocations += 1
                        replaced = True
                        break

                if replaced:
                    continue

                # No replacement found: clause is unit on `first` or conflicting!
                w.blocker = first
                if fval == FALSE_VAL:
                    trail.qhead = len(trail.entries)
                    return cl.cid

                stats.long_propagations += 1
                trail.enqueue(first, reason_cid=cl.cid)
                i += 1

        return None
