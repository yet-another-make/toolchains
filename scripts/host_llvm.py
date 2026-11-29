#!/usr/bin/env python3
"""Install the pinned LLVM release that builds the toolchain in CI (toolchains#4).

LLVM's own release binaries are pinned by URL and SHA-256, so the compiler that
builds the toolchain never moves. Only what the build uses is extracted: Clang, LLD,
llvm-ar, llvm-objcopy and Clang's resource headers.

    python3 scripts/host_llvm.py --url <url> --sha256 <sha256> --dest <dir>

Prints the extracted bin/ directory. Needs tar and zstd; every tool is run directly
with an argument list, never through a shell.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_toolchain as bt  # noqa: E402

# What the build needs from the release, under its top-level directory.
MEMBERS = (
    "bin/clang",
    "bin/clang++",
    "bin/clang-[0-9]*",
    "bin/lld",
    "bin/ld.lld",
    "bin/llvm-ar",
    "bin/llvm-ranlib",
    "bin/llvm-objcopy",
    "lib/clang/*",
)


def extract(tarball: Path, dest: Path) -> Path:
    """Extract MEMBERS from a release .tar.zst into `dest`, dropping the release's
    top-level directory. LLVM compresses its releases with a 1 GiB window, so zstd
    needs --long=30."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    zstd = subprocess.Popen(
        ["zstd", "-dc", "--long=30", str(tarball)], stdout=subprocess.PIPE
    )
    tar = subprocess.run(
        ["tar", "-x", "-C", str(dest), "--strip-components=1", "--wildcards", "--no-anchored",
         *[f"*/{m}" for m in MEMBERS]],
        stdin=zstd.stdout,
    )
    zstd.stdout.close()
    if zstd.wait() != 0 or tar.returncode != 0:
        raise SystemExit(f"error: extracting {tarball} failed")
    bin_dir = dest / "bin"
    for tool in ("clang", "clang++", "ld.lld", "llvm-ar", "llvm-objcopy"):
        if not (bin_dir / tool).exists():
            raise SystemExit(f"error: {tarball} has no bin/{tool}")
    return bin_dir


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--dest", type=Path, required=True, help="where to extract it")
    parser.add_argument(
        "--downloads", type=Path, help="where to keep the download (default: next to --dest)"
    )
    args = parser.parse_args(argv)
    download = bt.Download(args.url, args.sha256.lower())
    tarball = bt.fetch(download, args.downloads or args.dest.parent)
    print(extract(tarball, args.dest))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
