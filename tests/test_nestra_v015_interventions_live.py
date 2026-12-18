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

    def test_preflight_block_is_not_a_worker_session(self):
        repo = self.root / "repo"
        _init_git_repo(repo)
        state = self.root / "state"
        nr.approve_plan(repo_path=repo, plan_path=_write_plan(repo, _base_plan()), run_id="spring", state_dir=state)
        with mock.patch.object(nr, "_git_current_branch", return_value="unexpected"):
            code, result = nr.execute_run(state_dir=state, is_resume=False)
        self.assertEqual(code, nr.EXIT_BLOCKED, result)
        row, = self.store.list_entries()
        self.assertEqual(row["status"], "blocked")
        self.assertIsNone(row["session"])

    def test_inbox_completion_folds_one_private_incident_per_stop(self):
        repo = self.root / "repo"
        _init_git_repo(repo)
        project = ng.ProjectRegistry(self.auth).register(project_id="demo", repo_path=repo)
        plan = _base_plan(retries=5)
        plan["criteria"].pop()
        plan["milestones"].pop()
        state = self.root / "state"
        nr.approve_plan(repo_path=repo, plan_path=_write_plan(repo, plan), run_id="spring", state_dir=state)
        for i, (request, answer, expected) in enumerate((
            ({"manual_step": "auth_login", "token": "private-login"}, "Completed", "confirmed"),
            ({"manual_step": "env_setup"}, "Unable to complete", "declined"),
            ({"manual_step": "manual_click", "prompt": "private-decision"}, "private-answer", "answered"),
        )):
            worker = _make_worker(self.root, "import os, pathlib\n"
                                  f"pathlib.Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text({json.dumps(request)!r})")
            code, result = nr.execute_run(state_dir=state, is_resume=bool(i), worker_argv=worker)
            self.assertEqual(code, nr.EXIT_WAITING, result)
            q = result["open_question"]
            row = self.store.list_entries()[0]
            self.assertEqual((row["status"], row["run_id"], row["session"], row["milestone"]),
                             ("waiting", "spring", i + 1, "M1"))
            self.assertEqual(row["category"], request["manual_step"] if i < 2 else "owner_decision")
            if i < 2:
                self.assertEqual(q["options"], ["Completed", "Unable to complete"])
            nr.enqueue_owner_decision(state, question_id=q["question_id"], answer=answer,
                                      expected_state_seq=q["seq"], idempotency_key=f"test-{i}")
            self.assertEqual(self.store.list_entries()[0]["status"], "waiting")
        # A fresh worker sees both earlier prerequisites with their respective answers.
        # The mixed prompt above remains a normal decision and cannot inject a step.
        worker = _make_worker(self.root, """
import os, pathlib
prompt = pathlib.Path(os.environ["NESTRA_PROMPT_FILE"]).read_text(encoding="utf-8")
assert "Manual step auth_login (Sign in on the Mac) — Owner answer: Completed" in prompt
assert "Manual step env_setup (Finish local setup) — Owner answer: Unable to complete" in prompt
assert "Manual step manual_click" not in prompt
assert "private-login" not in prompt
open("m1.txt", "w").write("OK1")
""")
        code, result = nr.execute_run(state_dir=state, is_resume=True, worker_argv=worker)
        self.assertEqual(code, nr.EXIT_OK, result)
        rows = self.store.list_entries(project_id="demo", project_uid=project["project_uid"])
        self.assertEqual([r["status"] for r in rows], ["answered", "declined", "confirmed"])
        self.assertTrue(all(r["updated_at"] >= r["ts"] for r in rows))
        self.assertNotIn("private-", self.store.path.read_text())
        self.assertNotIn(str(repo), self.store.path.read_text())
        report = self.store.analyze_patterns("demo", project_uid=project["project_uid"], recent=2)
        self.assertEqual(report["recent"], rows[:2])
        self.assertEqual([p["count"] for p in report["owner_decisions"]], [1])
        self.assertEqual([p["count"] for p in report["delegatable_friction"]], [1, 1])

    def test_manual_step_answer_during_push_reaches_next_worker_without_resume(self):
        repo = self.root / "repo"
        _init_git_repo(repo)
        plan = _base_plan(retries=3)
        plan["criteria"].pop()
        plan["milestones"].pop()
        state = self.root / "state"
        nr.approve_plan(repo_path=repo, plan_path=_write_plan(repo, plan), run_id="spring", state_dir=state)
        worker = _make_worker(self.root, """
import os, pathlib
if os.environ["NESTRA_ATTEMPT"] == "1":
    pathlib.Path(os.environ["NESTRA_QUESTION_OUT_FILE"]).write_text('{"manual_step":"manual_click"}')
else:
    prompt = pathlib.Path(os.environ["NESTRA_PROMPT_FILE"]).read_text(encoding="utf-8")
    assert "Manual step manual_click (Complete the manual step) — Owner answer: Completed" in prompt
    pathlib.Path("m1.txt").write_text("OK1")
""")

        def answer_during_push():
            q = nr.get_status(state)["open_question"]
            nr.enqueue_owner_decision(state, question_id=q["question_id"], answer="Completed",
                                      expected_state_seq=q["seq"], idempotency_key="during-push")

        code, result = nr.execute_run(state_dir=state, is_resume=False, worker_argv=worker,
                                      push_notifier=answer_during_push)
        self.assertEqual(code, nr.EXIT_OK, result)
        row, = self.store.list_entries()
        self.assertEqual((row["category"], row["status"]), ("manual_click", "confirmed"))
        answer, = nr.get_status(state)["answered_questions"].values()
        self.assertEqual(answer["manual_step"], "manual_click")

    def test_select_one_candidate_and_ignore_unbound_history(self):
        uid = "proj_0123456789ab"
        ideas = ni.IdeaStore(self.auth)
        project = dict(project_id="demo", project_uid=uid)
        for _ in range(2):
            self.store.record("env_setup", "setup", "old registration", project_id="demo")
            self.store.record("manual_click", "click", "foreign", project_id="demo", project_uid="proj_000000000000")
            self.store.record("env_setup", "setup", "SDK", **project)
            selected = self.store.record("manual_click", "clicked", "Calendar", **project)
            veto = self.store.record("owner_decision", "decided", "Review", **project)
        self.assertEqual(len(self.store.list_entries(**project)), 6)
        self.assertEqual(self.store.propose_automation_ideas(ideas, **project, fingerprint=veto["fingerprint"]), [])
        saved, = self.store.propose_automation_ideas(ideas, **project, fingerprint=selected["fingerprint"])
        self.assertIn("Calendar", saved["text"])
        self.assertEqual(ideas.list_ideas(project_uid=uid), [saved])
        self.assertEqual(self.store.propose_automation_ideas(ideas, **project, fingerprint=selected["fingerprint"]), [])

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

        def request(path, bearer=None, origin=None, body=None):
            data = b'{"project_id":"demo"}' if path == "/propose-ideas" else None
            if body is not None:
                data = json.dumps(body).encode()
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
        report = request("/patterns?project_id=demo", reader)[1]
        self.assertEqual(len(report["recent"]), 2)
        selection = dict(project_id="demo", project_uid=report["project_uid"],
                         fingerprint=report["delegatable_friction"][0]["fingerprint"])
        self.assertEqual(request("/propose-one", reader, origin, selection)[0], 403)
        self.assertEqual(request("/propose-one", chat, cors, selection)[0], 403)
        for key in ("fingerprint", "project_uid"):
            self.assertEqual(request("/propose-one", chat, origin, {**selection, key: "invalid"})[0], 400)
        for count in (1, 0):
            code, result = request("/propose-ideas", chat, origin)
            self.assertEqual((code, result.get("created")), (200, count), result)


class LiveActivityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "runs" / "demo"
        self.evidence = self.state / "evidence"

    def test_native_and_normalized_rows_never_forward_free_text(self):
        self.evidence.mkdir(parents=True)
        path = self.evidence / "events_M1_a1.jsonl"
        rows = [
            {"type": "item.started", "item": {"type": "command_execution",
                                             "command": "QA_ENV=hidden-value swift test"}},
            {"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE",
             "tool_info": {"name": "view_file", "parameters": {"Path": "/private/hidden-value"}}}},
            {"runtime": "codex", "kind": "file_change", "summary": "add /hidden-value"},
            {"runtime": "agy", "kind": "agent_response", "ts": "hidden-value", "summary": "hidden-value"},
            {"runtime": "custom", "kind": "nestra_progress", "summary": "hidden-value"},
            {"kind": "log", "summary": "hidden-value"},
            {"kind": [], "phase": {}},
        ]
        path.write_text("invalid\n" + "".join(json.dumps(r) + "\n" for r in rows) + '{"type":')
        items = ui.read_live_worker_activity(self.state)
        self.assertEqual([(i["actor"], i["phase"]) for i in items], [
            ("Astra", "testing"), ("Neon", "reviewing"), ("Astra", "editing"),
            ("Neon", "thinking"), ("Nestra", "running"),
        ])
        self.assertNotIn("hidden-value", json.dumps(items))
        self.assertNotIn("QA_ENV", json.dumps(items))
        self.assertEqual(len({i["id"] for i in items}), len(items))
        self.assertEqual(ui.read_live_worker_activity(self.state, 2), items[-2:])
        self.assertFalse(ui.read_live_worker_activity(self.state, 0))

    def test_bounded_latest_tail_and_pinned_paths(self):
        self.evidence.mkdir(parents=True)
        older = self.evidence / "events_Z_a1.jsonl"
        older.write_text('{"kind":"reasoning"}\n')
        os.utime(older, (1, 1))
        newest = self.evidence / "events_A_a2.jsonl"
        with newest.open("wb") as stream:
            stream.seek(4 * 1024 * 1024)
            stream.write(b'\n' + b'{"kind":"file_change"}\n{"kind":"web_search"}\n' * 24)
        os.mkfifo(self.evidence / "events_pipe.jsonl")
        with mock.patch.object(os, "pread", wraps=os.pread) as read:
            items = ui.read_live_worker_activity(self.state, 1000000)
            self.assertLessEqual(sum(call.args[1] for call in read.call_args_list), 128 * 1024)
        self.assertEqual(len(items), 12)
        self.assertEqual(items[-1]["phase"], "reviewing")
        with newest.open("a") as stream:
            stream.write('{"kind":"agent_message"}\n')
        self.assertEqual(ui.read_live_worker_activity(self.state)[:-1], items[1:])
        real = self.root / "real"
        newest.rename(real)
        newest.symlink_to(real)
        older.unlink()
        self.assertFalse(ui.read_live_worker_activity(self.state))
        self.evidence.rename(self.root / "elsewhere")
        self.evidence.symlink_to(self.root / "elsewhere")
        real.rename(self.root / "elsewhere" / "events_other.jsonl")
        self.assertFalse(ui.read_live_worker_activity(self.state))

    def test_open_stream_advances_and_clears_without_journal_writes(self):
        repo = self.root / "repo"
        _init_git_repo(repo)
        nr.approve_plan(repo_path=repo, plan_path=_write_plan(repo, _base_plan()),
                        run_id="demo", state_dir=self.state)
        self.evidence.mkdir(exist_ok=True)
        path = self.evidence / "events_M1_a1.jsonl"
        path.write_text('{"kind":"file_change","runtime":"codex","summary":"hidden-value"}\n')
        running = threading.Event()
        running.set()
        with mock.patch.object(ui, "_is_run_lock_held", side_effect=lambda _: running.is_set()):
            server, url = ui.start_ui_server(runs_root=self.state.parent, auth_dir=self.root / "auth",
                                             sse_poll_interval=0.05)
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, args=(.05,), daemon=True).start()
            self.addCleanup(server.shutdown)
            key = ui._run_key_for(self.state.parent, self.state)
            with urllib.request.urlopen(url.rstrip("/") + f"/api/v1/runs/{key}/events", timeout=5) as stream:
                def pulse():
                    for _ in range(60):
                        line = stream.readline()
                        self.assertTrue(line)
                        self.assertNotIn(b"hidden-value", line)
                        if line == b"event: live_activity\n":
                            return json.loads(stream.readline()[6:])
                    self.fail("No live activity update")

                self.assertEqual(pulse()["live_activity"][-1]["phase"], "editing")
                with path.open("a") as log:
                    log.write('{"runtime":"agy","kind":"tool","summary":"tool: pytest QA_ENV=hidden-value"}\n')
                next_step = pulse()["live_activity"][-1]
                self.assertEqual((next_step["actor"], next_step["phase"]), ("Neon", "testing"))
                running.clear()
                stopped = pulse()
                self.assertFalse(stopped["is_running"])
                self.assertEqual(stopped["live_activity"], [])
