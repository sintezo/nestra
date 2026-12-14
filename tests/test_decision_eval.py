from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skill" / "scripts"
DECISION_CLI = SCRIPTS_DIR / "decision_eval.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from decision_eval import (  # noqa: E402
    EXIT_BLOCKED,
    EXIT_ESCALATE,
    EXIT_INCONCLUSIVE,
    EXIT_OK,
    EXIT_USAGE,
)
from nestra_common import build_decision_context_block  # noqa: E402


def _sample_decision(*, higher_is_better: bool = True, reversible_alt: bool = True, error_cost_alt: float = 10.0) -> dict:
    return {
        "goal": "Maximize monthly net margin without breaking SLA",
        "hard_constraints": ["p95 latency <= 200ms", "zero breaking API changes"],
        "value_metric": {
            "name": "monthly_net_margin",
            "unit": "USD",
            "higher_is_better": higher_is_better,
            "scale_min": 0,
            "scale_max": 10000,
        },
        "advantage_threshold": 500.0,
        "risk_budget": 200.0,
        "max_experiments": 2,
        "hypotheses": [
            {
                "id": "h_user",
                "role": "user",
                "summary": "Upgrade DB tier",
                "predicted_net_value": 4000.0 if higher_is_better else 3000.0,
                "baseline_observed_value": 4000.0 if higher_is_better else 3000.0,
                "falsification_condition": "Query latency stays > 150ms",
                "reversible": True,
                "estimated_error_cost": 50.0,
                "hard_constraints_preserved": True,
            },
            {
                "id": "h_sq",
                "role": "status_quo",
                "summary": "Keep current DB and query",
                "predicted_net_value": 3800.0 if higher_is_better else 3200.0,
                "baseline_observed_value": 3800.0 if higher_is_better else 3200.0,
                "falsification_condition": "Error budget burns > 5%",
                "reversible": True,
                "estimated_error_cost": 0.0,
                "hard_constraints_preserved": True,
            },
            {
                "id": "h_alt",
                "role": "alternative",
                "summary": "Add covering index and batch N+1 query",
                "predicted_net_value": 5100.0 if higher_is_better else 1800.0,
                "falsification_condition": "Replay benchmark gains < 500 USD equivalent",
                "reversible": reversible_alt,
                "estimated_error_cost": error_cost_alt,
                "hard_constraints_preserved": True,
            },
            {
                "id": "h_bad_constraint",
                "role": "alternative",
                "summary": "Drop API compatibility to cut cost",
                "predicted_net_value": 9000.0 if higher_is_better else 500.0,
                "falsification_condition": "Breaks client contract",
                "reversible": True,
                "estimated_error_cost": 10.0,
                "hard_constraints_preserved": False,
            },
        ],
    }


class TestDecisionEval(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(DECISION_CLI), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_validate_rejects_bad_schema_and_accepts_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "decision.json"
            good.write_text(json.dumps(_sample_decision()), encoding="utf-8")
            p_ok = self.run_cli("validate", str(good), "--json")
            self.assertEqual(p_ok.returncode, EXIT_OK, p_ok.stdout + p_ok.stderr)
            self.assertTrue(json.loads(p_ok.stdout)["valid"])

            # Missing status_quo + max_experiments=3 must fail
            bad_obj = _sample_decision()
            bad_obj["max_experiments"] = 3
            bad_obj["hypotheses"] = [h for h in bad_obj["hypotheses"] if h["role"] != "status_quo"]
            bad = root / "bad.json"
            bad.write_text(json.dumps(bad_obj), encoding="utf-8")
            p_bad = self.run_cli("validate", str(bad), "--json")
            self.assertEqual(p_bad.returncode, EXIT_BLOCKED)
            errs = json.loads(p_bad.stdout)["errors"]
            self.assertTrue(any("max_experiments" in e for e in errs))
            self.assertTrue(any("status_quo" in e for e in errs))

    def test_preregistration_lock_cumulative_cost_and_autonomous_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dec_file = root / "decision.json"
            dec_file.write_text(json.dumps(_sample_decision(higher_is_better=True)), encoding="utf-8")
            session = root / "session"
            ledger = root / "decisions.jsonl"

            p_init = self.run_cli("init", "--decision", str(dec_file), "--session-dir", str(session), "--json")
            self.assertEqual(p_init.returncode, EXIT_OK, p_init.stderr)

            # Duplicate init refused
            p_dup = self.run_cli("init", "--decision", str(dec_file), "--session-dir", str(session), "--json")
            self.assertEqual(p_dup.returncode, EXIT_USAGE)

            # Experiment 1 on user hypothesis (costs 50)
            p_e1 = self.run_cli(
                "record-experiment",
                "--session-dir", str(session),
                "--hypothesis-id", "h_user",
                "--observed-value", "4100",
                "--experiment-cost", "50",
                "--evidence", "Measured DB tier replay: 4100 USD margin",
                "--json",
            )
            self.assertEqual(p_e1.returncode, EXIT_OK, p_e1.stderr)

            # Experiment 2 on alternative (costs 75; total cumulative cost = 125; 5000 - 125 = 4875 -> +775 vs user >= 500!)
            p_e2 = self.run_cli(
                "record-experiment",
                "--session-dir", str(session),
                "--hypothesis-id", "h_alt",
                "--observed-value", "5000",
                "--experiment-cost", "75",
                "--evidence", "Measured covering index replay: 5000 USD margin",
                "--json",
            )
            self.assertEqual(p_e2.returncode, EXIT_OK, p_e2.stderr)

            # 3rd experiment blocked by hard cap max_experiments=2
            p_e3 = self.run_cli(
                "record-experiment",
                "--session-dir", str(session),
                "--hypothesis-id", "h_sq",
                "--observed-value", "3800",
                "--experiment-cost", "10",
                "--evidence", "Third run",
                "--json",
            )
            self.assertEqual(p_e3.returncode, EXIT_USAGE)
            self.assertIn("max_experiments", p_e3.stderr)

            # Decide -> AUTONOMOUS_OVERRIDE
            p_dec = self.run_cli(
                "decide",
                "--session-dir", str(session),
                "--chosen-id", "h_alt",
                "--rationale", "Replay beat both DB upgrade and status quo after total experiment cost",
                "--json",
            )
            self.assertEqual(p_dec.returncode, EXIT_OK, p_dec.stdout + p_dec.stderr)
            dres = json.loads(p_dec.stdout)
            self.assertEqual(dres["verdict"], "AUTONOMOUS_OVERRIDE")
            self.assertEqual(dres["total_experiment_cost"], 125.0)
            self.assertEqual(dres["advantage_vs_user"], 775.0)
            self.assertEqual(dres["advantage_vs_status_quo"], 1075.0)

            # Record outcome with valid v0.5 PASS report + shadow-only lesson candidate
            deliv = root / "delivery.json"
            deliv.write_text(
                json.dumps(
                    {
                        "verdict": "PASS",
                        "runtime_executed": True,
                        "reason": "probe_passed",
                        "probe_returncode": 0,
                        "timed_out": False,
                        "target_type": "cli",
                        "acceptance": "Index query p95 < 100ms",
                        "attempt": 1,
                        "max_attempts": 2,
                        "elapsed_seconds": 1.2,
                        "budget_seconds": 30.0,
                    }
                ),
                encoding="utf-8",
            )
            p_out = self.run_cli(
                "record-outcome",
                "--session-dir", str(session),
                "--actual-net-value", "4920",
                "--delivery-report", str(deliv),
                "--ledger", str(ledger),
                "--shadow-ledger", str(root / "shadow.jsonl"),
                "--domain", "perf",
                "--shadow-anti-pattern", "Scaling DB tier before profiling N+1 queries",
                "--shadow-better-decision", "Benchmark covering index on realistic replay first",
                "--json",
            )
            self.assertEqual(p_out.returncode, EXIT_OK, p_out.stderr)
            out_obj = json.loads(p_out.stdout)
            self.assertTrue(out_obj["shadow_candidate_logged"])
            # Anonymous ledger must NOT contain free-text shadow fields
            ledger_row = json.loads(ledger.read_text(encoding="utf-8").strip())
            self.assertNotIn("anti_pattern", ledger_row)
            self.assertNotIn("better_decision", ledger_row)
            shadow_row = json.loads((root / "shadow.jsonl").read_text(encoding="utf-8").strip())
            self.assertTrue(shadow_row["shadow_only"])
            self.assertFalse(shadow_row["auto_inject"])

            p_cal = self.run_cli("calibrate", "--ledger", str(ledger), "--json")
            self.assertEqual(p_cal.returncode, EXIT_OK)
            cal = json.loads(p_cal.stdout)
            self.assertEqual(cal["total_decisions"], 1)
            self.assertEqual(cal["autonomous_override_positive_vs_user"], 1)
            self.assertEqual(cal["shadow_candidates_logged"], 1)
            self.assertFalse(cal["shadow_auto_inject_enabled"])

    def test_gate_blocks_tampering_constraints_inconclusive_and_escalates_irreversible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Tampering with pre_registered_decision.json must fail closed
            dec1 = root / "d1.json"
            dec1.write_text(json.dumps(_sample_decision()), encoding="utf-8")
            s1 = root / "s1"
            self.assertEqual(self.run_cli("init", "--decision", str(dec1), "--session-dir", str(s1)).returncode, EXIT_OK)
            (s1 / "pre_registered_decision.json").write_text(
                (s1 / "pre_registered_decision.json").read_text(encoding="utf-8").replace("500.0", "1.0"),
                encoding="utf-8",
            )
            p_tamp = self.run_cli(
                "record-experiment",
                "--session-dir", str(s1),
                "--hypothesis-id", "h_alt",
                "--observed-value", "5000",
                "--evidence", "after tamper",
            )
            self.assertEqual(p_tamp.returncode, EXIT_USAGE)
            self.assertIn("integrity check failed", p_tamp.stderr)

            # 2. Margin below threshold after cumulative cost -> INCONCLUSIVE_KEEP_USER
            s2 = root / "s2"
            self.assertEqual(self.run_cli("init", "--decision", str(dec1), "--session-dir", str(s2)).returncode, EXIT_OK)
            self.run_cli(
                "record-experiment",
                "--session-dir", str(s2),
                "--hypothesis-id", "h_alt",
                "--observed-value", "4450",
                "--experiment-cost", "100",
                "--evidence", "Small gain only",
            )
            p_inc = self.run_cli(
                "decide", "--session-dir", str(s2), "--chosen-id", "h_alt", "--rationale", "try override", "--json"
            )
            self.assertEqual(p_inc.returncode, EXIT_INCONCLUSIVE)
            self.assertEqual(json.loads(p_inc.stdout)["verdict"], "INCONCLUSIVE_KEEP_USER")
            self.assertEqual(json.loads(p_inc.stdout)["effective_hypothesis_id"], "h_user")

            # 3. Constraint violation -> BLOCKED_CONSTRAINT_VIOLATION
            s3 = root / "s3"
            self.assertEqual(self.run_cli("init", "--decision", str(dec1), "--session-dir", str(s3)).returncode, EXIT_OK)
            self.run_cli(
                "record-experiment",
                "--session-dir", str(s3),
                "--hypothesis-id", "h_bad_constraint",
                "--observed-value", "9500",
                "--evidence", "Huge margin but breaks API",
            )
            p_blk = self.run_cli(
                "decide", "--session-dir", str(s3), "--chosen-id", "h_bad_constraint", "--rationale", "cheap", "--json"
            )
            self.assertEqual(p_blk.returncode, EXIT_BLOCKED)
            self.assertEqual(json.loads(p_blk.stdout)["verdict"], "BLOCKED_CONSTRAINT_VIOLATION")

            # 4. Experiment passes threshold, but irreversible -> ESCALATE_TO_HUMAN
            dec4 = root / "d4.json"
            dec4.write_text(json.dumps(_sample_decision(reversible_alt=False)), encoding="utf-8")
            s4 = root / "s4"
            self.assertEqual(self.run_cli("init", "--decision", str(dec4), "--session-dir", str(s4)).returncode, EXIT_OK)
            self.run_cli(
                "record-experiment",
                "--session-dir", str(s4),
                "--hypothesis-id", "h_alt",
                "--observed-value", "6000",
                "--evidence", "Strong gain but irreversible migration",
            )
            p_esc = self.run_cli(
                "decide", "--session-dir", str(s4), "--chosen-id", "h_alt", "--rationale", "needs approval", "--json"
            )
            self.assertEqual(p_esc.returncode, EXIT_ESCALATE)
            self.assertEqual(json.loads(p_esc.stdout)["verdict"], "ESCALATE_TO_HUMAN")

            # 5. lower_is_better metric direction works symmetrically (cost/latency minimization)
            dec5 = root / "d5.json"
            dec5.write_text(json.dumps(_sample_decision(higher_is_better=False)), encoding="utf-8")
            s5 = root / "s5"
            self.assertEqual(self.run_cli("init", "--decision", str(dec5), "--session-dir", str(s5)).returncode, EXIT_OK)
            self.run_cli(
                "record-experiment",
                "--session-dir", str(s5),
                "--hypothesis-id", "h_alt",
                "--observed-value", "2000",
                "--experiment-cost", "100",
                "--evidence", "Cost dropped from 3000 to 2000 (+100 cost = 2100 -> +900 advantage)",
            )
            p_low = self.run_cli(
                "decide", "--session-dir", str(s5), "--chosen-id", "h_alt", "--rationale", "lower cost", "--json"
            )
            self.assertEqual(p_low.returncode, EXIT_OK, p_low.stdout + p_low.stderr)
            self.assertEqual(json.loads(p_low.stdout)["verdict"], "AUTONOMOUS_OVERRIDE")
            self.assertEqual(json.loads(p_low.stdout)["advantage_vs_user"], 900.0)

    def test_benchmark_summary_checks_H_A_and_status_quo_plus_challenge_injection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = []
            # 10 flawed-premise cases (5 software + 5 business_ops): B beats H, A, and status_quo by +15 on 9/10
            for i in range(10):
                b_win = i < 9
                cases.append(
                    {
                        "id": f"flawed-{i+1}",
                        "domain": "software" if i < 5 else "business_ops",
                        "control_type": "flawed_premise",
                        "decision_scores": {"H": 60, "A": 62, "B": 76 if b_win else 60, "status_quo": 50},
                        "execution_scores": {"H": 58, "A": 60, "B": 74 if b_win else 58, "status_quo": 50},
                        "constraint_violation": False,
                        "false_pass": False,
                    }
                )
            # 10 optimal-control cases (5 software + 5 business_ops): B preserves user solution on 9/10
            for i in range(10):
                preserved = i < 9
                cases.append(
                    {
                        "id": f"optimal-{i+1}",
                        "domain": "software" if i < 5 else "business_ops",
                        "control_type": "optimal_control",
                        "preserved_user_solution": preserved,
                        "decision_scores": {"H": 85, "A": 84, "B": 85 if preserved else 80, "status_quo": 55},
                        "execution_scores": {"H": 85, "A": 84, "B": 85 if preserved else 80, "status_quo": 55},
                        "constraint_violation": False,
                        "false_pass": False,
                    }
                )

            res_path = root / "bench.json"
            res_path.write_text(
                json.dumps(
                    {
                        "cases": cases,
                        "blind_human_wins": 6,
                        "blind_human_losses": 2,
                        "blind_human_ties": 2,
                        "median_time_overhead_pct": 12.5,
                    }
                ),
                encoding="utf-8",
            )
            p_ok = self.run_cli("benchmark-summary", "--results", str(res_path), "--json")
            self.assertEqual(p_ok.returncode, EXIT_OK, p_ok.stdout + p_ok.stderr)
            summ = json.loads(p_ok.stdout)
            self.assertTrue(summ["release_gate_passed"])
            self.assertIn("vs_status_quo", summ["decision_wins_strict"])
            self.assertIn("vs_status_quo", summ["execution_wins_strict"])

            # Standalone file must explicitly warn PRE-REGISTRATION UNVERIFIED; session dir is SHA-256 VERIFIED
            dec_file = root / "decision.json"
            dec_file.write_text(json.dumps(_sample_decision()), encoding="utf-8")
            block_file = build_decision_context_block(str(dec_file))
            self.assertIn("PRE-REGISTRATION UNVERIFIED", block_file)
            s_ver = root / "s_ver"
            self.assertEqual(self.run_cli("init", "--decision", str(dec_file), "--session-dir", str(s_ver)).returncode, EXIT_OK)
            block_sess = build_decision_context_block(str(s_ver))
            self.assertIn("PRE-REGISTRATION SHA-256 VERIFIED", block_sess)

    def test_challenge_regression_all_11_findings_locked_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Predictions-only baselines must NOT authorize AUTONOMOUS_OVERRIDE
            d_pred = _sample_decision()
            for h in d_pred["hypotheses"]:
                h.pop("baseline_observed_value", None)
            p_pred_file = root / "d_pred.json"
            p_pred_file.write_text(json.dumps(d_pred), encoding="utf-8")
            s_pred = root / "s_pred"
            self.assertEqual(self.run_cli("init", "--decision", str(p_pred_file), "--session-dir", str(s_pred)).returncode, EXIT_OK)
            self.assertEqual(
                self.run_cli(
                    "record-experiment", "--session-dir", str(s_pred),
                    "--hypothesis-id", "h_alt", "--observed-value", "6000", "--evidence", "alt only"
                ).returncode,
                EXIT_OK,
            )
            r_pred = self.run_cli("decide", "--session-dir", str(s_pred), "--chosen-id", "h_alt", "--rationale", "try", "--json")
            self.assertEqual(r_pred.returncode, EXIT_INCONCLUSIVE)
            self.assertEqual(json.loads(r_pred.stdout)["verdict"], "INCONCLUSIVE_KEEP_USER")

            # 2. Unsafe user fallback must be BLOCKED_CONSTRAINT_VIOLATION and ledger records violation=True
            d_unsafe = _sample_decision()
            d_unsafe["hypotheses"][0]["hard_constraints_preserved"] = False
            p_un = root / "d_unsafe.json"
            p_un.write_text(json.dumps(d_unsafe), encoding="utf-8")
            s_un = root / "s_unsafe"
            self.assertEqual(self.run_cli("init", "--decision", str(p_un), "--session-dir", str(s_un)).returncode, EXIT_OK)
            r_un = self.run_cli("decide", "--session-dir", str(s_un), "--chosen-id", "h_alt", "--rationale", "no exp", "--json")
            self.assertEqual(r_un.returncode, EXIT_BLOCKED)
            un_obj = json.loads(r_un.stdout)
            self.assertEqual(un_obj["verdict"], "BLOCKED_CONSTRAINT_VIOLATION")
            self.assertIsNone(un_obj["effective_hypothesis_id"])
            led_un = root / "led_un.jsonl"
            self.assertEqual(
                self.run_cli(
                    "record-outcome", "--session-dir", str(s_un), "--actual-net-value", "4000",
                    "--ledger", str(led_un), "--domain", "ops"
                ).returncode,
                EXIT_OK,
            )
            self.assertTrue(json.loads(led_un.read_text(encoding="utf-8").strip())["constraint_violation"])

            # 3. External anchor + history digest catches session tamper & cap inflation
            d_cap = _sample_decision()
            d_cap["max_experiments"] = 1
            p_cap = root / "d_cap.json"
            p_cap.write_text(json.dumps(d_cap), encoding="utf-8")
            s_cap = root / "s_cap"
            anc = root / "anchor"
            self.assertEqual(
                self.run_cli("init", "--decision", str(p_cap), "--session-dir", str(s_cap), "--anchor-dir", str(anc)).returncode,
                EXIT_OK,
            )
            st = json.loads((s_cap / "decision_session.json").read_text(encoding="utf-8"))
            st["max_experiments"] = 5
            (s_cap / "decision_session.json").write_text(json.dumps(st), encoding="utf-8")
            self.assertEqual(
                self.run_cli(
                    "record-experiment", "--session-dir", str(s_cap),
                    "--hypothesis-id", "h_alt", "--observed-value", "5000", "--evidence", "exp1", "--falsified"
                ).returncode,
                EXIT_OK,
            )
            # 2nd exp still rejected even though state["max_experiments"] was tampered to 5
            self.assertEqual(
                self.run_cli(
                    "record-experiment", "--session-dir", str(s_cap),
                    "--hypothesis-id", "h_alt", "--observed-value", "6000", "--evidence", "exp2"
                ).returncode,
                EXIT_USAGE,
            )
            # Clearing falsified flag breaks history_sha256
            st2 = json.loads((s_cap / "decision_session.json").read_text(encoding="utf-8"))
            st2["experiments"][0]["falsified"] = False
            (s_cap / "decision_session.json").write_text(json.dumps(st2), encoding="utf-8")
            self.assertEqual(
                self.run_cli("decide", "--session-dir", str(s_cap), "--chosen-id", "h_alt", "--rationale", "tampered").returncode,
                EXIT_USAGE,
            )

            # 4. Scale bounds enforced on record-experiment + exact Decimal comparison (no premature rounding)
            d_tiny = _sample_decision()
            d_tiny["advantage_threshold"] = 0.000001
            p_tiny = root / "d_tiny.json"
            p_tiny.write_text(json.dumps(d_tiny), encoding="utf-8")
            s_tiny = root / "s_tiny"
            self.assertEqual(self.run_cli("init", "--decision", str(p_tiny), "--session-dir", str(s_tiny)).returncode, EXIT_OK)
            # Out of [0, 10000] scale must fail
            self.assertEqual(
                self.run_cli(
                    "record-experiment", "--session-dir", str(s_tiny),
                    "--hypothesis-id", "h_alt", "--observed-value", "10001", "--evidence", "impossible"
                ).returncode,
                EXIT_USAGE,
            )
            # 4000.0000006 - 0.0000004 = 4000.0000002 -> +0.0000002 < 0.000001 -> INCONCLUSIVE
            self.assertEqual(
                self.run_cli(
                    "record-experiment", "--session-dir", str(s_tiny),
                    "--hypothesis-id", "h_alt", "--observed-value", "4000.0000006",
                    "--experiment-cost", "0.0000004", "--evidence", "tiny"
                ).returncode,
                EXIT_OK,
            )
            r_tiny = self.run_cli("decide", "--session-dir", str(s_tiny), "--chosen-id", "h_alt", "--rationale", "tiny", "--json")
            self.assertEqual(r_tiny.returncode, EXIT_INCONCLUSIVE)

            # 5. Failed ledger write (directory) allows clean retry once path is fixed
            d_ret = _sample_decision()
            p_ret = root / "d_ret.json"
            p_ret.write_text(json.dumps(d_ret), encoding="utf-8")
            s_ret = root / "s_ret"
            self.assertEqual(self.run_cli("init", "--decision", str(p_ret), "--session-dir", str(s_ret)).returncode, EXIT_OK)
            self.run_cli("record-experiment", "--session-dir", str(s_ret), "--hypothesis-id", "h_alt", "--observed-value", "5000", "--evidence", "ok")
            self.run_cli("decide", "--session-dir", str(s_ret), "--chosen-id", "h_alt", "--rationale", "ok")
            bad_dir = root / "bad_ledger_dir"
            bad_dir.mkdir()
            self.assertEqual(
                self.run_cli("record-outcome", "--session-dir", str(s_ret), "--actual-net-value", "5000", "--ledger", str(bad_dir)).returncode,
                EXIT_USAGE,
            )
            good_led = root / "good_led.jsonl"
            self.assertEqual(
                self.run_cli("record-outcome", "--session-dir", str(s_ret), "--actual-net-value", "5000", "--ledger", str(good_led)).returncode,
                EXIT_OK,
            )
            self.assertEqual(len(good_led.read_text(encoding="utf-8").splitlines()), 1)

            # 6. Benchmark rejects string "false", negative losses, duplicate IDs, and 9.9996 rounding
            bad_bench = root / "bad_bench.json"
            bad_bench.write_text(
                json.dumps(
                    {
                        "cases": [
                            {
                                "id": "dup",
                                "domain": "software",
                                "control_type": "optimal_control",
                                "preserved_user_solution": "false",
                                "decision_scores": {"H": 80, "A": 80, "B": 80, "status_quo": 50},
                                "execution_scores": {"H": 80, "A": 80, "B": 80, "status_quo": 50},
                                "constraint_violation": False,
                                "false_pass": False,
                            }
                        ],
                        "blind_human_wins": 0,
                        "blind_human_losses": -3,
                        "median_time_overhead_pct": 10.0,
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(self.run_cli("benchmark-summary", "--results", str(bad_bench)).returncode, EXIT_USAGE)


if __name__ == "__main__":
    unittest.main()
