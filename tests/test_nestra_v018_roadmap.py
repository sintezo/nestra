"""Contract tests for target selection, rollout, plan provenance and calibration."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = ROOT / "skill" / "scripts"
BENCHMARK = ROOT / "benchmarks" / "product_upgrade_eval.py"
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(BENCHMARK.parent))

import calibrate
import nestra_roadmap as rm
from nestra_run import normalize_and_validate_plan
from product_upgrade_eval import digest, example_documents, example_v2_documents


class Documents(unittest.TestCase):
    def setUp(self):
        self.docs = example_documents()
        self.target = self.docs["target"]
        self.baseline = self.docs["baseline"]
        self.roadmap = self.docs["roadmap"]
        self.core, self.rollout = self.roadmap["initiatives"]

    def compile(self, **kw):
        return rm.compile_roadmap_to_plan(**{
            **self.docs, "goal": "Review in context", "default_check": ["python3", "-m", "unittest"], **kw,
        })


class TargetTests(Documents):
    def test_valid_target_is_preserved_and_every_field_required(self):
        original = copy.deepcopy(self.target)
        self.assertEqual(rm.validate_target(self.target), original)
        for obj in (self.target, self.target["reference_patterns"][0], self.target["visual_system"],
                    self.target["direction_prototypes"][0]):
            for key in list(obj):
                with self.subTest(key=key):
                    before = obj.pop(key)
                    with self.assertRaises(ValueError):
                        rm.validate_target(self.target)
                    obj[key] = before

    def test_target_rejects_malformed_values(self):
        for key, bad in [
            ("schema_version", True), ("schema_version", 1.0), ("baseline_id", " "),
            ("baseline_sha256", "z" * 64), ("reference_patterns", [{"name": "a", "rationale": "b"}]),
            ("reference_patterns", [{}, None]), ("visual_system", []), ("anti_patterns_banned", []),
            ("preserve_strengths", None), ("simplified_core_flow", ["\t"]), ("chosen_direction_id", "missing"),
            ("direction_prototypes", self.target["direction_prototypes"][:1]), ("chosen_rationale", 7),
        ]:
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                rm.validate_target({**self.target, key: bad})

    def test_prototype_identity_frame_and_thesis_are_distinct(self):
        first, second = self.target["direction_prototypes"]
        for key, value in (("id", first["id"]), ("frame_sha256", first["frame_sha256"].upper()),
                           ("frame_sha256", "f" * 63), ("structural_thesis", "  QUEUE   beside Detail ")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                rm.validate_target(dict(self.target, direction_prototypes=[first, {**second, key: value}]))

    def test_partner_required_without_truthy_fallback(self):
        self.assertIsNone(rm.require_partner_synthesis(True))
        for value in (False, None, "false", 1):
            with self.subTest(value=value), self.assertRaisesRegex(rm.PartnerUnavailableError, "quota"):
                rm.require_partner_synthesis(value, reason="quota")


class RoadmapTests(Documents):
    def test_all_fields_required_even_optional_length_lists(self):
        self.assertEqual(rm.validate_roadmap(self.roadmap), self.roadmap)
        for obj in (self.roadmap, self.core):
            for key in list(obj):
                with self.subTest(key=key):
                    value = obj.pop(key)
                    with self.assertRaises(ValueError):
                        rm.validate_roadmap(self.roadmap)
                    obj[key] = value

    def test_types_and_cardinalities(self):
        for field, value in [("schema_version", "1"), ("initiatives", []), ("initiatives", [None]),
                             ("target_sha256", "oops"), ("baseline_sha256", False)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                rm.validate_roadmap({**self.roadmap, field: value})
        for key, bad in [
            ("wave", True), ("wave", 1.0), ("wave", 0), ("wave", 4), ("effort", "XL"),
            ("finding_ids", []), ("target_principle", 1), ("vertical_slice", 1),
            ("affected_journeys", []), ("structural_change", " "), ("expected_delta", []),
            ("acceptance_checks", []), ("acceptance_checks", [None]), ("preserve", "Undo"),
            ("dependencies", [{}]), ("risk", [2]), ("evidence_required", []), ("id", "history"),
        ]:
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                rm.validate_roadmap(dict(self.roadmap, initiatives=[{**self.core, key: bad}, self.rollout]))

    def test_strictly_upward_dimension_jumps(self):
        self.core["target_dimension_jumps"] = {key: ["BROKEN", "CRAFT"] for key in rm.DIMENSIONS}
        rm.validate_roadmap(self.roadmap)
        for jumps in (None, {}, {"fake": ["BROKEN", "CRAFT"]}, {"ux_friction": ["BROKEN"]},
                      {"ux_friction": ["CRAFT", "COHESIVE"]}, {"ux_friction": ["GOOD", "CRAFT"]},
                      {"ux_friction": ["BROKEN", "BROKEN"]}, {"ux_friction": "CRAFT"}):
            self.core["target_dimension_jumps"] = jumps
            with self.subTest(jumps=jumps), self.assertRaises(ValueError):
                rm.validate_roadmap(self.roadmap)

    def test_baseline_finding_binding(self):
        rm.validate_roadmap(self.roadmap, baseline_finding_ids={"F1", "F2"})
        for ids in (set(), {"F1"}):
            with self.subTest(ids=ids), self.assertRaisesRegex(ValueError, "finding_ids"):
                rm.validate_roadmap(self.roadmap, baseline_finding_ids=ids)
        self.rollout["finding_ids"] = ["F2", "invented"]
        with self.assertRaisesRegex(ValueError, "invented"):
            self.compile(wave=1)

    def test_wave_one_required_even_if_later_slice_exists(self):
        self.core["vertical_slice"] = False
        self.rollout["vertical_slice"] = True
        with self.assertRaisesRegex(ValueError, "vertical_slice"):
            rm.validate_roadmap(self.roadmap)

    def test_unknown_later_and_cyclic_dependencies(self):
        for dep, reason in (("review", "cycle"), ("history", "later wave"), ("missing", "missing")):
            self.core["dependencies"] = [dep]
            with self.subTest(dep=dep), self.assertRaisesRegex(ValueError, reason):
                rm.validate_roadmap(self.roadmap)
        self.core["dependencies"] = ["history"]
        self.rollout["wave"] = 1
        with self.assertRaisesRegex(ValueError, "cycle"):
            rm.validate_roadmap(self.roadmap)

    def test_cosmetic_vs_structural(self):
        for change in (
            "Swap colour palette", "Only border-radius", "More padding", "Adjust margins",
            "Adjust font-size", "Change shadow", "New icon-tint", "Recolor the layout",
            "Change navigation icon tint from red to blue", "Add padding to the decision panel",
            "Refresh colors without changing layout or navigation", "Change palette, keep hierarchy unchanged",
        ):
            with self.subTest(change=change):
                self.assertTrue(rm.is_cosmetic_only_change(change))
                self.core["structural_change"] = change
                with self.assertRaisesRegex(ValueError, "cosmetic"):
                    rm.validate_roadmap(self.roadmap)
        for change in (
            "Combine two forms into one", "Restructure navigation and adjust padding",
            "Switch palette and simplify the checkout flow", "Add an empty state with a shadow",
            "Reorder the decision hierarchy, then update typography", "Merge steps and change icon tint",
        ):
            with self.subTest(change=change):
                self.assertFalse(rm.is_cosmetic_only_change(change))
                self.core["structural_change"] = change
                rm.validate_roadmap(self.roadmap)

    def test_cosmetic_gate_applies_to_all_first_wave_and_later_slices(self):
        self.rollout["structural_change"] = "Change the palette"
        rm.validate_roadmap(self.roadmap)
        for wave, vertical in ((1, False), (2, True), (3, True)):
            self.rollout.update(wave=wave, vertical_slice=vertical)
            with self.subTest(wave=wave), self.assertRaisesRegex(ValueError, "cosmetic"):
                rm.validate_roadmap(self.roadmap)


class PlanTests(Documents):
    def test_plan_provenance_coverage_profiles_and_permissions(self):
        self.core["acceptance_checks"].append("Undo works")
        before = copy.deepcopy(self.docs)
        plan = self.compile(limits={"sessions": 3}, permissions={"allowed_scope": ["web/"]})
        self.assertEqual(self.docs, before)
        normalized = normalize_and_validate_plan(plan)
        self.assertEqual(normalized["schema_version"], "0.6")
        self.assertEqual(normalized["permissions"]["allowed_scope"], ["web/"])
        self.assertEqual(normalized["limits"]["sessions"], 3)
        core, rollout = normalized["milestones"]
        self.assertEqual(core["profiles"], ["product"])
        self.assertEqual(rollout["profiles"], ["engineering", "product"])
        self.assertEqual(rollout["risk"], ["api", "ui", "ux-journey"])
        self.assertIn(self.core["structural_change"], core["task"])
        self.assertIn("Keyboard shortcuts", core["task"])
        self.assertIn("Undo", core["task"])
        self.assertEqual(core["covers"] + rollout["covers"], [c["id"] for c in normalized["criteria"]])
        self.assertEqual(len(core["covers"]), 2)
        for c in normalized["criteria"]:
            self.assertEqual(c["check"], ["python3", "-m", "unittest"])
        self.assertEqual(plan["product_upgrade"], {
            "baseline_id": "review-01", "baseline_sha256": digest(self.baseline),
            "target_sha256": digest(self.target), "roadmap_sha256": digest(self.roadmap),
            "chosen_direction_id": "split", "initiative_ids": ["review", "history"],
        })

    def test_each_hash_link_and_identity(self):
        for key, value, reason in [
            ("baseline", dict(self.baseline, strengths=["altered"]), "baseline_sha256"),
            ("baseline", {}, "schema_version"),
            ("target", dict(self.target, chosen_rationale="altered"), "target_sha256"),
            ("target", dict(self.target, baseline_sha256="0" * 64), "baseline_sha256"),
            ("target", dict(self.target, baseline_sha256=digest(self.baseline).upper()), "baseline_sha256"),
            ("roadmap", dict(self.roadmap, target_sha256="0" * 64), "target_sha256"),
            ("roadmap", dict(self.roadmap, target_sha256=digest(self.target).upper()), "target_sha256"),
            ("roadmap", dict(self.roadmap, baseline_sha256="0" * 64), "baseline_sha256"),
            ("roadmap", dict(self.roadmap, baseline_id="different"), "baseline_id"),
        ]:
            with self.subTest(key=key, reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.compile(**{key: value})

    def test_dependency_closure_sorted_across_scrambled_input(self):
        last = dict(self.rollout, id="final", wave=3, dependencies=["history", "review"])
        other = dict(self.rollout, id="other", wave=2)
        self.roadmap["initiatives"] = [last, self.rollout, other, self.core]
        for selection in ({"wave": 3}, {"initiative_ids": ["final"]}, {"initiative_ids": ["final", "history"]}):
            with self.subTest(selection=selection):
                plan = self.compile(**selection)
                self.assertEqual(plan["product_upgrade"]["initiative_ids"], ["review", "history", "final"])
                self.assertEqual(plan["product_upgrade"]["roadmap_sha256"], digest(self.roadmap))
        self.assertEqual(self.compile(wave=1)["product_upgrade"]["initiative_ids"], ["review"])
        self.rollout["wave"] = 1
        self.assertEqual(self.compile(wave=1)["product_upgrade"]["initiative_ids"], ["review", "history"])

    def test_selection_and_runner_contract_reject_invalid_requests(self):
        for options in ({"wave": True}, {"wave": 3}, {"wave": 4}, {"initiative_ids": ["absent"]},
                        {"initiative_ids": []}, {"wave": 1, "initiative_ids": ["history"]},
                        {"goal": ""}, {"default_check": []}, {"default_check": "shell"},
                        {"limits": {"sessions": 0}}, {"permissions": {"allow_production_actions": True}}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.compile(**options)

    def test_idea_hive_export_contains_only_small_candidate_fields(self):
        self.core["evidence_required"] = ["pixels" * 5000]
        self.core["title"] = "A" * 3000
        self.core["expected_delta"] = "B" * 3000
        ideas = rm.export_initiatives_to_idea_hive_payload(self.roadmap)
        self.assertEqual(len(ideas), 2)
        for item, idea in zip(self.roadmap["initiatives"], ideas):
            self.assertEqual(set(idea), {"text", "why", "candidate_version", "candidate_note"})
            self.assertEqual(idea["candidate_version"], "v0.18.0")
            self.assertIn(item["id"], idea["candidate_note"])
            self.assertIn(self.roadmap["baseline_id"], idea["candidate_note"])
            self.assertNotIn("pixels", json.dumps(idea))
            self.assertLessEqual(max(map(len, idea.values())), 1024)
        self.assertEqual(rm.export_initiatives_to_idea_hive_payload(self.roadmap, version="next")[0]["candidate_version"], "next")


class VisionTests(Documents):
    def setUp(self):
        self.docs = example_v2_documents()
        self.target, self.research = self.docs["target"], self.docs["research"]
        self.baseline, self.roadmap = self.docs["baseline"], self.docs["roadmap"]
        self.chosen, self.other = self.target["direction_prototypes"]
        self.refs = self.research["references"]
        self.vision = self.research["vision"]

    def validate(self):
        return rm.validate_target(self.target, baseline=self.baseline, research=self.research)

    def test_research_normalization_and_hash_binding(self):
        canonical = copy.deepcopy(self.research)
        self.refs[0].update(title=" Split inbox ", artifact_sha256="C" * 64)
        self.vision["product_thesis"] += " "
        before = copy.deepcopy(self.docs)
        normalized = rm.validate_research(self.research, baseline=self.baseline)
        self.assertEqual(normalized, canonical)
        self.assertEqual(rm.validate_research(normalized), normalized)
        self.assertEqual(self.compile()["product_upgrade"]["research_sha256"], digest(canonical))
        self.assertEqual(self.docs, before)

    def test_research_requires_every_field_and_valid_vision(self):
        for obj in (self.research, self.refs[0], self.refs[0]["grammar"], self.vision,
                    self.vision["sacred_cows_removed"][0], self.vision["bespoke_signature_object"]):
            for key, value in list(obj.items()):
                with self.subTest(key=key):
                    del obj[key]
                    with self.assertRaises(ValueError):
                        rm.validate_research(self.research)
                    obj[key] = value
        for obj, key, bad in [
            (self.research, "schema_version", True), (self.research, "schema_version", 2),
            (self.research, "baseline_sha256", "A" * 64), (self.research, "references", self.refs[:1]),
            (self.refs[0], "finding_ids", []), (self.refs[0], "finding_ids", [" "]),
            (self.refs[0]["grammar"], "interaction", 42), (self.refs[0], "reject", " "),
            (self.vision, "sacred_cows_removed", []), (self.vision, "emotional_job", " "),
            (self.vision["sacred_cows_removed"][0], "projection", "palette"),
            (self.vision["bespoke_signature_object"], "accessible_alternative", ""),
        ]:
            with self.subTest(key=key, bad=bad):
                original, obj[key] = obj[key], bad
                with self.assertRaises(ValueError):
                    rm.validate_research(self.research)
                obj[key] = original

    def test_references_require_distinct_artifacts_hosts_and_ids(self):
        first, second = self.refs
        for key, bad in [
            ("id", first["id"]), ("id", " space"), ("id", "space "),
            ("artifact_sha256", first["artifact_sha256"].upper()), ("artifact_sha256", "x" * 64),
            ("url", "http://INBOX.example.:8080/other"), ("url", "https://diff.example@inbox.example/"),
            ("url", "ftp://diff.example"), ("url", "https:///empty"), ("url", "https://."),
            ("url", "https://bad host/path"), ("url", "http://[invalid"), ("url", "https://diff.example:bad"),
        ]:
            edited = dict(self.research, references=[first, dict(second, **{key: bad})])
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                rm.validate_research(edited)
        third = dict(first, id="preview", artifact_sha256="e" * 64)
        rm.validate_research(dict(self.research, references=[first, second, third]))

    def test_research_checks_baseline_identity_and_all_findings(self):
        for key, bad in (("baseline_id", "other"), ("baseline_sha256", "0" * 64)):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                rm.validate_research({**self.research, key: bad}, baseline=self.baseline)
        self.refs[1]["finding_ids"].append("missing")
        rm.validate_research(self.research)
        with self.assertRaisesRegex(ValueError, "finding_ids"):
            rm.validate_research(self.research, baseline=self.baseline)

    def test_v2_requires_bound_sources_and_all_target_fields(self):
        self.assertEqual(self.validate(), self.target)
        for args in ({}, {"research": self.research}, {"baseline": self.baseline}):
            with self.subTest(args=list(args)), self.assertRaisesRegex(ValueError, "baseline and research"):
                rm.validate_target(self.target, **args)
        for obj in (self.target, self.other, self.other["buildability"]):
            for key, value in list(obj.items()):
                with self.subTest(key=key):
                    del obj[key]
                    with self.assertRaises(ValueError):
                        self.validate()
                    obj[key] = value
        del self.baseline["journey_structure"]
        with self.assertRaisesRegex(ValueError, "journey_structure"):
            self.validate()

    def test_each_direction_needs_two_changes_and_a_top_three_change(self):
        base = self.baseline["journey_structure"]
        new = self.other["journey_structure"]
        for keys in ((), ("navigation",), ("visible_fields", "primary_actions")):
            self.other["journey_structure"] = {**base, **{k: new[k] for k in keys}}
            with self.subTest(keys=keys), self.assertRaisesRegex(ValueError, "two projections"):
                self.validate()
        self.other["journey_structure"] = dict(base, steps=new["steps"], primary_actions=new["primary_actions"])
        self.validate()

    def test_fingerprints_compare_nonadjacent_directions_after_normalization(self):
        clone = copy.deepcopy(self.chosen)
        clone.update(id="clone", structural_thesis="Different title", frame_sha256="f" * 64)
        self.target["direction_prototypes"].append(clone)
        structure = clone["journey_structure"]
        structure["steps"] = [{"role": role, "id": str(i)} for i, role in enumerate(structure["steps"])]
        structure["visible_fields"]["primary"].reverse()
        structure["primary_actions"].reverse()
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            self.validate()

    def test_every_removal_must_match_chosen_direction(self):
        self.vision["sacred_cows_removed"].append(
            {"item": "Fixed actions", "projection": "primary_actions", "reason": "Allow inspection"})
        self.target["research_sha256"] = digest(self.research)
        with self.assertRaisesRegex(ValueError, "sacred_cows_removed.*primary_actions"):
            self.validate()
        self.target["chosen_direction_id"] = self.other["id"]
        self.validate()

    def test_accessibility_and_buildability_even_on_unchosen_prototype(self):
        for obj, key, bad, error in [
            (self.other, "contrast_pairs", self.other["contrast_pairs"][:1], "dark"),
            (self.other["contrast_pairs"][1], "fg", "#222", "WCAG"),
            (self.other, "accessible_alternative", " ", "accessible_alternative"),
            *((self.other["buildability"], key, "", key) for key in self.other["buildability"]),
        ]:
            with self.subTest(key=key):
                original, obj[key] = obj[key], bad
                with self.assertRaisesRegex(ValueError, error):
                    self.validate()
                obj[key] = original

    def test_every_initiative_bound_to_chosen_changes_before_selection(self):
        args = dict(target=self.target, baseline=self.baseline, research=self.research)
        self.assertEqual(rm.validate_roadmap(self.roadmap, **args), self.roadmap)
        rollout = self.roadmap["initiatives"][1]
        for claims in (None, [], [" "], ["palette"], ["steps", "primary_actions"]):
            if claims is None:
                del rollout["changed_projections"]
            else:
                rollout["changed_projections"] = claims
            with self.subTest(claims=claims):
                with self.assertRaisesRegex(ValueError, "changed_projections"):
                    rm.validate_roadmap(self.roadmap, **args)
                with self.assertRaisesRegex(ValueError, "changed_projections"):
                    self.compile(wave=1)

    def test_polish_cosmetic_and_structural_clauses(self):
        for change in (
            "Zmień wyłącznie kolor tego samego formularza", "Zmień barwę ikony nawigacji",
            "Podmień paletę bez zmiany układu", "Zmień czcionkę", "Dodaj obramowanie",
            "Dodaj cień", "Więcej cieni", "Zaokrąglij rogi", "Zwiększ odstępy",
            "Popraw marginesy", "Nowe tło", "Zmiana tła", "Przemalowanie panelu",
            "Kosmetyczna poprawka", "Zmień motyw, nie zmieniaj nawigacji",
        ):
            with self.subTest(change=change):
                self.assertTrue(rm.is_cosmetic_only_change(change))
        for change in ("Połącz dwa formularze i zmień kolor", "Nowa paleta oraz uproszczenie nawigacji",
                       "Usuń krok potwierdzenia, popraw odstępy", "Przebuduj układ i dodaj cień"):
            with self.subTest(change=change):
                self.assertFalse(rm.is_cosmetic_only_change(change))

    def test_compiler_checks_each_link_and_retains_v1_optional_research(self):
        for key, value, reason in [
            ("research", None, "research"), ("baseline", dict(self.baseline, strengths=[]), "baseline_sha256"),
            ("research", dict(self.research, baseline_id="other"), "baseline_id"),
            ("research", dict(self.research, vision=dict(self.vision, product_thesis="Other")), "research_sha256"),
            ("target", dict(self.target, research_sha256="0" * 64), "research_sha256"),
            ("target", dict(self.target, baseline_id="other"), "baseline_id"),
            ("target", dict(self.target, product_promise="Other"), "target_sha256"),
            ("roadmap", dict(self.roadmap, baseline_sha256="0" * 64), "baseline_sha256"),
        ]:
            with self.subTest(key=key, reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.compile(**{key: value})
        legacy = example_documents()
        self.assertNotIn("research_sha256", self.compile(**legacy, research=None)["product_upgrade"])
        research = dict(self.research, baseline_sha256=digest(legacy["baseline"]))
        self.assertEqual(self.compile(**legacy, research=research)["product_upgrade"]["research_sha256"], digest(research))

    def test_cli_research_to_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            def cli(*args, expected=0):
                result = subprocess.run([sys.executable, str(SCRIPT_DIR / "nestra_roadmap.py"), *args],
                                        cwd=tmp, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                return json.loads(result.stdout) if not expected else result.stderr

            for key, doc in self.docs.items():
                Path(tmp, key).write_text(json.dumps(doc), encoding="utf-8")
            inputs = ["--research", "research"]
            self.assertEqual(cli("validate-research", *inputs, "--json"), self.research)
            inputs += ["--baseline", "baseline"]
            self.assertEqual(cli("validate-research", *inputs, "--json"), self.research)
            inputs += ["--target", "target"]
            self.assertEqual(cli("validate-target", *inputs, "--json"), self.target)
            inputs += ["--roadmap", "roadmap"]
            self.assertEqual(cli("validate-roadmap", *inputs, "--json"), self.roadmap)
            inputs += ["--goal", "Review in context", "--default-check", '["python3","-m","unittest"]']
            self.assertIn("legacy downgrade", cli("compile-plan", *inputs, expected=2))
            inputs.append("--legacy")
            self.assertEqual(cli("compile-plan", *inputs), self.compile())
            self.assertIn("research", cli("compile-plan", *inputs[2:], expected=2))
            self.refs[0]["adopt"] = "Altered"
            Path(tmp, "research").write_text(json.dumps(self.research), encoding="utf-8")
            self.assertIn("research_sha256", cli("compile-plan", *inputs, expected=2))


class UpgradeCalibrationTests(unittest.TestCase):
    def test_evaluated_denominator_owner_preferences_and_report(self):
        rows = [{"delta_verdict": v, "owner_blind_preference": p} for v, p in [
            ("LEAP", "C_OVER_A"), ("LEAP", "C_OVER_B"), ("TIE_NO_LEAP", "TIE"),
            ("REGRESSION", "BEFORE_PREFERRED"), ("UNVERIFIED", "unknown"), ("TIE_NO_LEAP", None),
        ]]
        summary = calibrate.build_summary(rows + [{}, {"delta_verdict": ["bogus"]}], 0)
        self.assertEqual(summary["product_upgrades"], {
            "runs": 6, "evaluated_runs": 5, "leap_rate_pct": 40.0, "tie_count": 2, "regression_count": 1,
            "verdict_counts": {"LEAP": 2, "REGRESSION": 1, "UNVERIFIED": 1, "TIE_NO_LEAP": 2},
            "owner_blind_wins": 2, "owner_blind_total": 4,
        })
        report = calibrate.format_report(summary, Path("log"))
        self.assertIn("LEAP: 2/5 evaluated (40.0%)", report)
        self.assertIn("Owner blind wins: 2/4", report)

    def test_no_evaluated_runs_and_legacy_absence(self):
        stats = calibrate.build_summary([{"delta_verdict": "UNVERIFIED"}], 0)["product_upgrades"]
        self.assertEqual(stats["evaluated_runs"], 0)
        self.assertEqual(stats["leap_rate_pct"], 0.0)
        legacy = calibrate.build_summary([{}, {"delta_verdict": "PASS"}], 0)
        self.assertNotIn("product_upgrades", legacy)
        self.assertNotIn("Product upgrades", calibrate.format_report(legacy, Path("log")))

    def test_hybrid_filter_no_double_count(self):
        rows = [{"profiles": ["engineering", "product"], "delta_verdict": "LEAP",
                 "profile_results": {"product": {"delta_verdict": "LEAP"}}},
                {"profiles": ["product"], "profile_results": {"product": {"delta_verdict": "REGRESSION"}}}]
        for profile in (None, "product"):
            stats = calibrate.build_summary(rows, 0, profile)["product_upgrades"]
            self.assertEqual(stats["runs"], 2)
            self.assertEqual(stats["leap_rate_pct"], 50.0)
        self.assertNotIn("product_upgrades", calibrate.build_summary(rows, 0, "engineering"))


class CommandTests(Documents):
    def test_cli_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            def cli(*args, expected=0):
                result = subprocess.run([sys.executable, str(SCRIPT_DIR / "nestra_roadmap.py"), *args],
                                        cwd=tmp, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, expected, result.stderr)
                return result
            for key, doc in self.docs.items():
                Path(tmp, key + ".json").write_text(json.dumps(doc), encoding="utf-8")
            self.assertEqual(json.loads(cli("validate-target", "target.json").stdout), self.target)
            self.assertEqual(json.loads(cli("validate-roadmap", "--roadmap", "roadmap.json",
                                            "--baseline", "baseline.json").stdout), self.roadmap)
            self.assertEqual(len(json.loads(cli("export-ideas", "roadmap.json").stdout)), 2)
            args = ["compile-plan", "--legacy", "--baseline", "baseline.json", "--target", "target.json",
                    "--roadmap", "roadmap.json", "--goal", "Review in context",
                    "--default-check", '["python3","-m","unittest"]', "--wave", "2", "--out", "plan.json"]
            cli(*args)
            plan = Path(tmp, "plan.json")
            self.assertEqual(json.loads(plan.read_text()), self.compile(wave=2))
            Path(tmp, "baseline.json").write_text("{}")
            invalid_base = cli(*args, expected=2)
            self.assertIn("schema_version", invalid_base.stderr)
            Path(tmp, "baseline.json").write_text(json.dumps(dict(self.baseline, strengths=["tampered"])))
            failure = cli(*args, expected=2)
            self.assertIn("baseline_sha256", failure.stderr)
            self.assertNotIn("Traceback", failure.stderr)
            self.assertEqual(json.loads(plan.read_text()), self.compile(wave=2))

    def test_deterministic_benchmark(self):
        results = [subprocess.run([sys.executable, str(BENCHMARK), "--json"], capture_output=True,
                                  text=True, check=True, timeout=15).stdout for _ in range(2)]
        self.assertEqual(*results)
        data = json.loads(results[0])
        self.assertIs(data["overall_ok"], True)
        self.assertGreaterEqual(len(data["checks"]), 10)
        self.assertTrue(all(data["checks"].values()))


if __name__ == "__main__":
    unittest.main()
