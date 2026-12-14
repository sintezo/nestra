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

    def test_computes_metrics_and_threshold_hints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "log.jsonl"
            rows = []
            # 12 CHALLENGE runs: 10 hits (83.3% -> high hit rate hint)
            for i in range(12):
                rows.append(
                    json.dumps(
                        {
                            "ts": "2026-12-14",
                            "domain": "code",
                            "mode": "CHALLENGE",
                            "lead": "astra",
                            "partner_changed_outcome": i < 10,
                            "new_tests_or_rules": 1 if i < 10 else 0,
                            "extra_minutes": 3,
                        }
                    )
                )
            # 10 BLIND runs: 1 hit (10.0% -> low hit rate hint)
            for i in range(10):
                rows.append(
                    json.dumps(
                        {
                            "ts": "2026-12-14",
                            "domain": "arch",
                            "mode": "BLIND",
                            "lead": "neon",
                            "partner_changed_outcome": i == 0,
                            "new_tests_or_rules": 0,
                            "extra_minutes": 5,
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
            self.assertEqual(data["total_runs"], 22)
            self.assertEqual(data["malformed_lines"], 1)
            self.assertEqual(data["overall"]["partner_changed"], 11)
            self.assertEqual(data["overall"]["hit_rate_pct"], 50.0)
            self.assertEqual(data["by_mode"]["CHALLENGE"]["hit_rate_pct"], 83.3)
            self.assertEqual(data["by_mode"]["BLIND"]["hit_rate_pct"], 10.0)
            hints_joined = " ".join(data["hints"])
            self.assertIn("CHALLENGE: high hit rate", hints_joined)
            self.assertIn("BLIND: low hit rate", hints_joined)


if __name__ == "__main__":
    unittest.main()
