"""Verify one file reference from stdin and print only the aggregate result."""

import argparse
import sys

from agentbuf import AgentBufError, open_verified

DEMO = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
TIMING = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "ms"),
    ("ok", "b", "bool"),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="trusted directory chosen by the consumer")
    parser.add_argument("--million", action="store_true", help="expect the timing schema")
    args = parser.parse_args()

    expected = TIMING if args.million else DEMO
    expected_rows = 1_000_000 if args.million else 2
    # One extra byte lets parse_ref detect overflow without buffering unbounded input.
    wire = sys.stdin.buffer.read(131_072 + 1)
    with open_verified(args.root, wire, expected_schema=expected) as batch:
        # These two tasks have known sizes, even if a shorter file verifies.
        if len(batch) != expected_rows:
            sys.exit("unexpected_row_count")
        if args.million:
            elapsed = sum(batch.column("elapsed"))
            ok = sum(batch.column("ok"))
            summary = f"{len(batch)} rows, sum(elapsed)={elapsed} ms, sum(ok)={ok}"
        else:
            summary = f"{len(batch)} rows, {sum(batch.column('ms'))} ms"
    print(summary)


if __name__ == "__main__":
    try:
        main()
    except AgentBufError as exc:
        sys.exit(exc.code)
    except OSError as exc:
        sys.exit(type(exc).__name__)
