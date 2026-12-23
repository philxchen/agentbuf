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
import stat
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
SERVER_VERSION = "0.1.0"
SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL = "2025-03-26"
MAX_RPC_BYTES = 262_144
_REF_KEYS = frozenset(("version", "path", "schema", "rows", "sha256"))
_MAX_CACHED_REFS = 4096
_MAX_PRUNE_PATHS = 16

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
                        "Omit to auto-generate a collision-free identifier; pass a short stem "
                        "to reuse it as a compact handle in follow-up calls."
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
                    "type": ["string", "object"],
                    "description": (
                        "AgentBuf Reference as a raw compact 5-key JSON string, a structured "
                        "5-key JSON object (no string-quote escaping), or a resident batch "
                        "handle ('runs/<batch_id>.bin' or '<batch_id>') issued by this server."
                    ),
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
                    "type": ["string", "object"],
                    "description": (
                        "AgentBuf Reference as a raw compact 5-key JSON string, a structured "
                        "5-key JSON object (no string-quote escaping), or a resident batch "
                        "handle ('runs/<batch_id>.bin' or '<batch_id>') issued by this server."
                    ),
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


def _require_ref_arg(args: dict[str, Any]) -> str | dict[str, Any]:
    if "reference" not in args or args["reference"] is None:
        raise ValueError("missing required argument 'reference'")
    val = args["reference"]
    if type(val) not in (str, dict):
        raise TypeError(
            "argument 'reference' must be a JSON Reference string, 5-key object, or issued batch handle"
        )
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
    return {
        "content": content,
        "isError": is_error,
    }


def _describe_schema_diff(expected: tuple[tuple[str, str, str], ...], got: Any) -> str:
    if not isinstance(got, (list, tuple)):
        return f"expected {len(expected)}-column schema list, got {type(got).__name__}"
    if len(got) != len(expected):
        return f"expected {len(expected)} columns {list(map(list, expected))}, got {len(got)} columns"
    for idx, (exp_col, got_col) in enumerate(zip(expected, got)):
        if not isinstance(got_col, (list, tuple)) or len(got_col) != 3:
            return f"column {idx} malformed: expected {list(exp_col)}, got {got_col!r}"
        exp_name, exp_code, exp_unit = exp_col
        got_name, got_code, got_unit = got_col
        diffs: list[str] = []
        if got_name != exp_name:
            diffs.append(f"name expected {exp_name!r}, got {got_name!r}")
        if got_code != exp_code:
            diffs.append(f"type expected {exp_code!r}, got {got_code!r}")
        if got_unit != exp_unit:
            diffs.append(f"unit expected {exp_unit!r}, got {got_unit!r}")
        if diffs:
            return f"column {exp_name!r} mismatch ({'; '.join(diffs)})"
    return "schema does not match expected telemetry schema"


def _parse_ref_dict_lenient(raw: Any) -> dict[str, Any] | None:
    if type(raw) is dict:
        return raw
    if type(raw) is str and raw.lstrip().startswith("{"):
        try:
            obj = json.loads(raw)
        except ValueError:
            return None
        if isinstance(obj, dict):
            return obj
    return None


def _diagnose_agentbuf_error(
    exc: AgentBufError,
    tool_name: str,
    arguments: dict[str, Any],
    resolved_ref: Reference | None,
) -> str:
    ref_arg = arguments.get("reference")
    ref_obj = _parse_ref_dict_lenient(ref_arg)
    code = exc.code

    if code == "invalid_sha256":
        sha = resolved_ref.sha256 if resolved_ref is not None else (
            ref_obj.get("sha256") if ref_obj is not None else None
        )
        if type(sha) is not str:
            return f"field 'sha256' must be str, got {type(sha).__name__}"
        if len(sha) != 64:
            return f"field 'sha256' must be 64 lowercase hex digits, got {len(sha)} chars"
        return "field 'sha256' must contain only lowercase hex digits [0-9a-f]"

    if code == "schema_mismatch":
        got_schema = resolved_ref.schema if resolved_ref is not None else (
            ref_obj.get("schema") if ref_obj is not None else None
        )
        return _describe_schema_diff(TELEMETRY_SCHEMA, got_schema)

    if code == "invalid_reference":
        if ref_obj is not None:
            missing = sorted(_REF_KEYS - set(ref_obj.keys()))
            extra = sorted(set(ref_obj.keys()) - _REF_KEYS)
            return (
                f"reference must contain exact keys {sorted(_REF_KEYS)}; "
                f"missing={missing}, extra={extra}"
            )
        return f"reference top-level value must be a JSON object with keys {sorted(_REF_KEYS)}"

    if code == "invalid_json":
        if isinstance(ref_arg, str):
            if ref_arg.startswith("\ufeff"):
                return "UTF-8 BOM prefix is forbidden in JSON reference"
            if not ref_arg.lstrip().startswith("{"):
                return (
                    f"reference {ref_arg[:64]!r} is neither valid 5-key JSON nor an active handle "
                    "issued by this server session"
                )
        return "malformed UTF-8 JSON, trailing content, or non-finite constant (NaN/Infinity)"

    if code == "duplicate_json_key":
        return "reference JSON contains duplicate keys (rejected fail-closed)"

    if code == "invalid_path_component":
        bad_path: Any = None
        if tool_name in ("collect_telemetry", "filter_telemetry") and isinstance(
            arguments.get("batch_id"), str
        ):
            bad_path = f"runs/{arguments['batch_id']}.bin"
        elif resolved_ref is not None:
            bad_path = resolved_ref.path
        elif ref_obj is not None:
            bad_path = ref_obj.get("path")
        prefix = f"invalid relative path {bad_path!r}" if bad_path is not None else "invalid relative path"
        return f"{prefix}: empty segments, '.', '..', '\\\\', control chars, and >255-byte segments are rejected"

    if code == "digest_mismatch":
        path = resolved_ref.path if resolved_ref is not None else (
            ref_obj.get("path") if ref_obj is not None else None
        )
        rows = resolved_ref.rows if resolved_ref is not None else (
            ref_obj.get("rows") if ref_obj is not None else None
        )
        sha = resolved_ref.sha256 if resolved_ref is not None else (
            ref_obj.get("sha256") if ref_obj is not None else None
        )
        sha_prefix = sha[:16] if isinstance(sha, str) else "?"
        return (
            f"on-disk SHA-256 for {path!r} (rows={rows}) does not match reference sha256 prefix {sha_prefix!r}"
        )

    if code == "size_mismatch":
        return "on-disk file byte length does not match expected 40 + rows * 17 bytes"
    if code == "header_mismatch":
        return "40-byte AGBUF001 header on disk does not match expected schema digest"
    if code == "unsupported_version":
        return "reference 'version' must be exact integer 1"
    if code == "invalid_rows":
        return "reference 'rows' must be an exact nonnegative integer within u64 range"
    if code == "batch_too_large":
        return "batch byte size exceeds configured limit or u64 range"
    if code == "reference_too_large":
        return "raw JSON reference exceeds UTF-8 byte budget"
    if code == "nonfinite_double":
        return "payload contains NaN or +-Infinity float64 value"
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
        self.max_workspace_files = max_workspace_files
        self.max_workspace_bytes = max_workspace_bytes
        self.max_file_age_s = max_file_age_s
        self.orphan_age_s = orphan_age_s
        self._refs_by_path: OrderedDict[str, Reference] = OrderedDict()
        self._refs_by_stem: dict[str, Reference] = {}

    def _remember_ref(self, ref: Reference) -> None:
        if ref.path is None:
            return
        self._refs_by_path[ref.path] = ref
        self._refs_by_path.move_to_end(ref.path)
        if ref.path.startswith("runs/") and ref.path.endswith(".bin"):
            stem = ref.path[len("runs/") : -len(".bin")]
            if stem and not stem.lstrip().startswith("{"):
                self._refs_by_stem[stem] = ref
        while len(self._refs_by_path) > _MAX_CACHED_REFS:
            old_path, old_ref = self._refs_by_path.popitem(last=False)
            if old_path.startswith("runs/") and old_path.endswith(".bin"):
                old_stem = old_path[len("runs/") : -len(".bin")]
                if self._refs_by_stem.get(old_stem) is old_ref:
                    self._refs_by_stem.pop(old_stem, None)

    def _lookup_handle(self, raw: Any, *, touch: bool = False) -> Reference | None:
        if type(raw) is not str or raw.lstrip().startswith("{"):
            return None
        if raw in self._refs_by_path:
            ref = self._refs_by_path[raw]
            if touch:
                self._refs_by_path.move_to_end(raw)
            return ref
        if raw in self._refs_by_stem:
            ref = self._refs_by_stem[raw]
            if touch and ref.path is not None and ref.path in self._refs_by_path:
                self._refs_by_path.move_to_end(ref.path)
            return ref
        return None

    def _resolve_reference(self, args: dict[str, Any]) -> tuple[Reference | str, Reference | None]:
        raw = _require_ref_arg(args)
        if type(raw) is dict:
            if raw.keys() != _REF_KEYS:
                raise StructureError("invalid_reference")
            ref = Reference(
                version=raw["version"],
                path=raw["path"],
                schema=raw["schema"],
                rows=raw["rows"],
                sha256=raw["sha256"],
            )
            return ref, ref
        assert type(raw) is str
        cached = self._lookup_handle(raw, touch=True)
        if cached is not None:
            return cached, cached
        return raw, None

    def _list_remaining_paths(self, limit: int = _MAX_PRUNE_PATHS) -> tuple[list[str], bool]:
        items: list[tuple[int, str]] = []
        dir_fd = os.open(self.runs_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name in os.listdir(dir_fd):
                if name.startswith(".agentbuf-"):
                    continue
                try:
                    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                    if not stat.S_ISREG(st.st_mode) or st.st_size < codec.HEADER_SIZE:
                        continue
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
                    try:
                        if os.read(fd, len(codec.MAGIC)) != codec.MAGIC:
                            continue
                    finally:
                        os.close(fd)
                except OSError:
                    continue
                items.append((st.st_mtime_ns, f"runs/{name}"))
        finally:
            os.close(dir_fd)
        items.sort()
        truncated = len(items) > limit
        return [path for _, path in items[:limit]], truncated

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
        self._remember_ref(ref)
        self._auto_prune()
        return _tool_result(dump_ref(ref).decode("utf-8"))

    def _tool_filter(self, args: dict[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(args, frozenset(("reference", "min_elapsed_ms", "only_ok", "batch_id")))
        ref_input, _ = self._resolve_reference(args)
        min_elapsed = _require_int(args, "min_elapsed_ms", default=0)
        only_ok = _require_bool(args, "only_ok", default=False)
        batch_id = _require_str(args, "batch_id", required=False)
        rel_path = self._rel_path("filtered", batch_id)

        with open_verified(self.root, ref_input, expected_schema=TELEMETRY_SCHEMA) as batch:
            def filtered_rows() -> Iterator[tuple[int | float, ...]]:
                for row in batch.scan():
                    if row[2] >= min_elapsed and (not only_ok or row[3] == 1):
                        yield row

            out_ref = publish(
                self.root, rel_path, TELEMETRY_SCHEMA, filtered_rows(), sync=self.sync
            )
        self._remember_ref(out_ref)
        self._auto_prune()
        return _tool_result(dump_ref(out_ref).decode("utf-8"))

    def _tool_summarize(self, args: dict[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(args, frozenset(("reference", "start", "stop")))
        ref_input, _ = self._resolve_reference(args)
        start = _require_optional_int(args, "start")
        stop = _require_optional_int(args, "stop")

        with open_verified(self.root, ref_input, expected_schema=TELEMETRY_SCHEMA) as batch:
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
        remaining_paths, truncated = self._list_remaining_paths()
        summary: dict[str, Any] = {
            "removed_files": res.removed_files,
            "removed_bytes": res.removed_bytes,
            "removed_orphans": res.removed_orphans,
            "remaining_files": res.remaining_files,
            "remaining_bytes": res.remaining_bytes,
            "remaining_paths": remaining_paths,
        }
        if truncated:
            summary["remaining_paths_truncated"] = True
        return _tool_result(json.dumps(summary, separators=(",", ":")))

    def _peek_resolved_ref(self, arguments: dict[str, Any]) -> Reference | None:
        return self._lookup_handle(arguments.get("reference"), touch=False)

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
            resolved_ref = self._peek_resolved_ref(arguments)
            detail = _diagnose_agentbuf_error(exc, name, arguments, resolved_ref)
            return _tool_result(f"verification_failed:{exc.code}", is_error=True, detail=detail)
        except FileExistsError:
            batch_id = arguments.get("batch_id")
            detail = (
                f"target 'runs/{batch_id}.bin' already exists (exclusive publish forbids overwriting; "
                "omit batch_id or choose a new batch_id)"
                if isinstance(batch_id, str)
                else "target file already exists"
            )
            return _tool_result("publish_failed:FileExistsError", is_error=True, detail=detail)
        except FileNotFoundError:
            resolved_ref = self._peek_resolved_ref(arguments)
            ref_obj = _parse_ref_dict_lenient(arguments.get("reference"))
            target_path = (
                resolved_ref.path
                if resolved_ref is not None
                else (ref_obj.get("path") if ref_obj is not None else None)
            )
            detail = (
                f"target {target_path!r} not found (may have been pruned or not yet published)"
                if isinstance(target_path, str)
                else "target file or directory not found"
            )
            return _tool_result("io_failed:FileNotFoundError", is_error=True, detail=detail)
        except (TypeError, ValueError) as exc:
            return _tool_result(f"invalid_argument:{exc}", is_error=True)
        except OSError as exc:
            return _tool_result(f"io_failed:{type(exc).__name__}", is_error=True, detail=str(exc))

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
