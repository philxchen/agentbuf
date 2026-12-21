"""Measure a locally installed wheel with fresh workers and checked page residency."""

import argparse
import ctypes
import fcntl
import hashlib
import json
import mmap
import os
import platform
import resource
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from zipfile import ZipFile

HERE = Path(__file__).resolve()
SCHEMA = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "ms"),
    ("ok", "b", "bool"),
)
NAME = "runs/timing.bin"
# Fixed inputs and independent little-endian struct encodings (AGBUF001).
CASES = {
    "small": (
        100,
        4950,
        "1beff51ea6db1551825091538e8db98d4a70c225f8904cea2e4c84a2ae47fa20",
    ),
    "limit": (
        493445,
        123102290,
        "97716a8eb1544edddd1ccb88196b637e18f007db6b24d6087c10e402e0181368",
    ),
    "file": (
        1000000,
        249500000,
        "4295b09729362d70e2dab684a763eed36447964f0219d5dcd6328204911f4f70",
    ),
}
LEGACY_CASES = {
    "small": (100, 4950, "c56813736e74ffbfbd818bbcec09863837f09ba75d9812a95db432f4ab097528"),
    "limit": (
        493441,
        123100520,
        "b27cf15589083bc193b48d612043f7641f9b8462ee8db3e3b3ed5cb0b810ba93",
    ),
    "file": (
        1000000,
        249500000,
        "de74b34fd548c4e67f7ece79c86ab419e882f08f46caae5496fef1da6c838783",
    ),
}


def residency(path):
    # MAP_PRIVATE gives from_buffer an address without reading or modifying any page.
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_COPY) as data:
        count = (len(data) + mmap.PAGESIZE - 1) // mmap.PAGESIZE
        flags = (ctypes.c_ubyte * count)()
        address = ctypes.addressof(ctypes.c_char.from_buffer(data))
        if ctypes.CDLL(None, use_errno=True).mincore(
            ctypes.c_void_p(address), ctypes.c_size_t(len(data)), flags
        ):
            raise OSError(ctypes.get_errno(), "mincore")
        return sum(flag & 1 for flag in flags), count


def prepare(source, target, mode):
    # Limit cache manipulation to a disposable copy of our own published file.
    target.parent.mkdir(parents=True)
    with source.open("rb") as src, target.open("xb") as dst:
        if mode == "cold" and sys.platform == "darwin":
            fcntl.fcntl(dst, fcntl.F_NOCACHE, 1)
        shutil.copyfileobj(src, dst, 1 << 20)
        dst.flush()
        os.fchmod(dst.fileno(), 0o400)
        os.fsync(dst)
        if mode == "cold" and sys.platform == "linux":
            os.posix_fadvise(dst.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    if mode == "warm":
        target.read_bytes()


def rss():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (
        1 if sys.platform == "darwin" else 1024
    )


def worker(mode):
    from agentbuf import dump_ref, open_verified, pack_rows, publish, read_buffer

    n, expected, digest = CASES.get(mode, CASES["file"])
    sample = {"mode": mode, "rows": n, "payload_B": 40 + n * 17}
    if mode in ("cold", "warm"):
        wire = sys.stdin.buffer.read()
        loaded, pages = residency(Path(NAME))
        if loaded != (0 if mode == "cold" else pages):
            raise RuntimeError(f"{mode} cache precondition failed: {loaded}/{pages} pages")
        sample.update(resident=loaded, pages=pages)
        start = perf_counter_ns()
        batch = open_verified(".", wire, expected_schema=SCHEMA)
    else:
        rows = ((1700000000 + i, i % 1000, i % 500, i % 2) for i in range(n))
        start = perf_counter_ns()
        if mode == "file":
            ref = publish(".", NAME, SCHEMA, rows)
            actual_size = Path(NAME).stat().st_size
        else:
            payload, ref = pack_rows(SCHEMA, rows)
            actual_size = len(payload)
        wire = dump_ref(ref)
        sample["pack_ns"] = perf_counter_ns() - start
        if actual_size != sample["payload_B"] or ref.sha256 != digest:
            raise ValueError("wrong payload")
        if mode == "file":
            sys.stdout.buffer.write(wire)
            print(json.dumps(dict(sample, ref_B=len(wire), peak_B=rss())), file=sys.stderr)
            return
        start = perf_counter_ns()
        batch = read_buffer(payload, wire, expected_schema=SCHEMA)
    sample["verify_ns"] = perf_counter_ns() - start
    with batch:
        start = perf_counter_ns()
        total = sum(batch.column("elapsed"))
        sample["sum_ns"] = perf_counter_ns() - start
        sample["before_expand_B"] = rss()
        start = perf_counter_ns()
        expanded = batch.to_list()
        sample["expand_ns"] = perf_counter_ns() - start
        if batch.sha256 != digest or len(expanded) != n or total != expected:
            raise ValueError("incorrect batch")
        if sum(row[2] for row in expanded) != expected or sum(row[3] for row in expanded) != n // 2:
            raise ValueError("incorrect expanded rows")
    print(json.dumps(dict(sample, ref_B=len(wire), elapsed_sum=total, peak_B=rss())))


def trial(root, mode, wire=b""):
    result = subprocess.run(
        [sys.executable, "-IB", HERE, "--worker", mode],
        cwd=root,
        check=False,
        capture_output=True,
        input=wire,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode())
    if mode == "file":
        return json.loads(result.stderr), result.stdout
    return json.loads(result.stdout)


def measure():
    for i in range(5):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "runs").mkdir()
            for mode in ("small", "limit"):
                yield trial(root, mode)
            producer, wire = trial(root, "file")
            yield producer
            for mode in ("cold", "warm") if i % 2 == 0 else ("warm", "cold"):
                prepare(root / NAME, root / mode / NAME, mode)
                yield trial(root / mode, mode, wire)


def summarize(samples):
    legacy = bool(samples and samples[0].get("payload_B") == 95 + samples[0].get("rows", 0) * 17)
    cases = LEGACY_CASES if legacy else CASES
    header_B = 95 if legacy else 40
    ref_sizes = {"small": 231, "limit": 237} if legacy else {"small": 205, "limit": 208}
    default_ref_B = 264 if legacy else 222
    groups = {}
    for mode in ("small", "limit", "file", "cold", "warm"):
        rows = [r for r in samples if r["mode"] == mode]
        n, expected, _ = cases.get(mode, cases["file"])
        keys = {"rows", "payload_B", "ref_B", "peak_B"}
        if mode in cases:
            keys.add("pack_ns")
        if mode != "file":
            keys.update(("verify_ns", "sum_ns", "before_expand_B", "expand_ns", "elapsed_sum"))
        if mode in ("cold", "warm"):
            keys.update(("resident", "pages"))
        if len(rows) != 5:
            raise ValueError("missing or duplicate samples")
        for row in rows:
            if set(row) != keys | {"mode"} or any(
                type(row[k]) is not int or row[k] <= 0 for k in keys - {"resident"}
            ):
                raise ValueError("invalid sample")
            if (row["rows"], row["payload_B"], row.get("elapsed_sum", expected)) != (
                n,
                header_B + n * 17,
                expected,
            ):
                raise ValueError("wrong workload")
            if row["ref_B"] != ref_sizes.get(mode, default_ref_B):
                raise ValueError("wrong reference size")
            if "pages" in row and row["resident"] != (row["pages"] if mode == "warm" else 0):
                raise ValueError("incorrect cache state")
        groups[mode] = {k: median(r[k] for r in rows) for k in sorted(keys)}
    if len(samples) != 25:
        raise ValueError("unexpected samples")
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--cpu", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    import agentbuf

    package = Path(sysconfig.get_path("purelib")) / "agentbuf"
    if Path(agentbuf.__file__).resolve() != (package / "__init__.py").resolve():
        raise RuntimeError("run from an isolated wheel installation")
    with ZipFile(args.wheel) as archive:
        for path in package.glob("*.py"):
            if path.read_bytes() != archive.read(f"agentbuf/{path.name}"):
                raise ValueError("installed code differs from wheel")
    meta = {
        "started_utc": datetime.now(UTC).isoformat(),
        "cpu": args.cpu,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "agentbuf": version("agentbuf"),
        "page_B": mmap.PAGESIZE,
        "wheel_sha256": hashlib.sha256(args.wheel.read_bytes()).hexdigest(),
        "script_sha256": hashlib.sha256(HERE.read_bytes()).hexdigest(),
    }
    samples = list(measure())
    medians = summarize(samples)
    args.out.mkdir(parents=True, exist_ok=False)
    for name, obj in (("samples", samples), ("medians", medians), ("metadata", meta)):
        (args.out / f"{name}.json").write_text(json.dumps(obj, indent=2) + "\n")
    print(json.dumps(medians, indent=2))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        worker(sys.argv[2])
    else:
        main()
