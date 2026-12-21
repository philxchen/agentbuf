# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-21

### Added

- **Wire Protocol & Core (`agentbuf`)**:
  - Canonical `AGBUF001` binary payload format (fixed 40-byte header: 8-byte ASCII magic + 32-byte canonical schema SHA-256, followed by contiguous little-endian fixed-width rows) paired with a compact 5-key `version: 1` JSON `Reference` (`version`, `path`, `schema`, `rows`, `sha256`).
  - Zero-dependency Python 3.11+ standard-library runtime (`dependencies = []`) providing `pack_rows`, `read_buffer`, `publish`, `open_verified`, `dump_ref`, `parse_ref`, `Batch` indexing/slicing/lazy `column()`/`scan()` iterators, and `preload()`.
  - Fail-closed 9-step verification pipeline checking schema names, types, column order, units, derived byte counts, IEEE 754 `binary64` finiteness (preserving `-0.0` and subnormals), and full-payload SHA-256 digests under a closed 31-code `AgentBufError` registry.
  - POSIX file safety and durability: root-pinned directory traversal (`O_DIRECTORY | O_NOFOLLOW`), non-blocking regular-file opens (`O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, `S_ISREG`), `0o400` + `fsync` + `os.link` atomic commits (raising `FileExistsError` on collision and `PublishCommittedError` on post-link cleanup errors), and read-only `mmap` (`> 1 MiB`) constant-space iteration.
- **Optional Native Accelerator (`agentbuf-native`)**:
  - Standalone zero-dependency C++23 extension (`dependencies = []`) exposing a 6-symbol ABI (`pack_record`, `pack_batch`, `pack_seq`, `all_finite_doubles`, `iter_column`, `iter_scan`).
  - Compiled with strict IEEE 754 flags (`-fno-fast-math`, `-ffp-contract=off`, plus `-fdenormal-fp-math=ieee` on Clang) and guarded by an import-time subnormal probe in `PyInit__native`.
  - Three-tier dispatch in `agentbuf`: pure Python up to `NATIVE_THRESHOLD = 16,384` rows, automatic lazy loading above `16,384` rows, and explicit `preload()` for resident workers.
- **Verification & Assurance (`verification/`)**:
  - Isolated Z3 SMT model proofs (`11/11` `UNSAT` theorems, `8/8` `SAT` anti-vacuous negative mutations, and live model-to-code conformance checks).
  - Hypothesis differential and property-based tests covering randomized schemas, mixed iterables, threshold boundaries, all 6 `_NATIVE_EXPORTS` symbols, closed 31-code error compliance, `Batch`/`mmap` close invalidation, and CPython refcount stability.
  - ASan + UBSan (`-fsanitize=address,undefined`) instrumented `_native` test runs and pure-C++23 kernel fuzzing over the shared `_kernels.hpp` header.
- **Benchmarks (`benchmarks/reports/`)**:
  - Cross-format (`binary.py`, `handoff.py`), wheel page-residency (`release.py`), and two-layer agent/system ablation (`agent_ablation.py`, `micro_ablation.py`) suites with archived `AGBUF001` reports on Apple M4 Pro and Linux CI (`AMD EPYC 9V45` and `Intel Xeon 6973P-C`).
