"""Exercise streaming publication and the default file budget in a separate process."""

import hashlib
import resource
import sys
import tempfile
import tracemalloc
import unittest
from dataclasses import replace
from pathlib import Path

from vectors import BYTE, BYTE_HEADER

from agentbuf import LimitError, Reference, dump_ref, open_verified, publish

MIB = 1 << 20
LIMIT = 256 * MIB
TIMING = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "ms"),
    ("ok", "b", "bool"),
)


class StorageLimitTests(unittest.TestCase):
    def test_streaming(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "runs").mkdir()
        rows = ((1700000000 + i, i % 1000, i % 500, i % 2) for i in range(1_000_000))
        tracemalloc.start()
        try:
            ref = publish(root, "runs/timing.bin", TIMING, rows)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(ref.nbytes, 17_000_095)
        self.assertLess(peak, 8 * MIB)  # Regression guard against buffering the whole payload.
        wire = dump_ref(ref)
        with open_verified(root, wire, expected_schema=TIMING) as batch:
            self.assertEqual(len(batch), 1_000_000)
            self.assertEqual(sum(batch.column("elapsed")), 249_500_000)
            self.assertEqual(sum(batch.column("ok")), 500_000)
        print(
            f"payload_bytes={ref.nbytes} reference_bytes={len(wire)} publish_peak_traced_bytes={peak}"
        )
        report_rss()

    def test_verified_budget(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # A sparse file exercises the real mapping without writing 256 MiB of zeros.
        with (root / "boundary").open("wb") as stream:
            stream.write(BYTE_HEADER)
            stream.truncate(LIMIT)
        zeros = bytes(MIB)
        digest = hashlib.sha256(BYTE_HEADER)
        for _ in range(255):
            digest.update(zeros)
        digest.update(zeros[len(BYTE_HEADER) :])
        ref = Reference(
            1, "ISRROW01", "boundary", BYTE, LIMIT - len(BYTE_HEADER), LIMIT, digest.hexdigest()
        )
        with open_verified(root, ref, expected_schema=BYTE) as batch:
            self.assertEqual(batch[-1], (0,))
        with (root / "boundary").open("ab") as stream:
            stream.write(b"\0")
        digest.update(b"\0")
        larger = replace(ref, rows=ref.rows + 1, nbytes=LIMIT + 1, sha256=digest.hexdigest())
        with self.assertRaises(LimitError):
            open_verified(root, larger, expected_schema=BYTE)
        with open_verified(root, larger, expected_schema=BYTE, max_bytes=None) as batch:
            self.assertEqual(batch.nbytes, LIMIT + 1)
        print(f"accepted_bytes={LIMIT} rejected_bytes={LIMIT + 1} unlimited_bytes={LIMIT + 1}")
        report_rss()


def report_rss():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    unit = "bytes" if sys.platform == "darwin" else "KiB"
    print(f"process_peak_rss={rss} {unit}")


if __name__ == "__main__":
    unittest.main()
