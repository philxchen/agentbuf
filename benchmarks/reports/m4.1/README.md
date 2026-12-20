# M4.1 · Linux wheel and cross-platform checks

2026-12-21 (Shanghai) · AgentBuf 0.1.0rc1 · [Measured commit](https://github.com/philxchen/agentbuf/commit/c309a8757956ff40f7b2f5cf6b4fa265f44cc489)

**All ten installed-wheel jobs passed.** The five CPython versions on macOS and five on Linux built byte-identical wheels. The separate Linux benchmark ran twice with the same CPython 3.14.3, uv 0.14.0, wheel and [driver](../../release.py) as the [macOS baseline](../m4/README.md).

## Installed-wheel checks

The [matrix run](https://github.com/philxchen/agentbuf/actions/runs/50653617927) used macOS 26.7.3 arm64 and Linux 7.0.0-1024-azure x86_64. Each job verified the import path and sole distribution in a fresh external environment, then passed 59 core tests and the memory, storage and handoff checks. The checkout also passed three release-tool tests and nine benchmark tests on the measured commit.

| Runner | 3.11 | 3.12 | 3.13 | 3.14 | 3.15 |
| --- | --- | --- | --- | --- | --- |
| macOS | 3.11.9 | 3.12.10 | 3.13.17 | 3.14.11 | 3.15.3 |
| Ubuntu | 3.11.18 | 3.12.16 | 3.13.18 | 3.14.4 | 3.15.3 |

All jobs accepted 8,388,581 one-byte rows and stopped on the first excess row. The storage check accepted 256 MiB and rejected one additional byte at the default limit. Both handoff processes stayed below 8 MiB of traced Python allocations after import. The million-row totals were 249,500,000 ms and 500,000 flags.

## Linux results

The [benchmark job](https://github.com/philxchen/agentbuf/actions/runs/50653617916) ran on a GitHub-hosted Ubuntu runner reporting an AMD EPYC 7763 processor. Each cell is the median of ten observations from two series of five rounds. Times are milliseconds and process peak RSS is in MiB. Each series used 25 fresh worker processes.

| Workload | Payload B | Reference B | Pack or publish | Verify | Sum | Expand | Peak RSS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 rows in memory | 1,795 | 231 | 0.253 | 0.095 | 0.030 | 0.021 | 45.9 |
| 493,441 rows in memory | 8,388,592 | 237 | 232.01 | 5.42 | 69.75 | 193.47 | 111.4 |
| 1M rows published | 17,000,095 | 264 | 574.39 | — | — | — | 45.9 |
| 1M rows read cold | 17,000,095 | 264 | — | 29.79 | 141.60 | 556.07 | 197.4 |
| 1M rows read warm | 17,000,095 | 264 | — | 11.10 | 141.51 | 557.00 | 197.3 |

- Immediately before verification, `mincore` reported zero resident pages for every cold copy and all 4,151 pages resident for every warm copy. Page size was 4 KiB. Verification always precedes the sum and list expansion.
- For one million warm rows, summing a column took 141.51 ms. Expanding all rows to Python tuples added 557.00 ms. The median peak RSS recorded before expansion was 46.0 MiB. Several small workloads shared a similar RSS floor, so the measurements cannot resolve their incremental allocation costs. Linux reports KiB and macOS reports bytes. The driver stores both in bytes.
- The [macOS measurements](../m4/README.md) on an Apple M4 Pro showed 5.93 ms for warm verification, 69.01 ms for the sum and 224.51 ms for expansion. The two machines differ in hardware, storage and scheduling. These timings cannot isolate an operating-system effect.
- The in-memory cases performed no message transfer. Each file round sent one 264-byte reference from the publisher to the driver and another 264 bytes to each of two readers. Each reader verified its own 17,000,095-byte file copy. Extra copies, pre-reads, diagnostics and process startup were outside the stage timers. Physical disk traffic, network traffic and model tokens were unmeasured.

## Evidence and reproduction

[First samples](first/samples.json) · [Medians](first/medians.json) · [Environment](first/metadata.json) · [Repeat samples](repeat/samples.json) · [Medians](repeat/medians.json) · [Environment](repeat/metadata.json) · [File checksums](SHA256SUMS)

The downloaded artifact `linux-wheel-benchmark` (ID 17377147847) matched the Actions ZIP SHA-256 `a794d0873a37191a496dce7fff271e847414a1c71daf7a34188733fa386da4b8`. The wheel SHA-256 was `d2169f464aa4a1e3b347aeb245a63c2a2c121521f2ccba4852a04947f541dbef`.

Run from the repository root to verify all six Linux JSON files, check trial order, sizes, sums, page counts and per-series medians, and recompute the two platforms' pooled medians in ns and bytes.

```sh
uv run --no-project python -B benchmarks/audit_release.py
uv run --no-project python -B -m unittest discover -s benchmarks -v
```

For new measurements, dispatch the [Linux workflow](../../../.github/workflows/benchmark.yml) on the desired commit's branch or follow the [local steps](../m4/README.md#reproduce) with the actual CPU model. A run stops if the filesystem cannot meet the page-residency conditions.
