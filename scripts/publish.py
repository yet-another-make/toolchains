#!/usr/bin/env python3
"""Publish a packaged toolchain to an OCI registry with oras (toolchains#7).

    check               the toolchain's version isn't published yet
    push <tarball>...   push each host's tarball, and the image index over them,
                        by digest only: nobody can find them by name yet
    tag <index-digest> <tarball>...
                        give the index its name, then pull each tarball back by that
                        name and compare checksums

A published name is never reused, so naming the index comes last: until then a failed
run can simply be run again. Attestations are made between `push` and `tag`
(.github/workflows/build.yml).

Digests depend only on the tarballs and toolchain.toml. Log in to the registry first
(`oras login`). Every tool is run directly with an argument list, never through a shell.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_toolchain as bt  # noqa: E402

REPOSITORY = "ghcr.io/yet-another-make/toolchains"
SOURCE = "https://github.com/yet-another-make/toolchains"

ARTIFACT_TYPE = "application/vnd.yam.toolchain.v1"
LAYER_TYPE = "application/vnd.oci.image.layer.v1.tar+zstd"

# OCI names platforms the way Go does.
OCI_ARCH = {"x86_64": "amd64", "aarch64": "arm64"}


class Oras:
    """Runs oras against one repository."""

    def __init__(self, repository: str, *, plain_http: bool = False):
        self.repository = repository
        self.flags = ["--plain-http"] if plain_http else []

    def try_run(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
        command = ["oras", *args, *self.flags]
        print("+", " ".join(command), file=sys.stderr, flush=True)
        return subprocess.run(command, cwd=cwd, capture_output=True, text=True)

    def run(self, *args: str, cwd: Path | None = None) -> str:
        result = self.try_run(*args, cwd=cwd)
        if result.returncode != 0:
            raise SystemExit(f"error: oras {args[0]} failed: {result.stderr.strip()}")
        return result.stdout

    def resolve(self, name: str) -> str | None:
        """The digest `name` points to, or None if the registry says there's no such
        tag. Any other answer is an error: "denied" doesn't mean the name is free."""
        result = self.try_run("resolve", f"{self.repository}:{name}")
        if result.returncode == 0:
            return result.stdout.strip()
        if result.stderr.strip().endswith(": not found"):
            return None
        raise LookupError(result.stderr.strip())


def oci_platform(tarball: Path, name: str) -> str:
    """The OCI platform of <name>-<arch>-<os>.tar.zst."""
    suffix = ".tar.zst"
    if not (tarball.name.startswith(f"{name}-") and tarball.name.endswith(suffix)):
        raise SystemExit(f"error: {tarball.name} isn't a tarball of {name} (toolchain.toml)")
    arch, _, system = tarball.name[len(name) + 1 : -len(suffix)].rpartition("-")
    if arch not in OCI_ARCH or not system:
        raise SystemExit(f"error: {tarball.name} doesn't name a known host")
    return f"{system}/{OCI_ARCH[arch]}"


def annotations(pin: bt.Pin) -> list[str]:
    created = pin.commit_date.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    values = {
        # oras would put in the current time, which would change the digest.
        "created": created,
        "source": SOURCE,
        "title": pin.name,
        "version": pin.name,
        "description": f"Clang toolchain for yam, built from LLVM {pin.version}",
    }
    return [
        arg for k, v in values.items() for arg in ("--annotation", f"org.opencontainers.image.{k}={v}")
    ]


def already_published(oras: Oras, name: str, digest: str) -> SystemExit:
    return SystemExit(
        f"error: {oras.repository}:{name} is already published ({digest}). "
        "Published versions never change: raise `build` in toolchain.toml"
    )


def check(oras: Oras, pin: bt.Pin, git_tag: str | None) -> None:
    """An early check, before a long build. `tag` checks again, strictly."""
    if git_tag is not None and git_tag != pin.name:
        raise SystemExit(f"error: the git tag is {git_tag}, but toolchain.toml builds {pin.name}")
    try:
        digest = oras.resolve(pin.name)
    except LookupError as e:
        # GHCR says "denied" for a package that doesn't exist yet, or is private.
        print(f"warning: can't tell yet whether {pin.name} is published: {e}")
        return
    if digest is not None:
        raise already_published(oras, pin.name, digest)
    print(f"check: {oras.repository}:{pin.name} isn't published yet")


def push(oras: Oras, pin: bt.Pin, tarballs: list[Path]) -> dict[str, str]:
    """Push without a tag. Returns the index's digest and each platform's."""
    manifests: dict[str, str] = {}
    for tarball in tarballs:
        platform = oci_platform(tarball, pin.name)
        if platform in manifests:
            raise SystemExit(f"error: two tarballs for {platform}")
        out = oras.run(
            "push",
            oras.repository,
            f"{tarball.name}:{LAYER_TYPE}",
            "--artifact-type", ARTIFACT_TYPE,
            "--artifact-platform", platform,
            *annotations(pin),
            "--no-tty",
            "--format", "json",
            cwd=tarball.parent,
        )
        manifests[platform] = json.loads(out)["digest"]
    index = [
        "manifest", "index", "create", oras.repository, *manifests.values(),
        "--artifact-type", ARTIFACT_TYPE, *annotations(pin),
    ]
    # With --output, oras writes the index instead of pushing it, so push that file:
    # its digest is then known exactly.
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "index.json"
        oras.run(*index, "--output", str(path))
        listed = {
            f"{m['platform']['os']}/{m['platform']['architecture']}": m["digest"]
            for m in json.loads(path.read_text())["manifests"]
        }
        if listed != manifests:
            raise SystemExit(f"error: the index lists {listed}, not {manifests}")
        digest = f"sha256:{bt.sha256_of(path)}"
        oras.run("manifest", "push", f"{oras.repository}@{digest}", str(path))
    return {"index": digest, **manifests}


def tag(oras: Oras, pin: bt.Pin, digest: str, tarballs: list[Path]) -> None:
    """Name the index, unless the name is taken, then check what a user would get."""
    # The push made sure the repository exists, so only "not found" means it's free.
    try:
        existing = oras.resolve(pin.name)
    except LookupError as e:
        raise SystemExit(f"error: can't tell whether {pin.name} is already published: {e}")
    if existing is not None:
        raise already_published(oras, pin.name, existing)
    oras.run("tag", f"{oras.repository}@{digest}", pin.name)

    if oras.resolve(pin.name) != digest:
        raise SystemExit(f"error: {oras.repository}:{pin.name} doesn't point to {digest}")
    for tarball in tarballs:
        platform = oci_platform(tarball, pin.name)
        with tempfile.TemporaryDirectory() as d:
            oras.run(
                "pull", f"{oras.repository}:{pin.name}", "--platform", platform,
                "--output", d, "--no-tty",
            )
            if bt.sha256_of(Path(d) / tarball.name) != bt.sha256_of(tarball):
                raise SystemExit(f"error: the published {platform} tarball isn't {tarball}")
    print(f"published {oras.repository}:{pin.name}@{digest}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repository", default=REPOSITORY, help=f"default: {REPOSITORY}")
    parser.add_argument("--plain-http", action="store_true", help="for a local test registry")
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("check")
    p.add_argument("--git-tag", help="fail unless this is the toolchain's name")
    p = commands.add_parser("push")
    p.add_argument("tarballs", type=Path, nargs="+")
    p = commands.add_parser("tag")
    p.add_argument("digest", help="the index digest `push` printed")
    p.add_argument("tarballs", type=Path, nargs="+")
    args = parser.parse_args(argv)

    pin = bt.load_pin()
    oras = Oras(args.repository, plain_http=args.plain_http)
    if args.command == "check":
        check(oras, pin, args.git_tag)
    elif args.command == "push":
        digests = push(oras, pin, [t.resolve() for t in args.tarballs])
        # For the workflow's next steps: index=sha256:..., linux-amd64=sha256:...
        lines = "".join(f"{k.replace('/', '-')}={v}\n" for k, v in digests.items())
        print(lines, end="")
        if output := os.environ.get("GITHUB_OUTPUT"):
            with open(output, "a") as f:
                f.write(lines)
    else:
        tag(oras, pin, args.digest, [t.resolve() for t in args.tarballs])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
