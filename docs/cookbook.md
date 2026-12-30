# AgentBuf Integration Cookbook & Troubleshooting

Practical patterns for integrating AgentBuf (`AGBUF001`) into MCP servers, Python agent frameworks, and production observability pipelines.

## 1. Platform support boundary

- POSIX (`macOS`, `Linux`, `WSL`): Full support for `publish`, `open_verified`, `prune` (uses `O_DIRECTORY | O_NOFOLLOW`, `O_NONBLOCK`, `S_ISREG`, and exclusive `os.link`), plus `pack_rows` / `read_buffer`. Producer and consumer processes must share the same mounted `root` directory with permissions to read `0o400` files (typically same UID) on a filesystem supporting hard links (`os.link`).
- Windows (native): Use `pack_rows` / `read_buffer` for in-memory or out-of-band byte-channel handoffs (`path=None`). `publish` / `open_verified` / `prune` target POSIX directories.

## 2. MCP server integration (`FastMCP` / official `mcp` SDK)

Keep `root` owned by the server process, call `preload()` once at startup, and declare `instructions` so the model passes `Reference` JSON verbatim:

```python
from pathlib import Path
from agentbuf import AgentBufError, dump_ref, open_verified, preload, prune, publish

ROOT = Path("/var/lib/my-mcp-workspace")
TELEMETRY_SCHEMA = (("utc", "q", "unix_s"), ("elapsed", "i", "ms"), ("ok", "b", "bool"))

preload()  # Eagerly load agentbuf-native if installed

def collect_tool(batch_id: str, rows: list[tuple[int, int, int]]) -> str:
    (ROOT / "runs").mkdir(parents=True, exist_ok=True)
    ref = publish(ROOT, f"runs/{batch_id}.bin", TELEMETRY_SCHEMA, rows)
    return dump_ref(ref).decode("utf-8")

def summarize_tool(reference_json: str) -> dict[str, float | int]:
    try:
        with open_verified(ROOT, reference_json, expected_schema=TELEMETRY_SCHEMA) as batch:
            n = len(batch)
            total = sum(batch.column("elapsed"))
            return {"rows": n, "mean_ms": total / n if n else 0.0}
    except AgentBufError as exc:
        # Fail closed: surface code and stop instead of guessing
        raise RuntimeError(f"verification_failed:{exc.code}") from exc
```

## 3. Agent framework state injection (`PydanticAI` / `LangGraph`)

Never let the LLM supply `root`. Bind `root` in the framework's dependency/context object, and let the model pass only the `Reference` string between tools:

- Producer tool: reads `ctx.deps.workspace_root`, ensures the parent directory exists, calls `publish(...)`, and returns `dump_ref(ref).decode("utf-8")`.
- Consumer tool: reads `ctx.deps.workspace_root`, hardcodes `EXPECTED_SCHEMA`, calls `open_verified(ctx.deps.workspace_root, ref_json, expected_schema=EXPECTED_SCHEMA)`.
- Cleanup hook: after the agent run finishes, call `prune(root, "runs", max_age_s=3600, max_files=128, orphan_age_s=300)`.

## 4. Structured observability wrapper

Wrap `publish` and `open_verified` in a thin helper if you want latency, byte-volume, and native-dispatch telemetry in structured logs:

```python
import logging
import time
from agentbuf import open_verified
from agentbuf.codec import loaded_native

log = logging.getLogger("agentbuf.handoff")

def timed_open(root, ref, *, expected_schema):
    t0 = time.perf_counter()
    batch = open_verified(root, ref, expected_schema=expected_schema)
    log.info(
        "agentbuf_open",
        extra={
            "rows": batch.rows,
            "nbytes": batch.nbytes,
            "native_loaded": loaded_native() is not None,
            "verify_ms": round((time.perf_counter() - t0) * 1000, 3),
        },
    )
    return batch
```

## 5. CLI inspection and troubleshooting

Use the built-in zero-dependency CLI to inspect headers or run full 9-step verification from a shell:

```sh
python -m agentbuf inspect /path/to/batch.bin
python -m agentbuf inspect /path/to/batch.bin --ref /path/to/ref.json
python -m agentbuf verify /path/to/root /path/to/ref.json --schema '[["utc","q","unix_s"],["elapsed","i","ms"],["ok","b","bool"]]'
```

### Common error codes (`AgentBufError.code`)

| `.code` | Likely Cause | Fix |
| --- | --- | --- |
| `schema_mismatch` | Upstream changed column order, type code, or declared unit (e.g. `ms` → `us`) | Align producer and consumer `SCHEMA`, or reject incompatible upstream output |
| `invalid_double` / `nonfinite_double` | `NaN` or `±Infinity` on encode (`invalid_double`) or decoded from bytes (`nonfinite_double`) | Filter or encode missingness with an explicit `("col_valid", "b", "flag")` column |
| `invalid_integer` | `bool`, non-`int`, or out-of-range integer passed to `"b"`/`"h"`/`"i"`/`"q"` | Cast booleans explicitly (`int(ok)`) and widen integer type code if needed |
| `size_mismatch` | Truncated file, wrong `rows` count, or corrupted reference | Re-publish to a fresh path; never overwrite in place |
| `digest_mismatch` | File bytes modified after `publish()` or paired with wrong `Reference` | Treat as tampered/corrupted; re-run producer |
| `invalid_path_component` | Symlink, `..`, backslash, or leading `/` in `ref.path` | Pass relative POSIX paths only under a trusted `root` |

*(Note: Existing target paths on `publish()` raise Python's built-in `FileExistsError` rather than `AgentBufError`; include a unique `batch_id` or timestamp in `rel_path`. Missing parent directories raise `FileNotFoundError`.)*
