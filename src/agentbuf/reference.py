"""Canonical v1 JSON references, independent of payload storage."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, NoReturn

from .codec import (
    HEADER_SIZE,
    MAX_U64,
    Layout,
    Schema,
    SchemaInput,
    check_budget,
    compact_json,
    valid_text,
    validate_schema,
)
from .errors import LimitError, PathError, StructureError, VersionError

VERSION = 1
_REQUIRED = frozenset(("version", "path", "schema", "rows", "sha256"))
_HEX = "0123456789abcdef"


def path_components(path: str) -> tuple[str, ...]:
    if type(path) is not str:
        raise StructureError("invalid_path_type")
    parts = tuple(path.split("/"))
    for part in parts:
        if (
            part in ("", ".", "..")
            or "\\" in part
            or not valid_text(part)
            or len(part.encode("utf-8")) > 255
        ):
            raise PathError("invalid_path_component")
    return parts


@dataclass(frozen=True, slots=True)
class Reference:
    """Immutable canonical v1 metadata. A null path denotes an in-memory batch."""

    version: int
    path: str | None
    schema: Schema
    rows: int
    sha256: str

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version != VERSION:
            raise VersionError("unsupported_version")
        if self.path is not None:
            path_components(self.path)
        fields_t, _, _, stride, _ = validate_schema(self.schema)
        object.__setattr__(self, "schema", fields_t)
        if type(self.rows) is not int or not (0 <= self.rows <= MAX_U64):
            raise StructureError("invalid_rows")
        if HEADER_SIZE + self.rows * stride > MAX_U64:
            raise LimitError("batch_too_large")
        if type(self.sha256) is not str or len(self.sha256) != 64 or self.sha256.strip(_HEX):
            raise StructureError("invalid_sha256")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise StructureError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(_: str) -> NoReturn:
    raise StructureError("invalid_json")


def parse_ref(raw: str | bytes, *, max_ref_bytes: int = 131_072) -> Reference:
    """Parse one strict UTF-8 JSON reference, rejecting duplicates at every depth."""
    check_budget(max_ref_bytes)
    if type(raw) not in (str, bytes):
        raise TypeError("expected a JSON str or bytes")
    if len(raw) > max_ref_bytes:
        raise LimitError("reference_too_large")
    try:
        if isinstance(raw, bytes):
            if raw.startswith(b"\xef\xbb\xbf"):
                raise StructureError("invalid_json")
            text = raw.decode("utf-8")
        else:
            if raw.startswith("\ufeff"):
                raise StructureError("invalid_json")
            if len(raw.encode("utf-8")) > max_ref_bytes:
                raise LimitError("reference_too_large")
            text = raw
        obj = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise StructureError("invalid_json") from None
    if not isinstance(obj, dict) or obj.keys() != _REQUIRED:
        raise StructureError("invalid_reference")
    return Reference(
        version=obj["version"],
        path=obj["path"],
        schema=obj["schema"],
        rows=obj["rows"],
        sha256=obj["sha256"],
    )


def check_read(
    ref: Reference | str | bytes,
    expected_schema: SchemaInput,
    max_bytes: int | None,
    *,
    file: bool,
) -> tuple[Reference, Layout, int]:
    """Apply both transports' checks in the same order before any payload access."""
    if not file or max_bytes is not None:
        check_budget(max_bytes)  # type: ignore[arg-type]
    layout = Layout.build(expected_schema)
    parsed = ref if type(ref) is Reference else parse_ref(ref)  # type: ignore[arg-type]
    if file != (parsed.path is not None):
        raise StructureError("missing_path" if file else "unexpected_path")
    if layout.schema != parsed.schema:
        raise StructureError("schema_mismatch")
    expected_nbytes = HEADER_SIZE + parsed.rows * layout.row.size
    if expected_nbytes > MAX_U64 or (max_bytes is not None and expected_nbytes > max_bytes):
        raise LimitError("batch_too_large")
    return parsed, layout, expected_nbytes


def dump_ref(ref: Reference) -> bytes:
    """Serialize a reference as compact UTF-8 JSON."""
    if type(ref) is not Reference:
        raise TypeError("expected a Reference")
    return compact_json(
        {
            "version": ref.version,
            "path": ref.path,
            "schema": ref.schema,
            "rows": ref.rows,
            "sha256": ref.sha256,
        }
    )
