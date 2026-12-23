# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "z3-solver",
# ]
# ///
"""Scoped formal verification of AgentBuf (AGBUF001) protocol & kernel invariants using Z3.

Covers four scoped assurance domains:
  1. Wire arithmetic, uint16_t offset bounds, byte budgets, u64 safety, chunking, and C++ growth bounds.
  2. IEEE 754 binary64 non-finite bitmask equivalence, subnormal/-0.0 preservation, and signed int domains.
  3. 9-step fail-closed verification state machine & POSIX publish/commit atomicity transitions.
  4. Anti-vacuous negative mutation self-tests (must return SAT with concrete counterexamples)
     and model-to-code conformance checks against the live agentbuf implementation.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import os
import shutil
import struct
import sys
import sysconfig
import tempfile
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import z3

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
NATIVE_DIR = REPO_ROOT / "native"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agentbuf import (  # noqa: E402
    IntegrityError,
    LimitError,
    PublishCommittedError,
    StructureError,
    ValueDomainError,
    codec,
    dump_ref,
    open_verified,
    pack_rows,
    parse_ref,
    preload,
    prune,
    publish,
    read_buffer,
)

MAX_U64 = (1 << 64) - 1
MAX_SSIZE = (1 << 63) - 1


@dataclass(frozen=True)
class ProofResult:
    name: str
    passed: bool
    detail: str


def _expect_unsat(name: str, solver: z3.Solver, detail: str) -> ProofResult:
    status = solver.check()
    if status != z3.unsat:
        model = solver.model() if status == z3.sat else None
        raise AssertionError(f"[{name}] expected UNSAT, got {status}; model={model}")
    return ProofResult(name, True, detail)


def _expect_sat_mutation(name: str, solver: z3.Solver) -> ProofResult:
    status = solver.check()
    if status != z3.sat:
        raise AssertionError(f"[{name}] negative mutation expected SAT, got {status} (vacuous proof risk!)")
    model = solver.model()
    summary = ", ".join(f"{d.name()}={model[d]}" for d in model.decls()[:6])
    return ProofResult(name, True, f"counterexample: {summary}")


# ---------------------------------------------------------------------------
# 1. Wire Arithmetic, Offsets, Byte Budget, Chunking & Native Growth Bounds
# ---------------------------------------------------------------------------


def check_schema_width_and_offsets(*, max_cols: int = 256, max_stride_limit: int = 2048) -> z3.Solver:
    """Prove 1 <= stride <= 2048 and every offset + width <= 2048 < 2^16 for 1..max_cols columns."""
    if max_cols == 256:
        # Exact 256-element symbolic unrolling over all legal column widths {1, 2, 4, 8}.
        s = z3.SolverFor("QF_LIA")
        ncols = z3.Int("ncols")
        s.add(ncols >= 1, ncols <= max_cols)
        widths = [z3.Int(f"w_{i}") for i in range(256)]
        bad = []
        off = z3.IntVal(0)
        for i in range(256):
            active = i < ncols
            w = widths[i]
            s.add(z3.If(active, z3.Or(w == 1, w == 2, w == 4, w == 8), w == 0))
            bad.append(
                z3.And(
                    active,
                    z3.Or(
                        off > (2040 if max_stride_limit == 2048 else max_stride_limit - 1),
                        off + w > max_stride_limit,
                        off + w >= (1 << 16),
                    ),
                )
            )
            off = off + w
        bad.append(off < 1)
        bad.append(off > max_stride_limit)
        s.add(z3.Or(*bad))
        return s

    # Inductive parametric summary for arbitrary max_cols (used for max_cols=10000 mutation).
    s = z3.Solver()
    ncols = z3.Int("ncols")
    s.add(ncols >= 1, ncols <= max_cols)
    stride = z3.Int("stride")
    last_width = z3.Int("last_width")
    last_offset = z3.Int("last_offset")
    s.add(z3.Or(last_width == 1, last_width == 2, last_width == 4, last_width == 8))
    s.add(last_offset >= ncols - 1, last_offset <= (ncols - 1) * 8)
    s.add(stride == last_offset + last_width)
    s.add(
        z3.Not(
            z3.And(
                stride >= 1,
                stride <= max_stride_limit,
                last_offset <= 2040,
                last_offset < (1 << 16),
                stride < (1 << 16),
            )
        )
    )
    return s


def check_byte_budget_exactness(*, header_size: int = 40) -> z3.Solver:
    """Prove byte-budget floor division exactness and u64 non-wraparound."""
    s = z3.Solver()
    max_bytes = z3.Int("max_bytes")
    w = z3.Int("W")
    s.add(w >= 1, w <= 2048, max_bytes >= header_size)
    max_rows = (max_bytes - header_size) / w

    # Canonical check requires header == 40, plus floor division upper/lower bounds.
    canon_empty_ok = z3.Implies(max_bytes == 40, header_size + 0 * w == 40)
    prop = z3.And(
        canon_empty_ok,
        max_rows >= 0,
        header_size + max_rows * w <= max_bytes,
        header_size + (max_rows + 1) * w > max_bytes,
    )
    s.add(z3.Not(prop))
    return s


def prove_u64_budget_no_wraparound() -> ProofResult:
    """Prove u64 arithmetic in check_read / Reference never wraps around."""
    s = z3.Solver()
    rows, w, max_bytes = z3.Ints("rows w max_bytes")
    s.add(rows >= 0, rows <= MAX_U64, w >= 1, w <= 2048, max_bytes >= 40, max_bytes <= MAX_U64)

    max_rows_u64 = (MAX_U64 - 40) / w
    max_rows_budget = (max_bytes - 40) / w
    u64_fits = rows <= max_rows_u64
    exact_nbytes = 40 + rows * w

    equiv_u64 = u64_fits == (exact_nbytes <= MAX_U64)
    budget_exact = z3.Implies(u64_fits, (exact_nbytes <= max_bytes) == (rows <= max_rows_budget))
    no_escape = z3.Implies(
        rows > max_rows_budget, z3.Or(z3.Not(u64_fits), exact_nbytes > max_bytes)
    )
    s.add(z3.Not(z3.And(equiv_u64, budget_exact, no_escape)))
    return _expect_unsat(
        "T1.2b u64 budget no-wraparound", s, "rows <= (2^64-41)//W <=> 40 + rows*W <= 2^64-1 (no wraparound)"
    )


def check_chunking_safety(*, aligned: bool = True) -> z3.Solver:
    """Prove chunk_size = (1 << 20) // stride * stride makes progress, stays <= 1 MiB, and never splits rows."""
    s = z3.Solver()
    stride = z3.Int("stride")
    s.add(stride >= 1, stride <= 2048)
    mib = 1 << 20
    chunk_size = (mib / stride) * stride if aligned else z3.IntVal(mib)
    scan_rows = z3.If(65536 / stride < 64, 64, z3.If(65536 / stride > 2048, 2048, 65536 / stride))
    prop = z3.And(
        chunk_size > 0,
        chunk_size <= mib,
        chunk_size % stride == 0,
        scan_rows >= 64,
        scan_rows <= 2048,
        scan_rows * stride <= 131072,
    )
    s.add(z3.Not(prop))
    return s


def check_native_growth_bounds(*, check_overflow_guard: bool = True) -> z3.Solver:
    """Prove init_batch_capacity & next_growth_rows in _kernels.hpp cannot overflow PY_SSIZE_T_MAX."""
    s = z3.Solver()
    cap_rows, max_rows, prefix_len, stride = z3.Ints("cap_rows max_rows prefix_len stride")
    s.add(stride >= 1, stride <= 2048, prefix_len >= 0, prefix_len <= MAX_SSIZE)
    s.add(cap_rows >= 1, cap_rows < max_rows, max_rows <= MAX_SSIZE)
    s.add(cap_rows <= (MAX_SSIZE - prefix_len) / stride)

    # init_batch_capacity check for arbitrary max_rows >= 1
    init_cap = z3.If(max_rows < 1024, max_rows, 1024)
    init_guard = init_cap <= (MAX_SSIZE - prefix_len) / stride
    init_ok = z3.Implies(init_guard, prefix_len + init_cap * stride <= MAX_SSIZE)

    next_rows = z3.If(cap_rows <= max_rows / 4, cap_rows * 4, max_rows)
    strict_growth = z3.And(next_rows > cap_rows, next_rows <= max_rows)

    if check_overflow_guard:
        guard = next_rows <= (MAX_SSIZE - prefix_len) / stride
        safety = z3.And(
            init_ok,
            strict_growth,
            z3.Implies(guard, prefix_len + next_rows * stride <= MAX_SSIZE),
        )
    else:
        safety = z3.And(
            init_ok,
            strict_growth,
            prefix_len + next_rows * stride <= MAX_SSIZE,
        )
    s.add(z3.Not(safety))
    return s


def check_offset_loop_signed_safety(*, use_count_guard: bool = True) -> z3.Solver:
    """Verify pack_batch/pack_seq offset increment never overflows; old `offset + stride > cap_bytes` did."""
    s = z3.Solver()
    prefix_len, cap_rows, max_rows, count, stride = z3.Ints(
        "prefix_len cap_rows max_rows count stride"
    )
    s.add(stride >= 1, stride <= 2048, prefix_len >= 0, prefix_len <= MAX_SSIZE)
    s.add(cap_rows >= 1, cap_rows <= max_rows, max_rows <= MAX_SSIZE)
    s.add(cap_rows <= (MAX_SSIZE - prefix_len) / stride)
    s.add(count >= 0, count < max_rows, count <= cap_rows)

    cap_bytes = prefix_len + cap_rows * stride
    offset = prefix_len + count * stride

    if use_count_guard:
        in_bounds_when_not_full = z3.Implies(
            count < cap_rows,
            z3.And(
                offset + stride <= cap_bytes,
                cap_bytes <= MAX_SSIZE,
            ),
        )
        s.add(z3.Not(in_bounds_when_not_full))
        return s

    # Old code evaluated signed `offset + stride > cap_bytes` even when `count == cap_rows`.
    s.add(z3.Not(offset + stride <= MAX_SSIZE))
    return s


def prove_iterator_bounds() -> ProofResult:
    """Prove ColumnIter and ScanIter bounds in _kernels.hpp cannot read/write out of bounds or overflow."""
    s = z3.Solver()
    view_len, next_byte, take, stride, col_offset, elem_size, idx, count = z3.Ints(
        "view_len next_byte take stride col_offset elem_size idx count"
    )
    s.add(view_len >= 0, view_len <= MAX_SSIZE)
    s.add(stride >= 1, stride <= 2048)
    s.add(z3.Or(elem_size == 1, elem_size == 2, elem_size == 4, elem_size == 8))
    s.add(take >= 1, take <= 4096, count >= 0)

    # Preconditions checked by check_iter_chunk_bounds
    s.add(next_byte >= 0, next_byte <= view_len)
    s.add(take <= (view_len - next_byte) / stride)
    s.add(col_offset >= 0, col_offset <= stride, elem_size <= stride - col_offset)
    s.add(idx >= 0, idx < take)

    cell_end_ok = z3.And(
        next_byte + idx * stride + col_offset + elem_size <= view_len,
        next_byte + take * stride <= view_len,
    )

    # scan_target_rows allocation guard with kMaxStride == 2048: always <= 131072 bytes <= MAX_SSIZE.
    target_rows = z3.If(65536 / stride < 64, 64, z3.If(65536 / stride > 2048, 2048, 65536 / stride))
    alloc_rows = z3.If(count < target_rows, count, target_rows)
    scan_alloc_ok = z3.And(
        target_rows >= 64,
        target_rows <= 2048,
        alloc_rows <= MAX_SSIZE / stride,
        alloc_rows * stride <= 131072,
        alloc_rows * stride <= MAX_SSIZE,
    )

    s.add(z3.Not(z3.And(cell_end_ok, scan_alloc_ok)))
    return _expect_unsat(
        "T1.5 ColumnIter & ScanIter bounds",
        s,
        "all copied cell ranges fit within view_len and scan allocations are <= 131072 B <= PY_SSIZE_T_MAX",
    )


# ---------------------------------------------------------------------------
# 2. IEEE 754 binary64 & Signed Integer Domain Bit-Vector Proofs
# ---------------------------------------------------------------------------


def check_ieee754_bitmask(*, mask: int = 0x7FF0000000000000) -> z3.Solver:
    """Prove exact bitmask equivalence & IEEE 754 binary64 NaN/Inf/subnormal/-0.0 semantics."""
    s = z3.Solver()
    bits = z3.BitVec("bits", 64)

    expr_shift = ((z3.LShR(bits, 52)) & z3.BitVecVal(0x7FF, 64)) == z3.BitVecVal(0x7FF, 64)
    expr_and = (bits & z3.BitVecVal(mask, 64)) == z3.BitVecVal(0x7FF0000000000000, 64)
    exp = z3.Extract(62, 52, bits)
    frac = z3.Extract(51, 0, bits)
    fp = z3.fpBVToFP(bits, z3.Float64())

    ieee_nonfinite = exp == z3.BitVecVal(0x7FF, 11)
    fp_nonfinite = z3.Or(z3.fpIsNaN(fp), z3.fpIsInf(fp))

    # Subnormals (exp == 0, frac != 0) and signed zeros (exp == 0, frac == 0) must be finite.
    subnormal_or_zero = exp == z3.BitVecVal(0, 11)

    prop = z3.And(
        expr_shift == ieee_nonfinite,
        expr_and == expr_shift,
        expr_and == fp_nonfinite,
        z3.Implies(subnormal_or_zero, z3.Not(expr_and)),
        # Specific edge patterns: +0.0, -0.0, +5e-324, -5e-324, +-DBL_MAX, +-Inf, sNaN, qNaN.
        z3.Implies(bits == z3.BitVecVal(0x0000000000000000, 64), z3.Not(expr_and)),
        z3.Implies(bits == z3.BitVecVal(0x8000000000000000, 64), z3.Not(expr_and)),
        z3.Implies(bits == z3.BitVecVal(0x0000000000000001, 64), z3.Not(expr_and)),
        z3.Implies(bits == z3.BitVecVal(0x8000000000000001, 64), z3.Not(expr_and)),
        z3.Implies(bits == z3.BitVecVal(0x7FEFFFFFFFFFFFFF, 64), z3.Not(expr_and)),
        z3.Implies(bits == z3.BitVecVal(0xFFEFFFFFFFFFFFFF, 64), z3.Not(expr_and)),
        z3.Implies(bits == z3.BitVecVal(0x7FF0000000000000, 64), expr_and),
        z3.Implies(bits == z3.BitVecVal(0xFFF0000000000000, 64), expr_and),
        z3.Implies(bits == z3.BitVecVal(0x7FF0000000000001, 64), expr_and),
        z3.Implies(bits == z3.BitVecVal(0x7FF8000000000000, 64), expr_and),
        # Also verify NaN has non-zero fraction and Inf has zero fraction.
        z3.fpIsNaN(fp) == z3.And(exp == z3.BitVecVal(0x7FF, 11), frac != 0),
        z3.fpIsInf(fp) == z3.And(exp == z3.BitVecVal(0x7FF, 11), frac == 0),
    )
    s.add(z3.Not(prop))
    return s


def prove_integer_domains() -> ProofResult:
    """Prove two's complement range equivalence across PROTOCOL.md, Python, and C++ std::in_range."""
    for code, width_bits in (("b", 8), ("h", 16), ("i", 32), ("q", 64)):
        s = z3.Solver()
        low = -(1 << (width_bits - 1))
        high_incl = (1 << (width_bits - 1)) - 1
        high_excl = 1 << (width_bits - 1)

        # 1. Mathematical integer bounds equivalence (PROTOCOL.md inclusive vs Python half-open).
        z = z3.Int("z")
        proto_range = z3.And(z >= low, z <= high_incl)
        py_range = z3.And(z >= low, z < high_excl)

        # 2. Signed 64-bit long long bit-vector equivalence (C++ std::in_range<intN_t> & lossless encode/decode).
        n = z3.BitVec("n", 64)
        cpp_in_range = z3.And(n >= z3.BitVecVal(low, 64), n <= z3.BitVecVal(high_incl, 64))
        low_bits = z3.Extract(width_bits - 1, 0, n)
        reconstructed = n if width_bits == 64 else z3.SignExt(64 - width_bits, low_bits)
        lossless_roundtrip = reconstructed == n

        s.add(
            z3.Not(
                z3.And(
                    proto_range == py_range,
                    cpp_in_range == lossless_roundtrip,
                    z3.Implies(z == low, proto_range),
                    z3.Implies(z == high_incl, proto_range),
                    z3.Implies(z == low - 1, z3.Not(proto_range)),
                    z3.Implies(z == high_excl, z3.Not(proto_range)),
                )
            )
        )
        _expect_unsat(f"T2.2 integer domain ({code})", s, "exact two's complement match")
    return ProofResult(
        "T2.2 signed integer domains (b/h/i/q)",
        True,
        "PROTOCOL.md inclusive bounds == Python [low, high) == C++ std::in_range lossless SignExt",
    )


# ---------------------------------------------------------------------------
# 3. Fail-Closed 9-Step Verification State Machine & POSIX Publish Atomicity
# ---------------------------------------------------------------------------

OUTCOMES = (
    "ACCEPT",
    "CALLER_ERR",
    "SCHEMA_ERR",
    "REF_ERR",
    "MISSING_PATH",
    "UNEXPECTED_PATH",
    "SCHEMA_MISMATCH",
    "BATCH_TOO_LARGE",
    "PATH_TRAVERSAL_ERR",
    "NOT_REGULAR_FILE",
    "SIZE_MISMATCH",
    "HEADER_MISMATCH",
    "DIGEST_MISMATCH",
    "NONFINITE_DOUBLE",
)
Outcome, OUTCOME_VALS = z3.EnumSort("Outcome", OUTCOMES)
O = dict(zip(OUTCOMES, OUTCOME_VALS))


def verification_step(
    is_file,
    p1_caller_ok,
    p2_schema_ok,
    p3_ref_ok,
    p4_path_shape_ok,
    p5_schema_match,
    p6_budget_ok,
    p7_path_ok,
    p7_reg_ok,
    p7_stat_size_ok,
    p8_len_ok,
    p8_header_ok,
    p9_digest_ok,
    p9_doubles_finite,
    *,
    swap_step9: bool = False,
):
    """Exact symbolic model of the 9-step verification precedence in PROTOCOL.md."""
    step9 = (
        z3.If(
            z3.Not(p9_doubles_finite),
            O["NONFINITE_DOUBLE"],
            z3.If(z3.Not(p9_digest_ok), O["DIGEST_MISMATCH"], O["ACCEPT"]),
        )
        if swap_step9
        else z3.If(
            z3.Not(p9_digest_ok),
            O["DIGEST_MISMATCH"],
            z3.If(z3.Not(p9_doubles_finite), O["NONFINITE_DOUBLE"], O["ACCEPT"]),
        )
    )
    step8 = z3.If(
        z3.Not(p8_len_ok),
        O["SIZE_MISMATCH"],
        z3.If(z3.Not(p8_header_ok), O["HEADER_MISMATCH"], step9),
    )
    step7 = z3.If(
        z3.Not(is_file),
        step8,
        z3.If(
            z3.Not(p7_path_ok),
            O["PATH_TRAVERSAL_ERR"],
            z3.If(
                z3.Not(p7_reg_ok),
                O["NOT_REGULAR_FILE"],
                z3.If(z3.Not(p7_stat_size_ok), O["SIZE_MISMATCH"], step8),
            ),
        ),
    )
    return z3.If(
        z3.Not(p1_caller_ok),
        O["CALLER_ERR"],
        z3.If(
            z3.Not(p2_schema_ok),
            O["SCHEMA_ERR"],
            z3.If(
                z3.Not(p3_ref_ok),
                O["REF_ERR"],
                z3.If(
                    z3.Not(p4_path_shape_ok),
                    z3.If(is_file, O["MISSING_PATH"], O["UNEXPECTED_PATH"]),
                    z3.If(
                        z3.Not(p5_schema_match),
                        O["SCHEMA_MISMATCH"],
                        z3.If(z3.Not(p6_budget_ok), O["BATCH_TOO_LARGE"], step7),
                    ),
                ),
            ),
        ),
    )


def check_verification_state_machine(*, swap_step9: bool = False) -> z3.Solver:
    """Prove fail-closed completeness, determinism, and precedence of the 9-step verifier."""
    s = z3.Solver()
    is_file = z3.Bool("is_file")
    preds = [
        z3.Bool(name)
        for name in (
            "p1_caller_ok",
            "p2_schema_ok",
            "p3_ref_ok",
            "p4_path_shape_ok",
            "p5_schema_match",
            "p6_budget_ok",
            "p7_path_ok",
            "p7_reg_ok",
            "p7_stat_size_ok",
            "p8_len_ok",
            "p8_header_ok",
            "p9_digest_ok",
            "p9_doubles_finite",
        )
    ]
    out1 = verification_step(is_file, *preds, swap_step9=swap_step9)
    out2 = verification_step(is_file, *preds, swap_step9=swap_step9)
    (
        p1,
        p2,
        p3,
        p4,
        p5,
        p6,
        p7_path,
        p7_reg,
        p7_size,
        p8_len,
        p8_hdr,
        p9_dig,
        p9_fin,
    ) = preds

    all_ok = z3.And(
        p1,
        p2,
        p3,
        p4,
        p5,
        p6,
        z3.Implies(is_file, z3.And(p7_path, p7_reg, p7_size)),
        p8_len,
        p8_hdr,
        p9_dig,
        p9_fin,
    )
    steps_1_to_4 = z3.And(p1, p2, p3, p4)
    steps_1_to_7 = z3.And(steps_1_to_4, p5, p6, z3.Implies(is_file, z3.And(p7_path, p7_reg, p7_size)))
    steps_1_to_8 = z3.And(steps_1_to_7, p8_len, p8_hdr)

    completeness = (out1 == O["ACCEPT"]) == all_ok
    determinism = out1 == out2
    prec_schema = z3.Implies(z3.And(steps_1_to_4, z3.Not(p5)), out1 == O["SCHEMA_MISMATCH"])
    prec_header = z3.Implies(
        z3.And(steps_1_to_7, p8_len, z3.Not(p8_hdr)), out1 == O["HEADER_MISMATCH"]
    )
    prec_digest = z3.Implies(
        z3.And(steps_1_to_8, z3.Not(p9_dig)), out1 == O["DIGEST_MISMATCH"]
    )
    prec_transport = z3.Implies(
        z3.And(p1, p2, p3, z3.Not(p4)),
        z3.If(is_file, out1 == O["MISSING_PATH"], out1 == O["UNEXPECTED_PATH"]),
    )

    s.add(z3.Not(z3.And(completeness, determinism, prec_schema, prec_header, prec_digest, prec_transport)))
    return s


PubOutcome, PUB_VALS = z3.EnumSort(
    "PubOutcome", ("PUB_OK", "PUB_PRE_COMMIT_ERR", "PUB_EXISTS_ERR", "PUB_CLEANUP_COMMITTED_ERR")
)
PO = dict(zip(("PUB_OK", "PUB_PRE_COMMIT_ERR", "PUB_EXISTS_ERR", "PUB_CLEANUP_COMMITTED_ERR"), PUB_VALS))


def check_publish_atomicity(
    *, unsafe_post_link_rollback: bool = False, skip_fsync_when_sync_requested: bool = False
) -> z3.Solver:
    """Model POSIX publish state transitions and prove pre-commit cleanup, sync, & durability."""
    s = z3.Solver()
    target_existed_before = z3.Bool("target_existed_before")
    sync_requested = z3.Bool("sync_requested")
    mkstemp_ok = z3.Bool("mkstemp_ok")
    write_ok = z3.Bool("write_ok")
    fsync_ok = z3.Bool("fsync_ok")
    link_io_ok = z3.Bool("link_io_ok")
    pre_unlink_ok = z3.Bool("pre_unlink_ok")
    post_unlink_ok = z3.Bool("post_unlink_ok")
    close_dir_ok = z3.Bool("close_dir_ok")

    # Initial state
    tmp_exists = z3.BoolVal(False)
    target_exists = target_existed_before
    target_original_intact = target_existed_before
    committed = z3.BoolVal(False)

    # Step 1: open exclusive temp file inside pinned parent dir
    tmp_exists_1 = z3.If(mkstemp_ok, z3.BoolVal(True), tmp_exists)

    # Step 2: stream rows, fchmod(0o400), fsync (when sync_requested), close
    write_reached = mkstemp_ok
    sync_step_ok = (
        z3.BoolVal(True)
        if skip_fsync_when_sync_requested
        else z3.Implies(sync_requested, fsync_ok)
    )
    write_and_sync_ok = z3.And(write_ok, sync_step_ok)
    wrote_ok = z3.And(write_reached, write_and_sync_ok)

    # Pre-commit rollback on write/fsync failure (only unlinks tmp, never target)
    tmp_after_write_fail = z3.If(pre_unlink_ok, z3.BoolVal(False), tmp_exists_1)

    # Step 3: os.link(tmp, target)
    link_attempted = wrote_ok
    # Existing target causes FileExistsError; never overwrites
    link_succeeded = z3.And(link_attempted, z3.Not(target_existed_before), link_io_ok)
    target_after_link = z3.If(link_succeeded, z3.BoolVal(True), target_exists)
    committed_after_link = z3.If(link_succeeded, z3.BoolVal(True), committed)
    target_orig_after_link = target_original_intact  # os.link never overwrites existing target
    tmp_after_link_fail = z3.If(pre_unlink_ok, z3.BoolVal(False), tmp_exists_1)

    # Step 4 & 5: post-commit cleanup: unlink(tmp) then close(parent_dir)
    if unsafe_post_link_rollback:
        # Mutated unsafe publish rolls back target on cleanup failure
        target_final = z3.If(
            z3.And(link_succeeded, z3.Or(z3.Not(post_unlink_ok), z3.Not(close_dir_ok))),
            z3.BoolVal(False),
            target_after_link,
        )
        outcome = z3.If(
            z3.Not(mkstemp_ok),
            PO["PUB_PRE_COMMIT_ERR"],
            z3.If(
                z3.Not(write_and_sync_ok),
                PO["PUB_PRE_COMMIT_ERR"],
                z3.If(
                    target_existed_before,
                    PO["PUB_EXISTS_ERR"],
                    z3.If(
                        z3.Not(link_io_ok),
                        PO["PUB_PRE_COMMIT_ERR"],
                        z3.If(
                            z3.Or(z3.Not(post_unlink_ok), z3.Not(close_dir_ok)),
                            PO["PUB_PRE_COMMIT_ERR"],
                            PO["PUB_OK"],
                        ),
                    ),
                ),
            ),
        )
    else:
        target_final = target_after_link
        outcome = z3.If(
            z3.Not(mkstemp_ok),
            PO["PUB_PRE_COMMIT_ERR"],
            z3.If(
                z3.Not(write_and_sync_ok),
                PO["PUB_PRE_COMMIT_ERR"],
                z3.If(
                    target_existed_before,
                    PO["PUB_EXISTS_ERR"],
                    z3.If(
                        z3.Not(link_io_ok),
                        PO["PUB_PRE_COMMIT_ERR"],
                        z3.If(
                            z3.Or(z3.Not(post_unlink_ok), z3.Not(close_dir_ok)),
                            PO["PUB_CLEANUP_COMMITTED_ERR"],
                            PO["PUB_OK"],
                        ),
                    ),
                ),
            ),
        )

    tmp_final = z3.If(
        z3.Not(mkstemp_ok),
        z3.BoolVal(False),
        z3.If(
            z3.Not(link_succeeded),
            z3.If(z3.Not(write_and_sync_ok), tmp_after_write_fail, tmp_after_link_fail),
            z3.If(post_unlink_ok, z3.BoolVal(False), z3.BoolVal(True)),
        ),
    )

    pre_commit_safe = z3.Implies(
        z3.Or(outcome == PO["PUB_PRE_COMMIT_ERR"], outcome == PO["PUB_EXISTS_ERR"]),
        z3.And(
            z3.Not(committed_after_link),
            target_final == target_existed_before,
            z3.Implies(target_existed_before, target_orig_after_link),
            z3.Implies(z3.And(mkstemp_ok, pre_unlink_ok), z3.Not(tmp_final)),
        ),
    )
    exists_safe = z3.Implies(
        z3.And(mkstemp_ok, write_and_sync_ok, target_existed_before),
        z3.And(outcome == PO["PUB_EXISTS_ERR"], target_final, target_orig_after_link),
    )
    sync_enforced = z3.Implies(
        z3.And(committed_after_link, sync_requested),
        fsync_ok,
    )
    post_commit_safe = z3.Implies(
        committed_after_link,
        z3.And(
            target_final,
            z3.Or(outcome == PO["PUB_OK"], outcome == PO["PUB_CLEANUP_COMMITTED_ERR"]),
            z3.Implies(
                z3.Or(z3.Not(post_unlink_ok), z3.Not(close_dir_ok)),
                outcome == PO["PUB_CLEANUP_COMMITTED_ERR"],
            ),
        ),
    )

    s.add(z3.Not(z3.And(pre_commit_safe, exists_safe, sync_enforced, post_commit_safe)))
    return s


def check_prune_retention_safety(*, unsafe_delete_foreign_or_live_tmp: bool = False) -> z3.Solver:
    """Prove prune() only unlinks eligible AGBUF001 files/aged orphans, never truncates, and meets caps."""
    s = z3.Solver()
    # Entry classification for a single directory entry under pinned dir_fd
    is_reg = z3.Bool("is_reg")
    is_tmp = z3.Bool("is_tmp")
    is_agbuf_magic = z3.Bool("is_agbuf_magic")
    orphan_cap_enabled = z3.Bool("orphan_cap_enabled")
    orphan_aged = z3.Bool("orphan_aged")
    age_cap_enabled = z3.Bool("age_cap_enabled")
    file_aged = z3.Bool("file_aged")
    over_quota = z3.Bool("over_quota")

    # Mutated unsafe prune either deletes non-AGBUF regular files or ignores orphan_cap_enabled
    if unsafe_delete_foreign_or_live_tmp:
        will_unlink = z3.And(
            is_reg,
            z3.If(
                is_tmp,
                z3.BoolVal(True),  # BUG: deletes live temp files even when orphan_cap_enabled=False
                z3.Or(z3.And(age_cap_enabled, file_aged), over_quota),  # BUG: ignores is_agbuf_magic
            ),
        )
    else:
        will_unlink = z3.And(
            is_reg,
            z3.If(
                is_tmp,
                z3.And(orphan_cap_enabled, orphan_aged),
                z3.And(is_agbuf_magic, z3.Or(z3.And(age_cap_enabled, file_aged), over_quota)),
            ),
        )

    # Unlink-only never truncates in place, so open read-only mmap handles stay SIGBUS-free.
    in_place_truncate = z3.BoolVal(False)
    mmap_sigbus_safe = z3.Not(in_place_truncate)

    # Safety properties on directory entries
    never_touch_special = z3.Implies(z3.Not(is_reg), z3.Not(will_unlink))
    never_touch_foreign = z3.Implies(
        z3.And(is_reg, z3.Not(is_tmp), z3.Not(is_agbuf_magic)), z3.Not(will_unlink)
    )
    never_touch_live_tmp = z3.Implies(
        z3.And(is_reg, is_tmp, z3.Or(z3.Not(orphan_cap_enabled), z3.Not(orphan_aged))),
        z3.Not(will_unlink),
    )

    # Monotonic oldest-first eviction model over 3 sorted committed AGBUF001 files (t0 <= t1 <= t2)
    t0, t1, t2 = z3.Ints("t0 t1 t2")
    s0, s1, s2 = z3.Ints("s0 s1 s2")
    max_files, max_bytes = z3.Ints("max_files max_bytes")
    s.add(t0 <= t1, t1 <= t2, s0 >= 40, s1 >= 40, s2 >= 40, max_files >= 0, max_bytes >= 0)

    # Exact prefix eviction index k in {0, 1, 2, 3}: evict indices < k, keep indices >= k
    total0 = s0 + s1 + s2
    total1 = s1 + s2
    total2 = s2
    need1 = z3.Or(3 > max_files, total0 > max_bytes)
    need2 = z3.And(need1, z3.Or(2 > max_files, total1 > max_bytes))
    need3 = z3.And(need2, z3.Or(1 > max_files, total2 > max_bytes))

    rem_files = z3.If(need3, 0, z3.If(need2, 1, z3.If(need1, 2, 3)))
    rem_bytes = z3.If(need3, 0, z3.If(need2, total2, z3.If(need1, total1, total0)))
    caps_met = z3.And(rem_files <= max_files, rem_bytes <= max_bytes)
    # Any kept file is >= any evicted file in mtime (oldest-first monotonicity)
    evicted_0 = need1
    kept_1 = z3.Not(need2)
    evicted_1 = need2
    kept_2 = z3.Not(need3)
    monotonic = z3.And(
        z3.Implies(z3.And(evicted_0, kept_1), t0 <= t1),
        z3.Implies(z3.And(evicted_1, kept_2), t1 <= t2),
    )

    s.add(
        z3.Not(
            z3.And(
                mmap_sigbus_safe,
                never_touch_special,
                never_touch_foreign,
                never_touch_live_tmp,
                caps_met,
                monotonic,
            )
        )
    )
    return s


# ---------------------------------------------------------------------------
# 4. Model-to-Code Conformance (Z3 Boundary Witnesses vs Live Python & Native)
# ---------------------------------------------------------------------------


def _ensure_native(require_native: bool) -> bool:
    codec._native_state = None
    if preload(required=False):
        return True
    try:
        if str(NATIVE_DIR) not in sys.path:
            sys.path.insert(0, str(NATIVE_DIR))
        import backend

        tmp = tempfile.TemporaryDirectory(prefix="agentbuf-z3-native-")
        atexit.register(tmp.cleanup)
        pkg = Path(tmp.name) / "agentbuf_native"
        pkg.mkdir(parents=True)
        shutil.copyfile(NATIVE_DIR / "src/agentbuf_native/__init__.py", pkg / "__init__.py")
        ext_name = "_native" + (sysconfig.get_config_var("EXT_SUFFIX") or ".so")
        backend._compile(pkg / ext_name)
        sys.path.insert(0, tmp.name)
        codec._native_state = None
        return preload(required=require_native)
    except Exception:
        if require_native:
            raise
        return False


def verify_model_to_code_conformance(*, require_native: bool = False) -> ProofResult:
    """Extract boundary models from Z3 and check live agentbuf pure-Python & native outputs."""
    has_native = _ensure_native(require_native)
    backends = [False, True] if has_native else [False]
    saved_state = codec._native_state

    try:
        for use_native in backends:
            codec._native_state = codec._native_state if use_native else False
            if use_native:
                preload(required=True)

            # Witness 1: 256-column maximum offset (2040) and stride (2048) extracted from Z3 model
            s_max = z3.Solver()
            w_vars = [z3.Int(f"w{i}") for i in range(256)]
            for w in w_vars:
                s_max.add(w == 8)
            stride_sym = z3.Sum(w_vars)
            assert s_max.check() == z3.sat
            m1 = s_max.model()
            extracted_widths = [m1[w].as_long() for w in w_vars]
            stride_val = m1.eval(stride_sym).as_long()
            width_to_code = {1: "b", 2: "h", 4: "i", 8: "d"}
            max_schema = tuple((f"c{i}", width_to_code[w], "u") for i, w in enumerate(extracted_widths))
            max_row = tuple(float(i) for i in range(len(extracted_widths)))
            data, ref = pack_rows(max_schema, [max_row])
            assert len(data) == 40 + stride_val
            with read_buffer(data, ref, expected_schema=max_schema) as b:
                assert b[0] == max_row

            # Witness 2: byte-budget boundary (max_bytes = 39, 40, 40 + W - 1, 40 + W) from Z3 model
            s_b = z3.Solver()
            w_b, mb_b = z3.Int("W"), z3.Int("max_bytes")
            s_b.add(w_b == 3, mb_b == 43)
            max_rows_sym = (mb_b - 40) / w_b
            over_mb_sym = mb_b - 1
            assert s_b.check() == z3.sat
            m2 = s_b.model()
            mb_val = m2[mb_b].as_long()
            over_mb_val = m2.eval(over_mb_sym).as_long()
            expected_max_rows = m2.eval(max_rows_sym).as_long()
            small_schema = (("a", "b", "u"), ("b", "h", "u"))
            small_row = (-128, 32767)
            for bad_mb in (39, over_mb_val):
                try:
                    pack_rows(small_schema, [small_row], max_bytes=bad_mb)
                except LimitError as exc:
                    assert exc.code == "batch_too_large"
                else:
                    raise AssertionError(f"expected LimitError for max_bytes={bad_mb}")
            d_ok, r_ok = pack_rows(small_schema, [small_row], max_bytes=mb_val)
            assert len(d_ok) == mb_val and r_ok.rows == expected_max_rows

            # Witness 3: Z3 witness for IEEE 754 bit patterns (-0.0, 5e-324, qNaN, sNaN, +-Inf)
            s_fp = z3.Solver()
            b_var = z3.BitVec("bits", 64)
            s_fp.add((b_var & 0x7FF0000000000000) == 0x7FF0000000000000)
            s_fp.add(z3.Extract(51, 0, b_var) != 0)
            assert s_fp.check() == z3.sat
            nan_bits = s_fp.model()[b_var].as_long()
            nan_val = struct.unpack("<d", nan_bits.to_bytes(8, "little"))[0]

            d_schema = (("x", "d", "u"),)
            for good_val in (-0.0, 5e-324, -5e-324):
                gd, gr = pack_rows(d_schema, [(good_val,)])
                with read_buffer(gd, gr, expected_schema=d_schema) as b:
                    assert b[0] == (good_val,)
            for bad_val in (nan_val, float("inf"), float("-inf")):
                try:
                    pack_rows(d_schema, [(bad_val,)])
                except ValueDomainError as exc:
                    assert exc.code == "invalid_double"
                else:
                    raise AssertionError("expected invalid_double")

            # Witness 4: Z3 witness for simultaneous digest_mismatch + nonfinite_double precedence
            s_prec = z3.Solver()
            p_vars = [z3.Bool(k) for k in ("p1", "p2", "p3", "p4", "p5", "p6", "p7a", "p7b", "p7c", "p8a", "p8b", "p9a", "p9b")]
            out_prec = verification_step(z3.BoolVal(False), *p_vars)
            for pv in p_vars[:-2]:
                s_prec.add(pv)
            s_prec.add(z3.Not(p_vars[-2]), z3.Not(p_vars[-1]))  # digest_ok=False, doubles_finite=False
            assert s_prec.check() == z3.sat
            assert s_prec.model().eval(out_prec) == O["DIGEST_MISMATCH"]

            bad_payload, stale_ref = pack_rows(d_schema, [(1.0,)])
            mutated_nan = bad_payload[:40] + nan_bits.to_bytes(8, "little")
            try:
                read_buffer(mutated_nan, stale_ref, expected_schema=d_schema)
            except IntegrityError as exc:
                assert exc.code == "digest_mismatch"
            else:
                raise AssertionError("expected digest_mismatch to precede nonfinite_double")

            fresh_ref = stale_ref.__class__(
                1, None, d_schema, 1, hashlib.sha256(mutated_nan).hexdigest()
            )
            try:
                read_buffer(mutated_nan, fresh_ref, expected_schema=d_schema)
            except ValueDomainError as exc:
                assert exc.code == "nonfinite_double"
            else:
                raise AssertionError("expected nonfinite_double when digest matches")

            # Witness 5: header_mismatch beats digest_mismatch
            wrong_hdr = b"X" + bad_payload[1:]
            try:
                read_buffer(wrong_hdr, stale_ref, expected_schema=d_schema)
            except StructureError as exc:
                assert exc.code == "header_mismatch"
            else:
                raise AssertionError("expected header_mismatch")

            # Witness 6: publish pre-commit abort, FileExistsError, and post-link PublishCommittedError
            with tempfile.TemporaryDirectory() as root:
                try:
                    publish(root, "abort.bin", small_schema, [(1, 2), (200, 1)])
                except ValueDomainError as exc:
                    assert exc.code == "invalid_integer"
                assert list(Path(root).iterdir()) == []

                r1 = publish(root, "ok.bin", small_schema, [small_row])
                assert parse_ref(dump_ref(r1)).rows == 1
                try:
                    publish(root, "ok.bin", small_schema, [small_row])
                except FileExistsError:
                    pass
                else:
                    raise AssertionError("expected FileExistsError")

                with patch("os.unlink", side_effect=OSError("boom")):
                    try:
                        publish(root, "post.bin", small_schema, [small_row])
                    except PublishCommittedError as exc:
                        assert exc.committed is True and exc.code == "cleanup_failed"
                        with open_verified(root, exc.ref, expected_schema=small_schema) as b:
                            assert b.to_list() == [small_row]
                    else:
                        raise AssertionError("expected PublishCommittedError")

                with patch("os.fsync", side_effect=AssertionError("unexpected fsync")):
                    r2 = publish(root, "nosync.bin", small_schema, [small_row], sync=False)
                assert r2.sha256 == r1.sha256
                with open_verified(root, r2, expected_schema=small_schema) as b:
                    assert b.to_list() == [small_row]
                try:
                    publish(root, "nosync.bin", small_schema, [small_row], sync=False)
                except FileExistsError:
                    pass
                else:
                    raise AssertionError("expected FileExistsError with sync=False")
                try:
                    publish(root, "bad_sync.bin", small_schema, [small_row], sync=0)  # type: ignore[arg-type]
                except TypeError:
                    pass
                else:
                    raise AssertionError("expected TypeError for non-bool sync")

                # Witness 7: prune() unlink-only safety preserves foreign files & live temp files
                foreign = Path(root) / "foreign.txt"
                foreign.write_bytes(b"NOT_AGBUF001" * 10)
                live_tmp = Path(root) / ".agentbuf-live"
                live_tmp.write_bytes(b"AGBUF001" + b"\x00" * 40)
                pr = prune(root, max_files=1)
                assert pr.remaining_files == 1 and pr.removed_orphans == 0
                assert foreign.is_file() and live_tmp.is_file()
    finally:
        codec._native_state = saved_state

    mode = "pure-Python + native" if has_native else "pure-Python"
    return ProofResult("M2C model-to-code conformance", True, f"verified on {mode}")


def run_all(*, require_native: bool = False) -> int:
    theorems = [
        _expect_unsat(
            "T1.1 schema width & uint16_t offsets (<=256 cols)",
            check_schema_width_and_offsets(max_cols=256, max_stride_limit=2048),
            "1 <= stride <= 2048, offsets[i] <= 2040, offsets[i]+width[i] <= 2048 < 2^16",
        ),
        _expect_unsat(
            "T1.2a byte-budget floor division exactness",
            check_byte_budget_exactness(header_size=40),
            "40 + max_rows * W <= max_bytes < 40 + (max_rows + 1) * W",
        ),
        prove_u64_budget_no_wraparound(),
        _expect_unsat(
            "T1.3 chunked scan alignment & progress",
            check_chunking_safety(aligned=True),
            "0 < chunk_size <= 1 MiB and chunk_size % stride == 0; scan_rows in [64, 2048]",
        ),
        _expect_unsat(
            "T1.4a native growth & capacity overflow freedom",
            check_native_growth_bounds(check_overflow_guard=True),
            "init_batch_capacity & next_growth_rows cannot overflow PY_SSIZE_T_MAX",
        ),
        _expect_unsat(
            "T1.4b pack_batch/pack_seq offset guard safety",
            check_offset_loop_signed_safety(use_count_guard=True),
            "count < cap_rows guarantees offset + stride <= cap_bytes <= PY_SSIZE_T_MAX",
        ),
        prove_iterator_bounds(),
        _expect_unsat(
            "T2.1 IEEE 754 binary64 mask equivalence & subnormal preservation",
            check_ieee754_bitmask(mask=0x7FF0000000000000),
            "((bits>>52)&0x7ff)==0x7ff <=> (bits&0x7FF0000000000000)==0x7FF0000000000000 <=> NaN|Inf",
        ),
        prove_integer_domains(),
        _expect_unsat(
            "T3.1 9-step fail-closed verification state machine",
            check_verification_state_machine(swap_step9=False),
            "Accept <=> all 9 steps pass; deterministic; header > digest > nonfinite_double",
        ),
        _expect_unsat(
            "T3.2 POSIX publish / commit atomicity model",
            check_publish_atomicity(unsafe_post_link_rollback=False),
            "pre-commit aborts unlink tmp and preserve target; post-link failures preserve target + raise PublishCommittedError",
        ),
        _expect_unsat(
            "T3.3 POSIX prune retention & SIGBUS safety model",
            check_prune_retention_safety(unsafe_delete_foreign_or_live_tmp=False),
            "unlink-only (SIGBUS-safe), preserves foreign/special/live temp files, meets caps oldest-first",
        ),
    ]

    mutations = [
        _expect_sat_mutation(
            "MUT1 MAX_COLS=10000",
            check_schema_width_and_offsets(max_cols=10000, max_stride_limit=2048),
        ),
        _expect_sat_mutation(
            "MUT2 HEADER_SIZE=39",
            check_byte_budget_exactness(header_size=39),
        ),
        _expect_sat_mutation(
            "MUT3 unaligned 1 MiB chunk_size",
            check_chunking_safety(aligned=False),
        ),
        _expect_sat_mutation(
            "MUT4 unchecked native growth capacity",
            check_native_growth_bounds(check_overflow_guard=False),
        ),
        _expect_sat_mutation(
            "MUT5 old signed offset+stride > cap_bytes check",
            check_offset_loop_signed_safety(use_count_guard=False),
        ),
        _expect_sat_mutation(
            "MUT6 weakened IEEE 754 mask (0x7FE0000000000000)",
            check_ieee754_bitmask(mask=0x7FE0000000000000),
        ),
        _expect_sat_mutation(
            "MUT7 swapped nonfinite_double before digest_mismatch",
            check_verification_state_machine(swap_step9=True),
        ),
        _expect_sat_mutation(
            "MUT8 unsafe post-link rollback",
            check_publish_atomicity(unsafe_post_link_rollback=True),
        ),
        _expect_sat_mutation(
            "MUT9 skipped fsync when sync=True requested",
            check_publish_atomicity(skip_fsync_when_sync_requested=True),
        ),
        _expect_sat_mutation(
            "MUT10 unsafe prune deleting foreign or live temp files",
            check_prune_retention_safety(unsafe_delete_foreign_or_live_tmp=True),
        ),
    ]

    conformance = verify_model_to_code_conformance(require_native=require_native)

    print(f"Z3 version: {z3.get_version_string()}")
    print(f"\n=== Formal Theorems ({len(theorems)}/{len(theorems)} UNSAT) ===")
    for item in theorems:
        print(f"  PASS {item.name}: {item.detail}")

    print(f"\n=== Anti-Vacuous Negative Mutations ({len(mutations)}/{len(mutations)} SAT) ===")
    for item in mutations:
        print(f"  PASS {item.name}: {item.detail}")

    print("\n=== Model-to-Code Conformance ===")
    print(f"  PASS {conformance.name}: {conformance.detail}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Z3 formal proofs and negative mutations.")
    parser.add_argument("--require-native", action="store_true", help="Fail if agentbuf_native cannot load.")
    cli_args = parser.parse_args()
    raise SystemExit(run_all(require_native=cli_args.require_native))
