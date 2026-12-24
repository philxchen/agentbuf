# AGBUF001 Linux Publish Durability & `tmpfs` Benchmark Report (Run `51600696894`)

English · [简体中文](README.zh-CN.md) · [Checksums](SHA256SUMS) · [Environment](environment.txt)

**Archived GitHub Actions `Linux benchmarks` (`suite=durability`) artifacts from run [`51600696894`](https://github.com/philxchen/agentbuf/actions/runs/51600696894) (`2026-12-24T14:05:36Z`–`14:06:18Z`, commit `8e964f0`), comparing paired `publish(..., sync=True)` vs. `publish(..., sync=False)` across local `ext4` disk (`/dev/mapper/cow-root`) and `/dev/shm` (`tmpfs`), plus cold Python/import probes across `pure`, `auto`, and `resident` dispatch modes.**

> [!NOTE]
> GitHub-hosted `ubuntu-latest` dispatched this job onto an **AWS** runner (`Intel(R) Xeon(R) 6975P-C`, `Linux 7.0.0-1021-aws`, `x86_64`, `glibc 2.43`, 4 vCPUs, `pinned_cpu=0`, `steal_pct=0.0%`, CPython `3.14.3`). All three dispatch series (`pure/`, `auto/`, `resident/`) executed back-to-back on the same host against freshly built wheels (`agentbuf` `0.1.0` pre-bump revision `8e964f0` and `agentbuf-native`). Because the earlier v0.1.0 report ([agbuf001-linux-ci](../agbuf001-linux-ci/README.md), Run `50803247757`) ran on an Azure virtual disk (`Intel Xeon 6973P-C`), cross-host numbers are never pooled; every speedup below is strictly same-host paired.

- **Disk `sync=False` matches `tmpfs` (`/dev/shm`) across every scale**: Across `pure`, `auto`, and `resident` modes from `100` to `1,000,000` rows, `publish(..., sync=False)` on `ext4` lands within `0.01–0.20 ms` of `/dev/shm` (`tmpfs`), capturing `95%–100%` of in-memory filesystem throughput without requiring a separate `tmpfs` mount.
- **Small- and medium-batch `fsync` cost and jitter**: Even on fast AWS NVMe/overlay `ext4`, `fsync` accounts for **`60.2%–67.5%`** of `publish()` at `100` rows (and drives `20.6%–30.8%` IQR tail jitter, dropping to `0.9%–9.1%` with `sync=False`), **`32.7%`** at `10,000` rows (`resident`), and **`13.5%–17.0%`** at `100,000` rows (`resident`).
- **Preloaded `resident` vs. lazy `auto` at `10,000` rows**: Below `NATIVE_THRESHOLD = 16,384`, preloaded `resident` cuts `small 10,000` `publish()` (`sync=False`) by **3.1×** (`0.6170 ms` vs. `1.9100 ms` in `auto` / `1.9134 ms` in `pure`) and warm handoff (`publish` + `open_verified` + `column sum`) from `2.6070 ms` to **`0.8978 ms`**.
- **Cold import overhead**: On this runner, `bare_python_no_pyc` takes `8.46–8.71 ms`, `import agentbuf` takes `28.40–28.67 ms` (`~19.9 ms` net import overhead, IQR `0.26%–0.48%`), and `agentbuf.preload()` adds only `~1.0 ms` (`29.39–29.53 ms`).

---

## 1. Cold Startup & Import Probes (`import_rounds=9`, Median ms)

| Probe | `pure` ms (IQR %) | `auto` ms (IQR %) | `resident` ms (IQR %) |
| --- | ---: | ---: | ---: |
| `bare_python_no_pyc` | 8.714 (2.50%) | 8.467 (0.98%) | 8.458 (0.93%) |
| `import_agentbuf_no_pyc` | 28.673 (0.26%) | 28.404 (0.48%) | 28.445 (0.40%) |
| `import_agentbuf_pyc` | 28.785 (0.41%) | 28.364 (0.47%) | 28.384 (0.27%) |
| `import_and_preload_no_pyc` | — | 29.530 (0.57%) | 29.386 (0.59%) |

---

## 2. Same-Host Paired `publish()` Latency (`rounds=5`, `warmup_rounds=1`)

Full per-stage medians, p90, IQR, and raw samples are stored in [resident/summary.md](resident/summary.md), [auto/summary.md](auto/summary.md), and [pure/summary.md](pure/summary.md).

### 2.1 `resident` Dispatch (`preload=True`, C++23 Native)

| Workload | Payload B / Ref B | Peak RSS MiB | Disk `sync=True` ms (IQR %) | Disk `sync=False` ms (IQR %) | `sync=False` Speedup | `tmpfs` `sync=True` ms | `tmpfs` `sync=False` ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `small` 100 | 1,740 / 216 | 25.50–25.59 | 0.4653 (30.82%) | **0.1707** (3.56%) | **2.73x (-63.3%)** | 0.1569 | 0.1544 |
| `small` 10,000 | 170,040 / 218 | 27.33–27.34 | 0.9173 (3.51%) | **0.6170** (6.93%) | **1.49x (-32.7%)** | 0.6032 | 0.5944 |
| `small` 100,000 | 1,700,040 / 219 | 44.00–44.19 | 4.7320 (3.31%) | **4.0914** (2.70%) | **1.16x (-13.5%)** | 4.1247 | 4.0297 |
| `mixed` 100,000 | 2,500,040 / 241 | 46.28–46.55 | 6.0230 (3.71%) | **5.0006** (2.16%) | **1.20x (-17.0%)** | 4.8956 | 4.8002 |
| `small` 1,000,000 | 17,000,040 / 220 | 209.75–209.81 | 43.5814 (1.93%) | **39.8619** (0.56%) | **1.09x (-8.5%)** | 39.9530 | 40.1426 |

### 2.2 `auto` Dispatch (Lazy Native Above `16,384` Rows)

| Workload | Payload B / Ref B | Peak RSS MiB | Disk `sync=True` ms | Disk `sync=False` ms | `sync=False` Speedup | `tmpfs` `sync=True` ms | `tmpfs` `sync=False` ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `small` 100 | 1,740 / 216 | 23.89–23.90 | 0.4780 | **0.1902** | **2.51x (-60.2%)** | 0.1724 | 0.1734 |
| `small` 10,000 | 170,040 / 218 | 25.52–25.55 | 2.2513 | **1.9100** | **1.18x (-15.2%)** | 1.8851 | 1.8952 |
| `small` 100,000 | 1,700,040 / 219 | 44.16–44.27 | 6.1254 | **5.3229** | **1.15x (-13.1%)** | 5.2985 | 5.2298 |
| `mixed` 100,000 | 2,500,040 / 241 | 46.29–46.58 | 7.0850 | **6.1403** | **1.15x (-13.3%)** | 6.0846 | 5.9775 |
| `small` 1,000,000 | 17,000,040 / 220 | 209.74–209.82 | 44.5084 | **41.0498** | **1.08x (-7.8%)** | 40.9363 | 41.0236 |

### 2.3 `pure` Dispatch (Python Standard Library Only)

| Workload | Payload B / Ref B | Peak RSS MiB | Disk `sync=True` ms | Disk `sync=False` ms | `sync=False` Speedup | `tmpfs` `sync=True` ms | `tmpfs` `sync=False` ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `small` 100 | 1,740 / 216 | 26.80 | 0.5756 | **0.1871** | **3.08x (-67.5%)** | 0.1735 | 0.1723 |
| `small` 10,000 | 170,040 / 218 | 26.80 | 2.3559 | **1.9134** | **1.23x (-18.8%)** | 1.8701 | 1.9155 |
| `small` 100,000 | 1,700,040 / 219 | 42.70–42.84 | 18.0433 | **16.9303** | **1.07x (-6.2%)** | 16.9045 | 16.8885 |
| `mixed` 100,000 | 2,500,040 / 241 | 44.97–45.08 | 34.5563 | **33.3343** | **1.04x (-3.5%)** | 33.2182 | 33.2472 |
| `small` 1,000,000 | 17,000,040 / 220 | 208.43–208.53 | 174.0922 | **166.6699** | **1.04x (-4.3%)** | 166.2498 | 166.7613 |

---

## 3. Audit and Measurement Boundaries

Verify all archive checksums, host metadata, and `summarize_durability()` invariants using only the Python standard library:

```sh
uv --no-cache run --no-project python -B -m unittest benchmarks/test_durability.py -v
```

- **Byte and memory accounting**: Message reference bytes (`216–241 B`) and binary payload/file bytes (`1,740 B–17,000,040 B`) are tracked separately. Peak process RSS (`ru_maxrss`) is returned by Linux in `KiB`, converted to bytes (`KiB * 1024`) in `raw.json`, and reported in `MiB` (`bytes / 1048576`) in `summary.json` and the tables above (unlike macOS where `ru_maxrss` is natively in bytes); the `~209 MiB` RSS at `1,000,000` rows includes the benchmark worker's materialized Python input row list.
- **Durability semantics**: `sync=False` omits only `os.fsync(fd)` before the exclusive `os.link` commit; it preserves `0o600` → `0o400` permissions, exclusive hard-link publication, full SHA-256 + finite-double consumer verification, and identical output digests (`sha256` matches across `disk`/`tmpfs` and `sync=True`/`False` in every cell). Use `sync=True` (the default) when crash-consistent power-loss persistence is required.
- **Hygiene normalization**: Runner wheel path prefixes in [environment.txt](environment.txt) were normalized to `$RUNNER_TEMP/wheels/` for repository release hygiene (`scripts/check_release.py`).
