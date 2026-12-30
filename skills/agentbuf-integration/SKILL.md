---
name: agentbuf-integration
description: Integrate AgentBuf (`AGBUF001`) into Python tools or MCP servers to pass fixed-width numeric tables by verified Reference instead of raw rows.
---

# AgentBuf Integration Skill

Use this skill when wiring two local Python tools, a subprocess pipeline, or an MCP server to exchange fixed-width numeric tables via `agentbuf` (`AGBUF001`).

## Step 1: Confirm AgentBuf fits the workload

Proceed only if all of these hold:
1. Data is a fixed-width numeric table (`b`, `h`, `i`, `q`, `d` columns; no variable-length strings or nested objects).
2. Table size is typically `>= 100` rows (for `< 100` rows or pre-known summaries, return JSON directly).
3. Downstream tools need the raw rows later (e.g., user/agent chooses filter thresholds after collection).
4. For `publish` / `open_verified`, both producer and consumer share a POSIX filesystem (macOS / Linux). Otherwise use `pack_rows` / `read_buffer`.

## Step 2: Define canonical schema and units

- Declare `SCHEMA` as a tuple of `(name, type_code, unit)` triples, e.g.:
  ```python
  TELEMETRY_SCHEMA = (
      ("utc", "q", "unix_s"),
      ("elapsed", "i", "ms"),
      ("score", "d", "ratio"),
      ("ok", "b", "bool"),
  )
  ```
- Represent missing/nullable values with an explicit validity flag column such as `("score_valid", "b", "flag")`, never `None`, `NaN`, or `±Infinity`.
- Do not pass `bool` for integer columns (`"b"`, `"h"`, `"i"`, `"q"`); convert explicitly with `int(flag)`.

## Step 3: Producer implementation

- Pin a deployment-owned `root` directory (never derived from LLM arguments).
- Create parent directories under `root` before calling `publish`.
- Stream rows to a unique relative POSIX path (never overwrite existing files):
  ```python
  from agentbuf import dump_ref, publish

  ref = publish(root, f"runs/{batch_id}.bin", TELEMETRY_SCHEMA, rows)
  return dump_ref(ref).decode("utf-8")  # compact UTF-8 JSON Reference
  ```
- For ephemeral same-host handoffs on high-latency cloud disks, pass `sync=False` (or place `root` on `tmpfs` such as `/dev/shm`).

## Step 4: Consumer implementation

- Independently declare `EXPECTED_SCHEMA` in the consumer.
- Open with `with open_verified(...)` (or `with read_buffer(...)` for in-memory bytes):
  ```python
  from agentbuf import open_verified

  with open_verified(root, ref_or_json, expected_schema=EXPECTED_SCHEMA) as batch:
      elapsed_sum = sum(batch.column("elapsed"))
  ```
- Never read `.bin` files with `open()` or `json.loads()`; never pass `plain dict` to `read_buffer` or `open_verified` (pass `Reference` or raw JSON `str`/`bytes`).

## Step 5: Resident MCP servers and retention

- Call `agentbuf.preload()` once at server startup so large batches (`> 16,384` rows) use `agentbuf-native` when installed without `dlopen` latency.
- Include `instructions` in MCP `initialize` telling the model to pass the 5-key `Reference` verbatim and never open `.bin` files directly.
- Bound workspace growth with `prune(root, "runs", max_age_s=..., max_bytes=..., max_files=..., orphan_age_s=...)` after consumers finish.

## Verification checklist

- [ ] `expected_schema` is declared independently on every consumer.
- [ ] `root` is owned by the host/server, not controlled by model input.
- [ ] All `Batch` objects are managed with `with`.
- [ ] `AgentBufError` is caught fail-closed, surfacing `.code` without fabricating fallback data.
- [ ] Tested with both a valid handoff and a unit/schema mismatch (`verification_failed:schema_mismatch`).
