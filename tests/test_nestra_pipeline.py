"""Integration with real Git state, HTTP and the metadata-only T3 CLI protocol."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import test_nestra_run as fx
import test_nestra_climb_roundtrip as http
import nestra_pipeline as p
import nestra_ui as ui


class Outcome(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.state = self.root / "runs" / "test"
        fx._init_git_repo(self.repo)
        plan = fx._base_plan(m1_risk=["security"])
        plan["milestones"].pop()
        plan["criteria"].pop()
        self.plan = fx._write_plan(self.repo, plan)
        self.worker = fx._make_worker(self.root, 'from pathlib import Path; Path("m1.txt").write_text("OK1")')
        self.critic = [sys.executable, "-c", "print('CHALLENGE_VERDICT: APPROVE')"]

    def test_outcome_and_unknown_usage_after_restart(self):
        fx.nr.approve_plan(self.repo, self.plan, run_id="verify", state_dir=self.state)
        self.assertEqual(p.snapshot(self.state)["status"], "ready")
        rc, data = fx.nr.execute_run(state_dir=self.state, is_resume=False,
                                     worker_argv=self.worker, challenge_argv=self.critic)
        self.assertEqual(rc, 0, data)
        view = p.snapshot(self.state)
        self.assertTrue(view["verified"])
        self.assertEqual(view["calls"], 2)
        self.assertEqual(view["reported"], 0)
        self.assertIsNone(view["tokens"])
        self.assertTrue(view["criteria"][0]["passed"])
        self.assertEqual(ui.get_run_detail(self.state.parent, ui._run_key_for(self.state.parent,self.state))["pipeline"], view)
        self.assertEqual(p.snapshot(self.state), view)

    def test_unreported_calls_charge_coverage_and_no_doubled_cache(self):
        self.state.mkdir(parents=True)
        call = p.start_call(self.state, "build", "codex")
        self.assertIsNone(p._account(p._calls(self.state, None))["tokens"])
        data = {"type":"turn.completed","usage":{"input_tokens":19,"cached_input_tokens":15,"output_tokens":3}}
        p.finish_call(self.state, call, SimpleNamespace(stdout=json.dumps(data)), "codex")
        self.assertEqual(p._account(p._calls(self.state, None))["tokens"],22)
        p.start_call(self.state, "review", "neon")
        self.assertIsNone(p._account(p._calls(self.state, None))["tokens"])

    def test_completion_under_target(self):
        for direction, score in (("min",4),("max",2)):
            view = dict(verified=True, holdout=score, objective=dict(target=3,direction=direction))
            self.assertFalse(p._target(view))
            self.assertTrue(p._target(dict(view,holdout=3)))
            self.assertFalse(p._target(dict(view,holdout=3,verified=False)))

    def test_t3_has_no_approval_and_never_uses_conversation(self):
        record = {"threadId":"id","status":"running","model":"gemini-4-neon","title":"private-test-title",
                  "updatedAt":"2026-03-04T00:00:00Z"}
        with patch.object(p.subprocess,"run",return_value=SimpleNamespace(stdout=json.dumps([record]))) as cmd:
            p.mirror(self.repo,"id",self.state,once=True)
            self.assertEqual(cmd.call_args.args[0][1:3],["thread","list"])
            with self.assertRaises(ValueError):
                p.mirror(self.repo,"other",self.state,once=True)
        runs = ui.discover_runs(self.state.parent)
        self.assertEqual(len(runs),1)
        key = runs[0]["run_key"]
        self.assertNotIn("private-test-title",json.dumps(runs))
        self.assertNotIn("private-test-title",(self.state/"t3.json").read_text())
        self.assertFalse((self.state/"approval.json").exists())
        self.assertTrue(ui.get_run_detail(self.state.parent,key)["pipeline"]["activity"]["connected"])
        with patch.object(p.time, "time", return_value=2**34):
            self.assertFalse(p.snapshot(self.state)["activity"]["connected"])
        self.assertFalse(ui.get_run_changes(self.state.parent, key)["available"])
        self.assertEqual(ui.launch_detached_run(self.state.parent, key)[0],409)

    def test_remote_view_and_stream(self):
        import urllib.request
        t = http.RoundTrip()
        t.setUp()
        self.addCleanup(t.doCleanups)
        t.approve_registered()
        key = ui._run_key_for(t.runs,t.fixture.state)
        doc = t.request("runs/"+key)["pipeline"]
        self.assertEqual(doc["status"], "ready")
        req = urllib.request.Request(t.origin+"/api/v1/runs/"+key+"/events?once=1",
                                     headers={"Authorization":"Bearer "+t.owner["token"]})
        with urllib.request.urlopen(req,timeout=5) as response:
            stream = response.read().decode()
        self.assertIn("event: pipeline",stream)
        self.assertNotIn(str(t.fixture.root),stream)
