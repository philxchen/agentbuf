# AgentBuf Verification & Assurance Suite

English · [简体中文](README.zh-CN.md)

This directory isolates AgentBuf's verification tooling (`z3-solver`, `hypothesis`, ASan/UBSan extension testing, and pure-C++23 fuzzing) from the runtime packages. Neither `agentbuf` nor `agentbuf-native` depends on anything in `verification/`, and neither wheel packages any file from `verification/`.

## Assurance Layers (Strictly Separated)

1. **Scoped Mathematical Model Proofs (`verification/formal_proofs.py`, Z3 SMT)**
   - Proves mathematical and state-machine invariants via `UNSAT` of negated safety properties over exact arithmetic, 64-bit bit-vectors, IEEE 754 `FPSort(11, 53)`, and symbolic transition relations.
   - Includes **8 anti-vacuous negative mutation checks** that intentionally break protocol constants, IEEE masks, chunk alignment, growth guards, verification precedence, and post-link durability, requiring Z3 to return `SAT` with a concrete counterexample.
   - Includes **model-to-code conformance** checks extracting concrete Z3 witnesses and executing them against live pure-Python `agentbuf` and `agentbuf-native`.
2. **Property-Based & Differential Testing (`verification/test_properties.py`, Hypothesis)**
   - Fuzzes randomized valid/invalid schemas (`1..256` columns, Unicode identifiers and tricky units), mixed iterables (`tuple`, `list`, generators, custom iterables), `NATIVE_THRESHOLD` (`16,384`) boundaries, all 6 `_NATIVE_EXPORTS` symbols, and mutated JSON/binary/path inputs.
   - Enforces bit-exact parity between pure Python and C++23 native, strict compliance with the 31-code closed `AgentBufError` registry in [PROTOCOL.md](../PROTOCOL.md), `Batch` close/iterator invalidation, `mmap` release, and CPython refcount stability.
3. **Memory-Safety Sanitization & C++23 Fuzzing (`verification/fuzz_native.cpp`, `verification/run_sanitizers.py`)**
   - `verification/fuzz_native.cpp` directly `#include`s the exact production header [`native/src/agentbuf_native/_kernels.hpp`](../native/src/agentbuf_native/_kernels.hpp) shared with `_native.cpp` (single source of truth; zero duplicated logic).
   - `verification/run_sanitizers.py` compiles `_native.cpp` into an ASan + UBSan (`-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer`) extension inside a temporary virtual environment, executes the native, differential, dispatch, and stress suites against it, and runs `fuzz_native.cpp` (via `-fsanitize=fuzzer,address,undefined` when `libFuzzer` is present, and always via the deterministic ASan+UBSan corpus/mutation runner).
4. **Deterministic Stdlib & Resource Regression Suites (`tests/`, `native/tests/`, `scripts/check_release.py`)**
   - Fixed conformance vectors, POSIX symlink/FIFO/socket/hard-link races, 8 MiB / 256 MiB / traced-heap resource checks, and clean-environment wheel audits.

## Property-to-Assurance Matrix

| `PROTOCOL.md` Property | Z3 Model Proof | Hypothesis Property | ASan+UBSan / C++ Fuzz | Deterministic Stdlib Tests |
| --- | --- | --- | --- | --- |
| Schema width `1..256`, `uint16_t` offsets (`<= 2040`), `stride <= 2048` | `T1.1`, `MUT1` | `test_differential_*` | `fuzz_native.cpp` (`compute_stride`, `validate_*`) | `tests/test_codec.py`, `native/tests/test_agentbuf_native.py` |
| Byte-budget exactness & `u64` non-wraparound | `T1.2a`, `T1.2b`, `MUT2` | `test_differential_*` | `fuzz_native.cpp` (`init_batch_capacity`) | `tests/test_codec.py`, `tests/check_memory_limit.py`, `tests/check_storage_limit.py` |
| Bounded `1 MiB` chunked scan (`chunk_size % stride == 0`) & `ScanIter` `128 KiB` cap | `T1.3`, `T1.5`, `MUT3` | `test_native_threshold_boundary_parity` | `fuzz_native.cpp` (`scan_target_rows`), `run_sanitizers.py` | `tests/test_reference.py`, `native/tests/test_agentbuf_native.py` |
| C++23 growth, pointer, & truncated-buffer bounds (`PY_SSIZE_T_MAX`) | `T1.4a`, `T1.4b`, `T1.5`, `MUT4`, `MUT5` | `test_native_threshold_boundary_parity` | `run_sanitizers.py` + `fuzz_native.cpp` | `native/tests/test_agentbuf_native.py` |
| IEEE 754 `binary64` bitmask equivalence, `-0.0`, & subnormals (`5e-324`) | `T2.1`, `MUT6` | `test_differential_*`, `test_adversarial_buffer_*` | `fuzz_native.cpp` + `test_rejects_flush_on_import` | `tests/test_codec.py`, `native/tests/test_agentbuf_native.py` |
| Signed two's complement `b`/`h`/`i`/`q` domain & type isolation | `T2.2` | `test_differential_*` | `fuzz_native.cpp` (`put_int`) | `tests/test_codec.py`, `native/tests/test_agentbuf_native.py` |
| 9-step fail-closed verification precedence (`header > digest > nonfinite_double`) | `T3.1`, `MUT7`, `M2C` | `test_adversarial_*` | `run_sanitizers.py` (`test_differential`) | `tests/test_reference.py`, `tests/test_handoff.py` |
| Closed 31-code `AgentBufError` registry & JSON strictness | `T3.1`, `M2C` | `test_adversarial_parse_ref_*`, `test_adversarial_buffer_*` | `run_sanitizers.py` | `tests/test_reference.py` (`test_error_contract`) |
| Pure Python vs. C++23 parity across all 6 `_NATIVE_EXPORTS` | `M2C` | `test_differential_*`, `test_all_six_native_exports_exercised` | `run_sanitizers.py` | `tests/test_dispatch.py`, `tests/test_differential.py`, `native/tests/` |
| POSIX path confinement, pre-commit rollback, `FileExistsError`, `PublishCommittedError` | `T3.2`, `MUT8`, `M2C` | `test_adversarial_buffer_and_path_*` | — (pure Python POSIX layer) | `tests/test_storage.py` |
| `Batch` close invalidation, `mmap` release, & refcount stability | — | `test_batch_lifecycle_*`, `test_native_refcount_stability` | `run_sanitizers.py` | `tests/test_batch.py`, `native/tests/test_agentbuf_native.py` |
| Zero runtime dependencies & zero `verification/` wheel leakage | — | — | — | `scripts/check_release.py`, wheel audit in CI |

## Assumptions & Out-of-Scope Trust Boundaries

- **What Z3 proves vs. does not prove**: `formal_proofs.py` formally verifies mathematical models of protocol arithmetic, IEEE 754 `binary64` bitmasks, 9-step verification precedence, and POSIX publish/commit transitions. It is **not** a mechanized whole-program proof of the CPython interpreter, the Python standard library, or C++ compiler code generation.
- **What Hypothesis, ASan/UBSan, and fuzzing establish**: They provide high-coverage empirical differential testing and runtime memory/undefined-behavior checking over finite test budgets and inputs; passing them does not constitute exhaustive proof over all possible inputs.
- **Out-of-scope trust assumptions**:
  - OS kernel, virtual memory (`mmap`), and POSIX filesystem/locking semantics (`O_NOFOLLOW`, `O_DIRECTORY`, `os.link`, `fsync`).
  - Hardware, memory, and CPU IEEE 754 FPU integrity (beyond strict compiler flags and the import-time subnormal probe in `PyInit__native`).
  - CPython runtime, standard library (`json`, `hashlib`, `struct`), and C++ toolchain correctness.
  - Sender authentication and key distribution: SHA-256 verifies integrity relative to a trusted `Reference`; if an adversary can replace both the reference and payload, sender provenance must be authenticated out of band.
  - Concurrent external file mutation: callers must keep published files immutable until all consumer `Batch` objects are closed.

## Reproduction Commands

Run from the repository root with [uv](https://docs.astral.sh/uv/):

```sh
# 1. Z3 formal proofs, 8 anti-vacuous negative mutations, and model-to-code conformance
uv run --script verification/formal_proofs.py --require-native

# 2. Hypothesis property-based & pure-vs-native differential tests
uv run --script verification/test_properties.py --examples 200 --require-native

# 3. ASan + UBSan instrumented _native extension tests & C++23 kernel fuzzer
uv run --no-project python -B verification/run_sanitizers.py --fuzz-iters 50000

# 4. Core stdlib tests & isolated wheel release audit
PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
uv --no-cache run --no-project python -B scripts/check_release.py
```
