"""One owner-facing mission built from existing immutable approvals and durable run evidence."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import nestra_run as nr
import nestra_climb as hc
from nestra_common import _terminal_usage


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _read(path):
    nr._reject_symlink(path)
    return json.loads(path.read_text(encoding="utf-8"))


@contextlib.contextmanager
def _lock(state, name="pipeline"):
    nr._reject_symlink(state)
    fd = os.open(state / ("." + name + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("mission_busy") from None
        yield
    finally:
        os.close(fd)


def usage(result, actor):
    """Only trust a single terminal counter. A missing measurement is never free."""
    if actor in hc.AUTHORS:
        return hc._usage(result, actor)
    if actor != "codex":
        return None
    counts = []
    for line in result.stdout.splitlines():
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict) and row.get("type") == "turn.completed":
            counts.append(_terminal_usage(row, "Astra"))
    return counts[0] if len(counts) == 1 else None


def start_call(state, role, actor):
    path = state / "calls.jsonl"
    rows, torn = nr._read_journal(path)
    if torn:
        nr._rewrite_journal_valid(path, rows)
    call = dict(id=uuid.uuid4().hex, role=role, author="astra" if actor == "codex" else actor)
    nr._append_journal_entry(path, call)
    return call


def finish_call(state, call, result, actor):
    nr._append_journal_entry(state / "calls.jsonl", dict(id=call["id"], tokens=usage(result, actor)))


def _calls(state, view):
    rows = {}
    for entry in nr._read_journal(state / "calls.jsonl")[0]:
        rows.setdefault(entry["id"], {}).update(entry)
    return list(rows.values()) + (view or {}).get("calls", [])


def _account(calls):
    values = [x.get("tokens") for x in calls if type(x.get("tokens")) is int and x["tokens"] >= 0]
    return dict(calls=len(calls), reported=len(values),
                tokens=sum(values) if values and len(values) == len(calls) else None)


def _public_update(raw):
    """Only explicit, user-facing summaries supplied locally. Never parse a conversation."""
    import nestra_secrets as ns
    required = {"goal", "current"}
    _require(isinstance(raw, dict) and required <= set(raw) <= required | {"result", "next", "done", "total"},
             "invalid_public_update")
    guard = ns.RedactionGuard(value for key, value in os.environ.items()
                              if key.startswith("NESTRA_SECRET_") and
                              key not in {"NESTRA_SECRET_BACKEND", "NESTRA_SECRET_FD", "NESTRA_SECRET_REFS"})
    fields = {}
    for key in ("goal", "current", "result", "next"):
        if key not in raw:
            continue
        value = raw[key]
        _require(isinstance(value, str) and 0 < len(value.strip()) <= 180 and value.isprintable()
                 and guard.scrub_text(value) == value and not any(x in value for x in ("/", "\\", "://")),
                 "invalid_public_text")
        fields[key] = value.strip()
    if "done" in raw or "total" in raw:
        done, total = raw.get("done"), raw.get("total")
        _require(type(done) is int and type(total) is int and 0 <= done <= total <= 1000000 and total > 0,
                 "invalid_public_progress")
        fields.update(done=done, total=total)
    return fields


def report(state, payload):
    """Bind a standalone observer update to the current T3 run. Null clears it."""
    state = state.expanduser()
    nr._reject_symlink(state)
    _require(is_mirror(state), "standalone_observer_required")
    with _lock(state, "report"):
        _require(is_mirror(state), "standalone_observer_required")
        path = state / "report.json"
        nr._reject_symlink(path)
        if payload is None:
            path.unlink(missing_ok=True)
            return {"cleared": True}
        info = _read(state / "t3.json")
        _require(info.get("run") and _activity(state)["connected"], "live_observer_required")
        nr._atomic_write_json(path, dict(run=info["run"], at=nr._utc_now(), fields=_public_update(payload)))
        return {"updated": True}


def _observer_context(state, data):
    fields = {}
    for key in ("background_count", "open_pr_count"):
        value = data.get(key)
        if type(value) is int and value >= 0:
            fields[key] = value
    if data.get("waiting_on_work") is True:
        fields["waiting_on_work"] = True
    path = state / "report.json"
    if data.get("run") and is_mirror(state) and path.is_file():
        try:
            item = _read(path)
            if isinstance(item, dict) and item.get("run") == data["run"]:
                timestamp = datetime.fromisoformat(item["at"].replace("Z", "+00:00"))
                fields["brief"] = dict(**_public_update(item["fields"]), recorded_at=timestamp.isoformat())
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass  # A damaged optional note cannot break the read-only observer.
    return fields


def _activity(state):
    path = state / "t3.json"
    if not path.is_file():
        return None
    data = _read(path)
    if data["phase"] not in ("running", "waiting", "idle", "unknown"):
        raise ValueError("invalid_activity")
    _require(data["actor"] in ("Astra", "Neon", "T3"), "invalid_actor")
    return dict(source="T3", actor=data["actor"], phase=data["phase"], **_observer_context(state, data),
                updated_at=datetime.fromtimestamp(data["updated"], timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                connected=bool(data["connected"] and 0 <= time.time()-data["seen"] < data["fresh_s"]))


def _observe(repo, thread):
    # Project list is the supported metadata-only interface. Never copy titles, messages or tool payloads.
    proc = subprocess.run(["t3", "thread", "list", "--project", str(repo), "--json"],
                          capture_output=True, check=True, timeout=10, cwd=Path.home())
    row, = [r for r in json.loads(proc.stdout) if r.get("threadId") == thread]
    at = datetime.fromisoformat(row["updatedAt"].replace("Z", "+00:00")).timestamp()
    model = str(row.get("model")).lower()
    actor = "Astra" if "astra" in model else "Neon" if "neon" in model else "T3"
    phase = "waiting" if row.get("waitingForInput") else row.get("status")
    if phase not in ("running", "waiting", "idle"):
        phase = "unknown"
    info = dict(actor=actor, phase=phase, updated=at)
    if row.get("latestRunId"):
        info["run"] = nr._canonical_hash([thread, row["latestRunId"]])
    if isinstance(row.get("pendingBackgroundTasks"), list):
        info["background_count"] = len(row["pendingBackgroundTasks"])
    if type(row.get("openPullRequestCount")) is int:
        info["open_pr_count"] = row["openPullRequestCount"]
    if row.get("blockedOnThreadWait") is True:
        info["waiting_on_work"] = True
    return info


def mirror(repo, thread, state, *, once=False, interval=0.6):
    repo = repo.expanduser().resolve()
    nr._reject_symlink(state)
    state = state.expanduser().resolve()
    _require((repo / ".git").exists() and not nr._is_relative_to(state, repo), "invalid_project")
    _require(0.1 <= interval <= 60, "invalid_interval")
    first = _observe(repo, thread)
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    identity = nr._canonical_hash([str(repo), thread])
    with _lock(state, "mirror"):
        if (state / "approval.json").exists():
            _, app = nr._load_and_verify_approval(state)
            _require(app["repo_root"] == str(repo), "project_mismatch")
        else:
            marker = state / "mirror.json"
            if marker.exists():
                _require(_read(marker)["id"] == identity, "different_thread")
            else:
                _require(all(x.name == ".mirror.lock" for x in state.iterdir()), "state_in_use")
                nr._atomic_write_json(marker, dict(id=identity, created_at=nr._utc_now()))
        record = first
        while True:
            try:
                current = first or _observe(repo, thread)
                first = None
                if current["updated"] >= record["updated"]:
                    record = current
                connected = True
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                connected = False
            nr._atomic_write_json(state / "t3.json", dict(**record, connected=connected, seen=time.time(),
                                                          fresh_s=max(3, 3*interval)))
            if once:
                return _activity(state)
            time.sleep(interval)


def is_mirror(state):
    return not (state / "approval.json").exists() and (state / "mirror.json").is_file() and not (state / "mirror.json").is_symlink()


def mirror_detail(state, key, host):
    card = snapshot(state)
    return dict(pipeline=card, run_key=key, host_name=host, run_id=state.name, goal=card["goal"],
                status="OBSERVING", persisted_status="OBSERVING", is_running=False, reason="read_only",
                branch="", current_branch="", worktree_path="", worktree_dirty=False, worktree_head=None,
                approved_at=_read(state / "mirror.json")["created_at"], milestones=[], milestones_done=0,
                milestones_total=0, sessions_used=0, sessions_limit=0, wall_used_s=0, wall_limit_s=0,
                replan_added=0, journal_entries=0, journal=[], live_activity=[], criteria=[], archived=False,
                evidence=dict(images=[], challenges=[], worker_logs=[], other=[], has_final_report=False,
                              has_digest=False), permissions={}, limits={}, plan_sha256="", secrets=[])


def _target(view):
    objective = view["objective"]
    score = view.get("holdout")
    return bool(view.get("verified") and score is not None and
                (score >= objective["target"] if objective["direction"] == "max" else score <= objective["target"]))


def _project(state):
    _, app = nr._load_and_verify_approval(state)
    entries, torn = nr._read_journal(state / "journal.jsonl")
    st = nr._derive_state(app, entries)
    plan = app["plan_snapshot"]
    view = hc._fold(app, entries)[0] if "climb" in plan else None
    status = (view["status"] if view else st["terminal_status"]) or ("IN_PROGRESS" if st["sessions_used"] else "READY")
    status = {"in_progress": "running", "budget_exhausted": "expired", "stalled": "blocked"}.get(status.lower(), status.lower())
    if status == "waiting_for_owner":
        status = "waiting"
    verified = status == "completed" and not torn and (not view or _target(view))
    if verified:
        proof = next((e for e in reversed(entries) if e["event"] == "COMPLETED"), {})
        wt = Path(app["worktree_path"])
        try:
            verified = bool(nr._worktree_metadata(wt) == (proof.get("head"), app["branch"], False)
                            and proof.get("head"))
        except (RuntimeError, OSError):
            verified = False
    if status == "completed" and not verified:
        status = "blocked"
    phase = "optimize" if view else "build"
    if verified:
        phase = "verified"
    next_action = {"waiting": "answer_question", "completed": "local_result", "ready": "start", "interrupted": "resume",
                   "expired": "renew_budget", "blocked": "inspect_evidence"}.get(status, "monitor")
    if view and view.get("reason") == "owner_changed":
        next_action = "owner_changed"
    elif view and view["status"] == "COMPLETED" and not verified:
        next_action = "target_unconfirmed"
    passed = {cid for m in plan["milestones"] if m["id"] in st["done_milestones"] for cid in m["covers"]}
    action = _activity(state)
    card = dict(pipeline_id=app["run_id"], goal=plan["goal"], status=status, phase=phase,
                verified=verified, next_action=next_action, elapsed_s=view["elapsed_s"] if view else st["wall_used_s"],
                wall_s=plan["limits"]["wall_s"], criteria=[
                    dict(name=c["text"], passed=verified if view else c["id"] in passed)
                    for c in plan["criteria"]])
    if "architect" in plan:
        import nestra_architect as arch
        card["architect"] = arch.progress(plan, st["done_milestones"], st["revisions"])
    if action:
        card["activity"] = action
    return card, _calls(state, view)


def snapshot(state):
    state = Path(state)
    if is_mirror(state):
        activity = _activity(state)
        goal = (activity or {}).get("brief", {}).get("goal") or "T3 · " + state.name
        return dict(pipeline_id=state.name, goal=goal, phase="observe", status="observing",
                    verified=False, next_action="read_only", elapsed_s=0, wall_s=0, criteria=[],
                    activity=activity, **_account([]))
    if (state / "pipeline.json").exists():
        from nestra_delivery import snapshot as read_pipeline
        return read_pipeline(state)
    card, calls = _project(state)
    return dict(**card, **_account(calls))


def advance(state, *, deadline=None, **kwargs):
    from nestra_delivery import advance as run_pipeline
    return run_pipeline(state, deadline=deadline, **kwargs)


def main(argv=None):
    cli = argparse.ArgumentParser(prog="nestra pipeline")
    sub = cli.add_subparsers(dest="action", required=True)
    status = sub.add_parser("status")
    status.add_argument("--state-dir", type=Path, required=True)
    note = sub.add_parser("report", help="Share a public progress summary from stdin with paired readers")
    note.add_argument("--state-dir", type=Path, required=True)
    note.add_argument("--clear", action="store_true")
    watch = sub.add_parser("mirror", help="Observe an explicitly linked T3 thread, read only")
    watch.add_argument("--repo", type=Path, required=True)
    watch.add_argument("--thread", required=True)
    watch.add_argument("--state-dir", type=Path, required=True)
    watch.add_argument("--once", action="store_true")
    watch.add_argument("--interval", type=float, default=0.6)
    new = sub.add_parser("plan", help="Combine an existing plan with optional measured search and delivery")
    for option in ("repo","plan","optimize","grant","out"):
        new.add_argument("--"+option, type=Path, required=option not in ("optimize","grant"))
    new.add_argument("--require-device",choices=("app_start","app_chat","app_chart","app_latency"))
    new.add_argument("--run-id",required=True)
    new.add_argument("--wall-s",type=int,required=True)
    new.add_argument("--reserve-s",type=int,required=True)
    approve = sub.add_parser("approve")
    approve.add_argument("--contract",type=Path,required=True)
    approve.add_argument("--sha256",required=True)
    approve.add_argument("--state-dir",type=Path,required=True)
    run = sub.add_parser("run", help="Start or resume from durable evidence")
    run.add_argument("--state-dir",type=Path,required=True)
    run.add_argument("--follow",action="store_true",help="Reconcile external waits until deadline")
    args = cli.parse_args(argv)
    try:
        import nestra_delivery as delivery
        if args.action == "plan":
            plan = delivery.draft(args.repo,args.run_id,_read(args.plan),
                                  optimize=_read(args.optimize) if args.optimize else None,
                                  grant=_read(args.grant) if args.grant else None,
                                  wall_s=args.wall_s, reserve_s=args.reserve_s, require_device=args.require_device)
            with args.out.open("x", encoding="utf-8") as file:
                json.dump(plan,file,ensure_ascii=False,indent=2)
            data = dict(contract=plan, sha256=nr._canonical_hash(plan))
        elif args.action == "approve":
            data = delivery.approve(_read(args.contract),args.sha256,args.state_dir)
        elif args.action == "run":
            while True:
                data = advance(args.state_dir.expanduser())
                if not args.follow or data["status"] != "waiting" or data["phase"] != "ship":
                    break
                time.sleep(min(15, max(0,data["wall_s"]-data["elapsed_s"])))
        elif args.action == "report":
            payload = None if args.clear else json.load(sys.stdin)
            _require(args.clear or isinstance(payload, dict), "invalid_public_update")
            data = report(args.state_dir, payload)
        elif args.action == "mirror":
            data = mirror(args.repo, args.thread, args.state_dir, once=args.once, interval=args.interval)
        else:
            data = snapshot(args.state_dir)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return int(args.action == "run" and not data["verified"])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as err:
        print(str(err), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
