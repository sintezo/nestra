"""Problem selection and behavioral evidence, using synthetic data only."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill" / "scripts"))
import nestra_strategy as strategy


class DiagnosisTests(unittest.TestCase):
    def test_components_and_overlap_do_not_export_labels(self):
        labels = [dict(id=str(n), expected_action="private_action", expected_project="private_project",
                       expected_target_conflict=False, expected_params={"content": "private_argument"})
                  for n in range(5)]
        good = [dict(id=str(n), action="private_action", project="private_project",
                     params={"content": "private_argument"}) for n in range(5)]
        bad = [dict(good[0], action="chat", project=None), dict(good[1], project=None),
               dict(good[2], target_conflict=True), dict(good[3], params={}), good[4]]
        base = strategy.trace(bad, labels)
        summary = strategy.diagnosis(base)
        self.assertEqual(summary, dict(total=5, errors=4, missed_actions=1, components=dict.fromkeys(strategy.COMPONENTS, 1)))
        self.assertNotIn("private", json.dumps(summary))
        first = strategy.trace([good[0], *bad[1:]], labels)
        second = strategy.trace([good[0], *bad[1:4], dict(good[4], project=None)], labels)
        self.assertEqual(strategy.compare_behavior(base, second, first),
                         dict(changed=2, fixed=1, broken=1, repeated=1))

    def test_equal_totals_do_not_prove_the_same_fixes_survived(self):
        wrong, right = ("action", "private"), (None, "correct")
        counts = strategy.retained_fixes([wrong]*3, [right, right, wrong], [right, wrong, right])
        self.assertEqual(counts, {"original_fixes": 2, "retained_fixes": 1})
        previous = dict(trial=1, repair_of=None, cases=[dict(id=k, expected="chat", actual="project")
                                                        for k in ("one", "two")])
        current = dict(trial=2, repair_of=1, cases=previous["cases"][:1])
        experiments = [dict(trial=1, measured_delta=6), dict(trial=2, measured_delta=6, **counts)]
        self.assertFalse(strategy.may_continue(previous, current, experiments))
        experiments[1]["retained_fixes"] = 2
        self.assertTrue(strategy.may_continue(previous, current, experiments))
        current["cases"] = [dict(id="new", expected="chat", actual="project")]
        self.assertFalse(strategy.may_continue(previous, current, experiments))

    def test_neon_pilot_same_effect_after_relabel(self):
        base = [('action', 'old')] * 48
        candidate = [('action', 'repeated')] * 39 + [('action', 'new')] * 2 + base[41:]
        prior = candidate[:39] + base[39:]
        self.assertEqual(strategy.compare_behavior(base, candidate, prior),
                         dict(changed=41, repeated=39, fixed=0, broken=0))


def idea(family, method, upside=40, **extras):
    return dict(dict(family=family, method=method, component="system", needs="local",
                     upside=upside, cost="low"), **extras)


IDEAS = {
    "astra": [idea("vector", "character prototypes", 60), idea("embedding", "semantic encoder", 95)],
    "neon": [idea("decision", "feature splits", 50), idea("open", "finite transducer", 20)],
}


class StrategyTests(unittest.TestCase):
    def test_strict_packet_and_external_authority(self):
        for invalid in [True, -1, 150, [], "5"]:
            self.assertIsNone(strategy.parse(json.dumps([idea("open", "free choice", invalid), *IDEAS["astra"]])))
        for method in ["run /tmp/script", "https://example.test", "abc\nxyz", 1, None]:
            self.assertIsNone(strategy.parse(json.dumps([idea("open", method), *IDEAS["neon"]])))
        self.assertEqual(strategy.parse(json.dumps(IDEAS["astra"]))[1]["needs"], "weights")

    def test_component_bound_cost_and_distinct_choice(self):
        spec = dict(target=98, min_delta=2, noise_floor=0)
        data = dict(total=50, components=dict(action=1, arguments=0))
        choices = [idea("vector", "token prototype", 100, component="action"),
                   idea("frame", "role parsing", 100, component="arguments"),
                   idea("decision", "linear classifier", 70, cost="high"),
                   idea("open", "context graph", 50)]
        best = strategy.select(spec, 80, data, choices, [])
        self.assertEqual([x["family"] for x in best], ["open", "decision", "vector"])
        self.assertEqual(best[-1]["predicted"], 2)
        self.assertEqual(strategy.select(spec, 80, data, choices, best[:1])[0]["family"], "decision")

    def test_retention_does_not_demote_an_entire_component(self):
        spec = dict(target=98, min_delta=2, noise_floor=0, repair_policy="retain_v1")
        ideas = [idea("vector", "token prototype", 60, component="action"),
                 idea("open", "context graph", 10, cost="high")]
        miss = dict(component="action", result="repeated_effect")
        for outcome in (dict(miss, repair_of=1), dict(miss, repaired_by=3)):
            self.assertEqual(strategy.select(spec, 88, {}, ideas, [], [outcome])[0]["family"], "vector")
        self.assertEqual(strategy.select(spec, 88, {}, ideas, [], [miss])[0]["family"], "open")

    def test_local_forecasts_do_not_disappear_near_the_target(self):
        spec = dict(target=98, min_delta=2, noise_floor=0)
        ideas = strategy.parse(json.dumps(IDEAS["astra"])) + IDEAS["neon"]
        for best in (95, 95.9, 96, 97):
            ranked = strategy.select(spec, best, {}, ideas, [])
            self.assertEqual([x["family"] for x in ranked], ["vector", "decision", "open", "embedding"])
            self.assertAlmostEqual(ranked[0]["predicted"], .6 * (98 - best))

    def test_latency_reports_signed_forecast_and_measured_delta(self):
        choice = dict(IDEAS["neon"][0], author="neon", predicted=7.5, reason="potential_per_cost")
        events = [dict(event="START", choice=choice, attempt=1), dict(event="CLIMB_TRIAL", attempt=1)]
        study = strategy.project(events, [dict(before=100, score=93, gain=7, outcome="kept")])
        view = dict(strategy=study, objective=dict(unit="ms", direction="min"))
        for polish in (False, True):
            report = " ".join(strategy.lines(view, polish))
            self.assertIn("-7.50 ms", report)
            self.assertIn("-7.00 ms", report)

    def test_chat_opt_in_and_disclosure(self):
        import nestra_climb_chat as chat
        for request in ("Optymalizuj routing do 98% w trybie strategicznym",
                        "Optimize routing to 98% in strategic mode", "Optimize routing to 98% --strategic"):
            self.assertTrue(chat.parse_climb_draft_request(request)["strategic"])
        self.assertNotIn("strategic", chat.parse_climb_draft_request("Optimize routing to 98%"))


@unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
class StrategicFlow(unittest.TestCase):
    def setUp(self):
        import tempfile
        from unittest.mock import patch
        with patch.object(sys, "path", [str(Path(__file__).parent), *sys.path]):
            import test_nestra_climb_eval as fx
        import nestra_climb as hc
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = fx._make_disposable_nestra_repo(self.root, include_immutable=True)
        self.state = self.root / "state"
        self.plan = hc.make_plan(self.repo, "demo", "proj_1", "node_1", "Improve bilingual routing",
                                 profile="routing", target=98, max_trials=2, strategic=True)
        resume, new_resume, project, new_project = fx.ClimbEvalContractTests._routing_edits()
        self.good = [dict(path="skill/scripts/nestra_chat.py", old=a, new=b)
                     for a,b in [(resume,new_resume),(project,new_project)]]
        self.neutral = [dict(self.good[0], new=resume+"  # unchanged")]

    def approve(self):
        import nestra_run as nr
        path = self.root/"plan.json"
        path.write_text(json.dumps(self.plan))
        nr.approve_plan(self.repo, path, run_id="study", state_dir=self.state)

    def execute(self, ideas=IDEAS, resume=False, second_method="feature splits"):
        from unittest.mock import patch
        import nestra_run as nr
        worker = f"""
import os,json,sys
from pathlib import Path
msg=sys.stdin.read()
stage=os.environ["NESTRA_CLIMB_STAGE"]
if stage=="study":
    assert not list(Path.cwd().iterdir())
    assert "_owner_command" not in msg and "nestra_chat.py" not in msg
    assert "character prototypes" not in msg and "feature splits" not in msg
    print(json.dumps({ideas!r}[os.environ["NESTRA_CLIMB_AUTHOR"]]))
else:
    n=int(os.environ["NESTRA_CLIMB_TRIAL"])
    assert ("character prototypes" if n==1 else {second_method!r}) in msg
    assert "one function" not in msg
    edits={self.neutral!r} if n==1 else {self.good!r}
    if edits is None:
        sys.exit(1)
    print(json.dumps(dict(strategy="matching", edits=edits)))
"""
        reviewer = "import sys; msg=sys.stdin.read(); assert 'character prototypes' not in msg; print('CHALLENGE_VERDICT: APPROVE')"
        with patch.object(nr, "_notify_run_event"):
            return nr.execute_run(state_dir=self.state, worker_argv=[sys.executable, "-c", worker],
                                  challenge_argv=[sys.executable, "-c", reviewer], is_resume=resume)

    def retained_run(self, *, stall=False, crash=False, resume=False, veto=False, slots=3, stall_last=False):
        import nestra_climb as hc
        import nestra_run as nr
        from unittest.mock import patch
        if not resume:
            spec = self.plan["climb"]
            self.plan["limits"]["sessions"] = spec["max_trials"] = slots
            spec["objective_sha256"] = hc._spec_hash(spec)
            self.approve()
            self.requests = []
        folder = "def parse_shared_request(message: str) -> dict[str, str] | None:"
        owner = "def _owner_command(text: str) -> tuple[str | None, str]:"
        faults = [
            dict(path="skill/scripts/nestra_shared_folders.py", old=folder,
                 new=folder+'\n    if message.startswith("Add sorting"): return {"action": "browse"}'),
            dict(path="skill/scripts/nestra_chat.py", old=owner,
                 new=owner+'\n    if text.lower() == "show idee": return None, ""')]
        original_record = hc._Run.record

        def record(run, *args, **kwargs):
            if crash and args[0] == "guard":
                raise KeyboardInterrupt
            return original_record(run, *args, **kwargs)

        def bridge(argv, **kwargs):
            env = kwargs["env"]
            n = int(env["NESTRA_CLIMB_TRIAL"])
            who = env["NESTRA_CLIMB_AUTHOR"]
            stage = env["NESTRA_CLIMB_STAGE"]
            prompt = kwargs["stdin_text"]
            self.requests.append((who, stage, prompt))
            if stage == "study":
                reply = json.dumps(IDEAS[who])
            elif stage == "review":
                self.assertNotIn("character prototypes", prompt)
                reply = "CHALLENGE_VERDICT: " + ("FIX_REQUIRED" if veto else "APPROVE")
            else:
                spec = self.plan["climb"]
                budget = spec["wall_s"] - spec["reserve_s"]
                self.assertLessEqual(kwargs["timeout_seconds"], budget * (0.5 if n < slots else 2 / 3))
                if n == 1:
                    edits = self.good + faults
                elif stall and n == 3:
                    self.assertIn("feature splits", prompt)
                    edits = self.good
                else:
                    self.assertIn("character prototypes", prompt)
                    self.assertIn("cmd-show-idee", prompt)
                    self.assertIn("rejected_diff", prompt)
                    self.assertNotIn("clean parent", prompt)
                    self.assertNotIn("Edit only its added lines", prompt)
                    self.assertIn("def _owner_command", prompt)
                    if n == 2:
                        self.assertIn("folder-sort", prompt)
                    f = faults[n - 2]
                    unchanged = stall or (stall_last and n == slots)
                    edits = [dict(f, old=f["new"], new=f["new"] + "  # unchanged" if unchanged else f["old"])]
                reply = json.dumps(dict(strategy="matching", edits=edits))
            tag = who.upper()
            header = f"[{who.title()}] model={hc._BRIDGES[who][1]} mode=read-only lens=hill-climb"
            return nr.BoundedResult(0, f"{header}\n=== {tag} RESPONSE ===\n{reply}\n=== END {tag} RESPONSE ===",
                                    "", 0.1, None, False, None)
        with patch.object(nr, "_notify_run_event"), patch.object(hc._Run, "record", record), \
                patch.object(nr, "_run_bounded_argv", side_effect=bridge):
            return nr.execute_run(state_dir=self.state, is_resume=resume)[1]["climb"]

    def test_retention_recovery_two_hops_then_one_independent_review(self):
        import nestra_run as nr
        import nestra_climb as hc
        with self.assertRaises(KeyboardInterrupt):
            self.retained_run(crash=True)
        view = self.retained_run(resume=True)
        self.assertEqual([x["outcome"] for x in view["trials"]], ["guard", "guard", "kept"], view["reason"])
        self.assertTrue(view["verified"])
        self.assertTrue(view["cross_review"]["separated"])
        self.assertEqual([(a, s) for a, s, _ in self.requests],
                         [("astra", "study"), ("neon", "study")] + [("astra", "propose")] * 3 + [("neon", "review")])
        a, b, c = view["strategy"]["experiments"]
        for repair in (b, c):
            self.assertNotIn("compared_trial", repair)
            self.assertNotEqual(repair["result"], "repeated_effect")
        self.assertEqual((a["repaired_by"], b["repaired_by"], c["repair_of"]), (3, 3, 2))
        self.assertGreater(a["fixed"], 0)
        self.assertEqual((b["retained_fixes"], c["retained_fixes"]), (a["fixed"], a["fixed"]))
        self.assertIn("zachowane trafienia", "\n".join(strategy.lines(view, True)))
        self.assertNotIn("character prototypes", json.dumps(view))
        events, _ = nr._read_journal(self.state / "journal.jsonl")
        approval = json.loads((self.state / "approval.json").read_text())
        held, = [e for e in events if e["event"] == "CLIMB_HOLDOUT"]
        trials = [e for e in events if e["event"] == "CLIMB_TRIAL"]
        self.assertEqual(held["head"], trials[-1]["candidate_sha"])
        self.assertEqual(len({t["parent"] for t in trials}), 1)
        proposals = [e for e in events if e.get("stage") == "propose"]
        for n in (1, 2):
            self.assertEqual(proposals[n]["edit_base_sha"], trials[n-1]["candidate_sha"])
        for entry, key, bad in [(proposals[1], "edit_base_sha", "wrong"),
                                (proposals[0], "workspace_id", proposals[2]["workspace_id"]),
                                (proposals[0], "author", "neon"), (trials[0], "parent", "wrong")]:
            saved = entry[key]
            entry[key] = bad
            self.assertFalse(hc._review_evidence(approval, events)["separated"])
            entry[key] = saved

    def test_stalled_repair_pivots_instead_of_spending_another_correction(self):
        view = self.retained_run(stall=True)
        self.assertTrue(view["verified"], view["reason"])
        self.assertEqual([x["family"] for x in view["strategy"]["experiments"]], ["vector", "vector", "decision"])

    def test_progress_at_boundary_needs_another_slot(self):
        self.assertEqual(self.retained_run(slots=2)["reason"], "repair_limit")

    def test_first_repair_stalled_at_boundary(self):
        self.assertEqual(self.retained_run(slots=2, stall_last=True)["reason"], "repair_failed")

    def test_second_repair_failed_at_boundary(self):
        self.assertEqual(self.retained_run(stall_last=True)["reason"], "repair_failed")

    def test_clean_repair_still_requires_review(self):
        view = self.retained_run(veto=True)
        self.assertEqual(view["reason"], "veto_unconfirmed")
        self.assertIsNone(view["holdout"])
        self.assertEqual(view["best"], view["baseline"])

    def test_retention_requires_new_strategic_contract(self):
        import nestra_climb as hc
        spec = self.plan["climb"]
        self.assertEqual(spec.pop("repair_policy"), "retain_v1")
        spec["objective_sha256"] = hc._spec_hash(spec)
        hc.validate(self.plan)
        spec["repair_policy"] = "unknown"
        spec["objective_sha256"] = hc._spec_hash(spec)
        with self.assertRaises(ValueError):
            hc.validate(self.plan)

    def test_real_measurement_and_pivot(self):
        import nestra_climb as hc
        import nestra_climb_chat as chat
        self.approve()
        code, result = self.execute()
        view = result["climb"]
        self.assertEqual(code, 0, (view["reason"], view["calls"]))
        self.assertTrue(view["verified"])
        self.assertEqual(view["efficiency"]["calls"], 5)
        study = view["strategy"]
        self.assertNotIn("character prototypes", json.dumps(view))
        self.assertEqual([x["family"] for x in study["experiments"]], ["vector", "decision"])
        self.assertEqual(study["experiments"][0]["result"], "no_effect")
        self.assertGreater(study["experiments"][1]["fixed"], 0)
        self.assertEqual(study["diagnosis"]["total"], 50)
        self.assertIn("Błędy robocze", chat.format_climb_status_reply(view, polish=True))
        self.assertIn("forecast", "\n".join(hc.call_lines(view)))
        self.assertTrue(self.execute(resume=True)[1]["noop"])
        self.assertEqual(hc.snapshot(self.state)["strategy"], study)
        ledger = (self.state/"journal.jsonl").read_text()
        self.assertEqual(ledger.count('"CLIMB_HOLDOUT"'), 1)
        self.assertEqual(ledger.count('"CLIMB_STUDY"'), 2)

    def test_failure_does_not_consume_the_only_local_method(self):
        self.approve()
        replies = dict(IDEAS, neon=[dict(x, needs="network") for x in IDEAS["neon"]])
        self.neutral = None
        view = self.execute(replies, second_method="character prototypes")[1]["climb"]
        self.assertTrue(view["verified"], view["reason"])
        self.assertEqual([x["outcome"] for x in view["trials"]], ["infra", "kept"])
        self.assertEqual(view["strategy"]["experiments"][1]["choice_reason"], "retry")
        self.assertEqual(sum(c["stage"] == "study" for c in view["calls"]), 2)

    def test_interrupted_attempt_remains_eligible_on_resume(self):
        import nestra_climb as hc
        from unittest.mock import patch
        self.approve()
        original = hc._Run.invoke
        def crash(run, *args, **kwargs):
            if run.active:
                raise KeyboardInterrupt
            return original(run, *args, **kwargs)
        with patch.object(hc._Run, "invoke", crash), self.assertRaises(KeyboardInterrupt):
            self.execute()
        view = self.execute(resume=True, second_method="character prototypes")[1]["climb"]
        self.assertTrue(view["verified"], view["reason"])
        self.assertEqual([t["outcome"] for t in view["trials"]], ["interrupted", "kept"])
        self.assertEqual(sum(c["stage"] == "study" for c in view["calls"]), 2)

    def test_accepted_repair_keeps_lineage_and_removes_prior_penalty(self):
        import nestra_climb as hc
        self.approve()
        func = "def parse_shared_request(message: str) -> dict[str, str] | None:"
        self.neutral = self.good + [dict(path="skill/scripts/nestra_shared_folders.py", old=func,
                    new=func+'\n    if message.startswith("Add sorting"): return {"action": "browse"}')]
        view = self.execute(second_method="folder-sort")[1]["climb"]
        self.assertEqual([x["outcome"] for x in view["trials"]], ["guard", "kept"])
        self.assertTrue(view["verified"])
        a, b = view["strategy"]["experiments"]
        self.assertEqual((a["repaired_by"], b["repair_of"]), (2, 1))
        self.assertEqual(b["family"], "vector")
        self.assertEqual(b["result"], "below_forecast")
        self.assertGreater(b["fixed"], 0)
        families = {}
        self.assertEqual(hc._prior_misses([self.state], self.plan["climb"], families), [])
        self.assertEqual(families, {})

    def test_duplicate_tree_is_known_repetition_without_new_measurement(self):
        import nestra_climb as hc
        self.approve()
        self.good = self.neutral
        view = self.execute()[1]["climb"]
        duplicate = view["strategy"]["experiments"][1]
        self.assertEqual(duplicate["result"], "repeated_effect")
        self.assertTrue(duplicate["duplicate_tree"])
        self.assertIsNone(view["trials"][1]["score"])
        families = {}
        hc._prior_misses([self.state], self.plan["climb"], families)
        self.assertEqual(families, {"vector": 1, "decision": 1})

    def test_diagnostic_failure_preserves_accepted_gain_and_single_holdout(self):
        from unittest.mock import patch
        self.approve()
        self.neutral, self.good = self.good, [dict(self.good[0], old=self.good[0]["new"],
                                                  new=self.good[0]["new"] + "  # unchanged")]
        original = strategy.routing_trace
        calls = []
        def trace(*args):
            calls.append(1)
            if len(calls) == 3:
                raise RuntimeError("diagnosis_mismatch")
            return original(*args)
        with patch.object(strategy, "routing_trace", trace):
            view = self.execute()[1]["climb"]
        self.assertEqual([x["outcome"] for x in view["trials"]], ["kept", "noise"])
        self.assertTrue(view["verified"])
        self.assertTrue(view["degraded"])
        self.assertIn("unavailable", " ".join(strategy.lines(view)))
        self.assertNotIn("changed", view["strategy"]["experiments"][1])
        self.assertEqual((self.state/"journal.jsonl").read_text().count('"CLIMB_HOLDOUT"'), 1)

    def test_capability_handoff_without_proposals(self):
        self.approve()
        blocked = {a: [dict(x, needs="dependency") for x in rows] for a,rows in IDEAS.items()}
        view = self.execute(blocked)[1]["climb"]
        self.assertEqual(view["reason"], "capability_required")
        self.assertFalse(view["verified"])
        self.assertEqual(view["trials"], [])
        self.assertEqual(len(view["strategy"]["requests"]), 4)
        self.assertIsNone(view["holdout"])

    def test_unknown_study_receipt_is_not_replayed(self):
        import nestra_climb as hc
        from unittest.mock import patch
        self.approve()
        with patch.object(hc._Run, "invoke", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.execute()
        with patch.object(hc._Run, "invoke", side_effect=AssertionError("repeated call")):
            view = self.execute(resume=True)[1]["climb"]
        self.assertEqual(view["reason"], "study_interrupted")
        self.assertIn("Study incomplete", (self.state/"evidence/digest.md").read_text())

    def test_closed_and_legacy_plans_cannot_silently_acquire_study_costs(self):
        import nestra_climb as hc
        spec = self.plan["climb"]
        spec["study_seconds"] += 1
        with self.assertRaises(ValueError):
            hc.validate(self.plan)
        spec["search_policy"] = "adaptive_v1"
        spec["objective_sha256"] = hc._spec_hash(spec)
        with self.assertRaises(ValueError):
            hc.validate(self.plan)

    def test_real_scope_keeps_dispatcher_and_alternatives(self):
        import nestra_climb as hc
        spec = self.plan["climb"]
        files = hc._sources(self.repo, spec["base_sha"], spec)
        goal = "Optymalizuj routing do 98% w trybie strategicznym"
        for policy in ("compact", "balanced"):
            payload, mode, _ = hc._author_payload(files, goal, dict(spec, context_policy=policy), 2,
                research=strategy.context(files, goal, dict(IDEAS["astra"][0], component="action")))
            self.assertEqual(mode, "excerpts")
            self.assertLessEqual(len(payload.encode()), hc._CONTEXT_LIMITS[policy])
            for name in ("_owner_command", "_named_target", "_accept_offer", "_matching_project",
                         "_offers_plan", "_asks_for_negotiation_status"):
                self.assertIn(f"def {name}(", payload, (policy, name))
            self.assertEqual({row[0] for row in json.loads(payload)}, set(files))

    def test_partial_study_discloses_missing_opening(self):
        self.approve()
        replies = dict(IDEAS, neon=[])
        view = self.execute(replies)[1]["climb"]
        self.assertTrue(view["degraded"])
        self.assertEqual({idea["author"] for idea in view["strategy"]["options"]}, {"astra"})
        self.assertIn("Neon · brak", "\n".join(strategy.lines(view, polish=True)))

    def test_strategy_excerpts_span_scope_and_lift_narrow_constraints(self):
        import nestra_climb as hc
        sources = {f"{i}.py": "def different_component():\n    return 1\n" for i in range(4)}
        excerpts, _, _ = hc._author_payload(sources, self.plan["goal"], self.plan["climb"], 1)
        self.assertEqual(set(json.loads(excerpts)), set(sources))
        self.assertEqual({row[0] for row in strategy.context(sources, "goal")}, set(sources))
        prompt = hc._proposal_prompt(self.plan, 80, [], 0, False, False)
        self.assertNotIn("Change one intent family", prompt)
        self.assertNotIn("one function", prompt)
        self.assertIn("guards", prompt)


class SelectionTests(unittest.TestCase):
    def test_change_reason_distinguishes_method_from_component_after_repair(self):
        from types import SimpleNamespace
        import nestra_climb as hc
        proposal = idea("vector", "token prototype", 60, component="action")
        previous = dict(trial=2, repair_of=1, component="action", result="no_effect")
        run = SimpleNamespace(
            study=lambda: None,
            entries=[dict(event="CLIMB_CALL", stage="study", author="astra", ideas=[proposal])],
            view=dict(best=80, strategy=dict(diagnosis={}, experiments=[previous])),
            spec=dict(target=98, min_delta=2, noise_floor=0, repair_policy="retain_v1"))
        self.assertEqual(hc._Run.choose_strategy(run)["reason"], "untried_method")
        proposal["component"] = "project"
        self.assertEqual(hc._Run.choose_strategy(run)["reason"], "changed_component")

    def test_only_overlap_of_actual_decisions_matters(self):
        before = [(None, "original") for i in range(50)]
        one = [(None, "same")] * 39 + before[39:]
        two = [(None, "same")] * 39 + [(None, "new")] * 2 + before[41:]
        behavior = strategy.evidence(before, two, one)
        self.assertEqual(behavior["overlap_pct"], 95.12)
        plan = dict(IDEAS["astra"][0], author="astra", predicted=2, reason="untried_method")
        rows = [dict(event="START", choice=plan, attempt=1),
                dict(event="CLIMB_TRIAL", attempt=1, behavior=behavior)]
        for outcome, result in [("noise", "repeated_effect"), ("kept", "supported")]:
            view = strategy.project(rows, [dict(score=84, gain=2 if outcome=="kept" else 0, outcome=outcome)])
            self.assertEqual(view["experiments"][0]["result"], result)
        self.assertEqual(strategy.evidence(before, [(None, "other")]*39 + before[39:], one)["overlap_pct"], 0)

    def test_measured_stagnation_changes_next_target(self):
        choices = [idea("rule", "local rule", 90, component="action"),
                   idea("open", "state estimator", 40, component="project")]
        spec = dict(target=98, min_delta=2, noise_floor=0)
        data = dict(total=50, components=dict(action=9, project=1))
        self.assertEqual(strategy.select(spec, 80, data, choices, [])[0]["family"], "rule")
        for reason in ("repeated_effect", "no_effect"):
            outcome = dict(component="action", result=reason)
            self.assertEqual(strategy.select(spec, 80, data, choices, [], [outcome])[0]["family"], "open")
        learned = dict(spec, prior_families={"rule": 9})
        self.assertEqual(strategy.select(learned, 80, data, choices, [])[0]["family"], "open")
