# Architecture

How a toolchain is built, what it contains, and how it's laid out once installed.
The contract this must meet is yam's
[`docs/toolchains.md`](https://github.com/MarkBoisvert/yet-another-make/blob/main/docs/toolchains.md).
Anything here marked **Proposed** isn't built yet.

## One artifact: the toolchain

This repo publishes only **toolchains**. A toolchain holds what runs on the host
(the compiler, the linker and the tools around them), plus everything yam needs to
build any supported target triplet itself:
* runtime sources
* build recipes
* libc headers
* glibc's symbol table

`yam target install` does that build locally, offline ([targets.md](targets.md)).
Nothing is published per target triplet.

What's compiled per target triplet (libc++, libc++abi, libunwind, compiler-rt and,
later, libomp) is never shipped compiled in a toolchain, not even for the host. That
keeps one way of finding libc++ for host and cross builds alike.

## Host tools

Each tool is an LLVM install component (`LLVM_DISTRIBUTION_COMPONENTS`), so adding
one changes what's installed, not how the toolchain is built. Milestones are the
ones in [roadmap.md](roadmap.md).

### Building (M1)

| Component | Why |
|---|---|
| `clang`, `clang++` | the compiler drivers |
| `lld` (`ld.lld`, `ld64.lld`, `lld-link`) | the linker, for every target format |
| `clang-scan-deps` | yam's batched P1689 module scan |
| `llvm-ar`, `llvm-ranlib` | yam archives static libraries with `llvm-ar rcs`, found next to `clang++` (yam's `src/toolchain/mod.rs`). Without it, yam falls back to the host's `ar`, which isn't pinned |
| Clang resource headers (`lib/clang/<major>/include/`) | `stddef.h`, intrinsics headers |
| `clangd` | editing; it must be the same version as the compiler, especially for modules |
| License and third-party notices | required by LLVM's license |

### Module interfaces (M3)

| Component | Why |
|---|---|
| `yam-iface` | public-interface extraction at `yam publish` (yam's `docs/modules.md`). Built here with LibTooling, against the same LLVM. |

### Other hosts (M4)

| Component | Why |
|---|---|
| `clang-cl` | the MSVC-compatible driver: another name for `clang`, free to ship; for porting MSVC projects and MSVC-ABI builds |
| `llvm-lib`, `llvm-rc`, `llvm-mt` | Windows static libraries, resources and manifests, without falling back to the Windows SDK's tools |
| `llvm-dlltool` | import libraries for the MinGW target triplets |
| `dsymutil` | macOS debug info lives in a separate `.dSYM`; LLDB needs it there |

### Developer tools (M5)

| Component | Why |
|---|---|
| `lldb`, `lldb-server` | debugging, locally and on a remote machine |
| `lldb-dap` | the Debug Adapter Protocol server editors use to drive LLDB |
| `clang-format` | formatting; its behavior shifts between releases, so it's pinned too |
| `clang-tidy`, `clang-apply-replacements` | linting, and applying its fixes across many files |
| `git-clang-format`, `run-clang-tidy` | format only changed lines; lint a whole project. Python scripts, so they need a Python on the host |
| `llvm-symbolizer` | file and line numbers in sanitizer stack traces; the sanitizers look for it next to `clang` |
| `llvm-cxxfilt` | demangling names in linker errors and logs |
| `llvm-nm`, `llvm-objdump`, `llvm-readobj`/`llvm-readelf`, `llvm-size` | inspecting objects and binaries when a build goes wrong |

### When yam needs them

| Component | For |
|---|---|
| `llvm-strip`, `llvm-objcopy` | the opt-in strip of release binaries, on every target format |
| `llvm-profdata`, `llvm-cov` | coverage reports, and PGO of users' own projects |
| `llvm-dwp` | split DWARF, if yam uses it to speed up large debug links |

**Open for M5:** LLDB's Python scripting needs a matching Python library at run
time. Bundling one is a real cost; building without it limits LLDB.

## What's needed to build target triplets

| Part | Why | Milestone |
|---|---|---|
| Runtime sources: libc++, libc++abi, libunwind, compiler-rt (later libomp) | `yam target install` compiles them | M1 (host), M2 |
| **Build recipes** | each runtime's sources and flags per target triplet, as data yam runs with its own engine, so users need no CMake ([targets.md](targets.md)) | M1 (host), M2 |
| glibc headers, from the newest supported glibc | compiling for glibc target triplets | M2 |
| **glibc's symbol table** | every symbol and the glibc version that added it; yam generates link stubs for the chosen version | M2 |
| Linux kernel headers | the kernel API glibc and musl programs compile against | M2 |
| musl source | musl target triplets link the C library statically | M2 |
| mingw-w64 headers and C runtime source | MinGW target triplets ship complete | M4 |

## Build: single-stage (Decided)

The toolchain is built once with the build host's own compiler, with no PGO and no
LTO bootstrap. This gives a correct, usable Clang. A two-stage PGO + LTO build makes
the shipped `clang` faster, but it multiplies the build's time and memory. It may
come later as an opt-in, once single-stage builds run in CI and both can be
measured. The yam docs estimate the gain at 10–20% of compile time and the cost at
two to three times the build. Neither figure has been measured here.

### CMake configuration (Proposed)

From an `llvm-project` checkout pinned to the release tag (`llvmorg-22.1.8`):

```bash
cmake -G Ninja -S llvm-project/llvm -B build \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX="$PWD/install" \
  -DLLVM_ENABLE_PROJECTS="clang;lld;clang-tools-extra" \
  -DLLVM_TARGETS_TO_BUILD="X86;AArch64;RISCV" \
  -DLLVM_ENABLE_ASSERTIONS=OFF \
  -DLLVM_INCLUDE_TESTS=OFF \
  -DLLVM_INCLUDE_BENCHMARKS=OFF \
  -DLLVM_INCLUDE_EXAMPLES=OFF \
  -DLLVM_DISTRIBUTION_COMPONENTS="clang;clang-resource-headers;lld;clang-scan-deps;llvm-ar;llvm-ranlib;clangd"
```

`LLVM_TARGETS_TO_BUILD` covers every Tier 1 and Tier 2 architecture
([platforms.md](platforms.md)), so one host toolchain can cross-compile to all of
them. `ninja install-distribution` installs only the listed components. The final
flag set is settled by the first-milestone build issue and recorded here.

### Recipes from LLVM's runtimes build (Proposed)

The recipes come from LLVM's own CMake build of the runtimes, so they match what
upstream builds. For each target triplet, this repo's CI:
1. Configures `llvm-project/runtimes` with the toolchain just built
   (`LLVM_ENABLE_RUNTIMES="libcxx;libcxxabi;libunwind;compiler-rt"`,
   `LIBCXX_INSTALL_MODULES=ON`, the triplet as the default target).
2. Exports each runtime's compile commands and generated files (`__config_site`,
   `libc++.modules.json`) into the recipe ([targets.md](targets.md)).
3. Builds the runtimes from the recipe with a small driver, and checks the result
   against CMake's own build of them. That's how a recipe is proven before it ships.

## Installed layout (Proposed)

A toolchain unpacks to `~/.yam/toolchain/<toolchain>/` as a normal LLVM install prefix,
so `clang++` finds its resource headers with no extra flags:

```text
<toolchain>/
├── bin/
│   ├── clang, clang++ -> clang
│   ├── ld.lld, ld64.lld, lld-link -> lld
│   ├── clang-scan-deps
│   ├── llvm-ar, llvm-ranlib -> llvm-ar
│   └── clangd
├── lib/clang/22/include/               # Clang resource headers
├── src/
│   ├── runtimes/                       # libc++, libc++abi, libunwind, compiler-rt source
│   └── recipes/<triplet>.json          # how yam builds them for each target triplet
├── libc/
│   ├── glibc/include/                  # glibc headers (newest supported)
│   ├── glibc/symbols                   # the symbol table
│   ├── linux/include/                  # kernel headers
│   └── musl/                           # musl source
├── licenses/                           # LLVM, glibc, musl, mingw-w64 licenses and notices
└── yam-toolchain.json                  # see below
```

`yam-toolchain.json` records:
* the version, the LLVM release tag and commit, the host, and the CMake flags
* the target triplets it supports
* the supported glibc versions and the default glibc
* the minimum Linux kernel version

The size of `src/` and `libc/` isn't measured yet.

## Packaging (Proposed)

* One tarball per host (`.tar.zst`), pushed with `oras` as one manifest of the image
  index `ghcr.io/yet-another-make/toolchains:<toolchain>`, with the platform set to
  the host's OS and architecture.
* Signing and provenance: see [ci.md](ci.md).

## Host portability (Open)

A Linux toolchain built on a recent distribution only runs where that glibc or a
newer one is present. Options: build in an older-glibc container (for example one
like Python's `manylinux_2_28` images), or link the tools statically. Decide in the
first-milestone build issue, and record the oldest glibc the tools themselves run on
in [platforms.md](platforms.md). That's separate from which glibc versions the
toolchain can build programs for.
