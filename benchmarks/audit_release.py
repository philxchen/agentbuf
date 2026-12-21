"""Verify the installed-wheel archives and pool the ten trials on each host."""

import hashlib
import json
from datetime import datetime
from statistics import median

from release import HERE, summarize

MAC = HERE.parent / "reports/m4"
LINUX = HERE.parent / "reports/m4.1"
LEGACY_SCRIPT_SHA256 = "27cc8f42d614c9cf269ab83c3ec16fc693065d30fe71dfa37f053307874faa96"


def check_manifest(root):
    expected = []
    for folder in ("first", "repeat"):
        for name in ("medians", "metadata", "samples"):
            relative = f"{folder}/{name}.json"
            digest = hashlib.sha256((root / relative).read_bytes()).hexdigest()
            expected.append(f"{digest}  {relative}")
    if (root / "SHA256SUMS").read_text().splitlines() != expected:
        raise ValueError("Linux artifact checksum mismatch")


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
    for folder in (first, repeat):
        meta = json.loads((folder / "metadata.json").read_text())
        started = datetime.fromisoformat(meta.pop("started_utc"))
        rows = json.loads((folder / "samples.json").read_text())
        legacy = bool(rows and rows[0].get("payload_B") == 95 + rows[0].get("rows", 0) * 17)
        expected_script = (
            LEGACY_SCRIPT_SHA256 if legacy else hashlib.sha256(HERE.read_bytes()).hexdigest()
        )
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


def compare():
    check_manifest(LINUX)
    mac, mac_results = audit(MAC, MAC / "repeat")
    linux, linux_results = audit(LINUX / "first", LINUX / "repeat")
    for key in ("wheel_sha256", "script_sha256", "python", "agentbuf"):
        if mac[key] != linux[key]:
            raise ValueError(f"cross-platform mismatch in {key}")
    if not mac["platform"].startswith("macOS-") or not linux["platform"].startswith("Linux-"):
        raise ValueError("incorrect platform")
    return {"macOS": mac_results, "Linux": linux_results}


if __name__ == "__main__":
    print(json.dumps(compare(), indent=2))
