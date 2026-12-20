"""Approval through real isolated Git commits and replay, using offline providers."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parent))
import test_nestra_climb as climb
import test_nestra_run as run
import nestra_pipeline as p
import nestra_delivery as d


class Integrated(unittest.TestCase):
    def setUp(self):
        f = self.fixture = climb.ClimbTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.state = f.state
        self.plan = run._base_plan()
        self.plan["criteria"].pop()
        self.plan["milestones"].pop()
        self.plan["permissions"]["allowed_scope"] = ["m1.txt"]
        self.worker = [sys.executable,"-c",'from pathlib import Path; Path("m1.txt").write_text("OK1")']
        self.climb = climb.hc.make_plan(f.repo,*climb.hc.cli_identity(f.repo),"Optimize",max_trials=4,wall_s=90)
        self.assertEqual(self.climb["climb"]["authors"], ["astra"])
        self.args = dict(build_hooks=dict(worker_argv=self.worker, challenge_argv=f.critic),
                         optimize_hooks=dict(worker_argv=f.fixture_worker(["astra"]),challenge_argv=f.critic))

    def draft(self, optimize=True):
        return d.draft(self.fixture.repo, "combined",self.plan,
                       optimize=self.climb if optimize else None,wall_s=120,reserve_s=15)

    def approve(self, c):
        return d.approve(c,p.nr._canonical_hash(c),self.state)

    def test_build_optimize_and_final_gate(self):
        f = self.fixture
        self.assertEqual(self.approve(self.draft())["status"],"ready")
        with self.assertRaisesRegex(ValueError,"pipeline run"):
            p.nr.execute_run(state_dir=self.state,is_resume=False)
        out = p.advance(self.state,**self.args)
        self.assertTrue(out["verified"],out)
        self.assertEqual(out["status"],"completed")
        self.assertTrue(all(c["passed"] for c in out["criteria"]))
        self.assertGreaterEqual(out["calls"],7)
        self.assertIsNone(out["tokens"])
        self.assertEqual([x for flag,x in f.readings if flag],[10,40])
        self.assertEqual((self.state/"optimization/worktree/m1.txt").read_text(),"OK1")
        self.assertEqual((self.state/"optimization/worktree/answer.py").read_text().strip(),"value = 40")
        self.assertEqual((f.repo/"answer.py").read_text().strip(),"value = 10")
        self.assertEqual(p.advance(self.state),out)
        self.assertEqual([x for flag,x in f.readings if flag],[10,40])

    def test_faster_but_missing_content_stops(self):
        self.plan["criteria"][0]["check"][-1] += "; assert 'value = 10' in Path('answer.py').read_text()"
        self.approve(self.draft())
        out = p.advance(self.state,**self.args)
        self.assertEqual(out["status"],"blocked",out)
        self.assertFalse(out["verified"])
        self.assertEqual(out["next_action"],"integrated_check_failed")
        self.assertEqual(p.advance(self.state),out)

    def test_owner_limits_and_hash(self):
        contract = self.draft(False)
        with self.assertRaisesRegex(ValueError,"contract_changed"):
            d.approve(contract,"fake",self.state)
        self.approve(contract)
        with patch.object(d.hc,"cli_identity",return_value=("another","identity","node")):
            self.assertEqual(p.advance(self.state)["next_action"], "owner_changed")
        self.assertEqual(p.advance(self.state)["status"], "blocked")
        self.assertFalse((self.state/"calls.jsonl").exists())
        p.nr._atomic_write_json(self.state/"pipeline.json",dict(contract,wall_s=999))
        with self.assertRaisesRegex(ValueError,"contract_changed"):
            p.snapshot(self.state)

    def test_crash_after_build_and_recovery(self):
        self.approve(self.draft(False))
        with patch.object(d,"_integrated_checks",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                p.advance(self.state,**self.args)
        out = p.advance(self.state)
        self.assertTrue(out["verified"],out)
        self.assertEqual(out["calls"],2)

    def test_real_queue_holds_delivery_for_exact_device_comparison(self):
        import nestra_queue as q
        from test_nestra_queue_learning import _write_physical_pairs
        env = self.services()
        grant = dict(actions=["push_branch"], repo="sintezo/nestra", target_branch="main",
                     head_branch="nestra/night")
        c = d.draft(env.repo, "combined", self.plan, grant=grant, wall_s=120, reserve_s=15,
                    require_device="app_chat")
        self.approve(c)
        root = self.fixture.root
        queue = root / "queue"
        q.approve_queue(queue, [dict(state_dir=str(self.state))], wall_s=110, learning_dir=root/"learn")
        real = p.advance
        def offline(state, **options):
            return real(state, adapter=env._make_adapter(), **self.args, **options)
        with patch.object(p, "advance", side_effect=offline):
            pending = q.run_queue(queue)
            self.assertEqual(pending["counts"]["waiting"], 1, pending)
            self.assertIsNone(env.svc._bare_ref_sha("refs/heads/nestra/night"))
            self.assertFalse(p.snapshot(self.state)["device_verified"])
            head = p.nr._git_head(self.state/"worktree")
            env.svc.head_sha = head
            env.svc.gh_commit_trees[head] = p.nr._git_tree(self.state/"worktree")
            obs = _write_physical_pairs(root/"pairs.jsonl", baseline_head=c["base_sha"], candidate_head=head)
            with self.assertRaisesRegex(ValueError, "device_heads_do_not_match"):
                q.import_device_evidence(self.state, obs, candidate_head=head, baseline_head="8"*40)
            q.import_device_evidence(self.state, obs, candidate_head=head, baseline_head=c["base_sha"])
            done = q.run_queue(queue, poll_waiting=True)
            self.assertEqual(done["counts"]["completed"], 1, done)
            self.assertEqual(env.svc._bare_ref_sha("refs/heads/nestra/night"), head)
            card = p.snapshot(self.state)
            self.assertTrue(card["verified"] and card["device_verified"])
            self.assertEqual(card["queue"]["completed"], 1)
            (self.state/"device_evidence.jsonl").unlink()
            withdrawn = p.snapshot(self.state)
            self.assertFalse(withdrawn["verified"])
            self.assertEqual(withdrawn["queue"]["completed"], 0)
            self.assertEqual(withdrawn["queue"]["blocked"], 1)

    def test_queue_revoked_project_halts_remaining_missions(self):
        import nestra_queue as q
        self.approve(self.draft(False))
        second = self.fixture.root/"second"
        other = d.draft(self.fixture.repo, "second", self.plan, wall_s=120,reserve_s=15)
        d.approve(other,p.nr._canonical_hash(other),second)
        queue = self.fixture.root/"queue"
        q.approve_queue(queue, [self.state, second], wall_s=100)
        with patch.object(d, "_check_owner", side_effect=ValueError("owner_changed")):
            result = q.run_queue(queue)
        self.assertTrue(result["owner_revoked"])
        self.assertEqual(p.snapshot(second)["status"], "ready")
        self.assertIn("QUEUE_OWNER_REVOKED",(queue/"queue.jsonl").read_text())

    def test_queue_halts_on_durable_owner_loss_during_optimization(self):
        import nestra_queue as q
        self.approve(self.draft())
        root = self.fixture.root
        second = root/"second"
        other = d.draft(self.fixture.repo, "second", self.plan, wall_s=120, reserve_s=15)
        d.approve(other, p.nr._canonical_hash(other), second)
        q.approve_queue(root/"queue", [self.state, second], wall_s=100)
        real = p.advance
        def offline(state, **options):
            return real(state, **self.args, **options)
        # Only the optimizer observes the loss. A later successful registry read
        # must not erase the durable reason recorded by that worker.
        with patch.object(p, "advance", side_effect=offline), patch.object(
                d.hc._Run, "recheck", side_effect=ValueError("owner_changed")):
            result = q.run_queue(root/"queue")
        self.assertEqual(p.snapshot(self.state)["next_action"], "owner_changed")
        self.assertTrue(result["owner_revoked"])
        self.assertIn("QUEUE_OWNER_REVOKED", (root/"queue"/"queue.jsonl").read_text())
        self.assertEqual(p.snapshot(second)["status"], "ready")
        self.assertFalse((second/"calls.jsonl").exists())

    def test_owner_rechecked_after_worker_stops(self):
        self.approve(self.draft(False))
        with patch.object(d, "_execute", return_value=False), patch.object(
                d, "_check_owner", side_effect=[None, ValueError("owner_changed")]):
            out = p.advance(self.state)
        self.assertEqual((out["status"], out["next_action"]), ("blocked", "owner_changed"))

    def test_queue_cannot_add_a_late_device_check_to_external_grant(self):
        import nestra_queue as q
        env = self.services()
        grant = dict(actions=["push_branch"], repo="sintezo/nestra", target_branch="main",
                     head_branch="nestra/night")
        self.approve(d.draft(env.repo, "combined", self.plan, grant=grant, wall_s=120, reserve_s=15))
        with self.assertRaisesRegex(q.QueueError, "device_requirement_must_be_in_delivery_contract"):
            q.approve_queue(self.fixture.root/"queue", [dict(state_dir=self.state,
                            required_device_scenario="app_chat")], wall_s=100)
        self.assertIsNone(env.svc._bare_ref_sha("refs/heads/nestra/night"))

    def test_queue_cancel_during_checks_stops_delivery(self):
        import nestra_queue as q
        env = self.services()
        grant = dict(actions=["push_branch"], repo="sintezo/nestra", target_branch="main",
                     head_branch="nestra/night")
        self.approve(d.draft(env.repo, "combined", self.plan, grant=grant, wall_s=120, reserve_s=15))
        queue = self.fixture.root/"queue"
        q.approve_queue(queue, [dict(state_dir=str(self.state))], wall_s=100)
        real = p.advance
        def offline(state, **options):
            return real(state, adapter=env._make_adapter(), **self.args, **options)
        with patch.object(p, "advance", side_effect=offline), patch.object(
                d, "_integrated_checks", side_effect=lambda *args: q.cancel_queue(queue)):
            stopped = q.run_queue(queue)
        self.assertEqual(stopped["status"], "cancelled")
        self.assertIsNone(env.svc._bare_ref_sha("refs/heads/nestra/night"))
        self.assertFalse(p.snapshot(self.state)["verified"])

    def test_expired_before_build(self):
        self.approve(self.draft(False))
        self.assertEqual(p.advance(self.state,deadline=1)["status"],"expired")
        self.assertFalse((self.state/"calls.jsonl").exists())

    def services(self):
        import test_nestra_ship as ship_test
        env = ship_test.TestTrustedDeliveryEngine()
        env.setUp()
        self.addCleanup(env.tearDown)
        env.repo = self.fixture.repo
        self.fixture.git("remote", "add", "origin", str(env.bare))
        return env

    def test_pipeline_pr_after_restart_checks_actual_head(self):
        env = self.services()
        grant = dict(actions=["push_branch","open_pr"],repo="sintezo/nestra",target_branch="main",
                     head_branch="nestra/night", checks=["verify"],require_review=True)
        self.approve(d.draft(env.repo, "combined",self.plan,grant=grant,wall_s=120,reserve_s=15))
        with patch.object(d,"_integrated_checks",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                p.advance(self.state,**self.args)
        self.assertFalse(env.svc.gh_mutations)
        head = p.nr._git_head(self.state/"worktree")
        env.svc.head_sha = head
        env.svc.gh_commit_trees[head] = p.nr._git_tree(self.state/"worktree")
        out = p.advance(self.state,adapter=env._make_adapter())
        self.assertEqual(out["status"],"waiting",out)
        self.assertFalse(out["verified"])
        env.svc.gh_checks[head] = [dict(name="verify",head_sha=head,status="completed", conclusion="success")]
        env.svc.gh_reviews[10] = [dict(user=dict(login="reviewer"),state="APPROVED",commit_id=head)]
        result = p.advance(self.state,adapter=env._make_adapter())
        self.assertEqual(result["status"],"completed",result)
        self.assertTrue(result["verified"])
        self.assertEqual(len(env.svc.gh_prs),1)
        self.assertEqual(p.advance(self.state),result)
        (self.state/"delivery_state.json").unlink()
        self.assertFalse(p.snapshot(self.state)["verified"])

    def test_deadline_before_write_is_not_revocation(self):
        import nestra_ship as ship
        import time
        env = self.services()
        grant = dict(actions=["push_branch"],repo="sintezo/nestra",target_branch="main",head_branch="nestra/night")
        self.approve(d.draft(env.repo, "combined",self.plan,grant=grant,wall_s=120,reserve_s=15))
        original = ship.advance
        def expire(*args, **kwargs):
            with patch.object(time, "time", return_value=time.time()+180):
                return original(*args, **kwargs)
        with patch.object(ship, "advance", side_effect=expire):
            out = p.advance(self.state,adapter=env._make_adapter(),**self.args)
        self.assertFalse(ship.snapshot(self.state).get("revoked"))
        self.assertEqual(out["status"],"expired")
        self.assertEqual(out["next_action"],"deadline")

    def test_existing_unbound_build_shows_blocked_step(self):
        env = self.services()
        env.svc.asc_builds[("0.30.0","33")] = dict(id="build-33",attributes=dict(version="33",processingState="VALID"))
        base = env.artifacts_dir/"NestraMobile-0.30.0-33"
        grant = dict(actions=["testflight_upload"],version="0.30.0",build=33,bundle_id="dev.example.nestra",
                     team_id="ABCDE12345",internal_only=True,artifact=dict(path=str(base)+".ipa",sha256="attested",
                     provenance_path=str(base)+".provenance.json"))
        self.approve(d.draft(env.repo,"combined",self.plan,grant=grant,wall_s=120,reserve_s=15))
        out = p.advance(self.state,adapter=env._make_adapter(),**self.args)
        self.assertEqual(out["status"],"blocked")
        self.assertEqual(out["delivery"][0]["status"],"blocked")
        self.assertFalse(env.upload_log.exists())

    def test_waiting_owner_and_external_wait_are_distinct(self):
        import nestra_ui as ui
        self.approve(self.draft(False))
        for action, expected in (("answer_question","WAITING_FOR_OWNER"),("check_open_pr","WAITING")):
            d._event(self.state,"build","waiting",action)
            self.assertEqual(ui._managed_status(self.state, {})["status"],expected)

    def test_internal_delivery_restart_after_upload(self):
        env = self.services()
        base = env.artifacts_dir/"NestraMobile-0.30.0-33"
        grant = dict(actions=["testflight_upload","testflight_group"], version="0.30.0", build=33,
                     bundle_id="dev.example.nestra",team_id="ABCDE12345",group="PR",internal_only=True,
                     artifact=dict(path=str(base)+".ipa",sha256="attested",provenance_path=str(base)+".provenance.json"))
        self.approve(d.draft(env.repo,"combined",self.plan,grant=grant,wall_s=120,reserve_s=15))
        out = p.advance(self.state,adapter=env._make_adapter(),**self.args)
        self.assertEqual(out["status"],"waiting",out)
        self.assertFalse(env.upload_log.exists())
        env._make_attested_ipa(build="33",commit=p.nr._git_head(self.state/"worktree"),
                               tree_sha=p.nr._git_tree(self.state/"worktree"))
        for _ in range(2):
            out = p.advance(self.state,adapter=env._make_adapter())
            self.assertEqual(out["status"],"waiting",out)
            self.assertEqual(len(env.upload_log.read_text().splitlines()),1)
        env.svc.asc_builds[("0.30.0","33")] = dict(id="build-33",attributes=dict(version="33",processingState="VALID"))
        result = p.advance(self.state,adapter=env._make_adapter())
        self.assertTrue(result["verified"],result)
        self.assertEqual([x["status"] for x in result["delivery"]],["completed","completed"])
        self.assertEqual(len(env.upload_log.read_text().splitlines()),1)
