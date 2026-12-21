"""Build a pure wheel, then exercise only its installed code outside the checkout."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = re.compile(
    rb"/(?:Users|home|private/var/folders)/|[A-Za-z]:[\\/]Users[\\/]|file:[/]{3}"
    rb"|\.\./[^/\s]+/scripts/research_|(?:^|\s)\.\./[^/\s]+/tests/test_research_"
    + r"|本机原型[索]引".encode()
)
ARTIFACTS = {".pyc", ".pyo", ".so", ".dylib", ".pyd", ".o", ".a", ".whl", ".dll", ".class"}


def audit_file(name, data):
    path = Path(name)
    if (
        path.name in {"DESIGN.md", "AGENTS.md", ".DS_Store"}
        or path.name.startswith(".env")
        or path.suffix.lower() in ARTIFACTS
        or {"__pycache__", ".venv", ".uv-cache", "build", "dist"}.intersection(path.parts)
        or PRIVATE.search(data)
        or b"\0" in data
    ):
        raise ValueError(f"private material or binary artifact in {name}")


def audit_tree():
    files = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT
    ).split(b"\0")[:-1]
    deleted = set(
        subprocess.check_output(["git", "ls-files", "-z", "--deleted"], cwd=ROOT).split(b"\0")[:-1]
    )
    checked = 0
    for raw in files:
        if raw in deleted:
            continue
        name = os.fsdecode(raw)
        path = ROOT / name
        if path.is_symlink():
            raise ValueError(f"unexpected link: {name}")
        audit_file(name, path.read_bytes())
        checked += 1
    print(f"Checked {checked} repository files", flush=True)


def audit_wheel(wheel, root, version):
    if wheel.name != f"agentbuf-{version}-py3-none-any.whl":
        raise ValueError("unexpected wheel name or tags")
    info = f"agentbuf-{version}.dist-info/"
    sources = {f"agentbuf/{p.name}": p for p in (root / "src/agentbuf").glob("*.py")}
    typed_marker = root / "src/agentbuf/py.typed"
    if not typed_marker.is_file():
        raise ValueError("missing repository py.typed marker")
    sources["agentbuf/py.typed"] = typed_marker
    license_file = root / "LICENSE"
    if not license_file.is_file():
        raise ValueError("missing repository LICENSE file")
    expected = set(sources) | {
        info + k for k in ("METADATA", "RECORD", "WHEEL", "licenses/LICENSE")
    }
    with zipfile.ZipFile(wheel) as archive:
        names = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
        if "agentbuf/__init__.py" not in sources or sorted(names) != sorted(expected):
            raise ValueError("unexpected or missing wheel members")
        for name in names:
            data = archive.read(name)
            audit_file(name, data)
            if name in sources and sources[name].read_bytes() != data:
                raise ValueError(f"wheel source mismatch: {name}")
        meta = BytesParser().parsebytes(archive.read(info + "METADATA"))
        tags = BytesParser().parsebytes(archive.read(info + "WHEEL"))
        if (
            meta["Name"] != "agentbuf"
            or meta["Version"] != version
            or meta["License-Expression"] != "Apache-2.0"
            or meta.get_all("License-File") != ["LICENSE"]
            or meta["Requires-Python"] != ">=3.11"
            or "Requires-Dist" in meta
            or tags["Root-Is-Purelib"] != "true"
            or tags.get_all("Tag") != ["py3-none-any"]
            or archive.read(info + "licenses/LICENSE") != license_file.read_bytes()
        ):
            raise ValueError("unexpected package metadata or runtime dependencies")


PROBE = """
import sys, sysconfig, platform
from pathlib import Path
from importlib.metadata import distributions
import agentbuf

env = Path(sys.prefix).resolve()
lib = Path(sysconfig.get_path("purelib")).resolve()
origin = Path(agentbuf.__file__).resolve()
if env != Path("venv").resolve() or not lib.is_relative_to(env):
    raise RuntimeError("wrong virtual environment")
if origin != lib / "agentbuf/__init__.py":
    raise RuntimeError("wrong import origin")
if [(d.name, d.version) for d in distributions()] != [("agentbuf", sys.argv[1])]:
    raise RuntimeError("unexpected installed distributions")
print(platform.platform(), sys.version.split()[0], origin.relative_to(env))
"""


def main():
    audit_tree()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    with tempfile.TemporaryDirectory(prefix="agentbuf-") as tmp:
        work = Path(tmp).resolve()
        if work.is_relative_to(ROOT):
            raise ValueError("choose a TMPDIR outside the checkout")
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env.pop("VIRTUAL_ENV", None)
        env["PYTHONNOUSERSITE"] = "1"

        def run(*command):
            subprocess.run(command, cwd=work, env=env, check=True)

        uv = ["uv", "--no-cache", "--no-config"]
        run(*uv, "build", "--wheel", "--out-dir", work, ROOT)
        (wheel,) = work.glob("*.whl")
        audit_wheel(wheel, ROOT, version)
        python = work / "venv/bin/python"
        run(*uv, "venv", "--python", sys.executable, "venv")
        run(*uv, "pip", "install", "--python", python, "--no-deps", "--no-index", wheel)
        run(python, "-IB", "-c", PROBE, version)
        for folder in ("examples", "tests"):
            (work / folder).mkdir()
            for source in (ROOT / folder).glob("*.py"):
                shutil.copyfile(source, work / folder / source.name)
        if not any((work / "tests").glob("test_*.py")):
            raise ValueError("missing core tests")
        run(python, "-IB", "-m", "unittest", "discover", "-s", "tests", "-v")
        for check in ("memory_limit", "storage_limit", "handoff"):
            run(python, "-B", f"tests/check_{check}.py")
        (ROOT / "dist").mkdir(exist_ok=True)
        shutil.copyfile(wheel, ROOT / "dist" / wheel.name)
        print(wheel.name, hashlib.sha256(wheel.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
