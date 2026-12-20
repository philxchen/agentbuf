"""File handoff contract, including real POSIX paths and process contention."""

import errno
import hashlib
import json
import mmap
import multiprocessing
import os
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from vectors import (
    BYTE,
    BYTE_HEADER,
    DATA,
    EMPTY_SHA,
    HEADER,
    ROWS,
    SCHEMA,
    SHA,
    SMALL,
    SMALL_SHA,
    WIRE,
    IntSubclass,
)

from agentbuf import (
    IntegrityError,
    LimitError,
    PathError,
    PublishCommittedError,
    StructureError,
    ValueDomainError,
    dump_ref,
    open_verified,
    parse_ref,
    publish,
)

FILE_WIRE = WIRE.replace(b'"schema":', b'"path":"batches/demo.bin","schema":')
REF = parse_ref(FILE_WIRE)
MIB = 1 << 20


def compete(root, index, barrier):
    def rows():
        yield (index,)
        # All eight writers have started before any of them can commit.
        barrier.wait(timeout=15)
        yield (-index,)

    try:
        publish(root, "batches/winner", BYTE, rows())
    except FileExistsError:
        sys.exit(errno.EEXIST)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.parent = self.root / "batches"
        self.parent.mkdir()
        self.target = self.root / REF.path

    def test_fixed_vectors(self):
        for name, schema, rows, data, digest in (
            (REF.path, SCHEMA, ROWS, DATA, SHA),
            ("batches/空", SMALL, [], HEADER, EMPTY_SHA),
            (
                "extremes",
                SMALL,
                [(-128, -32768), (127, 32767)],
                HEADER + bytes.fromhex("8000807fff7f"),
                SMALL_SHA,
            ),
        ):
            with self.subTest(name=name):
                ref = publish(self.root, name, schema, iter(rows))
                self.assertEqual((self.root / name).read_bytes(), data)
                self.assertEqual(stat.S_IMODE((self.root / name).stat().st_mode), 0o400)
                self.assertEqual(
                    (ref.path, ref.rows, ref.nbytes, ref.sha256),
                    (name, len(rows), len(data), digest),
                )
                if name == REF.path:
                    self.assertEqual(dump_ref(ref), FILE_WIRE)
                for raw in (ref, dump_ref(ref), dump_ref(ref).decode()):
                    with open_verified(self.root, raw, expected_schema=list(schema)) as batch:
                        self.assertEqual(batch.to_list(), rows)
                        self.assertEqual(batch.sha256, digest)
        self.assertEqual(set(self.parent.iterdir()), {self.target, self.parent / "空"})

    def test_validation_before_io(self):
        missing = self.root / "missing"
        with self.assertRaises(TypeError):
            open_verified(missing, REF)
        with self.assertRaises(TypeError):
            open_verified(missing, json.loads(FILE_WIRE), expected_schema=SCHEMA)
        for limit in (True, 1.0, IntSubclass(110), -1):
            with self.assertRaises(ValueError if limit == -1 else TypeError):
                open_verified(missing, b"!", expected_schema=SCHEMA, max_bytes=limit)
        for bad in (
            WIRE,
            FILE_WIRE.replace(b"ref_version", b"version"),
            FILE_WIRE.replace(b'"rows":2', b'"rows":3'),
            FILE_WIRE.replace(b'"rows":2', b'"rows":2,"rows":2'),
        ):
            with self.assertRaises(StructureError):
                open_verified(missing, bad, expected_schema=SCHEMA, max_bytes=0)
        with self.assertRaisesRegex(StructureError, "schema_mismatch"):
            open_verified(missing, REF, expected_schema=SMALL, max_bytes=0)
        with self.assertRaises(LimitError):
            open_verified(missing, REF, expected_schema=SCHEMA, max_bytes=109)
        limit = 256 * MIB
        for size, error in ((limit, FileNotFoundError), (limit + 1, LimitError)):
            ref = replace(REF, schema=BYTE, rows=size - len(BYTE_HEADER), nbytes=size)
            with self.assertRaises(error):
                open_verified(missing, ref, expected_schema=BYTE)
        self.target.write_bytes(DATA)
        for limit in (110, None):
            with open_verified(self.root, REF, expected_schema=SCHEMA, max_bytes=limit) as batch:
                self.assertEqual(sum(batch.column("ms")), 59)

    def test_lexical_paths_and_missing_directories(self):
        for path in (
            "",
            "/abs",
            "a/",
            ".",
            "../x",
            "a/../b",
            "a//b",
            "./a",
            "a\\b",
            "x\0",
            "\n",
            "\x7f",
            "\ud800",
            "é" * 128,
        ):
            with self.subTest(path=path):
                with self.assertRaises(PathError):
                    publish(self.root, path, SCHEMA, ROWS)
                with self.assertRaises(PathError):
                    raw = json.dumps(json.loads(WIRE) | {"path": path})
                    open_verified(self.root, raw, expected_schema=SCHEMA)
        with self.assertRaises(StructureError):
            publish(self.root, Path("file"), SCHEMA, ROWS)
        for root, error in (("", PathError), (self.parent, FileNotFoundError)):
            with self.assertRaises(error):
                publish(root, REF.path, SCHEMA, ROWS)
            with self.assertRaises(error):
                open_verified(root, REF, expected_schema=SCHEMA)
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_symlinks_and_non_directories(self):
        self.target.write_bytes(DATA)
        (self.root / "alias").symlink_to(self.parent)
        for path in ("alias/demo.bin", "batches/demo.bin/child"):
            with self.assertRaisesRegex(PathError, "invalid_path_component"):
                publish(self.root, path, SCHEMA, ROWS)
            with self.assertRaisesRegex(PathError, "invalid_path_component"):
                open_verified(self.root, replace(REF, path=path), expected_schema=SCHEMA)
        (self.root / "leaf").symlink_to(self.target)
        for path in ("leaf", "batches"):
            with self.assertRaises(PathError):
                open_verified(self.root, replace(REF, path=path), expected_schema=SCHEMA)
        with self.assertRaises(FileExistsError):
            publish(self.root, "leaf", SCHEMA, [])
        self.assertTrue((self.root / "leaf").is_symlink())
        self.assertEqual(self.target.read_bytes(), DATA)

    def test_trusted_root_prefixes(self):
        roots = ["/tmp"]
        if sys.platform == "darwin":
            user_tmp = subprocess.check_output(["getconf", "DARWIN_USER_TEMP_DIR"], text=True)
            roots.append(user_tmp.strip().replace("/private/var/", "/var/", 1))
        for prefix in roots:
            with self.subTest(prefix=prefix), tempfile.TemporaryDirectory(dir=prefix) as root:
                ref = publish(root, "file", SCHEMA, ROWS)
                with open_verified(root, ref, expected_schema=SCHEMA) as batch:
                    self.assertEqual(batch[:], ROWS)

    def test_fifo_rejected_without_a_writer(self):
        os.mkfifo(self.target)
        # A regression to a blocking open must time out, not hang the test runner.
        code = """
import sys
from agentbuf import PathError, open_verified, parse_ref
ref = parse_ref(sys.argv[2])
try:
    open_verified(sys.argv[1], ref, expected_schema=ref.schema)
except PathError:
    sys.exit(0)
sys.exit(1)
"""
        subprocess.run(
            [sys.executable, "-B", "-c", code, self.root, FILE_WIRE.decode()],
            check=True,
            timeout=10,
        )

    def test_socket_rejected_even_when_open_itself_fails(self):
        # Keep the path short enough for sockaddr_un even on macOS.
        with tempfile.TemporaryDirectory(dir="/tmp") as root, socket.socket(socket.AF_UNIX) as sock:
            sock.bind(os.path.join(root, "socket"))
            with self.assertRaises(PathError):
                open_verified(root, replace(REF, path="socket"), expected_schema=SCHEMA)

    def test_parent_pinned_while_streaming(self):
        moved = self.root / "moved"

        def rows():
            yield ROWS[0]
            self.assertFalse(self.target.exists())
            (temp,) = self.parent.iterdir()
            self.assertEqual(stat.S_IMODE(temp.stat().st_mode), 0o600)
            self.parent.rename(moved)
            self.parent.mkdir()
            yield ROWS[1]

        publish(self.root, REF.path, SCHEMA, rows())
        self.assertEqual(list(self.parent.iterdir()), [])
        self.assertEqual(list(moved.iterdir()), [moved / "demo.bin"])
        self.assertEqual((moved / "demo.bin").read_bytes(), DATA)

    def test_sync_and_close_before_link(self):
        fsync, link = os.fsync, os.link
        synced = []

        def check_sync(fd):
            info = os.fstat(fd)
            self.assertEqual(info.st_size, len(DATA))
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o400)
            fsync(fd)
            synced.append(fd)

        def check_link(tmp, target, *, src_dir_fd, dst_dir_fd, follow_symlinks):
            self.assertEqual(src_dir_fd, dst_dir_fd)
            self.assertFalse(follow_symlinks)
            self.assertEqual(len(synced), 1)
            with self.assertRaises(OSError) as error:
                os.fstat(synced[0])
            self.assertEqual(error.exception.errno, errno.EBADF)
            link(tmp, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd, follow_symlinks=False)

        with patch("os.fsync", check_sync), patch("os.link", check_link):
            self.assertEqual(publish(self.root, REF.path, SCHEMA, ROWS), REF)
        self.assertEqual(self.target.read_bytes(), DATA)

    def test_read_pinned_after_stat(self):
        self.target.write_bytes(DATA)
        fstat = os.fstat

        def swap(fd):
            info = fstat(fd)
            if stat.S_ISREG(info.st_mode) and not (self.parent / "old").exists():
                self.target.rename(self.parent / "old")
                self.target.write_bytes(DATA[:-1] + b"!")
            return info

        with (
            patch("os.fstat", swap),
            open_verified(self.root, REF, expected_schema=SCHEMA) as batch,
        ):
            self.assertEqual(list(batch), ROWS)
        with self.assertRaises(IntegrityError):
            open_verified(self.root, REF, expected_schema=SCHEMA)

    def test_eight_publishers(self):
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(8)
        workers = [ctx.Process(target=compete, args=(self.root, i, barrier)) for i in range(8)]
        try:
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=25)
                self.assertFalse(worker.is_alive())
            outcomes = [worker.exitcode for worker in workers]
            self.assertCountEqual(outcomes, [errno.EEXIST] * 7 + [0])
            winner = outcomes.index(0)
            target = self.parent / "winner"
            self.assertEqual(list(self.parent.iterdir()), [target])
            self.assertEqual(target.read_bytes(), BYTE_HEADER + struct.pack("bb", winner, -winner))
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.kill()
                    worker.join()
                worker.close()

    def test_integer_overflow_aborts_publication(self):
        with self.assertRaises(ValueDomainError) as error:
            publish(self.root, REF.path, SMALL, [(-128, 32767), (127, 32768)])
        self.assertEqual(error.exception.code, "invalid_integer")
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_failure_before_commit(self):
        class Abort(BaseException):
            pass

        def broken():
            yield from ROWS
            raise Abort("last row")

        with self.assertRaisesRegex(Abort, "last row"):
            publish(self.root, REF.path, SCHEMA, broken())
        with self.assertRaises(ValueDomainError):
            publish(self.root, REF.path, SCHEMA, ROWS + [(True, 1, 1)])
        for operation in ("os.fchmod", "os.fsync", "os.link"):
            with patch(operation, side_effect=PermissionError), self.assertRaises(PermissionError):
                publish(self.root, REF.path, SCHEMA, ROWS)
        self.assertEqual(list(self.parent.iterdir()), [])
        with patch("os.unlink", side_effect=OSError), self.assertRaises(Abort):
            publish(self.root, REF.path, SCHEMA, broken())
        self.assertFalse(self.target.exists())

    def test_failed_close_preserves_producer_exception(self):
        close = os.close

        def fail_writer_close(fd):
            writer = stat.S_ISREG(os.fstat(fd).st_mode)
            close(fd)
            if writer:
                raise OSError(errno.EIO, "close")

        def broken():
            yield from ROWS
            raise RuntimeError("producer")

        with patch("os.close", fail_writer_close):
            with self.assertRaisesRegex(RuntimeError, "producer"):
                publish(self.root, REF.path, SCHEMA, broken())
            with self.assertRaises(OSError):
                publish(self.root, REF.path, SCHEMA, ROWS)
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_cleanup_after_commit(self):
        failure = OSError(errno.EIO, "cleanup")
        with patch("os.unlink", side_effect=failure), self.assertRaises(PublishCommittedError) as e:
            publish(self.root, REF.path, SCHEMA, ROWS)
        self.assertTrue(e.exception.committed)
        self.assertEqual(e.exception.code, "cleanup_failed")
        self.assertEqual(e.exception.ref, REF)
        self.assertIs(e.exception.__cause__, failure)
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertEqual(self.target.stat().st_nlink, 2)
        with open_verified(self.root, e.exception.ref, expected_schema=SCHEMA) as batch:
            self.assertEqual(list(batch), ROWS)

    def test_size_and_header_before_digest(self):
        for data in (DATA[:-1], DATA + b"!", b"!" + DATA[1:]):
            self.target.write_bytes(data)
            ref = replace(REF, sha256=hashlib.sha256(data).hexdigest())
            with self.assertRaises(StructureError):
                open_verified(self.root, ref, expected_schema=SCHEMA)

    def test_mmap_threshold_and_suspended_iterators(self):
        for size in (MIB, MIB + 1):
            data = BYTE_HEADER + bytes(size - len(BYTE_HEADER))
            self.target.write_bytes(data)
            ref = replace(
                REF,
                schema=BYTE,
                rows=size - len(BYTE_HEADER),
                nbytes=size,
                sha256=hashlib.sha256(data).hexdigest(),
            )
            with patch("agentbuf.storage.mmap", wraps=mmap.mmap) as mapping:
                with open_verified(self.root, ref, expected_schema=BYTE) as batch:
                    self.assertEqual(mapping.call_count, int(size > MIB))
                    payload = batch._data
                    if size > MIB:
                        self.assertIsInstance(payload, mmap.mmap)
                        with self.assertRaises(TypeError):
                            payload[0] = 0
                    else:
                        self.assertIs(type(payload), bytes)
                    readers = [iter(batch), batch.scan(["x"]), batch.column("x")]
                    self.assertEqual([next(it) for it in readers], [(0,), (0,), 0])
                    self.assertEqual(batch[-1], (0,))
                if size > MIB:
                    self.assertTrue(payload.closed)
                batch.close()
                self.assertEqual(len(batch), ref.rows)
                for it in readers:
                    with self.assertRaises(ValueError):
                        next(it)

    def test_mmap_verification_failure_releases_mapping(self):
        data = DATA[:70] + bytes(20 * 60_000 - 8) + struct.pack("<d", float("inf"))
        mappings = []

        def capture(*args, **kwargs):
            mappings.append(mmap.mmap(*args, **kwargs))
            return mappings[-1]

        for payload, digest, error in (
            (data, SHA, IntegrityError),
            (data, hashlib.sha256(data).hexdigest(), ValueDomainError),
            (b"!" + data[1:], SHA, StructureError),
        ):
            self.target.write_bytes(payload)
            ref = replace(REF, rows=60_000, nbytes=len(payload), sha256=digest)
            with patch("agentbuf.storage.mmap", capture), self.assertRaises(error):
                open_verified(self.root, ref, expected_schema=SCHEMA)
            self.assertTrue(mappings[-1].closed)
