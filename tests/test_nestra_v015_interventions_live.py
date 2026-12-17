"""Offline v0.15 acceptance tests with the real registry, runner and HTTP gateway."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

if __package__:
    from .test_nestra_run import _base_plan, _init_git_repo, _make_worker, _write_plan
else:
    from test_nestra_run import _base_plan, _init_git_repo, _make_worker, _write_plan

import nestra_gateway as ng
import nestra_ideas as ni
import nestra_interventions as interventions
import nestra_run as nr
import nestra_ui as ui


class InterventionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.auth = self.root / "auth"
        env = mock.patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED="1", NESTRA_AUTH_DIR=str(self.auth),
                              NESTRA_SECRET_TEST_VALUE="sensitive-canary")
        env.start()
        self.addCleanup(env.stop)
        self.store = interventions.InterventionStore(self.auth)

    def test_cli_record_list_and_analyze(self):
        def cli(*args):
            output = subprocess.check_output(
                [sys.executable, ui.__file__, "interventions", *args, "--json"], text=True,
            )
            self.assertNotIn("sensitive-canary", output)
            return json.loads(output)

        row = cli("record", "--project", "app", "--category", "manual_click", "--no-automatable",
                  "--what", "Confirmed", "--why", "Owner approval", "--task-summary", "sensitive-canary")
        self.assertEqual(cli("list", "--project", "app")["interventions"], [row["intervention"]])
        report = cli("analyze", "--project", "app")
        self.assertEqual(len(report["owner_decisions"]), 1)
        self.assertFalse(report["delegatable_friction"])

    def test_private_append_redaction_and_recovery(self):
        token = "ghp_" + "Z" * 36
        row = self.store.record("auth_login", f"login {token}", "sensitive-canary",
                                task_summary="API_KEY=opaque-value", run_id=token)
        path = self.auth / "interventions.jsonl"
        before = path.read_bytes()
        self.assertEqual(json.loads(before), row)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        for value in (token, "sensitive-canary", "opaque-value"):
            self.assertNotIn(value.encode(), before)
        with path.open("ab") as stream:
            stream.write(b'{"truncated":')
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda i: self.store.record("manual_click", str(i), "Click dialog"), range(101)))
        self.assertTrue(path.read_bytes().startswith(before))
        self.assertEqual(len(self.store.list_entries()), 100)
        self.assertEqual(self.store.list_entries(category="auth_login"), [row])
        self.assertEqual(self.store.analyze_patterns()["delegatable_friction"][0]["count"], 101)

    def test_symlinks_and_locked_runner(self):
        self.auth.mkdir()
        target = self.root / "private"
        target.write_text("unchanged")
        self.store.path.symlink_to(target)
        with self.assertRaises(ValueError):
            self.store.record("other", "action", "reason")
        with self.assertRaises(ValueError):
            self.store.list_entries()
        self.assertEqual(target.read_text(), "unchanged")
        self.store.path.unlink()
        with self.store.path.open("w") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            nr._record_intervention("BLOCKED", run_id="run", reason="scope_violation")
        self.assertEqual(self.store.list_entries(), [])

    def test_owner_veto_and_atomic_candidate_deduplication(self):
        uid = "proj_0123456789ab"
        ideas = ni.IdeaStore(self.auth)
        project = dict(project_id="demo", project_uid=uid)
        for reason in ("Signing expired!", " SIGNING   expired "):
            self.store.record("auth_login", "renewed", reason, **project)
            self.store.record("auth_login", "reviewed", reason, automatable=False, **project)
            self.store.record("owner_decision", "decided", reason, automatable=True, **project)
            self.store.record("env_setup", "setup", reason, project_id="demo", project_uid="proj_000000000000")
        report = self.store.analyze_patterns(**project)
        self.assertEqual([p["count"] for p in report["delegatable_friction"]], [2])
        self.assertEqual([p["count"] for p in report["owner_decisions"]], [2, 2])
        self.assertTrue(all("suggested_automation" not in p for p in report["owner_decisions"]))
        self.assertFalse(ideas.list_ideas(project_uid=uid))
        with ThreadPoolExecutor(max_workers=4) as pool:
            proposals = list(pool.map(lambda _: self.store.propose_automation_ideas(ideas, **project), range(4)))
        self.assertEqual(sum(map(len, proposals)), 1)
        idea, = ideas.list_ideas(project_uid=uid)
        self.assertEqual((idea["state"], idea["occurrences"], idea["linked_draft_ids"]), ("candidate", 1, []))
        ideas.set_state(project_uid=uid, idea_id=idea["id"], state="archived")
        self.assertFalse(self.store.propose_automation_ideas(ideas, **project))

    def test_real_runner_records_each_stop_once_and_survives_registry_failure(self):
        repo = self.root / "repo"
        _init_git_repo(repo)
        project = ng.ProjectRegistry(self.auth).register(project_id="demo", repo_path=repo)
        plan = _base_plan()
        plan["permissions"]["allowed_scope"] = ["m1.txt", "m2.txt"]
        path = _write_plan(repo, plan)
        state = self.root / "state"
        nr.approve_plan(repo_path=repo, plan_path=path, run_id="demo-run", state_dir=state)
        worker = _make_worker(self.root, """
import json, os
from pathlib import Path
Path(os.environ["NESTRA_QUESTION_OUT_FILE"]).write_text(json.dumps({"prompt": "private question"}))
""")
        for resume in (False, True):
            code, _ = nr.execute_run(state_dir=state, is_resume=resume, worker_argv=worker)
            self.assertEqual(code, nr.EXIT_WAITING)
        question, = self.store.list_entries(project_id="demo")
        self.assertEqual((question["category"], question["automatable"]), ("owner_decision", False))
        self.assertEqual(question["project_uid"], project["project_uid"])
        self.assertNotIn("private question", self.store.path.read_text())
        other = self.root / "other"
        nr.approve_plan(repo_path=repo, plan_path=path, run_id="other-run", state_dir=other)
        worker = _make_worker(self.root, "open('outside.txt', 'w').close()")
        code, _ = nr.execute_run(state_dir=other, is_resume=False, worker_argv=worker)
        self.assertEqual(code, nr.EXIT_BLOCKED)
        blocked, = self.store.list_entries(category="scope_fix")
        self.assertTrue(blocked["automatable"])
        with mock.patch.object(interventions, "record_run_intervention", side_effect=OSError) as hook:
            code, _ = nr.execute_run(state_dir=other, is_resume=True, worker_argv=worker)
            self.assertEqual(code, nr.EXIT_BLOCKED)
            hook.assert_called_once()

    def test_gateway_credentials_origin_scopes_and_proposals(self):
        cors = "https://other.example.test"
        server, url = ui.start_ui_server(runs_root=self.root / "runs", auth_dir=self.auth, cors_origins=[cors])
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(.05,), daemon=True).start()
        self.addCleanup(server.shutdown)
        project = server.project_registry.register(project_id="demo", repo_path=self.root)
        for _ in range(2):
            self.store.record("env_setup", "installed", "missing tool", project_id="demo",
                              project_uid=project["project_uid"])

        def token(scope):
            pair = server.device_store.create_pairing_challenge(scopes=[scope], label=scope)
            return server.device_store.redeem_pairing_challenge(code=pair["code"])[1]["token"]

        def request(path, bearer=None, origin=None):
            data = b'{"project_id":"demo"}' if path == "/propose-ideas" else None
            req = urllib.request.Request(url.rstrip("/") + "/api/v1/interventions" + path, data=data)
            if bearer:
                req.add_header("Authorization", "Bearer " + bearer)
            if origin:
                req.add_header("Origin", origin)
            try:
                with urllib.request.urlopen(req, timeout=5) as response:
                    return response.status, json.load(response)
            except urllib.error.HTTPError as error:
                return error.code, json.load(error)

        reader, chat = token("read"), token("chat")
        for path in ("", "/patterns", "/propose-ideas"):
            self.assertEqual(request(path)[0], 401)
        self.assertEqual(request("/patterns", chat)[0], 403)
        self.assertEqual(len(request("?limit=1", reader)[1]["interventions"]), 1)
        self.assertEqual(request("/patterns", reader)[1]["delegatable_friction"][0]["count"], 2)
        origin = url.rstrip("/")
        self.assertEqual(request("/propose-ideas", reader, origin)[0], 403)
        for bad in (None, cors):
            self.assertEqual(request("/propose-ideas", chat, bad)[0], 403)
        for count in (1, 0):
            code, result = request("/propose-ideas", chat, origin)
            self.assertEqual((code, result.get("created")), (200, count), result)
