"""Offline model doubles. Real Git, approval, experiment, checks, recovery and release gates."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
from test_nestra_run import _init_git_repo, nr
import nestra_architect as a
import nestra_pipeline as pipeline

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "architect.json"


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "project"
        _init_git_repo(self.repo)
        self.state = self.root / "state"
        self.path = self.root / "reviewed.json"
        self.blueprint = json.loads(EXAMPLE.read_text())
        self.calls = []
        self.veto = None
        self.real_invoke = a._invoke
        for mock in (patch.object(a, "_invoke", self.reply), patch.dict(os.environ, HOME=str(self.root),
                     NESTRA_AUTH_DIR=str(self.root/"auth"))):
            mock.start()
            self.addCleanup(mock.stop)
        for name in a.MODEL_OVERRIDES:
            os.environ.pop(name, None)
        self.draft = a.prepare(self.repo, "Filter names", ["names.py", "cli.py"],
                               dict(wall_s=1200, session_s=120, sessions=5, retries=2))

    def reply(self, actor, mode, prompt):
        self.calls.append((actor, mode, prompt))
        if mode == "CHALLENGE":
            return "CHALLENGE_VERDICT: " + ("FIX_REQUIRED" if self.veto == "review" else "APPROVE"), 5
        if "SIGN_OFF:" in prompt:
            return "SIGN_OFF: " + ("VETO" if self.veto == actor else "APPROVE"), 5
        if "Synthesize" in prompt:
            return json.dumps(self.blueprint), 30
        return actor + " position", 20

    def review(self):
        plan = a.review(self.repo, self.draft, a.digest(self.draft))
        self.path.write_text(json.dumps(plan))
        return plan

    def approve(self, plan):
        return nr.approve_plan(self.repo, self.path, run_id="project", state_dir=self.state,
                               expected_plan_sha256=a.digest(plan), architect_consent=True)

    def test_worker_commit_blocks_before_review_without_replanning(self):
        app = self.approve(self.review())
        wt = Path(app["worktree_path"])
        for resume in (False, True):
            code, result = self.execute(resume, "commit")
            self.assertEqual(code, nr.EXIT_BLOCKED)
            self.assertIn("architect_unexpected_commit", result["reason"])
            self.assertEqual(nr._git(wt, ["log","-1","--format=%s"]).stdout.strip(), "ordinary")
            self.assertEqual(nr.get_status(self.state)["architect"]["revisions"], [])
        self.assertEqual(sum(r[0]=="build" for r in self.calls),1)
        self.assertFalse(any(r[0]=="critic" for r in self.calls))
        self.assertIn("Only the host writes Git", next(r[2] for r in self.calls if r[0]=="build"))

    def test_recovery_requires_single_child_and_active_attempt(self):
        app = self.approve(self.review())
        self.assertEqual(self.execute(failure="interrupt")[0],nr.EXIT_INTERRUPTED)
        wt = Path(app["worktree_path"])
        nr._git(wt, ["add", "names.py"])
        nr._git(wt, ["commit", "-m", "unrelated"])
        nr._git(wt, ["commit", "--allow-empty", "-m", "fake", "-m",
                     "Nestra-Run: project\nNestra-Milestone: library\nNestra-Attempt: 1"])
        code, result = self.execute(True)
        self.assertEqual(code, nr.EXIT_BLOCKED)
        self.assertIn("architect_unexpected_commit", result["reason"])
        self.assertFalse(any(r[0]=="critic" for r in self.calls))

    def test_review_cannot_change_verified_files(self):
        self.approve(self.review())
        code, result = self.execute(failure="drift")
        self.assertEqual(code,nr.EXIT_BLOCKED)
        self.assertIn("architect_candidate_changed", result["reason"])
        self.assertEqual(nr.get_status(self.state)["milestones_done"],0)

    def test_shared_checks_run_once_and_keep_failure_keys(self):
        plan = self.review()
        m = plan["milestones"][0]
        for c in plan["criteria"]:
            c["check"] = m["check"]
        with patch.object(nr,"_run_bounded_argv",return_value=nr.BoundedResult(1,"","failed",0.1,None,False,None)) as run:
            v = nr._run_verification_checks(wt=self.repo, plan=plan, milestones=[m],done_ids=set(),
                current_ms=m,remaining_wall_s=60, interrupt_flag=[False], include_all_criteria=True)
        self.assertEqual(run.call_count,1)
        self.assertEqual(run.call_args.kwargs["env"]["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertEqual(v["distinct_commands"],1)
        self.assertEqual(len(v["results"]),6)
        self.assertFalse(any(r["ok"] for r in v["results"]))
        self.assertEqual(len({r["key"] for r in v["results"]}),6)

    def test_approval_is_exact_and_timeouts_are_opt_in(self):
        with patch.object(a,"_invoke",return_value=("CHALLENGE_VERDICT: APPROVE\nextra", 4)) as invoke:
            with self.assertRaisesRegex(ValueError,"refused"):
                a.verdict("safety","neon",self.draft)
            self.assertIn("Never append",invoke.call_args.args[2])
        err = a.PlanningTimeout("neon", nr.BoundedResult(124,"","",1,"idle",False,None), None)
        with patch.object(a,"_invoke",side_effect=[err,err,("ok",20)]) as invoke:
            with self.assertRaises(a.PlanningTimeout):
                a.ask("opening","neon","design",{})
            self.assertEqual(invoke.call_count,1)
            call = a.ask("opening","neon","design",{},retry_timeout=True)
        self.assertEqual(a.planning_usage(dict(negotiations=[call]),[]),dict(calls=2,reported=1,tokens=None))

    def test_infrastructure_cannot_authorize_fallback_on_replay(self):
        plan = self.review()
        approval = self.approve(plan)
        mid = "library"
        replan = dict(event="REPLAN", milestone=mid, replan=a.revision(plan,plan["milestones"],mid,1))
        failure = dict(event="VERIFY_FAIL", milestone=mid, evidence=dict(results=[dict(ok=False,rc=1)]))
        for flag in ("launch_error","timed_out","interrupted","WORKER_QUOTA","VERIFY_PASS"):
            events = [json.loads(json.dumps(failure))]
            if flag.isupper():
                events.append(dict(event=flag,milestone=mid))
            else:
                events[0]["evidence"]["results"][0][flag] = True
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError,"invalid ARCHITECT"):
                nr._derive_state(approval, events+[replan])

    def test_clean_checkout_changes_stop_without_another_worker(self):
        self.approve(self.review())
        check = nr._run_verification_checks
        def tamper(**kw):
            result = check(**kw)
            if kw["wt"] != self.state/"worktree":
                (kw["wt"]/"side.tmp").write_text("unexpected")
            return result
        with patch.object(nr, "_run_verification_checks", tamper), patch.object(nr, "_git_has_ignored_files",return_value=True):
            code, result = self.execute()
        self.assertEqual(code, nr.EXIT_BLOCKED)
        self.assertIn("architect_candidate_changed", result["reason"])
        self.assertEqual(sum(r[0]=="build" for r in self.calls),1)
        self.assertEqual(sum(r[0]=="critic" for r in self.calls),1)
        self.assertEqual(nr.get_status(self.state)["architect"]["revisions"], [])

    def test_graph(self):
        tool, core = self.draft["blueprint"]["milestones"][::-1]
        other = dict(core["tasks"][0], id="other", est_s=20)
        core["tasks"].append(other)
        self.draft["blueprint"]["milestones"].reverse()
        g = a.inspect(self.draft,"other")
        self.assertEqual(g["graph"]["waves"], [["library","other"],["cli"]])
        self.assertEqual(g["graph"]["critical_path"], ["library","cli"])
        self.assertEqual(g["graph"]["slack_s"]["other"], 40)
        self.assertEqual(g["graph"]["shared_writes"], [["library","other"]])
        self.assertEqual(g["impact"]["tasks"], ["other","cli"])
        self.assertEqual(g["graph"]["gates"]["other"], ["integration-core","acceptance-unique"])
        core["depends_on"] = ["tool"]
        with self.assertRaisesRegex(ValueError, "cycle"):
            a.analyze(self.draft)

    def test_tied_critical_tasks(self):
        _, tool = self.draft["blueprint"]["milestones"]
        tool["depends_on"] = []
        tool["tasks"][0]["est_s"] = 60
        graph, _ = a.analyze(self.draft)
        self.assertEqual(graph["slack_s"], {"library": 0, "cli": 0})
        for task in graph["order"]:
            self.assertTrue(a.impact(graph, task)["critical"])

    def test_fallback_keeps_context_after_whitespace(self):
        task = self.blueprint["milestones"][0]["tasks"][0]
        task["work"] = "   " + task["work"] + "  "
        self.draft = a.prepare(self.repo, self.draft["goal"], self.draft["scope"], self.draft["limits"])
        plan = self.review()
        first = plan["milestones"][0]["task"]
        revised = a.revision(plan, plan["milestones"], "library", 1)["updated_milestones"][0]["task"]
        self.assertEqual(revised, first.replace(task["work"].strip(), task["fallback"], 1))
        self.assertIn("\nScope: names.py\n", revised)

    def test_overrides_block_before_planning_review_and_execution(self):
        self.approve(self.review())
        count = len(self.calls)
        for key in ("NESTRA_ASTRA_MODEL", "NESTRA_NEON_MODEL", "NESTRA_ASTRA_EFFORT",
                    "NESTRA_CODEX_BIN", "NESTRA_AGY_BIN"):
            with self.subTest(key=key), patch.dict(os.environ, {key:"other"}):
                with self.assertRaises(ValueError):
                    a.prepare(self.repo, self.draft["goal"], self.draft["scope"], self.draft["limits"])
                with self.assertRaises(ValueError):
                    self.review()
                with self.assertRaises(ValueError):
                    self.execute()
        self.assertEqual(len(self.calls), count)
        self.assertEqual(nr.get_status(self.state)["sessions_used"], 0)

    def test_reject_wrong_bridge_identity(self):
        for actor, header in (
            ("astra", "[Astra] model=gpt-6.3-astra effort=low mode=read-only (sandbox=read-only)"),
            ("neon", "[Neon] model=other mode=read-only (plan+sandbox)"),
        ):
            tag = actor.upper()
            stdout = (f"{header} nestra=NEGOTIATE lens=architect\n=== {tag} RESPONSE ===\n"
                      f"SIGN_OFF: APPROVE\n=== END {tag} RESPONSE ===\n")
            result = nr.BoundedResult(0, stdout, "", 0.1, None, False, None)
            with self.subTest(actor=actor), patch.object(nr, "_run_bounded_argv", return_value=result):
                with self.assertRaisesRegex(ValueError, "unexpected model"):
                    self.real_invoke(actor, "NEGOTIATE", "sign")

    def test_invalid_contracts(self):
        for field, value in (("scope",["../names.py"]),("scope",["cli.py/../names.py"]),
                             ("scope",["names"]),("depends_on",["missing"]),("decisions",[]),
                             ("covers",["unicode"]),("est_s",True),("est_s",9999),
                             ("check",["true"]),("check",["sh","-c","something"])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                draft = json.loads(json.dumps(self.draft))
                draft["blueprint"]["milestones"][0]["tasks"][0][field] = value
                a.analyze(draft)
        self.draft["blueprint"]["decisions"][0]["experiment"] = None
        with self.assertRaisesRegex(ValueError, "critical"):
            a.analyze(self.draft)

    def test_approval_and_revision_binding(self):
        with patch.object(a, "_experiment") as run:
            with self.assertRaisesRegex(ValueError,"draft changed"):
                a.review(self.repo, self.draft, "wrong")
            self.veto = "review"
            with self.assertRaisesRegex(ValueError,"safety refused"):
                self.review()
            run.assert_not_called()
        self.veto = "neon"
        with self.assertRaisesRegex(ValueError,"sign refused"):
            self.review()
        self.veto = None
        plan = self.review()
        self.assertEqual(len(plan["architect"]["proofs"]),1)
        with self.assertRaisesRegex(ValueError,"architect approve"):
            nr.approve_plan(self.repo,self.path,run_id="test",state_dir=self.state)
        plan["milestones"][0]["check"] = ["echo","tampered"]
        with self.assertRaisesRegex(ValueError,"mismatch"):
            nr.normalize_and_validate_plan(plan)
        plan = self.review()
        plan["architect"]["reviews"][0]["input_sha256"] = "0"*64
        self.path.write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError,"receipt"):
            self.approve(plan)

    def test_dirty_probe(self):
        self.draft["blueprint"]["decisions"][0]["experiment"]["argv"] = [
            "python3","-c","open('stale','w').close()"]
        with self.assertRaisesRegex(ValueError,"draft changed after negotiation"):
            self.review()
        self.draft = a.prepare(self.repo, self.draft["goal"], self.draft["scope"], self.draft["limits"],
                               blueprint=self.draft["blueprint"])
        with self.assertRaisesRegex(ValueError,"experiment failed"):
            self.review()
        self.assertFalse((self.repo/"stale").exists())

    def execute(self, resume=False, failure=None):
        bounded = nr._run_bounded_argv
        def provider(cmd, **kw):
            env = kw["env"]
            if "exec" in cmd and "gpt-6.3-astra" in cmd:
                mid = env["NESTRA_MILESTONE_ID"]
                self.calls.append(("build",mid,kw["stdin_text"]))
                wt = Path(kw["cwd"])
                if failure == "commit":
                    (wt/"names.py").write_text("def unique(items): return list(dict.fromkeys(items))\n")
                    nr._git(wt, ["add","names.py"])
                    nr._git(wt, ["commit","-m","ordinary"])
                elif failure == "scope":
                    (wt/"cli.py").write_text("wrong task")
                elif failure == "invalidate":
                    Path(env["NESTRA_REPLAN_OUT_FILE"]).write_text('{"invalidated":"order"}')
                elif failure == "interrupt":
                    (wt/"names.py").write_text("def unique(items): return []\n")
                    return nr.BoundedResult(130, "", "", 0.1, None, True, None)
                elif mid == "library":
                    content = ("def unique(items): return []" if failure == "retry" and env["NESTRA_ATTEMPT"] == "1"
                               else "def unique(items): return list(dict.fromkeys(items))")
                    (wt/"names.py").write_text(content+"\n")
                else:
                    (wt/"cli.py").write_text("import sys\nfrom names import unique\nfor v in unique(sys.stdin.read().splitlines()): print(v)\n")
                return nr.BoundedResult(0,"","",0.1,None,False,None)
            if len(cmd)>1 and Path(cmd[1]).name == "run_neon.py":
                self.calls.append(("critic",env.get("NESTRA_MILESTONE_ID"),""))
                if failure == "drift":
                    (self.state/"worktree"/"names.py").write_text("raise Exception()\n")
                verdict = "FIX_REQUIRED" if failure == "veto" else "APPROVE"
                return nr.BoundedResult(0,"CHALLENGE_VERDICT: "+verdict+"\n","",0.1,None,False,None)
            return bounded(cmd, **kw)
        with patch.object(nr, "_run_bounded_argv", provider), patch.object(nr.shutil, "which",return_value=sys.executable):
            return nr.execute_run(state_dir=self.state,is_resume=resume)

    def check_recovery(self, trailer):
        app = self.approve(self.review())
        self.assertEqual(self.execute(failure="interrupt")[0], nr.EXIT_INTERRUPTED)
        if trailer:
            wt = Path(app["worktree_path"])
            nr._git(wt, ["add", "names.py"])
            nr._git(wt, ["commit", "-m", "Interrupted", "-m",
                          "Nestra-Run: project\nNestra-Milestone: library\nNestra-Attempt: 1"])
        code, result = self.execute(resume=True)
        if trailer:
            self.assertEqual(code,nr.EXIT_BLOCKED)
            self.assertIn("architect_unexpected_commit",result["reason"])
            self.assertEqual(nr.get_status(self.state)["architect"]["revisions"], [])
            return
        self.assertEqual(code, 0, str(result)[:800])
        attempts = [prompt for role, mid, prompt in self.calls if role == "build" and mid == "library"]
        self.assertEqual(len(attempts), 2)
        self.assertIn("filled in a loop", attempts[1])
        failure = "Trailer commit failed" if trailer else "Recovered dirty work"
        self.assertIn(failure, attempts[1])
        entries, _ = nr._read_journal(self.state / "journal.jsonl")
        events = [entry["event"] for entry in entries]
        self.assertEqual(events.count("VERIFY_FAIL"), 1)
        self.assertEqual(events.count("REPLAN"), 1)
        self.assertLess(events.index("VERIFY_FAIL"), events.index("REPLAN"))
        self.assertEqual(len(nr.get_status(self.state)["architect"]["revisions"]), 1)

    def test_interrupted_dirty_fallback(self):
        self.check_recovery(False)

    def test_host_crash_after_commit_rechecks_without_worker(self):
        self.approve(self.review())
        commit = nr._commit_milestone
        def crash(*args, **kwargs):
            commit(*args, **kwargs)
            raise RuntimeError("after commit")
        with patch.object(nr, "_commit_milestone", crash), self.assertRaisesRegex(RuntimeError, "after commit"):
            self.execute()
        code, result = self.execute(True)
        self.assertEqual(code, 0, str(result)[:500])
        self.assertEqual([x[1] for x in self.calls if x[0]=="build"], ["library","cli"])
        self.assertEqual(len([x for x in self.calls if x[0]=="critic"]), 3)

    def test_interrupted_worker_trailer_without_intent_blocks(self):
        self.check_recovery(True)

    def test_project(self):
        app = self.approve(self.review())
        code, result = self.execute(failure="retry")
        self.assertEqual(code,0,str(result)[:800])
        info = nr.get_status(self.state)["architect"]
        self.assertEqual(info["groups"],{"core":True,"tool":True})
        self.assertEqual(info["pending_gates"],[])
        self.assertEqual(info["planning"]["calls"],9)
        self.assertEqual(info["planning"]["reported"],9)
        self.assertEqual(info["revisions"][0]["impact"]["tasks"],["library","cli"])
        self.assertEqual(pipeline.snapshot(self.state)["architect"],info)
        builds = [x for x in self.calls if x[0]=="build"]
        self.assertEqual([x[1] for x in builds],["library","library","cli"])
        self.assertIn("filled in a loop",builds[1][2])
        self.assertEqual(len([x for x in self.calls if x[0]=="critic"]),2)
        self.assertTrue(self.execute(True)[1]["noop"])
        self.assertFalse((self.repo/"names.py").exists())
        self.assertTrue((Path(app["worktree_path"])/"cli.py").exists())

    def test_out_of_bounds(self):
        self.approve(self.review())
        self.assertEqual(self.execute(failure="invalidate")[0],nr.EXIT_BLOCKED)
        self.assertEqual(self.execute(True)[1]["reason"],"new_blueprint_required")

    def test_scope_and_roles(self):
        self.approve(self.review())
        with self.assertRaisesRegex(ValueError,"built-in"):
            nr.execute_run(state_dir=self.state,is_resume=False,challenge_argv=["true"])
        self.assertEqual(self.execute(failure="scope")[0],nr.EXIT_BLOCKED)
        self.assertEqual(nr.get_status(self.state)["milestones_done"],0)

    def test_veto(self):
        self.approve(self.review())
        self.assertNotEqual(self.execute(failure="veto")[0],0)
        self.assertEqual(nr.get_status(self.state)["milestones_done"],0)
        self.assertFalse(any(c[:2]==("build","cli") for c in self.calls))

    def test_cli_bridges(self):
        """Use the installed command shape and the real stream parsers without using model quota."""
        import subprocess
        ui = EXAMPLE.parents[1] / "skill" / "scripts" / "nestra_ui.py"
        for name in ("codex","agy"):
            tool = self.root/name
            tool.write_text(f"""#!{sys.executable}
import json,sys
text=sys.stdin.read()
assert 'Claim -> Evidence' not in text
if {name!r}=='agy':
    assert sys.argv[sys.argv.index('--model')+1]=='gemini-4-neon-high'
else:
    assert sys.argv[sys.argv.index('-m')+1]=='gpt-6.3-astra'
    assert 'model_reasoning_effort=high' in sys.argv
if 'Synthesize both positions' in text:
    reply=open({str(EXAMPLE)!r}).read()
elif 'SIGN_OFF:' in text:
    reply='SIGN_OFF: APPROVE'
elif 'CHALLENGE_VERDICT:' in text:
    reply='CHALLENGE_VERDICT: APPROVE'
else:
    reply='An independent blueprint'
if {name!r}=='agy':
    print(json.dumps(dict(event='result',result=dict(status='SUCCESS',response=reply))))
else:
    print(json.dumps(dict(type='item.completed',item=dict(type='agent_message',text=reply))))
""")
            tool.chmod(0o700)
        subdir = self.repo / "src"
        subdir.mkdir()
        def cli(*args):
            env = dict(os.environ, PATH=str(self.root)+":/usr/bin:/bin", NESTRA_DEPTH="0")
            p = subprocess.run([sys.executable,str(ui),"architect",*args],cwd=subdir,
                               env=env,capture_output=True,text=True,timeout=18)
            self.assertEqual(p.returncode,0,p.stderr)
            return json.loads(p.stdout)
        draft_path = self.root/"draft.json"
        draft = cli("plan","--scope","names.py","--scope","cli.py","--vision","Names","--out",draft_path)
        self.assertEqual(draft["planning"]["calls"],5)
        reviewed = cli("review","--repo", self.repo, "--file",draft_path,"--expect-sha256",draft["sha256"],"--out",self.path)
        self.assertEqual(reviewed["planning"]["calls"],9)
        sha = cli("inspect","--file",self.path)["sha256"]
        self.assertEqual(sha,reviewed["sha256"])
        cli("approve","--file",self.path,"--expect-sha256",sha,"--run-id","demo","--state-dir",self.state)
        self.assertEqual(cli("status","--state-dir",self.state)["architect"]["next_task"],"library")

    def test_resume_at_revision(self):
        self.approve(self.review())
        append = nr._append_journal_entry
        def crash(path, entry):
            append(path, entry)
            if entry.get("event") == "REPLAN":
                raise RuntimeError("simulated shutdown")
        with patch.object(nr, "_append_journal_entry", crash), self.assertRaisesRegex(RuntimeError,"shutdown"):
            self.execute(failure="retry")
        self.assertEqual(self.execute(True)[0],0)
        self.assertEqual(len(nr.get_status(self.state)["architect"]["revisions"]),1)
        entries, _ = nr._read_journal(self.state/"journal.jsonl")
        entry = next(e for e in entries if e["event"]=="REPLAN")
        entry["replan"]["updated_milestones"][0]["check"] = ["true"]
        with self.assertRaisesRegex(ValueError,"invalid ARCHITECT"):
            nr._derive_state(nr._load_and_verify_approval(self.state)[1],entries)
