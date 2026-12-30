# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.2] - 2026-12-30

### Added

- Zero-dependency CLI entry point (`python -m agentbuf inspect <file.bin> [--ref <ref.json>]` and `python -m agentbuf verify <root> <ref.json> --schema <json>`) with tests in `tests/test_cli.py`.
- `instructions` field in the `initialize` response of `examples/mcp_server.py` guiding MCP hosts to pass `Reference` payloads verbatim without opening `.bin` files directly.
- Integration guide (`docs/cookbook.md`), concise LLM reference (`llms.txt`), agent integration skill (`skills/agentbuf-integration/SKILL.md`), contributor guidelines (`CONTRIBUTING.md`), GitHub issue templates, and light/dark workflow & social-preview SVGs (`assets/workflow-*.svg`, `assets/social-preview.svg`).

### Changed

- Restructured `README.md` and `README.zh-CN.md` to put installable Quick Start examples first, refocus around local tool-to-tool handoffs (`collect -> filter -> summarize`), use PyPI-safe absolute image/document URLs in `README.md`, and keep archived benchmark claims strictly bounded.
- Updated `agentbuf-native` version to `0.2.2` in lockstep with `agentbuf` (no ABI or wire-format changes).

### Fixed

- Fixed `dump_ref(ref)` return-type documentation (`bytes`, requiring `.decode("utf-8")` when returning UTF-8 `str`) and error-code accuracy in `docs/cookbook.md`, `llms.txt`, and `skills/agentbuf-integration/SKILL.md`.
- Validated OpenAI API URL hostnames with `urllib.parse.urlparse` in `benchmarks/agent_ablation.py`.

## [0.2.1] - 2026-12-25

### Changed

- Pinned all GitHub Actions workflow dependencies and the ClusterFuzzLite base image to immutable commit/image digests for OpenSSF Scorecard `Pinned-Dependencies` compliance.
- Added CodeQL SAST analysis (`python` and `cpp`) and ClusterFuzzLite continuous fuzzing workflows reusing `verification/fuzz_native.cpp`.

## [0.2.0] - 2026-12-25

### Added

- Explicit `sync: bool = True` keyword argument on `publish(root, path, schema, rows, *, sync=True)` so callers on high-latency cloud disks can opt into `sync=False` for ephemeral same-host handoffs while keeping `0o400`, exclusive `os.link` commits, and full consumer verification.
- `prune(root, directory=None, *, max_age_s=None, max_bytes=None, max_files=None, orphan_age_s=None)` and `PruneResult`: non-recursive, pinned-`dir_fd`, unlink-only retention cleanup for committed `AGBUF001` files and explicitly aged `.agentbuf-*` orphan temp files, preserving active read-only `mmap` handles (`SIGBUS`-safe) and ignoring non-`AGBUF001` or special files.
- Pure-stdlib resident stdio MCP JSON-RPC 2.0 server (`examples/mcp_server.py`) with 5 composable tools (`collect_telemetry`, `filter_telemetry`, `summarize_telemetry`, `inspect_workspace`, `prune_workspace`), automatic workspace retention caps, multi-process stdio integration tests (`tests/test_mcp_server.py`), and resident vs. cold MCP benchmark (`benchmarks/mcp_handoff.py`).
- Cloud-disk durability and `tmpfs` (`/dev/shm`) paired benchmark driver (`benchmarks/durability.py`), Linux CI `durability` and `mcp` jobs in `.github/workflows/benchmark.yml`, archived AWS Linux durability report (`benchmarks/reports/agbuf001-linux-durability/`, Run `51600696894`), and archived Azure Linux resident stdio MCP report (`benchmarks/reports/agbuf001-linux-mcp/`, Run `51618206358`, `415.47x` speedup at `100` rows, `2.14x` at `1M` rows) with `SHA256SUMS` audit tests (`benchmarks/test_durability.py`, `benchmarks/test_mcp_handoff.py`).
- OpenAI Responses API (`/v1/responses`), `--reasoning-effort`, `reasoning_tokens` tracking, and `--task-suite realistic` (seeded irregular telemetry + silent `ms` → `us` unit drift) in `benchmarks/agent_ablation.py`, plus archived live `gpt-6.2-sol` evaluation (`benchmarks/reports/agbuf001-llm-gpt62-sol/`, `-96.4%`–`-97.4%` total tokens, `0` reasoning tokens, `100%` drift interception) with `SHA256SUMS` audit tests in `benchmarks/test_ablations.py`.
- Z3 SMT theorem `T3.3` and negative mutations `MUT9`/`MUT10` covering `sync=True` fsync enforcement and `prune()` unlink-only / foreign-file / live-temp safety (`12/12` UNSAT theorems, `10/10` SAT negative mutations), plus Hypothesis `mmap` + `prune()` lifecycle checks and multi-process concurrent `publish` + `mmap` + `prune` tests.

### Changed

- Replaced `secrets.token_hex(16)` with `os.urandom(16).hex()` in `src/agentbuf/storage.py` to drop eager `secrets`/`random`/`hmac`/`base64` imports and cut pure `import agentbuf` cold startup overhead (~29% on Apple M4 Pro) without changing protocol behavior or entropy.
- Enhanced `examples/mcp_server.py` ergonomics and diagnostics without altering core wire formats or `AgentBufError.code` values: `filter_telemetry` and `summarize_telemetry` now accept `reference` as a raw 5-key JSON string, a structured 5-key JSON object (avoiding string-quote escaping), or a resident batch handle (`runs/<batch_id>.bin` / `<batch_id>`) backed by a bounded 4,096-entry LRU while preserving full `open_verified()` verification; error responses append a `detail:` second text block (leaving `content[0]["text"]` unchanged); and `prune_workspace` reports bounded `remaining_paths` (up to 16 entries).
- Simplified and deduplicated `examples/mcp_server.py`, `native/src/agentbuf_native/_native.cpp` (RAII `MemGuard` and shared pack/iterator GC templates), `src/agentbuf/storage.py`, `verification/formal_proofs.py`, and benchmark helpers (`-490` net lines) with no protocol or API changes.
- Updated `SECURITY.md` supported versions table to `0.2.x`, promoted live `gpt-6.2-sol` token & latency savings in `README.md` / `README.zh-CN.md`, synchronized `verification/README*.md` mutation counts, and added `durability.py`, `mcp_handoff.py`, and `--mode llm` reproduction commands to `benchmarks/README*.md`.

### Fixed

- Fixed `cibuildwheel` `{project}` test paths in `.github/workflows/release.yml` (`{project}/core-dist` and `{project}/tests` instead of `{project}/../`), enabling green cross-platform wheel builds and tests across `ubuntu-latest`, `ubuntu-24.04-arm`, and `macos-latest`.

## [0.1.0] - 2026-12-21

### Added

#### Wire protocol and core (`agentbuf`)

- Canonical `AGBUF001` binary format (40-byte header with 8-byte ASCII magic and 32-byte canonical schema SHA-256, followed by contiguous little-endian rows) paired with a 5-key `version: 1` JSON `Reference` (`version`, `path`, `schema`, `rows`, `sha256`).
- Python 3.11+ standard-library runtime (`dependencies = []`) exposing `pack_rows`, `read_buffer`, `publish`, `open_verified`, `dump_ref`, `parse_ref`, `Batch` indexing/slicing/lazy `column()`/`scan()` iterators, and `preload()`.
- Fail-closed 9-step verification checking schema names, types, column order, units, derived byte counts, IEEE 754 `binary64` finiteness (preserving `-0.0` and subnormals), and full-payload SHA-256 digests under the closed 31-code `AgentBufError` registry.
- POSIX file safety and durability: root-pinned directory traversal (`O_DIRECTORY | O_NOFOLLOW`), non-blocking regular-file opens (`O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, `S_ISREG`), `0o400` + `fsync` + `os.link` commits (raising `FileExistsError` on collision and `PublishCommittedError` on post-link cleanup errors), and read-only `mmap` (`> 1 MiB`) constant-space iteration.
- PEP 561 static type annotations (`py.typed`) across all public APIs, two-process CLI examples (`examples/producer.py`, `examples/consumer.py`), and an MCP JSON-RPC 2.0 tool-to-tool handoff demo (`examples/mcp_tools.py`).

#### Optional native accelerator (`agentbuf-native`)

- Standalone zero-dependency C++23 extension (`dependencies = []`) exposing the 6-symbol ABI (`pack_record`, `pack_batch`, `pack_seq`, `all_finite_doubles`, `iter_column`, `iter_scan`), complete with `.pyi` stub annotations (`py.typed`), `native/README.md`, and PEP 517 wheel + `sdist` build support.
- Built with `-fno-fast-math`, `-ffp-contract=off`, and `-fdenormal-fp-math=ieee` on Clang, guarded by an import-time subnormal probe in `PyInit__native`.
- Three-tier dispatch in `agentbuf`: pure Python up to `NATIVE_THRESHOLD = 16,384` rows, lazy loading above `16,384` rows, and explicit `preload()` for resident workers.

#### Verification, security, and release automation

- Isolated Z3 SMT model proofs (`11/11` `UNSAT` theorems, `8/8` `SAT` negative mutations, and model-to-code conformance checks) under `verification/`.
- Hypothesis differential and property tests covering randomized schemas, mixed iterables, threshold boundaries, all 6 `_NATIVE_EXPORTS` symbols, the 31-code error registry, `Batch`/`mmap` close invalidation, and CPython refcount stability.
- ASan + UBSan (`-fsanitize=address,undefined`) instrumented `_native` runs and pure-C++23 kernel fuzzing over `_kernels.hpp`.
- Cross-format (`binary.py`, `handoff.py`), wheel page-residency (`release.py`), and two-layer agent/system ablation (`agent_ablation.py`, `micro_ablation.py`) suites with archived `AGBUF001` reports on Apple M4 Pro and Linux CI (`AMD EPYC 9V45` and `Intel Xeon 6973P-C`).
- Threat model and private vulnerability reporting policy (`SECURITY.md`), plus multi-platform wheel building (`cibuildwheel`) and PyPI Trusted Publishing automation (`.github/workflows/release.yml`).
