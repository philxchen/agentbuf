# AgentBuf Canonical Wire Protocol (v1 / AGBUF001)

This document is the single canonical specification for the AgentBuf binary table layout (`AGBUF001`), the JSON `Reference` message (`version: 1`), the fail-closed verification state machine, and the closed error-code registry. Both parties must independently agree on `expected_schema` and the transport (`buffer` or `file`) before reading a payload.

## 1. JSON Reference (`version: 1`)

Send one strict UTF-8 JSON object without BOM (`\xef\xbb\xbf` or `\ufeff`). This file reference corresponds to conformance vector **A**:

```json
{"version":1,"path":"batches/demo.bin","schema":[["id","q","index"],["ms","i","ms"],["score","d","ratio"]],"rows":2,"sha256":"f36727a01378c6e16b41150ee4cb20948d63f28195296d2757113144c045865a"}
```

For an in-memory buffer payload (`pack_rows` / `read_buffer`), `"path"` is `null`:

```text
{"version":1,"path":null,"schema":[["id","q","index"],["ms","i","ms"],["score","d","ratio"]],"rows":2,"sha256":"f36727a01378c6e16b41150ee4cb20948d63f28195296d2757113144c045865a"}
```

| Field | Canonical type & constraint |
| --- | --- |
| `version` | Exact JSON integer `1` (reject booleans, floats, strings) |
| `path` | `null` for buffer transport; non-empty relative POSIX path string for file transport |
| `schema` | Ordered array of `1..256` field triples `[name, code, unit]` |
| `rows` | Exact JSON integer `N` in `[0, 2^64 - 1]` |
| `sha256` | Exactly 64 lowercase ASCII hex digits (`^[0-9a-f]{64}$`), SHA-256 of all `40 + N * W` payload bytes |

Only these exact five keys are valid. Key order and whitespace are insignificant on input; `dump_ref(ref)` emits compact UTF-8 JSON (`ensure_ascii=False, separators=(",", ":")`) in the key order above. Reject invalid UTF-8, BOMs, duplicate keys anywhere after JSON escape decoding, `NaN`/`Infinity`/`-Infinity`, extra objects or trailing bytes, and excessive nesting (`RecursionError`).

`parse_ref(raw, *, max_ref_bytes=131_072)` enforces the UTF-8 byte budget before parsing. Both `read_buffer` and `open_verified` accept an immutable `Reference` or raw JSON `str | bytes` (routing raw JSON through `parse_ref`), and reject plain `dict` inputs with `TypeError` because a Python `dict` discards duplicate-key evidence. Applications framing multiple messages over a stream must supply their own message framing.

## 2. Binary Row Layout (`AGBUF001`)

All integers and IEEE 754 doubles are little-endian. Rows are contiguous in schema order with zero separators, padding, or trailers. The binary header is fixed at **40 bytes**:

| Offset | Length | Content |
| ---: | ---: | --- |
| `0` | `8` | ASCII magic `AGBUF001` (`4147425546303031`) |
| `8` | `32` | `schema_sha256`: raw SHA-256 digest of the canonical schema UTF-8 JSON bytes |
| `40` | `N × W` | `N` contiguous records, each `W` bytes wide (`W >= 1`) |

The canonical schema bytes are `json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8")`. On the wire and in memory, `nbytes` is never transmitted separately; it is strictly derived as `40 + rows * W` and must fit within `u64` (`<= 2^64 - 1`).

### Schema & Field Rules

- `schema` has `1` to `256` triples `[name, code, unit]`. Python requires exact `tuple` or `list` at both levels (subclasses are rejected fail-closed).
- Canonical schema UTF-8 JSON must not exceed `65,536` bytes.
- `name`: exact `str`, unique within the schema, satisfying Python `str.isidentifier()` on the running interpreter (keywords allowed), excluding `U+0000..U+001F`, `U+007F`, and surrogates `U+D800..U+DFFF`.
- `code`: exact `str`, one of `b`, `h`, `i`, `q`, `d`.
- `unit`: exact `str` containing at least one non-whitespace character (`unit.strip() != ""`), excluding `U+0000..U+001F`, `U+007F`, and surrogates `U+D800..U+DFFF`.
- Strings are compared verbatim without Unicode normalization or unit conversion.

### Column Types & Value Domains

| Code | Width (bytes) | Domain |
| --- | ---: | --- |
| `b` | `1` | Signed two's complement integer, `[-128, 127]` |
| `h` | `2` | Signed two's complement integer, `[-32768, 32767]` |
| `i` | `4` | Signed two's complement integer, `[-2147483648, 2147483647]` |
| `q` | `8` | Signed two's complement integer, `[-9223372036854775808, 9223372036854775807]` |
| `d` | `8` | Finite IEEE 754 `binary64`, preserving `-0.0` and subnormals |

- Integer columns (`b`, `h`, `i`, `q`) accept exact built-in `int` (`type(v) is int`) within range only.
- Float columns (`d`) accept exact built-in finite `float` (`type(v) is float and math.isfinite(v)`) or exact built-in `int` (`type(v) is int`) whose conversion to IEEE 754 `binary64` is finite and exact (`float(v) == v`, e.g. `2**53 + 2` passes while `2**53 + 1` and `2**1024` fail).
- Reject `bool`, numeric subclasses, `None`, `Decimal`/`Fraction`, `NaN` (all signaling/quiet payloads), and `±Infinity` on both encoding and decoding. Preserve `-0.0` and the smallest positive subnormal (`5e-324` -> `0100000000000000`).
- Missing values use a separate explicit validity flag column (e.g. `("score_valid", "b", "flag")`) filtered by the consumer before aggregation.
- `rows` and non-tuple/list cell iterables reject `str`, `bytes`, `bytearray`, `memoryview`, `Mapping`, and `Set`. Row width is checked with at most `len(schema) + 1` items consumed.

## 3. Transport, POSIX Path Safety & Verification Precedence

### Memory Transport (`pack_rows` / `read_buffer`)

- `pack_rows(schema, rows, *, max_bytes=8_388_608)` checks `max_bytes` (`type is int` and `>= 0`) and `schema` first. If `max_bytes < 40`, it raises `LimitError("batch_too_large")` without touching `rows`. Otherwise it sets `max_rows = (max_bytes - 40) // W`, consumes at most `max_rows + 1` rows in a single pass, and raises `LimitError("batch_too_large")` on the first excess row without spilling to disk.
- `read_buffer` accepts exact `bytes` (`type(data) is bytes`) and defaults to `max_bytes=8_388_608`.

### POSIX File Transport (`publish` / `open_verified`)

- Callers provide a trusted non-empty `root` independently of the message (`""` raises `PathError("invalid_root")`). `root` is opened once with `os.O_RDONLY | os.O_DIRECTORY` (allowing system root prefixes such as macOS `/tmp` and `/var`).
- Relative `path` is split on `/` before any OS normalization: reject empty string, empty segments, `.`, `..`, `\`, `U+0000..U+001F`, `U+007F`, surrogates, and any component whose UTF-8 encoding exceeds `255` bytes. Traverse parent directories with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW`. Missing parent directories raise `FileNotFoundError`.
- `publish(root, path, schema, rows, *, sync=True)` checks that `sync` is exact `bool` (`TypeError` otherwise), then streams chunks into an exclusive random temporary file (`.agentbuf-<hex>`, mode `0o600`) inside the pinned parent directory while computing incremental SHA-256. Before committing via `os.link(..., follow_symlinks=False)`, it calls `flush()`, `os.fchmod(fd, 0o400)`, `os.fsync(fd)` when `sync=True` (default), and `close()`. Setting `sync=False` omits only `os.fsync(fd)` for ephemeral same-host handoffs (relying on OS page-cache visibility rather than disk-barrier durability while retaining `0o400`, exclusive hard-link commit, and full consumer verification; neither mode calls `fsync` on the parent directory). An existing target raises `FileExistsError` without overwriting. Any pre-commit failure unlinks the temporary file and re-raises the original exception. Once `os.link` succeeds, failure to unlink the temporary file or close the directory raises `PublishCommittedError` (`committed=True`, `code="cleanup_failed"`, `.ref`, `__cause__`) without rolling back the target.
- `open_verified` defaults to `max_bytes=268_435_456` (or `None` to disable the size cap). It opens the target with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, verifies `stat.S_ISREG(st.st_mode)` and `st.st_size == expected_nbytes` on the same descriptor (using `os.stat(..., follow_symlinks=False)` only to classify `ENXIO`/`ENODEV`/`EOPNOTSUPP` open failures as `not_regular_file`), and maps files larger than `1,048,576` bytes with read-only `mmap`.
- `prune(root, directory=None, *, max_age_s=None, max_bytes=None, max_files=None, orphan_age_s=None)` performs a non-recursive, unlink-only retention pass inside a pinned directory (`O_DIRECTORY | O_NOFOLLOW`, rejecting symlink escapes and invalid path segments). It removes committed regular files (`S_ISREG`, size `>= 40`, leading 8-byte `AGBUF001` magic) oldest-first by `(st_mtime_ns, name)` without truncating or rewriting any file in place, so active readers holding open read-only `mmap` handles remain `SIGBUS`-safe. Subdirectories, symlinks, special files, and non-`AGBUF001` files are never deleted; `.agentbuf-*` temporary files are unlinked only when `orphan_age_s` is explicitly supplied and elapsed.

### Verification Precedence (Fail-Closed)

Both `read_buffer` and `open_verified` execute checks in this exact order before exposing a `Batch`:

1. Validate caller arguments (`data` exact `bytes` for buffer, non-empty `root` for file, `max_bytes` budget validity).
2. Validate `expected_schema`.
3. Validate `ref` (calling `parse_ref` if `ref` is `str | bytes`).
4. Enforce transport `path` shape (`missing_path` for file, `unexpected_path` for buffer).
5. Verify `ref.schema == expected_schema` (`schema_mismatch`).
6. Compute `expected_nbytes = 40 + ref.rows * W`; verify `expected_nbytes <= 2^64 - 1` and (`max_bytes is None` or `expected_nbytes <= max_bytes`) (`batch_too_large`).
7. Acquire payload bytes/mapping (`open_verified`: pinned path traversal, `S_ISREG`, `st_size == expected_nbytes`).
8. Verify `len(data) == expected_nbytes` (`size_mismatch`), then exact 40-byte header equality `data[:40] == expected_header` (`header_mismatch`).
9. Perform a single bounded chunked pass over `[40, expected_nbytes)` computing full SHA-256 and checking all `d` column values for finiteness. **`IntegrityError("digest_mismatch")` takes precedence over `ValueDomainError("nonfinite_double")`.**

**Trust boundary.** SHA-256 detects tampering relative to a trusted reference; it does not authenticate the sender if an attacker can replace both the reference and the payload. Callers must keep shared files immutable while any `Batch` remains open.

### Python `Batch` Contract

`Batch` supports `with`, idempotent `close()`, `.schema`, `.rows`, `.nbytes`, `.sha256`, `.closed`, and `len(batch)` (metadata and `len` remain readable after `close()`). Indexing (`int` or `slice`, rejecting `bool`), iteration, `scan(columns=None, *, start=None, stop=None)`, `column(name, *, start=None, stop=None)`, and `to_list(...)` reject invalid arguments immediately, forbid duplicate or out-of-order column selections, forbid `bool` scan bounds, never retain buffer exports across `yield`, and raise `ValueError` once closed.

## 4. Closed Error Code Registry

Every protocol/verification failure raises a subclass of `AgentBufError(Exception)` carrying an exact `.code` string from this closed table (no other `AgentBufError` codes exist):

| Exception | Exhaustive `.code` values | Trigger condition |
| --- | --- | --- |
| `VersionError` | `unsupported_version` | `ref.version != 1` (or non-exact-`int`) |
| `PathError` | `invalid_root` | Empty `root` (`""`) |
| `PathError` | `invalid_path_component` | Invalid `/` segment, `\`/control/surrogate, `>255` UTF-8 bytes, or `ELOOP`/`ENOTDIR` |
| `PathError` | `not_regular_file` | Target is FIFO, socket, symlink, directory, or device node |
| `LimitError` | `reference_too_large` | Raw reference UTF-8 byte length exceeds `max_ref_bytes` |
| `LimitError` | `too_many_columns` | Schema has more than `256` columns |
| `LimitError` | `schema_too_large` | Canonical schema UTF-8 JSON exceeds `65,536` bytes |
| `LimitError` | `batch_too_large` | `max_bytes < 40`, rows exceed `(max_bytes - 40) // W`, `expected_nbytes > max_bytes`, or `u64` overflow |
| `IntegrityError` | `digest_mismatch` | Full-payload SHA-256 does not equal `ref.sha256` |
| `StructureError` | `invalid_json` | Invalid UTF-8, BOM, syntax error, nesting overflow, or `NaN`/`±Infinity` constant |
| `StructureError` | `duplicate_json_key` | Duplicate JSON key at any object depth after escape decoding |
| `StructureError` | `invalid_reference` | Top-level JSON is not an object or key set is not `{"version","path","schema","rows","sha256"}` |
| `StructureError` | `invalid_path_type` | `path` is neither `str` nor `None` |
| `StructureError` | `invalid_rows` | `rows` is not exact `int` in `[0, 2^64 - 1]` |
| `StructureError` | `invalid_sha256` | `sha256` is not 64 lowercase ASCII hex digits |
| `StructureError` | `missing_path` | `open_verified` received `path is None` |
| `StructureError` | `unexpected_path` | `read_buffer` received non-`None` `path` |
| `StructureError` | `invalid_schema` | `schema` is empty or not exact `tuple`/`list` |
| `StructureError` | `invalid_field` | Schema entry is not exact `tuple`/`list` of length `3` |
| `StructureError` | `invalid_field_name` | Name is not valid identifier `str`, contains forbidden chars, or duplicates an earlier name |
| `StructureError` | `invalid_type_code` | Type code is not in `{"b","h","i","q","d"}` |
| `StructureError` | `invalid_unit` | Unit is not non-blank valid `str` |
| `StructureError` | `schema_mismatch` | `ref.schema != expected_schema` |
| `StructureError` | `size_mismatch` | Payload byte length or `st_size` differs from `40 + rows * W` |
| `StructureError` | `header_mismatch` | Payload bytes `0..40` differ from `b"AGBUF001" + schema_sha256` |
| `ValueDomainError` | `invalid_row` | Row is not iterable or is a forbidden container (`str`/`bytes`/`bytearray`/`memoryview`/`Mapping`/`Set`) |
| `ValueDomainError` | `row_width_mismatch` | Row length differs from column count |
| `ValueDomainError` | `invalid_integer` | `b`/`h`/`i`/`q` cell is not exact `int` or is out of range |
| `ValueDomainError` | `invalid_double` | `d` cell is not exact finite `float` or lossless `int` |
| `ValueDomainError` | `nonfinite_double` | Decoded `binary64` cell is `NaN` or `±Infinity` |
| `PublishCommittedError` | `cleanup_failed` | Post-commit `unlink` or directory `close` failed (`committed=True`, `.ref`, `__cause__`) |

Python API type/usage mistakes raise `TypeError`, `ValueError`, `KeyError`, or `IndexError`. Existing publish targets raise `FileExistsError`; missing parent directories raise `FileNotFoundError`; other OS failures propagate as `OSError`.

## 5. Conformance Vectors

Concatenate the hex lines in each block. Independent fixtures live in [tests/vectors.py](tests/vectors.py).

**Vector A** uses the example reference above and rows `(9007199254740993, 42, -0.0)` and `(-2, 17, 0.5)`. `W = 20`, total = `80` bytes (`40` header + `40` payload), SHA-256 `f36727a01378c6e16b41150ee4cb20948d63f28195296d2757113144c045865a`.

```hex
4147425546303031
55bb8e675586d68a922646eaf966918c7ba83b4f53a45e504dbd75c14eeb7d45
01000000000020002a0000000000000000000080
feffffffffffffff11000000000000000000e03f
```

**Vector B** uses `[["x","b","µs"],["y","h","n"]]` (`µ` = U+00B5), `W = 3`. The header line (`40` bytes) alone gives the empty table (SHA-256 `3ceb4c07092b63d4604ddb1338d8c114d8fc27613e284b3561ca97da859af093`). Adding rows `(-128, -32768)` and `(127, 32767)` gives `46` bytes with SHA-256 `a96c631f1818437065d83faa32d8baef9be5df98b750e85f534ab7241fddbc67`.

```hex
4147425546303031
ed347917b9114dde34cb5c8e87adcc6963d93ccb398a99c421245801617ac321
800080
7fff7f
```
