import hashlib
import json
import unittest

from vectors import DATA, HEADER, ROWS, SCHEMA, SHA, SMALL, US_SHA, WIRE, IntSubclass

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
        self.assertEqual(len(json.loads(encoded)), 5)
        with self.assertRaises(StructureError) as err:
            read_buffer(DATA, file_ref, expected_schema=SCHEMA)
        self.assertEqual(err.exception.code, "unexpected_path")
        for raw in (ref, WIRE, WIRE.decode()):
            self.assertEqual(list(read_buffer(DATA, raw, expected_schema=SCHEMA)), ROWS)

    def test_deep_immutability_and_direct_construction(self):
        fields = json.loads(WIRE)
        ref = Reference(**fields)
        fields["schema"][0][-1] = "other"
        self.assertEqual(ref.schema, SCHEMA)
        with self.assertRaises(AttributeError):
            ref.rows = 12
        with self.assertRaises(TypeError):
            ref.schema[0][0] = "other"
        with self.assertRaises(StructureError) as err:
            Reference(**(FIELDS | {"rows": True}))
        self.assertEqual(err.exception.code, "invalid_rows")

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
            wire(path=7),
            wire(extra=0),
            wire(ref_version=1),
            wire(format="ISRROW01"),
            wire(nbytes=80),
            wire(schema=[["a", "i", "\udfff"]]),
        ):
            with self.subTest(prefix=repr(bad)[:32]), self.assertRaises(StructureError):
                parse_ref(bad)
        for constant in (b"NaN", b"Infinity", b"-Infinity"):
            with self.assertRaises(StructureError) as error:
                parse_ref(WIRE.replace(b'"rows":2', b'"rows":' + constant))
            self.assertEqual(error.exception.code, "invalid_json")
        for key in FIELDS:
            with self.assertRaises(StructureError) as error:
                parse_ref(json.dumps({k: v for k, v in FIELDS.items() if k != key}))
            self.assertEqual(error.exception.code, "invalid_reference")

    def test_exact_fields(self):
        for value in (0, 2, True, 1.0, "1"):
            with self.assertRaises(VersionError) as error:
                parse_ref(wire(version=value))
            self.assertEqual(error.exception.code, "unsupported_version")
        for key, invalid in (
            ("rows", [True, 2.0, "2", -1, 1 << 64]),
            ("sha256", [True, None, SHA[:-1], SHA.upper(), SHA + "\n", "０" * 64, "z" * 64]),
            ("schema", [None, [], ["abi"], [["id", "z", "index"]]]),
        ):
            for value in invalid:
                with self.subTest(key=key, value=value), self.assertRaises(StructureError):
                    parse_ref(wire(**{key: value}))
        with self.assertRaises(StructureError) as error:
            read_buffer(DATA, wire(schema=[["id", "q", "index"]]), expected_schema=SCHEMA)
        self.assertEqual(error.exception.code, "schema_mismatch")
        with self.assertRaises(LimitError) as error:
            parse_ref(wire(rows=(1 << 64) - 1))
        self.assertEqual(error.exception.code, "batch_too_large")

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
            read_buffer(b"", WIRE, expected_schema=SCHEMA, max_bytes=79)
        self.assertEqual(len(read_buffer(DATA, WIRE, expected_schema=SCHEMA, max_bytes=80)), 2)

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

        # Verify every canonical error code documented in PROTOCOL.md is distinct and reachable.
        expected_codes = {
            "unsupported_version",
            "invalid_root",
            "invalid_path_component",
            "not_regular_file",
            "reference_too_large",
            "too_many_columns",
            "schema_too_large",
            "batch_too_large",
            "digest_mismatch",
            "invalid_json",
            "duplicate_json_key",
            "invalid_reference",
            "invalid_path_type",
            "invalid_rows",
            "invalid_sha256",
            "missing_path",
            "unexpected_path",
            "invalid_schema",
            "invalid_field",
            "invalid_field_name",
            "invalid_type_code",
            "invalid_unit",
            "schema_mismatch",
            "size_mismatch",
            "header_mismatch",
            "invalid_row",
            "row_width_mismatch",
            "invalid_integer",
            "invalid_double",
            "nonfinite_double",
            "cleanup_failed",
        }
        import ast
        from pathlib import Path
        import agentbuf

        pkg_dir = Path(agentbuf.__file__).resolve().parent
        error_classes = {
            "VersionError",
            "PathError",
            "LimitError",
            "IntegrityError",
            "StructureError",
            "ValueDomainError",
        }
        found_codes = {"cleanup_failed"}
        for py_file in pkg_dir.glob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in error_classes
                    and len(node.args) == 1
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    found_codes.add(node.args[0].value)
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in error_classes
                    and len(node.args) == 1
                    and isinstance(node.args[0], ast.IfExp)
                ):
                    for branch in (node.args[0].body, node.args[0].orelse):
                        if isinstance(branch, ast.Constant) and isinstance(branch.value, str):
                            found_codes.add(branch.value)
        self.assertEqual(found_codes, expected_codes)

    def test_pep561_marker_and_public_annotations(self):
        import inspect
        import typing
        from pathlib import Path
        import agentbuf

        pkg_dir = Path(agentbuf.__file__).resolve().parent
        self.assertTrue((pkg_dir / "py.typed").is_file())
        ns = vars(agentbuf)
        for name in agentbuf.__all__:
            obj = getattr(agentbuf, name)
            if inspect.isfunction(obj):
                self.assertTrue(typing.get_type_hints(obj), name)
            elif inspect.isclass(obj):
                typing.get_type_hints(obj, localns=ns)
                self.assertTrue(typing.get_type_hints(obj.__init__, localns=ns), name)
        for method in (
            "close",
            "__enter__",
            "__exit__",
            "__len__",
            "__getitem__",
            "__iter__",
            "scan",
            "column",
            "to_list",
        ):
            self.assertTrue(typing.get_type_hints(getattr(agentbuf.Batch, method)), method)
        for prop in ("schema", "rows", "nbytes", "sha256", "closed"):
            self.assertTrue(typing.get_type_hints(getattr(agentbuf.Batch, prop).fget), prop)


class BufferTests(unittest.TestCase):
    def test_unit_change_with_consistent_header_and_digest(self):
        schema = (SCHEMA[0], ("ms", "i", "us"), SCHEMA[2])
        us_header = b"AGBUF001" + hashlib.sha256(
            json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).digest()
        modified = us_header + DATA[40:]
        ref = wire(schema=schema, sha256=US_SHA)
        with self.assertRaises(StructureError) as error:
            read_buffer(modified, ref, expected_schema=SCHEMA)
        self.assertEqual(error.exception.code, "schema_mismatch")
        with read_buffer(modified, ref, expected_schema=schema) as batch:
            self.assertEqual(batch.to_list(), ROWS)

    def test_structure_before_digest(self):
        for data in (
            b"",
            DATA[:39],
            DATA[:40],
            DATA[:-1],
            DATA[:-20],
            DATA + b"!",
            DATA + bytes(20),
            b"!" + DATA[1:],
            DATA[:8] + b"\xff" * 32 + DATA[40:],
        ):
            with self.assertRaises(StructureError):
                read_buffer(data, WIRE, expected_schema=SCHEMA)
        with self.assertRaises(IntegrityError) as error:
            read_buffer(DATA[:-1] + b"!", WIRE, expected_schema=SCHEMA)
        self.assertEqual(error.exception.code, "digest_mismatch")

    def test_wrong_header_even_with_matching_digest(self):
        for header in (
            b"ISRROW01" + HEADER[8:],
            b"AGBUF002" + HEADER[8:],
            HEADER[:8] + bytes(32),
        ):
            data = header + bytes(6)
            ref = wire(schema=SMALL, sha256=hashlib.sha256(data).hexdigest())
            with self.assertRaises(StructureError) as error:
                read_buffer(data, ref, expected_schema=SMALL)
            self.assertEqual(error.exception.code, "header_mismatch")

    def test_nonfinite_and_digest_precedence(self):
        import struct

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
        import struct

        schema = [["a", "d", "n"], ["b", "b", "n"], ["c", "d", "n"]]
        body = json.dumps(schema, separators=(",", ":")).encode()
        header = b"AGBUF001" + hashlib.sha256(body).digest()
        for offset in (0, 9):
            data = bytearray(header + bytes(17 * 100000))
            struct.pack_into("<d", data, len(data) - 17 + offset, float("inf"))
            ref = wire(
                schema=schema,
                rows=100000,
                sha256=hashlib.sha256(data).hexdigest(),
            )
            with self.assertRaises(ValueDomainError):
                read_buffer(bytes(data), ref, expected_schema=schema)
