# Target Triplets

Nothing is published per target triplet. A toolchain carries what's needed to
build any target triplet it supports, and `yam target install <triplet>` compiles
it locally, offline. This doc describes what the toolchain must carry for that, and
what an installed target triplet contains. yam's
[`docs/toolchains.md`](https://github.com/MarkBoisvert/yet-another-make/blob/main/docs/toolchains.md)
defines the user-facing side: target triplets, full targets, glibc versions and the
`yam target` commands.

## The rule behind the design

**Everything built for the same full target links together.** A full target is a
target triplet with everything that affects linking filled in, for example
`aarch64-linux-gnu2.28-libcxx22`:
* architecture and OS
* libc and its version
* C++ standard library, its ABI version and major version
* ABI-affecting variants

libc++'s hardening modes are ABI-compatible, so they aren't part of it. The libc++
version is always the toolchain's own.

## What an installed target triplet contains

`yam target install` writes this to
`~/.yam/targets/<toolchain>/<triplet>/`:

```text
<triplet>/
├── libcxx/
│   ├── include/c++/v1/         # libc++ headers, with this triplet's __config_site
│   ├── include/                # libunwind's headers
│   ├── lib/                    # libc++.a, libc++abi.a, libunwind.a, libc++experimental.a,
│   │                           # libc++.modules.json
│   └── share/libc++/v1/        # std.cppm, std.compat.cppm and their parts
├── compiler-rt/                # this triplet's Clang resource directory:
│   ├── include/                #   Clang's resource headers, and compiler-rt's own
│   └── lib/<clang triple>/     #   builtins, crtbegin/crtend, the profile runtime
├── libc/                       # musl and mingw-w64 only: the C library, built statically
└── yam-target.json             # triplet, toolchain version and digest, recipe, flags
```

* libc++ is built **with debug info**, so a debugger can step into `std::` code.
* yam finds the `std` module sources through this triplet's
  `libcxx/lib/libc++.modules.json` directly, not through `clang++
  -print-file-name`.
* There's **no `modules/` directory**: nothing ever contains `std.pcm` or
  `std.compat.pcm`.
* glibc link stubs aren't here. yam generates them on first use for each glibc
  version, under `~/.yam/targets/stubs/<triplet>/<glibc version>/`, shared by all
  toolchains.

### How a program uses an installed triplet (Decided, #3)

**Each installed triplet has its own Clang resource directory**, `compiler-rt/`:
Clang's resource headers, copied from the toolchain, plus that triplet's
compiler-rt. yam passes `-resource-dir=<triplet>/compiler-rt` to every compile and
link (and to `clang-scan-deps` and `clangd` through the compile commands). Clang then
finds the builtins, `crtbegin.o` and the sanitizer and profile runtimes the way it
always does, so `-fsanitize=` and `-fprofile-instr-generate` keep working with no
flags of yam's own. Explicit flags were the other option; they'd mean
re-implementing the driver's choice of runtime libraries for every
`-fsanitize` and profiling option.

The cost: each triplet copies the resource headers, 16 MB for LLVM 23.

The recipe's `use` lists the exact flags (`--target`, `-resource-dir`,
`-nostdinc++ -isystem <triplet>/libcxx/include/c++/v1`; for links, `-fuse-ld=lld
--rtlib=compiler-rt --unwindlib=libunwind -nostdlib++` and the three libraries),
so yam doesn't hard-code them. A program built this way uses no libgcc and no
libstdc++: dynamically linked, it needs only `libc.so.6` and `libm.so.6`.

## Recipes (Decided, #3)

A recipe is the data yam needs to build one target triplet's runtimes with its own
engine, with no CMake. It's exported from LLVM's own CMake build of the runtimes,
and proven against it ([architecture.md](architecture.md), "Recipes from LLVM's
runtimes build").

A toolchain ships, for each triplet it can build:
* `src/recipes/<triplet>.json`: the recipe
* `src/recipes/<triplet>/files/`: files the CMake build generates, installed as-is:
  `__config_site`, `module.modulemap`, `libcxx.imp`, `libc++.modules.json`,
  `std.cppm` and `std.compat.cppm`
* `src/runtimes/`: the runtime source files the recipe reads, under their
  `llvm-project` paths, and nothing else (2,313 files, 16 MB, or 22 MB on disk, for
  `x86_64-linux-gnu`)

### Format (version 1)

```json
{
  "format": 1,
  "triplet": "x86_64-linux-gnu",
  "clang_triple": "x86_64-unknown-linux-gnu",
  "toolchain": "llvm-23.1.6-1",
  "libc": {"name": "glibc", "headers": "host"},
  "variables": {"toolchain": "...", "src": "...", "recipe": "...", "out": "...", "obj": "..."},
  "use": {"compile": ["..."], "link": ["..."], "modules": "${out}/libcxx/lib/libc++.modules.json"},
  "stages": [
    {
      "name": "compiler-rt",
      "trees": [{"from": "${toolchain}/lib/clang/23/include", "to": "${out}/compiler-rt/include"}],
      "files": [{"from": "${src}/compiler-rt/include/profile/InstrProfData.inc", "to": "${out}/compiler-rt/include/profile/InstrProfData.inc"}],
      "flag_sets": [["--target=x86_64-unknown-linux-gnu", "-O3", "..."]],
      "compiles": [{"driver": "clang", "flags": 0, "source": "${src}/compiler-rt/lib/builtins/absvdi2.c", "object": "${obj}/compiler-rt/.../absvdi2.c.o"}],
      "archives": [{"output": "${out}/compiler-rt/lib/x86_64-unknown-linux-gnu/libclang_rt.builtins.a", "members": ["${obj}/compiler-rt/.../absvdi2.c.o"]}],
      "objects": [{"from": "${obj}/compiler-rt/.../clang_rt.crtbegin.o", "to": "${out}/compiler-rt/lib/x86_64-unknown-linux-gnu/clang_rt.crtbegin.o"}]
    }
  ]
}
```

* **Variables.** Every path starts with one of five variables, which yam sets:
  `${toolchain}` (the installed toolchain), `${src}` (its `src/runtimes/`),
  `${recipe}` (`src/recipes/<triplet>/`), `${out}` (the installed triplet) and
  `${obj}` (a scratch directory). The export fails if any absolute path is left.
* **Stages run in order**, and each one's steps run in this order:
  1. `trees`: copy a directory
  2. `files`: copy each file (headers first, so compiles read the installed copies)
  3. `compiles`: run `${toolchain}/bin/<driver> <flags> -c <source> -o <object>`,
     in parallel, with `${obj}` as the working directory. `flags` indexes the
     stage's `flag_sets`, so the flags many files share are stored once
  4. `archives`: `llvm-ar rcs <output> <members...>`, members in order
  5. `objects`: copy a compiled object to where it's installed (`crtbegin.o`)
* **Stages for Linux triplets:** `compiler-rt` (builtins, `crtbegin`/`crtend`, the
  profile runtime), then `libcxx` (libc++, libc++abi, libunwind, static only, ABI
  version 1, with the `std` modules), built against the first stage's resource
  directory so it uses compiler-rt instead of libgcc.
* **Debug info:** libc++, libc++abi and libunwind are built with `-g`, so a debugger
  can step into them.
* **`libc`:** the C library headers the recipe compiles against. `"host"` for
  M1's `x86_64-linux-gnu`: the build machine's glibc headers. M2 replaces it with
  the toolchain's own glibc headers at the lowest supported version, so one install
  serves every supported version.
* **Not in the first recipe:** compiler-rt's sanitizers, libFuzzer, XRay, MemProf,
  ORC and GWP-ASan. Each is its own follow-up. The sanitizers also need their
  generated `.syms` files.
* **Open:** objects embed `${src}`'s real path, through `__FILE__` in abort and
  assertion messages and through debug info, so two machines' installs differ.
  `-ffile-prefix-map` would fix the first, at the cost of debuggers no longer
  finding the sources without a source-path setting.

## glibc

* **Headers:** one set, from the newest supported glibc. Code calling something
  newer than the chosen glibc version fails at link time, with yam's explanation.
  Headers guarded by glibc version, as Zig has, could catch it at compile time
  later.
* **Symbol table:** every glibc symbol, per architecture, with the glibc version
  that added it and its symbol version (`memcpy@GLIBC_2.2.5`,
  `memcpy@GLIBC_2.14`). yam generates stub libraries for the chosen version from it,
  and never links against the system's libc. Where it comes from is open: Zig has a
  tool and data for this, and its repo is MIT-licensed, but reuse hasn't been
  checked.
* **Supported versions:** from the lowest that the symbol table and libc++ allow, to
  the newest in the symbol table. libc++'s own minimum glibc version hasn't been
  checked yet. It may be above 2.17.
* **The default glibc** is the oldest glibc among the Linux distribution releases in
  their vendor's standard support, on the day the toolchain's LLVM major version is
  released (the distributions are in [platforms.md](platforms.md)). It's glibc 2.28
  today, set by RHEL 8. It changes only with a new LLVM major version, never with a
  `<build>` bump, and never goes down. It's recorded in `yam-toolchain.json`.
* **Minimum Linux kernel version:** set by the same policy (RHEL 8 means 4.18),
  recorded in `yam-toolchain.json`.

## Platform SDKs that can't be shipped

* **macOS:** Apple's SDK license doesn't allow redistributing the SDK. macOS target
  triplets use the SDK from the Xcode Command Line Tools (`xcrun --show-sdk-path`),
  so cross-compiling to macOS from Linux or Windows isn't supported. Zig ships macOS
  libc headers and link stubs; whether this project may do the same hasn't been
  checked.
* **Windows, MSVC ABI (`*-windows-msvc`):** the Windows SDK and the MSVC STL can't
  be redistributed. These target triplets need Visual Studio or the Build Tools, and
  use the MSVC STL instead of libc++.
* **Windows, MinGW (`*-windows-mingw_ucrt`):** mingw-w64's headers and C runtime can
  be shipped, so these target triplets are complete, including for cross-compiling
  from Linux.

## Measured build costs

What `yam target install` costs. Measured on 2026-11-29 for `x86_64-linux-gnu`, by
`scripts/build_toolchain.py --steps runtimes` (the recipe times are its build from
the shipped sources) and, for `std.pcm`, `clang++ -std=c++23 --precompile std.cppm`.
WSL2 Ubuntu 24.04, 12 CPUs, with the static `llvm-23.1.6-1` and every compile in
parallel. One run each, on a machine that wasn't idle, so treat them as rough.

The last column is from CI's hosted runner (`ubuntu-24.04`, 4 CPUs), by the same step
in the two runs [ci.md](ci.md) lists.

| Step | yam's figure | Measured here | On a hosted runner |
|---|---|---|---|
| `std.pcm` from `std.cppm`, one standard | ~2 s | 1.7 s (C++23) | not measured |
| `libc++.a` + `libc++abi.a` + `libunwind.a`, one triplet | ~20–30 s | 14.2 s from the recipe (11.9 s with CMake) | 21.5 s and 23.1 s from the recipe (24.0 s and 26.6 s with CMake) |
| compiler-rt, one triplet | none | 0.9 s from the recipe, builtins, crt and profile only (0.6 s with CMake) | 1.4 s from the recipe in both runs (1.5 s with CMake) |
| musl, one triplet | none | not measured | not measured |
| glibc stubs, one version | none | not measured | not measured |

## Implication

* **`std.pcm` isn't worth shipping, and shipping it would be harmful.** Even if
  it's as cheap to build as yam's figure says, a `.pcm` is only valid for the exact
  Clang version and compile flags that made it. A key of toolchain version and
  triplet can't capture that, so a shipped `.pcm` would break in ways that are hard
  to spot. yam builds it in each project's build directory and tracks it like any
  object file, so a no-op build never rebuilds it.
* **The compiled runtimes are worth installing once.** They take longer to build
  and have an ordinary, stable ABI, so `yam target install` builds them once per
  toolchain and triplet. A prebuilt download could later become an option of that
  command, if the install time turns out to matter.
