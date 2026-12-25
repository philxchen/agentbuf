"""Smoke tests for benchmarks/mcp_handoff.py and audit tests for archived Linux MCP report."""

import hashlib
import json
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
SRC = HERE.parent / "src"

import mcp_handoff

REPORT_DIR = HERE / "reports/agbuf001-linux-mcp"


class MCPHandoffBenchmarkTests(unittest.TestCase):
    def test_small_scale_resident_vs_cold_mcp_benchmark(self):
        saved = os.environ.get("PYTHONPATH")
        os.environ["PYTHONPATH"] = str(SRC) if not saved else f"{SRC}{os.pathsep}{saved}"
        try:
            report = mcp_handoff.run_benchmark(
                scales=(100,),
                rounds=1,
                warmup_rounds=0,
                sync=False,
                preload_native=False,
                cpu="test-cpu",
            )
        finally:
            if saved is None:
                os.environ.pop("PYTHONPATH", None)
            else:
                os.environ["PYTHONPATH"] = saved

        self.assertEqual(len(report["comparisons"]), 1)
        row = report["comparisons"][0]
        self.assertEqual(row["rows"], 100)
        self.assertEqual(row["payload_B"], 40 + 17 * 100)
        self.assertLess(row["ref_B"], 260)
        self.assertGreater(row["cold_wall_ms"], 0)
        self.assertGreater(row["resident_wall_ms"], 0)
        md = mcp_handoff.render_markdown(report)
        self.assertIn("Resident Stdio MCP Server vs Cold Subprocess Handoff", md)


class Agbuf001LinuxMcpReportTests(unittest.TestCase):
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

    def test_archived_mcp_invariants(self):
        for name, expect_native, expect_sync in (
            ("pure-nosync", False, False),
            ("native-sync", True, True),
            ("native-nosync", True, False),
        ):
            data = json.loads((REPORT_DIR / name / "summary.json").read_text(encoding="utf-8"))
            meta = data["meta"]
            self.assertEqual(meta["cpu"], "AMD EPYC 7763 64-Core Processor")
            self.assertEqual(meta["python"], "CPython 3.14.3")
            self.assertIs(meta["native_available"], expect_native)
            self.assertIs(meta["sync"], expect_sync)
            self.assertEqual(meta["host_stability"]["steal_pct"], 0.0)
            self.assertEqual(len(data["comparisons"]), 4)
            for row in data["comparisons"]:
                self.assertGreater(row["resident_speedup_x"], 1.0)
                self.assertLess(row["ref_B"], 260)


if __name__ == "__main__":
    unittest.main(verbosity=2)
