"""Tests for scripts/build_toolchain.py that don't build LLVM or glibc.

Run with: python3 -m unittest discover -s tests
"""

import hashlib
import json
import os
import struct
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import build_toolchain as bt  # noqa: E402

PIN = bt.Pin(
    family="llvm",
    build=1,
    version="23.1.6",
    tag="llvmorg-23.1.6",
    commit="0" * 40,
    commit_date=datetime(2026, 11, 16, tzinfo=timezone.utc),
    llvm=bt.Download("https://example.invalid/llvm-project-23.1.6.src.tar.xz", "a" * 64),
    glibc_version="2.44",
    glibc=bt.Download("https://example.invalid/glibc-2.44.tar.xz", "b" * 64),
)

PIN_TOML = """\
[toolchain]
family = "llvm"
build = 1
[llvm]
version = "23.1.6"
tag = "{tag}"
commit = "x"
commit_date = 2026-11-16T12:46:15Z
url = "u/llvm-project-23.1.6.src.tar.xz"
sha256 = "s"
[glibc]
version = "2.44"
url = "u/{glibc}"
sha256 = "s"
"""


def elf(path: Path, *, interpreter: bool) -> Path:
    """A minimal 64-bit ELF file with one program header: PT_INTERP or PT_LOAD."""
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<Q", header, 0x20, 64)  # e_phoff
    struct.pack_into("<HH", header, 0x36, 56, 1)  # e_phentsize, e_phnum
    program_header = bytearray(56)
    struct.pack_into("<I", program_header, 0, 3 if interpreter else 1)
    path.write_bytes(bytes(header + program_header))
    return path


class PinTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual(PIN.name, "llvm-23.1.6-1")
        self.assertEqual(PIN.llvm.tarball, "llvm-project-23.1.6.src.tar.xz")
        self.assertEqual(PIN.glibc_dir_name, "glibc-2.44")

    def test_repo_pin_loads_and_is_consistent(self):
        pin = bt.load_pin()
        self.assertEqual(pin.family, "llvm")
        self.assertEqual(pin.tag, f"llvmorg-{pin.version}")
        self.assertTrue(pin.llvm.url.endswith(f"/{pin.tag}/{pin.llvm.tarball}"))
        self.assertEqual(len(pin.llvm.sha256), 64)
        self.assertEqual(len(pin.commit), 40)
        self.assertEqual(pin.glibc.tarball, f"glibc-{pin.glibc_version}.tar.xz")
        self.assertEqual(len(pin.glibc.sha256), 64)

    def load(self, **kw):
        values = {"tag": "llvmorg-23.1.6", "glibc": "glibc-2.44.tar.xz", **kw}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "toolchain.toml"
            path.write_text(PIN_TOML.format(**values))
            return bt.load_pin(path)

    def test_rejects_a_tag_that_doesnt_match_the_version(self):
        self.assertEqual(self.load().glibc_version, "2.44")
        with self.assertRaises(ValueError):
            self.load(tag="llvmorg-23.1.5")

    def test_rejects_a_glibc_url_that_doesnt_match_the_version(self):
        with self.assertRaises(ValueError):
            self.load(glibc="glibc-2.43.tar.xz")


class CmakeArgsTest(unittest.TestCase):
    def args(self, **kw):
        defaults = dict(
            sysroot=Path("/w/sysroot"),
            gcc_install_dir=Path("/gcc/13"),
            cc="clang",
            cxx="clang++",
            linker=None,
            compile_jobs=3,
            link_jobs=2,
        )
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
        self.assertIn("-DLLVM_PARALLEL_LINK_JOBS=2", args)
        self.assertIn(f"-DLLVM_FORCE_VC_REVISION={PIN.commit}", args)
        self.assertIn("-DLLVM_FORCE_VC_REPOSITORY=https://github.com/llvm/llvm-project.git", args)

    def test_tools_link_statically_against_the_sysroot(self):
        args = self.args()
        self.assertIn("-DLLVM_BUILD_STATIC=ON", args)
        self.assertIn("-DCMAKE_EXE_LINKER_FLAGS=-static", args)
        flags = "--sysroot=/w/sysroot --gcc-install-dir=/gcc/13"
        self.assertIn(f"-DCMAKE_C_FLAGS={flags}", args)
        self.assertIn(f"-DCMAKE_CXX_FLAGS={flags}", args)
        self.assertIn("-DCMAKE_C_COMPILER=clang", args)
        self.assertIn("-DCMAKE_CXX_COMPILER=clang++", args)

    def test_linker_only_when_given(self):
        self.assertFalse(any("LLVM_USE_LINKER" in a for a in self.args()))
        self.assertIn("-DLLVM_USE_LINKER=lld", self.args(linker="lld"))

    def test_jobs_fit_in_memory_and_cpus(self):
        self.assertGreaterEqual(bt.default_compile_jobs(), 1)
        self.assertLessEqual(bt.default_compile_jobs(), os.cpu_count())
        self.assertLessEqual(bt.default_link_jobs(), bt.default_compile_jobs())

    def test_metadata_flags_leave_out_machine_paths(self):
        flags = bt.configure_flags(self.args(), Path("/w"))
        self.assertTrue(all(f.startswith("-D") for f in flags))
        self.assertFalse(any("CMAKE_INSTALL_PREFIX" in f for f in flags))
        self.assertFalse(any("PARALLEL" in f for f in flags))
        self.assertIn("-DCMAKE_C_FLAGS=--sysroot=<work>/sysroot --gcc-install-dir=/gcc/13", flags)


class StepsTest(unittest.TestCase):
    def test_unknown_step_is_an_error(self):
        with self.assertRaises(SystemExit):
            bt.parse_args(["--steps", "fetch,bogus"])

    def test_steps_keep_their_order(self):
        self.assertEqual(
            bt.parse_args(["--steps", "sysroot,configure"]).steps, ["sysroot", "configure"]
        )

    def test_runtimes_come_after_the_build_and_packaging_last(self):
        self.assertEqual(bt.STEPS[-4:], ("build", "runtimes", "finish", "package"))


class FetchTest(unittest.TestCase):
    def test_a_verified_download_is_reused(self):
        with tempfile.TemporaryDirectory() as d:
            data = b"source"
            sha = hashlib.sha256(data).hexdigest()
            download = bt.Download("https://example.invalid/x.tar.xz", sha)
            (Path(d) / download.tarball).write_bytes(data)
            self.assertEqual(bt.fetch(download, Path(d)), Path(d) / download.tarball)


class SysrootTest(unittest.TestCase):
    def test_kernel_version_from_version_h(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "linux").mkdir()
            (Path(d) / "linux" / "version.h").write_text("#define LINUX_VERSION_CODE 395276\n")
            self.assertEqual(bt.kernel_version(Path(d)), "6.8.12")

    def test_kernel_headers_find_multiarch_asm(self):
        with tempfile.TemporaryDirectory() as d:
            headers, include = Path(d) / "h", Path(d) / "i"
            for sub in ("linux", "asm-generic", f"{bt.platform.machine()}-linux-gnu/asm"):
                (headers / sub).mkdir(parents=True)
                (headers / sub / "x.h").write_text("")
            bt.install_kernel_headers(headers, include)
            self.assertTrue((include / "asm" / "x.h").exists())


class StaticCheckTest(unittest.TestCase):
    def test_detects_a_dynamic_loader(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(bt.has_interpreter(elf(Path(d) / "dyn", interpreter=True)))
            self.assertFalse(bt.has_interpreter(elf(Path(d) / "static", interpreter=False)))

    def test_every_tool_must_be_static(self):
        with tempfile.TemporaryDirectory() as d:
            bin_dir = Path(d)
            elf(bin_dir / "clang-23", interpreter=False)
            (bin_dir / "clang").symlink_to("clang-23")
            self.assertEqual(bt.check_static(bin_dir), ["clang-23"])
            elf(bin_dir / "lld", interpreter=True)
            with self.assertRaises(SystemExit):
                bt.check_static(bin_dir)


class FinishTest(unittest.TestCase):
    def test_writes_metadata_licenses_and_glibc_source(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            source, prefix, glibc = d / "src", d / "prefix", d / "glibc-2.44"
            (source / "llvm" / "lib" / "Support" / "BLAKE3").mkdir(parents=True)
            (source / "llvm" / "LICENSE.TXT").write_text("llvm")
            (source / "llvm" / "lib" / "Support" / "BLAKE3" / "LICENSE").write_text("b3")
            (source / "llvm" / "test").mkdir()
            (source / "llvm" / "test" / "LICENSE").write_text("not shipped")
            glibc.mkdir()
            for name in bt.GLIBC_LICENSE_FILES:
                (glibc / name).write_text(name)
            tarball = d / "glibc-2.44.tar.xz"
            tarball.write_bytes(b"tar")
            (prefix / "bin").mkdir(parents=True)
            elf(prefix / "bin" / "clang-23", interpreter=False)

            bt.finish(
                PIN,
                source,
                prefix,
                ["cmake", "-DFOO=1", "-DCMAKE_INSTALL_PREFIX=/p"],
                glibc_source=glibc,
                glibc_tarball=tarball,
                kernel_headers="6.8.12",
                work=d,
                build_tools={"cc": "clang 23"},
                targets=[{"triplet": "x86_64-linux-gnu"}],
            )

            meta = json.loads((prefix / "yam-toolchain.json").read_text())
            self.assertEqual(meta["name"], "llvm-23.1.6-1")
            self.assertEqual(meta["source"]["tag"], "llvmorg-23.1.6")
            self.assertEqual(meta["cmake"], ["-DFOO=1"])
            self.assertEqual(meta["host_libc"]["version"], "2.44")
            self.assertEqual(meta["host_libc"]["linking"], "static")
            self.assertEqual(meta["tools"], ["clang-23"])
            self.assertEqual(meta["targets"], [{"triplet": "x86_64-linux-gnu"}])
            licenses = prefix / "licenses"
            self.assertTrue((licenses / "llvm" / "LICENSE.TXT").exists())
            self.assertTrue((licenses / "llvm/lib/Support/BLAKE3/LICENSE").exists())
            self.assertFalse((licenses / "llvm" / "test").exists())
            self.assertTrue((licenses / "glibc" / "COPYING.LIB").exists())
            notice = (licenses / "glibc" / "NOTICE").read_text()
            self.assertIn("src/glibc/glibc-2.44.tar.xz", notice)
            shipped = prefix / "src" / "glibc" / "glibc-2.44.tar.xz"
            self.assertEqual(shipped.read_bytes(), b"tar")


    def test_metadata_leaves_out_build_times(self):
        summary = {"triplet": "x86_64-linux-gnu", "compiles": 282, "seconds": {"recipe": 1.4}}
        self.assertEqual(
            bt.recorded_target(summary), {"triplet": "x86_64-linux-gnu", "compiles": 282}
        )


class PackageTest(unittest.TestCase):
    def test_sizes_per_part(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "llvm-23.1.6-1"
            (prefix / "bin").mkdir(parents=True)
            (prefix / "bin" / "clang-23").write_bytes(b"x" * 10)
            (prefix / "bin" / "clang").symlink_to("clang-23")
            (prefix / "src" / "glibc").mkdir(parents=True)
            (prefix / "src" / "glibc" / "g.tar.xz").write_bytes(b"x" * 3)
            (prefix / "yam-toolchain.json").write_text("{}")
            self.assertEqual(
                bt.size_report(prefix),
                {"bin/clang-23": 10, "src/glibc": 3, "yam-toolchain.json": 2},
            )

    @unittest.skipUnless(bt.shutil.which("zstd") and bt.shutil.which("tar"), "needs tar and zstd")
    def test_tarball_unpacks_to_the_toolchain_name(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "install" / PIN.name
            (prefix / "bin").mkdir(parents=True)
            (prefix / "bin" / "clang-23").write_bytes(b"x")
            report = bt.package(PIN, prefix, Path(d) / "dist", level=1)
            tarball = Path(d) / "dist" / report["tarball"]
            listing = bt.subprocess.run(
                ["tar", "--zstd", "-tf", str(tarball)], capture_output=True, text=True, check=True
            ).stdout.split()
            self.assertIn(f"{PIN.name}/bin/clang-23", listing)
            self.assertEqual(report["sha256"], bt.sha256_of(tarball))

    @unittest.skipUnless(bt.shutil.which("zstd") and bt.shutil.which("tar"), "needs tar and zstd")
    def test_the_same_files_give_the_same_tarball(self):
        with tempfile.TemporaryDirectory() as d:
            digests = []
            # Two installs that differ in the order files were made, their dates and
            # the umask, but not in their contents.
            for i, names in enumerate((("a", "b"), ("b", "a"))):
                prefix = Path(d) / str(i) / PIN.name
                (prefix / "bin").mkdir(parents=True)
                for name in names:
                    path = prefix / "bin" / name
                    path.write_text(name)
                    path.chmod(0o755 if i else 0o775)
                    os.utime(path, (1_000_000 * (i + 1),) * 2)
                (prefix / "bin").chmod(0o755 if i else 0o775)
                digests.append(bt.package(PIN, prefix, Path(d) / f"dist{i}", level=1)["sha256"])
            self.assertEqual(digests[0], digests[1])


if __name__ == "__main__":
    unittest.main()
