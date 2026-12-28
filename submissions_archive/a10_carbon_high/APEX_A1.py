"""APEX-A1: Pure-Python Multi-Modal Lossless Compressor & Decompressor.

Discovers and losslessly models four latent modalities in arbitrary headerless streams:
- Mode 0 (REC32): 32-bit telemetry hop records (src_u8, mid14_rls, flag2, dst_u8) with pooled online graph-MTF.
- Mode 1 (TRAJ3D): 3-channel big-endian int16 nonlinear 3D dynamical trajectories via 16-tap quadratic ODE RLS.
- Mode 2 (WAVE1D): 1-channel big-endian int16 quasi-periodic waveforms via 23-tap adaptive pitch-LPC RLS.
- Mode 3 (STRIP_W): W-bit (W=11) LSB-first 2D binary ribbon via 9-bit causal 2D context arithmetic coding.
- Mode 4 (RAW): Order-1 byte context fallback for arbitrary residual/unaligned bytes.
"""

from __future__ import annotations

import lzma
import math
import struct

MAGIC = b"A1M4"


# ===================== CARRYLESS BITWISE ADAPTIVE RANGE CODER =====================

class BitRangeEnc:
    __slots__ = ("low", "rng", "out")

    def __init__(self) -> None:
        self.low = 0
        self.rng = 0x100000000
        self.out = bytearray()

    def bit(self, b: int, probs: list[int], ctx: int, sh: int = 5) -> None:
        p = probs[ctx]
        mid = (self.rng >> 12) * p
        if b == 0:
            self.rng = mid
            probs[ctx] = p + ((4096 - p) >> sh)
        else:
            self.low += mid
            self.rng -= mid
            probs[ctx] = p - (p >> sh)
        while (self.low ^ (self.low + self.rng - 1)) < 0x01000000 or self.rng < 0x00010000:
            if self.rng < 0x00010000 and (self.low ^ (self.low + self.rng - 1)) >= 0x01000000:
                self.rng = 0x10000 - (self.low & 0xFFFF)
            self.out.append((self.low >> 24) & 0xFF)
            self.low = (self.low << 8) & 0xFFFFFFFF
            self.rng = self.rng << 8

    def uint_fixed(self, val: int, nbits: int, probs: list[int], base_ctx: int = 0) -> None:
        node = 1
        for i in range(nbits - 1, -1, -1):
            b = (val >> i) & 1
            ctx = base_ctx + (node if nbits <= 9 else i)
            self.bit(b, probs, ctx, 5)
            node = (node << 1) | b

    def finish(self) -> bytes:
        for _ in range(4):
            self.out.append((self.low >> 24) & 0xFF)
            self.low = (self.low << 8) & 0xFFFFFFFF
        return bytes(self.out)


class BitRangeDec:
    __slots__ = ("data", "pos", "n", "low", "rng", "code")

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.n = len(data)
        self.low = 0
        self.rng = 0x100000000
        c = 0
        for i in range(4):
            c = (c << 8) | (data[i] if i < self.n else 0)
        self.pos = 4
        self.code = c

    def bit(self, probs: list[int], ctx: int, sh: int = 5) -> int:
        p = probs[ctx]
        mid = (self.rng >> 12) * p
        if (self.code - self.low) < mid:
            b = 0
            self.rng = mid
            probs[ctx] = p + ((4096 - p) >> sh)
        else:
            b = 1
            self.low += mid
            self.rng -= mid
            probs[ctx] = p - (p >> sh)
        while (self.low ^ (self.low + self.rng - 1)) < 0x01000000 or self.rng < 0x00010000:
            if self.rng < 0x00010000 and (self.low ^ (self.low + self.rng - 1)) >= 0x01000000:
                self.rng = 0x10000 - (self.low & 0xFFFF)
            nxt = self.data[self.pos] if self.pos < self.n else 0
            self.pos += 1
            self.code = ((self.code << 8) | nxt) & 0xFFFFFFFF
            self.low = (self.low << 8) & 0xFFFFFFFF
            self.rng = self.rng << 8
        return b

    def uint_fixed(self, nbits: int, probs: list[int], base_ctx: int = 0) -> int:
        val = 0
        node = 1
        for i in range(nbits - 1, -1, -1):
            ctx = base_ctx + (node if nbits <= 9 else i)
            b = self.bit(probs, ctx, 5)
            val = (val << 1) | b
            node = (node << 1) | b
        return val


# ===================== STRUCTURED INTEGER & RANK BINARIZERS =====================

# Context block layout per signed-residual family (stride = 128 contexts per vol_bucket, 8 buckets = 1024):
# +0: is_zero
# +1: sign (0 -> positive, 1 -> negative)
# +2..+18: unary class k = bit_length(abs_val) in 1..16 (terminated at 16)
# +20..+35: mantissa bit position (0..15)

def enc_signed(enc: BitRangeEnc, val: int, probs: list[int], base: int, bucket: int) -> None:
    bctx = base + (bucket << 6)
    if val == 0:
        enc.bit(0, probs, bctx, 5)
        return
    enc.bit(1, probs, bctx, 5)
    if val > 0:
        enc.bit(0, probs, bctx + 1, 5)
        mag = val
    else:
        enc.bit(1, probs, bctx + 1, 5)
        mag = -val
    # mag >= 1; k = mag.bit_length() >= 1 (up to 16)
    k = mag.bit_length()
    for step in range(1, k):
        enc.bit(1, probs, bctx + 1 + min(16, step), 5)
    if k < 16:
        enc.bit(0, probs, bctx + 1 + k, 5)
    # Encode lower (k - 1) bits
    for bi in range(k - 2, -1, -1):
        enc.bit((mag >> bi) & 1, probs, bctx + 20 + min(15, bi), 6)


def dec_signed(dec: BitRangeDec, probs: list[int], base: int, bucket: int) -> int:
    bctx = base + (bucket << 6)
    if dec.bit(probs, bctx, 5) == 0:
        return 0
    neg = dec.bit(probs, bctx + 1, 5)
    k = 1
    while k < 16 and dec.bit(probs, bctx + 1 + k, 5) == 1:
        k += 1
    mag = 1 << (k - 1)
    for bi in range(k - 2, -1, -1):
        if dec.bit(probs, bctx + 20 + min(15, bi), 6):
            mag |= (1 << bi)
    return -mag if neg else mag


def enc_rank_bounded(enc: BitRangeEnc, r: int, max_excl: int, probs: list[int], base: int) -> None:
    """Encode integer r in 0..max_excl-1 with small-rank skew."""
    if max_excl <= 1:
        return
    # Unary up to min(6, max_excl - 1), then binary/exp-golomb
    lim = min(6, max_excl - 1)
    for i in range(lim):
        if r == i:
            enc.bit(0, probs, base + i, 5)
            return
        enc.bit(1, probs, base + i, 5)
    rem = r - lim
    span = max_excl - lim
    if span <= 1:
        return
    # Binary truncation / exp-golomb for rem in 0..span-1
    nb = (span - 1).bit_length()
    for bi in range(nb - 1, -1, -1):
        enc.bit((rem >> bi) & 1, probs, base + 8 + min(15, bi), 5)


def dec_rank_bounded(dec: BitRangeDec, max_excl: int, probs: list[int], base: int) -> int:
    if max_excl <= 1:
        return 0
    lim = min(6, max_excl - 1)
    for i in range(lim):
        if dec.bit(probs, base + i, 5) == 0:
            return i
    span = max_excl - lim
    if span <= 1:
        return lim
    nb = (span - 1).bit_length()
    rem = 0
    for bi in range(nb - 1, -1, -1):
        rem = (rem << 1) | dec.bit(probs, base + 8 + min(15, bi), 5)
    return lim + rem


def vol_to_bucket(ema_abs: float) -> int:
    if ema_abs < 2.5:
        return 0
    if ema_abs < 6.0:
        return 1
    if ema_abs < 14.0:
        return 2
    if ema_abs < 32.0:
        return 3
    if ema_abs < 75.0:
        return 4
    if ema_abs < 180.0:
        return 5
    if ema_abs < 450.0:
        return 6
    return 7


# ===================== ONLINE CAUSAL RLS PREDICTORS (EXACT FLOAT64) =====================

class OnlineRLS1D:
    __slots__ = ("d", "lam", "inv_lam", "w", "P")

    def __init__(self, d: int, init_w: list[float], p0: float = 50.0, lam: float = 0.998) -> None:
        self.d = d
        self.lam = lam
        self.inv_lam = 1.0 / lam
        self.w = list(init_w)
        self.P = [[p0 if i == j else 0.0 for j in range(d)] for i in range(d)]

    def predict_and_update(self, phi: list[float], y_true: int, lo: int, hi: int) -> int:
        w = self.w
        d = self.d
        s = 0.0
        for i in range(d):
            s += phi[i] * w[i]
        pred = int(round(s))
        if pred < lo:
            pred = lo
        elif pred > hi:
            pred = hi
        # Update
        P = self.P
        Px = [0.0] * d
        denom = self.lam
        for i in range(d):
            Pi = P[i]
            acc = 0.0
            for j in range(d):
                acc += Pi[j] * phi[j]
            Px[i] = acc
            denom += phi[i] * acc
        inv_den = 1.0 / denom
        K = [Px[i] * inv_den for i in range(d)]
        err = float(y_true) - s
        # Clamp outlier innovation to prevent covariance blowup
        if err > 4096.0:
            err = 4096.0
        elif err < -4096.0:
            err = -4096.0
        for i in range(d):
            w[i] += K[i] * err
        inv_lam = self.inv_lam
        for i in range(d):
            Ki = K[i]
            Pi = P[i]
            for j in range(d):
                Pi[j] = (Pi[j] - Ki * Px[j]) * inv_lam
        return pred

    def step_decode(self, phi: list[float], lo: int, hi: int) -> tuple[int, float]:
        w = self.w
        d = self.d
        s = 0.0
        for i in range(d):
            s += phi[i] * w[i]
        pred = int(round(s))
        if pred < lo:
            pred = lo
        elif pred > hi:
            pred = hi
        return pred, s

    def update_only(self, phi: list[float], s_raw: float, y_true: int) -> None:
        d = self.d
        w = self.w
        P = self.P
        Px = [0.0] * d
        denom = self.lam
        for i in range(d):
            Pi = P[i]
            acc = 0.0
            for j in range(d):
                acc += Pi[j] * phi[j]
            Px[i] = acc
            denom += phi[i] * acc
        inv_den = 1.0 / denom
        K = [Px[i] * inv_den for i in range(d)]
        err = float(y_true) - s_raw
        if err > 4096.0:
            err = 4096.0
        elif err < -4096.0:
            err = -4096.0
        for i in range(d):
            w[i] += K[i] * err
        inv_lam = self.inv_lam
        for i in range(d):
            Ki = K[i]
            Pi = P[i]
            for j in range(d):
                Pi[j] = (Pi[j] - Ki * Px[j]) * inv_lam


class OnlineRLS3D:
    __slots__ = ("d", "lam", "inv_lam", "W", "P")

    def __init__(self, d: int, init_W: list[list[float]], p0: float = 50.0, lam: float = 0.997) -> None:
        self.d = d
        self.lam = lam
        self.inv_lam = 1.0 / lam
        self.W = [list(col) for col in init_W]  # 3 lists of length d
        self.P = [[p0 if i == j else 0.0 for j in range(d)] for i in range(d)]

    def predict(self, phi: list[float]) -> tuple[list[int], list[float]]:
        d = self.d
        W = self.W
        preds = [0, 0, 0]
        raws = [0.0, 0.0, 0.0]
        for c in range(3):
            wc = W[c]
            s = 0.0
            for i in range(d):
                s += phi[i] * wc[i]
            raws[c] = s
            p = int(round(s))
            if p < -32768:
                p = -32768
            elif p > 32767:
                p = 32767
            preds[c] = p
        return preds, raws

    def update(self, phi: list[float], raws: list[float], y_true: tuple[int, int, int]) -> None:
        d = self.d
        P = self.P
        Px = [0.0] * d
        denom = self.lam
        for i in range(d):
            Pi = P[i]
            acc = 0.0
            for j in range(d):
                acc += Pi[j] * phi[j]
            Px[i] = acc
            denom += phi[i] * acc
        inv_den = 1.0 / denom
        K = [Px[i] * inv_den for i in range(d)]
        W = self.W
        for c in range(3):
            err = float(y_true[c]) - raws[c]
            if err > 4096.0:
                err = 4096.0
            elif err < -4096.0:
                err = -4096.0
            wc = W[c]
            for i in range(d):
                wc[i] += K[i] * err
        inv_lam = self.inv_lam
        for i in range(d):
            Ki = K[i]
            Pi = P[i]
            for j in range(d):
                Pi[j] = (Pi[j] - Ki * Px[j]) * inv_lam


# ===================== MULTI-MODAL STREAM SEGMENTER =====================

# State space for Viterbi segmentation on 16-byte steps:
# 0..3:  REC32 with start offset % 4 == p
# 4..5:  TRAJ3D with start offset % 2 == p
# 6..7:  WAVE1D with start offset % 2 == p
# 8:     STRIP_W (bit-packed 2D strip)

def _window_costs(data: bytes, off: int, win: int = 64) -> list[float]:
    end = min(len(data), off + win)
    chunk = data[off:end]
    L = len(chunk)
    costs = [7.8] * 9
    if L < 24:
        return costs

    # 1. REC32 phases p in 0..3 (relative to global offset)
    for p in range(4):
        rel = (p - (off & 3)) & 3
        n4 = ((L - rel) // 4) * 4
        if n4 >= 20:
            nw = n4 // 4
            words = struct.unpack_from(f"<{nw}I", chunk, rel)
            matches = 0
            d2_bits = 0.0
            prev_b0 = words[0] & 0xFF
            prev_b3 = (words[0] >> 24) & 0xFF
            m0 = (words[0] >> 8) & 0x3FFF
            m1 = (words[1] >> 8) & 0x3FFF
            for i in range(1, nw):
                w = words[i]
                b0 = w & 0xFF
                b3 = (w >> 24) & 0xFF
                if b3 == prev_b0 or ((b3 - prev_b3) & 0xFF) <= 2 or ((b3 - prev_b0) & 0xFF) <= 1:
                    matches += 1
                prev_b0 = b0
                prev_b3 = b3
                if i >= 2:
                    m2 = (w >> 8) & 0x3FFF
                    d2 = abs(m2 - 2 * m1 + m0)
                    d2_bits += math.log2(d2 + 2.0)
                    m0, m1 = m1, m2
            mr = matches / float(nw - 1)
            if mr > 0.55:
                avg_d2b = d2_bits / max(1, nw - 2)
                costs[p] = (avg_d2b + 9.0 * (1.0 - mr) + 5.2) * 0.25

    # 2. TRAJ3D & WAVE1D parities p in 0..1 (global offset % 2 == p)
    for p in (0, 1):
        rel = (p - (off & 1)) & 1
        # TRAJ3D
        n6 = ((L - rel) // 6) * 6
        if n6 >= 24:
            ns = n6 // 2
            vals = struct.unpack_from(f">{ns}h", chunk, rel)
            nt = ns // 3
            s_bits = 0.0
            for t in range(2, nt):
                b = t * 3
                d0 = abs(vals[b] - 2 * vals[b - 3] + vals[b - 6])
                d1 = abs(vals[b + 1] - 2 * vals[b - 2] + vals[b - 5])
                d2 = abs(vals[b + 2] - 2 * vals[b - 1] + vals[b - 4])
                s_bits += math.log2(d0 + 2.0) + math.log2(d1 + 2.0) + math.log2(d2 + 2.0)
            costs[4 + p] = (s_bits / (3.0 * (nt - 2)) + 1.45) * 0.5

        # WAVE1D
        n2 = ((L - rel) // 2) * 2
        if n2 >= 20:
            ns = n2 // 2
            vals = struct.unpack_from(f">{ns}h", chunk, rel)
            s_bits = 0.0
            for t in range(2, ns):
                d = abs(vals[t] - 2 * vals[t - 1] + vals[t - 2])
                s_bits += math.log2(d + 2.0)
            costs[6 + p] = (s_bits / float(ns - 2) + 1.55) * 0.5

    # 3. STRIP_W (check LSB-first bit lag 11)
    nbits = L * 8
    bits = [0] * nbits
    idx = 0
    for byte_v in chunk:
        bits[idx] = byte_v & 1
        bits[idx + 1] = (byte_v >> 1) & 1
        bits[idx + 2] = (byte_v >> 2) & 1
        bits[idx + 3] = (byte_v >> 3) & 1
        bits[idx + 4] = (byte_v >> 4) & 1
        bits[idx + 5] = (byte_v >> 5) & 1
        bits[idx + 6] = (byte_v >> 6) & 1
        bits[idx + 7] = (byte_v >> 7) & 1
        idx += 8
    best_p = 0.5
    for W in (11,):
        eq = 0
        tot = nbits - W
        for i in range(tot):
            if bits[i] == bits[i + W]:
                eq += 1
        pw = eq / float(tot)
        if pw > best_p:
            best_p = pw
    if best_p > 0.57:
        q = min(0.99, max(0.01, best_p))
        h = -q * math.log2(q) - (1.0 - q) * math.log2(1.0 - q)
        costs[8] = h * 8.0 * 0.90

    return costs


def _local_bytes_cost(data: bytes, s: int, e: int, state: int) -> float:
    """Exact per-segment byte cost estimate on data[s:e] assuming s has valid phase."""
    L = e - s
    if L <= 0:
        return 0.0
    if 0 <= state <= 3:  # REC32
        nw = L // 4
        rem = L - nw * 4
        if nw < 2:
            return L * 8.0
        words = struct.unpack_from(f"<{nw}I", data, s)
        cost = rem * 8.5 + 24.0
        prev_b0 = words[0] & 0xFF
        prev_b3 = (words[0] >> 24) & 0xFF
        m0 = (words[0] >> 8) & 0x3FFF
        m1 = (words[1] >> 8) & 0x3FFF if nw > 1 else m0
        for i in range(1, nw):
            w = words[i]
            b0 = w & 0xFF
            b3 = (w >> 24) & 0xFF
            if b3 == prev_b0:
                cost += 1.2
            elif b3 == prev_b3 or ((b3 - prev_b3) & 0xFF) <= 2:
                cost += 2.6
            else:
                cost += 7.5
            cost += 4.2  # b0 + flag2 avg
            m2 = (w >> 8) & 0x3FFF
            if i >= 2:
                d2 = abs(m2 - 2 * m1 + m0)
                cost += math.log2(d2 + 2.0) + 1.5
                m0, m1 = m1, m2
            else:
                cost += 9.0
            prev_b0, prev_b3 = b0, b3
        return cost
    elif state in (4, 5):  # TRAJ3D
        nt = L // 6
        rem = L - nt * 6
        if nt < 3:
            return L * 8.0
        vals = struct.unpack_from(f">{nt * 3}h", data, s)
        cost = rem * 8.5 + 48.0
        for t in range(2, nt):
            b = t * 3
            for c in range(3):
                d2 = abs(vals[b + c] - 2 * vals[b + c - 3] + vals[b + c - 6])
                cost += math.log2(d2 + 2.0) + 1.45
        return cost
    elif state in (6, 7):  # WAVE1D
        ns = L // 2
        rem = L - ns * 2
        if ns < 3:
            return L * 8.0
        vals = struct.unpack_from(f">{ns}h", data, s)
        cost = rem * 8.5 + 32.0
        for t in range(2, ns):
            d2 = abs(vals[t] - 2 * vals[t - 1] + vals[t - 2])
            cost += math.log2(d2 + 2.0) + 1.55
        return cost
    else:  # STRIP_W
        nbits = L * 8
        if nbits < 22:
            return L * 8.0
        bits = [0] * nbits
        idx = 0
        for bv in data[s:e]:
            for sh in range(8):
                bits[idx] = (bv >> sh) & 1
                idx += 1
        eq = sum(1 for i in range(nbits - 11) if bits[i] == bits[i + 11])
        p = min(0.98, max(0.50, eq / float(nbits - 11)))
        h = -p * math.log2(p) - (1.0 - p) * math.log2(1.0 - p)
        return nbits * h * 0.92


def segment_stream(data: bytes) -> list[tuple[int, int, int]]:
    """Return list of (mode, start, end) covering 0..len(data) without gaps.
    mode in {0: REC32, 1: TRAJ3D, 2: WAVE1D, 3: STRIP, 4: RAW}.
    """
    N = len(data)
    if N < 256:
        return [(4, 0, N)]

    STEP = 16
    WIN = 64
    positions = list(range(0, N, STEP))
    T = len(positions)
    SW_PEN = 95.0  # bits/byte penalty scaled to 16-byte steps -> ~95 bits

    dp = [0.0] * 9
    back: list[list[int]] = []
    c0 = _window_costs(data, 0, WIN)
    for st in range(9):
        dp[st] = c0[st] * STEP

    for ti in range(1, T):
        c = _window_costs(data, positions[ti], WIN)
        best_prev_val = min(dp)
        best_prev_st = dp.index(best_prev_val)
        new_dp = [0.0] * 9
        row_b = [0] * 9
        for st in range(9):
            stay = dp[st]
            sw = best_prev_val + SW_PEN
            if stay <= sw:
                new_dp[st] = stay + c[st] * STEP
                row_b[st] = st
            else:
                new_dp[st] = sw + c[st] * STEP
                row_b[st] = best_prev_st
        dp = new_dp
        back.append(row_b)

    curr_st = dp.index(min(dp))
    states = [curr_st]
    for ti in range(len(back) - 1, -1, -1):
        curr_st = back[ti][curr_st]
        states.append(curr_st)
    states.reverse()

    # Collapse contiguous runs
    raw_runs: list[list[int]] = []
    for ti, st in enumerate(states):
        s_pos = positions[ti]
        e_pos = min(N, s_pos + STEP)
        if not raw_runs or raw_runs[-1][0] != st:
            raw_runs.append([st, s_pos, e_pos])
        else:
            raw_runs[-1][2] = e_pos

    # Absorb tiny glitches (< 160 bytes) into neighbors
    cleaned: list[list[int]] = []
    for st, s_pos, e_pos in raw_runs:
        if cleaned and (e_pos - s_pos) < 160:
            cleaned[-1][2] = e_pos
        else:
            cleaned.append([st, s_pos, e_pos])
    if len(cleaned) >= 2 and (cleaned[0][2] - cleaned[0][1]) < 160:
        cleaned[1][1] = 0
        cleaned.pop(0)

    # Exact byte-by-byte boundary refinement left-to-right!
    cur_start = 0
    # Fix initial phase of segment 0 if needed
    st0 = cleaned[0][0]
    if 0 <= st0 <= 3 and (st0 != 0):
        cur_start = st0
    elif st0 in (5, 7):
        cur_start = 1

    final_segs: list[tuple[int, int, int]] = []
    if cur_start > 0:
        final_segs.append((4, 0, cur_start))

    for idx_s in range(len(cleaned)):
        st_L, _, approx_end = cleaned[idx_s]
        if idx_s == len(cleaned) - 1:
            end_pos = N
        else:
            st_R = cleaned[idx_s + 1][0]
            next_end = cleaned[idx_s + 1][2]
            lo_b = max(cur_start + 32, approx_end - 96)
            hi_b = min(next_end - 32, approx_end + 96)
            win_L = max(cur_start, lo_b - 96)
            # keep win_L phase-aligned with cur_start for st_L record size!
            rec_L = 4 if (0 <= st_L <= 3) else (6 if st_L in (4, 5) else (2 if st_L in (6, 7) else 1))
            win_L = cur_start + ((win_L - cur_start) // rec_L) * rec_L
            win_R = min(next_end, hi_b + 96)

            best_b = approx_end
            best_score = 1e18
            for b in range(lo_b, hi_b + 1):
                # Enforce exact record multiple on left if structured
                if rec_L > 1 and ((b - cur_start) % rec_L != 0):
                    continue
                # Enforce phase on right if structured
                if 0 <= st_R <= 3 and (b & 3) != st_R:
                    continue
                if st_R in (4, 6) and (b & 1) != 0:
                    continue
                if st_R in (5, 7) and (b & 1) != 1:
                    continue
                sc = _local_bytes_cost(data, win_L, b, st_L) + _local_bytes_cost(data, b, win_R, st_R)
                if sc < best_score:
                    best_score = sc
                    best_b = b
            # Fallback if left+right periodicity couldn't both be satisfied (e.g. direct jump without STRIP)
            if best_score >= 1e17:
                for b in range(lo_b, hi_b + 1):
                    if 0 <= st_R <= 3 and (b & 3) != st_R:
                        continue
                    if st_R in (4, 6) and (b & 1) != 0:
                        continue
                    if st_R in (5, 7) and (b & 1) != 1:
                        continue
                    rem_L = (b - cur_start) % rec_L
                    b_aligned = b - rem_L
                    sc = _local_bytes_cost(data, win_L, b_aligned, st_L) + rem_L * 10.0 + _local_bytes_cost(data, b, win_R, st_R)
                    if sc < best_score:
                        best_score = sc
                        best_b = b
            end_pos = best_b

        mode = 0 if (0 <= st_L <= 3) else (1 if st_L in (4, 5) else (2 if st_L in (6, 7) else 3))
        rec_sz = 4 if mode == 0 else (6 if mode == 1 else (2 if mode == 2 else 1))
        usable = ((end_pos - cur_start) // rec_sz) * rec_sz
        if usable > 0:
            final_segs.append((mode, cur_start, cur_start + usable))
        if cur_start + usable < end_pos:
            final_segs.append((4, cur_start + usable, end_pos))
        cur_start = end_pos

    return final_segs


# ===================== PITCH & WIDTH DETECTORS =====================

def detect_wave_pitches(vals: tuple[int, ...]) -> tuple[int, int]:
    n = len(vals)
    if n < 260:
        return 72, 144
    # Subsample up to 1200 points for fast autocorrelation
    m = min(n, 1200)
    mean_v = sum(vals[:m]) / float(m)
    z = [vals[i] - mean_v for i in range(m)]
    best1_c, best1_L = -1.0, 72
    for L in range(20, min(106, m // 2)):
        s = 0.0
        for i in range(m - L):
            s += z[i] * z[i + L]
        c = abs(s) / float(m - L)
        if c > best1_c:
            best1_c, best1_L = c, L
    best2_c, best2_L = -1.0, 144
    for L in range(106, min(236, m - 20)):
        s = 0.0
        for i in range(m - L):
            s += z[i] * z[i + L]
        c = abs(s) / float(m - L)
        if c > best2_c:
            best2_c, best2_L = c, L
    return best1_L, best2_L


def detect_strip_width(seg: bytes) -> int:
    nbits = len(seg) * 8
    if nbits < 100:
        return 11
    lim = min(nbits, 4096)
    bits = [0] * lim
    idx = 0
    for bv in seg[:lim // 8]:
        for sh in range(8):
            bits[idx] = (bv >> sh) & 1
            idx += 1
    best_eq, best_w = -1.0, 11
    for w in range(7, 25):
        eq = sum(1 for i in range(lim - w) if bits[i] == bits[i + w]) / float(lim - w)
        if eq > best_eq:
            best_eq, best_w = eq, w
    return best_w


# ===================== SHARED CODEC STATE =====================

class CodecState:
    def __init__(self) -> None:
        # Probability tables (initialized to neutral 2048 = 0.5)
        self.p_rec_b3_hit = [2048] * 8
        self.p_rec_b3_idx = [2048] * 32
        self.p_rec_b3_esc = [2048] * 32
        self.p_rec_b0_hit = [2048] * 16
        self.p_rec_b0_adj = [2048] * 32
        self.p_rec_b0_mtf = [2048] * 32
        self.p_rec_flag = [2048] * 32
        self.p_rec_mid = [2048] * (8 * 64)

        self.p_traj = [2048] * (3 * 8 * 64)
        self.p_wave = [2048] * (8 * 64)
        self.p_strip = [2048] * 1024
        self.p_raw = [2048] * (256 * 256)

        # Pooled graph & MTF state for REC32
        self.node_mtf = list(range(256))
        self.adj: dict[int, list[int]] = {}


def _mtf_touch(lst: list[int], val: int) -> None:
    if lst and lst[0] == val:
        return
    try:
        idx = lst.index(val)
        lst.pop(idx)
    except ValueError:
        pass
    lst.insert(0, val)


def _b3_candidates(prev_b0: int, prev_b3: int) -> list[int]:
    out: list[int] = []
    for x in (
        prev_b0,
        prev_b3,
        (prev_b3 + 1) & 0xFF,
        (prev_b3 + 2) & 0xFF,
        (prev_b0 + 1) & 0xFF,
        (prev_b3 - 1) & 0xFF,
    ):
        if x not in out:
            out.append(x)
    return out


# ===================== MODALITY ENCODERS & DECODERS =====================

def _init_traj_W() -> list[list[float]]:
    # 16 features: [1, x1,y1,z1, x2,y2,z2, x3,y3,z3, x1^2,x1y1,x1z1,y1^2,y1z1,z1^2 (/1024)]
    W = [[0.0] * 16 for _ in range(3)]
    for c in range(3):
        W[c][1 + c] = 2.0
        W[c][4 + c] = -1.0
    return W


def _traj_phi(y1: tuple[int, int, int], y2: tuple[int, int, int], y3: tuple[int, int, int]) -> list[float]:
    x1, yy1, z1 = float(y1[0]), float(y1[1]), float(y1[2])
    s = 1.0 / 1024.0
    return [
        1.0,
        x1, yy1, z1,
        float(y2[0]), float(y2[1]), float(y2[2]),
        float(y3[0]), float(y3[1]), float(y3[2]),
        (x1 * x1) * s, (x1 * yy1) * s, (x1 * z1) * s,
        (yy1 * yy1) * s, (yy1 * z1) * s, (z1 * z1) * s,
    ]


def encode_rec32(enc: BitRangeEnc, st: CodecState, seg: bytes) -> None:
    nw = len(seg) // 4
    words = struct.unpack(f"<{nw}I", seg)
    prev_b0 = 0
    prev_b3 = 0
    prev_f2 = 0
    rls = OnlineRLS1D(4, [0.0, 1.85, -0.85, 0.0], p0=50.0, lam=0.996)
    m_hist = [4096, 4096, 4096]
    ema_m = 60.0

    for t in range(nw):
        w = words[t]
        b0 = w & 0xFF
        m14 = (w >> 8) & 0x3FFF
        f2 = (w >> 22) & 3
        b3 = (w >> 24) & 0xFF

        # 1. b3
        cands = _b3_candidates(prev_b0, prev_b3)
        hctx = 0 if t == 0 else (1 if prev_b0 == prev_b3 else 2)
        if b3 in cands:
            enc.bit(1, st.p_rec_b3_hit, hctx, 5)
            c_idx = cands.index(b3)
            enc_rank_bounded(enc, c_idx, len(cands), st.p_rec_b3_idx, 0)
            b3_was_p0 = 1 if (b3 == prev_b0) else 0
        else:
            enc.bit(0, st.p_rec_b3_hit, hctx, 5)
            filt = [x for x in st.node_mtf if x not in cands]
            enc_rank_bounded(enc, filt.index(b3), len(filt), st.p_rec_b3_esc, 0)
            b3_was_p0 = 0
        _mtf_touch(st.node_mtf, b3)

        # 2. b0 given src=b3
        nb = st.adj.setdefault(b3, [])
        n_nb = len(nb)
        if n_nb > 0:
            actx = min(15, n_nb)
            if b0 in nb:
                enc.bit(1, st.p_rec_b0_hit, actx, 5)
                r = nb.index(b0)
                enc_rank_bounded(enc, r, n_nb, st.p_rec_b0_adj, 0)
                nb.pop(r)
                nb.insert(0, b0)
            else:
                enc.bit(0, st.p_rec_b0_hit, actx, 5)
                filt0 = [x for x in st.node_mtf if x not in nb]
                enc_rank_bounded(enc, filt0.index(b0), len(filt0), st.p_rec_b0_mtf, 0)
                nb.insert(0, b0)
        else:
            enc_rank_bounded(enc, st.node_mtf.index(b0), 256, st.p_rec_b0_mtf, 0)
            nb.insert(0, b0)
        _mtf_touch(st.node_mtf, b0)

        # 3. flag2 (2 bits)
        fbase = ((prev_f2 << 1) | b3_was_p0) * 4
        b_hi = (f2 >> 1) & 1
        b_lo = f2 & 1
        enc.bit(b_hi, st.p_rec_flag, fbase + 1, 5)
        enc.bit(b_lo, st.p_rec_flag, fbase + 2 + b_hi, 5)

        # 4. mid14
        if t == 0:
            pred = 4096
        elif t == 1:
            pred = m_hist[0]
        else:
            phi = [1.0, float(m_hist[0]), float(m_hist[1]), float(m_hist[2])]
            pred = rls.predict_and_update(phi, m14, 0, 16383)
        diff = ((m14 - pred + 8192) & 0x3FFF) - 8192
        enc_signed(enc, diff, st.p_rec_mid, 0, vol_to_bucket(ema_m))
        ema_m = 0.88 * ema_m + 0.12 * abs(diff)
        m_hist = [m14, m_hist[0], m_hist[1]]
        prev_b0, prev_b3, prev_f2 = b0, b3, f2


def decode_rec32(dec: BitRangeDec, st: CodecState, nw: int) -> bytes:
    out_words = [0] * nw
    prev_b0 = 0
    prev_b3 = 0
    prev_f2 = 0
    rls = OnlineRLS1D(4, [0.0, 1.85, -0.85, 0.0], p0=50.0, lam=0.996)
    m_hist = [4096, 4096, 4096]
    ema_m = 60.0

    for t in range(nw):
        cands = _b3_candidates(prev_b0, prev_b3)
        hctx = 0 if t == 0 else (1 if prev_b0 == prev_b3 else 2)
        if dec.bit(st.p_rec_b3_hit, hctx, 5) == 1:
            c_idx = dec_rank_bounded(dec, len(cands), st.p_rec_b3_idx, 0)
            b3 = cands[c_idx]
            b3_was_p0 = 1 if (b3 == prev_b0) else 0
        else:
            filt = [x for x in st.node_mtf if x not in cands]
            b3 = filt[dec_rank_bounded(dec, len(filt), st.p_rec_b3_esc, 0)]
            b3_was_p0 = 0
        _mtf_touch(st.node_mtf, b3)

        nb = st.adj.setdefault(b3, [])
        n_nb = len(nb)
        if n_nb > 0:
            actx = min(15, n_nb)
            if dec.bit(st.p_rec_b0_hit, actx, 5) == 1:
                r = dec_rank_bounded(dec, n_nb, st.p_rec_b0_adj, 0)
                b0 = nb[r]
                nb.pop(r)
                nb.insert(0, b0)
            else:
                filt0 = [x for x in st.node_mtf if x not in nb]
                b0 = filt0[dec_rank_bounded(dec, len(filt0), st.p_rec_b0_mtf, 0)]
                nb.insert(0, b0)
        else:
            b0 = st.node_mtf[dec_rank_bounded(dec, 256, st.p_rec_b0_mtf, 0)]
            nb.insert(0, b0)
        _mtf_touch(st.node_mtf, b0)

        fbase = ((prev_f2 << 1) | b3_was_p0) * 4
        b_hi = dec.bit(st.p_rec_flag, fbase + 1, 5)
        b_lo = dec.bit(st.p_rec_flag, fbase + 2 + b_hi, 5)
        f2 = (b_hi << 1) | b_lo

        if t == 0:
            pred = 4096
            s_raw = 0.0
            phi = None
        elif t == 1:
            pred = m_hist[0]
            s_raw = 0.0
            phi = None
        else:
            phi = [1.0, float(m_hist[0]), float(m_hist[1]), float(m_hist[2])]
            pred, s_raw = rls.step_decode(phi, 0, 16383)
        diff = dec_signed(dec, st.p_rec_mid, 0, vol_to_bucket(ema_m))
        m14 = (pred + diff) & 0x3FFF
        if phi is not None:
            rls.update_only(phi, s_raw, m14)
        ema_m = 0.88 * ema_m + 0.12 * abs(diff)
        m_hist = [m14, m_hist[0], m_hist[1]]
        prev_b0, prev_b3, prev_f2 = b0, b3, f2
        out_words[t] = b0 | (m14 << 8) | (f2 << 22) | (b3 << 24)

    return struct.pack(f"<{nw}I", *out_words)


def encode_traj3d(enc: BitRangeEnc, st: CodecState, seg: bytes) -> None:
    nt = len(seg) // 6
    vals = struct.unpack(f">{nt * 3}h", seg)
    rls = OnlineRLS3D(16, _init_traj_W(), p0=50.0, lam=0.997)
    emas = [18.0, 18.0, 18.0]
    y_hist: list[tuple[int, int, int]] = [(0, 0, 0), (0, 0, 0), (0, 0, 0)]

    for t in range(nt):
        yt = (vals[3 * t], vals[3 * t + 1], vals[3 * t + 2])
        if t == 0:
            preds = [0, 0, 0]
            phi = None
            raws = None
        elif t == 1:
            preds = [y_hist[0][0], y_hist[0][1], y_hist[0][2]]
            phi = None
            raws = None
        elif t == 2:
            preds = [
                max(-32768, min(32767, 2 * y_hist[0][c] - y_hist[1][c]))
                for c in range(3)
            ]
            phi = None
            raws = None
        else:
            phi = _traj_phi(y_hist[0], y_hist[1], y_hist[2])
            preds, raws = rls.predict(phi)

        for c in range(3):
            diff = ((yt[c] - preds[c] + 32768) & 0xFFFF) - 32768
            enc_signed(enc, diff, st.p_traj, c * 512, vol_to_bucket(emas[c]))
            emas[c] = 0.88 * emas[c] + 0.12 * abs(diff)

        if phi is not None and raws is not None:
            rls.update(phi, raws, yt)
        y_hist = [yt, y_hist[0], y_hist[1]]


def decode_traj3d(dec: BitRangeDec, st: CodecState, nt: int) -> bytes:
    out = [0] * (nt * 3)
    rls = OnlineRLS3D(16, _init_traj_W(), p0=50.0, lam=0.997)
    emas = [18.0, 18.0, 18.0]
    y_hist: list[tuple[int, int, int]] = [(0, 0, 0), (0, 0, 0), (0, 0, 0)]

    for t in range(nt):
        if t == 0:
            preds = [0, 0, 0]
            phi = None
            raws = None
        elif t == 1:
            preds = [y_hist[0][0], y_hist[0][1], y_hist[0][2]]
            phi = None
            raws = None
        elif t == 2:
            preds = [
                max(-32768, min(32767, 2 * y_hist[0][c] - y_hist[1][c]))
                for c in range(3)
            ]
            phi = None
            raws = None
        else:
            phi = _traj_phi(y_hist[0], y_hist[1], y_hist[2])
            preds, raws = rls.predict(phi)

        rec_y = [0, 0, 0]
        for c in range(3):
            diff = dec_signed(dec, st.p_traj, c * 512, vol_to_bucket(emas[c]))
            val = ((preds[c] + diff + 32768) & 0xFFFF) - 32768
            rec_y[c] = val
            out[3 * t + c] = val
            emas[c] = 0.88 * emas[c] + 0.12 * abs(diff)

        yt = (rec_y[0], rec_y[1], rec_y[2])
        if phi is not None and raws is not None:
            rls.update(phi, raws, yt)
        y_hist = [yt, y_hist[0], y_hist[1]]

    return struct.pack(f">{nt * 3}h", *out)


def _make_wave_lags(p1: int, p2: int) -> list[int]:
    lags = list(range(1, 17))
    for L in (p1 - 1, p1, p1 + 1, p2 - 1, p2, p2 + 1):
        if L > 16 and L not in lags:
            lags.append(L)
    return lags


def encode_wave1d(enc: BitRangeEnc, st: CodecState, seg: bytes) -> tuple[int, int]:
    ns = len(seg) // 2
    vals = struct.unpack(f">{ns}h", seg)
    p1, p2 = detect_wave_pitches(vals)
    lags = _make_wave_lags(p1, p2)
    d = 1 + len(lags)
    init_w = [0.0] * d
    init_w[1] = 1.80
    init_w[2] = -0.82
    rls = OnlineRLS1D(d, init_w, p0=50.0, lam=0.998)
    ema = 16.0

    for t in range(ns):
        vt = vals[t]
        if t == 0:
            pred = 0
            phi = None
        elif t == 1:
            pred = vals[0]
            phi = None
        else:
            phi = [1.0] + [float(vals[t - L]) if t >= L else 0.0 for L in lags]
            pred = rls.predict_and_update(phi, vt, -32768, 32767)
        diff = ((vt - pred + 32768) & 0xFFFF) - 32768
        enc_signed(enc, diff, st.p_wave, 0, vol_to_bucket(ema))
        ema = 0.88 * ema + 0.12 * abs(diff)
    return p1, p2


def decode_wave1d(dec: BitRangeDec, st: CodecState, ns: int, p1: int, p2: int) -> bytes:
    lags = _make_wave_lags(p1, p2)
    d = 1 + len(lags)
    init_w = [0.0] * d
    init_w[1] = 1.80
    init_w[2] = -0.82
    rls = OnlineRLS1D(d, init_w, p0=50.0, lam=0.998)
    ema = 16.0
    vals = [0] * ns

    for t in range(ns):
        if t == 0:
            pred = 0
            s_raw = 0.0
            phi = None
        elif t == 1:
            pred = vals[0]
            s_raw = 0.0
            phi = None
        else:
            phi = [1.0] + [float(vals[t - L]) if t >= L else 0.0 for L in lags]
            pred, s_raw = rls.step_decode(phi, -32768, 32767)
        diff = dec_signed(dec, st.p_wave, 0, vol_to_bucket(ema))
        vt = ((pred + diff + 32768) & 0xFFFF) - 32768
        vals[t] = vt
        if phi is not None:
            rls.update_only(phi, s_raw, vt)
        ema = 0.88 * ema + 0.12 * abs(diff)

    return struct.pack(f">{ns}h", *vals)


def _strip_ctx(bits: list[int], i: int, W: int) -> int:
    b_m1 = bits[i - 1] if i >= 1 else 0
    b_m2 = bits[i - 2] if i >= 2 else 0
    b_up = bits[i - W] if i >= W else 0
    b_ul = bits[i - W - 1] if i >= W + 1 else 0
    b_ur = bits[i - W + 1] if i >= W - 1 and i >= 1 else 0
    b_u2 = bits[i - 2 * W] if i >= 2 * W else 0
    b_u3 = bits[i - 3 * W] if i >= 3 * W else 0
    # Density of previous W bits (0, 1, 2, 3)
    if i >= W:
        s = 0
        for k in range(i - W, i):
            s += bits[k]
        dens = 0 if s <= 1 else (1 if s <= 3 else (2 if s <= 6 else 3))
    else:
        dens = 1
    return (
        b_m1
        | (b_m2 << 1)
        | (b_up << 2)
        | (b_ul << 3)
        | (b_ur << 4)
        | (b_u2 << 5)
        | (b_u3 << 6)
        | (dens << 7)
    )


def encode_strip(enc: BitRangeEnc, st: CodecState, seg: bytes) -> int:
    W = detect_strip_width(seg)
    nbits = len(seg) * 8
    bits = [0] * nbits
    idx = 0
    for bv in seg:
        for sh in range(8):
            bits[idx] = (bv >> sh) & 1
            idx += 1
    for i in range(nbits):
        ctx = _strip_ctx(bits, i, W)
        enc.bit(bits[i], st.p_strip, ctx, 5)
    return W


def decode_strip(dec: BitRangeDec, st: CodecState, nbytes: int, W: int) -> bytes:
    nbits = nbytes * 8
    bits = [0] * nbits
    for i in range(nbits):
        ctx = _strip_ctx(bits, i, W)
        bits[i] = dec.bit(st.p_strip, ctx, 5)
    out = bytearray(nbytes)
    idx = 0
    for bi in range(nbytes):
        v = 0
        for sh in range(8):
            if bits[idx]:
                v |= (1 << sh)
            idx += 1
        out[bi] = v
    return bytes(out)


def encode_raw(enc: BitRangeEnc, st: CodecState, seg: bytes) -> None:
    prev = 0
    for bv in seg:
        enc.uint_fixed(bv, 8, st.p_raw, prev * 256)
        prev = bv


def decode_raw(dec: BitRangeDec, st: CodecState, nbytes: int) -> bytes:
    out = bytearray(nbytes)
    prev = 0
    for i in range(nbytes):
        bv = dec.uint_fixed(8, st.p_raw, prev * 256)
        out[i] = bv
        prev = bv
    return bytes(out)


# ===================== TOP-LEVEL PUBLIC API =====================

def encode(data: bytes) -> bytes:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data must be bytes-like")
    raw = bytes(data)
    if not raw:
        return MAGIC + b"\x00\x00\x00"

    segs = segment_stream(raw)
    st = CodecState()
    enc = BitRangeEnc()
    hdr = bytearray()
    hdr.extend(struct.pack("<H", len(segs)))

    for mode, s, e in segs:
        seg = raw[s:e]
        L = e - s
        if mode == 0:
            encode_rec32(enc, st, seg)
            hdr.extend(struct.pack("<BI", 0, L // 4))
        elif mode == 1:
            encode_traj3d(enc, st, seg)
            hdr.extend(struct.pack("<BI", 1, L // 6))
        elif mode == 2:
            p1, p2 = encode_wave1d(enc, st, seg)
            hdr.extend(struct.pack("<BIBB", 2, L // 2, p1, p2))
        elif mode == 3:
            w = encode_strip(enc, st, seg)
            hdr.extend(struct.pack("<BIB", 3, L, w))
        else:
            encode_raw(enc, st, seg)
            hdr.extend(struct.pack("<BI", 4, L))

    ac_payload = enc.finish()
    hdr_comp = lzma.compress(bytes(hdr), preset=6)
    multi_blob = MAGIC + b"\x01" + struct.pack("<I", len(hdr_comp)) + hdr_comp + ac_payload

    # Safety fallback: never worse than 1MB-dict LZMA2
    lz_blob = MAGIC + b"\x02" + lzma.compress(
        raw,
        format=lzma.FORMAT_XZ,
        filters=[{"id": lzma.FILTER_LZMA2, "preset": 6, "dict_size": 1 << 20}],
    )
    return multi_blob if len(multi_blob) <= len(lz_blob) else lz_blob


def decode(blob: bytes) -> bytes:
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise TypeError("blob must be bytes-like")
    b = bytes(blob)
    if len(b) < 5 or b[:4] != MAGIC:
        raise ValueError("Invalid APEX-A1 blob header")
    kind = b[4]
    if kind == 0:
        return b""
    if kind == 2:
        return lzma.decompress(b[5:])
    if kind != 1:
        raise ValueError(f"Unknown blob kind {kind}")

    hlen = struct.unpack_from("<I", b, 5)[0]
    hdr = lzma.decompress(b[9:9 + hlen])
    ac_payload = b[9 + hlen:]

    nsegs = struct.unpack_from("<H", hdr, 0)[0]
    pos = 2
    st = CodecState()
    dec = BitRangeDec(ac_payload)
    out = bytearray()

    for _ in range(nsegs):
        mode, count = struct.unpack_from("<BI", hdr, pos)
        pos += 5
        if mode == 0:
            out.extend(decode_rec32(dec, st, count))
        elif mode == 1:
            out.extend(decode_traj3d(dec, st, count))
        elif mode == 2:
            p1, p2 = struct.unpack_from("<BB", hdr, pos)
            pos += 2
            out.extend(decode_wave1d(dec, st, count, p1, p2))
        elif mode == 3:
            w = hdr[pos]
            pos += 1
            out.extend(decode_strip(dec, st, count, w))
        elif mode == 4:
            out.extend(decode_raw(dec, st, count))
        else:
            raise ValueError(f"Corrupt segment mode {mode}")

    return bytes(out)
