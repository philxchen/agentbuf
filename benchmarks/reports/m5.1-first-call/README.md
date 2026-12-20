# Why the first 100 rows take longer

English · [简体中文](README.zh-CN.md) · [M5.1](../m5.1/README.md) · [Summary](summary.txt) · [Checksums](SHA256SUMS)

**Use Python for a single small table.** In this follow-up to M5.1, the first 100-row pack on Linux took 165 µs in Python and 672 µs with the native probe. Importing the extension alone took 519 µs. Removing unused shared-library dependencies cut native first-call time to 235 µs, still above Python. All changes ran in temporary copies. The package and wire format are unchanged.

## First call, second call and sustained use

Each cell is a median in µs across 56 new interpreters per variant and system. Two runs of 28 rotated and reversed the order. Each steady sample is the median of three means of 30 packs in one process. These are separate measurements from the original M5.1 series.

| Variant | Linux first | Linux second | Linux steady | macOS first |
| --- | ---: | ---: | ---: | ---: |
| Standard Python | 165.1 | 44.1 | 32.4 | 138.1 |
| M5.1 probe after row conversion | 671.6 | 42.5 | 25.7 | 441.9 |
| Same probe preloaded, pack only | 161.1 | 41.2 | 25.7 | 132.2 |
| Probe with unused dependencies removed | 234.5 | 40.2 | 25.5 | 443.8 |
| Python with a length and character check | 131.1 | 43.7 | 32.0 | 114.5 |
| Both changes to the probe path | 205.6 | 37.9 | 25.8 | 413.9 |

The [timed interval](../../release.py#L83-L104) includes consuming a generator, validating and encoding four integer columns, hashing the 1,795-byte payload and serializing a 231-byte reference. Compilation, interpreter startup, the package import, consumer checks and summation are excluded. A first call uses a fresh interpreter with normal OS caches. All data stays in memory. The experiment measures neither transport nor model tokens.

- The [probe loads inside the encoder](../m5/evaluate.py#L51-L61). Preloading moved that cost outside the timer. Adding preload and first pack **per process** gave a median of 681.5 µs on Linux. Component medians need not add up.
- The [Linux build](linux-final/metadata.json) originally listed libstdc++, libm, libgcc_s and libc. With `-Wl,--as-needed` this probe had no direct DT_NEEDED entries. Standalone import fell to 80.7 µs. The first pack was faster in all 56 pairs and its median fell by 65.1%. The [macOS build](mac-final/metadata.json) dropped libc++ with `-Wl,-dead_strip_dylibs`. Only 26 of 56 pairs improved and the median rose by 0.4%.
- [Reference validation](../../../src/agentbuf/reference.py#L42-L58) builds a layout again and compiles a regular expression on first use. In 12 instrumented Linux processes the original probe spent a median of 526.1 µs on import, 41.8 µs generating and writing rows after subtracting import, 13.7 µs hashing and 41.3 µs checking the digest format. Requiring exactly 64 lowercase hexadecimal characters without a regex kept SHA-256 and the exact built-in string type check. The [differential test](check_hex.py) agreed on 56,848 inputs per system. Python first-call time fell 20.6% on Linux and 17.1% on macOS.
- In the first instrumented run the consumer overwrote the producer's `regex` field. Only the corrected second run supplies stage timings. The table combines only uninstrumented observations from both runs.

## When the import pays for itself

The [size sweep](sweep.py) used all six orders twice with fresh interpreters and checked every batch against an independent struct encoding. Each cell below is cumulative Linux packing time in µs, including the initial call. Repeated 100-row batches share one interpreter, so cumulative points are correlated.

| Input | Python | Original probe | Lean probe | Lean faster than Python |
| --- | ---: | ---: | ---: | ---: |
| 100 rows | 172.3 | 676.6 | 239.1 | 0/12 |
| 1,000 rows | 346.8 | 770.7 | 360.9 | 7/12 |
| 2,000 rows | 549.8 | 906.1 | 467.5 | 11/12 |
| 4,000 rows | 937.9 | 1,157.1 | 722.0 | 12/12 |
| 10 × 100 rows | 490.7 | 938.7 | 499.2 | 2/12 |
| 20 × 100 rows | 808.1 | 1,181.8 | 749.0 | 10/12 |
| 40 × 100 rows | 1,460.9 | 1,719.5 | 1,267.3 | 12/12 |

The single-batch medians crossed between 1,000 and 2,000 rows on [Linux](linux/sweep.csv) and between 4,000 and 8,000 on [macOS](mac/sweep.csv). A long-lived worker can reuse a loaded extension. The observed crossover depends on the machine, linker, loaded libraries and table shape. Any future dispatch must preserve single-pass iteration, resource limits and exception order.

## Verify and repeat

Measured on 2026-12-21 in Shanghai with code at `627541f`, CPython 3.14.3, uv 0.14.0 and an Apple M4 Pro. Ubuntu 24.04.5 AArch64 ran in OrbStack with Clang 18.1.3. macOS 27.3 arm64 used Apple Clang 21.0.0. In each run all three experimental variants passed 67 core tests. Both modified native variants passed seven targeted tests and the direct numeric checks. No tests were skipped.

CSV files use LF for storage. Values and metadata are preserved. The published drivers tidy imports and use a dictionary literal for metadata. The [tests](../../test_first_call.py) apply [the measured version](measured.patch) and then [the original timing logic](initial.patch) to temporary copies with Git, verifying both source hashes. The first five commands after setting `d` audit the archive without building a probe. Fresh measurements require Clang, matching Python headers and readelf or otool. Run from the repository root.

```sh
set -eu
d=benchmarks/reports/m5.1-first-call
uv run --no-project --python 3.14.3 python -B -m unittest discover -s benchmarks -p test_first_call.py -v
uv run --no-project --python 3.14.3 python -B "$d/summarize.py"
uv run --no-project --python 3.14.3 python -B "$d/check_hex.py"
uv run --no-project --python 3.14.3 python -B "$d/diagnose.py" --audit "$d/linux-final"
uv run --no-project --python 3.14.3 python -B "$d/diagnose.py" --audit "$d/mac-final"
mkdir -p benchmarks/results
out=$(mktemp -d benchmarks/results/first-call-XXXXXXXX)
uv run --no-project --python 3.14.3 python -B "$d/diagnose.py" "$out/check"
uv run --no-project --python 3.14.3 python -B "$d/sweep.py" "$out/sweep.csv"
```

[Linux first](linux/raw.csv) · [Linux repeat](linux-final/raw.csv) · [macOS first](mac/raw.csv) · [macOS repeat](mac-final/raw.csv)
