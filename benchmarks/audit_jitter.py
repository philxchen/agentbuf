"""Shared host-stability telemetry, quantile summaries, and CI jitter auditing."""

from __future__ import annotations

import argparse
import csv
import gc
import importlib.util
import json
import os
import platform
import resource
import shutil
import statistics
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

BASE_SCHEMA = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "ms"),
    ("ok", "b", "bool"),
)
MIXED_SCHEMA = BASE_SCHEMA + (("score", "d", "ratio"),)
_MIXED_FLOATS = (-0.0, 5e-324, 0.5, 1024.0)


def rss_bytes() -> int:
    val = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(val if sys.platform == "darwin" else val * 1024)


def native_installed() -> bool:
    try:
        return importlib.util.find_spec("agentbuf_native._native") is not None
    except ModuleNotFoundError:
        return False


def iter_rows(n: int, *, mixed: bool = False):
    if mixed:
        for i in range(n):
            yield (1_700_000_000 + i, i % 1000, i % 500, i % 2, _MIXED_FLOATS[i % 4])
    else:
        for i in range(n):
            yield (1_700_000_000 + i, i % 1000, i % 500, i % 2)


def make_rows(n: int, *, mixed: bool = False) -> list[tuple]:
    return list(iter_rows(n, mixed=mixed))


def expected_elapsed_sum(n: int) -> int:
    cycles, rem = divmod(n, 500)
    return cycles * 124_750 + rem * (rem - 1) // 2


def detect_cpu() -> str:
    """Return best-effort CPU model string across Linux and macOS."""
    if sys.platform == "linux":
        cpuinfo = Path("/proc/cpuinfo")
        if cpuinfo.is_file():
            for line in cpuinfo.read_text(errors="replace").splitlines():
                if line.startswith("model name") and ":" in line:
                    model = line.split(":", 1)[1].strip()
                    if model:
                        return model
        lscpu = shutil.which("lscpu")
        if lscpu:
            out = subprocess.run([lscpu], capture_output=True, text=True, check=False).stdout
            for line in out.splitlines():
                if line.startswith("Model name:") and ":" in line:
                    model = line.split(":", 1)[1].strip()
                    if model:
                        return model
    elif sys.platform == "darwin":
        sysctl = shutil.which("sysctl")
        if sysctl:
            out = subprocess.run(
                [sysctl, "-n", "machdep.cpu.brand_string"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
            if out:
                return out
    return platform.processor() or platform.machine()


def apply_cpu_pin(pin_cpu: int | None) -> list[int] | None:
    """Pin current thread/process to a single logical CPU where sched_setaffinity exists."""
    if pin_cpu is None or not hasattr(os, "sched_setaffinity"):
        return None
    os.sched_setaffinity(0, {pin_cpu})
    return sorted(os.sched_getaffinity(0))


def sample_proc_stat() -> dict[str, int] | None:
    """Read aggregate Linux /proc/stat CPU jiffies including hypervisor steal time."""
    if sys.platform != "linux":
        return None
    stat_path = Path("/proc/stat")
    if not stat_path.is_file():
        return None
    for line in stat_path.read_text(errors="replace").splitlines():
        if line.startswith("cpu "):
            fields = [int(tok) for tok in line.split()[1:]]
            # Fields: user, nice, system, idle, iowait, irq, softirq, steal, ...
            steal = fields[7] if len(fields) > 7 else 0
            return {
                "timestamp_ns": time.monotonic_ns(),
                "total_ticks": sum(fields),
                "steal_ticks": steal,
                "idle_ticks": fields[3] if len(fields) > 3 else 0,
            }
    return None


def proc_stat_delta(before: dict[str, int] | None, after: dict[str, int] | None) -> dict[str, object]:
    """Compute elapsed CPU steal share and load average between two host samples."""
    info: dict[str, object] = {
        "cpu_count": os.cpu_count(),
        "loadavg_after": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
        "steal_supported": before is not None and after is not None,
    }
    if before is None or after is None:
        info["steal_ticks"] = None
        info["total_ticks"] = None
        info["steal_pct"] = None
        return info
    total = max(0, after["total_ticks"] - before["total_ticks"])
    steal = max(0, after["steal_ticks"] - before["steal_ticks"])
    info["steal_ticks"] = steal
    info["total_ticks"] = total
    info["steal_pct"] = round(100.0 * steal / total, 3) if total > 0 else 0.0
    info["wall_s"] = round((after["timestamp_ns"] - before["timestamp_ns"]) / 1e9, 3)
    return info


@contextmanager
def pause_gc():
    """Collect garbage once, then suspend cyclic GC across a short timed window."""
    gc.collect()
    was_enabled = gc.isenabled()
    if was_enabled:
        gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def quantile(sorted_vals: list[float], q: float) -> float:
    """Linearly interpolated empirical quantile for q in [0.0, 1.0]."""
    if not sorted_vals:
        raise ValueError("empty sample sequence")
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = q * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def distribution_stats(values: list[float], *, scale: float = 1.0, digits: int = 4) -> dict[str, float | int]:
    """Return median, p10, p90, IQR, and relative IQR% for positive timing samples."""
    scaled = sorted(float(v) * scale for v in values)
    med = statistics.median(scaled)
    p10 = quantile(scaled, 0.10)
    p25 = quantile(scaled, 0.25)
    p75 = quantile(scaled, 0.75)
    p90 = quantile(scaled, 0.90)
    iqr = p75 - p25
    iqr_pct = (100.0 * iqr / med) if med > 0 else 0.0
    return {
        "n": len(scaled),
        "median": round(med, digits),
        "p10": round(p10, digits),
        "p90": round(p90, digits),
        "iqr": round(iqr, digits),
        "iqr_pct": round(iqr_pct, 2),
        "min": round(scaled[0], digits),
        "max": round(scaled[-1], digits),
    }


def _series_drift_pct(first_val: float, repeat_val: float) -> float:
    base = statistics.median((first_val, repeat_val))
    return round(100.0 * (repeat_val - first_val) / base, 2) if base > 0 else 0.0


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def audit_wheel_pair(wheel_dir: Path) -> dict[str, object]:
    """Summarize paired first/repeat series jitter for benchmarks/release.py."""
    first_meta = json.loads((wheel_dir / "first" / "metadata.json").read_text())
    repeat_meta = json.loads((wheel_dir / "repeat" / "metadata.json").read_text())
    if first_meta["cpu"] != repeat_meta["cpu"] or first_meta["platform"] != repeat_meta["platform"]:
        raise ValueError("wheel series environment mismatch between first and repeat")

    first_samples = json.loads((wheel_dir / "first" / "samples.json").read_text())
    repeat_samples = json.loads((wheel_dir / "repeat" / "samples.json").read_text())
    modes = ("small", "limit", "file", "cold", "warm")
    entries = []
    for mode in modes:
        for metric in ("pack_ns", "verify_ns", "sum_ns", "expand_ns"):
            g1 = [s[metric] for s in first_samples if s["mode"] == mode and metric in s]
            g2 = [s[metric] for s in repeat_samples if s["mode"] == mode and metric in s]
            if not g1:
                continue
            pooled = distribution_stats(g1 + g2, scale=1e-6, digits=4)
            m1 = statistics.median(g1) * 1e-6
            m2 = statistics.median(g2) * 1e-6
            entries.append(
                {
                    "mode": mode,
                    "metric": metric.removesuffix("_ns") + "_ms",
                    "first_ms": round(m1, 4),
                    "repeat_ms": round(m2, 4),
                    "drift_pct": _series_drift_pct(m1, m2),
                    "pooled_median_ms": pooled["median"],
                    "pooled_iqr_pct": pooled["iqr_pct"],
                    "pooled_p90_ms": pooled["p90"],
                }
            )
    return {
        "cpu": first_meta["cpu"],
        "platform": first_meta["platform"],
        "python": first_meta["python"],
        "entries": entries,
    }


def audit_cross_format_dir(root: Path) -> dict[str, object]:
    """Compare first vs repeat drift, IQR%, and on-runner pure vs native speedups."""
    binary_summary = []
    handoff_summary = []
    paired_speedups: dict[str, list[dict[str, object]]] = {"binary": [], "handoff": []}

    binary_pooled: dict[str, dict[tuple[str, str, str], dict[str, float]]] = {}
    for variant in ("pure", "native"):
        vdir = root / f"binary-{variant}"
        if not (vdir / "first" / "samples.csv").is_file():
            continue
        binary_pooled[variant] = {}
        r1 = _read_csv(vdir / "first" / "samples.csv")
        r2 = _read_csv(vdir / "repeat" / "samples.csv")
        groups: dict[tuple[str, str, str], tuple[list[dict[str, str]], list[dict[str, str]]]] = {}
        for row in r1:
            groups.setdefault((row["case"], row["rows"], row["format"]), ([], []))[0].append(row)
        for row in r2:
            groups[(row["case"], row["rows"], row["format"])][1].append(row)
        for (case, n_s, fmt), (g1, g2) in groups.items():
            binary_pooled[variant][(case, n_s, fmt)] = {}
            for metric in ("pack_ms", "verify_ms", "sum_ms", "read_sum_ms"):
                v1 = [float(r[metric]) for r in g1]
                v2 = [float(r[metric]) for r in g2]
                m1 = statistics.median(v1)
                m2 = statistics.median(v2)
                pooled = distribution_stats(v1 + v2, scale=1.0, digits=3)
                binary_pooled[variant][(case, n_s, fmt)][metric] = pooled["median"]
                binary_summary.append(
                    {
                        "variant": variant,
                        "case": case,
                        "rows": int(n_s),
                        "format": fmt,
                        "metric": metric,
                        "first_ms": round(m1, 3),
                        "repeat_ms": round(m2, 3),
                        "drift_pct": _series_drift_pct(m1, m2),
                        "pooled_median_ms": pooled["median"],
                        "pooled_iqr_pct": pooled["iqr_pct"],
                    }
                )

    if "pure" in binary_pooled and "native" in binary_pooled:
        for (case, n_s, fmt), p_metrics in binary_pooled["pure"].items():
            if fmt != "agentbuf":
                continue
            n_metrics = binary_pooled["native"].get((case, n_s, fmt))
            if not n_metrics:
                continue
            paired_speedups["binary"].append(
                {
                    "case": case,
                    "rows": int(n_s),
                    "pack_pure_ms": p_metrics["pack_ms"],
                    "pack_native_ms": n_metrics["pack_ms"],
                    "pack_speedup_x": round(p_metrics["pack_ms"] / n_metrics["pack_ms"], 2)
                    if n_metrics["pack_ms"] > 0
                    else None,
                    "read_sum_pure_ms": p_metrics["read_sum_ms"],
                    "read_sum_native_ms": n_metrics["read_sum_ms"],
                    "read_sum_speedup_x": round(
                        p_metrics["read_sum_ms"] / n_metrics["read_sum_ms"], 2
                    )
                    if n_metrics["read_sum_ms"] > 0
                    else None,
                }
            )

    handoff_pooled: dict[str, dict[tuple[str, str], dict[str, float]]] = {}
    for variant in ("pure", "native"):
        hdir = root / f"handoff-{variant}"
        if not (hdir / "first" / "samples.csv").is_file():
            continue
        handoff_pooled[variant] = {}
        r1 = _read_csv(hdir / "first" / "samples.csv")
        r2 = _read_csv(hdir / "repeat" / "samples.csv")
        groups_h: dict[tuple[str, str], tuple[list[dict[str, str]], list[dict[str, str]]]] = {}
        for row in r1:
            groups_h.setdefault((row["format"], row["rows"]), ([], []))[0].append(row)
        for row in r2:
            groups_h[(row["format"], row["rows"])][1].append(row)
        for (fmt, n_s), (g1, g2) in groups_h.items():
            handoff_pooled[variant][(fmt, n_s)] = {}
            for metric in ("publish_ms", "verify_ms", "single_ms", "wall_ms"):
                v1 = [float(r[metric]) for r in g1]
                v2 = [float(r[metric]) for r in g2]
                m1 = statistics.median(v1)
                m2 = statistics.median(v2)
                pooled = distribution_stats(v1 + v2, scale=1.0, digits=3)
                handoff_pooled[variant][(fmt, n_s)][metric] = pooled["median"]
                handoff_summary.append(
                    {
                        "variant": variant,
                        "format": fmt,
                        "rows": int(n_s),
                        "metric": metric,
                        "first_ms": round(m1, 3),
                        "repeat_ms": round(m2, 3),
                        "drift_pct": _series_drift_pct(m1, m2),
                        "pooled_median_ms": pooled["median"],
                        "pooled_iqr_pct": pooled["iqr_pct"],
                    }
                )

    if "pure" in handoff_pooled and "native" in handoff_pooled:
        for (fmt, n_s), p_metrics in handoff_pooled["pure"].items():
            if fmt != "agentbuf":
                continue
            n_metrics = handoff_pooled["native"].get((fmt, n_s))
            if not n_metrics:
                continue
            paired_speedups["handoff"].append(
                {
                    "rows": int(n_s),
                    "publish_pure_ms": p_metrics["publish_ms"],
                    "publish_native_ms": n_metrics["publish_ms"],
                    "publish_speedup_x": round(p_metrics["publish_ms"] / n_metrics["publish_ms"], 2)
                    if n_metrics["publish_ms"] > 0
                    else None,
                    "wall_pure_ms": p_metrics["wall_ms"],
                    "wall_native_ms": n_metrics["wall_ms"],
                    "wall_speedup_x": round(p_metrics["wall_ms"] / n_metrics["wall_ms"], 2)
                    if n_metrics["wall_ms"] > 0
                    else None,
                }
            )

    return {
        "binary_drift": binary_summary,
        "handoff_drift": handoff_summary,
        "paired_pure_vs_native": paired_speedups,
    }


def audit_ablation_dir(root: Path) -> dict[str, object]:
    """Extract IQR stability and paired speedups from micro and agent ablation outputs."""
    out: dict[str, object] = {}
    micro_summary_p = root / "micro-ablation" / "summary.json"
    if micro_summary_p.is_file():
        micro = json.loads(micro_summary_p.read_text())
        raw_p = root / "micro-ablation" / "raw.json"
        raw = json.loads(raw_p.read_text()) if raw_p.is_file() else {}
        stage_iqrs = []
        stage_lookup: dict[tuple[str, int, int, str], dict[str, object]] = {}
        for s in micro.get("stages", []):
            stage_lookup[(s["kind"], s["rows"], s["depth"], s["mode"])] = s
            iqrs = s.get("iqr_pct", {})
            if iqrs:
                stage_iqrs.append(
                    {
                        "mode": s["mode"],
                        "kind": s["kind"],
                        "rows": s["rows"],
                        "depth": s["depth"],
                        "pack_iqr_pct": iqrs.get("pack_rows_total_ms"),
                        "read_iqr_pct": iqrs.get("read_buffer_total_ms"),
                        "publish_iqr_pct": iqrs.get("publish_total_ms"),
                        "open_warm_iqr_pct": iqrs.get("open_verified_warm_ms"),
                    }
                )
        paired_100k = []
        for kind in ("small", "mixed"):
            rows_by_mode = {
                m: stage_lookup.get((kind, 100_000, 2, m)) for m in ("pure", "auto", "resident")
            }
            if rows_by_mode["pure"] and (rows_by_mode["auto"] or rows_by_mode["resident"]):
                entry: dict[str, object] = {"kind": kind, "rows": 100_000}
                for m, row in rows_by_mode.items():
                    if row:
                        entry[f"{m}_pack_ms"] = row["pack_rows_total_ms"]
                        entry[f"{m}_read_ms"] = row["read_buffer_total_ms"]
                paired_100k.append(entry)
        out["micro_ablation"] = {
            "meta": micro.get("meta", raw.get("meta", {})),
            "stage_iqrs": stage_iqrs,
            "paired_100k": paired_100k,
        }

    for variant in ("agent-ablation-pure", "agent-ablation-native"):
        ap = root / variant / "offline_summary.json"
        if ap.is_file():
            data = json.loads(ap.read_text())
            out[variant] = {
                "meta": data["meta"],
                "pipeline_iqrs": [
                    {
                        "rows": r["rows"],
                        "mode": r["mode"],
                        "total_ms": r["total_ms"],
                        "total_iqr_pct": r.get("total_iqr_pct"),
                    }
                    for r in data.get("local_pipeline_latency", [])
                ],
            }
    return out


def _collect_warnings(
    report: dict[str, object],
    *,
    max_drift_pct: float,
    max_iqr_pct: float,
    max_steal_pct: float,
) -> list[str]:
    warnings: list[str] = []
    host = report.get("host_stat")
    if isinstance(host, dict):
        steal = host.get("steal_pct")
        if steal is not None and steal > max_steal_pct:
            warnings.append(f"Host CPU steal_pct={steal}% exceeded threshold {max_steal_pct}%")

    wheel = report.get("wheel")
    if isinstance(wheel, dict):
        for e in wheel["entries"]:
            if abs(e["drift_pct"]) > max_drift_pct:
                warnings.append(
                    f"wheel {e['mode']}.{e['metric']} drift={e['drift_pct']:+.2f}% > {max_drift_pct}%"
                )
            if e["pooled_iqr_pct"] > max_iqr_pct:
                warnings.append(
                    f"wheel {e['mode']}.{e['metric']} IQR={e['pooled_iqr_pct']:.2f}% > {max_iqr_pct}%"
                )

    cf = report.get("cross_format")
    if isinstance(cf, dict):
        for label, key_field in (("binary_drift", "case"), ("handoff_drift", "format")):
            for e in cf[label]:
                if abs(e["drift_pct"]) > max_drift_pct:
                    warnings.append(
                        f"{label} {e['variant']} {e[key_field]} n={e['rows']} {e['metric']} "
                        f"drift={e['drift_pct']:+.2f}%"
                    )
                if e["pooled_iqr_pct"] > max_iqr_pct:
                    warnings.append(
                        f"{label} {e['variant']} {e[key_field]} n={e['rows']} {e['metric']} "
                        f"IQR={e['pooled_iqr_pct']:.2f}%"
                    )

    abl = report.get("ablation")
    if isinstance(abl, dict):
        micro = abl.get("micro_ablation", {})
        if isinstance(micro, dict):
            host_st = micro.get("meta", {}).get("host_stability", {})
            for phase in ("stages", "ipc", "concurrency"):
                st = host_st.get(phase, {}).get("steal_pct")
                if st is not None and st > max_steal_pct:
                    warnings.append(f"micro-ablation {phase} steal_pct={st}% > {max_steal_pct}%")
    return warnings


def format_markdown(report: dict[str, object]) -> str:
    """Format a compact Markdown stability and paired-comparison summary."""
    lines = ["## Benchmark Stability & Paired Summary", ""]
    if "host_stat" in report and isinstance(report["host_stat"], dict):
        h = report["host_stat"]
        lines.append(
            f"- **Host**: `cpu_count={h.get('cpu_count')}`, "
            f"`steal_pct={h.get('steal_pct')}%`, `loadavg={h.get('loadavg_after')}`"
        )
    wheel = report.get("wheel")
    if isinstance(wheel, dict):
        max_drift = max((abs(e["drift_pct"]) for e in wheel["entries"]), default=0.0)
        max_iqr = max((e["pooled_iqr_pct"] for e in wheel["entries"]), default=0.0)
        lines.extend(
            [
                "",
                f"### Wheel Residency (`{wheel['cpu']}`, `{wheel['python']}`)",
                f"- Max `|first vs repeat|` drift: `{max_drift:.2f}%`, max pooled IQR: `{max_iqr:.2f}%`",
            ]
        )
    cf = report.get("cross_format")
    if isinstance(cf, dict):
        max_bd = max((abs(e["drift_pct"]) for e in cf["binary_drift"]), default=0.0)
        max_hd = max((abs(e["drift_pct"]) for e in cf["handoff_drift"]), default=0.0)
        lines.extend(
            [
                "",
                "### Cross-Format Series Stability & Paired Pure vs Auto-Native Speedup",
                f"- Max binary drift (`first` vs `repeat`): `{max_bd:.2f}%`; max handoff drift: `{max_hd:.2f}%`",
            ]
        )
        if cf["paired_pure_vs_native"]["binary"]:
            lines.extend(
                [
                    "",
                    "| Case | Rows | Pack Pure (ms) | Pack Native (ms) | Speedup | Read+Sum Pure (ms) | Read+Sum Native (ms) | Speedup |",
                    "|---|---:|---:|---:|---:|---:|---:|---:|",
                ]
            )
            for row in cf["paired_pure_vs_native"]["binary"]:
                lines.append(
                    f"| {row['case']} | {row['rows']} | {row['pack_pure_ms']:.3f} | "
                    f"{row['pack_native_ms']:.3f} | {row['pack_speedup_x']}x | "
                    f"{row['read_sum_pure_ms']:.3f} | {row['read_sum_native_ms']:.3f} | "
                    f"{row['read_sum_speedup_x']}x |"
                )
        if cf["paired_pure_vs_native"]["handoff"]:
            lines.extend(
                [
                    "",
                    "| Handoff Rows | Publish Pure (ms) | Publish Native (ms) | Speedup | Wall Pure (ms) | Wall Native (ms) | Speedup |",
                    "|---:|---:|---:|---:|---:|---:|---:|",
                ]
            )
            for row in cf["paired_pure_vs_native"]["handoff"]:
                lines.append(
                    f"| {row['rows']} | {row['publish_pure_ms']:.3f} | {row['publish_native_ms']:.3f} | "
                    f"{row['publish_speedup_x']}x | {row['wall_pure_ms']:.3f} | {row['wall_native_ms']:.3f} | "
                    f"{row['wall_speedup_x']}x |"
                )
    abl = report.get("ablation")
    if isinstance(abl, dict):
        if "micro_ablation" in abl:
            micro = abl["micro_ablation"]
            meta = micro["meta"]
            hs = meta.get("host_stability", {})
            steals = {k: hs.get(k, {}).get("steal_pct") for k in ("stages", "ipc", "concurrency")}
            iqr_vals = [
                v
                for row in micro.get("stage_iqrs", [])
                for v in (
                    row.get("pack_iqr_pct"),
                    row.get("read_iqr_pct"),
                    row.get("publish_iqr_pct"),
                    row.get("open_warm_iqr_pct"),
                )
                if v is not None
            ]
            max_stage_iqr = max(iqr_vals, default=0.0)
            lines.extend(
                [
                    "",
                    f"### Micro-Ablation Stability (`{meta.get('cpu')}`, pinned_cpu={meta.get('pinned_cpu')})",
                    f"- Warmup rounds: `{meta.get('warmup_rounds')}`, `/proc/stat` steal%: `{steals}`, max stage IQR: `{max_stage_iqr:.2f}%`",
                ]
            )
            if micro.get("paired_100k"):
                lines.extend(
                    [
                        "",
                        "| Kind | Rows | Pure Pack (ms) | Auto Pack (ms) | Resident Pack (ms) | Pure Read (ms) | Auto Read (ms) | Resident Read (ms) |",
                        "|---|---:|---:|---:|---:|---:|---:|---:|",
                    ]
                )
                for row in micro["paired_100k"]:
                    lines.append(
                        f"| {row['kind']} | {row['rows']} | {row.get('pure_pack_ms', '-')} | "
                        f"{row.get('auto_pack_ms', '-')} | {row.get('resident_pack_ms', '-')} | "
                        f"{row.get('pure_read_ms', '-')} | {row.get('auto_read_ms', '-')} | "
                        f"{row.get('resident_read_ms', '-')} |"
                    )
        for variant in ("agent-ablation-pure", "agent-ablation-native"):
            if variant in abl:
                vdata = abl[variant]
                vmeta = vdata["meta"]
                iqrs = [r["total_iqr_pct"] for r in vdata["pipeline_iqrs"] if r.get("total_iqr_pct") is not None]
                max_iqr = max(iqrs, default=0.0)
                lines.append(
                    f"- `{variant}`: `native={vmeta.get('native_available')}`, "
                    f"`warmup_rounds={vmeta.get('warmup_rounds')}`, "
                    f"`steal_pct={vmeta.get('host_stability', {}).get('steal_pct')}%`, "
                    f"`max_pipeline_iqr={max_iqr:.2f}%`"
                )
    warnings = report.get("warnings", [])
    lines.extend(["", f"### Jitter Warnings ({len(warnings)})"])
    if warnings:
        lines.extend(f"- {w}" for w in warnings[:25])
    else:
        lines.append("- None (all monitored drift, IQR, and steal checks within thresholds).")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-host-stat", type=Path)
    parser.add_argument("--host-stat-pair", nargs=2, type=Path)
    parser.add_argument("--wheel-dir", type=Path)
    parser.add_argument("--cross-format-dir", type=Path)
    parser.add_argument("--ablation-dir", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--markdown-out", type=Path)
    parser.add_argument("--max-drift-pct", type=float, default=15.0)
    parser.add_argument("--max-iqr-pct", type=float, default=20.0)
    parser.add_argument("--max-steal-pct", type=float, default=5.0)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()

    if args.record_host_stat:
        payload = {
            "cpu": detect_cpu(),
            "proc_stat": sample_proc_stat(),
            "loadavg": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
            "cpu_count": os.cpu_count(),
        }
        args.record_host_stat.parent.mkdir(parents=True, exist_ok=True)
        args.record_host_stat.write_text(json.dumps(payload, indent=2) + "\n")
        return 0

    report: dict[str, object] = {}
    if args.host_stat_pair:
        s0 = json.loads(args.host_stat_pair[0].read_text())
        s1 = json.loads(args.host_stat_pair[1].read_text())
        report["host_stat"] = proc_stat_delta(s0.get("proc_stat"), s1.get("proc_stat"))
    if args.wheel_dir:
        report["wheel"] = audit_wheel_pair(args.wheel_dir)
    if args.cross_format_dir:
        report["cross_format"] = audit_cross_format_dir(args.cross_format_dir)
    if args.ablation_dir:
        report["ablation"] = audit_ablation_dir(args.ablation_dir)

    warnings = _collect_warnings(
        report,
        max_drift_pct=args.max_drift_pct,
        max_iqr_pct=args.max_iqr_pct,
        max_steal_pct=args.max_steal_pct,
    )
    report["warnings"] = warnings
    md = format_markdown(report)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2) + "\n")
    if args.markdown_out:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(md)
    sys.stdout.write(md)
    if args.strict and warnings:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
