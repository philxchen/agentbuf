# agentbuf-native

Optional zero-dependency C++23 extension that accelerates [AgentBuf](https://github.com/philxchen/agentbuf) row packing, IEEE 754 `binary64` finiteness verification, and lazy column/row iteration.

## Overview

`agentbuf` runs out of the box on the Python 3.11+ standard library (`dependencies = []`). Installing `agentbuf-native` alongside `agentbuf` enables compiled C++23 kernels with identical wire bytes, validation order, and error codes:

- **Three-tier dispatch**:
  - Batches up to `NATIVE_THRESHOLD = 16,384` rows stay on pure Python in cold processes so short scripts pay zero `dlopen` overhead.
  - Batches larger than `16,384` rows lazy-load `agentbuf_native._native` automatically.
  - Long-lived workers can call `agentbuf.preload()` (or `agentbuf.preload(required=True)`) at startup to enable native kernels across all batch sizes.
- **Strict IEEE 754 semantics**:
  - Compiled with `-std=c++23 -O3 -fno-fast-math -ffp-contract=off` (plus `-fdenormal-fp-math=ieee` on Clang) and compile-time guards rejecting `__FAST_MATH__` or `__FINITE_MATH_ONLY__`.
  - `PyInit__native` runs an import-time subnormal probe (`5e-324`) and refuses to load if the process has flush-to-zero (FTZ) or denormals-are-zero (DAZ) enabled.
- **6-symbol internal ABI**: `pack_record`, `pack_batch`, `pack_seq`, `all_finite_doubles`, `iter_column`, and `iter_scan`.

## Installation

From PyPI (together with `agentbuf`):

```sh
uv pip install agentbuf agentbuf-native
```

From a local Git checkout (requires a C++23 compiler such as Clang 17+ or GCC 13+ and matching CPython development headers):

```sh
uv build --no-build-isolation --wheel --out-dir dist native
uv pip install --no-index --no-deps dist/agentbuf_native-*.whl
```

Verify that `agentbuf` detects and loads the native extension:

```sh
python -c "import agentbuf; assert agentbuf.preload(required=True); print('agentbuf-native active')"
```

## License

Licensed under the [Apache License 2.0](https://github.com/philxchen/agentbuf/blob/main/LICENSE).
