# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Build ASan+UBSan-instrumented _native extension & fuzz_native.cpp, then execute verification."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
NATIVE_DIR = REPO_ROOT / "native"
SRC_DIR = REPO_ROOT / "src"
VERIFICATION_DIR = REPO_ROOT / "verification"
CPP_NATIVE = NATIVE_DIR / "src/agentbuf_native/_native.cpp"
CPP_FUZZ = VERIFICATION_DIR / "fuzz_native.cpp"

if str(NATIVE_DIR) not in sys.path:
    sys.path.insert(0, str(NATIVE_DIR))
import backend  # noqa: E402


STRESS_SCRIPT = """
import hashlib
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Propagate ASan preload to isolated (-IB) subprocesses spawned by test_agentbuf_native.py on macOS.
_preload_env = os.environ.get("AGENTBUF_ASAN_PRELOAD")
if _preload_env and sys.platform == "darwin":
    _orig_run = subprocess.run
    def _run_with_dyld(*args, **kwargs):
        env = kwargs.get("env")
        if env is None:
            env = dict(os.environ)
            env.setdefault("DYLD_INSERT_LIBRARIES", _preload_env)
            kwargs["env"] = env
        return _orig_run(*args, **kwargs)
    subprocess.run = _run_with_dyld

import agentbuf
from agentbuf import ValueDomainError, codec, open_verified, pack_rows, preload, publish, read_buffer
from agentbuf_native import _native

assert preload(required=True) is True

# 1. Run all existing unit tests in native/tests and key differential/dispatch tests under ASan+UBSan.
sys.path.insert(0, str(Path(sys.argv[1]) / "tests"))
loader = unittest.defaultTestLoader
suite = unittest.TestSuite([
    loader.discover(str(Path(sys.argv[1]) / "native/tests")),
    loader.loadTestsFromName("test_differential"),
    loader.loadTestsFromName("test_dispatch"),
])
res = unittest.TextTestRunner(verbosity=2).run(suite)
if not res.wasSuccessful() or res.skipped:
    sys.exit(1)

# 2. Targeted native stress cases under ASan+UBSan.
class IterRow:
    def __init__(self, vals):
        self.vals = vals
    def __iter__(self):
        return iter(self.vals)

schema = (("id", "q", "u"), ("flag", "b", "u"), ("val", "d", "u"))
# Trigger multiple reallocations (1024 -> 4096 -> 16384 -> 65536) and fallback rows.
rows_iter = (
    IterRow((i, i % 100 - 50, -0.0 if i % 2 == 0 else 5e-324))
    if (i % 4099 == 0)
    else (i, i % 100 - 50, -0.0 if i % 2 == 0 else 5e-324)
    for i in range(25000)
)
data, ref = pack_rows(schema, rows_iter)
with read_buffer(data, ref, expected_schema=schema) as b:
    assert len(b) == 25000
    assert sum(b.column("flag")) == sum(i % 100 - 50 for i in range(25000))
    scanned = list(b.scan(["id", "val"], start=4090, stop=4105))
    assert len(scanned) == 15

# Verify mmap-backed open_verified + ColumnIter / ScanIter truncation & early close under ASan.
with tempfile.TemporaryDirectory() as root:
    fref = publish(root, "stress.bin", schema, [(i, i % 7, float(i)) for i in range(65000)])
    with open_verified(root, fref, expected_schema=schema) as fb:
        c_it = fb.column("val")
        s_it = fb.scan(["flag", "val"])
        for _ in range(5000):
            next(c_it)
            next(s_it)
    for it in (c_it, s_it):
        try:
            next(it)
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError after close")

# Direct _native boundary stress on mutated bytearrays and edge offsets.
mut = bytearray(b"\\x01" + struct.pack("<d", -0.0)) * 5000
c_mut = _native.iter_column(mut, [True], 1, ord("d"), 9, 0, 5000)
assert next(c_mut) == -0.0
del mut[9 * 4096:]
for _ in range(4095):
    assert next(c_mut) == -0.0
try:
    next(c_mut)
except ValueError:
    pass
else:
    raise AssertionError("expected truncated buffer ValueError")

print("stress_native_under_sanitizers: OK")
"""


def _sanitizer_compile_flags(compiler: str, base_flags: list[str]) -> list[str]:
    flags = [f for f in base_flags if f not in ("-O3", "-DNDEBUG")]
    flags.extend(["-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer"])
    return flags


def _supports_flag(compiler: str, flag: str) -> bool:
    probe = subprocess.run(
        [compiler, flag, "-x", "c++", "-", "-o", os.devnull],
        input="int main() { return 0; }\n",
        text=True,
        capture_output=True,
        check=False,
    )
    return probe.returncode == 0


def _supports_libfuzzer(compiler: str, flags: list[str]) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "probe_fuzzer"
        probe = subprocess.run(
            [
                compiler,
                *flags,
                "-fsanitize=fuzzer,address,undefined",
                "-x",
                "c++",
                "-",
                "-o",
                str(out),
            ],
            input='extern "C" int LLVMFuzzerTestOneInput(const unsigned char *, unsigned long) { return 0; }\n',
            text=True,
            capture_output=True,
            check=False,
        )
        return probe.returncode == 0


def _resolve_linux_runtime(compiler: str, soname: str) -> str | None:
    """Resolve a Linux sanitizer shared library via compiler queries and resource dir."""
    out = subprocess.run([compiler, f"-print-file-name={soname}"], capture_output=True, text=True, check=False)
    cand = out.stdout.strip()
    if cand and Path(cand).is_file():
        return str(Path(cand).resolve())
    rdir = subprocess.run([compiler, "-print-resource-dir"], capture_output=True, text=True, check=False)
    if rdir.returncode == 0:
        res_root = Path(rdir.stdout.strip())
        if res_root.is_dir():
            for match in sorted(res_root.rglob(soname)):
                if match.is_file():
                    return str(match.resolve())
    return None


def _bypass_darwin_framework_stub(venv_py: Path) -> None:
    """Point macOS framework venv Python directly at Python.app so DYLD_INSERT_LIBRARIES survives."""
    if sys.platform != "darwin":
        return
    resolved = venv_py.resolve()
    framework_app = resolved.parent.parent / "Resources/Python.app/Contents/MacOS/Python"
    if framework_app.is_file() and venv_py.is_symlink():
        venv_py.unlink()
        venv_py.symlink_to(framework_app)


def _find_asan_preload(compiler: str, built_so: Path) -> list[str]:
    if sys.platform == "darwin":
        res = subprocess.run(
            [compiler, "-print-file-name=libclang_rt.asan_osx_dynamic.dylib"],
            capture_output=True,
            text=True,
            check=False,
        )
        cand = res.stdout.strip()
        if cand and Path(cand).is_file():
            return [cand]
        rdir = subprocess.run([compiler, "-print-resource-dir"], capture_output=True, text=True, check=False)
        if rdir.returncode == 0:
            p = Path(rdir.stdout.strip()) / "lib/darwin/libclang_rt.asan_osx_dynamic.dylib"
            if p.is_file():
                return [str(p)]
        otool = subprocess.run(["otool", "-L", str(built_so)], capture_output=True, text=True, check=False)
        for line in otool.stdout.splitlines():
            m = re.search(r"(\S*libclang_rt\.asan[^\s]+)", line)
            if m and Path(m.group(1)).is_file():
                return [m.group(1)]
        raise RuntimeError("Could not locate libclang_rt.asan_osx_dynamic.dylib for DYLD_INSERT_LIBRARIES")

    if sys.platform.startswith("linux"):
        libs: list[str] = []
        ldd = subprocess.run(["ldd", str(built_so)], capture_output=True, text=True, check=False)
        for line in ldd.stdout.splitlines():
            if "asan" in line or "ubsan" in line:
                parts = line.split("=>")
                soname = parts[0].strip().split()[0]
                if len(parts) == 1 and Path(soname).is_file():
                    libs.append(soname)
                    continue
                if len(parts) == 2:
                    path_str = parts[1].strip().split()[0]
                    if Path(path_str).is_file():
                        libs.append(path_str)
                        continue
                resolved = _resolve_linux_runtime(compiler, soname)
                if resolved:
                    libs.append(resolved)
        if not libs:
            for name in (
                "libasan.so",
                "libclang_rt.asan-x86_64.so",
                "libclang_rt.asan-aarch64.so",
                "libclang_rt.asan.so",
            ):
                resolved = _resolve_linux_runtime(compiler, name)
                if resolved:
                    libs.append(resolved)
        return list(dict.fromkeys(libs))

    return []


def _run_fuzz_target(compiler: str, flags: list[str], fuzz_iters: int, libfuzzer_runs: int) -> None:
    with tempfile.TemporaryDirectory(prefix="agentbuf-fuzz-") as tmp:
        work = Path(tmp)
        standalone_bin = work / "fuzz_native_runner"
        cmd = [compiler, *flags, str(CPP_FUZZ), "-o", str(standalone_bin)]
        print(f"Building standalone fuzz_native: {' '.join(cmd)}")
        subprocess.run(cmd, check=True)
        env = dict(os.environ)
        env["ASAN_OPTIONS"] = "detect_leaks=0:symbolize=1"
        env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
        subprocess.run([str(standalone_bin), str(fuzz_iters)], env=env, check=True)

        if _supports_libfuzzer(compiler, flags):
            lf_bin = work / "fuzz_native_libfuzzer"
            lf_cmd = [
                compiler,
                *flags,
                "-DAGENTBUF_LIBFUZZER",
                "-fsanitize=fuzzer,address,undefined",
                "-fno-sanitize-recover=all",
                str(CPP_FUZZ),
                "-o",
                str(lf_bin),
            ]
            print(f"Building libFuzzer target: {' '.join(lf_cmd)}")
            subprocess.run(lf_cmd, check=True)
            corpus = work / "corpus"
            corpus.mkdir()
            subprocess.run([str(lf_bin), str(corpus), f"-runs={libfuzzer_runs}"], env=env, check=True)
        else:
            print("Note: libFuzzer runtime not available on this compiler; standalone ASan+UBSan corpus/mutation runner completed.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run ASan+UBSan verification on _native and fuzz_native.cpp.")
    parser.add_argument("--fuzz-iters", type=int, default=50_000, help="Standalone mutation iterations.")
    parser.add_argument("--libfuzzer-runs", type=int, default=20_000, help="libFuzzer runs when supported.")
    args = parser.parse_args()

    compiler, base_flags = backend.compiler_command()
    san_flags = _sanitizer_compile_flags(compiler, base_flags)
    print(f"Compiler: {compiler}")
    print(f"Sanitizer flags: {' '.join(san_flags)}")

    # 1. Build ASan+UBSan-instrumented _native extension into an isolated temporary venv and test it.
    with tempfile.TemporaryDirectory(prefix="agentbuf-asan-venv-") as tmp:
        work = Path(tmp)
        venv_dir = work / "venv"
        subprocess.run(["uv", "--no-cache", "venv", "--no-project", "--python", sys.executable, str(venv_dir)], check=True)
        venv_py = venv_dir / "bin/python"
        _bypass_darwin_framework_stub(venv_py)
        purelib = Path(
            subprocess.check_output(
                [str(venv_py), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
                text=True,
            ).strip()
        )
        platlib = Path(
            subprocess.check_output(
                [str(venv_py), "-c", "import sysconfig; print(sysconfig.get_path('platlib'))"],
                text=True,
            ).strip()
        )

        # Install pure Python agentbuf source into venv purelib.
        shutil.copytree(SRC_DIR / "agentbuf", purelib / "agentbuf")

        # Install instrumented agentbuf_native into venv platlib.
        nat_pkg = platlib / "agentbuf_native"
        nat_pkg.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(NATIVE_DIR / "src/agentbuf_native/__init__.py", nat_pkg / "__init__.py")
        ext_suffix = sysconfig.get_config_var("EXT_SUFFIX") or ".so"
        ext_path = nat_pkg / f"_native{ext_suffix}"

        py_inc = subprocess.check_output(
            [str(venv_py), "-c", "import sysconfig; print(sysconfig.get_path('include'))"],
            text=True,
        ).strip()
        link_flags = backend._linker_flags()
        extra_shared: list[str] = []
        if sys.platform.startswith("linux") and _supports_flag(compiler, "-shared-libasan"):
            extra_shared.append("-shared-libasan")
        build_cmd = [
            compiler,
            *san_flags,
            *extra_shared,
            *link_flags,
            f"-I{py_inc}",
            str(CPP_NATIVE),
            "-o",
            str(ext_path),
        ]
        print(f"Building instrumented _native: {' '.join(build_cmd)}")
        subprocess.run(build_cmd, check=True)

        preload_libs = _find_asan_preload(compiler, ext_path)
        env = dict(os.environ)
        env["ASAN_OPTIONS"] = "detect_leaks=0:symbolize=1"
        env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
        if sys.platform == "darwin" and preload_libs:
            joined = ":".join(preload_libs)
            env["DYLD_INSERT_LIBRARIES"] = joined
            env["AGENTBUF_ASAN_PRELOAD"] = joined
        elif sys.platform.startswith("linux"):
            if extra_shared and not preload_libs:
                raise RuntimeError("Could not locate ASan/UBSan runtime library for LD_PRELOAD")
            if preload_libs:
                joined = ":".join(preload_libs)
                env["LD_PRELOAD"] = f"{joined}:{env['LD_PRELOAD']}" if env.get("LD_PRELOAD") else joined
                lib_dirs = ":".join(dict.fromkeys(str(Path(p).parent) for p in preload_libs))
                env["LD_LIBRARY_PATH"] = (
                    f"{lib_dirs}:{env['LD_LIBRARY_PATH']}" if env.get("LD_LIBRARY_PATH") else lib_dirs
                )

        # Ensure tests run with instrumented _native loaded via venv.
        subprocess.run(
            [str(venv_py), "-B", "-c", STRESS_SCRIPT, str(REPO_ROOT)],
            env=env,
            cwd=str(REPO_ROOT),
            check=True,
        )

    # 2. Build and run standalone C++23 fuzz target (and libFuzzer if supported).
    _run_fuzz_target(compiler, san_flags, args.fuzz_iters, args.libfuzzer_runs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
