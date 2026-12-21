# /// script
# requires-python = ">=3.11"
# dependencies = ["msgpack==1.2.4", "pyarrow==26.0.1", "numpy==2.5.5"]
# ///
"""Measure two fresh Python processes exchanging a file reference through a pipe."""

import argparse
import hashlib
import json
import platform
import random
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from binary import require, save
from handoff_worker import NAME, produce, receive, total

HERE = Path(__file__).resolve().parent
FORMATS = ("agentbuf", "json_objects", "json_rows", "msgpack", "arrow")
SIZES = (100, 10000, 100000, 1000000)
CASES = [(fmt, n) for n in SIZES for fmt in FORMATS]
ROUNDS = 5
SEED = 42


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sources():
    root = HERE.parent
    files = [HERE / name for name in ("binary.py", "handoff_worker.py", "handoff.py")]
    files.extend(sorted((root / "src/agentbuf").glob("*.py")))
    return {str(p.relative_to(root)): digest(p) for p in files}


def check_adapters():
    from agentbuf import AgentBufError

    for fmt in FORMATS:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / NAME
            target.parent.mkdir()
            wire = produce(root, fmt, 16)
            with receive(root, fmt, 16, wire) as obj:
                require((total(fmt, obj, 2), total(fmt, obj, 3)) == (120, 8))
            ref = json.loads(wire)
            changed = json.loads(wire)["schema"]
            changed[2][2] = "us"
            for key, value in (
                ("version", 2),
                ("rows", 15),
                ("sha256", "0" * 64),
                ("schema", changed),
            ):
                bad = json.dumps({**ref, key: value}, separators=(",", ":")).encode()
                try:
                    with receive(root, fmt, 16, bad):
                        pass
                except (AgentBufError, ValueError):
                    continue
                raise ValueError(f"{fmt} accepted bad {key}")


def trial(fmt, n):
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / NAME
        target.parent.mkdir()
        command = [sys.executable, "-B", HERE / "handoff_worker.py"]
        task = [directory, fmt, str(n)]
        start = perf_counter_ns()
        with subprocess.Popen(
            [*command, "producer", *task], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as sender:
            try:
                result = subprocess.run(
                    [*command, "consumer", *task],
                    stdin=sender.stdout,
                    stdout=subprocess.PIPE,
                    timeout=120,
                    check=False,
                )
                metrics = sender.communicate(timeout=10)[1]
            finally:
                if sender.poll() is None:
                    sender.kill()
        wall = (perf_counter_ns() - start) / 1e6
        if sender.returncode:
            raise RuntimeError(metrics.decode())
        result.check_returncode()
        tx, rx = json.loads(metrics), json.loads(result.stdout)
        require(tx.pop("sent_B") == rx["ref_B"])
        require(digest(target) == rx["sha256"])
        cycles, tail = divmod(n, 500)
        require(rx["elapsed_sum"] == cycles * 124750 + tail * (tail - 1) // 2)
        require(rx["ok_sum"] == n // 2)
        return {
            "format": fmt,
            "rows": n,
            "payload_B": target.stat().st_size,
            **tx,
            **rx,
            "wall_ms": wall,
        }


def summarize(samples):
    for fmt, n in CASES:
        group = [s for s in samples if (s["format"], s["rows"]) == (fmt, n)]
        require(len(group) == ROUNDS)
        record = {"format": fmt, "rows": n}
        for key in group[0]:
            if key not in ("round", "format", "rows", "sha256"):
                record[key] = median(s[key] for s in group)
        yield record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=HERE / "results/m3")
    parser.add_argument("--cpu", required=True, help="CPU model for the manifest")
    args = parser.parse_args()
    out = args.out.resolve()
    if out.exists() or any(out.is_relative_to(HERE / name) for name in ("baselines", "reports")):
        parser.error("choose a new output directory outside the archives")
    meta = {
        "started_utc": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "cpu": args.cpu,
        "python": platform.python_implementation() + " " + platform.python_version(),
        "packages": {p: version(p) for p in ("numpy", "msgpack", "pyarrow")},
        "revision": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=HERE, text=True
        ).strip(),
        "sources": sources(),
        "rounds": ROUNDS,
        "seed": SEED,
        "cache": "immediate read after publication, OS cache uncontrolled",
    }
    check_adapters()
    print("Passed 20 reference rejection checks", flush=True)
    samples = []
    rng = random.Random(SEED)
    for i in range(1, ROUNDS + 1):
        order = CASES.copy()
        rng.shuffle(order)
        for fmt, n in order:
            samples.append({"round": i, **trial(fmt, n)})
        print("Completed round", i, flush=True)
    require(meta["sources"] == sources())
    out.mkdir(parents=True)
    save(out / "samples.csv", samples)
    save(out / "medians.csv", list(summarize(samples)))
    meta["files"] = {p: digest(out / p) for p in ("samples.csv", "medians.csv")}
    meta["finished_utc"] = datetime.now(UTC).isoformat()
    (out / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")


if __name__ == "__main__":
    main()
