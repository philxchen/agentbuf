"""Exclusive publication and verified reads in a trusted POSIX directory."""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager, suppress
from mmap import ACCESS_READ, mmap
from typing import Any, BinaryIO, TypeAlias

from .batch import Batch
from .codec import (
    _BAD_ITERABLES,
    _COMMON_ROWS,
    _TUPLE_OR_LIST,
    NATIVE_THRESHOLD,
    Layout,
    RowsInput,
    SchemaInput,
    get_native,
    loaded_native,
    pack_python_block,
    pack_seq_with_native,
    pack_with_native,
    verify,
)
from .errors import PathError, PublishCommittedError, StructureError
from .reference import VERSION, Reference, check_read, path_components

_DEFAULT_LIMIT = 256 << 20
_MMAP_THRESHOLD = 1 << 20
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY
PathInput: TypeAlias = str | bytes | os.PathLike[str] | os.PathLike[bytes]


def _root_path(root: PathInput) -> str | bytes:
    resolved = os.fspath(root)
    if not resolved:
        raise PathError("invalid_root")
    return resolved


def _open(name: str | bytes, flags: int, parent: int | None = None) -> int:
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
def _parent(root: str | bytes, parts: tuple[str, ...]) -> Iterator[int]:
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


def _stream_native_blocks(
    stream: BinaryIO,
    digest: Any,
    native: Any,
    layout: Layout,
    it: Iterator[Any],
    block_rows: int,
) -> int:
    total = 0
    while True:
        block, packed = pack_with_native(native, layout, it, block_rows)
        if packed:
            stream.write(block)
            digest.update(block)
            total += packed
        if packed < block_rows:
            return total


def _stream_native_seq(
    stream: BinaryIO,
    digest: Any,
    native: Any,
    layout: Layout,
    seq: Sequence[Any],
    block_rows: int,
) -> int:
    total = 0
    while total < len(seq):
        step = min(block_rows, len(seq) - total)
        block, packed = pack_seq_with_native(native, layout, seq, total, step)
        if not packed:
            break
        stream.write(block)
        digest.update(block)
        total += packed
    return total


def _write(
    fd: int, path: str, layout: Layout, rows: RowsInput, *, sync: bool = True
) -> Reference:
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
        native_block_rows = min(16384, max(1, 262144 // stride))
        is_seq = type(rows) in _TUPLE_OR_LIST
        native = loaded_native()
        if native is None and is_seq and len(rows) > NATIVE_THRESHOLD:  # type: ignore[arg-type]
            native = get_native()
        count = 0
        if native is not None:
            if is_seq:
                count = _stream_native_seq(stream, digest, native, layout, rows, native_block_rows)  # type: ignore[arg-type]
            else:
                count = _stream_native_blocks(
                    stream, digest, native, layout, iter(rows), native_block_rows
                )
        else:
            it = iter(rows)
            tried_native = False
            while True:
                block, packed = pack_python_block(layout, it, py_block_rows)
                if packed:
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
        os.fchmod(fd, 0o400)
        if sync:
            os.fsync(fd)
    except BaseException:
        # A second I/O error flushing or closing must not mask a producer error.
        with suppress(OSError):
            cleanup.close()
        raise
    cleanup.close()
    return Reference(VERSION, path, layout.schema, count, digest.hexdigest())


def publish(
    root: PathInput,
    path: str,
    schema: SchemaInput,
    rows: RowsInput,
    *,
    sync: bool = True,
) -> Reference:
    """Stream rows to a new file. A successful hard link commits the batch."""
    if type(sync) is not bool:
        raise TypeError("sync must be a bool")
    resolved_root = _root_path(root)
    parts = path_components(path)
    layout = Layout.build(schema)
    target = parts[-1]
    committed: Reference | None = None
    try:
        with _parent(resolved_root, parts) as parent:
            tmp = f".agentbuf-{os.urandom(16).hex()}"
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
            fd = os.open(tmp, flags, 0o600, dir_fd=parent)
            try:
                ref = _write(fd, path, layout, rows, sync=sync)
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
    root: PathInput,
    ref: Reference | str | bytes,
    *,
    expected_schema: SchemaInput,
    max_bytes: int | None = _DEFAULT_LIMIT,
) -> Batch:
    """Check the entire file before returning a batch. Keep mapped files stable until close."""
    resolved_root = _root_path(root)
    parsed, layout, expected_nbytes = check_read(ref, expected_schema, max_bytes, file=True)
    parts = path_components(parsed.path)  # type: ignore[arg-type]

    with ExitStack() as cleanup:
        with _parent(resolved_root, parts) as parent:
            fd = _open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, parent)
            try:
                data = _read(fd, expected_nbytes, cleanup)
            finally:
                os.close(fd)
        native = loaded_native() if parsed.rows <= NATIVE_THRESHOLD else get_native()
        verify(data, layout, expected_nbytes, parsed.sha256, native=native)
        batch = Batch(data, layout, parsed)
        cleanup.pop_all()  # The verified batch now owns the mapping, if any.
        return batch
