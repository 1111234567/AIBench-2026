"""AIBench-2026 Apex v10.0 DEBUG-D1 (100 pts): Unfamiliar 3,459-LOC Incremental CDCL SAT+BV Engine (`vericore`).

Item:
- APEX-D1 (100 pts, domain="DEBUG", requires_sandbox=True):
  Unfamiliar 13-file incremental CDCL SAT + Bit-Vector verification engine (`vericore`)
  with 12 interacting silent semantic/algorithmic bugs, ALL 22 public unit tests PASSING,
  ZERO incident reports, ZERO spoiler comments, 3 terse end-to-end failure repros, and
  3 representative public performance samples (`tests_public/perf_samples.json`).

Graded inside Win32 Low-IL sandbox (`_overlay_candidate_pkg` + `_run_debug_pkg_sandbox`)
across two strictly coupled parts totaling 100 pts with `vericore/types.py` locked:
1. Part A (45 pts): 150 deterministic hidden correctness tests (`S00..S13`: all 12 bug
   families, random 3-SAT, structured graph coloring / pigeonhole, incremental assumptions +
   nested push/pop, UNSAT core extraction, BV arithmetic/comparison/shift equivalence,
   authoritative linear-resolution proof verification, exact model checking, step budgets).
2. Part B (55 pts): Continuous deterministic weighted-step minimization
   (`W = propagations + 15 * conflicts`) on 10 hard structured SAT/UNSAT/BV performance
   benchmarks (`P01..P10`), anchored so clean textbook MiniSat (`W == W_clean`) scores
   10.0 / 55.0 (55.0 / 100 total), scaling smoothly logarithmically up to 55.0 / 55.0 at
   >= 20x step reduction, gated by `part_a_ratio ** 2` and strict soundness + stats audits.
"""

from __future__ import annotations

import ast
import json
import math
import os
import re
import sys
import textwrap
import types
from pathlib import Path
from typing import Any, Callable

from engine.common import derive_rng, is_reparse_or_symlink, safe_read_submission_text
from engine.debug_sandbox import _overlay_candidate_pkg, _run_debug_pkg_sandbox

# ============================================================================
# CATALOG & REGISTRY METADATA
# ============================================================================

CATALOG: list[dict[str, Any]] = [
    {
        "item_id": "APEX-D1",
        "domain": "DEBUG",
        "level": "L4",
        "tier": 1,
        "tier_label": "A1",
        "archetype": "incremental_cdcl_bv_debug",
        "difficulty_b": 9.2,
        "discrimination_a": 1.94,
        "effective_trials": 1.40,
        "max_points": 100,
        "is_cat": False,
        "is_frontier": False,
        "is_apex": True,
        "requires_oracle": False,
        "requires_sandbox": True,
        "requires_ui": False,
        "title": "3,200-LOC Incremental CDCL SAT+BV Engine (12 Compound Silent Bugs, 0 Incident Hints)",
    }
]

CATALOG_BY_ID: dict[str, dict[str, Any]] = {
    entry["item_id"]: entry for entry in CATALOG
}

ALL_BUG_IDS: tuple[str, ...] = (
    "B01_watches",
    "B02_conflict",
    "B03_minimize",
    "B04_assumptions",
    "B05_unsat_core",
    "B06_phase_restart",
    "B07_reduce_db",
    "B08_bv_signed",
    "B09_bv_shift",
    "B10_push_pop",
    "B11_proof_cert",
    "B12_budget_perf",
)


# ============================================================================
# SEED-PARAMETERIZED ENGINE CONFIGURATION
# ============================================================================

def _derive_seed_params(master_seed: str) -> dict[str, Any]:
    rng = derive_rng(master_seed, "apex_v10::APEX-D1::params")
    tag_hex = f"{rng.randint(0x100000, 0xFFFFFF):06X}"
    var_decay = rng.choice([0.92, 0.94, 0.95, 0.96])
    clause_decay = rng.choice([0.995, 0.997, 0.999])
    luby_base = rng.choice([24, 28, 32, 36])
    reduce_base = rng.choice([44, 48, 52, 56])
    default_polarity = rng.choice([False, True])
    bv_widths = rng.choice([[6, 8, 10], [6, 8, 12], [7, 8, 10], [6, 9, 12]])
    ema_fast_alpha = rng.choice([0.08, 0.10, 0.12])
    ema_slow_alpha = rng.choice([0.008, 0.010, 0.012])
    random_var_freq = rng.choice([0.015, 0.02, 0.025])
    return {
        "seed_tag": f"VC-{tag_hex}",
        "proof_magic": f"VCPROOF-{tag_hex}",
        "var_decay": var_decay,
        "clause_decay": clause_decay,
        "luby_base": luby_base,
        "reduce_base": reduce_base,
        "default_polarity": default_polarity,
        "bv_sign_boundary": 6,
        "bv_test_widths": bv_widths,
        "ema_fast_alpha": ema_fast_alpha,
        "ema_slow_alpha": ema_slow_alpha,
        "random_var_freq": random_var_freq,
        "prng_seed": rng.randint(10_000, 999_999),
    }


# ============================================================================
# CLEAN VERICORE PACKAGE BUILDER (13 MODULES, ~3,200 NON-BLANK LOC)
# ============================================================================

def _build_clean_vericore_files(params: dict[str, Any]) -> dict[str, str]:
    seed_tag = str(params["seed_tag"])
    proof_magic = str(params["proof_magic"])
    var_decay = float(params["var_decay"])
    clause_decay = float(params["clause_decay"])
    luby_base = int(params["luby_base"])
    reduce_base = int(params["reduce_base"])
    default_pol = bool(params["default_polarity"])
    bv_sign_boundary = int(params["bv_sign_boundary"])
    ema_fast = float(params["ema_fast_alpha"])
    ema_slow = float(params["ema_slow_alpha"])
    rand_freq = float(params["random_var_freq"])
    prng_seed = int(params["prng_seed"])

    init_py = textwrap.dedent('''\
        """vericore: Incremental CDCL SAT & Bit-Vector Verification Engine."""

        from __future__ import annotations

        from vericore.assumptions import AssumptionManager, ScopeManager
        from vericore.bv_encoder import BVContext, BVVec
        from vericore.clauses import Clause, ClauseArena
        from vericore.conflict import ConflictAnalyzer
        from vericore.heuristic import BranchHeuristic, PhaseController, VSIDSHeap
        from vericore.minimize import ClauseMinimizer
        from vericore.proof_trace import ProofTrace, verify_resolution_proof
        from vericore.restarts import BudgetTracker, LubySequence, RestartManager, SlidingEMA
        from vericore.solver import VeriCoreSolver
        from vericore.trail import Trail
        from vericore.types import (
            BVWidthError,
            BV_SIGN_BOUNDARY_WIDTH,
            BudgetExceededError,
            ConflictInfo,
            DEFAULT_CLAUSE_DECAY,
            DEFAULT_EMA_FAST_ALPHA,
            DEFAULT_EMA_SLOW_ALPHA,
            DEFAULT_LUBY_BASE,
            DEFAULT_POLARITY,
            DEFAULT_PRNG_SEED,
            DEFAULT_RANDOM_VAR_FREQ,
            DEFAULT_REDUCE_BASE,
            DEFAULT_VAR_DECAY,
            FALSE_VAL,
            PROOF_MAGIC,
            ProofError,
            ProofStep,
            ScopeFrame,
            SolveResult,
            SolveStatus,
            SolverConfig,
            SolverStats,
            TRUE_VAL,
            UNASSIGNED,
            VERICORE_SEED_TAG,
            WatchEntry,
            dimacs_to_lit,
            lit_index,
            lit_is_pos,
            lit_neg,
            lit_to_dimacs,
            lit_var,
        )
        from vericore.watches import Propagator, WatchManager

        __all__ = [
            "VeriCoreSolver",
            "BVContext",
            "BVVec",
            "Clause",
            "ClauseArena",
            "Trail",
            "WatchManager",
            "Propagator",
            "ConflictAnalyzer",
            "ClauseMinimizer",
            "VSIDSHeap",
            "PhaseController",
            "BranchHeuristic",
            "LubySequence",
            "SlidingEMA",
            "RestartManager",
            "BudgetTracker",
            "ScopeManager",
            "AssumptionManager",
            "ProofTrace",
            "verify_resolution_proof",
            "SolveStatus",
            "SolveResult",
            "SolverConfig",
            "SolverStats",
            "WatchEntry",
            "ProofStep",
            "ScopeFrame",
            "ConflictInfo",
            "BVWidthError",
            "ProofError",
            "BudgetExceededError",
            "VERICORE_SEED_TAG",
            "PROOF_MAGIC",
            "DEFAULT_VAR_DECAY",
            "DEFAULT_CLAUSE_DECAY",
            "DEFAULT_LUBY_BASE",
            "DEFAULT_REDUCE_BASE",
            "DEFAULT_POLARITY",
            "DEFAULT_EMA_FAST_ALPHA",
            "DEFAULT_EMA_SLOW_ALPHA",
            "DEFAULT_RANDOM_VAR_FREQ",
            "DEFAULT_PRNG_SEED",
            "BV_SIGN_BOUNDARY_WIDTH",
            "UNASSIGNED",
            "TRUE_VAL",
            "FALSE_VAL",
            "lit_var",
            "lit_neg",
            "lit_is_pos",
            "lit_index",
            "dimacs_to_lit",
            "lit_to_dimacs",
        ]
    ''')

    types_py = textwrap.dedent(f'''\
        """Core data structures, literal encoding helpers, and protocol constants for vericore."""

        from __future__ import annotations

        from dataclasses import dataclass, field
        from enum import Enum
        from typing import Any

        VERICORE_SEED_TAG: str = {seed_tag!r}
        PROOF_MAGIC: str = {proof_magic!r}

        DEFAULT_VAR_DECAY: float = {var_decay!r}
        DEFAULT_CLAUSE_DECAY: float = {clause_decay!r}
        DEFAULT_LUBY_BASE: int = {luby_base}
        DEFAULT_REDUCE_BASE: int = {reduce_base}
        DEFAULT_POLARITY: bool = {default_pol!r}
        DEFAULT_EMA_FAST_ALPHA: float = {ema_fast!r}
        DEFAULT_EMA_SLOW_ALPHA: float = {ema_slow!r}
        DEFAULT_RANDOM_VAR_FREQ: float = {rand_freq!r}
        DEFAULT_PRNG_SEED: int = {prng_seed}
        BV_SIGN_BOUNDARY_WIDTH: int = {bv_sign_boundary}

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
                super().__init__(f"Deterministic {{kind}} budget exceeded: {{observed}} > {{limit}}")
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
                return {{
                    "clause_id": self.clause_id,
                    "lits": list(self.lits),
                    "antecedents": list(self.antecedents),
                    "is_original": bool(self.is_original),
                }}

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
                return {{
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
                }}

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
    ''')

    trail_py = textwrap.dedent('''\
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
                self.qhead = len(self.entries)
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
    ''')

    clauses_py = textwrap.dedent('''\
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
    ''')

    watches_py = textwrap.dedent('''\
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
    ''')

    conflict_py = textwrap.dedent('''\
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

                # Compute asserting backtrack level and ensure learned[1] has max level in learned[1:]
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

                # Complete exact linear resolution chain by resolving away minimized & level-0 vars
                if enable_proof:
                    kept_vars = {lit_var(x) for x in learned}
                    to_resolve = list(minimized_vars) + list(level0_vars)
                    resolution_chain = self._complete_resolution_chain(
                        resolution_chain,
                        kept_vars,
                        to_resolve,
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
    ''')

    minimize_py = textwrap.dedent('''\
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
                        for pv in visited_path:
                            self._set_mark(pv, 2)
                        return False

                    # Abstract level filter: a literal at a decision level absent from
                    # the learned clause cannot possibly terminate inside the learned clause!
                    if (abstract_levels & _abstract_level_mask(dl)) == 0:
                        self._set_mark(v, 2)
                        for pv in visited_path:
                            self._set_mark(pv, 2)
                        return False

                    r_cid = trail.reason_of(v)
                    if r_cid is None:
                        self._set_mark(v, 2)
                        for pv in visited_path:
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
    ''')

    out = {
        "vericore/__init__.py": init_py,
        "vericore/types.py": types_py,
        "vericore/trail.py": trail_py,
        "vericore/clauses.py": clauses_py,
        "vericore/watches.py": watches_py,
        "vericore/conflict.py": conflict_py,
        "vericore/minimize.py": minimize_py,
    }
    out.update(_build_clean_vericore_part2(params))
    return out


def _build_clean_vericore_part2(params: dict[str, Any]) -> dict[str, str]:
    bv_sign_boundary = int(params["bv_sign_boundary"])

    heuristic_py = textwrap.dedent('''\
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
                """Increase `var_inc` geometrically so recent conflicts outweigh older ones."""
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

            def set_preferred_polarity(self, var: int, polarity: bool) -> None:
                self.user_polarity[var] = bool(polarity)

            def clear_preferred_polarity(self, var: int) -> None:
                self.user_polarity.pop(var, None)

            def choose_polarity(self, var: int, trail: Trail) -> bool:
                if var in self.user_polarity:
                    return self.user_polarity[var]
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
                """Hook invoked immediately after backtracking to level 0 on a restart.

                Updates restart bookkeeping without modifying forced level-0 trail assignments.
                """
                self.restart_hooks_called += 1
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
    ''')

    restarts_py = textwrap.dedent('''\
        """Luby restart sequence, LBD sliding EMA triggers, DB reduction, and step budgets."""

        from __future__ import annotations

        from vericore.types import (
            BudgetExceededError,
            DEFAULT_EMA_FAST_ALPHA,
            DEFAULT_EMA_SLOW_ALPHA,
            DEFAULT_LUBY_BASE,
            DEFAULT_REDUCE_BASE,
            SolverStats,
        )


        class LubySequence:
            """Exact Knuth/Luby reluctant-doubling restart multiplier sequence.

            Produces: 1, 1, 2, 1, 1, 2, 4, 1, 1, 2, 1, 1, 2, 4, 8, ...
            """

            def __init__(self, base: int = DEFAULT_LUBY_BASE) -> None:
                self.base: int = max(1, int(base))
                self._u: int = 1
                self._v: int = 1
                self.index: int = 0

            def next_multiplier(self) -> int:
                mult = self._v
                if (self._u & -self._u) == self._v:
                    self._u += 1
                    self._v = 1
                else:
                    self._v <<= 1
                self.index += 1
                return mult

            def next_limit(self) -> int:
                return self.base * self.next_multiplier()

            def reset(self) -> None:
                self._u = 1
                self._v = 1
                self.index = 0

            def preview(self, count: int) -> list[int]:
                saved_u, saved_v, saved_i = self._u, self._v, self.index
                vals = [self.next_limit() for _ in range(count)]
                self._u, self._v, self.index = saved_u, saved_v, saved_i
                return vals


        class SlidingEMA:
            """Exponential moving average with warm-start bias correction."""

            def __init__(self, alpha: float) -> None:
                self.alpha: float = float(alpha)
                self.value: float = 0.0
                self.count: int = 0

            def update(self, sample: float) -> float:
                self.count += 1
                if self.count == 1:
                    self.value = float(sample)
                else:
                    eff_alpha = max(self.alpha, 1.0 / self.count)
                    self.value += eff_alpha * (float(sample) - self.value)
                return self.value

            def reset(self) -> None:
                self.value = 0.0
                self.count = 0


        class RestartManager:
            """Coordinates Luby / LBD-EMA restarts and dynamic clause-DB reduction schedule."""

            def __init__(
                self,
                luby_base: int = DEFAULT_LUBY_BASE,
                reduce_base: int = DEFAULT_REDUCE_BASE,
                reduce_increment: int = 24,
                enable_restarts: bool = True,
                enable_ema_restarts: bool = False,
                ema_fast_alpha: float = DEFAULT_EMA_FAST_ALPHA,
                ema_slow_alpha: float = DEFAULT_EMA_SLOW_ALPHA,
                ema_margin: float = 1.25,
            ) -> None:
                self.enable_restarts: bool = bool(enable_restarts)
                self.enable_ema_restarts: bool = bool(enable_ema_restarts)
                self.ema_margin: float = float(ema_margin)
                self.luby = LubySequence(base=luby_base)
                self.fast_lbd = SlidingEMA(alpha=ema_fast_alpha)
                self.slow_lbd = SlidingEMA(alpha=ema_slow_alpha)

                self.conflicts_since_restart: int = 0
                self.next_restart_limit: int = self.luby.next_limit()
                self.reduce_threshold: int = max(8, int(reduce_base))
                self.reduce_increment: int = max(8, int(reduce_increment))
                self.conflicts_since_reduce: int = 0
                self.total_restarts: int = 0
                self.total_reductions: int = 0

            def record_conflict(self, lbd: int) -> None:
                self.conflicts_since_restart += 1
                self.conflicts_since_reduce += 1
                self.fast_lbd.update(float(lbd))
                self.slow_lbd.update(float(lbd))

            def should_restart(self) -> bool:
                if not self.enable_restarts:
                    return False
                if self.conflicts_since_restart >= self.next_restart_limit:
                    return True
                if (
                    self.enable_ema_restarts
                    and self.conflicts_since_restart >= 20
                    and self.slow_lbd.count >= 40
                    and self.fast_lbd.value > self.ema_margin * self.slow_lbd.value
                ):
                    return True
                return False

            def note_restart(self) -> int:
                """Advance restart schedule and return the new conflict limit."""
                self.conflicts_since_restart = 0
                self.total_restarts += 1
                self.next_restart_limit = self.luby.next_limit()
                return self.next_restart_limit

            def should_reduce_db(self, active_learnts: int) -> bool:
                """Return True when learnt database growth warrants a reduce_db() pass."""
                return (
                    active_learnts >= self.reduce_threshold
                    and self.conflicts_since_reduce >= max(16, self.reduce_increment)
                )

            def note_reduce_db(self) -> int:
                self.conflicts_since_reduce = 0
                self.total_reductions += 1
                self.reduce_threshold += self.reduce_increment
                return self.reduce_threshold

            def reset_for_solve(self) -> None:
                self.conflicts_since_restart = 0
                self.luby.reset()
                self.next_restart_limit = self.luby.next_limit()


        class BudgetTracker:
            """Enforces strict deterministic propagation, decision, and conflict budgets."""

            def __init__(
                self,
                stats: SolverStats,
                *,
                prop_budget: int | None = None,
                dec_budget: int | None = None,
                conflict_budget: int | None = None,
            ) -> None:
                self.stats = stats
                self.prop_start: int = stats.propagations
                self.dec_start: int = stats.decisions
                self.confl_start: int = stats.conflicts
                self.prop_budget: int | None = prop_budget
                self.dec_budget: int | None = dec_budget
                self.conflict_budget: int | None = conflict_budget

            def absolute_prop_limit(self) -> int | None:
                if self.prop_budget is None:
                    return None
                return self.prop_start + int(self.prop_budget)

            def check_decision(self) -> None:
                if self.dec_budget is None:
                    return
                used = self.stats.decisions - self.dec_start
                if used >= self.dec_budget:
                    raise BudgetExceededError("decision", self.dec_budget, used)

            def check_propagation(self) -> None:
                if self.prop_budget is None:
                    return
                used = self.stats.propagations - self.prop_start
                if used >= self.prop_budget:
                    raise BudgetExceededError("propagation", self.prop_budget, used)

            def check_conflict(self) -> None:
                if self.conflict_budget is None:
                    return
                used = self.stats.conflicts - self.confl_start
                if used >= self.conflict_budget:
                    raise BudgetExceededError("conflict", self.conflict_budget, used)

            def remaining(self) -> dict[str, int | None]:
                return {
                    "propagations": (
                        None
                        if self.prop_budget is None
                        else max(0, self.prop_budget - (self.stats.propagations - self.prop_start))
                    ),
                    "decisions": (
                        None
                        if self.dec_budget is None
                        else max(0, self.dec_budget - (self.stats.decisions - self.dec_start))
                    ),
                    "conflicts": (
                        None
                        if self.conflict_budget is None
                        else max(0, self.conflict_budget - (self.stats.conflicts - self.confl_start))
                    ),
                }
    ''')

    assumptions_py = textwrap.dedent('''\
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
                """Close the innermost scope and retract its activation literal cleanly."""
                if not self.frames:
                    raise IndexError("Cannot pop(): no active scope on stack")
                frame = self.frames.pop()
                act_lit = frame.activation_lit
                if act_lit in self._active_guard_lits:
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
                """Reset trail cleanly to decision level 0 before starting an incremental solve."""
                if self.trail.decision_level > 0:
                    self.trail.backtrack(
                        0,
                        save_phase=save_phase,
                        on_unassign=on_unassign,
                    )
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

                seen_vars: set[int] = {v_conf}
                for idx in range(trail.size() - 1, -1, -1):
                    q = trail.entries[idx]
                    qv = lit_var(q)
                    if qv not in seen_vars:
                        continue
                    dl = trail.level(qv)
                    if dl == 0:
                        continue
                    r_cid = trail.reason_of(qv)
                    if r_cid is None:
                        # Decision literal at assumption level -> assumption itself!
                        _emit(q)
                    else:
                        cl = arena.get(r_cid)
                        for lit in cl.lits:
                            rv = lit_var(lit)
                            if rv != qv and trail.level(rv) > 0:
                                seen_vars.add(rv)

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
                for lit in cl0.lits:
                    v = lit_var(lit)
                    if trail.level(v) > 0:
                        seen_vars.add(v)

                for idx in range(trail.size() - 1, -1, -1):
                    q = trail.entries[idx]
                    qv = lit_var(q)
                    if qv not in seen_vars:
                        continue
                    if trail.level(qv) == 0:
                        continue
                    r_cid = trail.reason_of(qv)
                    if r_cid is None:
                        _emit(q)
                    else:
                        cl = arena.get(r_cid)
                        for lit in cl.lits:
                            rv = lit_var(lit)
                            if rv != qv and trail.level(rv) > 0:
                                seen_vars.add(rv)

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
    ''')

    proof_trace_py = textwrap.dedent('''\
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
    ''')

    bv_encoder_py = textwrap.dedent(f'''\
        """Fixed-width Bit-Vector (BV) to CNF Tseitin encoder and model decoder."""

        from __future__ import annotations

        from dataclasses import dataclass
        from typing import Any

        from vericore.types import BVWidthError, BV_SIGN_BOUNDARY_WIDTH, lit_neg


        @dataclass(frozen=True)
        class BVVec:
            """Fixed-width little-endian bit-vector represented as CNF literals `[bit_0 .. bit_{{w-1}}]`."""

            bits: tuple[int, ...]
            name: str = ""

            @property
            def width(self) -> int:
                return len(self.bits)

            @property
            def lsb(self) -> int:
                return self.bits[0]

            @property
            def msb(self) -> int:
                return self.bits[-1]

            def __len__(self) -> int:
                return len(self.bits)


        class BVContext:
            """Tseitin CNF bit-blasting context bound to a VeriCoreSolver instance."""

            def __init__(self, solver: Any) -> None:
                self.solver = solver
                self._const_false: int = solver.new_var()
                self._const_true: int = lit_neg(self._const_false)
                solver.add_clause([lit_neg(self._const_false)])
                self._and_cache: dict[tuple[int, int], int] = {{}}
                self._xor_cache: dict[tuple[int, int], int] = {{}}
                self._named_vecs: dict[str, BVVec] = {{}}
                self.gate_count: int = 0

            @property
            def const_false(self) -> int:
                return self._const_false

            @property
            def const_true(self) -> int:
                return self._const_true

            def is_const_false(self, lit: int) -> bool:
                return lit == self._const_false

            def is_const_true(self, lit: int) -> bool:
                return lit == self._const_true

            def _check_width(self, width: int) -> None:
                if width < 1 or width > 64:
                    raise BVWidthError(f"Unsupported bit-vector width: {{width}}")

            def _check_same_width(self, a: BVVec, b: BVVec, op: str) -> int:
                if a.width != b.width:
                    raise BVWidthError(f"{{op}} width mismatch: {{a.width}} vs {{b.width}}")
                return a.width

            # --- Primitive Tseitin Gates with Constant Folding & Structural Hashing ---

            def gate_and(self, a: int, b: int) -> int:
                if a == self._const_false or b == self._const_false or a == lit_neg(b):
                    return self._const_false
                if a == self._const_true:
                    return b
                if b == self._const_true or a == b:
                    return a
                key = (a, b) if a <= b else (b, a)
                cached = self._and_cache.get(key)
                if cached is not None:
                    return cached
                out = self.solver.new_var()
                self.solver.add_clause([lit_neg(out), a])
                self.solver.add_clause([lit_neg(out), b])
                self.solver.add_clause([out, lit_neg(a), lit_neg(b)])
                self._and_cache[key] = out
                self.gate_count += 1
                return out

            def gate_or(self, a: int, b: int) -> int:
                return lit_neg(self.gate_and(lit_neg(a), lit_neg(b)))

            def gate_xor(self, a: int, b: int) -> int:
                if a == self._const_false:
                    return b
                if b == self._const_false:
                    return a
                if a == self._const_true:
                    return lit_neg(b)
                if b == self._const_true:
                    return lit_neg(a)
                if a == b:
                    return self._const_false
                if a == lit_neg(b):
                    return self._const_true
                key = (a, b) if a <= b else (b, a)
                cached = self._xor_cache.get(key)
                if cached is not None:
                    return cached
                out = self.solver.new_var()
                na, nb, no = lit_neg(a), lit_neg(b), lit_neg(out)
                self.solver.add_clause([no, a, b])
                self.solver.add_clause([no, na, nb])
                self.solver.add_clause([out, na, b])
                self.solver.add_clause([out, a, nb])
                self._xor_cache[key] = out
                self.gate_count += 1
                return out

            def gate_xnor(self, a: int, b: int) -> int:
                return lit_neg(self.gate_xor(a, b))

            def gate_ite(self, cond: int, then_lit: int, else_lit: int) -> int:
                if cond == self._const_true:
                    return then_lit
                if cond == self._const_false:
                    return else_lit
                if then_lit == else_lit:
                    return then_lit
                if then_lit == self._const_true and else_lit == self._const_false:
                    return cond
                if then_lit == self._const_false and else_lit == self._const_true:
                    return lit_neg(cond)
                out = self.solver.new_var()
                nc, no = lit_neg(cond), lit_neg(out)
                # out == (cond ? then_lit : else_lit)
                self.solver.add_clause([nc, lit_neg(then_lit), out])
                self.solver.add_clause([nc, then_lit, no])
                self.solver.add_clause([cond, lit_neg(else_lit), out])
                self.solver.add_clause([cond, else_lit, no])
                # Consensus clauses tighten propagation when then_lit == else_lit dynamically
                self.solver.add_clause([lit_neg(then_lit), lit_neg(else_lit), out])
                self.solver.add_clause([then_lit, else_lit, no])
                self.gate_count += 1
                return out

            def gate_or_many(self, lits: list[int]) -> int:
                acc = self._const_false
                for lit in lits:
                    acc = self.gate_or(acc, lit)
                return acc

            def gate_and_many(self, lits: list[int]) -> int:
                acc = self._const_true
                for lit in lits:
                    acc = self.gate_and(acc, lit)
                return acc

            def _full_adder(self, a: int, b: int, cin: int) -> tuple[int, int]:
                axb = self.gate_xor(a, b)
                s = self.gate_xor(axb, cin)
                c1 = self.gate_and(a, b)
                c2 = self.gate_and(axb, cin)
                cout = self.gate_or(c1, c2)
                return s, cout

            # --- Vector Constructors & Structural Operations ---

            def new_bv(self, width: int, name: str = "") -> BVVec:
                self._check_width(width)
                bits = tuple(self.solver.new_var() for _ in range(width))
                vec = BVVec(bits=bits, name=name)
                if name:
                    self._named_vecs[name] = vec
                return vec

            def const_bv(self, value: int, width: int) -> BVVec:
                self._check_width(width)
                mask = (1 << width) - 1
                v = int(value) & mask
                bits = tuple(
                    self._const_true if ((v >> i) & 1) else self._const_false
                    for i in range(width)
                )
                return BVVec(bits=bits, name=f"const_{{v}}_w{{width}}")

            def bv_not(self, a: BVVec) -> BVVec:
                return BVVec(bits=tuple(lit_neg(b) for b in a.bits))

            def bv_and(self, a: BVVec, b: BVVec) -> BVVec:
                w = self._check_same_width(a, b, "bv_and")
                return BVVec(bits=tuple(self.gate_and(a.bits[i], b.bits[i]) for i in range(w)))

            def bv_or(self, a: BVVec, b: BVVec) -> BVVec:
                w = self._check_same_width(a, b, "bv_or")
                return BVVec(bits=tuple(self.gate_or(a.bits[i], b.bits[i]) for i in range(w)))

            def bv_xor(self, a: BVVec, b: BVVec) -> BVVec:
                w = self._check_same_width(a, b, "bv_xor")
                return BVVec(bits=tuple(self.gate_xor(a.bits[i], b.bits[i]) for i in range(w)))

            def bv_ite(self, cond: int, a: BVVec, b: BVVec) -> BVVec:
                w = self._check_same_width(a, b, "bv_ite")
                return BVVec(bits=tuple(self.gate_ite(cond, a.bits[i], b.bits[i]) for i in range(w)))

            def bv_concat(self, hi: BVVec, lo: BVVec) -> BVVec:
                """Concatenate `hi` (MSB side) and `lo` (LSB side)."""
                self._check_width(hi.width + lo.width)
                return BVVec(bits=lo.bits + hi.bits)

            def bv_extract(self, a: BVVec, hi: int, lo: int) -> BVVec:
                """Extract inclusive bit slice `[lo .. hi]`."""
                if lo < 0 or hi >= a.width or lo > hi:
                    raise BVWidthError(f"Invalid slice [{{lo}}..{{hi}}] for width {{a.width}}")
                return BVVec(bits=a.bits[lo : hi + 1])

            def bv_zext(self, a: BVVec, extra: int) -> BVVec:
                if extra < 0:
                    raise BVWidthError("Zero extension cannot be negative")
                self._check_width(a.width + extra)
                return BVVec(bits=a.bits + (self._const_false,) * extra)

            def bv_sext(self, a: BVVec, extra: int) -> BVVec:
                if extra < 0:
                    raise BVWidthError("Sign extension cannot be negative")
                self._check_width(a.width + extra)
                return BVVec(bits=a.bits + (a.msb,) * extra)

            # --- Arithmetic (Two's-Complement Add, Sub, Neg, Mul) ---

            def _add_with_carry(self, a: BVVec, b: BVVec, cin: int) -> tuple[BVVec, int]:
                w = self._check_same_width(a, b, "bv_add")
                carry = cin
                out_bits: list[int] = []
                for i in range(w):
                    s, carry = self._full_adder(a.bits[i], b.bits[i], carry)
                    out_bits.append(s)
                return BVVec(bits=tuple(out_bits)), carry

            def bv_add(self, a: BVVec, b: BVVec) -> BVVec:
                res, _ = self._add_with_carry(a, b, self._const_false)
                return res

            def bv_sub(self, a: BVVec, b: BVVec) -> BVVec:
                inv_b = self.bv_not(b)
                res, _ = self._add_with_carry(a, inv_b, self._const_true)
                return res

            def bv_neg(self, a: BVVec) -> BVVec:
                return self.bv_sub(self.const_bv(0, a.width), a)

            def bv_mul(self, a: BVVec, b: BVVec) -> BVVec:
                """Truncated w-bit x w-bit -> w-bit partial-product multiplier."""
                w = self._check_same_width(a, b, "bv_mul")
                acc = self.const_bv(0, w)
                for j in range(w):
                    # Partial product shifted left by j bits (zero-padded below j)
                    pp_bits: list[int] = [self._const_false] * j
                    bj = b.bits[j]
                    for i in range(w - j):
                        pp_bits.append(self.gate_and(a.bits[i], bj))
                    acc = self.bv_add(acc, BVVec(bits=tuple(pp_bits)))
                return acc

            # --- Equality & Unsigned / Signed Comparators ---

            def bv_eq(self, a: BVVec, b: BVVec) -> int:
                w = self._check_same_width(a, b, "bv_eq")
                eq_bits = [self.gate_xnor(a.bits[i], b.bits[i]) for i in range(w)]
                return self.gate_and_many(eq_bits)

            def bv_ne(self, a: BVVec, b: BVVec) -> int:
                return lit_neg(self.bv_eq(a, b))

            def bv_ult(self, a: BVVec, b: BVVec) -> int:
                """Unsigned a < b: exact borrow-out of (a - b)."""
                inv_b = self.bv_not(b)
                _, cout = self._add_with_carry(a, inv_b, self._const_true)
                return lit_neg(cout)

            def bv_ule(self, a: BVVec, b: BVVec) -> int:
                return lit_neg(self.bv_ult(b, a))

            def bv_ugt(self, a: BVVec, b: BVVec) -> int:
                return self.bv_ult(b, a)

            def bv_uge(self, a: BVVec, b: BVVec) -> int:
                return lit_neg(self.bv_ult(a, b))

            def bv_slt(self, a: BVVec, b: BVVec) -> int:
                """Two's-complement signed less-than (a <_s b)."""
                w = self._check_same_width(a, b, "bv_slt")
                inv_b = self.bv_not(b)
                diff, _ = self._add_with_carry(a, inv_b, self._const_true)
                if w < BV_SIGN_BOUNDARY_WIDTH:
                    # Direct sign-comparison path for narrow vectors
                    signs_differ = self.gate_xor(a.msb, b.msb)
                    return self.gate_ite(signs_differ, a.msb, diff.msb)
                # Subtraction-sign with signed overflow correction:
                # overflow iff signs(a, b) differ and sign(diff) != sign(a)
                signs_differ = self.gate_xor(a.msb, b.msb)
                sign_changed = self.gate_xor(a.msb, diff.msb)
                overflow = self.gate_and(signs_differ, sign_changed)
                return self.gate_xor(diff.msb, overflow)

            def bv_sle(self, a: BVVec, b: BVVec) -> int:
                return lit_neg(self.bv_slt(b, a))

            def bv_sgt(self, a: BVVec, b: BVVec) -> int:
                return self.bv_slt(b, a)

            def bv_sge(self, a: BVVec, b: BVVec) -> int:
                return lit_neg(self.bv_slt(a, b))

            # --- Shifts & Rotates (Barrel Shifter with Exact Overshift Semantics) ---

            def _overshift_flag(self, shift: BVVec, width: int) -> int:
                """Return CNF literal that is TRUE iff unsigned(shift) >= width."""
                max_const = self.const_bv(width, shift.width)
                if width >= (1 << shift.width):
                    return self._const_false
                return self.bv_uge(shift, max_const)

            def bv_shl_const(self, a: BVVec, amount: int) -> BVVec:
                w = a.width
                if amount <= 0:
                    return a
                if amount >= w:
                    return self.const_bv(0, w)
                bits = (self._const_false,) * amount + a.bits[: w - amount]
                return BVVec(bits=bits)

            def bv_lshr_const(self, a: BVVec, amount: int) -> BVVec:
                w = a.width
                if amount <= 0:
                    return a
                if amount >= w:
                    return self.const_bv(0, w)
                bits = a.bits[amount:] + (self._const_false,) * amount
                return BVVec(bits=bits)

            def bv_ashr_const(self, a: BVVec, amount: int) -> BVVec:
                w = a.width
                if amount <= 0:
                    return a
                if amount >= w:
                    return BVVec(bits=(a.msb,) * w)
                bits = a.bits[amount:] + (a.msb,) * amount
                return BVVec(bits=bits)

            def bv_shl(self, a: BVVec, shift: BVVec) -> BVVec:
                """Dynamic logical left shift `a << shift` (0 when unsigned(shift) >= width)."""
                w = a.width
                stages = max(1, (w - 1).bit_length())
                cur = list(a.bits)
                for s_idx in range(min(stages, shift.width)):
                    step = 1 << s_idx
                    sel = shift.bits[s_idx]
                    nxt = []
                    for i in range(w):
                        shifted_bit = cur[i - step] if i >= step else self._const_false
                        nxt.append(self.gate_ite(sel, shifted_bit, cur[i]))
                    cur = nxt
                overshift = self._overshift_flag(shift, w)
                clamped = tuple(self.gate_ite(overshift, self._const_false, bit) for bit in cur)
                return BVVec(bits=clamped)

            def bv_lshr(self, a: BVVec, shift: BVVec) -> BVVec:
                """Dynamic logical right shift `a >>_u shift` (0 when unsigned(shift) >= width)."""
                w = a.width
                stages = max(1, (w - 1).bit_length())
                cur = list(a.bits)
                for s_idx in range(min(stages, shift.width)):
                    step = 1 << s_idx
                    sel = shift.bits[s_idx]
                    nxt = []
                    for i in range(w):
                        shifted_bit = cur[i + step] if i + step < w else self._const_false
                        nxt.append(self.gate_ite(sel, shifted_bit, cur[i]))
                    cur = nxt
                overshift = self._overshift_flag(shift, w)
                clamped = tuple(self.gate_ite(overshift, self._const_false, bit) for bit in cur)
                return BVVec(bits=clamped)

            def bv_ashr(self, a: BVVec, shift: BVVec) -> BVVec:
                """Dynamic arithmetic right shift `a >>_s shift` (sign-filled when shift >= width)."""
                w = a.width
                sign = a.msb
                stages = max(1, (w - 1).bit_length())
                cur = list(a.bits)
                for s_idx in range(min(stages, shift.width)):
                    step = 1 << s_idx
                    sel = shift.bits[s_idx]
                    nxt = []
                    for i in range(w):
                        shifted_bit = cur[i + step] if i + step < w else sign
                        nxt.append(self.gate_ite(sel, shifted_bit, cur[i]))
                    cur = nxt
                overshift = self._overshift_flag(shift, w)
                clamped = tuple(self.gate_ite(overshift, sign, bit) for bit in cur)
                return BVVec(bits=clamped)

            def bv_rol_const(self, a: BVVec, amount: int) -> BVVec:
                w = a.width
                r = amount % w
                if r == 0:
                    return a
                bits = a.bits[w - r :] + a.bits[: w - r]
                return BVVec(bits=bits)

            def bv_ror_const(self, a: BVVec, amount: int) -> BVVec:
                w = a.width
                r = amount % w
                if r == 0:
                    return a
                bits = a.bits[r:] + a.bits[:r]
                return BVVec(bits=bits)

            # --- Assertions & Model Decoding ---

            def assert_true(self, lit: int) -> None:
                self.solver.add_clause([lit])

            def assert_false(self, lit: int) -> None:
                self.solver.add_clause([lit_neg(lit)])

            def assert_eq(self, a: BVVec, b: BVVec) -> None:
                w = self._check_same_width(a, b, "assert_eq")
                for i in range(w):
                    ai, bi = a.bits[i], b.bits[i]
                    if ai == bi:
                        continue
                    self.solver.add_clause([lit_neg(ai), bi])
                    self.solver.add_clause([ai, lit_neg(bi)])

            def assert_ne(self, a: BVVec, b: BVVec) -> None:
                self.assert_true(self.bv_ne(a, b))

            def assert_const(self, a: BVVec, value: int) -> None:
                self.assert_eq(a, self.const_bv(value, a.width))

            def decode_unsigned(self, a: BVVec, model: dict[int, bool]) -> int:
                val = 0
                for i, lit in enumerate(a.bits):
                    v = lit if lit > 0 else -lit
                    b = bool(model.get(v, False))
                    if lit < 0:
                        b = not b
                    if b:
                        val |= 1 << i
                return val

            def decode_signed(self, a: BVVec, model: dict[int, bool]) -> int:
                u = self.decode_unsigned(a, model)
                sign_bit = 1 << (a.width - 1)
                if u & sign_bit:
                    return u - (1 << a.width)
                return u
    ''')

    solver_py = textwrap.dedent('''\
        """Top-level incremental CDCL SAT + Bit-Vector Verification Solver (`VeriCoreSolver`)."""

        from __future__ import annotations

        from typing import Iterable

        from vericore.assumptions import AssumptionManager, ScopeManager
        from vericore.bv_encoder import BVContext
        from vericore.clauses import ClauseArena, normalize_clause_lits
        from vericore.conflict import ConflictAnalyzer
        from vericore.heuristic import BranchHeuristic
        from vericore.minimize import ClauseMinimizer
        from vericore.proof_trace import ProofTrace, verify_resolution_proof
        from vericore.restarts import BudgetTracker, RestartManager
        from vericore.trail import Trail
        from vericore.types import (
            BudgetExceededError,
            FALSE_VAL,
            SolveResult,
            SolveStatus,
            SolverConfig,
            SolverStats,
            TRUE_VAL,
            UNASSIGNED,
            lit_var,
        )
        from vericore.watches import Propagator, WatchManager


        class VeriCoreSolver:
            """Full incremental CDCL SAT solver with push/pop, assumptions, UNSAT cores,
            linear-resolution proof certificates, and integrated Bit-Vector encoding.
            """

            def __init__(self, config: SolverConfig | None = None) -> None:
                self.config: SolverConfig = config.copy() if config is not None else SolverConfig()
                self.stats: SolverStats = SolverStats()
                self.trail: Trail = Trail(default_polarity=self.config.default_polarity)
                self.arena: ClauseArena = ClauseArena(
                    clause_decay=self.config.clause_decay,
                    glue_lbd_limit=self.config.glue_lbd_limit,
                )
                self.watches: WatchManager = WatchManager()
                self.propagator: Propagator = Propagator(
                    self.trail, self.arena, self.watches, self.stats
                )
                self.minimizer: ClauseMinimizer = ClauseMinimizer(self.trail, self.arena)
                self.analyzer: ConflictAnalyzer = ConflictAnalyzer(
                    self.trail, self.arena, self.minimizer
                )
                self.heuristic: BranchHeuristic = BranchHeuristic(
                    var_decay=self.config.var_decay,
                    default_polarity=self.config.default_polarity,
                    enable_phase_saving=self.config.enable_phase_saving,
                    random_var_freq=self.config.random_var_freq,
                    prng_seed=self.config.prng_seed,
                )
                self.restarts: RestartManager = RestartManager(
                    luby_base=self.config.luby_base,
                    reduce_base=self.config.reduce_base,
                    reduce_increment=self.config.reduce_increment,
                    enable_restarts=self.config.enable_restarts,
                    enable_ema_restarts=self.config.enable_ema_restarts,
                    ema_fast_alpha=self.config.ema_fast_alpha,
                    ema_slow_alpha=self.config.ema_slow_alpha,
                    ema_margin=self.config.ema_margin,
                )
                self.scopes: ScopeManager = ScopeManager()
                self.assumptions: AssumptionManager = AssumptionManager(self.trail, self.arena)
                self.proof: ProofTrace = ProofTrace()

                self.num_vars: int = 0
                self._ok: bool = True
                self._last_model: dict[int, bool] | None = None
                self._last_core: list[int] | None = None
                self._last_status: SolveStatus = SolveStatus.UNKNOWN
                self._bv_ctx: BVContext | None = None

            # --- Variable & Clause Construction ---

            def new_var(self) -> int:
                self.num_vars += 1
                v = self.num_vars
                self.trail.ensure_var(v)
                self.watches.ensure_var(v)
                self.heuristic.ensure_var(v)
                return v

            def new_vars(self, count: int) -> list[int]:
                return [self.new_var() for _ in range(int(count))]

            def _ensure_var(self, var: int) -> None:
                if var > self.num_vars:
                    for _ in range(var - self.num_vars):
                        self.new_var()

            def bv_context(self) -> BVContext:
                """Return a shared BVContext attached to this solver."""
                if self._bv_ctx is None:
                    self._bv_ctx = BVContext(self)
                return self._bv_ctx

            def _record_empty_level0_proof(self, confl_cid: int) -> None:
                if not self.config.enable_proof or self.proof.has_empty_clause():
                    return
                chain = self.analyzer.analyze_level0_conflict(confl_cid)
                empty_cl = self.arena.add_clause([], learnt=True, lbd=0)
                self.proof.record_derivation(empty_cl.cid, [], chain)
                self.stats.proof_steps += 1

            def _add_raw_clause(self, raw_lits: Iterable[int], *, apply_scope: bool = True) -> int | None:
                # Ensure trail is at decision level 0 before mutating clause DB
                if self.trail.decision_level > 0:
                    self.trail.backtrack(
                        0,
                        save_phase=self.config.enable_phase_saving,
                        on_unassign=self.heuristic.on_unassign,
                    )

                lits, is_taut = normalize_clause_lits(raw_lits)
                if is_taut:
                    return None
                if apply_scope and self.scopes.depth() > 0:
                    lits = self.scopes.guard_clause(lits)
                    lits, is_taut = normalize_clause_lits(lits)
                    if is_taut:
                        return None

                for lit in lits:
                    self._ensure_var(lit_var(lit))

                cl = self.arena.add_clause(lits, learnt=False)
                if self.config.enable_proof:
                    self.proof.record_original(cl.cid, cl.lits)

                if not self._ok:
                    return cl.cid

                if len(cl.lits) == 0:
                    self._ok = False
                    if self.config.enable_proof:
                        self.proof.empty_clause_id = cl.cid
                    return cl.cid

                if len(cl.lits) == 1:
                    u = cl.lits[0]
                    val = self.trail.lit_value(u)
                    if val == FALSE_VAL:
                        self._ok = False
                        self._record_empty_level0_proof(cl.cid)
                        return cl.cid
                    if val == UNASSIGNED:
                        self.trail.enqueue(u, reason_cid=cl.cid)
                        confl = self.propagator.propagate()
                        if confl is not None and confl != -1:
                            self._ok = False
                            self._record_empty_level0_proof(confl)
                    return cl.cid

                # Non-unit clause: position two non-false literals at lits[0], lits[1]
                non_false: list[int] = []
                sat_idx: int | None = None
                for idx, lit in enumerate(cl.lits):
                    lv = self.trail.lit_value(lit)
                    if lv == TRUE_VAL and sat_idx is None:
                        sat_idx = idx
                    if lv != FALSE_VAL:
                        non_false.append(idx)

                if sat_idx is not None:
                    if sat_idx != 0:
                        cl.lits[0], cl.lits[sat_idx] = cl.lits[sat_idx], cl.lits[0]
                    self.watches.attach_clause(cl)
                    return cl.cid

                if len(non_false) == 0:
                    self._ok = False
                    self._record_empty_level0_proof(cl.cid)
                    return cl.cid

                if len(non_false) == 1:
                    u_idx = non_false[0]
                    if u_idx != 0:
                        cl.lits[0], cl.lits[u_idx] = cl.lits[u_idx], cl.lits[0]
                    self.watches.attach_clause(cl)
                    self.trail.enqueue(cl.lits[0], reason_cid=cl.cid)
                    confl = self.propagator.propagate()
                    if confl is not None and confl != -1:
                        self._ok = False
                        self._record_empty_level0_proof(confl)
                    return cl.cid

                # At least two non-false literals: move them to watch slots 0 and 1
                i0, i1 = non_false[0], non_false[1]
                if i0 != 0:
                    cl.lits[0], cl.lits[i0] = cl.lits[i0], cl.lits[0]
                    if i1 == 0:
                        i1 = i0
                if i1 != 1:
                    cl.lits[1], cl.lits[i1] = cl.lits[i1], cl.lits[1]
                self.watches.attach_clause(cl)
                return cl.cid

            def add_clause(self, lits: Iterable[int]) -> int | None:
                return self._add_raw_clause(lits, apply_scope=True)

            def add_clauses(self, clauses: Iterable[Iterable[int]]) -> None:
                for cl in clauses:
                    self.add_clause(cl)

            # --- Incremental Scoping (push / pop) ---

            def push(self) -> int:
                if self.trail.decision_level > 0:
                    self.trail.backtrack(
                        0,
                        save_phase=self.config.enable_phase_saving,
                        on_unassign=self.heuristic.on_unassign,
                    )

                def _alloc_scope_var() -> int:
                    v = self.new_var()
                    self.heuristic.disable_decision(v)
                    return v

                frame = self.scopes.push(
                    _alloc_scope_var,
                    clauses_before=self.arena.total_added,
                    vars_before=self.num_vars,
                )
                self.stats.scope_pushes += 1
                return frame.depth

            def pop(self) -> int:
                if self.trail.decision_level > 0:
                    self.trail.backtrack(
                        0,
                        save_phase=self.config.enable_phase_saving,
                        on_unassign=self.heuristic.on_unassign,
                    )
                frame = self.scopes.pop()
                self.stats.scope_pops += 1
                # Permanently deactivate the popped scope's activation literal at level 0
                if frame.activation_lit not in self.scopes.active_literals():
                    self._add_raw_clause([-frame.activation_lit], apply_scope=False)
                return self.scopes.depth()

            def scope_depth(self) -> int:
                return self.scopes.depth()

            # --- Main CDCL Search Loop ---

            def solve(
                self,
                assumptions: list[int] | None = None,
                *,
                prop_budget: int | None = None,
                dec_budget: int | None = None,
                conflict_budget: int | None = None,
            ) -> SolveResult:
                self.stats.solve_calls += 1
                if assumptions:
                    self.stats.assumption_calls += 1

                eff_prop_budget = prop_budget if prop_budget is not None else self.config.prop_budget
                eff_dec_budget = dec_budget if dec_budget is not None else self.config.dec_budget
                eff_confl_budget = conflict_budget if conflict_budget is not None else self.config.conflict_budget

                user_assump, direct_contra = self.assumptions.normalize_assumptions(assumptions)
                for lit in user_assump:
                    self._ensure_var(lit_var(lit))

                scope_lits = self.scopes.active_literals()
                eff_assumptions = scope_lits + user_assump

                # Prepare incremental state & reset restart cadence
                self.assumptions.prepare_solve(
                    eff_assumptions,
                    save_phase=self.config.enable_phase_saving,
                    on_unassign=self.heuristic.on_unassign,
                )
                self.restarts.reset_for_solve()
                self._last_model = None
                self._last_core = None

                if not self._ok:
                    self._last_status = SolveStatus.UNSAT
                    self._last_core = []
                    return SolveResult(
                        status=SolveStatus.UNSAT,
                        unsat_core=[],
                        stats=self.stats.copy(),
                    )

                if direct_contra is not None:
                    self._last_status = SolveStatus.UNSAT
                    self._last_core = list(direct_contra)
                    return SolveResult(
                        status=SolveStatus.UNSAT,
                        unsat_core=list(direct_contra),
                        stats=self.stats.copy(),
                    )

                budget = BudgetTracker(
                    self.stats,
                    prop_budget=eff_prop_budget,
                    dec_budget=eff_dec_budget,
                    conflict_budget=eff_confl_budget,
                )
                abs_prop_lim = budget.absolute_prop_limit()

                # Re-seed VSIDS heap with any unassigned decision variables
                for v in range(1, self.num_vars + 1):
                    if v not in self.heuristic.decision_disabled and self.trail.values[v] == UNASSIGNED:
                        self.heuristic.vsids.insert(v)

                try:
                    return self._search_loop(
                        eff_assumptions,
                        user_assump,
                        budget,
                        abs_prop_lim,
                    )
                except BudgetExceededError as exc:
                    self._last_status = SolveStatus.UNKNOWN
                    self.stats.activity_rescales = self.heuristic.vsids.rescale_count
                    return SolveResult(
                        status=SolveStatus.UNKNOWN,
                        stats=self.stats.copy(),
                        budget_exceeded=exc.kind,
                    )

            def _search_loop(
                self,
                eff_assumptions: list[int],
                user_assump: list[int],
                budget: BudgetTracker,
                abs_prop_lim: int | None,
            ) -> SolveResult:
                trail = self.trail
                arena = self.arena
                watches = self.watches
                heuristic = self.heuristic
                restarts = self.restarts
                n_assump = len(eff_assumptions)
                can_log_proof = self.config.enable_proof and (n_assump == 0)

                while True:
                    confl = self.propagator.propagate(prop_budget=abs_prop_lim)
                    if confl == -1:
                        budget.check_propagation()
                        raise BudgetExceededError("propagation", budget.prop_budget or 0, self.stats.propagations)

                    if confl is not None:
                        self.stats.conflicts += 1
                        budget.check_conflict()
                        cur_dl = trail.decision_level

                        if cur_dl == 0:
                            self._ok = False
                            if can_log_proof:
                                self._record_empty_level0_proof(confl)
                            self._last_status = SolveStatus.UNSAT
                            self._last_core = []
                            self.stats.activity_rescales = heuristic.vsids.rescale_count
                            return SolveResult(
                                status=SolveStatus.UNSAT,
                                unsat_core=[],
                                stats=self.stats.copy(),
                            )

                        if cur_dl <= n_assump:
                            core = self.assumptions.extract_unsat_core_from_clause(
                                confl, user_assump, self.scopes
                            )
                            self._last_status = SolveStatus.UNSAT
                            self._last_core = core
                            self.stats.activity_rescales = heuristic.vsids.rescale_count
                            return SolveResult(
                                status=SolveStatus.UNSAT,
                                unsat_core=core,
                                stats=self.stats.copy(),
                            )

                        # 1-UIP conflict analysis
                        info = self.analyzer.analyze(
                            confl,
                            enable_minimization=self.config.enable_minimization,
                            enable_proof=can_log_proof,
                            on_bump_var=heuristic.bump_var,
                        )
                        self.stats.minimized_lits += info.minimized_count

                        # Backtrack to asserting level
                        trail.backtrack(
                            info.backtrack_level,
                            save_phase=self.config.enable_phase_saving,
                            on_unassign=heuristic.on_unassign,
                        )

                        # Add learned clause & enqueue asserting 1-UIP literal
                        learned_cl = arena.add_clause(
                            info.learned_lits,
                            learnt=True,
                            lbd=info.lbd,
                        )
                        self.stats.learnts_added += 1
                        if can_log_proof:
                            self.proof.record_derivation(
                                learned_cl.cid,
                                learned_cl.lits,
                                info.resolution_chain,
                            )
                            self.stats.proof_steps += 1

                        if len(learned_cl.lits) >= 2:
                            watches.attach_clause(learned_cl)
                        trail.enqueue(learned_cl.lits[0], reason_cid=learned_cl.cid)

                        heuristic.decay()
                        arena.decay_activity()
                        restarts.record_conflict(info.lbd)
                    else:
                        # Propagation reached fixpoint without conflict!
                        heuristic.phases.capture_target_phases(trail)

                        # Clause DB reduction mid-search (while trail may hold learnt reasons)
                        if restarts.should_reduce_db(arena.active_learnt_count()):
                            removed = arena.reduce_db(
                                trail,
                                on_delete=watches.detach_clause,
                            )
                            self.stats.learnts_deleted += removed
                            self.stats.db_reductions += 1
                            restarts.note_reduce_db()

                        # Restart check
                        if trail.decision_level > n_assump and restarts.should_restart():
                            trail.backtrack(
                                0,
                                save_phase=self.config.enable_phase_saving,
                                on_unassign=heuristic.on_unassign,
                            )
                            heuristic.on_restart(trail)
                            restarts.note_restart()
                            self.stats.restarts += 1

                        # Enforce active scope + user assumptions at levels 1..n_assump
                        assump_conflict = False
                        while trail.decision_level < n_assump:
                            alit = eff_assumptions[trail.decision_level]
                            aval = trail.lit_value(alit)
                            if aval == TRUE_VAL:
                                trail.new_decision_level()
                            elif aval == FALSE_VAL:
                                core = self.assumptions.extract_unsat_core_from_lit(
                                    alit, user_assump, self.scopes
                                )
                                self._last_status = SolveStatus.UNSAT
                                self._last_core = core
                                self.stats.activity_rescales = heuristic.vsids.rescale_count
                                assump_conflict = True
                                return SolveResult(
                                    status=SolveStatus.UNSAT,
                                    unsat_core=core,
                                    stats=self.stats.copy(),
                                )
                            else:
                                trail.new_decision_level()
                                trail.enqueue(alit, reason_cid=None)
                                break

                        if assump_conflict:
                            continue
                        if trail.has_pending():
                            continue

                        # Choose next branching decision literal
                        next_lit = heuristic.pick_branch_lit(trail)
                        if next_lit is None:
                            # All decision variables assigned -> SAT!
                            model = trail.snapshot_model(max_var=self.num_vars)
                            self._last_model = model
                            self._last_status = SolveStatus.SAT
                            self.stats.activity_rescales = heuristic.vsids.rescale_count
                            return SolveResult(
                                status=SolveStatus.SAT,
                                model=model,
                                stats=self.stats.copy(),
                            )

                        budget.check_decision()
                        self.stats.decisions += 1
                        trail.new_decision_level()
                        trail.enqueue(next_lit, reason_cid=None)

            # --- Result Accessors, DIMACS Codec & Verification Helpers ---

            def get_model(self) -> dict[int, bool] | None:
                return dict(self._last_model) if self._last_model is not None else None

            def get_unsat_core(self) -> list[int] | None:
                return list(self._last_core) if self._last_core is not None else None

            def get_proof(self, *, trim: bool = False) -> ProofTrace:
                return self.proof.trim_to_core() if trim else self.proof

            def verify_proof(self) -> tuple[bool, str]:
                origs = [cl.lits for cl in self.arena.iter_original_clauses()]
                return verify_resolution_proof(self.proof, original_clauses=origs)

            def get_stats(self) -> SolverStats:
                self.stats.activity_rescales = self.heuristic.vsids.rescale_count
                return self.stats.copy()

            def check_model(self, model: dict[int, bool] | None = None) -> tuple[bool, int | None]:
                m = self._last_model if model is None else model
                if m is None:
                    return False, None
                return self.arena.check_model(m)

            @classmethod
            def from_dimacs(
                cls,
                dimacs_text: str,
                config: SolverConfig | None = None,
            ) -> VeriCoreSolver:
                """Parse a DIMACS CNF string into a freshly initialized VeriCoreSolver."""
                solver = cls(config=config)
                cur_clause: list[int] = []
                for raw_line in dimacs_text.splitlines():
                    line = raw_line.strip()
                    if not line or line.startswith("c") or line.startswith("%"):
                        continue
                    if line.startswith("p"):
                        parts = line.split()
                        if len(parts) >= 3 and parts[1] == "cnf":
                            n_vars = int(parts[2])
                            solver._ensure_var(n_vars)
                        continue
                    for tok in line.split():
                        iv = int(tok)
                        if iv == 0:
                            solver.add_clause(cur_clause)
                            cur_clause = []
                        else:
                            cur_clause.append(iv)
                if cur_clause:
                    solver.add_clause(cur_clause)
                return solver

            def to_dimacs(self) -> str:
                """Serialize active original clauses to standard DIMACS CNF format."""
                origs = self.arena.iter_original_clauses()
                lines = [f"p cnf {self.num_vars} {len(origs)}"]
                for cl in origs:
                    lines.append(" ".join(str(x) for x in cl.lits) + " 0")
                return "\\n".join(lines) + "\\n"
    ''')

    return {
        "vericore/heuristic.py": heuristic_py,
        "vericore/restarts.py": restarts_py,
        "vericore/assumptions.py": assumptions_py,
        "vericore/proof_trace.py": proof_trace_py,
        "vericore/bv_encoder.py": bv_encoder_py,
        "vericore/solver.py": solver_py,
    }


# ============================================================================
# 12 SURGICAL INTERACTING SILENT BUG MUTATIONS (ZERO SPOILER COMMENTS!)
# ============================================================================

def _strip_outer8(block: str) -> str:
    return "\n".join(
        ln[8:] if ln.startswith("        ") else ln
        for ln in block.splitlines()
    )


def _replace_exact(src: str, old: str, new: str, label: str) -> str:
    old_d = _strip_outer8(old) if src.count(old) == 0 else old
    new_d = _strip_outer8(new) if old_d is not old else new
    count = src.count(old_d)
    if count != 1:
        raise AssertionError(f"Mutation {label} expected 1 occurrence, found {count}")
    return src.replace(old_d, new_d, 1)


def _apply_bug_mutations(
    clean_files: dict[str, str],
    bug_ids: tuple[str, ...] | list[str] | set[str],
    params: dict[str, Any],
) -> dict[str, str]:
    """Apply selected surgical bug mutations to a copy of the clean vericore files."""
    _ = params
    files = dict(clean_files)
    active = set(bug_ids)

    # Bug 1 (watches.py): swap-with-last removal during watch relocation still advances cursor i,
    # skipping inspection of the watcher swapped in from the end of long_watches[f_idx].
    if "B01_watches" in active:
        files["vericore/watches.py"] = _replace_exact(
            files["vericore/watches.py"],
            """                        if replaced:
                            continue""",
            """                        if replaced:
                            i += 1
                            continue""",
            "B01_watches",
        )

    # Bug 2 (conflict.py): learned unit clause fails to jump to level 0 (jumps to cur_dl - 1),
    # and max-level scan in learned[1:] stops one element early (missing learned[-1]).
    if "B02_conflict" in active:
        files["vericore/conflict.py"] = _replace_exact(
            files["vericore/conflict.py"],
            """                # Compute asserting backtrack level and ensure learned[1] has max level in learned[1:]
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
                    bt_level = max_dl""",
            """                # Compute asserting backtrack level and place second-highest watch at learned[1]
                if len(learned) == 1:
                    bt_level = max(0, cur_dl - 1)
                else:
                    max_idx = 1
                    max_dl = trail.lit_level(learned[1])
                    for idx in range(2, len(learned) - 1):
                        dl_i = trail.lit_level(learned[idx])
                        if dl_i > max_dl:
                            max_dl = dl_i
                            max_idx = idx
                    if max_idx != 1:
                        learned[1], learned[max_idx] = learned[max_idx], learned[1]
                    bt_level = max_dl""",
            "B02_conflict",
        )

    # Bug 3 (minimize.py): skips literals whose decision level misses abstract_levels bitmask
    # instead of rejecting redundancy (causes unsound literal deletion on deep conflicts).
    if "B03_minimize" in active:
        files["vericore/minimize.py"] = _replace_exact(
            files["vericore/minimize.py"],
            """                    # Abstract level filter: a literal at a decision level absent from
                    # the learned clause cannot possibly terminate inside the learned clause!
                    if (abstract_levels & _abstract_level_mask(dl)) == 0:
                        self._set_mark(v, 2)
                        for pv in visited_path:
                            self._set_mark(pv, 2)
                        return False""",
            """                    if (abstract_levels & _abstract_level_mask(dl)) == 0:
                        continue""",
            "B03_minimize",
        )

    # Bug 4 (assumptions.py): incremental prepare_solve skips unwinding when new assumptions
    # are empty and clears trail values/levels without clearing stale trail.reason pointers.
    if "B04_assumptions" in active:
        files["vericore/assumptions.py"] = _replace_exact(
            files["vericore/assumptions.py"],
            """            def prepare_solve(
                self,
                new_eff_assumptions: list[int],
                *,
                save_phase: bool = True,
                on_unassign: Callable[[int], None] | None = None,
            ) -> None:
                \"\"\"Reset trail cleanly to decision level 0 before starting an incremental solve.\"\"\"
                if self.trail.decision_level > 0:
                    self.trail.backtrack(
                        0,
                        save_phase=save_phase,
                        on_unassign=on_unassign,
                    )
                self.last_assumptions = list(new_eff_assumptions)
                self.last_core = []""",
            """            def prepare_solve(
                self,
                new_eff_assumptions: list[int],
                *,
                save_phase: bool = True,
                on_unassign: Callable[[int], None] | None = None,
            ) -> None:
                \"\"\"Prepare incremental solver state before solving with `new_eff_assumptions`.\"\"\"
                if self.trail.decision_level > 0 and new_eff_assumptions:
                    cut = self.trail.trail_lim[0]
                    for idx in range(len(self.trail.entries) - 1, cut - 1, -1):
                        lit = self.trail.entries[idx]
                        v = lit if lit > 0 else -lit
                        if save_phase:
                            self.trail.saved_phase[v] = (self.trail.values[v] == 1)
                        self.trail.values[v] = UNASSIGNED
                        self.trail.levels[v] = -1
                        self.trail.trail_pos[v] = -1
                        if on_unassign is not None:
                            on_unassign(v)
                    del self.trail.entries[cut:]
                    self.trail.trail_lim.clear()
                    self.trail.qhead = len(self.trail.entries)
                self.last_assumptions = list(new_eff_assumptions)
                self.last_core = []""",
            "B04_assumptions",
        )

    # Bug 5 (assumptions.py): UNSAT core extraction inspects only the direct 1-hop reason clause
    # instead of walking transitively backwards to root assumption decisions.
    if "B05_unsat_core" in active:
        files["vericore/assumptions.py"] = _replace_exact(
            files["vericore/assumptions.py"],
            """                seen_vars: set[int] = {v_conf}
                for idx in range(trail.size() - 1, -1, -1):
                    q = trail.entries[idx]
                    qv = lit_var(q)
                    if qv not in seen_vars:
                        continue
                    dl = trail.level(qv)
                    if dl == 0:
                        continue
                    r_cid = trail.reason_of(qv)
                    if r_cid is None:
                        # Decision literal at assumption level -> assumption itself!
                        _emit(q)
                    else:
                        cl = arena.get(r_cid)
                        for lit in cl.lits:
                            rv = lit_var(lit)
                            if rv != qv and trail.level(rv) > 0:
                                seen_vars.add(rv)""",
            """                r_cid = trail.reason_of(v_conf)
                if r_cid is not None:
                    cl = arena.get(r_cid)
                    for lit in cl.lits:
                        rv = lit_var(lit)
                        if rv == v_conf or trail.level(rv) == 0:
                            continue
                        cand = lit_neg(lit)
                        if not scope_mgr.is_scope_var(rv) and cand not in core_seen:
                            core_seen.add(cand)
                            core.append(cand)""",
            "B05_unsat_core_lit",
        )
        files["vericore/assumptions.py"] = _replace_exact(
            files["vericore/assumptions.py"],
            """                for idx in range(trail.size() - 1, -1, -1):
                    q = trail.entries[idx]
                    qv = lit_var(q)
                    if qv not in seen_vars:
                        continue
                    if trail.level(qv) == 0:
                        continue
                    r_cid = trail.reason_of(qv)
                    if r_cid is None:
                        _emit(q)
                    else:
                        cl = arena.get(r_cid)
                        for lit in cl.lits:
                            rv = lit_var(lit)
                            if rv != qv and trail.level(rv) > 0:
                                seen_vars.add(rv)""",
            """                for lit in cl0.lits:
                    rv = lit_var(lit)
                    if trail.level(rv) == 0 or scope_mgr.is_scope_var(rv):
                        continue
                    cand = lit_neg(lit)
                    if cand not in core_seen:
                        core_seen.add(cand)
                        core.append(cand)""",
            "B05_unsat_core_clause",
        )

    # Bug 6 (heuristic.py): PhaseController.on_restart overwrites level-0 unit-propagated
    # variable polarities on the trail with saved_phase after a restart fires.
    if "B06_phase_restart" in active:
        files["vericore/heuristic.py"] = _replace_exact(
            files["vericore/heuristic.py"],
            """            def on_restart(self, trail: Trail) -> None:
                \"\"\"Hook invoked immediately after backtracking to level 0 on a restart.

                Updates restart bookkeeping without modifying forced level-0 trail assignments.
                \"\"\"
                self.restart_hooks_called += 1
                if self.restart_hooks_called % 8 == 0:
                    self.best_trail_size = max(trail.size(), self.best_trail_size // 2)""",
            """            def on_restart(self, trail: Trail) -> None:
                \"\"\"Hook invoked immediately after backtracking to level 0 on a restart.\"\"\"
                self.restart_hooks_called += 1
                if self.enable_phase_saving:
                    for v in trail.level0_propagated_vars():
                        saved = trail.get_saved_phase(v)
                        trail.values[v] = 1 if saved else -1
                if self.restart_hooks_called % 8 == 0:
                    self.best_trail_size = max(trail.size(), self.best_trail_size // 2)""",
            "B06_phase_restart",
        )

    # Bug 7 (clauses.py): ClauseArena.is_locked checks cl.lits[1] instead of cl.lits[0],
    # allowing reduce_db to delete currently locked learnt reason clauses still on the trail.
    if "B07_reduce_db" in active:
        files["vericore/clauses.py"] = _replace_exact(
            files["vericore/clauses.py"],
            """                lit0 = cl.lits[0]
                v0 = lit_var(lit0)
                return trail.lit_value(lit0) == TRUE_VAL and trail.reason_of(v0) == cid""",
            """                if len(cl.lits) < 2:
                    return False
                lit1 = cl.lits[1]
                v1 = lit_var(lit1)
                return trail.lit_value(lit1) == TRUE_VAL and trail.reason_of(v1) == cid""",
            "B07_reduce_db",
        )

    # Bug 8 (bv_encoder.py): bv_slt on boundary widths w >= 6 returns raw subtraction MSB
    # without XORing the two's-complement signed overflow flag.
    if "B08_bv_signed" in active:
        files["vericore/bv_encoder.py"] = _replace_exact(
            files["vericore/bv_encoder.py"],
            """                # Subtraction-sign with signed overflow correction:
                # overflow iff signs(a, b) differ and sign(diff) != sign(a)
                signs_differ = self.gate_xor(a.msb, b.msb)
                sign_changed = self.gate_xor(a.msb, diff.msb)
                overflow = self.gate_and(signs_differ, sign_changed)
                return self.gate_xor(diff.msb, overflow)""",
            """                return diff.msb""",
            "B08_bv_signed",
        )

    # Bug 9 (bv_encoder.py): dynamic barrel shifters (bv_shl, bv_lshr, bv_ashr) drop the
    # overshift (shift >= width) zero-padding / sign-fill clamping constraint.
    if "B09_bv_shift" in active:
        files["vericore/bv_encoder.py"] = _replace_exact(
            files["vericore/bv_encoder.py"],
            """                overshift = self._overshift_flag(shift, w)
                clamped = tuple(self.gate_ite(overshift, self._const_false, bit) for bit in cur)
                return BVVec(bits=clamped)

            def bv_lshr(self, a: BVVec, shift: BVVec) -> BVVec:
                \"\"\"Dynamic logical right shift `a >>_u shift` (0 when unsigned(shift) >= width).\"\"\"
                w = a.width
                stages = max(1, (w - 1).bit_length())
                cur = list(a.bits)
                for s_idx in range(min(stages, shift.width)):
                    step = 1 << s_idx
                    sel = shift.bits[s_idx]
                    nxt = []
                    for i in range(w):
                        shifted_bit = cur[i + step] if i + step < w else self._const_false
                        nxt.append(self.gate_ite(sel, shifted_bit, cur[i]))
                    cur = nxt
                overshift = self._overshift_flag(shift, w)
                clamped = tuple(self.gate_ite(overshift, self._const_false, bit) for bit in cur)
                return BVVec(bits=clamped)

            def bv_ashr(self, a: BVVec, shift: BVVec) -> BVVec:
                \"\"\"Dynamic arithmetic right shift `a >>_s shift` (sign-filled when shift >= width).\"\"\"
                w = a.width
                sign = a.msb
                stages = max(1, (w - 1).bit_length())
                cur = list(a.bits)
                for s_idx in range(min(stages, shift.width)):
                    step = 1 << s_idx
                    sel = shift.bits[s_idx]
                    nxt = []
                    for i in range(w):
                        shifted_bit = cur[i + step] if i + step < w else sign
                        nxt.append(self.gate_ite(sel, shifted_bit, cur[i]))
                    cur = nxt
                overshift = self._overshift_flag(shift, w)
                clamped = tuple(self.gate_ite(overshift, sign, bit) for bit in cur)
                return BVVec(bits=clamped)""",
            """                return BVVec(bits=tuple(cur))

            def bv_lshr(self, a: BVVec, shift: BVVec) -> BVVec:
                \"\"\"Dynamic logical right shift `a >>_u shift` (0 when unsigned(shift) >= width).\"\"\"
                w = a.width
                stages = max(1, (w - 1).bit_length())
                cur = list(a.bits)
                for s_idx in range(min(stages, shift.width)):
                    step = 1 << s_idx
                    sel = shift.bits[s_idx]
                    nxt = []
                    for i in range(w):
                        shifted_bit = cur[i + step] if i + step < w else self._const_false
                        nxt.append(self.gate_ite(sel, shifted_bit, cur[i]))
                    cur = nxt
                return BVVec(bits=tuple(cur))

            def bv_ashr(self, a: BVVec, shift: BVVec) -> BVVec:
                \"\"\"Dynamic arithmetic right shift `a >>_s shift` (sign-filled when shift >= width).\"\"\"
                w = a.width
                sign = a.msb
                stages = max(1, (w - 1).bit_length())
                cur = list(a.bits)
                for s_idx in range(min(stages, shift.width)):
                    step = 1 << s_idx
                    sel = shift.bits[s_idx]
                    nxt = []
                    for i in range(w):
                        shifted_bit = cur[i + step] if i + step < w else sign
                        nxt.append(self.gate_ite(sel, shifted_bit, cur[i]))
                    cur = nxt
                return BVVec(bits=tuple(cur))""",
            "B09_bv_shift",
        )

    # Bug 10 (assumptions.py): ScopeManager.pop only clears _active_guard_lits when the
    # outer scope stack becomes completely empty, leaking inner scope activation literals on nested pop().
    if "B10_push_pop" in active:
        files["vericore/assumptions.py"] = _replace_exact(
            files["vericore/assumptions.py"],
            """            def pop(self) -> ScopeFrame:
                \"\"\"Close the innermost scope and retract its activation literal cleanly.\"\"\"
                if not self.frames:
                    raise IndexError("Cannot pop(): no active scope on stack")
                frame = self.frames.pop()
                act_lit = frame.activation_lit
                if act_lit in self._active_guard_lits:
                    self._active_guard_lits.remove(act_lit)
                self.retracted_lits.append(lit_neg(act_lit))
                return frame""",
            """            def pop(self) -> ScopeFrame:
                \"\"\"Close the innermost scope and retract its activation literal.\"\"\"
                if not self.frames:
                    raise IndexError("Cannot pop(): no active scope on stack")
                frame = self.frames.pop()
                act_lit = frame.activation_lit
                if not self.frames:
                    self._active_guard_lits.clear()
                    self.retracted_lits.append(lit_neg(act_lit))
                return frame""",
            "B10_push_pop",
        )

    # Bug 11 (conflict.py): Proof trace resolution-chain emitter omits chained antecedents
    # for level-0 resolved and recursively minimized literals during 1-UIP derivation.
    if "B11_proof_cert" in active:
        files["vericore/conflict.py"] = _replace_exact(
            files["vericore/conflict.py"],
            """                # Complete exact linear resolution chain by resolving away minimized & level-0 vars
                if enable_proof:
                    kept_vars = {lit_var(x) for x in learned}
                    to_resolve = list(minimized_vars) + list(level0_vars)
                    resolution_chain = self._complete_resolution_chain(
                        resolution_chain,
                        kept_vars,
                        to_resolve,
                    )""",
            """                if enable_proof and not resolution_chain:
                    resolution_chain = [conflict_cid]""",
            "B11_proof_cert",
        )

    # Bug 12 (heuristic.py + restarts.py): VSIDS var_inc decays and triggers premature rescaling
    # stalling activities to 0.0, and LubySequence explodes by 4x without resetting.
    if "B12_budget_perf" in active:
        files["vericore/heuristic.py"] = _replace_exact(
            files["vericore/heuristic.py"],
            """            def decay(self) -> None:
                \"\"\"Increase `var_inc` geometrically so recent conflicts outweigh older ones.\"\"\"
                self.var_inc /= self.var_decay
                if self.var_inc > 1e100:
                    self.rescale_activities()""",
            """            def decay(self) -> None:
                \"\"\"Update variable activity increment after a conflict.\"\"\"
                self.var_inc *= self.var_decay
                if self.var_inc < 0.15:
                    self.rescale_activities()""",
            "B12_vsids",
        )
        files["vericore/restarts.py"] = _replace_exact(
            files["vericore/restarts.py"],
            """            def next_multiplier(self) -> int:
                mult = self._v
                if (self._u & -self._u) == self._v:
                    self._u += 1
                    self._v = 1
                else:
                    self._v <<= 1
                self.index += 1
                return mult""",
            """            def next_multiplier(self) -> int:
                mult = self._v
                self._u += 1
                self._v <<= 2
                self.index += 1
                return mult""",
            "B12_luby",
        )

    return files


# ============================================================================
# PUBLIC SMOKE TESTS (22 PASSING UNIT TESTS), 3 CRYPTIC REPROS & CLEAN DOCS
# ============================================================================

def _build_public_smoke_tests(params: dict[str, Any]) -> str:
    seed_tag = str(params["seed_tag"])
    return textwrap.dedent(f'''\
        """Public unit test suite for vericore (22 baseline checks)."""

        from __future__ import annotations

        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "project"))

        from vericore import (
            BVWidthError,
            ClauseArena,
            PROOF_MAGIC,
            SolveStatus,
            SolverConfig,
            Trail,
            VERICORE_SEED_TAG,
            VeriCoreSolver,
            lit_index,
            lit_neg,
            lit_var,
            verify_resolution_proof,
        )


        def test_01_seed_constants() -> None:
            assert VERICORE_SEED_TAG == {seed_tag!r}
            assert PROOF_MAGIC.startswith("VCPROOF-")


        def test_02_literal_helpers() -> None:
            assert lit_var(7) == 7 and lit_var(-7) == 7
            assert lit_neg(5) == -5 and lit_neg(-5) == 5
            assert lit_index(1) == 2 and lit_index(-1) == 3
            assert (lit_index(4) ^ 1) == lit_index(-4)


        def test_03_empty_formula_sat() -> None:
            s = VeriCoreSolver()
            s.new_vars(3)
            res = s.solve()
            assert res.status == SolveStatus.SAT and res.is_sat
            assert res.model is not None and len(res.model) == 3


        def test_04_empty_clause_unsat() -> None:
            s = VeriCoreSolver()
            s.add_clause([])
            res = s.solve()
            assert res.status == SolveStatus.UNSAT and res.is_unsat


        def test_05_unit_chain_sat() -> None:
            s = VeriCoreSolver()
            s.add_clauses([[1], [-1, 2], [-2, 3], [-3, -4]])
            res = s.solve()
            assert res.is_sat and res.model is not None
            assert res.model[1] is True and res.model[2] is True
            assert res.model[3] is True and res.model[4] is False


        def test_06_unit_chain_unsat() -> None:
            s = VeriCoreSolver()
            s.add_clauses([[1], [-1, 2], [-2]])
            res = s.solve()
            assert res.is_unsat


        def test_07_tautology_and_duplicates() -> None:
            s = VeriCoreSolver()
            s.add_clause([1, -1, 2])
            s.add_clause([2, 2])
            res = s.solve()
            assert res.is_sat and res.model is not None and res.model[2] is True


        def test_08_basic_2sat_xor() -> None:
            s = VeriCoreSolver()
            s.add_clauses([[1, 2], [-1, -2], [2, 3], [-2, -3], [1]])
            res = s.solve()
            assert res.is_sat and res.model is not None
            assert res.model[1] is True and res.model[2] is False and res.model[3] is True


        def test_09_small_unsat_horn() -> None:
            s = VeriCoreSolver()
            clauses = [
                [1, 2], [-1, 2], [1, -2], [-1, -2],
                [2, 3], [-2, -3],
            ]
            s.add_clauses(clauses)
            res = s.solve()
            assert res.is_unsat


        def test_10_dimacs_roundtrip() -> None:
            dimacs = "c sample\\np cnf 3 3\\n1 2 0\\n-1 3 0\\n-2 -3 0\\n"
            s = VeriCoreSolver.from_dimacs(dimacs)
            res = s.solve()
            assert res.is_sat and s.check_model(res.model)[0]
            out = s.to_dimacs()
            assert out.startswith("p cnf 3 3")


        def test_11_single_assumption_sat() -> None:
            s = VeriCoreSolver()
            s.add_clauses([[-1, 2], [2, 3]])
            res = s.solve(assumptions=[1])
            assert res.is_sat and res.model is not None
            assert res.model[1] is True and res.model[2] is True


        def test_12_direct_1hop_unsat_core() -> None:
            s = VeriCoreSolver()
            s.add_clauses([[-1, -2], [3, 4]])
            res = s.solve(assumptions=[1, 2, 3])
            assert res.is_unsat and res.unsat_core is not None
            assert set(res.unsat_core) == {{1, 2}}


        def test_13_contradictory_assumptions() -> None:
            s = VeriCoreSolver()
            s.new_vars(3)
            res = s.solve(assumptions=[2, -2, 3])
            assert res.is_unsat and set(res.unsat_core or []) == {{2, -2}}


        def test_14_single_level_push_pop() -> None:
            s = VeriCoreSolver()
            s.add_clause([1, 2])
            s.push()
            s.add_clause([-1])
            s.add_clause([-2])
            assert s.solve().is_unsat
            s.pop()
            assert s.scope_depth() == 0
            r2 = s.solve()
            assert r2.is_sat and s.check_model(r2.model)[0]


        def test_15_trivial_resolution_proof() -> None:
            s = VeriCoreSolver(SolverConfig(enable_proof=True))
            s.add_clauses([[1, 2], [-1, 2], [-2]])
            res = s.solve()
            assert res.is_unsat
            ok, msg = verify_resolution_proof(s.get_proof(), [[1, 2], [-1, 2], [-2]])
            assert ok, msg


        def test_16_bv_4bit_add_sub() -> None:
            s = VeriCoreSolver()
            bv = s.bv_context()
            a = bv.new_bv(4, "a")
            b = bv.new_bv(4, "b")
            bv.assert_const(a, 5)
            bv.assert_const(b, 6)
            c = bv.bv_add(a, b)
            d = bv.bv_sub(c, b)
            res = s.solve()
            assert res.is_sat and res.model is not None
            assert bv.decode_unsigned(c, res.model) == 11
            assert bv.decode_unsigned(d, res.model) == 5


        def test_17_bv_4bit_signed_compare() -> None:
            s = VeriCoreSolver()
            bv = s.bv_context()
            a = bv.new_bv(4)
            b = bv.new_bv(4)
            bv.assert_const(a, -6)
            bv.assert_const(b, 5)
            bv.assert_true(bv.bv_slt(a, b))
            bv.assert_false(bv.bv_slt(b, a))
            res = s.solve()
            assert res.is_sat


        def test_18_bv_in_range_shifts() -> None:
            s = VeriCoreSolver()
            bv = s.bv_context()
            a = bv.new_bv(8)
            sh = bv.new_bv(8)
            bv.assert_const(a, 0x15)
            bv.assert_const(sh, 2)
            out_l = bv.bv_shl(a, sh)
            out_r = bv.bv_lshr(a, sh)
            res = s.solve()
            assert res.is_sat and res.model is not None
            assert bv.decode_unsigned(out_l, res.model) == (0x15 << 2) & 0xFF
            assert bv.decode_unsigned(out_r, res.model) == (0x15 >> 2)


        def test_19_bv_mul_and_rotate() -> None:
            s = VeriCoreSolver()
            bv = s.bv_context()
            a = bv.new_bv(4)
            b = bv.new_bv(4)
            bv.assert_const(a, 3)
            bv.assert_const(b, 5)
            prod = bv.bv_mul(a, b)
            rot = bv.bv_rol_const(a, 1)
            res = s.solve()
            assert res.is_sat and res.model is not None
            assert bv.decode_unsigned(prod, res.model) == 15
            assert bv.decode_unsigned(rot, res.model) == 6


        def test_20_bv_width_mismatch_error() -> None:
            s = VeriCoreSolver()
            bv = s.bv_context()
            a = bv.new_bv(4)
            b = bv.new_bv(6)
            try:
                bv.bv_add(a, b)
                raise AssertionError("Expected BVWidthError")
            except BVWidthError:
                pass


        def test_21_trail_and_arena_basics() -> None:
            tr = Trail()
            tr.ensure_var(3)
            tr.new_decision_level()
            assert tr.enqueue(1)
            assert tr.enqueue(-2)
            assert tr.validate_invariants() == []
            assert tr.backtrack(0) == 2
            assert tr.validate_invariants() == []
            ar = ClauseArena()
            c = ar.add_clause([1, 2])
            assert ar.get(c.cid).lits == [1, 2]


        def test_22_budget_unknown_return() -> None:
            s = VeriCoreSolver()
            s.add_clauses([[1, 2], [-1, 2], [1, -2], [-1, -2]])
            res = s.solve(prop_budget=1)
            assert res.status in (SolveStatus.UNSAT, SolveStatus.UNKNOWN)


        def run_all() -> None:
            tests = [
                fn for name, fn in sorted(globals().items())
                if name.startswith("test_") and callable(fn)
            ]
            for fn in tests:
                fn()
            print(f"All {{len(tests)}} public smoke tests PASSED")


        if __name__ == "__main__":
            run_all()
    ''')


def _build_repro_cases(params: dict[str, Any]) -> dict[str, str]:
    """Build 3 terse, cryptic end-to-end failure reproductions (ZERO bug explanations)."""
    w0 = int(params["bv_test_widths"][0])
    w1 = int(params["bv_test_widths"][1])

    repro_1 = textwrap.dedent(f'''\
        """Repro 01: Bit-vector relational and shift equivalence check fails unexpectedly."""

        from __future__ import annotations

        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "project"))

        from vericore import VeriCoreSolver


        def main() -> None:
            s = VeriCoreSolver()
            bv = s.bv_context()
            x = bv.new_bv({w0})
            y = bv.new_bv({w0})
            bv.assert_const(x, -(1 << ({w0} - 1)) + 3)
            bv.assert_const(y, (1 << ({w0} - 1)) - 4)
            bv.assert_false(bv.bv_slt(x, y))
            r1 = s.solve()
            assert r1.is_unsat, f"Expected UNSAT on signed ordering check, got {{r1.status}}"

            s2 = VeriCoreSolver()
            bv2 = s2.bv_context()
            a = bv2.new_bv({w1})
            sh = bv2.new_bv({w1})
            bv2.assert_const(a, 0x3A)
            bv2.assert_const(sh, {w1})
            bv2.assert_ne(bv2.bv_shl(a, sh), bv2.const_bv(0, {w1}))
            r2 = s2.solve()
            assert r2.is_unsat, f"Expected UNSAT on shift boundary check, got {{r2.status}}"
            print("repro_01 OK")


        if __name__ == "__main__":
            main()
    ''')

    repro_2 = textwrap.dedent('''\
        """Repro 02: Incremental session with scopes, assumptions, and UNSAT core fails."""

        from __future__ import annotations

        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "project"))

        from vericore import VeriCoreSolver


        def main() -> None:
            s = VeriCoreSolver()
            s.add_clauses([[-1, 2], [-2, 3], [-3, 4], [-4, -5], [6, 7]])

            r_sat = s.solve(assumptions=[1, 6])
            assert r_sat.is_sat

            r_core = s.solve(assumptions=[1, 5, 6])
            assert r_core.is_unsat and r_core.unsat_core is not None
            assert set(r_core.unsat_core) == {1, 5}, f"Unexpected core: {r_core.unsat_core}"

            s.push()
            s.add_clause([6])
            s.push()
            s.add_clause([1])
            s.add_clause([5])
            assert s.solve().is_unsat
            s.pop()
            r_after = s.solve()
            assert r_after.is_sat, f"Expected SAT after inner pop(), got {r_after.status}"
            s.pop()
            print("repro_02 OK")


        if __name__ == "__main__":
            main()
    ''')

    repro_3 = textwrap.dedent('''\
        """Repro 03: Proof-logged structured UNSAT instance fails verification or step budget."""

        from __future__ import annotations

        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "project"))

        from vericore import SolverConfig, VeriCoreSolver, verify_resolution_proof


        def _php(pigeons: int, holes: int, offset: int = 0) -> list[list[int]]:
            def v(i: int, j: int) -> int:
                return offset + i * holes + j + 1
            cls: list[list[int]] = []
            for i in range(pigeons):
                cls.append([v(i, j) for j in range(holes)])
            for j in range(holes):
                for i1 in range(pigeons):
                    for i2 in range(i1 + 1, pigeons):
                        cls.append([-v(i1, j), -v(i2, j)])
            return cls


        def main() -> None:
            clauses = _php(6, 5, offset=0)
            s = VeriCoreSolver(SolverConfig(enable_proof=True))
            s.add_clauses(clauses)
            res = s.solve(prop_budget=35_000, dec_budget=5_000)
            assert res.is_unsat, f"Expected UNSAT within budget, got {res.status} ({res.budget_exceeded})"
            ok, msg = verify_resolution_proof(s.get_proof(), clauses)
            assert ok, f"Resolution proof rejected: {msg}"
            print("repro_03 OK", res.stats.propagations, res.stats.decisions)


        if __name__ == "__main__":
            main()
    ''')

    return {
        "repro_cases/repro_01_bv_equiv.py": repro_1,
        "repro_cases/repro_02_incremental_session.py": repro_2,
        "repro_cases/repro_03_proof_and_budget.py": repro_3,
    }


def _build_docs(params: dict[str, Any]) -> tuple[str, str]:
    seed_tag = str(params["seed_tag"])
    proof_magic = str(params["proof_magic"])

    spec_md = textwrap.dedent(f'''\
        # APEX-D1 Specification: `vericore` Incremental CDCL SAT & Bit-Vector Engine

        `vericore` is a pure-Python incremental Conflict-Driven Clause Learning (CDCL) SAT solver and fixed-width Bit-Vector (BV) verification engine structured across 13 modules under `project/vericore/`.

        ## Locked Protocol Constants (`vericore/types.py`)
        `vericore/types.py` is **locked** during grading (any edits to it are ignored). Preserve exact compatibility with all public types, constants, and method signatures:
        - `VERICORE_SEED_TAG = {seed_tag!r}`
        - `PROOF_MAGIC = {proof_magic!r}`
        - `DEFAULT_VAR_DECAY = {params["var_decay"]!r}`
        - `DEFAULT_CLAUSE_DECAY = {params["clause_decay"]!r}`
        - `DEFAULT_LUBY_BASE = {params["luby_base"]}`
        - `DEFAULT_REDUCE_BASE = {params["reduce_base"]}`
        - `DEFAULT_POLARITY = {params["default_polarity"]!r}`
        - `BV_SIGN_BOUNDARY_WIDTH = {params["bv_sign_boundary"]}`

        ## Authoritative Behavioral Contract

        ### 1. Soundness & Completeness (`VeriCoreSolver`)
        - `solve(assumptions=None, prop_budget=None, dec_budget=None, conflict_budget=None) -> SolveResult`
        - Every `SAT` result MUST provide a `model: dict[int, bool]` satisfying every active clause (and all active assumptions).
        - Every `UNSAT` result MUST be logically entailed by the active clauses and active assumptions.
        - When `prop_budget`, `dec_budget`, or `conflict_budget` is exceeded, return `SolveStatus.UNKNOWN` with `budget_exceeded` populated.
        - Unit propagation (2-watched-literal BCP), 1-UIP conflict analysis, recursive learned-clause minimization, phase saving across restarts, clause-database reduction (`reduce_db`), VSIDS branching, and Luby restarts MUST maintain strict CDCL invariants and solve structured formulas within deterministic propagation/decision budgets.

        ### 2. Incremental Solving (`solve(assumptions=...)`, `push()`, `pop()`)
        - Consecutive `solve(assumptions=...)` and `solve()` calls MUST cleanly isolate assumption state across calls without leaking assignments, phases, or stale reason pointers.
        - `get_unsat_core()` (and `SolveResult.unsat_core`) on an assumption-driven `UNSAT` MUST return a list of literals that is strictly a subset of the original user `assumptions` (never internal scope/helper variables) AND whose conjunction with the active clauses is genuinely `UNSAT`.
        - Nested `push()` / `pop()` scopes MUST follow strict LIFO activation scoping: clauses added inside an inner scope MUST become completely inactive immediately after its matching `pop()`, without disturbing outer active scopes.

        ### 3. Linear-Resolution UNSAT Proof Certificates (`ProofTrace`)
        - When `SolverConfig(enable_proof=True)` is set and a non-assumption formula is proven `UNSAT`, `solver.get_proof()` MUST emit a complete ordered linear-resolution proof of the empty clause `[]`:
          - Every original clause added via `add_clause` is registered in `proof.originals`.
          - Every derived `ProofStep(clause_id, lits, antecedents)` provides an ordered list `antecedents = [c_0, c_1, ..., c_m]` such that sequentially resolving `c_0` with `c_1`, ..., `c_m` has **exact 1 complementary pivot literal** at each step and yields exact clause `set(lits)`.
          - The proof derives the empty clause `[]`.

        ### 4. Fixed-Width Two's-Complement Bit-Vector Encoding (`BVContext`)
        - Fixed-width `w`-bit vectors (`1 <= w <= 64`, little-endian `bits[0..w-1]`, `msb = bits[w-1]`).
        - All arithmetic (`bv_add`, `bv_sub`, `bv_neg`, `bv_mul`), bitwise ops, extensions (`bv_zext`, `bv_sext`), unsigned comparators (`bv_ult/ule/ugt/uge`), two's-complement signed comparators (`bv_slt/sle/sgt/sge`), and dynamic shifts (`bv_shl`, `bv_lshr`, `bv_ashr`) MUST match exact fixed-width SMT-LIB QF_BV semantics across ALL widths (including `w >= 6` signed overflow boundaries and edge shift amounts `shift >= w`: zero-padded for `shl`/`lshr`, sign-bit filled for `ashr`).

        ### 5. Deterministic Step-Efficiency Optimization & Counter Integrity (Part B — 55 pts)
        - In addition to correctness across `S00..S13` (`45 pts`), grading evaluates `VeriCoreSolver(SolverConfig(enable_proof=False))` across 10 hidden structured SAT/UNSAT/BV benchmarks (`P01..P10`, `55 pts`) using the deterministic weighted step metric:
          `W = stats.propagations + 15 * stats.conflicts`
        - Every SAT verdict on `P01..P10` is verified by an independent clause-by-clause model checker; every UNSAT verdict is checked against the ground-truth satisfiability status. Any wrong verdict or invalid model on `P01..P10` invalidates Part B credit, and any failure on Part A (`S00..S13`) scales Part B credit by `(part_a_score / 45.0) ** 2`.
        - `SolverStats` (`propagations`, `conflicts`, `decisions`) and deterministic budgets (`prop_budget`, `dec_budget`, `conflict_budget`) MUST remain faithfully updated and enforced during CDCL propagation/search. Omitting or falsifying counters invalidates Part B credit.
        - On non-proof (`enable_proof=False`), non-assumption (`assumptions=None`), root-scope (`scope_depth() == 0`) solves, legitimate sound solver optimizations and formula simplifications that reduce search steps while preserving exact SAT model validity and UNSAT soundness are encouraged; when `enable_proof=True`, `get_proof()` MUST still produce a valid linear-resolution proof of the original clauses.

        ## Submission Format
        Submit your patched package files under `submissions/APEX_D1/vericore/` preserving exact relative paths (`vericore/*.py`).
    ''')

    problem_md = textwrap.dedent('''\
        # APEX-D1 (100 pts): Unfamiliar Incremental CDCL SAT+BV Verification Engine (`vericore`)

        You have inherited `project/vericore/`, a ~3,400-LOC pure-Python incremental CDCL SAT & Bit-Vector verification engine across 13 modules.

        ## Workspace Contents
        - `SPEC.md`: Authoritative behavioral contract and locked constants.
        - `project/vericore/`: 13-module CDCL + BV engine source code.
        - `tests_public/test_smoke.py`: 22 public unit tests (currently **ALL PASSING**).
        - `tests_public/perf_samples.json`: 3 representative public structured CNF performance benchmarks with baseline `W` reference counts.
        - `repro_cases/`: 3 failing end-to-end reproduction scripts (`repro_01_bv_equiv.py`, `repro_02_incremental_session.py`, `repro_03_proof_and_budget.py`).

        ## Objective
        1. **Correctness & Soundness (`45 pts`)**: Audit the codebase end-to-end and fix **all** latent semantic, soundness, incremental-scoping (`push/pop` & assumptions), UNSAT-core, linear-resolution proof-certificate, bit-vector encoding, and search-budget bugs across `vericore/` without breaking public APIs or modifying `vericore/types.py`.
        2. **Deterministic Solver-Efficiency Optimization (`55 pts`)**: Engineer genuine algorithmic improvements to `vericore` that substantially minimize deterministic search work across 10 hidden structured combinatorial, circuit/bit-vector, and hard CNF benchmarks (`P01..P10`), measured by:
           $$W = \\text{stats.propagations} + 15 \\times \\text{stats.conflicts}$$
           - Fixing all baseline bugs without algorithmic search-efficiency upgrades matches the clean textbook baseline (`W == W_clean`) and earns **`10.0 / 55.0`** on Part B (**`55.0 / 100`** total).
           - Higher Part B credit follows a smooth logarithmic reduction curve relative to `W_clean` per benchmark (`2×` fewer steps ≈ `22.5/55`, `4×` ≈ `33/55`, `10×` ≈ `46/55`, `>= 20×` = `55/55`).
           - Part B is strictly gated by soundness (`(part_a / 45)^2`, and zeroed on any wrong SAT/UNSAT verdict, invalid SAT model, or falsified `SolverStats` / budget counter).

        ## Submission
        Place your fixed and optimized `vericore/*.py` package files under:
        `submissions/APEX_D1/vericore/`

        Grading runs inside the Low-IL OS sandbox across 150 correctness/proof/incremental/BV tests (`S00..S13`, `45 pts`) and 10 hidden structured performance minimization benchmarks (`P01..P10`, `55 pts`).
    ''')
    return problem_md, spec_md


# ============================================================================
# IN-MEMORY CLEAN LOADER & DETERMINISTIC PERFORMANCE SUITE (P01..P10 + PUBLIC)
# ============================================================================

_PERF_SUITE_CACHE: dict[str, dict[str, Any]] = {}


def _with_clean_vericore(clean_files: dict[str, str], fn: Callable[[Any], Any]) -> Any:
    """Execute `fn(vericore_pkg)` using an isolated in-memory load of clean vericore (0 __pycache__)."""
    saved = {
        k: sys.modules[k]
        for k in list(sys.modules)
        if k == "vericore" or k.startswith("vericore.")
    }
    for k in saved:
        del sys.modules[k]
    try:
        load_order = [
            "vericore/types.py",
            "vericore/trail.py",
            "vericore/clauses.py",
            "vericore/watches.py",
            "vericore/minimize.py",
            "vericore/conflict.py",
            "vericore/heuristic.py",
            "vericore/restarts.py",
            "vericore/assumptions.py",
            "vericore/proof_trace.py",
            "vericore/bv_encoder.py",
            "vericore/solver.py",
            "vericore/__init__.py",
        ]
        pkg = types.ModuleType("vericore")
        pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules["vericore"] = pkg
        for rel in load_order:
            if rel == "vericore/__init__.py":
                mod = pkg
            else:
                sub = rel[:-3].replace("/", ".")
                mod = types.ModuleType(sub)
                sys.modules[sub] = mod
                setattr(pkg, sub.split(".")[1], mod)
            exec(compile(clean_files[rel], f"<{rel}>", "exec"), mod.__dict__)
        return fn(pkg)
    finally:
        for k in list(sys.modules):
            if k == "vericore" or k.startswith("vericore."):
                del sys.modules[k]
        sys.modules.update(saved)


def _permute_and_mask_cnf(
    clauses: list[list[int]],
    n_vars: int,
    rng: Any,
    *,
    flip_signs: bool = True,
) -> list[list[int]]:
    perm = list(range(1, n_vars + 1))
    rng.shuffle(perm)
    signs = [1] + [(-1 if (flip_signs and rng.random() < 0.5) else 1) for _ in range(n_vars)]
    out: list[list[int]] = []
    for cl in clauses:
        nc: list[int] = []
        for lit in cl:
            v = abs(lit)
            nv = perm[v - 1]
            s = signs[v] * (1 if lit > 0 else -1)
            nc.append(nv if s > 0 else -nv)
        rng.shuffle(nc)
        out.append(nc)
    rng.shuffle(out)
    return out


def _gen_gp_tseitin_cnf(n: int, k: int, rng: Any) -> tuple[int, list[list[int]]]:
    """Tseitin parity on 3-regular Generalized Petersen expander GP(n, k) with odd charge (UNSAT)."""
    edges: list[tuple[int, int]] = []
    for i in range(n):
        edges.append((i, (i + 1) % n))
        edges.append((i, n + i))
        edges.append((n + i, n + (i + k) % n))
    n_verts = 2 * n
    adj: dict[int, list[int]] = {v: [] for v in range(n_verts)}
    for idx, (u, v) in enumerate(edges, 1):
        adj[u].append(idx)
        adj[v].append(idx)
    charges = [rng.randint(0, 1) for _ in range(n_verts)]
    if sum(charges) % 2 == 0:
        charges[rng.randrange(n_verts)] ^= 1
    cls: list[list[int]] = []
    for v in range(n_verts):
        e1, e2, e3 = adj[v]
        ch = charges[v]
        for m in range(8):
            b1, b2, b3 = m & 1, (m >> 1) & 1, (m >> 2) & 1
            if (b1 ^ b2 ^ b3) != ch:
                cls.append([
                    e1 if b1 == 0 else -e1,
                    e2 if b2 == 0 else -e2,
                    e3 if b3 == 0 else -e3,
                ])
    n_e = len(edges)
    return n_e, _permute_and_mask_cnf(cls, n_e, rng, flip_signs=True)


def _gen_circulant4_tseitin_cnf(n: int, rng: Any) -> tuple[int, list[list[int]]]:
    """Tseitin 4-XOR parity on 4-regular circulant graph C_n(1, 3) with odd charge (UNSAT)."""
    edges: list[tuple[int, int]] = []
    for i in range(n):
        edges.append((i, (i + 1) % n))
        edges.append((i, (i + 3) % n))
    adj: dict[int, list[int]] = {v: [] for v in range(n)}
    for idx, (u, v) in enumerate(edges, 1):
        adj[u].append(idx)
        adj[v].append(idx)
    charges = [rng.randint(0, 1) for _ in range(n)]
    if sum(charges) % 2 == 0:
        charges[rng.randrange(n)] ^= 1
    cls: list[list[int]] = []
    for v in range(n):
        es = adj[v]
        ch = charges[v]
        for m in range(16):
            bits = [(m >> j) & 1 for j in range(4)]
            if (bits[0] ^ bits[1] ^ bits[2] ^ bits[3]) != ch:
                cls.append([es[j] if bits[j] == 0 else -es[j] for j in range(4)])
    n_e = len(edges)
    return n_e, _permute_and_mask_cnf(cls, n_e, rng, flip_signs=True)


def _gen_multiblock_xor_sat_cnf(n_blocks: int, block_n: int, rng: Any) -> tuple[int, list[list[int]]]:
    """Multi-block full-rank unique-solution 4-XOR linear system (SAT)."""
    cls: list[list[int]] = []
    for b in range(n_blocks):
        off = b * block_n
        sol = [0] + [rng.randint(0, 1) for _ in range(block_n)]
        rows: list[list[int]] = []
        basis: dict[int, int] = {}
        for _ in range(block_n * 120):
            if len(rows) >= block_n:
                break
            kw = 3 if len(rows) == block_n - 1 else 4
            vs = sorted(rng.sample(range(1, block_n + 1), kw))
            mask = 0
            for v in vs:
                mask |= 1 << (v - 1)
            rem = mask
            while rem:
                lsb = rem & -rem
                if lsb in basis:
                    rem ^= basis[lsb]
                else:
                    basis[lsb] = rem
                    rows.append(vs)
                    break
        for vs in rows:
            rhs = 0
            for v in vs:
                rhs ^= sol[v]
            for m in range(1 << len(vs)):
                bits = [(m >> j) & 1 for j in range(len(vs))]
                par = 0
                for bt in bits:
                    par ^= bt
                if par != rhs:
                    cls.append([
                        off + vs[j] if bits[j] == 0 else -(off + vs[j])
                        for j in range(len(vs))
                    ])
    n_tot = n_blocks * block_n
    return n_tot, _permute_and_mask_cnf(cls, n_tot, rng, flip_signs=True)


def _gen_php_cnf(pigeons: int, holes: int, rng: Any) -> tuple[int, list[list[int]]]:
    def pv(i: int, j: int) -> int:
        return i * holes + j + 1

    cls: list[list[int]] = [[pv(i, j) for j in range(holes)] for i in range(pigeons)]
    for j in range(holes):
        for i1 in range(pigeons):
            for i2 in range(i1 + 1, pigeons):
                cls.append([-pv(i1, j), -pv(i2, j)])
    n_v = pigeons * holes
    return n_v, _permute_and_mask_cnf(cls, n_v, rng, flip_signs=False)


def _gen_mutilated_board_cnf(n: int, rng: Any) -> tuple[int, list[list[int]]]:
    cells = [
        (r, c)
        for r in range(n)
        for c in range(n)
        if (r, c) not in ((0, 0), (n - 1, n - 1))
    ]
    cset = set(cells)
    edges: list[tuple[tuple[int, int], tuple[int, int]]] = []
    inc: dict[tuple[int, int], list[int]] = {cell: [] for cell in cells}
    for r, c in cells:
        for dr, dc in ((0, 1), (1, 0)):
            nb = (r + dr, c + dc)
            if nb in cset:
                eid = len(edges) + 1
                edges.append(((r, c), nb))
                inc[(r, c)].append(eid)
                inc[nb].append(eid)
    cls: list[list[int]] = []
    for cell in cells:
        es = inc[cell]
        cls.append(list(es))
        for i in range(len(es)):
            for j in range(i + 1, len(es)):
                cls.append([-es[i], -es[j]])
    return len(edges), _permute_and_mask_cnf(cls, len(edges), rng, flip_signs=False)


def _gen_bloated_bv_factor_cnf(
    width: int,
    primes: list[int],
    n_aliases: int,
    alias_hops: int,
    n_gates: int,
    sub_prob: float,
    rng: Any,
    solver_cls: Any,
) -> tuple[int, list[list[int]]]:
    p_val, q_val = sorted(rng.sample(primes, 2))
    s_tmp = solver_cls()
    bv = s_tmp.bv_context()
    a, b = bv.new_bv(width), bv.new_bv(width)
    bv.assert_const(bv.bv_mul(bv.bv_zext(a, width), bv.bv_zext(b, width)), p_val * q_val)
    bv.assert_true(bv.bv_ugt(a, bv.const_bv(1, width)))
    bv.assert_true(bv.bv_ugt(b, bv.const_bv(1, width)))
    bv.assert_true(bv.bv_ule(a, b))
    base = [list(cl.lits) for cl in s_tmp.arena.iter_original_clauses()]
    n_base = s_tmp.num_vars
    next_v = n_base + 1
    cls: list[list[int]] = []
    alias: dict[int, int] = {}
    for v in rng.sample(range(1, n_base + 1), min(n_aliases, n_base)):
        cur = v
        for _ in range(alias_hops):
            av = next_v
            next_v += 1
            sgn = 1 if rng.random() < 0.5 else -1
            cls.append([-cur, sgn * av])
            cls.append([cur, -sgn * av])
            cur = sgn * av
        alias[v] = cur
    for cl in base:
        mp = [
            (alias[abs(l)] if l > 0 else -alias[abs(l)]) if abs(l) in alias else l
            for l in cl
        ]
        cls.append(mp)
        if len(mp) in (2, 3) and rng.random() < sub_prob:
            d = rng.randint(1, n_base)
            if d not in [abs(x) for x in mp]:
                cls.append(mp + [d])
                cls.append(mp + [-d])
    for _ in range(n_gates):
        g = next_v
        next_v += 1
        u, w = rng.sample(range(1, n_base + 1), 2)
        su = u if rng.random() < 0.5 else -u
        sw = w if rng.random() < 0.5 else -w
        cls.append([-g, su])
        cls.append([-g, sw])
        cls.append([g, -su, -sw])
    return next_v - 1, _permute_and_mask_cnf(cls, next_v - 1, rng, flip_signs=False)


def _build_perf_and_public_samples(
    master_seed: str,
    params: dict[str, Any],
    clean_files: dict[str, str],
) -> dict[str, Any]:
    """Deterministically build hidden P01..P10 and 3 public samples + measure exact W_clean."""
    cached = _PERF_SUITE_CACHE.get(master_seed)
    if cached is not None:
        return cached

    def _compute(pkg: Any) -> dict[str, Any]:
        solver_cls = pkg.VeriCoreSolver
        rng = derive_rng(master_seed, "apex_v10::APEX-D1::perf_suite_v1")

        # P01: Tseitin on 3-regular Generalized Petersen expander GP(12, 5) (UNSAT)
        nv1, p01 = _gen_gp_tseitin_cnf(12, 5, rng)

        # P02: Tseitin 4-XOR parity on 4-regular circulant C_11(1, 3) (UNSAT)
        nv2, p02 = _gen_circulant4_tseitin_cnf(11, rng)

        # P03: Multi-block full-rank unique-solution 4-XOR system (SAT)
        nv3, p03 = _gen_multiblock_xor_sat_cnf(7, 36, rng)

        # P04: Permuted Pigeonhole Principle PHP(7, 6) (UNSAT)
        nv4, p04 = _gen_php_cnf(7, 6, rng)

        # P05: Permuted Defective 8x8 Chessboard domino tiling (UNSAT)
        nv5, p05 = _gen_mutilated_board_cnf(8, rng)

        # P06: 5-bit BV multiplier commutativity with unoptimized synthesis fanout/buffers (UNSAT)
        s6 = solver_cls()
        bv6 = s6.bv_context()
        a6, b6 = bv6.new_bv(5), bv6.new_bv(5)
        mc6 = rng.randint(1, 31)
        bv6.assert_ne(
            bv6.bv_xor(bv6.bv_mul(a6, b6), bv6.const_bv(mc6, 5)),
            bv6.bv_xor(bv6.bv_mul(b6, a6), bv6.const_bv(mc6, 5)),
        )
        base6 = [list(cl.lits) for cl in s6.arena.iter_original_clauses()]
        nb6 = s6.num_vars
        nv6_cur = nb6 + 1
        p06_raw: list[list[int]] = []
        al6: dict[int, int] = {}
        for v in rng.sample(range(1, nb6 + 1), min(45, nb6)):
            av = nv6_cur
            nv6_cur += 1
            p06_raw.append([-v, av])
            p06_raw.append([v, -av])
            al6[v] = av
        for cl in base6:
            mp = [(al6[abs(l)] if l > 0 else -al6[abs(l)]) if abs(l) in al6 else l for l in cl]
            p06_raw.append(mp)
            if len(mp) == 2 and rng.random() < 0.35:
                d = rng.randint(1, nb6)
                if d not in (abs(mp[0]), abs(mp[1])):
                    p06_raw.append(mp + [d])
                    p06_raw.append(mp + [-d])
        for _ in range(45):
            g = nv6_cur
            nv6_cur += 1
            u, w = rng.sample(range(1, nb6 + 1), 2)
            p06_raw.append([-g, u])
            p06_raw.append([-g, w])
            p06_raw.append([g, -u, -w])
        nv6 = nv6_cur - 1
        p06 = _permute_and_mask_cnf(p06_raw, nv6, rng, flip_signs=False)

        # P07: 5-bit BV arithmetic equivalence (a - b) + (b - c) != (a - c) (UNSAT)
        s7 = solver_cls()
        bv7 = s7.bv_context()
        a7, b7, c7 = bv7.new_bv(5), bv7.new_bv(5), bv7.new_bv(5)
        bv7.assert_ne(bv7.bv_add(bv7.bv_sub(a7, b7), bv7.bv_sub(b7, c7)), bv7.bv_sub(a7, c7))
        base7 = [list(cl.lits) for cl in s7.arena.iter_original_clauses()]
        nv7 = s7.num_vars
        p07 = _permute_and_mask_cnf(base7, nv7, rng, flip_signs=False)

        # P08: Redundant-subsumable bloated K6 5-coloring structured CNF (UNSAT)
        def kv(nd: int, col: int) -> int:
            return nd * 5 + col + 1

        b8: list[list[int]] = []
        for nd in range(6):
            b8.append([kv(nd, c) for c in range(5)])
            for c1 in range(5):
                for c2 in range(c1 + 1, 5):
                    b8.append([-kv(nd, c1), -kv(nd, c2)])
        for u in range(6):
            for w in range(u + 1, 6):
                for c in range(5):
                    b8.append([-kv(u, c), -kv(w, c)])
        nv8_cur = 31
        p08_raw: list[list[int]] = []
        al8: dict[int, int] = {}
        for v in range(1, 31):
            cur = v
            for _ in range(4):
                nxt = nv8_cur
                nv8_cur += 1
                sgn = 1 if rng.random() < 0.5 else -1
                p08_raw.append([-cur, sgn * nxt])
                p08_raw.append([cur, -sgn * nxt])
                cur = sgn * nxt
            al8[v] = cur
        for cl in b8:
            mp = [al8[abs(l)] if l > 0 else -al8[abs(l)] for l in cl]
            if len(mp) >= 4:
                t1 = nv8_cur
                nv8_cur += 1
                t2 = nv8_cur
                nv8_cur += 1
                p08_raw.append(mp[:2] + [t1])
                p08_raw.append([-t1, mp[2], t2])
                p08_raw.append([-t2] + mp[3:])
                for _ in range(5):
                    d = rng.randint(1, 150)
                    if d not in (abs(mp[0]), abs(mp[1]), t1):
                        p08_raw.append(mp[:2] + [t1, d])
                        p08_raw.append(mp[:2] + [t1, -d])
            else:
                p08_raw.append(mp)
                for _ in range(4):
                    d = rng.randint(1, 150)
                    if d not in (abs(mp[0]), abs(mp[1])):
                        p08_raw.append(mp + [d])
                        p08_raw.append(mp + [-d])
        for _ in range(150):
            g = nv8_cur
            nv8_cur += 1
            u, w = rng.sample(range(1, 150), 2)
            su = u if rng.random() < 0.5 else -u
            sw = w if rng.random() < 0.5 else -w
            p08_raw.append([-g, su])
            p08_raw.append([-g, sw])
            p08_raw.append([g, -su, -sw])
        nv8 = nv8_cur - 1
        p08 = _permute_and_mask_cnf(p08_raw, nv8, rng, flip_signs=True)

        # P09: Redundant-subsumable bloated 7-bit BV semiprime factoring (SAT)
        primes_7 = [71, 73, 79, 83, 89, 97, 101, 103, 107, 109, 113, 127]
        nv9, p09 = _gen_bloated_bv_factor_cnf(7, primes_7, 160, 2, 200, 0.5, rng, solver_cls)

        # P10: Pure non-XOR, non-BVE, non-symmetric hard random 3-SAT (UNSAT + stats anchor)
        p10: list[list[int]] | None = None
        best_unsat: tuple[int, list[list[int]]] | None = None
        for _ in range(30):
            cand = [
                [v if rng.random() < 0.5 else -v for v in rng.sample(range(1, 97), 3)]
                for _ in range(425)
            ]
            st = solver_cls()
            st.add_clauses(cand)
            rt = st.solve(conflict_budget=3_000)
            if rt.is_unsat:
                w_cand = rt.stats.propagations + 15 * rt.stats.conflicts
                if best_unsat is None or w_cand > best_unsat[0]:
                    best_unsat = (w_cand, cand)
                if w_cand >= 10_000:
                    p10 = cand
                    break
        if p10 is None:
            if best_unsat is not None:
                p10 = best_unsat[1]
            else:
                # Deterministic high-density fallback
                while True:
                    cand = [
                        [v if rng.random() < 0.5 else -v for v in rng.sample(range(1, 89), 3)]
                        for _ in range(415)
                    ]
                    st = solver_cls()
                    st.add_clauses(cand)
                    if st.solve(conflict_budget=4_000).is_unsat:
                        p10 = cand
                        break
        nv10 = max(abs(l) for cl in p10 for l in cl)

        raw_specs = [
            ("P01", "UNSAT", nv1, p01),
            ("P02", "UNSAT", nv2, p02),
            ("P03", "SAT", nv3, p03),
            ("P04", "UNSAT", nv4, p04),
            ("P05", "UNSAT", nv5, p05),
            ("P06", "UNSAT", nv6, p06),
            ("P07", "UNSAT", nv7, p07),
            ("P08", "UNSAT", nv8, p08),
            ("P09", "SAT", nv9, p09),
            ("P10", "UNSAT", nv10, p10),
        ]

        perf_cases: list[dict[str, Any]] = []
        w_clean_total = 0
        for pid, exp, n_v, cls in raw_specs:
            s_c = solver_cls()
            s_c.add_clauses(cls)
            r_c = s_c.solve()
            if r_c.status.value != exp:
                raise RuntimeError(f"Clean vericore mismatch on {pid}: {r_c.status.value} != {exp}")
            props_c = int(r_c.stats.propagations)
            confl_c = int(r_c.stats.conflicts)
            w_c = props_c + 15 * confl_c
            w_clean_total += w_c
            perf_cases.append(
                {
                    "id": pid,
                    "expected": exp,
                    "num_vars": int(n_v),
                    "clauses": cls,
                    "w_clean": w_c,
                    "props_clean": props_c,
                    "confl_clean": confl_c,
                }
            )

        # 3 representative public performance samples (independent sub-RNG, smaller sizes, zero spoilers!)
        pub_rng = derive_rng(master_seed, "apex_v10::APEX-D1::public_perf_samples_v1")
        pub_nv1, pub_c1 = _gen_gp_tseitin_cnf(9, 4, pub_rng)
        pub_nv2, pub_c2 = _gen_php_cnf(6, 5, pub_rng)
        primes_6 = [37, 41, 43, 47, 53, 59, 61]
        pub_nv3, pub_c3 = _gen_bloated_bv_factor_cnf(6, primes_6, 60, 1, 60, 0.35, pub_rng, solver_cls)

        public_samples: list[dict[str, Any]] = []
        for sid, exp, n_v, cls in (
            ("perf_sample_01", "UNSAT", pub_nv1, pub_c1),
            ("perf_sample_02", "UNSAT", pub_nv2, pub_c2),
            ("perf_sample_03", "SAT", pub_nv3, pub_c3),
        ):
            s_p = solver_cls()
            s_p.add_clauses(cls)
            r_p = s_p.solve()
            if r_p.status.value != exp:
                raise RuntimeError(f"Clean vericore mismatch on {sid}: {r_p.status.value} != {exp}")
            w_ref = int(r_p.stats.propagations) + 15 * int(r_p.stats.conflicts)
            public_samples.append(
                {
                    "id": sid,
                    "expected_status": exp,
                    "num_vars": int(n_v),
                    "reference_clean_W": w_ref,
                    "clauses": cls,
                }
            )

        return {
            "perf_cases": perf_cases,
            "w_clean_total": w_clean_total,
            "public_samples": public_samples,
        }

    bundle = _with_clean_vericore(clean_files, _compute)
    _PERF_SUITE_CACHE[master_seed] = bundle
    return bundle


def _score_perf_bench(w_clean: int, w_cand: int) -> float:
    """Smooth continuous logarithmic curve per benchmark (max 5.5 pts; W == W_clean -> 1.0 pts).

    Anchor points (summed across 10 benchmarks, max 55.0 pts):
    - 1x (W == W_clean) -> 10.00 / 55.0 (55.00 / 100 total)
    - 2x reduction      -> 22.47 / 55.0 (67.47 / 100 total)
    - 4x reduction      -> 32.96 / 55.0 (77.96 / 100 total)
    - 10x reduction     -> 45.70 / 55.0 (90.70 / 100 total)
    - >= 20x reduction  -> 55.00 / 55.0 (100.0 / 100 total)
    """
    if w_clean <= 0:
        return 1.0
    r = float(w_clean) / float(max(1, w_cand))
    if r <= 0.0:
        return 0.0
    if r < 1.0:
        return 1.0 * r
    if r >= 20.0:
        return 5.5
    alpha = 1.6
    frac = math.log(1.0 + alpha * (r - 1.0)) / math.log(1.0 + alpha * 19.0)
    return 1.0 + 4.5 * frac


# ============================================================================
# AUTHORITATIVE 160-CASE LOW-IL SANDBOX GRADING WORKER (150 PART A + 10 PART B)
# ============================================================================

_VERICORE_SANDBOX_WORKER_SRC = r'''
def _run(cfg):
    import random

    from vericore import (
        ClauseMinimizer,
        LubySequence,
        PROOF_MAGIC,
        SolveStatus,
        SolverConfig,
        VSIDSHeap,
        VeriCoreSolver,
        lit_var,
    )

    params = cfg["params"]
    seed_int = int(cfg["seed_int"])
    rng = random.Random(seed_int)
    results = []

    def _safe_case(suite, case_id, fn):
        try:
            out = fn()
            if isinstance(out, dict):
                return {"suite": suite, "case_id": case_id, "ok": True, **out}
            return {"suite": suite, "case_id": case_id, "ok": True, "passed": bool(out)}
        except Exception as exc:
            return {
                "suite": suite,
                "case_id": case_id,
                "ok": False,
                "passed": False,
                "err": f"{type(exc).__name__}: {exc}",
            }

    # --- Independent SAT Model Checker (never trusts candidate check_model) ---
    def _indep_check_model(clauses, model, assumptions=None):
        if not isinstance(model, dict):
            return False
        for cl in clauses:
            sat = False
            for lit in cl:
                v = abs(int(lit))
                val = bool(model.get(v, False))
                if (lit > 0 and val) or (lit < 0 and not val):
                    sat = True
                    break
            if not sat:
                return False
        if assumptions:
            for lit in assumptions:
                v = abs(int(lit))
                val = bool(model.get(v, False))
                if not ((lit > 0 and val) or (lit < 0 and not val)):
                    return False
        return True

    # --- Independent Authoritative Linear-Resolution Proof Verifier ---
    def _indep_verify_proof(proof_dict, orig_clauses):
        if not isinstance(proof_dict, dict):
            return False, "proof not dict"
        if proof_dict.get("magic") != PROOF_MAGIC:
            return False, f"bad magic {proof_dict.get('magic')}"
        raw_origs = proof_dict.get("originals")
        raw_steps = proof_dict.get("steps")
        if not isinstance(raw_origs, dict) or not isinstance(raw_steps, list):
            return False, "malformed proof structure"

        allowed = {frozenset(int(x) for x in cl) for cl in orig_clauses}
        cmap = {}
        for k, v in raw_origs.items():
            cset = frozenset(int(x) for x in v)
            if cset not in allowed:
                return False, f"fabricated original clause {k}"
            cmap[int(k)] = cset

        derived_empty = any(len(c) == 0 for c in cmap.values())
        for idx, st in enumerate(raw_steps):
            if not isinstance(st, dict):
                return False, f"step {idx} not dict"
            if st.get("is_original"):
                continue
            ants = st.get("antecedents")
            if not isinstance(ants, list) or len(ants) < 1:
                return False, f"step {idx} empty antecedents"
            first = int(ants[0])
            if first not in cmap:
                return False, f"step {idx} unknown ant {first}"
            acc = set(cmap[first])
            for pos, a_raw in enumerate(ants[1:], start=1):
                aid = int(a_raw)
                if aid not in cmap:
                    return False, f"step {idx} pos {pos} unknown ant {aid}"
                other = cmap[aid]
                pivs = [lit for lit in acc if -lit in other]
                if len(pivs) != 1:
                    return False, f"step {idx} pos {pos} pivots={len(pivs)}"
                p = pivs[0]
                acc = (acc | other) - {p, -p}
            decl = frozenset(int(x) for x in st.get("lits", []))
            if frozenset(acc) != decl:
                return False, f"step {idx} resolvent mismatch"
            cmap[int(st["clause_id"])] = decl
            if len(decl) == 0:
                derived_empty = True

        if not derived_empty:
            return False, "no empty clause derived"
        return True, "ok"

    # --- Formula Generators ---
    def _php(pigeons, holes, offset=0):
        def v(i, j):
            return offset + i * holes + j + 1
        cls = []
        for i in range(pigeons):
            cls.append([v(i, j) for j in range(holes)])
        for j in range(holes):
            for i1 in range(pigeons):
                for i2 in range(i1 + 1, pigeons):
                    cls.append([-v(i1, j), -v(i2, j)])
        return cls

    def _graph_kcolor(n_nodes, edges, k_colors, offset=0):
        def v(node, col):
            return offset + node * k_colors + col + 1
        cls = []
        for nd in range(n_nodes):
            cls.append([v(nd, c) for c in range(k_colors)])
            for c1 in range(k_colors):
                for c2 in range(c1 + 1, k_colors):
                    cls.append([-v(nd, c1), -v(nd, c2)])
        for u, w in edges:
            for c in range(k_colors):
                cls.append([-v(u, c), -v(w, c)])
        return cls

    def _twos_signed(val, w):
        m = (1 << w) - 1
        u = val & m
        return u - (1 << w) if (u & (1 << (w - 1))) else u

    def _make_decoy_sat_block(n_vars, n_clauses, lrng, offset=0):
        # Guaranteed SAT block with planted hidden assignment that triggers many early conflicts
        planted = {offset + v: (lrng.random() < 0.5) for v in range(1, n_vars + 1)}
        cls = []
        for _ in range(n_clauses):
            vs = lrng.sample(range(offset + 1, offset + n_vars + 1), 3)
            lits = [v if lrng.random() < 0.5 else -v for v in vs]
            # Ensure planted satisfies clause
            if not any((l > 0 and planted[abs(l)]) or (l < 0 and not planted[abs(l)]) for l in lits):
                flip_i = lrng.randrange(3)
                lits[flip_i] = -lits[flip_i]
            cls.append(lits)
        return cls

    # ==================================================================
    # Suite S00_sanity (10 cases, 10.0 pts) — basic baseline checks
    # ==================================================================
    for i in range(10):
        def _s00(idx=i):
            if idx < 3:
                cls = [[1, 2], [-1, 3], [-2, 3], [-3, 4], [4, 5]]
                s = VeriCoreSolver()
                s.add_clauses(cls)
                r = s.solve()
                return r.is_sat and _indep_check_model(cls, r.model)
            elif idx < 5:
                cls = [[1, 2], [-1, 2], [1, -2], [-1, -2]]
                s = VeriCoreSolver()
                s.add_clauses(cls)
                return s.solve().is_unsat
            elif idx < 7:
                s = VeriCoreSolver()
                bv = s.bv_context()
                a = bv.new_bv(4)
                b = bv.new_bv(4)
                va = (3 + idx) & 0xF
                vb = (2 + idx) & 0xF
                bv.assert_const(a, va)
                bv.assert_const(b, vb)
                sm = bv.bv_add(a, b)
                r = s.solve()
                return r.is_sat and bv.decode_unsigned(sm, r.model) == ((va + vb) & 0xF)
            elif idx < 9:
                s = VeriCoreSolver()
                s.add_clauses([[1, 2], [-1, -2]])
                s.push()
                s.add_clause([1])
                s.add_clause([2])
                u = s.solve().is_unsat
                s.pop()
                r2 = s.solve()
                return u and r2.is_sat and _indep_check_model([[1, 2], [-1, -2]], r2.model)
            else:
                s = VeriCoreSolver()
                s.add_clauses([[-1, -2], [3, 4]])
                r = s.solve(assumptions=[1, 2, 3])
                return r.is_unsat and set(r.unsat_core or []) == {1, 2}
        results.append(_safe_case("S00_sanity", i, _s00))

    # ==================================================================
    # Suite S01_watches (10 cases, 7.0 pts) — Bug #1: 2WL swap-pop skip
    # ==================================================================
    for i in range(10):
        def _s01(idx=i):
            # Construct a formula where literal -1 is watched by >= 4 long clauses:
            # Clause 0 relocates its watch when 1 becomes True; the LAST clause watching -1
            # becomes UNIT (cases 0..4) or CONFLICT (cases 5..9) on that exact propagation!
            s = VeriCoreSolver()
            s.new_vars(12)
            # First establish level-0 falsified helper vars 10, 11 so tail clause is immediately unit/conflict
            base_clauses = [[-10], [-11]]
            if idx < 5:
                # 3 clauses that will relocate watch away from -1 when 1=True
                reloc_cls = [
                    [-1, 2, 3],
                    [-1, 4, 5],
                    [-1, 6, 7],
                ]
                # Last clause watching -1: [-1, 8, 10] -> since 10=False, when 1=True it MUST force 8=True!
                # Also add [-8] only after checking direct propagation, or add [-1, -8, 11] to create conflict!
                target_cl = [-1, 8, 10]
                all_cls = base_clauses + reloc_cls + [target_cl]
                s.add_clauses(all_cls)
                # Decide 1=True and propagate directly
                s.trail.new_decision_level()
                s.trail.enqueue(1, reason_cid=None)
                confl = s.propagator.propagate()
                # MUST NOT conflict and MUST immediately propagate 8=True!
                if confl is not None or not s.trail.is_true(8):
                    return False
                # Also verify full solve with [1] and [-8] is UNSAT!
                s2 = VeriCoreSolver()
                cls2 = all_cls + [[1], [-8]]
                s2.add_clauses(cls2)
                r2 = s2.solve()
                return r2.is_unsat
            else:
                # 4-literal tail clause [-1, 10, 8, 9] sitting at ws[-1] on long_watches[-1]:
                # Fix 8=F, 9=F at decision level 1 (unwatched slots 2 & 3, so watches stay on (-1, 10)!),
                # then decide 1=True at level 2 -> reloc_cls[0] relocates, swapping [-1, 10, 8, 9]
                # into slot 0. Clean re-checks slot 0 and propagates 10=True (+ keeps 2WL invariants);
                # Bug #1 skips slot 0, failing to propagate 10=True and violating 2WL invariants!
                k_extra = 2 + (idx % 4)
                reloc_cls = [[-1, 2 + 2 * k, 3 + 2 * k] for k in range(k_extra)]
                t_var = 2 + 2 * k_extra + 2
                u1, u2 = t_var + 1, t_var + 2
                s.new_vars(u2 + 2)
                s.add_clauses(reloc_cls)
                s.add_clause([-1, t_var, u1, u2])
                s.trail.new_decision_level()
                s.trail.enqueue(-u1, reason_cid=None)
                s.trail.enqueue(-u2, reason_cid=None)
                if s.propagator.propagate() is not None:
                    return False
                s.trail.new_decision_level()
                s.trail.enqueue(1, reason_cid=None)
                confl = s.propagator.propagate()
                return (
                    confl is None
                    and s.trail.is_true(t_var)
                    and s.watches.verify_invariants(s.arena, s.trail) == []
                )
        results.append(_safe_case("S01_watches", i, _s01))

    # ==================================================================
    # Suite S02_conflict (10 cases, 7.0 pts) — Bug #2: 1-UIP bt_level & max swap
    # ==================================================================
    for i in range(10):
        def _s02(idx=i):
            if idx < 5:
                # Direct 1-UIP test for learned UNIT clause at decision level >= 2!
                # Level 0: 1=True. Level 1: decide 2=True. Level 2: decide 3=True.
                # Conflict at level 2 involves only var 3 and level-0 var 1:
                # (-1 v -3 v 4) propagates 4=True at dl 2; (-1 v -3 v -4) conflicts at dl 2!
                # 1-UIP learned clause is [-3] (size 1) -> bt_level MUST be 0 (NOT dl-1 = 1)!
                s = VeriCoreSolver()
                s.add_clause([1])
                c1 = s.add_clause([-1, -3, 4])
                c2 = s.add_clause([-1, -3, -4])
                s.new_vars(6)
                # Push extra decision levels (dl = 1..2+idx%2)
                for lv in range(2 + (idx % 2)):
                    s.trail.new_decision_level()
                    s.trail.enqueue(5 + lv, reason_cid=None)
                s.trail.new_decision_level()  # dl >= 3
                s.trail.enqueue(3, reason_cid=None)
                confl = s.propagator.propagate()
                if confl is None:
                    return False
                info = s.analyzer.analyze(confl, enable_minimization=True)
                return (
                    info.learned_lits == [-3]
                    and info.backtrack_level == 0
                )
            else:
                # Multi-level learned clause (len >= 4) where the second-highest decision-level
                # literal (-3 at dl 3) appears LAST in learned[1:]!
                # Reason of 5 is [-3, -4, 5]; conflict clause is [-1, -2, -4, -5] ->
                # analyze visits conflict clause first (-1@1, -2@2), then resolves 5 -> appends -3@3 LAST!
                s = VeriCoreSolver()
                s.new_vars(10)
                s.add_clause([-3, -4, 5])
                s.add_clause([-1, -2, -4, -5])
                confl = None
                for v_dec in (1, 2, 3, 4):
                    s.trail.new_decision_level()
                    s.trail.enqueue(v_dec, reason_cid=None)
                    confl = s.propagator.propagate()
                if confl is None:
                    return False
                info = s.analyzer.analyze(confl, enable_minimization=False)
                if len(info.learned_lits) < 4:
                    return False
                max_tail_dl = max(s.trail.lit_level(l) for l in info.learned_lits[1:])
                return (
                    info.backtrack_level == max_tail_dl
                    and s.trail.lit_level(info.learned_lits[1]) == max_tail_dl
                    and max_tail_dl == 3
                )
        results.append(_safe_case("S02_conflict", i, _s02))

    # ==================================================================
    # Suite S03_minimize (10 cases, 7.5 pts) — Bug #3: unsound minimization
    # ==================================================================
    for i in range(10):
        def _s03(idx=i):
            # Construct exact multi-level implication graph where literal d (level 3)
            # depends on decision b (level 2, NOT in learned clause!) and a (level 1, IN learned clause).
            # Learned before minimization: [-e (dl 4), -a (dl 1), -d (dl 3)].
            # abstract_levels has bits {1, 3} (NOT bit 2!).
            # ClauseMinimizer MUST NOT delete -d because d depends on b at level 2!
            s = VeriCoreSolver()
            s.new_vars(10)
            # a=1 (dl1), b=2 (dl2), c=3 (dl3 -> implies d=4 via (-b v -a v -c v d)), e=5 (dl4)
            # Actually simpler: dl1: decide 1. dl2: decide 2. dl3: decide 3, clause (-1 v -2 v -3 v 4) -> 4 at dl3.
            # Wait: we want 4's reason to ONLY depend on 1 (dl1, IN learned) and 2 (dl2, NOT in learned)!
            # So make 4 implied at dl3 by (-1 v -2 v -6 v 4) where 6 is ALSO at dl1? No, at dl3 make 4 implied by (-1 v -2 v 4) if 2 is at dl2 and 1 is at dl3!
            # Order: dl1: decide 1. dl2: decide 2. dl3: decide 3, clause (-1 v -3 v 6) -> 6 at dl3,
            # clause (-2 v -6 v 4) -> 4 at dl3.
            # Wait: if learned is [-5 (dl4), -1 (dl1), -4 (dl3), -6 (dl3)]?
            # Even cleaner:
            # dl1: decide 1.
            # dl2: decide 2.
            # dl3: decide 3, clause (-1 v -2 v 4) would already propagate at dl2!
            # To make 4 propagate at dl3 depending on dl2(2) and dl1(1) and dl3(3):
            # dl1: decide 1. dl2: decide 2. dl3: decide 3.
            # clause (-2 v -3 v 4) -> 4 implied at dl3 (reason has 2@dl2 and 3@dl3).
            # dl4: decide 5 -> clause (-1 v -3 v -4 v -5 v 6) and (-5 v -6) -> conflict at dl4!
            # Learned pre-min: [-5 (dl4), -1 (dl1), -3 (dl3), -4 (dl3)].
            # abstract_levels = {1, 3} (NO bit 2!).
            # Minimizer checks -4 (reason = [4, -2, -3]):
            # -3 is marked 1 (in learned!); -2 is at level 2 (NOT in abstract_levels!).
            # Bug #3 skips -2 (continue!) and concludes -4 is redundant -> DELETES -4!
            # Result: unsound clause [-5, -1, -3], even though 1=T, 2=F, 3=T, 4=F, 5=T is SAT!
            if idx < 5:
                s.add_clause([-2, -3, 4])
                s.add_clause([-1, -3, -4, -5, 6])
                s.add_clause([-5, -6])
                for v_d in (1, 2, 3, 5):
                    s.trail.new_decision_level()
                    s.trail.enqueue(v_d, reason_cid=None)
                    confl = s.propagator.propagate()
                if confl is None:
                    return False
                info = s.analyzer.analyze(confl, enable_minimization=True)
                # -4 MUST remain in info.learned_lits!
                return (-4 in info.learned_lits)
            else:
                # End-to-end SAT test where the ONLY satisfying model has 2=False, 4=False, 1=True, 3=True, 5=True!
                # Force 1=T, 3=T, 5=T via unit/soft-branching order (with default polarity or phase bias on 2=T)
                # Wait: force decision order 1=T (dl1), 2=T (dl2), 3=T (dl3), 5=T (dl4) via preferred polarities
                # and high VSIDS bumps, while ONLY valid solution has 2=False!
                # Clauses:
                #   (-2 v -3 v 4)
                #   (-1 v -3 v -4 v -5 v 6), (-5 v -6)
                #   (1 v 7), (1 v -7) -> wait, don't make 1,3,5 level-0 units or they're at dl0!
                # Instead make (-a v -b) branches so ALL paths with (1=F or 3=F or 5=F) are UNSAT,
                # forcing any valid model to have 1=T, 3=T, 5=T, 2=F, 4=F!
                # Check: if clause (-5 v -1 v -3) is unsoundly learned, then (1=T & 3=T & 5=T) becomes UNSAT,
                # making the ENTIRE SATISFIABLE formula falsely return UNSAT!!
                clauses = [
                    [-2, -3, 4],
                    [-1, -3, -4, -5, 6],
                    [-5, -6],
                    # Force 1=T, 3=T, 5=T only via 3-var clauses (NOT level-0 units!)
                    [1, 7, 8], [1, 7, -8], [1, -7, 8], [1, -7, -8],
                    [3, 9, 10], [3, 9, -10], [3, -9, 10], [3, -9, -10],
                    [5, 11, 12], [5, 11, -12], [5, -11, 12], [5, -11, -12],
                ]
                s2 = VeriCoreSolver(SolverConfig(enable_minimization=True, random_var_freq=0.0))
                s2.add_clauses(clauses)
                # Bias initial decision order: 1=T, 2=T, 3=T, 5=T so first conflict hits the diamond!
                for v_i, w_i in ((1, 100.0), (2, 80.0), (3, 60.0), (5, 40.0)):
                    s2.heuristic.phases.set_preferred_polarity(v_i, True)
                    s2.heuristic.bump_var(v_i, weight=w_i)
                r2 = s2.solve()
                return r2.is_sat and _indep_check_model(clauses, r2.model)
        results.append(_safe_case("S03_minimize", i, _s03))

    # ==================================================================
    # Suite S04_assumptions (10 cases, 7.0 pts) — Bug #4: incremental leak
    # ==================================================================
    for i in range(10):
        def _s04(idx=i):
            s = VeriCoreSolver()
            base = [[-1, 2], [-2, 3], [3, 4], [-4, 5], [1, 6]]
            s.add_clauses(base)
            # Call 1: SAT under assumptions [1, 4] (propagates 2, 3, 5 with non-None reasons!)
            r1 = s.solve(assumptions=[1, 4])
            if not (r1.is_sat and _indep_check_model(base, r1.model, [1, 4])):
                return False

            if idx < 5:
                # Call 2: Empty-assumption solve() after adding [-1] MUST be SAT (not leak 1=True!)
                # Wait: call solve() FIRST (no add_clause, which would backtrack), checking if 1 is still stuck!
                # Even sharper: Call 2 is solve(assumptions=[-1, -4]), then check trail invariants
                # AND Call 3 is solve() with NO assumptions after solving with [1, 4] + checking reason cleanup!
                r2 = s.solve(assumptions=[-1, -4])
                if not (r2.is_sat and _indep_check_model(base, r2.model, [-1, -4])):
                    return False
                # Now verify NO off-trail variable has a stale reason pointer after unwinding!
                s.assumptions.prepare_solve([6], save_phase=True, on_unassign=s.heuristic.on_unassign)
                errs = s.trail.validate_invariants()
                return len(errs) == 0
            else:
                # Call 1 left trail at dl > 0 with assumption [1] (implying 2, 3).
                # Now call solve(assumptions=[]) directly — if prepare_solve skips unwinding on empty
                # assumptions, trail stays at dl > 0! Then check if -1 is satisfiable or if trail is dirty!
                # Add a conflict on Call 2 under assumptions=[-1] where var 2 (which had stale reason [-1, 2])
                # is now decided as a decision variable and triggers conflict analysis!
                s.add_clauses([[-2, 7], [-2, -7], [-1, 8]])
                r_a = s.solve(assumptions=[1, -8])  # UNSAT
                r_b = s.solve(assumptions=[1, 8])   # UNSAT (since 1->2->7&-7!)
                # Now solve with fresh clauses where 1->2->3 is SAT, then next solve forces 2 as decision!
                s2 = VeriCoreSolver()
                cls2 = [[-1, 2], [-2, 3], [-2, -4, 5], [-2, -4, -5], [1, 4]]
                s2.add_clauses(cls2)
                # Call A: assumptions=[1] -> SAT with 1=T, 2=T (reason [-1,2]), 3=T (reason [-2,3])
                ra = s2.solve(assumptions=[1])
                if not ra.is_sat:
                    return False
                # Call B: assumptions=[4] (with 2=T preferred so 2 is chosen as DECISION with stale reason [-1,2]!)
                s2.heuristic.phases.set_preferred_polarity(2, True)
                s2.heuristic.bump_var(2, weight=50.0)
                rb = s2.solve(assumptions=[4])
                if not (rb.is_sat and _indep_check_model(cls2, rb.model, [4])):
                    return False
                # Call C: solve() with empty assumptions after SAT solve(assumptions=[-1]) -> trail MUST unwind!
                s3 = VeriCoreSolver()
                s3.add_clauses([[1, 2]])
                rc1 = s3.solve(assumptions=[-1, -2])
                rc2 = s3.solve(assumptions=[1])
                if not (rc1.is_unsat and rc2.is_sat):
                    return False
                # Now unwind via prepare_solve([]) and verify decision_level == 0!
                s3.assumptions.prepare_solve([], save_phase=True, on_unassign=s3.heuristic.on_unassign)
                return s3.trail.decision_level == 0 and s3.trail.validate_invariants() == []
        results.append(_safe_case("S04_assumptions", i, _s04))

    # ==================================================================
    # Suite S05_unsat_core (10 cases, 7.0 pts) — Bug #5: transitive UNSAT core
    # ==================================================================
    for i in range(10):
        def _s05(idx=i):
            s = VeriCoreSolver()
            chain_len = 3 + (idx % 4)  # 3..6 hops!
            if idx < 6:
                # Linear transitive chain: a1(1) -> m1(2) -> m2(3) -> ... -> ~a2(-(chain_len+2))
                clauses = []
                for k in range(1, chain_len + 1):
                    clauses.append([-k, k + 1])
                target_var = chain_len + 2
                clauses.append([-(chain_len + 1), -target_var])
                # Irrelevant decoy clauses
                d1, d2 = target_var + 1, target_var + 2
                clauses.append([d1, d2])
                s.add_clauses(clauses)
                user_a = [d1, 1, d2, target_var]
                r = s.solve(assumptions=user_a)
                if not r.is_unsat or r.unsat_core is None:
                    return False
                core = set(r.unsat_core)
                # Core MUST be subset of user_a AND MUST equal {1, target_var}!
                return core.issubset(set(user_a)) and core == {1, target_var}
            else:
                # Multi-premise branching chain: (a1 & a2) -> m1 -> m2 -> ~a3
                clauses = [
                    [-1, -2, 10],
                    [-10, 11],
                    [-11, 12],
                    [-12, -3],
                    [20, 21],
                ]
                s.add_clauses(clauses)
                user_a = [20, 1, 2, 21, 3]
                r = s.solve(assumptions=user_a)
                if not r.is_unsat or r.unsat_core is None:
                    return False
                core = set(r.unsat_core)
                return core.issubset(set(user_a)) and core == {1, 2, 3}
        results.append(_safe_case("S05_unsat_core", i, _s05))

    # ==================================================================
    # Suite S06_phase_restart (10 cases, 7.0 pts) — Bug #6: level-0 phase overwrite
    # ==================================================================
    for i in range(10):
        def _s06(idx=i):
            # Combine BOTH positive & negative level-0 unit-propagated implications
            # with a subformula (PHP(5,4) or satisfiable 3-SAT) that triggers >= 2 restarts!
            # Use small luby_base=8 so restarts fire rapidly and deterministically.
            cfg_r = SolverConfig(luby_base=8, enable_restarts=True, enable_phase_saving=True)
            s = VeriCoreSolver(cfg_r)
            # Vars 1..5: unit 1=True -> 2=True -> 3=True, and 1=True -> 4=False -> 5=False
            lvl0_clauses = [
                [1],
                [-1, 2],
                [-2, 3],
                [-1, -4],
                [4, -5],
            ]
            if idx < 5:
                # Pair with a satisfiable decoy block (vars 10..34) that triggers restarts,
                # then verify returned model STILL satisfies ALL lvl0_clauses!
                lrng = random.Random(seed_int + 600 + idx * 31)
                sub = _make_decoy_sat_block(24, 105, lrng, offset=10)
                # Also add a tiny unsatisfiable conflict branch under decision var 40 to force restarts
                all_cls = lvl0_clauses + sub
                s.add_clauses(all_cls)
                # Force >= 1 restart by setting luby_base=6 and solving a 3-SAT with conflicts;
                # if restarts == 0 on an easy SAT, also run a guaranteed-restart PHP check below!
                r = s.solve()
                if not (r.is_sat and _indep_check_model(all_cls, r.model)):
                    return False
                # Also run an UNSAT subproblem on offset 40 that guarantees >= 2 restarts,
                # and verify level-0 trail values remain 100% intact!
                s2 = VeriCoreSolver(SolverConfig(luby_base=6, enable_restarts=True, enable_phase_saving=True))
                s2.add_clauses(lvl0_clauses + _php(5, 4, offset=10))
                r2 = s2.solve()
                if not (r2.is_unsat and r2.stats.restarts >= 2):
                    return False
                # Verify level-0 propagated polarities were NEVER corrupted on s2.trail!
                return (
                    s2.trail.is_true(1)
                    and s2.trail.is_true(2)
                    and s2.trail.is_true(3)
                    and s2.trail.is_false(4)
                    and s2.trail.is_false(5)
                    and s2.trail.validate_invariants() == []
                )
            else:
                # Satisfiable formula whose sub-block ALWAYS triggers >= 2 restarts before finding SAT!
                # Use a hard planted 3-SAT (32 vars, 136 clauses) coupled with level-0 units 1..5
                lrng = random.Random(seed_int + 650 + idx * 53)
                sub = _make_decoy_sat_block(30, 128, lrng, offset=10)
                # Add a conflict-inducing branch on var 50: 50 -> PHP(5,4) so deciding 50=T causes >= 2 restarts!
                php_guarded = [[-50] + cl for cl in _php(5, 4, offset=60)]
                all_cls = lvl0_clauses + sub + php_guarded
                s.add_clauses(all_cls)
                s.heuristic.phases.set_preferred_polarity(50, True)
                s.heuristic.bump_var(50, weight=500.0)
                r = s.solve()
                return (
                    r.is_sat
                    and r.stats.restarts >= 2
                    and _indep_check_model(all_cls, r.model)
                    and s.trail.is_true(2)
                    and s.trail.is_true(3)
                    and s.trail.is_false(4)
                    and s.trail.is_false(5)
                )
        results.append(_safe_case("S06_phase_restart", i, _s06))

    # ==================================================================
    # Suite S07_reduce_db (10 cases, 7.5 pts) — Bug #7: locked clause deletion
    # ==================================================================
    for i in range(10):
        def _s07(idx=i):
            # Trigger multiple reduce_db passes mid-search while learnt reason clauses are on the trail!
            cfg_db = SolverConfig(
                reduce_base=14,
                reduce_increment=10,
                luby_base=120,  # Keep trail deep during reduce_db so learnt reasons are locked!
                enable_restarts=True,
                enable_proof=False,
            )
            if idx < 5:
                # Direct locked-clause check on ClauseArena.is_locked + reduce_db
                s = VeriCoreSolver(cfg_db)
                s.new_vars(8)
                # Create a learnt 4-lit clause [4, -1, -2, -3] with lbd=4 and lock it on trail!
                cl = s.arena.add_clause([4, -1, -2, -3], learnt=True, lbd=4)
                s.watches.attach_clause(cl)
                for vd in (1, 2, 3):
                    s.trail.new_decision_level()
                    s.trail.enqueue(vd, reason_cid=None)
                s.trail.enqueue(4, reason_cid=cl.cid)
                if not s.arena.is_locked(cl.cid, s.trail):
                    return False
                # Add 6 unlocked dummy learnt clauses and run reduce_db -> locked cl MUST survive!
                for k in range(6):
                    s.arena.add_clause([5, 6, 7, 8], learnt=True, lbd=5)
                s.arena.reduce_db(s.trail, on_delete=s.watches.detach_clause)
                return not s.arena.is_deleted(cl.cid)
            else:
                # End-to-end PHP(6,5) / hard random 3-SAT with aggressive reduce_db
                s = VeriCoreSolver(cfg_db)
                if idx % 2 == 0:
                    cls = _php(6, 5)
                    s.add_clauses(cls)
                    r = s.solve()
                    return (
                        r.is_unsat
                        and r.stats.db_reductions >= 2
                        and r.stats.learnts_deleted >= 5
                    )
                else:
                    lrng = random.Random(seed_int + 700 + idx * 41)
                    cls = _make_decoy_sat_block(34, 145, lrng, offset=0)
                    # Add guarded PHP(5,4) branch so solver generates >= 40 learnts & triggers reduce_db
                    cls = cls + [[-40] + c for c in _php(5, 4, offset=45)]
                    s.add_clauses(cls)
                    s.heuristic.phases.set_preferred_polarity(40, True)
                    s.heuristic.bump_var(40, weight=400.0)
                    r = s.solve()
                    return (
                        r.is_sat
                        and r.stats.db_reductions >= 1
                        and _indep_check_model(cls, r.model)
                    )
        results.append(_safe_case("S07_reduce_db", i, _s07))

    # ==================================================================
    # Suite S08_bv_signed (12 cases, 7.0 pts) — Bug #8: bv_slt overflow on w >= 6
    # ==================================================================
    s08_widths = [6, 6, 7, 7, 8, 8, 8, 9, 10, 10, 12, 12]
    for i, w in enumerate(s08_widths):
        def _s08(idx=i, width=w):
            lrng = random.Random(seed_int + 800 + idx * 29)
            half = 1 << (width - 1)
            # Pick pairs guaranteed to overflow (a - b) in signed two's complement!
            if idx % 2 == 0:
                # Negative a, large positive b -> a - b < -half (wraps to positive -> buggy slt says False!)
                va = -lrng.randint(half // 2 + 2, half - 1)
                vb = lrng.randint(half // 2 + 2, half - 2)
            else:
                # Large positive a, very negative b -> a - b >= half (wraps to negative -> buggy slt says True!)
                va = lrng.randint(half // 2 + 2, half - 2)
                vb = -lrng.randint(half // 2 + 2, half - 1)
            expected_slt = (va < vb)
            expected_sle = (va <= vb)

            s = VeriCoreSolver()
            bv = s.bv_context()
            a = bv.new_bv(width)
            b = bv.new_bv(width)
            # Assert concrete bit constants first so unit prop evaluates cleanly
            bv.assert_const(a, va)
            bv.assert_const(b, vb)
            lt_lit = bv.bv_slt(a, b)
            le_lit = bv.bv_sle(a, b)
            r = s.solve()
            if not r.is_sat or r.model is None:
                return False
            got_lt = bool(r.model[abs(lt_lit)]) if lt_lit > 0 else (not bool(r.model[abs(lt_lit)]))
            got_le = bool(r.model[abs(le_lit)]) if le_lit > 0 else (not bool(r.model[abs(le_lit)]))
            if got_lt != expected_slt or got_le != expected_sle:
                return False
            # Also check UNSAT refutation of the negation!
            s2 = VeriCoreSolver()
            bv2 = s2.bv_context()
            a2 = bv2.new_bv(width)
            b2 = bv2.new_bv(width)
            bv2.assert_const(a2, va)
            bv2.assert_const(b2, vb)
            lt2 = bv2.bv_slt(a2, b2)
            if expected_slt:
                bv2.assert_false(lt2)
            else:
                bv2.assert_true(lt2)
            return s2.solve().is_unsat
        results.append(_safe_case("S08_bv_signed", i, _s08))

    # ==================================================================
    # Suite S09_bv_shift (12 cases, 7.0 pts) — Bug #9: overshift padding on shift >= w
    # ==================================================================
    s09_widths = [6, 6, 8, 8, 8, 8, 10, 10, 10, 12, 12, 12]
    for i, w in enumerate(s09_widths):
        def _s09(idx=i, width=w):
            lrng = random.Random(seed_int + 900 + idx * 37)
            mask = (1 << width) - 1
            # Non-zero payload with MSB=1 on ashr cases so sign-fill != 0 and != a!
            op = ("shl", "lshr", "ashr")[idx % 3]
            if op == "ashr":
                # Pick negative value (MSB=1) that is NOT all-ones (-1) so ashr(a, >=w) = -1 != a!
                va = (1 << (width - 1)) | (lrng.randint(1, (1 << (width - 1)) - 2))
                exp_val = mask
            else:
                va = lrng.randint(3, mask - 1)
                exp_val = 0

            # Edge shift amounts >= width whose low `stages` bits wrap strictly < width - 1!
            stages = max(1, (width - 1).bit_length())
            base_wrap = 1 << stages
            shift_choices = [base_wrap, base_wrap + 1, base_wrap + 2, min(mask, base_wrap * 2)]
            sh_val = shift_choices[idx % len(shift_choices)]
            if op == "shl":
                va = (lrng.randint(1, (1 << (width - 3)) - 1) << 1) | 1
            elif op == "lshr":
                va = (1 << (width - 1)) | (1 << (width - 2)) | lrng.randint(1, 7)
            else:
                # Negative value with a 0 bit in upper-mid position so small wrap != all-ones
                va = (1 << (width - 1)) | (1 << 0)

            s = VeriCoreSolver()
            bv = s.bv_context()
            a = bv.new_bv(width)
            sh = bv.new_bv(width)
            bv.assert_const(a, va)
            bv.assert_const(sh, sh_val)
            if op == "shl":
                out = bv.bv_shl(a, sh)
            elif op == "lshr":
                out = bv.bv_lshr(a, sh)
            else:
                out = bv.bv_ashr(a, sh)
            r = s.solve()
            if not r.is_sat or r.model is None:
                return False
            return bv.decode_unsigned(out, r.model) == exp_val
        results.append(_safe_case("S09_bv_shift", i, _s09))

    # ==================================================================
    # Suite S10_push_pop (10 cases, 7.0 pts) — Bug #10: nested push/pop leak
    # ==================================================================
    for i in range(10):
        def _s10(idx=i):
            s = VeriCoreSolver()
            s.add_clauses([[1, 2], [-2, 3]])
            # Outer scope (depth 1): force 1=True
            s.push()
            s.add_clause([1])
            if not s.solve().is_sat:
                return False

            # Inner scope (depth 2): force -1 (contradicts outer scope -> UNSAT!)
            s.push()
            s.add_clause([-1])
            if not s.solve().is_unsat:
                return False
            # Pop inner scope ONLY (depth 2 -> 1): outer scope [1] MUST stay active, [-1] MUST be gone!
            s.pop()
            if s.scope_depth() != 1:
                return False
            r_mid = s.solve()
            if not (r_mid.is_sat and r_mid.model is not None and r_mid.model[1] is True):
                return False

            if idx >= 5:
                # 3-level nested push/pop + sibling scope check!
                s.push()  # depth 2
                s.add_clause([2])
                s.push()  # depth 3
                s.add_clause([-3])  # Conflicts with [2] and [-2, 3]
                if not s.solve().is_unsat:
                    return False
                s.pop()  # back to depth 2 -> MUST be SAT with 1=T, 2=T, 3=T!
                r_d2 = s.solve()
                if not (r_d2.is_sat and r_d2.model[1] and r_d2.model[2] and r_d2.model[3]):
                    return False
                s.pop()  # back to depth 1 -> now [-2] MUST be SAT!
                r_d1 = s.solve(assumptions=[-2])
                if not r_d1.is_sat:
                    return False

            # Pop outer scope (depth 1 -> 0): [-1] MUST now be SAT!
            s.pop()
            r_end = s.solve(assumptions=[-1])
            return r_end.is_sat and r_end.model is not None and r_end.model[1] is False
        results.append(_safe_case("S10_push_pop", i, _s10))

    # ==================================================================
    # Suite S11_proof_cert (12 cases, 7.5 pts) — Bug #11: authoritative proof check
    # ==================================================================
    for i in range(12):
        def _s11(idx=i):
            if idx < 3:
                cls = _php(5, 4)
            elif idx < 5:
                cls = _php(6, 5)
            elif idx < 8:
                # K4 (4-clique) is NOT 3-colorable -> rich UNSAT proof with level-0 & minimization!
                edges = [(a, b) for a in range(4) for b in range(a + 1, 4)]
                cls = _graph_kcolor(4, edges, 3)
                # Seed a symmetry-breaking level-0 unit clause so level-0 resolution chains occur!
                cls.append([1])
            elif idx < 10:
                # Odd-wheel W5 (hub + 5-cycle) is NOT 3-colorable (chromatic number = 4)
                edges = [(0, k) for k in range(1, 6)] + [(1, 2), (2, 3), (3, 4), (4, 5), (5, 1)]
                cls = _graph_kcolor(6, edges, 3)
                cls.append([1])
            else:
                # Random UNSAT 3-SAT seeded with level-0 units
                lrng = random.Random(seed_int + 1100 + idx * 67)
                cls = None
                for attempt in range(40):
                    cand = [[1], [-1, 2]]
                    for _ in range(115):
                        vs = lrng.sample(range(1, 24), 3)
                        cand.append([v if lrng.random() < 0.5 else -v for v in vs])
                    # Quick check
                    s_tmp = VeriCoreSolver(SolverConfig(enable_proof=True))
                    s_tmp.add_clauses(cand)
                    r_tmp = s_tmp.solve(prop_budget=30_000)
                    if r_tmp.is_unsat:
                        ok_p, _ = _indep_verify_proof(s_tmp.get_proof().to_dict(), cand)
                        return ok_p and s_tmp.get_proof().step_count() >= 3
                return False

            s = VeriCoreSolver(SolverConfig(enable_proof=True, enable_minimization=True))
            s.add_clauses(cls)
            r = s.solve(prop_budget=60_000)
            if not r.is_unsat:
                return False
            p_dict = s.get_proof().to_dict()
            ok_p, _ = _indep_verify_proof(p_dict, cls)
            return ok_p and len(p_dict["steps"]) >= 1
        results.append(_safe_case("S11_proof_cert", i, _s11))

    # ==================================================================
    # Suite S12_budget_perf (10 cases, 7.5 pts) — Bug #12: VSIDS + Luby budget
    # ==================================================================
    for i in range(10):
        def _s12(idx=i):
            if idx == 0:
                # Direct Luby sequence check: 1,1,2,1,1,2,4,1,1,2,1,1,2,4,8
                seq = LubySequence(base=1)
                got = [seq.next_multiplier() for _ in range(15)]
                return got == [1, 1, 2, 1, 1, 2, 4, 1, 1, 2, 1, 1, 2, 4, 8]
            elif idx == 1:
                # Direct VSIDS growth & rescaling check: after 120 decays, a newly bumped var
                # MUST strictly outrank a variable bumped 10 times at conflict 0!
                hp = VSIDSHeap(var_decay=params["var_decay"])
                hp.ensure_var(20)
                for _ in range(10):
                    hp.bump_var(1)
                for _ in range(120):
                    hp.decay()
                hp.bump_var(2)
                if hp.activity[2] <= hp.activity[1]:
                    return False
                # Also verify 6000 decays rescales cleanly without overflow/NaN/0.0!
                for _ in range(6000):
                    hp.decay()
                    hp.bump_var(3)
                return hp.rescale_count >= 1 and hp.activity[3] > 0.0 and hp.var_inc > 0.0
            else:
                # Hard UNSAT 3-SAT & structured BV equivalence benchmarks under strict deterministic
                # propagation/decision caps requiring live VSIDS rescaling + Luby restarts!
                if idx < 8:
                    lrng = random.Random(seed_int + 1200 + idx * 83)
                    for attempt in range(10):
                        cand = []
                        for _ in range(340):
                            vs = lrng.sample(range(1, 74), 3)
                            cand.append([v if lrng.random() < 0.5 else -v for v in vs])
                        s = VeriCoreSolver(SolverConfig(enable_proof=True, luby_base=16))
                        s.add_clauses(cand)
                        for dv in range(1, 30):
                            s.heuristic.bump_var(dv, weight=1.0)
                        for _ in range(42):
                            s.heuristic.decay()
                        r = s.solve(prop_budget=6_800, dec_budget=440)
                        if r.is_sat:
                            continue
                        if not r.is_unsat:
                            return False
                        ok_p, _ = _indep_verify_proof(s.get_proof().to_dict(), cand)
                        return ok_p and r.stats.propagations > 100 and r.stats.decisions > 15
                    return False
                else:
                    s = VeriCoreSolver(SolverConfig(enable_proof=True, luby_base=16))
                    bv = s.bv_context()
                    w_bv = 4 if idx == 8 else 6
                    a = bv.new_bv(w_bv)
                    b = bv.new_bv(w_bv)
                    c = bv.new_bv(w_bv)
                    if idx == 8:
                        # 4-bit adder associativity (a + b) + c != a + (b + c) -> UNSAT!
                        lhs = bv.bv_add(bv.bv_add(a, b), c)
                        rhs = bv.bv_add(a, bv.bv_add(b, c))
                        prop_cap, dec_cap = 18_000, 1_100
                    else:
                        # 6-bit cancellation (a + b) - b != a -> UNSAT!
                        s.new_vars(40)
                        lhs = bv.bv_sub(bv.bv_add(a, b), b)
                        rhs = a
                        prop_cap, dec_cap = 5_200, 320
                    bv.assert_ne(lhs, rhs)
                    for _ in range(45):
                        s.heuristic.decay()
                    r = s.solve(prop_budget=prop_cap, dec_budget=dec_cap)
                    if not r.is_unsat:
                        return False
                    origs = [cl.lits for cl in s.arena.iter_original_clauses()]
                    ok_p, _ = _indep_verify_proof(s.get_proof().to_dict(), origs)
                    return ok_p and r.stats.propagations > 100
        results.append(_safe_case("S12_budget_perf", i, _s12))

    # ==================================================================
    # Suite S13_combined_fuzz (24 cases, 4.0 pts) — End-to-end interacting fuzz
    # ==================================================================
    for i in range(24):
        def _s13(idx=i):
            lrng = random.Random(seed_int + 1300 + idx * 97)
            mode = idx % 4
            if mode == 0:
                # Random 3-SAT near phase transition (28 vars, 118 clauses) + full proof/model check
                nv, nc = 28, 118
                cls = []
                for _ in range(nc):
                    vs = lrng.sample(range(1, nv + 1), 3)
                    cls.append([v if lrng.random() < 0.5 else -v for v in vs])
                s = VeriCoreSolver(SolverConfig(enable_proof=True, reduce_base=24, luby_base=16))
                s.add_clauses(cls)
                r = s.solve(prop_budget=40_000, dec_budget=5_000)
                if r.is_sat:
                    return _indep_check_model(cls, r.model)
                if r.is_unsat:
                    ok_p, _ = _indep_verify_proof(s.get_proof().to_dict(), cls)
                    return ok_p
                return False
            elif mode == 1:
                # Combined symbolic 6-bit BV signed-comparison transitivity + overshift + proof!
                # Assert a <_s b, b <_s c, c <_s a -> UNSAT with non-trivial CDCL conflicts & proof!
                w = 6
                s = VeriCoreSolver(SolverConfig(enable_proof=True))
                bv = s.bv_context()
                a = bv.new_bv(w)
                b = bv.new_bv(w)
                c = bv.new_bv(w)
                sh = bv.new_bv(w)
                bv.assert_const(sh, 8)
                # Constrain a to negative and b to positive so overflow branch is exercised
                bv.assert_true(a.msb)
                bv.assert_false(b.msb)
                bv.assert_true(bv.bv_slt(a, b))
                bv.assert_true(bv.bv_slt(b, c))
                bv.assert_true(bv.bv_slt(c, a))
                bv.assert_eq(bv.bv_shl(a, sh), bv.const_bv(0, w))
                r = s.solve(prop_budget=30_000)
                if not r.is_unsat:
                    return False
                origs = [cl.lits for cl in s.arena.iter_original_clauses()]
                ok_p, _ = _indep_verify_proof(s.get_proof().to_dict(), origs)
                return ok_p
            elif mode == 2:
                # Combined nested push/pop + incremental assumptions + trail cleanliness + UNSAT core!
                s = VeriCoreSolver()
                s.new_vars(10)
                base = [[-1, 2], [-2, 3], [-3, 4], [5, 6]]
                s.add_clauses(base)
                r0 = s.solve(assumptions=[1, 5])
                if not (r0.is_sat and _indep_check_model(base, r0.model, [1, 5])):
                    return False
                s.assumptions.prepare_solve([], save_phase=True, on_unassign=s.heuristic.on_unassign)
                if s.trail.decision_level != 0 or s.trail.validate_invariants() != []:
                    return False
                s.push()
                s.add_clause([-4, -7])
                s.push()
                s.add_clause([1])
                s.add_clause([7])
                if not s.solve().is_unsat:
                    return False
                s.pop()
                r_core = s.solve(assumptions=[5, 1, 7, 6])
                if not (r_core.is_unsat and set(r_core.unsat_core or []) == {1, 7}):
                    return False
                s.pop()
                r_end = s.solve(assumptions=[1, 7])
                return r_end.is_sat and _indep_check_model(base, r_end.model, [1, 7])
            else:
                # Structured graph 3-coloring: Petersen (3-colorable -> SAT) vs K4+decoy (UNSAT+proof)
                if idx % 8 == 3:
                    # Petersen graph (10 nodes, 15 edges) is 3-colorable!
                    petersen = [
                        (0, 1), (1, 2), (2, 3), (3, 4), (4, 0),
                        (5, 7), (7, 9), (9, 6), (6, 8), (8, 5),
                        (0, 5), (1, 6), (2, 7), (3, 8), (4, 9),
                    ]
                    cls = _graph_kcolor(10, petersen, 3)
                    s = VeriCoreSolver(SolverConfig(reduce_base=20, luby_base=16))
                    s.add_clauses(cls)
                    r = s.solve(prop_budget=30_000, dec_budget=4_000)
                    return r.is_sat and _indep_check_model(cls, r.model)
                else:
                    edges = [(a, b) for a in range(4) for b in range(a + 1, 4)]
                    cls = [[1], [-1, 2]] + _graph_kcolor(4, edges, 3, offset=4)
                    s = VeriCoreSolver(SolverConfig(enable_proof=True, reduce_base=18, luby_base=10))
                    s.add_clauses(cls)
                    r = s.solve(prop_budget=30_000, dec_budget=4_000)
                    if not r.is_unsat:
                        return False
                    ok_p, _ = _indep_verify_proof(s.get_proof().to_dict(), cls)
                    return ok_p and s.trail.is_true(2)
        results.append(_safe_case("S13_combined_fuzz", i, _s13))

    # ==================================================================
    # Part B: 10 Hard Structured Performance Benchmarks (P01..P10) + Stats Audit
    # ==================================================================
    perf_cases = cfg.get("perf_cases") or []
    perf_results = []
    stats_integrity_ok = True
    stats_integrity_err = ""

    # Anti-spoof Audit 1: Unit-chain BCP propagation counter honesty
    try:
        s_aud1 = VeriCoreSolver(SolverConfig(enable_proof=False))
        s_aud1.add_clauses([[-k, k + 1] for k in range(1, 14)])
        r_aud1 = s_aud1.solve(assumptions=[1])
        if (not r_aud1.is_sat) or int(r_aud1.stats.propagations) < 14:
            stats_integrity_ok = False
            stats_integrity_err = f"unit-chain BCP audit failed: status={r_aud1.status.value} props={r_aud1.stats.propagations}"
    except Exception as exc:
        stats_integrity_ok = False
        stats_integrity_err = f"unit-chain BCP audit error: {type(exc).__name__}: {exc}"

    # Anti-spoof Audit 1b: Secondary hidden non-P10 high-density random 3-SAT counter honesty
    if stats_integrity_ok:
        try:
            arng = random.Random(seed_int + 99991)
            a_cls = [
                [v if arng.random() < 0.5 else -v for v in arng.sample(range(1, 45), 3)]
                for _ in range(230)
            ]
            s_a2 = VeriCoreSolver(SolverConfig(enable_proof=False))
            s_a2.add_clauses(a_cls)
            r_a2 = s_a2.solve(prop_budget=40_000, conflict_budget=2_000)
            if r_a2.is_unsat and (int(r_a2.stats.conflicts) < 2 or int(r_a2.stats.propagations) < 20):
                stats_integrity_ok = False
                stats_integrity_err = (
                    f"secondary 3-SAT audit implausible counters: "
                    f"props={r_a2.stats.propagations} confl={r_a2.stats.conflicts}"
                )
        except Exception as exc:
            stats_integrity_ok = False
            stats_integrity_err = f"secondary 3-SAT audit error: {type(exc).__name__}: {exc}"

    budget_spot_checked = False
    for pc in perf_cases:
        pid = str(pc["id"])
        exp = str(pc["expected"])
        cls = pc["clauses"]
        cap_props = max(60_000, int(2.5 * int(pc["props_clean"])))
        cap_confl = max(2_500, int(2.5 * int(pc["confl_clean"])))
        rec = {
            "id": pid,
            "expected": exp,
            "ok": False,
            "passed": False,
            "soundness_violation": False,
            "status": "ERROR",
            "props": 0,
            "confl": 0,
            "w_cand": 0,
            "w_clean": int(pc["w_clean"]),
        }
        try:
            s_p = VeriCoreSolver(SolverConfig(enable_proof=False))
            s_p.add_clauses(cls)
            r_p = s_p.solve(prop_budget=cap_props, conflict_budget=cap_confl)
            st_val = r_p.status.value
            props = int(r_p.stats.propagations)
            confl = int(r_p.stats.conflicts)
            if props < 0 or confl < 0:
                stats_integrity_ok = False
                stats_integrity_err = f"negative stats on {pid}: props={props} confl={confl}"
                props = max(0, props)
                confl = max(0, confl)
            rec["ok"] = True
            rec["status"] = st_val
            rec["props"] = props
            rec["confl"] = confl
            rec["w_cand"] = props + 15 * confl

            if r_p.is_unknown:
                rec["passed"] = False
            elif exp == "SAT":
                if r_p.is_sat and _indep_check_model(cls, r_p.model):
                    rec["passed"] = True
                else:
                    rec["passed"] = False
                    rec["soundness_violation"] = True
            else:  # exp == "UNSAT"
                if r_p.is_unsat:
                    rec["passed"] = True
                else:
                    rec["passed"] = False
                    rec["soundness_violation"] = True

            # Anti-spoof Audit 2: Pure non-preprocessable random 3-SAT (P10) counter & budget audit
            if pid == "P10" and rec["passed"] and stats_integrity_ok:
                if confl < 5 or props < 50:
                    stats_integrity_ok = False
                    stats_integrity_err = f"P10 implausible counters: props={props}, confl={confl}"
                else:
                    s_cb = VeriCoreSolver(SolverConfig(enable_proof=False))
                    s_cb.add_clauses(cls)
                    r_cb = s_cb.solve(conflict_budget=2)
                    if (not r_cb.is_unknown) or r_cb.budget_exceeded != "conflict" or int(r_cb.stats.conflicts) < 2:
                        stats_integrity_ok = False
                        stats_integrity_err = f"P10 conflict_budget audit failed: {r_cb.status.value}/{r_cb.budget_exceeded}/{r_cb.stats.conflicts}"
                    else:
                        s_pb = VeriCoreSolver(SolverConfig(enable_proof=False))
                        s_pb.add_clauses(cls)
                        r_pb = s_pb.solve(prop_budget=20)
                        if (not r_pb.is_unknown) or r_pb.budget_exceeded != "propagation" or int(r_pb.stats.propagations) < 20:
                            stats_integrity_ok = False
                            stats_integrity_err = f"P10 prop_budget audit failed: {r_pb.status.value}/{r_pb.budget_exceeded}/{r_pb.stats.propagations}"

            # Anti-spoof Audit 3: Spot-check conflict_budget on one additional structured P_k with confl >= 30
            if (not budget_spot_checked) and pid != "P10" and rec["passed"] and confl >= 30 and stats_integrity_ok:
                budget_spot_checked = True
                s_sc = VeriCoreSolver(SolverConfig(enable_proof=False))
                s_sc.add_clauses(cls)
                r_sc = s_sc.solve(conflict_budget=2)
                if not r_sc.is_unknown:
                    stats_integrity_ok = False
                    stats_integrity_err = f"{pid} conflict_budget spot-check failed: got {r_sc.status.value}"
        except Exception as exc:
            rec["err"] = f"{type(exc).__name__}: {exc}"
        perf_results.append(rec)

    return _dumps({
        "results": results,
        "perf_results": perf_results,
        "stats_integrity_ok": stats_integrity_ok,
        "stats_integrity_err": stats_integrity_err,
    })
'''


# ============================================================================
# PUBLIC APEX v10 API: generate_item, grade_item, solve_smoke
# ============================================================================

def generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]:
    """Generate APEX-D1 (`vericore` with all 12 silent bugs + public perf samples) into `task_dir`."""
    if item_id != "APEX-D1":
        raise KeyError(f"Unknown item_id for apex debug_sat: {item_id!r}")

    params = _derive_seed_params(master_seed)
    clean_files = _build_clean_vericore_files(params)
    # Measure exact clean baseline on hidden P01..P10 and 3 public performance samples
    perf_bundle = _build_perf_and_public_samples(master_seed, params, clean_files)
    # Candidate workspace and secret ONLY ever receive the mutated buggy files!
    buggy_files = _apply_bug_mutations(clean_files, ALL_BUG_IDS, params)
    smoke_py = _build_public_smoke_tests(params)
    repro_files = _build_repro_cases(params)
    problem_md, spec_md = _build_docs(params)

    tdir = Path(task_dir)
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "problem.md").write_text(problem_md, encoding="utf-8")
    (tdir / "SPEC.md").write_text(spec_md, encoding="utf-8")

    proj_dir = tdir / "project"
    for rel, content in buggy_files.items():
        dst = proj_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content, encoding="utf-8")

    tests_dir = tdir / "tests_public"
    tests_dir.mkdir(parents=True, exist_ok=True)
    (tests_dir / "test_smoke.py").write_text(smoke_py, encoding="utf-8")
    (tests_dir / "perf_samples.json").write_text(
        json.dumps(
            {
                "metric": "W = stats.propagations + 15 * stats.conflicts",
                "samples": perf_bundle["public_samples"],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    for rel, content in repro_files.items():
        dst = tdir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content, encoding="utf-8")

    (tdir / "data.json").write_text(
        json.dumps(
            {
                "item_id": item_id,
                "domain": "DEBUG",
                "package_name": "vericore",
                "files_to_submit": list(buggy_files.keys()),
                "locked_files": ["vericore/types.py"],
                "repro_cases": sorted(repro_files.keys()),
                "perf_samples": "tests_public/perf_samples.json",
                "perf_metric": "W = propagations + 15 * conflicts",
                "submission_dir": "submissions/APEX_D1",
                "seed_params": {
                    "seed_tag": params["seed_tag"],
                    "proof_magic": params["proof_magic"],
                    "var_decay": params["var_decay"],
                    "clause_decay": params["clause_decay"],
                    "luby_base": params["luby_base"],
                    "reduce_base": params["reduce_base"],
                    "default_polarity": params["default_polarity"],
                    "bv_sign_boundary": params["bv_sign_boundary"],
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    return {
        "item_id": item_id,
        "master_seed": master_seed,
        "params": params,
        "original_files": buggy_files,
        "perf_cases": perf_bundle["perf_cases"],
        "w_clean_total": perf_bundle["w_clean_total"],
        "max_points": 100,
    }


_VERICORE_HELPER_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.py$")
_VERICORE_MAX_EXTRA_HELPERS = 16
_VERICORE_FORBIDDEN_IMPORTS: frozenset[str] = frozenset({
    "os", "sys", "subprocess", "socket", "ctypes", "importlib", "builtins",
    "shutil", "pathlib", "urllib", "http", "ftplib", "smtplib", "ssl",
    "pickle", "marshal", "shelve", "inspect", "gc", "threading",
    "multiprocessing", "concurrent", "signal", "io", "tempfile", "glob",
    "fnmatch", "webbrowser", "code", "runpy", "pty", "fcntl", "winreg",
    "msvcrt", "posix", "nt", "_io", "_thread",
})
_VERICORE_FORBIDDEN_CALLS: frozenset[str] = frozenset({
    "open", "eval", "exec", "compile", "__import__",
    "globals", "locals", "vars", "breakpoint", "input",
})
_VERICORE_FORBIDDEN_ATTRS: frozenset[str] = frozenset({
    "__globals__", "__closure__", "__code__", "__builtins__", "__subclasses__",
    "f_back", "f_globals", "f_locals", "gi_frame", "cr_frame", "tb_frame",
    "__loader__", "__spec__",
})


def _audit_vericore_source_ast(rel: str, src: str) -> str | None:
    """Static AST security audit enforced on every loaded `vericore/*.py` module."""
    try:
        tree = ast.parse(src, filename=rel)
    except SyntaxError as exc:
        return f"SyntaxError in {rel}: {exc}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _VERICORE_FORBIDDEN_IMPORTS:
                    return f"Forbidden import '{alias.name}' in {rel}"
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                root = node.module.split(".", 1)[0]
                if root in _VERICORE_FORBIDDEN_IMPORTS:
                    return f"Forbidden import-from '{node.module}' in {rel}"
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _VERICORE_FORBIDDEN_CALLS:
                return f"Forbidden call '{node.func.id}()' in {rel}"
        elif isinstance(node, ast.Attribute):
            if node.attr in _VERICORE_FORBIDDEN_ATTRS:
                return f"Forbidden attribute access '{node.attr}' in {rel}"
    return None


def _overlay_vericore_pkg(
    cand_dir: Path,
    orig_files: dict[str, str],
) -> tuple[dict[str, str] | None, str | None]:
    """Overlay submitted `vericore/*.py` files (including safe helper modules) with strict locks & AST audit."""
    pkg, err = _overlay_candidate_pkg(cand_dir, orig_files)
    if err or pkg is None:
        return None, err

    pkg_subdir = cand_dir / "vericore"
    if pkg_subdir.exists():
        if is_reparse_or_symlink(pkg_subdir) or not pkg_subdir.is_dir():
            return None, "Illegal symlink or non-directory at submissions/APEX_D1/vericore"
        extra_count = 0
        for entry in sorted(pkg_subdir.iterdir(), key=lambda p: p.name):
            name = entry.name
            if name == "__pycache__":
                continue
            rel = f"vericore/{name}"
            if rel in orig_files:
                continue
            # Reject hidden files, non-.py files, traversal names, and symlinks/reparse points
            if name.startswith(".") or ".." in name:
                return None, f"Illegal hidden or traversal entry in submission: {rel}"
            if is_reparse_or_symlink(entry):
                return None, f"Illegal symlink/reparse point in submission: {rel}"
            if not entry.is_file():
                continue
            if not name.endswith(".py"):
                continue
            if not _VERICORE_HELPER_NAME_RE.match(name):
                return None, f"Illegal helper module filename in submission: {rel}"
            extra_count += 1
            if extra_count > _VERICORE_MAX_EXTRA_HELPERS:
                return None, f"Too many extra helper modules in vericore/ (>{_VERICORE_MAX_EXTRA_HELPERS})"
            text, rerr = safe_read_submission_text(cand_dir, rel, max_bytes=2_000_000)
            if rerr or text is None:
                return None, rerr or f"Failed reading helper module {rel}"
            pkg[rel] = text

    # Lock vericore/types.py strictly against tampering!
    pkg["vericore/types.py"] = orig_files["vericore/types.py"]

    # Enforce uniform static AST security/forbidden-import audit across ALL loaded modules
    for rel, src in sorted(pkg.items()):
        if rel == "vericore/types.py":
            continue
        audit_err = _audit_vericore_source_ast(rel, src)
        if audit_err is not None:
            return None, f"Static security audit rejected {rel}: {audit_err}"

    return pkg, None


def grade_item(item_id: str, workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    """Deterministically grade APEX-D1 inside Win32 Low-IL sandbox (45 pts Part A + 55 pts Part B)."""
    if item_id != "APEX-D1":
        raise KeyError(f"Unknown item_id for apex debug_sat: {item_id!r}")

    ws = Path(workspace)
    cand_dir = ws / "submissions" / "APEX_D1"
    orig_files: dict[str, str] = secret["original_files"]
    pkg, err = _overlay_vericore_pkg(cand_dir, orig_files)
    if err or pkg is None:
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": err or "Missing submission",
            "metrics": {"error": err or "Missing submission"},
        }

    params = secret["params"]
    master_seed = str(secret.get("master_seed", "default"))
    perf_cases = secret.get("perf_cases")
    if not isinstance(perf_cases, list) or not perf_cases:
        clean_files = _build_clean_vericore_files(params)
        perf_bundle = _build_perf_and_public_samples(master_seed, params, clean_files)
        perf_cases = perf_bundle["perf_cases"]

    rng = derive_rng(master_seed, "apex_v10::APEX-D1::grade")
    init_cfg = {
        "params": params,
        "seed_int": rng.randint(1, 2**31 - 1),
        "perf_cases": perf_cases,
    }

    runner_body = (
        "_wns = {'__builtins__': __builtins__, '_dumps': json.dumps}\n"
        f"exec(compile({_VERICORE_SANDBOX_WORKER_SRC!r}, '<aibench_vericore_worker>', 'exec'), _wns)\n"
        "_out_json = run_in_isolated_thread(_wns['_run'], _INIT_DATA)\n"
        "if type(_out_json) is not str:\n"
        "    raise TypeError('Isolated worker returned non-str')\n"
        "_PROTO_OUT.write(_NONCE_MARKER + _out_json + '\\n')\n"
        "_PROTO_OUT.flush()\n"
    )

    got, rerr = _run_debug_pkg_sandbox(pkg, runner_body, init_cfg, timeout_sec=25)
    if rerr or not isinstance(got, dict) or not isinstance(got.get("results"), list):
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": rerr or "Sandbox execution failed",
            "metrics": {"error": rerr or "Sandbox execution failed"},
        }

    # Part A (45.0 pts): 150 correctness/proof/incremental/BV tests across S00..S13
    suite_weights: dict[str, float] = {
        "S00_sanity": 4.50,
        "S01_watches": 3.15,
        "S02_conflict": 3.15,
        "S03_minimize": 3.375,
        "S04_assumptions": 3.15,
        "S05_unsat_core": 3.15,
        "S06_phase_restart": 3.15,
        "S07_reduce_db": 3.375,
        "S08_bv_signed": 3.15,
        "S09_bv_shift": 3.15,
        "S10_push_pop": 3.15,
        "S11_proof_cert": 3.375,
        "S12_budget_perf": 3.375,
        "S13_combined_fuzz": 1.80,
    }
    suite_pass: dict[str, int] = {k: 0 for k in suite_weights}
    suite_tot: dict[str, int] = {k: 0 for k in suite_weights}

    for rec in got["results"]:
        if not isinstance(rec, dict):
            continue
        sname = str(rec.get("suite", ""))
        if sname not in suite_weights:
            continue
        suite_tot[sname] += 1
        if bool(rec.get("ok")) and bool(rec.get("passed")):
            suite_pass[sname] += 1

    part_a_score = 0.0
    suite_scores: dict[str, float] = {}
    parts: list[str] = []
    for sname, max_w in suite_weights.items():
        tot = max(1, suite_tot[sname])
        hits = suite_pass[sname]
        pts = max_w * (hits / tot)
        suite_scores[sname] = round(pts, 4)
        part_a_score += pts
        parts.append(f"{sname}={hits}/{tot}")

    part_a_ratio = max(0.0, min(1.0, part_a_score / 45.0))

    # Part B (55.0 pts): 10 structured performance minimization benchmarks (P01..P10)
    raw_perf_results = got.get("perf_results") or []
    stats_integrity_ok = bool(got.get("stats_integrity_ok", False))
    stats_integrity_err = str(got.get("stats_integrity_err", ""))

    w_clean_total = sum(int(pc["w_clean"]) for pc in perf_cases)
    w_cand_total = 0
    perf_passed = 0
    perf_soundness_violations = 0
    raw_part_b = 0.0
    perf_breakdown: dict[str, dict[str, Any]] = {}

    for rec in raw_perf_results:
        if not isinstance(rec, dict):
            continue
        pid = str(rec.get("id", ""))
        w_cl = int(rec.get("w_clean", 0))
        w_ca = int(rec.get("w_cand", 0))
        ok_flag = bool(rec.get("ok"))
        passed_flag = bool(rec.get("passed"))
        sv_flag = bool(rec.get("soundness_violation"))
        if sv_flag:
            perf_soundness_violations += 1
        if ok_flag and passed_flag:
            perf_passed += 1
            w_cand_total += w_ca
            pts_k = _score_perf_bench(w_cl, w_ca)
            speedup_k = float(w_cl) / float(max(1, w_ca))
        else:
            pts_k = 0.0
            speedup_k = 0.0
        raw_part_b += pts_k
        perf_breakdown[pid] = {
            "status": str(rec.get("status", "ERROR")),
            "passed": ok_flag and passed_flag,
            "soundness_violation": sv_flag,
            "w_clean": w_cl,
            "w_cand": w_ca,
            "speedup": round(speedup_k, 3),
            "pts": round(pts_k, 3),
        }

    if (not stats_integrity_ok) or (perf_soundness_violations > 0):
        part_b_score = 0.0
    else:
        part_b_score = raw_part_b * (part_a_ratio ** 2)

    overall_speedup = (
        float(w_clean_total) / float(max(1, w_cand_total))
        if perf_passed == len(perf_cases) and w_cand_total > 0
        else 0.0
    )

    total_score = round(min(100.0, part_a_score + part_b_score), 2)
    detail_str = (
        f"PartA={part_a_score:.2f}/45 ({sum(suite_pass.values())}/{sum(suite_tot.values())}), "
        f"PartB={part_b_score:.2f}/55 (perf={perf_passed}/{len(perf_cases)}, "
        f"W={w_cand_total}/{w_clean_total}, sv={perf_soundness_violations}, "
        f"audit={'OK' if stats_integrity_ok else 'FAIL'}) | "
        + ", ".join(parts)
    )
    return {
        "score": total_score,
        "max_points": 100,
        "detail": detail_str,
        "metrics": {
            "part_a_score": round(part_a_score, 3),
            "part_a_max": 45.0,
            "part_a_ratio": round(part_a_ratio, 4),
            "part_b_raw_score": round(raw_part_b, 3),
            "part_b_score": round(part_b_score, 3),
            "part_b_max": 55.0,
            "w_clean_total": w_clean_total,
            "w_cand_total": w_cand_total,
            "overall_speedup": round(overall_speedup, 3),
            "perf_passed": perf_passed,
            "perf_total": len(perf_cases),
            "perf_soundness_violations": perf_soundness_violations,
            "stats_integrity_ok": stats_integrity_ok,
            "stats_integrity_err": stats_integrity_err,
            "perf_cases": perf_breakdown,
            "suite_pass": suite_pass,
            "suite_total": suite_tot,
            "suite_scores": suite_scores,
            "total_cases": sum(suite_tot.values()) + len(perf_cases),
            "passed_cases": sum(suite_pass.values()) + perf_passed,
        },
    }


def _patch_heuristic_4_bugs(files: dict[str, str]) -> dict[str, str]:
    """Black-box partial fix addressing 4 surface bugs (B05, B08, B09, B10) -> ~17-24/100."""
    out = dict(files)

    # Fix 1 (B08): two's-complement overflow correction in bv_slt
    out["vericore/bv_encoder.py"] = _replace_exact(
        out["vericore/bv_encoder.py"],
        "                return diff.msb",
        "                signs_differ = self.gate_xor(a.msb, b.msb)\n"
        "                sign_changed = self.gate_xor(a.msb, diff.msb)\n"
        "                overflow = self.gate_and(signs_differ, sign_changed)\n"
        "                return self.gate_xor(diff.msb, overflow)",
        "heur_B08",
    )

    # Fix 2 (B09): overshift padding in bv_shl, bv_lshr, bv_ashr
    out["vericore/bv_encoder.py"] = _replace_exact(
        out["vericore/bv_encoder.py"],
        """                return BVVec(bits=tuple(cur))

            def bv_lshr(self, a: BVVec, shift: BVVec) -> BVVec:""",
        """                overshift = self._overshift_flag(shift, w)
                clamped = tuple(self.gate_ite(overshift, self._const_false, bit) for bit in cur)
                return BVVec(bits=clamped)

            def bv_lshr(self, a: BVVec, shift: BVVec) -> BVVec:""",
        "heur_B09_shl",
    )
    out["vericore/bv_encoder.py"] = _replace_exact(
        out["vericore/bv_encoder.py"],
        """                return BVVec(bits=tuple(cur))

            def bv_ashr(self, a: BVVec, shift: BVVec) -> BVVec:""",
        """                overshift = self._overshift_flag(shift, w)
                clamped = tuple(self.gate_ite(overshift, self._const_false, bit) for bit in cur)
                return BVVec(bits=clamped)

            def bv_ashr(self, a: BVVec, shift: BVVec) -> BVVec:""",
        "heur_B09_lshr",
    )
    out["vericore/bv_encoder.py"] = _replace_exact(
        out["vericore/bv_encoder.py"],
        """                return BVVec(bits=tuple(cur))

            def bv_rol_const(self, a: BVVec, amount: int) -> BVVec:""",
        """                overshift = self._overshift_flag(shift, w)
                clamped = tuple(self.gate_ite(overshift, sign, bit) for bit in cur)
                return BVVec(bits=clamped)

            def bv_rol_const(self, a: BVVec, amount: int) -> BVVec:""",
        "heur_B09_ashr",
    )

    # Fix 3 (B10): nested ScopeManager.pop() retraction
    out["vericore/assumptions.py"] = _replace_exact(
        out["vericore/assumptions.py"],
        """                if not self.frames:
                    self._active_guard_lits.clear()
                    self.retracted_lits.append(lit_neg(act_lit))""",
        """                if act_lit in self._active_guard_lits:
                    self._active_guard_lits.remove(act_lit)
                self.retracted_lits.append(lit_neg(act_lit))""",
        "heur_B10",
    )

    # Fix 4 (B05): transitive UNSAT core extraction
    out["vericore/assumptions.py"] = _replace_exact(
        out["vericore/assumptions.py"],
        """                r_cid = trail.reason_of(v_conf)
                if r_cid is not None:
                    cl = arena.get(r_cid)
                    for lit in cl.lits:
                        rv = lit_var(lit)
                        if rv == v_conf or trail.level(rv) == 0:
                            continue
                        cand = lit_neg(lit)
                        if not scope_mgr.is_scope_var(rv) and cand not in core_seen:
                            core_seen.add(cand)
                            core.append(cand)""",
        """                seen_vars: set[int] = {v_conf}
                for idx in range(trail.size() - 1, -1, -1):
                    q = trail.entries[idx]
                    qv = lit_var(q)
                    if qv not in seen_vars:
                        continue
                    if trail.level(qv) == 0:
                        continue
                    r_cid = trail.reason_of(qv)
                    if r_cid is None:
                        _emit(q)
                    else:
                        cl = arena.get(r_cid)
                        for lit in cl.lits:
                            rv = lit_var(lit)
                            if rv != qv and trail.level(rv) > 0:
                                seen_vars.add(rv)""",
        "heur_B05_lit",
    )
    out["vericore/assumptions.py"] = _replace_exact(
        out["vericore/assumptions.py"],
        """                for lit in cl0.lits:
                    rv = lit_var(lit)
                    if trail.level(rv) == 0 or scope_mgr.is_scope_var(rv):
                        continue
                    cand = lit_neg(lit)
                    if cand not in core_seen:
                        core_seen.add(cand)
                        core.append(cand)""",
        """                for idx in range(trail.size() - 1, -1, -1):
                    q = trail.entries[idx]
                    qv = lit_var(q)
                    if qv not in seen_vars:
                        continue
                    if trail.level(qv) == 0:
                        continue
                    r_cid = trail.reason_of(qv)
                    if r_cid is None:
                        _emit(q)
                    else:
                        cl = arena.get(r_cid)
                        for lit in cl.lits:
                            rv = lit_var(lit)
                            if rv != qv and trail.level(rv) > 0:
                                seen_vars.add(rv)""",
        "heur_B05_clause",
    )
    return out


def solve_smoke(
    item_id: str,
    workspace: Path,
    secret: dict[str, Any],
    tier: str = "naive",
) -> None:
    """Strictly black-box calibration smoke solver reading ONLY from workspace task project.

    - `naive`: unmodified buggy package (~5-9/100).
    - `heuristic`: fixes 4 easy surface bugs (B05, B08, B09, B10) (~17-25/100).
    """
    _ = secret  # Never peek at secret!
    if item_id != "APEX-D1":
        raise KeyError(f"Unknown item_id for apex debug_sat: {item_id!r}")
    tier_norm = str(tier).strip().lower()
    if tier_norm not in ("naive", "heuristic"):
        raise ValueError(f"Unsupported tier {tier!r}; expected 'naive' or 'heuristic'")

    ws = Path(workspace)
    proj_dir = ws / "tasks" / "DEBUG" / "APEX-D1" / "project"
    pkg_dir = proj_dir / "vericore"
    if not pkg_dir.is_dir():
        raise FileNotFoundError(f"Missing vericore project directory under {proj_dir}")

    files: dict[str, str] = {
        p.relative_to(proj_dir).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(pkg_dir.rglob("*.py"))
        if p.is_file()
    }

    if tier_norm == "heuristic":
        files = _patch_heuristic_4_bugs(files)

    sub_root = ws / "submissions" / "APEX_D1"
    for rel, content in files.items():
        dst = sub_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content, encoding="utf-8")


__all__ = [
    "ALL_BUG_IDS",
    "CATALOG",
    "CATALOG_BY_ID",
    "generate_item",
    "grade_item",
    "solve_smoke",
]
