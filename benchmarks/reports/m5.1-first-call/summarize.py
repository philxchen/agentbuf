"""Audit the archive and combine uninstrumented first calls from both runs."""

import csv
import hashlib
import json
from pathlib import Path
from statistics import median

import diagnose as diag
import sweep

ARCHIVE = Path(__file__).resolve().parent


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def check_manifest():
    files = [
        path
        for pattern in ("*.py", "*.patch", "summary.txt", "*/*.json", "*/*.csv")
        for path in ARCHIVE.glob(pattern)
    ]
    actual = [f"{digest(path)}  {path.relative_to(ARCHIVE)}" for path in sorted(files, key=str)]
    if len(files) != 17 or actual != (ARCHIVE / "SHA256SUMS").read_text().splitlines():
        raise ValueError("first-call archive checksum mismatch")


def summarise(host):
    kind = "handoff" if host == "linux" else "mac-handoff"
    baseline = json.loads((ARCHIVE.parent / "m5.1" / kind / "first/metadata.json").read_text())
    expected = baseline["sources"]
    del expected["consumer.py"], expected["native.py"]
    environments = []
    groups = []
    for postfix in ("", "-final"):
        directory = ARCHIVE / (host + postfix)
        meta = json.loads((directory / "metadata.json").read_text())
        sources = meta.pop("sources")
        # The measured driver hashes are checked against both patches in test_first_call.py.
        del sources["diagnose.py"]
        if sources != expected or any(
            meta[k] != baseline[k] for k in ("platform", "python", "compiler", "flags")
        ):
            raise ValueError("different sources or build environment")
        environments.append(meta)
        with (directory / "raw.csv").open() as f:
            groups.append(list(csv.DictReader(f)))
        assert len(groups[-1]) == 232
        for key in diag.BASE + diag.TRACE:
            samples = [r for r in groups[-1] if r["name"] == key]
            assert [int(r["round"]) for r in samples] == list(
                range(1, 1 + (28 if key in diag.BASE else 12))
            )
            assert all(float(r[k]) > 0 for k in ("first", "second", "steady") for r in samples)
        if postfix:
            assert all(
                int(r["ref"]) > int(r["regex"]) > 0 for r in groups[-1] if r["name"] in diag.TRACE
            )
    if environments[0] != environments[1]:
        raise ValueError("different first-call environments")
    rows = groups[0] + groups[1]
    print(host, "primary timings, microseconds")
    for key in diag.BASE:
        items = [r for r in rows if r["name"] == key]
        stats = {
            k: round(median(float(r[k]) for r in items) / 1000, 3)
            for k in ("first", "second", "steady", "preload")
        }
        stats["including_preload"] = round(
            median(int(r["first"]) + int(r["preload"]) for r in items) / 1000, 3
        )
        print(key, stats)
    for candidate, control in (
        ("lean", "m5"),
        ("lean_hex", "m5"),
        ("py_hex", "python"),
        ("lean", "python"),
    ):
        vals = [[int(r["first"]) for r in rows if r["name"] == key] for key in (candidate, control)]
        print(
            candidate,
            control,
            round((median(vals[0]) / median(vals[1]) - 1) * 100, 2),
            sum(x < y for x, y in zip(*vals, strict=True)),
            "/ 56",
        )
    print(host, "size and batches, microseconds")
    sweep.audit(ARCHIVE / host / "sweep.csv")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O to enable sample checks")
    check_manifest()
    for host in ("linux", "mac"):
        summarise(host)
