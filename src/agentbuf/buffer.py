"""Size-limited in-memory handoff."""

from __future__ import annotations

import hashlib
from types import GeneratorType

from .batch import Batch
from .codec import (
    _BAD_ITERABLES,
    _DEFAULT_LIMIT,
    _SENTINEL,
    _TUPLE_OR_LIST,
    HEADER_SIZE,
    NATIVE_THRESHOLD,
    Layout,
    RowsInput,
    SchemaInput,
    check_budget,
    get_native,
    loaded_native,
    pack_python_block,
    pack_python_tail,
    pack_record,
    pack_seq_with_native,
    pack_with_native,
    verify,
)
from .errors import LimitError
from .reference import VERSION, Reference, check_read

_sha256 = hashlib.sha256


def pack_rows(
    schema: SchemaInput, rows: RowsInput, *, max_bytes: int = _DEFAULT_LIMIT
) -> tuple[bytes, Reference]:
    """Encode a single pass over rows. The byte budget includes the header."""
    check_budget(max_bytes)
    layout = Layout.build(schema)
    available = max_bytes - HEADER_SIZE
    if available < 0:
        raise LimitError("batch_too_large")
    max_rows = available // layout.row.size
    if type(rows) is not GeneratorType and isinstance(rows, _BAD_ITERABLES):
        raise TypeError("rows must be an ordered iterable of records")
    is_seq = type(rows) in _TUPLE_OR_LIST
    native = loaded_native()
    if native is None and is_seq and len(rows) > NATIVE_THRESHOLD < max_rows:  # type: ignore[arg-type]
        native = get_native()
    if native:
        if is_seq:
            data, count = pack_seq_with_native(native, layout, rows, 0, max_rows, layout.header)  # type: ignore[arg-type]
            if count == max_rows and len(rows) > max_rows:  # type: ignore[arg-type]
                raise LimitError("batch_too_large")
            return data, Reference(VERSION, None, layout.schema, count, _sha256(data).hexdigest())
        it = iter(rows)
        data, count = pack_with_native(native, layout, it, max_rows, layout.header)
    else:
        it = iter(rows)
        first_limit = min(NATIVE_THRESHOLD, max_rows)
        chunk, count = pack_python_block(layout, it, first_limit)
        if count < first_limit or count == max_rows:
            data = layout.header + chunk
        else:
            next_row = next(it, _SENTINEL)
            if next_row is _SENTINEL:
                data = layout.header + chunk
            else:
                extra = pack_record(layout, next_row)
                count += 1
                prefix = layout.header + chunk + extra
                if count == max_rows:
                    data = prefix
                else:
                    native = get_native()
                    if native is not None:
                        data, added = pack_with_native(native, layout, it, max_rows - count, prefix)
                    else:
                        data, added = pack_python_tail(layout, it, max_rows - count, prefix)
                    count += added
    if count == max_rows:
        for _ in it:
            raise LimitError("batch_too_large")
    return data, Reference(VERSION, None, layout.schema, count, _sha256(data).hexdigest())


def read_buffer(
    data: bytes,
    ref: Reference | str | bytes,
    *,
    expected_schema: SchemaInput,
    max_bytes: int = _DEFAULT_LIMIT,
) -> Batch:
    """Validate a buffer reference and its entire payload before exposing rows."""
    if type(data) is not bytes:
        raise TypeError("data must be exact bytes")
    ref, layout, expected_nbytes = check_read(ref, expected_schema, max_bytes, file=False)
    native = loaded_native() if ref.rows <= NATIVE_THRESHOLD else get_native()
    verify(data, layout, expected_nbytes, ref.sha256, native=native)
    return Batch(data, layout, ref)
