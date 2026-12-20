"""Versioned JSON references, independent of the payload format."""

import json
import re
from dataclasses import dataclass

from .codec import FORMAT, Layout, Schema, check_budget, compact_json, valid_text
from .errors import LimitError, PathError, StructureError, VersionError

REF_VERSION = 1
_REQUIRED = {"ref_version", "format", "schema", "rows", "nbytes", "sha256"}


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
    """Immutable v1 metadata. A missing path denotes an in-memory batch."""

    ref_version: int
    format: str
    path: str | None
    schema: Schema
    rows: int
    nbytes: int
    sha256: str

    def __post_init__(self):
        if type(self.ref_version) is not int or self.ref_version != REF_VERSION:
            raise VersionError("unsupported_ref_version")
        if type(self.format) is not str or self.format != FORMAT:
            raise VersionError("unsupported_format")
        if self.path is not None:
            path_components(self.path)
        layout = Layout.build(self.schema)
        object.__setattr__(self, "schema", layout.schema)
        if type(self.rows) is not int or self.rows < 0:
            raise StructureError("invalid_rows")
        if (
            type(self.nbytes) is not int
            or self.nbytes != len(layout.header) + self.rows * layout.row.size
        ):
            raise StructureError("invalid_nbytes")
        if type(self.sha256) is not str or not re.fullmatch("[0-9a-f]{64}", self.sha256):
            raise StructureError("invalid_sha256")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise StructureError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(_):
    raise StructureError("invalid_json_constant")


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
                raise StructureError("invalid_bom")
            raw = raw.decode("utf-8")
        elif len(raw.encode("utf-8")) > max_ref_bytes:
            raise LimitError("reference_too_large")
        obj = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise StructureError("invalid_json") from None
    if not isinstance(obj, dict):
        raise StructureError("invalid_reference")
    if obj.keys() == _REQUIRED:
        obj["path"] = None
    elif obj.keys() != _REQUIRED | {"path"} or obj["path"] is None:
        raise StructureError("invalid_reference_fields")
    return Reference(**obj)


def check_read(ref, expected_schema, max_bytes, *, file: bool) -> tuple[Reference, Layout]:
    """Apply both transports' checks in the same order before any payload access."""
    if not file or max_bytes is not None:
        check_budget(max_bytes)
    layout = Layout.build(expected_schema)
    if type(ref) is not Reference:
        ref = parse_ref(ref)
    if file != (ref.path is not None):
        raise StructureError("missing_path" if file else "unexpected_path")
    if layout.schema != ref.schema:
        raise StructureError("schema_mismatch")
    if max_bytes is not None and ref.nbytes > max_bytes:
        raise LimitError("batch_too_large")
    return ref, layout


def dump_ref(ref: Reference) -> bytes:
    """Serialize a reference as compact UTF-8, omitting absent paths."""
    if type(ref) is not Reference:
        raise TypeError("expected a Reference")
    fields: dict[str, object] = {"ref_version": ref.ref_version, "format": ref.format}
    if ref.path is not None:
        fields["path"] = ref.path
    fields.update(schema=ref.schema, rows=ref.rows, nbytes=ref.nbytes, sha256=ref.sha256)
    return compact_json(fields)
