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
from .codec import FORMAT, Layout, encoded_rows, verify
from .errors import PathError, PublishCommittedError, StructureError
from .reference import REF_VERSION, Reference, check_read, path_components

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


def _write(fd: int, path: str, layout: Layout, rows) -> Reference:
    """Take ownership of fd, including when opening the buffered stream fails."""
    cleanup = ExitStack()
    cleanup.callback(os.close, fd)
    try:
        stream = cleanup.enter_context(os.fdopen(fd, "wb", closefd=False))
        digest = hashlib.sha256(layout.header)
        stream.write(layout.header)
        records = encoded_rows(layout, rows)
        # Bound both the joined payload (64 KiB) and the number of small objects.
        block_rows = min(1024, 65536 // layout.row.size)
        while block := b"".join(islice(records, block_rows)):
            stream.write(block)
            digest.update(block)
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
    count = (size - len(layout.header)) // layout.row.size
    return Reference(REF_VERSION, FORMAT, path, layout.schema, count, size, digest.hexdigest())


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
