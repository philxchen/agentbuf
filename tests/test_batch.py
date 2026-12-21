import unittest

from vectors import DATA, ROWS, SCHEMA, SHA, WIRE, IntSubclass

from agentbuf import Batch, pack_rows, read_buffer


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.batch = read_buffer(DATA, WIRE, expected_schema=SCHEMA)
        self.addCleanup(self.batch.close)

    def test_metadata(self):
        batch = self.batch
        self.assertIsInstance(batch, Batch)
        for key, expected in {
            "schema": SCHEMA,
            "rows": 2,
            "nbytes": 80,
            "sha256": SHA,
            "closed": False,
        }.items():
            self.assertEqual(getattr(batch, key), expected)
            with self.assertRaises(AttributeError):
                setattr(batch, key, expected)
        self.assertEqual(len(batch), 2)

    def test_index_and_slice(self):
        b = self.batch
        self.assertEqual(b[0], ROWS[0])
        self.assertEqual(b[-1], ROWS[-1])
        self.assertEqual(b[-2], ROWS[0])
        self.assertEqual(b[::-1], ROWS[::-1])
        self.assertEqual(b[:1], ROWS[:1])
        self.assertEqual(b[10:], [])
        for i in (-3, 2, 2**100):
            with self.assertRaises(IndexError):
                b[i]
        for i in (True, 1.0, "id", IntSubclass(1)):
            with self.assertRaises(TypeError):
                b[i]
        with self.assertRaises(ValueError):
            b[::0]

    def test_query_shapes_and_ranges(self):
        b = self.batch
        self.assertEqual(list(b), ROWS)
        self.assertEqual(list(b), ROWS)
        self.assertEqual(b.to_list(), ROWS)
        self.assertEqual(list(b.scan(["ms"])), [(42,), (17,)])
        self.assertEqual(b.to_list(("id", "score"), start=-1), [(-2, 0.5)])
        self.assertEqual(list(b.column("ms")), [42, 17])
        for start, stop in ((None, -1), (-1, None), (-9, 9), (2, 0), (0, 0)):
            expected = ROWS[start:stop]
            self.assertEqual(list(b.scan(start=start, stop=stop)), expected)
            self.assertEqual(list(b.column("ms", start=start, stop=stop)), [r[1] for r in expected])

    def test_projection_preserves_placeholders_and_row_stride(self):
        schema = (
            ("valid", "b", "flag"),
            ("id", "q", "index"),
            ("score", "d", "ratio"),
            ("count", "h", "n"),
            ("ms", "i", "ms"),
        )
        rows = [(0, 2**60, -1.0, -2, 40000), (1, -3, 0.75, 9, 10)]
        data, ref = pack_rows(schema, rows)
        with read_buffer(data, ref, expected_schema=schema) as b:
            self.assertEqual(list(b.column("score")), [-1.0, 0.75])
            self.assertEqual(b.to_list(["id", "count"]), [(2**60, -2), (-3, 9)])
            selected = ["valid", "score", "ms"]
            pending = b.scan(selected)
            selected.clear()
            self.assertEqual(list(pending), [(0, -1.0, 40000), (1, 0.75, 10)])

    def test_immediate_argument_errors(self):
        class Empty(list):
            def __iter__(self):
                return iter(())

        b = self.batch
        for columns in ("ms", b"ms", {"ms"}, {"ms": 1}, iter(["ms"]), [1]):
            with self.assertRaises(TypeError):
                b.scan(columns)
        for columns in ([], (), Empty(["ms"]), ["id", "id"], ("ms", "id")):
            for query in (b.scan, b.to_list):
                with self.assertRaises(ValueError):
                    query(columns)
        with self.assertRaises(KeyError):
            b.scan(["absent"])
        with self.assertRaises(KeyError):
            b.column("absent")
        with self.assertRaises(TypeError):
            b.column(["ms"])
        for bounds in ({"start": True}, {"stop": False}, {"start": 0.1}):
            with self.assertRaises(TypeError):
                b.scan(**bounds)
            with self.assertRaises(TypeError):
                b.column("ms", **bounds)
            with self.assertRaises(TypeError):
                b.to_list(**bounds)

    def test_close_and_suspended_iterators(self):
        with self.batch as b:
            active = [iter(b), b.scan(["id", "score"]), b.column("ms")]
            for it in active:
                self.assertIs(iter(it), it)
                next(it)
            pending = b.scan()
        b.close()
        self.assertTrue(b.closed)
        self.assertEqual((len(b), b.rows, b.schema, b.sha256, b.nbytes), (2, 2, SCHEMA, SHA, 80))
        for it in [*active, pending]:
            with self.assertRaises(ValueError):
                next(it)
        # Empty slice before close raises ValueError on close; exhausted iterator stays StopIteration.
        with read_buffer(DATA, WIRE, expected_schema=SCHEMA) as b2:
            done = b2.column("ms")
            self.assertEqual(list(done), [42, 17])
            empty_pending = b2.column("ms", start=2, stop=0)
            # Consuming the final row without hitting StopIteration keeps iterator live until closed.
            at_end_col = b2.column("ms")
            self.assertEqual((next(at_end_col), next(at_end_col)), (42, 17))
            at_end_scan = b2.scan(["ms"])
            self.assertEqual((next(at_end_scan), next(at_end_scan)), ((42,), (17,)))
        with self.assertRaises(StopIteration):
            next(done)
        with self.assertRaises(ValueError):
            next(empty_pending)
        with self.assertRaises(ValueError):
            next(at_end_col)
        with self.assertRaises(ValueError):
            next(at_end_scan)
        for action in (
            lambda: iter(b),
            lambda: b[0],
            lambda: b[:],
            b.scan,
            b.to_list,
            lambda: b.column("ms"),
            b.__enter__,
        ):
            with self.assertRaises(ValueError):
                action()
