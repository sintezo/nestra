"""Regression contracts for the v0.14 host, runner and mobile Consult API."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from .test_nestra_v010 import SCRIPTS_DIR, _init_repo, _raw_http
else:
    from test_nestra_v010 import SCRIPTS_DIR, _init_repo, _raw_http

import nestra_chat as chat
import nestra_run as runner
import nestra_ui as ui


class HostDefaults(unittest.TestCase):
    def test_installed_launchers_need_no_opt_in_and_respect_disable(self):
        # Exercise real discovery without invoking either CLI or depending on host installs.
        with tempfile.TemporaryDirectory() as tmp:
            for binary, launcher in (("agy", "run_neon.py"), ("codex", "run_astra.py")):
                with self.subTest(binary=binary), mock.patch.dict(os.environ, {"PATH": tmp}, clear=True):
                    executable = Path(tmp) / binary
                    executable.touch(mode=0o755)
                    # Isolate single-provider discovery from global installations.
                    other = "NESTRA_AGY_BIN" if binary == "codex" else "NESTRA_CODEX_BIN"
                    os.environ[other] = str(Path(tmp) / "missing")
                    adapter = chat.HostLLMAdapter()
                    argv = adapter._resolve_default_argv()
                    self.assertIsNotNone(argv)
                    self.assertEqual(argv[:2], [sys.executable, str(SCRIPTS_DIR / launcher)])
                    os.environ["NESTRA_CHAT_LLM_DISABLED"] = "1"
                    self.assertIsNone(adapter._resolve_default_argv())

    def test_only_runner_commands_for_this_run_are_live(self):
        state = "/tmp/Nestra runs/project/audit"
        for command, expected in (
            ("nestra_ui.py run", True), ("nestra_ui.py resume", True),
            ("nestra_run.py run", True), ("nestra_ui.py ui", False),
        ):
            with self.subTest(command=command):
                cmd = f"python3 {SCRIPTS_DIR}/{command} --state-dir {state} --json"
                self.assertEqual(ui._cmdline_matches_runner(cmd, state), expected)
                self.assertFalse(ui._cmdline_matches_runner(cmd, state + "-other"))


class RunContracts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        # execute_run also resolves the push notification store from the environment.
        env = mock.patch.dict(os.environ, {"NESTRA_AUTH_DIR": str(self.root / "auth")})
        env.start()
        self.addCleanup(env.stop)
        self.runs = self.root / "runs"
        repo = self.root / "repo"
        _init_repo(repo)
        plan = self.root / "audit.json"
        plan.write_text(json.dumps({
            "schema_version": "0.6",
            "goal": "Check the **mobile** status",
            "criteria": [{"id": "C1", "text": "Slow check", "behavioral": True,
                          "check": [sys.executable, "-c", "import time; time.sleep(3)"]}],
            "limits": {"wall_s": 600, "sessions": 2, "retries": 1, "session_s": 30},
            "permissions": {"allowed_scope": ["worktree"]},
            "milestones": [{"id": "M1", "title": "Verify `status`", "task": "Check status", "covers": ["C1"]}],
        }), encoding="utf-8")
        approved = ui.approve_via_cockpit(runs_root=self.runs, repo_path=str(repo),
                                          plan_path=str(plan), run_id="audit")
        self.key = approved["run_key"]
        self.state = Path(approved["state_dir"])

    def test_base_red_check_timeout_is_not_run_budget_exhaustion(self):
        # Only shorten the per-check cap. Run the real subprocess and persist its result.
        with mock.patch.object(runner, "_CHECK_TIMEOUT_S", 0.2):
            rc, result = runner.execute_run(state_dir=self.state, is_resume=False,
                                            worker_argv=[sys.executable, "-c", "raise SystemExit(1)"])
        self.assertEqual((rc, result["status"], result["reason"]),
                         (runner.EXIT_BLOCKED, "BLOCKED", "base_red_check_timeout"))
        detail = ui.get_run_detail(self.runs, self.key)
        self.assertEqual(detail["status"], "BLOCKED")
        self.assertIn("timed out", detail["reason"])
        self.assertLess(detail["wall_used_s"], detail["wall_limit_s"])
        self.assertEqual(detail["sessions_used"], 0)
        journal = (self.state / "journal.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("BASE_RED_VERIFIED", journal)
        for marker in ("BUDGET_EXHAUSTED", "wall_s exhausted"):
            self.assertNotIn(marker, journal)
            self.assertNotIn(marker, json.dumps([result, detail]))

    @mock.patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED="1")
    def test_live_consult_returns_populated_plain_entry_and_history(self):
        server, url = ui.start_ui_server(runs_root=self.runs, auth_dir=self.root / "auth")
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        challenge = server.device_store.create_pairing_challenge(scopes=["read", "chat"])
        headers = {"Origin": url.rstrip("/")}
        status, _, raw = _raw_http(server.server_port, "POST", "/api/v1/pair/complete",
                                   headers=headers, body=json.dumps({"code": challenge["code"]}).encode())
        self.assertEqual(status, 200, raw)
        headers["Authorization"] = "Bearer " + json.loads(raw)["token"]
        path = f"/api/v1/runs/{self.key}/chat"
        question = "What is the current plan?"
        status, _, raw = _raw_http(server.server_port, "POST", path + "/consult",
                                   headers=headers, body=json.dumps({"message": question}).encode())
        self.assertEqual(status, 200, raw)
        response = json.loads(raw)
        self.assertEqual((response["node_id"], response["run_key"]), (server.node_id, self.key))
        entry = response["entry"]
        self.assertEqual(entry["question"], question)
        self.assertEqual(entry["model_status"], "model_unavailable")
        self.assertFalse(entry["authorized_execution"])
        self.assertIn("Check the mobile status", entry["reply"])
        self.assertIn("Verify status", entry["reply"])
        for marker in ("**", "`", "RUNNING", "READY"):
            self.assertNotIn(marker, entry["reply"])
        status, _, raw = _raw_http(server.server_port, "GET", path, headers=headers)
        self.assertEqual(status, 200, raw)
        self.assertEqual(json.loads(raw)["messages"], [entry])


if __name__ == "__main__":
    unittest.main()
