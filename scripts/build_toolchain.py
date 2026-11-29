#!/usr/bin/env python3
"""Build a single-stage LLVM toolchain for yam (toolchains#1).

Reads the pinned release from toolchain.toml, then runs these steps in order:

    fetch      download the source tarball and verify its SHA-256
    extract    unpack it under the work directory
    configure  CMake + Ninja, single-stage, with the host's compiler
    build      build and install only the distribution components, stripped
    finish     copy license notices and write yam-toolchain.json

Each step can be run on its own with --steps, and fetch/extract skip work that's
already done. The same script runs locally and in CI. It needs Python 3.11+, CMake,
Ninja and a C/C++ compiler, and uses only the standard library.

Every tool is run directly with an argument list, never through a shell.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIN_FILE = ROOT / "toolchain.toml"

STEPS = ("fetch", "extract", "configure", "build", "finish")

# What the toolchain installs (LLVM_DISTRIBUTION_COMPONENTS). docs/architecture.md
# gives the reason for each.
DISTRIBUTION_COMPONENTS = (
    "clang",
    "clang-resource-headers",
    "lld",
    "clang-scan-deps",
    "llvm-ar",
    "llvm-ranlib",
    "clangd",
)

# The LLVM projects whose sources go into the components above. Their license files
# are copied into the toolchain.
PROJECTS = ("clang", "lld", "clang-tools-extra")
LICENSED_TREES = ("llvm", "clang", "lld", "clang-tools-extra", "third-party")

# Every Tier 1 and Tier 2 architecture (docs/platforms.md), so one host toolchain
# can build for all of them.
TARGETS_TO_BUILD = ("X86", "AArch64", "RISCV")

UPSTREAM_REPOSITORY = "https://github.com/llvm/llvm-project.git"


@dataclass(frozen=True)
class Pin:
    """The release to build, from toolchain.toml."""

    family: str
    build: int
    version: str
    tag: str
    commit: str
    url: str
    sha256: str

    @property
    def name(self) -> str:
        """The toolchain's full name, `<family>-<version>-<build>`."""
        return f"{self.family}-{self.version}-{self.build}"

    @property
    def tarball(self) -> str:
        return self.url.rsplit("/", 1)[-1]

    @property
    def source_dir_name(self) -> str:
        return f"llvm-project-{self.version}.src"


def load_pin(path: Path = PIN_FILE) -> Pin:
    with path.open("rb") as f:
        data = tomllib.load(f)
    toolchain, llvm = data["toolchain"], data["llvm"]
    pin = Pin(
        family=toolchain["family"],
        build=int(toolchain["build"]),
        version=llvm["version"],
        tag=llvm["tag"],
        commit=llvm["commit"],
        url=llvm["url"],
        sha256=llvm["sha256"].lower(),
    )
    if pin.build < 1:
        raise ValueError(f"{path}: build must be 1 or more, not {pin.build}")
    if pin.tag != f"llvmorg-{pin.version}":
        raise ValueError(f"{path}: tag {pin.tag} doesn't match version {pin.version}")
    return pin


def host() -> str:
    """The host platform as `<arch>-<os>`, e.g. x86_64-linux."""
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    return f"{arch}-{platform.system().lower()}"


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def jobs_for_memory(gib_per_job: int, fallback: int = 2) -> int:
    """How many jobs of `gib_per_job` GiB each fit in memory, at least one and at most
    one per CPU."""
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return fallback
    cpus = os.cpu_count() or 1
    return max(1, min(cpus, (pages * page_size) // (gib_per_job << 30)))


def default_compile_jobs() -> int:
    """Parallel compiles: about one per 2 GiB. With GCC, some LLVM sources need over
    2 GiB each; 12 compiles on 11 GiB ran out of memory."""
    return jobs_for_memory(2)


def default_link_jobs() -> int:
    """Parallel links: about one per 4 GiB."""
    return jobs_for_memory(4)


def cmake_args(
    pin: Pin,
    source: Path,
    build: Path,
    prefix: Path,
    *,
    cc: str | None,
    cxx: str | None,
    linker: str | None,
    compile_jobs: int,
    link_jobs: int,
) -> list[str]:
    """The CMake configure command line. docs/architecture.md records the result."""
    args = [
        "cmake",
        "-G",
        "Ninja",
        "-S",
        str(source / "llvm"),
        "-B",
        str(build),
        "-DCMAKE_BUILD_TYPE=Release",
        f"-DCMAKE_INSTALL_PREFIX={prefix}",
        f"-DLLVM_ENABLE_PROJECTS={';'.join(PROJECTS)}",
        f"-DLLVM_TARGETS_TO_BUILD={';'.join(TARGETS_TO_BUILD)}",
        f"-DLLVM_DISTRIBUTION_COMPONENTS={';'.join(DISTRIBUTION_COMPONENTS)}",
        "-DLLVM_ENABLE_ASSERTIONS=OFF",
        "-DLLVM_INCLUDE_TESTS=OFF",
        "-DLLVM_INCLUDE_BENCHMARKS=OFF",
        "-DLLVM_INCLUDE_EXAMPLES=OFF",
        "-DLLVM_INCLUDE_DOCS=OFF",
        # No optional system libraries, so the tools need nothing beyond the C and
        # C++ runtime at run time (docs/architecture.md, "Host portability").
        "-DLLVM_ENABLE_ZLIB=OFF",
        "-DLLVM_ENABLE_ZSTD=OFF",
        "-DLLVM_ENABLE_LIBXML2=OFF",
        "-DLLVM_ENABLE_LIBEDIT=OFF",
        "-DLLVM_ENABLE_LIBPFM=OFF",
        "-DLLVM_ENABLE_Z3_SOLVER=OFF",
        # Stamp `clang --version` with the upstream commit. Left alone, LLVM's build
        # asks git, which finds whatever repository the sources sit in (this one).
        f"-DLLVM_FORCE_VC_REPOSITORY={UPSTREAM_REPOSITORY}",
        f"-DLLVM_FORCE_VC_REVISION={pin.commit}",
        f"-DLLVM_PARALLEL_COMPILE_JOBS={compile_jobs}",
        f"-DLLVM_PARALLEL_LINK_JOBS={link_jobs}",
    ]
    if cc:
        args.append(f"-DCMAKE_C_COMPILER={cc}")
    if cxx:
        args.append(f"-DCMAKE_CXX_COMPILER={cxx}")
    if linker:
        args.append(f"-DLLVM_USE_LINKER={linker}")
    return args


def run(args: list[str], **kwargs) -> None:
    print("+", " ".join(args), flush=True)
    subprocess.run(args, check=True, **kwargs)


def fetch(pin: Pin, downloads: Path) -> Path:
    downloads.mkdir(parents=True, exist_ok=True)
    tarball = downloads / pin.tarball
    if tarball.exists() and sha256_of(tarball) == pin.sha256:
        print(f"fetch: {tarball} is already downloaded and verified")
        return tarball
    partial = tarball.with_name(tarball.name + ".part")
    print(f"fetch: {pin.url}")
    with urllib.request.urlopen(pin.url) as response, partial.open("wb") as out:
        shutil.copyfileobj(response, out, 1 << 20)
    actual = sha256_of(partial)
    if actual != pin.sha256:
        partial.unlink()
        raise SystemExit(
            f"error: {pin.tarball} has SHA-256 {actual}, but toolchain.toml pins {pin.sha256}"
        )
    partial.replace(tarball)
    return tarball


def extract(pin: Pin, tarball: Path, sources: Path) -> Path:
    source = sources / pin.source_dir_name
    done = source / ".extracted"
    if done.exists():
        print(f"extract: {source} is already extracted")
        return source
    if source.exists():
        shutil.rmtree(source)
    sources.mkdir(parents=True, exist_ok=True)
    print(f"extract: {tarball} -> {sources}")
    with tarfile.open(tarball) as tar:
        tar.extractall(sources, filter="data")
    done.touch()
    return source


def finish(pin: Pin, source: Path, prefix: Path, configure: list[str]) -> None:
    copy_licenses(source, prefix / "licenses")
    metadata = {
        "name": pin.name,
        "family": pin.family,
        "version": pin.version,
        "build": pin.build,
        "host": host(),
        "source": {
            "tag": pin.tag,
            "commit": pin.commit,
            "url": pin.url,
            "sha256": pin.sha256,
        },
        "components": list(DISTRIBUTION_COMPONENTS),
        "cmake": configure_flags(configure),
    }
    path = prefix / "yam-toolchain.json"
    path.write_text(json.dumps(metadata, indent=2) + "\n")
    print(f"finish: wrote {path}")


def configure_flags(configure: list[str]) -> list[str]:
    """The -D flags of a configure command, without machine-specific paths."""
    return [
        arg
        for arg in configure
        if arg.startswith("-D") and not arg.startswith("-DCMAKE_INSTALL_PREFIX=")
    ]


def copy_licenses(source: Path, dest: Path) -> None:
    """Copy every license file from the trees the toolchain is built from.

    Each tree's top-level LICENSE.TXT, plus license files of code bundled inside its
    lib/ and include/ directories (and everything in third-party/), keeping their
    paths so a notice stays next to the code it covers.
    """
    if dest.exists():
        shutil.rmtree(dest)
    for tree in LICENSED_TREES:
        root = source / tree
        if not root.is_dir():
            continue
        candidates = list(root.glob("LICENSE*"))
        search = [root] if tree == "third-party" else [root / "lib", root / "include"]
        for base in search:
            if base.is_dir():
                candidates += [p for p in base.rglob("LICENSE*") if p.is_file()]
        for path in sorted(set(candidates)):
            target = dest / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=ROOT / "work",
        help="downloads, sources and the build tree (default: ./work)",
    )
    parser.add_argument(
        "--prefix",
        type=Path,
        help="where to install the toolchain (default: <work-dir>/install/<name>)",
    )
    parser.add_argument(
        "--steps",
        default=",".join(STEPS),
        help=f"comma-separated steps to run (default: all of {','.join(STEPS)})",
    )
    parser.add_argument("--cc", default=os.environ.get("CC"), help="host C compiler (default: $CC)")
    parser.add_argument(
        "--cxx", default=os.environ.get("CXX"), help="host C++ compiler (default: $CXX)"
    )
    parser.add_argument(
        "--linker", help="linker for building LLVM itself (LLVM_USE_LINKER), e.g. lld"
    )
    parser.add_argument(
        "--compile-jobs",
        type=int,
        default=default_compile_jobs(),
        help="parallel compile jobs (default: one per 2 GiB of memory, at most one per CPU)",
    )
    parser.add_argument(
        "--link-jobs",
        type=int,
        default=default_link_jobs(),
        help="parallel link jobs (default: one per 4 GiB of memory)",
    )
    parser.add_argument("-j", "--jobs", type=int, help="Ninja jobs (default: Ninja's)")
    args = parser.parse_args(argv)
    steps = [s.strip() for s in args.steps.split(",") if s.strip()]
    unknown = [s for s in steps if s not in STEPS]
    if unknown:
        parser.error(f"unknown step(s): {', '.join(unknown)}; steps are {', '.join(STEPS)}")
    args.steps = steps
    return args


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    pin = load_pin()
    work = args.work_dir.resolve()
    prefix = (args.prefix or work / "install" / pin.name).resolve()
    source = work / "src" / pin.source_dir_name
    build = work / "build" / pin.name
    configure = cmake_args(
        pin,
        source,
        build,
        prefix,
        cc=args.cc,
        cxx=args.cxx,
        linker=args.linker,
        compile_jobs=args.compile_jobs,
        link_jobs=args.link_jobs,
    )
    print(f"toolchain {pin.name} for {host()}, installing to {prefix}")

    if "fetch" in args.steps or "extract" in args.steps:
        tarball = fetch(pin, work / "downloads")
        if "extract" in args.steps:
            source = extract(pin, tarball, work / "src")
    if "configure" in args.steps:
        run(configure)
    if "build" in args.steps:
        ninja = ["ninja", "-C", str(build)]
        if args.jobs:
            ninja += ["-j", str(args.jobs)]
        run(ninja + ["install-distribution-stripped"])
    if "finish" in args.steps:
        finish(pin, source, prefix, configure)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
