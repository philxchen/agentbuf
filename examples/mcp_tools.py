"""Simulate an MCP (Model Context Protocol) two-tool handoff over JSON-RPC 2.0.

Tool 1 (`collect_telemetry`) streams N numeric telemetry rows to a shared workspace
and returns only a ~220-byte AgentBuf JSON Reference in its MCP `tools/call` result,
keeping raw arrays out of the LLM context window.

Tool 2 (`summarize_telemetry`) receives that Reference from the agent, enforces its
own expected schema and units (`unix_s`, `items`, `ms`, `bool`), verifies SHA-256 and
finite IEEE 754 values, and returns a compact aggregate summary over read-only mmap.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from agentbuf import AgentBufError, dump_ref, open_verified, publish

EXPECTED_SCHEMA = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "ms"),
    ("ok", "b", "bool"),
)


def _inline_json_bytes(rows: int) -> int:
    """Exact UTF-8 byte length of the equivalent compact JSON object array."""
    # Matches [{"utc":1700000000,"count":0,"elapsed":0,"ok":0}, ...]
    total = 2 + max(0, rows - 1)
    for i in range(min(rows, 1000)):
        sample_count = (rows - 1 - i) // 1000 + 1
        utc_digits = len(str(1_700_000_000 + i))
        count_digits = len(str(i % 1000))
        elapsed_digits = len(str(i % 500))
        row_len = (
            len('{"utc":,"count":,"elapsed":,"ok":0}')
            + utc_digits
            + count_digits
            + elapsed_digits
        )
        total += row_len * sample_count
    return total


def mcp_call_collect(root: Path, rows: int, *, tamper_unit: bool = False) -> dict[str, Any]:
    """Producer MCP tool: stream telemetry rows to disk and return an MCP CallToolResult."""
    producer_schema = (
        (("utc", "q", "unix_s"), ("count", "i", "items"), ("elapsed", "i", "us"), ("ok", "b", "bool"))
        if tamper_unit
        else EXPECTED_SCHEMA
    )
    records = ((1_700_000_000 + i, i % 1000, i % 500, i % 2) for i in range(rows))
    ref = publish(root, "runs/telemetry.bin", producer_schema, records)
    ref_text = dump_ref(ref).decode("utf-8")
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [{"type": "text", "text": ref_text}],
            "isError": False,
        },
    }


def mcp_call_summarize(root: Path, reference_json: str) -> dict[str, Any]:
    """Consumer MCP tool: verify the reference against local schema/units and aggregate."""
    try:
        with open_verified(root, reference_json, expected_schema=EXPECTED_SCHEMA) as batch:
            total_rows = len(batch)
            total_elapsed = sum(batch.column("elapsed"))
            total_ok = sum(batch.column("ok"))
            mean_ms = total_elapsed / total_rows if total_rows else 0.0
            summary = {
                "rows": total_rows,
                "total_elapsed_ms": int(total_elapsed),
                "mean_elapsed_ms": round(mean_ms, 3),
                "ok_count": int(total_ok),
                "sha256_prefix": batch.sha256[:16],
            }
            return {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(summary, separators=(",", ":")),
                        }
                    ],
                    "isError": False,
                },
            }
    except AgentBufError as exc:
        return {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {
                "content": [{"type": "text", "text": f"verification_failed:{exc.code}"}],
                "isError": True,
            },
        }


def run_demo(root: Path, rows: int, *, tamper_unit: bool) -> int:
    (root / "runs").mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    collect_resp = mcp_call_collect(root, rows, tamper_unit=tamper_unit)
    t1 = time.perf_counter()

    # The LLM / agent context only sees this compact JSON reference text:
    ref_text = collect_resp["result"]["content"][0]["text"]
    summarize_resp = mcp_call_summarize(root, ref_text)
    t2 = time.perf_counter()

    binary_bytes = (root / "runs/telemetry.bin").stat().st_size
    ref_bytes = len(ref_text.encode("utf-8"))
    mcp_envelope_bytes = len(json.dumps(collect_resp, separators=(",", ":")).encode("utf-8"))
    inline_bytes = _inline_json_bytes(rows)
    saved_pct = (1.0 - ref_bytes / inline_bytes) * 100.0 if inline_bytes else 0.0

    report = {
        "rows": rows,
        "context_reference_B": ref_bytes,
        "mcp_response_B": mcp_envelope_bytes,
        "shared_binary_B": binary_bytes,
        "equivalent_inline_json_B": inline_bytes,
        "context_reduction_pct": round(saved_pct, 4),
        "publish_ms": round((t1 - t0) * 1000.0, 2),
        "verify_and_aggregate_ms": round((t2 - t1) * 1000.0, 2),
        "consumer_result": summarize_resp["result"],
    }
    print(json.dumps(report, indent=2))
    return 1 if summarize_resp["result"]["isError"] else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="optional workspace directory (defaults to temp dir)")
    parser.add_argument("--rows", type=int, default=100_000, help="number of telemetry rows (default: 100000)")
    parser.add_argument(
        "--tamper-unit",
        action="store_true",
        help="simulate a producer unit shift (ms -> us) to demonstrate fail-closed MCP error handling",
    )
    args = parser.parse_args()
    if args.rows < 0:
        parser.error("--rows must be nonnegative")

    if args.root is not None:
        sys.exit(run_demo(args.root, args.rows, tamper_unit=args.tamper_unit))
    with tempfile.TemporaryDirectory(prefix="agentbuf-mcp-") as tmp:
        sys.exit(run_demo(Path(tmp), args.rows, tamper_unit=args.tamper_unit))


if __name__ == "__main__":
    main()
