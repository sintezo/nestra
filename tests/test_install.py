from __future__ import annotations

import json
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

    @unittest.skipUnless((REPO_ROOT / ".git").exists(), "Planning requires a Git checkout")
    def test_installed_climb_planner_uses_packaged_routing_fixtures(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            installed = self.run_installer(home)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            exe = home / ".local/bin/nestra"
            plan = home / "demo.json"
            for args in [
                ["architect", "analyze", "--blueprint", str(REPO_ROOT / "examples/architect.json"),
                 "--task", "library", "--outline"],
                ["efficiency", "climb", "--help"],
                ["app-perf", "compare", "--help"],
                ["climb-plan", "--repo", str(REPO_ROOT), "--profile", "routing", "--goal",
                 "Improve chat routing", "--authors", "neon,astra", "--out", str(plan)],
                ["validate", "--plan", str(plan), "--json"],
            ]:
                result = subprocess.run([exe, *args], cwd=home, capture_output=True, text=True,
                                        env={**os.environ, "HOME": tmp, "PYTHONPATH": ""})
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertEqual(json.loads(plan.read_text())["climb"]["authors"], ["neon", "astra"])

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
                self.assertTrue((base / "scripts" / "nestra_run.py").is_file())
                self.assertTrue((base / "scripts" / "nestra_climb.py").is_file())
                self.assertTrue((base / "scripts" / "nestra_review.py").is_file())
                self.assertTrue((base / "scripts" / "nestra_search.py").is_file())
                self.assertTrue((base / "scripts" / "nestra_architect.py").is_file())
                self.assertTrue((base / "scripts" / "nestra_strategy.py").is_file())
                self.assertTrue((base / "scripts" / "nestra_climb_eval.py").is_file())
                self.assertTrue((base / "scripts" / "nestra_climb_chat.py").is_file())
                self.assertTrue((base / "benchmarks" / "climb_routing_manifest.json").is_file())
                self.assertTrue((base / "scripts" / "nestra_interventions.py").is_file())
                self.assertTrue((base / "scripts" / "nestra_ui.py").is_file())
                self.assertTrue(os.access(base / "scripts" / "run_neon.py", os.X_OK))
                self.assertTrue(os.access(base / "scripts" / "run_astra.py", os.X_OK))
                self.assertTrue(os.access(base / "scripts" / "intent_fidelity.py", os.X_OK))
                self.assertTrue(os.access(base / "scripts" / "verify_delivery.py", os.X_OK))
                self.assertTrue(os.access(base / "scripts" / "nestra_run.py", os.X_OK))
                self.assertTrue(os.access(base / "scripts" / "nestra_ui.py", os.X_OK))
            self.assertTrue((home / ".local" / "bin" / "nestra").is_file())
            self.assertTrue(os.access(home / ".local" / "bin" / "nestra", os.X_OK))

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
            self.assertFalse((home / ".local" / "bin" / "nestra").exists())
            final_content = codex_agents.read_text(encoding="utf-8")
            self.assertIn("# My Personal Rules", final_content)
            self.assertNotIn("<!-- nestra:start -->", final_content)
            self.assertNotIn("<!-- nestra:end -->", final_content)

    def test_managed_cli_update_consent_is_local_and_survives_reinstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cli = home / ".local/bin/nestra"

            def update(action):
                return json.loads(subprocess.check_output(
                    [str(cli), "update", action], env={**os.environ, "HOME": tmp}))

            self.assertEqual(self.run_installer(home, "--no-agents-md").returncode, 0)
            self.assertFalse(update("status")["enabled"])
            self.assertTrue(update("adopt")["enabled"])
            self.assertEqual(self.run_installer(home, "--no-agents-md").returncode, 0)
            self.assertTrue(update("status")["enabled"])
            self.assertEqual(self.run_installer(home, "--target", "codex", "--uninstall").returncode, 0)
            self.assertEqual(update("disable")["state"], "disabled")
            self.assertFalse((home / "Library/LaunchAgents").exists())

    def test_installer_wrapper_ownership_symlink_refusal_and_partial_uninstall(self) -> None:
        """Locks P1.4 (no symlink overwrite / no unrelated binary clobber) and P2.3 (partial uninstall keeps CLI)."""
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            local_bin = home / ".local" / "bin"
            local_bin.mkdir(parents=True)

            # 1) Pre-existing unrelated binary containing marker as a substring must NOT be overwritten or deleted!
            custom = local_bin / "nestra"
            custom.write_text("#!/bin/sh\necho '# nestra-managed-cli-wrapper' nestra_ui.py\n", encoding="utf-8")
            proc_i = self.run_installer(home)
            self.assertEqual(proc_i.returncode, 0)
            self.assertEqual(custom.read_text(encoding="utf-8"), "#!/bin/sh\necho '# nestra-managed-cli-wrapper' nestra_ui.py\n")
            proc_u = self.run_installer(home, "--uninstall")
            self.assertEqual(proc_u.returncode, 0)
            self.assertTrue(custom.is_file())
            custom.unlink()

            # 2) Pre-existing symlink target must NOT be overwritten!
            victim = home / "victim.sh"
            victim.write_text("UNTOUCHED\n", encoding="utf-8")
            custom.symlink_to(victim)
            self.run_installer(home)
            self.assertEqual(victim.read_text(encoding="utf-8"), "UNTOUCHED\n")
            custom.unlink()

            # 3) Partial uninstall (--target antigravity) keeps working CLI pointing to remaining Codex install!
            self.assertEqual(self.run_installer(home).returncode, 0)
            self.assertEqual(self.run_installer(home, "--target", "antigravity", "--uninstall").returncode, 0)
            self.assertTrue(custom.is_file())
            self.assertIn(".codex/skills/nestra/scripts/nestra_ui.py", custom.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
