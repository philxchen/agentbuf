# AgentBuf

English · [简体中文](README.zh-CN.md)

Exchange fixed-width numeric tables between Python tools. The producer packs rows into bytes and a small JSON reference. The consumer checks the entire batch against its own schema before it can read a single row.

**M5.2 · Development build 0.1.0rc2.dev0 · Python 3.11+ · macOS and Linux · Standard library + optional `agentbuf-native` C++23 extension**

Use AgentBuf when two tools share a directory or a byte channel and need to agree on field names, types, order, and units. For example, a timing tool can send measurements to a second tool that checks the units and returns only the total to a model.

[Wire protocol and test vectors](PROTOCOL.md) · [M5.2 benchmarks and three-tier acceleration](benchmarks/reports/m5.2/README.md)

## Build and install locally

Run from a Git checkout using [uv](https://docs.astral.sh/uv/). The first command builds and tests the pure standard-library wheel in a temporary environment outside the checkout and copies the verified wheel to `dist/`. You can also optionally build and install the standalone `agentbuf-native` C++23 accelerator package from `native/` (requires a C++23 compiler with matching CPython headers; automatically used above `16,384` rows or whenever `agentbuf.preload()` has been called, and silently omitted on pure Python or free-threaded builds).

```sh
uv run --no-project python -B scripts/check_release.py
uv venv .venv
uv pip install --no-index --no-deps dist/agentbuf-0.1.0rc2.dev0-py3-none-any.whl
# Optional C++23 acceleration package:
uv build --no-build-isolation --wheel --out-dir dist native
uv pip install --no-index --no-deps dist/agentbuf_native-*.whl
.venv/bin/python -I -c 'import agentbuf; print(agentbuf.__file__)'
```

[CI](.github/workflows/ci.yml) targets CPython 3.11–3.15 on both systems. The installed package needs no third-party libraries or native AgentBuf extension. The examples and benchmarks live in this repository.

## Quick start

Run this from the repository root with [uv](https://docs.astral.sh/uv/). The example uses the source tree directly.

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B - <<'PY'
from agentbuf import dump_ref, pack_rows, read_buffer

# Producer
schema = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
rows = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]
payload, ref = pack_rows(schema, rows)
message = dump_ref(ref)

# Consumer: define the expected units independently.
expected = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
with read_buffer(payload, message, expected_schema=expected) as batch:
    assert batch[0][0] == 9007199254740993
    print(f"{len(batch)} rows, {sum(batch.column('ms'))} ms")
PY
```

```text
2 rows, 59 ms
```

This example produces **110 bytes of table data** and **203 bytes of JSON**. Across a process boundary, send both parts through your own transport. That adds up to 313 bytes before framing. The example runs in one process and performs no network transfer.

## Shared files on macOS and Linux

With the same `schema`, `rows`, and consumer-defined `expected` as above, only the JSON reference needs to cross the message channel. Each consumer still reads the entire file during verification.

```python
from tempfile import TemporaryDirectory
from agentbuf import dump_ref, open_verified, publish

with TemporaryDirectory() as root:
    message = dump_ref(publish(root, "demo.bin", schema, rows))
    with open_verified(root, message, expected_schema=expected) as batch:
        assert sum(batch.column("ms")) == 59
```

Choose a trusted root independently of the message. Create parent directories first. Publication streams to a temporary file and commits with a hard link. An existing target raises `FileExistsError`. If removing the temporary name or closing the directory fails after commit, `PublishCommittedError.ref` identifies the published file. Keep files unchanged until all readers close their batches. The caller manages retention.

### Run the two-process example

From the repository root, pipe the [producer](examples/producer.py) into the [consumer](examples/consumer.py). The producer writes one compact JSON reference to stdout. The consumer reads stdin to EOF, verifies the file using its own root and schema, and prints only the totals. The example also checks the expected row count (2 or 1,000,000) independently of the reference. Select the million-row timing example with `--million` on both sides.

```sh
root=$(mktemp -d)
mkdir "$root/batches" "$root/runs"
PYTHONPATH=src uv --no-cache run --no-project python -B examples/producer.py --root "$root" |
  PYTHONPATH=src uv --no-cache run --no-project python -B examples/consumer.py --root "$root"
PYTHONPATH=src uv --no-cache run --no-project python -B examples/producer.py --root "$root" --million |
  PYTHONPATH=src uv --no-cache run --no-project python -B examples/consumer.py --root "$root" --million
```

```text
2 rows, 59 ms
1000000 rows, sum(elapsed)=249500000 ms, sum(ok)=500000
```

The pipes carry 229 and 264 bytes respectively. The files remain under `$root` as `batches/demo.bin` (110 bytes) and `runs/timing.bin` (17,000,095 bytes). Use a fresh directory for each run. On verification failure the consumer exits nonzero and writes the reason only to stderr. The [handoff tests](tests/test_handoff.py) cover changes to data, units, and row counts.

## What the consumer checks

The JSON reference carries the reference version, binary format, ordered schema, row count, byte count, and SHA-256 digest. A schema is a sequence of `(name, type_code, unit)` triples.

| Type code | Value | Bytes |
| --- | --- | ---: |
| `b`, `h`, `i`, `q` | Signed integers | 1, 2, 4, 8 |
| `d` | Finite IEEE 754 binary64 | 8 |

Integer fields require built-in `int` values in range. A `d` field also accepts an integer when conversion is exact. The codec preserves signed zero and subnormal values. It rejects booleans, `None`, NaN, and infinities.

`read_buffer` and `open_verified` compare the reference with the consumer's schema, check the payload size and canonical header, then scan all rows for integrity and finite floats. A producer that switches from `ms` to `us` will trigger `StructureError` with code `schema_mismatch`, even if the digest matches the new data.

**Trust boundary.** SHA-256 detects changes relative to a trusted reference. Anyone who can replace both parts can recompute the digest. Authenticate the sender separately when provenance matters.

## API at a glance

| Call | Result |
| --- | --- |
| `pack_rows(schema, rows)` | Consumes rows once and returns `(bytes, Reference)`. |
| `publish(root, path, schema, rows)` | Creates a new read-only file and returns a reference with a relative path. |
| `open_verified(root, ref, expected_schema=...)` | Accepts a file reference or raw JSON. Rejects symlinks below the root and non-regular files. |
| `dump_ref(ref)` / `parse_ref(raw)` | Converts between immutable metadata and compact UTF-8 JSON. Parsing rejects duplicate keys. |
| `read_buffer(payload, ref, expected_schema=...)` | Accepts exact `bytes` plus a pathless `Reference` or raw JSON string or bytes. A plain dictionary raises `TypeError`. |
| `batch[i]` / `batch[start:stop]` | Returns a row tuple or a list of rows. Negative indices work. |
| `batch.column("ms")` | Iterates over scalar values with constant extra space. |
| `batch.scan(["id", "score"])` | Yields tuples in schema order. Use `to_list` to materialize the selection. |
| `preload(*, required=False)` | Loads the optional `agentbuf-native` C++23 extension early for resident workers (`bool`; raises `ImportError` if missing when `required=True`). |

Use `with` to close a batch. After closing, metadata and row count remain available. Reading data or resuming an unfinished iterator raises `ValueError`.

## Limits and scope

- `pack_rows` and `read_buffer` default to **8 MiB** per batch, including the header. Set `max_bytes` on each side to change the budget. Packing stops at the first excess row and raises `LimitError` without writing to disk.
- `parse_ref` defaults to **128 KiB** of UTF-8 JSON. A schema contains 1–256 fields and occupies at most 65,536 encoded bytes.
- Reference v1 and the little-endian `ISRROW01` layout are versioned separately. See the [fixed byte vectors](tests/vectors.py) and [validation tests](tests/test_reference.py).
- `open_verified` defaults to **256 MiB** per file. Set `max_bytes=None` to disable the limit. Files larger than **1 MiB** use a read-only memory mapping. Use a local filesystem with hard link support.

## Run the tests

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_storage_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_handoff.py
```

The second command exercises the 8 MiB memory limit. The third streams a million rows and checks the 256 MiB file limit with a sparse file. The fourth connects two processes with a pipe and checks that each stays below 8 MiB of traced Python allocations after imports. The three resource checks report peak process RSS in bytes on macOS and KiB on Linux. The payload budget excludes interpreter and allocation overhead.

## Performance

The [M5.2 benchmarks](benchmarks/reports/m5.2/README.md) compare the `ace3751` baseline against pure Python, automatic three-tier dispatch, and preloaded resident execution on Apple M4 Pro (CPython 3.14.3). Pure-Python 100-row generator packing (`pack_rows` + `dump_ref`) improved by **58.0%** on first call (`159.42 µs -> 66.94 µs`), **54.2%** on second call (`49.42 µs -> 22.62 µs`), and **53.9%** in steady state (`33.72 µs -> 15.56 µs`), while large mixed/integer workloads benefit up to **85.9%–88.7%** (`29.636 ms -> 4.187 ms` auto / `3.337 ms` resident) when `agentbuf-native` is installed.

The [M4.2 comparison](benchmarks/reports/m4.2/README.md) measures the effect of reverting each optimized module separately. Use `column` or `scan` for bounded memory. Contiguous slices and `to_list` unpack directly into a list and allocate all selected rows.

The [M4 benchmark](benchmarks/reports/m4/README.md) measures the installed package with 100 rows, a batch within 16 bytes of the 8 MiB limit, and a million-row file. It checks page residency before timing cold and warm verification and measures row expansion separately. Earlier comparisons below use their original versions and workloads.

[Two-process file benchmark](benchmarks/reports/m3/README.md) · With one million synthetic integer rows, AgentBuf took **492 ms** from process launch through publication, verification, three column sums and exit. JSON row arrays and MessagePack finished sooner at 100 and 10,000 rows. These are medians of ten trials per case on an Apple M4 Pro.

For 100,000 timing records on an Apple M4 Pro, M2.1 cut median packing time from 39.19 ms to **14.10 ms**. Packing, verifying and summing one column took **21.31 ms** in total. For a table with an extra floating-point field, packing time fell by 9.1%. These measurements cover in-memory operations.

[See the M2.1 results and a separate million-row file comparison](benchmarks/reports/m2.1/README.md) · [M2 results](benchmarks/reports/m2/README.md) · [M1 baseline and methodology](benchmarks/README.md)
