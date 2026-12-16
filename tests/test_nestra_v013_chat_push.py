"""Nestra v0.13 backend contracts. All model responses and device identities are local fixtures."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

if __package__:
    from .test_nestra_v010 import _init_repo, _raw_http
else:
    from test_nestra_v010 import _init_repo, _raw_http

import nestra_chat as nc
import nestra_run as nr
import nestra_ui as ui
import run_astra
import run_neon


class ChatAdapter(unittest.TestCase):
    def test_builtin_launchers_accept_stdin_and_only_return_the_answer(self):
        for binary, launcher, label in (("agy", run_neon, "NEON"), ("codex", run_astra, "ASTRA")):
            output = f"diagnostics\n=== {label} RESPONSE ===\nmodel text\n=== END {label} RESPONSE ===\n"
            with self.subTest(binary=binary), mock.patch.dict(os.environ, {"NESTRA_CHAT_LLM_ENABLE": "1"}, clear=True), \
                    mock.patch("shutil.which", side_effect=lambda name: name == binary), \
                    mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=output)) as run:
                self.assertEqual(nc.HostLLMAdapter()._invoke_prompt("chat", "test input"), ("model text", "llm"))
                argv = run.call_args.args[0]
                self.assertEqual(Path(argv[1]).name, launcher.__name__ + ".py")
                args = launcher.parse_args(argv[2:])
                self.assertEqual(args.mode, "read-only")
                self.assertEqual(args.task_file, "-")
                self.assertEqual(run.call_args.kwargs["input"], "test input")

    def test_custom_command_reads_prompt_from_stdin(self):
        argv = [sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"]
        with mock.patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED="", NESTRA_CHAT_LLM_ARGV=json.dumps(argv)):
            self.assertEqual(nc.HostLLMAdapter()._invoke_prompt("chat", "input"), ("INPUT", "llm"))


class ChatThreads(unittest.TestCase):
    def setUp(self):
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
        self.chat = self.device(["read", "chat"])
        self.read = self.device(["read"])
        self.prompts = []
        self.store = self.server.chat_store
        self.store.llm_adapter = nc.HostLLMAdapter(runner=self.model)

    def device(self, scopes):
        store = self.server.device_store
        challenge = store.create_pairing_challenge(scopes=scopes)
        code, result = store.redeem_pairing_challenge(code=challenge["code"])
        self.assertEqual(code, 200)
        return {"Authorization": f"Bearer {result['token']}", "Origin": self.origin}

    def model(self, mode, prompt, timeout):
        self.prompts.append((mode, prompt))
        if mode == "plan":
            return json.dumps({
                "goal": "Support offline maps",
                "criteria": [{"id": "C1", "text": "Map loads offline", "check": ["python3", "test_map.py"]}],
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


if __name__ == "__main__":
    unittest.main()
