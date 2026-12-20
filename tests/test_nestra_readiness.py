"""Offline assessment. Temporary repositories, local host observations and model doubles."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_nestra_architect as fixtures
import nestra_architect as arch
import nestra_readiness as ready
import verify_delivery


class Readiness(unittest.TestCase):
    def setUp(self):
        project = fixtures.Project()
        self.addCleanup(project.doCleanups)
        project.setUp()
        self.project = project
        self.repo = project.repo
        self.draft = project.draft
        self.library, self.cli = [g["tasks"][0] for g in self.draft["blueprint"]["milestones"]]
        self.path = project.root / "draft.json"
        self.path.write_text(json.dumps(self.draft))
        self.now = 1800000000
        self.missing = set()
        for mock in (patch.object(ready.shutil, "which", side_effect=lambda k: None if k in self.missing
                                  else "/private/bin/" + k),
                     patch.object(ready.time, "time", side_effect=lambda: self.now)):
            mock.start()
            self.addCleanup(mock.stop)

    def report(self, node="first"):
        return ready.assess(self.draft, repo=self.repo, node_id=node)

    def record(self, node, **observations):
        binding = self.report(node)["binding"]
        path = self.project.root / ".nestra" / "architect" / "readiness" / (binding + ".json")
        rows = {k: dict(checked_at=self.now, expires_at=self.now+100, state=v)
                for k, v in observations.items()}
        ready.auth._atomic_write_json_0600(path, dict(binding=binding, observations=rows))
        return path

    def test_project_subdirectory_bridges_and_prerequisite_probe(self):
        self.draft["blueprint"]["decisions"][0]["experiment"]["argv"] = ["cargo", "test"]
        self.missing.update(("codex", "agy", "cargo"))
        sub = self.repo / "subdirectory"
        sub.mkdir()
        with patch("run_astra.find_codex_binary", return_value="/alt/codex"), patch(
                "run_neon.find_agy_binary", return_value="/alt/agy"):
            report = self.report()
            self.assertEqual(report, ready.assess(self.draft, repo=sub, node_id="first"))
        for name in ("codex", "agy"):
            self.assertEqual(report["checks"][name]["state"], "ready")
        self.assertEqual(report["checks"]["cargo"]["state"], "missing_tool")
        self.assertFalse(report["can_start"])

    def test_default_reads_only_and_distinguishes_check_from_prediction(self):
        before = arch.digest(self.draft)
        with patch.object(arch, "_invoke") as model, patch.object(arch.nr, "_run_bounded_argv") as run:
            report = self.report()
            self.assertEqual(self.report(), report)
        model.assert_not_called()
        run.assert_not_called()
        self.assertEqual(arch.digest(self.draft), before)
        self.assertEqual([r["id"] for r in report["tasks"]], ["library", "cli"])
        self.assertTrue(all(r["states"] == ["ready"] and not r["predictions"] for r in report["tasks"]))
        self.assertIn("Model assessment pending", ready.summary(report))
        self.assertEqual(report["blockers"], [])
        self.assertTrue(report["can_start"])
        self.assertIsNone(report["stop_before"])
        self.assertFalse((self.project.root / ".nestra" / "architect" / "readiness").exists())

    def test_two_hosts_browser_and_expired_login(self):
        self.cli["work"] = "Open browser and log in."
        with patch.object(verify_delivery, "_resolve_trusted_playwright_module", return_value=("/local", [])) as pw:
            self.record("first", browser="present", session="expired")
            first = self.report()
            self.assertEqual(first["checks"]["browser"]["state"], "ready")
            self.assertEqual(first["checks"]["session"]["state"], "missing_access")
            self.assertTrue(first["can_start"])
            self.assertEqual(first["stop_before"], "cli")
            self.assertIn("expired session", ready.summary(first))
            self.assertEqual(self.report("second")["checks"]["browser"]["state"], "unknown")
            self.record("second", session="expired", browser="present")
            pw.return_value = (None, [])
            second = self.report("second")
        self.assertNotEqual(first["binding"], second["binding"])
        tool, access = second["blockers"]
        self.assertEqual(tool["state"], "missing_tool")
        self.assertIn("Switch", tool["unblock"])
        prep = tool["preparation"]
        self.assertFalse(prep["authorized"])
        self.assertEqual(prep["max_attempts"], 1)
        self.assertTrue(0 < prep["estimate_s"] <= prep["limit_s"])
        self.assertIn("Playwright", prep["acceptance"])
        self.assertNotIn("preparation", access)
        self.assertIn("signs in", access["unblock"])

    def test_single_intervention_five_tasks_and_transitive_impact(self):
        group = self.draft["blueprint"]["milestones"][0]
        self.draft["limits"]["sessions"] = 6
        self.library["work"] = "Zaloguj się do serwisu."
        for n in range(4):
            group["tasks"].append(dict(self.library, id=f"z{n}", depends_on=["library"]))
        self.record("first", session="missing")
        report = self.report()
        self.assertFalse(report["can_start"])
        self.assertEqual(report["stop_before"], "library")
        item, = report["blockers"]
        self.assertEqual(item["tasks"], ["library", "z0", "z1", "z2", "z3"])
        self.assertEqual(item["dependents"], ["cli"])
        self.assertEqual(ready.summary(report).count("Owner signs in"), 1)

    def test_distinct_services_and_human_needs_do_not_become_tool_installs(self):
        self.library["work"] = "Use an account. [needs:session:1] [needs:session:2]"
        self.cli["work"] = "Check permission on a physical device. Manual confirmation."
        self.record("first", account="missing", permission="missing", owner="missing", device="missing",
                    **{"session:1": "present", "session:2": "expired"})
        report = self.report()
        self.assertEqual(report["checks"]["session:1"]["state"], "ready")
        self.assertEqual({i["key"]: i["state"] for i in report["blockers"]},
                         {"session:2": "missing_access", "permission": "missing_access",
                          "account": "missing_access", "owner": "owner_action", "device": "owner_action"})
        self.assertFalse(any("preparation" in b for b in report["blockers"]))

    def test_observation_expiry_wrong_host_unsafe_file_and_base_drift(self):
        self.cli["work"] = "Sign in"
        path = self.record("first", session="present")
        self.assertEqual(self.report()["checks"]["session"]["state"], "ready")
        self.now += 100
        self.assertIn("Stale", self.report()["checks"]["session"]["evidence"])
        self.now -= 101
        self.assertEqual(self.report()["checks"]["session"]["state"], "unknown")
        self.now += 1
        other = self.record("second", session="present")
        other.write_bytes(path.read_bytes())
        self.assertEqual(self.report("second")["checks"]["session"]["state"], "unknown")
        path.chmod(0o644)
        self.assertEqual(self.report()["checks"]["session"]["state"], "unknown")
        self.draft["goal"] = "Changed plan"
        self.assertEqual(self.report()["checks"]["session"]["state"], "unknown")
        self.draft["base_sha"] = "0"*40
        self.assertEqual(self.report()["stop_before"], "library")
        self.assertIn("base", self.report()["checks"])

    def test_no_project_arguments_provider_replies_host_paths_or_secrets_in_cards(self):
        secret = "ghp_" + "A"*24
        self.library.update(id=secret, work="PRIVATE_PROJECT_TEXT", check=["/Users/test/program", secret])
        self.cli["check"] = ["UNLISTED_BINARY", "PRIVATE_ARG"]
        self.missing.add("UNLISTED_BINARY")
        report = self.report("/Users/private/host")
        text = json.dumps(report) + ready.summary(report)
        for marker in (secret, "/Users", "UNLISTED_BINARY", "PRIVATE_", "position", str(self.repo)):
            self.assertNotIn(marker, text)
        self.assertEqual(report["tasks"][0]["states"], ["unknown"])
        self.assertEqual(report["tasks"][1]["states"], ["missing_tool"])

    def test_checks_follow_actual_serial_gates_even_for_reordered_blueprint(self):
        self.draft["blueprint"]["milestones"].reverse()
        self.draft["blueprint"]["requirements"][0]["check"] = ["pytest", "library.py"]
        self.draft["blueprint"]["system_check"] = ["swift", "test"]
        self.missing.update(["swift", "pytest"])
        report = self.report()
        self.assertEqual([(b["key"], b["first_task"]) for b in report["blockers"]],
                         [("pytest", "library"), ("swift", "cli")])
        self.missing.clear()
        self.assertTrue(self.report()["can_start"])

    def test_explicit_pair_cli_and_cache_without_changing_review(self):
        def answer(actor, mode, prompt):
            self.assertIn("EVERY task", prompt)
            for tid in ("library", "cli"):
                self.assertIn(f'"id": "{tid}"', prompt)
            return json.dumps({"library": [], "cli": ["device" if actor == "neon" else "permission"]}), 4

        args = ["readiness", "--repo", str(self.repo), "--file", str(self.path)]
        out = StringIO()
        with patch.object(arch, "_invoke", side_effect=answer) as model, redirect_stdout(out):
            self.assertEqual(arch.main(args + ["--models"]), 0)
            self.assertEqual(sorted(c.args[0] for c in model.call_args_list), ["astra", "neon"])
        paid = json.loads(out.getvalue())
        self.assertEqual(paid["model_usage"], {"calls": 2, "reported": 2, "tokens": 8})
        self.assertEqual(paid["tasks"][0]["predictions"], {"astra": [], "neon": []})
        self.assertEqual(paid["tasks"][1]["predictions"], {"astra": ["permission"], "neon": ["device"]})
        self.assertEqual({r["key"] for r in paid["blockers"]}, {"device", "permission"})
        self.assertEqual(self.report()["tasks"], paid["tasks"])
        plan = self.project.review()
        self.assertEqual(arch.inspect(plan)["planning"]["calls"], 9)
        out = StringIO()
        with patch.object(arch, "_invoke") as model, redirect_stdout(out):
            self.assertEqual(arch.main(["readiness", "--repo", str(self.repo), "--file",
                                        str(self.project.path), "--outline"]), 0)
            model.assert_not_called()
        self.assertIn("Astra and Neon assessed every task", out.getvalue())
        self.draft["goal"] = "New goal"
        self.assertIsNone(self.report()["model_usage"])

    def test_incomplete_duplicate_and_untrusted_predictions_never_count(self):
        for raw in ('{"library":[]}', '{"library":[],"cli":[],"cli":[]}',
                    '{"library":[],"cli":["/private/file"]}', '{"library":[],"cli":"owner"}'):
            with self.subTest(raw=raw), patch.object(arch, "_invoke", return_value=(raw, None)):
                with self.assertRaises(ValueError):
                    ready.predict(self.repo, self.draft)
                self.assertIsNone(self.report()["model_usage"])
        with patch.dict(os.environ, NESTRA_ASTRA_MODEL="other"), patch.object(arch, "_invoke") as call:
            with self.assertRaisesRegex(ValueError, "built-in"):
                ready.predict(self.repo, self.draft)
            call.assert_not_called()

    def test_public_cli_runtime(self):
        self.cli["work"] = "Sign in to the service."
        self.path.write_text(json.dumps(self.draft))
        ui = fixtures.EXAMPLE.parents[1] / "skill" / "scripts" / "nestra_ui.py"
        proc = subprocess.run([sys.executable, str(ui), "architect", "readiness", "--file", str(self.path)],
                              cwd=self.repo, capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["checks"]["session"]["state"], "unknown")
        self.assertEqual([t["id"] for t in report["tasks"]], ["library", "cli"])
        self.assertIsNone(report["model_usage"])
        self.assertEqual(len(self.project.calls), 5)
