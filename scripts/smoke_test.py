#!/usr/bin/env python3
"""Smoke-test a packaged toolchain and the host's runtimes built from its recipe (#5).

Starts from the tarball that would be published: unpacks it, builds the host triplet's
runtimes from the recipe and sources inside, then checks that:

* the `std` module's manifest resolves to files that exist
* an `import std` program builds and runs, using no libstdc++ and no libgcc
* a static library builds with the toolchain's `llvm-ar`, and links
* `clangd` starts, reports no errors in a valid file, and answers a request

The toolchain's tools run with nothing on PATH, so they can't fall back to a compiler
or linker of the host's. The host still provides the C library and its headers.

Run with: python3 scripts/smoke_test.py work/dist/<toolchain>-<host>.tar.zst
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import runtimes
from build_toolchain import HOST_TRIPLETS, host

STD = "-std=c++23"
CLANGD_TIMEOUT = 60

# Uses containers, algorithms, formatting, exceptions (libc++abi and libunwind) and
# threads, so more than the module's interface has to work.
IMPORT_STD_PROGRAM = """\
import std;

int main() {
    std::vector<int> values{3, 1, 2};
    std::ranges::sort(values);
    int sum = 0;
    std::thread([&] { sum = std::accumulate(values.begin(), values.end(), 0); }).join();
    try {
        throw std::runtime_error("caught");
    } catch (const std::exception& error) {
        std::println("{} {} {}", values, sum, error.what());
    }
}
"""
IMPORT_STD_OUTPUT = "[1, 2, 3] 6 caught\n"

LIBRARY = """\
#include <string>

std::string greet(const std::string& name) { return "hello " + name; }
"""
LIBRARY_PROGRAM = """\
#include <iostream>
#include <string>

std::string greet(const std::string& name);

int main() { std::cout << greet("archive") << '\\n'; }
"""

CLANGD_FILE = """\
#include <vector>

int answer_to_everything(const std::vector<int>& values);
int use() { return answer_to_everything({42}); }
"""


class CheckFailed(Exception):
    """A check's explanation of what went wrong."""


@dataclass(frozen=True)
class Installed:
    """An unpacked toolchain and the host triplet's runtimes built from it."""

    toolchain: Path
    triplet_dir: Path
    use: dict
    scratch: Path

    def tool(self, name: str) -> str:
        return str(self.toolchain / "bin" / name)

    def flags(self, kind: str) -> list[str]:
        """The recipe's `compile` or `link` flags for this installed triplet."""
        return [runtimes.expand(f, {"out": self.triplet_dir}) for f in self.use[kind]]

    @property
    def manifest(self) -> Path:
        return Path(runtimes.expand(self.use["modules"], {"out": self.triplet_dir}))

    @property
    def env(self) -> dict[str, str]:
        # A directory that doesn't exist: an empty PATH can mean the current one.
        return {"PATH": str(self.scratch / "no-path"), "HOME": str(self.scratch), "LC_ALL": "C.UTF-8"}

    def run(self, args: list[str], cwd: Path) -> str:
        """Run a command with nothing of the host's on PATH, returning its stdout."""
        try:
            done = subprocess.run(
                args, cwd=cwd, env=self.env, capture_output=True, text=True, timeout=300
            )
        except subprocess.TimeoutExpired as error:
            raise CheckFailed(f"timed out: {' '.join(args)}") from error
        except OSError as error:
            raise CheckFailed(f"couldn't run {args[0]}: {error}") from error
        if done.returncode != 0:
            raise CheckFailed(f"exit status {done.returncode}: {' '.join(args)}\n{done.stderr}")
        return done.stdout


def unpack(tarball: Path, dest: Path) -> Path:
    """Unpack a toolchain tarball, returning the one directory it holds."""
    dest.mkdir(parents=True)
    subprocess.run(["tar", "--zstd", "-xf", str(tarball), "-C", str(dest)], check=True)
    entries = list(dest.iterdir())
    if len(entries) != 1 or not entries[0].is_dir():
        names = ", ".join(sorted(e.name for e in entries)) or "nothing"
        raise CheckFailed(f"{tarball.name} should hold one directory, but holds {names}")
    return entries[0]


def install(toolchain: Path, scratch: Path, *, jobs: int | None) -> Installed:
    """Build the host triplet's runtimes from what the toolchain ships."""
    triplet, _ = HOST_TRIPLETS[host()]
    recipes = toolchain / "src" / "recipes"
    recipe = json.loads((recipes / f"{triplet}.json").read_text())
    out = scratch / "targets" / triplet
    runtimes.build_from_recipe(
        recipe,
        {
            "toolchain": toolchain,
            "src": toolchain / "src" / "runtimes",
            "recipe": recipes / triplet,
            "out": out,
            "obj": scratch / "obj",
        },
        jobs=jobs,
    )
    return Installed(toolchain, out, recipe["use"], scratch)


def module_source(manifest: Path, name: str) -> tuple[Path, list[Path]]:
    """A standard module's source file and its include directories, from
    libc++.modules.json. Its paths are relative to the manifest."""
    if not manifest.is_file():
        raise CheckFailed(f"{manifest} doesn't exist")
    for module in json.loads(manifest.read_text())["modules"]:
        if module["logical-name"] != name:
            continue
        local = module.get("local-arguments", {})
        source = manifest.parent / module["source-path"]
        includes = [manifest.parent / d for d in local.get("system-include-directories", [])]
        if not source.is_file():
            raise CheckFailed(f"{manifest.name} names {source}, which doesn't exist")
        for include in includes:
            if not include.is_dir():
                raise CheckFailed(f"{manifest.name} names {include}, which doesn't exist")
        return source.resolve(), [i.resolve() for i in includes]
    raise CheckFailed(f"{manifest.name} has no module `{name}`")


def check_manifest(tc: Installed, work: Path) -> None:
    for name in ("std", "std.compat"):
        module_source(tc.manifest, name)


def check_import_std(tc: Installed, work: Path) -> None:
    source, includes = module_source(tc.manifest, "std")
    compile_ = [tc.tool("clang++"), STD, *tc.flags("compile")]
    pcm, std_object, program = work / "std.pcm", work / "std.o", work / "program"
    tc.run(
        [*compile_, "-Wno-reserved-module-identifier", *(f"-isystem{i}" for i in includes),
         "--precompile", str(source), "-o", str(pcm)],
        work,
    )
    tc.run([*compile_, "-c", str(pcm), "-o", str(std_object)], work)
    (work / "main.cpp").write_text(IMPORT_STD_PROGRAM)
    tc.run([*compile_, f"-fmodule-file=std={pcm}", "-c", "main.cpp", "-o", "main.o"], work)
    link(tc, work, ["main.o", str(std_object)], program)
    expect_output(tc.run([str(program)], work), IMPORT_STD_OUTPUT)
    check_libraries(program)


def check_static_library(tc: Installed, work: Path) -> None:
    (work / "greet.cpp").write_text(LIBRARY)
    (work / "main.cpp").write_text(LIBRARY_PROGRAM)
    for name in ("greet", "main"):
        tc.run(
            [tc.tool("clang++"), STD, *tc.flags("compile"), "-c", f"{name}.cpp", "-o", f"{name}.o"],
            work,
        )
    tc.run([tc.tool("llvm-ar"), "rcs", "libgreet.a", "greet.o"], work)
    link(tc, work, ["main.o", "libgreet.a"], work / "program")
    expect_output(tc.run([str(work / "program")], work), "hello archive\n")


def link(tc: Installed, work: Path, inputs: list[str], output: Path) -> None:
    tc.run([tc.tool("clang++"), *inputs, *tc.flags("link"), "-o", str(output)], work)


def expect_output(actual: str, expected: str) -> None:
    if actual != expected:
        raise CheckFailed(f"the program printed {actual!r}, not {expected!r}")


def check_libraries(program: Path) -> None:
    """The program mustn't need the host compiler's runtime libraries."""
    needed = subprocess.run(["ldd", str(program)], check=True, capture_output=True, text=True).stdout
    for library in ("libstdc++", "libgcc_s", "libc++", "libunwind"):
        if library in needed:
            raise CheckFailed(f"the program needs {library} at run time:\n{needed}")


def lsp_message(payload: dict) -> bytes:
    body = json.dumps({"jsonrpc": "2.0", **payload}).encode()
    return b"Content-Length: %d\r\n\r\n%s" % (len(body), body)


def read_lsp_message(stream: BinaryIO) -> dict | None:
    """The next message, or None once the stream has ended."""
    length = None
    while True:
        line = stream.readline()
        if not line:
            return None
        if line == b"\r\n":
            break
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value)
    if length is None:
        raise CheckFailed("clangd sent a message with no Content-Length")
    return json.loads(stream.read(length))


def check_clangd(tc: Installed, work: Path) -> None:
    """Open a file with a compile database, as an editor would. It must have no
    errors, so clangd found libc++'s headers, and a hover must name the function."""
    file = work / "main.cpp"
    file.write_text(CLANGD_FILE)
    arguments = [tc.tool("clang++"), STD, *tc.flags("compile"), "-c", str(file)]
    database = [{"directory": str(work), "file": str(file), "arguments": arguments}]
    (work / "compile_commands.json").write_text(json.dumps(database))
    line = CLANGD_FILE.splitlines()[3]
    position = {"line": 3, "character": line.index("answer_to_everything")}
    document = {"uri": file.as_uri()}

    log = work / "clangd.log"
    with log.open("wb") as stderr:
        try:
            server = subprocess.Popen(
                [tc.tool("clangd"), f"--compile-commands-dir={work}", "--background-index=false"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, cwd=work, env=tc.env,
            )
        except OSError as error:
            raise CheckFailed(f"couldn't run clangd: {error}") from error
        timer = threading.Timer(CLANGD_TIMEOUT, server.kill)
        timer.start()
        try:
            diagnostics, hover = ask_clangd(server, work, document, position)
        except (BrokenPipeError, EOFError) as error:
            raise CheckFailed(
                f"clangd stopped, or didn't answer within {CLANGD_TIMEOUT} s:\n"
                + log.read_text(errors="replace")[-2000:]
            ) from error
        finally:
            timer.cancel()
            server.kill()
            server.communicate()
    if diagnostics:
        messages = "\n".join(d["message"] for d in diagnostics)
        raise CheckFailed(f"clangd reports problems in a valid file:\n{messages}")
    if "answer_to_everything" not in json.dumps(hover):
        raise CheckFailed(f"clangd's hover doesn't name the function: {hover}")


def ask_clangd(
    server: subprocess.Popen, root: Path, document: dict, position: dict
) -> tuple[list[dict], dict | None]:
    """The document's diagnostics, and the hover at `position`."""
    def send(payload: dict) -> None:
        server.stdin.write(lsp_message(payload))
        server.stdin.flush()

    def wait_for(wanted: Callable[[dict], bool]) -> dict:
        while (message := read_lsp_message(server.stdout)) is not None:
            if wanted(message):
                return message
        raise EOFError

    send({"id": 1, "method": "initialize",
          "params": {"processId": None, "rootUri": root.as_uri(), "capabilities": {}}})
    wait_for(lambda m: m.get("id") == 1 and "result" in m)
    send({"method": "initialized", "params": {}})
    text = {"languageId": "cpp", "version": 1, "text": CLANGD_FILE}
    send({"method": "textDocument/didOpen", "params": {"textDocument": {**document, **text}}})
    published = wait_for(lambda m: m.get("method") == "textDocument/publishDiagnostics")
    send({"id": 2, "method": "textDocument/hover",
          "params": {"textDocument": document, "position": position}})
    answer = wait_for(lambda m: m.get("id") == 2)
    if "error" in answer:
        raise CheckFailed(f"clangd answered the hover with an error: {answer['error']}")
    return published["params"]["diagnostics"], answer["result"]


CHECKS: tuple[tuple[str, Callable[[Installed, Path], None]], ...] = (
    ("libc++.modules.json resolves", check_manifest),
    ("an `import std` program builds and runs", check_import_std),
    ("a static library builds with llvm-ar", check_static_library),
    ("clangd answers a request", check_clangd),
)


def smoke_test(tarball: Path, scratch: Path, *, jobs: int | None = None) -> int:
    """Run every check, even after one fails. Returns how many failed."""
    start = time.monotonic()
    toolchain = unpack(tarball, scratch / "toolchain")
    tc = install(toolchain, scratch, jobs=jobs)
    print(f"{toolchain.name}: unpacked, runtimes built ({time.monotonic() - start:.1f} s)", flush=True)
    failed = 0
    for number, (name, check) in enumerate(CHECKS):
        work = scratch / f"check-{number}"
        work.mkdir()
        start = time.monotonic()
        try:
            check(tc, work)
        except CheckFailed as error:
            failed += 1
            print(f"FAILED: {name}\n{error}", flush=True)
        else:
            print(f"ok: {name} ({time.monotonic() - start:.1f} s)", flush=True)
    return failed


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("tarball", type=Path, help="the packaged toolchain (.tar.zst)")
    parser.add_argument("-j", "--jobs", type=int, help="parallel compiles (default: one per CPU)")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="yam-smoke-") as scratch:
        try:
            failed = smoke_test(args.tarball.resolve(), Path(scratch).resolve(), jobs=args.jobs)
        except CheckFailed as error:
            print(f"FAILED: {error}")
            return 1
    if failed:
        print(f"{failed} of {len(CHECKS)} checks failed")
        return 1
    print(f"all {len(CHECKS)} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
