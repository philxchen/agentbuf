"""Seeded cross-checks against scalar encodings and ordinary Python slices."""

import hashlib
import json
import random
import struct
import sys
import unittest

from vectors import DATA, SCHEMA, WIRE

from agentbuf import IntegrityError, StructureError, dump_ref, pack_rows, read_buffer


def cell(rng, code):
    if code == "d":
        value = rng.choice((-0.0, 5e-324, -5e-324, sys.float_info.max, 2**100, rng.random()))
        return value, struct.pack("<d", value)
    width = {"b": 1, "h": 2, "i": 4, "q": 8}[code]
    raw = rng.randbytes(width)
    return int.from_bytes(raw, "little", signed=True), raw


class DifferentialTests(unittest.TestCase):
    def test_random_layouts_and_projections(self):
        rng = random.Random(0x15A01)
        for case in range(64):
            width = rng.choice((1, 2, 3, 5, 8, 16, 64, 256))
            schema = [(f"x{i}", rng.choice("bhiqd"), "µs") for i in range(width)]
            body = json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode()
            expected = bytearray(b"ISRROW01" + len(body).to_bytes(4, "little") + body)
            rows = []
            for _ in range(case % 13):
                row = []
                for _, code, _ in schema:
                    value, raw = cell(rng, code)
                    row.append(value)
                    expected.extend(raw)
                rows.append(tuple(row))
            with self.subTest(case=case, width=width):
                data, ref = pack_rows(schema, (iter(row) for row in rows))
                self.assertEqual(data, expected)
                self.assertEqual(ref.sha256, hashlib.sha256(expected).hexdigest())
                with read_buffer(data, dump_ref(ref), expected_schema=schema) as batch:
                    self.assertEqual(batch.to_list(), rows)
                    indices = sorted(rng.sample(range(width), rng.randint(1, width)))
                    names = [schema[i][0] for i in indices]
                    bounds = [None, -(10**30), -3, -1, 0, 1, 4, 10**30]
                    for step in (1, 2, -1, -3, 10**30):
                        start, stop = rng.choices(bounds, k=2)
                        self.assertEqual(batch[start:stop:step], rows[start:stop:step])
                        selected = rows[start:stop]
                        projected = [tuple(row[i] for i in indices) for row in selected]
                        self.assertEqual(batch.to_list(names, start=start, stop=stop), projected)
                        self.assertEqual(list(batch.scan(names, start=start, stop=stop)), projected)
                        values = list(batch.column(names[0], start=start, stop=stop))
                        self.assertEqual(values, [row[0] for row in projected])

    def test_every_single_bit_change_is_rejected(self):
        for index in range(len(DATA)):
            error = StructureError if index < 70 else IntegrityError
            for bit in range(8):
                changed = bytearray(DATA)
                changed[index] ^= 1 << bit
                with self.subTest(index=index, bit=bit), self.assertRaises(error):
                    read_buffer(bytes(changed), WIRE, expected_schema=SCHEMA)
