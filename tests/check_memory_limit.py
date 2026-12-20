"""Run separately to exercise the full 8 MiB limit with one-byte rows."""

import resource
import sys
import unittest
from itertools import repeat

from agentbuf import LimitError, dump_ref, pack_rows, read_buffer

SCHEMA = (("x", "b", "u"),)
LIMIT = 8_388_608
MAX_ROWS = LIMIT - 27  # 12-byte prefix + 15-byte schema


class MemoryLimitTests(unittest.TestCase):
    def test_default_limit(self):
        data, ref = pack_rows(SCHEMA, repeat((1,), MAX_ROWS))
        wire = dump_ref(ref)
        self.assertEqual(len(data), LIMIT)
        with read_buffer(data, wire, expected_schema=SCHEMA) as batch:
            self.assertEqual(len(batch), MAX_ROWS)
            self.assertEqual(sum(batch.column("x")), MAX_ROWS)
        print(f"payload_bytes={len(data)} reference_bytes={len(wire)} rows={MAX_ROWS}")
        del data
        rows = repeat((1,), MAX_ROWS + 2)
        with self.assertRaises(LimitError):
            pack_rows(SCHEMA, rows)
        self.assertEqual(list(rows), [(1,)])
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        unit = "bytes" if sys.platform == "darwin" else "KiB"
        print(f"over_limit_consumed={MAX_ROWS + 1} process_peak_rss={rss} {unit}")


if __name__ == "__main__":
    unittest.main()
