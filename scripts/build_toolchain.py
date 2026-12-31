#!/usr/bin/env python3
"""Build a single-stage LLVM toolchain for yam (toolchains#1-#4).

Reads the pinned releases from toolchain.toml, then runs these steps in order:

    fetch      download the LLVM and glibc source tarballs and verify their SHA-256
    extract    unpack them under the work directory
    sysroot    build glibc into a sysroot, with the kernel headers
    configure  CMake + Ninja, single-stage, every tool linked statically
    build      build and install only the distribution components, stripped
    runtimes   build the host triplet's runtimes with LLVM's CMake build, export
               their recipe, ship it with the runtime sources, and prove it by
               building from it
    finish     ship glibc's source and the license notices, check that every tool
               is static, and write yam-toolchain.json
    package    write the toolchain's .tar.zst and a report of its sizes

Each step can be run on its own with --steps, and fetch/extract/sysroot skip work
that's already done. The same script runs locally and in CI. It needs Python 3.11+,
CMake, Ninja, Clang and LLD to build LLVM, and GCC, Make, GNU awk and Bison to
build glibc. It uses only the standard library.

Every tool is run directly with an argument list, never through a shell.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import tarfile
import tomllib
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import runtimes

ROOT = Path(__file__).resolve().parent.parent
PIN_FILE = ROOT / "toolchain.toml"

STEPS = ("fetch", "extract", "sysroot", "configure", "build", "runtimes", "finish", "package")

# zstd's level for the published tarball: smaller downloads, a slower one-time
# compression in CI.
ZSTD_LEVEL = 19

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
LICENSED_TREES = (
    "llvm",
    "clang",
    "lld",
    "clang-tools-extra",
    "third-party",
    # The runtime sources shipped in src/runtimes/.
    "compiler-rt",
    "libcxx",
    "libcxxabi",
    "libunwind",
    "libc",
)

# The host's target triplet, and the triple Clang uses for it.
HOST_TRIPLETS = {"x86_64-linux": ("x86_64-linux-gnu", "x86_64-unknown-linux-gnu")}

# Every Tier 1 and Tier 2 architecture (docs/platforms.md), so one host toolchain
# can build for all of them.
TARGETS_TO_BUILD = ("X86", "AArch64", "RISCV")

UPSTREAM_REPOSITORY = "https://github.com/llvm/llvm-project.git"

# glibc's license files, shipped in licenses/glibc/.
GLIBC_LICENSE_FILES = ("COPYING.LIB", "COPYING.LESSERv2", "COPYINGv2", "LICENSES")

# The kernel header directories glibc builds against.
KERNEL_HEADER_DIRS = ("linux", "asm-generic", "asm")

GLIBC_NOTICE = """\
The tools in bin/ are statically linked with the GNU C Library (glibc) {version},
which is licensed under the GNU Lesser General Public License, version 2.1 or later
(COPYING.LIB here). Its unmodified source is in src/glibc/{tarball}.

To relink the tools with a modified glibc, rebuild the toolchain from source:
everything it's built from is public. The build script and pins are at
https://github.com/yet-another-make/toolchains (scripts/build_toolchain.py,
toolchain.toml); point its sysroot step at your glibc source.

The tools are also statically linked with GCC's libstdc++ and libgcc, under the GCC
Runtime Library Exception.
"""


@dataclass(frozen=True)
class Download:
    """A pinned source tarball."""

    url: str
    sha256: str

    @property
    def tarball(self) -> str:
        return self.url.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Pin:
    """The releases to build, from toolchain.toml."""

    family: str
    build: int
    version: str
    tag: str
    commit: str
    commit_date: datetime
    llvm: Download
    glibc_version: str
    glibc: Download

    @property
    def name(self) -> str:
        """The toolchain's full name, `<family>-<version>-<build>`."""
        return f"{self.family}-{self.version}-{self.build}"

    @property
    def source_dir_name(self) -> str:
        return f"llvm-project-{self.version}.src"

    @property
    def glibc_dir_name(self) -> str:
        return f"glibc-{self.glibc_version}"


def load_pin(path: Path = PIN_FILE) -> Pin:
    with path.open("rb") as f:
        data = tomllib.load(f)
    toolchain, llvm, glibc = data["toolchain"], data["llvm"], data["glibc"]
    pin = Pin(
        family=toolchain["family"],
        build=int(toolchain["build"]),
        version=llvm["version"],
        tag=llvm["tag"],
        commit=llvm["commit"],
        commit_date=llvm["commit_date"],
        llvm=Download(llvm["url"], llvm["sha256"].lower()),
        glibc_version=glibc["version"],
        glibc=Download(glibc["url"], glibc["sha256"].lower()),
    )
    if pin.build < 1:
        raise ValueError(f"{path}: build must be 1 or more, not {pin.build}")
    if pin.tag != f"llvmorg-{pin.version}":
        raise ValueError(f"{path}: tag {pin.tag} doesn't match version {pin.version}")
    if not isinstance(pin.commit_date, datetime) or pin.commit_date.tzinfo is None:
        raise ValueError(f"{path}: commit_date must be a date and time with a UTC offset")
    if pin.glibc.tarball != f"{pin.glibc_dir_name}.tar.xz":
        raise ValueError(f"{path}: glibc url doesn't match version {pin.glibc_version}")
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


def sysroot_flags(sysroot: Path, gcc_install_dir: Path) -> str:
    """Clang flags that compile and link against the sysroot's glibc, with GCC's
    libstdc++ and libgcc. Clang needs --gcc-install-dir because the GCC isn't inside
    the sysroot."""
    return f"--sysroot={sysroot} --gcc-install-dir={gcc_install_dir}"


def cmake_args(
    pin: Pin,
    source: Path,
    build: Path,
    prefix: Path,
    *,
    sysroot: Path,
    gcc_install_dir: Path,
    cc: str,
    cxx: str,
    linker: str | None,
    compile_jobs: int,
    link_jobs: int,
) -> list[str]:
    """The CMake configure command line. docs/architecture.md records the result."""
    flags = sysroot_flags(sysroot, gcc_install_dir)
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
        f"-DCMAKE_C_COMPILER={cc}",
        f"-DCMAKE_CXX_COMPILER={cxx}",
        # Every tool links glibc, libstdc++ and libgcc statically, from the sysroot
        # and GCC, so the tools run on any Linux with kernel 3.2 or newer
        # (docs/platforms.md, "Hosts").
        f"-DCMAKE_C_FLAGS={flags}",
        f"-DCMAKE_CXX_FLAGS={flags}",
        # -static from the first link, so CMake's own compiler checks link the way
        # the tools do: a dynamic link would look for the host's libgcc_s.so.1
        # inside the sysroot.
        "-DCMAKE_EXE_LINKER_FLAGS=-static",
        "-DLLVM_BUILD_STATIC=ON",
        f"-DLLVM_ENABLE_PROJECTS={';'.join(PROJECTS)}",
        f"-DLLVM_TARGETS_TO_BUILD={';'.join(TARGETS_TO_BUILD)}",
        f"-DLLVM_DISTRIBUTION_COMPONENTS={';'.join(DISTRIBUTION_COMPONENTS)}",
        "-DLLVM_ENABLE_ASSERTIONS=OFF",
        "-DLLVM_INCLUDE_TESTS=OFF",
        "-DLLVM_INCLUDE_BENCHMARKS=OFF",
        "-DLLVM_INCLUDE_EXAMPLES=OFF",
        "-DLLVM_INCLUDE_DOCS=OFF",
        # No optional system libraries: there are none to link statically, and the
        # tools need nothing at run time.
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
    if linker:
        args.append(f"-DLLVM_USE_LINKER={linker}")
    return args


def run(args: list[str], **kwargs) -> None:
    print("+", " ".join(args), flush=True)
    subprocess.run(args, check=True, **kwargs)


def output_of(args: list[str]) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()


def fetch(download: Download, downloads: Path) -> Path:
    downloads.mkdir(parents=True, exist_ok=True)
    tarball = downloads / download.tarball
    if tarball.exists() and sha256_of(tarball) == download.sha256:
        print(f"fetch: {tarball} is already downloaded and verified")
        return tarball
    partial = tarball.with_name(tarball.name + ".part")
    print(f"fetch: {download.url}")
    with urllib.request.urlopen(download.url) as response, partial.open("wb") as out:
        shutil.copyfileobj(response, out, 1 << 20)
    actual = sha256_of(partial)
    if actual != download.sha256:
        partial.unlink()
        raise SystemExit(
            f"error: {download.tarball} has SHA-256 {actual}, "
            f"but toolchain.toml pins {download.sha256}"
        )
    partial.replace(tarball)
    return tarball


def extract(tarball: Path, sources: Path, dir_name: str) -> Path:
    source = sources / dir_name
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


def kernel_version(headers: Path) -> str:
    """The version of a kernel headers tree, from linux/version.h."""
    for line in (headers / "linux" / "version.h").read_text().splitlines():
        parts = line.split()
        if parts[:2] == ["#define", "LINUX_VERSION_CODE"]:
            code = int(parts[2])
            return f"{code >> 16}.{(code >> 8) & 0xFF}.{code & 0xFF}"
    raise ValueError(f"{headers}/linux/version.h has no LINUX_VERSION_CODE")


def install_kernel_headers(headers: Path, include: Path) -> None:
    """Copy the kernel headers glibc and LLVM build against. `asm` is found either
    directly or under the multiarch directory, as on Debian and Ubuntu."""
    include.mkdir(parents=True, exist_ok=True)
    for name in KERNEL_HEADER_DIRS:
        candidates = [headers / name, headers / f"{platform.machine()}-linux-gnu" / name]
        found = next((c for c in candidates if c.is_dir()), None)
        if found is None:
            raise SystemExit(f"error: no {name}/ kernel headers under {headers}")
        shutil.copytree(found, include / name, dirs_exist_ok=True)


def build_sysroot(
    pin: Pin,
    glibc_source: Path,
    build: Path,
    sysroot: Path,
    *,
    gcc: str,
    kernel_headers: Path,
    jobs: int | None,
) -> None:
    """Build glibc with GCC and install it, with the kernel headers, into `sysroot`."""
    done = sysroot / ".complete"
    if done.exists() and done.read_text().strip() == pin.glibc_dir_name:
        print(f"sysroot: {sysroot} already has {pin.glibc_dir_name}")
        return
    for tool in ("make", "gawk", "bison"):
        if shutil.which(tool) is None:
            raise SystemExit(f"error: building glibc needs `{tool}` on PATH")
    for path in (sysroot, build):
        if path.exists():
            shutil.rmtree(path)
    include = sysroot / "usr" / "include"
    install_kernel_headers(kernel_headers, include)
    build.mkdir(parents=True)
    run(
        [
            str(glibc_source / "configure"),
            "--prefix=/usr",
            f"--with-headers={include}",
            "--disable-werror",
            "--disable-nscd",
            "--disable-timezone-tools",
            # Optional parts that link host libraries; the sysroot has only glibc
            # and the kernel headers, and the toolchain needs neither.
            "--without-selinux",
            "--without-gd",
            f"CC={gcc}",
        ],
        cwd=build,
    )
    make = ["make", "-C", str(build), f"-j{jobs or os.cpu_count() or 1}"]
    run(make)
    run(make + ["install", f"DESTDIR={sysroot}"])
    done.write_text(pin.glibc_dir_name + "\n")


def gcc_install_dir(gcc: str) -> Path:
    """GCC's own library directory, where libstdc++.a and libgcc.a are."""
    return Path(output_of([gcc, "-print-libgcc-file-name"])).parent


def has_interpreter(path: Path) -> bool:
    """Whether an ELF file asks for a dynamic loader (a PT_INTERP program header).

    A static executable has none, so it runs whatever C library the system has, or
    none at all.
    """
    with path.open("rb") as f:
        header = f.read(64)
        if header[:4] != b"\x7fELF" or header[4] != 2 or header[5] != 1:
            raise ValueError(f"{path} isn't a 64-bit little-endian ELF file")
        (phoff,) = struct.unpack_from("<Q", header, 0x20)
        phentsize, phnum = struct.unpack_from("<HH", header, 0x36)
        f.seek(phoff)
        table = f.read(phentsize * phnum)
    pt_interp = 3
    return any(
        struct.unpack_from("<I", table, i * phentsize)[0] == pt_interp for i in range(phnum)
    )


def check_static(bin_dir: Path) -> list[str]:
    """Every executable in bin/, which must all be static."""
    tools = sorted(p for p in bin_dir.iterdir() if p.is_file() and not p.is_symlink())
    dynamic = [p.name for p in tools if has_interpreter(p)]
    if dynamic:
        raise SystemExit(f"error: these tools aren't static: {', '.join(dynamic)}")
    return [p.name for p in tools]


def ship_glibc(pin: Pin, glibc_source: Path, tarball: Path, prefix: Path) -> None:
    """glibc's source and license, as LGPL 2.1 requires of static linking."""
    src = prefix / "src" / "glibc"
    if src.exists():
        shutil.rmtree(src)
    src.mkdir(parents=True)
    shutil.copy2(tarball, src / tarball.name)
    licenses = prefix / "licenses" / "glibc"
    licenses.mkdir(parents=True, exist_ok=True)
    for name in GLIBC_LICENSE_FILES:
        shutil.copy2(glibc_source / name, licenses / name)
    (licenses / "NOTICE").write_text(
        GLIBC_NOTICE.format(version=pin.glibc_version, tarball=tarball.name)
    )


def build_runtimes(
    pin: Pin,
    source: Path,
    work: Path,
    prefix: Path,
    *,
    objcopy: str,
    jobs: int | None,
) -> dict:
    """The runtimes step: LLVM's CMake build of the host triplet's runtimes as the
    reference, its recipe exported into the toolchain with the sources it reads,
    and the recipe proven twice:
    1. built from the reference's own source tree, it must match the reference
       exactly once debug info (which holds build paths) is stripped
    2. built from the shipped sources, it must succeed, so nothing it reads is
       missing from the toolchain
    Returns the summary; yam-toolchain.json records it without the times."""
    triplet, clang_triple = HOST_TRIPLETS[host()]
    rwork = work / "runtimes" / triplet
    resource_headers = prefix / "lib" / "clang" / pin.version.split(".")[0] / "include"
    stages = runtimes.host_stages(clang_triple, rwork / "stage" / "compiler-rt")
    reference = runtimes.reference_build(
        stages, source, rwork, prefix, clang_triple, resource_headers=resource_headers
    )
    recipe_dir = prefix / "src" / "recipes" / triplet
    recipe, files = runtimes.export_recipe(
        stages,
        source,
        rwork,
        prefix,
        triplet=triplet,
        clang_triple=clang_triple,
        toolchain_name=pin.name,
        resource_headers=resource_headers,
        recipe_dir=recipe_dir,
    )
    shipped = prefix / "src" / "runtimes"
    count = runtimes.ship_sources(source, files, shipped)

    def variables(src: Path, name: str) -> dict[str, Path]:
        return {
            "toolchain": prefix,
            "src": src,
            "recipe": recipe_dir,
            "out": rwork / name / "out",
            "obj": rwork / name / "obj",
        }

    same = variables(source, "from-reference-sources")
    runtimes.build_from_recipe(recipe, same, jobs=jobs)
    problems = runtimes.compare(
        rwork / "stage", same["out"], prefix, objcopy=objcopy, scratch=rwork / "compare"
    )
    if problems:
        raise SystemExit("error: the recipe doesn't match LLVM's build:\n" + "\n".join(problems))
    from_shipped = runtimes.build_from_recipe(
        recipe, variables(shipped, "from-shipped-sources"), jobs=jobs
    )
    summary = {
        "triplet": triplet,
        "recipe": f"src/recipes/{triplet}.json",
        "libc_headers": recipe["libc"]["headers"],
        "compiles": sum(len(stage["compiles"]) for stage in recipe["stages"]),
        "source_files": count,
        "seconds": {
            "cmake": {k: round(v, 1) for k, v in reference.items()},
            "recipe": {k: round(v, 1) for k, v in from_shipped.items()},
        },
    }
    (rwork / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"runtimes: {triplet} recipe matches LLVM's build; {count} source files shipped")
    return summary


def recorded_target(summary: dict) -> dict:
    """What yam-toolchain.json records of a runtimes summary: all but the build times,
    which differ from one build to the next."""
    return {k: v for k, v in summary.items() if k != "seconds"}


def finish(
    pin: Pin,
    source: Path,
    prefix: Path,
    configure: list[str],
    *,
    glibc_source: Path,
    glibc_tarball: Path,
    kernel_headers: str,
    work: Path,
    build_tools: dict[str, str],
    targets: list[dict],
) -> None:
    copy_licenses(source, prefix / "licenses")
    ship_glibc(pin, glibc_source, glibc_tarball, prefix)
    tools = check_static(prefix / "bin")
    metadata = {
        "name": pin.name,
        "family": pin.family,
        "version": pin.version,
        "build": pin.build,
        "host": host(),
        "source": {
            "tag": pin.tag,
            "commit": pin.commit,
            "url": pin.llvm.url,
            "sha256": pin.llvm.sha256,
        },
        "host_libc": {
            "name": "glibc",
            "version": pin.glibc_version,
            "linking": "static",
            "minimum_kernel": "3.2",
            "source": {"url": pin.glibc.url, "sha256": pin.glibc.sha256},
            "kernel_headers": kernel_headers,
        },
        "built_with": build_tools,
        "components": list(DISTRIBUTION_COMPONENTS),
        "tools": tools,
        "targets": targets,
        "cmake": configure_flags(configure, work),
    }
    path = prefix / "yam-toolchain.json"
    path.write_text(json.dumps(metadata, indent=2) + "\n")
    print(f"finish: wrote {path}")


def tree_size(path: Path) -> int:
    """Bytes in the files under `path`, not following symlinks."""
    if path.is_file() or path.is_symlink():
        return path.lstat().st_size
    return sum(p.lstat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())


def size_report(prefix: Path) -> dict[str, int]:
    """The installed size of each part of the toolchain: each tool in bin/, then
    every other top-level directory, and src/ by subdirectory."""
    parts: dict[str, int] = {}
    for path in sorted((prefix / "bin").iterdir()):
        if path.is_file() and not path.is_symlink():
            parts[f"bin/{path.name}"] = tree_size(path)
    for path in sorted(prefix.iterdir()):
        if path.name == "bin":
            continue
        if path.name == "src" and path.is_dir():
            for sub in sorted(path.iterdir()):
                parts[f"src/{sub.name}"] = tree_size(sub)
        else:
            parts[path.name] = tree_size(path)
    return parts


def package(pin: Pin, prefix: Path, dist: Path, *, level: int = ZSTD_LEVEL) -> dict:
    """Write <dist>/<toolchain>-<host>.tar.zst, unpacking to <toolchain>/, and a
    JSON report of the installed and compressed sizes next to it.

    The tarball depends only on the files' names, contents and executable bits: their
    dates, owners and other permissions are set here, and zstd's output is the same for
    any number of threads. So two builds with the same files have the same checksum."""
    for tool in ("tar", "zstd"):
        if shutil.which(tool) is None:
            raise SystemExit(f"error: packaging needs `{tool}` on PATH")
    dist.mkdir(parents=True, exist_ok=True)
    tarball = dist / f"{pin.name}-{host()}.tar.zst"
    tar = subprocess.Popen(
        ["tar", "--format=gnu", "--sort=name", "--owner=0", "--group=0", "--numeric-owner",
         f"--mtime=@{int(pin.commit_date.timestamp())}", "--mode=u=rwX,go=rX",
         "-C", str(prefix.parent), "-cf", "-", prefix.name],
        stdout=subprocess.PIPE,
    )
    with tarball.open("wb") as out:
        zstd = subprocess.run(
            ["zstd", f"-{level}", "-T0", "-q", "-c"], stdin=tar.stdout, stdout=out
        )
    tar.stdout.close()
    if tar.wait() != 0 or zstd.returncode != 0:
        raise SystemExit(f"error: writing {tarball} failed")
    parts = size_report(prefix)
    report = {
        "name": pin.name,
        "host": host(),
        "tarball": tarball.name,
        "sha256": sha256_of(tarball),
        "compressed_bytes": tarball.stat().st_size,
        "zstd_level": level,
        "installed_bytes": sum(parts.values()),
        "installed_parts": parts,
    }
    (dist / f"{pin.name}-{host()}.json").write_text(json.dumps(report, indent=2) + "\n")
    print(
        f"package: {tarball.name}, {report['compressed_bytes'] / 1e6:.0f} MB "
        f"({report['installed_bytes'] / 1e6:.0f} MB installed)"
    )
    return report


def configure_flags(configure: list[str], work: Path | None = None) -> list[str]:
    """The -D flags of a configure command, without the install prefix or the numbers of
    parallel jobs, and with the work directory written as <work>, so the record doesn't
    depend on the machine."""
    machine = ("-DCMAKE_INSTALL_PREFIX=", "-DLLVM_PARALLEL_")
    flags = [
        arg
        for arg in configure
        if arg.startswith("-D") and not arg.startswith(machine)
    ]
    if work is not None:
        flags = [f.replace(str(work), "<work>") for f in flags]
    return flags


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


def first_line(args: list[str]) -> str:
    return output_of(args).splitlines()[0]


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=ROOT / "work",
        help="downloads, sources, the sysroot and the build trees (default: ./work)",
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
    parser.add_argument(
        "--cc",
        default=os.environ.get("CC", "clang"),
        help="Clang, to build LLVM (default: $CC or clang)",
    )
    parser.add_argument(
        "--cxx",
        default=os.environ.get("CXX", "clang++"),
        help="Clang's C++ driver, to build LLVM (default: $CXX or clang++)",
    )
    parser.add_argument(
        "--gcc",
        default="gcc",
        help="GCC, to build glibc; its libstdc++ and libgcc are linked into the tools",
    )
    parser.add_argument(
        "--kernel-headers",
        type=Path,
        default=Path("/usr/include"),
        help="where the Linux kernel headers are (default: /usr/include)",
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
    parser.add_argument(
        "--objcopy",
        default="llvm-objcopy",
        help="llvm-objcopy, to compare runtimes without debug info (default: from PATH)",
    )
    parser.add_argument("-j", "--jobs", type=int, help="Ninja and Make jobs (default: theirs)")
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
    downloads, sources = work / "downloads", work / "src"
    source = sources / pin.source_dir_name
    glibc_source = sources / pin.glibc_dir_name
    sysroot = work / "sysroot" / pin.glibc_dir_name
    build = work / "build" / pin.name
    gcc_dir = gcc_install_dir(args.gcc)
    configure = cmake_args(
        pin,
        source,
        build,
        prefix,
        sysroot=sysroot,
        gcc_install_dir=gcc_dir,
        cc=args.cc,
        cxx=args.cxx,
        linker=args.linker,
        compile_jobs=args.compile_jobs,
        link_jobs=args.link_jobs,
    )
    print(f"toolchain {pin.name} for {host()}, installing to {prefix}")

    if "fetch" in args.steps or "extract" in args.steps:
        llvm_tarball = fetch(pin.llvm, downloads)
        glibc_tarball = fetch(pin.glibc, downloads)
        if "extract" in args.steps:
            source = extract(llvm_tarball, sources, pin.source_dir_name)
            glibc_source = extract(glibc_tarball, sources, pin.glibc_dir_name)
    if "sysroot" in args.steps:
        build_sysroot(
            pin,
            glibc_source,
            work / "build" / pin.glibc_dir_name,
            sysroot,
            gcc=args.gcc,
            kernel_headers=args.kernel_headers,
            jobs=args.jobs,
        )
    if "configure" in args.steps:
        run(configure)
    if "build" in args.steps:
        ninja = ["ninja", "-C", str(build)]
        if args.jobs:
            ninja += ["-j", str(args.jobs)]
        run(ninja + ["install-distribution-stripped"])
    if "runtimes" in args.steps:
        build_runtimes(pin, source, work, prefix, objcopy=args.objcopy, jobs=args.jobs)
    if "finish" in args.steps:
        triplet, _ = HOST_TRIPLETS[host()]
        summary = work / "runtimes" / triplet / "summary.json"
        targets = [recorded_target(json.loads(summary.read_text()))] if summary.exists() else []
        finish(
            pin,
            source,
            prefix,
            configure,
            glibc_source=glibc_source,
            glibc_tarball=downloads / pin.glibc.tarball,
            kernel_headers=kernel_version(sysroot / "usr" / "include"),
            work=work,
            build_tools={
                "cc": first_line([args.cxx, "--version"]),
                "gcc": first_line([args.gcc, "--version"]),
            },
            targets=targets,
        )
    if "package" in args.steps:
        package(pin, prefix, work / "dist")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
