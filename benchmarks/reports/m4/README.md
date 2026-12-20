# M4 · Installed wheel, memory and file reads

2026-12-21 (Shanghai) · AgentBuf 0.1.0rc1 · Apple M4 Pro · macOS 27.3 arm64 · CPython 3.14.3 · uv 0.14.0

**For one million rows, verifying the file took 24.77 ms with no pages resident and 5.93 ms with all pages resident.** After verification, summing one column took about 69 ms. Expanding the same rows to a Python list added over 220 ms and raised peak process RSS from about 44 MiB to 198 MiB. Use `column` when the result you need is a total.

Each cell is the median of ten trials across two runs. Timings are milliseconds. RSS is the process high-water mark in MiB, sampled after the sum and again after expansion and result checks. Publication has a separate worker. Stage medians need not add up to the median elapsed time.

| Workload | Payload B | Reference B | Pack or publish | Verify | Sum | Expand | RSS before expansion | Peak RSS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 rows in memory | 1,795 | 231 | 0.141 | 0.042 | 0.014 | 0.009 | 27.7 | 27.7 |
| 493,441 rows in memory | 8,388,592 | 237 | 101.34 | 2.68 | 33.75 | 77.83 | 37.5 | 112.9 |
| 1M rows published | 17,000,095 | 264 | 225.66 | — | — | — | — | 27.8 |
| 1M rows read cold | 17,000,095 | 264 | — | 24.77 | 69.11 | 223.50 | 44.1 | 198.4 |
| 1M rows read warm | 17,000,095 | 264 | — | 5.93 | 69.01 | 224.51 | 44.1 | 198.4 |

[Linux measurements and ten cross-platform installation checks](../m4.1/README.md)

## Scope

- The [driver](../../release.py) runs five rounds per invocation. Each round starts five fresh interpreters using the installed wheel. It checks the package source against the wheel. Inputs are four integers per row, with a 95-byte header and 17-byte stride. The near-limit batch leaves 16 bytes free, too little for another row. Each size has an independent expected payload digest and sum.
- Packing includes generator consumption, validation, SHA-256 and reference serialization. Publication includes fsync and hard-link commit. Verification includes parsing the reference, checking schema, header and size, and hashing every byte. The integer workload has no floating-point validation cost. Timers exclude startup, imports, worker messaging and cache preparation. The scan sums `elapsed`. Expansion calls `to_list()` after the scan. The million-row totals are 249,500,000 ms and 500,000 flags.
- Memory cases transfer no payload or reference over a pipe. In each file round the publisher writes one 17,000,095-byte file and sends 264 bytes to the parent. The parent forwards 264 bytes to **each** of two readers. Each verifies a separate byte-identical copy of the entire file. The harness makes two extra file copies and pre-reads the warm one outside the timers. Diagnostics travel separately. These counts describe application data. Physical device traffic, network transfer and model tokens were unmeasured.
- Cold copies use uncached writes on macOS or file-specific eviction advice on Linux. The reader calls `mincore` immediately before opening. It aborts unless **0 of 1,038** pages are resident for cold reads or **all 1,038** for warm reads on this 16 KiB-page machine. The order alternates by round. This measures the OS page cache only. Storage hardware caches and background load are uncontrolled. Filesystems that ignore the cache hints may fail the precondition.
- Raw times are ns. RSS includes the interpreter, imports, resident mappings and expanded objects. The driver keeps macOS bytes and multiplies Linux KiB by 1,024. Results cover this machine and workload. The [M3 comparison](../m3/README.md) used immediate reads, multiple formats and a different aggregation workload.

## Reproduce

[Run 1 samples](samples.json) · [Medians](medians.json) · [Environment and hashes](metadata.json) · [Run 2 samples](repeat/samples.json) · [Medians](repeat/medians.json) · [Environment and hashes](repeat/metadata.json)

Run from a checkout. Supply the actual CPU model. The output directory must be new. Repeat with a second directory for ten samples per workload. No optional libraries are required.

```sh
uv run --no-project --python 3.14.3 python -B scripts/check_release.py
wheel=dist/agentbuf-0.1.0rc1-py3-none-any.whl
work=$(mktemp -d)
uv venv --python 3.14.3 "$work/venv"
uv pip install --python "$work/venv/bin/python" --no-index --no-deps "$wheel"
"$work/venv/bin/python" -IB benchmarks/release.py --wheel "$wheel" --cpu 'Apple M4 Pro' --out benchmarks/results/m4-new
uv run --no-project python -B -m unittest discover -s benchmarks -v
```

The last command verifies the archived samples, benchmark script fingerprint, page counts, cache labels, sizes, sums and recomputed per-run medians. The driver validates each new run before writing its results. Compare only runs with equivalent environments and measurements.
