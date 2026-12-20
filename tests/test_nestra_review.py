"""Cross-review tests with disposable Git, real Seatbelt and scripted provider replies."""
import json
from pathlib import Path
import re
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import test_nestra_climb_eval as fx
import nestra_climb as hc
import nestra_climb_chat as chat
import nestra_climb_eval as ev
import nestra_review as checks
import nestra_run as nr

APPROVE = "CHALLENGE_VERDICT: APPROVE"
VETO = "CHALLENGE_VERDICT: FIX_REQUIRED regression folder-sort"


class Contract(unittest.TestCase):
    def test_public_review_prompts_are_disjoint_from_both_scoring_splits(self):
        def normalized(message):
            return re.sub(r"[^\w]+", " ", message.casefold()).strip()

        benchmarks = Path(__file__).resolve().parents[1] / "benchmarks"
        public = {normalized(message) for message in checks.CASES.values()}
        self.assertEqual(len(public), len(checks.CASES))
        for split in ("dev", "holdout"):
            inputs = benchmarks / f"climb_routing_{split}_inputs.json"
            cases = json.loads(inputs.read_text(encoding="utf-8"))["cases"]
            self.assertTrue(public.isdisjoint(normalized(case["message"]) for case in cases), split)

    def test_v1_archive_and_signed_v2_are_distinct(self):
        self.assertEqual(checks.suite_digest(checks.LEGACY),
                         "cdd1824067d16f2556a5c3898ce6bb3d68d4623e345b9c10c703c31fb2f2a368")
        self.assertEqual(len(checks.catalog(checks.LEGACY)), 23)
        sample = "CHALLENGE_VERDICT: FIX_REQUIRED regression idea-toolbar"
        self.assertIsNone(checks.parse_veto(sample, checks.LEGACY))
        self.assertEqual(checks.parse_veto(sample), ("regression", "idea-toolbar"))
        self.assertNotIn("idea-toolbar", checks.review_prompt(checks.LEGACY))
        self.assertIn("idea-toolbar", checks.review_prompt())
        with self.assertRaises(ValueError):
            checks.catalog("unknown")
        before = dict.fromkeys(checks.CASES, "chat")
        after = dict(before)
        after.update({"idea-toolbar": "save_idea", "plan-renderer": "draft_plan"})
        self.assertEqual(checks.regressions(before, after, checks.LEGACY), [])
        self.assertEqual([x["id"] for x in checks.regressions(before, after)], ["idea-toolbar", "plan-renderer"])

    def test_v2_stays_frozen_and_new_suite_binds_action_and_text(self):
        self.assertEqual(checks.suite_digest(checks.FOCUSED),
                         "689238b3a521be51d174fef9f95ec3ce6b058cf158c22de3a5a94804edccb284")
        self.assertEqual(len(checks.catalog(checks.FOCUSED)), 37)
        self.assertNotIn("cmd-show-projekty", checks.review_prompt(checks.FOCUSED))
        self.assertIn("cmd-show-projekty", checks.review_prompt())
        self.assertEqual(checks.POLICY, "evidence_v3")
        old = checks.suite_digest()
        with patch.dict(checks.COMMANDS, {"cmd-show-projekty": ("Show projekty", "list_ideas")}):
            self.assertNotEqual(checks.suite_digest(), old)
        with patch.dict(checks.CASES, {"cmd-show-projekty": "Show something else"}):
            self.assertNotEqual(checks.suite_digest(), old)

    def test_detect_lost_and_substituted_actions_and_ignore_preexisting_errors(self):
        before = {k: checks.expected(k) for k in checks.CASES}
        before["plan-progress"] = "chat"
        after = dict(before)
        after.update({"folder-sort": "shared_folders", "cmd-show-projekty": "chat",
                      "cmd-pokaz-pl-ideas": "list_projects", "plan-progress": "plan_status"})
        rows = {r["id"]: (r["expected"], r["actual"]) for r in checks.regressions(before, after)}
        self.assertEqual(rows, {"folder-sort": ("chat", "shared_folders"),
                                "cmd-show-projekty": ("list_projects", "chat"),
                                "cmd-pokaz-pl-ideas": ("list_ideas", "list_projects")})
        self.assertEqual(len(checks.regressions(before, after, checks.FOCUSED)), 1)
        self.assertEqual(len(checks.regressions(before, after, checks.LEGACY)), 1)

    def test_dispatch_does_not_depend_on_file_names_or_fixtures(self):
        sources = {"elsewhere.py": "UNUSED = 1\nWORDS = ('list', 'show')\n"
                   "def route(text):\n    if text in WORDS: return 'list_projects', ''\n    return 'chat'\n",
                   "big.py": "# unrelated\n"*7000}
        goal = "Improve list of projects"
        spec = dict(review_policy=checks.POLICY)
        payload, transport, _ = hc._author_payload(sources, goal, spec, 1)
        self.assertEqual(transport, "excerpts")
        self.assertIn("def route", payload)
        self.assertIn("WORDS =", payload)
        self.assertNotIn("UNUSED", payload)
        self.assertNotIn("unrelated", payload)
        for policy in ("full", "balanced", "compact"):
            agreed = dict(spec, context_policy=policy)
            for trial in (1, 2):
                if trial == 1 and policy != "full":
                    continue
                self.assertEqual(hc._author_payload(sources, goal, agreed, trial),
                                 hc._proposal_payload(sources, goal, policy))
        self.assertEqual(hc._author_payload(sources, goal, {"review_policy": checks.LEGACY}, 1),
                         hc._proposal_payload(sources, goal))

    def test_research_prefers_real_neighbors_and_extracts_only_scrubbed_text(self):
        sources = {"topic.py": "def route(x): return 'list_ideas' if allowed(x) else 'chat'\n"
                   "def allowed(x): return x != 'private_raw_value'\n"
                   "def classify(x): return route(x)\n"
                   "def unrelated_regex(x): return re.match('x', x)\n"}
        plan = dict(climb=dict(review_policy=checks.POLICY), goal="Improve routing")
        experiment = dict(direction="validation", alternative="parsing", signal="challenge")
        priority = hc._investigate(sources, plan, {}, experiment)
        safe = {k: v.replace("private_raw_value", "SCRUBBED") for k,v in sources.items()}
        payload, _, _ = hc._author_payload(safe, plan["goal"], plan["climb"], 1, research=priority)
        self.assertIn("def allowed", payload)
        self.assertIn("def classify", payload)
        self.assertIn("SCRUBBED", payload)
        self.assertNotIn("private_raw_value", payload)
        self.assertNotIn("unrelated_regex", payload)
        self.assertEqual(experiment["neighbors"], 2)
        self.assertEqual(experiment["touched"], 0)

    def test_later_trials_retain_dispatch_and_rank_remaining_excerpts(self):
        sources = {"main.py": "def dispatch(x): return 'list_ideas' if x else 'chat'\n",
                   "b.py": "".join(f"def search_{i}(): return '{'x'*600}'\n" for i in range(160))}
        for name in ("compact", "balanced"):
            payload, mode, _ = hc._author_payload(sources, "search", dict(review_policy=checks.POLICY,
                                                                         context_policy=name), 2)
            self.assertEqual(mode, "excerpts")
            self.assertLessEqual(len(payload.encode()), hc._CONTEXT_LIMITS[name])
            first, second, *_ = json.loads(payload)
            self.assertEqual([first[0], second[0]], ["main.py", "b.py"])
            self.assertEqual(payload.count("def dispatch"), 1)

    def test_grouped_feedback_keeps_every_example_and_both_directions(self):
        before = {key: checks.expected(key) for key in checks.CASES}
        after = dict(before)
        after.update({"cmd-show-mi-projects": "chat", "cmd-show-projekty": "chat",
                      "project-noun": "list_projects"})
        cases = checks.regressions(before, after)
        check = dict(trial=1, reviewer="astra", verdict="veto", veto_code="regression", cases=cases)
        prompt = checks.repair_prompt(check, "diff", incremental=True)
        groups = json.loads(prompt.splitlines()[-1])["regressions"]
        self.assertEqual([(g["expected"], g["actual"], len(g["requests"])) for g in groups],
                         [("chat", "list_projects", 1), ("list_projects", "chat", 2)])
        for c in cases:
            self.assertIn(c["message"], prompt)

    def test_original_proposal_is_part_of_incremental_review_proof(self):
        first = dict(event="CLIMB_CALL", stage="propose", attempt=1, author="neon",
                     bridge="agy", workspace_id="A", source_sha="base")
        rejected = dict(event="CLIMB_TRIAL", parent="base", candidate_sha="first",
                        result=dict(outcome="challenge", trial=1, author="neon"))
        repair = dict(first, attempt=2, workspace_id="B", edit_base_sha="first")
        review = dict(event="CLIMB_CALL", stage="review", attempt=2, author="astra",
                      bridge="codex", workspace_id="C", source_sha="fixed", review_base="base")
        kept = dict(event="CLIMB_TRIAL", parent="base", candidate_sha="fixed",
                    result=dict(outcome="kept", trial=2, author="neon"))
        approval = dict(base_sha="base", plan_snapshot=dict(climb=dict(review_policy=checks.POLICY)))
        def separated(**change):
            rows = [dict(first, **change), rejected, repair, review, kept]
            return hc._review_evidence(approval, rows)["separated"]
        self.assertTrue(separated())
        for change in (dict(bridge=None), dict(source_sha="other"), dict(author="astra"),
                       dict(workspace_id="B"), dict(workspace_id="C"), dict(failure="quota")):
            self.assertFalse(separated(**change))
        repair["edit_base_sha"] = "other"
        self.assertFalse(separated())
        repair.update(rejected_sha="first", edit_base_sha="base")
        self.assertTrue(separated())
        self.assertFalse(separated(workspace_id="B"))
        self.assertFalse(separated(rejected_sha="older"))
        repair.pop("edit_base_sha")
        self.assertFalse(separated())
        repair.update(edit_base_sha="")
        self.assertFalse(separated())
        repair.update(edit_base_sha="base")
        repair.update(rejected_sha="other")
        self.assertFalse(separated())
        repair.update(rejected_sha="first", edit_base_sha="other")
        self.assertFalse(separated())

    def test_legacy_replacement_has_no_edit_base_but_focused_repairs_require_one(self):
        first = dict(event="CLIMB_CALL", stage="propose", attempt=1, author="neon",
                     bridge="agy", workspace_id="A", source_sha="base")
        rejected = dict(event="CLIMB_TRIAL", parent="base", candidate_sha="first",
                        result=dict(outcome="challenge", trial=1, author="neon"))
        start = dict(event="START", attempt=2, repair_of=1, author="neon", parent="base")
        repair = dict(first, attempt=2, workspace_id="B")
        review = dict(event="CLIMB_CALL", stage="review", attempt=2, author="astra",
                      bridge="codex", workspace_id="C", source_sha="fixed", review_base="base")
        kept = dict(event="CLIMB_TRIAL", parent="base", candidate_sha="fixed",
                    result=dict(outcome="kept", trial=2, author="neon"))

        def separated(policy, **changes):
            approval = dict(base_sha="base", plan_snapshot=dict(climb=dict(review_policy=policy)))
            entries = [first, rejected, start, dict(repair, **changes), review, kept]
            return hc._review_evidence(approval, entries)["separated"]

        self.assertTrue(separated(checks.LEGACY))
        for invalid in (dict(edit_base_sha="first"), dict(rejected_sha="first"),
                        dict(source_sha="other"), dict(workspace_id="C"), dict(bridge=None)):
            self.assertFalse(separated(checks.LEGACY, **invalid))
        for policy in checks.FOCUSED_POLICIES:
            self.assertFalse(separated(policy))
            self.assertFalse(separated(policy, rejected_sha="first"))
            self.assertTrue(separated(policy, edit_base_sha="first"))
        start["repair_of"] = 9
        self.assertFalse(separated(checks.LEGACY))

    def test_repair_hint_uses_this_call_only(self):
        view = dict(reason="repair_failed", review_checks=[dict(trial=2, repair_of=1, author="neon",
                    reviewer="astra", cases=[], evidence="unavailable", verdict="unavailable",
                    veto_code=None, outcome="infra")],
                    calls=[dict(attempt=2, failure="wall_timeout", author="neon", stage="propose",
                                transport="excerpts", prompt_bytes=100, elapsed_s=30, tokens=None, progress=1)])
        self.assertIn(hc.failure_hint("wall_timeout"), list(hc.call_lines(view)))
        view["calls"][0].update(attempt=1, failure="review_veto")
        self.assertIsNone(hc.repair_failure(view))

    def test_strict_witnesses(self):
        self.assertEqual(checks.parse_veto(VETO), ("regression", "folder-sort"))
        for tail in (" made-up", "\n"+APPROVE, "/other", " ", "\r"):
            self.assertIsNone(checks.parse_veto(VETO+tail))

    def test_no_untrusted_labels_or_results(self):
        valid = [dict(id=k, action="chat") for k in checks.CASES]
        for rows in [valid[:-1], list(reversed(valid)), valid+[valid[0]],
                     [dict(valid[0], action="arbitrary private text")]+valid[1:]]:
            with patch.object(ev, "_run_sandboxed_oneshot", return_value=(
                    0, json.dumps(dict(results=rows)).encode(), b"", 0, False, None)):
                with self.assertRaisesRegex(ValueError, "review_probe"):
                    checks.predictions(Path(__file__).resolve().parents[1], 10)


@unittest.skipUnless(sys.platform == "darwin", "Real routing requires Seatbelt")
class ReviewFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = fx._make_disposable_nestra_repo(self.root, include_immutable=True)
        self.state = self.root/"runs"/"review"
        self.plan = hc.make_plan(self.repo, "demo", "proj_1", "node_1", "Improve bilingual routing",
                                 profile="routing", target=82, max_trials=2, authors=["neon","astra"])
        resume, new_resume, project, new_project = fx.ClimbEvalContractTests._routing_edits()
        self.good = [dict(path="skill/scripts/nestra_chat.py", old=a, new=b)
                     for a,b in [(resume,new_resume),(project,new_project)]]
        func = "def parse_shared_request(message: str) -> dict[str, str] | None:"
        self.bad = self.good + [dict(path="skill/scripts/nestra_shared_folders.py", old=func,
                    new=func+'\n    if message.startswith("Add sorting"): return {"action": "browse"}')]

    def approve(self, slots=2):
        spec = self.plan["climb"]
        self.assertIn(spec["review_policy"], (checks.LEGACY, *checks.FOCUSED_POLICIES))
        self.plan["limits"]["sessions"] = spec["max_trials"] = slots
        spec["objective_sha256"] = hc._spec_hash(spec)
        path = self.root/"plan.json"
        path.write_text(json.dumps(self.plan))
        nr.approve_plan(self.repo, path, run_id="review", state_dir=self.state)

    def execute(self, verdict=VETO, *, resume=False, bad_repair=False, clean=False):
        first = self.good if clean else self.bad
        second = self.bad if bad_repair else self.good
        worker = f"""
import os,json,sys
n=int(os.environ["NESTRA_CLIMB_TRIAL"])
assert os.environ["NESTRA_CLIMB_AUTHOR"]=="neon"
prompt=sys.stdin.read()
if n==2:
    assert "folder-sort" in prompt and "rejected_diff" in prompt and "shared_folders" in prompt
print(json.dumps(dict(strategy="matching", edits={first!r} if n==1 else {second!r})))
"""
        reviewer = f"""
import os,sys
n=int(os.environ["NESTRA_CLIMB_TRIAL"])
assert os.environ["NESTRA_CLIMB_AUTHOR"]=="astra"
prompt=sys.stdin.read()
assert "folder-sort" in prompt and "rejected_diff" not in prompt
print({verdict!r} if n==1 else {APPROVE!r})
"""
        with patch.object(nr, "_notify_run_event"):
            return nr.execute_run(state_dir=self.state, is_resume=resume,
                    worker_argv=[sys.executable, "-c", worker],
                    challenge_argv=[sys.executable, "-c", reviewer])

    def events(self):
        return nr._read_journal(self.state/"journal.jsonl")[0]

    def lose_mixed_command(self):
        # A local rule drops a valid read action but keeps the development gain.
        signature = 'def _owner_command(text: str) -> tuple[str | None, str]:'
        self.bad = self.good + [dict(path=self.good[0]["path"], old=signature,
            new=signature+'\n    if text.lower() == "show projekty": return None, ""')]

    def run_delta_repair(self, revert_all=False, verdict=VETO, rebuild=False):
        self.approve()
        first = self.bad
        correction = [dict(edit, old=edit["new"], new=edit["old"])
                      for edit in (first if revert_all else first[-1:])]
        if rebuild:
            correction = self.good[:1]
        requests = []
        def bridge(argv, **kwargs):
            env = kwargs["env"]
            n = int(env["NESTRA_CLIMB_TRIAL"])
            who = env["NESTRA_CLIMB_AUTHOR"]
            requests.append((who, kwargs["stdin_text"]))
            if who == "neon":
                reply = json.dumps(dict(strategy="matching", edits=first if n == 1 else correction))
            else:
                reply = verdict if n == 1 else APPROVE
            label = who.upper()
            return nr.BoundedResult(0, f"=== {label} RESPONSE ===\n{reply}\n=== END {label} RESPONSE ===",
                                    "", 0.1, None, False, None)
        with patch.object(nr, "_notify_run_event"), patch.object(nr, "_run_bounded_argv", side_effect=bridge):
            code, result = nr.execute_run(state_dir=self.state, is_resume=False)
        return code, result, requests

    def test_full_rebuild_discloses_only_editable_parent_files(self):
        self.plan["climb"]["context_policy"] = "full"
        self._multi_action_rebuild()

    def test_multi_action_rewrite_is_discarded_before_fresh_scoped_repair(self):
        self._multi_action_rebuild()

    def _multi_action_rebuild(self):
        self.lose_mixed_command()
        self.bad[-1]["new"] += '\n    if text.lower() == "show idee": return None, ""'
        code, result, requests = self.run_delta_repair(
            verdict="CHALLENGE_VERDICT: FIX_REQUIRED regression", rebuild=True)
        view = result["climb"]
        self.assertEqual([x["outcome"] for x in view["trials"]], ["challenge", "kept"])
        self.assertEqual([who for who, _ in requests], ["neon", "astra"] * 2)
        prompt = requests[2][1]
        self.assertIn("clean parent", prompt)
        self.assertIn("Show projekty", prompt)
        experiment, = view["experiments"]
        self.assertEqual((experiment["mode"], experiment["signal"]), ("repair", "route_loss"))
        self.assertIn("mandatory correction", prompt)
        self.assertIn("Show idee", prompt)
        self.assertIn("def _owner_command", prompt)
        self.assertIn("skill/scripts/nestra_chat.py", prompt)
        self.assertNotIn('"skill/scripts/nestra_agent_tools.py":', prompt)
        self.assertNotIn('"skill/scripts/nestra_shared_folders.py":', prompt)
        self.assertNotIn("rejected_diff", prompt)
        self.assertNotIn("edit only its added lines", prompt.lower())
        original, repair = [e for e in self.events() if e["event"] == "CLIMB_TRIAL"]
        call = [e for e in self.events() if e["event"] == "CLIMB_CALL"][2]
        self.assertEqual(call["rejected_sha"], original["candidate_sha"])
        self.assertEqual(call["edit_base_sha"], original["parent"])
        self.assertEqual(repair["parent"], original["parent"])
        self.assertFalse(hc.replay(self.state, 2)["cases"])
        self.assertEqual(sum(e["event"] == "CLIMB_HOLDOUT" for e in self.events()), 1)

    def test_command_loss_restored_and_reviewed(self):
        self.lose_mixed_command()
        code, result, requests = self.run_delta_repair(verdict="CHALLENGE_VERDICT: FIX_REQUIRED regression")
        self.assertEqual(code, 0, result)
        view = result["climb"]
        blocked, corrected = view["review_checks"]
        self.assertEqual(blocked["cases"], [dict(id="cmd-show-projekty", message="Show projekty",
                                                 expected="list_projects", actual="chat")])
        self.assertEqual((blocked["evidence"], corrected["repair_of"], corrected["outcome"]),
                         ("reproduced", 1, "kept"))
        self.assertIn("Preserve that full product", requests[0][1])
        self.assertIn('"expected": "list_projects", "actual": "chat"', requests[2][1])
        self.assertEqual([a for a,_ in requests], ["neon","astra","neon","astra"])
        self.assertIn("expected list_projects, got chat", "\n".join(hc.call_lines(view)))
        self.assertIn("list_projects → chat", chat.format_climb_status_reply(view, polish=True, trial=1))
        self.assertEqual(sum(e["event"] == "CLIMB_HOLDOUT" for e in self.events()), 1)
        self.assertEqual(hc.replay(self.state, 1)["cases"], blocked["cases"])
        self.assertFalse(hc.replay(self.state, 2)["cases"])

    def test_v2_replay_stays_signed_current_suite_is_diagnostic(self):
        self.lose_mixed_command()
        spec = self.plan["climb"]
        spec.update(review_policy=checks.FOCUSED, review_suite_sha256=checks.suite_digest(checks.FOCUSED))
        code, result, requests = self.run_delta_repair(verdict="CHALLENGE_VERDICT: FIX_REQUIRED regression")
        self.assertEqual((code, result["reason"]), (nr.EXIT_BLOCKED, "veto_unconfirmed"))
        self.assertEqual(len(requests), 2)
        self.assertNotIn("cmd-show-projekty", requests[1][1])
        original = self.events()
        recorded = hc.replay(self.state, 1)
        self.assertEqual((recorded["checked"], recorded["cases"]), (37, []))
        diagnostic = hc.replay(self.state, 1, current_suite=True)
        self.assertTrue(diagnostic["diagnostic_only"])
        self.assertEqual(diagnostic["recorded_policy"], checks.FOCUSED)
        self.assertEqual(diagnostic["cases"][0]["id"], "cmd-show-projekty")
        self.assertEqual(original, self.events())

    def test_complete_reversion_is_reported_without_review_or_holdout(self):
        code, result, requests = self.run_delta_repair(revert_all=True)
        self.assertEqual((code, result["reason"]), (nr.EXIT_BLOCKED, "repair_failed"))
        self.assertEqual([x[0] for x in requests], ["neon", "astra", "neon"])
        view = result["climb"]
        self.assertEqual(hc.repair_failure(view), "empty_repair")
        self.assertIn(hc.failure_hint("empty_repair"), list(hc.call_lines(view)))
        self.assertIn("cofnęła", hc.failure_hint("empty_repair", True))
        self.assertEqual(view["best"], view["baseline"])
        self.assertFalse(any(e["event"] == "CLIMB_HOLDOUT" for e in self.events()))

    def test_delta_repair_carries_only_scoped_changes_and_rechecks_full_result(self):
        code, result, requests = self.run_delta_repair()
        self.assertEqual(code, 0, result)
        self.assertTrue(result["climb"]["verified"])
        self.assertEqual([x[0] for x in requests], ["neon", "astra"]*2)
        self.assertIn("one function", requests[0][1])
        self.assertNotIn("idea-toolbar", requests[0][1])
        for guard in self.plan["climb"]["guards"]:
            self.assertIn(guard, requests[0][1])
            self.assertIn(guard, requests[1][1])
        self.assertIn("incremental optimization", requests[1][1])
        self.assertIn("idea-toolbar", requests[1][1])
        self.assertIn("against the rejected version", requests[2][1])
        self.assertNotIn("complete replacement", requests[2][1])
        self.assertNotIn("rejected_diff", requests[3][1])
        self.assertIn("kontynuuj", requests[3][1])
        self.assertNotIn("message.startswith", requests[3][1])
        entries = self.events()
        original, repair = [e for e in entries if e["event"] == "CLIMB_TRIAL"]
        self.assertEqual(original["parent"], repair["parent"])
        self.assertEqual(fx._git(self.repo, ["rev-parse", repair["candidate_sha"]+"^"]), original["parent"])
        self.assertEqual(fx._git(self.repo, ["diff", "--name-only", repair["parent"], repair["candidate_sha"]]),
                         self.good[0]["path"])
        calls = [e for e in entries if e["event"] == "CLIMB_CALL"]
        self.assertEqual(calls[2]["edit_base_sha"], original["candidate_sha"])
        self.assertEqual(calls[3]["source_sha"], repair["candidate_sha"])
        self.assertEqual(sum(e["event"] == "CLIMB_HOLDOUT" for e in entries), 1)
        self.assertEqual(hc.replay(self.state,2)["checked"], len(checks.CASES))
        self.assertEqual(hc.replay(self.state,2)["cases"], [])
        with self.assertRaisesRegex(ValueError, "candidate_changed"):
            hc._repair_sources(self.repo, repair["candidate_sha"], self.plan["climb"], {}, original["candidate_sha"])
        with self.assertRaisesRegex(ValueError, "immutable_path"):
            hc._repair_sources(self.repo, original["parent"], self.plan["climb"], {}, original["candidate_sha"])

    def test_previous_policy_replay_and_new_policy_downgrade(self):
        spec = self.plan["climb"]
        spec["review_policy"] = checks.LEGACY
        spec["objective_sha256"] = hc._spec_hash(spec)
        with self.assertRaisesRegex(ValueError, "review_suite_changed"):
            hc.validate(self.plan)
        spec["project_id"], spec["project_uid"], spec["node_id"] = hc.cli_identity(self.repo)
        spec["review_suite_sha256"] = checks.suite_digest(checks.LEGACY)
        spec["objective_sha256"] = hc._spec_hash(spec)
        self.assertEqual(hc.preflight(self.repo,self.plan)["public_cases"], 23)
        self.assertNotIn("one function", hc._proposal_prompt(self.plan, 80, [], 0, False, False))

    def test_v1_replacement_ledger_and_archive_projection(self):
        self.plan["climb"].update(review_policy=checks.LEGACY,
                                  review_suite_sha256=checks.suite_digest(checks.LEGACY))
        self.approve()
        code, result = self.execute()
        self.assertEqual(code, 0, result)
        self.assertFalse(result["climb"]["cross_review"]["separated"])  # custom test providers
        self.assertEqual(hc.replay(self.state, 2)["checked"], 23)
        entries = self.events()
        self.assertEqual([e.get("repair_of") for e in entries if e["event"] == "START"], [None, 1])
        # Model a historical built-in run in memory only. Leave the actual ledger intact.
        for event in entries:
            if event["event"] == "CLIMB_CALL":
                self.assertNotIn("edit_base_sha", event)
                self.assertNotIn("rejected_sha", event)
                event["bridge"] = hc._BRIDGES[event["author"]][0]
        approval = json.loads((self.state / "approval.json").read_text())
        self.assertTrue(hc._review_evidence(approval, entries)["separated"])
        self.assertFalse(hc.snapshot(self.state)["cross_review"]["separated"])

    def test_repair_recheck_and_single_holdout(self):
        self.approve()
        code, result = self.execute()
        self.assertEqual(code, 0, result)
        view = result["climb"]
        a,b = view["review_checks"]
        self.assertEqual((a["evidence"],a["verdict"],a["outcome"]), ("reproduced","veto","challenge"))
        self.assertEqual(a["cases"][0]["id"], "folder-sort")
        self.assertEqual((b["repair_of"], b["verdict"],b["outcome"]), (1,"approved","kept"))
        self.assertTrue(view["verified"])
        self.assertFalse(view["cross_review"]["separated"])  # scripted providers
        self.assertEqual([x["author"] for x in view["calls"]], ["neon","astra"]*2)
        self.assertEqual(view["trials"][0]["before"], view["trials"][1]["before"])
        self.assertEqual(view["efficiency"]["calls"], 4)
        self.assertIn("folder-sort", (self.state/"evidence/digest.md").read_text())
        events = self.events()
        for polish, expected in [(True, "Poprawka próby #1"), (False, "Repair of trial #1")]:
            self.assertIn(expected, chat.format_climb_status_reply(view, polish=polish, trial=2))
            self.assertIn("Add sorting", chat.format_climb_status_reply(view, polish=polish, trial=1))
        self.assertEqual(hc.replay(self.state, 1)["cases"], a["cases"])
        self.assertEqual(hc.replay(self.state, 2)["cases"], [])
        self.assertEqual(self.events(), events)
        self.assertEqual(sum(e["event"]=="CLIMB_HOLDOUT" for e in events), 1)
        self.assertTrue(self.execute(resume=True)[1]["noop"])
        self.assertEqual(events,self.events())

    def test_empty_slot_blocks_even_with_model_approval(self):
        self.approve(1)
        code, result = self.execute(APPROVE)
        self.assertEqual(code,nr.EXIT_BLOCKED)
        self.assertEqual(result["reason"],"repair_limit")
        self.assertEqual(result["climb"]["review_checks"][0]["outcome"],"guard")
        self.assertEqual(result["sessions_used"],1)
        self.assertFalse(any(e["event"]=="CLIMB_HOLDOUT" for e in self.events()))

    def test_unreproduced_objection_blocks(self):
        self.approve()
        _, result = self.execute(clean=True)
        self.assertEqual(result["reason"],"veto_unconfirmed")
        self.assertEqual(result["sessions_used"],1)
        self.assertEqual(result["climb"]["review_checks"][0]["evidence"],"unconfirmed")

    def test_repair_does_not_repeat_or_advance_best(self):
        self.approve(4)
        code,result = self.execute(bad_repair=True)
        self.assertEqual(code, nr.EXIT_BLOCKED)
        self.assertEqual((result["reason"],result["sessions_used"]), ("repair_failed",2))
        self.assertEqual(result["climb"]["best"],result["climb"]["baseline"])
        self.assertIsNone(result["climb"]["holdout"])

    def test_crash_after_veto_replays_once(self):
        self.approve()
        append = nr._append_journal_entry
        def crash(path, entry):
            append(path,entry)
            if entry.get("failure")=="review_veto":
                raise KeyboardInterrupt
        with patch.object(nr,"_append_journal_entry",side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                self.execute()
        code,result=self.execute(resume=True)
        self.assertEqual(code,0,result)
        self.assertEqual(len(result["climb"]["calls"]),4)
        self.assertEqual(result["climb"]["review_checks"][1]["repair_of"],1)

    def test_crash_after_approval_of_failed_probe_recovers_guard_and_repairs_once(self):
        self.approve()
        append = nr._append_journal_entry
        def crash(path, entry):
            append(path, entry)
            if entry.get("stage") == "review" and entry["failure"] is None:
                raise KeyboardInterrupt
        with patch.object(nr, "_append_journal_entry", side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                self.execute(APPROVE)
        code, result = self.execute(APPROVE, resume=True)
        self.assertEqual(code, 0, result)
        view = result["climb"]
        self.assertEqual([x["outcome"] for x in view["trials"]], ["guard", "kept"])
        self.assertIsNotNone(view["trials"][0]["score"])
        self.assertEqual(len(view["calls"]), 4)
        self.assertEqual(sum(e["event"] == "CLIMB_HOLDOUT" for e in self.events()), 1)

    def test_mismatched_case_does_not_confirm_a_reviewers_claim(self):
        self.approve()
        _, result = self.execute(VETO.replace("folder-sort", "project-settings"))
        self.assertEqual(result["reason"],"veto_unconfirmed")
        self.assertEqual(result["sessions_used"],1)
        self.assertIsNone(result["climb"]["holdout"])

    def test_repair_crash_cannot_grant_a_third_trial(self):
        self.approve(4)
        append = nr._append_journal_entry
        def crash(path, entry):
            append(path,entry)
            if entry["event"]=="START" and entry["attempt"]==2:
                raise KeyboardInterrupt
        with patch.object(nr,"_append_journal_entry",side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                self.execute()
        _,result=self.execute(resume=True)
        self.assertEqual(result["reason"],"repair_failed")
        self.assertEqual(len(result["climb"]["calls"]),2)
        self.assertEqual(result["sessions_used"],2)
        self.assertIsNone(result["climb"]["holdout"])

    def _later_veto(self, verdict):
        self.plan["climb"]["target"] = 98
        self.approve()
        self.lose_mixed_command()
        worker = f"""
import os,json
n=int(os.environ["NESTRA_CLIMB_TRIAL"])
print(json.dumps(dict(strategy="matching", edits={self.good[:1]!r} if n==1 else {self.bad[1:]!r})))
"""
        reviewer = f"""
import os
print({APPROVE!r} if os.environ["NESTRA_CLIMB_TRIAL"]=="1" else {verdict!r})
"""
        with patch.object(nr, "_notify_run_event"):
            _, result = nr.execute_run(state_dir=self.state, is_resume=False,
                    worker_argv=[sys.executable, "-c", worker],
                    challenge_argv=[sys.executable, "-c", reviewer])
        self.assertEqual([t["outcome"] for t in result["climb"]["trials"]],
                         ["kept", "guard" if verdict == APPROVE else "challenge"])
        return result

    def test_guard_after_approval_at_search_deadline_keeps_only_approved_parent(self):
        log = hc._Run.log
        def expire_search(run, event, **fields):
            log(run, event, **fields)
            if event == "CLIMB_CALL" and fields["attempt"] == 2 and fields["stage"] == "review":
                run.mono_end = hc.time.monotonic() + run.spec["reserve_s"]
        with patch.object(hc._Run, "log", expire_search):
            self._later_veto(APPROVE)
        first, rejected = [e for e in self.events() if e["event"] == "CLIMB_TRIAL"]
        self.assertNotEqual(first["candidate_sha"], rejected["candidate_sha"])
        self.assertEqual([e["head"] for e in self.events() if e["event"] == "CLIMB_HOLDOUT"],
                         [first["candidate_sha"]])

    def test_reproduced_last_slot_regression_checks_only_previous_approved_gain(self):
        result = self._later_veto("CHALLENGE_VERDICT: FIX_REQUIRED regression cmd-show-projekty")
        view = result["climb"]
        self.assertEqual(view["best"], view["trials"][0]["score"])
        first, rejected = [e for e in self.events() if e["event"] == "CLIMB_TRIAL"]
        self.assertEqual(first["candidate_sha"], rejected["parent"])
        self.assertNotEqual(first["candidate_sha"], rejected["candidate_sha"])
        self.assertEqual([e["head"] for e in self.events() if e["event"] == "CLIMB_HOLDOUT"],
                         [first["candidate_sha"]])
        self.assertEqual(view["cross_review"]["decision"], "approved")

    def test_unrelated_last_slot_veto_cannot_use_earlier_approval(self):
        result = self._later_veto("CHALLENGE_VERDICT: FIX_REQUIRED scope")
        self.assertEqual(result["status"], "BLOCKED")
        self.assertFalse(any(e["event"] == "CLIMB_HOLDOUT" for e in self.events()))

    def test_non_gains_and_crash_keep_prior_gain_and_author_rotation(self):
        self.plan["climb"]["target"] = 98
        self.approve(3)
        crash = dict(self.bad[-1], new=self.bad[-1]["old"] + "\n    raise RuntimeError()")
        worker = f"""
import os,json,sys
n=int(os.environ["NESTRA_CLIMB_TRIAL"])
assert "rejected_diff" not in sys.stdin.read()
print(json.dumps(dict(strategy="matching", edits={[self.good, self.bad[-1:], [crash]]!r}[n-1])))
"""
        with patch.object(nr, "_notify_run_event"):
            code, result = nr.execute_run(state_dir=self.state, is_resume=False,
                    worker_argv=[sys.executable, "-c", worker],
                    challenge_argv=[sys.executable, "-c", f"print({APPROVE!r})"])
        self.assertEqual(code, 0, result)
        view = result["climb"]
        self.assertEqual([(t["author"], t["outcome"]) for t in view["trials"]],
                         [("neon", "kept"), ("astra", "noise"), ("neon", "guard")])
        self.assertEqual([x["trial"] for x in view["review_checks"]], [1])
        self.assertTrue(view["verified"])
        self.assertEqual(sum(e["event"] == "CLIMB_HOLDOUT" for e in self.events()), 1)

    def test_crash_specific_to_public_case_rejects_candidate_without_review(self):
        self.bad[-1]["new"] = self.bad[-1]["new"].split("return {")[0] + "raise RuntimeError()"
        self.approve(1)
        code, result = self.execute()
        self.assertEqual(code, 0, result)
        view = result["climb"]
        self.assertEqual(view["trials"][0]["outcome"], "guard")
        self.assertGreater(view["trials"][0]["score"], view["baseline"])
        self.assertEqual(view["best"], view["baseline"])
        self.assertEqual(view["review_checks"], [])
        self.assertEqual([c["stage"] for c in view["calls"]], ["propose"])
        self.assertIsNone(view["holdout"])

    def test_real_wire_snapshots_through_swift(self):
        self.approve()
        code, result = self.execute()
        self.assertEqual(code, 0, result)
        state, approval = nr._load_and_verify_approval(self.state)
        events = self.events()
        frames = [hc._fold(approval, events[:i])[0] for i in range(1, len(events) + 1)]
        source = (Path(__file__).resolve().parents[1] / "apps/NestraMobile/Packages/NestraCore"
                  / "Sources/NestraCore/HillClimbModels.swift")
        main = self.root / "main.swift"
        main.write_text("""
import Foundation
let frames = try JSONDecoder().decode([ClimbSnapshot].self, from: FileHandle.standardInput.readDataToEndOfFile())
precondition(frames.allSatisfy { $0.objective.usesEvidenceReview })
precondition(frames.contains { $0.repairs(ofTrial: 1).first?.isPending == true })
let last = frames.last!
precondition(last.reviewCheck(forTrial: 1)?.isReproduced == true)
precondition(last.reproducedReviewCaseIds == ["folder-sort"])
precondition(last.repairs(ofTrial: 1).first?.isKept == true)
precondition(last.crossReview?.independent == false)
""", encoding="utf-8")
        probe = self.root / "check-wire"
        subprocess.run(["swiftc", source, main, "-o", probe], check=True, timeout=90)
        subprocess.run([probe], input=json.dumps(frames), text=True, check=True, timeout=10, cwd=self.root)

    def test_changed_suite_fails_closed(self):
        self.approve()
        with patch.dict(checks.CASES, {"new": "New probe"}):
            with self.assertRaisesRegex(ValueError,"review_suite_changed"):
                hc.check_profile(self.repo,self.plan)
