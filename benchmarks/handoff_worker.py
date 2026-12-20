"""File adapters for the trusted integer fixture. Each invocation handles one pipe end."""

import hashlib
import json
import os
import sys
from contextlib import contextmanager, nullcontext
from itertools import islice
from pathlib import Path
from time import perf_counter_ns

from binary import BASE, inputs, peak, require, validate_rows

NAME = "runs/timing.bin"
COLUMNS = tuple(field[0] for field in BASE)
LIMITS = (2**63, 2**31, 2**31, 2**7)
CHUNK = 8192


def compact(obj):
    return json.dumps(obj, separators=(",", ":")).encode()


def reference(fmt, n, size, digest):
    return compact(
        {
            "ref_version": 1,
            "format": fmt,
            "path": NAME,
            "schema": BASE,
            "rows": n,
            "nbytes": size,
            "sha256": digest,
        }
    )


class Sink:
    """Hash each write during publication, including the Arrow IPC framing."""

    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    @property
    def closed(self):
        return self.stream.closed

    def tell(self):
        return self.stream.tell()

    def write(self, data):
        self.digest.update(data)
        return self.stream.write(data)


def chunks(rows):
    while block := list(islice(rows, CHUNK)):
        validate_rows(block, LIMITS)
        yield block


def encode(fmt, rows, n, sink):
    if fmt == "arrow":
        import pyarrow as pa

        with pa.ipc.new_stream(sink, arrow_schema()) as writer:
            for block in chunks(rows):
                batch = pa.record_batch(list(zip(*block)), schema=arrow_schema())
                writer.write_batch(batch)
    elif fmt == "msgpack":
        import msgpack

        packer = msgpack.Packer(autoreset=False)
        packer.pack_array_header(n)
        for block in chunks(rows):
            for row in block:
                packer.pack(row)
            sink.write(packer.bytes())
            packer.reset()
    else:
        sink.write(b"[")
        for i, block in enumerate(chunks(rows)):
            if i:
                sink.write(b",")
            if fmt == "json_objects":
                block = [dict(zip(COLUMNS, row)) for row in block]
            sink.write(compact(block)[1:-1])
        sink.write(b"]")


def arrow_schema():
    import pyarrow as pa

    return pa.schema(list(zip(COLUMNS, (pa.int64(), pa.int32(), pa.int32(), pa.int8()))))


def produce(root, fmt, n):
    rows = inputs("small", n)
    if fmt == "agentbuf":
        from agentbuf import dump_ref, publish

        return dump_ref(publish(root, NAME, BASE, rows))

    # Isolated directory per trial. The same fsync and link commit as the examples.
    target = root / NAME
    tmp = target.with_suffix(".tmp")
    with tmp.open("xb") as stream:
        sink = Sink(stream)
        encode(fmt, rows, n, sink)
        stream.flush()
        os.fchmod(stream.fileno(), 0o400)
        os.fsync(stream.fileno())
        size = stream.tell()
    os.link(tmp, target)
    tmp.unlink()
    return reference(fmt, n, size, sink.digest.hexdigest())


def decode(fmt, data, n):
    if fmt == "arrow":
        import pyarrow as pa

        source = pa.BufferReader(data)
        with pa.ipc.open_stream(source) as reader:
            table = reader.read_all()
        require(source.tell() == len(data) and table.num_rows == n)
        require(table.schema.equals(arrow_schema()))
        table.validate(full=True)
        require(all(c.null_count == 0 for c in table.columns))
        return table
    if fmt == "msgpack":
        import msgpack

        records = msgpack.unpackb(data, use_list=False)
        require(type(records) is tuple)
        cells = records
    else:
        records = json.loads(data)
        require(type(records) is list)
        if fmt == "json_objects":

            def values():
                for row in records:
                    require(type(row) is dict and tuple(row) == COLUMNS)
                    yield tuple(row.values())

            cells = values()
        else:
            require(all(type(row) is list for row in records))
            cells = map(tuple, records)
    require(len(records) == n)
    validate_rows(cells, LIMITS)
    return records


@contextmanager
def receive(root, fmt, n, wire):
    if fmt == "agentbuf":
        from agentbuf import open_verified

        with open_verified(root, wire, expected_schema=BASE) as batch:
            require(len(batch) == n)
            yield batch
        return

    # Only the fixed fixture path is read. Canonical comparison binds all fields.
    target = root / NAME
    if fmt == "arrow":
        import pyarrow as pa

        source = pa.memory_map(str(target), "r")
    else:
        source = nullcontext(target.read_bytes())
    with source as stream:
        data = stream.read_buffer() if fmt == "arrow" else stream
        require(wire == reference(fmt, n, len(data), hashlib.sha256(data).hexdigest()))
        yield decode(fmt, data, n)


def total(fmt, obj, index):
    if fmt == "agentbuf":
        return sum(obj.column(COLUMNS[index]))
    if fmt == "arrow":
        import pyarrow.compute as pc

        return pc.sum(obj.column(index)).as_py()
    key = COLUMNS[index] if fmt == "json_objects" else index
    return sum(row[key] for row in obj)


def worker(role, root, fmt, n):
    # Charge interpreter and library startup to wall time, outside the stage timers.
    if fmt == "agentbuf":
        __import__("agentbuf")
    elif fmt == "arrow":
        __import__("pyarrow.compute")
    elif fmt == "msgpack":
        __import__("msgpack")
    now = perf_counter_ns
    if role == "producer":
        t0 = now()
        wire = produce(root, fmt, n)
        t1 = now()
        sys.stdout.buffer.write(wire)
        sys.stdout.buffer.flush()
        print(
            json.dumps(
                {"publish_ms": (t1 - t0) / 1e6, "producer_rss_B": peak(), "sent_B": len(wire)}
            ),
            file=sys.stderr,
        )
    else:
        wire = sys.stdin.buffer.read(131073)
        t0 = now()
        with receive(root, fmt, n, wire) as obj:
            t1 = now()
            single = total(fmt, obj, 2)
            t2 = now()
            elapsed, ok = total(fmt, obj, 2), total(fmt, obj, 3)
            t3 = now()
        require(single == elapsed)
        print(
            json.dumps(
                {
                    "verify_ms": (t1 - t0) / 1e6,
                    "single_ms": (t2 - t1) / 1e6,
                    "pair_ms": (t3 - t2) / 1e6,
                    "consumer_rss_B": peak(),
                    "ref_B": len(wire),
                    "elapsed_sum": elapsed,
                    "ok_sum": ok,
                    "sha256": json.loads(wire)["sha256"],
                }
            )
        )


if __name__ == "__main__":
    role, root, fmt, count = sys.argv[1:]
    worker(role, Path(root), fmt, int(count))
