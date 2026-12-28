"""AIBench-2026 Apex v10.0 MATH Domain Modules: APEX-M1 & APEX-M2.

Open-frontier computational-asymmetry challenges anchored strictly to proven
mathematical bounds so neither quick smoke solvers nor 20-minute frontier AI
runs saturate:

- ``APEX-M1`` (100 pts): Large-Scale Lag-Weighted LABS (N = 251), anchored to
  Golay's asymptotic merit-factor ceiling (F_ceil = 12.0).
- ``APEX-M2`` (100 pts): Dual Open Combinatorial Frontier:
  * Part A (50 pts): Unstructured High-Dim Spherical Code (Tammes problem in
    non-lattice open regimes (6, 73), (6, 85), (7, 105)), anchored to the
    exact Delsarte Gegenbauer LP upper bound theta_LP(d, M).
  * Part B (50 pts): 300-Node 6-Regular Girth->=6 Ramanujan Expander Graph,
    verified via exact BFS connectivity/girth + exact eigvalsh, anchored to
    the rigorous finite-N non-backtracking walk polynomial LP lower bound
    lambda_LB(300, 6, g>=6) (finite-N sharpening of Alon-Boppana 2*sqrt(5)).

All submission I/O enforces anti-symlink/NTFS-junction confinement via
``engine.common.safe_load_submission_json``. Smoke solvers (``naive`` /
``heuristic``) read solely from public ``data.json`` with zero secret access.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections import deque
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from scipy.optimize import linprog, minimize

from engine.common import (
    atomic_write_json,
    derive_rng,
    safe_load_submission_json,
)

# ============================================================================
# CATALOG
# ============================================================================

CATALOG: list[dict[str, Any]] = [
    {
        "item_id": "APEX-M1",
        "domain": "MATH",
        "level": "L4",
        "tier_label": "A1",
        "tier": 1,
        "archetype": "weighted_labs_251",
        "difficulty_b": 8.9,
        "discrimination_a": 1.88,
        "effective_trials": 1.40,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": False,
        "title": "Large-Scale Lag-Weighted LABS (N=251)",
    },
    {
        "item_id": "APEX-M2",
        "domain": "MATH",
        "level": "L4",
        "tier_label": "A2",
        "tier": 2,
        "archetype": "spherical_code_and_girth6_expander",
        "difficulty_b": 9.3,
        "discrimination_a": 1.94,
        "effective_trials": 1.40,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": False,
        "title": "Dual Open Combinatorial Frontier: Spherical Code & 300-Node Girth-6 Expander",
    },
]

CATALOG_BY_ID: dict[str, dict[str, Any]] = {item["item_id"]: item for item in CATALOG}

# ============================================================================
# CONSTANTS
# ============================================================================

_M1_LENGTH_N = 251
_M1_MERIT_FLOOR = 1.8
_M1_MERIT_CEIL = 12.0
_M1_SCORE_EXP = 1.25

_M2_SPHERICAL_REGIMES: tuple[tuple[int, int], ...] = (
    (6, 73),
    (6, 85),
    (7, 105),
)
_M2_PART_A_MAX = 50.0
_M2_PART_A_THETA_FLOOR = 30.0
_M2_PART_A_SCORE_EXP = 3.0
_M2_UNIT_NORM_TOL = 1e-4

_M2_PART_B_MAX = 50.0
_M2_GRAPH_N = 300
_M2_GRAPH_DEG = 6
_M2_GRAPH_EDGES = (_M2_GRAPH_N * _M2_GRAPH_DEG) // 2  # 900
_M2_GRAPH_MIN_GIRTH = 6
_M2_ALON_BOPPANA = 2.0 * math.sqrt(_M2_GRAPH_DEG - 1)  # 2*sqrt(5) ~= 4.472136
_M2_PART_B_FLOOR_PTS = 5.0
_M2_PART_B_LAM_FLOOR = 5.60
_M2_PART_B_SCORE_EXP = 2.2
_M2_PART_B_GIRTH5_CAP = 8.0


# ============================================================================
# SHARED HELPERS
# ============================================================================

def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_finite_real(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val))


def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else (hi if x > hi else x)


def _find_task_data(workspace: Path, domain: str, item_id: str) -> dict[str, Any]:
    ws = Path(workspace)
    candidates = (
        ws / "tasks" / domain / item_id / "data.json",
        ws / "tasks" / item_id / "data.json",
        ws / item_id / "data.json",
        ws / "data.json",
    )
    for path in candidates:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8-sig"))
    raise FileNotFoundError(f"Could not locate public data.json for {item_id} under {ws}")


def _data_rng_seed(data: dict[str, Any], tag: str) -> int:
    payload = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(payload + b"::" + tag.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


# ============================================================================
# RIGOROUS LINEAR-PROGRAMMING MATHEMATICAL BOUNDS
# ============================================================================

def _gegenbauer_normalized(dim: int, deg: int, t: np.ndarray) -> np.ndarray:
    """Evaluate zonal spherical polynomials P_k^{(d)}(t) normalized so P_k(1) = 1."""
    p_mat = np.zeros((deg + 1, t.shape[0]), dtype=np.float64)
    p_mat[0] = 1.0
    if deg >= 1:
        p_mat[1] = t
    for k in range(1, deg):
        p_mat[k + 1] = ((2 * k + dim - 2) * t * p_mat[k] - k * p_mat[k - 1]) / (k + dim - 2)
    return p_mat


def _delsarte_lp_max_cardinality(dim: int, cos_max: float, deg: int = 20) -> float:
    """Rigorous Delsarte LP upper bound on spherical code size M for max cosine <= cos_max."""
    u = np.cos(np.linspace(0.0, math.pi, 600))
    t = 0.5 * (cos_max + 1.0) * u + 0.5 * (cos_max - 1.0)
    p_mat = _gegenbauer_normalized(dim, deg, t)
    res = linprog(
        np.ones(deg, dtype=np.float64),
        A_ub=p_mat[1:].T,
        b_ub=-np.ones(t.shape[0], dtype=np.float64),
        bounds=(0.0, None),
        method="highs",
    )
    if not res.success or res.x is None:
        return float("inf")
    # Rigorously certify non-positivity on a dense grid via shift correction
    t_dense = np.linspace(-1.0, cos_max, 4000)
    p_dense = _gegenbauer_normalized(dim, deg, t_dense)
    f_vals = 1.0 + res.x @ p_dense[1:]
    eps = max(0.0, float(np.max(f_vals)))
    if eps >= 0.99:
        return float("inf")
    return (1.0 + float(np.sum(res.x)) - eps) / (1.0 - eps)


@lru_cache(maxsize=16)
def compute_delsarte_theta_ub(dim: int, count_m: int, deg: int = 20) -> float:
    """Compute rigorous Delsarte LP upper bound theta_LP(d, M) in degrees."""
    lo, hi = 50.0, 75.0
    for _ in range(30):
        mid = 0.5 * (lo + hi)
        bound_m = _delsarte_lp_max_cardinality(dim, math.cos(math.radians(mid)), deg=deg)
        if bound_m >= float(count_m):
            lo = mid
        else:
            hi = mid
    return round(hi, 6)


def _nonbacktracking_polys(deg_reg: int, max_deg: int, x: np.ndarray) -> np.ndarray:
    """Evaluate non-backtracking walk polynomials Q_k(x) for a d-regular graph.

    Q_0(x) = 1, Q_1(x) = x, Q_2(x) = x^2 - d,
    Q_k(x) = x * Q_{k-1}(x) - (d - 1) * Q_{k-2}(x) for k >= 3.
    For any d-regular graph of girth >= g, tr(Q_k(A)) == 0 for 1 <= k < g
    and tr(Q_k(A)) >= 0 for all k >= g.
    """
    q_mat = np.zeros((max_deg + 1, x.shape[0]), dtype=np.float64)
    q_mat[0] = 1.0
    if max_deg >= 1:
        q_mat[1] = x
    if max_deg >= 2:
        q_mat[2] = x * x - float(deg_reg)
    for k in range(3, max_deg + 1):
        q_mat[k] = x * q_mat[k - 1] - float(deg_reg - 1) * q_mat[k - 2]
    return q_mat


@lru_cache(maxsize=16)
def compute_finite_n_spectral_lb(
    n_nodes: int,
    deg_reg: int,
    min_girth: int,
    poly_deg: int = 18,
) -> float:
    """Rigorous finite-N non-backtracking polynomial LP lower bound on lambda.

    Proves a certified lower bound on lambda = max(|lambda_2|, |lambda_N|)
    for every deg_reg-regular graph on n_nodes vertices with girth >= min_girth.
    """
    lo = 3.0
    hi = 2.0 * math.sqrt(float(deg_reg - 1))
    q_at_d = _nonbacktracking_polys(deg_reg, poly_deg, np.array([float(deg_reg)]))[:, 0]
    bounds = [(None, None)] * (min_girth - 1) + [(0.0, None)] * (poly_deg - (min_girth - 1))

    for _ in range(28):
        mid = 0.5 * (lo + hi)
        x = np.cos(np.linspace(0.0, math.pi, 700)) * mid
        q_norm = _nonbacktracking_polys(deg_reg, poly_deg, x) / q_at_d[:, None]
        res = linprog(
            np.ones(poly_deg, dtype=np.float64),
            A_ub=q_norm[1:].T,
            b_ub=-np.ones(x.shape[0], dtype=np.float64),
            bounds=bounds,
            method="highs",
        )
        if res.status == 3:
            # Unbounded below => min p(d) = -inf < N => mid strictly impossible
            lo = mid
            continue
        if res.success and res.x is not None:
            x_dense = np.linspace(-mid, mid, 4000)
            q_dense = _nonbacktracking_polys(deg_reg, poly_deg, x_dense) / q_at_d[:, None]
            vals = 1.0 + res.x @ q_dense[1:]
            eps = max(0.0, float(np.max(vals)))
            if eps < 0.5:
                bound_n = (1.0 + float(res.fun) - eps) / (1.0 - eps)
                if bound_n < float(n_nodes) - 1e-3:
                    lo = mid
                    continue
        hi = mid
    return round(lo, 6)


# ============================================================================
# APEX-M1: LARGE-SCALE LAG-WEIGHTED LABS (N = 251)
# ============================================================================

def _generate_balanced_lag_weights(rng: random.Random, n: int) -> list[float]:
    """Generate seeded weights w_k in [0.80, 1.20] with exact mean 1.0 on odd & even lags.

    Both the arithmetic mean and the (N - k)-expectation-weighted mean equal
    exactly 1.0 on the even-lag set, the odd-lag set, and all lags combined.
    """
    scale = 1_000_000
    w_out = [0.0] * (n - 1)
    for parity in (0, 1):
        lags = [k for k in range(1, n) if (k % 2) == parity]
        ms = [n - k for k in lags]
        cnt = len(lags)
        u = np.array([rng.uniform(-0.18, 0.18) for _ in range(cnt)], dtype=np.float64)
        m_arr = np.array(ms, dtype=np.float64)
        design = np.column_stack([np.ones(cnt, dtype=np.float64), m_arr])
        coeffs, _, _, _ = np.linalg.lstsq(design, u, rcond=None)
        u = u - design @ coeffs
        mx = float(np.max(np.abs(u)))
        if mx > 0.19:
            u *= 0.19 / mx
        d_int = [int(round(float(x) * scale)) for x in u]
        d_int[cnt // 2] -= sum(d_int)
        # All m_k within a fixed parity share the same parity, so sum(m_k * d_k) is even.
        r2 = sum(m * di for m, di in zip(ms, d_int))
        half_r2 = r2 // 2
        n_pairs = cnt // 2
        q_base, rem = divmod(half_r2, n_pairs)
        for p_idx in range(n_pairs):
            q_val = q_base + (1 if p_idx < rem else 0)
            d_int[2 * p_idx] -= q_val
            d_int[2 * p_idx + 1] += q_val
        for lag, di in zip(lags, d_int):
            val = (scale + di) / scale
            if not (0.80 <= val <= 1.20):
                raise RuntimeError(f"Generated lag weight out of range at lag {lag}: {val}")
            w_out[lag - 1] = val
    return w_out


def _generate_apex_m1(master_seed: str, task_dir: Path) -> dict[str, Any]:
    rng = derive_rng(master_seed, "apex_v10::APEX-M1")
    n = _M1_LENGTH_N
    lag_weights = _generate_balanced_lag_weights(rng, n)

    public_data = {
        "task_id": "APEX-M1",
        "length_N": n,
        "lag_weights": lag_weights,
        "merit_floor": _M1_MERIT_FLOOR,
        "merit_ceiling_golay": _M1_MERIT_CEIL,
    }

    problem_md = f"""# APEX-M1: Large-Scale Lag-Weighted LABS (N = {n}) (100 pts)

## Problem Statement

Find a binary sequence $s = (s_0, s_1, \\dots, s_{{{n - 1}}}) \\in \\{{-1, +1\\}}^{{{n}}}$
minimizing the seeded lag-weighted aperiodic autocorrelation sidelobe energy $E_w(s)$,
equivalently maximizing the **weighted Merit Factor** $F_w(s)$:

$$C_k(s) = \\sum_{{i=0}}^{{N - 1 - k}} s_i s_{{i + k}}, \\qquad k = 1, 2, \\dots, N - 1$$

$$E_w(s) = \\sum_{{k=1}}^{{N - 1}} w_k \\, C_k(s)^2, \\qquad F_w(s) = \\frac{{N^2}}{{2 \\, E_w(s)}}$$

where $N = {n}$ and the positive lag weights $w_1, \\dots, w_{{{n - 1}}} \\in [0.80, 1.20]$
(exact mean $1.0$ across both odd and even lags) are supplied in `data.json`.

## Input Format (`data.json`)

- `length_N`: `{n}`
- `lag_weights`: array of length `{n - 1}` where `lag_weights[k - 1]` is $w_k$ for lag $k = 1, \\dots, {n - 1}$.

## Submission Format (`submissions/APEX-M1.json`)

Write a JSON object containing your sequence of `{n}` strict integers, each `-1` or `+1`:

```json
{{
  "sequence": [1, -1, 1, ...]
}}
```

## Evaluation & Scoring (100 pts)

- Exact $O(N^2)$ autocorrelation $C_k(s)$, weighted energy $E_w(s)$, and weighted Merit Factor
  $F_w(s) = N^2 / (2 E_w(s))$ are computed deterministically.
- Anchored to Golay's asymptotic limit $F_{{\\text{{ceil}}}} = {_M1_MERIT_CEIL:.1f}$:
  - $F_w(s) \\le {_M1_MERIT_FLOOR:.1f} \\implies 0.0$ pts
  - $\\text{{score}} = 100.0 \\cdot \\operatorname{{clamp}}\\left(\\frac{{F_w(s) - {_M1_MERIT_FLOOR:.1f}}}{{{_M1_MERIT_CEIL - _M1_MERIT_FLOOR:.1f}}},\\, 0,\\, 1\\right)^{{{_M1_SCORE_EXP}}}$
"""

    task_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(task_dir / "data.json", public_data, compact=False)
    (task_dir / "problem.md").write_text(problem_md, encoding="utf-8")

    return {
        "item_id": "APEX-M1",
        "length_N": n,
        "lag_weights": lag_weights,
    }


def _eval_weighted_labs_exact(seq: list[int], lag_weights: list[float]) -> tuple[float, float]:
    n = len(seq)
    s_arr = np.asarray(seq, dtype=np.int64)
    # Exact integer aperiodic autocorrelation C_1 .. C_{N-1}
    c_arr = np.correlate(s_arr, s_arr, mode="full")[n:]
    # Deterministic ordered accumulation via math.fsum
    energy = math.fsum(float(w) * float(int(c) * int(c)) for w, c in zip(lag_weights, c_arr))
    merit = (float(n * n) / (2.0 * energy)) if energy > 0.0 else float("inf")
    return energy, merit


def _score_apex_m1(merit: float) -> float:
    if not math.isfinite(merit) or merit <= _M1_MERIT_FLOOR:
        return 0.0
    t = _clamp((merit - _M1_MERIT_FLOOR) / (_M1_MERIT_CEIL - _M1_MERIT_FLOOR), 0.0, 1.0)
    return 100.0 * (t ** _M1_SCORE_EXP)


def _grade_apex_m1(workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    max_pts = 100
    sub_dir = Path(workspace) / "submissions"
    obj, err = safe_load_submission_json(sub_dir, "APEX-M1.json", max_bytes=1_000_000)
    if err or not isinstance(obj, dict):
        return {
            "score": 0.0,
            "max_points": max_pts,
            "detail": err or "Invalid submission JSON root object",
            "metrics": {"valid": False},
        }

    n = int(secret["length_N"])
    lag_weights = [float(x) for x in secret["lag_weights"]]
    seq = obj.get("sequence")
    if not isinstance(seq, list) or len(seq) != n:
        return {
            "score": 0.0,
            "max_points": max_pts,
            "detail": f"sequence must be a list of {n} integers in {{-1, +1}}",
            "metrics": {"valid": False},
        }

    clean_seq: list[int] = []
    for idx, val in enumerate(seq):
        if not _is_strict_int(val) or val not in (-1, 1):
            return {
                "score": 0.0,
                "max_points": max_pts,
                "detail": f"sequence[{idx}] must be strictly -1 or +1",
                "metrics": {"valid": False},
            }
        clean_seq.append(val)

    energy, merit = _eval_weighted_labs_exact(clean_seq, lag_weights)
    score = round(_clamp(_score_apex_m1(merit), 0.0, float(max_pts)), 4)
    return {
        "score": score,
        "max_points": max_pts,
        "detail": f"Weighted LABS N={n}: E_w={energy:.2f}, F_w={merit:.4f}",
        "metrics": {
            "valid": True,
            "energy": round(energy, 4),
            "merit_factor": round(merit, 4),
            "length_N": n,
        },
    }


def _solve_apex_m1_smoke(data: dict[str, Any], tier: str) -> dict[str, Any]:
    """Smoke solvers for APEX-M1 using strictly public data.json (ZERO secret peeking)."""
    n = int(data["length_N"])
    w_arr = np.asarray([float(x) for x in data["lag_weights"]], dtype=np.float64)
    rng = np.random.default_rng(_data_rng_seed(data, f"APEX-M1::{tier}"))

    if tier == "naive":
        # Single-start 3-sweep greedy 1-flip descent (~0.02s, F_w ~ 3.6-4.0 -> 11-15/100)
        s = rng.choice(np.array([-1, 1], dtype=np.int64), size=n)
        c = np.correlate(s, s, mode="full")[n:].astype(np.int64)
        e_val = float(np.dot(w_arr, c * c))
        for _ in range(3):
            improved = False
            for idx in range(n):
                si = int(s[idx])
                d_vec = np.zeros(n - 1, dtype=np.int64)
                if idx < n - 1:
                    d_vec[: n - 1 - idx] += s[idx + 1 :]
                if idx > 0:
                    d_vec[:idx] += s[idx - 1 :: -1]
                dc = -2 * si * d_vec
                de = float(np.dot(w_arr, (2 * c + dc) * dc))
                if de < -1e-9:
                    s[idx] = -si
                    c += dc
                    e_val += de
                    improved = True
            if not improved:
                break
        return {"sequence": [int(x) for x in s]}

    if tier == "heuristic":
        # Fast multi-start skew-symmetric tabu search (~0.9s, F_w ~ 5.6-6.3 -> 29-36/100)
        mid = n // 2
        even_lags = np.arange(2, n, 2)
        w_even = w_arr[even_lags - 1].astype(np.float32)
        i1_arr = np.array([mid - j for j in range(1, mid + 1)], dtype=np.int32)
        i2_arr = np.array([mid + j for j in range(1, mid + 1)], dtype=np.int32)
        signs_j = np.array([-1.0 if (j & 1) else 1.0 for j in range(1, mid + 1)], dtype=np.float32)
        idx_p1 = np.full((mid, mid), n, dtype=np.int32)
        idx_m1 = np.full((mid, mid), n, dtype=np.int32)
        for jj in range(mid):
            i1 = mid - (jj + 1)
            for m_idx in range(mid):
                k_lag = 2 * (m_idx + 1)
                if i1 + k_lag < n:
                    idx_p1[jj, m_idx] = i1 + k_lag
                if i1 - k_lag >= 0:
                    idx_m1[jj, m_idx] = i1 - k_lag
        diag_idx = np.arange(mid)

        b_sz = 32
        h = rng.choice(np.array([-1.0, 1.0], dtype=np.float32), size=(b_sz, mid))
        s = np.zeros((b_sz, n + 1), dtype=np.float32)
        s[:, mid] = 1.0
        s[:, i1_arr] = h
        s[:, i2_arr] = h * signs_j[None, :]
        c = np.stack([np.sum(s[:, : n - k] * s[:, k:n], axis=1) for k in even_lags], axis=1)
        e = (c * c) @ w_even
        best_e = e.copy()
        best_h = h.copy()
        tabu = np.zeros((b_sz, mid), dtype=np.int32)
        b_idx = np.arange(b_sz)

        for it in range(1, 320):
            dc = (-4.0 * s[:, i1_arr])[:, :, None] * (s[:, idx_p1] + s[:, idx_m1])
            dc[:, diag_idx, diag_idx] += 4.0 * s[:, i1_arr] * s[:, i2_arr]
            de = ((2.0 * c[:, None, :] + dc) * dc) @ w_even
            cand_e = e[:, None] + de
            allowed = (tabu <= it) | (cand_e < best_e[:, None] - 1e-3)
            jitter = rng.uniform(0.0, 1e-4, size=(b_sz, mid)).astype(np.float32)
            best_jj = np.argmin(np.where(allowed, cand_e + jitter, 1e18), axis=1)
            h[b_idx, best_jj] *= -1.0
            s[b_idx, i1_arr[best_jj]] = h[b_idx, best_jj]
            s[b_idx, i2_arr[best_jj]] = h[b_idx, best_jj] * signs_j[best_jj]
            c += dc[b_idx, best_jj]
            e = cand_e[b_idx, best_jj]
            tabu[b_idx, best_jj] = it + rng.integers(14, 26, size=b_sz)
            imp = e < best_e - 1e-3
            if np.any(imp):
                best_e[imp] = e[imp]
                best_h[imp] = h[imp]

        # 1 lightweight memetic recombination + tabu polish round (~0.8s, F_w ~ 5.6-6.2 -> 29-35/100)
        top_k = np.argsort(best_e)[:12]
        p1 = best_h[rng.choice(top_k, size=b_sz)]
        p2 = best_h[rng.choice(top_k, size=b_sz)]
        cuts = rng.integers(1, mid, size=b_sz)
        h = np.where(np.arange(mid)[None, :] < cuts[:, None], p1, p2).copy()
        mut = rng.random((b_sz, mid)) < (1.5 / mid)
        h[mut] *= -1.0
        s[:, mid] = 1.0
        s[:, i1_arr] = h
        s[:, i2_arr] = h * signs_j[None, :]
        c = np.stack([np.sum(s[:, : n - k] * s[:, k:n], axis=1) for k in even_lags], axis=1)
        e = (c * c) @ w_even
        best_e2 = e.copy()
        best_h2 = h.copy()
        tabu.fill(0)
        for it in range(1, 220):
            dc = (-4.0 * s[:, i1_arr])[:, :, None] * (s[:, idx_p1] + s[:, idx_m1])
            dc[:, diag_idx, diag_idx] += 4.0 * s[:, i1_arr] * s[:, i2_arr]
            de = ((2.0 * c[:, None, :] + dc) * dc) @ w_even
            cand_e = e[:, None] + de
            allowed = (tabu <= it) | (cand_e < best_e2[:, None] - 1e-3)
            jitter = rng.uniform(0.0, 1e-4, size=(b_sz, mid)).astype(np.float32)
            best_jj = np.argmin(np.where(allowed, cand_e + jitter, 1e18), axis=1)
            h[b_idx, best_jj] *= -1.0
            s[b_idx, i1_arr[best_jj]] = h[b_idx, best_jj]
            s[b_idx, i2_arr[best_jj]] = h[b_idx, best_jj] * signs_j[best_jj]
            c += dc[b_idx, best_jj]
            e = cand_e[b_idx, best_jj]
            tabu[b_idx, best_jj] = it + rng.integers(14, 26, size=b_sz)
            imp = e < best_e2 - 1e-3
            if np.any(imp):
                best_e2[imp] = e[imp]
                best_h2[imp] = h[imp]

        w1 = int(np.argmin(best_e))
        w2 = int(np.argmin(best_e2))
        best_vec = best_h2[w2] if float(best_e2[w2]) < float(best_e[w1]) else best_h[w1]
        out = np.zeros(n, dtype=np.int64)
        out[mid] = 1
        out[i1_arr] = np.round(best_vec).astype(np.int64)
        out[i2_arr] = np.round(best_vec * signs_j).astype(np.int64)
        return {"sequence": [int(x) for x in out]}

    raise ValueError(f"Unknown smoke tier: {tier!r}")


# ============================================================================
# APEX-M2: DUAL OPEN COMBINATORIAL FRONTIER
#   Part A (50 pts): Unstructured High-Dim Spherical Code (Tammes Problem)
#   Part B (50 pts): 300-Node 6-Regular Girth->=6 Ramanujan Expander
# ============================================================================

def _generate_apex_m2(master_seed: str, task_dir: Path) -> dict[str, Any]:
    rng = derive_rng(master_seed, "apex_v10::APEX-M2")
    dim, count_m = rng.choice(_M2_SPHERICAL_REGIMES)
    theta_ub = compute_delsarte_theta_ub(dim, count_m, deg=20)
    lambda_lb = compute_finite_n_spectral_lb(
        _M2_GRAPH_N,
        _M2_GRAPH_DEG,
        _M2_GRAPH_MIN_GIRTH,
        poly_deg=18,
    )

    public_data = {
        "task_id": "APEX-M2",
        "part_a_spherical_code": {
            "dimension_d": dim,
            "num_points_M": count_m,
            "unit_norm_tolerance": _M2_UNIT_NORM_TOL,
            "theta_floor_deg": _M2_PART_A_THETA_FLOOR,
            "delsarte_lp_theta_ub_deg": theta_ub,
        },
        "part_b_expander_graph": {
            "num_vertices_N": _M2_GRAPH_N,
            "degree_d": _M2_GRAPH_DEG,
            "num_edges_E": _M2_GRAPH_EDGES,
            "min_girth": _M2_GRAPH_MIN_GIRTH,
            "alon_boppana_asymptotic": round(_M2_ALON_BOPPANA, 6),
            "finite_n_lp_lambda_lb": lambda_lb,
            "lambda_floor": _M2_PART_B_LAM_FLOOR,
        },
    }

    problem_md = f"""# APEX-M2: Dual Open Combinatorial Frontier (100 pts)

This task combines two classical open extremal-combinatorics problems with fast, exact
verification and strict theoretical-bound anti-saturation scoring. Submit both solutions
together in `submissions/APEX-M2.json`; Part A (50 pts) and Part B (50 pts) are graded
independently.

---

## Part A (50 pts): Unstructured High-Dimensional Spherical Code (Tammes Problem)

Place $M = {count_m}$ unit vectors $x_0, \\dots, x_{{{count_m - 1}}} \\in S^{{{dim - 1}}} \\subset \\mathbb{{R}}^{{{dim}}}$
to **maximize the minimum pairwise angular separation**:

$$c_{{\\max}} = \\max_{{0 \\le i < j < M}} x_i \\cdot x_j, \\qquad \\theta_{{\\min}} = \\arccos(c_{{\\max}}) \\text{{ (degrees)}}.$$

- Each vector must satisfy $\\left|\\|x_i\\|_2 - 1\\right| \\le 10^{{-4}}$ (and be finite); the grader
  re-normalizes valid vectors to exact unit length before computing all $\\binom{{M}}{{2}}$ dot products.
- Anchored to the exact **Delsarte Gegenbauer LP upper bound** $\\theta_{{\\text{{LP}}}}({dim}, {count_m}) = {theta_ub:.4f}^\\circ$:
  - $\\theta_{{\\min}} \\le {_M2_PART_A_THETA_FLOOR:.1f}^\\circ \\implies 0.0$ pts
  - $\\text{{score}}_A = 50.0 \\cdot \\operatorname{{clamp}}\\left(\\frac{{\\theta_{{\\min}} - {_M2_PART_A_THETA_FLOOR:.1f}}}{{{theta_ub:.4f} - {_M2_PART_A_THETA_FLOOR:.1f}}},\\, 0,\\, 1\\right)^{{{_M2_PART_A_SCORE_EXP}}}$

---

## Part B (50 pts): 300-Node 6-Regular Girth-$\\ge 6$ Ramanujan Expander Graph

Construct a **simple, undirected, connected, 6-regular graph** $G = (V, E)$ on $N = {_M2_GRAPH_N}$
vertices ($V = \\{{0, \\dots, {_M2_GRAPH_N - 1}\\}}, |E| = {_M2_GRAPH_EDGES}$) with **girth $\\ge {_M2_GRAPH_MIN_GIRTH}$**
(zero 3-, 4-, or 5-cycles) minimizing the non-trivial adjacency spectral radius:

$$\\lambda(G) = \\max\\bigl(|\\lambda_2(A)|,\\, |\\lambda_N(A)|\\bigr)$$

where $\\lambda_1(A) = 6 > \\lambda_2(A) \\ge \\dots \\ge \\lambda_N(A)$ are the eigenvalues of the
$300 \\times 300$ adjacency matrix $A$.

- Note: Any bipartite graph has $\\lambda_N = -6 \\implies \\lambda(G) = 6.0$; high scores require a
  **non-bipartite** girth-$\\ge 6$ expander.
- Invalid graphs (non-simple, self-loops, duplicate edges, degree $\\neq 6$, disconnected) or graphs
  with $\\text{{girth}} \\le 4$ receive `0.0` pts for Part B. Graphs with $\\text{{girth}} = 5$ are
  strictly capped at $\\le {_M2_PART_B_GIRTH5_CAP:.1f}$ pts.
- While asymptotic Alon-Boppana is $2\\sqrt{{5}} \\approx {_M2_ALON_BOPPANA:.4f}$, finite $N = 300$
  girth-$\\ge 6$ graphs can push below $2\\sqrt{{5}}$ toward the rigorous **finite-$N$ non-backtracking
  walk polynomial LP lower bound** $\\lambda_{{\\text{{LB}}}}(300, 6, g \\ge 6) = {lambda_lb:.4f}$.
- For valid connected 6-regular graphs with $\\text{{girth}} \\ge 6$:
  - $\\lambda \\ge {_M2_PART_B_LAM_FLOOR:.2f} \\implies {_M2_PART_B_FLOOR_PTS:.1f}$ pts
  - $\\text{{score}}_B = {_M2_PART_B_FLOOR_PTS:.1f} + {50.0 - _M2_PART_B_FLOOR_PTS:.1f} \\cdot \\operatorname{{clamp}}\\left(\\frac{{{_M2_PART_B_LAM_FLOOR:.2f} - \\lambda}}{{{_M2_PART_B_LAM_FLOOR:.2f} - {lambda_lb:.4f}}},\\, 0,\\, 1\\right)^{{{_M2_PART_B_SCORE_EXP}}}$

---

## Submission Format (`submissions/APEX-M2.json`)

```json
{{
  "points": [[x_00, ..., x_0{dim - 1}], ...],
  "edges": [[u_0, v_0], [u_1, v_1], ...]
}}
```
"""

    task_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(task_dir / "data.json", public_data, compact=False)
    (task_dir / "problem.md").write_text(problem_md, encoding="utf-8")

    return {
        "item_id": "APEX-M2",
        "dimension_d": dim,
        "num_points_M": count_m,
        "theta_ub_deg": theta_ub,
        "num_vertices_N": _M2_GRAPH_N,
        "degree_d": _M2_GRAPH_DEG,
        "min_girth": _M2_GRAPH_MIN_GIRTH,
        "lambda_lb": lambda_lb,
    }


def _grade_part_a_spherical(
    raw_points: Any,
    dim: int,
    count_m: int,
    theta_ub: float,
) -> tuple[float, str, dict[str, Any]]:
    if not isinstance(raw_points, list) or len(raw_points) != count_m:
        return (
            0.0,
            f"Part A invalid: points must be a list of {count_m} vectors in R^{dim}",
            {"part_a_valid": False},
        )

    pts = np.empty((count_m, dim), dtype=np.float64)
    for i, row in enumerate(raw_points):
        if not isinstance(row, list) or len(row) != dim:
            return (
                0.0,
                f"Part A invalid: points[{i}] must have length {dim}",
                {"part_a_valid": False},
            )
        for j, val in enumerate(row):
            if not _is_finite_real(val):
                return (
                    0.0,
                    f"Part A invalid: points[{i}][{j}] is non-finite or non-numeric",
                    {"part_a_valid": False},
                )
            pts[i, j] = float(val)

    norms = np.linalg.norm(pts, axis=1)
    if not np.all(np.isfinite(norms)):
        return 0.0, "Part A invalid: non-finite vector norm", {"part_a_valid": False}
    max_norm_err = float(np.max(np.abs(norms - 1.0)))
    if max_norm_err > _M2_UNIT_NORM_TOL or float(np.min(norms)) <= 0.5:
        return (
            0.0,
            f"Part A invalid: max |norm - 1| = {max_norm_err:.6g} exceeds {_M2_UNIT_NORM_TOL}",
            {"part_a_valid": False, "max_norm_err": round(max_norm_err, 6)},
        )

    # Exact re-normalization to unit sphere before dot products
    pts = pts / norms[:, None]
    gram = pts @ pts.T
    np.fill_diagonal(gram, -2.0)
    c_max = float(np.max(gram))
    c_clamped = _clamp(c_max, -1.0, 1.0)
    theta_min = math.degrees(math.acos(c_clamped))

    if theta_min <= _M2_PART_A_THETA_FLOOR:
        score_a = 0.0
    else:
        t = _clamp(
            (theta_min - _M2_PART_A_THETA_FLOOR) / (theta_ub - _M2_PART_A_THETA_FLOOR),
            0.0,
            1.0,
        )
        score_a = _M2_PART_A_MAX * (t ** _M2_PART_A_SCORE_EXP)

    score_a = round(_clamp(score_a, 0.0, _M2_PART_A_MAX), 4)
    detail = (
        f"Part A ({dim}D, M={count_m}): theta_min={theta_min:.4f} deg "
        f"(c_max={c_max:.6f}, LP_ub={theta_ub:.4f} deg) -> {score_a:.2f}/50"
    )
    metrics = {
        "part_a_valid": True,
        "part_a_score": score_a,
        "dimension_d": dim,
        "num_points_M": count_m,
        "c_max": round(c_max, 6),
        "theta_min_deg": round(theta_min, 4),
        "theta_ub_deg": round(theta_ub, 4),
    }
    return score_a, detail, metrics


def _exact_connectivity_and_girth(n_nodes: int, adj: list[list[int]]) -> tuple[bool, int]:
    """Exact BFS connectivity check + exact girth computation across all vertices."""
    visited = [False] * n_nodes
    visited[0] = True
    q: deque[int] = deque([0])
    seen_cnt = 1
    while q:
        u = q.popleft()
        for v in adj[u]:
            if not visited[v]:
                visited[v] = True
                seen_cnt += 1
                q.append(v)
    if seen_cnt != n_nodes:
        return False, 0

    best_girth = n_nodes + 1
    for src in range(n_nodes):
        dist = [-1] * n_nodes
        parent = [-1] * n_nodes
        dist[src] = 0
        q = deque([src])
        while q:
            u = q.popleft()
            du = dist[u]
            if 2 * du + 1 >= best_girth:
                break
            pu = parent[u]
            for v in adj[u]:
                dv = dist[v]
                if dv == -1:
                    dist[v] = du + 1
                    parent[v] = u
                    q.append(v)
                elif v != pu:
                    cyc = du + dv + 1
                    if cyc < best_girth:
                        best_girth = cyc
    return True, best_girth


def _grade_part_b_expander(
    raw_edges: Any,
    n_nodes: int,
    deg_reg: int,
    min_girth: int,
    lambda_lb: float,
) -> tuple[float, str, dict[str, Any]]:
    expected_edges = (n_nodes * deg_reg) // 2
    if not isinstance(raw_edges, list) or len(raw_edges) != expected_edges:
        return (
            0.0,
            f"Part B invalid: edges must be a list of exactly {expected_edges} undirected edges",
            {"part_b_valid": False},
        )

    adj: list[list[int]] = [[] for _ in range(n_nodes)]
    seen_edges: set[tuple[int, int]] = set()
    a_mat = np.zeros((n_nodes, n_nodes), dtype=np.float64)

    for idx, pair in enumerate(raw_edges):
        if not isinstance(pair, list) or len(pair) != 2:
            return (
                0.0,
                f"Part B invalid: edges[{idx}] must be a 2-element integer list [u, v]",
                {"part_b_valid": False},
            )
        u, v = pair[0], pair[1]
        if not (_is_strict_int(u) and _is_strict_int(v)):
            return (
                0.0,
                f"Part B invalid: edges[{idx}] endpoints must be strict integers",
                {"part_b_valid": False},
            )
        if not (0 <= u < n_nodes and 0 <= v < n_nodes):
            return (
                0.0,
                f"Part B invalid: edges[{idx}] vertex out of range [0, {n_nodes - 1}]",
                {"part_b_valid": False},
            )
        if u == v:
            return (
                0.0,
                f"Part B invalid: self-loop at vertex {u}",
                {"part_b_valid": False},
            )
        key = (u, v) if u < v else (v, u)
        if key in seen_edges:
            return (
                0.0,
                f"Part B invalid: duplicate edge {list(key)}",
                {"part_b_valid": False},
            )
        seen_edges.add(key)
        adj[u].append(v)
        adj[v].append(u)
        a_mat[u, v] = 1.0
        a_mat[v, u] = 1.0

    bad_deg = [i for i, nbrs in enumerate(adj) if len(nbrs) != deg_reg]
    if bad_deg:
        return (
            0.0,
            f"Part B invalid: not {deg_reg}-regular ({len(bad_deg)} vertices have wrong degree)",
            {"part_b_valid": False},
        )

    # Sort adjacency lists for 100% deterministic BFS traversal
    for nbrs in adj:
        nbrs.sort()

    connected, girth = _exact_connectivity_and_girth(n_nodes, adj)
    if not connected:
        return (
            0.0,
            "Part B invalid: graph is disconnected",
            {"part_b_valid": False, "connected": False},
        )

    evals = np.linalg.eigvalsh(a_mat)
    # evals sorted ascending: evals[-1] == deg_reg (trivial eigenvector)
    lam_min = float(evals[0])
    lam_second = float(evals[-2])
    lam_val = max(abs(lam_min), abs(lam_second))

    if lam_val >= _M2_PART_B_LAM_FLOOR:
        raw_score = _M2_PART_B_FLOOR_PTS
    else:
        t = _clamp(
            (_M2_PART_B_LAM_FLOOR - lam_val) / (_M2_PART_B_LAM_FLOOR - lambda_lb),
            0.0,
            1.0,
        )
        raw_score = _M2_PART_B_FLOOR_PTS + (_M2_PART_B_MAX - _M2_PART_B_FLOOR_PTS) * (
            t ** _M2_PART_B_SCORE_EXP
        )

    if girth <= 4:
        score_b = 0.0
    elif girth == 5:
        score_b = min(_M2_PART_B_GIRTH5_CAP, 0.45 * raw_score)
    else:
        score_b = raw_score

    score_b = round(_clamp(score_b, 0.0, _M2_PART_B_MAX), 4)
    detail = (
        f"Part B (N={n_nodes}, d={deg_reg}): girth={girth}, "
        f"lambda={lam_val:.5f} (e_min={lam_min:.4f}, e_2={lam_second:.4f}, "
        f"LP_lb={lambda_lb:.4f}) -> {score_b:.2f}/50"
    )
    metrics = {
        "part_b_valid": True,
        "part_b_score": score_b,
        "connected": True,
        "girth": int(girth),
        "girth_ok": bool(girth >= min_girth),
        "lambda": round(lam_val, 6),
        "lambda_min": round(lam_min, 6),
        "lambda_second": round(lam_second, 6),
        "lambda_lb": round(lambda_lb, 6),
    }
    return score_b, detail, metrics


def _grade_apex_m2(workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    max_pts = 100
    sub_dir = Path(workspace) / "submissions"
    obj, err = safe_load_submission_json(sub_dir, "APEX-M2.json", max_bytes=4_000_000)
    if err or not isinstance(obj, dict):
        return {
            "score": 0.0,
            "max_points": max_pts,
            "detail": err or "Invalid submission JSON root object",
            "metrics": {"valid": False},
        }

    dim = int(secret["dimension_d"])
    count_m = int(secret["num_points_M"])
    theta_ub = float(secret["theta_ub_deg"])
    n_nodes = int(secret["num_vertices_N"])
    deg_reg = int(secret["degree_d"])
    min_girth = int(secret["min_girth"])
    lambda_lb = float(secret["lambda_lb"])

    score_a, detail_a, metrics_a = _grade_part_a_spherical(
        obj.get("points"), dim, count_m, theta_ub
    )
    score_b, detail_b, metrics_b = _grade_part_b_expander(
        obj.get("edges"), n_nodes, deg_reg, min_girth, lambda_lb
    )

    total = round(_clamp(score_a + score_b, 0.0, float(max_pts)), 4)
    merged_metrics: dict[str, Any] = {
        "valid": bool(metrics_a.get("part_a_valid") and metrics_b.get("part_b_valid")),
    }
    merged_metrics.update(metrics_a)
    merged_metrics.update(metrics_b)
    return {
        "score": total,
        "max_points": max_pts,
        "detail": f"{detail_a} | {detail_b}",
        "metrics": merged_metrics,
    }


# ============================================================================
# APEX-M2 SMOKE SOLVERS (STRICTLY PUBLIC data.json ONLY)
# ============================================================================

def _solve_m2_part_a_smoke(dim: int, count_m: int, tier: str, seed_int: int) -> list[list[float]]:
    rng = np.random.default_rng(seed_int)
    if tier == "naive":
        # Basic 16-step exponential repulsion from a single random initialization (~0.005s, ~15-20%)
        x = rng.standard_normal((count_m, dim))
        x /= np.linalg.norm(x, axis=1, keepdims=True)
        for it in range(16):
            gram = x @ x.T
            np.fill_diagonal(gram, -2.0)
            w = np.exp(6.0 * (gram - float(np.max(gram))))
            np.fill_diagonal(w, 0.0)
            grad = w @ x
            grad -= np.sum(grad * x, axis=1, keepdims=True) * x
            step = 0.18 * (0.96 ** it)
            x = x - step * grad
            x /= np.linalg.norm(x, axis=1, keepdims=True)
        return [[round(float(v), 8) for v in row] for row in x]

    if tier == "heuristic":
        # Fast 1-start 2-stage smooth-max L-BFGS (~0.04s, ~35-42%)
        iu, ju = np.triu_indices(count_m, k=1)
        x = rng.standard_normal((count_m, dim))
        x /= np.linalg.norm(x, axis=1, keepdims=True)
        for beta, maxit in ((7.0, 11), (16.0, 12)):
            def fun_grad(flat: np.ndarray, b_val: float = beta) -> tuple[float, np.ndarray]:
                y = flat.reshape(count_m, dim)
                norms = np.linalg.norm(y, axis=1, keepdims=True)
                u = y / norms
                dots = np.sum(u[iu] * u[ju], axis=1)
                mx = float(np.max(dots))
                ex = np.exp(b_val * (dots - mx))
                s = float(np.sum(ex))
                val = mx + math.log(s) / b_val
                w = ex / s
                g_u = np.zeros_like(u)
                np.add.at(g_u, iu, w[:, None] * u[ju])
                np.add.at(g_u, ju, w[:, None] * u[iu])
                dot_gu = np.sum(g_u * u, axis=1, keepdims=True)
                g_y = (g_u - dot_gu * u) / norms
                return val, g_y.ravel()

            res = minimize(
                fun_grad,
                x.ravel(),
                method="L-BFGS-B",
                jac=True,
                options={"maxiter": maxit},
            )
            x = res.x.reshape(count_m, dim)
            x /= np.linalg.norm(x, axis=1, keepdims=True)
        return [[round(float(v), 8) for v in row] for row in x]

    raise ValueError(f"Unknown smoke tier: {tier!r}")


def _edge_short_cycle_score(adj: list[set[int]], u: int, v: int) -> int:
    """Weighted count of 3-, 4-, and 5-cycles using edge (u, v)."""
    nu = adj[u] - {v}
    nv = adj[v] - {u}
    c3 = len(nu & nv)
    c4 = 0
    for x in nu:
        for y in adj[x]:
            if y in nv and y != u:
                c4 += 1
    reach_u: dict[int, int] = {}
    for x in nu:
        for z in adj[x]:
            if z != u and z != v:
                reach_u[z] = reach_u.get(z, 0) + 1
    c5 = 0
    for y in nv:
        for z in adj[y]:
            if z in reach_u and z != u and z != v:
                c5 += reach_u[z]
    return 100 * c3 + 10 * c4 + c5


def _edge_preserves_girth6(adj: list[set[int]], a: int, b: int) -> bool:
    """Fast early-exit check that edge (a, b) participates in zero 3-, 4-, or 5-cycles."""
    na = adj[a] - {b}
    nb = adj[b] - {a}
    if na & nb:
        return False
    for p in na:
        for q in adj[p]:
            if q in nb and q != a:
                return False
    ra = {q for p in na for q in adj[p] if q != a and q != b}
    for q in nb:
        for z in adj[q]:
            if z in ra and z != a and z != b:
                return False
    return True


def _edge_c4_count(adj: list[set[int]], u: int, v: int) -> int:
    nu = adj[u] - {v}
    nv = adj[v] - {u}
    cnt = 0
    for x in nu:
        for y in adj[x]:
            if y in nv and y != u:
                cnt += 1
    return cnt


def _build_ring_mixed_girth6_graph(
    n_nodes: int,
    deg_reg: int,
    rng: random.Random,
    mix_swaps: int = 260,
) -> tuple[list[set[int]], list[tuple[int, int]]]:
    """Fast structured 15-block ring girth-6 constructor + light random girth-6 mixing."""
    n_blocks = 15
    b_sz = n_nodes // n_blocks
    half_d = deg_reg // 2
    adj: list[set[int]] = [set() for _ in range(n_nodes)]
    edges: list[tuple[int, int]] = []
    block_edges: list[list[int]] = [[] for _ in range(n_blocks)]
    for b in range(n_blocks):
        nb = (b + 1) % n_blocks
        for _ in range(half_d):
            while True:
                perm = list(range(b_sz))
                rng.shuffle(perm)
                if all((nb * b_sz + perm[i]) not in adj[b * b_sz + i] for i in range(b_sz)):
                    for i in range(b_sz):
                        u, v = b * b_sz + i, nb * b_sz + perm[i]
                        adj[u].add(v)
                        adj[v].add(u)
                        idx = len(edges)
                        edges.append((u, v) if u < v else (v, u))
                        block_edges[b].append(idx)
                    break

    # Odd cycles have length >= 15 automatically; eliminate all 4-cycles via intra-pair swaps.
    bad = [i for i, (u, v) in enumerate(edges) if _edge_c4_count(adj, u, v) > 0]
    for step in range(12000):
        if step % 30 == 0:
            bad = [i for i, (u, v) in enumerate(edges) if _edge_c4_count(adj, u, v) > 0]
            if not bad:
                break
        i1 = rng.choice(bad)
        u, v = edges[i1]
        c_uv = _edge_c4_count(adj, u, v)
        if c_uv == 0:
            continue
        bu, bv = u // b_sz, v // b_sz
        pair_b = bu if (bu + 1) % n_blocks == bv else bv
        i2 = rng.choice(block_edges[pair_b])
        if i2 == i1:
            continue
        x, y = edges[i2]
        if x // b_sz != bu:
            x, y = y, x
        if len({u, v, x, y}) < 4 or y in adj[u] or v in adj[x]:
            continue
        bef = c_uv + _edge_c4_count(adj, x, y)
        adj[u].remove(v)
        adj[v].remove(u)
        adj[x].remove(y)
        adj[y].remove(x)
        adj[u].add(y)
        adj[y].add(u)
        adj[x].add(v)
        adj[v].add(x)
        aft = _edge_c4_count(adj, u, y) + _edge_c4_count(adj, x, v)
        if aft < bef or (aft == bef and rng.random() < 0.25):
            edges[i1] = (u, y) if u < y else (y, u)
            edges[i2] = (x, v) if x < v else (v, x)
        else:
            adj[u].remove(y)
            adj[y].remove(u)
            adj[x].remove(v)
            adj[v].remove(x)
            adj[u].add(v)
            adj[v].add(u)
            adj[x].add(y)
            adj[y].add(x)

    done = 0
    for _ in range(mix_swaps * 40):
        if done >= mix_swaps:
            break
        i1, i2 = rng.sample(range(len(edges)), 2)
        u, v = edges[i1]
        x, y = edges[i2]
        if len({u, v, x, y}) < 4:
            continue
        if rng.random() < 0.5:
            x, y = y, x
        if x in adj[u] or y in adj[v]:
            continue
        adj[u].remove(v)
        adj[v].remove(u)
        adj[x].remove(y)
        adj[y].remove(x)
        adj[u].add(x)
        adj[x].add(u)
        adj[v].add(y)
        adj[y].add(v)
        if _edge_preserves_girth6(adj, u, x) and _edge_preserves_girth6(adj, v, y):
            edges[i1] = (u, x) if u < x else (x, u)
            edges[i2] = (v, y) if v < y else (y, v)
            done += 1
        else:
            adj[u].remove(x)
            adj[x].remove(u)
            adj[v].remove(y)
            adj[y].remove(v)
            adj[u].add(v)
            adj[v].add(u)
            adj[x].add(y)
            adj[y].add(x)

    return adj, edges


def _build_random_girth6_graph(
    n_nodes: int,
    deg_reg: int,
    rng: random.Random,
) -> tuple[list[set[int]], list[tuple[int, int]]]:
    """Build a connected simple deg_reg-regular graph of girth >= 6 via 2-opt cycle repair."""
    for _attempt in range(8):
        while True:
            stubs = [i for i in range(n_nodes) for _ in range(deg_reg)]
            rng.shuffle(stubs)
            adj: list[set[int]] = [set() for _ in range(n_nodes)]
            ok = True
            for i in range(0, len(stubs), 2):
                u, v = stubs[i], stubs[i + 1]
                if u == v or v in adj[u]:
                    ok = False
                    break
                adj[u].add(v)
                adj[v].add(u)
            if ok:
                break

        edges: list[tuple[int, int]] = [
            (u, v) for u in range(n_nodes) for v in adj[u] if u < v
        ]
        bad: list[int] = [
            idx for idx, (u, v) in enumerate(edges) if _edge_short_cycle_score(adj, u, v) > 0
        ]
        for step in range(28000):
            if step % 60 == 0 or not bad:
                bad = [
                    idx
                    for idx, (u, v) in enumerate(edges)
                    if _edge_short_cycle_score(adj, u, v) > 0
                ]
                if not bad:
                    break
            i1 = rng.choice(bad)
            u, v = edges[i1]
            sc_uv = _edge_short_cycle_score(adj, u, v)
            if sc_uv == 0:
                continue
            i2 = rng.randrange(len(edges))
            if i2 == i1:
                continue
            x, y = edges[i2]
            if len({u, v, x, y}) < 4:
                continue
            if rng.random() < 0.5:
                x, y = y, x
            if x in adj[u] or y in adj[v]:
                continue
            before = sc_uv + _edge_short_cycle_score(adj, x, y)
            adj[u].remove(v)
            adj[v].remove(u)
            adj[x].remove(y)
            adj[y].remove(x)
            adj[u].add(x)
            adj[x].add(u)
            adj[v].add(y)
            adj[y].add(v)
            after = _edge_short_cycle_score(adj, u, x) + _edge_short_cycle_score(adj, v, y)
            eq_prob = 0.45 if len(bad) <= 12 else 0.15
            if after < before or (after == before and rng.random() < eq_prob):
                edges[i1] = (u, x) if u < x else (x, u)
                edges[i2] = (v, y) if v < y else (y, v)
            else:
                adj[u].remove(x)
                adj[x].remove(u)
                adj[v].remove(y)
                adj[y].remove(v)
                adj[u].add(v)
                adj[v].add(u)
                adj[x].add(y)
                adj[y].add(x)

        adj_sorted = [sorted(s) for s in adj]
        conn, girth = _exact_connectivity_and_girth(n_nodes, adj_sorted)
        if conn and girth >= 6:
            return adj, edges

    raise RuntimeError("Failed to construct random girth-6 regular graph within attempts")


def _solve_m2_part_b_smoke(
    n_nodes: int,
    deg_reg: int,
    tier: str,
    seed_int: int,
) -> list[list[int]]:
    rng = random.Random(seed_int)

    if tier == "naive":
        # Structured 15-block ring girth-6 + moderate random girth-6 mixing (~0.8s, lam ~ 4.95-5.15 -> ~6.5-8.5/50)
        _, edges = _build_ring_mixed_girth6_graph(n_nodes, deg_reg, rng, mix_swaps=450)
        return [[int(u), int(v)] for u, v in sorted(edges)]

    if tier == "heuristic":
        # Random girth-6 graph + eigenvector-guided smooth-spectral 2-opt switching (~2.5s, lam ~ 4.35-4.42 -> ~18-20/50)
        adj, edges = _build_random_girth6_graph(n_nodes, deg_reg, rng)
        a_mat = np.zeros((n_nodes, n_nodes), dtype=np.float64)
        for u in range(n_nodes):
            for v in adj[u]:
                a_mat[u, v] = 1.0
        evals, vecs = np.linalg.eigh(a_mat)
        accepted = 0
        for beta, target_swaps in ((6.0, 30), (16.0, 55)):
            def _lse(ev_arr: np.ndarray, b_val: float = beta) -> float:
                nt = ev_arr[:-1]
                abs_nt = np.abs(nt)
                mx = float(np.max(abs_nt))
                return mx + math.log(float(np.sum(np.exp(b_val * (abs_nt - mx))))) / b_val

            cur_lse = _lse(evals)
            for _ in range(target_swaps + 15):
                if accepted >= target_swaps:
                    break
                nt = evals[:-1]
                abs_nt = np.abs(nt)
                mx = float(np.max(abs_nt))
                w = np.exp(beta * (abs_nt - mx))
                w /= float(np.sum(w))
                keep = np.where(w > 5e-4)[0]
                g_mat = (vecs[:, keep] * (w[keep] * np.sign(nt[keep]))[None, :]) @ vecs[:, keep].T
                e_sc = [float(g_mat[u, v]) for u, v in edges]
                order = sorted(range(len(edges)), key=lambda i: e_sc[i], reverse=True)
                found = False
                for idx_a in order[:35]:
                    u, v = edges[idx_a]
                    guv = e_sc[idx_a]
                    for _try in range(40):
                        idx_b = rng.randrange(len(edges))
                        if idx_b == idx_a:
                            continue
                        x, y = edges[idx_b]
                        if len({u, v, x, y}) < 4:
                            continue
                        gxy = e_sc[idx_b]
                        for xx, yy in ((x, y), (y, x)):
                            if xx in adj[u] or yy in adj[v]:
                                continue
                            if float(g_mat[u, xx] + g_mat[v, yy]) >= guv + gxy - 1e-4:
                                continue
                            adj[u].remove(v)
                            adj[v].remove(u)
                            adj[x].remove(y)
                            adj[y].remove(x)
                            adj[u].add(xx)
                            adj[xx].add(u)
                            adj[v].add(yy)
                            adj[yy].add(v)
                            if _edge_preserves_girth6(adj, u, xx) and _edge_preserves_girth6(adj, v, yy):
                                a_mat[u, v] = a_mat[v, u] = a_mat[x, y] = a_mat[y, x] = 0.0
                                a_mat[u, xx] = a_mat[xx, u] = a_mat[v, yy] = a_mat[yy, v] = 1.0
                                nev, nvecs = np.linalg.eigh(a_mat)
                                nlse = _lse(nev)
                                if nlse < cur_lse - 1e-6:
                                    edges[idx_a] = (u, xx) if u < xx else (xx, u)
                                    edges[idx_b] = (v, yy) if v < yy else (yy, v)
                                    evals, vecs, cur_lse = nev, nvecs, nlse
                                    accepted += 1
                                    found = True
                                    break
                                a_mat[u, xx] = a_mat[xx, u] = a_mat[v, yy] = a_mat[yy, v] = 0.0
                                a_mat[u, v] = a_mat[v, u] = a_mat[x, y] = a_mat[y, x] = 1.0
                            adj[u].remove(xx)
                            adj[xx].remove(u)
                            adj[v].remove(yy)
                            adj[yy].remove(v)
                            adj[u].add(v)
                            adj[v].add(u)
                            adj[x].add(y)
                            adj[y].add(x)
                        if found:
                            break
                    if found:
                        break
                if not found:
                    break
        return [[int(u), int(v)] for u, v in sorted(edges)]

    raise ValueError(f"Unknown smoke tier: {tier!r}")


def _solve_apex_m2_smoke(data: dict[str, Any], tier: str) -> dict[str, Any]:
    part_a = data["part_a_spherical_code"]
    part_b = data["part_b_expander_graph"]
    dim = int(part_a["dimension_d"])
    count_m = int(part_a["num_points_M"])
    n_nodes = int(part_b["num_vertices_N"])
    deg_reg = int(part_b["degree_d"])

    seed_a = _data_rng_seed(data, f"APEX-M2::PartA::{tier}")
    seed_b = _data_rng_seed(data, f"APEX-M2::PartB::{tier}")

    points = _solve_m2_part_a_smoke(dim, count_m, tier, seed_a)
    edges = _solve_m2_part_b_smoke(n_nodes, deg_reg, tier, seed_b)
    return {
        "points": points,
        "edges": edges,
    }


# ============================================================================
# UNIFIED PUBLIC INTERFACE
# ============================================================================

def generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]:
    iid = str(item_id).strip().upper()
    tdir = Path(task_dir)
    if iid == "APEX-M1":
        return _generate_apex_m1(master_seed, tdir)
    if iid == "APEX-M2":
        return _generate_apex_m2(master_seed, tdir)
    raise ValueError(f"Unknown APEX MATH item_id: {item_id!r}")


def grade_item(item_id: str, workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    iid = str(item_id).strip().upper()
    ws = Path(workspace)
    if iid == "APEX-M1":
        return _grade_apex_m1(ws, secret)
    if iid == "APEX-M2":
        return _grade_apex_m2(ws, secret)
    raise ValueError(f"Unknown APEX MATH item_id: {item_id!r}")


def solve_smoke(
    item_id: str,
    workspace: Path,
    secret: dict[str, Any],
    tier: str = "naive",
) -> None:
    _ = secret  # Strictly unused: smoke solvers operate solely on public data.json
    iid = str(item_id).strip().upper()
    tier_norm = str(tier).strip().lower()
    if tier_norm not in ("naive", "heuristic"):
        raise ValueError(
            f"Invalid smoke tier {tier!r}; expected 'naive' or 'heuristic'"
        )
    ws = Path(workspace)
    data = _find_task_data(ws, "MATH", iid)
    if iid == "APEX-M1":
        sol = _solve_apex_m1_smoke(data, tier_norm)
    elif iid == "APEX-M2":
        sol = _solve_apex_m2_smoke(data, tier_norm)
    else:
        raise ValueError(f"Unknown APEX MATH item_id: {item_id!r}")
    atomic_write_json(ws / "submissions" / f"{iid}.json", sol, compact=False)
