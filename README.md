# AgentBuf: Verified Binary Exchange for Fixed-Width Numeric Tables in Python

English · [简体中文](README.zh-CN.md)

**Pass-by-reference IPC and binary table serialization for Python tools and AI agents.** A producer packs fixed-width numeric rows into canonical `AGBUF001` bytes (a fixed 40-byte header + contiguous little-endian rows, in memory or a hard-link-committed shared file) alongside a compact 5-key JSON `Reference`. The consumer verifies the schema, units, byte count, IEEE 754 float finiteness, and full SHA-256 digest before exposing a single row.

**Development build `0.1.0rc2.dev0` · Python 3.11–3.15 · macOS and Linux · Zero-dependency standard-library wheel (`agentbuf`) + optional C++23 accelerator (`agentbuf-native`)**

[Canonical Wire Protocol (`AGBUF001`)](PROTOCOL.md) · [AGBUF001 Cross-Format Benchmarks](benchmarks/reports/agbuf001-cross-format/README.md) · [Agent & System Ablations](benchmarks/reports/agbuf001-ablation/README.md) · [Linux CI Benchmarks](benchmarks/reports/agbuf001-linux-ci/README.md) · [Benchmarks Overview](benchmarks/README.md) · [Two-Process Examples](examples/) · [License (Apache-2.0)](LICENSE) · [Repository](https://github.com/philxchen/agentbuf) · [Issues](https://github.com/philxchen/agentbuf/issues)

---

## Contents

- [Why AgentBuf](#why-agentbuf)
- [Build and install locally](#build-and-install-locally)
- [Quick start](#quick-start)
- [Shared files on macOS and Linux](#shared-files-on-macos-and-linux)
- [AgentBuf vs. JSON, MessagePack, Protobuf, and Arrow IPC](#agentbuf-vs-json-messagepack-protobuf-and-arrow-ipc)
- [What the consumer checks](#what-the-consumer-checks)
- [API at a glance](#api-at-a-glance)
- [Limits, scope, and non-goals](#limits-scope-and-non-goals)
- [Run the tests](#run-the-tests)
- [Verification & assurance](#verification--assurance)
- [Performance](#performance)
- [FAQ](#faq)
- [License](#license)

## Why AgentBuf

Local Python tools and AI agent pipelines often need to pass numeric tables (benchmark timings, sensor readings, telemetry samples, evaluation metrics) across process boundaries or orchestrators. Sending large tables inline as JSON bloats message pipes, forces full-object parsing on the receiver, and risks exposing large raw arrays to an LLM context window.

AgentBuf separates the **small control message** from the **binary numeric payload**:

- **Pass-by-reference AI agent handoff**: The producer writes a shared binary table once and emits only a compact 5-key JSON `Reference` (~178–222 bytes). Downstream tools verify the reference independently and return only aggregate summaries or error codes to the model. At `10,000–1,000,000` rows (4-column timing schema), passing a `207–222 B` reference instead of inline CSV/JSON cuts context payload bytes by **`99.900%–99.999%`** vs. CSV and **`99.960%–100.000%`** vs. JSON objects, while intercepting **`24/24` (`100.0%`)** adversarial inputs (vs. `3/16` `18.8%` naive CSV, `2/16` `12.5%` naive JSON, and `2/8` `25.0%` naive ref-JSON).
- **Zero-dependency standard-library runtime**: The `agentbuf` wheel (`py3-none-any`) requires only Python 3.11+ with no third-party dependencies, making it straightforward to run inside isolated virtual environments and tool sandboxes.
- **Strict schema and unit verification**: Both `read_buffer` and `open_verified` compare the message against the consumer's own `expected_schema`, checking field names, types, column order, and units (`ms` vs. `us`) before reading data.
- **Constant-space `mmap` queries**: Files larger than 1 MiB open via read-only memory mapping. Iterating over a single column (`batch.column(...)`) or projection (`batch.scan(...)`) unpacks rows lazily in O(1) extra memory.
- **Atomic hard-link file commits**: `publish` streams into an exclusive temporary file, switches permissions to `0o400`, calls `fsync`, and commits via `os.link` so existing target paths raise `FileExistsError` rather than silently overwriting data.
- **Optional C++23 native acceleration**: Installing the companion `agentbuf-native` wheel speeds up packing automatically above `16,384` rows or immediately when `agentbuf.preload()` is called, while preserving byte-for-byte IEEE 754 parity.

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

[CI](.github/workflows/ci.yml) targets CPython 3.11–3.15 on both macOS and Linux. The installed `agentbuf` package needs no third-party libraries or native AgentBuf extension. The examples and benchmarks live in this repository.

## Quick start

Run this from the repository root with [uv](https://docs.astral.sh/uv/). The example uses the source tree directly for in-memory buffer serialization (`pack_rows` + `read_buffer`).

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

This example produces **80 bytes of table data** and **178 bytes of JSON**. Across a process boundary, send both parts through your own transport. That adds up to 258 bytes before framing. The example runs in one process and performs no network transfer.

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

The pipes carry 192 and 222 bytes respectively. The files remain under `$root` as `batches/demo.bin` (80 bytes) and `runs/timing.bin` (17,000,040 bytes). Use a fresh directory for each run. On verification failure the consumer exits nonzero and writes the reason only to stderr. The [handoff tests](tests/test_handoff.py) cover changes to data, units, and row counts.

## AgentBuf vs. JSON, MessagePack, Protobuf, and Arrow IPC

The table below summarizes verified scope and measured tradeoffs on the repository's 4-column integer timing workload (Apple M4 Pro, CPython 3.14.3, uncompressed data, full consumer verification under the canonical `AGBUF001` / 5-key `version: 1` reference format). See the [AGBUF001 cross-format report](benchmarks/reports/agbuf001-cross-format/README.md), [Linux CI report](benchmarks/reports/agbuf001-linux-ci/README.md), and [benchmarks overview](benchmarks/README.md) for exact measurement boundaries (on Linux CI `AMD EPYC 9V45`, AgentBuf auto-native finishes 100k small ints in `6.453 ms` and 1M handoff in `408.81 ms`).

| Format | Runtime deps | 1M file / ref size | 1M handoff median | Consumer RSS | Built-in unit & SHA-256 check | Best fit |
| --- | --- | ---: | ---: | ---: | --- | --- |
| **AgentBuf (`AGBUF001`)** | Python stdlib only (optional C++23 wheel) | 17,000,040 B / 222 B | 414.74 ms (pure); 310.47 ms (auto native) | 43.2 MiB | Yes (`schema_mismatch`, `digest_mismatch`, finite `d`) | Zero-dependency IPC and AI agent handoff for fixed-width numeric tables |
| **JSON row array** | Python stdlib | 22,670,001 B / 222 B | 1,067.96 ms | 236.9 MiB | Custom envelope required | Tiny batches (`<= 100` rows), nested objects, or human inspection |
| **JSON object array** | Python stdlib | 51,670,001 B / 222 B | 1,624.11 ms | 384.6 MiB | Custom envelope required | Self-describing records when payload size is small |
| **MessagePack** | Third-party package | 11,848,005 B / 222 B | 900.40 ms | 197.5 MiB | Custom envelope required | Compact general-purpose binary structures at 100–10,000 rows |
| **Protobuf** | Third-party package + codegen | 961,616 B + 208 B (100k small ints); 2,000,224 B total (100k 64-bit ints) | — | 85.3 MiB (100k mem) | Custom envelope required | Cross-language RPC with variable-length varints and optional fields |
| **Apache Arrow IPC** | Third-party native wheels (`pyarrow`) | 17,035,712 B / 222 B | 660.95 ms | 84.3 MiB | Custom envelope required | Vectorized native analytics (`0.176–0.201 ms` column sum vs. Python row loops) |

When you only pass a few text conclusions or under 100 rows, plain JSON finishes faster without binary framing. When downstream analytics already run in Arrow or NumPy vectorized kernels, Arrow IPC avoids Python per-row unpacking. AgentBuf fits the gap between them: predictable fixed-width rows, minimal startup footprint, built-in unit and SHA-256 enforcement, and no external runtime dependencies.

## What the consumer checks

The JSON reference carries exactly five keys: `version`, `path`, `schema`, `rows`, and `sha256`. A schema is a sequence of `(name, type_code, unit)` triples (exact `tuple` or `list` containers only).

| Type code | Value | Bytes |
| --- | --- | ---: |
| `b`, `h`, `i`, `q` | Signed integers | 1, 2, 4, 8 |
| `d` | Finite IEEE 754 binary64 | 8 |

Integer fields require built-in `int` values in range. A `d` field also accepts an integer when conversion is exact. The codec preserves signed zero and subnormal values. It rejects booleans, `None`, NaN, and infinities.

`read_buffer` and `open_verified` compare the reference with the consumer's schema, check the derived payload size (`40 + rows * W`) and fixed 40-byte `AGBUF001` header (`magic + schema_sha256`), then scan all rows for integrity and finite floats. A producer that switches from `ms` to `us` will trigger `StructureError` with code `schema_mismatch`, even if the digest matches the new data.

**Trust boundary.** SHA-256 detects changes relative to a trusted reference. Anyone who can replace both parts can recompute the digest. Authenticate the sender separately when provenance matters. Keep shared files immutable while readers have active batches open.

## API at a glance

| Call | Result |
| --- | --- |
| `pack_rows(schema, rows, *, max_bytes=8_388_608)` | Consumes rows once and returns `(bytes, Reference)`. |
| `publish(root, path, schema, rows)` | Creates a new read-only file and returns a reference with a relative path. |
| `open_verified(root, ref, *, expected_schema, max_bytes=268_435_456)` | Accepts a file reference or raw JSON. Rejects symlinks below the root and non-regular files. |
| `dump_ref(ref)` / `parse_ref(raw, *, max_ref_bytes=131_072)` | Converts between immutable metadata and compact UTF-8 JSON. Parsing rejects duplicate keys. |
| `read_buffer(payload, ref, *, expected_schema, max_bytes=8_388_608)` | Accepts exact `bytes` plus a buffer `Reference` (`path=None`) or raw JSON string or bytes. A plain dictionary raises `TypeError`. |
| `batch[i]` / `batch[start:stop]` | Returns a row tuple or a list of rows. Negative indices work. |
| `batch.column(name, *, start=None, stop=None)` | Iterates over scalar values with constant extra space. |
| `batch.scan(columns=None, *, start=None, stop=None)` | Yields tuples in schema order. Use `to_list` to materialize the selection. |
| `preload(*, required=False)` | Loads the optional `agentbuf-native` C++23 extension early for resident workers (`bool`; raises `ImportError` if missing when `required=True`). |

Use `with` to close a batch. After closing, metadata and row count remain available. Reading data or resuming an unfinished iterator raises `ValueError`. All protocol errors inherit from `AgentBufError` with a stable `.code` attribute (`VersionError`, `StructureError`, `PathError`, `LimitError`, `IntegrityError`, `ValueDomainError`, `PublishCommittedError`).

## Limits, scope, and non-goals

- `pack_rows` and `read_buffer` default to **8 MiB** per batch, including the header. Set `max_bytes` on each side to change the budget. Packing stops at the first excess row and raises `LimitError` without writing to disk.
- `parse_ref` defaults to **128 KiB** of UTF-8 JSON. A schema contains 1–256 fields and occupies at most 65,536 encoded bytes.
- Canonical `version: 1` JSON references and the fixed 40-byte-header little-endian `AGBUF001` layout are specified in the [canonical wire protocol specification](PROTOCOL.md), [fixed byte vectors](tests/vectors.py), and [validation tests](tests/test_reference.py).
- `open_verified` defaults to **256 MiB** per file. Set `max_bytes=None` to disable the limit. Files larger than **1 MiB** use a read-only memory mapping. Use a local filesystem with hard link support.
- **Non-goals in v0.1**: variable-length strings, nested objects, built-in compression, network transport, cross-process authentication, and automatic retention cleanup.

## Run the tests

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_storage_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_handoff.py
```

The second command exercises the 8 MiB memory limit. The third streams a million rows and checks the 256 MiB file limit with a sparse file. The fourth connects two processes with a pipe and checks that each stays below 8 MiB of traced Python allocations after imports. The three resource checks report peak process RSS in bytes on macOS and KiB on Linux. The payload budget excludes interpreter and allocation overhead.

## Verification & assurance

AgentBuf keeps all verification tooling isolated under [`verification/`](verification/README.md) with zero runtime or packaging dependencies added to `agentbuf` or `agentbuf-native`. Assurance combines four distinct layers (see [verification/README.md](verification/README.md) and [verification/README.zh-CN.md](verification/README.zh-CN.md) for the full matrix and reproduction commands):

- **Scoped Z3 model proofs (`verification/formal_proofs.py`)**: proves mathematical and state-machine invariants (`1..256` column offsets `<= 2040` and `stride <= 2048`, byte-budget floor division and `u64` non-wraparound, `1 MiB` chunk alignment, C++23 `PY_SSIZE_T_MAX` capacity/iterator bounds, IEEE 754 `binary64` bitmask equivalence and subnormal/`-0.0` preservation, two's complement `b/h/i/q` ranges, 9-step fail-closed precedence, and POSIX publish/commit durability), backed by 8 anti-vacuous negative mutation checks and live model-to-code conformance.
- **Hypothesis differential & property testing (`verification/test_properties.py`)**: tests randomized schemas, mixed row streams, `NATIVE_THRESHOLD` (`16,384`) boundaries, all 6 `_NATIVE_EXPORTS` symbols, pure-vs-native parity, strict compliance with the 31-code closed `AgentBufError` registry, `Batch`/`mmap` close invalidation, and CPython refcount stability.
- **ASan + UBSan & pure-C++23 fuzzing (`verification/run_sanitizers.py`, `verification/fuzz_native.cpp`)**: instruments `_native.cpp` with `-fsanitize=address,undefined` and executes `fuzz_native.cpp` directly against the shared production header [`_kernels.hpp`](native/src/agentbuf_native/_kernels.hpp).
- **Out-of-scope trust boundaries**: Z3 proves mathematical models of protocol invariants rather than mechanized whole-program equivalence of CPython or compiled machine code; OS kernel/POSIX filesystem semantics, hardware/FPU integrity, CPython runtime correctness, sender authentication, and concurrent external mutation while a `Batch` is open remain trusted outside the verification boundary.

## Performance

The [AGBUF001 cross-format benchmarks](benchmarks/reports/agbuf001-cross-format/README.md) ran the updated `binary.py` and `handoff.py` suites on the canonical wire format and minimized TCB (Apple M4 Pro, CPython 3.14.3, 10 rounds per cell). On 100,000 small integers (pack, verify, and single-column sum), AgentBuf finished in **18.295 ms** (pure Python) and **9.489 ms** (auto native), compared with `38.864 ms` for `struct`, `40.124 ms` for Arrow IPC, `44.174 ms` for Protobuf, and `71.321 ms` for MessagePack. On the 1,000,000-row two-process file handoff, AgentBuf finished in **414.74 ms** (pure Python) and **310.47 ms** (auto native), compared with `660.95 ms` for Arrow IPC, `900.40 ms` for MessagePack, `1,067.96 ms` for JSON rows, and `1,624.11 ms` for JSON objects.

See [benchmarks/README.md](benchmarks/README.md) and the [AGBUF001 agent and system ablation report](benchmarks/reports/agbuf001-ablation/README.md) for stage-level attribution, jitter auditing, and reproduction commands:

- **Where `publish()` spends time (`auto` native vs. pure Python)**: On `100,000` `small` rows (`3.0667 ms` total), `auto` spends `49.5%` encoding (`1.5191 ms`), `17.9%` in SHA-256 (`0.5477 ms`), `11.4%` in `fchmod`+`fsync`+`close` (`0.3493 ms`), `10.9%` in `os.link`+`unlink` (`0.3347 ms`), and `6.1%` in write/flush (`0.1862 ms`), whereas pure Python spends `94.1%` in row encoding (`12.8851 ms` total). At `1,000,000` rows (`22.7650 ms`), encode (`67.6%`) and SHA-256 (`23.0%`) dominate (`fsync` `1.2%`, `link` `1.4%`); at `100` rows (`0.5218 ms`), POSIX metadata (`59.4%` link/unlink, `15.0%` fsync, `15.6%` write) dominates. On `100,000` `mixed` rows, C++23 `all_finite_doubles` cuts float checks from `3.0305 ms` to `0.0271 ms` (**112×**).
- **Cold subprocess startup vs. resident workers (`auto`)**: Across `100–100,000`-row cold two-process file handoffs, Python startup, module import, and pipe framing account for `78.4%–98.0%` of wall time (`66.97–83.636 ms` vs. `1.098–13.905 ms` in persistent workers, **6.0×–61.0×** faster; `159.667 ms` vs. `88.659 ms` at `1,000,000` rows).
- **Linux CI verification ([Run `50803247757`](benchmarks/reports/agbuf001-linux-ci/README.md), `Linux 7.0.0-1024-azure` x86_64, CPython 3.14.3)**: On `AMD EPYC 9V45`, `mincore` verified `0 / 4,151` 4-KiB pages cold (`48.998 ms` verify) vs. `4,151 / 4,151` warm (`8.545 ms`), 100k small ints finished in **`20.499 ms`** (pure) / **`6.453 ms`** (auto native) vs. `46.563–79.836 ms` for `struct`/Arrow/Protobuf/MessagePack, and the 1M-row file handoff finished in **`636.75 ms`** (pure) / **`408.81 ms`** (auto native, `6.597 ms` `mmap` column sum) vs. `1,147.19–2,373.74 ms` for MessagePack/Arrow/JSON. On `Intel Xeon 6973P-C`, Azure virtual-disk `fsync` accounts for `70.1%`–`76.6%` of large `publish()` latency and `82.91 ms` cold Python import leaves resident workers **14.7×–238.5×** faster at `100–100,000` rows.

Use `column` or `scan` for bounded memory; contiguous slices and `to_list` unpack directly into a list and allocate all selected rows.

## FAQ

### Why not use JSON, CSV, or `pickle` between Python tools or agents?

JSON and CSV carry no built-in binary width, unit verification, or SHA-256 integrity binding, and parsing large JSON arrays inflates consumer RSS (`236.9–384.6 MiB` for 1M rows vs. `43.2 MiB` for AgentBuf). `pickle` executes arbitrary code during deserialization and is unsafe across untrusted or agent-driven boundaries. AgentBuf reads passive fixed-width bytes through strict schema and range checks.

### How does AgentBuf handle missing values or NaN?

`d` columns strictly reject `NaN` and `±Infinity` on both encoding and decoding (`ValueDomainError`). Represent optional or missing measurements with an explicit validity flag column such as `("score_valid", "b", "flag")` and filter placeholder rows before aggregation.

### When is the optional `agentbuf-native` C++23 extension used?

The core `agentbuf` wheel works standalone with zero native dependencies. If `agentbuf-native` is installed, AgentBuf keeps batches at or below `16,384` rows on the pure-Python path (avoiding `dlopen` startup cost) and lazy-loads `_native` above `16,384` rows. Long-lived worker processes can call `agentbuf.preload()` once at startup to accelerate small batches too.

### How does `open_verified` defend against path traversal and symlinks?

Callers supply a trusted `root` directory independently of the message. Before path normalization, `open_verified` splits the relative `path` on `/`, rejects empty segments, `.`, `..`, backslashes, and control characters, traverses directories with `O_DIRECTORY | O_NOFOLLOW`, opens the target with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, and verifies `S_ISREG` so FIFOs or device nodes cannot block the reader.

## License

Licensed under the [Apache License 2.0](LICENSE).
