# M5.2 Cross-Format Re-Benchmark (Pure Python & `agentbuf-native`)

English · [简体中文](README.zh-CN.md) · [Checksums](SHA256SUMS) · [Pooled in-memory CSV](combined-binary.csv) · [Pooled handoff CSV](combined-handoff.csv)

**Re-ran the unmodified [binary.py](../../binary.py) and [handoff.py](../../handoff.py) cross-format suites against the latest M5.2 code (`0.1.0rc2.dev0`, revision `342d93e`), collecting 10 independent subprocess trials per cell (two 5-round series each).**

- **In-memory 100,000 small integers** (pack + verify + single-column sum): AgentBuf pure Python dropped from `21.31 ms` (M2.1) to **`15.30 ms`**; with optional `agentbuf-native` (auto-dispatch) it dropped to **`9.34 ms`**, ahead of `struct` (`38.02 ms`), Arrow IPC (`38.62 ms`), Protobuf (`42.67 ms`), and MessagePack (`70.66 ms`).
- **Two-process 1,000,000-row file handoff** (end-to-end process launch through exit): AgentBuf pure Python dropped from `492.14 ms` (M3) to **`407.42 ms`**; with `agentbuf-native` (auto-dispatch) it dropped to **`304.87 ms`** (`83.26 ms` publish), ahead of Arrow IPC (`647.18 ms`), MessagePack (`874.12 ms`), JSON rows (`1,049.45 ms`), and JSON objects (`1,612.36 ms`).

2026-12-21 (Shanghai) · Apple M4 Pro · macOS 27.3 arm64 · CPython 3.14.3 · AC power · dependencies: `msgpack 1.2.4`, `protobuf 7.37.1`, `pyarrow 26.0.1`, `numpy 2.5.5`. Measured using the pure Python wheel (`188343152e06101257755c5304f3fb84feec450a609af5b08305ed0d3a3fd010` at capture, identical `src/agentbuf/` tree) and optional `agentbuf-native` wheel (`b72350fc0795601897448e374ba3fcd6245eefb531c71c4f4cf7bdcc42f64c70`).

## 1. In-Memory Cross-Format Benchmark (`binary.py`)

Collected across 10 rounds in a pure-wheel environment ([first](binary-pure/first/) / [repeat](binary-pure/repeat/)) and 10 rounds in an environment with `agentbuf-native` installed ([first](binary-native/first/) / [repeat](binary-native/repeat/)). Under default auto-dispatch (`NATIVE_THRESHOLD = 16,384`), batches of `<= 16,384` rows stay on pure Python to avoid short-process `dlopen` latency and larger batches automatically dispatch to C++23. Competitor figures in the tables below come from the `native` 10-round series (the `pure` series agrees within ~1.5%; both full series appear in [combined-binary.csv](combined-binary.csv)).

### Stage Breakdown on 100,000 Small Integers

| Implementation | Payload B | Ref B | Pack ms | Verify ms | Sum ms | Verify + sum ms | Pack through sum ms | Expand ms | Peak RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf (Pure Python) | 1,700,095 | 237 | 9.386 | 0.575 | 5.297 | 5.889 | **15.301** | 4.592 | 63.3 |
| AgentBuf (Auto Native) | 1,700,095 | 237 | 3.519 | 0.592 | 5.218 | 5.817 | **9.343** | 4.823 | 63.9 |
| `struct` | 1,700,000 | 235 | 35.157 | 0.536 | 2.315 | 2.851 | 38.015 | 4.532 | 67.1 |
| MessagePack | 1,184,805 | 236 | 34.906 | 34.268 | 1.714 | 35.923 | 70.658 | 0.178 | 61.6 |
| Protobuf | 961,616 | 236 | 38.020 | 3.629 | 1.032 | 4.667 | 42.670 | 6.083 | 85.2 |
| Arrow IPC | 1,700,576 | 234 | 37.958 | 0.605 | 0.042 | 0.655 | 38.624 | 4.393 | 109.8 |

### Total Time Across Scales and Distributions (Pack through Sum, ms)

| Workload | AgentBuf (Pure) | AgentBuf (Auto Native) | `struct` | MessagePack | Protobuf | Arrow IPC |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 small ints | 0.063 | 0.062 | **0.056** | 0.092 | 0.089 | 0.194 |
| 1,000 small ints | **0.184** | 0.191 | 0.404 | 0.679 | 0.431 | 0.550 |
| 10,000 small ints | **1.585** | 1.604 | 3.786 | 7.161 | 4.705 | 4.832 |
| 100,000 small ints | 15.301 | **9.343** | 38.015 | 70.658 | 42.670 | 38.624 |
| 100,000 mixed floats | 35.712 | **13.221** | 44.390 | 78.875 | 49.261 | 43.684 |
| 100,000 large ints | 16.011 | **9.576** | 39.199 | 73.752 | 45.189 | 39.965 |

- On 100,000 `mixed` rows (including a `d` float64 column), AgentBuf pure Python packs in `26.470 ms` and auto-native drops packing to **`3.967 ms`** (which includes first-time lazy `dlopen` inside the batch call; in resident workers calling `agentbuf.preload()`, the [M5.2 report](../m5.2/README.md) measured `3.337 ms` for `mixed` and `2.954 ms` for `small`).
- When repeatedly aggregating an already-encoded columnar batch, Arrow IPC's native `pc.sum` (`0.655 ms` including verification) remains fastest. When starting from Python row tuples, AgentBuf (including optional native acceleration) achieves the lowest end-to-end time from `1,000` through `100,000` rows across integer and mixed float workloads.
- Combined payload + reference sizes are unchanged: `1,700,332 B` for 100k `small`/`large` and `2,500,376 B` for 100k `mixed`.

## 2. Two-Process File Handoff Cross-Format Benchmark (`handoff.py`)

Collected across 10 rounds in the pure-wheel environment ([first](handoff-pure/first/) / [repeat](handoff-pure/repeat/)) and 10 rounds in the `agentbuf-native` auto-dispatch environment ([first](handoff-native/first/) / [repeat](handoff-native/repeat/)) (200 fresh process pairs per suite). Competitor figures below are from the `native` 10-round series (full data in [combined-handoff.csv](combined-handoff.csv)).

### End-to-End Wall Time Across Scales (Process Launch through Exit, ms)

| Implementation | 100 rows | 10,000 rows | 100,000 rows | 1,000,000 rows |
| --- | ---: | ---: | ---: | ---: |
| AgentBuf (Pure Python) | 49.83 | 53.05 | 91.30 | 407.42 |
| AgentBuf (Auto Native) | 48.14 | 53.08 | **81.43** | **304.87** |
| JSON objects | **31.80** | 48.71 | 190.28 | 1,612.36 |
| JSON rows | 32.45 | 42.92 | 133.75 | 1,049.45 |
| MessagePack | 34.67 | **42.68** | 118.70 | 874.12 |
| Arrow IPC | 194.76 | 200.44 | 242.66 | 647.18 |

### 1,000,000-Row Stage Breakdown, Byte Sizes, and Peak Process RSS

| Implementation | File B | Pipe ref B | Publish ms | Verify ms | Single sum ms | Pair sum ms | Wall ms | Producer RSS MiB | Consumer RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf (Pure Python) | 17,000,095 | 264 | 189.01 | 12.59 | 53.890 | 105.544 | 407.42 | 27.3 | 43.3 |
| AgentBuf (Auto Native) | 17,000,095 | 264 | **83.26** | 11.17 | 53.624 | 106.017 | **304.87** | 27.5 | 43.4 |
| JSON objects | 51,670,001 | 268 | 748.10 | 745.29 | 20.707 | 40.010 | 1,612.36 | 29.2 | 382.9 |
| JSON rows | 22,670,001 | 265 | 474.74 | 465.71 | 16.632 | 33.788 | 1,049.45 | 26.1 | 235.2 |
| MessagePack | 11,848,005 | 263 | 431.94 | 340.40 | 16.608 | 32.357 | 874.12 | 26.4 | 196.5 |
| Arrow IPC | 17,035,712 | 261 | 440.70 | **6.40** | **0.197** | **0.178** | 647.18 | 70.8 | 84.2 |

- At 100 and 10,000 rows, process startup and import overhead dominate wall time, giving JSON row arrays and MessagePack lower total latency. From 100,000 rows upward, AgentBuf is fastest end-to-end in both pure Python and auto-native modes.
- At 1,000,000 rows, AgentBuf's read-only `mmap` projection keeps consumer peak RSS at `43.3–43.4 MiB`, compared with `382.9 MiB` when materializing JSON object lists.
- Files are read immediately after publication with OS page caches uncontrolled. Physical disk I/O, network traffic, and model tokens were unmeasured.

## 3. Audit and Reproduction

Run the benchmark audit suite from the repository root using only the Python standard library to verify all archive checksums, `compare.py` invariants, all handoff pairs, and recomputed pooled medians:

```sh
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
```

Audit each individual series directly:

```sh
for d in binary-pure/first binary-pure/repeat binary-native/first binary-native/repeat; do
  uv --no-cache run --no-project python -B benchmarks/compare.py "benchmarks/reports/m5.2-cross-format/$d"
done
for d in handoff-pure/first handoff-pure/repeat handoff-native/first handoff-native/repeat; do
  uv --no-cache run --no-project python -B benchmarks/audit_handoff.py "benchmarks/reports/m5.2-cross-format/$d"
done
```
