"""Tests for scripts/runtimes.py that don't run CMake or a compiler.

Run with: python3 -m unittest discover -s tests
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import runtimes as rt  # noqa: E402

SRC = Path("/w/src/llvm-project")
BUILD = Path("/w/runtimes/build/libcxx")
PATHS = rt.PathMap(
    [
        (SRC, "${src}"),
        (Path("/w/install/tc"), "${toolchain}"),
        (BUILD / "include/c++/v1", "${out}/libcxx/include/c++/v1"),
        (BUILD, "${obj}/libcxx"),
    ]
)


class PathMapTest(unittest.TestCase):
    def test_nested_roots_win(self):
        self.assertEqual(
            PATHS.path(f"{BUILD}/include/c++/v1/vector"), "${out}/libcxx/include/c++/v1/vector"
        )
        self.assertEqual(PATHS.path(f"{BUILD}/lib/libc++.a"), "${obj}/libcxx/lib/libc++.a")

    def test_paths_are_normalized_first(self):
        self.assertEqual(PATHS.path(f"{SRC}/cmake/Modules/../../libc"), "${src}/libc")

    def test_unrelated_paths_are_left_alone(self):
        self.assertEqual(PATHS.path("/usr/include"), "/usr/include")

    def test_flags_with_paths(self):
        self.assertEqual(PATHS.arg(f"-I{SRC}/libcxx/src"), "-I${src}/libcxx/src")
        self.assertEqual(PATHS.arg("-resource-dir=/w/install/tc/lib"), "-resource-dir=${toolchain}/lib")
        self.assertEqual(
            PATHS.arg(f"-fdebug-prefix-map={BUILD}/include/c++/v1={SRC}/libcxx/include"),
            "-fdebug-prefix-map=${out}/libcxx/include/c++/v1=${src}/libcxx/include",
        )
        self.assertEqual(PATHS.arg("-O3"), "-O3")


class RecipeFlagsTest(unittest.TestCase):
    def test_drops_what_yam_supplies(self):
        command = [
            "/w/install/tc/bin/clang++",
            "--target=x86_64-unknown-linux-gnu",
            "-fdiagnostics-color",
            "-MD",
            "-MT",
            "a.o",
            "-MF",
            "a.o.d",
            "-isystem",
            f"{SRC}/libc",
            "-O3",
            "-o",
            "a.o",
            "-c",
            f"{SRC}/libcxx/src/a.cpp",
        ]
        self.assertEqual(
            rt.recipe_flags(command, PATHS),
            ["--target=x86_64-unknown-linux-gnu", "-isystem", "${src}/libc", "-O3"],
        )

    def test_rejects_a_leftover_absolute_path(self):
        with self.assertRaises(ValueError):
            rt.recipe_flags(["clang", "-I/home/someone/include", "-c", "x.c", "-o", "x.o"], PATHS)


class NinjaTest(unittest.TestCase):
    QUERY = """lib/libc++.a:
  input: CXX_STATIC_LIBRARY_LINKER__cxx_static_Release
    libcxx/src/CMakeFiles/cxx_static.dir/algorithm.cpp.o
    libcxx/src/CMakeFiles/cxx_static.dir/any.cpp.o
    | libcxx/generate-headers
  outputs:
    install
"""

    def test_archive_members_in_order_without_order_only_inputs(self):
        with mock.patch.object(rt, "ninja_output", return_value=self.QUERY):
            self.assertEqual(
                rt.archive_members(BUILD, "lib/libc++.a"),
                [
                    "libcxx/src/CMakeFiles/cxx_static.dir/algorithm.cpp.o",
                    "libcxx/src/CMakeFiles/cxx_static.dir/any.cpp.o",
                ],
            )

    def test_compile_command_drops_the_cd(self):
        command = "cd /w/b/lib && /tc/bin/clang -O2 -o /w/b/crtbegin.o -c /w/src/crtbegin.c\n"
        with mock.patch.object(rt, "ninja_output", return_value=command):
            self.assertEqual(
                rt.compile_command(BUILD, "crtbegin.o"),
                ["/tc/bin/clang", "-O2", "-o", "/w/b/crtbegin.o", "-c", "/w/src/crtbegin.c"],
            )

    def test_a_non_compile_is_an_error(self):
        with mock.patch.object(rt, "ninja_output", return_value="/usr/bin/cmake -E copy a b\n"):
            with self.assertRaises(ValueError):
                rt.compile_command(BUILD, "a")


class ExpandTest(unittest.TestCase):
    def test_variables(self):
        variables = {"src": Path("/s"), "out": Path("/o")}
        self.assertEqual(rt.expand("${src}/a:${out}/b", variables), "/s/a:/o/b")
        with self.assertRaises(ValueError):
            rt.expand("${obj}/a", variables)


class UsageTest(unittest.TestCase):
    def test_programs_use_the_triplets_resource_dir_and_libcxx(self):
        use = rt.usage("x86_64-unknown-linux-gnu")
        self.assertIn("-resource-dir=${out}/compiler-rt", use["compile"])
        self.assertIn("-resource-dir=${out}/compiler-rt", use["link"])
        self.assertIn("--rtlib=compiler-rt", use["link"])
        self.assertIn("--unwindlib=libunwind", use["link"])
        self.assertEqual(use["modules"], "${out}/libcxx/lib/libc++.modules.json")


class ShipSourcesTest(unittest.TestCase):
    def test_keeps_paths_under_llvm_project(self):
        with tempfile.TemporaryDirectory() as d:
            source, dest = Path(d) / "llvm-project", Path(d) / "runtimes"
            (source / "libcxx" / "src").mkdir(parents=True)
            (source / "libcxx" / "src" / "a.cpp").write_text("a")
            count = rt.ship_sources(source, {source / "libcxx" / "src" / "a.cpp"}, dest)
            self.assertEqual(count, 1)
            self.assertEqual((dest / "libcxx" / "src" / "a.cpp").read_text(), "a")


if __name__ == "__main__":
    unittest.main()
