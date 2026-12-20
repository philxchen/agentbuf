# /// script
# requires-python = ">=3.11"
# dependencies = ["msgpack==1.2.4", "pyarrow==26.0.1", "numpy==2.5.5", "protobuf==7.37.1"]
# ///
"""Run from the repository root with PYTHONPATH=src uv run --script benchmarks/binary.py.

These adapters are measurement fixtures for trusted synthetic inputs, not parsers
for untrusted messages. Only AgentBuf uses the actual v1 reference protocol.
"""

import argparse
import csv
import gc
import hashlib
import json
import math
import platform
import random
import resource
import struct
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

BASE = (
    ("utc", "q", "unix_s"),
    ("count", "i", "items"),
    ("elapsed", "i", "ms"),
    ("ok", "b", "bool"),
)
FORMATS = ("agentbuf", "struct", "msgpack", "protobuf", "arrow")
CASES = (
    ("small", 100),
    ("small", 1000),
    ("small", 10000),
    ("small", 100000),
    ("mixed", 100000),
    ("large", 100000),
)


def inputs(case, n):
    for i in range(n):
        row = (1700000000 + i, i % 1000, i % 500, i % 2)
        if case == "large":
            row = (2**60 + i, 2**30 + i, 2**29 + i, i % 2)
        if case == "mixed":
            row += (((i % 2001) - 1000) / 1000.0,)
        yield row


def require(ok):
    if not ok:
        raise ValueError("benchmark validation failed")


def validate_rows(rows, limits):
    # All fixtures contain built-in ints and optional built-in doubles.
    for row in rows:
        if type(row) is not tuple or len(row) != len(limits):
            raise ValueError("row shape")
        for value, limit in zip(row, limits):
            if limit is None:
                if type(value) is not float or not math.isfinite(value):
                    raise ValueError("invalid float")
            elif type(value) is not int or not -limit <= value < limit:
                raise ValueError("invalid integer")


def envelope(fmt, schema, data, n):
    fields = {
        "ref_version": 1,
        "format": fmt,
        "schema": schema,
        "rows": n,
        "nbytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    return json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()


def proto_type(schema):
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

    file = descriptor_pb2.FileDescriptorProto(name="bench.proto", syntax="proto3")
    table = file.message_type.add(name="Table")
    field = descriptor_pb2.FieldDescriptorProto
    types = {
        "q": field.TYPE_INT64,
        "i": field.TYPE_INT32,
        "b": field.TYPE_INT32,
        "d": field.TYPE_DOUBLE,
    }
    for index, (name, code, _) in enumerate(schema, 1):
        col = table.field.add(name=name, number=index, type=types[code], label=field.LABEL_REPEATED)
        col.options.packed = True
    desc = descriptor_pool.DescriptorPool().Add(file)
    return message_factory.GetMessageClass(desc.message_types_by_name["Table"])


def adapter(fmt, schema):
    names = [name for name, _, _ in schema]
    codes = "".join(code for _, code, _ in schema)
    limits = [None if c == "d" else 1 << (8 * struct.calcsize("<" + c) - 1) for c in codes]
    if fmt == "agentbuf":
        from agentbuf import dump_ref, pack_rows, read_buffer

        def pack(rows):
            data, ref = pack_rows(schema, rows)
            return data, dump_ref(ref)

        def read(data, ref):
            return read_buffer(data, ref, expected_schema=schema)

        return pack, read, lambda b: sum(b.column("elapsed")), lambda b: b.to_list()

    if fmt == "struct":
        record = struct.Struct("<" + codes)
        elapsed = struct.Struct("<12xi" + str(record.size - 16) + "x")
        score = struct.Struct("<17xd")

        def encode(rows):
            return b"".join(record.pack(*row) for row in rows)

        def decode(data, n):
            require(len(data) == n * record.size)
            if "d" in codes:
                require(all(math.isfinite(x) for (x,) in score.iter_unpack(data)))
            return data

        def total(data):
            return sum(x for (x,) in elapsed.iter_unpack(data))

        def expand(data):
            return list(record.iter_unpack(data))

    elif fmt == "msgpack":
        import msgpack

        def encode(rows):
            return msgpack.packb(rows, use_bin_type=True, use_single_float=False)

        def decode(data, n):
            result = msgpack.unpackb(data, use_list=False)
            require(type(result) is tuple and len(result) == n)
            validate_rows(result, limits)
            return result

        def total(rows):
            return sum(row[2] for row in rows)

        expand = list  # Tuples were materialized at decode time.

    elif fmt == "protobuf":
        table = proto_type(schema)

        def encode(rows):
            msg = table()
            for name, col in zip(names, zip(*rows)):
                getattr(msg, name).extend(col)
            return msg.SerializeToString()

        def decode(data, n):
            msg = table.FromString(data)
            require(all(len(getattr(msg, name)) == n for name in names))
            # Protobuf has no int8, so enforce the narrower logical field.
            require(all(-128 <= v <= 127 for v in msg.ok))
            if "d" in codes:
                require(all(map(math.isfinite, msg.score)))
            return msg

        def total(msg):
            return sum(msg.elapsed)

        def expand(msg):
            return list(zip(*(getattr(msg, name) for name in names)))

    elif fmt == "arrow":
        import pyarrow as pa
        import pyarrow.compute as pc

        types = {"q": pa.int64(), "i": pa.int32(), "b": pa.int8(), "d": pa.float64()}
        spec = pa.schema([(name, types[code]) for name, code, _ in schema])

        def encode(rows):
            arrays = [pa.array(col, type=field.type) for col, field in zip(zip(*rows), spec)]
            batch = pa.RecordBatch.from_arrays(arrays, schema=spec)
            sink = pa.BufferOutputStream()
            with pa.ipc.new_stream(sink, spec) as writer:
                writer.write_batch(batch)
            return sink.getvalue().to_pybytes()

        def decode(data, n):
            source = pa.BufferReader(data)
            with pa.ipc.open_stream(source) as reader:
                (batch,) = reader
            require(
                source.tell() == len(data) and batch.schema.equals(spec) and batch.num_rows == n
            )
            batch.validate(full=True)
            require(all(col.null_count == 0 for col in batch.columns))
            if "d" in codes:
                require(pc.all(pc.is_finite(batch.column("score"))).as_py())
            return batch

        def total(batch):
            return pc.sum(batch.column("elapsed")).as_py()

        def expand(batch):
            # Primitive arrays can be viewed by NumPy before conversion to Python.
            return list(zip(*(col.to_numpy().tolist() for col in batch.columns)))

    def pack(rows):
        validate_rows(rows, limits)
        data = encode(rows)
        return data, envelope(fmt, schema, data, len(rows))

    def read(data, ref):
        n = json.loads(ref.decode())["rows"]
        require(type(n) is int and n >= 0)
        # Canonical re-encoding checks every field, including the independent schema.
        require(ref == envelope(fmt, schema, data, n))
        return decode(data, n)

    return pack, read, total, expand


def peak():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss if sys.platform == "darwin" else rss * 1024


def trial(fmt, case, n):
    schema = BASE + ((("score", "d", "ratio"),) if case == "mixed" else ())
    pack, read, total, expand = adapter(fmt, schema)
    warm = list(inputs(case, 16))
    data, ref = pack(warm)
    obj = read(data, ref)
    require(expand(obj) == warm and total(obj) == sum(row[2] for row in warm))
    if fmt == "agentbuf":
        obj.close()
    del data, ref, obj
    rows = list(inputs(case, n))
    expected = sum(row[2] for row in rows)
    gc.collect()
    setup_peak = peak()
    now = time.perf_counter_ns
    t0 = now()
    data, ref = pack(rows)
    t1 = now()
    obj = read(data, ref)
    t2 = now()
    value = total(obj)
    t3 = now()
    output = expand(obj)
    t4 = now()
    rss = peak()
    require(value == expected and output == rows)
    if fmt == "agentbuf":
        obj.close()
    return {
        "case": case,
        "rows": n,
        "format": fmt,
        "payload_B": len(data),
        "ref_B": len(ref),
        "combined_B": len(data) + len(ref),
        "pack_ms": (t1 - t0) / 1e6,
        "verify_ms": (t2 - t1) / 1e6,
        "sum_ms": (t3 - t2) / 1e6,
        "expand_ms": (t4 - t3) / 1e6,
        "read_sum_ms": (t3 - t1) / 1e6,
        "pack_read_sum_ms": (t3 - t0) / 1e6,
        "setup_rss_B": setup_peak,
        "peak_rss_B": rss,
        "elapsed_sum": value,
    }


def save(path, records):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


def verify_adapters():
    """Exercise four consumer failures per format, outside the timed workers."""
    from agentbuf import AgentBufError

    schema = BASE + (("score", "d", "ratio"),)
    for fmt in FORMATS:
        pack, read, _, expand = adapter(fmt, schema)
        rows = list(inputs("mixed", 16))
        data, ref = pack(rows)
        require(expand(read(data, ref)) == rows)
        order = ">" if fmt == "msgpack" else "<"
        first = struct.pack(order + "d", -1.0)
        require(data.count(first) == 1)
        bad = data.replace(first, struct.pack(order + "d", math.nan))
        wrong_count = ref.replace(b'"rows":16', b'"rows":15')
        wrong_unit = ref.replace(b'"ms"', b'"us"')
        new_digest = ref.replace(
            hashlib.sha256(data).hexdigest().encode(), hashlib.sha256(bad).hexdigest().encode()
        )
        require(new_digest != ref)
        for label, payload, message in (
            ("digest", bad, ref),
            ("rows", data, wrong_count),
            ("unit", data, wrong_unit),
            ("NaN", bad, new_digest),
        ):
            try:
                read(payload, message)
            except (ValueError, AgentBufError):
                continue
            raise ValueError(f"{fmt} accepted bad {label}")


def worker_digest():
    # Fingerprint fixtures, adapters and timing code, excluding reporting and CLI.
    source = Path(__file__).read_text().split("def save(", 1)[0]
    return hashlib.sha256(source.encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", nargs=3)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--out", type=Path, default=Path("benchmarks/results/latest"))
    args = parser.parse_args()
    if args.worker:
        fmt, case, n = args.worker
        print(json.dumps(trial(fmt, case, int(n))))
        return
    from importlib.metadata import version

    if args.repeats < 1:
        parser.error("--repeats must be positive")
    if args.out.resolve().is_relative_to(Path(__file__).resolve().parent / "baselines"):
        parser.error("choose an output directory outside the frozen baselines")
    metadata = {
        "platform": platform.platform(),
        "python": platform.python_implementation() + " " + platform.python_version(),
        "packages": {k: version(k) for k in ("msgpack", "protobuf", "pyarrow", "numpy")},
        "repeats": args.repeats,
        "worker_sha256": worker_digest(),
    }
    print(metadata, flush=True)
    rng = random.Random(42)
    samples = []
    for run in range(args.repeats):
        order = [(fmt, case, str(n)) for case, n in CASES for fmt in FORMATS]
        rng.shuffle(order)
        for job in order:
            result = subprocess.check_output([sys.executable, "-B", __file__, "--worker", *job])
            samples.append(dict(run=run + 1, **json.loads(result)))
        print("Completed round", run + 1, flush=True)
    medians = []
    for case, n in CASES:
        for fmt in FORMATS:
            group = [s for s in samples if (s["case"], s["rows"], s["format"]) == (case, n, fmt)]
            require(len(group) == args.repeats)
            record = {"case": case, "rows": n, "format": fmt}
            for key in group[0]:
                if key not in record and key != "run":
                    record[key] = median(s[key] for s in group)
            medians.append(record)
    verify_adapters()
    print("Passed 20 adapter rejection checks")
    args.out.mkdir(parents=True, exist_ok=True)
    save(args.out / "samples.csv", samples)
    save(args.out / "medians.csv", medians)
    metadata["files"] = {
        name: hashlib.sha256((args.out / name).read_bytes()).hexdigest()
        for name in ("samples.csv", "medians.csv")
    }
    (args.out / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
    print("Results saved to", args.out)


if __name__ == "__main__":
    main()
