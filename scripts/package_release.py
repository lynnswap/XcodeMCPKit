#!/usr/bin/env python3
"""Package approved source, a Homebrew formula, and an installer; verify transferred release assets."""

import argparse
import gzip
import hashlib
import io
import json
import shlex
import shutil
import urllib.request
from pathlib import Path
import re
import subprocess
import sys
import tarfile


BINARY_ARCHIVE = "xcode-mcpkit-darwin-arm64.tar.gz"


def is_prerelease(tag):
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?", tag):
        raise ValueError("Release tag must look like v1.2.3 or v1.2.3-beta.1.")
    return "-" in tag


def asset_names(tag, *, legacy=False):
    is_prerelease(tag)
    return (f"xcode-mcpkit-{tag.removeprefix('v')}.tar.gz", "xcode-mcpkit.rb",
            *(() if legacy else (BINARY_ARCHIVE,)),
            *(("install.sh",) if "-" not in tag else ()), "SHA256SUMS.txt")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def render_formula(tag, repository, binary_digest, template=None):
    if template is None:
        template = (Path(__file__).resolve().parent.parent / "Homebrew/xcode-mcpkit.rb.in").read_text()
    version = tag.removeprefix("v")
    explicit_version = "" if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) else f'  version "{version}"\n'
    return (template.replace("__EXPLICIT_VERSION__\n", explicit_version)
            .replace("__VERSION__", version)
            .replace("__REPOSITORY__", repository).replace("__SHA256__", binary_digest))


def render_installer(source, commit):
    pin = json.loads(subprocess.check_output([
        "git", "-C", str(source), "show", f"{commit}:Homebrew/installer.json",
    ], text=True))
    if not re.fullmatch(r"[0-9a-f]{40}", pin["revision"]) or not re.fullmatch(r"[0-9a-f]{64}", pin["sha256"]):
        raise ValueError("The installer requires an immutable tap revision and SHA-256.")
    url = f"https://raw.githubusercontent.com/lynns-lab/homebrew-tap/{pin['revision']}/scripts/install-homebrew.sh"
    with urllib.request.urlopen(url, timeout=30) as response:
        engine = response.read()
    if hashlib.sha256(engine).hexdigest() != pin["sha256"]:
        raise ValueError("Shared installer checksum mismatch.")
    return (f"#!/bin/sh\n# Shared installer: lynns-lab/homebrew-tap@{pin['revision']}\n"
            + "exec /bin/bash -c " + shlex.quote(engine.decode("utf-8"))
            + ' install.sh xcode-mcpkit "$@"\n')


def archive_contents(data):
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        entries = archive.getmembers()
        if not entries:
            return []
        root = entries[0].name.rstrip("/")
        if root in ("", ".", "..") or "/" in root:
            raise ValueError("Source archive must have one root directory.")
        contents = []
        for entry in entries:
            if entry.name != root and not entry.name.startswith(root + "/"):
                raise ValueError("Source archive must have one root directory.")
            contents.append((entry.name[len(root):].lstrip("/"),
                             entry.mode & 0o111 if entry.isfile() else 0,
                             entry.type, entry.linkname,
                             archive.extractfile(entry).read() if entry.isfile() else b""))
        return sorted(contents)


def package(source, commit, tag, repository, output, binary_archive, source_archive=None):
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Use the full lowercase 40-character source commit SHA.")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
        raise ValueError("Use an owner/repository name.")
    output.mkdir(parents=True, exist_ok=True)
    names = asset_names(tag)
    archive_name, formula_name = names[:2]
    checksums_name = names[-1]
    prefix = f"xcode-mcpkit-{tag.removeprefix('v')}/"
    source_tar = subprocess.check_output([
        "git", "-C", str(source), "archive", "--format=tar", f"--prefix={prefix}", commit,
    ])
    archive = output / archive_name
    if source_archive is None:
        data = gzip.compress(source_tar, mtime=0)
    else:
        data = source_archive.read_bytes()
        if archive_contents(data) != archive_contents(source_tar):
            raise ValueError("Public source archive differs from the approved Git commit.")
    archive.write_bytes(data)
    binary = output / BINARY_ARCHIVE
    shutil.copyfile(binary_archive, binary)
    template = subprocess.check_output([
        "git", "-C", str(source), "show", f"{commit}:Homebrew/xcode-mcpkit.rb.in",
    ], text=True)
    (output / formula_name).write_text(render_formula(tag, repository, sha256(binary), template))
    if "install.sh" in names:
        (output / "install.sh").write_text(render_installer(source, commit))
        (output / "install.sh").chmod(0o755)
    (output / checksums_name).write_text("".join(
        f"{sha256(output / name)}  {name}\n" for name in names[:-1]
    ))


def verify(directory, tag, checksums_digest=None, *, legacy=False):
    names = asset_names(tag, legacy=legacy)
    checksums_name = names[-1]
    checksums = directory / checksums_name
    if checksums_digest is not None and sha256(checksums) != checksums_digest:
        raise ValueError("Transferred checksums differ from the verified release job.")
    expected = {}
    for line in checksums.read_text().splitlines():
        digest, name = line.split("  ", 1)
        if name in expected or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid release checksums.")
        expected[name] = digest
    if set(expected) != set(names[:-1]):
        raise ValueError("Checksums must cover the expected release assets.")
    for name, digest in expected.items():
        if sha256(directory / name) != digest:
            raise ValueError(f"Release checksum mismatch: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("--source-root", type=Path, required=True)
    create.add_argument("--commit", required=True)
    create.add_argument("--repo", required=True)
    create.add_argument("--output-dir", type=Path, required=True)
    create.add_argument("--binary-archive", required=True, type=Path)
    create.add_argument("--source-archive", type=Path,
                        help="Use the public tag archive after verifying its approved Git contents")
    check = commands.add_parser("verify")
    check.add_argument("--release-dir", type=Path, required=True)
    check.add_argument("--checksums-sha256")
    for command in (create, check):
        command.add_argument("--version", required=True)
    args = parser.parse_args()
    try:
        is_prerelease(args.version)
        if args.command == "create":
            package(args.source_root, args.commit, args.version, args.repo, args.output_dir,
                    binary_archive=args.binary_archive, source_archive=args.source_archive)
        else:
            verify(args.release_dir, args.version, args.checksums_sha256)
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
