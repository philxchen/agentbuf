"""Revert one module at a time in disposable copies and time verified synthetic batches."""

import csv
import hashlib
import json
import os
import platform
import resource
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from time import perf_counter_ns

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
BASE = "2727deeede6ec265e1836acd33848415b8bf3f6c"
VARIANTS = ("base", "candidate", "buffer", "storage", "codec", "batch")
SCHEMA = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "ms"),
    ("ok", "b", "bool"),
)
# Independent <qiib and <qiibd struct encodings with the canonical header.
CASES = {
    "integer": (3400095, 237, "7ac29678c8fe18e8b49a0438c882619fec5937823b0f3068be85fee868afd5ff"),
    "mixed": (5000117, 259, "850c7155408f9019826b7172425cfa37617313e7c1d0989b010a03e03bb2e846"),
}


def worker(kind):
    from agentbuf import dump_ref, open_verified, pack_rows, publish, read_buffer

    mixed = kind == "mixed"
    schema = SCHEMA + (("score", "d", "ratio"),) if mixed else SCHEMA

    def rows():
        for i in range(200_000):
            row = (1700000000 + i, i % 1000, i % 500, i % 2)
            yield row + ((-0.0, 5e-324, 0.5, 2**100)[i % 4],) if mixed else row

    start = perf_counter_ns()
    data, ref = pack_rows(schema, rows())
    wire = dump_ref(ref)
    packed = perf_counter_ns()
    with read_buffer(data, wire, expected_schema=schema) as batch:
        verified = perf_counter_ns()
        total = sum(batch.column("elapsed"))
        summed = perf_counter_ns()
        expanded = batch.to_list()
        finished = perf_counter_ns()
    if (len(data), len(wire), ref.sha256) != CASES[kind] or total != 49_900_000:
        raise ValueError("incorrect payload or column")
    if len(expanded) != 200_000 or any(a != b for a, b in zip(expanded, rows(), strict=True)):
        raise ValueError("incorrect expansion")
    del expanded
    with tempfile.TemporaryDirectory() as root:
        before = perf_counter_ns()
        file_ref = publish(root, "timing.bin", schema, rows())
        published = perf_counter_ns()
        with open_verified(root, file_ref, expected_schema=schema) as mapped:
            if mapped.sha256 != ref.sha256 or sum(mapped.column("ok")) != 100_000:
                raise ValueError("incorrect publication")
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "payload_B": len(data),
        "ref_B": len(wire),
        "pack_ns": packed - start,
        "verify_ns": verified - packed,
        "sum_ns": summed - verified,
        "expand_ns": finished - summed,
        "publish_ns": published - before,
        "peak_B": peak if sys.platform == "darwin" else peak * 1024,
    }


def schedule():
    n = len(VARIANTS)
    for i in range(2 * n):
        order = VARIANTS[i % n :] + VARIANTS[: i % n]
        for variant in order if i < n else reversed(order):
            for kind in CASES:
                yield i + 1, variant, kind


def run(out, cpu):
    out.mkdir(parents=True)
    sources = sorted((ROOT / "src/agentbuf").glob("*.py"))
    meta = {
        "started_utc": datetime.now(UTC).isoformat(),
        "cpu": cpu,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "base": BASE,
        "driver": hashlib.sha256(HERE.read_bytes()).hexdigest(),
        "sources": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
    }
    with tempfile.TemporaryDirectory() as folder, (out / "samples.csv").open("w", newline="") as f:
        for variant in VARIANTS:
            target = Path(folder) / variant / "agentbuf"
            target.mkdir(parents=True)
            for path in sources:
                data = path.read_bytes()
                if variant in ("base", path.stem):
                    data = subprocess.check_output(
                        ["git", "show", f"{BASE}:{path.relative_to(ROOT)}"], cwd=ROOT
                    )
                (target / path.name).write_bytes(data)
        writer = None
        for i, variant, kind in schedule():
            result = subprocess.check_output(
                [sys.executable, "-BS", HERE, "--worker", kind],
                cwd=folder,
                env=dict(os.environ, PYTHONPATH=str(Path(folder) / variant)),
            )
            sample = dict(round=i, variant=variant, kind=kind, **json.loads(result))
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=list(sample), lineterminator="\n")
                writer.writeheader()
            writer.writerow(sample)
    meta["samples"] = hashlib.sha256((out / "samples.csv").read_bytes()).hexdigest()
    (out / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")


def summarize(out):
    meta = json.loads((out / "metadata.json").read_text())
    if meta["base"] != BASE or meta["driver"] != hashlib.sha256(HERE.read_bytes()).hexdigest():
        raise ValueError("wrong base or driver")
    if meta["samples"] != hashlib.sha256((out / "samples.csv").read_bytes()).hexdigest():
        raise ValueError("sample checksum mismatch")
    with (out / "samples.csv").open() as f:
        rows = list(csv.DictReader(f))
    for row, expected in zip(rows, schedule(), strict=True):
        if (int(row["round"]), row["variant"], row["kind"]) != expected:
            raise ValueError("incorrect sample order")
        if (int(row["payload_B"]), int(row["ref_B"])) != CASES[row["kind"]][:2]:
            raise ValueError("wrong workload")
        if any(
            int(row[k]) <= 0
            for k in ("pack_ns", "verify_ns", "sum_ns", "expand_ns", "publish_ns", "peak_B")
        ):
            raise ValueError("incorrect time or RSS")
    for kind in CASES:
        for variant in VARIANTS:
            group = [r for r in rows if (r["kind"], r["variant"]) == (kind, variant)]
            print(
                kind,
                variant,
                {
                    k.removesuffix("_ns") + "_ms": round(median(int(r[k]) for r in group) / 1e6, 3)
                    for k in group[0]
                    if k.endswith("_ns")
                },
            )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        print(json.dumps(worker(sys.argv[2])))
    elif len(sys.argv) == 3:
        run(Path(sys.argv[1]), sys.argv[2])
        summarize(Path(sys.argv[1]))
    else:
        summarize(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parent)
