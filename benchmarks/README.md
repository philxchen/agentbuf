# AgentBuf Benchmarks

English · [简体中文](README.zh-CN.md)

This directory contains the canonical `AGBUF001` benchmark drivers, standard-library audit tools, jitter diagnostics, and the archived `AGBUF001` reports (`reports/agbuf001-cross-format/`, `reports/agbuf001-ablation/`, and `reports/agbuf001-linux-ci/`).

## Latest Measurements (`AGBUF001` / Minimized TCB)

- **[AGBUF001 Cross-Format Report](reports/agbuf001-cross-format/README.md)** ([pooled in-memory CSV](reports/agbuf001-cross-format/combined-binary.csv), [pooled handoff CSV](reports/agbuf001-cross-format/combined-handoff.csv)): Executed [binary.py](binary.py) and [handoff.py](handoff.py) in isolated wheel environments on Apple M4 Pro (`macOS 27.3` arm64, CPython `3.14.3`, 10 trials per cell) against the canonical `AGBUF001` 40-byte header, 5-key `version: 1` JSON reference, and minimized TCB.
  - **100,000 small integers in memory** (pack + verify + single-column `elapsed` sum): AgentBuf finished in **`18.295 ms`** (pure Python wheel, `1,700,040 B` payload + `208 B` ref, `62.8 MiB` peak RSS) and **`9.489 ms`** (auto `agentbuf-native`, `63.2 MiB` peak RSS), ahead of `struct` (`38.864 ms`), Arrow IPC (`40.124 ms`), Protobuf (`44.174 ms`), and MessagePack (`71.321 ms`).
  - **1,000,000-row two-process file handoff** (launch through exit): AgentBuf finished in **`414.74 ms`** (pure Python, `17,000,040 B` file + `222 B` pipe ref, `43.2 MiB` consumer RSS) and **`310.47 ms`** (auto `agentbuf-native`, `87.42 ms` publish, `43.2 MiB` consumer RSS), ahead of Arrow IPC (`660.95 ms`, `84.3 MiB` RSS), MessagePack (`900.40 ms`, `197.5 MiB` RSS), JSON row arrays (`1,067.96 ms`, `236.9 MiB` RSS), and JSON object arrays (`1,624.11 ms`, `384.6 MiB` RSS).
- **[AGBUF001 Agent & System Ablation Report](reports/agbuf001-ablation/README.md)** ([stability summary](reports/agbuf001-ablation/stability.md)): Executed [agent_ablation.py](agent_ablation.py) (`--mode offline` in isolated `pure` and `native` wheel venvs) and [micro_ablation.py](micro_ablation.py) (`pure`, `auto`, `resident`) on Apple M4 Pro (`macOS 27.3` arm64, CPython `3.14.3`, 5 rounds + 1 warmup).
  - **Context reduction & anomaly interception**: Passing a `207–222 B` AgentBuf `Reference` at `10,000–1,000,000` rows reduces context bytes by **`99.900%–99.999%`** vs. CSV and **`99.960%–100.000%`** vs. JSON objects. Across 24 adversarial vectors, AgentBuf intercepts **`24/24` (`100.0%`)**, vs. **`3/16` (`18.8%`)** naive inline CSV, **`2/16` (`12.5%`)** naive inline JSON, and **`2/8` (`25.0%`)** naive pass-by-reference JSON. On `100,000` local rows (`native` env), `agentbuf_buffer` finishes in **`4.750 ms`** and `agentbuf_file` in **`10.941 ms`** (vs. `68.734 ms` JSON objects and `76.524 ms` CSV).
  - **`publish()` & cold-startup bottlenecks**: On `100,000` `small` rows (`auto`, `3.0667 ms`), `publish()` spends **`49.5%`** encoding (`1.5191 ms`), **`17.9%`** in SHA-256 (`0.5477 ms`), **`11.4%`** in `fchmod`+`fsync`+`close` (`0.3493 ms`), **`10.9%`** in `os.link`+`unlink` (`0.3347 ms`), and **`6.1%`** in write/flush (`0.1862 ms`), vs. **`94.1%`** pure Python encode (`12.8851 ms` total); at `1,000,000` rows (`auto`, `22.7650 ms`), encode is **`67.6%`** and SHA-256 is **`23.0%`** (`fsync` `1.2%`, `link` `1.4%`), whereas at `100` rows (`0.5218 ms`), POSIX metadata (`59.4%` link/unlink, `15.0%` fsync, `15.6%` write) dominates. On `100,000` `mixed` rows, C++23 `all_finite_doubles` cuts float checks from `3.0305 ms` to **`0.0271 ms`** (**112×**). Across cold two-process file IPC (`auto`, `100–100,000` rows), startup + import + pipe overhead takes **`78.4%–98.0%`** of wall time (`66.97–83.636 ms` cold vs. **`1.098–13.905 ms`** resident, **6.0×–61.0×** speedup; `159.667 ms` vs. **`88.659 ms`** at `1,000,000` rows).
- **[AGBUF001 Linux CI Report (Run 50803247757)](reports/agbuf001-linux-ci/README.md)** ([pooled in-memory CSV](reports/agbuf001-linux-ci/combined-binary.csv), [pooled handoff CSV](reports/agbuf001-linux-ci/combined-handoff.csv)): Executed all three `Linux benchmarks` CI jobs on `Linux 7.0.0-1024-azure` (`x86_64`, CPython `3.14.3`, Ubuntu `clang 21.1.8`) at commit `5013ecb`:
  - **Wheel page residency & cross-format (`AMD EPYC 9V45 96-Core Processor`, 10 trials)**: `mincore` verified `0 / 4,151` 4-KiB pages cold (`48.998 ms` verify) vs. `4,151 / 4,151` warm (`8.545 ms` verify) on the `17,000,040 B` file. On `100,000` small ints in memory, AgentBuf finished in **`20.499 ms`** (pure) and **`6.453 ms`** (auto native) vs. `46.563 ms` `struct`, `47.854 ms` Arrow IPC, `51.642 ms` Protobuf, and `79.836 ms` MessagePack. On the `1,000,000`-row two-process file handoff, AgentBuf finished in **`636.75 ms`** (pure) and **`408.81 ms`** (auto native, `215.40 ms` publish, `6.597 ms` single-column `mmap` scan vs. `35.875 ms` pure) vs. `1,147.19 ms` MessagePack, `1,148.33 ms` Arrow IPC, `1,428.05 ms` JSON rows, and `2,373.74 ms` JSON objects.
  - **Agent & system ablation (`Intel Xeon 6973P-C`, `taskset -c 0`)**: On `100,000` local rows (`native` env), `agentbuf_buffer` finished in **`7.976 ms`** and `agentbuf_file` in **`17.292 ms`** (vs. `105.664 ms` JSON objects and `110.585 ms` CSV). Azure virtual-disk `fsync` dominated `publish()` (`70.1%` of `10.0220 ms` at `100,000` rows; `76.6%` of `144.6026 ms` at `1,000,000` rows in `auto`), and `82.91 ms` cold Python + `import agentbuf` made resident file IPC **14.7×–238.5×** faster (`1.080–19.016 ms` vs. `257.590–279.595 ms` cold at `100–100,000` rows).

## Benchmark Suite Overview

| Component | Purpose |
| --- | --- |
| [binary.py](binary.py) & [compare.py](compare.py) | In-memory cross-format benchmark (`agentbuf`, `struct`, `msgpack`, `protobuf`, `arrow`) and stdlib audit / comparison tool |
| [handoff.py](handoff.py), [handoff_worker.py](handoff_worker.py) & [audit_handoff.py](audit_handoff.py) | Two-process pipe + file handoff benchmark (`agentbuf`, `json_objects`, `json_rows`, `msgpack`, `arrow`) and stdlib audit tool |
| [release.py](release.py) & [audit_release.py](audit_release.py) | Installed-wheel benchmark with `mincore` cold vs. warm OS page-cache residency checks |
| [agent_ablation.py](agent_ablation.py) | Agent pipeline ablation: 2×2 context footprint, 24-case anomaly interception rate, local tool-pipeline latency, and optional `--mode llm` harness |
| [micro_ablation.py](micro_ablation.py) | System micro-ablation decomposing encode, SHA-256, `fsync`/`os.link`, cold vs. warm `mmap`, IPC startup/residency, and 1-to-K / K-way concurrency |
| [audit_jitter.py](audit_jitter.py) | Host stability telemetry (`/proc/stat` steal%, CPU pinning), quantile/IQR summaries, and paired drift checks |
| [reports/agbuf001-cross-format/](reports/agbuf001-cross-format/README.md) | Verified `AGBUF001` cross-format archive (`SHA256SUMS` protected) |
| [reports/agbuf001-ablation/](reports/agbuf001-ablation/README.md) | Verified `AGBUF001` agent & system micro-ablation archive (`SHA256SUMS` protected) |
| [reports/agbuf001-linux-ci/](reports/agbuf001-linux-ci/README.md) | Verified `AGBUF001` Linux CI archive from GitHub Actions run `50803247757` (`SHA256SUMS` protected) |

## Audit and Reproduce

Audit the archived `AGBUF001` reports, checksum manifests, sample invariants, pooled medians, and benchmark driver tests using only the Python standard library:

```sh
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
uv --no-cache run --no-project python -B benchmarks/compare.py
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py --pooled
uv --no-cache run --no-project python -B benchmarks/audit_jitter.py --ablation-dir benchmarks/reports/agbuf001-ablation
uv --no-cache run --no-project python -B benchmarks/audit_release.py benchmarks/reports/agbuf001-linux-ci/wheel-residency
```

Run the `AGBUF001` drivers into a new output directory under `benchmarks/results/` (gitignored):

```sh
PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/binary.py --repeats 5 --out benchmarks/results/binary-agbuf001
uv --no-cache run --no-project python -B benchmarks/compare.py benchmarks/results/binary-agbuf001

PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/handoff.py --cpu "Apple M4 Pro" --out benchmarks/results/handoff-agbuf001
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py benchmarks/results/handoff-agbuf001

PYTHONPATH=src uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/agent_ablation.py --mode offline --out benchmarks/results/agent-ablation
uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/micro_ablation.py --out benchmarks/results/micro-ablation
```

To measure installed wheels instead of the source tree (matching [the AGBUF001 cross-format report](reports/agbuf001-cross-format/README.md)), build the wheel with `scripts/check_release.py` (and optionally `native/`), install into an isolated venv without `PYTHONPATH`, and invoke [binary.py](binary.py), [handoff.py](handoff.py), or [release.py](release.py) from that venv's Python executable.

## Measurement Boundaries

- Each trial starts a fresh child process (`binary.py` warms up on 16 rows first; `handoff.py` spawns separate producer and consumer processes per trial). A seeded shuffle varies execution order across rounds.
- Timings exclude interpreter startup and imports in `binary.py` (which separates `pack`, `verify`, `sum`, and `expand`), while `handoff.py` captures both per-stage timers and full process-launch-through-exit wall time.
- Only AgentBuf executes its full public protocol (`Reference`, strict duplicate-key/BOM/UTF-8 parsing, POSIX `dir_fd` / `O_NOFOLLOW` / `O_NONBLOCK` path safety, `0o400` + `fsync` + `os.link` commits, and SHA-256 + finite-`d` verification). Competitor adapters (`struct`, `msgpack`, `protobuf`, `arrow`, `json_rows`, `json_objects`) implement equivalent range/finite/schema/digest checks for the benchmark fixtures and reject all 20 negative cases outside timed loops.
- All payloads are uncompressed. Message reference bytes (`~205–230 B`) and payload/file bytes (`1,740 B–17,000,040 B`) are tracked separately. Peak RSS (`ru_maxrss`) is converted to bytes (`bytes` on macOS, `KiB * 1024` on Linux) in CSVs/JSONs and reported in `MiB` in Markdown tables. Model tokens and physical disk/network I/O are unmeasured unless `agent_ablation.py --mode llm` is explicitly run with API credentials.
