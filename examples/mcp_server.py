"""Resident stdio Model Context Protocol (MCP) server for AgentBuf numeric handoffs.

Uses only the Python 3.11+ standard library and communicates via newline-delimited
JSON-RPC 2.0 over stdin/stdout (diagnostics go strictly to stderr).

Exposes five composable tools over a server-owned workspace directory:
  1. `collect_telemetry`   -> streams N rows to `<root>/runs/<id>.bin`, returns ~230 B Reference
  2. `filter_telemetry`    -> verifies Reference, streams filtered rows to a new immutable file
  3. `summarize_telemetry` -> verifies Reference over read-only mmap, returns O(1)-memory summary
  4. `inspect_workspace`   -> reports committed files, total bytes, and orphan temp-file count
  5. `prune_workspace`     -> unlinks aged or excess AGBUF001 files safely without truncating
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from agentbuf import AgentBufError, codec, dump_ref, open_verified, preload, prune, publish

SERVER_NAME = "agentbuf-mcp"
SERVER_VERSION = "0.1.0"
SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL = "2025-03-26"
MAX_RPC_BYTES = 262_144

TELEMETRY_SCHEMA = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "ms"),
    ("ok", "b", "bool"),
)
TAMPERED_UNIT_SCHEMA = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "us"),
    ("ok", "b", "bool"),
)

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "collect_telemetry",
        "description": (
            "Stream numeric telemetry rows into an immutable read-only AGBUF001 file under the "
            "server workspace and return only a compact 5-key JSON Reference."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "rows": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of telemetry rows to generate and publish.",
                },
                "batch_id": {
                    "type": "string",
                    "description": (
                        "Optional relative stem under runs/<batch_id>.bin. "
                        "Omit to auto-generate a collision-free identifier."
                    ),
                },
                "seed_offset": {
                    "type": "integer",
                    "default": 0,
                    "description": "Optional integer offset added to utc timestamps.",
                },
                "tamper_unit": {
                    "type": "boolean",
                    "default": False,
                    "description": "Emit elapsed in 'us' instead of 'ms' to test fail-closed checks.",
                },
            },
            "required": ["rows"],
            "additionalProperties": False,
        },
    },
    {
        "name": "filter_telemetry",
        "description": (
            "Verify an input telemetry Reference, stream rows matching the predicate into a new "
            "immutable AGBUF001 file in O(1) memory, and return only the derived JSON Reference."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "reference": {
                    "type": "string",
                    "description": "Raw compact 5-key AgentBuf JSON Reference string.",
                },
                "min_elapsed_ms": {
                    "type": "integer",
                    "default": 0,
                    "description": "Keep rows with elapsed >= min_elapsed_ms.",
                },
                "only_ok": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, keep only rows where ok == 1.",
                },
                "batch_id": {
                    "type": "string",
                    "description": "Optional relative stem under runs/<batch_id>.bin.",
                },
            },
            "required": ["reference"],
            "additionalProperties": False,
        },
    },
    {
        "name": "summarize_telemetry",
        "description": (
            "Verify a telemetry Reference against the server's expected schema/units and compute "
            "exact aggregate statistics over read-only mmap without loading raw rows into context."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "reference": {
                    "type": "string",
                    "description": "Raw compact 5-key AgentBuf JSON Reference string.",
                },
                "start": {
                    "type": ["integer", "null"],
                    "default": None,
                    "description": "Optional inclusive slice start row index.",
                },
                "stop": {
                    "type": ["integer", "null"],
                    "default": None,
                    "description": "Optional exclusive slice stop row index.",
                },
            },
            "required": ["reference"],
            "additionalProperties": False,
        },
    },
    {
        "name": "inspect_workspace",
        "description": (
            "Report committed file count, total bytes, orphan temp-file count, sync mode, "
            "and whether agentbuf-native is loaded in this resident server."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "prune_workspace",
        "description": (
            "Safely unlink aged or excess AGBUF001 files in runs/ using dir_fd without truncating "
            "open read-only mmap handles (SIGBUS-safe)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_age_s": {
                    "type": ["number", "null"],
                    "minimum": 0,
                    "description": "Unlink committed AGBUF001 files at least this many seconds old.",
                },
                "max_bytes": {
                    "type": ["integer", "null"],
                    "minimum": 0,
                    "description": "Evict oldest committed files until total bytes <= max_bytes.",
                },
                "max_files": {
                    "type": ["integer", "null"],
                    "minimum": 0,
                    "description": "Evict oldest committed files until file count <= max_files.",
                },
                "orphan_age_s": {
                    "type": ["number", "null"],
                    "minimum": 0,
                    "description": "Unlink .agentbuf-* orphan temp files at least this old.",
                },
            },
            "additionalProperties": False,
        },
    },
]


def _require_int(args: dict[str, Any], key: str, *, default: int | None = None, required: bool = False) -> int:
    if key not in args:
        if required or default is None:
            raise ValueError(f"missing required integer argument '{key}'")
        return default
    val = args[key]
    if type(val) is not int:
        raise TypeError(f"argument '{key}' must be an exact int")
    return val


def _require_optional_int(args: dict[str, Any], key: str) -> int | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if type(val) is not int:
        raise TypeError(f"argument '{key}' must be an exact int or null")
    return val


def _require_optional_number(args: dict[str, Any], key: str) -> int | float | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if type(val) not in (int, float):
        raise TypeError(f"argument '{key}' must be an int, float, or null")
    return val


def _require_bool(args: dict[str, Any], key: str, *, default: bool = False) -> bool:
    if key not in args:
        return default
    val = args[key]
    if type(val) is not bool:
        raise TypeError(f"argument '{key}' must be a bool")
    return val


def _require_str(args: dict[str, Any], key: str, *, required: bool = True) -> str | None:
    if key not in args or args[key] is None:
        if required:
            raise ValueError(f"missing required string argument '{key}'")
        return None
    val = args[key]
    if type(val) is not str:
        raise TypeError(f"argument '{key}' must be a string")
    return val


def _check_allowed_keys(args: dict[str, Any], allowed: frozenset[str]) -> None:
    extra = sorted(set(args) - allowed)
    if extra:
        raise ValueError(f"unexpected argument(s): {', '.join(extra)}")


def _telemetry_rows(n: int, seed_offset: int) -> Iterator[tuple[int, int, int, int]]:
    base = 1_700_000_000 + seed_offset
    for i in range(n):
        yield (base + i, i % 1000, i % 500, i % 2)


def _tool_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


class AgentBufMCPServer:
    """Stateful resident MCP server pinned to one trusted workspace root."""

    def __init__(
        self,
        root: Path,
        *,
        sync: bool = True,
        max_rows: int = 1_000_000,
        max_workspace_files: int | None = None,
        max_workspace_bytes: int | None = None,
        max_file_age_s: float | None = None,
        orphan_age_s: float | None = None,
    ) -> None:
        if type(sync) is not bool:
            raise TypeError("sync must be a bool")
        if type(max_rows) is not int or max_rows < 0:
            raise ValueError("max_rows must be a nonnegative int")
        self.root = root
        self.runs_dir = root / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.sync = sync
        self.max_rows = max_rows
        self.max_workspace_files = max_workspace_files
        self.max_workspace_bytes = max_workspace_bytes
        self.max_file_age_s = max_file_age_s
        self.orphan_age_s = orphan_age_s

    def _auto_prune(self) -> None:
        if (
            self.max_workspace_files is not None
            or self.max_workspace_bytes is not None
            or self.max_file_age_s is not None
            or self.orphan_age_s is not None
        ):
            prune(
                self.root,
                "runs",
                max_age_s=self.max_file_age_s,
                max_bytes=self.max_workspace_bytes,
                max_files=self.max_workspace_files,
                orphan_age_s=self.orphan_age_s,
            )

    def _rel_path(self, prefix: str, batch_id: str | None) -> str:
        if batch_id is None:
            return f"runs/{prefix}-{os.urandom(8).hex()}.bin"
        if not batch_id:
            raise ValueError("batch_id must be non-empty")
        return f"runs/{batch_id}.bin"

    def _tool_collect(self, args: dict[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(args, frozenset(("rows", "batch_id", "seed_offset", "tamper_unit")))
        rows = _require_int(args, "rows", required=True)
        if not (0 <= rows <= self.max_rows):
            raise ValueError(f"rows must be between 0 and {self.max_rows}")
        seed_offset = _require_int(args, "seed_offset", default=0)
        tamper_unit = _require_bool(args, "tamper_unit", default=False)
        batch_id = _require_str(args, "batch_id", required=False)
        rel_path = self._rel_path("telemetry", batch_id)
        schema = TAMPERED_UNIT_SCHEMA if tamper_unit else TELEMETRY_SCHEMA
        ref = publish(self.root, rel_path, schema, _telemetry_rows(rows, seed_offset), sync=self.sync)
        self._auto_prune()
        return _tool_result(dump_ref(ref).decode("utf-8"))

    def _tool_filter(self, args: dict[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(args, frozenset(("reference", "min_elapsed_ms", "only_ok", "batch_id")))
        reference = _require_str(args, "reference", required=True)
        assert reference is not None
        min_elapsed = _require_int(args, "min_elapsed_ms", default=0)
        only_ok = _require_bool(args, "only_ok", default=False)
        batch_id = _require_str(args, "batch_id", required=False)
        rel_path = self._rel_path("filtered", batch_id)

        with open_verified(self.root, reference, expected_schema=TELEMETRY_SCHEMA) as batch:
            def filtered_rows() -> Iterator[tuple[int | float, ...]]:
                for row in batch.scan():
                    if row[2] >= min_elapsed and (not only_ok or row[3] == 1):
                        yield row

            out_ref = publish(
                self.root, rel_path, TELEMETRY_SCHEMA, filtered_rows(), sync=self.sync
            )
        self._auto_prune()
        return _tool_result(dump_ref(out_ref).decode("utf-8"))

    def _tool_summarize(self, args: dict[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(args, frozenset(("reference", "start", "stop")))
        reference = _require_str(args, "reference", required=True)
        assert reference is not None
        start = _require_optional_int(args, "start")
        stop = _require_optional_int(args, "stop")

        with open_verified(self.root, reference, expected_schema=TELEMETRY_SCHEMA) as batch:
            total_rows = len(batch)
            selected_rows = 0
            total_elapsed = 0
            min_elapsed: int | None = None
            max_elapsed: int | None = None
            for val in batch.column("elapsed", start=start, stop=stop):
                iv = int(val)
                selected_rows += 1
                total_elapsed += iv
                if min_elapsed is None or iv < min_elapsed:
                    min_elapsed = iv
                if max_elapsed is None or iv > max_elapsed:
                    max_elapsed = iv
            ok_count = int(sum(batch.column("ok", start=start, stop=stop)))
            summary = {
                "rows": total_rows,
                "selected_rows": selected_rows,
                "total_elapsed_ms": total_elapsed,
                "mean_elapsed_ms": round(total_elapsed / selected_rows, 3) if selected_rows else 0.0,
                "min_elapsed_ms": min_elapsed,
                "max_elapsed_ms": max_elapsed,
                "ok_count": ok_count,
                "ok_rate": round(ok_count / selected_rows, 6) if selected_rows else 0.0,
                "sha256_prefix": batch.sha256[:16],
            }
        return _tool_result(json.dumps(summary, separators=(",", ":")))

    def _tool_inspect(self, args: dict[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(args, frozenset())
        committed_files = 0
        committed_bytes = 0
        orphan_temp_files = 0
        with os.scandir(self.runs_dir) as entries:
            for entry in entries:
                if entry.name.startswith(".agentbuf-"):
                    orphan_temp_files += 1
                elif entry.is_file(follow_symlinks=False):
                    committed_files += 1
                    committed_bytes += entry.stat(follow_symlinks=False).st_size
        info = {
            "committed_files": committed_files,
            "committed_bytes": committed_bytes,
            "orphan_temp_files": orphan_temp_files,
            "sync": self.sync,
            "native_loaded": codec.loaded_native() is not None,
        }
        return _tool_result(json.dumps(info, separators=(",", ":")))

    def _tool_prune(self, args: dict[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(args, frozenset(("max_age_s", "max_bytes", "max_files", "orphan_age_s")))
        res = prune(
            self.root,
            "runs",
            max_age_s=_require_optional_number(args, "max_age_s"),
            max_bytes=_require_optional_int(args, "max_bytes"),
            max_files=_require_optional_int(args, "max_files"),
            orphan_age_s=_require_optional_number(args, "orphan_age_s"),
        )
        summary = {
            "removed_files": res.removed_files,
            "removed_bytes": res.removed_bytes,
            "removed_orphans": res.removed_orphans,
            "remaining_files": res.remaining_files,
            "remaining_bytes": res.remaining_bytes,
        }
        return _tool_result(json.dumps(summary, separators=(",", ":")))

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        handlers = {
            "collect_telemetry": self._tool_collect,
            "filter_telemetry": self._tool_filter,
            "summarize_telemetry": self._tool_summarize,
            "inspect_workspace": self._tool_inspect,
            "prune_workspace": self._tool_prune,
        }
        handler = handlers.get(name)
        if handler is None:
            raise LookupError(f"unknown tool: {name}")
        try:
            return handler(arguments)
        except AgentBufError as exc:
            return _tool_result(f"verification_failed:{exc.code}", is_error=True)
        except FileExistsError:
            return _tool_result("publish_failed:FileExistsError", is_error=True)
        except FileNotFoundError:
            return _tool_result("io_failed:FileNotFoundError", is_error=True)
        except (TypeError, ValueError) as exc:
            return _tool_result(f"invalid_argument:{exc}", is_error=True)
        except OSError as exc:
            return _tool_result(f"io_failed:{type(exc).__name__}", is_error=True)

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _rpc_error(None, -32600, "Invalid Request")
        method = msg.get("method")
        if type(method) is not str:
            return _rpc_error(msg.get("id"), -32600, "Invalid Request")
        has_id = "id" in msg
        req_id = msg.get("id")
        params = msg.get("params", {})

        # Notifications carry no id and must never receive a response.
        if not has_id:
            return None

        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _rpc_error(req_id, -32602, "Invalid params: expected object")

        if method == "initialize":
            req_ver = params.get("protocolVersion")
            negotiated = req_ver if req_ver in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
            return _rpc_ok(
                req_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            )
        if method == "ping":
            return _rpc_ok(req_id, {})
        if method == "tools/list":
            return _rpc_ok(req_id, {"tools": TOOL_DEFINITIONS})
        if method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments", {})
            if type(tool_name) is not str or not isinstance(tool_args, dict):
                return _rpc_error(req_id, -32602, "Invalid params for tools/call")
            try:
                result = self.call_tool(tool_name, tool_args)
            except LookupError as exc:
                return _rpc_error(req_id, -32602, str(exc))
            return _rpc_ok(req_id, result)
        return _rpc_error(req_id, -32601, f"Method not found: {method}")


def _rpc_ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _write_message(out: Any, payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    out.write(line)
    out.flush()


def serve_stdio(server: AgentBufMCPServer, *, stdin: Any = None, stdout: Any = None) -> int:
    inp = sys.stdin.buffer if stdin is None else stdin
    out = sys.stdout.buffer if stdout is None else stdout

    while True:
        raw = inp.readline(MAX_RPC_BYTES + 1)
        if not raw:
            return 0
        if len(raw) > MAX_RPC_BYTES:
            if not raw.endswith(b"\n"):
                # Drain remainder of the oversized line to keep framing intact.
                while True:
                    tail = inp.readline(MAX_RPC_BYTES)
                    if not tail or tail.endswith(b"\n"):
                        break
            _write_message(out, _rpc_error(None, -32600, "Message exceeds maximum byte budget"))
            continue
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            msg = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            _write_message(out, _rpc_error(None, -32700, "Parse error"))
            continue
        resp = server.handle_message(msg)
        if resp is not None:
            _write_message(out, resp)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Optional persistent workspace directory (defaults to a per-session temp directory).",
    )
    parser.add_argument(
        "--no-sync",
        action="store_true",
        help="Publish with sync=False (ephemeral same-host mode skipping per-file fsync).",
    )
    parser.add_argument(
        "--no-preload",
        action="store_true",
        help="Skip eager agentbuf.preload() at server startup.",
    )
    parser.add_argument(
        "--max-rows",
        type=int,
        default=1_000_000,
        help="Maximum rows permitted per collect_telemetry call (default: 1000000).",
    )
    parser.add_argument(
        "--max-workspace-files",
        type=int,
        default=None,
        help="Optional cap on committed AGBUF001 files retained in runs/ after each publish.",
    )
    parser.add_argument(
        "--max-workspace-bytes",
        type=int,
        default=None,
        help="Optional cap on total committed AGBUF001 bytes retained in runs/ after each publish.",
    )
    parser.add_argument(
        "--max-file-age-s",
        type=float,
        default=None,
        help="Optional age threshold (seconds) for auto-pruning committed files in runs/.",
    )
    parser.add_argument(
        "--orphan-age-s",
        type=float,
        default=None,
        help="Optional age threshold (seconds) for auto-pruning .agentbuf-* orphan temp files.",
    )
    args = parser.parse_args()
    if args.max_rows < 0:
        parser.error("--max-rows must be nonnegative")
    for flag, val in (
        ("--max-workspace-files", args.max_workspace_files),
        ("--max-workspace-bytes", args.max_workspace_bytes),
    ):
        if val is not None and val < 0:
            parser.error(f"{flag} must be nonnegative")
    for flag, val in (
        ("--max-file-age-s", args.max_file_age_s),
        ("--orphan-age-s", args.orphan_age_s),
    ):
        if val is not None and (not math.isfinite(val) or val < 0):
            parser.error(f"{flag} must be finite and nonnegative")

    if not args.no_preload:
        preload(required=False)

    retention = {
        "max_workspace_files": args.max_workspace_files,
        "max_workspace_bytes": args.max_workspace_bytes,
        "max_file_age_s": args.max_file_age_s,
        "orphan_age_s": args.orphan_age_s,
    }
    if args.root is not None:
        server = AgentBufMCPServer(args.root, sync=not args.no_sync, max_rows=args.max_rows, **retention)
        return serve_stdio(server)

    with tempfile.TemporaryDirectory(prefix="agentbuf-mcp-server-") as tmp:
        server = AgentBufMCPServer(Path(tmp), sync=not args.no_sync, max_rows=args.max_rows, **retention)
        return serve_stdio(server)


if __name__ == "__main__":
    raise SystemExit(main())
