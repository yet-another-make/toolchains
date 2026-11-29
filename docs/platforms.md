# Platforms

Which hosts get a toolchain, which target triplets a toolchain can build, and the
distribution policy behind the default glibc. This repo doesn't try to cover Zig's
full release matrix. It covers what yam's users need, ordered by how well CI can
validate it.

## Tiers

| Tier | Platforms | How it's built | Validation |
|---|---|---|---|
| **1** | Linux x86_64, Linux aarch64, macOS x86_64, macOS aarch64, Windows x86_64, Windows aarch64 | natively, on hosted runners | yam's test suite runs on the host |
| **2** | Linux riscv64, evaluated case by case | cross-compiled on a Tier 1 runner | run under QEMU; weaker confidence |
| **3** | the BSDs, s390x, loongarch64, 32-bit arm | not built here | none, unless there's concrete demand |

## Hosts

| Host | Toolchain | Oldest system the tools run on | Notes |
|---|---|---|---|
| Linux x86_64 | M1 | any Linux with kernel 3.2 or newer: the tools are static, with glibc 2.44 inside ([architecture.md](architecture.md), "Host portability") | checked here in a chroot with no libc; not yet run on RHEL 7 (kernel 3.10) or Alpine themselves |
| Linux aarch64 | M4 | | |
| macOS aarch64 | M4 | | |
| macOS x86_64 | M4 | | hosted Intel runners may be scarce; check before M4 |
| Windows x86_64 | M4 | | |
| Windows aarch64 | M4 | | |
| Linux riscv64 | Tier 2, later | | |

## Target triplets

Every toolchain can build every target triplet whose data it carries, from any host.

| Target triplets | Toolchain carries | Needs on the build machine | Cross-compiling to it | Milestone |
|---|---|---|---|---|
| `x86_64-linux-gnu` (the M1 host) | runtime sources and recipes | the host's glibc, until M2 | — | M1 |
| `*-linux-gnu` (glibc) | glibc headers, symbol table, kernel headers | nothing | yes | M2 |
| `*-linux-musl` | musl source, kernel headers | nothing | yes | M2 |
| `*-windows-mingw_ucrt` | mingw-w64 headers and C runtime source | nothing | yes | M4 |
| `*-windows-msvc` | nothing extra | Visual Studio or the Build Tools (Windows SDK, MSVC STL) | no | M4 |
| `*-macos` | nothing extra | the Xcode Command Line Tools (the macOS SDK) | no | M4 |

## Default glibc policy

The default glibc is **the oldest glibc among these distributions' releases in their
vendor's standard support**, on the day a toolchain's LLVM major version is released:

* RHEL and its rebuilds (Alma, Rocky)
* Ubuntu LTS
* Debian stable and oldstable
* SLES
* Amazon Linux

Standard support only: paid extended support (RHEL 7's ELS, Ubuntu's ESM) isn't
counted. The minimum Linux kernel version follows the same policy.

As of 2026-11-28 (to check again at each LLVM major release):

| Distribution | glibc | Kernel | In standard support |
|---|---|---|---|
| RHEL / Alma / Rocky 8 | 2.28 | 4.18 | yes, to 2029 |
| RHEL 9 | 2.34 | 5.14 | yes |
| Ubuntu 22.04, 24.04 | 2.35, 2.39 | 5.15, 6.8 | yes (20.04 left standard support in 2025) |
| Debian 12 | 2.36 | 6.1 | yes (Debian 11 LTS ended in 2026) |
| Amazon Linux 2023 | 2.34 | 6.1 | yes (Amazon Linux 2, glibc 2.26, ended in 2026) |
| SLES 15 | not checked | not checked | yes |

**Result: default glibc 2.28, minimum kernel 4.18, both set by RHEL 8.** That
matches Python's `manylinux_2_28` baseline.
