from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
CALIBRATE = REPO_ROOT / "skill" / "scripts" / "calibrate.py"


class TestCalibrate(unittest.TestCase):
    def test_missing_log_file_is_handled_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "missing.jsonl"
            proc = subprocess.run(
                [sys.executable, str(CALIBRATE), "--log-file", str(log_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertIn("No calibration entries found yet.", proc.stdout)

    def test_v2_verified_fixes_regressions_shadow_audits_and_wilson_ci(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "log.jsonl"
            rows = []
            # 20 CHALLENGE runs: 17 verified_fix (85%, Wilson CI lower > 50% -> strong hint)
            for i in range(20):
                rows.append(
                    json.dumps(
                        {
                            "ts": "2026-12-14",
                            "domain": "code",
                            "mode": "CHALLENGE",
                            "lead": "astra",
                            "outcome_type": "verified_fix" if i < 17 else "no_change",
                            "verified_by_test": i < 17,
                            "shadow_audit": False,
                            "new_tests_or_rules": 1 if i < 17 else 0,
                            "extra_minutes": 3,
                        }
                    )
                )
            # 20 BLIND runs: 0 verified_fix, 2 unverified_change, 2 regressions -> low verified CI upper < 20% + regression hint
            for i in range(20):
                otype = "regression" if i < 2 else ("unverified_change" if i < 4 else "no_change")
                rows.append(
                    json.dumps(
                        {
                            "ts": "2026-12-14",
                            "domain": "arch",
                            "mode": "BLIND",
                            "lead": "neon",
                            "outcome_type": otype,
                            "shadow_audit": False,
                            "new_tests_or_rules": 0,
                            "extra_minutes": 5,
                        }
                    )
                )
            # 12 SOLO shadow audits: 5 verified_fix -> router false-negative alert (CI lower > 15%)
            for i in range(12):
                rows.append(
                    json.dumps(
                        {
                            "ts": "2026-12-14",
                            "domain": "code",
                            "mode": "SOLO",
                            "lead": "astra",
                            "outcome_type": "verified_fix" if i < 5 else "no_change",
                            "shadow_audit": True,
                            "extra_minutes": 2,
                        }
                    )
                )
            rows.append("not-valid-json")
            log_path.write_text("\n".join(rows) + "\n", encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, str(CALIBRATE), "--log-file", str(log_path), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["regular_runs"], 40)
            self.assertEqual(data["shadow_audit_runs"], 12)
            self.assertEqual(data["malformed_lines"], 1)
            self.assertEqual(data["by_mode"]["CHALLENGE"]["verified_fixes"], 17)
            self.assertEqual(data["by_mode"]["BLIND"]["regressions"], 2)
            self.assertEqual(data["shadow_audit"]["verified_fixes"], 5)

            hints_joined = " ".join(data["hints"])
            self.assertIn("CHALLENGE: strong verified-fix rate", hints_joined)
            self.assertIn("BLIND: low verified-fix rate", hints_joined)
            self.assertIn("introduced regressions", hints_joined)
            self.assertIn("Router false-negative alert", hints_joined)

    def test_legacy_v1_partner_changed_outcome_maps_to_unverified_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "legacy.jsonl"
            log_path.write_text(
                json.dumps({"ts": "2026-12-14", "mode": "CHALLENGE", "partner_changed_outcome": True}) + "\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, str(CALIBRATE), "--log-file", str(log_path), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["overall"]["verified_fixes"], 0)
            self.assertEqual(data["overall"]["unverified_changes"], 1)


class TestProfileCalibration(unittest.TestCase):
    def run_cli(self, rows, *args):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log.jsonl"
            log.write_bytes(b"\n".join(
                row if isinstance(row, bytes) else json.dumps(row).encode() for row in rows
            ))
            return subprocess.run(
                [sys.executable, str(CALIBRATE), "--log-file", str(log), *args],
                capture_output=True, text=True, check=True,
            ).stdout

    def summary(self, rows, *args):
        return json.loads(self.run_cli(rows, "--json", *args))

    def hybrid(self):
        return {
            "profiles": ["engineering", "product"],
            "mode": "challenge", "lead": "Astra", "domain": "Code",
            "routing_source": "auto+diff_escalation",
            "outcome_type": "verified_fix", "extra_minutes": 12,
            "profile_results": {
                "engineering": {"status": "PASS", "outcome_type": "verified_fix", "extra_minutes": 3},
                "product": {"status": "UNVERIFIED", "outcome_type": "unverified_change", "extra_minutes": 9},
            },
        }

    def test_legacy_rows_preserve_global_and_unclassified_stats(self):
        data = self.summary([
            {"mode": "SOLO", "changed_outcome": True, "verified_by_test": True},
            {"mode": "SOLO", "partner_changed_outcome": True, "change_verified_by_test": True},
            {"mode": "SOLO", "introduced_regression": True},
            {"mode": "SOLO", "outcome_type": "unverified_change"},
            {"mode": "SOLO", "shadow_audit": True, "outcome_type": "verified_fix"},
        ])
        self.assertTrue({
            "total_runs", "regular_runs", "shadow_audit_runs", "malformed_lines", "overall",
            "shadow_audit", "by_mode", "by_domain", "by_lead", "hints", "by_profile",
            "by_profile_mode", "by_routing_source", "shadow_by_profile",
        }.issubset(data))
        legacy = data["by_profile"]["unclassified"]
        self.assertEqual(legacy["runs"], 4)
        self.assertEqual(legacy["verified_fixes"], 2)
        self.assertEqual(legacy["verified_fix_rate_pct"], 50.0)
        self.assertEqual(legacy["verified_ci95_pct"], [15.0, 85.0])
        self.assertEqual(legacy["regressions"], 1)
        self.assertEqual(legacy["unverified_changes"], 1)
        self.assertEqual(sum(legacy["status_counts"].values()), 0)
        self.assertEqual(data["by_profile_mode"]["unclassified:SOLO"], legacy)
        self.assertEqual(data["by_routing_source"]["legacy"], data["overall"])
        self.assertEqual(data["shadow_by_profile"]["unclassified"]["missed_defects"], 1)

    def test_hybrid_single_global_count_and_isolated_gates(self):
        data = self.summary([self.hybrid()])
        self.assertEqual(data["total_runs"], 1)
        self.assertEqual(data["regular_runs"], 1)
        self.assertEqual(data["overall"]["runs"], 1)
        self.assertEqual(data["overall"]["median_extra_minutes"], 12)
        self.assertEqual(data["by_routing_source"]["auto+diff_escalation"], data["overall"])
        eng = data["by_profile"]["engineering"]
        product = data["by_profile"]["product"]
        self.assertEqual(eng["verified_fixes"], 1)
        self.assertEqual(eng["unverified_changes"], 0)
        self.assertEqual(eng["median_extra_minutes"], 3)
        self.assertEqual(eng["status_counts"]["PASS"], 1)
        self.assertEqual(product["verified_fixes"], 0)
        self.assertEqual(product["unverified_changes"], 1)
        self.assertEqual(product["median_extra_minutes"], 9)
        self.assertEqual(product["unverified_gate_count"], 1)
        self.assertEqual(data["by_profile_mode"], {"engineering:CHALLENGE": eng, "product:CHALLENGE": product})

    def test_string_status_and_absent_hybrid_gate_do_not_inherit_run_fix(self):
        row = self.hybrid()
        row["profile_results"] = {"engineering": "PASS"}
        data = self.summary([row])
        for stats in data["by_profile"].values():
            self.assertEqual(stats["verified_fixes"], 0)
            self.assertIsNone(stats["median_extra_minutes"])
        self.assertEqual(data["by_profile"]["product"]["not_run_gate_count"], 1)

    def test_gate_only_outcomes_and_single_profile_fallback(self):
        row = self.hybrid()
        del row["outcome_type"]
        row["profile_results"]["product"]["outcome_type"] = "regression"
        data = self.summary([row, {
            "profiles": ["product"], "profile_results": {"product": "PASS"},
            "outcome_type": "verified_fix", "extra_minutes": 1, "routing_source": "explicit",
        }])
        self.assertEqual(data["overall"]["regressions"], 1)
        self.assertEqual(data["overall"]["verified_fixes"], 1)
        self.assertEqual(data["by_profile"]["product"]["median_extra_minutes"], 5)
        self.assertEqual(data["by_routing_source"]["explicit"]["verified_fix_rate_pct"], 100.0)

    def test_gate_statuses_are_independent_of_change_outcomes(self):
        data = self.summary([
            {"profiles": ["product"], "mode": "SOLO", "profile_results": {"product": status}}
            for status in ("NOT_RUN", "UNVERIFIED", "UNVERIFIED", "PASS", "FIX_REQUIRED")
        ])
        stats = data["by_profile_mode"]["product:SOLO"]
        self.assertEqual(stats["status_counts"], {"PASS": 1, "FIX_REQUIRED": 1, "UNVERIFIED": 2, "NOT_RUN": 1})
        self.assertEqual(stats["changed_total"], 0)
        self.assertEqual(stats["unverified_gate_count"], 2)
        self.assertEqual(stats["not_run_gate_count"], 1)
        self.assertTrue(any("product" in h and "UNVERIFIED" in h for h in data["hints"]))

    def test_shadow_rates_are_not_pooled_or_confused_with_fixes(self):
        rows = [
            {"profiles": [name], "mode": "SOLO", "shadow_audit": True, "profile_results": {name: status}}
            for name, status in (("engineering", "PASS"), ("product", "FIX_REQUIRED"))
        ] * 10
        data = self.summary(rows)
        self.assertEqual(data["regular_runs"], 0)
        self.assertEqual(data["by_profile"], {})
        self.assertEqual(data["by_routing_source"], {})
        self.assertEqual(data["shadow_audit"]["missed_defect_rate_pct"], 50.0)
        eng, product = (data["shadow_by_profile"][p] for p in ("engineering", "product"))
        self.assertEqual(eng["missed_defect_rate_pct"], 0.0)
        self.assertEqual(product["missed_defect_rate_pct"], 100.0)
        self.assertEqual(product["missed_defect_ci95_pct"], [72.2, 100.0])
        self.assertEqual(product["verified_fixes"], 0)
        alerts = [h for h in data["hints"] if "false-negative alert" in h]
        self.assertEqual(len(alerts), 1)
        self.assertIn("product", alerts[0])

    def test_shadow_detection_flags_and_hybrid_isolation(self):
        row = self.hybrid()
        row.update(shadow_audit=True, missed_defect=True)
        row["profile_results"]["product"]["missed_defect"] = True
        data = self.summary([row, {
            "shadow_audit": True, "profiles": ["product"], "missed_defect": True,
            "profile_results": {"product": "PASS"},
        }])
        self.assertEqual(data["shadow_audit_runs"], 2)
        self.assertEqual(data["shadow_audit"]["missed_defects"], 2)
        self.assertEqual(data["shadow_by_profile"]["product"]["missed_defects"], 2)
        self.assertEqual(data["shadow_by_profile"]["engineering"]["missed_defects"], 0)
        self.assertEqual(data["shadow_by_profile"]["engineering"]["verified_fixes"], 1)

    def test_not_run_shadow_audits_do_not_produce_well_calibrated_hint(self):
        rows = [
            {"mode": "SOLO", "shadow_audit": True, "profiles": ["engineering"], "profile_results": {"engineering": "NOT_RUN"}}
            for _ in range(100)
        ]
        data = self.summary(rows)
        eng_sh = data["shadow_by_profile"]["engineering"]
        self.assertEqual(eng_sh["runs"], 100)
        self.assertEqual(eng_sh["evaluated_runs"], 0)
        self.assertEqual(eng_sh["not_run_gate_count"], 100)
        self.assertEqual(eng_sh["missed_defect_ci95_pct"], [0.0, 0.0])
        joined_hints = "\n".join(data["hints"])
        self.assertNotIn("well-calibrated", joined_hints)
        self.assertIn("NOT_RUN/UNVERIFIED", joined_hints)

        # Mixed 1 FIX_REQUIRED + 1 NOT_RUN: text report MUST show 1/1 (100.0%) and (1 unevaluated), never 1/2 (100.0%)!
        mixed = [
            {"mode": "SOLO", "shadow_audit": True, "profiles": ["engineering"], "profile_results": {"engineering": "FIX_REQUIRED"}},
            {"mode": "SOLO", "shadow_audit": True, "profiles": ["engineering"], "profile_results": {"engineering": "NOT_RUN"}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log.jsonl"
            log.write_text("\n".join(json.dumps(r) for r in mixed) + "\n", encoding="utf-8")
            txt = subprocess.run(
                [sys.executable, str(CALIBRATE), "--log-file", str(log)],
                capture_output=True, text=True, check=True,
            ).stdout
        self.assertIn("SOLO Shadow Audits: 2 (1 unevaluated) | Missed defects (router FN): 1/1 (100.0%", txt)
        self.assertNotIn("1/2 (100.0%", txt)

    def test_filter_projects_all_breakdowns_and_shadow_rows(self):
        rows = [self.hybrid(), {"mode": "BLIND"}, {"profiles": ["engineering"]},
                dict(self.hybrid(), shadow_audit=True, profile_results={"engineering": "FIX_REQUIRED", "product": "PASS"})]
        data = self.summary(rows, "--profile", "product")
        self.assertEqual(data["total_runs"], 2)
        self.assertEqual(data["regular_runs"], 1)
        self.assertEqual(data["overall"]["verified_fixes"], 0)
        self.assertEqual(data["overall"]["median_extra_minutes"], 9)
        self.assertEqual(data["shadow_audit"]["missed_defects"], 0)
        for key in ("by_profile", "shadow_by_profile"):
            self.assertEqual(list(data[key]), ["product"])
        for key in ("by_mode", "by_domain", "by_lead", "by_routing_source"):
            self.assertEqual(list(data[key].values()), [data["overall"]])
        report = self.run_cli(rows, "--profile", "engineering")
        for heading in ("By Profile:", "By Profile × Mode:", "Shadow Audits by Profile:", "By Routing Source:"):
            self.assertIn(heading, report)
        self.assertIn("engineering:CHALLENGE", report)
        self.assertNotIn("product", report)

    def test_malformed_lines_do_not_hide_later_rows(self):
        data = self.summary([b"", b"{", b"42", b"[]", b"\xff", {"profiles": None},
                             {"profiles": ["product", "product"], "profile_results": []},
                             self.hybrid()])
        self.assertEqual(data["malformed_lines"], 4)
        self.assertEqual(data["total_runs"], 3)
        self.assertEqual(data["by_profile"]["product"]["runs"], 2)
        self.assertEqual(data["by_profile"]["engineering"]["verified_fixes"], 1)


if __name__ == "__main__":
    unittest.main()
