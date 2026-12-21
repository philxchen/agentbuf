# AGBUF001 Linux CI Benchmark Report (Run `50803247757`)

English · [简体中文](README.zh-CN.md) · [Checksums](SHA256SUMS) · [Pooled in-memory CSV](combined-binary.csv) · [Pooled handoff CSV](combined-handoff.csv)

**Archived GitHub Actions `Linux benchmarks` artifacts from run [`50803247757`](https://github.com/philxchen/agentbuf/actions/runs/50803247757) (`2026-12-21T12:43:23Z`–`12:53:52Z`, commit `5013ecb`), covering wheel page residency ([`wheel-residency/`](wheel-residency/stability.md)), cross-format in-memory & two-process file handoff ([`cross-format/`](cross-format/stability.md)), and agent & system micro-ablations ([`ablation/`](ablation/stability.md)) on `Linux 7.0.0-1024-azure` (`x86_64`, `glibc 2.43`, CPython `3.14.3`, Ubuntu `clang 21.1.8`).**

> [!NOTE]
> GitHub-hosted `ubuntu-latest` jobs are scheduled independently: **`wheel-residency/`** and **`cross-format/`** ran on **`AMD EPYC 9V45 96-Core Processor`** (`2` vCPUs, `steal_pct=0.0%`), whereas **`ablation/`** ran on **`Intel(R) Xeon(R) 6973P-C`** (`2` vCPUs, `steal_pct=0.0%`). Each job executed `first`/`repeat` and `pure`/`native` back-to-back on the same host, so paired comparisons within each section are same-host, while numbers from `AMD EPYC 9V45` and `Intel Xeon 6973P-C` are never pooled across jobs.

- **Wheel residency (`AMD EPYC 9V45`, `4096 B` pages)**: Across 10 trials (`first` + `repeat`), `mincore` verified `0 / 4,151` resident pages before cold `open_verified` (`48.998 ms` verify) and `4,151 / 4,151` pages after warm `open_verified` (`8.545 ms` verify) on the `17,000,040 B` file.
- **In-memory 100,000 small integers (`AMD EPYC 9V45`)**: AgentBuf pure Python finished pack + verify + sum in **`20.499 ms`** and auto `agentbuf-native` finished in **`6.453 ms`**, ahead of `struct` (`46.563 ms`), Arrow IPC (`47.854 ms`), Protobuf (`51.642 ms`), and MessagePack (`79.836 ms`).
- **Two-process 1,000,000-row file handoff (`AMD EPYC 9V45`)**: AgentBuf pure Python finished end-to-end in **`636.75 ms`** and auto `agentbuf-native` finished in **`408.81 ms`** (`215.40 ms` publish, `6.597 ms` single-column `mmap` scan vs. `35.875 ms` pure Python), ahead of MessagePack (`1,147.19 ms`), Arrow IPC (`1,148.33 ms`), JSON rows (`1,428.05 ms`), and JSON objects (`2,373.74 ms`).
- **Linux CI disk `fsync` & cold-import effects (`Intel Xeon 6973P-C`)**: Virtual-disk `fchmod`+`fsync`+`close` dominates large `publish()` calls (**`70.1%`** of `10.0220 ms` at `100,000` rows and **`76.6%`** of `144.6026 ms` at `1,000,000` rows in `auto` mode), and cold Python startup + `import agentbuf` (`82.91 ms` per process) dominates cold file IPC (`93.0%–99.4%` at `100–100,000` rows, where resident workers run **14.7×–238.5×** faster).

---

## 1. Wheel Residency (`wheel-residency/`, `AMD EPYC 9V45`)

Collected across 10 trials (5 `first` + 5 `repeat`, pinned to CPU `0` via `taskset -c 0`, after one unmeasured warmup run) using the pure standard-library `agentbuf` wheel (`0.1.0rc2.dev0`). Full details in [wheel-residency/stability.md](wheel-residency/stability.md).

| Mode | Rows | Payload B | Ref B | Pack ms | Verify ms | Sum ms | Expand ms | Peak RSS MiB | Resident / Total Pages |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `small` | 100 | 1,740 | 205 | 0.150 | 0.075 | 0.024 | 0.010 | 46.0 | — |
| `limit` | 493,445 | 8,388,605 | 208 | 115.252 | 4.137 | 18.452 | 50.977 | 112.9 | — |
| `file` | 1,000,000 | 17,000,040 | 222 | 347.410 | — | — | — | 46.0 | — |
| `cold` | 1,000,000 | 17,000,040 | 222 | — | 48.998 | 37.696 | 100.231 | 197.5 | `0 / 4,151` |
| `warm` | 1,000,000 | 17,000,040 | 222 | — | 8.545 | 37.294 | 100.661 | 197.4 | `4,151 / 4,151` |

- Maximum `|first vs repeat|` drift: `12.23%`; maximum pooled IQR: `15.90%`; `0` jitter warnings.

---

## 2. Cross-Format In-Memory & Handoff Benchmarks (`cross-format/`, `AMD EPYC 9V45`)

Collected across 10 trials per cell (`first` 5 rounds + `repeat` 5 rounds) in isolated `pure` and `auto-native` (`agentbuf-native`, compiled with `Ubuntu clang 21.1.8`) virtual environments (`msgpack 1.2.4`, `protobuf 7.37.1`, `pyarrow 26.0.1`, `numpy 2.5.5`). Competitor figures in the tables below come from the `native` 10-round series; full pure and native data are in [combined-binary.csv](combined-binary.csv) and [combined-handoff.csv](combined-handoff.csv).

### 2.1 In-Memory Stage Breakdown on 100,000 Small Integers (`binary.py`)

| Implementation | Payload B | Ref B | Pack ms | Verify ms | Sum ms | Verify + sum ms | Pack through sum ms | Expand ms | Peak RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf (Pure Python) | 1,700,040 | 208 | 15.861 | 0.887 | 3.747 | 4.640 | **20.499** | 10.897 | 61.0 |
| AgentBuf (Auto Native) | 1,700,040 | 208 | 4.957 | 0.850 | 0.657 | 1.512 | **6.453** | 10.480 | 62.6 |
| `struct` | 1,700,000 | 208 | 43.224 | 0.819 | 2.516 | 3.335 | 46.563 | 9.365 | 59.3 |
| MessagePack | 1,184,805 | 208 | 37.911 | 40.661 | 1.460 | 42.106 | 79.836 | 0.163 | 60.5 |
| Protobuf | 961,616 | 208 | 46.259 | 4.341 | 1.083 | 5.445 | 51.642 | 10.381 | 68.6 |
| Arrow IPC | 1,700,576 | 208 | 46.823 | 0.955 | 0.075 | 1.035 | 47.854 | 9.333 | 166.0 |

### 2.2 In-Memory Total Time Across Scales and Distributions (Pack through Sum, ms)

| Workload | AgentBuf (Pure) | AgentBuf (Auto Native) | `struct` | MessagePack | Protobuf | Arrow IPC |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 small ints | 0.114 | 0.110 | **0.073** | 0.106 | 0.097 | 0.344 |
| 1,000 small ints | **0.282** | **0.282** | 0.432 | 0.755 | 0.501 | 0.721 |
| 10,000 small ints | **2.331** | 2.334 | 4.398 | 7.968 | 5.268 | 5.964 |
| 100,000 small ints | 20.499 | **6.453** | 46.563 | 79.836 | 51.642 | 47.854 |
| 100,000 mixed floats | 39.560 | **8.326** | 55.870 | 91.668 | 61.001 | 57.135 |
| 100,000 large ints | 21.006 | **7.131** | 48.096 | 84.854 | 56.959 | 50.565 |

### 2.3 Two-Process File Handoff Wall Time Across Scales (`handoff.py`, ms)

| Implementation | 100 rows | 10,000 rows | 100,000 rows | 1,000,000 rows |
| --- | ---: | ---: | ---: | ---: |
| AgentBuf (Pure Python) | 164.90 | 169.44 | 204.73 | 636.75 |
| AgentBuf (Auto Native) | 165.39 | 167.80 | 187.67 | **408.81** |
| JSON objects | **81.81** | 104.15 | 306.71 | 2,373.74 |
| JSON rows | 82.47 | **94.47** | 206.89 | 1,428.05 |
| MessagePack | 85.62 | 96.29 | **184.41** | 1,147.19 |
| Arrow IPC | 504.13 | 512.72 | 567.51 | 1,148.33 |

### 2.4 1,000,000-Row Handoff Stage Breakdown, Byte Sizes, and Peak Process RSS

| Implementation | File B | Pipe ref B | Publish ms | Verify ms | Single sum ms | Pair sum ms | Wall ms | Producer RSS MiB | Consumer RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf (Pure Python) | 17,000,040 | 222 | 357.45 | 8.95 | 35.875 | 69.423 | 636.75 | 125.6 | 125.6 |
| AgentBuf (Auto Native) | 17,000,040 | 222 | **215.40** | 10.19 | 6.597 | 11.710 | **408.81** | 125.7 | 125.7 |
| JSON objects | 51,670,001 | 222 | 1,226.43 | 925.13 | 26.446 | 51.133 | 2,373.74 | 125.7 | 379.9 |
| JSON rows | 22,670,001 | 222 | 668.44 | 572.94 | 19.344 | 39.928 | 1,428.05 | 125.7 | 232.3 |
| MessagePack | 11,848,005 | 222 | 552.64 | 411.75 | 19.572 | 37.323 | 1,147.19 | 125.7 | 193.3 |
| Arrow IPC | 17,035,712 | 222 | 625.60 | **9.45** | **0.261** | **0.272** | 1,148.33 | 125.7 | 127.8 |

- At `100`–`10,000` rows in cold subprocess handoffs, Linux Python startup + `agentbuf` module import overhead puts AgentBuf wall time (`164.90–169.44 ms`) above `json_rows`/`msgpack` (`82.47–96.29 ms`) and below `pyarrow` import (`504.13–512.72 ms`); at `1,000,000` rows, `agentbuf-native` accelerates both `publish()` (`215.40 ms` vs. `357.45 ms` pure) and `mmap` column scanning (`6.597 ms` single / `11.710 ms` pair vs. `35.875 ms` / `69.423 ms` pure, **5.4×–5.9×** faster).
- [cross-format/stability.md](cross-format/stability.md) records `25` CI runner jitter warnings (mostly tiny `100–1,000`-row samples and Arrow IPC `publish_ms` variance; max binary drift `24.86%`, max handoff drift `37.07%`, `steal_pct=0.0%`).

---

## 3. Agent & System Ablations (`ablation/`, `Intel Xeon 6973P-C`)

Executed with CPU pinning (`taskset -c 0`), `rounds=5`, `warmup_rounds=1`, `concurrency_rounds=3`, and `steal_pct=0.0%`. Context footprint (`207–222 B` ref, `99.900%–99.999%` reduction vs. CSV, `99.960%–100.000%` vs. JSON objects) and 24-case anomaly interception (**`24/24` `100.0%`** AgentBuf vs. `3/16` `18.8%` CSV, `2/16` `12.5%` JSON, `2/8` `25.0%` naive ref-JSON) match the deterministic protocol behavior.

### 3.1 Local Tool Pipeline Latency (100,000 Rows: Serialize + Parse/Verify + `elapsed` Sum)

| Mode | Wire / Context B | Native Env Total ms (IQR%) | Pure Env Total ms (IQR%) |
| --- | ---: | ---: | ---: |
| `inline_csv` | 2,067,021 | 110.585 (0.88%) | 111.729 (0.92%) |
| `inline_json_objects` | 5,167,001 | 105.664 (2.71%) | 103.791 (0.94%) |
| `inline_json_rows` | 2,267,001 | 39.660 (1.89%) | 39.522 (2.06%) |
| `agentbuf_buffer` | 1,700,248 | **7.976** (1.02%) | **22.577** (0.47%) |
| `agentbuf_file` | 216 (ref only) | **17.292** (3.86%) | **31.048** (3.29%) |

- On `1,000`-row `agentbuf_file` in `agent-ablation-pure`, an Azure virtual-disk `fsync` tail outlier raised `total_p90_ms` to `262.451 ms` (`IQR=1440.38%`, median `2.010 ms`).

### 3.2 `publish()` and Verification Stage Breakdown (`micro_ablation.py`, `depth=2`)

| Mode / Workload | `pack_rows` ms | `encode` ms | `sha256` ms | `publish` ms | Encode / SHA-256 / Write / `fsync` / `link` % | `read_buffer` ms (`float_finite` ms) | `open` Warm / Cold ms |
| --- | ---: | ---: | ---: | ---: | --- | --- | ---: |
| `auto` `small` 100 | 0.0379 | 0.0170 | 0.0016 | 0.7097 | 2.4 / 0.2 / 3.2 / 121.1 / 3.1 | 0.0289 (0.0002) | 0.0686 / 0.2785 |
| `auto` `small` 10,000 | 1.8720 | 1.5184 | 0.0952 | 2.3999 | **63.3** / 4.0 / 2.9 / 32.3 / 1.0 | 0.1242 (0.0002) | 0.1699 / 0.7073 |
| `resident` `small` 10,000 | 0.3251 | 0.2112 | 0.0864 | 1.2332 | 17.1 / 7.0 / 5.9 / **66.2** / 2.0 | 0.1223 (0.0001) | 0.1796 / 0.7175 |
| `pure` `small` 100,000 | 17.0768 | 21.0539 | 0.8697 | 19.8785 | **105.9** / 4.4 / 2.1 / 33.9 / 0.2 | 0.9162 (0.0001) | 1.3358 / 9.5404 |
| `auto` `small` 100,000 | 4.7356 | 2.7107 | 1.0195 | 10.0220 | 27.0 / 10.2 / 4.0 / **70.1** / 0.3 | 0.9230 (0.0001) | 1.3245 / 5.9594 |
| `pure` `mixed` 100,000 | 32.7020 | 37.1759 | 1.2821 | 40.0239 | **92.9** / 3.2 / 1.7 / 22.8 / 0.1 | 4.9371 (**3.8004**) | 5.6332 / 15.2670 |
| `auto` `mixed` 100,000 | 5.9748 | 3.0392 | 1.4037 | 19.8837 | 15.3 / 7.1 / 3.4 / **31.7** / 0.1 | 1.4006 (**0.0878**) | 1.9784 / 11.2510 |
| `auto` `small` 1,000,000 | 50.5301 | 30.4942 | 10.5648 | 144.6026 | 21.1 / 7.3 / 3.1 / **76.6** / 0.0 | 10.9513 (0.0003) | 14.1393 / 62.2824 |

- Stage percentages are computed from independent stage medians (`stage_median / publish_total_median * 100`), so individual disk-`fsync` or encode medians can exceed `100%` of the separately measured `publish_total_ms` median (`121.1%` at `100` rows, `105.9%` at `pure` `100,000` rows).
- On `100,000` `mixed` rows, `agentbuf-native` reduces float verification (`verify_float_finite_ms`) by **43.3×** (`3.8004 ms` → `0.0878 ms`). On `1,000,000` `small` rows (`auto`), `query_column` takes `9.1215 ms` (vs. `40.4225 ms` `pure`) and `query_expand` takes `86.4599 ms`.

### 3.3 Cold Subprocess Startup vs. Resident IPC & Concurrency (`auto`)

| Rows | Cold File IPC Wall ms | Cold Startup + Pipe Share | Resident File IPC Wall ms | Resident Speedup |
| ---: | ---: | ---: | ---: | ---: |
| 100 | 257.590 | **99.4%** | **1.080** | **238.5×** |
| 10,000 | 262.758 | **98.4%** | **2.167** | **121.3×** |
| 100,000 | 279.595 | **93.0%** | **19.016** | **14.7×** |
| 1,000,000 | 496.369 | **53.7%** | **252.614** | **2.0×** |

- Bare Python spawn takes **`8.03 ms`** and `python + import agentbuf` takes **`82.91 ms`** per cold process (`auto`).
- In 16-way `1,000,000`-row broadcast fanout on the 2-vCPU runner (`auto`), resident worker processes finish in **`228.38 ms`** (`70.1M rows/s`), vs. **`262.05 ms`** (`61.1M rows/s`) for threads and **`2,475.55 ms`** (`6.5M rows/s`) for cold subprocesses (in `pure` mode: `762.30 ms` resident processes vs. `775.10 ms` threads vs. `2,941.77 ms` cold processes).

---

## 4. Audit and Reproduction

Verify all checksums, wheel residency invariants, `compare.py` / `audit_handoff.py` invariants, pooled CSVs, ablation summaries, and jitter telemetry using only the Python standard library:

```sh
uv --no-cache run --no-project python -B -m unittest benchmarks/test_linux_ci_report.py -v
uv --no-cache run --no-project python -B benchmarks/audit_release.py benchmarks/reports/agbuf001-linux-ci/wheel-residency
```

Peak process RSS is recorded in bytes (`KiB * 1024` on Linux) in CSV/JSON files and reported in `MiB` (`bytes / 1048576`) in tables above. Message reference bytes (`~204–230 B`) and payload/file bytes (`1,740 B–17,000,040 B`) are tracked separately. Model tokens and external network traffic were not measured. Wheel path prefixes in `cross-format/environment.txt` and `ablation/environment.txt` were normalized to `$RUNNER_TEMP/wheels/` for repository release hygiene (`scripts/check_release.py`).
