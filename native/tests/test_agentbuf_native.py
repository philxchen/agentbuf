"""Opt-in integration and safety checks for the standalone agentbuf-native C++23 package."""

import hashlib
import os
import platform
import random
import struct
import subprocess
import sys
import sysconfig
import tempfile
import types
import unittest
from email.parser import BytesParser
from itertools import count
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
NATIVE_DIR = ROOT / "native"
CPP = NATIVE_DIR / "src/agentbuf_native/_native.cpp"
FLUSH_CPP = Path(__file__).with_name("flush_mode.cpp")

sys.path.insert(0, str(NATIVE_DIR))
import backend
from agentbuf_native import _native

from agentbuf import (
    LimitError,
    ValueDomainError,
    codec,
    pack_rows,
    preload,
    publish,
    read_buffer,
)

FLUSH_SCRIPT = """
import ctypes
import sys

if not ctypes.CDLL(sys.argv[1]).enable_flush(int(sys.argv[2])):
    sys.exit('failed to set the floating-point mode')
try:
    import agentbuf_native._native
except ImportError as exc:
    if str(exc) != 'subnormals disabled':
        raise
else:
    sys.exit('import accepted flush mode')
"""


class NativePackageTests(unittest.TestCase):
    def test_rejects_unsafe_compiler_flags(self):
        compiler, flags = backend.compiler_command()
        for flag in ("-ffast-math", "-ffinite-math-only"):
            result = subprocess.run(
                [
                    compiler,
                    *flags,
                    flag,
                    "-fsyntax-only",
                    "-I" + sysconfig.get_path("include"),
                    str(CPP),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0, flag)
            self.assertIn("AgentBuf requires strict floating point", result.stderr)

    def test_rejects_flush_on_import(self):
        compiler, flags = backend.compiler_command()
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp) / "flush.so"
            subprocess.run(
                [
                    compiler,
                    *flags,
                    "-shared",
                    "-fPIC",
                    str(FLUSH_CPP),
                    "-o",
                    str(lib),
                ],
                check=True,
            )
            modes = ("0", "1") if platform.machine() == "x86_64" else ("0",)
            for mode in modes:
                with self.subTest(mode=mode):
                    subprocess.run(
                        [sys.executable, "-IB", "-c", FLUSH_SCRIPT, str(lib), mode], check=True
                    )

    def test_direct_numeric_coverage(self):
        rng = random.Random(0xC23)
        for _ in range(50_000):
            raw = rng.randbytes(8)
            bits = int.from_bytes(raw, "little")
            expected = None if ((bits >> 52) & 2047) == 2047 else raw
            self.assertEqual(_native.pack_record(b"d", struct.unpack("<d", raw)), expected)
        for power in range(1025):
            for value in (1 << power, (1 << power) + 1, 1 - (1 << power)):
                try:
                    converted = float(value)
                except OverflowError:
                    expected = None
                else:
                    expected = struct.pack("<d", converted) if int(converted) == value else None
                self.assertEqual(_native.pack_record(b"d", [value]), expected)
        for code, width in zip(b"bhiq", (1, 2, 4, 8)):
            bound = 1 << (8 * width - 1)
            for value in (-bound - 1, -bound, -1, 0, bound - 1, bound, True, None):
                expected = (
                    value.to_bytes(width, "little", signed=True)
                    if type(value) is int and -bound <= value < bound
                    else None
                )
                self.assertEqual(_native.pack_record(bytes([code]), (value,)), expected)

    def test_ieee_edges_and_width_guards(self):
        for sign in (0, 1 << 63):
            for bits in (
                0,
                1,
                (1 << 52) - 1,
                1 << 52,
                0x7FEFFFFFFFFFFFFF,
                0x7FF0000000000000,
                0x7FF0000000000001,
                0x7FF8000000000001,
            ):
                raw = (sign | bits).to_bytes(8, "little")
                expected = raw if bits < 0x7FF0000000000000 else None
                self.assertEqual(_native.pack_record(b"d", struct.unpack("<d", raw)), expected)

        record = bytes.fromhex("0000000000000080") * 256
        self.assertEqual(_native.pack_record(b"d" * 256, [-0.0] * 256), record)
        for codes, row in (
            (b"d" * 257, [-0.0] * 257),
            (b"", ()),
            (b"b", (1, 2)),
            (b"x", (1,)),
            (b"i", iter([1])),
            (b"q", (True,)),
            (b"d", (type("Real", (float,), {})(1.0),)),
            (b"d", (type("Integer", (int,), {})(1),)),
            (bytearray(b"d"), (1,)),
        ):
            self.assertIsNone(_native.pack_record(codes, row))

    def test_pack_batch_contracts_and_fallback_values(self):
        with self.assertRaises(ValueError):
            _native.pack_batch(b"qi", 8, iter([]), 10, b"")
        with self.assertRaises(ValueError):
            _native.pack_batch(b"b", 1, iter([]), -1, b"")
        with self.assertRaises(TypeError):
            _native.pack_batch(b"b", 1, [(1,)], 1, b"")
        self.assertEqual(_native.pack_batch(b"b", 1, iter([(1,)]), 0, b"HDR"), (b"HDR", 0))

        # Returning None / Ellipsis / False as a row must not be confused with EOF.
        for sentinel in (None, ..., False, (1, 2)):
            res = _native.pack_batch(b"b", 1, iter([(7,), sentinel, (8,)]), 5, b"P")
            self.assertEqual(res[0], b"P\x07")
            self.assertEqual(res[1], 1)
            self.assertIs(res[2], sentinel)

    def test_three_tier_live_subprocess_behavior(self):
        # 1) Small batch in fresh subprocess must NOT import agentbuf_native._native.
        # 2) Large batch (> NATIVE_THRESHOLD rows) MUST lazy-load agentbuf_native._native.
        # 3) preload() MUST load it eagerly and speed up subsequent small batches.
        probe_small = """
import sys, agentbuf
from agentbuf.codec import NATIVE_THRESHOLD
assert "agentbuf_native._native" not in sys.modules
data, ref = agentbuf.pack_rows((("x", "b", "u"),), [(i % 100,) for i in range(100)])
assert len(data) == 140 and ref.rows == 100
assert "agentbuf_native._native" not in sys.modules
data2, ref2 = agentbuf.pack_rows((("x", "b", "u"),), ((i % 100,) for i in range(NATIVE_THRESHOLD)))
assert ref2.rows == NATIVE_THRESHOLD
assert "agentbuf_native._native" not in sys.modules
"""
        probe_large = """
import sys, tempfile, agentbuf
from agentbuf.codec import NATIVE_THRESHOLD
data, ref = agentbuf.pack_rows((("x", "b", "u"),), ((i % 100,) for i in range(NATIVE_THRESHOLD + 1)))
assert ref.rows == NATIVE_THRESHOLD + 1
assert "agentbuf_native._native" in sys.modules
with tempfile.TemporaryDirectory() as root:
    fref = agentbuf.publish(root, "t.bin", (("x", "b", "u"),), ((i % 100,) for i in range(5000)))
    assert fref.rows == 5000
"""
        probe_preload = """
import sys, agentbuf
assert "agentbuf_native._native" not in sys.modules
assert agentbuf.preload(required=True) is True
assert "agentbuf_native._native" in sys.modules
schema = (("a", "q", "u"), ("f", "d", "u"))
data, ref = agentbuf.pack_rows(schema, [(2**53 + 2, -5e-324), iter((1, -0.0))])
with agentbuf.read_buffer(data, ref, expected_schema=schema) as b:
    assert b.to_list() == [(2**53 + 2, -5e-324), (1, -0.0)]
"""
        for code in (probe_small, probe_large, probe_preload):
            subprocess.run([sys.executable, "-IB", "-c", code], check=True)

    def test_preloaded_error_precedence_and_budget(self):
        self.assertTrue(preload(required=True))
        schema = (("i", "b", "u"), ("d", "d", "u"))
        with tempfile.TemporaryDirectory() as root:
            for row, code in (
                ((True,), "row_width_mismatch"),
                ((128, 2**1024), "invalid_integer"),
                ((1, 2**53 + 1), "invalid_double"),
                ((1, 2**1024), "invalid_double"),
            ):
                with self.subTest(code=code):
                    with self.assertRaises(ValueDomainError) as exc:
                        publish(root, "table", schema, [(1, -0.0), iter(row)])
                    self.assertEqual(exc.exception.code, code)
                    self.assertEqual(list(Path(root).iterdir()), [])

        cells = count()
        with self.assertRaises(LimitError):
            pack_rows((("x", "b", "u"),), [(1,), cells], max_bytes=41)
        self.assertEqual(next(cells), 0)

        # Mixed large batch with exact ints & subnormals matches pure Python digest.
        mixed = (("a", "q", "s"), ("b", "i", "ms"), ("c", "d", "r"))
        scores = (-0.0, 5e-324, 0.5, 2**100)
        rows = [(i, i % 100, scores[i % 4]) for i in range(6000)]
        data_nat, ref_nat = pack_rows(mixed, rows)
        with read_buffer(data_nat, ref_nat, expected_schema=mixed) as batch:
            self.assertEqual(batch.to_list(), rows)

        saved = codec._native_state
        try:
            codec._native_state = False
            data_py, ref_py = pack_rows(mixed, rows)
        finally:
            codec._native_state = saved
        self.assertEqual(data_nat, data_py)
        self.assertEqual(ref_nat.sha256, ref_py.sha256)
        self.assertEqual(hashlib.sha256(data_nat).hexdigest(), ref_nat.sha256)

    def test_compiler_command_gcc_and_clang(self):
        with (
            patch.dict(os.environ, {"CXX": "g++"}, clear=False),
            patch.object(
                backend.subprocess,
                "run",
                return_value=types.SimpleNamespace(
                    stdout="g++ (Ubuntu 13.3.0-6ubuntu2~24.04) 13.3.0\n", stderr=""
                ),
            ),
        ):
            compiler, flags = backend.compiler_command()
        self.assertEqual(compiler, "g++")
        self.assertNotIn("-fdenormal-fp-math=ieee", flags)
        self.assertIn("-fno-fast-math", flags)

        with (
            patch.dict(os.environ, {"CXX": "clang++"}, clear=False),
            patch.object(
                backend.subprocess,
                "run",
                return_value=types.SimpleNamespace(
                    stdout="Apple clang version 17.0.0\n", stderr=""
                ),
            ),
        ):
            compiler, flags = backend.compiler_command()
        self.assertEqual(compiler, "clang++")
        self.assertIn("-fdenormal-fp-math=ieee", flags)

    def test_dist_info_includes_apache_license(self):
        with tempfile.TemporaryDirectory() as tmp:
            dist_info = backend.prepare_metadata_for_build_wheel(tmp)
            info_dir = Path(tmp) / dist_info
            meta = BytesParser().parsebytes((info_dir / "METADATA").read_bytes())
            self.assertEqual(meta["Metadata-Version"], "2.4")
            self.assertEqual(meta["Name"], "agentbuf-native")
            self.assertEqual(meta["License-Expression"], "Apache-2.0")
            self.assertEqual(meta.get_all("License-File"), ["LICENSE"])
            self.assertEqual(meta["Description-Content-Type"], "text/markdown")
            self.assertIn("agentbuf-native", meta.get_payload())
            self.assertEqual(
                (info_dir / "licenses/LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes()
            )

    def test_sdist_build_and_isolated_wheel_roundtrip(self):
        import tarfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            sdist_dir = Path(tmp) / "sdist"
            sdist_name = backend.build_sdist(str(sdist_dir))
            self.assertTrue(sdist_name.startswith("agentbuf_native-"))
            self.assertTrue(sdist_name.endswith(".tar.gz"))
            unpack_root = Path(tmp) / "isolated"
            unpack_root.mkdir()
            with tarfile.open(sdist_dir / sdist_name, "r:gz") as tf:
                tf.extractall(unpack_root, filter="data")
            (extracted,) = unpack_root.iterdir()
            self.assertTrue((extracted / "LICENSE").is_file())
            self.assertTrue((extracted / "PKG-INFO").is_file())
            self.assertTrue((extracted / "README.md").is_file())
            wheel_out = Path(tmp) / "wheels"
            subprocess.run(
                [
                    sys.executable,
                    "-IB",
                    "-c",
                    "import sys; sys.path.insert(0, sys.argv[1]); import backend; backend.build_wheel(sys.argv[2])",
                    str(extracted),
                    str(wheel_out),
                ],
                cwd=extracted,
                check=True,
            )
            (whl,) = wheel_out.glob("agentbuf_native-*.whl")
            with zipfile.ZipFile(whl) as zf:
                names = set(zf.namelist())
                self.assertIn("agentbuf_native/__init__.py", names)
                self.assertIn("agentbuf_native/py.typed", names)
                self.assertIn("agentbuf_native/_native.pyi", names)
                self.assertTrue(any(n.endswith("licenses/LICENSE") for n in names))
                meta_entry = next(n for n in names if n.endswith(".dist-info/METADATA"))
                meta = BytesParser().parsebytes(zf.read(meta_entry))
                self.assertEqual(meta["Description-Content-Type"], "text/markdown")
                self.assertIn("agentbuf-native", meta.get_payload())

    def test_pack_seq_finite_doubles_and_native_iterators(self):
        self.assertTrue(preload(required=True))
        schema = (("a", "b", "u"), ("b", "i", "ms"), ("c", "d", "r"), ("d", "q", "n"))
        rows = [(i % 100 - 50, i, (-0.0, 5e-324, 0.5, 2**100)[i % 4], i - 5000) for i in range(9000)]
        # Fallback inside sequence
        mixed_rows = [*rows[:5], iter((1, 2, 0.25, 9)), *rows[6:]]
        data_seq, ref_seq = pack_rows(schema, mixed_rows)
        with read_buffer(data_seq, ref_seq, expected_schema=schema) as b:
            self.assertEqual(len(b), 9000)
            self.assertEqual(sum(b.column("b")), sum(r[1] for r in rows[:5]) + 2 + sum(r[1] for r in rows[6:]))
            self.assertEqual(list(b.scan(["a", "c"], start=4, stop=7)), [( -46, -0.0), (1, 0.25), (-44, 0.5)])
            # Empty slice and post-exhaustion vs pre-exhaustion close behavior
            empty_col = b.column("b", start=10, stop=2)
            self.assertEqual(list(empty_col), [])
            done_scan = b.scan(["b"], start=0, stop=2)
            self.assertEqual(list(done_scan), [(0,), (1,)])
            pending_col = b.column("b", start=5, stop=5)
            mid_col = b.column("b")
            mid_scan = b.scan(["a", "d"])
            self.assertEqual(next(mid_col), 0)
            self.assertEqual(next(mid_scan), (-50, -5000))
        with self.assertRaises(StopIteration):
            next(done_scan)
        for it in (pending_col, mid_col, mid_scan):
            with self.assertRaises(ValueError):
                next(it)

        # Direct all_finite_doubles edges (multiple d columns and nonfinite NaN/Inf)
        d_schema = (("x", "d", "u"), ("y", "b", "u"), ("z", "d", "u"))
        good, good_ref = pack_rows(d_schema, [(-0.0, 1, 5e-324)] * 50)
        self.assertTrue(_native.all_finite_doubles(good[40:], 17, b"\x00\x00\x09\x00"))
        for bad_bits in (0x7FF0000000000000, 0x7FF8000000000001, 0xFFF0000000000000):
            bad_payload = bytearray(good)
            bad_payload[-8:] = bad_bits.to_bytes(8, "little")
            self.assertFalse(_native.all_finite_doubles(bytes(bad_payload)[40:], 17, b"\x00\x00\x09\x00"))
            bad_ref = good_ref.__class__(
                1, None, d_schema, 50, hashlib.sha256(bad_payload).hexdigest()
            )
            with self.assertRaises(ValueDomainError) as exc:
                read_buffer(bytes(bad_payload), bad_ref, expected_schema=d_schema)
            self.assertEqual(exc.exception.code, "nonfinite_double")

    def test_iterator_and_kernel_boundary_regressions(self):
        # Strided ColumnIter reaching exact end of buffer at non-zero col_offset
        # across kColumnChunkRows (4096) and 4097 rows.
        schema = (("a", "b", "u"), ("b", "q", "u"))
        for nrows in (1, 4096, 4097):
            rows = [(i % 120, i * 17 - 1000) for i in range(nrows)]
            data, ref = pack_rows(schema, rows)
            with read_buffer(data, ref, expected_schema=schema) as b:
                self.assertEqual(list(b.column("b")), [r[1] for r in rows])

        # Truncated bytearray mid-iteration raises ValueError cleanly for ColumnIter & ScanIter.
        buf = bytearray(b"\x01" + (42).to_bytes(8, "little", signed=True)) * 4100
        open_flag = [True]
        col_it = _native.iter_column(buf, open_flag, 1, ord("q"), 9, 0, 4100)
        self.assertEqual(next(col_it), 42)
        del buf[9 * 4096 :]
        for _ in range(4095):
            self.assertEqual(next(col_it), 42)
        with self.assertRaisesRegex(ValueError, "truncated"):
            next(col_it)

        scan_buf = bytearray(b"\x02" + (7).to_bytes(4, "little", signed=True)) * 100
        scan_it = _native.iter_scan(scan_buf, [True], b"\x01\x00", b"i", 5, 0, 100)
        del scan_buf[20:]
        with self.assertRaisesRegex(ValueError, "truncated"):
            next(scan_it)

        # Oversized stride (> 2048) is rejected fail-closed without attempting large allocation.
        for bad_stride in (2049, sys.maxsize):
            with self.assertRaises(ValueError):
                _native.iter_scan(b"", [True], b"\x00\x00", b"b", bad_stride, 0, 1)
            with self.assertRaises(ValueError):
                _native.iter_column(b"", [True], 0, ord("b"), bad_stride, 0, 1)
            with self.assertRaises(ValueError):
                _native.all_finite_doubles(b"", bad_stride, b"\x00\x00")
        self.assertEqual(
            list(_native.iter_scan(b"", [True], b"\x00\x00", b"b", 2048, 0, 0)), []
        )

        # all_finite_doubles edge cases: empty, stride < 8, bad offsets, unaligned, non-contiguous, 256 doubles.
        self.assertTrue(_native.all_finite_doubles(b"", 8, b"\x00\x00"))
        with self.assertRaisesRegex(ValueError, "invalid stride"):
            _native.all_finite_doubles(b"\x00" * 4, 4, b"\x00\x00")
        with self.assertRaisesRegex(ValueError, "invalid double_offsets"):
            _native.all_finite_doubles(b"\x00" * 8, 8, b"\x02\x00")
        with self.assertRaises(ValueError):
            _native.all_finite_doubles(b"\x00" * 9, 8, b"\x00\x00")
        with self.assertRaises(BufferError):
            _native.all_finite_doubles(memoryview(b"\x00" * 16)[::2], 8, b"\x00\x00")
        offs256 = b"".join((8 * i).to_bytes(2, "little") for i in range(256))
        self.assertTrue(_native.all_finite_doubles(b"\x00" * 2048, 2048, offs256))
        bad_row = bytearray(b"\x00" * 2048)
        bad_row[-8:] = (0x7FF8000000000000).to_bytes(8, "little")
        self.assertFalse(_native.all_finite_doubles(bytes(bad_row), 2048, offs256))


if __name__ == "__main__":
    unittest.main(verbosity=2)
