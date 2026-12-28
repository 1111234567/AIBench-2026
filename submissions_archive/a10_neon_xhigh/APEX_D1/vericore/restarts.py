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
        self.trail_ema = SlidingEMA(alpha=0.0002)
        self.enable_blocking: bool = False

        self.conflicts_since_restart: int = 0
        self.next_restart_limit: int = self.luby.next_limit()
        self.reduce_threshold: int = max(8, int(reduce_base))
        self.reduce_increment: int = max(8, int(reduce_increment))
        self.conflicts_since_reduce: int = 0
        self.total_restarts: int = 0
        self.total_reductions: int = 0

    def record_conflict(self, lbd: int, trail_size: int | None = None) -> None:
        self.conflicts_since_restart += 1
        self.conflicts_since_reduce += 1
        self.fast_lbd.update(float(lbd))
        self.slow_lbd.update(float(lbd))
        if trail_size is not None:
            self.trail_ema.update(float(trail_size))

    def should_restart(self, trail_size: int | None = None) -> bool:
        if not self.enable_restarts:
            return False
        if (
            self.enable_blocking
            and trail_size is not None
            and self.trail_ema.count >= 50
            and trail_size > 1.4 * self.trail_ema.value
            and self.conflicts_since_restart < max(64, self.next_restart_limit * 2)
        ):
            return False
        if self.conflicts_since_restart >= self.next_restart_limit:
            return True
        if (
            self.enable_ema_restarts
            and self.conflicts_since_restart >= 16
            and self.slow_lbd.count >= 32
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
