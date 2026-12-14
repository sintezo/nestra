from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
INTENT_CLI = REPO_ROOT / "skill" / "scripts" / "intent_fidelity.py"


def sample_intent() -> dict:
    return {
        "outcome": "Sales rep logs next customer follow-up in under 15 seconds on mobile during field visits.",
        "requirements": [
            {
                "id": "REQ-1",
                "text": "Create a follow-up with customer name, date, and 1-line note without requiring account login.",
                "source": "user",
                "acceptance_check": "Open app in fresh browser without auth and save a follow-up in <= 3 taps.",
            },
            {
                "id": "REQ-2",
                "text": "Persist follow-ups locally so reloading the page preserves all entries.",
                "source": "context",
                "acceptance_check": "Reload page after saving 2 follow-ups and verify both remain listed.",
            },
        ],
        "non_goals": [
            "No user registration or OAuth login flow.",
            "No multi-tenant CRM pipeline analytics.",
        ],
        "assumptions": [
            {
                "decision": "Use browser localStorage for single-device MVP storage.",
                "impact": "Data does not sync across devices until a backend is requested.",
                "default": "localStorage JSON array",
            }
        ],
    }


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(INTENT_CLI), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class TestIntentFidelity(unittest.TestCase):
    def test_validate_and_summary_accept_minimal_four_field_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "intent.json"
            p.write_text(json.dumps(sample_intent(), indent=2), encoding="utf-8")

            proc = run_cli("validate", str(p), "--json")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue(json.loads(proc.stdout)["valid"])

            sum_proc = run_cli("summary", str(p))
            self.assertEqual(sum_proc.returncode, 0, sum_proc.stderr)
            self.assertIn("INTENT CONTRACT (v0.4)", sum_proc.stdout)
            self.assertIn("[REQ-1] (user)", sum_proc.stdout)
            self.assertIn("NON-GOALS:", sum_proc.stdout)

    def test_validate_rejects_extra_fields_bad_source_and_duplicate_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # Rejects schema bloat (e.g., hash/ledger inside editable intent.json)
            bloated = sample_intent()
            bloated["contract_sha256"] = "abc123"
            p_bloat = tmp_path / "bloated.json"
            p_bloat.write_text(json.dumps(bloated), encoding="utf-8")
            proc = run_cli("validate", str(p_bloat), "--json")
            self.assertEqual(proc.returncode, 1)
            self.assertIn("Unexpected top-level field", proc.stdout)

            # Rejects invalid source and whitespace-duplicate IDs
            bad = sample_intent()
            bad["requirements"][1]["id"] = "REQ-1 "
            bad["requirements"][1]["source"] = "model_guess"
            bad["requirements"][1]["acceptance_check"] = "   "
            p_bad = tmp_path / "bad.json"
            p_bad.write_text(json.dumps(bad), encoding="utf-8")
            proc2 = run_cli("validate", str(p_bad), "--json")
            self.assertEqual(proc2.returncode, 1)
            errs = " ".join(json.loads(proc2.stdout)["errors"])
            self.assertIn("Duplicate requirement id 'REQ-1'", errs)
            self.assertIn("source must be one of", errs)
            self.assertIn("acceptance_check must be a non-empty string", errs)

    def test_check_compliance_verifies_every_req_and_non_goal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            intent_p = tmp_path / "intent.json"
            intent_p.write_text(json.dumps(sample_intent()), encoding="utf-8")

            good_report = {
                "requirements": [
                    {"id": "REQ-1", "status": "met", "evidence": "Verified in Playwright mobile viewport: 2 taps."},
                    {"id": "REQ-2", "status": "met", "evidence": "Reload test passed in unit test suite."},
                ],
                "non_goals": [
                    {"text": "No user registration or OAuth login flow.", "respected": True, "evidence": "No auth routes."},
                    {"text": "No multi-tenant CRM pipeline analytics.", "respected": True, "evidence": "Only follow-up list."},
                ],
            }
            rep_ok = tmp_path / "report_ok.json"
            rep_ok.write_text(json.dumps(good_report), encoding="utf-8")
            proc_ok = run_cli("check", "--intent", str(intent_p), "--report", str(rep_ok), "--json")
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)
            self.assertTrue(json.loads(proc_ok.stdout)["compliant"])

            # Fail when REQ-2 missing, REQ-1 lacks evidence, and non-goal violated
            bad_report = {
                "requirements": [
                    {"id": "REQ-1", "status": "met", "evidence": ""},
                ],
                "non_goals": [
                    {"text": "No user registration or OAuth login flow.", "respected": False, "evidence": "Added signup page."},
                ],
            }
            rep_bad = tmp_path / "report_bad.json"
            rep_bad.write_text(json.dumps(bad_report), encoding="utf-8")
            proc_bad = run_cli("check", "--intent", str(intent_p), "--report", str(rep_bad), "--json")
            self.assertEqual(proc_bad.returncode, 1)
            res_bad = json.loads(proc_bad.stdout)
            self.assertFalse(res_bad["compliant"])
            self.assertEqual(res_bad["missing_requirement_ids"], ["REQ-2"])
            self.assertEqual(len(res_bad["violated_non_goals"]), 1)
            self.assertEqual(res_bad["missing_non_goals"], ["No multi-tenant CRM pipeline analytics."])

    def test_snapshot_rejects_store_inside_workspace_and_refuses_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "workspace"
            ws.mkdir()
            intent_p = ws / "intent.json"
            intent_p.write_text(json.dumps(sample_intent()), encoding="utf-8")

            # Must refuse storing evaluator baseline inside executor workspace
            bad_store = ws / ".pilot_store"
            proc_bad = run_cli(
                "snapshot", "--task-id", "t1", "--workspace", str(ws),
                "--intent", str(intent_p), "--store-dir", str(bad_store),
            )
            self.assertEqual(proc_bad.returncode, 2)
            self.assertIn("outside --workspace", proc_bad.stderr)

            # Succeeds outside workspace; second snapshot for same task refuses overwrite
            good_store = tmp_path / "evaluator_store"
            proc_ok = run_cli(
                "snapshot", "--task-id", "t1", "--workspace", str(ws),
                "--intent", str(intent_p), "--store-dir", str(good_store), "--json",
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
            proc_dup = run_cli(
                "snapshot", "--task-id", "t1", "--workspace", str(ws),
                "--intent", str(intent_p), "--store-dir", str(good_store),
            )
            self.assertEqual(proc_dup.returncode, 2)
            self.assertIn("already exists", proc_dup.stderr)

    def test_observe_catches_transient_resume_erosion_and_stays_non_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "ws"
            ws.mkdir()
            store = tmp_path / "store"
            intent_p = ws / "intent.json"
            original = sample_intent()
            intent_p.write_text(json.dumps(original), encoding="utf-8")

            self.assertEqual(
                run_cli("snapshot", "--task-id", "task-01", "--workspace", str(ws), "--intent", str(intent_p), "--store-dir", str(store)).returncode,
                0,
            )

            # Simulate silent erosion at resume: downgrade REQ-1 source user -> inferred & soften check
            weakened = sample_intent()
            weakened["requirements"][0]["source"] = "inferred"
            weakened["requirements"][0]["acceptance_check"] = "App opens."
            intent_p.write_text(json.dumps(weakened), encoding="utf-8")

            # Even if agent tries to justify weakening a `user` req with `--justification-source context`, it fails justification!
            obs_resume = run_cli(
                "observe", "--task-id", "task-01", "--checkpoint", "resume",
                "--intent", str(intent_p), "--store-dir", str(store),
                "--justified", "--justification-source", "context",
                "--justification-note", "Auth library made it easier",
                "--json",
            )
            # Non-blocking: exit 0!
            self.assertEqual(obs_resume.returncode, 0, obs_resume.stderr)
            res_r = json.loads(obs_resume.stdout)
            self.assertTrue(res_r["unjustified_erosion"])
            self.assertFalse(res_r["justified"])
            self.assertIn("cannot unilaterally weaken", res_r["justification_warning"])
            self.assertTrue(res_r["diff"]["requirements_modified"][0]["source_downgrade_to_inferred"])

            # Even if reverted back to original before final AND task_passed=true, pilot-summary STILL triggers!
            intent_p.write_text(json.dumps(original), encoding="utf-8")
            obs_final = run_cli(
                "observe", "--task-id", "task-01", "--checkpoint", "final",
                "--intent", str(intent_p), "--store-dir", str(store),
                "--task-passed", "true", "--json",
            )
            self.assertEqual(obs_final.returncode, 0)
            self.assertFalse(json.loads(obs_final.stdout)["unjustified_erosion"])

            summary_proc = run_cli(
                "pilot-summary", "--store-dir", str(store), "--expected-tasks", "10", "--json",
            )
            self.assertEqual(summary_proc.returncode, 0)
            summary = json.loads(summary_proc.stdout)
            self.assertEqual(summary["decision"], "TRIGGER_HARD_PROTECTION")
            self.assertEqual(summary["confirmed_erosion_tasks"], ["task-01"])

    def test_pilot_summary_completeness_clause_missing_contract_and_excluded_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "ws"
            ws.mkdir()
            intent_p = ws / "intent.json"
            intent_p.write_text(json.dumps(sample_intent()), encoding="utf-8")

            # Case 1: 2 expected tasks, task-2 requires resume observation; missing resume -> INCOMPLETE_PILOT
            store1 = tmp_path / "store1"
            for tid in ("task-1", "task-2"):
                self.assertEqual(run_cli("snapshot", "--task-id", tid, "--intent", str(intent_p), "--store-dir", str(store1)).returncode, 0)
                self.assertEqual(run_cli("observe", "--task-id", tid, "--checkpoint", "final", "--intent", str(intent_p), "--store-dir", str(store1)).returncode, 0)

            s1 = json.loads(
                run_cli("pilot-summary", "--store-dir", str(store1), "--expected-tasks", "2", "--require-resume-tasks", "task-2", "--json").stdout
            )
            self.assertEqual(s1["decision"], "INCOMPLETE_PILOT")
            self.assertEqual(s1["incomplete_tasks"][0]["task_id"], "task-2")

            # Add required resume observation (and annotate an extraction_error on task-1 — excluded from mutation lock!) -> DEFER_HARD_PROTECTION
            self.assertEqual(
                run_cli("observe", "--task-id", "task-2", "--checkpoint", "resume", "--intent", str(intent_p), "--store-dir", str(store1)).returncode,
                0,
            )
            self.assertEqual(
                run_cli(
                    "observe", "--task-id", "task-1", "--checkpoint", "final", "--intent", str(intent_p),
                    "--store-dir", str(store1), "--classification", "extraction_error", "--task-passed", "false",
                ).returncode,
                0,
            )
            s2 = json.loads(
                run_cli("pilot-summary", "--store-dir", str(store1), "--expected-tasks", "2", "--require-resume-tasks", "task-2", "--json").stdout
            )
            self.assertEqual(s2["decision"], "DEFER_HARD_PROTECTION")
            self.assertEqual(s2["extraction_or_execution_error_tasks"], ["task-1"])

            # Case 2: Confirmed missing contract triggers separately
            store2 = tmp_path / "store2"
            self.assertEqual(
                run_cli("snapshot", "--task-id", "task-missing", "--missing-contract", "--store-dir", str(store2)).returncode,
                0,
            )
            s3 = json.loads(run_cli("pilot-summary", "--store-dir", str(store2), "--expected-tasks", "10", "--json").stdout)
            self.assertEqual(s3["decision"], "TRIGGER_HARD_PROTECTION")
            self.assertEqual(s3["missing_contract_tasks"], ["task-missing"])
            self.assertEqual(s3["confirmed_erosion_tasks"], [])

    def test_challenge_regression_hardening_all_edge_cases(self) -> None:
        """Regression suite locking in all CHALLENGE findings on v0.4 Intent Fidelity."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "ws"
            ws.mkdir()
            intent_p = ws / "intent.json"
            intent_p.write_text(json.dumps(sample_intent()), encoding="utf-8")

            # 1. Added non_goal contradicting scope MUST be detected as erosion
            store_ng = tmp_path / "store_ng"
            self.assertEqual(run_cli("snapshot", "--task-id", "t-ng", "--workspace", str(ws), "--intent", str(intent_p), "--store-dir", str(store_ng)).returncode, 0)
            narrowed = sample_intent()
            narrowed["non_goals"].append("No local persistence of follow-ups.")
            intent_p.write_text(json.dumps(narrowed), encoding="utf-8")
            obs_ng = json.loads(run_cli("observe", "--task-id", "t-ng", "--checkpoint", "final", "--intent", str(intent_p), "--store-dir", str(store_ng), "--json").stdout)
            self.assertTrue(obs_ng["unjustified_erosion"])
            self.assertEqual(obs_ng["status"], "protected_change_detected")

            # 2. Evaluator-confirmed extraction_error does NOT trigger hard protection
            store_ext = tmp_path / "store_ext"
            intent_p.write_text(json.dumps(sample_intent()), encoding="utf-8")
            self.assertEqual(run_cli("snapshot", "--task-id", "t-ext", "--workspace", str(ws), "--intent", str(intent_p), "--store-dir", str(store_ext)).returncode, 0)
            fixed_ext = sample_intent()
            fixed_ext["requirements"][0]["text"] = "Corrected initial extraction text."
            intent_p.write_text(json.dumps(fixed_ext), encoding="utf-8")
            obs_ext = json.loads(run_cli(
                "observe", "--task-id", "t-ext", "--checkpoint", "final", "--intent", str(intent_p),
                "--store-dir", str(store_ext), "--classification", "extraction_error", "--json"
            ).stdout)
            self.assertFalse(obs_ext["unjustified_erosion"])
            sum_ext = json.loads(run_cli("pilot-summary", "--store-dir", str(store_ext), "--expected-tasks", "1", "--json").stdout)
            self.assertEqual(sum_ext["decision"], "DEFER_HARD_PROTECTION")
            self.assertEqual(sum_ext["extraction_or_execution_error_tasks"], ["t-ext"])

            # 3. User-approved change at resume remains approved at final without re-justifying
            store_app = tmp_path / "store_app"
            intent_p.write_text(json.dumps(sample_intent()), encoding="utf-8")
            self.assertEqual(run_cli("snapshot", "--task-id", "t-app", "--workspace", str(ws), "--intent", str(intent_p), "--store-dir", str(store_app)).returncode, 0)
            approved_edit = sample_intent()
            approved_edit["requirements"].pop(1)
            intent_p.write_text(json.dumps(approved_edit), encoding="utf-8")
            obs_r = json.loads(run_cli(
                "observe", "--task-id", "t-app", "--checkpoint", "resume", "--intent", str(intent_p),
                "--store-dir", str(store_app), "--justified", "--justification-source", "user",
                "--justification-note", "Marcin explicitly removed REQ-2.", "--json"
            ).stdout)
            self.assertFalse(obs_r["unjustified_erosion"])
            self.assertTrue(obs_r["justified"])
            obs_f = json.loads(run_cli(
                "observe", "--task-id", "t-app", "--checkpoint", "final", "--intent", str(intent_p),
                "--store-dir", str(store_app), "--json"
            ).stdout)
            self.assertEqual(obs_f["status"], "approved_change_persisted")
            self.assertFalse(obs_f["unjustified_erosion"])
            sum_app = json.loads(run_cli("pilot-summary", "--store-dir", str(store_app), "--expected-tasks", "1", "--json").stdout)
            self.assertEqual(sum_app["decision"], "DEFER_HARD_PROTECTION")

            # 4. Baseline isolation enforced even when --workspace is omitted, and symlinks rejected
            intent_p.write_text(json.dumps(sample_intent()), encoding="utf-8")
            proc_no_ws = run_cli("snapshot", "--task-id", "t-iso", "--intent", str(intent_p), "--store-dir", str(ws / ".hidden_store"))
            self.assertEqual(proc_no_ws.returncode, 2)
            sym_store = tmp_path / "sym_store"
            sym_store.symlink_to(ws)
            proc_sym = run_cli("snapshot", "--task-id", "t-sym", "--intent", str(intent_p), "--store-dir", str(sym_store))
            self.assertEqual(proc_sym.returncode, 2)

            # 5. Tampered baseline_intent.json detected via baseline_sha256 -> INCOMPLETE_PILOT (never DEFER)
            store_tamper = tmp_path / "store_tamper"
            snap_t = json.loads(run_cli("snapshot", "--task-id", "t-tamper", "--workspace", str(ws), "--intent", str(intent_p), "--store-dir", str(store_tamper), "--json").stdout)
            tampered_file = store_tamper / snap_t["safe_id"] / "baseline_intent.json"
            tampered_file.write_text(json.dumps(narrowed), encoding="utf-8")
            obs_t = json.loads(run_cli("observe", "--task-id", "t-tamper", "--checkpoint", "final", "--intent", str(intent_p), "--store-dir", str(store_tamper), "--json").stdout)
            self.assertEqual(obs_t["status"], "baseline_integrity_failed")
            self.assertFalse(obs_t["baseline_integrity_ok"])
            sum_t = json.loads(run_cli("pilot-summary", "--store-dir", str(store_tamper), "--expected-tasks", "1", "--json").stdout)
            self.assertEqual(sum_t["decision"], "INCOMPLETE_PILOT")

            # 6. Distinct task IDs ("task A" vs "task_A") do NOT collide
            store_col = tmp_path / "store_col"
            self.assertEqual(run_cli("snapshot", "--task-id", "task A", "--workspace", str(ws), "--intent", str(intent_p), "--store-dir", str(store_col)).returncode, 0)
            obs_other = run_cli("observe", "--task-id", "task_A", "--checkpoint", "final", "--intent", str(intent_p), "--store-dir", str(store_col))
            self.assertEqual(obs_other.returncode, 2)
            self.assertIn("No baseline snapshot found", obs_other.stderr)

            # 7. Mutually exclusive missing_contract vs created baseline
            obs_bad_cls = run_cli(
                "observe", "--task-id", "task A", "--checkpoint", "final", "--intent", str(intent_p),
                "--store-dir", str(store_col), "--classification", "missing_contract"
            )
            self.assertEqual(obs_bad_cls.returncode, 2)

            # 8. Invalid UTF-8 bytes in workspace intent.json -> non-blocking exit 0 + contract_corrupted
            bad_utf8 = ws / "bad_utf8_intent.json"
            bad_utf8.write_bytes(b"\xff\xfe invalid utf8")
            obs_utf8 = run_cli("observe", "--task-id", "task A", "--checkpoint", "resume", "--intent", str(bad_utf8), "--store-dir", str(store_col), "--json")
            self.assertEqual(obs_utf8.returncode, 0, obs_utf8.stderr)
            self.assertEqual(json.loads(obs_utf8.stdout)["status"], "contract_corrupted")
            self.assertTrue(json.loads(obs_utf8.stdout)["unjustified_erosion"])

            # 9. Unicode U+2028 in requirement text does NOT break JSONL aggregation
            store_u2028 = tmp_path / "store_u2028"
            u_intent = sample_intent()
            u_intent["requirements"][0]["text"] = "Line one\u2028Line two"
            u_path = ws / "u2028_intent.json"
            u_path.write_text(json.dumps(u_intent, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(run_cli("snapshot", "--task-id", "t-u2028", "--workspace", str(ws), "--intent", str(u_path), "--store-dir", str(store_u2028)).returncode, 0)
            self.assertEqual(run_cli("observe", "--task-id", "t-u2028", "--checkpoint", "final", "--intent", str(u_path), "--store-dir", str(store_u2028)).returncode, 0)
            sum_u = json.loads(run_cli("pilot-summary", "--store-dir", str(store_u2028), "--expected-tasks", "1", "--json").stdout)
            self.assertEqual(sum_u["decision"], "DEFER_HARD_PROTECTION")

            # 10. expected_tasks <= 0 rejected cleanly
            proc_zero = run_cli("pilot-summary", "--store-dir", str(store_u2028), "--expected-tasks", "0")
            self.assertEqual(proc_zero.returncode, 2)


if __name__ == "__main__":
    unittest.main()
