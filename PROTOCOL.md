# AgentBuf v0.1 protocol

Reference version **1** identifies the JSON message. **ISRROW01** independently identifies the payload layout. The same payload can travel in a byte channel or live in a shared file. Both parties must agree on the schema and transport before reading a message.

## Reference v1

Send one UTF-8 JSON object. This file reference describes the first vector below.

```json
{"ref_version":1,"format":"ISRROW01","path":"batches/demo.bin","schema":[["id","q","index"],["ms","i","ms"],["score","d","ratio"]],"rows":2,"nbytes":110,"sha256":"fcf4b97433fe0d7821b36cc12f432d5c673cbc040a65d86fe99f94126fc5ed18"}
```

| Field | Required value |
| --- | --- |
| `ref_version` | JSON integer 1 |
| `format` | Exact string `ISRROW01` |
| `path` | Nonempty relative string for files. Omit entirely for buffers. Explicit null is invalid. |
| `schema` | Ordered array of field triples, as defined below |
| `rows` | Nonnegative JSON integer N, including zero |
| `nbytes` | JSON integer equal to 12 + L + N × W |
| `sha256` | Exactly 64 lowercase ASCII hex digits, SHA-256 of all payload bytes including the header |

Only these seven keys (six for a buffer) are valid. Integers exclude booleans and floating-point tokens. Reject duplicate keys anywhere after JSON escape decoding, nonstandard numeric constants, BOMs, invalid UTF-8 and extra objects. The writer uses compact JSON in the order shown. Reference whitespace and key order are insignificant on input.

Use `parse_ref(raw, max_ref_bytes=131072)` on external messages. The budget counts UTF-8 bytes before parsing. `dump_ref(ref)` returns bytes. Both readers accept an immutable `Reference` or raw JSON `str` or `bytes`. A dictionary loses evidence of duplicate keys and is rejected. The examples frame one message by EOF. Applications must supply their own framing for streams of messages.

## ISRROW01

All offsets and lengths count bytes. Integers are little-endian. Rows are contiguous in schema order without separators, padding or trailers.

| Offset | Length | Content |
| ---: | ---: | --- |
| 0 | 8 | ASCII `ISRROW01` |
| 8 | 4 | Unsigned 32-bit length L of the encoded schema |
| 12 | L | Canonical UTF-8 JSON schema |
| 12 + L | N × W | N rows, each W bytes wide |

A schema has 1–256 triples `[name, code, unit]`. Python accepts lists or tuples at both levels. Names are unique strings satisfying Python's `str.isidentifier()` on the running version, including keywords. Each unit must contain a non-whitespace character. Names and units exclude U+0000–001F, U+007F and surrogate code points. Compare strings exactly, preserving whitespace and Unicode spelling. Never normalize names or convert units implicitly.

The canonical schema is exactly `json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8")` with L ≤ 65,536. Compare the complete header to the locally reconstructed bytes. Alternative JSON spellings, extra whitespace and a BOM fail this comparison. W is the sum of the field widths.

| Code | Bytes | Domain |
| --- | ---: | --- |
| `b` | 1 | signed two's complement, −128 to 127 |
| `h` | 2 | signed two's complement, −32,768 to 32,767 |
| `i` | 4 | signed two's complement, −2³¹ to 2³¹−1 |
| `q` | 8 | signed two's complement, −2⁶³ to 2⁶³−1 |
| `d` | 8 | finite IEEE 754 binary64, including both zeros and subnormals |

Integer columns accept exact built-in `int` only. A double accepts an exact built-in finite `float` or an exact `int` whose finite float conversion round-trips through `int`. For example, 2⁵³+2 passes and 2⁵³+1 fails. Reject booleans, numeric subclasses, nulls, infinities and all NaNs. Preserve −0.0 and the smallest positive subnormal (`5e-324` encodes as `0100000000000000`). Represent missing data with a separate validity field and filter placeholders before aggregation.

Use ordered iterables for rows and cells. Exclude strings, bytes, bytearrays, memory views, mappings and sets at both levels. Each row must contain exactly one value per column. Check iterable width with at most one extra cell.

## Transport and verification

- `pack_rows` returns payload bytes and a pathless reference. Send both. `read_buffer` requires exact immutable `bytes`. Both default to 8,388,608 bytes including the header. Reject an oversized header before touching rows. Otherwise consume at most ⌊(budget − 12 − L) / W⌋ + 1 rows and fail at the first excess row. No disk spill.
- For files, the caller selects a trusted, nonempty root independently. Pin it once with a directory descriptor. The root itself can follow system symlinks. Split the raw relative path on `/` before normalization. Reject empty segments, `.`, `..`, backslashes, ASCII controls including DEL, surrogates and components over 255 UTF-8 bytes. Traverse existing directories relative to pinned descriptors with `O_DIRECTORY | O_NOFOLLOW`. Never interpret paths as commands or URLs.
- `publish` streams into an exclusive random temporary file in the target directory (mode 0600), hashing as it writes. Flush, change to 0400, fsync and close before committing with a hard link. Never overwrite. On pre-commit failure attempt to unlink the temporary file and preserve the original exception. After commit remove the temporary name. Failure here leaves the target committed. Directory durability after power loss is outside this contract.
- `open_verified` defaults to 268,435,456 bytes. Only this reader accepts `max_bytes=None` for unlimited size. Explicit budgets require exact nonnegative integers. Open the final file read-only with `O_NOFOLLOW | O_NONBLOCK`. Verify regular-file type and length on the same descriptor used to read or map. Files over 1,048,576 bytes use a read-only mapping.

Both readers check arguments, reference shape and versions, transport, schema including units against the required independent `expected_schema`, length equation and budget before reading. Check actual size, exact header, row alignment and count. In a bounded scan hash the entire payload and check all double fields for finiteness. A digest failure takes precedence over a simultaneous nonfinite value. Expose rows only after success.

A trusted reference binds the payload. Its digest excludes the path, sender and task identity. A party able to replace both parts can recompute the digest. Authenticate references separately and keep files stable through verification and use. Concurrent truncation of a mapping can crash the reader. Retention belongs to the workspace owner.

## Python reader and errors

Use a batch in a `with` block. Integer indexing yields a tuple, slicing yields a list, and iteration yields tuples lazily. `scan` selects distinct names in schema order from a nonempty list or tuple, or all fields with `None`. `column` yields scalars and `to_list` materializes rows. Bounds follow Python slicing. Reject boolean indices and scan bounds. Validate selections immediately. After idempotent close, metadata and length remain available. Reads and unfinished iterators raise `ValueError`.

| Exception | Meaning or example code |
| --- | --- |
| `VersionError` | `unsupported_ref_version`, `unsupported_format` |
| `StructureError` | Malformed JSON, `duplicate_json_key`, wrong fields, `schema_mismatch`, `invalid_nbytes`, `size_mismatch`, `header_mismatch` |
| `PathError` | `invalid_root`, `invalid_path_component`, `not_regular_file` |
| `LimitError` | Reference, schema, column or payload budget exceeded |
| `IntegrityError` | `digest_mismatch` |
| `ValueDomainError` | Invalid cells, row width or `nonfinite_double` |
| `PublishCommittedError` | `cleanup_failed` while removing the temporary name or closing the directory after commit, with `committed=True`, `ref` and the original OS error as cause |

These classes derive from `AgentBufError` and expose a string `.code`. API mistakes use ordinary `TypeError`, `ValueError`, `KeyError` or `IndexError`. Existing targets raise `FileExistsError`. Missing parents raise `FileNotFoundError`. Other OS failures can propagate.

## Conformance vectors

Concatenate the hex lines in each block. The [literal test fixtures](tests/vectors.py) are independent of the encoder.

**A** uses the example reference and rows `(9007199254740993, 42, -0.0)` and `(-2, 17, 0.5)`. L = 58, W = 20, total = 110 bytes. The reference above supplies the digest.

```hex
495352524f5730313a000000
5b5b226964222c2271222c22696e646578225d2c5b226d73222c2269222c226d73225d2c5b2273636f7265222c2264222c22726174696f225d5d
01000000000020002a0000000000000000000080
feffffffffffffff11000000000000000000e03f
```

**B** uses `[["x","b","µs"],["y","h","n"]]` with U+00B5. L = 31 and W = 3. The first two lines alone give the empty table (43 bytes, SHA-256 `e107e5a404ada5def3405f295edd4117277ef8bccc2ffe719d89afdbb9707022`). Adding the rows `(-128, -32768)` and `(127, 32767)` gives 49 bytes with SHA-256 `b1cf43a3fb0aa682680286d4679392296c774504ba030c4350cc7c117a900f6e`.

```hex
495352524f5730311f000000
5b5b2278222c2262222c22c2b573225d2c5b2279222c2268222c226e225d5d
800080
7fff7f
```
