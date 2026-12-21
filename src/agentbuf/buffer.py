"""Size-limited in-memory handoff."""

import hashlib
from itertools import islice
from struct import error as StructError
from types import GeneratorType

from . import codec as _codec
from .batch import Batch
from .codec import (
    _BAD_ITERABLES,
    _DEFAULT_LIMIT,
    _LAYOUT_ID_CACHE,
    NATIVE_THRESHOLD,
    Layout,
    get_native,
    pack_large_tail,
    pack_slow_tail,
    pack_with_native,
    verify,
)
from .errors import LimitError
from .reference import Reference, check_read, make_ref

_sha256 = hashlib.sha256


def pack_rows(schema, rows, *, max_bytes: int = _DEFAULT_LIMIT) -> tuple[bytes, Reference]:
    """Encode a single pass over rows. The byte budget includes the header."""
    default_budget = max_bytes is _DEFAULT_LIMIT
    if not default_budget:
        if type(max_bytes) is not int:
            raise TypeError("budget must be an int")
        if max_bytes < 0:
            raise ValueError("budget must be nonnegative")
    if type(schema) is tuple:
        entry = _LAYOUT_ID_CACHE.get(id(schema))
        layout = entry[1] if entry is not None and entry[0] is schema else Layout.build(schema)
    else:
        layout = Layout.build(schema)
    header = layout.header
    if default_budget:
        max_rows = layout.default_max_rows
    else:
        available = max_bytes - len(header)
        if available < 0:
            raise LimitError("header_too_large")
        max_rows = available // layout.row.size
    native = _codec._native_state
    row_type = type(rows)
    if row_type is GeneratorType:
        it = rows
    else:
        if row_type is tuple or row_type is list:
            if native is None and len(rows) > NATIVE_THRESHOLD and max_rows > NATIVE_THRESHOLD:
                native = get_native()
        elif isinstance(rows, _BAD_ITERABLES):
            raise TypeError("rows must be an ordered iterable of records")
        it = iter(rows)
    if native:
        data, count = pack_with_native(native, layout, it, max_rows, header)
        return data, make_ref(layout, None, count, len(data), _sha256(data).hexdigest())
    packer = layout.fast_int_pack
    if packer is not None:
        data, count = packer(layout, header, layout.row.pack, it, max_rows)
        return data, make_ref(layout, None, count, len(data), _sha256(data).hexdigest())
    parts = [header]
    first_limit = min(NATIVE_THRESHOLD, max_rows)
    if not layout.bounds:
        width = len(layout.schema)
        pack = layout.row.pack
        append = parts.append
        for row in islice(it, first_limit):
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
            so_far = len(parts) - 1
            added = pack_slow_tail(layout, row, it, max_rows - so_far, parts, total_so_far=so_far)
            total = so_far + added
            if total == max_rows:
                for _ in it:
                    raise LimitError("batch_too_large")
            data = b"".join(parts)
            return data, make_ref(layout, None, total, len(data), _sha256(data).hexdigest())
        count = len(parts) - 1
    else:
        count = pack_slow_tail(layout, None, it, first_limit, parts, has_first=False)
    if count < first_limit:
        data = b"".join(parts)
    elif count == max_rows:
        for _ in it:
            raise LimitError("batch_too_large")
        data = b"".join(parts)
    else:
        data, count = pack_large_tail(layout, b"".join(parts), count, it, max_rows)
    return data, make_ref(layout, None, count, len(data), _sha256(data).hexdigest())


def read_buffer(
    data: bytes, ref: Reference | str | bytes, *, expected_schema, max_bytes: int = _DEFAULT_LIMIT
) -> Batch:
    """Validate a pathless reference and its entire payload before exposing rows."""
    if type(data) is not bytes:
        raise TypeError("data must be exact bytes")
    ref, layout = check_read(ref, expected_schema, max_bytes, file=False)
    verify(data, layout, ref.nbytes, ref.sha256)
    return Batch(data, layout, ref)
