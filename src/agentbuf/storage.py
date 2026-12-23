"""Exclusive publication and verified reads in a trusted POSIX directory."""

from __future__ import annotations

import errno
import hashlib
import math
import os
import stat
import time
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from mmap import ACCESS_READ, mmap
from typing import Any, BinaryIO, TypeAlias

from .batch import Batch
from .codec import (
    _BAD_ITERABLES,
    _COMMON_ROWS,
    _TUPLE_OR_LIST,
    HEADER_SIZE,
    MAGIC,
    NATIVE_THRESHOLD,
    Layout,
    RowsInput,
    SchemaInput,
    check_budget,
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
def _open_dir(root: str | bytes, parts: tuple[str, ...]) -> Iterator[int]:
    # Follow the caller's trusted root (including macOS /tmp and /var) only.
    fd = _open(root, _DIRECTORY)
    try:
        for name in parts:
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


@contextmanager
def _parent(root: str | bytes, parts: tuple[str, ...]) -> Iterator[int]:
    with _open_dir(root, parts[:-1]) as fd:
        yield fd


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


@dataclass(frozen=True, slots=True)
class PruneResult:
    """Summary of an unlink-only retention pass inside a pinned directory."""

    removed_files: int
    removed_bytes: int
    removed_orphans: int
    remaining_files: int
    remaining_bytes: int


def _check_age(value: int | float | None) -> int | float | None:
    if value is None:
        return None
    if type(value) not in (int, float):
        raise TypeError("age limit must be an int or float")
    if type(value) is float and not math.isfinite(value):
        raise ValueError("age limit must be finite")
    if value < 0:
        raise ValueError("age limit must be nonnegative")
    return value


def _inspect_committed(dir_fd: int, name: str) -> tuple[int, int] | None:
    """Return (st_mtime_ns, st_size) for an AGBUF001 regular file, else None."""
    try:
        rfd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        info = os.fstat(rfd)
        if not stat.S_ISREG(info.st_mode) or info.st_size < HEADER_SIZE:
            return None
        if os.read(rfd, len(MAGIC)) != MAGIC:
            return None
        return info.st_mtime_ns, info.st_size
    except OSError:
        return None
    finally:
        os.close(rfd)


def _unlink_entry(dir_fd: int, name: str) -> bool:
    try:
        os.unlink(name, dir_fd=dir_fd)
    except FileNotFoundError:
        return False
    return True


def prune(
    root: PathInput,
    directory: str | None = None,
    *,
    max_age_s: int | float | None = None,
    max_bytes: int | None = None,
    max_files: int | None = None,
    orphan_age_s: int | float | None = None,
) -> PruneResult:
    """Unlink aged or excess AGBUF001 files in one pinned directory without truncating.

    Uses only `os.unlink(..., dir_fd=...)` so active readers holding read-only `mmap`
    mappings keep their backing inodes alive without triggering SIGBUS. Non-AGBUF001
    files, subdirectories, symlinks, and special files are never deleted. `.agentbuf-*`
    temporary files are unlinked only when `orphan_age_s` is explicitly set and elapsed.
    """
    _check_age(max_age_s)
    if max_bytes is not None:
        check_budget(max_bytes)
    if max_files is not None:
        check_budget(max_files)
    _check_age(orphan_age_s)
    resolved_root = _root_path(root)
    parts = () if directory is None else path_components(directory)

    with _open_dir(resolved_root, parts) as dir_fd:
        now_ns = time.time_ns()
        committed: list[tuple[int, str, int]] = []
        orphans: list[tuple[int, str]] = []

        for name in os.listdir(dir_fd):
            try:
                info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if name.startswith(".agentbuf-"):
                if orphan_age_s is not None:
                    orphans.append((info.st_mtime_ns, name))
                continue
            if info.st_size < HEADER_SIZE:
                continue
            meta = _inspect_committed(dir_fd, name)
            if meta is not None:
                committed.append((meta[0], name, meta[1]))

        removed_orphans = 0
        if orphan_age_s is not None:
            orphan_limit_ns = orphan_age_s * 1_000_000_000
            for mtime_ns, name in orphans:
                if (now_ns - mtime_ns) >= orphan_limit_ns and _unlink_entry(dir_fd, name):
                    removed_orphans += 1

        committed.sort()
        removed_files = 0
        removed_bytes = 0
        kept: list[tuple[int, str, int]] = []
        if max_age_s is not None:
            age_limit_ns = max_age_s * 1_000_000_000
            for mtime_ns, name, size in committed:
                if (now_ns - mtime_ns) >= age_limit_ns:
                    if _unlink_entry(dir_fd, name):
                        removed_files += 1
                        removed_bytes += size
                else:
                    kept.append((mtime_ns, name, size))
        else:
            kept = committed

        remaining_files = len(kept)
        remaining_bytes = sum(size for _, _, size in kept)
        idx = 0
        while idx < len(kept) and (
            (max_files is not None and remaining_files > max_files)
            or (max_bytes is not None and remaining_bytes > max_bytes)
        ):
            _, name, size = kept[idx]
            idx += 1
            remaining_files -= 1
            remaining_bytes -= size
            if _unlink_entry(dir_fd, name):
                removed_files += 1
                removed_bytes += size

    return PruneResult(
        removed_files=removed_files,
        removed_bytes=removed_bytes,
        removed_orphans=removed_orphans,
        remaining_files=remaining_files,
        remaining_bytes=remaining_bytes,
    )
