from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
RUN_NEON = REPO_ROOT / "skill" / "scripts" / "run_neon.py"


def make_fake_agy(directory: Path, body: str) -> Path:
    script = directory / "fake_agy.py"
    script.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


class TestRunNeon(unittest.TestCase):
    def _watch(self, code: str, *options: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            binary = make_fake_agy(Path(tmp), """
import json, sys, time
sys.stdin.read()
def step(kind, **fields):
    print(json.dumps(dict(event="step_update", step_update=dict(step_type=kind, **fields))), flush=True)
""" + code + """
print(json.dumps(dict(event="result", result=dict(status="SUCCESS", response="done"))))
""")
            env = dict(os.environ, NESTRA_AGY_BIN=str(binary), NESTRA_DEPTH="0")
            return subprocess.run(
                [sys.executable, str(RUN_NEON), "--workspace", tmp, "--task", "review", *options],
                capture_output=True, text=True, timeout=5, env=env,
            )

    def test_completed_planning_credits_are_distinct_and_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp)/"events.jsonl"
            proc = self._watch("""
step('planning', state='DONE', step_index=10)
for text in ['private step', 'Private   STEP', 'progress two', 'progress three', 'fourth step']:
    step('reasoning', state='DONE', text=text)
""", "--event-log", str(log))
            self.assertEqual(proc.returncode, 0)
            rows = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(sum(r["credited_progress"] for r in rows if r["kind"] in ("reasoning","planning")), 4)
            self.assertNotIn("private step", log.read_text())
            self.assertNotIn("private step", proc.stdout)

    def test_unattended_denial_stops_without_waiting_for_timeout(self):
        proc = self._watch("""
step('tool', state='DONE', output='rate limit')
step('tool', state='DONE', error=dict(code='CONFIRMATION_DENIED'))
time.sleep(10)
""", "--lens", "hill-climb", "--idle-timeout-seconds", "3")
        self.assertEqual(proc.returncode, 77, proc.stdout)
        self.assertIn("confirmation_denied", proc.stdout)

    def test_event_log_tracks_tools_deltas_and_silent_planning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "events.jsonl"
            proc = self._watch("""
print('debug')
print('{"event":"heartbeat"}')
print('{"event":"init","conversation_id":"abc"}')
step('user_input', state='DONE', text='review')
step('tool', state='ACTIVE')
step('agent_response', state='ACTIVE', text_delta='   ')
step('agent_response', state='ACTIVE', text_delta='thinking')
step('agent_response', state='DONE', step_index=0)
for i in range(4):
    for state in ('ACTIVE', 'DONE'):
        step('tool', state=state, step_index=i, tool_name='read',
             tool_info=dict(parameters={'path':'a'}, output='line ' + str(i)))
step('agent_response', state='DONE', step_index=10)
""", "--event-log", str(log))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            rows = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual([r["credit_reason"] for r in rows], [
                "unstructured_log", "unstructured_log", "accepted", "non_progress_event",
                "empty_payload", "empty_payload", "accepted", "accepted",
            ] + ["accepted"] * 2 + ["duplicate_loop"] * 7 + ["accepted"])
            self.assertTrue(all(r["credited_progress"] == (r["credit_reason"] == "accepted") for r in rows))
            self.assertEqual([r["kind"] for r in rows[2:4]], ["init", "user_input"])
            self.assertEqual([r["phase"] for r in rows[8:10]], ["ACTIVE", "DONE"])
            self.assertEqual(rows[-1]["kind"], "result")
            for text in ("session abc", "user_input", "thinking", "agent_response DONE",
                         "tool: read", "tool done", "line 3", "SUCCESS"):
                self.assertIn(text, proc.stdout)
                self.assertTrue(any(text in row["summary"] for row in rows), text)

    def test_idle_default_and_only_wall_is_passed_to_agy(self) -> None:
        sys.path.insert(0, str(RUN_NEON.parent))
        self.addCleanup(sys.path.pop, 0)
        import run_neon
        args = run_neon.parse_args(["--task", "review"])
        self.assertEqual((args.idle_timeout_seconds, args.timeout_seconds), (240, 0))
        result = self._watch("assert '--print-timeout' not in sys.argv")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self._watch("assert sys.argv[sys.argv.index('--print-timeout') + 1] == '3s'",
                             "--timeout-seconds", "2.1", "--idle-timeout-seconds", "0.5")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_live_tools_deltas_and_silent_planning_outlive_idle(self) -> None:
        result = self._watch("""
for i in range(5):
    step('tool', state='ACTIVE', tool_name='read', tool_info={'parameters': {'line': i}})
    time.sleep(.09)
    step('agent_response', state='ACTIVE', text_delta=str(i))
    time.sleep(.09)
    step('agent_response', state='DONE', step_index=i, usage={'thinking_tokens': 10})
    time.sleep(.09)
""", "--idle-timeout-seconds", ".55")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_watchdog_ignores_silence_noise_and_repeating_work(self) -> None:
        for code in (
            "time.sleep(3)",
            """
for i in range(50):
    print('debug\\n{bad json\\n{"event":"heartbeat"}\\n{"event":"init"}', flush=True)
    print(json.dumps(dict(event='step_update', step_update=dict(step_type='agent_response',
          state='ACTIVE', text_delta=str(i)))), file=sys.stderr, flush=True)
    step('agent_response', state='ACTIVE', text_delta='   ')
    time.sleep(.03)
""",
            """
for i in range(50):
    step('agent_response', state='DONE', step_index=i*2, usage={'thinking_tokens': 5})
    for state in ('ACTIVE', 'DONE'):
        step('tool', state=state, step_index=i, tool_name='read', duration_seconds=i,
             tool_info={'parameters':dict(path='a', line=2) if i % 2 else dict(line=2, path='a')})
    time.sleep(.03)
""",
            """
for i in range(50):
    step('agent_response', state='ACTIVE', text_delta='repeat')
    time.sleep(.03)
""",
        ):
            with self.subTest(code=code):
                result = self._watch(code, "--idle-timeout-seconds", ".55", "--timeout-seconds", "1.6")
                self.assertEqual(result.returncode, 124, result.stdout)
                self.assertIn("[Neon] ERROR: idle timeout after 0.55s without credible progress", result.stdout)

    def test_wall_stops_continuous_deltas(self) -> None:
        result = self._watch("""
for i in range(50):
    step('agent_response', state='ACTIVE', text_delta=str(i))
    time.sleep(.03)
""", "--idle-timeout-seconds", ".55", "--timeout-seconds", ".8")
        self.assertEqual(result.returncode, 124, result.stdout)
        self.assertIn("[Neon] ERROR: wall timeout after 0.8s", result.stdout)

    def test_streams_events_stdin_ndjson_depth_and_strips_t3_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            capture = tmp_path / "capture.json"
            fake_agy = make_fake_agy(
                tmp_path,
                f"""
import json, os, sys
raw_in = sys.stdin.read().strip()
msg = json.loads(raw_in)
__import__('pathlib').Path({str(capture)!r}).write_text(json.dumps({{
    "argv": sys.argv[1:],
    "stdin_msg": msg,
    "has_t3_override": "AGY_CLI_FORCE_FILE_TOKEN_STORAGE" in os.environ,
    "nestra_depth": os.environ.get("NESTRA_DEPTH"),
}}), encoding="utf-8")
print(json.dumps({{"event": "init", "conversation_id": "conv-123", "init": {{"model": "gemini-4-neon-high", "permission_mode": "plan"}}}}))
print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "tool", "state": "ACTIVE", "tool_name": "read_file", "tool_info": {{"parameters": {{"Path": "/tmp/a.py"}}}}}}}}))
print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "tool", "state": "DONE", "tool_name": "read_file", "duration_seconds": 0.4}}}}))
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": "Counterexample found.", "duration_seconds": 1.2, "usage": {{"input_tokens": 100, "output_tokens": 20, "thinking_tokens": 50}}}}}}))
""",
            )

            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            # This exercises standalone CLI output even when Autopilot runs the suite.
            env.pop("NESTRA_RUNTIME_RELAY", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"

            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUN_NEON),
                    "--workspace",
                    str(tmp_path),
                    "--nestra-mode",
                    "CHALLENGE",
                    "--lens",
                    "security",
                    "--mode",
                    "read-only",
                    "--task",
                    "Check edge cases.",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("=== NEON RESPONSE ===", proc.stdout)
            self.assertIn("Counterexample found.", proc.stdout)
            self.assertIn("[Neon] tool: read_file (/tmp/a.py)", proc.stdout)

            recorded = json.loads(capture.read_text(encoding="utf-8"))
            self.assertFalse(recorded["has_t3_override"])
            self.assertEqual(recorded["nestra_depth"], "1")
            argv = recorded["argv"]
            self.assertIn("--input-format", argv)
            self.assertEqual(argv[argv.index("--input-format") + 1], "stream-json")
            self.assertEqual(argv[argv.index("--mode") + 1], "plan")
            # Prompt must NOT leak into argv
            self.assertNotIn("-p", argv)
            # `--disable-slash-commands` must NOT be combined with `--mode plan`
            self.assertNotIn("--disable-slash-commands", argv)
            prompt = recorded["stdin_msg"]["message"]["content"]
            self.assertEqual(recorded["stdin_msg"]["event"], "user")
            self.assertIn("[NESTRA — DELEGATED PARTNER RUN (CHILD)]", prompt)
            self.assertIn("LENS [SECURITY]:", prompt)
            self.assertTrue(prompt.endswith("Check edge cases."))

    def test_auto_mode_disables_slash_commands_and_reads_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            capture = tmp_path / "capture.json"
            fake_agy = make_fake_agy(
                tmp_path,
                f"""
import json, sys
msg = json.loads(sys.stdin.read().strip())
__import__('pathlib').Path({str(capture)!r}).write_text(json.dumps({{"argv": sys.argv[1:], "prompt": msg["message"]["content"]}}), encoding="utf-8")
print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "agent_response", "text_delta": "Hello "}}}}))
print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "agent_response", "text_delta": "world"}}}}))
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS"}}}}))
""",
            )

            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUN_NEON),
                    "--workspace",
                    str(tmp_path),
                    "--nestra-mode",
                    "SPLIT",
                    "--mode",
                    "auto",
                    "--task-file",
                    "-",
                ],
                input="Brief from stdin\n",
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("Hello world", proc.stdout)
            recorded = json.loads(capture.read_text(encoding="utf-8"))
            self.assertEqual(recorded["argv"][recorded["argv"].index("--mode") + 1], "auto")
            self.assertIn("--disable-slash-commands", recorded["argv"])
            self.assertIn("Mode: SPLIT", recorded["prompt"])
            self.assertIn("Brief from stdin", recorded["prompt"])

    def test_recursion_guard_blocks_nested_invocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["NESTRA_DEPTH"] = "1"
            proc = subprocess.run(
                [sys.executable, str(RUN_NEON), "--workspace", tmp, "--task", "hi"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 78)
            self.assertIn("recursion guard triggered", proc.stdout)

    def test_verify_worktree_mirrors_uncommitted_changes_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
            (repo / "app.py").write_text("v = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "app.py"], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)

            # Create uncommitted edit + untracked file
            (repo / "app.py").write_text("v = 2\n", encoding="utf-8")
            (repo / "extra.txt").write_text("untracked\n", encoding="utf-8")

            capture = tmp_path / "wt_capture.json"
            fake_agy = make_fake_agy(
                tmp_path,
                f"""
import json, os, pathlib, sys
_ = sys.stdin.read()
cwd = pathlib.Path(os.getcwd())
# Modify file inside disposable worktree to verify original repo stays untouched
(cwd / "scratch.txt").write_text("temp repro", encoding="utf-8")
pathlib.Path({str(capture)!r}).write_text(json.dumps({{
    "cwd": str(cwd),
    "app_py": (cwd / "app.py").read_text(encoding="utf-8"),
    "extra_txt": (cwd / "extra.txt").read_text(encoding="utf-8"),
    "argv": sys.argv[1:],
}}), encoding="utf-8")
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": "Verified in worktree."}}}}))
""",
            )
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUN_NEON),
                    "--workspace",
                    str(repo),
                    "--verify-worktree",
                    "--task",
                    "Verify app.py",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            recorded = json.loads(capture.read_text(encoding="utf-8"))
            self.assertNotEqual(Path(recorded["cwd"]).resolve(), repo.resolve())
            self.assertEqual(recorded["app_py"], "v = 2\n")
            self.assertEqual(recorded["extra_txt"], "untracked\n")
            self.assertEqual(recorded["argv"][recorded["argv"].index("--mode") + 1], "auto")
            # Original repo must NOT have scratch.txt and disposable worktree must be gone
            self.assertFalse((repo / "scratch.txt").exists())
            self.assertFalse(Path(recorded["cwd"]).exists())

    def test_quota_error_returns_75(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_agy = make_fake_agy(
                tmp_path,
                """
import json, sys
_ = sys.stdin.read()
print(json.dumps({"event": "result", "result": {"status": "ERROR", "error": "RESOURCE_EXHAUSTED quota exceeded"}}))
sys.exit(1)
""",
            )
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            proc = subprocess.run(
                [sys.executable, str(RUN_NEON), "--workspace", str(tmp_path), "--task", "hi"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 75)

    def test_missing_binary_returns_127(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = "/nonexistent/agy"
            proc = subprocess.run(
                [sys.executable, str(RUN_NEON), "--workspace", tmp, "--task", "hi"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 127)

    def test_negotiate_mode_adds_symmetric_preamble(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            capture = tmp_path / "capture.json"
            fake_agy = make_fake_agy(
                tmp_path,
                f"""
import json, sys
msg = json.loads(sys.stdin.read().strip())
__import__('pathlib').Path({str(capture)!r}).write_text(json.dumps({{"prompt": msg["message"]["content"]}}), encoding="utf-8")
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": "SIGN_OFF: APPROVE"}}}}))
""",
            )
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUN_NEON),
                    "--workspace",
                    str(tmp_path),
                    "--nestra-mode",
                    "NEGOTIATE",
                    "--task",
                    "Evaluate cross-offer.",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            prompt = json.loads(capture.read_text(encoding="utf-8"))["prompt"]
            self.assertIn("Mode: NEGOTIATE", prompt)
            self.assertIn("SYMMETRIC PEER-TO-PEER RULE [NEGOTIATE]", prompt)

    def test_optional_intent_file_and_raw_prompt_injection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            capture = tmp_path / "capture.json"
            intent_p = tmp_path / "intent.json"
            intent_p.write_text(
                json.dumps({
                    "outcome": "Fast offline notes CLI.",
                    "requirements": [
                        {"id": "REQ-1", "text": "Save notes locally.", "source": "user", "acceptance_check": "File exists."}
                    ],
                    "non_goals": ["No cloud sync."],
                    "assumptions": [],
                }),
                encoding="utf-8",
            )
            raw_p = tmp_path / "prompt.txt"
            raw_p.write_text("    Build a fast offline notes CLI with no cloud sync.\n", encoding="utf-8")

            fake_agy = make_fake_agy(
                tmp_path,
                f"""
import json, sys
msg = json.loads(sys.stdin.read().strip())
__import__('pathlib').Path({str(capture)!r}).write_text(json.dumps({{"prompt": msg["message"]["content"]}}), encoding="utf-8")
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": "Intent audited."}}}}))
""",
            )
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUN_NEON),
                    "--workspace",
                    str(tmp_path),
                    "--nestra-mode",
                    "CHALLENGE",
                    "--intent-file",
                    str(intent_p),
                    "--raw-prompt-file",
                    str(raw_p),
                    "--task",
                    "Audit implementation.",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            prompt = json.loads(capture.read_text(encoding="utf-8"))["prompt"]
            self.assertIn("[INTENT FIDELITY CONTRACT (v0.4 — READ-ONLY AUDIT TARGET)]", prompt)
            self.assertIn("REQ-1", prompt)
            # Preserves exact leading indentation of the original raw prompt
            self.assertIn("    Build a fast offline notes CLI with no cloud sync.", prompt)

    def test_successful_response_quoting_deadline_strings_does_not_false_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_agy = make_fake_agy(
                tmp_path,
                """
import json, sys
_ = sys.stdin.read()
resp = "Bug: agy --print-timeout triggers DEADLINE_EXCEEDED/print_timeout.\\nCHALLENGE_VERDICT: FIX_REQUIRED"
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": resp}}))
""",
            )
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            proc = subprocess.run(
                [sys.executable, str(RUN_NEON), "--workspace", str(tmp_path), "--nestra-mode", "CHALLENGE", "--task", "Review."],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("CHALLENGE_VERDICT: FIX_REQUIRED", proc.stdout)

    def test_failed_status_with_deadline_exceeded_returns_timeout_124(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_agy = make_fake_agy(
                tmp_path,
                """
import json, sys
_ = sys.stdin.read()
print(json.dumps({"event": "result", "result": {"status": "ERROR", "response": "DEADLINE_EXCEEDED"}}))
""",
            )
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            proc = subprocess.run(
                [sys.executable, str(RUN_NEON), "--workspace", str(tmp_path), "--nestra-mode", "CHALLENGE", "--task", "Review."],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 124, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
