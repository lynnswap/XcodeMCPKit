"""Check retry behavior at each GitHub release publication boundary."""
import hashlib
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release


class TaggedPublicationTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.paths = [Path(directory) / name for name in (release.BINARY_ARCHIVE, "SHA256SUMS.txt")]
        for path in self.paths:
            path.write_text(path.name)
        self.tag = "v1.2.3"
        self.sha = "a" * 40
        self.release = dict(id=42, name=self.tag, tag_name=self.tag, target_commitish=self.sha,
                            prerelease=False, draft=True, assets=[], html_url="release-url",
                            body=f"<!-- XcodeMCPKit release run 123 at {self.sha} -->\n\nGenerated notes")
        self.github = Mock()
        self.matches = self.enterContext(patch.object(release, "matching_releases", return_value=[self.release]))
        self.enterContext(patch.object(release, "check_tag", return_value=self.sha))

    def asset(self, path, state="uploaded"):
        return dict(name=path.name, state=state,
                    digest="sha256:" + hashlib.sha256(path.read_bytes()).hexdigest())

    def publish(self):
        release.publish_tagged(self.github, self.tag, self.sha, "123", self.paths,
                               dict(name=self.tag, body="Generated notes"))

    def test_creates_draft_then_publishes_verified_assets(self):
        self.matches.return_value = []
        uploaded = dict(self.release, assets=[self.asset(path) for path in self.paths])
        self.github.api.side_effect = [self.release, uploaded, dict(uploaded, draft=False)]
        self.publish()
        self.assertEqual(self.github.api.call_args_list[0].args[0:2], ("releases", "POST"))
        self.assertTrue(self.github.api.call_args_list[0].args[2]["draft"])
        self.github.upload.assert_called_once_with(self.tag, self.paths)
        self.assertEqual(self.github.api.call_args.args[2]["make_latest"], "legacy")

    def test_prerelease_does_not_replace_latest(self):
        self.tag = "v1.2.3-rc.1"
        self.release.update(name=self.tag, tag_name=self.tag, prerelease=True, assets=[self.asset(path) for path in self.paths])
        self.github.api.side_effect = [self.release, dict(self.release, draft=False)]
        self.publish()
        self.assertEqual(self.github.api.call_args.args[2]["make_latest"], "false")

    def test_retries_incomplete_upload_on_existing_draft(self):
        uploaded = [self.asset(path) for path in self.paths]
        self.release["assets"] = [uploaded[0], self.asset(self.paths[1], "starter")]
        complete = dict(self.release, assets=uploaded)
        self.github.api.side_effect = [complete, dict(complete, draft=False)]
        self.publish()
        self.github.upload.assert_called_once_with(self.tag, self.paths[1:])
        self.assertEqual(self.github.api.call_args.args[2]["make_latest"], "legacy")

    def test_already_published_release_is_verified_without_writes(self):
        self.release.update(draft=False, assets=[self.asset(path) for path in self.paths])
        self.publish()
        self.github.upload.assert_not_called()
        self.github.api.assert_not_called()

    def test_rejects_unrelated_draft(self):
        self.release["body"] = "Release notes from a different run."
        with self.assertRaisesRegex(release.ReleaseError, "different publication"):
            self.publish()
        self.github.upload.assert_not_called()
        self.github.api.assert_not_called()

    def test_rejects_asset_with_wrong_digest(self):
        self.release["assets"] = [dict(self.asset(self.paths[0]), digest="sha256:wrong")]
        with self.assertRaisesRegex(release.ReleaseError, "does not match"):
            self.publish()
        self.github.upload.assert_not_called()
        self.github.api.assert_not_called()

class SigningCleanupTests(unittest.TestCase):
    def test_empty_search_list_is_restored_after_identity_lookup_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "libexec/XcodeMCPNativeHost.app").mkdir(parents=True)
            (root / "libexec/xcode-mcp-server").touch()
            temporary = root / "credentials"
            temporary.mkdir()
            for name, script in {
                "base64": "cat",
                "security": """echo "$1 $#" >> "$CALLS"
case "$1" in
  create-keychain) touch "$4" ;;
  find-identity) exit 17 ;;
esac""",
            }.items():
                tool = root / name
                tool.write_text("#!/bin/sh\n" + script + "\n")
                tool.chmod(0o755)
            env = dict(os.environ, PATH=f"{root}:/usr/bin:/bin", CALLS=str(root / "calls"),
                       TMPDIR=str(temporary), APPLE_TEAM_ID="TEST", DEVELOPER_ID_P12_BASE64="test",
                       DEVELOPER_ID_P12_PASSWORD="test", NOTARY_API_PRIVATE_KEY="test",
                       NOTARY_API_KEY_ID="test", NOTARY_API_ISSUER_ID="test")
            result = subprocess.run(["/bin/bash", Path(release.__file__).with_name("sign-release.sh"),
                                     "sign", root, root / release.BINARY_ARCHIVE],
                                    env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("unbound variable", result.stderr)
            calls = (root / "calls").read_text().splitlines()
            self.assertIn("find-identity 5", calls)
            self.assertEqual(calls[-2:], ["list-keychains 4", "delete-keychain 2"])
            self.assertEqual(list(temporary.iterdir()), [])
