"""Independent AGBUF001 fixtures from PROTOCOL.md."""

SCHEMA = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
ROWS = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]
DATA = bytes.fromhex("""
    4147425546303031
    55bb8e675586d68a922646eaf966918c7ba83b4f53a45e504dbd75c14eeb7d45
    01000000000020002a0000000000000000000080
    feffffffffffffff11000000000000000000e03f
""")
SHA = "f36727a01378c6e16b41150ee4cb20948d63f28195296d2757113144c045865a"
SMALL = (("x", "b", "µs"), ("y", "h", "n"))
HEADER = bytes.fromhex("""
    4147425546303031
    ed347917b9114dde34cb5c8e87adcc6963d93ccb398a99c421245801617ac321
""")
EMPTY_SHA = "3ceb4c07092b63d4604ddb1338d8c114d8fc27613e284b3561ca97da859af093"
SMALL_SHA = "a96c631f1818437065d83faa32d8baef9be5df98b750e85f534ab7241fddbc67"
BYTE = (("x", "b", "u"),)
DOUBLE = (("x", "d", "u"),)
BYTE_HEADER = bytes.fromhex(
    "41474255463030312c898678cc97dccc438ccf13fc549777eb38caa22824f692b2bf4c6fbce98493"
)
US_SHA = "815afcbe3514cd68bac6c01252457bfffeaf0e8b381979da3497baa6d49f4b48"
TIMING_SHA = "4295b09729362d70e2dab684a763eed36447964f0219d5dcd6328204911f4f70"


class IntSubclass(int):
    pass


class FloatSubclass(float):
    pass


WIRE = (
    b'{"version":1,"path":null,"schema":'
    b'[["id","q","index"],["ms","i","ms"],["score","d","ratio"]],'
    b'"rows":2,"sha256":"' + SHA.encode() + b'"}'
)
FILE_WIRE = WIRE.replace(b'"path":null', b'"path":"batches/demo.bin"')
