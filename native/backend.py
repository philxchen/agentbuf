"""Standard-library PEP 517 build backend for agentbuf-native."""

import base64
import hashlib
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
BASE_COMPILE_FLAGS = [
    "-std=c++23",
    "-O3",
    "-DNDEBUG",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-fno-fast-math",
    "-ffp-contract=off",
]


def _find_compiler() -> str:
    cxx = os.environ.get("CXX")
    if cxx:
        return cxx
    for candidate in ("clang++", "g++", "c++"):
        if shutil.which(candidate):
            return candidate
    raise RuntimeError("no C++23 compiler found (set CXX or install clang++/g++)")


def compiler_command() -> tuple[str, list[str]]:
    """Return the selected C++23 compiler executable and strict IEEE flags."""
    compiler = _find_compiler()
    flags = list(BASE_COMPILE_FLAGS)
    probe = subprocess.run([compiler, "--version"], capture_output=True, text=True, check=False)
    if "clang" in (probe.stdout + probe.stderr).lower():
        flags.append("-fdenormal-fp-math=ieee")
    return compiler, flags


def _meta() -> dict[str, object]:
    """Load PEP 621 project metadata from native/pyproject.toml."""
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]


def _tags() -> tuple[str, str, str]:
    py = f"cp{sys.version_info.major}{sys.version_info.minor}"
    abi = py + ("t" if sysconfig.get_config_var("Py_GIL_DISABLED") else "")
    plat = sysconfig.get_platform().replace("-", "_").replace(".", "_")
    return py, abi, plat


def _linker_flags() -> list[str]:
    if sys.platform == "darwin":
        flags = ["-bundle", "-undefined", "dynamic_lookup", "-Wl,-dead_strip_dylibs"]
        target = sysconfig.get_config_var("MACOSX_DEPLOYMENT_TARGET")
        if target:
            flags.append(f"-mmacosx-version-min={target}")
        return flags
    return ["-shared", "-fPIC", "-Wl,--as-needed"]


def _compile(out_path: Path) -> None:
    compiler, compile_flags = compiler_command()
    include = sysconfig.get_path("include")
    cpp = SRC / "agentbuf_native/_native.cpp"
    subprocess.run(
        [compiler, *compile_flags, *_linker_flags(), f"-I{include}", str(cpp), "-o", str(out_path)],
        check=True,
    )


def _license_file() -> Path | None:
    for candidate in (ROOT / "LICENSE", ROOT.parent / "LICENSE"):
        if candidate.is_file():
            return candidate
    return None


def _write_dist_info(target: Path, project: dict[str, object]) -> str:
    py, abi, plat = _tags()
    name = str(project["name"])
    version = str(project["version"])
    dist_info = f"{name.replace('-', '_')}-{version}.dist-info"
    info_dir = target / dist_info
    info_dir.mkdir(parents=True, exist_ok=True)
    license_expr = project.get("license")
    license_path = _license_file() if license_expr else None
    if license_expr and license_path is None:
        raise FileNotFoundError("LICENSE file not found")
    lines = [
        "Metadata-Version: 2.4" if license_expr else "Metadata-Version: 2.1",
        f"Name: {name}",
        f"Version: {version}",
        f"Summary: {project['description']}",
    ]
    if license_expr:
        lines.append(f"License-Expression: {license_expr}")
        lines.append("License-File: LICENSE")
    keywords = project.get("keywords", [])
    if keywords:
        lines.append(f"Keywords: {','.join(keywords)}")
    lines.append(f"Requires-Python: {project['requires-python']}")
    for classifier in project.get("classifiers", []):
        lines.append(f"Classifier: {classifier}")
    for label, url in project.get("urls", {}).items():
        lines.append(f"Project-URL: {label}, {url}")
    (info_dir / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if license_path is not None:
        licenses_dir = info_dir / "licenses"
        licenses_dir.mkdir(exist_ok=True)
        shutil.copyfile(license_path, licenses_dir / "LICENSE")
    (info_dir / "WHEEL").write_text(
        "Wheel-Version: 1.0\nGenerator: agentbuf-native\n"
        f"Root-Is-Purelib: false\nTag: {py}-{abi}-{plat}\n",
        encoding="utf-8",
    )
    return dist_info


def _record_line(rel: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
    return f"{rel},sha256={digest},{len(data)}\n"


def get_requires_for_build_wheel(config_settings=None):
    return []


def prepare_metadata_for_build_wheel(metadata_directory, config_settings=None):
    return _write_dist_info(Path(metadata_directory), _meta())


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    project = _meta()
    name = str(project["name"])
    version = str(project["version"])
    py, abi, plat = _tags()
    wheel_name = f"{name.replace('-', '_')}-{version}-{py}-{abi}-{plat}.whl"
    out_dir = Path(wheel_directory)
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel_path = out_dir / wheel_name

    with tempfile.TemporaryDirectory(prefix="agentbuf-native-") as tmp:
        stage = Path(tmp)
        pkg = stage / "agentbuf_native"
        pkg.mkdir()
        shutil.copyfile(SRC / "agentbuf_native/__init__.py", pkg / "__init__.py")
        ext_name = "_native" + (sysconfig.get_config_var("EXT_SUFFIX") or ".so")
        _compile(pkg / ext_name)
        dist_info = _write_dist_info(stage, project)

        records = []
        with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for file in sorted(stage.rglob("*")):
                if file.is_dir():
                    continue
                rel = file.relative_to(stage).as_posix()
                data = file.read_bytes()
                archive.writestr(rel, data)
                records.append(_record_line(rel, data))
            records.append(f"{dist_info}/RECORD,,\n")
            archive.writestr(f"{dist_info}/RECORD", "".join(records).encode("utf-8"))
    return wheel_name
