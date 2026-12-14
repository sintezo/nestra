from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = REPO_ROOT / "install.sh"


class TestInstaller(unittest.TestCase):
    def run_installer(self, home: Path, *args: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["HOME"] = str(home)
        return subprocess.run(
            ["bash", str(INSTALL_SH), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_dry_run_creates_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            proc = self.run_installer(home, "--dry-run")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertFalse((home / ".codex").exists())
            self.assertFalse((home / ".gemini").exists())
            self.assertFalse((home / ".nestra").exists())

    def test_install_idempotent_backup_and_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            codex_agents = home / ".codex" / "AGENTS.md"
            codex_agents.parent.mkdir(parents=True)
            codex_agents.write_text("# My Personal Rules\n\nKeep code clean.\n", encoding="utf-8")

            # First install
            proc1 = self.run_installer(home)
            self.assertEqual(proc1.returncode, 0, proc1.stdout + proc1.stderr)

            for base in (home / ".codex" / "skills" / "nestra", home / ".gemini" / "config" / "skills" / "nestra"):
                self.assertTrue((base / "SKILL.md").is_file())
                self.assertTrue((base / "scripts" / "nestra_common.py").is_file())
                self.assertTrue((base / "scripts" / "run_neon.py").is_file())
                self.assertTrue((base / "scripts" / "run_astra.py").is_file())
                self.assertTrue((base / "scripts" / "calibrate.py").is_file())
                self.assertTrue((base / "scripts" / "intent_fidelity.py").is_file())
                self.assertTrue((base / "scripts" / "verify_delivery.py").is_file())
                self.assertTrue((base / "scripts" / "decision_eval.py").is_file())
                self.assertTrue(os.access(base / "scripts" / "run_neon.py", os.X_OK))
                self.assertTrue(os.access(base / "scripts" / "run_astra.py", os.X_OK))
                self.assertTrue(os.access(base / "scripts" / "intent_fidelity.py", os.X_OK))
                self.assertTrue(os.access(base / "scripts" / "verify_delivery.py", os.X_OK))
                self.assertTrue(os.access(base / "scripts" / "decision_eval.py", os.X_OK))

            content1 = codex_agents.read_text(encoding="utf-8")
            self.assertIn("# My Personal Rules", content1)
            self.assertEqual(content1.count("<!-- nestra:start -->"), 1)
            self.assertEqual(content1.count("<!-- nestra:end -->"), 1)
            backups = list((home / ".codex").glob("AGENTS.md.nestra-*.bak"))
            self.assertEqual(len(backups), 1)

            # Second install must be idempotent (no duplicate block, no new backup)
            proc2 = self.run_installer(home)
            self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
            self.assertEqual(codex_agents.read_text(encoding="utf-8"), content1)
            self.assertEqual(len(list((home / ".codex").glob("AGENTS.md.nestra-*.bak"))), 1)

            # Uninstall preserves personal content and removes skill directories
            proc3 = self.run_installer(home, "--uninstall")
            self.assertEqual(proc3.returncode, 0, proc3.stdout + proc3.stderr)
            self.assertFalse((home / ".codex" / "skills" / "nestra").exists())
            self.assertFalse((home / ".gemini" / "config" / "skills" / "nestra").exists())
            final_content = codex_agents.read_text(encoding="utf-8")
            self.assertIn("# My Personal Rules", final_content)
            self.assertNotIn("<!-- nestra:start -->", final_content)
            self.assertNotIn("<!-- nestra:end -->", final_content)


if __name__ == "__main__":
    unittest.main()
