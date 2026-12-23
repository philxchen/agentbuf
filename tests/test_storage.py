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
    FILE_WIRE,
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
    PruneResult,
    PublishCommittedError,
    StructureError,
    ValueDomainError,
    dump_ref,
    open_verified,
    parse_ref,
    prune,
    publish,
)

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


def _stress_publisher(root, worker_id, rounds, n_rows, barrier, ref_queue):
    rows = [(worker_id * 1_000_000 + i, i % 50, float(i)) for i in range(n_rows)]
    barrier.wait(timeout=20)
    for r in range(rounds):
        ref = publish(root, f"batches/w{worker_id}-{r}.bin", SCHEMA, rows, sync=False)
        ref_queue.put((worker_id, dump_ref(ref)))


def _stress_reader(root, n_rows, ref_queue, stats_queue):
    expected_ms = sum(i % 50 for i in range(n_rows))
    opened = 0
    gone_before_open = 0
    while True:
        item = ref_queue.get(timeout=30)
        if item is None:
            break
        worker_id, wire = item
        try:
            with open_verified(root, wire, expected_schema=SCHEMA) as batch:
                if not isinstance(batch._data, mmap.mmap):
                    raise RuntimeError("expected mmap for >1 MiB batch")
                if batch[0] != (worker_id * 1_000_000, 0, 0.0):
                    raise RuntimeError("first row mismatch")
                if batch[-1] != (worker_id * 1_000_000 + n_rows - 1, (n_rows - 1) % 50, float(n_rows - 1)):
                    raise RuntimeError("last row mismatch")
                if sum(batch.column("ms")) != expected_ms:
                    raise RuntimeError("column sum mismatch")
                opened += 1
        except FileNotFoundError:
            gone_before_open += 1
    stats_queue.put((opened, gone_before_open))


def _stress_pruner(root, barrier, stop_event, stats_queue):
    barrier.wait(timeout=20)
    removed = 0
    orphans = 0
    while not stop_event.is_set():
        res = prune(root, "batches", max_files=2, orphan_age_s=3600)
        removed += res.removed_files
        orphans += res.removed_orphans
    res = prune(root, "batches", max_files=2, orphan_age_s=3600)
    stats_queue.put((removed + res.removed_files, orphans + res.removed_orphans))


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
                    (ref.path, ref.rows, ref.sha256),
                    (name, len(rows), digest),
                )
                if name == REF.path:
                    self.assertEqual(dump_ref(ref), FILE_WIRE)
                for raw in (ref, dump_ref(ref), dump_ref(ref).decode()):
                    with open_verified(self.root, raw, expected_schema=list(schema)) as batch:
                        self.assertEqual(batch.to_list(), rows)
                        self.assertEqual(batch.nbytes, len(data))
                        self.assertEqual(batch.sha256, digest)
        self.assertEqual(set(self.parent.iterdir()), {self.target, self.parent / "空"})

    def test_validation_before_io(self):
        missing = self.root / "missing"
        with self.assertRaises(TypeError):
            open_verified(missing, REF)
        with self.assertRaises(TypeError):
            open_verified(missing, json.loads(FILE_WIRE), expected_schema=SCHEMA)
        for limit in (True, 1.0, IntSubclass(80), -1):
            with self.assertRaises(ValueError if limit == -1 else TypeError):
                open_verified(missing, b"!", expected_schema=SCHEMA, max_bytes=limit)
        for bad in (
            WIRE,
            FILE_WIRE.replace(b'"version":1', b'"ref_version":1'),
            FILE_WIRE.replace(b'"rows":2', b'"rows":2,"rows":2'),
        ):
            with self.assertRaises(StructureError):
                open_verified(missing, bad, expected_schema=SCHEMA, max_bytes=0)
        with self.assertRaisesRegex(StructureError, "schema_mismatch"):
            open_verified(missing, REF, expected_schema=SMALL, max_bytes=0)
        with self.assertRaises(LimitError):
            open_verified(missing, REF, expected_schema=SCHEMA, max_bytes=79)
        limit = 256 * MIB
        for size, error in ((limit, FileNotFoundError), (limit + 1, LimitError)):
            ref = replace(REF, schema=BYTE, rows=size - len(BYTE_HEADER))
            with self.assertRaises(error):
                open_verified(missing, ref, expected_schema=BYTE)
        self.target.write_bytes(DATA)
        for limit in (80, None):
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

    def test_sync_false_skips_fsync_but_keeps_mode_and_commit_contract(self):
        link = os.link
        linked_fds = []
        opened = []
        os_open = os.open

        def track_open(path, flags, *args, **kwargs):
            fd = os_open(path, flags, *args, **kwargs)
            if flags & os.O_CREAT:
                opened.append(fd)
            return fd

        def check_link(tmp, target, *, src_dir_fd, dst_dir_fd, follow_symlinks):
            self.assertEqual(src_dir_fd, dst_dir_fd)
            self.assertFalse(follow_symlinks)
            self.assertEqual(len(opened), 1)
            with self.assertRaises(OSError) as error:
                os.fstat(opened[0])
            self.assertEqual(error.exception.errno, errno.EBADF)
            tmp_mode = stat.S_IMODE(os.stat(tmp, dir_fd=src_dir_fd, follow_symlinks=False).st_mode)
            self.assertEqual(tmp_mode, 0o400)
            linked_fds.append(opened[0])
            link(tmp, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd, follow_symlinks=False)

        with (
            patch("os.open", track_open),
            patch("os.fsync", side_effect=AssertionError("os.fsync must not run when sync=False")),
            patch("os.link", check_link),
        ):
            ref = publish(self.root, REF.path, SCHEMA, ROWS, sync=False)
        self.assertEqual(ref, REF)
        self.assertEqual(len(linked_fds), 1)
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o400)
        with open_verified(self.root, dump_ref(ref), expected_schema=SCHEMA) as batch:
            self.assertEqual(batch.to_list(), ROWS)

        # Exclusive collision, pre-commit cleanup, and post-commit cleanup behave identically.
        with (
            patch("os.fsync", side_effect=AssertionError("unexpected fsync")),
            self.assertRaises(FileExistsError),
        ):
            publish(self.root, REF.path, SCHEMA, ROWS, sync=False)
        self.assertEqual(list(self.parent.iterdir()), [self.target])

        with (
            patch("os.fsync", side_effect=AssertionError("unexpected fsync")),
            self.assertRaises(ValueDomainError),
        ):
            publish(self.root, "batches/bad.bin", SMALL, [(128, 0)], sync=False)
        self.assertEqual(list(self.parent.iterdir()), [self.target])

        failure = OSError(errno.EIO, "cleanup")
        with (
            patch("os.fsync", side_effect=AssertionError("unexpected fsync")),
            patch("os.unlink", side_effect=failure),
            self.assertRaises(PublishCommittedError) as err,
        ):
            publish(self.root, "batches/post.bin", SCHEMA, ROWS, sync=False)
        self.assertTrue(err.exception.committed)
        self.assertEqual(err.exception.code, "cleanup_failed")
        self.assertIs(err.exception.__cause__, failure)
        with open_verified(self.root, err.exception.ref, expected_schema=SCHEMA) as batch:
            self.assertEqual(batch.to_list(), ROWS)

    def test_sync_must_be_exact_bool_before_io(self):
        consumed = False

        def rows():
            nonlocal consumed
            consumed = True
            yield from ROWS

        for bad_sync in (0, 1, None, "false", "true", IntSubclass(1)):
            with self.subTest(sync=bad_sync), self.assertRaises(TypeError):
                publish(self.root / "missing", REF.path, SCHEMA, rows(), sync=bad_sync)
        self.assertFalse(consumed)
        self.assertEqual(list(self.parent.iterdir()), [])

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

    def test_wide_blocks_and_mapped_projection(self):
        schema = [(f"c{i}", "d", "u") for i in range(256)]
        row = (5e-324, -0.0) * 128
        body = json.dumps(schema, separators=(",", ":")).encode()
        header = b"AGBUF001" + hashlib.sha256(body).digest()
        record = bytes.fromhex("01000000000000000000000000000080") * 128
        for n in (31, 32, 33, 513):
            path = f"wide-{n}"
            ref = publish(self.root, path, schema, (row for _ in range(n)))
            self.assertEqual((self.root / path).read_bytes(), header + record * n)
            with open_verified(self.root, ref, expected_schema=schema) as batch:
                self.assertEqual(batch[30:33], [row] * min(n - 30, 3))
                self.assertEqual(batch[-1::-100], [row] * len(range(0, n, 100)))
                tail = batch.to_list(["c0", "c255"], start=-2)
                for pair in tail:
                    self.assertEqual(struct.pack("<dd", *pair), record[:16])
                mapping = batch._data
            if n == 513:
                self.assertTrue(mapping.closed)

    def test_failure_after_complete_blocks(self):
        def broken():
            for _ in range(2049):
                yield ROWS[0]
            raise OSError(errno.EIO, "producer")

        with self.assertRaisesRegex(OSError, "producer"):
            publish(self.root, REF.path, SCHEMA, broken())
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

    def test_directory_close_failure_after_commit(self):
        close = os.close
        failure = OSError(errno.EIO, "directory close")

        def fail_close(fd):
            directory = stat.S_ISDIR(os.fstat(fd).st_mode)
            close(fd)
            if directory:
                raise failure

        with patch("os.close", fail_close), self.assertRaises(PublishCommittedError) as e:
            publish(self.root, "table", SCHEMA, ROWS)
        self.assertIs(e.exception.__cause__, failure)
        self.assertEqual(e.exception.ref, replace(REF, path="table"))
        self.assertEqual((self.root / "table").read_bytes(), DATA)
        self.assertEqual((self.root / "table").stat().st_nlink, 1)

    def test_size_and_header_before_digest(self):
        for data in (DATA[:-1], DATA + b"!", b"!" + DATA[1:], DATA[:8] + b"\xff" * 32 + DATA[40:]):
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
        data = DATA[:40] + bytes(20 * 60_000 - 8) + struct.pack("<d", float("inf"))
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
            ref = replace(REF, rows=60_000, sha256=digest)
            with patch("agentbuf.storage.mmap", capture), self.assertRaises(error):
                open_verified(self.root, ref, expected_schema=SCHEMA)
            self.assertTrue(mappings[-1].closed)

    def test_interrupted_float_check_releases_mapping(self):
        data = DATA[:40] + bytes(20 * 60_000)
        self.target.write_bytes(data)
        ref = replace(REF, rows=60_000, sha256=hashlib.sha256(data).hexdigest())
        with self.target.open("rb") as stream:
            mapping = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
        failure = KeyboardInterrupt()
        with (
            patch("agentbuf.storage.mmap", return_value=mapping),
            patch("agentbuf.codec.math.isfinite", side_effect=failure),
            self.assertRaises(KeyboardInterrupt) as error,
        ):
            open_verified(self.root, ref, expected_schema=SCHEMA)
        self.assertIs(error.exception, failure)
        self.assertTrue(mapping.closed)

    def test_prune_inventory_age_files_bytes_and_oldest_first(self):
        import time

        refs = []
        now_ns = time.time_ns()
        for idx, name in enumerate(("a.bin", "b.bin", "c.bin")):
            ref = publish(self.root, f"batches/{name}", SCHEMA, ROWS)
            refs.append(ref)
            # Stagger mtimes strictly: a oldest (-300s), b middle (-100s), c newest (-10s).
            offset_ns = (300 - idx * 145) * 1_000_000_000
            os.utime(self.parent / name, ns=(now_ns - offset_ns, now_ns - offset_ns))

        # Dry-run inventory with no caps deletes nothing.
        inv = prune(self.root, "batches")
        self.assertEqual(inv, PruneResult(0, 0, 0, 3, 3 * len(DATA)))

        # max_files=2 evicts oldest (a.bin).
        r1 = prune(self.root, "batches", max_files=2)
        self.assertEqual(r1, PruneResult(1, len(DATA), 0, 2, 2 * len(DATA)))
        self.assertEqual({p.name for p in self.parent.iterdir()}, {"b.bin", "c.bin"})

        # max_bytes=len(DATA) evicts next oldest (b.bin), keeping c.bin.
        r2 = prune(self.root, "batches", max_bytes=len(DATA))
        self.assertEqual(r2, PruneResult(1, len(DATA), 0, 1, len(DATA)))
        self.assertEqual({p.name for p in self.parent.iterdir()}, {"c.bin"})

        # max_age_s=5 expires c.bin (mtime -10s).
        r3 = prune(self.root, "batches", max_age_s=5)
        self.assertEqual(r3, PruneResult(1, len(DATA), 0, 0, 0))
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_prune_preserves_non_agbuf_special_files_subdirs_and_fresh_orphans(self):
        import time

        publish(self.root, "batches/demo.bin", SCHEMA, ROWS)
        outside = self.root / "outside.bin"
        publish(self.root, "outside.bin", SCHEMA, ROWS)

        # Non-AGBUF001 regular files (>= 40 B and < 40 B), subdir with AGBUF001, symlink, FIFO.
        notes = self.parent / "notes.txt"
        notes.write_bytes(b"NOT_AGBUF_PAYLOAD" * 5)
        tiny = self.parent / "tiny.txt"
        tiny.write_bytes(b"hi")
        nested = self.parent / "nested"
        nested.mkdir()
        publish(self.root, "batches/nested/inner.bin", SCHEMA, ROWS)
        link = self.parent / "link.bin"
        link.symlink_to(outside)
        fifo = self.parent / "pipe.bin"
        os.mkfifo(fifo)

        # One fresh temp file and one aged orphan temp file.
        live_tmp = self.parent / ".agentbuf-live"
        live_tmp.write_bytes(b"AGBUF001" + b"\x00" * 40)
        stale_tmp = self.parent / ".agentbuf-stale"
        stale_tmp.write_bytes(b"partial")
        old_ns = time.time_ns() - 7200 * 1_000_000_000
        os.utime(stale_tmp, ns=(old_ns, old_ns))

        # Without orphan_age_s, only committed AGBUF001 demo.bin is unlinked.
        r1 = prune(self.root, "batches", max_files=0)
        self.assertEqual(r1, PruneResult(1, len(DATA), 0, 0, 0))
        self.assertFalse((self.parent / "demo.bin").exists())
        self.assertTrue(notes.is_file() and tiny.is_file())
        self.assertTrue((nested / "inner.bin").is_file())
        self.assertTrue(link.is_symlink() and outside.is_file())
        self.assertTrue(stat.S_ISFIFO(os.lstat(fifo).st_mode))
        self.assertTrue(live_tmp.is_file() and stale_tmp.is_file())

        # With orphan_age_s=3600, only stale_tmp is removed; live_tmp stays intact.
        r2 = prune(self.root, "batches", orphan_age_s=3600)
        self.assertEqual(r2, PruneResult(0, 0, 1, 0, 0))
        self.assertTrue(live_tmp.is_file())
        self.assertFalse(stale_tmp.exists())

        # Root-level prune (directory=None) removes outside.bin without touching batches/.
        r3 = prune(self.root, max_files=0)
        self.assertEqual(r3, PruneResult(1, len(DATA), 0, 0, 0))
        self.assertFalse(outside.exists())
        self.assertTrue(self.parent.is_dir())

    def test_prune_unlink_is_sigbus_safe_for_open_mmap_batch(self):
        n = 60_000  # 40 + 60000 * 20 = 1,200,040 B > 1 MiB -> mmap path
        rows = [(i, i % 50, float(i)) for i in range(n)]
        ref = publish(self.root, "batches/big.bin", SCHEMA, rows, sync=False)
        big_path = self.parent / "big.bin"
        self.assertGreater(big_path.stat().st_size, MIB)

        with open_verified(self.root, ref, expected_schema=SCHEMA) as batch:
            mapping = batch._data
            self.assertIsInstance(mapping, mmap.mmap)
            res = prune(self.root, "batches", max_files=0)
            self.assertEqual(res, PruneResult(1, 40 + 20 * n, 0, 0, 0))
            self.assertFalse(big_path.exists())
            # Backing inode stays alive until mmap closes -> full read succeeds with zero SIGBUS.
            self.assertEqual(batch[0], (0, 0, 0.0))
            self.assertEqual(batch[-1], (n - 1, (n - 1) % 50, float(n - 1)))
            self.assertEqual(sum(batch.column("ms")), sum(i % 50 for i in range(n)))
        self.assertTrue(mapping.closed)

    def test_prune_validation_symlink_escape_and_concurrent_unlink(self):
        missing = self.root / "missing"
        for bad_age in (True, False, "10", IntSubclass(1)):
            with self.assertRaises(TypeError):
                prune(missing, max_age_s=bad_age)
            with self.assertRaises(TypeError):
                prune(missing, orphan_age_s=bad_age)
        for bad_val in (-1, -0.5, float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                prune(missing, max_age_s=bad_val)
            with self.assertRaises(ValueError):
                prune(missing, orphan_age_s=bad_val)
        for bad_cap in (True, 1.0, IntSubclass(1), -1):
            err = ValueError if bad_cap == -1 else TypeError
            with self.assertRaises(err):
                prune(missing, max_files=bad_cap)
            with self.assertRaises(err):
                prune(missing, max_bytes=bad_cap)
        with self.assertRaises(PathError):
            prune("", max_files=0)
        with self.assertRaises(StructureError):
            prune(self.root, Path("batches"), max_files=0)
        with self.assertRaises(FileNotFoundError):
            prune(self.root, "no_such_dir", max_files=0)

        publish(self.root, "batches/demo.bin", SCHEMA, ROWS)
        (self.root / "alias").symlink_to(self.parent)
        for bad_dir in ("", "/abs", "../x", "a//b", "alias", "batches/demo.bin"):
            with self.subTest(directory=bad_dir), self.assertRaisesRegex(
                PathError, "invalid_path_component"
            ):
                prune(self.root, bad_dir, max_files=0)

        # Concurrent unlink (FileNotFoundError) is ignored without crashing or double-counting.
        real_unlink = os.unlink

        def race_unlink(path, *, dir_fd=None):
            real_unlink(path, dir_fd=dir_fd)
            raise FileNotFoundError(errno.ENOENT, "already gone", path)

        with patch("os.unlink", race_unlink):
            res = prune(self.root, "batches", max_files=0)
        self.assertEqual(res, PruneResult(0, 0, 0, 0, 0))
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_multiprocess_concurrent_publish_mmap_and_prune(self):
        ctx = multiprocessing.get_context("spawn")
        n_rows = 60_000  # 40 + 60,000 * 20 = 1,200,040 B > 1 MiB -> mmap path
        n_pubs = 2
        rounds = 3
        barrier = ctx.Barrier(n_pubs + 1)
        stop_event = ctx.Event()
        ref_queue = ctx.Queue()
        reader_stats = ctx.Queue()
        pruner_stats = ctx.Queue()

        pubs = [
            ctx.Process(
                target=_stress_publisher,
                args=(self.root, wid, rounds, n_rows, barrier, ref_queue),
            )
            for wid in range(n_pubs)
        ]
        readers = [
            ctx.Process(target=_stress_reader, args=(self.root, n_rows, ref_queue, reader_stats))
            for _ in range(2)
        ]
        pruner = ctx.Process(
            target=_stress_pruner, args=(self.root, barrier, stop_event, pruner_stats)
        )
        all_procs = [*pubs, *readers, pruner]
        try:
            for proc in all_procs:
                proc.start()
            for pub in pubs:
                pub.join(timeout=30)
                self.assertEqual(pub.exitcode, 0)
            for _ in readers:
                ref_queue.put(None)
            for reader in readers:
                reader.join(timeout=30)
                self.assertEqual(reader.exitcode, 0)
            stop_event.set()
            pruner.join(timeout=20)
            self.assertEqual(pruner.exitcode, 0)

            total_opened = 0
            total_gone = 0
            for _ in readers:
                opened, gone = reader_stats.get(timeout=5)
                total_opened += opened
                total_gone += gone
            removed_files, removed_orphans = pruner_stats.get(timeout=5)
            self.assertEqual(total_opened + total_gone, n_pubs * rounds)
            self.assertEqual(removed_orphans, 0)

            final = prune(self.root, "batches", max_files=2)
            self.assertLessEqual(final.remaining_files, 2)
            self.assertEqual(removed_files + final.removed_files + final.remaining_files, n_pubs * rounds)
            leftover_temps = [p for p in self.parent.iterdir() if p.name.startswith(".agentbuf-")]
            self.assertEqual(leftover_temps, [])
        finally:
            stop_event.set()
            for proc in all_procs:
                if proc.is_alive():
                    proc.kill()
                    proc.join()
                proc.close()
