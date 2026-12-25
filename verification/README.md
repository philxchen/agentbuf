# AgentBuf Verification and Assurance Suite

[![Z3 SMT](https://img.shields.io/badge/Z3%20SMT-12%20theorems%20%2B%2010%20mutations-059669)](formal_proofs.py)
[![Hypothesis](https://img.shields.io/badge/Hypothesis-differential%20%2B%2031%20codes-00B8E6)](test_properties.py)
[![ASan + UBSan](https://img.shields.io/badge/C%2B%2B23-ASan%20%2B%20UBSan%20%2B%20fuzzer-FF7A1A)](run_sanitizers.py)

English · [简体中文](README.zh-CN.md) · [Back to README](../README.md)

This directory isolates AgentBuf's verification tooling (`z3-solver`, `hypothesis`, ASan/UBSan extension testing, and pure-C++23 fuzzing) from the runtime packages. Neither `agentbuf` nor `agentbuf-native` depends on anything in `verification/`, and neither wheel packages any file from `verification/`.

## Assurance layers

### 1. Scoped mathematical model proofs (`verification/formal_proofs.py`)

Proves arithmetic and state-machine invariants with Z3 SMT (`UNSAT` of negated safety properties over exact arithmetic, 64-bit bit-vectors, IEEE 754 `FPSort(11, 53)`, and symbolic transition relations). Ten negative mutation checks intentionally break protocol constants, IEEE masks, chunk alignment, growth guards, verification precedence, `sync=True` fsync enforcement, post-link durability, and `prune()` foreign/live-temp protection, requiring Z3 to produce `SAT` counterexamples. Model-to-code checks extract concrete Z3 witnesses and run them against pure-Python `agentbuf` and `agentbuf-native`.

### 2. Property-based and differential testing (`verification/test_properties.py`)

Hypothesis generates randomized valid and invalid schemas (`1..256` columns, Unicode identifiers, and non-ASCII units), mixed iterables (`tuple`, `list`, generators, custom iterables), `NATIVE_THRESHOLD` (`16,384`) boundary cases, all 6 `_NATIVE_EXPORTS` symbols, and mutated JSON, binary, and path inputs. Assertions enforce bit-exact parity between pure Python and C++23 native, closed 31-code `AgentBufError` compliance against [PROTOCOL.md](../PROTOCOL.md), `Batch` close and iterator invalidation, `mmap` release, and CPython refcount stability.

### 3. Sanitizers and C++23 fuzzing (`verification/fuzz_native.cpp`, `verification/run_sanitizers.py`)

`verification/fuzz_native.cpp` directly `#include`s the production header [`native/src/agentbuf_native/_kernels.hpp`](../native/src/agentbuf_native/_kernels.hpp) shared with `_native.cpp` without duplicating kernel logic. `verification/run_sanitizers.py` compiles `_native.cpp` with `-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer` in a temporary venv, runs the native, differential, dispatch, and stress suites against it, and executes `fuzz_native.cpp` (with `-fsanitize=fuzzer,address,undefined` when `libFuzzer` is available, and always via the deterministic ASan+UBSan corpus and mutation runner).

### 4. Deterministic stdlib and resource suites (`tests/`, `native/tests/`, `scripts/check_release.py`)

Fixed conformance vectors, POSIX symlink/FIFO/socket/hard-link races, 8 MiB / 256 MiB / traced-heap resource checks, and clean-environment wheel audits.

## Property-to-assurance matrix

| `PROTOCOL.md` property | Z3 model proof | Hypothesis property | ASan+UBSan / C++ fuzz | Deterministic stdlib tests |
| --- | --- | --- | --- | --- |
| Schema width `1..256`, `uint16_t` offsets (`<= 2040`), `stride <= 2048` | `T1.1`, `MUT1` | `test_differential_*` | `fuzz_native.cpp` (`compute_stride`, `validate_*`) | `tests/test_codec.py`, `native/tests/test_agentbuf_native.py` |
| Byte-budget exactness and `u64` non-wraparound | `T1.2a`, `T1.2b`, `MUT2` | `test_differential_*` | `fuzz_native.cpp` (`init_batch_capacity`) | `tests/test_codec.py`, `tests/check_memory_limit.py`, `tests/check_storage_limit.py` |
| Bounded `1 MiB` chunked scan (`chunk_size % stride == 0`) and `ScanIter` `128 KiB` cap | `T1.3`, `T1.5`, `MUT3` | `test_native_threshold_boundary_parity` | `fuzz_native.cpp` (`scan_target_rows`), `run_sanitizers.py` | `tests/test_reference.py`, `native/tests/test_agentbuf_native.py` |
| C++23 growth, pointer, and truncated-buffer bounds (`PY_SSIZE_T_MAX`) | `T1.4a`, `T1.4b`, `T1.5`, `MUT4`, `MUT5` | `test_native_threshold_boundary_parity` | `run_sanitizers.py` + `fuzz_native.cpp` | `native/tests/test_agentbuf_native.py` |
| IEEE 754 `binary64` bitmask equivalence, `-0.0`, and subnormals (`5e-324`) | `T2.1`, `MUT6` | `test_differential_*`, `test_adversarial_buffer_*` | `fuzz_native.cpp` + `test_rejects_flush_on_import` | `tests/test_codec.py`, `native/tests/test_agentbuf_native.py` |
| Signed two's complement `b`/`h`/`i`/`q` domain and type isolation | `T2.2` | `test_differential_*` | `fuzz_native.cpp` (`put_int`) | `tests/test_codec.py`, `native/tests/test_agentbuf_native.py` |
| 9-step fail-closed precedence (`header > digest > nonfinite_double`) | `T3.1`, `MUT7`, `M2C` | `test_adversarial_*` | `run_sanitizers.py` (`test_differential`) | `tests/test_reference.py`, `tests/test_handoff.py` |
| Closed 31-code `AgentBufError` registry and JSON strictness | `T3.1`, `M2C` | `test_adversarial_parse_ref_*`, `test_adversarial_buffer_*` | `run_sanitizers.py` | `tests/test_reference.py` (`test_error_contract`) |
| Pure Python vs. C++23 parity across all 6 `_NATIVE_EXPORTS` | `M2C` | `test_differential_*`, `test_all_six_native_exports_exercised` | `run_sanitizers.py` | `tests/test_dispatch.py`, `tests/test_differential.py`, `native/tests/` |
| POSIX path confinement, `sync=True`/`False` commit rules, pre-commit rollback, `FileExistsError`, `PublishCommittedError` | `T3.2`, `MUT8`, `MUT9`, `M2C` | `test_adversarial_buffer_and_path_*`, `test_batch_lifecycle_*` | — (pure Python POSIX layer) | `tests/test_storage.py` |
| Unlink-only `prune()` retention, `SIGBUS`-safe `mmap` survival, and foreign/live-temp protection | `T3.3`, `MUT10`, `M2C` | `test_batch_lifecycle_*` | — (pure Python POSIX layer) | `tests/test_storage.py`, `tests/test_mcp_server.py` |
| `Batch` close invalidation, `mmap` release, and refcount stability | — | `test_batch_lifecycle_*`, `test_native_refcount_stability` | `run_sanitizers.py` | `tests/test_batch.py`, `native/tests/test_agentbuf_native.py` |
| Zero runtime dependencies and zero `verification/` wheel leakage | — | — | — | `scripts/check_release.py`, wheel audit in CI |

## Assumptions and out-of-scope boundaries

`formal_proofs.py` verifies mathematical models of protocol arithmetic, IEEE 754 `binary64` bitmasks, 9-step verification precedence, and POSIX publish/commit transitions. It is not a mechanized whole-program proof of CPython, the standard library, or C++ compiler output. Hypothesis, ASan/UBSan, and fuzzing check finite input budgets and do not establish exhaustive proof over all possible inputs.

The following remain trusted outside the verification boundary:

- OS kernel, virtual memory (`mmap`), and POSIX filesystem semantics (`O_NOFOLLOW`, `O_DIRECTORY`, `os.link`, `fsync`).
- Hardware, memory, and CPU IEEE 754 FPU integrity beyond strict compiler flags and the import-time subnormal probe in `PyInit__native`.
- CPython runtime, standard library (`json`, `hashlib`, `struct`), and C++ toolchain correctness.
- Sender authentication and key distribution: SHA-256 verifies integrity relative to a trusted `Reference`; if an attacker can replace both reference and payload, sender provenance must be authenticated out of band.
- Concurrent external file mutation while any consumer `Batch` remains open.

## Reproduction commands

Run from the repository root with [uv](https://docs.astral.sh/uv/):

```sh
# 1. Z3 formal proofs, 10 negative mutations, and model-to-code conformance
uv run --frozen --script verification/formal_proofs.py --require-native

# 2. Hypothesis property-based and pure-vs-native differential tests
uv run --frozen --script verification/test_properties.py --examples 200 --require-native

# 3. ASan + UBSan instrumented _native tests and C++23 kernel fuzzer
uv run --no-project python -B verification/run_sanitizers.py --fuzz-iters 50000

# 4. Core stdlib tests and isolated wheel release audit
PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
uv --no-cache run --no-project python -B scripts/check_release.py
```
