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
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
