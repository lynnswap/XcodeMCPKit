#!/usr/bin/env python3
"""Publish a tested tag, dispatch the tap update, or check a legacy draft."""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote


from package_release import BINARY_ARCHIVE, asset_names, is_prerelease, verify as verify_package

HOMEBREW_TAP = "lynns-lab/homebrew-tap"


class ReleaseError(Exception):
    pass


class HomebrewPending(ReleaseError):
    pass


class APIError(ReleaseError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class GitHub:
    def __init__(self, repository):
        self.repository = repository

    def api(self, path, method="GET", data=None):
        command = ["gh", "api", "--include", "--method", method,
                   f"repos/{self.repository}/{path}".rstrip("/")]
        if data is not None:
            command += ["--input", "-"]
        result = subprocess.run(
            command, input=json.dumps(data) if data is not None else None,
            capture_output=True, text=True, check=False,
        )
        header, separator, body = result.stdout.partition("\n\n")
        if not separator or not header.startswith("HTTP/"):
            raise ReleaseError(result.stderr.strip() or "GitHub returned no HTTP response.")
        status = int(header.splitlines()[0].split()[1])
        payload = json.loads(body) if body.strip() else None
        if result.returncode or not 200 <= status < 300:
            message = payload.get("message", body) if isinstance(payload, dict) else body
            raise APIError(status, f"{method} {path}: {message}")
        return payload

    def upload(self, tag, paths):
        subprocess.run(
            ["gh", "release", "upload", tag, "--repo", self.repository,
             "--clobber", *map(str, paths)], check=True,
        )


def publication_fields(release):
    return {key: release[key] for key in
            ("tag_name", "target_commitish", "name", "body", "prerelease")}


def fingerprint(release):
    # Assets are produced by CI; approval covers only the publication content.
    content = dict(publication_fields(release), id=release["id"])
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def check_sha(sha):
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ReleaseError("Use the full lowercase 40-character target commit SHA.")


def tag_commit(github, tag):
    try:
        entry = github.api("git/ref/tags/" + quote(tag, safe=""))
    except APIError as error:
        if error.status == 404:
            return None
        raise
    obj = entry["object"]
    while obj["type"] == "tag":
        obj = github.api("git/tags/" + obj["sha"])["object"]
    if obj["type"] != "commit":
        raise ReleaseError(f"Tag {tag} does not point to a commit.")
    return obj["sha"]


def check_tag(github, tag, sha):
    actual = tag_commit(github, tag)
    if actual is not None and actual != sha:
        raise ReleaseError(f"Tag {tag} points to {actual}, not approved commit {sha}.")
    return actual


def matching_releases(github, tag):
    matches = []
    page = 1
    while True:
        releases = github.api(f"releases?per_page=100&page={page}")
        matches += [release for release in releases if release["tag_name"] == tag]
        if len(releases) < 100:
            return matches
        page += 1


def publish_tagged(github, tag, sha, run_id, paths, notes):
    prerelease = is_prerelease(tag)
    check_sha(sha)
    if not re.fullmatch(r"[0-9]+", run_id):
        raise ReleaseError("Use the GitHub Actions run ID.")

    marker = f"<!-- XcodeMCPKit release run {run_id} at {sha} -->"
    verified = dict(tag_name=tag, target_commitish=sha, name=notes["name"],
                    body=marker + "\n\n" + notes["body"], prerelease=prerelease)
    files = {path.name: path for path in paths}
    if not files or len(files) != len(paths):
        raise ReleaseError("Release assets must have distinct names.")
    digests = {}
    for name, path in files.items():
        with path.open("rb") as source:
            digests[name] = "sha256:" + hashlib.file_digest(source, "sha256").hexdigest()

    def require_tag():
        if check_tag(github, tag, sha) is None:
            raise ReleaseError(f"Missing release tag {tag}.")

    def missing_assets(release):
        remaining = dict(files)
        seen = set()
        for asset in release["assets"]:
            name = asset["name"]
            if name not in files or name in seen:
                raise ReleaseError(f"Unexpected asset on release {tag}: {name}")
            seen.add(name)
            if release["draft"] and asset["state"] == "starter":
                continue
            if asset["state"] != "uploaded" or asset.get("digest") != digests[name]:
                raise ReleaseError(f"Release asset does not match the verified file: {name}")
            del remaining[name]
        return list(remaining.values())

    require_tag()
    matches = matching_releases(github, tag)
    if len(matches) > 1:
        raise ReleaseError(f"Multiple releases use {tag}.")
    release = matches[0] if matches else github.api("releases", "POST", dict(verified, draft=True))
    if publication_fields(release) != verified:
        raise ReleaseError(f"Release {tag} belongs to a different publication or its content changed.")
    pending = missing_assets(release)
    if release["draft"]:
        if pending:
            github.upload(tag, pending)
        release_path = f"releases/{release['id']}"
        release = github.api(release_path)
        if publication_fields(release) != verified:
            raise ReleaseError(f"Release {tag} changed during upload.")
        pending = missing_assets(release)
        if pending:
            raise ReleaseError(f"Release {tag} is missing verified assets.")
        require_tag()
        if release["draft"]:
            release = github.api(release_path, "PATCH", dict(
                verified, draft=False, make_latest="false" if prerelease else "legacy"))
    if release["draft"] or publication_fields(release) != verified or missing_assets(release):
        raise ReleaseError(f"Release {tag} is not fully published.")
    print(f"Published: {release['html_url']}")


def dispatch_tap(github, source_repository, tag, sha, release_dir):
    if is_prerelease(tag):
        print("Prereleases do not start stable tap updates.")
        return
    try:
        result = github.api("actions/workflows/update-formula.yml/dispatches", "POST",
                            dict(ref="main", inputs=dict(source_repository=source_repository,
                                source_tag=tag, source_sha=sha,
                                source_sha256=hashlib.sha256((release_dir / BINARY_ARCHIVE).read_bytes()).hexdigest(),
                                formula_sha256=hashlib.sha256((release_dir / "xcode-mcpkit.rb").read_bytes()).hexdigest())))
    except ReleaseError as error:
        raise ReleaseError(
            f"{error}\nRelease {tag} remains published. Tap dispatch acceptance may be uncertain; "
            "inspect the tap's Actions runs before retrying the notification."
        ) from error
    print(f"Tap update dispatch accepted for {source_repository} {tag}.")
    url = result.get("html_url") if isinstance(result, dict) else None
    print(f"Actions: {url or f'https://github.com/{github.repository}/actions/workflows/update-formula.yml'}")


def verify(github, release_id, sha, digest):
    check_sha(sha)
    release = github.api(f"releases/{release_id}")
    if release["target_commitish"] != sha or fingerprint(release) != digest:
        raise ReleaseError("The release target or approved content changed; publication stopped.")
    if release["prerelease"] != is_prerelease(release["tag_name"]):
        raise ReleaseError("The prerelease state does not match the version tag.")
    check_tag(github, release["tag_name"], sha)
    return release


def formula_string(formula, field, indent="  "):
    declarations = re.findall(rf"^{indent}{re.escape(field)} (.*)$", formula, re.MULTILINE)
    match = re.fullmatch(r'''(["'])([^"'\n]+)\1(?:\s+#.*)?''', declarations[0]) if len(declarations) == 1 else None
    if match is None:
        raise ReleaseError(f"Cannot verify Formula's literal {field} declaration.")
    return match[2]


def formula_number(formula, field, indent="  "):
    declarations = re.findall(rf"^{indent}{re.escape(field)} (.*)$", formula, re.MULTILINE)
    if not declarations:
        return 0
    match = re.fullmatch(r"([0-9]+)(?:\s+#.*)?", declarations[0]) if len(declarations) == 1 else None
    if match is None:
        raise ReleaseError(f"Cannot verify Formula's literal {field} declaration.")
    return int(match[1])


def formula_archive(url):
    match = re.fullmatch(
        r"(https://github\.com/[^/]+/[^/]+)/(?:archive/refs/tags/(v[0-9]+\.[0-9]+\.[0-9]+)\.tar\.gz"
        r"|releases/download/(v[0-9]+\.[0-9]+\.[0-9]+)/" + re.escape(BINARY_ARCHIVE) + ")", url)
    if not match:
        raise ReleaseError("The Formula does not reference a recognized release archive.")
    return match[1], match[2] or match[3], BINARY_ARCHIVE if match[3] else asset_names(match[2], legacy=True)[0]


def verify_homebrew_ready(github, tag, release_dir):
    try:
        expected_formula = (release_dir / "xcode-mcpkit.rb").read_text()
        expected_url = formula_string(expected_formula, "url")
        repository, version_tag, archive = formula_archive(expected_url)
        if version_tag != tag:
            raise ReleaseError("The prepared Formula references a different release tag.")
        source_digest = hashlib.sha256((release_dir / archive).read_bytes()).hexdigest()
        main_sha = github.api("commits/main")["sha"]
        try:
            entry = github.api(f"contents/Formula/xcode-mcpkit.rb?ref={main_sha}")
        except APIError as error:
            if error.status != 404:
                raise
            raise HomebrewPending("The first Formula has not been published yet.") from error
        formula = base64.b64decode(entry["content"]).decode("utf-8")
        actual_url = formula_string(formula, "url")
        if actual_url != expected_url:
            actual_repo, actual_tag, _ = formula_archive(actual_url)
            # The current tap can still contain a source recipe approved before the transfer.
            same_project = actual_repo == repository or {actual_repo, repository} == {
                "https://github.com/lynnswap/XcodeMCPKit", "https://github.com/lynns-lab/XcodeMCPKit",
            }
            if same_project and actual_tag != tag:
                raise HomebrewPending("The public Formula still names a different stable source tag.")
            raise ReleaseError("The public Formula does not match the prepared source URL.")
        if formula_string(formula, "sha256").lower() != source_digest:
            raise ReleaseError("The public Formula does not match the prepared source URL and SHA-256.")
        version = tag.removeprefix("v")
        if re.search(r"^  version\b", formula, re.MULTILINE) and formula_string(formula, "version") != version:
            raise ReleaseError("The public Formula declares a different version.")
        blocks = re.findall(r"^  bottle do\n(.*?)^  end$", formula, re.MULTILINE | re.DOTALL)
        if not blocks:
            raise HomebrewPending("The matching source Formula has no published bottle yet.")
        if len(blocks) != 1:
            raise ReleaseError("The public Formula has no unique bottle specification.")
        bottle = blocks[0]
        root_url = formula_string(bottle, "root_url", "    ")
        revision = formula_number(formula, "revision")
        package_version = f"{version}_{revision}" if revision else version
        bottle_tag = f"xcode-mcpkit-{package_version}"
        asset_root = f"https://github.com/{github.repository}/releases/download/{bottle_tag}"
        legacy_root = f"https://github.com/lynnswap/homebrew-tap/releases/download/{bottle_tag}"
        if root_url != asset_root and (archive == BINARY_ARCHIVE or root_url != legacy_root):
            raise ReleaseError("The bottle URL does not name this version in the approved tap.")
        digests = re.findall(r'''^    sha256 [^\n]*\b(arm64_[a-z0-9_]+): ["']([0-9a-fA-F]{64})["'](?:\s+#.*)?$''',
                             bottle, re.MULTILINE)
        if len(digests) != 1:
            raise ReleaseError("The public Formula has no unique Apple Silicon bottle checksum.")
        platform, bottle_digest = digests[0]
        rebuild = formula_number(bottle, "rebuild", "    ")
        suffix = f".{rebuild}" if rebuild else ""
        bottle_name = f"{bottle_tag}.{platform}.bottle{suffix}.tar.gz"
        try:
            published = github.api("releases/tags/" + quote(bottle_tag, safe=""))
        except APIError as error:
            if error.status != 404:
                raise
            raise HomebrewPending("The matching bottle release is not public yet.") from error
        assets = [asset for asset in published["assets"] if asset["name"] == bottle_name]
        if published["draft"] or not assets:
            raise HomebrewPending("The matching bottle release/asset is not public yet.")
        if len(assets) != 1:
            raise ReleaseError("The matching bottle asset is ambiguous.")
        asset = assets[0]
        if asset["state"] != "uploaded":
            raise HomebrewPending("The matching bottle upload is incomplete.")
        if (asset.get("digest") != "sha256:" + bottle_digest.lower()
                or asset["browser_download_url"] != asset_root + "/" + bottle_name):
            raise ReleaseError("The public bottle asset does not match the Formula's SHA-256 and URL.")
        return dict(tap_sha=main_sha, formula_sha256=hashlib.sha256(formula.encode()).hexdigest(),
                    source_sha256=source_digest,
                    bottle_sha256=bottle_digest.lower(), bottle_url=asset["browser_download_url"])
    except HomebrewPending:
        raise
    except (ReleaseError, KeyError, ValueError, UnicodeError, OSError) as error:
        raise ReleaseError(
            f"Homebrew is not ready for stable publication: {error}\n"
            "Complete the matching tap PR checks and bottle publication, "
            "then re-run the failed Release jobs to reuse the prepared assets and completed builds."
        ) from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    tagged = commands.add_parser("publish-tagged", help="Publish or resume a tagged release")
    tagged.add_argument("--repo", required=True)
    tagged.add_argument("--version", required=True)
    tagged.add_argument("--target", required=True)
    tagged.add_argument("--run-id", required=True)
    tagged.add_argument("--notes", required=True, type=Path)
    tagged.add_argument("--release-dir", required=True, type=Path)
    notify = commands.add_parser("dispatch-tap", help="Request a bottle for a published stable release")
    notify.add_argument("--source-repository", required=True)
    notify.add_argument("--version", required=True)
    notify.add_argument("--target", required=True)
    notify.add_argument("--release-dir", required=True, type=Path)
    for name in ("homebrew-ready", "tap-status"):
        homebrew = commands.add_parser(name, help="Verify public delivery or report normal preparation waits")
        homebrew.add_argument("--version", required=True)
        homebrew.add_argument("--release-dir", required=True, type=Path)
        homebrew.add_argument("--github-output", type=Path)
    arguments = parser.parse_args()
    try:
        if arguments.command == "dispatch-tap":
            dispatch_tap(GitHub(HOMEBREW_TAP), arguments.source_repository, arguments.version,
                         arguments.target, arguments.release_dir)
            return 0
        if arguments.command in ("homebrew-ready", "tap-status"):
            required = not is_prerelease(arguments.version)
            pending = None
            try:
                evidence = verify_homebrew_ready(GitHub(HOMEBREW_TAP), arguments.version,
                                                arguments.release_dir) if required else {}
            except HomebrewPending as error:
                if arguments.command == "homebrew-ready":
                    raise
                evidence, pending = {}, str(error)
            if arguments.github_output:
                with arguments.github_output.open("a", encoding="utf-8") as output:
                    output.write(f"required={'true' if required else 'false'}\n")
                    if arguments.command == "tap-status":
                        output.write(f"ready={'false' if pending else 'true'}\n")
                    for key, value in evidence.items():
                        output.write(f"{key}={value}\n")
            if pending:
                print(json.dumps(dict(ready=False, pending=pending)))
            else:
                print(json.dumps(evidence) if required else "Prereleases do not require stable tap publication.")
            return 0
        verify_package(arguments.release_dir, arguments.version)
        paths = [arguments.release_dir / name for name in asset_names(arguments.version)]
        notes = json.loads(arguments.notes.read_text(encoding="utf-8"))
        publish_tagged(GitHub(arguments.repo), arguments.version, arguments.target, arguments.run_id, paths, notes)
    except (ReleaseError, ValueError, OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
