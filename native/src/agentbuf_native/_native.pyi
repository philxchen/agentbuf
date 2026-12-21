from collections.abc import Iterable, Iterator, Sequence
from typing import Any

def pack_record(codes: bytes, row: Sequence[Any]) -> bytes | None: ...
def pack_batch(
    codes: bytes,
    stride: int,
    rows_iter: Iterator[Any],
    limit: int,
    prefix: bytes = ...,
) -> tuple[bytes, int] | tuple[bytes, int, Any]: ...
def pack_seq(
    codes: bytes,
    stride: int,
    seq: Sequence[Any],
    start_idx: int,
    limit: int,
    prefix: bytes = ...,
) -> tuple[bytes, int] | tuple[bytes, int, Any]: ...
def all_finite_doubles(
    buffer: bytes | bytearray | memoryview,
    stride: int,
    double_offsets: bytes,
) -> bool: ...
def iter_column(
    buffer: Any,
    open_flag: list[bool],
    col_offset: int,
    col_code: int,
    stride: int,
    start_byte: int,
    count: int,
) -> Iterator[int | float]: ...
def iter_scan(
    buffer: Any,
    open_flag: list[bool],
    col_offsets: bytes,
    col_codes: bytes,
    stride: int,
    start_byte: int,
    count: int,
) -> Iterator[tuple[int | float, ...]]: ...
