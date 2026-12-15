"""Release protocol tests; all GitHub writes are in-memory."""
import copy
import contextlib
import io
import hashlib
from pathlib import Path
import tempfile
import json
import subprocess
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release

SHA = "a" * 40
OTHER = "b" * 40


def draft(**changes):
    value = dict(id=42, tag_name="v0.1.0", target_commitish=SHA,
                 name="First release", body="One\n\nTwo\n", prerelease=False,
                 draft=True, assets=[], html_url="https://github.com/example/project/releases/42")
    value.update(changes)
    return value


class FakeGitHub:
    repository = "example/project"

    def __init__(self, item=None):
        self.release = copy.deepcopy(item)
        self.tag = None
        self.calls = []
        self.dispatch_error = False
        self.publish_error = False
        self.before_publish = None
        self.older_page = False
        self.upload_error = False
        self.after_upload = None

    @property
    def writes(self):
        return [call for call in self.calls if call[1] != "GET"]

    def upload(self, tag, paths):
        self.calls.append(("upload", "POST", tag))
        self.release["assets"] += [dict(name=path.name, state="uploaded",
            digest="sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()) for path in paths]
        if self.upload_error:
            self.release["assets"].pop()
            raise subprocess.CalledProcessError(1, "gh release upload")
        if self.after_upload:
            self.after_upload(self)

    def api(self, path, method="GET", data=None):
        self.calls.append((path, method, copy.deepcopy(data)))
        if path.startswith("git/ref/tags/"):
            if self.tag is None:
                raise release.APIError(404, "Not Found")
            return {"object": dict(type="commit", sha=self.tag)}
        if path.startswith("releases?"):
            if self.older_page and path.endswith("page=1"):
                return [draft(id=i, tag_name=f"old-{i}") for i in range(100)]
            return [copy.deepcopy(self.release)] if self.release else []
        if path == "releases" and method == "POST":
            self.release = dict(data, id=42, assets=[], html_url="https://github.com/example/project/releases/42")
            return copy.deepcopy(self.release)
        if path == "actions/workflows/update-formula.yml/dispatches":
            if self.dispatch_error:
                raise release.APIError(503, "Dispatch response unavailable")
            return None
        if path == "releases/42":
            if method == "PATCH":
                if self.publish_error:
                    raise release.APIError(503, "Publication failed")
                if self.before_publish:
                    self.before_publish(self)
                self.release.update({key: value for key, value in data.items() if key != "make_latest"})
            return copy.deepcopy(self.release)
        raise AssertionError((path, method, data))


class ReleaseTests(unittest.TestCase):
    def test_published_release_retries_reject_missing_or_changed_assets_without_writes(self):
        for damage in (lambda assets: assets.pop(),
                       lambda assets: assets[0].update(digest="sha256:" + "0" * 64)):
            github = FakeGitHub()
            github.tag = SHA
            self.publish(github)
            self.assertFalse(github.release["draft"])
            damage(github.release["assets"])
            writes = len(github.writes)
            with self.assertRaises(release.ReleaseError):
                self.publish(github)
            self.assertEqual(len(github.writes), writes)

    def setUp(self):
        self.output = io.StringIO()
        self.redirect = contextlib.redirect_stdout(self.output)
        self.redirect.__enter__()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.release_dir = Path(directory.name)
        for name in release.asset_names("v0.1.0"):
            (self.release_dir / name).write_text("verified " + name)

    def tearDown(self):
        self.redirect.__exit__(None, None, None)

    def publish(self, github):
        paths = [self.release_dir / name for name in release.asset_names("v0.1.0")]
        release.publish_tagged(github, "v0.1.0", SHA, "123", paths,
                               dict(name="v0.1.0", body="Generated notes"))

    def test_stable_tag_notification_starts_only_the_main_tap_workflow(self):
        github = FakeGitHub()
        release.dispatch_tap(github, "lynns-lab/XcodeMCPKit", "v0.1.0", SHA, self.release_dir)
        self.assertEqual(github.writes, [("actions/workflows/update-formula.yml/dispatches", "POST",
            dict(ref="main", inputs=dict(source_repository="lynns-lab/XcodeMCPKit", source_tag="v0.1.0", source_sha=SHA,
                source_sha256=hashlib.sha256((self.release_dir / release.BINARY_ARCHIVE).read_bytes()).hexdigest(),
                formula_sha256=hashlib.sha256((self.release_dir / "xcode-mcpkit.rb").read_bytes()).hexdigest())))])
        self.assertIsNone(github.tag)
        self.assertIsNone(github.release)

    def test_prereleases_and_invalid_tags_do_not_notify_the_stable_tap(self):
        github = FakeGitHub()
        release.dispatch_tap(github, "lynns-lab/XcodeMCPKit", "v0.3.5-rc.1", SHA, self.release_dir)
        for tag in ("custom-v0.1.0", "main", "v0.1.0\n", "v0.1.0; command"):
            with self.subTest(tag=tag), self.assertRaises((release.ReleaseError, ValueError, subprocess.CalledProcessError)):
                release.dispatch_tap(github, "lynns-lab/XcodeMCPKit", tag, SHA, self.release_dir)
        self.assertEqual(github.calls, [])

    def test_failed_notification_reports_the_remaining_tag_without_retrying(self):
        github = FakeGitHub()
        github.dispatch_error = True
        with self.assertRaisesRegex(release.ReleaseError, "Release v0.1.0 remains published"):
            release.dispatch_tap(github, "lynns-lab/XcodeMCPKit", "v0.1.0", SHA, self.release_dir)
        self.assertEqual(len(github.writes), 1)

    def test_annotated_tags_are_peeled(self):
        github = FakeGitHub()
        with patch.object(github, "api", side_effect=[
            {"object": {"type": "tag", "sha": OTHER}},
            {"object": {"type": "commit", "sha": SHA}},
        ]):
            self.assertEqual(release.check_tag(github, "v0.1.0", SHA), SHA)

    def test_lookup_failure_is_not_treated_as_missing_tag(self):
        github = FakeGitHub()
        with patch.object(github, "api", side_effect=release.APIError(403, "Forbidden")):
            with self.assertRaises(release.APIError):
                release.tag_commit(github, "v0.1.0")

    def test_verify_detects_content_target_and_tag_changes_without_writes(self):
        original = draft()
        for changes in (dict(body="Changed"), dict(name="Changed"), dict(prerelease=True),
                        dict(tag_name="v0.2.0"), dict(target_commitish=OTHER)):
            github = FakeGitHub(draft(**changes))
            with self.assertRaises(release.ReleaseError):
                release.verify(github, 42, SHA, release.fingerprint(original))
            self.assertEqual(github.writes, [])
        github = FakeGitHub(original)
        github.tag = OTHER
        with self.assertRaises(release.ReleaseError):
            release.verify(github, 42, SHA, release.fingerprint(original))
        self.assertEqual(github.writes, [])

    def test_verify_ignores_unrelated_metadata_and_never_publishes(self):
        github = FakeGitHub(draft(updated_at="later", download_count=10))
        release.verify(github, 42, SHA, release.fingerprint(draft()))
        self.assertEqual(github.writes, [])
        self.assertTrue(github.release["draft"])

    def test_publish_writes_verified_fields_even_if_the_draft_changes_after_verification(self):
        github = FakeGitHub()
        github.tag = SHA
        github.before_publish = lambda state: state.release.update(
            name="Changed title", body="Changed notes", tag_name="v9.9.9",
            target_commitish=OTHER, prerelease=True)
        self.publish(github)
        self.assertEqual(release.publication_fields(github.release), dict(
            name="v0.1.0", body=f"<!-- XcodeMCPKit release run 123 at {SHA} -->\n\nGenerated notes",
            tag_name="v0.1.0", target_commitish=SHA, prerelease=False))
        self.assertFalse(github.release["draft"])

    def test_changed_uploads_stop_publication(self):
        def corrupt(state):
            state.release["assets"][0]["digest"] = "sha256:" + "0" * 64
        def missing(state):
            state.release["assets"].pop()
        def extra(state):
            state.release["assets"].append(dict(name="unknown.zip"))
        def notes(state):
            state.release["body"] = "Unapproved notes"
        def edited(state):
            state.release["name"] = "Changed title"
            state.release["body"] += "\nChanged notes"
        for mutation in (corrupt, missing, extra, notes, edited):
            with self.subTest(mutation=mutation.__name__):
                github = FakeGitHub()
                github.tag = SHA
                github.after_upload = mutation
                with self.assertRaises(release.ReleaseError):
                    self.publish(github)
                self.assertTrue(github.release["draft"])
                self.assertEqual(github.tag, SHA)

    def test_retry_rejects_edited_notes_even_when_the_run_marker_remains(self):
        github = FakeGitHub()
        github.tag = SHA
        github.publish_error = True
        with self.assertRaises(release.APIError):
            self.publish(github)
        github.publish_error = False
        github.release["body"] += "\nChanged after upload"
        writes = len(github.writes)
        with self.assertRaises(release.ReleaseError):
            self.publish(github)
        self.assertTrue(github.release["draft"])
        self.assertEqual(len(github.writes), writes)

    def test_retry_preserves_existing_uploads_and_completes_the_same_draft(self):
        github = FakeGitHub()
        github.tag = SHA
        github.upload_error = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish(github)
        self.assertTrue(github.release["draft"])
        github.upload_error = False
        self.publish(github)
        self.assertFalse(github.release["draft"])
        self.assertEqual(sum(path == "releases" for path, _, _ in github.writes), 1)

    def test_failed_publication_can_resume_without_recreating_tag(self):
        github = FakeGitHub()
        github.tag = SHA
        github.publish_error = True
        with self.assertRaisesRegex(release.ReleaseError, "Publication failed"):
            self.publish(github)
        self.assertTrue(github.release["draft"])
        github.publish_error = False
        github.older_page = True
        self.publish(github)
        self.assertFalse(github.release["draft"])
        self.assertEqual(sum(path == "upload" for path, _, _ in github.writes), 1)

    def test_missing_or_moved_tag_stops_publication_before_upload(self):
        for tag in (None, OTHER):
            github = FakeGitHub()
            github.tag = tag
            with self.assertRaises(release.ReleaseError):
                self.publish(github)
            self.assertEqual(github.writes, [])

    def test_gh_transport_preserves_json_and_distinguishes_http_failure(self):
        github = release.GitHub("example/project")
        with patch("release.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, 'HTTP/2.0 201 Created\nX: value\n\n{"id":42}', "")
            self.assertEqual(github.api("releases", "POST", {"body": "first\nsecond"}), {"id": 42})
            self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"body": "first\nsecond"})
            run.return_value = subprocess.CompletedProcess([], 1, 'HTTP/2.0 404 Not Found\n\n{"message":"Not Found"}', "")
            with self.assertRaises(release.APIError) as caught:
                github.api("releases/42")
            self.assertEqual(caught.exception.status, 404)
            run.return_value = subprocess.CompletedProcess([], 0, "HTTP/2.0 204 No Content\nX: value\n\n", "")
            self.assertIsNone(github.api("actions/workflows/update-formula.yml/dispatches", "POST", {}))
            run.return_value = subprocess.CompletedProcess([], 0, 'HTTP/2.0 200 OK\n\n{"default_branch":"main"}', "")
            self.assertEqual(github.api("")["default_branch"], "main")
            self.assertEqual(run.call_args.args[0][-1], "repos/example/project")


if __name__ == "__main__":
    unittest.main()
