"""Check the optimization evidence without building a native module or requiring Git history."""

import csv
import hashlib
import json
import runpy
import subprocess
import sys
import unittest
from itertools import permutations
from pathlib import Path

from audit_release import audit

REPORTS = Path(__file__).resolve().parent / "reports"
PURE = REPORTS / "m4.2"
NATIVE = REPORTS / "m5"


class OptimizationTests(unittest.TestCase):
    def test_module_ablations(self):
        result = subprocess.run(
            [sys.executable, "-IB", PURE / "ablation.py"], check=True, stdout=subprocess.PIPE
        )
        self.assertEqual(len(result.stdout.splitlines()), 12)

    def test_installed_comparison(self):
        for name, version, wheel in (
            (
                "base",
                "0.1.0rc1",
                "d2169f464aa4a1e3b347aeb245a63c2a2c121521f2ccba4852a04947f541dbef",
            ),
            (
                "candidate",
                "0.1.0rc2.dev0",
                "a26ff25f65d46f9d440a64483a64b91ffa1415b99ad469aa4ef8cefb71055b8e",
            ),
        ):
            folder = PURE / "wheels" / name
            meta, _ = audit(folder / "first", folder / "repeat")
            self.assertEqual(meta.pop("agentbuf"), version)
            self.assertEqual(meta.pop("wheel_sha256"), wheel)
            if name == "base":
                environment = meta
            else:
                self.assertEqual(meta, environment)

    def test_native_ablations(self):
        meta = json.loads((NATIVE / "metadata.json").read_text())
        base = json.loads((PURE / "metadata.json").read_text())
        for key in ("cpu", "python", "platform"):
            self.assertEqual(meta[key], base[key])
        for name in ("evaluate.py", "probe.cpp"):
            self.assertEqual(
                meta["sources"].pop(name), hashlib.sha256((NATIVE / name).read_bytes()).hexdigest()
            )
        self.assertEqual(meta["sources"], base["sources"])
        samples = NATIVE / "samples.csv"
        self.assertEqual(meta["samples"], hashlib.sha256(samples.read_bytes()).hexdigest())
        with samples.open() as f:
            rows = iter(csv.DictReader(f))
            cases = runpy.run_path(str(NATIVE / "evaluate.py"))["CASES"]
            for case in cases:
                hashes = set()
                for i, order in enumerate(
                    list(permutations(("python", "raw", "normalized"))) * 2, 1
                ):
                    for encoder in order:
                        row = next(rows)
                        self.assertEqual(
                            (row["case"], int(row["round"]), row["encoder"]), (case, i, encoder)
                        )
                        self.assertGreater(int(row["pack_ns"]), 0)
                        self.assertRegex(row["sha256"], r"^[a-f0-9]{64}$")
                        hashes.add(row["sha256"])
                self.assertEqual(len(hashes), 1)
            self.assertIsNone(next(rows, None))
