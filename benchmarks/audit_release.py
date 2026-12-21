"""Audit paired wheel residency benchmark runs and pool the ten trials."""

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from statistics import median

from release import HERE, summarize


def check_manifest(root):
    lines = (root / "SHA256SUMS").read_text().splitlines()
    recorded = {}
    for line in lines:
        digest, rel = line.split("  ", 1)
        if hashlib.sha256((root / rel).read_bytes()).hexdigest() != digest:
            raise ValueError(f"checksum mismatch: {rel}")
        recorded[rel] = digest
    required = {
        f"{folder}/{name}.json"
        for folder in ("first", "repeat")
        for name in ("medians", "metadata", "samples")
    }
    if not required.issubset(recorded):
        raise ValueError("missing wheel benchmark files in SHA256SUMS")


def check_samples(samples, page_size):
    summary = summarize(samples)
    expected = []
    for i in range(5):
        reads = ("cold", "warm") if i % 2 == 0 else ("warm", "cold")
        expected.extend(("small", "limit", "file", *reads))
    if [row["mode"] for row in samples] != expected:
        raise ValueError("incorrect trial order")
    for row in samples:
        if "resident" in row:
            pages = (row["payload_B"] + page_size - 1) // page_size
            if row["pages"] != pages or type(row["resident"]) is not int:
                raise ValueError("incorrect page count")
        if row["peak_B"] < row.get("before_expand_B", 0):
            raise ValueError("inconsistent peak RSS")
    return summary


def audit(first, repeat):
    samples = []
    baseline = None
    expected_script = hashlib.sha256(HERE.read_bytes()).hexdigest()
    for folder in (first, repeat):
        meta = json.loads((folder / "metadata.json").read_text())
        started = datetime.fromisoformat(meta.pop("started_utc"))
        rows = json.loads((folder / "samples.json").read_text())
        if meta["script_sha256"] != expected_script:
            raise ValueError("measurement script changed")
        if baseline is None:
            baseline, first_start = meta, started
        elif meta != baseline or started <= first_start:
            raise ValueError("incompatible runs or invalid timestamps")
        summary = check_samples(rows, meta["page_B"])
        if summary != json.loads((folder / "medians.json").read_text()):
            raise ValueError("incorrect medians")
        samples.extend(rows)

    pooled = {}
    for mode, fields in summary.items():
        group = [row for row in samples if row["mode"] == mode]
        pooled[mode] = {k: median(r[k] for r in group) for k in fields}
    return meta, pooled


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="directory containing first/ and repeat/")
    args = parser.parse_args()
    if (args.directory / "SHA256SUMS").is_file():
        check_manifest(args.directory)
    _, pooled = audit(args.directory / "first", args.directory / "repeat")
    print(json.dumps(pooled, indent=2))


if __name__ == "__main__":
    main()
