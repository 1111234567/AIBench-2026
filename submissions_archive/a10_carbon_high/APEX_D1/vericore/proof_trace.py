"""Linear-resolution proof trace recorder, trimmer, and standalone certificate verifier."""

from __future__ import annotations

from typing import Any

from vericore.types import PROOF_MAGIC, ProofError, ProofStep


class ProofTrace:
    """Append-only recorder of original clauses and ordered linear-resolution derivations."""

    def __init__(self, magic: str = PROOF_MAGIC) -> None:
        self.magic: str = str(magic)
        self.originals: dict[int, list[int]] = {}
        self.steps: list[ProofStep] = []
        self._by_cid: dict[int, ProofStep] = {}
        self.empty_clause_id: int | None = None

    def record_original(self, clause_id: int, lits: list[int]) -> None:
        clean = list(lits)
        self.originals[clause_id] = clean
        step = ProofStep(
            clause_id=clause_id,
            lits=clean,
            antecedents=[],
            is_original=True,
        )
        self._by_cid[clause_id] = step

    def record_derivation(
        self,
        clause_id: int,
        lits: list[int],
        antecedents: list[int],
    ) -> ProofStep:
        step = ProofStep(
            clause_id=clause_id,
            lits=list(lits),
            antecedents=[int(a) for a in antecedents],
            is_original=False,
        )
        self.steps.append(step)
        self._by_cid[clause_id] = step
        if len(step.lits) == 0:
            self.empty_clause_id = clause_id
        return step

    def has_empty_clause(self) -> bool:
        return self.empty_clause_id is not None

    def trim_to_core(self) -> ProofTrace:
        """Return a compact ProofTrace containing only derivations reachable from []."""
        trimmed = ProofTrace(magic=self.magic)
        if self.empty_clause_id is None:
            for cid, lits in self.originals.items():
                trimmed.record_original(cid, lits)
            return trimmed

        needed: set[int] = set()
        stack: list[int] = [self.empty_clause_id]
        while stack:
            cid = stack.pop()
            if cid in needed:
                continue
            needed.add(cid)
            st = self._by_cid.get(cid)
            if st is not None and not st.is_original:
                for ant in st.antecedents:
                    if ant not in needed:
                        stack.append(ant)

        for cid, lits in self.originals.items():
            if cid in needed:
                trimmed.record_original(cid, lits)
        for st in self.steps:
            if st.clause_id in needed:
                trimmed.record_derivation(st.clause_id, st.lits, st.antecedents)
        return trimmed

    def to_dict(self) -> dict[str, Any]:
        return {
            "magic": self.magic,
            "originals": {str(k): list(v) for k, v in self.originals.items()},
            "steps": [st.to_dict() for st in self.steps],
            "empty_clause_id": self.empty_clause_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProofTrace:
        tr = cls(magic=str(data.get("magic", PROOF_MAGIC)))
        for k, v in (data.get("originals") or {}).items():
            tr.record_original(int(k), [int(x) for x in v])
        for raw_st in data.get("steps") or []:
            st = ProofStep.from_dict(raw_st)
            tr.record_derivation(st.clause_id, st.lits, st.antecedents)
        return tr

    def step_count(self) -> int:
        return len(self.steps)


def resolve_chain(
    clause_map: dict[int, frozenset[int]],
    antecedents: list[int],
) -> tuple[frozenset[int] | None, str]:
    """Apply ordered binary resolution across `antecedents`.

    Returns `(resolvent_frozenset, "")` on success or `(None, error_message)` on failure.
    """
    if not antecedents:
        return None, "Empty antecedent chain"
    first_id = antecedents[0]
    if first_id not in clause_map:
        return None, f"Unknown antecedent clause id {first_id}"
    acc = set(clause_map[first_id])
    for pos, ant_id in enumerate(antecedents[1:], start=1):
        if ant_id not in clause_map:
            return None, f"Unknown antecedent clause id {ant_id} at chain pos {pos}"
        other = clause_map[ant_id]
        pivots = [lit for lit in acc if -lit in other]
        if len(pivots) != 1:
            return None, (
                f"Resolution step {pos} (cid={ant_id}) requires exactly 1 pivot, "
                f"found {len(pivots)}"
            )
        piv = pivots[0]
        acc = (acc | other) - {piv, -piv}
    return frozenset(acc), ""


def verify_resolution_proof(
    proof: ProofTrace | dict[str, Any],
    original_clauses: list[list[int]] | None = None,
) -> tuple[bool, str]:
    """Verify a complete linear-resolution proof of the empty clause []."""
    if isinstance(proof, dict):
        tr = ProofTrace.from_dict(proof)
    else:
        tr = proof

    if tr.magic != PROOF_MAGIC:
        return False, f"Invalid proof magic: {tr.magic!r}"

    clause_map: dict[int, frozenset[int]] = {}
    for cid, lits in tr.originals.items():
        clause_map[cid] = frozenset(int(x) for x in lits)

    if original_clauses is not None:
        allowed = {frozenset(int(x) for x in cl) for cl in original_clauses}
        for cid, cl_set in clause_map.items():
            if cl_set not in allowed:
                return False, f"Proof original clause {cid} not present in formula"

    derived_empty = False
    for idx, step in enumerate(tr.steps):
        if step.is_original:
            continue
        res, err = resolve_chain(clause_map, step.antecedents)
        if err or res is None:
            return False, f"Step {idx} (cid={step.clause_id}): {err}"
        expected = frozenset(int(x) for x in step.lits)
        if res != expected:
            return False, (
                f"Step {idx} (cid={step.clause_id}): resolvent {sorted(res)} "
                f"!= declared {sorted(expected)}"
            )
        clause_map[step.clause_id] = expected
        if len(expected) == 0:
            derived_empty = True

    if not derived_empty:
        # Check if an empty original clause already existed
        if any(len(c) == 0 for c in clause_map.values()):
            return True, "ok (trivial empty clause)"
        return False, "Proof never derived the empty clause []"
    return True, "ok"
