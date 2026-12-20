"""Run from the project root. Reuses the M5 build in disposable copies only."""

import csv
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter_ns

ROOT = Path.cwd()
HERE = Path(__file__).resolve()
sys.path.insert(0, str(ROOT / "benchmarks"))
import release
from reports.m5 import evaluate as m

BASE = ["python", "m5", "preload", "lean", "lean_preload", "py_hex", "lean_hex"]
TRACE = ["python_trace", "m5_trace", "lean_trace"]
FLAGS = ["-Wl,--as-needed"] if sys.platform == "linux" else ["-Wl,-dead_strip_dylibs"]


def worker(name):
    import agentbuf
    from agentbuf import buffer, codec, reference

    assert "agentbuf._probe" not in sys.modules
    prep = 0
    if "preload" in name:
        t = perf_counter_ns()
        from agentbuf._probe import pack_record

        prep = perf_counter_ns() - t
        assert callable(pack_record)
    release.worker("small")
    assert ("agentbuf._probe" in sys.modules) == name.startswith(("m5", "preload", "lean"))
    if name.endswith("_trace"):
        first = (
            buffer._layout,
            buffer._stream,
            getattr(codec, "_load", 0),
            buffer._sha,
            buffer._ref,
            reference._regex,
        )
    else:
        first = (0,) * 6
    release.worker("small")

    def many():
        t = perf_counter_ns()
        for i in range(30):
            rows = ((1700000000 + j, j % 1000, j % 500, j % 2) for j in range(100))
            data, ref = agentbuf.pack_rows(release.SCHEMA, rows)
            wire = agentbuf.dump_ref(ref)
        delta = perf_counter_ns() - t
        assert ref.sha256 == release.CASES["small"][2] and len(wire) == 231 and len(data) == 1795
        return delta / 30

    steady = median(many() for i in range(3))
    print(json.dumps([prep, steady, *first]))


def change(path, old, new):
    text = path.read_text()
    assert text.count(old) == 1, old
    path.write_text(text.replace(old, new))


def instrument(folder):
    pkg = folder / "agentbuf"
    for file in ("codec", "reference", "buffer"):
        path = pkg / (file + ".py")
        path.write_text("from time import perf_counter_ns as _now\n" + path.read_text())
    codec = pkg / "codec.py"
    line = "    from ._probe import pack_record"
    if line in codec.read_text():
        change(
            codec,
            line,
            "    global _load\n    _start=_now()\n" + line + "\n    _load=_now()-_start",
        )
    buf = pkg / "buffer.py"
    for key, line in (
        ("_layout", "    layout = Layout.build(schema)"),
        ("_stream", "        stream.writelines(encoded_rows(layout, rows, max_rows))"),
    ):
        s = " " * (len(line) - len(line.lstrip()))
        change(
            buf,
            line,
            s + "global " + key + "\n" + s + "_t=_now()\n" + line + "\n" + s + key + "=_now()-_t",
        )
    change(buf, "hashlib.sha256(data).hexdigest()", "_digest")
    change(
        buf,
        "    ref = Reference(",
        "    global _sha, _ref\n    _t=_now()\n    _digest=hashlib.sha256(data).hexdigest()\n    _sha=_now()-_t\n    _t=_now()\n    ref = Reference(",
    )
    change(buf, "    return data, ref", "    _ref=_now()-_t\n    return data, ref")
    ref = pkg / "reference.py"
    change(
        ref,
        "        if type(self.sha256)",
        "        global _regex\n        _t=_now()\n        if type(self.sha256)",
    )
    anchor = '            raise StructureError("invalid_sha256")'
    # The verification half of release.worker constructs a second Reference.
    # Retain only the first validation, done by the timed producer.
    change(ref, anchor, anchor + "\n        if '_regex' not in globals(): _regex=_now()-_t")


def build(tmp):
    paths = {"python": m.SOURCE}
    old = m.FLAGS
    for name, flags in (("m5", []), ("lean", FLAGS)):
        m.FLAGS = old + flags
        dest = tmp / name
        m.build(dest, True)
        paths[name] = dest
    m.FLAGS = old
    paths["preload"] = paths["m5"]
    paths["lean_preload"] = paths["lean"]
    for name, original in (
        ("py_hex", "python"),
        ("lean_hex", "lean"),
        ("python_trace", "python"),
        ("m5_trace", "m5"),
        ("lean_trace", "lean"),
    ):
        dst = tmp / name
        paths[name] = dst
        shutil.copytree(
            paths[original] / "agentbuf",
            dst / "agentbuf",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        if name.endswith("_trace"):
            instrument(dst)
        else:
            change(
                dst / "agentbuf/reference.py",
                'not re.fullmatch("[0-9a-f]{64}", self.sha256)',
                'len(self.sha256) != 64 or self.sha256.strip("0123456789abcdef")',
            )
    return paths


def dependencies(src):
    so = next((src / "agentbuf").glob("*.so"))
    if sys.platform == "linux":
        libs = [
            s.split("[")[-1].split("]")[0]
            for s in subprocess.check_output(["readelf", "-d", so], text=True).splitlines()
            if "NEEDED" in s
        ]
    else:
        libs = [
            Path(s.strip().split()[0]).name
            for s in subprocess.check_output(["otool", "-L", so], text=True).splitlines()[1:]
        ]
    return libs


def run(out, tmp):
    out.mkdir(parents=True)
    paths = build(tmp)
    hashes = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in [HERE, m.HERE, m.CPP, release.HERE, *sorted((m.SOURCE / "agentbuf").glob("*.py"))]
    }
    meta = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "compiler": subprocess.check_output(["clang++", "--version"], text=True).splitlines()[0],
        "flags": m.FLAGS,
        "extra": FLAGS,
        "dependencies": {k: dependencies(paths[k]) for k in ("m5", "lean")},
        "sources": hashes,
    }
    (out / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(meta["dependencies"], flush=True)
    for name in ("lean", "py_hex", "lean_hex"):
        print("checks", name, flush=True)
        if name != "py_hex":
            m.run(paths[name], m.HERE, "--check")
            m.run(paths[name], "benchmarks/native_checks.py")
        m.run(paths[name], "-m", "unittest", "discover", "-s", "tests")
    with (out / "raw.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "round",
                "name",
                "first",
                "second",
                "preload",
                "steady",
                "layout",
                "stream",
                "load",
                "sha",
                "ref",
                "regex",
            ]
        )
        for names, rounds in ((BASE, 28), (TRACE, 12)):
            for i in range(rounds):
                rot = i % len(names)
                order = names[rot:] + names[:rot]
                if i // len(names) % 2:
                    order = order[::-1]
                for name in order:
                    r = m.run(paths[name], HERE, "--worker", name, capture_output=True, text=True)
                    first, second, extra = map(json.loads, r.stdout.splitlines())
                    for item in (first, second):
                        assert (
                            item["rows"],
                            item["payload_B"],
                            item["ref_B"],
                            item["elapsed_sum"],
                        ) == (100, 1795, 231, 4950)
                    w.writerow([i + 1, name, first["pack_ns"], second["pack_ns"], *extra])
                f.flush()
    report(out)


def report(out):
    with (out / "raw.csv").open() as f:
        rows = list(csv.DictReader(f))
    for name in BASE + TRACE:
        group = [r for r in rows if r["name"] == name]
        assert [int(r["round"]) for r in group] == list(range(1, 1 + (28 if name in BASE else 12)))
        stats = {
            k: round(median(float(r[k]) for r in group) / 1000, 2)
            for k in rows[0]
            if k not in ("round", "name")
        }
        stats["first_plus_prep"] = round(
            median(int(r["first"]) + int(r["preload"]) for r in group) / 1000, 2
        )
        if name in TRACE:
            stats["stream_without_import"] = round(
                median(int(r["stream"]) - int(r["load"]) for r in group) / 1000, 2
            )
        print(name, {k: v for k, v in stats.items() if v})


if __name__ == "__main__":
    if sys.argv[1] == "--worker":
        worker(sys.argv[2])
    elif sys.argv[1] == "--audit":
        report(Path(sys.argv[2]))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(sys.argv[1]), Path(tmp))
