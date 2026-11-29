"""Tests for scripts/build_toolchain.py that don't build LLVM.

Run with: python3 -m unittest discover -s tests
"""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import build_toolchain as bt  # noqa: E402

PIN = bt.Pin(
    family="llvm",
    build=1,
    version="23.1.6",
    tag="llvmorg-23.1.6",
    commit="0" * 40,
    url="https://example.invalid/llvm-project-23.1.6.src.tar.xz",
    sha256="a" * 64,
)


class PinTest(unittest.TestCase):
    def test_name_is_family_version_build(self):
        self.assertEqual(PIN.name, "llvm-23.1.6-1")
        self.assertEqual(PIN.tarball, "llvm-project-23.1.6.src.tar.xz")

    def test_repo_pin_loads_and_is_consistent(self):
        pin = bt.load_pin()
        self.assertEqual(pin.family, "llvm")
        self.assertEqual(pin.tag, f"llvmorg-{pin.version}")
        self.assertTrue(pin.url.endswith(f"/{pin.tag}/{pin.tarball}"))
        self.assertEqual(len(pin.sha256), 64)
        self.assertEqual(len(pin.commit), 40)

    def test_rejects_a_tag_that_doesnt_match_the_version(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "toolchain.toml"
            path.write_text(
                '[toolchain]\nfamily = "llvm"\nbuild = 1\n'
                '[llvm]\nversion = "23.1.6"\ntag = "llvmorg-23.1.5"\n'
                'commit = "x"\nurl = "u"\nsha256 = "s"\n'
            )
            with self.assertRaises(ValueError):
                bt.load_pin(path)


class CmakeArgsTest(unittest.TestCase):
    def args(self, **kw):
        defaults = dict(cc=None, cxx=None, linker=None, compile_jobs=3, link_jobs=2)
        defaults.update(kw)
        return bt.cmake_args(PIN, Path("/s"), Path("/b"), Path("/p"), **defaults)

    def test_single_stage_release_with_the_distribution_components(self):
        args = self.args()
        self.assertEqual(args[:7], ["cmake", "-G", "Ninja", "-S", "/s/llvm", "-B", "/b"])
        self.assertIn("-DCMAKE_BUILD_TYPE=Release", args)
        self.assertIn("-DCMAKE_INSTALL_PREFIX=/p", args)
        self.assertIn(
            "-DLLVM_DISTRIBUTION_COMPONENTS="
            "clang;clang-resource-headers;lld;clang-scan-deps;llvm-ar;llvm-ranlib;clangd",
            args,
        )
        self.assertIn("-DLLVM_ENABLE_PROJECTS=clang;lld;clang-tools-extra", args)
        self.assertIn("-DLLVM_TARGETS_TO_BUILD=X86;AArch64;RISCV", args)
        self.assertFalse(any("LLVM_ENABLE_RUNTIMES" in a for a in args))
        self.assertFalse(any("PGO" in a or "LTO" in a for a in args))
        self.assertIn("-DLLVM_PARALLEL_COMPILE_JOBS=3", args)
        self.assertIn(f"-DLLVM_FORCE_VC_REVISION={PIN.commit}", args)
        self.assertIn("-DLLVM_FORCE_VC_REPOSITORY=https://github.com/llvm/llvm-project.git", args)
        self.assertIn("-DLLVM_PARALLEL_LINK_JOBS=2", args)

    def test_jobs_fit_in_memory_and_cpus(self):
        self.assertGreaterEqual(bt.default_compile_jobs(), 1)
        self.assertLessEqual(bt.default_compile_jobs(), os.cpu_count())
        self.assertLessEqual(bt.default_link_jobs(), bt.default_compile_jobs())

    def test_compiler_and_linker_only_when_given(self):
        self.assertFalse(any("CMAKE_C_COMPILER" in a for a in self.args()))
        args = self.args(cc="clang", cxx="clang++", linker="lld")
        self.assertIn("-DCMAKE_C_COMPILER=clang", args)
        self.assertIn("-DCMAKE_CXX_COMPILER=clang++", args)
        self.assertIn("-DLLVM_USE_LINKER=lld", args)

    def test_metadata_flags_leave_out_the_install_prefix(self):
        flags = bt.configure_flags(self.args())
        self.assertTrue(all(f.startswith("-D") for f in flags))
        self.assertFalse(any("CMAKE_INSTALL_PREFIX" in f for f in flags))


class StepsTest(unittest.TestCase):
    def test_unknown_step_is_an_error(self):
        with self.assertRaises(SystemExit):
            bt.parse_args(["--steps", "fetch,bogus"])

    def test_steps_keep_their_order(self):
        self.assertEqual(bt.parse_args(["--steps", "configure,build"]).steps, ["configure", "build"])


class FetchTest(unittest.TestCase):
    def test_a_verified_download_is_reused(self):
        with tempfile.TemporaryDirectory() as d:
            data = b"source"
            pin = bt.Pin(**{**PIN.__dict__, "sha256": hashlib.sha256(data).hexdigest()})
            (Path(d) / pin.tarball).write_bytes(data)
            self.assertEqual(bt.fetch(pin, Path(d)), Path(d) / pin.tarball)


class FinishTest(unittest.TestCase):
    def test_writes_metadata_and_licenses(self):
        with tempfile.TemporaryDirectory() as d:
            source, prefix = Path(d) / "src", Path(d) / "prefix"
            (source / "llvm" / "lib" / "Support" / "BLAKE3").mkdir(parents=True)
            (source / "llvm" / "LICENSE.TXT").write_text("llvm")
            (source / "llvm" / "lib" / "Support" / "BLAKE3" / "LICENSE").write_text("b3")
            (source / "llvm" / "test").mkdir()
            (source / "llvm" / "test" / "LICENSE").write_text("not shipped")
            prefix.mkdir()
            bt.finish(PIN, source, prefix, ["cmake", "-DFOO=1", "-DCMAKE_INSTALL_PREFIX=/p"])

            meta = json.loads((prefix / "yam-toolchain.json").read_text())
            self.assertEqual(meta["name"], "llvm-23.1.6-1")
            self.assertEqual(meta["source"]["tag"], "llvmorg-23.1.6")
            self.assertEqual(meta["cmake"], ["-DFOO=1"])
            licenses = prefix / "licenses"
            self.assertTrue((licenses / "llvm" / "LICENSE.TXT").exists())
            self.assertTrue((licenses / "llvm/lib/Support/BLAKE3/LICENSE").exists())
            self.assertFalse((licenses / "llvm" / "test").exists())


if __name__ == "__main__":
    unittest.main()
