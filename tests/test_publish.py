"""Tests for scripts/publish.py, with a stand-in for oras.

The real oras and a real registry are used in CI (build.yml, publish-rehearsal).
"""

import contextlib
import io
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import build_toolchain as bt  # noqa: E402
import publish  # noqa: E402

PIN = bt.Pin(
    family="llvm",
    build=1,
    version="23.1.6",
    tag="llvmorg-23.1.6",
    commit="0" * 40,
    commit_date=datetime(2026, 11, 16, 12, 46, 15, tzinfo=timezone.utc),
    llvm=bt.Download("https://example.invalid/llvm-project-23.1.6.src.tar.xz", "a" * 64),
    glibc_version="2.44",
    glibc=bt.Download("https://example.invalid/glibc-2.44.tar.xz", "b" * 64),
)

NOT_FOUND = "Error response from registry: failed to resolve digest: r:x: not found\n"
DENIED = "Error response from registry: denied: requested access to the resource is denied\n"


class FakeOras(publish.Oras):
    """Answers `resolve` with the given result, and records every command."""

    def __init__(self, returncode: int, stdout: str = "", stderr: str = ""):
        super().__init__("registry.invalid/toolchains")
        self.result = subprocess.CompletedProcess([], returncode, stdout, stderr)
        self.commands: list[str] = []

    def try_run(self, *args, cwd=None):
        self.commands.append(args[0])
        return self.result


def quietly(function, *args):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        function(*args)
    return out.getvalue()


class PlatformTest(unittest.TestCase):
    def test_from_the_tarball_name(self):
        for host, platform in (("x86_64-linux", "linux/amd64"), ("aarch64-darwin", "darwin/arm64")):
            tarball = Path(f"{PIN.name}-{host}.tar.zst")
            self.assertEqual(publish.oci_platform(tarball, PIN.name), platform)

    def test_rejects_another_version_or_an_unknown_host(self):
        for name in (
            "llvm-23.1.6-2-x86_64-linux.tar.zst",
            "llvm-23.1.6-1-sparc-linux.tar.zst",
            "llvm-23.1.6-1-x86_64-linux.json",
        ):
            with self.assertRaises(SystemExit):
                publish.oci_platform(Path(name), PIN.name)


class CheckTest(unittest.TestCase):
    def test_a_free_name_passes(self):
        out = quietly(publish.check, FakeOras(1, stderr=NOT_FOUND), PIN, PIN.name)
        self.assertIn("isn't published yet", out)

    def test_a_published_name_fails(self):
        with self.assertRaisesRegex(SystemExit, "already published"):
            publish.check(FakeOras(0, stdout="sha256:1\n"), PIN, None)

    def test_an_unclear_answer_only_warns(self):
        self.assertIn("warning", quietly(publish.check, FakeOras(1, stderr=DENIED), PIN, None))

    def test_the_git_tag_must_be_the_toolchains_name(self):
        oras = FakeOras(1, stderr=NOT_FOUND)
        with self.assertRaisesRegex(SystemExit, "the git tag is"):
            publish.check(oras, PIN, "llvm-23.1.6-2")
        self.assertEqual(oras.commands, [])


class TagTest(unittest.TestCase):
    def test_never_reuses_a_name(self):
        oras = FakeOras(0, stdout="sha256:1\n")
        with self.assertRaisesRegex(SystemExit, "already published"):
            publish.tag(oras, PIN, "sha256:2", [])
        self.assertEqual(oras.commands, ["resolve"])

    def test_an_unclear_answer_is_an_error(self):
        oras = FakeOras(1, stderr=DENIED)
        with self.assertRaisesRegex(SystemExit, "can't tell"):
            publish.tag(oras, PIN, "sha256:2", [])
        self.assertEqual(oras.commands, ["resolve"])


class AnnotationsTest(unittest.TestCase):
    def test_created_is_the_pinned_date(self):
        self.assertIn(
            "org.opencontainers.image.created=2026-11-16T12:46:15Z", publish.annotations(PIN)
        )


if __name__ == "__main__":
    unittest.main()
