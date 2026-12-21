"""Unit tests for jitter telemetry, distribution summaries, and paired drift auditing."""

import csv
import gc
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import audit_jitter


class JitterAuditTests(unittest.TestCase):
    def test_distribution_stats_and_proc_stat_delta(self):
        st = audit_jitter.distribution_stats([10.0, 20.0, 30.0, 40.0, 50.0])
        self.assertEqual(st["n"], 5)
        self.assertEqual(st["median"], 30.0)
        self.assertEqual(st["p10"], 14.0)
        self.assertEqual(st["p90"], 46.0)
        self.assertEqual(st["iqr"], 20.0)
        self.assertAlmostEqual(st["iqr_pct"], 66.67, places=2)

        delta = audit_jitter.proc_stat_delta(
            {"timestamp_ns": 1_000_000_000, "total_ticks": 1000, "steal_ticks": 10},
            {"timestamp_ns": 3_000_000_000, "total_ticks": 2000, "steal_ticks": 60},
        )
        self.assertEqual(delta["steal_ticks"], 50)
        self.assertEqual(delta["total_ticks"], 1000)
        self.assertEqual(delta["steal_pct"], 5.0)
        self.assertEqual(delta["wall_s"], 2.0)

        with audit_jitter.pause_gc():
            self.assertFalse(gc.isenabled())
        self.assertTrue(gc.isenabled())

    def test_cross_format_and_ablation_auditor(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cf = root / "cross-format"
            for variant, mult in (("pure", 2.0), ("native", 1.0)):
                for series, bias in (("first", 1.0), ("repeat", 1.02)):
                    bdir = cf / f"binary-{variant}" / series
                    bdir.mkdir(parents=True)
                    with (bdir / "samples.csv").open("w", newline="") as f:
                        w = csv.writer(f)
                        w.writerow(
                            [
                                "run",
                                "case",
                                "rows",
                                "format",
                                "payload_B",
                                "ref_B",
                                "combined_B",
                                "pack_ms",
                                "verify_ms",
                                "sum_ms",
                                "expand_ms",
                                "read_sum_ms",
                                "pack_read_sum_ms",
                                "setup_rss_B",
                                "peak_rss_B",
                                "elapsed_sum",
                            ]
                        )
                        for r in range(1, 6):
                            p = 10.0 * mult * bias
                            w.writerow([r, "mixed", 100000, "agentbuf", 2500040, 220, 2500260, p, 1.0, 2.0, 5.0, 3.0, p + 3.0, 1000, 2000, 1])

                    hdir = cf / f"handoff-{variant}" / series
                    hdir.mkdir(parents=True)
                    with (hdir / "samples.csv").open("w", newline="") as f:
                        w = csv.writer(f)
                        w.writerow(["round", "format", "rows", "publish_ms", "verify_ms", "single_ms", "pair_ms", "wall_ms"])
                        for r in range(1, 6):
                            pub = 8.0 * mult * bias
                            w.writerow([r, "agentbuf", 1000000, pub, 1.0, 2.0, 3.0, pub + 20.0])

            cf_rep = audit_jitter.audit_cross_format_dir(cf)
            self.assertEqual(len(cf_rep["paired_pure_vs_native"]["binary"]), 1)
            self.assertEqual(cf_rep["paired_pure_vs_native"]["binary"][0]["pack_speedup_x"], 2.0)
            self.assertEqual(cf_rep["paired_pure_vs_native"]["handoff"][0]["publish_speedup_x"], 2.0)

            abl = root / "ablation"
            (abl / "micro-ablation").mkdir(parents=True)
            (abl / "micro-ablation" / "summary.json").write_text(
                json.dumps(
                    {
                        "meta": {
                            "cpu": "TestCPU",
                            "pinned_cpu": 0,
                            "warmup_rounds": 1,
                            "host_stability": {"stages": {"steal_pct": 0.1}},
                        },
                        "stages": [
                            {
                                "mode": "pure",
                                "kind": "small",
                                "rows": 100,
                                "depth": 2,
                                "iqr_pct": {"pack_rows_total_ms": 2.5},
                            }
                        ],
                    }
                )
            )
            abl_rep = audit_jitter.audit_ablation_dir(abl)
            self.assertEqual(abl_rep["micro_ablation"]["stage_iqrs"][0]["pack_iqr_pct"], 2.5)

            stat_path = root / "host_stat.json"
            subprocess.run(
                [sys.executable, "-B", str(HERE / "audit_jitter.py"), "--record-host-stat", str(stat_path)],
                check=True,
            )
            self.assertTrue(json.loads(stat_path.read_text())["cpu"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
