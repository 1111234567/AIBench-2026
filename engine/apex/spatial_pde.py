"""AIBench-2026 Apex v10.0 — SPATIAL Domain (`APEX-S1`, 100 pts).

Forward Easy, Inverse Brutal: 2D One-Sided Surface-Only Reflection Acoustic
Full-Waveform Inversion (FWI) from Sparse Noisy Top-Surface Seismograms.

Ships a clean, deterministic vectorized NumPy 2D acoustic FDTD simulator
(`wave_sim.py`) directly into `tasks/SPATIAL/APEX-S1/` so candidates share
the exact discrete forward physics. All 6 public sources and all 14 public
receivers lie strictly along the top interior surface (`y = 4`, zero side or
bottom receivers), creating genuine marine/crustal reflection illumination
shadows beneath a high-velocity salt canopy (`+0.80`) shielding a deep
low-velocity sub-salt reservoir (`-0.55`), alongside a tilted fault slab and
deep basement scatterer under `4.5%` observation noise. High dominant Ricker
frequency (`f0 = 0.36`) induces genuine cycle-skipping on naive single-scale
gradient descent, rewarding multi-scale frequency continuation, edge-preserving
regularization, and physics-informed FWI. Unseen deep/oblique cross-well and
bottom sources recorded on top/side receivers prevent overfitting to top-surface
reflections.

Exports the Apex v10.0 shared interface contract:
- `CATALOG: list[dict[str, Any]]`
- `CATALOG_BY_ID: dict[str, dict[str, Any]]`
- `generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]`
- `grade_item(item_id: str, workspace: Path, secret: dict[str, Any]) -> dict[str, Any]`
- `solve_smoke(item_id: str, workspace: Path, secret: dict[str, Any], tier: str = "naive") -> None`
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
from scipy.optimize import minimize
from scipy.signal import butter, filtfilt

from engine.common import (
    atomic_write_json,
    derive_rng,
    load_json,
    safe_float,
    safe_load_submission_json,
)

# ============================================================================
# SHARED APEX v10 CATALOG
# ============================================================================

CATALOG: list[dict[str, Any]] = [
    {
        "item_id": "APEX-S1",
        "domain": "SPATIAL",
        "level": "L4",
        "tier_label": "A1",
        "tier": 1,
        "archetype": "acoustic_fwi_pde_inversion",
        "difficulty_b": 9.1,
        "discrimination_a": 1.88,
        "effective_trials": 1.40,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": False,
        "title": "2D Acoustic Full-Waveform Inversion from Sparse Noisy Boundary Seismograms",
    },
]

CATALOG_BY_ID: dict[str, dict[str, Any]] = {entry["item_id"]: entry for entry in CATALOG}

# ============================================================================
# AUTHORITATIVE 2D ACOUSTIC FDTD SIMULATOR (SHIPPED VERBATIM AS `wave_sim.py`)
# ============================================================================

WAVE_SIM_SOURCE = r'''"""Deterministic 2D Acoustic FDTD Wave-Equation Simulator for APEX-S1.

Discrete physics (dx = 1.0, CFL-stable for c <= 3.55 at dt = 0.19):
    (1 + alpha) u^{n+1} = 2 u^n - (1 - alpha) u^{n-1} + (c * dt)^2 Lap_5(u^n) + dt^2 s^n
with zero-Dirichlet outer boundary and quadratic absorbing sponge layer `alpha`.

Usage: python wave_sim.py data.json ../../submissions/APEX-S1.json
"""
from __future__ import annotations
import json, math, sys
from pathlib import Path
from typing import Sequence
import numpy as np


def make_sponge(ny: int, nx: int, sponge: int = 4, max_alpha: float = 0.24) -> np.ndarray:
    """Build quadratic absorbing boundary damping profile `alpha(y, x) >= 0`."""
    alpha = np.zeros((ny, nx), dtype=np.float64)
    for i in range(sponge):
        w = max_alpha * ((sponge - i) / float(sponge)) ** 2
        alpha[i, :] = np.maximum(alpha[i, :], w)
        alpha[ny - 1 - i, :] = np.maximum(alpha[ny - 1 - i, :], w)
        alpha[:, i] = np.maximum(alpha[:, i], w)
        alpha[:, nx - 1 - i] = np.maximum(alpha[:, nx - 1 - i], w)
    return alpha


def make_ricker(nt: int, dt: float, f0: float, t0: float | None = None) -> np.ndarray:
    """Generate a deterministic zero-phase Ricker source wavelet."""
    center = (1.15 / f0) if t0 is None else float(t0)
    t = np.arange(nt, dtype=np.float64) * float(dt)
    arg = math.pi * float(f0) * (t - center)
    return (1.0 - 2.0 * arg * arg) * np.exp(-(arg * arg))


def simulate_shot(
    c: np.ndarray, src_yx: Sequence[int], wavelet: np.ndarray, receivers_yx: Sequence[Sequence[int]],
    dt: float = 0.19, sponge: int = 4, max_alpha: float = 0.24, alpha: np.ndarray | None = None,
) -> np.ndarray:
    """Simulate one 2D acoustic shot; returns `(n_receivers, nt)` seismogram."""
    c_arr, wav = np.asarray(c, dtype=np.float64), np.asarray(wavelet, dtype=np.float64)
    ny, nx, nt = c_arr.shape[0], c_arr.shape[1], int(wav.shape[0])
    alp = make_sponge(ny, nx, sponge, max_alpha) if alpha is None else alpha
    inv_1pa, om_a, c2dt2 = 1.0 / (1.0 + alp), 1.0 - alp, (c_arr * float(dt)) ** 2
    sy, sx = int(src_yx[0]), int(src_yx[1])
    ry = np.array([int(p[0]) for p in receivers_yx], dtype=np.intp)
    rx = np.array([int(p[1]) for p in receivers_yx], dtype=np.intp)
    rec = np.zeros((len(ry), nt), dtype=np.float64)
    u_prev, u_curr, u_next = np.zeros((ny, nx)), np.zeros((ny, nx)), np.zeros((ny, nx))
    src_scale = (float(dt) * float(dt)) * inv_1pa[sy, sx]
    for n in range(nt):
        rec[:, n] = u_curr[ry, rx]
        u_next.fill(0.0)
        lap = u_curr[:-2, 1:-1] + u_curr[2:, 1:-1] + u_curr[1:-1, :-2] + u_curr[1:-1, 2:] - 4.0 * u_curr[1:-1, 1:-1]
        u_next[1:-1, 1:-1] = (2.0 * u_curr[1:-1, 1:-1] - om_a[1:-1, 1:-1] * u_prev[1:-1, 1:-1] + c2dt2[1:-1, 1:-1] * lap) * inv_1pa[1:-1, 1:-1]
        u_next[sy, sx] += src_scale * wav[n]
        u_prev, u_curr, u_next = u_curr, u_next, u_prev
    return rec


def simulate_survey(
    c: np.ndarray, sources_yx: Sequence[Sequence[int]], wavelet: np.ndarray, receivers_yx: Sequence[Sequence[int]],
    dt: float = 0.19, sponge: int = 4, max_alpha: float = 0.24,
) -> np.ndarray:
    """Simulate all shots; returns `(n_sources, n_receivers, nt)` array."""
    c_arr = np.asarray(c, dtype=np.float64)
    alp = make_sponge(c_arr.shape[0], c_arr.shape[1], sponge, max_alpha)
    return np.stack([simulate_shot(c_arr, src, wavelet, receivers_yx, dt, sponge, max_alpha, alp) for src in sources_yx], axis=0)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("Usage: python wave_sim.py <data.json> <submission.json>")
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
    sub = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8-sig"))
    lo, hi = data.get("c_clamp", [1.15, 3.55])
    c_hat = np.clip(np.asarray(sub["velocity_field"], dtype=np.float64), float(lo), float(hi))
    c0, obs = np.asarray(data["background_velocity"], dtype=np.float64), np.asarray(data["seismograms"], dtype=np.float64)
    pred = simulate_survey(c_hat, data["sources_yx"], data["wavelet"], data["receivers_yx"], data["dt"], data["sponge"], data["max_alpha"])
    bg = simulate_survey(c0, data["sources_yx"], data["wavelet"], data["receivers_yx"], data["dt"], data["sponge"], data["max_alpha"])
    rel = float(np.linalg.norm(pred - obs) / max(1e-12, np.linalg.norm(bg - obs)))
    print(f"Public-shot relative data misfit vs background: {rel:.4f} (1.0000 = background c0)")
'''


def _load_authoritative_sim() -> dict[str, Any]:
    ns: dict[str, Any] = {}
    exec(compile(WAVE_SIM_SOURCE, "<apex_s1_wave_sim>", "exec"), ns)
    return ns


_SIM_NS = _load_authoritative_sim()
_make_sponge = _SIM_NS["make_sponge"]
_make_ricker = _SIM_NS["make_ricker"]
_simulate_shot = _SIM_NS["simulate_shot"]
_simulate_survey = _SIM_NS["simulate_survey"]

# ============================================================================
# PHYSICAL DOMAIN & ACQUISITION GEOMETRY (ONE-SIDED TOP-SURFACE REFLECTION)
# ============================================================================

_NY = 48
_NX = 48
_NT = 160
_DX = 1.0
_DT = 0.19
_SPONGE = 4
_MAX_ALPHA = 0.24
_F0 = 0.36
_NOISE_REL_STD = 0.045
_C_CLAMP_LO = 1.15
_C_CLAMP_HI = 3.55
_C_TRUE_LO = 1.35
_C_TRUE_HI = 3.35

# All 6 public sources strictly along TOP interior surface (y = 4)
_PUB_SOURCES_YX: tuple[tuple[int, int], ...] = (
    (4, 7),
    (4, 13),
    (4, 20),
    (4, 27),
    (4, 34),
    (4, 40),
)

# All 14 public receivers strictly along TOP interior surface (y = 4; ZERO side/bottom receivers!)
_PUB_RECEIVERS_YX: tuple[tuple[int, int], ...] = (
    (4, 5),
    (4, 9),
    (4, 11),
    (4, 15),
    (4, 17),
    (4, 19),
    (4, 22),
    (4, 25),
    (4, 29),
    (4, 31),
    (4, 33),
    (4, 36),
    (4, 38),
    (4, 42),
)

# Hidden OOD evaluation: 4 unseen deep/oblique bottom & cross-well sources
_OOD_SOURCES_YX: tuple[tuple[int, int], ...] = (
    (31, 10),
    (31, 37),
    (17, 5),
    (17, 42),
)

# Hidden OOD receivers: top surface + left/right borehole array probing sub-salt transmission
_OOD_RECEIVERS_YX: tuple[tuple[int, int], ...] = (
    # 6 top surface receivers
    (4, 7),
    (4, 14),
    (4, 21),
    (4, 27),
    (4, 34),
    (4, 40),
    # 4 left borehole receivers
    (10, 4),
    (17, 4),
    (24, 4),
    (31, 4),
    # 4 right borehole receivers
    (10, 43),
    (17, 43),
    (24, 43),
    (31, 43),
)


# ============================================================================
# HELPERS
# ============================================================================

def _find_task_dir(workspace: Path, domain: str, item_id: str) -> Path:
    ws = Path(workspace)
    for cand in (
        ws / "tasks" / domain / item_id,
        ws / "tasks" / item_id,
        ws / item_id,
        ws,
    ):
        if (cand / "data.json").is_file():
            return cand
    return ws / "tasks" / domain / item_id


def _gaussian_smooth_2d(arr: np.ndarray, sigma: float) -> np.ndarray:
    if sigma <= 0.0:
        return arr.copy()
    r = max(1, int(math.ceil(3.0 * sigma)))
    x = np.arange(-r, r + 1, dtype=np.float64)
    k = np.exp(-0.5 * (x / sigma) ** 2)
    k /= float(k.sum())
    tmp = np.apply_along_axis(
        lambda v: np.convolve(np.pad(v, r, mode="edge"), k, mode="valid"),
        1,
        arr,
    )
    return np.apply_along_axis(
        lambda v: np.convolve(np.pad(v, r, mode="edge"), k, mode="valid"),
        0,
        tmp,
    )


def _gaussian_smooth_zero_pad(arr: np.ndarray, sigma: float) -> np.ndarray:
    """Self-adjoint zero-padded 2D Gaussian operator for smooth-basis L-BFGS."""
    if sigma <= 0.0:
        return arr.copy()
    r = max(1, int(math.ceil(3.0 * sigma)))
    x = np.arange(-r, r + 1, dtype=np.float64)
    k = np.exp(-0.5 * (x / sigma) ** 2)
    k /= float(k.sum())
    tmp = np.apply_along_axis(lambda v: np.convolve(v, k, mode="same"), 1, arr)
    return np.apply_along_axis(lambda v: np.convolve(v, k, mode="same"), 0, tmp)


def _lowpass_traces(arr: np.ndarray, dt: float, fc: float) -> np.ndarray:
    fs = 1.0 / float(dt)
    wn = min(0.95, float(fc) / (0.5 * fs))
    b, a = butter(3, wn, btype="low")
    return filtfilt(b, a, arr, axis=-1)


def _build_velocity_fields(master_seed: str) -> tuple[np.ndarray, np.ndarray, np.random.Generator]:
    """Build deterministic background `c0` (1.60..2.30) and true `c*` in [1.35, 3.35]
    with a high-velocity salt canopy (+0.80) shielding a deep low-velocity sub-salt
    reservoir (-0.55), plus a tilted non-convex fault slab and deep basement scatterer."""
    py_rng = derive_rng(master_seed, "apex_v10::APEX-S1")
    rng = np.random.default_rng(py_rng.getrandbits(64))

    yy, xx = np.mgrid[0:_NY, 0:_NX].astype(np.float64)
    y_norm = np.clip((yy - _SPONGE) / float(_NY - 1 - 2 * _SPONGE), 0.0, 1.0)
    # Smooth vertical depth gradient 1.60 -> 2.30 with seed-dependent curvature
    pow_g = float(rng.uniform(0.55, 0.70))
    c0 = 1.60 + 0.70 * (y_norm ** pow_g)
    c0 = np.round(c0, 6)

    dc = np.zeros((_NY, _NX), dtype=np.float64)

    # Anomaly 1: High-velocity overhanging salt canopy (+0.80..+0.90)
    cx_salt = float(rng.uniform(17.5, 29.5))
    cy_salt = 10.7 + float(rng.uniform(-0.6, 0.6))
    salt_body = (((xx - cx_salt) / 7.4) ** 2 + ((yy - cy_salt) / 2.3) ** 2) <= 1.0
    salt_arch = (yy >= cy_salt - 2.1) & (yy <= cy_salt + 1.8) & (np.abs(xx - cx_salt) <= 6.2)
    dc[salt_body | salt_arch] += float(rng.uniform(0.80, 0.90))

    # Anomaly 2: Deep low-velocity sub-salt reservoir (-0.55..-0.63) shielded beneath salt canopy
    cx_res = cx_salt + float(rng.uniform(-1.5, 1.5))
    cy_res = cy_salt + 4.4 + float(rng.uniform(0.0, 0.7))
    res_outer = (((xx - cx_res) / 6.6) ** 2 + ((yy - cy_res) / 2.2) ** 2) <= 1.0
    res_bite = (((xx - (cx_res + 1.8)) / 2.3) ** 2 + ((yy - (cy_res + 1.3)) / 1.3) ** 2) <= 1.0
    dc[res_outer & (~res_bite)] -= float(rng.uniform(0.55, 0.63))

    # Anomaly 3: Tilted non-convex fault slab (offset dogleg dike on flank)
    side = -1.0 if cx_salt > 23.5 else 1.0
    cx_flt = float(np.clip(cx_salt + side * rng.uniform(11.0, 13.5), 11.0, 36.0))
    cy_flt = 12.8 + float(rng.uniform(-0.8, 0.8))
    ang = float(rng.uniform(0.40, 0.68)) * (-side)
    u_r = (xx - cx_flt) * math.cos(ang) + (yy - cy_flt) * math.sin(ang)
    v_r = -(xx - cx_flt) * math.sin(ang) + (yy - cy_flt) * math.cos(ang)
    slab_a = (u_r >= -5.2) & (u_r <= 0.3) & (np.abs(v_r) <= 1.5)
    slab_b = (u_r >= -0.3) & (u_r <= 5.2) & (np.abs(v_r - 1.8) <= 1.5)
    slab_sign = -1.0 if rng.random() < 0.45 else 1.0
    dc[slab_a | slab_b] += slab_sign * float(rng.uniform(0.52, 0.62))

    # Anomaly 4: Deep scatterer / curved high-velocity basement anticline
    cx_deep = float(rng.uniform(16.0, 31.0))
    cy_deep = 20.0 + float(rng.uniform(-0.7, 0.7))
    curve_y = cy_deep - 1.5 * np.exp(-((xx - cx_deep) / 5.5) ** 2)
    deep_refl = (np.abs(yy - curve_y) <= 1.6) & (np.abs(xx - cx_deep) <= 8.2)
    dc[deep_refl] += float(rng.uniform(0.95, 1.08))

    # Light Gaussian smoothing (sigma=0.72) preserving sharp salt/sub-salt contrast
    dc = _gaussian_smooth_2d(dc, sigma=0.72)

    # Smooth cosine taper to 0 inside absorbing sponge boundary
    taper = np.ones((_NY, _NX), dtype=np.float64)
    pad = _SPONGE + 2
    for i in range(pad):
        w = 0.0 if i < _SPONGE else 0.5 * (1.0 - math.cos(math.pi * (i - _SPONGE + 1) / float(pad - _SPONGE + 1)))
        taper[i, :] = np.minimum(taper[i, :], w)
        taper[_NY - 1 - i, :] = np.minimum(taper[_NY - 1 - i, :], w)
        taper[:, i] = np.minimum(taper[:, i], w)
        taper[:, _NX - 1 - i] = np.minimum(taper[:, _NX - 1 - i], w)

    c_true = np.clip(c0 + dc * taper, _C_TRUE_LO, _C_TRUE_HI)
    c_true = np.round(c_true, 6)
    return c0, c_true, rng


# ============================================================================
# TASK GENERATION & GRADING
# ============================================================================

def _gen_apex_s1(master_seed: str, task_dir: Path) -> dict[str, Any]:
    c0, c_true, rng = _build_velocity_fields(master_seed)
    t0 = round(1.15 / _F0, 6)
    wavelet = np.round(_make_ricker(_NT, _DT, _F0, t0), 8)

    # Public one-sided top-surface reflection seismograms with 4.5% relative Gaussian noise
    d_pub_clean = _simulate_survey(c_true, _PUB_SOURCES_YX, wavelet, _PUB_RECEIVERS_YX, _DT, _SPONGE, _MAX_ALPHA)
    rms_sig = float(np.sqrt(np.mean(d_pub_clean ** 2)))
    noise = rng.normal(0.0, _NOISE_REL_STD * rms_sig, size=d_pub_clean.shape)
    d_pub_noisy = np.round(d_pub_clean + noise, 6)

    # Hidden OOD deep/oblique cross-well/bottom source true noiseless seismograms on top/side receivers
    d_ood_true = _simulate_survey(c_true, _OOD_SOURCES_YX, wavelet, _OOD_RECEIVERS_YX, _DT, _SPONGE, _MAX_ALPHA)
    d_ood_bg = _simulate_survey(c0, _OOD_SOURCES_YX, wavelet, _OOD_RECEIVERS_YX, _DT, _SPONGE, _MAX_ALPHA)
    ood_bg_err_norm = float(np.linalg.norm(d_ood_bg - d_ood_true))

    public_data = {
        "task_id": "APEX-S1",
        "points": 100,
        "ny": _NY,
        "nx": _NX,
        "nt": _NT,
        "dx": _DX,
        "dt": _DT,
        "sponge": _SPONGE,
        "max_alpha": _MAX_ALPHA,
        "f0": _F0,
        "t0": t0,
        "c_clamp": [_C_CLAMP_LO, _C_CLAMP_HI],
        "noise_rel_std": _NOISE_REL_STD,
        "sources_yx": [[y, x] for y, x in _PUB_SOURCES_YX],
        "receivers_yx": [[y, x] for y, x in _PUB_RECEIVERS_YX],
        "wavelet": wavelet.tolist(),
        "background_velocity": c0.tolist(),
        "seismograms": d_pub_noisy.tolist(),
    }

    problem_md = f"""# APEX-S1: 2D Surface-Only Reflection Acoustic Full-Waveform Inversion (100 pts)

## Objective
Recover the hidden 2D subsurface acoustic wave-speed field $c^*(y, x) \\in [{_C_TRUE_LO}, {_C_TRUE_HI}]$ on a
**{_NY} × {_NX}** grid from **6 top-surface shots** recorded strictly at **14 top-surface receivers**
(`y = 4`, one-sided reflection geometry with zero side or bottom receivers) over
**{_NT} time steps** with **4.5% relative additive Gaussian noise**.

## Exact Forward Physics (`wave_sim.py`)
The authoritative deterministic 2D acoustic FDTD simulator is shipped directly in this task directory
as `wave_sim.py` (`dx = 1.0`, `dt = {_DT}`, absorbing sponge width `{_SPONGE}`, `max_alpha = {_MAX_ALPHA}`):

$$(1 + \\alpha)\\, u^{{n+1}} = 2\\,u^n - (1 - \\alpha)\\,u^{{n-1}} + (c \\cdot \\Delta t)^2 \\nabla_5^2 u^n + \\Delta t^2 s^n$$

Public `data.json` provides:
- `background_velocity`: smooth depth-trend reference field $c_0(y, x) \\in [1.60, 2.30]$ (zero anomaly information),
- `sources_yx`: 6 top-surface source coordinates `[4, x]`,
- `receivers_yx`: 14 top-surface receiver coordinates `[4, x]`,
- `wavelet`: exact Ricker source wavelet $s(t)$ (`f0 = {_F0}`, high enough that strong high-velocity
  salt and deep sub-salt velocity contrasts induce severe cycle-skipping and reflection shadows on
  naive single-scale full-band gradient descent),
- `seismograms`: noisy top-surface reflection waveforms of shape `(6, 14, {_NT})`.

## Local Self-Check
Run the shipped simulator against your submission:
```bash
python wave_sim.py data.json ../../submissions/APEX-S1.json
```

## Submission Format (`submissions/APEX-S1.json`)
```json
{{
  "velocity_field": [[ ... {_NX} floats ... ], ... {_NY} rows ...]
}}
```
Values are clamped to `[{_C_CLAMP_LO}, {_C_CLAMP_HI}]`.

## Evaluation & Scoring (100 pts)
- **Part A (60 pts — Velocity Anomaly Recovery)**: Evaluates relative $L_2$ error on the velocity anomaly
  $\\delta c = c - c_0$: `err_rel = ||c_hat - c*||_2 / ||c* - c_0||_2` combined with Pearson correlation
  on $\\delta c$ via a strictly convex continuous curve (`p = 2.0`). Submitting $c_0$ yields
  `err_rel = 1.0 -> 0.0 pts`; smooth continuous credit rises to `60.0 pts` for `err_rel <= 0.05`.
- **Part B (40 pts — Unseen OOD Sub-Salt Wavefield Generalization)**: Runs exact `wave_sim.py` forward
  on your `velocity_field` for **4 unseen deep/oblique cross-well and bottom sources** recorded across
  top and borehole receivers, comparing predicted waveforms against true noiseless waveforms relative
  to the $c_0$ baseline (`ood_err = ||D_hat - D_true||_2 / ||D_bg - D_true||_2`) with convex exponent
  `p = 2.0`. Submitting $c_0$ yields `0.0 pts`; smooth continuous credit rises to `40.0 pts` for
  `ood_err <= 0.05`.
"""

    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "wave_sim.py").write_text(WAVE_SIM_SOURCE, encoding="utf-8")
    (task_dir / "problem.md").write_text(problem_md.strip() + "\n", encoding="utf-8")
    atomic_write_json(task_dir / "data.json", public_data, compact=True)

    return {
        "item_id": "APEX-S1",
        "max_points": 100,
        "ny": _NY,
        "nx": _NX,
        "nt": _NT,
        "dt": _DT,
        "sponge": _SPONGE,
        "max_alpha": _MAX_ALPHA,
        "receivers_yx": [[y, x] for y, x in _PUB_RECEIVERS_YX],
        "ood_sources_yx": [[y, x] for y, x in _OOD_SOURCES_YX],
        "ood_receivers_yx": [[y, x] for y, x in _OOD_RECEIVERS_YX],
        "wavelet": wavelet.tolist(),
        "background_velocity": c0.tolist(),
        "true_velocity": c_true.tolist(),
        "ood_seismograms_true": np.round(d_ood_true, 8).tolist(),
        "ood_bg_error_norm": round(ood_bg_err_norm, 10),
    }


def _parse_velocity_field(raw: Any, ny: int, nx: int) -> tuple[np.ndarray | None, str]:
    if not isinstance(raw, list) or len(raw) != ny:
        return None, f"'velocity_field' must be a {ny}x{nx} nested list of finite floats"
    out = np.empty((ny, nx), dtype=np.float64)
    for r in range(ny):
        row = raw[r]
        if not isinstance(row, list) or len(row) != nx:
            return None, f"'velocity_field' row {r} must have length {nx}"
        for col in range(nx):
            val = safe_float(row[col], None)
            if val is None:
                return None, f"'velocity_field'[{r}][{col}] is not a finite numeric scalar"
            out[r, col] = val
    return np.clip(out, _C_CLAMP_LO, _C_CLAMP_HI), ""


def _grade_apex_s1(workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    sub_dir = Path(workspace) / "submissions"
    obj, err = safe_load_submission_json(sub_dir, "APEX-S1.json", max_bytes=2_000_000)
    if err or not isinstance(obj, dict):
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": err or "Invalid submission JSON root object",
            "metrics": {"valid": False},
        }

    ny = int(secret["ny"])
    nx = int(secret["nx"])
    c_hat, parse_err = _parse_velocity_field(obj.get("velocity_field"), ny, nx)
    if parse_err or c_hat is None:
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": parse_err or "Invalid velocity_field",
            "metrics": {"valid": False},
        }

    c0 = np.asarray(secret["background_velocity"], dtype=np.float64)
    c_true = np.asarray(secret["true_velocity"], dtype=np.float64)
    dc_true = c_true - c0
    dc_hat = c_hat - c0

    # Part A (60 pts): Convex (p = 2.0) relative L2 error + Pearson correlation on velocity anomaly
    err_rel = float(np.linalg.norm(c_hat - c_true) / max(1e-12, float(np.linalg.norm(dc_true))))
    a_cent = dc_hat.ravel() - float(np.mean(dc_hat))
    b_cent = dc_true.ravel() - float(np.mean(dc_true))
    na = float(np.linalg.norm(a_cent))
    nb = float(np.linalg.norm(b_cent))
    corr = float(np.dot(a_cent, b_cent) / (na * nb)) if (na > 1e-12 and nb > 1e-12) else 0.0

    u = max(0.0, min(1.0, (1.0 - err_rel) / (1.0 - 0.05)))
    r_norm = max(0.0, min(1.0, max(0.0, corr) / 0.995))
    score_a = 48.0 * (u ** 2.0) + 12.0 * (u ** 1.5) * (r_norm ** 2.0)

    # Part B (40 pts): Convex (p = 2.0) unseen OOD deep/oblique source forward wavefield generalization
    wavelet = np.asarray(secret["wavelet"], dtype=np.float64)
    d_ood_true = np.asarray(secret["ood_seismograms_true"], dtype=np.float64)
    ood_bg_norm = max(1e-12, float(secret["ood_bg_error_norm"]))
    ood_recs = secret.get("ood_receivers_yx", secret["receivers_yx"])
    d_ood_hat = _simulate_survey(
        c_hat,
        secret["ood_sources_yx"],
        wavelet,
        ood_recs,
        float(secret["dt"]),
        int(secret["sponge"]),
        float(secret["max_alpha"]),
    )
    ood_err = float(np.linalg.norm(d_ood_hat - d_ood_true) / ood_bg_norm)
    v = max(0.0, min(1.0, (1.0 - ood_err) / (1.0 - 0.05)))
    score_b = 40.0 * (v ** 2.0)

    total_score = round(min(100.0, max(0.0, score_a + score_b)), 2)
    return {
        "score": total_score,
        "max_points": 100,
        "detail": (
            f"err_rel={err_rel:.4f}, corr={corr:.4f} (A={score_a:.2f}/60); "
            f"ood_err={ood_err:.4f} (B={score_b:.2f}/40)"
        ),
        "metrics": {
            "valid": True,
            "err_rel": round(err_rel, 6),
            "anomaly_corr": round(corr, 6),
            "score_a": round(score_a, 4),
            "ood_err": round(ood_err, 6),
            "score_b": round(score_b, 4),
            "c_min": round(float(np.min(c_hat)), 4),
            "c_max": round(float(np.max(c_hat)), 4),
        },
    }


# ============================================================================
# SMOKE SOLVERS (STRICTLY PUBLIC `data.json` ONLY — ZERO SECRET PEEKING!)
# ============================================================================

def _survey_loss_and_grad(
    c: np.ndarray,
    sources_yx: list[tuple[int, int]],
    wavelet: np.ndarray,
    ry: np.ndarray,
    rx: np.ndarray,
    d_obs: np.ndarray,
    dt: float,
    inv_1pa: np.ndarray,
    om_a: np.ndarray,
) -> tuple[float, np.ndarray]:
    """Batched exact discrete reverse-mode adjoint gradient of 0.5*||rec - d_obs||_2^2 wrt `c`."""
    ny, nx = c.shape
    ns = len(sources_yx)
    nt = int(wavelet.shape[0])
    c2dt2 = (c * dt) ** 2
    sy = np.array([int(p[0]) for p in sources_yx], dtype=np.intp)
    sx = np.array([int(p[1]) for p in sources_yx], dtype=np.intp)
    sidx = np.arange(ns, dtype=np.intp)
    src_scale = (dt * dt) * inv_1pa[sy, sx]

    inv_i = inv_1pa[1:-1, 1:-1]
    om_i = om_a[1:-1, 1:-1]
    c2_i = c2dt2[1:-1, 1:-1]

    u_hist = np.zeros((nt + 1, ns, ny, nx), dtype=np.float64)
    u_prev = np.zeros((ns, ny, nx), dtype=np.float64)
    u_curr = np.zeros((ns, ny, nx), dtype=np.float64)
    rec = np.zeros((ns, len(ry), nt), dtype=np.float64)

    for n in range(nt):
        u_hist[n] = u_curr
        rec[:, :, n] = u_curr[:, ry, rx]
        u_next = np.zeros((ns, ny, nx), dtype=np.float64)
        lap = (
            u_curr[:, :-2, 1:-1] + u_curr[:, 2:, 1:-1]
            + u_curr[:, 1:-1, :-2] + u_curr[:, 1:-1, 2:]
            - 4.0 * u_curr[:, 1:-1, 1:-1]
        )
        u_next[:, 1:-1, 1:-1] = (
            2.0 * u_curr[:, 1:-1, 1:-1]
            - om_i * u_prev[:, 1:-1, 1:-1]
            + c2_i * lap
        ) * inv_i
        u_next[sidx, sy, sx] += src_scale * wavelet[n]
        u_prev, u_curr = u_curr, u_next
    u_hist[nt] = u_curr

    res = rec - d_obs
    loss = 0.5 * float(np.sum(res * res))

    adj_next = np.zeros((ns, ny, nx), dtype=np.float64)
    adj_next2 = np.zeros((ns, ny, nx), dtype=np.float64)
    grad_c = np.zeros((ny, nx), dtype=np.float64)
    w1_int = np.zeros((ns, ny, nx), dtype=np.float64)
    w2_int = np.zeros((ns, ny, nx), dtype=np.float64)

    for n in range(nt - 1, -1, -1):
        adj_n = np.zeros((ns, ny, nx), dtype=np.float64)
        adj_n[:, ry, rx] += res[:, :, n]
        w1_int.fill(0.0)
        w1_int[:, 1:-1, 1:-1] = adj_next[:, 1:-1, 1:-1] * inv_i
        adj_n += 2.0 * w1_int
        cw1 = c2_i * w1_int[:, 1:-1, 1:-1]
        adj_n[:, :-2, 1:-1] += cw1
        adj_n[:, 2:, 1:-1] += cw1
        adj_n[:, 1:-1, :-2] += cw1
        adj_n[:, 1:-1, 2:] += cw1
        adj_n[:, 1:-1, 1:-1] -= 4.0 * cw1
        w2_int.fill(0.0)
        w2_int[:, 1:-1, 1:-1] = adj_next2[:, 1:-1, 1:-1] * inv_i
        adj_n -= om_a * w2_int

        if n < nt - 1:
            u_n = u_hist[n]
            lap_n = (
                u_n[:, :-2, 1:-1] + u_n[:, 2:, 1:-1]
                + u_n[:, 1:-1, :-2] + u_n[:, 1:-1, 2:]
                - 4.0 * u_n[:, 1:-1, 1:-1]
            )
            grad_c[1:-1, 1:-1] += (
                (2.0 * c[1:-1, 1:-1] * dt * dt)
                * np.sum(w1_int[:, 1:-1, 1:-1] * lap_n, axis=0)
            )

        adj_next2 = adj_next
        adj_next = adj_n

    return loss, grad_c


def _solve_apex_s1_smoke(data: dict[str, Any], tier: str) -> dict[str, Any]:
    ny = int(data["ny"])
    nx = int(data["nx"])
    dt = float(data["dt"])
    sponge = int(data["sponge"])
    max_alpha = float(data["max_alpha"])
    c0 = np.asarray(data["background_velocity"], dtype=np.float64)
    wavelet = np.asarray(data["wavelet"], dtype=np.float64)
    sources = [(int(p[0]), int(p[1])) for p in data["sources_yx"]]
    recs = [(int(p[0]), int(p[1])) for p in data["receivers_yx"]]
    d_obs = np.asarray(data["seismograms"], dtype=np.float64)

    alpha = _make_sponge(ny, nx, sponge, max_alpha)
    inv_1pa = 1.0 / (1.0 + alpha)
    om_a = 1.0 - alpha
    ry = np.array([p[0] for p in recs], dtype=np.intp)
    rx = np.array([p[1] for p in recs], dtype=np.intp)

    int_mask = np.zeros((ny, nx), dtype=np.float64)
    int_mask[sponge + 2 : ny - sponge - 1, sponge + 1 : nx - sponge - 1] = 1.0

    if tier == "naive":
        # Weak low-pass Born/RTM smoothed gradient steps from c0 (~4-10/100)
        w_nv = _lowpass_traces(wavelet, dt, 0.16)
        d_nv = _lowpass_traces(d_obs, dt, 0.16)
        c_cur = c0.copy()
        for step_len in (0.36, 0.30, 0.24, 0.18, 0.14, 0.10):
            _, g_tot = _survey_loss_and_grad(c_cur, sources, w_nv, ry, rx, d_nv, dt, inv_1pa, om_a)
            g_sm = _gaussian_smooth_2d(g_tot * int_mask, sigma=1.5) * int_mask
            peak = max(1e-12, float(np.max(np.abs(g_sm))))
            c_cur = np.clip(c_cur - step_len * (g_sm / peak), 1.30, 3.40)
        return {"velocity_field": np.round(c_cur, 6).tolist()}

    if tier == "heuristic":
        # Single-scale full-band smooth-basis L-BFGS-B (no multi-scale continuation; ~15-28/100)
        d_bg = _simulate_survey(c0, sources, wavelet, recs, dt, sponge, max_alpha)
        e0 = max(1e-12, 0.5 * float(np.sum((d_bg - d_obs) ** 2)))
        basis_sigma = 1.50
        lam_l2 = 1.8e-4

        def _obj(z_flat: np.ndarray) -> tuple[float, np.ndarray]:
            z = z_flat.reshape(ny, nx) * int_mask
            dc = _gaussian_smooth_zero_pad(z, basis_sigma) * int_mask
            c_cur = np.clip(c0 + dc, 1.25, 3.45)
            loss, grad_c = _survey_loss_and_grad(c_cur, sources, wavelet, ry, rx, d_obs, dt, inv_1pa, om_a)
            loss /= e0
            grad_c /= e0
            loss += 0.5 * lam_l2 * float(np.sum(dc * dc))
            grad_dc = (grad_c + lam_l2 * dc) * int_mask
            grad_z = _gaussian_smooth_zero_pad(grad_dc, basis_sigma) * int_mask
            return loss, grad_z.ravel()

        bounds = [(-1.8, 2.0)] * (ny * nx)
        res = minimize(
            _obj,
            np.zeros(ny * nx, dtype=np.float64),
            method="L-BFGS-B",
            jac=True,
            bounds=bounds,
            options={"maxiter": 62, "ftol": 1e-12},
        )
        dc_est = _gaussian_smooth_zero_pad(res.x.reshape(ny, nx) * int_mask, basis_sigma) * int_mask
        c_est = np.clip(c0 + dc_est, _C_CLAMP_LO, _C_CLAMP_HI)
        return {"velocity_field": np.round(c_est, 6).tolist()}

    raise ValueError(f"Unsupported smoke tier {tier!r}; expected 'naive' or 'heuristic'")


# ============================================================================
# SHARED APEX v10 DISPATCH API
# ============================================================================

def generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]:
    if str(item_id).strip().upper() == "APEX-S1":
        return _gen_apex_s1(master_seed, Path(task_dir))
    raise ValueError(f"Unknown SPATIAL Apex item_id: {item_id!r}")


def grade_item(item_id: str, workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    if str(item_id).strip().upper() == "APEX-S1":
        return _grade_apex_s1(Path(workspace), secret)
    raise ValueError(f"Unknown SPATIAL Apex item_id: {item_id!r}")


def solve_smoke(
    item_id: str,
    workspace: Path,
    secret: dict[str, Any],
    tier: str = "naive",
) -> None:
    _ = secret  # Strictly unused: smoke solvers read ONLY public data.json!
    if str(item_id).strip().upper() != "APEX-S1":
        raise ValueError(f"Unknown SPATIAL Apex item_id: {item_id!r}")
    tier_norm = str(tier).strip().lower()
    if tier_norm not in ("naive", "heuristic"):
        raise ValueError(f"Unsupported smoke tier {tier!r}; expected 'naive' or 'heuristic'")

    ws = Path(workspace)
    tdir = _find_task_dir(ws, "SPATIAL", "APEX-S1")
    data = load_json(tdir / "data.json")
    if not isinstance(data, dict) or "seismograms" not in data:
        raise FileNotFoundError(f"APEX-S1 data.json missing in {tdir}")
    sol = _solve_apex_s1_smoke(data, tier_norm)
    atomic_write_json(ws / "submissions" / "APEX-S1.json", sol, compact=True)
