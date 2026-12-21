"""Exercise the release checks with synthetic local files and wheel contents."""

import tempfile
import unittest
import zipfile
from pathlib import Path

from check_release import audit_file, audit_wheel


class ReleaseTests(unittest.TestCase):
    def test_private_material(self):
        for path in ("DESIGN.md", "notes/AGENTS.md", "mod.so", "cache/x.pyc", "a.whl", ".env"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                audit_file(path, b"")
        for data in (b"/" + b"Users/example/file", b"/" + b"home/example", b"file:" + b"///tmp/a"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                audit_file("README.md", data)

    def test_wheel(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pkg = folder / "src/agentbuf"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_bytes(b"")
        (pkg / "py.typed").write_bytes(b"")
        (folder / "LICENSE").write_bytes(b"Apache-2.0\n")
        info = "agentbuf-1.0.dist-info/"
        wheel = folder / "agentbuf-1.0-py3-none-any.whl"
        good = {
            "agentbuf/__init__.py": b"",
            "agentbuf/py.typed": b"",
            info + "WHEEL": b"Root-Is-Purelib: true\nTag: py3-none-any\n",
            info + "METADATA": (
                b"Metadata-Version: 2.4\n"
                b"Name: agentbuf\n"
                b"Version: 1.0\n"
                b"License-Expression: Apache-2.0\n"
                b"License-File: LICENSE\n"
                b"Requires-Python: >=3.11\n"
            ),
            info + "licenses/LICENSE": b"Apache-2.0\n",
            info + "RECORD": b"",
        }
        for change in (
            {},
            {"agentbuf/x.so": b""},
            {"agentbuf/__init__.py": b"import other"},
            {"extra.pth": b""},
            {info + "METADATA": good[info + "METADATA"] + b"Requires-Dist: other\n"},
            {
                info + "METADATA": good[info + "METADATA"].replace(
                    b"License-Expression: Apache-2.0", b"License-Expression: MIT"
                )
            },
            {
                info + "METADATA": good[info + "METADATA"].replace(
                    b"License-File: LICENSE\n", b""
                )
            },
            {info + "licenses/LICENSE": b"MIT\n"},
            {info + "WHEEL": b"Root-Is-Purelib: false\nTag: py3-none-any\n"},
        ):
            with self.subTest(change=change), zipfile.ZipFile(wheel, "w") as archive:
                for name, data in (good | change).items():
                    archive.writestr(name, data)
            if change:
                with self.assertRaises(ValueError):
                    audit_wheel(wheel, folder, "1.0")
            else:
                audit_wheel(wheel, folder, "1.0")


class ProtocolTests(unittest.TestCase):
    def test_published_examples(self):
        import hashlib
        import json
        import re
        import runpy

        root = Path(__file__).resolve().parents[1]
        vectors = runpy.run_path(str(root / "tests/vectors.py"))
        doc = (root / "PROTOCOL.md").read_text()
        (message,) = re.findall(r"```json\n(.+?)\n```", doc, re.DOTALL)
        ref = json.loads(vectors["WIRE"])
        self.assertEqual(json.loads(message), ref | {"path": "batches/demo.bin"})
        first, second = map(bytes.fromhex, re.findall(r"```hex\n(.+?)\n```", doc, re.DOTALL))
        self.assertEqual(first, vectors["DATA"])
        self.assertEqual(second, vectors["HEADER"] + bytes.fromhex("8000807fff7f"))
        for data in (first, second, vectors["HEADER"]):
            self.assertIn(hashlib.sha256(data).hexdigest(), doc)
