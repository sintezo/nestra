#!/usr/bin/env python3
"""Unit & HTTP/SSE integration tests for Nestra v0.20.0 Durable Agent Turns, Repo Inspection & Mobile Chat Profile."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import nestra_auth as na
import nestra_chat as nc
import nestra_common as ncm
import nestra_secrets as ns
import nestra_ui as ui


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for args in (
        ["init", "-q", "-b", "main"],
        ["-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "init"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "IdeaHiveView.swift").write_text(
        "struct IdeaHiveView {\n    func exploreIdea() {\n        // Explore button handler\n    }\n}\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "IdeaHiveView.swift"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "Add IdeaHiveView"],
        cwd=repo,
        check=True,
    )


class TestV020DurableTurnsAndRepoTools(unittest.TestCase):
    def test_mobile_chat_preamble_omits_audit_wall(self) -> None:
        preamble = ncm.build_preamble("Neon", "lead", "SOLO", lens="mobile-chat")
        self.assertIn("PROFILE [MOBILE-CHAT]", preamble)
        self.assertNotIn("Claim -> Evidence -> Consequence -> Verification", preamble)

    def test_conversation_preserves_first_owner_requirement_and_strips_referring_prefix(self) -> None:
        guard = ns.RedactionGuard()
        msgs = []
        long_prefix = "Referring to: " + ("x" * 780) + " [old-run]\n\n"
        msgs.append({"role": "user", "content": long_prefix + "FIRST_BUG_EXPLORE_BROKEN"})
        msgs.append({"role": "assistant", "content": "Long reply " + ("y" * 2400)})
        for i in range(1, 6):
            msgs.append({"role": "user", "content": long_prefix + f"Followup requirement {i}"})
            msgs.append({"role": "assistant", "content": f"Reply {i} " + ("z" * 2400)})
        conv = nc._conversation(msgs, guard)
        self.assertIn("FIRST_BUG_EXPLORE_BROKEN", conv)
        self.assertNotIn("Referring to:", conv)
        self.assertLessEqual(len(conv), nc._HISTORY_CHARS)

        # Even past _HISTORY_TURNS (10 turns), plan-drafting preserves earlier owner requirements.
        for i in range(6, 11):
            msgs.append({"role": "user", "content": long_prefix + f"Later requirement {i}"})
            msgs.append({"role": "assistant", "content": f"Later reply {i} " + ("z" * 2200)})
        plan_conv = nc._conversation(msgs, guard, preserve_all_owner_reqs=True)
        self.assertIn("FIRST_BUG_EXPLORE_BROKEN", plan_conv)
        self.assertLessEqual(len(plan_conv), nc._HISTORY_CHARS)

    def test_execution_gate_approves_safe_profiles_and_flags_custom_shell(self) -> None:
        safe_plan = {"criteria": [{"id": "C1", "text": "Tests pass", "check": ["python3", "-m", "unittest"]}]}
        self.assertEqual(nc.evaluate_plan_execution_gate(safe_plan)["execution_gate"], "ready")

        custom_plan = {"criteria": [{"id": "C1", "text": "Custom", "check": ["bash", "-c", "curl evil.invalid"]}]}
        self.assertEqual(nc.evaluate_plan_execution_gate(custom_plan)["execution_gate"], "manual_review_required")

    def test_bounded_code_inspection_finds_real_file_and_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            _init_repo(repo)
            activities: list[str] = []
            res = nc.inspect_project_code(
                repo,
                "Czemu exploreIdea w IdeaHiveView nie działa?",
                ns.RedactionGuard(),
                emit_activity=activities.append,
            )
            self.assertTrue(res["enabled"])
            self.assertTrue(any(h["file"] == "IdeaHiveView.swift" for h in res["search_hits"]))
            self.assertTrue(any("IdeaHiveView.swift" in a for a in activities))
            self.assertTrue(any(a.startswith("Sprawdzam") for a in activities))

            en_activities: list[str] = []
            nc.inspect_project_code(
                repo,
                "Why is exploreIdea in IdeaHiveView broken?",
                ns.RedactionGuard(),
                emit_activity=en_activities.append,
            )
            self.assertTrue(any(a.startswith("Checking project layout") for a in en_activities))

    def test_durable_turn_http_sse_idempotency_plan_card_and_code_read_scope(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            runs_root = tmp / "runs"
            auth_dir = tmp / "auth"

            def fake_llm(mode: str, prompt: str, timeout_s: float) -> str:
                if mode == "plan":
                    return json.dumps({
                        "goal": "Fix Explore idea flow",
                        "criteria": [{"id": "C1", "text": "Unit tests pass", "check": ["python3", "-m", "unittest"]}],
                        "milestones": [{"id": "M1", "title": "Fix Explore", "task": "Wire durable turn", "covers": ["C1"], "risk": []}],
                    })
                has_code = ("READ-ONLY REPO INSPECTION" in prompt) and ("Explore button handler" in prompt)
                return f"Znalazłem problem w IdeaHiveView.swift (code={has_code}). Gotowy plan poniżej."

            srv, _ = ui.start_ui_server(runs_root=runs_root, auth_dir=auth_dir, host="127.0.0.1", port=0)
            srv.chat_store.llm_adapter = nc.HostLLMAdapter(runner=fake_llm)
            srv.project_registry.register(project_id="demo", repo_path=repo, label="Demo")

            # Pair two devices: one with chat ONLY, one with chat + code_read
            ch_chat = srv.device_store.create_pairing_challenge(scopes=["read", "chat"], label="ChatOnly")
            _, r_chat = srv.device_store.redeem_pairing_challenge(code=ch_chat["code"], device_label="ChatOnly")
            tok_chat = r_chat["token"]

            ch_code = srv.device_store.create_pairing_challenge(scopes=["read", "code_read", "chat", "decide"], label="Owner")
            _, r_code = srv.device_store.redeem_pairing_challenge(code=ch_code["code"], device_label="Owner")
            tok_code = r_code["token"]

            origin = f"http://127.0.0.1:{srv.server_port}"
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            t.start()
            try:
                def req(method: str, path: str, token: str, payload: dict | None = None) -> tuple[int, dict]:
                    data = json.dumps(payload).encode("utf-8") if payload is not None else None
                    r = urllib.request.Request(
                        origin + path,
                        data=data,
                        method=method,
                        headers={
                            "Authorization": f"Bearer {token}",
                            "Origin": origin,
                            "Content-Type": "application/json",
                            "Accept": "application/json",
                        },
                    )
                    with urllib.request.urlopen(r, timeout=10) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))

                # 1) Create thread
                st_c, created = req("POST", "/api/v1/chat/threads", tok_code, {"project_id": "demo", "title": ""})
                self.assertEqual(st_c, 201)
                tid = created["thread"]["thread_id"]

                # 2) Chat-only device must NOT receive code_read_enabled=True
                st_t0, t0 = req(
                    "POST",
                    f"/api/v1/chat/threads/{tid}/turns",
                    tok_chat,
                    {"message": "Sprawdź exploreIdea", "client_turn_id": "ct-chat-only"},
                )
                self.assertEqual(st_t0, 202)
                self.assertFalse(t0["turn"]["code_read_enabled"])
                # Wait for completion
                for _ in range(40):
                    _, status_t0 = req("GET", f"/api/v1/chat/threads/{tid}/turns/{t0['turn']['turn_id']}", tok_chat)
                    if status_t0["turn"]["status"] == "completed":
                        break
                    time.sleep(0.05)
                self.assertEqual(status_t0["turn"]["status"], "completed")
                self.assertTrue(any("code=False" in (e.get("delta") or "") for e in status_t0["events"]))

                # 3) Owner device with code_read + plan request -> 202, idempotent client_turn_id, SSE stream + plan_card
                payload_plan = {
                    "message": "Sprawdź IdeaHiveView.swift i przygotuj plan na v0.20",
                    "client_turn_id": "ct-owner-plan-1",
                    "context": {"run_id": "old-run", "title": "Explore bug", "idea_ids": ["idea_1"]},
                }
                st_t1, t1 = req("POST", f"/api/v1/chat/threads/{tid}/turns", tok_code, payload_plan)
                self.assertEqual(st_t1, 202)
                self.assertTrue(t1["turn"]["code_read_enabled"])
                self.assertFalse(t1["reused"])
                # Visible user message content has NO 'Referring to:' prefix
                self.assertEqual(t1["user_message"]["content"], "Sprawdź IdeaHiveView.swift i przygotuj plan na v0.20")
                self.assertEqual(t1["user_message"]["context"]["title"], "Explore bug")

                # Duplicate submission with same client_turn_id reuses the exact same turn!
                st_dup, t_dup = req("POST", f"/api/v1/chat/threads/{tid}/turns", tok_code, payload_plan)
                self.assertEqual(st_dup, 202)
                self.assertTrue(t_dup["reused"])
                self.assertEqual(t_dup["turn"]["turn_id"], t1["turn"]["turn_id"])

                # Stream SSE from seq=0 and verify activity + answer.delta + draft.ready + completed
                sse_req = urllib.request.Request(
                    f"{origin}/api/v1/chat/threads/{tid}/turns/{t1['turn']['turn_id']}/stream",
                    headers={"Authorization": f"Bearer {tok_code}", "Accept": "text/event-stream"},
                )
                sse_events = []
                with urllib.request.urlopen(sse_req, timeout=10) as resp:
                    for raw_line in resp:
                        line = raw_line.decode("utf-8").strip()
                        if line.startswith("data:"):
                            sse_events.append(json.loads(line[5:].strip()))
                ev_types = [e["event"] for e in sse_events]
                self.assertIn("accepted", ev_types)
                self.assertIn("activity", ev_types)
                self.assertIn("answer.delta", ev_types)
                self.assertIn("draft.ready", ev_types)
                self.assertEqual(ev_types[-1], "completed")
                completed_ev = sse_events[-1]
                self.assertIsNotNone(completed_ev["plan_card"])
                self.assertEqual(completed_ev["plan_card"]["execution_gate"], "ready")
                self.assertIn("code=True", completed_ev["assistant_message"]["content"])

                # Verify Last-Event-ID resume returns only events after cursor
                last_seq = sse_events[-2]["seq"]
                res_req = urllib.request.Request(
                    f"{origin}/api/v1/chat/threads/{tid}/turns/{t1['turn']['turn_id']}/stream",
                    headers={
                        "Authorization": f"Bearer {tok_code}",
                        "Accept": "text/event-stream",
                        "Last-Event-ID": str(last_seq),
                    },
                )
                resumed = []
                with urllib.request.urlopen(res_req, timeout=10) as resp:
                    for raw_line in resp:
                        line = raw_line.decode("utf-8").strip()
                        if line.startswith("data:"):
                            resumed.append(json.loads(line[5:].strip()))
                self.assertEqual(len(resumed), 1)
                self.assertEqual(resumed[0]["event"], "completed")

                # P1 #4: read,chat-only token MUST receive 403 on GET, SSE, cancel, and client_turn_id reuse
                # of an owner's code_read_enabled=True turn!
                owner_tid = t1["turn"]["turn_id"]
                for m, p, body in (
                    ("GET", f"/api/v1/chat/threads/{tid}/turns/{owner_tid}", None),
                    ("GET", f"/api/v1/chat/threads/{tid}/turns/{owner_tid}/stream", None),
                    ("POST", f"/api/v1/chat/threads/{tid}/turns/{owner_tid}/cancel", {}),
                    ("POST", f"/api/v1/chat/threads/{tid}/turns", payload_plan),
                ):
                    with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                        req(m, p, tok_chat, body)
                    self.assertEqual(ctx_err.exception.code, 403)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_p1_milestone_check_is_gated_and_exposed_in_public_draft_view(self) -> None:
        plan = {
            "goal": "Check milestone gate",
            "criteria": [{"id": "C1", "text": "Safe unit test", "check": ["python3", "-m", "unittest"]}],
            "milestones": [
                {
                    "id": "M1",
                    "title": "Run custom milestone check",
                    "task": "Verify",
                    "covers": ["C1"],
                    "risk": [],
                    "check": ["bash", "-c", "echo custom"],
                }
            ],
            "permissions": {"allowed_scope": ["worktree"]},
            "limits": {"wall_s": 3600, "sessions": 4, "retries": 2, "session_s": 900},
        }
        gate = nc.evaluate_plan_execution_gate(plan)
        self.assertEqual(gate["execution_gate"], "manual_review_required")
        self.assertIn("M1", gate["reason"])
        view = nc.ChatAndDraftStore.public_draft_view(
            {
                "draft_id": "draft_0123456789abcdef",
                "node_id": "local",
                "base_commit": "0" * 40,
                "plan_sha256": "1" * 64,
                "plan": plan,
                "permissions": plan["permissions"],
                "limits": plan["limits"],
            }
        )
        self.assertEqual(view["milestones"][0]["check"], ["bash", "-c", "echo custom"])
        self.assertEqual(view["execution_gate"], "manual_review_required")
        self.assertIn("M1: bash", view["execution_gate_reason"])

    def test_p1_cancel_during_plan_drafting_is_irreversible_and_creates_no_draft(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            plan_entered = threading.Event()
            release_plan = threading.Event()

            def blocking_llm(mode: str, prompt: str, timeout_s: float) -> str:
                if mode == "plan":
                    plan_entered.set()
                    release_plan.wait(timeout=5)
                    return json.dumps({
                        "goal": "Late plan after cancel",
                        "criteria": [{"id": "C1", "text": "Tests", "check": ["python3", "-m", "unittest"]}],
                        "milestones": [{"id": "M1", "title": "Late", "task": "Late task", "covers": ["C1"], "risk": []}],
                    })
                return "Drafting your plan now."

            store = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=blocking_llm))
            th = store.create_thread(title="", project_id="demo", project_uid="proj_0123456789ab")
            tid = th["thread_id"]
            res = store.submit_turn(
                tid,
                "Prepare a plan for IdeaHiveView",
                client_turn_id="ct-cancel-plan",
                project_id="demo",
                project_uid="proj_0123456789ab",
                repo_path=repo,
                allow_code_read=False,
            )
            turn_id = res["turn"]["turn_id"]
            self.assertTrue(plan_entered.wait(timeout=5))
            # Cancel while planner is blocked; then release planner and wait for worker exit.
            cancelled = store.cancel_turn(tid, turn_id)
            self.assertEqual(cancelled["status"], "cancelled")
            release_plan.set()
            time.sleep(0.25)

            final_turn = store.get_turn(tid, turn_id)
            self.assertEqual(final_turn["status"], "cancelled")
            self.assertIsNone(final_turn.get("plan_card"))
            ev_names = [e["event"] for e in store.read_turn_events(tid, turn_id)]
            self.assertNotIn("draft.ready", ev_names)
            self.assertNotIn("completed", ev_names)
            self.assertEqual(store.list_drafts(), [])
            # Thread must NOT have an assistant message committed for the cancelled turn.
            self.assertEqual(len(store.get_thread_messages(tid)), 1)

    def test_completed_event_allows_immediate_followup_before_metadata_flush(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = nc.ChatAndDraftStore(Path(td) / "auth", llm_adapter=nc.HostLLMAdapter(
                runner=lambda *_: "Done"))
            tid = store.create_thread()["thread_id"]
            published, release = threading.Event(), threading.Event()
            append = store._append_turn_event_unlocked

            def gate(tdir, event_type, payload=None):
                result = append(tdir, event_type, payload)
                if event_type == "completed":
                    published.set()
                    release.wait(timeout=5)
                return result

            with patch.object(store, "_append_turn_event_unlocked", side_effect=gate):
                turn_id = store.submit_turn(tid, "First message")["turn"]["turn_id"]
                self.assertTrue(published.wait(timeout=5))
                worker = store._turn_controls[f"{tid}::{turn_id}"]["worker"]
                try:
                    self.assertEqual(store.get_turn(tid, turn_id)["status"], "completed")
                    # This is the nonblocking admission check used by the next POST.
                    with store._thread_flock(tid, blocking=False):
                        pass
                finally:
                    release.set()
                    worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(len(store.get_thread_messages(tid)), 2)

    def test_p1_legacy_messages_and_durable_turns_share_thread_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            legacy_entered = threading.Event()
            release_legacy = threading.Event()

            def gated_llm(mode: str, prompt: str, timeout_s: float) -> str:
                if "LEGACY_MSG" in prompt:
                    legacy_entered.set()
                    release_legacy.wait(timeout=5)
                    return "Legacy reply"
                return "Durable reply"

            store = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=gated_llm))
            tid = store.create_thread()["thread_id"]

            legacy_result: list[dict] = []
            t = threading.Thread(
                target=lambda: legacy_result.append(store.send_thread_message(tid, "LEGACY_MSG", snapshot={})),
                daemon=True,
            )
            t.start()
            self.assertTrue(legacy_entered.wait(timeout=5))
            # While legacy /messages holds thread lock, durable submit_turn MUST fail with TurnConflictError (409).
            with self.assertRaises(nc.TurnConflictError):
                store.submit_turn(tid, "Concurrent durable turn")
            release_legacy.set()
            t.join(timeout=5)
            self.assertEqual(len(legacy_result), 1)
            self.assertEqual(len(store.get_thread_messages(tid)), 2)

    def test_p1_redaction_guard_scrubs_filenames_hits_excerpts_and_activities(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            _init_repo(repo)
            secret_tok = "SYNTHSECRET987654321"
            secret_file = f"config_{secret_tok}.txt"
            (repo / secret_file).write_text(f"token = {secret_tok}\n", encoding="utf-8")
            subprocess.run(["git", "add", secret_file], cwd=repo, check=True)
            subprocess.run(
                ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", f"Add {secret_tok}"],
                cwd=repo,
                check=True,
            )
            guard = ns.RedactionGuard(secret_values=[secret_tok])
            activities: list[str] = []
            res = nc.inspect_project_code(
                repo,
                f"Check {secret_file} and {secret_tok}",
                guard,
                emit_activity=activities.append,
            )
            blob = json.dumps({"res": res, "activities": activities})
            self.assertNotIn(secret_tok, blob)

    def test_p2_cross_instance_active_turn_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            entered = threading.Event()
            release = threading.Event()

            def slow_llm(mode: str, prompt: str, timeout_s: float) -> str:
                entered.set()
                release.wait(timeout=5)
                return "Done"

            store_a = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=slow_llm))
            store_b = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=slow_llm))
            tid = store_a.create_thread()["thread_id"]
            submitted = store_a.submit_turn(tid, "First turn on store A")
            turn_id = submitted["turn"]["turn_id"]
            self.assertTrue(entered.wait(timeout=5))
            try:
                with self.assertRaises(nc.TurnConflictError):
                    store_b.submit_turn(tid, "Conflicting turn on store B")
            finally:
                release.set()
                for _ in range(40):
                    if store_a.get_turn(tid, turn_id)["status"] == "completed":
                        break
                    time.sleep(0.05)

    def test_p2_conversation_8_large_pairs_preserves_all_reqs_order_and_attached_context(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            guard = ns.RedactionGuard()
            msgs: list[dict] = []
            for i in range(1, 9):
                entry: dict = {"role": "user", "content": f"REQ_MARKER_{i} " + ("a" * 1120) + f" END_MARKER_{i}"}
                if i == 1:
                    entry["context"] = {"title": "Only purple flowers", "idea_ids": ["idea_purple"]}
                msgs.append(entry)
                msgs.append({"role": "assistant", "content": f"LONG_ASST_{i} " + ("b" * 3900)})
            msgs.append({"role": "user", "content": "Draft the final plan now"})

            # 1) Turn pairs must NEVER be [assistant, user]
            chat_conv = nc._conversation(msgs[:-1], guard)
            parsed_chat = json.loads(chat_conv)
            for pair in parsed_chat:
                self.assertEqual(pair[0]["role"], "user")
                if len(pair) == 2:
                    self.assertEqual(pair[1]["role"], "assistant")

            # 2) preserve_all_owner_reqs=True MUST keep ALL 8 start AND end markers + attached idea within _HISTORY_CHARS
            plan_conv = nc._conversation(msgs, guard, preserve_all_owner_reqs=True)
            self.assertLessEqual(len(plan_conv), nc._HISTORY_CHARS)
            for i in range(1, 9):
                self.assertIn(f"REQ_MARKER_{i}", plan_conv)
                self.assertIn(f"END_MARKER_{i}", plan_conv)
            self.assertIn("Only purple flowers", plan_conv)

            # 3) End-to-end: attached idea context reaches the planner prompt via create_plan_from_thread
            captured_prompts: list[tuple[str, str]] = []

            def spy_llm(mode: str, prompt: str, timeout_s: float) -> str:
                captured_prompts.append((mode, prompt))
                return json.dumps({
                    "goal": "Only purple flowers",
                    "criteria": [{"id": "C1", "text": "Tests", "check": ["python3", "-m", "unittest"]}],
                    "milestones": [{"id": "M1", "title": "Purple", "task": "Purple blooms", "covers": ["C1"], "risk": []}],
                })

            store = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=spy_llm))
            th = store.create_thread(project_id="demo", project_uid="proj_0123456789ab")
            tid = th["thread_id"]
            res = store.submit_turn(
                tid,
                "Prepare a plan for this idea",
                context={"title": "Only purple flowers", "idea_ids": ["idea_purple"]},
                project_id="demo",
                project_uid="proj_0123456789ab",
                repo_path=repo,
            )
            turn_id = res["turn"]["turn_id"]
            for _ in range(40):
                if store.get_turn(tid, turn_id)["status"] == "completed":
                    break
                time.sleep(0.05)
            plan_prompts = [p for m, p in captured_prompts if m == "plan"]
            self.assertTrue(plan_prompts)
            self.assertIn("Only purple flowers", plan_prompts[-1])

    def test_p2_unicode_line_separators_survive_jsonl_and_sse(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reply_text = "Line one\u2028Line two\u2029Line three"
            store = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=lambda *_: reply_text))
            tid = store.create_thread()["thread_id"]
            res = store.submit_turn(tid, "Test separators")
            turn_id = res["turn"]["turn_id"]
            for _ in range(40):
                if store.get_turn(tid, turn_id)["status"] == "completed":
                    break
                time.sleep(0.05)
            events = store.read_turn_events(tid, turn_id)
            completed = [e for e in events if e["event"] == "completed"]
            self.assertEqual(len(completed), 1)
            self.assertEqual(completed[0]["assistant_message"]["content"], reply_text)

    def test_p1_cross_instance_cancel_stops_worker_before_delta_or_planner(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            chat_entered = threading.Event()
            release_chat = threading.Event()
            planner_calls: list[str] = []

            def controlled_llm(mode: str, prompt: str, timeout_s: float) -> str:
                if mode == "plan":
                    planner_calls.append(prompt)
                    return json.dumps({
                        "goal": "Should not run",
                        "criteria": [{"id": "C1", "text": "Tests", "check": ["python3", "-m", "unittest"]}],
                        "milestones": [{"id": "M1", "title": "No", "task": "No", "covers": ["C1"], "risk": []}],
                    })
                chat_entered.set()
                release_chat.wait(timeout=5)
                return "Late chat reply after cross-instance cancel"

            store_a = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=controlled_llm))
            store_b = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=controlled_llm))
            th = store_a.create_thread(project_id="demo", project_uid="proj_0123456789ab")
            tid = th["thread_id"]
            sub = store_a.submit_turn(
                tid,
                "Review the garden and prepare a plan for blooms",
                project_id="demo",
                project_uid="proj_0123456789ab",
                repo_path=repo,
            )
            turn_id = sub["turn"]["turn_id"]
            self.assertTrue(chat_entered.wait(timeout=5))
            # Store B cancels the turn while Store A's worker is inside chat LLM call.
            cancelled = store_b.cancel_turn(tid, turn_id)
            self.assertEqual(cancelled["status"], "cancelled")
            release_chat.set()
            time.sleep(0.25)

            events = store_a.read_turn_events(tid, turn_id)
            ev_names = [e["event"] for e in events]
            cancel_idx = ev_names.index("cancelled")
            self.assertEqual(ev_names[cancel_idx:], ["cancelled"])
            self.assertEqual(planner_calls, [])
            self.assertEqual(store_a.get_turn(tid, turn_id)["status"], "cancelled")

    def test_p1_crash_recovery_reconciles_existing_terminal_event_without_contradiction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            store = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=lambda *_: "OK"))
            tid = store.create_thread()["thread_id"]
            sub = store.submit_turn(tid, "Hello")
            turn_id = sub["turn"]["turn_id"]
            for _ in range(40):
                if store.get_turn(tid, turn_id)["status"] == "completed":
                    break
                time.sleep(0.05)
            # Simulate crash AFTER `completed` event was appended to events.jsonl, BEFORE turn.json flipped.
            tdir = store._turn_dir(tid, turn_id)
            meta = store.get_turn(tid, turn_id)
            meta["status"] = "running"
            meta["assistant_message_id"] = None
            na._atomic_write_json_0600(tdir / "turn.json", meta)

            # A fresh store instance submitting a new turn must reconcile the crashed turn cleanly to `completed`
            # WITHOUT appending a contradictory `failed` event!
            store2 = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=lambda *_: "Next"))
            sub2 = store2.submit_turn(tid, "Followup")
            for _ in range(40):
                if store2.get_turn(tid, sub2["turn"]["turn_id"])["status"] == "completed":
                    break
                time.sleep(0.05)

            recovered = store2.get_turn(tid, turn_id)
            self.assertEqual(recovered["status"], "completed")
            self.assertIsNotNone(recovered["assistant_message_id"])
            ev_names = [e["event"] for e in store2.read_turn_events(tid, turn_id)]
            self.assertNotIn("failed", ev_names)
            self.assertEqual(ev_names[-1], "completed")

    def test_p1_cancel_after_drafting_activity_skips_planner_and_reconciles_reads_cancel_write_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            planner_calls: list[str] = []

            def spy_llm(mode: str, prompt: str, timeout_s: float) -> str:
                if mode == "plan":
                    planner_calls.append(prompt)
                    return json.dumps({
                        "goal": "Should not be called",
                        "criteria": [{"id": "C1", "text": "Tests", "check": ["python3", "-m", "unittest"]}],
                        "milestones": [{"id": "M1", "title": "No", "task": "No", "covers": ["C1"], "risk": []}],
                    })
                return "Drafting plan now."

            store_a = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=spy_llm))
            store_b = nc.ChatAndDraftStore(tmp / "auth", llm_adapter=nc.HostLLMAdapter(runner=spy_llm))
            th = store_a.create_thread(project_id="demo", project_uid="proj_0123456789ab")
            tid = th["thread_id"]

            # Intercept right after "Drafting plan…" activity is appended and cancel from Store B!
            orig_append = store_a._append_turn_event_if_running
            def hooked_append(tdir, thread_id, turn_id, event_type, payload=None):
                ev = orig_append(tdir, thread_id, turn_id, event_type, payload)
                if event_type == "activity" and "Drafting plan" in str((payload or {}).get("text") or ""):
                    store_b.cancel_turn(thread_id, turn_id)
                return ev
            store_a._append_turn_event_if_running = hooked_append  # type: ignore[method-assign]

            sub = store_a.submit_turn(
                tid,
                "Prepare a plan for blooms",
                client_turn_id="ct-r3-cancel",
                project_id="demo",
                project_uid="proj_0123456789ab",
                repo_path=repo,
            )
            turn_id = sub["turn"]["turn_id"]
            time.sleep(0.3)
            self.assertEqual(planner_calls, [])
            self.assertEqual(store_a.get_turn(tid, turn_id)["status"], "cancelled")

            # Part B: Simulate one-time write failure on turn.json AFTER `completed` is appended to events.jsonl.
            store_c = nc.ChatAndDraftStore(tmp / "auth2", llm_adapter=nc.HostLLMAdapter(runner=lambda *_: "Done"))
            tid2 = store_c.create_thread()["thread_id"]
            orig_write = na._atomic_write_json_0600
            injected = {"fired": False}
            def flaky_write(path, data):
                if (
                    not injected["fired"]
                    and Path(path).name == "turn.json"
                    and isinstance(data, dict)
                    and data.get("status") == "completed"
                ):
                    injected["fired"] = True
                    raise OSError("simulated transient write failure")
                return orig_write(path, data)
            na._atomic_write_json_0600 = flaky_write
            try:
                sub2 = store_c.submit_turn(tid2, "Hi", client_turn_id="ct-r3-recover")
                t2 = sub2["turn"]["turn_id"]
                for _ in range(40):
                    if injected["fired"]:
                        break
                    time.sleep(0.05)
                time.sleep(0.2)
            finally:
                na._atomic_write_json_0600 = orig_write

            self.assertTrue(injected["fired"])
            # GET, client_turn_id reuse, and cancel_turn MUST all see `completed` and NEVER emit `failed` or `cancelled`.
            self.assertEqual(store_c.get_turn(tid2, t2)["status"], "completed")
            reused = store_c.submit_turn(tid2, "Hi", client_turn_id="ct-r3-recover")
            self.assertTrue(reused["reused"])
            self.assertEqual(reused["turn"]["status"], "completed")
            cancelled_after = store_c.cancel_turn(tid2, t2)
            self.assertEqual(cancelled_after["status"], "completed")
            ev_names = [e["event"] for e in store_c.read_turn_events(tid2, t2)]
            self.assertEqual(ev_names[-1], "completed")
            self.assertNotIn("failed", ev_names)
            self.assertNotIn("cancelled", ev_names)


if __name__ == "__main__":
    unittest.main()
