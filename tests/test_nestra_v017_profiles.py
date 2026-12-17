"""v0.17.0 tests for orthogonal Quality Profiles (`engineering` + `product`), one-way diff escalation, NOT_RUN vs UNVERIFIED, and Morning Digest surfacing."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "skill" / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import nestra_profiles as np_mod
import nestra_run as nr


class ProfileResolverTests(unittest.TestCase):
    def test_project_agnostic_gui_detection_catches_non_nestra_paths(self) -> None:
        # Specifically verifies Astra's finding: mobile/Sources/LoginView.swift and web/routes/Profile.tsx
        # must trigger product + visual evidence without any hardcoded app name!
        for path in ("mobile/Sources/LoginView.swift", "web/routes/Profile.tsx", "frontend/components/Modal.vue"):
            with self.subTest(path=path):
                res = np_mod.resolve_profiles(
                    explicit_profiles=["engineering"],
                    goal="Add profile endpoint",
                    touched_files=[path],
                )
                self.assertEqual(res["profiles"], ["engineering", "product"])
                self.assertEqual(res["routing_source"], "explicit+diff_escalation")
                self.assertTrue(res["escalated"])
                self.assertTrue(res["requires_visual_evidence"])

    def test_pure_backend_has_zero_product_or_visual_overhead(self) -> None:
        res = np_mod.resolve_profiles(
            goal="Harden SQLite lock retry logic",
            task="Add atomic file lock and timeout backoff in backend service",
            risk=["concurrency", "security"],
            touched_files=["backend/store.py", "tests/test_store.py"],
        )
        self.assertEqual(res["profiles"], ["engineering"])
        self.assertEqual(res["routing_source"], "auto")
        self.assertFalse(res["escalated"])
        self.assertFalse(res["requires_visual_evidence"])

    def test_backend_xml_routes_and_kotlin_do_not_false_escalate_product(self) -> None:
        for path in (
            "backend/pom.xml",
            "backend/routes/health.py",
            "backend/src/Parser.kt",
            "backend/src/UserService.java",
            "backend/src/model/BookReview.java",
            "backend/src/main/resources/strings.xml",
        ):
            with self.subTest(path=path):
                res = np_mod.resolve_profiles(
                    goal="Harden backend health endpoint and parser",
                    touched_files=[path],
                )
                self.assertEqual(res["profiles"], ["engineering"])
                self.assertFalse(res["escalated"])
                self.assertFalse(res["requires_visual_evidence"])
        # Real Android layout XML, values themes/strings XML, MainActivity.java & Compose Screen Kotlin MUST trigger product + visual evidence.
        for ui_path in (
            "android/app/src/main/res/layout/activity_main.xml",
            "android/app/src/main/res/values/themes.xml",
            "res/values/strings.xml",
            "app/src/MainActivity.java",
            "app/src/main/java/com/example/QRActivity.java",
            "app/src/main/java/com/example/PDFView.kt",
            "android/ui/LoginScreen.kt",
        ):
            with self.subTest(ui_path=ui_path):
                res = np_mod.resolve_profiles(
                    explicit_profiles=["engineering"],
                    goal="Add login endpoint",
                    touched_files=[ui_path],
                )
                self.assertEqual(res["profiles"], ["engineering", "product"])
                self.assertTrue(res["requires_visual_evidence"])

    def test_test_and_doc_diffs_with_html_fixtures_do_not_escalate_product(self) -> None:
        parser_test_diff = (
            "diff --git a/tests/test_parser.py b/tests/test_parser.py\n"
            "--- a/tests/test_parser.py\n"
            "+++ b/tests/test_parser.py\n"
            "@@ -1 +1,2 @@\n"
            "+assert parse('<button>Go</button>') == 'Go'\n"
        )
        res = np_mod.resolve_profiles(
            goal="Fix HTML token parser edge case",
            touched_files=["tests/test_parser.py"],
            diff_text=parser_test_diff,
        )
        self.assertEqual(res["profiles"], ["engineering"])
        self.assertFalse(res["escalated"])
        self.assertFalse(res["requires_visual_evidence"])

        doc_diff = (
            "diff --git a/docs/usage.md b/docs/usage.md\n"
            "--- a/docs/usage.md\n"
            "+++ b/docs/usage.md\n"
            "@@ -1 +1,2 @@\n"
            "+Example: `<button aria-label='Save'>Save</button>`\n"
        )
        res_doc = np_mod.resolve_profiles(
            goal="Document parser CLI flags",
            touched_files=["docs/usage.md"],
            diff_text=doc_diff,
        )
        self.assertEqual(res_doc["profiles"], ["engineering"])
        self.assertFalse(res_doc["requires_visual_evidence"])

    def test_generic_goal_with_ordinary_test_diff_does_not_force_escalation(self) -> None:
        res = np_mod.resolve_profiles(
            goal="Implement widget calculation cleanly.",
            task="Add unit test for widget math",
            risk=[],
            touched_files=["tests/test_m1_widget.py"],
        )
        self.assertEqual(res["profiles"], ["engineering"])
        self.assertEqual(res["routing_source"], "auto")
        self.assertFalse(res["escalated"])
        self.assertEqual(nr._apply_profile_risks([], res), [])

    def test_non_gui_product_workflow_does_not_require_visual_screenshots(self) -> None:
        res = np_mod.resolve_profiles(
            explicit_profiles=["product"],
            goal="Clarify CLI onboarding copy and error recovery workflow",
            task="Improve decision wording and recovery prompts in CLI",
            touched_files=["cli/onboarding_copy.md"],
        )
        self.assertEqual(res["profiles"], ["product"])
        self.assertFalse(res["requires_visual_evidence"])

    def test_one_way_escalation_never_drops_explicit_profile(self) -> None:
        res = np_mod.resolve_profiles(
            explicit_profiles=["product"],
            goal="Update onboarding flow",
            touched_files=["backend/api.py"],
        )
        self.assertEqual(res["profiles"], ["engineering", "product"])
        self.assertEqual(res["routing_source"], "explicit+diff_escalation")
        self.assertTrue(res["escalated"])

    def test_evaluate_profile_results_distinguishes_not_run_and_unverified(self) -> None:
        r_not_run = np_mod.evaluate_profile_results(
            ["engineering", "product"],
            engineering_status="FIX_REQUIRED",
            product_status="NOT_RUN",
        )
        self.assertFalse(r_not_run["ok"])
        self.assertEqual(r_not_run["not_run_profiles"], ["product"])
        self.assertEqual(r_not_run["unverified_profiles"], [])
        self.assertEqual(r_not_run["summary"], "Engineering: FIX_REQUIRED · Product: NOT_RUN")

        r_unv = np_mod.evaluate_profile_results(
            ["engineering", "product"],
            engineering_status="PASS",
            product_status="UNVERIFIED",
        )
        self.assertFalse(r_unv["ok"])
        self.assertEqual(r_unv["unverified_profiles"], ["product"])
        self.assertEqual(r_unv["summary"], "Engineering: PASS · Product: UNVERIFIED")

        r_ok = np_mod.evaluate_profile_results(
            ["engineering", "product"],
            engineering_status="PASS",
            product_status="PASS",
        )
        self.assertTrue(r_ok["ok"])
        self.assertEqual(r_ok["summary"], "Engineering: PASS · Product: PASS")


class RunnerProfileGateIntegrationTests(unittest.TestCase):
    def test_validate_plan_accepts_optional_profiles_and_rejects_unknown(self) -> None:
        plan = {
            "schema_version": "0.6",
            "goal": "Hybrid login flow",
            "criteria": [{"id": "C1", "text": "works", "check": [sys.executable, "-c", "print('ok')"]}],
            "milestones": [{
                "id": "M1",
                "title": "Auth + Login screen",
                "task": "Implement token auth and mobile login screen",
                "covers": ["C1"],
                "risk": ["security"],
                "profiles": ["product", "engineering"],
            }],
            "limits": {"wall_s": 600, "sessions": 4, "retries": 1, "session_s": 120},
            "permissions": {"allowed_scope": ["worktree"], "allow_production_actions": False},
        }
        validated = nr.normalize_and_validate_plan(plan)
        self.assertEqual(validated["milestones"][0]["profiles"], ["engineering", "product"])

        bad = json.loads(json.dumps(plan))
        bad["milestones"][0]["profiles"] = ["growth"]
        with self.assertRaisesRegex(ValueError, "unknown profile"):
            nr.normalize_and_validate_plan(bad)

    def test_replan_cannot_downgrade_quality_profiles(self) -> None:
        base_ms = [{
            "id": "M1",
            "title": "Auth + UI",
            "task": "Build flow",
            "covers": ["C1"],
            "risk": ["security"],
            "profiles": ["engineering", "product"],
        }]
        plan_snap = {
            "schema_version": "0.6",
            "goal": "Hybrid flow",
            "criteria": [{"id": "C1", "text": "ok", "check": ["true"]}],
            "milestones": base_ms,
            "limits": {"wall_s": 600, "sessions": 4, "retries": 1, "session_s": 120},
            "permissions": {"allowed_scope": ["worktree"], "allow_production_actions": False},
        }
        approval = {
            "plan_snapshot": plan_snap,
            "criteria_sha256": nr._canonical_hash(plan_snap["criteria"]),
            "limits_sha256": nr._canonical_hash(plan_snap["limits"]),
            "permissions_sha256": nr._canonical_hash(plan_snap["permissions"]),
        }
        # Downgrade product -> forbidden!
        updated, _, err = nr._validate_replan_proposal(
            proposal={"adjust_milestones": {"M1": {"profiles": ["engineering"]}}},
            approval=approval,
            current_milestones=base_ms,
            done_ids=set(),
            replan_added_so_far=0,
        )
        self.assertIsNone(updated)
        self.assertIn("replan_forbidden", err or "")

        # Auto-detected product/hybrid milestone (no explicit profiles!) must ALSO forbid downgrade to engineering-only!
        auto_ms = [{
            "id": "M1",
            "title": "CLI onboarding",
            "task": "Improve CLI onboarding copy and error recovery",
            "covers": ["C1"],
            "risk": [],
        }]
        auto_plan = dict(plan_snap, milestones=auto_ms)
        auto_approval = dict(approval, plan_snapshot=auto_plan)
        updated_auto, _, err_auto = nr._validate_replan_proposal(
            proposal={"adjust_milestones": {"M1": {"profiles": ["engineering"]}}},
            approval=auto_approval,
            current_milestones=auto_ms,
            done_ids=set(),
            replan_added_so_far=0,
        )
        self.assertIsNone(updated_auto)
        self.assertIn("replan_forbidden", err_auto or "")

    def test_untracked_ui_markup_file_escalates_identically_before_and_after_git_add(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nestra-v017-untracked-") as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            (repo / "README.md").write_text("init\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
            base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            # Untracked test/doc files with HTML fixtures MUST NOT escalate product!
            (repo / "tests").mkdir(exist_ok=True)
            (repo / "tests" / "test_parser.py").write_text("assert parse('<button>Go</button>') == 'Go'\n", encoding="utf-8")
            (repo / "notes.md").write_text("Example: `<button>Save</button>`\n", encoding="utf-8")
            plan = {"goal": "Add helper module", "criteria": []}
            ms = {"id": "M1", "title": "M1", "task": "Add parser test", "covers": [], "risk": []}
            res_ignored = nr._resolve_milestone_profiles(repo, plan, ms, [], base_sha)
            self.assertEqual(res_ignored["profiles"], ["engineering"])
            self.assertFalse(res_ignored["requires_visual_evidence"])

            # Also test as 33rd untracked file (>32) and >262144 bytes!
            for idx in range(35):
                (repo / f"a_{idx:02d}.txt").write_text("plain\n", encoding="utf-8")
            (repo / "render.js").write_text(("/* pad */\n" * 30000) + "export function f() { return '<button>Go</button>'; }\n", encoding="utf-8")
            plan = {"goal": "Add helper module", "criteria": []}
            ms = {"id": "M1", "title": "M1", "task": "Add render helper", "covers": [], "risk": []}

            before_add = nr._resolve_milestone_profiles(repo, plan, ms, [], base_sha)
            self.assertIn("product", before_add["profiles"])
            self.assertTrue(before_add["requires_visual_evidence"])

            subprocess.run(["git", "add", "render.js"], cwd=repo, check=True)
            after_add = nr._resolve_milestone_profiles(repo, plan, ms, [], base_sha)
            self.assertEqual(before_add["profiles"], after_add["profiles"])
            self.assertTrue(after_add["requires_visual_evidence"])

    def test_unavailable_reviewer_ignores_partial_stdout_and_marks_not_run(self) -> None:
        prof_dec = {
            "profiles": ["engineering", "product"],
            "routing_source": "explicit",
            "reasons": ["explicit:engineering,product"],
            "escalated": False,
            "requires_visual_evidence": True,
        }
        crashed = nr.BoundedResult(75, "PROFILE_VERDICT[engineering]: PASS\n", "quota", 0.5, False, False, None)
        v = nr._challenge_verdict(crashed, "/tmp/ev.txt", 0.5, profile_decision=prof_dec)
        self.assertFalse(v["ok"])
        self.assertTrue(v["unavailable"])
        self.assertEqual(v["profile_results"], {"engineering": "NOT_RUN", "product": "NOT_RUN"})

        # Signal kill (rc=-9) AFTER printing PASS verdicts MUST still mark unavailable=True & NOT_RUN!
        killed = nr.BoundedResult(
            -9,
            "PROFILE_VERDICT[engineering]: PASS\nPROFILE_VERDICT[product]: PASS\nCHALLENGE_VERDICT: APPROVE\n",
            "killed",
            0.5,
            False,
            False,
            None,
        )
        vk = nr._challenge_verdict(killed, "/tmp/ev.txt", 0.5, profile_decision=prof_dec, has_visual_evidence=True, enforce_visual_evidence=True)
        self.assertFalse(vk["ok"])
        self.assertTrue(vk["unavailable"])
        self.assertEqual(vk["profile_results"], {"engineering": "NOT_RUN", "product": "NOT_RUN"})

    def test_apply_profile_risks_triggers_challenge_for_explicit_product_without_risks(self) -> None:
        prof_dec = np_mod.resolve_profiles(
            explicit_profiles=["product"],
            goal="Refine CLI onboarding copy",
            touched_files=["cli/onboarding_copy.md"],
        )
        self.assertEqual(nr._apply_profile_risks([], prof_dec), ["profile:product"])

    def test_hybrid_challenge_blocks_when_only_engineering_passes_and_surfaces_digest(self) -> None:
        prof_dec = {
            "profiles": ["engineering", "product"],
            "routing_source": "auto+diff_escalation",
            "reasons": ["risk:security", "diff_escalation:product(web/routes/Profile.tsx)"],
            "escalated": True,
            "requires_visual_evidence": True,
        }
        # Reviewer approves both profiles in text but misses visual captures on native path -> product forced UNVERIFIED!
        res_missing_pixels = nr.BoundedResult(
            0,
            "Code looks solid.\nPROFILE_VERDICT[engineering]: PASS\nPROFILE_VERDICT[product]: PASS\nCHALLENGE_VERDICT: APPROVE\n",
            "",
            1.0,
            False,
            False,
            None,
        )
        verdict = nr._challenge_verdict(
            res_missing_pixels,
            "/tmp/ev.txt",
            1.0,
            profile_decision=prof_dec,
            has_visual_evidence=False,
            enforce_visual_evidence=True,
        )
        self.assertFalse(verdict["ok"])
        self.assertTrue(verdict["unverified"])
        self.assertEqual(verdict["profile_results"], {"engineering": "PASS", "product": "UNVERIFIED"})
        self.assertEqual(verdict["profile_summary"], "Engineering: PASS · Product: UNVERIFIED")

        # Partial profile verdicts (engineering PASS + global APPROVE, omitting product) MUST fail closed as product=UNVERIFIED!
        res_omitted_prod = nr.BoundedResult(
            0,
            "PROFILE_VERDICT[engineering]: PASS\nCHALLENGE_VERDICT: APPROVE\n",
            "",
            1.0,
            False,
            False,
            None,
        )
        v_omitted = nr._challenge_verdict(
            res_omitted_prod,
            "/tmp/ev.txt",
            1.0,
            profile_decision=prof_dec,
            has_visual_evidence=True,
            enforce_visual_evidence=False,
        )
        self.assertFalse(v_omitted["ok"])
        self.assertTrue(v_omitted["unverified"])
        self.assertEqual(v_omitted["profile_results"], {"engineering": "PASS", "product": "UNVERIFIED"})

        # Strict native single-profile product run with bare global APPROVE (no PROFILE_VERDICT[product]) MUST fail closed as UNVERIFIED!
        prod_only = {
            "profiles": ["product"],
            "routing_source": "explicit",
            "reasons": ["explicit:product"],
            "escalated": False,
            "requires_visual_evidence": True,
        }
        v_prod_bare = nr._challenge_verdict(
            nr.BoundedResult(0, "Looks good.\nCHALLENGE_VERDICT: APPROVE\n", "", 0.5, False, False, None),
            "/tmp/ev.txt",
            0.5,
            profile_decision=prod_only,
            has_visual_evidence=True,
            enforce_visual_evidence=True,
        )
        self.assertFalse(v_prod_bare["ok"])
        self.assertTrue(v_prod_bare["unverified"])
        self.assertEqual(v_prod_bare["profile_results"], {"product": "UNVERIFIED"})

        # Reviewer explicitly passes engineering and flags product P1 -> blocked!
        res_split = nr.BoundedResult(
            0,
            "PROFILE_VERDICT[engineering]: PASS\nPROFILE_VERDICT[product]: FIX_REQUIRED\nCHALLENGE_VERDICT: FIX_REQUIRED\n",
            "",
            1.2,
            False,
            False,
            None,
        )
        v_split = nr._challenge_verdict(
            res_split,
            "/tmp/ev.txt",
            1.2,
            profile_decision=prof_dec,
            has_visual_evidence=True,
            enforce_visual_evidence=True,
        )
        self.assertFalse(v_split["ok"])
        self.assertEqual(v_split["profile_results"], {"engineering": "PASS", "product": "FIX_REQUIRED"})

        # Morning Digest surfaces Quality Profiles cleanly in JSON, Markdown, and HTML!
        approval = {
            "run_id": "hybrid-demo",
            "branch": "feat/hybrid",
            "base_sha": "0" * 40,
            "worktree_path": "/tmp/nestra-hybrid-demo",
            "plan_snapshot": {
                "goal": "Hybrid auth + UI",
                "criteria": [{"id": "C1", "text": "ok", "check": ["true"]}],
                "milestones": [{"id": "M1", "title": "M1", "task": "t", "covers": ["C1"], "risk": ["security"]}],
                "limits": {"wall_s": 600, "sessions": 4, "retries": 1, "session_s": 120},
                "permissions": {"allowed_scope": ["worktree"], "allow_production_actions": False},
            },
        }
        entries = [
            {"seq": 1, "event": "APPROVED", "milestone": None, "attempt": 0, "elapsed_s": 0.0, "evidence": None},
            {"seq": 2, "event": "CHALLENGE_FAIL", "milestone": "M1", "attempt": 1, "elapsed_s": 1.2, "evidence": v_split, "note": v_split["reason"]},
            {"seq": 3, "event": "BLOCKED", "milestone": "M1", "attempt": 1, "elapsed_s": 0.0, "evidence": v_split, "note": "Product gate failed"},
        ]
        digest = nr._morning_digest(approval, entries, [])
        self.assertEqual(len(digest["quality_profiles"]), 1)
        self.assertEqual(digest["quality_profiles"][0]["profile_results"], {"engineering": "PASS", "product": "FIX_REQUIRED"})
        md, html_doc = nr._render_digest(digest)
        self.assertIn("## Quality Profiles", md)
        self.assertIn("Engineering: PASS · Product: FIX_REQUIRED", md)
        self.assertIn("Quality Profiles", html_doc)

        # SOLO retry recovery: attempt 1 VERIFY_FAIL (FIX_REQUIRED) -> attempt 2 DONE (_done_profile_evidence) overwrites Digest to PASS!
        solo_prof = {"profiles": ["engineering"], "routing_source": "auto", "escalated": False, "requires_visual_evidence": False}
        solo_entries = [
            {"seq": 1, "event": "APPROVED", "milestone": None, "attempt": 0, "elapsed_s": 0.0, "evidence": None},
            {"seq": 2, "event": "VERIFY_FAIL", "milestone": "M1", "attempt": 1, "elapsed_s": 0.5, "evidence": {"profiles": ["engineering"], "routing_source": "auto", "profile_results": {"engineering": "FIX_REQUIRED"}, "profile_summary": "Engineering: FIX_REQUIRED"}},
            {"seq": 3, "event": "DONE", "milestone": "M1", "attempt": 2, "elapsed_s": 0.0, "evidence": {"verify": {"ok": True}, **nr._done_profile_evidence(solo_prof, None)}},
            {"seq": 4, "event": "COMPLETED", "milestone": None, "attempt": 0, "elapsed_s": 0.0, "evidence": None},
        ]
        solo_digest = nr._morning_digest(approval, solo_entries, [])
        self.assertEqual(solo_digest["status"], "COMPLETED")
        self.assertEqual(solo_digest["quality_profiles"][0]["profile_results"], {"engineering": "PASS"})

    def test_installer_copies_nestra_profiles(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nestra-v017-inst-") as tmp:
            env = dict(os.environ, HOME=tmp)
            installer = Path(__file__).resolve().parents[1] / "install.sh"
            subprocess.run(["bash", str(installer), "--target", "codex"], env=env, check=True, capture_output=True)
            self.assertTrue((Path(tmp) / ".codex" / "skills" / "nestra" / "scripts" / "nestra_profiles.py").is_file())

    def test_living_eyes_captured_before_product_challenge_attaches_images(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="nestra-v017-eyes-") as tmp:
            root = Path(tmp)
            repo = root / "repo"
            runs_root = root / "runs"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            (repo / "README.md").write_text("init\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)

            plan_path = root / "plan.json"
            plan = {
                "schema_version": "0.6",
                "goal": "Build login screen UI",
                "criteria": [{
                    "id": "C1",
                    "text": "UI screen exists",
                    "check": [sys.executable, "-c", "import pathlib, sys; sys.exit(0 if pathlib.Path('web/Login.tsx').is_file() else 1)"],
                    "living_eyes_url": "http://127.0.0.1:4173/login",
                }],
                "milestones": [{
                    "id": "M1",
                    "title": "Login screen",
                    "task": "Create web/Login.tsx",
                    "covers": ["C1"],
                    "risk": ["ui"],
                    "profiles": ["product"],
                }],
                "limits": {"wall_s": 120, "sessions": 2, "retries": 1, "session_s": 60},
                "permissions": {"allowed_scope": ["worktree"], "allow_production_actions": False},
            }
            plan_path.write_text(json.dumps(plan), encoding="utf-8")

            import nestra_ui as ui
            app = ui.approve_via_cockpit(runs_root=runs_root, repo_path=str(repo), plan_path=str(plan_path), run_id="eyes-pre-ch")

            worker = root / "worker.py"
            worker.write_text(
                "from pathlib import Path\n"
                "Path('web').mkdir(exist_ok=True)\n"
                "Path('web/Login.tsx').write_text('export function Login(){ return <button>Sign in</button>; }\\n', encoding='utf-8')\n",
                encoding="utf-8",
            )
            seen_images_file = root / "seen_images.txt"
            challenger = root / "challenger.py"
            challenger.write_text(
                f"import os, pathlib\n"
                f"pathlib.Path({str(seen_images_file)!r}).write_text(os.environ.get('NESTRA_CHALLENGE_IMAGES', ''), encoding='utf-8')\n"
                f"print('PROFILE_VERDICT[product]: PASS\\nCHALLENGE_VERDICT: APPROVE')\n",
                encoding="utf-8",
            )

            real_run_bounded = nr._run_bounded_argv
            eyes_calls: list[str] = []

            def fake_run_bounded(argv, **kwargs):
                if len(argv) >= 3 and str(argv[1]).endswith("verify_delivery.py") and argv[2] == "eyes":
                    shot_idx = argv.index("--screenshot") + 1
                    shot_path = Path(argv[shot_idx])
                    shot_path.parent.mkdir(parents=True, exist_ok=True)
                    # Minimal PNG header bytes so _discover_visual_challenge_evidence picks it up as a regular .png
                    shot_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
                    eyes_calls.append(str(shot_path))
                    return nr.BoundedResult(0, json.dumps({"ok": True}), "", 0.01, False, False, None)
                return real_run_bounded(argv, **kwargs)

            with mock.patch.object(nr, "_run_bounded_argv", side_effect=fake_run_bounded):
                rc, out = nr.execute_run(
                    state_dir=Path(app["state_dir"]),
                    is_resume=False,
                    worker_argv=[sys.executable, str(worker)],
                    challenge_argv=[sys.executable, str(challenger)],
                )
            self.assertEqual(rc, nr.EXIT_OK, out)
            self.assertGreaterEqual(len(eyes_calls), 1)
            self.assertIn("living_eyes_C1.png", seen_images_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
