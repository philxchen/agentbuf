"""Exercise the example programs as separate interpreters with byte streams."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from vectors import DATA, FILE_WIRE, ROWS, SHA, TIMING_SHA, US_SHA

from agentbuf import dump_ref, open_verified, parse_ref

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "batches").mkdir()
        self.target = self.root / "batches/demo.bin"

    def invoke(self, script, *args, wire=b""):
        return subprocess.run(
            [sys.executable, "-B", EXAMPLES / script, "--root", self.root, *args],
            check=False,
            input=wire,
            capture_output=True,
            timeout=30,
        )

    def success(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        return result.stdout

    def rejected(self, result, error):
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, error + b"\n")

    def test_demo_and_publish_conflict(self):
        wire = self.success(self.invoke("producer.py"))
        self.assertEqual(wire, FILE_WIRE)
        self.assertEqual(self.target.read_bytes(), DATA)
        summary = self.success(self.invoke("consumer.py", wire=wire))
        self.assertEqual(summary, b"2 rows, 59 ms\n")
        self.rejected(self.invoke("producer.py"), b"FileExistsError")
        self.assertEqual(self.target.read_bytes(), DATA)

    def test_tampered_record(self):
        # Flip one bit of the first ID. The reported total would still be 59.
        self.target.write_bytes(DATA[:40] + bytes([DATA[40] ^ 1]) + DATA[41:])
        self.rejected(self.invoke("consumer.py", wire=FILE_WIRE), b"digest_mismatch")

    def test_changed_unit_with_matching_digest(self):
        expected = (("id", "q", "index"), ("ms", "i", "us"), ("score", "d", "ratio"))
        us_header = b"AGBUF001" + hashlib.sha256(
            json.dumps(expected, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).digest()
        data = us_header + DATA[40:]
        self.assertEqual(hashlib.sha256(data).hexdigest(), US_SHA)
        self.target.write_bytes(data)
        wire = FILE_WIRE.replace(b'"i","ms"', b'"i","us"').replace(SHA.encode(), US_SHA.encode())
        # Positive control: the exact same file and message are valid for a us task.
        with open_verified(self.root, wire, expected_schema=expected) as batch:
            self.assertEqual(list(batch), ROWS)
        self.rejected(self.invoke("consumer.py", wire=wire), b"schema_mismatch")

    def test_wrong_row_count(self):
        self.target.write_bytes(DATA)
        wrong = FILE_WIRE.replace(b'"rows":2', b'"rows":3')
        self.rejected(self.invoke("consumer.py", wire=wrong), b"size_mismatch")

    def test_valid_but_incomplete_delivery(self):
        # A sender could reissue a consistent reference for only the first row.
        data = DATA[:-20]
        self.target.write_bytes(data)
        wire = FILE_WIRE.replace(b'"rows":2', b'"rows":1').replace(
            SHA.encode(), hashlib.sha256(data).hexdigest().encode()
        )
        self.rejected(self.invoke("consumer.py", wire=wire), b"unexpected_row_count")

    def test_one_bounded_reference_and_local_settings(self):
        self.rejected(self.invoke("consumer.py", wire=FILE_WIRE), b"FileNotFoundError")
        self.target.write_bytes(DATA)
        self.rejected(self.invoke("consumer.py", "--million", wire=FILE_WIRE), b"schema_mismatch")
        for wire, error in (
            (FILE_WIRE + b"\n" + FILE_WIRE, b"invalid_json"),
            (FILE_WIRE.replace(b'"rows":', b'"rows":2,"rows":'), b"duplicate_json_key"),
            (FILE_WIRE.ljust(131_073), b"reference_too_large"),
        ):
            with self.subTest(error=error):
                self.rejected(self.invoke("consumer.py", wire=wire), error)
        self.assertEqual(
            self.success(self.invoke("consumer.py", wire=FILE_WIRE.ljust(131_072))),
            b"2 rows, 59 ms\n",
        )

    def test_million_rows_summary_only(self):
        (self.root / "runs").mkdir()
        wire = self.success(self.invoke("producer.py", "--million"))
        ref = parse_ref(wire)
        self.assertEqual(wire, dump_ref(ref))
        self.assertEqual((ref.path, ref.rows), ("runs/timing.bin", 1_000_000))
        self.assertEqual(ref.sha256, TIMING_SHA)
        self.assertEqual(len(wire), 222)
        self.assertEqual((self.root / ref.path).stat().st_size, 17_000_040)
        summary = self.success(self.invoke("consumer.py", "--million", wire=wire))
        self.assertEqual(summary, b"1000000 rows, sum(elapsed)=249500000 ms, sum(ok)=500000\n")

    def test_mcp_two_tool_handoff_and_unit_interception(self):
        ok_run = self.invoke("mcp_tools.py", "--rows", "1000")
        self.assertEqual(ok_run.returncode, 0, ok_run.stderr)
        payload = json.loads(ok_run.stdout)
        self.assertEqual(payload["rows"], 1000)
        self.assertEqual(payload["shared_binary_B"], 40 + 17 * 1000)
        self.assertLess(payload["context_reference_B"], 250)
        self.assertGreater(payload["context_reduction_pct"], 99.0)
        self.assertFalse(payload["consumer_result"]["isError"])
        summary = json.loads(payload["consumer_result"]["content"][0]["text"])
        self.assertEqual(summary["rows"], 1000)
        self.assertEqual(summary["total_elapsed_ms"], 249500)
        self.assertEqual(summary["ok_count"], 500)

        bad_root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tampered = subprocess.run(
            [
                sys.executable,
                "-B",
                EXAMPLES / "mcp_tools.py",
                "--root",
                bad_root,
                "--rows",
                "100",
                "--tamper-unit",
            ],
            check=False,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(tampered.returncode, 1)
        bad_payload = json.loads(tampered.stdout)
        self.assertTrue(bad_payload["consumer_result"]["isError"])
        self.assertEqual(
            bad_payload["consumer_result"]["content"][0]["text"],
            "verification_failed:schema_mismatch",
        )
