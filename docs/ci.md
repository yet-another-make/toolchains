# CI

How toolchains are built, checked, published and signed.

> **Status:** `.github/workflows/build.yml` builds Linux x86_64, proves the host's
> recipe, uploads the tarball as a workflow artifact, smoke-tests it and runs yam's
> tests with it. Nothing is published yet.

## Runners

**A standard hosted runner is enough for Linux x86_64** (measured below, #4). The
limits that matter:

* A job on a GitHub-hosted runner stops after **6 hours**.
* Standard hosted runners have limited cores, memory and disk. A single-stage
  Clang + LLD + clangd build has to fit in them, including the source checkout and
  the build tree.

If another host's single-stage build doesn't fit, the fallbacks are, in order:
1. Fewer components per job.
2. `ccache` restored between runs.
3. Larger or self-hosted runners.

### Measured build times

| Host | Runner | Components | Wall time | Peak disk | Command |
|---|---|---|---|---|---|
| Linux x86_64 | `ubuntu-24.04`, 4 CPUs, 15 GiB | [M1's](roadmap.md) tools, glibc, the host's recipe, packaging | 42 min 5 s | 6.4 GiB | below |
| Linux x86_64 | the same | the same | 48 min 46 s | not logged | below |

The command, under `/usr/bin/time -v`:
`python3 scripts/build_toolchain.py --cc clang --cxx clang++ --gcc gcc-13 --linker lld --objcopy llvm-objcopy`,
with LLVM's 23.1.6 release binaries as the host compiler. The runs are
[51404948653](https://github.com/yet-another-make/toolchains/actions/runs/51404948653)
(2026-12-23) and
[46288181294](https://github.com/yet-another-make/toolchains/actions/runs/46288181294)
(2026-11-29). Neither used a cache.

| Phase | 2026-12-23 | 2026-11-29 |
|---|---|---|
| Downloads and the glibc sysroot | 4 min 45 s | 4 min 53 s |
| LLVM | 34 min 34 s | 40 min 56 s |
| Recipe, its checks and packaging | 2 min 47 s | 2 min 56 s |
| CPU time (user + system) | 9,413 s | 11,068 s |
| Peak memory of one process | 1.8 GiB | 1.8 GiB |

Peak disk is how much the workspace's disk use grew during the build, sampled every
15 s (6,534 MiB). It includes the downloaded sources and the build trees, but not the
host LLVM. The runner had 85 GB free.

### Two builds compared

The two runs' toolchains have the same content: every tool, header and source file is
byte-identical. The tarballs' checksums still differ, for two reasons:
`yam-toolchain.json` records how long the recipe took to build, and the tarball keeps
the files' modification times.

## Pipeline (Proposed)

1. **Build the toolchain**, on a tag `<toolchain>` (`llvm-23.1.6-1`) or a manual run: one job per host
   checks out `llvm-project` at the pinned release tag, configures and builds as in
   [architecture.md](architecture.md), and installs the distribution components.
2. **Export and prove the recipes**: for each supported target triplet, configure
   LLVM's runtimes build with the new toolchain, export the recipe, build the
   runtimes from the recipe, and compare with CMake's own build
   ([targets.md](targets.md)).
3. **Test**, with the toolchain and the host's runtimes built from its recipe:
   * the smoke test (below, done in #5)
   * yam's own test suite (below, done in #6)
4. **Publish**, on a tag only: push each host's toolchain tarball with `oras`, then
   assemble the image index `ghcr.io/yet-another-make/toolchains:<toolchain>`. A tag
   that already exists in the registry fails the job: tags are immutable. Nothing is
   published per target triplet.

The workflow publishes with its own `GITHUB_TOKEN` (`packages: write`). It needs no
personal token.

### Smoke test (#5)

`python3 scripts/smoke_test.py <tarball>` starts from the tarball that would be
published. It unpacks it, builds the host's runtimes from the recipe and sources
inside, and checks that:
* `libc++.modules.json` resolves: the `std` and `std.compat` files it names exist
* an `import std` program builds and runs, with containers, formatting, a thread and
  an exception. It needs no libstdc++ or libgcc at run time
* a static library builds with the toolchain's `llvm-ar`, and a program links it
* `clangd` starts, finds no errors in a valid file that includes `<vector>`, and
  answers a hover request

The toolchain's tools run with nothing on `PATH`, so they can't fall back to the
host's compiler or linker. In CI it's its own job, on a fresh runner that never had the
host LLVM. The host still provides the C library and its headers, until M2.

### yam's tests (#6)

`python3 scripts/validate_yam.py <tarball> --yam <checkout>` runs yam's whole test
suite with the toolchain, including its benchmark projects, built by yam and by CMake,
and the tinyxml2 port. `YAM_CXX` and `YAM_CLANG_SCAN_DEPS` point at the toolchain, and
`CI` is set, so yam's tests fail instead of skipping when the toolchain can't be used.

yam doesn't read installed target triplets yet (yam#30, yam#31, yam#32). Until then the
script writes the recipe's `use` flags to `clang++.cfg` next to `clang++`, a config file
Clang reads by itself. So the tests cover the flags yam will pass later, with no change
to yam. The config file is only in the test's copy, never in the published toolchain.

* **yam is pinned** to a commit (`YAM_COMMIT` in the workflow). Move it when yam
  changes something the toolchain has to support.
* **Expected warnings:** Clang says `-stdlib=libc++` is unused. yam always passes it, and
  the recipe's `-nostdinc++` makes it redundant. yam can drop it for installed triplets.

## Signing and provenance (Proposed)

Each published manifest gets a build-provenance attestation from GitHub Actions
(`actions/attest-build-provenance`), tied to the commit and workflow that built it.
`yam` already checks the digest compiled into its release. Signatures add proof of
where the artifact came from.

This is separate from yam's macOS code signing and notarization. That's done by
yam's own release process, on the bundle it assembles (yam's `docs/release.md`).
