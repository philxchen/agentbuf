"""Audit tests for archived M5.2 benchmark artifacts and invariants."""

import hashlib
import json
import sys
import unittest
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import audit_release

REPORT_DIR = HERE / "reports/m5.2"
MODES = ("baseline", "pure", "auto", "resident")


class M52ArchiveTests(unittest.TestCase):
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

    def test_wheel_residency_archive(self):
        wheel_dir = REPORT_DIR / "wheel"
        meta = json.loads((wheel_dir / "metadata.json").read_text(encoding="utf-8"))
        samples = json.loads((wheel_dir / "samples.json").read_text(encoding="utf-8"))
        medians = json.loads((wheel_dir / "medians.json").read_text(encoding="utf-8"))

        computed = audit_release.check_samples(samples, meta["page_B"])
        self.assertEqual(computed, medians)
        self.assertEqual(len(meta["wheel_sha256"]), 64)
        self.assertEqual(medians["cold"]["resident"], 0)
        self.assertEqual(medians["warm"]["resident"], medians["warm"]["pages"])
        self.assertLess(medians["warm"]["verify_ns"], medians["cold"]["verify_ns"])

    def test_results_recomputation_and_targets(self):
        data = json.loads((REPORT_DIR / "results.json").read_text(encoding="utf-8"))
        self.assertEqual(data["baseline_ref"], "ace3751")
        for key, value in data["wheel_hashes"].items():
            with self.subTest(hash_key=key):
                self.assertEqual(len(value), 64)

        wheel_meta = json.loads((REPORT_DIR / "wheel/metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(data["wheel_hashes"]["m52_pure_wheel_sha256"], wheel_meta["wheel_sha256"])

        small = data["small_call"]
        self.assertEqual(small["rounds"], 20)
        for metric in ("first_ns", "second_ns", "steady_ns"):
            for mode in MODES:
                rows = small["samples"][mode]
                self.assertEqual(len(rows), small["rounds"])
                self.assertAlmostEqual(
                    median(row[metric] for row in rows),
                    small["summary_ns"][metric][mode],
                    places=6,
                )
            base = small["summary_ns"][metric]["baseline"]
            pure = small["summary_ns"][metric]["pure"]
            res = small["summary_ns"][metric]["resident"]
            self.assertLess(pure, base * 0.5, f"{metric} did not clear 50% speedup")
            self.assertLess(res, pure)

        sweep = data["sweep"]["medians_ns"]
        for row in sweep.values():
            self.assertLess(row["pure"], row["baseline"])
            self.assertLess(row["auto"], row["baseline"])
            self.assertLess(row["resident"], row["pure"])
        for large_size in ("32000", "50000"):
            self.assertLess(sweep[large_size]["auto"], sweep[large_size]["pure"])

        workloads = data["workloads"]["medians"]
        for name, row in workloads.items():
            with self.subTest(workload=name):
                self.assertLess(row["pure"]["pack_ms"], row["baseline"]["pack_ms"])
                self.assertLess(row["auto"]["pack_ms"], row["baseline"]["pack_ms"])
                self.assertLess(row["resident"]["pack_ms"], row["pure"]["pack_ms"])

        handoff = data["handoff"]
        self.assertEqual(handoff["payload_B"], 17_000_095)
        self.assertLess(handoff["medians_ms"]["pure"], handoff["medians_ms"]["baseline"])
        self.assertLess(handoff["medians_ms"]["auto"], handoff["medians_ms"]["pure"])
        self.assertLessEqual(handoff["medians_ms"]["resident"], handoff["medians_ms"]["auto"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
