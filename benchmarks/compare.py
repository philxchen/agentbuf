"""Audit an AGBUF001 binary benchmark run and optionally compare two runs using only the stdlib."""

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
from statistics import median

from binary import CASES, FORMATS, worker_digest

ARCHIVE = (
    Path(__file__).resolve().parent / "reports" / "agbuf001-cross-format" / "binary-pure" / "first"
)
KEYS = ["case", "rows", "format"]
SIZES = ["payload_B", "ref_B", "combined_B"]
TIMES = ["pack_ms", "verify_ms", "sum_ms", "expand_ms", "read_sum_ms", "pack_read_sum_ms"]
METRICS = SIZES + TIMES + ["setup_rss_B", "peak_rss_B", "elapsed_sum"]


def check(ok, message):
    if not ok:
        raise ValueError(message)


def load_rows(path, raw):
    with path.open(newline="") as stream:
        reader = csv.DictReader(stream)
        check(reader.fieldnames == (["run"] if raw else []) + KEYS + METRICS, f"{path}: columns")
        for row in reader:
            check(None not in row and None not in row.values(), f"{path}: malformed row")
            key = (row["case"], int(row["rows"]), row["format"])
            values = {k: float(row[k]) if k in TIMES else int(row[k]) for k in METRICS}
            check(
                all(math.isfinite(x) and x > 0 for x in values.values()), f"{key}: invalid metric"
            )
            yield key, int(row["run"]) if raw else None, values


def audit(directory):
    meta = json.loads((directory / "metadata.json").read_text())
    for name in ("samples.csv", "medians.csv"):
        digest = hashlib.sha256((directory / name).read_bytes()).hexdigest()
        check(digest == meta["files"][name], f"{directory / name}: SHA-256 mismatch")
    check(meta["worker_sha256"] == worker_digest(), "benchmark method changed")
    check(type(meta["repeats"]) is int and meta["repeats"] == 5, "audit requires five rounds")
    groups = {(case, n, fmt): {} for case, n in CASES for fmt in FORMATS}
    for key, run, v in load_rows(directory / "samples.csv", True):
        check(key in groups and run in range(1, 6), f"{key}: unexpected sample {run}")
        check(run not in groups[key], f"{key}: duplicate sample {run}")
        case, n, _ = key
        cycles, rest = divmod(n, 500)
        expected = cycles * 124750 + rest * (rest - 1) // 2
        if case == "large":
            expected = n * 2**29 + n * (n - 1) // 2
        check(v["elapsed_sum"] == expected, f"{key}: elapsed sum")
        check(v["payload_B"] + v["ref_B"] == v["combined_B"], f"{key}: byte counts")
        check(v["peak_rss_B"] >= v["setup_rss_B"], f"{key}: RSS")
        read = v["verify_ms"] + v["sum_ms"]
        check(math.isclose(read, v["read_sum_ms"], abs_tol=1e-9), f"{key}: read time")
        check(
            math.isclose(read + v["pack_ms"], v["pack_read_sum_ms"], abs_tol=1e-9),
            f"{key}: total time",
        )
        groups[key][run] = v
    results = {}
    for key, _, v in load_rows(directory / "medians.csv", False):
        check(key in groups and key not in results, f"{key}: unexpected or duplicate median")
        samples = groups[key].values()
        check(len(samples) == 5, f"{key}: incomplete samples")
        for metric in METRICS:
            values = [s[metric] for s in samples]
            if metric in SIZES:
                check(len(set(values)) == 1, f"{key}: inconsistent {metric}")
            check(median(values) == v[metric], f"{key}: wrong median for {metric}")
        results[key] = v
    check(results.keys() == groups.keys(), "incomplete median matrix")
    return meta, results


def compare(directory, baseline=ARCHIVE):
    meta, base = audit(baseline)
    print(f"Verified {len(base)} groups, 150 samples, {meta['platform']}, {meta['python']}")
    if directory is None:
        return
    check(directory.resolve() != baseline.resolve(), "choose a separate candidate directory")
    other, candidate = audit(directory)
    for key in ("platform", "python", "packages"):
        check(meta[key] == other[key], f"{key} differs: {meta[key]} vs {other[key]}")
    for key, before in base.items():
        for field in SIZES:
            check(before[field] == candidate[key][field], f"{key}: {field} changed")
    print("Median changes in % (positive = higher). Check CPU and load separately.")
    print(
        "case       rows format         pack   verify      sum   expand read+sum    total peak RSS"
    )
    for key, before in base.items():
        case, n, fmt = key
        changes = [100 * (candidate[key][k] / before[k] - 1) for k in TIMES + ["peak_rss_B"]]
        print(f"{case:7} {n:7} {fmt:10}", "".join(f"{delta:+9.1f}" for delta in changes))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path, nargs="?")
    parser.add_argument("--baseline", type=Path, default=ARCHIVE)
    try:
        args = parser.parse_args()
        compare(args.candidate, args.baseline)
    except (ValueError, OSError, KeyError, TypeError, csv.Error) as exc:
        parser.error(str(exc))
