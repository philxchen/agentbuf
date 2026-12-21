"""Audit tests for AGBUF001 cross-format benchmark archives and pooled medians."""

import csv
import hashlib
import sys
import unittest
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import audit_handoff
import compare

REPORT_DIR = HERE / "reports/agbuf001-cross-format"
BINARY_SERIES = (
    "binary-pure/first",
    "binary-pure/repeat",
    "binary-native/first",
    "binary-native/repeat",
)
HANDOFF_SERIES = (
    "handoff-pure/first",
    "handoff-pure/repeat",
    "handoff-native/first",
    "handoff-native/repeat",
)


class Agbuf001CrossFormatTests(unittest.TestCase):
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

    def test_binary_series_and_pooled_medians(self):
        samples_by_mode = {"pure": [], "native": []}
        for rel in BINARY_SERIES:
            folder = REPORT_DIR / rel
            meta, _ = compare.audit(folder)
            self.assertEqual(meta["python"], "CPython 3.14.3")
            mode = "pure" if rel.startswith("binary-pure") else "native"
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
        self.assertEqual(int(by_key["pure", "small", 100000, "agentbuf"]["payload_B"]), 1700040)
        self.assertEqual(int(by_key["pure", "small", 100000, "agentbuf"]["ref_B"]), 208)
        self.assertLess(
            float(by_key["native", "small", 100000, "agentbuf"]["pack_ms"]),
            float(by_key["pure", "small", 100000, "agentbuf"]["pack_ms"]),
        )
        self.assertLess(
            float(by_key["native", "mixed", 100000, "agentbuf"]["pack_ms"]),
            float(by_key["pure", "mixed", 100000, "agentbuf"]["pack_ms"]),
        )

    def test_handoff_series_and_pooled_medians(self):
        samples_by_mode = {"pure": [], "native": []}
        for rel in HANDOFF_SERIES:
            folder = REPORT_DIR / rel
            meta, _ = audit_handoff.audit(folder)
            self.assertEqual(meta["python"], "CPython 3.14.3")
            mode = "pure" if rel.startswith("handoff-pure") else "native"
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
        self.assertEqual(int(by_key["pure", "agentbuf", 1000000]["payload_B"]), 17000040)
        self.assertEqual(int(by_key["pure", "agentbuf", 1000000]["ref_B"]), 222)
        self.assertLess(
            float(by_key["native", "agentbuf", 1000000]["publish_ms"]),
            float(by_key["pure", "agentbuf", 1000000]["publish_ms"]),
        )
        self.assertLess(
            float(by_key["native", "agentbuf", 1000000]["wall_ms"]),
            float(by_key["pure", "agentbuf", 1000000]["wall_ms"]),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
