# Security Policy

## Supported versions

| Version | Wire Protocol | Supported |
| --- | --- | --- |
| `0.2.x` | `AGBUF001` (`Reference` `version: 1`) | Yes |
| `0.1.x` | `AGBUF001` (`Reference` `version: 1`) | No |

## Threat model and verification boundary

AgentBuf is a fail-closed boundary for passing fixed-width numeric tables between Python tools, subprocesses, and AI agent orchestrators.

### Guarantees enforced by AgentBuf

1. Strict JSON reference parsing (`parse_ref`): Rejects inputs exceeding `max_ref_bytes` (default 128 KiB), UTF-8 BOMs, duplicate JSON keys at any nesting depth (`duplicate_json_key`), non-standard JSON constants (`NaN`, `±Infinity`), missing or extra keys, and plain Python `dict` objects passed to `read_buffer` or `open_verified`.
2. Consumer-owned schema and unit enforcement: Consumers supply `expected_schema` independently of incoming messages. Any column rename, type change, reordering, or unit shift (such as `"ms"` to `"us"`, even with a matching recomputed SHA-256) raises `StructureError("schema_mismatch")` before row 0 is exposed.
3. Bounded memory and file budgets: `pack_rows` and `read_buffer` enforce `max_bytes` (default 8 MiB including the 40-byte header) and stop consuming input iterators at row `max_rows + 1`. `open_verified` enforces `max_bytes` (default 256 MiB) and `u64` / `PY_SSIZE_T_MAX` arithmetic bounds.
4. POSIX path traversal and special-file defense: `publish` and `open_verified` require a caller-supplied trusted `root`. Before any path normalization, `path` is split on `/` and checked against empty segments, `.`, `..`, backslashes, ASCII control characters, surrogates, and >255-byte UTF-8 segments. Parent directories are traversed step-by-step using `dir_fd` with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW`; target files are opened with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK` and checked via `fstat` for `S_ISREG`, preventing symlink escapes and blocking FIFOs or device nodes.
5. Exclusive read-only file commits: `publish` streams into a private `0o600` temporary file, switches permissions to `0o400`, calls `fsync` when `sync=True` (default; callers may opt into `sync=False` for ephemeral same-host handoffs), and commits atomically via `os.link` (never overwriting existing files via `rename` or `replace`).
6. Full-payload integrity and IEEE 754 domain enforcement: `read_buffer` and `open_verified` check exact byte counts, the 40-byte `AGBUF001` header (`b"AGBUF001" + schema_sha256`), full-payload SHA-256, and finiteness of every `d` (`binary64`) cell. `IntegrityError("digest_mismatch")` always takes precedence over `ValueDomainError("nonfinite_double")`.
7. Minimal Trusted Computing Base (TCB): `agentbuf` uses only the Python 3.11+ standard library with zero runtime dependencies and no `pickle`, `eval`, or `exec`. The optional `agentbuf-native` C++23 extension compiles with `-fno-fast-math` and refuses to import if the host process has FTZ/DAZ subnormal flushing enabled.

### Caller responsibilities

- Sender authentication: SHA-256 proves integrity relative to a trusted `Reference`, not sender identity. If an untrusted party can replace both the shared file and the JSON reference channel, authenticate the sender or sign references out of band.
- Immutability while mapped: Files larger than 1 MiB are opened via read-only `mmap`. Callers must not truncate or overwrite published files in place while any reader holds an open `Batch` (concurrent external truncation of a mapped file can trigger OS signals such as `SIGBUS`).
- Retention cleanup: `publish` never deletes files automatically; callers control retention explicitly via session-scoped temporary directories or `prune()` (which uses pinned `dir_fd` `os.unlink` only, never truncating in place so active read-only `mmap` handles stay `SIGBUS`-free, and never deleting non-`AGBUF001` files or live `.agentbuf-*` temporary files).

## Release integrity and supply-chain verification

Both `agentbuf` and `agentbuf-native` are built and published in GitHub Actions without long-lived PyPI API tokens:

- Keyless OIDC Trusted Publishing: `agentbuf` (`pypi` environment) and `agentbuf-native` (`pypi-native` environment) publish from isolated GitHub environments restricted to `v*` tags with manual maintainer approval and administrator bypass disabled (`can_admins_bypass: false`).
- Cryptographic provenance: PyPI distributions include PEP 740 Sigstore Digital Attestations; GitHub release workflows generate SLSA Build Provenance (`actions/attest-build-provenance`) covering all wheels, source archives, and `SHA256SUMS`.
- Immutability and signed history: Commits on `main` and `v*` release tags require cryptographic signatures under repository rulesets, and GitHub Releases are immutable once published.
- Actions and CI platform hardening: Repository Actions policies require full 40-character commit SHA pinning (`sha_pinning_required: true`), restrict execution to GitHub-owned actions plus an explicit minimal allowlist, require maintainer approval for all external fork pull requests, and default `GITHUB_TOKEN` permissions to read-only (`permissions: {}` at workflow top level).
- Continuous SAST, dependency, and runtime auditing: Pull requests and main-branch builds are scanned by CodeQL (`python`, `cpp`, and `actions` with `security-extended`, enforced by a `main` ruleset code-scanning gate), `zizmor` workflow security analysis, GitHub Dependency Review, ClusterFuzzLite (ASan/UBSan), OpenSSF Scorecard, and `step-security/harden-runner` Linux egress auditing. Dependabot version updates use a 7-day supply-chain cooldown (security updates bypass cooldown immediately).

### Verifying downloaded distributions

```sh
# Verify PyPI PEP 740 Sigstore provenance directly against PyPI
uvx pypi-attestations verify pypi \
  --repository https://github.com/philxchen/agentbuf \
  pypi:agentbuf-0.2.2-py3-none-any.whl

# Verify GitHub SLSA Build Provenance
gh attestation verify agentbuf-*.whl --repo philxchen/agentbuf

# Verify SHA-256 checksums against a release's SHA256SUMS asset
sha256sum -c SHA256SUMS

# Verify the signed Git tag
git tag -v v0.2.2
```

## Reporting a vulnerability

Do not report security vulnerabilities through public GitHub issues.

Submit a report privately via [GitHub Private Vulnerability Reporting](https://github.com/philxchen/agentbuf/security/advisories/new) and include:

1. Affected package (`agentbuf` and/or `agentbuf-native`), version, Python version, and OS/architecture.
2. A minimal reproduction script or wire payload demonstrating the issue.
3. Which invariant in [PROTOCOL.md](PROTOCOL.md) or the threat model above is violated.

We aim to acknowledge reports within 72 hours and coordinate a fix and regression test before public disclosure.
