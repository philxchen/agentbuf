# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "hypothesis",
# ]
# ///
"""Property-based & differential verification of AgentBuf (pure Python vs C++23 native)."""

from __future__ import annotations

import argparse
import atexit
import gc
import hashlib
import json
import math
import os
import shutil
import struct
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
NATIVE_DIR = REPO_ROOT / "native"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agentbuf import (  # noqa: E402
    AgentBufError,
    IntegrityError,
    LimitError,
    PathError,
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

CLOSED_ERROR_REGISTRY = frozenset(
    {
        ("VersionError", "unsupported_version"),
        ("PathError", "invalid_root"),
        ("PathError", "invalid_path_component"),
        ("PathError", "not_regular_file"),
        ("LimitError", "reference_too_large"),
        ("LimitError", "too_many_columns"),
        ("LimitError", "schema_too_large"),
        ("LimitError", "batch_too_large"),
        ("IntegrityError", "digest_mismatch"),
        ("StructureError", "invalid_json"),
        ("StructureError", "duplicate_json_key"),
        ("StructureError", "invalid_reference"),
        ("StructureError", "invalid_path_type"),
        ("StructureError", "invalid_rows"),
        ("StructureError", "invalid_sha256"),
        ("StructureError", "missing_path"),
        ("StructureError", "unexpected_path"),
        ("StructureError", "invalid_schema"),
        ("StructureError", "invalid_field"),
        ("StructureError", "invalid_field_name"),
        ("StructureError", "invalid_type_code"),
        ("StructureError", "invalid_unit"),
        ("StructureError", "schema_mismatch"),
        ("StructureError", "size_mismatch"),
        ("StructureError", "header_mismatch"),
        ("ValueDomainError", "invalid_row"),
        ("ValueDomainError", "row_width_mismatch"),
        ("ValueDomainError", "invalid_integer"),
        ("ValueDomainError", "invalid_double"),
        ("ValueDomainError", "nonfinite_double"),
        ("PublishCommittedError", "cleanup_failed"),
    }
)

def _parse_args():
    parser = argparse.ArgumentParser(description="Run Hypothesis properties for AgentBuf.")
    parser.add_argument("--examples", type=int, default=200, help="Max Hypothesis examples per property.")
    parser.add_argument("--require-native", action="store_true", help="Fail if agentbuf_native cannot load.")
    return parser.parse_known_args()


_CLI_ARGS, _ = _parse_args() if __name__ == "__main__" else (argparse.Namespace(examples=200, require_native=False), [])
_MAX_EXAMPLES = max(1, int(os.environ.get("HYPOTHESIS_MAX_EXAMPLES", _CLI_ARGS.examples)))


class CustomIterable:
    """Non-tuple/list row iterable that triggers native->Python fallback packing."""

    def __init__(self, items):
        self._items = tuple(items)

    def __iter__(self):
        return iter(self._items)


class IntChild(int):
    pass


class FloatChild(float):
    pass


_NATIVE_MOD = None
_TMP_NATIVE_DIR: tempfile.TemporaryDirectory[str] | None = None


def _ensure_native(require_native: bool) -> object | None:
    global _NATIVE_MOD, _TMP_NATIVE_DIR
    codec._native_state = None
    if preload(required=False):
        _NATIVE_MOD = codec.loaded_native()
        return _NATIVE_MOD

    # Compile a temporary _native extension into an isolated temp directory (never into the repo).
    try:
        if str(NATIVE_DIR) not in sys.path:
            sys.path.insert(0, str(NATIVE_DIR))
        import backend

        tmp = tempfile.TemporaryDirectory(prefix="agentbuf-prop-native-")
        _TMP_NATIVE_DIR = tmp
        atexit.register(tmp.cleanup)
        pkg = Path(tmp.name) / "agentbuf_native"
        pkg.mkdir(parents=True)
        shutil.copyfile(NATIVE_DIR / "src/agentbuf_native/__init__.py", pkg / "__init__.py")
        ext_name = "_native" + (sysconfig.get_config_var("EXT_SUFFIX") or ".so")
        backend._compile(pkg / ext_name)
        sys.path.insert(0, tmp.name)
        codec._native_state = None
        if preload(required=require_native):
            _NATIVE_MOD = codec.loaded_native()
            return _NATIVE_MOD
    except Exception:
        if require_native:
            raise
    return None


def _assert_closed_error(exc: AgentBufError) -> None:
    key = (type(exc).__name__, exc.code)
    if key not in CLOSED_ERROR_REGISTRY:
        raise AssertionError(f"Undocumented AgentBufError: {key!r}")


def _assert_cells_equal(actual_rows, expected_rows) -> None:
    assert len(actual_rows) == len(expected_rows)
    for row_a, row_b in zip(actual_rows, expected_rows):
        assert len(row_a) == len(row_b)
        for a, b in zip(row_a, row_b):
            assert a == b
            if isinstance(a, float) or isinstance(b, float):
                assert isinstance(a, float)
                assert math.copysign(1.0, a) == math.copysign(1.0, float(b))


# ---------------------------------------------------------------------------
# Hypothesis Strategies
# ---------------------------------------------------------------------------

TRICKY_NAMES = [
    "id",
    "ms",
    "score",
    "class",
    "from",
    "é",
    "µ_1",
    "字段",
    "e\u0301",
    "α_β",
    "_x",
]
TRICKY_UNITS = [
    "ms",
    " µ ",
    'a"b',
    "a\\b",
    "秒",
    "ratio [1]",
    "a/b",
    "µs",
    "index",
]
TYPE_CODES = ("b", "h", "i", "q", "d")
INT_BOUNDS = {
    "b": (-(1 << 7), (1 << 7) - 1),
    "h": (-(1 << 15), (1 << 15) - 1),
    "i": (-(1 << 31), (1 << 31) - 1),
    "q": (-(1 << 63), (1 << 63) - 1),
}


@st.composite
def valid_schemas(draw, *, allow_max_width: bool = True):
    if allow_max_width:
        ncols = draw(
            st.one_of(
                st.integers(min_value=1, max_value=8),
                st.integers(min_value=9, max_value=64),
                st.just(256),
            )
        )
    else:
        ncols = draw(st.integers(min_value=1, max_value=16))

    fields = []
    used_names: set[str] = set()
    for idx in range(ncols):
        if idx < len(TRICKY_NAMES) and draw(st.booleans()):
            candidate = TRICKY_NAMES[idx]
            name = candidate if candidate not in used_names else f"c_{idx}"
        else:
            name = f"col_{idx}"
        used_names.add(name)
        code = draw(st.sampled_from(TYPE_CODES))
        unit = draw(st.sampled_from(TRICKY_UNITS))
        fields.append((name, code, unit))
    return tuple(fields)


def _valid_cell(draw, code: str):
    if code == "d":
        return draw(
            st.one_of(
                st.sampled_from(
                    [
                        -0.0,
                        0.0,
                        5e-324,
                        -5e-324,
                        sys.float_info.max,
                        -sys.float_info.max,
                        2**53 + 2,
                        -(2**100),
                        2**100,
                        int(sys.float_info.max),
                    ]
                ),
                st.floats(allow_nan=False, allow_infinity=False),
            )
        )
    low, high = INT_BOUNDS[code]
    return draw(
        st.one_of(
            st.sampled_from([low, low + 1, -1, 0, 1, high - 1, high]),
            st.integers(min_value=low, max_value=high),
        )
    )


def _invalid_cell(draw, code: str):
    if code == "d":
        return draw(
            st.sampled_from(
                [
                    True,
                    False,
                    None,
                    float("nan"),
                    float("inf"),
                    float("-inf"),
                    2**53 + 1,
                    -(2**53 + 1),
                    2**1024,
                    -(2**1024),
                    "1.0",
                    FloatChild(1.0),
                    IntChild(1),
                ]
            )
        )
    low, high = INT_BOUNDS[code]
    return draw(
        st.sampled_from(
            [
                low - 1,
                high + 1,
                True,
                False,
                None,
                1.0,
                "1",
                IntChild(0),
                10**30,
            ]
        )
    )


def _wrap_row(draw, values: tuple):
    kind = draw(st.sampled_from(["tuple", "list", "iter", "custom"]))
    if kind == "tuple":
        return tuple(values)
    if kind == "list":
        return list(values)
    if kind == "iter":
        return iter(values)
    return CustomIterable(values)


def _materialize_rows_for_rerun(raw_rows):
    """Clone row specs so generators/iterators can be re-evaluated identically on both backends."""
    specs = []
    for item in raw_rows:
        if isinstance(item, tuple):
            specs.append(("tuple", item))
        elif isinstance(item, list):
            specs.append(("list", tuple(item)))
        elif isinstance(item, CustomIterable):
            specs.append(("custom", item._items))
        else:
            specs.append(("bad", item))
    return specs


def _instantiate_rows(specs):
    out = []
    for kind, payload in specs:
        if kind == "tuple":
            out.append(payload)
        elif kind == "list":
            out.append(list(payload))
        elif kind == "custom":
            out.append(CustomIterable(payload))
        else:
            out.append(payload)
    return out


@st.composite
def mixed_row_streams(draw, schema):
    nrows = draw(st.integers(min_value=0, max_value=24))
    inject_bad = draw(st.booleans()) and nrows > 0
    bad_idx = draw(st.integers(min_value=0, max_value=nrows - 1)) if inject_bad else -1

    specs = []
    for r in range(nrows):
        if r == bad_idx:
            bad_kind = draw(st.sampled_from(["cell", "width", "container"]))
            if bad_kind == "container":
                bad_row = draw(st.sampled_from(["bad", b"bad", {1: 2}, {1}, None, 42]))
                specs.append(("bad", bad_row))
            elif bad_kind == "width":
                if len(schema) > 1 and draw(st.booleans()):
                    vals = tuple(_valid_cell(draw, c) for _, c, _ in schema[:-1])
                else:
                    vals = tuple(_valid_cell(draw, c) for _, c, _ in schema) + (0,)
                kind = draw(st.sampled_from(["tuple", "list", "custom"]))
                specs.append((kind, vals))
            else:
                col_i = draw(st.integers(min_value=0, max_value=len(schema) - 1))
                vals = []
                for idx, (_, code, _) in enumerate(schema):
                    vals.append(
                        _invalid_cell(draw, code) if idx == col_i else _valid_cell(draw, code)
                    )
                kind = draw(st.sampled_from(["tuple", "list", "custom"]))
                specs.append((kind, tuple(vals)))
        else:
            vals = tuple(_valid_cell(draw, c) for _, c, _ in schema)
            kind = draw(st.sampled_from(["tuple", "list", "custom"]))
            specs.append((kind, vals))
    as_gen = draw(st.booleans())
    return specs, as_gen


# ---------------------------------------------------------------------------
# Property Test Suite
# ---------------------------------------------------------------------------


class PropertyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = _NATIVE_MOD

    def _run_both_backends(self, fn):
        saved = codec._native_state
        try:
            codec._native_state = False
            py_res = fn(False)
            if self.native is None:
                return py_res, None
            codec._native_state = self.native
            nat_res = fn(True)
            return py_res, nat_res
        finally:
            codec._native_state = saved

    @settings(max_examples=_MAX_EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(data=st.data())
    def test_differential_pure_vs_native_roundtrip_and_queries(self, data):
        schema = data.draw(valid_schemas(allow_max_width=True))
        specs, as_gen = data.draw(mixed_row_streams(schema))
        stride = sum({"b": 1, "h": 2, "i": 4, "q": 8, "d": 8}[c] for _, c, _ in schema)
        budget = data.draw(
            st.one_of(
                st.just(8_388_608),
                st.integers(min_value=0, max_value=40 + stride * (len(specs) + 2)),
            )
        )
        col_subset = sorted(
            data.draw(
                st.lists(
                    st.integers(min_value=0, max_value=len(schema) - 1),
                    min_size=1,
                    max_size=min(len(schema), 5),
                    unique=True,
                )
            )
        )
        sel_names = [schema[i][0] for i in col_subset]
        start = data.draw(st.sampled_from([None, -100, -1, 0, 1, 5, 100]))
        stop = data.draw(st.sampled_from([None, -100, -1, 0, 1, 5, 100]))
        step = data.draw(st.sampled_from([1, 2, -1, -2]))

        def exec_pack_and_query(_use_native):
            rows_in = (
                (row for row in _instantiate_rows(specs)) if as_gen else _instantiate_rows(specs)
            )
            try:
                payload, ref = pack_rows(schema, rows_in, max_bytes=budget)
            except AgentBufError as exc:
                _assert_closed_error(exc)
                return ("err", type(exc).__name__, exc.code)
            with read_buffer(payload, dump_ref(ref), expected_schema=schema, max_bytes=budget) as b:
                return (
                    "ok",
                    payload,
                    ref,
                    b.to_list(),
                    b[start:stop:step],
                    b.to_list(sel_names, start=start, stop=stop),
                    list(b.scan(sel_names, start=start, stop=stop)),
                    list(b.column(sel_names[0], start=start, stop=stop)),
                )

        py_out, nat_out = self._run_both_backends(exec_pack_and_query)
        if nat_out is None:
            return
        if py_out[0] == "err":
            self.assertEqual(py_out, nat_out)
            return
        self.assertEqual(nat_out[0], "ok")
        self.assertEqual(py_out[1], nat_out[1])  # exact wire bytes
        self.assertEqual(py_out[2], nat_out[2])  # exact Reference & sha256
        _assert_cells_equal(nat_out[3], py_out[3])
        _assert_cells_equal(nat_out[4], py_out[4])
        _assert_cells_equal(nat_out[5], py_out[5])
        _assert_cells_equal(nat_out[6], py_out[6])
        _assert_cells_equal([(v,) for v in nat_out[7]], [(v,) for v in py_out[7]])

    @settings(max_examples=max(20, _MAX_EXAMPLES // 5), deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        delta=st.sampled_from([-1, 0, 1, 25]),
        as_gen=st.booleans(),
        fallback_kind=st.sampled_from(["none", "first", "threshold", "end"]),
        bad_tail=st.booleans(),
    )
    def test_native_threshold_boundary_parity(self, delta, as_gen, fallback_kind, bad_tail):
        if self.native is None:
            return
        n = codec.NATIVE_THRESHOLD + delta
        schema = (("k", "b", "u"), ("v", "d", "ratio"))
        base = [(i % 100 - 50, (-0.0 if i % 3 == 0 else (5e-324 if i % 3 == 1 else float(i)))) for i in range(n)]
        if fallback_kind == "first" and n > 0:
            base[0] = CustomIterable(base[0])
        elif fallback_kind == "threshold" and n > codec.NATIVE_THRESHOLD:
            base[codec.NATIVE_THRESHOLD] = CustomIterable(base[codec.NATIVE_THRESHOLD])
        elif fallback_kind == "end" and n > 0:
            base[-1] = CustomIterable(base[-1])
        if bad_tail and n > 0:
            base[-1] = (200, 1.0)

        def run_case(_use_native):
            seq = (r for r in base) if as_gen else list(base)
            try:
                data_bytes, ref = pack_rows(schema, seq)
            except AgentBufError as exc:
                _assert_closed_error(exc)
                return ("err", type(exc).__name__, exc.code)
            with tempfile.TemporaryDirectory() as root:
                fref = publish(root, "tbl.bin", schema, (r for r in base) if as_gen else list(base))
                with open_verified(root, dump_ref(fref), expected_schema=schema) as fb:
                    col_sum = sum(fb.column("k", start=100, stop=n - 10))
                    scan_head = list(
                        fb.scan(["k", "v"], start=max(0, n - 5), stop=n)
                    )
            with read_buffer(data_bytes, ref, expected_schema=schema) as mb:
                m_tail = mb.to_list(start=max(0, n - 5))
            return ("ok", data_bytes, ref, fref.sha256, col_sum, scan_head, m_tail)

        py_out, nat_out = self._run_both_backends(run_case)
        self.assertEqual(py_out[0], nat_out[0])
        if py_out[0] == "err":
            self.assertEqual(py_out, nat_out)
        else:
            self.assertEqual(py_out[1], nat_out[1])
            self.assertEqual(py_out[2], nat_out[2])
            self.assertEqual(py_out[3], nat_out[3])
            self.assertEqual(py_out[4], nat_out[4])
            _assert_cells_equal(nat_out[5], py_out[5])
            _assert_cells_equal(nat_out[6], py_out[6])

    def test_all_six_native_exports_exercised(self):
        if self.native is None:
            return
        called = {
            "pack_record": 0,
            "pack_batch": 0,
            "pack_seq": 0,
            "all_finite_doubles": 0,
            "iter_column": 0,
            "iter_scan": 0,
        }

        class SpyNative:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                fn = getattr(self._inner, name)
                if name not in called:
                    return fn

                def wrapped(*args, **kwargs):
                    called[name] += 1
                    return fn(*args, **kwargs)

                return wrapped

        saved = codec._native_state
        try:
            codec._native_state = SpyNative(self.native)
            schema = (("a", "q", "u"), ("b", "d", "u"))
            # 1) pack_seq + fallback -> pack_record
            d1, r1 = pack_rows(schema, [(1, -0.0), CustomIterable((2, 5e-324)), CustomIterable((3, 1.5))])
            # 2) pack_batch
            d2, r2 = pack_rows(schema, (x for x in [(1, -0.0), (2, 0.5)]))
            self.assertEqual(d2[:40], d1[:40])
            self.assertEqual(r2.rows, 2)
            # 3) all_finite_doubles + iter_column + iter_scan
            with read_buffer(d1, r1, expected_schema=schema) as b:
                self.assertEqual(list(b.column("a")), [1, 2, 3])
                self.assertEqual(list(b.scan(["a", "b"])), [(1, -0.0), (2, 5e-324), (3, 1.5)])
        finally:
            codec._native_state = saved

        for sym, count in called.items():
            self.assertGreater(count, 0, f"Native export {sym} was never exercised")

    @settings(max_examples=_MAX_EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        raw_bytes=st.one_of(
            st.binary(min_size=0, max_size=512),
            st.just(b"\xef\xbb\xbf{}"),
            st.just(b'{"version":1,"path":null,"schema":[["a","b","u"]],"rows":0,"r\\u006fws":0,"sha256":"' + b"0" * 64 + b'"}'),
            st.just(b'{"version":1,"path":null,"schema":[["a","b","u"]],"rows":NaN,"sha256":"' + b"0" * 64 + b'"}'),
            st.just(b"[" * 2000 + b"]" * 2000),
        ),
        budget=st.integers(min_value=0, max_value=2048),
    )
    def test_adversarial_parse_ref_closed_registry(self, raw_bytes, budget):
        try:
            ref = parse_ref(raw_bytes, max_ref_bytes=budget)
        except AgentBufError as exc:
            _assert_closed_error(exc)
        else:
            self.assertEqual(ref.version, 1)

        try:
            raw_text = raw_bytes.decode("utf-8", errors="surrogatepass")
        except Exception:
            return
        try:
            parse_ref(raw_text, max_ref_bytes=budget)
        except AgentBufError as exc:
            _assert_closed_error(exc)

    @settings(max_examples=_MAX_EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(data=st.data())
    def test_adversarial_buffer_and_path_closed_registry(self, data):
        schema = (("id", "q", "index"), ("score", "d", "ratio"))
        rows = [(i, -0.0 if i % 2 == 0 else 5e-324) for i in range(data.draw(st.integers(0, 6)))]
        good_data, good_ref = pack_rows(schema, rows)

        # Mutate payload in arbitrary ways (truncation, extension, bitflip, NaN/Inf injection)
        mut = bytearray(good_data)
        op = data.draw(st.sampled_from(["truncate", "extend", "flip", "nan_stale", "nan_fresh", "bad_hdr", "bad_path"]))
        if op == "truncate" and len(mut) > 0:
            cut = data.draw(st.integers(0, len(mut) - 1))
            mut = mut[:cut]
        elif op == "extend":
            mut.extend(data.draw(st.binary(min_size=1, max_size=32)))
        elif op == "flip" and len(mut) > 0:
            pos = data.draw(st.integers(0, len(mut) - 1))
            bit = data.draw(st.integers(0, 7))
            mut[pos] ^= 1 << bit
        elif op in ("nan_stale", "nan_fresh") and len(mut) >= 56:
            bad_bits = data.draw(
                st.sampled_from([0x7FF0000000000000, 0xFFF0000000000000, 0x7FF0000000000001, 0x7FF8000000000000])
            )
            row_idx = data.draw(st.integers(0, len(rows) - 1))
            off = 40 + row_idx * 16 + 8
            mut[off : off + 8] = bad_bits.to_bytes(8, "little")
        elif op == "bad_hdr":
            mut[0:8] = b"BADMAGIC"

        ref_dict = json.loads(dump_ref(good_ref))
        if op == "nan_fresh":
            ref_dict["sha256"] = hashlib.sha256(mut).hexdigest()
        if op == "bad_path":
            ref_dict["path"] = data.draw(
                st.sampled_from(["batches/a.bin", "", "../x", "a//b", "a\\b", "x\x00y", "é" * 128])
            )

        wire = json.dumps(ref_dict, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        def run_buffer(_use_native):
            try:
                with read_buffer(bytes(mut), wire, expected_schema=schema) as b:
                    return ("ok", b.to_list())
            except AgentBufError as exc:
                _assert_closed_error(exc)
                return ("err", type(exc).__name__, exc.code)

        py_out, nat_out = self._run_both_backends(run_buffer)
        if nat_out is not None:
            self.assertEqual(py_out, nat_out)

        # Also check hostile paths on open_verified / publish
        hostile_path = data.draw(
            st.sampled_from(["", "/abs", "a/", ".", "..", "a/../b", "a//b", "a\\b", "x\x00", "\ud800", "é" * 128])
        )
        with tempfile.TemporaryDirectory() as root:
            try:
                publish(root, hostile_path, schema, rows)
            except AgentBufError as exc:
                _assert_closed_error(exc)
            else:
                raise AssertionError(f"Expected PathError for {hostile_path!r}")
            try:
                bad_file_wire = json.dumps(ref_dict | {"path": hostile_path}).encode("utf-8", errors="surrogatepass")
                open_verified(root, bad_file_wire, expected_schema=schema)
            except AgentBufError as exc:
                _assert_closed_error(exc)
            else:
                raise AssertionError(f"Expected error for open_verified path {hostile_path!r}")

    @settings(max_examples=max(20, _MAX_EXAMPLES // 4), deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        nrows=st.integers(min_value=1, max_value=300),
        step_col=st.integers(min_value=0, max_value=5),
        step_scan=st.integers(min_value=0, max_value=5),
        use_mmap=st.booleans(),
        sync=st.booleans(),
    )
    def test_batch_lifecycle_close_and_mmap_release(self, nrows, step_col, step_scan, use_mmap, sync):
        # For use_mmap=True, create > 1 MiB file using wide 256-col schema (~530 rows > 1 MiB).
        if use_mmap:
            schema = tuple((f"c{i}", "q", "u") for i in range(64))  # 512 B/row -> 2050 rows = 1,049,640 B > 1 MiB
            actual_rows = 2050
            row = tuple(range(64))
            rows = [row] * actual_rows
        else:
            schema = (("a", "i", "ms"), ("b", "d", "r"))
            actual_rows = nrows
            rows = [(i, -0.0 if i % 2 == 0 else float(i)) for i in range(actual_rows)]

        def check_lifecycle(_use_native):
            with tempfile.TemporaryDirectory() as root:
                ref = publish(root, "life.bin", schema, rows, sync=sync)
                with open_verified(root, ref, expected_schema=schema) as b:
                    raw_data = b._data
                    # Unlinking while mapped must never trigger SIGBUS or invalidate live readers.
                    pr = prune(root, max_files=0)
                    self.assertEqual(pr.removed_files, 1)
                    self.assertEqual(pr.remaining_files, 0)
                    col_it = b.column(schema[-1][0])
                    scan_it = b.scan([schema[0][0], schema[-1][0]])
                    done_it = b.column(schema[0][0], start=0, stop=min(2, actual_rows))
                    self.assertEqual(len(list(done_it)), min(2, actual_rows))
                    for _ in range(min(step_col, actual_rows)):
                        next(col_it)
                    for _ in range(min(step_scan, actual_rows)):
                        next(scan_it)
                self.assertTrue(b.closed)
                if use_mmap:
                    self.assertTrue(raw_data.closed)
                self.assertEqual(b.rows, actual_rows)
                self.assertEqual(len(b), actual_rows)
                # Neither col_it nor scan_it observed StopIteration before close, so both must raise ValueError.
                with self.assertRaises(ValueError):
                    next(col_it)
                with self.assertRaises(ValueError):
                    next(scan_it)
                with self.assertRaises(StopIteration):
                    next(done_it)

        self._run_both_backends(check_lifecycle)

    def test_native_refcount_stability(self):
        if self.native is None:
            return
        saved = codec._native_state
        schema = (("id", "q", "index"), ("score", "d", "ratio"))
        fallback_obj = CustomIterable((99, -0.0))
        rows_list = [(1, 0.5), fallback_obj, (3, 5e-324)]
        try:
            codec._native_state = self.native
            # Warmup once so internal caches/constants settle.
            d, r = pack_rows(schema, rows_list)
            with read_buffer(d, r, expected_schema=schema) as b:
                list(b.column("id"))
                list(b.scan())
            gc.collect()

            rc_schema_before = sys.getrefcount(schema)
            rc_fallback_before = sys.getrefcount(fallback_obj)
            rc_rows_before = sys.getrefcount(rows_list)

            for _ in range(400):
                d, r = pack_rows(schema, rows_list)
                with read_buffer(d, r, expected_schema=schema) as b:
                    it1 = b.column("score")
                    next(it1)
                    it2 = b.scan(["id", "score"])
                    next(it2)
                    del it1, it2
                del d, r

            gc.collect()
            self.assertEqual(sys.getrefcount(schema), rc_schema_before)
            self.assertEqual(sys.getrefcount(fallback_obj), rc_fallback_before)
            self.assertEqual(sys.getrefcount(rows_list), rc_rows_before)
        finally:
            codec._native_state = saved


if __name__ == "__main__":
    _ensure_native(_CLI_ARGS.require_native)
    print(f"Hypothesis profile: max_examples={_MAX_EXAMPLES}, native_loaded={_NATIVE_MOD is not None}")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(PropertyTests)
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if res.wasSuccessful() and not res.skipped else 1)
