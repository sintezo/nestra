"""Real, disposable Git repositories. No model, network service or installed Nestra required."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill/scripts"))
import nestra_library as lib


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True,
                                   env=dict(PATH=os.environ["PATH"], GIT_CONFIG_GLOBAL=os.devnull,
                                            GIT_CONFIG_NOSYSTEM="1")).strip()


class ToolLibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.a, self.b = self.root / "state-a", self.root / "state-b"
        self.packages = self.root / "exchange"
        self.packages.mkdir()
        self.pkg = self.root / "neutral"
        self.pkg.mkdir()
        self.stage()

    def stage(self, n=1, permissions=(), **kw):
        manifest = dict(tool="offset", purpose="Offset an integer", input="integer", output="integer",
                        second_use="Adjust another counter", review="approved", rollback="Restore previous pin",
                        rights="cleared", scope="independent", dependencies=["python3.9+-stdlib"],
                        permissions=list(permissions), platform="any")
        manifest.update(kw)
        self.write("manifest.json", manifest)
        self.write("tests.json", [dict(context="timer", input=1, expected=1+n),
                                  dict(context="index", input=4, expected=4+n)])
        (self.pkg / "tool.py").write_text(f"def run(value):\n    return value + {n}\n")

    def write(self, name, obj):
        (self.pkg / name).write_text(json.dumps(obj))

    def configure(self, home, **kw):
        host, peer = ("alpha", "beta") if home == self.a else ("beta", "alpha")
        args = dict(project="p", repo=self.root / host, library="tools", host=host, peers=[peer], home=home)
        args.update(kw)
        preview = lib.setup(**args)
        return lib.setup(**args, approve=preview["approval"])

    def publish(self, home):
        approval = lib.propose("p", self.pkg, home=home)["approval"]
        return lib.publish("p", self.pkg, approval, home=home)["sha"]

    def send(self, home, sha):
        approved = lib.send("offset", sha, home=home)["approval"]
        return lib.send("offset", sha, home=home, approve=approved)

    def activate(self, home, sha, project="p", allow=()):
        approved = lib.inspect(project, "offset", sha, home=home)["approval"]
        return lib.activate(project, "offset", sha, approved, allow=allow, home=home)

    def test_private_state_must_be_disjoint_from_library(self):
        with self.assertRaises(lib.LibraryError):
            self.configure(self.a, repo=self.a / "inside.git")

    def test_owner_opt_in_and_read_only_recommendation(self):
        expected = "Nagrasz dowolne okno."
        self.assertIn(expected, lib.recommendation("p", expected, home=self.a))
        self.assertEqual(lib.status("p", home=self.a)["decision"], "undecided")
        repo = self.root / "alpha"
        preview = lib.setup("p", repo, "alpha", "tools", home=self.a)
        with self.assertRaises(lib.LibraryError):
            lib.setup("p", repo, "alpha", "tools", folder=self.packages, home=self.a, approve=preview["approval"])
        self.assertFalse(repo.exists())
        self.assertFalse(self.a.exists())
        for choice in ("defer", "project"):
            lib.decide("p", choice, home=self.a)
            self.assertEqual(lib.status("p", home=self.a)["decision"], choice)
            self.assertFalse(lib.recommendation("p", home=self.a))
            with self.assertRaises(lib.LibraryError):
                self.publish(self.a)
            self.assertFalse(repo.exists())
        self.configure(self.a)
        self.assertEqual(lib.status("p", home=self.a)["decision"], "library")
        self.assertEqual(git(repo, "remote"), "")
        with self.assertRaises(lib.LibraryError):
            self.configure(self.a)
        lib.decide("q", "project", home=self.a)
        with self.assertRaises(lib.LibraryError):
            lib.propose("q", self.pkg, home=self.a)

    def test_classification_is_conservative(self):
        def scope(**kw):
            return lib.classify("p", "offset", home=self.a, **kw)["scope"]
        self.assertEqual(scope(owner_action=True), "owner")
        self.assertEqual(scope(independent=True), "project")
        self.assertEqual(scope(independent=True, rights_clear=True, private=True), "project")
        self.assertEqual(scope(rights_clear=True, project_bound=True), "project")
        self.assertEqual(scope(rights_clear=True, project_bound=True, separable=True), "split")
        self.assertEqual(scope(rights_clear=True, independent=True), "candidate")
        self.configure(self.a)
        self.publish(self.a)
        self.assertEqual(scope(rights_clear=True, independent=True), "existing")

    def test_reject_private_data_unreviewed_scope_and_extra_files(self):
        self.configure(self.a)
        for kw in [dict(purpose="/Users/example/input.txt"), dict(input="token=secret"),
                   dict(scope="private"), dict(review="pending"), dict(rights="unclear"),
                   dict(dependencies=["pip"]), dict(permissions=["../../foo"])]:
            self.stage(**kw)
            with self.assertRaises(lib.LibraryError):
                lib.propose("p", self.pkg, home=self.a)
        self.stage()
        (self.pkg / ".env").touch()
        with self.assertRaises(lib.LibraryError):
            lib.propose("p", self.pkg, home=self.a)
        (self.pkg / ".env").unlink()
        file = self.pkg / "tool.py"
        file.rename(self.root / "outside")
        file.symlink_to(self.root / "outside")
        with self.assertRaises((lib.LibraryError, OSError)):
            lib.propose("p", self.pkg, home=self.a)
        self.assertFalse(git(self.root / "alpha", "for-each-ref"))

    def test_exact_review_and_neutral_second_example_before_publication(self):
        self.configure(self.a)
        proposal = lib.propose("p", self.pkg, home=self.a)
        self.stage(permissions=["camera"])
        with self.assertRaises(lib.LibraryError):
            lib.publish("p", self.pkg, proposal["approval"], home=self.a)
        self.stage()
        (self.pkg / "tool.py").write_text("def run(value): return 2")
        with self.assertRaisesRegex(lib.LibraryError, "index"):
            self.publish(self.a)
        self.assertFalse(git(self.root / "alpha", "for-each-ref"))
        self.write("tests.json", [dict(input=1, expected=2, context="first")] * 2)
        with self.assertRaisesRegex(lib.LibraryError, "distinct"):
            self.publish(self.a)
        other = "darwin" if sys.platform == "linux" else "linux"
        self.stage(platform=other)
        with self.assertRaisesRegex(lib.LibraryError, "incompatible"):
            self.publish(self.a)

    def test_existing_library_and_no_project_history(self):
        project = self.root / "source"
        project.mkdir()
        git(project, "init", "-q")
        (project / "client.txt").write_text("sensitive customer")
        git(project, "add", ".")
        git(project, "-c", "user.name=Customer", "-c", "user.email=client@example.org", "commit", "-qm", "private")
        with self.assertRaises(lib.LibraryError):
            self.configure(self.a, repo=project / "copy")
        with self.assertRaises(lib.LibraryError):
            self.configure(self.a, repo=project, existing=True)
        self.configure(self.a)
        repo = self.root / "alpha"
        with patch.dict(os.environ, GIT_DIR=str(project / ".git"), GIT_AUTHOR_NAME="private author"):
            sha = self.publish(self.a)
        self.assertEqual(git(repo, "rev-list", "--all"), sha)
        self.assertEqual(git(repo, "ls-tree", "--name-only", sha).splitlines(),
                         ["manifest.json", "tests.json", "tool.py"])
        info = git(repo, "log", "--all", "--format=fuller", "-p")
        for private in ("sensitive customer", str(project), "private", "client@example.org", "Customer"):
            self.assertNotIn(private, info)
        other = self.root / "new-state"
        result = self.configure(other, existing=True, repo=repo, host="alpha", peers=["beta"])
        self.assertEqual(result["tools"], {"offset": [sha]})
        self.assertFalse(result["pins"])
        with self.assertRaisesRegex(lib.LibraryError, "dedicated local replica"):
            self.configure(self.b, existing=True, repo=repo)
        self.configure(self.a, existing=True, folder=self.packages)
        self.send(self.a, sha)
        self.assertEqual(len(list(self.packages.iterdir())), 1)

    def test_offline_bundle_conflicts_merge_and_partial_recovery(self):
        for home in (self.a, self.b):
            self.configure(home, folder=self.packages)
        original = self.publish(self.a)
        self.send(self.a, original)
        with self.assertRaisesRegex(lib.LibraryError, "already exists"):
            self.send(self.a, original)
        data = next(self.packages.iterdir())
        good = data.read_bytes()
        data.write_bytes(good[:-50])
        self.assertIn(original, git(self.root / "beta", "bundle", "verify", str(data)))
        with self.assertRaisesRegex(lib.LibraryError, "fetch"):
            lib.receive("offset", "alpha", original, home=self.b)
        self.assertFalse(lib.status("p", home=self.b)["tools"])
        self.assertFalse(git(self.root / "beta", "for-each-ref"))
        data.write_bytes(good)
        self.assertEqual(lib.candidates(home=self.b)[0]["verified"], False)
        with patch.object(lib, "_test", side_effect=AssertionError("premature execution")):
            lib.receive("offset", "alpha", original, home=self.b)
            preview = lib.inspect("p", "offset", original, home=self.b)
            with self.assertRaises(lib.LibraryError):
                lib.activate("p", "offset", original, "stale", home=self.b)
        self.assertEqual(preview["origin"], "alpha")
        self.assertFalse(lib.status("p", home=self.b)["pins"])
        self.activate(self.b, original)
        self.stage(2)
        left = self.publish(self.a)
        self.stage(3)
        right = self.publish(self.b)
        self.send(self.a, left)
        self.send(self.b, right)
        for host, home, sha in [("alpha", self.b, left), ("beta", self.a, right)]:
            self.assertTrue(lib.receive("offset", host, sha, home=home)["conflict"])
            state = lib.status("p", home=home)
            self.assertEqual(state["conflicts"], ["offset"])
            self.assertEqual(set(state["tools"]["offset"]), {left, right})
            self.assertIn("offset", state["recommendation"])
        self.assertEqual(lib.pin("p", "offset", home=self.b)["sha"], original)
        self.stage(4)
        merged = self.publish(self.b)
        self.assertEqual(set(git(self.root / "beta", "show", "-s", "--format=%P", merged).split()), {left, right})
        self.send(self.b, merged)
        self.assertFalse(lib.receive("offset", "beta", merged, home=self.a)["conflict"])
        self.assertFalse((self.packages / ".git").exists())

    def test_remote_bare_exact_sha_and_host_provenance(self):
        git(self.packages, "init", "-q", "--bare")
        for home in (self.a, self.b):
            self.configure(home, remote=self.packages)
        sha = self.publish(self.a)
        with self.assertRaises(lib.LibraryError):
            lib.send("offset", sha, approve="wrong", home=self.a)
        self.assertFalse(git(self.packages, "for-each-ref"))
        self.send(self.a, sha)
        with self.assertRaises(lib.LibraryError):
            self.send(self.a, sha)
        self.assertEqual(lib.candidates(home=self.b)[0]["sha"], sha)
        fake = "1" * 40
        git(self.packages, "update-ref", "refs/heads/nestra/tools/offset/alpha/" + fake, sha)
        with self.assertRaisesRegex(lib.LibraryError, "unexpected commit"):
            lib.receive("offset", "alpha", fake, home=self.b)
        with self.assertRaisesRegex(lib.LibraryError, "source host"):
            lib.receive("offset", "unknown", sha, home=self.b)
        self.configure(self.b, existing=True, peers=["alpha", "gamma"], remote=self.packages)
        git(self.packages, "update-ref", "refs/heads/nestra/tools/offset/gamma/" + sha, sha)
        with self.assertRaisesRegex(lib.LibraryError, "origin host"):
            lib.receive("offset", "gamma", sha, home=self.b)
        self.assertFalse(git(self.root / "beta", "for-each-ref"))
        lib.receive("offset", "alpha", sha, home=self.b)
        self.assertEqual(self.activate(self.b, sha)["sha"], sha)
        with self.assertRaisesRegex(lib.LibraryError, "already present"):
            lib.receive("offset", "alpha", sha, home=self.b)
        self.stage(2)
        left = self.publish(self.a)
        self.stage(3)
        right = self.publish(self.b)
        self.send(self.a, left)
        self.send(self.b, right)
        for home, host, incoming in [(self.a, "beta", right), (self.b, "alpha", left)]:
            result = lib.receive("offset", host, incoming, home=home)
            self.assertTrue(result["conflict"])
            self.assertEqual(set(result["tips"]), {left, right})
        self.assertEqual(lib.pin("p", "offset", home=self.b)["sha"], sha)

    def test_project_pins_permission_changes_failed_test_and_cas_rollback(self):
        self.configure(self.a)
        v1 = self.publish(self.a)
        running = self.activate(self.a, v1)
        self.stage(2, permissions=["screen"])
        v2 = self.publish(self.a)
        with self.assertRaisesRegex(lib.LibraryError, "permissions"):
            self.activate(self.a, v2)
        with patch.object(lib, "_test", side_effect=lib.LibraryError("test failed")):
            with self.assertRaisesRegex(lib.LibraryError, "test failed"):
                self.activate(self.a, v2, allow=["screen"])
        self.assertEqual(lib.pin("p", "offset", home=self.a), running)
        current = self.activate(self.a, v2, allow=["screen"])
        other = self.activate(self.a, v2, project="other", allow=["screen"])
        self.assertEqual(current["permissions"], ["screen"])
        self.assertNotEqual(current["path"], running["path"])
        with self.assertRaises(lib.LibraryError):
            lib.rollback("p", "offset", v2, target_sha="1" * 40, home=self.a)
        with self.assertRaises(lib.LibraryError):
            lib.rollback("other", "offset", v2, target_sha=v1, home=self.a)

        def revert(_):
            try:
                return lib.rollback("p", "offset", v2, target_sha=v1, home=self.a)
            except lib.LibraryError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            successes = [v for v in pool.map(revert, range(2)) if v]
        self.assertEqual(successes, [{"project": "p", "tool": "offset", "sha": v1, "reverted": v2}])
        self.assertEqual(lib.pin("other", "offset", home=self.a), other)
        self.assertEqual(lib.pin("p", "offset", home=self.a), running)
        self.assertTrue((Path(current["path"]) / "tool.py").exists())
        self.activate(self.a, v1, project="other")
        with self.assertRaisesRegex(lib.LibraryError, "additional permissions"):
            lib.rollback("other", "offset", v1, home=self.a)

    def test_no_overwrite_of_tampered_snapshot(self):
        self.configure(self.a)
        sha = self.publish(self.a)
        pin = self.activate(self.a, sha)
        path = Path(pin["path"]) / "tool.py"
        path.chmod(0o600)
        path.write_text("changed")
        with self.assertRaisesRegex(lib.LibraryError, "installed version changed"):
            lib.pin("p", "offset", home=self.a)
        with self.assertRaisesRegex(lib.LibraryError, "installed version changed"):
            self.activate(self.a, sha, project="other")
        self.assertEqual(path.read_text(), "changed")
        self.assertFalse(lib.status("other", home=self.a)["pins"])

    def test_configuration_rejects_untrusted_git_and_unknown_history(self):
        for remote in ["ext::something", "https://user:password@example.org/path", "ssh://-bad/path"]:
            with self.assertRaises(lib.LibraryError):
                self.configure(self.a, remote=remote)
        repo = self.root / "alpha"
        repo.mkdir()
        git(repo, "init", "-q", "--bare")
        git(repo, "config", "core.hooksPath", "custom")
        with self.assertRaises(lib.LibraryError):
            self.configure(self.a, existing=True)
        git(repo, "config", "--unset", "core.hooksPath")
        tree = git(repo, "hash-object", "-t", "tree", "-w", os.devnull)
        foreign = git(repo, "-c", "user.name=Other", "-c", "user.email=other@localhost",
                      "commit-tree", tree, "-m", "unrelated history")
        git(repo, "update-ref", "refs/heads/main", foreign)
        with self.assertRaisesRegex(lib.LibraryError, "unrelated history"):
            self.configure(self.a, existing=True)
        self.assertFalse(lib.status("p", home=self.a)["configured"])

    def test_reject_foreign_parent_before_import(self):
        git(self.packages, "init", "-q", "--bare")
        self.configure(self.a, remote=self.packages)
        self.configure(self.b, remote=self.packages)
        sha = self.publish(self.a)
        repo = self.root / "alpha"
        foreign = git(repo, "-c", "user.name=Other", "-c", "user.email=other@localhost",
                      "commit-tree", sha + "^{tree}", "-m", "private project history")
        body = git(repo, "cat-file", "commit", sha).replace("author ", "parent " + foreign + "\nauthor ") + "\n"
        forged = lib._write_object(repo, "commit", body.encode())
        ref = f"refs/heads/nestra/tools/offset/alpha/{forged}"
        lib._git(repo, "push", str(self.packages), forged + ":" + ref)
        with self.assertRaisesRegex(lib.LibraryError, "provenance"):
            lib.receive("offset", "alpha", forged, home=self.b)
        self.assertFalse(lib.status("p", home=self.b)["tools"])
        self.assertFalse(git(self.root / "beta", "for-each-ref"))

    @unittest.skipUnless(sys.platform == "darwin", "Mac sandbox profile")
    def test_neutral_tests_cannot_read_project_files(self):
        self.configure(self.a)
        (self.root / "private.txt").write_text("1")
        (self.pkg / "tool.py").write_text("def run(value): return value + int(open(" +
                                         repr(str(self.root / "private.txt")) + ").read())")
        # Exercise the OS sandbox independently of the earlier private-path filter.
        with patch.object(lib, "_PRIVATE", re.compile(r"(?!)")), self.assertRaisesRegex(lib.LibraryError, "failed neutral test"):
            self.publish(self.a)

    def test_cli_previews_setup_commit_pin_and_persistent_denial(self):
        def cli(*args):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(lib.main(["--home", str(self.a), *args]), 0)
                return json.loads(out.getvalue())

        project = ["--project", "p"]
        setup = ["setup", *project, "--host", "alpha", "--library", "tools", "--repo", str(self.root / "alpha")]
        preview = cli(*setup)
        self.assertFalse(self.a.exists())
        cli(*setup, "--approve", preview["approval"])
        pkg = [*project, "--directory", str(self.pkg)]
        approval = cli("propose", *pkg)["approval"]
        sha = cli("publish", *pkg, "--approve", approval)["sha"]
        target = [*project, "--tool", "offset", "--sha", sha]
        approval = cli("inspect", *target)["approval"]
        cli("activate", *target, "--approve", approval)
        self.assertEqual(cli("pin", *project, "--tool", "offset")["sha"], sha)
        cli("decide", *project, "defer")
        self.assertEqual(cli("status", *project)["recommendation"], "")



    def test_actual_second_project_trial_and_restore(self):
        import nestra_improvements as imp
        self.configure(self.a)
        lib.decide("second", "library", home=self.a)
        old = self.publish(self.a)
        self.activate(self.a, old, "second")
        cases = self.root / "neutral.json"
        cases.write_text(json.dumps([dict(context="first", input=31, expected=32),
                                     dict(context="second", input=41, expected=42)]))
        options = dict(home=self.a, auth_dir=self.root / "auth")
        first = imp.measure("second", "offset", cases, **options)
        self.assertTrue(first["passed"])
        self.stage(n=2)
        new = self.publish(self.a)
        self.activate(self.a, new, "second")
        last = imp.measure("second", "offset", cases, **options)
        self.assertFalse(last["passed"])
        args = ("p", "second", "offset", old, new, [(first["pipeline_id"], last["pipeline_id"])])
        report = imp.compare(*args, **options)
        self.assertEqual(report["verdict"], "regressed", report)
        self.assertEqual(report["rollback"], "owner_approval_required")
        self.assertEqual(lib.pin("second", "offset", home=self.a)["sha"], new)
        result = imp.compare(*args, authorize_rollback=report["trial_sha256"], **options)
        self.assertEqual(result["rollback"], "restored")
        self.assertEqual(lib.pin("second", "offset", home=self.a)["sha"], old)


if __name__ == "__main__":
    unittest.main()
