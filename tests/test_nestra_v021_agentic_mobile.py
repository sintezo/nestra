#!/usr/bin/env python3
"""Tests for Nestra v0.21.0: Agentic Mobile Studio.

Covers:
1. Git-object-only read-only inspector (`GitReadOnlyInspector`): pinned HEAD, ignores untracked/.env/symlinks/binaries/keys,
   redacts secrets, enforces op & byte caps, and supports 2-round batched `tool_calls`.
2. Thread-sticky language + durable `pending_action` + native `suggested_actions` + full 5-turn replay ("Tak" -> 1 Plan Card,
   zero auto-launch, duplicate idempotency, atomic consumption, draft approval linking back to thread).
3. Host-side `NEGOTIATE` (`R0 -> R1 -> R2`): dual APPROVE bound strictly to `plan_sha256`, hash mismatch VETO,
   partner VETO, honest `single_model` fallback, and immediate cancellation.
4. Host-enforced verification profile gate (`403 manual_review_required_on_mac` on mobile approve & start,
   loopback Mac review override, strict `code_read` isolation in planner) and explicit `draft.failed` SSE event.
"""
from __future__ import annotations

import json
import os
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

import nestra_agent_tools as nat
import nestra_chat as nc
import nestra_run as nr
import nestra_secrets as ns
import nestra_ui as ui


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "app").mkdir(exist_ok=True)
    (repo / "app" / "ChatView.swift").write_text(
        "import SwiftUI\nstruct ChatView: View {\n    func sendAction() -> String { \"ok\" }\n}\n",
        encoding="utf-8",
    )
    (repo / "README.md").write_text("# Demo Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-q", "-m", "Initial commit"],
        cwd=repo,
        check=True,
    )


def _http_json(
    origin: str,
    method: str,
    path: str,
    *,
    token: str | None = None,
    payload: dict | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Origin": origin, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(origin + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            parsed = {"raw": body}
        return exc.code, parsed


def _wait_turn(origin: str, token: str, tid: str, turn_id: str, timeout_s: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        st, body = _http_json(origin, "GET", f"/api/v1/chat/threads/{tid}/turns/{turn_id}", token=token)
        if st == 200 and body["turn"]["status"] in ("completed", "failed", "cancelled"):
            return body
        time.sleep(0.04)
    raise AssertionError(f"Turn {turn_id} did not finish within {timeout_s}s")


class TestV021AgenticMobileStudio(unittest.TestCase):
    def test_quoted_action_feedback_does_not_trigger_negotiation(self):
        for message in (
            'OK. Ten napis „rozkmin z Nestra (Neon x Astra) jest niejasny',
            'Ok, tekst „Rozkmiń z Nestrą” niczego nie mówi.',
            'The label "run negotiate" is confusing',
            'Yes, the button says `$nestra`',
            'Opisz polecenie «rozkmin z nestra»',
        ):
            for pending in (True, False):
                self.assertEqual(nat.classify_owner_confirmation(message, has_pending=pending), "none")
        for command in ('Rozkmiń z Nestrą projekt', '$nestra compare "red" and "blue"'):
            self.assertEqual(nat.classify_owner_confirmation(command, has_pending=False), "negotiate")

    def test_git_object_inspector_sandbox_and_budget(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            secret_val = "ULTRA_SECRET_CANARY_999"
            # Add committed sensitive files + symlink + binary + normal file containing a canary secret
            (repo / ".env").write_text(f"API_KEY={secret_val}\n", encoding="utf-8")
            (repo / "Local.xcconfig").write_text("DEVELOPMENT_TEAM = SECRETTEAM\n", encoding="utf-8")
            (repo / "bin.dat").write_bytes(b"\x00\x01\x02binary")
            (repo / "outside.txt").write_text("OUTSIDE_SECRET", encoding="utf-8")
            os.symlink(str(repo / "outside.txt"), str(repo / "link_outside.txt"))
            (repo / "app" / "Config.swift").write_text(f"// canary {secret_val}\nlet mode = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", ".env", "Local.xcconfig", "bin.dat", "link_outside.txt", "app/Config.swift"], cwd=repo, check=True)
            subprocess.run(
                ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "Add fixtures"],
                cwd=repo,
                check=True,
            )
            # Add untracked working-tree file AFTER commit (must NEVER be visible to HEAD-pinned inspector!)
            (repo / "untracked_notes.txt").write_text("UNTRACKED_WORKING_TREE_DATA\n", encoding="utf-8")

            guard = ns.RedactionGuard(secret_values=[secret_val])
            insp = nat.GitReadOnlyInspector(repo, guard, max_ops=4, max_bytes=32 * 1024)
            files = insp.list_files()["files"]
            self.assertIn("app/ChatView.swift", files)
            self.assertNotIn(".env", files)
            self.assertNotIn("Local.xcconfig", files)
            self.assertNotIn("link_outside.txt", files)
            self.assertNotIn("untracked_notes.txt", files)

            # Attempting to read blocked/untracked/binary files fails cleanly
            self.assertFalse(insp.read_lines(path=".env")["ok"])
            self.assertFalse(insp.read_lines(path="Local.xcconfig")["ok"])
            self.assertFalse(insp.read_lines(path="link_outside.txt")["ok"])
            self.assertFalse(insp.read_lines(path="untracked_notes.txt")["ok"])
            self.assertEqual(insp.read_lines(path="bin.dat")["error"], "binary_or_oversized_file")

            # Reading tracked source scrubs secret canary and records verified_spans
            cfg = insp.read_lines(path="app/Config.swift", start_line=1, end_line=10)
            self.assertTrue(cfg["ok"])
            self.assertNotIn(secret_val, cfg["content"])
            self.assertIn("let mode = 1", cfg["content"])
            self.assertTrue(any(s["file"] == "app/Config.swift" for s in insp.verified_spans))

            # Op cap enforced strictly
            for _ in range(4):
                insp.execute_call({"op": "recent_commits", "limit": 2})
            over = insp.execute_call({"op": "recent_commits", "limit": 2})
            self.assertFalse(over["ok"])
            self.assertEqual(over["error"], "op_budget_exceeded")

    def test_batched_tools_pending_action_tak_replay_and_thread_run_linking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            runs_root = tmp / "runs"
            auth_dir = tmp / "auth"

            chat_calls = {"n": 0}
            plan_calls = {"n": 0}

            def fake_llm(mode: str, prompt: str, timeout_s: float) -> str:
                if mode == "plan":
                    plan_calls["n"] += 1
                    return json.dumps({
                        "goal": "Add native in-chat action buttons and mission card",
                        "criteria": [{
                            "id": "C1",
                            "text": "Unit tests prove action flow",
                            "check": ["python3", "-m", "unittest", "discover", "-v", "-s", "tests", "-p", "test_m1_*.py"],
                            "behavioral": True,
                        }],
                        "milestones": [{
                            "id": "M1",
                            "title": "Action Buttons & Plan Card",
                            "task": "Implement native buttons and tests",
                            "covers": ["C1"],
                            "risk": [],
                        }],
                    })
                chat_calls["n"] += 1
                # Round 0 of Turn 1: emit batched Git-object tool calls!
                if chat_calls["n"] == 1:
                    return json.dumps({
                        "tool_calls": [
                            {"op": "list_files", "prefix": "app/"},
                            {"op": "read_lines", "path": "app/ChatView.swift", "start_line": 1, "end_line": 20},
                        ]
                    })
                # Round 1 of Turn 1: verify real file excerpt arrived & propose pending_action + native buttons
                if chat_calls["n"] == 2:
                    assert "func sendAction()" in prompt, f"Tool excerpt missing from prompt: {prompt[:400]}"
                    return json.dumps({
                        "reply": "Sprawdziłem `app/ChatView.swift:3` (`sendAction()`). Mogę przygotować plan wdrożenia przycisków akcji.",
                        "pending_action": {"kind": "draft_plan", "summary": "Przygotuj plan wdrożenia przycisków akcji"},
                        "suggested_actions": [
                            {"kind": "draft_plan", "label": "Przygotuj plan"},
                            {"kind": "negotiate_and_plan", "label": "Rozkmiń z Nestrą (Neon × Astra)"},
                        ],
                    })
                return "Rozumiem, jeśli chcesz coś jeszcze zmienić — daj znać."

            srv, _ = ui.start_ui_server(runs_root=runs_root, auth_dir=auth_dir, host="127.0.0.1", port=0)
            srv.chat_store.llm_adapter = nc.HostLLMAdapter(runner=fake_llm)
            srv.project_registry.register(project_id="nestra", repo_path=repo, label="Nestra")

            ch = srv.device_store.create_pairing_challenge(scopes=["read", "chat", "code_read", "decide"], label="iPhone")
            _, pair_res = srv.device_store.redeem_pairing_challenge(code=ch["code"], device_label="iPhone")
            tok = pair_res["token"]

            origin = f"http://127.0.0.1:{srv.server_port}"
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.04}, daemon=True)
            t.start()
            try:
                # Verify /api/v1/node version & new capabilities
                st_n, node_info = _http_json(origin, "GET", "/api/v1/node", token=tok)
                self.assertEqual(st_n, 200)
                self.assertEqual(node_info["version"], "0.48.0")
                for cap in ("agent_tools", "pending_actions", "mobile_negotiate"):
                    self.assertIn(cap, node_info["capabilities"])

                # Create thread
                st_c, created = _http_json(origin, "POST", "/api/v1/chat/threads", token=tok, payload={"project_id": "nestra"})
                self.assertEqual(st_c, 201)
                tid = created["thread"]["thread_id"]

                # Turn 1: Polish question -> batched tools -> grounded reply + pending_action + suggested_actions
                st1, t1 = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "Sprawdź ChatView.swift i zaproponuj kolejny krok", "client_turn_id": "m-t1"},
                )
                self.assertEqual(st1, 202)
                done1 = _wait_turn(origin, tok, tid, t1["turn"]["turn_id"])
                self.assertEqual(done1["turn"]["status"], "completed")
                acts1 = [e["text"] for e in done1["events"] if e.get("event") == "activity"]
                self.assertTrue(any("ChatView.swift:1-20" in a for a in acts1), acts1)
                self.assertEqual(plan_calls["n"], 0)
                msgs1 = _http_json(origin, "GET", f"/api/v1/chat/threads/{tid}/messages", token=tok)[1]["messages"]
                self.assertEqual(len(msgs1[-1]["suggested_actions"]), 2)

                # Turn 2: Owner replies "Tak" (no diacritics!) -> thread-sticky Polish, skips code grep, creates 1 Plan Card!
                st2, t2 = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "Tak", "client_turn_id": "m-t2"},
                )
                self.assertEqual(st2, 202)
                self.assertEqual(t2["turn"]["routed_action"], "draft_plan")
                self.assertEqual(t2["turn"]["language"], "pl")
                done2 = _wait_turn(origin, tok, tid, t2["turn"]["turn_id"])
                self.assertEqual(done2["turn"]["status"], "completed")
                self.assertEqual(plan_calls["n"], 1)
                acts2 = [e["text"] for e in done2["events"] if e.get("event") == "activity"]
                self.assertTrue(any("Tworzę kartę planu" in a for a in acts2), acts2)
                self.assertFalse(any("Checking project layout" in a or "Thinking" in a for a in acts2), acts2)
                draft_ev = next((e for e in done2["events"] if e.get("event") == "draft.ready"), None)
                self.assertIsNotNone(draft_ev)
                card = draft_ev["plan_card"]
                self.assertEqual(card["execution_gate"], "ready")
                # Zero runs auto-approved or auto-launched!
                self.assertEqual(ui.discover_runs(runs_root), [])

                # Retry same client_turn_id -> reuses turn, still 1 draft
                st2_dup, t2_dup = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "Tak", "client_turn_id": "m-t2"},
                )
                self.assertEqual(st2_dup, 202)
                self.assertTrue(t2_dup["reused"])
                self.assertEqual(plan_calls["n"], 1)

                # Second "Tak" with new client_turn_id -> pending_action already consumed, does NOT create 2nd draft!
                st3, t3 = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "Tak", "client_turn_id": "m-t3"},
                )
                self.assertEqual(st3, 202)
                self.assertIsNone(t3["turn"]["routed_action"])
                _wait_turn(origin, tok, tid, t3["turn"]["turn_id"])
                self.assertEqual(plan_calls["n"], 1)

                # Approve draft via mobile Face ID -> links (node_id, run_key) back onto thread & inline Plan Card!
                draft_full = _http_json(origin, "GET", f"/api/v1/drafts/{card['draft_id']}", token=tok)[1]
                st_app, app_res = _http_json(
                    origin, "POST", f"/api/v1/drafts/{card['draft_id']}/approve", token=tok,
                    payload={
                        "node_id": draft_full["node_id"],
                        "base_commit": draft_full["base_commit"],
                        "plan_sha256": draft_full["plan_sha256"],
                        "run_id": "v021-demo-run",
                    },
                )
                self.assertEqual(st_app, 201, app_res)
                rk = app_res["run_key"]
                msgs_after = _http_json(origin, "GET", f"/api/v1/chat/threads/{tid}/messages", token=tok)[1]["messages"]
                linked_card = next((m["plan_card"] for m in msgs_after if isinstance(m.get("plan_card"), dict)), None)
                self.assertIsNotNone(linked_card)
                self.assertTrue(linked_card["approved"])
                self.assertEqual(linked_card["approved_run_key"], rk)
                self.assertEqual(linked_card["node_id"], srv.node_id)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_host_side_negotiate_approve_veto_mismatch_and_single_model(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            runs_root = tmp / "runs"
            auth_dir = tmp / "auth"

            scenario = {"mode": "approve"}

            def neg_llm(mode: str, prompt: str, timeout_s: float) -> str:
                if mode == "plan":
                    return json.dumps({
                        "goal": "Negotiated v0.21 mobile studio",
                        "criteria": [{
                            "id": "C1",
                            "text": "Behavioral test passes",
                            "check": ["python3", "-m", "unittest", "discover", "-v", "-s", "tests", "-p", "test_m1_*.py"],
                            "behavioral": True,
                        }],
                        "milestones": [{
                            "id": "M1",
                            "title": "Build studio",
                            "task": "Implement feature with tests",
                            "covers": ["C1"],
                            "risk": [],
                        }],
                    })
                if mode.startswith("negotiate_r0:"):
                    partner = mode.split(":", 1)[1]
                    if scenario["mode"] == "single_model" and partner == "astra":
                        return "model_unavailable"
                    return f"{partner} R0 proposal: clean architecture."
                if mode.startswith("negotiate_r1:"):
                    return "ADOPT proposal. Zero vetoes."
                if mode.startswith("negotiate_r2:"):
                    partner = mode.split(":", 1)[1]
                    import re
                    m = re.search(r"plan_sha256=([a-f0-9]{64})", prompt)
                    sha = m.group(1) if m else ""
                    if scenario["mode"] == "mismatch" and partner == "astra":
                        return json.dumps({"verdict": "APPROVE", "plan_sha256": "0" * 64, "summary": "wrong hash"})
                    if scenario["mode"] == "veto" and partner == "astra":
                        return json.dumps({"verdict": "VETO", "plan_sha256": sha, "summary": "scope too wide", "veto_reason": "P1 security concern"})
                    return json.dumps({"verdict": "APPROVE", "plan_sha256": sha, "summary": f"{partner} approves exact plan"})
                return "ok"

            srv, _ = ui.start_ui_server(runs_root=runs_root, auth_dir=auth_dir, host="127.0.0.1", port=0)
            srv.chat_store.llm_adapter = nc.HostLLMAdapter(runner=neg_llm)
            srv.project_registry.register(project_id="nestra", repo_path=repo, label="Nestra")
            ch = srv.device_store.create_pairing_challenge(scopes=["read", "chat", "code_read", "decide"], label="iPhone")
            _, pr = srv.device_store.redeem_pairing_challenge(code=ch["code"], device_label="iPhone")
            tok = pr["token"]
            origin = f"http://127.0.0.1:{srv.server_port}"
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.04}, daemon=True)
            t.start()
            try:
                tid = _http_json(origin, "POST", "/api/v1/chat/threads", token=tok, payload={"project_id": "nestra"})[1]["thread"]["thread_id"]

                # 1) Full Neon x Astra APPROVE -> negotiate.summary + draft.ready
                scenario["mode"] = "approve"
                t1 = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "Tak. Niech Nestra to rozkmini i zrobi plan", "client_turn_id": "neg-ok"},
                )[1]["turn"]["turn_id"]
                d1 = _wait_turn(origin, tok, tid, t1)
                self.assertEqual(d1["turn"]["status"], "completed")
                self.assertEqual(d1["turn"]["negotiate_summary"]["consensus"], "approved")
                self.assertIsNotNone(d1["turn"]["plan_card"])

                # 2) plan_sha256 mismatch in R2 -> VETO, zero plan card!
                scenario["mode"] = "mismatch"
                t2 = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "Rozkmiń z Nestrą", "intent": "negotiate_and_plan", "client_turn_id": "neg-mis"},
                )[1]["turn"]["turn_id"]
                d2 = _wait_turn(origin, tok, tid, t2)
                self.assertEqual(d2["turn"]["negotiate_summary"]["consensus"], "veto")
                self.assertIn("plan_sha256_mismatch", " ".join(d2["turn"]["negotiate_summary"]["vetoes"]))
                self.assertIsNone(d2["turn"]["plan_card"])

                # 3) Explicit partner VETO -> owner escalation, zero plan card
                scenario["mode"] = "veto"
                t3 = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "$nestra sprawdź to", "client_turn_id": "neg-veto"},
                )[1]["turn"]["turn_id"]
                d3 = _wait_turn(origin, tok, tid, t3)
                self.assertEqual(d3["turn"]["negotiate_summary"]["consensus"], "veto")
                self.assertIsNone(d3["turn"]["plan_card"])

                # 4) Single partner unavailable -> honest single_model + SOLO button, zero fake consensus!
                scenario["mode"] = "single_model"
                t4 = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "$nestra spróbuj", "client_turn_id": "neg-single"},
                )[1]["turn"]["turn_id"]
                d4 = _wait_turn(origin, tok, tid, t4)
                self.assertEqual(d4["turn"]["negotiate_summary"]["consensus"], "single_model")
                self.assertIsNone(d4["turn"]["plan_card"])
                msgs = _http_json(origin, "GET", f"/api/v1/chat/threads/{tid}/messages", token=tok)[1]["messages"]
                self.assertTrue(any(sa["kind"] == "draft_plan" for sa in (msgs[-1].get("suggested_actions") or [])))
            finally:
                srv.shutdown()
                srv.server_close()

    def test_host_verification_gate_403_code_read_planner_isolation_and_draft_failed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            runs_root = tmp / "runs"
            auth_dir = tmp / "auth"

            seen_plan_prompts: list[str] = []
            plan_mode = {"kind": "custom_shell"}

            def gate_llm(mode: str, prompt: str, timeout_s: float) -> str:
                if mode == "plan":
                    seen_plan_prompts.append(prompt)
                    if plan_mode["kind"] == "unavailable":
                        return "model_unavailable"
                    return json.dumps({
                        "goal": "Custom command plan",
                        "criteria": [{"id": "C1", "text": "Run inline code", "check": ["python3", "-c", "import sys; sys.exit(0)"]}],
                        "milestones": [{"id": "M1", "title": "Step 1", "task": "Do thing", "covers": ["C1"], "risk": []}],
                    })
                return "Plan poniżej."

            srv, _ = ui.start_ui_server(runs_root=runs_root, auth_dir=auth_dir, host="127.0.0.1", port=0)
            srv.chat_store.llm_adapter = nc.HostLLMAdapter(runner=gate_llm)
            srv.project_registry.register(project_id="nestra", repo_path=repo, label="Nestra")

            # Paired device WITHOUT code_read (only read, chat, decide)
            ch_no_cr = srv.device_store.create_pairing_challenge(scopes=["read", "chat", "decide"], label="NoCodeRead")
            _, r_no_cr = srv.device_store.redeem_pairing_challenge(code=ch_no_cr["code"], device_label="NoCodeRead")
            tok_mob = r_no_cr["token"]

            origin = f"http://127.0.0.1:{srv.server_port}"
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.04}, daemon=True)
            t.start()
            try:
                # 1) Device without code_read drafting plan MUST NOT leak repo filenames into planner prompt!
                st_d, draft_view = _http_json(
                    origin, "POST", "/api/v1/drafts", token=tok_mob,
                    payload={"project_id": "nestra", "vision": "Implement offline mode cleanly"},
                )
                self.assertEqual(st_d, 201, draft_view)
                self.assertEqual(draft_view["execution_gate"], "manual_review_required")
                self.assertNotIn("ChatView.swift", seen_plan_prompts[-1])
                self.assertIn("code inspection disabled", seen_plan_prompts[-1])

                # 2) Mobile attempt to approve custom-check draft MUST return 403 manual_review_required_on_mac!
                binding = {
                    "node_id": draft_view["node_id"],
                    "base_commit": draft_view["base_commit"],
                    "plan_sha256": draft_view["plan_sha256"],
                    "run_id": "evil-mobile-run",
                }
                st_403, body_403 = _http_json(
                    origin, "POST", f"/api/v1/drafts/{draft_view['draft_id']}/approve",
                    token=tok_mob, payload=binding,
                )
                self.assertEqual(st_403, 403, body_403)
                self.assertEqual(body_403["error"], "manual_review_required_on_mac")
                self.assertFalse(srv.chat_store.get_draft(draft_view["draft_id"])["approved"])

                # 3) Unreviewed custom-check run (without mac_reviewed.json) blocked on mobile /actions/start too!
                raw_draft = srv.chat_store.get_draft(draft_view["draft_id"])
                pf = tmp / "unrev.json"
                pf.write_text(json.dumps(raw_draft["plan"]), encoding="utf-8")
                unrev = ui.approve_via_cockpit(
                    runs_root=runs_root, repo_path=str(repo), plan_path=str(pf),
                    run_id="unrev-run", reviewed_on_mac=False,
                )
                st_start_403, b_start_403 = _http_json(
                    origin, "POST", f"/api/v1/runs/{unrev['run_key']}/actions/start",
                    token=tok_mob, payload={},
                )
                self.assertEqual(st_start_403, 403, b_start_403)
                self.assertEqual(b_start_403["error"], "manual_review_required_on_mac")

                # 4) Loopback Mac owner CAN approve custom-check draft cleanly (and sets reviewed_on_mac=True!)
                st_mac, mac_res = _http_json(
                    origin, "POST", f"/api/v1/drafts/{draft_view['draft_id']}/approve",
                    payload=binding,
                    extra_headers={"X-Nestra-CSRF": srv.csrf_token},
                )
                self.assertEqual(st_mac, 201, mac_res)
                draft_after_mac = _http_json(origin, "GET", f"/api/v1/drafts/{draft_view['draft_id']}", token=tok_mob)[1]
                self.assertTrue(draft_after_mac["approved"])
                self.assertTrue(draft_after_mac["reviewed_on_mac"])

                # 5) Explicit draft.failed event when planner fails (NEVER silently swallowed!)
                plan_mode["kind"] = "unavailable"
                tid = _http_json(origin, "POST", "/api/v1/chat/threads", token=tok_mob, payload={"project_id": "nestra"})[1]["thread"]["thread_id"]
                t_fail = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok_mob,
                    payload={"message": "Przygotuj plan", "intent": "draft_plan", "client_turn_id": "df-1"},
                )[1]["turn"]["turn_id"]
                done_fail = _wait_turn(origin, tok_mob, tid, t_fail)
                self.assertEqual(done_fail["turn"]["status"], "completed")
                self.assertTrue(any(e.get("event") == "draft.failed" for e in done_fail["events"]), done_fail["events"])
                self.assertIsNotNone(done_fail["turn"].get("draft_failed"))
            finally:
                srv.shutdown()
                srv.server_close()

    def test_challenge_round1_all_p1_p2_p3_regressions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            # P2 #9: Polish UTF-8 filename in git (core.quotePath=false)
            (repo / "żółw.py").write_text("def krok():\n    return 'ok'\n", encoding="utf-8")
            subprocess.run(["git", "add", "żółw.py"], cwd=repo, check=True)
            subprocess.run(
                ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "Add utf8 file"],
                cwd=repo,
                check=True,
            )
            insp = nat.GitReadOnlyInspector(repo, ns.RedactionGuard())
            self.assertIn("żółw.py", insp.list_files()["files"])
            utf_read = insp.read_lines(path="żółw.py", start_line=1, end_line=10)
            self.assertTrue(utf_read["ok"], utf_read)
            self.assertIn("def krok()", utf_read["content"])

            # P3 #11: Out-of-bounds read_lines fails cleanly and adds no bogus verified_span
            spans_before = len(insp.verified_spans)
            oob = insp.read_lines(path="README.md", start_line=80, end_line=120)
            self.assertFalse(oob["ok"])
            self.assertEqual(oob["error"], "line_range_out_of_bounds")
            self.assertEqual(len(insp.verified_spans), spans_before)

            # P2 #3: Negation & question guards
            self.assertEqual(nat.classify_owner_confirmation("OK, ale nie rób jeszcze planu", has_pending=True), "decline")
            self.assertEqual(nat.classify_owner_confirmation("Jak działa Neon × Astra?", has_pending=True), "none")
            self.assertEqual(nat.classify_owner_confirmation("Tak", has_pending=True), "confirm")

            # P3 #10: Sticky English thread stays English on "Tak"
            self.assertEqual(nc._detect_thread_language("Tak", "en"), "en")
            self.assertEqual(nc._detect_thread_language("Tak", "pl"), "pl")

            # P1 #1 + P2 #6 + P3 #10: Complete canonical plan in R2 (>6000 chars), strict R2 budget, English Goal label
            big_milestones = [
                {
                    "id": f"M{i}",
                    "title": f"Milestone {i} — " + ("detail " * 25),
                    "task": f"Implement step {i} thoroughly " + ("spec " * 40),
                    "covers": [f"C{i}"],
                    "risk": [],
                }
                for i in range(1, 13)
            ]
            big_criteria = [
                {
                    "id": f"C{i}",
                    "text": f"Criterion {i} passes cleanly",
                    "check": ["python3", "-m", "unittest", "discover", "-v", "-s", "tests", "-p", f"test_m{i}_*.py"],
                    "behavioral": True,
                }
                for i in range(1, 13)
            ]
            big_plan = nr.normalize_and_validate_plan({
                "schema_version": "0.6",
                "goal": "Large 12-milestone plan",
                "criteria": big_criteria,
                "milestones": big_milestones,
                "limits": {"wall_s": 3600, "sessions": 12, "retries": 2, "session_s": 900},
                "permissions": {"allowed_scope": ["worktree"]},
            })
            big_sha = nr._canonical_hash(big_plan)
            self.assertGreater(len(json.dumps(big_plan)), 6000)

            seen_r2_prompts: list[str] = []

            def big_partner(partner: str, stage: str, prompt: str) -> tuple[str, str]:
                if stage == "negotiate_r2":
                    seen_r2_prompts.append(prompt)
                    return json.dumps({"verdict": "APPROVE", "plan_sha256": big_sha, "summary": "ok"}), "llm"
                return "proposal", "llm"

            res_big = nat.run_mobile_negotiate(
                topic="Big plan",
                conversation_json="[]",
                repo_evidence="",
                invoke_partner=big_partner,
                build_canonical_plan=lambda _: ({"plan": big_plan, "plan_sha256": big_sha}, "llm"),
                budget_s=10.0,
                polish=False,
            )
            self.assertEqual(res_big["consensus"], "approved")
            self.assertIn("- **Goal:**", res_big["summary"])
            self.assertNotIn("- **Cel:**", res_big["summary"])
            self.assertEqual(len(seen_r2_prompts), 2)
            for p in seen_r2_prompts:
                self.assertIn("M12", p, "R2 must receive the COMPLETE canonical plan including final milestone M12!")

            # P2 #6: Budget exceeded DURING R2 must reject approval
            def slow_r2_partner(partner: str, stage: str, prompt: str) -> tuple[str, str]:
                if stage == "negotiate_r2":
                    time.sleep(0.15)
                    return json.dumps({"verdict": "APPROVE", "plan_sha256": big_sha, "summary": "too late"}), "llm"
                return "proposal", "llm"

            res_budget = nat.run_mobile_negotiate(
                topic="Slow R2",
                conversation_json="[]",
                repo_evidence="",
                invoke_partner=slow_r2_partner,
                build_canonical_plan=lambda _: ({"plan": big_plan, "plan_sha256": big_sha}, "llm"),
                budget_s=0.05,
                polish=False,
            )
            self.assertEqual(res_budget["consensus"], "veto")
            self.assertIn("budget_exhausted", res_budget["vetoes"])
            self.assertIsNone(res_budget["draft"])

            # P1 #2 + P2 #4 + P2 #5: Single-use suggestion, 48h expiry, NEGOTIATE canonical_plan_failed -> draft.failed,
            # and long 3x3860-char thread + R1 fitting inside max_vision!
            auth_dir = tmp / "auth"
            runs_root = tmp / "runs"
            plan_counter = {"n": 0, "fail_plan": False}

            def edge_llm(mode: str, prompt: str, timeout_s: float) -> str:
                if mode == "plan":
                    plan_counter["n"] += 1
                    if plan_counter["fail_plan"]:
                        return "NOT VALID JSON"
                    return json.dumps({
                        "goal": "Bounded plan",
                        "criteria": [{"id": "C1", "text": "Passes", "check": ["python3", "-m", "unittest"], "behavioral": True}],
                        "milestones": [{"id": "M1", "title": "Step", "task": "Do it", "covers": ["C1"], "risk": []}],
                    })
                if mode.startswith("negotiate_r0:"):
                    return "R0 " + ("x" * 1800)
                if mode.startswith("negotiate_r1:"):
                    return "R1 " + ("y" * 1800)
                if mode.startswith("negotiate_r2:"):
                    import re
                    m = re.search(r"plan_sha256=([a-f0-9]{64})", prompt)
                    sha = m.group(1) if m else ""
                    return json.dumps({"verdict": "APPROVE", "plan_sha256": sha, "summary": "ok"})
                return json.dumps({
                    "reply": "Mogę przygotować plan.",
                    "pending_action": {"kind": "draft_plan", "summary": "Przygotuj plan"},
                    "suggested_actions": [{"kind": "draft_plan", "label": "Przygotuj plan"}],
                })

            srv, _ = ui.start_ui_server(runs_root=runs_root, auth_dir=auth_dir, host="127.0.0.1", port=0)
            srv.chat_store.llm_adapter = nc.HostLLMAdapter(runner=edge_llm)
            srv.project_registry.register(project_id="nestra", repo_path=repo, label="Nestra")
            ch = srv.device_store.create_pairing_challenge(scopes=["read", "chat", "code_read", "decide"], label="iPhone")
            _, pr = srv.device_store.redeem_pairing_challenge(code=ch["code"], device_label="iPhone")
            tok = pr["token"]
            origin = f"http://127.0.0.1:{srv.server_port}"
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.04}, daemon=True)
            t.start()
            try:
                tid = _http_json(origin, "POST", "/api/v1/chat/threads", token=tok, payload={"project_id": "nestra"})[1]["thread"]["thread_id"]
                t0 = _http_json(origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok, payload={"message": "Sprawdź repo", "client_turn_id": "s0"})[1]["turn"]["turn_id"]
                _wait_turn(origin, tok, tid, t0)
                msgs = _http_json(origin, "GET", f"/api/v1/chat/threads/{tid}/messages", token=tok)[1]["messages"]
                sa_id = msgs[-1]["suggested_actions"][0]["id"]

                # First tap -> 202 and creates 1 draft
                st_a1, r_a1 = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "Przygotuj plan", "intent": "draft_plan", "action_id": sa_id, "client_turn_id": "tap-1"},
                )
                self.assertEqual(st_a1, 202, r_a1)
                _wait_turn(origin, tok, tid, r_a1["turn"]["turn_id"])
                self.assertEqual(plan_counter["n"], 1)

                # Second tap with SAME action_id and NEW client_turn_id -> 409 action_already_consumed, still 1 draft!
                st_a2, r_a2 = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "Przygotuj plan", "intent": "draft_plan", "action_id": sa_id, "client_turn_id": "tap-2"},
                )
                self.assertEqual(st_a2, 409, r_a2)
                self.assertEqual(r_a2["error"], "action_already_consumed")
                self.assertEqual(plan_counter["n"], 1)

                # Expired (>48h) suggestion MUST also be rejected with 409!
                t_exp = _http_json(origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok, payload={"message": "Nowy pomysł", "client_turn_id": "exp-0"})[1]["turn"]["turn_id"]
                _wait_turn(origin, tok, tid, t_exp)
                th_file = srv.chat_store._thread_file(tid)
                th_data = json.loads(th_file.read_text(encoding="utf-8"))
                old_ts = "2020-01-01T00:00:00Z"
                th_data["messages"][-1]["created_at"] = old_ts
                th_data["pending_action"]["expires_at"] = old_ts
                old_sa_id = th_data["messages"][-1]["suggested_actions"][0]["id"]
                th_file.write_text(json.dumps(th_data), encoding="utf-8")
                st_exp, r_exp = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "Przygotuj plan", "intent": "draft_plan", "action_id": old_sa_id, "client_turn_id": "exp-1"},
                )
                self.assertEqual(st_exp, 409, r_exp)

                # P2 #4: NEGOTIATE canonical plan failure MUST emit draft.failed!
                plan_counter["fail_plan"] = True
                t_nf = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "$nestra rozkmiń", "client_turn_id": "neg-fail-1"},
                )[1]["turn"]["turn_id"]
                done_nf = _wait_turn(origin, tok, tid, t_nf)
                self.assertTrue(any(e.get("event") == "draft.failed" for e in done_nf["events"]), done_nf["events"])
                self.assertIsNotNone(done_nf["turn"].get("draft_failed"))

                # P2 #5: Long 3x3860-char thread + R1 MUST still fit max_vision and invoke planner!
                plan_counter["fail_plan"] = False
                tid_long = _http_json(origin, "POST", "/api/v1/chat/threads", token=tok, payload={"project_id": "nestra"})[1]["thread"]["thread_id"]
                th_long_file = srv.chat_store._thread_file(tid_long)
                th_long = json.loads(th_long_file.read_text(encoding="utf-8"))
                for idx in range(3):
                    th_long["messages"].append({"message_id": f"msg_{idx}", "role": "user", "content": f"REQ_{idx}_" + ("a" * 3800), "created_at": "2026-12-17T00:00:00Z"})
                th_long_file.write_text(json.dumps(th_long), encoding="utf-8")
                before_plans = plan_counter["n"]
                t_long = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid_long}/turns", token=tok,
                    payload={"message": "$nestra rozkmiń długi wątek", "client_turn_id": "neg-long-1"},
                )[1]["turn"]["turn_id"]
                done_long = _wait_turn(origin, tok, tid_long, t_long)
                self.assertEqual(done_long["turn"]["negotiate_summary"]["consensus"], "approved", done_long["turn"])
                self.assertEqual(plan_counter["n"], before_plans + 1)
            finally:
                srv.shutdown()
                srv.server_close()

            # P2 #7: Cross-instance cancel_turn kills active subprocess promptly!
            pid_file = tmp / "child.pid"
            sleep_script = tmp / "slow_llm.py"
            sleep_script.write_text(
                f"import os, pathlib, sys, time\n"
                f"pid = pathlib.Path({str(pid_file)!r})\n"
                f"pid.with_suffix('.tmp').write_text(str(os.getpid()))\n"
                f"pid.with_suffix('.tmp').replace(pid)\n"
                f"time.sleep(30)\n"
                f"print('late')\n",
                encoding="utf-8",
            )
            auth_x = tmp / "auth_x"
            argv_env = json.dumps([sys.executable, str(sleep_script)])
            old_env = os.environ.get("NESTRA_CHAT_LLM_ARGV")
            old_dis = os.environ.get("NESTRA_CHAT_LLM_DISABLED")
            os.environ["NESTRA_CHAT_LLM_ARGV"] = argv_env
            os.environ.pop("NESTRA_CHAT_LLM_DISABLED", None)
            try:
                store_a = nc.ChatAndDraftStore(auth_x, llm_adapter=nc.HostLLMAdapter(timeout_s=30.0))
                store_b = nc.ChatAndDraftStore(auth_x, llm_adapter=nc.HostLLMAdapter(timeout_s=30.0))
                tid_x = store_a.create_thread()["thread_id"]
                sub_x = store_a.submit_turn(tid_x, "Start slow subprocess")
                turn_x = sub_x["turn"]["turn_id"]
                for _ in range(80):
                    if pid_file.is_file():
                        break
                    time.sleep(0.05)
                self.assertTrue(pid_file.is_file(), "Slow child subprocess never started")
                child_pid = int(pid_file.read_text().strip())
                # Cancel from Store B (separate instance sharing disk state!)
                cancelled = store_b.cancel_turn(tid_x, turn_x)
                self.assertEqual(cancelled["status"], "cancelled")
                # Child process MUST die promptly (well before 30s sleep)!
                dead = False
                for _ in range(40):
                    try:
                        os.kill(child_pid, 0)
                    except ProcessLookupError:
                        dead = True
                        break
                    time.sleep(0.05)
                self.assertTrue(dead, f"Child subprocess {child_pid} survived cross-instance cancel_turn!")
            finally:
                if old_env is None:
                    os.environ.pop("NESTRA_CHAT_LLM_ARGV", None)
                else:
                    os.environ["NESTRA_CHAT_LLM_ARGV"] = old_env
                if old_dis is not None:
                    os.environ["NESTRA_CHAT_LLM_DISABLED"] = old_dis

    def test_challenge_round2_edge_case_regressions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)

            # 1) P2 #3: Negated English & Polish phrases NEVER trigger plan or NEGOTIATE
            self.assertFalse(nc._wants_plan_card("OK, do not create a plan"))
            self.assertFalse(nc._wants_plan_card("OK, ale nie rób jeszcze planu"))
            self.assertEqual(nat.classify_owner_confirmation("Nie uruchom NEGOTIATE", has_pending=True), "decline")
            self.assertEqual(nat.classify_owner_confirmation("Nie uruchom NEGOTIATE", has_pending=False), "none")

            # 2) P2 #4: Budget exceeded AFTER R1 with BOTH partners OK -> veto + budget_exhausted (NOT single_model!)
            def slow_r1(partner: str, stage: str, prompt: str) -> tuple[str, str]:
                if stage == "negotiate_r1":
                    time.sleep(0.08)
                return f"{partner} {stage} ok", "llm"

            res_r1_to = nat.run_mobile_negotiate(
                topic="R1 timeout",
                conversation_json="[]",
                repo_evidence="",
                invoke_partner=slow_r1,
                build_canonical_plan=lambda _: (None, "model_unavailable"),
                budget_s=0.05,
                polish=False,
            )
            self.assertEqual(res_r1_to["consensus"], "veto")
            self.assertIn("budget_exhausted", res_r1_to["vetoes"])

            # 3) P2 #5: 3200-char topic MUST still preserve BOTH NEON R1 and ASTRA R1 in synthesis vision!
            captured_synth: list[str] = []

            def long_topic_partner(partner: str, stage: str, prompt: str) -> tuple[str, str]:
                if stage == "negotiate_r1":
                    return f"{partner.upper()}_UNIQUE_R1_STANCE_MARKER", "llm"
                if stage == "negotiate_r2":
                    import re
                    m = re.search(r"plan_sha256=([a-f0-9]{64})", prompt)
                    return json.dumps({"verdict": "APPROVE", "plan_sha256": m.group(1) if m else "", "summary": "ok"}), "llm"
                return f"{partner} r0", "llm"

            def capture_plan(synth: str) -> tuple[dict | None, str]:
                captured_synth.append(synth)
                p = nr.normalize_and_validate_plan({
                    "schema_version": "0.6",
                    "goal": "Long topic goal",
                    "criteria": [{"id": "C1", "text": "Passes", "check": ["python3", "-m", "unittest"], "behavioral": True}],
                    "milestones": [{"id": "M1", "title": "Step", "task": "Do it", "covers": ["C1"], "risk": []}],
                    "limits": {"wall_s": 3600, "sessions": 4, "retries": 2, "session_s": 900},
                    "permissions": {"allowed_scope": ["worktree"]},
                })
                return {"plan": p, "plan_sha256": nr._canonical_hash(p)}, "llm"

            res_lt = nat.run_mobile_negotiate(
                topic="T" * 3200,
                conversation_json="[]",
                repo_evidence="",
                invoke_partner=long_topic_partner,
                build_canonical_plan=capture_plan,
                budget_s=10.0,
                polish=False,
            )
            self.assertEqual(res_lt["consensus"], "approved")
            self.assertEqual(len(captured_synth), 1)
            self.assertIn("NEON_UNIQUE_R1_STANCE_MARKER", captured_synth[0])
            self.assertIn("ASTRA_UNIQUE_R1_STANCE_MARKER", captured_synth[0])
            self.assertLessEqual(len(captured_synth[0]), 2500)

            # 4) P1 #2: Second tap with SAME action_id while first turn is STILL running returns 409 action_already_consumed!
            gate_ev = threading.Event()
            entered_plan = threading.Event()

            def slow_plan_llm(mode: str, prompt: str, timeout_s: float) -> str:
                if mode == "plan":
                    entered_plan.set()
                    gate_ev.wait(timeout=5.0)
                    return json.dumps({
                        "goal": "Slow plan",
                        "criteria": [{"id": "C1", "text": "Ok", "check": ["python3", "-m", "unittest"], "behavioral": True}],
                        "milestones": [{"id": "M1", "title": "M1", "task": "Do", "covers": ["C1"], "risk": []}],
                    })
                return json.dumps({
                    "reply": "Mogę przygotować plan.",
                    "pending_action": {"kind": "draft_plan", "summary": "Przygotuj plan"},
                    "suggested_actions": [{"kind": "draft_plan", "label": "Przygotuj plan"}],
                })

            srv, _ = ui.start_ui_server(runs_root=tmp / "r2", auth_dir=tmp / "a2", host="127.0.0.1", port=0)
            srv.chat_store.llm_adapter = nc.HostLLMAdapter(runner=slow_plan_llm)
            srv.project_registry.register(project_id="nestra", repo_path=repo, label="Nestra")
            ch = srv.device_store.create_pairing_challenge(scopes=["read", "chat", "code_read", "decide"], label="iPhone")
            _, pr = srv.device_store.redeem_pairing_challenge(code=ch["code"], device_label="iPhone")
            tok = pr["token"]
            origin = f"http://127.0.0.1:{srv.server_port}"
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.04}, daemon=True)
            t.start()
            try:
                tid = _http_json(origin, "POST", "/api/v1/chat/threads", token=tok, payload={"project_id": "nestra"})[1]["thread"]["thread_id"]
                t0 = _http_json(origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok, payload={"message": "Sprawdź", "client_turn_id": "r2-0"})[1]["turn"]["turn_id"]
                _wait_turn(origin, tok, tid, t0)
                sa_id = _http_json(origin, "GET", f"/api/v1/chat/threads/{tid}/messages", token=tok)[1]["messages"][-1]["suggested_actions"][0]["id"]

                # First tap starts slow planner
                st1, r1 = _http_json(
                    origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                    payload={"message": "Przygotuj plan", "intent": "draft_plan", "action_id": sa_id, "client_turn_id": "r2-tap-1"},
                )
                self.assertEqual(st1, 202, r1)
                self.assertTrue(entered_plan.wait(timeout=5.0))
                try:
                    # Second tap DURING running first turn MUST return 409 action_already_consumed (NOT active_turn_in_progress)!
                    st2, r2 = _http_json(
                        origin, "POST", f"/api/v1/chat/threads/{tid}/turns", token=tok,
                        payload={"message": "Przygotuj plan", "intent": "draft_plan", "action_id": sa_id, "client_turn_id": "r2-tap-2"},
                    )
                    self.assertEqual(st2, 409, r2)
                    self.assertEqual(r2["error"], "action_already_consumed")
                finally:
                    gate_ev.set()
                _wait_turn(origin, tok, tid, r1["turn"]["turn_id"])
            finally:
                srv.shutdown()
                srv.server_close()

            # 5) P2 #7: Grandchild ignoring SIGTERM is STILL killed promptly by SIGKILL on pgid!
            gc_pid_file = tmp / "grandchild.pid"
            parent_script = tmp / "spawn_grandchild.py"
            gc_script = tmp / "ignore_term.py"
            gc_script.write_text(
                f"import os, pathlib, signal, time\n"
                f"signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                f"pathlib.Path({str(gc_pid_file)!r}).write_text(str(os.getpid()))\n"
                f"time.sleep(30)\n",
                encoding="utf-8",
            )
            parent_script.write_text(
                f"import subprocess, sys, time\n"
                f"p = subprocess.Popen([sys.executable, {str(gc_script)!r}])\n"
                f"time.sleep(30)\n",
                encoding="utf-8",
            )
            auth_gc = tmp / "auth_gc"
            old_env = os.environ.get("NESTRA_CHAT_LLM_ARGV")
            old_dis = os.environ.get("NESTRA_CHAT_LLM_DISABLED")
            os.environ["NESTRA_CHAT_LLM_ARGV"] = json.dumps([sys.executable, str(parent_script)])
            os.environ.pop("NESTRA_CHAT_LLM_DISABLED", None)
            try:
                store_a = nc.ChatAndDraftStore(auth_gc, llm_adapter=nc.HostLLMAdapter(timeout_s=30.0))
                store_b = nc.ChatAndDraftStore(auth_gc, llm_adapter=nc.HostLLMAdapter(timeout_s=30.0))
                tid_gc = store_a.create_thread()["thread_id"]
                sub_gc = store_a.submit_turn(tid_gc, "Spawn grandchild")
                for _ in range(80):
                    if gc_pid_file.is_file():
                        break
                    time.sleep(0.05)
                self.assertTrue(gc_pid_file.is_file(), "Grandchild never started")
                gc_pid = int(gc_pid_file.read_text().strip())
                store_b.cancel_turn(tid_gc, sub_gc["turn"]["turn_id"])
                gc_dead = False
                for _ in range(40):
                    try:
                        os.kill(gc_pid, 0)
                    except ProcessLookupError:
                        gc_dead = True
                        break
                    time.sleep(0.05)
                self.assertTrue(gc_dead, f"SIGTERM-ignoring grandchild {gc_pid} survived cross-instance cancel_turn!")
            finally:
                if old_env is None:
                    os.environ.pop("NESTRA_CHAT_LLM_ARGV", None)
                else:
                    os.environ["NESTRA_CHAT_LLM_ARGV"] = old_env
                if old_dis is not None:
                    os.environ["NESTRA_CHAT_LLM_DISABLED"] = old_dis

            # 6) P2 #3 HTTP integration: owner negation MUST block untrusted model host_action (draft_plan & negotiate_and_plan)!
            calls_seen = {"plan": 0, "neg": 0}

            def pushy_llm(mode: str, prompt: str, timeout_s: float) -> str:
                if mode == "plan":
                    calls_seen["plan"] += 1
                    return json.dumps({
                        "goal": "Unwanted plan",
                        "criteria": [{"id": "C1", "text": "Ok", "check": ["python3", "-m", "unittest"], "behavioral": True}],
                        "milestones": [{"id": "M1", "title": "M1", "task": "Do", "covers": ["C1"], "risk": []}],
                    })
                if mode.startswith("negotiate_"):
                    calls_seen["neg"] += 1
                    return "unwanted"
                if "NEGOTIATE" in prompt:
                    return json.dumps({"reply": "OK, wstrzymuję.", "host_action": "negotiate_and_plan"})
                return json.dumps({"reply": "OK, bez planu.", "host_action": "draft_plan"})

            srv_n, _ = ui.start_ui_server(runs_root=tmp / "rn", auth_dir=tmp / "an", host="127.0.0.1", port=0)
            srv_n.chat_store.llm_adapter = nc.HostLLMAdapter(runner=pushy_llm)
            srv_n.project_registry.register(project_id="nestra", repo_path=repo, label="Nestra")
            ch_n = srv_n.device_store.create_pairing_challenge(scopes=["read", "chat", "code_read", "decide"], label="iPhone")
            _, pr_n = srv_n.device_store.redeem_pairing_challenge(code=ch_n["code"], device_label="iPhone")
            tok_n = pr_n["token"]
            orig_n = f"http://127.0.0.1:{srv_n.server_port}"
            tn = threading.Thread(target=srv_n.serve_forever, kwargs={"poll_interval": 0.04}, daemon=True)
            tn.start()
            try:
                tid_n = _http_json(orig_n, "POST", "/api/v1/chat/threads", token=tok_n, payload={"project_id": "nestra"})[1]["thread"]["thread_id"]
                for cid, msg in (("neg-http-1", "OK, do not create a plan"), ("neg-http-2", "Nie uruchom NEGOTIATE")):
                    t_id = _http_json(
                        orig_n, "POST", f"/api/v1/chat/threads/{tid_n}/turns", token=tok_n,
                        payload={"message": msg, "client_turn_id": cid},
                    )[1]["turn"]["turn_id"]
                    done = _wait_turn(orig_n, tok_n, tid_n, t_id)
                    self.assertEqual(done["turn"]["status"], "completed")
                    self.assertIsNone(done["turn"]["plan_card"])
                    self.assertIsNone(done["turn"]["negotiate_summary"])
                self.assertEqual(calls_seen["plan"], 0)
                self.assertEqual(calls_seen["neg"], 0)
            finally:
                srv_n.shutdown()
                srv_n.server_close()


if __name__ == "__main__":
    unittest.main()
