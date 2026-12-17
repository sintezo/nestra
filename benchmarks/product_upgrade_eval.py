#!/usr/bin/env python3
"""Offline contract benchmark for product upgrades. No model or device is used."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "skill" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import nestra_baseline as baseline_mod
import nestra_roadmap as roadmap
import nestra_run as runner_mod


def digest(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")).hexdigest()


def example_documents(platform: str = "ios") -> dict:
    viewport = [1280, 800] if platform == "web" else [390, 844]
    capture = baseline_mod.validate_capture({
        "schema_version": 1,
        "baseline_id": "review-01",
        "subject": {"commit": "abc1234", "build_sha256": "1" * 64, "fixture_sha256": "2" * 64, "platform": platform},
        "journeys": [{"id": "review", "user_goal": "Approve plan", "variants": [
            {"theme": "light", "viewport": viewport, "text_scale": 1.0, "steps": [{"id": "s1", "frame_sha256": "a" * 64}]},
            {"theme": "dark", "viewport": viewport, "text_scale": 1.0, "steps": [{"id": "s1", "frame_sha256": "b" * 64}]},
        ]}],
    })
    baseline = baseline_mod.validate_baseline({
        "schema_version": 1,
        "baseline_id": "review-01",
        "capture_sha256": baseline_mod.canonical_sha256(capture),
        "dimensions": {
            d: {"tier": "FUNCTIONAL_GENERIC", "evidence_refs": ["review/light/s1"], "summary": f"Observed {d}", "counterevidence": "Checked dark"}
            for d in baseline_mod.DIMENSIONS
        },
        "findings": [
            {"id": "F1", "dimension": "ux_friction", "kind": "observation", "evidence_refs": ["review/light/s1"],
             "observation": "Decisions require switching tabs", "user_consequence": "Lost context",
             "counterevidence": "Keyboard shortcut exists", "verification": "Count tab switches"},
            {"id": "F2", "dimension": "information_architecture", "kind": "observation", "evidence_refs": ["review/dark/s1"],
             "observation": "History lacks context", "user_consequence": "Hard to audit prior decisions",
             "counterevidence": "Export exists", "verification": "Open history inline"},
        ],
        "strengths": ["Keyboard shortcuts"],
        "coverage_gaps": [],
    }, capture=capture)
    binding = {"schema_version": 1, "baseline_id": baseline["baseline_id"], "baseline_sha256": digest(baseline)}
    target = {
        **binding,
        "product_promise": "Review a request in context",
        "primary_owner_decision": "Approve or return for revision?",
        "reference_patterns": [
            {"name": "Inbox", "rationale": "Keep pending requests visible"},
            {"name": "Diff", "rationale": "Expose the consequences of approval"},
        ],
        "visual_system": {"hierarchy": "Decision first", "typography": "Tabular amounts",
                          "surfaces": "Two panes", "signature_motif": "Revision rail"},
        "anti_patterns_banned": ["Hidden approval action"], "preserve_strengths": ["Keyboard shortcuts"],
        "simplified_core_flow": ["Inspect request", "Decide"],
        "direction_prototypes": [
            {"id": "split", "title": "Side by side", "structural_thesis": "Queue beside detail",
             "frame_sha256": "a" * 64, "journey_id": "review"},
            {"id": "focus", "title": "Focus", "structural_thesis": "One full-screen decision at a time",
             "frame_sha256": "b" * 64, "journey_id": "review"},
        ],
        "chosen_direction_id": "split", "chosen_rationale": "The queue stays visible — fewer context switches.",
    }
    slice_one = {
        "id": "review", "wave": 1, "title": "Review in context", "finding_ids": ["F1"],
        "target_principle": "Keep context visible",
        "target_dimension_jumps": {"ux_friction": ["FUNCTIONAL_GENERIC", "COHESIVE"]},
        "affected_journeys": ["review"], "structural_change": "Merge queue and detail into a two-column layout",
        "expected_delta": "Approve without leaving the queue", "acceptance_checks": ["Approve from detail"],
        "preserve": ["Undo"], "dependencies": [], "effort": "M", "risk": [],
        "evidence_required": ["Before and after frames"], "vertical_slice": True,
    }
    rollout = {
        **slice_one, "id": "history", "wave": 2, "title": "Extend review to history", "finding_ids": ["F2"],
        "structural_change": "Add a history panel", "expected_delta": "See previous revisions inline",
        "acceptance_checks": ["Open a revision inline"], "dependencies": ["review"], "risk": ["api"],
        "vertical_slice": False,
    }
    plan_source = {**binding, "target_sha256": digest(target), "initiatives": [slice_one, rollout]}
    return {"baseline": baseline, "target": target, "roadmap": plan_source}


def example_v2_documents(platform: str = "web") -> dict:
    """Synthetic reference artifacts and platform-specific review journeys."""
    docs = example_documents(platform)
    web = platform == "web"
    baseline = docs["baseline"] = baseline_mod.validate_baseline({
        **docs["baseline"],
        "journey_structure": {
            "navigation": {"pattern": "top_nav" if web else "tab_bar", "entry_points": ["queue"]},
            "steps": ["overview", "inspect", "confirm", "decide"],
            "primary_object": {"kind": "form", "canvas_dominant": False},
            "visible_fields": {"primary": ["amount", "request"], "disclosed": ["history"]},
            "primary_actions": ["approve", "reject"],
        },
    })
    binding = {"baseline_id": baseline["baseline_id"], "baseline_sha256": digest(baseline)}
    alternative = "Previous and Next revision buttons with keyboard and screen reader support"
    research = docs["research"] = {
        **binding, "schema_version": 1,
        "references": [
            {"id": "inbox", "title": "Split inbox", "url": "https://inbox.example/review",
             "artifact_sha256": "c" * 64, "finding_ids": ["F1"],
             "grammar": {"hierarchy": "Pending first", "navigation": "Queue beside detail",
                         "interaction": "Select a row", "state_transition": "Advance after approval"},
             "adopt": "Keep queue position", "reject": "Auto-advance on accidental tap"},
            {"id": "diff", "title": "Revision viewer", "url": "https://diff.example/history",
             "artifact_sha256": "d" * 64, "finding_ids": ["F2"],
             "grammar": {"hierarchy": "Changed fields first", "navigation": "Inline revision rail",
                         "interaction": "Drag between versions", "state_transition": "Update changed fields"},
             "adopt": "Inline comparisons", "reject": "Drag-only controls"},
        ],
        "vision": {
            "product_thesis": "Compare changes where approval happens",
            "emotional_job": "Feel certain which revision will ship",
            "anti_costume_check": "Can the reviewer compare without opening another tab?",
            "sacred_cows_removed": [{"item": "History tab", "projection": "navigation",
                                     "reason": "Switching tabs loses the selected request"}],
            "bespoke_signature_object": {"name": "Revision rail", "object": "Selected revision pair",
                                         "gesture": "Drag to compare", "data_binding": "Request revision IDs",
                                         "accessible_alternative": alternative},
        },
    }
    target, source = docs["target"], docs["roadmap"]
    target.update(binding, schema_version=2, research_sha256=digest(research))
    if not web:
        target["direction_prototypes"][0].update(title="Queue drawer", structural_thesis="Keep the queue one tap away")
        target["visual_system"]["surfaces"] = "Review sheet and queue drawer"
        target["chosen_rationale"] = "Keep the selected revision in view when checking the queue."
        source["initiatives"][0]["structural_change"] = "Move the queue into a drawer beside the revision sheet"
    for proto in target["direction_prototypes"]:
        split = proto["id"] == "split"
        pattern = ("split_view" if web else "drawer") if split else "single_canvas"
        proto["journey_structure"] = {
            "navigation": {"pattern": pattern, "entry_points": ["history", "queue"]},
            "steps": ["compare", "decide"] if split else ["inspect", "decide"],
            "primary_object": {"kind": "comparison_seam" if split else "document", "canvas_dominant": True},
            "visible_fields": {"primary": ["amount", "history", "request"], "disclosed": []},
            "primary_actions": ["approve", "reject"] if split else ["approve", "inspect", "reject"],
        }
        proto["contrast_pairs"] = [
            {"role": "body", "theme": "light", "fg": "#222", "bg": "#FFF"},
            {"role": "body", "theme": "dark", "fg": "#EEE", "bg": "#111"},
        ]
        proto["accessible_alternative"] = alternative
        proto["buildability"] = {
            "data_source": "Request revision history",
            "implementation_mechanism": "CSS grid and range input" if web else "SwiftUI drawer and slider",
            "fallback_when_missing": "Show current revision with comparison disabled",
            "behavior_test": "Select a prior revision and verify the displayed amount changes",
        }
    source.update(binding, target_sha256=digest(target))
    source["initiatives"][0]["changed_projections"] = ["navigation", "primary_object", "steps"]
    source["initiatives"][1]["changed_projections"] = ["visible_fields"]
    return docs


def v2_checks() -> dict:
    checks = {}
    docs = example_v2_documents("web")
    for platform, fixture in (("web", docs), ("ios", example_v2_documents("ios"))):
        plan = roadmap.compile_roadmap_to_plan(**fixture, goal="Compare revisions",
                                              default_check=["python3", "-m", "unittest"])
        checks[f"v2_{platform}_compiled"] = all(
            plan["product_upgrade"].get(f"{key}_sha256") == digest(doc) for key, doc in fixture.items()
        )

    baseline, research, target = docs["baseline"], docs["research"], docs["target"]
    first, second = target["direction_prototypes"]
    structure = first["journey_structure"]

    # Validate mutations directly so stale downstream hashes cannot count as gate failures.
    def bad_direction(**changes):
        edited = dict(target, direction_prototypes=[first, {**second, **changes}])
        return rejected(lambda: roadmap.validate_target(edited, baseline=baseline, research=research))

    checks["color_only_skin_rejected"] = bad_direction(journey_structure=baseline["journey_structure"],
                                                       accent_color="#FF0")
    renamed = [dict(id=f"new-{i}", role=role) for i, role in enumerate(structure["steps"])]
    checks["renamed_step_ids_rejected"] = bad_direction(journey_structure=dict(structure, steps=renamed))
    checks["reordered_sets_rejected"] = bad_direction(journey_structure=dict(
        structure, primary_actions=structure["primary_actions"][::-1],
        navigation=dict(structure["navigation"], entry_points=structure["navigation"]["entry_points"][::-1]),
        visible_fields=dict(structure["visible_fields"], primary=structure["visible_fields"]["primary"][::-1]),
    ))
    removal = dict(research["vision"]["sacred_cows_removed"][0], projection="primary_actions")
    fake = dict(research, vision=dict(research["vision"], sacred_cows_removed=[removal]))
    checks["fake_removal_rejected"] = rejected(lambda: roadmap.validate_target(
        dict(target, research_sha256=digest(fake)), baseline=baseline, research=fake))
    checks["tampered_research_sha_rejected"] = rejected(lambda: roadmap.validate_target(
        dict(target, research_sha256="0" * 64), baseline=baseline, research=research))
    light, dark = second["contrast_pairs"]
    checks["low_contrast_rejected"] = bad_direction(contrast_pairs=[dict(light, fg="#BBB"), dark])
    checks["missing_drag_alternative_rejected"] = bad_direction(accessible_alternative="")
    docs["roadmap"]["initiatives"][0]["structural_change"] = "Zmień wyłącznie kolor tego samego formularza"
    checks["polish_cosmetic_only_rejected"] = rejected(lambda: roadmap.compile_roadmap_to_plan(
        **docs, goal="Compare revisions", default_check=["python3", "-m", "unittest"]))
    return checks


def rejected(func, error=ValueError) -> bool:
    try:
        func()
    except error:
        return True
    return False


def calibration_probe() -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "probe.jsonl"
        verdicts = ["LEAP", "TIE_NO_LEAP", "REGRESSION", "UNVERIFIED", "LEAP"]
        log.write_text("".join(json.dumps({"delta_verdict": v}) + "\n" for v in verdicts), encoding="utf-8")
        proc = subprocess.run([sys.executable, str(SCRIPT_DIR / "calibrate.py"), "--log-file", str(log), "--json"],
                              capture_output=True, text=True, timeout=10)
        if proc.returncode:
            return False
        stats = json.loads(proc.stdout).get("product_upgrades", {})
        return (stats.get("runs") == 5 and stats.get("evaluated_runs") == 4 and stats.get("leap_rate_pct") == 50.0
                and stats.get("tie_count") == stats.get("regression_count") == 1
                and stats.get("verdict_counts") == {"LEAP": 2, "UNVERIFIED": 1, "TIE_NO_LEAP": 1, "REGRESSION": 1})


def evaluate() -> dict:
    docs = example_documents()
    target, source = docs["target"], docs["roadmap"]
    first, second = target["direction_prototypes"]
    core, rollout = source["initiatives"]

    def bad_prototypes(*prototypes):
        return rejected(lambda: roadmap.validate_target(dict(target, direction_prototypes=list(prototypes))))

    def bad_map(*items):
        return rejected(lambda: roadmap.validate_roadmap(dict(source, initiatives=list(items))))

    def compile_plan(**changes):
        return roadmap.compile_roadmap_to_plan(**{**docs, **changes}, goal="Improve review", wave=2,
                                              default_check=["python3", "-m", "unittest"])

    compiled = compile_plan()
    runner_accepted = runner_mod.normalize_and_validate_plan(compiled)["product_upgrade"] == compiled["product_upgrade"]

    # Stream A + B baseline/delta contract checks
    cap_incomplete = baseline_mod.validate_capture({
        "schema_version": 1,
        "baseline_id": "review-01",
        "subject": {"commit": "abc1234", "build_sha256": "1" * 64, "fixture_sha256": "2" * 64, "platform": "ios"},
        "journeys": [{"id": "review", "user_goal": "Approve plan", "variants": [{
            "theme": "light", "viewport": [390, 844], "text_scale": 1.0,
            "steps": [{"id": "s1", "frame_sha256": "a" * 64}],
        }]}],
    })
    cap_complete = baseline_mod.validate_capture({
        "schema_version": 1,
        "baseline_id": "review-01",
        "subject": cap_incomplete["subject"],
        "journeys": [{"id": "review", "user_goal": "Approve plan", "variants": [
            {"theme": "light", "viewport": [390, 844], "text_scale": 1.0, "steps": [{"id": "s1", "frame_sha256": "a" * 64}]},
            {"theme": "dark", "viewport": [390, 844], "text_scale": 1.0, "steps": [{"id": "s1", "frame_sha256": "b" * 64}]},
        ]}],
    })
    b_before = baseline_mod.validate_baseline({
        "schema_version": 1, "baseline_id": "review-01", "capture_sha256": baseline_mod.canonical_sha256(cap_complete),
        "dimensions": {d: {"tier": "FUNCTIONAL_GENERIC", "evidence_refs": ["review/light/s1"], "summary": "ok"} for d in baseline_mod.DIMENSIONS},
        "findings": [], "strengths": ["Clear layout"], "coverage_gaps": [],
    }, capture=cap_complete)
    b_reg = baseline_mod.validate_baseline({
        **b_before,
        "dimensions": {**b_before["dimensions"], "theme_polish": {"tier": "BROKEN", "evidence_refs": ["review/dark/s1"], "summary": "contrast regression"}},
    }, capture=cap_complete)
    d_tie = baseline_mod.compare_baselines(
        b_before, b_before, before_capture=cap_complete, after_capture=cap_complete,
        target_dimensions=["ux_friction"], owner_blind_vote={"preference": "C_OVER_A"},
    )
    d_reg = baseline_mod.compare_baselines(b_before, b_reg, before_capture=cap_complete, after_capture=cap_complete, target_dimensions=["ux_friction"])
    b_adv = baseline_mod.validate_baseline({
        **b_before,
        "dimensions": {**b_before["dimensions"], "ux_friction": {"tier": "COHESIVE", "evidence_refs": ["review/light/s1"], "summary": "improved"}},
    }, capture=cap_complete)
    d_no_owner = baseline_mod.compare_baselines(b_before, b_adv, before_capture=cap_complete, after_capture=cap_complete, target_dimensions=["ux_friction"])
    d_no_caps = baseline_mod.compare_baselines(b_before, b_adv, target_dimensions=["ux_friction"], owner_blind_vote={"preference": "C_OVER_A"})
    d_leap = baseline_mod.compare_baselines(
        b_before, b_adv, before_capture=cap_complete, after_capture=cap_complete,
        target_dimensions=["ux_friction"], owner_blind_vote={"preference": "C_OVER_A"},
    )

    checks = {
        "two_prototypes_required": bad_prototypes(first),
        "duplicate_frame_rejected": bad_prototypes(first, dict(second, frame_sha256=first["frame_sha256"])),
        "cosmetic_patch_rejected": bad_map(dict(core, structural_change="Swap palette and border-radius"), rollout),
        "vertical_slice_required": bad_map(dict(core, vertical_slice=False), rollout),
        "cycle_rejected": bad_map(dict(core, dependencies=["history"]), dict(rollout, wave=1)),
        "partner_unavailable": rejected(lambda: roadmap.require_partner_synthesis(False), roadmap.PartnerUnavailableError),
        "hash_chain_bound": compiled["product_upgrade"] == {
            "baseline_id": "review-01", "baseline_sha256": digest(docs["baseline"]),
            "target_sha256": digest(target), "roadmap_sha256": digest(source),
            "chosen_direction_id": "split", "initiative_ids": ["review", "history"],
        },
        "runner_accepts_compiled_plan": runner_accepted,
        "capture_missing_theme_unverified": cap_incomplete["status"] == "UNVERIFIED",
        "delta_tie_and_regression_blocked": (
            d_tie["verdict"] == "TIE_NO_LEAP"
            and d_reg["verdict"] == "REGRESSION"
            and d_no_owner["verdict"] == "UNVERIFIED"
            and d_no_caps["verdict"] == "UNVERIFIED"
            and d_leap["verdict"] == "LEAP"
            and d_leap["external_human_panel"]["status"] == "UNVERIFIED"
        ),
        "tampered_baseline_rejected": rejected(lambda: compile_plan(baseline=dict(docs["baseline"], strengths=["Altered"]))),
        "tampered_target_rejected": rejected(lambda: compile_plan(target=dict(target, product_promise="Altered"))),
        "calibration_round_trip": calibration_probe(),
        **v2_checks(),
    }
    return {"checks": checks, "overall_ok": all(checks.values())}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = evaluate()
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for name, passed in result["checks"].items():
            print(f"{'PASS' if passed else 'FAIL'}  {name}")
        print(f"Product upgrade contracts: {sum(result['checks'].values())}/{len(result['checks'])} passed")
    return 0 if result["overall_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
