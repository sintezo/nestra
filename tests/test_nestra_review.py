"""Cross-review tests with disposable Git, real Seatbelt and scripted provider replies."""
import json
from pathlib import Path
import sys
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
        self.assertEqual(spec["review_policy"], "evidence_v1")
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

    def test_changed_suite_fails_closed(self):
        self.approve()
        with patch.dict(checks.CASES, {"new": "New probe"}):
            with self.assertRaisesRegex(ValueError,"review_suite_changed"):
                hc.check_profile(self.repo,self.plan)
