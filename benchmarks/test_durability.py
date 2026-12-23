"""Smoke tests for the publish durability (sync=True/False vs tmpfs) benchmark driver."""

import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
SRC = HERE.parent / "src"

import durability


class DurabilityBenchmarkTests(unittest.TestCase):
    def test_worker_case_sync_true_and_false_parity(self):
        if str(SRC) not in sys.path:
            sys.path.insert(0, str(SRC))
        with tempfile.TemporaryDirectory() as td:
            r_sync = durability._worker_case("pure", "disk", td, True, "small", 100)
            r_nosync = durability._worker_case("pure", "disk", td, False, "small", 100)
            r_tmpfs = durability._worker_case("pure", "tmpfs", td, True, "small", 100)

        self.assertEqual(r_sync["payload_B"], 1740)
        self.assertEqual(r_sync["ref_B"], 216)
        self.assertEqual(r_sync["sha256"], r_nosync["sha256"])
        self.assertEqual(r_sync["sha256"], r_tmpfs["sha256"])
        self.assertGreater(r_sync["publish_list_ns"], 0)
        self.assertGreater(r_nosync["publish_list_ns"], 0)

        raw = {
            "meta": {
                "cpu": "test-cpu",
                "platform": "test-os",
                "python": "CPython 3.14",
                "dispatch": "pure",
                "native_available": False,
                "rounds": 1,
                "warmup_rounds": 0,
                "pinned_cpu": None,
                "filesystems": {"disk": "ext4", "tmpfs": "tmpfs"},
                "host_stability": {"steal_supported": False},
            },
            "cold_import": {
                "summary_ms": {
                    "bare_python_no_pyc": {"median": 10.0, "p10": 9.5, "p90": 10.5, "iqr_pct": 2.0},
                    "import_agentbuf_no_pyc": {"median": 20.0, "p10": 19.5, "p90": 20.5, "iqr_pct": 2.0},
                }
            },
            "samples": [r_sync, r_nosync, r_tmpfs],
        }
        summary = durability.summarize_durability(raw)
        self.assertEqual(len(summary["entries"]), 3)
        self.assertEqual(len(summary["paired_comparisons"]), 1)
        pair = summary["paired_comparisons"][0]
        self.assertIn("disk_nosync_speedup_x", pair)
        self.assertIn("tmpfs_sync_speedup_vs_disk_sync_x", pair)
        md = durability.render_markdown(summary)
        self.assertIn("Disk `sync=True` ms", md)
        self.assertIn("`tmpfs` `sync=True` ms", md)
        self.assertIsInstance(durability._native_installed(), bool)


if __name__ == "__main__":
    unittest.main(verbosity=2)
