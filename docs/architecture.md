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
come later as an opt-in (#17), after the first toolchain is published. The yam docs estimate the gain at 10–20% of compile time and the cost at
two to three times the build. Neither figure has been measured here.

### Building it: `scripts/build_toolchain.py` (Decided, #1)

`toolchain.toml` pins what to build: the family, the `<build>` number, the LLVM
release by tag, commit and source checksum, and the glibc release linked into the
tools (#2, "Host portability" below). The script runs seven steps, each available
on its own with `--steps`:

| Step | What it does |
|---|---|
| `fetch` | downloads the LLVM and glibc source tarballs and refuses each unless its SHA-256 matches `toolchain.toml` |
| `extract` | unpacks them under `work/src/` |
| `sysroot` | builds glibc with GCC and installs it, with the kernel headers, into `work/sysroot/glibc-<version>/` |
| `configure` | runs CMake with the flags below |
| `build` | `ninja install-distribution-stripped`: builds and installs only the distribution components, without symbols |
| `runtimes` | builds the host triplet's runtimes with LLVM's CMake build, exports their recipe into `src/recipes/` with the sources it reads in `src/runtimes/`, and proves it ("Recipes from LLVM's runtimes build" below) |
| `finish` | ships glibc's source, copies the license notices to `licenses/`, fails unless every tool is static, and writes `yam-toolchain.json` |

```bash
python3 scripts/build_toolchain.py --cc clang --cxx clang++ --gcc gcc --linker lld
```

It needs Python 3.11 or newer (standard library only), CMake, Ninja, Clang and LLD
to build LLVM, GCC, Make, GNU awk and Bison to build glibc, and `llvm-objcopy` (from
any LLVM) to check the runtimes recipe. It runs the same way
locally and in CI. Everything it writes goes under `work/`, and the toolchain
installs to `work/install/<toolchain>/` unless `--prefix` says otherwise.
* `--cc` and `--cxx` must be Clang: it builds LLVM against the sysroot with
  `--sysroot` and `--gcc-install-dir`. Ubuntu's GCC isn't configured for a sysroot
  and quietly links the host's own glibc instead.
* `--gcc` builds glibc (glibc builds only with GCC), and its static libstdc++ and
  libgcc are linked into the tools.
* `--kernel-headers` is where the Linux kernel headers are (default
  `/usr/include`). They only affect the build, never which systems the tools run on.
  Pinning them comes with M2, which ships kernel headers anyway.

### CMake configuration (Decided, #1)

```bash
cmake -G Ninja -S llvm-project-23.1.6.src/llvm -B build \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX=<prefix> \
  -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ \
  -DCMAKE_C_FLAGS="--sysroot=<sysroot> --gcc-install-dir=<GCC's library directory>" \
  -DCMAKE_CXX_FLAGS="--sysroot=<sysroot> --gcc-install-dir=<GCC's library directory>" \
  -DCMAKE_EXE_LINKER_FLAGS=-static \
  -DLLVM_BUILD_STATIC=ON \
  -DLLVM_ENABLE_PROJECTS="clang;lld;clang-tools-extra" \
  -DLLVM_TARGETS_TO_BUILD="X86;AArch64;RISCV" \
  -DLLVM_DISTRIBUTION_COMPONENTS="clang;clang-resource-headers;lld;clang-scan-deps;llvm-ar;llvm-ranlib;clangd" \
  -DLLVM_ENABLE_ASSERTIONS=OFF \
  -DLLVM_INCLUDE_TESTS=OFF \
  -DLLVM_INCLUDE_BENCHMARKS=OFF \
  -DLLVM_INCLUDE_EXAMPLES=OFF \
  -DLLVM_INCLUDE_DOCS=OFF \
  -DLLVM_ENABLE_ZLIB=OFF \
  -DLLVM_ENABLE_ZSTD=OFF \
  -DLLVM_ENABLE_LIBXML2=OFF \
  -DLLVM_ENABLE_LIBEDIT=OFF \
  -DLLVM_ENABLE_LIBPFM=OFF \
  -DLLVM_ENABLE_Z3_SOLVER=OFF \
  -DLLVM_FORCE_VC_REPOSITORY=https://github.com/llvm/llvm-project.git \
  -DLLVM_FORCE_VC_REVISION=<the pinned commit> \
  -DLLVM_PARALLEL_COMPILE_JOBS=<about one per 2 GiB of memory, at most one per CPU> \
  -DLLVM_PARALLEL_LINK_JOBS=<about one per 4 GiB of memory> \
  -DLLVM_USE_LINKER=lld
```

* **Every tool is static** (`LLVM_BUILD_STATIC`), linked with the sysroot's glibc
  and GCC's libstdc++ and libgcc ("Host portability" below). `-static` is also in
  `CMAKE_EXE_LINKER_FLAGS`, so CMake's own compiler checks link the same way: a
  dynamic link would look for the host's `libgcc_s.so.1` inside the sysroot.
* `LLVM_TARGETS_TO_BUILD` covers every Tier 1 and Tier 2 architecture
  ([platforms.md](platforms.md)), so one host toolchain can cross-compile to all of
  them.
* **No optional system libraries** (zlib, zstd, libxml2, libedit, libpfm, Z3):
  there are none in the sysroot to link statically. The costs: no
  compressed debug sections, and `llvm-mt` isn't built, because it needs libxml2.
  `llvm-mt` is an M4 tool for Windows; how to build it is decided then.
* **No `LLVM_ENABLE_RUNTIMES`.** The runtimes come from recipes (#3), never from
  this build.
* **Clang's defaults stay upstream's** (no `CLANG_DEFAULT_CXX_STDLIB`,
  `CLANG_DEFAULT_LINKER` and so on). yam passes the standard library, linker and
  runtimes explicitly for each target triplet.
* **`clang --version` names the upstream commit**, from `toolchain.toml`. Without
  `LLVM_FORCE_VC_*`, LLVM's build asks git and stamps the commit of whatever
  repository the sources sit in: the first build reported this repo's.
* **Compiles and links are capped by memory**, not only by CPUs. With GCC 13, some
  LLVM sources need over 2 GiB each to compile: on a 12-CPU, 11 GiB machine, 12
  parallel compiles ran out of memory after 2 h (`RISCVInstructionSelector.cpp`).
  `--compile-jobs` and `--link-jobs` override the caps.
* **Each tool links LLVM statically.** Building with one shared `libLLVM` instead
  (`LLVM_LINK_LLVM_DYLIB`) would make the toolchain smaller. That's a later size
  optimization; the tools are 333 MB together (below).

`install-distribution-stripped` installs only the listed components:
`clang` brings its `clang++`, `clang-cpp` and `clang-cl` names, `lld` its `ld.lld`,
`ld64.lld`, `lld-link` and `wasm-ld` names, and `llvm-ranlib` is a name for
`llvm-ar` (checked in both builds, below).

### Static build (measured, #2)

`llvm-23.1.6-1`, built on 2026-11-29 from a fresh build tree with
`/usr/bin/time -v python3 scripts/build_toolchain.py --cc clang --cxx clang++ --gcc /usr/bin/gcc --linker lld`
on the same machine as the first build, with Homebrew Clang and LLD 23.1.6
building LLVM, GCC 13 building glibc 2.44, and 5 compile jobs:

| | |
|---|---|
| Installed size | 333 MB: `clang-23` 120 MB, `lld` 78 MB, `clangd` 57 MB, `clang-scan-deps` 37 MB, `llvm-ar` 19 MB; glibc's source (`src/`) 20 MB; licenses 284 KB |
| Build time | glibc sysroot 2 min 0 s; LLVM 44 min 59 s (13,457 s user, 498 s system) |
| Peak memory of one process | 1.9 GB |
| Static | every tool is `statically linked, for GNU/Linux 3.2.0`; `finish` checks that none asks for a dynamic loader |
| Check | in an unprivileged chroot holding only the toolchain (no libc, no loader, no `/dev`, empty environment): `clang` compiles, `llvm-ar`/`llvm-ranlib` archive, `ld.lld` links a freestanding program that runs, `clang-scan-deps -format=p1689` scans a module, and `clangd` answers `initialize`. With no `HOME`, `clang` still works; a `~user` path fails with an ordinary error. On the host, a hello-world built with `clang++ -fuse-ld=lld` runs |

Of the 333 MB, 311 MB is the five tools, each with its own copy of LLVM linked in.
The total is `du`'s, so MiB of disk space; "CI build" below has exact sizes and the
download size. #12 reduces the total if necessary before M5 adds more tools.

This build was faster than the first one, but the two can't be compared: the first
used GCC and was interrupted, and neither ran on an idle machine for timing. CI's
timings are in [ci.md](ci.md).

### CI build (measured, #4)

`llvm-23.1.6-1` as built by `.github/workflows/build.yml`, now with the runtimes'
sources and recipes (#3). Sizes are from the `package` step's JSON report, in bytes
of files (1 MB = 1,000,000 bytes):

| | |
|---|---|
| Download size | **105 MB** (104,741,259 bytes), `.tar.zst` at zstd level 19 |
| Installed size | **365 MB** (364,672,095 bytes); 372 MB (355 MiB) on disk, by `du` |
| Tools | 312 MB: `clang-23` 120.3 MB, `lld` 78.3 MB, `clangd` 57.3 MB, `clang-scan-deps` 36.8 MB, `llvm-ar` 19.1 MB |
| Sources for target triplets | 16.8 MB: `src/runtimes/` 16.3 MB, `src/recipes/` 0.6 MB |
| glibc's source (`src/glibc/`) | 20.6 MB |
| Clang's resource headers (`lib/`) | 15.1 MB |
| Licenses | 0.3 MB |

### First build (measured, #1)

Before #2, with the tools linked dynamically against the host's glibc 2.39.
`llvm-23.1.6-1`, built on 2026-11-28 with
`/usr/bin/time -v python3 scripts/build_toolchain.py --cc /usr/bin/gcc --cxx /usr/bin/g++ --linker lld`
on WSL2 Ubuntu 24.04 (glibc 2.39), 12 CPUs, 11 GiB of memory, GCC 13, lld 23.1.6,
CMake 4.5.0, Ninja 1.13.2:

| | |
|---|---|
| Installed size | 376 MB: `clang-23` 153 MB, `lld` 93 MB, `clangd` 67 MB, `clang-scan-deps` 45 MB, `llvm-ar` 19 MB, plus resource headers and licenses |
| Build tree | 1.5 GB part way through the build; the final size wasn't measured |
| Build time | not measured cleanly. The first run used 12 compile jobs and ran out of memory after 2 h 02 min, at step 3,596 of 4,417; it was resumed with 5 compile jobs and took another 15 min 55 s. CPU time: 72,400 s user, 12,600 s system in all |
| Peak memory of one process | 5.4 GB, during the resumed run |
| Check | `clang++ --version` names `llvmorg-23.1.6`'s commit; a hello-world built with `clang++ -fuse-ld=lld` runs (with the host's libstdc++, until the runtimes recipes exist, #3) |

Clean, uninterrupted build times are in [ci.md](ci.md).

### Recipes from LLVM's runtimes build (Decided, #3)

The recipes come from LLVM's own CMake build of the runtimes, so they match what
upstream builds. The format is in [targets.md](targets.md). For each target triplet,
the `runtimes` step (`scripts/runtimes.py`):
1. **Builds the runtimes with CMake**, from `llvm-project/runtimes` with the
   toolchain just built: compiler-rt first, installed as a resource directory, then
   libc++, libc++abi and libunwind against it. This is the reference.
2. **Exports the recipe from the build's Ninja files.**
   * Each installed archive's members come from `ninja -t query`, and each object's
     compile command from `ninja -t commands -s`. That covers `crtbegin.o`, which
     CMake builds with a custom command that `compile_commands.json` leaves out.
     (The compile database also lists objects that aren't built, such as libc++'s
     shared library's.)
   * Each installed file is traced by content: to a source file, or else to a
     generated file shipped with the recipe.
   * Every file the compiles read, from Ninja's deps log, is shipped in
     `src/runtimes/`, and nothing else.
3. **Proves the recipe twice:**
   * built from the reference's own source tree, every installed file must match
     the reference, archives member by member, once debug info (which holds build
     directories) is stripped
   * built from the shipped sources, it must succeed, so nothing a compile reads is
     missing from the toolchain

For `x86_64-linux-gnu`: 282 compiles, 11 flag sets, 2,313 source files (16 MB, 22 MB on disk), a
377 KB recipe and 6 generated files. The step takes 55 s, with the CMake build and
both recipe builds. Built from shipped sources, the 22 objects that embed source
paths through `__FILE__` differ from the reference; built from the reference's own
tree, nothing differs.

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
├── lib/clang/23/include/               # Clang resource headers
├── src/
│   ├── runtimes/                       # the runtime sources the recipes read
│   ├── recipes/<triplet>.json          # how yam builds them for each target triplet
│   ├── recipes/<triplet>/files/        # files the runtimes' CMake build generates
│   └── glibc/glibc-<version>.tar.xz    # the glibc linked into the tools (LGPL 2.1)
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

`src/` is 37.5 MB ("CI build" above). The size of `libc/` isn't measured yet.

## Packaging (Decided, #7)

* One tarball per host (`.tar.zst`), pushed with `oras` as one manifest of the image
  index `ghcr.io/yet-another-make/toolchains:<toolchain>`, with the platform set to
  the host's OS and architecture. [ci.md](ci.md), "Published format", has the details.
* The same files always give the same tarball: every file gets the LLVM commit's date
  (`commit_date` in `toolchain.toml`), no owner and normalized permissions, and
  `yam-toolchain.json` records nothing that varies between builds.
* Provenance: see [ci.md](ci.md).

## Host portability (Decided, #2)

**The Linux tools are static, linked with a recent glibc** (2.44 in `llvm-23.1.6-1`),
so they run on any x86_64 Linux with kernel 3.2 or newer, whatever C library it has,
or none. That covers RHEL 7 (kernel 3.10), Alpine and minimal containers; so far
it's been checked in a chroot with no C library, not on those systems themselves. This is separate from which
glibc versions the toolchain builds programs for, which yam's stubs decide.

Why this over the alternatives:

| Option | Runs on | Cost |
|---|---|---|
| **Static, with glibc (chosen)** | any Linux, kernel 3.2+ | glibc's source ships with the toolchain (LGPL 2.1, below); NSS and `dlopen` don't work in a static binary, and LLVM needs neither (below) |
| Dynamic, built in a glibc 2.28 container (like `manylinux_2_28`) | glibc 2.28 and newer only | a container to build in; yam would have to check the host's glibc before installing, or the tools fail with a loader error |
| Static, with musl | any Linux | a C++ library has to be built for musl first; no speed gain (below). It would drop glibc's source and the LGPL terms |
| glibc shipped as shared libraries | any Linux | the loader's path is absolute, so `yam toolchain install` would have to rewrite every tool's ELF header |

* **musl isn't too slow, but it isn't faster either.** Relinking `clang-23` with
  mimalloc and musl's string functions put it within a few percent of glibc with
  mimalloc on debug builds and on `std.pcm`; at `-O2` the results were too noisy to
  separate. mimalloc works with either, by coming first on the link line. What musl
  would save is size: glibc's source is 20.6 MB of already compressed data, about 20%
  of the 105 MB download. Weigh that in #12. The figures and method are in #17; a full
  musl build hasn't been measured.
* **glibc is the newest release when the toolchain is built**, pinned in
  `toolchain.toml` by checksum. Its signature was checked against the GNU keyring.
  A newer glibc doesn't narrow where the tools run: its minimum kernel (3.2 for
  x86_64) is what matters, and it's recorded in `yam-toolchain.json`.
* **glibc is configured without SELinux and libgd** (`--without-selinux
  --without-gd`). Only `nscd`, `makedb` and `memusagestat` use them, and none ships.
* **NSS and `dlopen`.** LLVM calls NSS twice: `getpwuid_r` to find the home
  directory when `HOME` isn't set, and `getpwnam_r` to expand `~user`. In a static
  binary, both fail cleanly on a system without glibc. With no `HOME`, `clang` works
  (checked above). The toolchain uses no `dlopen` plugins.
* **The LGPL's conditions** for statically linking glibc (§6):
  * glibc's unmodified source ships in the toolchain, as `src/glibc/glibc-<version>.tar.xz`
  * `licenses/glibc/` holds its license files and a `NOTICE` saying the tools contain
    glibc, and how to relink them with a modified one: rebuild from this repo's
    public script and pins
  * libstdc++ and libgcc are under the GCC Runtime Library Exception, which asks
    nothing for static linking
