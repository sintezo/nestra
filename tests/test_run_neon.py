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
    def test_streams_events_strips_t3_env_and_prepends_anti_recursion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            capture = tmp_path / "capture.json"
            fake_agy = make_fake_agy(
                tmp_path,
                f"""
import json, os, sys
Path = __import__('pathlib').Path
Path({str(capture)!r}).write_text(json.dumps({{
    "argv": sys.argv[1:],
    "has_t3_override": "AGY_CLI_FORCE_FILE_TOKEN_STORAGE" in os.environ,
}}), encoding="utf-8")
print(json.dumps({{"event": "init", "conversation_id": "conv-123", "init": {{"model": "gemini-4-neon-high", "permission_mode": "plan"}}}}))
print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "tool", "state": "ACTIVE", "tool_name": "read_file", "tool_info": {{"parameters": {{"Path": "/tmp/a.py"}}}}}}}}))
print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "tool", "state": "DONE", "tool_name": "read_file", "duration_seconds": 0.4}}}}))
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": "Counterexample found.", "duration_seconds": 1.2, "usage": {{"input_tokens": 100, "output_tokens": 20, "thinking_tokens": 50}}}}}}))
""",
            )

            env = os.environ.copy()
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
            argv = recorded["argv"]
            self.assertIn("--mode", argv)
            self.assertEqual(argv[argv.index("--mode") + 1], "plan")
            self.assertIn("--sandbox", argv)
            prompt = argv[argv.index("-p") + 1]
            self.assertIn("[NESTRA — DELEGATED PARTNER RUN (CHILD)]", prompt)
            self.assertIn("CRITICAL ANTI-RECURSION RULE", prompt)
            self.assertIn("Mode: CHALLENGE", prompt)
            self.assertTrue(prompt.endswith("Check edge cases."))

    def test_auto_mode_stdin_and_duo_alias(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            capture = tmp_path / "capture.json"
            fake_agy = make_fake_agy(
                tmp_path,
                f"""
import json, sys
__import__('pathlib').Path({str(capture)!r}).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "agent_response", "text_delta": "Hello "}}}}))
print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "agent_response", "text_delta": "world"}}}}))
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS"}}}}))
""",
            )

            env = os.environ.copy()
            env["NESTRA_AGY_BIN"] = str(fake_agy)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUN_NEON),
                    "--workspace",
                    str(tmp_path),
                    "--duo-mode",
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
            argv = json.loads(capture.read_text(encoding="utf-8"))
            self.assertEqual(argv[argv.index("--mode") + 1], "auto")
            prompt = argv[argv.index("-p") + 1]
            self.assertIn("Mode: SPLIT", prompt)
            self.assertIn("Brief from stdin", prompt)

    def test_nonzero_exit_propagates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_agy = make_fake_agy(tmp_path, "import sys\nsys.exit(7)\n")
            env = os.environ.copy()
            env["NESTRA_AGY_BIN"] = str(fake_agy)

            proc = subprocess.run(
                [sys.executable, str(RUN_NEON), "--workspace", str(tmp_path), "--task", "hi"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 7)

    def test_missing_binary_returns_127(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["NESTRA_AGY_BIN"] = "/nonexistent/agy"
            proc = subprocess.run(
                [sys.executable, str(RUN_NEON), "--workspace", tmp, "--task", "hi"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 127)


if __name__ == "__main__":
    unittest.main()
