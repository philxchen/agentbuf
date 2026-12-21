# M5.2 · Pure-Python speedup and three-tier optional C++23 dispatch

English · [简体中文](README.zh-CN.md) · [Driver](../../m52.py) · [Checksums](SHA256SUMS)

**Keep `agentbuf` a pure standard-library wheel (`py3-none-any`), speed up small pure-Python batches by more than 50% on first call, second call, and steady state, and accelerate large or resident workloads with an optional standalone C++23 package (`agentbuf-native`).**

All timings below were collected on **2026-12-21** on **macOS 27.3 arm64 (Apple M4 Pro)** using **CPython 3.14.3** in rotated clean virtual environments built from wheels of baseline commit `ace3751` (`agentbuf` SHA-256 `a26ff25f65d46f9d440a64483a64b91ffa1415b99ad469aa4ef8cefb71055b8e`), the benchmarked M5.2 pure wheel (`a731677e1cd43f883aa238c4e6d2574790c2faa9bf51a727cc97ed1667a33a62`, same `src/agentbuf/` tree before documentation updates; current `dist/agentbuf-0.1.0rc2.dev0-py3-none-any.whl` SHA-256 `188343152e06101257755c5304f3fb84feec450a609af5b08305ed0d3a3fd010`), and optional native wheel (`agentbuf-native` SHA-256 `c31d775aa9c5b2c99fadfba5423cb9f3aef50542f89c16da9cc602c87c95c4cb`, linking only `/usr/lib/libSystem.B.dylib`).

## Pure-Python 100-row packing (20 rotated rounds)

Timed interval covers consuming a 100-row generator, validation, binary packing (`1,795` bytes), SHA-256 digest computation, and `dump_ref(ref)` (`231` bytes). `import agentbuf` neither warms `hashlib.sha256` nor loads `agentbuf_native._native`.

| Metric | Baseline (`ace3751`) | M5.2 pure | Pure vs baseline | M5.2 auto | M5.2 resident (`preload()`) | Resident vs baseline |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| First call (µs) | 159.42 | 66.94 | −58.0% | 65.75 | 55.00 | −65.5% |
| Second call (µs) | 49.42 | 22.62 | −54.2% | 20.94 | 12.38 | −74.9% |
| Steady state (µs) | 33.72 | 15.56 | −53.9% | 15.63 | 7.53 | −77.7% |

## Three-tier dispatch size sweep (10 rotated rounds, µs)

Rows above `NATIVE_THRESHOLD = 16384` lazy-load `agentbuf_native._native` cleanly; sizes at or below `16,384` execute purely in Python with zero dynamic-library import cost unless `agentbuf.preload()` was called.

| Rows | Baseline | M5.2 pure | M5.2 auto | M5.2 resident |
| ---: | ---: | ---: | ---: | ---: |
| 100 | 155.0 | 62.9 | 66.3 | 56.3 |
| 1,000 | 387.8 | 210.6 | 204.9 | 121.5 |
| 2,000 | 553.5 | 369.7 | 334.8 | 181.2 |
| 4,000 | 919.7 | 656.5 | 663.4 | 308.1 |
| 8,000 | 1,740.7 | 1,329.7 | 1,296.2 | 588.5 |
| 12,288 | 2,632.8 | 2,001.2 | 1,987.0 | 901.4 |
| 16,384 | 3,370.8 | 2,651.2 | 2,650.0 | 1,182.0 |
| 32,000 | 6,508.4 | 5,168.2 | 4,598.3 | 2,349.4 |
| 50,000 | 10,355.2 | 7,860.0 | 5,840.0 | 3,696.5 |

## Full workloads and 1M two-process handoff (7 rotated rounds)

Medians across 7 rotated rounds (`pack_ms` / `verify_ms` in ms; peak RSS converted to MiB from macOS bytes):

| Workload | Baseline pack / verify (ms) | M5.2 pure pack / verify | M5.2 auto pack / verify | M5.2 resident pack / verify | Auto RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `limit` (`493,441` rows, `8,388,592` B) | 97.406 / 2.802 | 73.708 / 2.720 | 38.337 / 2.877 | 35.645 / 2.755 | 48.61 |
| `publish` (`1,000,000` rows, `17,000,095` B) | 203.342 / 11.067 | 181.680 / 10.476 | 78.401 / 10.794 | 74.653 / 10.270 | 44.92 |
| `binary.small:100` (list, warm) | 0.077 / 0.041 | 0.026 / 0.033 | 0.031 / 0.042 | 0.015 / 0.038 | 28.44 |
| `binary.small:10000` (list) | 1.463 / 0.102 | 1.079 / 0.118 | 1.067 / 0.110 | 0.307 / 0.113 | 32.36 |
| `binary.small:100000` (list) | 13.706 / 0.597 | 10.036 / 0.614 | 3.700 / 0.583 | 2.954 / 0.615 | 63.81 |
| `binary.mixed:100000` (int+double list) | 29.636 / 4.052 | 26.834 / 3.881 | 4.187 / 3.977 | 3.337 / 3.928 | 75.83 |
| `binary.large:100000` (64-bit int list) | 14.296 / 0.611 | 9.989 / 0.616 | 3.702 / 0.559 | 3.140 / 0.585 | 71.70 |

For the **1,000,000-row two-process file handoff** (`17,000,095` B file payload, `260` B pipe reference wire JSON, `sum(elapsed) = 249,500,000 ms`, `sum(ok) = 500,000`), end-to-end medians were:
- `baseline`: **392.06 ms**
- `M5.2 pure`: **378.81 ms** (−3.4%)
- `M5.2 auto`: **274.05 ms** (−30.1%)
- `M5.2 resident`: **270.20 ms** (−31.1%)

## Installed-wheel page residency check ([wheel/medians.json](wheel/medians.json))

Measured with `benchmarks/release.py` on the `py3-none-any` wheel (`a731677e...`, macOS 16,384-byte pages):
- `small` (`100` rows): `pack = 0.069 ms`, `verify = 0.040 ms`
- `limit` (`493,441` rows): `pack = 37.549 ms`, `verify = 2.769 ms`
- `file` (`1,000,000` rows): `publish = 76.670 ms`, `peak RSS = 30,965,760` B (`29.53 MiB`)
- `cold` (`0 / 1,038` resident pages before open): `verify = 25.422 ms`
- `warm` (`1,038 / 1,038` resident pages before open): `verify = 6.070 ms`

## Compatibility and reproducibility

- Tested across CPython `3.11.18`, `3.12.16`, `3.13.18`, `3.14.3`, and `3.15.3`: all 5 versions produced byte-identical pure `agentbuf` wheels (`188343152e06101257755c5304f3fb84feec450a609af5b08305ed0d3a3fd010` after docs update; `a731677e1cd43f883aa238c4e6d2574790c2faa9bf51a727cc97ed1667a33a62` at benchmark capture) and passed 78 core tests (default + `preload()`), 7 native tests, and all 3 resource scripts with zero skips.
- Verified C++23 extension under `-fsanitize=undefined -fno-sanitize-recover=all` on CPython 3.14.3 across all 7 native tests and all 78 preloaded core tests.
- Hardware / OS scope: timings reflect macOS 27.3 arm64 on Apple M4 Pro; Linux CI / cross-architecture timings were not re-measured in this local pass, and model token consumption is not applicable / unmeasured.

```sh
uv run --no-project --python 3.14.3 python -B benchmarks/m52.py --out benchmarks/reports/m5.2
```
