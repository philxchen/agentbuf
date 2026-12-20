"""Measure the million-row example in two processes connected by an OS pipe."""

import resource
import runpy
import subprocess
import sys
import tempfile
import tracemalloc
from pathlib import Path


def measure(role):
    script = Path(__file__).resolve().parents[1] / "examples" / f"{role}.py"
    main = runpy.run_path(str(script))["main"]
    tracemalloc.start()
    main()
    peak = tracemalloc.get_traced_memory()[1]
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    unit = "bytes" if sys.platform == "darwin" else "KiB"
    print(f"{role} peak_traced_bytes={peak} peak_rss={rss} {unit}", file=sys.stderr)
    if peak >= 8 << 20:
        sys.exit(f"{role} exceeded the Python heap regression threshold")


def check():
    with tempfile.TemporaryDirectory() as root:
        (Path(root) / "runs").mkdir()
        python = [sys.executable, "-B", __file__]
        args = ["--root", root, "--million"]
        with subprocess.Popen([*python, "producer", *args], stdout=subprocess.PIPE) as producer:
            try:
                result = subprocess.run(
                    [*python, "consumer", *args],
                    stdin=producer.stdout,
                    stdout=subprocess.PIPE,
                    timeout=60,
                    check=True,
                )
                if producer.wait(timeout=10):
                    sys.exit("producer failed")
            finally:
                if producer.poll() is None:
                    producer.kill()
        if result.stdout != b"1000000 rows, sum(elapsed)=249500000 ms, sum(ok)=500000\n":
            sys.exit("unexpected summary")
        sys.stdout.buffer.write(result.stdout)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        check()
    elif sys.argv[1] in ("producer", "consumer"):
        measure(sys.argv.pop(1))
    else:
        sys.exit("run check_handoff.py without arguments")
