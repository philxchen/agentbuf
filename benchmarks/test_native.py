"""Exercise the M5.1 archive checks without loading any extension."""

import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import native
from audit_native import ARCHIVE, audit, check_handoff, check_pack, series


class NativeEvidenceTests(unittest.TestCase):
    def test_archive(self):
        result = audit(ARCHIVE)
        self.assertEqual(len(result["pack_ms"]), 6)
        self.assertEqual(result["wheel"]["cold"]["resident"], 0)
        self.assertEqual(result["wheel"]["warm"]["resident"], 4151)
        self.assertEqual(result["pack_ms"]["mixed"]["normalized"], 41.0264585)
        self.assertEqual(result["handoff"]["total_ms"]["normalized_lower_pairs"], 12)
        self.assertEqual(result["mac_handoff"]["small_first_ms"]["normalized_lower_pairs"], 0)

    def test_worker_rejects_silent_python_fallback(self):
        result = subprocess.run(
            [sys.executable, "-BS", native.HERE, "--worker", "small", "normalized"],
            env=dict(os.environ, PYTHONPATH=str(native.evaluate.SOURCE)),
            check=False,
            capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"wrong encoder loaded", result.stderr)

    def test_pack_order_count_timing_and_known_digest(self):
        with (ARCHIVE / "pack/first/samples.csv").open() as stream:
            rows = list(csv.DictReader(stream))
        for bad in (
            rows[:-1],
            rows + rows[:1],
            [rows[1], rows[0], *rows[2:]],
            [rows[0] | {"pack_ns": "0"}, *rows[1:]],
            [r | {"sha256": "0" * 64} for r in rows],
        ):
            with self.assertRaises(ValueError):
                check_pack(bad)

    def test_handoff_pairing_and_metrics(self):
        rows = json.loads((ARCHIVE / "handoff/first/samples.json").read_text())
        for change in (
            {"encoder": "normalized"},
            {"round": True},
            {"ref_B": 263},
            {"payload_B": 17_000_096},
            {"sha256": "0" * 64},
            {"total_ns": rows[0]["publish_ns"] - 1},
            {"producer_peak_B": 0},
            {"small_pack_ns": [1]},
            {"limit_pack_ns": [1, False]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_handoff([rows[0] | change, *rows[1:]])

    def test_corruption_and_incompatible_runs(self):
        out = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pack"
        shutil.copytree(ARCHIVE / "pack", out)
        path = out / "repeat/metadata.json"
        meta = json.loads(path.read_text())
        first = json.loads((out / "first/metadata.json").read_text())
        for change in (
            {"cpu": "different"},
            {"started_utc": first["started_utc"]},
            {"samples": "0" * 64},
            {"flags": [*meta["flags"], "-ffast-math"]},
            {"sources": {}},
        ):
            path.write_text(json.dumps(meta | change))
            with self.subTest(change=change), self.assertRaises(ValueError):
                series(out, "pack", frozen=True)

    def test_modified_wheel_sample(self):
        out = Path(self.enterContext(tempfile.TemporaryDirectory())) / "copy"
        shutil.copytree(ARCHIVE, out)
        sample = out / "wheel/first/samples.json"
        rows = json.loads(sample.read_text())
        # A plausible adjustment that need not move any of the medians.
        rows[0]["pack_ns"] += 1
        sample.write_text(json.dumps(rows, indent=2) + "\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            audit(out)
