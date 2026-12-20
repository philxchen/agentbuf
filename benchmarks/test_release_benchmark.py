"""Check archived release samples, cache classifications and recomputed statistics."""

import hashlib
import json
import unittest

from release import HERE, summarize

ARCHIVE = HERE.parent / "reports/m4"


class ReleaseBenchmarkTests(unittest.TestCase):
    def test_archives(self):
        first = None
        for folder in (ARCHIVE, ARCHIVE / "repeat"):
            meta = json.loads((folder / "metadata.json").read_text())
            self.assertEqual(meta["script_sha256"], hashlib.sha256(HERE.read_bytes()).hexdigest())
            meta.pop("started_utc")
            if first is None:
                first = meta
            self.assertEqual(first, meta)
            samples = json.loads((folder / "samples.json").read_text())
            self.assertEqual(summarize(samples), json.loads((folder / "medians.json").read_text()))
            for sample in samples:
                if "resident" in sample:
                    self.assertEqual(sample["pages"], -(-sample["payload_B"] // meta["page_B"]))
                self.assertGreaterEqual(sample["peak_B"], sample.get("before_expand_B", 0))

    def test_bad_samples(self):
        samples = json.loads((ARCHIVE / "samples.json").read_text())
        with self.assertRaises(ValueError):
            summarize(samples[:-1])
        for change in ({"resident": 1}, {"elapsed_sum": 0}, {"verify_ns": -1}, {"ref_B": 42}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                summarize([samples[3] | change, *samples[:3], *samples[4:]])
