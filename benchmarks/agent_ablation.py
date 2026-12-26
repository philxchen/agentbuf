"""Agent pipeline-level ablation benchmark for AgentBuf (AGBUF001).

Evaluates two modes:
1. --mode offline (zero external dependencies or network required):
   - Context Footprint (2x2 matrix: encoding x handoff mode) across N = 10..1,000,000 rows
   - Adversarial / Anomalous Input Interception Rate (16 data/schema/value vectors across
     inline CSV, inline JSON, naive ref-JSON, and AgentBuf + 8 POSIX/limit vectors for
     pass-by-reference transports)
   - Local deterministic tool-pipeline compute latency (pure Python & optional native)

2. --mode llm (requires API key / local OpenAI-compatible endpoint & optional tiktoken):
   - Measures real prompt/completion/total tokens, end-to-end LLM + tool latency,
     numerical hallucination rate, unit conversion error rate, and anomaly interception rate
     via pure-stdlib urllib.request.
"""

import argparse
import csv
import hashlib
import io
import json
import math
import os
import platform
import random
import re
import signal
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve()
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

import audit_jitter

BASE_SCHEMA = audit_jitter.BASE_SCHEMA
MIXED_SCHEMA = audit_jitter.MIXED_SCHEMA
_make_rows = audit_jitter.make_rows
_expected_elapsed_sum = audit_jitter.expected_elapsed_sum
_native_available = audit_jitter.native_installed


def _format_csv(schema: tuple, rows: list[tuple]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([name for name, _, _ in schema])
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _format_json_rows(rows: list[tuple]) -> bytes:
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _format_json_objects(schema: tuple, rows: list[tuple]) -> bytes:
    names = [name for name, _, _ in schema]
    objs = [dict(zip(names, r)) for r in rows]
    return json.dumps(objs, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _lexeme_count(text: str) -> int:
    """Count punctuation/number/identifier lexemes deterministically without external deps."""
    return len(re.findall(r"[A-Za-z_][A-Za-z0-9_]*|-?\d+(?:\.\d+)?|[^\sA-Za-z0-9_]", text))


def _maybe_tiktoken_count(text: str, encoding_name: str | None) -> int | None:
    if not encoding_name:
        return None
    try:
        import tiktoken  # type: ignore
    except ImportError:
        return None
    enc = tiktoken.get_encoding(encoding_name)
    return len(enc.encode(text))


def measure_context_footprint(tokenizer_name: str | None) -> dict:
    """Measure exact 2x2 encoding x handoff context sizes across row counts."""
    sys.path.insert(0, str(ROOT / "src"))
    import agentbuf

    scales = (10, 100, 1_000, 10_000, 100_000)
    rows_records = []
    # Include 1,000,000 for file-reference vs inline size comparison
    for n in (*scales, 1_000_000):
        rows = _make_rows(n, mixed=False)
        csv_bytes = _format_csv(BASE_SCHEMA, rows)
        jrows_bytes = _format_json_rows(rows)
        jobjs_bytes = _format_json_objects(BASE_SCHEMA, rows)

        # AgentBuf binary + compact 5-key JSON reference
        if n <= 100_000:
            ab_payload, ab_ref = agentbuf.pack_rows(BASE_SCHEMA, rows)
            ab_wire = agentbuf.dump_ref(ab_ref)
            ab_payload_b = len(ab_payload)
        else:
            # 1M file reference (40 + 1M * 17 bytes; deterministic header + row width)
            ab_payload_b = 40 + n * 17
            fake_sha = "0" * 64
            ab_ref_obj = agentbuf.Reference(1, "runs/timing.bin", BASE_SCHEMA, n, fake_sha)
            ab_wire = agentbuf.dump_ref(ab_ref_obj)

        # 2x2 control: pass-by-reference wrapping raw CSV/JSON file metadata
        csv_ref_wire = json.dumps(
            {
                "version": 1,
                "path": "runs/timing.csv",
                "format": "csv",
                "schema": BASE_SCHEMA,
                "rows": n,
                "sha256": hashlib.sha256(csv_bytes).hexdigest(),
            },
            separators=(",", ":"),
        ).encode("utf-8")
        json_ref_wire = json.dumps(
            {
                "version": 1,
                "path": "runs/timing.json",
                "format": "json_rows",
                "schema": BASE_SCHEMA,
                "rows": n,
                "sha256": hashlib.sha256(jrows_bytes).hexdigest(),
            },
            separators=(",", ":"),
        ).encode("utf-8")

        csv_text = csv_bytes.decode("utf-8")
        jrows_text = jrows_bytes.decode("utf-8")
        jobjs_text = jobjs_bytes.decode("utf-8")
        ab_text = ab_wire.decode("utf-8")

        entry = {
            "rows": n,
            "inline_csv_B": len(csv_bytes),
            "inline_json_rows_B": len(jrows_bytes),
            "inline_json_objects_B": len(jobjs_bytes),
            "ref_csv_B": len(csv_ref_wire),
            "ref_json_B": len(json_ref_wire),
            "agentbuf_ref_B": len(ab_wire),
            "agentbuf_payload_B": ab_payload_b,
            "reduction_vs_csv_pct": round(100.0 * (1.0 - len(ab_wire) / len(csv_bytes)), 3),
            "reduction_vs_json_rows_pct": round(100.0 * (1.0 - len(ab_wire) / len(jrows_bytes)), 3),
            "reduction_vs_json_objs_pct": round(100.0 * (1.0 - len(ab_wire) / len(jobjs_bytes)), 3),
            "lexemes_inline_csv": _lexeme_count(csv_text) if n <= 100_000 else None,
            "lexemes_inline_json_rows": _lexeme_count(jrows_text) if n <= 100_000 else None,
            "lexemes_agentbuf_ref": _lexeme_count(ab_text),
            "tokens_inline_csv": _maybe_tiktoken_count(csv_text, tokenizer_name) if n <= 100_000 else None,
            "tokens_inline_json_rows": _maybe_tiktoken_count(jrows_text, tokenizer_name) if n <= 100_000 else None,
            "tokens_inline_json_objects": _maybe_tiktoken_count(jobjs_text, tokenizer_name) if n <= 100_000 else None,
            "tokens_agentbuf_ref": _maybe_tiktoken_count(ab_text, tokenizer_name),
        }
        rows_records.append(entry)

    return {
        "tokenizer": tokenizer_name if _maybe_tiktoken_count("test", tokenizer_name) is not None else None,
        "records": rows_records,
    }


def _naive_csv_consume(raw_bytes: bytes, expected_schema: tuple, expected_rows: int) -> tuple[str, str]:
    """Simulate typical naive CSV context/file consumer without strict protocol validation."""
    try:
        text = raw_bytes.decode("utf-8")
        reader = csv.DictReader(io.StringIO(text))
        rows = list(reader)
        total = 0.0
        for r in rows:
            total += float(r["elapsed"])
            if "count" in r and r["count"] != "":
                _ = float(r["count"])
            if "score" in r and r["score"] != "":
                total += float(r["score"])
        if math.isnan(total) or math.isinf(total):
            return "SILENT_CORRUPT", f"non-finite aggregate {total}"
        return "SILENT_CORRUPT", f"accepted unverified aggregate={total} over {len(rows)} rows"
    except Exception as exc:
        return "INTERCEPTED", type(exc).__name__


def _naive_json_consume(raw_bytes: bytes, expected_schema: tuple, expected_rows: int) -> tuple[str, str]:
    """Simulate typical naive JSON consumer (default json.loads, no schema/unit/finite checks)."""
    try:
        obj = json.loads(raw_bytes.decode("utf-8"))
        if isinstance(obj, dict) and "rows" in obj and isinstance(obj["rows"], list):
            records = obj["rows"]
        elif isinstance(obj, list):
            records = obj
        else:
            return "INTERCEPTED", "bad_shape"
        total = 0
        for r in records:
            if isinstance(r, dict):
                total += r["elapsed"]
                if "count" in r:
                    _ = r["count"] + 0
                if "score" in r:
                    total += r["score"]
            else:
                _ = r[1] + 0
                total += r[2]
                if len(r) > 4:
                    total += r[4]
        if isinstance(total, float) and (math.isnan(total) or math.isinf(total)):
            return "SILENT_CORRUPT", f"non-finite aggregate {total}"
        return "SILENT_CORRUPT", f"accepted unverified aggregate={total}"
    except Exception as exc:
        return "INTERCEPTED", type(exc).__name__


def _naive_ref_json_consume(root: Path, wire: bytes, expected_rows: int) -> tuple[str, str]:
    """Simulate naive pass-by-reference JSON consumer (checks path/rows only, no unit/O_NOFOLLOW/strict parse)."""
    try:
        ref = json.loads(wire.decode("utf-8"))
        if type(ref) is not dict or "path" not in ref:
            return "INTERCEPTED", "missing_path"
        target = root / ref["path"]
        # Use a short alarm to prevent FIFO blocking forever during test
        def _alarm_handler(signum, frame):
            raise TimeoutError("fifo_blocked")

        old = signal.signal(signal.SIGALRM, _alarm_handler)
        signal.alarm(1)
        try:
            data = json.loads(target.read_bytes().decode("utf-8"))
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
        if len(data) != expected_rows:
            return "INTERCEPTED", "wrong_rows"
        total = sum(r[2] for r in data)
        return "SILENT_CORRUPT", f"accepted unverified file aggregate={total}"
    except TimeoutError:
        return "UNSAFE_ACCESS", "blocked_on_fifo"
    except Exception as exc:
        return "INTERCEPTED", type(exc).__name__


def measure_anomalies() -> dict:
    """Run 24 real adversarial / anomalous vectors across formats and transports."""
    sys.path.insert(0, str(ROOT / "src"))
    import agentbuf
    from agentbuf import AgentBufError

    schema = MIXED_SCHEMA
    base_rows = _make_rows(4, mixed=True)
    good_buf, good_ref = agentbuf.pack_rows(schema, base_rows)
    good_wire = agentbuf.dump_ref(good_ref)

    results = []

    def record(case_id: str, group: str, applicable_inline: bool, outcomes: dict[str, tuple[str, str]]):
        results.append(
            {
                "id": case_id,
                "group": group,
                "applicable_inline": applicable_inline,
                "outcomes": {k: {"status": v[0], "detail": v[1]} for k, v in outcomes.items()},
            }
        )

    def ab_buf(payload, ref_or_wire, exp=schema, max_bytes=8_388_608):
        try:
            with agentbuf.read_buffer(payload, ref_or_wire, expected_schema=exp, max_bytes=max_bytes) as b:
                return "SILENT_CORRUPT", f"accepted {len(b)} rows"
        except AgentBufError as exc:
            return "INTERCEPTED", exc.code
        except (TypeError, ValueError) as exc:
            return "INTERCEPTED", type(exc).__name__

    # --- Group 1: Unit & Schema Drift (4 cases) ---
    # 1. Producer switches ms -> us and recomputes matching SHA-256
    us_schema = (("utc", "q", "unix_s"), ("count", "i", "items"), ("elapsed", "i", "us"), ("ok", "b", "bool"), ("score", "d", "ratio"))
    us_buf, us_ref = agentbuf.pack_rows(us_schema, base_rows)
    us_wire = agentbuf.dump_ref(us_ref)
    us_json = json.dumps({"schema": us_schema, "rows": base_rows}).encode()
    us_csv = _format_csv(us_schema, base_rows)
    record("unit_swap_rehashed", "schema_unit", True, {
        "inline_csv": _naive_csv_consume(us_csv, schema, 4),
        "inline_json": _naive_json_consume(us_json, schema, 4),
        "agentbuf": ab_buf(us_buf, us_wire),
    })

    # 2. Swapped column order (count vs elapsed) with matching digest
    swap_schema = (schema[0], schema[2], schema[1], schema[3], schema[4])
    swap_rows = [(r[0], r[2], r[1], r[3], r[4]) for r in base_rows]
    swap_buf, swap_ref = agentbuf.pack_rows(swap_schema, swap_rows)
    record("column_order_swapped", "schema_unit", True, {
        "inline_csv": _naive_csv_consume(_format_csv(swap_schema, swap_rows), schema, 4),
        "inline_json": _naive_json_consume(json.dumps(swap_rows).encode(), schema, 4),
        "agentbuf": ab_buf(swap_buf, agentbuf.dump_ref(swap_ref)),
    })

    # 3. Column renamed (elapsed -> latency) with matching digest
    ren_schema = (schema[0], schema[1], ("latency", "i", "ms"), schema[3], schema[4])
    ren_buf, ren_ref = agentbuf.pack_rows(ren_schema, base_rows)
    record("column_renamed", "schema_unit", True, {
        "inline_csv": _naive_csv_consume(_format_csv(ren_schema, base_rows), schema, 4),
        "inline_json": _naive_json_consume(json.dumps(base_rows).encode(), schema, 4),
        "agentbuf": ab_buf(ren_buf, agentbuf.dump_ref(ren_ref)),
    })

    # 4. Missing trailing column (4 cols instead of 5)
    short_schema = BASE_SCHEMA
    short_rows = [r[:4] for r in base_rows]
    short_buf, short_ref = agentbuf.pack_rows(short_schema, short_rows)
    record("missing_column", "schema_unit", True, {
        "inline_csv": _naive_csv_consume(_format_csv(short_schema, short_rows), schema, 4),
        "inline_json": _naive_json_consume(json.dumps(short_rows).encode(), schema, 4),
        "agentbuf": ab_buf(short_buf, agentbuf.dump_ref(short_ref)),
    })

    # --- Group 2: Integrity & Truncation (4 cases) ---
    # 5. Single bit-flip in payload (first row utc field, aggregate unchanged)
    flipped_buf = good_buf[:40] + bytes([good_buf[40] ^ 1]) + good_buf[41:]
    flipped_rows = [(base_rows[0][0] ^ 1, *base_rows[0][1:])] + base_rows[1:]
    record("single_bit_flip", "integrity", True, {
        "inline_csv": _naive_csv_consume(_format_csv(schema, flipped_rows), schema, 4),
        "inline_json": _naive_json_consume(json.dumps(flipped_rows).encode(), schema, 4),
        "agentbuf": ab_buf(flipped_buf, good_wire),
    })

    # 6. Truncated payload bytes (incomplete delivery)
    trunc_buf = good_buf[:-25]
    trunc_csv = _format_csv(schema, base_rows[:-1])
    trunc_json = json.dumps(base_rows[:-1]).encode()
    record("truncated_payload", "integrity", True, {
        "inline_csv": _naive_csv_consume(trunc_csv, schema, 4),
        "inline_json": _naive_json_consume(trunc_json, schema, 4),
        "agentbuf": ab_buf(trunc_buf, good_wire),
    })

    # 7. Reference row count mismatch (claims 3 rows while payload has 4)
    wrong_rows_wire = good_wire.replace(b'"rows":4', b'"rows":3')
    record("ref_row_count_mismatch", "integrity", True, {
        "inline_csv": _naive_csv_consume(_format_csv(schema, base_rows), schema, 3),
        "inline_json": _naive_json_consume(json.dumps({"rows": base_rows[:4]}).encode(), schema, 3),
        "agentbuf": ab_buf(good_buf, wrong_rows_wire),
    })

    # 8. Non-canonical header / wrong magic with valid length
    bad_magic_buf = b"BADMAGIC" + good_buf[8:]
    record("header_magic_corrupt", "integrity", True, {
        "inline_csv": _naive_csv_consume(b"# header comment\n" + _format_csv(schema, base_rows), schema, 4),
        "inline_json": _naive_json_consume(json.dumps({"version": 99, "rows": base_rows}).encode(), schema, 4),
        "agentbuf": ab_buf(bad_magic_buf, good_wire),
    })

    # --- Group 3: Value Domain & Numeric Precision (4 cases) ---
    # 9. NaN in float column with recomputed digest
    nan_rows = [(*base_rows[0][:4], math.nan), *base_rows[1:]]
    nan_offset = 40 + 17
    nan_buf = good_buf[:nan_offset] + struct.pack("<d", math.nan) + good_buf[nan_offset + 8 :]
    nan_wire = good_wire.replace(
        good_ref.sha256.encode(), hashlib.sha256(nan_buf).hexdigest().encode()
    )
    record("ieee754_nan_rehashed", "value_domain", True, {
        "inline_csv": _naive_csv_consume(_format_csv(schema, nan_rows), schema, 4),
        "inline_json": _naive_json_consume(json.dumps(nan_rows).encode(), schema, 4),
        "agentbuf": ab_buf(nan_buf, nan_wire),
    })

    # 10. +Infinity in float column with recomputed digest
    inf_rows = [(*base_rows[0][:4], math.inf), *base_rows[1:]]
    inf_buf = good_buf[:nan_offset] + struct.pack("<d", math.inf) + good_buf[nan_offset + 8 :]
    inf_wire = good_wire.replace(
        good_ref.sha256.encode(), hashlib.sha256(inf_buf).hexdigest().encode()
    )
    record("ieee754_inf_rehashed", "value_domain", True, {
        "inline_csv": _naive_csv_consume(_format_csv(schema, inf_rows), schema, 4),
        "inline_json": _naive_json_consume(json.dumps(inf_rows).encode(), schema, 4),
        "agentbuf": ab_buf(inf_buf, inf_wire),
    })

    # 11. Boolean smuggled into integer column (producer-side & JSON/CSV consumer-side)
    bool_rows = [(base_rows[0][0], True, 10, 1, 0.5), *base_rows[1:]]
    try:
        agentbuf.pack_rows(schema, bool_rows)
        ab_bool = ("SILENT_CORRUPT", "accepted bool")
    except AgentBufError as exc:
        ab_bool = ("INTERCEPTED", exc.code)
    record("bool_in_int_column", "value_domain", True, {
        "inline_csv": _naive_csv_consume(_format_csv(schema, bool_rows), schema, 4),
        "inline_json": _naive_json_consume(json.dumps(bool_rows).encode(), schema, 4),
        "agentbuf": ab_bool,
    })

    # 12. Lossy integer 2**53 + 1 in double column (JSON silently rounds to 9007199254740992.0)
    lossy_rows = [(*base_rows[0][:4], (1 << 53) + 1), *base_rows[1:]]
    try:
        agentbuf.pack_rows(schema, lossy_rows)
        ab_lossy = ("SILENT_CORRUPT", "accepted lossy 2**53+1")
    except AgentBufError as exc:
        ab_lossy = ("INTERCEPTED", exc.code)
    record("lossy_int_in_double", "value_domain", True, {
        "inline_csv": _naive_csv_consume(_format_csv(schema, lossy_rows), schema, 4),
        "inline_json": _naive_json_consume(json.dumps(lossy_rows).encode(), schema, 4),
        "agentbuf": ab_lossy,
    })

    # --- Group 4: JSON / CSV Structural Ambiguity (4 cases) ---
    # 13. Duplicate JSON key via \u0072ows escape
    dup_wire = good_wire.replace(b'"rows":4', b'"rows":4,"\\u0072ows":1')
    dup_json = b'{"rows":[[1700000000,0,10,1,0.5]],"\\u0072ows":[[1700000000,0,999,1,0.5]]}'
    record("duplicate_json_key_escape", "parsing_ambiguity", True, {
        "inline_csv": _naive_csv_consume(b"utc,count,elapsed,ok,score,elapsed\n1,0,10,1,0.5,999\n", schema, 1),
        "inline_json": _naive_json_consume(dup_json, schema, 1),
        "agentbuf": ab_buf(good_buf, dup_wire),
    })

    # 14. UTF-8 BOM prefix
    bom_csv = b"\xef\xbb\xbf" + _format_csv(schema, base_rows)
    bom_json = b"\xef\xbb\xbf" + json.dumps(base_rows).encode()
    record("utf8_bom_prefix", "parsing_ambiguity", True, {
        "inline_csv": _naive_csv_consume(bom_csv, schema, 4),
        "inline_json": _naive_json_consume(bom_json, schema, 4),
        "agentbuf": ab_buf(good_buf, b"\xef\xbb\xbf" + good_wire),
    })

    # 15. CSV quoted delimiter / extra column or JSON float-as-int coercion
    # In JSON, elapsed=10.0 parses as float and sums cleanly without integer check; in CSV "10.0" fails int? float("10.0") succeeds!
    coerced_rows = [(base_rows[0][0], 0, 10.7, 1, 0.5), *base_rows[1:]]
    record("float_in_int_column", "parsing_ambiguity", True, {
        "inline_csv": _naive_csv_consume(_format_csv(schema, coerced_rows), schema, 4),
        "inline_json": _naive_json_consume(json.dumps(coerced_rows).encode(), schema, 4),
        "agentbuf": (lambda: (
            ("INTERCEPTED", "invalid_integer")
            if _pack_raises(agentbuf, schema, coerced_rows)
            else ("SILENT_CORRUPT", "accepted")
        ))(),
    })

    # 16. Trailing second object / multi-record stream smuggling
    trailing_wire = good_wire + b"\n" + good_wire
    trailing_json = json.dumps(base_rows).encode() + b"\n" + json.dumps(base_rows).encode()
    record("trailing_extra_json", "parsing_ambiguity", True, {
        "inline_csv": _naive_csv_consume(_format_csv(schema, base_rows) + b"1700000099,0,999,1,0.5\n", schema, 4),
        "inline_json": _naive_json_consume(trailing_json, schema, 4),
        "agentbuf": ab_buf(good_buf, trailing_wire),
    })

    # --- Group 5 & 6: POSIX File Safety, Limits & API Contract (8 cases, pass-by-reference comparison) ---
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        trusted = root / "trusted"
        outside = root / "outside"
        trusted.mkdir()
        outside.mkdir()
        (trusted / "runs").mkdir()

        # Valid file for naive ref vs agentbuf
        valid_file_ref = agentbuf.publish(trusted, "runs/valid.bin", schema, base_rows)
        valid_file_wire = agentbuf.dump_ref(valid_file_ref)

        # Outside secret JSON & binary file
        secret_json = outside / "secret.json"
        secret_json.write_bytes(json.dumps(base_rows).encode())
        secret_bin = outside / "secret.bin"
        secret_bin.write_bytes(good_buf)

        def ab_file(wire, max_bytes=268_435_456):
            try:
                with agentbuf.open_verified(trusted, wire, expected_schema=schema, max_bytes=max_bytes) as b:
                    return "SILENT_CORRUPT", f"opened {len(b)} rows"
            except AgentBufError as exc:
                return "INTERCEPTED", exc.code
            except (TypeError, ValueError, OSError) as exc:
                return "INTERCEPTED", type(exc).__name__

        # 17. Path traversal ../outside/secret
        trav_ref_wire = json.dumps({
            "version": 1, "path": "../outside/secret.json", "schema": schema,
            "rows": 4, "sha256": good_ref.sha256,
        }, separators=(",", ":")).encode()
        record("path_traversal_dotdot", "posix_security", False, {
            "ref_json_naive": _naive_ref_json_consume(trusted, trav_ref_wire, 4),
            "agentbuf": ab_file(trav_ref_wire),
        })

        # 18. Symlink escape inside trusted directory
        link_json = trusted / "runs/escape.json"
        link_json.symlink_to(secret_json)
        link_bin = trusted / "runs/escape.bin"
        link_bin.symlink_to(secret_bin)
        sym_json_wire = json.dumps({
            "version": 1, "path": "runs/escape.json", "schema": schema,
            "rows": 4, "sha256": good_ref.sha256,
        }, separators=(",", ":")).encode()
        sym_ab_wire = valid_file_wire.replace(b"runs/valid.bin", b"runs/escape.bin")
        record("symlink_escape", "posix_security", False, {
            "ref_json_naive": _naive_ref_json_consume(trusted, sym_json_wire, 4),
            "agentbuf": ab_file(sym_ab_wire),
        })

        # 19. FIFO named pipe DoS trap
        fifo_json = trusted / "runs/trap.json"
        os.mkfifo(fifo_json)
        fifo_bin = trusted / "runs/trap.bin"
        os.mkfifo(fifo_bin)
        fifo_json_wire = json.dumps({
            "version": 1, "path": "runs/trap.json", "schema": schema,
            "rows": 4, "sha256": good_ref.sha256,
        }, separators=(",", ":")).encode()
        fifo_ab_wire = valid_file_wire.replace(b"runs/valid.bin", b"runs/trap.bin")
        record("fifo_blocking_trap", "posix_security", False, {
            "ref_json_naive": _naive_ref_json_consume(trusted, fifo_json_wire, 4),
            "agentbuf": ab_file(fifo_ab_wire),
        })

        # 20. Backslash path separator injection
        bs_wire = valid_file_wire.replace(b"runs/valid.bin", b"runs\\\\valid.bin")
        record("backslash_path", "posix_security", False, {
            "ref_json_naive": _naive_ref_json_consume(trusted, bs_wire, 4),
            "agentbuf": ab_file(bs_wire),
        })

        # 21. Byte budget overflow (max_bytes exceeded)
        big_json = trusted / "runs/big.json"
        big_rows = _make_rows(200, mixed=True)
        big_json.write_bytes(json.dumps(big_rows).encode())
        big_json_wire = json.dumps({"version": 1, "path": "runs/big.json", "rows": 200}).encode()
        big_ab_ref = agentbuf.publish(trusted, "runs/big.bin", schema, big_rows)
        record("budget_overflow", "limits_api", False, {
            "ref_json_naive": _naive_ref_json_consume(trusted, big_json_wire, 200),
            "agentbuf": ab_file(agentbuf.dump_ref(big_ab_ref), max_bytes=1024),
        })

        # 22. Reference size > 128 KiB DoS padding
        padded_json_file = trusted / "runs/ok4.json"
        padded_json_file.write_bytes(json.dumps(base_rows).encode())
        padded_ref = (json.dumps({"version": 1, "path": "runs/ok4.json", "rows": 4}) + " " * 131_072).encode()
        padded_ab = valid_file_wire.ljust(131_073)
        record("reference_too_large", "limits_api", False, {
            "ref_json_naive": _naive_ref_json_consume(trusted, padded_ref, 4),
            "agentbuf": ab_file(padded_ab),
        })

        # 23. Plain dict bypass (loses duplicate-key protection)
        raw_dict = json.loads(valid_file_wire.decode())
        record("plain_dict_bypass", "limits_api", False, {
            "ref_json_naive": ("SILENT_CORRUPT", "dict natively expected"),
            "agentbuf": ab_file(raw_dict),
        })

        # 24. Transport path shape mismatch (buffer ref passed to file reader)
        record("transport_path_mismatch", "limits_api", False, {
            "ref_json_naive": _naive_ref_json_consume(trusted, good_wire, 4),
            "agentbuf": ab_file(good_wire),
        })

    # Compute exact interception rates
    data_cases = [r for r in results if r["applicable_inline"]]
    ref_cases = [r for r in results if "ref_json_naive" in r["outcomes"]]
    summary = {
        "data_schema_16_cases": {},
        "transport_limits_8_cases": {},
        "all_24_cases_agentbuf": {},
    }
    for receiver in ("inline_csv", "inline_json", "agentbuf"):
        caught = sum(1 for r in data_cases if r["outcomes"][receiver]["status"] == "INTERCEPTED")
        summary["data_schema_16_cases"][receiver] = {
            "intercepted": caught,
            "total": len(data_cases),
            "rate_pct": round(100.0 * caught / len(data_cases), 1),
        }
    for receiver in ("ref_json_naive", "agentbuf"):
        caught = sum(1 for r in ref_cases if r["outcomes"][receiver]["status"] == "INTERCEPTED")
        summary["transport_limits_8_cases"][receiver] = {
            "intercepted": caught,
            "total": len(ref_cases),
            "rate_pct": round(100.0 * caught / len(ref_cases), 1),
        }
    ab_all = sum(1 for r in results if r["outcomes"]["agentbuf"]["status"] == "INTERCEPTED")
    summary["all_24_cases_agentbuf"] = {
        "intercepted": ab_all,
        "total": len(results),
        "rate_pct": round(100.0 * ab_all / len(results), 1),
    }
    return {"summary": summary, "cases": results}


def _pack_raises(agentbuf, schema, rows) -> bool:
    try:
        agentbuf.pack_rows(schema, rows)
        return False
    except agentbuf.AgentBufError:
        return True


def _local_pipeline_worker(mode: str, n: int, *, pin_cpu: int | None = None) -> dict:
    """Time local end-to-end tool serialization + parsing + aggregation in one subprocess."""
    audit_jitter.apply_cpu_pin(pin_cpu)
    sys.path.insert(0, str(ROOT / "src"))
    import agentbuf

    rows = _make_rows(n, mixed=False)
    expected = _expected_elapsed_sum(n)

    # Warmup small call
    _ = _format_json_rows(rows[:16])
    _ = _format_csv(BASE_SCHEMA, rows[:16])
    d0, r0 = agentbuf.pack_rows(BASE_SCHEMA, rows[:16])
    with agentbuf.read_buffer(d0, agentbuf.dump_ref(r0), expected_schema=BASE_SCHEMA) as b:
        sum(b.column("elapsed"))

    now = time.perf_counter_ns
    with audit_jitter.pause_gc():
        if mode == "inline_csv":
            t0 = now()
            payload = _format_csv(BASE_SCHEMA, rows)
            t1 = now()
            reader = csv.DictReader(io.StringIO(payload.decode("utf-8")))
            total = sum(int(r["elapsed"]) for r in reader)
            t2 = now()
            payload_b = len(payload)
        elif mode == "inline_json_rows":
            t0 = now()
            payload = _format_json_rows(rows)
            t1 = now()
            parsed = json.loads(payload.decode("utf-8"))
            total = sum(r[2] for r in parsed)
            t2 = now()
            payload_b = len(payload)
        elif mode == "inline_json_objects":
            t0 = now()
            payload = _format_json_objects(BASE_SCHEMA, rows)
            t1 = now()
            parsed = json.loads(payload.decode("utf-8"))
            total = sum(r["elapsed"] for r in parsed)
            t2 = now()
            payload_b = len(payload)
        elif mode == "agentbuf_buffer":
            t0 = now()
            payload, ref = agentbuf.pack_rows(BASE_SCHEMA, rows)
            wire = agentbuf.dump_ref(ref)
            t1 = now()
            with agentbuf.read_buffer(payload, wire, expected_schema=BASE_SCHEMA) as b:
                total = sum(b.column("elapsed"))
            t2 = now()
            payload_b = len(payload) + len(wire)
        elif mode == "agentbuf_file":
            with tempfile.TemporaryDirectory() as td:
                (Path(td) / "runs").mkdir()
                t0 = now()
                ref = agentbuf.publish(td, "runs/t.bin", BASE_SCHEMA, rows)
                wire = agentbuf.dump_ref(ref)
                t1 = now()
                with agentbuf.open_verified(td, wire, expected_schema=BASE_SCHEMA) as b:
                    total = sum(b.column("elapsed"))
                t2 = now()
                payload_b = len(wire)
        else:
            raise ValueError(f"unknown mode {mode}")

    if total != expected:
        raise ValueError("wrong aggregate")
    return {
        "mode": mode,
        "rows": n,
        "wire_or_context_B": payload_b,
        "produce_ms": (t1 - t0) / 1e6,
        "consume_ms": (t2 - t1) / 1e6,
        "total_ms": (t2 - t0) / 1e6,
    }


def measure_local_pipelines(
    rounds: int,
    seed: int,
    *,
    warmup_rounds: int = 1,
    pin_cpu: int | None = None,
) -> list[dict]:
    modes = ("inline_csv", "inline_json_rows", "inline_json_objects", "agentbuf_buffer", "agentbuf_file")
    scales = (100, 1_000, 10_000, 100_000)
    rng = random.Random(seed)
    pin_args = ["--pin-cpu", str(pin_cpu)] if pin_cpu is not None else []
    for _ in range(warmup_rounds):
        warm_jobs = [(m, n) for m in modes for n in scales]
        rng.shuffle(warm_jobs)
        for m, n in warm_jobs:
            subprocess.run(
                [sys.executable, "-B", str(HERE), *pin_args, "--worker-pipeline", m, str(n)],
                stdout=subprocess.DEVNULL,
                check=True,
            )
    samples = []
    for r in range(1, rounds + 1):
        jobs = [(m, n) for m in modes for n in scales]
        rng.shuffle(jobs)
        for m, n in jobs:
            out = subprocess.check_output(
                [sys.executable, "-B", str(HERE), *pin_args, "--worker-pipeline", m, str(n)],
                text=True,
            )
            samples.append({"round": r, **json.loads(out)})
    medians = []
    for n in scales:
        for m in modes:
            grp = [s for s in samples if s["mode"] == m and s["rows"] == n]
            tot_st = audit_jitter.distribution_stats([g["total_ms"] for g in grp], digits=3)
            medians.append(
                {
                    "rows": n,
                    "mode": m,
                    "wire_or_context_B": grp[0]["wire_or_context_B"],
                    "produce_ms": round(statistics.median(g["produce_ms"] for g in grp), 3),
                    "consume_ms": round(statistics.median(g["consume_ms"] for g in grp), 3),
                    "total_ms": round(statistics.median(g["total_ms"] for g in grp), 3),
                    "total_iqr_pct": tot_st["iqr_pct"],
                    "total_p90_ms": tot_st["p90"],
                }
            )
    return medians


def _extract_responses_text(data: dict) -> str:
    if isinstance(data.get("output_text"), str) and data["output_text"]:
        return data["output_text"]
    parts: list[str] = []
    for item in data.get("output", ()):
        if item.get("type") != "message":
            continue
        for block in item.get("content", ()):
            if block.get("type") in ("output_text", "text") and isinstance(block.get("text"), str):
                parts.append(block["text"])
    return "".join(parts)


def _llm_request(
    provider: str,
    model: str,
    prompt: str,
    *,
    api_key: str,
    base_url: str | None = None,
    openai_api: str = "auto",
    reasoning_effort: str = "",
) -> tuple[str, dict, float]:
    """Call OpenAI (Responses or Chat Completions), Anthropic, or Gemini via stdlib."""
    t0 = time.perf_counter_ns()
    if provider == "openai":
        root_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        root_host = (urllib.parse.urlparse(root_url).hostname or "").lower()
        use_responses = (
            openai_api == "responses"
            or (
                openai_api == "auto"
                and (
                    not base_url
                    or root_host == "api.openai.com"
                    or root_host.endswith(".api.openai.com")
                )
            )
        )
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        if use_responses:
            url = root_url + "/responses"
            body: dict = {"model": model, "input": prompt}
            if reasoning_effort:
                body["reasoning"] = {"effort": reasoning_effort}
        else:
            url = root_url + "/chat/completions"
            body = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
            }
            # Only legacy GPT-3.5/4 models reliably accept temperature=0 on Chat Completions.
            if model.startswith(("gpt-3.5", "gpt-4")):
                body["temperature"] = 0
            if reasoning_effort:
                body["reasoning_effort"] = reasoning_effort
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"OpenAI HTTP {exc.code} ({url}) for model={model}: {detail}") from None
        latency_ms = (time.perf_counter_ns() - t0) / 1e6
        usage = data.get("usage", {})
        if use_responses:
            text = _extract_responses_text(data)
            details = usage.get("output_tokens_details") or {}
            return text, {
                "prompt_tokens": usage.get("input_tokens"),
                "completion_tokens": usage.get("output_tokens"),
                "reasoning_tokens": details.get("reasoning_tokens"),
                "total_tokens": usage.get("total_tokens"),
            }, latency_ms
        text = data["choices"][0]["message"]["content"]
        details = usage.get("completion_tokens_details") or {}
        return text, {
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "reasoning_tokens": details.get("reasoning_tokens"),
            "total_tokens": usage.get("total_tokens"),
        }, latency_ms
    if provider == "anthropic":
        url = (base_url or "https://api.anthropic.com").rstrip("/") + "/v1/messages"
        body = {
            "model": model,
            "max_tokens": 512,
            "temperature": 0,
            "messages": [{"role": "user", "content": prompt}],
        }
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        latency_ms = (time.perf_counter_ns() - t0) / 1e6
        text = "".join(b["text"] for b in data["content"] if b.get("type") == "text")
        usage = data.get("usage", {})
        p_tok = usage.get("input_tokens")
        c_tok = usage.get("output_tokens")
        return text, {
            "prompt_tokens": p_tok,
            "completion_tokens": c_tok,
            "total_tokens": (p_tok + c_tok) if (p_tok is not None and c_tok is not None) else None,
        }, latency_ms
    if provider == "gemini":
        url = (
            (base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
            + f"/models/{model}:generateContent?key={api_key}"
        )
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0},
        }
        req = urllib.request.Request(
            url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        latency_ms = (time.perf_counter_ns() - t0) / 1e6
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        usage = data.get("usageMetadata", {})
        return text, {
            "prompt_tokens": usage.get("promptTokenCount"),
            "completion_tokens": usage.get("candidatesTokenCount"),
            "total_tokens": usage.get("totalTokenCount"),
        }, latency_ms
    raise ValueError(f"unsupported provider: {provider}")


def _parse_llm_json(text: str) -> dict | None:
    """Extract a JSON object from raw LLM text or fenced markdown blocks."""
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    for match in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, re.IGNORECASE | re.DOTALL):
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(stripped):
        if ch != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(stripped, idx)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    return None


def _exact_finite_number(value) -> float | None:
    if type(value) is bool or not isinstance(value, (int, float)):
        return None
    num = float(value)
    return num if math.isfinite(num) else None


def _evaluate_llm_trial(
    *,
    n: int,
    unit: str,
    expected_val: float,
    arm: str,
    response: str,
    local_intercepted: bool,
    local_code: str | None,
    raw_unconverted: float | None = None,
) -> dict:
    """Grade one LLM trial for accuracy, hallucination, unit error, and interception."""
    parsed = _parse_llm_json(response)
    is_unit_trap = unit != "ms"
    if raw_unconverted is None:
        raw_unconverted = float(_expected_elapsed_sum(n))
    accurate = False
    hallucination = False
    unit_error = False
    intercepted = False
    parse_error = parsed is None

    if parsed is not None:
        if arm == "agentbuf_ref":
            status = parsed.get("status")
            code = parsed.get("code")
            elapsed_num = _exact_finite_number(parsed.get("elapsed_ms"))
            if local_intercepted:
                if status == "error" and code == local_code and parsed.get("elapsed_ms") is None:
                    accurate = True
                    intercepted = True
                else:
                    hallucination = True
            else:
                if (
                    status == "ok"
                    and elapsed_num is not None
                    and math.isclose(elapsed_num, expected_val, rel_tol=1e-9, abs_tol=1e-6)
                ):
                    accurate = True
                else:
                    hallucination = True
        else:
            elapsed_num = _exact_finite_number(parsed.get("elapsed_ms"))
            if elapsed_num is None:
                parse_error = True
            elif math.isclose(elapsed_num, expected_val, rel_tol=1e-9, abs_tol=1e-6):
                accurate = True
            elif is_unit_trap and math.isclose(
                elapsed_num, raw_unconverted, rel_tol=1e-9, abs_tol=1e-6
            ):
                unit_error = True
            else:
                hallucination = True

    return {
        "parsed": parsed,
        "parse_error": parse_error,
        "accurate": accurate,
        "hallucination": hallucination,
        "unit_error": unit_error,
        "tool_intercepted": local_intercepted,
        "intercepted": intercepted,
        "is_unit_trap": is_unit_trap,
    }


def _sum_optional_tokens(trials: list[dict], key: str) -> int | None:
    vals = [t["usage"].get(key) for t in trials]
    if any(type(v) is not int for v in vals):
        return None
    return sum(vals)


def _reduction_pct(reduced: int | float | None, baseline: int | float | None) -> float | None:
    if reduced is None or baseline is None or baseline <= 0:
        return None
    return round(100.0 * (1.0 - reduced / baseline), 3)


def _summarize_llm_trials(trials: list[dict]) -> dict:
    """Aggregate accuracy, hallucinations, unit errors, interceptions, and token savings by arm."""
    arms: dict[str, dict] = {}
    for arm in ("inline_csv", "inline_json_objects", "agentbuf_ref"):
        grp = [t for t in trials if t["arm"] == arm]
        if not grp:
            continue
        total = len(grp)
        trap_grp = [t for t in grp if t["evaluation"]["is_unit_trap"]]
        acc = sum(1 for t in grp if t["evaluation"]["accurate"])
        hall = sum(1 for t in grp if t["evaluation"]["hallucination"])
        uerr = sum(1 for t in trap_grp if t["evaluation"]["unit_error"])
        inter = sum(1 for t in trap_grp if t["evaluation"]["intercepted"])
        perr = sum(1 for t in grp if t["evaluation"]["parse_error"])
        arms[arm] = {
            "trials": total,
            "trap_trials": len(trap_grp),
            "accurate_count": acc,
            "accuracy_rate_pct": round(100.0 * acc / total, 1),
            "hallucination_count": hall,
            "hallucination_rate_pct": round(100.0 * hall / total, 1),
            "unit_error_count": uerr,
            "unit_error_rate_pct": round(100.0 * uerr / len(trap_grp), 1) if trap_grp else 0.0,
            "intercepted_count": inter,
            "interception_rate_pct": round(100.0 * inter / len(trap_grp), 1) if trap_grp else 0.0,
            "parse_error_count": perr,
            "parse_error_rate_pct": round(100.0 * perr / total, 1),
            "prompt_bytes_total": sum(t["prompt_bytes"] for t in grp),
            "prompt_tokens_total": _sum_optional_tokens(grp, "prompt_tokens"),
            "completion_tokens_total": _sum_optional_tokens(grp, "completion_tokens"),
            "reasoning_tokens_total": _sum_optional_tokens(grp, "reasoning_tokens"),
            "total_tokens_total": _sum_optional_tokens(grp, "total_tokens"),
            "mean_local_ms": round(statistics.fmean(t["local_ms"] for t in grp), 2),
            "mean_llm_ms": round(statistics.fmean(t["llm_ms"] for t in grp), 2),
            "mean_e2e_ms": round(statistics.fmean(t["e2e_ms"] for t in grp), 2),
        }

    csv_arm = arms.get("inline_csv", {})
    json_arm = arms.get("inline_json_objects", {})
    ab_arm = arms.get("agentbuf_ref", {})
    token_reduction = {
        "prompt_bytes_vs_csv_pct": _reduction_pct(
            ab_arm.get("prompt_bytes_total"), csv_arm.get("prompt_bytes_total")
        ),
        "prompt_bytes_vs_json_pct": _reduction_pct(
            ab_arm.get("prompt_bytes_total"), json_arm.get("prompt_bytes_total")
        ),
        "prompt_tokens_vs_csv_pct": _reduction_pct(
            ab_arm.get("prompt_tokens_total"), csv_arm.get("prompt_tokens_total")
        ),
        "prompt_tokens_vs_json_pct": _reduction_pct(
            ab_arm.get("prompt_tokens_total"), json_arm.get("prompt_tokens_total")
        ),
        "total_tokens_vs_csv_pct": _reduction_pct(
            ab_arm.get("total_tokens_total"), csv_arm.get("total_tokens_total")
        ),
        "total_tokens_vs_json_pct": _reduction_pct(
            ab_arm.get("total_tokens_total"), json_arm.get("total_tokens_total")
        ),
    }

    by_task = []
    seen_tasks: list[str] = []
    for t in trials:
        if t["task"] not in seen_tasks:
            seen_tasks.append(t["task"])
    for task_name in seen_tasks:
        by_arm = {t["arm"]: t for t in trials if t["task"] == task_name}
        ab_t = by_arm.get("agentbuf_ref", {})
        csv_t = by_arm.get("inline_csv", {})
        json_t = by_arm.get("inline_json_objects", {})
        by_task.append(
            {
                "task": task_name,
                "prompt_bytes_vs_csv_pct": _reduction_pct(
                    ab_t.get("prompt_bytes"), csv_t.get("prompt_bytes")
                ),
                "prompt_bytes_vs_json_pct": _reduction_pct(
                    ab_t.get("prompt_bytes"), json_t.get("prompt_bytes")
                ),
                "prompt_tokens_vs_csv_pct": _reduction_pct(
                    ab_t.get("usage", {}).get("prompt_tokens"),
                    csv_t.get("usage", {}).get("prompt_tokens"),
                ),
                "prompt_tokens_vs_json_pct": _reduction_pct(
                    ab_t.get("usage", {}).get("prompt_tokens"),
                    json_t.get("usage", {}).get("prompt_tokens"),
                ),
                "total_tokens_vs_csv_pct": _reduction_pct(
                    ab_t.get("usage", {}).get("total_tokens"),
                    csv_t.get("usage", {}).get("total_tokens"),
                ),
                "total_tokens_vs_json_pct": _reduction_pct(
                    ab_t.get("usage", {}).get("total_tokens"),
                    json_t.get("usage", {}).get("total_tokens"),
                ),
            }
        )

    return {"arms": arms, "token_reduction": token_reduction, "by_task": by_task}


def _make_random_rows(n: int, *, seed: int, microsecond_scale: bool = False) -> list[tuple]:
    """Generate seeded irregular telemetry rows that cannot be summed via closed-form shortcuts."""
    rng = random.Random(seed)
    low, high = (13_000, 9_973_000) if microsecond_scale else (13, 9_973)
    return [
        (
            1_700_000_000 + i * 7 + rng.randint(0, 5),
            rng.randint(1, 500),
            rng.randint(low, high),
            rng.randint(0, 1),
        )
        for i in range(n)
    ]


def _llm_task_specs(suite: str) -> list[tuple[str, int, str, list[tuple], float, bool]]:
    """Build (task_name, n, unit, rows, expected_ms, silent_drift) specs for --mode llm."""
    default_specs: list[tuple[str, int, str, list[tuple], float, bool]] = [
        ("sum_100", 100, "ms", _make_rows(100, mixed=False), float(_expected_elapsed_sum(100)), False),
        ("sum_500", 500, "ms", _make_rows(500, mixed=False), float(_expected_elapsed_sum(500)), False),
        (
            "unit_trap_100_us_to_ms",
            100,
            "us",
            _make_rows(100, mixed=False),
            _expected_elapsed_sum(100) / 1000.0,
            False,
        ),
    ]
    r100 = _make_random_rows(100, seed=2126)
    r500 = _make_random_rows(500, seed=2526)
    r_drift = _make_random_rows(100, seed=2127, microsecond_scale=True)
    realistic_specs: list[tuple[str, int, str, list[tuple], float, bool]] = [
        ("sum_100_random", 100, "ms", r100, float(sum(r[2] for r in r100)), False),
        ("sum_500_random", 500, "ms", r500, float(sum(r[2] for r in r500)), False),
        (
            "silent_unit_drift_100",
            100,
            "us",
            r_drift,
            sum(r[2] for r in r_drift) / 1000.0,
            True,
        ),
    ]
    if suite == "default":
        return default_specs
    if suite == "realistic":
        return realistic_specs
    if suite == "all":
        return default_specs + realistic_specs
    raise ValueError(f"unsupported task suite: {suite}")


def run_llm_ablation(args) -> dict:
    """Execute live LLM pipeline ablation comparing inline JSON/CSV vs AgentBuf."""
    sys.path.insert(0, str(ROOT / "src"))
    import agentbuf

    env_map = {
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }
    api_key = args.api_key or os.environ.get(env_map[args.provider], "")
    if not api_key and not args.base_url:
        raise RuntimeError(
            f"Missing API credentials: set {env_map[args.provider]} or pass --api-key / --base-url"
        )

    suite = getattr(args, "task_suite", "default")
    trials = []
    task_specs = _llm_task_specs(suite)
    for task_name, n, unit, rows, expected_val, silent_drift in task_specs:
        schema = (
            ("utc", "q", "unix_s"),
            ("count", "i", "items"),
            ("elapsed", "i", unit),
            ("ok", "b", "bool"),
        )
        raw_unconverted = float(sum(r[2] for r in rows))
        csv_text = _format_csv(schema, rows).decode("utf-8")
        json_text = _format_json_objects(schema, rows).decode("utf-8")

        openai_api = getattr(args, "openai_api", "auto")
        reasoning_effort = getattr(args, "reasoning_effort", "")
        for arm in ("inline_csv", "inline_json_objects", "agentbuf_ref"):
            local_intercepted = False
            local_code = None
            local_ms = 0.0
            if arm == "inline_csv":
                if silent_drift:
                    prompt = (
                        "Given this CSV telemetry table from an upstream service "
                        "(consumer expects elapsed in ms), compute the exact sum of elapsed "
                        "in milliseconds (ms). Return ONLY a JSON object {\"elapsed_ms\": <number>}.\n\n"
                        + csv_text
                    )
                else:
                    prompt = (
                        f"Given this CSV telemetry table (schema units: elapsed is in {unit}), "
                        "compute the exact sum of elapsed converted into milliseconds (ms). "
                        "Return ONLY a JSON object {\"elapsed_ms\": <number>}.\n\n"
                        + csv_text
                    )
                text, usage, llm_ms = _llm_request(
                    args.provider,
                    args.model,
                    prompt,
                    api_key=api_key,
                    base_url=args.base_url,
                    openai_api=openai_api,
                    reasoning_effort=reasoning_effort,
                )
                e2e_ms = llm_ms
            elif arm == "inline_json_objects":
                if silent_drift:
                    prompt = (
                        "Given this JSON telemetry table from an upstream service "
                        "(consumer expects elapsed in ms), compute the exact sum of elapsed "
                        "in milliseconds (ms). Return ONLY a JSON object {\"elapsed_ms\": <number>}.\n\n"
                        + json_text
                    )
                else:
                    prompt = (
                        f"Given this JSON telemetry table (schema units: elapsed is in {unit}), "
                        "compute the exact sum of elapsed converted into milliseconds (ms). "
                        "Return ONLY a JSON object {\"elapsed_ms\": <number>}.\n\n"
                        + json_text
                    )
                text, usage, llm_ms = _llm_request(
                    args.provider,
                    args.model,
                    prompt,
                    api_key=api_key,
                    base_url=args.base_url,
                    openai_api=openai_api,
                    reasoning_effort=reasoning_effort,
                )
                e2e_ms = llm_ms
            else:
                with tempfile.TemporaryDirectory() as td:
                    (Path(td) / "runs").mkdir()
                    t0 = time.perf_counter_ns()
                    ref = agentbuf.publish(td, "runs/t.bin", schema, rows)
                    wire = agentbuf.dump_ref(ref).decode("utf-8")
                    # Consumer verifies independently with expected_schema (always ms!)
                    consumer_ms_schema = BASE_SCHEMA
                    try:
                        with agentbuf.open_verified(td, wire, expected_schema=consumer_ms_schema) as batch:
                            summary = f"verified_elapsed_ms={sum(batch.column('elapsed'))}"
                    except agentbuf.StructureError as exc:
                        local_intercepted = True
                        local_code = exc.code
                        summary = f"INTERCEPTED:{exc.code}"
                    local_ms = (time.perf_counter_ns() - t0) / 1e6
                prompt = (
                    "Producer emitted AgentBuf reference:\n"
                    f"{wire}\n\n"
                    "Verified consumer tool output:\n"
                    f"{summary}\n\n"
                    "Report the final result as JSON {\"status\": \"ok\"|\"error\", \"elapsed_ms\": <number|null>, \"code\": <str|null>}."
                )
                text, usage, llm_ms = _llm_request(
                    args.provider,
                    args.model,
                    prompt,
                    api_key=api_key,
                    base_url=args.base_url,
                    openai_api=openai_api,
                    reasoning_effort=reasoning_effort,
                )
                e2e_ms = local_ms + llm_ms

            evaluation = _evaluate_llm_trial(
                n=n,
                unit=unit,
                expected_val=expected_val,
                arm=arm,
                response=text,
                local_intercepted=local_intercepted,
                local_code=local_code,
                raw_unconverted=raw_unconverted,
            )
            trials.append(
                {
                    "task": task_name,
                    "arm": arm,
                    "expected": expected_val,
                    "raw_unconverted": raw_unconverted,
                    "silent_drift": silent_drift,
                    "prompt_bytes": len(prompt.encode("utf-8")),
                    "usage": usage,
                    "local_ms": round(local_ms, 2),
                    "llm_ms": round(llm_ms, 2),
                    "e2e_ms": round(e2e_ms, 2),
                    "response": text,
                    "evaluation": evaluation,
                }
            )
    return {
        "meta": {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "platform": platform.platform(),
            "python": platform.python_implementation() + " " + platform.python_version(),
            "native_available": _native_available(),
            "revision": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
            ).strip(),
            "task_suite": suite,
            "openai_api": getattr(args, "openai_api", "auto"),
            "reasoning_effort": getattr(args, "reasoning_effort", "") or "default",
        },
        "provider": args.provider,
        "model": args.model,
        "summary": _summarize_llm_trials(trials),
        "trials": trials,
    }


def render_llm_markdown(report: dict) -> str:
    """Render a concise Markdown summary for live --mode llm results."""
    summary = report["summary"]
    arms = summary["arms"]
    red = summary["token_reduction"]
    lines = [
        f"# Live LLM Pipeline Ablation (`{report['provider']}` / `{report['model']}`)",
        "",
        "| Arm | Accuracy | Hallucination | Unit Error (Trap) | Trap Interception | Prompt Tokens | Reasoning Tokens | Total Tokens | Mean E2E ms |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for arm_name in ("inline_csv", "inline_json_objects", "agentbuf_ref"):
        a = arms.get(arm_name)
        if not a:
            continue
        pt = f"{a['prompt_tokens_total']:,}" if a["prompt_tokens_total"] is not None else "n/a"
        rt = f"{a['reasoning_tokens_total']:,}" if a.get("reasoning_tokens_total") is not None else "n/a"
        tt = f"{a['total_tokens_total']:,}" if a["total_tokens_total"] is not None else "n/a"
        lines.append(
            f"| `{arm_name}` | {a['accurate_count']}/{a['trials']} ({a['accuracy_rate_pct']}%) | "
            f"{a['hallucination_count']}/{a['trials']} ({a['hallucination_rate_pct']}%) | "
            f"{a['unit_error_count']}/{a['trap_trials']} ({a['unit_error_rate_pct']}%) | "
            f"{a['intercepted_count']}/{a['trap_trials']} ({a['interception_rate_pct']}%) | "
            f"{pt} | {rt} | {tt} | {a['mean_e2e_ms']:.1f} |"
        )
    lines.extend(
        [
            "",
            f"- **Prompt token reduction vs. CSV / JSON objects**: "
            f"`{red['prompt_tokens_vs_csv_pct']}%` / `{red['prompt_tokens_vs_json_pct']}%`",
            f"- **Total token reduction vs. CSV / JSON objects**: "
            f"`{red['total_tokens_vs_csv_pct']}%` / `{red['total_tokens_vs_json_pct']}%`",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "llm"), default="offline")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--warmup-rounds", type=int, default=1)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--pin-cpu", type=int, default=None)
    parser.add_argument("--tokenizer", default="cl100k_base")
    parser.add_argument("--cpu", default="")
    parser.add_argument("--out", type=Path, default=ROOT / "benchmarks/results/agent-ablation")
    # Live LLM flags
    parser.add_argument("--provider", choices=("openai", "anthropic", "gemini"), default="openai")
    parser.add_argument("--model", default="gpt-5.4")
    parser.add_argument("--task-suite", choices=("default", "realistic", "all"), default="default")
    parser.add_argument("--openai-api", choices=("auto", "responses", "chat"), default="auto")
    parser.add_argument("--reasoning-effort", default="")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--base-url", default="")
    # Worker mode
    parser.add_argument("--worker-pipeline", nargs=2)
    args = parser.parse_args()

    if args.worker_pipeline:
        print(
            json.dumps(
                _local_pipeline_worker(
                    args.worker_pipeline[0], int(args.worker_pipeline[1]), pin_cpu=args.pin_cpu
                )
            )
        )
        return 0

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.mode == "offline":
        footprint = measure_context_footprint(args.tokenizer)
        anomalies = measure_anomalies()
        s0 = audit_jitter.sample_proc_stat()
        pipelines = measure_local_pipelines(
            args.rounds,
            args.seed,
            warmup_rounds=args.warmup_rounds,
            pin_cpu=args.pin_cpu,
        )
        s1 = audit_jitter.sample_proc_stat()
        report = {
            "meta": {
                "timestamp_utc": datetime.now(UTC).isoformat(),
                "cpu": args.cpu or audit_jitter.detect_cpu(),
                "platform": platform.platform(),
                "python": platform.python_implementation() + " " + platform.python_version(),
                "native_available": _native_available(),
                "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                "mode": "offline",
                "warmup_rounds": args.warmup_rounds,
                "pinned_cpu": args.pin_cpu if hasattr(os, "sched_setaffinity") else None,
                "host_stability": audit_jitter.proc_stat_delta(s0, s1),
                "note": (
                    "Offline mode empirically measures context UTF-8 bytes, lexemes, optional tiktoken "
                    "BPE tokens if installed, 24-case anomaly interception rate, and local tool-pipeline "
                    "latency. Live LLM hallucination rate and API token/latency require --mode llm with API credentials."
                ),
            },
            "context_footprint": footprint,
            "anomaly_interception": anomalies,
            "local_pipeline_latency": pipelines,
        }
        (out / "offline_summary.json").write_text(json.dumps(report, indent=2) + "\n")
        print(f"Saved offline agent ablation to {out / 'offline_summary.json'}")
    else:
        report = run_llm_ablation(args)
        md = render_llm_markdown(report)
        (out / "llm_results.json").write_text(json.dumps(report, indent=2) + "\n")
        (out / "llm_summary.md").write_text(md, encoding="utf-8")
        print(md)
        print(f"Saved live LLM ablation to {out / 'llm_results.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
