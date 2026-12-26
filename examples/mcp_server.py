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
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from agentbuf import (
    AgentBufError,
    Reference,
    StructureError,
    codec,
    dump_ref,
    open_verified,
    preload,
    prune,
    publish,
)

SERVER_NAME = "agentbuf-mcp"
SERVER_VERSION = "0.2.1"
SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL = "2025-03-26"
SERVER_INSTRUCTIONS = (
    "AgentBuf passes numeric tables by verified Reference instead of raw rows. "
    "Pass the 5-key Reference (or 'runs/<batch_id>.bin' handle) verbatim to downstream tools; "
    "never edit path, schema, rows, or sha256, and never read .bin files with generic file tools. "
    "If a tool returns verification_failed:*, stop and report the mismatch instead of guessing."
)
MAX_RPC_BYTES = 262_144
_REF_KEYS = frozenset(("version", "path", "schema", "rows", "sha256"))
_MAX_CACHED_REFS = 4096
_MAX_PRUNE_PATHS = 16
_REF_DESC = (
    "AgentBuf Reference as a raw compact 5-key JSON string, a structured 5-key JSON object "
    "(no string-quote escaping), or a resident batch handle ('runs/<batch_id>.bin' or "
    "'<batch_id>') issued by this server."
)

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

_ERROR_HINTS: dict[str, str] = {
    "duplicate_json_key": "reference JSON contains duplicate keys (rejected fail-closed)",
    "size_mismatch": "on-disk file byte length does not match expected 40 + rows * 17 bytes",
    "header_mismatch": "40-byte AGBUF001 header on disk does not match expected schema digest",
    "unsupported_version": "reference 'version' must be exact integer 1",
    "invalid_rows": "reference 'rows' must be an exact nonnegative integer within u64 range",
    "batch_too_large": "batch byte size exceeds configured limit or u64 range",
    "reference_too_large": "raw JSON reference exceeds UTF-8 byte budget",
    "nonfinite_double": "payload contains NaN or +-Infinity float64 value",
}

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
                "rows": {"type": "integer", "minimum": 0},
                "batch_id": {
                    "type": "string",
                    "description": "Optional stem under runs/<batch_id>.bin; omit for auto ID.",
                },
                "seed_offset": {"type": "integer", "default": 0},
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
            "Verify an input telemetry Reference, stream matching rows into a new immutable "
            "AGBUF001 file in O(1) memory, and return only the derived JSON Reference."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "reference": {"type": ["string", "object"], "description": _REF_DESC},
                "min_elapsed_ms": {"type": "integer", "default": 0},
                "only_ok": {"type": "boolean", "default": False},
                "batch_id": {"type": "string"},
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
                "reference": {"type": ["string", "object"], "description": _REF_DESC},
                "start": {"type": ["integer", "null"], "default": None},
                "stop": {"type": ["integer", "null"], "default": None},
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
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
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
                "max_age_s": {"type": ["number", "null"], "minimum": 0},
                "max_bytes": {"type": ["integer", "null"], "minimum": 0},
                "max_files": {"type": ["integer", "null"], "minimum": 0},
                "orphan_age_s": {"type": ["number", "null"], "minimum": 0},
            },
            "additionalProperties": False,
        },
    },
]


def _arg(
    args: dict[str, Any],
    key: str,
    types: tuple[type, ...],
    *,
    default: Any = None,
    required: bool = False,
    allow_none: bool = False,
) -> Any:
    if key not in args or (allow_none and args[key] is None):
        if required:
            raise ValueError(f"missing required argument '{key}'")
        return default
    val = args[key]
    if type(val) not in types:
        names = " or ".join(t.__name__ for t in types)
        raise TypeError(f"argument '{key}' must be {names}")
    return val


def _check_allowed_keys(args: dict[str, Any], allowed: frozenset[str]) -> None:
    extra = sorted(set(args) - allowed)
    if extra:
        raise ValueError(f"unexpected argument(s): {', '.join(extra)}")


def _telemetry_rows(n: int, seed_offset: int) -> Iterator[tuple[int, int, int, int]]:
    base = 1_700_000_000 + seed_offset
    for i in range(n):
        yield (base + i, i % 1000, i % 500, i % 2)


def _tool_result(text: str, *, is_error: bool = False, detail: str | None = None) -> dict[str, Any]:
    content = [{"type": "text", "text": text}]
    if detail:
        content.append({"type": "text", "text": f"detail:{detail}"})
    return {"content": content, "isError": is_error}


def _lenient_ref_dict(raw: Any) -> dict[str, Any] | None:
    if type(raw) is dict:
        return raw
    if type(raw) is str and raw.lstrip().startswith("{"):
        try:
            obj = json.loads(raw)
        except ValueError:
            return None
        return obj if isinstance(obj, dict) else None
    return None


def _schema_diff(got: Any) -> str:
    if not isinstance(got, (list, tuple)) or len(got) != len(TELEMETRY_SCHEMA):
        return f"expected {len(TELEMETRY_SCHEMA)}-column telemetry schema"
    for exp_col, got_col in zip(TELEMETRY_SCHEMA, got):
        if not isinstance(got_col, (list, tuple)) or len(got_col) != 3:
            return f"malformed column {got_col!r}, expected {list(exp_col)}"
        diffs = [
            f"{label} expected {e!r}, got {g!r}"
            for label, e, g in zip(("name", "type", "unit"), exp_col, got_col)
            if e != g
        ]
        if diffs:
            return f"column {exp_col[0]!r} mismatch ({'; '.join(diffs)})"
    return "schema does not match expected telemetry schema"


def _diagnose_error(
    exc: AgentBufError, tool_name: str, arguments: dict[str, Any], resolved: Reference | None
) -> str:
    code = exc.code
    if code in _ERROR_HINTS:
        return _ERROR_HINTS[code]
    ref_arg = arguments.get("reference")
    ref_obj = _lenient_ref_dict(ref_arg)
    field = lambda k: getattr(resolved, k) if resolved is not None else (ref_obj.get(k) if ref_obj else None)

    if code == "invalid_sha256":
        sha = field("sha256")
        if type(sha) is not str:
            return f"field 'sha256' must be str, got {type(sha).__name__}"
        return f"field 'sha256' must be 64 lowercase hex digits, got {len(sha)} chars"
    if code == "schema_mismatch":
        return _schema_diff(field("schema"))
    if code == "invalid_reference":
        if ref_obj is not None:
            missing = sorted(_REF_KEYS - set(ref_obj))
            extra = sorted(set(ref_obj) - _REF_KEYS)
            return f"reference requires keys {sorted(_REF_KEYS)}; missing={missing}, extra={extra}"
        return f"reference must be a JSON object with keys {sorted(_REF_KEYS)}"
    if code == "invalid_json":
        if isinstance(ref_arg, str) and ref_arg.startswith("\ufeff"):
            return "UTF-8 BOM prefix is forbidden in JSON reference"
        if isinstance(ref_arg, str) and not ref_arg.lstrip().startswith("{"):
            return f"reference {ref_arg[:64]!r} is neither valid 5-key JSON nor an active handle"
        return "malformed UTF-8 JSON, trailing content, or non-finite constant"
    if code == "invalid_path_component":
        bad = (
            f"runs/{arguments['batch_id']}.bin"
            if tool_name in ("collect_telemetry", "filter_telemetry") and isinstance(arguments.get("batch_id"), str)
            else field("path")
        )
        return f"invalid relative path {bad!r}: '..', '.', '\\\\', control chars, and >255B segments are rejected"
    if code == "digest_mismatch":
        sha = field("sha256")
        return f"on-disk SHA-256 for {field('path')!r} (rows={field('rows')}) does not match {sha[:16] if isinstance(sha, str) else '?'!r}"
    return f"agentbuf verification failed ({code})"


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
        self.retention = {
            "max_age_s": max_file_age_s,
            "max_bytes": max_workspace_bytes,
            "max_files": max_workspace_files,
            "orphan_age_s": orphan_age_s,
        }
        self._refs: OrderedDict[str, Reference] = OrderedDict()

    def _remember_ref(self, ref: Reference) -> None:
        if ref.path is None:
            return
        self._refs[ref.path] = ref
        self._refs.move_to_end(ref.path)
        while len(self._refs) > _MAX_CACHED_REFS:
            self._refs.popitem(last=False)

    def _lookup_handle(self, raw: Any, *, touch: bool = False) -> Reference | None:
        if type(raw) is not str or raw.lstrip().startswith("{"):
            return None
        for key in (raw, f"runs/{raw}.bin"):
            ref = self._refs.get(key)
            if ref is not None:
                if touch:
                    self._refs.move_to_end(key)
                return ref
        return None

    def _resolve_reference(self, args: dict[str, Any]) -> Reference | str:
        raw = _arg(args, "reference", (str, dict), required=True, allow_none=True)
        if type(raw) is dict:
            if raw.keys() != _REF_KEYS:
                raise StructureError("invalid_reference")
            return Reference(
                version=raw["version"],
                path=raw["path"],
                schema=raw["schema"],
                rows=raw["rows"],
                sha256=raw["sha256"],
            )
        cached = self._lookup_handle(raw, touch=True)
        return cached if cached is not None else raw

    def _scan_runs(self) -> tuple[list[tuple[int, str, int]], int]:
        """Return (sorted committed [(mtime_ns, rel_path, size)], orphan_temp_count)."""
        committed: list[tuple[int, str, int]] = []
        orphans = 0
        with os.scandir(self.runs_dir) as entries:
            for entry in entries:
                if entry.name.startswith(".agentbuf-"):
                    orphans += 1
                    continue
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    st = entry.stat(follow_symlinks=False)
                    if st.st_size < codec.HEADER_SIZE:
                        continue
                    fd = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    try:
                        if os.read(fd, len(codec.MAGIC)) != codec.MAGIC:
                            continue
                    finally:
                        os.close(fd)
                except OSError:
                    continue
                committed.append((st.st_mtime_ns, f"runs/{entry.name}", st.st_size))
        committed.sort()
        return committed, orphans

    def _auto_prune(self) -> None:
        if any(v is not None for v in self.retention.values()):
            prune(self.root, "runs", **self.retention)

    def _rel_path(self, prefix: str, batch_id: str | None) -> str:
        if batch_id is None:
            return f"runs/{prefix}-{os.urandom(8).hex()}.bin"
        if not batch_id:
            raise ValueError("batch_id must be non-empty")
        return f"runs/{batch_id}.bin"

    def _tool_collect(self, args: dict[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(args, frozenset(("rows", "batch_id", "seed_offset", "tamper_unit")))
        rows = _arg(args, "rows", (int,), required=True)
        if not (0 <= rows <= self.max_rows):
            raise ValueError(f"rows must be between 0 and {self.max_rows}")
        seed_offset = _arg(args, "seed_offset", (int,), default=0)
        tamper_unit = _arg(args, "tamper_unit", (bool,), default=False)
        batch_id = _arg(args, "batch_id", (str,), allow_none=True)
        schema = TAMPERED_UNIT_SCHEMA if tamper_unit else TELEMETRY_SCHEMA
        ref = publish(
            self.root,
            self._rel_path("telemetry", batch_id),
            schema,
            _telemetry_rows(rows, seed_offset),
            sync=self.sync,
        )
        self._remember_ref(ref)
        self._auto_prune()
        return _tool_result(dump_ref(ref).decode("utf-8"))

    def _tool_filter(self, args: dict[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(args, frozenset(("reference", "min_elapsed_ms", "only_ok", "batch_id")))
        ref_input = self._resolve_reference(args)
        min_elapsed = _arg(args, "min_elapsed_ms", (int,), default=0)
        only_ok = _arg(args, "only_ok", (bool,), default=False)
        batch_id = _arg(args, "batch_id", (str,), allow_none=True)
        rel_path = self._rel_path("filtered", batch_id)

        with open_verified(self.root, ref_input, expected_schema=TELEMETRY_SCHEMA) as batch:
            filtered = (
                row
                for row in batch.scan()
                if row[2] >= min_elapsed and (not only_ok or row[3] == 1)
            )
            out_ref = publish(self.root, rel_path, TELEMETRY_SCHEMA, filtered, sync=self.sync)
        self._remember_ref(out_ref)
        self._auto_prune()
        return _tool_result(dump_ref(out_ref).decode("utf-8"))

    def _tool_summarize(self, args: dict[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(args, frozenset(("reference", "start", "stop")))
        ref_input = self._resolve_reference(args)
        start = _arg(args, "start", (int,), allow_none=True)
        stop = _arg(args, "stop", (int,), allow_none=True)

        with open_verified(self.root, ref_input, expected_schema=TELEMETRY_SCHEMA) as batch:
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
                "rows": len(batch),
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
        committed, orphans = self._scan_runs()
        info = {
            "committed_files": len(committed),
            "committed_bytes": sum(size for _, _, size in committed),
            "orphan_temp_files": orphans,
            "sync": self.sync,
            "native_loaded": codec.loaded_native() is not None,
        }
        return _tool_result(json.dumps(info, separators=(",", ":")))

    def _tool_prune(self, args: dict[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(args, frozenset(("max_age_s", "max_bytes", "max_files", "orphan_age_s")))
        res = prune(
            self.root,
            "runs",
            max_age_s=_arg(args, "max_age_s", (int, float), allow_none=True),
            max_bytes=_arg(args, "max_bytes", (int,), allow_none=True),
            max_files=_arg(args, "max_files", (int,), allow_none=True),
            orphan_age_s=_arg(args, "orphan_age_s", (int, float), allow_none=True),
        )
        committed, _ = self._scan_runs()
        summary: dict[str, Any] = {
            "removed_files": res.removed_files,
            "removed_bytes": res.removed_bytes,
            "removed_orphans": res.removed_orphans,
            "remaining_files": res.remaining_files,
            "remaining_bytes": res.remaining_bytes,
            "remaining_paths": [path for _, path, _ in committed[:_MAX_PRUNE_PATHS]],
        }
        if len(committed) > _MAX_PRUNE_PATHS:
            summary["remaining_paths_truncated"] = True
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
            resolved = self._lookup_handle(arguments.get("reference"))
            return _tool_result(
                f"verification_failed:{exc.code}",
                is_error=True,
                detail=_diagnose_error(exc, name, arguments, resolved),
            )
        except FileExistsError:
            bid = arguments.get("batch_id")
            detail = (
                f"target 'runs/{bid}.bin' already exists (omit batch_id or choose a new batch_id)"
                if isinstance(bid, str)
                else "target file already exists"
            )
            return _tool_result("publish_failed:FileExistsError", is_error=True, detail=detail)
        except FileNotFoundError:
            resolved = self._lookup_handle(arguments.get("reference"))
            ref_obj = _lenient_ref_dict(arguments.get("reference"))
            path = resolved.path if resolved is not None else (ref_obj.get("path") if ref_obj else None)
            detail = f"target {path!r} not found" if isinstance(path, str) else "target not found"
            return _tool_result("io_failed:FileNotFoundError", is_error=True, detail=detail)
        except (TypeError, ValueError) as exc:
            return _tool_result(f"invalid_argument:{exc}", is_error=True)
        except OSError as exc:
            return _tool_result(f"io_failed:{type(exc).__name__}", is_error=True, detail=str(exc))

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or type(msg.get("method")) is not str:
            return _rpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")
        if "id" not in msg:
            return None  # Notifications never receive a response.
        req_id = msg["id"]
        method = msg["method"]
        params = {} if msg.get("params") is None else msg["params"]
        if not isinstance(params, dict):
            return _rpc_error(req_id, -32602, "Invalid params: expected object")

        if method == "initialize":
            req_ver = params.get("protocolVersion")
            return _rpc_ok(
                req_id,
                {
                    "protocolVersion": req_ver if req_ver in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    "instructions": SERVER_INSTRUCTIONS,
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
                return _rpc_ok(req_id, self.call_tool(tool_name, tool_args))
            except LookupError as exc:
                return _rpc_error(req_id, -32602, str(exc))
        return _rpc_error(req_id, -32601, f"Method not found: {method}")


def _rpc_ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _write_message(out: Any, payload: dict[str, Any]) -> None:
    out.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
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
                while tail := inp.readline(MAX_RPC_BYTES):
                    if tail.endswith(b"\n"):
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
        if (resp := server.handle_message(msg)) is not None:
            _write_message(out, resp)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=None)
    parser.add_argument("--no-sync", action="store_true")
    parser.add_argument("--no-preload", action="store_true")
    parser.add_argument("--max-rows", type=int, default=1_000_000)
    parser.add_argument("--max-workspace-files", type=int, default=None)
    parser.add_argument("--max-workspace-bytes", type=int, default=None)
    parser.add_argument("--max-file-age-s", type=float, default=None)
    parser.add_argument("--orphan-age-s", type=float, default=None)
    args = parser.parse_args()

    for flag, val in (
        ("--max-rows", args.max_rows),
        ("--max-workspace-files", args.max_workspace_files),
        ("--max-workspace-bytes", args.max_workspace_bytes),
    ):
        if val is not None and val < 0:
            parser.error(f"{flag} must be nonnegative")
    for flag, val in (("--max-file-age-s", args.max_file_age_s), ("--orphan-age-s", args.orphan_age_s)):
        if val is not None and (not math.isfinite(val) or val < 0):
            parser.error(f"{flag} must be finite and nonnegative")

    if not args.no_preload:
        preload(required=False)

    opts = {
        "sync": not args.no_sync,
        "max_rows": args.max_rows,
        "max_workspace_files": args.max_workspace_files,
        "max_workspace_bytes": args.max_workspace_bytes,
        "max_file_age_s": args.max_file_age_s,
        "orphan_age_s": args.orphan_age_s,
    }
    if args.root is not None:
        return serve_stdio(AgentBufMCPServer(args.root, **opts))
    with tempfile.TemporaryDirectory(prefix="agentbuf-mcp-server-") as tmp:
        return serve_stdio(AgentBufMCPServer(Path(tmp), **opts))


if __name__ == "__main__":
    raise SystemExit(main())
