# AGBUF001 Cross-Format Re-Benchmark (Pure Python & `agentbuf-native`)

English · [简体中文](README.zh-CN.md) · [Checksums](SHA256SUMS) · [Pooled in-memory CSV](combined-binary.csv) · [Pooled handoff CSV](combined-handoff.csv)

**Re-ran the updated [binary.py](../../binary.py) and [handoff.py](../../handoff.py) cross-format suites against the canonical `AGBUF001` wire format (`version: 1`, 40-byte fixed header, 5-key JSON reference, minimized TCB), collecting 10 independent subprocess trials per cell (two 5-round series each).**

- **In-memory 100,000 small integers** (pack + verify + single-column sum): AgentBuf pure Python finished in **`18.295 ms`** and with `agentbuf-native` (auto-dispatch) finished in **`9.489 ms`**, ahead of `struct` (`38.864 ms`), Arrow IPC (`40.124 ms`), Protobuf (`44.174 ms`), and MessagePack (`71.321 ms`).
- **Two-process 1,000,000-row file handoff** (end-to-end process launch through exit): AgentBuf pure Python finished in **`414.74 ms`** and with `agentbuf-native` (auto-dispatch) finished in **`310.47 ms`** (`87.42 ms` publish), ahead of Arrow IPC (`660.95 ms`), MessagePack (`900.40 ms`), JSON rows (`1,067.96 ms`), and JSON objects (`1,624.11 ms`).

2026-12-21 (Shanghai) · Apple M4 Pro · macOS 27.3 arm64 · CPython 3.14.3 · dependencies: `msgpack 1.2.4`, `protobuf 7.37.1`, `pyarrow 26.0.1`, `numpy 2.5.5`. All adapters emit 5-key `version: 1` JSON references (no `ref_version`/`format`/`nbytes` fields).

## 1. In-Memory Cross-Format Benchmark (`binary.py`)

Collected across 10 rounds in a pure-wheel environment ([first](binary-pure/first/) / [repeat](binary-pure/repeat/)) and 10 rounds in an environment with `agentbuf-native` installed ([first](binary-native/first/) / [repeat](binary-native/repeat/)). Under default auto-dispatch (`NATIVE_THRESHOLD = 16,384`), batches of `<= 16,384` rows stay on pure Python to avoid short-process `dlopen` latency and larger batches automatically dispatch to C++23. Competitor figures in the tables below come from the `native` 10-round series (full data in [combined-binary.csv](combined-binary.csv)).

### Stage Breakdown on 100,000 Small Integers

| Implementation | Payload B | Ref B | Pack ms | Verify ms | Sum ms | Verify + sum ms | Pack through sum ms | Expand ms | Peak RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf (Pure Python) | 1,700,040 | 208 | 12.456 | 0.571 | 5.280 | 5.860 | **18.295** | 5.195 | 62.8 |
| AgentBuf (Auto Native) | 1,700,040 | 208 | 3.585 | 0.573 | 5.430 | 5.994 | **9.489** | 5.260 | 63.2 |
| `struct` | 1,700,000 | 208 | 35.940 | 0.555 | 2.352 | 2.924 | 38.864 | 4.903 | 67.2 |
| MessagePack | 1,184,805 | 208 | 34.603 | 34.961 | 1.735 | 36.682 | 71.321 | 0.216 | 61.7 |
| Protobuf | 961,616 | 208 | 39.436 | 3.665 | 1.043 | 4.707 | 44.174 | 6.065 | 85.3 |
| Arrow IPC | 1,700,576 | 208 | 39.452 | 0.638 | 0.052 | 0.689 | 40.124 | 4.502 | 109.9 |

### Total Time Across Scales and Distributions (Pack through Sum, ms)

| Workload | AgentBuf (Pure) | AgentBuf (Auto Native) | `struct` | MessagePack | Protobuf | Arrow IPC |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 small ints | 0.101 | 0.092 | **0.067** | 0.103 | 0.088 | 0.232 |
| 1,000 small ints | 0.276 | **0.256** | 0.403 | 0.705 | 0.456 | 0.554 |
| 10,000 small ints | 2.001 | **1.910** | 3.895 | 7.388 | 4.693 | 5.008 |
| 100,000 small ints | 18.295 | **9.489** | 38.864 | 71.321 | 44.174 | 40.124 |
| 100,000 mixed floats | 35.439 | **13.821** | 45.315 | 79.352 | 50.882 | 44.997 |
| 100,000 large ints | 19.032 | **10.214** | 40.120 | 75.101 | 47.264 | 40.947 |

- On 100,000 `mixed` rows (including a `d` float64 column), AgentBuf pure Python packs in `26.308 ms` and auto-native drops packing to **`4.463 ms`** (including first-time lazy `dlopen` inside the batch call).
- Combined payload + reference sizes are `1,700,248 B` for 100k `small`/`large` and `2,500,270 B` for 100k `mixed`.

## 2. Two-Process File Handoff Cross-Format Benchmark (`handoff.py`)

Collected across 10 rounds in the pure-wheel environment ([first](handoff-pure/first/) / [repeat](handoff-pure/repeat/)) and 10 rounds in the `agentbuf-native` auto-dispatch environment ([first](handoff-native/first/) / [repeat](handoff-native/repeat/)) (200 fresh process pairs per suite). Competitor figures below are from the `native` 10-round series (full data in [combined-handoff.csv](combined-handoff.csv)).

### End-to-End Wall Time Across Scales (Process Launch through Exit, ms)

| Implementation | 100 rows | 10,000 rows | 100,000 rows | 1,000,000 rows |
| --- | ---: | ---: | ---: | ---: |
| AgentBuf (Pure Python) | 52.04 | 55.28 | 94.20 | 414.74 |
| AgentBuf (Auto Native) | 51.09 | 54.29 | **84.46** | **310.47** |
| JSON objects | **37.13** | 53.27 | 200.23 | 1,624.11 |
| JSON rows | 37.76 | **47.22** | 141.89 | 1,067.96 |
| MessagePack | 39.07 | 47.81 | 126.72 | 900.40 |
| Arrow IPC | 210.46 | 215.94 | 254.71 | 660.95 |

### 1,000,000-Row Stage Breakdown, Byte Sizes, and Peak Process RSS

| Implementation | File B | Pipe ref B | Publish ms | Verify ms | Single sum ms | Pair sum ms | Wall ms | Producer RSS MiB | Consumer RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf (Pure Python) | 17,000,040 | 222 | 192.73 | 11.88 | 54.312 | 105.985 | 414.74 | 26.9 | 43.2 |
| AgentBuf (Auto Native) | 17,000,040 | 222 | **87.42** | 11.76 | 54.369 | 106.072 | **310.47** | 27.1 | 43.2 |
| JSON objects | 51,670,001 | 222 | 759.09 | 745.48 | 21.205 | 40.791 | 1,624.11 | 30.6 | 384.6 |
| JSON rows | 22,670,001 | 222 | 482.63 | 474.15 | 17.078 | 34.816 | 1,067.96 | 27.6 | 236.9 |
| MessagePack | 11,848,005 | 222 | 439.65 | 347.27 | 16.694 | 33.160 | 900.40 | 27.5 | 197.5 |
| Arrow IPC | 17,035,712 | 222 | 447.10 | **6.46** | **0.201** | **0.176** | 660.95 | 70.9 | 84.3 |

- At 1,000,000 rows, AgentBuf's read-only `mmap` projection keeps consumer peak RSS at `43.2 MiB`, compared with `384.6 MiB` when materializing JSON object lists.
- Files are read immediately after publication with OS page caches uncontrolled. Physical disk I/O, network traffic, and model tokens were unmeasured.

## 3. Wire & TCB Context vs. Historical `m5.2-cross-format`

- **Wire format**: Switched from `ISRROW01` (variable `L` + embedded JSON schema, `95 B` header for 4-col `BASE`, `237–264 B` 6/7-key refs with `ref_version`, `format`, and `nbytes`) to `AGBUF001` (fixed `40 B` header `AGBUF001 + schema_sha256`, `208–222 B` 5-key refs with `version: 1` and `path: str | null`).
- **TCB minimization**: Removed `exec()` integer packer codegen, global `id()`/value layout caches, hand-rolled `fast_json`, `make_ref` validation bypass, `_schema_sequence` subclass duck-typing, and `default_budget` shortcuts while preserving `agentbuf-native` 3-tier dispatch (`NATIVE_THRESHOLD = 16,384` / `preload()`) and `Batch._unpack`.
- **Peak RSS**: CSVs record process high-water marks in bytes (`ru_maxrss` on macOS, `KiB * 1024` on Linux); tables report `MiB` (`bytes / 1048576`). Model tokens and physical disk/network I/O were unmeasured.

## 4. Audit and Reproduction

Verify all checksums, `compare.py` invariants, all 400 handoff pairs, and recomputed pooled medians using only the Python standard library:

```sh
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
```

Audit individual series directly:

```sh
for d in binary-pure/first binary-pure/repeat binary-native/first binary-native/repeat; do
  uv --no-cache run --no-project python -B -c "import sys; from pathlib import Path; sys.path.insert(0, 'benchmarks'); import compare; compare.audit(Path('benchmarks/reports/agbuf001-cross-format/$d'))"
done
for d in handoff-pure/first handoff-pure/repeat handoff-native/first handoff-native/repeat; do
  uv --no-cache run --no-project python -B benchmarks/audit_handoff.py "benchmarks/reports/agbuf001-cross-format/$d"
done
```
