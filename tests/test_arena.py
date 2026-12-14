from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
ARENA = REPO_ROOT / "benchmarks" / "arena.py"
LEADERBOARD = REPO_ROOT / "benchmarks" / "leaderboard.py"
CODE_TRAP_DIR = REPO_ROOT / "benchmarks" / "tasks" / "03-code-trap"

sys.path.insert(0, str(REPO_ROOT / "benchmarks"))
import render as arena_render  # noqa: E402
import visual_harness as arena_harness  # noqa: E402


SAMPLE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">'
    '<rect width="256" height="256" rx="32" fill="#0f172a"/>'
    '<polygon points="128,36 216,204 40,204" fill="#f97316"/>'
    '</svg>'
)


def make_exec(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class TestArena(unittest.TestCase):
    def test_list_tasks_shows_golden_suite(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ARENA), "--list-tasks"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("01-svg-logo", proc.stdout)
        self.assertIn("02-html-microapp", proc.stdout)
        self.assertIn("03-code-trap", proc.stdout)
        self.assertIn("04-creative-brand", proc.stdout)
        self.assertIn("05-rhpi-brand", proc.stdout)

    def test_raw_svg_arena_all_four_lanes_and_rerender(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_agy = make_exec(
                tmp_path / "fake_agy.py",
                f"""
import json, sys
msg = json.loads(sys.stdin.read().strip())
prompt = msg["message"]["content"]
resp = "Claim -> Fix contrast -> Improved" if "CHALLENGE review" in prompt else {SAMPLE_SVG!r}
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": resp}}}}))
""",
            )
            fake_codex = make_exec(
                tmp_path / "fake_codex.py",
                f"""
import json, pathlib, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
out_path = argv[argv.index("-o") + 1]
resp = "Claim -> Better symmetry -> Fixed" if "CHALLENGE review" in prompt else {SAMPLE_SVG!r}
pathlib.Path(out_path).write_text(resp, encoding="utf-8")
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 10, "output_tokens": 20}}}}))
""",
            )

            out_dir = tmp_path / "arena_run"
            env = os.environ.copy()
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(ARENA),
                    "--prompt",
                    "Design a minimalist mountain SVG icon.",
                    "--artifact",
                    "svg",
                    "--lanes",
                    "neon,astra,challenge,blind,diverge",
                    "--no-visual-challenge",
                    "--out-dir",
                    str(out_dir),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue((out_dir / "run.json").is_file())
            self.assertTrue((out_dir / "arena.html").is_file())

            manifest = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(len(manifest["candidates"]), 5)
            blind_ids = sorted(c["blind_id"] for c in manifest["candidates"])
            self.assertEqual(blind_ids, ["A", "B", "C", "D", "E"])
            for c in manifest["candidates"]:
                self.assertEqual(c["status"], "ok")
                self.assertTrue(c["artifact_meta"]["valid_svg_xml"])
                self.assertTrue(c["artifact_meta"]["has_viewbox"])

            html_text = (out_dir / "arena.html").read_text(encoding="utf-8")
            self.assertIn("data:image/svg+xml;base64,", html_text)
            self.assertIn("Cast Blind Vote", html_text)

            # Verify --render-only works
            proc2 = subprocess.run(
                [sys.executable, str(ARENA), "--render-only", str(out_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)

    def test_quota_failure_degrades_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_agy = make_exec(
                tmp_path / "fake_agy.py",
                f"""
import json, sys
_ = sys.stdin.read()
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": {SAMPLE_SVG!r}}}}}))
""",
            )
            fake_codex = make_exec(
                tmp_path / "fake_codex.py",
                """
import json, sys
_ = sys.stdin.read()
print(json.dumps({"type": "turn.failed", "error": {"message": "Your ChatGPT usage limit was reached."}}))
sys.exit(1)
""",
            )

            out_dir = tmp_path / "quota_run"
            env = os.environ.copy()
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(ARENA),
                    "--prompt",
                    "Test SVG",
                    "--artifact",
                    "svg",
                    "--lanes",
                    "neon,astra",
                    "--no-visual-challenge",
                    "--out-dir",
                    str(out_dir),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            manifest = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))
            by_lane = {c["lane"]: c for c in manifest["candidates"]}
            self.assertEqual(by_lane["neon"]["status"], "ok")
            self.assertEqual(by_lane["astra"]["status"], "unavailable_quota")

    def test_render_escapes_script_tags_safely(self) -> None:
        manifest = {
            "run_id": "test-xss",
            "title": "HTML <script>Test</script>",
            "prompt": "Build page",
            "artifact_type": "html",
            "candidates": [
                {
                    "blind_id": "A",
                    "lane": "neon",
                    "status": "ok",
                    "duration_seconds": 1.2,
                    "artifact": "<!DOCTYPE html><html><body><script>console.log('</script>')</script></body></html>",
                    "artifact_meta": {"bytes": 80},
                    "trace": [],
                }
            ],
        }
        out = arena_render.render_arena_html(manifest)
        # Ensure raw HTML/script tag from candidate is base64-encoded and cannot break outer script
        self.assertNotIn("console.log('</script>')", out)
        self.assertIn("artifact_b64", out)

    def test_code_trap_starter_fails_hidden_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            starter = CODE_TRAP_DIR / "starter" / "ledger.py"
            tests_file = CODE_TRAP_DIR / "hidden_tests.py"
            (ws / "ledger.py").write_text(starter.read_text(encoding="utf-8"), encoding="utf-8")
            (ws / "hidden_tests.py").write_text(tests_file.read_text(encoding="utf-8"), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "-v", "hidden_tests.py"],
                cwd=str(ws),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0, "Starter code must fail hidden trap tests!")

    def test_leaderboard_computes_elo_and_win_rates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            votes_path = Path(tmp) / "votes.jsonl"
            records = [
                {
                    "ts": "2026-12-14",
                    "run_id": "r1",
                    "artifact_type": "svg",
                    "lanes": ["neon", "astra", "challenge", "blind"],
                    "winner_lane": "challenge",
                    "scores": {
                        "neon": {"craft": 4, "correctness": 4, "originality": 4},
                        "astra": {"craft": 3, "correctness": 4, "originality": 3},
                        "challenge": {"craft": 5, "correctness": 5, "originality": 5},
                        "blind": {"craft": 4, "correctness": 5, "originality": 4},
                    },
                    "durations_seconds": {"neon": 18, "astra": 15, "challenge": 44, "blind": 38},
                },
                {
                    "ts": "2026-12-14",
                    "run_id": "r2",
                    "artifact_type": "html",
                    "lanes": ["neon", "astra", "challenge", "blind"],
                    "winner_lane": "blind",
                    "scores": {
                        "neon": {"craft": 4, "correctness": 4, "originality": 3},
                        "astra": {"craft": 4, "correctness": 4, "originality": 4},
                        "challenge": {"craft": 4, "correctness": 5, "originality": 4},
                        "blind": {"craft": 5, "correctness": 5, "originality": 5},
                    },
                    "durations_seconds": {"neon": 25, "astra": 20, "challenge": 55, "blind": 48},
                },
            ]
            votes_path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, str(LEADERBOARD), "--votes-file", str(votes_path), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["total_votes"], 2)
            by_lane = {row["lane"]: row for row in data["leaderboard"]}
            self.assertGreater(by_lane["challenge"]["elo"], by_lane["neon"]["elo"])
            self.assertGreater(by_lane["blind"]["elo"], by_lane["astra"]["elo"])
            self.assertEqual(by_lane["challenge"]["wins"], 1)
            self.assertEqual(data["wins_by_artifact"]["svg"]["challenge"], 1)


    def test_visual_harness_rejects_broken_svg_and_passes_clean_svg(self) -> None:
        bad = arena_harness.measure_svg("<svg><unclosed>", run_held_out=False)
        self.assertFalse(bad["passed_hard_gates"])
        self.assertLess(bad["score"], 80)

        good = arena_harness.measure_svg(SAMPLE_SVG, run_held_out=True)
        self.assertTrue(good["metrics"]["static"]["valid_xml"])
        self.assertTrue(good["metrics"]["static"]["has_viewbox"])
        report = arena_harness.format_harness_report(good)
        self.assertIn("Deterministic Visual Harness Score:", report)

    def test_craft_rhpi_lane_iterates_and_stops_on_target_score(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            counter_file = tmp_path / "critic_calls.txt"
            fake_agy = make_exec(
                tmp_path / "fake_agy.py",
                f"""
import json, pathlib, sys
msg = json.loads(sys.stdin.read().strip())
prompt = msg["message"]["content"]
cpath = pathlib.Path({str(counter_file)!r})
if "STEP 01 — RHPI RESEARCH" in prompt:
    resp = "1. Use figure-ground negative space. 2. Avoid clip-art."
elif "RHPI INDEPENDENT HARSH CRITIC" in prompt:
    n = int(cpath.read_text()) + 1 if cpath.exists() else 1
    cpath.write_text(str(n))
    score = 72 if n == 1 else 91
    resp = f"TOTAL_SCORE: {{score}}/100\\nClaim -> Tighten optical balance -> Fixed"
else:
    resp = {SAMPLE_SVG!r}
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": resp}}}}))
""",
            )
            clean_svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">'
                '<polygon points="128,28 220,212 36,212" fill="#c2410c"/>'
                '</svg>'
            )
            fake_codex = make_exec(
                tmp_path / "fake_codex.py",
                f"""
import json, pathlib, sys
argv = sys.argv[1:]
_ = sys.stdin.read()
out_path = argv[argv.index("-o") + 1]
pathlib.Path(out_path).write_text({clean_svg!r}, encoding="utf-8")
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 10, "output_tokens": 20}}}}))
""",
            )
            out_dir = tmp_path / "craft_run"
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(ARENA),
                    "--prompt",
                    "Design a minimalist emblem.",
                    "--artifact",
                    "svg",
                    "--lanes",
                    "craft",
                    "--no-visual-challenge",
                    "--out-dir",
                    str(out_dir),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            manifest = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))
            cand = manifest["candidates"][0]
            self.assertEqual(cand["lane"], "craft")
            self.assertEqual(cand["status"], "ok")
            # Critic scored 72 on attempt 1 -> iterated -> scored 91 on attempt 2 -> stopped early!
            self.assertEqual(counter_file.read_text().strip(), "2")
            self.assertIn("Target met on Attempt 2 (91/100 >= 88/100)", cand["critique"])
            self.assertIn("HELD-OUT FINAL CHECK", cand["critique"])


if __name__ == "__main__":
    unittest.main()
