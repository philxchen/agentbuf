"""Exclusive publication and verified reads in a trusted POSIX directory."""

import errno
import hashlib
import os
import secrets
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from itertools import islice
from mmap import ACCESS_READ, mmap

from .batch import Batch
from .codec import (
    _BAD_ITERABLES,
    _COMMON_ROWS,
    _TUPLE_OR_LIST,
    NATIVE_THRESHOLD,
    Layout,
    _bounded_cells,
    encoded_blocks_python,
    get_native,
    loaded_native,
    slow_record,
    verify,
)
from .errors import PathError, PublishCommittedError, StructureError, ValueDomainError
from .reference import Reference, check_read, make_ref, path_components

_DEFAULT_LIMIT = 256 << 20
_MMAP_THRESHOLD = 1 << 20
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY


def _root_path(root):
    root = os.fspath(root)
    if not root:
        raise PathError("invalid_root")
    return root


def _open(name, flags: int, parent: int | None = None) -> int:
    try:
        return os.open(name, flags, dir_fd=parent)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise PathError("invalid_path_component") from exc
        # Some special files (e.g. Unix sockets) fail open before fstat.
        # Classify that failure only. Never use a path-based stat to allow a read.
        if not flags & os.O_DIRECTORY and exc.errno in (
            errno.ENXIO,
            errno.ENODEV,
            errno.EOPNOTSUPP,
        ):
            with suppress(OSError):
                mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
                if not stat.S_ISREG(mode):
                    raise PathError("not_regular_file") from exc
        raise


@contextmanager
def _parent(root, parts: tuple[str, ...]) -> Iterator[int]:
    # Follow the caller's trusted root (including macOS /tmp and /var) only.
    fd = _open(root, _DIRECTORY)
    try:
        for name in parts[:-1]:
            previous = fd
            fd = _open(name, _DIRECTORY | os.O_NOFOLLOW, previous)
            os.close(previous)
        yield fd
    except BaseException:
        with suppress(OSError):
            os.close(fd)
        raise
    else:
        os.close(fd)


def _stream_native_blocks(stream, digest, native, layout: Layout, it, block_rows: int) -> int:
    codes = layout.codes_bytes
    stride = layout.row.size
    width = len(layout.schema)
    bounds = layout.bounds
    pack = layout.row.pack
    total = 0
    while True:
        res = native.pack_batch(codes, stride, it, block_rows, b"")
        if len(res) == 2:
            block, packed = res
            if packed:
                stream.write(block)
                digest.update(block)
                total += packed
            if packed < block_rows:
                return total
            continue
        block, packed, fallback = res
        if packed:
            stream.write(block)
            digest.update(block)
            total += packed
        # Handle fallback row; if it is a general iterable, pack remaining blocks cleanly.
        if type(fallback) in _TUPLE_OR_LIST:
            first = slow_record(fallback, width, bounds, pack)
        else:
            values = _bounded_cells(fallback, width)
            if len(values) != width:
                raise ValueDomainError("row_width_mismatch")
            rec = native.pack_record(codes, values)
            first = rec if rec is not None else slow_record(values, width, bounds, pack)
        parts = [first]
        for row in islice(it, block_rows - 1):
            if type(row) in _TUPLE_OR_LIST:
                rec = native.pack_record(codes, row)
                if rec is None:
                    rec = slow_record(row, width, bounds, pack)
            else:
                cells = _bounded_cells(row, width)
                if len(cells) != width:
                    raise ValueDomainError("row_width_mismatch")
                rec = native.pack_record(codes, cells)
                if rec is None:
                    rec = slow_record(cells, width, bounds, pack)
            parts.append(rec)
        joined = b"".join(parts)
        stream.write(joined)
        digest.update(joined)
        total += len(parts)
        if len(parts) < block_rows:
            return total


def _write(fd: int, path: str, layout: Layout, rows) -> Reference:
    """Take ownership of fd, including when opening the buffered stream fails."""
    if type(rows) not in _COMMON_ROWS and isinstance(rows, _BAD_ITERABLES):
        raise TypeError("rows must be an ordered iterable of records")
    cleanup = ExitStack()
    cleanup.callback(os.close, fd)
    try:
        stream = cleanup.enter_context(os.fdopen(fd, "wb", closefd=False))
        digest = hashlib.sha256(layout.header)
        stream.write(layout.header)
        stride = layout.row.size
        py_block_rows = min(1024, 65536 // stride)
        native_block_rows = min(4096, max(1, 65536 // stride))
        it = iter(rows)
        native = loaded_native()
        if native is None and type(rows) in _TUPLE_OR_LIST and len(rows) > NATIVE_THRESHOLD:
            native = get_native()
        count = 0
        if native is not None:
            count = _stream_native_blocks(stream, digest, native, layout, it, native_block_rows)
        else:
            tried_native = False
            for block, packed in encoded_blocks_python(layout, it, py_block_rows):
                stream.write(block)
                digest.update(block)
                count += packed
                if packed < py_block_rows:
                    break
                if not tried_native and count >= NATIVE_THRESHOLD:
                    tried_native = True
                    native = get_native()
                    if native is not None:
                        count += _stream_native_blocks(
                            stream, digest, native, layout, it, native_block_rows
                        )
                        break
        stream.flush()
        size = stream.tell()
        os.fchmod(fd, 0o400)
        os.fsync(fd)
    except BaseException:
        # A second I/O error flushing or closing must not mask a producer error.
        with suppress(OSError):
            cleanup.close()
        raise
    cleanup.close()
    return make_ref(layout, path, count, size, digest.hexdigest())


def publish(root, path: str, schema, rows) -> Reference:
    """Stream rows to a new file. A successful hard link commits the batch."""
    root = _root_path(root)
    parts = path_components(path)
    layout = Layout.build(schema)
    target = parts[-1]
    committed = None
    try:
        with _parent(root, parts) as parent:
            tmp = f".agentbuf-{secrets.token_hex(16)}"
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
            fd = os.open(tmp, flags, 0o600, dir_fd=parent)
            try:
                ref = _write(fd, path, layout, rows)
                os.link(tmp, target, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
            except BaseException:
                with suppress(OSError):
                    os.unlink(tmp, dir_fd=parent)
                raise
            committed = ref
            os.unlink(tmp, dir_fd=parent)
    except OSError as exc:
        # Both unlink and closing the pinned directory can fail after the link.
        if committed is None:
            raise
        raise PublishCommittedError(committed) from exc
    return ref


def _read(fd: int, size: int, cleanup: ExitStack) -> bytes | mmap:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise PathError("not_regular_file")
    if info.st_size != size:
        raise StructureError("size_mismatch")
    if size > _MMAP_THRESHOLD:
        return cleanup.enter_context(mmap(fd, size, access=ACCESS_READ))
    with os.fdopen(fd, "rb", closefd=False) as stream:
        return stream.read(size)


def open_verified(
    root, ref: Reference | str | bytes, *, expected_schema, max_bytes: int | None = _DEFAULT_LIMIT
) -> Batch:
    """Check the entire file before returning a batch. Keep mapped files stable until close."""
    root = _root_path(root)
    ref, layout = check_read(ref, expected_schema, max_bytes, file=True)
    parts = path_components(ref.path)

    with ExitStack() as cleanup:
        with _parent(root, parts) as parent:
            fd = _open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, parent)
            try:
                data = _read(fd, ref.nbytes, cleanup)
            finally:
                os.close(fd)
        verify(data, layout, ref.nbytes, ref.sha256)
        batch = Batch(data, layout, ref)
        cleanup.pop_all()  # The verified batch now owns the mapping, if any.
        return batch
