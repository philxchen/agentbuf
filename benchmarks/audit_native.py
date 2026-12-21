"""Validate and summarize M5.1 samples without building or importing the probe."""

import argparse
import csv
import json
from datetime import datetime
from itertools import permutations
from pathlib import Path
from statistics import median

import audit_release
import native
import release
from reports.m5 import evaluate

ARCHIVE = Path(__file__).resolve().parent / "reports/m5.1"
ENCODERS = ("python", "raw", "normalized")
# Canonical JSON headers followed by independent <qiib or <qiibd struct encodings.
TINY = "6f0e78e8368d33a98ad8ba1df77ea196babc008d9c13f70e8c92d20ec4a68be3"
DIGESTS = {
    "integer": "7ac29678c8fe18e8b49a0438c882619fec5937823b0f3068be85fee868afd5ff",
    "mixed": "850c7155408f9019826b7172425cfa37617313e7c1d0989b010a03e03bb2e846",
    "float": TINY,
    "exact_int": "7c4ca4c2decb71dab23c67e44deac39b4d2de44360801ba7d0c21ddd3a72c26e",
    "list": TINY,
    "iterator": TINY,
}


def check_pack(rows):
    schedule = (
        (case, str(i), name)
        for case in DIGESTS
        for i, order in enumerate(list(permutations(ENCODERS)) * 2, 1)
        for name in order
    )
    for row, expected in zip(rows, schedule, strict=True):
        if (row["case"], row["round"], row["encoder"]) != expected:
            raise ValueError("invalid packing order")
        if row["sha256"] != DIGESTS[row["case"]] or int(row["pack_ns"]) <= 0:
            raise ValueError("invalid packing digest or time")


def check_handoff(rows):
    pair = ("python", "normalized")
    schedule = ((i, name) for i in range(1, 7) for name in (pair if i % 2 else pair[::-1]))
    for row, expected in zip(rows, schedule, strict=True):
        if type(row["round"]) is not int or (row["round"], row["encoder"]) != expected:
            raise ValueError("incorrect handoff order")
        metrics = ("total_ns", "publish_ns", "producer_peak_B", "ref_B", "payload_B")
        if any(type(row[k]) is not int or row[k] <= 0 for k in metrics):
            raise ValueError("invalid handoff metric")
        if row["total_ns"] <= row["publish_ns"]:
            raise ValueError("invalid time interval")
        for metric in ("small_pack_ns", "limit_pack_ns"):
            values = row[metric]
            if (
                not isinstance(values, list)
                or len(values) != 2
                or any(type(n) is not int or n <= 0 for n in values)
            ):
                raise ValueError("expected two batch times")
        if (row["ref_B"], row["payload_B"], row["sha256"]) != (
            264,
            17_000_095,
            release.LEGACY_CASES["file"][2],
        ):
            raise ValueError("unexpected handoff data")


def series(folder, kind, *, frozen=False):
    if frozen:
        # Compare the archived codec and handoff drivers to M5.1 even after src/ evolves.
        expected = json.loads((ARCHIVE / "handoff/first/metadata.json").read_text())["sources"]
        if kind == "pack":
            for p in (native.HERE, native.CONSUMER, release.HERE):
                expected.pop(p.name, None)
    else:
        expected = native.sources()
        if kind == "pack":
            for p in (native.HERE, native.CONSUMER, release.HERE):
                del expected[p.name]
    combined = []
    for label in ("first", "repeat"):
        root = folder / label
        meta = json.loads((root / "metadata.json").read_text())
        start = datetime.fromisoformat(meta.pop("started_utc"))
        if start.tzinfo is None or any(
            not meta[k] for k in ("cpu", "python", "platform", "compiler")
        ):
            raise ValueError("missing run information")
        samples = root / ("samples.csv" if kind == "pack" else "samples.json")
        if meta.pop("samples") != native.digest(samples):
            raise ValueError("sample checksum mismatch")
        if meta.pop("sources") != expected or meta["flags"] != evaluate.FLAGS:
            raise ValueError("different sources or compiler flags")
        if label == "first":
            environment, first = meta, start
        elif meta != environment or start <= first:
            raise ValueError("incompatible runs")
        if kind == "pack":
            with samples.open() as stream:
                rows = list(csv.DictReader(stream))
            check_pack(rows)
        else:
            rows = json.loads(samples.read_text())
            check_handoff(rows)
        combined.extend(rows)
    return environment, combined


def handoff_summary(rows):
    result = {}
    for label, get, scale in (
        ("small_first_ms", lambda r: r["small_pack_ns"][0], 1e6),
        ("small_second_ms", lambda r: r["small_pack_ns"][1], 1e6),
        ("limit_first_ms", lambda r: r["limit_pack_ns"][0], 1e6),
        ("limit_second_ms", lambda r: r["limit_pack_ns"][1], 1e6),
        ("publish_ms", lambda r: r["publish_ns"], 1e6),
        ("total_ms", lambda r: r["total_ns"], 1e6),
        ("producer_peak_MiB", lambda r: r["producer_peak_B"], 1 << 20),
    ):
        values = {
            name: [get(r) for r in rows if r["encoder"] == name]
            for name in ("python", "normalized")
        }
        result[label] = {name: median(v) / scale for name, v in values.items()}
        pairs = zip(values["python"], values["normalized"], strict=True)
        result[label]["normalized_lower_pairs"] = sum(b < a for a, b in pairs)
    return result


def audit(root):
    manifest = root / "SHA256SUMS"
    frozen = root.resolve() == ARCHIVE or manifest.exists() or (root / "mac-handoff").exists()
    if frozen:
        paths = sorted(p for p in root.glob("*/*/*") if p.suffix in (".json", ".csv"))
        sums = [f"{native.digest(p)}  {p.relative_to(root)}" for p in paths]
        if not manifest.is_file() or len(sums) != 18 or sums != manifest.read_text().splitlines():
            raise ValueError("M5.1 archive checksum mismatch")
    env, pack = series(root / "pack", "pack", frozen=frozen)
    handoff_env, handoff = series(root / "handoff", "handoff", frozen=frozen)
    wheel, times = audit_release.audit(root / "wheel/first", root / "wheel/repeat")
    if env != handoff_env or any(env[k] != wheel[k] for k in ("cpu", "platform", "python")):
        raise ValueError("cross-environment comparison")
    result = {
        "pack_ms": {
            case: {
                name: median(
                    int(r["pack_ns"]) for r in pack if r["case"] == case and r["encoder"] == name
                )
                / 1e6
                for name in ENCODERS
            }
            for case in DIGESTS
        },
        "handoff": handoff_summary(handoff),
        "wheel": times,
    }
    if frozen:
        mac, rows = series(root / "mac-handoff", "handoff", frozen=True)
        if not env["platform"].startswith("Linux-") or not mac["platform"].startswith("macOS-"):
            raise ValueError("wrong platform")
        if mac["python"] != env["python"] or wheel["wheel_sha256"] != (
            "a26ff25f65d46f9d440a64483a64b91ffa1415b99ad469aa4ef8cefb71055b8e"
        ):
            raise ValueError("wrong Python version or installed wheel")
        result["mac_handoff"] = handoff_summary(rows)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "root",
        nargs="?",
        type=Path,
        default=ARCHIVE,
        help="directory with pack, handoff and wheel runs (default: M5.1 archive)",
    )
    print(json.dumps(audit(parser.parse_args().root), indent=2))
