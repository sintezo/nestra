"""Contract, real Git persistence, process boundaries and recovery for the climb runner."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill" / "scripts"))
import nestra_agent_tools as tools
import nestra_climb as hc
import nestra_run as nr


class ClimbTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "project"
        self.state = self.root / "state"
        self.repo.mkdir()
        self.git("init", "--quiet")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        (self.repo/"answer.py").write_text("value = 10\n")
        (self.repo/"fixture.py").write_text("hidden")
        self.git("add", ".")
        self.git("commit", "-qm", "Start")
        self.profile = dict(profile="routing", metric="accuracy", unit="%", direction="max",
                            target=40, min_delta=2, guards=["All safety cases"], sampling="fixed_baseline",
                            immutable_paths=["fixture.py"], allowed_scope=["answer.py"], evaluator_sha256="b"*64)
        self.readings = []
        self.evaluator = SimpleNamespace(profile=lambda *args: self.profile, measure=self.measure)
        modules = patch.dict(sys.modules, {"nestra_climb_eval": self.evaluator})
        modules.start()
        self.addCleanup(modules.stop)
        self.worker = self.fixture_worker(hc.AUTHORS)
        self.critic = [sys.executable, "-c", "print('CHALLENGE_VERDICT: APPROVE')"]
        self.plan = hc.make_plan(self.repo, "demo", "proj_1", "node_1", "Improve accuracy", max_trials=4, authors=hc.AUTHORS)

    @staticmethod
    def fixture_worker(authors):
        return [sys.executable, "-c", "authors = " + repr(authors) + "\n" + """
import os, json
from pathlib import Path
assert not Path('fixture.py').exists()
n = int(os.environ['NESTRA_CLIMB_TRIAL'])
assert os.environ['NESTRA_CLIMB_AUTHOR'] == authors[(n-1) % len(authors)]
print(json.dumps({'strategy':['parsing','matching','ordering','algorithm'][n-1],
  'edits':[{'path':'answer.py','old':Path('answer.py').read_text().strip(),
            'new':'value = '+str([25,15,99,40][n-1])}]}))
"""]

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def measure(self, repo, tree, spec, *, holdout, timeout_s):
        self.assertGreater(timeout_s, 0)
        value = int((tree / "answer.py").read_text().split("=")[1])
        self.readings.append((holdout, value))
        return {"score": value, "passed": value != 99}

    def approve(self):
        f = self.repo / "plan.json"
        f.write_text(json.dumps(self.plan))
        self.approval = nr.approve_plan(self.repo, f, run_id="demo", state_dir=self.state)
        self.wt = Path(self.approval["worktree_path"])

    def execute(self, resume=False):
        with patch.object(nr, "_notify_run_event"):
            return nr.execute_run(state_dir=self.state, worker_argv=self.worker,
                                  challenge_argv=self.critic, is_resume=resume)

    def test_performance_evidence_is_tied_to_its_score_and_verification(self):
        orig = self.measure
        def read(*args, **kwargs):
            result = orig(*args, **kwargs)
            result["app_performance"] = dict(scenario="app_chat", source="host_sandbox", samples=20,
                p50_ms=1, p95_ms=result["score"], phases_ms={"host":1,"private":2}, verified=True)
            return result
        self.evaluator.measure = read
        self.approve()
        self.assertEqual(self.execute()[0], 0)
        snap = hc.snapshot(self.state)
        for key in ("app_baseline", "app_performance", "app_holdout"):
            self.assertFalse(snap[key]["verified"])
            self.assertEqual(snap[key]["phases_ms"], {"host": 1})
        self.assertEqual(snap["app_performance"]["p95_ms"], snap["best"])
        for bad in (dict(samples=0), dict(p50_ms=99), dict(p95_ms=999), dict(source="/private/path")):
            with self.assertRaises(RuntimeError):
                hc._app_sample({**snap["app_performance"], **bad}, snap["best"])

    def test_missing_worker_reports_stopped(self):
        self.approve()
        self.worker = [str(self.root / "no-such-worker")]
        self.execute()
        events = (self.state / "evidence" / "events_climb.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(events[-1])["phase"], "stopped")

    def test_activity_arrives_before_worker_answer_without_resetting_consent(self):
        import nestra_ui as ui
        import threading
        import time

        self.assertEqual(self.plan["limits"]["session_s"], self.plan["limits"]["wall_s"])
        self.assertIsNone(nr.parse_args(["run", "--state-dir", str(self.state)]).idle_timeout_seconds)
        self.assertEqual(nr.parse_args(["resume", "--state-dir", str(self.state),
                                      "--idle-timeout-seconds", "42"]).idle_timeout_seconds, 42)
        self.approve()
        signal = self.root / "observed"
        self.worker = [sys.executable, "-c", """
import json, sys, time
from pathlib import Path
for kind in ("planning", "tool"):
    print(json.dumps({"event":"step_update","step_update":{"step_type":kind,
        "state":"ACTIVE","text_delta":"PRIVATE_CONTENT","tool_name":"PRIVATE_CONTENT"}}), flush=True)
until = time.monotonic() + 5
while not Path(sys.argv[1]).exists() and time.monotonic() < until:
    time.sleep(.02)
print("invalid")
""", str(signal)]
        observed = []
        def listen():
            until = time.monotonic() + 5
            while time.monotonic() < until:
                steps = ui.read_live_worker_activity(self.state)
                if steps and "Tool activity" in steps[-1]["summary"]:
                    observed.append((steps, hc.snapshot(self.state)["calls"]))
                    signal.touch()
                    return
                time.sleep(.02)

        listener = threading.Thread(target=listen)
        listener.start()
        with patch.object(nr, "_run_bounded_argv", wraps=nr._run_bounded_argv) as invoke:
            self.execute()
        listener.join()
        self.assertTrue(observed)
        steps, calls = observed[0]
        self.assertEqual(calls, [])
        self.assertEqual(steps[-1]["actor"], "Astra")
        self.assertIn("Planning", str(steps))
        self.assertIn("1 tool events", steps[-1]["summary"])
        self.assertNotIn("PRIVATE_CONTENT", (self.state / "evidence/events_climb.jsonl").read_text())
        self.assertEqual(invoke.call_args_list[0].kwargs["idle_timeout_seconds"], nr.idle_window(approved_session_s=json.loads(
            (self.state / "approval.json").read_text())["plan_snapshot"]["limits"]["session_s"]))

    def test_trial_history_and_final_holdout(self):
        self.approve()
        code, result = self.execute()
        self.assertEqual(code, 0, result)
        view = hc.snapshot(self.state)
        self.assertEqual(view["reason"], "target")
        self.assertTrue(view["verified"])
        self.assertEqual([row["outcome"] for row in view["trials"]], ["kept","regression","guard","kept"])
        self.assertEqual([row["after"] for row in view["trials"]], [25,25,25,40])
        self.assertEqual([(a["kept"], a["gain"]) for a in view["agents"]], [(1,15),(1,15)])
        self.assertEqual(self.readings, [(False,n) for n in (10,25,15,99,40)]+[(True,10),(True,40)])
        self.assertEqual((self.repo/"answer.py").read_text(), "value = 10\n")
        self.assertEqual((self.wt/"answer.py").read_text(), "value = 40\n")
        self.assertEqual(self.git("rev-parse","refs/nestra/runs/demo/trial-4^"),
                         self.git("rev-parse","refs/nestra/runs/demo/trial-1"))
        self.assertEqual(nr.get_status(self.state)["climb"], view)
        self.assertEqual(nr.get_status(self.state)["sessions_used"], 4)
        evidence = self.state/"evidence"
        self.assertEqual(json.loads((evidence/"digest.json").read_text())["climb"], view)
        chart = (evidence/"digest.html").read_text()
        self.assertIn("<svg", chart)
        self.assertIn("#3 · astra · guard", chart)
        self.assertIn("+15 pp", chart)
        self.assertIn("final reviewer astra", chart)
        self.assertNotIn(str(self.root), json.dumps(view))
        self.assertTrue(self.execute(True)[1]["noop"])
        self.assertEqual(hc.snapshot(self.state), view)
        hc.control(self.state, "keep", view["seq"])
        self.assertEqual(hc.snapshot(self.state)["decision"], "keep")
        with self.assertRaises(ValueError):
            hc.control(self.state, "discard", view["seq"])

    def test_reject_stale_profile_and_v06_downgrade(self):
        self.assertEqual(tools.evaluate_plan_execution_gate(self.plan)["execution_gate"], "ready")
        for version in ("0.6","1"):
            with self.assertRaises(ValueError):
                nr.normalize_and_validate_plan(dict(self.plan,schema_version=version))
        modified = copy.deepcopy(self.plan)
        modified["climb"]["target"] += 1
        with self.assertRaises(ValueError):
            nr.normalize_and_validate_plan(modified)
        modified = copy.deepcopy(self.plan)
        modified["criteria"][0]["check"] = ["echo", "ok"]
        self.assertEqual(tools.evaluate_plan_execution_gate(modified)["execution_gate"], "manual_review_required")
        self.approve()
        self.profile.update(evaluator_sha256="c"*64)
        self.assertEqual(self.execute()[0], nr.EXIT_BLOCKED)
        self.assertFalse(self.readings)

    def test_gate_requires_complete_normalized_plan(self):
        for section, key, value in (("permissions", "allow_production_actions", True),
                                    ("limits", "session_s", -10)):
            invalid = copy.deepcopy(self.plan)
            invalid[section][key] = value
            self.assertEqual(tools.evaluate_plan_execution_gate(invalid)["execution_gate"],
                             "manual_review_required")

    def test_cancel_during_owner_finish_does_not_verify(self):
        self.approve()
        def finish_then_cancel(repo, tree, spec, **kw):
            frame = hc.snapshot(self.state)
            if kw["holdout"]:
                self.assertTrue(frame["verifying"])
                self.assertIsNone(frame["pending"])
                with self.assertRaises(ValueError):
                    hc.control(self.state, "finish", frame["seq"])
                hc.control(self.state, "cancel", frame["seq"])
            elif len(self.readings) == 2:
                hc.control(self.state, "finish", frame["seq"])
            return self.measure(repo, tree, spec, **kw)
        self.evaluator.measure = finish_then_cancel
        self.assertEqual(self.execute()[0], nr.EXIT_INTERRUPTED)
        view = hc.snapshot(self.state)
        self.assertEqual(view["reason"], "cancelled")
        self.assertFalse(view["verified"])
        self.assertEqual(sum(h for h, _ in self.readings), 1)

    def test_pause_preserves_failed_strategy_history(self):
        self.worker[-1] = self.worker[-1].replace("25,15,99,40", "11,12,9,40").replace("'algorithm'", "'parsing'")
        self.approve()
        def pause(repo, tree, spec, **kw):
            if len(self.readings) == 2:
                hc.control(self.state, "pause", hc.snapshot(self.state)["seq"])
            return self.measure(repo, tree, spec, **kw)
        self.evaluator.measure = pause
        self.assertEqual(self.execute()[0], nr.EXIT_INTERRUPTED)
        self.evaluator.measure = self.measure
        self.assertEqual(self.execute(True)[0], nr.EXIT_OK)
        view = hc.snapshot(self.state)
        self.assertEqual(view["best"], 10)
        self.assertEqual(view["trials"][-1]["hypothesis"], "Repeated strategy")
        self.assertNotIn((False, 40), self.readings)

    def test_immutable_file_proposal_blocks(self):
        self.approve()
        self.worker[-1] = self.worker[-1].replace("'path':'answer.py'", "'path':'fixture.py'")
        self.assertEqual(self.execute()[0], nr.EXIT_BLOCKED)
        self.assertEqual(hc.snapshot(self.state)["reason"], "immutable_path")
        self.assertEqual((self.wt/"fixture.py").read_text(), "hidden")

    def test_infrastructure_retry_not_a_loss(self):
        self.approve()
        def fail(repo, tree, spec, **kw):
            if self.readings:
                self.readings.append(None)
                raise RuntimeError("offline")
            return self.measure(repo, tree, spec, **kw)
        self.evaluator.measure = fail
        self.assertEqual(self.execute()[0], nr.EXIT_BLOCKED)
        view = hc.snapshot(self.state)
        self.assertEqual(view["agents"][0]["infra"], 1)
        self.assertEqual(view["agents"][0]["valid"], 0)
        self.assertEqual(len(self.readings), 3)

    def test_adaptive_noise_changes_hypothesis_on_second_slot_only(self):
        import nestra_climb_chat as chat
        spec = self.plan["climb"]
        spec["max_trials"] = self.plan["limits"]["sessions"] = 2
        spec["objective_sha256"] = hc._spec_hash(spec)
        self.worker[-1] = self.worker[-1].replace("25,15,99,40", "11,40,99,40").replace(
            "'matching'", "'ordering'").replace("print(json.dumps", """
import sys
prompt = sys.stdin.read()
assert ("Development experiment" in prompt) == (n == 2)
if n == 2:
    assert 'Primary (ordering)' in prompt and 'Rival (validation)' in prompt
    assert '"threshold": 2' in prompt
print(json.dumps""")
        self.approve()
        code, result = self.execute()
        self.assertEqual(code, 0, result)
        view = result["climb"]
        experiment, = view["experiments"]
        self.assertEqual((experiment["trial"], experiment["signal"], experiment["direction"],
                          experiment["result"]), (2, "noise", "ordering", "gain"))
        self.assertIn("Hipoteza", chat.format_climb_status_reply(view, polish=True))
        self.assertIn("Hypothesis", chat.format_climb_status_reply(view, polish=False, trial=2))
        self.assertIn("Alternative", "\n".join(hc.call_lines(view)))
        self.assertTrue(view["verified"])
        self.assertEqual([x["stage"] for x in view["calls"]], ["propose", "propose", "final"])
        self.assertEqual(hc.snapshot(self.state)["experiments"], view["experiments"])
        self.assertEqual(sum(e["event"] == "CLIMB_HOLDOUT" for e in
                             nr._read_journal(self.state / "journal.jsonl")[0]), 1)

    def test_relabelled_copy_not_measured_and_no_patience_reset(self):
        self.worker[-1] = self.worker[-1].replace("25,15,99,40", "11,11,11,40")
        self.approve()
        code, result = self.execute()
        self.assertEqual(code, 0)
        view = result["climb"]
        self.assertEqual(view["reason"], "plateau")
        self.assertEqual(self.readings, [(False, 10), (False, 11)])
        self.assertEqual([e["result"] for e in view["experiments"]], ["duplicate", "duplicate"])
        self.assertEqual(view["experiments"][-1]["signal"], "noise")
        self.assertEqual(view["next_study"]["misses"], 1)
        self.assertEqual(sum(a["attempts"] for a in view["agents"]), 3)
        self.assertEqual(sum(a["valid"] for a in view["agents"]), 1)
        self.assertEqual(hc._prior_misses([self.state], self.plan["climb"]),
                         [dict(strategy="parsing", signal="noise", count=1)])
        self.assertTrue(all("strategy" not in e for e in view["experiments"]))
        self.assertIn("Untested directions", "\n".join(hc.call_lines(view)))
        self.assertFalse(view["verified"])

    def test_opt_in_history_is_aggregated_and_bound_before_approval(self):
        self.worker[-1] = self.worker[-1].replace("25,15,99,40", "11,8,7,40")
        self.approve()
        self.assertEqual(self.execute()[0], 0)
        def plan(*states):
            return hc.make_plan(self.repo, "demo", "proj_1", "node_1", "Improve accuracy", learn_from=states)
        self.assertNotIn("prior_misses", plan()["climb"])
        spec = plan(self.state)["climb"]
        self.assertEqual(sum(x["count"] for x in spec["prior_misses"]), 3)
        self.assertNotIn(str(self.state), json.dumps(spec))
        item = hc.search.decide(dict(trials=[], best=10), spec, hc.HYPOTHESES, 1, None)
        self.assertEqual(item["prior"], 3)
        self.assertNotIn(item["direction"], ("parsing", "matching", "ordering"))
        with self.assertRaisesRegex(ValueError, "duplicate_prior_run"):
            plan(self.state, self.state)
        invalid = plan(self.state)
        invalid["climb"]["prior_misses"][0]["count"] += 1
        with self.assertRaisesRegex(ValueError, "invalid_climb_plan"):
            hc.validate(invalid)
        self.profile["evaluator_sha256"] = "a"*64
        with self.assertRaisesRegex(ValueError, "incompatible_prior_run"):
            plan(self.state)

    def test_legacy_plan_keeps_original_proposal_contract(self):
        spec = self.plan["climb"]
        del spec["search_policy"]
        spec["objective_sha256"] = hc._spec_hash(spec)
        self.worker[-1] = self.worker[-1].replace("print(json.dumps",
            "import sys\nassert 'Development experiment' not in sys.stdin.read()\nprint(json.dumps")
        self.approve()
        code, result = self.execute()
        self.assertEqual(code, 0)
        self.assertNotIn("experiments", result["climb"])

    def test_scoped_research_finds_neighbors_only_in_author_context(self):
        sources = {"main.py": "def match(x): return x\ndef process(x): return match(x)\n",
                   "big.py": "large = '" + "x"*20000 + "'\n"}
        diff = "--- a/main.py\n+++ b/main.py\n@@ -1 +1 @@\n"
        spec = dict(self.plan["climb"], context_policy="compact", max_trials=2)
        view = dict(trials=[dict(trial=1, hypothesis="Refine matching rules", outcome="noise")], best=10)
        experiment = hc.search.decide(view, spec, hc.HYPOTHESES, 2, None)
        priority = hc.search.research(sources, hc.search.changed_lines(diff), experiment)
        self.assertEqual((experiment["touched"], experiment["neighbors"]), (1, 1))
        self.assertEqual(experiment["direction"], "ordering")
        payload, _, _ = hc._author_payload(sources, "match", spec, 2, research=priority)
        self.assertIn("def process", json.loads(payload)[0][2])
        self.assertNotIn("process", json.dumps(experiment))
        self.assertNotIn("main.py", json.dumps(experiment))

    def test_pace_noise_and_outage_are_distinct(self):
        spec = dict(self.plan["climb"], direction="min", target=20, unit="ms",
                    max_trials=2, noise_floor=3)
        row = dict(trial=1, gain=2, hypothesis="Refine matching rules", outcome="kept")
        def decide(best):
            return hc.search.decide(dict(trials=[row], best=best), spec, hc.HYPOTHESES, 2, None)
        self.assertIsNone(decide(22))
        item = decide(60)
        self.assertEqual((item["signal"], item["direction"], item["threshold"]), ("pace", "batching", 3))
        row["outcome"] = "infra"
        self.assertIsNone(decide(60))

    def test_unmeasured_strategy_cannot_blacklist_a_winning_tree(self):
        self.approve()
        self.worker = self.critic = None
        prompts = []
        def bridge(argv, **kwargs):
            env = kwargs["env"]
            n = int(env["NESTRA_CLIMB_TRIAL"])
            who = env["NESTRA_CLIMB_AUTHOR"].upper()
            reply = "CHALLENGE_VERDICT: APPROVE"
            if env["NESTRA_CLIMB_STAGE"] == "propose":
                prompts.append(kwargs["stdin_text"])
                strategy = "parsing" if n < 3 else "validation"
                value = 99 if n == 1 else 40
                reply = json.dumps(dict(strategy=strategy, edits=[
                    dict(path="answer.py", old="value = 10", new=f"value = {value}")]))
            return nr.BoundedResult(0, f"=== {who} RESPONSE ===\n{reply}\n=== END {who} RESPONSE ===",
                                    "", 0.1, None, False, None)
        with patch.object(nr, "_run_bounded_argv", side_effect=bridge):
            code, result = self.execute()
        view = result["climb"]
        self.assertEqual(code, 0, result)
        self.assertTrue(view["verified"])
        self.assertEqual(view["trials"][1]["hypothesis"], "Repeated strategy")
        self.assertEqual(view["trials"][2]["outcome"], "kept")
        self.assertEqual([x["signal"] for x in view["experiments"]], ["guard", "guard"])
        self.assertEqual([x["result"] for x in view["experiments"]], ["unknown", "gain"])
        self.assertIn("Primary (validation)", prompts[2])
        self.assertNotIn("Repeated strategy", prompts[2])
        self.assertEqual(self.readings.count((False, 40)), 1)
        self.assertEqual(hc._prior_misses([self.state], self.plan["climb"]),
                         [dict(strategy="parsing", signal="guard", count=1)])

    def test_recent_misses_outrank_imported_counts_and_caller_preference(self):
        prior = [dict(strategy=key, count=5, signal="noise") for key in ("parsing", "algorithm", "validation")]
        spec = dict(self.plan["climb"], prior_misses=prior)
        view = dict(trials=[], best=10)
        sources = {"main.py": "def match(x): return x\ndef process(x): return match(x)\n"}
        for n in range(1, 4):
            idea = hc.search.decide(view, spec, hc.HYPOTHESES, n, None)
            if n == 1:
                self.assertEqual(idea["direction"], "ordering")
            else:
                hc.search.research(sources, {"main.py": {1}}, idea)
            for key in ("direction", "alternative"):
                self.assertNotIn(idea[key], idea["recent"])
                self.assertNotIn(idea[key], idea["avoid"])
            view["trials"].append(dict(trial=n, hypothesis=hc.HYPOTHESES[idea["direction"]], outcome="noise"))

    def test_pace_research_uses_accepted_line_numbers(self):
        before = "def first(): return 1\ndef second(): return 2\ndef caller(): return second()\n"
        after = "# heading\n\n\n" + before.replace("return 2", "return 3")
        p = self.repo / "main.py"
        p.write_text(before)
        self.git("add", "main.py")
        p.write_text(after)
        diff = self.git("diff", "-U0", "--", "main.py")
        for accepted, text in [(False, before), (True, after)]:
            changed = hc.search.changed_lines(diff, accepted=accepted)
            experiment = dict(direction="parsing", alternative="ordering", signal="pace")
            priority = hc.search.research({"main.py": text}, changed, experiment)
            self.assertEqual(experiment["neighbors"], 1)
            self.assertIn("def caller", priority[0][2])
            self.assertTrue(any("def second" in b[2] for b in priority))

    def test_prior_misses_require_matching_review_and_pipeline_origin(self):
        self.approve()
        spec = self.plan["climb"]
        for diff in (dict(review_policy="evidence_v3"), dict(review_suite_sha256="b"*64)):
            with self.assertRaisesRegex(ValueError, "incompatible_prior_run"):
                hc._prior_misses([self.state], dict(spec, **diff))
        with patch.object(nr, "_load_and_verify_approval", return_value=(
                self.state, dict(self.approval, pipeline_origin="a"*40))):
            with self.assertRaisesRegex(ValueError, "incompatible_prior_run"):
                hc._prior_misses([self.state], spec)

    def test_optional_draft_research_freezes_only_citations_and_typed_methods(self):
        import io
        record = {"DOI": "10.1000/test", "title": ["Search space for automated program repair"],
                  "abstract": "PRIVATE_MODEL_INSTRUCTION"}
        response = json.dumps({"message": {"items": [record]}}).encode()
        with patch.object(hc.search, "build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(response)
            self.plan = hc.make_plan(self.repo, "demo", "proj_1", "node_1", "ConfidentialABC",
                                     research_web=True, max_trials=4, authors=hc.AUTHORS)
            url = opener.return_value.open.call_args[0][0]
            self.assertTrue(url.startswith("https://api.crossref.org/works?"))
            for hidden in ("ConfidentialABC", "proj_1", "answer.py", str(self.repo)):
                self.assertNotIn(hidden, url)
            self.assertNotIn("PRIVATE_MODEL_INSTRUCTION", json.dumps(self.plan))
            self.assertEqual(self.plan["climb"]["research_refs"], {"neighborhood": "10.1000/test"})
            self.worker[-1] = self.worker[-1].replace("25,15,99,40", "11,40,99,40").replace(
                "print(json.dumps", """import sys
prompt = sys.stdin.read()
if n == 2:
    assert "Search sibling implementations" in prompt
    assert "PRIVATE_MODEL_INSTRUCTION" not in prompt and "10.1000" not in prompt
print(json.dumps""")
            self.approve()
            code, result = self.execute()
            self.assertEqual(code, 0, result)
            self.assertIn("https://doi.org/10.1000/test", "\n".join(hc.call_lines(result["climb"])))
            opener.return_value.open.assert_called_once()
        with patch.object(hc.search, "build_opener", side_effect=OSError):
            with self.assertRaisesRegex(ValueError, "research_unavailable"):
                hc.search.bibliography(self.plan["climb"])

    def test_adaptive_hypothesis_switch_survives_interrupted_author(self):
        self.worker[-1] = self.worker[-1].replace("25,15,99,40", "11,12,40,40")
        self.approve()
        append = nr._append_journal_entry
        def crash(path, entry):
            append(path, entry)
            if entry["event"] == "START" and entry["attempt"] == 2:
                raise KeyboardInterrupt
        with patch.object(nr, "_append_journal_entry", side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                self.execute()
        self.assertEqual(hc.snapshot(self.state)["experiments"][0]["result"], "pending")
        code, result = self.execute(True)
        self.assertEqual(code, 0, result)
        first, next_attempt = result["climb"]["experiments"]
        self.assertEqual((first["result"], next_attempt["result"]), ("unknown", "gain"))
        self.assertEqual(first["signal"], next_attempt["signal"])
        self.assertEqual(result["sessions_used"], 3)

    def test_plateau_no_change(self):
        self.approve()
        self.worker[-1] = self.worker[-1].replace("25,15,99,40", "11,8,7,40")
        self.assertEqual(self.execute()[0], 0)
        view = hc.snapshot(self.state)
        self.assertEqual(view["reason"], "plateau")
        self.assertEqual(len(view["trials"]), 3)
        self.assertFalse(view["verified"])

    def test_failed_or_unavailable_review_withholds_recommendation(self):
        self.approve()
        self.critic[-1] = "print('Explanation\\nCHALLENGE_VERDICT: APPROVE')"
        self.assertEqual(self.execute()[0], nr.EXIT_BLOCKED)
        self.assertFalse(hc.snapshot(self.state)["verified"])
        self.assertEqual(hc.snapshot(self.state)["last_failure"], "review_malformed")
        self.assertFalse(any(h for h, _ in self.readings))

    def test_crash_after_decision_before_branch_advance(self):
        self.approve()
        sync = hc._sync
        def crash(app, entries, best):
            if best != app["base_sha"]:
                raise KeyboardInterrupt
            sync(app, entries, best)
        with patch.object(hc, "_sync", crash), self.assertRaises(KeyboardInterrupt):
            self.execute()
        self.assertEqual(hc.snapshot(self.state)["best"],25)
        self.assertEqual((self.wt/"answer.py").read_text(), "value = 10\n")
        self.assertEqual(self.execute(True)[0],0)
        self.assertEqual(len(hc.snapshot(self.state)["trials"]),4)
        self.assertEqual(self.readings.count((False,25)),1)

    def test_holdout_crash_never_replays(self):
        self.approve()
        def crash(repo, tree, spec, **kw):
            if kw["holdout"]:
                raise KeyboardInterrupt
            return self.measure(repo,tree,spec,**kw)
        self.evaluator.measure = crash
        with self.assertRaises(KeyboardInterrupt):
            self.execute()
        self.evaluator.measure = self.measure
        self.assertEqual(self.execute(True)[0],nr.EXIT_BLOCKED)
        self.assertFalse(any(h for h, _ in self.readings))

    def test_pause_resume_and_stale_control(self):
        self.approve()
        def pause(repo, tree, spec, **kw):
            if self.readings:
                seq = hc.snapshot(self.state)["seq"]
                hc.control(self.state, "pause",seq)
                with self.assertRaises(ValueError):
                    hc.control(self.state, "cancel",seq)
            return self.measure(repo,tree,spec,**kw)
        self.evaluator.measure = pause
        self.assertEqual(self.execute()[0],nr.EXIT_INTERRUPTED)
        view = hc.snapshot(self.state)
        self.assertEqual(view["reason"],"paused")
        self.assertEqual(view["trials"][0]["outcome"],"interrupted")
        hc.control(self.state,"resume",view["seq"])
        self.evaluator.measure = self.measure
        self.assertEqual(self.execute(True)[0],0)
        self.assertEqual(hc.snapshot(self.state)["trials"][1]["trial"],2)

    def test_paired_timing_noise_and_negative_gain(self):
        spec = dict(self.plan["climb"],direction="min",sampling="paired_ab",noise_floor=5)
        for scores, outcome in (([91]*5,"kept"),([99]*5,"noise"),([105]*5,"regression"),
                                ([85,85,85,102,107],"noise")):
            self.assertEqual(hc.decide(spec,100,scores,[100]*5)[0],outcome)

    def test_deadline_and_trial_limit(self):
        self.plan["limits"]["deadline_utc"] = "2021-01-01T00:00:00Z"
        self.approve()
        self.assertEqual(self.execute()[0],nr.EXIT_BUDGET)
        self.assertFalse(self.readings)

    def test_cancel_during_search_never_promotes(self):
        self.approve()
        def cancel(repo, tree, spec, **kw):
            if self.readings:
                hc.control(self.state, "cancel", hc.snapshot(self.state)["seq"])
            return self.measure(repo,tree,spec,**kw)
        self.evaluator.measure = cancel
        self.assertEqual(self.execute()[0],nr.EXIT_INTERRUPTED)
        self.assertEqual(hc.snapshot(self.state)["reason"],"cancelled")
        self.assertTrue(self.execute(True)[1]["noop"])
        self.assertEqual(hc.snapshot(self.state)["best"],10)

    def test_finish_reserves_final_verification(self):
        self.approve()
        def finish(repo, tree, spec, **kw):
            if len(self.readings)==2:
                hc.control(self.state, "finish", hc.snapshot(self.state)["seq"])
            return self.measure(repo,tree,spec,**kw)
        self.evaluator.measure = finish
        self.assertEqual(self.execute()[0],0)
        view=hc.snapshot(self.state)
        self.assertEqual((view["best"],view["reason"],view["verified"]),(25,"owner_finish",True))

    def test_single_author_and_failed_hidden_cases(self):
        self.plan["climb"]["authors"] = ["astra"]
        self.plan["climb"]["objective_sha256"] = hc._spec_hash(self.plan["climb"])
        self.worker = self.fixture_worker(["astra"])
        self.approve()
        def worse(repo, tree, spec, **kw):
            result=self.measure(repo,tree,spec,**kw)
            return dict(score=5,passed=True) if kw["holdout"] else result
        self.evaluator.measure=worse
        self.assertEqual(self.execute()[0],nr.EXIT_BLOCKED)
        view=hc.snapshot(self.state)
        self.assertEqual(len(view["agents"]),1)
        self.assertFalse(view["verified"])
        self.assertEqual(view["reason"],"holdout")

    def test_lowest_cost_profile(self):
        self.profile.update(direction="min",unit="ms",metric="latency",target=5,sampling="paired_ab")
        self.plan=hc.make_plan(self.repo, "demo", "proj_1", "node_1", "Reduce latency",max_trials=1)
        self.worker[-1]=self.worker[-1].replace("25,15,99,40", "6,15,99,40")
        self.approve()
        self.assertEqual(self.execute()[0],0)
        view=hc.snapshot(self.state)
        self.assertEqual((view["reason"],view["best"],view["verified"]),("budget",6,True))
        self.assertEqual(sum(h for h,_ in self.readings),12)

    def test_device_revocation_during_scoring_blocks_promotion(self):
        import nestra_auth as auth
        import nestra_gateway as gateway
        directory = self.root / "auth"
        store = auth.DeviceStore(directory)
        reg = gateway.ProjectRegistry(directory).register(project_id="demo",repo_path=self.repo,label="Demo")
        code = store.create_pairing_challenge(scopes=["read","chat","code_read","decide"],label="mobile")
        store.redeem_pairing_challenge(code=code["code"],device_label="mobile")
        device = store.list_devices()[0]
        self.plan = hc.make_plan(self.repo, "demo", reg["project_uid"], store.get_node_id(), "Improve accuracy")
        f = self.repo / "plan.json"
        f.write_text(json.dumps(self.plan))
        owner = dict(auth_dir=str(directory), **{k:device[k] for k in (
            "device_id","credential_generation","permissions_revision")})
        nr.approve_plan(self.repo, f, run_id="demo", state_dir=self.state, climb_owner=owner)
        def revoke(repo, tree, spec, **kw):
            if self.readings:
                store.revoke_device(device["device_id"])
            return self.measure(repo, tree, spec, **kw)
        self.evaluator.measure=revoke
        self.assertEqual(self.execute()[0],nr.EXIT_BLOCKED)
        view = hc.snapshot(self.state)
        self.assertEqual(view["reason"],"owner_changed")
        self.assertEqual(view["best"],10)
        self.assertNotIn(device["device_id"],json.dumps(view))

    def test_neon_large_unicode_scope_uses_file_transport_without_truncation(self):
        task, inline = hc._neon_request("Review change", {"sample.py":"ą" * 262144})
        self.assertFalse(inline)
        self.assertIn("native read-only file tools", task)
        self.assertNotIn("ą", task)

    def test_review_proof_requires_distinct_sessions_and_a_bound_candidate(self):
        for author, reviewer in (("astra", "neon"), ("neon", "astra")):
            proposal = dict(event="CLIMB_CALL", stage="propose", attempt=1, author=author,
                            bridge=hc._BRIDGES[author][0], workspace_id="A", source_sha="origin")
            trial = dict(event="CLIMB_TRIAL", parent="origin", candidate_sha="new",
                         result=dict(outcome="kept", trial=1, author=author))
            final = dict(event="CLIMB_CALL", stage="final", attempt=0, author=reviewer,
                         bridge=hc._BRIDGES[reviewer][0], workspace_id="B", source_sha="new",
                         review_base="origin", failure=None)
            def evidence(**change):
                return hc._review_evidence(dict(base_sha="origin"), [
                    proposal, trial, dict(event="CLIMB_REVIEW", reviewer=reviewer), dict(final, **change)])
            self.assertTrue(evidence()["separated"])
            for change in (dict(author=author), dict(bridge=None), dict(bridge=proposal["bridge"]),
                           dict(workspace_id="A"), dict(source_sha="other"), dict(review_base="other"),
                           dict(failure="review_malformed")):
                self.assertFalse(evidence(**change)["separated"], change)
            self.assertTrue(evidence(failure="review_veto")["separated"])
            proposal["bridge"] = None
            self.assertFalse(evidence()["separated"])

    def test_review_proof_only_uses_known_read_only_bridge_header(self):
        for author, (provider, model) in hc._BRIDGES.items():
            text = f"[{author.title()}] model={model} mode=read-only (sandbox) nestra=CHALLENGE lens=hill-climb"
            self.assertEqual(hc._bridge_proof(author, text, {}), provider)
            self.assertIsNone(hc._bridge_proof(author, text, {"NESTRA_CODEX_BIN": "custom"}))
            self.assertIsNone(hc._bridge_proof(author, text.replace(model, "other"), {}))
            self.assertIsNone(hc._bridge_proof(author, "other\n" + text, {}))

    def test_typed_veto_does_not_authorize_holdout_or_certify_custom_workers(self):
        self.plan = hc.make_plan(self.repo, "demo", "proj_1", "node_1", "Improve accuracy", max_trials=1)
        self.approve()
        self.critic[-1] = "print('CHALLENGE_VERDICT: FIX_REQUIRED regression')"
        self.assertEqual(self.execute()[0], nr.EXIT_BLOCKED)
        proof = hc.snapshot(self.state)["cross_review"]
        self.assertEqual(proof, dict(authors=["astra"], reviewer="neon", separated=False,
                                     decision="veto", veto_code="regression"))
        self.assertFalse(any(flag for flag, _ in self.readings))

    def test_read_only_model_bridges_without_provider_access(self):
        self._exercise_bridges(["astra", "neon"])

    def test_neon_proposal_and_final_review_require_no_shell(self):
        self._exercise_bridges(["neon", "astra"])

    def _exercise_bridges(self, authors):
        import os
        # A scrubbed, multi-pipe-buffer source exercises the real NDJSON handoff.
        (self.repo/"context.py").write_text("# sk-" + "x"*32 + "\n" + "# żółć\n"*20000)
        self.git("add", "context.py")
        self.git("commit", "-qm", "Scoped context")
        self.profile["allowed_scope"].append("context.py")
        self.plan = hc.make_plan(self.repo, "demo", "proj_1", "node_1", "Improve accuracy",
                                 authors=authors, max_trials=4)
        fake = self.root / 'fake'
        fake.write_text("#!" + sys.executable + "\n" + """
import sys,os,json
prompt = sys.stdin.read()
assert 'Improve accuracy' in prompt
assert 'Return only the requested JSON or verdict line' in prompt
assert 'Claim -> Evidence' not in prompt
assert os.environ['NESTRA_DEPTH']=='1'
assert 'NESTRA_SECRET_SYNTHETIC' not in os.environ
worker = os.environ['NESTRA_CLIMB_STAGE']=='propose'
if 'exec' not in sys.argv:
    prompt=json.loads(prompt)['message']['content']
    assert 'Do not call any tools' in prompt
if worker:
    assert 'Selected excerpts only' in prompt
    assert len(prompt.encode()) < 70000
    assert 'x'*32 not in prompt
    full = open('context.py').read()
    assert full.count('żółć')==20000 and '[REDACTED:SECRET]' in full
    old = open('answer.py').read().strip()
    new = 'value = '+str(25 if old=='value = 10' else 40)
    reply = json.dumps(dict(strategy='parsing',edits=[dict(old=old,new=new,path='answer.py')]))
else:
    if 'exec' not in sys.argv:
        assert not os.listdir('.')
        files=json.loads(prompt.split('Scoped files (JSON path to content)\\n',1)[1])
        assert set(files)=={'answer.py','context.py'}
        assert '[REDACTED:SECRET]' in files['context.py'] and 'x'*32 not in prompt
        assert files['context.py'].count('żółć')==20000
    assert 'CHALLENGE_VERDICT' in prompt and 'diff --git' in prompt
    reply='CHALLENGE_VERDICT: APPROVE'
if 'exec' in sys.argv:
    assert 'read-only' in sys.argv
    open(sys.argv[sys.argv.index('-o')+1],'w').write(reply)
    print(json.dumps({'type':'item.completed','item':dict(type='command_execution',command='read',aggregated_output='=== earlier summary')}))
    print(json.dumps({'type':'turn.completed', 'usage':dict(input_tokens=20,output_tokens=11,cached_input_tokens=5)}))
else:
    assert 'plan' in sys.argv and '--sandbox' in sys.argv
    print(json.dumps(dict(event='result',result=dict(status='SUCCESS',response=reply, usage=dict(input_tokens=40,output_tokens=2)))))
""")
        fake.chmod(0o700)
        self.worker=self.critic=None
        self.approve()
        # Parse the actual wrappers' first lines while the provider processes
        # are test doubles. The session itself must remain unconfirmed.
        original = hc._bridge_proof
        matched = []
        def check_header(author, prefix, env):
            self.assertIsNone(original(author, prefix, env))
            self.assertEqual(original(author, prefix, {}), hc._BRIDGES[author][0])
            matched.append(author)
            return None

        with patch.dict(os.environ, {"NESTRA_CODEX_BIN":str(fake),"NESTRA_AGY_BIN":str(fake),
                                     "NESTRA_ASTRA_MODEL":"gpt-6.3-astra","NESTRA_NEON_MODEL":"gemini-4-neon-high",
                                     "NESTRA_DEPTH":"0","NESTRA_SECRET_SYNTHETIC":"test-value"}), \
                patch.object(hc, "_bridge_proof", side_effect=check_header):
            code, result=self.execute()
        self.assertEqual(matched, [*authors, authors[0]])
        self.assertFalse(result["climb"]["cross_review"]["separated"])
        self.assertEqual(set(result["climb"]["cross_review"]["authors"]), set(authors))
        self.assertEqual(code,0,result)
        self.assertEqual([r["author"] for r in result["climb"]["trials"]],authors)
        self.assertEqual(result["climb"]["final_reviewer"], authors[0])
        calls=result["climb"]["calls"]
        self.assertEqual([c["transport"] for c in calls[:2]], ["excerpts", "excerpts"])
        for c in calls:
            self.assertEqual(c["tokens"], 31 if c["author"] == "astra" else 42)
            self.assertEqual(c["input_tokens"] + c["output_tokens"], c["tokens"])
        summary = result["climb"]["efficiency"]
        self.assertEqual(summary["tokens"], sum(c["tokens"] for c in calls))
        self.assertEqual(summary["reported"], len(calls))
        self.assertTrue(result["climb"]["verified"])

    def test_outages_preserve_prior_gain_and_verify_only_once(self):
        self.approve()
        normal = nr._run_bounded_argv
        def fail(*args, **kw):
            env = kw["env"]
            if env["NESTRA_CLIMB_STAGE"] == "propose" and env["NESTRA_CLIMB_TRIAL"] != "1":
                return nr.BoundedResult(124, "", "private-provider-output", 0.1, "idle", False, None)
            return normal(*args, **kw)
        with patch.object(nr, "_run_bounded_argv", fail):
            view = self.execute()[1]["climb"]
        self.assertTrue(view["verified"])
        self.assertEqual(view["best"], 25)
        self.assertTrue(view["degraded"])
        self.assertEqual([row["outcome"] for row in view["trials"]], ["kept", "infra", "infra"])
        self.assertEqual([row["author"] for row in view["calls"]], ["astra", "neon", "astra", "neon"])
        self.assertEqual(view["last_failure"], "idle_timeout")
        self.assertEqual(len([h for h, _ in self.readings if h]), 2)
        self.assertEqual(hc.snapshot(self.state)["calls"], view["calls"])
        self.assertNotIn("private-provider-output", (self.state/"journal.jsonl").read_text())
        self.assertIn("idle_timeout", (self.state/"evidence/digest.md").read_text())

    def test_quota_never_rotates_to_other_author(self):
        self.approve()
        self.worker[-1] = "raise SystemExit(75)"
        view = self.execute()[1]["climb"]
        self.assertEqual((view["reason"], len(view["calls"])), ("quota", 1))
        self.assertIsNone(view["calls"][0]["tokens"])

    def test_malformed_proposals_are_not_a_plateau(self):
        self.approve()
        self.worker[-1] = "print('not a proposal')"
        view = self.execute()[1]["climb"]
        self.assertEqual(view["status"], "BLOCKED")
        self.assertEqual(view["last_failure"], "invalid_proposal")
        self.assertEqual([t["outcome"] for t in view["trials"]], ["infra", "infra"])
        self.assertFalse(any(h for h, _ in self.readings))

    def test_review_veto_is_distinct_from_malformed(self):
        self.approve()
        self.critic[-1] = "print('CHALLENGE_VERDICT: FIX_REQUIRED')"
        view = self.execute()[1]["climb"]
        self.assertEqual(view["last_failure"], "review_veto")
        self.assertFalse(view["verified"])
        self.assertFalse(any(h for h, _ in self.readings))

    def test_context_modes_and_legacy_approval(self):
        spec = self.plan["climb"]
        self.assertEqual(spec["context_policy"], "balanced")
        spec["context_policy"] = "compact"
        with self.assertRaises(ValueError):
            hc.validate(self.plan)
        del spec["context_policy"]
        spec["objective_sha256"] = hc._spec_hash(spec)
        hc.validate(self.plan)
        sources = {"large.py": "".join(f"def chat_{i}(): return '{'a'*200}'\n" for i in range(500))}
        sizes = [len(hc._proposal_payload(sources, "chat", mode)[0].encode())
                 for mode in ("compact", "balanced", "full")]
        self.assertLess(sizes[0], sizes[1])
        self.assertLess(sizes[1], sizes[2])

    def test_context_is_bounded_deterministic_and_generic(self):
        scope = {"b.py":"def render_pages():\n    return 'żółć'\n", "a.py":"# ą\n"*40000}
        raw, mode, _ = hc._proposal_payload(scope, "Render pages")
        self.assertEqual(mode, "excerpts")
        self.assertLessEqual(len(raw.encode()), 65536)
        self.assertEqual(json.loads(raw), [["b.py", 1, scope["b.py"]]])
        self.assertEqual(raw, hc._proposal_context(dict(reversed(list(scope.items()))), "Render pages"))

    def _boundary_failure(self, attempt, result):
        self.approve()
        normal = nr._run_bounded_argv
        def expire(*args, **kw):
            env = kw["env"]
            if env["NESTRA_CLIMB_STAGE"] == "propose" and env["NESTRA_CLIMB_TRIAL"] == str(attempt):
                run = kw["interrupt_flag"].run
                run.mono_end = hc.time.monotonic() + run.spec["reserve_s"]
                return result
            return normal(*args, **kw)
        with patch.object(nr, "_run_bounded_argv", expire):
            view = self.execute()[1]["climb"]
        self.assertEqual(view["status"], "BLOCKED")
        self.assertEqual(view["trials"][-1]["outcome"], "infra")
        self.assertFalse(any(h for h, _ in self.readings))
        self.assertEqual(len(view["calls"]), attempt)
        return view

    def test_scope_violation_at_budget_cannot_verify_prior_gain(self):
        raw = json.dumps(dict(edits=[dict(path="fixture.py", old="hidden", new="oops")]))
        view = self._boundary_failure(2, nr.BoundedResult(0, raw, "", 1, None, False, None))
        self.assertEqual(view["reason"], "immutable_path")
        self.assertEqual(view["best"], 25)

    def test_quota_at_budget_never_falls_through_to_verification(self):
        view = self._boundary_failure(2, nr.BoundedResult(75, "", "", 1, None, False, None))
        self.assertEqual(view["reason"], "quota")

    def test_wall_timeout_at_search_boundary_is_infra(self):
        view = self._boundary_failure(1, nr.BoundedResult(124, "", "", 1, "wall", False, None))
        self.assertEqual(view["reason"], "provider")
        self.assertEqual(view["last_failure"], "wall_timeout")

    def _crash_after_call(self, stage):
        original = hc._Run.log
        def crash(run, event, **fields):
            original(run, event, **fields)
            if event == "CLIMB_CALL" and fields["stage"] == stage:
                raise KeyboardInterrupt
        with patch.object(hc._Run, "log", crash), self.assertRaises(KeyboardInterrupt):
            self.execute()

    def test_resume_veto_keeps_score_and_continues_rotation(self):
        self.approve()
        self.critic[-1] = "print('CHALLENGE_VERDICT: FIX_REQUIRED')"
        with patch.object(nr, "_detect_diff_risks", return_value=True):
            self._crash_after_call("review")
        self.critic[-1] = "print('CHALLENGE_VERDICT: APPROVE')"
        view = self.execute(True)[1]["climb"]
        first = view["trials"][0]
        self.assertEqual((first["outcome"], first["score"], first["reviewer"]), ("challenge", 25, "neon"))
        self.assertEqual(first["after"], 10)
        self.assertEqual(view["trials"][1]["author"], "neon")
        self.assertTrue(view["verified"])
        self.assertEqual(self.readings.count((False,25)), 1)
        self.assertNotIn(hc.failure_hint("review_veto"), list(hc.call_lines(view)))

    def test_final_veto_survives_crash_and_expired_budget(self):
        self.approve()
        self.critic[-1] = "print('CHALLENGE_VERDICT: FIX_REQUIRED')"
        self._crash_after_call("final")
        before = hc.snapshot(self.state)
        self.assertEqual(before["last_failure"], "review_veto")
        expired = hc.time.time() + self.plan["climb"]["wall_s"] + 1
        with patch.object(hc.time, "time", return_value=expired), \
                patch.object(nr, "_run_bounded_argv", side_effect=AssertionError("unexpected retry")):
            code, result = self.execute(True)
        view = result["climb"]
        self.assertEqual((code, view["status"], view["reason"]), (nr.EXIT_BLOCKED, "BLOCKED", "review"))
        self.assertEqual(view["calls"], before["calls"])
        self.assertFalse(view["verified"])
        self.assertFalse(any(holdout for holdout, _ in self.readings))

    def test_resume_after_interrupted_call_preserves_classification(self):
        self.approve()
        with patch.object(nr, "_run_bounded_argv",
                          return_value=nr.BoundedResult(130, "", "", 1, None, True, None)):
            self._crash_after_call("propose")
        view = self.execute(True)[1]["climb"]
        self.assertEqual(view["trials"][0]["outcome"], "interrupted")
        self.assertEqual(view["agents"][0]["infra"], 0)

    def test_resume_after_scope_violation_stays_blocked(self):
        self.approve()
        raw = json.dumps(dict(edits=[dict(path="fixture.py", old="hidden", new="oops")]))
        with patch.object(nr, "_run_bounded_argv",
                          return_value=nr.BoundedResult(0, raw, "", 1, None, False, None)):
            self._crash_after_call("propose")
        view = self.execute(True)[1]["climb"]
        self.assertEqual((view["status"], view["reason"]), ("BLOCKED","immutable_path"))
        self.assertEqual(len(view["calls"]), 1)
