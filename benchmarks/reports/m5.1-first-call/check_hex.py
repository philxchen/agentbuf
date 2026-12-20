"""Differential check of the exact string grammar used by Reference."""

import random
import re


def current(s):
    return type(s) is str and re.fullmatch("[0-9a-f]{64}", s) is not None


def proposed(s):
    return type(s) is str and len(s) == 64 and not s.strip("0123456789abcdef")


def cases():
    base = "0123456789abcdef" * 4
    yield from (None, True, b"0" * 64, type("Child", (str,), {})(base), base)
    for n in (0, 1, 2, 31, 62, 63, 64, 65, 66, 127, 4096):
        yield "f" * n
    for p in range(64):
        for code in list(range(256)) + [0x0301, 0x200D, 0xD800, 0xFF10, 0xFF41, 0x1F330, 0x10FFFF]:
            yield base[:p] + chr(code) + base[p + 1 :]
    r = random.Random(1895)
    for _ in range(20000):
        s = r.randbytes(32).hex()
        yield s
        k = r.randrange(64)
        yield s[:k] + chr(r.randrange(0x110000)) + s[k + 1 :]


for i, s in enumerate(cases(), 1):
    if current(s) != proposed(s):
        raise AssertionError(repr(s))
print("same accepted values on", i, "inputs")
