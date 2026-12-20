"""Opt-in checks for the disposable normalized M5 build. Run via native.py."""

import platform
import struct
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from itertools import count
from pathlib import Path
from unittest.mock import patch

from reports.m5 import evaluate

from agentbuf import LimitError, ValueDomainError, _probe, pack_rows, publish

FLUSH_CHECK = """
import ctypes
import sys
import agentbuf

if 'agentbuf._probe' in sys.modules:
    sys.exit('probe already loaded')
if not ctypes.CDLL(sys.argv[1]).enable_flush(int(sys.argv[2])):
    sys.exit('failed to set the floating-point mode')
try:
    import agentbuf._probe
except ImportError as exc:
    if str(exc) != 'subnormals disabled':
        raise
else:
    sys.exit('import accepted flush mode')
"""


class NativeChecks(unittest.TestCase):
    def test_rejects_unsafe_compiler_flags(self):
        for flag in ("-ffast-math", "-ffinite-math-only"):
            result = subprocess.run(
                [
                    "clang++",
                    *evaluate.FLAGS,
                    flag,
                    "-fsyntax-only",
                    "-I" + sysconfig.get_path("include"),
                    evaluate.CPP,
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0, flag)
            self.assertIn("AgentBuf requires strict floating point", result.stderr)

    def test_rejects_flush_on_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp) / "flush.so"
            subprocess.run(
                [
                    "clang++",
                    *evaluate.FLAGS,
                    "-shared",
                    "-fPIC",
                    Path(__file__).with_name("flush_mode.cpp"),
                    "-o",
                    lib,
                ],
                check=True,
            )
            for mode in ("0", "1") if platform.machine() == "x86_64" else ("0",):
                with self.subTest(input_flush=mode):
                    subprocess.run(
                        [sys.executable, "-BS", "-c", FLUSH_CHECK, lib, mode], check=True
                    )

    def test_normalized_dispatch_on_both_writers(self):
        # A passing round trip alone could be a silent fallback for every row.
        schema = (("x", "q", "n"), ("f", "d", "u"))
        row = (2**53 + 1, -5e-324)
        record = bytes.fromhex("0100000000002000 0100000000000080")
        calls = []
        kernel = _probe.pack_record

        def observe(codes, cells):
            result = kernel(codes, cells)
            calls.append((codes, type(cells), result))
            return result

        def rows():
            return row, list(row), iter(row)

        with patch.object(_probe, "pack_record", observe), tempfile.TemporaryDirectory() as root:
            data, ref = pack_rows(schema, rows())
            self.assertEqual(data[-48:], record * 3)
            self.assertEqual(publish(root, "table", schema, rows()).sha256, ref.sha256)
            self.assertEqual(Path(root, "table").read_bytes(), data)
        self.assertEqual(calls, [(b"qd", t, record) for t in (tuple, list, tuple)] * 2)

    def test_kernel_width_and_input_types(self):
        record = bytes.fromhex("0000000000000080") * 256
        self.assertEqual(_probe.pack_record(b"d" * 256, [-0.0] * 256), record)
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
            with self.subTest(codes=codes):
                self.assertIsNone(_probe.pack_record(codes, row))

    def test_ieee_edges(self):
        # Cover both signs of zero, min/max subnormal, min normal, max finite,
        # infinity, signaling NaN and quiet NaN independently of random coverage.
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
                self.assertEqual(_probe.pack_record(b"d", struct.unpack("<d", raw)), expected)

    def test_fallback_error_order_and_cleanup(self):
        schema = (("i", "b", "u"), ("d", "d", "u"))
        with tempfile.TemporaryDirectory() as root:
            for row, code in (
                ((True,), "row_width_mismatch"),
                ((128, 2**1024), "invalid_integer"),
                ((1, 2**53 + 1), "invalid_double"),
                ((1, 2**1024), "inexact_double"),
            ):
                with self.subTest(code=code):
                    self.assertIsNone(_probe.pack_record(b"bd", row))
                    with self.assertRaises(ValueDomainError) as exc:
                        publish(root, "table", schema, [(1, -0.0), iter(row)])
                    self.assertEqual(exc.exception.code, code)
                    self.assertEqual(list(Path(root).iterdir()), [])

    def test_no_native_call_past_budget(self):
        schema = (("x", "b", "u"),)
        cells = count()
        with patch.object(_probe, "pack_record", wraps=_probe.pack_record) as spy:
            with self.assertRaises(LimitError):
                pack_rows(schema, [(1,), cells], max_bytes=28)
            spy.assert_called_once_with(b"b", (1,))
            self.assertEqual(next(cells), 0)
            with self.assertRaisesRegex(ValueDomainError, "row_width_mismatch"):
                pack_rows(schema, [cells])
            self.assertEqual(next(cells), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
