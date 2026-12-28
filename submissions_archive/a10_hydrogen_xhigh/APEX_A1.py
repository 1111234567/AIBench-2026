"""Lossless structured stream codec for APEX-A1 (pure Python stdlib, Low-IL safe)."""

from __future__ import annotations

import bz2
import lzma
import math
import struct
import zlib

_LZMA_FILTERS = [{"id": lzma.FILTER_LZMA2, "preset": 9, "dict_size": 1 << 20}]
_TOP = 1 << 24
_BOT = 1 << 16


def _bl(x: int) -> int:
    return (abs(x) * 2).bit_length() + 1


def _zz_enc(x: int) -> int:
    return (x << 1) if x >= 0 else ((-x << 1) - 1)


def _zz_dec(u: int) -> int:
    return (u >> 1) if (u & 1) == 0 else -((u + 1) >> 1)


class _RangeEnc:
    __slots__ = ("low", "rng", "out")

    def __init__(self) -> None:
        self.low = 0
        self.rng = 0xFFFFFFFF
        self.out = bytearray()

    def _norm(self) -> None:
        while (self.low ^ (self.low + self.rng - 1)) < _TOP or self.rng < _BOT:
            if (self.low ^ (self.low + self.rng - 1)) >= _TOP and self.rng < _BOT:
                self.rng = -self.low & (_BOT - 1)
            self.out.append((self.low >> 24) & 0xFF)
            self.low = (self.low << 8) & 0xFFFFFFFF
            self.rng = (self.rng << 8) & 0xFFFFFFFF

    def encode_sym(self, sym: int, freqs: list[int], tot: int) -> None:
        cum = 0
        for i in range(sym):
            cum += freqs[i]
        r = self.rng // tot
        self.low += cum * r
        if sym == len(freqs) - 1:
            self.rng -= cum * r
        else:
            self.rng = freqs[sym] * r
        self._norm()

    def encode_bits(self, val: int, nbits: int) -> None:
        for shift in range(nbits - 1, -1, -1):
            b = (val >> shift) & 1
            r = self.rng >> 1
            if b:
                self.low += r
                self.rng -= r
            else:
                self.rng = r
            self._norm()

    def encode_bin(self, bit: int, c0: int, tot: int) -> None:
        r = (self.rng // tot) * c0
        if bit == 0:
            self.rng = r
        else:
            self.low += r
            self.rng -= r
        self._norm()

    def finish(self) -> bytes:
        for _ in range(4):
            self.out.append((self.low >> 24) & 0xFF)
            self.low = (self.low << 8) & 0xFFFFFFFF
        return bytes(self.out)


class _RangeDec:
    __slots__ = ("low", "rng", "code", "buf", "pos")

    def __init__(self, data: bytes) -> None:
        self.low = 0
        self.rng = 0xFFFFFFFF
        self.buf = data
        self.pos = 0
        self.code = 0
        for _ in range(4):
            self.code = ((self.code << 8) | self._rb()) & 0xFFFFFFFF

    def _rb(self) -> int:
        if self.pos < len(self.buf):
            b = self.buf[self.pos]
            self.pos += 1
            return b
        return 0

    def _norm(self) -> None:
        while (self.low ^ (self.low + self.rng - 1)) < _TOP or self.rng < _BOT:
            if (self.low ^ (self.low + self.rng - 1)) >= _TOP and self.rng < _BOT:
                self.rng = -self.low & (_BOT - 1)
            self.code = ((self.code << 8) | self._rb()) & 0xFFFFFFFF
            self.low = (self.low << 8) & 0xFFFFFFFF
            self.rng = (self.rng << 8) & 0xFFFFFFFF

    def decode_sym(self, freqs: list[int], tot: int) -> int:
        r = self.rng // tot
        val = min(tot - 1, (self.code - self.low) // r)
        cum = 0
        sym = 0
        k = len(freqs)
        while sym < k - 1:
            f = freqs[sym]
            if cum + f > val:
                break
            cum += f
            sym += 1
        self.low += cum * r
        if sym == k - 1:
            self.rng -= cum * r
        else:
            self.rng = freqs[sym] * r
        self._norm()
        return sym

    def decode_bits(self, nbits: int) -> int:
        v = 0
        for _ in range(nbits):
            r = self.rng >> 1
            if self.code - self.low >= r:
                self.low += r
                self.rng -= r
                v = (v << 1) | 1
            else:
                self.rng = r
                v <<= 1
            self._norm()
        return v

    def decode_bin(self, c0: int, tot: int) -> int:
        r = (self.rng // tot) * c0
        if self.code - self.low < r:
            self.rng = r
            self._norm()
            return 0
        self.low += r
        self.rng -= r
        self._norm()
        return 1


def _rc_enc_ints(vals: list[int]) -> bytes:
    enc = _RangeEnc()
    # Two-context adaptive table: prev small (0..15) vs large (>=16) captures local variance clustering!
    freqs = [[1] * 45, [1] * 45]
    tots = [45, 45]
    ctx = 0
    for r in vals:
        u = _zz_enc(r)
        f = freqs[ctx]
        t = tots[ctx]
        if u < 32:
            enc.encode_sym(u, f, t)
            f[u] += 8
        else:
            k = u.bit_length() - 1
            if k >= 17:
                enc.encode_sym(44, f, t)
                enc.encode_bits(u, 20)
                f[44] += 8
            else:
                sym = 27 + k
                enc.encode_sym(sym, f, t)
                enc.encode_bits(u - (1 << k), k)
                f[sym] += 8
        tots[ctx] = t + 8
        if tots[ctx] > 16384:
            s = 0
            for i in range(45):
                f[i] = (f[i] + 1) >> 1
                s += f[i]
            tots[ctx] = s
        ctx = 0 if u < 16 else 1
    return enc.finish()


def _rc_dec_ints(blob: bytes, count: int) -> list[int]:
    dec = _RangeDec(blob)
    freqs = [[1] * 45, [1] * 45]
    tots = [45, 45]
    ctx = 0
    out = [0] * count
    for idx in range(count):
        f = freqs[ctx]
        t = tots[ctx]
        sym = dec.decode_sym(f, t)
        f[sym] += 8
        tots[ctx] = t + 8
        if sym < 32:
            u = sym
        elif sym < 44:
            k = sym - 27
            u = (1 << k) | dec.decode_bits(k)
        else:
            u = dec.decode_bits(20)
        out[idx] = _zz_dec(u)
        if tots[ctx] > 16384:
            s = 0
            for i in range(45):
                f[i] = (f[i] + 1) >> 1
                s += f[i]
            tots[ctx] = s
        ctx = 0 if u < 16 else 1
    return out


def _rc_enc_bytes_o1(bs: bytes) -> bytes:
    enc = _RangeEnc()
    f_hi = [[1] * 16 for _ in range(256)]
    t_hi = [16] * 256
    f_lo = [[1] * 16 for _ in range(4096)]
    t_lo = [16] * 4096
    prev = 0
    for b in bs:
        hi = b >> 4
        lo = b & 15
        enc.encode_sym(hi, f_hi[prev], t_hi[prev])
        f_hi[prev][hi] += 12
        t_hi[prev] += 12
        if t_hi[prev] > 8192:
            s = 0
            fh = f_hi[prev]
            for i in range(16):
                fh[i] = (fh[i] + 1) >> 1
                s += fh[i]
            t_hi[prev] = s
        ctx = (prev << 4) | hi
        enc.encode_sym(lo, f_lo[ctx], t_lo[ctx])
        f_lo[ctx][lo] += 12
        t_lo[ctx] += 12
        if t_lo[ctx] > 8192:
            s = 0
            fl = f_lo[ctx]
            for i in range(16):
                fl[i] = (fl[i] + 1) >> 1
                s += fl[i]
            t_lo[ctx] = s
        prev = b
    return enc.finish()


def _rc_dec_bytes_o1(blob: bytes, count: int) -> bytes:
    dec = _RangeDec(blob)
    f_hi = [[1] * 16 for _ in range(256)]
    t_hi = [16] * 256
    f_lo = [[1] * 16 for _ in range(4096)]
    t_lo = [16] * 4096
    prev = 0
    out = bytearray(count)
    for idx in range(count):
        hi = dec.decode_sym(f_hi[prev], t_hi[prev])
        f_hi[prev][hi] += 12
        t_hi[prev] += 12
        if t_hi[prev] > 8192:
            s = 0
            fh = f_hi[prev]
            for i in range(16):
                fh[i] = (fh[i] + 1) >> 1
                s += fh[i]
            t_hi[prev] = s
        ctx = (prev << 4) | hi
        lo = dec.decode_sym(f_lo[ctx], t_lo[ctx])
        f_lo[ctx][lo] += 12
        t_lo[ctx] += 12
        if t_lo[ctx] > 8192:
            s = 0
            fl = f_lo[ctx]
            for i in range(16):
                fl[i] = (fl[i] + 1) >> 1
                s += fl[i]
            t_lo[ctx] = s
        b = (hi << 4) | lo
        out[idx] = b
        prev = b
    return bytes(out)


def _rc_enc_2bit_o3(syms: bytes) -> bytes:
    enc = _RangeEnc()
    freqs = [[1] * 4 for _ in range(64)]
    tots = [4] * 64
    ctx = 0
    for s in syms:
        f = freqs[ctx]
        enc.encode_sym(s, f, tots[ctx])
        f[s] += 8
        tots[ctx] += 8
        if tots[ctx] > 4096:
            tot = 0
            for i in range(4):
                f[i] = (f[i] + 1) >> 1
                tot += f[i]
            tots[ctx] = tot
        ctx = ((ctx << 2) | s) & 63
    return enc.finish()


def _rc_dec_2bit_o3(blob: bytes, count: int) -> bytes:
    dec = _RangeDec(blob)
    freqs = [[1] * 4 for _ in range(64)]
    tots = [4] * 64
    ctx = 0
    out = bytearray(count)
    for idx in range(count):
        f = freqs[ctx]
        s = dec.decode_sym(f, tots[ctx])
        f[s] += 8
        tots[ctx] += 8
        if tots[ctx] > 4096:
            tot = 0
            for i in range(4):
                f[i] = (f[i] + 1) >> 1
                tot += f[i]
            tots[ctx] = tot
        out[idx] = s
        ctx = ((ctx << 2) | s) & 63
    return bytes(out)


def _rc_enc_bits_o10(bs: bytes) -> bytes:
    enc = _RangeEnc()
    c0 = [1] * 1024
    tot = [2] * 1024
    ctx = 0
    for byte in bs:
        for sh in range(7, -1, -1):
            b = (byte >> sh) & 1
            enc.encode_bin(b, c0[ctx], tot[ctx])
            if b == 0:
                c0[ctx] += 4
            tot[ctx] += 4
            if tot[ctx] > 2048:
                c0[ctx] = (c0[ctx] + 1) >> 1
                tot[ctx] = max(c0[ctx] + 1, (tot[ctx] + 1) >> 1)
            ctx = ((ctx << 1) | b) & 1023
    return enc.finish()


def _rc_dec_bits_o10(blob: bytes, nbytes: int) -> bytes:
    dec = _RangeDec(blob)
    c0 = [1] * 1024
    tot = [2] * 1024
    ctx = 0
    out = bytearray(nbytes)
    for idx in range(nbytes):
        val = 0
        for _ in range(8):
            b = dec.decode_bin(c0[ctx], tot[ctx])
            val = (val << 1) | b
            if b == 0:
                c0[ctx] += 4
            tot[ctx] += 4
            if tot[ctx] > 2048:
                c0[ctx] = (c0[ctx] + 1) >> 1
                tot[ctx] = max(c0[ctx] + 1, (tot[ctx] + 1) >> 1)
            ctx = ((ctx << 1) | b) & 1023
        out[idx] = val
    return bytes(out)


def _lz_comp(bs: bytes) -> bytes:
    return lzma.compress(bs, format=lzma.FORMAT_RAW, filters=_LZMA_FILTERS)


def _lz_decomp(bs: bytes) -> bytes:
    return lzma.decompress(bs, format=lzma.FORMAT_RAW, filters=_LZMA_FILTERS)


def _mtf_enc(bs: bytes) -> bytes:
    tbl = list(range(256))
    out = bytearray(len(bs))
    for i, b in enumerate(bs):
        pos = tbl.index(b)
        out[i] = pos
        if pos:
            del tbl[pos]
            tbl.insert(0, b)
    return bytes(out)


def _mtf_dec(bs: bytes) -> bytes:
    tbl = list(range(256))
    out = bytearray(len(bs))
    for i, pos in enumerate(bs):
        b = tbl[pos]
        out[i] = b
        if pos:
            del tbl[pos]
            tbl.insert(0, b)
    return bytes(out)


def _pack_bytes(bs: bytes, allow_o1: bool = False, allow_bits: bool = False) -> bytes:
    if not bs:
        return b"\xff"
    cands = [(0, bs), (1, _lz_comp(bs)), (2, zlib.compress(bs, 9)), (3, bz2.compress(bs, 9))]
    if allow_o1 and len(bs) >= 64:
        cands.append((4, _rc_enc_bytes_o1(bs)))
        cands.append((6, _lz_comp(_mtf_enc(bs))))
    if allow_bits and len(bs) >= 64:
        cands.append((5, _rc_enc_bits_o10(bs)))
    mid, payload = min(cands, key=lambda kv: len(kv[1]))
    return bytes([mid]) + struct.pack("<II", len(bs), len(payload)) + payload


def _unpack_bytes(buf: bytes, off: int) -> tuple[bytes, int]:
    mid = buf[off]
    if mid == 0xFF:
        return b"", off + 1
    orig_len, pay_len = struct.unpack_from("<II", buf, off + 1)
    pay = buf[off + 9 : off + 9 + pay_len]
    nxt = off + 9 + pay_len
    if mid == 0:
        return pay, nxt
    if mid == 1:
        return _lz_decomp(pay), nxt
    if mid == 2:
        return zlib.decompress(pay), nxt
    if mid == 3:
        return bz2.decompress(pay), nxt
    if mid == 4:
        return _rc_dec_bytes_o1(pay, orig_len), nxt
    if mid == 6:
        return _mtf_dec(_lz_decomp(pay)), nxt
    return _rc_dec_bits_o10(pay, orig_len), nxt


def _pack_ints(vals: list[int]) -> bytes:
    if not vals:
        return struct.pack("<BII", 0, 0, 0)
    # Candidate 0: custom adaptive 2-ctx range coder
    rc_blob = _rc_enc_ints(vals)
    # Candidate 1: zigzag uint32 byte-transposed (lo, mid) -> LZMA2
    lo = bytearray(len(vals))
    hi = bytearray(len(vals))
    big = bytearray()
    for i, r in enumerate(vals):
        u = _zz_enc(r)
        lo[i] = u & 0xFF
        hi[i] = (u >> 8) & 0xFF
        if u >= 65536:
            big.extend(struct.pack("<II", i, u >> 16))
    lz_raw = bytes(lo) + bytes(hi) + struct.pack("<I", len(big) // 8) + bytes(big)
    lz_blob = _lz_comp(lz_raw)
    if len(rc_blob) <= len(lz_blob):
        return struct.pack("<BII", 1, len(vals), len(rc_blob)) + rc_blob
    return struct.pack("<BII", 2, len(vals), len(lz_blob)) + lz_blob


def _unpack_ints(buf: bytes, off: int) -> tuple[list[int], int]:
    mid, count, pay_len = struct.unpack_from("<BII", buf, off)
    pay = buf[off + 9 : off + 9 + pay_len]
    nxt = off + 9 + pay_len
    if mid == 0:
        return [], nxt
    if mid == 1:
        return _rc_dec_ints(pay, count), nxt
    raw = _lz_decomp(pay)
    lo = raw[:count]
    hi = raw[count : 2 * count]
    n_big = struct.unpack_from("<I", raw, 2 * count)[0]
    vals = [0] * count
    for i in range(count):
        vals[i] = lo[i] | (hi[i] << 8)
    pos = 2 * count + 4
    for _ in range(n_big):
        idx, top = struct.unpack_from("<II", raw, pos)
        pos += 8
        vals[idx] |= top << 16
    return [_zz_dec(u) for u in vals], nxt


def _solve_ridge_q8(X_rows: list[tuple[int, ...]], y_vals: list[int], reg: float = 1e-2) -> list[int]:
    d = len(X_rows[0])
    n = len(X_rows)
    if n <= d + 2:
        return [0] * d
    A = [[0.0] * (d + 1) for _ in range(d)]
    for i in range(d):
        A[i][i] = reg * n
    for row, y in zip(X_rows, y_vals):
        yf = float(y)
        for i in range(d):
            ri = float(row[i])
            Ai = A[i]
            Ai[d] += ri * yf
            for j in range(i, d):
                Ai[j] += ri * float(row[j])
    for i in range(d):
        for j in range(i):
            A[i][j] = A[j][i]
    for col in range(d):
        piv = max(range(col, d), key=lambda r: abs(A[r][col]))
        A[col], A[piv] = A[piv], A[col]
        div = A[col][col]
        if abs(div) < 1e-12:
            return [0] * d
        inv = 1.0 / div
        for j in range(col, d + 1):
            A[col][j] *= inv
        for r in range(d):
            if r != col and A[r][col] != 0.0:
                f = A[r][col]
                for j in range(col, d + 1):
                    A[r][j] -= f * A[col][j]
    return [max(-32768, min(32767, int(round(A[i][d] * 256.0)))) for i in range(d)]


def _segment_stream(data: bytes) -> list[list[int]]:
    n = len(data)
    step = 16
    m = n // step

    def atom_costs(pos: int) -> list[float]:
        costs = [128.0] * 14
        end_w = min(n, pos + 32)
        win = data[pos:end_w]
        wlen = len(win)
        for al in (0, 1):
            cnt = (wlen - al) // 2
            if cnt >= 10:
                be = struct.unpack_from(f">{cnt}h", win, al)
                le = struct.unpack_from(f"<{cnt}h", win, al)
                if max(abs(x) for x in be) < 16000:
                    d1 = sum(_bl(be[i] - be[i - 1]) for i in range(1, cnt)) / (cnt - 1)
                    d3 = sum(_bl(be[i] - be[i - 3]) for i in range(3, cnt)) / (cnt - 3)
                    costs[0 + al] = d3 * 8.0 + 0.5
                    costs[4 + al] = d1 * 8.0
                if max(abs(x) for x in le) < 16000:
                    d1 = sum(_bl(le[i] - le[i - 1]) for i in range(1, cnt)) / (cnt - 1)
                    d3 = sum(_bl(le[i] - le[i - 3]) for i in range(3, cnt)) / (cnt - 3)
                    costs[2 + al] = d3 * 8.0 + 0.5
                    costs[6 + al] = d1 * 8.0
        for al in range(4):
            cnt = (wlen - al) // 4
            if cnt >= 6:
                b = win[al : al + cnt * 4]
                r0 = b[0::4]
                r1 = b[1::4]
                r2 = b[2::4]
                r3 = b[3::4]
                v14 = [((r2[i] & 0x3F) << 8) | r1[i] for i in range(cnt)]
                dv = sum(_bl(v14[i] - v14[i - 1]) for i in range(1, cnt)) / (cnt - 1)
                r3m = sum(1 for i in range(1, cnt) if r3[i] == r0[i - 1]) / (cnt - 1)
                r3_err = sum(min((r3[i] - r0[i - 1]) & 0xFF, (r0[i - 1] - r3[i]) & 0xFF) for i in range(1, cnt)) / (cnt - 1)
                if r3m > 0.2 or r3_err < 25.0 or dv < 9.5:
                    b_rec = dv + 2.0 + 4.8 + (1.2 if r3m > 0.3 else 4.5) * (1.0 - r3m) + 1.0 * r3m
                    if r3m < 0.15 and dv > 10.5:
                        b_rec = 34.0
                    costs[8 + al] = b_rec * 4.0
        chunk = data[pos : pos + step]
        pop = sum(b.bit_count() for b in chunk) / (step * 8.0)
        if 0.01 < pop < 0.44:
            h = -(pop * math.log2(pop) + (1.0 - pop) * math.log2(1.0 - pop))
            costs[12] = h * step * 8.0 * 0.94
        costs[13] = step * 7.6
        return costs

    pen = 110.0
    dp = [0.0] * 14
    back = []
    for idx in range(m):
        c = atom_costs(idx * step)
        best_p = min(dp)
        best_ps = dp.index(best_p)
        ndp = [0.0] * 14
        brow = [0] * 14
        for s in range(14):
            if dp[s] <= best_p + pen:
                ndp[s] = dp[s] + c[s]
                brow[s] = s
            else:
                ndp[s] = best_p + pen + c[s]
                brow[s] = best_ps
        dp = ndp
        back.append(brow)

    states = [0] * m
    cur = dp.index(min(dp))
    for idx in range(m - 1, -1, -1):
        states[idx] = cur
        cur = back[idx][cur]

    segs: list[list[int]] = []
    for idx, st in enumerate(states):
        s, e = idx * step, min(n, (idx + 1) * step)
        if segs and segs[-1][2] == st:
            segs[-1][1] = e
        else:
            segs.append([s, e, st])
    if segs[-1][1] < n:
        segs[-1][1] = n

    def refine_score(s: int, e: int, st: int) -> float:
        if st <= 7:
            al = st & 1
            s0 = s + ((al - s) & 1)
            cnt = (e - s0) // 2
            if cnt < 4:
                return (e - s) * 8.0
            fmt = f">{cnt}h" if st in (0, 1, 4, 5) else f"<{cnt}h"
            vals = struct.unpack_from(fmt, data, s0)
            if max(abs(x) for x in vals) > 20000:
                return (e - s) * 9.0
            sp_st = 3 if st <= 3 else 1
            if cnt <= sp_st:
                return (e - s) * 8.0
            return sum(_bl(vals[i] - vals[i - sp_st]) for i in range(sp_st, cnt)) + (e - s - cnt * 2) * 8.0
        if st <= 11:
            al = st - 8
            s0 = s + ((al - s) & 3)
            cnt = (e - s0) // 4
            if cnt < 3:
                return (e - s) * 8.0
            b = data[s0 : s0 + cnt * 4]
            r0 = b[0::4]; r1 = b[1::4]; r2 = b[2::4]; r3 = b[3::4]
            v14 = [((r2[i] & 0x3F) << 8) | r1[i] for i in range(cnt)]
            sc = 0.0
            for i in range(1, cnt):
                sc += _bl(v14[i] - v14[i - 1]) + 2.0 + 5.0 + (1.0 if r3[i] == r0[i - 1] else 7.0)
            return sc + (e - s - cnt * 4) * 8.0
        if st == 12:
            chunk = data[s:e]
            if not chunk:
                return 0.0
            pop = max(1, min(len(chunk) * 8 - 1, sum(b.bit_count() for b in chunk))) / (len(chunk) * 8.0)
            return -(pop * math.log2(pop) + (1.0 - pop) * math.log2(1.0 - pop)) * len(chunk) * 8.0 * 0.94
        return (e - s) * 7.6

    for k in range(len(segs) - 1):
        s1, e1, st1 = segs[k]
        s2, e2, st2 = segs[k + 1]
        b0 = e1
        lo = max(s1 + 16, b0 - 20)
        hi = min(e2 - 16, b0 + 20)
        if lo < hi:
            best_b = b0
            best_c = 1e18
            for bc in range(lo, hi + 1):
                c = refine_score(max(s1, bc - 32), bc, st1) + refine_score(bc, min(e2, bc + 32), st2)
                if c < best_c:
                    best_c = c
                    best_b = bc
            segs[k][1] = best_b
            segs[k + 1][0] = best_b
    return segs


def _fit_and_res_3ch(vals: tuple[int, ...], n_frames: int) -> tuple[int, list[list[int]], list[int], list[int]]:
    # Test cand 0 (lag2) vs cand 1 (lag16 if n_frames >= 48)
    c0 = [vals[3 * t] for t in range(n_frames)]
    c1 = [vals[3 * t + 1] for t in range(n_frames)]
    c2 = [vals[3 * t + 2] for t in range(n_frames)]
    best = None
    cands = [0, 1] if n_frames >= 48 else [0]
    for mode in cands:
        st_f = 16 if mode == 1 else 2
        X0 = [
            (c0[t - 1], c0[t - 2]) if mode == 0 else (c0[t - 1], c0[t - 2], c0[t - 16], c0[t - 15])
            for t in range(st_f, n_frames)
        ]
        X1 = [
            (c1[t - 1], c1[t - 2], c0[t], c0[t - 1])
            if mode == 0
            else (c1[t - 1], c1[t - 2], c0[t], c0[t - 1], c1[t - 16], c1[t - 15])
            for t in range(st_f, n_frames)
        ]
        X2 = [
            (c2[t - 1], c2[t - 2], c1[t], c0[t], c1[t - 1])
            if mode == 0
            else (c2[t - 1], c2[t - 2], c1[t], c0[t], c1[t - 1], c2[t - 16], c2[t - 15])
            for t in range(st_f, n_frames)
        ]
        q0 = _solve_ridge_q8(X0, c0[st_f:])
        q1 = _solve_ridge_q8(X1, c1[st_f:])
        q2 = _solve_ridge_q8(X2, c2[st_f:])
        res = []
        cost = st_f * 48
        for idx, (r0, r1, r2) in enumerate(zip(X0, X1, X2)):
            t = st_f + idx
            p0 = (sum(a * b for a, b in zip(q0, r0)) + 128) >> 8
            p1 = (sum(a * b for a, b in zip(q1, r1)) + 128) >> 8
            p2 = (sum(a * b for a, b in zip(q2, r2)) + 128) >> 8
            e0 = c0[t] - p0
            e1 = c1[t] - p1
            e2 = c2[t] - p2
            res.extend((e0, e1, e2))
            cost += _bl(e0) + _bl(e1) + _bl(e2)
        if best is None or cost < best[0]:
            best = (cost, mode, [q0, q1, q2], list(vals[: 3 * st_f]), res)
    return best[1], best[2], best[3], best[4]


def _fit_and_res_1ch(vals: tuple[int, ...]) -> tuple[int, list[int], list[int], list[int]]:
    n = len(vals)
    pats = [0] + ([1] if n >= 24 else []) + [w for w in (8, 12, 16, 24, 32, 48, 64, 66, 78) if n >= w + 16]
    best = None
    for pat in pats:
        st = 4 if pat == 0 else (8 if pat == 1 else max(4, pat + 1))
        if pat == 0:
            X = [(vals[t - 1], vals[t - 2], vals[t - 3], vals[t - 4]) for t in range(st, n)]
        elif pat == 1:
            X = [tuple(vals[t - j] for j in range(1, 9)) for t in range(st, n)]
        else:
            X = [(vals[t - 1], vals[t - pat], vals[t - pat - 1], vals[t - 2]) for t in range(st, n)]
        q = _solve_ridge_q8(X, list(vals[st:]))
        res = []
        cost = st * 16 + len(q) * 16
        for idx, row in enumerate(X):
            p = (sum(a * b for a, b in zip(q, row)) + 128) >> 8
            e = vals[st + idx] - p
            res.append(e)
            cost += _bl(e)
        if best is None or cost < best[0]:
            best = (cost, pat, q, list(vals[:st]), res)
    return best[1], best[2], best[3], best[4]


def _reconstruct_3ch(mode: int, qs: list[list[int]], seeds: list[int], res: list[int], n_frames: int) -> list[int]:
    st_f = 16 if mode == 1 else 2
    c0 = [seeds[3 * t] for t in range(st_f)] + [0] * (n_frames - st_f)
    c1 = [seeds[3 * t + 1] for t in range(st_f)] + [0] * (n_frames - st_f)
    c2 = [seeds[3 * t + 2] for t in range(st_f)] + [0] * (n_frames - st_f)
    q0, q1, q2 = qs
    for idx in range(n_frames - st_f):
        t = st_f + idx
        r0 = (c0[t - 1], c0[t - 2]) if mode == 0 else (c0[t - 1], c0[t - 2], c0[t - 16], c0[t - 15])
        p0 = (sum(a * b for a, b in zip(q0, r0)) + 128) >> 8
        c0[t] = p0 + res[3 * idx]
        r1 = (c1[t - 1], c1[t - 2], c0[t], c0[t - 1]) if mode == 0 else (c1[t - 1], c1[t - 2], c0[t], c0[t - 1], c1[t - 16], c1[t - 15])
        p1 = (sum(a * b for a, b in zip(q1, r1)) + 128) >> 8
        c1[t] = p1 + res[3 * idx + 1]
        r2 = (c2[t - 1], c2[t - 2], c1[t], c0[t], c1[t - 1]) if mode == 0 else (c2[t - 1], c2[t - 2], c1[t], c0[t], c1[t - 1], c2[t - 16], c2[t - 15])
        p2 = (sum(a * b for a, b in zip(q2, r2)) + 128) >> 8
        c2[t] = p2 + res[3 * idx + 2]
    out = [0] * (3 * n_frames)
    for t in range(n_frames):
        out[3 * t] = c0[t]
        out[3 * t + 1] = c1[t]
        out[3 * t + 2] = c2[t]
    return out


def _reconstruct_1ch(pat: int, q: list[int], seeds: list[int], res: list[int], n: int) -> list[int]:
    st = 4 if pat == 0 else (8 if pat == 1 else max(4, pat + 1))
    x = list(seeds) + [0] * (n - st)
    for idx in range(n - st):
        t = st + idx
        if pat == 0:
            row = (x[t - 1], x[t - 2], x[t - 3], x[t - 4])
        elif pat == 1:
            row = (x[t - 1], x[t - 2], x[t - 3], x[t - 4], x[t - 5], x[t - 6], x[t - 7], x[t - 8])
        else:
            row = (x[t - 1], x[t - pat], x[t - pat - 1], x[t - 2])
        p = (sum(a * b for a, b in zip(q, row)) + 128) >> 8
        x[t] = p + res[idx]
    return x


def _res_bucket(res: list[int]) -> int:
    if not res:
        return 0
    mad = sum(abs(x) for x in res) / len(res)
    if mad < 14.0:
        return 0
    if mad < 40.0:
        return 1
    if mad < 100.0:
        return 2
    return 3


def encode(data: bytes) -> bytes:
    n = len(data)
    if n < 64:
        return b"A1R" + data

    lz_full = _lz_comp(data)
    segs = _segment_stream(data)

    meta = bytearray()
    meta.extend(struct.pack("<H", len(segs)))
    pad_bytes = bytearray()
    seeds = []
    res_buckets = [[], [], [], []]
    r0_stream = bytearray()
    r3_stream = bytearray()
    r2h_stream = bytearray()
    sp_stream = bytearray()
    raw_stream = bytearray()

    for s, e, st in segs:
        seg_len = e - s
        if st <= 7 and seg_len >= 16:
            al = st & 1
            s0 = s + ((al - s) & 1)
            if st <= 3:
                cnt_f = (e - s0) // 6
                if cnt_f < 6:
                    meta.extend(struct.pack("<BH", 13, seg_len))
                    raw_stream.extend(data[s:e])
                    continue
                e0 = s0 + cnt_f * 6
                fmt = f">{cnt_f * 3}h" if st <= 1 else f"<{cnt_f * 3}h"
                vals = struct.unpack_from(fmt, data, s0)
                sub_m, qs, sd, res = _fit_and_res_3ch(vals, cnt_f)
                bid = _res_bucket(res)
                meta.extend(struct.pack("<BHBBB", st, seg_len, (s0 - s) | ((e - e0) << 4), sub_m, bid))
                for qvec in qs:
                    meta.extend(struct.pack(f"<{len(qvec)}h", *qvec))
                pad_bytes.extend(data[s:s0])
                pad_bytes.extend(data[e0:e])
                seeds.extend(sd)
                res_buckets[bid].extend(res)
            else:
                cnt = (e - s0) // 2
                if cnt < 10:
                    meta.extend(struct.pack("<BH", 13, seg_len))
                    raw_stream.extend(data[s:e])
                    continue
                e0 = s0 + cnt * 2
                fmt = f">{cnt}h" if st <= 5 else f"<{cnt}h"
                vals = struct.unpack_from(fmt, data, s0)
                pat, q, sd, res = _fit_and_res_1ch(vals)
                bid = _res_bucket(res)
                meta.extend(struct.pack("<BHBBB", st, seg_len, (s0 - s) | ((e - e0) << 4), pat, bid))
                meta.extend(struct.pack(f"<{len(q)}h", *q))
                pad_bytes.extend(data[s:s0])
                pad_bytes.extend(data[e0:e])
                seeds.extend(sd)
                res_buckets[bid].extend(res)
        elif 8 <= st <= 11 and seg_len >= 24:
            al = st - 8
            s0 = s + ((al - s) & 3)
            cnt = (e - s0) // 4
            if cnt < 6:
                meta.extend(struct.pack("<BH", 13, seg_len))
                raw_stream.extend(data[s:e])
                continue
            e0 = s0 + cnt * 4
            pad_bytes.extend(data[s:s0])
            pad_bytes.extend(data[e0:e])
            b = data[s0:e0]
            r0 = b[0::4]; r1 = b[1::4]; r2 = b[2::4]; r3 = b[3::4]
            pad_bytes.append(r3[0])
            r0_stream.extend(r0)
            for i in range(1, cnt):
                r3_stream.append((r3[i] - r0[i - 1]) & 0xFF)
            v14 = [((r2[i] & 0x3F) << 8) | r1[i] for i in range(cnt)]
            for i in range(cnt):
                r2h_stream.append(r2[i] >> 6)
            X = [(v14[t - 1], v14[t - 2], v14[t - 3]) for t in range(3, cnt)]
            q = _solve_ridge_q8(X, v14[3:])
            seeds.extend(v14[:3])
            v14_res = []
            for idx, row in enumerate(X):
                p = (sum(a * b for a, b in zip(q, row)) + 128) >> 8
                v14_res.append(v14[3 + idx] - p)
            bid = _res_bucket(v14_res)
            res_buckets[bid].extend(v14_res)
            meta.extend(struct.pack("<BHBBB", st, seg_len, s0 - s, e - e0, bid))
            meta.extend(struct.pack("<3h", *q))
        elif st == 12:
            meta.extend(struct.pack("<BH", 12, seg_len))
            sp_stream.extend(data[s:e])
        else:
            meta.extend(struct.pack("<BH", 13, seg_len))
            raw_stream.extend(data[s:e])

    b_meta = _pack_bytes(bytes(meta))
    b_pad = _pack_bytes(bytes(pad_bytes))
    b_seeds = _pack_ints(seeds)
    b_res = b"".join(_pack_ints(rb) for rb in res_buckets)
    b_r0 = _pack_bytes(bytes(r0_stream), allow_o1=True)
    b_r3 = _pack_bytes(bytes(r3_stream), allow_o1=True)
    r2h_b = bytes(r2h_stream)
    if len(r2h_b) >= 32:
        r2h_rc = _rc_enc_2bit_o3(r2h_b)
        packed_4 = bytearray()
        for i in range(0, len(r2h_b) & ~3, 4):
            packed_4.append(r2h_b[i] | (r2h_b[i + 1] << 2) | (r2h_b[i + 2] << 4) | (r2h_b[i + 3] << 6))
        packed_4.extend(r2h_b[len(r2h_b) & ~3 :])
        r2h_lz = _lz_comp(bytes(packed_4))
        if len(r2h_rc) <= len(r2h_lz):
            b_r2h = struct.pack("<BII", 1, len(r2h_b), len(r2h_rc)) + r2h_rc
        else:
            b_r2h = struct.pack("<BII", 2, len(r2h_b), len(r2h_lz)) + r2h_lz
    else:
        b_r2h = struct.pack("<BII", 0, len(r2h_b), len(r2h_b)) + r2h_b
    b_sp = _pack_bytes(bytes(sp_stream), allow_bits=True)
    b_raw = _pack_bytes(bytes(raw_stream))

    body = b"A1S2" + struct.pack("<I", n) + b_meta + b_pad + b_seeds + b_res + b_r0 + b_r3 + b_r2h + b_sp + b_raw
    if len(body) >= len(lz_full) + 8:
        return b"A1L" + struct.pack("<I", n) + lz_full
    return body


def decode(blob: bytes) -> bytes:
    if blob.startswith(b"A1R"):
        return blob[3:]
    if blob.startswith(b"A1L"):
        return _lz_decomp(blob[7:])
    if not blob.startswith(b"A1S2"):
        raise ValueError("Invalid APEX-A1 stream header")

    n = struct.unpack_from("<I", blob, 4)[0]
    off = 8
    meta, off = _unpack_bytes(blob, off)
    pad_bytes, off = _unpack_bytes(blob, off)
    seeds, off = _unpack_ints(blob, off)
    res_buckets = []
    for _ in range(4):
        rb, off = _unpack_ints(blob, off)
        res_buckets.append(rb)
    r0_stream, off = _unpack_bytes(blob, off)
    r3_stream, off = _unpack_bytes(blob, off)

    r2h_mode, r2h_cnt, r2h_len = struct.unpack_from("<BII", blob, off)
    r2h_pay = blob[off + 9 : off + 9 + r2h_len]
    off += 9 + r2h_len
    if r2h_mode == 0:
        r2h_stream = r2h_pay
    elif r2h_mode == 1:
        r2h_stream = _rc_dec_2bit_o3(r2h_pay, r2h_cnt)
    else:
        raw4 = _lz_decomp(r2h_pay)
        r2h_out = bytearray(r2h_cnt)
        n4 = r2h_cnt & ~3
        p4 = 0
        for i in range(0, n4, 4):
            v = raw4[p4]
            p4 += 1
            r2h_out[i] = v & 3
            r2h_out[i + 1] = (v >> 2) & 3
            r2h_out[i + 2] = (v >> 4) & 3
            r2h_out[i + 3] = (v >> 6) & 3
        for j in range(n4, r2h_cnt):
            r2h_out[j] = raw4[p4]
            p4 += 1
        r2h_stream = bytes(r2h_out)

    sp_stream, off = _unpack_bytes(blob, off)
    raw_stream, off = _unpack_bytes(blob, off)

    n_segs = struct.unpack_from("<H", meta, 0)[0]
    mo = 2
    po = 0
    so = 0
    ro = [0, 0, 0, 0]
    m0o = 0
    m3o = 0
    m2o = 0
    spo = 0
    rawo = 0
    out = bytearray()

    for _ in range(n_segs):
        st, seg_len = struct.unpack_from("<BH", meta, mo)
        mo += 3
        if st <= 3:
            pads, sub_m, bid = struct.unpack_from("<BBB", meta, mo)
            mo += 3
            hp = pads & 15
            tp = pads >> 4
            cnt_f = (seg_len - hp - tp) // 6
            lens_q = (2, 4, 5) if sub_m == 0 else (4, 6, 7)
            qs = []
            for lq in lens_q:
                qs.append(list(struct.unpack_from(f"<{lq}h", meta, mo)))
                mo += 2 * lq
            st_f = 16 if sub_m == 1 else 2
            sd = seeds[so : so + 3 * st_f]
            so += 3 * st_f
            n_res = 3 * (cnt_f - st_f)
            res = res_buckets[bid][ro[bid] : ro[bid] + n_res]
            ro[bid] += n_res
            vals = _reconstruct_3ch(sub_m, qs, sd, res, cnt_f)
            out.extend(pad_bytes[po : po + hp])
            po += hp
            fmt = f">{cnt_f * 3}h" if st <= 1 else f"<{cnt_f * 3}h"
            out.extend(struct.pack(fmt, *vals))
            out.extend(pad_bytes[po : po + tp])
            po += tp
        elif st <= 7:
            pads, pat, bid = struct.unpack_from("<BBB", meta, mo)
            mo += 3
            hp = pads & 15
            tp = pads >> 4
            cnt = (seg_len - hp - tp) // 2
            nq = 8 if pat == 1 else 4
            q = list(struct.unpack_from(f"<{nq}h", meta, mo))
            mo += 2 * nq
            st_s = 4 if pat == 0 else (8 if pat == 1 else max(4, pat + 1))
            sd = seeds[so : so + st_s]
            so += st_s
            n_res = cnt - st_s
            res = res_buckets[bid][ro[bid] : ro[bid] + n_res]
            ro[bid] += n_res
            vals = _reconstruct_1ch(pat, q, sd, res, cnt)
            out.extend(pad_bytes[po : po + hp])
            po += hp
            fmt = f">{cnt}h" if st <= 5 else f"<{cnt}h"
            out.extend(struct.pack(fmt, *vals))
            out.extend(pad_bytes[po : po + tp])
            po += tp
        elif 8 <= st <= 11:
            hp, tp, bid = struct.unpack_from("<BBB", meta, mo)
            mo += 3
            q = list(struct.unpack_from("<3h", meta, mo))
            mo += 6
            cnt = (seg_len - hp - tp) // 4
            out.extend(pad_bytes[po : po + hp])
            po += hp
            r3_0 = pad_bytes[po + tp]
            out_r0 = r0_stream[m0o : m0o + cnt]
            m0o += cnt
            out_r3e = r3_stream[m3o : m3o + cnt - 1]
            m3o += cnt - 1
            out_r2h = r2h_stream[m2o : m2o + cnt]
            m2o += cnt
            sd = seeds[so : so + 3]
            so += 3
            res = res_buckets[bid][ro[bid] : ro[bid] + cnt - 3]
            ro[bid] += cnt - 3
            v14 = list(sd) + [0] * (cnt - 3)
            for idx in range(cnt - 3):
                t = 3 + idx
                p = (q[0] * v14[t - 1] + q[1] * v14[t - 2] + q[2] * v14[t - 3] + 128) >> 8
                v14[t] = p + res[idx]
            rec = bytearray(cnt * 4)
            for i in range(cnt):
                rec[4 * i] = out_r0[i]
                rec[4 * i + 1] = v14[i] & 0xFF
                rec[4 * i + 2] = ((out_r2h[i] & 3) << 6) | ((v14[i] >> 8) & 0x3F)
                rec[4 * i + 3] = r3_0 if i == 0 else ((out_r0[i - 1] + out_r3e[i - 1]) & 0xFF)
            out.extend(rec)
            out.extend(pad_bytes[po : po + tp])
            po += tp + 1
        elif st == 12:
            out.extend(sp_stream[spo : spo + seg_len])
            spo += seg_len
        else:
            out.extend(raw_stream[rawo : rawo + seg_len])
            rawo += seg_len

    res_bytes = bytes(out)
    if len(res_bytes) != n:
        raise ValueError(f"Decoded length {len(res_bytes)} != {n}")
    return res_bytes
