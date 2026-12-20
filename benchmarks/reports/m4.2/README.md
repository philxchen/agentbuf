# M4.2 · Standard-library optimization and ablation

2026-12-21 (Shanghai) · Apple M4 Pro · macOS 27.3 arm64 · CPython 3.14.3 · uv 0.14.0

**On the million-row file, a single warm column sum took 51.73 ms and full expansion took 38.45 ms.** Expansion allocates all rows and four fields per row. Its process peak was 196.48 MiB, compared with 43.93 MiB before expansion. Use a lazy column for bounded extra space.

## Installed wheels

[0.1.0rc1 first](wheels/base/first/) · [Repeat](wheels/base/repeat/) · [0.1.0rc2.dev0 first](wheels/candidate/first/) · [Repeat](wheels/candidate/repeat/)

We reran the [M4 driver](../../release.py) in separate wheel-only environments in the order base, candidate, candidate, base. Each series used five fresh interpreters per workload. The table gives ten-sample medians per version, in ms. The baseline is the original wheel with SHA-256 starting with `d2169f46`. The development wheel starts with `a26ff25f`. Neither includes the [M5 experiment](../m5/README.md).

| Stage | 0.1.0rc1 | Development | Change |
|---|---:|---:|---:|
| Pack 100 rows | 0.119 | 0.117 | −1.3% |
| Pack 493,441 rows | 96.00 | 91.87 | −4.3% |
| Sum 493,441 rows | 32.70 | 25.32 | −22.6% |
| Expand 493,441 rows | 69.80 | 19.23 | −72.4% |
| Publish 1M rows | 216.66 | 186.04 | −14.1% |
| Verify cold | 23.44 | 24.45 | +4.3% |
| Verify warm | 5.65 | 5.65 | −0.1% |
| Sum after warm verification | 66.78 | 51.73 | −22.5% |
| Expand after warm verification | 201.66 | 38.45 | −80.9% |

Cold verification took an additional millisecond in this run. All cold reads began with zero pages resident, all warm reads with 1,038 of 1,038. The host's background load and hardware caches were uncontrolled. These are descriptive results on one host. The experiment does not isolate the cause of the cold-read difference.

The near-limit in-memory payload is 8,388,592 B. No message crossed a channel for the memory cases. Each million-row round wrote 17,000,095 B, sent 264 B to the driver and forwarded 264 B to each of two readers. Each reader checked a separate file copy. Setup copies, pre-reads and diagnostics are outside the stage timers. Physical disk traffic, network traffic and model tokens were unmeasured. Peak RSS includes the interpreter, mapped pages and Python objects. The driver keeps macOS bytes and converts Linux KiB to bytes.

## Module ablation

[Raw samples](samples.csv) · [Source hashes and environment](metadata.json) · [Driver](ablation.py)

For each workload we measured the baseline, the complete candidate and four variants, each restoring one module from `2727dee` in a temporary source tree. Each cell is the median of 12 independent processes in ms. Rotating and reversing the order balanced the run positions. Each process checked an independently encoded payload digest, the scalar sum, all expanded rows and the published file. The mixed table adds a column cycling through −0.0, the smallest positive subnormal, 0.5 and 2¹⁰⁰. File publication here excludes reference serialization. These processes perform no pipe handoff of table data.

| 200,000 rows | Stage | Baseline | Candidate | Module restored | With restoration |
|---|---|---:|---:|---|---:|
| Integer | Pack | 38.94 | 37.69 | buffer | 39.63 |
| Integer | Publish | 44.01 | 37.95 | storage | 44.68 |
| Integer | Sum | 13.03 | 10.10 | batch | 13.07 |
| Integer | Expand | 21.26 | 7.82 | batch | 21.20 |
| Mixed | Pack | 121.23 | 97.18 | codec | 117.47 |
| Mixed | Verify | 9.38 | 7.09 | codec | 9.33 |
| Mixed | Publish | 125.53 | 99.14 | storage | 105.91 |
| Mixed | Publish | 125.53 | 99.14 | codec | 119.49 |
| Mixed | Expand | 23.46 | 9.22 | batch | 23.17 |

- The buffer writer streams records through `BytesIO.writelines` and derives the count from the final length. Publication batches at most 1,024 rows and 64 KiB of encoded payload per write and hash update. Joining the records also uses temporary Python objects. This trades a small amount of memory for fewer calls.
- Mixed records reuse signed bounds for the entire batch. Verification flattens double projections without suspending a Python generator that can pin an exported buffer on interruption. The integer-only path continues to skip cell decoding during verification.
- Both readers use the same ordered reference checks. Lazy scans step over byte offsets. Eager contiguous reads exhaust `iter_unpack` before returning. Strided slices use individual row offsets. No query iterator holds a buffer export across a yield.
- The experiment attributes changes to modules as a whole. Effects overlap, especially on publication. Summing their individual differences would overstate precision.

## Reproduce

The archive checks need only the standard library. New ablations need a checkout containing the base commit. Use a fresh output directory and the actual host CPU. For installed runs follow the [M4 steps](../m4/README.md#reproduce) in a separate checkout of each revision with its matching wheel filename. Run two series per wheel.

```sh
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
uv --no-cache run --no-project python -B benchmarks/reports/m4.2/ablation.py
uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/reports/m4.2/ablation.py benchmarks/results/new-ablation 'Apple M4 Pro'
```
