import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "release", Path(__file__).resolve().parents[1] / "scripts" / "github-release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class GitHubReleaseTests(unittest.TestCase):
    def publish(self, tag, pushed="sha"):
        pages = [[dict(tag_name="v0.25.0", draft=False, prerelease=False)],
                 [dict(tag_name="v0.9.0", draft=False, prerelease=False),
                  dict(tag_name="v0.27.0", draft=True, prerelease=False)]]
        env = dict(RELEASE_TAG=tag, PUSH_SHA=pushed, GITHUB_REPOSITORY="example/app")
        with patch.dict(os.environ, env), patch.object(release, "output",
                side_effect=lambda *a: json.dumps(pages) if a[0] == "gh" else "sha"), \
                patch.object(release.subprocess, "run") as run:
            release.main()
            calls = [c.args[0] for c in run.call_args_list]
            if calls:
                self.assertEqual(calls[0], ["git", "merge-base", "--is-ancestor", "sha", "HEAD"])
            return calls[1:]

    def test_new_stable_and_manual_backfill(self):
        new, = self.publish("v0.26.0")
        self.assertIn("--verify-tag", new)
        self.assertIn("--generate-notes", new)
        self.assertEqual(new[-1], "v0.25.0")
        old, = self.publish("v0.10.0", "")
        self.assertEqual(old[-2:], ["v0.9.0", "--latest=false"])

    def test_preserve_existing_and_skip_nonstable_pushes(self):
        for name in ("v0.25.0", "v0.27.0", "v0.10.0-rc.3", "v0.1.2+build", "v01.0.0"):
            self.assertEqual(self.publish(name), [])
        with self.assertRaises(SystemExit):
            self.publish("v0.26.0", "different")
        with self.assertRaises(SystemExit):
            self.publish("invalid", "")
