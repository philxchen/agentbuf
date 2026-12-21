"""Tests for stateless validation, canonical JSON round-trips, and three-tier dispatch."""

import hashlib
import json
import math
import struct
import tempfile
import types
import unittest
from itertools import count
from unittest.mock import patch

from vectors import BYTE, BYTE_HEADER, DATA, ROWS, SCHEMA, SHA, SMALL

import agentbuf
from agentbuf import (
    LimitError,
    Reference,
    StructureError,
    ValueDomainError,
    codec,
    dump_ref,
    open_verified,
    pack_rows,
    parse_ref,
    preload,
    publish,
    read_buffer,
)


class FakeNative:
    """Minimal pure-Python stand-in to test three-tier dispatch without compiling C++."""

    def __init__(self):
        self.batch_calls = []
        self.seq_calls = []
        self.record_calls = []
        self.finite_calls = []
        self.column_calls = []
        self.scan_calls = []

    def pack_record(self, codes, row):
        self.record_calls.append((codes, type(row)))

    def pack_batch(self, codes, stride, it, max_rows, prefix):
        self.batch_calls.append((codes, stride, max_rows, len(prefix)))
        if max_rows == 0:
            return prefix, 0
        row = next(it, None)
        if row is None:
            return prefix, 0
        return prefix, 0, row

    def pack_seq(self, codes, stride, seq, start_idx, max_rows, prefix):
        self.seq_calls.append((codes, stride, start_idx, max_rows, len(prefix)))
        if max_rows == 0 or start_idx >= len(seq):
            return prefix, 0
        return prefix, 0, seq[start_idx]

    def all_finite_doubles(self, chunk, stride, double_offsets):
        self.finite_calls.append((len(chunk), stride, double_offsets))
        offs = [
            int.from_bytes(double_offsets[i : i + 2], "little")
            for i in range(0, len(double_offsets), 2)
        ]
        unpack_from = struct.unpack_from
        for pos in range(0, len(chunk), stride):
            for off in offs:
                if not math.isfinite(unpack_from("<d", chunk, pos + off)[0]):
                    return False
        return True

    def iter_column(self, data, open_flag, col_offset, code_ord, stride, start_byte, count):
        self.column_calls.append((col_offset, code_ord, stride, start_byte, count))
        fmt = "<" + chr(code_ord)
        unpack_from = struct.unpack_from

        def _gen():
            if not open_flag[0]:
                raise ValueError("batch is closed")
            for i in range(count):
                if not open_flag[0]:
                    raise ValueError("batch is closed")
                yield unpack_from(fmt, data, start_byte + i * stride + col_offset)[0]

        return _gen()

    def iter_scan(self, data, open_flag, col_offsets, col_codes, stride, start_byte, count):
        self.scan_calls.append((col_offsets, col_codes, stride, start_byte, count))
        specs = [
            (int.from_bytes(col_offsets[2 * i : 2 * i + 2], "little"), "<" + chr(col_codes[i]))
            for i in range(len(col_codes))
        ]
        unpack_from = struct.unpack_from

        def _gen():
            if not open_flag[0]:
                raise ValueError("batch is closed")
            for i in range(count):
                if not open_flag[0]:
                    raise ValueError("batch is closed")
                base = start_byte + i * stride
                yield tuple(unpack_from(fmt, data, base + off)[0] for off, fmt in specs)

        return _gen()


class PurePathTests(unittest.TestCase):
    def test_tricky_units_roundtrip(self):
        tricky_units = ['a"b', "a\\b", " ms", "ms ", " µ ", "秒", "a/b", "ratio [1]"]
        for unit in tricky_units:
            schema = (("x", "b", unit), ("é", "i", "ms"))
            expected_json = json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
            expected_header = b"AGBUF001" + hashlib.sha256(expected_json).digest()
            data, ref = pack_rows(schema, [(-1, 2)])
            self.assertEqual(data[:40], expected_header)
            wire = dump_ref(ref)
            self.assertEqual(parse_ref(wire), ref)
            with read_buffer(data, wire, expected_schema=schema) as batch:
                self.assertEqual(batch.to_list(), [(-1, 2)])

    def test_sha256_grammar_edge_cases(self):
        base = SHA
        for bad in (
            base[:-1],
            base + "a",
            base.upper(),
            base[:-1] + "g",
            base[:-1] + "\n",
            " " + base[1:],
            "０" * 64,
            True,
            None,
            123,
        ):
            with self.subTest(bad=bad), self.assertRaises(StructureError):
                Reference(1, None, SCHEMA, 2, bad)

    def test_schema_isolation_and_immutability(self):
        mutable = [["a", "b", "ms"], ["b", "i", "s"]]
        data1, ref1 = pack_rows(mutable, [(1, 2)])
        mutable[0][2] = "us"
        _data2, ref2 = pack_rows(mutable, [(1, 2)])
        self.assertNotEqual(ref1.sha256, ref2.sha256)
        self.assertEqual(ref2.schema[0][2], "us")

        mixed_container = (["a", "b", "ms"], ("b", "i", "s"))
        data3, _ = pack_rows(mixed_container, [(1, 2)])
        self.assertEqual(data3, data1)

        class StrChild(str):
            def __hash__(self):
                raise AssertionError("should not hash subclass")

        with self.assertRaises(StructureError):
            pack_rows(((StrChild("a"), "b", "ms"),), [])

    def test_widths_one_to_nine_and_threshold_boundary(self):
        for width in (1, 2, 3, 4, 5, 8, 9):
            schema = tuple((f"c{i}", "b", "u") for i in range(width))
            row = tuple((i - 4) for i in range(width))
            data, ref = pack_rows(schema, [row, list(row), iter(row)])
            with read_buffer(data, ref, expected_schema=schema) as batch:
                self.assertEqual(batch.to_list(), [row] * 3)

        # Exercise exact NATIVE_THRESHOLD and NATIVE_THRESHOLD + 1 without native loaded.
        with patch.object(codec, "_native_state", False):
            for count_rows in (codec.NATIVE_THRESHOLD, codec.NATIVE_THRESHOLD + 1):
                rows = ((i % 120,) for i in range(count_rows))
                data, ref = pack_rows(BYTE, rows)
                self.assertEqual(ref.rows, count_rows)
                self.assertEqual(len(data), len(BYTE_HEADER) + count_rows)
                with read_buffer(data, ref, expected_schema=BYTE) as batch:
                    self.assertEqual(batch[-1], ((count_rows - 1) % 120,))

            # Error at row NATIVE_THRESHOLD (0-based) stops cleanly and preserves exact error.
            bad_rows = (
                (1,) if i < codec.NATIVE_THRESHOLD else (200,)
                for i in range(codec.NATIVE_THRESHOLD + 100)
            )
            with self.assertRaises(ValueDomainError) as exc:
                pack_rows(BYTE, bad_rows)
            self.assertEqual(exc.exception.code, "invalid_integer")

            # Limit check at threshold + 1 stops at exact max_rows + 1.
            positions = count()
            rows = ((v % 120,) for v in positions)
            max_bytes = len(BYTE_HEADER) + codec.NATIVE_THRESHOLD + 1
            with self.assertRaises(LimitError):
                pack_rows(BYTE, rows, max_bytes=max_bytes)
            self.assertEqual(next(positions), codec.NATIVE_THRESHOLD + 2)


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self._saved_state = codec._native_state
        codec._native_state = None

    def tearDown(self):
        codec._native_state = self._saved_state

    def test_preload_unavailable_and_required(self):
        with patch.object(
            codec.importlib, "import_module", side_effect=ImportError("not installed")
        ):
            self.assertFalse(preload())
            with self.assertRaises(ImportError):
                preload(required=True)

        fake = FakeNative()
        with patch.object(codec.importlib, "import_module", return_value=fake) as imp:
            self.assertTrue(preload())
            self.assertTrue(preload())
            imp.assert_called_once_with("agentbuf_native._native")

    def test_small_batches_do_not_load_native(self):
        fake = FakeNative()
        with patch.object(codec.importlib, "import_module", return_value=fake) as imp:
            pack_rows(SCHEMA, ROWS)
            pack_rows(BYTE, ((1,) for _ in range(100)))
            pack_rows(BYTE, ((1,) for _ in range(codec.NATIVE_THRESHOLD)))
            with tempfile.TemporaryDirectory() as root:
                publish(root, "small.bin", SCHEMA, ROWS)
            imp.assert_not_called()

    def test_large_batches_lazy_load_native(self):
        fake = FakeNative()
        with patch.object(codec.importlib, "import_module", return_value=fake) as imp:
            big_list = [(1,)] * (codec.NATIVE_THRESHOLD + 1)
            data, ref = pack_rows(BYTE, big_list)
            self.assertEqual(ref.rows, codec.NATIVE_THRESHOLD + 1)
            imp.assert_called_once_with("agentbuf_native._native")
            self.assertEqual(len(fake.seq_calls), 1)
            self.assertEqual(len(fake.batch_calls), 0)
            with read_buffer(data, ref, expected_schema=BYTE) as batch:
                self.assertEqual(sum(batch.column("x")), codec.NATIVE_THRESHOLD + 1)
                self.assertEqual(len(list(batch.scan())), codec.NATIVE_THRESHOLD + 1)
            self.assertEqual(len(fake.column_calls), 1)
            self.assertEqual(len(fake.scan_calls), 1)

        codec._native_state = None
        fake = FakeNative()
        with patch.object(codec.importlib, "import_module", return_value=fake) as imp:
            _data, ref = pack_rows(BYTE, ((1,) for _ in range(codec.NATIVE_THRESHOLD + 10)))
            self.assertEqual(ref.rows, codec.NATIVE_THRESHOLD + 10)
            imp.assert_called_once_with("agentbuf_native._native")
            self.assertEqual(len(fake.batch_calls), 1)
            self.assertEqual(len(fake.seq_calls), 0)

    def test_publish_large_batch_lazy_loads_native(self):
        fake = FakeNative()
        with (
            patch.object(codec.importlib, "import_module", return_value=fake) as imp,
            tempfile.TemporaryDirectory() as root,
        ):
            ref = publish(root, "big.bin", BYTE, ((1,) for _ in range(codec.NATIVE_THRESHOLD + 5)))
            imp.assert_called_once_with("agentbuf_native._native")
            self.assertEqual(ref.rows, codec.NATIVE_THRESHOLD + 5)
            self.assertEqual(len(fake.batch_calls), 1)
            with open_verified(root, ref, expected_schema=BYTE) as batch:
                self.assertEqual(len(batch), codec.NATIVE_THRESHOLD + 5)
                self.assertEqual(sum(batch.column("x")), codec.NATIVE_THRESHOLD + 5)
            self.assertEqual(len(fake.column_calls), 1)

    def test_preloaded_native_used_for_small_batches(self):
        fake = FakeNative()
        with patch.object(codec.importlib, "import_module", return_value=fake):
            self.assertTrue(preload())
            data, ref = pack_rows(SCHEMA, ROWS)
            self.assertEqual(data, DATA)
            self.assertEqual(ref.sha256, SHA)
            self.assertEqual(len(fake.seq_calls), 1)
            with read_buffer(data, ref, expected_schema=SCHEMA) as batch:
                self.assertEqual(list(batch.column("ms")), [42, 17])
                self.assertEqual(list(batch.scan(["id", "score"])), [(9007199254740993, -0.0), (-2, 0.5)])
            self.assertEqual(len(fake.finite_calls), 1)
            self.assertEqual(len(fake.column_calls), 1)
            self.assertEqual(len(fake.scan_calls), 1)
            with tempfile.TemporaryDirectory() as root:
                fref = publish(root, "tiny.bin", SMALL, [(-128, -32768), (127, 32767)])
                self.assertEqual(fref.rows, 2)
                self.assertEqual(len(fake.seq_calls), 2)

    def test_invalid_native_module_rejected(self):
        for bad in (
            types.SimpleNamespace(pack_record=lambda *a: None),
            types.SimpleNamespace(pack_record=lambda *a: None, pack_batch=lambda *a: None),
        ):
            codec._native_state = None
            with patch.object(codec.importlib, "import_module", return_value=bad):
                self.assertFalse(preload())
                codec._native_state = None
                with self.assertRaises(ImportError):
                    preload(required=True)

    def test_public_exports_include_preload(self):
        self.assertIn("preload", agentbuf.__all__)


if __name__ == "__main__":
    unittest.main()
