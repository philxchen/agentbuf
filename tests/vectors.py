"""Independent ISRROW01 fixtures from DESIGN.md sections 2 and 3."""

SCHEMA = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
ROWS = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]
DATA = bytes.fromhex("""
    495352524f5730313a000000
    5b5b226964222c2271222c22696e646578225d2c5b226d73222c2269222c226d73225d2c5b2273636f7265222c2264222c22726174696f225d5d
    01000000000020002a0000000000000000000080
    feffffffffffffff11000000000000000000e03f
""")
SHA = "fcf4b97433fe0d7821b36cc12f432d5c673cbc040a65d86fe99f94126fc5ed18"
SMALL = (("x", "b", "µs"), ("y", "h", "n"))
HEADER = bytes.fromhex("""
    495352524f5730311f000000
    5b5b2278222c2262222c22c2b573225d2c5b2279222c2268222c226e225d5d
""")
EMPTY_SHA = "e107e5a404ada5def3405f295edd4117277ef8bccc2ffe719d89afdbb9707022"
SMALL_SHA = "b1cf43a3fb0aa682680286d4679392296c774504ba030c4350cc7c117a900f6e"
BYTE = (("x", "b", "u"),)
DOUBLE = (("x", "d", "u"),)
BYTE_HEADER = b'ISRROW01\x0f\0\0\0[["x","b","u"]]'


class IntSubclass(int):
    pass


class FloatSubclass(float):
    pass


WIRE = (
    b'{"ref_version":1,"format":"ISRROW01","schema":'
    b'[["id","q","index"],["ms","i","ms"],["score","d","ratio"]],'
    b'"rows":2,"nbytes":110,"sha256":"' + SHA.encode() + b'"}'
)
