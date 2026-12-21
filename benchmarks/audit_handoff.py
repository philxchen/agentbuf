"""Audit an AGBUF001 handoff archive or reproduction using only the standard library."""

import argparse
import csv
import json
import math
import random
import re
import sys
from pathlib import Path
from statistics import median

from handoff import CASES, HERE, ROUNDS, SEED, digest, sources

ARCHIVE = HERE / "reports/agbuf001-cross-format/handoff-pure/first"
MANIFESTS = {
    HERE / "reports/agbuf001-cross-format/handoff-pure/first": (
        "12baa4abe1b7ad14440926e9efb630d5b6be34470dc470be1f47c8b5971bee05"
    ),
    HERE / "reports/agbuf001-cross-format/handoff-pure/repeat": (
        "a78ff296420b60bbf94684e43fe3df0c784e2a92c0243552aec639789f55dd2f"
    ),
    HERE / "reports/agbuf001-cross-format/handoff-native/first": (
        "5cf6b7a70567ccc8abc7177e49bc5d1eaf66f25db0ac36da07f285f1a115beb7"
    ),
    HERE / "reports/agbuf001-cross-format/handoff-native/repeat": (
        "10f270fc0fde1c9e7fd87f7821e944bfcf938abc55adb52235d07fe45b5020f9"
    ),
    HERE / "reports/agbuf001-linux-ci/cross-format/handoff-pure/first": (
        "f11e7c4cd4a180a08aa37ae3e373f66d67ad40ebbb6416d5d755e0e8eb1442a6"
    ),
    HERE / "reports/agbuf001-linux-ci/cross-format/handoff-pure/repeat": (
        "dde6e23ae661eb703f33cb1f94aac2de50b9209995bcc23374e9ea455d063237"
    ),
    HERE / "reports/agbuf001-linux-ci/cross-format/handoff-native/first": (
        "886ec18c4e2c2811e4c633c83234a01603cf403175048849e0d858299d5c01b9"
    ),
    HERE / "reports/agbuf001-linux-ci/cross-format/handoff-native/repeat": (
        "062ee6bf99680a301dabfcd594efebd409063b7585485ef32540cf2a1e6db6cf"
    ),
}
TIMES = ("publish_ms", "verify_ms", "single_ms", "pair_ms", "wall_ms")
COUNTS = ("payload_B", "ref_B", "producer_rss_B", "consumer_rss_B", "elapsed_sum", "ok_sum")
TOTALS = {100: 4950, 10000: 2495000, 100000: 24950000, 1000000: 249500000}
HEADER_BYTES = 40
TIMING_SHA = "4295b09729362d70e2dab684a763eed36447964f0219d5dcd6328204911f4f70"


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def read_csv(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def audit(folder):
    manifest = folder / "metadata.json"
    meta = json.loads(manifest.read_text())
    if folder.resolve() in MANIFESTS:
        check(digest(manifest) == MANIFESTS[folder.resolve()], "archived metadata SHA-256")
    else:
        check(meta["sources"] == sources(), "source fingerprint differs from the measured code")
    check((meta["rounds"], meta["seed"]) == (ROUNDS, SEED), "wrong schedule")
    for filename in ("samples.csv", "medians.csv"):
        check(digest(folder / filename) == meta["files"][filename], f"{filename} SHA-256")
    samples = read_csv(folder / "samples.csv")
    medians = read_csv(folder / "medians.csv")
    groups = {k: [] for k in CASES}
    schedule = []
    rng = random.Random(SEED)
    for i in range(1, ROUNDS + 1):
        order = CASES.copy()
        rng.shuffle(order)
        schedule.extend((i, fmt, n) for fmt, n in order)
    check(len(samples) == len(schedule) and len(medians) == len(groups), "incomplete matrix")
    for row, expected in zip(samples, schedule):
        n, fmt = int(row["rows"]), row["format"]
        check((int(row["round"]), fmt, n) == expected, "wrong trial order")
        check(all(int(row[k]) > 0 for k in COUNTS), "invalid count")
        check(
            all(math.isfinite(float(row[k])) and float(row[k]) > 0 for k in TIMES), "invalid time"
        )
        check(float(row["wall_ms"]) >= sum(float(row[k]) for k in TIMES[:-1]), "invalid wall time")
        check((int(row["elapsed_sum"]), int(row["ok_sum"])) == (TOTALS[n], n // 2), "wrong sums")
        check(re.fullmatch("[a-f0-9]{64}", row["sha256"]), "invalid digest")
        if fmt == "agentbuf":
            check(int(row["payload_B"]) == HEADER_BYTES + 17 * n, "wrong file size")
            if n == 1000000:
                check(row["sha256"] == TIMING_SHA, "wrong timing file")
        groups[fmt, n].append(row)
    for summary, key in zip(medians, CASES):
        group = groups[key]
        check((summary["format"], int(summary["rows"])) == key, "wrong case")
        for k in ("sha256", "payload_B", "ref_B"):
            check(len({r[k] for r in group}) == 1, f"inconsistent {k}")
        for k in TIMES + COUNTS:
            check(float(summary[k]) == median(float(r[k]) for r in group), f"wrong median {k}")
    return meta, groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", nargs="?", type=Path, default=ARCHIVE)
    parser.add_argument("--pooled", action="store_true", help="print the ten-trial medians as CSV")
    args = parser.parse_args()
    if args.pooled:
        first_dir = args.folder / "first" if (args.folder / "first").is_dir() else args.folder
        repeat_dir = (
            first_dir.with_name("repeat") if first_dir.name == "first" else args.folder / "repeat"
        )
        meta, groups = audit(first_dir)
        second, rerun = audit(repeat_dir)
        for field in ("revision", "sources", "platform", "cpu", "python", "packages"):
            check(meta[field] == second[field], f"cannot pool different {field}")
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(("format", "rows", *TIMES, *COUNTS))
        for case, rows in groups.items():
            both = rows + rerun[case]
            for key in ("sha256", "payload_B", "ref_B"):
                check(len({r[key] for r in both}) == 1, f"{case} changed {key}")
            writer.writerow((*case, *(median(float(r[k]) for r in both) for k in TIMES + COUNTS)))
        return
    meta, groups = audit(args.folder)
    if args.folder.resolve() != ARCHIVE.resolve():
        baseline, reference = audit(ARCHIVE)
        for k in ("cpu", "python", "packages", "platform"):
            if meta[k] != baseline[k]:
                print(f"Environment differs for {k}. Compare timings with care.")
        for case, group in groups.items():
            for key in ("sha256", "payload_B", "ref_B"):
                check(group[0][key] == reference[case][0][key], f"{case} changed {key}")
    print(f"Verified {len(groups) * ROUNDS} process pairs and {len(groups)} medians.")


if __name__ == "__main__":
    main()
