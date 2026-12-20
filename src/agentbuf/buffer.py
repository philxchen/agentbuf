"""Size-limited in-memory handoff."""

import hashlib
from io import BytesIO

from .batch import Batch
from .codec import FORMAT, Layout, check_budget, encoded_rows, verify
from .errors import LimitError, StructureError
from .reference import REF_VERSION, Reference, parse_ref

_DEFAULT_LIMIT = 8_388_608


def pack_rows(schema, rows, *, max_bytes: int = _DEFAULT_LIMIT) -> tuple[bytes, Reference]:
    """Encode a single pass over rows. The byte budget includes the header."""
    check_budget(max_bytes)
    layout = Layout.build(schema)
    available = max_bytes - len(layout.header)
    if available < 0:
        raise LimitError("header_too_large")
    max_rows = available // layout.row.size
    with BytesIO() as stream:
        stream.write(layout.header)
        count = 0
        for record in encoded_rows(layout, rows, max_rows):
            stream.write(record)
            count += 1
        data = stream.getvalue()
    ref = Reference(
        REF_VERSION, FORMAT, None, layout.schema, count, len(data), hashlib.sha256(data).hexdigest()
    )
    return data, ref


def read_buffer(
    data: bytes, ref: Reference | str | bytes, *, expected_schema, max_bytes: int = _DEFAULT_LIMIT
) -> Batch:
    """Validate a pathless reference and its entire payload before exposing rows."""
    if type(data) is not bytes:
        raise TypeError("data must be exact bytes")
    check_budget(max_bytes)
    layout = Layout.build(expected_schema)
    if type(ref) is not Reference:
        ref = parse_ref(ref)
    if ref.path is not None:
        raise StructureError("unexpected_path")
    if layout.schema != ref.schema:
        raise StructureError("schema_mismatch")
    if ref.nbytes > max_bytes:
        raise LimitError("batch_too_large")
    verify(data, layout, ref.nbytes, ref.sha256)
    return Batch(data, layout, ref)
