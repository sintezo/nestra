"""Real HTTP and Git. Only provider answers are doubled."""
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
import uuid
from contextlib import contextmanager
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import test_nestra_v090 as http
import nestra_architect as arch
import nestra_workspace as workspace


class WorkspaceTests(unittest.TestCase):
    _pair = http.TestNestraV090._pair

    def setUp(self):
        http.TestNestraV090.setUp(self)
        local = patch.dict(os.environ, HOME=str(self.root), NESTRA_AUTH_DIR=str(self.auth_dir))
        local.start()
        self.addCleanup(local.stop)
        os.environ.pop("NESTRA_CHAT_LLM_DISABLED", None)
        for key in arch.MODEL_OVERRIDES:
            os.environ.pop(key, None)
        self.owner = self._pair(["read", "chat", "code_read", "decide"], "Phone")
        self.srv.project_registry.register(project_id="bridge", repo_path=self.repo)
        self.thread = self.new_thread()
        self.blueprint = json.loads((http.ROOT / "examples/architect.json").read_text())
        self.calls = []
        provider = patch.object(arch, "_invoke", self.reply)
        provider.start()
        self.addCleanup(provider.stop)
        self.plan = dict(action="plan", request_id=str(uuid.uuid4()), goal="Zbuduj aplikację",
                         scope=["names.py", "cli.py"], wall_s=1200, session_s=120, sessions=5, retries=2)

    def new_thread(self):
        project = self.srv.project_registry.get("bridge")
        return self.srv.chat_store.create_thread(project_id="bridge", project_uid=project["project_uid"])["thread_id"]

    def reply(self, actor, mode, prompt):
        self.calls.append(actor)
        if "Independently assess" in prompt:
            return json.dumps({"library":["browser"],"cli":["browser"]}), 5
        if mode == "CHALLENGE":
            return "CHALLENGE_VERDICT: APPROVE", 10
        if "SIGN_OFF:" in prompt:
            return "SIGN_OFF: APPROVE", 10
        if "Synthesize" in prompt:
            return json.dumps(self.blueprint), 10
        return actor + " position", 10

    def api(self, body=None, expected=None, headers=None):
        path = "/api/v1/chat/threads/" + self.thread + "/workspace"
        status, _, raw = http._raw_http(self.port, "GET" if body is None else "POST", path,
            headers=headers or self.owner, body=b"" if body is None else json.dumps(body).encode())
        self.assertEqual(status, expected or (200 if body is None else 202), raw[:300])
        return json.loads(raw)

    def stage(self, stage):
        for _ in range(120):
            result = self.api()["jobs"][0]
            if result["stage"] not in ("planning", "reviewing", "approving", "assessing"):
                break
            time.sleep(.025)
        self.assertEqual(result["stage"], stage, result.get("error"))
        return result

    def action(self, card, action):
        return dict(request_id=str(uuid.uuid4()), job_id=card["id"], action=action,
                    expected_sha256=card["sha256"])

    def use_registered_profiles(self):
        # Experiments run from a clean checkout of the negotiated base. Python
        # 3.12+ correctly rejects unittest discovery when no tests are present.
        probe = Path(__file__).parent / "fixtures" / "architect_order.py"
        (self.repo / "test_order.py").write_bytes(probe.read_bytes())
        arch.nr._git(self.repo, ["add", "test_order.py"])
        arch.nr._git(self.repo, ["commit", "-m", "Check the runtime assumption before planning"])

        def replace(data):
            if isinstance(data, dict):
                for key, value in data.items():
                    if key in ("argv", "check", "system_check"):
                        data[key] = ["python3", "-m", "unittest", "discover"]
                    else:
                        replace(value)
            if isinstance(data, list):
                for item in data:
                    replace(item)
        replace(self.blueprint)

    def test_published_review_allows_immediate_approval_before_worker_exit(self):
        self.use_registered_profiles()
        self.api(self.plan)
        draft = self.stage("draft")
        unlocked, finish = threading.Event(), threading.Event()
        lock = workspace._lock

        @contextmanager
        def pause_after_publication(path):
            with lock(path):
                yield
            if threading.current_thread().name == "nestra-workspace-" + draft["id"]:
                unlocked.set()
                finish.wait(10)

        try:
            with patch.object(workspace, "_lock", pause_after_publication):
                self.api(self.action(draft, "review"))
                self.assertTrue(unlocked.wait(10))
            reviewed = self.stage("reviewed")
            self.api(self.action(reviewed, "approve"))
        finally:
            finish.set()
        self.stage("approved")
        self.assertEqual(len(self.calls), 9)

    def test_mobile_approvals_and_link(self):
        self.use_registered_profiles()
        self.api(self.plan)
        self.api(self.plan)
        draft = self.stage("draft")
        self.assertFalse(draft["mac_only"])
        self.assertEqual(len(self.calls), 5)
        self.api(dict(self.plan, goal="other"), 409)
        self.api(dict(self.action(draft, "review"), expected_sha256="bad"), 409)
        self.api(self.action(draft, "approve"), 409)
        review = self.action(draft, "review")
        self.api(review)
        reviewed = self.stage("reviewed")
        self.api(review)
        self.assertEqual(len(self.calls), 9)
        self.assertNotEqual(reviewed["sha256"], draft["sha256"])
        approve = self.action(reviewed, "approve")
        self.api(approve)
        approved = self.stage("approved")
        # A host crash after approval.json was persisted must not approve or launch twice.
        path = self.auth_dir / "workspaces" / self.thread / ("job_" + approved["id"] + ".json")
        path.write_text(json.dumps(dict(json.loads(path.read_text()), stage="approving", run_key="")))
        self.assertEqual(self.stage("approved")["run_key"], approved["run_key"])
        self.assertEqual(json.loads(path.read_text())["stage"], "approved")
        self.api(approve)
        self.assertEqual([x["run_key"] for x in self.api()["runs"] if x["linked"]], [approved["run_key"]])
        self.assertEqual(len(self.srv.chat_store.get_thread_messages(self.thread)), 3)
        self.thread = self.new_thread()
        self.assertFalse(self.api()["runs"][0]["linked"])
        link = dict(action="link", request_id=str(uuid.uuid4()), run_key=approved["run_key"])
        self.api(link)
        self.api(link)
        self.assertTrue(self.api()["runs"][0]["linked"])
        self.assertEqual(len(self.srv.chat_store.get_thread_messages(self.thread)), 1)

    def test_decline_and_restrictions(self):
        self.api(self.plan, 403, self._pair(["read", "chat", "decide"], "Limited"))
        self.api(dict(self.plan, argv=["echo", "no"]), 400)
        self.api(dict(self.plan, scope=["../escaped"]), 400)
        self.assertEqual(self.calls, [])
        self.api(self.plan)
        draft = self.stage("draft")
        self.assertTrue(draft["mac_only"])
        self.api(self.action(draft, "review"), 403)
        self.api(self.action(draft, "decline"))
        self.stage("declined")
        self.api(self.action(draft, "review"), 409)
        self.assertEqual(len(self.calls), 5)

    def test_stale_base(self):
        self.api(self.plan)
        draft = self.stage("draft")
        arch.nr._git(self.repo, ["commit", "--allow-empty", "-m", "change"])
        self.api(self.action(draft, "review"), 409)
        self.assertEqual(len(self.calls), 5)

    def commit(self, path, text="concurrent work"):
        (self.repo / path).write_text(text)
        arch.nr._git(self.repo, ["add", "--", path])
        arch.nr._git(self.repo, ["commit", "-m", "Concurrent work"])
        return arch.nr._git_head(self.repo)

    def test_commit_before_prepare_and_during_negotiation(self):
        self.use_registered_profiles()
        original = arch.nr._git_head(self.repo)
        prepare = arch.prepare
        prompts = []

        def move_then_prepare(*args, **kwargs):
            self.commit("README.md")
            return prepare(*args, **kwargs)

        def reply(actor, mode, prompt):
            prompts.append(prompt)
            if actor == "neon" and "Independently propose" in prompt:
                self.commit("cli.py", "# Private contents stay local")
            return self.reply(actor, mode, prompt)

        with patch.object(arch, "prepare", move_then_prepare), patch.object(arch, "_invoke", reply):
            self.api(self.plan)
            draft = self.stage("draft")
        self.assertEqual(len(prompts), 5)
        self.assertTrue(all(original in prompt for prompt in prompts))
        info = json.loads(draft["details"])
        self.assertEqual(info["change"]["previous"], original)
        self.assertEqual(info["change"]["paths"], 2)
        self.assertEqual(info["change"]["tasks"], ["cli"])
        self.assertEqual(info["base_sha"], arch.nr._git_head(self.repo))
        self.assertIn("Zaktualizowano zadania cli", draft["summary"])
        self.assertNotIn("Private contents", draft["details"])
        before = self.blueprint["milestones"]
        after = info["blueprint"]["milestones"]
        self.assertEqual(before[0], after[0])
        task = after[1]["tasks"][0]
        self.assertIn("Preserve concurrent edits", task["work"])
        self.assertIn("Preserve concurrent edits", task["fallback"])
        self.assertEqual(task["check"], before[1]["tasks"][0]["check"])
        self.assertEqual(info["scope"], self.plan["scope"])
        self.api(self.action(draft, "review"))
        reviewed = self.stage("reviewed")
        self.assertEqual(json.loads(reviewed["details"])["proofs"][0]["base_sha"], info["base_sha"])
        self.assertEqual(len(self.calls), 9)

    def test_unrelated_commit_during_plan_and_late_approval(self):
        self.use_registered_profiles()
        def reply(actor, mode, prompt):
            if "Synthesize" in prompt:
                self.commit("cli.py.notes")
            return self.reply(actor, mode, prompt)

        with patch.object(arch, "_invoke", reply):
            self.api(self.plan)
            card = self.stage("draft")
        self.assertEqual(len(self.calls), 5)
        self.assertIn("Zadania pozostają bez zmian", card["summary"])
        info = json.loads(card["details"])
        self.assertEqual(info["base_sha"], arch.nr._git_head(self.repo))
        self.assertEqual(info["blueprint"], self.blueprint)
        self.api(self.action(card, "review"))
        reviewed = self.stage("reviewed")
        latest = self.commit("names.py", "# New API")
        approve = self.action(reviewed, "approve")
        self.api(approve)
        draft = self.stage("draft")
        self.api(approve)
        self.assertEqual(len(self.calls), 9)
        self.assertFalse(self.api()["runs"])
        self.assertNotEqual(reviewed["sha256"], draft["sha256"])
        info = json.loads(draft["details"])
        self.assertEqual(info["change"]["tasks"], ["library", "cli"])
        messages = self.srv.chat_store.get_thread_messages(self.thread)
        self.assertEqual(sum("Zaktualizowano zadania library, cli" in m["content"] for m in messages), 1)
        self.assertIn("Zaktualizowano zadania", messages[-1]["content"])
        self.assertEqual(draft["message_id"], messages[-1]["message_id"])
        self.assertNotEqual(card["message_id"], draft["message_id"])
        self.assertEqual(info["base_sha"], latest)
        self.assertNotIn("proofs", info)
        self.assertNotIn("reviews", info)
        self.api(self.action(reviewed, "approve"), 409)
        self.api(self.action(card, "review"), 409)
        self.api(self.action(draft, "review"))
        fresh = self.stage("reviewed")
        self.assertEqual(len(self.calls), 13)
        self.api(self.action(reviewed, "approve"), 409)
        self.api(self.action(fresh, "approve"))
        self.stage("approved")
        approval = json.loads(next(self.runs_root.rglob("approval.json")).read_text())
        self.assertEqual(approval["base_sha"], latest)
        self.assertEqual(approval["plan_sha256"], fresh["sha256"])

    def test_movement_during_safety_cannot_run_stale_experiment(self):
        self.plan["goal"] = "Build the app"
        self.use_registered_profiles()
        self.api(self.plan)
        old = self.stage("draft")
        def reply(actor, mode, prompt):
            if "Check experiment commands" in prompt:
                self.commit("README.md")
            return self.reply(actor, mode, prompt)
        with patch.object(arch, "_invoke", reply), patch.object(arch, "_experiment") as probe:
            self.api(self.action(old, "review"))
            updated = self.stage("draft")
            probe.assert_not_called()
        self.assertEqual(len(self.calls), 6)
        self.assertNotEqual(updated["sha256"], old["sha256"])
        self.assertEqual(json.loads(updated["details"])["blueprint"], self.blueprint)
        self.assertIn("fresh review", updated["summary"])

    def test_one_refresh_per_request_and_branch_switch_preserve_work(self):
        self.use_registered_profiles()
        self.api(self.plan)
        old = self.stage("draft")
        self.commit("README.md")
        reconcile = arch.reconcile_draft
        def move_again(*args):
            result = reconcile(*args)
            self.commit("cli.py")
            return result
        with patch.object(arch, "reconcile_draft", side_effect=move_again) as refresh:
            self.api(self.action(old, "review"))
            stopped = self.stage("draft")
            self.assertEqual(refresh.call_count, 1)
        self.assertEqual(stopped["error"], "base_moved_again")
        self.assertEqual(stopped["sha256"], old["sha256"])
        arch.nr._git(self.repo, ["switch", "-c", "another-target"])
        self.api(self.action(stopped, "review"))
        switched = self.stage("draft")
        self.assertEqual(switched["error"], "target_changed")
        self.assertEqual(switched["sha256"], old["sha256"])
        arch.nr._git(self.repo, ["switch", "main"])
        self.api(self.action(switched, "review"))
        self.assertEqual(json.loads(self.stage("draft")["details"])["change"]["tasks"], ["cli"])
        self.assertEqual(len(self.calls), 5)

    def test_ambiguous_move_out_of_scope_preserves_draft(self):
        self.use_registered_profiles()
        self.commit("names.py")
        self.api(self.plan)
        old = self.stage("draft")
        arch.nr._git(self.repo, ["mv", "names.py", "outside.py"])
        arch.nr._git(self.repo, ["commit", "-m", "Move out of scope"])
        self.api(self.action(old, "review"))
        stopped = self.stage("draft")
        self.assertEqual(stopped["sha256"], old["sha256"])
        self.assertEqual(stopped["error"], "change_conflict")
        self.assertIn("Nie da się jednoznacznie przypisać", stopped["summary"])
        self.assertEqual(len(self.calls), 5)

    def test_rebind_requires_existing_local_receipt(self):
        self.use_registered_profiles()
        self.api(self.plan)
        old = self.stage("draft")
        arch.receipt(self.repo, old["sha256"]).unlink()
        self.commit("README.md")
        self.api(self.action(old, "review"))
        stopped = self.stage("draft")
        self.assertEqual(stopped["sha256"], old["sha256"])
        self.assertEqual(stopped["error"], "validation_failed")
        self.assertEqual(len(self.calls), 5)

    def test_approval_writer_detects_commit_after_last_guard(self):
        self.use_registered_profiles()
        self.api(self.plan)
        self.api(self.action(self.stage("draft"), "review"))
        old = self.stage("reviewed")
        approve = arch.nr.approve_plan

        def race(*args, **kwargs):
            self.commit("README.md")
            return approve(*args, **kwargs)

        with patch.object(arch.nr, "approve_plan", race):
            self.api(self.action(old, "approve"))
            fresh = self.stage("draft")
        self.assertFalse(self.api()["runs"])
        self.assertNotEqual(fresh["sha256"], old["sha256"])
        self.assertEqual(json.loads(fresh["details"])["base_sha"], arch.nr._git_head(self.repo))
        snapshot = next((self.auth_dir / "workspaces" / self.thread).glob("*.snapshot"))
        self.assertEqual(arch.digest(json.loads(snapshot.read_text())), old["sha256"])
        self.assertEqual(len(self.calls), 9)

    def test_explicit_roles_and_retry(self):
        import nestra_chat as chat
        store = self.srv.chat_store
        modes = []
        def answer(mode, prompt, wall):
            modes.append(mode)
            return json.dumps({"reply": "Checked.", "host_action": "draft_plan"})
        store.llm_adapter = chat.HostLLMAdapter(runner=answer)
        for intent in ["solo", "challenge"]:
            options = dict(intent=intent, client_turn_id=str(uuid.uuid4()))
            turn = store.submit_turn(self.thread, "Explain the design", **options)["turn"]
            for _ in range(100):
                turn = store.get_turn(self.thread, turn["turn_id"])
                if turn["status"] != "running":
                    break
                time.sleep(.02)
            self.assertTrue(store.submit_turn(self.thread, "Explain the design", **options)["reused"])
            self.assertFalse(turn.get("draft_id"))
        self.assertEqual(modes, ["chat:astra", "chat:neon"])

    def test_disabled_and_interrupted(self):
        with patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED="1"):
            self.api(self.plan, 409)
        self.assertEqual(self.calls, [])
        self.api(self.plan)
        draft = self.stage("draft")
        path = self.auth_dir / "workspaces" / self.thread / ("job_" + draft["id"] + ".json")
        path.write_text(json.dumps(dict(json.loads(path.read_text()), stage="planning")))
        self.api(self.plan)
        self.stage("interrupted")
        self.assertEqual(len(self.calls), 5)

    def test_review_retry_and_interrupted_assessment_keep_draft(self):
        self.use_registered_profiles()
        self.api(self.plan)
        draft = self.stage("draft")
        path = self.auth_dir / "workspaces" / self.thread / ("job_" + draft["id"] + ".json")
        path.write_text(json.dumps(dict(json.loads(path.read_text()), stage="assessing", return_stage="draft")))
        self.assertEqual(self.stage("draft")["error"], "interrupted")
        self.assertEqual(json.loads(path.read_text())["stage"], "draft")
        with patch.object(arch, "review", side_effect=RuntimeError("provider unavailable")):
            failed = self.action(draft, "review")
            self.api(failed)
            self.assertEqual(self.stage("draft")["error"], "operation_failed")
            self.api(failed)
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(self.stage("draft")["sha256"], draft["sha256"])
        self.api(self.action(draft, "review"))
        self.assertEqual(self.stage("reviewed")["error"], "")
        self.assertEqual(len(self.calls), 9)

    def test_owner_conversation_to_result(self):
        from test_nestra_architect import Project
        origin = f"http://127.0.0.1:{self.port}"
        headers = [("Host", f"127.0.0.1:{self.port}"), ("Origin", origin)]
        code, _, data = http._raw_http(self.port, "GET", "/api/csrf", headers=headers)
        self.assertEqual(code, 200)
        headers.extend([("X-Nestra-CSRF", json.loads(data)["csrf_token"]), ("Content-Type", "application/json")])
        self.api(self.plan)
        self.api(self.action(self.stage("draft"), "review"), headers=headers)
        reviewed = self.stage("reviewed")
        self.api(self.action(reviewed, "approve"), 403)
        self.api(self.action(reviewed, "approve"), headers=headers)
        approved = self.stage("approved")
        self.state = next(self.runs_root.rglob("approval.json")).parent
        code, result = Project.execute(self)
        self.assertEqual(code, 0, str(result)[:500])
        linked = next(row for row in self.api()["runs"] if row["run_key"] == approved["run_key"])
        self.assertTrue(linked["linked"])
        self.assertEqual(linked["status"], "COMPLETED")
        self.assertTrue(Project.execute(self, resume=True)[1]["noop"])

    def test_explicit_predictions_preserve_approval_and_budget(self):
        self.api(self.plan)
        draft = self.stage("draft")
        self.assertFalse(draft["assessed"])
        request = self.action(draft, "assess")
        self.api(request)
        updated = self.stage("draft")
        self.assertTrue(updated["assessed"], updated["error"])
        self.assertEqual(updated["sha256"], draft["sha256"])
        report = json.loads(updated["details"])["readiness"]
        self.assertEqual(len(report["tasks"]), 2)
        self.assertEqual(len([b for b in report["blockers"] if b["key"] == "browser"]), 1)
        self.api(request)
        self.assertEqual(len(self.calls), 7)

    def test_tool_suggestion_and_owner_decision(self):
        import nestra_interventions as events
        store = events.InterventionStore(self.auth_dir)
        uid = self.api()["project_uid"]
        for project in (uid, "private-other-project"):
            store.record("env_setup", "internal request", "missing environment", project_uid=project,
                         task_summary="private task", project_id="garden")
        advice = self.api()["library"]
        self.assertEqual(advice["status"], "available")
        self.assertNotIn("private", json.dumps(advice))
        directory = self.root / "private-library.git"
        spec = dict(repo=str(directory), host="one", library="lab", peers=["two"], existing=False,
                    folder="", remote="", visibility="private")
        choice = dict(action="library", settings=spec, node_id=self.srv.node_id, project_uid=uid)
        self.api(choice, 403)
        origin = f"http://127.0.0.1:{self.port}"
        headers = [("Host", f"127.0.0.1:{self.port}"), ("Origin", origin)]
        _, _, data = http._raw_http(self.port, "GET", "/api/csrf", headers=headers)
        headers.extend([("X-Nestra-CSRF", json.loads(data)["csrf_token"]), ("Content-Type", "application/json")])
        self.api(dict(choice, settings={"decision":"defer"}), 200, headers)
        self.assertEqual(self.api()["library"]["status"], "suppressed")
        preview = self.api(choice, 200, headers)
        self.assertFalse(directory.exists())
        self.api(dict(choice, settings=dict(spec, visibility="public"), approval=preview["approval"]), 400, headers)
        self.assertFalse(directory.exists())
        state = self.api(dict(choice, approval=preview["approval"]), 200, headers)
        self.assertTrue(state["configured"])
        self.assertNotIn(str(directory), json.dumps(self.api()))

    def test_import_only_text_once(self):
        import contextlib
        import io
        source = self.root / "t3.json"
        source.write_text(json.dumps(dict(title="Bridge", messages=[
            dict(role="user", content="Discuss the next design"),
            dict(role="tool", content="never import"),
            dict(role="assistant", text="Shared history", host_action="approve", linked_runs=["bad"])
        ])))
        args = ["import-chat", "--file", str(source), "--project", "bridge", "--auth-dir", str(self.auth_dir)]
        for expected in [False, True]:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(http.ui.main(args), 0)
            result = json.loads(out.getvalue())
            self.assertEqual(result["reused"], expected)
        store = self.srv.chat_store
        thread = store.get_thread(result["thread_id"])
        self.assertEqual(thread["message_count"], 2)
        self.assertEqual(thread["linked_runs"], [])
        self.assertFalse(any(t["thread_id"]==result["thread_id"] for t in store.list_threads(allow_code_read=False)))
        self.assertNotIn("host_action", store.get_thread_messages(result["thread_id"])[1])
        self.assertFalse(self.calls)
