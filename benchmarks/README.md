# AgentBuf Benchmarks

English · [简体中文](RESULTS.zh-CN.md)

This directory contains the cross-format benchmark drivers, wheel/residency benchmarks, standard-library audit tools, and immutable milestone archives (`m1` through `agbuf001-cross-format`).

## Latest Measurements (`AGBUF001` / Minimized TCB)

- **[AGBUF001 Cross-Format Report](reports/agbuf001-cross-format/README.md)** ([pooled in-memory CSV](reports/agbuf001-cross-format/combined-binary.csv), [pooled handoff CSV](reports/agbuf001-cross-format/combined-handoff.csv)): Re-ran [binary.py](binary.py) and [handoff.py](handoff.py) in isolated wheel environments on Apple M4 Pro (`macOS 27.3` arm64, CPython `3.14.3`, 10 trials per cell) against the canonical `AGBUF001` 40-byte header, 5-key `version: 1` JSON reference, and minimized TCB (without `exec()`, global layout caches, `fast_json`, or `make_ref`).
  - **100,000 small integers in memory** (pack + verify + single-column `elapsed` sum): AgentBuf finished in **`18.295 ms`** (pure Python wheel, `1,700,040 B` payload + `208 B` ref, `62.8 MiB` peak RSS) and **`9.489 ms`** (auto `agentbuf-native`, `63.2 MiB` peak RSS), ahead of `struct` (`38.864 ms`), Arrow IPC (`40.124 ms`), Protobuf (`44.174 ms`), and MessagePack (`71.321 ms`).
  - **1,000,000-row two-process file handoff** (launch through exit): AgentBuf finished in **`414.74 ms`** (pure Python, `17,000,040 B` file + `222 B` pipe ref, `43.2 MiB` consumer RSS) and **`310.47 ms`** (auto `agentbuf-native`, `87.42 ms` publish, `43.2 MiB` consumer RSS), ahead of Arrow IPC (`660.95 ms`, `84.3 MiB` RSS), MessagePack (`900.40 ms`, `197.5 MiB` RSS), JSON row arrays (`1,067.96 ms`, `236.9 MiB` RSS), and JSON object arrays (`1,624.11 ms`, `384.6 MiB` RSS).

## Archive Index

Historical `ISRROW01` archives under `reports/` and `baselines/` remain read-only for longitudinal comparison:

| Milestone | Scope | Host / Python | Link |
| --- | --- | --- | --- |
| **AGBUF001 Cross-Format** | Canonical 40B header + 5-key JSON ref; pure & auto-native vs. `struct` / JSON / MessagePack / Protobuf / Arrow IPC | Apple M4 Pro, CPython 3.14.3 | [agbuf001-cross-format](reports/agbuf001-cross-format/README.md) |
| **M5.2 Cross-Format** | Pre-canonical `ISRROW01` pure & auto-native cross-format matrix | Apple M4 Pro, CPython 3.14.3 | [m5.2-cross-format](reports/m5.2-cross-format/README.md) |
| **M5.2 Dispatch** | 3-tier dispatch (`NATIVE_THRESHOLD = 16,384`), `preload()`, 100-row cold/warm calls (`ISRROW01`) | Apple M4 Pro, CPython 3.14.3 | [m5.2](reports/m5.2/README.md) |
| **M5.1 / M5.1 First Call / M5** | Standalone C++23 probe evaluation on Linux AArch64 & macOS arm64 | Linux AArch64 & Apple M4 Pro | [m5.1](reports/m5.1/README.md) · [m5.1-first-call](reports/m5.1-first-call/README.md) · [m5](reports/m5/README.md) |
| **M4.2 Ablation** | Per-module pure-Python optimization ablations (`ISRROW01`) | Apple M4 Pro, CPython 3.14.3 | [m4.2](reports/m4.2/README.md) |
| **M4 / M4.1 Release Wheel** | Installed wheel cold vs. warm `mincore` page-cache verification on macOS & Linux | macOS arm64 & Linux x86-64/AMD | [m4](reports/m4/README.md) · [m4.1](reports/m4.1/README.md) |
| **M3 Two-Process Handoff** | Initial two-process pipe + file comparison | Apple M4 Pro, CPython 3.14.3 | [m3](reports/m3/README.md) |
| **M2 / M2.1 In-Memory & File** | Checked `Struct` integer packing & 1M file benchmarks | Apple M4 Pro, CPython 3.14.3 | [m2.1](reports/m2.1/README.md) · [m2](reports/m2/README.md) |
| **M1 Baseline** | Initial unoptimized `3b906d5` in-memory cross-format baseline | Apple M4 Pro, CPython 3.14.3 | [baselines/m1](baselines/m1/metadata.json) |

## Audit and Reproduce

Audit all checked-in archives, SHA-256 manifests, sample invariants, and pooled medians using only the Python standard library:

```sh
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
uv --no-cache run --no-project python -B benchmarks/compare.py
```

Run the updated `AGBUF001` drivers into a new output directory under `benchmarks/results/` (which is gitignored). Note that `compare.py` without arguments audits the frozen M1 `ISRROW01` baseline; `compare.py <dir>` compares against M1 byte sizes and only matches `ISRROW01` runs, whereas `compare.audit(Path(...))` validates any `AGBUF001` `binary.py` run:

```sh
PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/binary.py --repeats 5 --out benchmarks/results/binary-agbuf001
PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/handoff.py --cpu "Apple M4 Pro" --out benchmarks/results/handoff-agbuf001
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py benchmarks/results/handoff-agbuf001
```

To measure installed wheels instead of the source tree (matching [the AGBUF001 cross-format report](reports/agbuf001-cross-format/README.md)), build the wheel with `scripts/check_release.py` (and optionally `native/`), install into an isolated venv without `PYTHONPATH`, and invoke `benchmarks/binary.py`, `benchmarks/handoff.py`, or `benchmarks/release.py` from that venv's Python executable.

## M1 Baseline Snapshot (`3b906d5`, Historical `ISRROW01`)

Recorded on 2026-12-20 on Apple M4 Pro (`macOS 27.3` arm64, CPython `3.14.3`) in [baselines/m1/samples.csv](baselines/m1/samples.csv) and [baselines/m1/medians.csv](baselines/m1/medians.csv) (`150` individual trials, `30` medians):

| Implementation | Payload B | Reference B | Pack ms | Verify + sum ms | Pack through sum ms | Peak RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf (`3b906d5`) | 1,700,095 | 237 | 39.83 | 7.37 | 47.02 | 61.1 |
| struct | 1,700,000 | 235 | 34.39 | 2.88 | 37.19 | 67.0 |
| MessagePack | 1,184,805 | 236 | 32.84 | 33.81 | 66.66 | 61.5 |
| Protobuf | 961,616 | 236 | 37.36 | 4.54 | 41.77 | 85.1 |
| Arrow IPC | 1,700,576 | 234 | 36.82 | 0.62 | 37.45 | 109.6 |

## Measurement Boundaries

- Each trial starts a fresh child process (`binary.py` warms up on 16 rows first; `handoff.py` spawns separate producer and consumer processes per trial). A seeded shuffle varies execution order across rounds.
- Timings exclude interpreter startup and imports in `binary.py` (which separates `pack`, `verify`, `sum`, and `expand`), while `handoff.py` captures both per-stage timers and full process-launch-through-exit wall time.
- Only AgentBuf executes its full public protocol (`Reference`, strict duplicate-key/BOM/UTF-8 parsing, POSIX `dir_fd` / `O_NOFOLLOW` / `O_NONBLOCK` path safety, `0o400` + `fsync` + `os.link` commits, and SHA-256 + finite-`d` verification). Competitor adapters (`struct`, `msgpack`, `protobuf`, `arrow`, `json_rows`, `json_objects`) implement equivalent range/finite/schema/digest checks for the benchmark fixtures and reject all 20 negative cases outside timed loops.
- All payloads are uncompressed. Message reference bytes (`~205–230 B`) and payload/file bytes (`1,740 B–17,000,040 B`) are tracked separately. Peak RSS (`ru_maxrss`) is converted to bytes (`bytes` on macOS, `KiB * 1024` on Linux) in CSVs and reported in `MiB` in Markdown tables. Model tokens and physical disk/network I/O are unmeasured.
