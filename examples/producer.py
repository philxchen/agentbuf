"""Publish a synthetic table and send exactly one file reference on stdout."""

import argparse
import sys

from agentbuf import AgentBufError, dump_ref, publish


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="trusted directory with batches/ or runs/")
    parser.add_argument("--million", action="store_true", help="publish a million timing records")
    args = parser.parse_args()

    if args.million:
        path = "runs/timing.bin"
        schema = (
            ("utc", "q", "unix_s"),
            ("count", "i", "items"),
            ("elapsed", "i", "ms"),
            ("ok", "b", "bool"),
        )
        rows = ((1700000000 + i, i % 1000, i % 500, i % 2) for i in range(1_000_000))
    else:
        path = "batches/demo.bin"
        schema = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
        rows = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]

    ref = publish(args.root, path, schema, rows)
    sys.stdout.buffer.write(dump_ref(ref))


if __name__ == "__main__":
    try:
        main()
    except AgentBufError as exc:
        sys.exit(exc.code)
    except OSError as exc:
        sys.exit(type(exc).__name__)
