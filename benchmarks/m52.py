"""M5.2 reproducible benchmark comparing baseline pure Python, M5.2 pure, auto, and resident."""

import argparse
import hashlib
import json
import os
import platform
import random
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE_REF = "ace3751"
MODES = ("baseline", "pure", "auto", "resident")
SWEEP_SIZES = (100, 1000, 2000, 4000, 8000, 12288, 16384, 32000, 50000)

SMALL_CALL_WORKER = """
import json, statistics, sys
from time import perf_counter_ns
import agentbuf

mode = sys.argv[1]
if mode == "resident":
    agentbuf.preload(required=True)

SCHEMA = (("utc", "q", "unix_s"), ("count", "i", "items"), ("elapsed", "i", "ms"), ("ok", "b", "bool"))
EXPECTED_BYTES = 1795 if mode == "baseline" else 1740
EXPECTED_REF_BYTES = 231 if mode == "baseline" else 205


def once():
    rows = ((1700000000 + j, j % 1000, j % 500, j % 2) for j in range(100))
    t0 = perf_counter_ns()
    data, ref = agentbuf.pack_rows(SCHEMA, rows)
    wire = agentbuf.dump_ref(ref)
    t1 = perf_counter_ns()
    assert ref.rows == 100 and len(data) == EXPECTED_BYTES and len(wire) == EXPECTED_REF_BYTES
    return t1 - t0, data, wire


t1, d1, w1 = once()
t2, d2, w2 = once()
assert d1 == d2 and w1 == w2
with agentbuf.read_buffer(d1, w1, expected_schema=SCHEMA) as batch:
    assert sum(batch.column("elapsed")) == 4950

def many():
    s = perf_counter_ns()
    for _ in range(30):
        rows = ((1700000000 + j, j % 1000, j % 500, j % 2) for j in range(100))
        data, ref = agentbuf.pack_rows(SCHEMA, rows)
        wire = agentbuf.dump_ref(ref)
        assert ref.rows == 100 and len(data) == EXPECTED_BYTES and len(wire) == EXPECTED_REF_BYTES
    return (perf_counter_ns() - s) / 30

steady = statistics.median(many() for _ in range(3))
assert ("agentbuf_native._native" in sys.modules) == (mode == "resident")
print(json.dumps({"first_ns": t1, "second_ns": t2, "steady_ns": steady}))
"""

SWEEP_WORKER = """
import json, sys
from time import perf_counter_ns
import agentbuf
from agentbuf import codec

mode, n = sys.argv[1], int(sys.argv[2])
if mode == "resident":
    agentbuf.preload(required=True)

SCHEMA = (("utc", "q", "unix_s"), ("count", "i", "items"), ("elapsed", "i", "ms"), ("ok", "b", "bool"))
rows = ((1700000000 + j, j % 1000, j % 500, j % 2) for j in range(n))
t0 = perf_counter_ns()
data, ref = agentbuf.pack_rows(SCHEMA, rows)
wire = agentbuf.dump_ref(ref)
t1 = perf_counter_ns()
expected_header = 95 if mode == "baseline" else 40
assert ref.rows == n and len(data) == expected_header + n * 17 and len(wire) >= 200
expected_native = mode == "resident" or (mode == "auto" and n > codec.NATIVE_THRESHOLD)
assert ("agentbuf_native._native" in sys.modules) == expected_native
print(t1 - t0)
"""

WORKLOAD_WORKER = """
import json, os, resource, sys, tempfile
from time import perf_counter_ns
sys.path.insert(0, sys.argv[1])
import agentbuf
import binary
import release

mode, case = sys.argv[2], sys.argv[3]
if mode == "resident":
    agentbuf.preload(required=True)

if case in ("limit", "publish"):
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        if case == "limit":
            cases = release.LEGACY_CASES if mode == "baseline" else release.CASES
            n, expected_sum, expected_sha = cases["limit"]
            rows = ((1700000000 + i, i % 1000, i % 500, i % 2) for i in range(n))
            t0 = perf_counter_ns()
            data, ref = agentbuf.pack_rows(release.SCHEMA, rows)
            wire = agentbuf.dump_ref(ref)
            t1 = perf_counter_ns()
            assert ref.rows == n and ref.sha256 == expected_sha and len(wire) >= 200
            with agentbuf.read_buffer(data, wire, expected_schema=release.SCHEMA) as batch:
                t2 = perf_counter_ns()
                total = sum(batch.column("elapsed"))
            assert total == expected_sum
            pack_ns, verify_ns = t1 - t0, t2 - t1
        else:
            cases = release.LEGACY_CASES if mode == "baseline" else release.CASES
            n, expected_sum, expected_sha = cases["file"]
            rows = ((1700000000 + i, i % 1000, i % 500, i % 2) for i in range(n))
            t0 = perf_counter_ns()
            ref = agentbuf.publish(".", "timing.bin", release.SCHEMA, rows)
            wire = agentbuf.dump_ref(ref)
            t1 = perf_counter_ns()
            assert ref.rows == n and ref.sha256 == expected_sha
            with agentbuf.open_verified(".", wire, expected_schema=release.SCHEMA) as batch:
                t2 = perf_counter_ns()
                assert sum(batch.column("elapsed")) == expected_sum
            pack_ns, verify_ns = t1 - t0, t2 - t1
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        rss_b = rss if sys.platform == "darwin" else rss * 1024
        print(json.dumps({"pack_ns": pack_ns, "verify_ns": verify_ns, "peak_rss_B": rss_b}))
else:
    kind, count_str = case.split(":")
    rec = binary.trial("agentbuf", kind, int(count_str))
    print(json.dumps(rec))
"""

HANDOFF_PRODUCER = """
import sys
import agentbuf
mode, root, path = sys.argv[1], sys.argv[2], sys.argv[3]
if mode == "resident":
    agentbuf.preload(required=True)
schema = (("utc", "q", "unix_s"), ("count", "i", "items"), ("elapsed", "i", "ms"), ("ok", "b", "bool"))
rows = ((1700000000 + i, i % 1000, i % 500, i % 2) for i in range(1_000_000))
ref = agentbuf.publish(root, path, schema, rows)
sys.stdout.buffer.write(agentbuf.dump_ref(ref))
"""

HANDOFF_CONSUMER = """
import json, sys
import agentbuf
mode, root = sys.argv[1], sys.argv[2]
if mode == "resident":
    agentbuf.preload(required=True)
schema = (("utc", "q", "unix_s"), ("count", "i", "items"), ("elapsed", "i", "ms"), ("ok", "b", "bool"))
wire = sys.stdin.buffer.read()
with agentbuf.open_verified(root, wire, expected_schema=schema) as batch:
    elapsed = sum(batch.column("elapsed"))
    flags = sum(batch.column("ok"))
    assert len(batch) == 1_000_000 and elapsed == 249_500_000 and flags == 500_000
print(json.dumps({"rows": len(batch), "elapsed_sum": elapsed, "ok_sum": flags, "wire_B": len(wire)}))
"""


def _run(cmd, *, cwd=ROOT):
    return subprocess.check_output(cmd, cwd=cwd, text=True)


def _setup_environments(tmp: Path, baseline_ref: str) -> dict[str, str]:
    base_src = tmp / "baseline_src"
    base_src.mkdir()
    archive = subprocess.Popen(
        ["git", "archive", baseline_ref],
        cwd=ROOT,
        stdout=subprocess.PIPE,
    )
    subprocess.check_call(["tar", "-x", "-C", str(base_src)], stdin=archive.stdout)
    assert archive.wait() == 0

    wheels = tmp / "wheels"
    base_wheels = tmp / "base_wheels"
    wheels.mkdir()
    base_wheels.mkdir()
    env = {**os.environ, "UV_CACHE_DIR": str(ROOT / ".uv-cache")}
    subprocess.check_call(
        [
            "uv",
            "build",
            "--no-build-isolation",
            "--offline",
            "--wheel",
            "--out-dir",
            str(wheels),
            ".",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
    )
    subprocess.check_call(
        [
            "uv",
            "build",
            "--no-build-isolation",
            "--offline",
            "--wheel",
            "--out-dir",
            str(wheels),
            "native",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
    )
    subprocess.check_call(
        [
            "uv",
            "build",
            "--no-build-isolation",
            "--offline",
            "--wheel",
            "--out-dir",
            str(base_wheels),
            str(base_src),
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
    )

    py_exe = sys.executable
    pure_whl = min(wheels.glob("agentbuf-0.*.whl"))
    native_whl = min(wheels.glob("agentbuf_native-*.whl"))
    base_whl = min(base_wheels.glob("agentbuf-0.*.whl"))

    venvs: dict[str, str] = {}
    specs = {
        "baseline": [str(base_whl)],
        "pure": [str(pure_whl)],
        "auto": [str(pure_whl), str(native_whl)],
    }
    for name, whls in specs.items():
        vdir = tmp / f"venv_{name}"
        subprocess.check_call(
            ["uv", "venv", "--no-project", "--python", py_exe, str(vdir)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
        )
        vpy = str(vdir / "bin" / "python")
        subprocess.check_call(
            ["uv", "pip", "install", "--python", vpy, "--offline", "--no-deps", *whls],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
        )
        venvs[name] = vpy
    venvs["resident"] = venvs["auto"]
    venvs["_pure_whl"] = str(pure_whl)
    venvs["_native_whl"] = str(native_whl)
    venvs["_base_whl"] = str(base_whl)
    return venvs


def _rotated_modes(rng: random.Random) -> list[str]:
    items = list(MODES)
    rng.shuffle(items)
    return items


def measure_small_call(venvs: dict[str, str], rounds: int, seed: int) -> dict:
    rng = random.Random(seed)
    samples = {m: [] for m in MODES}
    for _ in range(rounds):
        for m in _rotated_modes(rng):
            out = _run([venvs[m], "-B", "-c", SMALL_CALL_WORKER, m])
            samples[m].append(json.loads(out))
    summary = {}
    for metric in ("first_ns", "second_ns", "steady_ns"):
        summary[metric] = {m: statistics.median(s[metric] for s in samples[m]) for m in MODES}
    return {"rounds": rounds, "summary_ns": summary, "samples": samples}


def measure_sweep(venvs: dict[str, str], rounds: int, seed: int) -> dict:
    rng = random.Random(seed + 1)
    by_size: dict[int, dict[str, list[int]]] = {n: {m: [] for m in MODES} for n in SWEEP_SIZES}
    for _ in range(rounds):
        sizes = list(SWEEP_SIZES)
        rng.shuffle(sizes)
        for n in sizes:
            for m in _rotated_modes(rng):
                out = _run([venvs[m], "-B", "-c", SWEEP_WORKER, m, str(n)])
                by_size[n][m].append(int(out.strip()))
    medians = {str(n): {m: statistics.median(by_size[n][m]) for m in MODES} for n in SWEEP_SIZES}
    return {"rounds": rounds, "medians_ns": medians}


def measure_workloads(venvs: dict[str, str], rounds: int, seed: int) -> dict:
    rng = random.Random(seed + 2)
    cases = (
        "limit",
        "publish",
        "small:100",
        "small:10000",
        "small:100000",
        "mixed:100000",
        "large:100000",
    )
    raw: dict[str, dict[str, list[dict]]] = {c: {m: [] for m in MODES} for c in cases}
    bench_dir = str(ROOT / "benchmarks")
    for _ in range(rounds):
        for c in cases:
            for m in _rotated_modes(rng):
                out = _run([venvs[m], "-B", "-c", WORKLOAD_WORKER, bench_dir, m, c])
                raw[c][m].append(json.loads(out))
    medians = {}
    for c in cases:
        medians[c] = {}
        for m in MODES:
            recs = raw[c][m]
            if "pack_ns" in recs[0]:
                medians[c][m] = {
                    "pack_ms": statistics.median(r["pack_ns"] for r in recs) / 1e6,
                    "verify_ms": statistics.median(r["verify_ns"] for r in recs) / 1e6,
                    "peak_rss_B": statistics.median(r["peak_rss_B"] for r in recs),
                }
            else:
                medians[c][m] = {
                    "pack_ms": statistics.median(r["pack_ms"] for r in recs),
                    "verify_ms": statistics.median(r["verify_ms"] for r in recs),
                    "peak_rss_B": statistics.median(r["peak_rss_B"] for r in recs),
                }
    return {"rounds": rounds, "medians": medians}


def measure_handoff(venvs: dict[str, str], rounds: int, seed: int) -> dict:
    from time import perf_counter_ns

    rng = random.Random(seed + 3)
    samples = {m: [] for m in MODES}
    for _ in range(rounds):
        for m in _rotated_modes(rng):
            with tempfile.TemporaryDirectory() as root:
                t0 = perf_counter_ns()
                wire = subprocess.check_output(
                    [venvs[m], "-B", "-c", HANDOFF_PRODUCER, m, root, "handoff.bin"]
                )
                out = subprocess.check_output(
                    [venvs[m], "-B", "-c", HANDOFF_CONSUMER, m, root],
                    input=wire,
                )
                t1 = perf_counter_ns()
                rec = json.loads(out.decode("utf-8"))
                rec["total_ms"] = (t1 - t0) / 1e6
                samples[m].append(rec)
    return {
        "rounds": rounds,
        "medians_ms": {m: statistics.median(s["total_ms"] for s in samples[m]) for m in MODES},
        "wire_B": samples["pure"][0]["wire_B"],
        "payload_B": 17_000_040,
    }


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref", default=BASELINE_REF)
    parser.add_argument("--small-rounds", type=int, default=20)
    parser.add_argument("--sweep-rounds", type=int, default=10)
    parser.add_argument("--workload-rounds", type=int, default=7)
    parser.add_argument("--handoff-rounds", type=int, default=7)
    parser.add_argument("--seed", type=int, default=52)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        venvs = _setup_environments(tmp, args.baseline_ref)
        wheel_hashes = {
            "baseline_pure_wheel_sha256": _sha256_file(Path(venvs["_base_whl"])),
            "m52_pure_wheel_sha256": _sha256_file(Path(venvs["_pure_whl"])),
            "m52_native_wheel_sha256": _sha256_file(Path(venvs["_native_whl"])),
        }
        small = measure_small_call(venvs, args.small_rounds, args.seed)
        sweep = measure_sweep(venvs, args.sweep_rounds, args.seed)
        workloads = measure_workloads(venvs, args.workload_rounds, args.seed)
        handoff = measure_handoff(venvs, args.handoff_rounds, args.seed)

    result = {
        "python": platform.python_version(),
        "system": platform.system(),
        "machine": platform.machine(),
        "platform": platform.platform(),
        "baseline_ref": args.baseline_ref,
        "wheel_hashes": wheel_hashes,
        "small_call": small,
        "sweep": sweep,
        "workloads": workloads,
        "handoff": handoff,
    }
    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "results.json").write_text(json.dumps(result, indent=2) + "\n")

    print("=== 100-row small call (us) ===")
    for k in ("first_ns", "second_ns", "steady_ns"):
        row = small["summary_ns"][k]
        b = row["baseline"] / 1e3
        p = row["pure"] / 1e3
        a = row["auto"] / 1e3
        r = row["resident"] / 1e3
        pct = (p - b) / b * 100.0
        print(
            f"{k:10s}: baseline={b:7.2f}  pure={p:7.2f} ({pct:+.1f}%)  "
            f"auto={a:7.2f}  resident={r:7.2f}"
        )
    print("\n=== Size sweep (us) ===")
    for n in SWEEP_SIZES:
        row = sweep["medians_ns"][str(n)]
        print(
            f"n={n:6d}: baseline={row['baseline'] / 1e3:8.1f}  pure={row['pure'] / 1e3:8.1f}  "
            f"auto={row['auto'] / 1e3:8.1f}  resident={row['resident'] / 1e3:8.1f}"
        )
    print("\n=== Workloads (pack_ms) ===")
    for c, row in workloads["medians"].items():
        print(
            f"{c:14s}: baseline={row['baseline']['pack_ms']:7.3f}  "
            f"pure={row['pure']['pack_ms']:7.3f}  "
            f"auto={row['auto']['pack_ms']:7.3f}  "
            f"resident={row['resident']['pack_ms']:7.3f}"
        )
    print("\n=== 1M Two-process handoff (total_ms) ===")
    print(
        " ".join(f"{m}={handoff['medians_ms'][m]:.2f}ms" for m in MODES),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
