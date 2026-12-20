# M1 in-memory performance baseline

English · [简体中文](RESULTS.zh-CN.md)

Recorded on 2026-12-20 for AgentBuf `3b906d5` on an Apple M4 Pro, macOS 27.3 arm64, CPython 3.14.3. The [manifest](baselines/m1/metadata.json) pins the measured source revision, dependency versions, worker code fingerprint, and CSV checksums.

[150 individual trials](baselines/m1/samples.csv) · [30 sets of medians](baselines/m1/medians.csv) · [Benchmark code](binary.py)

## What takes time?

For 100,000 timing records, AgentBuf spent about 40 ms packing Python tuples. Once the batch was available, it took about 7 ms to verify and sum one column. Arrow IPC used a native column reduction and had the lowest consumer time. Protobuf used the fewest bytes for this input.

| Implementation | Payload B | Reference B | Pack ms | Verify + sum ms | Pack through sum ms | Peak RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf | 1,700,095 | 237 | 39.83 | 7.37 | 47.02 | 61.1 |
| struct | 1,700,000 | 235 | 34.39 | 2.88 | 37.19 | 67.0 |
| MessagePack | 1,184,805 | 236 | 32.84 | 33.81 | 66.66 | 61.5 |
| Protobuf | 961,616 | 236 | 37.36 | 4.54 | 41.77 | 85.1 |
| Arrow IPC | 1,700,576 | 234 | 36.82 | 0.62 | 37.45 | 109.6 |

Each column reports the median of five trials. Stage medians can differ from the median of their sum. The CSV also includes separate timings for verification, summation, and expansion to Python rows.

| AgentBuf workload | Rows | Payload + reference B | Verify + sum ms | Pack through sum ms |
| --- | ---: | ---: | ---: | ---: |
| Small integers | 100 | 2,026 | 0.046 | 0.138 |
| Small integers | 1,000 | 17,328 | 0.108 | 0.551 |
| Small integers | 10,000 | 170,330 | 0.749 | 4.765 |
| Small integers | 100,000 | 1,700,332 | 7.37 | 47.02 |
| Mixed | 100,000 | 2,500,376 | 11.50 | 55.87 |
| Large integers | 100,000 | 1,700,332 | 7.35 | 47.40 |

The small-integer table has a Unix timestamp and three counters. The mixed table adds one finite binary64 score per row. The large-integer table starts its first three columns at 2⁶⁰, 2³⁰, and 2²⁹. With these larger values Protobuf grew to 2,000,253 bytes including the reference. AgentBuf kept its 17-byte row width.

## Reproduce and compare

From the repository root, audit the checked-in measurements with the Python standard library.

```sh
uv --no-cache run --no-project python -B benchmarks/compare.py
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
```

Run the full matrix in an isolated uv environment. The optional libraries are pinned in the script. A successful run writes to the ignored directory `benchmarks/results/latest`. Use `--out` to keep separate runs.

```sh
PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/binary.py --repeats 5 &&
uv --no-cache run --no-project python -B benchmarks/compare.py benchmarks/results/latest
```

The comparison checks file hashes, the worker fingerprint, all five rounds, exact sizes, expected sums, timing consistency, and recalculated medians. The platform string, Python version and dependency versions must match. Check CPU model, power settings and competing workloads separately. A positive delta means more time or memory. The tool reports changes without an automatic slowdown threshold. Repeat surprising measurements on the same machine before drawing conclusions.

## Measurement boundaries

- Each trial starts a fresh child process, warms up on 16 rows, then measures one batch. A seeded shuffle varies execution order across rounds. Timings exclude startup, imports, generating input tuples and preparing the comparison schemas.
- Packing includes input checks, any conversion to columns, serialization, SHA-256 and a JSON reference. The consumer checks the expected schema and units, row count, size, digest and finite doubles. Only AgentBuf implements its full public protocol. The other adapters implement these checks for the benchmark fixtures. Each run also tests 20 rejection cases outside the timed workers.
- The struct adapter knows the field offsets. MessagePack creates Python tuples during validation. Protobuf uses a packed repeated field per column. Arrow uses an IPC stream, native sum and NumPy for expansion. These results include adapter costs.
- Expansion is measured after the sum and excluded from the total time. Peak process RSS includes imports, inputs, payload and fully expanded output. The CSV stores bytes, converting Linux KiB and keeping macOS bytes unchanged.
- This baseline covers uncompressed in-memory data. No payload crosses a pipe or network. File caching, near-limit performance, model tokens, and Linux comparisons remain unmeasured.
