"""Benchmark publish(sync=True) vs publish(sync=False) across local/cloud disk and tmpfs.

Also measures cold Python startup and `import agentbuf` latency in the active environment.
Uses only the Python standard library and outputs raw.json, summary.json, and summary.md.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import random
import resource
import shutil
import stat
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve()
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

import audit_jitter

BASE_SCHEMA = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "ms"),
    ("ok", "b", "bool"),
)
MIXED_SCHEMA = BASE_SCHEMA + (("score", "d", "ratio"),)
DEFAULT_CASES = (
    ("small", 100),
    ("small", 10_000),
    ("small", 100_000),
    ("mixed", 100_000),
    ("small", 1_000_000),
)


def _rss_bytes() -> int:
    val = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(val if sys.platform == "darwin" else val * 1024)


def _make_rows(n: int, *, mixed: bool) -> list[tuple]:
    vals = (-0.0, 5e-324, 0.5, 1024.0)
    if mixed:
        return [(1_700_000_000 + i, i % 1000, i % 500, i % 2, vals[i % 4]) for i in range(n)]
    return [(1_700_000_000 + i, i % 1000, i % 500, i % 2) for i in range(n)]


def _iter_rows(n: int, *, mixed: bool):
    vals = (-0.0, 5e-324, 0.5, 1024.0)
    if mixed:
        for i in range(n):
            yield (1_700_000_000 + i, i % 1000, i % 500, i % 2, vals[i % 4])
    else:
        for i in range(n):
            yield (1_700_000_000 + i, i % 1000, i % 500, i % 2)


def _expected_elapsed_sum(n: int) -> int:
    cycles, rem = divmod(n, 500)
    return cycles * 124_750 + rem * (rem - 1) // 2


def detect_fstype(path: Path) -> str:
    """Return best-effort mount filesystem type for path using stdlib only."""
    resolved = str(path.resolve())
    mounts = Path("/proc/mounts")
    if sys.platform == "linux" and mounts.is_file():
        best_mp = ""
        best_fs = "unknown"
        for line in mounts.read_text(errors="replace").splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            mp = parts[1].replace("\\040", " ")
            fs = parts[2]
            if resolved == mp or resolved.startswith(mp.rstrip("/") + "/") or mp == "/":
                if len(mp) >= len(best_mp):
                    best_mp = mp
                    best_fs = fs
        return best_fs
    if sys.platform == "darwin":
        return "apfs"
    return "unknown"


def _can_use_dir(path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="agentbuf-probe-", dir=path):
            return True
    except OSError:
        return False


def _native_installed() -> bool:
    try:
        return importlib.util.find_spec("agentbuf_native._native") is not None
    except ModuleNotFoundError:
        return False


def _worker_case(
    dispatch: str,
    storage_label: str,
    root_dir: str,
    sync_flag: bool,
    kind: str,
    n: int,
    *,
    pin_cpu: int | None = None,
) -> dict:
    audit_jitter.apply_cpu_pin(pin_cpu)
    import agentbuf
    from agentbuf import codec

    if dispatch == "pure":
        codec._native_state = False
    elif dispatch == "resident":
        agentbuf.preload(required=True)
    elif dispatch != "auto":
        raise ValueError(f"unsupported dispatch mode: {dispatch}")

    mixed = kind == "mixed"
    schema = MIXED_SCHEMA if mixed else BASE_SCHEMA
    rows = _make_rows(n, mixed=mixed)
    expected_sum = _expected_elapsed_sum(n)
    now = time.perf_counter_ns

    with tempfile.TemporaryDirectory(prefix="agentbuf-dur-", dir=root_dir) as td:
        root = Path(td)
        (root / "runs").mkdir()

        # Warm code paths and optional lazy native load outside timed publish when in auto/resident.
        warm_rows = _make_rows(min(n, 32), mixed=mixed)
        warm_ref = agentbuf.publish(root, "runs/warm.bin", schema, warm_rows, sync=sync_flag)
        with agentbuf.open_verified(root, agentbuf.dump_ref(warm_ref), expected_schema=schema) as b:
            _ = sum(b.column("elapsed"))

        with audit_jitter.pause_gc():
            t0 = now()
            ref_list = agentbuf.publish(root, "runs/list.bin", schema, rows, sync=sync_flag)
            wire_list = agentbuf.dump_ref(ref_list)
            t1 = now()
            publish_list_ns = t1 - t0

            t2 = now()
            ref_gen = agentbuf.publish(
                root, "runs/gen.bin", schema, _iter_rows(n, mixed=mixed), sync=sync_flag
            )
            t3 = now()
            publish_gen_ns = t3 - t2

            # Verify read-only permission and bit-exact SHA-256 parity between list & generator.
            list_file = root / "runs/list.bin"
            gen_file = root / "runs/gen.bin"
            if stat.S_IMODE(list_file.stat().st_mode) != 0o400:
                raise RuntimeError("published file mode is not 0o400")
            if ref_list.sha256 != ref_gen.sha256 or list_file.stat().st_size != gen_file.stat().st_size:
                raise RuntimeError("list vs generator publish mismatch")

            t4 = now()
            with agentbuf.open_verified(root, wire_list, expected_schema=schema) as batch:
                t5 = now()
                open_verified_warm_ns = t5 - t4
                col_sum = sum(batch.column("elapsed"))
                t6 = now()
                column_sum_ns = t6 - t5
                if col_sum != expected_sum:
                    raise RuntimeError(f"sum mismatch: {col_sum} != {expected_sum}")

            payload_b = list_file.stat().st_size
            ref_b = len(wire_list)

    return {
        "dispatch": dispatch,
        "storage": storage_label,
        "sync": sync_flag,
        "kind": kind,
        "rows": n,
        "payload_B": payload_b,
        "ref_B": ref_b,
        "sha256": ref_list.sha256,
        "publish_list_ns": publish_list_ns,
        "publish_gen_ns": publish_gen_ns,
        "open_verified_warm_ns": open_verified_warm_ns,
        "column_sum_ns": column_sum_ns,
        "total_warm_handoff_ns": publish_list_ns + open_verified_warm_ns + column_sum_ns,
        "peak_rss_B": _rss_bytes(),
    }


def measure_cold_imports(
    rounds: int, *, warmup_rounds: int, has_native: bool, pin_cpu: int | None
) -> dict:
    """Measure bare Python spawn and cold import latency in the active interpreter."""
    commands: dict[str, list[str]] = {
        "bare_python_no_pyc": [sys.executable, "-B", "-c", "pass"],
        "import_agentbuf_no_pyc": [sys.executable, "-B", "-c", "import agentbuf"],
        "import_agentbuf_pyc": [sys.executable, "-c", "import agentbuf"],
    }
    if has_native:
        commands["import_and_preload_no_pyc"] = [
            sys.executable,
            "-B",
            "-c",
            "import agentbuf; assert agentbuf.preload(required=True)",
        ]

    prefix = (
        ["taskset", "-c", str(pin_cpu)]
        if (pin_cpu is not None and sys.platform == "linux" and shutil.which("taskset"))
        else []
    )

    for _ in range(warmup_rounds):
        for cmd in commands.values():
            subprocess.run(prefix + cmd, check=True)

    raw: dict[str, list[float]] = {k: [] for k in commands}
    for _ in range(rounds):
        for label, cmd in commands.items():
            t0 = time.perf_counter_ns()
            subprocess.run(prefix + cmd, check=True)
            t1 = time.perf_counter_ns()
            raw[label].append((t1 - t0) / 1e6)

    summary = {
        label: audit_jitter.distribution_stats(vals, scale=1.0, digits=3)
        for label, vals in raw.items()
    }
    return {"raw_ms": raw, "summary_ms": summary}


def summarize_durability(raw: dict) -> dict:
    groups: dict[tuple[str, str, bool, str, int], list[dict]] = {}
    for sample in raw["samples"]:
        key = (
            sample["dispatch"],
            sample["storage"],
            bool(sample["sync"]),
            sample["kind"],
            int(sample["rows"]),
        )
        groups.setdefault(key, []).append(sample)

    # Assert identical SHA-256 across all storage/sync/dispatch combinations for each (kind, rows).
    digests_by_workload: dict[tuple[str, int], set[str]] = {}
    entries = []
    for (dispatch, storage, sync_flag, kind, rows), grp in sorted(groups.items()):
        for g in grp:
            digests_by_workload.setdefault((kind, rows), set()).add(g["sha256"])
        pub_list = audit_jitter.distribution_stats([g["publish_list_ns"] for g in grp], scale=1e-6, digits=4)
        pub_gen = audit_jitter.distribution_stats([g["publish_gen_ns"] for g in grp], scale=1e-6, digits=4)
        open_warm = audit_jitter.distribution_stats([g["open_verified_warm_ns"] for g in grp], scale=1e-6, digits=4)
        col_sum = audit_jitter.distribution_stats([g["column_sum_ns"] for g in grp], scale=1e-6, digits=4)
        handoff = audit_jitter.distribution_stats([g["total_warm_handoff_ns"] for g in grp], scale=1e-6, digits=4)
        entries.append(
            {
                "dispatch": dispatch,
                "storage": storage,
                "sync": sync_flag,
                "kind": kind,
                "rows": rows,
                "payload_B": grp[0]["payload_B"],
                "ref_B": grp[0]["ref_B"],
                "sha256": grp[0]["sha256"],
                "publish_list_ms": pub_list["median"],
                "publish_list_p90_ms": pub_list["p90"],
                "publish_list_iqr_pct": pub_list["iqr_pct"],
                "publish_gen_ms": pub_gen["median"],
                "open_verified_warm_ms": open_warm["median"],
                "column_sum_ms": col_sum["median"],
                "total_warm_handoff_ms": handoff["median"],
                "total_warm_handoff_iqr_pct": handoff["iqr_pct"],
                "peak_rss_MiB": round(statistics.median(g["peak_rss_B"] for g in grp) / (1 << 20), 2),
            }
        )

    for wk, digests in digests_by_workload.items():
        if len(digests) != 1:
            raise RuntimeError(f"SHA-256 divergence across durability modes for {wk}: {digests}")

    by_key = {(e["dispatch"], e["storage"], e["sync"], e["kind"], e["rows"]): e for e in entries}
    paired = []
    seen = sorted({(e["dispatch"], e["kind"], e["rows"]) for e in entries})
    for dispatch, kind, rows in seen:
        d_sync = by_key.get((dispatch, "disk", True, kind, rows))
        d_nosync = by_key.get((dispatch, "disk", False, kind, rows))
        t_sync = by_key.get((dispatch, "tmpfs", True, kind, rows))
        t_nosync = by_key.get((dispatch, "tmpfs", False, kind, rows))
        if not d_sync or not d_nosync:
            continue
        rec: dict[str, object] = {
            "dispatch": dispatch,
            "kind": kind,
            "rows": rows,
            "payload_B": d_sync["payload_B"],
            "ref_B": d_sync["ref_B"],
            "disk_sync_ms": d_sync["publish_list_ms"],
            "disk_nosync_ms": d_nosync["publish_list_ms"],
            "disk_nosync_speedup_x": round(d_sync["publish_list_ms"] / d_nosync["publish_list_ms"], 2)
            if d_nosync["publish_list_ms"] > 0
            else None,
            "disk_nosync_reduction_pct": round(
                100.0 * (1.0 - d_nosync["publish_list_ms"] / d_sync["publish_list_ms"]), 1
            )
            if d_sync["publish_list_ms"] > 0
            else None,
            "disk_sync_handoff_ms": d_sync["total_warm_handoff_ms"],
            "disk_nosync_handoff_ms": d_nosync["total_warm_handoff_ms"],
        }
        if t_sync:
            rec["tmpfs_sync_ms"] = t_sync["publish_list_ms"]
            rec["tmpfs_sync_speedup_vs_disk_sync_x"] = (
                round(d_sync["publish_list_ms"] / t_sync["publish_list_ms"], 2)
                if t_sync["publish_list_ms"] > 0
                else None
            )
            rec["tmpfs_sync_handoff_ms"] = t_sync["total_warm_handoff_ms"]
        if t_nosync:
            rec["tmpfs_nosync_ms"] = t_nosync["publish_list_ms"]
            rec["tmpfs_nosync_handoff_ms"] = t_nosync["total_warm_handoff_ms"]
        paired.append(rec)

    return {
        "meta": raw["meta"],
        "cold_import": raw["cold_import"]["summary_ms"],
        "entries": entries,
        "paired_comparisons": paired,
    }


def render_markdown(summary: dict) -> str:
    meta = summary["meta"]
    lines = [
        "# Publish Durability (`sync=True` vs `sync=False`) & `tmpfs` Benchmark",
        "",
        f"- **Host**: `{meta['cpu']}` · `{meta['platform']}` · `{meta['python']}`",
        f"- **Dispatch**: `{meta['dispatch']}` (native installed: `{meta['native_available']}`) · "
        f"rounds=`{meta['rounds']}` (warmup=`{meta['warmup_rounds']}`) · pinned_cpu=`{meta['pinned_cpu']}`",
        "- **Filesystems**: "
        + ", ".join(f"`{k}` (`{v}`)" for k, v in meta["filesystems"].items()),
    ]
    host = meta.get("host_stability") or {}
    if host.get("steal_supported"):
        lines.append(
            f"- **Host stability**: `steal_pct={host['steal_pct']}%`, "
            f"`loadavg={host.get('loadavg_after')}`"
        )
    lines.extend(["", "## Cold Startup & Import", ""])
    lines.append("| Probe | Median ms | p10 ms | p90 ms | IQR % |")
    lines.append("| --- | ---: | ---: | ---: | ---: |")
    for label, st in summary["cold_import"].items():
        lines.append(
            f"| `{label}` | {st['median']:.3f} | {st['p10']:.3f} | {st['p90']:.3f} | {st['iqr_pct']:.2f}% |"
        )

    lines.extend(["", "## Paired `publish()` Latency (`sync=True` vs `sync=False` vs `tmpfs`)", ""])
    has_tmpfs = any("tmpfs_sync_ms" in p for p in summary["paired_comparisons"])
    if has_tmpfs:
        lines.append(
            "| Workload | Payload B / Ref B | Disk `sync=True` ms | Disk `sync=False` ms | "
            "`sync=False` Speedup | `tmpfs` `sync=True` ms | `tmpfs` Speedup | `tmpfs` `sync=False` ms |"
        )
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for p in summary["paired_comparisons"]:
            lines.append(
                f"| `{p['kind']}` {p['rows']:,} | {p['payload_B']:,} / {p['ref_B']} | "
                f"{p['disk_sync_ms']:.4f} | {p['disk_nosync_ms']:.4f} | "
                f"{p['disk_nosync_speedup_x']}x ({p['disk_nosync_reduction_pct']}%) | "
                f"{p['tmpfs_sync_ms']:.4f} | {p['tmpfs_sync_speedup_vs_disk_sync_x']}x | "
                f"{p.get('tmpfs_nosync_ms', 0.0):.4f} |"
            )
    else:
        lines.append(
            "| Workload | Payload B / Ref B | Disk `sync=True` ms | Disk `sync=False` ms | "
            "`sync=False` Speedup |"
        )
        lines.append("| --- | ---: | ---: | ---: | ---: |")
        for p in summary["paired_comparisons"]:
            lines.append(
                f"| `{p['kind']}` {p['rows']:,} | {p['payload_B']:,} / {p['ref_B']} | "
                f"{p['disk_sync_ms']:.4f} | {p['disk_nosync_ms']:.4f} | "
                f"{p['disk_nosync_speedup_x']}x ({p['disk_nosync_reduction_pct']}%) |"
            )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dispatch",
        choices=("pure", "auto", "resident"),
        default="auto",
        help="Execution dispatch mode (default: auto).",
    )
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--warmup-rounds", type=int, default=1)
    parser.add_argument("--import-rounds", type=int, default=9)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--pin-cpu", type=int, default=None)
    parser.add_argument("--cpu", default="")
    parser.add_argument("--disk-root", type=Path, default=None)
    parser.add_argument("--tmpfs-root", type=Path, default=None)
    parser.add_argument("--skip-tmpfs", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / "benchmarks/results/durability")
    parser.add_argument("--worker-case", nargs=6)
    args = parser.parse_args()

    if args.worker_case:
        dispatch, storage_label, root_dir, sync_s, kind, n_s = args.worker_case
        out_rec = _worker_case(
            dispatch,
            storage_label,
            root_dir,
            sync_s == "1",
            kind,
            int(n_s),
            pin_cpu=args.pin_cpu,
        )
        print(json.dumps(out_rec))
        return 0

    out = args.out.resolve()
    if out.is_relative_to((ROOT / "benchmarks/reports").resolve()):
        parser.error("choose an output directory outside reports")

    has_native = _native_installed()
    if args.dispatch == "resident" and not has_native:
        parser.error("--dispatch resident requires agentbuf-native to be installed")

    disk_base = args.disk_root if args.disk_root is not None else Path(tempfile.gettempdir())
    roots: dict[str, Path] = {"disk": disk_base}
    if not args.skip_tmpfs:
        candidate = args.tmpfs_root if args.tmpfs_root is not None else Path("/dev/shm")
        if _can_use_dir(candidate):
            roots["tmpfs"] = candidate
        elif args.tmpfs_root is not None:
            parser.error(f"requested --tmpfs-root is not writable: {candidate}")

    filesystems = {label: detect_fstype(path) for label, path in roots.items()}
    pin_args = ["--pin-cpu", str(args.pin_cpu)] if args.pin_cpu is not None else []

    s0 = audit_jitter.sample_proc_stat()
    cold_import = measure_cold_imports(
        args.import_rounds,
        warmup_rounds=args.warmup_rounds,
        has_native=has_native,
        pin_cpu=args.pin_cpu,
    )

    jobs = [
        (storage_label, sync_flag, kind, n)
        for storage_label in roots
        for sync_flag in (True, False)
        for kind, n in DEFAULT_CASES
    ]
    rng = random.Random(args.seed)

    for w in range(args.warmup_rounds):
        warm_jobs = list(jobs)
        rng.shuffle(warm_jobs)
        for storage_label, sync_flag, kind, n in warm_jobs:
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(HERE),
                    *pin_args,
                    "--worker-case",
                    args.dispatch,
                    storage_label,
                    str(roots[storage_label]),
                    "1" if sync_flag else "0",
                    kind,
                    str(n),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
            )
        print(f"[durability] completed warmup {w + 1}/{args.warmup_rounds}", flush=True)

    samples = []
    for r in range(1, args.rounds + 1):
        round_jobs = list(jobs)
        rng.shuffle(round_jobs)
        for storage_label, sync_flag, kind, n in round_jobs:
            res = subprocess.check_output(
                [
                    sys.executable,
                    "-B",
                    str(HERE),
                    *pin_args,
                    "--worker-case",
                    args.dispatch,
                    storage_label,
                    str(roots[storage_label]),
                    "1" if sync_flag else "0",
                    kind,
                    str(n),
                ],
                text=True,
            )
            samples.append({"round": r, **json.loads(res)})
        print(f"[durability] completed round {r}/{args.rounds}", flush=True)

    s1 = audit_jitter.sample_proc_stat()
    raw = {
        "meta": {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "cpu": args.cpu or audit_jitter.detect_cpu(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_implementation() + " " + platform.python_version(),
            "dispatch": args.dispatch,
            "native_available": has_native,
            "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
            "rounds": args.rounds,
            "warmup_rounds": args.warmup_rounds,
            "import_rounds": args.import_rounds,
            "seed": args.seed,
            "pinned_cpu": args.pin_cpu if hasattr(os, "sched_setaffinity") else None,
            "filesystems": filesystems,
            "host_stability": audit_jitter.proc_stat_delta(s0, s1),
        },
        "cold_import": cold_import,
        "samples": samples,
    }
    summary = summarize_durability(raw)
    markdown = render_markdown(summary)

    out.mkdir(parents=True, exist_ok=True)
    (out / "raw.json").write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out / "summary.md").write_text(markdown, encoding="utf-8")
    print(f"Saved durability benchmark results to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
