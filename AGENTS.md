### Project Context

**toolchains** builds the Clang toolchains that
[yam](https://github.com/MarkBoisvert/yet-another-make) (Yet Another Make) installs
and runs. It compiles LLVM/Clang from upstream source, adds what yam needs to build
target triplets itself (runtime sources, recipes, libc headers, glibc's symbol
table), and publishes the result as OCI artifacts to `ghcr.io/yet-another-make`.
Nothing is published per target triplet. It ships no Rust code; `yam` lives in its
own repo.

### The contract with yam (strict)

yam's `docs/toolchains.md` defines what this repo must produce:
* the toolchain name format `<family>-<version>-<build>` (`llvm-22.1.8-1`)
* immutable tags
* the registry layout: only `toolchains:<toolchain>`; nothing per target triplet
* what a toolchain contains, including what yam needs to build target triplets
  itself (runtime sources, recipes, libc headers, glibc's symbol table)
* the default glibc policy

Follow it exactly. A change to any of these starts as a PR in the yam repo. Don't
change it here first.

* **Never** ship `std.pcm` or `std.compat.pcm`, or compiled libc++, in a toolchain.
* **Never** push a tag or image that already exists. A new build of the same LLVM
  release gets the next `<build>` number.
* `yam-iface` is built here, against the same LLVM as the rest of the toolchain,
  and keeps its name: it's run as the `yam iface` command (yam's `docs/modules.md`).

### Shell Environment

* Always run shell commands via zsh in interactive mode (`zsh -ic "<command>"`), not
  a plain or non-interactive shell. This ensures `~/.zshrc` is sourced, so `PATH`
  and toolchain entries (cmake, ninja, clang, gh) resolve the same way they do in my
  terminal.

### Build Conventions

* **Single-stage first.** Build Clang once with the build host's compiler: no PGO
  and no LTO bootstrap. A two-stage build is a later, opt-in optimization, added
  only once single-stage builds run and its cost can be measured
  (`docs/architecture.md`).
* **Reproducible inputs.** Pin the LLVM source by release tag and checksum. Pin
  every build-host dependency's version in the workflow. Never build from a
  moving branch.
* **Recipes are proven before they ship.** Each target triplet's recipe is exported
  from LLVM's CMake build of the runtimes, built from in CI, and checked against
  CMake's own build.
* **Plain user-facing terms.** Docs and anything yam shows users say "glibc 2.28",
  "built for glibc 2.28", "the default glibc". Don't use design jargon such as
  "floor".
* **Spawn tools directly.** Scripts call `cmake`, `ninja` and `oras` with
  arguments, never through `eval` or string-built shell commands.

### Measure, don't assume

* Every build time, size or memory figure in a doc, PR or reply comes from a
  measurement made for it, with the command and the machine or runner that made
  it. Anything not measured is written as "not measured".
* Record CI build times in `docs/ci.md`, and target triplet build costs in
  `docs/targets.md`'s "Measured build costs". When a new measurement contradicts
  an earlier claim, correct the claim in the same change.

### Design Docs (refer to these strictly)

* `docs/roadmap.md`: the plan of record. Issue `#N` there is GitHub issue `#N` in
  this repo. yam's issues are written `yam#N`.
* `docs/architecture.md`: what a toolchain contains, CMake configuration, recipes,
  installed layout.
* `docs/targets.md`: building target triplets from the toolchain, glibc, measured
  build costs, `std.pcm` policy.
* `docs/platforms.md`: platform tiers, target triplets, the default glibc policy.
* `docs/ci.md`: runners, time limits, publishing and signing.

### Workflow

* Work on one issue per branch, branched from `main`, and open a PR that says
  `Closes #N`. Don't stack PRs.
* The maintainer reviews and merges PRs unless they ask otherwise.
* Never push tags, publish to the registry, or change repo or organization
  settings without explicit approval.
