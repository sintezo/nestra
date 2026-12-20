from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
RUN_ASTRA = REPO_ROOT / "skill" / "scripts" / "run_astra.py"


def make_fake_codex(directory: Path, body: str) -> Path:
    script = directory / "fake_codex.py"
    script.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


class TestRunAstra(unittest.TestCase):
    def _watch(self, code: str, *options: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            binary = make_fake_codex(Path(tmp), """
import json, sys, time
sys.stdin.read()
def item(event, kind, **fields):
    print(json.dumps(dict(type='item.' + event, item=dict(type=kind, **fields))), flush=True)
""" + code + """
item('completed', 'agent_message', text='done')
""")
            env = dict(os.environ, NESTRA_CODEX_BIN=str(binary), NESTRA_DEPTH="0")
            # This exercises standalone CLI output even when Autopilot runs the suite.
            env.pop("NESTRA_RUNTIME_RELAY", None)
            return subprocess.run(
                [sys.executable, str(RUN_ASTRA), "--workspace", tmp, "--task", "review", *options],
                capture_output=True, text=True, timeout=5, env=env,
            )

    def test_live_event_log_and_work_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "events.jsonl"
            proc = self._watch("""
print('noise')
print('{broken')
print('{"type":"unknown"}')
print('{"type":"thread.started","thread_id":"abc"}')
print('{"type":"turn.started"}')
item('started', 'web_search', query='nestra')
item('completed', 'file_change', changes=[dict(kind='add', path='żółć.py')])
item('started', 'mcp_tool_call', server='m', tool='lookup', arguments={'id':1})
item('completed', 'mcp_tool_call', server='m', tool='lookup', result={'content':'found'})
item('completed', 'mcp_tool_call', tool='other', error={'message':'denied'})
item('completed', 'reasoning', summary=[dict(text='checking')])
item('completed', 'agent_message', phase='commentary', text='working' + chr(8232) + 'now')
item('completed', 'agent_message', phase='final_answer', text='complete')
item('completed', 'agent_message', text='   ')
item('started', 'command_execution', command='')
for i in range(4):
    item('started', 'command_execution', id=str(i), command='read file')
    item('completed', 'command_execution', id=str(i), command='read file',
         exit_code=i, aggregated_output='preview' + str(i) + 'z'*900)
print('{"type":"turn.completed"}')
""", "--event-log", str(log))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            rows = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertTrue(all(len(r["summary"]) <= 400 and r["ts"] and
                                isinstance(r["credited_progress"], bool) and r["credit_reason"] for r in rows))
            self.assertEqual([r["credit_reason"] for r in rows[:3]], ["unstructured_log"] * 3)
            self.assertTrue(all(r["credited_progress"] for r in rows[3:13]))
            self.assertEqual([r["phase"] for r in rows[11:13]], ["commentary", "final_answer"])
            self.assertEqual([r["credit_reason"] for r in rows[13:15]], ["empty_payload"] * 2)
            self.assertEqual([r["credit_reason"] for r in rows[15:23]], ["accepted"] * 2 + ["duplicate_loop"] * 6)
            self.assertEqual(rows[23]["kind"], "turn.completed")
            self.assertNotIn("checking", log.read_text())
            self.assertNotIn("checking", proc.stdout)
            for text in ("web_search", "add żółć.py", "lookup", "found", "denied", "Completed planning step",
                         "commentary", "working now", "final_answer", "exit_code=3", "preview3"):
                self.assertIn(text, proc.stdout)
                self.assertTrue(any(text in r["summary"] for r in rows), text)

    def test_event_log_refuses_symlink_before_launch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target"
            link = Path(tmp) / "link"
            link.symlink_to(target)
            proc = self._watch("raise AssertionError()", "--event-log", str(link))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("symlink", proc.stdout)
            self.assertFalse(target.exists())

    def test_idle_default_and_disabled(self) -> None:
        sys.path.insert(0, str(RUN_ASTRA.parent))
        self.addCleanup(sys.path.pop, 0)
        import run_astra
        args = run_astra.parse_args(["--task", "review"])
        self.assertEqual((args.idle_timeout_seconds, args.timeout_seconds), (240, 0))
        result = self._watch("time.sleep(.3)", "--idle-timeout-seconds", "0")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_typed_progress_outlives_idle_but_never_wall(self) -> None:
        code = """
for i in range(6):
    item('started', 'command_execution', command='read ' + str(i))
    time.sleep(.08)
    item('completed', 'agent_message', text='checked ' + str(i), phase='commentary')
    time.sleep(.08)
"""
        result = self._watch(code, "--idle-timeout-seconds", ".55")
        self.assertEqual(result.returncode, 0, result.stdout)
        result = self._watch(code, "--idle-timeout-seconds", ".55", "--timeout-seconds", ".8")
        self.assertEqual(result.returncode, 124, result.stdout)
        self.assertIn("[Astra] ERROR: wall timeout after 0.8s", result.stdout)

    def test_watchdog_ignores_silence_noise_and_repeated_commands(self) -> None:
        for code in (
            "time.sleep(3)",
            """
for i in range(50):
    print('log\\n{bad json', flush=True)
    for kind in ('thread.started', 'turn.started', 'error', 'turn.failed', 'heartbeat'):
        print(json.dumps(dict(type=kind, thread_id=str(i))), flush=True)
    item('completed', 'agent_message', text='   ')
    item('completed', 'unknown', text=str(i))
    print(json.dumps(dict(type='item.completed', item=dict(type='agent_message', text=str(i)))),
          file=sys.stderr, flush=True)
    time.sleep(.03)
""",
            """
for i in range(50):
    item('started', 'command_execution', command='same', id=str(i))
    item('completed', 'command_execution', command='same', id=str(i), exit_code=0, aggregated_output=str(i))
    time.sleep(.03)
""",
        ):
            with self.subTest(code=code):
                result = self._watch(code, "--idle-timeout-seconds", ".55", "--timeout-seconds", "1.6")
                self.assertEqual(result.returncode, 124, result.stdout)
                self.assertIn("[Astra] ERROR: idle timeout after 0.55s without credible progress", result.stdout)

    def test_sigterm_kills_resistant_group_after_leader_exits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "child.pid"
            binary = make_fake_codex(Path(tmp), f"""
import subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', '''
import os, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
open({str(pid_file)!r}, "w").write(str(os.getpid()))
time.sleep(10)
'''])
time.sleep(10)
""")
            env = dict(os.environ, NESTRA_CODEX_BIN=str(binary), NESTRA_DEPTH="0")
            with subprocess.Popen([sys.executable, str(RUN_ASTRA), "--task", "review", "--workspace", tmp],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as proc:
                try:
                    deadline = time.monotonic() + 3
                    while not pid_file.exists() and time.monotonic() < deadline:
                        time.sleep(.02)
                    pid = int(pid_file.read_text())
                finally:
                    proc.terminate()
                    proc.communicate(timeout=3)
                self.assertEqual(proc.returncode, 143)
                time.sleep(.1)
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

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

    def test_empty_typed_codex_items_do_not_refresh_idle_watchdog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_codex = make_fake_codex(
                tmp_path,
                """
import json, sys, time
_ = sys.stdin.read()
for i in range(20):
    print(json.dumps({"type": "item.started", "item": {"id": f"c{i}", "type": "command_execution", "command": "   "}}), flush=True)
    print(json.dumps({"type": "item.completed", "item": {"id": f"r{i}", "type": "reasoning", "text": ""}}), flush=True)
    time.sleep(0.05)
""",
            )
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)
            t0 = time.monotonic()
            proc = subprocess.run(
                [
                    sys.executable, str(RUN_ASTRA), "--workspace", str(tmp_path),
                    "--task", "Check.", "--idle-timeout-seconds", "0.25", "--timeout-seconds", "3",
                ],
                env=env, capture_output=True, text=True, check=False,
            )
            dur = time.monotonic() - t0
            self.assertEqual(proc.returncode, 124, proc.stdout + proc.stderr)
            self.assertLess(dur, 1.0)
            self.assertIn("idle timeout", proc.stdout)


if __name__ == "__main__":
    unittest.main()
