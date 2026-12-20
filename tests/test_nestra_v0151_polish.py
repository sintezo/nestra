"""v0.15.1 archive contracts against Mission Control, including real kernel locks."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import subprocess
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

if __package__:
    from .test_nestra_run import _base_plan, _init_git_repo, _write_plan
    from .test_nestra_v013_chat_push import PairedServer, _raw_http
else:
    from test_nestra_run import _base_plan, _init_git_repo, _write_plan
    from test_nestra_v013_chat_push import PairedServer, _raw_http

import nestra_chat as chat
import nestra_run as nr
import nestra_ui as ui


class TimeoutTests(unittest.TestCase):
    def test_adapter_shares_host_silence_default(self):
        runner = mock.Mock(return_value="Reply")
        self.assertIsNone(chat.HostLLMAdapter().wall_s)
        self.assertEqual(chat.HostLLMAdapter(runner=runner)._invoke_prompt("chat", "Hello"), ("Reply", "llm"))
        runner.assert_called_once_with("chat", "Hello", nr.idle_window())

    def test_disconnect_while_replying_closes_connection_without_retry(self):
        for at_headers in (True, False):
            with self.subTest(at_headers=at_headers):
                handler = mock.Mock(close_connection=False)
                handler._cors_headers.return_value = {}
                if at_headers:
                    handler.end_headers.side_effect = ConnectionResetError
                else:
                    handler.wfile.write.side_effect = BrokenPipeError
                ui._MissionControlHandler._send_bytes(handler, 200, b"{}", "application/json")
                self.assertTrue(handler.close_connection)
                handler.send_response.assert_called_once_with(200)
                self.assertEqual(handler.wfile.write.call_count, 0 if at_headers else 1)


class ArchiveTests(PairedServer):
    def setUp(self):
        super().setUp()
        repo = self.root / "repo"
        _init_git_repo(repo)
        self.runs = self.root / "runs"
        self.state = self.runs / "project" / "old"
        nr.approve_plan(repo, _write_plan(repo, _base_plan()), run_id="old", state_dir=self.state)
        self.marker = self.state / "archived.json"
        self.key = ui.discover_runs(self.runs)[0]["run_key"]
        self.path = f"/api/v1/runs/{self.key}/actions/archive"
        self.owner = self.device(["read", "decide"])

    def request(self, status, *, headers=None, get=None):
        code, _, raw = _raw_http(
            self.server.server_port, "GET" if get else "POST", get or self.path,
            headers={"Host": self.host, **(self.owner if headers is None else headers)},
            body=b"" if get else b"{}",
        )
        self.assertEqual(code, status, raw)
        return json.loads(raw)

    def test_scope_and_exact_origin(self):
        self.request(401, headers={"Origin": self.origin})
        for headers in (self.device(["read"]), self.device(["chat"]),
                        {"Authorization": self.owner["Authorization"]},
                        {**self.owner, "Origin": "https://other.example.test"}):
            self.request(403, headers=headers)
        self.assertFalse(self.marker.exists())
        self.assertTrue(self.request(200, headers=self.device(["admin"]))["archived"])

    def test_busy_runner_and_launch_refused(self):
        for name in (nr.STATE_LOCK_FILENAME, "launch.lock"):
            with (self.state / name).open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertEqual(self.request(409)["error"], "run_is_running")
        with mock.patch.object(ui, "_is_run_lock_held", return_value=True):
            self.assertEqual(self.request(409)["error"], "run_is_running")
        self.assertFalse(self.marker.exists())

    def test_archive_ends_pending_handoff_and_undo_does_not_resume(self):
        worker = [sys.executable, "-c", (
            "import json, os, pathlib; "
            "pathlib.Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text("
            "json.dumps({'question_id': 'q-old', 'prompt': 'Continue?'}))"
        )]
        rc, waiting = nr.execute_run(state_dir=self.state, is_resume=False, worker_argv=worker,
                                     push_notifier=lambda: None)
        self.assertEqual(rc, nr.EXIT_WAITING)
        nr.enqueue_owner_decision(self.state, question_id="q-old", answer="Yes",
                                  expected_state_seq=waiting["open_question"]["seq"],
                                  idempotency_key="pending-archive")

        # Pause between the watcher's unlock and its real launch check so archive wins deterministically.
        ready = threading.Event()
        proceed = threading.Event()
        threads = []
        results = []
        launch = ui.launch_detached_run

        def delayed_launch(*args, **kwargs):
            threads.append(threading.current_thread())
            ready.set()
            if len(threads) > 1 or not proceed.wait(5):
                return 400, {"error": "unexpected_retry_or_timeout"}  # Bound a regressed watcher.
            results.append(launch(*args, **kwargs))
            return results[0]

        with mock.patch.object(ui, "launch_detached_run", side_effect=delayed_launch) as attempts:
            with (self.state / nr.STATE_LOCK_FILENAME).open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                ui._schedule_handoff_resume_watcher(self.runs, self.key, self.state,
                                                    worker_argv=worker, challenge_argv=None)
                self.assertIn(str(self.state), ui._HANDOFF_WATCHERS)
            self.assertTrue(ready.wait(5))
            try:
                self.assertTrue(self.request(200)["archived"])
            finally:
                proceed.set()
                threads[0].join(5)
            self.assertFalse(threads[0].is_alive())
            self.assertNotIn(str(self.state), ui._HANDOFF_WATCHERS)
            self.assertEqual([(code, body["error"]) for code, body in results], [(409, "run_is_archived")])
            subprocess.check_output([sys.executable, ui.__file__, "archive", "--state-dir", str(self.state), "--undo"])
            attempts.assert_called_once()
        self.assertFalse(self.marker.exists())
        self.assertTrue(ui._has_pending_answer_for_open_question(self.state))
        self.assertEqual(nr.get_status(self.state)["status"], "WAITING_FOR_OWNER")
        self.assertFalse((self.state / "evidence" / "runner_pid.json").exists())

    def test_archive_is_idempotent_and_preserves_run(self):
        approval = (self.state / "approval.json").read_bytes()
        with ThreadPoolExecutor(max_workers=3) as pool:
            responses = list(pool.map(self.request, [200] * 3))
        self.assertEqual(sum(not r["noop"] for r in responses), 1)
        self.assertEqual(stat.S_IMODE(self.marker.stat().st_mode), 0o600)
        content = self.marker.read_bytes()
        self.assertEqual(set(json.loads(content)), {"archived_at", "archived_by"})
        self.assertEqual(self.request(200, get="/api/v1/runs")["runs"], [])
        found = self.request(200, get="/api/v1/runs?include_archived=1")["runs"]
        self.assertEqual([(r["run_key"], r["archived"]) for r in found], [(self.key, True)])
        self.assertNotIn("state_dir", found[0])
        self.assertEqual(self.request(200, get=f"/api/v1/runs/{self.key}")["run_id"], "old")
        self.assertEqual(ui.launch_detached_run(self.runs, self.key)[0], 409)
        with self.assertRaisesRegex(ValueError, "run_is_archived"):
            nr.execute_run(state_dir=self.state, is_resume=True)
        self.assertEqual(self.marker.read_bytes(), content)
        self.assertEqual((self.state / "approval.json").read_bytes(), approval)

    def test_cli_archive_and_restore(self):
        # Exercise the shipped wrapper and its installed dependencies in an isolated home.
        home = self.root / "home"
        home.mkdir()
        env = dict(os.environ, HOME=str(home))
        installer = Path(__file__).resolve().parents[1] / "install.sh"
        subprocess.check_output(["bash", str(installer), "--target", "codex"], env=env)
        cli = str(home / ".local" / "bin" / "nestra")
        cmd = [cli, "archive", "--state-dir", str(self.state), "--json"]
        self.assertTrue(json.loads(subprocess.check_output(cmd, env=env))["archived"])
        self.assertEqual(self.request(200, get="/api/v1/runs")["runs"], [])
        self.assertEqual(ui.discover_runs(self.runs), [])
        self.assertTrue(ui.discover_runs(self.runs, include_archived=True)[0]["archived"])
        watch = [cli, "watch", "--runs-root", str(self.runs), "--json"]
        listed = json.loads(subprocess.check_output(watch + ["--include-archived"], env=env))
        self.assertEqual(listed["version"], ui.VERSION)
        self.assertEqual(listed["runs"][0]["state_dir"], str(self.state))
        self.assertTrue(listed["runs"][0]["archived"])
        self.assertFalse(json.loads(subprocess.check_output(cmd + ["--undo"], env=env))["archived"])
        self.assertEqual(self.request(200, get="/api/v1/runs")["runs"][0]["run_key"], self.key)
        self.assertFalse(self.marker.exists())
        self.assertEqual(ui.discover_runs(self.runs)[0]["run_key"], self.key)

    def test_symlinks_refused_and_failed_write_never_published(self):
        target = self.root / "elsewhere"
        target.write_text("unchanged")
        for path in (self.marker, self.state / "launch.lock", self.state / nr.STATE_LOCK_FILENAME):
            path.unlink(missing_ok=True)
            path.symlink_to(target)
            self.request(400)
            self.assertEqual(target.read_text(), "unchanged")
            path.unlink()
        with mock.patch.object(ui.os, "link", side_effect=OSError("publication failed")):
            with self.assertRaises(OSError):
                ui.archive_run(self.runs, self.key)
        self.assertFalse(self.marker.exists())
        self.assertEqual(list(self.state.glob(".archive-*.tmp")), [])
        alias = self.root / "alias"
        alias.symlink_to(self.state)
        result = subprocess.run([sys.executable, ui.__file__, "archive", "--state-dir", str(alias)], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.marker.exists())


class MobileBackgroundRefreshIsolationTests(unittest.TestCase):
    def test_bgtask_registration_isolated_from_main_actor_app_struct(self):
        app_swift = (
            Path(__file__).resolve().parents[1]
            / "apps"
            / "NestraMobile"
            / "Sources"
            / "NestraMobile"
            / "NestraMobileApp.swift"
        )
        src = app_swift.read_text(encoding="utf-8")
        self.assertIn("private enum BackgroundRefreshManager", src)
        self.assertIn("BGTaskScheduler.shared.register(", src)
        app_section = src.split("struct NestraMobileApp: App", 1)[1]
        self.assertNotIn(
            "BGTaskScheduler.shared.register(",
            app_section,
            "BGTaskScheduler.shared.register must not be called inside @MainActor NestraMobileApp (Swift 6 background queue crash)",
        )
        self.assertNotIn(
            "expirationHandler =",
            app_section,
            "BGAppRefreshTask.expirationHandler must not be created inside @MainActor NestraMobileApp",
        )
        self.assertIn("OneShotBGTaskCompletion", src)
