"""Core data structures, literal encoding helpers, and protocol constants for vericore."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

VERICORE_SEED_TAG: str = 'VC-466DDB'
PROOF_MAGIC: str = 'VCPROOF-466DDB'

DEFAULT_VAR_DECAY: float = 0.96
DEFAULT_CLAUSE_DECAY: float = 0.999
DEFAULT_LUBY_BASE: int = 28
DEFAULT_REDUCE_BASE: int = 52
DEFAULT_POLARITY: bool = True
DEFAULT_EMA_FAST_ALPHA: float = 0.1
DEFAULT_EMA_SLOW_ALPHA: float = 0.01
DEFAULT_RANDOM_VAR_FREQ: float = 0.02
DEFAULT_PRNG_SEED: int = 24933
BV_SIGN_BOUNDARY_WIDTH: int = 6

UNASSIGNED: int = 0
TRUE_VAL: int = 1
FALSE_VAL: int = -1


class VeriCoreError(Exception):
    """Base exception for all vericore engine errors."""


class BVWidthError(VeriCoreError):
    """Raised when bit-vector operands have mismatched or invalid widths."""


class ProofError(VeriCoreError):
    """Raised when proof tracing or proof verification encounters an invalid step."""


class BudgetExceededError(VeriCoreError):
    """Raised internally when deterministic propagation or decision budgets are hit."""

    def __init__(self, kind: str, limit: int, observed: int) -> None:
        super().__init__(f"Deterministic {kind} budget exceeded: {observed} > {limit}")
        self.kind = kind
        self.limit = limit
        self.observed = observed


class SolveStatus(str, Enum):
    SAT = "SAT"
    UNSAT = "UNSAT"
    UNKNOWN = "UNKNOWN"


def lit_var(lit: int) -> int:
    """Return the positive variable identifier (>= 1) of a signed literal."""
    if lit == 0:
        raise ValueError("Literal 0 is reserved and invalid")
    return lit if lit > 0 else -lit


def lit_neg(lit: int) -> int:
    """Return the logical negation of a signed literal."""
    if lit == 0:
        raise ValueError("Literal 0 is reserved and invalid")
    return -lit


def lit_is_pos(lit: int) -> bool:
    """Return True if literal is positive (> 0)."""
    return lit > 0


def lit_index(lit: int) -> int:
    """Map signed literal (+/-v) to dense non-negative array index 2*v or 2*v+1."""
    if lit > 0:
        return lit << 1
    if lit < 0:
        return ((-lit) << 1) | 1
    raise ValueError("Literal 0 is reserved and invalid")


def dimacs_to_lit(token: int) -> int:
    """Validate and return a signed DIMACS literal."""
    v = int(token)
    if v == 0:
        raise ValueError("Zero is a clause terminator, not a literal")
    return v


def lit_to_dimacs(lit: int) -> int:
    """Return signed DIMACS representation of a literal."""
    return int(lit)


def validate_literal_list(lits: list[int]) -> list[int]:
    """Validate a sequence of signed non-zero integer literals."""
    out: list[int] = []
    for raw in lits:
        iv = int(raw)
        if iv == 0:
            raise ValueError("Clause literal cannot be 0")
        out.append(iv)
    return out


@dataclass
class WatchEntry:
    """Single entry in a literal's two-watched-literal watch list."""

    cid: int
    blocker: int

    def copy(self) -> WatchEntry:
        return WatchEntry(cid=self.cid, blocker=self.blocker)


@dataclass
class ScopeFrame:
    """Metadata for one incremental push() scope frame."""

    depth: int
    activation_lit: int
    clauses_before: int
    vars_before: int


@dataclass
class ProofStep:
    """One derived step in a linear-resolution UNSAT certificate."""

    clause_id: int
    lits: list[int]
    antecedents: list[int]
    is_original: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "lits": list(self.lits),
            "antecedents": list(self.antecedents),
            "is_original": bool(self.is_original),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProofStep:
        return cls(
            clause_id=int(data["clause_id"]),
            lits=[int(x) for x in data.get("lits", [])],
            antecedents=[int(x) for x in data.get("antecedents", [])],
            is_original=bool(data.get("is_original", False)),
        )


@dataclass
class ConflictInfo:
    """Output of 1-UIP conflict analysis."""

    learned_lits: list[int]
    backtrack_level: int
    lbd: int
    resolution_chain: list[int]
    minimized_count: int = 0
    level0_resolved_vars: list[int] = field(default_factory=list)


@dataclass
class SolverConfig:
    """Runtime configuration for VeriCoreSolver."""

    var_decay: float = DEFAULT_VAR_DECAY
    clause_decay: float = DEFAULT_CLAUSE_DECAY
    luby_base: int = DEFAULT_LUBY_BASE
    reduce_base: int = DEFAULT_REDUCE_BASE
    reduce_increment: int = 24
    default_polarity: bool = DEFAULT_POLARITY
    enable_minimization: bool = True
    enable_phase_saving: bool = True
    enable_restarts: bool = True
    enable_ema_restarts: bool = False
    enable_proof: bool = False
    ema_fast_alpha: float = DEFAULT_EMA_FAST_ALPHA
    ema_slow_alpha: float = DEFAULT_EMA_SLOW_ALPHA
    ema_margin: float = 1.25
    random_var_freq: float = DEFAULT_RANDOM_VAR_FREQ
    prng_seed: int = DEFAULT_PRNG_SEED
    glue_lbd_limit: int = 2
    prop_budget: int | None = None
    dec_budget: int | None = None
    conflict_budget: int | None = None

    def copy(self) -> SolverConfig:
        return SolverConfig(
            var_decay=self.var_decay,
            clause_decay=self.clause_decay,
            luby_base=self.luby_base,
            reduce_base=self.reduce_base,
            reduce_increment=self.reduce_increment,
            default_polarity=self.default_polarity,
            enable_minimization=self.enable_minimization,
            enable_phase_saving=self.enable_phase_saving,
            enable_restarts=self.enable_restarts,
            enable_ema_restarts=self.enable_ema_restarts,
            enable_proof=self.enable_proof,
            ema_fast_alpha=self.ema_fast_alpha,
            ema_slow_alpha=self.ema_slow_alpha,
            ema_margin=self.ema_margin,
            random_var_freq=self.random_var_freq,
            prng_seed=self.prng_seed,
            glue_lbd_limit=self.glue_lbd_limit,
            prop_budget=self.prop_budget,
            dec_budget=self.dec_budget,
            conflict_budget=self.conflict_budget,
        )


@dataclass
class SolverStats:
    """Deterministic execution counters recorded by VeriCoreSolver."""

    decisions: int = 0
    propagations: int = 0
    conflicts: int = 0
    restarts: int = 0
    learnts_added: int = 0
    learnts_deleted: int = 0
    db_reductions: int = 0
    minimized_lits: int = 0
    binary_propagations: int = 0
    long_propagations: int = 0
    watch_relocations: int = 0
    assumption_calls: int = 0
    scope_pushes: int = 0
    scope_pops: int = 0
    proof_steps: int = 0
    activity_rescales: int = 0
    solve_calls: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "decisions": self.decisions,
            "propagations": self.propagations,
            "conflicts": self.conflicts,
            "restarts": self.restarts,
            "learnts_added": self.learnts_added,
            "learnts_deleted": self.learnts_deleted,
            "db_reductions": self.db_reductions,
            "minimized_lits": self.minimized_lits,
            "binary_propagations": self.binary_propagations,
            "long_propagations": self.long_propagations,
            "watch_relocations": self.watch_relocations,
            "assumption_calls": self.assumption_calls,
            "scope_pushes": self.scope_pushes,
            "scope_pops": self.scope_pops,
            "proof_steps": self.proof_steps,
            "activity_rescales": self.activity_rescales,
            "solve_calls": self.solve_calls,
        }

    def copy(self) -> SolverStats:
        return SolverStats(**self.to_dict())


@dataclass
class SolveResult:
    """Structured result returned by VeriCoreSolver.solve()."""

    status: SolveStatus
    model: dict[int, bool] | None = None
    unsat_core: list[int] | None = None
    stats: SolverStats = field(default_factory=SolverStats)
    budget_exceeded: str | None = None

    @property
    def is_sat(self) -> bool:
        return self.status == SolveStatus.SAT

    @property
    def is_unsat(self) -> bool:
        return self.status == SolveStatus.UNSAT

    @property
    def is_unknown(self) -> bool:
        return self.status == SolveStatus.UNKNOWN
