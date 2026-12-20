"""Check the first-call measurements without compiling the native probe."""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "benchmarks/reports/m5.1-first-call"


def run_script(path, *, check=True):
    return subprocess.run(
        [sys.executable, "-B", path], cwd=ROOT, text=True, capture_output=True, check=check
    )


class FirstCallTests(unittest.TestCase):
    def test_archive(self):
        result = run_script(ARCHIVE / "summarize.py")
        self.assertEqual(result.stdout, (ARCHIVE / "summary.txt").read_text())
        self.assertIn("lean m5 -65.09 56 / 56", result.stdout)
        self.assertIn("lean m5 0.43 26 / 56", result.stdout)

    def test_digest_grammar(self):
        result = run_script(ARCHIVE / "check_hex.py")
        self.assertEqual(result.stdout.strip(), "same accepted values on 56848 inputs")

    def test_measured_sources(self):
        # Restore the exact drivers in a disposable directory. No restored code runs.
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("diagnose.py", "sweep.py", "check_hex.py"):
            shutil.copyfile(ARCHIVE / name, folder / name)

        def digest(name):
            return hashlib.sha256((folder / name).read_bytes()).hexdigest()

        for patch, suffix in (("measured.patch", "-final"), ("initial.patch", "")):
            subprocess.run(
                ["git", "apply", "--unidiff-zero", ARCHIVE / patch], cwd=folder, check=True
            )
            for host in ("linux", "mac"):
                meta = json.loads((ARCHIVE / (host + suffix) / "metadata.json").read_text())
                self.assertEqual(digest("diagnose.py"), meta["sources"]["diagnose.py"])
        self.assertEqual(
            digest("sweep.py"), "b0a721ee08bc9634ddf25c8aba11b26dfe517ba7135b773392c6b2f3c44db691"
        )
        self.assertEqual(
            digest("check_hex.py"),
            "809423e0a1286073513b7610c133c6699116c61a2f55a63241fad27470490a3a",
        )

    def test_rejects_modified_sample(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "archive"
        shutil.copytree(ARCHIVE, folder)
        sample = folder / "linux-final/raw.csv"
        sample.write_text(sample.read_text().replace("192378", "192379", 1))
        result = run_script(folder / "summarize.py", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("archive checksum mismatch", result.stderr)
