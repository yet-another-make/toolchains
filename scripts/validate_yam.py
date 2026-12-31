#!/usr/bin/env python3
"""Run yam's own test suite with a packaged toolchain (#6).

Unpacks the tarball that would be published and builds the host's runtimes from its
recipe, like the smoke test. yam can't read installed target triplets yet (yam#30,
yam#31, yam#32), so the recipe's `use` flags reach Clang through a config file next to
`clang++`, which Clang reads by itself. The tests then run with `YAM_CXX` and
`YAM_CLANG_SCAN_DEPS` set to the toolchain, and nothing in yam changes.

Clang warns that `-stdlib=libc++` is unused: yam always passes it, and the recipe's
`-nostdinc++` makes it redundant. yam can drop it for installed triplets (yam#31).

Needs cargo, cmake and ninja on PATH, and a yam checkout.

Run with: python3 scripts/validate_yam.py work/dist/<toolchain>-<host>.tar.zst --yam ../yet-another-make
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from smoke_test import CheckFailed, Installed, install, unpack

CONFIG = "clang++.cfg"


def config_file(tc: Installed) -> str:
    """A Clang config file that makes `clang++` use the installed triplet by default.

    Libraries get a `$` prefix: Clang then adds them after the command's own inputs,
    where a static library has to be, and only when linking."""
    flags = [*tc.flags("compile"), *tc.flags("link")]
    lines = [f"${flag}" if flag.startswith("-l") else flag for flag in flags]
    return "\n".join([
        "# Written by scripts/validate_yam.py from the recipe's `use` flags.",
        *(quote(line) for line in lines),
        "# yam asks clang++ where libc++.modules.json is; it's found through -B.",
        quote(f"-B{tc.manifest.parent}"),
        "",
    ])


def quote(flag: str) -> str:
    """One argument of a config file, which splits lines at spaces."""
    return flag.replace("\\", "\\\\").replace(" ", "\\ ")


def check_config(tc: Installed) -> None:
    """yam finds libc++ by asking clang++, so make sure it names the triplet's, not one
    installed on the host."""
    args = [tc.tool("clang++"), "-stdlib=libc++", f"-print-file-name={tc.manifest.name}"]
    found = Path(tc.run(args, tc.scratch).strip())
    if found.resolve() != tc.manifest.resolve():
        raise CheckFailed(f"clang++ finds libc++ at {found}, not {tc.manifest}")


def test_env(tc: Installed, base: dict[str, str]) -> dict[str, str]:
    return {
        **base,
        # yam's tests skip what they can't run, unless they're in CI.
        "CI": "true",
        "YAM_CXX": tc.tool("clang++"),
        "YAM_CLANG_SCAN_DEPS": tc.tool("clang-scan-deps"),
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("tarball", type=Path, help="the packaged toolchain (.tar.zst)")
    parser.add_argument("--yam", type=Path, required=True, help="a checkout of yam's repo")
    parser.add_argument("-j", "--jobs", type=int, help="parallel compiles (default: one per CPU)")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="yam-validate-") as tmp:
        scratch = Path(tmp).resolve()
        try:
            tc = install(unpack(args.tarball.resolve(), scratch / "toolchain"), scratch, jobs=args.jobs)
            (tc.toolchain / "bin" / CONFIG).write_text(config_file(tc))
            check_config(tc)
        except CheckFailed as error:
            print(f"FAILED: {error}")
            return 1
        print(f"testing yam with {tc.toolchain.name}", flush=True)
        # --nocapture, so a test that skips part of its work says so in the log.
        cargo = ["cargo", "test", "--workspace", "--locked", "--no-fail-fast", "--", "--nocapture"]
        return subprocess.run(cargo, cwd=args.yam, env=test_env(tc, dict(os.environ))).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
