from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skill" / "scripts"
RUN_SCRIPT = SCRIPTS_DIR / "nestra_run.py"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import nestra_run as nr  # noqa: E402


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(path), check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(path), check=True)
    subprocess.run(["git", "config", "user.email", "test@local.dev"], cwd=str(path), check=True)
    (path / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(path), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(path), check=True, stdout=subprocess.DEVNULL)


def _write_plan(repo: Path, plan: dict) -> Path:
    p = repo / ".nestra" / "plan.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(plan, indent=2), encoding="utf-8")
    subprocess.run(["git", "add", ".nestra/plan.json"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "add plan"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)
    return p


def _base_plan(
    *,
    wall_s: float = 120.0,
    sessions: int = 8,
    retries: int = 3,
    session_s: float = 15.0,
    m1_risk: list[str] | None = None,
    m2_risk: list[str] | None = None,
) -> dict:
    return {
        "schema_version": "0.6",
        "goal": "Build a clean two-stage verified module.",
        "criteria": [
            {
                "id": "C1",
                "text": "m1.txt contains OK1",
                "check": [sys.executable, "-c", "from pathlib import Path; assert Path('m1.txt').read_text().strip() == 'OK1'"],
            },
            {
                "id": "C2",
                "text": "m2.txt contains OK2",
                "check": [sys.executable, "-c", "from pathlib import Path; assert Path('m2.txt').read_text().strip() == 'OK2'"],
            },
        ],
        "milestones": [
            {
                "id": "M1",
                "title": "Stage 1",
                "task": "Write m1.txt with OK1",
                "covers": ["C1"],
                "risk": m1_risk or [],
            },
            {
                "id": "M2",
                "title": "Stage 2",
                "task": "Write m2.txt with OK2",
                "covers": ["C2"],
                "risk": m2_risk or [],
            },
        ],
        "limits": {
            "wall_s": wall_s,
            "sessions": sessions,
            "retries": retries,
            "session_s": session_s,
        },
        "permissions": {
            "allowed_scope": ["worktree"],
            "allow_production_actions": False,
        },
    }


def _make_worker(tmp: Path, code: str, name: str = "worker.py") -> list[str]:
    script = tmp / name
    script.write_text(code, encoding="utf-8")
    return [sys.executable, str(script)]


class TestRuntimeEvents(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "state"
        self.evidence = self.state / "evidence"
        self.log = self.evidence / "events_M1_a1.jsonl"

    def _approve(self, review: bool = False) -> None:
        repo = self.root / "repo"
        _init_git_repo(repo)
        plan = _base_plan(retries=1, m1_risk=["auth"] if review else [])
        plan["criteria"].pop()
        plan["milestones"].pop()
        nr.approve_plan(repo_path=repo, plan_path=_write_plan(repo, plan), run_id="live", state_dir=self.state)

    def _run(self, code: str, **kwargs):
        return nr.execute_run(state_dir=self.state, is_resume=False, idle_timeout_seconds=.35,
                              worker_argv=_make_worker(self.root, code), **kwargs)

    def _active(self, events: list[dict], runtime: str) -> None:
        self._approve()
        rc, result = self._run(f"""
import json, time
from pathlib import Path
for i, event in enumerate({events!r}):
    print(json.dumps(event), flush=True)
    time.sleep(.10)
    if i == 2:
        assert len(Path({str(self.log)!r}).read_text().splitlines()) >= 2
Path('m1.txt').write_text('OK1')
""")
        self.assertEqual((rc, result["status"]), (nr.EXIT_OK, "COMPLETED"), result)
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(len(rows), len(events))
        self.assertTrue(all(r["runtime"] == runtime and r["credited_progress"] for r in rows), rows)
        log = (self.evidence / "worker_M1_a1.log").read_text()
        self.assertIn(f"RAW_LINES={len(rows)} STRUCTURED_EVENTS={len(rows)} CREDITED_PROGRESS={len(rows)}", log)

    def test_custom_codex_outlives_idle(self) -> None:
        self._active([
            dict(type="item." + phase, item=dict(type=kind, **payload))
            for phase, kind, payload in [
                ("started", "web_search", {"query": "docs"}),
                ("completed", "web_search", {"query": "docs"}),
                ("started", "command_execution", {"command": "ls"}),
                ("completed", "command_execution", {"command": "ls", "exit_code": 0, "aggregated_output": "a"}),
                ("completed", "file_change", {"changes": [{"kind": "add", "path": "a"}]}),
                ("completed", "reasoning", {"text": "review"}),
                ("completed", "agent_message", {"phase": "commentary", "text": "checking"}),
                ("completed", "agent_message", {"phase": "final_answer", "text": "done"}),
            ]
        ], "codex")

    def test_custom_agy_outlives_idle(self) -> None:
        self._active([
            dict(event="step_update", step_update=step)
            for i in range(3) for step in [
                dict(step_type="tool", state="ACTIVE", tool_name="read", tool_info={"parameters": {"line": i}}),
                dict(step_type="tool", state="DONE", tool_name="read", output=f"got {i}"),
                dict(step_type="agent_response", state="ACTIVE", text_delta=f"checked {i}"),
            ]
        ], "agy")

    def _check_warning(self, stream: Path, log: Path, name: str) -> None:
        rows = [json.loads(line) for line in stream.read_text().splitlines()]
        warnings = [r for r in rows if r["kind"] == "warning"]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(rows[1], warnings[0])
        self.assertIn(nr.UNSTRUCTURED_WARNING, warnings[0]["summary"])
        self.assertTrue(all(not r["credited_progress"] for r in rows))
        count = len(rows) - 1
        self.assertGreater(count, 1)
        self.assertIn(f"WARNING={nr.UNSTRUCTURED_WARNING}", log.read_text())
        self.assertIn(f"RAW_LINES={count} STRUCTURED_EVENTS=0 CREDITED_PROGRESS=0", log.read_text())
        entries, _ = nr._read_journal(self.state / "journal.jsonl")
        entry = next(e for e in entries if e["event"] == name)
        self.assertIn(nr.UNSTRUCTURED_WARNING, entry["note"])
        self.assertIn("--output-format stream-json", entry["note"])
        self.assertEqual(entry["evidence"]["raw_lines_seen"], count)
        self.assertEqual(entry["evidence"]["warning"], nr.UNSTRUCTURED_WARNING)

    def test_text_only_worker_warns_live_then_times_out(self) -> None:
        self._approve()
        rc, _ = self._run(f"""
import time
from pathlib import Path
for i in range(40):
    print('debug', i, flush=True)
    time.sleep(.05)
    if i == 2:
        assert 'custom_launcher_unstructured_output' in Path({str(self.log)!r}).read_text()
""")
        self.assertNotEqual(rc, nr.EXIT_OK)
        log = self.evidence / "worker_M1_a1.log"
        self.assertIn("RC=124 TIMED_OUT=True TIMEOUT_KIND=idle", log.read_text())
        self._check_warning(self.log, log, "TIMEOUT")

    def test_text_only_review_warns_and_blocks(self) -> None:
        self._approve(review=True)
        with mock.patch.dict(os.environ, NESTRA_CHALLENGE_MAX_EXTENDED_IDLE_S="0",
                             NESTRA_CHALLENGE_IDLE_TIMEOUT_S=".35"):
            rc, result = self._run("from pathlib import Path; Path('m1.txt').write_text('OK1')",
                                   challenge_argv=[sys.executable, "-c", """
import time
for i in range(40):
    print('debug', i, flush=True)
    time.sleep(.05)
"""])
        self.assertEqual(rc, nr.EXIT_BLOCKED, result)
        log = next(self.evidence.glob("challenge_M1_review_*.txt"))
        self.assertIn("RC=124 TIMEOUT=idle", log.read_text())
        self._check_warning(next(self.evidence.glob("events_M1_review_*.jsonl")), log, "BLOCKED")

    def test_wall_still_caps_custom_json_and_preserves_tuple(self) -> None:
        result = nr._run_bounded_argv(_make_worker(self.root, """
import time, json
for i in range(60):
    print(json.dumps({"event":"nestra_progress", "message":str(i)}), flush=True)
    time.sleep(.04)
"""), cwd=self.root, env=os.environ.copy(), timeout_seconds=.55, idle_timeout_seconds=.25,
            event_log_path=self.log, custom_launcher=True)
        rc, _, _, _, kind, _, _ = result
        self.assertEqual((rc, kind), (124, "wall"))
        self.assertGreater(result.telemetry["credited_progress_events"], 4)
        self.assertFalse(result.telemetry["unstructured_warning_emitted"])

    def test_mixed_protocol_noise_and_quoted_work_cannot_reset_clock(self) -> None:
        result = nr._run_bounded_argv(_make_worker(self.root, """
import json, sys
print('[Astra] command: read')
print('[Neon] tool: search')
print('{"nestra_progress":"ok"}')
print('{"event":"nestra_progress"}')
print('{"type":"item.completed","item":{"type":"agent_message","text":"ok","id":NaN}}')
print('[Neon] progress: response {"credit_reason":"accepted"}')
print('=== NEON RESPONSE ===')
print('{"nestra_progress":"quoted"}')
print('=== END NEON RESPONSE ===')
print('{"nestra_progress":"stderr"}', file=sys.stderr)
"""), cwd=self.root, env=os.environ.copy(), timeout_seconds=2, event_log_path=self.log)
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(result.telemetry["credited_progress_events"], 3)
        self.assertEqual(result.telemetry["structured_events_seen"], 4)
        self.assertEqual(result.telemetry["raw_lines_seen"], 10)
        self.assertEqual([r["kind"] for r in rows if r["credited_progress"]],
                         ["command_execution", "tool", "nestra_progress"])
        self.assertEqual([r["credited_progress"] for r in rows if r["phase"] == "stderr"], [False])

    def test_expired_watch_cannot_be_revived(self) -> None:
        watch = nr.ProgressWatchdog(0, 0, 240)
        events = nr.RuntimeEvents(watch, None)
        with mock.patch("time.monotonic", side_effect=[239, 478, 718]):
            for i, expected in enumerate(("accepted", "accepted", "expired")):
                _, _, reason = events.observe(json.dumps({"nestra_progress": str(i)}))
                self.assertEqual(reason, expected)
        self.assertEqual(watch.last_progress, 478)

    def test_symlink_refusal_before_spawn(self) -> None:
        self.evidence.mkdir(parents=True)
        target = self.root / "target"
        self.log.symlink_to(target)
        with mock.patch.object(subprocess, "Popen") as launch:
            with self.assertRaisesRegex(ValueError, "symlink"):
                nr._run_bounded_argv(["unused"], cwd=self.root, env={}, timeout_seconds=1, event_log_path=self.log)
            launch.assert_not_called()
        self.assertFalse(target.exists())


class TestMorningDigest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "state"
        self.evidence = self.state / "evidence"
        repo = self.root / "repo"
        _init_git_repo(repo)
        plan = _base_plan(m1_risk=["security"])
        plan["milestones"].pop()
        plan["criteria"].pop()
        self.approval = nr.approve_plan(repo_path=repo, plan_path=_write_plan(repo, plan),
                                        run_id="morning", state_dir=self.state)
        self.worker = _make_worker(self.root, 'from pathlib import Path; Path("m1.txt").write_text("OK1")')

    def _read(self, status: str) -> dict:
        digest = json.loads((self.evidence / "digest.json").read_text())
        current = nr.get_status(self.state)
        self.assertEqual(digest["status"], status)
        for key in ("run_id", "branch", "status", "sessions_used", "wall_used_s"):
            self.assertEqual(digest[key], current[key])
        self.assertEqual(digest["blockers"], [] if status == "COMPLETED" else [current["reason"]])
        self.assertTrue(digest["next_decision"])
        for suffix in ("md", "html"):
            body = (self.evidence / f"digest.{suffix}").read_text()
            for value in ("Morning Digest", status, digest["branch"], digest["next_decision"], *digest["commits"].values()):
                self.assertIn(value, body)
        return digest

    def test_blocked_review_then_completion_refreshes_all_formats_and_noop_is_read_only(self) -> None:
        self.assertFalse(list(self.evidence.glob("digest.*")))
        rc, _ = nr.execute_run(state_dir=self.state, is_resume=False, worker_argv=self.worker,
                               challenge_argv=[sys.executable, "-c", "raise SystemExit(75)"])
        self.assertEqual(rc, nr.EXIT_BLOCKED)
        blocked = self._read("BLOCKED")
        self.assertEqual(blocked["commits"], {})
        self.assertEqual(blocked["challenge"][0]["reason"], "challenge_unavailable_rc_75")

        image = """living_eyes_<img src=x onerror="alert('x')">&.png"""
        (self.evidence / image).touch()
        (self.evidence / "living_eyes_link.png").symlink_to(self.root / "worker.py")
        (self.evidence / "living_eyes_dir.png").mkdir()
        (self.evidence / "unrelated.png").touch()
        rc, result = nr.execute_run(state_dir=self.state, is_resume=True, worker_argv=self.worker,
                                    challenge_argv=[sys.executable, "-c", "print('CHALLENGE_VERDICT: APPROVE')"])
        self.assertEqual(rc, nr.EXIT_OK, result)
        done = self._read("COMPLETED")
        self.assertEqual(done["commits"], {"M1": result["final_commit_sha"]})
        self.assertEqual(done["tests"][-1]["event"], "FINAL_VERIFY_PASS")
        self.assertEqual(done["tests"][-1]["passed_checks"], 1)
        self.assertEqual(done["challenge"][-1]["event"], "CHALLENGE_PASS")
        self.assertEqual(done["living_eyes"], [image])
        page = (self.evidence / "digest.html").read_text()
        self.assertNotIn("<img", page)
        self.assertIn("&lt;img src=x onerror=&quot;alert(&#x27;x&#x27;)&quot;&gt;&amp;.png", page)
        with mock.patch.object(nr, "_write_morning_digest") as writer:
            self.assertTrue(nr.execute_run(state_dir=self.state, is_resume=True)[1]["noop"])
            writer.assert_not_called()

    def test_refuses_symlinks_without_publishing_partial_digest(self) -> None:
        external = self.root / "outside"
        external.mkdir()
        target = external / "keep"
        target.write_text("unchanged")
        entries = [{"event": "BLOCKED", "note": "stop"}]
        for name in ("digest.json", "digest.md", "digest.html"):
            with self.subTest(name=name):
                link = self.evidence / name
                link.symlink_to(target)
                with self.assertRaisesRegex(ValueError, "symlink"):
                    nr._write_morning_digest(self.state, self.approval, entries)
                self.assertTrue(link.is_symlink())
                self.assertEqual(target.read_text(), "unchanged")
                link.unlink()
                self.assertEqual(list(self.evidence.iterdir()), [])
        self.evidence.rmdir()
        self.evidence.symlink_to(external)
        with self.assertRaisesRegex(ValueError, "symlink"):
            nr._write_morning_digest(self.state, self.approval, entries)
        self.assertEqual(list(external.iterdir()), [target])

    def test_staging_failure_preserves_previous_digest(self) -> None:
        previous = [{"event": "INTERRUPTED", "note": "SIGINT"}]
        nr._write_morning_digest(self.state, self.approval, previous)
        before = {p.name: p.read_bytes() for p in self.evidence.iterdir()}
        with mock.patch.object(nr.os, "fsync", side_effect=[None, None, OSError("disk full")]):
            with self.assertRaisesRegex(OSError, "disk full"):
                nr._write_morning_digest(self.state, self.approval, previous + [{"event": "COMPLETED"}])
        self.assertEqual({p.name: p.read_bytes() for p in self.evidence.iterdir()}, before)


class TestAbsoluteDeadline(unittest.TestCase):
    deadline = "2030-01-01T00:00:00Z"
    cutoff = datetime(2030, 1, 1, tzinfo=timezone.utc).timestamp()

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "state"
        self.plan = _base_plan()
        self.plan["milestones"].pop()
        self.plan["criteria"].pop()
        self.worker = _make_worker(self.root, 'from pathlib import Path; Path("m1.txt").write_text("OK1")')

    def _approve(self, deadline: str) -> None:
        repo = self.root / "repo"
        _init_git_repo(repo)
        self.plan["limits"]["deadline_utc"] = deadline
        nr.approve_plan(repo_path=repo, plan_path=_write_plan(repo, self.plan),
                        run_id="deadline", state_dir=self.state)

    def _assert_stopped(self, outcome: tuple, sessions: int) -> None:
        rc, result = outcome
        self.assertEqual((rc, result["status"]), (nr.EXIT_BUDGET, "BUDGET_EXHAUSTED"), result)
        self.assertEqual(result["reason"], "deadline_utc_exhausted")
        status = nr.get_status(self.state)
        self.assertEqual(status["status"], result["status"])
        self.assertIn("deadline_utc", status["reason"])
        self.assertEqual(status["sessions_used"], sessions)
        self.assertEqual(status["wall_used_s"], result["wall_used_s"])

    def test_precheck_timeout_blocks_without_spending_a_session_or_claiming_exhaustion(self) -> None:
        self.plan["limits"]["wall_s"] = 600
        self.plan["criteria"][0].update(behavioral=True, check=[sys.executable, "-c", "import time; time.sleep(3)"])
        self._approve(self.deadline)
        with mock.patch.object(nr, "_CHECK_TIMEOUT_S", 0.15):
            rc, result = nr.execute_run(state_dir=self.state, is_resume=False, worker_argv=self.worker)
        self.assertEqual((rc, result["status"], result["reason"]),
                         (nr.EXIT_BLOCKED, "BLOCKED", "base_red_check_timeout"))
        status = nr.get_status(self.state)
        self.assertEqual(status["sessions_used"], 0)
        self.assertIn("timed out", status["reason"])
        self.assertNotIn("wall_s", status["reason"])
        events, _ = nr._read_journal(self.state / "journal.jsonl")
        self.assertEqual([e["event"] for e in events], ["APPROVED", "BLOCKED"])
        self.assertTrue(events[-1]["evidence"]["results"][0]["timed_out"])
        self.assertGreater(status["wall_used_s"], 0)
        self.assertEqual(status["wall_used_s"], events[-1]["elapsed_s"])

    def test_precheck_spending_remaining_wall_time_exhausts_run(self) -> None:
        self.plan["limits"]["wall_s"] = 0.25
        self.plan["criteria"][0].update(behavioral=True, check=[sys.executable, "-c", "import time; time.sleep(3)"])
        self._approve(self.deadline)
        rc, result = nr.execute_run(state_dir=self.state, is_resume=False, worker_argv=self.worker)
        self.assertEqual((rc, result["reason"]), (nr.EXIT_BUDGET, "wall_s_exhausted"))
        self.assertEqual(result["sessions_used"], 0)

    def test_precheck_spending_remaining_deadline_exhausts_run(self) -> None:
        self.plan["criteria"][0]["behavioral"] = True
        self._approve(self.deadline)
        with mock.patch.object(nr.time, "time", return_value=self.cutoff - 3) as clock:
            def expire(argv, **kwargs):
                clock.return_value = self.cutoff
                return nr.BoundedResult(124, "", "", 3.0, "wall", False, None)

            with mock.patch.object(nr, "_run_bounded_argv", side_effect=expire):
                self._assert_stopped(nr.execute_run(state_dir=self.state, is_resume=False,
                                                    worker_argv=self.worker), 0)

    def test_final_check_timeout_is_not_run_exhaustion(self) -> None:
        self._approve(self.deadline)
        verify = nr._run_verification_checks

        def timeout_final(**kwargs):
            if kwargs["include_all_criteria"]:
                return {"ok": False, "timed_out": True, "elapsed_s": 1.0,
                        "results": [{"key": "criterion:C1", "ok": False, "timed_out": True}]}
            return verify(**kwargs)

        with mock.patch.object(nr, "_run_verification_checks", side_effect=timeout_final):
            rc, result = nr.execute_run(state_dir=self.state, is_resume=False, worker_argv=self.worker)
        self.assertEqual((rc, result["reason"]), (nr.EXIT_BLOCKED, "final_check_timeout"))

    def test_living_eyes_timeout_is_not_run_exhaustion(self) -> None:
        self.plan["criteria"][0]["living_eyes_url"] = "http://localhost/"
        self._approve(self.deadline)
        run = nr._run_bounded_argv

        def timeout_eyes(argv, **kwargs):
            if "eyes" in argv:
                self.assertEqual(kwargs["timeout_seconds"], 30.0)
                return nr.BoundedResult(124, "", "", 30.0, "wall", False, None)
            return run(argv, **kwargs)

        with mock.patch.object(nr, "_run_bounded_argv", side_effect=timeout_eyes):
            rc, result = nr.execute_run(state_dir=self.state, is_resume=False, worker_argv=self.worker)
        self.assertEqual((rc, result["status"]), (nr.EXIT_BLOCKED, "BLOCKED"))
        self.assertIn("Living Eyes timed out", nr.get_status(self.state)["reason"])

    def test_deadline_validation_and_legacy_limits(self) -> None:
        self.assertEqual(nr.normalize_and_validate_plan(self.plan)["limits"], self.plan["limits"])
        for value in (None, True, 0, "", "2030-01-01", "2030-02-29T00:00:00Z",
                      "2030-01-01T25:00:00Z", "2030-01-01T00:00:00", "2030-01-01T00:00:00+02:00"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "limits.deadline_utc"):
                self.plan["limits"]["deadline_utc"] = value
                nr.normalize_and_validate_plan(self.plan)
        for value in ("2032-02-29T00:00:00Z", "2032-02-29T00:00:00.5+00:00"):
            self.plan["limits"]["deadline_utc"] = value
            self.assertEqual(nr.normalize_and_validate_plan(self.plan)["limits"]["deadline_utc"], value)

    def test_expired_deadline_run_and_resume_never_start(self) -> None:
        self._approve("2000-01-01T00:00:00Z")
        with mock.patch.object(nr, "_run_bounded_argv") as launch:
            for resume in (False, True):
                self._assert_stopped(nr.execute_run(state_dir=self.state, is_resume=resume,
                                                    worker_argv=self.worker), 0)
            launch.assert_not_called()

    def _assert_blocked(self, outcome: tuple, reason: str) -> None:
        rc, result = outcome
        self.assertEqual((rc, result["status"]), (nr.EXIT_BLOCKED, "BLOCKED"), result)
        self.assertIn(reason, result["reason"])
        status = nr.get_status(self.state)
        self.assertEqual(status["status"], "BLOCKED")
        self.assertIn(reason, status["reason"])
        events = nr._read_journal(self.state / "journal.jsonl")[0]
        self.assertNotIn("BUDGET_EXHAUSTED", [e["event"] for e in events])

    def test_expired_run_and_resume_preserve_plan_tamper_block(self) -> None:
        self._approve("2000-01-01T00:00:00Z")
        (self.state / "worktree" / ".nestra" / "plan.json").write_text("{}")
        with mock.patch.object(nr, "_run_bounded_argv") as launch:
            for resume in (False, True):
                outcome = nr.execute_run(state_dir=self.state, is_resume=resume, worker_argv=self.worker)
                self._assert_blocked(outcome, "plan_tamper")
            launch.assert_not_called()
        self.assertEqual(nr.get_status(self.state)["sessions_used"], 0)

    def _verify_at_deadline(self, check: list[str], reason: str, *, recovery: bool = False) -> None:
        self.plan["criteria"][0]["check"] = check
        self._approve(self.deadline)
        if recovery:
            # Simulate a crash after START with dirty work awaiting recovery verification.
            nr._append_journal_entry(self.state / "journal.jsonl", {
                "seq": 2, "event": "START", "milestone": "M1", "attempt": 1,
            })
            (self.state / "worktree" / "m1.txt").write_text("OK1")
        run = nr._run_bounded_argv
        with mock.patch.object(nr.time, "time", return_value=self.cutoff - 3) as clock:
            def launch(argv, **kwargs):
                result = run(argv, **kwargs)
                if argv == check:
                    self.assertEqual(result.rc, 0, result.stderr)
                    clock.return_value = self.cutoff
                return result

            with mock.patch.object(nr, "_run_bounded_argv", side_effect=launch) as calls:
                outcome = nr.execute_run(state_dir=self.state, is_resume=recovery, worker_argv=self.worker)
                self._assert_blocked(outcome, reason)
                self.assertEqual([c.args[0] for c in calls.call_args_list],
                                 [check] if recovery else [self.worker, check])
            with mock.patch.object(nr, "_run_bounded_argv") as retry:
                outcome = nr.execute_run(state_dir=self.state, is_resume=True, worker_argv=self.worker)
                self._assert_blocked(outcome, reason)
                retry.assert_not_called()

    def test_expiry_during_verify_preserves_plan_tamper_block(self) -> None:
        self._verify_at_deadline(
            [sys.executable, "-c", "from pathlib import Path; Path('.nestra/plan.json').write_text('{}')"],
            "plan_tamper",
        )

    def test_expiry_during_post_timeout_verify_preserves_scope_block(self) -> None:
        self.worker = [sys.executable, "-c", "raise SystemExit(124)"]
        self.plan["permissions"]["allowed_scope"] = ["m1.txt"]
        self._verify_at_deadline(
            [sys.executable, "-c", "from pathlib import Path; Path('outside.txt').touch()"],
            "scope_violation",
        )

    def test_expiry_during_recovery_verify_preserves_branch_block(self) -> None:
        self._verify_at_deadline(["git", "checkout", "--detach"], "branch_mismatch", recovery=True)

    def test_future_deadline_clamps_all_stages_and_completed_resume_is_noop(self) -> None:
        self.plan["milestones"][0]["risk"] = ["auth"]
        self.plan["criteria"][0]["living_eyes_url"] = "http://localhost/"
        self._approve(self.deadline)
        review = [sys.executable, "-c", "print('CHALLENGE_VERDICT: APPROVE')"]
        run = nr._run_bounded_argv
        stages = []

        def launch(argv, **kwargs):
            self.assertGreater(kwargs["timeout_seconds"], 0)
            self.assertLessEqual(kwargs["timeout_seconds"], 3.5)
            self.assertEqual(kwargs["deadline_ts"], self.cutoff)
            if "eyes" in argv:
                stages.append("eyes")
                return nr.BoundedResult(0, "{}", "", 0.01, None, False, None)
            stages.append("worker" if argv == self.worker else "challenge" if argv == review else "verify")
            return run(argv, **kwargs)

        with mock.patch.object(nr.time, "time", return_value=self.cutoff - 3.5) as clock, \
                mock.patch.object(nr, "_run_bounded_argv", side_effect=launch):
            rc, result = nr.execute_run(state_dir=self.state, is_resume=False,
                                        worker_argv=self.worker, challenge_argv=review)
            self.assertEqual((rc, result["status"]), (nr.EXIT_OK, "COMPLETED"), result)
            clock.return_value = self.cutoff
            rc, result = nr.execute_run(state_dir=self.state, is_resume=True, worker_argv=self.worker)
            self.assertTrue(result["noop"])
        self.assertEqual(stages, ["worker", "verify", "challenge", "verify", "eyes"])

    def test_expiry_between_checks_skips_next_check_and_review(self) -> None:
        self.plan["milestones"][0].update(check=[sys.executable, "-c", "pass"], risk=["auth"])
        self._approve(self.deadline)
        run = nr._run_bounded_argv
        with mock.patch.object(nr.time, "time", return_value=self.cutoff - 3) as clock:
            def launch(argv, **kwargs):
                result = run(argv, **kwargs)
                if argv == self.plan["milestones"][0]["check"]:
                    clock.return_value = self.cutoff
                return result

            with mock.patch.object(nr, "_run_bounded_argv", side_effect=launch) as calls:
                self._assert_stopped(nr.execute_run(state_dir=self.state, is_resume=False,
                                                    worker_argv=self.worker, challenge_argv=self.worker), 1)
                self.assertEqual(calls.call_count, 2)
        events = nr._read_journal(self.state / "journal.jsonl")[0]
        self.assertNotIn("VERIFY_FAIL", [e["event"] for e in events])
        self.assertTrue(events[-1]["evidence"]["timed_out"])

    def test_expired_at_subprocess_boundary_refuses_launch(self) -> None:
        with mock.patch.object(nr.time, "time", return_value=self.cutoff), \
                mock.patch.object(nr.subprocess, "Popen") as popen:
            result = nr._run_bounded_argv(self.worker, cwd=self.root, env={}, timeout_seconds=30,
                                          deadline_ts=self.cutoff)
            popen.assert_not_called()
            self.assertTrue(result.wall_timed_out)

    def test_running_worker_stops_at_deadline_and_preserves_partial_work(self) -> None:
        self._approve(self.deadline)
        worker = _make_worker(self.root, '''
from pathlib import Path
import time
Path("partial").touch()
time.sleep(5)
Path("late").touch()
''')
        # Start a short real countdown only at launch, independent of Git setup speed.
        run = nr._run_bounded_argv
        with mock.patch.object(nr.time, "time", return_value=self.cutoff - 3) as clock:
            def launch(argv, **kwargs):
                start = time.monotonic()
                clock.side_effect = lambda: self.cutoff - 0.5 + (time.monotonic() - start)
                return run(argv, **kwargs)

            with mock.patch.object(nr, "_run_bounded_argv", side_effect=launch) as calls:
                self._assert_stopped(nr.execute_run(state_dir=self.state, is_resume=False, worker_argv=worker), 1)
                calls.assert_called_once()
        self.assertTrue((self.state / "worktree" / "partial").exists())
        self.assertFalse((self.state / "worktree" / "late").exists())
        self.assertLess(nr.get_status(self.state)["wall_used_s"], 2)


class TestQuotaBackoff(unittest.TestCase):
    quota = [sys.executable, "-c", "raise SystemExit(75)"]
    success = [sys.executable, "-c", 'from pathlib import Path; Path("m1.txt").write_text("OK1")']

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "state"
        self.plan = _base_plan(retries=6)
        self.plan["milestones"].pop()
        self.plan["criteria"].pop()

    def _approve(self, **limits) -> None:
        repo = self.root / "repo"
        _init_git_repo(repo)
        self.plan["limits"].update(limits)
        nr.approve_plan(repo_path=repo, plan_path=_write_plan(repo, self.plan),
                        run_id="quota", state_dir=self.state)

    def _events(self, name: str) -> list[dict]:
        entries, _ = nr._read_journal(self.state / "journal.jsonl")
        self.assertEqual(nr.get_status(self.state)["wall_used_s"],
                         round(sum(e.get("elapsed_s", 0) for e in entries), 3))
        return [e for e in entries if e["event"] == name]

    def test_validate_optional_limits(self) -> None:
        for key, values in (
            ("quota_backoff_s", (None, True, 0, -1, "1", float("inf"), float("nan"))),
            ("max_quota_retries", (None, False, -1, 0.5, 1.0, "2")),
        ):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, "limits." + key):
                    plan = _base_plan()
                    plan["limits"][key] = value
                    nr.normalize_and_validate_plan(plan)

    def test_default_retry_cap_survives_resume_without_stagnation(self) -> None:
        self._approve()
        with mock.patch.object(nr, "_sleep_quota_backoff", return_value=30.0) as sleep:
            for resume in (False, True):
                rc, result = nr.execute_run(state_dir=self.state, is_resume=resume, worker_argv=self.quota)
                self.assertEqual(rc, nr.EXIT_BUDGET, result)
                self.assertEqual(result["reason"], "max_quota_retries_exhausted")
                self.assertEqual(result["sessions_used"], 3)
                self.assertEqual(result["wall_used_s"], nr.get_status(self.state)["wall_used_s"])
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [30.0, 30.0])
        self.assertEqual(len(self._events("QUOTA_BACKOFF")), 2)
        self.assertFalse(self._events("VERIFY_FAIL"))

    def test_zero_retries_blocks_even_if_worker_left_passing_files(self) -> None:
        self._approve(max_quota_retries=0)
        worker = [*self.success[:2], self.success[2] + "; raise SystemExit(75)"]
        for resume in (False, True):
            rc, result = nr.execute_run(state_dir=self.state, is_resume=resume, worker_argv=worker)
            self.assertEqual(rc, nr.EXIT_BUDGET, result)
            self.assertEqual(result["sessions_used"], 1)
        self.assertFalse(self._events("QUOTA_BACKOFF"))
        self.assertFalse(self._events("VERIFY_PASS"))

    def test_trailer_commit_cannot_bypass_quota_limit_on_resume(self) -> None:
        self._approve(max_quota_retries=0)
        worker = _make_worker(self.root, r"""
import subprocess
from pathlib import Path
Path("m1.txt").write_text("OK1")
subprocess.run(["git", "add", "m1.txt"], check=True)
subprocess.run(["git", "commit", "-m", "partial\n\nNestra-Run: quota\nNestra-Milestone: M1\nNestra-Attempt: 1"], check=True)
raise SystemExit(75)
""")
        for resume in (False, True):
            rc, result = nr.execute_run(state_dir=self.state, is_resume=resume, worker_argv=worker)
            self.assertEqual(rc, nr.EXIT_BUDGET, result)
            self.assertEqual(result["reason"], "max_quota_retries_exhausted")
        self.assertFalse(self._events("RECONCILED_DONE"))
        self.assertFalse(self._events("VERIFY_PASS"))

    def _interrupt_backoff(self, worker, challenge=None) -> None:
        real_sleep = time.sleep

        def interrupt_slice(seconds):
            real_sleep(seconds)
            if seconds == 0.1:
                os.kill(os.getpid(), signal.SIGINT)

        with mock.patch.object(nr.time, "sleep", side_effect=interrupt_slice):
            rc, result = nr.execute_run(state_dir=self.state, is_resume=False, worker_argv=worker,
                                        challenge_argv=challenge)
        self.assertEqual(rc, nr.EXIT_INTERRUPTED, result)

    def test_sigint_charges_partial_wait_and_resume_finishes_only_remainder(self) -> None:
        self._approve(quota_backoff_s=0.4, max_quota_retries=1)
        worker = _make_worker(self.root, 'from pathlib import Path; Path("m1.txt").touch(); raise SystemExit(75)')
        self._interrupt_backoff(worker)
        first, = self._events("QUOTA_BACKOFF")
        self.assertGreaterEqual(first["elapsed_s"], 0.09)
        self.assertLess(first["elapsed_s"], 0.4)
        self.assertEqual(nr.get_status(self.state)["sessions_used"], 1)

        rc, result = nr.execute_run(state_dir=self.state, is_resume=True, worker_argv=self.success)
        self.assertEqual(rc, nr.EXIT_OK, result)
        self.assertEqual(result["sessions_used"], 2)
        self.assertFalse(self._events("VERIFY_FAIL"))
        waits = self._events("QUOTA_BACKOFF")
        self.assertEqual(len(waits), 2)
        self.assertAlmostEqual(sum(e["elapsed_s"] for e in waits), 0.4, delta=0.05)
        self.assertEqual(result["wall_used_s"], nr.get_status(self.state)["wall_used_s"])

    def test_resume_retries_quota_before_rechallenging_unchanged_diff(self) -> None:
        self.plan["milestones"][0]["risk"] = ["security"]
        self._approve(quota_backoff_s=0.2, max_quota_retries=1)
        worker = _make_worker(self.root, """
import os
from pathlib import Path
attempt = int(os.environ["NESTRA_ATTEMPT"])
if attempt == 2:
    raise SystemExit(75)
Path("m1.txt").write_text("OK1")
if attempt == 3:
    Path("fixed.txt").touch()
""")
        review = _make_worker(self.root, """
from pathlib import Path
print("CHALLENGE_VERDICT: APPROVE" if Path("fixed.txt").exists() else "CHALLENGE_VERDICT: FIX_REQUIRED")
""", "review.py")
        self._interrupt_backoff(worker, review)
        rc, result = nr.execute_run(state_dir=self.state, is_resume=True, worker_argv=worker,
                                    challenge_argv=review)
        self.assertEqual(rc, nr.EXIT_OK, result)
        self.assertEqual([e["attempt"] for e in self._events("CHALLENGE_FAIL")], [1])
        self.assertEqual([e["attempt"] for e in self._events("CHALLENGE_PASS")], [3])
        self.assertFalse(self._events("STALLED"))

    def test_quota_inside_resume_never_commits_passing_partial_work(self) -> None:
        self._approve(quota_backoff_s=0.01)
        worker = _make_worker(self.root, """
import os
from pathlib import Path
Path("m1.txt").write_text("OK1")
if os.environ["NESTRA_ATTEMPT"] == "1":
    raise SystemExit(75)
""")
        rc, result = nr.execute_run(state_dir=self.state, is_resume=True, worker_argv=worker)
        self.assertEqual(rc, nr.EXIT_OK, result)
        self.assertEqual([e["attempt"] for e in self._events("DONE")], [2])

    def test_wait_clamped_to_wall_and_not_repeated_on_resume(self) -> None:
        self._approve(wall_s=0.35, quota_backoff_s=1)
        worker = nr.BoundedResult(75, "", "", 0.15, None, False, None)
        with mock.patch.object(nr, "_run_bounded_argv", return_value=worker) as launch:
            for resume in (False, True):
                rc, result = nr.execute_run(state_dir=self.state, is_resume=resume, worker_argv=self.quota)
                self.assertEqual(rc, nr.EXIT_BUDGET, result)
                self.assertEqual(result["reason"], "wall_s_exhausted")
                self.assertAlmostEqual(result["wall_used_s"], 0.35, delta=0.05)
            launch.assert_called_once()
        wait, = self._events("QUOTA_BACKOFF")
        self.assertAlmostEqual(wait["elapsed_s"], 0.2, delta=0.05)

    def test_scope_violation_during_backoff_precedes_wall_stop_even_on_resume(self) -> None:
        self.plan["permissions"]["allowed_scope"] = ["m1.txt"]
        self._approve(wall_s=0.35, quota_backoff_s=1)
        worker = nr.BoundedResult(75, "", "", 0.15, None, False, None)

        def unexpected_edit(*args):
            (self.state / "worktree" / "outside.txt").touch()
            return 0.2

        with mock.patch.object(nr, "_run_bounded_argv", return_value=worker) as launch, \
                mock.patch.object(nr, "_sleep_quota_backoff", side_effect=unexpected_edit) as sleep:
            for resume in (False, True):
                rc, result = nr.execute_run(state_dir=self.state, is_resume=resume, worker_argv=self.quota)
                self.assertEqual(rc, nr.EXIT_BLOCKED, result)
                self.assertIn("scope_violation", result["reason"])
                self.assertEqual(nr.get_status(self.state)["status"], "BLOCKED")
            sleep.assert_called_once()
            launch.assert_called_once()
        self.assertFalse(self._events("BUDGET_EXHAUSTED"))
        self.assertEqual(len(self._events("START")), 1)

    def test_scope_violation_on_resume_prevents_remaining_wait(self) -> None:
        self.plan["permissions"]["allowed_scope"] = ["m1.txt"]
        self._approve(quota_backoff_s=1)
        self._interrupt_backoff(self.quota)
        (self.state / "worktree" / "outside.txt").touch()
        with mock.patch.object(nr, "_sleep_quota_backoff", return_value=0.9) as sleep:
            rc, result = nr.execute_run(state_dir=self.state, is_resume=True, worker_argv=self.success)
            self.assertEqual(rc, nr.EXIT_BLOCKED, result)
            self.assertIn("scope_violation", result["reason"])
            sleep.assert_not_called()
        self.assertEqual(len(self._events("START")), 1)

    def test_deadline_rechecked_between_slices(self) -> None:
        self._approve(deadline_utc=TestAbsoluteDeadline.deadline, quota_backoff_s=1)
        cutoff = TestAbsoluteDeadline.cutoff
        worker = nr.BoundedResult(75, "", "", 0.15, None, False, None)
        with mock.patch.object(nr, "_run_bounded_argv", return_value=worker) as launch, \
                mock.patch.object(nr, "time", wraps=time) as clock:
            clock.time.return_value = cutoff - 5
            clock.sleep.side_effect = lambda _: setattr(clock.time, "return_value", cutoff)
            rc, result = nr.execute_run(state_dir=self.state, is_resume=False, worker_argv=self.quota)
            self.assertEqual(rc, nr.EXIT_BUDGET, result)
            self.assertEqual(result["reason"], "deadline_utc_exhausted")
            clock.sleep.assert_called_once_with(0.1)
            launch.assert_called_once()
        self.assertEqual(len(self._events("QUOTA_BACKOFF")), 1)

    def test_review_quota_remains_fail_closed(self) -> None:
        self.plan["milestones"][0]["risk"] = ["security"]
        self._approve(quota_backoff_s=0.01)
        rc, result = nr.execute_run(state_dir=self.state, is_resume=False, worker_argv=self.success,
                                    challenge_argv=self.quota)
        self.assertEqual(rc, nr.EXIT_BLOCKED, result)
        self.assertEqual(result["reason"], "challenge_unavailable_rc_75")
        self.assertFalse(self._events("QUOTA_BACKOFF"))
        self.assertFalse(self._events("DONE"))


class TestChallengeWatchdog(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "state"
        self.calls = self.root / "calls"
        env = mock.patch.dict(os.environ, NESTRA_CHALLENGE_IDLE_TIMEOUT_S=".22",
                              NESTRA_CHALLENGE_MAX_EXTENDED_IDLE_S="2", NESTRA_DEPTH="0")
        env.start()
        self.addCleanup(env.stop)

    def _approve(self, wall: float = 6) -> None:
        repo = self.root / "repo"
        _init_git_repo(repo)
        plan = _base_plan(wall_s=wall, m1_risk=["auth"])
        plan["criteria"].pop()
        plan["milestones"].pop()
        nr.approve_plan(repo_path=repo, plan_path=_write_plan(repo, plan), run_id="watch", state_dir=self.state)
        self.options = dict(
            state_dir=self.state, is_resume=False,
            worker_argv=_make_worker(self.root, 'from pathlib import Path; Path("m1.txt").write_text("OK1")'),
            challenge_justify_argv=[sys.executable, "-c", """
import sys, time
assert 'Milestone M1' in sys.stdin.read()
time.sleep(.03)
print('RETRY_REQUEST_IDLE_S: 1')
print('RETRY_REASON: trace the transaction through both branches')
"""],
            challenge_approver_argv=[sys.executable, "-c", """
import sys, time
prompt = sys.stdin.read()
assert 'remaining_wall_s=' in prompt and 'trace the transaction' in prompt
time.sleep(.03)
print('RETRY_APPROVAL: APPROVE')
"""],
        )

    def _review(self, code: str) -> list[str]:
        return [sys.executable, "-c", f"""
import json, os, sys, time
idle = float(os.environ['NESTRA_CHALLENGE_IDLE_TIMEOUT_S'])
with open({str(self.calls)!r}, 'a') as log:
    print(idle, file=log)
{code}
print('CHALLENGE_VERDICT: APPROVE')
"""]

    def _events(self) -> list[dict]:
        return nr._read_journal(self.state / "journal.jsonl")[0]

    def test_activity_can_outlive_idle(self) -> None:
        self._approve()
        review = self._review("""
for i in range(10):
    print(json.dumps({'nestra_progress': str(i)}) if i < 5 else '[Neon] tool: read ' + str(i), flush=True)
    time.sleep(.07)
""")
        rc, result = nr.execute_run(**self.options, challenge_argv=review)
        self.assertEqual((rc, result["status"]), (nr.EXIT_OK, "COMPLETED"), result)
        self.assertEqual(self.calls.read_text().splitlines(), ["0.22"])

    def test_wall_stops_progress_without_extension(self) -> None:
        self._approve(wall=.8)
        review = self._review("""
for i in range(60):
    print(json.dumps({'nestra_progress': str(i)}), flush=True)
    time.sleep(.04)
""")
        rc, result = nr.execute_run(**self.options, challenge_argv=review)
        self.assertEqual((rc, result["status"]), (nr.EXIT_BUDGET, "BUDGET_EXHAUSTED"), result)
        self.assertFalse(any("RETRY" in e["event"] for e in self._events()))
        self.assertEqual(self.calls.read_text().splitlines(), ["0.22"])

    def test_spam_and_rejection_fail_closed(self) -> None:
        self._approve()
        review = self._review("""
for i in range(50):
    print('debug', i, flush=True)
    print(json.dumps({'nestra_progress': str(i)}), file=sys.stderr, flush=True)
    print(json.dumps({'nestra_progress': 'same'}), flush=True)
    time.sleep(.03)
""")
        self.options["challenge_approver_argv"] = [sys.executable, "-c", "print('RETRY_APPROVAL: REJECT')"]
        rc, result = nr.execute_run(**self.options, challenge_argv=review)
        self.assertEqual((rc, result["status"]), (nr.EXIT_BLOCKED, "BLOCKED"), result)
        self.assertEqual(result["reason"], "challenge_idle_timed_out_rc_124")
        self.assertIn("CHALLENGE_RETRY_REJECTED", [e["event"] for e in self._events()])
        self.assertEqual(self.calls.read_text().splitlines(), ["0.22"])

    def test_cli_one_extension_charges_every_stage(self) -> None:
        self._approve()
        self.options["challenge_argv"] = self._review("time.sleep(.4)")
        cmd = [sys.executable, str(RUN_SCRIPT), "run", "--state-dir", str(self.state), "--json"]
        for key, value in self.options.items():
            if key.endswith("_argv"):
                cmd.extend(["--" + key.replace("_", "-"), json.dumps(value)])
        proc = subprocess.run(cmd, text=True, capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(self.calls.read_text().splitlines(), ["0.22", "1.0"])
        entries = self._events()
        stages = [e for e in entries if e["event"].startswith("CHALLENGE_")]
        self.assertEqual([e["event"] for e in stages], [
            "CHALLENGE_IDLE_TIMEOUT", "CHALLENGE_RETRY_REQUEST", "CHALLENGE_RETRY_APPROVED", "CHALLENGE_PASS",
        ])
        self.assertEqual(stages[2]["evidence"]["requested_idle_s"], 1)
        self.assertIn("transaction", stages[2]["evidence"]["reason"])
        self.assertGreater(stages[2]["evidence"]["remaining_wall_s"], 1)
        self.assertTrue(all(e["elapsed_s"] >= .03 for e in stages))
        paths = {Path(e["evidence"]["evidence_file"]) for e in stages}
        self.assertEqual(len(paths), 4)
        self.assertTrue(all(path.exists() for path in paths))
        self.assertAlmostEqual(result["wall_used_s"], sum(e["elapsed_s"] for e in entries), places=3)
        self.assertLess(result["wall_used_s"], 6)

    def test_extended_timeout_blocks_and_resume_cannot_approve_again(self) -> None:
        self._approve()
        review = self._review("time.sleep(3)")
        for resume in (False, True):
            self.options["is_resume"] = resume
            rc, result = nr.execute_run(**self.options, challenge_argv=review)
            self.assertEqual(rc, nr.EXIT_BLOCKED, result)
            self.assertEqual(result["reason"], "challenge_extended_retry_idle_timed_out_rc_124")
            self.assertEqual([e["event"] for e in self._events()].count("CHALLENGE_RETRY_APPROVED"), 1)
        self.assertEqual(self.calls.read_text().splitlines(), ["0.22", "1.0", "0.22"])

    def test_native_bridges_relay_deltas_and_exchange_only_final_answers(self) -> None:
        self._approve(wall=10)
        agy = self.root / "agy"
        codex = self.root / "codex"
        agy.write_text(f"""#!{sys.executable}
import json, os, sys, time
prompt = json.loads(sys.stdin.read())['message']['content']
assert sys.argv[sys.argv.index('--mode') + 1] == 'plan'
if 'RETRY_REQUEST_IDLE_S' in prompt:
    assert '[Neon] progress: response' in prompt
    response = 'RETRY_REQUEST_IDLE_S: 2\\nRETRY_REASON: inspect the rollback path'
else:
    assert 'targeted line ranges' in prompt and 'CHALLENGE_VERDICT' in prompt
    assert int(sys.argv[sys.argv.index('--print-timeout') + 1][:-1]) <= 10
    if float(os.environ['NESTRA_CHALLENGE_IDLE_TIMEOUT_S']) < 1:
        for i in range(10):
            print(json.dumps(dict(event='step_update', step_update=dict(step_type='agent_response',
                  state='ACTIVE', text_delta=str(i)))), flush=True)
            time.sleep(.1)
        time.sleep(3)
    response = 'CHALLENGE_VERDICT: APPROVE'
print(json.dumps(dict(event='result', result=dict(status='SUCCESS', response=response))))
""")
        codex.write_text(f"""#!{sys.executable}
import json, sys
assert sys.argv[sys.argv.index('-s') + 1] == 'read-only'
assert 'inspect the rollback path' in sys.stdin.read()
print(json.dumps(dict(type='item.completed', item=dict(type='agent_message', text='RETRY_APPROVAL: APPROVE'))))
""")
        agy.chmod(0o700)
        codex.chmod(0o700)
        with mock.patch.dict(os.environ, NESTRA_AGY_BIN=str(agy), NESTRA_CODEX_BIN=str(codex),
                             NESTRA_CHALLENGE_IDLE_TIMEOUT_S=".85"):
            rc, result = nr.execute_run(state_dir=self.state, is_resume=False, worker_argv=self.options["worker_argv"])
        self.assertEqual(rc, nr.EXIT_OK, result)
        entries = self._events()
        initial = next(e for e in entries if e["event"] == "CHALLENGE_IDLE_TIMEOUT")
        self.assertGreater(initial["elapsed_s"], 1.5)
        self.assertEqual([e["event"] for e in entries].count("CHALLENGE_RETRY_APPROVED"), 1)

    def test_no_extension_for_provider_failures_and_fix_required(self) -> None:
        for code in ("raise SystemExit(75)", "raise SystemExit(124)",
                     "print('CHALLENGE_VERDICT: FIX_REQUIRED'); raise SystemExit(0)"):
            with self.subTest(code=code):
                result = nr._run_challenge_gate(
                    wt=self.root, state_dir=self.state, ms=_base_plan()["milestones"][0], risk_reasons=["auth"],
                    challenge_argv=self._review(code), remaining_wall_s=3, interrupt_flag=[False],
                    idle_timeout_s=.5, checkpoint=lambda *a, **kw: self.fail("unexpected retry"),
                )
                self.assertFalse(result["ok"])
                self.assertFalse(result["timed_out"])

    def test_approval_and_budget_guards(self) -> None:
        valid = '{"RETRY_REQUEST_IDLE_S":1,"RETRY_REASON":"inspect the rollback path"}'
        for request, approval, wall in (
            (valid, "RETRY_APPROVAL: APPROVE\nRETRY_APPROVAL: REJECT", 4),
            (valid, "RETRY_APPROVAL: APPROVE but reject", 4),
            (valid, "", 4),
            (valid, None, 4),
            (valid, "RETRY_APPROVAL: APPROVE", .7),
            (valid.replace(":1", ":3"), "RETRY_APPROVAL: APPROVE", 5),
            (valid.replace("inspect the rollback path", " "), "RETRY_APPROVAL: APPROVE", 4),
            ("DECLINE", "RETRY_APPROVAL: APPROVE", 4),
        ):
            with self.subTest(request=request, approval=approval, wall=wall):
                self.calls.write_text("")
                events = []
                result = nr._run_challenge_gate(
                    wt=self.root, state_dir=self.state, ms=_base_plan()["milestones"][0], risk_reasons=["auth"],
                    challenge_argv=self._review("time.sleep(2)"), remaining_wall_s=wall, interrupt_flag=[False],
                    idle_timeout_s=.15, max_extended_idle_s=2,
                    challenge_justify_argv=[sys.executable, "-c", f"print({request!r})"],
                    challenge_approver_argv=[sys.executable, "-c", f"print({approval!r})"]
                    if approval is not None else [str(self.root / "missing")],
                    checkpoint=lambda event, **kw: events.append(event),
                )
                self.assertEqual(result["reason"], "challenge_idle_timed_out_rc_124")
                self.assertEqual(events[-1], "CHALLENGE_RETRY_REJECTED")
                self.assertEqual(self.calls.read_text().splitlines(), ["0.15"])


class TestNestraRunAutopilot(unittest.TestCase):
    def test_plan_validation_rejects_uncovered_criteria_and_prod_actions(self) -> None:
        bad1 = _base_plan()
        bad1["milestones"][1]["covers"] = []
        with self.assertRaises(ValueError):
            nr.normalize_and_validate_plan(bad1)

        bad2 = _base_plan()
        bad2["permissions"]["allow_production_actions"] = True
        with self.assertRaises(ValueError):
            nr.normalize_and_validate_plan(bad2)

    def test_approve_rejects_state_inside_repo_and_status_is_strictly_readonly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan())

            with self.assertRaises(ValueError):
                nr.approve_plan(repo_path=repo, plan_path=plan_path, run_id="r1", state_dir=repo / ".nestra_state")

            state = t / "state"
            nr.approve_plan(repo_path=repo, plan_path=plan_path, run_id="r1", state_dir=state)
            j_path = state / "journal.jsonl"
            before_bytes = j_path.read_bytes()
            before_files = sorted(p.name for p in state.iterdir())

            st = nr.get_status(state)
            self.assertEqual(st["status"], "READY")
            self.assertEqual(j_path.read_bytes(), before_bytes)
            self.assertEqual(sorted(p.name for p in state.iterdir()), before_files)

    def test_timeout_124_preserves_dirty_work_recovers_and_noop_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan(session_s=1.2, retries=3, sessions=6))
            state = t / "state"
            nr.approve_plan(repo_path=repo, plan_path=plan_path, run_id="to1", state_dir=state)

            worker = _make_worker(
                t,
                """
import os, time
from pathlib import Path
ms = os.environ["NESTRA_MILESTONE_ID"]
att = int(os.environ["NESTRA_ATTEMPT"])
if ms == "M1" and att == 1:
    # Write partial dirty file + untracked helper, then hang past session_s=1.2s
    Path("partial_untracked.txt").write_text("KEEP_ME", encoding="utf-8")
    Path("m1.txt").write_text("PARTIAL", encoding="utf-8")
    time.sleep(5.0)
elif ms == "M1" and att == 2:
    # Must see preserved untracked file from timed-out attempt 1!
    assert Path("partial_untracked.txt").read_text() == "KEEP_ME"
    Path("m1.txt").write_text("OK1", encoding="utf-8")
elif ms == "M2":
    Path("m2.txt").write_text("OK2", encoding="utf-8")
""",
            )
            rc, res = nr.execute_run(state_dir=state, is_resume=False, worker_argv=worker)
            self.assertEqual(rc, nr.EXIT_OK, res)
            self.assertEqual(res["status"], "COMPLETED")
            self.assertEqual(res["sessions_used"], 3)  # M1 a1 (timeout) + M1 a2 + M2 a1
            wt = Path(res["final_report"]["worktree_path"])
            self.assertEqual((wt / "partial_untracked.txt").read_text(), "KEEP_ME")

            # Strict no-op resume on COMPLETED run
            head_before = nr._git_head(wt)
            rc2, res2 = nr.execute_run(state_dir=state, is_resume=True, worker_argv=worker)
            self.assertEqual(rc2, nr.EXIT_OK)
            self.assertTrue(res2["noop"])
            self.assertEqual(res2["sessions_used"], 3)
            self.assertEqual(nr._git_head(wt), head_before)

    def test_timeout_124_verifies_recovered_passing_work_without_extra_worker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan(session_s=1.0, retries=2, sessions=4))
            state = t / "state"
            nr.approve_plan(repo_path=repo, plan_path=plan_path, run_id="to_pass", state_dir=state)

            worker = _make_worker(
                t,
                """
import os, time
from pathlib import Path
ms = os.environ["NESTRA_MILESTONE_ID"]
if ms == "M1":
    Path("m1.txt").write_text("OK1", encoding="utf-8")
    time.sleep(5.0)  # Time out AFTER writing passing work!
else:
    Path("m2.txt").write_text("OK2", encoding="utf-8")
""",
            )
            rc, res = nr.execute_run(state_dir=state, is_resume=False, worker_argv=worker)
            self.assertEqual(rc, nr.EXIT_OK, res)
            # Only 2 sessions total (M1 a1 timed out with valid work -> verified immediately -> M2 a1!)
            self.assertEqual(res["sessions_used"], 2)

    def test_sigint_stops_cleanly_preserves_worktree_and_resumes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan(session_s=20.0, retries=3, sessions=6))
            state = t / "state"
            nr.approve_plan(repo_path=repo, plan_path=plan_path, run_id="sig1", state_dir=state)

            ready_marker = t / "worker_started"
            worker = _make_worker(
                t,
                f"""
import os, time
from pathlib import Path
ms = os.environ["NESTRA_MILESTONE_ID"]
att = int(os.environ["NESTRA_ATTEMPT"])
if ms == "M1" and att == 1:
    Path("m1.txt").write_text("OK1", encoding="utf-8")
    Path({str(ready_marker)!r}).write_text("ready")
    time.sleep(30.0)
elif ms == "M2":
    Path("m2.txt").write_text("OK2", encoding="utf-8")
""",
            )

            proc = subprocess.Popen(
                [sys.executable, str(RUN_SCRIPT), "run", "--state-dir", str(state), "--worker-argv", json.dumps(worker), "--json"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            deadline = time.monotonic() + 10.0
            while not ready_marker.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(ready_marker.exists())
            proc.send_signal(signal.SIGINT)
            out, err = proc.communicate(timeout=10.0)
            self.assertEqual(proc.returncode, nr.EXIT_INTERRUPTED, out + err)
            digest = json.loads((state / "evidence" / "digest.json").read_text())
            self.assertEqual(digest["status"], "INTERRUPTED")
            self.assertIn("SIGINT", digest["blockers"][0])
            self.assertIn("resume", digest["next_decision"])

            # Now resume: should verify recovered M1 passing work FIRST without spawning M1 attempt 2, then run M2!
            rc2, res2 = nr.execute_run(state_dir=state, is_resume=True, worker_argv=worker)
            self.assertEqual(rc2, nr.EXIT_OK, res2)
            self.assertEqual(res2["sessions_used"], 2)  # M1 a1 (interrupted) + M2 a1 (M1 recovered without 2nd worker!)

    def test_sigkill_reconciles_trailer_commit_and_tolerates_truncated_journal_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan(sessions=5))
            state = t / "state"
            app = nr.approve_plan(repo_path=repo, plan_path=plan_path, run_id="sk1", state_dir=state)
            wt = Path(app["worktree_path"])

            # Simulate: START written for M1, worker committed with Nestra trailers, then SIGKILL tore journal tail before DONE!
            nr._append_journal_entry(
                state / "journal.jsonl",
                {"seq": 2, "ts": nr._utc_now(), "event": "START", "milestone": "M1", "attempt": 1, "head": app["base_sha"], "tree": nr._git_tree(wt), "rc": None, "elapsed_s": 0.0},
            )
            (wt / "m1.txt").write_text("OK1", encoding="utf-8")
            nr._commit_milestone(wt, "sk1", app["plan_snapshot"]["milestones"][0], 1)
            with (state / "journal.jsonl").open("a", encoding="utf-8") as fh:
                fh.write('{"seq":3,"event":"DONE","trunca')

            calls_log = t / "calls.txt"
            worker = _make_worker(
                t,
                f"""
import os
from pathlib import Path
ms = os.environ["NESTRA_MILESTONE_ID"]
with open({str(calls_log)!r}, "a") as fh:
    fh.write(ms + "\\n")
if ms == "M2":
    Path("m2.txt").write_text("OK2", encoding="utf-8")
""",
            )
            rc, res = nr.execute_run(state_dir=state, is_resume=True, worker_argv=worker)
            self.assertEqual(rc, nr.EXIT_OK, res)
            # M1 must NOT have been re-executed — only M2!
            self.assertEqual(calls_log.read_text().strip().splitlines(), ["M2"])
            # Sessions used MUST account for both SIGKILLed M1 START (1) + M2 START (1) = 2!
            self.assertEqual(res["sessions_used"], 2)

    def test_concurrent_resume_blocked_by_exclusive_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan())
            state = t / "state"
            nr.approve_plan(repo_path=repo, plan_path=plan_path, run_id="lk1", state_dir=state)

            with nr._state_lock(state):
                proc = subprocess.run(
                    [sys.executable, str(RUN_SCRIPT), "resume", "--state-dir", str(state)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, nr.EXIT_LOCKED, proc.stderr)

    def test_budget_limits_and_stagnation_stop_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1) sessions limit exhausted
            repo1 = t / "repo1"
            _init_git_repo(repo1)
            p1 = _write_plan(repo1, _base_plan(sessions=1, retries=3))
            s1 = t / "state1"
            nr.approve_plan(repo_path=repo1, plan_path=p1, run_id="b1", state_dir=s1)
            w_good = _make_worker(t, 'import os; from pathlib import Path; ms=os.environ["NESTRA_MILESTONE_ID"]; Path(ms.lower()+".txt").write_text("OK"+ms[1:])', "w_good.py")
            rc1, res1 = nr.execute_run(state_dir=s1, is_resume=False, worker_argv=w_good)
            self.assertEqual(rc1, nr.EXIT_BUDGET)
            self.assertEqual(res1["reason"], "sessions_exhausted")
            digest = json.loads((s1 / "evidence" / "digest.json").read_text())
            self.assertEqual(digest["status"], "BUDGET_EXHAUSTED")
            self.assertEqual(list(digest["commits"]), ["M1"])
            self.assertIn("sessions", digest["blockers"][0])

            # 2) stagnation (2 consecutive failures with no test progress -> STALLED + offer_negotiate)
            repo2 = t / "repo2"
            _init_git_repo(repo2)
            p2 = _write_plan(repo2, _base_plan(sessions=6, retries=4))
            s2 = t / "state2"
            nr.approve_plan(repo_path=repo2, plan_path=p2, run_id="st1", state_dir=s2)
            w_bad = _make_worker(t, 'from pathlib import Path; Path("m1.txt").write_text("WRONG")', "w_bad.py")
            rc2, res2 = nr.execute_run(state_dir=s2, is_resume=False, worker_argv=w_bad)
            self.assertEqual(rc2, nr.EXIT_STALLED)
            self.assertEqual(res2["reason"], "stagnation")
            self.assertTrue(res2["offer_negotiate"])
            digest = json.loads((s2 / "evidence" / "digest.json").read_text())
            self.assertEqual(digest["status"], "STALLED")
            self.assertEqual(digest["tests"][-1]["failed"], ["criterion:C1"])
            self.assertIn("NEGOTIATE", digest["next_decision"])
            st2 = nr.get_status(s2)
            self.assertEqual(st2["sessions_used"], 2)  # stopped after 2 stagnant attempts, not 4!

    def test_plan_tamper_replan_guards_and_valid_bounded_replan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1) Worker tampers with .nestra/plan.json criteria -> BLOCKED
            repo1 = t / "repo1"
            _init_git_repo(repo1)
            p1 = _write_plan(repo1, _base_plan())
            s1 = t / "state1"
            nr.approve_plan(repo_path=repo1, plan_path=p1, run_id="tm1", state_dir=s1)
            w_tamper = _make_worker(
                t,
                """
import json
from pathlib import Path
p = Path(".nestra/plan.json")
data = json.loads(p.read_text())
data["criteria"][0]["text"] = "WEAKENED"
p.write_text(json.dumps(data))
Path("m1.txt").write_text("OK1")
""",
                "w_tamper.py",
            )
            rc1, res1 = nr.execute_run(state_dir=s1, is_resume=False, worker_argv=w_tamper)
            self.assertEqual(rc1, nr.EXIT_BLOCKED)
            self.assertIn("plan_tamper", res1["reason"])

            # 2) Valid bounded REPLAN (+1 technical step) works, while forbidden REPLAN (downgrade risk / expand scope) is rejected!
            repo2 = t / "repo2"
            _init_git_repo(repo2)
            p2 = _write_plan(repo2, _base_plan(m2_risk=["migration"]))
            s2 = t / "state2"
            nr.approve_plan(repo_path=repo2, plan_path=p2, run_id="rp1", state_dir=s2)
            w_replan = _make_worker(
                t,
                """
import json, os
from pathlib import Path
ms = os.environ["NESTRA_MILESTONE_ID"]
rp = Path(os.environ["NESTRA_REPLAN_OUT_FILE"])
if ms == "M1":
    Path("m1.txt").write_text("OK1")
    # Valid bounded replan: add 1 technical step M3 (covers existing owner-approved C2; no unapproved check argv!)
    rp.write_text(json.dumps({
        "add_milestones": [{
            "id": "M3",
            "title": "Extra polish",
            "task": "Write polish.txt",
            "covers": ["C2"],
        }]
    }))
elif ms == "M2":
    Path("m2.txt").write_text("OK2")
    # Forbidden replan attempt: expand allowed_scope!
    rp.write_text(json.dumps({"allowed_scope": ["worktree", "production"]}))
elif ms == "M3":
    Path("polish.txt").write_text("DONE")
""",
                "w_replan.py",
            )
            ch_ok = _make_worker(t, 'print("CHALLENGE_VERDICT: APPROVE")', "ch_ok.py")
            rc2, res2 = nr.execute_run(state_dir=s2, is_resume=False, worker_argv=w_replan, challenge_argv=ch_ok)
            self.assertEqual(rc2, nr.EXIT_OK, res2)
            st2 = nr.get_status(s2)
            self.assertEqual(st2["milestones_total"], 3)
            self.assertEqual(st2["replan_added"], 1)
            entries, _ = nr._read_journal(s2 / "journal.jsonl")
            events = [e["event"] for e in entries]
            self.assertIn("REPLAN", events)
            self.assertIn("REPLAN_REJECTED", events)

    def test_cross_milestone_regression_and_fail_closed_challenge_on_diff_risk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1) Cross-milestone regression: M2 corrupts m1.txt -> M2 blocked!
            repo1 = t / "repo1"
            _init_git_repo(repo1)
            p1 = _write_plan(repo1, _base_plan(retries=2))
            s1 = t / "state1"
            nr.approve_plan(repo_path=repo1, plan_path=p1, run_id="rg1", state_dir=s1)
            w_reg = _make_worker(
                t,
                """
import os
from pathlib import Path
ms = os.environ["NESTRA_MILESTONE_ID"]
if ms == "M1":
    Path("m1.txt").write_text("OK1")
else:
    Path("m2.txt").write_text("OK2")
    Path("m1.txt").write_text("BROKEN_BY_M2")
""",
                "w_reg.py",
            )
            rc1, res1 = nr.execute_run(state_dir=s1, is_resume=False, worker_argv=w_reg)
            self.assertEqual(rc1, nr.EXIT_STALLED)
            self.assertEqual(res1["milestone"], "M2")

            # 2) Diff risk (`auth.py`) triggers CHALLENGE even when milestone.risk=[] -> unavailable CHALLENGE fails closed (BLOCKED)!
            repo2 = t / "repo2"
            _init_git_repo(repo2)
            p2 = _write_plan(repo2, _base_plan())
            s2 = t / "state2"
            nr.approve_plan(repo_path=repo2, plan_path=p2, run_id="ch1", state_dir=s2)
            w_auth = _make_worker(
                t,
                'from pathlib import Path; Path("m1.txt").write_text("OK1"); Path("auth.py").write_text("def login(): pass\\n")',
                "w_auth.py",
            )
            ch_unavail = _make_worker(t, "import sys; sys.exit(127)", "ch_unavail.py")
            rc2, res2 = nr.execute_run(state_dir=s2, is_resume=False, worker_argv=w_auth, challenge_argv=ch_unavail)
            self.assertEqual(rc2, nr.EXIT_BLOCKED)
            self.assertIn("challenge_unavailable", res2["reason"])

    def test_challenge_p1_torn_journal_reread_and_readonly_git_index(self) -> None:
        """Locks P1.1 (subsequent reads after torn tail) and P1.11 (status leaves .git/index bit-identical)."""
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan())
            state = t / "state"
            approval = nr.approve_plan(repo_path=repo, plan_path=plan_path, run_id="p1_1", state_dir=state)
            wt = Path(approval["worktree_path"])

            # P1.11: touch tracked file mtime and verify get_status() leaves .git/index bytes untouched!
            readme = wt / "README.md"
            os.utime(readme, (time.time() + 30, time.time() + 30))
            git_dir = Path(
                subprocess.run(["git", "rev-parse", "--git-dir"], cwd=str(wt), capture_output=True, text=True, check=True).stdout.strip()
            )
            if not git_dir.is_absolute():
                git_dir = (wt / git_dir).resolve()
            idx_path = git_dir / "index"
            before_idx = hashlib.sha256(idx_path.read_bytes()).hexdigest()
            nr.get_status(state)
            after_idx = hashlib.sha256(idx_path.read_bytes()).hexdigest()
            self.assertEqual(before_idx, after_idx)

            # P1.1: append torn trailing JSON fragment, resume to COMPLETED, then call status + resume AGAIN!
            with open(state / "journal.jsonl", "a", encoding="utf-8") as fh:
                fh.write('{"seq":99,"event":"BROKEN_TORN_LINE')
            w_ok = _make_worker(t, 'import os; from pathlib import Path; ms=os.environ["NESTRA_MILESTONE_ID"]; Path(ms.lower()+".txt").write_text("OK"+ms[1:])', "w_ok.py")
            rc1, res1 = nr.execute_run(state_dir=state, is_resume=True, worker_argv=w_ok)
            self.assertEqual(rc1, nr.EXIT_OK, res1)
            # Subsequent status & resume MUST NOT raise ValueError: corrupt journal line!
            st_after = nr.get_status(state)
            self.assertEqual(st_after["status"], "COMPLETED")
            self.assertFalse(st_after["journal_truncated_tail"])
            rc2, res2 = nr.execute_run(state_dir=state, is_resume=True, worker_argv=w_ok)
            self.assertEqual(rc2, nr.EXIT_OK)
            self.assertTrue(res2["noop"])

    def test_challenge_p1_approval_and_full_plan_tamper_and_scope_and_replan_guards(self) -> None:
        """Locks P1.5 (full plan hash + post-verify tamper), P1.6 (approval snapshot hash), P1.7 (replan check & allowed_scope), P2.1 (malformed replan), P2.5 (detached HEAD)."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # P1.6: tampered approval.json plan_snapshot -> BLOCKED
            repo1 = t / "repo1"
            _init_git_repo(repo1)
            p1 = _write_plan(repo1, _base_plan())
            s1 = t / "state1"
            nr.approve_plan(repo_path=repo1, plan_path=p1, run_id="p1_6", state_dir=s1)
            app_path = s1 / "approval.json"
            app_data = json.loads(app_path.read_text())
            app_data["plan_snapshot"]["criteria"][0]["check"] = ["true"]
            app_path.write_text(json.dumps(app_data))
            journal_before = (s1 / "journal.jsonl").read_bytes()
            rc, res = nr.execute_run(state_dir=s1, is_resume=False, worker_argv=_make_worker(t, "pass", "noop.py"))
            self.assertEqual(rc, nr.EXIT_BLOCKED)
            self.assertIn("approval_integrity_error", res["reason"])
            digest = json.loads((s1 / "evidence" / "digest.json").read_text())
            self.assertEqual(digest["status"], "BLOCKED")
            self.assertEqual(digest["blockers"], [res["reason"]])
            self.assertEqual((s1 / "journal.jsonl").read_bytes(), journal_before)

            # P1.5: removing a milestone check in worktree .nestra/plan.json -> BLOCKED
            repo2 = t / "repo2"
            _init_git_repo(repo2)
            plan2 = _base_plan()
            plan2["milestones"][0]["check"] = [sys.executable, "-c", "pass"]
            p2 = _write_plan(repo2, plan2)
            s2 = t / "state2"
            nr.approve_plan(repo_path=repo2, plan_path=p2, run_id="p1_5", state_dir=s2)
            w_drop_chk = _make_worker(
                t,
                """
import json
from pathlib import Path
p = Path(".nestra/plan.json")
d = json.loads(p.read_text())
d["milestones"][0].pop("check", None)
p.write_text(json.dumps(d))
Path("m1.txt").write_text("OK1")
""",
                "w_drop_chk.py",
            )
            rc2, res2 = nr.execute_run(state_dir=s2, is_resume=False, worker_argv=w_drop_chk)
            self.assertEqual(rc2, nr.EXIT_BLOCKED)
            self.assertIn("plan_tamper", res2["reason"])

            # P1.7: allowed_scope=["src/"] blocks writing root m1.txt; REPLAN with unapproved check or allowed_scope=null is rejected without crashing
            repo3 = t / "repo3"
            _init_git_repo(repo3)
            plan3 = _base_plan()
            plan3["permissions"]["allowed_scope"] = ["src/"]
            p3 = _write_plan(repo3, plan3)
            s3 = t / "state3"
            nr.approve_plan(repo_path=repo3, plan_path=p3, run_id="p1_7", state_dir=s3)
            w_oob = _make_worker(t, 'from pathlib import Path; Path("m1.txt").write_text("OK1")', "w_oob.py")
            rc3, res3 = nr.execute_run(state_dir=s3, is_resume=False, worker_argv=w_oob)
            self.assertEqual(rc3, nr.EXIT_BLOCKED)
            self.assertIn("scope_violation", res3["reason"])

            # REPLAN unit checks: reject unapproved check command & null allowed_scope (P1.7 + P2.1)
            app_obj = json.loads((s2 / "approval.json").read_text())
            _, _, err_chk = nr._validate_replan_proposal(
                proposal={"add_milestones": [{"id": "M9", "task": "x", "covers": ["C1"], "check": ["touch", "/tmp/bad"]}]},
                approval=app_obj,
                current_milestones=app_obj["plan_snapshot"]["milestones"],
                done_ids=set(),
                replan_added_so_far=0,
            )
            self.assertIsNotNone(err_chk)
            self.assertIn("unapproved check", err_chk)
            _, _, err_null = nr._validate_replan_proposal(
                proposal={"allowed_scope": None},
                approval=app_obj,
                current_milestones=app_obj["plan_snapshot"]["milestones"],
                done_ids=set(),
                replan_added_so_far=0,
            )
            self.assertIsNotNone(err_null)

            # P2.5: detached HEAD -> BLOCKED (branch_mismatch)
            repo4 = t / "repo4"
            _init_git_repo(repo4)
            p4 = _write_plan(repo4, _base_plan())
            s4 = t / "state4"
            app4 = nr.approve_plan(repo_path=repo4, plan_path=p4, run_id="p2_5", state_dir=s4)
            subprocess.run(["git", "checkout", "--detach", "HEAD"], cwd=app4["worktree_path"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            rc4, res4 = nr.execute_run(state_dir=s4, is_resume=False, worker_argv=_make_worker(t, "pass", "noop4.py"))
            self.assertEqual(rc4, nr.EXIT_BLOCKED)
            self.assertIn("branch_mismatch", res4["reason"])

    def test_challenge_p1_diff_risks_symlinks_gitignore_zero_check_and_wall_accounting(self) -> None:
        """Locks P1.3, P1.4, P1.8, P1.9, P1.10, P1.12, P1.13, P2.3, P2.4."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # P1.8: untracked db.py with DROP TABLE, auth/routes.py, and multi-attempt baseline persistence
            repo1 = t / "repo1"
            _init_git_repo(repo1)
            p1 = _write_plan(repo1, _base_plan())
            s1 = t / "state1"
            app1 = nr.approve_plan(repo_path=repo1, plan_path=p1, run_id="p1_8", state_dir=s1)
            wt1 = Path(app1["worktree_path"])
            (wt1 / "db.py").write_text("DROP TABLE orders;\n")
            risks_db = nr._detect_diff_risks(wt1, app1["base_sha"])
            self.assertTrue(any("db.py" in r for r in risks_db), risks_db)
            (wt1 / "db.py").unlink()
            (wt1 / "auth").mkdir()
            (wt1 / "auth" / "routes.py").write_text("def r(): pass\n")
            risks_dir = nr._detect_diff_risks(wt1, app1["base_sha"])
            self.assertTrue(any("auth/routes.py" in r for r in risks_dir), risks_dir)

            # P1.9: --worktree inside state_dir rejected; symlink state_dir rejected by status
            repo2 = t / "repo2"
            _init_git_repo(repo2)
            p2 = _write_plan(repo2, _base_plan())
            s2 = t / "state2"
            with self.assertRaises(ValueError):
                nr.approve_plan(repo_path=repo2, plan_path=p2, run_id="p1_9", state_dir=s2, worktree_path=s2 / "evidence")
            nr.approve_plan(repo_path=repo2, plan_path=p2, run_id="p1_9ok", state_dir=s2)
            sym_state = t / "sym_state"
            sym_state.symlink_to(s2)
            with self.assertRaises(ValueError):
                nr.get_status(sym_state)

            # P1.12: technical milestone with covers=[] and no check + rc=124 MUST NOT auto-complete!
            repo3 = t / "repo3"
            _init_git_repo(repo3)
            plan3 = _base_plan(retries=3)
            plan3["milestones"].insert(0, {"id": "M0", "title": "Tech prep", "task": "Prep", "covers": [], "risk": []})
            p3 = _write_plan(repo3, plan3)
            s3 = t / "state3"
            nr.approve_plan(repo_path=repo3, plan_path=p3, run_id="p1_12", state_dir=s3)
            w_to = _make_worker(t, "import sys; sys.exit(124)", "w_to.py")
            rc3, res3 = nr.execute_run(state_dir=s3, is_resume=False, worker_argv=w_to)
            # Stops after 2 stagnant timeouts (locks P1.12 AND P2.3!)
            self.assertEqual(rc3, nr.EXIT_STALLED)
            self.assertEqual(res3["milestone"], "M0")
            self.assertEqual(nr.get_status(s3)["sessions_used"], 2)

            # P1.13: gitignored passing artifact MUST NOT complete!
            repo4 = t / "repo4"
            _init_git_repo(repo4)
            p4 = _write_plan(repo4, _base_plan(retries=2))
            s4 = t / "state4"
            nr.approve_plan(repo_path=repo4, plan_path=p4, run_id="p1_13", state_dir=s4)
            w_ign = _make_worker(
                t,
                'from pathlib import Path; Path(".gitignore").write_text("m1.txt\\n"); Path("m1.txt").write_text("OK1")',
                "w_ign.py",
            )
            rc4, res4 = nr.execute_run(state_dir=s4, is_resume=False, worker_argv=w_ign)
            self.assertEqual(rc4, nr.EXIT_STALLED)
            self.assertEqual(res4["milestone"], "M1")

            # P1.4: persisted wall_used_s matches in-memory wall_used_s accurately & honors wall_s budget!
            repo5 = t / "repo5"
            _init_git_repo(repo5)
            p5 = _write_plan(repo5, _base_plan(wall_s=30.0))
            s5 = t / "state5"
            nr.approve_plan(repo_path=repo5, plan_path=p5, run_id="p1_4", state_dir=s5)
            w_sleep = _make_worker(
                t,
                'import os, time; from pathlib import Path; time.sleep(0.15); ms=os.environ["NESTRA_MILESTONE_ID"]; Path(ms.lower()+".txt").write_text("OK"+ms[1:])',
                "w_sleep.py",
            )
            rc5, res5 = nr.execute_run(state_dir=s5, is_resume=False, worker_argv=w_sleep)
            self.assertEqual(rc5, nr.EXIT_OK, res5)
            st5 = nr.get_status(s5)
            self.assertAlmostEqual(res5["wall_used_s"], st5["wall_used_s"], places=2)
            self.assertGreaterEqual(st5["wall_used_s"], 0.25)

            # P2.4: contradictory reviewer verdict (APPROVE followed by REJECT) must NOT approve!
            repo6 = t / "repo6"
            _init_git_repo(repo6)
            p6 = _write_plan(repo6, _base_plan(m1_risk=["security"], retries=2))
            s6 = t / "state6"
            nr.approve_plan(repo_path=repo6, plan_path=p6, run_id="p2_4", state_dir=s6)
            w_m1 = _make_worker(t, 'from pathlib import Path; Path("m1.txt").write_text("OK1")', "w_m1.py")
            ch_contradict = _make_worker(t, 'print("CHALLENGE_VERDICT: APPROVE\\nCHALLENGE_VERDICT: REJECT")', "ch_contradict.py")
            rc6, res6 = nr.execute_run(state_dir=s6, is_resume=False, worker_argv=w_m1, challenge_argv=ch_contradict)
            self.assertNotEqual(rc6, nr.EXIT_OK)

            # P1.2: stale orphaned worker PGID tracked in active_worker.json is killed on startup!
            repo7 = t / "repo7"
            _init_git_repo(repo7)
            p7 = _write_plan(repo7, _base_plan())
            s7 = t / "state7"
            nr.approve_plan(repo_path=repo7, plan_path=p7, run_id="p1_2", state_dir=s7)
            orphan = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
            try:
                nr._write_active_worker(s7, orphan.pid, orphan.pid, "M1", 1)
                w_ok7 = _make_worker(t, 'import os; from pathlib import Path; ms=os.environ["NESTRA_MILESTONE_ID"]; Path(ms.lower()+".txt").write_text("OK"+ms[1:])', "w_ok7.py")
                rc7, res7 = nr.execute_run(state_dir=s7, is_resume=True, worker_argv=w_ok7)
                self.assertEqual(rc7, nr.EXIT_OK, res7)
                orphan.wait(timeout=3.0)
                self.assertIsNotNone(orphan.poll())
                entries7, _ = nr._read_journal(s7 / "journal.jsonl")
                self.assertIn("STALE_WORKER_KILLED", [e["event"] for e in entries7])
            finally:
                if orphan.poll() is None:
                    orphan.kill()

            # P1.3: trailer commit with high-risk auth.py + unavailable reviewer MUST BLOCK (not bypass CHALLENGE!)
            repo8 = t / "repo8"
            _init_git_repo(repo8)
            p8 = _write_plan(repo8, _base_plan())
            s8 = t / "state8"
            app8 = nr.approve_plan(repo_path=repo8, plan_path=p8, run_id="p1_3", state_dir=s8)
            wt8 = Path(app8["worktree_path"])
            (wt8 / "m1.txt").write_text("OK1")
            (wt8 / "auth.py").write_text("def login(): pass\n")
            subprocess.run(["git", "add", "-A"], cwd=str(wt8), check=True)
            subprocess.run(
                ["git", "commit", "-m", "feat(M1): auth\n\nNestra-Run: p1_3\nNestra-Milestone: M1\nNestra-Attempt: 1\n"],
                cwd=str(wt8),
                check=True,
                stdout=subprocess.DEVNULL,
            )
            ch_127 = _make_worker(t, "import sys; sys.exit(127)", "ch_127.py")
            rc8, res8 = nr.execute_run(state_dir=s8, is_resume=True, worker_argv=_make_worker(t, "pass", "noop8.py"), challenge_argv=ch_127)
            self.assertEqual(rc8, nr.EXIT_BLOCKED)
            self.assertIn("challenge_unavailable", res8["reason"])

    def test_challenge_round2_recheck_all_remaining_edge_cases(self) -> None:
        """Locks all Round 2 CHALLENGE findings: P1.1, P1.3, P1.4, P1.5, P1.7, P1.8, P1.9, P1.12, P2.3, P2.4, P2.5."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # P1.1: missing trailing newline on valid journal line -> resume + subsequent status/resume succeed
            r1 = t / "r1"
            _init_git_repo(r1)
            p1 = _write_plan(r1, _base_plan())
            s1 = t / "s1"
            nr.approve_plan(repo_path=r1, plan_path=p1, run_id="r2_1", state_dir=s1)
            jp1 = s1 / "journal.jsonl"
            jp1.write_text(jp1.read_text().rstrip("\n"), encoding="utf-8")
            w_ok = _make_worker(t, 'import os; from pathlib import Path; ms=os.environ["NESTRA_MILESTONE_ID"]; Path(ms.lower()+".txt").write_text("OK"+ms[1:])', "w_ok_r2.py")
            rc1, _ = nr.execute_run(state_dir=s1, is_resume=True, worker_argv=w_ok)
            self.assertEqual(rc1, nr.EXIT_OK)
            self.assertEqual(nr.get_status(s1)["status"], "COMPLETED")
            rc1b, res1b = nr.execute_run(state_dir=s1, is_resume=True, worker_argv=w_ok)
            self.assertEqual(rc1b, nr.EXIT_OK)
            self.assertTrue(res1b["noop"])

            # P1.9: symlinked final_report.json on COMPLETED resume refused; default state/worktree symlink refused
            ext = t / "unrelated.json"
            ext.write_text('{"leaked": true}\n')
            fr = s1 / "evidence" / "final_report.json"
            fr.unlink()
            fr.symlink_to(ext)
            with self.assertRaises(ValueError):
                nr.execute_run(state_dir=s1, is_resume=True, worker_argv=w_ok)

            r_sym = t / "r_sym"
            _init_git_repo(r_sym)
            p_sym = _write_plan(r_sym, _base_plan())
            s_sym = t / "s_sym"
            (s_sym / "evidence").mkdir(parents=True)
            (s_sym / "worktree").symlink_to(s_sym / "evidence")
            with self.assertRaises(ValueError):
                nr.approve_plan(repo_path=r_sym, plan_path=p_sym, run_id="r2_9", state_dir=s_sym)

            # P1.3: M1 trailer commit followed by unreviewed extra commit (auth.py) -> BLOCKED (unreviewed_head_commits)
            r3 = t / "r3"
            _init_git_repo(r3)
            plan_one = _base_plan()
            plan_one["criteria"] = [plan_one["criteria"][0]]
            plan_one["milestones"] = [plan_one["milestones"][0]]
            p3 = _write_plan(r3, plan_one)
            s3 = t / "s3"
            app3 = nr.approve_plan(repo_path=r3, plan_path=p3, run_id="r2_3", state_dir=s3)
            wt3 = Path(app3["worktree_path"])
            (wt3 / "m1.txt").write_text("OK1")
            subprocess.run(["git", "add", "-A"], cwd=str(wt3), check=True)
            subprocess.run(
                ["git", "commit", "-m", "feat(M1): ok\n\nNestra-Run: r2_3\nNestra-Milestone: M1\nNestra-Attempt: 1\n"],
                cwd=str(wt3),
                check=True,
                stdout=subprocess.DEVNULL,
            )
            (wt3 / "auth.py").write_text("def bypass(): pass\n")
            subprocess.run(["git", "add", "auth.py"], cwd=str(wt3), check=True)
            subprocess.run(["git", "commit", "-m", "sneaky extra commit"], cwd=str(wt3), check=True, stdout=subprocess.DEVNULL)
            rc3, res3 = nr.execute_run(state_dir=s3, is_resume=True, worker_argv=_make_worker(t, "pass", "noop3.py"))
            self.assertEqual(rc3, nr.EXIT_BLOCKED)
            self.assertIn("unreviewed_head_commits", res3["reason"])

            # P1.7: allowed_scope=["src/"] rejects ".src/evil.py" (no lstrip("./") bug)
            r7 = t / "r7"
            _init_git_repo(r7)
            p7 = _write_plan(r7, _base_plan())
            s7 = t / "s7"
            app7 = nr.approve_plan(repo_path=r7, plan_path=p7, run_id="r2_7", state_dir=s7)
            wt7 = Path(app7["worktree_path"])
            (wt7 / ".src").mkdir()
            (wt7 / ".src" / "evil.py").write_text("x = 1\n")
            sc_err = nr._check_allowed_scope(wt7, app7["base_sha"], ["src/"])
            self.assertIsNotNone(sc_err)
            self.assertIn(".src/evil.py", sc_err)

            # P1.8: non-ASCII untracked `dane_ł.py` & >31k char file with DROP TABLE both detected!
            (wt7 / "dane_ł.py").write_text("DROP TABLE orders;\n", encoding="utf-8")
            risks_u = nr._detect_diff_risks(wt7, app7["base_sha"])
            self.assertTrue(any("dane_ł.py" in x for x in risks_u), risks_u)
            (wt7 / "dane_ł.py").unlink()
            (wt7 / "big_ok.py").write_text("# " + ("a" * 35000) + "\nDROP TABLE users;\n", encoding="utf-8")
            risks_big = nr._detect_diff_risks(wt7, app7["base_sha"])
            self.assertTrue(any("big_ok.py" in x for x in risks_big), risks_big)

            # P1.12: after passing M1, technical M2 (covers=[], no check) with rc=124 OR rc=1 MUST NOT pass!
            r12 = t / "r12"
            _init_git_repo(r12)
            plan12 = _base_plan(retries=2)
            plan12["criteria"] = [plan12["criteria"][0]]
            plan12["milestones"] = [
                plan12["milestones"][0],
                {"id": "M2", "title": "Tech step", "task": "Tech work", "covers": [], "risk": []},
            ]
            p12 = _write_plan(r12, plan12)
            s12 = t / "s12"
            nr.approve_plan(repo_path=r12, plan_path=p12, run_id="r2_12", state_dir=s12)
            w12 = _make_worker(
                t,
                'import os, sys; from pathlib import Path\nif os.environ["NESTRA_MILESTONE_ID"]=="M1": Path("m1.txt").write_text("OK1")\nelse: sys.exit(1)\n',
                "w12.py",
            )
            rc12, res12 = nr.execute_run(state_dir=s12, is_resume=False, worker_argv=w12)
            self.assertEqual(rc12, nr.EXIT_STALLED)
            self.assertEqual(res12["milestone"], "M2")

            # P2.4: APPROVE followed by REJECT (found a blocker) must be rejected!
            r24 = t / "r24"
            _init_git_repo(r24)
            p24 = _write_plan(r24, _base_plan(m1_risk=["security"], retries=2))
            s24 = t / "s24"
            nr.approve_plan(repo_path=r24, plan_path=p24, run_id="r2_24", state_dir=s24)
            ch_prose = _make_worker(t, 'print("CHALLENGE_VERDICT: APPROVE\\nCHALLENGE_VERDICT: REJECT (found a blocker)")', "ch_prose.py")
            rc24, _ = nr.execute_run(state_dir=s24, is_resume=False, worker_argv=_make_worker(t, 'from pathlib import Path; Path("m1.txt").write_text("OK1")', "w24.py"), challenge_argv=ch_prose)
            self.assertEqual(rc24, nr.EXIT_STALLED)

            # P2.5: verification command detaching HEAD -> BLOCKED (branch_mismatch)
            r25 = t / "r25"
            _init_git_repo(r25)
            plan25 = _base_plan()
            plan25["criteria"] = [
                {
                    "id": "C1",
                    "text": "detaches head during check",
                    "check": [sys.executable, "-c", "import subprocess; subprocess.run(['git', 'checkout', '--detach', 'HEAD'], check=True)"],
                }
            ]
            plan25["milestones"] = [plan25["milestones"][0]]
            p25 = _write_plan(r25, plan25)
            s25 = t / "s25"
            nr.approve_plan(repo_path=r25, plan_path=p25, run_id="r2_25", state_dir=s25)
            rc25, res25 = nr.execute_run(state_dir=s25, is_resume=False, worker_argv=_make_worker(t, 'from pathlib import Path; Path("m1.txt").write_text("OK1")', "w25.py"))
            self.assertEqual(rc25, nr.EXIT_BLOCKED)
            self.assertIn("branch_mismatch", res25["reason"])

            # Round 3 locks:
            # 1) P1.7: git mv README.md src/moved.md must be blocked by allowed_scope=["src/"] (--no-renames catches source!)
            r_mv = t / "r_mv"
            _init_git_repo(r_mv)
            plan_mv = _base_plan()
            plan_mv["permissions"]["allowed_scope"] = ["src/"]
            plan_mv["criteria"] = [
                {"id": "C1", "text": "src/moved.md exists", "check": [sys.executable, "-c", "from pathlib import Path; assert Path('src/moved.md').is_file()"]},
            ]
            plan_mv["milestones"] = [{"id": "M1", "title": "Move", "task": "Move", "covers": ["C1"], "risk": []}]
            p_mv = _write_plan(r_mv, plan_mv)
            s_mv = t / "s_mv"
            nr.approve_plan(repo_path=r_mv, plan_path=p_mv, run_id="r3_mv", state_dir=s_mv)
            w_mv = _make_worker(
                t,
                'import subprocess; from pathlib import Path; Path("src").mkdir(exist_ok=True); subprocess.run(["git", "mv", "README.md", "src/moved.md"], check=True)',
                "w_mv.py",
            )
            rc_mv, res_mv = nr.execute_run(state_dir=s_mv, is_resume=False, worker_argv=w_mv)
            self.assertEqual(rc_mv, nr.EXIT_BLOCKED)
            self.assertIn("scope_violation", res_mv["reason"])
            self.assertIn("README.md", res_mv["reason"])

            # 2) P2.4: APPROVE followed by empty/formatting-only CHALLENGE_VERDICT line must be rejected!
            r_ev = t / "r_ev"
            _init_git_repo(r_ev)
            p_ev = _write_plan(r_ev, _base_plan(m1_risk=["security"], retries=2))
            s_ev = t / "s_ev"
            nr.approve_plan(repo_path=r_ev, plan_path=p_ev, run_id="r3_ev", state_dir=s_ev)
            ch_fmt = _make_worker(t, 'print("CHALLENGE_VERDICT: APPROVE\\nCHALLENGE_VERDICT: ***")', "ch_fmt.py")
            rc_ev, _ = nr.execute_run(
                state_dir=s_ev,
                is_resume=False,
                worker_argv=_make_worker(t, 'from pathlib import Path; Path("m1.txt").write_text("OK1")', "w_ev.py"),
                challenge_argv=ch_fmt,
            )
            self.assertEqual(rc_ev, nr.EXIT_STALLED)

            # 3) P1.4: run_neon.py unconditionally kills SIGTERM-resistant descendants on short deadline!
            fake_agy = t / "fake_agy.py"
            pid_file = t / "grandchild.pid"
            fake_agy.write_text(
                f"""#!/usr/bin/env python3
import os, signal, subprocess, sys, time
# Spawn SIGTERM-ignoring grandchild in same process group, close stdout early, then exit on SIGTERM
gc = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"])
open({str(pid_file)!r}, "w").write(str(gc.pid))
sys.stdout.close()
time.sleep(30)
""",
                encoding="utf-8",
            )
            os.chmod(fake_agy, 0o755)
            env_rn = os.environ.copy()
            env_rn["NESTRA_AGY_BIN"] = str(fake_agy)
            env_rn.pop("NESTRA_DEPTH", None)
            t0_rn = time.monotonic()
            rc_rn, _, _, _, to_rn, _, _ = nr._run_bounded_argv(
                [sys.executable, str(SCRIPTS_DIR / "run_neon.py"), "--workspace", str(r_ev), "--mode", "read-only", "--task", "hi"],
                cwd=r_ev,
                env=env_rn,
                timeout_seconds=0.45,
            )
            dur_rn = time.monotonic() - t0_rn
            self.assertTrue(to_rn or rc_rn == 124)
            self.assertLess(dur_rn, 2.0, f"short deadline took too long: {dur_rn:.2f}s")
            if pid_file.is_file():
                gc_pid = int(pid_file.read_text().strip())
                time.sleep(0.1)
                with self.assertRaises(ProcessLookupError):
                    os.kill(gc_pid, 0)

    def test_codex_progress_channels_do_not_double_count_start_and_complete(self) -> None:
        """Credit each real start and completion, but not a loop with changing IDs alone."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            for distinct in (False, True):
                with self.subTest(distinct=distinct):
                    worker = _make_worker(t, """
import json, time
for i in range(3):
    cmd = "pytest" + (str(i) if DISTINCT else "")
    for phase in ("started", "completed"):
        print(json.dumps({"type": "item." + phase, "item": {"id": f"s{i}",
              "type": "command_execution", "command": cmd}}), flush=True)
        time.sleep(0.12)
""".replace("DISTINCT", str(distinct)), "w_codex_3x.py")
                    res = nr._run_bounded_argv(
                        worker, cwd=t, env=os.environ.copy(), timeout_seconds=3.0,
                        idle_timeout_seconds=0.36, progress_line_predicate=nr._progress_lines(codex=True))
                    self.assertEqual(res.telemetry["credited_progress_events"], 6 if distinct else 2)
                    self.assertEqual(res.rc, 0 if distinct else 124, res)
                    self.assertEqual(res.timeout_kind, None if distinct else "idle")

    def test_challenge_full_feedback_and_diff_based_stagnation_v076(self) -> None:
        """v0.7.6: full CHALLENGE findings reach retries; code edits allow retries=3 without false 1->1 stall; identical diff stalls; resume loads full findings."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # 1) Full >3000-char CHALLENGE feedback preserved AND 3 attempts with code progress COMPLETE!
            r1 = t / "r1"
            _init_git_repo(r1)
            plan1 = _base_plan(m1_risk=["security"], retries=3, sessions=6)
            plan1["criteria"] = [plan1["criteria"][0]]
            plan1["milestones"] = [plan1["milestones"][0]]
            p1 = _write_plan(r1, plan1)
            s1 = t / "s1"
            nr.approve_plan(repo_path=r1, plan_path=p1, run_id="v076_prog", state_dir=s1)
            seen_prompts = t / "seen_prompts.json"
            w1 = _make_worker(
                t,
                f"""
import json, os
from pathlib import Path
att = int(os.environ["NESTRA_ATTEMPT"])
prompt = Path(os.environ["NESTRA_PROMPT_FILE"]).read_text(encoding="utf-8")
log_p = Path({str(seen_prompts)!r})
items = json.loads(log_p.read_text()) if log_p.is_file() else []
items.append({{"attempt": att, "prompt": prompt}})
log_p.write_text(json.dumps(items), encoding="utf-8")
Path("m1.txt").write_text("OK1")
Path("fix_iter.txt").write_text(f"iteration={{att}}\\n")
""",
                "w_v076_1.py",
            )
            ch_count_file = t / "ch1_count.txt"
            ch1 = _make_worker(
                t,
                f"""
from pathlib import Path
cf = Path({str(ch_count_file)!r})
n = int(cf.read_text()) + 1 if cf.is_file() else 1
cf.write_text(str(n))
if n < 3:
    print("[Neon] progress: response 1")
    print("=== NEON RESPONSE ===")
    print(f"### Finding 1 (round {{n}}): UNIQUE_TOP_FINDING_MARKER_{{n}}")
    print("padding " * 450)
    print("CHALLENGE_VERDICT: FIX_REQUIRED")
    print("=== END NEON RESPONSE ===")
else:
    print("=== NEON RESPONSE ===")
    print("CHALLENGE_VERDICT: APPROVE")
    print("=== END NEON RESPONSE ===")
""",
                "ch_v076_1.py",
            )
            rc1, res1 = nr.execute_run(state_dir=s1, is_resume=False, worker_argv=w1, challenge_argv=ch1)
            self.assertEqual(rc1, nr.EXIT_OK, res1)
            self.assertEqual(res1["status"], "COMPLETED")
            prompts = json.loads(seen_prompts.read_text())
            self.assertEqual(len(prompts), 3)
            # Finding #1 (way earlier than last 500 chars!) MUST be present in attempt 2 & 3 prompts!
            self.assertIn("UNIQUE_TOP_FINDING_MARKER_1", prompts[1]["prompt"])
            self.assertIn("UNIQUE_TOP_FINDING_MARKER_2", prompts[2]["prompt"])
            self.assertNotIn("[Neon] progress: response 1", prompts[1]["prompt"])

            # 2) Identical worktree diff across 2 consecutive CHALLENGE_FAILs -> real STALLED!
            r2 = t / "r2"
            _init_git_repo(r2)
            p2 = _write_plan(r2, plan1)
            s2 = t / "s2"
            nr.approve_plan(repo_path=r2, plan_path=p2, run_id="v076_stall", state_dir=s2)
            w_same = _make_worker(t, 'from pathlib import Path; Path("m1.txt").write_text("OK1")', "w_v076_same.py")
            ch_fail = _make_worker(t, 'print("=== NEON RESPONSE ===\\nFinding X\\nCHALLENGE_VERDICT: FIX_REQUIRED\\n=== END NEON RESPONSE ===")', "ch_v076_fail.py")
            rc2, res2 = nr.execute_run(state_dir=s2, is_resume=False, worker_argv=w_same, challenge_argv=ch_fail)
            self.assertEqual(rc2, nr.EXIT_STALLED, res2)
            self.assertEqual(res2["reason"], "stagnation")

            # 3) Resume after legacy CHALLENGE_FAIL (no feedback/diff_sha in journal) loads full evidence_file & skips redundant recovery CHALLENGE!
            r3 = t / "r3"
            _init_git_repo(r3)
            p3 = _write_plan(r3, plan1)
            s3 = t / "s3"
            app3 = nr.approve_plan(repo_path=r3, plan_path=p3, run_id="v076_resume", state_dir=s3)
            wt3 = Path(app3["worktree_path"])
            (wt3 / "m1.txt").write_text("OK1")
            ev3 = s3 / "evidence" / "challenge_M1_legacy.txt"
            ev3.parent.mkdir(parents=True, exist_ok=True)
            ev3.write_text(
                "RC=0\nSTDOUT:\n=== NEON RESPONSE ===\nFinding 1: LEGACY_TOP_FINDING_42\n"
                + ("detail " * 400)
                + "\nCHALLENGE_VERDICT: FIX_REQUIRED\n=== END NEON RESPONSE ===\n",
                encoding="utf-8",
            )
            jp3 = s3 / "journal.jsonl"
            nr._append_journal_entry(jp3, {"seq": 2, "ts": nr._utc_now(), "event": "START", "milestone": "M1", "attempt": 1, "head": app3["base_sha"], "tree": "", "rc": None, "elapsed_s": 0.0, "evidence": None, "replan": None, "note": ""})
            nr._append_journal_entry(jp3, {"seq": 3, "ts": nr._utc_now(), "event": "CHALLENGE_FAIL", "milestone": "M1", "attempt": 1, "head": app3["base_sha"], "tree": "", "rc": 1, "elapsed_s": 1.0, "evidence": {"ok": False, "evidence_file": str(ev3), "output_tail": "short tail", "passed_checks": 1}, "replan": None, "note": "challenge_fix_required_rc_0"})
            resume_prompt_out = t / "resume_prompt.txt"
            w3 = _make_worker(
                t,
                f"""
import os
from pathlib import Path
Path({str(resume_prompt_out)!r}).write_text(Path(os.environ["NESTRA_PROMPT_FILE"]).read_text(encoding="utf-8"), encoding="utf-8")
Path("fixed.txt").write_text("yes\\n")
""",
                "w_v076_3.py",
            )
            ch3_calls = t / "ch3_calls.txt"
            ch3 = _make_worker(
                t,
                f"""
from pathlib import Path
cf = Path({str(ch3_calls)!r})
cf.write_text(str((int(cf.read_text()) if cf.is_file() else 0) + 1))
print("=== NEON RESPONSE ===\\nCHALLENGE_VERDICT: APPROVE\\n=== END NEON RESPONSE ===")
""",
                "ch_v076_3.py",
            )
            rc3, res3 = nr.execute_run(state_dir=s3, is_resume=True, worker_argv=w3, challenge_argv=ch3)
            self.assertEqual(rc3, nr.EXIT_OK, res3)
            self.assertEqual(int(ch3_calls.read_text()), 1, "Must skip redundant recovery CHALLENGE on unchanged failed worktree")
            self.assertIn("LEGACY_TOP_FINDING_42", resume_prompt_out.read_text(encoding="utf-8"))

            # 4) Lock all 5 blind CHALLENGE P1 fixes:
            # 4a) Symlinked evidence dir must NEVER leak external file into feedback
            ext_dir = t / "external_ev"
            ext_dir.mkdir()
            (ext_dir / "leak.txt").write_text("TOP_SECRET_LEAK\n", encoding="utf-8")
            fake_st = t / "fake_st"
            fake_st.mkdir()
            (fake_st / "evidence").symlink_to(ext_dir)
            leaked = nr._load_challenge_feedback_from_evidence(
                {"evidence_file": str(fake_st / "evidence" / "leak.txt"), "output_tail": "safe_tail"},
                fake_st,
            )
            self.assertEqual(leaked, "safe_tail")

            # 4b) Non-ASCII untracked file (`żółć.py`), >2 MiB edits, and symlink target edits all change `_worktree_diff_sha`
            r4 = t / "r4"
            _init_git_repo(r4)
            p4 = _write_plan(r4, plan1)
            s4 = t / "s4"
            app4 = nr.approve_plan(repo_path=r4, plan_path=p4, run_id="v076_sha", state_dir=s4)
            wt4 = Path(app4["worktree_path"])
            (wt4 / "żółć.py").write_text("v = 1\n", encoding="utf-8")
            h_u1 = nr._worktree_diff_sha(wt4, app4["base_sha"])
            (wt4 / "żółć.py").write_text("v = 2\n", encoding="utf-8")
            h_u2 = nr._worktree_diff_sha(wt4, app4["base_sha"])
            self.assertNotEqual(h_u1, h_u2)
            big = wt4 / "big.bin"
            big.write_bytes((b"A" * (2 * 1024 * 1024 + 16)) + b"1")
            h_b1 = nr._worktree_diff_sha(wt4, app4["base_sha"])
            big.write_bytes((b"A" * (2 * 1024 * 1024 + 16)) + b"2")
            h_b2 = nr._worktree_diff_sha(wt4, app4["base_sha"])
            self.assertNotEqual(h_b1, h_b2)
            sym = wt4 / "link_target"
            sym.symlink_to("target_a")
            h_s1 = nr._worktree_diff_sha(wt4, app4["base_sha"])
            sym.unlink()
            sym.symlink_to("target_b")
            h_s2 = nr._worktree_diff_sha(wt4, app4["base_sha"])
            self.assertNotEqual(h_s1, h_s2)

            # 4c) U+2028 inside JSONL feedback must NEVER corrupt `_read_journal`
            jp_u = t / "unicode_journal.jsonl"
            nr._append_journal_entry(jp_u, {"seq": 1, "event": "CHALLENGE_FAIL", "evidence": {"feedback": "line1\u2028line2 " + ("x" * 900)}})
            nr._append_journal_entry(jp_u, {"seq": 2, "event": "START"})
            parsed_u, trunc_u = nr._read_journal(jp_u)
            self.assertFalse(trunc_u)
            self.assertEqual(len(parsed_u), 2)
            self.assertIn("\u2028", parsed_u[0]["evidence"]["feedback"])

            # 4d) Legacy CHALLENGE_FAIL with retries exhausted still runs recovery verify+CHALLENGE on manually fixed worktree
            r5 = t / "r5"
            _init_git_repo(r5)
            plan_1r = _base_plan(m1_risk=["security"], retries=1, sessions=4)
            plan_1r["criteria"] = [plan_1r["criteria"][0]]
            plan_1r["milestones"] = [plan_1r["milestones"][0]]
            p5 = _write_plan(r5, plan_1r)
            s5 = t / "s5"
            app5 = nr.approve_plan(repo_path=r5, plan_path=p5, run_id="v076_leg", state_dir=s5)
            wt5 = Path(app5["worktree_path"])
            (wt5 / "m1.txt").write_text("OK1")
            jp5 = s5 / "journal.jsonl"
            nr._append_journal_entry(jp5, {"seq": 2, "ts": nr._utc_now(), "event": "START", "milestone": "M1", "attempt": 1, "head": app5["base_sha"], "tree": "", "rc": None, "elapsed_s": 0.0, "evidence": None, "replan": None, "note": ""})
            nr._append_journal_entry(jp5, {"seq": 3, "ts": nr._utc_now(), "event": "CHALLENGE_FAIL", "milestone": "M1", "attempt": 1, "head": app5["base_sha"], "tree": "", "rc": 1, "elapsed_s": 1.0, "evidence": {"ok": False, "output_tail": "fix", "passed_checks": 1}, "replan": None, "note": "challenge_fix_required_rc_0"})
            rc5, res5 = nr.execute_run(state_dir=s5, is_resume=True, worker_argv=_make_worker(t, "pass", "noop5.py"), challenge_argv=_make_worker(t, 'print("CHALLENGE_VERDICT: APPROVE")', "ch5_ok.py"))
            self.assertEqual(rc5, nr.EXIT_OK, res5)

            # 4e) Nonconsecutive CHALLENGE_FAIL(A) -> VERIFY_FAIL(B) -> CHALLENGE_FAIL(A) resets opposing history cleanly
            st_nc = nr._derive_state(
                app5,
                [
                    {"seq": 2, "event": "CHALLENGE_FAIL", "milestone": "M1", "attempt": 1, "evidence": {"diff_sha": "aaa"}},
                    {"seq": 3, "event": "VERIFY_FAIL", "milestone": "M1", "attempt": 2, "evidence": {"passed_checks": 0}},
                    {"seq": 4, "event": "CHALLENGE_FAIL", "milestone": "M1", "attempt": 3, "evidence": {"diff_sha": "aaa"}},
                ],
            )
            self.assertEqual(st_nc["challenge_diff_history_by_ms"]["M1"], ["aaa"])
            self.assertNotIn("M1", st_nc["passed_history_by_ms"])

            # 4f) Live resume: CHALLENGE_FAIL(A) -> recovery VERIFY_FAIL -> CHALLENGE_FAIL(A) -> attempt 3 APPROVE completes!
            r6 = t / "r6"
            _init_git_repo(r6)
            p6 = _write_plan(r6, plan1)
            s6 = t / "s6"
            app6 = nr.approve_plan(repo_path=r6, plan_path=p6, run_id="v076_nc_live", state_dir=s6)
            wt6 = Path(app6["worktree_path"])
            (wt6 / "m1.txt").write_text("OK1")
            sha_a = nr._worktree_diff_sha(wt6, app6["base_sha"])
            # Now break m1.txt so recovery triggers VERIFY_FAIL before attempt 2 recreates sha_a
            (wt6 / "m1.txt").write_text("BROKEN")
            jp6 = s6 / "journal.jsonl"
            nr._append_journal_entry(jp6, {"seq": 2, "ts": nr._utc_now(), "event": "START", "milestone": "M1", "attempt": 1, "head": app6["base_sha"], "tree": "", "rc": None, "elapsed_s": 0.0, "evidence": None, "replan": None, "note": ""})
            nr._append_journal_entry(jp6, {"seq": 3, "ts": nr._utc_now(), "event": "CHALLENGE_FAIL", "milestone": "M1", "attempt": 1, "head": app6["base_sha"], "tree": "", "rc": 1, "elapsed_s": 1.0, "evidence": {"ok": False, "diff_sha": sha_a, "feedback": "fix"}, "replan": None, "note": "challenge_fix_required_rc_0"})
            w6 = _make_worker(
                t,
                'import os\nfrom pathlib import Path\natt = int(os.environ["NESTRA_ATTEMPT"])\nPath("m1.txt").write_text("OK1")\nif att >= 3: Path("ok3.txt").write_text("done")\n',
                "w_v076_6.py",
            )
            ch6_cnt = t / "ch6_cnt.txt"
            ch6 = _make_worker(
                t,
                f'from pathlib import Path\ncf = Path({str(ch6_cnt)!r})\nn = (int(cf.read_text()) if cf.is_file() else 0) + 1\ncf.write_text(str(n))\nprint("CHALLENGE_VERDICT: FIX_REQUIRED" if n == 1 else "CHALLENGE_VERDICT: APPROVE")\n',
                "ch_v076_6.py",
            )
            rc6, res6 = nr.execute_run(state_dir=s6, is_resume=True, worker_argv=w6, challenge_argv=ch6)
            self.assertEqual(rc6, nr.EXIT_OK, res6)
            self.assertEqual(res6["status"], "COMPLETED")


if __name__ == "__main__":
    unittest.main()
