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


if __name__ == "__main__":
    unittest.main()
