"""Runtime recipes: export them from LLVM's CMake build, and build from them (#3).

A recipe is the data yam needs to build one target triplet's runtimes (compiler-rt,
libc++, libc++abi, libunwind) with its own engine and no CMake. docs/targets.md
documents the format. This module:

* runs LLVM's own CMake build of the runtimes for a triplet, as the reference
  (`reference_build`)
* exports a recipe from that build's Ninja files (`export_recipe`)
* lists and copies the runtime sources the recipe reads (`ship_sources`)
* builds the runtimes from a recipe, the way yam will (`build_from_recipe`)
* checks a recipe build against the reference (`compare`)

Every tool is run directly with an argument list, never through a shell.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

FORMAT = 1

# The variables a recipe's paths use. yam sets each one when it builds a triplet.
VARIABLES = {
    "toolchain": "the installed toolchain's root",
    "src": "the toolchain's runtime sources, src/runtimes/",
    "recipe": "this recipe's own files, src/recipes/<triplet>/",
    "out": "the installed triplet, ~/.yam/targets/<toolchain>/<triplet>/",
    "obj": "a scratch directory for object files",
}

# Compile arguments that don't belong in a recipe: yam adds its own output, input,
# dependency file and color flags.
DROPPED_FLAGS = {"-fdiagnostics-color", "-fcolor-diagnostics", "-MD"}
DROPPED_WITH_VALUE = {"-o", "-c", "-MT", "-MF"}

# The trees under llvm-project whose license files ship with the runtime sources.
RUNTIME_TREES = ("compiler-rt", "libcxx", "libcxxabi", "libunwind", "libc", "third-party")


@dataclass(frozen=True)
class Stage:
    """One CMake build of some runtimes, installed as one part of the triplet.

    `install_to` is where the stage's install prefix lands in the triplet,
    relative to ${out}. `include_dirs` maps build-tree header directories to where
    the same headers are installed, so compiles can use the installed copies.
    """

    name: str
    runtimes: tuple[str, ...]
    install_to: str
    cmake: tuple[str, ...]
    include_dirs: tuple[tuple[str, str], ...] = ()


def host_stages(clang_triple: str, resource_dir: Path) -> list[Stage]:
    """The stages for a Linux triplet built against the host's glibc (M1).

    compiler-rt is built first and installed as the triplet's resource directory;
    libc++, libc++abi and libunwind are then built against it, so they use
    compiler-rt's builtins instead of libgcc.
    """
    runtime_flags = f"-g -resource-dir={resource_dir}"
    return [
        Stage(
            name="compiler-rt",
            runtimes=("compiler-rt",),
            install_to="compiler-rt",
            cmake=(
                "-DCOMPILER_RT_DEFAULT_TARGET_ONLY=ON",
                "-DCOMPILER_RT_BUILD_BUILTINS=ON",
                "-DCOMPILER_RT_BUILD_CRT=ON",
                "-DCOMPILER_RT_BUILD_PROFILE=ON",
                # Not in the first recipe; each is its own follow-up.
                "-DCOMPILER_RT_BUILD_SANITIZERS=OFF",
                "-DCOMPILER_RT_BUILD_XRAY=OFF",
                "-DCOMPILER_RT_BUILD_LIBFUZZER=OFF",
                "-DCOMPILER_RT_BUILD_CTX_PROFILE=OFF",
                "-DCOMPILER_RT_BUILD_MEMPROF=OFF",
                "-DCOMPILER_RT_BUILD_ORC=OFF",
                "-DCOMPILER_RT_BUILD_GWP_ASAN=OFF",
                "-DLLVM_ENABLE_PER_TARGET_RUNTIME_DIR=ON",
            ),
        ),
        Stage(
            name="libcxx",
            runtimes=("libcxx", "libcxxabi", "libunwind"),
            install_to="libcxx",
            cmake=(
                f"-DCMAKE_C_FLAGS={runtime_flags}",
                f"-DCMAKE_CXX_FLAGS={runtime_flags}",
                f"-DCMAKE_ASM_FLAGS={runtime_flags}",
                "-DCMAKE_EXE_LINKER_FLAGS=-fuse-ld=lld --rtlib=compiler-rt",
                "-DLLVM_ENABLE_PER_TARGET_RUNTIME_DIR=OFF",
                "-DLIBCXX_ENABLE_SHARED=OFF",
                "-DLIBCXXABI_ENABLE_SHARED=OFF",
                "-DLIBUNWIND_ENABLE_SHARED=OFF",
                "-DLIBCXX_USE_COMPILER_RT=ON",
                "-DLIBCXXABI_USE_COMPILER_RT=ON",
                "-DLIBUNWIND_USE_COMPILER_RT=ON",
                "-DLIBCXXABI_USE_LLVM_UNWINDER=ON",
                "-DLIBCXX_ABI_VERSION=1",
                "-DLIBCXX_INSTALL_MODULES=ON",
                "-DLIBCXX_INCLUDE_TESTS=OFF",
                "-DLIBCXXABI_INCLUDE_TESTS=OFF",
                "-DLIBUNWIND_INCLUDE_TESTS=OFF",
                "-DLIBCXX_INCLUDE_BENCHMARKS=OFF",
            ),
            include_dirs=(("include/c++/v1", "libcxx/include/c++/v1"),),
        ),
    ]


def cmake_args(
    stage: Stage,
    source: Path,
    build: Path,
    prefix: Path,
    toolchain: Path,
    clang_triple: str,
) -> list[str]:
    """CMake's configure command for one stage of the reference build."""
    bin_dir = toolchain / "bin"
    args = [
        "cmake",
        "-G",
        "Ninja",
        "-S",
        str(source / "runtimes"),
        "-B",
        str(build),
        f"-DLLVM_ENABLE_RUNTIMES={';'.join(stage.runtimes)}",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
        f"-DCMAKE_INSTALL_PREFIX={prefix}",
        f"-DCMAKE_C_COMPILER={bin_dir / 'clang'}",
        f"-DCMAKE_CXX_COMPILER={bin_dir / 'clang++'}",
        f"-DCMAKE_ASM_COMPILER={bin_dir / 'clang'}",
        f"-DCMAKE_AR={bin_dir / 'llvm-ar'}",
        f"-DCMAKE_RANLIB={bin_dir / 'llvm-ranlib'}",
        f"-DCMAKE_C_COMPILER_TARGET={clang_triple}",
        f"-DCMAKE_CXX_COMPILER_TARGET={clang_triple}",
        f"-DCMAKE_ASM_COMPILER_TARGET={clang_triple}",
        f"-DLLVM_DEFAULT_TARGET_TRIPLE={clang_triple}",
        "-DLLVM_INCLUDE_TESTS=OFF",
        "-DLLVM_INCLUDE_DOCS=OFF",
    ]
    if not any(a.startswith("-DCMAKE_EXE_LINKER_FLAGS=") for a in stage.cmake):
        args.append("-DCMAKE_EXE_LINKER_FLAGS=-fuse-ld=lld")
    return args + list(stage.cmake)


def run(args: list[str], **kwargs) -> None:
    print("+", shlex.join(args), flush=True)
    subprocess.run(args, check=True, **kwargs)


def ninja_output(build: Path, *args: str) -> str:
    return subprocess.run(
        ["ninja", "-C", str(build), *args], check=True, capture_output=True, text=True
    ).stdout


def reference_build(
    stages: list[Stage],
    source: Path,
    work: Path,
    toolchain: Path,
    clang_triple: str,
    *,
    resource_headers: Path,
) -> dict[str, float]:
    """Run LLVM's CMake build of each stage and install it under <work>/stage/.

    After the compiler-rt stage, its install is completed into a resource
    directory with the toolchain's resource headers, for the stages after it.
    Returns each stage's build time in seconds.
    """
    if work.exists():
        shutil.rmtree(work)
    times = {}
    for stage in stages:
        build, prefix = work / "build" / stage.name, work / "stage" / stage.install_to
        run(cmake_args(stage, source, build, prefix, toolchain, clang_triple))
        start = time.monotonic()
        run(["ninja", "-C", str(build)])
        times[stage.name] = time.monotonic() - start
        run(["ninja", "-C", str(build), "install"])
        if stage.name == "compiler-rt":
            shutil.copytree(resource_headers, prefix / "include", dirs_exist_ok=True)
    return times


class PathMap:
    """Rewrites a build's absolute paths into recipe variables."""

    def __init__(self, roots: list[tuple[Path, str]]):
        # Longest root first, so a nested root wins over the one containing it.
        self.roots = sorted(roots, key=lambda r: len(str(r[0])), reverse=True)

    def path(self, value: str) -> str:
        normalized = os.path.normpath(value)
        for root, variable in self.roots:
            root_str = str(root)
            if normalized == root_str:
                return variable
            if normalized.startswith(root_str + os.sep):
                return variable + "/" + normalized[len(root_str) + 1 :]
        return value

    def arg(self, arg: str) -> str:
        """Rewrite the paths inside one compile argument (-I<dir>, -foo=<dir>,
        -fdebug-prefix-map=<a>=<b>)."""
        if arg.startswith("/"):
            return self.path(arg)
        if arg.startswith(("-I", "-L")) and len(arg) > 2:
            return arg[:2] + self.path(arg[2:])
        if arg.startswith("-f") and "prefix-map=" in arg:
            flag, _, mapping = arg.partition("=")
            old, _, new = mapping.partition("=")
            return f"{flag}={self.path(old)}={self.path(new)}"
        if "=" in arg and arg.startswith("-"):
            flag, _, value = arg.partition("=")
            if value.startswith("/"):
                return f"{flag}={self.path(value)}"
        return arg


def recipe_flags(command: list[str], paths: PathMap) -> list[str]:
    """A compile command's flags, without the driver, input, output and the flags
    yam supplies, with paths rewritten into recipe variables."""
    flags, args, i = [], command[1:], 0
    while i < len(args):
        arg = args[i]
        if arg in DROPPED_WITH_VALUE:
            i += 2
            continue
        if arg not in DROPPED_FLAGS:
            flags.append(paths.arg(arg))
        i += 1
    for flag in flags:
        if flag.startswith("/") or "=/" in flag or (flag.startswith("-I/")):
            raise ValueError(f"a recipe flag still has an absolute path: {flag}")
    return flags


def driver_name(compiler: str) -> str:
    name = Path(compiler).name
    if name not in ("clang", "clang++"):
        raise ValueError(f"unexpected compiler {compiler}")
    return name


def archive_members(build: Path, archive: str) -> list[str]:
    """An archive's object files, in link order, from Ninja's build graph."""
    lines = ninja_output(build, "-t", "query", archive).splitlines()
    members, in_inputs = [], False
    for line in lines[1:]:
        stripped = line.strip()
        if line.startswith("  input:"):
            in_inputs = True
            continue
        if line.startswith("  outputs:"):
            break
        if in_inputs and stripped.endswith(".o") and not stripped.startswith("|"):
            members.append(stripped)
    return members


def object_deps(build: Path, objects: list[str]) -> set[str]:
    """Every file the compiles of `objects` read, from Ninja's deps log."""
    deps: set[str] = set()
    for line in ninja_output(build, "-t", "deps", *objects).splitlines():
        if line.startswith("    "):
            deps.add(os.path.normpath(line.strip()))
    return deps


def compile_command(build: Path, output: str) -> list[str]:
    """The command Ninja runs to build one object, without a leading `cd <dir> &&`.
    This covers CMake's custom compile commands (crtbegin.o), which
    compile_commands.json leaves out."""
    command = ninja_output(build, "-t", "commands", "-s", output).strip().splitlines()[-1]
    if command.startswith("cd ") and " && " in command:
        command = command.split(" && ", 1)[1]
    args = shlex.split(command)
    if "-c" not in args or "-o" not in args:
        raise ValueError(f"{output} isn't built by a compile: {command}")
    return args


def build_outputs(build: Path) -> dict[tuple[str, str], str]:
    """The build tree's archives and objects by name and content, so an installed
    file can be traced to the build output it was copied from."""
    found = {}
    for path in build.rglob("*"):
        if path.suffix in (".a", ".o") and path.is_file() and "CMakeFiles/CMakeScratch" not in str(path):
            found.setdefault((path.name, sha256_of(path)), str(path.relative_to(build)))
    return found


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_index(source: Path) -> dict[str, list[Path]]:
    """Files in the runtime trees by content, to find where an installed file came
    from."""
    index: dict[str, list[Path]] = {}
    for tree in RUNTIME_TREES:
        root = source / tree
        if root.is_dir():
            for path in root.rglob("*"):
                if path.is_file():
                    index.setdefault(sha256_of(path), []).append(path)
    return index


def installed_files(prefix: Path) -> list[Path]:
    return sorted(p for p in prefix.rglob("*") if p.is_file())


def export_recipe(
    stages: list[Stage],
    source: Path,
    work: Path,
    toolchain: Path,
    *,
    triplet: str,
    clang_triple: str,
    toolchain_name: str,
    resource_headers: Path,
    recipe_dir: Path,
) -> tuple[dict, set[Path]]:
    """Export the recipe for a reference build, and the runtime source files it
    reads. Generated files are written under `recipe_dir`/files/."""
    if recipe_dir.exists():
        shutil.rmtree(recipe_dir)
    index = source_index(source)
    shipped: set[Path] = set()
    out_stages = []
    for stage in stages:
        build = work / "build" / stage.name
        prefix = work / "stage" / stage.install_to
        roots = [
            (source, "${src}"),
            (toolchain, "${toolchain}"),
            (work / "stage" / "compiler-rt", "${out}/compiler-rt"),
        ]
        roots += [(build / b, f"${{out}}/{o}") for b, o in stage.include_dirs]
        roots.append((build, f"${{obj}}/{stage.name}"))
        paths = PathMap(roots)

        manifest = (build / "install_manifest.txt").read_text().split()
        installed = sorted(Path(p) for p in manifest)
        by_content = build_outputs(build)

        built_objects: list[str] = []
        archive_rules, object_rules = [], []
        for path in installed:
            if path.suffix not in (".a", ".o"):
                continue
            rel = os.path.relpath(path, prefix)
            produced = by_content[(path.name, sha256_of(path))]
            if path.suffix == ".a":
                members = archive_members(build, produced)
                built_objects += members
                archive_rules.append(
                    {
                        "output": f"${{out}}/{stage.install_to}/{rel}",
                        "members": [f"${{obj}}/{stage.name}/{m}" for m in members],
                    }
                )
            else:
                built_objects.append(produced)
                object_rules.append(
                    {
                        "from": f"${{obj}}/{stage.name}/{produced}",
                        "to": f"${{out}}/{stage.install_to}/{rel}",
                    }
                )

        flag_sets: list[list[str]] = []
        compiles = []
        for obj in dict.fromkeys(built_objects):
            args = compile_command(build, obj)
            source_file = args[args.index("-c") + 1]
            shipped.add(Path(os.path.normpath(source_file)))
            flags = recipe_flags(args, paths)
            if flags not in flag_sets:
                flag_sets.append(flags)
            compiles.append(
                {
                    "driver": driver_name(args[0]),
                    "flags": flag_sets.index(flags),
                    "source": paths.path(source_file),
                    "object": f"${{obj}}/{stage.name}/{obj}",
                }
            )
        for dep in object_deps(build, list(dict.fromkeys(built_objects))):
            dep_path = Path(dep)
            if dep_path.is_relative_to(source):
                shipped.add(dep_path)

        files = []
        for path in installed:
            if path.suffix in (".a", ".o"):
                continue
            rel = os.path.relpath(path, prefix)
            to = f"${{out}}/{stage.install_to}/{rel}"
            origins = index.get(sha256_of(path), [])
            origin = next((o for o in origins if o.name == path.name), origins[0] if origins else None)
            if origin is not None:
                shipped.add(origin)
                files.append({"from": paths.path(str(origin)), "to": to})
            else:
                generated = recipe_dir / "files" / stage.install_to / rel
                generated.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, generated)
                files.append({"from": f"${{recipe}}/files/{stage.install_to}/{rel}", "to": to})
        trees = []
        if stage.name == "compiler-rt":
            rel = os.path.relpath(resource_headers, toolchain)
            trees.append({"from": f"${{toolchain}}/{rel}", "to": f"${{out}}/{stage.install_to}/include"})

        out_stages.append(
            {
                "name": stage.name,
                "trees": trees,
                "files": files,
                "flag_sets": flag_sets,
                "compiles": compiles,
                "archives": archive_rules,
                "objects": object_rules,
            }
        )

    recipe = {
        "format": FORMAT,
        "triplet": triplet,
        "clang_triple": clang_triple,
        "toolchain": toolchain_name,
        "libc": {"name": "glibc", "headers": "host"},
        "variables": VARIABLES,
        "use": usage(clang_triple),
        "stages": out_stages,
    }
    recipe_dir.mkdir(parents=True, exist_ok=True)
    (recipe_dir.parent / f"{triplet}.json").write_text(json.dumps(recipe, indent=1) + "\n")
    return recipe, shipped


def usage(clang_triple: str) -> dict:
    """How a program is compiled and linked against an installed triplet. yam adds
    these; ${out} is the installed triplet."""
    return {
        "compile": [
            f"--target={clang_triple}",
            "-resource-dir=${out}/compiler-rt",
            "-nostdinc++",
            "-isystem",
            "${out}/libcxx/include/c++/v1",
        ],
        "link": [
            f"--target={clang_triple}",
            "-resource-dir=${out}/compiler-rt",
            "-fuse-ld=lld",
            "--rtlib=compiler-rt",
            "--unwindlib=libunwind",
            "-nostdlib++",
            "-L${out}/libcxx/lib",
            "-lc++",
            "-lc++abi",
            "-lunwind",
        ],
        "modules": "${out}/libcxx/lib/libc++.modules.json",
    }


def ship_sources(source: Path, files: set[Path], dest: Path) -> int:
    """Copy the runtime sources a recipe reads to `dest` (the toolchain's
    src/runtimes/), keeping their paths under llvm-project. Returns the count."""
    if dest.exists():
        shutil.rmtree(dest)
    for path in sorted(files):
        target = dest / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return len(files)


def expand(value: str, variables: dict[str, Path]) -> str:
    for name, path in variables.items():
        value = value.replace(f"${{{name}}}", str(path))
    if "${" in value:
        raise ValueError(f"unknown variable in {value}")
    return value


def build_from_recipe(
    recipe: dict, variables: dict[str, Path], *, jobs: int | None = None
) -> dict[str, float]:
    """Build a triplet's runtimes from its recipe, the way yam will: copy files,
    compile in parallel, archive. Returns each stage's time in seconds."""
    for name in ("out", "obj"):
        if variables[name].exists():
            shutil.rmtree(variables[name])
    llvm_ar = variables["toolchain"] / "bin" / "llvm-ar"
    times = {}
    for stage in recipe["stages"]:
        start = time.monotonic()
        for tree in stage["trees"]:
            shutil.copytree(expand(tree["from"], variables), expand(tree["to"], variables), dirs_exist_ok=True)
        for f in stage["files"]:
            to = Path(expand(f["to"], variables))
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(expand(f["from"], variables), to)

        def compile_one(rule: dict) -> None:
            obj = Path(expand(rule["object"], variables))
            obj.parent.mkdir(parents=True, exist_ok=True)
            flags = [expand(f, variables) for f in stage["flag_sets"][rule["flags"]]]
            driver = variables["toolchain"] / "bin" / rule["driver"]
            subprocess.run(
                [str(driver), *flags, "-c", expand(rule["source"], variables), "-o", str(obj)],
                check=True,
                cwd=variables["obj"],
            )

        variables["obj"].mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(max_workers=jobs or os.cpu_count()) as pool:
            list(pool.map(compile_one, stage["compiles"]))
        for archive in stage["archives"]:
            output = Path(expand(archive["output"], variables))
            output.parent.mkdir(parents=True, exist_ok=True)
            members = [expand(m, variables) for m in archive["members"]]
            subprocess.run([str(llvm_ar), "rcs", str(output), *members], check=True)
        for obj in stage["objects"]:
            to = Path(expand(obj["to"], variables))
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(expand(obj["from"], variables), to)
        times[stage["name"]] = time.monotonic() - start
    return times


def archive_contents(llvm_ar: Path, objcopy: str, archive: Path, scratch: Path) -> list[tuple[str, str]]:
    """Each member's name and the hash of its contents without debug info, which
    holds build-directory paths."""
    if scratch.exists():
        shutil.rmtree(scratch)
    scratch.mkdir(parents=True)
    names = subprocess.run(
        [str(llvm_ar), "t", str(archive)], check=True, capture_output=True, text=True
    ).stdout.split()
    subprocess.run([str(llvm_ar), "x", str(archive)], check=True, cwd=scratch)
    contents = []
    for name in names:
        member = scratch / name
        stripped = scratch / (name + ".stripped")
        subprocess.run([objcopy, "--strip-debug", str(member), str(stripped)], check=True)
        contents.append((name, sha256_of(stripped)))
    return contents


def compare(reference: Path, built: Path, toolchain: Path, *, objcopy: str, scratch: Path) -> list[str]:
    """Differences between the reference install and a recipe build: missing or
    extra files, files that differ, and archive members that differ once debug
    info is stripped. An empty list means they match."""
    problems = []
    ref_files = {p.relative_to(reference) for p in installed_files(reference)}
    new_files = {p.relative_to(built) for p in installed_files(built)}
    problems += [f"missing from the recipe build: {p}" for p in sorted(ref_files - new_files)]
    problems += [f"only in the recipe build: {p}" for p in sorted(new_files - ref_files)]
    llvm_ar = toolchain / "bin" / "llvm-ar"
    for rel in sorted(ref_files & new_files):
        a, b = reference / rel, built / rel
        if rel.suffix == ".a":
            ca = archive_contents(llvm_ar, objcopy, a, scratch / "a")
            cb = archive_contents(llvm_ar, objcopy, b, scratch / "b")
            if [n for n, _ in ca] != [n for n, _ in cb]:
                problems.append(f"{rel}: members differ")
            else:
                problems += [f"{rel}({n}) differs" for (n, x), (_, y) in zip(ca, cb) if x != y]
        elif rel.suffix == ".o":
            sa, sb = scratch / "a.o", scratch / "b.o"
            scratch.mkdir(parents=True, exist_ok=True)
            subprocess.run([objcopy, "--strip-debug", str(a), str(sa)], check=True)
            subprocess.run([objcopy, "--strip-debug", str(b), str(sb)], check=True)
            if sha256_of(sa) != sha256_of(sb):
                problems.append(f"{rel} differs")
        elif sha256_of(a) != sha256_of(b):
            problems.append(f"{rel} differs")
    return problems
