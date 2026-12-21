"""Audit the M3 archive or a reproduction, using only the standard library."""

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

ARCHIVE = HERE / "reports/m3"
# Both manifests bind the measured source at 618f4c9 and the two CSV files.
# A shallow CI checkout need not contain that historic Git object.
LEGACY_ARCHIVES = {
    ARCHIVE,
    ARCHIVE / "repeat",
    HERE / "reports/m5.2-cross-format/handoff-pure/first",
    HERE / "reports/m5.2-cross-format/handoff-pure/repeat",
    HERE / "reports/m5.2-cross-format/handoff-native/first",
    HERE / "reports/m5.2-cross-format/handoff-native/repeat",
}
MANIFESTS = {
    ARCHIVE: "1a94299297fa2d44a657d945ddf94a8c37d3553e321ee590aff25b4dc5505d80",
    ARCHIVE / "repeat": "859e675cbc25b93ff522af66588e375a28e6fc1f6684ae33af5147c3f8f2ab3d",
    HERE / "reports/m5.2-cross-format/handoff-pure/first": (
        "5ad57b1596ee596feacbbebc37501712bdd53030421c19a526c10037c4b86d88"
    ),
    HERE / "reports/m5.2-cross-format/handoff-pure/repeat": (
        "477a44e553eed4f701c8328f215210af80cfda02dffdc1f341bb2826400c2bba"
    ),
    HERE / "reports/m5.2-cross-format/handoff-native/first": (
        "ef0e04342d0f8e55ae2006fa0f43ee0cb2a7c4ccf31cda72672061242ff4a069"
    ),
    HERE / "reports/m5.2-cross-format/handoff-native/repeat": (
        "45ac5bb746af6ccdff01febe6e484985c0ee697e7fe9596147f3a697edd07b58"
    ),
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
}
TIMES = ("publish_ms", "verify_ms", "single_ms", "pair_ms", "wall_ms")
COUNTS = ("payload_B", "ref_B", "producer_rss_B", "consumer_rss_B", "elapsed_sum", "ok_sum")
TOTALS = {100: 4950, 10000: 2495000, 100000: 24950000, 1000000: 249500000}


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
        check(digest(manifest) == MANIFESTS[folder.resolve()], "M3 metadata SHA-256")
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
    legacy = (
        folder.resolve() in LEGACY_ARCHIVES
        or meta.get("revision") == "618f4c9869d6b85dc7932dd2366dc53e06d9854a"
    )
    header_bytes = 95 if legacy else 40
    timing_sha = (
        "de74b34fd548c4e67f7ece79c86ab419e882f08f46caae5496fef1da6c838783"
        if legacy
        else "4295b09729362d70e2dab684a763eed36447964f0219d5dcd6328204911f4f70"
    )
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
            check(int(row["payload_B"]) == header_bytes + 17 * n, "wrong file size")
            if n == 1000000:
                check(row["sha256"] == timing_sha, "wrong timing file")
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
    meta, groups = audit(args.folder)
    if args.pooled:
        second, rerun = audit(args.folder / "repeat")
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
    ref_dir = ARCHIVE
    if int(groups["agentbuf", 100][0]["payload_B"]) == 1740:
        agbuf_ref = HERE / "reports/agbuf001-cross-format/handoff-pure/first"
        if agbuf_ref.is_dir():
            ref_dir = agbuf_ref
    if args.folder.resolve() != ref_dir.resolve():
        baseline, reference = audit(ref_dir)
        for k in ("cpu", "python", "packages", "platform"):
            if meta[k] != baseline[k]:
                print(f"Environment differs for {k}. Compare timings with care.")
        for case, group in groups.items():
            for key in ("sha256", "payload_B", "ref_B"):
                check(group[0][key] == reference[case][0][key], f"{case} changed {key}")
    print(f"Verified {len(groups) * ROUNDS} process pairs and {len(groups)} medians.")


if __name__ == "__main__":
    main()
