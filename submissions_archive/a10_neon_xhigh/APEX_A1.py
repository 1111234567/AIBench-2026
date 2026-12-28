"""APEX-A1: Pure-Python Stdlib Multi-Modal Structural Lossless Compressor."""

from __future__ import annotations

import lzma
import struct
from array import array

MAGIC = b"A1V2"
MODE_RAW = 0
MODE_BE3CH = 1
MODE_BE2D = 2
MODE_REC4 = 3
MODE_SPARSE = 4

_BITS = 32
_FULL = 1 << _BITS
_HALF = 1 << (_BITS - 1)
_QTR = 1 << (_BITS - 2)
_THREE_QTR = 3 * _QTR
_MASK = _FULL - 1


class ArithEncoder:
    __slots__ = ("lo", "hi", "pending", "out", "cur", "nbits")

    def __init__(self) -> None:
        self.lo = 0
        self.hi = _MASK
        self.pending = 0
        self.out = bytearray()
        self.cur = 0
        self.nbits = 0

    def _emit_bit(self, b: int) -> None:
        cur = (self.cur << 1) | b
        nb = self.nbits + 1
        if nb == 8:
            self.out.append(cur)
            cur = 0
            nb = 0
        p = self.pending
        if p:
            inv = b ^ 1
            if inv == 0:
                while p >= 8 - nb:
                    k = 8 - nb
                    cur <<= k
                    self.out.append(cur)
                    cur = 0
                    nb = 0
                    p -= k
                if p:
                    cur <<= p
                    nb += p
            else:
                while p >= 8 - nb:
                    k = 8 - nb
                    cur = (cur << k) | ((1 << k) - 1)
                    self.out.append(cur)
                    cur = 0
                    nb = 0
                    p -= k
                if p:
                    cur = (cur << p) | ((1 << p) - 1)
                    nb += p
            self.pending = 0
        self.cur = cur
        self.nbits = nb

    def encode_freq(self, cum_lo: int, cum_hi: int, tot: int) -> None:
        lo = self.lo
        rng = self.hi - lo + 1
        hi = lo + (rng * cum_hi) // tot - 1
        lo = lo + (rng * cum_lo) // tot
        while True:
            if hi < _HALF:
                self._emit_bit(0)
            elif lo >= _HALF:
                self._emit_bit(1)
                lo -= _HALF
                hi -= _HALF
            elif lo >= _QTR and hi < _THREE_QTR:
                self.pending += 1
                lo -= _QTR
                hi -= _QTR
            else:
                break
            lo = (lo << 1) & _MASK
            hi = ((hi << 1) | 1) & _MASK
        self.lo = lo
        self.hi = hi

    def encode_bin(self, bit: int, p1_q15: int) -> None:
        lo = self.lo
        rng = self.hi - lo + 1
        split = lo + ((rng * (32768 - p1_q15)) >> 15)
        if bit == 0:
            hi = split - 1
        else:
            lo = split
            hi = self.hi
        while True:
            if hi < _HALF:
                self._emit_bit(0)
            elif lo >= _HALF:
                self._emit_bit(1)
                lo -= _HALF
                hi -= _HALF
            elif lo >= _QTR and hi < _THREE_QTR:
                self.pending += 1
                lo -= _QTR
                hi -= _QTR
            else:
                break
            lo = (lo << 1) & _MASK
            hi = ((hi << 1) | 1) & _MASK
        self.lo = lo
        self.hi = hi

    def encode_bits(self, val: int, nbits: int) -> None:
        for k in range(nbits - 1, -1, -1):
            self.encode_bin((val >> k) & 1, 16384)

    def finish(self) -> bytes:
        self.pending += 1
        self._emit_bit(0 if self.lo < _QTR else 1)
        if self.nbits:
            self.out.append(self.cur << (8 - self.nbits))
        return bytes(self.out)


class ArithDecoder:
    __slots__ = ("lo", "hi", "val", "buf", "nbytes", "pos", "cur", "rem")

    def __init__(self, data: bytes | memoryview) -> None:
        self.buf = data
        self.nbytes = len(data)
        self.pos = 0
        self.cur = 0
        self.rem = 0
        self.lo = 0
        self.hi = _MASK
        v = 0
        for _ in range(_BITS):
            v = (v << 1) | self._read_bit()
        self.val = v

    def _read_bit(self) -> int:
        if self.rem == 0:
            if self.pos < self.nbytes:
                self.cur = self.buf[self.pos]
                self.pos += 1
            else:
                self.cur = 0
            self.rem = 8
        self.rem -= 1
        return (self.cur >> self.rem) & 1

    def decode_target(self, tot: int) -> int:
        return ((self.val - self.lo + 1) * tot - 1) // (self.hi - self.lo + 1)

    def consume_freq(self, cum_lo: int, cum_hi: int, tot: int) -> None:
        lo = self.lo
        rng = self.hi - lo + 1
        hi = lo + (rng * cum_hi) // tot - 1
        lo = lo + (rng * cum_lo) // tot
        val = self.val
        while True:
            if hi < _HALF:
                pass
            elif lo >= _HALF:
                lo -= _HALF
                hi -= _HALF
                val -= _HALF
            elif lo >= _QTR and hi < _THREE_QTR:
                lo -= _QTR
                hi -= _QTR
                val -= _QTR
            else:
                break
            lo = (lo << 1) & _MASK
            hi = ((hi << 1) | 1) & _MASK
            val = ((val << 1) | self._read_bit()) & _MASK
        self.lo = lo
        self.hi = hi
        self.val = val

    def decode_bin(self, p1_q15: int) -> int:
        lo = self.lo
        hi = self.hi
        val = self.val
        split = lo + (((hi - lo + 1) * (32768 - p1_q15)) >> 15)
        if val < split:
            bit = 0
            hi = split - 1
        else:
            bit = 1
            lo = split
        while True:
            if hi < _HALF:
                pass
            elif lo >= _HALF:
                lo -= _HALF
                hi -= _HALF
                val -= _HALF
            elif lo >= _QTR and hi < _THREE_QTR:
                lo -= _QTR
                hi -= _QTR
                val -= _QTR
            else:
                break
            lo = (lo << 1) & _MASK
            hi = ((hi << 1) | 1) & _MASK
            val = ((val << 1) | self._read_bit()) & _MASK
        self.lo = lo
        self.hi = hi
        self.val = val
        return bit

    def decode_bits(self, nbits: int) -> int:
        v = 0
        for _ in range(nbits):
            v = (v << 1) | self.decode_bin(16384)
        return v


class AdaptiveModel:
    __slots__ = ("n", "freqs", "tot", "step", "max_tot")

    def __init__(self, n: int, step: int = 8, max_tot: int = 8192) -> None:
        self.n = n
        self.freqs = [1] * n
        self.tot = n
        self.step = step
        self.max_tot = max_tot

    def encode(self, enc: ArithEncoder, sym: int) -> None:
        freqs = self.freqs
        cum = 0
        for i in range(sym):
            cum += freqs[i]
        enc.encode_freq(cum, cum + freqs[sym], self.tot)
        self._update(sym)

    def decode(self, dec: ArithDecoder) -> int:
        tgt = dec.decode_target(self.tot)
        freqs = self.freqs
        cum = 0
        for sym in range(self.n):
            f = freqs[sym]
            if cum + f > tgt:
                dec.consume_freq(cum, cum + f, self.tot)
                self._update(sym)
                return sym
            cum += f
        raise ValueError("decode symbol OOB")

    def _update(self, sym: int) -> None:
        self.freqs[sym] += self.step
        self.tot += self.step
        if self.tot >= self.max_tot:
            freqs = self.freqs
            t = 0
            for i in range(self.n):
                nf = (freqs[i] + 1) >> 1
                freqs[i] = nf
                t += nf
            self.tot = t


class SignedIntCoder:
    """Sub-bucketed signed-int arithmetic coder: 0..23 direct + sign-paired quarter-octave buckets."""
    # Zigzag z:
    # z in 0..23 -> direct sym 0..23
    # z >= 24: let bl = z.bit_length() (>=5); top2 = ((z >> (bl - 3)) & 3) -> 4 sub-buckets per octave!
    # Wait: for bl=5 (z in 16..31): z in 24..31 has top2 in {2, 3} -> simpler: direct 0..15, then for bl=5..17:
    # 4 sub-buckets per octave (top2 = (z >> (bl-3)) & 3) => sym = 16 + (bl - 5)*4 + top2 (16 + 13*4 = 68 syms!)
    # Remaining extra bits = bl - 3 (only uniform on tiny 1/4-octave!).
    N_SYMS = 68

    def __init__(self, n_ctx: int = 4) -> None:
        self.models = [AdaptiveModel(self.N_SYMS, step=12, max_tot=4096) for _ in range(n_ctx)]

    def encode(self, enc: ArithEncoder, val: int, ctx: int) -> int:
        z = (val << 1) if val >= 0 else ((-val << 1) - 1)
        if z < 16:
            self.models[ctx].encode(enc, z)
            return z
        bl = z.bit_length()
        eb = bl - 3
        top2 = (z >> eb) & 3
        sym = 16 + ((bl - 5) << 2) + top2
        self.models[ctx].encode(enc, sym)
        if eb > 0:
            enc.encode_bits(z & ((1 << eb) - 1), eb)
        return z

    def decode(self, dec: ArithDecoder, ctx: int) -> tuple[int, int]:
        sym = self.models[ctx].decode(dec)
        if sym < 16:
            z = sym
        else:
            q = sym - 16
            bl = 5 + (q >> 2)
            top2 = q & 3
            eb = bl - 3
            lo = dec.decode_bits(eb) if eb > 0 else 0
            z = (1 << (bl - 1)) | (top2 << eb) | lo
        val = (z >> 1) if (z & 1) == 0 else -((z + 1) >> 1)
        return val, z


def solve_ols(rows_x: list[list[float]], rows_y: list[float], ridge: float = 1e-3) -> list[float]:
    if not rows_x:
        return []
    m = len(rows_x[0])
    A = [[0.0] * m for _ in range(m)]
    b = [0.0] * m
    for x, y in zip(rows_x, rows_y):
        for i in range(m):
            xi = x[i]
            if xi == 0.0:
                continue
            b[i] += xi * y
            Ai = A[i]
            for j in range(i, m):
                Ai[j] += xi * x[j]
    for i in range(m):
        A[i][i] += ridge
        for j in range(i):
            A[i][j] = A[j][i]
    for col in range(m):
        piv = col
        best = abs(A[col][col])
        for r in range(col + 1, m):
            v = abs(A[r][col])
            if v > best:
                best = v
                piv = r
        if best < 1e-12:
            continue
        if piv != col:
            A[col], A[piv] = A[piv], A[col]
            b[col], b[piv] = b[piv], b[col]
        inv_p = 1.0 / A[col][col]
        Acol = A[col]
        for r in range(col + 1, m):
            f = A[r][col] * inv_p
            if f == 0.0:
                continue
            Ar = A[r]
            for c in range(col + 1, m):
                Ar[c] -= f * Acol[c]
            b[r] -= f * b[col]
    w = [0.0] * m
    for r in range(m - 1, -1, -1):
        diag = A[r][r]
        if abs(diag) < 1e-12:
            continue
        s = b[r]
        Ar = A[r]
        for c in range(r + 1, m):
            s -= Ar[c] * w[c]
        w[r] = s / diag
    return w


_POPCNT = bytes(bin(i).count("1") for i in range(256))


def _is_rec4(data: bytes, pos: int, count: int = 12) -> bool:
    if pos + count * 4 > len(data) or (data[pos + 2] & 0x20):
        return False
    prev_v = ((data[pos + 2] & 0x3F) << 8) | data[pos + 1]
    prev_b0 = data[pos]
    prev_b3 = data[pos + 3]
    eq_cnt = 0
    dv_sum = 0
    for k in range(1, count):
        p = pos + k * 4
        b0, b1, b2, b3 = data[p], data[p + 1], data[p + 2], data[p + 3]
        if b2 & 0x20:
            return False
        v = ((b2 & 0x3F) << 8) | b1
        dv_sum += abs(v - prev_v)
        if b3 == prev_b0 or b3 == prev_b3 or b3 == ((prev_b3 + 1) & 255) or b3 == ((prev_b3 + 2) & 255):
            eq_cnt += 1
        prev_v, prev_b0, prev_b3 = v, b0, b3
    return (eq_cnt >= count - 3) and (dv_sum < 350 * count)


def _is_be3ch(data: bytes, pos: int, count: int = 12) -> bool:
    if pos + count * 6 > len(data):
        return False
    vals = struct.unpack_from(f">{count * 3}h", data, pos)
    d2_3 = d1_1 = d1_3 = mag = 0
    for i in range(6, count * 3):
        vi = vals[i]
        d2_3 += abs(vi - 2 * vals[i - 3] + vals[i - 6])
        d1_3 += abs(vi - vals[i - 3])
        d1_1 += abs(vi - vals[i - 1])
        mag += abs(vi)
    return mag >= 100 * count and d2_3 < 0.16 * mag and d1_3 < 0.90 * d1_1


def _is_be2d(data: bytes, pos: int, count: int = 36) -> bool:
    if pos + count * 2 > len(data):
        return False
    vals = struct.unpack_from(f">{count}h", data, pos)
    if max(abs(v) for v in vals) > 3500:
        return False
    d1 = sum(abs(vals[i] - vals[i - 1]) for i in range(1, count))
    d12 = sum(abs(vals[i] - vals[i - 12]) for i in range(12, count))
    d1_3 = sum(abs(vals[i] - vals[i - 3]) for i in range(3, count))
    return d1 < 95 * (count - 1) and d12 < 160 * (count - 12) and d1 < 1.05 * d1_3


def segment_stream(data: bytes) -> list[tuple[int, int, int]]:
    n = len(data)
    segs: list[list[int]] = []
    pos = 0

    def extend_rec4(p0: int) -> int:
        p = p0
        prev_v = ((data[p + 2] & 0x3F) << 8) | data[p + 1]
        prev_b0, prev_b3 = data[p], data[p + 3]
        p += 4
        bad = 0
        while p + 4 <= n:
            b0, b1, b2, b3 = data[p], data[p + 1], data[p + 2], data[p + 3]
            if b2 & 0x20:
                break
            v = ((b2 & 0x3F) << 8) | b1
            if abs(v - prev_v) >= 900:
                break
            if b3 == prev_b0 or b3 == prev_b3 or b3 == ((prev_b3 + 1) & 255) or b3 == ((prev_b3 + 2) & 255):
                bad = 0
            else:
                bad += 1
                if bad >= 4:
                    p -= 12
                    break
            prev_v, prev_b0, prev_b3 = v, b0, b3
            p += 4
        return p

    def extend_be3ch(p0: int) -> int:
        p = p0
        v0 = struct.unpack_from(">3h", data, p); p += 6
        v1 = struct.unpack_from(">3h", data, p); p += 6
        while p + 6 <= n:
            v2 = struct.unpack_from(">3h", data, p)
            if (max(abs(v2[0] - 2*v1[0] + v0[0]), abs(v2[1] - 2*v1[1] + v0[1]), abs(v2[2] - 2*v1[2] + v0[2])) < 550
                    and max(abs(v2[0]), abs(v2[1]), abs(v2[2])) < 6000):
                if p + 72 <= n and _is_be2d(data, p, 36) and not _is_be3ch(data, p, 12):
                    break
                v0, v1 = v1, v2
                p += 6
            else:
                break
        return p

    def extend_be2d(p0: int) -> int:
        p = p0 + 72
        while p + 2 <= n:
            if p + 72 <= n and _is_be3ch(data, p, 12):
                break
            if p + 48 <= n and _is_rec4(data, p, 12):
                break
            v_cur = struct.unpack_from(">h", data, p)[0]
            v_prev = struct.unpack_from(">h", data, p - 2)[0]
            v_up = struct.unpack_from(">h", data, p - 24)[0]
            if abs(v_cur) < 3500 and (abs(v_cur - v_prev) < 350 or abs(v_cur - v_up) < 350):
                p += 2
            else:
                break
        return p

    while pos < n:
        if _is_rec4(data, pos, 12):
            end = extend_rec4(pos)
            segs.append([MODE_REC4, pos, end])
            pos = end
        elif _is_be3ch(data, pos, 12):
            end = extend_be3ch(pos)
            segs.append([MODE_BE3CH, pos, end])
            pos = end
        elif _is_be2d(data, pos, 36):
            end = extend_be2d(pos)
            segs.append([MODE_BE2D, pos, end])
            pos = end
        else:
            start = pos
            pos += 1
            while pos < n:
                if _is_rec4(data, pos, 12) or _is_be3ch(data, pos, 12) or _is_be2d(data, pos, 36):
                    break
                pos += 1
            length = pos - start
            if length >= 64:
                ones = sum(_POPCNT[b] for b in data[start:pos]) / (8.0 * length)
                m = MODE_SPARSE if ones < 0.37 else MODE_RAW
            else:
                m = MODE_RAW
            segs.append([m, start, pos])

    merged: list[list[int]] = []
    for s in segs:
        if merged and merged[-1][0] == s[0]:
            merged[-1][2] = s[2]
        else:
            merged.append(s)

    # Exact BE2D frame-multiple (288-byte) boundary snapping!
    for idx in range(len(merged)):
        m, s0, s1 = merged[idx]
        if m == MODE_BE2D:
            L = s1 - s0
            rem = L % 288
            if rem != 0:
                if rem <= 12 and idx > 0 and merged[idx - 1][0] == MODE_BE3CH and rem % 6 == 0:
                    merged[idx - 1][2] += rem
                    merged[idx][1] += rem
                elif (288 - rem) <= 8 and idx + 1 < len(merged) and merged[idx + 1][0] == MODE_REC4:
                    # Often REC4 started 2..4 bytes too early by grabbing trailing BE2D bytes!
                    add = 288 - rem
                    if add <= 8 and merged[idx + 1][2] - merged[idx + 1][1] >= add + 48:
                        # Check if REC4 is actually better aligned at s1 + add!
                        if _is_rec4(data, s1 + add, 12):
                            merged[idx][2] += add
                            merged[idx + 1][1] += add
                elif rem <= 12 and idx + 1 < len(merged) and merged[idx + 1][0] in (MODE_RAW, MODE_SPARSE):
                    merged[idx][2] -= rem
                    merged[idx + 1][1] -= rem
                elif (288 - rem) <= 12 and idx + 1 < len(merged) and merged[idx + 1][0] in (MODE_RAW, MODE_SPARSE):
                    add = 288 - rem
                    if merged[idx + 1][2] - merged[idx + 1][1] >= add:
                        merged[idx][2] += add
                        merged[idx + 1][1] += add

    final: list[tuple[int, int, int]] = []
    for m, s0, s1 in merged:
        if s1 <= s0:
            continue
        L = s1 - s0
        if m == MODE_REC4 and L % 4 != 0:
            k = (L // 4) * 4
            if k >= 16:
                final.append((MODE_REC4, s0, s0 + k))
                final.append((MODE_RAW, s0 + k, s1))
            else:
                final.append((MODE_RAW, s0, s1))
        elif m == MODE_BE3CH and L % 6 != 0:
            k = (L // 6) * 6
            if k >= 24:
                final.append((MODE_BE3CH, s0, s0 + k))
                final.append((MODE_RAW, s0 + k, s1))
            else:
                final.append((MODE_RAW, s0, s1))
        elif m == MODE_BE2D and L % 2 != 0:
            k = (L // 2) * 2
            if k >= 72:
                final.append((MODE_BE2D, s0, s0 + k))
                final.append((MODE_RAW, s0 + k, s1))
            else:
                final.append((MODE_RAW, s0, s1))
        else:
            final.append((m, s0, s1))
    return final


# --- Codec 1: BE3CH (Cubic + Max/ReLU Nonlinear VAR(3)) ---
def _be3ch_f2(x0: int, x1: int, p0: int, p1: int, p2: int, q0: int, q1: int, q2: int, u0: int, u1: int, u2: int) -> list[int]:
    mx = x0 if x0 >= x1 else x1
    mn = x1 if x0 >= x1 else x0
    pmx = p0 if p0 >= p1 else p1
    qmx = q0 if q0 >= q1 else q1
    x0s = x0 * x0 >> 10
    x1s = x1 * x1 >> 10
    x01 = x0 * x1 >> 10
    return [
        x0, x1, mx, mn,
        p0, p1, p2, pmx,
        q0, q1, q2, qmx,
        u0, u1, u2,
        x0s, x1s, x01,
        (x0s * x0) >> 10, (x1s * x1) >> 10, (x0s * x1) >> 10, (x1s * x0) >> 10,
        (p0 * p0) >> 10, (p1 * p1) >> 10, (p0 * p1) >> 10,
        (p2 * p2) >> 10,
        x1 - 400 if x1 > 400 else 0,
        x1 + 300 if x1 > -300 else 0,
        1024,
    ]  # 29 features


def _detect_be3ch_rot(frames: list[tuple[int, int, int]]) -> int:
    if len(frames) < 10:
        return 0
    e = [0, 0, 0]
    for i in range(2, len(frames)):
        a, b, c = frames[i - 2], frames[i - 1], frames[i]
        e[0] += abs(c[0] - 2 * b[0] + a[0])
        e[1] += abs(c[1] - 2 * b[1] + a[1])
        e[2] += abs(c[2] - 2 * b[2] + a[2])
    worst = 0
    if e[1] > e[worst]:
        worst = 1
    if e[2] > e[worst]:
        worst = 2
    return (worst + 1) % 3


def _rot_f(f: tuple[int, int, int], r: int) -> tuple[int, int, int]:
    return f if r == 0 else ((f[1], f[2], f[0]) if r == 1 else (f[2], f[0], f[1]))


def _unrot_f(f: tuple[int, int, int], r: int) -> tuple[int, int, int]:
    return f if r == 0 else ((f[2], f[0], f[1]) if r == 1 else (f[1], f[2], f[0]))


def encode_be3ch_pool(chunks: list[bytes]) -> bytes:
    if not chunks:
        return b""
    all_fr: list[list[tuple[int, int, int]]] = []
    rots: list[int] = []
    for ch in chunks:
        nf = len(ch) // 6
        rv = struct.unpack(f">{nf * 3}h", ch)
        fr = [(rv[3*i], rv[3*i + 1], rv[3*i + 2]) for i in range(nf)]
        rot = _detect_be3ch_rot(fr)
        rots.append(rot)
        if rot:
            fr = [_rot_f(f, rot) for f in fr]
        all_fr.append(fr)

    X0, Y0, X1, Y1, X2, Y2 = [], [], [], [], [], []
    for fr in all_fr:
        for t in range(3, len(fr)):
            u0, u1, u2 = fr[t - 3]
            q0, q1, q2 = fr[t - 2]
            p0, p1, p2 = fr[t - 1]
            x0, x1, x2 = fr[t]
            X0.append([p0, p1, p2, q0, q1, q2, u0, u1, u2, 1024])
            Y0.append(float(x0))
            X1.append([x0, p0, p1, p2, q0, q1, q2, u0, u1, u2, 1024])
            Y1.append(float(x1))
            X2.append([float(v) for v in _be3ch_f2(x0, x1, p0, p1, p2, q0, q1, q2, u0, u1, u2)])
            Y2.append(float(x2))

    if len(X0) >= 40:
        w0 = [int(round(v * 4096.0)) for v in solve_ols(X0, Y0, ridge=10.0)]
        w1 = [int(round(v * 4096.0)) for v in solve_ols(X1, Y1, ridge=10.0)]
        w2 = [int(round(v * 4096.0)) for v in solve_ols(X2, Y2, ridge=50.0)]
    else:
        w0 = [8192, 0, 0, -4096, 0, 0, 0, 0, 0, 0]
        w1 = [0, 0, 8192, 0, 0, -4096, 0, 0, 0, 0, 0]
        w2 = [0] * 29
        w2[6] = 8192
        w2[10] = -4096

    all_w = w0 + w1 + w2  # 50 weights
    hdr = bytearray(struct.pack("<H", len(rots)))
    hdr.extend(bytes(rots))
    hdr.extend(struct.pack("<50i", *all_w))

    enc = ArithEncoder()
    ic = SignedIntCoder(n_ctx=12)
    for fr in all_fr:
        pm0 = pm1 = pm2 = 2
        for t, (x0, x1, x2) in enumerate(fr):
            if t < 3:
                if t == 0:
                    pr0 = pr1 = pr2 = 0
                elif t == 1:
                    pr0, pr1, pr2 = fr[0]
                else:
                    pr0 = 2 * fr[1][0] - fr[0][0]
                    pr1 = 2 * fr[1][1] - fr[0][1]
                    pr2 = 2 * fr[1][2] - fr[0][2]
            else:
                u0, u1, u2 = fr[t - 3]
                q0, q1, q2 = fr[t - 2]
                p0, p1, p2 = fr[t - 1]
                pr0 = (w0[0]*p0 + w0[1]*p1 + w0[2]*p2 + w0[3]*q0 + w0[4]*q1 + w0[5]*q2 +
                       w0[6]*u0 + w0[7]*u1 + w0[8]*u2 + w0[9]*1024 + 2048) >> 12
                pr1 = (w1[0]*x0 + w1[1]*p0 + w1[2]*p1 + w1[3]*p2 + w1[4]*q0 + w1[5]*q1 +
                       w1[6]*q2 + w1[7]*u0 + w1[8]*u1 + w1[9]*u2 + w1[10]*1024 + 2048) >> 12
                f2 = _be3ch_f2(x0, x1, p0, p1, p2, q0, q1, q2, u0, u1, u2)
                s2 = 2048
                for wi, fi in zip(w2, f2):
                    s2 += wi * fi
                pr2 = s2 >> 12
            z0 = ic.encode(enc, x0 - pr0, pm0)
            z1 = ic.encode(enc, x1 - pr1, 4 + pm1)
            z2 = ic.encode(enc, x2 - pr2, 8 + pm2)
            pm0 = min(3, z0.bit_length() >> 1)
            pm1 = min(3, z1.bit_length() >> 1)
            pm2 = min(3, z2.bit_length() >> 1)
    return bytes(hdr) + enc.finish()


def decode_be3ch_pool(blob: bytes, lengths: list[int]) -> list[bytes]:
    if not lengths:
        return []
    n_seg = struct.unpack_from("<H", blob, 0)[0]
    rots = list(blob[2:2 + n_seg])
    off = 2 + n_seg
    all_w = struct.unpack_from("<50i", blob, off)
    off += 200
    w0, w1, w2 = all_w[:10], all_w[10:21], all_w[21:50]

    dec = ArithDecoder(memoryview(blob)[off:])
    ic = SignedIntCoder(n_ctx=12)
    out: list[bytes] = []
    for seg_i, blen in enumerate(lengths):
        nf = blen // 6
        rot = rots[seg_i]
        fr: list[tuple[int, int, int]] = []
        pm0 = pm1 = pm2 = 2
        raw_out = array("h")
        for t in range(nf):
            if t < 3:
                if t == 0:
                    pr0 = pr1 = pr2 = 0
                elif t == 1:
                    pr0, pr1, pr2 = fr[0]
                else:
                    pr0 = 2 * fr[1][0] - fr[0][0]
                    pr1 = 2 * fr[1][1] - fr[0][1]
                    pr2 = 2 * fr[1][2] - fr[0][2]
                r0, z0 = ic.decode(dec, pm0); x0 = pr0 + r0
                r1, z1 = ic.decode(dec, 4 + pm1); x1 = pr1 + r1
                r2, z2 = ic.decode(dec, 8 + pm2); x2 = pr2 + r2
            else:
                u0, u1, u2 = fr[t - 3]
                q0, q1, q2 = fr[t - 2]
                p0, p1, p2 = fr[t - 1]
                pr0 = (w0[0]*p0 + w0[1]*p1 + w0[2]*p2 + w0[3]*q0 + w0[4]*q1 + w0[5]*q2 +
                       w0[6]*u0 + w0[7]*u1 + w0[8]*u2 + w0[9]*1024 + 2048) >> 12
                r0, z0 = ic.decode(dec, pm0); x0 = pr0 + r0
                pr1 = (w1[0]*x0 + w1[1]*p0 + w1[2]*p1 + w1[3]*p2 + w1[4]*q0 + w1[5]*q1 +
                       w1[6]*q2 + w1[7]*u0 + w1[8]*u1 + w1[9]*u2 + w1[10]*1024 + 2048) >> 12
                r1, z1 = ic.decode(dec, 4 + pm1); x1 = pr1 + r1
                f2 = _be3ch_f2(x0, x1, p0, p1, p2, q0, q1, q2, u0, u1, u2)
                s2 = 2048
                for wi, fi in zip(w2, f2):
                    s2 += wi * fi
                pr2 = s2 >> 12
                r2, z2 = ic.decode(dec, 8 + pm2); x2 = pr2 + r2
            fr.append((x0, x1, x2))
            pm0 = min(3, z0.bit_length() >> 1)
            pm1 = min(3, z1.bit_length() >> 1)
            pm2 = min(3, z2.bit_length() >> 1)
            ox0, ox1, ox2 = _unrot_f((x0, x1, x2), rot)
            raw_out.append(ox0); raw_out.append(ox1); raw_out.append(ox2)
        out.append(struct.pack(f">{len(raw_out)}h", *raw_out))
    return out


# --- Codec 2: BE2D (12x12 Wave PDE + 3D Causal Innovation) ---
def _be2d_feats(vals: list[int], idx: int) -> tuple[int, list[int]]:
    pos = idx % 144
    y = pos // 12
    x = pos % 12
    t1 = vals[idx - 144]
    t2 = vals[idx - 288]
    t3 = vals[idx - 432] if idx >= 432 else (2 * t2 - t1)
    t1_l = vals[idx - 145] if x > 0 else t1
    t1_r = vals[idx - 143] if x < 11 else t1
    t1_u = vals[idx - 156] if y > 0 else t1
    t1_d = vals[idx - 132] if y < 11 else t1
    lap = t1_l + t1_r + t1_u + t1_d - 4 * t1
    dl = (vals[idx - 1] - t1_l) if x > 0 else 0
    du = (vals[idx - 12] - t1_u) if y > 0 else 0
    dul = (vals[idx - 13] - vals[idx - 157]) if (x > 0 and y > 0) else 0
    dur = (vals[idx - 11] - vals[idx - 155]) if (x < 11 and y > 0) else 0
    kind = 0 if (1 <= y <= 10 and 1 <= x <= 10) else 1
    return kind, [t1, t2, t3, lap, dl, du, dul, dur, t1_l - t1, t1_u - t1, 1024]  # 11 features


def _be2d_early(vals: list[int], idx: int) -> int:
    if idx < 144:
        y = idx // 12
        x = idx % 12
        if x > 0 and y > 0:
            return vals[idx - 1] + vals[idx - 12] - vals[idx - 13]
        return vals[idx - 1] if x > 0 else (vals[idx - 12] if y > 0 else 0)
    pos = idx - 144
    y = pos // 12
    x = pos % 12
    t1 = vals[idx - 144]
    if x > 0 and y > 0:
        return t1 + (((vals[idx - 1] - vals[idx - 145]) + (vals[idx - 12] - vals[idx - 156])) >> 1)
    if x > 0:
        return t1 + (vals[idx - 1] - vals[idx - 145])
    if y > 0:
        return t1 + (vals[idx - 12] - vals[idx - 156])
    return t1


def encode_be2d_pool(chunks: list[bytes]) -> bytes:
    if not chunks:
        return b""
    all_v = [list(struct.unpack(f">{len(ch) // 2}h", ch)) for ch in chunks]
    X_in, Y_in, X_bd, Y_bd = [], [], [], []
    for vals in all_v:
        for i in range(288, len(vals)):
            kind, f = _be2d_feats(vals, i)
            if kind == 0:
                X_in.append([float(v) for v in f]); Y_in.append(float(vals[i]))
            else:
                X_bd.append([float(v) for v in f]); Y_bd.append(float(vals[i]))
    w_in = [int(round(v * 4096.0)) for v in solve_ols(X_in, Y_in, ridge=5.0)] if len(X_in) >= 40 else [8192, -4096, 0, 512, 0, 0, 0, 0, 0, 0, 0]
    w_bd = [int(round(v * 4096.0)) for v in solve_ols(X_bd, Y_bd, ridge=5.0)] if len(X_bd) >= 40 else list(w_in)

    hdr = struct.pack("<22i", *(w_in + w_bd))
    enc = ArithEncoder()
    ic = SignedIntCoder(n_ctx=12)
    for vals in all_v:
        pm = 2
        for i, v in enumerate(vals):
            if i < 288:
                pr = _be2d_early(vals, i)
                ctx = pm
            else:
                kind, f = _be2d_feats(vals, i)
                w = w_in if kind == 0 else w_bd
                s = 2048
                for wi, fi in zip(w, f):
                    s += wi * fi
                pr = s >> 12
                ctx = (4 if kind == 0 else 8) + pm
            z = ic.encode(enc, v - pr, ctx)
            pm = min(3, z.bit_length() >> 1)
    return hdr + enc.finish()


def decode_be2d_pool(blob: bytes, lengths: list[int]) -> list[bytes]:
    if not lengths:
        return []
    ws = struct.unpack_from("<22i", blob, 0)
    w_in, w_bd = ws[:11], ws[11:22]
    dec = ArithDecoder(memoryview(blob)[88:])
    ic = SignedIntCoder(n_ctx=12)
    out: list[bytes] = []
    for blen in lengths:
        nv = blen // 2
        vals = [0] * nv
        pm = 2
        for i in range(nv):
            if i < 288:
                pr = _be2d_early(vals, i)
                ctx = pm
            else:
                kind, f = _be2d_feats(vals, i)
                w = w_in if kind == 0 else w_bd
                s = 2048
                for wi, fi in zip(w, f):
                    s += wi * fi
                pr = s >> 12
                ctx = (4 if kind == 0 else 8) + pm
            r, z = ic.decode(dec, ctx)
            vals[i] = pr + r
            pm = min(3, z.bit_length() >> 1)
        out.append(struct.pack(f">{nv}h", *vals))
    return out


# --- Codec 3: REC4 (Order-1 Blended PPM for b0, Exact Mode Model for b3, AR(4) for val14) ---
def _mtf_upd(cache: list[int], val: int, cap: int = 16) -> None:
    try:
        idx = cache.index(val)
        if idx > 0:
            cache.pop(idx)
            cache.insert(0, val)
    except ValueError:
        cache.insert(0, val)
        if len(cache) > cap:
            cache.pop()


class BlendedByteModel:
    """Fast Order-1 blended arithmetic byte model: combines P(x|ctx1), P(x|ctx2), P_o0(x) in integer freqs."""
    __slots__ = ("c1", "t1", "c2", "t2", "o0", "to0")

    def __init__(self) -> None:
        self.c1: list[dict[int, int]] = [{} for _ in range(256)]
        self.t1 = [0] * 256
        self.c2: list[dict[int, int]] = [{} for _ in range(256)]
        self.t2 = [0] * 256
        self.o0 = [1] * 256
        self.to0 = 256

    def _build_dist(self, ctx1: int, ctx2: int) -> tuple[list[int], int]:
        # Fast exact integer distribution of 256 symbols
        d1 = self.c1[ctx1]
        d2 = self.c2[ctx2]
        t1 = self.t1[ctx1]
        t2 = self.t2[ctx2]
        o0 = self.o0
        # Base order-0 weight = 1; context weight scales with evidence!
        # Scale o0 by 1, add d1 * s1, d2 * s2 so total fits cleanly < 2^20
        s0 = 1
        s1 = (self.to0 * 6) // (t1 + 6) if t1 else 0
        s2 = (self.to0 * 6) // (t2 + 6) if t2 else 0
        if s1 < 1 and t1:
            s1 = 1
        if s2 < 1 and t2:
            s2 = 1
        freqs = list(o0) if s0 == 1 else [f * s0 for f in o0]
        tot = self.to0
        if s1:
            for sym, cnt in d1.items():
                add = cnt * s1
                freqs[sym] += add
                tot += add
        if s2:
            for sym, cnt in d2.items():
                add = cnt * s2
                freqs[sym] += add
                tot += add
        return freqs, tot

    def _upd(self, ctx1: int, ctx2: int, sym: int) -> None:
        d1 = self.c1[ctx1]
        d1[sym] = d1.get(sym, 0) + 2
        self.t1[ctx1] += 2
        if self.t1[ctx1] > 1024:
            nt = 0
            for k in list(d1.keys()):
                nv = (d1[k] + 1) >> 1
                d1[k] = nv
                nt += nv
            self.t1[ctx1] = nt
        d2 = self.c2[ctx2]
        d2[sym] = d2.get(sym, 0) + 2
        self.t2[ctx2] += 2
        if self.t2[ctx2] > 1024:
            nt = 0
            for k in list(d2.keys()):
                nv = (d2[k] + 1) >> 1
                d2[k] = nv
                nt += nv
            self.t2[ctx2] = nt
        self.o0[sym] += 2
        self.to0 += 2
        if self.to0 > 8192:
            t = 0
            o0 = self.o0
            for i in range(256):
                nv = (o0[i] + 1) >> 1
                o0[i] = nv
                t += nv
            self.to0 = t

    def encode(self, enc: ArithEncoder, ctx1: int, ctx2: int, sym: int) -> None:
        freqs, tot = self._build_dist(ctx1, ctx2)
        cum = sum(freqs[:sym])
        enc.encode_freq(cum, cum + freqs[sym], tot)
        self._upd(ctx1, ctx2, sym)

    def decode(self, dec: ArithDecoder, ctx1: int, ctx2: int) -> int:
        freqs, tot = self._build_dist(ctx1, ctx2)
        tgt = dec.decode_target(tot)
        cum = 0
        for sym in range(256):
            f = freqs[sym]
            if cum + f > tgt:
                dec.consume_freq(cum, cum + f, tot)
                self._upd(ctx1, ctx2, sym)
                return sym
            cum += f
        raise ValueError("BlendedByteModel OOB")


def encode_rec4_pool(chunks: list[bytes]) -> bytes:
    if not chunks:
        return b""
    Xv, Yv = [], []
    for ch in chunks:
        nr = len(ch) // 4
        v14 = [((ch[4*i + 2] & 0x3F) << 8) | ch[4*i + 1] for i in range(nr)]
        for t in range(4, nr):
            Xv.append([float(v14[t - 1]), float(v14[t - 2]), float(v14[t - 3]), float(v14[t - 4]), 1024.0])
            Yv.append(float(v14[t]))
    wv = [int(round(x * 4096.0)) for x in solve_ols(Xv, Yv, ridge=5.0)] if len(Xv) >= 24 else [6554, -2662, 0, 0, 512]

    hdr = struct.pack("<5i", *wv)
    enc = ArithEncoder()
    m_b3_mode = [AdaptiveModel(6, step=12, max_tot=4096) for _ in range(12)]
    m_b3_cache = AdaptiveModel(16, step=10, max_tot=4096)
    m_b3_lit = AdaptiveModel(256, step=12, max_tot=4096)
    bm_b0 = BlendedByteModel()
    m_top2 = [AdaptiveModel(4, step=8, max_tot=4096) for _ in range(4)]
    ic_v = SignedIntCoder(n_ctx=4)

    cache_b3: list[int] = []
    w0, w1, w2, w3, w4 = wv

    for ch in chunks:
        nr = len(ch) // 4
        pb0 = pb3 = pb3_mode = ptop2 = 0
        v_hist: list[int] = []
        pm_v = 2
        for t in range(nr):
            b0, b1, b2, b3 = ch[4*t], ch[4*t + 1], ch[4*t + 2], ch[4*t + 3]
            v14 = ((b2 & 0x3F) << 8) | b1
            top2 = b2 >> 6

            if t == 0:
                m_b3_lit.encode(enc, b3)
                b3_mode = 5
            else:
                ctx3 = pb3_mode * 2 + (1 if pb0 == pb3 else 0)
                if b3 == pb0:
                    b3_mode = 0; m_b3_mode[ctx3].encode(enc, 0)
                elif b3 == pb3:
                    b3_mode = 1; m_b3_mode[ctx3].encode(enc, 1)
                elif b3 == ((pb3 + 1) & 255):
                    b3_mode = 2; m_b3_mode[ctx3].encode(enc, 2)
                elif b3 == ((pb3 + 2) & 255):
                    b3_mode = 3; m_b3_mode[ctx3].encode(enc, 3)
                elif b3 in cache_b3:
                    b3_mode = 4; m_b3_mode[ctx3].encode(enc, 4)
                    m_b3_cache.encode(enc, cache_b3.index(b3))
                else:
                    b3_mode = 5; m_b3_mode[ctx3].encode(enc, 5)
                    m_b3_lit.encode(enc, b3)
            _mtf_upd(cache_b3, b3, 16)

            bm_b0.encode(enc, pb0, b3, b0)
            _mtf_upd(cache_b3, b0, 16)

            if t == 0:
                pr_v = 2500
            elif t == 1:
                pr_v = v_hist[0]
            elif t == 2:
                pr_v = 2 * v_hist[1] - v_hist[0]
            elif t == 3:
                pr_v = (w0 * v_hist[2] + w1 * v_hist[1] + w2 * v_hist[0] + w3 * v_hist[0] + w4 * 1024 + 2048) >> 12
            else:
                pr_v = (w0 * v_hist[t - 1] + w1 * v_hist[t - 2] + w2 * v_hist[t - 3] + w3 * v_hist[t - 4] + w4 * 1024 + 2048) >> 12
            zv = ic_v.encode(enc, v14 - pr_v, pm_v)
            pm_v = min(3, zv.bit_length() >> 1)
            v_hist.append(v14)

            m_top2[ptop2].encode(enc, top2)
            pb0, pb3, pb3_mode, ptop2 = b0, b3, b3_mode, top2

    return hdr + enc.finish()


def decode_rec4_pool(blob: bytes, lengths: list[int]) -> list[bytes]:
    if not lengths:
        return []
    w0, w1, w2, w3, w4 = struct.unpack_from("<5i", blob, 0)
    dec = ArithDecoder(memoryview(blob)[20:])
    m_b3_mode = [AdaptiveModel(6, step=12, max_tot=4096) for _ in range(12)]
    m_b3_cache = AdaptiveModel(16, step=10, max_tot=4096)
    m_b3_lit = AdaptiveModel(256, step=12, max_tot=4096)
    bm_b0 = BlendedByteModel()
    m_top2 = [AdaptiveModel(4, step=8, max_tot=4096) for _ in range(4)]
    ic_v = SignedIntCoder(n_ctx=4)

    cache_b3: list[int] = []
    out_chunks: list[bytes] = []

    for blen in lengths:
        nr = blen // 4
        out = bytearray(blen)
        pb0 = pb3 = pb3_mode = ptop2 = 0
        v_hist: list[int] = []
        pm_v = 2
        for t in range(nr):
            if t == 0:
                b3 = m_b3_lit.decode(dec)
                b3_mode = 5
            else:
                ctx3 = pb3_mode * 2 + (1 if pb0 == pb3 else 0)
                b3_mode = m_b3_mode[ctx3].decode(dec)
                if b3_mode == 0:
                    b3 = pb0
                elif b3_mode == 1:
                    b3 = pb3
                elif b3_mode == 2:
                    b3 = (pb3 + 1) & 255
                elif b3_mode == 3:
                    b3 = (pb3 + 2) & 255
                elif b3_mode == 4:
                    b3 = cache_b3[m_b3_cache.decode(dec)]
                else:
                    b3 = m_b3_lit.decode(dec)
            _mtf_upd(cache_b3, b3, 16)

            b0 = bm_b0.decode(dec, pb0, b3)
            _mtf_upd(cache_b3, b0, 16)

            if t == 0:
                pr_v = 2500
            elif t == 1:
                pr_v = v_hist[0]
            elif t == 2:
                pr_v = 2 * v_hist[1] - v_hist[0]
            elif t == 3:
                pr_v = (w0 * v_hist[2] + w1 * v_hist[1] + w2 * v_hist[0] + w3 * v_hist[0] + w4 * 1024 + 2048) >> 12
            else:
                pr_v = (w0 * v_hist[t - 1] + w1 * v_hist[t - 2] + w2 * v_hist[t - 3] + w3 * v_hist[t - 4] + w4 * 1024 + 2048) >> 12
            rv, zv = ic_v.decode(dec, pm_v)
            v14 = pr_v + rv
            pm_v = min(3, zv.bit_length() >> 1)
            v_hist.append(v14)

            top2 = m_top2[ptop2].decode(dec)

            out[4*t] = b0
            out[4*t + 1] = v14 & 0xFF
            out[4*t + 2] = ((top2 & 3) << 6) | ((v14 >> 8) & 0x3F)
            out[4*t + 3] = b3
            pb0, pb3, pb3_mode, ptop2 = b0, b3, b3_mode, top2
        out_chunks.append(bytes(out))
    return out_chunks


# --- Codec 4: SPARSE (Bit-Level BWT + Multi-Timescale Context Binary Arith) ---
def _bytes_to_bits(data: bytes) -> bytearray:
    out = bytearray(len(data) * 8)
    idx = 0
    for b in data:
        out[idx] = (b >> 7) & 1; out[idx+1] = (b >> 6) & 1; out[idx+2] = (b >> 5) & 1; out[idx+3] = (b >> 4) & 1
        out[idx+4] = (b >> 3) & 1; out[idx+5] = (b >> 2) & 1; out[idx+6] = (b >> 1) & 1; out[idx+7] = b & 1
        idx += 8
    return out


def _bits_to_bytes(bits: bytearray) -> bytes:
    n = len(bits) // 8
    out = bytearray(n)
    idx = 0
    for i in range(n):
        out[i] = ((bits[idx] << 7) | (bits[idx+1] << 6) | (bits[idx+2] << 5) | (bits[idx+3] << 4) |
                  (bits[idx+4] << 3) | (bits[idx+5] << 2) | (bits[idx+6] << 1) | bits[idx+7])
        idx += 8
    return bytes(out)


def _bit_bwt_fwd(bits: bytes) -> tuple[bytearray, int]:
    n = len(bits)
    if n <= 1:
        return bytearray(bits), 0
    s2 = bits + bits
    order = sorted(range(n), key=lambda i: s2[i:i + 64])
    k = 0
    while k < n - 1:
        if s2[order[k]:order[k] + 64] == s2[order[k + 1]:order[k + 1] + 64]:
            end = k + 2
            while end < n and s2[order[k]:order[k] + 64] == s2[order[end]:order[end] + 64]:
                end += 1
            order[k:end] = sorted(order[k:end], key=lambda i: s2[i:i + n])
            k = end
        else:
            k += 1
    bwt = bytearray(n)
    primary = 0
    for rank, idx in enumerate(order):
        if idx == 0:
            primary = rank
            bwt[rank] = bits[n - 1]
        else:
            bwt[rank] = bits[idx - 1]
    return bwt, primary


def _bit_bwt_inv(bwt: bytearray, primary: int) -> bytearray:
    n = len(bwt)
    if n <= 1:
        return bytearray(bwt)
    c0 = bwt.count(0)
    lf = array("I", [0]) * n
    p0, p1 = 0, c0
    for i, b in enumerate(bwt):
        if b == 0:
            lf[i] = p0; p0 += 1
        else:
            lf[i] = p1; p1 += 1
    out = bytearray(n)
    row = primary
    for pos in range(n - 1, -1, -1):
        b = bwt[row]
        out[pos] = b
        row = lf[row]
    return out


def encode_sparse_pool(chunks: list[bytes]) -> bytes:
    if not chunks:
        return b""
    bits = bytes(_bytes_to_bits(b"".join(chunks)))
    bwt, primary = _bit_bwt_fwd(bits)
    enc = ArithEncoder()
    p_f = p_m = p_s = 10240
    p_c = [10240] * 16
    ctx = 0
    for b in bwt:
        p = (p_f * 2 + p_m * 3 + p_s * 2 + p_c[ctx]) >> 3
        p = 16 if p < 16 else (32752 if p > 32752 else p)
        enc.encode_bin(b, p)
        tgt = 32768 if b else 0
        p_f += (tgt - p_f) >> 4
        p_m += (tgt - p_m) >> 5
        p_s += (tgt - p_s) >> 7
        p_c[ctx] += (tgt - p_c[ctx]) >> 5
        ctx = ((ctx << 1) | b) & 15
    return struct.pack("<I", primary) + enc.finish()


def decode_sparse_pool(blob: bytes, lengths: list[int]) -> list[bytes]:
    if not lengths:
        return []
    primary = struct.unpack_from("<I", blob, 0)[0]
    nbits = sum(lengths) * 8
    dec = ArithDecoder(memoryview(blob)[4:])
    bwt = bytearray(nbits)
    p_f = p_m = p_s = 10240
    p_c = [10240] * 16
    ctx = 0
    for i in range(nbits):
        p = (p_f * 2 + p_m * 3 + p_s * 2 + p_c[ctx]) >> 3
        p = 16 if p < 16 else (32752 if p > 32752 else p)
        b = dec.decode_bin(p)
        bwt[i] = b
        tgt = 32768 if b else 0
        p_f += (tgt - p_f) >> 4
        p_m += (tgt - p_m) >> 5
        p_s += (tgt - p_s) >> 7
        p_c[ctx] += (tgt - p_c[ctx]) >> 5
        ctx = ((ctx << 1) | b) & 15
    joined = _bits_to_bytes(_bit_bwt_inv(bwt, primary))
    out: list[bytes] = []
    pos = 0
    for L in lengths:
        out.append(joined[pos:pos + L])
        pos += L
    return out


def _lzma_c(data: bytes) -> bytes:
    if not data:
        return b""
    return lzma.compress(data, format=lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "preset": 6, "dict_size": 1 << 20}])


def _lzma_d(blob: bytes) -> bytes:
    if not blob:
        return b""
    return lzma.decompress(blob, format=lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "preset": 6, "dict_size": 1 << 20}])


def encode(data: bytes) -> bytes:
    data = bytes(data)
    n = len(data)
    if n < 256:
        return MAGIC + b"\x00" + _lzma_c(data)
    segs = segment_stream(data)
    pools: dict[int, list[bytes]] = {m: [] for m in range(5)}
    for m, s0, s1 in segs:
        pools[m].append(data[s0:s1])
    payloads = (
        _lzma_c(b"".join(pools[MODE_RAW])),
        encode_be3ch_pool(pools[MODE_BE3CH]),
        encode_be2d_pool(pools[MODE_BE2D]),
        encode_rec4_pool(pools[MODE_REC4]),
        encode_sparse_pool(pools[MODE_SPARSE]),
    )
    out = bytearray(MAGIC)
    out.append(1)
    out.extend(struct.pack("<IH", n, len(segs)))
    for m, s0, s1 in segs:
        L = s1 - s0
        out.append(m)
        while L >= 0x80:
            out.append((L & 0x7F) | 0x80)
            L >>= 7
        out.append(L)
    for p in payloads:
        out.extend(struct.pack("<I", len(p)))
        out.extend(p)
    fb = MAGIC + b"\x00" + _lzma_c(data)
    return fb if len(fb) < len(out) else bytes(out)


def decode(blob: bytes) -> bytes:
    mv = memoryview(blob)
    if len(mv) < 5 or bytes(mv[:4]) != MAGIC:
        raise ValueError("Invalid APEX-A1 header")
    ver = mv[4]
    if ver == 0:
        return _lzma_d(bytes(mv[5:]))
    if ver != 1:
        raise ValueError(f"Unsupported version {ver}")
    n_total, n_segs = struct.unpack_from("<IH", mv, 5)
    pos = 11
    segs: list[tuple[int, int]] = []
    lens: dict[int, list[int]] = {m: [] for m in range(5)}
    for _ in range(n_segs):
        m = mv[pos]; pos += 1
        L = sh = 0
        while True:
            b = mv[pos]; pos += 1
            L |= (b & 0x7F) << sh
            if (b & 0x80) == 0:
                break
            sh += 7
        segs.append((m, L))
        lens[m].append(L)
    payloads: list[bytes] = []
    for _ in range(5):
        pl = struct.unpack_from("<I", mv, pos)[0]; pos += 4
        payloads.append(bytes(mv[pos:pos + pl])); pos += pl
    raw_j = _lzma_d(payloads[0])
    raw_c, rp = [], 0
    for L in lens[MODE_RAW]:
        raw_c.append(raw_j[rp:rp + L]); rp += L
    dec_pools = {
        MODE_RAW: raw_c,
        MODE_BE3CH: decode_be3ch_pool(payloads[1], lens[MODE_BE3CH]),
        MODE_BE2D: decode_be2d_pool(payloads[2], lens[MODE_BE2D]),
        MODE_REC4: decode_rec4_pool(payloads[3], lens[MODE_REC4]),
        MODE_SPARSE: decode_sparse_pool(payloads[4], lens[MODE_SPARSE]),
    }
    cur = {m: 0 for m in range(5)}
    out = bytearray()
    for m, _L in segs:
        idx = cur[m]
        out.extend(dec_pools[m][idx])
        cur[m] = idx + 1
    if len(out) != n_total:
        raise ValueError("Length mismatch")
    return bytes(out)
