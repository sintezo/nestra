"""Negotiation retry and resume through the real mobile HTTP/turn store."""
import json
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
from test_nestra_v021_agentic_mobile import _http_json, _init_repo, _wait_turn, nc, ui


class TestNegotiationRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.repo = root / "repo"
        _init_repo(self.repo)
        self.failing_mode = "negotiate_r1:astra"
        self.fail_count = 2
        self.counts = Counter()
        self.limits = {}
        self.prompts = {}
        self.auth = root / "auth"
        self.server, _ = ui.start_ui_server(runs_root=root / "runs", auth_dir=self.auth, host="127.0.0.1", port=0)
        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=self.runner)
        self.server.project_registry.register(project_id="nestra", repo_path=self.repo, label="Nestra")
        devices = self.server.device_store
        challenge = devices.create_pairing_challenge(scopes=["read", "chat", "code_read"], label="iPhone")
        self.token = devices.redeem_pairing_challenge(code=challenge["code"], device_label="iPhone")[1]["token"]
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.tid = _http_json(self.origin, "POST", "/api/v1/chat/threads", token=self.token,
                              payload={"project_id": "nestra"})[1]["thread"]["thread_id"]
        self.url = f"/api/v1/chat/threads/{self.tid}/turns"
        self.file = self.auth / "chat_turns" / self.tid / "negotiation.json"

    def runner(self, mode, prompt, limit):
        self.counts[mode] += 1
        self.prompts[mode] = prompt
        self.limits[mode] = limit
        if mode == self.failing_mode and self.counts[mode] <= self.fail_count:
            raise TimeoutError("PRIVATE_DIAGNOSTIC")
        if mode == "chat":
            return json.dumps({"reply": "Current conversation"})
        if mode == "plan":
            return json.dumps({
                "goal": "Check the selected journey",
                "criteria": [{"id": "C1", "text": "Test", "check": ["python3", "-m", "unittest"]}],
                "milestones": [{"id": "M1", "title": "Test", "task": "Check", "covers": ["C1"], "risk": []}],
            })
        if mode.startswith("negotiate_r2"):
            digest = re.search("plan_sha256=([0-9a-f]{64})", prompt).group(1)
            return json.dumps({"verdict": "APPROVE", "plan_sha256": digest})
        return f"PRIVATE_PROPOSAL {mode}"

    def post(self, message="$nestra rozkmiń pomysł", **kw):
        status, response = _http_json(self.origin, "POST", self.url, token=self.token, payload={"message": message, **kw})
        self.assertEqual(status, 202, response)
        result = _wait_turn(self.origin, self.token, self.tid, response["turn"]["turn_id"])
        self.assertEqual(result["turn"]["status"], "completed", result)
        self.assertNotIn("PRIVATE_", json.dumps(result))
        return result["events"][-1]["assistant_message"]

    def resume_payload(self, msg):
        resume, solo = msg["suggested_actions"]
        self.assertEqual([resume["kind"], solo["kind"]], ["resume_negotiate", "draft_plan"])
        return dict(message=resume["label"], intent=resume["kind"], action_id=resume["id"], client_turn_id="resume-1")

    def test_short_questions_follow_current_topic_but_explicit_status_remains_local(self):
        self.post()
        self.assertIn("Astra · R1", self.post("Dlaczego?")["content"])
        self.assertEqual(self.counts["chat"], 0)
        self.post("How does the project picker work?")
        for question in ("Why?", "Dlaczego?", "Czemu?", "What happened?", "Co się stało?"):
            with self.subTest(question=question):
                reply = self.post(question)
                self.assertEqual(reply["content"], "Current conversation")
                self.assertNotIn("suggested_actions", reply)
        before = self.counts.copy()
        self.assertIn("Astra · R1", self.post("Czemu Astra unavailable?")["content"])
        self.assertEqual(self.counts, before)

    def general_thread(self):
        self.tid = _http_json(self.origin, "POST", "/api/v1/chat/threads", token=self.token,
                              payload={})[1]["thread"]["thread_id"]
        self.url = f"/api/v1/chat/threads/{self.tid}/turns"
        self.file = self.auth / "chat_turns" / self.tid / "negotiation.json"

    def test_general_status_and_button_resume_keep_original_project(self):
        self.general_thread()
        self.resume_payload(self.post())
        other = self.repo.parent / "other"
        _init_repo(other)
        self.server.project_registry.register(project_id="studio", repo_path=other, label="Studio")
        before = self.counts.copy()
        answer = self.post("Co się stało?")
        self.assertEqual(before, self.counts)
        done = self.post(**self.resume_payload(answer))
        self.assertTrue(done["negotiate_summary"]["resumed"])
        self.assertEqual(done["plan_card"]["project_id"], "nestra")
        self.assertFalse(done["plan_card"]["approved"])
        self.assertEqual(self.counts["negotiate_r0:astra"], 1)

    def test_general_typed_resume_in_multi_project_chat(self):
        self.general_thread()
        other = self.repo.parent / "other"
        _init_repo(other)
        self.server.project_registry.register(project_id="studio", repo_path=other, label="Studio")
        self.resume_payload(self.post("$nestra dla projektu studio: dodaj alerty"))
        before = self.counts.copy()
        wrong = self.post("Resume negotiation", project_id="nestra")
        self.assertEqual(wrong["draft_failed"]["error"], "stale_context")
        self.assertEqual(before, self.counts)
        done = self.post("Wznów negocjacje")
        self.assertEqual(done["plan_card"]["project_id"], "studio")
        self.assertTrue(done["negotiate_summary"]["resumed"])

    def test_general_recovery_rejects_replaced_project(self):
        self.general_thread()
        self.resume_payload(self.post())
        other = self.repo.parent / "other"
        _init_repo(other)
        self.server.project_registry.register(project_id="nestra", repo_path=other, label="New")
        before = self.counts.copy()
        status = self.post("What happened?")
        self.assertNotIn("resume_negotiate", [a["kind"] for a in status["suggested_actions"]])
        self.assertEqual(self.post("Resume negotiation")["draft_failed"]["error"], "stale_context")
        self.assertEqual(before, self.counts)

    def test_mobile_timeout_question_restart_resume(self):
        interrupted = self.post()
        summary = interrupted["negotiate_summary"]
        self.assertEqual(summary["calls_used"], 5)
        self.assertEqual(summary["astra_verdict"], "timeout")
        self.assertTrue(summary["resumable"])
        self.assertEqual([d["reason"] for d in summary["diagnostics"]], ["timeout", "timeout"])
        self.assertGreater(self.limits[self.failing_mode], 60)
        self.assertEqual(self.server.chat_store.llm_adapter.timeout_s, nc.nr.idle_window())
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(json.loads(self.file.read_text())["results"]), {"r0:neon", "r0:astra", "r1:neon"})
        self.assertNotIn("plan_card", interrupted)
        self.assertFalse(list((self.auth / "drafts").glob("*.json")))
        before = self.counts.copy()
        answer = self.post("Czemu astra unavailable?")
        self.assertIn("Astra · R1", answer["content"])
        self.assertIn("limit czasu", answer["content"])
        self.assertEqual(before, self.counts)
        self.server.chat_store = nc.ChatAndDraftStore(self.auth, llm_adapter=nc.HostLLMAdapter(runner=self.runner))
        payload = self.resume_payload(answer)
        completed = self.post(**payload)
        self.assertEqual(completed["negotiate_summary"]["consensus"], "approved")
        self.assertTrue(completed["negotiate_summary"]["resumed"])
        self.assertEqual(completed["negotiate_summary"]["calls_used"], 4)
        self.assertFalse(completed["plan_card"]["approved"])
        self.assertFalse(self.file.exists())
        self.assertEqual(self.counts["negotiate_r1:neon"], 1)
        self.assertEqual(self.counts["negotiate_r0:astra"], 1)
        self.assertEqual(self.counts[self.failing_mode], 3)
        self.assertNotIn("unavailable?", self.prompts["plan"])
        self.assertIn("pomysł", self.prompts["plan"])
        self.assertEqual(self.post(**payload), completed)
        payload["client_turn_id"] = "resume-2"
        self.assertEqual(_http_json(self.origin, "POST", self.url, token=self.token, payload=payload)[0], 409)
        self.assertEqual(len(list((self.auth / "drafts").glob("*.json"))), 1)
        history = self.post("Czemu astra unavailable?")
        self.assertIn("Astra · R1", history["content"])
        self.assertIn("oba modele zatwierdziły", history["content"])
        self.assertNotIn("suggested_actions", history)

    def test_resume_r2_reuses_exact_draft_and_successful_vote(self):
        self.failing_mode = "negotiate_r2:neon"
        paused = self.post()
        draft = json.loads(self.file.read_text())["results"]["plan:planner"]
        self.assertFalse(list((self.auth / "drafts").glob("*.json")))
        completed = self.post(**self.resume_payload(paused))
        self.assertEqual(completed["plan_card"]["plan_sha256"], draft["plan_sha256"])
        self.assertEqual(completed["plan_card"]["draft_id"], draft["draft_id"])
        self.assertEqual(completed["negotiate_summary"]["calls_used"], 1)
        self.assertEqual(self.counts["negotiate_r2:astra"], 1)
        self.assertEqual(self.counts["plan"], 1)

    def test_planner_failure_preserves_r1(self):
        self.failing_mode = "plan"
        paused = self.post()
        self.assertEqual(paused["negotiate_summary"]["diagnostics"][0]["reason"], "timeout")
        completed = self.post(**self.resume_payload(paused))
        self.assertEqual(completed["negotiate_summary"]["calls_used"], 3)
        self.assertEqual(completed["negotiate_summary"]["consensus"], "approved")

    def test_transient_timeout_recovers_automatically(self):
        self.fail_count = 1
        result = self.post()
        summary = result["negotiate_summary"]
        self.assertEqual(summary["calls_used"], 8)
        self.assertEqual(summary["consensus"], "approved")
        self.assertEqual(summary["diagnostics"][0]["partner"], "astra")
        self.assertFalse(summary["resumable"])
        self.assertEqual(self.counts["negotiate_r1:neon"], 1)

    def test_stale_head_and_permission_downgrade(self):
        payload = self.resume_payload(self.post())
        before = self.counts.copy()
        with self.assertRaises(PermissionError):
            self.server.chat_store.submit_turn(self.tid, **payload, allow_code_read=False, repo_path=self.repo)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                        "commit", "-q", "--allow-empty", "-m", "New base"], cwd=self.repo, check=True)
        done = self.post(**payload)
        self.assertEqual(done["negotiate_summary"]["consensus"], "approved")
        self.assertEqual(before["negotiate_r0:astra"], self.counts["negotiate_r0:astra"])

    def test_damaged_checkpoint_never_replays_votes(self):
        self.failing_mode = "negotiate_r2:astra"
        payload = self.resume_payload(self.post())
        data = json.loads(self.file.read_text())
        data["results"]["plan:planner"]["plan"]["goal"] = "unexpected"
        self.file.write_text(json.dumps(data))
        self.assertEqual(self.post(**payload)["draft_failed"]["error"], "stale_context")
        self.assertFalse(list((self.auth / "drafts").glob("*.json")))

    def test_expired_checkpoint_is_not_replayed(self):
        payload = self.resume_payload(self.post())
        before = self.counts.copy()
        data = json.loads(self.file.read_text())
        data.pop("checksum")
        data["expires"] = 1
        data["checksum"] = nc.nr._canonical_hash(data)
        self.file.write_text(json.dumps(data))
        response = self.post(**payload)
        self.assertEqual(response["draft_failed"]["error"], "stale_context")
        self.assertEqual(self.counts, before)
        self.assertFalse(self.file.exists())

    def test_both_failures_and_quota_are_bounded(self):
        from nestra_agent_tools import coordinate_mobile_negotiation

        for reason, expected in (("quota", 2), ("timeout", 4), ("empty_response", 4), ("process_error", 2)):
            with self.subTest(reason=reason):
                result = coordinate_mobile_negotiation(
                    topic="x", conversation_json="[]", repo_evidence="",
                    invoke_partner=lambda *args: (None, reason),
                    build_canonical_plan=lambda *args: self.fail("Unexpected plan"),
                )
                self.assertEqual(result["calls_used"], expected)
                self.assertEqual(result["consensus"], "unavailable")
                self.assertEqual({d["reason"] for d in result["diagnostics"]}, {reason})
                self.assertEqual(len(result["diagnostics"]), expected)

    def test_concurrent_double_tap_and_cancel_during_resume(self):
        payload = self.resume_payload(self.post())
        entered = threading.Event()
        release = threading.Event()

        def wait_for_cancel(mode, prompt, limit):
            entered.set()
            release.wait(timeout=4)
            return self.runner(mode, prompt, limit)

        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=wait_for_cancel)
        status, response = _http_json(self.origin, "POST", self.url, token=self.token, payload=payload)
        self.assertEqual(status, 202)
        turn_id = response["turn"]["turn_id"]
        try:
            self.assertTrue(entered.wait(timeout=2))
            second = dict(payload, client_turn_id="resume-2")
            status, body = _http_json(self.origin, "POST", self.url, token=self.token, payload=second)
            self.assertEqual((status, body["error"]), (409, "action_already_consumed"))
            # Independent store instance exercises the on-disk cancellation path.
            nc.ChatAndDraftStore(self.auth).cancel_turn(self.tid, turn_id)
        finally:
            release.set()
        result = _wait_turn(self.origin, self.token, self.tid, turn_id)
        self.assertEqual(result["turn"]["status"], "cancelled")
        self.assertFalse(list((self.auth / "drafts").glob("*.json")))

    def test_actual_subprocess_wall_timeout_and_empty_launcher_output(self):
        adapter = nc.HostLLMAdapter().for_negotiation(.3)
        for command, expected in (("import time; time.sleep(10)", "timeout"),
                                  ("print('[Astra] ERROR: empty response from codex'); raise SystemExit(1)", "empty_response")):
            with patch.object(adapter, "_resolve_partner_argv", return_value=[sys.executable, "-c", command]):
                self.assertEqual(adapter.invoke_partner("astra", "negotiate_r1", "test", proc_holder=[]),
                                 (None, expected))

    def test_host_crash_mid_round_then_text_resume(self):
        # Terminate only an isolated test process. Both R0 answers and one R1
        # answer must survive even without a terminal SSE event or message.
        project = self.server.project_registry.get("nestra")
        node = self.server.node_id
        code = """
import os, sys, time, json
from pathlib import Path
import nestra_chat as nc

auth, tid, repo, uid, node = sys.argv[1:]
def run(mode, prompt, limit):
    if mode == 'negotiate_r1:astra':
        saved = Path(auth) / 'chat_turns' / tid / 'negotiation.json'
        while 'r1:neon' not in json.loads(saved.read_text())['results']:
            time.sleep(.01)
        os._exit(42)
    return 'saved reply'

store = nc.ChatAndDraftStore(Path(auth), llm_adapter=nc.HostLLMAdapter(runner=run))
store.submit_turn(tid, '$nestra first request', node_id=node, project_id='nestra',
                  project_uid=uid, repo_path=Path(repo), allow_code_read=True)
time.sleep(8)
"""
        result = subprocess.run([sys.executable, "-c", code, str(self.auth), self.tid,
                                 str(self.repo), project["project_uid"], node],
                                cwd=Path(nc.__file__).parent, timeout=12)
        self.assertEqual(result.returncode, 42)
        self.fail_count = 0
        completed = self.post("Resume negotiation")
        self.assertTrue(completed["negotiate_summary"]["resumed"])
        self.assertEqual(completed["negotiate_summary"]["consensus"], "approved")
        self.assertEqual(self.counts["negotiate_r0:astra"], 0)
        self.assertEqual(self.counts["negotiate_r1:neon"], 0)
        self.assertIn("saved reply", self.prompts[self.failing_mode])

    def _switch_branch(self, repo: Path, message: str = "New base") -> str:
        # A different target still requires explicit recovery, even for an identical tree.
        subprocess.run(["git", "switch", "-q", "-c", "other-" + str(time.time_ns())], cwd=repo, check=True)
        return self._commit(repo, message)

    def _commit(self, repo, message="Concurrent work"):
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
             "commit", "-q", "--allow-empty", "-m", message],
            cwd=repo, check=True,
        )
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    def _advance(self, path, text):
        changed = self.repo / path
        changed.write_text(text)
        subprocess.run(["git", "add", path], cwd=self.repo, check=True)
        return self._commit(self.repo)

    def _snapshot_runner(self, *, relevant=False, ambiguous=False, late=False, repeat=False):
        self.fail_count = 0
        self.original = nc._git_head_sha(self.repo)
        self.path = "app/ChatView.swift" if relevant else "release-notes.md"
        self.latest = None

        def run(mode, prompt, limit):
            if mode == ("negotiate_r2:neon" if late else "negotiate_r0:neon") and not self.latest:
                self.latest = self._advance(self.path, "new declaration" if relevant else "release note")
                (self.repo / "uncommitted.txt").write_text("never include the index")
                subprocess.run(["git", "add", "uncommitted.txt"], cwd=self.repo, check=True)
            answer = self.runner(mode, prompt, limit)
            if mode == "plan":
                plan = json.loads(answer)
                plan["milestones"].append(dict(id="M2", title="Docs", task="Preserved", covers=["C1"], risk=[]))
                return json.dumps(plan)
            if mode == "negotiate_impact:astra":
                updates = [dict(id="M1", path=self.path, adjustment="Adapt the new declaration and test it.")] if relevant else []
                return json.dumps(dict(impact="uncertain" if ambiguous else "relevant" if relevant else "unrelated",
                                       reason="Checked file dependencies", updates=updates))
            if mode == "negotiate_r2:astra" and repeat and self.counts[mode] == 1:
                self.latest = self._advance("app/ChatView.swift", "newer declaration")
            return answer

        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=run)

    def test_concurrent_unrelated_commit_uses_pinned_objects_then_rebinds(self):
        self._snapshot_runner()
        msg = self.post("Compare approaches for caching search results")
        draft = self.server.chat_store.get_draft(msg["plan_card"]["draft_id"])
        self.assertEqual(draft["base_commit"], self.latest)
        self.assertEqual(draft["revision"]["affected"], [])
        self.assertEqual(draft["revision"]["base"], self.original)
        self.assertFalse(draft["approved"])
        for mode in ("negotiate_r0:neon", "negotiate_r0:astra", "plan"):
            self.assertNotIn(self.path, self.prompts[mode])
            self.assertNotIn("uncommitted.txt", self.prompts[mode])
            self.assertEqual(self.counts[mode], 1)
        self.assertIn(self.path, self.prompts["negotiate_impact:astra"])
        self.assertIn("did not affect", msg["content"])

    def test_relevant_commit_only_amends_named_step_before_both_votes(self):
        self._snapshot_runner(relevant=True)
        msg = self.post()
        draft = self.server.chat_store.get_draft(msg["plan_card"]["draft_id"])
        self.assertEqual(draft["base_commit"], self.latest)
        self.assertEqual(draft["revision"]["affected"], ["M1"])
        self.assertIn("M1", msg["content"])
        self.assertIn("Adapt the new declaration", draft["plan"]["milestones"][0]["task"])
        self.assertEqual(draft["plan"]["milestones"][1]["task"], "Preserved")
        self.assertEqual(msg["negotiate_summary"]["calls_used"], 8)
        for name in ("astra", "neon"):
            prompt = self.prompts["negotiate_r2:" + name]
            self.assertIn(draft["plan_sha256"], prompt)
            self.assertIn("new declaration", prompt)

    def test_uncertain_keeps_canonical_plan_and_resumes_only_impact(self):
        self._snapshot_runner(ambiguous=True)
        msg = self.post()
        self.assertNotIn("plan_card", msg)
        self.assertEqual(msg["draft_failed"]["error"], "revision_conflict")
        self.assertIn("plan:planner", json.loads(self.file.read_text())["results"])
        self.assertEqual(self.counts["negotiate_r2:neon"], 0)
        self._snapshot_runner()
        done = self.post(**self.resume_payload(msg))
        self.assertEqual(done["negotiate_summary"]["consensus"], "approved")
        self.assertEqual(self.counts["plan"], 1)
        self.assertEqual(self.counts["negotiate_r0:astra"], 1)

    def _pause_direct(self, *, switch=False):
        def run(mode, prompt, limit):
            if mode == "plan":
                answer = json.loads(self.runner(mode, prompt, limit))
                if self.counts["plan"] == 1:
                    if switch:
                        self._switch_branch(self.repo)
                    else:
                        self._advance("notes.md", "unrelated")
                answer["goal"] = "Feature B" if "Feature B" in prompt else "Feature A"
                return json.dumps(answer)
            if mode == "plan_impact":
                return json.dumps(dict(impact="uncertain", reason="Needs review", updates=[]))
            return self.runner(mode, prompt, limit)

        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=run)
        return self.post("Prepare a plan for Feature A", intent="draft_plan")

    def test_new_direct_goal_never_reuses_previous_correction(self):
        paused = self._pause_direct()
        self.assertEqual(paused["draft_failed"]["error"], "revision_conflict")
        fresh = self.post("Prepare a plan for Feature B", intent="draft_plan")
        self.assertEqual(self.counts["plan"], 2)
        self.assertEqual(fresh["plan_card"]["goal"], "Feature B")
        self.assertFalse(self.file.with_name("direct-revision.json").exists())

    def test_direct_target_switch_does_not_offer_invalid_checkpoint(self):
        paused = self._pause_direct(switch=True)
        self.assertNotIn("plan_card", paused)
        self.assertFalse(self.file.with_name("direct-revision.json").exists())
        self.assertNotIn("Draft saved", paused["content"])
        fresh = self.post("Prepare a plan for Feature B", intent="draft_plan")
        self.assertEqual(fresh["plan_card"]["goal"], "Feature B")

    def test_retry_after_switch_is_retired_without_paid_replay(self):
        paused = self._pause_direct()
        self._switch_branch(self.repo)
        retry = paused["suggested_actions"][0]
        changed = self.post(retry["label"], intent=retry["kind"], action_id=retry["id"])
        self.assertNotIn("plan_card", changed)
        self.assertEqual(self.counts["plan"], 1)
        self.assertFalse(self.file.with_name("direct-revision.json").exists())
        self.assertNotEqual(changed["draft_failed"]["error"], "revision_conflict")
        fresh = self.post("Prepare a plan for Feature B", intent="draft_plan")
        self.assertEqual(fresh["plan_card"]["goal"], "Feature B")

    def test_back_to_base_then_paused_vote_can_resume_again(self):
        self._snapshot_runner(relevant=True, late=True)
        first = self.post()
        self.assertIn("checked", json.loads(self.file.read_text())["results"])
        # Move only the disposable fixture's ref. Staged files must not become evidence.
        subprocess.run(["git", "update-ref", "HEAD", self.original, self.latest], cwd=self.repo, check=True)
        self.failing_mode = "negotiate_r2:neon"
        self.fail_count = 3
        second = self.post(**self.resume_payload(first))
        saved = json.loads(self.file.read_text())["results"]
        self.assertNotIn("checked", saved)
        self.assertNotIn("evidence", saved)
        self.assertIn("r2:astra", saved)
        third = self.post(**dict(self.resume_payload(second), client_turn_id="resume-2"))
        draft = self.server.chat_store.get_draft(third["plan_card"]["draft_id"])
        self.assertEqual(draft["base_commit"], self.original)
        self.assertNotIn("revision", draft)
        self.assertEqual(self.counts["plan"], 1)
        self.assertEqual(self.counts["negotiate_r2:astra"], 2)

    def test_impact_fence_requires_one_complete_json_object(self):
        payload = json.dumps(dict(impact="unrelated", updates=[], reason="Docs only"))
        def parse(text):
            return nc.revision._amend({}, text, [], nc.ns.RedactionGuard())
        for tag in ("json", "", "JSON"):
            self.assertEqual(parse(f"```{tag}\n{payload}\n```"), parse(payload))
        for bad in ("Notes: " + payload, payload + " more", payload + payload, "```json\n" + payload):
            with self.assertRaises(nc.revision.Conflict):
                parse(bad)

    def test_status_does_not_offer_resume_after_target_changes(self):
        self._snapshot_runner(ambiguous=True)
        self.post()
        self._switch_branch(self.repo)
        before = self.counts.copy()
        status = self.post("Dlaczego?")
        self.assertNotIn("Wznów sprawdzanie", status["content"])
        self.assertNotIn("resume_negotiate", [a["kind"] for a in status["suggested_actions"]])
        self.assertEqual(self.counts, before)

    def test_missing_checkout_during_resume_preserves_work(self):
        paused = self.post()
        before = self.counts.copy()
        saved = self.file.read_bytes()
        with patch.object(nc.revision, "branch", side_effect=nc.revision.Conflict("base")):
            failed = self.post(**self.resume_payload(paused))
        self.assertEqual(failed["draft_failed"]["error"], "stale_context")
        self.assertNotIn("plan_card", failed)
        self.assertEqual(self.counts, before)
        self.assertEqual(self.file.read_bytes(), saved)

    def test_non_utf8_diff_reports_unreadable_content_not_lost_history(self):
        base = nc._git_head_sha(self.repo)
        (self.repo / "latin.txt").write_bytes(b"caf\xe9")
        subprocess.run(["git", "add", "latin.txt"], cwd=self.repo, check=True)
        with self.assertRaisesRegex(nc.revision.Conflict, "encoding"):
            nc.revision.reconcile(dict(base_commit=base, repo_path=str(self.repo)), self._commit(self.repo),
                                  nc.ns.RedactionGuard(), True, None, lambda _: None, False)

    def test_direct_draft_preserves_generation_across_uncertain_impact(self):
        def run(mode, prompt, limit):
            if mode == "plan":
                self._advance("notes.md", "unrelated")
            if mode == "plan_impact":
                self.counts[mode] += 1
                return json.dumps(dict(impact="uncertain" if self.counts[mode] == 1 else "unrelated",
                                       reason="Checked notes", updates=[]))
            return self.runner(mode, prompt, limit)

        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=run)
        msg = self.post("Prepare a plan", intent="draft_plan")
        self.assertEqual(msg["draft_failed"]["error"], "revision_conflict")
        retry = msg["suggested_actions"][0]
        done = self.post(retry["label"], intent=retry["kind"], action_id=retry["id"])
        draft = self.server.chat_store.get_draft(done["plan_card"]["draft_id"])
        self.assertEqual(self.counts["plan"], 1)
        self.assertEqual(self.counts["plan_impact"], 2)
        self.assertEqual(draft["base_commit"], nc._git_head_sha(self.repo))

    def test_permission_lost_during_planning_blocks_inspection_and_approval(self):
        self.fail_count = 0
        devices = self.server.device_store
        device = devices.list_devices()[0]["device_id"]

        def run(mode, prompt, limit):
            if mode == "plan":
                self._advance("notes.md", "unrelated")
                devices.update_device_scopes(device, remove=["code_read"])
            return self.runner(mode, prompt, limit)

        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=run)
        status, response = _http_json(self.origin, "POST", self.url, token=self.token,
                                      payload={"message": "$nestra rozkmiń pomysł"})
        self.assertEqual(status, 202)
        turn = response["turn"]["turn_id"]
        store = self.server.chat_store
        until = time.monotonic() + 6
        while time.monotonic() < until and store.get_turn(self.tid, turn)["status"] not in ("completed", "failed"):
            time.sleep(.025)
        self.assertEqual(_http_json(self.origin, "GET", f"{self.url}/{turn}", token=self.token)[0], 403)
        msg = store.read_turn_events(self.tid, turn)[-1]["assistant_message"]
        self.assertNotIn("plan_card", msg)
        self.assertIn("uprawnienia", msg["content"])
        self.assertEqual(self.counts["negotiate_impact:astra"], 0)
        self.assertEqual(self.counts["negotiate_r2:neon"], 0)

    def test_unavailable_or_private_changes_never_reach_impact_model(self):
        for path, code in ((".env", "private"), ("large.txt", "size")):
            with self.subTest(path=path):
                base = nc._git_head_sha(self.repo)
                head = self._advance(path, "x" * 25001)
                with self.assertRaisesRegex(nc.revision.Conflict, code):
                    nc.revision._changes(self.repo, base, head, nc.ns.RedactionGuard(), True)
                with self.assertRaisesRegex(nc.revision.Conflict, "access"):
                    nc.revision._changes(self.repo, base, head, nc.ns.RedactionGuard(), False)

    def test_impact_cannot_replace_checks_or_mutate_permissions(self):
        self._snapshot_runner(relevant=True)
        agent = self.server.chat_store.llm_adapter._runner

        def run(mode, prompt, limit):
            if mode == "negotiate_impact:astra":
                return json.dumps(dict(impact="unrelated", reason="ok", updates=[], permissions={}))
            return agent(mode, prompt, limit)

        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=run)
        msg = self.post()
        self.assertNotIn("plan_card", msg)
        self.assertEqual(msg["draft_failed"]["error"], "revision_conflict")
        self.assertEqual(self.counts["negotiate_r2:astra"], 0)
        self.assertTrue(self.file.exists())

    def test_first_commit_during_voting_unrelated_preserves_votes(self):
        self._snapshot_runner(late=True)
        msg = self.post()
        draft = self.server.chat_store.get_draft(msg["plan_card"]["draft_id"])
        self.assertEqual(draft["base_commit"], self.latest)
        self.assertEqual(msg["negotiate_summary"]["calls_used"], 8)
        self.assertEqual(self.counts["negotiate_r2:neon"], 1)
        self.assertEqual(self.counts["plan"], 1)

    def test_first_relevant_commit_during_vote_saves_correction_then_revotes(self):
        self._snapshot_runner(late=True, relevant=True)
        msg = self.post()
        self.assertNotIn("plan_card", msg)
        results = json.loads(self.file.read_text())["results"]
        self.assertNotIn("r2:astra", results)
        self.assertNotIn("r2:neon", results)
        self.assertEqual(results["checked"]["revision"]["affected"], ["M1"])
        done = self.post(**self.resume_payload(msg))
        self.assertEqual(done["plan_card"]["plan_sha256"], results["checked"]["plan_sha256"])
        self.assertEqual(self.counts["negotiate_impact:astra"], 1)
        self.assertEqual(self.counts["plan"], 1)
        self.assertEqual(self.counts["negotiate_r2:astra"], 2)

    def test_same_commit_on_other_branch_cannot_approve_checked_draft(self):
        self._snapshot_runner()
        msg = self.post()
        did = msg["plan_card"]["draft_id"]
        draft = self.server.chat_store.get_draft(did)
        subprocess.run(["git", "switch", "-q", "-c", "different"], cwd=self.repo, check=True)
        self.assertEqual(nc._git_head_sha(self.repo), draft["base_commit"])
        devices = self.server.device_store
        challenge = devices.create_pairing_challenge(scopes=["read", "chat", "code_read", "decide"], label="approver")
        token = devices.redeem_pairing_challenge(code=challenge["code"], device_label="approver")[1]["token"]
        status, response = _http_json(self.origin, "POST", f"/api/v1/drafts/{did}/approve", token=token,
                                      payload=dict(node_id=draft["node_id"], base_commit=draft["base_commit"],
                                                   plan_sha256=draft["plan_sha256"], run_id="do-not-start"))
        self.assertIn(status, (400, 409), response)
        self.assertIn("draft_target_changed", str(response))
        self.assertFalse(self.server.chat_store.get_draft(did)["approved"])

    def test_repeated_changes_pause_without_loop_no_old_votes_on_resume(self):
        self._snapshot_runner(relevant=True, repeat=True)
        msg = self.post()
        self.assertEqual(msg["draft_failed"]["error"], "revision_moved")
        self.assertFalse(list((self.auth / "drafts").glob("*.json")))
        done = self.post(**self.resume_payload(msg))
        draft = self.server.chat_store.get_draft(done["plan_card"]["draft_id"])
        self.assertEqual(draft["base_commit"], self.latest)
        self.assertEqual(self.counts["plan"], 1)
        self.assertEqual(self.counts["negotiate_r2:astra"], 2)
        self.assertEqual(self.counts["negotiate_r2:neon"], 2)
        self.assertIn("newer declaration", self.prompts["negotiate_r2:neon"])

    def test_mid_negotiation_stale_head_followup_clarification_and_explicit_fresh_recovery(self):
        self.fail_count = 0
        old_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()
        new_head = {"sha": ""}
        chat_reply = {"payload": json.dumps({
            "reply": "W repozytorium pojawił się nowy commit. Twój cel jest zachowany.",
            "host_action": "negotiate_and_plan",
        })}

        def stale_then_recover(mode, prompt, limit):
            if mode == "chat":
                self.counts[mode] += 1
                self.prompts[mode] = prompt
                return chat_reply["payload"]
            if mode == "negotiate_r1:astra" and not new_head["sha"]:
                new_head["sha"] = self._switch_branch(self.repo, "Advance HEAD mid-negotiation")
            return self.runner(mode, prompt, limit)

        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=stale_then_recover)

        # Turn 1: real HEAD change during negotiation -> useful Polish explanation, no plan, no stale authority.
        stale = self.post("$nestra Dodaj filtr historii czatu")
        self.assertTrue(new_head["sha"] and new_head["sha"] != old_head)
        self.assertEqual(stale["draft_failed"]["error"], "stale_context")
        self.assertEqual(stale["negotiate_summary"]["consensus"], "unavailable")
        self.assertFalse(stale["negotiate_summary"]["resumable"])
        self.assertIn("stale_context", stale["negotiate_summary"]["vetoes"])
        self.assertNotIn("plan_card", stale)
        self.assertFalse(list((self.auth / "drafts").glob("*.json")))
        self.assertIn(old_head[:7], stale["content"])
        self.assertIn(new_head["sha"][:7], stale["content"])
        self.assertIn("zachowane", stale["content"])
        self.assertIn("Porównaj podejścia", stale["content"])
        self.assertNotEqual(stale["content"], "Projekt uległ zmianie. Rozpocznij nowe negocjacje.")
        self.assertEqual(
            [(a["kind"], a["label"]) for a in stale["suggested_actions"]],
            [("negotiate_and_plan", "Porównaj podejścia"), ("draft_plan", "Przygotuj plan bez porównania")],
        )

        # Wire summary stays stable for iOS (internal recovery fields stay host-private).
        st, threads_body = _http_json(self.origin, "GET", "/api/v1/chat/threads", token=self.token)
        self.assertEqual(st, 200)
        thread_wire = next(t for t in threads_body["threads"] if t["thread_id"] == self.tid)
        self.assertNotIn("stale_negotiation", thread_wire)
        pending_wire = thread_wire.get("pending_action") or {}
        self.assertNotIn("retry_negotiate", pending_wire)
        self.assertNotIn("negotiate_source_message_id", pending_wire)

        # Turn 2: ordinary clarification question stays conversational even when model emits host_action=negotiate_and_plan!
        before = self.counts.copy()
        followup = self.post("Co dokładnie się zmieniło w projekcie? Czy muszę opisywać zadanie od nowa?")
        self.assertEqual(followup["content"], "W repozytorium pojawił się nowy commit. Twój cel jest zachowany.")
        self.assertNotIn("draft_failed", followup)
        self.assertNotIn("negotiate_summary", followup)
        self.assertNotIn("plan_card", followup)
        self.assertEqual(self.counts["chat"], before["chat"] + 1)
        self.assertEqual(self.counts["negotiate_r0:neon"], before["negotiate_r0:neon"])
        self.assertEqual(self.counts["plan"], before["plan"])

        # Turn 3: question mentioning $nestra or casual acknowledgement never re-triggers negotiation.
        for msg in ("Dlaczego $nestra mówi że projekt się zmienił?", "OK, rozumiem",
                    "Ok. Napis „rozkmin z Nestra (Neon x Astra) nic mi nie mówi"):
            with self.subTest(msg=msg):
                before_q = self.counts.copy()
                reply = self.post(msg)
                self.assertNotIn("draft_failed", reply)
                self.assertNotIn("negotiate_summary", reply)
                self.assertEqual(self.counts["negotiate_r0:neon"], before_q["negotiate_r0:neon"])

        # Turn 4: explicit fresh retry runs from scratch on the new HEAD with the original goal.
        recovered = self.post("Porównaj podejścia")
        self.assertEqual(recovered["negotiate_summary"]["consensus"], "approved")
        self.assertFalse(recovered["negotiate_summary"]["resumed"])
        self.assertEqual(recovered["negotiate_summary"]["calls_used"], 7)
        self.assertFalse(recovered["plan_card"]["approved"])
        self.assertIn("Dodaj filtr historii czatu", self.prompts["plan"])
        self.assertNotIn("Co dokładnie się zmieniło", self.prompts["plan"])
        self.assertEqual(self.counts["negotiate_r0:neon"], 2)
        draft = self.server.chat_store.get_draft(recovered["plan_card"]["draft_id"])
        self.assertEqual(draft["base_commit"], new_head["sha"])

    def test_stale_head_english_status_followup_and_button_recovery(self):
        self.fail_count = 0
        old_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()
        new_head = {"sha": ""}

        def stale_once(mode, prompt, limit):
            if mode == "negotiate_r1:neon" and not new_head["sha"]:
                new_head["sha"] = self._switch_branch(self.repo, "New English base")
            return self.runner(mode, prompt, limit)

        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=stale_once)

        stale = self.post("Compare approaches for caching search results")
        self.assertEqual(stale["draft_failed"]["error"], "stale_context")
        self.assertIn(old_head[:7], stale["content"])
        self.assertIn(new_head["sha"][:7], stale["content"])
        self.assertIn("preserved", stale["content"])
        self.assertIn("Compare approaches", stale["content"])
        self.assertEqual(
            [(a["kind"], a["label"]) for a in stale["suggested_actions"]],
            [("negotiate_and_plan", "Compare approaches"), ("draft_plan", "Plan without comparing")],
        )

        # Immediate "Why?" answers locally with stale HEAD cause + preserved work + next step (zero LLM calls).
        before = self.counts.copy()
        status = self.post("Why?")
        self.assertEqual(self.counts, before)
        self.assertIn(old_head[:7], status["content"])
        self.assertIn(new_head["sha"][:7], status["content"])
        self.assertIn("preserved", status["content"])
        self.assertNotIn("did not record the cause", status["content"])
        compare_btn, solo_btn = status["suggested_actions"]
        self.assertEqual((compare_btn["kind"], compare_btn["label"]), ("negotiate_and_plan", "Compare approaches"))
        self.assertEqual(solo_btn["kind"], "draft_plan")

        # Tapping the offered button starts a fresh run on the new HEAD preserving the original goal.
        payload = dict(
            message=compare_btn["label"],
            intent=compare_btn["kind"],
            action_id=compare_btn["id"],
            client_turn_id="fresh-en-1",
        )
        done = self.post(**payload)
        self.assertEqual(done["negotiate_summary"]["consensus"], "approved")
        self.assertFalse(done["negotiate_summary"]["resumed"])
        self.assertFalse(done["plan_card"]["approved"])
        self.assertIn("caching search results", self.prompts["plan"])
        draft = self.server.chat_store.get_draft(done["plan_card"]["draft_id"])
        self.assertEqual(draft["base_commit"], new_head["sha"])
        # Action button cannot be replayed under a new client_turn_id.
        replay = dict(payload, client_turn_id="fresh-en-2")
        self.assertEqual(_http_json(self.origin, "POST", self.url, token=self.token, payload=replay)[0], 409)

    def test_paused_resume_stale_head_ack_and_explicit_recovery(self):
        paused = self.post("$nestra Dodaj alerty push")
        old_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()
        new_head = self._switch_branch(self.repo, "Commit while paused")
        resume_req = self.resume_payload(paused)
        before = self.counts.copy()
        stale = self.post(**resume_req)
        self.assertEqual(stale["draft_failed"]["error"], "stale_context")
        self.assertEqual(self.counts, before)
        self.assertIn(old_head[:7], stale["content"])
        self.assertIn(new_head[:7], stale["content"])
        self.assertIn("zachowane", stale["content"])
        self.assertEqual(stale["suggested_actions"][0]["label"], "Porównaj podejścia")
        self.assertFalse(self.file.exists())

        # Casual acknowledgement after stale failure stays in chat and blocks model host_action.
        self.fail_count = 0
        def pushy_chat(mode, prompt, limit):
            if mode == "chat":
                self.counts[mode] += 1
                return json.dumps({"reply": "Jasne, daj znać kiedy chcesz zacząć.", "host_action": "negotiate_and_plan"})
            return self.runner(mode, prompt, limit)

        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=pushy_chat)
        ack = self.post("Spoko, sprawdzę później")
        self.assertEqual(ack["content"], "Jasne, daj znać kiedy chcesz zacząć.")
        self.assertNotIn("negotiate_summary", ack)
        self.assertEqual(self.counts["plan"], 0)

        # Explicit fresh start uses original goal on the new HEAD.
        done = self.post("Rozpocznij nowe negocjacje")
        self.assertEqual(done["negotiate_summary"]["consensus"], "approved")
        self.assertFalse(done["negotiate_summary"]["resumed"])
        self.assertIn("Dodaj alerty push", self.prompts["plan"])
        self.assertEqual(self.server.chat_store.get_draft(done["plan_card"]["draft_id"])["base_commit"], new_head)

    def test_stale_recovery_retains_binding_and_blocks_cross_project_fallthrough(self):
        self.general_thread()
        other = self.repo.parent / "studio_repo"
        _init_repo(other)
        self.server.project_registry.register(project_id="studio", repo_path=other, label="Studio")
        self.fail_count = 0
        bumped = {"done": False, "sha": ""}

        def stale_studio_once(mode, prompt, limit):
            if mode == "negotiate_r1:astra" and not bumped["done"]:
                bumped["done"] = True
                bumped["sha"] = self._switch_branch(other, "Studio HEAD moved")
            return self.runner(mode, prompt, limit)

        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=stale_studio_once)
        stale = self.post("$nestra dla projektu studio: dodaj alerty")
        self.assertEqual(stale["draft_failed"]["error"], "stale_context")
        compare_btn = stale["suggested_actions"][0]
        self.assertEqual((compare_btn["kind"], compare_btn["label"]), ("negotiate_and_plan", "Porównaj podejścia"))

        # Cross-project button tap is rejected (409), zero LLM calls.
        before = self.counts.copy()
        st, body = _http_json(
            self.origin, "POST", self.url, token=self.token,
            payload={"message": compare_btn["label"], "intent": compare_btn["kind"],
                     "action_id": compare_btn["id"], "project_id": "nestra", "client_turn_id": "cross-1"},
        )
        self.assertEqual((st, body["error"]), (409, "action_already_consumed"))
        self.assertEqual(self.counts, before)

        # Ordinary follow-up question in General chat stays conversational.
        self.assertEqual(self.post("Co się zmieniło w studio?")["content"], "Current conversation")
        # Bare fresh retry in multi-project General chat never silently falls through to another project.
        ask = self.post("Porównaj podejścia")
        self.assertIn("Dla którego projektu", ask["content"])
        self.assertNotIn("plan_card", ask)
        # Naming studio recovers the original goal on studio's new HEAD.
        done = self.post("studio")
        self.assertEqual(done["plan_card"]["project_id"], "studio")
        self.assertIn("dodaj alerty", self.prompts["plan"])
        self.assertEqual(self.server.chat_store.get_draft(done["plan_card"]["draft_id"])["base_commit"], bumped["sha"])

        # Replaced registration invalidates stale retry authority (409 on both button and bare retry).
        bumped["done"] = False
        stale2 = self.post("$nestra dla projektu studio: drugi cel")
        btn2 = stale2["suggested_actions"][0]
        replacement = self.repo.parent / "studio_replaced"
        _init_repo(replacement)
        self.server.project_registry.register(project_id="studio", repo_path=replacement, label="Studio")
        before2 = self.counts.copy()
        for payload in (
            {"message": btn2["label"], "intent": btn2["kind"], "action_id": btn2["id"], "client_turn_id": "rep-btn"},
            {"message": "Porównaj podejścia", "client_turn_id": "rep-txt"},
        ):
            st, body = _http_json(self.origin, "POST", self.url, token=self.token, payload=payload)
            self.assertEqual((st, body["error"]), (409, "action_already_consumed"))
        self.assertEqual(self.counts, before2)

        # Explicit decline clears pending stale retry authority and never auto-triggers on subsequent "Tak".
        self.tid = _http_json(self.origin, "POST", "/api/v1/chat/threads", token=self.token,
                              payload={"project_id": "nestra"})[1]["thread"]["thread_id"]
        self.url = f"/api/v1/chat/threads/{self.tid}/turns"
        bumped_nestra = {"done": False}
        def stale_nestra_once(mode, prompt, limit):
            if mode == "negotiate_r1:astra" and not bumped_nestra["done"]:
                bumped_nestra["done"] = True
                self._switch_branch(self.repo, "Nestra HEAD moved")
            return self.runner(mode, prompt, limit)
        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=stale_nestra_once)
        self.assertEqual(self.post("$nestra Dodaj sekcję pomocy")["draft_failed"]["error"], "stale_context")
        before_dec = self.counts.copy()
        self.assertEqual(self.post("Nie, nie uruchamiaj")["content"], "Current conversation")
        self.assertEqual(self.post("Tak")["content"], "Current conversation")
        self.assertEqual(self.counts["plan"], before_dec["plan"])
        self.assertEqual(self.counts["negotiate_r0:neon"], before_dec["negotiate_r0:neon"])

    def test_decline_after_chat_discards_retained_goal(self):
        self.fail_count = 0

        def move_once(mode, prompt, limit):
            if mode == "negotiate_r1:neon" and not self.counts[mode]:
                self._switch_branch(self.repo, "New base")
            return self.runner(mode, prompt, limit)

        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=move_once)
        stale = self.post("Compare approaches for caching search results")
        self.assertEqual(stale["draft_failed"]["error"], "stale_context")
        self.assertEqual(self.post("Tell me about project history")["content"], "Current conversation")
        path = self.auth / "chat_threads" / f"{self.tid}.json"
        retained = json.loads(path.read_text())
        self.assertFalse(retained.get("pending_action"))
        self.assertTrue(retained.get("stale_negotiation"))
        before = self.counts["negotiate_r0:astra"]
        self.post("No, do not run it")
        self.assertEqual(self.counts["negotiate_r0:astra"], before)
        self.assertFalse(json.loads(path.read_text()).get("stale_negotiation"))
        self.post("Compare approaches")
        self.assertIn("OWNER TOPIC: Compare approaches\n", self.prompts["negotiate_r0:astra"])

    def test_visible_labels_and_legacy_requests_preserved(self):
        # Plain-text offer uses new visible labels in both Polish and English.
        _, pl_actions = nc._infer_plain_reply_offer("Chcesz, żebym przygotował plan?", polish=True)
        _, en_actions = nc._infer_plain_reply_offer("Want me to prepare a plan?", polish=False)
        self.assertEqual(pl_actions[1], {"kind": "negotiate_and_plan", "label": "Porównaj podejścia"})
        self.assertEqual(en_actions[1], {"kind": "negotiate_and_plan", "label": "Compare approaches"})

        # Legacy model-emitted button labels are normalized to the new visible labels (PL and EN).
        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=lambda mode, prompt, limit: json.dumps({
            "reply": "Mogę pomóc.",
            "suggested_actions": [{"kind": "negotiate_and_plan", "label": "Rozkmiń z Nestrą (Neon × Astra)"}],
        }))
        offered_pl = self.post("Jakie mamy możliwości?")
        self.assertEqual(offered_pl["suggested_actions"][0]["label"], "Porównaj podejścia")
        self.general_thread()
        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=lambda mode, prompt, limit: json.dumps({
            "reply": "I can help.",
            "suggested_actions": [{"kind": "negotiate_and_plan", "label": "Negotiate (Neon × Astra)"}],
        }))
        offered_en = self.post("What are the options?")
        self.assertEqual(offered_en["suggested_actions"][0]["label"], "Compare approaches")

        # Old and new explicit requests remain accepted; clarification questions never route to negotiation.
        for req in (
            "$nestra dodaj filtry", "Rozkmiń z Nestrą", "Rozkmiń z Nestrą (Neon × Astra)",
            "Negotiate (Neon × Astra)", "Niech Nestra to rozkmini", "Negocjuj architekturę",
            "Porównaj podejścia", "Compare approaches", "Rozpocznij nowe negocjacje", "Start a new negotiation",
        ):
            with self.subTest(req=req):
                self.assertEqual(nc._owner_command(req)[0], "negotiate_and_plan")
        for question in (
            "Dlaczego projekt uległ zmianie?",
            "Co się zmieniło w projekcie?",
            "Dlaczego $nestra przerwało?",
            "Wyjaśnij co znaczy Rozpocznij nowe negocjacje",
            "Porównaj podejścia?",
            "Compare approaches?",
            "Nie porównuj podejść",
            "Don't compare approaches",
        ):
            with self.subTest(question=question):
                self.assertIsNone(nc._owner_command(question)[0])

    def test_subprocess_failure_classification(self):
        adapter = nc.HostLLMAdapter().for_negotiation(120)
        for code, expected in [(124, "timeout"), (75, "quota"), (1, "process_error"), (0, "empty_response"),
                               (78, "recursion_guard"), (127, "missing_binary")]:
            with self.subTest(code=code), patch.object(adapter, "_resolve_partner_argv", return_value=[
                sys.executable, "-c", f"import sys; print('PRIVATE_',file=sys.stderr); sys.exit({code})"
            ]):
                self.assertEqual(adapter.invoke_partner("astra", "negotiate_r1", "test", proc_holder=[]),
                                 (None, expected))


if __name__ == "__main__":
    unittest.main()
