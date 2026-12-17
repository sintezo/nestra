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
import arena as arena_mod  # noqa: E402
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
            env.pop("NESTRA_DEPTH", None)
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
            env.pop("NESTRA_DEPTH", None)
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
        self.assertIn("Deterministic Visual Harness Score (logo):", report)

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

    def test_negotiate_lane_mutual_approve_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            neon_log = tmp_path / "neon_calls.jsonl"
            astra_log = tmp_path / "astra_calls.jsonl"

            fake_agy = make_exec(
                tmp_path / "fake_agy.py",
                f"""
import json, pathlib, sys
msg = json.loads(sys.stdin.read().strip())
prompt = msg["message"]["content"]
log_path = pathlib.Path({str(neon_log)!r})
if "ROUND 2 — MUTUAL SIGN-OFF GATE" in prompt:
    stage = "r2_sign_off"
    resp = "SIGN_OFF: APPROVE\\nBoth non-negotiables and Astra's empirical verification gates are honored."
elif "ROUND 1 — SYMMETRIC PEER-TO-PEER CROSS-OFFER" in prompt:
    stage = "r1_cross_offer"
    resp = (
        "ADOPT:\\n- Astra's deterministic verification gate (prevents silent drift).\\n"
        "- Astra's strict anti-scope list (prevents bloat).\\n\\n"
        "DEFEND:\\n- Persistent Intent Contract before execution (prevents goal drift).\\n\\n"
        "VETO:\\n- Dropping strategic roadmap milestones without explicit criteria.\\n\\n"
        "COUNTER-OFFER:\\nUnified Intent-Locked Roadmap combining deterministic gates and milestones."
    )
else:
    stage = "r0_open"
    resp = "# Neon Opening Proposal\\nFocus on Intent Contract + modular milestones."
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"stage": stage, "has_negotiate_preamble": "Mode: NEGOTIATE" in prompt}}) + "\\n")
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
log_path = pathlib.Path({str(astra_log)!r})
if "ROUND 2 — MUTUAL SIGN-OFF GATE" in prompt:
    stage = "r2_sign_off"
    resp = "SIGN_OFF: APPROVE\\nNeon's Intent Contract and our verification gates are both preserved."
elif "ROUND 2 — UNIFIED NEGOTIATED DELIVERABLE" in prompt:
    stage = "r2_unified_draft"
    resp = "# Unified Joint Roadmap\\n- Intent Contract (from Neon)\\n- Deterministic Verification Gates & Anti-Scope (from Astra)"
elif "ROUND 1 — SYMMETRIC PEER-TO-PEER CROSS-OFFER" in prompt:
    stage = "r1_cross_offer"
    resp = (
        "ADOPT:\\n- Neon's Intent Contract (eliminates prompt ambiguity).\\n"
        "- Neon's modular milestone framing (clearer rollout).\\n\\n"
        "DEFEND:\\n- Deterministic verification gates on every milestone (prevents broken releases).\\n\\n"
        "VETO:\\n- Unbounded autonomy without rollback guardrails.\\n\\n"
        "COUNTER-OFFER:\\nJoint roadmap merging Intent Contract with verification gates."
    )
else:
    stage = "r0_open"
    resp = "# Astra Opening Proposal\\nFocus on deterministic verification gates and anti-scope."
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"stage": stage, "has_negotiate_preamble": "Mode: NEGOTIATE" in prompt}}) + "\\n")
pathlib.Path(out_path).write_text(resp, encoding="utf-8")
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 10, "output_tokens": 20}}}}))
""",
            )

            out_dir = tmp_path / "negotiate_approve"
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(ARENA),
                    "--prompt",
                    "Design the v0.3–v0.6 autonomous project roadmap.",
                    "--artifact",
                    "markdown",
                    "--lanes",
                    "negotiate",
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
            self.assertEqual(cand["lane"], "negotiate")
            self.assertEqual(cand["status"], "ok")
            self.assertEqual(cand["artifact_meta"]["negotiate_sign_off"], "APPROVED")
            self.assertEqual(cand["artifact_meta"]["sign_off_verdicts"], {"astra": "APPROVE", "neon": "APPROVE"})
            self.assertEqual(cand["artifact_meta"]["unresolved_tradeoffs"], [])

            neon_calls = [json.loads(line) for line in neon_log.read_text(encoding="utf-8").splitlines()]
            astra_calls = [json.loads(line) for line in astra_log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([c["stage"] for c in neon_calls], ["r0_open", "r1_cross_offer", "r2_sign_off"])
            self.assertEqual([c["stage"] for c in astra_calls], ["r0_open", "r1_cross_offer", "r2_unified_draft", "r2_sign_off"])
            self.assertTrue(all(c["has_negotiate_preamble"] for c in neon_calls + astra_calls))

            self.assertIn("NEGOTIATE VERDICT: APPROVED", cand["critique"])
            self.assertIn("WHAT ASTRA ADOPTED FROM NEON", cand["critique"])
            self.assertIn("Neon's Intent Contract", cand["critique"])
            self.assertIn("WHAT NEON ADOPTED FROM ASTRA", cand["critique"])
            self.assertIn("Astra's deterministic verification gate", cand["critique"])
            self.assertNotIn("Unresolved Trade-offs", cand["artifact"])

            html_text = (out_dir / "arena.html").read_text(encoding="utf-8")
            self.assertIn("Nestra NEGOTIATE (Symmetric P2P Mutual Sign-Off)", html_text)
            self.assertIn("Symmetric Negotiation Trace", html_text)

    def test_negotiate_lane_escalated_veto_hard_stop_rule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            neon_count = tmp_path / "neon_count.txt"
            astra_count = tmp_path / "astra_count.txt"

            fake_agy = make_exec(
                tmp_path / "fake_agy.py",
                f"""
import json, pathlib, sys
msg = json.loads(sys.stdin.read().strip())
prompt = msg["message"]["content"]
cpath = pathlib.Path({str(neon_count)!r})
n = int(cpath.read_text()) + 1 if cpath.exists() else 1
cpath.write_text(str(n))
if "ROUND 2 — MUTUAL SIGN-OFF GATE" in prompt:
    resp = (
        "SIGN_OFF: VETO\\n"
        "Unresolved Trade-off 1: Draft dropped mandatory sandbox isolation for autonomous git push. "
        "Without a pre-push sandbox gate, a hallucinated migration can corrupt main."
    )
elif "ROUND 1 — SYMMETRIC PEER-TO-PEER CROSS-OFFER" in prompt:
    resp = (
        "ADOPT:\\n- Astra's latency budget.\\n- Astra's test matrix.\\n"
        "DEFEND:\\n- Mandatory pre-push sandbox gate.\\n"
        "VETO:\\n- Direct push to main.\\n"
        "COUNTER-OFFER:\\nPR-only autonomous delivery."
    )
else:
    resp = "Neon R0: PR-only autonomous delivery."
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
cpath = pathlib.Path({str(astra_count)!r})
n = int(cpath.read_text()) + 1 if cpath.exists() else 1
cpath.write_text(str(n))
if "ROUND 2 — MUTUAL SIGN-OFF GATE" in prompt:
    resp = "SIGN_OFF: APPROVE\\nDraft keeps fast direct-merge path and test matrix."
elif "ROUND 2 — UNIFIED NEGOTIATED DELIVERABLE" in prompt:
    resp = "# ~80% Agreed Autonomous Delivery Plan\\nShared test matrix and latency budget."
elif "ROUND 1 — SYMMETRIC PEER-TO-PEER CROSS-OFFER" in prompt:
    resp = (
        "ADOPT:\\n- Neon's intent lock.\\n- Neon's audit log.\\n"
        "DEFEND:\\n- Fast direct-merge path when CI is green.\\n"
        "VETO:\\n- Extra manual approval lag.\\n"
        "COUNTER-OFFER:\\nAuto-merge on green CI."
    )
else:
    resp = "Astra R0: Auto-merge on green CI."
pathlib.Path(out_path).write_text(resp, encoding="utf-8")
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 10, "output_tokens": 20}}}}))
""",
            )

            out_dir = tmp_path / "negotiate_veto"
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(ARENA),
                    "--prompt",
                    "Decide autonomous git delivery policy.",
                    "--artifact",
                    "markdown",
                    "--lanes",
                    "negotiate",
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
            self.assertEqual(cand["status"], "ok")
            # Hard Stop-Rule: exact call counts (zero Round 3 debate!)
            self.assertEqual(neon_count.read_text().strip(), "3")
            self.assertEqual(astra_count.read_text().strip(), "4")
            self.assertEqual(cand["artifact_meta"]["negotiate_sign_off"], "ESCALATED")
            self.assertEqual(cand["artifact_meta"]["sign_off_verdicts"], {"astra": "APPROVE", "neon": "VETO"})
            unresolved = cand["artifact_meta"]["unresolved_tradeoffs"]
            self.assertEqual(len(unresolved), 2)
            self.assertEqual({item["peer"] for item in unresolved}, {"astra", "neon"})
            self.assertIn("NEGOTIATE VERDICT: ESCALATED", cand["critique"])
            self.assertIn("UNRESOLVED TRADE-OFFS FOR HUMAN TIE-BREAK (BOTH SIDES)", cand["critique"])
            self.assertIn("mandatory sandbox isolation", cand["critique"])
            self.assertIn("fast direct-merge path", cand["critique"])
            # Blind artifact MUST NOT leak model identities or escalation metadata before reveal
            self.assertNotIn("Neon VETO", cand["artifact"])
            self.assertNotIn("Astra VETO", cand["artifact"])
            self.assertNotIn("Unresolved Trade-offs", cand["artifact"])

    def test_negotiate_parsers_fail_closed_and_ignore_prose_adopt(self) -> None:
        # Invalid/ambiguous/qualified/fenced SIGN_OFF headers must ALL fail closed to VETO
        for bad_sign_off in (
            "SIGN_OFF: APPROVE|VETO",
            "SIGN_OFF: APPROVE only if fixed",
            "I refuse to approve this draft.\n```text\nSIGN_OFF: APPROVE\n```",
            "SIGN_OFF: APPROVE\nWait, on second thought:\nSIGN_OFF: VETO",
            "Looks great to me!",
            "",
        ):
            verdict, _ = arena_mod.parse_sign_off(bad_sign_off)
            self.assertEqual(verdict, "VETO", f"Expected fail-closed VETO for: {bad_sign_off!r}")

        good_verdict, good_notes = arena_mod.parse_sign_off("\nSIGN_OFF: APPROVE\nHonors both sides cleanly.")
        self.assertEqual(good_verdict, "APPROVE")
        self.assertIn("Honors both sides cleanly.", good_notes)

        # Prose line starting with "Adopt ..." inside COUNTER-OFFER must NOT hijack ADOPT section
        r1 = (
            "ADOPT:\n- Keep Neon's intent contract.\n- Keep Neon's audit schema.\n\n"
            "DEFEND:\n- Strict regression tests.\n\n"
            "VETO:\n- Unchecked direct pushes.\n\n"
            "COUNTER-OFFER:\n"
            "Adopt the new parser and keep C.\n"
            "Deliver a unified CLI."
        )
        parsed = arena_mod.parse_negotiation_sections(r1)
        self.assertEqual(arena_mod.missing_negotiation_sections(parsed), [])
        self.assertNotIn("Adopt the new parser", parsed["adopt"])
        self.assertIn("Adopt the new parser and keep C.", parsed["counter_offer"])

    def test_negotiate_lane_fails_closed_on_missing_r1_sections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            call_log = tmp_path / "calls.txt"

            fake_agy = make_exec(
                tmp_path / "fake_agy.py",
                f"""
import json, pathlib, sys
msg = json.loads(sys.stdin.read().strip())
prompt = msg["message"]["content"]
pathlib.Path({str(call_log)!r}).open("a", encoding="utf-8").write("neon\\n")
resp = "No opinion." if "ROUND 1" in prompt else "Opening neon."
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
pathlib.Path({str(call_log)!r}).open("a", encoding="utf-8").write("astra\\n")
resp = "No opinion." if "ROUND 1" in prompt else "Opening astra."
pathlib.Path(out_path).write_text(resp, encoding="utf-8")
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 5, "output_tokens": 5}}}}))
""",
            )
            out_dir = tmp_path / "negotiate_missing_r1"
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(ARENA),
                    "--prompt",
                    "Test missing Round 1 sections.",
                    "--artifact",
                    "markdown",
                    "--lanes",
                    "negotiate",
                    "--out-dir",
                    str(out_dir),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            # Single lane errored -> exit code 1, manifest records protocol violation, never reaches Round 2
            self.assertEqual(proc.returncode, 1)
            manifest = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))
            cand = manifest["candidates"][0]
            self.assertEqual(cand["status"], "error")
            self.assertIn("round1 protocol violation (fail-closed)", cand["error"])
            # Exactly 4 calls total (2 R0 + 2 R1), zero R2 drafting or approval
            self.assertEqual(len(call_log.read_text(encoding="utf-8").splitlines()), 4)
            # Blind renderer hides raw error text behind state.revealed
            html_text = (out_dir / "arena.html").read_text(encoding="utf-8")
            self.assertIn("Diagnostics hidden during blind evaluation", html_text)

    def test_demo_negotiate_poc_cli_both_scenarios(self) -> None:
        poc = REPO_ROOT / "benchmarks" / "demo_negotiate_poc.py"
        for sc, expected_status in (("approve", "APPROVED"), ("veto", "ESCALATED")):
            proc = subprocess.run(
                [sys.executable, str(poc), "--scenario", sc, "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["sign_off"]["status"], expected_status)
            if expected_status == "ESCALATED":
                self.assertEqual(len(data["sign_off"]["unresolved_tradeoffs"]), 2)

    def test_arena_intent_file_passed_to_challenge_only_not_solo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            neon_prompts = tmp_path / "neon_prompts.jsonl"
            astra_prompts = tmp_path / "astra_prompts.jsonl"
            intent_p = tmp_path / "intent.json"
            intent_p.write_text(
                json.dumps({
                    "outcome": "Mobile follow-up tracker.",
                    "requirements": [
                        {"id": "REQ-42", "text": "No login required.", "source": "user", "acceptance_check": "Direct open."}
                    ],
                    "non_goals": ["No signup form."],
                    "assumptions": [],
                }),
                encoding="utf-8",
            )
            fake_agy = make_exec(
                tmp_path / "fake_agy.py",
                f"""
import json, pathlib, sys
msg = json.loads(sys.stdin.read().strip())
pathlib.Path({str(neon_prompts)!r}).open("a", encoding="utf-8").write(json.dumps(msg["message"]["content"]) + "\\n")
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": "Checked REQ-42."}}}}))
""",
            )
            fake_codex = make_exec(
                tmp_path / "fake_codex.py",
                f"""
import json, pathlib, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
out_path = argv[argv.index("-o") + 1]
pathlib.Path({str(astra_prompts)!r}).open("a", encoding="utf-8").write(json.dumps(prompt) + "\\n")
pathlib.Path(out_path).write_text("# Tracker Spec", encoding="utf-8")
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 5, "output_tokens": 5}}}}))
""",
            )
            out_dir = tmp_path / "run_intent"
            env = os.environ.copy()
            env.pop("NESTRA_DEPTH", None)
            env["NESTRA_AGY_BIN"] = str(fake_agy)
            env["NESTRA_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(ARENA),
                    "--prompt",
                    "Build a mobile follow-up tracker without login.",
                    "--artifact",
                    "markdown",
                    "--lanes",
                    "astra,challenge",
                    "--intent-file",
                    str(intent_p),
                    "--out-dir",
                    str(out_dir),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            neon_seen = [json.loads(line) for line in neon_prompts.read_text(encoding="utf-8").splitlines()]
            astra_seen = [json.loads(line) for line in astra_prompts.read_text(encoding="utf-8").splitlines()]
            # Neon (CHALLENGE reviewer) received BOTH intent.json (REQ-42) and original raw prompt
            self.assertEqual(len(neon_seen), 1)
            self.assertIn("[INTENT FIDELITY CONTRACT (v0.4 — READ-ONLY AUDIT TARGET)]", neon_seen[0])
            self.assertIn("REQ-42", neon_seen[0])
            self.assertIn("ORIGINAL RAW USER PROMPT", neon_seen[0])
            # Astra SOLO lane never had intent block forced onto it
            self.assertFalse(any("INTENT FIDELITY CONTRACT" in p for p in astra_seen))
            # Existing workspace files must never be created/clobbered inside lane workspace
            self.assertFalse((out_dir / "lanes" / "challenge" / "workspace" / "_nestra_raw_prompt.txt").exists())


if __name__ == "__main__":
    unittest.main()
