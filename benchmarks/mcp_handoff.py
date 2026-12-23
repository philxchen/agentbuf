"""Benchmark resident stdio MCP server vs cold one-shot MCP subprocess invocations.

Uses only the Python standard library and measures real JSON-RPC 2.0 round-trips
(collect_telemetry + summarize_telemetry) across row scales, separating wire JSON-RPC
bytes, binary payload bytes, and process peak RSS.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve()
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

import audit_jitter

SERVER_SCRIPT = ROOT / "examples/mcp_server.py"
DEFAULT_SCALES = (100, 10_000, 100_000, 1_000_000)


def _native_installed() -> bool:
    try:
        return importlib.util.find_spec("agentbuf_native._native") is not None
    except ModuleNotFoundError:
        return False


def _rpc_bytes(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def _send_rpc(proc: subprocess.Popen[bytes], payload: dict[str, Any]) -> tuple[dict[str, Any], int, int]:
    assert proc.stdin is not None and proc.stdout is not None
    req_bytes = _rpc_bytes(payload)
    proc.stdin.write(req_bytes)
    proc.stdin.flush()
    reply_bytes = proc.stdout.readline()
    if not reply_bytes:
        err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        raise RuntimeError(f"MCP server terminated unexpectedly: {err}")
    return json.loads(reply_bytes.decode("utf-8")), len(req_bytes), len(reply_bytes)


def _run_cold_pair(
    root: Path,
    rows: int,
    *,
    sync: bool,
    preload_native: bool,
) -> dict[str, Any]:
    """Spawn fresh server for collect_telemetry and fresh server for summarize_telemetry."""
    extra_args = ["--root", str(root)]
    if not sync:
        extra_args.append("--no-sync")
    if not preload_native:
        extra_args.append("--no-preload")

    t0 = time.perf_counter_ns()
    p1 = subprocess.Popen(
        [sys.executable, "-B", str(SERVER_SCRIPT), *extra_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        r1, req1_b, resp1_b = _send_rpc(
            p1,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "collect_telemetry", "arguments": {"rows": rows}},
            },
        )
        assert p1.stdin is not None
        p1.stdin.close()
        if p1.wait(timeout=60) != 0:
            raise RuntimeError(p1.stderr.read().decode() if p1.stderr else "collect failed")
    finally:
        if p1.poll() is None:
            p1.kill()
            p1.wait()
    t1 = time.perf_counter_ns()

    ref_text = r1["result"]["content"][0]["text"]
    p2 = subprocess.Popen(
        [sys.executable, "-B", str(SERVER_SCRIPT), *extra_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        r2, req2_b, resp2_b = _send_rpc(
            p2,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "summarize_telemetry", "arguments": {"reference": ref_text}},
            },
        )
        assert p2.stdin is not None
        p2.stdin.close()
        if p2.wait(timeout=60) != 0:
            raise RuntimeError(p2.stderr.read().decode() if p2.stderr else "summarize failed")
    finally:
        if p2.poll() is None:
            p2.kill()
            p2.wait()
    t2 = time.perf_counter_ns()

    if r1["result"]["isError"] or r2["result"]["isError"]:
        raise RuntimeError(f"MCP error: {r1} / {r2}")
    summary = json.loads(r2["result"]["content"][0]["text"])
    if summary["rows"] != rows:
        raise RuntimeError(f"row count mismatch: {summary}")

    return {
        "collect_ms": (t1 - t0) / 1e6,
        "summarize_ms": (t2 - t1) / 1e6,
        "wall_ms": (t2 - t0) / 1e6,
        "ref_B": len(ref_text.encode("utf-8")),
        "rpc_wire_B": req1_b + resp1_b + req2_b + resp2_b,
        "payload_B": 40 + 17 * rows,
    }


def _run_resident_pair(
    proc: subprocess.Popen[bytes],
    rows: int,
    call_id: int,
) -> dict[str, Any]:
    t0 = time.perf_counter_ns()
    r1, req1_b, resp1_b = _send_rpc(
        proc,
        {
            "jsonrpc": "2.0",
            "id": call_id,
            "method": "tools/call",
            "params": {"name": "collect_telemetry", "arguments": {"rows": rows}},
        },
    )
    t1 = time.perf_counter_ns()
    if r1["result"]["isError"]:
        raise RuntimeError(f"collect error: {r1}")
    ref_text = r1["result"]["content"][0]["text"]
    r2, req2_b, resp2_b = _send_rpc(
        proc,
        {
            "jsonrpc": "2.0",
            "id": call_id + 1,
            "method": "tools/call",
            "params": {"name": "summarize_telemetry", "arguments": {"reference": ref_text}},
        },
    )
    t2 = time.perf_counter_ns()
    if r2["result"]["isError"]:
        raise RuntimeError(f"summarize error: {r2}")
    summary = json.loads(r2["result"]["content"][0]["text"])
    if summary["rows"] != rows:
        raise RuntimeError(f"row count mismatch: {summary}")

    return {
        "collect_ms": (t1 - t0) / 1e6,
        "summarize_ms": (t2 - t1) / 1e6,
        "wall_ms": (t2 - t0) / 1e6,
        "ref_B": len(ref_text.encode("utf-8")),
        "rpc_wire_B": req1_b + resp1_b + req2_b + resp2_b,
        "payload_B": 40 + 17 * rows,
    }


def run_benchmark(
    *,
    scales: tuple[int, ...],
    rounds: int,
    warmup_rounds: int,
    sync: bool,
    preload_native: bool,
    cpu: str = "",
) -> dict[str, Any]:
    has_native = _native_installed()
    s0 = audit_jitter.sample_proc_stat()

    cold_samples: list[dict[str, Any]] = []
    resident_samples: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="agentbuf-mcp-bench-") as td:
        root = Path(td)
        extra_args = ["--root", str(root)]
        if not sync:
            extra_args.append("--no-sync")
        if not preload_native:
            extra_args.append("--no-preload")

        proc = subprocess.Popen(
            [sys.executable, "-B", str(SERVER_SCRIPT), *extra_args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        call_id = 1
        try:
            init_resp, _, _ = _send_rpc(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": call_id,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26"},
                },
            )
            call_id += 1
            if "result" not in init_resp:
                raise RuntimeError(f"initialize failed: {init_resp}")

            for _ in range(warmup_rounds):
                for n in scales:
                    _run_resident_pair(proc, n, call_id)
                    call_id += 2
                    _run_cold_pair(root, n, sync=sync, preload_native=preload_native)

            for r in range(1, rounds + 1):
                for n in scales:
                    res = _run_resident_pair(proc, n, call_id)
                    call_id += 2
                    resident_samples.append({"round": r, "rows": n, **res})
                    cold = _run_cold_pair(root, n, sync=sync, preload_native=preload_native)
                    cold_samples.append({"round": r, "rows": n, **cold})
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            proc.wait(timeout=15)

    s1 = audit_jitter.sample_proc_stat()
    comparisons = []
    for n in scales:
        c_grp = [x for x in cold_samples if x["rows"] == n]
        r_grp = [x for x in resident_samples if x["rows"] == n]
        c_wall = audit_jitter.distribution_stats([x["wall_ms"] for x in c_grp], digits=3)
        r_wall = audit_jitter.distribution_stats([x["wall_ms"] for x in r_grp], digits=3)
        r_col = audit_jitter.distribution_stats([x["collect_ms"] for x in r_grp], digits=3)
        r_sum = audit_jitter.distribution_stats([x["summarize_ms"] for x in r_grp], digits=3)
        comparisons.append(
            {
                "rows": n,
                "payload_B": r_grp[0]["payload_B"],
                "ref_B": r_grp[0]["ref_B"],
                "rpc_wire_B": r_grp[0]["rpc_wire_B"],
                "cold_wall_ms": c_wall["median"],
                "cold_iqr_pct": c_wall["iqr_pct"],
                "resident_wall_ms": r_wall["median"],
                "resident_collect_ms": r_col["median"],
                "resident_summarize_ms": r_sum["median"],
                "resident_iqr_pct": r_wall["iqr_pct"],
                "resident_speedup_x": round(c_wall["median"] / r_wall["median"], 2)
                if r_wall["median"] > 0
                else None,
            }
        )

    return {
        "meta": {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "cpu": cpu or audit_jitter.detect_cpu(),
            "platform": platform.platform(),
            "python": platform.python_implementation() + " " + platform.python_version(),
            "native_available": has_native,
            "preload_native": preload_native,
            "sync": sync,
            "rounds": rounds,
            "warmup_rounds": warmup_rounds,
            "host_stability": audit_jitter.proc_stat_delta(s0, s1),
        },
        "comparisons": comparisons,
        "cold_samples": cold_samples,
        "resident_samples": resident_samples,
    }


def render_markdown(report: dict[str, Any]) -> str:
    meta = report["meta"]
    lines = [
        "# Resident Stdio MCP Server vs Cold Subprocess Handoff",
        "",
        f"- **Host**: `{meta['cpu']}` · `{meta['platform']}` · `{meta['python']}`",
        f"- **Config**: `sync={meta['sync']}`, `preload_native={meta['preload_native']}` "
        f"(native installed: `{meta['native_available']}`), `rounds={meta['rounds']}`",
        "",
        "| Rows | Binary Payload B | Reference B / RPC Wire B | Cold 2-Proc MCP ms | Resident MCP ms (`collect` + `summarize`) | Speedup |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for c in report["comparisons"]:
        lines.append(
            f"| {c['rows']:,} | {c['payload_B']:,} | {c['ref_B']} / {c['rpc_wire_B']} | "
            f"{c['cold_wall_ms']:.3f} | {c['resident_wall_ms']:.3f} "
            f"({c['resident_collect_ms']:.3f} + {c['resident_summarize_ms']:.3f}) | "
            f"**{c['resident_speedup_x']}x** |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--warmup-rounds", type=int, default=1)
    parser.add_argument("--no-sync", action="store_true")
    parser.add_argument("--no-preload", action="store_true")
    parser.add_argument("--cpu", default="")
    parser.add_argument("--out", type=Path, default=ROOT / "benchmarks/results/mcp-handoff")
    args = parser.parse_args()

    out = args.out.resolve()
    if out.is_relative_to((ROOT / "benchmarks/reports").resolve()):
        parser.error("choose an output directory outside reports")

    report = run_benchmark(
        scales=DEFAULT_SCALES,
        rounds=args.rounds,
        warmup_rounds=args.warmup_rounds,
        sync=not args.no_sync,
        preload_native=not args.no_preload,
        cpu=args.cpu,
    )
    md = render_markdown(report)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out / "summary.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
