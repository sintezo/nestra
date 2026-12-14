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
RUN_ASTRA = REPO_ROOT / "skill" / "scripts" / "run_astra.py"


def make_fake_codex(directory: Path, body: str) -> Path:
    script = directory / "fake_codex.py"
    script.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


class TestRunAstra(unittest.TestCase):
    def test_exec_read_only_depth_lens_and_cleans_output_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            capture = tmp_path / "capture.json"
            fake_codex = make_fake_codex(
                tmp_path,
                f"""
import json, os, pathlib, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
out_path = argv[argv.index("-o") + 1]
pathlib.Path(out_path).write_text("Verified defect at line 42.", encoding="utf-8")
pathlib.Path({str(capture)!r}).write_text(json.dumps({{
    "argv": argv,
    "prompt": prompt,
    "out_path": out_path,
    "nestra_depth": os.environ.get("NESTRA_DEPTH"),
}}), encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": "thr-99"}}))
print(json.dumps({{"type": "item.started", "item": {{"type": "command_execution", "command": "pytest -q"}}}}))
print(json.dumps({{"type": "item.completed", "item": {{"type": "command_execution", "exit_code": 0}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 500, "cached_input_tokens": 100, "output_tokens": 80}}}}))
""",
            )

            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUN_ASTRA),
                    "--workspace",
                    str(tmp_path),
                    "--nestra-mode",
                    "CHALLENGE",
                    "--lens",
                    "concurrency",
                    "--mode",
                    "read-only",
                    "--task",
                    "Audit auth handler.",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("=== ASTRA RESPONSE ===", proc.stdout)
            self.assertIn("Verified defect at line 42.", proc.stdout)

            recorded = json.loads(capture.read_text(encoding="utf-8"))
            self.assertEqual(recorded["nestra_depth"], "1")
            argv = recorded["argv"]
            self.assertEqual(argv[0], "exec")
            self.assertEqual(argv[argv.index("-s") + 1], "read-only")
            self.assertIn("--ephemeral", argv)
            self.assertIn("model_reasoning_effort=high", argv)
            self.assertEqual(argv[-1], "-")
            self.assertIn("[NESTRA — DELEGATED PARTNER RUN (CHILD)]", recorded["prompt"])
            self.assertIn("LENS [CONCURRENCY & STATE]:", recorded["prompt"])
            self.assertTrue(recorded["prompt"].endswith("Audit auth handler."))
            self.assertFalse(Path(recorded["out_path"]).exists())

    def test_recursion_guard_blocks_nested_invocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["NESTRA_DEPTH"] = "1"
            proc = subprocess.run(
                [sys.executable, str(RUN_ASTRA), "--workspace", tmp, "--task", "hi"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 78)
            self.assertIn("recursion guard triggered", proc.stdout)

    def test_auto_mode_worktree_and_jsonl_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            capture = tmp_path / "capture.json"
            fake_codex = make_fake_codex(
                tmp_path,
                f"""
import json, pathlib, sys
argv = sys.argv[1:]
_ = sys.stdin.read()
pathlib.Path({str(capture)!r}).write_text(json.dumps(argv), encoding="utf-8")
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": "Fallback JSONL response"}}}}))
""",
            )

            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUN_ASTRA),
                    "--workspace",
                    str(tmp_path),
                    "--nestra-mode",
                    "SPLIT",
                    "--mode",
                    "auto",
                    "--worktree",
                    "--task",
                    "Implement parser slice.",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("Fallback JSONL response", proc.stdout)
            argv = json.loads(capture.read_text(encoding="utf-8"))
            self.assertEqual(argv[argv.index("-s") + 1], "workspace-write")
            self.assertIn("--worktree", argv)

    def test_timeout_returns_124(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_codex = make_fake_codex(
                tmp_path,
                "import sys, time\n_ = sys.stdin.read()\ntime.sleep(10)\n",
            )
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUN_ASTRA),
                    "--workspace",
                    str(tmp_path),
                    "--timeout-seconds",
                    "1",
                    "--task",
                    "Slow task",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 124)

    def test_quota_turn_failed_returns_75(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_codex = make_fake_codex(
                tmp_path,
                """
import json, sys
_ = sys.stdin.read()
print(json.dumps({"type": "turn.failed", "error": {"message": "Your ChatGPT usage limit was reached."}}))
""",
            )
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.run(
                [sys.executable, str(RUN_ASTRA), "--workspace", str(tmp_path), "--task", "hi"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 75)
            self.assertIn("quota/rate limit", proc.stdout)

    def test_negotiate_mode_adds_symmetric_preamble(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            capture = tmp_path / "capture.json"
            fake_codex = make_fake_codex(
                tmp_path,
                f"""
import json, pathlib, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
out_path = argv[argv.index("-o") + 1]
pathlib.Path(out_path).write_text("SIGN_OFF: APPROVE", encoding="utf-8")
pathlib.Path({str(capture)!r}).write_text(json.dumps({{"prompt": prompt}}), encoding="utf-8")
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 10, "output_tokens": 10}}}}))
""",
            )
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUN_ASTRA),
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
            raw_p.write_text("Build a fast offline notes CLI.", encoding="utf-8")

            fake_codex = make_fake_codex(
                tmp_path,
                f"""
import json, pathlib, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
out_path = argv[argv.index("-o") + 1]
pathlib.Path(out_path).write_text("Intent audited.", encoding="utf-8")
pathlib.Path({str(capture)!r}).write_text(json.dumps({{"prompt": prompt}}), encoding="utf-8")
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 10, "output_tokens": 10}}}}))
""",
            )
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUN_ASTRA),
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
            self.assertIn("Build a fast offline notes CLI.", prompt)


if __name__ == "__main__":
    unittest.main()
