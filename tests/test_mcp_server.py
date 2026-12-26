"""End-to-end two-process stdio integration tests for examples/mcp_server.py."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from agentbuf import open_verified, parse_ref

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
TELEMETRY_SCHEMA = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "ms"),
    ("ok", "b", "bool"),
)


class _MCPStdioClient:
    """Minimal pure-stdlib JSON-RPC 2.0 client over a resident child's stdio pipes."""

    def __init__(self, *server_args: str) -> None:
        self._proc = subprocess.Popen(
            [sys.executable, "-B", str(EXAMPLES / "mcp_server.py"), *server_args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._next_id = 1

    def __enter__(self) -> _MCPStdioClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def send_raw(self, raw_line: bytes) -> dict[str, Any]:
        assert self._proc.stdin is not None and self._proc.stdout is not None
        self._proc.stdin.write(raw_line)
        self._proc.stdin.flush()
        reply = self._proc.stdout.readline()
        if not reply:
            raise AssertionError("MCP server closed stdout unexpectedly")
        return json.loads(reply.decode("utf-8"))

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        assert self._proc.stdin is not None
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._proc.stdin.write(json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n")
        self._proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        resp = self.send_raw(json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n")
        if resp.get("id") != req_id:
            raise AssertionError(f"Mismatched JSON-RPC id: expected {req_id}, got {resp!r}")
        return resp

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        resp = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        if "result" not in resp:
            raise AssertionError(f"Expected tool result, got {resp!r}")
        return resp["result"]

    def close(self) -> tuple[int, bytes]:
        if self._proc.stdin is not None and not self._proc.stdin.closed:
            self._proc.stdin.close()
        stderr = (
            self._proc.stderr.read()
            if (self._proc.stderr is not None and not self._proc.stderr.closed)
            else b""
        )
        if self._proc.stdout is not None and not self._proc.stdout.closed:
            self._proc.stdout.close()
        if self._proc.stderr is not None and not self._proc.stderr.closed:
            self._proc.stderr.close()
        rc = self._proc.wait(timeout=15)
        return rc, stderr


class MCPServerTests(unittest.TestCase):
    def test_full_lifecycle_chained_pipeline_and_multi_turn_reuse(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with _MCPStdioClient("--root", str(root)) as client:
                init = client.request(
                    "initialize",
                    {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "test-client", "version": "1.0"},
                    },
                )
                self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
                self.assertEqual(init["result"]["serverInfo"]["name"], "agentbuf-mcp")
                self.assertIn("Reference", init["result"]["instructions"])

                # Notification must not emit a response.
                client.notify("notifications/initialized")
                self.assertEqual(client.request("ping")["result"], {})

                tools = client.request("tools/list")["result"]["tools"]
                tool_names = {t["name"] for t in tools}
                self.assertEqual(
                    tool_names,
                    {
                        "collect_telemetry",
                        "filter_telemetry",
                        "summarize_telemetry",
                        "inspect_workspace",
                        "prune_workspace",
                    },
                )

                # Step 1: Collect 10,000 rows -> only compact Reference crosses stdio.
                c_res = client.call_tool("collect_telemetry", {"rows": 10_000})
                self.assertFalse(c_res["isError"])
                ref_text = c_res["content"][0]["text"]
                self.assertLess(len(ref_text.encode("utf-8")), 260)
                parsed_ref = parse_ref(ref_text)
                self.assertEqual(parsed_ref.rows, 10_000)
                bin_path = root / parsed_ref.path  # type: ignore[operator]
                self.assertEqual(bin_path.stat().st_size, 40 + 17 * 10_000)
                self.assertEqual(stat.S_IMODE(bin_path.stat().st_mode), 0o400)

                # Step 2: Filter to elapsed >= 250 and ok == 1 -> derived immutable Reference.
                f_res = client.call_tool(
                    "filter_telemetry",
                    {"reference": ref_text, "min_elapsed_ms": 250, "only_ok": True},
                )
                self.assertFalse(f_res["isError"])
                filtered_ref_text = f_res["content"][0]["text"]
                filtered_ref = parse_ref(filtered_ref_text)
                # For i in 0..9999: i%500 >= 250 and i%2 == 1 -> 125 rows per 500 = 2500 rows.
                self.assertEqual(filtered_ref.rows, 2_500)

                # Step 3: Summarize full & sliced derived batch over read-only mmap.
                s_res = client.call_tool("summarize_telemetry", {"reference": filtered_ref_text})
                self.assertFalse(s_res["isError"])
                summary = json.loads(s_res["content"][0]["text"])
                self.assertEqual(summary["rows"], 2_500)
                self.assertEqual(summary["selected_rows"], 2_500)
                self.assertEqual(summary["ok_count"], 2_500)
                self.assertEqual(summary["min_elapsed_ms"], 251)
                self.assertEqual(summary["max_elapsed_ms"], 499)
                self.assertEqual(summary["sha256_prefix"], filtered_ref.sha256[:16])

                slice_res = client.call_tool(
                    "summarize_telemetry",
                    {"reference": filtered_ref_text, "start": 0, "stop": 10},
                )
                self.assertFalse(slice_res["isError"])
                slice_summary = json.loads(slice_res["content"][0]["text"])
                self.assertEqual(slice_summary["selected_rows"], 10)
                self.assertEqual(slice_summary["min_elapsed_ms"], 251)
                self.assertEqual(slice_summary["max_elapsed_ms"], 269)

                # Multi-turn auto-named reuse must not collide with FileExistsError.
                for idx in range(5):
                    r = client.call_tool(
                        "collect_telemetry", {"rows": 100, "seed_offset": idx + 1}
                    )
                    self.assertFalse(r["isError"])

                ws = json.loads(client.call_tool("inspect_workspace")["content"][0]["text"])
                self.assertEqual(ws["committed_files"], 7)
                self.assertEqual(ws["orphan_temp_files"], 0)
                self.assertTrue(ws["sync"])

                # Prune workspace via MCP tool down to 2 files safely.
                pruned = json.loads(
                    client.call_tool("prune_workspace", {"max_files": 2})["content"][0]["text"]
                )
                self.assertEqual(pruned["removed_files"], 5)
                self.assertEqual(pruned["remaining_files"], 2)
                self.assertEqual(pruned["removed_orphans"], 0)

                rc, stderr = client.close()
                self.assertEqual(rc, 0)
                self.assertEqual(stderr, b"")

    def test_auto_retention_cap_and_sigbus_safe_mmap_during_prune(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with _MCPStdioClient("--root", str(root), "--no-sync", "--max-workspace-files", "2") as client:
                # Collect a >1 MiB batch (~1.7 MB) so open_verified uses mmap.
                big = client.call_tool("collect_telemetry", {"rows": 100_000, "batch_id": "big"})
                self.assertFalse(big["isError"])
                big_ref = parse_ref(big["content"][0]["text"])

                with open_verified(root, big_ref, expected_schema=TELEMETRY_SCHEMA) as batch:
                    # Publish 2 more batches -> auto-prune unlinks oldest ("big") while batch is mapped!
                    for idx in range(2):
                        r = client.call_tool("collect_telemetry", {"rows": 100, "seed_offset": idx + 1})
                        self.assertFalse(r["isError"])
                    ws = json.loads(client.call_tool("inspect_workspace")["content"][0]["text"])
                    self.assertEqual(ws["committed_files"], 2)
                    self.assertFalse((root / "runs/big.bin").exists())
                    # Open mmap batch still reads all 100,000 rows cleanly with zero SIGBUS.
                    self.assertEqual(len(batch), 100_000)
                    self.assertEqual(sum(batch.column("elapsed")), 24_950_000)

                rc, stderr = client.close()
                self.assertEqual(rc, 0)
                self.assertEqual(stderr, b"")

    def test_fail_closed_adversarial_inputs_and_server_resilience(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with _MCPStdioClient("--root", str(root), "--no-sync", "--no-preload") as client:
                # 1. Explicit batch_id collision -> FileExistsError, server stays alive.
                first = client.call_tool("collect_telemetry", {"rows": 50, "batch_id": "fixed"})
                self.assertFalse(first["isError"])
                ref_text = first["content"][0]["text"]
                dup = client.call_tool("collect_telemetry", {"rows": 50, "batch_id": "fixed"})
                self.assertTrue(dup["isError"])
                self.assertEqual(dup["content"][0]["text"], "publish_failed:FileExistsError")

                # 2. Unit shift (ms -> us) intercepted fail-closed.
                bad_unit = client.call_tool("collect_telemetry", {"rows": 50, "tamper_unit": True})
                self.assertFalse(bad_unit["isError"])
                us_ref = bad_unit["content"][0]["text"]
                rej_unit = client.call_tool("summarize_telemetry", {"reference": us_ref})
                self.assertTrue(rej_unit["isError"])
                self.assertEqual(
                    rej_unit["content"][0]["text"], "verification_failed:schema_mismatch"
                )

                # 3. Path traversal in batch_id rejected before touching filesystem.
                trav = client.call_tool("collect_telemetry", {"rows": 10, "batch_id": "../escape"})
                self.assertTrue(trav["isError"])
                self.assertEqual(
                    trav["content"][0]["text"], "verification_failed:invalid_path_component"
                )

                # 4. Duplicate JSON key in raw reference string rejected.
                dup_ref = ref_text.replace('"rows":50', '"rows":50,"rows":50')
                rej_dup = client.call_tool("summarize_telemetry", {"reference": dup_ref})
                self.assertTrue(rej_dup["isError"])
                self.assertEqual(
                    rej_dup["content"][0]["text"], "verification_failed:duplicate_json_key"
                )

                # 5. Tampered payload byte on disk rejected with digest_mismatch.
                parsed = parse_ref(ref_text)
                target = root / parsed.path  # type: ignore[operator]
                raw = bytearray(target.read_bytes())
                raw[40] ^= 0x01
                target.chmod(0o600)
                target.write_bytes(bytes(raw))
                target.chmod(0o400)
                rej_tamper = client.call_tool("summarize_telemetry", {"reference": ref_text})
                self.assertTrue(rej_tamper["isError"])
                self.assertEqual(
                    rej_tamper["content"][0]["text"], "verification_failed:digest_mismatch"
                )

                # 6. Boolean disguised as integer rejected fail-closed.
                bad_bool = client.call_tool("collect_telemetry", {"rows": True})
                self.assertTrue(bad_bool["isError"])
                self.assertIn("invalid_argument:", bad_bool["content"][0]["text"])

                # 7. Malformed JSON, oversized line, unknown method, unknown tool return JSON-RPC errors.
                parse_err = client.send_raw(b"{not-json\n")
                self.assertEqual(parse_err["error"]["code"], -32700)
                big_err = client.send_raw(b"{" + b" " * 300_000 + b"}\n")
                self.assertEqual(big_err["error"]["code"], -32600)
                method_err = client.request("nonexistent/method")
                self.assertEqual(method_err["error"]["code"], -32601)
                tool_err = client.request("tools/call", {"name": "missing_tool", "arguments": {}})
                self.assertEqual(tool_err["error"]["code"], -32602)

                # 8. Server is still healthy and reports sync=False + 0 orphans.
                ws = json.loads(client.call_tool("inspect_workspace")["content"][0]["text"])
                self.assertFalse(ws["sync"])
                self.assertEqual(ws["orphan_temp_files"], 0)
                rc, stderr = client.close()
                self.assertEqual(rc, 0)
                self.assertEqual(stderr, b"")

    def test_ephemeral_default_root_cleans_up_on_exit_and_sync_parity(self):
        # Verify default ephemeral mode (no --root) serves cleanly and exits 0.
        with _MCPStdioClient("--no-sync") as client:
            c = client.call_tool("collect_telemetry", {"rows": 250})
            self.assertFalse(c["isError"])
            s = client.call_tool("summarize_telemetry", {"reference": c["content"][0]["text"]})
            self.assertFalse(s["isError"])
            summary = json.loads(s["content"][0]["text"])
            self.assertEqual(summary["rows"], 250)
            self.assertEqual(summary["total_elapsed_ms"], 31_125)
            rc, stderr = client.close()
            self.assertEqual(rc, 0)
            self.assertEqual(stderr, b"")

        # Verify sync=True vs sync=False via MCP produce identical files & digests.
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            with _MCPStdioClient("--root", td1) as c1, _MCPStdioClient(
                "--root", td2, "--no-sync"
            ) as c2:
                r1 = parse_ref(
                    c1.call_tool("collect_telemetry", {"rows": 500, "batch_id": "same"})["content"][
                        0
                    ]["text"]
                )
                r2 = parse_ref(
                    c2.call_tool("collect_telemetry", {"rows": 500, "batch_id": "same"})["content"][
                        0
                    ]["text"]
                )
            self.assertEqual(r1.sha256, r2.sha256)
            with (
                open_verified(td1, r1, expected_schema=TELEMETRY_SCHEMA) as b1,
                open_verified(td2, r2, expected_schema=TELEMETRY_SCHEMA) as b2,
            ):
                self.assertEqual(b1.to_list(), b2.to_list())

    def test_structured_object_and_resident_handle_references(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with _MCPStdioClient("--root", str(root), "--no-sync", "--no-preload") as client:
                # Verify schema advertises string|object reference.
                tools = {t["name"]: t for t in client.request("tools/list")["result"]["tools"]}
                self.assertEqual(
                    tools["filter_telemetry"]["inputSchema"]["properties"]["reference"]["type"],
                    ["string", "object"],
                )
                self.assertEqual(
                    tools["summarize_telemetry"]["inputSchema"]["properties"]["reference"]["type"],
                    ["string", "object"],
                )

                # 1. Structured 5-key JSON object works end-to-end without quote-escaping.
                c_auto = client.call_tool("collect_telemetry", {"rows": 100})
                self.assertFalse(c_auto["isError"])
                ref_obj = json.loads(c_auto["content"][0]["text"])
                f_obj = client.call_tool(
                    "filter_telemetry",
                    {
                        "reference": ref_obj,
                        "min_elapsed_ms": 50,
                        "only_ok": True,
                        "batch_id": "step2",
                    },
                )
                self.assertFalse(f_obj["isError"])
                f_ref = parse_ref(f_obj["content"][0]["text"])
                s_obj = client.call_tool(
                    "summarize_telemetry",
                    {"reference": json.loads(f_obj["content"][0]["text"])},
                )
                self.assertFalse(s_obj["isError"])
                self.assertEqual(json.loads(s_obj["content"][0]["text"])["rows"], f_ref.rows)

                # 2. Short resident handles (path & stem) work without copying 64-char sha256.
                s_by_path = client.call_tool(
                    "summarize_telemetry", {"reference": ref_obj["path"]}
                )
                self.assertFalse(s_by_path["isError"])
                self.assertEqual(json.loads(s_by_path["content"][0]["text"])["rows"], 100)

                auto_stem = Path(ref_obj["path"]).stem
                f_by_stem = client.call_tool(
                    "filter_telemetry",
                    {"reference": auto_stem, "min_elapsed_ms": 80, "batch_id": "step3"},
                )
                self.assertFalse(f_by_stem["isError"])
                s_by_stem = client.call_tool("summarize_telemetry", {"reference": "step3"})
                self.assertFalse(s_by_stem["isError"])
                self.assertEqual(json.loads(s_by_stem["content"][0]["text"])["min_elapsed_ms"], 80)

                # 3. Handle resolution still enforces unit/schema checks & disk digest checks.
                tampered_unit = client.call_tool(
                    "collect_telemetry", {"rows": 20, "tamper_unit": True, "batch_id": "bad_u"}
                )
                self.assertFalse(tampered_unit["isError"])
                rej_u = client.call_tool("summarize_telemetry", {"reference": "bad_u"})
                self.assertTrue(rej_u["isError"])
                self.assertEqual(rej_u["content"][0]["text"], "verification_failed:schema_mismatch")
                self.assertIn("unit expected 'ms', got 'us'", rej_u["content"][1]["text"])

                c_disk = client.call_tool(
                    "collect_telemetry", {"rows": 25, "batch_id": "disk_tamper"}
                )
                self.assertFalse(c_disk["isError"])
                target = root / "runs/disk_tamper.bin"
                raw = bytearray(target.read_bytes())
                raw[40] ^= 0x01
                target.chmod(0o600)
                target.write_bytes(bytes(raw))
                target.chmod(0o400)
                rej_d = client.call_tool("summarize_telemetry", {"reference": "disk_tamper"})
                self.assertTrue(rej_d["isError"])
                self.assertEqual(rej_d["content"][0]["text"], "verification_failed:digest_mismatch")
                self.assertIn("runs/disk_tamper.bin", rej_d["content"][1]["text"])

                # 4. Foreign/unissued paths on disk are never trusted as handles.
                foreign = root / "runs/foreign.bin"
                foreign.write_bytes(target.read_bytes())
                rej_foreign = client.call_tool(
                    "summarize_telemetry", {"reference": "runs/foreign.bin"}
                )
                self.assertTrue(rej_foreign["isError"])
                self.assertEqual(
                    rej_foreign["content"][0]["text"], "verification_failed:invalid_json"
                )
                self.assertIn("active handle", rej_foreign["content"][1]["text"])

                # 5. Pruned handle returns io_failed:FileNotFoundError with path detail.
                pruned = client.call_tool("prune_workspace", {"max_files": 1})
                self.assertFalse(pruned["isError"])
                pruned_data = json.loads(pruned["content"][0]["text"])
                self.assertEqual(pruned_data["remaining_files"], 1)
                self.assertEqual(len(pruned_data["remaining_paths"]), 1)
                self.assertNotIn("remaining_paths_truncated", pruned_data)

                gone = client.call_tool("summarize_telemetry", {"reference": "step2"})
                self.assertTrue(gone["isError"])
                self.assertEqual(gone["content"][0]["text"], "io_failed:FileNotFoundError")
                self.assertIn("runs/step2.bin", gone["content"][1]["text"])

    def test_error_diagnostics_and_bounded_prune_paths(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with _MCPStdioClient("--root", str(root), "--no-sync", "--no-preload") as client:
                c = client.call_tool("collect_telemetry", {"rows": 30, "batch_id": "diag"})
                self.assertFalse(c["isError"])
                ref_text = c["content"][0]["text"]
                ref_obj = json.loads(ref_text)

                # 1. 63-char sha256 -> invalid_sha256 + clear length diagnostic (both str & dict).
                short_obj = dict(ref_obj, sha256=ref_obj["sha256"][:-1])
                for bad_ref in (json.dumps(short_obj, separators=(",", ":")), short_obj):
                    err = client.call_tool("summarize_telemetry", {"reference": bad_ref})
                    self.assertTrue(err["isError"])
                    self.assertEqual(err["content"][0]["text"], "verification_failed:invalid_sha256")
                    self.assertIn("got 63 chars", err["content"][1]["text"])

                # 2. Missing/extra keys in object reference -> invalid_reference + key diff.
                bad_keys = {"version": 1, "extra": True}
                err_keys = client.call_tool("summarize_telemetry", {"reference": bad_keys})
                self.assertTrue(err_keys["isError"])
                self.assertEqual(
                    err_keys["content"][0]["text"], "verification_failed:invalid_reference"
                )
                self.assertIn("missing=", err_keys["content"][1]["text"])
                self.assertIn("extra=['extra']", err_keys["content"][1]["text"])

                # 3. BOM prefix, duplicate batch_id, and path traversal diagnostics.
                err_bom = client.call_tool(
                    "summarize_telemetry", {"reference": "\ufeff" + ref_text}
                )
                self.assertTrue(err_bom["isError"])
                self.assertEqual(err_bom["content"][0]["text"], "verification_failed:invalid_json")
                self.assertIn("BOM", err_bom["content"][1]["text"])

                err_dup = client.call_tool("collect_telemetry", {"rows": 30, "batch_id": "diag"})
                self.assertTrue(err_dup["isError"])
                self.assertEqual(err_dup["content"][0]["text"], "publish_failed:FileExistsError")
                self.assertIn("runs/diag.bin", err_dup["content"][1]["text"])

                err_trav = client.call_tool(
                    "collect_telemetry", {"rows": 10, "batch_id": "../escape"}
                )
                self.assertTrue(err_trav["isError"])
                self.assertEqual(
                    err_trav["content"][0]["text"], "verification_failed:invalid_path_component"
                )
                self.assertIn("../escape", err_trav["content"][1]["text"])

                # 4. Prune remaining_paths stays bounded at 16 entries when > 16 files exist.
                for idx in range(18):
                    r = client.call_tool("collect_telemetry", {"rows": 5, "seed_offset": idx + 1})
                    self.assertFalse(r["isError"])
                pruned = json.loads(
                    client.call_tool("prune_workspace", {"max_files": 17})["content"][0]["text"]
                )
                self.assertEqual(pruned["remaining_files"], 17)
                self.assertEqual(len(pruned["remaining_paths"]), 16)
                self.assertTrue(pruned["remaining_paths_truncated"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
