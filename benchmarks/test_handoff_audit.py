"""Reject incomplete or inconsistent handoff measurements even after CSV hashes are refreshed."""

import json
import tempfile
import unittest
from pathlib import Path

from audit_handoff import ARCHIVE, audit, digest, sources


class HandoffAuditTests(unittest.TestCase):
    def test_archives(self):
        first, rows = audit(ARCHIVE)
        repeat, rerun = audit(ARCHIVE.with_name("repeat"))
        for key in ("revision", "platform", "cpu", "python", "packages"):
            self.assertEqual(first[key], repeat[key])
        self.assertEqual(len(rows), 20)
        for case in rows:
            for key in ("payload_B", "ref_B", "sha256"):
                self.assertEqual(rows[case][0][key], rerun[case][0][key])

    def test_bad_evidence(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("samples.csv", "medians.csv"):
            (tmp / name).write_bytes((ARCHIVE / name).read_bytes())
        meta = json.loads((ARCHIVE / "metadata.json").read_text())
        # Synthetic reproductions must pass the live source check before the CSV checks.
        meta["sources"] = sources()
        for table, key, value, reason in (
            ("samples.csv", "round", "2", "trial order"),
            ("samples.csv", "elapsed_sum", "1", "wrong sums"),
            ("samples.csv", "single_ms", "NaN", "invalid time"),
            ("samples.csv", "wall_ms", "0.0001", "wall time"),
            ("medians.csv", "consumer_rss_B", "1", "wrong median"),
        ):
            with self.subTest(key=key):
                lines = (ARCHIVE / table).read_text().splitlines()
                row = lines[1].split(",")
                row[lines[0].split(",").index(key)] = value
                lines[1] = ",".join(row)
                path = tmp / table
                path.write_text("\n".join(lines) + "\n")
                meta["files"][table] = digest(path)
                (tmp / "metadata.json").write_text(json.dumps(meta))
                with self.assertRaisesRegex(ValueError, reason):
                    audit(tmp)
                path.write_bytes((ARCHIVE / table).read_bytes())
                meta["files"][table] = digest(path)

    def test_reproduction_must_match_checkout(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        meta = json.loads((ARCHIVE / "metadata.json").read_text())
        meta["sources"] = sources()
        meta["sources"]["src/agentbuf/codec.py"] = "0" * 64
        (tmp / "metadata.json").write_text(json.dumps(meta))
        with self.assertRaisesRegex(ValueError, "source fingerprint"):
            audit(tmp)
