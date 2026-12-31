# toolchains

Clang toolchains for [yam](https://github.com/MarkBoisvert/yet-another-make) (Yet
Another Make), a Cargo-style build tool for modern C++.

This repo builds LLVM/Clang from upstream source, packages it the way `yam`
expects to find it, and publishes it as an OCI artifact to GHCR. `yam` never links
LLVM itself. It runs the tools from a toolchain this repo published, pinned to an
exact version.

> **Status:** the first toolchain is published, for Linux x86_64:
> `ghcr.io/yet-another-make/toolchains:llvm-23.1.6-1`. `yam` can't install it yet
> (yam#30). What comes next is in [docs/roadmap.md](docs/roadmap.md).

## What a toolchain contains

| Part | Contents |
|---|---|
| **Host tools** | `clang`, `clang++`, `lld`, `clang-scan-deps`, `llvm-ar`, `clangd`; later `yam-iface`, LLDB, `clang-format`, `clang-tidy` and more ([architecture.md](docs/architecture.md)) |
| **What's needed to build target triplets** | libc++, libc++abi, libunwind and compiler-rt source with build recipes; glibc headers and symbol table; kernel headers; musl and mingw-w64 sources ([targets.md](docs/targets.md)) |

It's published as `ghcr.io/yet-another-make/toolchains:<toolchain>`: one OCI image
index per version, one manifest per host platform.

**Nothing is published per target triplet.** `yam target install <triplet>` builds
one locally from the toolchain, offline. A toolchain never contains compiled
libc++, `std.pcm` or `std.compat.pcm`.

## Names and versions

A toolchain is named `<family>-<version>-<build>`, for example `llvm-23.1.6-1`:

* `<family>` is the compiler family. Only `llvm` exists; the prefix leaves room for
  another family later.
* `<version>` is the upstream release (LLVM 23.1.6).
* `<build>` starts at 1 and goes up for each new build of the same release.

The same full name is the git tag, the OCI tag (`toolchains:llvm-23.1.6-1`), the
install directory (`~/.yam/toolchain/llvm-23.1.6-1/`), the argument to `yam
toolchain install`, and the `toolchain` pin in `Yam.toml`. Toolchains of one family
compare numerically by (major, minor, patch, build). They aren't SemVer, and a
published tag is never moved.

## Using a toolchain with yam

Once `yam toolchain install` exists (yam#30), it installs a release's default
toolchain and the host's target triplet:

```bash
yam toolchain install
```

Cross targets are added with `yam target install` (yam#31):

```bash
yam target install aarch64-linux-gnu
```

Until then, point `yam` at an unpacked toolchain with `YAM_CXX` and
`YAM_CLANG_SCAN_DEPS`.

## Documentation

* [docs/roadmap.md](docs/roadmap.md): milestones and issues.
* [docs/architecture.md](docs/architecture.md): what a toolchain contains, how it's built and laid out.
* [docs/targets.md](docs/targets.md): building target triplets from the toolchain, glibc, and why `std.pcm` is never shipped.
* [docs/platforms.md](docs/platforms.md): hosts, target triplets, and the default glibc policy.
* [docs/ci.md](docs/ci.md): the build pipeline, runners and signing.

The contract with `yam` (versions, registry layout, and what a toolchain contains)
is defined in yam's
[`docs/toolchains.md`](https://github.com/MarkBoisvert/yet-another-make/blob/main/docs/toolchains.md).
A change to it starts as a PR there.

## License

Licensed under either of [Apache License, Version 2.0](LICENSE-APACHE) or
[MIT license](LICENSE-MIT), at your option. LLVM itself is licensed under the
Apache License v2.0 with LLVM Exceptions. glibc, musl and mingw-w64 sources and
headers carry their own licenses, shipped in each toolchain's `licenses/`.
