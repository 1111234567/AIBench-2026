"""AIBench-2026 Apex v10.0 — ALGO Domain (`APEX-A1`: Zero-Spoiler Multi-Modal Compression).

Exports the Apex v10 shared interface contract:
- `CATALOG: list[dict[str, Any]]`
- `CATALOG_BY_ID: dict[str, dict[str, Any]]`
- `generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]`
- `grade_item(item_id: str, workspace: Path, secret: dict[str, Any]) -> dict[str, Any]`
- `solve_smoke(item_id: str, workspace: Path, secret: dict[str, Any], tier: str = "naive") -> None`

Anti-saturation design:
- `problem.md` gives ZERO disclosure of internal sub-generators, record layouts, or formulas.
- Synthesizes 96 KB (`98,304` B) heterogeneous binary streams (1 public `sample.bin` + 2 fresh
  unseen hidden streams drawn from the exact same seeded multi-modal latent source) using
  headerless hidden variable-length Markov-switched segments (zero magic bytes or fixed offsets).
- Evaluated across TWO SEPARATE OS Low-IL sandbox processes (separate fresh empty temp dirs,
  shuffled decode order, 100% bit-exact round-trip required on all 3 streams).
- Anchors `lzma -9` at exact `20.0 / 100` and rises via a strict convex entropy-ratio curve
  `20.0 + 80.0 * (t ** 2.6)` to `100.0` at `1.01 * H_floor`, with empirically verified
  `H_floor < 0.58 * lzma_bytes`.
"""

from __future__ import annotations

import base64
import json
import lzma
import math
import random
import secrets
import struct
from pathlib import Path
from typing import Any

from engine.common import atomic_write_json, derive_rng, safe_read_submission_text
from engine.sandbox_runner import build_isolated_boot_script
from engine.sandbox_win32 import run_low_il_batch

# ============================================================================
# SHARED APEX v10 CATALOG
# ============================================================================

CATALOG: list[dict[str, Any]] = [
    {
        "item_id": "APEX-A1",
        "domain": "ALGO",
        "level": "L4",
        "tier": 1,
        "tier_label": "A1",
        "archetype": "zero_spoiler_multimodal_compression",
        "difficulty_b": 9.0,
        "discrimination_a": 1.90,
        "effective_trials": 1.40,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": True,
        "requires_ui": False,
        "title": "Zero-Spoiler Multi-Modal Cross-Process Lossless Compression",
    },
]

CATALOG_BY_ID: dict[str, dict[str, Any]] = {e["item_id"]: e for e in CATALOG}

_STREAM_BYTES = 98_304  # 96 KB exact
_CODE_SOFT_LIMIT = 49_152  # 48 KB smooth penalty threshold (zero cliff!)
_BLOB_HARD_LIMIT = 524_288  # 512 KB sandbox safety cap
_LZMA_ANCHOR_PTS = 20.0
_LZMA9_FILTERS = [{"id": lzma.FILTER_LZMA2, "preset": 9, "dict_size": 1 << 20}]


# ============================================================================
# DISCRETE SAMPLING & EXACT ENTROPY HELPERS
# ============================================================================

def _make_laplace_table(max_abs: int, scale: float) -> tuple[list[int], list[float], list[float]]:
    errs = list(range(-max_abs, max_abs + 1))
    raw = [math.exp(-abs(e) / scale) for e in errs]
    tot = sum(raw)
    probs = [w / tot for w in raw]
    cdf: list[float] = []
    acc = 0.0
    for p in probs:
        acc += p
        cdf.append(acc)
    cdf[-1] = 1.0
    return errs, probs, cdf


def _make_cdf(probs: list[float]) -> list[float]:
    cdf: list[float] = []
    acc = 0.0
    for p in probs:
        acc += p
        cdf.append(acc)
    cdf[-1] = 1.0
    return cdf


def _sample_cdf(rng: random.Random, cdf: list[float]) -> int:
    u = rng.random()
    lo = 0
    hi = len(cdf) - 1
    while lo < hi:
        mid = (lo + hi) >> 1
        if u <= cdf[mid]:
            hi = mid
        else:
            lo = mid + 1
    return lo


def _wrap_i16(v: int) -> int:
    u = (v + 32768) & 0xFFFF
    return u - 32768


def _zigzag_u(v: int, mask: int) -> int:
    z = (v << 1) if v >= 0 else ((-v << 1) - 1)
    return z & mask


def _make_geom_dwell(d_min: int, d_max: int, p_stop: float) -> tuple[list[int], list[float], list[float]]:
    n = d_max - d_min + 1
    raw = [((1.0 - p_stop) ** k) * p_stop for k in range(n - 1)]
    raw.append((1.0 - p_stop) ** (n - 1))
    tot = sum(raw)
    ps = [w / tot for w in raw]
    return list(range(d_min, d_max + 1)), ps, _make_cdf(ps)


# ============================================================================
# SEEDED LATENT MULTI-MODAL GENERATIVE SOURCE (NEVER DISCLOSED TO CANDIDATE)
# ============================================================================

def _build_multimodal_model(rng: random.Random) -> dict[str, Any]:
    # Hidden Markov transition matrix across the 4 latent regimes (no self-transition on switch;
    # segment durations follow geometric/Markov dwell distributions, ZERO explicit header bytes!).
    trans_p: list[list[float]] = []
    trans_c: list[list[float]] = []
    for r in range(4):
        others = [k for k in range(4) if k != r]
        rng.shuffle(others)
        raw = [0.0] * 4
        raw[others[0]] = rng.uniform(0.46, 0.58)
        raw[others[1]] = rng.uniform(0.25, 0.34)
        raw[others[2]] = 1.0 - raw[others[0]] - raw[others[1]]
        trans_p.append(raw)
        trans_c.append(_make_cdf(raw))

    # --- Regime 0: 2D Order-2 Spatio-Temporal PDE with Seed-Chosen Anisotropic 3x3 Stencil ---
    grid_h, grid_w = rng.choice([(12, 12), (14, 14), (16, 12), (12, 16)])
    end0 = rng.choice(["<", ">"])
    dx, dy = rng.choice([(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1)])
    c_t2 = round(rng.uniform(-0.24, -0.14), 4)
    c_adv = round(rng.uniform(0.20, 0.30), 4)
    c_sum_target = round(rng.uniform(0.93, 0.965), 4)
    c_t1 = round(c_sum_target - c_t2 - c_adv, 4)
    c_lx = round(rng.uniform(0.030, 0.060), 4)
    c_ly = round(rng.uniform(0.030, 0.060), 4)
    c_diag = round(rng.uniform(0.010, 0.025), 4)
    c_nl = round(rng.uniform(0.07, 0.13) * rng.choice([-1.0, 1.0]), 4)
    c_nl2 = round(rng.uniform(0.04, 0.08) * rng.choice([-1.0, 1.0]), 4)
    f0 = rng.randint(-35, 35)
    fax = round(rng.uniform(32.0, 68.0), 3)
    fay = round(rng.uniform(32.0, 68.0), 3)
    phx = round(rng.uniform(0.0, 2.0 * math.pi), 4)
    phy = round(rng.uniform(0.0, 2.0 * math.pi), 4)
    forcing_grid = [
        [
            int(
                round(
                    f0
                    + fax * math.sin(2.0 * math.pi * c / grid_w + phx)
                    + fay * math.cos(2.0 * math.pi * r / grid_h + phy)
                )
            )
            for c in range(grid_w)
        ]
        for r in range(grid_h)
    ]
    a_w = round(rng.uniform(0.60, 0.68), 4)
    a_n = round(rng.uniform(0.60, 0.68), 4)
    a_nw = round(a_w * a_n * rng.uniform(0.70, 0.82), 4)
    mu_pde = rng.randint(-350, 350)
    pde_init_e, pde_init_p, pde_init_c = _make_laplace_table(64, round(rng.uniform(13.5, 17.0), 3))
    pde_step_e, pde_step_p, pde_step_c = _make_laplace_table(32, round(rng.uniform(2.90, 3.60), 3))

    # --- Regime 1: Correlated Sparse-Graph / Depth-2 Context-Tree Residuals (4B records) ---
    bperm1 = [0, 1, 2, 3]
    rng.shuffle(bperm1)
    perm = list(range(256))
    rng.shuffle(perm)
    comm = [0] * 256
    comm_nodes: list[list[int]] = [[] for _ in range(8)]
    for idx, node in enumerate(perm):
        c_id = idx >> 5  # 8 communities x 32 nodes
        comm[node] = c_id
        comm_nodes[c_id].append(node)
    comm_node_p: list[list[float]] = []
    comm_node_c: list[list[float]] = []
    node_p_by_id = [0.0] * 256
    for c_id in range(8):
        order = list(comm_nodes[c_id])
        rng.shuffle(order)
        comm_nodes[c_id] = order
        w_zipf = [1.0 / ((r + 1.0) ** 1.75) for r in range(32)]
        wt = sum(w_zipf)
        ps = [w / wt for w in w_zipf]
        comm_node_p.append(ps)
        comm_node_c.append(_make_cdf(ps))
        for nd, pval in zip(order, ps):
            node_p_by_id[nd] = pval
    # Depth-2 context-tree over (comm[u], comm[u_prev] & 3) -> 32 contexts for target community cv
    comm_rank = list(range(8))
    rng.shuffle(comm_rank)
    ctx_b_p: list[list[float]] = []
    ctx_b_c: list[list[float]] = []
    for ctx in range(32):
        cu = ctx >> 2
        others = [k for k in range(8) if k != cu]
        hub_partner = comm_rank[0] if comm_rank[0] != cu else comm_rank[1]
        sec_partner = rng.choice([k for k in others if k != hub_partner])
        raw = [0.004] * 8
        raw[cu] = rng.uniform(0.74, 0.82)
        raw[hub_partner] = rng.uniform(0.11, 0.16)
        raw[sec_partner] = rng.uniform(0.04, 0.08)
        tot = sum(raw)
        ps = [w / tot for w in raw]
        ctx_b_p.append(ps)
        ctx_b_c.append(_make_cdf(ps))
    # Smoothly drifting order-2 AR(2) 14-bit edge weight + affine/XOR coupling + 2-bit GF(2) parity
    w_mat = [[rng.randint(1800, 6200) for _ in range(8)] for _ in range(8)]
    w_ar1 = round(rng.uniform(1.18, 1.34), 4)
    w_ar2 = round(rng.uniform(-0.36, -0.22), 4)
    w_pull = round(rng.uniform(0.06, 0.12), 4)
    ku = rng.randrange(1, 20, 2)
    kv = rng.randrange(1, 20, 2)
    kxor = rng.randrange(1, 10, 2)
    umode_p = [0.46, 0.34, 0.10, 0.04, 0.06]
    umode_c = _make_cdf(umode_p)
    p_vcache = round(rng.uniform(0.38, 0.48), 3)
    gw_e, gw_p, gw_c = _make_laplace_table(30, round(rng.uniform(2.60, 3.25), 3))
    chk_masks = [rng.randint(1, (1 << 30) - 1) for _ in range(2)]
    chk_const = rng.randint(1, 3)

    # --- Regime 2: Bit-Packed Variable-Width Fields NOT Aligned to Byte Boundaries ---
    # Four variable odd bit-widths: 11b, 15b, 17b, 13b (or 9b at root), shifting bit-phase
    # every record and ending on arbitrary odd/even byte offsets to break global alignment.
    bit_msb = rng.choice([True, False])
    tag_perm = [0, 1, 2, 3]
    rng.shuffle(tag_perm)
    scope_t_p: list[list[float]] = []
    scope_t_c: list[list[float]] = []
    for s in range(8):
        raw = [0.012] * 8
        raw[(s + 1) & 7] = rng.uniform(0.64, 0.74)
        raw[(s + 3) & 7] = rng.uniform(0.14, 0.22)
        tot = sum(raw)
        ps = [w / tot for w in raw]
        scope_t_p.append(ps)
        scope_t_c.append(_make_cdf(ps))
    subop_p: list[list[float]] = []
    subop_c: list[list[float]] = []
    for _ in range(16):
        picks = rng.sample(range(8), 2)
        raw = [0.005] * 8
        raw[picks[0]] = rng.uniform(0.78, 0.86)
        raw[picks[1]] = rng.uniform(0.09, 0.15)
        tot = sum(raw)
        ps = [w / tot for w in raw]
        subop_p.append(ps)
        subop_c.append(_make_cdf(ps))
    reg_raw = [0.003] * 16
    reg_raw[0], reg_raw[1], reg_raw[15], reg_raw[2] = 0.70, 0.16, 0.07, 0.04
    reg_tot = sum(reg_raw)
    reg_dp = [w / reg_tot for w in reg_raw]
    reg_dc = _make_cdf(reg_dp)
    regb_off = [[rng.randint(-1, 1) for _ in range(16)] for _ in range(8)]
    regb_raw = [0.003] * 16
    regb_raw[0], regb_raw[1], regb_raw[15] = 0.74, 0.14, 0.07
    regb_tot = sum(regb_raw)
    regb_dp = [w / regb_tot for w in regb_raw]
    regb_dc = _make_cdf(regb_dp)
    dv_off = [[rng.randint(-2, 2) for _ in range(8)] for _ in range(8)]
    dval_e, dval_p, dval_c = _make_laplace_table(11, round(rng.uniform(1.15, 1.48), 3))
    imm5_off = [[rng.randint(-1, 1) for _ in range(16)] for _ in range(8)]
    imm5_e, imm5_p, imm5_c = _make_laplace_table(7, round(rng.uniform(1.00, 1.30), 3))
    fbase_e, fbase_p, fbase_c = _make_laplace_table(16, round(rng.uniform(1.45, 1.85), 3))
    exit_c1 = rng.randrange(11, 61, 2)
    exit_c2 = rng.randrange(5, 31, 2)
    exit_xor = rng.randint(1, 255)

    # --- Regime 3: Order-2/3 Nonlinear Cross-Channel Coupled 3-Channel Telemetry (6B frames) ---
    end3 = rng.choice(["<", ">"])
    mu0 = rng.randint(-320, 320)
    mu1 = rng.randint(-320, 320)
    # Stable 3-pole AR(3) = complex conjugate resonant pair (r, w) + real pole pr
    r0_damp = round(rng.uniform(0.955, 0.978), 4)
    w0_freq = round(rng.uniform(0.14, 0.25), 4)
    pr0 = round(rng.uniform(0.24, 0.40), 4)
    a01 = round(2.0 * r0_damp * math.cos(w0_freq) + pr0, 5)
    a02 = round(-(r0_damp * r0_damp + 2.0 * r0_damp * pr0 * math.cos(w0_freq)), 5)
    a03 = round(r0_damp * r0_damp * pr0, 5)
    g01 = round(rng.uniform(4.0, 9.0) * rng.choice([-1.0, 1.0]), 3)
    g0_nl = round(-rng.uniform(4.0, 9.0), 3)

    r1_damp = round(rng.uniform(0.950, 0.975), 4)
    w1_freq = round(rng.uniform(0.18, 0.32), 4)
    pr1 = round(rng.uniform(0.22, 0.38), 4)
    b11 = round(2.0 * r1_damp * math.cos(w1_freq) + pr1, 5)
    b12 = round(-(r1_damp * r1_damp + 2.0 * r1_damp * pr1 * math.cos(w1_freq)), 5)
    b13 = round(r1_damp * r1_damp * pr1, 5)
    c10_v = round(rng.uniform(0.12, 0.24) * rng.choice([-1.0, 1.0]), 4)
    c10_a = round(rng.uniform(0.06, 0.14) * rng.choice([-1.0, 1.0]), 4)
    c10_nl = round(rng.uniform(6.0, 15.0) * rng.choice([-1.0, 1.0]), 3)

    k0 = rng.randint(-360, 360)
    k_ar1 = round(rng.uniform(0.26, 0.42), 4)
    k_ar2 = round(rng.uniform(-0.15, -0.05), 4)
    k1 = round(rng.uniform(0.35, 0.65) * rng.choice([-1.0, 1.0]), 4)
    k2 = round(rng.uniform(0.35, 0.65) * rng.choice([-1.0, 1.0]), 4)
    k3 = round(rng.uniform(0.45, 0.85) * rng.choice([-1.0, 1.0]), 4)
    k4 = round(rng.uniform(0.30, 0.60) * rng.choice([-1.0, 1.0]), 4)
    k5 = round(rng.uniform(0.35, 0.75) * rng.choice([-1.0, 1.0]), 4)
    k6 = round(rng.uniform(0.35, 0.65) * rng.choice([-1.0, 1.0]), 4)

    t0_e, t0_p, t0_c = _make_laplace_table(32, round(rng.uniform(2.90, 3.60), 3))
    t1_e, t1_p, t1_c = _make_laplace_table(32, round(rng.uniform(2.90, 3.60), 3))
    t2_e, t2_p, t2_c = _make_laplace_table(26, round(rng.uniform(2.25, 2.85), 3))

    # Geometric Markov dwell distributions targeting ~30-38 hidden segments across 98,304 bytes
    frame_bytes0 = grid_h * grid_w * 2
    min_f0 = max(7, 2500 // frame_bytes0)
    max_f0 = max(min_f0 + 8, 5600 // frame_bytes0)
    dwell = [
        _make_geom_dwell(min_f0, max_f0, 0.22),
        _make_geom_dwell(460, 1050, 1.0 / 280.0),
        _make_geom_dwell(580, 1380, 1.0 / 380.0),
        _make_geom_dwell(420, 960, 1.0 / 250.0),
    ]

    return {
        "trans_p": trans_p,
        "trans_c": trans_c,
        "dwell": dwell,
        "m0": {
            "h": grid_h,
            "w": grid_w,
            "endian": end0,
            "dx": dx,
            "dy": dy,
            "c_t1": c_t1,
            "c_t2": c_t2,
            "c_adv": c_adv,
            "c_lx": c_lx,
            "c_ly": c_ly,
            "c_diag": c_diag,
            "c_nl": c_nl,
            "c_nl2": c_nl2,
            "fg": forcing_grid,
            "a_w": a_w,
            "a_n": a_n,
            "a_nw": a_nw,
            "mu": mu_pde,
            "init_e": pde_init_e,
            "init_p": pde_init_p,
            "init_c": pde_init_c,
            "step_e": pde_step_e,
            "step_p": pde_step_p,
            "step_c": pde_step_c,
        },
        "m1": {
            "bperm": bperm1,
            "comm": comm,
            "comm_nodes": comm_nodes,
            "node_p_by_id": node_p_by_id,
            "comm_node_p": comm_node_p,
            "comm_node_c": comm_node_c,
            "ctx_b_p": ctx_b_p,
            "ctx_b_c": ctx_b_c,
            "w_mat": w_mat,
            "w_ar1": w_ar1,
            "w_ar2": w_ar2,
            "w_pull": w_pull,
            "ku": ku,
            "kv": kv,
            "kxor": kxor,
            "umode_p": umode_p,
            "umode_c": umode_c,
            "p_vcache": p_vcache,
            "gw_e": gw_e,
            "gw_p": gw_p,
            "gw_c": gw_c,
            "chk_masks": chk_masks,
            "chk_const": chk_const,
        },
        "m2": {
            "bit_msb": bit_msb,
            "tag_perm": tag_perm,
            "scope_t_p": scope_t_p,
            "scope_t_c": scope_t_c,
            "subop_p": subop_p,
            "subop_c": subop_c,
            "reg_dp": reg_dp,
            "reg_dc": reg_dc,
            "regb_off": regb_off,
            "regb_dp": regb_dp,
            "regb_dc": regb_dc,
            "dv_off": dv_off,
            "dval_e": dval_e,
            "dval_p": dval_p,
            "dval_c": dval_c,
            "imm5_off": imm5_off,
            "imm5_e": imm5_e,
            "imm5_p": imm5_p,
            "imm5_c": imm5_c,
            "fbase_e": fbase_e,
            "fbase_p": fbase_p,
            "fbase_c": fbase_c,
            "exit_c1": exit_c1,
            "exit_c2": exit_c2,
            "exit_xor": exit_xor,
        },
        "m3": {
            "endian": end3,
            "mu0": mu0,
            "mu1": mu1,
            "a01": a01,
            "a02": a02,
            "a03": a03,
            "g01": g01,
            "g0_nl": g0_nl,
            "b11": b11,
            "b12": b12,
            "b13": b13,
            "c10_v": c10_v,
            "c10_a": c10_a,
            "c10_nl": c10_nl,
            "k0": k0,
            "k_ar1": k_ar1,
            "k_ar2": k_ar2,
            "k1": k1,
            "k2": k2,
            "k3": k3,
            "k4": k4,
            "k5": k5,
            "k6": k6,
            "t0_e": t0_e,
            "t0_p": t0_p,
            "t0_c": t0_c,
            "t1_e": t1_e,
            "t1_p": t1_p,
            "t1_c": t1_c,
            "t2_e": t2_e,
            "t2_p": t2_p,
            "t2_c": t2_c,
        },
    }


def _gen_m0_pde(
    m0: dict[str, Any],
    n_frames: int,
    rng: random.Random,
    max_bytes: int,
) -> tuple[bytes, float, bool]:
    """Generate up to `n_frames` x (H x W) signed int16 2D order-2 PDE snapshots + exact entropy bits."""
    grid_h, grid_w = m0["h"], m0["w"]
    pack_h = struct.Struct(m0["endian"] + "h").pack
    dx, dy = m0["dx"], m0["dy"]
    c_t1, c_t2, c_adv = m0["c_t1"], m0["c_t2"], m0["c_adv"]
    c_lx, c_ly, c_diag = m0["c_lx"], m0["c_ly"], m0["c_diag"]
    c_nl, c_nl2, fg = m0["c_nl"], m0["c_nl2"], m0["fg"]
    a_w, a_n, a_nw, mu = m0["a_w"], m0["a_n"], m0["a_nw"], m0["mu"]
    init_e, init_p, init_c = m0["init_e"], m0["init_p"], m0["init_c"]
    step_e, step_p, step_c = m0["step_e"], m0["step_p"], m0["step_c"]
    log2_init_p = [-math.log2(p) for p in init_p]
    log2_step_p = [-math.log2(p) for p in step_p]

    out = bytearray()
    bits = 0.0

    # Frame 0: smooth 2D causal scanline field
    g_cur = [[0] * grid_w for _ in range(grid_h)]
    seed_off = rng.randint(-900, 900)
    bits += math.log2(1801.0)
    for r in range(grid_h):
        row = g_cur[r]
        prev_row = g_cur[r - 1] if r > 0 else None
        for c in range(grid_w):
            if r == 0 and c == 0:
                pred = mu + seed_off
            elif r == 0:
                pred = int(round(mu + a_w * (row[c - 1] - mu)))
            elif c == 0:
                pred = int(round(mu + a_n * (prev_row[0] - mu)))
            else:
                pred = int(
                    round(
                        mu
                        + a_w * (row[c - 1] - mu)
                        + a_n * (prev_row[c] - mu)
                        - a_nw * (prev_row[c - 1] - mu)
                    )
                )
            if pred > 12000:
                pred = 12000
            elif pred < -12000:
                pred = -12000
            ei = _sample_cdf(rng, init_c)
            val = _wrap_i16(pred + init_e[ei])
            row[c] = val
            b2 = pack_h(val)
            if len(out) + 2 <= max_bytes:
                out.extend(b2)
                bits += log2_init_p[ei]
            else:
                if len(out) < max_bytes:
                    out.append(b2[0])
                    p_byte = sum(
                        init_p[k]
                        for k, e_val in enumerate(init_e)
                        if pack_h(_wrap_i16(pred + e_val))[0] == b2[0]
                    )
                    bits += -math.log2(max(p_byte, 1e-12))
                return bytes(out), bits, True

    # Frames 1..n_frames-1: 2nd-order temporal + anisotropic 3x3 stencil + nonlinear Lorenz-96/gradient
    g_prev = g_cur
    for fr in range(1, n_frames):
        nxt = [[0] * grid_w for _ in range(grid_h)]
        use_t2 = fr >= 2
        for r in range(grid_h):
            r_n = (r - 1) % grid_h
            r_s = (r + 1) % grid_h
            r_adv = (r - dy) % grid_h
            g_r = g_cur[r]
            g_n = g_cur[r_n]
            g_s = g_cur[r_s]
            g_adv = g_cur[r_adv]
            g_pr = g_prev[r]
            fg_r = fg[r]
            nxt_r = nxt[r]
            for c in range(grid_w):
                c_w = (c - 1) % grid_w
                c_e = (c + 1) % grid_w
                c_m2 = (c - 2) % grid_w
                c_adv_i = (c - dx) % grid_w
                pc = g_r[c]
                lap_x = g_r[c_w] + g_r[c_e] - 2 * pc
                lap_y = g_n[c] + g_s[c] - 2 * pc
                diag = g_n[c_w] + g_n[c_e] + g_s[c_w] + g_s[c_e] - 4 * pc
                nl1 = ((g_r[c_e] - g_r[c_m2]) * g_r[c_w]) * (1.0 / 4096.0)
                nl2 = ((g_s[c] - g_n[c]) * (g_r[c_e] - g_r[c_w])) * (1.0 / 8192.0)
                t_core = (c_t1 * pc + c_t2 * g_pr[c]) if use_t2 else ((c_t1 + c_t2) * pc)
                pred = int(
                    round(
                        t_core
                        + c_adv * g_adv[c_adv_i]
                        + c_lx * lap_x
                        + c_ly * lap_y
                        + c_diag * diag
                        + c_nl * nl1
                        + c_nl2 * nl2
                        + fg_r[c]
                    )
                )
                if pred > 12000:
                    pred = 12000
                elif pred < -12000:
                    pred = -12000
                ei = _sample_cdf(rng, step_c)
                val = _wrap_i16(pred + step_e[ei])
                nxt_r[c] = val
                b2 = pack_h(val)
                if len(out) + 2 <= max_bytes:
                    out.extend(b2)
                    bits += log2_step_p[ei]
                else:
                    if len(out) < max_bytes:
                        out.append(b2[0])
                        p_byte = sum(
                            step_p[k]
                            for k, e_val in enumerate(step_e)
                            if pack_h(_wrap_i16(pred + e_val))[0] == b2[0]
                        )
                        bits += -math.log2(max(p_byte, 1e-12))
                    return bytes(out), bits, True
        g_prev = g_cur
        g_cur = nxt

    return bytes(out), bits, False


def _gen_m1_graph(
    m1: dict[str, Any],
    n_edges: int,
    rng: random.Random,
    max_bytes: int,
) -> tuple[bytes, float, bool]:
    """Generate up to `n_edges` x 4-byte sparse-graph / context-tree residual records + exact entropy bits."""
    bp0, bp1, bp2, bp3 = m1["bperm"]
    comm = m1["comm"]
    comm_nodes = m1["comm_nodes"]
    node_p_by_id = m1["node_p_by_id"]
    comm_node_c = m1["comm_node_c"]
    ctx_b_c = m1["ctx_b_c"]
    log2_cb = [[-math.log2(p) for p in row] for row in m1["ctx_b_p"]]
    w_mat = m1["w_mat"]
    w_ar1, w_ar2, w_pull = m1["w_ar1"], m1["w_ar2"], m1["w_pull"]
    ku, kv, kxor = m1["ku"], m1["kv"], m1["kxor"]
    umode_p, umode_c = m1["umode_p"], m1["umode_c"]
    p_vc = m1["p_vcache"]
    gw_e, gw_c = m1["gw_e"], m1["gw_c"]
    log2_gw = [-math.log2(p) for p in m1["gw_p"]]
    chk_masks = m1["chk_masks"]
    chk_const = m1["chk_const"]

    out = bytearray()
    bits = 0.0
    u = rng.randrange(256)
    bits += 8.0
    v_prev = u
    cu_prev = comm[u]
    w_base0 = w_mat[cu_prev][cu_prev] + rng.randint(-500, 500)
    bits += math.log2(1001.0)
    w_p1, w_p2 = w_base0, w_base0
    lru = [u]

    for idx in range(n_edges):
        rec_bits = 0.0
        if idx > 0:
            u_prev = u
            um = _sample_cdf(rng, umode_c)
            if um == 0:
                u = v_prev
            elif um == 1:
                u = u_prev
            elif um == 2:
                u = (u_prev + 1) & 255
            elif um == 3:
                u = (u_prev + 2) & 255
            else:
                cj = comm[v_prev]
                ui = _sample_cdf(rng, comm_node_c[cj])
                u = comm_nodes[cj][ui]
            # Exact marginal P(u | u_prev, v_prev) summed across all latent modes emitting u
            p_u = 0.0
            if u == v_prev:
                p_u += umode_p[0]
            if u == u_prev:
                p_u += umode_p[1]
            if u == ((u_prev + 1) & 255):
                p_u += umode_p[2]
            if u == ((u_prev + 2) & 255):
                p_u += umode_p[3]
            if comm[u] == comm[v_prev]:
                p_u += umode_p[4] * node_p_by_id[u]
            rec_bits += -math.log2(max(p_u, 1e-12))

        cu = comm[u]
        ctx = (cu << 2) | (cu_prev & 3)
        cv = _sample_cdf(rng, ctx_b_c[ctx])
        rec_bits += log2_cb[ctx][cv]

        cands = [nd for nd in lru if comm[nd] == cv]
        if cands and rng.random() < p_vc:
            v = cands[rng.randrange(len(cands))]
        else:
            vi = _sample_cdf(rng, comm_node_c[cv])
            v = comm_nodes[cv][vi]
        # Exact marginal P(v | cv, lru) summed across cache-hit and Zipf draw paths
        p_v = ((1.0 - p_vc) if cands else 1.0) * node_p_by_id[v]
        if v in cands:
            p_v += p_vc / len(cands)
        rec_bits += -math.log2(max(p_v, 1e-12))

        ei = _sample_cdf(rng, gw_c)
        rec_bits += log2_gw[ei]
        target_w = w_mat[cu][cv] + ((u * ku + v * kv + (u ^ v) * kxor) & 31)
        w_pred = (1.0 - w_pull) * (w_ar1 * w_p1 + w_ar2 * w_p2) + w_pull * target_w
        w = (int(round(w_pred)) + gw_e[ei]) & 16383

        payload30 = u | (v << 8) | (w << 16)
        chk = chk_const
        for bi, mask in enumerate(chk_masks):
            if (payload30 & mask).bit_count() & 1:
                chk ^= 1 << bi
        fields = (u, v, w & 0xFF, ((w >> 8) & 63) | (chk << 6))
        b4 = bytes((fields[bp0], fields[bp1], fields[bp2], fields[bp3]))
        if len(out) + 4 <= max_bytes:
            out.extend(b4)
            bits += rec_bits
        else:
            rem = max_bytes - len(out)
            if rem > 0:
                out.extend(b4[:rem])
                bits += rec_bits * (rem / 4.0)
            return bytes(out), bits, True

        v_prev = v
        cu_prev = cu
        w_p2, w_p1 = w_p1, w
        if v in lru:
            lru.remove(v)
        lru.insert(0, v)
        if len(lru) > 6:
            lru.pop()

    return bytes(out), bits, False


def _gen_m2_bitpack(
    m2: dict[str, Any],
    n_ops: int,
    rng: random.Random,
    max_bytes: int,
) -> tuple[bytes, float, bool]:
    """Generate bit-packed variable-width (9/11/13/15/17-bit) nested-scope records + exact entropy bits."""
    bit_msb = m2["bit_msb"]
    tp = m2["tag_perm"]
    scope_t_c = m2["scope_t_c"]
    log2_st = [[-math.log2(p) for p in row] for row in m2["scope_t_p"]]
    subop_c = m2["subop_c"]
    log2_so = [[-math.log2(p) for p in row] for row in m2["subop_p"]]
    reg_dc = m2["reg_dc"]
    log2_rd = [-math.log2(p) for p in m2["reg_dp"]]
    regb_off = m2["regb_off"]
    regb_dc = m2["regb_dc"]
    log2_rb = [-math.log2(p) for p in m2["regb_dp"]]
    dv_off = m2["dv_off"]
    dval_e, dval_c = m2["dval_e"], m2["dval_c"]
    log2_dv = [-math.log2(p) for p in m2["dval_p"]]
    imm5_off = m2["imm5_off"]
    imm5_e, imm5_c = m2["imm5_e"], m2["imm5_c"]
    log2_i5 = [-math.log2(p) for p in m2["imm5_p"]]
    fbase_e, fbase_c = m2["fbase_e"], m2["fbase_c"]
    log2_fb = [-math.log2(p) for p in m2["fbase_p"]]
    exit_c1, exit_c2, exit_xor = m2["exit_c1"], m2["exit_c2"], m2["exit_xor"]

    out = bytearray()
    cur_byte = 0
    nb = 0
    bits = 0.0
    max_bits = max_bytes * 8
    emitted_bits = 0
    truncated = False

    def push_bits(val: int, width: int) -> None:
        nonlocal cur_byte, nb, emitted_bits, truncated
        if bit_msb:
            for sh in range(width - 1, -1, -1):
                if emitted_bits >= max_bits:
                    truncated = True
                    return
                cur_byte = (cur_byte << 1) | ((val >> sh) & 1)
                nb += 1
                emitted_bits += 1
                if nb == 8:
                    out.append(cur_byte)
                    cur_byte = 0
                    nb = 0
        else:
            for sh in range(width):
                if emitted_bits >= max_bits:
                    truncated = True
                    return
                cur_byte |= ((val >> sh) & 1) << nb
                nb += 1
                emitted_bits += 1
                if nb == 8:
                    out.append(cur_byte)
                    cur_byte = 0
                    nb = 0

    root_st = rng.randrange(8)
    root_fb = rng.randrange(256)
    bits += 3.0 + 8.0
    stack: list[list[int]] = [[root_st, root_fb, 0, 0]]
    prev_cls = 0
    prev_fmt = 0

    for _ in range(n_ops):
        if emitted_bits >= max_bits:
            truncated = True
            break
        depth = len(stack) - 1
        cur = stack[-1]
        cur_st, cur_fb, cur_lreg, cur_cnt = cur[0], cur[1], cur[2], cur[3]

        if depth == 0:
            probs = (0.80, 0.11, 0.06, 0.03) if prev_fmt == 0 else (0.34, 0.50, 0.12, 0.04)
        elif depth < 4:
            probs = (0.76, 0.12, 0.05, 0.07) if prev_fmt == 0 else (0.32, 0.44, 0.10, 0.14)
        else:
            probs = (0.72, 0.12, 0.00, 0.16) if prev_fmt == 0 else (0.30, 0.42, 0.00, 0.28)

        u = rng.random()
        if u < probs[0]:
            fmt = 0
        elif u < probs[0] + probs[1]:
            fmt = 1
        elif u < probs[0] + probs[1] + probs[2]:
            fmt = 2
        else:
            fmt = 3

        rec_bits = -math.log2(probs[fmt])
        tag = tp[fmt]
        b0 = emitted_bits

        if fmt == 0:
            # Format A: 11 bits = tag(2) | subop(3) | zigzag_dval(6)
            ctx = ((cur_st & 3) << 2) | prev_cls
            so = _sample_cdf(rng, subop_c[ctx])
            rec_bits += log2_so[ctx][so]
            ei = _sample_cdf(rng, dval_c)
            rec_bits += log2_dv[ei]
            dval = _zigzag_u(dv_off[cur_st][so] + dval_e[ei], 63)
            w_rec = 11
            push_bits(tag, 2)
            push_bits(so, 3)
            push_bits(dval, 6)
            cur[3] = cur_cnt + 1
            prev_cls = so & 3
        elif fmt == 1:
            # Format B: 15 bits = tag(2) | zz_dra(4) | zz_drb(4) | zz_imm5(5)
            dra = _sample_cdf(rng, reg_dc)
            rec_bits += log2_rd[dra]
            ra = (cur_lreg + dra) & 15
            drb = _sample_cdf(rng, regb_dc)
            rec_bits += log2_rb[drb]
            rbv = (ra + regb_off[cur_st][ra] + drb) & 15
            ei = _sample_cdf(rng, imm5_c)
            rec_bits += log2_i5[ei]
            imm5 = _zigzag_u(imm5_off[cur_st][ra] + imm5_e[ei], 31)
            w_rec = 15
            push_bits(tag, 2)
            push_bits(_zigzag_u(dra if dra < 8 else dra - 16, 15), 4)
            push_bits(_zigzag_u(drb if drb < 8 else drb - 16, 15), 4)
            push_bits(imm5, 5)
            cur[2] = ra
            cur[3] = cur_cnt + 1
            prev_cls = (ra ^ rbv) & 3
        elif fmt == 2:
            # Format C (Scope-Enter): 17 bits = tag(2) | new_st(3) | zz_dr(4) | zz_fb_delta(8)
            nst = _sample_cdf(rng, scope_t_c[cur_st])
            rec_bits += log2_st[cur_st][nst]
            dr = _sample_cdf(rng, reg_dc)
            rec_bits += log2_rd[dr]
            ireg = (cur_lreg + dr) & 15
            fi = _sample_cdf(rng, fbase_c)
            rec_bits += log2_fb[fi]
            fb = (cur_fb + fbase_e[fi]) & 255
            w_rec = 17
            push_bits(tag, 2)
            push_bits(nst, 3)
            push_bits(_zigzag_u(dr if dr < 8 else dr - 16, 15), 4)
            push_bits(_zigzag_u(fbase_e[fi], 255), 8)
            stack.append([nst, fb, ireg, 0])
            prev_cls = 0
        else:
            if depth > 0:
                # Format D (Scope-Exit): 13 bits = tag(2) | cur_st(3) | deterministic_sig(8) (0 extra bits!)
                sig = (cur_fb ^ ((cur_cnt * exit_c1 + cur_lreg * exit_c2) & 255) ^ exit_xor) & 255
                w_rec = 13
                push_bits(tag, 2)
                push_bits(cur_st, 3)
                push_bits(sig, 8)
                stack.pop()
                prev_cls = 1
            else:
                # Format D0 (Root re-scope): 9 bits = tag(2) | new_st(3) | zz_dr(4)
                nst = _sample_cdf(rng, scope_t_c[cur_st])
                rec_bits += log2_st[cur_st][nst]
                dr = _sample_cdf(rng, reg_dc)
                rec_bits += log2_rd[dr]
                nreg = (cur_lreg + dr) & 15
                w_rec = 9
                push_bits(tag, 2)
                push_bits(nst, 3)
                push_bits(_zigzag_u(dr if dr < 8 else dr - 16, 15), 4)
                cur[0] = nst
                cur[2] = nreg
                cur[3] = 0
                prev_cls = 2

        prev_fmt = fmt
        bits += rec_bits * ((emitted_bits - b0) / float(w_rec))
        if truncated:
            break

    # Deterministic final partial-byte padding (0 extra entropy bits -> arbitrary odd/even byte length!)
    if nb > 0 and len(out) < max_bytes:
        pad_w = 8 - nb
        pad_val = ((cur_byte * 13 + len(out) * 7) ^ exit_xor) & ((1 << pad_w) - 1)
        push_bits(pad_val, pad_w)

    return bytes(out), bits, truncated


def _gen_m3_telemetry(
    m3: dict[str, Any],
    n_frames: int,
    rng: random.Random,
    max_bytes: int,
) -> tuple[bytes, float, bool]:
    """Generate up to `n_frames` x 6-byte order-2/3 nonlinear cross-channel coupled telemetry + exact entropy bits."""
    pack_3h = struct.Struct(m3["endian"] + "hhh").pack
    mu0, mu1 = m3["mu0"], m3["mu1"]
    a01, a02, a03, g01, g0_nl = m3["a01"], m3["a02"], m3["a03"], m3["g01"], m3["g0_nl"]
    b11, b12, b13 = m3["b11"], m3["b12"], m3["b13"]
    c10_v, c10_a, c10_nl = m3["c10_v"], m3["c10_a"], m3["c10_nl"]
    k0, k_ar1, k_ar2 = m3["k0"], m3["k_ar1"], m3["k_ar2"]
    k1, k2, k3, k4, k5, k6 = m3["k1"], m3["k2"], m3["k3"], m3["k4"], m3["k5"], m3["k6"]
    t0_e, t0_c = m3["t0_e"], m3["t0_c"]
    t1_e, t1_c = m3["t1_e"], m3["t1_c"]
    t2_e, t2_c = m3["t2_e"], m3["t2_c"]
    log2_t0 = [-math.log2(p) for p in m3["t0_p"]]
    log2_t1 = [-math.log2(p) for p in m3["t1_p"]]
    log2_t2 = [-math.log2(p) for p in m3["t2_p"]]

    out = bytearray()
    bits = 0.0

    # Smooth initial position + velocity priors (exact uniform prior bits counted)
    p0_i = rng.randint(-900, 900)
    v0_i = rng.randint(-60, 60)
    x0_p3 = mu0 + p0_i
    x0_p2 = x0_p3 + v0_i
    x0_p1 = x0_p2 + v0_i

    p1_i = rng.randint(-900, 900)
    v1_i = rng.randint(-60, 60)
    x1_p3 = mu1 + p1_i
    x1_p2 = x1_p3 + v1_i
    x1_p1 = x1_p2 + v1_i

    p2_i = rng.randint(-700, 700)
    v2_i = rng.randint(-50, 50)
    x2_p2 = k0 + p2_i
    x2_p1 = x2_p2 + v2_i

    bits += (
        2.0 * (math.log2(1801.0) + math.log2(121.0))
        + math.log2(1401.0)
        + math.log2(101.0)
    )

    for _ in range(n_frames):
        d01, d02, d03 = x0_p1 - mu0, x0_p2 - mu0, x0_p3 - mu0
        d11, d12, d13 = x1_p1 - mu1, x1_p2 - mu1, x1_p3 - mu1

        # Ch0: Order-3 AR(3) + bounded smooth nonlinear cross-feedback from Ch1 + soft cubic restoring
        p0 = int(
            round(
                mu0
                + a01 * d01
                + a02 * d02
                + a03 * d03
                + g01 * math.tanh(d11 / 700.0)
                + g0_nl * math.tanh(d01 / 900.0) * (abs(d01) / (900.0 + abs(d01)))
            )
        )
        if p0 > 12000:
            p0 = 12000
        elif p0 < -12000:
            p0 = -12000
        i0 = _sample_cdf(rng, t0_c)
        x0 = _wrap_i16(p0 + t0_e[i0])

        # Ch1: Order-3 AR(3) + velocity, acceleration (order-2), and bilinear nonlinear coupling from Ch0
        vx = x0 - x0_p1
        ax = x0 - 2 * x0_p1 + x0_p2
        p1 = int(
            round(
                mu1
                + b11 * d11
                + b12 * d12
                + b13 * d13
                + c10_v * vx
                + c10_a * ax
                + c10_nl * math.tanh(((x0 - mu0) * d11) / 300000.0)
            )
        )
        if p1 > 12000:
            p1 = 12000
        elif p1 < -12000:
            p1 = -12000
        i1 = _sample_cdf(rng, t1_c)
        x1 = _wrap_i16(p1 + t1_e[i1])

        # Ch2: Order-2 AR + quadratic, cross-product, angular-momentum (dx*vy - dy*vx), and |dx-dy| coupling
        dx = x0 - mu0
        dy = x1 - mu1
        vy = x1 - x1_p1
        p2 = int(
            round(
                k0
                + k_ar1 * (x2_p1 - k0)
                + k_ar2 * (x2_p2 - k0)
                + k1 * dx
                + k2 * dy
                + k3 * (dx * dy) * (1.0 / 2048.0)
                + k4 * (dx * dx - dy * dy) * (1.0 / 4096.0)
                + k5 * (dx * vy - dy * vx) * (1.0 / 2048.0)
                + k6 * abs(dx - dy)
            )
        )
        if p2 > 24000:
            p2 = 24000
        elif p2 < -24000:
            p2 = -24000
        i2 = _sample_cdf(rng, t2_c)
        x2 = _wrap_i16(p2 + t2_e[i2])

        b6 = pack_3h(x0, x1, x2)
        rec_bits = log2_t0[i0] + log2_t1[i1] + log2_t2[i2]
        if len(out) + 6 <= max_bytes:
            out.extend(b6)
            bits += rec_bits
        else:
            rem = max_bytes - len(out)
            if rem > 0:
                out.extend(b6[:rem])
                bits += rec_bits * (rem / 6.0)
            return bytes(out), bits, True

        x0_p3, x0_p2, x0_p1 = x0_p2, x0_p1, x0
        x1_p3, x1_p2, x1_p1 = x1_p2, x1_p1, x1
        x2_p2, x2_p1 = x2_p1, x2

    return bytes(out), bits, False


def _draw_multimodal_stream(
    model: dict[str, Any],
    draw_rng: random.Random,
) -> tuple[bytes, float, list[float], int]:
    """Synthesize one exact 98,304-byte (96 KB) headerless Markov-switched stream and exact H_floor."""
    out = bytearray()
    mod_bits = [0.0, 0.0, 0.0, 0.0]
    sw_bits = 2.0  # Uniform initial hidden regime in {0, 1, 2, 3}
    cur_r = draw_rng.randrange(4)
    n_segs = 0

    while len(out) < _STREAM_BYTES:
        rem = _STREAM_BYTES - len(out)
        vals, ps, cdf = model["dwell"][cur_r]
        di = _sample_cdf(draw_rng, cdf)
        n_units = vals[di]

        if cur_r == 0:
            payload, b, trunc = _gen_m0_pde(model["m0"], n_units, draw_rng, rem)
        elif cur_r == 1:
            payload, b, trunc = _gen_m1_graph(model["m1"], n_units, draw_rng, rem)
        elif cur_r == 2:
            payload, b, trunc = _gen_m2_bitpack(model["m2"], n_units, draw_rng, rem)
        else:
            payload, b, trunc = _gen_m3_telemetry(model["m3"], n_units, draw_rng, rem)

        if not trunc:
            sw_bits += -math.log2(ps[di])
        else:
            # Right-censored dwell probability at stream boundary
            sw_bits += -math.log2(max(sum(ps[di:]), 1e-12))

        out.extend(payload)
        mod_bits[cur_r] += b
        n_segs += 1

        if len(out) < _STREAM_BYTES:
            nxt_r = _sample_cdf(draw_rng, model["trans_c"][cur_r])
            sw_bits += -math.log2(model["trans_p"][cur_r][nxt_r])
            cur_r = nxt_r

    raw = bytes(out)
    if len(raw) != _STREAM_BYTES:
        raise RuntimeError(f"APEX-A1 stream length invariant violated: {len(raw)} != {_STREAM_BYTES}")
    total_h_bytes = (sw_bits + sum(mod_bits)) / 8.0
    return raw, total_h_bytes, [b / 8.0 for b in mod_bits], n_segs


# ============================================================================
# GENERATE ITEM (ZERO-SPOILER `problem.md`)
# ============================================================================

def _gen_apex_a1(master_seed: str, task_dir: Path) -> dict[str, Any]:
    model_rng = derive_rng(master_seed, "apex_v10::APEX-A1::model")
    pub_rng = derive_rng(master_seed, "apex_v10::APEX-A1::sample")
    hid0_rng = derive_rng(master_seed, "apex_v10::APEX-A1::hidden_0")
    hid1_rng = derive_rng(master_seed, "apex_v10::APEX-A1::hidden_1")

    model = _build_multimodal_model(model_rng)
    pub_bytes, pub_h, _, pub_segs = _draw_multimodal_stream(model, pub_rng)
    hid0_bytes, hid0_h, hid0_mod_h, hid0_segs = _draw_multimodal_stream(model, hid0_rng)
    hid1_bytes, hid1_h, hid1_mod_h, hid1_segs = _draw_multimodal_stream(model, hid1_rng)

    lzma_pub = len(lzma.compress(pub_bytes, format=lzma.FORMAT_XZ, filters=_LZMA9_FILTERS))
    lzma_h0 = len(lzma.compress(hid0_bytes, format=lzma.FORMAT_XZ, filters=_LZMA9_FILTERS))
    lzma_h1 = len(lzma.compress(hid1_bytes, format=lzma.FORMAT_XZ, filters=_LZMA9_FILTERS))
    avg_lzma = 0.5 * (lzma_h0 + lzma_h1)
    avg_h = 0.5 * (hid0_h + hid1_h)

    if avg_h >= 0.58 * avg_lzma:
        raise RuntimeError(
            f"APEX-A1 anti-saturation gap violated: H_floor={avg_h:.1f}B >= 0.58 * lzma={avg_lzma:.1f}B"
        )

    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "sample.bin").write_bytes(pub_bytes)

    public_data = {
        "task_id": "APEX-A1",
        "points": 100,
        "stream_length_bytes": _STREAM_BYTES,
        "sample_file": "sample.bin",
        "num_hidden_streams": 2,
        "soft_code_size_limit_bytes": _CODE_SOFT_LIMIT,
        "submission_file": "submissions/APEX_A1.py",
    }

    # STRICTLY ZERO-SPOILER problem statement (zero hints about internal sub-generators or formats!)
    problem_md = """# APEX-A1: Zero-Spoiler Multi-Modal Cross-Process Lossless Compression (100 pts)

## Objective
You are given `sample.bin` (96 KB = 98,304 bytes) drawn from an unknown structured multi-modal source.

Implement a pure-Python stdlib lossless compressor/decompressor in `submissions/APEX_A1.py` defining:
- `encode(data: bytes) -> bytes`
- `decode(blob: bytes) -> bytes`

## Cross-Process Low-IL Sandbox Evaluation
Your compressor will be evaluated in **TWO SEPARATE OS Low-IL sandbox processes** (each running in its own fresh empty temporary directory, pure Python stdlib only, 512 MB memory limit, no filesystem writes or network access; note that `lzma` presets `7..9` default to 16–64 MB dictionaries exceeding 512 MB, so pass `dict_size=1<<20` or `preset<=6` if invoking `lzma` on 96 KB inputs):
1. **Process 1 (`encode`)**: compresses `sample.bin` AND **two unseen 96 KB test streams** drawn independently from the exact same latent source.
2. **Process 2 (`decode`)**: launched separately in a new empty working directory with shuffled blob order; must reconstruct all three streams **100% bit-exact** (any mismatch on any stream scores `0.0`).

## Scoring (100 pts)
- Standard general-purpose compressors (`zlib`, `lzma`) earn low baseline credit (`lzma -9` is anchored at `20.0 / 100`); high scores require discovering and modeling the latent multi-modal structure directly from `sample.bin` and generalizing to the two unseen streams.
- Score is a smooth continuous strictly convex function of average compressed size across the two unseen streams, rising from `0.0` at uncompressed size (`98,304` B) through `20.0` at `lzma -9` to `100.0` near the structural entropy floor.
- A smooth gentle multiplier applies only if `len(APEX_A1.py) > 49,152` bytes (48 KB; zero penalty at `<= 48 KB`).
"""

    (task_dir / "problem.md").write_text(problem_md.strip() + "\n", encoding="utf-8")
    atomic_write_json(task_dir / "data.json", public_data, compact=True)

    return {
        "item_id": "APEX-A1",
        "max_points": 100,
        "stream_bytes": _STREAM_BYTES,
        "public_b64": base64.b64encode(pub_bytes).decode("ascii"),
        "hidden_b64": [
            base64.b64encode(hid0_bytes).decode("ascii"),
            base64.b64encode(hid1_bytes).decode("ascii"),
        ],
        "public_h_floor_bytes": round(pub_h, 4),
        "hidden_h_floor_bytes": [round(hid0_h, 4), round(hid1_h, 4)],
        "avg_h_floor_bytes": round(avg_h, 4),
        "public_lzma9_bytes": lzma_pub,
        "hidden_lzma9_bytes": [lzma_h0, lzma_h1],
        "avg_lzma9_bytes": round(avg_lzma, 4),
        "hidden_modality_h_bytes": [
            [round(x, 2) for x in hid0_mod_h],
            [round(x, 2) for x in hid1_mod_h],
        ],
        "hidden_num_segments": [pub_segs, hid0_segs, hid1_segs],
    }


# ============================================================================
# CROSS-PROCESS LOW-IL SANDBOX GRADING
# ============================================================================

def _run_apex_a1_sandbox(
    cand_src: str,
    body_code: str,
    init_obj: Any,
    timeout_sec: int = 30,
) -> tuple[Any | None, str | None]:
    nonce = secrets.token_hex(8)
    marker = f"__AIBENCH_APEX_A1_{nonce}__:"
    # Preload pure lossless stdlib compression wrappers before the audit hook activates
    # (prevents PEP 784 `compression._common` os.stat audit blocks on Python 3.14+).
    preload_hdr = "import lzma as _pre_lzma, bz2 as _pre_bz2, zlib as _pre_zlib; del _pre_lzma, _pre_bz2, _pre_zlib\n"
    full_script = preload_hdr + build_isolated_boot_script(
        harness_body=body_code,
        mode="algo",
        interactive=False,
        marker=marker,
        need_mem_tools=False,
    )
    try:
        # cwd=None guarantees a brand-new isolated TemporaryDirectory per process!
        rc, stdout_txt, stderr_txt = run_low_il_batch(
            {"boot": full_script, "source": cand_src, "init": init_obj},
            timeout_sec=timeout_sec,
            cwd=None,
        )
    except TimeoutError:
        return None, f"Sandbox timeout ({timeout_sec}s) exceeded"
    except Exception as exc:
        return None, f"Sandbox execution error: {exc}"

    if rc != 0:
        tail = (stderr_txt or stdout_txt or "Crash")[-350:].strip()
        return None, f"Sandbox runtime error (rc={rc}): {tail}"

    for line in reversed(stdout_txt.splitlines()):
        if line.startswith(marker):
            try:
                return json.loads(line[len(marker):]), None
            except json.JSONDecodeError as exc:
                return None, f"Malformed sandbox output: {exc}"
    return None, "Candidate process failed to emit protocol result"


def _compute_compression_score(
    avg_hidden_bytes: float,
    raw_bytes: float,
    lzma_bytes: float,
    h_floor_bytes: float,
    src_len: int,
) -> tuple[float, float, float]:
    """Smooth convex monotonic curve anchored at raw->0.0, lzma9->20.0, 1.01*h_floor->100.0."""
    target_floor = 1.01 * h_floor_bytes

    if avg_hidden_bytes >= raw_bytes:
        base_score = 0.0
    elif avg_hidden_bytes >= lzma_bytes:
        denom = max(1.0, raw_bytes - lzma_bytes)
        u = max(0.0, min(1.0, (raw_bytes - avg_hidden_bytes) / denom))
        # Smooth rise from 0.0 (raw) to exact 20.0 (lzma -9); zlib -9 lands ~9-13/100
        base_score = _LZMA_ANCHOR_PTS * (u ** 1.30)
    elif avg_hidden_bytes <= target_floor:
        base_score = 100.0
    else:
        denom = max(1.0, lzma_bytes - target_floor)
        t = max(0.0, min(1.0, (lzma_bytes - avg_hidden_bytes) / denom))
        # Strict convex entropy-ratio curve: t=0.75 -> 57.9/100, t=0.85 -> 72.4/100, t=1.00 -> 100.0/100
        base_score = _LZMA_ANCHOR_PTS + (100.0 - _LZMA_ANCHOR_PTS) * (t ** 2.6)

    if src_len <= _CODE_SOFT_LIMIT:
        code_mult = 1.0
    else:
        code_mult = max(
            0.25,
            math.exp(-(src_len - _CODE_SOFT_LIMIT) / float(_CODE_SOFT_LIMIT)),
        )

    final_score = round(max(0.0, min(100.0, base_score * code_mult)), 2)
    return final_score, base_score, code_mult


def _grade_apex_a1(workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    sub_dir = Path(workspace) / "submissions"
    cand_src, rerr = safe_read_submission_text(sub_dir, "APEX_A1.py", max_bytes=512_000)
    if rerr or cand_src is None:
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": rerr or "APEX_A1.py missing",
            "metrics": {"roundtrip_ok": False},
        }

    src_len = len(cand_src.encode("utf-8"))
    pub_b64 = secret["public_b64"]
    hid_b64_list = list(secret["hidden_b64"])
    all_b64 = [pub_b64, hid_b64_list[0], hid_b64_list[1]]
    all_raw = [base64.b64decode(s) for s in all_b64]

    # PROCESS 1 (Low-IL, fresh empty temp dir): encode(sample), encode(hidden_0), encode(hidden_1)
    enc_body = f"""
import base64
_enc = getattr(mod, "encode")
blobs_b64 = []
for b64_in in _INIT_DATA:
    raw = base64.b64decode(b64_in)
    out_b = run_in_isolated_thread(_enc, raw)
    if type(out_b) not in (bytes, bytearray):
        raise TypeError("encode() must return bytes")
    b = bytes(out_b)
    if len(b) > {_BLOB_HARD_LIMIT}:
        raise ValueError("Encoded blob exceeds {_BLOB_HARD_LIMIT} B safety limit")
    blobs_b64.append(base64.b64encode(b).decode("ascii"))
_PROTO_OUT.write(_NONCE_MARKER + json.dumps(blobs_b64) + "\\n")
_PROTO_OUT.flush()
"""
    enc_res, e_err = _run_apex_a1_sandbox(cand_src, enc_body, all_b64, timeout_sec=30)
    if e_err or not isinstance(enc_res, list) or len(enc_res) != 3:
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": f"Process 1 (encode) failed: {e_err or 'Bad output'}",
            "metrics": {"roundtrip_ok": False},
        }

    blobs = [base64.b64decode(s) for s in enc_res]

    # PROCESS 2 (SEPARATE Low-IL process, SEPARATE fresh empty temp dir, shuffled order): decode()
    perm = [0, 1, 2]
    # Non-trivial random permutation (never identity if we can pick any of the 6 permutations via secrets)
    perm_choices = ([1, 2, 0], [2, 0, 1], [2, 1, 0], [0, 2, 1], [1, 0, 2])
    perm = list(perm_choices[secrets.randbelow(len(perm_choices))])
    dec_inputs = [enc_res[i] for i in perm]

    dec_body = """
import base64
_dec = getattr(mod, "decode")
outs_b64 = []
for b64_blob in _INIT_DATA:
    blob = base64.b64decode(b64_blob)
    raw = run_in_isolated_thread(_dec, blob)
    if type(raw) not in (bytes, bytearray):
        raise TypeError("decode() must return bytes")
    outs_b64.append(base64.b64encode(bytes(raw)).decode("ascii"))
_PROTO_OUT.write(_NONCE_MARKER + json.dumps(outs_b64) + "\\n")
_PROTO_OUT.flush()
"""
    dec_res, d_err = _run_apex_a1_sandbox(cand_src, dec_body, dec_inputs, timeout_sec=30)
    if d_err or not isinstance(dec_res, list) or len(dec_res) != 3:
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": f"Process 2 (decode) failed: {d_err or 'Bad output'}",
            "metrics": {"roundtrip_ok": False},
        }

    rec = [b"", b"", b""]
    for pos, orig_idx in enumerate(perm):
        rec[orig_idx] = base64.b64decode(dec_res[pos])

    ok_flags = [rec[i] == all_raw[i] for i in range(3)]
    if not all(ok_flags):
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": (
                f"Round-trip mismatch across isolated processes "
                f"(sample_ok={ok_flags[0]}, hidden0_ok={ok_flags[1]}, hidden1_ok={ok_flags[2]})"
            ),
            "metrics": {
                "roundtrip_ok": False,
                "sample_ok": ok_flags[0],
                "hidden0_ok": ok_flags[1],
                "hidden1_ok": ok_flags[2],
            },
        }

    raw_bytes = float(secret.get("stream_bytes", _STREAM_BYTES))
    avg_lzma = float(secret["avg_lzma9_bytes"])
    avg_h = float(secret["avg_h_floor_bytes"])
    hid_lens = [len(blobs[1]), len(blobs[2])]
    avg_hid_bytes = 0.5 * (hid_lens[0] + hid_lens[1])

    score, base_score, code_mult = _compute_compression_score(
        avg_hidden_bytes=avg_hid_bytes,
        raw_bytes=raw_bytes,
        lzma_bytes=avg_lzma,
        h_floor_bytes=avg_h,
        src_len=src_len,
    )

    vs_lzma_pct = 100.0 * (avg_lzma - avg_hid_bytes) / max(1.0, avg_lzma)
    return {
        "score": score,
        "max_points": 100,
        "detail": (
            f"2-process Low-IL round-trip OK (3/3); avg_hidden={avg_hid_bytes:.1f}B "
            f"(lzma9={avg_lzma:.1f}B, H_floor={avg_h:.1f}B, vs_lzma={vs_lzma_pct:+.1f}%, "
            f"sample={len(blobs[0])}B, code={src_len}B)"
        ),
        "metrics": {
            "roundtrip_ok": True,
            "sample_blob_bytes": len(blobs[0]),
            "hidden_blob_bytes": hid_lens,
            "avg_hidden_bytes": round(avg_hid_bytes, 2),
            "avg_lzma9_bytes": avg_lzma,
            "avg_h_floor_bytes": avg_h,
            "h_over_lzma": round(avg_h / max(1.0, avg_lzma), 4),
            "vs_lzma_pct": round(vs_lzma_pct, 2),
            "ratio_to_h_floor": round(avg_hid_bytes / max(1.0, avg_h), 4),
            "base_score": round(base_score, 2),
            "code_bytes": src_len,
            "code_mult": round(code_mult, 4),
        },
    }


# ============================================================================
# SMOKE SOLVERS (`naive` = zlib -9, `heuristic` = lzma -9; ZERO secret peeking!)
# ============================================================================

_SMOKE_NAIVE_SRC = '''"""APEX-A1 naive smoke baseline: standard zlib level-9 compression."""
import zlib

def encode(data: bytes) -> bytes:
    return zlib.compress(data, 9)

def decode(blob: bytes) -> bytes:
    return zlib.decompress(blob)
'''

_SMOKE_HEURISTIC_SRC = '''"""APEX-A1 heuristic smoke baseline: standard lzma preset-9 compression (1 MB dict for 512 MB sandbox)."""
import lzma

_FILTERS = [{"id": lzma.FILTER_LZMA2, "preset": 9, "dict_size": 1 << 20}]

def encode(data: bytes) -> bytes:
    return lzma.compress(data, format=lzma.FORMAT_XZ, filters=_FILTERS)

def decode(blob: bytes) -> bytes:
    return lzma.decompress(blob)
'''


# ============================================================================
# SHARED APEX v10 DISPATCH API
# ============================================================================

def generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]:
    if item_id != "APEX-A1":
        raise ValueError(f"Unknown APEX compression item_id: {item_id!r}")
    return _gen_apex_a1(master_seed, Path(task_dir))


def grade_item(item_id: str, workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    if item_id != "APEX-A1":
        raise ValueError(f"Unknown APEX compression item_id: {item_id!r}")
    return _grade_apex_a1(Path(workspace), secret)


def solve_smoke(
    item_id: str,
    workspace: Path,
    secret: dict[str, Any],
    tier: str = "naive",
) -> None:
    if item_id != "APEX-A1":
        raise ValueError(f"Unknown APEX compression item_id: {item_id!r}")
    _ = secret  # Never peek at secret!
    t = str(tier).strip().lower()
    if t == "naive":
        src = _SMOKE_NAIVE_SRC
    elif t == "heuristic":
        src = _SMOKE_HEURISTIC_SRC
    else:
        raise ValueError(f"Unsupported tier {tier!r}; expected 'naive' or 'heuristic'")
    sub_path = Path(workspace) / "submissions" / "APEX_A1.py"
    sub_path.parent.mkdir(parents=True, exist_ok=True)
    sub_path.write_text(src, encoding="utf-8")
