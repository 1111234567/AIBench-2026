"""Clause storage arena, LBD evaluation, activity aging, and database reduction."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

from vericore.trail import Trail
from vericore.types import DEFAULT_CLAUSE_DECAY, FALSE_VAL, TRUE_VAL, lit_neg, lit_var


@dataclass
class Clause:
    """Single CNF clause stored in ClauseArena."""

    cid: int
    lits: list[int]
    learnt: bool = False
    lbd: int = 0
    activity: float = 0.0
    deleted: bool = False
    used_recently: bool = False

    def size(self) -> int:
        return len(self.lits)

    def is_unit(self) -> bool:
        return len(self.lits) == 1

    def is_binary(self) -> bool:
        return len(self.lits) == 2

    def is_long(self) -> bool:
        return len(self.lits) >= 3


def normalize_clause_lits(raw_lits: Iterable[int]) -> tuple[list[int], bool]:
    """Deduplicate clause literals and detect tautologies (x and -x both present).

    Returns `(deduped_lits, is_tautology)`.
    """
    seen: set[int] = set()
    out: list[int] = []
    for lit in raw_lits:
        iv = int(lit)
        if iv == 0:
            raise ValueError("Clause cannot contain literal 0")
        if -iv in seen:
            return [], True
        if iv not in seen:
            seen.add(iv)
            out.append(iv)
    return out, False


def clause_subsumes(small: list[int], large: list[int]) -> bool:
    """Return True if clause `small` logically subsumes `large` (subset of literals)."""
    if len(small) > len(large):
        return False
    large_set = set(large)
    return all(lit in large_set for lit in small)


def compute_clause_lbd(lits: list[int], trail: Trail) -> int:
    """Compute Literal Block Distance (number of distinct non-zero decision levels in `lits`)."""
    levels: set[int] = set()
    for lit in lits:
        dl = trail.lit_level(lit)
        if dl > 0:
            levels.add(dl)
    return max(1, len(levels))


class ClauseArena:
    """Indexed clause database managing original clauses, learnt clauses, and GC."""

    def __init__(
        self,
        clause_decay: float = DEFAULT_CLAUSE_DECAY,
        glue_lbd_limit: int = 2,
    ) -> None:
        self.clause_decay: float = float(clause_decay)
        self.glue_lbd_limit: int = int(glue_lbd_limit)
        self.cla_inc: float = 1.0
        self._clauses: dict[int, Clause] = {}
        self._next_cid: int = 1
        self.original_cids: list[int] = []
        self.learnt_cids: list[int] = []
        self.total_added: int = 0
        self.total_deleted: int = 0
        self.rescale_count: int = 0

    def add_clause(
        self,
        lits: list[int],
        *,
        learnt: bool = False,
        lbd: int = 0,
    ) -> Clause:
        """Allocate and store a new clause with sequential positive `cid`."""
        cid = self._next_cid
        self._next_cid += 1
        cl = Clause(
            cid=cid,
            lits=list(lits),
            learnt=bool(learnt),
            lbd=int(lbd) if lbd > 0 else len(lits),
            activity=self.cla_inc if learnt else 0.0,
            deleted=False,
            used_recently=False,
        )
        self._clauses[cid] = cl
        if learnt:
            self.learnt_cids.append(cid)
        else:
            self.original_cids.append(cid)
        self.total_added += 1
        return cl

    def get(self, cid: int) -> Clause:
        """Retrieve an active clause by ID; raises RuntimeError if deleted or missing."""
        cl = self._clauses.get(cid)
        if cl is None:
            raise KeyError(f"Unknown clause id: {cid}")
        if cl.deleted:
            raise RuntimeError(f"Attempted to dereference deleted clause {cid}")
        return cl

    def get_raw(self, cid: int) -> Clause | None:
        """Return Clause object even if marked deleted, for diagnostics."""
        return self._clauses.get(cid)

    def is_deleted(self, cid: int) -> bool:
        cl = self._clauses.get(cid)
        return cl is None or cl.deleted

    def is_locked(self, cid: int, trail: Trail) -> bool:
        """Return True if clause `cid` is currently a reason clause on `trail`.

        In two-watched-literal propagation, the implied literal of a reason clause
        always resides at `cl.lits[0]`.
        """
        cl = self._clauses.get(cid)
        if cl is None or cl.deleted or not cl.lits:
            return False
        if len(cl.lits) < 2:
            return False
        lit0 = cl.lits[0]
        v0 = lit_var(lit0)
        if trail.lit_value(lit0) == TRUE_VAL and trail.reason_of(v0) == cid:
            return True
        if len(cl.lits) == 2:
            lit1 = cl.lits[1]
            v1 = lit_var(lit1)
            if trail.lit_value(lit1) == TRUE_VAL and trail.reason_of(v1) == cid:
                return True
        return False

    def bump_activity(self, cid: int) -> None:
        """Increase learnt clause activity and rescale if approaching float overflow."""
        cl = self._clauses.get(cid)
        if cl is None or cl.deleted or not cl.learnt:
            return
        cl.activity += self.cla_inc
        cl.used_recently = True
        if cl.activity > 1e20:
            self.rescale_activities()

    def decay_activity(self) -> None:
        """Advance clause activity increment by dividing by `clause_decay`."""
        self.cla_inc /= self.clause_decay
        if self.cla_inc > 1e20:
            self.rescale_activities()

    def rescale_activities(self) -> None:
        """Scale down all learnt clause activities to keep numbers bounded."""
        scale = 1e-20
        for cid in self.learnt_cids:
            cl = self._clauses.get(cid)
            if cl is not None and not cl.deleted:
                cl.activity *= scale
        self.cla_inc *= scale
        self.rescale_count += 1

    def update_lbd(self, cid: int, trail: Trail) -> int:
        """Recompute and monotonically tighten LBD for an active learnt clause."""
        cl = self._clauses.get(cid)
        if cl is None or cl.deleted or not cl.learnt:
            return 0
        new_lbd = compute_clause_lbd(cl.lits, trail)
        if new_lbd < cl.lbd:
            cl.lbd = new_lbd
        return cl.lbd

    def active_learnt_count(self) -> int:
        return len(self.learnt_cids)

    def active_original_count(self) -> int:
        return sum(1 for cid in self.original_cids if not self._clauses[cid].deleted)

    def reduce_db(
        self,
        trail: Trail,
        *,
        on_delete: Callable[[Clause], None] | None = None,
        keep_fraction: float = 0.5,
    ) -> int:
        """Delete low-utility, unlocked, non-glue learnt clauses from the database.

        Protects:
        - All original clauses
        - Binary and unit learnt clauses (`len(lits) <= 2`)
        - Glue learnt clauses (`lbd <= glue_lbd_limit`)
        - Locked clauses currently serving as a propagation reason on `trail`
        """
        candidates: list[Clause] = []
        surviving: list[int] = []
        for cid in self.learnt_cids:
            cl = self._clauses.get(cid)
            if cl is None or cl.deleted:
                continue
            if (
                len(cl.lits) <= 2
                or cl.lbd <= self.glue_lbd_limit
                or self.is_locked(cid, trail)
            ):
                surviving.append(cid)
            else:
                candidates.append(cl)

        if not candidates:
            self.learnt_cids = surviving
            return 0

        # Sort worst-first: higher LBD first, then lower activity, then longer clause
        candidates.sort(key=lambda c: (-c.lbd, c.activity, -len(c.lits)))
        delete_target = max(1, int(len(candidates) * (1.0 - keep_fraction)))
        deleted_now = 0

        for idx, cl in enumerate(candidates):
            if idx < delete_target and not cl.used_recently:
                if on_delete is not None:
                    on_delete(cl)
                cl.deleted = True
                cl.lits = []
                deleted_now += 1
                self.total_deleted += 1
            else:
                cl.used_recently = False
                surviving.append(cl.cid)

        # If all top candidates were recently used, still trim lowest-activity half
        if deleted_now == 0 and len(candidates) >= 4:
            fallback_n = len(candidates) // 2
            still_surv: list[int] = []
            to_drop = {c.cid for c in candidates[:fallback_n]}
            for cid in surviving:
                if cid in to_drop:
                    cl = self._clauses[cid]
                    if not self.is_locked(cid, trail):
                        if on_delete is not None:
                            on_delete(cl)
                        cl.deleted = True
                        cl.lits = []
                        deleted_now += 1
                        self.total_deleted += 1
                        continue
                still_surv.append(cid)
            surviving = still_surv

        self.learnt_cids = surviving
        return deleted_now

    def iter_original_clauses(self) -> list[Clause]:
        return [
            self._clauses[cid]
            for cid in self.original_cids
            if not self._clauses[cid].deleted
        ]

    def iter_learnt_clauses(self) -> list[Clause]:
        return [
            self._clauses[cid]
            for cid in self.learnt_cids
            if not self._clauses[cid].deleted
        ]

    def check_model(self, model: dict[int, bool]) -> tuple[bool, int | None]:
        """Verify that `model` satisfies every active original clause.

        Returns `(all_satisfied, first_violated_cid)`.
        """
        for cid in self.original_cids:
            cl = self._clauses[cid]
            if cl.deleted:
                continue
            sat = False
            for lit in cl.lits:
                v = lit_var(lit)
                val = model.get(v, False)
                if (lit > 0 and val) or (lit < 0 and not val):
                    sat = True
                    break
            if not sat:
                return False, cid
        return True, None

    def evaluate_clause(self, cid: int, trail: Trail) -> str:
        """Classify clause state under current trail: SAT, CONFLICT, UNIT, or OPEN."""
        cl = self.get(cid)
        unassigned = 0
        for lit in cl.lits:
            val = trail.lit_value(lit)
            if val == TRUE_VAL:
                return "SAT"
            if val == 0:
                unassigned += 1
        if unassigned == 0:
            return "CONFLICT"
        if unassigned == 1:
            return "UNIT"
        return "OPEN"

    def summary(self) -> dict[str, int]:
        n_orig = self.active_original_count()
        n_lrnt = len(self.learnt_cids)
        n_glue = sum(
            1
            for cid in self.learnt_cids
            if not self._clauses[cid].deleted and self._clauses[cid].lbd <= self.glue_lbd_limit
        )
        return {
            "original": n_orig,
            "learnt": n_lrnt,
            "glue": n_glue,
            "total_added": self.total_added,
            "total_deleted": self.total_deleted,
        }
