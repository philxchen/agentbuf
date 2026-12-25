<div align="center">

<img src="https://raw.githubusercontent.com/philxchen/agentbuf/main/assets/logo.svg" width="128" height="128" alt="AgentBuf logo">

# AgentBuf

**Pass 222-byte JSON references instead of 50 MB arrays between Python tools and AI agents.**

[![PyPI](https://img.shields.io/pypi/v/agentbuf?color=3776AB&logo=pypi&logoColor=white)](https://pypi.org/project/agentbuf/)
[![CI](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml/badge.svg)](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml)
[![Linux Benchmarks](https://github.com/philxchen/agentbuf/actions/workflows/benchmark.yml/badge.svg)](https://github.com/philxchen/agentbuf/actions/workflows/benchmark.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/philxchen/agentbuf/badge)](https://scorecard.dev/viewer/?uri=github.com/philxchen/agentbuf)
[![Python 3.11-3.15](https://img.shields.io/badge/python-3.11--3.15-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Zero Runtime Deps](https://img.shields.io/badge/dependencies-zero%20%28stdlib%29-00B8E6)](pyproject.toml)
[![Protocol AGBUF001 v1](https://img.shields.io/badge/wire-AGBUF001%20v1-FF7A1A)](PROTOCOL.md)
[![Verified: Z3 + Hypothesis + ASan](https://img.shields.io/badge/verified-Z3%20%2B%20Hypothesis%20%2B%20ASan-10B981)](verification/README.md)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-0F172A)](LICENSE)

English · [简体中文](README.zh-CN.md) · [Wire Protocol (`AGBUF001`)](PROTOCOL.md) · [Native C++23](native/README.md) · [Benchmarks](benchmarks/README.md) · [Verification](verification/README.md) · [Security](SECURITY.md) · [Examples](examples/) · [Changelog](CHANGELOG.md)

</div>

AgentBuf is a binary exchange library for fixed-width numeric tables in Python. A producer packs rows into canonical `AGBUF001` bytes (a 40-byte header followed by contiguous little-endian records, in memory or a read-only shared file) and emits a 5-key JSON `Reference`. The consumer verifies column names, types, order, units, byte size, finite IEEE 754 floats, and full SHA-256 before reading row 0.

## Why AgentBuf

Passing 100,000 to 1,000,000 numeric rows (timings, sensor readings, telemetry samples, evaluation metrics) across Python tools or LLM orchestrators as inline JSON or CSV runs into five problems on the repository's 4-column timing workload (Apple M4 Pro, CPython 3.14.3, plus live OpenAI `gpt-6.2-sol` Responses API evaluation):

| What breaks with inline JSON or CSV | How AgentBuf handles it |
| --- | --- |
| 1M rows of JSON objects bloat pipes or agent prompts to 51.7 MB (20.7 MB CSV) | The control channel carries only a 222-byte JSON `Reference` while binary data stays in a shared file or buffer (99.900%–99.999% smaller context at 10k–1M rows) |
| Even on 100–500 irregular rows, inline CSV/JSON forces `gpt-6.2-sol` to burn `13,665–19,063` total tokens (`4,839–5,027` internal reasoning tokens) and `37.7–38.6 s` on 500 random rows | Passing an `agentbuf_ref` cuts total tokens by **96.4%–97.4%** (`491` tokens, **`0` reasoning tokens**), cuts 500-row E2E latency **16.3x–16.7x** (`2.31 s`), and catches **100%** of silent `ms` → `us` unit drift ([report](benchmarks/reports/agbuf001-llm-gpt62-sol/README.md)) |
| `json.loads()` on 1M object rows pushes consumer peak RSS to 384.6 MiB | Files over 1 MiB open via read-only `mmap`; `column()` and `scan()` unpack lazily in O(1) extra memory (43.2 MiB consumer RSS at 1M rows) |
| Unit shifts (`ms` to `us`), `NaN` values, symlinks, and truncated files slip past (`3/16` caught by naive CSV, `2/16` by naive JSON, `2/8` by naive ref-JSON) | The consumer enforces its own `expected_schema`, derived byte count, finite IEEE 754 doubles, POSIX `O_NOFOLLOW` traversal, and SHA-256 (`24/24` adversarial cases rejected) |
| Native columnar stacks pull in third-party wheels and add 210–504 ms startup on small batches | The `agentbuf` wheel uses only the Python 3.11+ standard library (`dependencies = []`), with optional `agentbuf-native` C++23 acceleration above 16,384 rows |

```text
Producer tool ──writes──▶ Shared file (AGBUF001: 40 B header + little-endian rows, 0o400, os.link)
      │
      └──222 B JSON Reference──▶ Agent or pipe (no raw table in prompt)
                                       │
                                       ▼
Consumer tool ◀──verifies── expected_schema + units + byte size + SHA-256 + finite floats
                                       │
                                       ▼
                              Lazy mmap query (O(1) memory) ──▶ Summary or .code error to model
```

## Quick start

Install from PyPI (zero runtime dependencies; add `agentbuf-native` for optional C++23 acceleration):

```sh
uv pip install agentbuf
# Optional C++23 accelerator:
uv pip install agentbuf agentbuf-native
```

Or run directly from a Git checkout with [uv](https://docs.astral.sh/uv/) (in-memory buffer serialization with `pack_rows` and `read_buffer`):

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B - <<'PY'
from agentbuf import dump_ref, pack_rows, read_buffer

# Producer
schema = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
rows = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]
payload, ref = pack_rows(schema, rows)
message = dump_ref(ref)

# Consumer: define expected units independently.
expected = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
with read_buffer(payload, message, expected_schema=expected) as batch:
    assert batch[0][0] == 9007199254740993
    print(f"{len(batch)} rows, {sum(batch.column('ms'))} ms")
PY
```

```text
2 rows, 59 ms
```

This emits 80 bytes of binary table data and 178 bytes of JSON. Across processes without shared storage, send both parts over your own framing (258 bytes before framing).

### Shared files on macOS and Linux

When producer and consumer share a local directory, only the JSON reference crosses the pipe or agent channel. Each consumer still reads and hashes the full file during verification.

```python
from tempfile import TemporaryDirectory
from agentbuf import dump_ref, open_verified, publish

with TemporaryDirectory() as root:
    message = dump_ref(publish(root, "demo.bin", schema, rows))
    with open_verified(root, message, expected_schema=expected) as batch:
        assert sum(batch.column("ms")) == 59
```

Choose a trusted `root` independently of the message and create parent directories first. `publish` streams into a temporary `0o600` file, switches it to `0o400`, calls `fsync` when `sync=True` (default), and commits via `os.link`. For ephemeral same-host handoffs on high-latency cloud disks, pass `sync=False` (or place `root` on `tmpfs` such as `/dev/shm`) to skip the file `fsync` barrier while keeping `0o400`, exclusive hard-link commits, and full consumer verification. If the target already exists, `publish` raises `FileExistsError` and leaves the existing file untouched. If unlinking the temporary name or closing the directory fails after `os.link` commits, `PublishCommittedError.ref` identifies the published file. Keep files immutable until all readers close their batches; retention cleanup belongs to the caller.

### Two-process handoff

Pipe [producer.py](examples/producer.py) into [consumer.py](examples/consumer.py). The producer writes one compact JSON reference to stdout. The consumer reads stdin to EOF, verifies the file against its own root, schema, and expected row count (2 or 1,000,000), and prints only the aggregate summary.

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

The pipes carry 192 bytes and 222 bytes; `$root` holds `batches/demo.bin` (80 B) and `runs/timing.bin` (17,000,040 B). Use a fresh directory per run. On verification failure, the consumer exits nonzero and prints only the error code or exception name to stderr. See [test_handoff.py](tests/test_handoff.py) for tampered data, shifted unit, and wrong row count cases.

### MCP tool-to-tool handoff and resident stdio MCP server

[mcp_server.py](examples/mcp_server.py) is a pure-stdlib resident stdio Model Context Protocol (MCP) JSON-RPC 2.0 server that calls `agentbuf.preload()` once at startup and exposes five composable tools (`collect_telemetry`, `filter_telemetry`, `summarize_telemetry`, `inspect_workspace`, `prune_workspace`) over a server-owned workspace so raw numeric tables never enter the LLM context window:

```json
{
  "mcpServers": {
    "agentbuf": {
      "command": "python3",
      "args": ["-B", "examples/mcp_server.py", "--no-sync", "--max-workspace-files", "32"]
    }
  }
}
```

Pass `--root /path/to/workspace` to persist files across sessions (omitting `--root` uses a per-session `TemporaryDirectory` cleaned up on exit), `--max-workspace-files` / `--max-workspace-bytes` for automatic `SIGBUS`-safe unlink retention, and omit `--no-sync` when per-file `fsync` durability is required. Within a resident server session, `filter_telemetry` and `summarize_telemetry` accept `reference` as a raw compact 5-key JSON string, a structured 5-key JSON object (avoiding string escaping), or a server-issued handle (`runs/<batch_id>.bin` / `<batch_id>`, avoiding `sha256` transcription while still running full `open_verified()` checks), and errors include a `detail:` diagnostic block alongside the canonical error code. For a standalone one-shot simulation, [mcp_tools.py](examples/mcp_tools.py) demonstrates a single collect-and-summarize round-trip (including `--tamper-unit` for `ms` $\rightarrow$ `us` interception):

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B examples/mcp_tools.py --rows 1000000
PYTHONPATH=src uv --no-cache run --no-project python -B examples/mcp_tools.py --rows 1000 --tamper-unit
```

## Format comparison

Measured on the 4-column integer timing workload (`Apple M4 Pro`, `macOS 27.3` arm64, `CPython 3.14.3`, 10 trials per cell, uncompressed payloads, full consumer validation under `AGBUF001` and 5-key `version: 1` references). See the [AGBUF001 cross-format report](benchmarks/reports/agbuf001-cross-format/README.md) and [Linux CI report](benchmarks/reports/agbuf001-linux-ci/README.md) for all workloads and methodology.

| Format | Runtime deps | 1M file / ref size | 100k in-memory (pack+verify+sum) | 1M two-process handoff | Consumer RSS (1M) | Built-in schema, unit, & SHA-256 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| **AgentBuf (pure Python)** | Python stdlib only | 17,000,040 B / 222 B | 18.295 ms | 414.74 ms | 43.2 MiB | Yes (`schema_mismatch`, `digest_mismatch`, finite `d`) |
| **AgentBuf (auto native)** | Python stdlib + optional C++23 | 17,000,040 B / 222 B | **9.489 ms** | **310.47 ms** | 43.2 MiB | Yes (`schema_mismatch`, `digest_mismatch`, finite `d`) |
| JSON row array | Python stdlib | 22,670,001 B / 222 B | — | 1,067.96 ms | 236.9 MiB | Custom envelope required |
| JSON object array | Python stdlib | 51,670,001 B / 222 B | — | 1,624.11 ms | 384.6 MiB | Custom envelope required |
| MessagePack | Third-party package | 11,848,005 B / 222 B | 71.321 ms | 900.40 ms | 197.5 MiB | Custom envelope required |
| Protobuf | Third-party + codegen | 961,616 B + 208 B (100k small) | 44.174 ms | — | 85.3 MiB (100k mem) | Custom envelope required |
| Apache Arrow IPC | Third-party native (`pyarrow`) | 17,035,712 B / 222 B | 40.124 ms | 660.95 ms | 84.3 MiB | Custom envelope required |

When not to use AgentBuf: if you pass small text summaries or fewer than 100 rows, plain JSON finishes faster (`37.13 ms` vs. `51.09 ms` at 100 rows on macOS) without binary framing. If downstream code runs vectorized NumPy or Arrow kernels across millions of values, Arrow IPC avoids Python per-row loops (`0.176–0.201 ms` column sum at 1M rows vs. `54.369 ms` Python `sum()` on macOS). If you need cross-language RPC with variable-length strings or optional fields, use Protobuf.

## What the consumer verifies

Every JSON reference has exactly five keys: `version` (`1`), `path` (`null` for buffers, relative POSIX string for files), `schema` (1 to 256 `(name, type_code, unit)` triples using exact `tuple` or `list`), `rows`, and `sha256` (64 lowercase hex digits).

| Type code | Value | Bytes |
| --- | --- | ---: |
| `b`, `h`, `i`, `q` | Signed two's complement integers | 1, 2, 4, 8 |
| `d` | Finite IEEE 754 `binary64` | 8 |

Integer columns require exact built-in `int` values in range. `d` columns accept finite built-in `float` or an `int` whose conversion to IEEE 754 `binary64` is exact (`float(v) == v`). Signed zero (`-0.0`) and subnormals (`5e-324`) are preserved; `bool`, numeric subclasses, `None`, `NaN`, and `±Infinity` are rejected on both encoding and decoding.

`read_buffer` and `open_verified` run a fixed 9-step verification pipeline before returning a `Batch`: caller inputs, `expected_schema`, `parse_ref` (rejecting BOMs, duplicate keys, and non-standard JSON constants), transport `path` match, `ref.schema == expected_schema`, derived byte count (`40 + rows * W`), regular-file / size check, exact 40-byte `AGBUF001` header (`b"AGBUF001" + schema_sha256`), and a single chunked scan verifying SHA-256 and finite doubles (`IntegrityError("digest_mismatch")` takes precedence over `ValueDomainError("nonfinite_double")`). If a producer changes a unit from `ms` to `us` and recomputes the digest, the consumer raises `StructureError("schema_mismatch")`.

Trust boundary: SHA-256 detects tampering relative to a trusted reference, not sender identity. If an attacker can replace both the file and the reference, authenticate the sender out of band. Keep shared files unchanged while any reader holds an open `Batch`.

## API at a glance

| Call | Behavior |
| --- | --- |
| `pack_rows(schema, rows, *, max_bytes=8_388_608)` | Consumes `rows` in one pass and returns `(bytes, Reference)`. Stops at the first excess row. |
| `read_buffer(payload, ref, *, expected_schema, max_bytes=8_388_608)` | Verifies exact `bytes` against a `Reference` (`path=None`) or raw JSON `str`/`bytes`. Plain `dict` raises `TypeError`. |
| `publish(root, path, schema, rows, *, sync=True)` | Streams rows to a `0o400` read-only file under `root`, calls `fsync` when `sync=True`, and commits via `os.link`. |
| `open_verified(root, ref, *, expected_schema, max_bytes=268_435_456)` | Traverses directories with `O_DIRECTORY \| O_NOFOLLOW`, opens with `O_RDONLY \| O_NOFOLLOW \| O_NONBLOCK`, checks `S_ISREG`, and verifies before exposing rows. |
| `prune(root, directory=None, *, max_age_s=None, max_bytes=None, max_files=None, orphan_age_s=None)` | Unlinks aged or excess `AGBUF001` files (and aged `.agentbuf-*` orphans when `orphan_age_s` is set) inside one pinned directory without truncating open `mmap` files. |
| `dump_ref(ref)` / `parse_ref(raw, *, max_ref_bytes=131_072)` | Serializes or strictly parses UTF-8 JSON references, rejecting duplicate keys at any depth. |
| `batch[i]` / `batch[start:stop]` | Returns a row tuple or a list of rows; supports negative indices and rejects `bool`. |
| `batch.column(name, *, start=None, stop=None)` | Yields scalar column values lazily in O(1) extra space. |
| `batch.scan(columns=None, *, start=None, stop=None)` | Yields tuples in schema order (`to_list(...)` materializes the selection). |
| `preload(*, required=False)` | Eagerly loads `agentbuf-native` in long-lived workers; raises `ImportError` if missing and `required=True`. |

Manage `Batch` instances with `with`. After closing, metadata (`schema`, `rows`, `nbytes`, `sha256`, `closed`) and `len(batch)` remain readable, while reading rows or advancing unfinished iterators raises `ValueError`. Both `agentbuf` and `agentbuf-native` ship PEP 561 `py.typed` markers for static type checkers. All protocol errors inherit from `AgentBufError` with one of the 31 closed `.code` strings documented in [PROTOCOL.md](PROTOCOL.md) (`VersionError`, `StructureError`, `PathError`, `LimitError`, `IntegrityError`, `ValueDomainError`, `PublishCommittedError`).

## Limits and non-goals

- Memory batches (`pack_rows` / `read_buffer`) default to 8 MiB including the 40-byte header; set `max_bytes` on both sides to raise or lower the budget.
- `parse_ref` defaults to 128 KiB of UTF-8 JSON. Schemas allow 1 to 256 fields and at most 65,536 canonical UTF-8 JSON bytes.
- `open_verified` defaults to 256 MiB (`max_bytes=None` disables the cap). Files over 1 MiB use read-only `mmap`. `publish` requires a local filesystem supporting hard links.
- Non-goals in core `AGBUF001`: variable-length strings, nested objects, built-in compression, network transport, and out-of-band sender authentication. Missing values are modeled with an explicit validity flag column (such as `("score_valid", "b", "flag")`). Callers manage workspace retention explicitly via `prune()` or session-scoped temporary directories.

## Local build and installation

Run from a Git checkout with [uv](https://docs.astral.sh/uv/). `scripts/check_release.py` audits the repository, builds the pure standard-library wheel in an isolated temporary directory, runs all tests against only that installed wheel, and copies the verified wheel to `dist/`. You can also build the optional `agentbuf-native` C++23 wheel from `native/` (requires a C++23 compiler and matching CPython headers).

```sh
uv run --no-project python -B scripts/check_release.py
uv venv .venv
uv pip install --no-index --no-deps dist/agentbuf-0.2.0-py3-none-any.whl
# Optional C++23 acceleration package:
uv build --no-build-isolation --wheel --out-dir dist native
uv pip install --no-index --no-deps dist/agentbuf_native-*.whl
.venv/bin/python -I -c 'import agentbuf; print(agentbuf.__file__)'
```

If `agentbuf-native` is installed, batches up to 16,384 rows stay on pure Python to avoid `dlopen` latency on short calls, and larger batches lazy-load `_native`. Resident workers can call `agentbuf.preload()` once at startup to accelerate small batches too. Pure Python and free-threaded builds omit `_native` automatically. [CI](.github/workflows/ci.yml) runs across CPython 3.11–3.15 on macOS and Linux.

## Stage-level performance and ablations

Detailed stage decompositions, jitter audits, and pooled CSVs live in [benchmarks/README.md](benchmarks/README.md), [agbuf001-ablation](benchmarks/reports/agbuf001-ablation/README.md), [agbuf001-linux-ci](benchmarks/reports/agbuf001-linux-ci/README.md), [agbuf001-linux-durability](benchmarks/reports/agbuf001-linux-durability/README.md), [agbuf001-linux-mcp](benchmarks/reports/agbuf001-linux-mcp/README.md), and [agbuf001-llm-gpt62-sol](benchmarks/reports/agbuf001-llm-gpt62-sol/README.md).

On Apple M4 Pro (CPython 3.14.3):

- In `publish()` at 100,000 `small` rows (`3.0667 ms` total with `auto` native), encoding takes 49.5% (`1.5191 ms`), SHA-256 takes 17.9% (`0.5477 ms`), `fchmod`+`fsync`+`close` takes 11.4% (`0.3493 ms`), `os.link`+`unlink` takes 10.9% (`0.3347 ms`), and writes take 6.1% (`0.1862 ms`), compared with 94.1% encoding in pure Python (`12.8851 ms` total). At 1,000,000 rows (`22.7650 ms`), encode (67.6%) and SHA-256 (23.0%) dominate (`fsync` 1.2%, `link` 1.4%); at 100 rows (`0.5218 ms`), POSIX metadata (`os.link`+`unlink` 59.4%, `fsync` 15.0%, write 15.6%) dominates.
- On 100,000 `mixed` rows (including a `d` column), C++23 `all_finite_doubles` cuts float validation from `3.0305 ms` to `0.0271 ms` (112x).
- In cold two-process handoffs (`auto`, 100–100,000 rows), Python startup, module import, and pipe framing take 78.4%–98.0% of wall time (`66.970–83.636 ms` cold vs. `1.098–13.905 ms` in persistent workers, 6.0x–61.0x faster; `159.667 ms` vs. `88.659 ms` at 1M rows).

On Linux CI (GitHub Actions x86_64, CPython 3.14.3):

- On Azure `AMD EPYC 9V45` (Run `50803247757`, `clang 21.1.8`), `mincore` verified 0/4,151 4-KiB pages resident before cold `open_verified` (`48.998 ms` verify) vs. 4,151/4,151 warm (`8.545 ms`). 100k small ints in memory finished in `20.499 ms` pure / `6.453 ms` auto native (vs. `46.563–79.836 ms` for `struct`, Arrow IPC, Protobuf, and MessagePack). The 1M-row file handoff finished in `636.75 ms` pure / `408.81 ms` auto native (`6.597 ms` `mmap` column scan vs. `35.875 ms` pure), compared with `1,147.19–2,373.74 ms` for MessagePack, Arrow IPC, and JSON.
- On Azure `Intel Xeon 6973P-C` (Run `50803247757`), virtual-disk `fsync` takes 70.1%–76.6% of large `publish()` latency, and `82.91 ms` cold Python + import time makes resident workers 14.7x–238.5x faster at 100–100,000 rows (`1.080–19.016 ms` vs. `257.590–279.595 ms`).
- On AWS `Intel Xeon 6975P-C` (`Linux 7.0.0-1021-aws`, Run `51600696894`, [agbuf001-linux-durability](benchmarks/reports/agbuf001-linux-durability/README.md)), same-host paired `publish(..., sync=False)` on `ext4` matches `/dev/shm` (`tmpfs`) within `0.01–0.20 ms` across 100–1,000,000 rows (`resident`: 2.73x / -63.3% at 100 rows with IQR falling from 30.8% to 3.6%, 1.49x / -32.7% at 10k rows, 1.16x–1.20x at 100k rows), while cold `import agentbuf` takes `28.40–28.67 ms` (`~19.9 ms` above bare Python; `preload()` adds `~1.0 ms`).
- On Azure `AMD EPYC 7763` (`Linux 7.0.0-1024-azure`, Run `51618206358`, [agbuf001-linux-mcp](benchmarks/reports/agbuf001-linux-mcp/README.md)), keeping `examples/mcp_server.py` resident (`preload=True`, `sync=False`) speeds up full two-tool JSON-RPC 2.0 handoffs by **415.47x** at 100 rows (`0.693 ms` vs. `287.919 ms`), **85.87x** at 10,000 rows (`3.370 ms`), **11.75x** at 100,000 rows (`26.606 ms`), and **2.14x** at 1,000,000 rows (`252.750 ms`) with constant `238–242 B` references.

### Live LLM token & latency ablation (`gpt-6.2-sol`)

Measured on OpenAI's Responses API (`/v1/responses`, default `reasoning_effort`, [agbuf001-llm-gpt62-sol](benchmarks/reports/agbuf001-llm-gpt62-sol/README.md)) across the `realistic` suite (`sum_100_random`, `sum_500_random`, and `silent_unit_drift_100`):

| Arm | Accuracy | Silent `ms`→`us` Trap | Prompt Tokens | Reasoning Tokens | Total Tokens | Mean E2E Latency |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `inline_csv` | 2/3 (66.7%) | 1,000x unit error | 8,597 | 5,027 | 13,665 | 20.57 s |
| `inline_json_objects` | 2/3 (66.7%) | 1,000x unit error | 14,182 | 4,839 | 19,063 | 19.85 s |
| **`agentbuf_ref`** | **3/3 (100.0%)** | **Intercepted (`schema_mismatch`)** | **432** (-95.0% / -97.0%) | **0** | **491** (**-96.4% / -97.4%**) | **2.04 s** (**9.7x–10.1x**) |

On `sum_500_random` alone, `agentbuf_ref` runs `publish` + `open_verified` + `sum` locally in `5.20 ms` and cuts total tokens **81.4x** (`164` vs. `13,350` JSON / `9,249` CSV) and E2E latency **16.3x–16.7x** (`2.31 s` vs. `37.71–38.63 s`).

## Tests and verification

Run the deterministic standard-library test suite and resource boundary checks:

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_storage_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_handoff.py
```

The resource scripts verify the 8 MiB memory budget, stream 1,000,000 rows plus a sparse 256 MiB boundary check, and keep each piped process under 8 MiB of traced Python allocations after imports (reporting peak RSS in bytes on macOS and KiB on Linux).

Optional verification tooling lives under [verification/](verification/README.md) so `agentbuf` and `agentbuf-native` carry zero test or solver dependencies:

| Layer | Script | What it checks |
| --- | --- | --- |
| Z3 SMT proofs | [formal_proofs.py](verification/formal_proofs.py) | Arithmetic/offset bounds (`1..256` columns, `u64` safety, `1 MiB` chunk alignment), `PY_SSIZE_T_MAX` capacity, IEEE 754 `binary64` bitmasks, 9-step precedence, POSIX publish sync/durability, `prune()` unlink-only retention safety, 10 anti-vacuous negative mutations, and model-to-code conformance |
| Hypothesis differential tests | [test_properties.py](verification/test_properties.py) | Random schemas, mixed iterables, `NATIVE_THRESHOLD` boundaries, all 6 native symbols vs. pure Python, 31 closed `.code` errors, `Batch`/`mmap` close invalidation, and CPython refcount stability |
| Sanitizers and C++23 fuzzing | [run_sanitizers.py](verification/run_sanitizers.py), [fuzz_native.cpp](verification/fuzz_native.cpp) | `_native.cpp` compiled with `-fsanitize=address,undefined` and kernel fuzzing over the shared [`_kernels.hpp`](native/src/agentbuf_native/_kernels.hpp) header |

Z3 verifies mathematical models of the protocol rather than whole-program CPython or machine code; OS kernel/POSIX semantics, CPU FPU hardware, CPython/stdlib correctness, out-of-band sender authentication, and concurrent external mutation of open files remain outside the verification boundary. See [verification/README.md](verification/README.md) for reproduction commands.

### Supply-chain and release verification

Releases are published from signed Git tags via keyless OIDC Trusted Publishing (separate `pypi` and `pypi-native` approval environments, zero long-lived API tokens), with PyPI PEP 740 Sigstore attestations, GitHub SLSA Build Provenance attestations, and immutable GitHub Releases. To verify downloaded wheels or source archives independently:

```sh
# 1) Verify PyPI PEP 740 Sigstore provenance directly against PyPI
uvx pypi-attestations verify pypi --repository https://github.com/philxchen/agentbuf pypi:agentbuf-0.2.0-py3-none-any.whl

# 2) Verify GitHub SLSA Build Provenance (for releases attaching artifacts & SHA256SUMS)
gh attestation verify agentbuf-*.whl --repo philxchen/agentbuf

# 3) Verify the SSH-signed release tag in Git
git tag -v v0.2.0
```

See [SECURITY.md](SECURITY.md) for the full threat model and verification details.

## FAQ

**Why not use `pickle`, JSON, or CSV?**
`pickle` executes arbitrary code during deserialization and is unsafe across untrusted boundaries. JSON and CSV lack wire width checks, unit enforcement, and SHA-256 verification, and blow up consumer RSS on large tables (236.9–384.6 MiB for 1M rows vs. 43.2 MiB for AgentBuf).

**How do I represent missing values or `NaN`?**
`d` columns reject `NaN` and `±Infinity` on both encoding and decoding (`ValueDomainError`). Add a validity flag column such as `("score_valid", "b", "flag")` and filter placeholder rows before aggregating.

**How does `open_verified` block path traversal and blocking FIFOs?**
Callers pass a trusted `root` independently of the message. Before normalizing paths, `open_verified` splits `path` on `/`, rejects empty segments, `.`, `..`, backslashes, control characters, surrogates, and >255-byte segments, walks parent directories with `O_DIRECTORY | O_NOFOLLOW`, opens the target with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, and verifies `S_ISREG` on the open descriptor.

## License

Licensed under the [Apache License 2.0](LICENSE).
