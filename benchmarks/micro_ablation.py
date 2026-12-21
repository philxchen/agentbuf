"""System micro-level ablation benchmark for AgentBuf (AGBUF001).

Decomposes wall-clock time across:
1. Serialization / deserialization (pure Python vs auto-native vs resident preload)
2. Path traversal defense, schema/unit checks, SHA-256 integrity, and float finiteness
3. Disk I/O (buffered write, fchmod + fsync, hard-link commit/unlink, cold vs warm read/mmap)
4. IPC & multi-agent concurrency (cold subprocess startup, persistent pipe IPC,
   1-to-K broadcast fan-out and K-way concurrent pipelines across threads, resident processes,
   and cold subprocesses)
"""

import argparse
import ctypes
import fcntl
import gc
import hashlib
import json
import math
import mmap
import os
import platform
import random
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve()
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

import audit_jitter

BASE_SCHEMA = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "ms"),
    ("ok", "b", "bool"),
)
MIXED_SCHEMA = BASE_SCHEMA + (("score", "d", "ratio"),)
MODES = ("pure", "auto", "resident")


def _rss_bytes() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss if sys.platform == "darwin" else rss * 1024


def _make_rows(n: int, *, mixed: bool = False) -> list[tuple]:
    if mixed:
        return [
            (
                1700000000 + i,
                i % 1000,
                i % 500,
                i % 2,
                (-0.0, 5e-324, 0.5, 1024.0)[i % 4],
            )
            for i in range(n)
        ]
    return [(1700000000 + i, i % 1000, i % 500, i % 2) for i in range(n)]


def _iter_rows(n: int, *, mixed: bool = False):
    if mixed:
        vals = (-0.0, 5e-324, 0.5, 1024.0)
        for i in range(n):
            yield (1700000000 + i, i % 1000, i % 500, i % 2, vals[i % 4])
    else:
        for i in range(n):
            yield (1700000000 + i, i % 1000, i % 500, i % 2)


def _expected_elapsed_sum(n: int) -> int:
    cycles, rem = divmod(n, 500)
    return cycles * 124750 + rem * (rem - 1) // 2


def _mincore_residency(path: Path) -> tuple[int, int]:
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_COPY) as data:
        count = (len(data) + mmap.PAGESIZE - 1) // mmap.PAGESIZE
        flags = (ctypes.c_ubyte * count)()
        address = ctypes.addressof(ctypes.c_char.from_buffer(data))
        if ctypes.CDLL(None, use_errno=True).mincore(
            ctypes.c_void_p(address), ctypes.c_size_t(len(data)), flags
        ):
            raise OSError(ctypes.get_errno(), "mincore")
        return sum(flag & 1 for flag in flags), count


def _detect_compiler() -> str | None:
    """Return the selected C++23 compiler string matching native/backend.py."""
    cxx = os.environ.get("CXX")
    candidates = (cxx,) if cxx else ("clang++", "g++", "c++")
    for cand in candidates:
        if cand and (Path(cand).is_file() or shutil.which(cand)):
            probe = subprocess.run([cand, "--version"], capture_output=True, text=True, check=False)
            first = next(
                (ln.strip() for ln in (probe.stdout + "\n" + probe.stderr).splitlines() if ln.strip()),
                "",
            )
            return f"{cand}: {first}" if first else cand
    return None


def _run_quiet(cmd: list[str], *, env: dict[str, str]) -> None:
    """Run a build/venv command quietly, flushing output only on failure."""
    proc = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        if proc.stdout:
            sys.stderr.write(proc.stdout)
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        raise subprocess.CalledProcessError(proc.returncode, cmd, proc.stdout, proc.stderr)


def _setup_venvs(tmp: Path, *, include_native: bool) -> dict[str, str]:
    """Build pure and optional native wheels from current workspace into isolated venvs."""
    wheels = tmp / "wheels"
    wheels.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.pop("VIRTUAL_ENV", None)
    env["PYTHONNOUSERSITE"] = "1"
    uv = ["uv", "--no-cache", "--no-config"]
    _run_quiet([*uv, "build", "--wheel", "--out-dir", str(wheels), "."], env=env)
    pure_whl = min(wheels.glob("agentbuf-0.*.whl"))
    specs: dict[str, list[str]] = {"pure": [str(pure_whl)]}
    if include_native:
        _run_quiet(
            [
                *uv,
                "build",
                "--python",
                sys.executable,
                "--no-build-isolation",
                "--wheel",
                "--out-dir",
                str(wheels),
                "native",
            ],
            env=env,
        )
        native_whl = min(wheels.glob("agentbuf_native-*.whl"))
        specs["auto"] = [str(pure_whl), str(native_whl)]

    venvs: dict[str, str] = {}
    for name, whls in specs.items():
        vdir = tmp / f"venv_{name}"
        _run_quiet([*uv, "venv", "--no-project", "--python", sys.executable, str(vdir)], env=env)
        vpy = str(vdir / "bin" / "python")
        _run_quiet([*uv, "pip", "install", "--python", vpy, "--no-index", "--no-deps", *whls], env=env)
        venvs[name] = vpy
    if "auto" in venvs:
        venvs["resident"] = venvs["auto"]
    return venvs


def _worker_stages(mode: str, kind: str, n: int, depth: int, *, pin_cpu: int | None = None) -> dict:
    """Measure fine-grained producer, verification, disk I/O, and query stages."""
    audit_jitter.apply_cpu_pin(pin_cpu)
    with audit_jitter.pause_gc():
        return _worker_stages_inner(mode, kind, n, depth)


def _worker_stages_inner(mode: str, kind: str, n: int, depth: int) -> dict:
    import agentbuf
    from contextlib import ExitStack
    from itertools import chain
    from agentbuf import codec, reference, storage

    if mode == "resident":
        agentbuf.preload(required=True)

    mixed = kind == "mixed"
    schema = MIXED_SCHEMA if mixed else BASE_SCHEMA
    rows = _make_rows(n, mixed=mixed)
    expected_sum = _expected_elapsed_sum(n)
    mem_budget = max(codec._DEFAULT_LIMIT, 40 + n * 40)
    rel_parts = [f"d{i}" for i in range(depth - 1)] + ["timing.bin"]
    rel_path = "/".join(rel_parts)

    # Warm up pure-Python imports on 16 rows without loading _native in auto mode.
    warm_data, warm_ref = agentbuf.pack_rows(schema, rows[:16])
    with agentbuf.read_buffer(warm_data, agentbuf.dump_ref(warm_ref), expected_schema=schema) as b:
        sum(b.column("elapsed"))
    del warm_data, warm_ref

    now = time.perf_counter_ns

    # 1. Schema & Reference building overhead
    t0 = now()
    layout = codec.Layout.build(schema)
    t1 = now()
    layout_build_ns = t1 - t0

    # Measure public pack_rows first so auto mode captures real first-time >16k lazy dlopen.
    t0 = now()
    payload, pub_ref = agentbuf.pack_rows(schema, rows, max_bytes=mem_budget)
    pub_wire = agentbuf.dump_ref(pub_ref)
    t1 = now()
    pack_rows_first_ns = t1 - t0

    # Steady-state public pack_rows (after any lazy dlopen)
    t0 = now()
    payload2, pub_ref2 = agentbuf.pack_rows(schema, rows, max_bytes=mem_budget)
    pub_wire2 = agentbuf.dump_ref(pub_ref2)
    t1 = now()
    pack_rows_total_ns = t1 - t0
    if payload2 != payload or pub_wire2 != pub_wire:
        raise ValueError("pack mismatch")

    # 2. Pure encode vs SHA-256 vs Reference.__post_init__ vs dump_ref
    is_seq = type(rows) in codec._TUPLE_OR_LIST
    t0 = now()
    native = codec.loaded_native()
    if native is None and is_seq and len(rows) > codec.NATIVE_THRESHOLD:
        native = codec.get_native()
    if native is not None:
        if is_seq:
            buf, packed = codec.pack_seq_with_native(native, layout, rows, 0, n, layout.header)
        else:
            buf, packed = codec.pack_with_native(native, layout, iter(rows), n, layout.header)
    else:
        chunk, packed = codec.pack_python_block(layout, iter(rows), n)
        buf = layout.header + chunk
    t1 = now()
    encode_only_ns = t1 - t0
    if packed != n or buf != payload:
        raise ValueError("unexpected encode mismatch")

    # Generator iteration + encode overhead (real-world lazy generator input)
    gen = _iter_rows(n, mixed=mixed)
    t0 = now()
    _, _ = agentbuf.pack_rows(schema, gen, max_bytes=mem_budget)
    t1 = now()
    pack_rows_generator_ns = t1 - t0

    t0 = now()
    digest_hex = hashlib.sha256(buf).hexdigest()
    t1 = now()
    sha256_only_ns = t1 - t0

    t0 = now()
    ref_obj = reference.Reference(reference.VERSION, None, layout.schema, n, digest_hex)
    t1 = now()
    ref_init_ns = t1 - t0

    t0 = now()
    wire = agentbuf.dump_ref(ref_obj)
    t1 = now()
    dump_ref_ns = t1 - t0
    if wire != pub_wire:
        raise ValueError("wire mismatch")

    # 3. Consumer validation breakdown (in-memory)
    t0 = now()
    parsed = agentbuf.parse_ref(pub_wire)
    t1 = now()
    parse_ref_ns = t1 - t0

    t0 = now()
    _, chk_layout, expected_nbytes = reference.check_read(parsed, schema, mem_budget, file=False)
    t1 = now()
    check_read_parsed_ns = t1 - t0

    t0 = now()
    reference.check_read(pub_wire, schema, mem_budget, file=False)
    t1 = now()
    check_read_raw_ns = t1 - t0

    t0 = now()
    if len(payload) != expected_nbytes or payload[:40] != chk_layout.header:
        raise ValueError("header mismatch")
    t1 = now()
    header_check_ns = t1 - t0

    t0 = now()
    d = hashlib.sha256(chk_layout.header)
    stride = chk_layout.row.size
    chunk_size = (1 << 20) // stride * stride
    with memoryview(payload) as view:
        for offset in range(40, expected_nbytes, chunk_size):
            d.update(view[offset : offset + chunk_size])
    if d.hexdigest() != pub_ref.sha256:
        raise ValueError("digest mismatch")
    t1 = now()
    verify_sha256_ns = t1 - t0

    # Directly time float finiteness pass alone on mixed schemas
    verify_native = codec.loaded_native() if n <= codec.NATIVE_THRESHOLD else codec.get_native()
    double_offsets = chk_layout.double_offsets
    double_fn = (
        verify_native.all_finite_doubles
        if (double_offsets and verify_native is not None and math.isfinite is codec._ISFINITE)
        else None
    )
    floats = (
        chk_layout.projection([i for i, (_, code, _) in enumerate(chk_layout.schema) if code == "d"])
        if (double_offsets and double_fn is None)
        else None
    )
    t0 = now()
    if double_offsets:
        with memoryview(payload) as view:
            for offset in range(40, expected_nbytes, chunk_size):
                with view[offset : offset + chunk_size] as chunk:
                    if double_fn is not None:
                        if not double_fn(chunk, stride, double_offsets):
                            raise ValueError("nonfinite")
                    elif not all(map(math.isfinite, chain.from_iterable(floats.iter_unpack(chunk)))):
                        raise ValueError("nonfinite")
    t1 = now()
    verify_float_finite_ns = t1 - t0

    t0 = now()
    with agentbuf.read_buffer(payload, pub_wire, expected_schema=schema, max_bytes=mem_budget) as batch:
        t1 = now()
        read_buffer_total_ns = t1 - t0
        t2 = now()
        col_sum = sum(batch.column("elapsed"))
        t3 = now()
        query_column_ns = t3 - t2
        t4 = now()
        expanded = batch.to_list()
        t5 = now()
        query_expand_ns = t5 - t4
        if col_sum != expected_sum or len(expanded) != n:
            raise ValueError("query verification mismatch")
    del expanded

    # 4. File I/O & POSIX Security Micro-breakdown
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / Path(*rel_parts[:-1])).mkdir(parents=True, exist_ok=True)
        root_str = str(root)

        # 4a. Lexical path + pinned O_NOFOLLOW traversal alone
        t0 = now()
        parts = reference.path_components(rel_path)
        with storage._parent(root_str, parts) as parent_fd:
            pass
        t1 = now()
        path_traversal_ns = t1 - t0

        # 4b. Pre-packed disk I/O stage breakdown (isolates write, fchmod+fsync, link+unlink)
        with storage._parent(root_str, parts) as parent_fd:
            tmp_name = ".micro-tmp"
            t0 = now()
            fd = os.open(
                tmp_name,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                0o600,
                dir_fd=parent_fd,
            )
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(payload)
                stream.flush()
            t1 = now()
            disk_open_write_flush_ns = t1 - t0

            t2 = now()
            os.fchmod(fd, 0o400)
            os.fsync(fd)
            os.close(fd)
            t3 = now()
            disk_fchmod_fsync_close_ns = t3 - t2

            t4 = now()
            os.link(tmp_name, "manual.bin", src_dir_fd=parent_fd, dst_dir_fd=parent_fd, follow_symlinks=False)
            os.unlink(tmp_name, dir_fd=parent_fd)
            t5 = now()
            disk_link_unlink_ns = t5 - t4

        # 4c. Public publish() end-to-end (list vs generator)
        t0 = now()
        file_ref = agentbuf.publish(root, rel_path, schema, rows)
        file_wire = agentbuf.dump_ref(file_ref)
        t1 = now()
        publish_total_ns = t1 - t0

        gen_rel = "/".join([*rel_parts[:-1], "timing_gen.bin"])
        t0 = now()
        _ = agentbuf.publish(root, gen_rel, schema, _iter_rows(n, mixed=mixed))
        t1 = now()
        publish_generator_ns = t1 - t0

        # Warm the published file's page cache before timing warm open_fstat_map and open_verified.
        _ = (root / rel_path).read_bytes()

        # 4d. Separate file open+fstat+read/mmap setup from full open_verified()
        t0 = now()
        file_parts = reference.path_components(rel_path)
        with ExitStack() as cleanup:
            with storage._parent(root_str, file_parts) as parent_fd:
                rfd = storage._open(file_parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, parent_fd)
                try:
                    _ = storage._read(rfd, expected_nbytes, cleanup)
                finally:
                    os.close(rfd)
        t1 = now()
        open_fstat_map_ns = t1 - t0

        # 4e. open_verified() warm + query
        t0 = now()
        with agentbuf.open_verified(root, file_wire, expected_schema=schema) as batch:
            t1 = now()
            open_verified_warm_ns = t1 - t0
            t2 = now()
            file_sum = sum(batch.column("elapsed"))
            t3 = now()
            file_column_ns = t3 - t2
            if file_sum != expected_sum:
                raise ValueError("file sum mismatch")

        # 4f. Cold-cache open_verified() on uncached copy (F_NOCACHE / DONTNEED)
        cold_rel = "/".join([*rel_parts[:-1], "cold.bin"])
        cold_target = root / cold_rel
        src_file = root / rel_path
        with src_file.open("rb") as sf, cold_target.open("xb") as df:
            if sys.platform == "darwin":
                fcntl.fcntl(df, fcntl.F_NOCACHE, 1)
            shutil.copyfileobj(sf, df, 1 << 20)
            df.flush()
            os.fchmod(df.fileno(), 0o400)
            os.fsync(df.fileno())
            if sys.platform == "linux":
                os.posix_fadvise(df.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        cold_res_before, cold_pages = _mincore_residency(cold_target)
        cold_wire = file_wire.replace(rel_path.encode(), cold_rel.encode())
        t0 = now()
        with agentbuf.open_verified(root, cold_wire, expected_schema=schema) as batch:
            t1 = now()
            open_verified_cold_ns = t1 - t0
            t2 = now()
            cold_sum = sum(batch.column("elapsed"))
            t3 = now()
            file_column_cold_ns = t3 - t2
            if cold_sum != expected_sum:
                raise ValueError("cold file sum mismatch")

    return {
        "mode": mode,
        "kind": kind,
        "rows": n,
        "depth": depth,
        "payload_B": len(payload),
        "ref_B": len(pub_wire),
        "cold_pages_before": cold_res_before,
        "total_pages": cold_pages,
        "layout_build_ns": layout_build_ns,
        "pack_rows_first_ns": pack_rows_first_ns,
        "pack_rows_total_ns": pack_rows_total_ns,
        "pack_rows_generator_ns": pack_rows_generator_ns,
        "encode_only_ns": encode_only_ns,
        "sha256_only_ns": sha256_only_ns,
        "ref_init_ns": ref_init_ns,
        "dump_ref_ns": dump_ref_ns,
        "parse_ref_ns": parse_ref_ns,
        "check_read_parsed_ns": check_read_parsed_ns,
        "check_read_raw_ns": check_read_raw_ns,
        "header_check_ns": header_check_ns,
        "verify_sha256_ns": verify_sha256_ns,
        "verify_float_finite_ns": verify_float_finite_ns,
        "read_buffer_total_ns": read_buffer_total_ns,
        "query_column_ns": query_column_ns,
        "query_expand_ns": query_expand_ns,
        "path_traversal_ns": path_traversal_ns,
        "disk_open_write_flush_ns": disk_open_write_flush_ns,
        "disk_fchmod_fsync_close_ns": disk_fchmod_fsync_close_ns,
        "disk_link_unlink_ns": disk_link_unlink_ns,
        "publish_total_ns": publish_total_ns,
        "publish_generator_ns": publish_generator_ns,
        "open_fstat_map_ns": open_fstat_map_ns,
        "open_verified_warm_ns": open_verified_warm_ns,
        "open_verified_cold_ns": open_verified_cold_ns,
        "file_column_ns": file_column_ns,
        "file_column_cold_ns": file_column_cold_ns,
        "peak_rss_B": _rss_bytes(),
    }


def _worker_resident_server(mode: str, role: str) -> None:
    """Persistent JSON-line worker over pipes for isolating IPC from process startup."""
    import agentbuf

    if mode == "resident":
        agentbuf.preload(required=True)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        op = req.get("op")
        if op == "stop":
            break
        t0 = time.perf_counter_ns()
        if role == "producer":
            n = req["rows"]
            rows = _iter_rows(n, mixed=False)
            t_gen = time.perf_counter_ns()
            ref = agentbuf.publish(req["root"], req["path"], BASE_SCHEMA, rows)
            wire = agentbuf.dump_ref(ref).decode("utf-8")
            t_done = time.perf_counter_ns()
            resp = {
                "wire": wire,
                "gen_ns": t_gen - t0,
                "work_ns": t_done - t_gen,
                "total_ns": t_done - t0,
            }
        elif role == "consumer":
            wire = req["wire"]
            t_start = time.perf_counter_ns()
            with agentbuf.open_verified(req["root"], wire, expected_schema=BASE_SCHEMA) as batch:
                t_ver = time.perf_counter_ns()
                total = sum(batch.column("elapsed"))
                t_sum = time.perf_counter_ns()
            if total != _expected_elapsed_sum(req["rows"]):
                raise ValueError("wrong sum")
            resp = {
                "verify_ns": t_ver - t_start,
                "sum_ns": t_sum - t_ver,
                "total_ns": t_sum - t_start,
                "elapsed_sum": total,
            }
        elif role == "pipeline":
            n = req["rows"]
            rows = _iter_rows(n, mixed=False)
            if req["transport"] == "file":
                wire = agentbuf.dump_ref(agentbuf.publish(req["root"], req["path"], BASE_SCHEMA, rows))
                with agentbuf.open_verified(req["root"], wire, expected_schema=BASE_SCHEMA) as batch:
                    total = sum(batch.column("elapsed"))
            else:
                payload, ref = agentbuf.pack_rows(BASE_SCHEMA, rows)
                wire = agentbuf.dump_ref(ref)
                with agentbuf.read_buffer(payload, wire, expected_schema=BASE_SCHEMA) as batch:
                    total = sum(batch.column("elapsed"))
            if total != _expected_elapsed_sum(n):
                raise ValueError("wrong sum")
            resp = {"total_ns": time.perf_counter_ns() - t0, "elapsed_sum": total}
        else:
            raise ValueError(f"unknown role {role}")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


def _worker_cold_ipc(mode: str, role: str, root: str, rel_path: str, n: int, transport: str) -> None:
    """Single-shot cold subprocess for producer or consumer in pipe/file handoff."""
    t_import0 = time.perf_counter_ns()
    import agentbuf

    if mode == "resident":
        agentbuf.preload(required=True)
    t_import1 = time.perf_counter_ns()

    if role == "producer":
        rows = _iter_rows(n, mixed=False)
        t0 = time.perf_counter_ns()
        if transport == "file":
            wire = agentbuf.dump_ref(agentbuf.publish(root, rel_path, BASE_SCHEMA, rows))
            t1 = time.perf_counter_ns()
            sys.stdout.buffer.write(wire)
            sys.stdout.buffer.flush()
        else:
            payload, ref = agentbuf.pack_rows(BASE_SCHEMA, rows)
            wire = agentbuf.dump_ref(ref)
            t1 = time.perf_counter_ns()
            header = len(wire).to_bytes(4, "little") + len(payload).to_bytes(8, "little")
            sys.stdout.buffer.write(header + wire + payload)
            sys.stdout.buffer.flush()
        t2 = time.perf_counter_ns()
        sys.stderr.write(
            json.dumps(
                {
                    "import_ns": t_import1 - t_import0,
                    "produce_ns": t1 - t0,
                    "pipe_write_ns": t2 - t1,
                    "rss_B": _rss_bytes(),
                }
            )
        )
    else:
        t0 = time.perf_counter_ns()
        if transport == "file":
            wire = sys.stdin.buffer.read(131073)
            t1 = time.perf_counter_ns()
            with agentbuf.open_verified(root, wire, expected_schema=BASE_SCHEMA) as batch:
                t2 = time.perf_counter_ns()
                elapsed = sum(batch.column("elapsed"))
                t3 = time.perf_counter_ns()
        else:
            hdr = sys.stdin.buffer.read(12)
            wire_len = int.from_bytes(hdr[:4], "little")
            data_len = int.from_bytes(hdr[4:12], "little")
            wire = sys.stdin.buffer.read(wire_len)
            payload = sys.stdin.buffer.read(data_len)
            t1 = time.perf_counter_ns()
            with agentbuf.read_buffer(payload, wire, expected_schema=BASE_SCHEMA) as batch:
                t2 = time.perf_counter_ns()
                elapsed = sum(batch.column("elapsed"))
                t3 = time.perf_counter_ns()
        if elapsed != _expected_elapsed_sum(n):
            raise ValueError("wrong sum")
        sys.stdout.write(
            json.dumps(
                {
                    "import_ns": t_import1 - t_import0,
                    "pipe_read_ns": t1 - t0,
                    "verify_ns": t2 - t1,
                    "sum_ns": t3 - t2,
                    "rss_B": _rss_bytes(),
                }
            )
        )


def _worker_thread_fanout(mode: str, root: str, wire: bytes, n: int, k: int) -> dict:
    """1-to-K concurrent consumer reads inside one process using ThreadPoolExecutor."""
    import agentbuf

    if mode == "resident":
        agentbuf.preload(required=True)

    expected = _expected_elapsed_sum(n)

    def consume():
        with agentbuf.open_verified(root, wire, expected_schema=BASE_SCHEMA) as batch:
            total = sum(batch.column("elapsed"))
            if total != expected:
                raise ValueError("wrong sum")
            return total

    t0 = time.perf_counter_ns()
    with ThreadPoolExecutor(max_workers=k) as pool:
        results = list(pool.map(lambda _: consume(), range(k)))
    t1 = time.perf_counter_ns()
    if len(results) != k:
        raise ValueError("missing thread results")
    return {"wall_ns": t1 - t0, "rss_B": _rss_bytes()}


def _worker_thread_pipelines(mode: str, root: str, n: int, k: int, transport: str) -> dict:
    """K concurrent producer+consumer tasks inside one process via threads (exposes GIL)."""
    import agentbuf

    if mode == "resident":
        agentbuf.preload(required=True)

    expected = _expected_elapsed_sum(n)

    def run_one(idx: int):
        rows = _iter_rows(n, mixed=False)
        if transport == "file":
            rel = f"t{idx}/batch.bin"
            (Path(root) / f"t{idx}").mkdir(exist_ok=True)
            wire = agentbuf.dump_ref(agentbuf.publish(root, rel, BASE_SCHEMA, rows))
            with agentbuf.open_verified(root, wire, expected_schema=BASE_SCHEMA) as batch:
                total = sum(batch.column("elapsed"))
        else:
            payload, ref = agentbuf.pack_rows(BASE_SCHEMA, rows)
            wire = agentbuf.dump_ref(ref)
            with agentbuf.read_buffer(payload, wire, expected_schema=BASE_SCHEMA) as batch:
                total = sum(batch.column("elapsed"))
        if total != expected:
            raise ValueError("wrong sum")

    t0 = time.perf_counter_ns()
    with ThreadPoolExecutor(max_workers=k) as pool:
        list(pool.map(run_one, range(k)))
    t1 = time.perf_counter_ns()
    return {"wall_ns": t1 - t0, "rss_B": _rss_bytes()}


def _run_cold_pair(vpy: str, mode: str, root: str, rel: str, n: int, transport: str) -> dict:
    t0 = time.perf_counter_ns()
    with subprocess.Popen(
        [vpy, "-B", str(HERE), "--worker-cold-ipc", mode, "producer", root, rel, str(n), transport],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as prod:
        cons = subprocess.run(
            [vpy, "-B", str(HERE), "--worker-cold-ipc", mode, "consumer", root, rel, str(n), transport],
            stdin=prod.stdout,
            capture_output=True,
            check=True,
        )
        prod_err = prod.communicate()[1]
        if prod.returncode != 0:
            raise RuntimeError(prod_err.decode())
    t1 = time.perf_counter_ns()
    p_info = json.loads(prod_err.decode())
    c_info = json.loads(cons.stdout.decode())
    return {
        "wall_ms": (t1 - t0) / 1e6,
        "producer_import_ms": p_info["import_ns"] / 1e6,
        "produce_ms": p_info["produce_ns"] / 1e6,
        "consumer_import_ms": c_info["import_ns"] / 1e6,
        "pipe_read_ms": c_info["pipe_read_ns"] / 1e6,
        "verify_ms": c_info["verify_ns"] / 1e6,
        "sum_ms": c_info["sum_ns"] / 1e6,
        "producer_rss_B": p_info["rss_B"],
        "consumer_rss_B": c_info["rss_B"],
    }


def _spawn_resident_pool(vpy: str, mode: str, role: str, count: int) -> list[subprocess.Popen]:
    procs = []
    for _ in range(count):
        proc = subprocess.Popen(
            [vpy, "-B", str(HERE), "--worker-resident", mode, role],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        procs.append(proc)
    return procs


def _stop_resident_pool(procs: list[subprocess.Popen]) -> None:
    for proc in procs:
        try:
            proc.stdin.write(json.dumps({"op": "stop"}) + "\n")
            proc.stdin.flush()
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def measure_stages(
    venvs: dict[str, str],
    modes: list[str],
    rounds: int,
    seed: int,
    *,
    warmup_rounds: int = 1,
    pin_cpu: int | None = None,
) -> list[dict]:
    cases = [
        ("small", 100, 2),
        ("small", 10_000, 2),
        ("small", 100_000, 2),
        ("mixed", 100_000, 2),
        ("small", 1_000_000, 2),
        ("small", 10_000, 1),
        ("small", 10_000, 5),
    ]
    rng = random.Random(seed)
    pin_args = ["--pin-cpu", str(pin_cpu)] if pin_cpu is not None else []
    for w in range(warmup_rounds):
        warm_jobs = [(m, kind, n, d) for m in modes for kind, n, d in cases]
        rng.shuffle(warm_jobs)
        for m, kind, n, d in warm_jobs:
            subprocess.run(
                [venvs[m], "-B", str(HERE), *pin_args, "--worker-stages", m, kind, str(n), str(d)],
                check=True,
                stdout=subprocess.DEVNULL,
            )
        print(f"[stages] completed warmup {w + 1}/{warmup_rounds}", flush=True)
    samples = []
    for r in range(1, rounds + 1):
        jobs = [(m, kind, n, d) for m in modes for kind, n, d in cases]
        rng.shuffle(jobs)
        for m, kind, n, d in jobs:
            out = subprocess.check_output(
                [venvs[m], "-B", str(HERE), *pin_args, "--worker-stages", m, kind, str(n), str(d)],
                text=True,
            )
            samples.append({"round": r, **json.loads(out)})
        print(f"[stages] completed round {r}/{rounds}", flush=True)
    return samples


def measure_ipc(
    venvs: dict[str, str],
    modes: list[str],
    rounds: int,
    seed: int,
    *,
    warmup_rounds: int = 1,
) -> dict:
    sizes = (100, 10_000, 100_000, 1_000_000)
    rng = random.Random(seed + 10)
    cold_samples = []
    resident_samples = []
    startup_samples = []

    if warmup_rounds > 0:
        for _ in range(warmup_rounds):
            for m in modes:
                subprocess.run([venvs[m], "-B", "-c", "pass"], check=True)
                preload_stmt = (
                    "import agentbuf; agentbuf.preload(required=True)"
                    if m == "resident"
                    else "import agentbuf"
                )
                subprocess.run([venvs[m], "-B", "-c", preload_stmt], check=True)
                with tempfile.TemporaryDirectory() as td:
                    (Path(td) / "runs").mkdir()
                    _run_cold_pair(venvs[m], m, td, "runs/warm.bin", 10_000, "file")
        print(f"[ipc] completed {warmup_rounds} warmup pass(es)", flush=True)

    for r in range(1, rounds + 1):
        for m in modes:
            t0 = time.perf_counter_ns()
            subprocess.run([venvs[m], "-B", "-c", "pass"], check=True)
            t1 = time.perf_counter_ns()
            preload_stmt = "import agentbuf; agentbuf.preload(required=True)" if m == "resident" else "import agentbuf"
            t2 = time.perf_counter_ns()
            subprocess.run([venvs[m], "-B", "-c", preload_stmt], check=True)
            t3 = time.perf_counter_ns()
            startup_samples.append(
                {
                    "round": r,
                    "mode": m,
                    "bare_python_ms": (t1 - t0) / 1e6,
                    "python_plus_import_ms": (t3 - t2) / 1e6,
                }
            )

    for r in range(1, rounds + 1):
        jobs = []
        for m in modes:
            for n in sizes:
                jobs.append((m, n, "file"))
                if n <= 100_000:
                    jobs.append((m, n, "pipe"))
        rng.shuffle(jobs)
        for m, n, transport in jobs:
            with tempfile.TemporaryDirectory() as td:
                (Path(td) / "runs").mkdir()
                rec = _run_cold_pair(venvs[m], m, td, "runs/timing.bin", n, transport)
                cold_samples.append({"round": r, "mode": m, "rows": n, "transport": transport, **rec})
        print(f"[ipc-cold] completed round {r}/{rounds}", flush=True)

    for m in modes:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "runs").mkdir()
            prod = subprocess.Popen(
                [venvs[m], "-B", str(HERE), "--worker-resident", m, "producer"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            cons = subprocess.Popen(
                [venvs[m], "-B", str(HERE), "--worker-resident", m, "consumer"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            try:
                prod.stdin.write(json.dumps({"root": td, "path": "runs/warm.bin", "rows": 16, "transport": "file"}) + "\n")
                prod.stdin.flush()
                warm_p = json.loads(prod.stdout.readline())
                cons.stdin.write(json.dumps({"root": td, "wire": warm_p["wire"], "rows": 16}) + "\n")
                cons.stdin.flush()
                json.loads(cons.stdout.readline())

                for r in range(1, rounds + 1):
                    for idx, n in enumerate(sizes):
                        rel = f"runs/r{r}_{idx}.bin"
                        t0 = time.perf_counter_ns()
                        prod.stdin.write(
                            json.dumps({"root": td, "path": rel, "rows": n, "transport": "file"}) + "\n"
                        )
                        prod.stdin.flush()
                        p_resp = json.loads(prod.stdout.readline())
                        cons.stdin.write(
                            json.dumps({"root": td, "wire": p_resp["wire"], "rows": n}) + "\n"
                        )
                        cons.stdin.flush()
                        c_resp = json.loads(cons.stdout.readline())
                        t2 = time.perf_counter_ns()
                        resident_samples.append(
                            {
                                "round": r,
                                "mode": m,
                                "rows": n,
                                "producer_work_ms": p_resp["work_ns"] / 1e6,
                                "consumer_verify_ms": c_resp["verify_ns"] / 1e6,
                                "consumer_sum_ms": c_resp["sum_ns"] / 1e6,
                                "ipc_orchestration_ms": ((t2 - t0) - p_resp["total_ns"] - c_resp["total_ns"]) / 1e6,
                                "wall_ms": (t2 - t0) / 1e6,
                            }
                        )
            finally:
                _stop_resident_pool([prod, cons])
        print(f"[ipc-resident] completed mode {m}", flush=True)

    return {"startup": startup_samples, "cold_ipc": cold_samples, "resident_ipc": resident_samples}


def measure_concurrency(
    venvs: dict[str, str],
    modes: list[str],
    rounds: int,
    *,
    warmup_rounds: int = 1,
) -> dict:
    """Measure 1-to-K broadcast fan-out and K concurrent producer-consumer pipelines."""
    ks = (1, 4, 8, 16)
    fanout_samples = []
    pipeline_samples = []

    # 1. 1-to-K broadcast fan-out on 1,000,000 rows (threads, processes_resident, processes_cold)
    for m in modes:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "runs").mkdir()
            pub_out = subprocess.check_output(
                [
                    venvs[m],
                    "-B",
                    "-c",
                    (
                        "import sys, agentbuf; "
                        "rows=((1700000000+i,i%1000,i%500,i%2) for i in range(1000000)); "
                        "ref=agentbuf.publish(sys.argv[1],'runs/fanout.bin',"
                        "(('utc','q','unix_s'),('count','i','items'),('elapsed','i','ms'),('ok','b','bool')),rows); "
                        "sys.stdout.buffer.write(agentbuf.dump_ref(ref))"
                    ),
                    td,
                ]
            )
            wire_str = pub_out.decode("utf-8")
            pool = _spawn_resident_pool(venvs[m], m, "consumer", max(ks))
            try:
                # Warm resident pool plus optional cold-process & thread warmup
                for p in pool:
                    p.stdin.write(json.dumps({"root": td, "wire": wire_str, "rows": 1_000_000}) + "\n")
                    p.stdin.flush()
                for p in pool:
                    json.loads(p.stdout.readline())
                if warmup_rounds > 0:
                    subprocess.run(
                        [
                            venvs[m],
                            "-B",
                            str(HERE),
                            "--worker-cold-ipc",
                            m,
                            "consumer",
                            td,
                            "runs/fanout.bin",
                            "1000000",
                            "file",
                        ],
                        input=pub_out,
                        stdout=subprocess.DEVNULL,
                        check=True,
                    )
                    subprocess.run(
                        [venvs[m], "-B", str(HERE), "--worker-thread-fanout", m, td, wire_str, "1000000", "1"],
                        stdout=subprocess.DEVNULL,
                        check=True,
                    )

                for r in range(1, rounds + 1):
                    for k in ks:
                        # 1a. Resident parallel worker processes
                        t0 = time.perf_counter_ns()
                        for p in pool[:k]:
                            p.stdin.write(json.dumps({"root": td, "wire": wire_str, "rows": 1_000_000}) + "\n")
                            p.stdin.flush()
                        for p in pool[:k]:
                            resp = json.loads(p.stdout.readline())
                            if resp["elapsed_sum"] != 249_500_000:
                                raise ValueError("fanout resident mismatch")
                        t1 = time.perf_counter_ns()
                        fanout_samples.append(
                            {
                                "round": r,
                                "mode": m,
                                "executor": "processes_resident",
                                "k": k,
                                "rows": 1_000_000,
                                "wall_ms": (t1 - t0) / 1e6,
                            }
                        )

                        # 1b. Cold parallel subprocesses
                        t0 = time.perf_counter_ns()
                        procs = [
                            subprocess.Popen(
                                [
                                    venvs[m],
                                    "-B",
                                    str(HERE),
                                    "--worker-cold-ipc",
                                    m,
                                    "consumer",
                                    td,
                                    "runs/fanout.bin",
                                    "1000000",
                                    "file",
                                ],
                                stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                            )
                            for _ in range(k)
                        ]
                        for p in procs:
                            p.stdin.write(pub_out)
                            p.stdin.close()
                        for p in procs:
                            out = p.stdout.read()
                            if p.wait() != 0 or not out:
                                raise RuntimeError("fanout process failed")
                        t1 = time.perf_counter_ns()
                        fanout_samples.append(
                            {
                                "round": r,
                                "mode": m,
                                "executor": "processes_cold",
                                "k": k,
                                "rows": 1_000_000,
                                "wall_ms": (t1 - t0) / 1e6,
                            }
                        )

                        # 1c. Threads in one process
                        th_out = subprocess.check_output(
                            [
                                venvs[m],
                                "-B",
                                str(HERE),
                                "--worker-thread-fanout",
                                m,
                                td,
                                wire_str,
                                "1000000",
                                str(k),
                            ],
                            text=True,
                        )
                        fanout_samples.append(
                            {
                                "round": r,
                                "mode": m,
                                "executor": "threads",
                                "k": k,
                                "rows": 1_000_000,
                                "wall_ms": json.loads(th_out)["wall_ns"] / 1e6,
                            }
                        )
            finally:
                _stop_resident_pool(pool)
        print(f"[concurrency-fanout] completed mode {m}", flush=True)

    # 2. K concurrent producer+consumer pipelines: small (1,000 rows) vs large (100,000 rows),
    # file (fsync + link) vs pipe buffer (pack_rows + read_buffer), across threads / resident procs / cold procs.
    for m in modes:
        pool = _spawn_resident_pool(venvs[m], m, "pipeline", max(ks))
        try:
            with tempfile.TemporaryDirectory() as warm_td:
                for idx, p in enumerate(pool):
                    (Path(warm_td) / f"w{idx}").mkdir()
                    p.stdin.write(
                        json.dumps({"root": warm_td, "path": f"w{idx}/b.bin", "rows": 16, "transport": "file"}) + "\n"
                    )
                    p.stdin.flush()
                for p in pool:
                    json.loads(p.stdout.readline())

            for r in range(1, rounds + 1):
                for n in (1_000, 100_000):
                    for transport in ("file", "pipe"):
                        for k in ks:
                            # 2a. Resident parallel worker processes
                            with tempfile.TemporaryDirectory() as td:
                                for idx in range(k):
                                    (Path(td) / f"r{idx}").mkdir()
                                t0 = time.perf_counter_ns()
                                for idx, p in enumerate(pool[:k]):
                                    p.stdin.write(
                                        json.dumps(
                                            {
                                                "root": td,
                                                "path": f"r{idx}/batch.bin",
                                                "rows": n,
                                                "transport": transport,
                                            }
                                        )
                                        + "\n"
                                    )
                                    p.stdin.flush()
                                for p in pool[:k]:
                                    json.loads(p.stdout.readline())
                                t1 = time.perf_counter_ns()
                                pipeline_samples.append(
                                    {
                                        "round": r,
                                        "mode": m,
                                        "executor": "processes_resident",
                                        "transport": transport,
                                        "rows": n,
                                        "k": k,
                                        "wall_ms": (t1 - t0) / 1e6,
                                    }
                                )

                            # 2b. Cold parallel producer+consumer subprocess pairs
                            with tempfile.TemporaryDirectory() as td:
                                for idx in range(k):
                                    (Path(td) / f"p{idx}").mkdir()
                                t0 = time.perf_counter_ns()
                                pairs = []
                                for idx in range(k):
                                    rel = f"p{idx}/batch.bin"
                                    prod = subprocess.Popen(
                                        [
                                            venvs[m],
                                            "-B",
                                            str(HERE),
                                            "--worker-cold-ipc",
                                            m,
                                            "producer",
                                            td,
                                            rel,
                                            str(n),
                                            transport,
                                        ],
                                        stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE,
                                    )
                                    cons = subprocess.Popen(
                                        [
                                            venvs[m],
                                            "-B",
                                            str(HERE),
                                            "--worker-cold-ipc",
                                            m,
                                            "consumer",
                                            td,
                                            rel,
                                            str(n),
                                            transport,
                                        ],
                                        stdin=prod.stdout,
                                        stdout=subprocess.PIPE,
                                    )
                                    prod.stdout.close()
                                    pairs.append((prod, cons))
                                for prod, cons in pairs:
                                    out = cons.stdout.read()
                                    err = prod.stderr.read()
                                    if cons.wait() != 0 or prod.wait() != 0 or not out:
                                        raise RuntimeError(f"concurrent pair failed: {err.decode()}")
                                t1 = time.perf_counter_ns()
                                pipeline_samples.append(
                                    {
                                        "round": r,
                                        "mode": m,
                                        "executor": "processes_cold",
                                        "transport": transport,
                                        "rows": n,
                                        "k": k,
                                        "wall_ms": (t1 - t0) / 1e6,
                                    }
                                )

                            # 2c. Threads in one process
                            with tempfile.TemporaryDirectory() as td:
                                th_out = subprocess.check_output(
                                    [
                                        venvs[m],
                                        "-B",
                                        str(HERE),
                                        "--worker-thread-pipelines",
                                        m,
                                        td,
                                        str(n),
                                        str(k),
                                        transport,
                                    ],
                                    text=True,
                                )
                                pipeline_samples.append(
                                    {
                                        "round": r,
                                        "mode": m,
                                        "executor": "threads",
                                        "transport": transport,
                                        "rows": n,
                                        "k": k,
                                        "wall_ms": json.loads(th_out)["wall_ns"] / 1e6,
                                    }
                                )
        finally:
            _stop_resident_pool(pool)
        print(f"[concurrency-pipeline] completed mode {m}", flush=True)

    return {"fanout": fanout_samples, "pipelines": pipeline_samples}


def _summarize(results: dict) -> dict:
    """Compute medians and stage percentage shares for clear bottleneck attribution."""
    stage_medians = []
    stage_groups: dict[tuple, list[dict]] = {}
    for s in results["stages"]:
        key = (s["mode"], s["kind"], s["rows"], s["depth"])
        stage_groups.setdefault(key, []).append(s)

    ns_keys = [k for k in results["stages"][0] if k.endswith("_ns")]
    for key, grp in sorted(stage_groups.items()):
        rec = {
            "mode": key[0],
            "kind": key[1],
            "rows": key[2],
            "depth": key[3],
            "payload_B": grp[0]["payload_B"],
            "ref_B": grp[0]["ref_B"],
            "cold_pages_before": grp[0]["cold_pages_before"],
            "total_pages": grp[0]["total_pages"],
            "peak_rss_MiB": round(statistics.median(g["peak_rss_B"] for g in grp) / (1 << 20), 2),
        }
        for k in ns_keys:
            rec[k.removesuffix("_ns") + "_ms"] = round(statistics.median(g[k] for g in grp) / 1e6, 4)
        key_stage_ns = (
            "pack_rows_total_ns",
            "read_buffer_total_ns",
            "publish_total_ns",
            "open_verified_warm_ns",
            "open_verified_cold_ns",
        )
        iqr_pct: dict[str, float] = {}
        p90_ms: dict[str, float] = {}
        for k in key_stage_ns:
            st = audit_jitter.distribution_stats([g[k] for g in grp], scale=1e-6, digits=4)
            ms_name = k.removesuffix("_ns") + "_ms"
            iqr_pct[ms_name] = float(st["iqr_pct"])
            p90_ms[ms_name] = float(st["p90"])
        rec["iqr_pct"] = iqr_pct
        rec["p90_ms"] = p90_ms
        pub_total = rec["publish_total_ms"]
        if pub_total > 0:
            rec["publish_encode_pct"] = round(100.0 * rec["encode_only_ms"] / pub_total, 1)
            rec["publish_sha256_pct"] = round(100.0 * rec["sha256_only_ms"] / pub_total, 1)
            rec["publish_write_pct"] = round(100.0 * rec["disk_open_write_flush_ms"] / pub_total, 1)
            rec["publish_fsync_pct"] = round(100.0 * rec["disk_fchmod_fsync_close_ms"] / pub_total, 1)
            rec["publish_link_pct"] = round(100.0 * rec["disk_link_unlink_ms"] / pub_total, 1)
        stage_medians.append(rec)

    ipc_startup_med = {}
    for m in results["modes"]:
        grp = [s for s in results["ipc"]["startup"] if s["mode"] == m]
        ipc_startup_med[m] = {
            "bare_python_ms": round(statistics.median(g["bare_python_ms"] for g in grp), 2),
            "python_plus_import_ms": round(statistics.median(g["python_plus_import_ms"] for g in grp), 2),
        }

    cold_ipc_med = []
    cold_groups: dict[tuple, list[dict]] = {}
    for s in results["ipc"]["cold_ipc"]:
        cold_groups.setdefault((s["mode"], s["transport"], s["rows"]), []).append(s)
    for key, grp in sorted(cold_groups.items()):
        rec = {"mode": key[0], "transport": key[1], "rows": key[2]}
        for col in (
            "wall_ms",
            "producer_import_ms",
            "produce_ms",
            "consumer_import_ms",
            "pipe_read_ms",
            "verify_ms",
            "sum_ms",
        ):
            rec[col] = round(statistics.median(g[col] for g in grp), 3)
        wall_st = audit_jitter.distribution_stats([g["wall_ms"] for g in grp], digits=3)
        rec["wall_iqr_pct"] = wall_st["iqr_pct"]
        rec["wall_p90_ms"] = wall_st["p90"]
        rec["startup_plus_pipe_share_pct"] = round(
            100.0 * max(0.0, rec["wall_ms"] - rec["produce_ms"] - rec["verify_ms"] - rec["sum_ms"]) / rec["wall_ms"],
            1,
        )
        cold_ipc_med.append(rec)

    res_ipc_med = []
    res_groups: dict[tuple, list[dict]] = {}
    for s in results["ipc"]["resident_ipc"]:
        res_groups.setdefault((s["mode"], s["rows"]), []).append(s)
    for key, grp in sorted(res_groups.items()):
        rec = {"mode": key[0], "rows": key[1]}
        for col in (
            "wall_ms",
            "producer_work_ms",
            "consumer_verify_ms",
            "consumer_sum_ms",
            "ipc_orchestration_ms",
        ):
            rec[col] = round(statistics.median(g[col] for g in grp), 3)
        wall_st = audit_jitter.distribution_stats([g["wall_ms"] for g in grp], digits=3)
        rec["wall_iqr_pct"] = wall_st["iqr_pct"]
        rec["wall_p90_ms"] = wall_st["p90"]
        res_ipc_med.append(rec)

    fanout_med = []
    fanout_groups: dict[tuple, list[dict]] = {}
    for s in results["concurrency"]["fanout"]:
        fanout_groups.setdefault((s["mode"], s["executor"], s["k"]), []).append(s)
    for key, grp in sorted(fanout_groups.items()):
        wall_st = audit_jitter.distribution_stats([g["wall_ms"] for g in grp], digits=2)
        wall = float(wall_st["median"])
        fanout_med.append(
            {
                "mode": key[0],
                "executor": key[1],
                "k": key[2],
                "wall_ms": wall,
                "wall_iqr_pct": wall_st["iqr_pct"],
                "wall_p90_ms": wall_st["p90"],
                "total_rows_per_s": round(key[2] * 1_000_000 / (wall / 1000.0)),
            }
        )

    pipe_conc_med = []
    pipe_groups: dict[tuple, list[dict]] = {}
    for s in results["concurrency"]["pipelines"]:
        pipe_groups.setdefault((s["mode"], s["executor"], s["transport"], s["rows"], s["k"]), []).append(s)
    for key, grp in sorted(pipe_groups.items()):
        wall_st = audit_jitter.distribution_stats([g["wall_ms"] for g in grp], digits=2)
        wall = float(wall_st["median"])
        pipe_conc_med.append(
            {
                "mode": key[0],
                "executor": key[1],
                "transport": key[2],
                "rows": key[3],
                "k": key[4],
                "wall_ms": wall,
                "wall_iqr_pct": wall_st["iqr_pct"],
                "wall_p90_ms": wall_st["p90"],
                "pipelines_per_s": round(key[4] / (wall / 1000.0), 1),
            }
        )

    return {
        "meta": results["meta"],
        "stages": stage_medians,
        "ipc_startup": ipc_startup_med,
        "cold_ipc": cold_ipc_med,
        "resident_ipc": res_ipc_med,
        "concurrency_fanout": fanout_med,
        "concurrency_pipelines": pipe_conc_med,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--warmup-rounds", type=int, default=1)
    parser.add_argument("--concurrency-rounds", type=int, default=3)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--pin-cpu", type=int, default=None)
    parser.add_argument("--skip-native", action="store_true")
    parser.add_argument("--cpu", default="")
    parser.add_argument("--out", type=Path, default=ROOT / "benchmarks/results/micro-ablation")
    parser.add_argument("--worker-stages", nargs=4)
    parser.add_argument("--worker-resident", nargs=2)
    parser.add_argument("--worker-cold-ipc", nargs=6)
    parser.add_argument("--worker-thread-fanout", nargs=5)
    parser.add_argument("--worker-thread-pipelines", nargs=5)
    args = parser.parse_args()

    if args.worker_stages:
        m, kind, n_s, d_s = args.worker_stages
        print(json.dumps(_worker_stages(m, kind, int(n_s), int(d_s), pin_cpu=args.pin_cpu)))
        return 0
    if args.worker_resident:
        _worker_resident_server(*args.worker_resident)
        return 0
    if args.worker_cold_ipc:
        m, role, root, rel, n_s, tr = args.worker_cold_ipc
        _worker_cold_ipc(m, role, root, rel, int(n_s), tr)
        return 0
    if args.worker_thread_fanout:
        m, root, wire_s, n_s, k_s = args.worker_thread_fanout
        print(json.dumps(_worker_thread_fanout(m, root, wire_s.encode("utf-8"), int(n_s), int(k_s))))
        return 0
    if args.worker_thread_pipelines:
        m, root, n_s, k_s, tr = args.worker_thread_pipelines
        print(json.dumps(_worker_thread_pipelines(m, root, int(n_s), int(k_s), tr)))
        return 0

    out = args.out.resolve()
    if out.is_relative_to((ROOT / "benchmarks/reports").resolve()):
        parser.error("choose an output directory outside reports")

    with tempfile.TemporaryDirectory(prefix="agentbuf-micro-") as td:
        venvs = _setup_venvs(Path(td), include_native=not args.skip_native)
        modes = [m for m in MODES if m in venvs]
        s0 = audit_jitter.sample_proc_stat()
        stages = measure_stages(
            venvs,
            modes,
            args.rounds,
            args.seed,
            warmup_rounds=args.warmup_rounds,
            pin_cpu=args.pin_cpu,
        )
        s1 = audit_jitter.sample_proc_stat()
        ipc = measure_ipc(venvs, modes, args.rounds, args.seed, warmup_rounds=args.warmup_rounds)
        s2 = audit_jitter.sample_proc_stat()
        concurrency = measure_concurrency(
            venvs,
            modes,
            args.concurrency_rounds,
            warmup_rounds=args.warmup_rounds,
        )
        s3 = audit_jitter.sample_proc_stat()
        results = {
            "meta": {
                "timestamp_utc": datetime.now(UTC).isoformat(),
                "cpu": args.cpu or audit_jitter.detect_cpu(),
                "platform": platform.platform(),
                "machine": platform.machine(),
                "python": platform.python_implementation() + " " + platform.python_version(),
                "native_compiler": None if args.skip_native else _detect_compiler(),
                "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                "rounds": args.rounds,
                "warmup_rounds": args.warmup_rounds,
                "concurrency_rounds": args.concurrency_rounds,
                "seed": args.seed,
                "modes": modes,
                "pinned_cpu": args.pin_cpu if hasattr(os, "sched_setaffinity") else None,
                "page_size_B": mmap.PAGESIZE,
                "host_stability": {
                    "stages": audit_jitter.proc_stat_delta(s0, s1),
                    "ipc": audit_jitter.proc_stat_delta(s1, s2),
                    "concurrency": audit_jitter.proc_stat_delta(s2, s3),
                },
            },
            "modes": modes,
            "stages": stages,
            "ipc": ipc,
            "concurrency": concurrency,
        }
    summary = _summarize(results)
    out.mkdir(parents=True, exist_ok=True)
    (out / "raw.json").write_text(json.dumps(results, indent=2) + "\n")
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Saved micro-ablation results to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
