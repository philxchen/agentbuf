# AgentBuf Benchmarks

[![Protocol AGBUF001 v1](https://img.shields.io/badge/wire-AGBUF001%20v1-FF7A1A)](../PROTOCOL.md)
[![SHA256SUMS Audited](https://img.shields.io/badge/archives-SHA256SUMS%20verified-10B981)](reports/agbuf001-cross-format/SHA256SUMS)
[![Linux Benchmarks](https://github.com/philxchen/agentbuf/actions/workflows/benchmark.yml/badge.svg)](https://github.com/philxchen/agentbuf/actions/workflows/benchmark.yml)

English · [简体中文](README.zh-CN.md) · [Back to README](../README.md)

This directory holds the `AGBUF001` benchmark drivers, standard-library audit scripts, jitter diagnostics, and read-only report archives under `reports/`.

## Archived reports

| Archive | Host and toolchain | Scope | Key results |
| --- | --- | --- | --- |
| [agbuf001-cross-format](reports/agbuf001-cross-format/README.md) ([binary CSV](reports/agbuf001-cross-format/combined-binary.csv), [handoff CSV](reports/agbuf001-cross-format/combined-handoff.csv)) | Apple M4 Pro, macOS 27.3 arm64, CPython 3.14.3 (10 trials/cell) | In-memory (`binary.py`) and two-process file handoff (`handoff.py`) in isolated pure and native wheel venvs | 100k small ints: 18.295 ms pure, 9.489 ms auto native (`struct` 38.864 ms, Arrow IPC 40.124 ms, Protobuf 44.174 ms, MessagePack 71.321 ms). 1M handoff: 414.74 ms pure, 310.47 ms auto native (Arrow IPC 660.95 ms, MessagePack 900.40 ms, JSON rows 1,067.96 ms, JSON objects 1,624.11 ms) |
| [agbuf001-ablation](reports/agbuf001-ablation/README.md) ([stability](reports/agbuf001-ablation/stability.md)) | Apple M4 Pro, macOS 27.3 arm64, CPython 3.14.3 (5 rounds + 1 warmup) | Context size, 24 adversarial vectors, local pipeline (`agent_ablation.py`), stage breakdown and concurrency (`micro_ablation.py`) | Reference cuts 10k–1M context bytes by 99.900%–99.999% vs. CSV (99.960%–100.000% vs. JSON objects) and intercepts 24/24 adversarial inputs (CSV 3/16, JSON 2/16, naive ref-JSON 2/8). Native `all_finite_doubles` cuts 100k `mixed` float checks 112x (`3.0305 ms` to `0.0271 ms`); resident workers run 6.0x–61.0x faster at 100–100k rows |
| [agbuf001-linux-ci](reports/agbuf001-linux-ci/README.md) ([binary CSV](reports/agbuf001-linux-ci/combined-binary.csv), [handoff CSV](reports/agbuf001-linux-ci/combined-handoff.csv)) | Linux 7.0.0-1024-azure x86_64, CPython 3.14.3, Ubuntu clang 21.1.8 (Run `50803247757`, commit `5013ecb`) | Wheel `mincore` residency and cross-format (`AMD EPYC 9V45`); agent and system ablations (`Intel Xeon 6973P-C`, `taskset -c 0`) | `mincore` verified 0/4,151 cold pages (`48.998 ms` verify) vs. 4,151/4,151 warm (`8.545 ms`). On EPYC: 100k small ints in 20.499 ms pure / 6.453 ms auto native; 1M handoff in 636.75 ms pure / 408.81 ms auto native (`6.597 ms` `mmap` scan). On Xeon: Azure disk `fsync` takes 70.1%–76.6% of large `publish()` latency, and `82.91 ms` cold import makes resident IPC 14.7x–238.5x faster |
| [agbuf001-linux-durability](reports/agbuf001-linux-durability/README.md) ([resident summary](reports/agbuf001-linux-durability/resident/summary.md), [SHA256SUMS](reports/agbuf001-linux-durability/SHA256SUMS)) | Linux 7.0.0-1021-aws x86_64, `Intel Xeon 6975P-C`, CPython 3.14.3 (Run `51600696894`, commit `8e964f0`, `steal_pct=0.0%`) | Same-host paired `publish(..., sync=True)` vs. `sync=False` across `ext4` and `/dev/shm` (`tmpfs`), plus cold import probes (`pure`, `auto`, `resident`) | Disk `sync=False` lands within `0.01–0.20 ms` of `tmpfs` across 100–1M rows (`resident`: 2.73x / -63.3% at 100 rows with IQR 30.8% → 3.6%, 1.49x / -32.7% at 10k rows, 1.16x–1.20x at 100k rows); preloaded `resident` beats lazy `auto` 3.1x at 10k rows (`0.617 ms` vs. `1.910 ms`); `import agentbuf` takes `28.40–28.67 ms` (`preload()` +`1.0 ms`) |
| [agbuf001-linux-mcp](reports/agbuf001-linux-mcp/README.md) ([native-nosync summary](reports/agbuf001-linux-mcp/native-nosync/summary.md), [SHA256SUMS](reports/agbuf001-linux-mcp/SHA256SUMS)) | Linux 7.0.0-1024-azure x86_64, `AMD EPYC 7763`, CPython 3.14.3 (Run `51618206358`, commit `d2b6754`, `taskset -c 0`, `steal_pct=0.0%`) | Resident stdio MCP server (`examples/mcp_server.py`) vs. cold two-process MCP across `100–1M` rows (`pure-nosync`, `native-sync`, `native-nosync`) | Resident `native-nosync` accelerates two-tool JSON-RPC 2.0 round-trips **415.47x** at 100 rows (`0.693 ms` vs. `287.919 ms`), **85.87x** at 10k (`3.370 ms`), **11.75x** at 100k (`26.606 ms`), and **2.14x** at 1M (`252.750 ms`) with constant `238–242 B` refs (`1,163–1,194 B` RPC wire); Azure `sync=False` cuts 100-row `collect` 56.5% |
| [agbuf001-llm-gpt62-sol](reports/agbuf001-llm-gpt62-sol/README.md) ([realistic summary](reports/agbuf001-llm-gpt62-sol/realistic/llm_summary.md), [SHA256SUMS](reports/agbuf001-llm-gpt62-sol/SHA256SUMS)) | OpenAI Responses API (`/v1/responses`), `gpt-6.2-sol` (default effort), macOS 27.3.1 arm64, CPython 3.14.3 (commit `16c0048`) | Live LLM pipeline ablation (`inline_csv`, `inline_json_objects`, `agentbuf_ref`) on both `realistic` (seeded random + silent unit drift) and `default` suites | On `realistic` irregular telemetry: `agentbuf_ref` cuts total tokens **96.4%–97.4%** (`491` vs. `13,665` CSV / `19,063` JSON, eliminating `4,839–5,027` reasoning tokens), cuts mean E2E latency **9.7x–10.1x** (`2.04 s` vs. `19.85–20.57 s`; `16.3x–16.7x` on 500 rows), and catches **100%** of silent `ms` → `us` drift (`schema_mismatch`) where CSV/JSON suffered **100%** silent 1,000x unit errors |

## Suite layout

| Component | Purpose |
| --- | --- |
| [binary.py](binary.py) and [compare.py](compare.py) | In-memory cross-format benchmark (`agentbuf`, `struct`, `msgpack`, `protobuf`, `arrow`) and stdlib audit tool |
| [handoff.py](handoff.py), [handoff_worker.py](handoff_worker.py), and [audit_handoff.py](audit_handoff.py) | Two-process pipe and file handoff benchmark (`agentbuf`, `json_objects`, `json_rows`, `msgpack`, `arrow`) and stdlib audit tool |
| [release.py](release.py) and [audit_release.py](audit_release.py) | Installed-wheel benchmark with `mincore` cold vs. warm OS page-cache checks |
| [agent_ablation.py](agent_ablation.py) | Agent pipeline ablation: 2x2 context footprint, 24-case anomaly interception, local tool latency, and optional `--mode llm` harness |
| [micro_ablation.py](micro_ablation.py) | Stage micro-ablation covering encode, SHA-256, `fsync`/`os.link`, cold vs. warm `mmap`, resident vs. cold IPC, and fanout concurrency |
| [durability.py](durability.py) | Same-host paired comparison of `publish(..., sync=True)` vs. `sync=False` across local/cloud disk and `tmpfs` (`/dev/shm`), plus cold import probes |
| [mcp_handoff.py](mcp_handoff.py) | Resident stdio MCP server (`examples/mcp_server.py`) vs. cold one-shot subprocess JSON-RPC 2.0 round-trip benchmark across 100 to 1,000,000 rows |
| [audit_jitter.py](audit_jitter.py) | Host stability telemetry (`/proc/stat` steal%, CPU pinning), quantile/IQR summaries, and paired drift checks |

## Audit and reproduce

Verify archived manifests, sample invariants, pooled medians, and benchmark driver tests using only the Python standard library:

```sh
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
uv --no-cache run --no-project python -B benchmarks/compare.py
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py --pooled
uv --no-cache run --no-project python -B benchmarks/audit_jitter.py --ablation-dir benchmarks/reports/agbuf001-ablation
uv --no-cache run --no-project python -B benchmarks/audit_release.py benchmarks/reports/agbuf001-linux-ci/wheel-residency
```

Run the `AGBUF001` drivers into a gitignored directory under `benchmarks/results/`:

```sh
PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/binary.py --repeats 5 --out benchmarks/results/binary-agbuf001
uv --no-cache run --no-project python -B benchmarks/compare.py benchmarks/results/binary-agbuf001

PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/handoff.py --cpu "Apple M4 Pro" --out benchmarks/results/handoff-agbuf001
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py benchmarks/results/handoff-agbuf001

PYTHONPATH=src uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/agent_ablation.py --mode offline --out benchmarks/results/agent-ablation
uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/micro_ablation.py --out benchmarks/results/micro-ablation
PYTHONPATH=src uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/durability.py --dispatch auto --out benchmarks/results/durability
PYTHONPATH=src uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/mcp_handoff.py --no-sync --out benchmarks/results/mcp-handoff
# Live OpenAI Responses API ablation (requires OPENAI_API_KEY in environment):
PYTHONPATH=src uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/agent_ablation.py --mode llm --provider openai --model gpt-6.2-sol --task-suite realistic --out benchmarks/results/llm-realistic
```

To benchmark installed wheels instead of the source tree (matching [agbuf001-cross-format](reports/agbuf001-cross-format/README.md)), build the wheel with `scripts/check_release.py` (and optionally `native/`), install into a separate venv, and run [binary.py](binary.py), [handoff.py](handoff.py), or [release.py](release.py) from that venv without `PYTHONPATH`.

## Measurement boundaries

- Each trial spawns a fresh child process (`binary.py` warms up on 16 rows before timing; `handoff.py` spawns separate producer and consumer processes per trial). Execution order is shuffled with a fixed seed across rounds.
- `binary.py` excludes interpreter startup and module imports and times `pack`, `verify`, `sum`, and `expand` separately; `handoff.py` records per-stage timers plus launch-through-exit wall time.
- Only AgentBuf runs its full public protocol (`Reference`, strict JSON parsing, POSIX `dir_fd` / `O_NOFOLLOW` / `O_NONBLOCK` path safety, `0o400` + `fsync` + `os.link`, and SHA-256 + finite-`d` scanning). Competitor adapters implement equivalent schema, range, finiteness, and SHA-256 checks on the synthetic fixtures and reject all 20 negative cases outside timed loops.
- All payloads are uncompressed. Reference bytes (`~205 to 230 B`) and payload/file bytes (`1,740 B to 17,000,040 B`) are reported separately. Peak RSS (`ru_maxrss`) is stored in bytes (`bytes` on macOS, `KiB * 1024` on Linux) in CSV/JSON outputs and converted to `MiB` in Markdown tables. Model tokens and physical disk/network I/O are not measured unless `agent_ablation.py --mode llm` is run explicitly with API credentials.
