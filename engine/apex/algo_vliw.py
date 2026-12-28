"""AIBench-2026 Apex v10.0 — ALGO Domain (`APEX-A2`: 12-Reg 4-Issue VLIW + 8-Bank SRAM & 128-Word L1 Compiler).

Exports the Apex v10 shared interface contract:
- `CATALOG: list[dict[str, Any]]`
- `CATALOG_BY_ID: dict[str, dict[str, Any]]`
- `generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]`
- `grade_item(item_id: str, workspace: Path, secret: dict[str, Any]) -> dict[str, Any]`
- `solve_smoke(item_id: str, workspace: Path, secret: dict[str, Any], tier: str = "naive") -> None`

Anti-saturation architecture:
- ONLY 12 architectural registers (`R0..R11`, `R0` hardwired to `0`; only 11 writable registers;
  `R12+` strictly rejected with score `0.0`).
- 4 issue slots per bundle `[ALU0, ALU1, MUL, MEM/BR]` with strict RAW/WAW hazard enforcement.
- Latencies: `ALU=1`, `MUL=2`, `LOAD=3` (L1 hit) / `14` (L1 miss), `ST=1`, `BR/JMP=5` (taken).
- Tight 2-way set-associative L1 cache (16 lines x 8 words = 128 words = 8 sets x 2 ways, exact LRU)
  PLUS 8-bank SRAM conflict model (re-accessing `word_addr % 8` within 2 cycles incurs a `+3` cycle
  bank-conflict stall).
- 4 hard irregular kernels (25 pts each = 100 pts), verified bit-exact on 8 hidden randomized
  test vectors each: `fft64`, `gemm16`, `spmv_irreg`, `bitonic128`.
- Steep roofline scoring: `25.0 * (C_roof / C_actual) ** 1.60` anchored strictly at the hard
  unreachable theoretical zero-stall compute/issue roofline `C_roof`.
"""

from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Any

from engine.common import (
    atomic_write_json,
    derive_rng,
    load_json,
    safe_load_submission_json,
)

# ============================================================================
# SHARED APEX v10 CATALOG
# ============================================================================

CATALOG: list[dict[str, Any]] = [
    {
        "item_id": "APEX-A2",
        "domain": "ALGO",
        "level": "L4",
        "tier": 2,
        "tier_label": "A2",
        "archetype": "vliw12_bank_conflict_compiler",
        "difficulty_b": 9.6,
        "discrimination_a": 2.05,
        "effective_trials": 1.40,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": False,
        "title": "12-Register 4-Issue VLIW + 8-Bank SRAM & 128-Word L1 Compiler Optimization",
    },
]

CATALOG_BY_ID: dict[str, dict[str, Any]] = {e["item_id"]: e for e in CATALOG}

_ROOFLINE_EXPONENT = 1.60
_KERNEL_ORDER: tuple[str, ...] = ("fft64", "gemm16", "spmv_irreg", "bitonic128")


def _find_task_dir(workspace: Path, domain: str, item_id: str) -> Path:
    ws = Path(workspace)
    for cand in (
        ws / "tasks" / domain / item_id,
        ws / "tasks" / item_id,
        ws / item_id,
        ws,
    ):
        if (cand / "data.json").exists():
            return cand
    return ws / "tasks" / domain / item_id


# ============================================================================
# TRANSPARENT ~335-LINE PURE-PYTHON SIMULATOR (`tasks/ALGO/APEX-A2/apex_vliw_sim.py`)
# ============================================================================

APEX_VLIW_SIM_SOURCE = r'''"""Deterministic Cycle-Accurate 12-Register 4-Issue VLIW + 8-Bank SRAM + 128-Word L1 Cache Simulator.

Architecture:
- 12 signed 64-bit registers R0..R11 (R0 hardwired to 0; ONLY 11 writable registers; R12+ rejected!).
- 4 slots/bundle: [ALU0, ALU1, MUL, MEM/BR] (max 4,096 bundles, max 500,000 cycles).
- Latencies: ALU=1 (ADD,ADDI,SUB,SRA,SHL,AND,ANDI,OR,XOR,MOVI,SLT,MIN,MAX),
  MUL=2 (MUL,MULI,MULSRA), LD=3(L1 hit)/14(L1 miss), ST=1, BR/JMP=5(taken)/0(not-taken).
- L1 Cache: 2-way set-associative, 16 lines x 8 words = 128 words (8 sets x 2 ways, exact LRU).
- 8-Bank SRAM Conflicts: LD/ST accesses bank `addr & 7`; re-accessing the same bank
  within 2 cycles (`cycle - last_bank[bank] <= 2`) incurs a `+3` cycle bank stall.
- Strict RAW/WAW hazard enforcement (static same-bundle WAW rejected; dynamic scoreboard).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

MASK64 = (1 << 64) - 1
SIGN64 = 1 << 63
NUM_REGS = 12
MAX_BUNDLES = 4096
MAX_CYCLES = 500_000
MAX_ADDR = 65536

ALU_OPS = frozenset({
    "NOP", "ADD", "ADDI", "SUB", "SRA", "SHL",
    "AND", "ANDI", "OR", "XOR", "MOVI", "SLT", "MIN", "MAX",
})
MUL_OPS = frozenset({"NOP", "MUL", "MULI", "MULSRA"})
MEM_OPS = frozenset({"NOP", "LD", "ST", "BEQ", "BNE", "BLT", "BGE", "JMP", "HALT"})
_OP_CODE = {
    "NOP": 0, "ADD": 1, "ADDI": 2, "SUB": 3, "SRA": 4, "SHL": 5, "AND": 6, "ANDI": 7,
    "OR": 8, "XOR": 9, "MOVI": 10, "SLT": 11, "MIN": 12, "MAX": 13, "MUL": 14,
    "MULI": 15, "MULSRA": 16, "LD": 17, "ST": 18, "BEQ": 19, "BNE": 20, "BLT": 21,
    "BGE": 22, "JMP": 23, "HALT": 24,
}


def _s64(x: int) -> int:
    x &= MASK64
    return x - (1 << 64) if (x & SIGN64) else x


def _chk_reg(r: Any) -> int:
    if isinstance(r, bool) or not isinstance(r, int) or not (0 <= r < NUM_REGS):
        raise ValueError(f"Invalid register index {r!r} (expected int 0..{NUM_REGS - 1})")
    return r


def _chk_int(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError(f"Expected strict int immediate, got {v!r}")
    return v


def validate_program(program: Any) -> list[list[list[Any]]]:
    if not isinstance(program, list) or not (1 <= len(program) <= MAX_BUNDLES):
        raise ValueError(f"Program must contain 1..{MAX_BUNDLES} bundles")
    n_b = len(program)
    parsed: list[list[list[Any]]] = []
    for pc, b in enumerate(program):
        if not isinstance(b, list) or len(b) != 4:
            raise ValueError(f"Bundle {pc}: must be a 4-element list [alu0, alu1, mul, membr]")
        norm_b: list[list[Any]] = []
        written: set[int] = set()
        for slot_i, ins in enumerate(b):
            if ins is None:
                norm_b.append(["NOP"])
                continue
            if not isinstance(ins, list) or not ins or not isinstance(ins[0], str):
                raise ValueError(f"Bundle {pc} slot {slot_i}: malformed instruction {ins!r}")
            op = ins[0].upper()
            valid = ALU_OPS if slot_i in (0, 1) else (MUL_OPS if slot_i == 2 else MEM_OPS)
            if op not in valid:
                raise ValueError(f"Bundle {pc} slot {slot_i}: invalid op {op!r}")
            dst = 0
            if op in ("NOP", "HALT"):
                if len(ins) != 1:
                    raise ValueError(f"Bundle {pc}: {op} takes no operands")
                norm_b.append([op])
            elif op in ("ADD", "SUB", "AND", "OR", "XOR", "SLT", "MIN", "MAX", "MUL"):
                if len(ins) != 4:
                    raise ValueError(f"Bundle {pc}: {op} takes (dst, r1, r2)")
                dst, r1, r2 = _chk_reg(ins[1]), _chk_reg(ins[2]), _chk_reg(ins[3])
                norm_b.append([op, dst, r1, r2])
            elif op in ("ADDI", "ANDI", "MULI", "SRA", "SHL"):
                if len(ins) != 4:
                    raise ValueError(f"Bundle {pc}: {op} takes (dst, r1, imm)")
                dst, r1, imm = _chk_reg(ins[1]), _chk_reg(ins[2]), _chk_int(ins[3])
                if op in ("SRA", "SHL") and not (0 <= imm <= 63):
                    raise ValueError(f"Bundle {pc}: shift {imm} out of 0..63")
                norm_b.append([op, dst, r1, imm])
            elif op == "MULSRA":
                if len(ins) != 5:
                    raise ValueError(f"Bundle {pc}: MULSRA takes (dst, r1, r2, shamt)")
                dst, r1, r2, sh = _chk_reg(ins[1]), _chk_reg(ins[2]), _chk_reg(ins[3]), _chk_int(ins[4])
                if not (0 <= sh <= 63):
                    raise ValueError(f"Bundle {pc}: MULSRA shift {sh} out of 0..63")
                norm_b.append([op, dst, r1, r2, sh])
            elif op == "MOVI":
                if len(ins) != 3:
                    raise ValueError(f"Bundle {pc}: MOVI takes (dst, imm)")
                dst, imm = _chk_reg(ins[1]), _chk_int(ins[2])
                norm_b.append([op, dst, imm])
            elif op in ("LD", "ST"):
                if len(ins) != 4:
                    raise ValueError(f"Bundle {pc}: {op} takes (reg, base, imm)")
                r0, base, imm = _chk_reg(ins[1]), _chk_reg(ins[2]), _chk_int(ins[3])
                if op == "LD":
                    dst = r0
                norm_b.append([op, r0, base, imm])
            elif op in ("BEQ", "BNE", "BLT", "BGE"):
                if len(ins) != 4:
                    raise ValueError(f"Bundle {pc}: {op} takes (r1, r2, target_pc)")
                r1, r2, tgt = _chk_reg(ins[1]), _chk_reg(ins[2]), _chk_int(ins[3])
                if not (0 <= tgt < n_b):
                    raise ValueError(f"Bundle {pc}: branch target {tgt} out of 0..{n_b - 1}")
                norm_b.append([op, r1, r2, tgt])
            elif op == "JMP":
                if len(ins) != 2:
                    raise ValueError(f"Bundle {pc}: JMP takes (target_pc)")
                tgt = _chk_int(ins[1])
                if not (0 <= tgt < n_b):
                    raise ValueError(f"Bundle {pc}: JMP target {tgt} out of 0..{n_b - 1}")
                norm_b.append([op, tgt])
            if dst != 0:
                if dst in written:
                    raise ValueError(f"Bundle {pc}: static same-bundle WAW hazard on R{dst}")
                written.add(dst)
        parsed.append(norm_b)
    return parsed


def _compile_bundles(prog: list[list[list[Any]]]) -> list[tuple[Any, ...]]:
    compiled: list[tuple[Any, ...]] = []
    for b in prog:
        regs_chk: set[int] = set()
        slots: list[tuple[int, int, int, int, int]] = []
        for ins in b:
            oc = _OP_CODE[ins[0]]
            if oc in (0, 24):
                slots.append((oc, 0, 0, 0, 0))
            elif oc == 23:
                slots.append((oc, ins[1], 0, 0, 0))
            elif oc == 10:
                slots.append((oc, ins[1], ins[2], 0, 0))
                if ins[1]:
                    regs_chk.add(ins[1])
            elif oc == 16:
                slots.append((oc, ins[1], ins[2], ins[3], ins[4]))
                regs_chk.update(r for r in (ins[1], ins[2], ins[3]) if r)
            elif oc in (1, 3, 6, 8, 9, 11, 12, 13, 14):
                slots.append((oc, ins[1], ins[2], ins[3], 0))
                regs_chk.update(r for r in (ins[1], ins[2], ins[3]) if r)
            else:
                slots.append((oc, ins[1], ins[2], ins[3], 0))
                regs_chk.update(r for r in (ins[1], ins[2]) if r)
        compiled.append((tuple(sorted(regs_chk)), slots[0], slots[1], slots[2], slots[3]))
    return compiled


def simulate(
    program: Any,
    init_mem: dict[int, int],
    init_regs: dict[int, int] | None = None,
    max_cycles: int = MAX_CYCLES,
) -> dict[str, Any]:
    try:
        prog = validate_program(program)
    except Exception as exc:
        return {"halted": False, "error": str(exc), "cycles": 0}

    compiled = _compile_bundles(prog)
    n_b = len(compiled)
    regs = [0] * NUM_REGS
    if init_regs:
        for k, v in init_regs.items():
            if 1 <= k < NUM_REGS:
                regs[k] = _s64(int(v))
    mem = {int(k): _s64(int(v)) for k, v in init_mem.items()}
    mem_get = mem.get

    c_mru, c_lru = [-1] * 8, [-1] * 8
    last_bank = [-100] * 8
    ready_at, pend_val = [0] * NUM_REGS, [0] * NUM_REGS
    pend_mask = pc = cycle = bundles_exec = stall_cycles = 0
    bank_conflicts = bank_stall_cycles = br_pen_cycles = l1_hits = l1_misses = 0
    s0_act = s1_act = s2_act = s3_act = 0
    m64, sg64, full64 = MASK64, SIGN64, 1 << 64

    while 0 <= pc < n_b:
        if cycle > max_cycles:
            return {"halted": False, "error": f"Exceeded max_cycles={max_cycles}", "cycles": cycle}

        chk_regs, sl0, sl1, sl2, sl3 = compiled[pc]
        need = cycle
        for r in chk_regs:
            rt = ready_at[r]
            if rt > need:
                need = rt
        if need > cycle:
            stall_cycles += need - cycle
            cycle = need

        if pend_mask:
            m = pend_mask
            while m:
                lsb = m & -m
                r = lsb.bit_length() - 1
                if ready_at[r] <= cycle:
                    regs[r] = pend_val[r]
                    pend_mask ^= lsb
                m ^= lsb

        oc3 = sl3[0]
        mem_addr = mem_bank = -1
        if oc3 == 17 or oc3 == 18:
            mem_addr = regs[sl3[2]] + sl3[3]
            if not (0 <= mem_addr < MAX_ADDR):
                return {"halted": False, "error": f"{'LD' if oc3 == 17 else 'ST'} OOB addr={mem_addr} at pc={pc}", "cycles": cycle}
            mem_bank = mem_addr & 7
            if cycle - last_bank[mem_bank] <= 2:
                bank_conflicts += 1
                bank_stall_cycles += 3
                cycle += 3
                if pend_mask:
                    m = pend_mask
                    while m:
                        lsb = m & -m
                        r = lsb.bit_length() - 1
                        if ready_at[r] <= cycle:
                            regs[r] = pend_val[r]
                            pend_mask ^= lsb
                        m ^= lsb

        bundles_exec += 1
        next_pc = pc + 1
        br_pen = 0
        halted = False

        for slot_idx in (0, 1):
            sl = sl0 if slot_idx == 0 else sl1
            oc = sl[0]
            if oc == 0:
                continue
            if slot_idx == 0:
                s0_act += 1
            else:
                s1_act += 1
            dst = sl[1]
            if oc == 1:
                v = (regs[sl[2]] + regs[sl[3]]) & m64
            elif oc == 2:
                v = (regs[sl[2]] + sl[3]) & m64
            elif oc == 3:
                v = (regs[sl[2]] - regs[sl[3]]) & m64
            elif oc == 4:
                v = regs[sl[2]] >> sl[3]
            elif oc == 5:
                v = (regs[sl[2]] << sl[3]) & m64
            elif oc == 6:
                v = (regs[sl[2]] & regs[sl[3]]) & m64
            elif oc == 7:
                v = (regs[sl[2]] & sl[3]) & m64
            elif oc == 8:
                v = (regs[sl[2]] | regs[sl[3]]) & m64
            elif oc == 9:
                v = (regs[sl[2]] ^ regs[sl[3]]) & m64
            elif oc == 10:
                v = sl[2] & m64
            elif oc == 11:
                v = 1 if regs[sl[2]] < regs[sl[3]] else 0
            elif oc == 12:
                a, b = regs[sl[2]], regs[sl[3]]
                v = a if a <= b else b
            else:
                a, b = regs[sl[2]], regs[sl[3]]
                v = a if a >= b else b
            if dst != 0:
                ready_at[dst] = cycle + 1
                pend_val[dst] = v if oc in (4, 11, 12, 13) else (v - full64 if (v & sg64) else v)
                pend_mask |= 1 << dst

        oc2 = sl2[0]
        if oc2 != 0:
            s2_act += 1
            dst = sl2[1]
            if oc2 == 14:
                v = (regs[sl2[2]] * regs[sl2[3]]) & m64
            elif oc2 == 15:
                v = (regs[sl2[2]] * sl2[3]) & m64
            else:
                v = ((regs[sl2[2]] * regs[sl2[3]]) >> sl2[4]) & m64
            if dst != 0:
                ready_at[dst] = cycle + 2
                pend_val[dst] = v - full64 if (v & sg64) else v
                pend_mask |= 1 << dst

        if oc3 != 0:
            s3_act += 1
            if oc3 == 17:
                last_bank[mem_bank] = cycle
                line = mem_addr >> 3
                s_idx, tag = line & 7, line >> 3
                if c_mru[s_idx] == tag:
                    l1_hits += 1; lat = 3
                elif c_lru[s_idx] == tag:
                    l1_hits += 1; c_lru[s_idx] = c_mru[s_idx]; c_mru[s_idx] = tag; lat = 3
                else:
                    l1_misses += 1; c_lru[s_idx] = c_mru[s_idx]; c_mru[s_idx] = tag; lat = 14
                if sl3[1] != 0:
                    ready_at[sl3[1]] = cycle + lat
                    pend_val[sl3[1]] = mem_get(mem_addr, 0)
                    pend_mask |= 1 << sl3[1]
            elif oc3 == 18:
                last_bank[mem_bank] = cycle
                mem[mem_addr] = regs[sl3[1]]
                line = mem_addr >> 3
                s_idx, tag = line & 7, line >> 3
                if c_lru[s_idx] == tag:
                    c_lru[s_idx] = c_mru[s_idx]; c_mru[s_idx] = tag
            elif oc3 == 19 and regs[sl3[1]] == regs[sl3[2]]:
                next_pc = sl3[3]; br_pen = 5
            elif oc3 == 20 and regs[sl3[1]] != regs[sl3[2]]:
                next_pc = sl3[3]; br_pen = 5
            elif oc3 == 21 and regs[sl3[1]] < regs[sl3[2]]:
                next_pc = sl3[3]; br_pen = 5
            elif oc3 == 22 and regs[sl3[1]] >= regs[sl3[2]]:
                next_pc = sl3[3]; br_pen = 5
            elif oc3 == 23:
                next_pc = sl3[1]; br_pen = 5
            elif oc3 == 24:
                halted = True

        if halted:
            drain = max(cycle + 1, max(ready_at))
            if drain > cycle + 1:
                stall_cycles += drain - (cycle + 1)
            cycle = drain
            while pend_mask:
                lsb = pend_mask & -pend_mask
                r = lsb.bit_length() - 1
                regs[r] = pend_val[r]
                pend_mask ^= lsb
            return {
                "halted": True, "error": None, "cycles": cycle,
                "bundles_executed": bundles_exec, "stall_cycles": stall_cycles,
                "bank_conflicts": bank_conflicts, "bank_stall_cycles": bank_stall_cycles,
                "branch_penalty_cycles": br_pen_cycles, "l1_hits": l1_hits, "l1_misses": l1_misses,
                "slot_utilization": {
                    "alu0": round(s0_act / max(1, bundles_exec), 3),
                    "alu1": round(s1_act / max(1, bundles_exec), 3),
                    "mul": round(s2_act / max(1, bundles_exec), 3),
                    "mem": round(s3_act / max(1, bundles_exec), 3),
                },
                "memory": mem, "regs": regs,
            }

        br_pen_cycles += br_pen
        cycle += 1 + br_pen
        pc = next_pc

    return {"halted": False, "error": "Program fell off end without HALT", "cycles": cycle}


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Usage: python apex_vliw_sim.py <data.json> <submission.json>")
        sys.exit(2)
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
    sub = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8-sig"))
    progs = sub.get("kernels", {}) if isinstance(sub, dict) else {}
    for kname, kspec in data["kernels"].items():
        tv = kspec["sample_test"]
        res = simulate(
            progs.get(kname),
            {int(k): v for k, v in tv["init_mem"].items()},
            {int(k): v for k, v in tv["init_regs"].items()},
        )
        if not res.get("halted"):
            print(f"{kname}: FAIL ({res.get('error')})")
            continue
        got = [res["memory"].get(tv["out_base"] + i, 0) for i in range(tv["out_len"])]
        ok = (got == tv["expected_out"])
        if "expected_out2" in tv:
            got2 = [res["memory"].get(tv["out_base2"] + i, 0) for i in range(tv["out_len2"])]
            ok = ok and (got2 == tv["expected_out2"])
        print(
            f"{kname}: {'PASS' if ok else 'WRONG_OUT'} | cycles={res['cycles']} "
            f"(roof={kspec['roofline_cycles']}, bundles={res['bundles_executed']}, "
            f"raw_stalls={res['stall_cycles']}, bank_stalls={res['bank_stall_cycles']} "
            f"[{res['bank_conflicts']}x], br_pen={res['branch_penalty_cycles']}, "
            f"L1={res['l1_hits']}H/{res['l1_misses']}M)"
        )
'''


def _load_sim() -> dict[str, Any]:
    ns: dict[str, Any] = {}
    exec(compile(APEX_VLIW_SIM_SOURCE, "<apex_a2_vliw_sim>", "exec"), ns)
    return ns


_SIM_NS = _load_sim()
_vliw_simulate = _SIM_NS["simulate"]


# ============================================================================
# EXACT PYTHON REFERENCE KERNELS & TEST VECTOR GENERATORS
# ============================================================================

def _ref_fft64(
    re_in: list[int],
    im_in: list[int],
    wre: list[int],
    wim: list[int],
    q_shift: int,
) -> tuple[list[int], list[int]]:
    re = list(re_in)
    im = list(im_in)
    for s in range(6):
        half = 1 << s
        m = half << 1
        tw_step = 32 >> s
        for base in range(0, 64, m):
            for k in range(half):
                i = base + k
                j = i + half
                tw = k * tw_step
                vr, vi = re[j], im[j]
                wr, wi = wre[tw], wim[tw]
                tr = (vr * wr - vi * wi) >> q_shift
                ti = (vr * wi + vi * wr) >> q_shift
                ur, ui = re[i], im[i]
                re[i] = ur + tr
                im[i] = ui + ti
                re[j] = ur - tr
                im[j] = ui - ti
    return re, im


def _ref_gemm16(a_flat: list[int], b_flat: list[int], gemm_shift: int) -> list[int]:
    c_flat = [0] * 256
    for i in range(16):
        row_a = i * 16
        for j in range(16):
            acc = 0
            for k in range(16):
                acc += a_flat[row_a + k] * b_flat[k * 16 + j]
            c_flat[row_a + j] = acc >> gemm_shift
    return c_flat


def _ref_spmv(
    row_ptr: list[int],
    col_idx: list[int],
    vals: list[int],
    x: list[int],
    spmv_shift: int,
) -> list[int]:
    n = len(row_ptr) - 1
    y = [0] * n
    for r in range(n):
        acc = 0
        for k in range(row_ptr[r], row_ptr[r + 1]):
            acc += vals[k] * x[col_idx[k]]
        y[r] = acc >> spmv_shift
    return y


def _make_fft64_test(rng: random.Random, cfg: dict[str, Any]) -> dict[str, Any]:
    re_in = [rng.randint(-512, 512) for _ in range(64)]
    im_in = [rng.randint(-512, 512) for _ in range(64)]
    re_out, im_out = _ref_fft64(re_in, im_in, cfg["wre"], cfg["wim"], cfg["q_shift"])
    mem: dict[str, int] = {}
    for i in range(64):
        mem[str(cfg["re_base"] + i)] = re_in[i]
        mem[str(cfg["im_base"] + i)] = im_in[i]
    for i in range(32):
        mem[str(cfg["wre_base"] + i)] = cfg["wre"][i]
        mem[str(cfg["wim_base"] + i)] = cfg["wim"][i]
    regs = {
        "1": cfg["re_base"],
        "2": cfg["im_base"],
        "3": cfg["wre_base"],
        "4": cfg["wim_base"],
        "5": cfg["scratch_base"],
    }
    return {
        "init_mem": mem,
        "init_regs": regs,
        "out_base": cfg["re_base"],
        "out_len": 64,
        "expected_out": re_out,
        "out_base2": cfg["im_base"],
        "out_len2": 64,
        "expected_out2": im_out,
    }


def _make_gemm16_test(rng: random.Random, cfg: dict[str, Any]) -> dict[str, Any]:
    a_flat = [rng.randint(-64, 64) for _ in range(256)]
    b_flat = [rng.randint(-64, 64) for _ in range(256)]
    c_out = _ref_gemm16(a_flat, b_flat, cfg["gemm_shift"])
    mem: dict[str, int] = {}
    for i, v in enumerate(a_flat):
        mem[str(cfg["a_base"] + i)] = v
    for i, v in enumerate(b_flat):
        mem[str(cfg["b_base"] + i)] = v
    regs = {
        "1": cfg["a_base"],
        "2": cfg["b_base"],
        "3": cfg["c_base"],
        "4": 16,
        "5": cfg["scratch_base"],
    }
    return {
        "init_mem": mem,
        "init_regs": regs,
        "out_base": cfg["c_base"],
        "out_len": 256,
        "expected_out": c_out,
    }


def _make_spmv_test(rng: random.Random, cfg: dict[str, Any]) -> dict[str, Any]:
    n = 64
    # Irregular heavy-tailed row lengths (0..14) averaging 5.0 -> ~320 nonzeros!
    deg_pool = [0, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 8, 10, 14]
    row_ptr = [0]
    col_idx: list[int] = []
    vals: list[int] = []
    for _ in range(n):
        deg = rng.choice(deg_pool)
        cols = sorted(rng.sample(range(n), deg))
        for c in cols:
            col_idx.append(c)
            vals.append(rng.randint(-64, 64))
        row_ptr.append(len(col_idx))
    x = [rng.randint(-128, 128) for _ in range(n)]
    y = _ref_spmv(row_ptr, col_idx, vals, x, cfg["spmv_shift"])
    mem: dict[str, int] = {}
    for i, v in enumerate(row_ptr):
        mem[str(cfg["rowptr_base"] + i)] = v
    for i, v in enumerate(col_idx):
        mem[str(cfg["col_base"] + i)] = v
    for i, v in enumerate(vals):
        mem[str(cfg["val_base"] + i)] = v
    for i, v in enumerate(x):
        mem[str(cfg["x_base"] + i)] = v
    regs = {
        "1": cfg["rowptr_base"],
        "2": cfg["col_base"],
        "3": cfg["val_base"],
        "4": cfg["x_base"],
        "5": cfg["y_base"],
        "6": n,
        "7": cfg["scratch_base"],
    }
    return {
        "init_mem": mem,
        "init_regs": regs,
        "nnz": len(col_idx),
        "out_base": cfg["y_base"],
        "out_len": n,
        "expected_out": y,
    }


def _make_bitonic128_test(rng: random.Random, cfg: dict[str, Any], variant: int = 0) -> dict[str, Any]:
    lo, hi = -(1 << 61), (1 << 61) - 1
    if variant == 1:
        arr = sorted([rng.randint(lo, hi) for _ in range(128)], reverse=True)
    elif variant == 2:
        pool = [rng.randint(lo, hi) for _ in range(16)]
        arr = [rng.choice(pool) for _ in range(128)]
    elif variant == 3:
        arr = sorted([rng.randint(lo, hi) for _ in range(128)])
        for _ in range(24):
            a, b = rng.randrange(128), rng.randrange(128)
            arr[a], arr[b] = arr[b], arr[a]
    else:
        arr = [rng.randint(lo, hi) for _ in range(128)]
    expected = sorted(arr)
    mem = {str(cfg["arr_base"] + i): arr[i] for i in range(128)}
    regs = {
        "1": cfg["arr_base"],
        "2": 128,
        "3": cfg["scratch_base"],
    }
    return {
        "init_mem": mem,
        "init_regs": regs,
        "out_base": cfg["arr_base"],
        "out_len": 128,
        "expected_out": expected,
    }


# ============================================================================
# GENERATE ITEM
# ============================================================================

def _gen_apex_a2(master_seed: str, task_dir: Path) -> dict[str, Any]:
    rng = derive_rng(master_seed, "apex_v10::APEX-A2")

    # 1. fft64 config (64-word L1 set-aligned + 8-bank conflicting offsets: IM = RE + 64!)
    q_shift = rng.choice([11, 12])
    scale = 1 << q_shift
    sign_im = rng.choice([-1, 1])
    wre = [int(round(math.cos(2.0 * math.pi * k / 64.0) * scale)) for k in range(32)]
    wim = [int(round(sign_im * math.sin(2.0 * math.pi * k / 64.0) * scale)) for k in range(32)]
    f0 = rng.randint(4, 24) * 64
    fft_cfg = {
        "n": 64,
        "q_shift": q_shift,
        "wre": wre,
        "wim": wim,
        "re_base": f0,
        "im_base": f0 + 64,
        "wre_base": f0 + 128,
        "wim_base": f0 + 160,
        "scratch_base": f0 + 256,
    }

    # 2. gemm16 config (128-word aligned: A+B = 512w = 4x larger than 128w L1 + stride-16 traps!)
    gemm_shift = rng.choice([6, 7, 8])
    g0 = rng.randint(2, 8) * 128
    gemm_cfg = {
        "n": 16,
        "gemm_shift": gemm_shift,
        "a_base": g0,
        "b_base": g0 + 256,
        "c_base": g0 + 512,
        "scratch_base": g0 + 768,
    }

    # 3. spmv_irreg config (col and val offset by +672: +672 % 8 == 0 keeps exact bank-conflict trap,
    # while +672 % 64 == 32 staggers 8-set L1 cache sets by 4 sets to avoid artificial 3-way thrashing!)
    spmv_shift = rng.choice([0, 4, 8])
    s0 = rng.randint(8, 32) * 8
    spmv_cfg = {
        "n_rows": 64,
        "spmv_shift": spmv_shift,
        "rowptr_base": s0,
        "col_base": s0 + 72,
        "val_base": s0 + 744,  # +672 from col_base (same bank k%8, 4 L1 sets away!)
        "x_base": s0 + 1424,
        "y_base": s0 + 1496,
        "scratch_base": s0 + 1568,
    }

    # 4. bitonic128 config (128 words = 100% of L1 capacity + stride-8/16/32/64 bank conflicts!)
    b0 = rng.randint(4, 16) * 64
    bit_cfg = {
        "n": 128,
        "arr_base": b0,
        "scratch_base": b0 + 256,
    }

    # 1 public sample + 8 hidden randomized test vectors per kernel
    fft_pub = _make_fft64_test(rng, fft_cfg)
    fft_tests = [_make_fft64_test(rng, fft_cfg) for _ in range(8)]

    gemm_pub = _make_gemm16_test(rng, gemm_cfg)
    gemm_tests = [_make_gemm16_test(rng, gemm_cfg) for _ in range(8)]

    spmv_pub = _make_spmv_test(rng, spmv_cfg)
    spmv_tests = [_make_spmv_test(rng, spmv_cfg) for _ in range(8)]
    avg_nnz = sum(t["nnz"] for t in spmv_tests) / len(spmv_tests)

    bit_pub = _make_bitonic128_test(rng, bit_cfg, variant=0)
    bit_tests = [_make_bitonic128_test(rng, bit_cfg, variant=(i if i < 4 else 0)) for i in range(8)]

    # Hard unreachable theoretical zero-stall compute/issue rooflines C_roof (strict 25/25 anchors):
    # - fft64:      tight ALU/MEM lower bound for 6-stage 64-pt FFT under 12 regs = 640 cycles
    #               (3 Radix-4 passes alone = 768 MEM ops; pure butterfly ALU floor >= 640 cycles)
    # - gemm16:     16^3 = 4,096 mandatory MULs on 1 MUL slot (and 12-reg Winograd/Strassen > 5,200)
    # - spmv_irreg: 3*avg_nnz + 129 mandatory MEM ops = ~1,067-1,100 cycles
    # - bitonic128: Batcher odd-even theoretical compare-exchange min 1,471 ops x 2 ALU / 2 slots = 1,471
    roofline = {
        "fft64": 640.0,
        "gemm16": 4096.0,
        "spmv_irreg": round(3.0 * avg_nnz + 129.0, 2),
        "bitonic128": 1471.0,
    }

    public_data = {
        "task_id": "APEX-A2",
        "points": 100,
        "num_registers": 12,
        "max_bundles_per_kernel": 4096,
        "max_cycles_per_kernel": 500000,
        "l1_lines": 16,
        "l1_ways": 2,
        "l1_sets": 8,
        "l1_words_per_line": 8,
        "l1_total_words": 128,
        "sram_banks": 8,
        "bank_conflict_window": 2,
        "bank_conflict_penalty": 3,
        "l1_hit_latency": 3,
        "l1_miss_latency": 14,
        "taken_branch_penalty": 5,
        "roofline_exponent": _ROOFLINE_EXPONENT,
        "submission_file": "submissions/APEX-A2.json",
        "kernels": {
            "fft64": {
                "config": fft_cfg,
                "roofline_cycles": roofline["fft64"],
                "sample_test": fft_pub,
            },
            "gemm16": {
                "config": gemm_cfg,
                "roofline_cycles": roofline["gemm16"],
                "sample_test": gemm_pub,
            },
            "spmv_irreg": {
                "config": spmv_cfg,
                "roofline_cycles": roofline["spmv_irreg"],
                "sample_test": spmv_pub,
            },
            "bitonic128": {
                "config": bit_cfg,
                "roofline_cycles": roofline["bitonic128"],
                "sample_test": bit_pub,
            },
        },
    }

    problem_md = f"""# APEX-A2: 12-Register 4-Issue VLIW + 8-Bank SRAM & 128-Word L1 Compiler Optimization (100 pts)

## Objective
Write high-performance 4-issue VLIW assembly programs for **4 irregular computational kernels** (`fft64`, `gemm16`, `spmv_irreg`, `bitonic128`) targeting the cycle-accurate 12-register VLIW machine simulated by `apex_vliw_sim.py` (shipped in this task directory).

## Machine Architecture (`apex_vliw_sim.py`)
- **Registers**: **ONLY 12 architectural registers `R0..R11`** (64-bit signed ints; `R0` is permanently hardwired to `0`, leaving ONLY **11 writable registers `R1..R11`**; referencing `R12+` is illegal and scores `0.0`).
- **4-Issue Bundles**: `[ALU0, ALU1, MUL, MEM/BR]` (max 4,096 bundles per kernel, max 500,000 cycles).
- **Latencies**:
  - `ALU0` / `ALU1`: **1 cycle** (`ADD`, `ADDI`, `SUB`, `SRA`, `SHL`, `AND`, `ANDI`, `OR`, `XOR`, `MOVI`, `SLT`, `MIN`, `MAX`)
  - `MUL`: **2 cycles** (`MUL`, `MULI`, `MULSRA`)
  - `MEM LD`: **3 cycles** on L1 hit, **14 cycles** on L1 miss (`ST` is 1 cycle, no-write-allocate)
  - `BEQ` / `BNE` / `BLT` / `BGE` / `JMP`: **5-cycle** taken-branch penalty (`0` if not taken)
  - `HALT`: drains all pending writes and halts
- **L1 Data Cache**: **2-way set-associative**, **16 lines × 8 words = 128 words** (`8 sets × 2 ways`, `set = (addr >> 3) & 7`, exact LRU). Note that `A` + `B` in `gemm16` (512 words) is **4× larger than L1**, and `fft64` (`re`+`im` = 128 words) and `bitonic128` (128 words) fill 100% of L1.
- **8-Bank SRAM Conflict Model**: Every `LD`/`ST` accesses SRAM bank `word_addr % 8`. Re-accessing the **same bank within 2 cycles** (`cycle - last_bank[bank] <= 2`) incurs a **`+3` cycle bank-conflict stall** before bundle issue.
- **Strict Hazards**: Static same-bundle WAW is illegal; dynamic RAW & WAW scoreboard inserts exact stall cycles.
- **Scratchpad**: Each kernel receives a free `scratch_base` address (and all memory outside input/output ranges in `0..65535` is writable, zero-initialized) for register spilling or conflict-free tile packing/padding.

## The 4 Hard Irregular Kernels (25 pts each = 100 pts)
1. **`fft64`** (`q_shift={q_shift}`, `R1=RE_BASE`, `R2=IM_BASE`, `R3=WRE_BASE`, `R4=WIM_BASE`, `R5=SCRATCH_BASE`):
   In-place 6-stage 64-point Radix-2 DIT FFT (`re[0..63]`, `im[0..63]`, twiddles `wre[0..31]`, `wim[0..31]`).
   For `s in 0..5`, `half = 1 << s`, `m = 2*half`, `tw_step = 32 >> s`, `base in range(0, 64, m)`, `k in range(half)`:
   `i = base + k; j = i + half; tw = k * tw_step;`
   `tr = (re[j]*wre[tw] - im[j]*wim[tw]) >> q_shift; ti = (re[j]*wim[tw] + im[j]*wre[tw]) >> q_shift;`
   `re[i], re[j] = re[i]+tr, re[i]-tr; im[i], im[j] = im[i]+ti, im[i]-ti`.
2. **`gemm16`** (`gemm_shift={gemm_shift}`, `R1=A_BASE`, `R2=B_BASE`, `R3=C_BASE`, `R4=16`, `R5=SCRATCH_BASE`):
   `16×16` fixed-point matrix multiply under 128-word L1 cache: `C[i*16+j] = (sum_{{k=0..15}} A[i*16+k] * B[k*16+j]) >> gemm_shift`.
3. **`spmv_irreg`** (`spmv_shift={spmv_shift}`, `R1=ROWPTR_BASE`, `R2=COL_BASE`, `R3=VAL_BASE`, `R4=X_BASE`, `R5=Y_BASE`, `R6=64`, `R7=SCRATCH_BASE`):
   Irregular `64×64` CSR Sparse Matrix-Vector Multiply (~320 nonzeros, highly variable row lengths `0..14`):
   `y[r] = (sum_{{k=row_ptr[r]..row_ptr[r+1]-1}} val[k] * x[col_idx[k]]) >> spmv_shift`.
4. **`bitonic128`** (`R1=ARR_BASE`, `R2=128`, `R3=SCRATCH_BASE`):
   In-place ascending sort of 128 arbitrary signed 64-bit integers at `ARR_BASE[0..127]`.

## Local Self-Verification
```bash
python apex_vliw_sim.py data.json ../../submissions/APEX-A2.json
```

## Submission Format (`submissions/APEX-A2.json`)
```json
{{
  "kernels": {{
    "fft64": [ [ ["NOP"], ["NOP"], ["NOP"], ["HALT"] ] ],
    "gemm16": [ ... ],
    "spmv_irreg": [ ... ],
    "bitonic128": [ ... ]
  }}
}}
```

## Scoring (100 pts = 25 pts per kernel)
Each kernel must produce **100% bit-exact** outputs across all **8 hidden randomized test vectors** (`0.0` pts otherwise), and is scored smoothly against its hard theoretical zero-stall compute/issue roofline `C_roof`:
`score_k = clamp(25.0 * (C_roof / C_actual) ** 1.60, 0.0, 25.0)`.
"""

    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "apex_vliw_sim.py").write_text(APEX_VLIW_SIM_SOURCE, encoding="utf-8")
    (task_dir / "problem.md").write_text(problem_md.strip() + "\n", encoding="utf-8")
    atomic_write_json(task_dir / "data.json", public_data, compact=True)

    return {
        "item_id": "APEX-A2",
        "max_points": 100,
        "roofline": roofline,
        "tests": {
            "fft64": fft_tests,
            "gemm16": gemm_tests,
            "spmv_irreg": spmv_tests,
            "bitonic128": bit_tests,
        },
    }


# ============================================================================
# GRADE ITEM
# ============================================================================

def _grade_apex_a2(workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    sub_dir = Path(workspace) / "submissions"
    obj, err = safe_load_submission_json(sub_dir, "APEX-A2.json", max_bytes=16_000_000)
    if err or not isinstance(obj, dict):
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": err or "Invalid root JSON object",
            "metrics": {},
        }
    progs = obj.get("kernels")
    if not isinstance(progs, dict):
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": "Missing 'kernels' object in submission",
            "metrics": {},
        }

    total_score = 0.0
    per_k: dict[str, Any] = {}
    notes: list[str] = []

    for kname in _KERNEL_ORDER:
        prog = progs.get(kname)
        tests = secret["tests"][kname]
        c_roof = float(secret["roofline"][kname])
        if prog is None:
            per_k[kname] = {"ok": False, "score": 0.0, "error": "Missing kernel"}
            notes.append(f"{kname}=MISSING")
            continue

        all_ok = True
        cyc_list: list[int] = []
        miss_list: list[int] = []
        bstall_list: list[int] = []
        bconf_list: list[int] = []
        br_list: list[int] = []
        err_msg = ""

        for t_idx, tv in enumerate(tests):
            imem = {int(k): v for k, v in tv["init_mem"].items()}
            iregs = {int(k): v for k, v in tv["init_regs"].items()}
            res = _vliw_simulate(prog, imem, iregs)
            if not res.get("halted"):
                all_ok = False
                err_msg = f"test {t_idx}: {res.get('error')}"
                break
            ob, ol = tv["out_base"], tv["out_len"]
            got = [res["memory"].get(ob + i, 0) for i in range(ol)]
            if got != tv["expected_out"]:
                all_ok = False
                err_msg = f"test {t_idx}: output mismatch"
                break
            if "expected_out2" in tv:
                ob2, ol2 = tv["out_base2"], tv["out_len2"]
                got2 = [res["memory"].get(ob2 + i, 0) for i in range(ol2)]
                if got2 != tv["expected_out2"]:
                    all_ok = False
                    err_msg = f"test {t_idx}: output2 mismatch"
                    break
            cyc_list.append(int(res["cycles"]))
            miss_list.append(int(res["l1_misses"]))
            bstall_list.append(int(res["bank_stall_cycles"]))
            bconf_list.append(int(res["bank_conflicts"]))
            br_list.append(int(res["branch_penalty_cycles"]))

        if not all_ok:
            per_k[kname] = {"ok": False, "score": 0.0, "error": err_msg}
            notes.append(f"{kname}=FAIL({err_msg})")
            continue

        n_t = len(cyc_list)
        avg_c = sum(cyc_list) / n_t
        avg_m = sum(miss_list) / n_t
        avg_bs = sum(bstall_list) / n_t
        avg_bc = sum(bconf_list) / n_t
        avg_br = sum(br_list) / n_t

        ratio = avg_c / max(1.0, c_roof)
        if ratio <= 1.0:
            k_score = 25.0
        else:
            k_score = round(max(0.0, min(25.0, 25.0 * ((c_roof / avg_c) ** _ROOFLINE_EXPONENT))), 2)

        total_score += k_score
        per_k[kname] = {
            "ok": True,
            "score": k_score,
            "avg_cycles": round(avg_c, 1),
            "roofline_cycles": c_roof,
            "ratio": round(ratio, 3),
            "avg_l1_misses": round(avg_m, 1),
            "avg_bank_stalls": round(avg_bs, 1),
            "avg_bank_conflicts": round(avg_bc, 1),
            "avg_branch_penalties": round(avg_br, 1),
            "bundles": len(prog),
        }
        notes.append(
            f"{kname}={k_score:.2f}/25 (cyc={avg_c:.0f}/{c_roof:.0f}, "
            f"miss={avg_m:.0f}, bst={avg_bs:.0f})"
        )

    score = round(min(100.0, total_score), 2)
    return {
        "score": score,
        "max_points": 100,
        "detail": "; ".join(notes),
        "metrics": {"kernels": per_k},
    }


# ============================================================================
# SMOKE SOLVERS: `naive` (Basic Un-Unrolled Scalar) & `heuristic` (List-Scheduled VLIW)
# Strictly 12 registers R0..R11; reads ONLY data.json (ZERO secret peeking!)
# ============================================================================

_NOP = ["NOP"]


def _B(a0: Any = None, a1: Any = None, m: Any = None, mem: Any = None) -> list[Any]:
    return [a0 or _NOP, a1 or _NOP, m or _NOP, mem or _NOP]


def _vliw_list_schedule(
    ops: list[tuple[str, list[Any], tuple[int, ...], int, int]],
    *,
    append_halt: bool = False,
) -> list[list[Any]]:
    """Basic cycle-aware greedy list scheduler for straight-line VLIW blocks (no bank-conflict opt)."""
    n = len(ops)
    preds: list[list[tuple[int, int]]] = [[] for _ in range(n)]
    succs: list[list[tuple[int, int]]] = [[] for _ in range(n)]
    last_write: dict[int, tuple[int, int]] = {}
    last_reads: dict[int, list[int]] = {}
    last_mem_op: int | None = None

    def _add_edge(u: int, v: int, d: int) -> None:
        preds[v].append((u, d))
        succs[u].append((v, d))

    for i, (kind, ins, r_regs, w_reg, lat) in enumerate(ops):
        for r in r_regs:
            if r != 0 and r in last_write:
                u, ulat = last_write[r]
                _add_edge(u, i, ulat)
        if w_reg != 0:
            if w_reg in last_write:
                u, ulat = last_write[w_reg]
                _add_edge(u, i, ulat)
            for u in last_reads.get(w_reg, ()):
                if u != i:
                    _add_edge(u, i, 0)
        if kind in ("LD", "ST"):
            if last_mem_op is not None:
                _add_edge(last_mem_op, i, 1)
            last_mem_op = i
        for r in r_regs:
            if r != 0:
                last_reads.setdefault(r, []).append(i)
        if w_reg != 0:
            last_write[w_reg] = (i, lat)
            last_reads[w_reg] = []

    height = [0] * n
    for i in range(n - 1, -1, -1):
        h = ops[i][4]
        for v, d in succs[i]:
            cand = d + height[v]
            if cand > h:
                h = cand
        height[i] = h

    rem_preds = [len(preds[i]) for i in range(n)]
    earliest = [0] * n
    ready = [i for i in range(n) if rem_preds[i] == 0]

    bundles: list[list[Any]] = []
    written_in_c: list[set[int]] = []

    def _ensure(c: int) -> None:
        while len(bundles) <= c:
            bundles.append([_NOP, _NOP, _NOP, _NOP])
            written_in_c.append(set())

    unscheduled = n
    cur_c = 0
    while unscheduled > 0:
        _ensure(cur_c)
        placed = True
        while placed:
            placed = False
            avail = [i for i in ready if earliest[i] <= cur_c]
            avail.sort(key=lambda i: (-height[i], i))
            for i in avail:
                kind, ins, _, w_reg, _ = ops[i]
                if w_reg != 0 and w_reg in written_in_c[cur_c]:
                    continue
                slot = -1
                if kind == "ALU":
                    if bundles[cur_c][0] == _NOP:
                        slot = 0
                    elif bundles[cur_c][1] == _NOP:
                        slot = 1
                elif kind == "MUL":
                    if bundles[cur_c][2] == _NOP:
                        slot = 2
                else:
                    if bundles[cur_c][3] == _NOP:
                        slot = 3
                if slot < 0:
                    continue
                bundles[cur_c][slot] = ins
                if w_reg != 0:
                    written_in_c[cur_c].add(w_reg)
                ready.remove(i)
                unscheduled -= 1
                placed = True
                for v, d in succs[i]:
                    if cur_c + d > earliest[v]:
                        earliest[v] = cur_c + d
                    rem_preds[v] -= 1
                    if rem_preds[v] == 0:
                        ready.append(v)
        cur_c += 1

    while bundles and bundles[-1] == [_NOP, _NOP, _NOP, _NOP]:
        bundles.pop()
    if append_halt:
        bundles.append(_B(None, None, None, ["HALT"]))
    return bundles


# --- Kernel 1: fft64 (12 regs R0..R11) ---

def _build_fft64_naive(cfg: dict[str, Any]) -> list[list[Any]]:
    """Naive un-unrolled 6-stage 64-pt FFT using strictly R1..R11 (basic pointer-stepped 1-bf loop)."""
    q = cfg["q_shift"]
    im_off = cfg["im_base"] - cfg["re_base"]
    wre_base = cfg["wre_base"]
    wim_rel = cfg["wim_base"] - wre_base
    p: list[list[Any]] = []
    # R1 = re_base (preserved throughout all 6 stages)
    for s in range(6):
        half = 1 << s
        m = half << 1
        tw_step = 32 >> s
        p.append(_B(["ADD", 2, 1, 0], ["ADDI", 11, 1, 64]))
        lbl_base = len(p)
        p.append(_B(["ADD", 4, 2, 0], ["ADDI", 3, 2, half]))
        p.append(_B(["MOVI", 7, wre_base]))
        lbl_k = len(p)
        ops_bf: list[tuple[str, list[Any], tuple[int, ...], int, int]] = [
            ("LD", ["LD", 8, 7, wim_rel], (7,), 8, 3),
            ("LD", ["LD", 9, 7, 0], (7,), 9, 3),
            ("LD", ["LD", 5, 4, half], (4,), 5, 3),
            ("LD", ["LD", 6, 4, im_off + half], (4,), 6, 3),
            ("MUL", ["MUL", 10, 5, 9], (5, 9), 10, 2),
            ("MUL", ["MUL", 11, 6, 8], (6, 8), 11, 2),
            ("ALU", ["SUB", 10, 10, 11], (10, 11), 10, 1),
            ("MUL", ["MUL", 11, 5, 8], (5, 8), 11, 2),
            ("MUL", ["MUL", 5, 6, 9], (6, 9), 5, 2),
            ("ALU", ["SRA", 10, 10, q], (10,), 10, 1),
            ("ALU", ["ADD", 11, 11, 5], (11, 5), 11, 1),
            ("ALU", ["SRA", 11, 11, q], (11,), 11, 1),
            ("LD", ["LD", 5, 4, 0], (4,), 5, 3),
            ("LD", ["LD", 6, 4, im_off], (4,), 6, 3),
            ("ALU", ["ADD", 8, 5, 10], (5, 10), 8, 1),
            ("ALU", ["SUB", 9, 5, 10], (5, 10), 9, 1),
            ("ALU", ["ADD", 10, 6, 11], (6, 11), 10, 1),
            ("ALU", ["SUB", 6, 6, 11], (6, 11), 6, 1),
            ("ST", ["ST", 8, 4, 0], (8, 4), 0, 1),
            ("ST", ["ST", 9, 4, half], (9, 4), 0, 1),
            ("ST", ["ST", 10, 4, im_off], (10, 4), 0, 1),
            ("ST", ["ST", 6, 4, im_off + half], (6, 4), 0, 1),
            ("ALU", ["ADDI", 4, 4, 1], (4,), 4, 1),
            ("ALU", ["ADDI", 7, 7, tw_step], (7,), 7, 1),
        ]
        p.extend(_vliw_list_schedule(ops_bf))
        p.append(_B(None, None, None, ["BLT", 4, 3, lbl_k]))
        p.append(_B(["ADDI", 2, 2, m], ["ADDI", 11, 1, 64]))
        p.append(_B(None, None, None, ["BLT", 2, 11, lbl_base]))
    p.append(_B(None, None, None, ["HALT"]))
    return p


def _build_fft64_heuristic(cfg: dict[str, Any]) -> list[list[Any]]:
    """Heuristic 12-reg VLIW FFT64: Stage 0+1 fused + twiddle-folded Stages 2..5 (5 passes total)."""
    q = cfg["q_shift"]
    re_base = cfg["re_base"]
    im_off = cfg["im_base"] - re_base
    wre = cfg["wre"]
    wim = cfg["wim"]
    sign_im = 1 if wim[16] > 0 else -1
    p: list[list[Any]] = []

    # Pass 1: Stage 0 + Stage 1 fused (16 groups of 4 complex elems) strictly in R1..R11!
    p.append(_B(["ADD", 2, 1, 0], ["ADDI", 3, 1, 64]))
    lbl_s01 = len(p)
    ops01: list[tuple[str, list[Any], tuple[int, ...], int, int]] = [
        ("LD", ["LD", 4, 2, 0], (2,), 4, 3),
        ("LD", ["LD", 5, 2, 1], (2,), 5, 3),
        ("LD", ["LD", 6, 2, 2], (2,), 6, 3),
        ("LD", ["LD", 7, 2, 3], (2,), 7, 3),
        ("ALU", ["ADD", 8, 4, 5], (4, 5), 8, 1),    # a0r
        ("ALU", ["SUB", 9, 4, 5], (4, 5), 9, 1),    # a1r
        ("ALU", ["ADD", 10, 6, 7], (6, 7), 10, 1),  # a2r
        ("ALU", ["SUB", 11, 6, 7], (6, 7), 11, 1),  # a3r
        ("ALU", ["ADD", 4, 8, 10], (8, 10), 4, 1),  # re_out[0]
        ("ALU", ["SUB", 5, 8, 10], (8, 10), 5, 1),  # re_out[2]
        ("ST", ["ST", 4, 2, 0], (4, 2), 0, 1),
        ("ST", ["ST", 5, 2, 2], (5, 2), 0, 1),
        ("LD", ["LD", 4, 2, im_off], (2,), 4, 3),
        ("LD", ["LD", 5, 2, im_off + 1], (2,), 5, 3),
        ("LD", ["LD", 6, 2, im_off + 2], (2,), 6, 3),
        ("LD", ["LD", 7, 2, im_off + 3], (2,), 7, 3),
        ("ALU", ["ADD", 8, 4, 5], (4, 5), 8, 1),    # a0i
        ("ALU", ["SUB", 1, 4, 5], (4, 5), 1, 1),    # a1i
        ("ALU", ["ADD", 10, 6, 7], (6, 7), 10, 1),  # a2i
        ("ALU", ["SUB", 4, 6, 7], (6, 7), 4, 1),    # a3i
        ("ALU", ["ADD", 5, 8, 10], (8, 10), 5, 1),  # im_out[0]
        ("ALU", ["SUB", 6, 8, 10], (8, 10), 6, 1),  # im_out[2]
        ("ST", ["ST", 5, 2, im_off], (5, 2), 0, 1),
        ("ST", ["ST", 6, 2, im_off + 2], (6, 2), 0, 1),
    ]
    if sign_im > 0:
        ops01.extend([
            ("ALU", ["SUB", 5, 9, 4], (9, 4), 5, 1),
            ("ALU", ["ADD", 6, 9, 4], (9, 4), 6, 1),
            ("ALU", ["ADD", 7, 1, 11], (1, 11), 7, 1),
            ("ALU", ["SUB", 8, 1, 11], (1, 11), 8, 1),
        ])
    else:
        ops01.extend([
            ("ALU", ["ADD", 5, 9, 4], (9, 4), 5, 1),
            ("ALU", ["SUB", 6, 9, 4], (9, 4), 6, 1),
            ("ALU", ["SUB", 7, 1, 11], (1, 11), 7, 1),
            ("ALU", ["ADD", 8, 1, 11], (1, 11), 8, 1),
        ])
    ops01.extend([
        ("ST", ["ST", 5, 2, 1], (5, 2), 0, 1),
        ("ST", ["ST", 6, 2, 3], (6, 2), 0, 1),
        ("ST", ["ST", 7, 2, im_off + 1], (7, 2), 0, 1),
        ("ST", ["ST", 8, 2, im_off + 3], (8, 2), 0, 1),
        ("ALU", ["ADDI", 2, 2, 4], (2,), 2, 1),
    ])
    p.extend(_vliw_list_schedule(ops01))
    p.append(_B(None, None, None, ["BLT", 2, 3, lbl_s01]))

    # Stage 2 (half=4, 8 blocks of 4): loop over base=0..56 step 8, unroll k=0..3 with bank interleaving!
    p.append(_B(["MOVI", 1, re_base], ["MOVI", 2, re_base + 64]))
    lbl_s2 = len(p)
    w8r, w8i = wre[8], wim[8]
    w24r, w24i = wre[24], wim[24]
    ops_s2: list[tuple[str, list[Any], tuple[int, ...], int, int]] = [
        # k=0 (tw=0, bank 0/4) + k=2 (tw=16, bank 2/6) interleaved
        ("LD", ["LD", 3, 1, 0], (1,), 3, 3),
        ("LD", ["LD", 4, 1, 4], (1,), 4, 3),
        ("LD", ["LD", 5, 1, 2], (1,), 5, 3),
        ("LD", ["LD", 6, 1, 6], (1,), 6, 3),
        ("LD", ["LD", 7, 1, im_off], (1,), 7, 3),
        ("LD", ["LD", 8, 1, im_off + 4], (1,), 8, 3),
        ("LD", ["LD", 9, 1, im_off + 2], (1,), 9, 3),
        ("LD", ["LD", 10, 1, im_off + 6], (1,), 10, 3),
        ("ALU", ["ADD", 11, 3, 4], (3, 4), 11, 1),
        ("ALU", ["SUB", 3, 3, 4], (3, 4), 3, 1),
        ("ALU", ["ADD", 4, 7, 8], (7, 8), 4, 1),
        ("ALU", ["SUB", 7, 7, 8], (7, 8), 7, 1),
        ("ST", ["ST", 11, 1, 0], (11, 1), 0, 1),
        ("ST", ["ST", 3, 1, 4], (3, 1), 0, 1),
        ("ST", ["ST", 4, 1, im_off], (4, 1), 0, 1),
        ("ST", ["ST", 7, 1, im_off + 4], (7, 1), 0, 1),
        ("ALU", ["SUB" if sign_im > 0 else "ADD", 3, 5, 10], (5, 10), 3, 1),
        ("ALU", ["ADD" if sign_im > 0 else "SUB", 4, 5, 10], (5, 10), 4, 1),
        ("ALU", ["ADD" if sign_im > 0 else "SUB", 7, 9, 6], (9, 6), 7, 1),
        ("ALU", ["SUB" if sign_im > 0 else "ADD", 8, 9, 6], (9, 6), 8, 1),
        ("ST", ["ST", 3, 1, 2], (3, 1), 0, 1),
        ("ST", ["ST", 4, 1, 6], (4, 1), 0, 1),
        ("ST", ["ST", 7, 1, im_off + 2], (7, 1), 0, 1),
        ("ST", ["ST", 8, 1, im_off + 6], (8, 1), 0, 1),
        # k=1 (tw=8, banks 1/5) + k=3 (tw=24, banks 3/7)
        ("LD", ["LD", 3, 1, 5], (1,), 3, 3),
        ("LD", ["LD", 4, 1, 7], (1,), 4, 3),
        ("LD", ["LD", 5, 1, 1], (1,), 5, 3),
        ("LD", ["LD", 6, 1, 3], (1,), 6, 3),
        ("LD", ["LD", 7, 1, im_off + 5], (1,), 7, 3),
        ("LD", ["LD", 8, 1, im_off + 7], (1,), 8, 3),
        ("LD", ["LD", 9, 1, im_off + 1], (1,), 9, 3),
        ("LD", ["LD", 10, 1, im_off + 3], (1,), 10, 3),
        ("MUL", ["MULI", 11, 3, w8r], (3,), 11, 2),
        ("MUL", ["MULI", 3, 3, w8i], (3,), 3, 2),
        ("MUL", ["MULI", 2, 7, w8i], (7,), 2, 2),
        ("MUL", ["MULI", 7, 7, w8r], (7,), 7, 2),
        ("ALU", ["SUB", 11, 11, 2], (11, 2), 11, 1),
        ("ALU", ["ADD", 3, 3, 7], (3, 7), 3, 1),
        ("ALU", ["SRA", 11, 11, q], (11,), 11, 1),
        ("ALU", ["SRA", 3, 3, q], (3,), 3, 1),
        ("ALU", ["ADD", 2, 5, 11], (5, 11), 2, 1),
        ("ALU", ["SUB", 5, 5, 11], (5, 11), 5, 1),
        ("ALU", ["ADD", 7, 9, 3], (9, 3), 7, 1),
        ("ALU", ["SUB", 9, 9, 3], (9, 3), 9, 1),
        ("ST", ["ST", 2, 1, 1], (2, 1), 0, 1),
        ("ST", ["ST", 5, 1, 5], (5, 1), 0, 1),
        ("ST", ["ST", 7, 1, im_off + 1], (7, 1), 0, 1),
        ("ST", ["ST", 9, 1, im_off + 5], (9, 1), 0, 1),
        ("MUL", ["MULI", 11, 4, w24r], (4,), 11, 2),
        ("MUL", ["MULI", 4, 4, w24i], (4,), 4, 2),
        ("MUL", ["MULI", 2, 8, w24i], (8,), 2, 2),
        ("MUL", ["MULI", 8, 8, w24r], (8,), 8, 2),
        ("ALU", ["SUB", 11, 11, 2], (11, 2), 11, 1),
        ("ALU", ["ADD", 4, 4, 8], (4, 8), 4, 1),
        ("ALU", ["SRA", 11, 11, q], (11,), 11, 1),
        ("ALU", ["SRA", 4, 4, q], (4,), 4, 1),
        ("ALU", ["ADD", 2, 6, 11], (6, 11), 2, 1),
        ("ALU", ["SUB", 6, 6, 11], (6, 11), 6, 1),
        ("ALU", ["ADD", 8, 10, 4], (10, 4), 8, 1),
        ("ALU", ["SUB", 10, 10, 4], (10, 4), 10, 1),
        ("ST", ["ST", 2, 1, 3], (2, 1), 0, 1),
        ("ST", ["ST", 6, 1, 7], (6, 1), 0, 1),
        ("ST", ["ST", 8, 1, im_off + 3], (8, 1), 0, 1),
        ("ST", ["ST", 10, 1, im_off + 7], (10, 1), 0, 1),
        ("ALU", ["ADDI", 1, 1, 8], (1,), 1, 1),
        ("ALU", ["MOVI", 2, re_base + 64], (), 2, 1),
    ]
    p.extend(_vliw_list_schedule(ops_s2))
    p.append(_B(None, None, None, ["BLT", 1, 2, lbl_s2]))

    # Stages 3, 4, 5 (half = 8, 16, 32; tw_step = 4, 2, 1):
    # Constant-folded MULI twiddles (0 twiddle L1 misses!), grouped in 3-or-2 bank-staggered
    # butterflies per inner block so consecutive same-bank LD/ST stalls are reduced while still
    # executing 5 separate memory passes (no Radix-4 fusion of stages 2+3 / 4+5).
    for half, tw_step in ((8, 4), (16, 2), (32, 1)):
        m = half << 1
        # Partition k = 0..half-1 into chunks of 3 (with trailing 2 when half % 3 == 2: 8=3+3+2, 16=3*5+1?
        # Better: 8 = 2+3+3, 16 = 3+3+3+3+2+2, 32 = 3*10+2; chunks of size 2 or 3!)
        chunks: list[tuple[int, ...]] = []
        kk = 0
        while kk < half:
            rem = half - kk
            if rem == 4:
                chunks.append((kk, kk + 1))
                chunks.append((kk + 2, kk + 3))
                kk += 4
            elif rem == 2:
                chunks.append((kk, kk + 1))
                kk += 2
            else:
                chunks.append((kk, kk + 1, kk + 2))
                kk += 3

        for ch in chunks:
            k0 = ch[0]
            p.append(_B(["MOVI", 1, re_base + k0]))
            lbl_blk = len(p)
            ops_p: list[tuple[str, list[Any], tuple[int, ...], int, int]] = []
            if len(ch) == 3:
                # 3-butterfly bank-staggered group (banks b, b+1, b+2 -> dist 3 > 2 -> 0 bank conflicts!)
                # Load vr0..2 into R3..5, vi0..2 into R6..8; compute (tr,ti) in-place using only R9,R10,R11,R2!
                ops_p.extend([
                    ("LD", ["LD", 3, 1, half], (1,), 3, 3),
                    ("LD", ["LD", 4, 1, half + 1], (1,), 4, 3),
                    ("LD", ["LD", 5, 1, half + 2], (1,), 5, 3),
                    ("LD", ["LD", 6, 1, im_off + half], (1,), 6, 3),
                    ("LD", ["LD", 7, 1, im_off + half + 1], (1,), 7, 3),
                    ("LD", ["LD", 8, 1, im_off + half + 2], (1,), 8, 3),
                ])
                for idx, kv in enumerate(ch):
                    vr_r, vi_r = 3 + idx, 6 + idx
                    tw = kv * tw_step
                    wr, wi = wre[tw], wim[tw]
                    if tw == 0:
                        pass
                    elif tw == 16:
                        if sign_im > 0:
                            ops_p.extend([
                                ("ALU", ["SUB", 9, 0, vi_r], (vi_r,), 9, 1),
                                ("ALU", ["ADD", vi_r, vr_r, 0], (vr_r,), vi_r, 1),
                                ("ALU", ["ADD", vr_r, 9, 0], (9,), vr_r, 1),
                            ])
                        else:
                            ops_p.extend([
                                ("ALU", ["ADD", 9, vi_r, 0], (vi_r,), 9, 1),
                                ("ALU", ["SUB", vi_r, 0, vr_r], (vr_r,), vi_r, 1),
                                ("ALU", ["ADD", vr_r, 9, 0], (9,), vr_r, 1),
                            ])
                    else:
                        ops_p.extend([
                            ("MUL", ["MULI", 9, vr_r, wr], (vr_r,), 9, 2),
                            ("MUL", ["MULI", 10, vi_r, wi], (vi_r,), 10, 2),
                            ("MUL", ["MULI", 11, vr_r, wi], (vr_r,), 11, 2),
                            ("MUL", ["MULI", 2, vi_r, wr], (vi_r,), 2, 2),
                            ("ALU", ["SUB", vr_r, 9, 10], (9, 10), vr_r, 1),
                            ("ALU", ["ADD", vi_r, 11, 2], (11, 2), vi_r, 1),
                            ("ALU", ["SRA", vr_r, vr_r, q], (vr_r,), vr_r, 1),
                            ("ALU", ["SRA", vi_r, vi_r, q], (vi_r,), vi_r, 1),
                        ])
                # Load ur0..2, compute & store re[i], re[j] while preloading ui0..2 right after re[i] stores!
                ops_p.extend([
                    ("LD", ["LD", 9, 1, 0], (1,), 9, 3),
                    ("LD", ["LD", 10, 1, 1], (1,), 10, 3),
                    ("LD", ["LD", 11, 1, 2], (1,), 11, 3),
                    ("ALU", ["ADD", 2, 9, 3], (9, 3), 2, 1),
                    ("ALU", ["SUB", 3, 9, 3], (9, 3), 3, 1),
                    ("ALU", ["ADD", 9, 10, 4], (10, 4), 9, 1),
                    ("ALU", ["SUB", 4, 10, 4], (10, 4), 4, 1),
                    ("ALU", ["ADD", 10, 11, 5], (11, 5), 10, 1),
                    ("ALU", ["SUB", 5, 11, 5], (11, 5), 5, 1),
                    ("ST", ["ST", 2, 1, 0], (2, 1), 0, 1),
                    ("ST", ["ST", 9, 1, 1], (9, 1), 0, 1),
                    ("ST", ["ST", 10, 1, 2], (10, 1), 0, 1),
                    ("ST", ["ST", 3, 1, half], (3, 1), 0, 1),
                    ("ST", ["ST", 4, 1, half + 1], (4, 1), 0, 1),
                    ("ST", ["ST", 5, 1, half + 2], (5, 1), 0, 1),
                    ("LD", ["LD", 3, 1, im_off], (1,), 3, 3),
                    ("LD", ["LD", 4, 1, im_off + 1], (1,), 4, 3),
                    ("LD", ["LD", 5, 1, im_off + 2], (1,), 5, 3),
                    ("ALU", ["ADD", 2, 3, 6], (3, 6), 2, 1),
                    ("ALU", ["SUB", 6, 3, 6], (3, 6), 6, 1),
                    ("ALU", ["ADD", 9, 4, 7], (4, 7), 9, 1),
                    ("ALU", ["SUB", 7, 4, 7], (4, 7), 7, 1),
                    ("ALU", ["ADD", 10, 5, 8], (5, 8), 10, 1),
                    ("ALU", ["SUB", 8, 5, 8], (5, 8), 8, 1),
                    ("ST", ["ST", 2, 1, im_off], (2, 1), 0, 1),
                    ("ST", ["ST", 9, 1, im_off + 1], (9, 1), 0, 1),
                    ("ST", ["ST", 10, 1, im_off + 2], (10, 1), 0, 1),
                    ("ST", ["ST", 6, 1, im_off + half], (6, 1), 0, 1),
                    ("ST", ["ST", 7, 1, im_off + half + 1], (7, 1), 0, 1),
                    ("ST", ["ST", 8, 1, im_off + half + 2], (8, 1), 0, 1),
                ])
            else:
                # 2-butterfly tail group (ch = (k0, k0+1))
                tw0, tw1 = ch[0] * tw_step, ch[1] * tw_step
                wr0, wi0 = wre[tw0], wim[tw0]
                wr1, wi1 = wre[tw1], wim[tw1]
                ops_p.extend([
                    ("LD", ["LD", 3, 1, half], (1,), 3, 3),
                    ("LD", ["LD", 4, 1, half + 1], (1,), 4, 3),
                    ("LD", ["LD", 5, 1, 0], (1,), 5, 3),
                    ("LD", ["LD", 6, 1, 1], (1,), 6, 3),
                    ("LD", ["LD", 7, 1, im_off + half], (1,), 7, 3),
                    ("LD", ["LD", 8, 1, im_off + half + 1], (1,), 8, 3),
                    ("LD", ["LD", 9, 1, im_off], (1,), 9, 3),
                    ("LD", ["LD", 10, 1, im_off + 1], (1,), 10, 3),
                ])
                for bfi, (vr_r, vi_r, ur_r, ui_r, wr, wi, tw) in enumerate((
                    (3, 7, 5, 9, wr0, wi0, tw0),
                    (4, 8, 6, 10, wr1, wi1, tw1),
                )):
                    if tw == 0:
                        ops_p.extend([
                            ("ALU", ["ADD", 11, ur_r, vr_r], (ur_r, vr_r), 11, 1),
                            ("ALU", ["SUB", vr_r, ur_r, vr_r], (ur_r, vr_r), vr_r, 1),
                            ("ALU", ["ADD", 2, ui_r, vi_r], (ui_r, vi_r), 2, 1),
                            ("ALU", ["SUB", vi_r, ui_r, vi_r], (ui_r, vi_r), vi_r, 1),
                            ("ALU", ["ADD", ur_r, 11, 0], (11,), ur_r, 1),
                            ("ALU", ["ADD", ui_r, 2, 0], (2,), ui_r, 1),
                        ])
                    elif tw == 16:
                        ops_p.extend([
                            ("ALU", ["SUB" if sign_im > 0 else "ADD", 11, ur_r, vi_r], (ur_r, vi_r), 11, 1),
                            ("ALU", ["ADD" if sign_im > 0 else "SUB", 2, ur_r, vi_r], (ur_r, vi_r), 2, 1),
                            ("ALU", ["ADD" if sign_im > 0 else "SUB", vi_r, ui_r, vr_r], (ui_r, vr_r), vi_r, 1),
                            ("ALU", ["SUB" if sign_im > 0 else "ADD", ui_r, ui_r, vr_r], (ui_r, vr_r), ui_r, 1),
                            ("ALU", ["ADD", ur_r, 11, 0], (11,), ur_r, 1),
                            ("ALU", ["ADD", vr_r, 2, 0], (2,), vr_r, 1),
                            ("ALU", ["ADD", 11, ui_r, 0], (ui_r,), 11, 1),
                            ("ALU", ["ADD", ui_r, vi_r, 0], (vi_r,), ui_r, 1),
                            ("ALU", ["ADD", vi_r, 11, 0], (11,), vi_r, 1),
                        ])
                    else:
                        ops_p.extend([
                            ("MUL", ["MULI", 11, vr_r, wr], (vr_r,), 11, 2),
                            ("MUL", ["MULI", vr_r, vr_r, wi], (vr_r,), vr_r, 2),
                            ("MUL", ["MULI", 2, vi_r, wi], (vi_r,), 2, 2),
                            ("MUL", ["MULI", vi_r, vi_r, wr], (vi_r,), vi_r, 2),
                            ("ALU", ["SUB", 11, 11, 2], (11, 2), 11, 1),
                            ("ALU", ["ADD", vr_r, vr_r, vi_r], (vr_r, vi_r), vr_r, 1),
                            ("ALU", ["SRA", 11, 11, q], (11,), 11, 1),
                            ("ALU", ["SRA", vr_r, vr_r, q], (vr_r,), vr_r, 1),
                            ("ALU", ["ADD", 2, ur_r, 11], (ur_r, 11), 2, 1),
                            ("ALU", ["SUB", 11, ur_r, 11], (ur_r, 11), 11, 1),
                            ("ALU", ["ADD", vi_r, ui_r, vr_r], (ui_r, vr_r), vi_r, 1),
                            ("ALU", ["SUB", ui_r, ui_r, vr_r], (ui_r, vr_r), ui_r, 1),
                            ("ALU", ["ADD", ur_r, 2, 0], (2,), ur_r, 1),
                            ("ALU", ["ADD", vr_r, 11, 0], (11,), vr_r, 1),
                            ("ALU", ["ADD", 11, ui_r, 0], (ui_r,), 11, 1),
                            ("ALU", ["ADD", ui_r, vi_r, 0], (vi_r,), ui_r, 1),
                            ("ALU", ["ADD", vi_r, 11, 0], (11,), vi_r, 1),
                        ])
                ops_p.extend([
                    ("ST", ["ST", 5, 1, 0], (5, 1), 0, 1),
                    ("ST", ["ST", 6, 1, 1], (6, 1), 0, 1),
                    ("ST", ["ST", 3, 1, half], (3, 1), 0, 1),
                    ("ST", ["ST", 4, 1, half + 1], (4, 1), 0, 1),
                    ("ST", ["ST", 9, 1, im_off], (9, 1), 0, 1),
                    ("ST", ["ST", 10, 1, im_off + 1], (10, 1), 0, 1),
                    ("ST", ["ST", 7, 1, im_off + half], (7, 1), 0, 1),
                    ("ST", ["ST", 8, 1, im_off + half + 1], (8, 1), 0, 1),
                ])
            if half < 32:
                ops_p.append(("ALU", ["ADDI", 1, 1, m], (1,), 1, 1))
                ops_p.append(("ALU", ["MOVI", 2, re_base + 64], (), 2, 1))
            p.extend(_vliw_list_schedule(ops_p))
            if half < 32:
                p.append(_B(None, None, None, ["BLT", 1, 2, lbl_blk]))

    p.append(_B(None, None, None, ["HALT"]))
    return p


# --- Kernel 2: gemm16 (12 regs R0..R11 + 128-word 2-way L1) ---

def _build_gemm16_naive(cfg: dict[str, Any]) -> list[list[Any]]:
    """Naive 2x-j i-k-j scalar GEMM16 in R1..R11 (zero blocking/packing)."""
    sh = cfg["gemm_shift"]
    a_end = cfg["a_base"] + 256
    c_end = cfg["c_base"] + 256
    p: list[list[Any]] = []
    # R1=a_row, R2=b_base, R3=c_row, R4=k, R5=a_val, R6=b_row, R7=j, R8..R11 scratch
    lbl_i = len(p)
    p.append(_B(["MOVI", 4, 0], ["ADD", 6, 2, 0]))
    lbl_k = len(p)
    p.append(_B(["ADD", 8, 1, 4], ["MOVI", 7, 0]))
    p.append(_B(None, None, None, ["LD", 5, 8, 0]))
    lbl_j = len(p)
    p.append(_B(["ADD", 8, 6, 7], ["ADD", 9, 3, 7]))
    p.append(_B(["ADDI", 7, 7, 2], None, None, ["LD", 10, 8, 0]))
    p.append(_B(None, None, None, ["LD", 11, 8, 1]))
    p.append(_B(None, None, ["MUL", 10, 5, 10], ["LD", 8, 9, 0]))
    p.append(_B(["ADD", 8, 8, 10], None, ["MUL", 11, 5, 11], ["LD", 10, 9, 1]))
    p.append(_B(["ADD", 10, 10, 11], ["MOVI", 11, 16], None, ["ST", 8, 9, 0]))
    p.append(_B(None, None, None, ["ST", 10, 9, 1]))
    p.append(_B(None, None, None, ["BLT", 7, 11, lbl_j]))
    p.append(_B(["ADDI", 4, 4, 1], ["ADDI", 6, 6, 16]))
    p.append(_B(None, None, None, ["BLT", 4, 11, lbl_k]))
    p.append(_B(["ADDI", 1, 1, 16], ["ADDI", 3, 3, 16]))
    p.append(_B(["MOVI", 11, a_end]))
    p.append(_B(None, None, None, ["BLT", 1, 11, lbl_i]))
    p.append(_B(["MOVI", 3, cfg["c_base"]], ["MOVI", 11, c_end]))
    lbl_sh = len(p)
    p.append(_B(None, None, None, ["LD", 8, 3, 0]))
    p.append(_B(["SRA", 8, 8, sh], ["ADDI", 3, 3, 1]))
    p.append(_B(None, None, None, ["ST", 8, 3, -1]))
    p.append(_B(None, None, None, ["BLT", 3, 11, lbl_sh]))
    p.append(_B(None, None, None, ["HALT"]))
    return p


def _build_gemm16_heuristic(cfg: dict[str, Any]) -> list[list[Any]]:
    """Heuristic 12-reg VLIW GEMM16: 16x4 B-panel pack + 2x2 register-blocked inner loop."""
    sh = cfg["gemm_shift"]
    a_base = cfg["a_base"]
    b_base = cfg["b_base"]
    c_base = cfg["c_base"]
    # Pack 16x4 B-panel aligned at scratch_base (64w = exact 8 lines = 1 full way of L1!)
    sp_base = cfg["scratch_base"]
    ca_off = c_base - a_base
    a_end = a_base + 256
    p: list[list[Any]] = []
    for j_off in (0, 4, 8, 12):
        # Pack B[:, j_off..j_off+3] -> sp_base[0..63]
        p.append(_B(["MOVI", 1, b_base + j_off], ["MOVI", 2, sp_base]))
        p.append(_B(["MOVI", 3, sp_base + 64]))
        lbl_pk = len(p)
        ops_pk: list[tuple[str, list[Any], tuple[int, ...], int, int]] = [
            ("LD", ["LD", 4, 1, 0], (1,), 4, 3),
            ("LD", ["LD", 5, 1, 1], (1,), 5, 3),
            ("LD", ["LD", 6, 1, 2], (1,), 6, 3),
            ("LD", ["LD", 7, 1, 3], (1,), 7, 3),
            ("ST", ["ST", 4, 2, 0], (4, 2), 0, 1),
            ("ST", ["ST", 5, 2, 1], (5, 2), 0, 1),
            ("ST", ["ST", 6, 2, 2], (6, 2), 0, 1),
            ("ST", ["ST", 7, 2, 3], (7, 2), 0, 1),
            ("ALU", ["ADDI", 1, 1, 16], (1,), 1, 1),
            ("ALU", ["ADDI", 2, 2, 4], (2,), 2, 1),
        ]
        p.extend(_vliw_list_schedule(ops_pk))
        p.append(_B(None, None, None, ["BLT", 2, 3, lbl_pk]))

        # Loop over 8 row-pairs (i=0,2,...,14), reusing L1-hot A[i..i+1] across j_sub=0 and j_sub=2!
        p.append(_B(["MOVI", 1, a_base]))
        lbl_i = len(p)
        for j_sub in (0, 2):
            ops_j: list[tuple[str, list[Any], tuple[int, ...], int, int]] = [
                ("ALU", ["MOVI", 4, 0], (), 4, 1),
                ("ALU", ["MOVI", 5, 0], (), 5, 1),
                ("ALU", ["MOVI", 6, 0], (), 6, 1),
                ("ALU", ["MOVI", 7, 0], (), 7, 1),
            ]
            for step in range(16):
                bp = sp_base + step * 4 + j_sub
                ops_j.extend([
                    ("LD", ["LD", 2, 1, step], (1,), 2, 3),
                    ("LD", ["LD", 8, 0, bp], (), 8, 3),
                    ("LD", ["LD", 9, 0, bp + 1], (), 9, 3),
                    ("LD", ["LD", 3, 1, step + 16], (1,), 3, 3),
                    ("MUL", ["MUL", 10, 2, 8], (2, 8), 10, 2),
                    ("MUL", ["MUL", 11, 2, 9], (2, 9), 11, 2),
                    ("ALU", ["ADD", 4, 4, 10], (4, 10), 4, 1),
                    ("MUL", ["MUL", 10, 3, 8], (3, 8), 10, 2),
                    ("ALU", ["ADD", 5, 5, 11], (5, 11), 5, 1),
                    ("MUL", ["MUL", 11, 3, 9], (3, 9), 11, 2),
                    ("ALU", ["ADD", 6, 6, 10], (6, 10), 6, 1),
                    ("ALU", ["ADD", 7, 7, 11], (7, 11), 7, 1),
                ])
            c_off = ca_off + j_off + j_sub
            ops_j.extend([
                ("ALU", ["SRA", 4, 4, sh], (4,), 4, 1),
                ("ALU", ["SRA", 5, 5, sh], (5,), 5, 1),
                ("ALU", ["SRA", 6, 6, sh], (6,), 6, 1),
                ("ALU", ["SRA", 7, 7, sh], (7,), 7, 1),
                ("ST", ["ST", 4, 1, c_off], (4, 1), 0, 1),
                ("ST", ["ST", 5, 1, c_off + 1], (5, 1), 0, 1),
                ("ST", ["ST", 6, 1, c_off + 16], (6, 1), 0, 1),
                ("ST", ["ST", 7, 1, c_off + 17], (7, 1), 0, 1),
            ])
            if j_sub == 2:
                ops_j.extend([
                    ("ALU", ["ADDI", 1, 1, 32], (1,), 1, 1),
                    ("ALU", ["MOVI", 2, a_end], (), 2, 1),
                ])
            p.extend(_vliw_list_schedule(ops_j))
        p.append(_B(None, None, None, ["BLT", 1, 2, lbl_i]))
    p.append(_B(None, None, None, ["HALT"]))
    return p


# --- Kernel 3: spmv_irreg (12 regs R0..R11) ---

def _build_spmv_naive(cfg: dict[str, Any]) -> list[list[Any]]:
    """Naive un-unrolled pointer-stepped CSR SpMV using strictly R1..R11."""
    sh = cfg["spmv_shift"]
    x_base = cfg["x_base"]
    p: list[list[Any]] = []
    # R1=rp_ptr, R2=col_ptr, R3=val_ptr, R5=y_ptr, R6=y_end, R7=k, R8=k_end, R9=acc
    p.append(_B(["ADD", 6, 5, 6], None, None, ["LD", 7, 1, 0]))
    p.append(_B(["ADD", 2, 2, 7], ["ADD", 3, 3, 7]))
    lbl_row = len(p)
    p.append(_B(["MOVI", 9, 0], ["ADDI", 1, 1, 1], None, ["LD", 8, 1, 1]))
    j_empty = len(p)
    p.append(_B(None, None, None, ["BGE", 7, 8, 0]))
    lbl_k = len(p)
    p.append(_B(["ADDI", 7, 7, 1], ["ADDI", 2, 2, 1], None, ["LD", 10, 2, 0]))
    p.append(_B(["ADDI", 3, 3, 1], None, None, ["LD", 11, 3, 0]))
    p.append(_B(None, None, None, ["LD", 10, 10, x_base]))
    p.append(_B(None, None, ["MUL", 10, 11, 10]))
    p.append(_B(["ADD", 9, 9, 10], None, None, ["BLT", 7, 8, lbl_k]))
    lbl_done = len(p)
    p[j_empty][3][3] = lbl_done
    if sh > 0:
        p.append(_B(["SRA", 9, 9, sh]))
    p.append(_B(["ADDI", 5, 5, 1], None, None, ["ST", 9, 5, 0]))
    p.append(_B(None, None, None, ["BLT", 5, 6, lbl_row]))
    p.append(_B(None, None, None, ["HALT"]))
    return p


def _build_spmv_heuristic(cfg: dict[str, Any]) -> list[list[Any]]:
    """Heuristic 12-reg VLIW 4x/2x/1x CSR SpMV (bank-staggered col/val + prefetched row_ptr)."""
    sh = cfg["spmv_shift"]
    x_base = cfg["x_base"]
    y_end = cfg["y_base"] + 64
    # R1=rp_ptr(&row_ptr[r+2]), R2=k_cur(row_ptr[r+1]), R3=rem, R4=acc,
    # R5=y_ptr, R6=col_ptr, R7=val_ptr; R8..R11 = 4 scratch regs!
    p: list[list[Any]] = []
    p.append(_B(["ADD", 6, 2, 0], ["ADD", 7, 3, 0], None, ["LD", 8, 1, 0]))
    p.append(_B(["ADDI", 1, 1, 2], None, None, ["LD", 2, 1, 1]))
    p.append(_B(["ADD", 6, 6, 8], ["ADD", 7, 7, 8]))
    p.append(_B(["SUB", 3, 2, 8]))
    lbl_row = len(p)

    def _emit_row_end() -> None:
        if sh > 0:
            p.append(_B(["SRA", 4, 4, sh], ["MOVI", 9, y_end], None, ["LD", 8, 1, 0]))
        else:
            p.append(_B(["MOVI", 9, y_end], None, None, ["LD", 8, 1, 0]))
        p.append(_B(["ADDI", 5, 5, 1], ["ADDI", 1, 1, 1], None, ["ST", 4, 5, 0]))
        p.append(_B(["SUB", 3, 8, 2], ["ADD", 2, 8, 0]))
        p.append(_B(None, None, None, ["BLT", 5, 9, lbl_row]))
        p.append(_B(None, None, None, ["HALT"]))

    p.append(_B(["MOVI", 4, 0], ["MOVI", 8, 4]))
    j_lt4 = len(p)
    p.append(_B(None, None, None, ["BLT", 3, 8, 0]))
    lbl_4x = len(p)
    # 4-wide bank-staggered pipeline in 4 scratch regs (R8..R11):
    # col0, col1, col2 -> x[col0], val0 (dist 4!), col3, x[col1], val1, x[col2], val2, x[col3], val3!
    ops_4x: list[tuple[str, list[Any], tuple[int, ...], int, int]] = [
        ("LD", ["LD", 8, 6, 0], (6,), 8, 3),             # col0 (c0)
        ("LD", ["LD", 9, 6, 1], (6,), 9, 3),             # col1 (c1)
        ("LD", ["LD", 10, 6, 2], (6,), 10, 3),           # col2 (c2)
        ("LD", ["LD", 8, 8, x_base], (8,), 8, 3),        # x[col0] (c3)
        ("LD", ["LD", 11, 7, 0], (7,), 11, 3),           # val0 (c4, dist 4!)
        ("LD", ["LD", 9, 9, x_base], (9,), 9, 3),        # x[col1] (c5)
        ("MUL", ["MUL", 11, 11, 8], (11, 8), 11, 2),     # p0
        ("LD", ["LD", 8, 7, 1], (7,), 8, 3),             # val1 (c6, dist 5!)
        ("LD", ["LD", 10, 10, x_base], (10,), 10, 3),    # x[col2] (c7)
        ("ALU", ["ADD", 4, 4, 11], (4, 11), 4, 1),
        ("LD", ["LD", 11, 6, 3], (6,), 11, 3),           # col3 (c8)
        ("MUL", ["MUL", 8, 8, 9], (8, 9), 8, 2),         # p1
        ("LD", ["LD", 9, 7, 2], (7,), 9, 3),             # val2 (c9, dist 7!)
        ("ALU", ["ADD", 4, 4, 8], (4, 8), 4, 1),
        ("LD", ["LD", 11, 11, x_base], (11,), 11, 3),    # x[col3]
        ("MUL", ["MUL", 9, 9, 10], (9, 10), 9, 2),       # p2
        ("LD", ["LD", 8, 7, 3], (7,), 8, 3),             # val3 (dist >= 4!)
        ("ALU", ["ADD", 4, 4, 9], (4, 9), 4, 1),
        ("MUL", ["MUL", 8, 8, 11], (8, 11), 8, 2),       # p3
        ("ALU", ["ADD", 4, 4, 8], (4, 8), 4, 1),
        ("ALU", ["ADDI", 6, 6, 4], (6,), 6, 1),
        ("ALU", ["ADDI", 7, 7, 4], (7,), 7, 1),
        ("ALU", ["ADDI", 3, 3, -4], (3,), 3, 1),
        ("ALU", ["MOVI", 8, 4], (), 8, 1),
    ]
    p.extend(_vliw_list_schedule(ops_4x))
    p.append(_B(None, None, None, ["BGE", 3, 8, lbl_4x]))
    j_q_rem = len(p)
    p.append(_B(None, None, None, ["BNE", 3, 0, 0]))
    _emit_row_end()

    lbl_lt4 = len(p)
    p[j_lt4][3][3] = lbl_lt4
    p[j_q_rem][3][3] = lbl_lt4
    j_zero = len(p)
    p.append(_B(["MOVI", 8, 2], None, None, ["BEQ", 3, 0, 0]))
    j_lt2 = len(p)
    p.append(_B(None, None, None, ["BLT", 3, 8, 0]))
    ops_2x: list[tuple[str, list[Any], tuple[int, ...], int, int]] = [
        ("LD", ["LD", 8, 6, 0], (6,), 8, 3),
        ("LD", ["LD", 9, 6, 1], (6,), 9, 3),
        ("LD", ["LD", 8, 8, x_base], (8,), 8, 3),
        ("LD", ["LD", 10, 7, 0], (7,), 10, 3),
        ("LD", ["LD", 9, 9, x_base], (9,), 9, 3),
        ("LD", ["LD", 11, 7, 1], (7,), 11, 3),
        ("MUL", ["MUL", 10, 10, 8], (10, 8), 10, 2),
        ("MUL", ["MUL", 11, 11, 9], (11, 9), 11, 2),
        ("ALU", ["ADD", 4, 4, 10], (4, 10), 4, 1),
        ("ALU", ["ADD", 4, 4, 11], (4, 11), 4, 1),
        ("ALU", ["ADDI", 6, 6, 2], (6,), 6, 1),
        ("ALU", ["ADDI", 7, 7, 2], (7,), 7, 1),
        ("ALU", ["ADDI", 3, 3, -2], (3,), 3, 1),
    ]
    p.extend(_vliw_list_schedule(ops_2x))
    j_rem1 = len(p)
    p.append(_B(None, None, None, ["BNE", 3, 0, 0]))
    _emit_row_end()

    lbl_r1 = len(p)
    p[j_lt2][3][3] = lbl_r1
    p[j_rem1][3][3] = lbl_r1
    ops_r1: list[tuple[str, list[Any], tuple[int, ...], int, int]] = [
        ("LD", ["LD", 8, 6, 0], (6,), 8, 3),
        ("LD", ["LD", 8, 8, x_base], (8,), 8, 3),
        ("LD", ["LD", 10, 7, 0], (7,), 10, 3),
        ("MUL", ["MUL", 10, 10, 8], (10, 8), 10, 2),
        ("ALU", ["ADD", 4, 4, 10], (4, 10), 4, 1),
        ("ALU", ["ADDI", 6, 6, 1], (6,), 6, 1),
        ("ALU", ["ADDI", 7, 7, 1], (7,), 7, 1),
    ]
    p.extend(_vliw_list_schedule(ops_r1))
    lbl_st = len(p)
    p[j_zero][3][3] = lbl_st
    _emit_row_end()
    return p


# --- Kernel 4: bitonic128 (12 regs R0..R11 + 128-word L1) ---

def _build_bitonic128_naive(cfg: dict[str, Any]) -> list[list[Any]]:
    """Naive un-unrolled 7-stage Bitonic Sort (128 elems) using MIN/MAX in strictly R1..R11."""
    _ = cfg
    p: list[list[Any]] = []
    # R1=arr_base, R2=128, R3=k, R4=j, R5=base, R6=ptr_a, R7=ptr_b, R8=end_a, R9..R11 scratch
    p.append(_B(["MOVI", 3, 2]))
    lbl_k = len(p)
    p.append(_B(["SRA", 4, 3, 1]))
    lbl_j = len(p)
    p.append(_B(["MOVI", 5, 0]))
    lbl_base = len(p)
    p.append(_B(["AND", 9, 5, 3], ["ADD", 6, 1, 5]))
    p.append(_B(["ADD", 7, 6, 4], ["ADD", 8, 6, 4]))
    j_desc = len(p)
    p.append(_B(None, None, None, ["BNE", 9, 0, 0]))
    # Ascending block
    lbl_asc = len(p)
    p.append(_B(None, None, None, ["LD", 9, 6, 0]))
    p.append(_B(["ADDI", 6, 6, 1], ["ADDI", 7, 7, 1], None, ["LD", 10, 7, 0]))
    p.append(_B(["MIN", 11, 9, 10], ["MAX", 10, 9, 10]))
    p.append(_B(None, None, None, ["ST", 11, 6, -1]))
    p.append(_B(None, None, None, ["ST", 10, 7, -1]))
    p.append(_B(None, None, None, ["BLT", 6, 8, lbl_asc]))
    j_after = len(p)
    p.append(_B(None, None, None, ["JMP", 0]))
    # Descending block
    lbl_desc = len(p)
    p[j_desc][3][3] = lbl_desc
    p.append(_B(None, None, None, ["LD", 9, 6, 0]))
    p.append(_B(["ADDI", 6, 6, 1], ["ADDI", 7, 7, 1], None, ["LD", 10, 7, 0]))
    p.append(_B(["MIN", 11, 9, 10], ["MAX", 10, 9, 10]))
    p.append(_B(None, None, None, ["ST", 10, 6, -1]))
    p.append(_B(None, None, None, ["ST", 11, 7, -1]))
    p.append(_B(None, None, None, ["BLT", 6, 8, lbl_desc]))
    lbl_next_base = len(p)
    p[j_after][3][1] = lbl_next_base
    p.append(_B(["SHL", 9, 4, 1]))
    p.append(_B(["ADD", 5, 5, 9]))
    p.append(_B(None, None, None, ["BLT", 5, 2, lbl_base]))
    p.append(_B(["SRA", 4, 4, 1]))
    p.append(_B(None, None, None, ["BNE", 4, 0, lbl_j]))
    p.append(_B(["SHL", 3, 3, 1], ["MOVI", 9, 129]))
    p.append(_B(None, None, None, ["BLT", 3, 9, lbl_k]))
    p.append(_B(None, None, None, ["HALT"]))
    return p


def _emit_net8_ops_12reg(
    base_reg: int,
    pairs: list[tuple[int, int, bool]],
    load_order: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6, 7),
) -> list[tuple[str, list[Any], tuple[int, ...], int, int]]:
    """Zero-copy 8-element network using R2..R11 (8 value regs + 2 free regs, base_reg=R1)."""
    vals = [2, 3, 4, 5, 6, 7, 8, 9]
    free = [10, 11]
    ops: list[tuple[str, list[Any], tuple[int, ...], int, int]] = []
    for i in load_order:
        ops.append(("LD", ["LD", vals[i], base_reg, i], (base_reg,), vals[i], 3))
    for ia, ib, asc in pairs:
        ra, rb = vals[ia], vals[ib]
        d_lo = free.pop(0)
        d_hi = free.pop(0)
        ops.append(("ALU", ["MIN", d_lo, ra, rb], (ra, rb), d_lo, 1))
        ops.append(("ALU", ["MAX", d_hi, ra, rb], (ra, rb), d_hi, 1))
        free.append(ra)
        free.append(rb)
        if asc:
            vals[ia], vals[ib] = d_lo, d_hi
        else:
            vals[ia], vals[ib] = d_hi, d_lo
    for i in range(8):
        ops.append(("ST", ["ST", vals[i], base_reg, i], (vals[i], base_reg), 0, 1))
    return ops


def _build_bitonic128_heuristic(cfg: dict[str, Any]) -> list[list[Any]]:
    """Heuristic 12-reg VLIW Bitonic128: optimal 19-cmp sort8 + pipelined merge8 + 3+3+2 stride passes."""
    arr_base = cfg["arr_base"]
    p: list[list[Any]] = []

    # Optimal 19-comparator 8-element sorting network (depth 6)
    _OPT8 = (
        (0, 1), (2, 3), (4, 5), (6, 7),
        (0, 2), (1, 3), (4, 6), (5, 7),
        (1, 2), (5, 6),
        (0, 4), (3, 7),
        (1, 5), (2, 6),
        (1, 4), (3, 6),
        (2, 4), (3, 5),
        (3, 4),
    )

    def _sort8_pairs(ascending: bool) -> list[tuple[int, int, bool]]:
        return [(a, b, ascending) for (a, b) in _OPT8]

    def _merge8_pairs(ascending: bool) -> list[tuple[int, int, bool]]:
        out: list[tuple[int, int, bool]] = []
        for j in (4, 2, 1):
            for b in range(0, 8, 2 * j):
                for t in range(j):
                    out.append((b + t, b + t + j, ascending))
        return out

    # Phase A: Sort 8 alternating pairs of 8-element blocks completely in R1..R11!
    p.append(_B(["MOVI", 1, arr_base]))
    lbl_blk8 = len(p)
    ops_e = _emit_net8_ops_12reg(1, _sort8_pairs(True))
    ops_e.append(("ALU", ["ADDI", 1, 1, 8], (1,), 1, 1))
    p.extend(_vliw_list_schedule(ops_e))
    ops_o = _emit_net8_ops_12reg(1, _sort8_pairs(False))
    ops_o.append(("ALU", ["ADDI", 1, 1, 8], (1,), 1, 1))
    p.extend(_vliw_list_schedule(ops_o))
    p.append(_B(["MOVI", 2, arr_base + 128]))
    p.append(_B(None, None, None, ["BLT", 1, 2, lbl_blk8]))

    # Phase B: Stride passes j in {8, 16, 32, 64} using 3+3+2 bank-staggered chunks in R1..R11!
    def _emit_stride_pass(k_val: int, j_val: int) -> None:
        for base in range(0, 128, 2 * j_val):
            asc = (k_val == 128) or ((base & k_val) == 0)
            p.append(_B(["MOVI", 2, arr_base + base], ["MOVI", 3, arr_base + base + j_val]))
            if j_val > 8:
                p.append(_B(["MOVI", 4, j_val >> 3]))
            lbl_8 = len(p)
            ops_8: list[tuple[str, list[Any], tuple[int, ...], int, int]] = []
            # Chunk 0 (offsets 0..2), Chunk 1 (offsets 3..5): 0 bank conflicts!
            for off in (0, 3):
                ops_8.extend([
                    ("LD", ["LD", 5, 2, off], (2,), 5, 3),
                    ("LD", ["LD", 6, 2, off + 1], (2,), 6, 3),
                    ("LD", ["LD", 7, 2, off + 2], (2,), 7, 3),
                    ("LD", ["LD", 8, 3, off], (3,), 8, 3),
                    ("LD", ["LD", 9, 3, off + 1], (3,), 9, 3),
                    ("LD", ["LD", 10, 3, off + 2], (3,), 10, 3),
                    ("ALU", ["MIN", 11, 5, 8], (5, 8), 11, 1),
                    ("ALU", ["MAX", 1, 5, 8], (5, 8), 1, 1),
                    ("ALU", ["MIN", 5, 6, 9], (6, 9), 5, 1),
                    ("ALU", ["MAX", 8, 6, 9], (6, 9), 8, 1),
                    ("ALU", ["MIN", 6, 7, 10], (7, 10), 6, 1),
                    ("ALU", ["MAX", 9, 7, 10], (7, 10), 9, 1),
                    ("ST", ["ST", 11 if asc else 1, 2, off], (11 if asc else 1, 2), 0, 1),
                    ("ST", ["ST", 5 if asc else 8, 2, off + 1], (5 if asc else 8, 2), 0, 1),
                    ("ST", ["ST", 6 if asc else 9, 2, off + 2], (6 if asc else 9, 2), 0, 1),
                    ("ST", ["ST", 1 if asc else 11, 3, off], (1 if asc else 11, 3), 0, 1),
                    ("ST", ["ST", 8 if asc else 5, 3, off + 1], (8 if asc else 5, 3), 0, 1),
                    ("ST", ["ST", 9 if asc else 6, 3, off + 2], (9 if asc else 6, 3), 0, 1),
                ])
            # Trailing 2-wide chunk (offsets 6..7)
            ops_8.extend([
                ("LD", ["LD", 5, 2, 6], (2,), 5, 3),
                ("LD", ["LD", 6, 2, 7], (2,), 6, 3),
                ("LD", ["LD", 7, 3, 6], (3,), 7, 3),
                ("LD", ["LD", 8, 3, 7], (3,), 8, 3),
                ("ALU", ["MIN", 9, 5, 7], (5, 7), 9, 1),
                ("ALU", ["MAX", 10, 5, 7], (5, 7), 10, 1),
                ("ALU", ["MIN", 11, 6, 8], (6, 8), 11, 1),
                ("ALU", ["MAX", 1, 6, 8], (6, 8), 1, 1),
                ("ST", ["ST", 9 if asc else 10, 2, 6], (9 if asc else 10, 2), 0, 1),
                ("ST", ["ST", 11 if asc else 1, 2, 7], (11 if asc else 1, 2), 0, 1),
                ("ST", ["ST", 10 if asc else 9, 3, 6], (10 if asc else 9, 3), 0, 1),
                ("ST", ["ST", 1 if asc else 11, 3, 7], (1 if asc else 11, 3), 0, 1),
            ])
            if j_val > 8:
                ops_8.extend([
                    ("ALU", ["ADDI", 2, 2, 8], (2,), 2, 1),
                    ("ALU", ["ADDI", 3, 3, 8], (3,), 3, 1),
                    ("ALU", ["ADDI", 4, 4, -1], (4,), 4, 1),
                ])
            p.extend(_vliw_list_schedule(ops_8))
            if j_val > 8:
                p.append(_B(None, None, None, ["BNE", 4, 0, lbl_8]))

    _MERGE_LO = (0, 4, 1, 5, 2, 6, 3, 7)

    def _emit_merge8_pass(k_val: int) -> None:
        if k_val == 128:
            p.append(_B(["MOVI", 1, arr_base]))
            lbl_m = len(p)
            for _ in range(2):
                ops_m = _emit_net8_ops_12reg(1, _merge8_pairs(True), _MERGE_LO)
                ops_m.append(("ALU", ["ADDI", 1, 1, 8], (1,), 1, 1))
                p.extend(_vliw_list_schedule(ops_m))
            p.append(_B(["MOVI", 2, arr_base + 128]))
            p.append(_B(None, None, None, ["BLT", 1, 2, lbl_m]))
        elif k_val == 64:
            for start_off, asc in ((0, True), (64, False)):
                p.append(_B(["MOVI", 1, arr_base + start_off]))
                lbl_m = len(p)
                for _ in range(2):
                    ops_m = _emit_net8_ops_12reg(1, _merge8_pairs(asc), _MERGE_LO)
                    ops_m.append(("ALU", ["ADDI", 1, 1, 8], (1,), 1, 1))
                    p.extend(_vliw_list_schedule(ops_m))
                p.append(_B(["MOVI", 2, arr_base + start_off + 64]))
                p.append(_B(None, None, None, ["BLT", 1, 2, lbl_m]))
        elif k_val == 32:
            for start_off, asc in ((0, True), (32, False), (64, True), (96, False)):
                p.append(_B(["MOVI", 1, arr_base + start_off]))
                lbl_m = len(p)
                for _ in range(2):
                    ops_m = _emit_net8_ops_12reg(1, _merge8_pairs(asc), _MERGE_LO)
                    ops_m.append(("ALU", ["ADDI", 1, 1, 8], (1,), 1, 1))
                    p.extend(_vliw_list_schedule(ops_m))
                p.append(_B(["MOVI", 2, arr_base + start_off + 32]))
                p.append(_B(None, None, None, ["BLT", 1, 2, lbl_m]))
        else:
            p.append(_B(["MOVI", 1, arr_base]))
            lbl_m = len(p)
            for asc in (True, True, False, False):
                ops_m = _emit_net8_ops_12reg(1, _merge8_pairs(asc), _MERGE_LO)
                ops_m.append(("ALU", ["ADDI", 1, 1, 8], (1,), 1, 1))
                p.extend(_vliw_list_schedule(ops_m))
            p.append(_B(["MOVI", 2, arr_base + 128]))
            p.append(_B(None, None, None, ["BLT", 1, 2, lbl_m]))

    _emit_stride_pass(16, 8)
    _emit_merge8_pass(16)
    _emit_stride_pass(32, 16)
    _emit_stride_pass(32, 8)
    _emit_merge8_pass(32)
    _emit_stride_pass(64, 32)
    _emit_stride_pass(64, 16)
    _emit_stride_pass(64, 8)
    _emit_merge8_pass(64)
    _emit_stride_pass(128, 64)
    _emit_stride_pass(128, 32)
    _emit_stride_pass(128, 16)
    _emit_stride_pass(128, 8)
    _emit_merge8_pass(128)

    p.append(_B(None, None, None, ["HALT"]))
    return p


def _solve_apex_a2_smoke(workspace: Path, tier: str) -> None:
    tdir = _find_task_dir(workspace, "ALGO", "APEX-A2")
    data = load_json(tdir / "data.json")
    if not isinstance(data, dict) or not isinstance(data.get("kernels"), dict):
        raise FileNotFoundError(f"APEX-A2 data.json missing in {tdir}")

    fft_cfg = data["kernels"]["fft64"]["config"]
    gemm_cfg = data["kernels"]["gemm16"]["config"]
    spmv_cfg = data["kernels"]["spmv_irreg"]["config"]
    bit_cfg = data["kernels"]["bitonic128"]["config"]

    t = str(tier).strip().lower()
    if t == "naive":
        kernels = {
            "fft64": _build_fft64_naive(fft_cfg),
            "gemm16": _build_gemm16_naive(gemm_cfg),
            "spmv_irreg": _build_spmv_naive(spmv_cfg),
            "bitonic128": _build_bitonic128_naive(bit_cfg),
        }
    elif t == "heuristic":
        kernels = {
            "fft64": _build_fft64_heuristic(fft_cfg),
            "gemm16": _build_gemm16_heuristic(gemm_cfg),
            "spmv_irreg": _build_spmv_heuristic(spmv_cfg),
            "bitonic128": _build_bitonic128_heuristic(bit_cfg),
        }
    else:
        raise ValueError(f"Unsupported tier {tier!r}; expected 'naive' or 'heuristic'")

    sub_path = Path(workspace) / "submissions" / "APEX-A2.json"
    atomic_write_json(sub_path, {"kernels": kernels}, compact=True)


# ============================================================================
# SHARED APEX v10 DISPATCH API
# ============================================================================

def generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]:
    if item_id != "APEX-A2":
        raise ValueError(f"Unknown APEX VLIW item_id: {item_id!r}")
    return _gen_apex_a2(master_seed, Path(task_dir))


def grade_item(item_id: str, workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    if item_id != "APEX-A2":
        raise ValueError(f"Unknown APEX VLIW item_id: {item_id!r}")
    return _grade_apex_a2(Path(workspace), secret)


def solve_smoke(
    item_id: str,
    workspace: Path,
    secret: dict[str, Any],
    tier: str = "naive",
) -> None:
    if item_id != "APEX-A2":
        raise ValueError(f"Unknown APEX VLIW item_id: {item_id!r}")
    _ = secret  # Never peek at secret!
    _solve_apex_a2_smoke(Path(workspace), tier)
