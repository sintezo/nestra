"""Approval-bound transitions between Autopilot, an optional measured search and delivery."""
from __future__ import annotations

import json
import time
from pathlib import Path

import nestra_queue as queue
import nestra_run as nr
import nestra_climb as hc
from nestra_pipeline import _account, _lock, _project, _read, _require

VERSION = "0.8"


def _grant(data):
    if data == {}:
        return {}
    import nestra_ship
    return nestra_ship.validate_grant(data)


def draft(repo, run_id, plan, *, optimize=None, grant=None, wall_s, reserve_s, require_device=None):
    repo = repo.expanduser().resolve()
    _require(nr._RUN_ID_RE.fullmatch(run_id) and run_id not in {".", ".."}, "invalid_id")
    plan = nr.normalize_and_validate_plan(plan)
    identity = dict(zip(("project_id", "project_uid", "node_id"), hc.cli_identity(repo)))
    base = nr._git_head(repo, read_only=True)
    _require(grant is None or isinstance(grant, dict), "invalid_grant")
    if "climb" not in plan:
        for step in plan["milestones"]:
            step["risk"] = sorted(set(step["risk"]) | {"pipeline"})
    if optimize is not None:
        _require("climb" not in plan, "duplicate_optimization")
        optimize = nr.normalize_and_validate_plan(optimize)
        _require("climb" in optimize, "expected_climb")
    for item in (plan, optimize):
        if item and "climb" in item:
            hc.check_profile(repo, item)
            spec = item["climb"]
            _require(spec["base_sha"] == base and all(spec[k] == v for k,v in identity.items()), "profile_identity")
    _require(type(wall_s) is int and type(reserve_s) is int and 0 < reserve_s < wall_s, "invalid_reserve")
    if (optimize or plan).get("climb"):
        _require((optimize or plan)["climb"]["reserve_s"] < wall_s-reserve_s, "insufficient_search_budget")
    _require(require_device in (None, "app_start", "app_chat", "app_chart", "app_latency"), "device_scenario")
    requirements = {"required_device_scenario": require_device} if require_device else {}
    return dict(**requirements, schema_version=VERSION, pipeline_id=run_id, goal=plan["goal"], project=identity,
                repo=str(repo), base_sha=base, plan=plan, optimize=optimize, grant=_grant(grant or {}),
                wall_s=wall_s, reserve_s=reserve_s)


def _events(state):
    rows, torn = nr._read_journal(state / "pipeline.jsonl")
    _require(all(r["seq"] == i for i,r in enumerate(rows,1)), "invalid_sequence")
    return rows, torn


def _event(state, phase, status, next_action, **kwargs):
    rows, torn = _events(state)
    if torn:
        nr._rewrite_journal_valid(state / "pipeline.jsonl", rows)
    entry = dict(seq=len(rows)+1, at=time.time(), phase=phase, status=status, next_action=next_action, **kwargs)
    nr._append_journal_entry(state / "pipeline.jsonl", entry)


def approve(contract, digest, state):
    _require(nr._canonical_hash(contract) == digest, "contract_changed")
    repo = Path(contract["repo"])
    expected = draft(repo, contract["pipeline_id"], contract["plan"], optimize=contract["optimize"],
                     require_device=contract.get("required_device_scenario"),
                     grant=contract["grant"], wall_s=contract["wall_s"], reserve_s=contract["reserve_s"])
    _require(nr._canonical_hash(expected) == digest, "contract_stale")
    nr._reject_symlink(state)
    state = state.expanduser().resolve()
    _require(not nr._is_relative_to(state, repo), "state_in_repository")
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    with _lock(state):
        _require(all(x.name == ".pipeline.lock" for x in state.iterdir()), "state_in_use")
        nr._atomic_write_json(state / "pipeline.json", contract)
        nr._atomic_write_json(state / "build.json", contract["plan"])
        nr.approve_plan(repo, state / "build.json", run_id=contract["pipeline_id"],
                        state_dir=state, expected_base_sha=contract["base_sha"],
                        expected_plan_sha256=nr._canonical_hash(contract["plan"]),
                        pipeline_sha256=digest, bind_cli_owner=True)
        _event(state, "intake", "ready", "start", contract=digest)
    return snapshot(state)


def _load(state):
    contract = _read(state / "pipeline.json")
    rows, torn = _events(state)
    _, app = nr._load_and_verify_approval(state)
    digest = nr._canonical_hash(contract)
    _require(rows and rows[0].get("contract") == digest == app.get("pipeline_sha256")
             and app["plan_snapshot"] == contract["plan"] and app["repo_root"] == contract["repo"]
             and app["base_sha"] == contract["base_sha"] and app["run_id"] == contract["pipeline_id"],
             "contract_changed")
    return contract, app, rows


def _check_owner(contract):
    identity = contract["project"]
    repo = Path(contract["repo"])
    _require(hc.cli_identity(repo) == tuple(identity[k] for k in ("project_id","project_uid","node_id")),
             "owner_changed")


def snapshot(state):
    c, app, rows = _load(state)
    card, calls = _project(state)
    last = rows[-1]
    child = state / "optimization"
    if c["optimize"] and (child / "approval.json").exists():
        extra, more = _project(child)
        card["criteria"].extend(extra["criteria"])
        calls.extend(more)
    start = next((e["at"] for e in rows if e["phase"] != "intake"), None)
    build_ok = card["verified"] and (not c["optimize"] or
                                    ((child / "approval.json").exists() and extra["verified"]))
    card["managed"] = True
    card.update(_account(calls))
    card.update({key:last[key] for key in ("phase","status","next_action")})
    card["wall_s"] = c["wall_s"]
    end = last["at"] if last["status"] in ("expired","blocked","completed") else time.time()
    card["elapsed_s"] = round(max(0, end - start), 3) if start else 0
    card["verified"] = last["status"] == "completed"
    if card["verified"]:
        card["verified"] = bool(build_ok and card["criteria"] and all(item["passed"] for item in card["criteria"]))
        if not card["verified"]:
            card.update(next_action="inspect_evidence", status="blocked")
    if c["grant"]:
        import nestra_ship
        receipt = nestra_ship.snapshot(state) or {}
        card["delivery"] = receipt.get("delivery", [])
        if card["verified"] and (receipt.get("status") != "completed" or receipt.get("head") != last.get("candidate")
                                 or receipt.get("grant") != c["grant"]
                                 or [x["action"] for x in card["delivery"] if x.get("status") == "completed"] != c["grant"]["actions"]):
            card.update(verified=False, status="blocked", next_action="inspect_evidence")
    card.update(queue.extras(state))
    if c.get("required_device_scenario") and card["verified"] and not card.get("device_verified"):
        card.update(verified=False, status="blocked", next_action="import_device_evidence")
    return card


def _verified_head(state, approval):
    entries, torn = nr._read_journal(state / "journal.jsonl")
    wt = Path(approval["worktree_path"])
    head = nr._git_head(wt, read_only=True)
    _require(not torn and entries[-1]["event"] == "COMPLETED" and entries[-1]["head"] == head
             and not wt.is_symlink() and nr._git_current_branch(wt, read_only=True) == approval["branch"]
             and not nr._git_status_porcelain(wt, read_only=True).strip(), "candidate_changed")
    _require(nr._git(wt, ["merge-base", "--is-ancestor", approval["base_sha"], head], check=False).returncode == 0,
             "candidate_ancestry")
    plan = approval["plan_snapshot"]
    _require(not nr._check_allowed_scope(wt, approval["base_sha"], plan["permissions"]["allowed_scope"], end_ref=head),
             "scope_changed")
    if "climb" in plan:
        _require(_project(state)[0]["verified"], "target_unconfirmed")
    else:
        _require(any(e["event"] == "CHALLENGE_PASS" for e in entries), "review_missing")
    return head


def _handoff(state, c, head):
    child = state / "optimization"
    nr._reject_symlink(child)
    template = c["optimize"]
    spec = dict(template["climb"], base_sha=head)
    spec["objective_sha256"] = hc._spec_hash(spec)
    plan = dict(template, climb=spec)
    repo = Path(c["repo"])
    hc.check_profile(repo, plan)
    for name in spec["immutable_paths"]:
        diff = nr._git(repo, ["diff", "--quiet", c["base_sha"], head, "--", name], check=False)
        _require(diff.returncode == 0, "immutable_input_changed")
    digest = nr._canonical_hash(c)
    if not (child / "approval.json").exists():
        nr._atomic_write_json(state / "optimize.json", plan)
        nr.approve_plan(repo, state / "optimize.json", run_id="opt-"+digest[:24], state_dir=child,
                        pipeline_sha256=digest, handoff_head=head, expected_base_sha=c["base_sha"],
                        expected_plan_sha256=nr._canonical_hash(plan), bind_cli_owner=True)
    _, approval = nr._load_and_verify_approval(child)
    _require(approval.get("pipeline_sha256") == digest and approval["plan_snapshot"] == plan
             and approval["repo_root"] == c["repo"] and approval["base_sha"] == head
             and approval.get("pipeline_origin") == c["base_sha"], "handoff_changed")
    return child, approval


def _execute(state, app, deadline, hooks):
    status = nr.get_status(state)
    if status["status"] == "COMPLETED":
        return True
    if status["status"] == "READY":
        _require(time.time()+app["plan_snapshot"].get("climb",{}).get("reserve_s",0) < deadline, "deadline")
    code, _ = nr.execute_run(state_dir=state, is_resume=status["journal_entries"] > 1,
                             pipeline_deadline=deadline, **hooks)
    return code == 0


def _integrated_checks(c, head, deadline):
    plan = c["plan"]
    if "climb" in plan:
        return
    with nr._clean_commit_checkout(Path(c["repo"]), head) as tree:
        result = nr._run_verification_checks(
            wt=tree, plan=plan, milestones=plan["milestones"], done_ids={m["id"] for m in plan["milestones"]},
            current_ms=None, remaining_wall_s=nr._deadline_left(deadline), deadline_ts=deadline,
            interrupt_flag=[False], include_all_criteria=True)
        _require(result["ok"] and result["total_checks"] > 0, "integrated_check_failed")


def advance(state, *, deadline=None, adapter=None, build_hooks=None, optimize_hooks=None, queue_guard=None):
    """Advance to the next external wait, owner decision, or terminal proof. Hooks are for offline fixtures."""
    state = Path(state)
    with _lock(state):
        c, app, rows = _load(state)
        if rows[-1]["status"] in ("completed","expired","blocked"):
            return snapshot(state)
        start = next((row["at"] for row in rows if row["phase"] != "intake"), None)
        if start is None:
            _event(state, "optimize" if "climb" in c["plan"] else "build", "running", "monitor")
            start = _events(state)[0][-1]["at"]
        end = start + c["wall_s"]
        for plan in (c["plan"], c["optimize"]):
            if plan and "deadline_utc" in plan["limits"]:
                end = min(end, nr._parse_deadline_utc(plan["limits"]["deadline_utc"]))
        if deadline is not None:
            end = min(end, deadline)
        scenario = c.get("required_device_scenario")
        def guard():
            if queue_guard is not None:
                queue_guard()
            _require(time.time() < end, "deadline")
            _require(_load(state)[0] == c, "contract_changed")
            _check_owner(c)
        def stopped(directory):
            # A paused worker can return normally after losing its original authority.
            _check_owner(c)
            outcome = _project(directory)[0]
            status = outcome["status"] if outcome["status"] in ("waiting","interrupted","expired") else "blocked"
            _event(state, "optimize" if directory != state or "climb" in c["plan"] else "build", status,
                   outcome["next_action"])
            return snapshot(state)
        try:
            guard()
            if not _execute(state, app, end-c["reserve_s"], build_hooks or {}):
                return stopped(state)
            head = _verified_head(state, app)
            guard()
            if c["optimize"]:
                child, second = _handoff(state, c, head)
                if not any(r["phase"] == "optimize" for r in rows):
                    _event(state, "optimize", "running", "monitor", base=head)
                if not _execute(child, second, end-c["reserve_s"], optimize_hooks or {}):
                    return stopped(child)
                head = _verified_head(child, second)
            guard()
            verified = next((r for r in rows if r.get("candidate") == head and r["phase"] == "verify"), None)
            if not verified:
                _integrated_checks(c, head, end)
                guard()
                _event(state, "verify", "running", "check_delivery", candidate=head)
            def evidence_ready():
                return not scenario or queue.device_verified(state, head, scenario)
            if not evidence_ready():
                if rows[-1]["next_action"] != "import_device_evidence" or rows[-1].get("candidate") != head:
                    _event(state, "verify", "waiting", "import_device_evidence", candidate=head)
                return snapshot(state)
            if c["grant"]:
                import nestra_ship
                deadline_hit = False
                owner_lost = False
                def before_write():
                    nonlocal deadline_hit, owner_lost
                    try:
                        guard()
                    except ValueError as exc:
                        if str(exc) == "owner_changed":
                            owner_lost = True
                        if str(exc) == "deadline":
                            deadline_hit = True
                            raise TimeoutError("deadline") from exc
                        raise
                    _require(evidence_ready(), "device_evidence_changed")
                    target, approved = (child, second) if c["optimize"] else (state, app)
                    _require(_verified_head(target, approved) == head, "candidate_changed")
                result = nestra_ship.advance(state, Path(c["repo"]), head, c["grant"],
                                             recheck=before_write, adapter=adapter)
                _require(not owner_lost, "owner_changed")
                _require(not deadline_hit and time.time() < end, "deadline")
                if result["status"] != "completed":
                    # Adapter diagnostics stay in the local ledger. Remote cards receive only a safe action.
                    pending = next((x["action"] for x in result["delivery"] if x["status"] != "completed"), "delivery")
                    _event(state,"ship",result["status"],"check_" + pending,candidate=head)
                    return snapshot(state)
            guard()
            _require(evidence_ready(), "device_evidence_changed")
            _event(state,"learn","completed","delivery_confirmed" if c["grant"] else "local_result",candidate=head)
        except ValueError as err:
            reason = str(err)
            known = {"deadline","owner_changed","integrated_check_failed","scope_changed","handoff_changed",
                     "target_unconfirmed","candidate_changed","immutable_input_changed","review_missing"}
            _event(state, "verify", "expired" if reason == "deadline" else "blocked",
                   reason if reason in known else "inspect_evidence")
        return snapshot(state)
