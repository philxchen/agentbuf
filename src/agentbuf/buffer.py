"""Size-limited in-memory handoff."""

import hashlib
from io import BytesIO

from .batch import Batch
from .codec import FORMAT, Layout, check_budget, encoded_rows, verify
from .errors import LimitError
from .reference import REF_VERSION, Reference, check_read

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
        stream.writelines(encoded_rows(layout, rows, max_rows))
        data = stream.getvalue()
    count = (len(data) - len(layout.header)) // layout.row.size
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
    ref, layout = check_read(ref, expected_schema, max_bytes, file=False)
    verify(data, layout, ref.nbytes, ref.sha256)
    return Batch(data, layout, ref)
