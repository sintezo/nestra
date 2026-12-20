"""Negotiation retry and resume through the real mobile HTTP/turn store."""
import json
import re
import subprocess
import sys
import tempfile
import threading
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
        self.assertEqual(self.post(**payload)["draft_failed"]["error"], "stale_context")
        self.assertEqual(before, self.counts)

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
