# M5 · C++23 packing experiment

[M5.1 follow-up on Linux, first-call costs and file handoff](../m5.1/README.md) · [简体中文](../m5.1/README.zh-CN.md)

2026-12-21 (Shanghai) · Apple M4 Pro · macOS 27.3 arm64 · CPython 3.14.3 · Apple Clang 21.0.0

**Keep the wheel pure Python.** The [M4.2 measurements](../m4.2/README.md) identified packing as the most expensive stage for mixed rows. A temporary CPython extension cut median packing time by 53% for mixed tuples when called after converting general row iterables to tuples. The result supports further evaluation on Linux and other processors. It does not establish portable packaging or an end-to-end handoff gain.

## Invocation point

[216 trials](samples.csv) · [Environment and hashes](metadata.json) · [C++ probe](probe.cpp) · [Build, differential checks and timing](evaluate.py)

Each cell is the median time in ms to generate and pack 200,000 rows including the header, validation, SHA-256 and reference construction. Each group used 12 fresh processes. Each of the six possible orders of the three encoders ran twice. All versions produced the same payload digest for each case. The reference stays in memory. There is no payload transfer, file publication, network traffic or token measurement in these trials. These timings use their own generator and exclude reference serialization. Compare within a row.

| Input | Python | Native on raw row | Native after conversion | After conversion vs Python |
|---|---:|---:|---:|---:|
| Four integers | 40.54 | 25.60 | 27.23 | −32.8% |
| Mixed tuple | 80.05 | 36.41 | 37.68 | −52.9% |
| Extra subnormal float | 75.61 | 33.10 | 34.65 | −54.2% |
| Extra exact 2¹⁰⁰ in a double field | 90.50 | 44.43 | 46.11 | −49.1% |
| List with subnormal | 83.74 | 38.10 | 40.71 | −51.4% |
| Iterator with subnormal | 130.81 | 132.83 | 89.77 | −31.4% |

The raw path handles exact tuples and lists immediately. A row iterator incurs a failed native call and falls back to Python. The second path consumes at most one excess cell in Python before calling the same kernel. This small extra dispatch cost on tuples and lists buys faster iterator input. It is the better candidate for general inputs on this host.

The C++ function validates width, exact built-in numeric types, signed ranges, lossless integer conversion and finite binary64 values. It copies float bits and returns a single record. Unsupported or invalid input returns control to the Python encoder for the existing error codes and ordering. Row budgets run before either hook. The probe requires little-endian IEEE binary64 and a GIL-enabled CPython. It uses CPython-specific APIs and assumes a matching compiler and interpreter.

## Reproduce

Only the explicit script builds anything. It compiles in a fresh temporary directory, inserts the selected call into a copy of the Python encoder and deletes the temporary directory on exit. No extension is loaded or built by the installed package. Use Clang with C++23 and Python headers. The first command only builds and checks the variants. The second also writes measurements to a new directory.

```sh
uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/reports/m5/evaluate.py
uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/reports/m5/evaluate.py benchmarks/results/new-native 'Apple M4 Pro'
```

Both variants passed the 67 core tests on CPython 3.11.18, 3.12.16, 3.13.18, 3.14.3 and 3.15.3 on macOS. Each build also checked 50,000 seeded binary64 bit patterns, 3,075 integer-to-double cases and 32 signed integer cases directly. The build disables fast math and requests IEEE denormal handling. A subnormal arithmetic check runs at module initialization. A separate build with fast math enabled failed as intended. No Linux, free-threaded CPython or native distribution was validated.
