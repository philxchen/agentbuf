"""Smoke tests for benchmarks/mcp_handoff.py."""

import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
SRC = HERE.parent / "src"

import mcp_handoff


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
