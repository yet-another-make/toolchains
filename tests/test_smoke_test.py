"""Tests for scripts/smoke_test.py that don't need a toolchain.

Run with: python3 -m unittest discover -s tests
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import smoke_test as st  # noqa: E402


class ModuleSourceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.share = self.root / "share/libc++/v1"
        self.share.mkdir(parents=True)
        (self.root / "lib").mkdir()
        self.manifest = self.root / "lib/libc++.modules.json"
        module = {
            "logical-name": "std",
            "source-path": "../share/libc++/v1/std.cppm",
            "local-arguments": {"system-include-directories": ["../share/libc++/v1"]},
        }
        self.manifest.write_text(json.dumps({"modules": [module]}))

    def test_paths_are_relative_to_the_manifest(self):
        (self.share / "std.cppm").touch()
        self.assertEqual(
            st.module_source(self.manifest, "std"), (self.share / "std.cppm", [self.share])
        )

    def test_a_missing_source_fails(self):
        with self.assertRaisesRegex(st.CheckFailed, "std.cppm, which doesn't exist"):
            st.module_source(self.manifest, "std")

    def test_a_missing_module_or_manifest_fails(self):
        with self.assertRaisesRegex(st.CheckFailed, "no module `std.compat`"):
            st.module_source(self.manifest, "std.compat")
        with self.assertRaisesRegex(st.CheckFailed, "doesn't exist"):
            st.module_source(self.root / "nothing.json", "std")


class LspTest(unittest.TestCase):
    def test_messages_round_trip(self):
        stream = io.BytesIO(st.lsp_message({"id": 1, "result": "é"}) + st.lsp_message({"id": 2}))
        self.assertEqual(st.read_lsp_message(stream)["result"], "é")
        self.assertEqual(st.read_lsp_message(stream)["id"], 2)
        self.assertIsNone(st.read_lsp_message(stream))

    def test_other_headers_are_skipped(self):
        stream = io.BytesIO(b"Content-Type: x\r\ncontent-length: 2\r\n\r\n{}")
        self.assertEqual(st.read_lsp_message(stream), {})


class SmokeTestTest(unittest.TestCase):
    def test_every_check_runs_and_failures_are_counted(self):
        ran = []

        def check(name, error=None):
            def run(tc, work):
                ran.append(name)
                if error:
                    raise st.CheckFailed(error)
            return name, run

        checks = (check("a", "broken"), check("b"), check("c", "also broken"))
        out = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(st, "CHECKS", checks),
            mock.patch.object(st, "unpack", return_value=Path("tc")),
            mock.patch.object(st, "install"),
            redirect_stdout(out),
        ):
            self.assertEqual(st.smoke_test(Path("t"), Path(tmp)), 2)
        self.assertEqual(ran, ["a", "b", "c"])
        self.assertIn("FAILED: a\nbroken", out.getvalue())
        self.assertIn("ok: b", out.getvalue())


if __name__ == "__main__":
    unittest.main()
