"""Explicitly compile and test a temporary CPython build, optionally timing both encoders."""

import csv
import hashlib
import json
import os
import platform
import random
import shutil
import struct
import subprocess
import sys
import sysconfig
import tempfile
from datetime import UTC, datetime
from itertools import permutations
from pathlib import Path
from statistics import median
from time import perf_counter_ns

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
SOURCE = ROOT / "src"
CPP = HERE.with_name("probe.cpp")
CASES = ("integer", "mixed", "float", "exact_int", "list", "iterator")
FLAGS = [
    "-std=c++23",
    "-O3",
    "-DNDEBUG",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-fno-fast-math",
    "-ffp-contract=off",
    "-fdenormal-fp-math=ieee",
]


def build(folder, normalized):
    # Hook only the disposable copy, after the excess-row check. Keep every
    # exception, uncommon container and invalid cell on the reference path.
    pkg = folder / "agentbuf"
    shutil.copytree(SOURCE / "agentbuf", pkg, ignore=shutil.ignore_patterns("__pycache__"))
    path = pkg / "codec.py"
    text = path.read_text()
    marker, argument = (
        ("        if len(values) != width:", "values")
        if normalized
        else ("        values = row if", "row")
    )
    for before, insertion in (
        (
            "    pack = layout.row.pack",
            '    from ._probe import pack_record\n    codes = layout.row.format[1:].encode("ascii")\n',
        ),
        (
            marker,
            f"""        record = pack_record(codes, {argument})
        if record is not None:
            yield record
            continue
""",
        ),
    ):
        if text.count(before) != 1:
            raise RuntimeError("check the probe insertion point")
        text = text.replace(before, insertion + before)
    path.write_text(text)
    linker = (
        ["-bundle", "-undefined", "dynamic_lookup"]
        if sys.platform == "darwin"
        else ["-shared", "-fPIC"]
    )
    ext = pkg / ("_probe" + sysconfig.get_config_var("EXT_SUFFIX"))
    subprocess.run(
        ["clang++", *FLAGS, *linker, "-I" + sysconfig.get_path("include"), CPP, "-o", ext],
        check=True,
    )


def check():
    from agentbuf._probe import pack_record

    rng = random.Random(0xC23)
    for _ in range(50_000):
        raw = rng.randbytes(8)
        bits = int.from_bytes(raw, "little")
        expected = None if ((bits >> 52) & 2047) == 2047 else raw
        if pack_record(b"d", struct.unpack("<d", raw)) != expected:
            raise ValueError("binary64 mismatch")
    for power in range(1025):
        for value in (1 << power, (1 << power) + 1, 1 - (1 << power)):
            try:
                converted = float(value)
            except OverflowError:
                expected = None
            else:
                expected = struct.pack("<d", converted) if int(converted) == value else None
            if pack_record(b"d", [value]) != expected:
                raise ValueError("inexact conversion")
    for code, width in zip(b"bhiq", (1, 2, 4, 8)):
        bound = 1 << (8 * width - 1)
        for value in (-bound - 1, -bound, -1, 0, bound - 1, bound, True, None):
            expected = (
                value.to_bytes(width, "little", signed=True)
                if type(value) is int and -bound <= value < bound
                else None
            )
            if pack_record(bytes([code]), (value,)) != expected:
                raise ValueError("integer mismatch")
    print("Direct native checks passed")


def trial(case):
    from agentbuf import pack_rows

    schema = (
        ("utc", "q", "unix_s"),
        ("count", "i", "items"),
        ("elapsed", "i", "ms"),
        ("ok", "b", "bool"),
    )
    if case != "integer":
        schema += (("score", "d", "ratio"),)
    scores = (
        (-0.0, 5e-324, 0.5, 2**100)
        if case == "mixed"
        else (2**100 if case == "exact_int" else 5e-324,) * 4
    )

    def rows():
        for i in range(200_000):
            row = (1700000000 + i, i % 1000, i % 500, i % 2)
            if case != "integer":
                row += (scores[i % 4],)
            yield list(row) if case == "list" else iter(row) if case == "iterator" else row

    start = perf_counter_ns()
    data, ref = pack_rows(schema, rows())
    elapsed = perf_counter_ns() - start
    if ref.rows != 200_000 or hashlib.sha256(data).hexdigest() != ref.sha256:
        raise ValueError("incorrect table")
    print(elapsed, ref.sha256)


def run(folder, *args, **kwargs):
    return subprocess.run(
        [sys.executable, "-BS", *args],
        cwd=ROOT,
        env=dict(os.environ, PYTHONPATH=str(folder)),
        check=True,
        **kwargs,
    )


def measure(variants, out, cpu):
    out.mkdir(parents=True)
    inputs = [HERE, CPP, *sorted((SOURCE / "agentbuf").glob("*.py"))]
    meta = {
        "started_utc": datetime.now(UTC).isoformat(),
        "cpu": cpu,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "compiler": subprocess.check_output(["clang++", "--version"], text=True).splitlines()[0],
        "flags": FLAGS,
        "sources": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs},
    }
    samples = out / "samples.csv"
    with samples.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(("case", "round", "encoder", "pack_ns", "sha256"))
        for case in CASES:
            results = {name: [] for name in variants}
            digests = set()
            for i, order in enumerate(list(permutations(variants)) * 2, 1):
                for label in order:
                    result = run(
                        variants[label], HERE, "--worker", case, capture_output=True, text=True
                    )
                    ns, digest = result.stdout.split()
                    results[label].append(int(ns))
                    digests.add(digest)
                    writer.writerow((case, i, label, ns, digest))
            if len(digests) != 1:
                raise ValueError("payloads differ")
            print(case, {k: round(median(v) / 1e6, 3) for k, v in results.items()}, flush=True)
    meta["samples"] = hashlib.sha256(samples.read_bytes()).hexdigest()
    (out / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        trial(sys.argv[2])
    elif sys.argv[1:] == ["--check"]:
        check()
    elif len(sys.argv) in (1, 3):
        with tempfile.TemporaryDirectory() as work:
            variants = {"python": SOURCE}
            for name in ("raw", "normalized"):
                folder = Path(work) / name
                build(folder, name == "normalized")
                run(folder, HERE, "--check")
                run(folder, "-m", "unittest", "discover", "-s", "tests")
                variants[name] = folder
            if len(sys.argv) == 3:
                measure(variants, Path(sys.argv[1]), sys.argv[2])
    else:
        sys.exit("evaluate.py [NEW_OUTPUT_DIRECTORY CPU_MODEL]")
