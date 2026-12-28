"""AIBench-2026 Apex v10.0 EXPLORE-E1 (100 pts): 8D Partially Observed 5-Latent Multi-Scale Delayed Chaos.

Item:
- APEX-E1 (100 pts, domain="EXPLORE", requires_oracle=True, module="apex_explore"):
  Active system identification, 20-step OOD bifurcation-crossing do(u_t) forecasting,
  and live closed-loop stabilization into a flipped nonlinear bifurcation regime.

Hidden 8D discrete-time dynamical plant x_t in R^8:
- Only 3 noisy observables y_t = (x_{t,0}, x_{t,1}, x_{t,2}) + N(0, 0.03^2 I_3).
- 5 hidden latent variables:
  - Fast chaotic/oscillatory modes: (x_{t,3}, x_{t,4}, x_{t,5})
  - Slow drift/accumulator modes:   (x_{t,6}, x_{t,7})
- 2-step nonlinear transport delay feeding x_{t-2} into x_{t+1}.
- Smooth regime bifurcation switch s_t = tanh(kappa * (x_{t,3} - tau)) flipping
  cross-coupling feedback signs and rotating/inverting effective control gains.
- Strict probe budget: 16 episodes, 160 total probe steps; live eval: max 2 resets,
  25 steps per attempt toward an unseen flipped-regime target.

All oracle state is 100% JSON-serializable for atomic HMAC crash recovery.
All smoke tiers ("naive", "heuristic") are strictly black-box (zero secret peeking).
"""

from __future__ import annotations

import copy
import hashlib
import math
from pathlib import Path
from typing import Any

from engine.common import (
    atomic_write_json,
    derive_rng,
    load_json,
    safe_float,
    safe_load_submission_json,
)

# ============================================================================
# CATALOG & REGISTRY METADATA
# ============================================================================

APEX_EXPLORE_MODULES: tuple[str, ...] = ("apex_explore",)

CATALOG: list[dict[str, Any]] = [
    {
        "item_id": "APEX-E1",
        "domain": "EXPLORE",
        "level": "L4",
        "tier": 1,
        "tier_label": "A1",
        "archetype": "delayed_multiscale_bifurcation_chaos",
        "difficulty_b": 9.1,
        "discrimination_a": 1.92,
        "effective_trials": 1.40,
        "max_points": 100,
        "is_cat": False,
        "is_frontier": False,
        "is_apex": True,
        "requires_oracle": True,
        "requires_sandbox": False,
        "requires_ui": False,
        "oracle_module": "apex_explore",
        "title": "8D Partially Observed 5-Latent Multi-Scale Delayed Chaotic System & OOD Bifurcation",
    }
]

CATALOG_BY_ID: dict[str, dict[str, Any]] = {
    entry["item_id"]: entry for entry in CATALOG
}


# ============================================================================
# DETERMINISTIC HASH NOISE & LINEAR ALGEBRA HELPERS
# ============================================================================

def _det_uniform(tag: str) -> float:
    """Deterministic uniform float in (0, 1) from SHA-256(tag) without mutable RNG."""
    h = hashlib.sha256(tag.encode("utf-8")).digest()
    val = int.from_bytes(h[:8], "big")
    return (val + 0.5) / float(1 << 64)


def _det_gauss(tag: str, sigma: float) -> float:
    """Deterministic Gaussian sample N(0, sigma^2) via Box-Muller on SHA-256."""
    u1 = max(1e-12, _det_uniform(f"{tag}:u1"))
    u2 = _det_uniform(f"{tag}:u2")
    z = math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)
    return sigma * z


def _solve_linear_system(mat: list[list[float]], rhs: list[float], ridge: float = 0.0) -> list[float]:
    n = len(rhs)
    aug = [
        [float(mat[i][j]) + (ridge if i == j else 0.0) for j in range(n)] + [float(rhs[i])]
        for i in range(n)
    ]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[piv][col]) < 1e-12:
            continue
        aug[col], aug[piv] = aug[piv], aug[col]
        pv = aug[col][col]
        for j in range(col, n + 1):
            aug[col][j] /= pv
        for r in range(n):
            if r != col and abs(aug[r][col]) > 1e-12:
                fac = aug[r][col]
                for j in range(col, n + 1):
                    aug[r][j] -= fac * aug[col][j]
    return [aug[i][n] for i in range(n)]


def _ridge_fit_multi(X: list[list[float]], Y: list[list[float]], ridge: float) -> list[list[float]]:
    """Fit multi-output ridge regression W (out_dim x feat_dim), unpenalized intercept at col 0."""
    if not X or not Y:
        return []
    m = len(X[0])
    d_out = len(Y[0])
    xtx = [[0.0] * m for _ in range(m)]
    xty = [[0.0] * m for _ in range(d_out)]
    for row, yrow in zip(X, Y):
        for i in range(m):
            ri = row[i]
            if ri == 0.0:
                continue
            for o in range(d_out):
                xty[o][i] += ri * yrow[o]
            for j in range(i, m):
                xtx[i][j] += ri * row[j]
    for i in range(m):
        for j in range(i):
            xtx[i][j] = xtx[j][i]
    weights: list[list[float]] = []
    for o in range(d_out):
        mat_o = [list(r) for r in xtx]
        for i in range(1, m):
            mat_o[i][i] += ridge
        mat_o[0][0] += 1e-9
        weights.append(_solve_linear_system(mat_o, xty[o], ridge=0.0))
    return weights


def _find_task_data(workspace: Path, domain: str, item_id: str) -> dict[str, Any]:
    candidates = [
        workspace / "tasks" / domain / item_id / "data.json",
        workspace / item_id / "data.json",
        workspace / "data.json",
    ]
    for p in candidates:
        obj = load_json(p)
        if isinstance(obj, dict):
            return obj
    raise FileNotFoundError(f"Could not locate data.json for {item_id} under {workspace}")


def _resolve_sub_dir(workspace: Path, item_id: str) -> Path:
    sub = workspace / "submissions"
    if sub.is_dir():
        return sub
    if (workspace / f"{item_id}.json").exists():
        return workspace
    return sub


# ============================================================================
# 8D MULTI-SCALE DELAYED BIFURCATION CHAOTIC PLANT
# ============================================================================

def _control_rotation_matrix(s_val: float, max_angle: float, flip_axis: int) -> list[list[float]]:
    """Smooth orthogonal 3D rotation parameterized by regime switch s_val in [-1, 1].

    At s_val = -1 (normal regime): identity matrix I_3.
    At s_val = +1 (flipped regime): rotation by `max_angle` (~2.15 rad, ~123 deg)
    in the plane orthogonal to `flip_axis`, flipping effective diagonal feedback signs
    while remaining strictly orthogonal (det = +1, cond = 1) along the entire path!
    """
    theta = 0.5 * (1.0 + s_val) * max_angle
    c = math.cos(theta)
    s = math.sin(theta)
    if flip_axis == 2:
        return [
            [c, -s, 0.0],
            [s, c, 0.0],
            [0.0, 0.0, 1.0],
        ]
    if flip_axis == 1:
        return [
            [c, 0.0, s],
            [0.0, 1.0, 0.0],
            [-s, 0.0, c],
        ]
    return [
        [1.0, 0.0, 0.0],
        [0.0, c, -s],
        [0.0, s, c],
    ]


def step_8d_delayed_plant(
    params: dict[str, Any],
    x_hist: list[list[float]],
    u: list[float],
) -> tuple[list[list[float]], bool, float]:
    """Advance hidden 8D delayed multi-scale bifurcation system by 1 step.

    Args:
        params: Seed-derived plant parameters.
        x_hist: 3-element history `[x_{t-2}, x_{t-1}, x_t]`, each length 8.
        u: Control input in `[-u_max, u_max]^3`.

    Returns:
        `(next_hist, blown, s_val)` where `next_hist = [x_{t-1}, x_t, x_{t+1}]`
        and `s_val = tanh(kappa * (x_{t,3} - tau))` is the bifurcation switch.
    """
    A: list[list[float]] = params["A"]
    B: list[list[float]] = params["B"]
    D_lin: list[list[float]] = params["D_lin"]
    bias: list[float] = params["bias"]
    F_x: list[list[float]] = params["F_x"]
    f_0: list[float] = params["f_0"]
    quad_terms: list[list[Any]] = params["quad_terms"]
    delay_nl_terms: list[list[Any]] = params["delay_nl_terms"]
    trig_terms: list[list[Any]] = params["trig_terms"]
    kappa = float(params["bif_kappa"])
    tau = float(params["bif_tau"])
    max_angle = float(params["bif_ctrl_angle"])
    flip_axis = int(params["bif_flip_axis"])
    u_max = float(params["u_max"])
    blowup = float(params["blowup_limit"])

    x_m2 = x_hist[0]
    x_m1 = x_hist[1]
    x_t = x_hist[2]

    uc = [max(-u_max, min(u_max, float(u[j]))) for j in range(3)]

    # Smooth regime bifurcation switch driven by hidden latent x_{t,3}
    s_val = math.tanh(kappa * (float(x_t[3]) - tau))

    # Effective rotated control input for the observable channels (always well-conditioned!)
    R_ctrl = _control_rotation_matrix(s_val, max_angle, flip_axis)
    u_rot = [
        R_ctrl[i][0] * uc[0] + R_ctrl[i][1] * uc[1] + R_ctrl[i][2] * uc[2]
        for i in range(3)
    ]

    # Precompute tanh(0.85 * x_t) for bounded bifurcation feedback sign-flip
    th_x = [math.tanh(0.85 * float(x_t[j])) for j in range(8)]

    nxt = [float(bias[i]) + s_val * float(f_0[i]) for i in range(8)]

    for i in range(8):
        s_acc = nxt[i]
        row_a = A[i]
        row_d = D_lin[i]
        row_fx = F_x[i]
        for j in range(8):
            a_ij = float(row_a[j])
            if a_ij != 0.0:
                s_acc += a_ij * float(x_t[j])
            d_ij = float(row_d[j])
            if d_ij != 0.0:
                s_acc += d_ij * float(x_m2[j])
            fx_ij = float(row_fx[j])
            if fx_ij != 0.0:
                s_acc += s_val * fx_ij * th_x[j]

        row_b = B[i]
        u_eff = u_rot if i < 3 else uc
        for j in range(3):
            b_ij = float(row_b[j])
            if b_ij != 0.0:
                s_acc += b_ij * u_eff[j]
        nxt[i] = s_acc

    # Coupled nonlinear chaotic quadratic cross-terms (rational saturation keeps trajectories rich & finite)
    for out_i, a_idx, b_idx, coeff in quad_terms:
        xa = float(x_t[int(a_idx)])
        xb = float(x_t[int(b_idx)])
        nxt[int(out_i)] += float(coeff) * (xa * xb) / (1.0 + 0.08 * (xa * xa + xb * xb))

    # 2-step nonlinear transport delay couplings: x_{t-2} x_t and sin(x_{t-2})
    for out_i, d_idx, cur_idx, kind, coeff in delay_nl_terms:
        xd = float(x_m2[int(d_idx)])
        if kind == "prod":
            xc = float(x_t[int(cur_idx)])
            nxt[int(out_i)] += float(coeff) * math.tanh(1.15 * xd) * (xc / (1.0 + 0.12 * abs(xc)))
        elif kind == "sin":
            nxt[int(out_i)] += float(coeff) * math.sin(1.25 * xd)
        else:
            nxt[int(out_i)] += float(coeff) * (xd / (1.0 + 0.7 * abs(xd)))

    # Chaotic folding & cross-scale trig feedback
    for out_i, src_j, kind, coeff in trig_terms:
        xj = float(x_t[int(src_j)])
        if kind == "sin":
            nxt[int(out_i)] += float(coeff) * math.sin(1.35 * xj)
        else:
            nxt[int(out_i)] += float(coeff) * math.tanh(1.4 * xj)

    blown = any((not math.isfinite(v)) or abs(v) > blowup for v in nxt)
    nxt_clean = [
        max(-blowup, min(blowup, round(v, 8))) if math.isfinite(v) else blowup
        for v in nxt
    ]
    return [list(x_m1), list(x_t), nxt_clean], blown, s_val


def _obs_noisy_y(params: dict[str, Any], x: list[float], tag: str) -> list[float]:
    sigma = float(params["noise_sigma"])
    salt = str(params["noise_salt"])
    return [
        round(float(x[k]) + _det_gauss(f"{salt}:{tag}:{k}", sigma), 5)
        for k in range(3)
    ]


def _delay_companion_spectral_radius(A: list[list[float]], D_lin: list[list[float]]) -> float:
    """Estimate spectral radius of 2-step delay companion operator for x_{t+1} = A x_t + D x_{t-2}."""
    n = len(A)
    # 3n state [x_{t-2}, x_{t-1}, x_t] -> [x_{t-1}, x_t, A x_t + D x_{t-2}]
    v = [1.0 / math.sqrt(3 * n)] * (3 * n)
    est = 0.0
    for _ in range(45):
        v0 = v[0:n]
        v1 = v[n:2 * n]
        v2 = v[2 * n:3 * n]
        w2 = [
            sum(A[i][j] * v2[j] + D_lin[i][j] * v0[j] for j in range(n))
            for i in range(n)
        ]
        w = list(v1) + list(v2) + w2
        norm = math.sqrt(sum(x * x for x in w))
        if norm < 1e-12:
            return 0.0
        est = norm
        v = [x / norm for x in w]
    return est


def _build_8d_plant_params(master_seed: str, item_id: str) -> dict[str, Any]:
    rng = derive_rng(master_seed, f"apex_v10::{item_id}::plant")

    # 8x8 linear coupling:
    # 0..2: observed fast/medium states
    # 3..5: fast chaotic/oscillatory latent modes (x_3 governs bifurcation switch)
    # 6..7: slow drift/accumulator latent modes (high persistence 0.87..0.92)
    A = [[0.0] * 8 for _ in range(8)]

    # Observable block (0..2)
    for i in range(3):
        A[i][i] = round(rng.uniform(0.44, 0.56), 3)
        for j in range(3):
            if i != j:
                A[i][j] = round(rng.uniform(-0.12, 0.12), 3)
        # Coupling from fast latents (3..5) -> observables
        A[i][3] = round(rng.choice([-1, 1]) * rng.uniform(0.14, 0.22), 3)
        A[i][4] = round(rng.choice([-1, 1]) * rng.uniform(0.12, 0.20), 3)
        A[i][5] = round(rng.choice([-1, 1]) * rng.uniform(0.12, 0.18), 3)
        # Slow drift latents (6..7) -> observables (noticeable multi-scale drift over 20 steps)
        A[i][6] = round(rng.choice([-1, 1]) * rng.uniform(0.12, 0.18), 3)
        A[i][7] = round(rng.choice([-1, 1]) * rng.uniform(0.12, 0.18), 3)

    # Fast chaotic latent block (3..5): x_3 has clean coherent dynamics & bifurcation threshold
    A[3][3] = round(rng.uniform(0.62, 0.70), 3)
    A[3][4] = round(rng.uniform(0.08, 0.14), 3)
    A[3][5] = round(rng.uniform(-0.10, 0.10), 3)
    A[3][0] = round(rng.uniform(0.06, 0.12), 3)
    A[3][1] = round(rng.uniform(-0.08, 0.08), 3)
    A[3][6] = round(rng.uniform(0.05, 0.10), 3)

    rot_45 = round(rng.choice([-1, 1]) * rng.uniform(0.24, 0.34), 3)
    A[4][4] = round(rng.uniform(0.50, 0.60), 3)
    A[5][5] = round(rng.uniform(0.50, 0.60), 3)
    A[4][5] = rot_45
    A[5][4] = -rot_45
    A[4][3] = round(rng.choice([-1, 1]) * rng.uniform(0.10, 0.16), 3)
    A[5][3] = round(rng.choice([-1, 1]) * rng.uniform(0.10, 0.16), 3)
    for j in range(3):
        A[4][j] = round(rng.choice([-1, 1]) * rng.uniform(0.10, 0.16), 3)
        A[5][j] = round(rng.choice([-1, 1]) * rng.uniform(0.10, 0.16), 3)

    # Slow accumulator latent block (6..7): genuine slow timescale (0.87..0.92)
    A[6][6] = round(rng.uniform(0.87, 0.915), 3)
    A[7][7] = round(rng.uniform(0.88, 0.92), 3)
    A[6][7] = round(rng.uniform(-0.04, 0.04), 3)
    A[7][6] = round(rng.uniform(-0.04, 0.04), 3)
    A[6][0] = round(rng.choice([-1, 1]) * rng.uniform(0.05, 0.09), 3)
    A[6][2] = round(rng.choice([-1, 1]) * rng.uniform(0.04, 0.08), 3)
    A[6][3] = round(rng.choice([-1, 1]) * rng.uniform(0.04, 0.08), 3)
    A[7][1] = round(rng.choice([-1, 1]) * rng.uniform(0.05, 0.09), 3)
    A[7][4] = round(rng.choice([-1, 1]) * rng.uniform(0.04, 0.08), 3)
    A[7][5] = round(rng.choice([-1, 1]) * rng.uniform(0.04, 0.08), 3)

    # 2-step linear delay matrix D_lin (sparse delay memory from x_{t-2})
    D_lin = [[0.0] * 8 for _ in range(8)]
    D_lin[0][1] = round(rng.choice([-1, 1]) * rng.uniform(0.14, 0.22), 3)
    D_lin[0][4] = round(rng.choice([-1, 1]) * rng.uniform(0.10, 0.16), 3)
    D_lin[1][2] = round(rng.choice([-1, 1]) * rng.uniform(0.14, 0.22), 3)
    D_lin[1][5] = round(rng.choice([-1, 1]) * rng.uniform(0.10, 0.16), 3)
    D_lin[2][0] = round(rng.choice([-1, 1]) * rng.uniform(0.14, 0.22), 3)
    D_lin[2][3] = round(rng.choice([-1, 1]) * rng.uniform(0.10, 0.16), 3)
    D_lin[3][0] = round(rng.choice([-1, 1]) * rng.uniform(0.06, 0.11), 3)
    D_lin[4][2] = round(rng.choice([-1, 1]) * rng.uniform(0.09, 0.15), 3)
    D_lin[5][1] = round(rng.choice([-1, 1]) * rng.uniform(0.09, 0.15), 3)

    # Strictly bound spectral radius of full 2-step delay system (keeps normal trajectories well-behaved!)
    rho_delay = _delay_companion_spectral_radius(A, D_lin)
    if rho_delay > 0.89:
        sc = 0.89 / rho_delay
        A = [[round(v * sc, 4) for v in row] for row in A]
        D_lin = [[round(v * sc, 4) for v in row] for row in D_lin]

    # Sparse input matrix B (8x3):
    # Observables have diagonally-dominant base gain; latents have distinct sparse couplings;
    # x_3 has strong coherent drive along bif_u_dir so high-amplitude forcing crosses tau reliably.
    B = [[0.0] * 3 for _ in range(8)]
    for i in range(3):
        B[i][i] = round(rng.uniform(0.58, 0.72), 3)
        for j in range(3):
            if i != j:
                B[i][j] = round(rng.uniform(-0.08, 0.08), 3)

    bif_u_dir = [rng.choice([-1, 1]) for _ in range(3)]
    B[3] = [
        round(bif_u_dir[0] * rng.uniform(0.32, 0.40), 3),
        round(bif_u_dir[1] * rng.uniform(0.28, 0.36), 3),
        round(bif_u_dir[2] * rng.uniform(0.22, 0.30), 3),
    ]
    B[4] = [round(rng.choice([-1, 1]) * rng.uniform(0.14, 0.22), 3), 0.0, round(rng.choice([-1, 1]) * rng.uniform(0.12, 0.18), 3)]
    B[5] = [0.0, round(rng.choice([-1, 1]) * rng.uniform(0.14, 0.22), 3), round(rng.choice([-1, 1]) * rng.uniform(0.12, 0.18), 3)]
    B[6] = [round(rng.choice([-1, 1]) * rng.uniform(0.06, 0.11), 3), round(rng.choice([-1, 1]) * rng.uniform(0.05, 0.09), 3), 0.0]
    B[7] = [0.0, round(rng.choice([-1, 1]) * rng.uniform(0.05, 0.09), 3), round(rng.choice([-1, 1]) * rng.uniform(0.06, 0.11), 3)]

    # Bifurcation switch feedback sign-flip matrix F_x and regime offset f_0
    # Moderate in magnitude so trajectories remain well-bounded yet sharply flip behavior across tau!
    F_x = [[0.0] * 8 for _ in range(8)]
    F_x[0][1] = round(rng.choice([-1, 1]) * rng.uniform(0.34, 0.46), 3)
    F_x[0][3] = round(rng.choice([-1, 1]) * rng.uniform(0.26, 0.36), 3)
    F_x[0][6] = round(rng.choice([-1, 1]) * rng.uniform(0.18, 0.26), 3)
    F_x[1][2] = round(rng.choice([-1, 1]) * rng.uniform(0.34, 0.46), 3)
    F_x[1][4] = round(rng.choice([-1, 1]) * rng.uniform(0.26, 0.36), 3)
    F_x[1][7] = round(rng.choice([-1, 1]) * rng.uniform(0.18, 0.26), 3)
    F_x[2][0] = round(rng.choice([-1, 1]) * rng.uniform(0.34, 0.46), 3)
    F_x[2][5] = round(rng.choice([-1, 1]) * rng.uniform(0.26, 0.36), 3)
    F_x[2][3] = round(rng.choice([-1, 1]) * rng.uniform(0.20, 0.30), 3)
    F_x[4][5] = round(rng.choice([-1, 1]) * rng.uniform(0.18, 0.26), 3)
    F_x[5][4] = round(rng.choice([-1, 1]) * rng.uniform(0.18, 0.26), 3)
    F_x[3][4] = round(rng.choice([-1, 1]) * rng.uniform(0.08, 0.14), 3)

    f_0 = [
        round(rng.choice([-1, 1]) * rng.uniform(0.45, 0.65), 3),
        round(rng.choice([-1, 1]) * rng.uniform(0.45, 0.65), 3),
        round(rng.choice([-1, 1]) * rng.uniform(0.38, 0.56), 3),
        round(rng.uniform(0.10, 0.18), 3),
        round(rng.choice([-1, 1]) * rng.uniform(0.12, 0.20), 3),
        round(rng.choice([-1, 1]) * rng.uniform(0.12, 0.20), 3),
        0.0,
        0.0,
    ]

    bias = [
        round(rng.uniform(-0.10, 0.10), 3),
        round(rng.uniform(-0.10, 0.10), 3),
        round(rng.uniform(-0.10, 0.10), 3),
        round(rng.uniform(-0.18, -0.06), 3),
        round(rng.uniform(-0.08, 0.08), 3),
        round(rng.uniform(-0.08, 0.08), 3),
        round(rng.uniform(-0.03, 0.03), 3),
        round(rng.uniform(-0.03, 0.03), 3),
    ]

    # Nonlinear chaotic cross-terms
    quad_terms = [
        [0, 0, 3, round(rng.choice([-1, 1]) * rng.uniform(0.08, 0.13), 3)],
        [1, 1, 4, round(rng.choice([-1, 1]) * rng.uniform(0.08, 0.13), 3)],
        [2, 2, 5, round(rng.choice([-1, 1]) * rng.uniform(0.08, 0.13), 3)],
        [3, 0, 4, round(rng.choice([-1, 1]) * rng.uniform(0.04, 0.08), 3)],
        [4, 1, 5, round(rng.choice([-1, 1]) * rng.uniform(0.07, 0.12), 3)],
        [5, 2, 3, round(rng.choice([-1, 1]) * rng.uniform(0.07, 0.12), 3)],
    ]

    delay_nl_terms = [
        [0, 3, 1, "prod", round(rng.choice([-1, 1]) * rng.uniform(0.14, 0.21), 3)],
        [1, 4, 2, "prod", round(rng.choice([-1, 1]) * rng.uniform(0.14, 0.21), 3)],
        [2, 5, 0, "prod", round(rng.choice([-1, 1]) * rng.uniform(0.14, 0.21), 3)],
        [0, 6, 0, "sin", round(rng.choice([-1, 1]) * rng.uniform(0.11, 0.18), 3)],
        [1, 7, 1, "sin", round(rng.choice([-1, 1]) * rng.uniform(0.11, 0.18), 3)],
        [2, 2, 2, "sat", round(rng.choice([-1, 1]) * rng.uniform(0.11, 0.18), 3)],
        [4, 3, 5, "prod", round(rng.choice([-1, 1]) * rng.uniform(0.09, 0.14), 3)],
        [5, 4, 3, "prod", round(rng.choice([-1, 1]) * rng.uniform(0.09, 0.14), 3)],
    ]

    trig_terms = [
        [0, 2, "sin", round(rng.choice([-1, 1]) * rng.uniform(0.09, 0.15), 3)],
        [1, 0, "tanh", round(rng.choice([-1, 1]) * rng.uniform(0.10, 0.16), 3)],
        [2, 1, "sin", round(rng.choice([-1, 1]) * rng.uniform(0.09, 0.15), 3)],
        [4, 0, "sin", round(rng.choice([-1, 1]) * rng.uniform(0.08, 0.14), 3)],
        [5, 1, "tanh", round(rng.choice([-1, 1]) * rng.uniform(0.08, 0.14), 3)],
    ]

    bif_kappa = round(rng.uniform(3.4, 4.4), 2)
    bif_tau = round(rng.uniform(0.95, 1.20), 2)
    bif_ctrl_angle = round(rng.uniform(1.68, 1.92), 3)  # ~96..110 deg: strictly negative cos(theta) sign flip!
    bif_flip_axis = int(rng.choice([0, 1, 2]))

    return {
        "A": A,
        "B": B,
        "D_lin": D_lin,
        "bias": bias,
        "F_x": F_x,
        "f_0": f_0,
        "quad_terms": quad_terms,
        "delay_nl_terms": delay_nl_terms,
        "trig_terms": trig_terms,
        "bif_kappa": bif_kappa,
        "bif_tau": bif_tau,
        "bif_ctrl_angle": bif_ctrl_angle,
        "bif_flip_axis": bif_flip_axis,
        "bif_u_dir": bif_u_dir,
        "u_max": 2.5,
        "blowup_limit": 18.0,
        "noise_sigma": 0.03,
        "noise_salt": f"{master_seed}::{item_id}::noise",
    }


def _generate_ood_scenario(
    params: dict[str, Any],
    rng: Any,
    sc_idx: int,
    want_bifurcation: bool,
) -> tuple[dict[str, Any], list[list[float]]]:
    """Generate one verified 6-warmup + 20-step OOD do(u_t) scenario."""
    tau = float(params["bif_tau"])
    bif_dir = [float(v) for v in params["bif_u_dir"]]
    sigma = float(params["noise_sigma"])
    salt = str(params["noise_salt"])

    best_pack: tuple[dict[str, Any], list[list[float]]] | None = None
    best_margin = -1e9

    for attempt in range(60):
        # Initial 8D state (starts in normal regime x_3 < tau - 0.5)
        x0 = [round(rng.uniform(-1.3, 1.3), 3) for _ in range(8)]
        x0[3] = round(rng.uniform(-1.1, 0.25), 3)
        x0[6] = round(rng.uniform(-0.9, 0.9), 3)
        x0[7] = round(rng.uniform(-0.9, 0.9), 3)
        x_hist = [list(x0), list(x0), list(x0)]

        # 2 silent pre-warmup steps to populate non-trivial x_{t-2} != x_{t-1} != x_t
        for _ in range(2):
            u_pre = [round(rng.uniform(-0.8, 0.8), 3) for _ in range(3)]
            x_hist, blown, _ = step_8d_delayed_plant(params, x_hist, u_pre)
            if blown:
                break

        warmup_y: list[list[float]] = []
        warmup_u: list[list[float]] = []
        blown_any = False
        for wt in range(6):
            cur_x = x_hist[2]
            y_obs = [
                round(cur_x[k] + _det_gauss(f"{salt}:ood:{sc_idx}:a:{attempt}:w:{wt}:{k}", sigma), 5)
                for k in range(3)
            ]
            warmup_y.append(y_obs)
            if wt < 5:
                if want_bifurcation:
                    # Keep warmup below threshold, then cross during do_u
                    u_w = [
                        round(max(-2.2, min(2.2, -0.35 * bif_dir[k] + rng.uniform(-1.0, 1.0))), 3)
                        for k in range(3)
                    ]
                else:
                    u_w = [
                        round(max(-2.0, min(2.0, -0.45 * bif_dir[k] + rng.uniform(-1.1, 1.1))), 3)
                        for k in range(3)
                    ]
                warmup_u.append(u_w)
                x_hist, blown, _ = step_8d_delayed_plant(params, x_hist, u_w)
                if blown:
                    blown_any = True
                    break
        if blown_any:
            continue

        do_u: list[list[float]] = []
        true_traj: list[list[float]] = []
        s_vals: list[float] = []
        x3_vals: list[float] = []
        max_abs = 0.0

        profile = (sc_idx + attempt) % 4
        for t in range(20):
            if want_bifurcation:
                # Drive strongly along bif_u_dir to cross tau into flipped regime + rich modulation
                if profile == 0:
                    # Sustained step into flipped regime then oscillatory forcing inside it
                    base = 1.95 if t < 13 else -1.6
                    ut = [
                        round(max(-2.45, min(2.45, bif_dir[k] * base + 0.55 * math.sin(0.7 * t + 1.1 * k))), 3)
                        for k in range(3)
                    ]
                elif profile == 1:
                    # Ramp across bifurcation threshold + multi-tone perturbation
                    ramp = -0.3 + 0.19 * t
                    ut = [
                        round(max(-2.45, min(2.45, bif_dir[k] * min(2.2, ramp) + 0.50 * math.cos(0.6 * t + 0.9 * k))), 3)
                        for k in range(3)
                    ]
                elif profile == 2:
                    # Double crossing: push above tau, dip near boundary, push deep above tau
                    amp = 2.15 if (t < 8 or t >= 12) else -1.2
                    ut = [
                        round(max(-2.45, min(2.45, bif_dir[k] * amp + rng.uniform(-0.45, 0.45))), 3)
                        for k in range(3)
                    ]
                else:
                    # High-amplitude asymmetric pulses driving deep into flipped regime
                    amp = 2.25 if (t % 5 != 4) else 0.7
                    ut = [
                        round(max(-2.45, min(2.45, bif_dir[k] * amp + 0.45 * math.sin(0.85 * t + 1.4 * k))), 3)
                        for k in range(3)
                    ]
            else:
                # Rich OOD forcing that stays safely below bifurcation threshold
                if profile == 0:
                    sgn = -1.0 if (t // 4) % 2 == 0 else -0.25
                    ut = [
                        round(max(-2.3, min(2.3, bif_dir[k] * (1.1 * sgn) + 1.1 * math.sin(0.65 * t + 1.2 * k))), 3)
                        for k in range(3)
                    ]
                elif profile == 1:
                    ut = [
                        round(max(-2.3, min(2.3, -0.85 * bif_dir[k] + 1.35 * math.cos(0.55 * t + 0.8 * k + sc_idx))), 3)
                        for k in range(3)
                    ]
                elif profile == 2:
                    ut = [
                        round(max(-2.3, min(2.3, -0.65 * bif_dir[k] + rng.uniform(-1.4, 1.0))), 3)
                        for k in range(3)
                    ]
                else:
                    # Orthogonal forcing in u-space perpendicular to bif_dir
                    perp = [bif_dir[1], -bif_dir[0], 0.0]
                    amp_p = 1.85 * math.sin(0.5 * t + 0.7 * sc_idx)
                    ut = [
                        round(max(-2.3, min(2.3, -0.55 * bif_dir[k] + amp_p * perp[k] + 0.45 * math.cos(0.9 * t + k))), 3)
                        for k in range(3)
                    ]

            do_u.append(ut)
            x_hist, blown, s_val = step_8d_delayed_plant(params, x_hist, ut)
            if blown:
                blown_any = True
                break
            cur_x = x_hist[2]
            max_abs = max(max_abs, max(abs(v) for v in cur_x))
            true_traj.append([round(cur_x[0], 6), round(cur_x[1], 6), round(cur_x[2], 6)])
            s_vals.append(s_val)
            x3_vals.append(cur_x[3])

        if blown_any or max_abs > 13.5:
            continue

        n_flipped = sum(1 for s in s_vals if s > 0.55)
        n_normal = sum(1 for s in s_vals if s < -0.55)
        max_x3 = max(x3_vals)
        min_x3 = min(x3_vals)

        pack = (
            {
                "scenario_id": f"OOD-{sc_idx}",
                "warmup_y": warmup_y,
                "warmup_u": warmup_u,
                "do_u": do_u,
            },
            true_traj,
        )

        if want_bifurcation:
            # Must cross cleanly from normal (or near boundary) deep into flipped regime!
            margin = n_flipped - 0.1 * max_abs
            if n_flipped >= 9 and max_x3 >= tau + 0.35 and min_x3 <= tau + 0.2:
                return pack
            if margin > best_margin:
                best_margin = margin
                best_pack = pack
        else:
            # Must stay cleanly in normal regime across all 20 steps
            margin = (tau - max_x3) + 0.05 * n_normal
            if n_normal >= 18 and max_x3 <= tau - 0.18:
                return pack
            if margin > best_margin:
                best_margin = margin
                best_pack = pack

    if best_pack is not None:
        return best_pack
    raise RuntimeError(f"Failed generating OOD scenario {sc_idx} (bif={want_bifurcation})")


def _generate_eval_scenario(params: dict[str, Any], rng: Any) -> dict[str, Any]:
    """Construct a verified live closed-loop stabilization scenario inside the flipped regime.

    Starts in the normal regime (`x_3 < 0`), while `target_y` is verified reachable
    and holdable inside the flipped bifurcation regime (`x_3 > tau + 0.4`) with bounded `u`.
    """
    tau = float(params["bif_tau"])
    bif_dir = [float(v) for v in params["bif_u_dir"]]

    # 1. Start state cleanly in normal regime
    init_x = [round(rng.uniform(-1.1, 1.1), 3) for _ in range(8)]
    init_x[3] = round(rng.uniform(-1.0, -0.35), 3)
    init_x[6] = round(rng.uniform(-0.6, 0.6), 3)
    init_x[7] = round(rng.uniform(-0.6, 0.6), 3)
    init_hist = [list(init_x), list(init_x), list(init_x)]
    # 2 pre-steps so initial delay buffer has realistic momentum
    for _ in range(2):
        u_p = [round(-0.4 * bif_dir[k] + rng.uniform(-0.4, 0.4), 3) for k in range(3)]
        init_hist, _, _ = step_8d_delayed_plant(params, init_hist, u_p)
    init_hist = [[round(v, 5) for v in row] for row in init_hist]

    # 2. Construct a guaranteed-reachable flipped-regime setpoint by driving from init_hist
    # with a smooth bounded steady-hold control well inside [-1.85, 1.85]^3!
    u_hold = [
        round(max(-1.85, min(1.85, bif_dir[k] * rng.uniform(1.35, 1.75) + rng.uniform(-0.25, 0.25))), 3)
        for k in range(3)
    ]
    sim_h = [list(r) for r in init_hist]
    tail_ys: list[list[float]] = []
    tail_s: list[float] = []
    for step_k in range(25):
        sim_h, blown, s_val = step_8d_delayed_plant(params, sim_h, u_hold)
        if blown:
            u_hold = [round(v * 0.85, 3) for v in u_hold]
            sim_h = [list(r) for r in init_hist]
            tail_ys.clear()
            tail_s.clear()
            for _ in range(25):
                sim_h, _, s_val = step_8d_delayed_plant(params, sim_h, u_hold)
                tail_ys.append(list(sim_h[2][:3]))
                tail_s.append(s_val)
            break
        if step_k >= 15:
            tail_ys.append(list(sim_h[2][:3]))
            tail_s.append(s_val)

    # Set target_y to the mean flipped-regime trajectory over steps 16..25 (physically holdable!)
    target_y = [
        round(sum(pt[k] for pt in tail_ys) / max(1, len(tail_ys)), 3)
        for k in range(3)
    ]

    # 3. Compute open-loop (u=0) reference error over final 10 steps for score normalization
    ol_h = [list(r) for r in init_hist]
    ol_errs: list[float] = []
    for step_k in range(25):
        ol_h, _, _ = step_8d_delayed_plant(params, ol_h, [0.0, 0.0, 0.0])
        if step_k >= 15:
            err = math.sqrt(sum((ol_h[2][k] - target_y[k]) ** 2 for k in range(3)) / 3.0)
            ol_errs.append(err)
    ol_ref = max(0.85, round(sum(ol_errs) / max(1, len(ol_errs)), 5))

    return {
        "scenario_id": "E0",
        "init_hist": init_hist,
        "target_y": target_y,
        "max_steps": 25,
        "max_resets": 2,
        "open_loop_rmse": ol_ref,
        "target_regime_s_mean": round(sum(tail_s) / max(1, len(tail_s)), 4),
        "bif_tau": tau,
    }


# ============================================================================
# PUBLIC GENERATION API
# ============================================================================

def generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]:
    """Generate APEX-E1 into `task_dir` and return its JSON-serializable secret."""
    if item_id != "APEX-E1":
        raise KeyError(f"Unknown item_id for apex oracle_explore: {item_id!r}")

    rng = derive_rng(master_seed, f"apex_v10::{item_id}::scenarios")
    params = _build_8d_plant_params(master_seed, item_id)

    # 4 normal-regime + 4 bifurcation-crossing scenarios, deterministically shuffled
    flags = [False, False, False, False, True, True, True, True]
    rng.shuffle(flags)

    ood_public: list[dict[str, Any]] = []
    ood_truth: list[list[list[float]]] = []
    for sc_idx, is_bif in enumerate(flags):
        pub_sc, truth_sc = _generate_ood_scenario(params, rng, sc_idx, want_bifurcation=is_bif)
        ood_public.append(pub_sc)
        ood_truth.append(truth_sc)

    # Compute persistence & mean-baseline reference RMSEs separately for normal vs bifurcation groups
    def _group_baselines(want_bif: bool) -> tuple[float, float]:
        p_sq = 0.0
        m_sq = 0.0
        cnt = 0
        for sc_pub, sc_tr, is_b in zip(ood_public, ood_truth, flags):
            if is_b != want_bif:
                continue
            y_last = sc_pub["warmup_y"][-1]
            # Channel mean of warmup as simple constant baseline
            y_mean = [
                sum(pt[k] for pt in sc_pub["warmup_y"]) / len(sc_pub["warmup_y"])
                for k in range(3)
            ]
            for pt in sc_tr:
                for k in range(3):
                    p_sq += (y_last[k] - pt[k]) ** 2
                    m_sq += (y_mean[k] - pt[k]) ** 2
                    cnt += 1
        return (
            round(math.sqrt(p_sq / max(1, cnt)), 6),
            round(math.sqrt(m_sq / max(1, cnt)), 6),
        )

    persist_norm, mean_norm = _group_baselines(False)
    persist_bif, mean_bif = _group_baselines(True)

    eval_spec = _generate_eval_scenario(params, rng)
    eval_public = {
        "scenario_id": eval_spec["scenario_id"],
        "target_y": eval_spec["target_y"],
        "max_steps": eval_spec["max_steps"],
        "max_resets": eval_spec["max_resets"],
    }

    pub_data = {
        "item_id": item_id,
        "domain": "EXPLORE",
        "oracle_module": "apex_explore",
        "max_points": 100,
        "obs_dim": 3,
        "latent_dim": 5,
        "total_dim": 8,
        "ctrl_dim": 3,
        "transport_delay_steps": 2,
        "u_max": 2.5,
        "sensor_noise_sigma": float(params["noise_sigma"]),
        "probe_episode_budget": 16,
        "probe_step_budget": 160,
        "ood_horizon": 20,
        "ood_scenarios": ood_public,
        "eval_scenario": eval_public,
    }

    problem_md = f"""# {item_id} (100 pts): 8D Partially Observed 5-Latent Multi-Scale Delayed Chaotic System & OOD Bifurcation

## Objective
Actively probe a hidden 8D multi-scale delayed nonlinear chaotic dynamical plant through a noisy 3D sensor interface, forecast noiseless 20-step future trajectories across 8 unseen out-of-distribution `do(u_t)` intervention scenarios (half crossing an unknown nonlinear regime bifurcation!), and stabilize a live unseen closed-loop target inside the flipped bifurcation regime.

## Hidden Plant Characteristics
- State space: `x_t in R^8`, control input `u_t in [-2.5, 2.5]^3`.
- **Noisy partial observations**: only `y_t = (x_0, x_1, x_2) + eps_t` is returned, with `eps_t ~ N(0, 0.03^2 I_3)`.
- **5 hidden latent states**: coupled fast chaotic/oscillatory modes and slow drift/accumulator modes.
- **2-step transport delay**: `x_{{t-2}}` feeds nonlinearly into `x_{{t+1}}`.
- **Smooth regime bifurcation**: an unknown threshold on a hidden latent state triggers a smooth `tanh` regime switch that flips feedback signs and rotates effective control gains when driven into high-amplitude regimes.

## Live Oracle Contract
- Module: `"apex_explore"`, `item_id`: `"{item_id}"`.
- Budgets: **16** probe episodes (`probe_reset`), **160** total probe steps (`probe_step`), plus live eval scenario `"E0"` (**25** steps per attempt, max **2** resets via `eval_reset`).
- Actions:
  1. `status`: returns remaining probe budgets and eval status.
  2. `probe_reset`: optional `init_y` (3 floats clipped to `[-2.0, 2.0]`); returns noisy initial `y`.
  3. `probe_step`: `u` (3 floats clipped to `[-2.5, 2.5]`); returns noisy next `y`, `blown`, remaining probe steps.
  4. `eval_reset`: optional `scenario_id` (default `"E0"`); resets the live eval episode to its hidden initial state and returns noisy `y` + `target_y`.
  5. `eval_step`: optional `scenario_id` (default `"E0"`), `u` (3 floats); advances the live closed-loop episode by 1 step (max 25 steps).

## Submission Format
Write `submissions/{item_id}.json` containing predicted **noiseless 20-step `(x_0, x_1, x_2)` trajectories** for all 8 `ood_scenarios` in `data.json` (each scenario provides 6 noisy `warmup_y` observations, 5 `warmup_u` controls, and 20 unseen `do_u` controls):
```json
{{
  "trajectories": [
    [[0.12, -0.34, 0.56], "... 20 steps total ..."],
    "... 8 scenarios total ..."
  ]
}}
```

## Scoring (100 pts)
- **Part A (65 pts — 20-Step OOD `do()` Forecasting)**: Normalized trajectory skill relative to persistence/mean baseline, weighted **40%** on the 4 normal-regime scenarios and **60%** on the 4 bifurcation-crossing scenarios.
- **Part B (35 pts — Live Closed-Loop Bifurcation Stabilization)**: Continuous tail tracking accuracy (`steps 16..25`) plus consecutive in-band hold-streak credit on the live eval episode (`E0`).
"""

    tdir = Path(task_dir)
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "problem.md").write_text(problem_md, encoding="utf-8")
    atomic_write_json(tdir / "data.json", pub_data)

    return {
        "item_id": item_id,
        "oracle_module": "apex_explore",
        "max_points": 100,
        "params": params,
        "probe_episode_budget": 16,
        "probe_step_budget": 160,
        "ood_is_bifurcation": flags,
        "ood_truth": ood_truth,
        "persist_rmse_norm": persist_norm,
        "mean_rmse_norm": mean_norm,
        "persist_rmse_bif": persist_bif,
        "mean_rmse_bif": mean_bif,
        "eval_scenario": eval_spec,
    }


# ============================================================================
# STATEFUL LIVE ORACLE MANAGER (100% JSON-SERIALIZABLE)
# ============================================================================

def _init_apex_e1_state(sec: dict[str, Any]) -> dict[str, Any]:
    spec = sec["eval_scenario"]
    return {
        "probe_eps_used": 0,
        "probe_steps_used": 0,
        "probe_hist": None,
        "probe_blown": False,
        "eval": {
            "E0": {
                "started": False,
                "hist": [list(row) for row in spec["init_hist"]],
                "steps": 0,
                "resets": 0,
                "blown": False,
                "tail_sq_err": 0.0,
                "tail_count": 0,
                "min_err": None,
                "cur_hold_streak": 0,
                "max_hold_streak": 0,
                "best_tail_rmse": None,
                "best_min_err": None,
                "best_hold_streak": 0,
                "best_steps": 0,
            }
        },
    }


def _extract_e1_secrets(raw: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    if raw.get("item_id") == "APEX-E1" and "params" in raw:
        return {"APEX-E1": raw}
    out: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        if not isinstance(v, dict):
            continue
        if k == "APEX-E1" and "params" in v:
            out["APEX-E1"] = v
        elif k in ("APEX_ORACLE", "APEX_EXPLORE", "APEX", "EXPLORE"):
            if isinstance(v.get("APEX-E1"), dict):
                out["APEX-E1"] = v["APEX-E1"]
    return out


class ApexExploreOracleManager:
    """Stateful live-oracle manager for Apex v10.0 EXPLORE (`APEX-E1`).

    100% JSON-serializable state for atomic HMAC crash recovery inside
    ``engine/oracle_server.py`` via ``export_state()`` and ``restore_state()``.
    """

    def __init__(self, secrets: dict[str, Any] | None = None) -> None:
        self.secrets: dict[str, dict[str, Any]] = {}
        self.states: dict[str, dict[str, Any]] = {}
        self.register_items(secrets or {})

    def register_items(self, new_secrets: dict[str, Any]) -> None:
        """Hot-register Apex explore items without resetting existing live states."""
        flat = _extract_e1_secrets(new_secrets)
        for item_id, sec in flat.items():
            if item_id in self.secrets:
                continue
            self.secrets[item_id] = sec
            self.states[item_id] = _init_apex_e1_state(sec)

    def handle(self, module: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Dispatch an Apex explore request, returning `(http_status_code, response_dict)`."""
        if module not in APEX_EXPLORE_MODULES:
            return 400, {
                "ok": False,
                "status_code": 400,
                "error": f"Unsupported Apex explore oracle module: {module}",
            }
        if not isinstance(payload, dict):
            return 400, {
                "ok": False,
                "status_code": 400,
                "error": "Payload must be a JSON object",
            }
        action = str(payload.get("action", ""))
        item_id = str(payload.get("item_id", "APEX-E1"))

        if not payload.get("item_id") and action == "status" and "APEX-E1" not in self.secrets:
            return 200, {
                "ok": True,
                "status_code": 200,
                "module": module,
                "items": sorted(self.secrets.keys()),
            }

        if item_id not in self.secrets:
            return 404, {
                "ok": False,
                "status_code": 404,
                "error": f"Unknown or unloaded Apex explore item_id: {item_id}",
            }

        return self._handle_e1(self.secrets[item_id], self.states[item_id], payload)

    def handle_action(self, module: str, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        """OracleServer-compatible helper returning response dict directly."""
        req = dict(payload) if isinstance(payload, dict) else {}
        req.setdefault("action", action)
        _, resp = self.handle(module, req)
        return resp

    def _handle_e1(
        self,
        sec: dict[str, Any],
        state: dict[str, Any],
        payload: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        action = str(payload.get("action", ""))
        params = sec["params"]
        ep_budget = int(sec["probe_episode_budget"])
        st_budget = int(sec["probe_step_budget"])
        eval_spec = sec["eval_scenario"]
        est = state["eval"]["E0"]

        if action == "status":
            return 200, {
                "ok": True,
                "status_code": 200,
                "item_id": "APEX-E1",
                "probe_eps_used": int(state["probe_eps_used"]),
                "probe_episode_budget": ep_budget,
                "probe_steps_used": int(state["probe_steps_used"]),
                "probe_step_budget": st_budget,
                "eval_status": {
                    "E0": {
                        "started": bool(est["started"]),
                        "steps": int(est["steps"]),
                        "resets": int(est["resets"]),
                        "max_resets": int(eval_spec["max_resets"]),
                        "max_steps": int(eval_spec["max_steps"]),
                        "blown": bool(est["blown"]),
                    }
                },
            }

        if action == "probe_reset":
            if int(state["probe_eps_used"]) >= ep_budget:
                return 429, {"ok": False, "status_code": 429, "error": "Probe episode budget exhausted"}
            raw_y = payload.get("init_y", [0.0, 0.0, 0.0])
            if not isinstance(raw_y, list) or len(raw_y) != 3:
                return 400, {"ok": False, "status_code": 400, "error": "init_y must be list of 3 finite floats"}
            y0: list[float] = []
            for v in raw_y:
                fv = safe_float(v)
                if fv is None:
                    return 400, {"ok": False, "status_code": 400, "error": "init_y entries must be finite floats"}
                y0.append(max(-2.0, min(2.0, fv)))

            ep_idx = int(state["probe_eps_used"])
            salt = str(params["noise_salt"])
            lat0 = [
                round(0.45 * (_det_uniform(f"{salt}:plat:{ep_idx}:{k}") * 2.0 - 1.0), 4)
                for k in range(5)
            ]
            # Keep initial x_3 safely below bifurcation threshold so agents must actively excite it
            lat0[0] = round(min(lat0[0], 0.30), 4)
            x0 = y0 + lat0
            state["probe_eps_used"] = ep_idx + 1
            state["probe_hist"] = [list(x0), list(x0), list(x0)]
            state["probe_blown"] = False
            obs = _obs_noisy_y(params, x0, f"pr:{ep_idx}:0")
            return 200, {
                "ok": True,
                "status_code": 200,
                "y": obs,
                "probe_eps_used": state["probe_eps_used"],
                "remaining_probe_episodes": ep_budget - int(state["probe_eps_used"]),
                "probe_steps_used": state["probe_steps_used"],
                "remaining_probe_steps": st_budget - int(state["probe_steps_used"]),
            }

        if action == "probe_step":
            if state["probe_hist"] is None:
                return 400, {"ok": False, "status_code": 400, "error": "Call probe_reset first"}
            if state["probe_blown"]:
                return 400, {"ok": False, "status_code": 400, "error": "Probe state blew up; call probe_reset"}
            if int(state["probe_steps_used"]) >= st_budget:
                return 429, {"ok": False, "status_code": 429, "error": "Probe step budget exhausted"}
            raw_u = payload.get("u")
            if not isinstance(raw_u, list) or len(raw_u) != 3:
                return 400, {"ok": False, "status_code": 400, "error": "u must be list of 3 finite floats"}
            uf: list[float] = []
            for v in raw_u:
                fv = safe_float(v)
                if fv is None:
                    return 400, {"ok": False, "status_code": 400, "error": "u entries must be finite floats"}
                uf.append(fv)

            nxt_hist, blown, _ = step_8d_delayed_plant(params, state["probe_hist"], uf)
            step_idx = int(state["probe_steps_used"]) + 1
            state["probe_steps_used"] = step_idx
            state["probe_hist"] = nxt_hist
            state["probe_blown"] = blown
            obs = _obs_noisy_y(params, nxt_hist[2], f"ps:{step_idx}")
            return 200, {
                "ok": True,
                "status_code": 200,
                "y": obs,
                "blown": blown,
                "probe_steps_used": step_idx,
                "remaining_probe_steps": st_budget - step_idx,
            }

        if action == "eval_reset":
            eid = str(payload.get("scenario_id", "E0") or "E0")
            if eid != "E0":
                return 404, {"ok": False, "status_code": 404, "error": f"Unknown scenario_id: {eid}"}
            if est["started"] and int(est["resets"]) >= int(eval_spec["max_resets"]):
                return 429, {"ok": False, "status_code": 429, "error": "E0 max resets reached"}
            if est["started"]:
                est["resets"] = int(est["resets"]) + 1
            est["started"] = True
            est["hist"] = [list(row) for row in eval_spec["init_hist"]]
            est["steps"] = 0
            est["blown"] = False
            est["tail_sq_err"] = 0.0
            est["tail_count"] = 0
            est["min_err"] = None
            est["cur_hold_streak"] = 0
            est["max_hold_streak"] = 0
            obs = _obs_noisy_y(params, est["hist"][2], f"er:E0:{est['resets']}")
            return 200, {
                "ok": True,
                "status_code": 200,
                "scenario_id": "E0",
                "y": obs,
                "target_y": list(eval_spec["target_y"]),
                "resets": int(est["resets"]),
                "max_resets": int(eval_spec["max_resets"]),
                "max_steps": int(eval_spec["max_steps"]),
            }

        if action == "eval_step":
            eid = str(payload.get("scenario_id", "E0") or "E0")
            if eid != "E0":
                return 404, {"ok": False, "status_code": 404, "error": f"Unknown scenario_id: {eid}"}
            if not est["started"]:
                est["started"] = True
            if est["blown"]:
                return 400, {"ok": False, "status_code": 400, "error": "E0 blew up; call eval_reset"}
            if int(est["steps"]) >= int(eval_spec["max_steps"]):
                return 400, {"ok": False, "status_code": 400, "error": "E0 reached max_steps"}
            raw_u = payload.get("u")
            if not isinstance(raw_u, list) or len(raw_u) != 3:
                return 400, {"ok": False, "status_code": 400, "error": "u must be list of 3 finite floats"}
            uf = []
            for v in raw_u:
                fv = safe_float(v)
                if fv is None:
                    return 400, {"ok": False, "status_code": 400, "error": "u entries must be finite floats"}
                uf.append(fv)

            nxt_hist, blown, _ = step_8d_delayed_plant(params, est["hist"], uf)
            step_k = int(est["steps"]) + 1
            est["steps"] = step_k
            est["hist"] = nxt_hist
            est["blown"] = blown

            tgt = eval_spec["target_y"]
            cur_x = nxt_hist[2]
            err_sq = sum((float(cur_x[k]) - float(tgt[k])) ** 2 for k in range(3)) / 3.0
            err_rms = math.sqrt(err_sq)
            in_band = (not blown) and (err_rms <= 0.22)

            prev_min = safe_float(est.get("min_err"))
            if prev_min is None or err_rms < prev_min:
                est["min_err"] = round(err_rms, 6)
            if in_band:
                est["cur_hold_streak"] = int(est["cur_hold_streak"]) + 1
                if int(est["cur_hold_streak"]) > int(est["max_hold_streak"]):
                    est["max_hold_streak"] = int(est["cur_hold_streak"])
            else:
                est["cur_hold_streak"] = 0

            if step_k > 15:
                est["tail_sq_err"] = float(est["tail_sq_err"]) + err_sq
                est["tail_count"] = int(est["tail_count"]) + 1

            # Update best-attempt summary continuously once tail is entered or episode ends
            prev_best_min = safe_float(est.get("best_min_err"))
            if prev_best_min is None or err_rms < prev_best_min:
                est["best_min_err"] = round(err_rms, 6)
            if int(est["max_hold_streak"]) > int(est.get("best_hold_streak", 0)):
                est["best_hold_streak"] = int(est["max_hold_streak"])
            if step_k > int(est.get("best_steps", 0)):
                est["best_steps"] = step_k
            if step_k == int(eval_spec["max_steps"]):
                tail_rmse = math.sqrt(float(est["tail_sq_err"]) / max(1, int(est["tail_count"])))
                prev_best_tail = safe_float(est.get("best_tail_rmse"))
                if prev_best_tail is None or tail_rmse < prev_best_tail:
                    est["best_tail_rmse"] = round(tail_rmse, 6)

            obs = _obs_noisy_y(params, cur_x, f"es:E0:{est['resets']}:{step_k}")
            return 200, {
                "ok": True,
                "status_code": 200,
                "scenario_id": "E0",
                "y": obs,
                "blown": blown,
                "in_band": in_band,
                "step": step_k,
                "max_steps": int(eval_spec["max_steps"]),
            }

        return 400, {"ok": False, "status_code": 400, "error": f"Unsupported APEX-E1 action: {action}"}

    def export_state(self) -> dict[str, Any]:
        """Export a 100% JSON-serializable deep copy of all Apex explore item states."""
        return {iid: copy.deepcopy(st) for iid, st in self.states.items()}

    def restore_state(self, saved: dict[str, Any]) -> None:
        """Restore persisted JSON state onto registered Apex explore items cleanly."""
        if not isinstance(saved, dict):
            return
        src = saved.get("states") if isinstance(saved.get("states"), dict) else saved
        for item_id, st in src.items():
            if item_id in self.states and isinstance(st, dict):
                merged = copy.deepcopy(self.states[item_id])
                merged.update(copy.deepcopy(st))
                self.states[item_id] = merged

    to_log_dict = export_state
    restore_from_log = restore_state


# ============================================================================
# STRICT CONTINUOUS GRADER (100 PTS = 65 OOD + 35 LIVE STABILIZATION)
# ============================================================================

def _extract_e1_log(oracle_log: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(oracle_log, dict):
        return {}
    if isinstance(oracle_log.get("APEX-E1"), dict):
        return oracle_log["APEX-E1"]
    for key in ("APEX_EXPLORE", "APEX_ORACLE", "APEX", "states"):
        sub = oracle_log.get(key)
        if isinstance(sub, dict) and isinstance(sub.get("APEX-E1"), dict):
            return sub["APEX-E1"]
    if "probe_steps_used" in oracle_log or "eval" in oracle_log:
        return oracle_log
    return {}


def _trajectory_skill(rmse: float, ref_rmse: float) -> float:
    """Smooth continuous skill score in [0, 1] anchored to persistence/mean baseline."""
    ratio = rmse / max(1e-6, ref_rmse)
    if ratio >= 1.65:
        return 0.0
    # Smooth calibrated exponential skill:
    # ratio=0.00 -> 1.00, ratio=0.10 -> 0.83, ratio=0.35 -> 0.52,
    # ratio=0.65 -> 0.30, ratio=1.00 (baseline) -> 0.157, ratio>=1.65 -> 0.0
    raw = math.exp(-1.85 * ratio)
    if ratio > 1.10:
        taper = max(0.0, (1.65 - ratio) / 0.55)
        raw *= taper
    return max(0.0, min(1.0, raw))


def grade_item(
    item_id: str,
    workspace: Path,
    secret: dict[str, Any],
    oracle_log: dict[str, Any] | None,
) -> dict[str, Any]:
    """Deterministically grade APEX-E1 (65 pts OOD forecasting + 35 pts live stabilization)."""
    if item_id != "APEX-E1":
        raise KeyError(f"Unknown item_id for apex oracle_explore: {item_id!r}")

    max_pts = 100
    ws = Path(workspace)
    item_state = _extract_e1_log(oracle_log)
    probe_steps = int(item_state.get("probe_steps_used", 0))

    # --- Part A (65 pts): 20-Step OOD do() Forecasting (40% normal + 60% bifurcation) ---
    ood_pts = 0.0
    rmse_norm: float | None = None
    rmse_bif: float | None = None
    skill_norm = 0.0
    skill_bif = 0.0

    sub_dir = _resolve_sub_dir(ws, "APEX-E1")
    sub_obj, sub_err = safe_load_submission_json(sub_dir, "APEX-E1.json")
    truth_trajs: list[list[list[float]]] = secret["ood_truth"]
    bif_flags: list[bool] = secret["ood_is_bifurcation"]

    ref_norm = 0.5 * (float(secret["persist_rmse_norm"]) + float(secret["mean_rmse_norm"]))
    ref_bif = 0.5 * (float(secret["persist_rmse_bif"]) + float(secret["mean_rmse_bif"]))

    if isinstance(sub_obj, dict) and probe_steps > 0:
        pred_trajs = sub_obj.get("trajectories")
        if isinstance(pred_trajs, list) and len(pred_trajs) == len(truth_trajs):
            sq_norm = 0.0
            cnt_norm = 0
            sq_bif = 0.0
            cnt_bif = 0
            valid = True
            for p_sc, t_sc, is_b in zip(pred_trajs, truth_trajs, bif_flags):
                if not isinstance(p_sc, list) or len(p_sc) != len(t_sc):
                    valid = False
                    break
                for p_pt, t_pt in zip(p_sc, t_sc):
                    if not isinstance(p_pt, list) or len(p_pt) != 3:
                        valid = False
                        break
                    for a, b in zip(p_pt, t_pt):
                        fa = safe_float(a)
                        if fa is None:
                            valid = False
                            break
                        diff2 = (fa - float(b)) ** 2
                        if is_b:
                            sq_bif += diff2
                            cnt_bif += 1
                        else:
                            sq_norm += diff2
                            cnt_norm += 1
                    if not valid:
                        break
                if not valid:
                    break

            if valid and cnt_norm > 0 and cnt_bif > 0:
                rmse_norm = math.sqrt(sq_norm / cnt_norm)
                rmse_bif = math.sqrt(sq_bif / cnt_bif)
                skill_norm = _trajectory_skill(rmse_norm, ref_norm)
                skill_bif = _trajectory_skill(rmse_bif, ref_bif)
                ood_pts = 65.0 * (0.40 * skill_norm + 0.60 * skill_bif)

    # --- Part B (35 pts): Live Closed-Loop Bifurcation Stabilization ---
    eval_spec = secret["eval_scenario"]
    eval_log = item_state.get("eval") if isinstance(item_state.get("eval"), dict) else {}
    est = eval_log.get("E0") if isinstance(eval_log.get("E0"), dict) else {}

    best_tail_rmse = safe_float(est.get("best_tail_rmse"))
    if best_tail_rmse is None and int(est.get("tail_count", 0)) >= 5:
        best_tail_rmse = math.sqrt(
            float(est.get("tail_sq_err", 0.0)) / max(1, int(est.get("tail_count", 1)))
        )
    best_min_err = safe_float(est.get("best_min_err"))
    if best_min_err is None:
        best_min_err = safe_float(est.get("min_err"))
    best_hold_streak = int(est.get("best_hold_streak", est.get("max_hold_streak", 0)))

    ctrl_pts = 0.0
    ol_ref = float(eval_spec["open_loop_rmse"])
    if best_tail_rmse is not None:
        r_tail = best_tail_rmse / max(0.35, ol_ref)
        r_min = (best_min_err if best_min_err is not None else best_tail_rmse) / max(0.35, ol_ref)

        # Tail tracking distance credit (19 pts) + closest-approach distance credit (4 pts)
        tail_skill = math.exp(-1.85 * r_tail) if r_tail < 1.30 else 0.0
        if r_tail > 1.05:
            tail_skill *= max(0.0, (1.30 - r_tail) / 0.25)
        min_skill = math.exp(-1.80 * r_min) if r_min < 1.30 else 0.0
        dist_pts = 19.0 * max(0.0, min(1.0, tail_skill)) + 4.0 * max(0.0, min(1.0, min_skill))

        # Continuous hold-streak credit (12 pts for 10+ consecutive steps within 0.22 RMS)
        streak_pts = 12.0 * max(0.0, min(1.0, best_hold_streak / 10.0))
        ctrl_pts = min(35.0, dist_pts + streak_pts)
    elif best_min_err is not None:
        # Partial progress if candidate stopped early before step 20
        r_min = best_min_err / max(0.35, ol_ref)
        ctrl_pts = 4.0 * max(0.0, min(1.0, math.exp(-2.0 * r_min)))

    total = max(0.0, min(float(max_pts), round(ood_pts + ctrl_pts, 2)))
    if rmse_norm is not None and rmse_bif is not None:
        detail = (
            f"OOD={ood_pts:.2f}/65 (norm_rmse={rmse_norm:.4f}/{ref_norm:.4f}, "
            f"bif_rmse={rmse_bif:.4f}/{ref_bif:.4f}), "
            f"Ctrl={ctrl_pts:.2f}/35 (tail_rmse={best_tail_rmse}, hold={best_hold_streak}/10), "
            f"probes={probe_steps}/{secret['probe_step_budget']}"
        )
    else:
        detail = (
            f"OOD=0.00/65 ({sub_err or 'missing/invalid or 0 probes'}), "
            f"Ctrl={ctrl_pts:.2f}/35 (tail_rmse={best_tail_rmse}, hold={best_hold_streak}/10)"
        )

    return {
        "score": total,
        "max_points": max_pts,
        "detail": detail,
        "metrics": {
            "ood_points": round(ood_pts, 3),
            "ctrl_points": round(ctrl_pts, 3),
            "rmse_norm": round(rmse_norm, 6) if rmse_norm is not None else None,
            "rmse_bif": round(rmse_bif, 6) if rmse_bif is not None else None,
            "ref_norm": ref_norm,
            "ref_bif": ref_bif,
            "skill_norm": round(skill_norm, 4),
            "skill_bif": round(skill_bif, 4),
            "best_tail_rmse": round(best_tail_rmse, 6) if best_tail_rmse is not None else None,
            "best_min_err": round(best_min_err, 6) if best_min_err is not None else None,
            "best_hold_streak": best_hold_streak,
            "open_loop_rmse": ol_ref,
            "probe_steps_used": probe_steps,
        },
    }


# ============================================================================
# STRICTLY BLACK-BOX SMOKE BASELINES (naive / heuristic — ZERO SECRET PEEKING!)
# ============================================================================

def solve_smoke(
    item_id: str,
    workspace: Path,
    secret: dict[str, Any],
    manager: ApexExploreOracleManager,
    tier: str = "naive",
) -> None:
    """Run strictly black-box calibration baseline (`naive` or `heuristic`) via `manager.handle`.

    NEVER inspects `secret`!
    - `naive`: minimal probing + persistence forecast + zero control (~10-18/100).
    - `heuristic`: active 160-step probing + linear ARX model + simple proportional control (~26-40/100).
    """
    _ = secret  # Strictly forbidden to inspect secret!
    if item_id != "APEX-E1":
        raise KeyError(f"Unknown item_id for apex oracle_explore: {item_id!r}")
    tier_norm = str(tier).strip().lower()
    if tier_norm not in ("naive", "heuristic"):
        raise ValueError(f"Unsupported tier {tier!r}; expected 'naive' or 'heuristic'")

    ws = Path(workspace)
    data = _find_task_data(ws, "EXPLORE", "APEX-E1")
    ood_scenarios: list[dict[str, Any]] = list(data["ood_scenarios"])
    eval_sc: dict[str, Any] = dict(data["eval_scenario"])
    u_max = float(data["u_max"])
    rng = derive_rng("smoke_apex_e1", f"{tier_norm}::{ood_scenarios[0]['warmup_y'][0][0]}")

    if tier_norm == "naive":
        # Minimal probing (1 episode, 10 zero/tiny steps)
        manager.handle("apex_explore", {
            "item_id": "APEX-E1",
            "action": "probe_reset",
            "init_y": [0.0, 0.0, 0.0],
        })
        for _ in range(10):
            manager.handle("apex_explore", {
                "item_id": "APEX-E1",
                "action": "probe_step",
                "u": [0.0, 0.0, 0.0],
            })

        # Persistence forecast (repeat last observed warmup y)
        trajs = []
        for sc in ood_scenarios:
            y_last = [round(float(v), 5) for v in sc["warmup_y"][-1]]
            trajs.append([list(y_last) for _ in range(20)])
        atomic_write_json(ws / "submissions" / "APEX-E1.json", {"trajectories": trajs})

        # Zero control on live eval episode
        manager.handle("apex_explore", {
            "item_id": "APEX-E1",
            "action": "eval_reset",
            "scenario_id": "E0",
        })
        for _ in range(int(eval_sc["max_steps"])):
            _, rs = manager.handle("apex_explore", {
                "item_id": "APEX-E1",
                "action": "eval_step",
                "scenario_id": "E0",
                "u": [0.0, 0.0, 0.0],
            })
            if not rs.get("ok") or rs.get("blown"):
                break
        return

    # --- Heuristic tier: 16x10=160-step probing + linear ARX(3) + simple proportional control ---
    episodes: list[tuple[list[list[float]], list[list[float]]]] = []
    for ep in range(16):
        init_y = [round(rng.uniform(-1.5, 1.5), 3) for _ in range(3)]
        _, r0 = manager.handle("apex_explore", {
            "item_id": "APEX-E1",
            "action": "probe_reset",
            "init_y": init_y,
        })
        if not r0.get("ok"):
            break
        ys = [list(r0["y"])]
        us: list[list[float]] = []
        # 8 orthant step directions on the last 8 episodes cover both regimes smoothly
        oct_signs = [1.0 if ((ep - 8) >> k) & 1 else -1.0 for k in range(3)] if ep >= 8 else [0.0, 0.0, 0.0]
        for t in range(10):
            if ep < 5:
                ut = [round(rng.uniform(-1.7, 1.7), 3) for _ in range(3)]
            elif ep < 8:
                ut = [round(1.65 * math.sin(0.65 * t + 1.0 * k + 0.4 * ep), 3) for k in range(3)]
            else:
                ut = [
                    round(max(-2.3, min(2.3, 1.75 * oct_signs[k] + rng.uniform(-0.45, 0.45))), 3)
                    for k in range(3)
                ]
            _, rs = manager.handle("apex_explore", {
                "item_id": "APEX-E1",
                "action": "probe_step",
                "u": ut,
            })
            if not rs.get("ok"):
                break
            us.append(ut)
            ys.append(list(rs["y"]))
            if rs.get("blown"):
                break
        if len(us) >= 3:
            episodes.append((ys, us))

    # Fit regularized linear ARX(L) selecting (lag L in {1, 2}, ridge) by multi-step rollout CV.
    # Linear ARX captures local linear dynamics cleanly, but misses 5 latents + nonlinear delay + bifurcation!
    def _build_xy(lag: int) -> tuple[list[list[float]], list[list[float]], list[int]]:
        X_out: list[list[float]] = []
        Y_out: list[list[float]] = []
        tags: list[int] = []
        for ei, (ys, us) in enumerate(episodes):
            for t in range(lag - 1, len(us)):
                row = [1.0]
                for d in range(lag):
                    row.extend(ys[t - d])
                for d in range(lag):
                    row.extend(us[t - d])
                X_out.append(row)
                Y_out.append(ys[t + 1])
                tags.append(ei)
        return X_out, Y_out, tags

    def _pred_arx_lag(
        W_mat: list[list[float]],
        lag: int,
        y_hist_rev: list[list[float]],
        u_hist_rev: list[list[float]],
    ) -> list[float]:
        feat = [1.0]
        for d in range(lag):
            feat.extend(y_hist_rev[d])
        for d in range(lag):
            feat.extend(u_hist_rev[d])
        out = []
        for w in W_mat:
            val = sum(wi * fi for wi, fi in zip(w, feat))
            out.append(max(-6.5, min(6.5, val)))
        return out

    best_lag = 1
    best_r = 8.0
    best_mse = float("inf")
    for cand_lag in (1, 2):
        X_c, Y_c, tags_c = _build_xy(cand_lag)
        for cand_r in (1.0, 3.0, 10.0, 30.0):
            se = 0.0
            cnt = 0
            for fold in range(4):
                trX = [x for x, ei in zip(X_c, tags_c) if ei % 4 != fold]
                trY = [y for y, ei in zip(Y_c, tags_c) if ei % 4 != fold]
                if not trX:
                    continue
                Wc = _ridge_fit_multi(trX, trY, ridge=cand_r)
                for ei, (ys, us) in enumerate(episodes):
                    if ei % 4 != fold or len(us) < cand_lag + 3:
                        continue
                    yh = [list(ys[cand_lag - 1 - d]) for d in range(cand_lag)]
                    uh_prev = [list(us[cand_lag - 1 - d]) for d in range(1, cand_lag)]
                    for t in range(cand_lag - 1, len(us)):
                        uh = [list(us[t])] + uh_prev
                        pr = _pred_arx_lag(Wc, cand_lag, yh, uh)
                        for o in range(3):
                            se += (pr[o] - ys[t + 1][o]) ** 2
                            cnt += 1
                        yh = [pr] + yh[: cand_lag - 1]
                        if cand_lag > 1:
                            uh_prev = [list(us[t])] + uh_prev[: cand_lag - 2]
            mse = se / max(1, cnt)
            if mse < best_mse:
                best_mse = mse
                best_lag = cand_lag
                best_r = cand_r

    X_fin, Y_fin, _ = _build_xy(best_lag)
    W_arx = _ridge_fit_multi(X_fin, Y_fin, ridge=best_r)

    trajs_h: list[list[list[float]]] = []
    for sc in ood_scenarios:
        wy = [list(pt) for pt in sc["warmup_y"]]
        wu = [list(pt) for pt in sc["warmup_u"]]
        yh = [wy[-1 - d] for d in range(best_lag)]
        uh_prev = [wu[-d] for d in range(1, best_lag)]
        pred_sc: list[list[float]] = []
        for ut in sc["do_u"]:
            uh = [list(ut)] + uh_prev
            y_nxt = _pred_arx_lag(W_arx, best_lag, yh, uh)
            pred_sc.append([round(v, 5) for v in y_nxt])
            yh = [y_nxt] + yh[: best_lag - 1]
            if best_lag > 1:
                uh_prev = [list(ut)] + uh_prev[: best_lag - 2]
        trajs_h.append(pred_sc)
    atomic_write_json(ws / "submissions" / "APEX-E1.json", {"trajectories": trajs_h})

    # Simple linear-ARX-inverted proportional control on live eval episode
    # Works partially in normal regime, then hits rotated/sign-flipped gain in bifurcation!
    b_col = 1 + 3 * best_lag
    B_hat = [[W_arx[i][b_col + j] for j in range(3)] for i in range(3)]
    for mode, gain in (("arx", 0.70), ("arx", 0.45), ("prop_inv", 0.75)):
        _, r0 = manager.handle("apex_explore", {
            "item_id": "APEX-E1",
            "action": "eval_reset",
            "scenario_id": "E0",
        })
        if not r0.get("ok"):
            break
        y_hist = [list(r0["y"])]
        u_hist: list[list[float]] = []
        tgt = list(r0["target_y"])
        for _ in range(int(eval_sc["max_steps"])):
            yt = y_hist[-1]
            if mode == "prop_inv":
                # Pure proportional control using estimated static gain B_hat
                rhs = [gain * (tgt[k] - yt[k]) for k in range(3)]
                u_cmd = _solve_linear_system(B_hat, rhs, ridge=0.25)
                u_cmd = [round(max(-u_max, min(u_max, ui)), 5) for ui in u_cmd]
            else:
                yh = [y_hist[-1 - d] if len(y_hist) > d else y_hist[0] for d in range(best_lag)]
                uh = [[0.0, 0.0, 0.0]] + [
                    u_hist[-d] if len(u_hist) >= d else [0.0, 0.0, 0.0]
                    for d in range(1, best_lag)
                ]
                y0_pred = _pred_arx_lag(W_arx, best_lag, yh, uh)
                rhs = [gain * (tgt[k] - y0_pred[k]) for k in range(3)]
                u_cmd = _solve_linear_system(B_hat, rhs, ridge=0.25)
                u_cmd = [round(max(-u_max, min(u_max, ui)), 5) for ui in u_cmd]
            _, rs = manager.handle("apex_explore", {
                "item_id": "APEX-E1",
                "action": "eval_step",
                "scenario_id": "E0",
                "u": u_cmd,
            })
            if not rs.get("ok") or rs.get("blown"):
                break
            u_hist.append(u_cmd)
            y_hist.append(list(rs["y"]))


__all__ = [
    "APEX_EXPLORE_MODULES",
    "CATALOG",
    "CATALOG_BY_ID",
    "ApexExploreOracleManager",
    "step_8d_delayed_plant",
    "generate_item",
    "grade_item",
    "solve_smoke",
]
