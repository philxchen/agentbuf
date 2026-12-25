# AGBUF001 Linux Resident Stdio MCP Server Benchmark Report (Run `51618206358`)

English · [简体中文](README.zh-CN.md) · [Checksums](SHA256SUMS) · [Environment](environment.txt)

**Archived GitHub Actions `Linux benchmarks` (`suite=mcp`) artifacts from run [`51618206358`](https://github.com/philxchen/agentbuf/actions/runs/51618206358) (`2026-12-24`, commit `d2b6754`), measuring real JSON-RPC 2.0 `collect_telemetry` + `summarize_telemetry` round-trips over [examples/mcp_server.py](../../../examples/mcp_server.py) on an Azure Linux runner (`AMD EPYC 7763 64-Core Processor`, `Linux 7.0.0-1024-azure`, `/dev/root ext4`, `CPython 3.14.3`, `taskset -c 0`, `steal_pct=0.0%`).**

- **Resident stdio MCP vs. cold two-process MCP (`native-nosync`, `preload=True`, `sync=False`)**: Keeping `examples/mcp_server.py` resident accelerates full two-tool JSON-RPC 2.0 round-trips by **`415.47x`** at `100` rows (`0.693 ms` vs. `287.919 ms`), **`85.87x`** at `10,000` rows (`3.370 ms` vs. `289.373 ms`), **`11.75x`** at `100,000` rows (`26.606 ms` vs. `312.653 ms`), and **`2.14x`** at `1,000,000` rows (`252.750 ms` vs. `541.528 ms`).
- **Constant control-plane traffic across `100` to `1,000,000` rows**: While the shared binary payload grows from `1,740 B` to `17,000,040 B`, the AgentBuf `Reference` stays at **`238–242 B`** and total two-call JSON-RPC 2.0 stdio wire traffic stays at **`1,163–1,194 B`**.
- **Same-host Azure `ext4` `sync=False` and `agentbuf-native` gains**: Within resident MCP on this Azure host, switching `sync=True` → `sync=False` cuts `collect_telemetry` by **`56.5%`** at `100` rows (`1.033 ms` → `0.449 ms`, `1.84x` faster round-trip) and **`27.2%`** at `10,000` rows (`2.913 ms` → `2.121 ms`). Adding `agentbuf-native` (`native-nosync` vs. `pure-nosync`) speeds up `10,000–1,000,000` rows by **`2.06x–2.34x`** (`252.750 ms` vs. `592.121 ms` at `1M` rows).

---

## 1. Same-Host Paired MCP Round-Trip Latency (`rounds=5`, `warmup_rounds=1`)

Full raw and per-stage summaries live in [native-nosync/summary.md](native-nosync/summary.md), [native-sync/summary.md](native-sync/summary.md), and [pure-nosync/summary.md](pure-nosync/summary.md).

| Rows | Binary Payload B | Reference B / RPC Wire B | `pure-nosync` Resident ms | `native-sync` Resident ms | `native-nosync` Resident ms (`collect` + `summarize`) | `native-nosync` Cold 2-Proc ms | Resident Speedup (`native-nosync`) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 1,740 | 238 / 1,163 | 0.764 | 1.278 | **0.693** (0.449 + 0.240) | 287.919 | **415.47x** |
| 10,000 | 170,040 | 240 / 1,180 | 6.952 | 4.590 | **3.370** (2.121 + 1.275) | 289.373 | **85.87x** |
| 100,000 | 1,700,040 | 241 / 1,187 | 60.553 | 28.717 | **26.606** (16.104 + 10.432) | 312.653 | **11.75x** |
| 1,000,000 | 17,000,040 | 242 / 1,194 | 592.121 | 270.913 | **252.750** (151.788 + 101.184) | 541.528 | **2.14x** |

---

## 2. Audit and Measurement Boundaries

Verify checksums and archived invariants using only the Python standard library:

```sh
uv --no-cache run --no-project python -B -m unittest benchmarks/test_mcp_handoff.py -v
```

- **Wheels tested**: `agentbuf-0.2.0-py3-none-any.whl` and `agentbuf_native-0.2.0-cp314-cp314-linux_x86_64.whl` installed into isolated `mcp-pure` and `mcp-native` virtual environments (checksums in [environment.txt](environment.txt), with runner path prefixes normalized to `$RUNNER_TEMP/wheels/` for `scripts/check_release.py` hygiene).
- **Accounting boundary**: Binary payload bytes (`40 + 17 * rows`), compact JSON `Reference` bytes (`238–242 B`), and full two-call JSON-RPC 2.0 stdin/stdout wire bytes (`1,163–1,194 B`) are reported separately. `mcp_handoff.py` times full wall-clock JSON-RPC round-trips including row generation inside `collect_telemetry` and `open_verified()` + column aggregation inside `summarize_telemetry`; per-process peak RSS is tracked separately in [agbuf001-linux-ci](../agbuf001-linux-ci/README.md) and [agbuf001-linux-durability](../agbuf001-linux-durability/README.md).
