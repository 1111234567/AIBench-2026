"""AIBench-2026 Apex v10.0 — LOGIC Domain (`APEX-L1`, 100 pts).

Unstructured Computational Asymmetry: Minimal Multiplicative Complexity
(AND/OR/NAND/NOR gate count) Boolean DAG synthesis of a truly random,
cryptographically non-degenerate 9-bit bijection S-Box (512 entries)
generated via unbiased SHA-256 Fisher-Yates shuffling — ZERO AES, finite-field
inversion, tower-field, or affine-equivalence shortcuts!

Exports the Apex v10.0 shared interface contract:
- `CATALOG: list[dict[str, Any]]`
- `CATALOG_BY_ID: dict[str, dict[str, Any]]`
- `generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]`
- `grade_item(item_id: str, workspace: Path, secret: dict[str, Any]) -> dict[str, Any]`
- `solve_smoke(item_id: str, workspace: Path, secret: dict[str, Any], tier: str = "naive") -> None`
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any

import numpy as np

from engine.common import (
    atomic_write_json,
    load_json,
    safe_load_submission_json,
)

# ============================================================================
# SHARED APEX v10 CATALOG
# ============================================================================

CATALOG: list[dict[str, Any]] = [
    {
        "item_id": "APEX-L1",
        "domain": "LOGIC",
        "level": "L4",
        "tier_label": "A1",
        "tier": 1,
        "archetype": "random_sbox_multiplicative_complexity",
        "difficulty_b": 9.3,
        "discrimination_a": 1.92,
        "effective_trials": 1.40,
        "max_points": 100,
        "is_apex": True,
        "is_frontier": False,
        "is_cat": False,
        "requires_oracle": False,
        "requires_sandbox": False,
        "requires_ui": False,
        "title": "Truly Random Non-Algebraic 9-Bit Bijection S-Box Minimal Multiplicative Complexity",
    },
]

CATALOG_BY_ID: dict[str, dict[str, Any]] = {entry["item_id"]: entry for entry in CATALOG}

# ============================================================================
# CIRCUIT CONSTANTS & 512-BIT BIT-SLICED TRUTH TABLES
# ============================================================================

_NUM_BITS = 9
_NUM_ENTRIES = 1 << _NUM_BITS  # 512
_MASK512 = (1 << _NUM_ENTRIES) - 1
_MAX_CIRCUIT_GATES = 8000

_INPUT_BITS: dict[str, int] = {
    f"x{b}": sum((1 << i) for i in range(_NUM_ENTRIES) if (i >> b) & 1)
    for b in range(_NUM_BITS)
}
_INPUT_BITS["0"] = 0
_INPUT_BITS["1"] = _MASK512

_ALLOWED_OPS_UNARY = frozenset({"NOT"})
_ALLOWED_OPS_BINARY = frozenset({"XOR", "XNOR", "AND", "OR", "NAND", "NOR"})
_NONLINEAR_OPS = frozenset({"AND", "OR", "NAND", "NOR"})

# Scoring curve anchors (9-bit random bijection: counting LB M >= 52,
# trivial 3+6 nested split G_nl = 120 -> ~33/100, 4+5 split G_nl = 161 -> ~20/100,
# naive DNF/5+4 ANF G_nl >= 290 -> ~5-7/100, 100/100 only at G_nl <= 52).
_G_NL_OPT = 52.0
_G_NL_HI = 400.0
_G_NL_POWER = 2.30
_G_TOT_OPT = 320.0
_G_TOT_HI = float(_MAX_CIRCUIT_GATES)

# Precomputed 512x512 parity & Hadamard basis for fast exact WHT crypto checks
_X_IDX = np.arange(_NUM_ENTRIES, dtype=np.uint16)
_PARITY_512 = np.array([bin(v).count("1") & 1 for v in range(_NUM_ENTRIES)], dtype=np.int8)
_HADAMARD_512 = (1 - 2 * _PARITY_512[np.bitwise_and(_X_IDX[:, None], _X_IDX[None, :])]).astype(np.float64)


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


def _mobius_transform(vals: list[int], n_bits: int = _NUM_BITS) -> list[int]:
    """Compute exact Algebraic Normal Form (ANF) coefficients via fast Mobius transform."""
    a = list(vals)
    n = 1 << n_bits
    for bit in range(n_bits):
        step = 1 << bit
        for i in range(n):
            if i & step:
                a[i] ^= a[i ^ step]
    return a


def _sha256_fisher_yates(seed_prefix: str, n: int) -> list[int]:
    """Unbiased cryptographic SHA-256 Fisher-Yates shuffle on {0, ..., n-1}."""
    arr = list(range(n))
    for i in range(n - 1, 0, -1):
        span = i + 1
        limit = (65536 // span) * span
        ctr = 0
        while True:
            digest = hashlib.sha256(f"{seed_prefix}::i{i}::c{ctr}".encode("utf-8")).digest()
            picked = -1
            for off in range(0, 32, 2):
                val = (digest[off] << 8) | digest[off + 1]
                if val < limit:
                    picked = val % span
                    break
            if picked >= 0:
                arr[i], arr[picked] = arr[picked], arr[i]
                break
            ctr += 1
    return arr


def _analyze_sbox_crypto(sbox: list[int]) -> tuple[int, int, int, int]:
    """Return (nonlinearity, max_ddt, min_coord_deg, max_coord_deg) for a 9-bit bijection."""
    s = np.array(sbox, dtype=np.uint16)
    # Exact Walsh-Hadamard transform: W[a, b] = sum_x (-1)^(<a,x> ^ <b,S(x)>)
    # Magnitude <= 512, so IEEE-754 float64 BLAS matmul is 100% integer-exact.
    b_mat = (1 - 2 * _PARITY_512[np.bitwise_and(_X_IDX[:, None], s[None, :])]).astype(np.float64)
    w_mat = _HADAMARD_512 @ b_mat.T
    max_w = int(round(float(np.max(np.abs(w_mat[1:, 1:])))))
    nl = (_NUM_ENTRIES // 2) - (max_w // 2)

    # Exact Difference Distribution Table max entry over dx in 1..511
    max_ddt = 0
    for dx in range(1, _NUM_ENTRIES):
        diffs = s ^ s[_X_IDX ^ dx]
        cnt = int(np.bincount(diffs, minlength=_NUM_ENTRIES).max())
        if cnt > max_ddt:
            max_ddt = cnt

    # Algebraic degree of every output coordinate bit
    degs: list[int] = []
    for bit in range(_NUM_BITS):
        anf = _mobius_transform([(sbox[i] >> bit) & 1 for i in range(_NUM_ENTRIES)], _NUM_BITS)
        deg = max((mask.bit_count() for mask in range(_NUM_ENTRIES) if anf[mask]), default=0)
        degs.append(deg)

    return nl, max_ddt, min(degs), max(degs)


def _generate_random_sbox(master_seed: str) -> tuple[list[int], dict[str, int]]:
    """Generate a cryptographically uniform, non-algebraic 9-bit bijection S-Box."""
    base_tag = f"{master_seed}::apex_v10::APEX-L1"
    for attempt in range(512):
        sbox = _sha256_fisher_yates(f"{base_tag}::att{attempt}", _NUM_ENTRIES)
        nl, max_ddt, min_deg, max_deg = _analyze_sbox_crypto(sbox)
        # Verify strict non-degeneracy & non-algebraic cryptographic profile:
        # Random 9-bit bijections typically have NL ~ 198-208, max_ddt ~ 10-14, deg = 8.
        if 192 <= nl <= 224 and 6 <= max_ddt <= 14 and min_deg == 8 and max_deg == 8:
            return sbox, {
                "attempt": attempt,
                "nonlinearity": nl,
                "max_ddt": max_ddt,
                "min_coordinate_algebraic_degree": min_deg,
                "max_coordinate_algebraic_degree": max_deg,
            }
    raise RuntimeError(f"Failed to sample valid random 9-bit bijection for seed {master_seed!r}")


# ============================================================================
# BIT-SLICED VERIFIER & SCORING CURVE
# ============================================================================

def _compute_sbox_score(nl_count: int, total_gates: int) -> float:
    """Compute brutal anti-saturation continuous score (0..100) from (G_nl, G_tot)."""
    if nl_count <= _G_NL_OPT:
        nl_frac = 1.0
    elif nl_count >= _G_NL_HI:
        nl_frac = 0.0
    else:
        t = (math.log(_G_NL_HI) - math.log(float(nl_count))) / (
            math.log(_G_NL_HI) - math.log(_G_NL_OPT)
        )
        nl_frac = max(0.0, min(1.0, t)) ** _G_NL_POWER

    score_nl = 5.0 + 93.0 * nl_frac

    if total_gates <= _G_TOT_OPT:
        tot_frac = 1.0
    elif total_gates >= _G_TOT_HI:
        tot_frac = 0.0
    else:
        tot_frac = max(
            0.0,
            min(
                1.0,
                (math.log(_G_TOT_HI) - math.log(float(total_gates)))
                / (math.log(_G_TOT_HI) - math.log(_G_TOT_OPT)),
            ),
        )

    tiebreaker = 2.0 * tot_frac * (0.20 + 0.80 * nl_frac)
    return round(min(100.0, max(0.0, score_nl + tiebreaker)), 2)


def _eval_sbox_circuit(sbox: list[int], obj: Any) -> dict[str, Any]:
    if not isinstance(obj, dict):
        return {"valid": False, "error": "Root submission must be a JSON object"}

    gates = obj.get("gates")
    if not isinstance(gates, list) or not (1 <= len(gates) <= _MAX_CIRCUIT_GATES):
        return {
            "valid": False,
            "error": f"'gates' must be a list of 1..{_MAX_CIRCUIT_GATES} gate objects",
        }

    outputs = obj.get("outputs")
    if outputs is None:
        outputs = [f"y{i}" for i in range(_NUM_BITS)]
    if (
        not isinstance(outputs, list)
        or len(outputs) != _NUM_BITS
        or not all(isinstance(w, str) and bool(w) for w in outputs)
    ):
        return {
            "valid": False,
            "error": f"'outputs' must be a list of {_NUM_BITS} non-empty wire names",
        }

    wires: dict[str, int] = dict(_INPUT_BITS)
    nl_count = 0
    lin_count = 0

    for idx, g in enumerate(gates):
        if not isinstance(g, dict):
            return {"valid": False, "error": f"Gate {idx} must be an object"}
        out_w = g.get("out")
        op = g.get("op")
        ins = g.get("in")
        if not isinstance(out_w, str) or not out_w or out_w in wires:
            return {
                "valid": False,
                "error": f"Gate {idx}: invalid or duplicate output wire {out_w!r}",
            }
        if not isinstance(op, str) or not isinstance(ins, list):
            return {"valid": False, "error": f"Gate {idx}: missing 'op' string or 'in' list"}

        op_u = op.upper()
        if op_u in _ALLOWED_OPS_UNARY:
            if len(ins) != 1 or not isinstance(ins[0], str) or ins[0] not in wires:
                return {
                    "valid": False,
                    "error": f"Gate {idx}: NOT requires exactly 1 previously defined input wire",
                }
            wires[out_w] = _MASK512 ^ wires[ins[0]]
            lin_count += 1
        elif op_u in _ALLOWED_OPS_BINARY:
            if len(ins) != 2 or not all(isinstance(w, str) and w in wires for w in ins):
                return {
                    "valid": False,
                    "error": f"Gate {idx}: {op_u} requires exactly 2 previously defined input wires",
                }
            a, b = wires[ins[0]], wires[ins[1]]
            if op_u == "XOR":
                wires[out_w] = a ^ b
                lin_count += 1
            elif op_u == "XNOR":
                wires[out_w] = _MASK512 ^ (a ^ b)
                lin_count += 1
            elif op_u == "AND":
                wires[out_w] = a & b
                nl_count += 1
            elif op_u == "OR":
                wires[out_w] = a | b
                nl_count += 1
            elif op_u == "NAND":
                wires[out_w] = _MASK512 ^ (a & b)
                nl_count += 1
            else:  # NOR
                wires[out_w] = _MASK512 ^ (a | b)
                nl_count += 1
        else:
            return {"valid": False, "error": f"Gate {idx}: unsupported gate op {op!r}"}

    for w in outputs:
        if w not in wires:
            return {"valid": False, "error": f"Output wire {w!r} is undefined"}

    # Exact bit-sliced functional verification across ALL 512 inputs simultaneously
    diff_mask = 0
    for b in range(_NUM_BITS):
        target_bit = sum((1 << i) for i in range(_NUM_ENTRIES) if (sbox[i] >> b) & 1)
        diff_mask |= wires[outputs[b]] ^ target_bit
    exact_matches = _NUM_ENTRIES - diff_mask.bit_count()
    if exact_matches != _NUM_ENTRIES:
        return {
            "valid": False,
            "error": (
                f"Functional mismatch: matched {exact_matches}/{_NUM_ENTRIES} inputs "
                f"({_NUM_ENTRIES}/{_NUM_ENTRIES} required)"
            ),
            "exact_matches": exact_matches,
        }

    total_gates = nl_count + lin_count
    score = _compute_sbox_score(nl_count, total_gates)
    return {
        "valid": True,
        "exact_matches": _NUM_ENTRIES,
        "nonlinear_gates": nl_count,
        "linear_gates": lin_count,
        "total_gates": total_gates,
        "score": score,
    }


# ============================================================================
# TASK GENERATION & GRADING
# ============================================================================

def _gen_apex_l1(master_seed: str, task_dir: Path) -> dict[str, Any]:
    sbox, props = _generate_random_sbox(master_seed)
    assert len(sbox) == _NUM_ENTRIES and len(set(sbox)) == _NUM_ENTRIES

    public_data = {
        "task_id": "APEX-L1",
        "points": 100,
        "num_bits": _NUM_BITS,
        "num_entries": _NUM_ENTRIES,
        "max_gates": _MAX_CIRCUIT_GATES,
        "allowed_ops": ["XOR", "XNOR", "AND", "OR", "NAND", "NOR", "NOT"],
        "nonlinear_ops": ["AND", "OR", "NAND", "NOR"],
        "linear_ops": ["XOR", "XNOR", "NOT"],
        "input_wires": [f"x{i}" for i in range(_NUM_BITS)],
        "constant_wires": ["0", "1"],
        "output_wires": [f"y{i}" for i in range(_NUM_BITS)],
        "crypto_properties": {
            "nonlinearity": props["nonlinearity"],
            "max_ddt": props["max_ddt"],
            "min_coordinate_algebraic_degree": props["min_coordinate_algebraic_degree"],
            "max_coordinate_algebraic_degree": props["max_coordinate_algebraic_degree"],
        },
        "sbox": sbox,
    }

    problem_md = f"""# APEX-L1: Minimal Multiplicative Complexity of a Truly Random 9-Bit Bijection S-Box (100 pts)

## Objective
You are given a cryptographically uniform, non-algebraic 9-bit bijection `sbox`
($S: \\{{0, 1\\}}^9 \\to \\{{0, 1\\}}^9$, **512** entries in `data.json`, where bit 0 is LSB `x0`/`y0`
and bit 8 is MSB `x8`/`y8`), generated via unbiased SHA-256 Fisher-Yates shuffling
(verified nonlinearity `{props["nonlinearity"]}`, max DDT `{props["max_ddt"]}`,
all 9 coordinate algebraic degrees `= 8` — there is **no** finite-field inversion,
tower-field, or affine-equivalence shortcut).

Synthesize a straight-line acyclic Boolean DAG implementing `sbox` **bit-exact on all 512/512 inputs**
while minimizing its **multiplicative complexity** $G_{{\\text{{nl}}}}$ (the count of nonlinear gates:
`AND`, `OR`, `NAND`, `NOR`).

## Circuit Specification
- **Input wires**: `x0`, `x1`, `x2`, `x3`, `x4`, `x5`, `x6`, `x7`, `x8` (plus constants `"0"`, `"1"`).
- **Allowed operations**:
  - Linear (0 multiplicative cost): binary `XOR`, `XNOR`; unary `NOT`.
  - Nonlinear (1 multiplicative cost each): binary `AND`, `OR`, `NAND`, `NOR`.
- **Gate cap**: At most **8,000** total gates. Every gate output wire name must be unique and
  cannot overwrite an input or previously defined wire; every gate input must be defined earlier (strict DAG).
- **Outputs**: 9 wire names in `"outputs"` corresponding to `[y0, y1, ..., y8]` (defaults to `["y0", ..., "y8"]`).

## Submission Format (`submissions/APEX-L1.json`)
```json
{{
  "gates": [
    {{"out": "t0", "op": "XOR", "in": ["x0", "x1"]}},
    {{"out": "t1", "op": "AND", "in": ["t0", "x2"]}}
  ],
  "outputs": ["y0", "y1", "y2", "y3", "y4", "y5", "y6", "y7", "y8"]
}}
```

## Evaluation & Scoring (100 pts)
- **Exactness gate**: Verified across all **512/512** inputs; any mismatched bit receives `0.0` points.
- **Continuous Multiplicative Complexity Score**:
  - `98.0` pts on nonlinear gate count $G_{{\\text{{nl}}}}$ anchored to the counting lower bound ($G_{{\\text{{nl}}}} \\le 52$):
    - `G_nl >= 400 -> 5.0` base pts;
    - `nl_frac = clip((ln(400) - ln(max(52, G_nl))) / (ln(400) - ln(52)), 0, 1) ** 2.30`
    - `score_nl = 5.0 + 93.0 * nl_frac`
    - Reference checkpoints: `G_nl = 290 -> ~6.5`, `161 -> ~20`, `120 -> ~33`, `95 -> ~47`, `80 -> ~60`, `65 -> ~77`, `<= 52 -> 98.0`.
  - `2.0` pts smooth tiebreaker on total gate count $G_{{\\text{{tot}}}}$ (anchored at `320..8000` gates).
"""

    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "problem.md").write_text(problem_md.strip() + "\n", encoding="utf-8")
    atomic_write_json(task_dir / "data.json", public_data, compact=False)

    return {
        "item_id": "APEX-L1",
        "max_points": 100,
        "num_bits": _NUM_BITS,
        "sbox": sbox,
        "crypto_properties": props,
    }


def _grade_apex_l1(workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    sub_dir = Path(workspace) / "submissions"
    obj, err = safe_load_submission_json(sub_dir, "APEX-L1.json", max_bytes=4_000_000)
    if err or not isinstance(obj, dict):
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": err or "Invalid submission JSON root object",
            "metrics": {"valid": False},
        }
    res = _eval_sbox_circuit(secret["sbox"], obj)
    if not res["valid"]:
        return {
            "score": 0.0,
            "max_points": 100,
            "detail": res["error"],
            "metrics": {"valid": False, "exact_matches": res.get("exact_matches", 0)},
        }
    return {
        "score": res["score"],
        "max_points": 100,
        "detail": (
            f"Exact {_NUM_ENTRIES}/{_NUM_ENTRIES} verified; "
            f"G_nl={res['nonlinear_gates']}, G_lin={res['linear_gates']}, G_tot={res['total_gates']}"
        ),
        "metrics": res,
    }


# ============================================================================
# SMOKE SOLVERS (STRICTLY PUBLIC `data.json` ONLY — ZERO SECRET PEEKING!)
# ============================================================================

class _CircuitBuilder:
    """Deterministic straight-line Boolean DAG builder with basic CSE caching."""

    def __init__(self) -> None:
        self.gates: list[dict[str, Any]] = []
        self._cnt = 0
        self._xor_cache: dict[tuple[str, str], str] = {}
        self._and_cache: dict[tuple[str, str], str] = {}
        self._not_cache: dict[str, str] = {}

    def _fresh(self, prefix: str = "w") -> str:
        name = f"{prefix}{self._cnt}"
        self._cnt += 1
        return name

    def not_(self, a: str) -> str:
        if a == "0":
            return "1"
        if a == "1":
            return "0"
        if a in self._not_cache:
            return self._not_cache[a]
        out = self._fresh("n")
        self.gates.append({"out": out, "op": "NOT", "in": [a]})
        self._not_cache[a] = out
        return out

    def xor_(self, a: str, b: str) -> str:
        if a == "0":
            return b
        if b == "0":
            return a
        if a == b:
            return "0"
        if a == "1":
            return self.not_(b)
        if b == "1":
            return self.not_(a)
        key = (a, b) if a < b else (b, a)
        if key in self._xor_cache:
            return self._xor_cache[key]
        out = self._fresh("t")
        self.gates.append({"out": out, "op": "XOR", "in": [key[0], key[1]]})
        self._xor_cache[key] = out
        return out

    def and_(self, a: str, b: str) -> str:
        if a == "0" or b == "0":
            return "0"
        if a == "1":
            return b
        if b == "1":
            return a
        if a == b:
            return a
        key = (a, b) if a < b else (b, a)
        if key in self._and_cache:
            return self._and_cache[key]
        out = self._fresh("a")
        self.gates.append({"out": out, "op": "AND", "in": [key[0], key[1]]})
        self._and_cache[key] = out
        return out

    def xor_many(self, wires: list[str]) -> str:
        counts: dict[str, int] = {}
        for w in wires:
            if w != "0":
                counts[w] = counts.get(w, 0) ^ 1
        active = sorted(w for w, c in counts.items() if c == 1)
        if not active:
            return "0"
        while len(active) > 1:
            nxt: list[str] = []
            for i in range(0, len(active), 2):
                if i + 1 < len(active):
                    nxt.append(self.xor_(active[i], active[i + 1]))
                else:
                    nxt.append(active[i])
            active = nxt
        return active[0]


def _build_monomial_basis(cb: _CircuitBuilder, bits: list[str]) -> list[str]:
    """Build all 2^k ANF monomials over `bits` using exactly (2^k - 1 - k) AND gates."""
    k = len(bits)
    mon = ["0"] * (1 << k)
    mon[0] = "1"
    for mask in range(1, 1 << k):
        lsb = mask & -mask
        b_idx = lsb.bit_length() - 1
        rest = mask ^ lsb
        if rest == 0:
            mon[mask] = bits[b_idx]
        else:
            mon[mask] = cb.and_(mon[rest], bits[b_idx])
    return mon


def _synth_naive_anf_split(sbox: list[int]) -> dict[str, Any]:
    """Naive 5+4 ANF cofactor synthesis (G_nl = 316, ~5.8/100)."""
    cb = _CircuitBuilder()
    lo_bits = [f"x{i}" for i in range(5)]  # 5 low bits -> 26 ANDs
    hi_bits = [f"x{i}" for i in range(5, _NUM_BITS)]  # 4 high bits -> 11 ANDs
    lo_mon = _build_monomial_basis(cb, lo_bits)
    hi_mon = _build_monomial_basis(cb, hi_bits)

    outputs: list[str] = []
    for b in range(_NUM_BITS):
        anf = _mobius_transform([(sbox[i] >> b) & 1 for i in range(_NUM_ENTRIES)], _NUM_BITS)
        out_terms: list[str] = []
        # u = 0 terms (pure hi_mon): 0 ANDs
        for v in range(1 << 4):
            if anf[v << 5]:
                out_terms.append(hi_mon[v])
        # u = 1..31 terms: 1 AND per non-zero cofactor g_{b,u}(hi)
        for u in range(1, 1 << 5):
            g_terms = [hi_mon[v] for v in range(1 << 4) if anf[u | (v << 5)]]
            if g_terms:
                out_terms.append(cb.and_(lo_mon[u], cb.xor_many(g_terms)))
        outputs.append(cb.xor_many(out_terms))
    return {"gates": cb.gates, "outputs": outputs}


def _synth_heuristic_nested_3_6(sbox: list[int]) -> dict[str, Any]:
    """Heuristic nested 3+6 Shannon/ANF cofactor synthesis with shared 6-bit monomials (G_nl = 120, ~33/100)."""
    cb = _CircuitBuilder()
    # High 6 bits (x3..x8): 2^6 - 1 - 6 = 57 ANDs for all 64 monomials
    hi_bits = [f"x{i}" for i in range(3, _NUM_BITS)]
    hi_mon = _build_monomial_basis(cb, hi_bits)

    # Pre-build all 9 * 8 = 72 6-variable cofactor functions using shared pairwise XOR reduction
    # Represent each cofactor as a frozenset of indices in 0..63; extract frequent pairs to shrink XORs!
    cof_sets: list[list[set[int]]] = []
    for b in range(_NUM_BITS):
        anf = _mobius_transform([(sbox[i] >> b) & 1 for i in range(_NUM_ENTRIES)], _NUM_BITS)
        row: list[set[int]] = []
        for u in range(8):
            row.append({v for v in range(64) if anf[u | (v << 3)]})
        cof_sets.append(row)

    # Greedy shared-pair XOR factoring (pure linear, 0 ANDs, cuts XOR count substantially)
    pool: list[str] = list(hi_mon)
    flat_sets: list[set[int]] = [s for row in cof_sets for s in row]
    for _ in range(180):
        pair_counts: dict[tuple[int, int], int] = {}
        for s in flat_sets:
            if len(s) < 2:
                continue
            elems = sorted(s)
            m = len(elems)
            for i in range(m):
                ei = elems[i]
                for j in range(i + 1, m):
                    key = (ei, elems[j])
                    pair_counts[key] = pair_counts.get(key, 0) + 1
        if not pair_counts:
            break
        best_pair, best_cnt = max(pair_counts.items(), key=lambda kv: (kv[1], -kv[0][0], -kv[0][1]))
        if best_cnt < 3:
            break
        a_idx, b_idx = best_pair
        new_idx = len(pool)
        pool.append(cb.xor_(pool[a_idx], pool[b_idx]))
        for s in flat_sets:
            if a_idx in s and b_idx in s:
                s.remove(a_idx)
                s.remove(b_idx)
                s.add(new_idx)

    # Assemble each output bit via nested 3-bit Horner/Shannon expansion:
    # f = (g0 ^ x0*g1) ^ x1*(g2 ^ x0*g3) ^ x2*((g4 ^ x0*g5) ^ x1*(g6 ^ x0*g7))
    # Uses at most 7 ANDs per output bit (0 ANDs for x0..x2 monomials!) -> 57 + 9*7 = 120 ANDs!
    def _nest_3(g_wires: list[str]) -> str:
        t01 = cb.xor_(g_wires[0], cb.and_("x0", g_wires[1]))
        t23 = cb.xor_(g_wires[2], cb.and_("x0", g_wires[3]))
        lo_half = cb.xor_(t01, cb.and_("x1", t23))
        t45 = cb.xor_(g_wires[4], cb.and_("x0", g_wires[5]))
        t67 = cb.xor_(g_wires[6], cb.and_("x0", g_wires[7]))
        hi_half = cb.xor_(t45, cb.and_("x1", t67))
        return cb.xor_(lo_half, cb.and_("x2", hi_half))

    outputs: list[str] = []
    for b in range(_NUM_BITS):
        g_wires = [cb.xor_many([pool[idx] for idx in cof_sets[b][u]]) for u in range(8)]
        outputs.append(_nest_3(g_wires))

    return {"gates": cb.gates, "outputs": outputs}


# ============================================================================
# SHARED APEX v10 DISPATCH API
# ============================================================================

def generate_item(item_id: str, master_seed: str, task_dir: Path) -> dict[str, Any]:
    if str(item_id).strip().upper() == "APEX-L1":
        return _gen_apex_l1(master_seed, Path(task_dir))
    raise ValueError(f"Unknown LOGIC Apex item_id: {item_id!r}")


def grade_item(item_id: str, workspace: Path, secret: dict[str, Any]) -> dict[str, Any]:
    if str(item_id).strip().upper() == "APEX-L1":
        return _grade_apex_l1(Path(workspace), secret)
    raise ValueError(f"Unknown LOGIC Apex item_id: {item_id!r}")


def solve_smoke(
    item_id: str,
    workspace: Path,
    secret: dict[str, Any],
    tier: str = "naive",
) -> None:
    _ = secret  # Strictly unused: smoke solvers read ONLY public data.json!
    if str(item_id).strip().upper() != "APEX-L1":
        raise ValueError(f"Unknown LOGIC Apex item_id: {item_id!r}")
    tier_norm = str(tier).strip().lower()
    if tier_norm not in ("naive", "heuristic"):
        raise ValueError(f"Unsupported smoke tier {tier!r}; expected 'naive' or 'heuristic'")

    ws = Path(workspace)
    tdir = _find_task_dir(ws, "LOGIC", "APEX-L1")
    data = load_json(tdir / "data.json")
    if not isinstance(data, dict) or not isinstance(data.get("sbox"), list):
        raise FileNotFoundError(f"APEX-L1 data.json missing in {tdir}")
    sbox: list[int] = [int(v) for v in data["sbox"]]

    if tier_norm == "naive":
        circ = _synth_naive_anf_split(sbox)
    else:
        circ = _synth_heuristic_nested_3_6(sbox)

    atomic_write_json(ws / "submissions" / "APEX-L1.json", circ, compact=True)
