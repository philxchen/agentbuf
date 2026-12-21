"""Smoke tests for the offline agent pipeline and system micro-ablation drivers."""

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import agent_ablation
import micro_ablation


class AblationDriverTests(unittest.TestCase):
    def test_context_footprint_and_anomalies(self):
        footprint = agent_ablation.measure_context_footprint(None)
        records = {r["rows"]: r for r in footprint["records"]}
        self.assertEqual(records[100]["agentbuf_payload_B"], 1740)
        self.assertEqual(records[100]["agentbuf_ref_B"], 205)
        self.assertEqual(records[1_000_000]["agentbuf_payload_B"], 17_000_040)
        self.assertEqual(records[1_000_000]["agentbuf_ref_B"], 222)
        self.assertGreater(records[100_000]["reduction_vs_csv_pct"], 99.9)

        anomalies = agent_ablation.measure_anomalies()
        summary = anomalies["summary"]
        self.assertEqual(summary["all_24_cases_agentbuf"]["intercepted"], 24)
        self.assertEqual(summary["all_24_cases_agentbuf"]["total"], 24)
        self.assertEqual(summary["data_schema_16_cases"]["agentbuf"]["rate_pct"], 100.0)
        self.assertEqual(summary["transport_limits_8_cases"]["agentbuf"]["rate_pct"], 100.0)
        self.assertLess(summary["data_schema_16_cases"]["inline_csv"]["rate_pct"], 30.0)
        self.assertLess(summary["data_schema_16_cases"]["inline_json"]["rate_pct"], 20.0)

    def test_micro_ablation_stage_worker(self):
        sys.path.insert(0, str(HERE.parent / "src"))
        res = micro_ablation._worker_stages("pure", "small", 100, 2)
        self.assertEqual(res["payload_B"], 1740)
        self.assertEqual(res["ref_B"], 205)
        self.assertGreater(res["pack_rows_total_ns"], 0)
        self.assertGreater(res["publish_total_ns"], 0)
        self.assertGreater(res["open_verified_warm_ns"], 0)
        self.assertEqual(micro_ablation._expected_elapsed_sum(100), 4950)


if __name__ == "__main__":
    unittest.main(verbosity=2)
