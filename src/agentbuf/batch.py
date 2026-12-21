"""Read-only queries on a verified fixed-width batch."""

from __future__ import annotations

from collections.abc import Iterator
from mmap import mmap
from operator import itemgetter
from struct import Struct
from types import TracebackType
from typing import Any, Self, TypeAlias, overload

from .codec import (
    HEADER_SIZE,
    NATIVE_THRESHOLD,
    Layout,
    RowTuple,
    Scalar,
    Schema,
    get_native,
    loaded_native,
)
from .reference import Reference

ColumnSelection: TypeAlias = tuple[str, ...] | list[str]


class Batch:
    """A verified table. Closing releases the payload and retains metadata."""

    __slots__ = ("_data", "_indices", "_layout", "_open_flag", "_ref")

    def __init__(self, data: bytes | mmap, layout: Layout, ref: Reference) -> None:
        self._data: bytes | mmap | None = data
        self._layout = layout
        self._ref = ref
        self._indices = {field[0]: i for i, field in enumerate(layout.schema)}
        self._open_flag = [True]

    @property
    def schema(self) -> Schema:
        return self._ref.schema

    @property
    def rows(self) -> int:
        return self._ref.rows

    @property
    def nbytes(self) -> int:
        return HEADER_SIZE + self._ref.rows * self._layout.row.size

    @property
    def sha256(self) -> str:
        return self._ref.sha256

    @property
    def closed(self) -> bool:
        return self._data is None

    def close(self) -> None:
        self._open_flag[0] = False
        if isinstance(self._data, mmap):
            self._data.close()
        self._data = None

    def _payload(self) -> bytes | mmap:
        if self._data is None:
            raise ValueError("batch is closed")
        return self._data

    def _native(self) -> Any:
        native = loaded_native()
        if native is None and self.rows > NATIVE_THRESHOLD:
            native = get_native()
        return native

    def __enter__(self) -> Self:
        self._payload()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def __len__(self) -> int:
        return self.rows

    @overload
    def __getitem__(self, index: int) -> RowTuple: ...

    @overload
    def __getitem__(self, index: slice) -> list[RowTuple]: ...

    def __getitem__(self, index: int | slice) -> RowTuple | list[RowTuple]:
        data = self._payload()
        if isinstance(index, slice):
            return self._unpack(self._layout.row, self._offsets(index))
        if type(index) is not int:
            raise TypeError("index must be an int or slice")
        if index < 0:
            index += self.rows
        if not 0 <= index < self.rows:
            raise IndexError("row out of range")
        return self._layout.row.unpack_from(data, HEADER_SIZE + index * self._layout.row.size)

    def __iter__(self) -> Iterator[RowTuple]:
        return self.scan()

    def _offsets(self, selection: slice) -> range:
        first, stop, step = selection.indices(self.rows)
        width = self._layout.row.size
        return range(HEADER_SIZE + width * first, HEADER_SIZE + width * stop, width * step)

    def _selection(
        self,
        columns: ColumnSelection | None,
        start: int | None,
        stop: int | None,
    ) -> tuple[list[int] | None, Struct, range]:
        self._payload()
        decoder = self._layout.row
        indices: list[int] | None = None
        if columns is not None:
            if not isinstance(columns, (tuple, list)):
                raise TypeError("columns must be a list or tuple")
            indices = []
            for name in columns:
                if not isinstance(name, str):
                    raise TypeError("column name must be a string")
                index = self._indices[name]
                if indices and index <= indices[-1]:
                    raise ValueError("select distinct columns in schema order")
                indices.append(index)
            if not indices:
                raise ValueError("empty column selection")
            decoder = self._layout.projection(indices)
        if isinstance(start, bool) or isinstance(stop, bool):
            raise TypeError("boolean scan bounds are invalid")
        return indices, decoder, self._offsets(slice(start, stop))

    def _scan_strided(self, decoder: Struct, offsets: range) -> Iterator[RowTuple]:
        unpack = decoder.unpack_from
        for offset in offsets:
            # No buffer export or payload reference survives a yield.
            yield unpack(self._payload(), offset)

    def _scan_py(
        self, decoder: Struct, start_byte: int, stride: int, count: int
    ) -> Iterator[RowTuple]:
        open_flag = self._open_flag
        if not open_flag[0]:
            raise ValueError("batch is closed")
        end_byte = start_byte + count * stride
        chunk_bytes = min(2048, max(64, 65536 // stride)) * stride
        iter_unpack = decoder.iter_unpack
        pos = start_byte
        while pos < end_byte:
            data = self._payload()
            stop = min(pos + chunk_bytes, end_byte)
            with memoryview(data)[pos:stop] as window:
                chunk = list(iter_unpack(window))
            for row in chunk:
                if not open_flag[0]:
                    raise ValueError("batch is closed")
                yield row
            pos = stop
        if not open_flag[0]:
            raise ValueError("batch is closed")

    def _column_py(
        self, decoder: Struct, start_byte: int, stride: int, count: int
    ) -> Iterator[Scalar]:
        open_flag = self._open_flag
        if not open_flag[0]:
            raise ValueError("batch is closed")
        end_byte = start_byte + count * stride
        chunk_bytes = min(4096, max(64, 65536 // stride)) * stride
        iter_unpack = decoder.iter_unpack
        first_of = itemgetter(0)
        pos = start_byte
        while pos < end_byte:
            data = self._payload()
            stop = min(pos + chunk_bytes, end_byte)
            with memoryview(data)[pos:stop] as window:
                chunk = list(map(first_of, iter_unpack(window)))
            for value in chunk:
                if not open_flag[0]:
                    raise ValueError("batch is closed")
                yield value
            pos = stop
        if not open_flag[0]:
            raise ValueError("batch is closed")

    def _unpack(self, decoder: Struct, offsets: range) -> list[RowTuple]:
        if offsets.step != self._layout.row.size:
            return list(self._scan_strided(decoder, offsets))
        # Only eager contiguous reads can exhaust the iterator before returning.
        with memoryview(self._payload())[offsets.start : offsets.stop] as window:
            return list(decoder.iter_unpack(window))

    def scan(
        self,
        columns: ColumnSelection | None = None,
        *,
        start: int | None = None,
        stop: int | None = None,
    ) -> Iterator[RowTuple]:
        """Validate the selection now and decode projected tuples on demand."""
        indices, decoder, offsets = self._selection(columns, start, stop)
        stride = self._layout.row.size
        count = len(offsets)
        native = self._native()
        if native is not None:
            layout = self._layout
            selected = range(len(layout.schema)) if indices is None else indices
            col_offsets = b"".join(layout.offsets[i].to_bytes(2, "little") for i in selected)
            col_codes = (
                layout.codes_bytes
                if indices is None
                else bytes(layout.codes_bytes[i] for i in indices)
            )
            return native.iter_scan(
                self._data,
                self._open_flag,
                col_offsets,
                col_codes,
                stride,
                offsets.start,
                count,
            )
        return self._scan_py(decoder, offsets.start, stride, count)

    def column(
        self,
        name: str,
        *,
        start: int | None = None,
        stop: int | None = None,
    ) -> Iterator[Scalar]:
        data = self._payload()
        if not isinstance(name, str):
            raise TypeError("column name must be a string")
        col_index = self._indices[name]
        if isinstance(start, bool) or isinstance(stop, bool):
            raise TypeError("boolean scan bounds are invalid")
        offsets = self._offsets(slice(start, stop))
        count = len(offsets)
        stride = self._layout.row.size
        start_byte = offsets.start
        native = self._native()
        if native is not None:
            return native.iter_column(
                data,
                self._open_flag,
                self._layout.offsets[col_index],
                self._layout.codes_bytes[col_index],
                stride,
                start_byte,
                count,
            )
        return self._column_py(self._layout.projection([col_index]), start_byte, stride, count)

    def to_list(
        self,
        columns: ColumnSelection | None = None,
        *,
        start: int | None = None,
        stop: int | None = None,
    ) -> list[RowTuple]:
        _, decoder, offsets = self._selection(columns, start, stop)
        return self._unpack(decoder, offsets)
