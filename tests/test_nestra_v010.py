#!/usr/bin/env python3
"""Tests for Nestra v0.10.0 backend contracts, QR pairing, LLM adapter, and RED->GREEN enforcement."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skill" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import nestra_chat as nc  # noqa: E402
import nestra_qr as nqr  # noqa: E402
import nestra_run as nr  # noqa: E402
import nestra_ui as ui  # noqa: E402


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True, capture_output=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), check=True, capture_output=True, text=True).stdout.strip()


def _raw_http(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        req_headers = {"Host": f"127.0.0.1:{port}"}
        if headers:
            req_headers.update(headers)
        if body and "Content-Type" not in req_headers:
            req_headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, raw
    finally:
        conn.close()


class TestNestraV010Backend(unittest.TestCase):
    def setUp(self) -> None:
        offline = mock.patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED="1")
        offline.start()
        self.addCleanup(offline.stop)
        self.tmp = Path(tempfile.mkdtemp(prefix="nestra-v010-"))
        self.repo = self.tmp / "demo_repo"
        self.base_sha = _init_repo(self.repo)
        self.runs_root = self.tmp / "runs"
        self.auth_dir = self.tmp / "auth"
        self.public_origin = "https://node-demo.tailnet.ts.net"
        self.srv, _ = ui.start_ui_server(
            runs_root=self.runs_root,
            auth_dir=self.auth_dir,
            host="127.0.0.1",
            port=0,
            public_origins=[self.public_origin],
        )
        self.port = self.srv.server_port
        self.srv_thread = threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.srv_thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pair(self, scopes: list[str], label: str) -> dict[str, str]:
        ch = self.srv.device_store.create_pairing_challenge(scopes=scopes, label=label)
        st, _, raw = _raw_http(
            self.port,
            "POST",
            "/api/v1/pair/complete",
            headers={"Host": "node-demo.tailnet.ts.net", "Origin": self.public_origin},
            body=json.dumps({"code": ch["code"], "label": label}).encode("utf-8"),
        )
        self.assertEqual(st, 200, raw)
        tok = json.loads(raw)["token"]
        return {
            "Host": "node-demo.tailnet.ts.net",
            "Origin": self.public_origin,
            "Authorization": f"Bearer {tok}",
        }

    def test_v1_health_projects_metadata_and_qr_pairing(self) -> None:
        self.srv.project_registry.register(project_id="demo", repo_path=self.repo, label="Demo App")
        read_hdrs = self._pair(["read"], "iPhone")
        admin_hdrs = self._pair(["read", "admin"], "Admin")

        # 1) /api/v1/health parity
        st_h, _, raw_h = _raw_http(self.port, "GET", "/api/v1/health", headers=read_hdrs)
        self.assertEqual(st_h, 200, raw_h)
        h_obj = json.loads(raw_h)
        self.assertTrue(h_obj["ok"])
        self.assertEqual(h_obj["version"], ui.VERSION)
        self.assertEqual(h_obj["node_id"], self.srv.node_id)
        self.assertNotIn("runs_root", h_obj)

        # 2) GET /api/v1/projects includes name, head_sha, has_plan without leaking host paths
        st_p, _, raw_p = _raw_http(self.port, "GET", "/api/v1/projects", headers=read_hdrs)
        self.assertEqual(st_p, 200, raw_p)
        projs = json.loads(raw_p)["projects"]
        self.assertEqual(len(projs), 1)
        p0 = projs[0]
        self.assertEqual(p0["project_id"], "demo")
        self.assertEqual(p0["name"], "Demo App")
        self.assertEqual(p0["head_sha"], self.base_sha)
        self.assertFalse(p0["has_plan"])
        self.assertNotIn("repo_path", p0)
        self.assertNotIn("plan_path", p0)

        # 3) Versioned QR pairing URI & SVG generated only for allowlisted origin
        st_bad, _, _ = _raw_http(
            self.port,
            "POST",
            "/api/v1/pair/start",
            headers=admin_hdrs,
            body=json.dumps({"scopes": ["read"], "label": "Rogue", "origin": "https://evil.example"}).encode("utf-8"),
        )
        self.assertEqual(st_bad, 400)

        st_ok, _, raw_ok = _raw_http(
            self.port,
            "POST",
            "/api/v1/pair/start",
            headers=admin_hdrs,
            body=json.dumps({"scopes": ["read"], "label": "iPhone QR"}).encode("utf-8"),
        )
        self.assertEqual(st_ok, 201, raw_ok)
        ch = json.loads(raw_ok)
        self.assertTrue(ch["pairing_uri"].startswith("nestra://pair?v=1&"))
        self.assertIn("<svg", ch["qr_svg"])
        self.assertIn("█", nqr.render_qr_terminal(ch["pairing_uri"]))

    def test_host_llm_adapter_status_and_no_tautological_vision_checks(self) -> None:
        # Offline plans must still enforce behavioral checks.
        plan, status = nc.build_plan_from_vision(
            vision="Add dark theme toggle. Verify theme persistence.",
            repo_path=self.repo,
        )
        self.assertEqual(status, "model_unavailable")
        for crit in plan["criteria"]:
            self.assertTrue(crit["behavioral"])
            self.assertFalse(nr.is_tautological_check(crit["check"]), crit["check"])
            # Verify check is genuinely RED on the clean base commit!
            proc = subprocess.run(crit["check"], cwd=str(self.repo), capture_output=True, check=False)
            self.assertNotEqual(proc.returncode, 0, "Generated behavioral check must be RED on base!")

        # With injected LLM returning valid non-tautological plan -> `llm` status
        fake_llm = nc.HostLLMAdapter(
            runner=lambda mode, prompt, timeout: (
                "Grounded LLM consult answer."
                if mode == "consult"
                else json.dumps(
                    {
                        "schema_version": "0.6",
                        "goal": "Implement calculator module",
                        "criteria": [
                            {
                                "id": "C1",
                                "text": "Calculator add() returns sum",
                                "check": ["python3", "-m", "unittest", "tests/test_calc.py"],
                                "behavioral": True,
                            }
                        ],
                        "milestones": [
                            {
                                "id": "M1",
                                "title": "Add calculator",
                                "task": "Create calc.py and tests/test_calc.py",
                                "covers": ["C1"],
                                "risk": ["logic"],
                            }
                        ],
                        "limits": {"wall_s": 600, "sessions": 4, "retries": 2, "session_s": 300},
                        "permissions": {"allowed_scope": ["worktree"]},
                    }
                )
            )
        )
        llm_plan, llm_status = nc.build_plan_from_vision(
            vision="Implement calculator module cleanly",
            repo_path=self.repo,
            llm_adapter=fake_llm,
        )
        self.assertEqual(llm_status, "llm")
        self.assertEqual(llm_plan["criteria"][0]["check"], ["python3", "-m", "unittest", "tests/test_calc.py"])

        # Tautological check injected by LLM is rejected -> falls back with `model_unavailable`
        bad_llm = nc.HostLLMAdapter(
            runner=lambda mode, prompt, timeout: json.dumps(
                {
                    "schema_version": "0.6",
                    "goal": "Bad tautological plan",
                    "criteria": [{"id": "C1", "text": "Fake", "check": ["git", "status", "--porcelain"], "behavioral": True}],
                    "milestones": [{"id": "M1", "title": "Fake", "task": "Fake", "covers": ["C1"], "risk": []}],
                    "limits": {"wall_s": 600, "sessions": 2, "retries": 1, "session_s": 300},
                    "permissions": {"allowed_scope": ["worktree"]},
                }
            )
        )
        _, bad_status = nc.build_plan_from_vision(vision="Implement something real", repo_path=self.repo, llm_adapter=bad_llm)
        self.assertEqual(bad_status, "model_unavailable")

    def test_empty_commit_banned_and_fail_closed_red_to_green_enforced(self) -> None:
        # 1) Behavioral check that ALREADY passes on base commit MUST fail closed (`EXIT_BLOCKED`)!
        pdir = self.tmp / "plans"
        pdir.mkdir(exist_ok=True)
        already_green_plan = {
            "schema_version": "0.6",
            "goal": "Reject already-green behavioral check",
            "criteria": [
                {
                    "id": "C1",
                    "text": "README exists (already true on base!)",
                    "check": ["python3", "-c", "import pathlib, sys; sys.exit(0 if pathlib.Path('README.md').is_file() else 1)"],
                    "behavioral": True,
                }
            ],
            "limits": {"wall_s": 120, "sessions": 2, "retries": 1, "session_s": 60},
            "permissions": {"allowed_scope": ["worktree"]},
            "milestones": [{"id": "M1", "title": "Check", "task": "Do work", "covers": ["C1"], "risk": []}],
        }
        pf1 = pdir / "plan_green.json"
        pf1.write_text(json.dumps(already_green_plan), encoding="utf-8")
        app1 = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pf1), run_id="red-fail")
        w_noop = self.tmp / "w_noop.py"
        w_noop.write_text("import sys; sys.exit(0)\n", encoding="utf-8")
        rc1, out1 = nr.execute_run(state_dir=Path(app1["state_dir"]), is_resume=False, worker_argv=[sys.executable, str(w_noop)])
        self.assertEqual(rc1, nr.EXIT_BLOCKED, out1)
        self.assertIn("tautological_behavioral_check", out1["reason"])

        # 2) Unconditional empty-commit ban: even non-behavioral check passing with zero worktree edits MUST NOT commit!
        non_beh_plan = json.loads(json.dumps(already_green_plan))
        non_beh_plan["criteria"][0]["behavioral"] = False
        non_beh_plan["limits"]["retries"] = 2
        pf2 = pdir / "plan_empty.json"
        pf2.write_text(json.dumps(non_beh_plan), encoding="utf-8")
        app2 = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pf2), run_id="no-empty")
        rc2, out2 = nr.execute_run(state_dir=Path(app2["state_dir"]), is_resume=False, worker_argv=[sys.executable, str(w_noop)])
        self.assertEqual(rc2, nr.EXIT_STALLED, out2)

        # 3) True RED on base -> real change -> GREEN after change succeeds AND records `base_red` evidence!
        red_green_plan = {
            "schema_version": "0.6",
            "goal": "Verify RED on base then GREEN after implementation",
            "criteria": [
                {
                    "id": "C1",
                    "text": "feature.txt created with OK",
                    "check": ["python3", "-c", "import pathlib, sys; p=pathlib.Path('feature.txt'); sys.exit(0 if p.is_file() and p.read_text().strip()=='OK' else 1)"],
                    "behavioral": True,
                }
            ],
            "limits": {"wall_s": 120, "sessions": 3, "retries": 2, "session_s": 60},
            "permissions": {"allowed_scope": ["worktree"]},
            "milestones": [{"id": "M1", "title": "Implement feature", "task": "Create feature.txt", "covers": ["C1"], "risk": []}],
        }
        pf3 = pdir / "plan_rg.json"
        pf3.write_text(json.dumps(red_green_plan), encoding="utf-8")
        app3 = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pf3), run_id="red-to-green")
        w_real = self.tmp / "w_real.py"
        w_real.write_text("from pathlib import Path; Path('feature.txt').write_text('OK\\n', encoding='utf-8')\n", encoding="utf-8")
        rc3, out3 = nr.execute_run(state_dir=Path(app3["state_dir"]), is_resume=False, worker_argv=[sys.executable, str(w_real)])
        self.assertEqual(rc3, nr.EXIT_OK, out3)
        m1_done = out3["final_report"]["done_milestones"]["M1"]
        self.assertIsNotNone(m1_done.get("base_red"))
        self.assertTrue(m1_done["base_red"]["verified_red"])
        self.assertTrue(m1_done["evidence"]["ok"])

    def test_inbox_distinguishes_open_queued_and_committed(self) -> None:
        pdir = self.repo / ".nestra"
        pdir.mkdir(exist_ok=True)
        plan = {
            "schema_version": "0.6",
            "goal": "Inbox queued vs committed visibility",
            "criteria": [
                {
                    "id": "C1",
                    "text": "choice.txt exists",
                    "check": ["python3", "-c", "import pathlib, sys; sys.exit(0 if pathlib.Path('choice.txt').is_file() else 1)"],
                }
            ],
            "limits": {"wall_s": 120, "sessions": 3, "retries": 2, "session_s": 60},
            "permissions": {"allowed_scope": ["worktree"]},
            "milestones": [{"id": "M1", "title": "Ask", "task": "Ask owner", "covers": ["C1"], "risk": []}],
        }
        pf = pdir / "plan_q.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        app = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pf), run_id="inbox-vis")
        st_dir = Path(app["state_dir"])
        w_q = self.tmp / "w_q.py"
        w_q.write_text(
            "import json, os\nfrom pathlib import Path\n"
            "prompt = Path(os.environ['NESTRA_PROMPT_FILE']).read_text(encoding='utf-8')\n"
            "if 'Owner answer:' not in prompt:\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q1', 'prompt': 'Continue?'}), encoding='utf-8')\n"
            "else:\n"
            "    Path('choice.txt').write_text('yes\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )
        rc1, out1 = nr.execute_run(state_dir=st_dir, is_resume=False, worker_argv=[sys.executable, str(w_q)], push_notifier=lambda: None)
        self.assertEqual(rc1, nr.EXIT_WAITING)

        hdrs = self._pair(["read", "decide"], "iPhone")
        # Open (not yet queued)
        st_i1, _, raw_i1 = _raw_http(self.port, "GET", "/api/v1/inbox", headers=hdrs)
        self.assertEqual(st_i1, 200)
        self.assertEqual(json.loads(raw_i1)["items"][0]["decision_state"], "open")

        # Queue answer without auto-resume -> inbox clearly shows `queued`!
        st_a, _, raw_a = _raw_http(
            self.port,
            "POST",
            f"/api/v1/runs/{app['run_key']}/questions/q1/answer",
            headers=hdrs,
            body=json.dumps({"answer": "Yes", "expected_state_seq": out1["open_question"]["seq"], "idempotency_key": "idem-q1", "resume": False}).encode("utf-8"),
        )
        self.assertEqual(st_a, 202, raw_a)
        st_i2, _, raw_i2 = _raw_http(self.port, "GET", "/api/v1/inbox", headers=hdrs)
        self.assertEqual(st_i2, 200)
        item2 = json.loads(raw_i2)["items"][0]
        self.assertEqual(item2["decision_state"], "queued")
        self.assertEqual(item2["pending_answers"][0]["idempotency_key"], "idem-q1")

        # Runner commits -> inbox clears and answered_questions shows committed!
        rc2, _ = nr.execute_run(state_dir=st_dir, is_resume=True, worker_argv=[sys.executable, str(w_q)], push_notifier=lambda: None)
        self.assertEqual(rc2, nr.EXIT_OK)
        st_i3, _, raw_i3 = _raw_http(self.port, "GET", "/api/v1/inbox", headers=hdrs)
        self.assertEqual(json.loads(raw_i3)["items"], [])

    def test_challenge_round1_regressions(self) -> None:
        """Locks P1 #1 (unexecutable RED check), P1 #2 (empty reconcile + M1/M10 trailer), P2 #4 (0 tests), P2 #7 (QR UI)."""
        pdir = self.tmp / "r1_plans"
        pdir.mkdir(exist_ok=True)

        # P1 #1: Missing check executable must NEVER count as verified_red=True!
        missing_exec_plan = {
            "schema_version": "0.6",
            "goal": "Reject unexecutable behavioral check on base",
            "criteria": [
                {
                    "id": "C1",
                    "text": "Missing binary check",
                    "check": ["nonexistent_nestra_binary_xyz_999"],
                    "behavioral": True,
                }
            ],
            "limits": {"wall_s": 120, "sessions": 2, "retries": 1, "session_s": 60},
            "permissions": {"allowed_scope": ["worktree"]},
            "milestones": [{"id": "M1", "title": "Check", "task": "Work", "covers": ["C1"], "risk": []}],
        }
        pf_miss = pdir / "missing_exec.json"
        pf_miss.write_text(json.dumps(missing_exec_plan), encoding="utf-8")
        app_miss = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pf_miss), run_id="miss-exec")
        w_ok = self.tmp / "w_ok.py"
        w_ok.write_text("from pathlib import Path; Path('x.txt').write_text('ok\\n', encoding='utf-8')\n", encoding="utf-8")
        rc_m, out_m = nr.execute_run(state_dir=Path(app_miss["state_dir"]), is_resume=False, worker_argv=[sys.executable, str(w_ok)])
        self.assertEqual(rc_m, nr.EXIT_BLOCKED, out_m)
        self.assertIn("base_red_check_unexecutable", out_m["reason"])

        # P1 #2a: Empty trailer commit in worktree must NEVER be reconciled as DONE!
        rec_plan = {
            "schema_version": "0.6",
            "goal": "Reject empty reconciled trailer commit",
            "criteria": [
                {
                    "id": "C1",
                    "text": "README exists",
                    "check": ["python3", "-c", "import pathlib, sys; sys.exit(0 if pathlib.Path('README.md').is_file() else 1)"],
                }
            ],
            "limits": {"wall_s": 120, "sessions": 2, "retries": 1, "session_s": 60},
            "permissions": {"allowed_scope": ["worktree"]},
            "milestones": [{"id": "M1", "title": "Step", "task": "Do work", "covers": ["C1"], "risk": []}],
        }
        pf_rec = pdir / "rec_empty.json"
        pf_rec.write_text(json.dumps(rec_plan), encoding="utf-8")
        app_rec = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pf_rec), run_id="rec-empty")
        wt_rec = Path(app_rec["state_dir"]) / "worktree"
        subprocess.run(
            ["git", "commit", "--allow-empty", "-m", "feat(M1): empty\n\nNestra-Run: rec-empty\nNestra-Milestone: M1\nNestra-Attempt: 1\n"],
            cwd=str(wt_rec),
            check=True,
            capture_output=True,
        )
        rc_rec, out_rec = nr.execute_run(state_dir=Path(app_rec["state_dir"]), is_resume=True, worker_argv=[sys.executable, str(w_ok)])
        self.assertEqual(rc_rec, nr.EXIT_BLOCKED, out_rec)
        self.assertIn("empty_milestone_commit_forbidden", out_rec["reason"])

        # P1 #2a: Untagged commit followed by empty M1 trailer commit must ALSO fail reconciliation!
        (wt_rec / "untagged.txt").write_text("unrelated\n", encoding="utf-8")
        subprocess.run(["git", "add", "untagged.txt"], cwd=str(wt_rec), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "untagged setup"], cwd=str(wt_rec), check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "--allow-empty", "-m", "feat(M1): empty after untagged\n\nNestra-Run: rec-empty\nNestra-Milestone: M1\nNestra-Attempt: 2\n"],
            cwd=str(wt_rec),
            check=True,
            capture_output=True,
        )
        rc_rec2, out_rec2 = nr.execute_run(state_dir=Path(app_rec["state_dir"]), is_resume=True, worker_argv=[sys.executable, str(w_ok)])
        self.assertEqual(rc_rec2, nr.EXIT_BLOCKED, out_rec2)
        self.assertIn("empty_milestone_commit_forbidden", out_rec2["reason"])

        # P1 #2b: Exact trailer match must NOT confuse M1 with M10!
        subprocess.run(
            ["git", "commit", "--allow-empty", "-m", "feat(M10): ten\n\nNestra-Run: rec-empty\nNestra-Milestone: M10\nNestra-Attempt: 1\n"],
            cwd=str(wt_rec),
            check=True,
            capture_output=True,
        )
        self.assertTrue(nr._head_has_exact_milestone_trailer(wt_rec, "rec-empty", "M10"))
        self.assertFalse(nr._head_has_exact_milestone_trailer(wt_rec, "rec-empty", "M1"))

        # P2 #4: Fallback behavioral check uses host-approved `python3 -m unittest` (zero `-c`) and runner enforcement
        # rejects 0-test, all-skipped, and expected-failure-only suites while passing >=1 real passing test!
        import nestra_agent_tools as nat
        beh_cmd = nc._behavioral_check_for_milestone(1)
        self.assertEqual(
            nc.evaluate_plan_execution_gate({"criteria": [{"id": "C1", "check": beh_cmd}]})["execution_gate"],
            "ready",
        )
        tdir = self.repo / "tests"
        tdir.mkdir(exist_ok=True)
        empty_test = tdir / "test_m1_empty.py"
        empty_test.write_text("# zero tests here\n", encoding="utf-8")
        p_zero = subprocess.run(beh_cmd, cwd=str(self.repo), capture_output=True, text=True, check=False)
        ok_zero, _ = nat.check_behavioral_unittest_executed(beh_cmd, p_zero.stdout, p_zero.stderr)
        self.assertFalse(p_zero.returncode == 0 and ok_zero, "0 tests run must FAIL behavioral check")

        empty_test.write_text(
            "import unittest\nclass T(unittest.TestCase):\n    @unittest.skip('skipped')\n    def test_s(self): pass\n",
            encoding="utf-8",
        )
        p_skip = subprocess.run(beh_cmd, cwd=str(self.repo), capture_output=True, text=True, check=False)
        ok_skip, _ = nat.check_behavioral_unittest_executed(beh_cmd, p_skip.stdout, p_skip.stderr)
        self.assertFalse(p_skip.returncode == 0 and ok_skip, "All-skipped suite must FAIL behavioral check")

        # Expected-failure-only suite must FAIL (0 real passing tests)
        empty_test.write_text(
            "import unittest\nclass T(unittest.TestCase):\n    @unittest.expectedFailure\n    def test_xf(self): self.fail('xf')\n",
            encoding="utf-8",
        )
        p_xf = subprocess.run(beh_cmd, cwd=str(self.repo), capture_output=True, text=True, check=False)
        ok_xf, _ = nat.check_behavioral_unittest_executed(beh_cmd, p_xf.stdout, p_xf.stderr)
        self.assertFalse(p_xf.returncode == 0 and ok_xf, "Expected-failure-only suite must FAIL behavioral check")

        # 1 real passing test + 1 skipped setUpClass must PASS
        empty_test.write_text(
            "import unittest\n"
            "class S(unittest.TestCase):\n"
            "    @classmethod\n"
            "    def setUpClass(cls): raise unittest.SkipTest('optional')\n"
            "    def test_skipped_cls(self): pass\n"
            "class T(unittest.TestCase):\n"
            "    def test_real(self): self.assertEqual(1 + 1, 2)\n",
            encoding="utf-8",
        )
        p_real = subprocess.run(beh_cmd, cwd=str(self.repo), capture_output=True, text=True, check=False)
        ok_real, err_real = nat.check_behavioral_unittest_executed(beh_cmd, p_real.stdout, p_real.stderr)
        self.assertTrue(p_real.returncode == 0 and ok_real, f"{p_real.stderr} {err_real}")
        empty_test.unlink()

        # P1 #1b: Genuine failing test printing stderr on base MUST count as BASE_RED_VERIFIED and complete when fixed!
        gen_plan, _ = nc.build_plan_from_vision(vision="Implement widget calculation cleanly.", repo_path=self.repo)
        gen_plan["milestones"][0]["risk"] = []
        pf_gen = pdir / "gen_vision.json"
        pf_gen.write_text(json.dumps(gen_plan), encoding="utf-8")
        app_gen = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pf_gen), run_id="gen-red-green")
        w_gen = self.tmp / "w_gen.py"
        w_gen.write_text(
            "from pathlib import Path\n"
            "Path('tests').mkdir(exist_ok=True)\n"
            "Path('tests/test_m1_widget.py').write_text("
            "'import unittest\\nclass T(unittest.TestCase):\\n    def test_ok(self): self.assertEqual(2+2, 4)\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )
        rc_gen, out_gen = nr.execute_run(state_dir=Path(app_gen["state_dir"]), is_resume=False, worker_argv=[sys.executable, str(w_gen)])
        self.assertEqual(rc_gen, nr.EXIT_OK, out_gen)
        self.assertTrue(out_gen["final_report"]["done_milestones"]["M1"]["base_red"]["verified_red"])

        # P2 #7: Mission Control HTML renders pairing QR image from `ch.qr_svg`
        self.assertIn("data:image/svg+xml;charset=utf-8,", ui.HTML_TEMPLATE)
        self.assertIn("ch.qr_svg", ui.HTML_TEMPLATE)


if __name__ == "__main__":
    unittest.main()
