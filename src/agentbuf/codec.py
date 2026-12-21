"""ISRROW01 wire layout, bounded row encoding and verification."""

import hashlib
import importlib
import json
import math
import re
from collections.abc import Iterator, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from itertools import accumulate, chain, islice
from mmap import mmap
from struct import Struct, calcsize
from struct import error as StructError
from types import GeneratorType

from .errors import IntegrityError, LimitError, StructureError, ValueDomainError

FORMAT = "ISRROW01"
NATIVE_THRESHOLD = 16384
_DEFAULT_LIMIT = 8_388_608
_PREFIX = Struct("<8sI")
_WIDTHS = {code: calcsize("<" + code) for code in "bhiqd"}
_MAX_SCHEMA_BYTES = 65536
_INVALID_TEXT = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")
_BAD_ITERABLES = (str, bytes, bytearray, memoryview, Mapping, AbstractSet)
_COMMON_ROWS = (list, tuple, GeneratorType)
_TUPLE_OR_LIST = (tuple, list)
_SENTINEL = object()
_LAYOUT_ID_CACHE: dict[int, tuple[tuple, "Layout"]] = {}
_LAYOUT_VAL_CACHE: dict[tuple, "Layout"] = {}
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
    if type(value) is not str:
        return False
    if value.isascii():
        return value.isprintable()
    return not _INVALID_TEXT.search(value)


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


def _schema_sequence(value, limit: int):
    if type(value) in _TUPLE_OR_LIST:
        return value
    if isinstance(value, _TUPLE_OR_LIST) and not isinstance(value, _BAD_ITERABLES):
        # A subclass can override both iteration and length. Bound what we consume.
        return tuple(islice(value, limit + 1))
    return ()


def normalize_schema(schema) -> Schema:
    return Layout.build(schema).schema


@dataclass(frozen=True, slots=True)
class Layout:
    schema: Schema
    header: bytes
    body: bytes
    row: Struct
    bounds: tuple[tuple[int, int | None, int | None], ...]
    ref_prefix: bytes
    codes_bytes: bytes
    fast_int_pack: object | None
    default_max_rows: int

    @property
    def offsets(self) -> tuple[int, ...]:
        return tuple(accumulate((_WIDTHS[code] for _, code, _ in self.schema), initial=0))

    @classmethod
    def build(cls, schema) -> "Layout":
        if type(schema) is tuple:
            entry = _LAYOUT_ID_CACHE.get(id(schema))
            if entry is not None and entry[0] is schema:
                return entry[1]
        seq = schema if type(schema) in _TUPLE_OR_LIST else _schema_sequence(schema, 256)
        if not seq:
            raise StructureError("invalid_schema")
        if len(seq) > 256:
            raise LimitError("too_many_columns")
        names = set()
        parts = []
        codes_parts = []
        fast_json = True
        has_double = False
        immutable = type(schema) is tuple
        fields = None if immutable else []
        total_len = 0
        for idx, field in enumerate(seq):
            if type(field) is not tuple:
                if immutable:
                    immutable = False
                    fields = list(seq[:idx])
                if type(field) is not list:
                    field = _schema_sequence(field, 3)
            if len(field) != 3:
                raise StructureError("invalid_field")
            name, code, unit = field
            if type(name) is not str or not name.isidentifier() or name in names:
                raise StructureError("invalid_field_name")
            if not name.isascii():
                if _INVALID_TEXT.search(name):
                    raise StructureError("invalid_field_name")
                fast_json = False
            if type(code) is not str or code not in _WIDTHS:
                raise StructureError("invalid_type_code")
            if code == "d":
                has_double = True
            if type(unit) is not str:
                raise StructureError("invalid_unit")
            if unit.isascii():
                if not unit or not unit.isprintable() or (unit[0] == " " and not unit.strip()):
                    raise StructureError("invalid_unit")
                if fast_json:
                    if '"' in unit or "\\" in unit:
                        fast_json = False
                    else:
                        parts.append(f'["{name}","{code}","{unit}"]')
            else:
                if _INVALID_TEXT.search(unit) or not unit.strip():
                    raise StructureError("invalid_unit")
                fast_json = False
            names.add(name)
            codes_parts.append(code)
            if not immutable:
                fields.append(field if type(field) is tuple else (name, code, unit))
            total_len += len(name) + len(unit)
        fields_t = schema if immutable else tuple(fields)
        cached = _LAYOUT_VAL_CACHE.get(fields_t)
        if cached is not None:
            if immutable:
                if len(_LAYOUT_ID_CACHE) >= 32:
                    _LAYOUT_ID_CACHE.clear()
                _LAYOUT_ID_CACHE[id(schema)] = (schema, cached)
            return cached
        # Bound allocation even for caller-supplied schemas with very long units.
        if total_len > _MAX_SCHEMA_BYTES:
            raise LimitError("schema_too_large")
        body = (
            ("[" + ",".join(parts) + "]").encode("ascii") if fast_json else compact_json(fields_t)
        )
        if len(body) > _MAX_SCHEMA_BYTES:
            raise LimitError("schema_too_large")
        header = _PREFIX.pack(b"ISRROW01", len(body)) + body
        codes = "".join(codes_parts)
        row_struct = Struct("<" + codes)
        bounds_list = []
        if has_double:
            for i, code in enumerate(codes):
                if code == "d":
                    bounds_list.append((i, None, None))
                else:
                    limit = 1 << (8 * _WIDTHS[code] - 1)
                    bounds_list.append((i, -limit, limit))
            fast_int = None
        else:
            fast_int = _INT_PACKERS[len(fields_t)] if len(fields_t) <= 8 else None
        ref_prefix = b'{"ref_version":1,"format":"ISRROW01","schema":' + body
        layout = cls(
            fields_t,
            header,
            body,
            row_struct,
            tuple(bounds_list),
            ref_prefix,
            codes.encode("ascii"),
            fast_int,
            (_DEFAULT_LIMIT - len(header)) // row_struct.size,
        )
        if len(_LAYOUT_VAL_CACHE) >= 32:
            _LAYOUT_VAL_CACHE.clear()
        _LAYOUT_VAL_CACHE[fields_t] = layout
        if immutable:
            if len(_LAYOUT_ID_CACHE) >= 32:
                _LAYOUT_ID_CACHE.clear()
            _LAYOUT_ID_CACHE[id(schema)] = (schema, layout)
        return layout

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
            raise ValueDomainError("inexact_double") from None
    raise ValueDomainError("invalid_double")


def _bounded_cells(row, width: int) -> tuple:
    if isinstance(row, _BAD_ITERABLES):
        raise ValueDomainError("invalid_row")
    try:
        cells = iter(row)
    except TypeError:
        raise ValueDomainError("invalid_row") from None
    return tuple(islice(cells, width + 1))


def slow_record(row, width: int, bounds, pack) -> bytes:
    values = row if type(row) in _TUPLE_OR_LIST else _bounded_cells(row, width)
    if len(values) != width:
        raise ValueDomainError("row_width_mismatch")
    if bounds:
        for i, low, high in bounds:
            value = values[i]
            if low is None:
                _check_double(value)
            elif type(value) is not int or not low <= value < high:
                raise ValueDomainError("invalid_integer")
    else:
        # Struct enforces signed ranges, but also accepts bool and __index__.
        for value in values:
            if type(value) is not int:
                raise ValueDomainError("invalid_integer")
    try:
        return pack(*values)
    except (StructError, OverflowError):
        raise ValueDomainError("invalid_integer") from None


def encoded_rows(layout: Layout, rows, max_rows: int | None = None) -> Iterator[bytes]:
    if type(rows) not in _COMMON_ROWS and isinstance(rows, _BAD_ITERABLES):
        raise TypeError("rows must be an ordered iterable of records")
    width = len(layout.schema)
    pack = layout.row.pack
    bounds = layout.bounds
    for index, row in enumerate(rows):
        if max_rows is not None and index >= max_rows:
            raise LimitError("batch_too_large")
        yield slow_record(row, width, bounds, pack)


def pack_slow_tail(
    layout: Layout,
    first_row,
    it,
    remaining: int,
    chunks: list[bytes],
    *,
    has_first: bool = True,
    native=None,
    total_so_far: int = 0,
) -> int:
    """Pack remaining rows with bounded memory chunks and optional native fallback."""
    width = len(layout.schema)
    pack = layout.row.pack
    bounds = layout.bounds
    codes = layout.codes_bytes
    chunk_rows = max(4096, 65536 // layout.row.size)
    parts: list[bytes] = []
    append = parts.append
    added = 0
    if native is None:
        native = loaded_native()

    if has_first:
        if type(first_row) in _TUPLE_OR_LIST:
            append(slow_record(first_row, width, bounds, pack))
        else:
            values = _bounded_cells(first_row, width)
            if len(values) != width:
                raise ValueDomainError("row_width_mismatch")
            rec = native.pack_record(codes, values) if native is not None else None
            append(rec if rec is not None else slow_record(values, width, bounds, pack))
        added += 1
        remaining -= 1
    while remaining > 0:
        step = min(chunk_rows, remaining)
        if native is None and total_so_far + added >= NATIVE_THRESHOLD:
            native = get_native()
        before = added
        if native is not None:
            pack_record = native.pack_record
            for row in islice(it, step):
                if type(row) in _TUPLE_OR_LIST:
                    rec = pack_record(codes, row)
                    append(rec if rec is not None else slow_record(row, width, bounds, pack))
                else:
                    values = _bounded_cells(row, width)
                    if len(values) != width:
                        raise ValueDomainError("row_width_mismatch")
                    rec = pack_record(codes, values)
                    append(rec if rec is not None else slow_record(values, width, bounds, pack))
                added += 1
        elif not bounds:
            for row in islice(it, step):
                append(slow_record(row, width, bounds, pack))
                added += 1
        else:
            isfinite = math.isfinite
            for row in islice(it, step):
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
                added += 1
        if parts:
            chunks.append(b"".join(parts))
            parts.clear()
        remaining -= added - before
        if added - before < step:
            break
    return added


def pack_with_native(
    native, layout: Layout, it, remaining: int, prefix: bytes, prior_count: int = 0
) -> tuple[bytes, int]:
    res = native.pack_batch(layout.codes_bytes, layout.row.size, it, remaining, prefix)
    if len(res) == 2:
        data, packed = res
        total = prior_count + packed
        if packed == remaining:
            for _ in it:
                raise LimitError("batch_too_large")
        return data, total
    data, packed, fallback = res
    chunks = [data]
    added = pack_slow_tail(
        layout,
        fallback,
        it,
        remaining - packed,
        chunks,
        has_first=True,
        native=native,
        total_so_far=prior_count + packed,
    )
    total = prior_count + packed + added
    if packed + added == remaining:
        for _ in it:
            raise LimitError("batch_too_large")
    return b"".join(chunks), total


def pack_large_tail(
    layout: Layout, prefix: bytes, count: int, it, max_rows: int, py_tail=None
) -> tuple[bytes, int]:
    next_row = next(it, _SENTINEL)
    if next_row is _SENTINEL:
        return prefix, count
    extra = slow_record(next_row, len(layout.schema), layout.bounds, layout.row.pack)
    count += 1
    if count == max_rows:
        for _ in it:
            raise LimitError("batch_too_large")
        return prefix + extra, count
    native = get_native()
    if native is not None:
        return pack_with_native(native, layout, it, max_rows - count, prefix + extra, count)
    chunks = [prefix, extra]
    if py_tail is not None:
        added = py_tail(layout, it, max_rows - count, chunks, count)
    else:
        added = pack_slow_tail(
            layout, None, it, max_rows - count, chunks, has_first=False, total_so_far=count
        )
    count += added
    if count == max_rows:
        for _ in it:
            raise LimitError("batch_too_large")
    return b"".join(chunks), count


def _build_int_packer(width: int):
    # Unpacking fixed small tuples directly into Struct.pack eliminates per-cell loops
    # and varargs unpacking overhead while keeping a single parameterized template.
    args = ", ".join(f"x{i}" for i in range(width))
    cond = " and ".join(f"type(x{i}) is int" for i in range(width))
    unpack = f"{args}, = row" if width == 1 else f"{args} = row"
    code = f"""def _pack_int_tail_{width}(layout, it, remaining, chunks, prior):
    pack = layout.row.pack
    chunk_rows = max(4096, 65536 // layout.row.size)
    added = 0
    while remaining > 0:
        step = min(chunk_rows, remaining)
        parts = []
        append = parts.append
        for row in islice(it, step):
            if type(row) is tuple or type(row) is list:
                try:
                    {unpack}
                    if {cond}:
                        append(pack({args}))
                        continue
                except (ValueError, StructError, OverflowError):
                    pass
            so_far = added + len(parts)
            sub = pack_slow_tail(
                layout, row, it, remaining - len(parts), parts, total_so_far=prior + so_far
            )
            if parts:
                chunks.append(b"".join(parts))
            return so_far + sub
        n = len(parts)
        if parts:
            chunks.append(b"".join(parts))
        added += n
        remaining -= n
        if n < step:
            break
    return added

def _pack_int_{width}(layout, header, pack, it, max_rows):
    first_limit = max_rows if max_rows < {NATIVE_THRESHOLD} else {NATIVE_THRESHOLD}
    parts = [header]
    append = parts.append
    for row in islice(it, first_limit):
        if type(row) is tuple or type(row) is list:
            try:
                {unpack}
                if {cond}:
                    append(pack({args}))
                    continue
            except (ValueError, StructError, OverflowError):
                pass
        so_far = len(parts) - 1
        added = pack_slow_tail(layout, row, it, max_rows - so_far, parts, total_so_far=so_far)
        total = so_far + added
        if total == max_rows:
            for _ in it:
                raise LimitError("batch_too_large")
        return b"".join(parts), total
    count = len(parts) - 1
    if count < first_limit:
        return b"".join(parts), count
    if count == max_rows:
        for _ in it:
            raise LimitError("batch_too_large")
        return b"".join(parts), count
    return pack_large_tail(layout, b"".join(parts), count, it, max_rows, _pack_int_tail_{width})
"""
    env = {
        "islice": islice,
        "StructError": StructError,
        "LimitError": LimitError,
        "pack_slow_tail": pack_slow_tail,
        "pack_large_tail": pack_large_tail,
    }
    exec(code, env)  # noqa: S102
    return env[f"_pack_int_{width}"]


_INT_PACKERS = {w: _build_int_packer(w) for w in range(1, 9)}


def encoded_blocks_python(layout: Layout, it, block_rows: int) -> Iterator[tuple[bytes, int]]:
    """Yield pure-Python encoded payload chunks and row counts from iterator `it`."""
    width = len(layout.schema)
    pack = layout.row.pack
    bounds = layout.bounds
    while True:
        parts: list[bytes] = []
        append = parts.append
        if not bounds:
            for row in islice(it, block_rows):
                if (type(row) is tuple or type(row) is list) and len(row) == width:
                    for value in row:
                        if type(value) is not int:
                            break
                    else:
                        try:
                            append(pack(*row))
                            continue
                        except (StructError, OverflowError):
                            pass
                append(slow_record(row, width, bounds, pack))
        else:
            isfinite = math.isfinite
            for row in islice(it, block_rows):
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
        if not parts:
            break
        yield b"".join(parts), len(parts)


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
                    # A Python generator traceback can pin iter_unpack's buffer on interruption.
                    finite = all(map(math.isfinite, chain.from_iterable(floats.iter_unpack(chunk))))
    if digest.hexdigest() != sha256:
        raise IntegrityError("digest_mismatch")
    if not finite:
        raise ValueDomainError("nonfinite_double")
