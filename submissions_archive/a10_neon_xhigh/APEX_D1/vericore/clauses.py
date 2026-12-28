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
    """Compute Literal Block Distance (number of distinct decision levels in `lits`)."""
    levels: set[int] = set()
    for lit in lits:
        dl = trail.lit_level(lit)
        if dl >= 0:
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
        lit0 = cl.lits[0]
        v0 = lit_var(lit0)
        return trail.lit_value(lit0) == TRUE_VAL and trail.reason_of(v0) == cid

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


class FormulaSimplifier:
    """Sound polynomial-time CNF preprocessor & algebraic/combinatorial simplifier.

    Used strictly on root-level, non-proof, non-assumption solves to reduce search work
    while preserving exact satisfiability and exact SAT model reconstruction.
    """

    def __init__(
        self,
        num_vars: int,
        raw_clauses: list[list[int]],
        initial_units: list[int] | None = None,
        *,
        time_limit: float = 1.2,
    ) -> None:
        self.num_vars: int = int(num_vars)
        self.time_limit: float = float(time_limit)
        self.unsat: bool = False
        self.clauses: list[list[int]] = []
        self.recon_stack: list[tuple] = []
        self.surviving_xors: list[tuple[list[int], int]] = []
        self._t0: float = 0.0

        seen_cl: set[tuple[int, ...]] = set()
        for raw in raw_clauses:
            lits, taut = normalize_clause_lits(raw)
            if taut:
                continue
            if not lits:
                self.unsat = True
                return
            key = tuple(sorted(lits))
            if key not in seen_cl:
                seen_cl.add(key)
                self.clauses.append(list(key))
        if initial_units:
            for u in initial_units:
                key = (int(u),)
                if key not in seen_cl:
                    seen_cl.add(key)
                    self.clauses.append([int(u)])

    def _timed_out(self) -> bool:
        import time
        return (time.perf_counter() - self._t0) > self.time_limit

    def simplify(self) -> bool:
        """Run fixpoint simplification passes. Returns False if formula is proven UNSAT."""
        import time
        self._t0 = time.perf_counter()
        if self.unsat:
            return False

        # Always start with unit propagation & pure literal elimination
        if not self._unit_and_pure():
            self.unsat = True
            return False
        if not self.clauses:
            return True

        for round_idx in range(24):
            if self._timed_out() or not self.clauses:
                break
            changed = False

            if not self._unit_and_pure():
                self.unsat = True
                return False
            if not self.clauses:
                break

            # 1. Binary implication graph Tarjan SCC (equivalent literals + failed binary lits)
            ok, c1 = self._scc_equiv()
            if not ok:
                self.unsat = True
                return False
            if c1:
                changed = True
                if not self._unit_and_pure():
                    self.unsat = True
                    return False
                if not self.clauses:
                    break

            # 2. Tseitin Gate Extraction, Structural Hashing & 8-Input Cut Truth-Table Sweeping
            if len(self.clauses) <= 40000 and not self._timed_out():
                ok, c2 = self._gate_hash()
                if not ok:
                    self.unsat = True
                    return False
                if c2:
                    changed = True
                    ok_s, _ = self._scc_equiv()
                    if not ok_s or not self._unit_and_pure():
                        self.unsat = True
                        return False
                    if not self.clauses:
                        break
            if round_idx <= 2 and len(self.clauses) <= 20000 and not self._timed_out():
                ok, c2b = self._circuit_cut_sweep()
                if not ok:
                    self.unsat = True
                    return False
                if c2b:
                    changed = True
                    ok_s, _ = self._scc_equiv()
                    if not ok_s or not self._unit_and_pure():
                        self.unsat = True
                        return False
                    if not self.clauses:
                        break

            # 3. General XOR Extraction + GF(2) RREF + Pure-XOR Component Elimination
            if len(self.clauses) <= 40000 and not self._timed_out():
                ok, c3 = self._xor_gauss(eliminate_pure=True)
                if not ok:
                    self.unsat = True
                    return False
                if c3:
                    changed = True
                    if not self._unit_and_pure():
                        self.unsat = True
                        return False
                    if not self.clauses:
                        break

            # 4. AMO Clique Detection + Certified Hall/Pigeonhole Counting & Tightness
            if round_idx <= 2 and len(self.clauses) <= 30000 and not self._timed_out():
                ok, c4 = self._amo_hall()
                if not ok:
                    self.unsat = True
                    return False
                if c4:
                    changed = True
                    if not self._unit_and_pure():
                        self.unsat = True
                        return False
                    if not self.clauses:
                        break

            # 4B. Verified Static Symmetry Breaking BEFORE BVE/BCE alters clean structure!
            if round_idx == 0 and self.clauses and len(self.clauses) <= 12000 and not self._timed_out():
                if self._break_symmetry():
                    changed = True
                    if not self._unit_and_pure():
                        self.unsat = True
                        return False
                    if not self.clauses:
                        break
                    ok_s, _ = self._scc_equiv()
                    if not ok_s or not self._unit_and_pure():
                        self.unsat = True
                        return False
                    if not self.clauses:
                        break

            # 5. Subsumption & Self-Subsuming Resolution (SSR)
            if len(self.clauses) <= 20000 and not self._timed_out():
                ok, c5 = self._subsume_ssr()
                if not ok:
                    self.unsat = True
                    return False
                if c5:
                    changed = True
                    if not self._unit_and_pure():
                        self.unsat = True
                        return False
                    if not self.clauses:
                        break

            # 6. Bounded Variable Elimination (BVE) & Blocked Clause Elimination (BCE)
            if len(self.clauses) <= 18000 and not self._timed_out():
                ok, c6 = self._bve()
                if not ok:
                    self.unsat = True
                    return False
                if c6:
                    changed = True
                    if not self._unit_and_pure():
                        self.unsat = True
                        return False
                    if not self.clauses:
                        break
            if len(self.clauses) <= 12000 and not self._timed_out():
                c7 = self._bce()
                if c7:
                    changed = True
                    if not self._unit_and_pure():
                        self.unsat = True
                        return False
                    if not self.clauses:
                        break

            # 6C. Depth-1 Failed-Literal & Equivalent-Literal Probing (polynomial O(n*m), no search)
            if not changed and self.clauses and len(self.clauses) <= 5000 and not self._timed_out():
                ok, c8 = self._probe_bcp()
                if not ok:
                    self.unsat = True
                    return False
                if c8:
                    changed = True
                    if not self._unit_and_pure():
                        self.unsat = True
                        return False
                    if not self.clauses:
                        break

            if not changed:
                break

        # Final extraction of surviving XOR constraints for online CDCL GF(2) propagation
        if self.clauses and len(self.clauses) <= 30000:
            self.surviving_xors = self._extract_surviving_xors()

        return not self.unsat

    # --- Pass 1: Unit Propagation + Pure Literal Elimination ---

    def _unit_and_pure(self) -> bool:
        while self.clauses:
            # A. Unit propagation
            assigned: dict[int, bool] = {}
            changed = True
            while changed:
                changed = False
                for cl in self.clauses:
                    if len(cl) == 0:
                        return False
                    if len(cl) == 1:
                        lit = cl[0]
                        v = lit if lit > 0 else -lit
                        want = lit > 0
                        prev = assigned.get(v)
                        if prev is not None:
                            if prev != want:
                                return False
                        else:
                            assigned[v] = want
                            changed = True
                if not assigned:
                    break
                new_clauses: list[list[int]] = []
                for cl in self.clauses:
                    sat = False
                    rem: list[int] = []
                    for lit in cl:
                        v = lit if lit > 0 else -lit
                        av = assigned.get(v)
                        if av is None:
                            rem.append(lit)
                        elif (lit > 0 and av) or (lit < 0 and not av):
                            sat = True
                            break
                    if sat:
                        continue
                    if not rem:
                        return False
                    new_clauses.append(rem)
                for v, val in assigned.items():
                    self.recon_stack.append(("fix", v, val))
                self.clauses = new_clauses
                assigned.clear()
                # Check if simplification exposed new unit clauses
                if any(len(c) == 1 for c in self.clauses):
                    changed = True

            if not self.clauses:
                return True

            # B. Pure literal elimination
            pos_vars: set[int] = set()
            neg_vars: set[int] = set()
            for cl in self.clauses:
                for lit in cl:
                    if lit > 0:
                        pos_vars.add(lit)
                    else:
                        neg_vars.add(-lit)
            pure_pos = pos_vars - neg_vars
            pure_neg = neg_vars - pos_vars
            if not pure_pos and not pure_neg:
                break
            pure_all = pure_pos | pure_neg
            for v in pure_pos:
                self.recon_stack.append(("fix", v, True))
            for v in pure_neg:
                self.recon_stack.append(("fix", v, False))
            self.clauses = [
                cl for cl in self.clauses
                if not any((lit if lit > 0 else -lit) in pure_all for lit in cl)
            ]

        return True

    # --- Pass 2: Binary Implication Graph Tarjan SCC & Failed Binary Literals ---

    def _scc_equiv(self) -> tuple[bool, bool]:
        adj: dict[int, set[int]] = {}
        bin_set: set[tuple[int, int]] = set()
        for cl in self.clauses:
            if len(cl) == 2:
                a, b = cl[0], cl[1]
                pair = (a, b) if a < b else (b, a)
                if pair in bin_set:
                    continue
                bin_set.add(pair)
                adj.setdefault(-a, set()).add(b)
                adj.setdefault(-b, set()).add(a)
                adj.setdefault(a, set())
                adj.setdefault(b, set())

        if not adj:
            return True, False

        # Direct failed binary literal check: l -> x and l -> -x  ==>  -l is forced
        # Also 2-hop: l -> a, l -> b, and (-a, -b) binary  ==>  -l is forced
        forced_units: list[int] = []
        for lit, nbrs in adj.items():
            if not nbrs:
                continue
            if -lit in nbrs:
                forced_units.append(-lit)
                continue
            if len(nbrs) <= 32:
                nl = list(nbrs)
                hit = False
                for i in range(len(nl)):
                    a = nl[i]
                    if -a in nbrs:
                        forced_units.append(-lit)
                        hit = True
                        break
                    for j in range(i + 1, len(nl)):
                        b = nl[j]
                        p = (-a, -b) if -a < -b else (-b, -a)
                        if p in bin_set:
                            forced_units.append(-lit)
                            hit = True
                            break
                    if hit:
                        break

        if forced_units:
            for u in forced_units:
                self.clauses.append([u])
            return True, True

        # Iterative Tarjan SCC on binary implication graph
        index_counter = 0
        indices: dict[int, int] = {}
        lowlink: dict[int, int] = {}
        on_stack: set[int] = set()
        stack: list[int] = []
        comp_id: dict[int, int] = {}
        comps: list[list[int]] = []

        for start in list(adj.keys()):
            if start in indices:
                continue
            call_stack: list[tuple[int, list[int], int]] = [(start, list(adj[start]), 0)]
            indices[start] = lowlink[start] = index_counter
            index_counter += 1
            stack.append(start)
            on_stack.add(start)

            while call_stack:
                u, nbrs, idx = call_stack[-1]
                if idx < len(nbrs):
                    call_stack[-1] = (u, nbrs, idx + 1)
                    w = nbrs[idx]
                    if w not in indices:
                        indices[w] = lowlink[w] = index_counter
                        index_counter += 1
                        stack.append(w)
                        on_stack.add(w)
                        call_stack.append((w, list(adj.get(w, ())), 0))
                    elif w in on_stack:
                        if indices[w] < lowlink[u]:
                            lowlink[u] = indices[w]
                else:
                    call_stack.pop()
                    if call_stack:
                        parent = call_stack[-1][0]
                        if lowlink[u] < lowlink[parent]:
                            lowlink[parent] = lowlink[u]
                    if lowlink[u] == indices[u]:
                        cid = len(comps)
                        c_nodes: list[int] = []
                        while True:
                            w = stack.pop()
                            on_stack.remove(w)
                            comp_id[w] = cid
                            c_nodes.append(w)
                            if w == u:
                                break
                        comps.append(c_nodes)

        # Check for contradiction (v and -v in same SCC)
        checked_vars: set[int] = set()
        for lit in comp_id:
            v = lit if lit > 0 else -lit
            if v in checked_vars:
                continue
            checked_vars.add(v)
            if v in comp_id and -v in comp_id and comp_id[v] == comp_id[-v]:
                return False, False

        # Build canonical substitution map from multi-literal SCCs
        subst: dict[int, int] = {}
        handled_comps: set[int] = set()
        for cid, nodes in enumerate(comps):
            if cid in handled_comps or len(nodes) <= 1:
                continue
            handled_comps.add(cid)
            dual_cid = comp_id.get(-nodes[0])
            if dual_cid is not None:
                handled_comps.add(dual_cid)
            # Pick minimum variable ID as canonical representative
            rep_lit = min(nodes, key=lambda x: (x if x > 0 else -x))
            rep_v = rep_lit if rep_lit > 0 else -rep_lit
            for lit in nodes:
                v = lit if lit > 0 else -lit
                if v == rep_v:
                    continue
                if lit > 0:
                    subst[v] = rep_lit
                    subst[-v] = -rep_lit
                    self.recon_stack.append(("equiv", v, rep_lit))
                else:
                    subst[v] = -rep_lit
                    subst[-v] = rep_lit
                    self.recon_stack.append(("equiv", v, -rep_lit))

        if not subst:
            return True, False

        new_clauses: list[list[int]] = []
        seen_cl: set[tuple[int, ...]] = set()
        for cl in self.clauses:
            mapped = [subst.get(lit, lit) for lit in cl]
            lits, taut = normalize_clause_lits(mapped)
            if taut:
                continue
            if not lits:
                return False, True
            key = tuple(sorted(lits))
            if key not in seen_cl:
                seen_cl.add(key)
                new_clauses.append(list(key))
        self.clauses = new_clauses
        return True, True

    # --- Pass 3: Tseitin Gate Extraction & Structural Hashing (AND/OR/XOR/ITE CSE) ---

    def _gate_hash(self) -> tuple[bool, bool]:
        bin_set: set[tuple[int, int]] = set()
        tern_set: set[tuple[int, int, int]] = set()
        xor3_buckets: dict[tuple[int, int, int], list[list[int]]] = {}

        for cl in self.clauses:
            ln = len(cl)
            if ln == 2:
                a, b = cl[0], cl[1]
                bin_set.add((a, b) if a < b else (b, a))
            elif ln == 3:
                t = tuple(sorted(cl))
                tern_set.add((t[0], t[1], t[2]))
                vs = tuple(sorted((abs(cl[0]), abs(cl[1]), abs(cl[2]))))
                xor3_buckets.setdefault(vs, []).append(cl)

        def has_bin(x: int, y: int) -> bool:
            return ((x, y) if x < y else (y, x)) in bin_set

        def has_tern(x: int, y: int, z: int) -> bool:
            t = sorted((x, y, z))
            return (t[0], t[1], t[2]) in tern_set

        gate_table: dict[tuple, int] = {}
        new_equivs: list[tuple[int, int]] = []

        def register_gate(key: tuple, out_lit: int) -> bool:
            prev = gate_table.get(key)
            if prev is None:
                gate_table[key] = out_lit
                return True
            if prev == out_lit:
                return True
            if prev == -out_lit:
                return False  # Direct contradiction!
            new_equivs.append((prev, out_lit))
            return True

        # A. 2-input AND / OR gates: (y, a, b) & (-y, -a) & (-y, -b)  <=>  y == (-a & -b)
        for a, b, c in tern_set:
            for y, u, v in ((a, b, c), (b, a, c), (c, a, b)):
                if has_bin(-y, -u) and has_bin(-y, -v):
                    i1, i2 = (-u, -v) if -u <= -v else (-v, -u)
                    if not register_gate(("AND", i1, i2), y):
                        return False, True

        # B. 2-input XOR gates: 4 clauses over same 3 variables with consistent parity
        for (v1, v2, v3), clist in xor3_buckets.items():
            if len(clist) < 4:
                continue
            par0 = {tuple(sorted(c)) for c in clist if sum(1 for l in c if l < 0) % 2 == 0}
            par1 = {tuple(sorted(c)) for c in clist if sum(1 for l in c if l < 0) % 2 == 1}
            if len(par0) == 4 and len(par1) == 4:
                return False, True
            if len(par0) == 4:
                rhs = 1  # v1 ^ v2 ^ v3 = 1
            elif len(par1) == 4:
                rhs = 0  # v1 ^ v2 ^ v3 = 0
            else:
                continue
            # v3 == v1 ^ v2 ^ rhs  (and permutations)
            for x, y, z in ((v1, v2, v3), (v1, v3, v2), (v2, v3, v1)):
                out = z if rhs == 0 else -z
                if not register_gate(("XOR", x, y), out):
                    return False, True

        # C. ITE gates: (-c, -t, y), (-c, t, -y), (c, -e, y), (c, e, -y)
        # Index ternary clauses by pair (c_lit, y_lit) to spot ITEs in O(m)
        if len(tern_set) <= 15000:
            # Candidate (c, y) where both (c, t, y) and (c, -t, -y) exist
            pair_map: dict[tuple[int, int], list[int]] = {}
            for x, y, z in tern_set:
                for l0, l1, l2 in ((x, y, z), (y, x, z), (z, x, y)):
                    # l0 is cond-lit (-c or +c), l1 is output y or -y, l2 is branch -t or -e
                    pair_map.setdefault((l0, l1), []).append(l2)
            seen_ite: set[tuple[int, int, int, int]] = set()
            for (c_neg, y), t_negs in pair_map.items():
                c = -c_neg
                if c <= 0:
                    continue  # canonical c > 0
                e_negs = pair_map.get((c, y))
                if not e_negs:
                    continue
                for tn in t_negs:
                    t = -tn
                    if not has_tern(-c, t, -y):
                        continue
                    for en in e_negs:
                        e = -en
                        if t == e:
                            continue
                        if not has_tern(c, e, -y):
                            continue
                        sig = (c, t, e, y)
                        if sig in seen_ite:
                            continue
                        seen_ite.add(sig)
                        if not register_gate(("ITE", c, t, e), y):
                            return False, True
                        if not register_gate(("ITE", c, -t, -e), -y):
                            return False, True

        if not new_equivs:
            return True, False

        added = False
        for u, v in new_equivs:
            p1 = (-u, v) if -u < v else (v, -u)
            p2 = (u, -v) if u < -v else (-v, u)
            if p1 not in bin_set:
                bin_set.add(p1)
                self.clauses.append(list(p1))
                added = True
            if p2 not in bin_set:
                bin_set.add(p2)
                self.clauses.append(list(p2))
                added = True
        return True, added

    def _circuit_cut_sweep(self) -> tuple[bool, bool]:
        """Extract acyclic Tseitin gate DAG and prove equivalences/constants via exact
        <= 8-input (256-bit) truth-table cut evaluation. 100% sound algebraic sweeping.
        """
        bin_set: set[tuple[int, int]] = set()
        tern_set: set[tuple[int, int, int]] = set()
        xor3_buckets: dict[tuple[int, int, int], list[list[int]]] = {}
        for cl in self.clauses:
            ln = len(cl)
            if ln == 2:
                a, b = cl[0], cl[1]
                bin_set.add((a, b) if a < b else (b, a))
            elif ln == 3:
                t = tuple(sorted(cl))
                tern_set.add((t[0], t[1], t[2]))
                vs = tuple(sorted((abs(cl[0]), abs(cl[1]), abs(cl[2]))))
                xor3_buckets.setdefault(vs, []).append(cl)

        if not tern_set:
            return True, False

        def has_bin(x: int, y: int) -> bool:
            return ((x, y) if x < y else (y, x)) in bin_set

        def has_tern(x: int, y: int, z: int) -> bool:
            t = sorted((x, y, z))
            return (t[0], t[1], t[2]) in tern_set

        defs: dict[int, tuple[str, int, tuple[int, ...]]] = {}

        # 1. AND gates: (y, a, b) & (-y, -a) & (-y, -b) => y = (-a) & (-b)
        for a, b, c in tern_set:
            for y, u, v in ((a, b, c), (b, a, c), (c, a, b)):
                yv = abs(y)
                if yv not in defs and has_bin(-y, -u) and has_bin(-y, -v):
                    if abs(u) != yv and abs(v) != yv:
                        defs[yv] = ("AND", 1 if y > 0 else -1, (-u, -v))

        # 2. XOR gates: prefer highest variable ID as output (Tseitin allocation order)
        for (v1, v2, v3), clist in xor3_buckets.items():
            if len(clist) < 4:
                continue
            par0 = {tuple(sorted(c)) for c in clist if sum(1 for l in c if l < 0) % 2 == 0}
            par1 = {tuple(sorted(c)) for c in clist if sum(1 for l in c if l < 0) % 2 == 1}
            if len(par0) == 4:
                rhs = 1
            elif len(par1) == 4:
                rhs = 0
            else:
                continue
            for out_v, i1, i2 in ((v3, v1, v2), (v2, v1, v3), (v1, v2, v3)):
                if out_v not in defs:
                    defs[out_v] = ("XOR", 1 if rhs == 0 else -1, (i1, i2))
                    break

        # 3. ITE gates: (-c, -t, y), (-c, t, -y), (c, -e, y), (c, e, -y) => y = ITE(c, t, e)
        if len(tern_set) <= 12000:
            pair_map: dict[tuple[int, int], list[int]] = {}
            for x, y, z in tern_set:
                for l0, l1, l2 in ((x, y, z), (y, x, z), (z, x, y)):
                    pair_map.setdefault((l0, l1), []).append(l2)
            for (c_neg, y), t_negs in pair_map.items():
                c = -c_neg
                if c <= 0:
                    continue
                yv = abs(y)
                if yv in defs or yv == c:
                    continue
                e_negs = pair_map.get((c, y))
                if not e_negs:
                    continue
                found_ite = False
                for tn in t_negs:
                    t = -tn
                    if abs(t) == yv or not has_tern(-c, t, -y):
                        continue
                    for en in e_negs:
                        e = -en
                        if t == e or abs(e) == yv or not has_tern(c, e, -y):
                            continue
                        defs[yv] = ("ITE", 1 if y > 0 else -1, (c, t, e))
                        found_ite = True
                        break
                    if found_ite:
                        break

        if len(defs) < 2:
            return True, False

        # Acyclic topological order
        state: dict[int, int] = {}
        topo: list[int] = []
        valid_defs: dict[int, tuple[str, int, tuple[int, ...]]] = {}

        for start_v in sorted(defs.keys()):
            if state.get(start_v, 0) != 0:
                continue
            stack: list[tuple[int, int]] = [(start_v, 0)]
            while stack:
                v, idx = stack[-1]
                if idx == 0:
                    if state.get(v, 0) == 2:
                        stack.pop()
                        continue
                    state[v] = 1
                info = defs.get(v)
                if info is None:
                    state[v] = 2
                    stack.pop()
                    continue
                inps = info[2]
                if idx < len(inps):
                    stack[-1] = (v, idx + 1)
                    iv = abs(inps[idx])
                    st = state.get(iv, 0)
                    if st == 1:
                        defs.pop(v, None)
                        state[v] = 2
                        stack.pop()
                        continue
                    if st == 0 and iv in defs:
                        stack.append((iv, 0))
                else:
                    state[v] = 2
                    valid_defs[v] = info
                    topo.append(v)
                    stack.pop()

        if len(topo) < 2:
            return True, False

        node_func: dict[int, tuple[tuple[int, ...], int]] = {}

        def remap_tt(supp_old: tuple[int, ...], tt_old: int, supp_new: tuple[int, ...]) -> int:
            if supp_old == supp_new:
                return tt_old
            pos_map = [supp_new.index(u) for u in supp_old]
            n_new = len(supp_new)
            out = 0
            for r in range(1 << n_new):
                old_r = 0
                for j, pj in enumerate(pos_map):
                    if (r >> pj) & 1:
                        old_r |= 1 << j
                if (tt_old >> old_r) & 1:
                    out |= 1 << r
            return out

        def get_lit_func(lit: int) -> tuple[tuple[int, ...], int] | None:
            v = abs(lit)
            fn = node_func.get(v)
            if fn is None:
                if v in valid_defs:
                    return None
                supp = (v,)
                tt = 0b10
            else:
                supp, tt = fn
            if lit < 0:
                tt = ((1 << (1 << len(supp))) - 1) ^ tt
            return supp, tt

        def reduce_support(supp: tuple[int, ...], tt: int) -> tuple[tuple[int, ...], int]:
            k = len(supp)
            keep: list[int] = []
            for j in range(k):
                step = 1 << j
                dep = False
                for r in range(1 << k):
                    if (r & step) == 0:
                        if ((tt >> r) & 1) != ((tt >> (r | step)) & 1):
                            dep = True
                            break
                if dep:
                    keep.append(j)
            if len(keep) == k:
                return supp, tt
            new_supp = tuple(supp[j] for j in keep)
            nk = len(new_supp)
            new_tt = 0
            for nr in range(1 << nk):
                old_r = 0
                for ni, oj in enumerate(keep):
                    if (nr >> ni) & 1:
                        old_r |= 1 << oj
                if (tt >> old_r) & 1:
                    new_tt |= 1 << nr
            return new_supp, new_tt

        tt_table: dict[tuple[tuple[int, ...], int], int] = {}
        new_units: list[int] = []
        new_equivs: list[tuple[int, int]] = []

        for v in topo:
            if self._timed_out():
                break
            kind, out_sign, inps = valid_defs[v]
            in_funcs = [get_lit_func(l) for l in inps]
            if any(f is None for f in in_funcs):
                continue
            union_supp = tuple(sorted({u for f in in_funcs for u in f[0]}))
            if len(union_supp) > 8:
                continue
            remapped = [remap_tt(f[0], f[1], union_supp) for f in in_funcs]
            mask_all = (1 << (1 << len(union_supp))) - 1
            if kind == "AND":
                tt = remapped[0] & remapped[1]
            elif kind == "XOR":
                tt = remapped[0] ^ remapped[1]
            else:
                c_m, t_m, e_m = remapped
                tt = (c_m & t_m) | ((mask_all ^ c_m) & e_m)
            if out_sign < 0:
                tt ^= mask_all

            supp, tt = reduce_support(union_supp, tt)
            node_func[v] = (supp, tt)

            if len(supp) == 0:
                new_units.append(v if tt == 1 else -v)
                continue

            mask_s = (1 << (1 << len(supp))) - 1
            neg_tt = mask_s ^ tt
            if tt <= neg_tt:
                key = (supp, tt)
                lit_v = v
            else:
                key = (supp, neg_tt)
                lit_v = -v

            prev = tt_table.get(key)
            if prev is None:
                tt_table[key] = lit_v
            elif prev != lit_v:
                if prev == -lit_v:
                    return False, True
                new_equivs.append((prev, lit_v))

        changed = False
        for u in new_units:
            self.clauses.append([u])
            changed = True
        for u, w in new_equivs:
            p1 = (-u, w) if -u < w else (w, -u)
            p2 = (u, -w) if u < -w else (-w, u)
            if p1 not in bin_set:
                bin_set.add(p1)
                self.clauses.append(list(p1))
                changed = True
            if p2 not in bin_set:
                bin_set.add(p2)
                self.clauses.append(list(p2))
                changed = True
        return True, changed

    def _probe_bcp(self) -> tuple[bool, bool]:
        """Polynomial depth-1 Failed-Literal & Equivalent-Literal probing (zero branching search)."""
        if not self.clauses:
            return True, False
        var_deg: dict[int, int] = {}
        for cl in self.clauses:
            for lit in cl:
                v = lit if lit > 0 else -lit
                var_deg[v] = var_deg.get(v, 0) + 1
        if len(var_deg) > 450:
            return True, False

        occ: dict[int, list[int]] = {}
        cl_lens = [len(cl) for cl in self.clauses]
        for idx, cl in enumerate(self.clauses):
            for lit in cl:
                occ.setdefault(lit, []).append(idx)

        # Include extracted XORs in depth-1 BCP so parity chains propagate during probing!
        ok_x, xors, _ = self._detect_xor_equations()
        if not ok_x:
            return False, True
        xor_list = [(vs, rhs) for vs, rhs in xors if len(vs) >= 3]
        xor_occ: dict[int, list[int]] = {}
        for xid, (xvs, _) in enumerate(xor_list):
            for xv in xvs:
                xor_occ.setdefault(xv, []).append(xid)

        def bcp_assume(start_lit: int) -> set[int] | None:
            vals: dict[int, int] = {}
            queue = [start_lit]
            vals[abs(start_lit)] = 1 if start_lit > 0 else -1
            implied: set[int] = set()
            false_cnt: dict[int, int] = {}
            qhead = 0
            while qhead < len(queue):
                p = queue[qhead]
                qhead += 1
                if qhead > 1:
                    implied.add(p)
                for cid in occ.get(-p, ()):
                    fc = false_cnt.get(cid, 0) + 1
                    false_cnt[cid] = fc
                    ln = cl_lens[cid]
                    if fc < ln - 1:
                        continue
                    cl = self.clauses[cid]
                    sat = False
                    unass = 0
                    unass_n = 0
                    for lit in cl:
                        v = lit if lit > 0 else -lit
                        vv = vals.get(v, 0)
                        if vv == 0:
                            unass = lit
                            unass_n += 1
                            if unass_n > 1:
                                break
                        elif (lit > 0 and vv == 1) or (lit < 0 and vv == -1):
                            sat = True
                            break
                    if sat:
                        continue
                    if unass_n == 0:
                        return None
                    if unass_n == 1:
                        uv = unass if unass > 0 else -unass
                        vals[uv] = 1 if unass > 0 else -1
                        queue.append(unass)
                # Depth-1 XOR unit propagation
                pv = p if p > 0 else -p
                for xid in xor_occ.get(pv, ()):
                    xvs, rhs = xor_list[xid]
                    unass_v = 0
                    unass_n = 0
                    par = 0
                    for xv in xvs:
                        vv = vals.get(xv, 0)
                        if vv == 0:
                            unass_v = xv
                            unass_n += 1
                            if unass_n > 1:
                                break
                        elif vv == 1:
                            par ^= 1
                    if unass_n == 0:
                        if par != rhs:
                            return None
                    elif unass_n == 1:
                        need_t = (par ^ rhs) == 1
                        ul = unass_v if need_t else -unass_v
                        vals[unass_v] = 1 if need_t else -1
                        queue.append(ul)
            return implied

        cand_vars = sorted(var_deg.keys(), key=lambda v: -var_deg[v])[:220]
        bin_set: set[tuple[int, int]] = set()
        for cl in self.clauses:
            if len(cl) == 2:
                a, b = cl[0], cl[1]
                bin_set.add((a, b) if a < b else (b, a))

        new_units: set[int] = set()
        new_equivs: list[tuple[int, int]] = []
        strengthened = False
        for v in cand_vars:
            if self._timed_out():
                break
            if v in new_units or -v in new_units:
                continue
            imp_pos = bcp_assume(v)
            imp_neg = bcp_assume(-v)
            if imp_pos is None and imp_neg is None:
                return False, True
            if imp_pos is None:
                new_units.add(-v)
                continue
            if imp_neg is None:
                new_units.add(v)
                continue
            common = imp_pos & imp_neg
            if common:
                new_units.update(common)
            for u in imp_pos:
                if -u in imp_neg and abs(u) != v:
                    new_equivs.append((v, u))
            # Probe-driven clause strengthening (vivification):
            # If p => q (i.e. (-p v q)), any clause containing both -p and -q can drop -q!
            for p_lit, imp_set in ((v, imp_pos), (-v, imp_neg)):
                if not imp_set:
                    continue
                neg_p = -p_lit
                for cid in occ.get(neg_p, ()):
                    cl = self.clauses[cid]
                    if len(cl) <= 2:
                        continue
                    drop = [lit for lit in cl if lit != neg_p and -lit in imp_set]
                    if drop:
                        new_cl = [lit for lit in cl if lit not in drop]
                        if not new_cl:
                            return False, True
                        self.clauses[cid] = new_cl
                        cl_lens[cid] = len(new_cl)
                        strengthened = True

        changed = strengthened
        if new_units:
            for u in sorted(new_units):
                if -u in new_units:
                    return False, True
                self.clauses.append([u])
            changed = True
        if new_equivs:
            for u, w in new_equivs:
                p1 = (-u, w) if -u < w else (w, -u)
                p2 = (u, -w) if u < -w else (-w, u)
                if p1 not in bin_set:
                    bin_set.add(p1)
                    self.clauses.append(list(p1))
                    changed = True
                if p2 not in bin_set:
                    bin_set.add(p2)
                    self.clauses.append(list(p2))
                    changed = True
        return True, changed

    # --- Pass 4: General XOR Extraction + GF(2) RREF + Pure-XOR Elimination ---

    def _detect_xor_equations(self) -> tuple[bool, list[tuple[tuple[int, ...], int]], set[tuple[int, ...]]]:
        """Extract exact k-variable XOR equations (2 <= k <= 6) from CNF clauses."""
        buckets: dict[tuple[int, ...], list[tuple[int, ...]]] = {}
        for cl in self.clauses:
            ln = len(cl)
            if 2 <= ln <= 6:
                vs = tuple(sorted(abs(l) for l in cl))
                if len(vs) == ln:
                    buckets.setdefault(vs, []).append(tuple(sorted(cl)))

        xors: list[tuple[tuple[int, ...], int]] = []
        xor_clause_keys: set[tuple[int, ...]] = set()
        for vs, clist in buckets.items():
            k = len(vs)
            need = 1 << (k - 1)
            if len(clist) < need:
                continue
            par0 = {c for c in clist if sum(1 for l in c if l < 0) % 2 == 0}
            par1 = {c for c in clist if sum(1 for l in c if l < 0) % 2 == 1}
            if len(par0) == need and len(par1) == need:
                return False, [], set()
            if len(par0) == need:
                xors.append((vs, 1))
                xor_clause_keys.update(par0)
            elif len(par1) == need:
                xors.append((vs, 0))
                xor_clause_keys.update(par1)
        return True, xors, xor_clause_keys

    def _xor_gauss(self, *, eliminate_pure: bool = True) -> tuple[bool, bool]:
        ok, xors, xor_clause_keys = self._detect_xor_equations()
        if not ok:
            return False, False
        if not xors:
            return True, False

        # Count non-XOR clause occurrences per variable
        non_xor_deg: dict[int, int] = {}
        for cl in self.clauses:
            key = tuple(sorted(cl))
            if key in xor_clause_keys:
                continue
            for lit in cl:
                v = lit if lit > 0 else -lit
                non_xor_deg[v] = non_xor_deg.get(v, 0) + 1

        # Build GF(2) rows (mask, rhs), pivoting pure-XOR variables FIRST so C-only
        # implications (units, equivalences, 0=1) are completely exposed!
        all_xor_vars: set[int] = set()
        for vs, _ in xors:
            all_xor_vars.update(vs)
        pure_vars = sorted(v for v in all_xor_vars if non_xor_deg.get(v, 0) == 0)
        coupled_vars = sorted(v for v in all_xor_vars if non_xor_deg.get(v, 0) > 0)
        # Assign column indices: pure vars get HIGH bits so msb pivoting eliminates pure vars first!
        col_order = coupled_vars + pure_vars  # col 0..len(coupled)-1, then pure vars
        v_to_col = {v: idx for idx, v in enumerate(col_order)}
        col_to_v = col_order

        # Full RREF over GF(2) using Python int bitmasks
        pivots: dict[int, tuple[int, int]] = {}  # pivot_col -> (mask, rhs)
        for vs, rhs in xors:
            mask = 0
            for v in vs:
                mask |= 1 << v_to_col[v]
            r = rhs & 1
            while mask:
                pcol = mask.bit_length() - 1
                prev = pivots.get(pcol)
                if prev is None:
                    # Eliminate pcol from all existing pivot rows (upward elimination -> RREF!)
                    pbit = 1 << pcol
                    for kcol in list(pivots.keys()):
                        km, kr = pivots[kcol]
                        if km & pbit:
                            pivots[kcol] = (km ^ mask, kr ^ r)
                    pivots[pcol] = (mask, r)
                    break
                else:
                    mask ^= prev[0]
                    r ^= prev[1]
            if mask == 0 and r == 1:
                return False, True  # 0 = 1 over GF(2) => PROVABLY UNSAT!

        # Inspect RREF rows for forced units (weight 1) and equivalences (weight 2)
        existing_bins: set[tuple[int, int]] = set()
        for cl in self.clauses:
            if len(cl) == 2:
                a, b = cl[0], cl[1]
                existing_bins.add((a, b) if a < b else (b, a))

        changed = False
        new_units: list[int] = []
        new_bins: list[tuple[int, int]] = []
        for mask, r in pivots.values():
            bc = mask.bit_count()
            if bc == 1:
                col = mask.bit_length() - 1
                v = col_to_v[col]
                new_units.append(v if r == 1 else -v)
            elif bc == 2:
                c_hi = mask.bit_length() - 1
                c_lo = (mask ^ (1 << c_hi)).bit_length() - 1
                u, w = col_to_v[c_lo], col_to_v[c_hi]
                if r == 0:  # u == w -> (-u, w), (u, -w)
                    pairs = [(-u, w), (u, -w)]
                else:       # u == -w -> (u, w), (-u, -w)
                    pairs = [(u, w), (-u, -w)]
                for a, b in pairs:
                    p = (a, b) if a < b else (b, a)
                    if p not in existing_bins:
                        existing_bins.add(p)
                        new_bins.append(p)

        if new_units:
            for u in new_units:
                self.clauses.append([u])
            changed = True
        if new_bins:
            for a, b in new_bins:
                self.clauses.append([a, b])
            changed = True
        if changed:
            return True, True

        # Pure-XOR Connected Component Elimination (solves SAT pure-XOR systems in 0 conflicts!)
        if eliminate_pure and pure_vars:
            # Build connected components of XOR equations over all_xor_vars
            var_to_eqs: dict[int, list[int]] = {}
            for eq_idx, (vs, _) in enumerate(xors):
                for v in vs:
                    var_to_eqs.setdefault(v, []).append(eq_idx)

            visited_eq: set[int] = set()
            pure_comp_clause_keys: set[tuple[int, ...]] = set()
            eliminated_any = False

            for eq_idx in range(len(xors)):
                if eq_idx in visited_eq:
                    continue
                comp_eqs: list[int] = []
                comp_vars: set[int] = set()
                q = [eq_idx]
                visited_eq.add(eq_idx)
                while q:
                    cur = q.pop()
                    comp_eqs.append(cur)
                    for v in xors[cur][0]:
                        if v not in comp_vars:
                            comp_vars.add(v)
                            for nxt in var_to_eqs[v]:
                                if nxt not in visited_eq:
                                    visited_eq.add(nxt)
                                    q.append(nxt)

                # Only eliminate component if EVERY variable in it has ZERO non-XOR clauses!
                if all(non_xor_deg.get(v, 0) == 0 for v in comp_vars):
                    # Solve this component completely in GF(2) RREF and push onto recon_stack
                    cv_list = sorted(comp_vars)
                    c_map = {v: i for i, v in enumerate(cv_list)}
                    c_pivs: dict[int, tuple[int, int]] = {}
                    for ei in comp_eqs:
                        vs_e, rhs_e = xors[ei]
                        m_e = 0
                        for v in vs_e:
                            m_e |= 1 << c_map[v]
                        r_e = rhs_e & 1
                        while m_e:
                            pc = m_e.bit_length() - 1
                            prev = c_pivs.get(pc)
                            if prev is None:
                                pbit = 1 << pc
                                for kc in list(c_pivs.keys()):
                                    km, kr = c_pivs[kc]
                                    if km & pbit:
                                        c_pivs[kc] = (km ^ m_e, kr ^ r_e)
                                c_pivs[pc] = (m_e, r_e)
                                break
                            else:
                                m_e ^= prev[0]
                                r_e ^= prev[1]
                        if m_e == 0 and r_e == 1:
                            return False, True

                    # Push each RREF pivot equation (in RREF, other vars are strictly free!)
                    for pc, (pm, pr) in c_pivs.items():
                        pv = cv_list[pc]
                        rest = pm ^ (1 << pc)
                        other_vs: list[int] = []
                        while rest:
                            lsb = rest & -rest
                            other_vs.append(cv_list[lsb.bit_length() - 1])
                            rest ^= lsb
                        self.recon_stack.append(("xor_elim", pv, other_vs, pr))

                    # Mark all clauses of these XOR equations for removal
                    for ei in comp_eqs:
                        vs_e, _ = xors[ei]
                        vs_set = set(vs_e)
                        # Remove all clauses over exact variable set vs_e belonging to xor_clause_keys
                        for cl in self.clauses:
                            if len(cl) == len(vs_e) and all(abs(l) in vs_set for l in cl):
                                k_cl = tuple(sorted(cl))
                                if k_cl in xor_clause_keys:
                                    pure_comp_clause_keys.add(k_cl)
                    eliminated_any = True

            # Also peel degree-1 pure-XOR variables (appear in 0 non-XOR clauses & only 1 XOR eq!)
            if not eliminated_any:
                peel_eqs: set[int] = set()
                for v in pure_vars:
                    eqs_v = var_to_eqs.get(v, [])
                    if len(eqs_v) == 1:
                        ei = eqs_v[0]
                        if ei not in peel_eqs:
                            peel_eqs.add(ei)
                            vs_e, rhs_e = xors[ei]
                            other_vs = [u for u in vs_e if u != v]
                            self.recon_stack.append(("xor_elim", v, other_vs, rhs_e))
                            vs_set = set(vs_e)
                            for cl in self.clauses:
                                if len(cl) == len(vs_e) and all(abs(l) in vs_set for l in cl):
                                    k_cl = tuple(sorted(cl))
                                    if k_cl in xor_clause_keys:
                                        pure_comp_clause_keys.add(k_cl)
                            eliminated_any = True

            if eliminated_any and pure_comp_clause_keys:
                self.clauses = [
                    cl for cl in self.clauses
                    if tuple(sorted(cl)) not in pure_comp_clause_keys
                ]
                return True, True

        return True, False

    def _extract_surviving_xors(self) -> list[tuple[list[int], int]]:
        ok, xors, _ = self._detect_xor_equations()
        if not ok or not xors:
            return []
        return [(list(vs), rhs) for vs, rhs in xors if len(vs) >= 3]

    # --- Pass 5: Subsumption & Self-Subsuming Resolution (SSR) ---

    def _subsume_ssr(self) -> tuple[bool, bool]:
        m = len(self.clauses)
        if m <= 1:
            return True, False

        alive = [True] * m
        sigs = [0] * m
        csets: list[set[int]] = []
        occ: dict[int, list[int]] = {}
        for idx, cl in enumerate(self.clauses):
            s = 0
            cs = set(cl)
            csets.append(cs)
            for lit in cl:
                s |= 1 << (abs(lit) & 63)
                occ.setdefault(lit, []).append(idx)
            sigs[idx] = s

        order = sorted(range(m), key=lambda i: len(self.clauses[i]))
        changed = False
        ops = 0
        for i in order:
            if not alive[i]:
                continue
            cl = self.clauses[i]
            ln = len(cl)
            if ln == 0:
                return False, True
            if ln > 8:
                break
            si = sigs[i]
            csi = csets[i]

            # Subsumption: find literal with smallest positive occurrence list
            min_lit = min(cl, key=lambda l: len(occ.get(l, ())))
            for j in occ.get(min_lit, ()):
                if j == i or not alive[j]:
                    continue
                if len(self.clauses[j]) < ln:
                    continue
                ops += 1
                if ops > 250000:
                    break
                if (si & ~sigs[j]) == 0 and csi.issubset(csets[j]):
                    alive[j] = False
                    changed = True

            if ops > 250000:
                break

            # Self-Subsuming Resolution (SSR): strengthen clauses containing -l and (cl \ {l})
            if ln <= 5:
                for piv in cl:
                    neg_list = occ.get(-piv, ())
                    if len(neg_list) > 64:
                        continue
                    for j in neg_list:
                        if j == i or not alive[j]:
                            continue
                        if len(self.clauses[j]) < ln:
                            continue
                        ops += 1
                        if ops > 250000:
                            break
                        if (si & ~sigs[j]) != 0:
                            continue
                        csj = csets[j]
                        if -piv in csj and all((lit == piv or lit in csj) for lit in cl):
                            csj.remove(-piv)
                            new_lits = sorted(csj)
                            if not new_lits:
                                return False, True
                            self.clauses[j] = new_lits
                            ns = 0
                            for lit in new_lits:
                                ns |= 1 << (abs(lit) & 63)
                            sigs[j] = ns
                            changed = True
                    if ops > 250000:
                        break
            if ops > 250000:
                break

        if changed:
            seen_cl: set[tuple[int, ...]] = set()
            out: list[list[int]] = []
            for idx, cl in enumerate(self.clauses):
                if not alive[idx]:
                    continue
                if not cl:
                    return False, True
                key = tuple(sorted(cl))
                if key not in seen_cl:
                    seen_cl.add(key)
                    out.append(list(key))
            self.clauses = out
        return True, changed

    # --- Pass 6A: Bounded Variable Elimination (SatELite BVE) ---

    def _bve(self) -> tuple[bool, bool]:
        m = len(self.clauses)
        if m == 0:
            return True, False

        alive = [True] * m
        pos_occ: dict[int, list[int]] = {}
        neg_occ: dict[int, list[int]] = {}
        all_vars: set[int] = set()
        for idx, cl in enumerate(self.clauses):
            for lit in cl:
                if lit > 0:
                    pos_occ.setdefault(lit, []).append(idx)
                    all_vars.add(lit)
                else:
                    v = -lit
                    neg_occ.setdefault(v, []).append(idx)
                    all_vars.add(v)

        # Prioritize low-product variables (gate outputs, chain variables, etc.)
        cands = []
        for v in all_vars:
            p_n = len(pos_occ.get(v, ()))
            n_n = len(neg_occ.get(v, ()))
            if p_n == 0 or n_n == 0:
                continue
            if p_n + n_n <= 10 and p_n * n_n <= 24:
                cands.append((p_n * n_n, p_n + n_n, v))
        cands.sort()

        changed = False
        eliminated = 0
        for _, _, v in cands:
            if eliminated >= 400 or self._timed_out():
                break
            p_ids = [i for i in pos_occ.get(v, ()) if alive[i]]
            n_ids = [i for i in neg_occ.get(v, ()) if alive[i]]
            if not p_ids or not n_ids:
                continue
            if len(p_ids) + len(n_ids) > 10 or len(p_ids) * len(n_ids) > 24:
                continue

            old_cnt = len(p_ids) + len(n_ids)
            old_lits = sum(len(self.clauses[i]) for i in p_ids) + sum(len(self.clauses[i]) for i in n_ids)
            resolvents: list[list[int]] = []
            seen_res: set[tuple[int, ...]] = set()
            abort = False
            for pi in p_ids:
                pc = self.clauses[pi]
                for ni in n_ids:
                    nc = self.clauses[ni]
                    merged: set[int] = set()
                    taut = False
                    for lit in pc:
                        if lit == v:
                            continue
                        merged.add(lit)
                    for lit in nc:
                        if lit == -v:
                            continue
                        if -lit in merged:
                            taut = True
                            break
                        merged.add(lit)
                    if taut:
                        continue
                    if not merged:
                        return False, True  # Empty resolvent => UNSAT!
                    if len(merged) > 10:
                        abort = True
                        break
                    rk = tuple(sorted(merged))
                    if rk not in seen_res:
                        seen_res.add(rk)
                        resolvents.append(list(rk))
                        if len(resolvents) > old_cnt:
                            abort = True
                            break
                if abort:
                    break

            if abort:
                continue
            new_lits = sum(len(r) for r in resolvents)
            if len(resolvents) <= old_cnt and new_lits <= old_lits + 16:
                pos_copy = [list(self.clauses[i]) for i in p_ids]
                neg_copy = [list(self.clauses[i]) for i in n_ids]
                self.recon_stack.append(("bve", v, pos_copy, neg_copy))
                for i in p_ids:
                    alive[i] = False
                for i in n_ids:
                    alive[i] = False
                for r in resolvents:
                    new_idx = len(self.clauses)
                    self.clauses.append(r)
                    alive.append(True)
                    for lit in r:
                        if lit > 0:
                            pos_occ.setdefault(lit, []).append(new_idx)
                        else:
                            neg_occ.setdefault(-lit, []).append(new_idx)
                changed = True
                eliminated += 1

        if changed:
            seen_cl: set[tuple[int, ...]] = set()
            out: list[list[int]] = []
            for idx, cl in enumerate(self.clauses):
                if not alive[idx]:
                    continue
                key = tuple(sorted(cl))
                if key not in seen_cl:
                    seen_cl.add(key)
                    out.append(list(key))
            self.clauses = out
        return True, changed

    # --- Pass 6B: Blocked Clause Elimination (BCE) ---

    def _bce(self) -> bool:
        m = len(self.clauses)
        if m == 0:
            return False
        alive = [True] * m
        occ: dict[int, list[int]] = {}
        csets: list[set[int]] = []
        for idx, cl in enumerate(self.clauses):
            csets.append(set(cl))
            for lit in cl:
                occ.setdefault(lit, []).append(idx)

        changed = False
        removed = 0
        for idx, cl in enumerate(self.clauses):
            if not alive[idx] or len(cl) < 3:
                continue
            if removed >= 500 or self._timed_out():
                break
            cs = csets[idx]
            for piv in cl:
                neg_ids = [j for j in occ.get(-piv, ()) if alive[j] and j != idx]
                if len(neg_ids) > 12:
                    continue
                blocked = True
                for j in neg_ids:
                    csj = csets[j]
                    # Check if resolving cl and clauses[j] on piv is a tautology
                    has_taut = False
                    for lit in cs:
                        if lit != piv and -lit in csj:
                            has_taut = True
                            break
                    if not has_taut:
                        blocked = False
                        break
                if blocked:
                    alive[idx] = False
                    self.recon_stack.append(("bce", piv, list(cl)))
                    changed = True
                    removed += 1
                    break

        if changed:
            self.clauses = [cl for idx, cl in enumerate(self.clauses) if alive[idx]]
        return changed

    # --- Pass 7: Maximal AMO Cliques + Certified Hall/Pigeonhole Counting & Tightness ---

    def _amo_hall(self) -> tuple[bool, bool]:
        # Build incompatibility graph: binary clause (a, b) => at most one of (-a, -b) is TRUE
        adj: dict[int, set[int]] = {}
        for cl in self.clauses:
            if len(cl) == 2:
                u, v = -cl[0], -cl[1]
                if u != v:
                    adj.setdefault(u, set()).add(v)
                    adj.setdefault(v, set()).add(u)

        if not adj:
            return True, False

        # Find maximal cliques of size >= 3 via Bron-Kerbosch with Tomita pivoting (capped)
        cliques: list[frozenset[int]] = []
        max_cliques = 800
        nodes_deg2 = [u for u, nbrs in adj.items() if len(nbrs) >= 2]
        if not nodes_deg2:
            return True, False

        # Iterative / bounded Bron-Kerbosch per degeneracy ordering
        nodes_sorted = sorted(nodes_deg2, key=lambda u: len(adj[u]))
        rank = {u: i for i, u in enumerate(nodes_sorted)}

        def bk(R: list[int], P: set[int], X: set[int]) -> None:
            if len(cliques) >= max_cliques:
                return
            if not P and not X:
                if len(R) >= 3:
                    cliques.append(frozenset(R))
                return
            # Choose Tomita pivot maximizing |P & adj[u]|
            pivot = None
            best_deg = -1
            for u in P | X:
                d = len(P & adj[u])
                if d > best_deg:
                    best_deg = d
                    pivot = u
            cand = list(P - adj[pivot]) if pivot is not None else list(P)
            for v in cand:
                if len(cliques) >= max_cliques:
                    return
                nv = adj[v]
                R.append(v)
                bk(R, P & nv, X & nv)
                R.pop()
                P.remove(v)
                X.add(v)

        for u in nodes_sorted:
            if len(cliques) >= max_cliques or self._timed_out():
                break
            ru = rank[u]
            nu = adj[u]
            P = {w for w in nu if w in rank and rank[w] > ru}
            X = {w for w in nu if w in rank and rank[w] < ru}
            if len(P) + 1 >= 3:
                bk([u], P, X)

        if not cliques:
            return True, False

        # Candidate ALO clauses of length >= 2
        alo_clauses = [cl for cl in self.clauses if len(cl) >= 2]
        if not alo_clauses:
            return True, False

        def is_valid_clique(q: frozenset[int]) -> bool:
            ql = list(q)
            for i in range(len(ql)):
                ai = adj.get(ql[i], ())
                for j in range(i + 1, len(ql)):
                    if ql[j] not in ai:
                        return False
            return True

        def check_clique_family(fam: list[frozenset[int]]) -> tuple[bool, list[int]]:
            """Run certified Hall refutation & Hall tightness deduction on clique family `fam`."""
            # Assign each literal to an owner clique in `fam`
            owner: dict[int, int] = {}
            for qi, q in enumerate(fam):
                for lit in q:
                    if lit not in owner:
                        owner[lit] = qi

            # Collect ALO clauses whose EVERY literal is covered by `owner`
            covered_alos: list[tuple[int, list[int], list[int]]] = []
            for cl in alo_clauses:
                if all(lit in owner for lit in cl):
                    q_ids = sorted({owner[lit] for lit in cl})
                    covered_alos.append((len(q_ids), cl, q_ids))
            if not covered_alos:
                return True, []

            # Pick a maximal pairwise literal-disjoint subset S (fewest owner cliques first!)
            covered_alos.sort(key=lambda item: (item[0], len(item[1])))
            used_lits: set[int] = set()
            S_clauses: list[list[int]] = []
            S_qids: list[list[int]] = []
            for _, cl, q_ids in covered_alos:
                if any(lit in used_lits for lit in cl):
                    continue
                used_lits.update(cl)
                S_clauses.append(cl)
                S_qids.append(q_ids)

            if not S_clauses:
                return True, []

            # Exact bipartite matching between S_clauses (left) and fam (right) via DFS augmenting paths
            n_left = len(S_clauses)
            match_r: dict[int, int] = {}
            match_l: list[int] = [-1] * n_left

            for u in range(n_left):
                visited_r: set[int] = set()
                def dfs(left_i: int) -> bool:
                    for r in S_qids[left_i]:
                        if r in visited_r:
                            continue
                        visited_r.add(r)
                        if r not in match_r or dfs(match_r[r]):
                            match_r[r] = left_i
                            match_l[left_i] = r
                            return True
                    return False
                dfs(u)

            unmatched = [i for i in range(n_left) if match_l[i] == -1]
            if unmatched:
                # Extract exact Hall witness via alternating paths from unmatched left vertices
                vis_l: set[int] = set(unmatched)
                vis_r: set[int] = set()
                queue = list(unmatched)
                while queue:
                    li = queue.pop()
                    for r in S_qids[li]:
                        if r not in vis_r:
                            vis_r.add(r)
                            ml = match_r.get(r)
                            if ml is not None and ml not in vis_l:
                                vis_l.add(ml)
                                queue.append(ml)
                # Explicit mathematical certificate verification!
                if len(vis_r) < len(vis_l):
                    seen_u: set[int] = set()
                    disjoint_ok = True
                    for li in vis_l:
                        for lit in S_clauses[li]:
                            if lit in seen_u:
                                disjoint_ok = False
                                break
                            seen_u.add(lit)
                    cover_u: set[int] = set()
                    cliques_ok = True
                    for r in vis_r:
                        if not is_valid_clique(fam[r]):
                            cliques_ok = False
                            break
                        cover_u.update(fam[r])
                    if disjoint_ok and cliques_ok and seen_u.issubset(cover_u):
                        return False, []  # 100% CERTIFIED HALL / PIGEONHOLE UNSAT!

            # Check Hall Tightness: if total matched cliques cover all of S_clauses with |Q_used| == |S_clauses|
            # or per connected component of the (S, Q) bipartite graph!
            forced_false: list[int] = []
            vis_comp_l: set[int] = set()
            r_to_l: dict[int, list[int]] = {}
            for li, qids in enumerate(S_qids):
                for r in qids:
                    r_to_l.setdefault(r, []).append(li)
            for start_l in range(n_left):
                if start_l in vis_comp_l:
                    continue
                comp_l: list[int] = []
                comp_r: set[int] = set()
                q_bfs = [start_l]
                vis_comp_l.add(start_l)
                while q_bfs:
                    li = q_bfs.pop()
                    comp_l.append(li)
                    for r in S_qids[li]:
                        if r not in comp_r:
                            comp_r.add(r)
                            for nl in r_to_l[r]:
                                if nl not in vis_comp_l:
                                    vis_comp_l.add(nl)
                                    q_bfs.append(nl)
                if len(comp_l) == len(comp_r) and len(comp_l) >= 2:
                    u_lits: set[int] = set()
                    for li in comp_l:
                        u_lits.update(S_clauses[li])
                    q_lits: set[int] = set()
                    ok_c = True
                    for r in comp_r:
                        if not is_valid_clique(fam[r]):
                            ok_c = False
                            break
                        q_lits.update(fam[r])
                    if ok_c and u_lits.issubset(q_lits):
                        outside = q_lits - u_lits
                        for lit in outside:
                            forced_false.append(-lit)
            return True, forced_false

        # Build candidate clique families:
        # 1) Largest cliques first (greedy disjoint-vertex cover) -> catches PHP & K_{k+1} in k-coloring!
        # 2) Grouped by exact clique size (for uniform sizes s >= 3, e.g. hole cliques vs vertex cliques!)
        families: list[list[frozenset[int]]] = []
        cliques_by_size_desc = sorted(cliques, key=lambda q: -len(q))

        # Family A: greedy largest-first disjoint clique cover
        fam_a: list[frozenset[int]] = []
        used_a: set[int] = set()
        for q in cliques_by_size_desc:
            if not (q & used_a):
                fam_a.append(q)
                used_a.update(q)
        if fam_a:
            families.append(fam_a)

        # Family B: by exact clique size buckets (crucial when vertex-cliques have size k and color-cliques have size k+1!)
        by_sz: dict[int, list[frozenset[int]]] = {}
        for q in cliques:
            by_sz.setdefault(len(q), []).append(q)
        for sz, qlist in sorted(by_sz.items(), key=lambda kv: -kv[0]):
            if len(qlist) >= 2:
                # Try both full bucket and disjoint subset of bucket
                families.append(qlist)
                if len(families) >= 8:
                    break

        forced_units_all: set[int] = set()
        for fam in families:
            ok, units = check_clique_family(fam)
            if not ok:
                return False, True
            forced_units_all.update(units)

        if forced_units_all:
            for u in sorted(forced_units_all):
                self.clauses.append([u])
            return True, True
        return True, False

    # --- Pass 8: Verified Static Symmetry Breaking (BreakID-lite) ---

    def _break_symmetry(self) -> bool:
        """Detect & break verified variable-swap and color-partition symmetries."""
        if len(self.clauses) < 6 or len(self.clauses) > 10000:
            return False

        # Build canonical clause set for exact O(affected) automorphism verification
        clause_set: set[tuple[int, ...]] = {tuple(sorted(cl)) for cl in self.clauses}
        var_clauses: dict[int, list[tuple[int, ...]]] = {}
        for ck in clause_set:
            for lit in ck:
                v = lit if lit > 0 else -lit
                var_clauses.setdefault(v, []).append(ck)

        def verify_involution(swap_map: dict[int, int]) -> bool:
            """Return True iff variable involution `swap_map` is an exact automorphism of `clause_set`."""
            affected: set[tuple[int, ...]] = set()
            for v in swap_map:
                affected.update(var_clauses.get(v, ()))
            for ck in affected:
                mapped = tuple(sorted(
                    (swap_map[lit] if lit in swap_map else lit) if lit > 0
                    else (-swap_map[-lit] if -lit in swap_map else lit)
                    for lit in ck
                ))
                if mapped not in clause_set:
                    return False
            return True

        def add_verified_clause(cl: list[int]) -> None:
            ck = tuple(sorted(cl))
            if ck not in clause_set:
                clause_set.add(ck)
                self.clauses.append(list(ck))
                for lit in ck:
                    v = lit if lit > 0 else -lit
                    var_clauses.setdefault(v, []).append(ck)

        added_any = False

        # A. Color / Column-swap symmetries across uniform disjoint ALO clauses (e.g. Graph k-Coloring!)
        # Find disjoint all-positive clauses of the same length k in [3..10]
        by_len: dict[int, list[list[int]]] = {}
        for cl in self.clauses:
            if 3 <= len(cl) <= 10 and all(lit > 0 for lit in cl):
                by_len.setdefault(len(cl), []).append(sorted(cl))

        for k, rows in by_len.items():
            if len(rows) < 4:
                continue
            # Filter to pairwise disjoint rows
            used_v: set[int] = set()
            disj_rows: list[list[int]] = []
            for r in rows:
                if not any(v in used_v for v in r):
                    used_v.update(r)
                    disj_rows.append(r)
            if len(disj_rows) < 4:
                continue

            # Test if columns 0..k-1 are mutually symmetric (swapping col c1 <-> c2 across disj_rows)!
            sym_cols = [0]
            for c in range(1, k):
                smap: dict[int, int] = {}
                for r in disj_rows:
                    smap[r[0]] = r[c]
                    smap[r[c]] = r[0]
                if verify_involution(smap):
                    sym_cols.append(c)

            if len(sym_cols) == k:
                # Build adjacency between rows via incompatibility binary clauses (-r1[c0], -r2[c0])
                c0 = sym_cols[0]
                row_of_var = {r[c0]: idx for idx, r in enumerate(disj_rows)}
                row_adj: list[set[int]] = [set() for _ in range(len(disj_rows))]
                for ck in clause_set:
                    if len(ck) == 2 and ck[0] < 0 and ck[1] < 0:
                        u_r = row_of_var.get(-ck[0])
                        w_r = row_of_var.get(-ck[1])
                        if u_r is not None and w_r is not None and u_r != w_r:
                            row_adj[u_r].add(w_r)
                            row_adj[w_r].add(u_r)

                # Pick greedy clique in row_adj starting from highest-degree row
                clique_rows: list[int] = []
                cand_rows = sorted(range(len(disj_rows)), key=lambda i: -len(row_adj[i]))
                for r_idx in cand_rows:
                    if all(r_idx in row_adj[prev] for prev in clique_rows):
                        clique_rows.append(r_idx)
                    if len(clique_rows) >= len(sym_cols):
                        break

                # Sequentially break color symmetry on clique_rows, RE-VERIFYING remaining swaps each step!
                avail_cols = list(sym_cols)
                fixed_pairs: list[tuple[int, int]] = []
                for r_idx in clique_rows:
                    if len(avail_cols) < 2:
                        break
                    # Explicitly verify r_idx cannot share any previously fixed color
                    excl_ok = True
                    for prev_r, prev_c in fixed_pairs:
                        a_l = -disj_rows[prev_r][prev_c]
                        b_l = -disj_rows[r_idx][prev_c]
                        pair = (a_l, b_l) if a_l < b_l else (b_l, a_l)
                        if pair not in clause_set:
                            excl_ok = False
                            break
                    if not excl_ok:
                        break
                    target_c = avail_cols[0]
                    # Verify that target_c is still interchangeable with EVERY remaining col in avail_cols!
                    all_sym = True
                    for other_c in avail_cols[1:]:
                        smap = {}
                        for r in disj_rows:
                            smap[r[target_c]] = r[other_c]
                            smap[r[other_c]] = r[target_c]
                        if not verify_involution(smap):
                            all_sym = False
                            break
                    if not all_sym:
                        break
                    add_verified_clause([disj_rows[r_idx][target_c]])
                    fixed_pairs.append((r_idx, target_c))
                    avail_cols.pop(0)
                    added_any = True
                if added_any:
                    break

        # B. Pairwise interchangeable variables (single-var swap automorphisms)
        if not added_any and len(var_clauses) <= 400:
            sigs: dict[tuple, list[int]] = {}
            for v, clist in var_clauses.items():
                p_lens = sorted(len(c) for c in clist if v in c)
                n_lens = sorted(len(c) for c in clist if -v in c)
                sigs.setdefault((tuple(p_lens), tuple(n_lens)), []).append(v)
            broken = 0
            for bucket in sigs.values():
                if len(bucket) < 2 or len(bucket) > 32:
                    continue
                bucket.sort()
                for i in range(len(bucket) - 1):
                    u, w = bucket[i], bucket[i + 1]
                    if verify_involution({u: w, w: u}):
                        add_verified_clause([-u, w])
                        added_any = True
                        broken += 1
                        if broken >= 32:
                            break
                if broken >= 32:
                    break

        return added_any

    # --- Exact SAT Model Reconstruction ---

    def reconstruct(self, partial_model: dict[int, bool], num_vars: int) -> dict[int, bool]:
        """Reconstruct a complete valid SAT model over 1..num_vars from simplified model."""
        model: dict[int, bool] = {v: bool(partial_model.get(v, False)) for v in range(1, num_vars + 1)}

        def eval_lit(lit: int) -> bool:
            v = lit if lit > 0 else -lit
            val = model.get(v, False)
            return val if lit > 0 else (not val)

        for entry in reversed(self.recon_stack):
            kind = entry[0]
            if kind == "fix":
                _, v, val = entry
                model[v] = bool(val)
            elif kind == "equiv":
                _, v, rep_lit = entry
                model[v] = eval_lit(rep_lit)
            elif kind == "xor_elim":
                _, pv, other_vs, rhs = entry
                acc = rhs & 1
                for ov in other_vs:
                    if model.get(ov, False):
                        acc ^= 1
                model[pv] = bool(acc)
            elif kind == "bve":
                _, v, pos_clauses, _neg_clauses = entry
                need_true = False
                for cl in pos_clauses:
                    sat = False
                    for lit in cl:
                        if lit == v:
                            continue
                        if eval_lit(lit):
                            sat = True
                            break
                    if not sat:
                        need_true = True
                        break
                model[v] = need_true
            elif kind == "bce":
                _, piv, cl = entry
                sat = any(eval_lit(lit) for lit in cl)
                if not sat:
                    v = piv if piv > 0 else -piv
                    model[v] = (piv > 0)

        return model
