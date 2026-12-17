"""v0.18.0 tests for Product Baseline importer, 6-dimension rubric, blind compare pack, delta evaluation & runner hash binding."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "skill" / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import nestra_baseline as nb
import nestra_common as ncom
import nestra_run as nr


def _sample_capture(tmp: Path, *, include_dark: bool = True) -> dict:
    cap_dir = tmp / "captures"
    cap_dir.mkdir(parents=True, exist_ok=True)
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    frames = [("cmd_light.png", png_bytes + b"1"), ("plan_light.png", png_bytes + b"2")]
    if include_dark:
        frames += [("cmd_dark.png", png_bytes + b"3"), ("plan_dark.png", png_bytes + b"4")]
    for name, data in frames:
        (cap_dir / name).write_bytes(data)

    journeys = [{
        "journey": "plan_review",
        "theme": "light",
        "user_goal": "Inspect and approve mission plan",
        "viewport": [390, 844],
        "frames": [
            {"id": "command", "file": "cmd_light.png", "elapsed_ms": 200, "scrolls_needed": 0, "taps_needed": 1},
            {"id": "decision", "file": "plan_light.png", "elapsed_ms": 650, "scrolls_needed": 2, "taps_needed": 2},
        ],
    }]
    if include_dark:
        journeys.append({
            "journey": "plan_review",
            "theme": "dark",
            "user_goal": "Inspect and approve mission plan",
            "viewport": [390, 844],
            "frames": [
                {"id": "command", "file": "cmd_dark.png", "elapsed_ms": 210, "scrolls_needed": 0, "taps_needed": 1},
                {"id": "decision", "file": "plan_dark.png", "elapsed_ms": 680, "scrolls_needed": 2, "taps_needed": 2},
            ],
        })
    (cap_dir / "journey_manifest.json").write_text(json.dumps({"journeys": journeys}), encoding="utf-8")
    return nb.import_capture_from_dir(
        capture_dir=cap_dir,
        baseline_id="base-v017",
        commit="bc19ae8",
        platform="ios",
    )


def _sample_baseline(capture: dict, *, tier_overrides: dict[str, str] | None = None, ux_metrics: dict | None = None, baseline_id: str | None = None) -> dict:
    tiers = {d: "FUNCTIONAL_GENERIC" for d in nb.DIMENSIONS}
    if tier_overrides:
        tiers.update(tier_overrides)
    data = {
        "schema_version": 1,
        "baseline_id": baseline_id or capture["baseline_id"],
        "capture_sha256": nb.canonical_sha256(capture),
        "dimensions": {
            d: {
                "tier": tiers[d],
                "evidence_refs": ["plan_review/light/decision"],
                "summary": f"Observed {d} at {tiers[d]}",
                "counterevidence": "Checked opposite theme",
            }
            for d in nb.DIMENSIONS
        },
        "findings": [{
            "id": "F01",
            "dimension": "information_architecture",
            "kind": "observation",
            "evidence_refs": ["plan_review/light/decision"],
            "observation": "Permissions and limits sit below the full milestone list.",
            "user_consequence": "Owner must scroll before understanding action scope.",
            "counterevidence": "Single-milestone plans keep permissions closer.",
            "verification": "Measure scrolls_needed before Approve CTA and permissions visibility.",
        }],
        "strengths": ["Clear native Light/Dark consistency on Command"],
        "coverage_gaps": list(capture.get("coverage_gaps") or []),
    }
    if ux_metrics is not None:
        data["ux_metrics"] = ux_metrics
    return nb.validate_baseline(data, capture=capture)


class ProductBaselineTests(unittest.TestCase):
    def test_capture_importer_flags_missing_dark_variant_as_unverified(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nestra-v018-cap-") as tmp:
            cap_incomplete = _sample_capture(Path(tmp) / "inc", include_dark=False)
            self.assertEqual(cap_incomplete["status"], "UNVERIFIED")
            self.assertIn("journey:plan_review:missing_theme:dark", cap_incomplete["coverage_gaps"])

            cap_ok = _sample_capture(Path(tmp) / "ok", include_dark=True)
            self.assertEqual(cap_ok["status"], "COMPLETE")
            self.assertEqual(cap_ok["coverage_gaps"], [])

            # Native manifest.json (with appearance + frames_dir + missing frame) MUST be imported & marked UNVERIFIED!
            nm_dir = Path(tmp) / "native"
            (nm_dir / "frames" / "chat_light").mkdir(parents=True)
            (nm_dir / "frames" / "chat_dark").mkdir(parents=True)
            (nm_dir / "frames" / "chat_light" / "01_cmd.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"L" * 32)
            # Dark frame intentionally missing; even if root dir has 01_cmd.png it MUST NOT substitute!
            (nm_dir / "01_cmd.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"R" * 32)
            (nm_dir / "manifest.json").write_text(json.dumps({
                "journeys": [
                    {"id": "chat", "appearance": "light", "frames_dir": "frames/chat_light",
                     "steps": [{"slug": "cmd", "filename": "01_cmd.png", "width": 1206, "height": 2622}]},
                    {"id": "chat", "appearance": "dark", "frames_dir": "frames/chat_dark",
                     "steps": [{"slug": "cmd", "filename": "01_cmd.png", "width": 1206, "height": 2622}]},
                ],
            }), encoding="utf-8")
            cap_nm = nb.import_capture_from_dir(capture_dir=nm_dir, baseline_id="nm-1", commit="abc", platform="ios")
            self.assertEqual(cap_nm["status"], "UNVERIFIED")
            self.assertIn("step:chat/dark/cmd:missing_frame", cap_nm["coverage_gaps"])

            # Unrelated web manifest.json MUST NOT shadow a valid journey_manifest.json!
            shadow_dir = Path(tmp) / "shadow"
            shadow_dir.mkdir()
            (shadow_dir / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"A" * 32)
            (shadow_dir / "b.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"B" * 32)
            (shadow_dir / "manifest.json").write_text(json.dumps({"name": "PWA App"}), encoding="utf-8")
            (shadow_dir / "journey_manifest.json").write_text(json.dumps({
                "journeys": [
                    {"id": "flow", "theme": "light", "frames": [{"id": "s1", "file": "a.png"}]},
                    {"id": "flow", "theme": "dark", "frames": [{"id": "s1", "file": "b.png"}]},
                ]
            }), encoding="utf-8")
            cap_sh = nb.import_capture_from_dir(capture_dir=shadow_dir, baseline_id="sh-1", commit="abc", platform="web")
            self.assertEqual(cap_sh["status"], "COMPLETE")
            self.assertEqual(cap_sh["journeys"][0]["id"], "flow")

            # Flat light/dark PNG pairs (both trailing theme AND mid-stem theme with 'dark' in step name) group cleanly!
            flat_dir = Path(tmp) / "flat"
            flat_dir.mkdir()
            (flat_dir / "set_light_mode_light.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"5" * 32)
            (flat_dir / "set_light_mode_dark.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"6" * 32)
            (flat_dir / "set_dark_mode_light.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 32)
            (flat_dir / "set_dark_mode_dark.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"2" * 32)
            (flat_dir / "settings_light_switch_dark.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"3" * 32)
            (flat_dir / "settings_dark_switch_dark.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"4" * 32)
            cap_flat = nb.import_capture_from_dir(capture_dir=flat_dir, baseline_id="flat-1", commit="abc", platform="web")
            self.assertEqual(cap_flat["status"], "COMPLETE")
            self.assertEqual([j["id"] for j in cap_flat["journeys"]], ["set_dark_mode", "set_light_mode", "settings"])

    def test_baseline_forbids_global_numeric_product_score_and_unknown_refs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nestra-v018-base-") as tmp:
            cap = _sample_capture(Path(tmp))
            valid = _sample_baseline(cap)
            self.assertEqual(valid["evidence_status"], "COMPLETE")

            vanity = dict(valid, product_score=8.5)
            with self.assertRaisesRegex(ValueError, "vanity global numeric score"):
                nb.validate_baseline(vanity, capture=cap)

            bad_ref = json.loads(json.dumps(valid))
            bad_ref["dimensions"]["visual_identity"]["evidence_refs"] = ["plan_review/light/nonexistent"]
            with self.assertRaisesRegex(ValueError, "unknown capture steps"):
                nb.validate_baseline(bad_ref, capture=cap)

    def test_delta_distinguishes_leap_tie_regression_and_unverified(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nestra-v018-delta-") as tmp:
            cap = _sample_capture(Path(tmp))
            before = _sample_baseline(
                cap,
                ux_metrics={
                    "approve_plan": {"actions": 4, "scrolls": 2, "elapsed_ms": 8000, "success_rate": 1.0},
                    "triage_inbox": {"actions": 3, "scrolls": 1, "elapsed_ms": 5000, "success_rate": 1.0},
                },
            )
            # Identical tiers -> TIE_NO_LEAP (never passes as LEAP!)
            tie_delta = nb.compare_baselines(
                before, before, before_capture=cap, after_capture=cap,
                target_dimensions=["visual_identity"], owner_blind_vote={"preference": "C_OVER_A"},
            )
            self.assertEqual(tie_delta["verdict"], "TIE_NO_LEAP")
            self.assertEqual(tie_delta["external_human_panel"]["status"], "UNVERIFIED")

            # Regression on one dimension even while another improves -> REGRESSION!
            after_reg = _sample_baseline(cap, tier_overrides={"visual_identity": "CRAFT", "theme_polish": "BROKEN"})
            reg_delta = nb.compare_baselines(
                before, after_reg, before_capture=cap, after_capture=cap,
                target_dimensions=["visual_identity"], owner_blind_vote={"preference": "C_OVER_A"},
            )
            self.assertEqual(reg_delta["verdict"], "REGRESSION")
            self.assertEqual(reg_delta["regressions"], ["theme_polish"])

            # Missing owner vote even with identical tiers -> UNVERIFIED (not TIE_NO_LEAP)!
            unv_no_vote = nb.compare_baselines(
                before, before, before_capture=cap, after_capture=cap,
                target_dimensions=["visual_identity"],
            )
            self.assertEqual(unv_no_vote["verdict"], "UNVERIFIED")

            # Explicit status=UNVERIFIED on capture MUST NOT be overwritten to COMPLETE or allow LEAP!
            cap_unv = nb.validate_capture({**cap, "status": "UNVERIFIED"})
            self.assertEqual(cap_unv["status"], "UNVERIFIED")
            b_from_unv = _sample_baseline(cap_unv, tier_overrides={"visual_identity": "CRAFT"})
            self.assertEqual(b_from_unv["evidence_status"], "UNVERIFIED")
            unv_cap_delta = nb.compare_baselines(
                before, b_from_unv, before_capture=cap, after_capture=cap_unv,
                target_dimensions=["visual_identity"], owner_blind_vote={"preference": "C_OVER_A"},
            )
            self.assertEqual(unv_cap_delta["verdict"], "UNVERIFIED")
            self.assertFalse(unv_cap_delta["captures_verified"])

            # Real advancement WITHOUT owner vote OR WITHOUT captures -> UNVERIFIED (never false LEAP!)
            after_leap = _sample_baseline(
                cap,
                tier_overrides={"visual_identity": "COHESIVE", "information_architecture": "CRAFT"},
                ux_metrics={
                    "approve_plan": {"actions": 2, "scrolls": 0, "elapsed_ms": 4000, "success_rate": 1.0},
                    "triage_inbox": {"actions": 2, "scrolls": 0, "elapsed_ms": 3000, "success_rate": 1.0},
                },
            )
            no_owner_delta = nb.compare_baselines(
                before, after_leap, before_capture=cap, after_capture=cap,
                target_dimensions=["visual_identity", "information_architecture"],
            )
            self.assertEqual(no_owner_delta["verdict"], "UNVERIFIED")

            no_caps_delta = nb.compare_baselines(
                before, after_leap,
                target_dimensions=["visual_identity", "information_architecture"],
                owner_blind_vote={"preference": "C_OVER_A"},
            )
            self.assertEqual(no_caps_delta["verdict"], "UNVERIFIED")

            # Unknown owner preference raises ValueError!
            with self.assertRaisesRegex(ValueError, "unknown owner_blind_vote.preference"):
                nb.compare_baselines(
                    before, after_leap, before_capture=cap, after_capture=cap,
                    owner_blind_vote={"preference": "BOGUS"},
                )

            # Real advancement + verified captures + UX improvement + owner blind preference -> LEAP!
            leap_delta = nb.compare_baselines(
                before,
                after_leap,
                before_capture=cap,
                after_capture=cap,
                target_dimensions=["visual_identity", "information_architecture"],
                owner_blind_vote={"preference": "C_OVER_A"},
            )
            self.assertEqual(leap_delta["verdict"], "LEAP")
            self.assertEqual(leap_delta["ux_metrics"]["status"], "PASS")
            self.assertEqual(leap_delta["owner_blind_vote"]["status"], "PASS")
            self.assertEqual(leap_delta["external_human_panel"]["status"], "UNVERIFIED")

            # Tier 2 panel rejects duplicate votes from same rater & empty dicts!
            with self.assertRaisesRegex(ValueError, "duplicate vote"):
                nb.aggregate_external_panel([
                    {"rater_id": "r1", "pair": "C_VS_A", "winner": "C"},
                    {"rater_id": "r1", "pair": "C_VS_A", "winner": "C"},
                ])
            with self.assertRaisesRegex(ValueError, "rater_id"):
                nb.aggregate_external_panel([{}])

            # Tier 2 panel aggregation: 8/10 C_VS_A and 7/10 C_VS_B -> PASS!
            panel_votes = (
                [{"rater_id": f"r{i}", "pair": "C_VS_A", "winner": "C" if i < 8 else "TIE"} for i in range(10)]
                + [{"rater_id": f"r{i}", "pair": "C_VS_B", "winner": "C" if i < 7 else "B"} for i in range(10)]
            )
            panel_delta = nb.compare_baselines(
                before,
                after_leap,
                before_capture=cap,
                after_capture=cap,
                target_dimensions=["visual_identity"],
                owner_blind_vote={"preference": "C_OVER_A"},
                external_votes=panel_votes,
            )
            self.assertEqual(panel_delta["external_human_panel"]["status"], "PASS")
            self.assertEqual(panel_delta["external_human_panel"]["c_vs_a"]["win_rate_pct"], 80.0)
            self.assertEqual(panel_delta["external_human_panel"]["c_vs_b"]["win_rate_pct"], 70.0)

    def test_blind_pack_anonymizes_labels_and_decodes_cleanly(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nestra-v018-blind-") as tmp:
            root = Path(tmp)
            p1 = root / "a.png"
            p2 = root / "c.png"
            p1.write_bytes(b"\x89PNG\r\n\x1a\n" + b"A" * 32)
            p2.write_bytes(b"\x89PNG\r\n\x1a\n" + b"C" * 32)
            res = nb.generate_blind_pack(
                title="Plan Review Comparison",
                variants=[
                    {"true_id": "A_v017", "frames": [{"label": "Light", "path": p1}]},
                    {"true_id": "C_v018", "frames": [{"label": "Light", "path": p2}]},
                ],
                out_dir=root / "pack",
                seed=42,
            )
            html_txt = Path(res["html_path"]).read_text(encoding="utf-8")
            self.assertNotIn("A_v017", html_txt)
            self.assertNotIn("C_v018", html_txt)
            self.assertIn("Option Alpha", html_txt)
            self.assertIn("Option Beta", html_txt)
            decoded = {nb.decode_blind_vote(opt, Path(res["key_path"])) for opt in res["options"]}
            self.assertEqual(decoded, {"A_v017", "C_v018"})
            self.assertEqual(nb.decode_blind_vote("TIE", Path(res["key_path"])), "TIE")

            # Symlink PNG MUST be rejected BEFORE .resolve()!
            sym = root / "link.png"
            sym.symlink_to(p1)
            with self.assertRaisesRegex(ValueError, "symlink"):
                nb.generate_blind_pack(
                    title="Symlink Test",
                    variants=[
                        {"true_id": "A", "frames": [{"label": "L", "path": sym}]},
                        {"true_id": "B", "frames": [{"label": "L", "path": p2}]},
                    ],
                    out_dir=root / "pack_sym",
                    seed=1,
                )

    def test_product_baseline_lens_and_runner_plan_hash_binding_and_digest(self) -> None:
        self.assertIn("product-baseline", ncom.CHALLENGE_LENSES)
        h1, h2, h3 = "a" * 64, "b" * 64, "c" * 64
        plan = {
            "schema_version": "0.6",
            "goal": "Upgrade Plan Review UX",
            "criteria": [{"id": "C1", "text": "ok", "check": [sys.executable, "-c", "print('ok')"]}],
            "milestones": [{"id": "M1", "title": "Slice", "task": "Build vertical slice", "covers": ["C1"], "risk": ["ui"], "profiles": ["product"]}],
            "limits": {"wall_s": 600, "sessions": 4, "retries": 1, "session_s": 120},
            "permissions": {"allowed_scope": ["worktree"], "allow_production_actions": False},
            "product_upgrade": {
                "baseline_id": "base-v017",
                "baseline_sha256": h1,
                "target_sha256": h2,
                "roadmap_sha256": h3,
                "chosen_direction_id": "dir-2",
                "initiative_ids": ["I1"],
            },
        }
        validated = nr.normalize_and_validate_plan(plan)
        self.assertEqual(validated["product_upgrade"]["target_sha256"], h2)

        # REPLAN must NOT alter product_upgrade hashes!
        approval = {
            "run_id": "prod-up",
            "branch": "feat/prod",
            "base_sha": "0" * 40,
            "worktree_path": "/tmp/nestra-prod-up",
            "plan_snapshot": validated,
            "criteria_sha256": nr._canonical_hash(validated["criteria"]),
            "limits_sha256": nr._canonical_hash(validated["limits"]),
            "permissions_sha256": nr._canonical_hash(validated["permissions"]),
        }
        updated, _, err = nr._validate_replan_proposal(
            proposal={"product_upgrade": {**validated["product_upgrade"], "target_sha256": "d" * 64}},
            approval=approval,
            current_milestones=validated["milestones"],
            done_ids=set(),
            replan_added_so_far=0,
        )
        self.assertIsNone(updated)
        self.assertIn("replan_forbidden", err or "")

        # Morning Digest renders Product Upgrade & Delta cleanly!
        entries = [
            {"seq": 1, "event": "APPROVED", "milestone": None, "attempt": 0, "elapsed_s": 0.0, "evidence": None},
            {"seq": 2, "event": "DONE", "milestone": "M1", "attempt": 1, "elapsed_s": 0.0, "evidence": {
                "product_delta": {"verdict": "LEAP", "reason": "Confirmed advancement", "blind_pack_html": "/tmp/blind_compare.html"},
                "profiles": ["product"], "routing_source": "explicit", "profile_results": {"product": "PASS"},
            }},
            {"seq": 3, "event": "COMPLETED", "milestone": None, "attempt": 0, "elapsed_s": 0.0, "evidence": None},
        ]
        digest = nr._morning_digest(approval, entries, [])
        self.assertEqual(digest["product_upgrade"]["baseline_id"], "base-v017")
        self.assertEqual(digest["product_delta"]["verdict"], "LEAP")
        md, html_doc = nr._render_digest(digest)
        self.assertIn("## Product Upgrade & Delta", md)
        self.assertIn("Delta LEAP", md)
        self.assertIn("Product Upgrade &amp; Delta", html_doc)

    def test_cross_stream_pipeline_and_installer_copies_v018_modules(self) -> None:
        import nestra_roadmap as nrm
        import nestra_ui as nui

        with tempfile.TemporaryDirectory(prefix="nestra-v018-e2e-") as tmp:
            root = Path(tmp)
            cap = _sample_capture(root)
            base = _sample_baseline(cap)
            base_sha = nb.canonical_sha256(base)
            target = nrm.validate_target({
                "schema_version": 1,
                "baseline_id": base["baseline_id"],
                "baseline_sha256": base_sha,
                "product_promise": "Decide mission plans in one glance",
                "primary_owner_decision": "Approve or request plan revision",
                "reference_patterns": [
                    {"name": "Decision summary header", "rationale": "Exposes scope and limits before details"},
                    {"name": "Collapsible milestone rail", "rationale": "Keeps primary CTA above the fold"},
                ],
                "visual_system": {
                    "hierarchy": "Decision card first, milestone breakdown below",
                    "typography": "High-contrast tabular limits and crisp titles",
                    "surfaces": "Layered editorial surfaces with calm accent",
                    "signature_motif": "Scope & Risk Verdict Banner",
                },
                "anti_patterns_banned": ["Permissions buried below milestones"],
                "preserve_strengths": base["strengths"],
                "simplified_core_flow": ["Open Plan Review", "Inspect Scope & Limits Banner", "Approve or Consult"],
                "direction_prototypes": [
                    {"id": "dir-editorial", "title": "Editorial Decision Brief", "structural_thesis": "Top scope summary + expandable milestones", "frame_sha256": "1" * 64, "journey_id": "plan_review"},
                    {"id": "dir-split", "title": "Tabbed Scope & Milestones", "structural_thesis": "Segmented Decision vs Details tabs", "frame_sha256": "2" * 64, "journey_id": "plan_review"},
                ],
                "chosen_direction_id": "dir-editorial",
                "chosen_rationale": "Zero extra tab switch while surfacing permissions immediately.",
            })
            roadmap = nrm.validate_roadmap({
                "schema_version": 1,
                "baseline_id": base["baseline_id"],
                "baseline_sha256": base_sha,
                "target_sha256": nb.canonical_sha256(target),
                "initiatives": [{
                    "id": "init-plan-review",
                    "wave": 1,
                    "title": "Restructure Plan Review around owner decision",
                    "finding_ids": ["F01"],
                    "target_principle": "Decision first",
                    "target_dimension_jumps": {"information_architecture": ["FUNCTIONAL_GENERIC", "CRAFT"]},
                    "affected_journeys": ["plan_review"],
                    "structural_change": "Reorder Plan Review layout to elevate permissions, limits, and primary approval CTA above collapsible milestones",
                    "expected_delta": "Zero scrolling required to verify scope and approve",
                    "acceptance_checks": ["Permissions & Approve CTA visible at scroll 0"],
                    "preserve": ["Face ID confirmation gate"],
                    "dependencies": [],
                    "effort": "M",
                    "risk": ["ui"],
                    "evidence_required": ["Light and Dark journey captures"],
                    "vertical_slice": True,
                }],
            }, baseline_finding_ids={"F01"})
            plan = nrm.compile_roadmap_to_plan(
                roadmap=roadmap, target=target, baseline=base, goal="Upgrade Plan Review UX",
                wave=1, default_check=[sys.executable, "-c", "print('ok')"],
            )
            validated_plan = nr.normalize_and_validate_plan(plan)
            self.assertEqual(validated_plan["product_upgrade"]["baseline_sha256"], base_sha)

            # CLI forwarding `nestra product validate-target`
            t_path = root / "target.json"
            t_path.write_text(json.dumps(target), encoding="utf-8")
            self.assertEqual(nui.main(["product", "validate-target", "--target", str(t_path)]), 0)

            # Installer copies BOTH v018 modules
            env = dict(os.environ, HOME=str(root / "home"))
            installer = Path(__file__).resolve().parents[1] / "install.sh"
            subprocess.run(["bash", str(installer), "--target", "codex"], env=env, check=True, capture_output=True)
            scripts_dir = root / "home" / ".codex" / "skills" / "nestra" / "scripts"
            self.assertTrue((scripts_dir / "nestra_baseline.py").is_file())
            self.assertTrue((scripts_dir / "nestra_roadmap.py").is_file())

            # _write_morning_digest automatically loads evidence/product_delta.json from state_dir!
            st_dir = root / "state"
            (st_dir / "evidence").mkdir(parents=True)
            (st_dir / "evidence" / "product_delta.json").write_text(
                json.dumps({"verdict": "LEAP", "reason": "Verified from disk", "blind_pack_html": "/tmp/pack.html"}),
                encoding="utf-8",
            )
            app_disk = {
                "run_id": "disk-delta",
                "branch": "feat/prod",
                "base_sha": "0" * 40,
                "worktree_path": str(root / "wt"),
                "plan_snapshot": validated_plan,
            }
            nr._write_morning_digest(st_dir, app_disk, [
                {"seq": 1, "event": "APPROVED", "milestone": None, "attempt": 0, "elapsed_s": 0.0, "evidence": None},
                {"seq": 2, "event": "COMPLETED", "milestone": None, "attempt": 0, "elapsed_s": 0.0, "evidence": None},
            ])
            disk_digest = json.loads((st_dir / "evidence" / "digest.json").read_text(encoding="utf-8"))
            self.assertEqual(disk_digest["product_delta"]["verdict"], "LEAP")
            self.assertIn("Verified from disk", (st_dir / "evidence" / "digest.md").read_text(encoding="utf-8"))

            # Malformed OR invalid-verdict evidence/product_delta.json MUST emit UNVERIFIED!
            for bad_payload in ("{broken json", json.dumps({"verdict": True}), json.dumps({"verdict": "INVALID"}), json.dumps({"verdict": "   "}), json.dumps({"verdict": " LEAP "})):
                (st_dir / "evidence" / "product_delta.json").write_text(bad_payload, encoding="utf-8")
                nr._write_morning_digest(st_dir, app_disk, [
                    {"seq": 1, "event": "APPROVED", "milestone": None, "attempt": 0, "elapsed_s": 0.0, "evidence": None},
                    {"seq": 2, "event": "COMPLETED", "milestone": None, "attempt": 0, "elapsed_s": 0.0, "evidence": None},
                ])
                bad_digest = json.loads((st_dir / "evidence" / "digest.json").read_text(encoding="utf-8"))
                self.assertEqual(bad_digest["product_delta"]["verdict"], "UNVERIFIED", bad_payload)


if __name__ == "__main__":
    unittest.main()
