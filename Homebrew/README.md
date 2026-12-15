# Release and distribution

Homebrew and [mise](../README.md#install-with-mise) use the same signed
Apple silicon archive, `xcode-mcpkit-darwin-arm64.tar.gz`. The server, Swift
runtime libraries and `XcodeMCPNativeHost.app` stay together under `libexec`.
The link in `bin` exposes only `xcode-mcp-server`. Xcode supplies the private
frameworks at runtime.

## Publish a tagged release

[Configure signing](#set-up-xcodemcpkit-release-signing) before the first
release. After the reviewed commit reaches the default branch, push its tag.

```sh
git tag vX.Y.Z FULL_COMMIT_SHA
git push origin refs/tags/vX.Y.Z
```

1. The Release workflow checks ancestry, runs the package and process tests
   and builds the server and native host from the tagged commit.
2. Review the tag and commit before approving `release-signing`. The job signs
   the binaries with Developer ID Application, submits a ZIP to Apple, staples
   the ticket to the helper and packs the signed files into the release archive.
3. A separate job checks the signatures and ticket. It serves the candidate
   on loopback for mise to lock and install, then exercises the installed
   helper and HTTP server against a disposable Xcode project.
4. The workflow publishes the verified archive, source, Formula, checksums
   and generated notes. Prereleases such as `v1.0.0-rc.1` also test the Formula
   in an isolated tap. They omit `install.sh` and leave the stable tap and
   GitHub Latest unchanged.

For stable versions, approve `release-publish` to request a Formula update.
[The tap](https://github.com/lynns-lab/homebrew-tap/blob/main/CONTRIBUTING.md)
checks both asset digests and the tagged Formula template. It packages the
signed files into an `arm64_tahoe` bottle for macOS 26 and later. It checks
normal bottle selection, CLI startup and signatures on macOS 26 and the
Xcode 27 runner. On a supported machine without a matching bottle, the Formula
installs the release archive directly.

While the tap update is pending, mise can install the published archive.
The `install.sh` migration uses the version available through Homebrew.
If that keg still has the old server name and the standalone directory
contains `xcode-mcp-server`, the installer leaves those files in place.
Retry the migration when the tap offers the renamed server.

## Set up XcodeMCPKit release signing

1. In **Settings → Environments**, create `release-signing` in XcodeMCPKit.
   Require a maintainer reviewer and allow deployment from release tags
   matching `v*`. Restrict who can create or update those tags using a
   repository ruleset.
2. Export a **Developer ID Application** certificate **with its private key**
   as a password-protected `.p12` file. Use a team App Store Connect API key
   authorized for notarization and keep its `.p8` file.
3. Set the following secrets on the XcodeMCPKit environment. The tap's secrets
   are scoped to the tap repository.

   ```sh
   base64 -i /path/to/DeveloperID.p12 | tr -d '\n' |
     gh secret set DEVELOPER_ID_P12_BASE64 --repo lynns-lab/XcodeMCPKit --env release-signing
   gh secret set DEVELOPER_ID_P12_PASSWORD --repo lynns-lab/XcodeMCPKit --env release-signing
   gh secret set NOTARY_API_PRIVATE_KEY --repo lynns-lab/XcodeMCPKit --env release-signing \
     < /path/to/AuthKey_KEY_ID.p8
   ```

4. Set `APPLE_TEAM_ID` as a repository Actions variable so both signing and
   verification can check the signing team. Set the notarization key ID and
   issuer ID on `release-signing`.

   ```sh
   gh variable set APPLE_TEAM_ID --repo lynns-lab/XcodeMCPKit --body TEAM_ID
   gh variable set NOTARY_API_KEY_ID --repo lynns-lab/XcodeMCPKit --env release-signing --body KEY_ID
   gh variable set NOTARY_API_ISSUER_ID --repo lynns-lab/XcodeMCPKit --env release-signing --body ISSUER_ID
   ```

The post-publication tap dispatch uses the existing `release-publish`
environment. Allow deployment from release tags matching `v*` and keep
`TAP_DISPATCH_APP_CLIENT_ID` and `TAP_DISPATCH_APP_PRIVATE_KEY` there. The
GitHub App installation needs `Actions: write` on `lynns-lab/homebrew-tap`.
Keep the existing `main` deployment rule while legacy drafts still need it.
Use the same Developer ID team as the tap's bottle verifier (`58KPFKMJJW`).

## Retry and legacy drafts

Choose **Re-run failed jobs** on the original run to reuse successful builds
and the signed artifact. The publisher compares the draft with the original
title and body saved in the release notes artifact. Restore those fields if
they were edited. It checks uploaded digests and uploads missing files. Rebuilding and signing again can change
the archive digest. If publication already finished, the publisher verifies
the assets without replacing them. Check the tap's Actions history before
retrying a dispatch whose response was lost.

Reruns use the original workflow commit. Drafts prepared under
`lynnswap/XcodeMCPKit` still require bottle URLs under `lynnswap/homebrew-tap`,
so the resume workflow reports them as blocked after the transfer. Keep the
existing draft and tag intact. For the next release, review the changes and
use a new tag on a commit with the current release workflow.

For other prepared drafts, run `resume-release.yml` on `main` after the
matching bottle is public. This requires a successful preparation and
unexpired artifacts.

## Local verification

Use Python 3.11 or later for the release tests.

```sh
python3 -B -m unittest discover -s scripts/tests -p 'test_release*.py'
python3 -B -m unittest discover -s scripts/tests -p 'test_tagged_publication.py'
python3 -B -m unittest discover -s scripts/tests -p 'test_homebrew_cleanup.py'
actionlint
```

Download the release assets into `release` on an Apple silicon Mac. With Xcode
selected and mise on PATH, run the checks for that version.

```sh
python3 scripts/package_release.py verify --version vX.Y.Z --release-dir release
python3 scripts/test-mise.py release --version vX.Y.Z
```

On a clean Homebrew installation, run `scripts/test-homebrew.sh release` to
install the archive, build a bottle and reinstall from it. This check refuses
to replace an existing keg.

The packager embeds the shared installer from the tap revision in
`Homebrew/installer.json` after verifying its SHA-256. Update both fields
together when adopting changes to migration behavior.
