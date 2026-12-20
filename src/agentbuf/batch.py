"""Read-only queries on a verified fixed-width batch."""

from collections.abc import Iterator
from mmap import mmap
from operator import itemgetter
from struct import Struct
from types import TracebackType
from typing import Self

from .codec import Layout, Schema
from .reference import Reference


class Batch:
    """A verified table. Closing releases the payload and retains metadata."""

    __slots__ = ("_data", "_indices", "_layout", "_ref")

    def __init__(self, data: bytes | mmap, layout: Layout, ref: Reference):
        self._data: bytes | mmap | None = data
        self._layout = layout
        self._ref = ref
        self._indices = {field[0]: i for i, field in enumerate(layout.schema)}

    @property
    def schema(self) -> Schema:
        return self._ref.schema

    @property
    def rows(self) -> int:
        return self._ref.rows

    @property
    def nbytes(self) -> int:
        return self._ref.nbytes

    @property
    def sha256(self) -> str:
        return self._ref.sha256

    @property
    def closed(self) -> bool:
        return self._data is None

    def close(self) -> None:
        if isinstance(self._data, mmap):
            self._data.close()
        self._data = None

    def _payload(self) -> bytes | mmap:
        if self._data is None:
            raise ValueError("batch is closed")
        return self._data

    def __enter__(self) -> Self:
        self._payload()
        return self

    def __exit__(self, exc_type, exc, tb: TracebackType | None) -> None:
        self.close()

    def __len__(self) -> int:
        return self.rows

    def __getitem__(self, index: int | slice) -> tuple | list[tuple]:
        data = self._payload()
        if isinstance(index, slice):
            return self._unpack(self._layout.row, self._offsets(index))
        if type(index) is not int:
            raise TypeError("index must be an int or slice")
        if index < 0:
            index += self.rows
        if not 0 <= index < self.rows:
            raise IndexError("row out of range")
        layout = self._layout
        return layout.row.unpack_from(data, len(layout.header) + index * layout.row.size)

    def __iter__(self) -> Iterator[tuple]:
        return self.scan()

    def _offsets(self, selection: slice) -> range:
        first, stop, step = selection.indices(self.rows)
        base = len(self._layout.header)
        width = self._layout.row.size
        return range(base + width * first, base + width * stop, width * step)

    def _selection(self, columns, start, stop) -> tuple[Struct, range]:
        self._payload()
        decoder = self._layout.row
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
        return decoder, self._offsets(slice(start, stop))

    def _scan(self, decoder: Struct, offsets: range) -> Iterator[tuple]:
        unpack = decoder.unpack_from
        for offset in offsets:
            # No buffer export or payload reference survives a yield.
            yield unpack(self._payload(), offset)

    def _unpack(self, decoder: Struct, offsets: range) -> list[tuple]:
        if offsets.step != decoder.size:
            return list(self._scan(decoder, offsets))
        # Only eager contiguous reads can exhaust the iterator before returning.
        with memoryview(self._payload())[offsets.start : offsets.stop] as window:
            return list(decoder.iter_unpack(window))

    def scan(self, columns=None, *, start=None, stop=None) -> Iterator[tuple]:
        """Validate the selection now and decode projected tuples on demand."""
        return self._scan(*self._selection(columns, start, stop))

    def column(self, name: str, *, start=None, stop=None) -> Iterator[int | float]:
        return map(itemgetter(0), self.scan((name,), start=start, stop=stop))

    def to_list(self, columns=None, *, start=None, stop=None) -> list[tuple]:
        return self._unpack(*self._selection(columns, start, stop))
