"""Smoke tests for durability.py and audit tests for the archived Linux durability report."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
SRC = HERE.parent / "src"

import durability

REPORT_DIR = HERE / "reports/agbuf001-linux-durability"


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


class Agbuf001LinuxDurabilityReportTests(unittest.TestCase):
    def test_checksum_manifest(self):
        manifest = (REPORT_DIR / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
        files = sorted(
            p.relative_to(REPORT_DIR).as_posix()
            for p in REPORT_DIR.rglob("*")
            if p.is_file() and p.name != "SHA256SUMS"
        )
        expected = [
            f"{hashlib.sha256((REPORT_DIR / rel).read_bytes()).hexdigest()}  {rel}" for rel in files
        ]
        self.assertEqual(manifest, expected)

    def test_archived_durability_summaries_and_invariants(self):
        for dispatch, expect_native in (("pure", False), ("auto", True), ("resident", True)):
            raw = json.loads((REPORT_DIR / dispatch / "raw.json").read_text(encoding="utf-8"))
            summary = json.loads((REPORT_DIR / dispatch / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(durability.summarize_durability(raw), summary)
            meta = summary["meta"]
            self.assertEqual(meta["cpu"], "Intel(R) Xeon(R) 6975P-C")
            self.assertEqual(meta["python"], "CPython 3.14.3")
            self.assertEqual(meta["dispatch"], dispatch)
            self.assertIs(meta["native_available"], expect_native)
            self.assertEqual(meta["host_stability"]["steal_pct"], 0.0)
            self.assertEqual(len(summary["entries"]), 20)
            self.assertEqual(len(summary["paired_comparisons"]), 5)
            for pair in summary["paired_comparisons"]:
                self.assertGreater(pair["disk_nosync_speedup_x"], 1.0)
                self.assertGreater(pair["tmpfs_sync_speedup_vs_disk_sync_x"], 1.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
