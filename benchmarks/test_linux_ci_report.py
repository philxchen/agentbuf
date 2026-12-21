"""Audit tests for the archived AGBUF001 Linux CI benchmark report (Run 50803247757)."""

import csv
import hashlib
import json
import sys
import unittest
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import audit_handoff
import audit_jitter
import audit_release
import compare

REPORT_DIR = HERE / "reports/agbuf001-linux-ci"
BINARY_SERIES = (
    "cross-format/binary-pure/first",
    "cross-format/binary-pure/repeat",
    "cross-format/binary-native/first",
    "cross-format/binary-native/repeat",
)
HANDOFF_SERIES = (
    "cross-format/handoff-pure/first",
    "cross-format/handoff-pure/repeat",
    "cross-format/handoff-native/first",
    "cross-format/handoff-native/repeat",
)


class Agbuf001LinuxCiReportTests(unittest.TestCase):
    def test_checksum_manifests(self):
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

        wheel_dir = REPORT_DIR / "wheel-residency"
        for line in (wheel_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            digest, rel = line.split("  ", 1)
            self.assertEqual(hashlib.sha256((wheel_dir / rel).read_bytes()).hexdigest(), digest)

    def test_wheel_residency_archive(self):
        wheel_dir = REPORT_DIR / "wheel-residency"
        audit_release.check_manifest(wheel_dir)
        meta, pooled = audit_release.audit(wheel_dir / "first", wheel_dir / "repeat")
        self.assertEqual(meta["cpu"], "AMD EPYC 9V45 96-Core Processor")
        self.assertEqual(meta["python"], "3.14.3")
        self.assertEqual(meta["page_B"], 4096)
        self.assertEqual(pooled["cold"]["pages"], 4151)
        self.assertEqual(pooled["cold"]["resident"], 0)
        self.assertEqual(pooled["warm"]["resident"], 4151)
        self.assertLess(pooled["warm"]["verify_ns"], pooled["cold"]["verify_ns"])

    def test_cross_format_binary_and_pooled_medians(self):
        samples_by_mode = {"pure": [], "native": []}
        for rel in BINARY_SERIES:
            folder = REPORT_DIR / rel
            meta, _ = compare.audit(folder)
            self.assertEqual(meta["python"], "CPython 3.14.3")
            mode = "pure" if "binary-pure" in rel else "native"
            with (folder / "samples.csv").open(newline="") as stream:
                samples_by_mode[mode].extend(csv.DictReader(stream))

        with (REPORT_DIR / "combined-binary.csv").open(newline="") as stream:
            pooled = list(csv.DictReader(stream))
        self.assertEqual(len(pooled), 60)

        for row in pooled:
            grp = [
                s
                for s in samples_by_mode[row["mode"]]
                if (s["case"], s["rows"], s["format"]) == (row["case"], row["rows"], row["format"])
            ]
            self.assertEqual(len(grp), 10)
            for col in ("payload_B", "ref_B", "combined_B", "peak_rss_B"):
                self.assertEqual(int(row[col]), int(median(int(s[col]) for s in grp)))
            for col in (
                "pack_ms",
                "verify_ms",
                "sum_ms",
                "expand_ms",
                "read_sum_ms",
                "pack_read_sum_ms",
            ):
                self.assertEqual(float(row[col]), median(float(s[col]) for s in grp))

        by_key = {(r["mode"], r["case"], int(r["rows"]), r["format"]): r for r in pooled}
        self.assertLess(
            float(by_key["native", "small", 100000, "agentbuf"]["pack_ms"]),
            float(by_key["pure", "small", 100000, "agentbuf"]["pack_ms"]),
        )
        self.assertLess(
            float(by_key["native", "mixed", 100000, "agentbuf"]["pack_ms"]),
            float(by_key["pure", "mixed", 100000, "agentbuf"]["pack_ms"]),
        )

    def test_cross_format_handoff_and_pooled_medians(self):
        samples_by_mode = {"pure": [], "native": []}
        for rel in HANDOFF_SERIES:
            folder = REPORT_DIR / rel
            meta, _ = audit_handoff.audit(folder)
            self.assertEqual(meta["cpu"], "AMD EPYC 9V45 96-Core Processor")
            self.assertEqual(meta["python"], "CPython 3.14.3")
            mode = "pure" if "handoff-pure" in rel else "native"
            with (folder / "samples.csv").open(newline="") as stream:
                samples_by_mode[mode].extend(csv.DictReader(stream))

        with (REPORT_DIR / "combined-handoff.csv").open(newline="") as stream:
            pooled = list(csv.DictReader(stream))
        self.assertEqual(len(pooled), 40)

        for row in pooled:
            grp = [
                s
                for s in samples_by_mode[row["mode"]]
                if (s["format"], s["rows"]) == (row["format"], row["rows"])
            ]
            self.assertEqual(len(grp), 10)
            for col in ("payload_B", "ref_B", "producer_rss_B", "consumer_rss_B"):
                self.assertEqual(int(row[col]), int(median(int(s[col]) for s in grp)))
            for col in ("publish_ms", "verify_ms", "single_ms", "pair_ms", "wall_ms"):
                self.assertEqual(float(row[col]), median(float(s[col]) for s in grp))

        by_key = {(r["mode"], r["format"], int(r["rows"])): r for r in pooled}
        self.assertLess(
            float(by_key["native", "agentbuf", 1000000]["wall_ms"]),
            float(by_key["pure", "agentbuf", 1000000]["wall_ms"]),
        )
        self.assertLess(
            float(by_key["native", "agentbuf", 1000000]["single_ms"]),
            float(by_key["pure", "agentbuf", 1000000]["single_ms"]),
        )

    def test_ablation_and_jitter_invariants(self):
        abl_dir = REPORT_DIR / "ablation"
        for variant, expect_native in (("agent-ablation-pure", False), ("agent-ablation-native", True)):
            data = json.loads((abl_dir / variant / "offline_summary.json").read_text())
            self.assertIs(data["meta"]["native_available"], expect_native)
            self.assertEqual(data["meta"]["cpu"], "Intel(R) Xeon(R) 6973P-C")
            self.assertEqual(data["anomaly_interception"]["summary"]["all_24_cases_agentbuf"]["intercepted"], 24)
            self.assertEqual(data["anomaly_interception"]["summary"]["data_schema_16_cases"]["inline_json"]["intercepted"], 2)

        summary = json.loads((abl_dir / "micro-ablation/summary.json").read_text())
        self.assertEqual(summary["meta"]["cpu"], "Intel(R) Xeon(R) 6973P-C")
        self.assertEqual(summary["meta"]["modes"], ["pure", "auto", "resident"])
        self.assertEqual(len(summary["stages"]), 21)

        cf_recorded = json.loads((REPORT_DIR / "cross-format/stability.json").read_text())
        self.assertEqual(
            cf_recorded["cross_format"],
            audit_jitter.audit_cross_format_dir(REPORT_DIR / "cross-format"),
        )
        abl_recorded = json.loads((abl_dir / "stability.json").read_text())
        self.assertEqual(abl_recorded["ablation"], audit_jitter.audit_ablation_dir(abl_dir))
        self.assertEqual(abl_recorded["warnings"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
