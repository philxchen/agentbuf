<div align="center">

<img src="assets/logo.svg" width="128" height="128" alt="AgentBuf logo">

# AgentBuf: Pass a reference, not the table

**Pass fixed-width numeric tables between local Python tools by verified reference instead of pasting raw rows into agent prompts or MCP messages.**

[![PyPI](https://img.shields.io/pypi/v/agentbuf?color=3776AB&logo=pypi&logoColor=white)](https://pypi.org/project/agentbuf/)
[![CI](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml/badge.svg)](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml)
[![Python 3.11-3.15](https://img.shields.io/badge/python-3.11--3.15-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Zero Runtime Deps](https://img.shields.io/badge/dependencies-zero%20%28stdlib%29-00B8E6)](pyproject.toml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-0F172A)](LICENSE)

English · [简体中文](README.zh-CN.md) · [Wire Protocol (`AGBUF001`)](PROTOCOL.md) · [Cookbook](docs/cookbook.md) · [`llms.txt`](llms.txt) · [Native C++23](native/README.md) · [Benchmarks](benchmarks/README.md) · [Verification](verification/README.md) · [Security](SECURITY.md) · [Examples](examples/)

</div>

When one local Python tool collects a numeric table (request latencies, sensor readings, benchmark metrics) and another tool needs the original rows—because the filter window or threshold is only chosen afterward—the model only needs to decide what happens next, not copy thousands of rows through its context.

AgentBuf writes an immutable little-endian binary table (`AGBUF001`) to a shared local directory and passes a compact 5-key JSON `Reference`. The receiving tool opens the file read-only and verifies its own independently declared `expected_schema`, byte size, finite IEEE 754 floats, and full SHA-256 digest before reading row 0. Core `agentbuf` uses only the Python 3.11+ standard library (`dependencies = []`), with an optional C++23 accelerator (`agentbuf-native`) and a pure-stdlib stdio MCP reference server in [examples/mcp_server.py](examples/mcp_server.py).

> **Don't overcomplicate simple cases**: If your first tool already knows the summary needed next, just return the summary. If both tools run in the same Python process, pass ordinary objects.

## How it works: `collect → filter → summarize`

Consider a multi-step telemetry workflow where Tool 1 cannot pre-summarize because the user or agent chooses the filter criteria afterward (for example: *"keep only successful requests slower than `250 ms`, then summarize them"*):

```text
1. collect_telemetry(rows=10_000)
   ├── writes 170,040 B immutable file (runs/run1.bin, 0o400, os.link)
   └── returns 218 B JSON Reference to agent / MCP control plane
           │
           ▼
2. filter_telemetry(reference, min_elapsed_ms=250, only_ok=True)
   ├── open_verified() checks expected_schema, POSIX path, finite floats, SHA-256
   ├── streams 2,500 matching rows to a new immutable file (runs/run1_slow_ok.bin, 42,540 B)
   └── returns 225 B derived Reference (raw rows never enter the prompt)
           │
           ▼
3. summarize_telemetry(derived_reference)
   ├── open_verified() reads lazily over read-only mmap (O(1) extra memory)
   └── returns only the compact JSON summary to the model
```

Actual control-plane messages exchanged in this run (using [examples/mcp_server.py](examples/mcp_server.py)):

**Step 1 output (`218 B` reference; `170,040 B` file stays on disk):**
```json
{"version":1,"path":"runs/run1.bin","schema":[["utc","q","unix_s"],["count","i","items"],["elapsed","i","ms"],["ok","b","bool"]],"rows":10000,"sha256":"86b117adac020eb393160c5ace1cef90b45f7db1e3b0371003bf8a5b751de968"}
```

**Step 2 output (`225 B` derived reference; `42,540 B` filtered file stays on disk):**
```json
{"version":1,"path":"runs/run1_slow_ok.bin","schema":[["utc","q","unix_s"],["count","i","items"],["elapsed","i","ms"],["ok","b","bool"]],"rows":2500,"sha256":"ca6488a504010f878af559bfd16ead4144364f122053cbb4d8208c4ac27974f1"}
```

**Step 3 output (returned to the model):**
```json
{"rows":2500,"selected_rows":2500,"total_elapsed_ms":937500,"mean_elapsed_ms":375.0,"min_elapsed_ms":251,"max_elapsed_ms":499,"ok_count":2500,"ok_rate":1.0,"sha256_prefix":"ca6488a504010f87"}
```

> **Where did the data go?** The JSON `Reference` keeps raw rows out of the model prompt or pipe, while the receiving tool reads the binary `AGBUF001` payload directly from a shared local directory (`open_verified`) or a separate byte channel (`read_buffer`).

## Why not just pass a file path?

Passing `/tmp/run1.json` between tools is easy to sketch and easy to break in production. AgentBuf puts a small, fail-closed contract around local file handoffs:

- **Catch schema and unit drift between evolving tools**: Suppose the upstream collector refactors a column order, changes an integer width, or switches `elapsed` from milliseconds (`ms`) to microseconds (`us`), while the downstream filter (`min_elapsed_ms=250`) still expects `ms`. With a plain CSV/JSON path, a fast `0.3 ms` (`300 us`) request silently trips the `>= 250` threshold and poisons the summary sent to the model. Because every AgentBuf consumer declares its own `expected_schema` (column names, types, order, and declared units), `open_verified` rejects the mismatch before reading row 0:
  ```text
  verification_failed:schema_mismatch
  detail:column 'elapsed' mismatch (unit expected 'ms', got 'us')
  ```
  *(Note: AgentBuf verifies the schema and units declared by the producer against `expected_schema`; it cannot infer physical units if a producer converts values while still labeling them `"ms"`.)*
- **Block partial writes, corrupted bytes, and `NaN` poisoning**: `publish` writes to a `0o600` temp file, switches it to `0o400`, calls `fsync` (when `sync=True`), and commits exclusively via `os.link` (never overwriting in place). Consumers check the exact derived byte size (`40 + rows * W`), 40-byte `AGBUF001` header, finite IEEE 754 `binary64` values, and full-payload SHA-256.
- **Prevent path traversal, blocking FIFOs, and `mmap` cleanup races**: Callers pass a trusted `root` independently of the message. `open_verified` walks directories with `O_DIRECTORY | O_NOFOLLOW`, opens with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, checks `S_ISREG`, and maps files >1 MiB read-only; `prune` cleans up aged/excess `AGBUF001` files via unlink-only `dir_fd` calls without truncating open `mmap` handles.

## Quick start

Install from PyPI (zero runtime dependencies; add `agentbuf-native` for optional C++23 acceleration):

```sh
uv pip install agentbuf
# Optional C++23 accelerator:
uv pip install agentbuf agentbuf-native
```

### 1. Two-process pipe handoff (no API key needed)

Pipe [examples/producer.py](examples/producer.py) into [examples/consumer.py](examples/consumer.py). Only the `222 B` JSON reference crosses the pipe while the `17,000,040 B` binary table stays in the shared directory:

```sh
root=$(mktemp -d) && mkdir "$root/batches" "$root/runs"
PYTHONPATH=src uv --no-cache run --no-project python -B examples/producer.py --root "$root" --million |
  PYTHONPATH=src uv --no-cache run --no-project python -B examples/consumer.py --root "$root" --million
# Output: 1000000 rows, sum(elapsed)=249500000 ms, sum(ok)=500000
```

On verification failure, the consumer exits nonzero and prints only the error code or exception name to stderr. See [tests/test_handoff.py](tests/test_handoff.py) for corrupted bytes, mismatched units, and wrong row counts.

### 2. Shared files on macOS and Linux (`publish` / `open_verified`)

```python
from tempfile import TemporaryDirectory
from agentbuf import dump_ref, open_verified, publish

# Producer
schema = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
rows = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]

with TemporaryDirectory() as root:
    message = dump_ref(publish(root, "demo.bin", schema, rows))  # 189 B JSON

    # Consumer declares expected_schema and trusted root independently.
    expected = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
    with open_verified(root, message, expected_schema=expected) as batch:
        assert batch[0][0] == 9007199254740993
        print(f"{len(batch)} rows, {sum(batch.column('ms'))} ms")
# Output: 2 rows, 59 ms
```

Create parent directories under `root` before publishing. For ephemeral same-host handoffs on high-latency cloud disks, pass `sync=False` (or place `root` on `tmpfs` such as `/dev/shm`) while keeping `0o400`, exclusive `os.link` commits, and full consumer verification. Existing targets raise `FileExistsError`; keep files unchanged until all readers close their batches.

### 3. In-memory buffer handoff (`pack_rows` / `read_buffer`)

Works on any Python 3.11+ environment (including Windows; no POSIX filesystem required) when tools exchange bytes over a pipe or separate byte channel:

```python
from agentbuf import dump_ref, pack_rows, read_buffer

payload, ref = pack_rows(schema, rows)
message = dump_ref(ref)  # 178 B JSON (path is null)

with read_buffer(payload, message, expected_schema=expected) as batch:
    assert sum(batch.column("ms")) == 59
```

### 4. Stdio MCP reference server (`examples/mcp_server.py`)

This repository includes a pure-stdlib resident stdio Model Context Protocol (MCP) JSON-RPC 2.0 reference server in [examples/mcp_server.py](examples/mcp_server.py). It calls `agentbuf.preload()` once at startup and exposes five composable tools (`collect_telemetry`, `filter_telemetry`, `summarize_telemetry`, `inspect_workspace`, `prune_workspace`) over a server-owned local workspace:

```json
{
  "mcpServers": {
    "agentbuf": {
      "command": "python3",
      "args": ["-B", "/absolute/path/to/agentbuf/examples/mcp_server.py", "--no-sync", "--max-workspace-files", "32"]
    }
  }
}
```

- Pass `--root /path/to/workspace` to persist files across sessions, or omit `--no-sync` when per-file `fsync` durability is required.
- For a standalone one-shot CLI demo (comparing reference bytes vs. equivalent inline JSON and testing an upstream `ms` → `us` schema mismatch), run:
  ```sh
  PYTHONPATH=src uv --no-cache run --no-project python -B examples/mcp_tools.py --rows 10000
  PYTHONPATH=src uv --no-cache run --no-project python -B examples/mcp_tools.py --rows 10000 --tamper-unit
  ```

### Integrating your own two tools (ownership checklist)

1. The deployment/runtime creates a trusted local `root` directory (never derive `root` from model output).
2. Tool A calls `publish(root, rel_path, schema, rows)` and returns `dump_ref(ref)` instead of raw rows.
3. The orchestrator passes that `Reference` to Tool B without letting the model rewrite paths, schema, or digests.
4. Tool B hardcodes or loads its own `expected_schema`, calls `open_verified(root, ref, expected_schema=...)`, and returns either a new derived `Reference` or the final compact summary.
5. The deployment owner cleans up aged or excess files via session temp dirs or `prune(root, ...)` once downstream consumers finish.

## When NOT to use AgentBuf

- **Tool 1 already knows the summary needed next**: return the summary directly instead of handing off raw rows.
- **Same Python process**: pass lists, tuples, arrays, or iterators directly in memory.
- **Small tables (<100 rows) or plain text**: JSON is simpler and faster (`37.13 ms` vs. `51.09 ms` at 100 rows in our macOS two-process benchmark).
- **Vectorized analytics over millions of values**: use Apache Arrow IPC or Parquet to avoid Python per-row loops (`0.176–0.201 ms` Arrow column sum at 1M rows vs. `54.369 ms` Python `sum()`).
- **Variable-length strings, nested objects, or cross-language RPC**: use Protobuf or JSON.
- **Cross-host shared paths**: `open_verified` expects a shared local filesystem (`root`); across hosts, transfer the `AGBUF001` bytes out-of-band and verify with `read_buffer`.

## Benchmarks and limits

All archived benchmarks include raw data, host metadata, `SHA256SUMS`, and pure-stdlib audit tests (`unittest discover -s benchmarks`). Reference bytes, binary file/payload bytes, and process peak RSS (`MiB`) are always reported separately.

### 1M-row two-process file handoff (`Apple M4 Pro`)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/handoff-1m-dark.svg">
  <img alt="1M-Row Two-Process Handoff Latency and Consumer Peak RSS on Apple M4 Pro" src="assets/handoff-1m-light.svg">
</picture>

Measured on the 4-column integer timing workload (`Apple M4 Pro`, `macOS 27.3` arm64, `CPython 3.14.3`, 10 trials per cell, uncompressed payloads, full consumer validation; see [agbuf001-cross-format](benchmarks/reports/agbuf001-cross-format/README.md) and [benchmarks/README.md](benchmarks/README.md) for stage breakdowns, Linux CI runs, and `mincore` page-residency checks):

| Format | Runtime deps | 1M file / pipe ref size | 100k in-memory (pack+verify+sum) | 1M two-process handoff | Consumer peak RSS (1M) | Built-in schema, unit, & SHA-256 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| **AgentBuf (pure Python)** | Python stdlib only | 17,000,040 B / 222 B | 18.295 ms | 414.74 ms | 43.2 MiB | Yes (`schema_mismatch`, `digest_mismatch`, finite `d`) |
| **AgentBuf (auto native)** | Python stdlib + optional C++23 | 17,000,040 B / 222 B | **9.489 ms** | **310.47 ms** | 43.2 MiB | Yes (`schema_mismatch`, `digest_mismatch`, finite `d`) |
| JSON row array | Python stdlib | 22,670,001 B / 222 B | — | 1,067.96 ms | 236.9 MiB | Custom envelope required |
| JSON object array | Python stdlib | 51,670,001 B / 222 B | — | 1,624.11 ms | 384.6 MiB | Custom envelope required |
| MessagePack | Third-party package | 11,848,005 B / 222 B | 71.321 ms | 900.40 ms | 197.5 MiB | Custom envelope required |
| Protobuf | Third-party + codegen | 961,616 B + 208 B (100k small) | 44.174 ms | — | 85.3 MiB (100k mem) | Custom envelope required |
| Apache Arrow IPC | Third-party native (`pyarrow`) | 17,035,712 B / 222 B | 40.124 ms | 660.95 ms | 84.3 MiB | Custom envelope required |

### Additional archived reports

- **Resident vs. cold stdio MCP server** ([agbuf001-linux-mcp](benchmarks/reports/agbuf001-linux-mcp/README.md), Azure Linux `AMD EPYC 7763`, `native-nosync`): Keeping `examples/mcp_server.py` resident eliminates repeated Python process startup and import overhead (`0.693 ms` resident vs. `287.919 ms` cold two-process spawn at 100 rows; `3.370 ms` vs. `289.373 ms` at 10k; `26.606 ms` vs. `312.653 ms` at 100k; `252.750 ms` vs. `541.528 ms` at 1M), while control-plane references stay `238–242 B` (`1,163–1,194 B` full two-call JSON-RPC wire) as binary payloads grow from `1,740 B` to `17,000,040 B`.
- **Publish durability & `tmpfs` (`/dev/shm`)** ([agbuf001-linux-durability](benchmarks/reports/agbuf001-linux-durability/README.md), AWS Linux `Intel Xeon 6975P-C`): Same-host paired `sync=True` vs. `sync=False` across `ext4` and `/dev/shm`.
- **Offline context & adversarial suite** ([agbuf001-ablation](benchmarks/reports/agbuf001-ablation/README.md)): Context-size matrix (`10–1M` rows), 24 defined adversarial cases (24/24 expected fail-closed outcomes for AgentBuf), and `publish()`/`open_verified()` stage breakdowns. Reproducible locally without an API key via `benchmarks/agent_ablation.py --mode offline`.
- **Archived LLM workflow case study** ([agbuf001-llm-gpt62-sol](benchmarks/reports/agbuf001-llm-gpt62-sol/README.md)): One-trial-per-task OpenAI `gpt-6.2-sol` case study comparing inline-table prompts against tool-side processing over references (documents end-to-end execution path differences and why synthetic `0..N-1` tasks behave differently from irregular telemetry; does not isolate AgentBuf's wire encoding alone).

## Format, verification, and limits

Every JSON reference has exactly five keys: `version` (`1`), `path` (`null` for buffers, relative POSIX string for files), `schema` (1 to 256 `(name, type_code, unit)` triples using exact `tuple` or `list`), `rows`, and `sha256` (64 lowercase hex digits).

| Type code | Value | Bytes |
| --- | --- | ---: |
| `b`, `h`, `i`, `q` | Signed two's complement integers | 1, 2, 4, 8 |
| `d` | Finite IEEE 754 `binary64` | 8 |

- **Strict value domain**: Integer columns require exact `int` in range; `d` columns accept finite `float` or an `int` where `float(v) == v`. Signed zero (`-0.0`) and subnormals (`5e-324`) are preserved; `bool`, numeric subclasses, `None`, `NaN`, and `±Infinity` are rejected on both encoding and decoding.
- **9-step verification pipeline**: `read_buffer` and `open_verified` check caller inputs, `expected_schema`, `parse_ref` (no BOMs, duplicate keys, or `NaN`/`Infinity`), `path` match, `ref.schema == expected_schema`, derived byte count (`40 + rows * W`), regular-file / size check, 40-byte `AGBUF001` header (`b"AGBUF001" + schema_sha256`), and a single chunked scan for SHA-256 and finite doubles (`IntegrityError("digest_mismatch")` takes precedence over `ValueDomainError("nonfinite_double")`).
- **Trust boundary**: SHA-256 detects tampering relative to a trusted reference, not sender identity. If an attacker can replace both the file and the reference, authenticate the sender out of band. Keep shared files unchanged while any reader holds an open `Batch`.
- **Defaults & non-goals**: Memory batches default to 8 MiB (`pack_rows` / `read_buffer`), `parse_ref` defaults to 128 KiB, `open_verified` defaults to 256 MiB (files >1 MiB use read-only `mmap`). Non-goals: variable-length strings, nested objects, built-in compression, network transport, and out-of-band sender auth. Model missing values with an explicit validity flag column such as `("score_valid", "b", "flag")`.

## API at a glance

| Call | Behavior |
| --- | --- |
| `pack_rows(schema, rows, *, max_bytes=8_388_608)` | Consumes `rows` in one pass and returns `(bytes, Reference)`. Stops at the first excess row. |
| `read_buffer(payload, ref, *, expected_schema, max_bytes=8_388_608)` | Verifies exact `bytes` against a `Reference` (`path=None`) or raw JSON `str`/`bytes`. Plain `dict` raises `TypeError`. |
| `publish(root, path, schema, rows, *, sync=True)` | Streams rows to a `0o400` read-only file under `root`, calls `fsync` when `sync=True`, and commits via `os.link`. |
| `open_verified(root, ref, *, expected_schema, max_bytes=268_435_456)` | Traverses directories with `O_DIRECTORY \| O_NOFOLLOW`, opens with `O_RDONLY \| O_NOFOLLOW \| O_NONBLOCK`, checks `S_ISREG`, and verifies before exposing rows. |
| `prune(root, directory=None, *, max_age_s=None, max_bytes=None, max_files=None, orphan_age_s=None)` | Unlinks aged or excess `AGBUF001` files (and aged `.agentbuf-*` orphans) inside one pinned directory without truncating open `mmap` files. |
| `dump_ref(ref)` / `parse_ref(raw, *, max_ref_bytes=131_072)` | Serializes or strictly parses UTF-8 JSON references, rejecting duplicate keys at any depth. |
| `batch[i]` / `batch[start:stop]` | Returns a row tuple or list of rows; supports negative indices and rejects `bool`. |
| `batch.column(name, *, start=None, stop=None)` | Yields scalar column values lazily in O(1) extra space. |
| `batch.scan(columns=None, *, start=None, stop=None)` | Yields tuples in schema order (`to_list(...)` materializes the selection). |
| `preload(*, required=False)` | Eagerly loads `agentbuf-native` in long-lived workers; raises `ImportError` if missing and `required=True`. |

Manage `Batch` instances with `with`. Both `agentbuf` and `agentbuf-native` ship PEP 561 `py.typed` markers. All protocol errors inherit from `AgentBufError` with one of the 31 closed `.code` strings in [PROTOCOL.md](PROTOCOL.md).

## Verification, build, and supply chain

- **CLI inspection & verification**: `python -m agentbuf inspect <file.bin>` and `python -m agentbuf verify <root> <ref.json> --schema <json>` (see [docs/cookbook.md](docs/cookbook.md), [llms.txt](llms.txt), and [skills/agentbuf-integration/SKILL.md](skills/agentbuf-integration/SKILL.md)).
- **Standard-library test suite & resource checks**:
  ```sh
  PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_storage_limit.py
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_handoff.py
  ```
- **Isolated wheel build & optional C++23 native build**:
  ```sh
  uv run --no-project python -B scripts/check_release.py
  uv build --no-build-isolation --wheel --out-dir dist native
  ```
  With `agentbuf-native` installed, batches up to `16,384` rows stay on pure Python to avoid `dlopen` latency on short calls; larger batches lazy-load `_native`, or call `agentbuf.preload()` once at worker startup. [CI](.github/workflows/ci.yml) runs across CPython 3.11–3.15 on macOS and Linux.
- **Formal & differential assurance** ([verification/README.md](verification/README.md)): Zero test/solver dependencies ship in the wheels. The `verification/` suite provides Z3 SMT protocol model proofs (`formal_proofs.py`), Hypothesis pure-vs-native differential tests (`test_properties.py`), and ASan/UBSan + C++23 fuzzing (`run_sanitizers.py`, `fuzz_native.cpp`).
- **Supply-chain provenance** ([SECURITY.md](SECURITY.md)): Releases publish from SSH-signed Git tags via keyless OIDC Trusted Publishing with PyPI PEP 740 Sigstore attestations (`uvx pypi-attestations verify pypi --repository https://github.com/philxchen/agentbuf pypi:agentbuf-0.2.1-py3-none-any.whl`) and GitHub SLSA Build Provenance (`gh attestation verify agentbuf-*.whl --repo philxchen/agentbuf`).

## FAQ

**Why not use `pickle`, JSON, or CSV?**
`pickle` executes arbitrary code during deserialization. JSON and CSV lack wire width checks, declared unit enforcement, and SHA-256 verification, and push 1M-row consumer peak RSS to `236.9–384.6 MiB` vs. `43.2 MiB` for AgentBuf in our macOS benchmark.

**How do I represent missing values or `NaN`?**
`d` columns reject `NaN` and `±Infinity` on both encoding and decoding (`ValueDomainError`). Add a validity flag column such as `("score_valid", "b", "flag")` and filter placeholder rows before aggregating.

**How does `open_verified` block path traversal and blocking FIFOs?**
Callers pass a trusted `root` independently of the message. `open_verified` splits `path` on `/` before normalization, rejects empty segments, `.`, `..`, backslashes, control characters, surrogates, and >255-byte segments, walks parents with `O_DIRECTORY | O_NOFOLLOW`, opens with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, and verifies `S_ISREG`.

## License

Licensed under the [Apache License 2.0](LICENSE). · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
