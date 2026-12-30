<div align="center">

<img src="https://raw.githubusercontent.com/philxchen/agentbuf/main/assets/logo.svg" width="128" height="128" alt="AgentBuf logo">

# AgentBuf: Pass a reference, not the table

**Hand off fixed-width numeric tables between local Python processes by verified JSON reference instead of passing raw rows through agent prompts or MCP messages.**

[![PyPI](https://img.shields.io/pypi/v/agentbuf?color=3776AB&logo=pypi&logoColor=white)](https://pypi.org/project/agentbuf/)
[![CI](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml/badge.svg)](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml)
[![Python 3.11-3.15](https://img.shields.io/badge/python-3.11--3.15-3776AB?logo=python&logoColor=white)](https://github.com/philxchen/agentbuf/blob/main/pyproject.toml)
[![Zero Runtime Deps](https://img.shields.io/badge/dependencies-zero%20%28stdlib%29-00B8E6)](https://github.com/philxchen/agentbuf/blob/main/pyproject.toml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-0F172A)](https://github.com/philxchen/agentbuf/blob/main/LICENSE)

English · [简体中文](https://github.com/philxchen/agentbuf/blob/main/README.zh-CN.md) · [Protocol (`AGBUF001`)](https://github.com/philxchen/agentbuf/blob/main/PROTOCOL.md) · [Cookbook](https://github.com/philxchen/agentbuf/blob/main/docs/cookbook.md) · [Native C++23](https://github.com/philxchen/agentbuf/blob/main/native/README.md) · [Benchmarks](https://github.com/philxchen/agentbuf/blob/main/benchmarks/README.md) · [Verification](https://github.com/philxchen/agentbuf/blob/main/verification/README.md) · [Security](https://github.com/philxchen/agentbuf/blob/main/SECURITY.md)

</div>

AgentBuf is a zero-dependency Python 3.11+ library (`dependencies = []`) for handing off fixed-width numeric tables (request latencies, market ticks, sensor readings, eval metrics) through a shared local directory on macOS and Linux, or over an in-memory byte channel on any Python 3.11+ platform.

The producer writes a read-only little-endian binary table (`AGBUF001`) and emits a compact 5-key JSON `Reference`. The consumer opens the file against its own independently declared `expected_schema`, checking column names, types, order, declared units, derived byte count, finite IEEE 754 floats, and full SHA-256 before reading row 0. An optional C++23 wheel (`agentbuf-native`) accelerates large batches, and the repository includes a pure-stdlib stdio MCP reference server in [examples/mcp_server.py](https://github.com/philxchen/agentbuf/blob/main/examples/mcp_server.py).

> If your first tool already knows the summary needed next, return the summary directly. If both tools run in the same Python process, pass ordinary Python objects.

## Quick start

Install from PyPI (no model or API key required):

```sh
python3 -m venv .venv
.venv/bin/pip install agentbuf
# Or with uv: uv pip install agentbuf
# Optional C++23 accelerator: pip install agentbuf agentbuf-native
```

### 1. Shared files on macOS and Linux (`publish` / `open_verified`)

Run both a valid handoff and a declared unit mismatch locally:

```python
from tempfile import TemporaryDirectory
from agentbuf import StructureError, dump_ref, open_verified, publish

# Producer writes a read-only 0o400 file and passes the UTF-8 JSON Reference.
schema = (("id", "q", "index"), ("elapsed", "i", "ms"), ("score", "d", "ratio"))
rows = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]

with TemporaryDirectory() as root:
    message = dump_ref(publish(root, "demo.bin", schema, rows))  # 189 B UTF-8 JSON bytes

    # Consumer declares expected_schema and trusted root independently.
    expected = (("id", "q", "index"), ("elapsed", "i", "ms"), ("score", "d", "ratio"))
    with open_verified(root, message, expected_schema=expected) as batch:
        assert batch[0][0] == 9007199254740993
        print(f"{len(batch)} rows, {sum(batch.column('elapsed'))} ms")

    # If the producer later switches declared units from "ms" to "us", the consumer fails closed.
    us_schema = (("id", "q", "index"), ("elapsed", "i", "us"), ("score", "d", "ratio"))
    bad_msg = dump_ref(publish(root, "demo_us.bin", us_schema, rows))
    try:
        open_verified(root, bad_msg, expected_schema=expected)
    except StructureError as exc:
        print(f"rejected: {exc.code}")
# Output:
# 2 rows, 59 ms
# rejected: schema_mismatch
```

Create parent directories under `root` before publishing. Producer and consumer processes must share the mounted `root` directory with permissions to read `0o400` files (typically same UID) on a filesystem supporting hard links (`os.link`). For ephemeral same-host handoffs on high-latency cloud disks, pass `sync=False` (or place `root` on `tmpfs` such as `/dev/shm`) while keeping `0o400`, exclusive `os.link` commits, and full consumer verification. Existing targets raise `FileExistsError`; keep files unchanged until all readers close their batches.

### 2. In-memory buffer handoff (`pack_rows` / `read_buffer`)

Works on any Python 3.11+ environment (including Windows; no POSIX filesystem required) when tools exchange bytes over a pipe or separate byte channel:

```python
from agentbuf import dump_ref, pack_rows, read_buffer

schema = (("id", "q", "index"), ("elapsed", "i", "ms"), ("score", "d", "ratio"))
rows = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]
payload, ref = pack_rows(schema, rows)
message = dump_ref(ref)  # 183 B UTF-8 JSON bytes (path is null)

expected = (("id", "q", "index"), ("elapsed", "i", "ms"), ("score", "d", "ratio"))
with read_buffer(payload, message, expected_schema=expected) as batch:
    assert sum(batch.column("elapsed")) == 59
```

### 3. CLI inspection and verification

Inspect an `AGBUF001` file or run the full 9-step verification pipeline from any shell after installing `agentbuf`:

```sh
python -m agentbuf inspect /path/to/demo.bin --ref /path/to/ref.json
python -m agentbuf verify /path/to/root /path/to/ref.json \
  --schema '[["id","q","index"],["elapsed","i","ms"],["score","d","ratio"]]'
```

### 4. Two-process pipe and stdio MCP reference server (repo checkout only)

The multi-process scripts live in [examples/](https://github.com/philxchen/agentbuf/tree/main/examples) inside the Git repository:

- **Two-process pipe handoff** ([examples/producer.py](https://github.com/philxchen/agentbuf/blob/main/examples/producer.py) | [examples/consumer.py](https://github.com/philxchen/agentbuf/blob/main/examples/consumer.py)): only the `222 B` JSON reference crosses the pipe while the `17,000,040 B` file stays in the shared directory:
  ```sh
  root=$(mktemp -d) && mkdir "$root/batches" "$root/runs"
  PYTHONPATH=src uv --no-cache run --no-project python -B examples/producer.py --root "$root" --million |
    PYTHONPATH=src uv --no-cache run --no-project python -B examples/consumer.py --root "$root" --million
  # Output: 1000000 rows, sum(elapsed)=249500000 ms, sum(ok)=500000
  ```
- **Stdio MCP reference server** ([examples/mcp_server.py](https://github.com/philxchen/agentbuf/blob/main/examples/mcp_server.py)): pure-stdlib resident JSON-RPC 2.0 server exposing `collect_telemetry`, `filter_telemetry`, `summarize_telemetry`, `inspect_workspace`, and `prune_workspace` over a server-owned workspace (use the Python interpreter where `agentbuf` is installed):
  ```json
  {
    "mcpServers": {
      "agentbuf": {
        "command": "/absolute/path/to/.venv/bin/python",
        "args": ["-B", "/absolute/path/to/agentbuf/examples/mcp_server.py", "--no-sync", "--max-workspace-files", "32"]
      }
    }
  }
  ```
  Pass `--root /path/to/workspace` to persist files across sessions, or omit `--no-sync` when per-file `fsync` durability is required. For a standalone one-shot CLI demo (including an upstream `ms` to `us` schema mismatch), run `examples/mcp_tools.py --rows 10000` and `examples/mcp_tools.py --rows 10000 --tamper-unit`.

## How it works: `collect → filter → summarize`

When a collector writes raw timings before anyone chooses the filter threshold (for example, *"keep only successful requests slower than `250 ms`, then summarize"*), the model only decides which tool runs next while downstream Python tools read the binary files directly from disk. Below uses request latencies as a concrete example (`examples/mcp_server.py`); `agentbuf` itself is a domain-agnostic library for any fixed-width numeric table.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/philxchen/agentbuf/main/assets/workflow-dark.svg">
  <img alt="AgentBuf control plane vs. data plane workflow: collect, filter, and summarize" src="https://raw.githubusercontent.com/philxchen/agentbuf/main/assets/workflow-light.svg">
</picture>

Actual control-plane messages exchanged in this run (binary files stay on disk: `170,040 B` for Step 1, `42,540 B` for Step 2):

- **Step 1 (`218 B` reference)**: `{"version":1,"path":"runs/run1.bin","schema":[["utc","q","unix_s"],["count","i","items"],["elapsed","i","ms"],["ok","b","bool"]],"rows":10000,"sha256":"86b117adac020eb393160c5ace1cef90b45f7db1e3b0371003bf8a5b751de968"}`
- **Step 2 (`225 B` derived reference)**: `{"version":1,"path":"runs/run1_slow_ok.bin","schema":[["utc","q","unix_s"],["count","i","items"],["elapsed","i","ms"],["ok","b","bool"]],"rows":2500,"sha256":"ca6488a504010f878af559bfd16ead4144364f122053cbb4d8208c4ac27974f1"}`
- **Step 3 (compact summary returned to the model)**: `{"rows":2500,"selected_rows":2500,"total_elapsed_ms":937500,"mean_elapsed_ms":375.0,"min_elapsed_ms":251,"max_elapsed_ms":499,"ok_count":2500,"ok_rate":1.0,"sha256_prefix":"ca6488a504010f87"}`

*(What enters the model's context depends on the host and workflow; AgentBuf keeps raw rows in the shared binary file rather than the tool return payload.)*

## Why not just pass a file path?

Writing a temp JSON file and adding your own receiver-side check works too. AgentBuf packages that handoff pattern into a small, fail-closed contract:

- **Catch declared schema and unit drift between evolving tools**: Suppose the upstream collector reorders columns, widens an integer column, or switches declared units on `elapsed` from `"ms"` to `"us"`, while the downstream filter (`min_elapsed_ms=250`) still expects `"ms"`. Because every consumer declares `expected_schema` independently, `open_verified` rejects the mismatch before reading row 0 (`schema_mismatch`: `column 'elapsed' mismatch (unit expected 'ms', got 'us')`). *(AgentBuf checks the producer's declared schema and units against `expected_schema`; it cannot infer physical units if a producer changes values while leaving the unit label `"ms"` unchanged.)*
- **Block partial writes, byte corruption, and `NaN` poisoning**: `publish` writes to a `0o600` temp file, switches it to `0o400`, calls `fsync` (when `sync=True`), and commits via exclusive `os.link` without overwriting existing files. Consumers verify the exact derived byte size (`40 + rows * W`), 40-byte `AGBUF001` header, finite IEEE 754 `binary64` values, and full-payload SHA-256 on every open (files >1 MiB are mapped read-only after scanning).
- **Prevent path traversal, blocking FIFOs, and `mmap` cleanup races**: Callers pass a trusted `root` independently of the message. `open_verified` walks directories with `O_DIRECTORY | O_NOFOLLOW`, opens with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, and checks `S_ISREG`; `prune` removes aged or excess `AGBUF001` files via unlink-only `dir_fd` calls without truncating open `mmap` handles.

### Integrating your own two tools (ownership checklist)

1. The deployment or host creates a trusted local `root` directory (never derive `root` from model output).
2. Tool A calls `publish(root, rel_path, schema, rows)` and returns `dump_ref(ref).decode("utf-8")` (or raw `bytes`) instead of raw rows.
3. The orchestrator passes that `Reference` to Tool B without letting the model rewrite paths, schema, or digests.
4. Tool B hardcodes or loads its own `expected_schema`, opens with `with open_verified(root, ref, expected_schema=...)`, and returns either a new derived `Reference` or the final compact summary.
5. The deployment owner cleans up aged or excess files via session temp dirs or `prune(root, ...)` once downstream consumers finish.

See [docs/cookbook.md](https://github.com/philxchen/agentbuf/blob/main/docs/cookbook.md) for `FastMCP`, `PydanticAI`/`LangGraph`, observability wrapper, and troubleshooting recipes (plus [llms.txt](https://github.com/philxchen/agentbuf/blob/main/llms.txt) and [skills/agentbuf-integration/SKILL.md](https://github.com/philxchen/agentbuf/blob/main/skills/agentbuf-integration/SKILL.md)).

## When not to use AgentBuf

- Return the summary directly if Tool 1 already knows the summary needed next.
- Pass lists, tuples, arrays, or iterators directly in memory when both tools share a Python process.
- In our 100-row macOS two-process workload, plain JSON finished faster (`37.13 ms` vs. `51.09 ms`); use JSON for small tables or plain text.
- Use Apache Arrow IPC or Parquet for vectorized analytics over millions of values to avoid Python per-row loops (`0.176 to 0.201 ms` Arrow column sum at 1M rows vs. `54.369 ms` Python `sum()`).
- Use Protobuf or JSON for variable-length strings, nested objects, or cross-language RPC.
- Do not use `open_verified` without a shared local POSIX filesystem (`root`); across hosts or on native Windows, transfer the `AGBUF001` bytes out of band and verify with `read_buffer`.

## Benchmarks and limits

All archived benchmarks include raw data, host metadata, `SHA256SUMS`, and pure-stdlib audit tests (`unittest discover -s benchmarks`). Reference bytes, binary file/payload bytes, and process peak RSS (`MiB`) are reported separately.

### 1M-row two-process file handoff (`Apple M4 Pro`)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/philxchen/agentbuf/main/assets/handoff-1m-dark.svg">
  <img alt="1M-Row Two-Process Handoff Latency and Consumer Peak RSS on Apple M4 Pro" src="https://raw.githubusercontent.com/philxchen/agentbuf/main/assets/handoff-1m-light.svg">
</picture>

Measured on the 4-column integer timing workload (`Apple M4 Pro`, `macOS 27.3` arm64, `CPython 3.14.3`, 10 trials per cell, uncompressed payloads, full consumer validation; see [agbuf001-cross-format](https://github.com/philxchen/agentbuf/blob/main/benchmarks/reports/agbuf001-cross-format/README.md) and [benchmarks/README.md](https://github.com/philxchen/agentbuf/blob/main/benchmarks/README.md) for stage breakdowns, Linux CI runs, and `mincore` page-residency checks):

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

- Resident vs. cold stdio MCP server ([agbuf001-linux-mcp](https://github.com/philxchen/agentbuf/blob/main/benchmarks/reports/agbuf001-linux-mcp/README.md), Azure Linux `AMD EPYC 7763`, `native-nosync`): Keeping `examples/mcp_server.py` resident eliminates repeated Python process startup and import overhead (`0.693 ms` resident vs. `287.919 ms` cold two-process spawn at 100 rows; `3.370 ms` vs. `289.373 ms` at 10k; `26.606 ms` vs. `312.653 ms` at 100k; `252.750 ms` vs. `541.528 ms` at 1M), while control-plane references stay `238 to 242 B` (`1,163 to 1,194 B` full two-call JSON-RPC wire) as binary payloads grow from `1,740 B` to `17,000,040 B`.
- Publish durability and `tmpfs` (`/dev/shm`) ([agbuf001-linux-durability](https://github.com/philxchen/agentbuf/blob/main/benchmarks/reports/agbuf001-linux-durability/README.md), AWS Linux `Intel Xeon 6975P-C`): Same-host paired `sync=True` vs. `sync=False` across `ext4` and `/dev/shm`.
- Offline context and adversarial suite ([agbuf001-ablation](https://github.com/philxchen/agentbuf/blob/main/benchmarks/reports/agbuf001-ablation/README.md)): Context-size matrix (`10` to `1M` rows), 24 defined adversarial cases (24/24 expected fail-closed outcomes for AgentBuf), and `publish()`/`open_verified()` stage breakdowns. Reproducible locally without an API key via `benchmarks/agent_ablation.py --mode offline`.
- Archived LLM workflow case study ([agbuf001-llm-gpt62-sol](https://github.com/philxchen/agentbuf/blob/main/benchmarks/reports/agbuf001-llm-gpt62-sol/README.md)): One-trial-per-task OpenAI `gpt-6.2-sol` case study comparing inline-table prompts against tool-side processing over references (documents end-to-end execution path differences and does not isolate AgentBuf's wire encoding alone).

## Format, verification, and limits

Every JSON reference has exactly five keys: `version` (`1`), `path` (`null` for buffers, relative POSIX string for files), `schema` (1 to 256 `(name, type_code, unit)` triples using exact `tuple` or `list`), `rows`, and `sha256` (64 lowercase hex digits).

| Type code | Value | Bytes |
| --- | --- | ---: |
| `b`, `h`, `i`, `q` | Signed two's complement integers | 1, 2, 4, 8 |
| `d` | Finite IEEE 754 `binary64` | 8 |

- Integer columns require exact `int` in range; `d` columns accept finite `float` or an `int` where `float(v) == v`. Signed zero (`-0.0`) and subnormals (`5e-324`) are preserved; `bool`, numeric subclasses, `None`, `NaN`, and `±Infinity` are rejected on both encoding and decoding.
- `read_buffer` and `open_verified` run a 9-step verification pipeline: caller inputs, `expected_schema`, `parse_ref` (no BOMs, duplicate keys, or `NaN`/`Infinity`), `path` match, `ref.schema == expected_schema`, derived byte count (`40 + rows * W`), regular-file / size check, 40-byte `AGBUF001` header (`b"AGBUF001" + schema_sha256`), and a single chunked scan for SHA-256 and finite doubles (`IntegrityError("digest_mismatch")` takes precedence over `ValueDomainError("nonfinite_double")`).
- SHA-256 detects tampering relative to a trusted reference, not sender identity. If an attacker can replace both the file and the reference, authenticate the sender out of band. Keep shared files unchanged while any reader holds an open `Batch`.
- Memory batches default to 8 MiB (`pack_rows` / `read_buffer`), `parse_ref` defaults to 128 KiB, and `open_verified` defaults to 256 MiB (files >1 MiB use read-only `mmap` after scanning). Variable-length strings, nested objects, built-in compression, network transport, and out-of-band sender auth are out of scope. Model missing values with an explicit validity flag column such as `("score_valid", "b", "flag")`.

## API at a glance

| Call | Behavior |
| --- | --- |
| `pack_rows(schema, rows, *, max_bytes=8_388_608)` | Consumes `rows` in one pass and returns `(bytes, Reference)`. Stops at the first excess row. |
| `read_buffer(payload, ref, *, expected_schema, max_bytes=8_388_608)` | Verifies exact `bytes` against a `Reference` (`path=None`) or raw JSON `str`/`bytes`. Plain `dict` raises `TypeError`. |
| `publish(root, path, schema, rows, *, sync=True)` | Streams rows to a `0o400` read-only file under `root`, calls `fsync` when `sync=True`, and commits via `os.link`. |
| `open_verified(root, ref, *, expected_schema, max_bytes=268_435_456)` | Traverses directories with `O_DIRECTORY \| O_NOFOLLOW`, opens with `O_RDONLY \| O_NOFOLLOW \| O_NONBLOCK`, checks `S_ISREG`, and verifies before exposing rows. |
| `prune(root, directory=None, *, max_age_s=None, max_bytes=None, max_files=None, orphan_age_s=None)` | Unlinks aged or excess `AGBUF001` files (and aged `.agentbuf-*` orphans) inside one pinned directory without truncating open `mmap` files. |
| `dump_ref(ref) -> bytes` / `parse_ref(raw, *, max_ref_bytes=131_072)` | Serializes to compact UTF-8 JSON `bytes` (call `.decode("utf-8")` for `str`) or strictly parses UTF-8 JSON, rejecting duplicate keys at any depth. |
| `batch[i]` / `batch[start:stop]` | Returns a row tuple or list of rows; supports negative indices and rejects `bool`. |
| `batch.column(name, *, start=None, stop=None)` | Yields scalar column values lazily in O(1) extra space. |
| `batch.scan(columns=None, *, start=None, stop=None)` | Yields tuples in schema order (`to_list(...)` materializes the selection). |
| `preload(*, required=False)` | Eagerly loads `agentbuf-native` in long-lived workers; raises `ImportError` if missing and `required=True`. |

Manage `Batch` instances with `with`. Both `agentbuf` and `agentbuf-native` ship PEP 561 `py.typed` markers. All protocol errors inherit from `AgentBufError` with one of the 31 closed `.code` strings in [PROTOCOL.md](https://github.com/philxchen/agentbuf/blob/main/PROTOCOL.md).

## Verification, build, and supply chain

- Standard-library test suite and resource checks:
  ```sh
  PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_storage_limit.py
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_handoff.py
  ```
- Isolated wheel build and optional C++23 native build:
  ```sh
  uv run --no-project python -B scripts/check_release.py
  uv build --no-build-isolation --wheel --out-dir dist native
  ```
  With `agentbuf-native` installed, batches up to `16,384` rows stay on pure Python to avoid `dlopen` latency on short calls; larger batches lazy-load `_native`, or call `agentbuf.preload()` once at worker startup. [CI](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml) runs across CPython 3.11 to 3.15 on macOS and Linux.
- Formal and differential assurance ([verification/README.md](https://github.com/philxchen/agentbuf/blob/main/verification/README.md)): Zero test or solver dependencies ship in the wheels. The `verification/` suite provides Z3 SMT protocol model proofs (`formal_proofs.py`), Hypothesis pure-vs-native differential tests (`test_properties.py`), and ASan/UBSan + C++23 fuzzing (`run_sanitizers.py`, `fuzz_native.cpp`).
- Supply-chain provenance ([SECURITY.md](https://github.com/philxchen/agentbuf/blob/main/SECURITY.md)): Releases publish from SSH-signed Git tags via keyless OIDC Trusted Publishing with PyPI PEP 740 Sigstore attestations (`uvx pypi-attestations verify pypi --repository https://github.com/philxchen/agentbuf pypi:agentbuf-0.2.2-py3-none-any.whl`) and GitHub SLSA Build Provenance (`gh attestation verify agentbuf-*.whl --repo philxchen/agentbuf`).

## FAQ

**Why not use `pickle`, JSON, or CSV?**
`pickle` executes arbitrary code during deserialization. JSON and CSV lack wire width checks, declared unit enforcement, and SHA-256 verification; in our macOS 1M-row two-process benchmark, JSON row and object arrays pushed consumer peak RSS to `236.9 to 384.6 MiB` vs. `43.2 MiB` for AgentBuf.

**How do I represent missing values or `NaN`?**
`d` columns reject `NaN` and `±Infinity` on both encoding and decoding (`ValueDomainError`). Add a validity flag column such as `("score_valid", "b", "flag")` and filter placeholder rows before aggregating.

**How does `open_verified` block path traversal and blocking FIFOs?**
Callers pass a trusted `root` independently of the message. `open_verified` splits `path` on `/` before normalization, rejects empty segments, `.`, `..`, backslashes, control characters, surrogates, and >255-byte segments, walks parents with `O_DIRECTORY | O_NOFOLLOW`, opens with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, and verifies `S_ISREG`.

## License

Licensed under the [Apache License 2.0](https://github.com/philxchen/agentbuf/blob/main/LICENSE). · [Contributing](https://github.com/philxchen/agentbuf/blob/main/CONTRIBUTING.md) · [Changelog](https://github.com/philxchen/agentbuf/blob/main/CHANGELOG.md)
