"""ISRROW01 wire layout, bounded row encoding and verification."""

import hashlib
import json
import math
import re
from collections.abc import Iterator, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from itertools import islice
from mmap import mmap
from struct import Struct, calcsize
from struct import error as StructError

from .errors import IntegrityError, LimitError, StructureError, ValueDomainError

FORMAT = "ISRROW01"
_PREFIX = Struct("<8sI")
_WIDTHS = {code: calcsize("<" + code) for code in "bhiqd"}
_MAX_SCHEMA_BYTES = 65536
_INVALID_TEXT = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")
_BAD_ITERABLES = (str, bytes, bytearray, memoryview, Mapping, AbstractSet)
Schema = tuple[tuple[str, str, str], ...]


def check_budget(value: int) -> None:
    if type(value) is not int:
        raise TypeError("budget must be an int")
    if value < 0:
        raise ValueError("budget must be nonnegative")


def compact_json(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def valid_text(value: str) -> bool:
    return type(value) is str and not _INVALID_TEXT.search(value)


def normalize_schema(schema) -> Schema:
    if not isinstance(schema, (list, tuple)) or not schema:
        raise StructureError("invalid_schema")
    if len(schema) > 256:
        raise LimitError("too_many_columns")
    names = set()
    fields = []
    for field in schema:
        if not isinstance(field, (list, tuple)) or len(field) != 3:
            raise StructureError("invalid_field")
        name, code, unit = field
        if not valid_text(name) or not name.isidentifier() or name in names:
            raise StructureError("invalid_field_name")
        if type(code) is not str or code not in _WIDTHS:
            raise StructureError("invalid_type_code")
        if not valid_text(unit) or not unit.strip():
            raise StructureError("invalid_unit")
        names.add(name)
        fields.append((name, code, unit))
    return tuple(fields)


@dataclass(frozen=True, slots=True)
class Layout:
    schema: Schema
    header: bytes
    row: Struct
    offsets: tuple[int, ...]

    @classmethod
    def build(cls, schema) -> "Layout":
        fields = normalize_schema(schema)
        # Bound allocation even for caller-supplied schemas with very long units.
        if sum(len(name) + len(unit) for name, _, unit in fields) > _MAX_SCHEMA_BYTES:
            raise LimitError("schema_too_large")
        body = compact_json(fields)
        if len(body) > _MAX_SCHEMA_BYTES:
            raise LimitError("schema_too_large")
        header = _PREFIX.pack(FORMAT.encode("ascii"), len(body)) + body
        codes = "".join(code for _, code, _ in fields)
        offsets = []
        position = 0
        for code in codes:
            offsets.append(position)
            position += _WIDTHS[code]
        return cls(fields, header, Struct("<" + codes), tuple(offsets))

    def projection(self, indices: list[int]) -> Struct:
        """Use padding for skipped fields, retaining a full row stride."""
        parts = ["<"]
        position = 0
        for index in indices:
            offset = self.offsets[index]
            if offset > position:
                parts.append(f"{offset - position}x")
            code = self.schema[index][1]
            parts.append(code)
            position = offset + _WIDTHS[code]
        if position < self.row.size:
            parts.append(f"{self.row.size - position}x")
        return Struct("".join(parts))


def _check_double(value) -> None:
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is int:
        try:
            converted = float(value)
        except OverflowError:
            raise ValueDomainError("inexact_double") from None
        if math.isfinite(converted) and int(converted) == value:
            return
    raise ValueDomainError("invalid_double")


def _bounded_cells(row, width: int) -> tuple:
    if isinstance(row, _BAD_ITERABLES):
        raise ValueDomainError("invalid_row")
    try:
        cells = iter(row)
    except TypeError:
        raise ValueDomainError("invalid_row") from None
    return tuple(islice(cells, width + 1))


def encoded_rows(layout: Layout, rows, max_rows: int | None = None) -> Iterator[bytes]:
    if isinstance(rows, _BAD_ITERABLES):
        raise TypeError("rows must be an ordered iterable of records")
    width = len(layout.schema)
    pack = layout.row.pack
    bounds = None
    if "d" in layout.row.format:
        # Mixed rows must report the first invalid cell in schema order.
        bounds = [
            None if code == "d" else 1 << (8 * _WIDTHS[code] - 1) for _, code, _ in layout.schema
        ]
    for index, row in enumerate(rows):
        if max_rows is not None and index >= max_rows:
            raise LimitError("batch_too_large")
        values = row if type(row) is tuple or type(row) is list else _bounded_cells(row, width)
        if len(values) != width:
            raise ValueDomainError("row_width_mismatch")
        if bounds is None:
            # Struct enforces signed ranges, but also accepts bool and __index__.
            for value in values:
                if type(value) is not int:
                    raise ValueDomainError("invalid_integer")
            try:
                record = pack(*values)
            except (StructError, OverflowError):
                raise ValueDomainError("invalid_integer") from None
        else:
            for value, bound in zip(values, bounds):
                if bound is None:
                    _check_double(value)
                elif type(value) is not int or not -bound <= value < bound:
                    raise ValueDomainError("invalid_integer")
            record = pack(*values)
        yield record


def verify(data: bytes | mmap, layout: Layout, nbytes: int, sha256: str) -> None:
    # The reference already binds nbytes to the exact header, row count and stride.
    if len(data) != nbytes:
        raise StructureError("size_mismatch")
    start = len(layout.header)
    if data[:start] != layout.header:
        raise StructureError("header_mismatch")
    digest = hashlib.sha256(layout.header)
    doubles = [i for i, (_, code, _) in enumerate(layout.schema) if code == "d"]
    floats = layout.projection(doubles) if doubles else None
    stride = layout.row.size
    chunk_size = (1 << 20) // stride * stride
    finite = True
    with memoryview(data) as view:
        for offset in range(start, nbytes, chunk_size):
            with view[offset : offset + chunk_size] as chunk:
                digest.update(chunk)
                if floats and finite:
                    finite = all(math.isfinite(v) for row in floats.iter_unpack(chunk) for v in row)
    if digest.hexdigest() != sha256:
        raise IntegrityError("digest_mismatch")
    if not finite:
        raise ValueDomainError("nonfinite_double")
