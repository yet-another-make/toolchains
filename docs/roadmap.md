# Roadmap

The plan of record for this repo. Issue `#N` here is a GitHub issue in
`yet-another-make/toolchains`, and `yam#N` is one in the yam repo. Numbers are added
when the issues are filed; M1's are filed (#1–#7).

What yam needs from this repo:
* **yam#30** (`yam toolchain install`) and **yam#32** (two-tier path resolution)
  are blocked until a toolchain is published. M1 unblocks them.
* **yam#31** (`yam target install`) needs a toolchain that carries runtime sources
  and recipes (M1, for the host), then glibc and musl data for Linux cross targets
  (M2).

## M0 — Foundation

* README, AGENTS.md, licenses, this roadmap, and the design docs (`architecture.md`,
  `targets.md`, `platforms.md`, `ci.md`).
* **The yam contract docs PR.** yam's `docs/toolchains.md`, `release.md`,
  `build.md`, `glossary.md`, `packages.md` and `roadmap.md` record what this repo
  follows:
  * toolchains only; target triplets are built locally by `yam target install`
  * full targets
  * glibc versions and the default glibc policy
  * the minimum kernel version
  * the SDK limits
  * the `llvm-ar` requirement

## M1 — First toolchain: Linux x86_64, `llvm-23.1.6-1`

Exit: `ghcr.io/yet-another-make/toolchains:llvm-23.1.6-1` is published for Linux x86_64,
its host recipe is proven, and yam's tests pass with it through `YAM_CXX`.

1. **#1 Build script: single-stage toolchain.**
   * Pinned `llvm-project` source (`llvmorg-23.1.6`, checksum verified).
   * Components: Clang, LLD, `clang-scan-deps`, `llvm-ar`/`llvm-ranlib`, `clangd`
     and the license notices ([architecture.md](architecture.md)).
   * Install only the distribution components, and write `yam-toolchain.json`.
   * Runs the same way locally and in CI.
2. **#2 Choose the Linux host baseline:** decided, the tools are static with a recent
   glibc (2.44) inside, so they run on any Linux with kernel 3.2 or newer
   ([platforms.md](platforms.md), [architecture.md](architecture.md) "Host
   portability"). glibc's source ships in the toolchain.
3. **#3 Recipe format and the host's recipe.** Done: the format is in
   [targets.md](targets.md); the `x86_64-linux-gnu` recipe for compiler-rt
   (builtins, crt, profile), libc++, libc++abi and libunwind is exported from LLVM's
   runtimes build, proven against it, and shipped with the runtime sources in `src/`.
   Each installed triplet gets its own Clang resource directory for compiler-rt.
4. **#4 CI build on a hosted runner, and its measured cost.** Done: about 45 minutes
   and 6.4 GiB of disk on a standard runner, so none of the fallbacks is needed
   ([ci.md](ci.md)).
   * A workflow builds the toolchain for Linux x86_64, then builds the host's
     runtimes from the recipe and checks them against CMake's build.
   * Upload the toolchain tarball as a workflow artifact.
   * Record the wall time and peak disk in [ci.md](ci.md), and the runtime build
     time in [targets.md](targets.md)'s "Measured build costs".
   * If the build doesn't fit in 6 hours, apply the fallbacks listed in ci.md.
5. **#5 Smoke test.** Done: `scripts/smoke_test.py`, run by CI on the packaged tarball
   ([ci.md](ci.md)). With the toolchain and the host's runtimes:
   * an `import std` program builds and runs
   * the triplet's `libc++.modules.json` resolves
   * a static library builds with the toolchain's `llvm-ar`
   * `clangd` starts and answers a request
6. **#6 Validate against yam.** Done: `scripts/validate_yam.py`, run by CI
   ([ci.md](ci.md)). With `YAM_CXX` and `YAM_CLANG_SCAN_DEPS` set to the
   toolchain, and the host's runtimes passed with flags, yam's own tests pass in CI,
   including its benchmark smoke project and the tinyxml2 porting test.
7. **#7 Publish to GHCR.** The workflow is done (`scripts/publish.py`,
   [ci.md](ci.md)) and rehearsed on every build; nothing is published yet.
   * On an `llvm-<version>-<build>` tag, push the toolchain with `oras` as the Linux x86_64
     manifest of `toolchains:<toolchain>`.
   * Fail if the tag already exists.
   * Attach a build-provenance attestation ([ci.md](ci.md)).
   * Pushing the first tag `llvm-23.1.6-1` needs the maintainer's approval.

## M2 — Linux target triplets

Exit: a toolchain can build programs for any supported glibc version and for musl,
on x86_64 and aarch64, with no system libc involved.

* **glibc symbol table**, per architecture, with symbol versions. Decide its source:
  Zig's data (check the license and how it's generated), or this repo's own tool.
* **glibc headers** (newest supported) and **Linux kernel headers**.
* **The supported glibc range** and **the default glibc** (the policy in
  [platforms.md](platforms.md)), plus **the minimum kernel version**, in
  `yam-toolchain.json`.
* **Check libc++'s minimum glibc version**, which sets the lowest supported version.
* **musl source** and recipes for `*-linux-musl`.
* **Recipes for `aarch64-linux-gnu`**, and for `riscv64` when Tier 2 starts.
* Build the runtimes against the lowest supported glibc, so one install serves every
  version.
* Measure each triplet's install cost, and the toolchain's size with this data.

## M3 — `yam-iface`

* The LibTooling tool that extracts a module's public interface (yam's
  `docs/modules.md`), built against the toolchain's own LLVM, shipped in `bin/`.
  It needs yam's extraction rules to be pinned down first.

## M4 — The other Tier 1 hosts and their target triplets

* Linux aarch64, macOS aarch64 and x86_64, Windows x86_64 and aarch64, each as
  another manifest in the same image index ([platforms.md](platforms.md)).
* The platform tools that only matter on those hosts:
  * Windows: `clang-cl`, `llvm-lib`, `llvm-rc`, `llvm-mt`
  * `llvm-dlltool`, for MinGW
  * `dsymutil`, for macOS
* MinGW (`*-windows-mingw_ucrt`): mingw-w64 headers and C runtime source, and
  recipes.
* MSVC ABI and macOS: recipes that use the SDK on the build machine, since neither
  SDK can be shipped ([targets.md](targets.md)).
* One version means the same toolchain on every host, so a version is published
  only once all its hosts have built.

## M5 — Developer tools

**Entry condition: #12.** Measure the toolchain's installed and download size, and
reduce it if necessary, before any of these tools are added. Each tool would be
another static binary with its own copy of LLVM ([architecture.md](architecture.md),
"Static build (measured, #2)").

* Debugging: `lldb`, `lldb-server`, `lldb-dap`. Decide whether LLDB ships with
  Python.
* Formatting and linting: `clang-format`, `clang-tidy`,
  `clang-apply-replacements`, `git-clang-format`, `run-clang-tidy`.
* Diagnostics: `llvm-symbolizer`, `llvm-cxxfilt`, `llvm-nm`, `llvm-objdump`,
  `llvm-readobj`/`llvm-readelf`, `llvm-size`.

## When yam needs them

* `llvm-strip`, `llvm-objcopy`: yam's opt-in strip of release binaries.
* `llvm-profdata`, `llvm-cov`: coverage, and PGO of users' projects.
* `llvm-dwp`: split DWARF.

## Needed from yam (not this repo)

Some things developers need from the toolchain are yam's job. They're recorded here
so the toolchain is built with them in mind:
* **`yam target install`, list and remove** (yam#31), running this repo's recipes.
* **Passing a full target to Clang** with `--target`: the triplet's libc++ headers,
  libraries and module manifest, compiler-rt, and the glibc stubs.
* **`compile_commands.json` where clangd finds it.** yam writes one only for the
  scanner (`target/<Profile>/scan/`). clangd also needs
  `--experimental-modules-support` for modules.
* **A CMake toolchain file, or `yam env`,** so dependencies that still build with
  CMake use the same compiler and libc++. That avoids ABI mismatches when they're
  linked together.

## Later

* A prebuilt download as an option of `yam target install`, if install time turns
  out to matter.
* **#17 Make the tools faster: PGO, ThinLTO and mimalloc.** After #7 has published the
  first toolchain, not before. Each is measured alone, then together, on the static
  glibc build.
* Tier 2: Linux riscv64, cross-compiled and tested under QEMU.
* glibc headers guarded by version, so too-new calls fail at compile time.
