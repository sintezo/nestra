#!/usr/bin/env python3
"""Unit tests for Nestra v0.19.0 authentic Seam comparison & consensus evidence contract."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import nestra_ui as ui


PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _seed_run(tmp: Path) -> tuple[Path, Path, str]:
    repo = tmp / "repo"
    repo.mkdir()
    for args in (
        ["init", "-q", "-b", "main"],
        ["-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "init"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    plan = tmp / "plan.json"
    plan.write_text(
        json.dumps(
            {
                "schema_version": "0.6",
                "goal": "Shorten checkout to 3 steps",
                "criteria": [{"id": "C1", "text": "Checkout works", "check": ["python3", "-c", "assert True"]}],
                "limits": {"wall_s": 300, "sessions": 4, "retries": 1, "session_s": 60},
                "permissions": {"allowed_scope": ["worktree"]},
                "milestones": [{"id": "M1", "title": "Checkout flow", "task": "Build checkout", "covers": ["C1"], "risk": ["ui"]}],
            }
        ),
        encoding="utf-8",
    )
    runs_root = tmp / "runs"
    ui.approve_via_cockpit(runs_root=runs_root, repo_path=str(repo), plan_path=str(plan), run_id="checkout")
    runs = ui.discover_runs(runs_root)
    assert len(runs) == 1
    return runs_root, Path(runs[0]["state_dir"]), runs[0]["run_key"]


def _append_journal(st_dir: Path, entry: dict) -> None:
    with (st_dir / "journal.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


class TestV019SeamEvidenceContract(unittest.TestCase):
    def test_unverified_and_single_model_never_fake_dual_consensus(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            runs_root, st_dir, run_key = _seed_run(Path(td))
            detail_ready = ui.get_run_detail(runs_root, run_key)
            self.assertEqual(detail_ready["consensus_status"], "unverified")
            self.assertIsNone(detail_ready["seam_comparison"])
            self.assertIsNone(detail_ready["primary_image"])

            # Single-model DONE without partner CHALLENGE_PASS -> single_model (never verified_dual)
            _append_journal(st_dir, {"seq": 1, "event": "START", "milestone": "M1", "note": "Started"})
            _append_journal(st_dir, {"seq": 2, "event": "DONE", "milestone": "M1", "commit_sha": "abc1234", "note": "Finished solo"})
            ev_dir = st_dir / "evidence"
            ev_dir.mkdir(exist_ok=True)
            (ev_dir / "living_eyes_checkout.png").write_bytes(PNG_1X1)

            detail_solo = ui.get_run_detail(runs_root, run_key)
            self.assertEqual(detail_solo["consensus_status"], "single_model")
            self.assertEqual(detail_solo["primary_image"], "living_eyes_checkout.png")

            # Add real partner CHALLENGE_PASS -> verified_dual
            _append_journal(st_dir, {"seq": 3, "event": "CHALLENGE_PASS", "milestone": "M1", "note": "Independent CHALLENGE approved"})
            detail_dual = ui.get_run_detail(runs_root, run_key)
            self.assertEqual(detail_dual["consensus_status"], "verified_dual")

            summary = ui.discover_runs(runs_root)[0]
            self.assertEqual(summary["consensus_status"], "verified_dual")
            self.assertEqual(summary["primary_image"], "living_eyes_checkout.png")

    def test_authentic_dual_seam_comparison_and_anti_spoofing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            runs_root, st_dir, run_key = _seed_run(Path(td))
            ev_dir = st_dir / "evidence"
            ev_dir.mkdir(exist_ok=True)
            (ev_dir / "seam_a.png").write_bytes(PNG_1X1)
            (ev_dir / "seam_b.png").write_bytes(PNG_1X1)

            _append_journal(
                st_dir,
                {
                    "seq": 1,
                    "event": "QUESTION_OPENED",
                    "milestone": "M1",
                    "evidence": {
                        "question_id": "q-checkout",
                        "prompt": "One-screen checkout or two-step delivery?",
                        "options": ["One-screen checkout", "Two-step delivery"],
                    },
                    "note": "One-screen checkout or two-step delivery?",
                },
            )
            (ev_dir / "seam_comparisons.json").write_text(
                json.dumps(
                    {
                        "question_id": "q-checkout",
                        "question_seq": 1,
                        "options": [
                            {
                                "option": "One-screen checkout",
                                "reviewer": "neon",
                                "verdict": "PROPOSE",
                                "summary": "1 screen · Address + Card",
                                "consequence": "2 fewer taps; delivery cost less prominent.",
                                "evidence_ref": "seam_a.png",
                            },
                            {
                                "option": "Two-step delivery",
                                "reviewer": "astra",
                                "verdict": "PROPOSE",
                                "summary": "2 steps · Delivery then Pay",
                                "consequence": "Clear shipping cost before payment (+1 step).",
                                "evidence_ref": "seam_b.png",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            detail = ui.get_run_detail(runs_root, run_key)
            self.assertEqual(detail["consensus_status"], "divergent")
            seam = detail["seam_comparison"]
            self.assertIsNotNone(seam)
            self.assertEqual(seam["question_id"], "q-checkout")
            self.assertEqual(len(seam["options"]), 2)
            self.assertEqual(seam["options"][0]["evidence_ref"], "seam_a.png")
            self.assertEqual(seam["options"][1]["evidence_ref"], "seam_b.png")
            # seam_comparisons.json is structured metadata, not raw noise in other_files
            self.assertNotIn("seam_comparisons.json", detail["evidence"]["other"])

            # Single-reviewer comparison must NOT stage a fake dual Seam
            (ev_dir / "seam_comparisons.json").write_text(
                json.dumps(
                    {
                        "question_id": "q-checkout",
                        "options": [
                            {
                                "option": "One-screen checkout",
                                "reviewer": "neon",
                                "summary": "A",
                                "consequence": "Fast",
                                "evidence_ref": "seam_a.png",
                            },
                            {
                                "option": "Two-step delivery",
                                "reviewer": "neon",
                                "summary": "B",
                                "consequence": "Clear",
                                "evidence_ref": "../escape.png",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            detail_fake = ui.get_run_detail(runs_root, run_key)
            self.assertIsNone(detail_fake["seam_comparison"])
            self.assertNotEqual(detail_fake["consensus_status"], "divergent")

            # Path-traversal or missing evidence_ref is stripped safely while keeping valid dual options
            (ev_dir / "seam_comparisons.json").write_text(
                json.dumps(
                    {
                        "question_id": "q-checkout",
                        "question_seq": 1,
                        "options": [
                            {
                                "option": "One-screen checkout",
                                "reviewer": "neon",
                                "summary": "A",
                                "consequence": "Fast",
                                "evidence_ref": "../secret.png",
                            },
                            {
                                "option": "Two-step delivery",
                                "reviewer": "astra",
                                "summary": "B",
                                "consequence": "Clear",
                                "evidence_ref": "missing.png",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            detail_clean = ui.get_run_detail(runs_root, run_key)
            self.assertIsNotNone(detail_clean["seam_comparison"])
            self.assertNotIn("evidence_ref", detail_clean["seam_comparison"]["options"][0])
            self.assertNotIn("evidence_ref", detail_clean["seam_comparison"]["options"][1])

            # Agreeing reviewers (Neon -> A, Astra -> A) must NOT report divergent
            (ev_dir / "seam_comparisons.json").write_text(
                json.dumps(
                    {
                        "question_id": "q-checkout",
                        "question_seq": 1,
                        "options": [
                            {
                                "option": "One-screen checkout",
                                "reviewer": "neon",
                                "summary": "Fast",
                                "consequence": "Fewer taps",
                            },
                            {
                                "option": "One-screen checkout",
                                "reviewer": "astra",
                                "summary": "Fast",
                                "consequence": "Same pick",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            detail_agree = ui.get_run_detail(runs_root, run_key)
            self.assertIsNone(detail_agree["seam_comparison"])
            self.assertNotEqual(detail_agree["consensus_status"], "divergent")

    def test_stale_milestone_challenge_pass_invalidated_by_later_work_or_block(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            runs_root, st_dir, run_key = _seed_run(Path(td))
            _append_journal(st_dir, {"seq": 1, "event": "START", "milestone": "M1", "attempt": 1})
            _append_journal(st_dir, {"seq": 2, "event": "CHALLENGE_PASS", "milestone": "M1", "attempt": 1})
            _append_journal(st_dir, {"seq": 3, "event": "DONE", "milestone": "M1", "attempt": 1, "commit_sha": "aaa1111"})
            self.assertEqual(ui.get_run_detail(runs_root, run_key)["consensus_status"], "verified_dual")

            # M2 starts and gets blocked -> must NOT show stale verified_dual from M1!
            _append_journal(st_dir, {"seq": 4, "event": "START", "milestone": "M2", "attempt": 1})
            _append_journal(st_dir, {"seq": 5, "event": "VERIFY_PASS", "milestone": "M2", "attempt": 1})
            _append_journal(st_dir, {"seq": 6, "event": "BLOCKED", "milestone": "M2", "attempt": 1, "note": "unavailable"})
            detail_blocked = ui.get_run_detail(runs_root, run_key)
            self.assertEqual(detail_blocked["status"], "BLOCKED")
            self.assertEqual(detail_blocked["consensus_status"], "unverified")
            self.assertEqual(ui.discover_runs(runs_root)[0]["consensus_status"], "unverified")

    def test_reused_question_id_at_new_seq_rejects_stale_seam_comparison(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            runs_root, st_dir, run_key = _seed_run(Path(td))
            ev_dir = st_dir / "evidence"
            ev_dir.mkdir(exist_ok=True)
            _append_journal(
                st_dir,
                {
                    "seq": 1,
                    "event": "QUESTION_OPENED",
                    "milestone": "M1",
                    "evidence": {"question_id": "layout", "prompt": "Delivery?", "options": ["A", "B"]},
                },
            )
            (ev_dir / "seam_comparisons.json").write_text(
                json.dumps(
                    {
                        "question_id": "layout",
                        "question_seq": 1,
                        "options": [
                            {"option": "A", "reviewer": "neon", "summary": "Delivery A", "consequence": "Delivery A impact"},
                            {"option": "B", "reviewer": "astra", "summary": "Delivery B", "consequence": "Delivery B impact"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            self.assertIsNotNone(ui.get_run_detail(runs_root, run_key)["seam_comparison"])

            # Answer seq=1 and reopen same question_id "layout" at seq=3 with different prompt
            _append_journal(
                st_dir,
                {
                    "seq": 2,
                    "event": "QUESTION_ANSWERED",
                    "milestone": "M1",
                    "evidence": {"question_id": "layout", "answer": "A", "expected_state_seq": 1, "idempotency_key": "k1"},
                },
            )
            _append_journal(
                st_dir,
                {
                    "seq": 3,
                    "event": "QUESTION_OPENED",
                    "milestone": "M1",
                    "evidence": {"question_id": "layout", "prompt": "Payment?", "options": ["A", "B"]},
                },
            )
            detail_reused = ui.get_run_detail(runs_root, run_key)
            self.assertIsNone(detail_reused["seam_comparison"])
            self.assertNotEqual(detail_reused["consensus_status"], "divergent")


if __name__ == "__main__":
    unittest.main()
