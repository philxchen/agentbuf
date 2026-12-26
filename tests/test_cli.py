"""Tests for the python -m agentbuf inspect/verify CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agentbuf import dump_ref, publish

SCHEMA = (("utc", "q", "unix_s"), ("elapsed", "i", "ms"), ("ok", "b", "bool"))


class CLITests(unittest.TestCase):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "agentbuf", *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_inspect_and_verify_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ref = publish(root, "batch.bin", SCHEMA, [(1, 250, 1), (2, 100, 0)])
            ref_bytes = dump_ref(ref)
            ref_file = root / "ref.json"
            ref_file.write_bytes(ref_bytes)

            res = self._run_cli("inspect", str(root / "batch.bin"), "--ref", str(ref_file))
            self.assertEqual(res.returncode, 0, res.stderr)
            info = json.loads(res.stdout)
            self.assertEqual(info["magic"], "AGBUF001")
            self.assertEqual(info["file_bytes"], 40 + 2 * 13)
            self.assertTrue(info["verified"])
            self.assertEqual(info["reference"]["rows"], 2)

            v_res = self._run_cli(
                "verify",
                str(root),
                ref_bytes.decode("utf-8"),
                "--schema",
                json.dumps([list(c) for c in SCHEMA]),
            )
            self.assertEqual(v_res.returncode, 0, v_res.stderr)
            v_info = json.loads(v_res.stdout)
            self.assertTrue(v_info["verified"])
            self.assertEqual(v_info["rows"], 2)

    def test_verify_fails_closed_on_unit_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ref = publish(root, "batch.bin", SCHEMA, [(1, 250, 1)])
            bad_schema = [["utc", "q", "unix_s"], ["elapsed", "i", "us"], ["ok", "b", "bool"]]
            res = self._run_cli(
                "verify",
                str(root),
                dump_ref(ref).decode("utf-8"),
                "--schema",
                json.dumps(bad_schema),
            )
            self.assertNotEqual(res.returncode, 0)
            err = json.loads(res.stderr)
            self.assertEqual(err["code"], "schema_mismatch")

    def test_inspect_rejects_non_agbuf_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "not_agbuf.bin"
            bad.write_bytes(b"NOTAGBUF" + b"\x00" * 40)
            res = self._run_cli("inspect", str(bad))
            self.assertNotEqual(res.returncode, 0)
            err = json.loads(res.stderr)
            self.assertEqual(err["code"], "header_mismatch")


if __name__ == "__main__":
    unittest.main()
