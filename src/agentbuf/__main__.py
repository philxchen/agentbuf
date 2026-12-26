"""Command-line inspection and fail-closed verification for AgentBuf files."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

from .codec import HEADER_SIZE, MAGIC, Layout
from .errors import AgentBufError, IntegrityError, PathError, StructureError
from .reference import parse_ref
from .storage import open_verified

_CHUNK_BYTES = 1 << 20


def _read_text_arg(value: str) -> str:
    """Return raw JSON if `value` looks like JSON, otherwise read UTF-8 from a file path."""
    stripped = value.lstrip()
    if stripped.startswith(("{", "[")):
        return value
    return Path(value).read_text(encoding="utf-8")


def _inspect_file(path_str: str, ref_arg: str | None = None) -> dict[str, Any]:
    """Inspect a local AGBUF001 binary file safely without loading rows into memory."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path_str, flags)
    except OSError as exc:
        raise PathError("invalid_path_component") from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PathError("not_regular_file")
        file_bytes = st.st_size
        if file_bytes < HEADER_SIZE:
            raise StructureError("size_mismatch")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            header = fh.read(HEADER_SIZE)
            if len(header) != HEADER_SIZE or header[:8] != MAGIC:
                raise IntegrityError("header_mismatch")
            digest = hashlib.sha256(header)
            while chunk := fh.read(_CHUNK_BYTES):
                digest.update(chunk)
    finally:
        os.close(fd)

    schema_sha256 = header[8:].hex()
    file_sha256 = digest.hexdigest()
    result: dict[str, Any] = {
        "magic": MAGIC.decode("ascii"),
        "file_bytes": file_bytes,
        "payload_bytes": file_bytes - HEADER_SIZE,
        "schema_sha256": schema_sha256,
        "sha256": file_sha256,
    }

    if ref_arg is not None:
        ref = parse_ref(_read_text_arg(ref_arg))
        layout = Layout.build(ref.schema)
        row_width = layout.row.size
        expected_bytes = HEADER_SIZE + ref.rows * row_width
        checks = {
            "schema_sha256_match": schema_sha256 == layout.header[8:].hex(),
            "size_match": file_bytes == expected_bytes,
            "sha256_match": file_sha256 == ref.sha256,
        }
        result["reference"] = {
            "version": ref.version,
            "path": ref.path,
            "rows": ref.rows,
            "row_width": row_width,
            "schema": [list(col) for col in ref.schema],
        }
        result["checks"] = checks
        result["verified"] = all(checks.values())
    return result


def _verify_cmd(root: str, ref_arg: str, schema_arg: str) -> dict[str, Any]:
    """Run full 9-step fail-closed open_verified() against an expected schema."""
    expected_schema = json.loads(_read_text_arg(schema_arg))
    raw_ref = _read_text_arg(ref_arg)
    with open_verified(root, raw_ref, expected_schema=expected_schema) as batch:
        return {
            "verified": True,
            "rows": batch.rows,
            "nbytes": batch.nbytes,
            "schema": [list(col) for col in batch.schema],
            "sha256": batch.sha256,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m agentbuf",
        description="Inspect and verify AgentBuf AGBUF001 files and references.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Inspect an AGBUF001 binary file header and digest.")
    p_inspect.add_argument("file", help="Path to the .bin AGBUF001 file.")
    p_inspect.add_argument(
        "--ref",
        default=None,
        help="Optional 5-key Reference JSON string or path to a .json reference file.",
    )

    p_verify = sub.add_parser("verify", help="Run full fail-closed open_verified() check.")
    p_verify.add_argument("root", help="Trusted root directory.")
    p_verify.add_argument("ref", help="5-key Reference JSON string or path to a .json file.")
    p_verify.add_argument(
        "--schema",
        required=True,
        help="Expected schema JSON array (or path to a .json schema file).",
    )

    args = parser.parse_args(argv)
    try:
        if args.command == "inspect":
            out = _inspect_file(args.file, args.ref)
            exit_code = 0 if out.get("verified", True) else 1
        else:
            out = _verify_cmd(args.root, args.ref, args.schema)
            exit_code = 0
    except AgentBufError as exc:
        err = {"error": type(exc).__name__, "code": exc.code, "detail": str(exc)}
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        err = {"error": type(exc).__name__, "detail": str(exc)}
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
