"""Fixed-width Bit-Vector (BV) to CNF Tseitin encoder and model decoder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vericore.types import BVWidthError, BV_SIGN_BOUNDARY_WIDTH, lit_neg


@dataclass(frozen=True)
class BVVec:
    """Fixed-width little-endian bit-vector represented as CNF literals `[bit_0 .. bit_{w-1}]`."""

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
        if hasattr(solver, "_add_raw_clause"):
            solver._add_raw_clause([lit_neg(self._const_false)], apply_scope=False)
        else:
            solver.add_clause([lit_neg(self._const_false)])
        self._and_cache: dict[tuple[int, int], int] = {}
        self._xor_cache: dict[tuple[int, int], int] = {}
        self._named_vecs: dict[str, BVVec] = {}
        self.gate_count: int = 0

    def _at_root_scope(self) -> bool:
        return not hasattr(self.solver, "scope_depth") or self.solver.scope_depth() == 0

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
            raise BVWidthError(f"Unsupported bit-vector width: {width}")

    def _check_same_width(self, a: BVVec, b: BVVec, op: str) -> int:
        if a.width != b.width:
            raise BVWidthError(f"{op} width mismatch: {a.width} vs {b.width}")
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
        at_root = self._at_root_scope()
        if at_root:
            cached = self._and_cache.get(key)
            if cached is not None:
                return cached
        out = self.solver.new_var()
        self.solver.add_clause([lit_neg(out), a])
        self.solver.add_clause([lit_neg(out), b])
        self.solver.add_clause([out, lit_neg(a), lit_neg(b)])
        if at_root:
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
        at_root = self._at_root_scope()
        if at_root:
            cached = self._xor_cache.get(key)
            if cached is not None:
                return cached
        out = self.solver.new_var()
        na, nb, no = lit_neg(a), lit_neg(b), lit_neg(out)
        self.solver.add_clause([no, a, b])
        self.solver.add_clause([no, na, nb])
        self.solver.add_clause([out, na, b])
        self.solver.add_clause([out, a, nb])
        if at_root:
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
        return BVVec(bits=bits, name=f"const_{v}_w{width}")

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
            raise BVWidthError(f"Invalid slice [{lo}..{hi}] for width {a.width}")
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
        self._check_same_width(a, b, "bv_slt")
        inv_b = self.bv_not(b)
        diff, _ = self._add_with_carry(a, inv_b, self._const_true)
        signs_differ = self.gate_xor(a.msb, b.msb)
        return self.gate_ite(signs_differ, a.msb, diff.msb)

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
        over = self._overshift_flag(shift, w)
        if over != self._const_false:
            not_over = lit_neg(over)
            cur = [self.gate_and(not_over, b) for b in cur]
        return BVVec(bits=tuple(cur))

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
        over = self._overshift_flag(shift, w)
        if over != self._const_false:
            not_over = lit_neg(over)
            cur = [self.gate_and(not_over, b) for b in cur]
        return BVVec(bits=tuple(cur))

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
        over = self._overshift_flag(shift, w)
        if over != self._const_false:
            cur = [self.gate_ite(over, sign, b) for b in cur]
        return BVVec(bits=tuple(cur))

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
