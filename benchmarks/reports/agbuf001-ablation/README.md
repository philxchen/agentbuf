# AGBUF001 Agent & System Ablation Report

English · [简体中文](README.zh-CN.md) · [Checksums](SHA256SUMS) · [Stability Summary](stability.md)

**Executed [agent_ablation.py](../../agent_ablation.py) (offline mode in isolated `pure` and `auto-native` wheel environments) and [micro_ablation.py](../../micro_ablation.py) (`pure`, `auto`, and `resident` wheel environments) against canonical `AGBUF001` (`version: 1`, 40-byte header, 5-key JSON reference).**

- **Context footprint reduction**: At `10,000–1,000,000` rows (4-column timing table), passing a `207–222 B` AgentBuf `Reference` instead of inline text cuts context payload bytes by **`99.900%–99.999%`** vs. CSV (`206,721 B–20,670,021 B`) and **`99.960%–100.000%`** vs. JSON objects (`516,701 B–51,670,001 B`).
- **Adversarial & anomaly interception**: Across 24 vectors, AgentBuf intercepts **`24/24` (`100.0%`)**, compared with **`3/16` (`18.8%`)** for naive inline CSV and **`2/16` (`12.5%`)** for naive inline JSON on data/schema/value/parsing vectors, and **`2/8` (`25.0%`)** for naive pass-by-reference JSON on POSIX path/limit/API vectors.
- **Real system bottlenecks**:
  - In pure Python (`100,000` rows), packing dominates `publish()` (**`94.1%`–`95.7%`**), and Python float finiteness checks dominate in-memory `mixed` verification (`3.0305 ms` out of `3.9191 ms`).
  - With `agentbuf-native` (`auto`), C++23 `pack_seq` + `all_finite_doubles` cut `100,000`-row `mixed` float verification by **112×** (`3.0305 ms` → `0.0271 ms`), leaving **`encode` (`45.9%–67.6%`)** and **SHA-256 (`17.9%–23.0%`)** as the main large-batch costs; at `100` rows, POSIX metadata (`os.link`+`unlink` `59.4%`, `fchmod`+`fsync`+`close` `15.0%`, `open`+`write` `15.6%`) dominates `publish()`.
  - Across cold two-process IPC (`100`–`100,000` rows, `auto` file handoff), Python startup + import + pipe framing accounts for **`78.4%–98.0%`** of wall time (`66.97–83.636 ms` cold vs. `1.098–13.905 ms` resident, **6.0×–61.0×** faster in persistent workers).

2026-12-21 (Shanghai) · Apple M4 Pro · macOS 27.3 arm64 · CPython 3.14.3 · Apple clang 21.0.0 (`clang-2100.5.3.3`) · `rounds=5`, `warmup_rounds=1`, `concurrency_rounds=3`, `page_size_B=16384`. `tiktoken` was not installed (`tokenizer: null`), and `--mode llm` was not run (requires external API credentials).

## 1. Agent Pipeline Ablation (`agent_ablation.py --mode offline`)

Full data in [agent-ablation-pure/offline_summary.json](agent-ablation-pure/offline_summary.json) and [agent-ablation-native/offline_summary.json](agent-ablation-native/offline_summary.json).

### Context Footprint (4-Column `BASE_SCHEMA`)

| Rows | Inline CSV B (lexemes) | Inline JSON rows B (lexemes) | Inline JSON objects B | AgentBuf Ref B (lexemes) | AgentBuf Payload B | Ref Reduction vs. CSV / JSON objects |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 191 (77) | 191 (101) | 481 | 204 (90) | 210 | -6.806% / 57.588% |
| 100 | 1,901 (707) | 2,081 (1,001) | 4,981 | 205 (90) | 1,740 | 89.216% / 95.884% |
| 1,000 | 20,691 (7,007) | 22,671 (10,001) | 51,671 | 206 (90) | 17,040 | 99.004% / 99.601% |
| 10,000 | 206,721 (70,007) | 226,701 (100,001) | 516,701 | 207 (90) | 170,040 | **99.900% / 99.960%** |
| 100,000 | 2,067,021 (700,007) | 2,267,001 (1,000,001) | 5,167,001 | 208 (90) | 1,700,040 | **99.990% / 99.996%** |
| 1,000,000 | 20,670,021 (—) | 22,670,001 (—) | 51,670,001 | 222 (95) | 17,000,040 | **99.999% / 100.000%** |

### Adversarial & Anomaly Interception (24 Cases)

| Vector Set | Naive Inline CSV | Naive Inline JSON | Naive Ref-JSON | AgentBuf (`AGBUF001`) |
| --- | ---: | ---: | ---: | ---: |
| Data / schema / value / parsing (16 cases) | 3/16 (`18.8%`) | 2/16 (`12.5%`) | — | **16/16 (`100.0%`)** |
| POSIX path / limits / API contract (8 cases) | — | — | 2/8 (`25.0%`, 1 FIFO block) | **8/8 (`100.0%`)** |
| All vectors (24 cases) | — | — | — | **24/24 (`100.0%`)** |

### Local Tool Pipeline Latency (100,000 Rows: Serialize + Parse/Verify + `elapsed` Sum)

| Mode | Wire / Context B | Native Env Total ms (IQR%) | Pure Env Total ms (IQR%) |
| --- | ---: | ---: | ---: |
| `inline_csv` | 2,067,021 | 76.524 (1.19%) | 78.270 (1.44%) |
| `inline_json_objects` | 5,167,001 | 68.734 (0.16%) | 69.782 (1.08%) |
| `inline_json_rows` | 2,267,001 | 27.647 (3.08%) | 28.028 (2.32%) |
| `agentbuf_buffer` | 1,700,248 | **4.750** (0.14%) | **16.754** (2.19%) |
| `agentbuf_file` | 216 (ref only) | **10.941** (8.77%) | **22.571** (1.66%) |

## 2. System Micro-Ablation (`micro_ablation.py`)

Full raw samples and median tables in [micro-ablation/summary.json](micro-ablation/summary.json) and [micro-ablation/raw.json](micro-ablation/raw.json).

### `publish()` and Verification Stage Breakdown (`depth=2`)

| Mode / Workload | `pack_rows` ms | `encode` ms | `sha256` ms | `publish` ms | Encode / SHA-256 / Write / `fsync` / `link` % | `read_buffer` ms (`float_finite` ms) | `open` Warm / Cold ms |
| --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| `auto` `small` 100 | 0.0245 | 0.0116 | 0.0013 | 0.5218 | 2.2 / 0.2 / 15.6 / 15.0 / **59.4** | 0.0195 (0.0002) | 0.0708 / 0.2783 |
| `auto` `small` 10,000 | 1.1590 | 1.1013 | 0.0572 | 1.8144 | **60.7** / 3.2 / 4.8 / 6.8 / 17.3 | 0.0797 (0.0001) | 0.1502 / 0.5938 |
| `resident` `small` 10,000 | 0.2086 | 0.1394 | 0.0558 | 0.8327 | 16.7 / 6.7 / 11.6 / 13.6 / **38.8** | 0.0700 (0.0000) | 0.1426 / 0.5610 |
| `pure` `small` 100,000 | 11.8381 | 12.1252 | 0.5322 | 12.8851 | **94.1** / 4.1 / 1.5 / 2.8 / 2.6 | 0.5778 (0.0001) | 0.7899 / 2.7740 |
| `auto` `small` 100,000 | 2.0116 | 1.5191 | 0.5477 | 3.0667 | **49.5** / 17.9 / 6.1 / 11.4 / 10.9 | 0.5415 (0.0001) | 0.7886 / 3.4802 |
| `pure` `mixed` 100,000 | 25.3268 | 25.5894 | 0.8190 | 26.7294 | **95.7** / 3.1 / 0.9 / 1.6 / 1.3 | 3.9191 (**3.0305**) | 4.1851 / 7.8947 |
| `auto` `mixed` 100,000 | 2.4422 | 1.6180 | 0.7981 | 3.5257 | **45.9** / 22.6 / 6.8 / 14.9 / 9.4 | 0.8280 (**0.0271**) | 1.0833 / 4.5481 |
| `auto` `small` 1,000,000 | 20.9010 | 15.3833 | 5.2361 | 22.7650 | **67.6** / 23.0 / 9.8 / 1.2 / 1.4 | 5.2620 (0.0001) | 5.9278 / 29.8353 |

- Generator inputs (`pack_rows_generator_ms`) cost **`7.1175 ms`** vs. **`2.0116 ms`** for `list` inputs (`auto`, `100,000` `small`), reflecting Python generator + `PyIter_Next` overhead over `pack_seq`.
- On `1,000,000` `small` rows (`auto`), streaming `query_column` takes **`6.7184 ms`** (vs. `34.7565 ms` in `pure`), vs. `31.6457 ms` for full `to_list` expansion. Cold page-cache `open_verified` (`0` of `1,038` 16-KiB pages resident) takes **`29.8353 ms`** vs. **`5.9278 ms`** warm.

### Cold Subprocess Startup vs. Resident IPC & Concurrency (`auto`)

| Rows | Cold File IPC Wall ms | Cold Startup + Pipe Share | Resident File IPC Wall ms | Resident Speedup |
| ---: | ---: | ---: | ---: | ---: |
| 100 | 66.970 | **98.0%** | **1.098** | **61.0×** |
| 10,000 | 69.414 | **95.3%** | **1.592** | **43.6×** |
| 100,000 | 83.636 | **78.4%** | **13.905** | **6.0×** |
| 1,000,000 | 159.667 | **41.8%** | **88.659** | **1.8×** |

- Bare Python spawn takes **`13.08 ms`** and `python + import agentbuf` takes **`31.70 ms`** per cold process (`auto`).
- In 16-way `1,000,000`-row broadcast fanout (`auto`), resident worker processes finish in **`24.23 ms`** (`660.3M rows/s`), compared with **`124.13 ms`** (`128.9M rows/s`) for GIL-bound threads and **`141.37 ms`** (`113.2M rows/s`) for cold subprocesses (and in `pure` mode, **`77.36 ms`** resident processes vs. **`568.45 ms`** threads).

## 3. Audit and Reproduction

```sh
uv --no-cache run --no-project python -B -m unittest benchmarks/test_ablation_report.py -v
uv --no-cache run --no-project python -B benchmarks/audit_jitter.py --ablation-dir benchmarks/reports/agbuf001-ablation
```

Peak process RSS is recorded in bytes (`ru_maxrss` on macOS, `KiB * 1024` on Linux) in raw files and converted to `MiB` (`bytes / 1048576`) in summaries. Message reference bytes (`~204–222 B`) and payload/file bytes (`210 B–17,000,040 B`) are tracked separately.
