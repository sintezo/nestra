#!/usr/bin/env python3
"""Unit tests for Nestra v0.18.1 structural fingerprinting, WCAG 2.2 contrast & runner research binding."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import nestra_baseline as nb
import nestra_roadmap as rm
import nestra_run as nr


def _crud_baseline_structure(*, skin_name: str = "default", reorder: bool = False) -> dict:
    """Represent a 4-tab CRUD form with arbitrary cosmetic step metadata & set order."""
    entries = ["ideas", "projects", "chat", "command"] if reorder else ["command", "chat", "projects", "ideas"]
    primary_fields = (
        ["milestone_progress", "branch_name", "retry_count", "session_count", "mission_title"]
        if reorder
        else ["mission_title", "session_count", "retry_count", "branch_name", "milestone_progress"]
    )
    actions = ["reject", "approve", "configure"] if reorder else ["configure", "approve", "reject"]
    return {
        "navigation": {"pattern": "tab_bar", "entry_points": entries},
        "steps": [
            {"id": f"{skin_name}-step-1", "label": f"{skin_name} Overview", "role": "overview"},
            {"id": f"{skin_name}-step-2", "label": f"{skin_name} Form", "role": "configure"},
            {"id": f"{skin_name}-step-3", "label": f"{skin_name} Confirm", "role": "confirm"},
        ],
        "primary_object": {"kind": "form", "canvas_dominant": False},
        "visible_fields": {"primary": primary_fields, "disclosed": ["raw_logs"]},
        "primary_actions": actions,
    }


def _seam_vision_structure() -> dict:
    """First-principles visual-delivery & comparison-seam structure."""
    return {
        "navigation": {"pattern": "stack", "entry_points": ["today_delivery", "project_switcher"]},
        "steps": [
            {"id": "today", "role": "overview"},
            {"id": "seam", "role": "compare"},
            {"id": "resolve", "role": "decide"},
            {"id": "confirm", "role": "confirm"},
        ],
        "primary_object": {"kind": "comparison_seam", "canvas_dominant": True},
        "visible_fields": {
            "primary": ["visual_artifact", "outcome_summary", "consequence_line"],
            "disclosed": ["branch_name", "retry_count", "session_count"],
        },
        "primary_actions": ["compare", "approve", "steer"],
    }


def _sample_v1_baseline(*, include_structure: bool = False) -> dict:
    dims = {
        dim: {
            "tier": "FUNCTIONAL_GENERIC",
            "evidence_refs": ["core/light/s1", "core/dark/s1"],
            "summary": f"Observed {dim}",
            "counterevidence": "",
        }
        for dim in nb.DIMENSIONS
    }
    doc = {
        "schema_version": 1,
        "baseline_id": "base-v0181",
        "capture_sha256": "a" * 64,
        "dimensions": dims,
        "findings": [
            {
                "id": "f1",
                "dimension": "information_architecture",
                "kind": "observation",
                "evidence_refs": ["core/light/s1"],
                "observation": "4-tab CRUD chrome hides visual outcome",
                "user_consequence": "Owner scans metadata instead of judging work",
                "counterevidence": "",
                "verification": "Compare primary canvas share",
            }
        ],
        "strengths": ["Fast native transitions"],
        "coverage_gaps": [],
    }
    if include_structure:
        doc["journey_structure"] = _crud_baseline_structure()
    return doc


def _minimal_plan(*, research_sha: str | None = None) -> dict:
    pu: dict = {
        "baseline_id": "base-v0181",
        "baseline_sha256": "1" * 64,
        "target_sha256": "2" * 64,
        "roadmap_sha256": "3" * 64,
        "chosen_direction_id": "dir-seam",
        "initiative_ids": ["init-1"],
    }
    if research_sha is not None:
        pu["research_sha256"] = research_sha
    return {
        "schema_version": nr.SCHEMA_VERSION,
        "goal": "Upgrade mobile UX with verified research",
        "branch": "feat/ux-seam",
        "limits": {"wall_s": 1800, "sessions": 4, "retries": 1},
        "product_upgrade": pu,
        "criteria": [
            {"id": "C1", "text": "Seam renders cleanly", "check": ["python3", "-c", "assert True"]}
        ],
        "milestones": [
            {
                "id": "M1",
                "title": "Deliver comparison seam",
                "task": "Build vertical slice for visual seam review",
                "mode": "CHALLENGE",
                "lead": "neon",
                "profiles": ["engineering", "product"],
                "covers": ["C1"],
                "allowed_files": ["src/seam.py"],
            }
        ],
    }


class TestJourneyStructureFingerprint(unittest.TestCase):
    def test_nine_costume_skins_collapse_to_one_fingerprint(self) -> None:
        skins = [
            "braun-te",
            "monocle-things",
            "flighty-hud",
            "leica-m11",
            "not-boring-ceramic",
            "daylight-poster",
            "nomos-dial",
            "cyanotype-hanko",
            "liquid-glass",
        ]
        fps = {
            nb.journey_fingerprint(_crud_baseline_structure(skin_name=s, reorder=(idx % 2 == 1)))["sha256"]
            for idx, s in enumerate(skins)
        }
        self.assertEqual(len(fps), 1, "All 9 costume skins over the same CRUD form must share one structural fingerprint")

    def test_step_order_is_semantically_significant(self) -> None:
        s1 = _crud_baseline_structure()
        s2 = _crud_baseline_structure()
        s2["steps"] = list(reversed(s2["steps"]))
        cmp_res = nb.compare_journey_structures(s1, s2)
        self.assertFalse(cmp_res["same_fingerprint"])
        self.assertEqual(cmp_res["changed_projections"], ["steps"])
        self.assertEqual(cmp_res["top3_changed"], ["steps"])

    def test_genuine_vision_changes_multiple_top3_projections(self) -> None:
        cmp_res = nb.compare_journey_structures(_crud_baseline_structure(), _seam_vision_structure())
        self.assertFalse(cmp_res["same_fingerprint"])
        self.assertEqual(len(cmp_res["changed_projections"]), 5)
        self.assertEqual(cmp_res["top3_changed"], ["navigation", "steps", "primary_object"])

    def test_invalid_vocab_and_overlap_rejected(self) -> None:
        bad_nav = _crud_baseline_structure()
        bad_nav["navigation"]["pattern"] = "floating_magic_orb"
        with self.assertRaises(ValueError):
            nb.validate_journey_structure(bad_nav)

        bad_overlap = _crud_baseline_structure()
        bad_overlap["visible_fields"]["disclosed"] = ["branch_name"]
        with self.assertRaises(ValueError):
            nb.validate_journey_structure(bad_overlap)

        bad_bool = _crud_baseline_structure()
        bad_bool["primary_object"]["canvas_dominant"] = "true"
        with self.assertRaises(ValueError):
            nb.validate_journey_structure(bad_bool)

        bad_extra = _crud_baseline_structure()
        bad_extra["color_palette"] = ["#111111", "#ffffff"]
        with self.assertRaises(ValueError):
            nb.validate_journey_structure(bad_extra)

    def test_baseline_preserves_optional_structure_and_keeps_v1_compatible(self) -> None:
        v1 = nb.validate_baseline(_sample_v1_baseline(include_structure=False))
        self.assertNotIn("journey_structure", v1)
        with_struct = nb.validate_baseline(_sample_v1_baseline(include_structure=True))
        self.assertIn("journey_structure", with_struct)
        self.assertEqual(with_struct["journey_structure"]["steps"], ["overview", "configure", "confirm"])


class TestWCAG22Contrast(unittest.TestCase):
    def test_known_wcag_ratios(self) -> None:
        self.assertAlmostEqual(nb.wcag_contrast_ratio("#000000", "#FFFFFF"), 21.0, places=3)
        self.assertAlmostEqual(nb.wcag_contrast_ratio("#fff", "#000"), 21.0, places=3)
        self.assertAlmostEqual(nb.wcag_contrast_ratio("#767676", "#FFFFFF"), 4.542, places=2)
        self.assertLess(nb.wcag_contrast_ratio("#777777", "#FFFFFF"), 4.5)
        self.assertGreater(nb.wcag_contrast_ratio("#777777", "#FFFFFF"), 3.0)

    def test_validate_contrast_pairs_enforces_thresholds_and_themes(self) -> None:
        good = [
            {"role": "body_text", "theme": "light", "fg": "#1C1B18", "bg": "#F7F5F0", "large": False},
            {"role": "body_text", "theme": "dark", "fg": "#F5F3EE", "bg": "#111214", "large": False},
            {"role": "headline", "theme": "dark", "fg": "#94A3B8", "bg": "#111214", "large": True},
        ]
        res = nb.validate_contrast_pairs(good)
        self.assertEqual(len(res), 3)
        self.assertTrue(all(r["ratio"] >= r["min_ratio"] for r in res))

        # Fails normal text AA (< 4.5:1)
        with self.assertRaises(ValueError):
            nb.validate_contrast_pairs([
                {"role": "muted_body", "theme": "light", "fg": "#777777", "bg": "#FFFFFF", "large": False},
                {"role": "body_dark", "theme": "dark", "fg": "#FFFFFF", "bg": "#000000", "large": False},
            ])

        # Fails missing dark theme
        with self.assertRaises(ValueError):
            nb.validate_contrast_pairs([
                {"role": "body_light", "theme": "light", "fg": "#000000", "bg": "#FFFFFF", "large": False},
            ])

        # Fails invalid hex
        with self.assertRaises(ValueError):
            nb.wcag_contrast_ratio("rgb(0,0,0)", "#FFFFFF")


class TestRunnerResearchBinding(unittest.TestCase):
    def test_normalize_preserves_optional_research_sha256_and_rejects_bad_hex(self) -> None:
        rsha = "a" * 64
        p_v2 = nr.normalize_and_validate_plan(_minimal_plan(research_sha=rsha))
        self.assertEqual(p_v2["product_upgrade"]["research_sha256"], rsha)

        p_v1 = nr.normalize_and_validate_plan(_minimal_plan(research_sha=None))
        self.assertNotIn("research_sha256", p_v1["product_upgrade"])

        with self.assertRaises(ValueError):
            nr.normalize_and_validate_plan(_minimal_plan(research_sha="not-a-sha"))

        # Strict JSON type checks: int and explicit null must fail closed
        plan_int = _minimal_plan(research_sha=None)
        plan_int["product_upgrade"]["research_sha256"] = 10**63
        with self.assertRaises(ValueError):
            nr.normalize_and_validate_plan(plan_int)

        plan_null = _minimal_plan(research_sha=None)
        plan_null["product_upgrade"]["research_sha256"] = None
        with self.assertRaises(ValueError):
            nr.normalize_and_validate_plan(plan_null)


class TestV0181ChallengeRegressions(unittest.TestCase):
    def test_ipv4_equivalent_hosts_collapse_in_research_gate(self) -> None:
        self.assertEqual(rm._hostname("https://192.0.2.1/a"), rm._hostname("https://192.0.2.001/b"))
        self.assertEqual(rm._hostname("https://192.0.2.1/a"), rm._hostname("https://[::ffff:192.0.2.1]/c"))

    def test_drag_only_accessible_alternative_rejected(self) -> None:
        for bad in (
            "Drag to compare",
            "Swipe left or right",
            "Click and drag the handle",
            "Drag the button left or right",
        ):
            with self.assertRaises(ValueError, msg=f"Expected rejection for drag-only alt: {bad}"):
                rm._validate_accessible_alternative(bad, "alt", gesture="Drag to compare")
        for good in (
            "Toggle buttons A/B and arrow keys",
            "Press Enter for version A or Space for version B",
            "Drag the seam, or tap the A/B toggle buttons",
        ):
            self.assertEqual(
                rm._validate_accessible_alternative(good, "alt", gesture="Drag handle"),
                good,
            )

    def test_multilingual_cosmetic_wave1_phrases_rejected(self) -> None:
        for phrase in (
            "Change only the text size",
            "Zmień jedynie rozmiar tekstu",
            "Zmień ikony nawigacji i kolor tła",
            "Zastąp ikony nawigacji nowymi ikonami",
            "Zastąp kolor tła panelu niebieskim",
        ):
            self.assertTrue(rm.is_cosmetic_only_change(phrase), f"Expected cosmetic-only rejection for: {phrase}")
        for structural in (
            "Zastąp pasek ikon nawigacji bocznym panelem z listą projektów",
            "Replace the icon-only navigation bar with a persistent sidebar",
        ):
            self.assertFalse(rm.is_cosmetic_only_change(structural), f"Expected structural pass for: {structural}")

    def test_roadmap_rejects_unknown_changed_projections_without_target(self) -> None:
        roadmap = {
            "schema_version": 1,
            "baseline_id": "base-v0181",
            "baseline_sha256": "1" * 64,
            "target_sha256": "2" * 64,
            "initiatives": [
                {
                    "id": "init-1",
                    "wave": 1,
                    "vertical_slice": True,
                    "title": "Replace 4-tab bar",
                    "target_principle": "Visual first",
                    "structural_change": "Replace 4-tab navigation with single canvas and stack",
                    "expected_delta": "Remove 2 taps",
                    "effort": "M",
                    "finding_ids": ["f1"],
                    "affected_journeys": ["core"],
                    "acceptance_checks": ["test_core"],
                    "evidence_required": ["light/dark png"],
                    "changed_projections": ["palette"],
                    "target_dimension_jumps": {"information_architecture": ["FUNCTIONAL_GENERIC", "COHESIVE"]},
                }
            ],
        }
        with self.assertRaises(ValueError):
            rm.validate_roadmap(roadmap)

    def test_replan_forbids_mutating_or_dropping_research_sha256(self) -> None:
        base_plan = nr.normalize_and_validate_plan(_minimal_plan(research_sha="a" * 64))
        approval = {
            "plan_snapshot": base_plan,
            "criteria_sha256": nr._canonical_hash(base_plan["criteria"]),
            "limits_sha256": nr._canonical_hash(base_plan["limits"]),
            "permissions_sha256": nr._canonical_hash(base_plan["permissions"]),
        }

        tampered = _minimal_plan(research_sha="b" * 64)
        _, _, err = nr._validate_replan_proposal(
            proposal={"product_upgrade": tampered["product_upgrade"]},
            approval=approval,
            current_milestones=base_plan["milestones"],
            done_ids=set(),
            replan_added_so_far=0,
        )
        self.assertIn("replan_forbidden", err or "")

        dropped = _minimal_plan(research_sha=None)
        _, _, err2 = nr._validate_replan_proposal(
            proposal={"product_upgrade": dropped["product_upgrade"]},
            approval=approval,
            current_milestones=base_plan["milestones"],
            done_ids=set(),
            replan_added_so_far=0,
        )
        self.assertIn("replan_forbidden", err2 or "")

    def test_morning_digest_surfaces_research_sha_prefix(self) -> None:
        digest = {
            "run_id": "run-v0181",
            "status": "completed",
            "branch": "feat/ux-seam",
            "sessions_used": 1,
            "wall_used_s": 42,
            "next_decision": "Review blind comparison",
            "milestone": "M1",
            "blockers": [],
            "commits": {"M1": "abc1234"},
            "quality_profiles": [],
            "tests": [],
            "challenge": [],
            "living_eyes": [],
            "product_upgrade": {
                "baseline_id": "base-v0181",
                "baseline_sha256": "1" * 64,
                "research_sha256": "abcdef123456" + "0" * 52,
                "evidence_manifest_sha256": "abc789123456" + "0" * 52,
                "target_sha256": "2" * 64,
                "roadmap_sha256": "3" * 64,
            },
        }
        md, _ = nr._render_digest(digest)
        self.assertIn("research=abcdef123456", md)
        self.assertIn("evidence=abc789123456", md)


if __name__ == "__main__":
    unittest.main()
