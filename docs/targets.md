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
`~/.yam/targets/<toolchain-version>/<triplet>/`:

```text
<triplet>/
├── libcxx/
│   ├── include/c++/v1/         # libc++ headers, with this triplet's __config_site
│   ├── lib/                    # libc++.a, libc++abi.a, libunwind.a, libc++.modules.json
│   └── share/libc++/v1/        # std.cppm, std.compat.cppm and their parts
├── compiler-rt/                # builtins, crtbegin/crtend, sanitizers, libFuzzer, profile runtime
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

**Open:** Clang looks for compiler-rt in its resource directory
(`lib/clang/<major>/lib/<triplet>/`), which is in the toolchain. How yam points it at
the installed triplet's `compiler-rt/` is decided with the first recipe. The options
are a per-triplet resource directory or explicit flags.

## Recipes (Proposed)

A recipe is the data yam needs to build one target triplet's runtimes with its own
engine, with no CMake:
* each runtime's source files, with each file's compile flags, include
  directories and defines
* the archives to produce, and which objects go in each
* generated files to install as-is: `__config_site`, `libc++.modules.json`
* the glibc version they're built against: the lowest the toolchain supports, so
  one install serves every supported version

Recipes are exported from LLVM's CMake build of the runtimes and proven by building
from them in CI ([architecture.md](architecture.md)). The format is settled by the
first-milestone recipe issue.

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

yam's docs give these figures, but the commands that measured them weren't
recorded. They must be measured again here, with the command and machine, before
anything relies on them. They're what `yam target install` costs.

| Step | yam's figure | Measured here |
|---|---|---|
| `std.pcm` from `std.cppm`, one standard | ~2 s | not measured |
| `libc++.a` + `libc++abi.a` + `libunwind.a`, one triplet | ~20–30 s | not measured |
| compiler-rt, one triplet | none | not measured |
| musl, one triplet | none | not measured |
| glibc stubs, one version | none | not measured |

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
