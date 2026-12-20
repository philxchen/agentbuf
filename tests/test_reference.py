import hashlib
import json
import struct
import unittest

from vectors import DATA, HEADER, ROWS, SCHEMA, SHA, SMALL, WIRE, IntSubclass

from agentbuf import (
    AgentBufError,
    IntegrityError,
    LimitError,
    PathError,
    PublishCommittedError,
    Reference,
    StructureError,
    ValueDomainError,
    VersionError,
    dump_ref,
    pack_rows,
    parse_ref,
    read_buffer,
)

FIELDS = json.loads(WIRE)


def wire(**changes):
    return json.dumps(FIELDS | changes)


class ReferenceTests(unittest.TestCase):
    def test_wire_forms(self):
        ref = parse_ref(WIRE)
        self.assertIsNone(ref.path)
        self.assertEqual(dump_ref(ref), WIRE)
        self.assertEqual(ref, parse_ref(WIRE.decode()))
        file_ref = parse_ref(wire(path="batches/测试.bin"))
        self.assertEqual(file_ref.path, "batches/测试.bin")
        encoded = dump_ref(file_ref)
        self.assertIn('"path":"batches/测试.bin"'.encode(), encoded)
        self.assertEqual(parse_ref(encoded), file_ref)
        self.assertEqual(len(json.loads(encoded)), 7)
        with self.assertRaises(StructureError):
            read_buffer(DATA, file_ref, expected_schema=SCHEMA)
        for raw in (ref, WIRE, WIRE.decode()):
            self.assertEqual(list(read_buffer(DATA, raw, expected_schema=SCHEMA)), ROWS)

    def test_deep_immutability_and_direct_construction(self):
        fields = json.loads(WIRE)
        ref = Reference(path=None, **fields)
        fields["schema"][0][-1] = "other"
        self.assertEqual(ref.schema, SCHEMA)
        with self.assertRaises(AttributeError):
            ref.rows = 12
        with self.assertRaises(TypeError):
            ref.schema[0][0] = "other"
        with self.assertRaises(StructureError):
            Reference(path=None, **(FIELDS | {"rows": True}))

    def test_json_rejections(self):
        duplicate = WIRE.replace(b'"rows":', b'"r\\u006fws":2,"rows":')
        for bad in (duplicate, b'{"x":{"a":0,"a":1}}'):
            with self.assertRaises(StructureError) as error:
                parse_ref(bad)
            self.assertEqual(error.exception.code, "duplicate_json_key")
        for bad in (
            b"",
            b"\xff",
            b"\xef\xbb\xbf" + WIRE,
            "\ufeff" + WIRE.decode(),
            WIRE.decode().encode("utf-16"),
            WIRE + WIRE,
            "null",
            "[]",
            "42",
            "\ud800",
            "[" * 5000 + "]" * 5000,
            "{}",
            WIRE[:-1],
            wire(path=None),
            wire(path=7),
            wire(extra=0),
            wire(version=1),
            wire(schema=[["a", "i", "\udfff"]]),
        ):
            with self.subTest(prefix=repr(bad)[:32]), self.assertRaises(StructureError):
                parse_ref(bad)
        for constant in (b"NaN", b"Infinity", b"-Infinity"):
            with self.assertRaises(StructureError):
                parse_ref(WIRE.replace(b'"rows":2', b'"rows":' + constant))
        for key in FIELDS:
            with self.assertRaises(StructureError):
                parse_ref(json.dumps({k: v for k, v in FIELDS.items() if k != key}))

    def test_exact_fields(self):
        for key, invalid, code in (
            ("ref_version", [0, 2, True, 1.0, "1"], "unsupported_ref_version"),
            ("format", ["ISRROW02", None, 1.0, True], "unsupported_format"),
        ):
            for value in invalid:
                with self.assertRaises(VersionError) as error:
                    parse_ref(wire(**{key: value}))
                self.assertEqual(error.exception.code, code)
        for key, invalid in (
            ("rows", [True, 2.0, "2", -1, 3]),
            ("nbytes", [110.0, True, 11, 109, 111]),
            ("sha256", [True, None, SHA[:-1], SHA.upper(), SHA + "\n", "０" * 64, "z" * 64]),
            ("schema", [None, [], ["abi"], [["id", "q", "index"]]]),
        ):
            for value in invalid:
                with self.subTest(key=key, value=value), self.assertRaises(StructureError):
                    parse_ref(wire(**{key: value}))

    def test_path_lexical(self):
        for path in (
            "",
            "/abs",
            "a//b",
            "a/",
            ".",
            "../x",
            "x/./y",
            "a/..",
            "x\\y",
            "x\x00",
            "x\n",
            "\x7f",
            "\ud800",
            "é" * 128,
        ):
            with self.subTest(path=path), self.assertRaises(PathError):
                parse_ref(wire(path=path))
        path = "a/" + "测" * 85
        self.assertEqual(parse_ref(wire(path=path)).path, path)

    def test_utf8_budget(self):
        full = WIRE.ljust(131_072)
        self.assertEqual(parse_ref(full), parse_ref(WIRE))
        with self.assertRaises(LimitError):
            parse_ref(full + b" ")
        raw = wire(path="表").replace("\\u8868", "表")
        size = len(raw.encode())
        for msg in (raw, raw.encode()):
            self.assertEqual(parse_ref(msg, max_ref_bytes=size).path, "表")
            with self.assertRaises(LimitError):
                parse_ref(msg, max_ref_bytes=size - 1)
        with self.assertRaises(LimitError):
            parse_ref(b"\xff", max_ref_bytes=0)

    def test_api_types_and_order(self):
        class Derived(bytes):
            pass

        for value in (True, 1.0, None, IntSubclass(1000), -1):
            expected = ValueError if value == -1 else TypeError
            with self.assertRaises(expected):
                parse_ref(WIRE, max_ref_bytes=value)
            with self.assertRaises(expected):
                pack_rows(SCHEMA, ROWS, max_bytes=value)
            with self.assertRaises(expected):
                read_buffer(DATA, b"!", expected_schema=SCHEMA, max_bytes=value)
        for bad in (bytearray(DATA), memoryview(DATA), Derived(DATA), "text"):
            with self.assertRaises(TypeError):
                read_buffer(bad, b"!", expected_schema=SCHEMA)
        with self.assertRaises(TypeError):
            read_buffer(DATA, WIRE)
        with self.assertRaises(TypeError):
            read_buffer(DATA, FIELDS, expected_schema=SCHEMA)
        with self.assertRaises(TypeError):
            parse_ref(FIELDS)
        with self.assertRaises(TypeError):
            dump_ref(FIELDS)
        with self.assertRaises(StructureError):
            read_buffer(DATA, b"!", expected_schema=SCHEMA, max_bytes=0)
        with self.assertRaises(StructureError):
            read_buffer(DATA, WIRE, expected_schema=SMALL, max_bytes=0)
        with self.assertRaises(LimitError):
            read_buffer(b"", WIRE, expected_schema=SCHEMA, max_bytes=109)
        self.assertEqual(len(read_buffer(DATA, WIRE, expected_schema=SCHEMA, max_bytes=110)), 2)

    def test_error_contract(self):
        for cls in (
            VersionError,
            PathError,
            LimitError,
            IntegrityError,
            StructureError,
            ValueDomainError,
            PublishCommittedError,
        ):
            self.assertEqual(cls.__bases__, (AgentBufError,))
        self.assertEqual(AgentBufError.__bases__, (Exception,))
        ref = parse_ref(wire(path="demo.bin"))
        committed = PublishCommittedError(ref)
        self.assertTrue(committed.committed)
        self.assertIs(committed.ref, ref)
        self.assertEqual(committed.code, "cleanup_failed")
        with self.assertRaises(StructureError) as error:
            parse_ref(wire(sha256="x" * 10000))
        self.assertLess(len(str(error.exception)), 200)
        self.assertIsInstance(error.exception.code, str)


class BufferTests(unittest.TestCase):
    def test_unit_change_with_consistent_header_and_digest(self):
        modified = DATA.replace(b'"i","ms"', b'"i","us"')
        schema = (SCHEMA[0], ("ms", "i", "us"), SCHEMA[2])
        ref = wire(
            schema=schema, sha256="eee4423450562e0b27e7382c0528f60e6abe917747454a8f593082bd0108cb92"
        )
        with self.assertRaises(StructureError) as error:
            read_buffer(modified, ref, expected_schema=SCHEMA)
        self.assertEqual(error.exception.code, "schema_mismatch")
        with read_buffer(modified, ref, expected_schema=schema) as batch:
            self.assertEqual(batch.to_list(), ROWS)

    def test_structure_before_digest(self):
        for data in (
            b"",
            DATA[:11],
            DATA[:-1],
            DATA[:-20],
            DATA + b"!",
            DATA + bytes(20),
            b"!" + DATA[1:],
            DATA[:8] + b"\xff" * 4 + DATA[12:],
        ):
            with self.assertRaises(StructureError):
                read_buffer(data, WIRE, expected_schema=SCHEMA)
        with self.assertRaises(IntegrityError) as error:
            read_buffer(DATA[:-1] + b"!", WIRE, expected_schema=SCHEMA)
        self.assertEqual(error.exception.code, "digest_mismatch")

    def test_noncanonical_header_even_with_matching_digest(self):
        # Keep the same total length by borrowing bytes from the two rows.
        for body in (
            b"\xef\xbb\xbf" + HEADER[12:],
            b" " + HEADER[12:],
            HEADER[12:].replace("µ".encode(), b"\\u00b5"),
            HEADER[12:].replace(b'"x"', b'"z"'),
        ):
            data = HEADER[:8] + struct.pack("<I", len(body)) + body
            data += bytes(49 - len(data))
            ref = wire(schema=SMALL, nbytes=49, sha256=hashlib.sha256(data).hexdigest())
            with self.assertRaises(StructureError):
                read_buffer(data, ref, expected_schema=SMALL)

    def test_nonfinite_and_digest_precedence(self):
        for bits in (
            0x7FF8000000000000,
            0x7FF0000000000001,
            0xFFF0000000000000,
            0x7FF0000000000000,
        ):
            data = DATA[:-8] + struct.pack("<Q", bits)
            with self.assertRaises(IntegrityError) as error:
                read_buffer(data, WIRE, expected_schema=SCHEMA)
            self.assertEqual(error.exception.code, "digest_mismatch")
            with self.assertRaises(ValueDomainError):
                read_buffer(
                    data, wire(sha256=hashlib.sha256(data).hexdigest()), expected_schema=SCHEMA
                )

    def test_float_columns_across_chunks(self):
        schema = [["a", "d", "n"], ["b", "b", "n"], ["c", "d", "n"]]
        body = json.dumps(schema, separators=(",", ":")).encode()
        header = b"ISRROW01" + struct.pack("<I", len(body)) + body
        for offset in (0, 9):
            data = bytearray(header + bytes(17 * 100000))
            struct.pack_into("<d", data, len(data) - 17 + offset, float("inf"))
            ref = wire(
                schema=schema,
                rows=100000,
                nbytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
            )
            with self.assertRaises(ValueDomainError):
                read_buffer(bytes(data), ref, expected_schema=schema)
