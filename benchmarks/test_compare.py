"""Regression checks for the AGBUF001 binary audit and comparison command."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from compare import ARCHIVE, audit, compare


class BinaryAuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        for name in ("metadata.json", "samples.csv", "medians.csv"):
            (self.run_dir / name).write_bytes((ARCHIVE / name).read_bytes())

    def rewrite(self, name, lines):
        # Simulate a faulty producer that also updated its checksums.
        file = self.run_dir / name
        file.write_text("\n".join(lines) + "\n")
        metadata = self.run_dir / "metadata.json"
        obj = json.loads(metadata.read_text())
        obj["files"][name] = hashlib.sha256(file.read_bytes()).hexdigest()
        metadata.write_text(json.dumps(obj))

    def test_archive(self):
        _, results = audit(ARCHIVE)
        self.assertEqual(len(results), 30)
        row = results["small", 100000, "agentbuf"]
        self.assertEqual((row["payload_B"], row["ref_B"]), (1700040, 208))

    def test_checksum(self):
        (self.run_dir / "samples.csv").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            audit(self.run_dir)

    def test_samples(self):
        name = "samples.csv"
        rows = (self.run_dir / name).read_text().splitlines()
        for changed, message in [(rows[:-1], "incomplete"), (rows + rows[1:2], "duplicate")]:
            self.rewrite(name, changed)
            with self.assertRaisesRegex(ValueError, message):
                audit(self.run_dir)

    def test_medians(self):
        name = "medians.csv"
        rows = (self.run_dir / name).read_text().splitlines()
        for value, message in [("NaN", "invalid metric"), ("9000", "wrong median")]:
            fields = rows[1].split(",")
            fields[rows[0].split(",").index("pack_ms")] = value
            rows[1] = ",".join(fields)
            self.rewrite(name, rows)
            with self.assertRaisesRegex(ValueError, message):
                audit(self.run_dir)

    def test_environment(self):
        file = self.run_dir / "metadata.json"
        meta = json.loads(file.read_text())
        meta["python"] = "other"
        file.write_text(json.dumps(meta))
        with self.assertRaisesRegex(ValueError, "python differs"):
            compare(self.run_dir)
