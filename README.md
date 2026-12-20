# AgentBuf

English · [简体中文](README.zh-CN.md)

Exchange fixed-width numeric tables between Python tools. The producer packs rows into bytes and a small JSON reference. The consumer checks the entire batch against its own schema before it can read a single row.

**M1 · In memory · Python 3.11+ · Standard library only**

Use AgentBuf when two tools already have a way to exchange bytes and need to agree on field names, types, order, and units. For example, a timing tool can send measurements to a second tool that checks the units and returns only the total to a model.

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

## What the consumer checks

The JSON reference carries the reference version, binary format, ordered schema, row count, byte count, and SHA-256 digest. A schema is a sequence of `(name, type_code, unit)` triples.

| Type code | Value | Bytes |
| --- | --- | ---: |
| `b`, `h`, `i`, `q` | Signed integers | 1, 2, 4, 8 |
| `d` | Finite IEEE 754 binary64 | 8 |

Integer fields require built-in `int` values in range. A `d` field also accepts an integer when conversion is exact. The codec preserves signed zero and subnormal values. It rejects booleans, `None`, NaN, and infinities.

`read_buffer` compares the reference with the consumer's schema, checks the payload size and canonical header, then scans all rows for integrity and finite floats. A producer that switches from `ms` to `us` will trigger `StructureError` with code `schema_mismatch`, even if the digest matches the new data.

**Trust boundary.** SHA-256 detects changes relative to a trusted reference. Anyone who can replace both parts can recompute the digest. Authenticate the sender separately when provenance matters.

## API at a glance

| Call | Result |
| --- | --- |
| `pack_rows(schema, rows)` | Consumes rows once and returns `(bytes, Reference)`. |
| `dump_ref(ref)` / `parse_ref(raw)` | Converts between immutable metadata and compact UTF-8 JSON. Parsing rejects duplicate keys. |
| `read_buffer(payload, ref, expected_schema=...)` | Accepts exact `bytes` plus a pathless `Reference` or raw JSON string or bytes. A plain dictionary raises `TypeError`. |
| `batch[i]` / `batch[start:stop]` | Returns a row tuple or a list of rows. Negative indices work. |
| `batch.column("ms")` | Iterates over scalar values with constant extra space. |
| `batch.scan(["id", "score"])` | Yields tuples in schema order. Use `to_list` to materialize the selection. |

Use `with` to close a batch. After closing, metadata and row count remain available. Reading data or resuming an unfinished iterator raises `ValueError`.

## Limits and scope

- `pack_rows` and `read_buffer` default to **8 MiB** per batch, including the header. Set `max_bytes` on each side to change the budget. Packing stops at the first excess row and raises `LimitError` without writing to disk.
- `parse_ref` defaults to **128 KiB** of UTF-8 JSON. A schema contains 1–256 fields and occupies at most 65,536 encoded bytes.
- Reference v1 and the little-endian `ISRROW01` layout are versioned separately. See the [fixed byte vectors](tests/vectors.py) and [validation tests](tests/test_reference.py).
- M1 handles in-memory batches. File publishing, memory mapping, and a two-process example are planned for later milestones.

## Run the tests

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
```

The second command exercises the full 8 MiB boundary in a separate process. It reports peak process RSS in bytes on macOS and KiB on Linux. The payload budget excludes interpreter and allocation overhead.

## Performance baseline

The [M1 benchmark](benchmarks/README.md) compares AgentBuf, Python struct, MessagePack, Protobuf, and Arrow IPC across six synthetic workloads. For 100,000 timing records on an Apple M4 Pro, AgentBuf took a median **47.02 ms** to pack, verify, and sum one column. Starting with an existing batch, verification and summation took **7.37 ms**. These figures cover in-memory work only.

[Inspect the measurements](benchmarks/baselines/m1/medians.csv) · [Reproduce and compare](benchmarks/README.md#reproduce-and-compare)
