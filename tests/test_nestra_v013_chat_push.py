"""Nestra v0.13 backend contracts. All model responses and device identities are local fixtures."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

if __package__:
    from .test_nestra_v010 import _init_repo, _raw_http
else:
    from test_nestra_v010 import _init_repo, _raw_http

import nestra_auth as na
import nestra_chat as nc
import nestra_push as np
import nestra_run as nr
import nestra_ui as ui
import run_astra
import run_neon


class ChatAdapter(unittest.TestCase):
    def test_planner_launcher_empty_result_retries_without_tools_or_audit_prompt(self):
        empty = subprocess.CompletedProcess([], 1, stdout="[Neon] ERROR: empty response from agy\n")
        outline = json.dumps({"goal": "Maps", "milestones": [{"id": "M1", "task": "Save tiles"}]})
        ok = subprocess.CompletedProcess([], 0, stdout=f"=== NEON RESPONSE ===\n{outline}\n=== END NEON RESPONSE ===")
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(run_neon, "find_agy_binary", return_value="agy"), \
                mock.patch.object(nr, "_run_bounded_argv", side_effect=[nr.BoundedResult(r.returncode, r.stdout, "", 0, None, False, None) for r in (empty, ok)]) as run:
            plan, status = nc.build_plan_from_vision(vision="Cache offline maps", require_llm=True,
                                                     allow_code_read=False)
        self.assertEqual(status, "llm")
        self.assertEqual(len(run.call_args_list), 2)
        for call in run.call_args_list:
            args = run_neon.parse_args(call.args[0][2:])
            self.assertEqual((args.mode, args.lens), ("read-only", "mobile-plan"))
            preamble = run_neon.build_preamble("Neon", "lead", "SOLO", args.lens)
            self.assertIn("Never use tools", preamble)
            self.assertNotIn("Claim -> Evidence", preamble)
        self.assertTrue(plan["criteria"][0]["behavioral"])
        self.assertEqual(nc.evaluate_plan_execution_gate(plan)["execution_gate"], "ready")

    def test_revision_and_signoff_launchers_use_inline_json_contract(self):
        adapter = nc.HostLLMAdapter()
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(run_neon, "find_agy_binary", return_value="agy"), \
                mock.patch.object(run_astra, "find_codex_binary", return_value="codex"):
            for name, launcher in (("neon", run_neon), ("astra", run_astra)):
                for stage in ("plan_impact", "negotiate_impact", "negotiate_r2"):
                    argv = adapter._resolve_partner_argv(partner=name, mode=stage)
                    args = launcher.parse_args(argv[2:])
                    self.assertEqual((args.mode, args.lens), ("read-only", "mobile-plan"))
                    preamble = launcher.build_preamble(name.title(), "lead", "SOLO", args.lens)
                    self.assertIn("Never use tools", preamble)
                    self.assertNotIn("Claim -> Evidence", preamble)

    def test_builtin_launchers_accept_stdin_and_only_return_the_answer(self):
        for binary, launcher, label in (("agy", run_neon, "NEON"), ("codex", run_astra, "ASTRA")):
            output = f"diagnostics\n=== {label} RESPONSE ===\nmodel text\n=== END {label} RESPONSE ===\n"
            with self.subTest(binary=binary), mock.patch.dict(os.environ, {}, clear=True), \
                    mock.patch.object(run_neon, "find_agy_binary", return_value=binary == "agy"), \
                    mock.patch.object(run_astra, "find_codex_binary", return_value=binary == "codex"), \
                    mock.patch.object(nr, "_run_bounded_argv", return_value=nr.BoundedResult(0, output, "", 0, None, False, None)) as run:
                self.assertEqual(nc.HostLLMAdapter()._invoke_prompt("chat", "test input"), ("model text", "llm"))
                argv = run.call_args.args[0]
                self.assertEqual(Path(argv[1]).name, launcher.__name__ + ".py")
                args = launcher.parse_args(argv[2:])
                self.assertEqual(args.mode, "read-only")
                self.assertEqual(args.task_file, "-")
                self.assertEqual(run.call_args.kwargs["stdin_text"], "test input")

    def test_offline_consult_reports_complete_plain_status_and_never_launches(self):
        snapshot = {"status": "RUNNING", "milestones_done": 0, "milestones_total": 1,
                    "goal": "extraordinary" * 50, "milestones": [{"title": "**Check** the `plan`"}]}
        with mock.patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED="1", NESTRA_CHAT_LLM_ARGV='["custom"]'), \
                mock.patch("subprocess.run") as launch:
            adapter = nc.HostLLMAdapter()
            self.assertIsNone(adapter._resolve_default_argv())
            reply, status = adapter.consult(question="What is the plan?", run_snapshot=snapshot,
                                            changes=None, redactor=nc.ns.RedactionGuard())
            launch.assert_not_called()
        self.assertEqual(status, "model_unavailable")
        self.assertIn("did not respond", reply)
        self.assertIn("0 of 1", reply)
        self.assertIn("Check the plan", reply)
        for marker in ("**", "`", "extraordinary", "RUNNING"):
            self.assertNotIn(marker, reply)

    def test_no_installed_model_or_explicit_failure_cannot_fake_success(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(run_neon, "find_agy_binary", return_value=None), \
                mock.patch.object(run_astra, "find_codex_binary", return_value=None), \
                mock.patch("subprocess.run") as launch:
            self.assertEqual(nc.HostLLMAdapter()._invoke_prompt("consult", "test"), (None, "model_unavailable"))
            launch.assert_not_called()
        adapter = nc.HostLLMAdapter(runner=lambda *_: '{"error":"model_unavailable"}')
        reply, status = adapter.consult(question="Status?", run_snapshot={}, changes=None,
                                       redactor=nc.ns.RedactionGuard())
        self.assertEqual(status, "model_unavailable")
        self.assertIn("did not respond", reply)

    def test_custom_command_reads_prompt_from_stdin(self):
        argv = [sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"]
        with mock.patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED="", NESTRA_CHAT_LLM_ARGV=json.dumps(argv)):
            self.assertEqual(nc.HostLLMAdapter()._invoke_prompt("chat", "input"), ("INPUT", "llm"))


class PairedServer(unittest.TestCase):
    def setUp(self):
        offline = mock.patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED="1")
        offline.start()
        self.addCleanup(offline.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.auth = self.root / "auth"
        self.host = "chat.example.test"
        self.origin = f"https://{self.host}"
        self.server, _ = ui.start_ui_server(
            runs_root=self.root / "runs", auth_dir=self.auth,
            public_origins=[self.origin], cors_origins=["https://other.example.test"],
        )
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def device(self, scopes):
        store = self.server.device_store
        challenge = store.create_pairing_challenge(scopes=scopes)
        code, result = store.redeem_pairing_challenge(code=challenge["code"])
        self.assertEqual(code, 200)
        return {"Authorization": f"Bearer {result['token']}", "Origin": self.origin}


class ChatThreads(PairedServer):
    def setUp(self):
        super().setUp()
        self.chat = self.device(["read", "chat"])
        self.read = self.device(["read"])
        self.prompts = []
        self.store = self.server.chat_store
        self.store.llm_adapter = nc.HostLLMAdapter(runner=self.model)

    def model(self, mode, prompt, timeout):
        self.prompts.append((mode, prompt))
        if mode == "plan":
            return json.dumps({
                "goal": "Support offline maps",
                "criteria": [{"id": "C1", "text": "Map loads offline", "check": ["python3", "-m", "unittest", "test_map.py"]}],
                "milestones": [{"id": "M1", "task": "Cache map tiles", "covers": ["C1"]}],
            })
        return f"Reply number {len(self.prompts)}"

    def request(self, tail="", body=None, *, headers=None, status=200):
        code, _, raw = _raw_http(
            self.server.server_port, "GET" if body is None else "POST", "/api/v1/chat/threads" + tail,
            headers={"Host": self.host, **(self.chat if headers is None else headers)},
            body=json.dumps(body).encode() if body is not None else b"",
        )
        self.assertEqual(code, status, raw)
        return json.loads(raw)

    def test_cluster_without_runs_or_projects_and_offline_retry(self):
        self.assertEqual(self.request(headers=self.read)["threads"], [])
        thread = self.request(body={"title": "Maps"}, status=201)["thread"]
        self.assertIsNone(thread["project_id"])
        tid = thread["thread_id"]
        path = f"/{tid}/messages"
        first = self.request(path, {"message": "Cache offline tiles"})
        self.assertEqual(first["model_status"], "llm")
        self.request(path, {"message": "What about storage?"})
        self.assertIn("Cache offline tiles", self.prompts[1][1])
        self.assertIn("Reply number 1", self.prompts[1][1])
        self.assertIn("What about storage?", self.prompts[1][1])
        with mock.patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED="1"):
            self.store.llm_adapter = nc.HostLLMAdapter()
            failure = self.request(path, {"message": "Still online?"}, status=503)
            self.assertEqual(failure["error"], "model_unavailable")
        messages = self.request(path, headers=self.read)["messages"]
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"] * 2)
        self.assertEqual(nc.ChatAndDraftStore(self.auth).get_thread_messages(tid), messages)
        summary, = self.request()["threads"]
        self.assertEqual(summary["message_count"], 4)
        self.assertEqual(summary["last_message_preview"], "Reply number 2")
        self.assertNotIn("messages", summary)
        self.request(f"/{tid}/plan", {}, status=400)

    def test_project_context_and_immutable_draft_binding(self):
        repo = self.root / "maps"
        head = _init_repo(repo)
        registry = self.server.project_registry
        project = registry.register(project_id="maps", repo_path=repo)
        registry.register(project_id="other", repo_path=self.root)
        self.server.idea_store.add_idea(project_uid=project["project_uid"], text="Use tile packs")
        tid = self.request(body={"project_id": "maps"}, status=201)["thread"]["thread_id"]
        path = f"/{tid}"
        self.request(path + "/plan", {}, status=400)
        self.request(path + "/messages", {"message": "Add offline maps"})
        prompt = self.prompts[-1][1]
        for marker in ("Use tile packs", "README.md", head):
            self.assertIn(marker, prompt)
        self.assertNotIn(str(repo), prompt)
        self.request(path + "/plan", {"project_id": "other"}, status=400)
        draft = self.request(path + "/plan", {}, status=201)
        self.assertEqual(self.prompts[-1][0], "plan")
        self.assertIn("Add offline maps", self.prompts[-1][1])
        self.assertIn("Reply number 1", self.prompts[-1][1])
        self.assertNotIn("repo_path", draft)
        self.assertEqual(draft["base_commit"], head)
        self.assertTrue(draft["immutable"])
        self.assertFalse(draft["approved"])
        self.assertEqual(draft["planner_status"], "llm")
        saved = self.store.get_draft(draft["draft_id"])
        self.assertEqual(nr._canonical_hash(saved["plan"]), draft["plan_sha256"])
        self.store.llm_adapter = nc.HostLLMAdapter(runner=lambda *_: "")
        self.request(path + "/plan", {}, status=503)
        self.assertEqual(self.store.get_thread(tid)["linked_draft_ids"], [draft["draft_id"]])
        self.assertEqual(len(self.store.list_drafts()), 1)
        registry.register(project_id="maps", repo_path=self.root)
        self.request(path + "/messages", {"message": "Wrong repo"}, status=400)
        self.request(path + "/plan", {}, status=400)

    def test_chat_draft_uses_existing_approval_and_project_run_context(self):
        repo = self.root / "atlas"
        _init_repo(repo)
        self.server.project_registry.register(project_id="atlas", repo_path=repo)
        self.server.project_registry.register(project_id="elsewhere", repo_path=self.root)
        tid = self.request(body={"project_id": "atlas"}, status=201)["thread"]["thread_id"]
        path = f"/{tid}"
        self.request(path + "/messages", {"message": "Cache  offline  maps"})
        draft = self.request(path + "/plan", {}, status=201)
        self.assertIn("Cache  offline  maps", self.prompts[-1][1])
        self.assertEqual(ui.discover_runs(self.server.runs_root), [])
        binding = {key: draft[key] for key in ("node_id", "base_commit", "plan_sha256")}
        binding["run_id"] = "map-cache"
        decide = self.device(["decide"])
        for headers, expected in ((self.chat, 403), (decide, 201), (decide, 409)):
            code, _, raw = _raw_http(
                self.server.server_port, "POST", f"/api/v1/drafts/{draft['draft_id']}/approve",
                headers={"Host": self.host, **headers}, body=json.dumps(binding).encode(),
            )
            self.assertEqual(code, expected, raw)
        self.request(path + "/messages", {"message": "Which runs are here?"})
        self.assertIn("map-cache", self.prompts[-1][1])
        other = self.request(body={"project_id": "elsewhere"}, status=201)["thread"]["thread_id"]
        self.request(f"/{other}/messages", {"message": "What about here?"})
        self.assertNotIn("map-cache", self.prompts[-1][1])
        self.assertNotIn("Cache  offline  maps", self.prompts[-1][1])

    def test_live_cluster_context_and_explicit_plan_target(self):
        tid = self.request(body={}, status=201)["thread"]["thread_id"]
        path = f"/{tid}"
        self.request(path + "/messages", {"message": "Start with offline maps"})
        self.assertNotIn("Cartography", self.prompts[-1][1])
        repo = self.root / "atlas"
        _init_repo(repo)
        project = self.server.project_registry.register(project_id="atlas", repo_path=repo, label="Cartography")
        self.server.idea_store.add_idea(project_uid=project["project_uid"], text="Preload routes")
        run = dict(run_id="r1", is_running=True, approved_at="now", status="RUNNING", goal="Update maps",
                   milestones_done=0, milestones_total=1)
        pending = dict(run, run_id="r2", is_running=False, status="WAITING_FOR_OWNER",
                       open_question={"prompt": "Choose a map style"})
        with mock.patch.object(ui, "discover_runs", return_value=[run, pending]):
            self.request(path + "/messages", {"message": "What's new?"})
        for marker in ("Cartography", "Preload routes", "Update maps", "Choose a map style", "RUNNING"):
            self.assertIn(marker, self.prompts[-1][1])
        draft = self.request(path + "/plan", {"project_id": "atlas"}, status=201)
        self.assertEqual(draft["project_id"], "atlas")
        self.assertIsNone(self.store.get_thread(tid)["project_id"])

    def test_auth_scope_and_pinned_origin(self):
        tid = self.request(body={}, status=201)["thread"]["thread_id"]
        self.request(headers={}, status=401)
        self.request(headers=self.device(["chat"]), status=403)
        for tail in ("", f"/{tid}/messages", f"/{tid}/plan"):
            self.request(tail, {}, headers={}, status=401)
            self.request(tail, {}, headers=self.read, status=403)
            self.request(tail, {}, headers={"Authorization": self.chat["Authorization"]}, status=403)
            for origin in ("https://other.example.test", self.origin + ".invalid", self.origin + "?"):
                self.request(tail, {}, headers={**self.chat, "Origin": origin}, status=403)
        self.assertFalse(self.prompts)

    def test_loopback_requires_credentials_and_exact_origin(self):
        host = f"127.0.0.1:{self.server.server_port}"
        headers = {"Host": host, "Origin": f"http://{host}"}
        self.request(headers=headers, status=401)
        self.request(body={}, headers=headers, status=401)
        headers["X-Nestra-CSRF"] = self.server.csrf_token
        self.request(body={}, headers={**headers, "Origin": self.origin}, status=403)
        thread = self.request(body={}, headers=headers, status=201)["thread"]
        self.assertEqual(self.request(headers=headers)["threads"], [thread])

    def test_unavailable_model_never_adds_a_turn(self):
        tid = self.request(body={}, status=201)["thread"]["thread_id"]
        path = f"/{tid}/messages"
        for response in ("", "model_unavailable", '{"error":"model_unavailable"}'):
            self.store.llm_adapter = nc.HostLLMAdapter(runner=lambda *_: response)
            self.assertEqual(self.request(path, {"message": "Retry"}, status=503)["error"], "model_unavailable")
        self.assertEqual(self.request(path)["messages"], [])
        self.assertEqual(self.request()["threads"][0]["message_count"], 0)

    def test_bounded_context_keeps_complete_turn_and_redacts_model_output(self):
        secret = "sk-" + "Z" * 24
        tid = self.store.create_thread(title=secret)["thread_id"]
        self.store.llm_adapter = nc.HostLLMAdapter(runner=lambda *_: secret + " " + ">" * 3900)
        self.store.send_thread_message(tid, "<" * 4000, snapshot={})
        self.store.llm_adapter = nc.HostLLMAdapter(runner=self.model)
        self.store.send_thread_message(tid, "Next question", snapshot={"idea": secret})
        prompt = self.prompts[-1][1]
        history = prompt.split("RECENT TURNS: ")[1].split("\nCURRENT USER: ")[0]
        self.assertLessEqual(len(history), nc._HISTORY_CHARS)
        self.assertEqual([m["role"] for m in json.loads(history)[0]], ["user", "assistant"])
        self.assertNotIn(secret, prompt)
        self.assertNotIn(secret, str(self.store.get_thread_messages(tid)))
        self.assertNotIn(secret, str(self.store.get_thread(tid)))

    def test_concurrent_turns_are_serialized_redacted_and_bounded(self):
        tid = self.store.create_thread()["thread_id"]
        secret = "sk-" + "X" * 24
        path = self.auth / "chat_threads" / f"{tid}.json"
        second = nc.ChatAndDraftStore(self.auth, llm_adapter=self.store.llm_adapter)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(store.send_thread_message, tid, f"Question {i} {secret}", snapshot={})
                    for i, store in enumerate([self.store, second])]
            for job in jobs:
                job.result(timeout=5)
        self.assertIn("Reply number 1", self.prompts[1][1])
        self.assertNotIn(secret, str(self.prompts))
        self.assertNotIn(secret, path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for i in range(10):
            second.send_thread_message(tid, f"turn {i}", snapshot={})
        self.assertNotIn("Question", self.prompts[-1][1])
        self.assertIn("turn 8", self.prompts[-1][1])
        self.assertEqual(len(second.get_thread_messages(tid)), 24)
        path.rename(path.with_suffix(".original"))
        path.symlink_to(path.with_suffix(".original"))
        with self.assertRaises(ValueError):
            second.get_thread_messages(tid)
        with self.assertRaises(ValueError):
            second.send_thread_message(tid, "hello", snapshot={})
        with self.assertRaises(ValueError):
            second.get_thread("../invalid")


class NativePush(PairedServer):
    def setUp(self):
        super().setUp()
        self.store = self.server.push_store
        self.devices = self.server.device_store
        self.key = self.root / "test key.p8"
        subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt",
                        "ec_paramgen_curve:prime256v1", "-out", self.key], check=True, capture_output=True)

    def configure(self):
        self.store.configure(self.key, "TESTKEY123", "TESTTEAM12", "test.nestra", sandbox=True)

    def pair(self, scope="read"):
        headers = self.device([scope])
        principal = self.devices.authenticate_bearer(headers["Authorization"].split()[1])
        return principal.device_id, headers

    def request(self, headers, method="GET", body=None, status=200):
        action = {"GET": "status", "POST": "register", "DELETE": "unregister"}[method]
        code, _, raw = _raw_http(
            self.server.server_port, method, "/api/v1/push/" + action, headers={"Host": self.host, **headers},
            body=json.dumps(body).encode() if body is not None else b"",
        )
        self.assertEqual(code, status, raw)
        return json.loads(raw)

    def test_jwt_cryptographically_verifies_and_is_unpadded(self):
        jwt = np.build_apns_jwt(self.key, "TESTKEY123", "TESTTEAM12", now=1234)
        self.assertNotIn("=", jwt)
        header, claims, raw = [base64.urlsafe_b64decode(part + "===") for part in jwt.split(".")]
        self.assertEqual(json.loads(header), {"alg": "ES256", "kid": "TESTKEY123"})
        self.assertEqual(json.loads(claims), {"iss": "TESTTEAM12", "iat": 1234})
        self.assertEqual(len(raw), 64)

        def integer(part):
            part = part.lstrip(b"\0")
            if part[0] >= 128:
                part = b"\0" + part
            return bytes([2, len(part)]) + part

        pair = integer(raw[:32]) + integer(raw[32:])
        signature = self.root / "signature.der"
        signature.write_bytes(bytes([48, len(pair)]) + pair)
        public = self.root / "public.pem"
        subprocess.run(["openssl", "pkey", "-in", self.key, "-pubout", "-out", public], check=True)
        subprocess.run(["openssl", "dgst", "-sha256", "-verify", public, "-signature", signature],
                       input=jwt.rsplit(".", 1)[0].encode(), capture_output=True, check=True)
        with self.assertRaises(ValueError):
            np._der_ecdsa_sig_to_p1363(signature.read_bytes()[:-1])

    def test_device_isolation_validation_revocation_and_missing_pairings(self):
        a_id, a = self.pair("decide")
        b_id, b = self.pair()
        for method in ("GET", "POST", "DELETE"):
            self.request({}, method, status=401)
        self.request({"Host": f"127.0.0.1:{self.server.server_port}"}, status=403)
        for token in ("z" * 64, "A" * 64, "a" * 63, "a" * 257, None, 123):
            self.request(a, "POST", {"device_token": token}, 400)
        self.request(a, "POST", {"device_token": "a" * 64, "environment": "beta"}, 400)
        self.configure()
        result = self.request(a, "POST", {"device_id": b_id, "device_token": "a" * 64})
        self.assertEqual(result, {"registered": True, "environment": "sandbox", "apns_configured": True})
        self.assertEqual(self.request(a), result)
        self.assertFalse(self.request(b)["registered"])
        self.request(b, "POST", {"device_token": "b" * 256, "environment": "production"})
        self.assertFalse(self.request(b, "DELETE", {"device_id": a_id})["registered"])
        self.assertEqual(self.request(a), result)
        na.DeviceStore(self.auth).revoke_device(a_id)
        self.assertFalse(self.store.get_device_status(a_id)["registered"])
        self.request(a, status=401)
        with self.assertRaises(PermissionError):
            self.store.register_token(a_id, "a" * 64, device_store=self.devices)
        for stale in (a_id, "missing"):
            self.store.register_token(stale, "c" * 64)
        self.assertEqual(self.store.list_active_tokens(self.devices), [])
        for stale in (a_id, "missing"):
            self.assertFalse(self.store.get_device_status(stale)["registered"])
        for path in self.auth.glob("apns*.json"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("PRIVATE KEY", path.read_text())

    def test_content_and_interruption_levels(self):
        for event in ("COMPLETED", "WAITING_FOR_OWNER", "STALLED", "BLOCKED", "BUDGET_EXHAUSTED"):
            payload = np.build_notification_payload(event, "r1", "private project", "node-1",
                                                    title="private prompt", body="private diff")
            self.assertNotIn("private", json.dumps(payload))
            self.assertEqual(payload["nestra"], {"event": event, "run_id": "r1", "node_id": "node-1"})
            level = "active" if event in ("COMPLETED", "BUDGET_EXHAUSTED") else "time-sensitive"
            self.assertEqual(payload["aps"]["interruption-level"], level)
            self.assertTrue(payload["aps"]["alert"]["body"])
            self.assertTrue(payload["aps"]["sound"])
            self.assertTrue(payload["aps"]["thread-id"])

    def test_concurrent_deduplication_routing_pruning_and_rotation(self):
        self.assertEqual(np.notify_run_event(self.auth, "BLOCKED", "run")["attempted"], 0)
        self.configure()
        a, b = self.pair()[0], self.pair()[0]
        self.store.register_token(a, "a" * 64, "sandbox")
        self.store.register_token(b, "b" * 64, "production")
        calls = []

        def send(url, headers, body):
            calls.append((url, headers, json.loads(body)))
            return (410, "Unregistered") if url.endswith("a" * 64) else (200, "")

        def notify():
            return np.notify_run_event(self.auth, "BLOCKED", "run", seq=1, transport=send)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: notify(), range(4)))
        self.assertEqual(sum(r.get("duplicate", False) for r in results), 3)
        self.assertEqual(sum(r["delivered"] for r in results), 1)
        self.assertEqual(sum(r["pruned"] for r in results), 1)
        self.assertCountEqual([c[0] for c in calls], [
            "https://api.sandbox.push.apple.com/3/device/" + "a" * 64,
            "https://api.push.apple.com/3/device/" + "b" * 64,
        ])
        for _, headers, payload in calls:
            self.assertEqual(headers["apns-topic"], "test.nestra")
            self.assertTrue(headers["authorization"].startswith("bearer "))
            self.assertEqual(payload["nestra"]["node_id"], self.server.node_id)

        def rotate(*args):
            self.store.register_token(b, "c" * 64)
            return 400, "BadDeviceToken"

        self.assertEqual(np.notify_run_event(self.auth, "BLOCKED", "run", seq=2, transport=rotate)["pruned"], 0)
        self.assertEqual(self.store.list_active_tokens(self.devices)[0]["device_token"], "c" * 64)
        offline = mock.Mock(side_effect=TimeoutError("private"))
        result = np.notify_run_event(self.auth, "STALLED", "run", seq=2, transport=offline)
        self.assertNotIn("private", str(result))
        self.assertEqual((result["attempted"], result["delivered"], result["pruned"]), (1, 0, 0))
        result = np.notify_run_event(self.auth, "STALLED", "other", seq=2, transport=lambda *_: (400, "BadDeviceToken"))
        self.assertEqual(result["pruned"], 1)

    def test_runner_notifies_committed_event_without_leaking_question_or_failing_run(self):
        question = ("import os,json,pathlib; pathlib.Path(os.environ['NESTRA_QUESTION_OUT_FILE'])"
                    ".write_text(json.dumps({'prompt': 'private decision'}))")
        for expected, worker in (
            ("WAITING_FOR_OWNER", [sys.executable, "-c", question]),
            ("COMPLETED", [sys.executable, "-c", "open('ok.txt','w').close()"]),
            ("STALLED", [sys.executable, "-c", "pass"]),
            ("BLOCKED", [str(self.root / "missing-worker")]),
            ("BUDGET_EXHAUSTED", [sys.executable, "-c", "raise SystemExit(75)"]),
        ):
            with self.subTest(expected):
                repo = self.root / expected
                _init_repo(repo)
                plan = self.root / "sample.json"
                plan.write_text(json.dumps({
                    "schema_version": "0.6", "goal": "private project", "criteria": [{"id": "C1", "text": "marker",
                        "check": ["test", "-f", "ok.txt"]}],
                    "milestones": [{"id": "M1", "task": "create marker", "covers": ["C1"]}],
                    "limits": {"wall_s": 30, "sessions": 3, "retries": 1, "session_s": 10,
                               "max_quota_retries": 0},
                }))
                approval = ui.approve_via_cockpit(runs_root=self.root / "runs", repo_path=str(repo),
                                                  plan_path=str(plan), run_id="sample")
                state = Path(approval["state_dir"])
                with mock.patch.object(np, "notify_run_event", side_effect=OSError("offline")) as notify:
                    _, result = nr.execute_run(state_dir=state, is_resume=False, worker_argv=worker)
                    self.assertEqual(result["status"], expected, result)
                    if expected == "COMPLETED":
                        _, resumed = nr.execute_run(state_dir=state, is_resume=True)
                        self.assertTrue(resumed["noop"])
                entries, _ = nr._read_journal(state / "journal.jsonl")
                event = "QUESTION_OPENED" if expected == "WAITING_FOR_OWNER" else expected
                seq, = [e["seq"] for e in entries if e["event"] == event]
                notify.assert_called_once_with(na.default_auth_dir(), expected, "sample", seq=seq,
                                               background=True, web_push=event == "QUESTION_OPENED")

    def test_cli_and_detached_worker_survive_parent_exit(self):
        device, _ = self.pair()
        env = dict(os.environ, NESTRA_AUTH_DIR=str(self.auth), PATH=str(self.root) + os.pathsep + os.environ["PATH"])
        # A local executable substitutes for curl. It waits for the parent process
        # to exit before acknowledging the second request.
        curl = self.root / "curl"
        curl.write_text("""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
root = Path(os.environ["NESTRA_AUTH_DIR"])
lines = sys.stdin.read().splitlines()
assert "--http2" in sys.argv and any("api.sandbox.push.apple.com" in l for l in lines)
data = next(l.split(" = ", 1)[1] for l in lines if l.startswith("data-binary"))
event = json.loads(json.loads(data))["nestra"]["event"]
if event == "COMPLETED":
    for _ in range(250):
        if (root / "exited").exists():
            break
        time.sleep(0.02)
    else:
        sys.exit(1)
(root / event).touch()
print()
print(200, end="")
""")
        curl.chmod(0o700)

        def cli(*args):
            result = subprocess.run([sys.executable, ui.__file__, "push", *args, "--json"], env=env,
                                    capture_output=True, check=True, timeout=5)
            self.assertNotIn(str(self.key).encode(), result.stdout)
            self.assertNotIn(b"f" * 64, result.stdout)
            return json.loads(result.stdout)

        self.assertFalse(cli("status")["apns_configured"])
        configured = cli("configure", "--key-id", "TESTKEY123", "--team-id", "TESTTEAM12", "--sandbox",
                         "--bundle-id", "test.nestra", "--key-path", self.key)
        self.assertTrue(configured["apns_configured"])
        self.store.register_token(device, "f" * 64)
        self.assertEqual(cli("status")["registered_devices"], 1)
        self.assertEqual(cli("test")["delivered"], 1)
        self.assertTrue((self.auth / "TEST").exists())
        subprocess.run([sys.executable, "-c", "import nestra_run as nr; nr._notify_run_event('COMPLETED', 'run', 9)"],
                       cwd=Path(nr.__file__).parent, env=env, capture_output=True, check=True, timeout=3)
        (self.auth / "exited").touch()
        for _ in range(150):
            if (self.auth / "COMPLETED").exists():
                break
            time.sleep(0.02)
        self.assertTrue((self.auth / "COMPLETED").exists())

    def test_curl_timeout_and_private_request(self):
        response = subprocess.CompletedProcess([], 0, stdout=b'{"reason":"BadDeviceToken"}\n400')
        with mock.patch.object(subprocess, "run", return_value=response) as run:
            result = np.send_apns_notification("f" * 64, np.build_notification_payload("TEST", "test"),
                                               jwt="private", bundle_id="test.nestra")
        self.assertEqual(result, (400, "BadDeviceToken"))
        argv = run.call_args.args[0]
        self.assertIn("--http2", argv)
        self.assertEqual(run.call_args.kwargs["timeout"], 8)
        for secret in ("private", "f" * 64):
            self.assertNotIn(secret, str(argv))
            self.assertIn(secret.encode(), run.call_args.kwargs["input"])


if __name__ == "__main__":
    unittest.main()
