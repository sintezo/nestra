"""Private, resumable conversation decisions. Workers never depend on an open HTTP connection."""
from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import nestra_agent_tools as tools
import nestra_architect as arch
import nestra_auth as auth
import nestra_live as live
import nestra_run as runner
import nestra_readiness as readiness
import nestra_secrets as secrets_guard

SCOPES = ("read", "chat", "code_read", "decide")
BUSY = ("planning", "reviewing", "approving", "assessing")
LIMITS = {"wall_s": 86400, "sessions": 100, "session_s": 3600, "retries": 10}


class Conflict(ValueError):
    pass


def _target(repo):
    # Bind the actual worktree and full ref. A branch switch (even to the
    # same commit) or a replacement checkout is not a concurrent commit.
    git_dir = Path(runner._git(repo, ["rev-parse", "--absolute-git-dir"], read_only=True).stdout.rstrip("\n"))
    stat = git_dir.stat()
    ref = runner._git(repo, ["symbolic-ref", "-q", "HEAD"], read_only=True, check=False)
    if ref.returncode not in (0, 1):
        raise Conflict("target_changed")
    return dict(identity=arch.digest([str(repo), str(git_dir), stat.st_dev, stat.st_ino]),
                branch=ref.stdout.strip())


@contextmanager
def _lock(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _mac_only(data):
    draft = data.get("architect", {}).get("draft", data)
    graph, plan = arch.analyze(draft)
    return (tools.evaluate_plan_execution_gate(plan)["execution_gate"] != "ready"
            or any(not tools.validate_verification_argv(p["argv"])[0] for p in graph["experiments"]))


def _draft(job):
    return job["data"].get("architect", {}).get("draft", job["data"])


def _polish(job):
    return bool(re.search(r"[ąćęłńóśźż]|\b(zbuduj|stwórz|napisz|projekt|zrób)\b", job["goal"], re.I))


def _marker(job):
    # A corrected draft can return to an earlier stage. Publish once per
    # revision and anchor its actionable card at the corresponding message.
    marker = f"workspace_{job['id']}_{job['stage']}"
    if job.get("notice") or job.get("change"):
        marker += "_" + arch.digest([job.get("base"), job.get("notice")])[:16]
    return marker


def _public(job, repo, node):
    card = dict(id=job["id"], message_id=_marker(job), stage=job["stage"], goal=job["goal"], summary="",
                details="", sha256="", run_key=job.get("run_key", ""), mac_only=False,
                error=job.get("error", ""))
    if job.get("data"):
        info = arch.inspect(job["data"])
        if job["stage"] in ("draft", "reviewed", "assessing", "reviewing", "approving"):
            try:
                info["readiness"] = readiness.assess(_draft(job), repo=repo, node_id=node)
                card["readiness"] = readiness.summary(info["readiness"])
                card["assessed"] = bool(info["readiness"]["model_usage"])
            except (OSError, RuntimeError, ValueError):
                card["readiness"] = "Readiness unavailable. Check prerequisites on the Mac."
        if job.get("change"):
            info["change"] = job["change"]
        card.update(sha256=info["sha256"], mac_only=_mac_only(job["data"]),
                    summary=arch.outline(info["graph"], info["blueprint"]),
                    details=json.dumps(info, ensure_ascii=False, indent=2))
    notice = job.get("notice", "")
    if job["stage"] == "planning" and not notice:
        notice = ("Planuję na zapisanej wersji. Na końcu sprawdzę zmiany."
                  if _polish(job) else "Planning on the saved revision. I’ll check for changes at the end.")
    if notice:
        card["summary"] = (notice + "\n" + card["summary"]).strip()
    return card


class Workspace:
    """One project registration on one host. Never accept a repository path or command from the wire."""

    def __init__(self, server, principal, thread_id, discover, approve):
        self.server = server
        self.principal = principal
        self.store = server.chat_store
        self.tid = thread_id
        self.discover = discover
        self.approve = approve
        thread = self.store.get_thread(thread_id)
        self.pid = thread.get("project_id")
        self.uid = thread.get("project_uid")
        self.node = server.node_id
        if not self.pid or not self.uid:
            raise Conflict("project_required")
        self.repo = Path(self._check()["repo_path"]).resolve()
        self.root = self.store.auth_dir / "workspaces" / thread_id
        self.store._ensure_dir_0700(self.root)
        self.mutex = self.root / "workspace.lock"

    def _check(self, base=None):
        ok, reason = self.server.device_store.check_principal_access(self.principal, required_scopes=SCOPES)
        if not self.principal or not ok:
            raise PermissionError(reason)
        project = self.server.project_registry.get(self.pid)
        if (not project or project["project_uid"] != self.uid or self.node != self.server.node_id
                or self.store.get_thread(self.tid).get("project_uid") != self.uid):
            raise Conflict("project_changed")
        if hasattr(self, "repo") and Path(project["repo_path"]).resolve() != self.repo:
            raise Conflict("project_changed")
        if base and (arch.project_root(self.repo) != self.repo or runner._git_head(self.repo) != base):
            raise Conflict("base_changed")
        return project

    def _head(self, job):
        self._check()
        if arch.project_root(self.repo) != self.repo or ("target" in job and _target(self.repo) != job["target"]):
            raise Conflict("target_changed")
        if runner._git(self.repo, ["ls-files", "-u", "-z"], read_only=True).stdout:
            raise arch.AmbiguousChange("unresolved merge")
        return runner._git_head(self.repo, read_only=True)

    def _runs(self):
        linked = {x["run_key"] for x in self.store.get_thread(self.tid).get("linked_runs", [])
                  if x.get("node_id") == self.node}
        rows = []
        for run in self.discover(self.server.runs_root):
            if not run.get("state_dir"):
                continue
            try:
                approval = auth._read_json_nofollow(Path(run["state_dir"]) / "approval.json") or {}
                repo = approval.get("repo_root") or approval.get("repo_path")
                if not repo or Path(repo).resolve() != self.repo:
                    continue
            except (OSError, ValueError, TypeError):
                continue
            key = run["run_key"]
            rows.append(dict(run_key=key, title=secrets_guard.RedactionGuard().scrub_text(run["goal"])[:300],
                             status=run["status"], linked=key in linked))
        return rows

    def _publish(self, job):
        """Reflect terminal stage changes in ordinary chat history, including on legacy clients."""
        stage = job["stage"]
        marker = _marker(job)
        with self.store._thread_flock(self.tid), self.store._locked():
            thread = self.store._read_thread(self.tid)
            if thread["project_uid"] != self.uid:
                raise Conflict("project_changed")
            now = auth.utc_now()
            if key := job.get("run_key"):
                links = thread.setdefault("linked_runs", [])
                if not any(x["run_key"] == key and x["node_id"] == self.node for x in links):
                    links.append(dict(node_id=self.node, run_key=key, linked_at=now, draft_id=job["id"]))
            if not any(m.get("message_id") == marker for m in thread["messages"]):
                pl = _polish(job)
                labels = {
                    "draft": ("Plan do sprawdzenia", "Review the proposed plan"),
                    "reviewed": ("Recenzja zakończona. Zatwierdź plan", "Review complete. Approve the plan"),
                    "approved": ("Plan zatwierdzony. Możesz rozpocząć pracę", "Approved. Ready to start"),
                    "declined": ("Plan odrzucony", "Declined"),
                    "failed": ("Praca zatrzymana", "Work stopped"),
                    "interrupted": ("Przerwano. Sprawdź stan przed ponowieniem", "Interrupted. Check before retrying"),
                    "linked": ("Dołączono zadanie", "Linked task"),
                }
                title = labels[stage][0 if pl else 1]
                content = f"{job.get('notice') or title} · {job['goal']}"[:3800]
                thread["messages"].append(dict(message_id=marker, role="assistant", content=content,
                                                created_at=now, model_status="host", code_read_used=True))
                thread.update(updated_at=now, has_code_read_turns=True, last_message_preview=content[:140],
                              message_count=len(thread["messages"]), pending_action=None)
                if thread.get("title") == "New chat":
                    thread["title"] = job["goal"][:100]
            auth._atomic_write_json_0600(self.store._thread_file(self.tid), thread)

    def _recover(self, job):
        """Under workspace.lock, reconcile an abandoned operation without executing it."""
        stage = job["stage"]
        previous = job.pop("return_stage", None)
        job.pop("notice", None)
        if stage == "approving" and job.get("data"):
            run_id = "arch-" + job["id"][:18]
            for row in self.discover(self.server.runs_root):
                if row.get("run_id") != run_id or not row.get("state_dir"):
                    continue
                try:
                    _, approval = runner._load_and_verify_approval(Path(row["state_dir"]))
                except (ValueError, RuntimeError, OSError):
                    continue
                if (approval["run_id"] == run_id and approval["repo_root"] == str(self.repo)
                        and approval["plan_sha256"] == arch.digest(job["data"])
                        and approval["base_sha"] == job["base"]):
                    job.update(stage="approved", run_key=row["run_key"], error="")
                    return
        if not previous and stage in ("reviewing", "approving"):
            previous = "draft" if stage == "reviewing" else "reviewed"
        restored = previous if job.get("data") and previous in ("draft", "reviewed") else "interrupted"
        job.update(stage=restored, error="interrupted")

    def _read(self, path):
        job = auth._read_json_nofollow(path)
        if not job or job["binding"] != [self.node, self.uid, self.tid]:
            raise Conflict("workspace_changed")
        if job["stage"] in BUSY:
            with open(path.with_suffix(".active"), "a+b", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW, 0o600)) as fd:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return job
                # No worker owns this operation. Never replay a paid call on a read.
                self._recover(job)
                auth._atomic_write_json_0600(path, job)
                self._publish(job)
        return job

    @property
    def library_home(self):
        return Path(os.getenv("NESTRA_LIBRARY_HOME") or self.store.auth_dir.parent / "library")

    def library_info(self):
        """Show advice, without sending library paths or unrelated tools to paired clients."""
        import nestra_library as lib
        import nestra_improvements as imp
        try:
            state = lib.status(self.uid, home=self.library_home)
            context = imp.conversation_context(self.uid, auth_dir=self.store.auth_dir, home=self.library_home)
            opted_out = state["decision"] in ("project", "defer")
            return dict(decision=state["decision"], configured=state["configured"], sync=state["sync"],
                        conflicts=0 if opted_out else len(state["conflicts"]), summary=context["summary"],
                        status=context["status"])
        except (ValueError, KeyError, OSError, TypeError):
            return None

    def library_choice(self, body):
        """Only local Mac UI may select storage or change persistent tool preferences."""
        import nestra_library as lib
        if not self.principal.is_loopback_owner:
            raise PermissionError("manual_review_required_on_mac")
        self._check()
        if body.get("project_uid") != self.uid or body.get("node_id") != self.node:
            raise Conflict("project_changed")
        args = body.get("settings")
        if not isinstance(args, dict):
            raise ValueError("invalid_library_settings")
        if set(args) == {"decision"}:
            lib.decide(self.uid, args["decision"], home=self.library_home)
            return self.library_info()
        required = {"repo", "host", "library", "peers", "existing", "folder", "remote", "visibility"}
        if (set(args) != required or type(args["existing"]) is not bool
                or not isinstance(args["peers"], list)
                or not all(isinstance(args[k], str) for k in required - {"peers", "existing"})
                or not Path(args["repo"]).expanduser().is_absolute()):
            raise ValueError("invalid_library_settings")
        result = lib.setup(self.uid, **args, approve=body.get("approval"), home=self.library_home)
        if "approval" in result:
            return dict(approval=result["approval"], preview=json.dumps(result, indent=2, ensure_ascii=False))
        return self.library_info()

    def view(self):
        with _lock(self.mutex):
            jobs = [self._read(p) for p in self.root.glob("job_*.json")]
        runs = self._runs()
        self._check()
        return dict(node_id=self.node, thread_id=self.tid, project_id=self.pid, project_uid=self.uid,
                    library=self.library_info(), runs=runs, jobs=[_public(j, self.repo, self.node) for j in sorted(jobs, key=lambda x: x["created"], reverse=True)])

    def submit(self, body):
        action, req = body.get("action"), body.get("request_id")
        if not isinstance(req, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{8,80}", req):
            raise ValueError("invalid_request_id")
        signature = arch.digest(body)
        with _lock(self.mutex):
            self._check()
            if action == "link":
                key = body.get("run_key")
                match = next((r for r in self._runs() if r["run_key"] == key), None)
                if not match:
                    raise Conflict("unknown_project_task")
                if not match["linked"]:
                    self._publish(dict(id=arch.digest(key)[:24], stage="linked", goal=match["title"], run_key=key))
                return
            for file in self.root.glob("job_*.json"):
                old = self._read(file)
                if req in old["requests"]:
                    if old["requests"][req] != signature:
                        raise Conflict("request_changed")
                    return
                if old["stage"] in BUSY:
                    raise Conflict("operation_in_progress")
            if action in ("plan", "review", "assess") and os.getenv("NESTRA_CHAT_LLM_DISABLED", "").strip() == "1":
                raise Conflict("model_disabled")
            if action == "plan":
                if set(body) != {"action", "request_id", "goal", "scope", *LIMITS}:
                    raise ValueError("invalid_fields")
                limits = {k: body[k] for k in LIMITS}
                if not all(type(v) is int and 0 < v <= LIMITS[k] for k, v in limits.items()):
                    raise ValueError("invalid_limits")
                goal = body.get("goal")
                if not isinstance(goal, str) or not goal.strip() or len(goal) > 8000:
                    raise ValueError("invalid_goal")
                goal = secrets_guard.RedactionGuard().scrub_text(goal.strip())
                target = _target(self.repo)
                base = self._head(dict(target=target))
                job = dict(id=secrets.token_hex(16), binding=[self.node, self.uid, self.tid],
                           created=time.time_ns(), stage="planning", goal=goal, base=base, target=target,
                           scope=arch.scope(body["scope"]), limits=limits, requests={})
                path = self.root / ("job_" + job["id"] + ".json")
            else:
                job_id = body.get("job_id")
                if (set(body) != {"action", "request_id", "job_id", "expected_sha256"}
                        or not isinstance(job_id, str) or not re.fullmatch("[a-f0-9]{32}", job_id)):
                    raise ValueError("invalid_decision")
                path = self.root / ("job_" + job_id + ".json")
                job = self._read(path)
                if (job["stage"], action) not in {("draft", "review"), ("reviewed", "approve"),
                                                    ("draft", "assess"), ("reviewed", "assess"),
                                                    ("draft", "decline"), ("reviewed", "decline")}:
                    raise Conflict("stale_decision")
                if arch.digest(job["data"]) != body.get("expected_sha256"):
                    raise Conflict("plan_changed")
                if action == "decline":
                    job.pop("notice", None)
                    job.update(stage="declined", error="")
                    job["requests"][req] = signature
                    auth._atomic_write_json_0600(path, job)
                    self._publish(job)
                    return
                if _draft(job)["base_sha"] != job["base"]:
                    raise Conflict("plan_changed")
                if action == "assess":
                    self._check(job["base"])
                    if len(job["requests"]) >= 12:
                        raise Conflict("assessment_limit")
                    job.update(return_stage=job["stage"], stage="assessing", error="")
                elif not self.principal.is_loopback_owner and _mac_only(job["data"]):
                    self._check(job["base"])
                    raise PermissionError("manual_review_required_on_mac")
                else:
                    job.update(return_stage=job["stage"], stage="reviewing" if action == "review" else "approving", error="")
                    job.pop("notice", None)
            # Never consume a decision ID until the pinned generation is usable.
            # Only a new plan may fall back to another healthy release.
            worker = live.resolve(job.get("worker_version"))
            if worker:
                job["worker_version"] = worker.version
            job["requests"][req] = signature
            active = os.open(path.with_suffix(".active"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
                auth._atomic_write_json_0600(path, job)
                threading.Thread(target=self._work, name="nestra-workspace-" + job["id"], args=(job, path, active), daemon=True).start()
            except BaseException:
                os.close(active)
                raise

    def _refresh(self, job, path):
        """One comparison per request. A new digest always goes back to the owner."""
        head = self._head(job)
        if not job.get("target", {}).get("branch") or head == job["base"]:
            raise Conflict("target_changed")
        draft = _draft(job)
        # Keep the operation busy while publishing progress. On a crash, the
        # active lock is released and recovery restores the saved version.
        checkpoint = dict(job, notice=("Sprawdzam wpływ zmian. Żadne polecenia nie zostaną uruchomione."
                                       if _polish(job) else "Checking changes. No commands will run."))
        if checkpoint["stage"] == "draft":
            checkpoint["stage"] = "planning"
        if len(json.dumps(checkpoint, indent=2, ensure_ascii=False).encode()) <= 990_000:
            with _lock(self.mutex):
                auth._atomic_write_json_0600(path, checkpoint)
        if "architect" in job["data"]:
            arch.authorize(job["data"], self.repo, arch.digest(job["data"]), job["base"])
        # Keep the exact original (including completed proofs and reviews) out
        # of the active job's size budget. Never replay it on a workspace read.
        original = arch.digest(job["data"])
        auth._atomic_write_json_0600(path.with_suffix("." + original + ".snapshot"), job["data"])
        revised, change = arch.reconcile_draft(self.repo, draft, head)
        if self._head(job) != head:
            raise Conflict("base_moved_again")
        change["previous_sha256"] = original
        tasks = change["tasks"]
        if _polish(job):
            impact = ("Zaktualizowano zadania " + ", ".join(tasks) if tasks else "Zadania pozostają bez zmian")
            notice = impact + ". Sprawdź nową wersję i zleć ponowną recenzję."
        else:
            impact = ("Updated tasks " + ", ".join(tasks) if tasks else "No task changes needed")
            notice = impact + ". Inspect the new draft and authorize a fresh review."
        candidate = dict(job, stage="draft", data=revised, base=head, notice=notice, change=change, error="")
        candidate.pop("return_stage", None)
        if len(json.dumps(candidate, indent=2, ensure_ascii=False).encode()) > 990_000:
            raise Conflict("plan_too_large")
        job.clear()
        job.update(candidate)

    def _operate(self, job, path):
        def guard():
            if self._head(job) != job["base"]:
                raise arch.BaseMoved("base_changed")

        if job["stage"] == "planning":
            brief = "Use registered safe test profiles for all checks and experiments. Prefer python3 -m unittest, swift test or cargo test. Avoid shell and inline code."
            draft = arch.prepare(self.repo, job["goal"], job["scope"], job["limits"], research=brief,
                                 base_sha=job["base"], recheck=self._check)
            if draft["base_sha"] != job["base"]:
                raise Conflict("plan_changed")
            job.update(stage="draft", return_stage="draft", data=draft)
            guard()
        elif job["stage"] == "assessing":
            guard()
            readiness.predict(self.repo, _draft(job), recheck=guard)
            job.update(stage=job.pop("return_stage"))
        elif job["stage"] == "reviewing":
            guard()
            plan = arch.review(self.repo, job["data"], arch.digest(job["data"]), recheck=guard)
            guard()
            job.update(stage="reviewed", data=plan)
        else:
            guard()
            plan_file = path.with_suffix(".plan")
            auth._atomic_write_json_0600(plan_file, job["data"])
            guard()
            try:
                result = self.approve(runs_root=self.server.runs_root, repo_path=str(self.repo),
                    worker_version=job.get("worker_version"),
                    plan_path=str(plan_file), run_id="arch-" + job["id"][:18],
                    expected_plan_sha256=arch.digest(job["data"]), expected_base_sha=job["base"],
                    reviewed_on_mac=self.principal.is_loopback_owner, architect_consent=True)
            except ValueError as err:
                # The approval writer also checks the SHA after the last guard.
                if str(err).startswith("draft_base_commit_mismatch:"):
                    raise arch.BaseMoved("base_changed") from err
                raise
            job.update(stage="approved", run_key=result["run_key"])
        job.pop("return_stage", None)

    def _attempt(self, job, path):
        try:
            self._operate(job, path)
        except arch.BaseMoved:
            self._refresh(job, path)

    def _work(self, job, path, active):
        try:
            try:
                with live.bind(job.get("worker_version")):
                    self._attempt(job, path)
            except (ValueError, RuntimeError, OSError, TypeError, KeyError) as err:
                reason = "operation_failed"
                if isinstance(err, Conflict):
                    reason = str(err)
                elif isinstance(err, arch.AmbiguousChange):
                    reason = "change_conflict"
                elif isinstance(err, PermissionError):
                    reason = "permissions_changed"
                elif isinstance(err, ValueError):
                    reason = "validation_failed"
                if reason in ("change_conflict", "target_changed", "base_moved_again"):
                    problems = {
                        "change_conflict": ("Nie da się jednoznacznie przypisać zmian do zadań",
                                            "Git changes need manual reconciliation"),
                        "target_changed": ("Zmieniono gałąź lub katalog Git", "The original Git target is unavailable"),
                        "base_moved_again": ("Podczas sprawdzania pojawił się kolejny commit",
                                             "Another commit arrived while checking changes"),
                    }
                    job["notice"] = (problems[reason][0] + ". Plan jest zapisany. Sprawdź zmiany na Macu."
                                     if _polish(job) else problems[reason][1] + ". Plan saved. Check changes on the Mac.")
                job.update(stage=job.pop("return_stage", "failed"), error=reason)
            if len(json.dumps(job, indent=2, ensure_ascii=False).encode()) > 990_000:
                data = job.pop("data", None)
                if data:
                    auth._atomic_write_json_0600(path.with_suffix(".oversize"), data)
                job.update(stage="failed", error="plan_too_large")
            with _lock(self.mutex):
                try:
                    auth._atomic_write_json_0600(path, job)
                    self._publish(job)
                finally:
                    # The next decision can arrive as soon as the new stage
                    # is visible. Release this operation before the mutex.
                    fcntl.flock(active, fcntl.LOCK_UN)
        finally:
            os.close(active)
