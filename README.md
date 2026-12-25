<div align="center">

<img src="assets/logo.svg" width="128" height="128" alt="AgentBuf logo">

# AgentBuf: Pass a reference, not the table

**Keep large numeric tables out of agent prompts and MCP messages.**

[![PyPI](https://img.shields.io/pypi/v/agentbuf?color=3776AB&logo=pypi&logoColor=white)](https://pypi.org/project/agentbuf/)
[![CI](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml/badge.svg)](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml)
[![Python 3.11-3.15](https://img.shields.io/badge/python-3.11--3.15-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Zero Runtime Deps](https://img.shields.io/badge/dependencies-zero%20%28stdlib%29-00B8E6)](pyproject.toml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-0F172A)](LICENSE)

English · [简体中文](README.zh-CN.md) · [Wire Protocol (`AGBUF001`)](PROTOCOL.md) · [Native C++23](native/README.md) · [Benchmarks](benchmarks/README.md) · [Verification](verification/README.md) · [Security](SECURITY.md) · [Examples](examples/)

</div>

Instead of pasting hundreds or millions of numeric rows (timings, sensor readings, telemetry) into an LLM context or pipe, send a small 5-key JSON `Reference`. The receiving tool opens the binary `AGBUF001` table read-only, checks the expected schema, declared units, byte count, finite IEEE 754 floats, and full SHA-256 digest before reading row 0.

AgentBuf is a zero-dependency Python 3.11+ library (`dependencies = []`) with a documented wire format, an optional `agentbuf-native` C++23 accelerator, and a resident stdio MCP server. In an OpenAI `gpt-6.2-sol` telemetry benchmark ([report](benchmarks/reports/agbuf001-llm-gpt62-sol/README.md)), the reference workflow used **491 total tokens** versus **13,665–19,063** for inline CSV/JSON, ran **500-row E2E in 2.31 s** versus **37.71–38.63 s**, and caught every declared `ms` → `us` unit mismatch locally in **3.62 ms**.

```text
Producer tool ──writes──▶ Shared file (AGBUF001: 40 B header + little-endian rows, 0o400, os.link)
      │
      └──~222 B JSON Reference──▶ Agent / MCP / pipe (raw table stays out of the prompt)
                                       │
                                       ▼
Consumer tool ◀──verifies── expected_schema + declared units + byte size + SHA-256 + finite floats
                                       │
                                       ▼
                              Lazy mmap query (O(1) memory) ──▶ Summary or .code error to model
```

## Before / After: Same task, different handoff

Task: sum `elapsed` (`ms`) across 500 seeded random telemetry rows (`sum_500_random`, expected `2618222`).

**Before — inline JSON objects in prompt (`26,532 B` / `13,350` total tokens / `38.63 s` on `gpt-6.2-sol`):**

```json
[
  {"ts_ns":1700000001,"op":208,"elapsed":7949,"ok":0},
  {"ts_ns":1700000008,"op":58,"elapsed":8093,"ok":0},
  {"ts_ns":1700000017,"op":209,"elapsed":8294,"ok":1}
]
```
`... 497 more rows` → model burns `3,328` internal reasoning tokens to return `2618222`.

**After — `agentbuf_ref` in prompt (`209 B` reference in this run / `164` total tokens / `2.31 s` E2E):**

```json
{"version":1,"path":"runs/timing.bin","schema":[["ts_ns","q","ns"],["op","h","id"],["elapsed","i","ms"],["ok","b","flag"]],"rows":500,"sha256":"124915b9b037ef1c0b55012d09c25d6aed7912ed530bd9ceea5b1c7bfedd4b75"}
```

`producer` → `JSON reference` → `consumer opens shared file, verifies SHA-256 & schema (5.20 ms)` → `2618222`.

> **Where did the data go?** The `Reference` keeps the table out of the prompt, while the receiving tool reads the binary `AGBUF001` payload (`8,540 B` here) from a shared directory (`open_verified`) or a separate byte channel (`read_buffer`).

## Agent benchmark (`gpt-6.2-sol`)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/llm-benchmark-dark.svg">
  <img alt="AgentBuf vs inline CSV and JSON on OpenAI gpt-6.2-sol" src="assets/llm-benchmark-light.svg">
</picture>

Measured on OpenAI's Responses API (`/v1/responses`, default `reasoning_effort`, commit `16c0048`) across the `realistic` suite (`sum_100_random`, `sum_500_random`, and `silent_unit_drift_100`):

| Arm | Accuracy | Silent `ms`→`us` Trap | Prompt Tokens | Reasoning Tokens | Total Tokens | Mean E2E Latency |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `inline_csv` | 2/3 (66.7%) | 1,000x unit error | 8,597 | 5,027 | 13,665 | 20.57 s |
| `inline_json_objects` | 2/3 (66.7%) | 1,000x unit error | 14,182 | 4,839 | 19,063 | 19.85 s |
| **`agentbuf_ref`** | **3/3 (100.0%)** | **Caught (`schema_mismatch`)** | **432** (-95.0% / -97.0%) | **0** | **491** (**-96.4% / -97.4%**) | **2.04 s** (**9.7x–10.1x**) |

- **Why random rows matter**: On synthetic `0..N-1` arithmetic sequences (`default` suite), `gpt-6.2-sol` used closed-form math with `0` reasoning tokens (where `agentbuf_ref` still cut prompt tokens by `94.5%–96.8%`). Realistic irregular telemetry immediately exposes reasoning-token explosion and silent unit drift.
- **Reproduce & audit**: See [agbuf001-llm-gpt62-sol](benchmarks/reports/agbuf001-llm-gpt62-sol/README.md) and [agent_ablation.py](benchmarks/agent_ablation.py) (`--mode offline` runs locally without an API key; `unittest benchmarks/test_ablations.py` verifies all archived totals).

## Quick start

Install from PyPI (zero runtime dependencies; add `agentbuf-native` for optional C++23 acceleration):

```sh
uv pip install agentbuf
# Optional C++23 accelerator:
uv pip install agentbuf agentbuf-native
```

### 1. In-memory buffer handoff (`pack_rows` / `read_buffer`)

```python
from agentbuf import dump_ref, pack_rows, read_buffer

# Producer
schema = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
rows = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]
payload, ref = pack_rows(schema, rows)
message = dump_ref(ref)  # 178 B JSON

# Consumer: define expected units independently.
expected = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
with read_buffer(payload, message, expected_schema=expected) as batch:
    assert batch[0][0] == 9007199254740993
    print(f"{len(batch)} rows, {sum(batch.column('ms'))} ms")
# Output: 2 rows, 59 ms
```

### 2. Shared files on macOS and Linux (`publish` / `open_verified`)

When producer and consumer share a local directory, only the JSON reference crosses the pipe or agent channel. Each consumer still reads and hashes the full file during verification.

```python
from tempfile import TemporaryDirectory
from agentbuf import dump_ref, open_verified, publish

with TemporaryDirectory() as root:
    message = dump_ref(publish(root, "demo.bin", schema, rows))
    with open_verified(root, message, expected_schema=expected) as batch:
        assert sum(batch.column("ms")) == 59
```

Choose a trusted `root` independently of the message and create parent directories first. `publish` writes an exclusive `0o600` temp file, sets `0o400`, calls `fsync` when `sync=True` (default), and commits via `os.link`. For ephemeral same-host handoffs on high-latency cloud disks, pass `sync=False` (or place `root` on `tmpfs` such as `/dev/shm`) while keeping `0o400`, exclusive hard-link commits, and full consumer verification. Existing targets raise `FileExistsError`; keep files immutable until all readers close their batches.

### 3. Two-process pipe handoff

Pipe [producer.py](examples/producer.py) into [consumer.py](examples/consumer.py). The pipes carry `192 B` (2 rows) and `222 B` (1,000,000 rows, `17,000,040 B` file on disk):

```sh
root=$(mktemp -d) && mkdir "$root/batches" "$root/runs"
PYTHONPATH=src uv --no-cache run --no-project python -B examples/producer.py --root "$root" --million |
  PYTHONPATH=src uv --no-cache run --no-project python -B examples/consumer.py --root "$root" --million
# Output: 1000000 rows, sum(elapsed)=249500000 ms, sum(ok)=500000
```

On verification failure, the consumer exits nonzero and prints only the error code or exception name to stderr. See [test_handoff.py](tests/test_handoff.py) for tampered data, shifted unit, and wrong row count cases.

## Keep MCP warm

[mcp_server.py](examples/mcp_server.py) is a pure-stdlib resident stdio Model Context Protocol (MCP) JSON-RPC 2.0 server. It calls `agentbuf.preload()` once at startup and exposes five composable tools (`collect_telemetry`, `filter_telemetry`, `summarize_telemetry`, `inspect_workspace`, `prune_workspace`) over a server-owned workspace:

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

In a typical round-trip, `collect_telemetry` writes the binary table and returns only a `238–242 B` `Reference` (or server-issued handle) to the model; `filter_telemetry` and `summarize_telemetry` accept that reference, run full `open_verified()` checks, and return only the requested summary.

On Linux Azure `AMD EPYC 7763` (`native-nosync`, [agbuf001-linux-mcp](benchmarks/reports/agbuf001-linux-mcp/README.md)), keeping the MCP server resident removes Python startup and import overhead across every scale:

| Rows | Cold two-process MCP | Resident MCP (`mcp_server.py`) | Speedup |
| ---: | ---: | ---: | ---: |
| 100 | 287.919 ms | 0.693 ms | **415.47x** |
| 10,000 | 290.068 ms | 3.370 ms | **86.07x** (85.87x median) |
| 100,000 | 312.607 ms | 26.606 ms | **11.75x** |
| 1,000,000 | 540.916 ms | 252.750 ms | **2.14x** |

*(Pass `--root /path/to/workspace` to persist files across sessions, omit `--no-sync` when per-file `fsync` durability is required, or run [mcp_tools.py](examples/mcp_tools.py) with `--tamper-unit` for a one-shot `ms` → `us` interception demo.)*

## 1M-row performance

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/handoff-1m-dark.svg">
  <img alt="1M-Row Two-Process Handoff Latency and Consumer Peak RSS on Apple M4 Pro" src="assets/handoff-1m-light.svg">
</picture>

Measured on the 4-column integer timing workload (`Apple M4 Pro`, `macOS 27.3` arm64, `CPython 3.14.3`, 10 trials per cell, uncompressed payloads, full consumer validation). See [agbuf001-cross-format](benchmarks/reports/agbuf001-cross-format/README.md) and [benchmarks/README.md](benchmarks/README.md) for methodology, Linux CI runs, `mincore` residency checks, durability (`sync=False` vs `/dev/shm`), and stage-level breakdowns.

| Format | Runtime deps | 1M file / ref size | 100k in-memory (pack+verify+sum) | 1M two-process handoff | Consumer RSS (1M) | Built-in schema, unit, & SHA-256 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| **AgentBuf (pure Python)** | Python stdlib only | 17,000,040 B / 222 B | 18.295 ms | 414.74 ms | 43.2 MiB | Yes (`schema_mismatch`, `digest_mismatch`, finite `d`) |
| **AgentBuf (auto native)** | Python stdlib + optional C++23 | 17,000,040 B / 222 B | **9.489 ms** | **310.47 ms** | 43.2 MiB | Yes (`schema_mismatch`, `digest_mismatch`, finite `d`) |
| JSON row array | Python stdlib | 22,670,001 B / 222 B | — | 1,067.96 ms | 236.9 MiB | Custom envelope required |
| JSON object array | Python stdlib | 51,670,001 B / 222 B | — | 1,624.11 ms | 384.6 MiB | Custom envelope required |
| MessagePack | Third-party package | 11,848,005 B / 222 B | 71.321 ms | 900.40 ms | 197.5 MiB | Custom envelope required |
| Protobuf | Third-party + codegen | 961,616 B + 208 B (100k small) | 44.174 ms | — | 85.3 MiB (100k mem) | Custom envelope required |
| Apache Arrow IPC | Third-party native (`pyarrow`) | 17,035,712 B / 222 B | 40.124 ms | 660.95 ms | 84.3 MiB | Custom envelope required |

**When not to use AgentBuf**: for small text summaries or fewer than 100 rows, plain JSON finishes faster (`37.13 ms` vs. `51.09 ms` at 100 rows on macOS). If downstream code runs vectorized NumPy or Arrow kernels across millions of values, Arrow IPC avoids Python per-row loops (`0.176–0.201 ms` column sum at 1M rows vs. `54.369 ms` Python `sum()`). If you need cross-language RPC with variable-length strings or optional fields, use Protobuf.

## Format, verification, and limits

Every JSON reference has exactly five keys: `version` (`1`), `path` (`null` for buffers, relative POSIX string for files), `schema` (1 to 256 `(name, type_code, unit)` triples using exact `tuple` or `list`), `rows`, and `sha256` (64 lowercase hex digits).

| Type code | Value | Bytes |
| --- | --- | ---: |
| `b`, `h`, `i`, `q` | Signed two's complement integers | 1, 2, 4, 8 |
| `d` | Finite IEEE 754 `binary64` | 8 |

- **Strict value domain**: Integer columns require exact `int` in range; `d` columns accept finite `float` or an `int` where `float(v) == v`. Signed zero (`-0.0`) and subnormals (`5e-324`) are preserved; `bool`, numeric subclasses, `None`, `NaN`, and `±Infinity` are rejected on both encoding and decoding.
- **9-step verification pipeline**: `read_buffer` and `open_verified` check caller inputs, `expected_schema`, `parse_ref` (no BOMs, duplicate keys, or `NaN`/`Infinity`), `path` match, `ref.schema == expected_schema`, derived byte count (`40 + rows * W`), regular-file / size check, 40-byte `AGBUF001` header (`b"AGBUF001" + schema_sha256`), and a single chunked scan for SHA-256 and finite doubles (`IntegrityError("digest_mismatch")` takes precedence over `ValueDomainError("nonfinite_double")`). In adversarial testing, AgentBuf rejected **24/24** malformed inputs (vs. `3/16` naive CSV, `2/16` naive JSON, `2/8` naive ref-JSON).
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
- **Formal & differential assurance** ([verification/README.md](verification/README.md)): Zero test/solver dependencies ship in the wheels. The `verification/` suite provides Z3 SMT protocol proofs (`formal_proofs.py`), Hypothesis pure-vs-native differential tests (`test_properties.py`), and ASan/UBSan + C++23 fuzzing (`run_sanitizers.py`, `fuzz_native.cpp`).
- **Supply-chain provenance** ([SECURITY.md](SECURITY.md)): Releases publish from SSH-signed Git tags via keyless OIDC Trusted Publishing with PyPI PEP 740 Sigstore attestations (`uvx pypi-attestations verify pypi --repository https://github.com/philxchen/agentbuf pypi:agentbuf-0.2.0-py3-none-any.whl`) and GitHub SLSA Build Provenance (`gh attestation verify agentbuf-*.whl --repo philxchen/agentbuf`).

## FAQ

**Why not use `pickle`, JSON, or CSV?**
`pickle` executes arbitrary code during deserialization. JSON and CSV lack wire width checks, unit enforcement, and SHA-256 verification, and push 1M-row consumer RSS to `236.9–384.6 MiB` vs. `43.2 MiB` for AgentBuf.

**How do I represent missing values or `NaN`?**
`d` columns reject `NaN` and `±Infinity` on both encoding and decoding (`ValueDomainError`). Add a validity flag column such as `("score_valid", "b", "flag")` and filter placeholder rows before aggregating.

**How does `open_verified` block path traversal and blocking FIFOs?**
Callers pass a trusted `root` independently of the message. `open_verified` splits `path` on `/` before normalization, rejects empty segments, `.`, `..`, backslashes, control characters, surrogates, and >255-byte segments, walks parents with `O_DIRECTORY | O_NOFOLLOW`, opens with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, and verifies `S_ISREG`.

## License

Licensed under the [Apache License 2.0](LICENSE). · [Changelog](CHANGELOG.md)
