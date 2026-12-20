"""Offline 0.41 trials using real intervention and terminal outcome writers."""
from __future__ import annotations

import io
import json
import stat
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill/scripts"))
import nestra_improvements as imp
import nestra_interventions as events
import nestra_learning as learning

A, B = "a" * 40, "b" * 40
SOURCE, TARGET = "private-source", "private-target"
TOOL = "environment-check"
CANARY = "unrelated-private-data"


class Library:
    def __init__(self):
        self.decisions = {}
        self.active = B
        self.previous = A
        self.conflicts = []
        self.permissions = {A: [], B: []}
        self.rollbacks = []
        self.refuse = False

    def status(self, project, *, home):
        decision = self.decisions.get(project, "library")
        return dict(decision=decision, configured=decision == "library", recommendation=CANARY,
                    pins={TOOL: self.active}, previous_pins={TOOL: self.previous}, tools={TOOL: [B], CANARY: [A]}, conflicts=self.conflicts)

    def inspect(self, project, tool, sha, *, home):
        return dict(project=project, tool=tool, sha=sha, permissions=self.permissions[sha], files={"file": CANARY})

    def rollback(self, project, tool, expected_sha, *, target_sha, home):
        self.rollbacks.append((project, tool, expected_sha, target_sha, home))
        if self.refuse or expected_sha != self.active or target_sha != A:
            raise ValueError(CANARY)
        self.active = target_sha
        return dict(project=project, tool=tool, sha=target_sha, reverted=expected_sha)


class Improvements(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.auth, self.learning, self.home = (self.root / p for p in ("auth", "learning", "library"))
        self.store = events.InterventionStore(self.auth)
        self.lib = Library()
        stub = patch.dict(sys.modules, nestra_library=self.lib)
        stub.start()
        self.addCleanup(stub.stop)
        self.options = dict(auth_dir=self.auth, learning_dir=self.learning, home=self.home)

    def job(self, name, sha, *, project=TARGET, task="neutral", policy="fixed", elapsed=20, count=2,
            cost=0.1, calls=1, verified=True, status="completed", provenance="measured", pins=None):
        state = self.root / ("state-" + name)
        state.mkdir(exist_ok=True)
        (state / "pipeline.json").write_text(json.dumps({"pipeline_id": name, "goal": CANARY}))
        snapshot = dict(pipeline_id=name, status=status, verified=verified,
                        elapsed_s=elapsed, calls=calls, reported=calls)
        detail = dict(cost_usd=cost, tool_pins={TOOL: sha} if pins is None else pins, private=CANARY)
        return learning.record_pipeline_outcome(
            self.learning, state, snapshot=snapshot, calls_detail=[detail], owner_interventions=count,
            task_id=task, policy_id=policy, project=project, provenance=provenance, link_state=False)

    def context(self, project=SOURCE):
        return imp.conversation_context(project, **self.options)

    def event(self, uid, run="job", why=CANARY, **kwargs):
        return self.store.record("env_setup", CANARY, why, project_uid=uid, project_id=CANARY,
                                 task_summary=CANARY, run_id=run, **kwargs)

    def compare(self, pairs=(("old", "new"),), **kwargs):
        return imp.compare(SOURCE, TARGET, TOOL, A, B, pairs, **self.options, **kwargs)

    def regression(self):
        self.job("old", A)
        self.job("new", B, elapsed=10, count=1, cost=0, verified=False)
        return self.compare()

    def test_unrelated_pin_cannot_offer_rollback(self):
        self.lib.previous = "c" * 40
        result = self.regression()
        self.assertEqual(result["rollback"], "baseline_not_previous_pin")
        self.assertEqual(self.lib.rollbacks, [])

    def test_read_only_no_directory_then_suppressed_or_empty(self):
        self.assertEqual(self.context()["status"], "empty")
        self.assertFalse(self.auth.exists())
        self.event(SOURCE)
        self.event(SOURCE)
        self.event(TARGET, why="different")
        self.event(TARGET, automatable=False)
        self.event(TARGET, event_key="f" * 16, status="waiting")
        self.store.outcome("f" * 16, "declined")
        self.store.record("owner_decision", "ask", CANARY, project_uid=TARGET)
        self.assertEqual(self.context()["status"], "empty")
        self.event(TARGET)
        for choice in ("project", "defer"):
            self.lib.decisions[SOURCE] = choice
            self.assertEqual(self.context(), dict(status="suppressed", summary="", proposals=[]))
        self.assertEqual(self.context("unrelated")["status"], "empty")
        self.assertFalse(self.lib.rollbacks)

    def test_recurrence_and_measured_cost_without_other_project_data(self):
        for uid in (SOURCE, TARGET):
            self.event(uid)
        self.event(SOURCE, event_key="1" * 16, status="blocked")
        self.event(SOURCE, event_key="1" * 16, status="blocked")
        self.job("job", A, project=SOURCE, count=3, cost=.25)
        self.job("other", B, project=TARGET, cost=999)
        self.store.path.chmod(0o400)
        before = self.store.path.read_bytes()
        result = self.context()
        self.assertEqual(result["status"], "available")
        for value in (CANARY, SOURCE, TARGET, "999", str(self.root), "fingerprint"):
            self.assertNotIn(value, json.dumps(result))
        p, = result["proposals"]
        self.assertEqual((p["occurrences"], p["project_count"], p["measured_jobs"]), (3, 2, 1))
        self.assertEqual(p["scope"], "inspect_existing")
        self.assertEqual(p["means"], dict(cost_usd=.25, elapsed_s=20, interventions=3, success_rate=1))
        self.assertEqual(p["estimated_cost_usd"], .5)
        self.assertEqual(p["test_budget"]["pairs"], 1)
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(stat.S_IMODE(self.store.path.stat().st_mode), 0o400)
        self.assertFalse((self.auth / "improvements").exists())
        self.lib.conflicts = [TOOL]
        self.assertEqual(self.context()["proposals"][0]["scope"], "resolve_conflict")

    def test_unknown_cost_not_free_and_symlink_not_read(self):
        self.event(SOURCE)
        self.event(TARGET)
        self.assertIsNone(self.context()["proposals"][0]["estimated_cost_usd"])
        self.job("job", A, project=SOURCE, cost=None)
        self.assertIsNone(self.context()["proposals"][0]["estimated_cost_usd"])
        other = self.root / "other"
        self.store.path.rename(other)
        self.store.path.symlink_to(other)
        self.assertEqual(self.context()["status"], "unavailable")

    def test_choice_before_library_and_private_job_join(self):
        self.lib.decisions[SOURCE] = "undecided"
        self.event(SOURCE)
        self.event(TARGET)
        self.job("job", A, project=TARGET, cost=99)
        result = self.context()
        proposal, = result["proposals"]
        self.assertEqual(proposal["scope"], "choose_repository")
        self.assertEqual(proposal["measured_jobs"], 0)
        self.assertIsNone(proposal["estimated_cost_usd"])
        self.assertNotIn("99", result["summary"])
        self.assertFalse(self.home.exists())

    def test_paired_means_include_failures_and_zero_cost(self):
        self.job("old", A, status="blocked", verified=False)
        self.job("new", B, elapsed=10, count=1, cost=0)
        self.job("old2", A, task="two")
        self.job("new2", B, task="two", elapsed=14, count=1, cost=.1)
        r = self.compare([("old", "new"), ("old2", "new2")])
        self.assertEqual(r["verdict"], "improved")
        self.assertEqual(r["before"]["success_rate"], .5)
        self.assertEqual(r["delta"], dict(elapsed_s=-8, cost_usd=-.05, interventions=-1, success_rate=.5))
        self.assertEqual(r["rollback"], "not_applicable")
        self.assertFalse(self.lib.rollbacks)

    def test_unmatched_synthetic_or_missing_metrics_never_pass(self):
        self.job("old", A)
        for idx, diff in enumerate([dict(elapsed=None), dict(cost=None), dict(calls=2), dict(cost=True),
                                    dict(cost=-1), dict(pins={}), dict(pins={TOOL: A}), dict(task="other"),
                                    dict(policy="other"), dict(project=SOURCE), dict(provenance="synthetic")]):
            name = "new-" + str(idx)
            with self.subTest(diff=diff):
                self.job(name, B, **diff)
                out = self.compare([("old", name)])
                self.assertEqual(out["verdict"], "incomplete")
                self.assertTrue(out["missing"])
        self.assertEqual(self.compare()["verdict"], "incomplete")
        self.job("new", B, cost=10)
        self.assertEqual(self.compare([("new", "old")])["verdict"], "incomplete")
        self.job("new", B, policy="duplicate")
        self.assertEqual(self.compare()["verdict"], "incomplete")
        self.assertFalse(self.lib.rollbacks)

    def test_failed_trials_and_unchanged(self):
        self.job("old", A, verified=False)
        self.job("new", B, verified=False, elapsed=1)
        self.assertEqual(self.compare()["verdict"], "failed")
        self.job("one", A)
        self.job("two", B)
        self.assertEqual(self.compare([("one", "two")])["verdict"], "unchanged")

    def test_explicit_trial_only_audit_and_no_replay(self):
        trial = self.regression()
        self.assertEqual(trial["verdict"], "regressed")
        self.assertEqual(trial["regressed_metrics"], ["success_rate"])
        digest = trial["trial_sha256"]
        self.assertEqual(self.compare(), trial)
        with self.assertRaises(ValueError):
            self.compare(authorize_rollback="0" * 64)
        self.assertFalse(self.lib.rollbacks)
        report = self.compare(authorize_rollback=digest)
        self.assertEqual(report["rollback"], "restored")
        self.assertEqual(self.lib.active, A)
        self.lib.active = B
        with self.assertRaises(FileExistsError):
            self.compare(authorize_rollback=digest)
        self.assertEqual(self.lib.rollbacks, [(TARGET, TOOL, B, A, self.home)])
        receipts = list((self.auth / "improvements").glob("*.json"))
        self.assertEqual(len(receipts), 3)
        for file in receipts:
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
            raw = file.read_text()
            self.assertEqual(json.loads(raw)["trial_sha256"], digest)
            for value in (CANARY, SOURCE, TARGET, str(self.root), TOOL):
                self.assertNotIn(value, raw)

    def test_refused_or_stale_rollback(self):
        digest = self.regression()["trial_sha256"]
        for uid in (SOURCE, TARGET):
            self.lib.decisions[uid] = "project"
            with self.assertRaises(ValueError):
                self.compare(authorize_rollback=digest)
            self.lib.decisions.clear()
        self.lib.active = A
        with self.assertRaises(ValueError):
            self.compare(authorize_rollback=digest)
        self.lib.active = B
        self.lib.permissions[A] = ["more"]
        with self.assertRaises(ValueError):
            self.compare(authorize_rollback=digest)
        self.lib.permissions[A] = []
        self.assertFalse(self.lib.rollbacks)
        self.lib.refuse = True
        out = self.compare(authorize_rollback=digest)
        self.assertEqual(out["rollback"], "refused")
        self.assertNotIn(CANARY, json.dumps(out))
        self.assertTrue((self.auth / "improvements" / (digest + ".result.json")).exists())

    def test_racing_authorizations_have_one_winner(self):
        digest = self.regression()["trial_sha256"]

        def attempt(_):
            try:
                return self.compare(authorize_rollback=digest)["rollback"]
            except (FileExistsError, ValueError):
                return "blocked"

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(attempt, range(8)))
        self.assertEqual(results.count("restored"), 1)
        self.assertEqual(len(self.lib.rollbacks), 1)

    def test_review_receipt_required_and_tampered_receipt_refused(self):
        digest = self.regression()["trial_sha256"]
        path = self.auth / "improvements" / (digest + ".json")
        path.unlink()
        with self.assertRaises(ValueError):
            self.compare(authorize_rollback=digest)
        path.write_text("{}")
        with self.assertRaises(ValueError):
            self.compare(authorize_rollback=digest)
        self.assertFalse(self.lib.rollbacks)

    def test_binding_and_corruption(self):
        digest = self.regression()["trial_sha256"]
        with self.assertRaises(ValueError):
            imp.compare(TARGET, TARGET, TOOL, A, B, [("old", "new")], **self.options)
        with self.assertRaises(ValueError):
            self.compare([("old", "new"), ("old", "more")])
        with self.assertRaises(ValueError):
            imp.compare("other", TARGET, TOOL, A, B, [("old", "new")],
                        authorize_rollback=digest, **self.options)
        path = self.learning / "outcomes.jsonl"
        path.write_text(path.read_text().replace(CANARY, "changed"))
        self.assertEqual(self.compare()["verdict"], "incomplete")
        with self.assertRaises(ValueError):
            self.compare(authorize_rollback=digest)
        self.assertFalse(self.lib.rollbacks)

    def test_cli_measures_then_restores_exact_revision(self):
        self.job("old", A)
        self.job("new", B, cost=.12)
        args = ["--auth-dir", str(self.auth), "--home", str(self.home), "--learning-dir", str(self.learning),
                "compare", "--source", SOURCE, "--project", TARGET, "--tool", TOOL,
                "--before-sha", A, "--after-sha", B, "--pair", "old", "new"]
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(imp.main(args), 0)
        trial = json.loads(out.getvalue())
        self.assertEqual(trial["regressed_metrics"], ["cost_usd"])
        self.assertFalse(self.lib.rollbacks)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(imp.main(args + ["--authorize-rollback", trial["trial_sha256"]]), 0)
        self.assertEqual(json.loads(out.getvalue())["rollback"], "restored")


if __name__ == "__main__":
    unittest.main()
