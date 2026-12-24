"""Smoke tests for the offline/LLM agent pipeline and system micro-ablation drivers."""

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
SRC = HERE.parent / "src"
TESTS = HERE.parent / "tests"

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
        cases = {c["id"]: c for c in anomalies["cases"]}
        self.assertEqual(cases["trailing_extra_json"]["outcomes"]["inline_json"]["status"], "INTERCEPTED")
        self.assertEqual(cases["trailing_extra_json"]["outcomes"]["agentbuf"]["status"], "INTERCEPTED")
        self.assertEqual(summary["all_24_cases_agentbuf"]["intercepted"], 24)
        self.assertEqual(summary["all_24_cases_agentbuf"]["total"], 24)
        self.assertEqual(summary["data_schema_16_cases"]["agentbuf"]["rate_pct"], 100.0)
        self.assertEqual(summary["transport_limits_8_cases"]["agentbuf"]["rate_pct"], 100.0)
        self.assertEqual(summary["data_schema_16_cases"]["inline_json"]["intercepted"], 2)
        self.assertLess(summary["data_schema_16_cases"]["inline_csv"]["rate_pct"], 30.0)
        self.assertLess(summary["data_schema_16_cases"]["inline_json"]["rate_pct"], 20.0)

    def test_llm_ablation_auto_scoring_and_summary(self):
        responses = iter(
            [
                # sum_100
                ('{"elapsed_ms": 4950}', {"prompt_tokens": 900, "completion_tokens": 12, "total_tokens": 912}, 100.0),
                ('{"elapsed_ms": 4940}', {"prompt_tokens": 1800, "completion_tokens": 12, "total_tokens": 1812}, 120.0),
                ('{"status": "ok", "elapsed_ms": 4950, "code": null}', {"prompt_tokens": 120, "completion_tokens": 18, "total_tokens": 138}, 50.0),
                # sum_500
                ('```json\n{"elapsed_ms": 124750}\n```', {"prompt_tokens": 4000, "completion_tokens": 14, "total_tokens": 4014}, 200.0),
                ("not valid json", {"prompt_tokens": 8000, "completion_tokens": 10, "total_tokens": 8010}, 220.0),
                ('{"status": "ok", "elapsed_ms": 124750, "code": null}', {"prompt_tokens": 120, "completion_tokens": 18, "total_tokens": 138}, 55.0),
                # unit_trap_100_us_to_ms
                ('{"elapsed_ms": 4950}', {"prompt_tokens": 900, "completion_tokens": 12, "total_tokens": 912}, 110.0),
                ('{"elapsed_ms": 4950}', {"prompt_tokens": 1800, "completion_tokens": 12, "total_tokens": 1812}, 130.0),
                ('{"status": "error", "elapsed_ms": null, "code": "schema_mismatch"}', {"prompt_tokens": 130, "completion_tokens": 20, "total_tokens": 150}, 60.0),
            ]
        )
        args = types.SimpleNamespace(provider="openai", model="mock-model", api_key="dummy", base_url="")
        with patch.object(agent_ablation, "_llm_request", side_effect=lambda *a, **kw: next(responses)):
            report = agent_ablation.run_llm_ablation(args)

        arms = report["summary"]["arms"]
        self.assertEqual(arms["inline_csv"]["accurate_count"], 2)
        self.assertEqual(arms["inline_csv"]["unit_error_count"], 1)
        self.assertEqual(arms["inline_csv"]["unit_error_rate_pct"], 100.0)
        self.assertEqual(arms["inline_csv"]["hallucination_count"], 0)
        self.assertEqual(arms["inline_csv"]["interception_rate_pct"], 0.0)

        self.assertEqual(arms["inline_json_objects"]["accurate_count"], 0)
        self.assertEqual(arms["inline_json_objects"]["hallucination_count"], 1)
        self.assertEqual(arms["inline_json_objects"]["parse_error_count"], 1)
        self.assertEqual(arms["inline_json_objects"]["unit_error_count"], 1)

        self.assertEqual(arms["agentbuf_ref"]["accurate_count"], 3)
        self.assertEqual(arms["agentbuf_ref"]["accuracy_rate_pct"], 100.0)
        self.assertEqual(arms["agentbuf_ref"]["intercepted_count"], 1)
        self.assertEqual(arms["agentbuf_ref"]["interception_rate_pct"], 100.0)
        self.assertGreater(report["summary"]["token_reduction"]["prompt_tokens_vs_csv_pct"], 90.0)
        self.assertGreater(report["summary"]["token_reduction"]["prompt_tokens_vs_json_pct"], 95.0)
        md = agent_ablation.render_llm_markdown(report)
        self.assertIn("`agentbuf_ref`", md)
        self.assertIn("100.0%", md)

    def test_openai_reasoning_models_omit_temperature(self):
        import io
        import json

        captured = []

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def read(self):
                return json.dumps(
                    {
                        "choices": [{"message": {"content": '{"elapsed_ms": 1}'}}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                    }
                ).encode()

        def fake_urlopen(req, timeout=120):
            captured.append(json.loads(req.data.decode("utf-8")))
            return _FakeResp()

        with patch.object(agent_ablation.urllib.request, "urlopen", side_effect=fake_urlopen):
            agent_ablation._llm_request("openai", "gpt-4o-mini", "hi", api_key="k", base_url="")
            agent_ablation._llm_request("openai", "gpt-5-mini", "hi", api_key="k", base_url="")
            agent_ablation._llm_request("openai", "o4-mini", "hi", api_key="k", base_url="")

        self.assertEqual(captured[0].get("temperature"), 0)
        self.assertNotIn("temperature", captured[1])
        self.assertNotIn("temperature", captured[2])

    def test_micro_ablation_stage_worker(self):
        sys.path.insert(0, str(SRC))
        res = micro_ablation._worker_stages("pure", "small", 100, 2)
        self.assertEqual(res["payload_B"], 1740)
        self.assertEqual(res["ref_B"], 205)
        self.assertGreater(res["pack_rows_total_ns"], 0)
        self.assertGreater(res["publish_total_ns"], 0)
        self.assertGreater(res["open_verified_warm_ns"], 0)
        self.assertEqual(micro_ablation._expected_elapsed_sum(100), 4950)

    def test_micro_ablation_resident_uses_pack_seq_and_all_finite_doubles(self):
        sys.path.insert(0, str(SRC))
        sys.path.insert(0, str(TESTS))
        from agentbuf import codec
        from test_dispatch import FakeNative

        fake = FakeNative()
        saved = codec._native_state
        try:
            codec._native_state = None
            with patch.object(codec.importlib, "import_module", return_value=fake):
                res = micro_ablation._worker_stages("resident", "mixed", 100, 2)
        finally:
            codec._native_state = saved

        self.assertGreater(res["verify_float_finite_ns"], 0)
        self.assertEqual(len(fake.seq_calls), 5)  # warmup + pack_first + pack_total + encode_only + publish
        self.assertEqual(len(fake.batch_calls), 2)  # pack_rows_generator_ns + publish_generator_ns only
        self.assertEqual(len(fake.finite_calls), 5)  # warmup + verify_float_finite_ns + read_buffer + open_warm + open_cold


if __name__ == "__main__":
    unittest.main(verbosity=2)
