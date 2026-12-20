import math
import struct
import sys
import unittest
from decimal import Decimal
from fractions import Fraction
from itertools import count, repeat
from unittest.mock import patch

from vectors import (
    BYTE,
    BYTE_HEADER,
    DATA,
    DOUBLE,
    EMPTY_SHA,
    HEADER,
    ROWS,
    SCHEMA,
    SHA,
    SMALL,
    SMALL_SHA,
    FloatSubclass,
    IntSubclass,
)

from agentbuf import (
    LimitError,
    Reference,
    StructureError,
    ValueDomainError,
    pack_rows,
    read_buffer,
)


class CodecTests(unittest.TestCase):
    def test_fixed_vectors(self):
        for schema, rows, data, size, digest in (
            (SCHEMA, ROWS, DATA, 110, SHA),
            (SMALL, [], HEADER, 43, EMPTY_SHA),
            (
                SMALL,
                [(-128, -32768), (127, 32767)],
                HEADER + bytes.fromhex("8000807fff7f"),
                49,
                SMALL_SHA,
            ),
        ):
            with self.subTest(size=size):
                ref = Reference(
                    ref_version=1,
                    format="ISRROW01",
                    path=None,
                    schema=schema,
                    rows=len(rows),
                    nbytes=size,
                    sha256=digest,
                )
                self.assertEqual(pack_rows(schema, iter(rows)), (data, ref))
                with read_buffer(data, ref, expected_schema=schema) as batch:
                    self.assertEqual(list(batch), rows)
                    if schema == SCHEMA:
                        self.assertEqual(math.copysign(1, batch[0][-1]), -1)

    def test_signed_boundaries(self):
        for code, bits in zip("bhiq", (8, 16, 32, 64)):
            schema = [("x", code, "n")]
            bound = 1 << (bits - 1)
            rows = [(-bound,), (bound - 1,)]
            data, ref = pack_rows(schema, rows)
            self.assertEqual(
                data[-bits // 4 :],
                b"\0" * (bits // 8 - 1) + b"\x80" + b"\xff" * (bits // 8 - 1) + b"\x7f",
            )
            self.assertEqual(list(read_buffer(data, ref, expected_schema=schema)), rows)
            for value in (-bound - 1, bound, True, 1.0, None, IntSubclass(1), 10**5000):
                with self.subTest(code=code, kind=type(value)), self.assertRaises(ValueDomainError):
                    pack_rows(schema, [(value,)])

    def test_bool_in_mixed_table(self):
        with self.assertRaises(ValueDomainError):
            pack_rows(SCHEMA, [(True, 0, 0.0)])

    def test_integer_row_bytes_and_input_shapes(self):
        schema = [(code, code, "u") for code in "bhiq"]
        values = (-128, 32767, -(2**31), 2**63 - 1)
        record = bytes.fromhex("80 ff7f 00000080 ffffffffffffff7f")
        data, ref = pack_rows(schema, (values, list(values), iter(values)))
        self.assertEqual(data[-3 * len(record) :], record * 3)
        with read_buffer(data, ref, expected_schema=schema) as batch:
            self.assertEqual(list(batch), [values] * 3)

    def test_integer_errors_in_every_column(self):
        class Indexable:
            def __index__(self):
                raise AssertionError("must reject before integer coercion")

        schema = [(code, code, "u") for code in "bhiq"]
        for i, bits in enumerate((8, 16, 32, 64)):
            bound = 1 << (bits - 1)
            for bad in (True, IntSubclass(1), Indexable(), -bound - 1, bound, -(1 << 50000)):
                row = [0] * 4
                row[i] = bad
                with self.subTest(bits=bits, kind=type(bad)):
                    with self.assertRaises(ValueDomainError) as error:
                        pack_rows(schema, [(0, 0, 0, 0), row])
                    self.assertEqual(error.exception.code, "invalid_integer")

    def test_mixed_row_preserves_first_error(self):
        for row, code in (
            ((2**63, 0, float("inf")), "invalid_integer"),
            ((0, 2**31, 2**1024), "invalid_integer"),
            ((0, 0, 2**1024), "inexact_double"),
            ((True, 0), "row_width_mismatch"),
        ):
            with self.assertRaises(ValueDomainError) as error:
                pack_rows(SCHEMA, [row])
            self.assertEqual(error.exception.code, code)

    def test_mixed_width_bounds_and_error_order(self):
        for code, bits in zip("bhiq", (8, 16, 32, 64)):
            schema = (("a", "d", "u"), ("b", code, "u"), ("c", "d", "u"))
            limit = 1 << (bits - 1)
            rows = [(5e-324, -limit, -0.0), (2**100, limit - 1, 0.125)]
            data, ref = pack_rows(schema, rows)
            with read_buffer(data, ref, expected_schema=schema) as batch:
                self.assertEqual(batch.to_list(), rows)
            for invalid in (-limit - 1, limit, False, IntSubclass(0)):
                with self.assertRaisesRegex(ValueDomainError, "invalid_integer"):
                    pack_rows(schema, [(0.5, invalid, math.inf)])
                with self.assertRaisesRegex(ValueDomainError, "invalid_double"):
                    pack_rows(schema, [(2**53 + 1, invalid, 0.5)])

    def test_producer_errors_are_not_packing_errors(self):
        def broken(exc):
            yield 1
            raise exc

        for exc in (struct.error("producer"), OverflowError("producer")):
            with self.assertRaises(type(exc)) as error:
                pack_rows(BYTE, [broken(exc)])
            self.assertIs(error.exception, exc)

    def test_binary64(self):
        values = [
            5e-324,
            -5e-324,
            sys.float_info.max,
            -sys.float_info.max,
            2**53 + 2,
            -(2**100),
            2**100,
            int(sys.float_info.max),
            -0.0,
        ]
        data, ref = pack_rows(DOUBLE, ((x,) for x in values))
        self.assertEqual(data[27:35], bytes.fromhex("0100000000000000"))
        self.assertEqual(data[-8:], bytes.fromhex("0000000000000080"))
        result = list(read_buffer(data, ref, expected_schema=DOUBLE).column("x"))
        self.assertEqual(result, values)
        self.assertTrue(all(type(v) is float for v in result))
        for value in (
            True,
            None,
            math.inf,
            -math.inf,
            math.nan,
            2**53 + 1,
            -(2**53 + 1),
            2**1024,
            -(2**1024),
            Decimal(1),
            Fraction(1),
            FloatSubclass(1),
            IntSubclass(1),
            "1",
        ):
            with self.subTest(kind=type(value)), self.assertRaises(ValueDomainError):
                pack_rows(DOUBLE, [(value,)])

    def test_schema_limits(self):
        with self.assertRaises(StructureError):
            pack_rows([], [])
        many = [(f"x{i}", "b", "u") for i in range(257)]
        data, ref = pack_rows(many[:256], [range(-128, 128)])
        self.assertEqual(data[-256:], bytes(range(128, 256)) + bytes(range(128)))
        self.assertEqual(
            read_buffer(data, ref, expected_schema=many[:256])[0], tuple(range(-128, 128))
        )
        with self.assertRaises(LimitError):
            pack_rows(many, [])
        unit = "µ" * 32761  # 14 bytes of JSON syntax and field text
        data, _ = pack_rows([("x", "b", unit)], [])
        self.assertEqual(data[8:12], b"\0\0\1\0")
        self.assertEqual(len(data), 65548)
        with self.assertRaises(LimitError):
            pack_rows([("x", "b", unit + "a")], [])

    def test_schema_types(self):
        for bad in (
            "abi",
            b"abi",
            bytearray(b"abi"),
            memoryview(b"abi"),
            {"a", "b", "i"},
            {"a": 0, "b": 1, "i": 2},
            iter("abi"),
            None,
        ):
            for schema in (bad, [bad]):
                with self.subTest(kind=type(bad)), self.assertRaises(StructureError):
                    pack_rows(schema, [])
        for col in (
            (),
            ("x", "i"),
            ("x", "i", "u", 0),
            ("", "i", "u"),
            ("0x", "i", "u"),
            ("x\x00", "i", "u"),
            ("\ud800", "i", "u"),
            (1, "i", "u"),
            ("x", [], "u"),
            ("x", "I", "u"),
            ("x", "bh", "u"),
            ("x", "", "u"),
            ("x", "b", None),
            ("x", "b", " \u3000"),
            ("x", "b", "u\t"),
            ("x", "b", "\udfff"),
            ("x", "b", "u\x7f"),
        ):
            with self.subTest(col=col), self.assertRaises(StructureError):
                pack_rows([col], [])
        with self.assertRaises(StructureError):
            pack_rows(BYTE + DOUBLE, [])

    def test_schema_limits_apply_to_yielded_fields(self):
        class Fields(list):
            def __len__(self):
                return 1

        class Triple(tuple):
            def __len__(self):
                return 3

        class Endless(list):
            def __iter__(self):
                for i in range(257):
                    yield (f"x{i}", "b", "u")
                raise AssertionError("read past the first excess field")

        with self.assertRaisesRegex(StructureError, "invalid_schema"):
            pack_rows(Fields(), [])
        with self.assertRaisesRegex(StructureError, "invalid_field"):
            pack_rows([Triple(("x", "b"))], [])
        with self.assertRaisesRegex(LimitError, "too_many_columns"):
            pack_rows(Endless(BYTE), [])
        self.assertEqual(pack_rows(Fields([Triple(BYTE[0])]), [(-1,)])[0], BYTE_HEADER + b"\xff")

    def test_unicode_kept_verbatim(self):
        schema = [["class", "b", " µ "], ["é", "i", "秒"], ["e\u0301", "b", "μ"]]
        data, ref = pack_rows(schema, [(1, 2, 3)])
        self.assertIn(" µ ".encode(), data)
        self.assertEqual(read_buffer(data, ref, expected_schema=schema)[0], (1, 2, 3))
        schema[0][-1] = "µ"
        with self.assertRaises(StructureError) as error:
            read_buffer(data, ref, expected_schema=schema)
        self.assertEqual(error.exception.code, "schema_mismatch")

    def test_no_container_splitting(self):
        for bad in (
            "a",
            b"a",
            bytearray(b"a"),
            memoryview(b"a"),
            {1: 2},
            {1},
            frozenset({1}),
            42,
            None,
        ):
            with self.subTest(kind=type(bad)):
                with self.assertRaises(TypeError):
                    pack_rows(BYTE, bad)
                with self.assertRaises(ValueDomainError):
                    pack_rows(BYTE, [bad])
        with self.assertRaises(ValueDomainError):
            pack_rows(BYTE, [()])
        cells = count()
        with self.assertRaises(ValueDomainError):
            pack_rows(BYTE, [cells])
        self.assertEqual(next(cells), 2)
        self.assertEqual(pack_rows(BYTE, (iter([i]) for i in range(3)))[0], BYTE_HEADER + b"\0\1\2")

    def test_budget_order_and_bounded_iteration(self):
        class Untouchable:
            def __iter__(self):
                raise AssertionError("read before checking header")

        with self.assertRaises(LimitError):
            pack_rows(BYTE, Untouchable(), max_bytes=26)
        self.assertEqual(pack_rows(BYTE, [], max_bytes=27)[0], BYTE_HEADER)
        self.assertEqual(pack_rows(BYTE, [[1], [2]], max_bytes=29)[0], BYTE_HEADER + b"\1\2")
        for n in (0, 1, 7):
            positions = count()
            rows = ((v,) if v < n else None for v in positions)
            with self.assertRaises(LimitError):
                pack_rows(BYTE, rows, max_bytes=27 + n)
            self.assertEqual(next(positions), n + 1)
        with self.assertRaises(LimitError):
            pack_rows(SCHEMA, repeat(ROWS[0]), max_bytes=109)

    def test_in_memory_only(self):
        with (
            patch("builtins.open", side_effect=AssertionError),
            patch("os.open", side_effect=AssertionError),
        ):
            data, ref = pack_rows(SCHEMA, ROWS)
            self.assertEqual(list(read_buffer(data, ref, expected_schema=SCHEMA)), ROWS)
            with self.assertRaises(LimitError):
                pack_rows(BYTE, repeat([0]), max_bytes=99)

    def test_iterator_exceptions_preserved(self):
        def broken():
            yield (1,)
            raise RuntimeError("producer")

        with self.assertRaisesRegex(RuntimeError, "producer"):
            pack_rows(BYTE, broken())
