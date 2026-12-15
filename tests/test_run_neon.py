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
    script.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


class TestRunNeon(unittest.TestCase):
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
