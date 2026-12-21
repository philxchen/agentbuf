"""Check the normalized M5 probe and optionally time batches and a file handoff."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter_ns

import release
from reports.m5 import evaluate

HERE = Path(__file__).resolve()
CONSUMER = evaluate.ROOT / "examples/consumer.py"
SUMMARY = b"1000000 rows, sum(elapsed)=249500000 ms, sum(ok)=500000\n"


def check(folder):
    evaluate.build(folder, normalized=True)
    evaluate.run(folder, evaluate.HERE, "--check")
    evaluate.run(folder, HERE.with_name("native_checks.py"))
    evaluate.run(folder, "-m", "unittest", "discover", "-s", "tests")
    for test in ("memory_limit", "storage_limit", "handoff"):
        evaluate.run(folder, f"tests/check_{test}.py")


def worker(mode, encoder):
    # The first timed pack includes any lazy import. Do not pre-load the probe.
    import agentbuf

    agentbuf.pack_rows(
        release.SCHEMA, ((1700000000 + i, i % 1000, i % 500, i % 2) for i in range(100))
    )
    if ("agentbuf._probe" in sys.modules) != (encoder == "normalized"):
        raise RuntimeError("wrong encoder loaded")
    release.worker(mode)
    if mode != "file":
        # Repeat after the first batch has been verified, queried and released.
        release.worker(mode)


def trial(source, encoder):
    # Relay the producer's actual stdout. Keep the consumer on the unmodified
    # Python package for both producers, with no native module on its path.
    with tempfile.TemporaryDirectory() as root:
        Path(root, "runs").mkdir()

        def invoke(package, *args, wire=b""):
            result = subprocess.run(
                [sys.executable, "-BS", *args],
                cwd=root,
                env=dict(os.environ, PYTHONPATH=str(package)),
                input=wire,
                capture_output=True,
                check=False,
                timeout=60,
            )
            if result.returncode:
                raise RuntimeError(result.stderr.decode())
            return result

        start = perf_counter_ns()
        producer = invoke(source, HERE, "--worker", "file", encoder)
        wire = producer.stdout
        consumer = invoke(evaluate.SOURCE, CONSUMER, "--root", ".", "--million", wire=wire)
        elapsed = perf_counter_ns() - start
        if consumer.stdout != SUMMARY or consumer.stderr:
            raise ValueError("incorrect consumer output")
        ref = json.loads(wire)
        if (ref["sha256"], ref["path"], len(wire)) != (release.CASES["file"][2], release.NAME, 264):
            raise ValueError("unexpected file reference")
        stats = json.loads(producer.stderr)
        if (
            stats["ref_B"] != len(wire)
            or stats["payload_B"] != Path(root, release.NAME).stat().st_size
        ):
            raise ValueError("inconsistent handoff sizes")
        sample = {
            "publish_ns": stats["pack_ns"],
            "total_ns": elapsed,
            "producer_peak_B": stats["peak_B"],
            "payload_B": stats["payload_B"],
            "ref_B": len(wire),
            "sha256": ref["sha256"],
        }
        for mode, ref_size in (("small", 231), ("limit", 237)):
            result = invoke(source, HERE, "--worker", mode, encoder)
            first, second = map(json.loads, result.stdout.splitlines())
            for row in (first, second):
                if row["mode"] != mode or row["ref_B"] != ref_size:
                    raise ValueError("incorrect in-memory workload")
            sample[mode + "_pack_ns"] = [first["pack_ns"], second["pack_ns"]]
        return sample


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources():
    paths = [HERE, CONSUMER, release.HERE, evaluate.HERE, evaluate.CPP]
    return {p.name: digest(p) for p in paths + sorted((evaluate.SOURCE / "agentbuf").glob("*.py"))}


def measure(folder, out, cpu):
    out.mkdir(parents=True)
    meta = {
        "started_utc": datetime.now(UTC).isoformat(),
        "cpu": cpu,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "compiler": subprocess.check_output(["clang++", "--version"], text=True).splitlines()[0],
        "flags": evaluate.FLAGS,
        "sources": sources(),
    }
    samples = []
    variants = {"python": evaluate.SOURCE, "normalized": folder}
    for i in range(1, 7):
        for name in variants if i % 2 else reversed(variants):
            samples.append({"round": i, "encoder": name, **trial(variants[name], name)})
    path = out / "samples.json"
    path.write_text(json.dumps(samples, indent=2) + "\n")
    meta["samples"] = digest(path)
    (out / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(f"Verified {len(samples)} handoffs and {4 * len(samples)} in-memory packs in {out}")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        worker(*sys.argv[2:])
        sys.exit()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="new directory for optional timings")
    parser.add_argument("--cpu", help="host processor and virtualization, if applicable")
    args = parser.parse_args()
    if (args.out is None) != (args.cpu is None) or (args.cpu is not None and not args.cpu.strip()):
        parser.error("supply both --out and --cpu for timings, or neither for checks")
    if args.out and args.out.exists():
        parser.error("--out must be a new directory")
    with tempfile.TemporaryDirectory() as work:
        normalized = Path(work)
        check(normalized)
        if args.out:
            measure(normalized, args.out, args.cpu)
