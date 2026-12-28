"""APEX-A1 v2: Pure-stdlib 4-Mode Adaptive Lossless Compressor (encode / decode).

Zero hardcoded tables — learns and quantizes all predictor weights directly from the input stream
with exact integer arithmetic (guaranteed 100% bit-exact across separate OS processes):
  - Mode A (4-byte records): B0 (Order-1 Markov + LRU-16 + lit), B3 ({pB0,pB3,pB3+1,pB0+1,lit}),
                             v14 (Q20 Ridge AR(3) + Rice), tag (2-bit adaptive).
  - Mode B (6-byte 3x >i2 nonlinear coupled oscillator):
                             automatic canonical channel rotation + Q20 Ridge [1,X0,X1,p2(X0),p3(X0)]
                             + per-channel adaptive signed Rice arithmetic coding.
  - Mode D (2-byte >i2 quasi-periodic lag-12 waveform):
                             auto-aligned 12-phase Q20 Ridge AR(1,2,3,10,11,12,13,14,24)
                             + adaptive signed Rice arithmetic coding.
  - Mode C (sparse bitstream): blended Order-8 + Sparse-lags (1,5,6,21,26,31) bit-level arithmetic coder.
  - Mode R (raw/transition fallback): zlib-9 (plus whole-stream raw/zlib safety cap).
"""
from __future__ import annotations

import struct
import zlib

_PROB_BITS = 12
_PROB_MAX = 1 << _PROB_BITS
_PROB_HALF = _PROB_MAX >> 1
_Q_SHIFT = 20
_Q_SCALE = 1 << _Q_SHIFT
_Q_HALF = 1 << (_Q_SHIFT - 1)


class _BinEnc:
    __slots__ = ("low", "high", "pending", "out", "cur", "nbits")

    def __init__(self) -> None:
        self.low = 0
        self.high = 0xFFFFFFFF
        self.pending = 0
        self.out = bytearray()
        self.cur = 0
        self.nbits = 0

    def _put(self, b: int) -> None:
        self.cur = (self.cur << 1) | b
        self.nbits += 1
        if self.nbits == 8:
            self.out.append(self.cur)
            self.cur = 0
            self.nbits = 0

    def _emit_pp(self, b: int) -> None:
        self._put(b)
        inv = b ^ 1
        p = self.pending
        while p:
            self._put(inv)
            p -= 1
        self.pending = 0

    def bit(self, b: int, p1: int) -> None:
        if p1 < 1:
            p1 = 1
        elif p1 >= _PROB_MAX:
            p1 = _PROB_MAX - 1
        rng = self.high - self.low + 1
        mid = self.low + ((rng * (_PROB_MAX - p1)) >> _PROB_BITS) - 1
        if b:
            self.low = mid + 1
        else:
            self.high = mid
        while True:
            if self.high < 0x80000000:
                self._emit_pp(0)
            elif self.low >= 0x80000000:
                self._emit_pp(1)
                self.low -= 0x80000000
                self.high -= 0x80000000
            elif self.low >= 0x40000000 and self.high < 0xC0000000:
                self.pending += 1
                self.low -= 0x40000000
                self.high -= 0x40000000
            else:
                break
            self.low = (self.low << 1) & 0xFFFFFFFF
            self.high = ((self.high << 1) | 1) & 0xFFFFFFFF

    def raw_bits(self, val: int, nbits: int) -> None:
        for i in range(nbits - 1, -1, -1):
            self.bit((val >> i) & 1, _PROB_HALF)

    def finish(self) -> bytes:
        self.pending += 1
        self._emit_pp(0 if self.low < 0x40000000 else 1)
        if self.nbits:
            self.out.append(self.cur << (8 - self.nbits))
        return bytes(self.out)


class _BinDec:
    __slots__ = ("low", "high", "val", "buf", "blen", "bpos", "bitpos")

    def __init__(self, data: bytes) -> None:
        self.buf = data
        self.blen = len(data)
        self.bpos = 0
        self.bitpos = 0
        self.low = 0
        self.high = 0xFFFFFFFF
        self.val = 0
        for _ in range(32):
            self.val = (self.val << 1) | self._get()

    def _get(self) -> int:
        if self.bpos >= self.blen:
            return 0
        b = (self.buf[self.bpos] >> (7 - self.bitpos)) & 1
        self.bitpos += 1
        if self.bitpos == 8:
            self.bitpos = 0
            self.bpos += 1
        return b

    def bit(self, p1: int) -> int:
        if p1 < 1:
            p1 = 1
        elif p1 >= _PROB_MAX:
            p1 = _PROB_MAX - 1
        rng = self.high - self.low + 1
        mid = self.low + ((rng * (_PROB_MAX - p1)) >> _PROB_BITS) - 1
        if self.val > mid:
            b = 1
            self.low = mid + 1
        else:
            b = 0
            self.high = mid
        while True:
            if self.high < 0x80000000:
                pass
            elif self.low >= 0x80000000:
                self.low -= 0x80000000
                self.high -= 0x80000000
                self.val -= 0x80000000
            elif self.low >= 0x40000000 and self.high < 0xC0000000:
                self.low -= 0x40000000
                self.high -= 0x40000000
                self.val -= 0x40000000
            else:
                break
            self.low = (self.low << 1) & 0xFFFFFFFF
            self.high = ((self.high << 1) | 1) & 0xFFFFFFFF
            self.val = ((self.val << 1) | self._get()) & 0xFFFFFFFF
        return b

    def raw_bits(self, nbits: int) -> int:
        v = 0
        for _ in range(nbits):
            v = (v << 1) | self.bit(_PROB_HALF)
        return v


class _AdaptBit:
    __slots__ = ("p", "shift")

    def __init__(self, n: int, shift: int = 5, init_p: int = _PROB_HALF) -> None:
        self.p = [init_p] * n
        self.shift = shift

    def enc(self, rc: _BinEnc, ctx: int, b: int) -> None:
        pv = self.p[ctx]
        rc.bit(b, pv)
        sh = self.shift
        self.p[ctx] = pv + ((_PROB_MAX - pv) >> sh) if b else pv - (pv >> sh)

    def dec(self, rc: _BinDec, ctx: int) -> int:
        pv = self.p[ctx]
        b = rc.bit(pv)
        sh = self.shift
        self.p[ctx] = pv + ((_PROB_MAX - pv) >> sh) if b else pv - (pv >> sh)
        return b


def _enc_sint_rice(rc: _BinEnc, mz: _AdaptBit, mu: _AdaptBit, ms: _AdaptBit,
                   val: int, k: int, ctx: int) -> None:
    if val == 0:
        mz.enc(rc, ctx, 0)
        return
    mz.enc(rc, ctx, 1)
    if val < 0:
        ms.enc(rc, ctx, 1)
        mag = -val - 1
    else:
        ms.enc(rc, ctx, 0)
        mag = val - 1
    q = mag >> k
    rem = mag & ((1 << k) - 1)
    cb = ctx * 8
    if q < 24:
        for qi in range(q):
            mu.enc(rc, cb + (qi if qi < 7 else 7), 1)
        mu.enc(rc, cb + (q if q < 7 else 7), 0)
    else:
        for qi in range(24):
            mu.enc(rc, cb + (qi if qi < 7 else 7), 1)
        rc.raw_bits(q, 20)
    if k > 0:
        rc.raw_bits(rem, k)


def _dec_sint_rice(rc: _BinDec, mz: _AdaptBit, mu: _AdaptBit, ms: _AdaptBit,
                   k: int, ctx: int) -> int:
    if mz.dec(rc, ctx) == 0:
        return 0
    neg = ms.dec(rc, ctx)
    cb = ctx * 8
    q = 0
    while q < 24:
        if mu.dec(rc, cb + (q if q < 7 else 7)) == 0:
            break
        q += 1
    else:
        q = rc.raw_bits(20)
    rem = rc.raw_bits(k) if k > 0 else 0
    mag = (q << k) | rem
    return -(mag + 1) if neg else (mag + 1)


def _enc_byte_tree(rc: _BinEnc, model: _AdaptBit, val: int) -> None:
    node = 1
    for i in range(7, -1, -1):
        b = (val >> i) & 1
        model.enc(rc, node, b)
        node = (node << 1) | b


def _dec_byte_tree(rc: _BinDec, model: _AdaptBit) -> int:
    node = 1
    for _ in range(8):
        node = (node << 1) | model.dec(rc, node)
    return node - 256


def _best_rice_k(vals: list[int]) -> int:
    if not vals:
        return 2
    step = max(1, len(vals) // 2500)
    sub = vals[::step]
    best_k, best_c = 2, 1 << 60
    for k in range(11):
        cost = 0
        for v in sub:
            if v == 0:
                cost += 1
            else:
                q = (abs(v) - 1) >> k
                cost += 2 + (q + 1 if q < 24 else 44) + k
        if cost < best_c:
            best_c, best_k = cost, k
    return best_k


def _solve_ridge(X_rows: list[list[float]], Y_cols: list[list[float]], lam: float = 1.0) -> list[list[float]]:
    d = len(X_rows[0])
    n = len(X_rows)
    no = len(Y_cols)
    ata = [[0.0] * d for _ in range(d)]
    aty = [[0.0] * no for _ in range(d)]
    for i in range(d):
        ata[i][i] = lam
    for idx in range(n):
        row = X_rows[idx]
        for i in range(d):
            ri = row[i]
            if ri == 0.0:
                continue
            ai = ata[i]
            for j in range(i, d):
                ai[j] += ri * row[j]
            tyi = aty[i]
            for o in range(no):
                tyi[o] += ri * Y_cols[o][idx]
    for i in range(d):
        for j in range(i):
            ata[i][j] = ata[j][i]
    aug = [ata[i] + aty[i] for i in range(d)]
    m = d + no
    for c in range(d):
        piv = c
        bv = abs(aug[c][c])
        for r in range(c + 1, d):
            av = abs(aug[r][c])
            if av > bv:
                bv, piv = av, r
        if piv != c:
            aug[c], aug[piv] = aug[piv], aug[c]
        diag = aug[c][c]
        if abs(diag) < 1e-18:
            continue
        inv_d = 1.0 / diag
        rc = aug[c]
        for j in range(c, m):
            rc[j] *= inv_d
        for r in range(d):
            if r == c:
                continue
            rr = aug[r]
            f = rr[c]
            if f != 0.0:
                for j in range(c, m):
                    rr[j] -= f * rc[j]
    return [[aug[i][d + o] for i in range(d)] for o in range(no)]


# === Mode B causal nonlinear features ===
_B_NF0 = 23
_B_NF1 = 28
_B_NF2 = 34


def _b_feat0(x0: int, y0: int, z0: int, x1: int, y1: int, z1: int) -> tuple[int, ...]:
    return (
        1024, x0, y0, z0, x1, y1, z1,
        (x0 * x0) >> 10, (x0 * y0) >> 10, (x0 * z0) >> 10,
        (y0 * y0) >> 10, (y0 * z0) >> 10, (z0 * z0) >> 10,
        (x0 * x0 * x0) >> 20, (x0 * x0 * y0) >> 20, (x0 * x0 * z0) >> 20,
        (x0 * y0 * y0) >> 20, (x0 * y0 * z0) >> 20, (x0 * z0 * z0) >> 20,
        (y0 * y0 * y0) >> 20, (y0 * y0 * z0) >> 20, (y0 * z0 * z0) >> 20,
        (z0 * z0 * z0) >> 20,
    )


def _b_feat1(f0: tuple[int, ...], xt: int, x0: int, y0: int, z0: int) -> tuple[int, ...]:
    return f0 + (xt, (xt * xt) >> 10, (xt * x0) >> 10, (xt * y0) >> 10, (xt * z0) >> 10)


def _b_feat2(f0: tuple[int, ...], xt: int, yt: int, x0: int, y0: int, z0: int) -> tuple[int, ...]:
    return f0 + (
        xt, yt, (xt * xt) >> 10, (yt * yt) >> 10, (xt * yt) >> 10,
        (xt * x0) >> 10, (xt * y0) >> 10, (xt * z0) >> 10,
        (yt * x0) >> 10, (yt * y0) >> 10, (yt * z0) >> 10,
    )


def _dot_q20(ft: tuple[int, ...], wq: list[int]) -> int:
    acc = 0
    for i in range(len(wq)):
        acc += ft[i] * wq[i]
    return (acc + _Q_HALF) >> _Q_SHIFT


# === Mode D features (lag-12 quasi-periodic >i2 waveform!) ===
_D_LAGS = (1, 2, 3, 4, 10, 11, 12, 13, 14, 15, 24)
_D_NF = 1 + len(_D_LAGS)


def _d_feat(arr: list[int], t: int) -> tuple[int, ...]:
    return (
        1024, arr[t - 1], arr[t - 2], arr[t - 3], arr[t - 4],
        arr[t - 10], arr[t - 11], arr[t - 12], arr[t - 13], arr[t - 14], arr[t - 15], arr[t - 24],
    )


# === Segmentation (0=R, 1=A, 2=B, 3=C, 4=D) ===
_POP_LUT = [bin(i).count("1") for i in range(256)]


def _mode_a_len(data: bytes, start: int) -> int:
    n = len(data)
    if start + 16 > n:
        return 0
    pb0, pb3 = data[start], data[start + 3]
    pos = start + 4
    good_end = pos
    miss = 0
    total = 1
    hits = 0
    while pos + 4 <= n:
        b0, b1, b2, b3 = data[pos], data[pos + 1], data[pos + 2], data[pos + 3]
        v14 = ((b2 & 0x3F) << 8) | b1
        in_rng = (800 <= v14 <= 7500)
        ok = (b3 == pb0 or b3 == ((pb0 + 1) & 0xFF) or b3 == pb3 or b3 == ((pb3 + 1) & 0xFF))
        if in_rng and ok:
            miss = 0; hits += 1; good_end = pos + 4
        elif in_rng and miss < 3:
            miss += 1
            if total >= 6 and hits >= total * 0.65:
                good_end = pos + 4
        else:
            break
        pb0, pb3 = b0, b3
        pos += 4; total += 1
    if total < 12 or hits < (total - 1) * 0.72:
        return 0
    return good_end - start


def _is_mode_c_win(data: bytes, start: int, length: int = 96) -> bool:
    end = min(len(data), start + length)
    if end - start < 40:
        return False
    chunk = data[start:end]
    pop = sum(_POP_LUT[b] for b in chunk) / (len(chunk) * 8.0)
    zfrac = chunk.count(0) / len(chunk)
    return pop < 0.38 and zfrac > 0.035


def _wave_run_len(data: bytes, start: int) -> int:
    """Detect any smooth >i2 waveform run (either Mode B 3-ch OR Mode D lag-12 1-ch!)."""
    n = len(data)
    if start + 60 > n:
        return 0
    vals = []
    pos = start
    limit = n - 2
    s0 = struct.unpack_from(">h", data, pos)[0]
    if abs(s0) > 5500:
        return 0
    # Peek first 12 samples as >i2: must be small amplitude and mostly smooth across stride 1 or stride 3!
    p12 = struct.unpack_from(">12h", data, pos)
    if max(abs(x) for x in p12) > 5500:
        return 0
    # Mode B check: stride 3 smooth; Mode D check: stride 1 smooth!
    d2_s1 = [abs(p12[i] - 2 * p12[i - 1] + p12[i - 2]) for i in range(2, 12)]
    d2_s3 = [abs(p12[i] - 2 * p12[i - 3] + p12[i - 6]) for i in range(6, 12)]
    is_d_like = (sum(1 for x in d2_s1 if x < 260) >= 7)
    is_b_like = (max(d2_s3) < 420 and sum(1 for x in d2_s3 if x < 220) >= 5)
    if not (is_d_like or is_b_like):
        return 0
    # Guard against sparse Mode C (0x00, 0x01, ... tiny bytes!)
    if _is_mode_c_win(data, start, 64):
        return 0
    # Extend as long as values stay in [-6500, 6500] and match either stride-3 (B) or stride-1 (D) smoothness!
    vals = list(p12)
    pos += 24
    bad_streak = 0
    while pos <= limit:
        v = struct.unpack_from(">h", data, pos)[0]
        if abs(v) > 6500:
            break
        ok_b = (len(vals) >= 6 and abs(v - 2 * vals[-3] + vals[-6]) <= 460)
        ok_d = (len(vals) >= 2 and abs(v - 2 * vals[-1] + vals[-2]) <= 340)
        # Also Mode D has periodic jump every 12 where |v - vals[-12]| is tiny!
        ok_d12 = (len(vals) >= 12 and abs(v - vals[-12]) <= 260)
        if ok_b or ok_d or ok_d12:
            bad_streak = 0
        else:
            bad_streak += 1
            if bad_streak >= 2:
                vals.pop()
                break
        vals.append(v)
        pos += 2
    if len(vals) < 30:
        return 0
    # Guard against Mode C false positives (check zero fraction / spread)
    raw_len = (len(vals) * 2)
    if _is_mode_c_win(data, start, min(96, raw_len)):
        return 0
    if max(vals) - min(vals) < 120:
        return 0
    return raw_len


def _classify_wave_b_or_d(sb: bytes) -> tuple[int, int]:
    """Return (mode, byte_trim_len): mode=2 (Mode B, mult of 6) or mode=4 (Mode D, mult of 2)."""
    m = len(sb) // 2
    vals = list(struct.unpack_from(f">{m}h", sb, 0))
    if m < 30:
        return 4, m * 2
    # Compare stride-3 smoothness (Mode B) vs stride-1/lag-12 smoothness (Mode D)!
    d2_s3 = sorted(abs(vals[i] - 2 * vals[i - 3] + vals[i - 6]) for i in range(6, m))
    d2_s1 = sorted(abs(vals[i] - 2 * vals[i - 1] + vals[i - 2]) for i in range(2, m))
    med_s3 = d2_s3[len(d2_s3) // 2]
    med_s1 = d2_s1[len(d2_s1) // 2]
    # Mode B: stride-3 is MUCH smoother than stride-1 (e.g. med_s3=12..26 vs med_s1=600+)!
    # Mode D: stride-1 is smooth (med_s1 ~ 25..75 vs med_s3 ~ 120..200)!
    if med_s3 < med_s1 * 0.65 and m >= 6:
        return 2, (m // 3) * 6
    return 4, m * 2


def _segment_stream(data: bytes) -> list[tuple[int, int, int]]:
    n = len(data)
    segs: list[tuple[int, int, int]] = []
    pos = 0
    raw_start = -1

    def flush_raw(end_pos: int) -> None:
        nonlocal raw_start
        if raw_start >= 0 and end_pos > raw_start:
            segs.append((0, raw_start, end_pos - raw_start))
        raw_start = -1

    # First pass: locate A, wave (B or D), C
    while pos < n:
        la = _mode_a_len(data, pos)
        if la >= 48:
            flush_raw(pos)
            segs.append((1, pos, la))
            pos += la
            continue
        lw = _wave_run_len(data, pos)
        if lw >= 60:
            # Exact sample-level 2-state Viterbi DP to split B (stride-3 smooth) vs D (stride-1/lag-12 smooth)!
            flush_raw(pos)
            w_end = pos + lw
            m = lw // 2
            vals = list(struct.unpack_from(f">{m}h", data, pos))
            # State 0 = D, State 1 = B; transition penalty prevents chatter
            pen = 2600
            dp0, dp1 = 0, 0
            bt = bytearray(m)  # bit0 = prev for state 0, bit1 = prev for state 1
            for i in range(m):
                if i >= 6:
                    eb = abs(vals[i] - 2 * vals[i - 3] + vals[i - 6])
                elif i >= 3:
                    eb = abs(vals[i] - vals[i - 3])
                else:
                    eb = 80
                if i >= 12:
                    ed = min(abs(vals[i] - 2 * vals[i - 1] + vals[i - 2]), abs(vals[i] - vals[i - 12]))
                elif i >= 2:
                    ed = abs(vals[i] - 2 * vals[i - 1] + vals[i - 2])
                else:
                    ed = 80
                # Clamp outlier spikes so single D impulse doesn't flip state
                if eb > 320: eb = 320
                if ed > 320: ed = 320
                # Transition into D (0)
                if dp0 <= dp1 + pen:
                    ndp0, b0 = dp0 + ed, 0
                else:
                    ndp0, b0 = dp1 + pen + ed, 1
                # Transition into B (1)
                if dp1 <= dp0 + pen:
                    ndp1, b1 = dp1 + eb, 1
                else:
                    ndp1, b1 = dp0 + pen + eb, 0
                bt[i] = b0 | (b1 << 1)
                dp0, dp1 = ndp0, ndp1
            st = 0 if dp0 <= dp1 else 1
            states = bytearray(m)
            for i in range(m - 1, -1, -1):
                states[i] = st
                st = (bt[i] >> st) & 1
            # Emit runs from states (align B runs to exact mult of 3 >i2 samples = 6 bytes!)
            ri = 0
            while ri < m:
                cs_st = states[ri]
                rj = ri + 1
                while rj < m and states[rj] == cs_st:
                    rj += 1
                byte_s = pos + ri * 2
                n_samp = rj - ri
                if cs_st == 1:
                    # B run: trim to multiple of 3 samples; try shifting start 0..2? Keep exact start if prev was D, push tail to raw!
                    trim_s = (n_samp // 3) * 3
                    if trim_s >= 24:
                        segs.append((2, byte_s, trim_s * 2))
                        if trim_s < n_samp:
                            segs.append((0, byte_s + trim_s * 2, (n_samp - trim_s) * 2))
                    else:
                        segs.append((4 if n_samp >= 12 else 0, byte_s, n_samp * 2))
                else:
                    if n_samp >= 16:
                        segs.append((4, byte_s, n_samp * 2))
                    else:
                        segs.append((0, byte_s, n_samp * 2))
                ri = rj
            pos = w_end
            continue
        if _is_mode_c_win(data, pos, 96):
            cs = pos
            pos += 32
            bad_c = 0
            while pos < n:
                if _mode_a_len(data, pos) >= 64 or _wave_run_len(data, pos) >= 84:
                    break
                if pos + 64 <= n and not _is_mode_c_win(data, pos, 64):
                    bad_c += 1
                    if bad_c >= 4:
                        pos -= 12
                        break
                else:
                    bad_c = 0
                pos += 4
            if n - pos < 16:
                pos = n
            if pos - cs >= 48:
                flush_raw(cs)
                segs.append((3, cs, pos - cs))
                continue
            pos = cs
        if raw_start < 0:
            raw_start = pos
        pos += 1
    flush_raw(n)

    # Merge adjacent same-mode (0, 3) and tiny C fragments
    merged: list[tuple[int, int, int]] = []
    for m, s, l in segs:
        if merged and merged[-1][0] == m and m in (0, 3) and merged[-1][1] + merged[-1][2] == s:
            pm, ps, pl = merged[-1]
            merged[-1] = (pm, ps, pl + l)
        else:
            merged.append((m, s, l))
    return merged


def _encode_mode_a(segs_a: list[bytes]) -> bytes:
    recs = []
    seg_lens = []
    for sb in segs_a:
        m = len(sb) // 4
        seg_lens.append(m)
        for i in range(0, m * 4, 4):
            b0, b1, b2, b3 = sb[i], sb[i + 1], sb[i + 2], sb[i + 3]
            recs.append((b0, ((b2 & 0x3F) << 8) | b1, b2 >> 6, b3))
    X, Y = [], []
    off = 0
    for sl in seg_lens:
        for i in range(3, sl):
            X.append([1024.0, float(recs[off + i - 1][1]), float(recs[off + i - 2][1]), float(recs[off + i - 3][1])])
            Y.append(float(recs[off + i][1]))
        off += sl
    wq = [int(round(v * _Q_SCALE)) for v in _solve_ridge(X, [Y], 1.0)[0]] if len(X) >= 20 else [0, _Q_SCALE, 0, 0]
    res_all = []
    off = 0
    for sl in seg_lens:
        for i in range(sl):
            v = recs[off + i][1]
            if i == 0: pred = 3000
            elif i == 1: pred = recs[off][1]
            elif i == 2: pred = 2 * recs[off + 1][1] - recs[off][1]
            else:
                pred = (wq[0] * 1024 + wq[1] * recs[off + i - 1][1] + wq[2] * recs[off + i - 2][1] + wq[3] * recs[off + i - 3][1] + _Q_HALF) >> _Q_SHIFT
            res_all.append(v - pred)
        off += sl
    kv = _best_rice_k(res_all)

    rc = _BinEnc()
    m_b0_mk = _AdaptBit(256, 4)
    m_b0_lru = _AdaptBit(16, 4)
    m_b0_lit = _AdaptBit(512, 4)
    m_b3_f = _AdaptBit(16, 4)
    m_b3_lit = _AdaptBit(512, 4)
    m_tag = _AdaptBit(8, 5)
    mz, ms, mu = _AdaptBit(8, 4), _AdaptBit(8, 4), _AdaptBit(64, 4)
    markov = [0] * 256
    lru = list(range(16))
    pctx = 0
    ri = 0
    for sl in seg_lens:
        pb0 = pb3 = 0
        for i in range(sl):
            b0, _, tag, b3 = recs[ri]
            rv = res_all[ri]
            ri += 1
            if i > 0 and b0 == markov[pb0]:
                m_b0_mk.enc(rc, pb0, 1)
                if b0 in lru:
                    lru.remove(b0)
                else:
                    lru.pop()
                lru.insert(0, b0)
            else:
                if i > 0:
                    m_b0_mk.enc(rc, pb0, 0)
                if b0 in lru:
                    idx = lru.index(b0)
                    m_b0_lru.enc(rc, 0, 1)
                    for bi in range(3, -1, -1):
                        m_b0_lru.enc(rc, 1 + (idx >> (bi + 1)), (idx >> bi) & 1)
                    lru.pop(idx)
                    lru.insert(0, b0)
                else:
                    m_b0_lru.enc(rc, 0, 0)
                    _enc_byte_tree(rc, m_b0_lit, b0)
                    lru.pop()
                    lru.insert(0, b0)
            if i > 0:
                markov[pb0] = b0
            cb = (1 if (i > 0 and b0 == pb0) else 0) * 4
            if i > 0 and b3 == pb0:
                m_b3_f.enc(rc, cb, 1)
            else:
                if i > 0: m_b3_f.enc(rc, cb, 0)
                if i > 0 and b3 == pb3:
                    m_b3_f.enc(rc, cb + 1, 1)
                elif i > 0 and b3 == ((pb3 + 1) & 0xFF):
                    m_b3_f.enc(rc, cb + 1, 0); m_b3_f.enc(rc, cb + 2, 1)
                elif i > 0 and b3 == ((pb0 + 1) & 0xFF):
                    m_b3_f.enc(rc, cb + 1, 0); m_b3_f.enc(rc, cb + 2, 0); m_b3_f.enc(rc, cb + 3, 1)
                else:
                    if i > 0:
                        m_b3_f.enc(rc, cb + 1, 0); m_b3_f.enc(rc, cb + 2, 0); m_b3_f.enc(rc, cb + 3, 0)
                    _enc_byte_tree(rc, m_b3_lit, b3)
            _enc_sint_rice(rc, mz, mu, ms, rv, kv, pctx)
            pctx = min(7, abs(rv).bit_length() >> 1)
            m_tag.enc(rc, 0, (tag >> 1) & 1)
            m_tag.enc(rc, 1 + ((tag >> 1) & 1), tag & 1)
            pb0, pb3 = b0, b3
    return struct.pack("<B4i", kv, *wq) + rc.finish()


def _decode_mode_a(blob: bytes, seg_lens: list[int]) -> list[bytes]:
    kv, w0, w1, w2, w3 = struct.unpack_from("<B4i", blob, 0)
    rc = _BinDec(blob[17:])
    m_b0_mk = _AdaptBit(256, 4)
    m_b0_lru = _AdaptBit(16, 4)
    m_b0_lit = _AdaptBit(512, 4)
    m_b3_f = _AdaptBit(16, 4)
    m_b3_lit = _AdaptBit(512, 4)
    m_tag = _AdaptBit(8, 5)
    mz, ms, mu = _AdaptBit(8, 4), _AdaptBit(8, 4), _AdaptBit(64, 4)
    markov = [0] * 256
    lru = list(range(16))
    pctx = 0
    outs = []
    for sl in seg_lens:
        out = bytearray(sl * 4)
        vs = [0] * sl
        pb0 = pb3 = 0
        for i in range(sl):
            if i > 0 and m_b0_mk.dec(rc, pb0):
                b0 = markov[pb0]
                if b0 in lru:
                    lru.remove(b0)
                else:
                    lru.pop()
                lru.insert(0, b0)
            else:
                if m_b0_lru.dec(rc, 0):
                    idx = 0
                    for _ in range(4):
                        idx = (idx << 1) | m_b0_lru.dec(rc, 1 + idx)
                    b0 = lru.pop(idx)
                    lru.insert(0, b0)
                else:
                    b0 = _dec_byte_tree(rc, m_b0_lit)
                    lru.pop()
                    lru.insert(0, b0)
            if i > 0:
                markov[pb0] = b0
            cb = (1 if (i > 0 and b0 == pb0) else 0) * 4
            if i > 0 and m_b3_f.dec(rc, cb):
                b3 = pb0
            elif i > 0 and m_b3_f.dec(rc, cb + 1):
                b3 = pb3
            elif i > 0 and m_b3_f.dec(rc, cb + 2):
                b3 = (pb3 + 1) & 0xFF
            elif i > 0 and m_b3_f.dec(rc, cb + 3):
                b3 = (pb0 + 1) & 0xFF
            else:
                b3 = _dec_byte_tree(rc, m_b3_lit)
            rv = _dec_sint_rice(rc, mz, mu, ms, kv, pctx)
            pctx = min(7, abs(rv).bit_length() >> 1)
            if i == 0: pred = 3000
            elif i == 1: pred = vs[0]
            elif i == 2: pred = 2 * vs[1] - vs[0]
            else:
                pred = (w0 * 1024 + w1 * vs[i - 1] + w2 * vs[i - 2] + w3 * vs[i - 3] + _Q_HALF) >> _Q_SHIFT
            v14 = pred + rv
            vs[i] = v14
            tb1 = m_tag.dec(rc, 0)
            tb0 = m_tag.dec(rc, 1 + tb1)
            out[i * 4] = b0
            out[i * 4 + 1] = v14 & 0xFF
            out[i * 4 + 2] = (((tb1 << 1) | tb0) << 6) | ((v14 >> 8) & 0x3F)
            out[i * 4 + 3] = b3
            pb0, pb3 = b0, b3
        outs.append(bytes(out))
    return outs


def _pick_b_rot(sa: list[tuple[int, int, int]], w_q: list[list[int]] | None) -> int:
    if len(sa) < 4:
        return 0
    if w_q is None:
        rngs = [max(s[c] for s in sa) - min(s[c] for s in sa) for c in range(3)]
        return (max(range(3), key=lambda c: rngs[c]) + 1) % 3
    best_r, best_e = 0, float("inf")
    m = min(len(sa), 80)
    for rot in (0, 1, 2):
        r1, r2 = (rot + 1) % 3, (rot + 2) % 3
        err = 0
        for t in range(2, m):
            s0, s1, sc = sa[t - 1], sa[t - 2], sa[t]
            f0 = _b_feat0(s0[rot], s0[r1], s0[r2], s1[rot], s1[r1], s1[r2])
            f1 = _b_feat1(f0, sc[rot], s0[rot], s0[r1], s0[r2])
            f2 = _b_feat2(f0, sc[rot], sc[r1], s0[rot], s0[r1], s0[r2])
            err += abs(sc[rot] - _dot_q20(f0, w_q[0])) + abs(sc[r1] - _dot_q20(f1, w_q[1])) + abs(sc[r2] - _dot_q20(f2, w_q[2]))
        if err < best_e:
            best_e, best_r = err, rot
    return best_r


def _encode_mode_b(segs_b: list[bytes]) -> bytes:
    raw_segs = [[struct.unpack_from(">hhh", sb, i * 6) for i in range(len(sb) // 6)] for sb in segs_b]
    rots = [_pick_b_rot(sa, None) for sa in raw_segs]
    w_q = None
    for it in range(2):
        X0, X1, X2, Y0, Y1, Y2 = [], [], [], [], [], []
        for sa, rt in zip(raw_segs, rots):
            r1, r2 = (rt + 1) % 3, (rt + 2) % 3
            for t in range(2, len(sa)):
                s0, s1, sc = sa[t - 1], sa[t - 2], sa[t]
                f0 = _b_feat0(s0[rt], s0[r1], s0[r2], s1[rt], s1[r1], s1[r2])
                f1 = _b_feat1(f0, sc[rt], s0[rt], s0[r1], s0[r2])
                f2 = _b_feat2(f0, sc[rt], sc[r1], s0[rt], s0[r1], s0[r2])
                X0.append([float(v) for v in f0]); Y0.append(float(sc[rt]))
                X1.append([float(v) for v in f1]); Y1.append(float(sc[r1]))
                X2.append([float(v) for v in f2]); Y2.append(float(sc[r2]))
        if len(X0) >= 48:
            w_q = [
                [int(round(v * _Q_SCALE)) for v in _solve_ridge(X0, [Y0], 30.0)[0]],
                [int(round(v * _Q_SCALE)) for v in _solve_ridge(X1, [Y1], 30.0)[0]],
                [int(round(v * _Q_SCALE)) for v in _solve_ridge(X2, [Y2], 30.0)[0]],
            ]
        else:
            w_q = [[0] * _B_NF0, [0] * _B_NF1, [0] * _B_NF2]
            w_q[0][1] = w_q[1][2] = w_q[2][3] = _Q_SCALE
        if it == 0:
            rots = [_pick_b_rot(sa, w_q) for sa in raw_segs]

    res_ch = [[], [], []]
    seeds = []
    for sa, rt in zip(raw_segs, rots):
        r1, r2 = (rt + 1) % 3, (rt + 2) % 3
        sr = [(s[rt], s[r1], s[r2]) for s in sa]
        seeds.append((rt, sr[0], sr[1]))
        for t in range(2, len(sr)):
            s0, s1, sc = sr[t - 1], sr[t - 2], sr[t]
            f0 = _b_feat0(*s0, *s1)
            f1 = _b_feat1(f0, sc[0], *s0)
            f2 = _b_feat2(f0, sc[0], sc[1], *s0)
            res_ch[0].append(sc[0] - _dot_q20(f0, w_q[0]))
            res_ch[1].append(sc[1] - _dot_q20(f1, w_q[1]))
            res_ch[2].append(sc[2] - _dot_q20(f2, w_q[2]))
    ks = [_best_rice_k(res_ch[c]) for c in range(3)]
    rc = _BinEnc()
    for c in range(3):
        mz, ms, mu = _AdaptBit(8, 4), _AdaptBit(8, 4), _AdaptBit(64, 4)
        kc = ks[c]; ctx = 0
        for rv in res_ch[c]:
            _enc_sint_rice(rc, mz, mu, ms, rv, kc, ctx)
            ctx = min(7, abs(rv).bit_length() >> 1)
    hdr = bytearray(struct.pack("<3B", *ks))
    for c in range(3):
        hdr.extend(struct.pack(f"<{len(w_q[c])}i", *w_q[c]))
    for rt, s0, s1 in seeds:
        hdr.extend(struct.pack("<B6h", rt, *s0, *s1))
    return bytes(hdr) + rc.finish()


def _decode_mode_b(blob: bytes, seg_lens: list[int]) -> list[bytes]:
    pos = 0
    ks = struct.unpack_from("<3B", blob, pos); pos += 3
    w_q = []
    for nf in (_B_NF0, _B_NF1, _B_NF2):
        w_q.append(list(struct.unpack_from(f"<{nf}i", blob, pos))); pos += 4 * nf
    seeds = []
    for _ in seg_lens:
        rt, x0, y0, z0, x1, y1, z1 = struct.unpack_from("<B6h", blob, pos); pos += 13
        seeds.append((rt, (x0, y0, z0), (x1, y1, z1)))
    rc = _BinDec(blob[pos:])
    n_res = sum(max(0, sl - 2) for sl in seg_lens)
    res_ch = [[], [], []]
    for c in range(3):
        mz, ms, mu = _AdaptBit(8, 4), _AdaptBit(8, 4), _AdaptBit(64, 4)
        kc = ks[c]; ctx = 0
        lst = res_ch[c]
        for _ in range(n_res):
            rv = _dec_sint_rice(rc, mz, mu, ms, kc, ctx)
            lst.append(rv)
            ctx = min(7, abs(rv).bit_length() >> 1)
    outs = []
    rp = 0
    for sl, (rt, s0, s1) in zip(seg_lens, seeds):
        sr = [s0, s1]
        for _ in range(2, sl):
            p0, p1 = sr[-1], sr[-2]
            f0 = _b_feat0(*p0, *p1)
            xt = _dot_q20(f0, w_q[0]) + res_ch[0][rp]
            f1 = _b_feat1(f0, xt, *p0)
            yt = _dot_q20(f1, w_q[1]) + res_ch[1][rp]
            f2 = _b_feat2(f0, xt, yt, *p0)
            zt = _dot_q20(f2, w_q[2]) + res_ch[2][rp]
            sr.append((xt, yt, zt))
            rp += 1
        out = bytearray(sl * 6)
        u = [0, 0, 0]
        r1, r2 = (rt + 1) % 3, (rt + 2) % 3
        for t in range(sl):
            u[rt], u[r1], u[r2] = sr[t]
            struct.pack_into(">hhh", out, t * 6, u[0], u[1], u[2])
        outs.append(bytes(out))
    return outs


def _encode_mode_d(segs_d: list[bytes]) -> bytes:
    """Encode Mode D (2-byte >i2 lag-12 quasi-periodic waveform) with AR(1..4,10..15,24) & spike-phase Rice."""
    raw_segs = [list(struct.unpack_from(f">{len(sb) // 2}h", sb, 0)) for sb in segs_d]
    X, Y = [], []
    for arr in raw_segs:
        for t in range(24, len(arr)):
            X.append([float(v) for v in _d_feat(arr, t)])
            Y.append(float(arr[t]))
    if len(X) >= 48:
        wq = [int(round(v * _Q_SCALE)) for v in _solve_ridge(X, [Y], 15.0)[0]]
    else:
        wq = [0] * _D_NF
        wq[1] = _Q_SCALE
    res_segs = []
    spike_phs = []
    res_norm, res_spike = [], []
    for arr in raw_segs:
        rs = []
        ph_sum = [0] * 12
        for t in range(len(arr)):
            if t == 0:
                pred = 0
            elif t == 1:
                pred = arr[0]
            elif t < 24:
                pred = 2 * arr[t - 1] - arr[t - 2] if t < 12 else arr[t - 12]
            else:
                pred = _dot_q20(_d_feat(arr, t), wq)
            rv = arr[t] - pred
            rs.append(rv)
            if t >= 24:
                ph_sum[t % 12] += abs(rv)
        sph = max(range(12), key=lambda p: ph_sum[p]) if len(arr) >= 36 else 15
        spike_phs.append(sph)
        res_segs.append(rs)
        for t, rv in enumerate(rs):
            if t >= 24 and t % 12 == sph:
                res_spike.append(rv)
            else:
                res_norm.append(rv)
    kn = _best_rice_k(res_norm) if res_norm else 3
    ks = _best_rice_k(res_spike) if res_spike else 5
    rc = _BinEnc()
    mz_n, ms_n, mu_n = _AdaptBit(8, 4), _AdaptBit(8, 4), _AdaptBit(64, 4)
    mz_s, ms_s, mu_s = _AdaptBit(8, 4), _AdaptBit(8, 4), _AdaptBit(64, 4)
    ctx_n = ctx_s = 0
    for rs, sph in zip(res_segs, spike_phs):
        for t, rv in enumerate(rs):
            if t >= 24 and t % 12 == sph:
                _enc_sint_rice(rc, mz_s, mu_s, ms_s, rv, ks, ctx_s)
                ctx_s = min(7, abs(rv).bit_length() >> 1)
            else:
                _enc_sint_rice(rc, mz_n, mu_n, ms_n, rv, kn, ctx_n)
                ctx_n = min(7, abs(rv).bit_length() >> 1)
    hdr = struct.pack(f"<BB{_D_NF}i{len(spike_phs)}B", kn, ks, *wq, *spike_phs)
    return hdr + rc.finish()


def _decode_mode_d(blob: bytes, seg_lens: list[int]) -> list[bytes]:
    kn, ks = blob[0], blob[1]
    pos = 2
    wq = list(struct.unpack_from(f"<{_D_NF}i", blob, pos)); pos += 4 * _D_NF
    spike_phs = list(blob[pos:pos + len(seg_lens)]); pos += len(seg_lens)
    rc = _BinDec(blob[pos:])
    mz_n, ms_n, mu_n = _AdaptBit(8, 4), _AdaptBit(8, 4), _AdaptBit(64, 4)
    mz_s, ms_s, mu_s = _AdaptBit(8, 4), _AdaptBit(8, 4), _AdaptBit(64, 4)
    ctx_n = ctx_s = 0
    outs = []
    for sl, sph in zip(seg_lens, spike_phs):
        arr = [0] * sl
        for t in range(sl):
            if t >= 24 and t % 12 == sph:
                rv = _dec_sint_rice(rc, mz_s, mu_s, ms_s, ks, ctx_s)
                ctx_s = min(7, abs(rv).bit_length() >> 1)
            else:
                rv = _dec_sint_rice(rc, mz_n, mu_n, ms_n, kn, ctx_n)
                ctx_n = min(7, abs(rv).bit_length() >> 1)
            if t == 0:
                pred = 0
            elif t == 1:
                pred = arr[0]
            elif t < 24:
                pred = 2 * arr[t - 1] - arr[t - 2] if t < 12 else arr[t - 12]
            else:
                pred = _dot_q20(_d_feat(arr, t), wq)
            arr[t] = pred + rv
        outs.append(struct.pack(f">{sl}h", *arr))
    return outs


# === Mode C: integer-exact 3-context + sparse lag mixer ===
def _c_mix_prob(o8_0, o8_1, sp_0, sp_1, sf_0, sf_1, hist: int, w0: int, w1: int, w2: int):
    c8 = hist & 0xFF
    cs = ((hist & 1) | (((hist >> 1) & 1) << 1) | (((hist >> 4) & 1) << 2)
          | (((hist >> 5) & 1) << 3) | (((hist >> 20) & 1) << 4)
          | (((hist >> 25) & 1) << 5) | (((hist >> 30) & 1) << 6))
    cf = ((hist & 1) | (((hist >> 4) & 1) << 1) | (((hist >> 25) & 1) << 2)
          | (((hist >> 30) & 1) << 3) | (((hist >> 51) & 1) << 4)
          | (((hist >> 56) & 1) << 5))
    p8 = (o8_1[c8] << _PROB_BITS) // (o8_0[c8] + o8_1[c8])
    ps = (sp_1[cs] << _PROB_BITS) // (sp_0[cs] + sp_1[cs])
    pf = (sf_1[cf] << _PROB_BITS) // (sf_0[cf] + sf_1[cf])
    ws = w0 + w1 + w2
    pm = (w0 * p8 + w1 * ps + w2 * pf + (ws >> 1)) // ws
    return c8, cs, cf, p8, ps, pf, pm


def _c_upd(arr0, arr1, idx: int, b: int) -> None:
    if b:
        arr1[idx] += 2
    else:
        arr0[idx] += 2
    if arr0[idx] + arr1[idx] > 512:
        arr0[idx] = (arr0[idx] + 1) >> 1
        arr1[idx] = (arr1[idx] + 1) >> 1


def _encode_mode_c(segs_c: list[bytes]) -> bytes:
    raw = b"".join(segs_c)
    rc = _BinEnc()
    o8_0, o8_1 = [1] * 256, [1] * 256
    sp_0, sp_1 = [1] * 128, [1] * 128
    sf_0, sf_1 = [1] * 64, [1] * 64
    w0 = w1 = w2 = 1024
    hist = 0
    for byte in raw:
        for bi in range(7, -1, -1):
            b = (byte >> bi) & 1
            c8, cs, cf, p8, ps, pf, pm = _c_mix_prob(o8_0, o8_1, sp_0, sp_1, sf_0, sf_1, hist, w0, w1, w2)
            rc.bit(b, pm)
            tgt = _PROB_MAX if b else 0
            # Integer online Hedge-style weight update: reward smaller |tgt - p|
            e8 = abs(tgt - p8); es = abs(tgt - ps); ef = abs(tgt - pf)
            avg = (e8 + es + ef) // 3
            w0 = max(128, min(4096, w0 + ((avg - e8) >> 6)))
            w1 = max(128, min(4096, w1 + ((avg - es) >> 6)))
            w2 = max(128, min(4096, w2 + ((avg - ef) >> 6)))
            _c_upd(o8_0, o8_1, c8, b)
            _c_upd(sp_0, sp_1, cs, b)
            _c_upd(sf_0, sf_1, cf, b)
            hist = ((hist << 1) | b) & 0x1FFFFFFFFFFFFFF
    return rc.finish()


def _decode_mode_c(blob: bytes, seg_lens: list[int]) -> list[bytes]:
    total = sum(seg_lens)
    rc = _BinDec(blob)
    o8_0, o8_1 = [1] * 256, [1] * 256
    sp_0, sp_1 = [1] * 128, [1] * 128
    sf_0, sf_1 = [1] * 64, [1] * 64
    w0 = w1 = w2 = 1024
    hist = 0
    raw = bytearray(total)
    for idx in range(total):
        val = 0
        for _ in range(8):
            c8, cs, cf, p8, ps, pf, pm = _c_mix_prob(o8_0, o8_1, sp_0, sp_1, sf_0, sf_1, hist, w0, w1, w2)
            b = rc.bit(pm)
            val = (val << 1) | b
            tgt = _PROB_MAX if b else 0
            e8 = abs(tgt - p8); es = abs(tgt - ps); ef = abs(tgt - pf)
            avg = (e8 + es + ef) // 3
            w0 = max(128, min(4096, w0 + ((avg - e8) >> 6)))
            w1 = max(128, min(4096, w1 + ((avg - es) >> 6)))
            w2 = max(128, min(4096, w2 + ((avg - ef) >> 6)))
            _c_upd(o8_0, o8_1, c8, b)
            _c_upd(sp_0, sp_1, cs, b)
            _c_upd(sf_0, sf_1, cf, b)
            hist = ((hist << 1) | b) & 0x1FFFFFFFFFFFFFF
        raw[idx] = val
    outs = []
    pos = 0
    for sl in seg_lens:
        outs.append(bytes(raw[pos:pos + sl])); pos += sl
    return outs


def encode(data: bytes) -> bytes:
    data = bytes(data)
    n = len(data)
    if n < 64:
        z = zlib.compress(data, 9)
        return (b"\x01" + z) if len(z) < n else (b"\x00" + data)

    segs = _segment_stream(data)
    by_m: dict[int, list[bytes]] = {0: [], 1: [], 2: [], 3: [], 4: []}
    for m, s, l in segs:
        by_m[m].append(data[s:s + l])

    br = zlib.compress(b"".join(by_m[0]), 9) if by_m[0] else b""
    ba = _encode_mode_a(by_m[1]) if by_m[1] else b""
    bb = _encode_mode_b(by_m[2]) if by_m[2] else b""
    bc = _encode_mode_c(by_m[3]) if by_m[3] else b""
    bd = _encode_mode_d(by_m[4]) if by_m[4] else b""

    sh = bytearray(struct.pack("<H", len(segs)))
    for m, _, l in segs:
        sh.extend(struct.pack("<BI", m, l))
    sz = zlib.compress(bytes(sh), 9)

    out = b"\x03" + struct.pack("<IIIIII", len(sz), len(br), len(ba), len(bb), len(bc), len(bd)) + sz + br + ba + bb + bc + bd
    zfb = b"\x01" + zlib.compress(data, 9)
    rfb = b"\x00" + data
    return min((out, zfb, rfb), key=len)


def decode(blob: bytes) -> bytes:
    if not blob:
        return b""
    tag = blob[0]
    if tag == 0:
        return blob[1:]
    if tag == 1:
        return zlib.decompress(blob[1:])
    if tag != 3:
        raise ValueError(f"Unknown tag: {tag}")
    ls, lr, la, lb, lc, ld = struct.unpack_from("<IIIIII", blob, 1)
    pos = 25
    sh = zlib.decompress(blob[pos:pos + ls]); pos += ls
    br = blob[pos:pos + lr]; pos += lr
    ba = blob[pos:pos + la]; pos += la
    bb = blob[pos:pos + lb]; pos += lb
    bc = blob[pos:pos + lc]; pos += lc
    bd = blob[pos:pos + ld]; pos += ld

    n_seg = struct.unpack_from("<H", sh, 0)[0]
    segs = []
    sp = 2
    for _ in range(n_seg):
        m, l = struct.unpack_from("<BI", sh, sp); sp += 5
        segs.append((m, l))

    lr_l = [l for m, l in segs if m == 0]
    la_l = [l // 4 for m, l in segs if m == 1]
    lb_l = [l // 6 for m, l in segs if m == 2]
    lc_l = [l for m, l in segs if m == 3]
    ld_l = [l // 2 for m, l in segs if m == 4]

    raw_r = zlib.decompress(br) if br else b""
    rr = []
    rp = 0
    for l in lr_l:
        rr.append(raw_r[rp:rp + l]); rp += l
    ra = _decode_mode_a(ba, la_l) if ba else []
    rb = _decode_mode_b(bb, lb_l) if bb else []
    rc = _decode_mode_c(bc, lc_l) if bc else []
    rd = _decode_mode_d(bd, ld_l) if bd else []

    its = {0: iter(rr), 1: iter(ra), 2: iter(rb), 3: iter(rc), 4: iter(rd)}
    out = bytearray()
    for m, _ in segs:
        out.extend(next(its[m]))
    return bytes(out)
