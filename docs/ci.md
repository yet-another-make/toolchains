# CI

How toolchains are built, checked, published and signed.

> **Status:** no pipeline yet. The first milestone builds Linux x86_64 and records
> what the build costs on a hosted runner.

## Runners

yam's docs settled on "probably hosted runners suffice", pending a measurement.
The limits that matter:

* A job on a GitHub-hosted runner stops after **6 hours**.
* Standard hosted runners have limited cores, memory and disk. A single-stage
  Clang + LLD + clangd build has to fit in them, including the source checkout and
  the build tree.

If a single-stage build doesn't fit, the fallbacks are, in order:
1. Fewer components per job.
2. `ccache` restored between runs.
3. Larger or self-hosted runners.

### Measured build times

| Host | Runner | Components | Wall time | Peak disk | Command |
|---|---|---|---|---|---|
| Linux x86_64 | not measured | | | | |

## Pipeline (Proposed)

1. **Build the toolchain**, on a tag `<toolchain>` (`llvm-23.1.6-1`) or a manual run: one job per host
   checks out `llvm-project` at the pinned release tag, configures and builds as in
   [architecture.md](architecture.md), and installs the distribution components.
2. **Export and prove the recipes**: for each supported target triplet, configure
   LLVM's runtimes build with the new toolchain, export the recipe, build the
   runtimes from the recipe, and compare with CMake's own build
   ([targets.md](targets.md)).
3. **Test**, with the toolchain and the host's runtimes built from its recipe:
   * an `import std` program builds and runs
   * a static library builds with the toolchain's `llvm-ar`
   * `clangd` answers a request
   * yam's benchmark smoke project and porting test build, with `YAM_CXX` set to the
     toolchain
4. **Publish**, on a tag only: push each host's toolchain tarball with `oras`, then
   assemble the image index `ghcr.io/yet-another-make/toolchains:<toolchain>`. A tag
   that already exists in the registry fails the job: tags are immutable. Nothing is
   published per target triplet.

The workflow publishes with its own `GITHUB_TOKEN` (`packages: write`). It needs no
personal token.

## Signing and provenance (Proposed)

Each published manifest gets a build-provenance attestation from GitHub Actions
(`actions/attest-build-provenance`), tied to the commit and workflow that built it.
`yam` already checks the digest compiled into its release. Signatures add proof of
where the artifact came from.

This is separate from yam's macOS code signing and notarization. That's done by
yam's own release process, on the bundle it assembles (yam's `docs/release.md`).
