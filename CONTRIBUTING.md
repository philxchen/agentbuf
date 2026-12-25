# Contributing to AgentBuf

Thank you for considering contributing to **AgentBuf**!

AgentBuf is intentionally small, fail-closed, and zero-dependency. Please review these core invariants before opening a pull request.

## Core Design Invariants

1. **Canonical specification**: [PROTOCOL.md](PROTOCOL.md) is the single source of truth for the `AGBUF001` wire format (40-byte fixed header + contiguous little-endian rows), the 5-key JSON `Reference` (`version: 1`), the 9-step verification order, and the closed 31-code `AgentBufError` registry.
2. **Minimal Trusted Computing Base (TCB)**:
   - `src/agentbuf/` must use only the **Python 3.11+ standard library** (`dependencies = []`).
   - Do not add dynamic `exec()` / `eval()` code generation, `pickle`, global layout caches, validation-bypass constructors, or implicit container subclass duck-typing.
   - Optional C++23 acceleration lives strictly in `native/` (`agentbuf-native`) and must preserve bit-exact wire output, IEEE 754 `-0.0` / subnormal semantics (`-fno-fast-math`), validation order, and error codes.
3. **Protocol change synchronization**: Any change affecting wire bytes, reference fields, validation precedence, or `.code` values must update [PROTOCOL.md](PROTOCOL.md), [tests/vectors.py](tests/vectors.py), and the full regression + differential test suites in the same PR.
4. **Repository hygiene**: `scripts/check_release.py` audits tracked files to keep private local paths and binary artifacts out of the repository and wheels.

## Development Setup & Verification

AgentBuf uses [uv](https://docs.astral.sh/uv/) for isolated testing and builds.

### Core standard-library suite & resource checks

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_storage_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_handoff.py
```

### Release hygiene & benchmark audit checks

```sh
uv --no-cache run --no-project python -B scripts/check_release.py
uv --no-cache run --no-project python -B -m unittest discover -s scripts -v
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
```

### Optional C++23 native build & verification suite

If your change touches `native/` or protocol verification logic, also run:

```sh
uv build --no-build-isolation --wheel --out-dir dist native
uv run --frozen --script verification/formal_proofs.py --require-native
uv run --frozen --script verification/test_properties.py --examples 200 --require-native
uv run --no-project python -B verification/run_sanitizers.py --fuzz-iters 50000
```

## Opening Issues & Pull Requests

- **Security vulnerabilities**: Please **do not** open public issues. Follow [SECURITY.md](SECURITY.md) to submit a private report via GitHub Private Vulnerability Reporting.
- **Workflow & integration proposals**: Before adding a new feature or transport adapter, open an issue describing the real multi-tool workflow, why the producer cannot return a summary directly, and who owns the shared directory / retention lifecycle.
- **Pull requests**: Keep PRs focused, include regression tests for bug fixes, and note your Python version, OS, and commands run in the PR description.

## License

By contributing to AgentBuf, you agree that your contributions will be licensed under the [Apache License 2.0](LICENSE).
