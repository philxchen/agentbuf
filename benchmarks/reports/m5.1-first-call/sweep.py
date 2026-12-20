"""First pack by size, independent interpreter per cell; or cumulative cost of many 100-row packs."""

import csv
import hashlib
import json
import struct
import sys
import tempfile
from itertools import permutations
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from diagnose import build, m, release

SIZES = (100, 500, 1000, 2000, 4000, 8000, 16000)
NAMES = ("python", "m5", "lean")
REPS = (1, 5, 10, 20, 40, 80, 160)


def independent(n):
    cols = b'[["utc","q","unix_s"],["count","i","items"],["elapsed","i","ms"],["ok","b","bool"]]'
    dig = hashlib.sha256(b"ISRROW01" + len(cols).to_bytes(4, "little") + cols)
    for i in range(n):
        dig.update(struct.pack("<qiib", 1700000000 + i, i % 1000, i % 500, i % 2))
    return dig.hexdigest()


def cell(n, expected, encoder):
    from agentbuf import dump_ref, pack_rows

    if "agentbuf._probe" in sys.modules:
        raise RuntimeError("unexpected preloading")
    cumulative = {}
    elapsed = 0
    for j in range(1, (REPS[-1] if n == 100 else 1) + 1):
        rows = ((1700000000 + i, i % 1000, i % 500, i % 2) for i in range(n))
        start = perf_counter_ns()
        data, ref = pack_rows(release.SCHEMA, rows)
        wire = dump_ref(ref)
        elapsed += perf_counter_ns() - start
        if j in REPS:
            cumulative[str(j)] = elapsed
        if (ref.rows, len(data), ref.sha256) != (n, 95 + n * 17, expected) or not wire:
            raise ValueError("wrong producer")
    if ("agentbuf._probe" in sys.modules) != (encoder != "python"):
        raise RuntimeError("wrong packer")
    print(json.dumps(cumulative))


def run(out):
    dg = {n: independent(n) for n in SIZES}
    assert dg[100] == release.CASES["small"][2]
    with tempfile.TemporaryDirectory() as tmp, out.open("x", newline="") as f:
        paths = build(Path(tmp))
        writer = csv.writer(f)
        writer.writerow(("round", "rows", "encoder", "batches", "total_ns", "sha256"))
        for i, order in enumerate(list(permutations(NAMES)) * 2):
            for n in SIZES[i % len(SIZES) :] + SIZES[: i % len(SIZES)]:
                for enc in order:
                    r = m.run(
                        paths[enc],
                        __file__,
                        "--worker",
                        str(n),
                        dg[n],
                        enc,
                        capture_output=True,
                        text=True,
                    )
                    for batches, t in json.loads(r.stdout).items():
                        writer.writerow([i + 1, n, enc, batches, t, dg[n]])
            f.flush()
            print("completed", i + 1, flush=True)


def audit(out):
    with out.open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == (len(SIZES) + len(REPS) - 1) * 12 * len(NAMES)
    d = {n: independent(n) for n in SIZES}
    assert all(d[int(r["rows"])] == r["sha256"] and int(r["total_ns"]) > 0 for r in rows)
    for n, count in [(n, 1) for n in SIZES] + [(100, b) for b in REPS[1:]]:
        sample = [r for r in rows if int(r["rows"]) == n and int(r["batches"]) == count]
        stats = {}
        for name in NAMES:
            v = [r for r in sample if r["encoder"] == name]
            assert [int(r["round"]) for r in v] == list(range(1, 13))
            stats[name] = [int(r["total_ns"]) for r in v]
        print(
            n,
            count,
            {k: round(median(v) / 1000, 2) for k, v in stats.items()},
            "faster than python",
            {
                k: sum(a < b for a, b in zip(v, stats["python"]))
                for k, v in stats.items()
                if k != "python"
            },
        )


if __name__ == "__main__":
    if sys.argv[1] == "--worker":
        cell(int(sys.argv[2]), sys.argv[3], sys.argv[4])
    else:
        if sys.argv[1] != "--audit":
            run(Path(sys.argv[1]))
        audit(Path(sys.argv[-1]))
