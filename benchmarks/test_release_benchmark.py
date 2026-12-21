"""Check wheel residency sample validation, cache invariants, and pooled medians."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from audit_release import audit, check_manifest, check_samples
from release import CASES, HERE, summarize


def _synthetic_samples(page_size=4096):
    ref_sizes = {"small": 205, "limit": 208}
    samples = []
    for i in range(5):
        reads = ("cold", "warm") if i % 2 == 0 else ("warm", "cold")
        for mode in ("small", "limit", "file", *reads):
            n, expected, _ = CASES.get(mode, CASES["file"])
            payload_b = 40 + n * 17
            row = {
                "mode": mode,
                "rows": n,
                "payload_B": payload_b,
                "ref_B": ref_sizes.get(mode, 222),
                "peak_B": 40_000_000 + i * 1000,
            }
            if mode in CASES:
                row["pack_ns"] = 100_000 + n + i * 10
            if mode != "file":
                row.update(
                    verify_ns=50_000 + n + i * 10,
                    sum_ns=20_000 + n + i * 10,
                    before_expand_B=30_000_000,
                    expand_ns=15_000 + n + i * 10,
                    elapsed_sum=expected,
                )
            if mode in ("cold", "warm"):
                pages = (payload_b + page_size - 1) // page_size
                row.update(pages=pages, resident=0 if mode == "cold" else pages)
            samples.append(row)
    return samples


class ReleaseBenchmarkTests(unittest.TestCase):
    def test_synthetic_paired_audit(self):
        page_size = 4096
        samples = _synthetic_samples(page_size)
        medians = summarize(samples)
        self.assertEqual(medians["cold"]["pages"], 4151)
        self.assertEqual(medians["warm"]["resident"], 4151)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            script_sha = hashlib.sha256(HERE.read_bytes()).hexdigest()
            manifest = []
            for label, ts in (
                ("first", "2026-12-21T10:00:00+00:00"),
                ("repeat", "2026-12-21T10:01:00+00:00"),
            ):
                folder = root / label
                folder.mkdir()
                meta = {
                    "started_utc": ts,
                    "cpu": "TestCPU",
                    "platform": "Linux-test",
                    "python": "3.14.3",
                    "agentbuf": "0.1.0rc2.dev0",
                    "page_B": page_size,
                    "wheel_sha256": "a" * 64,
                    "script_sha256": script_sha,
                }
                (folder / "metadata.json").write_text(json.dumps(meta))
                (folder / "samples.json").write_text(json.dumps(samples))
                (folder / "medians.json").write_text(json.dumps(medians))
                for name in ("medians", "metadata", "samples"):
                    rel = f"{label}/{name}.json"
                    digest = hashlib.sha256((folder / f"{name}.json").read_bytes()).hexdigest()
                    manifest.append(f"{digest}  {rel}")
            (root / "SHA256SUMS").write_text("\n".join(manifest) + "\n")
            check_manifest(root)
            _, pooled = audit(root / "first", root / "repeat")
            self.assertEqual(pooled["small"]["payload_B"], 1740)
            self.assertEqual(pooled["limit"]["payload_B"], 8388605)
            self.assertEqual(pooled["file"]["payload_B"], 17000040)

            (root / "first/samples.json").write_text("[]")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                check_manifest(root)

    def test_sample_invariants(self):
        rows = _synthetic_samples()
        with self.assertRaisesRegex(ValueError, "trial order"):
            check_samples([rows[1], rows[0], *rows[2:]], 4096)
        for change, error in (({"pages": 1}, "page count"), ({"peak_B": 1}, "peak RSS")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, error):
                check_samples([*rows[:3], rows[3] | change, *rows[4:]], 4096)
        with self.assertRaises(ValueError):
            summarize(rows[:-1])
        for change in ({"resident": 1}, {"elapsed_sum": 0}, {"verify_ns": -1}, {"ref_B": 42}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                summarize([*rows[:3], rows[3] | change, *rows[4:]])
