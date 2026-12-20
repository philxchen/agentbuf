# M5.1 · Native packing on Linux

English · [简体中文](README.zh-CN.md) · [M5 on macOS](../m5/README.md) · [Why the first 100 rows take longer](../m5.1-first-call/README.md) · [Checksums](SHA256SUMS)

**Keep the standard-library wheel. Retain the C++23 probe for large batches after row conversion.** On Linux, packing 200,000 mixed tuples took 41.03 ms with the probe and 87.46 ms with Python. A million-row integer file took 11.8% less time from producer launch through consumer exit. The first 100-row pack took 3.9 times as long with the probe. A process that only handles a small table pays the loading cost on its only call.

These measurements use the code at `627541f` and the benchmark drivers in this directory's [source manifests](handoff/first/metadata.json). Only the explicit benchmark builds an extension in a temporary copy. The [wire format](../../../PROTOCOL.md), Python sources and installed wheel are unchanged.

## Where to call the encoder

[First 216 samples](pack/first/samples.csv) · [Second 216](pack/repeat/samples.csv) · [Environment](pack/first/metadata.json) · [Original driver](../m5/evaluate.py) · [Kernel](../m5/probe.cpp)

Each cell is the median in ms across 24 fresh processes for one input and encoder. Each series ran all six orders twice. Times include generating 200,000 rows, validation, packing, hashing and reference construction. The reference stays in memory. The integer payload is 3,400,095 bytes. Each other payload is 5,000,117 bytes. The [audit](../../audit_native.py) checks each digest against an independent little-endian struct encoding.

| Linux input | Python | Native before conversion | Native after conversion | After vs Python |
| --- | ---: | ---: | ---: | ---: |
| Four integers | 43.02 | 28.07 | 28.69 | −33.3% |
| Mixed tuple | 87.46 | 38.95 | 41.03 | −53.1% |
| Tuple with a subnormal | 80.75 | 34.55 | 36.74 | −54.5% |
| Tuple with exact 2¹⁰⁰ in a double field | 98.29 | 47.98 | 49.73 | −49.4% |
| List with a subnormal | 88.29 | 39.70 | 43.37 | −50.9% |
| Iterator with a subnormal | 137.12 | 141.01 | 91.45 | −33.3% |

The mixed column cycles through −0.0, the smallest positive subnormal, 0.5 and 2¹⁰⁰. Both native paths accept exact tuples and lists. Calling the probe first saves a few milliseconds for these containers. For iterators it adds a failed call to every row. Converting general iterables in Python first bounds consumption to one excess cell and makes the native path usable for iterators too. The row budget precedes either call. Rejected records return to Python for the original error class, code and ordering.

## First call, second call and file handoff

[Linux first](handoff/first/) · [Linux repeat](handoff/repeat/) · [macOS first](mac-handoff/first/) · [macOS repeat](mac-handoff/repeat/) · [Driver](../../native.py)

The driver alternates the two producers in six pairs per series. Each column is the median of 12 observations. Native means after conversion. All times are ms. Each batch size starts in a fresh interpreter. The first call includes lazy extension loading. The second follows verification, two checks of the expanded data and a column sum in the same process. Neither call includes interpreter startup in its packing time. These are two observations per process, with no estimate of a general break-even size.

| Workload | Linux Python | Linux native | macOS Python | macOS native |
| --- | ---: | ---: | ---: | ---: |
| 100 rows, first | 0.170 | 0.664 | 0.146 | 0.487 |
| 100 rows, second | 0.047 | 0.039 | 0.049 | 0.044 |
| 493,441 rows, first | 97.69 | 61.28 | 97.73 | 62.55 |
| 493,441 rows, second | 98.08 | 60.72 | 96.95 | 64.40 |
| Publish 1M rows and serialize the reference | 208.72 | 138.90 | 201.70 | 130.02 |
| Entire 1M-row handoff | 613.93 | 541.36 | 398.79 | 325.84 |
| Producer peak RSS, MiB | 30.86 | 31.93 | 27.77 | 28.02 |

- First-call packing for 100 rows was slower with the probe in all 12 pairs on each system. The second call was faster in 10 of 12 pairs on each. Both near-limit calls and the full file handoff were faster in every pair on each system. The Linux handoff reduction was 11.1% in the first series and 11.8% in the second. Percentage changes use ratios of unrounded medians.
- The 100-row and near-limit payloads are 1,795 and 8,388,592 bytes. Both pack timers include serializing the 231- and 237-byte references. No data crosses a channel in these memory cases.
- For the file, the driver starts the [producer](../../release.py), receives its 264-byte reference, then sends those 264 bytes to a fresh [Python consumer](../../../examples/consumer.py). The two pipes carry 528 bytes of reference traffic. The shared file holds 17,000,095 bytes. The timer includes both interpreter lifetimes, publication, the relay, verification, two column sums and the consumer summary. The consumer must report exactly one million rows, 249,500,000 ms and 500,000 flags. File pages are left as published. The driver makes no cache-state claim for this handoff.
- Producer peak RSS rose by 1.07 MiB on Linux and 0.25 MiB on macOS. RSS includes the runtime. The driver converts Linux KiB and macOS bytes to bytes. Physical disk traffic, network throughput and model tokens were unmeasured.

## Installed Python wheel on Linux

[First series](wheel/first/) · [Second series](wheel/repeat/) · [Wheel driver](../../release.py)

The separate installed-wheel runs used CPython 3.14.3 and the same pure `0.1.0rc2.dev0` wheel as [M4.2](../m4.2/README.md). Its SHA-256 is `a26ff25f65d46f9d440a64483a64b91ffa1415b99ad469aa4ef8cefb71055b8e`. Each series started 25 fresh workers. Ten observations per stage yielded the following medians in ms.

| Workload | Pack or publish | Verify | Sum | Expand |
| --- | ---: | ---: | ---: | ---: |
| 100 rows | 0.169 | 0.052 | 0.016 | 0.008 |
| 493,441 rows | 96.77 | 2.62 | 26.50 | 20.40 |
| Publish 1M rows | 208.97 | — | — | — |
| Cold file copy | — | 7.99 | 55.16 | 39.91 |
| Warm file copy | — | 5.64 | 55.25 | 40.06 |

Before each verification, `mincore` reported zero of 4,151 pages resident on the cold copy and all 4,151 on the warm copy. The Linux page size was 4,096 bytes. Each publication sent a 264-byte reference to the driver, which forwarded it to two readers. Copies and pre-reads were outside the timers. Page residency describes the guest kernel's file cache. The host's hardware and storage caches were uncontrolled.

## Compatibility and limits

2026-12-21 in Shanghai · Apple M4 Pro · uv 0.14.0 · CPython 3.14.3 for all timings. Linux ran inside OrbStack 2.2.5 with Ubuntu 24.04.5, kernel 7.2.12, AArch64 and Clang 18.1.3. macOS 27.3 ran on the same Arm host with Apple Clang 21.0.0. Results stay separate by environment. Background load and scheduling varied. These measurements establish neither an OS effect nor native x86 performance.

The normalized probe ran on CPython 3.11.18, 3.12.16, 3.13.18, 3.14.3 and 3.15.3 on both systems and, for compatibility only, a translated Linux x86-64 container. All 15 combinations passed the 67 core tests, [seven native tests](../../native_checks.py) and three resource checks. Each build also checked 50,000 binary64 patterns, 3,075 integer-to-double cases and 32 signed integer cases. Both M5 invocation points passed the core and numeric checks on all five Linux Arm versions.

- The 8 MiB limit held 8,388,581 one-byte records and stopped on the first excess row. Verification accepted 256 MiB and rejected one more byte under the default budget. Both million-row example processes stayed below 8 MiB of traced Python allocations after import.
- The tests force fast-math and finite-only compilation to fail. A [subprocess helper](../../flush_mode.cpp) enables Arm FZ or x86 FTZ and DAZ separately before the first import. The import must fail. This guard checks initialization only. Changes to the floating-point environment after loading or on other threads remain outside the experiment.
- The probe requires little-endian IEEE binary64 and a GIL-enabled CPython. Both free-threaded 3.14.3 and 3.15.3 builds on Linux Arm stopped at the expected compile guard. The probe has no distribution or ABI compatibility claim.

## Reproduce

From the repository root, audit the archived samples with the standard library. The tests exercise changed digests, timings, ordering, mismatched builds and a mislabeled pure Python worker.

```sh
uv run --no-project python -B benchmarks/audit_native.py
uv run --no-project python -B -m unittest discover -s benchmarks -v
```

To compile the temporary probe, use Clang with C++23 support and matching Python headers. The command below runs the direct checks, targeted tests, core tests and resource scripts. Ordinary package imports and the archive audit never compile code.

```sh
uv run --no-project --python 3.14.3 python -B benchmarks/native.py
```

To repeat the three Linux experiments, set `CPU` to the actual host and include any virtualization. Use a fresh output directory. The file benchmark requires a filesystem supporting the residency checks.

```sh
set -eu
test -n "$CPU"
mkdir -p benchmarks/results
out=$(mktemp -d benchmarks/results/native-XXXXXXXX)
envdir=$(mktemp -d)
uv run --no-project --python 3.14.3 python -B scripts/check_release.py
wheel=dist/agentbuf-0.1.0rc2.dev0-py3-none-any.whl
uv venv --python 3.14.3 "$envdir/venv"
uv pip install --python "$envdir/venv/bin/python" --no-index --no-deps "$wheel"
for run in first repeat; do
  uv run --no-project --python 3.14.3 python -B benchmarks/reports/m5/evaluate.py "$out/pack/$run" "$CPU"
  uv run --no-project --python 3.14.3 python -B benchmarks/native.py --out "$out/handoff/$run" --cpu "$CPU"
  "$envdir/venv/bin/python" -IB benchmarks/release.py --wheel "$wheel" --cpu "$CPU" --out "$out/wheel/$run"
done
uv run --no-project python -B benchmarks/audit_native.py "$out"
```
