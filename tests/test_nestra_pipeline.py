"""Integration with real Git state, HTTP and the metadata-only T3 CLI protocol."""
import contextlib
import io
import json
import os
import subprocess

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import test_nestra_run as fx
import test_nestra_climb_roundtrip as http
import nestra_common as common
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
        _, approval = fx.nr._load_and_verify_approval(self.state)
        marker = Path(approval["worktree_path"]) / ".git"
        for damaged in (True, False):
            if damaged:
                marker.write_text("invalid")
            else:
                marker.unlink()
            result = ui.get_run_detail(self.state.parent, ui._run_key_for(self.state.parent,self.state))
            self.assertFalse(result["pipeline"]["verified"])
            self.assertEqual(result["pipeline"]["status"],"blocked")

    @patch.dict(os.environ, NESTRA_RUNTIME_RELAY="1")
    def test_planning_and_review_account_for_both_bridges(self):
        usage = {"input_tokens":100, "cached_input_tokens":40, "output_tokens":25}
        for lens in ("general", "ux-journey", "mobile-plan", "mobile-chat"):
            for label, event in (("Astra",dict(type="turn.completed",usage=usage)),
                                 ("Neon",dict(event="result",result=dict(status="SUCCESS",usage=usage)))):
                with self.subTest(lens=lens, label=label):
                    buf = io.StringIO()
                    args = SimpleNamespace(lens=lens, timeout_seconds=5, idle_timeout_seconds=0)
                    with subprocess.Popen([sys.executable,"-c","print("+repr(json.dumps(event))+")"],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                          start_new_session=True, text=True) as proc, contextlib.redirect_stdout(buf):
                        self.assertEqual(common.stream_partner(proc, "", args, label, lambda x: None, [], None),0)
                    self.assertEqual(p.usage(SimpleNamespace(stdout=buf.getvalue()),label.lower()),125)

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
        record = {"threadId":"id","status":"running","model":"Gemini 4 Neon (High)","title":"private-test-title",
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
        self.assertEqual(p.snapshot(self.state)["activity"]["actor"], "Neon")
        server = SimpleNamespace(runs_root=self.state.parent, idea_store=SimpleNamespace(list_ideas=lambda **kw: []))
        project = dict(repo_path=str(self.repo), project_uid="uid",project_id="a",label="A")
        self.assertEqual(ui._chat_snapshot(server,project)["active_and_recent_runs"], [])
        self.assertEqual(ui.archive_run(self.state.parent, key)[0],200)
        self.assertFalse(ui.discover_runs(self.state.parent))
        self.assertTrue(ui.get_run_detail(self.state.parent,key)["archived"])
        self.assertEqual(ui.archive_run(self.state.parent,key,undo=True)[0],200)

    def test_observer_public_report_follows_one_run_only(self):
        with self.assertRaisesRegex(ValueError, "standalone_observer_required"):
            p.report(self.repo, None)
        self.assertFalse((self.repo / ".report.lock").exists())
        record = dict(threadId="id", status="running", model="astra", title="private title",
                      latestRunId="private run", pendingBackgroundTasks=[{"name":"private task"}],
                      openPullRequestCount=1, updatedAt="2026-03-04T00:00:00Z")
        def update():
            with patch.object(p.subprocess, "run", return_value=SimpleNamespace(stdout=json.dumps([record]))):
                p.mirror(self.repo, "id", self.state, once=True)
        update()
        note = dict(goal="Wydanie Nestry", current="Sprawdzam poprawkę", result="14 błędów",
                    next="Recenzja", done=3, total=5)
        with patch.object(sys, "stdin", io.StringIO(json.dumps(note))), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(p.main(["report", "--state-dir", str(self.state)]), 0)
        card = p.snapshot(self.state)
        self.assertEqual(card["goal"], note["goal"])
        activity = card["activity"]
        self.assertEqual(activity["background_count"], 1)
        self.assertEqual(activity["open_pr_count"], 1)
        self.assertEqual(activity["brief"]["done"], 3)
        key = ui.discover_runs(self.state.parent)[0]["run_key"]
        self.assertEqual(ui.get_run_detail(self.state.parent, key)["pipeline"]["activity"]["brief"]["next"], "Recenzja")
        with patch.dict(os.environ, NESTRA_SECRET_TEST="never-public"):
            with self.assertRaisesRegex(ValueError, "invalid_public_text"):
                p.report(self.state, dict(note, current="Summary never-public"))
        self.assertEqual(p.snapshot(self.state)["activity"]["brief"], activity["brief"])
        self.assertNotIn("private", json.dumps(card))
        self.assertNotIn("private", (self.state / "t3.json").read_text())
        for err in [dict(done=6), dict(done=True), dict(total=0), dict(next="/Users/example"),
                    dict(goal="line\nbreak"), dict(extra="private")]:
            with self.assertRaises(ValueError):
                p.report(self.state, dict(note, **err))
        with patch.object(p.time, "time", return_value=2**34):
            with self.assertRaisesRegex(ValueError, "live_observer_required"):
                p.report(self.state, note)
            self.assertFalse(p.snapshot(self.state)["activity"]["connected"])
        record.update(latestRunId="second run", blockedOnThreadWait=True)
        update()
        self.assertNotIn("brief", p.snapshot(self.state)["activity"])
        self.assertTrue(p.snapshot(self.state)["activity"]["waiting_on_work"])
        p.report(self.state, note)
        p.report(self.state, None)
        self.assertNotIn("brief", p.snapshot(self.state)["activity"])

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
