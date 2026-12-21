"""Audit tests for the archived AGBUF001 agent and system micro-ablation report."""

import hashlib
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import audit_jitter

REPORT_DIR = HERE / "reports/agbuf001-ablation"


class Agbuf001AblationReportTests(unittest.TestCase):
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

    def test_agent_ablation_invariants(self):
        for variant, expect_native in (("agent-ablation-pure", False), ("agent-ablation-native", True)):
            data = json.loads((REPORT_DIR / variant / "offline_summary.json").read_text())
            self.assertIs(data["meta"]["native_available"], expect_native)
            self.assertEqual(data["meta"]["python"], "CPython 3.14.3")
            records = {r["rows"]: r for r in data["context_footprint"]["records"]}
            self.assertEqual(records[10_000]["agentbuf_ref_B"], 207)
            self.assertGreater(records[10_000]["reduction_vs_csv_pct"], 99.89)
            self.assertEqual(records[1_000_000]["agentbuf_ref_B"], 222)
            self.assertEqual(records[1_000_000]["agentbuf_payload_B"], 17_000_040)
            self.assertGreater(records[1_000_000]["reduction_vs_csv_pct"], 99.99)

            anomalies = data["anomaly_interception"]["summary"]
            self.assertEqual(anomalies["all_24_cases_agentbuf"]["intercepted"], 24)
            self.assertEqual(anomalies["all_24_cases_agentbuf"]["total"], 24)
            self.assertEqual(anomalies["data_schema_16_cases"]["inline_csv"]["intercepted"], 3)
            self.assertEqual(anomalies["data_schema_16_cases"]["inline_json"]["intercepted"], 2)
            self.assertEqual(anomalies["transport_limits_8_cases"]["ref_json_naive"]["intercepted"], 2)

    def test_micro_ablation_and_stability_invariants(self):
        summary = json.loads((REPORT_DIR / "micro-ablation/summary.json").read_text())
        self.assertEqual(summary["meta"]["modes"], ["pure", "auto", "resident"])
        self.assertEqual(summary["meta"]["python"], "CPython 3.14.3")
        self.assertEqual(len(summary["stages"]), 21)

        by_stage = {(s["mode"], s["kind"], s["rows"], s["depth"]): s for s in summary["stages"]}
        auto_mixed = by_stage[("auto", "mixed", 100_000, 2)]
        pure_mixed = by_stage[("pure", "mixed", 100_000, 2)]
        self.assertLess(auto_mixed["verify_float_finite_ms"], 0.1)
        self.assertLess(auto_mixed["verify_float_finite_ms"], pure_mixed["verify_float_finite_ms"] / 10.0)
        self.assertLess(auto_mixed["encode_only_ms"], auto_mixed["pack_rows_total_ms"])
        self.assertLess(auto_mixed["encode_only_ms"] + auto_mixed["sha256_only_ms"], auto_mixed["publish_total_ms"])

        recorded = json.loads((REPORT_DIR / "stability.json").read_text())
        recomputed = audit_jitter.audit_ablation_dir(REPORT_DIR)
        self.assertEqual(recorded["ablation"], recomputed)
        self.assertEqual(recorded["warnings"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)