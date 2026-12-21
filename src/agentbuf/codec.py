"""AGBUF001 wire layout, bounded row encoding, and verification."""

import hashlib
import importlib
import json
import math
import re
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from itertools import accumulate, chain, islice
from mmap import mmap
from struct import Struct, calcsize
from struct import error as StructError
from types import GeneratorType

from .errors import IntegrityError, LimitError, StructureError, ValueDomainError

MAGIC = b"AGBUF001"
HEADER_SIZE = 40
MAX_U64 = (1 << 64) - 1
NATIVE_THRESHOLD = 16384
_DEFAULT_LIMIT = 8_388_608
_WIDTHS = {code: calcsize("<" + code) for code in "bhiqd"}
_MAX_SCHEMA_BYTES = 65536
_INVALID_TEXT = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")
_BAD_ITERABLES = (str, bytes, bytearray, memoryview, Mapping, AbstractSet)
_COMMON_ROWS = (list, tuple, GeneratorType)
_TUPLE_OR_LIST = (tuple, list)
_SENTINEL = object()
_ISFINITE = math.isfinite
_native_state: object | bool | None = None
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


def loaded_native():
    return _native_state if _native_state else None


def preload(*, required: bool = False) -> bool:
    """Eagerly load the optional C++23 packing extension for long-lived processes."""
    global _native_state
    if _native_state:
        return True
    try:
        mod = importlib.import_module("agentbuf_native._native")
    except ImportError:
        _native_state = False
        if required:
            raise
        return False
    if not (hasattr(mod, "pack_batch") and hasattr(mod, "pack_record")):
        _native_state = False
        if required:
            raise ImportError("invalid agentbuf_native._native module")
        return False
    _native_state = mod
    return True


def get_native():
    if _native_state is None:
        preload(required=False)
    return _native_state if _native_state else None


def validate_schema(schema) -> tuple[Schema, bytes, str, int, bool]:
    """Validate schema rules and return (schema, canonical_json, codes, stride, has_double)."""
    if type(schema) not in _TUPLE_OR_LIST or not schema:
        raise StructureError("invalid_schema")
    if len(schema) > 256:
        raise LimitError("too_many_columns")
    names = set()
    fields = []
    codes_parts = []
    has_double = False
    stride = 0
    total_len = 0
    for field in schema:
        if type(field) not in _TUPLE_OR_LIST or len(field) != 3:
            raise StructureError("invalid_field")
        name, code, unit = field
        if not valid_text(name) or not name.isidentifier() or name in names:
            raise StructureError("invalid_field_name")
        if type(code) is not str or code not in _WIDTHS:
            raise StructureError("invalid_type_code")
        if code == "d":
            has_double = True
        if not valid_text(unit) or not unit.strip():
            raise StructureError("invalid_unit")
        names.add(name)
        codes_parts.append(code)
        stride += _WIDTHS[code]
        fields.append((name, code, unit))
        total_len += len(name) + len(unit)
    # Bound allocation before UTF-8 JSON encoding for oversized units.
    if total_len > _MAX_SCHEMA_BYTES:
        raise LimitError("schema_too_large")
    fields_t = tuple(fields)
    body = compact_json(fields_t)
    if len(body) > _MAX_SCHEMA_BYTES:
        raise LimitError("schema_too_large")
    return fields_t, body, "".join(codes_parts), stride, has_double


@dataclass(frozen=True, slots=True)
class Layout:
    schema: Schema
    header: bytes
    row: Struct
    bounds: tuple[tuple[int, int | None, int | None], ...]
    codes_bytes: bytes
    offsets: tuple[int, ...]
    double_offsets: bytes

    @classmethod
    def build(cls, schema) -> "Layout":
        fields_t, body, codes, _, has_double = validate_schema(schema)
        header = MAGIC + hashlib.sha256(body).digest()
        offsets = tuple(accumulate((_WIDTHS[code] for code in codes), initial=0))
        double_offsets = (
            b"".join(offsets[i].to_bytes(2, "little") for i, code in enumerate(codes) if code == "d")
            if has_double
            else b""
        )
        bounds = (
            tuple(
                (i, None, None)
                if code == "d"
                else (i, -(1 << (8 * _WIDTHS[code] - 1)), 1 << (8 * _WIDTHS[code] - 1))
                for i, code in enumerate(codes)
            )
            if has_double
            else ()
        )
        return cls(
            fields_t,
            header,
            Struct("<" + codes),
            bounds,
            codes.encode("ascii"),
            offsets,
            double_offsets,
        )

    def projection(self, indices: list[int]) -> Struct:
        """Use padding for skipped fields, retaining a full row stride."""
        if len(indices) == len(self.schema):
            return self.row
        offsets = self.offsets
        parts = ["<"]
        end = 0
        for index in indices:
            parts.append(f"{offsets[index] - end}x{self.schema[index][1]}")
            end = offsets[index + 1]
        parts.append(f"{self.row.size - end}x")
        return Struct("".join(parts))


def _check_double(value) -> None:
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is int:
        try:
            # Built-in float/int equality compares the exact numeric values.
            if float(value) == value:
                return
        except OverflowError:
            pass
    raise ValueDomainError("invalid_double")


def _bounded_cells(row, width: int) -> tuple:
    if isinstance(row, _BAD_ITERABLES):
        raise ValueDomainError("invalid_row")
    try:
        cells = iter(row)
    except TypeError:
        raise ValueDomainError("invalid_row") from None
    return tuple(islice(cells, width + 1))


def _pack_values(values, width: int, bounds, pack) -> bytes:
    if len(values) != width:
        raise ValueDomainError("row_width_mismatch")
    if bounds:
        for i, low, high in bounds:
            value = values[i]
            if low is None:
                _check_double(value)
            elif type(value) is not int or not low <= value < high:
                raise ValueDomainError("invalid_integer")
        return pack(*values)
    # Struct enforces signed ranges, but also accepts bool and __index__.
    for value in values:
        if type(value) is not int:
            raise ValueDomainError("invalid_integer")
    try:
        return pack(*values)
    except (StructError, OverflowError):
        raise ValueDomainError("invalid_integer") from None


def pack_record(layout: Layout, row, native=None) -> bytes:
    width = len(layout.schema)
    if type(row) in _TUPLE_OR_LIST:
        return _pack_values(row, width, layout.bounds, layout.row.pack)
    values = _bounded_cells(row, width)
    if len(values) != width:
        raise ValueDomainError("row_width_mismatch")
    if native is not None:
        rec = native.pack_record(layout.codes_bytes, values)
        if rec is not None:
            return rec
    return _pack_values(values, width, layout.bounds, layout.row.pack)


def pack_python_block(layout: Layout, it, limit: int) -> tuple[bytes, int]:
    width = len(layout.schema)
    bounds = layout.bounds
    pack = layout.row.pack
    parts: list[bytes] = []
    append = parts.append
    if not bounds:
        for row in islice(it, limit):
            values = row if type(row) in _TUPLE_OR_LIST else _bounded_cells(row, width)
            if len(values) != width:
                raise ValueDomainError("row_width_mismatch")
            for value in values:
                if type(value) is not int:
                    raise ValueDomainError("invalid_integer")
            try:
                append(pack(*values))
            except (StructError, OverflowError):
                raise ValueDomainError("invalid_integer") from None
    else:
        isfinite = math.isfinite
        for row in islice(it, limit):
            values = row if type(row) in _TUPLE_OR_LIST else _bounded_cells(row, width)
            if len(values) != width:
                raise ValueDomainError("row_width_mismatch")
            for i, low, high in bounds:
                value = values[i]
                if low is None:
                    if type(value) is float and isfinite(value):
                        continue
                    _check_double(value)
                elif type(value) is not int or not low <= value < high:
                    raise ValueDomainError("invalid_integer")
            append(pack(*values))
    return b"".join(parts), len(parts)


def pack_python_tail(layout: Layout, it, limit: int, prefix: bytes) -> tuple[bytes, int]:
    chunks = [prefix]
    remaining = limit
    chunk_rows = max(4096, 65536 // layout.row.size)
    total = 0
    while remaining > 0:
        step = min(chunk_rows, remaining)
        block, packed = pack_python_block(layout, it, step)
        if packed:
            chunks.append(block)
            total += packed
        remaining -= packed
        if packed < step:
            break
    return b"".join(chunks), total


def _finish_native_fallback(
    native, layout: Layout, it, remaining: int, data: bytes, packed: int, fallback
) -> tuple[bytes, int]:
    chunks = [data, pack_record(layout, fallback, native)]
    added = 1
    remaining -= 1
    chunk_rows = max(4096, 65536 // layout.row.size)
    while remaining > 0:
        step = min(chunk_rows, remaining)
        batch = [pack_record(layout, row, native) for row in islice(it, step)]
        if not batch:
            break
        chunks.append(b"".join(batch))
        added += len(batch)
        remaining -= len(batch)
        if len(batch) < step:
            break
    return b"".join(chunks), packed + added


def pack_with_native(
    native, layout: Layout, it, limit: int, prefix: bytes = b""
) -> tuple[bytes, int]:
    res = native.pack_batch(layout.codes_bytes, layout.row.size, it, limit, prefix)
    if len(res) == 2:
        return res
    data, packed, fallback = res
    return _finish_native_fallback(native, layout, it, limit - packed, data, packed, fallback)


def pack_seq_with_native(
    native, layout: Layout, seq, start_idx: int, limit: int, prefix: bytes = b""
) -> tuple[bytes, int]:
    pack_seq = getattr(native, "pack_seq", None)
    if pack_seq is None:
        return pack_with_native(native, layout, islice(seq, start_idx, None), limit, prefix)
    res = pack_seq(layout.codes_bytes, layout.row.size, seq, start_idx, limit, prefix)
    if len(res) == 2:
        return res
    data, packed, fallback = res
    return _finish_native_fallback(
        native, layout, islice(seq, start_idx + packed + 1, None), limit - packed, data, packed, fallback
    )


def verify(
    data: bytes | mmap, layout: Layout, expected_nbytes: int, sha256: str, *, native=None
) -> None:
    if len(data) != expected_nbytes:
        raise StructureError("size_mismatch")
    if data[:HEADER_SIZE] != layout.header:
        raise StructureError("header_mismatch")
    digest = hashlib.sha256(layout.header)
    double_offsets = layout.double_offsets
    double_fn = (
        getattr(native, "all_finite_doubles", None)
        if (double_offsets and native is not None and math.isfinite is _ISFINITE)
        else None
    )
    floats = (
        layout.projection([i for i, (_, code, _) in enumerate(layout.schema) if code == "d"])
        if (double_offsets and double_fn is None)
        else None
    )
    stride = layout.row.size
    chunk_size = (1 << 20) // stride * stride
    finite = True
    with memoryview(data) as view:
        for offset in range(HEADER_SIZE, expected_nbytes, chunk_size):
            with view[offset : offset + chunk_size] as chunk:
                digest.update(chunk)
                if double_offsets and finite:
                    if double_fn is not None:
                        finite = double_fn(chunk, stride, double_offsets)
                    else:
                        # A Python generator traceback can pin iter_unpack's buffer on interruption.
                        finite = all(
                            map(math.isfinite, chain.from_iterable(floats.iter_unpack(chunk)))
                        )
    if digest.hexdigest() != sha256:
        raise IntegrityError("digest_mismatch")
    if not finite:
        raise ValueDomainError("nonfinite_double")
