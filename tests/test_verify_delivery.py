from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skill" / "scripts"
VERIFY_CLI = SCRIPTS_DIR / "verify_delivery.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from nestra_common import build_delivery_report_block  # noqa: E402
from verify_delivery import (  # noqa: E402
    EXIT_FAIL,
    EXIT_PASS,
    EXIT_UNVERIFIED,
    EXIT_USAGE,
    validate_delivery_report_data,
)


class TestVerifyDelivery(unittest.TestCase):
    def run_cli(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(VERIFY_CLI), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def test_file_snapshot_and_restore_preserves_complete_first_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "index.html"
            session = root / "session"
            original = "<!doctype html><html><body><h1>Working v1</h1></body></html>\n"
            target.write_text(original, encoding="utf-8")

            p1 = self.run_cli("snapshot", "--target", str(target), "--session-dir", str(session), "--json")
            self.assertEqual(p1.returncode, EXIT_PASS, p1.stderr)
            snap = json.loads(p1.stdout)
            self.assertTrue(snap["snapshot_created"])

            # Refuses to overwrite existing baseline without --force
            p_dup = self.run_cli("snapshot", "--target", str(target), "--session-dir", str(session), "--json")
            self.assertEqual(p_dup.returncode, EXIT_USAGE)

            # Corrupt/truncate target during a failed fix attempt, then restore
            target.write_text("<html><body>TRUNCATED", encoding="utf-8")
            p_res = self.run_cli("restore", "--session-dir", str(session), "--json")
            self.assertEqual(p_res.returncode, EXIT_PASS, p_res.stderr)
            self.assertEqual(target.read_text(encoding="utf-8"), original)

    def test_dir_snapshot_restore_and_integrity_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / "app"
            app_dir.mkdir()
            (app_dir / "index.html").write_text("<div>ok</div>", encoding="utf-8")
            (app_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
            session = root / "session"

            p1 = self.run_cli("snapshot", "--target", str(app_dir), "--session-dir", str(session), "--json")
            self.assertEqual(p1.returncode, EXIT_PASS, p1.stderr)

            # Modify file + add stray file
            (app_dir / "index.html").write_text("BROKEN", encoding="utf-8")
            (app_dir / "stray.tmp").write_text("junk", encoding="utf-8")

            p_res = self.run_cli("restore", "--session-dir", str(session), "--json")
            self.assertEqual(p_res.returncode, EXIT_PASS, p_res.stderr)
            self.assertEqual((app_dir / "index.html").read_text(encoding="utf-8"), "<div>ok</div>")
            self.assertFalse((app_dir / "stray.tmp").exists())

            # Tamper with archived snapshot and verify restore refuses
            (session / "snapshot" / "index.html").write_text("TAMPERED", encoding="utf-8")
            p_tamper = self.run_cli("restore", "--session-dir", str(session), "--json")
            self.assertEqual(p_tamper.returncode, EXIT_USAGE)
            self.assertIn("checksum mismatch", p_tamper.stderr)

    def test_rejects_overlapping_session_empty_target_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty_file = root / "empty.html"
            empty_file.write_text("", encoding="utf-8")
            p_empty = self.run_cli("snapshot", "--target", str(empty_file), "--session-dir", str(root / "s1"))
            self.assertEqual(p_empty.returncode, EXIT_USAGE)

            app_dir = root / "app"
            app_dir.mkdir()
            (app_dir / "index.html").write_text("<p>hi</p>", encoding="utf-8")
            # Session inside target dir must be rejected
            p_inside = self.run_cli("snapshot", "--target", str(app_dir), "--session-dir", str(app_dir / ".session"))
            self.assertEqual(p_inside.returncode, EXIT_USAGE)

            # Target symlink must be rejected
            link = root / "link.html"
            link.symlink_to(app_dir / "index.html")
            p_sym = self.run_cli("snapshot", "--target", str(link), "--session-dir", str(root / "s2"))
            self.assertEqual(p_sym.returncode, EXIT_USAGE)

    def test_web_probe_pass_ignores_diagnostic_warnings_and_no_probe_is_unverified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Intentionally omit </html> and include TODO: diagnostic-only must NOT fail a passing probe
            html = root / "index.html"
            html.write_text("<body><h1>Inbox</h1><!-- TODO: polish --></body>", encoding="utf-8")

            # Without a runtime probe, verdict MUST be UNVERIFIED (never PASS)
            s_unv = root / "session_unv"
            p_unv = self.run_cli(
                "run",
                "--target-type", "web",
                "--target", str(html),
                "--acceptance", "Open inbox and read heading",
                "--session-dir", str(s_unv),
                "--json",
            )
            self.assertEqual(p_unv.returncode, EXIT_UNVERIFIED, p_unv.stderr)
            r_unv = json.loads(p_unv.stdout)
            self.assertEqual(r_unv["verdict"], "UNVERIFIED")
            self.assertFalse(r_unv["runtime_executed"])
            self.assertTrue(any(d["code"] == "missing_html_closing_tag" for d in r_unv["diagnostics"]))
            self.assertTrue(any(d["code"] == "todo_placeholders_present" for d in r_unv["diagnostics"]))

            # With an actual runtime probe fetching NESTRA_VERIFY_URL, PASS succeeds despite diagnostics
            probe = root / "probe.py"
            probe.write_text(
                "import os, urllib.request\n"
                "body = urllib.request.urlopen(os.environ['NESTRA_VERIFY_URL']).read().decode('utf-8')\n"
                "assert '<h1>Inbox</h1>' in body, 'missing heading'\n",
                encoding="utf-8",
            )
            s_pass = root / "session_pass"
            p_pass = self.run_cli(
                "run",
                "--target-type", "web",
                "--target", str(html),
                "--acceptance", "Load page over HTTP and verify Inbox heading renders",
                "--probe-script", str(probe),
                "--session-dir", str(s_pass),
                "--json",
            )
            self.assertEqual(p_pass.returncode, EXIT_PASS, p_pass.stderr + p_pass.stdout)
            r_pass = json.loads(p_pass.stdout)
            self.assertEqual(r_pass["verdict"], "PASS")
            self.assertTrue(r_pass["runtime_executed"])
            self.assertTrue(r_pass["snapshot_available"])
            self.assertTrue(r_pass["diagnostics"])  # Diagnostic hints preserved without causing false FAIL

    def test_cli_probe_isolated_cwd_fail_fix_retest_and_max_attempts_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "calc.py"
            app.write_text("import sys\nprint(int(sys.argv[1]) + 99)\n", encoding="utf-8")
            session = root / "session"
            probe = root / "probe_cli.py"
            probe.write_text(
                "import os, pathlib, subprocess, sys\n"
                "pathlib.Path('scratch_from_probe.txt').write_text('tmp')\n"
                "out = subprocess.check_output([sys.executable, os.environ['NESTRA_VERIFY_TARGET'], '2'], text=True).strip()\n"
                "assert out == '4', f'expected 4 got {out}'\n",
                encoding="utf-8",
            )

            # Attempt 1: FAIL
            p1 = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "calc.py 2 prints 4",
                "--probe-script", str(probe),
                "--session-dir", str(session),
                "--json",
            )
            self.assertEqual(p1.returncode, EXIT_FAIL)
            r1 = json.loads(p1.stdout)
            self.assertEqual(r1["verdict"], "FAIL")
            self.assertEqual(r1["attempt"], 1)
            # Isolated temp cwd must not pollute target directory
            self.assertFalse((root / "scratch_from_probe.txt").exists())

            # Fix bug & Attempt 2: PASS (attempting to inflate max-attempts/budget must be ignored)
            app.write_text("import sys\nprint(int(sys.argv[1]) + 2)\n", encoding="utf-8")
            p2 = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "calc.py 2 prints 4",
                "--probe-script", str(probe),
                "--session-dir", str(session),
                "--max-attempts", "99",
                "--budget-seconds", "999",
                "--json",
            )
            self.assertEqual(p2.returncode, EXIT_PASS, p2.stderr + p2.stdout)
            r2 = json.loads(p2.stdout)
            self.assertEqual(r2["verdict"], "PASS")
            self.assertEqual(r2["attempt"], 2)
            self.assertEqual(r2["max_attempts"], 2)
            self.assertEqual(r2["budget_seconds"], 30.0)

            # Attempt 3: blocked by hard max_attempts=2 cap
            p3 = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "calc.py 2 prints 4",
                "--probe-script", str(probe),
                "--session-dir", str(session),
                "--json",
            )
            self.assertEqual(p3.returncode, EXIT_UNVERIFIED)
            r3 = json.loads(p3.stdout)
            self.assertEqual(r3["reason"], "max_attempts_exceeded")
            self.assertFalse(r3["runtime_executed"])

    def test_shared_budget_timeout_kills_process_group_and_blocks_overbudget_retest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "app.py"
            app.write_text("print('hi')\n", encoding="utf-8")
            session = root / "session"
            slow_probe = root / "slow.py"
            slow_probe.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")

            p1 = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "finishes within shared 1.2s budget",
                "--probe-script", str(slow_probe),
                "--session-dir", str(session),
                "--budget-seconds", "1.2",
                "--json",
            )
            self.assertEqual(p1.returncode, EXIT_UNVERIFIED)
            r1 = json.loads(p1.stdout)
            self.assertTrue(r1["timed_out"])
            self.assertEqual(r1["verdict"], "UNVERIFIED")
            self.assertLessEqual(r1["remaining_budget_seconds"], 0.5)

            # Second run must immediately stop with budget_exhausted (shared budget enforced!)
            fast_probe = root / "fast.py"
            fast_probe.write_text("print('ok')\n", encoding="utf-8")
            p2 = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "finishes within shared 1.2s budget",
                "--probe-script", str(fast_probe),
                "--session-dir", str(session),
                "--json",
            )
            self.assertEqual(p2.returncode, EXIT_UNVERIFIED)
            r2 = json.loads(p2.stdout)
            self.assertEqual(r2["reason"], "budget_exhausted")
            self.assertFalse(r2["runtime_executed"])

    def test_missing_python_playwright_returns_unverified_not_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            html = root / "index.html"
            html.write_text("<!doctype html><html><body>ok</body></html>", encoding="utf-8")
            probe = root / "pw_probe.py"
            probe.write_text("from playwright.sync_api import sync_playwright\n", encoding="utf-8")
            session = root / "session"

            # Only assert unavailable behavior when playwright is not installed in this Python env
            p = self.run_cli(
                "run",
                "--target-type", "web",
                "--target", str(html),
                "--acceptance", "Playwright opens page",
                "--probe-script", str(probe),
                "--session-dir", str(session),
                "--json",
            )
            report = json.loads(p.stdout)
            if report["verdict"] == "UNVERIFIED":
                self.assertEqual(p.returncode, EXIT_UNVERIFIED)
                self.assertEqual(report["reason"], "playwright_unavailable")
                self.assertFalse(report["runtime_executed"])

    def test_delivery_report_validation_and_challenge_block_injection(self) -> None:
        # Forged PASS with runtime_executed=False must be rejected!
        forged = {
            "verdict": "PASS",
            "runtime_executed": False,
            "reason": "static_only",
            "target_type": "web",
            "acceptance": "Click submit",
        }
        errs = validate_delivery_report_data(forged)
        self.assertTrue(any("runtime_executed=true" in e for e in errs))

        with tempfile.TemporaryDirectory() as tmp:
            rep = Path(tmp) / "last_report.json"
            rep.write_text(
                json.dumps(
                    {
                        "verdict": "PASS",
                        "runtime_executed": True,
                        "reason": "probe_passed",
                        "probe_returncode": 0,
                        "target_type": "web",
                        "acceptance": "Open message, change status, verify after reload",
                        "attempt": 1,
                        "max_attempts": 2,
                        "duration_seconds": 2.4,
                        "elapsed_seconds": 2.4,
                        "budget_seconds": 30.0,
                        "timed_out": False,
                        "diagnostics": [],
                    }
                ),
                encoding="utf-8",
            )
            block = build_delivery_report_block(str(rep))
            self.assertIn("WORKING DELIVERY VERIFICATION REPORT (v0.5", block)
            self.assertIn("Open message, change status, verify after reload", block)
            self.assertIn('"probe_returncode": 0', block)

    def test_challenge_regression_forged_contradictory_pass_rejected(self) -> None:
        # Forged PASS with non-zero returncode or non-probe_passed reason must be rejected
        contradictory = {
            "verdict": "PASS",
            "runtime_executed": True,
            "reason": "probe_exit_7",
            "probe_returncode": 7,
            "timed_out": False,
            "target_type": "cli",
            "acceptance": "CLI runs",
            "attempt": 1,
            "max_attempts": 2,
            "elapsed_seconds": 0.1,
            "budget_seconds": 30.0,
        }
        errs = validate_delivery_report_data(contradictory)
        self.assertTrue(any("probe_returncode=0" in e for e in errs))
        self.assertTrue(any("probe_passed" in e for e in errs))

        with tempfile.TemporaryDirectory() as tmp:
            rep = Path(tmp) / "bad_pass.json"
            rep.write_text(json.dumps(contradictory), encoding="utf-8")
            with self.assertRaises(ValueError):
                build_delivery_report_block(str(rep))

    def test_challenge_regression_rollback_ancestor_symlink_overlap_hardlink_and_orphan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Ancestor replaced with symlink must NOT delete unrelated files
            parent = root / "parent"
            app = parent / "app"
            app.mkdir(parents=True)
            (app / "a.txt").write_text("ONE", encoding="utf-8")
            (app / "empty_dir").mkdir()
            session = root / "session"

            p_snap = self.run_cli("snapshot", "--target", str(app), "--session-dir", str(session), "--json")
            self.assertEqual(p_snap.returncode, EXIT_PASS, p_snap.stderr)

            other = root / "other"
            (other / "app").mkdir(parents=True)
            (other / "app" / "independent.txt").write_text("KEEP", encoding="utf-8")
            import shutil

            shutil.rmtree(parent)
            parent.symlink_to(other)
            p_res = self.run_cli("restore", "--session-dir", str(session), "--json")
            self.assertEqual(p_res.returncode, EXIT_USAGE)
            self.assertTrue((other / "app" / "independent.txt").exists())

            # Restore real parent and test hard-link aliasing + empty dir preservation
            parent.unlink()
            app.mkdir(parents=True)
            (app / "a.txt").write_text("ONE", encoding="utf-8")
            (app / "b.txt").write_text("TWO", encoding="utf-8")
            session2 = root / "session2"
            p_snap2 = self.run_cli("snapshot", "--target", str(app), "--session-dir", str(session2), "--json")
            self.assertEqual(p_snap2.returncode, EXIT_PASS, p_snap2.stderr)
            (app / "a.txt").unlink()
            os.link(session2 / "snapshot" / "b.txt", app / "a.txt")
            p_res2 = self.run_cli("restore", "--session-dir", str(session2), "--json")
            self.assertEqual(p_res2.returncode, EXIT_PASS, p_res2.stderr)
            self.assertEqual((app / "a.txt").read_text(encoding="utf-8"), "ONE")
            self.assertEqual((app / "b.txt").read_text(encoding="utf-8"), "TWO")
            self.assertEqual((session2 / "snapshot" / "b.txt").read_text(encoding="utf-8"), "TWO")

            # 2. Moving session inside target before restore must fail without deleting session
            moved_session = app / "moved_session"
            shutil.move(str(session2), str(moved_session))
            p_overlap = self.run_cli("restore", "--session-dir", str(moved_session), "--json")
            self.assertEqual(p_overlap.returncode, EXIT_USAGE)
            self.assertTrue((moved_session / "snapshot" / "a.txt").exists())

            # 3. Orphan snapshot (session.json removed) must refuse overwrite without --force
            session3 = root / "session3"
            p_snap3 = self.run_cli("snapshot", "--target", str(app / "a.txt"), "--session-dir", str(session3))
            self.assertEqual(p_snap3.returncode, EXIT_PASS)
            (session3 / "session.json").unlink()
            (app / "a.txt").write_text("BROKEN", encoding="utf-8")
            p_orphan = self.run_cli("snapshot", "--target", str(app / "a.txt"), "--session-dir", str(session3))
            self.assertEqual(p_orphan.returncode, EXIT_USAGE)
            self.assertEqual((session3 / "snapshot" / "a.txt").read_text(encoding="utf-8"), "ONE")

    def test_challenge_regression_unreadable_and_dir_symlink_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "app"
            app.mkdir()
            (app / "a.txt").write_text("ONE", encoding="utf-8")
            outside = root / "outside"
            outside.mkdir()
            (app / "linked_dir").symlink_to(outside)

            p_sym = self.run_cli("snapshot", "--target", str(app), "--session-dir", str(root / "s_sym"))
            self.assertEqual(p_sym.returncode, EXIT_USAGE)
            self.assertIn("symlink directory", p_sym.stderr)

    def test_challenge_regression_concurrent_runs_static_blank_descendants_and_env_errors(self) -> None:
        import concurrent.futures

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "app.py"
            app.write_text("print('ok')\n", encoding="utf-8")

            # 1. Static-only commands and whitespace-only commands must return UNVERIFIED, never PASS
            s_static = root / "s_static"
            p_st = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "runs",
                "--probe-cmd", "node --check app.js",
                "--session-dir", str(s_static),
                "--json",
            )
            self.assertEqual(p_st.returncode, EXIT_UNVERIFIED)
            self.assertEqual(json.loads(p_st.stdout)["reason"], "static_only_probe_rejected")

            s_blank = root / "s_blank"
            p_bl = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "runs",
                "--probe-cmd", "   ",
                "--session-dir", str(s_blank),
                "--json",
            )
            self.assertEqual(p_bl.returncode, EXIT_UNVERIFIED)
            self.assertEqual(json.loads(p_bl.stdout)["reason"], "empty_probe_command")

            # 2. Concurrent runs must respect max_attempts=1 via interprocess flock
            s_par = root / "s_par"
            marker_log = root / "runs.log"
            probe_par = root / "probe_par.py"
            probe_par.write_text(
                f"import time\nwith open({str(marker_log)!r}, 'a') as f: f.write('x\\n')\ntime.sleep(0.25)\n",
                encoding="utf-8",
            )
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                futs = [
                    pool.submit(
                        self.run_cli,
                        "run",
                        "--target-type", "cli",
                        "--target", str(app),
                        "--acceptance", "serialized",
                        "--probe-script", str(probe_par),
                        "--session-dir", str(s_par),
                        "--max-attempts", "1",
                        "--json",
                    )
                    for _ in range(3)
                ]
                results = [f.result() for f in futs]
            pass_count = sum(1 for r in results if r.returncode == EXIT_PASS)
            self.assertEqual(pass_count, 1)
            self.assertEqual(len(marker_log.read_text(encoding="utf-8").splitlines()), 1)

            # 3. Surviving grandchild ignoring SIGTERM must be killed cleanly even after normal probe exit
            s_clean = root / "s_clean"
            child_marker = root / "escaped.txt"
            probe_bg = root / "probe_bg.py"
            probe_bg.write_text(
                "import subprocess, sys\n"
                f"code = \"import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(0.6); open({str(child_marker)!r}, 'w').write('leaked')\"\n"
                "subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n",
                encoding="utf-8",
            )
            p_bg = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "no leaked children",
                "--probe-script", str(probe_bg),
                "--session-dir", str(s_clean),
                "--json",
            )
            self.assertEqual(p_bg.returncode, EXIT_PASS)
            import time

            time.sleep(0.8)
            self.assertFalse(child_marker.exists(), "Background descendant survived verify_delivery cleanup!")

            # 4. Non-UTF-8 probe output and missing binary (argv + cmd 127) must finalize cleanly
            s_bin = root / "s_bin"
            probe_bin = root / "probe_bin.py"
            probe_bin.write_text("import sys; sys.stdout.buffer.write(b'\\xff\\xfeok\\n')\n", encoding="utf-8")
            p_bin = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "handles non-utf8",
                "--probe-script", str(probe_bin),
                "--session-dir", str(s_bin),
                "--max-attempts", "1",
                "--json",
            )
            self.assertEqual(p_bin.returncode, EXIT_PASS)
            p_bin2 = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "handles non-utf8",
                "--probe-script", str(probe_bin),
                "--session-dir", str(s_bin),
                "--json",
            )
            self.assertEqual(p_bin2.returncode, EXIT_UNVERIFIED)
            self.assertEqual(json.loads(p_bin2.stdout)["reason"], "max_attempts_exceeded")

            s_miss = root / "s_miss"
            p_miss = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "missing binary",
                "--probe-argv", '["definitely_nonexistent_binary_nestra_xyz"]',
                "--session-dir", str(s_miss),
                "--json",
            )
            self.assertEqual(p_miss.returncode, EXIT_UNVERIFIED)
            self.assertIn("launch_failed", json.loads(p_miss.stdout)["reason"])

            # 5. Tight attempt-timeout must not allow late PASS (no 0.1s floor)
            s_floor = root / "s_floor"
            probe_slow = root / "probe_tiny.py"
            probe_slow.write_text("import time; time.sleep(0.08)\n", encoding="utf-8")
            p_floor = self.run_cli(
                "run",
                "--target-type", "cli",
                "--target", str(app),
                "--acceptance", "respects tight timeout",
                "--probe-script", str(probe_slow),
                "--session-dir", str(s_floor),
                "--attempt-timeout", "0.01",
                "--json",
            )
            self.assertEqual(p_floor.returncode, EXIT_UNVERIFIED)
            self.assertTrue(json.loads(p_floor.stdout)["timed_out"])

            # 6. Python 3.9-compatible Playwright node_modules discovery (no Path.parents[:4] slice crash)
            from verify_delivery import _find_local_playwright_node_paths

            fake_pw = root / "node_modules" / "playwright"
            fake_pw.mkdir(parents=True)
            found_paths = _find_local_playwright_node_paths(root)
            self.assertIn(str((root / "node_modules").resolve()), found_paths)


if __name__ == "__main__":
    unittest.main()
