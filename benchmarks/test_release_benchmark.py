"""Check archived release samples, cache classifications and recomputed statistics."""

import json
import unittest

from audit_release import LINUX, MAC, check_samples, compare
from release import summarize


class ReleaseBenchmarkTests(unittest.TestCase):
    def test_archives(self):
        pooled = compare()
        self.assertEqual(pooled["Linux"]["cold"]["pages"], 4151)
        self.assertEqual(pooled["macOS"]["warm"]["pages"], 1038)

    def test_linux_sample_invariants(self):
        rows = json.loads((LINUX / "first/samples.json").read_text())
        with self.assertRaisesRegex(ValueError, "trial order"):
            check_samples([rows[1], rows[0], *rows[2:]], 4096)
        for change, error in (({"pages": 1}, "page count"), ({"peak_B": 1}, "peak RSS")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, error):
                check_samples([*rows[:3], rows[3] | change, *rows[4:]], 4096)

    def test_bad_samples(self):
        samples = json.loads((MAC / "samples.json").read_text())
        with self.assertRaises(ValueError):
            summarize(samples[:-1])
        for change in ({"resident": 1}, {"elapsed_sum": 0}, {"verify_ns": -1}, {"ref_B": 42}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                summarize([samples[3] | change, *samples[:3], *samples[4:]])
