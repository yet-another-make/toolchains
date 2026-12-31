# CI

How toolchains are built, checked, published and signed.

> **Status:** `.github/workflows/build.yml` builds Linux x86_64, proves the host's
> recipe, uploads the tarball as a workflow artifact, smoke-tests it, runs yam's tests
> with it and rehearses publishing it. On a toolchain's tag it publishes it instead. The
> first, `llvm-23.1.6-1`, was published on 2026-12-31.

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
| Linux x86_64 | the same | the same | 35 min 56 s | 6.4 GiB | below |
| Linux x86_64 | the same | the same, for `llvm-23.1.6-1`'s release | 33 min 21 s | 6.4 GiB | below |

The command, under `/usr/bin/time -v`:
`python3 scripts/build_toolchain.py --cc clang --cxx clang++ --gcc gcc-13 --linker lld --objcopy llvm-objcopy`,
with LLVM's 23.1.6 release binaries as the host compiler. The runs, in order, are
[51404948653](https://github.com/yet-another-make/toolchains/actions/runs/51404948653)
(2026-12-23),
[46288181294](https://github.com/yet-another-make/toolchains/actions/runs/46288181294)
(2026-11-29),
[53007999135](https://github.com/yet-another-make/toolchains/actions/runs/53007999135) and
[53015880202](https://github.com/yet-another-make/toolchains/actions/runs/53015880202)
(both 2026-12-31). None used a cache. The first two in detail:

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
byte-identical. Their tarballs' checksums differed, because `yam-toolchain.json`
recorded how long the recipe took to build, and the tarball kept the files' modification
times. Packaging now leaves both out, and the numbers of parallel jobs, which depend on
the machine (#7). Repackaged that way, both runs' toolchains give the same tarball:
`f490d600ff389ab29110b79e758b6e6ec0416d4569ccd4be72a780c6374cd8d3`, 104,741,801 bytes,
compressed with 12 threads and with 2. Two later builds, including the published
`llvm-23.1.6-1`, gave that same checksum.

This holds while the runner image does: Ubuntu's kernel headers aren't pinned, and their
version is recorded in `yam-toolchain.json`.

## Pipeline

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
4. **Publish**, on a tag only, once every test has passed (below, #7). Nothing is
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

### Publishing (#7)

`scripts/publish.py` publishes with `oras`, in this order:

1. `check`, before the build starts: the git tag must be the name `toolchain.toml`
   builds, and that name must not be in the registry.
2. `push`: each host's tarball, then the image index over them, by digest only.
3. The workflow attests the index and each host's manifest.
4. `tag`: checks again that the name is free, gives it to the index, then pulls each
   tarball back by name and compares checksums.

The name comes last because it can never be reused. If anything fails before that, run
the failed job again.

GHCR answers "denied", not "not found", for a package that doesn't exist yet. The first
check only warns about that. The last one treats anything but "not found" as an error;
by then the push has created the package.

Without a tag, the `publish-rehearsal` job does all of this except the attestations,
against a registry on the runner, and checks that publishing the same version again
fails.

#### Published format

* `toolchains:<toolchain>` is an OCI image index with one manifest per host. Its
  platform is the host's, in OCI's names (`linux/amd64`).
* Each manifest has one layer, the host's `.tar.zst`, so the layer's digest is the
  tarball's SHA-256. The layer's type is `application/vnd.oci.image.layer.v1.tar+zstd`.
* The index and the manifests have the artifact type
  `application/vnd.yam.toolchain.v1`.

#### Releasing a toolchain

1. Merge the change to `toolchain.toml` to `main`.
2. With the maintainer's approval, push the tag, named exactly like the toolchain.
3. Check that the package is public. If it isn't, `yam` can't download it without a
   login; making it public can't be undone.
4. Download it without a login, run the smoke test on it, and check its provenance:

   ```bash
   gh attestation verify oci://ghcr.io/yet-another-make/toolchains:<toolchain> --owner yet-another-make
   ```

## Provenance

The image index and each host's manifest get a build-provenance attestation from GitHub
Actions (`actions/attest`, which `actions/attest-build-provenance` now wraps), tied to the commit and workflow that built it.
`yam` already checks the digest compiled into its release. The attestation adds proof of
where the artifact came from.

This is separate from yam's macOS code signing and notarization. That's done by
yam's own release process, on the bundle it assembles (yam's `docs/release.md`).
