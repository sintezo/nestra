"""Private intervention history and opt-in proposals for recurring manual work."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import unicodedata
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import nestra_auth as na
import nestra_ideas as ni
import nestra_secrets as ns

_SUGGESTIONS = {
    "manual_click": "Expose a repeatable command for this step and verify its result.",
    "auth_login": "Check sign-in status before launch and prompt for renewal only when required.",
    "env_setup": "Check required tools and versions before launch and show missing setup steps.",
    "scope_fix": "Check planned paths against approved scope before editing and flag exceptions for the owner.",
    "other": "Add a preflight check for this recurring blocker and report the recovery steps.",
}
CATEGORIES = ("owner_decision", *_SUGGESTIONS)
# RedactionGuard covers known providers and literal values. Drop an entire ambiguous
# credential-bearing field rather than guessing where a quoted or multiline value ends.
_CREDENTIAL = re.compile(
    r"""(?ix)
    \bbearer\s+\S+ | \bbasic\s+[A-Za-z0-9+/]{12,}={0,2} | -----BEGIN\s+[^\n]*PRIVATE\s+KEY |
    \b[\w.-]{0,80}(?:token|secret|password|passwd|key|authorization|cookie)
    ["']?\s*[:=] | ://[^/\s]+:[^/\s]+@ |
    \b(?:api[ _-]?key|access[ _-]?token|password|token|secret)\s+["']?[\w+/.-]{12,} |
    \b(?:sk[-_]|gh[pousr]_|github_pat_|xox[baprs]-|nst_|AIza|AKIA|eyJ)[\w.-]{8,}
    """
)
_MAX_LINE = 64 * 1024
_TEXT_FIELDS = ("what_user_did", "why_needed", "task_summary")
_LABELS = ("source", "run_id", "milestone", "project_id", "project_uid")


# Only these closed choices cross the Decision Inbox -> registry boundary.
# Product/scope decisions always use the existing owner-decision path.
MANUAL_STEPS = {
    "auth_login": ("Sign in on the Mac", "A required sign-in must be renewed."),
    "env_setup": ("Finish local setup", "The required environment is not ready."),
    "manual_click": ("Complete the manual step", "The interface requires a manual interaction."),
}
_OUTCOMES = {
    "answered": "Owner replied in the Decision Inbox",
    "confirmed": "Owner confirmed the requested step",
    "declined": "Owner could not complete the step",
    "retried": "The runner started another attempt",
    "completed": "The run completed",
}


def _rows(stream):
    while line := stream.readline(_MAX_LINE):
        if not line.endswith(b"\n"):
            while line and not line.endswith(b"\n"):
                line = stream.readline(_MAX_LINE)
            continue
        try:
            row = json.loads(line.decode())
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            yield row


def _guard() -> ns.RedactionGuard:
    return ns.RedactionGuard(
        value for key, value in os.environ.items()
        if key.startswith("NESTRA_SECRET_") or key.endswith(("_TOKEN", "_API_KEY", "_PASSWORD", "_SECRET"))
    )


def _clean(value: str, guard: ns.RedactionGuard, limit: int = 1024) -> str:
    if not isinstance(value, str) or len(value) > _MAX_LINE:
        raise ValueError("invalid intervention text")
    value = unicodedata.normalize("NFKC", guard.scrub_text(value))
    value = "".join(c for c in value if c.isspace() or c.isprintable())
    value = guard.scrub_text(" ".join(value.split()))
    if _CREDENTIAL.search(value):
        return ns.REDACTED_PLACEHOLDER
    return value[:limit]


def _fingerprint(category: str, why: str) -> str:
    # Varying descriptions of the user's action can have the same underlying cause.
    normalized = " ".join(re.findall(r"\w+", why.casefold()))
    return hashlib.sha256(f"{category}\n{normalized}".encode()).hexdigest()[:24]


class InterventionStore:
    def __init__(self, auth_dir: Path, *, nonblocking: bool = False,
                 redactor: ns.RedactionGuard | None = None):
        self.auth_dir = Path(auth_dir).expanduser()
        self.path = self.auth_dir / "interventions.jsonl"
        self.nonblocking = nonblocking
        self.guard = _guard()
        self.redactor = redactor

    def _text(self, value: str, limit: int = 1024) -> str:
        if self.redactor:
            value = _clean(value, self.redactor, _MAX_LINE)
        return _clean(value, self.guard, limit)

    @contextmanager
    def _locked(self, *, write: bool) -> Iterator[int]:
        na.reject_symlink_chain(self.path)
        self.auth_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | os.O_APPEND if write else os.O_RDONLY
        fd = os.open(self.path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                raise ValueError("invalid intervention file")
            mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
            fcntl.flock(fd, mode | (fcntl.LOCK_NB if self.nonblocking else 0))
            if stat.S_IMODE(info.st_mode) != 0o600:
                os.fchmod(fd, 0o600)
            yield fd
        finally:
            os.close(fd)

    def record(
        self, category: str, what_user_did: str, why_needed: str, *,
        run_id: str | None = None, milestone: str | None = None, session: int | str | None = None,
        project_id: str | None = None, project_uid: str | None = None,
        automatable: bool | None = None, source: str = "runner", task_summary: str = "",
        event_key: str | None = None, status: str | None = None,
    ) -> dict[str, Any]:
        if category not in CATEGORIES or (automatable is not None and type(automatable) is not bool):
            raise ValueError("invalid category or automatable flag")
        if type(session) is not int and session is not None:
            session = self._text(session, 128)
        what = self._text(what_user_did)
        why = self._text(why_needed)
        if not what or not why:
            raise ValueError("what_user_did and why_needed are required")
        if category == "owner_decision":
            automatable = False
        elif automatable is None and category != "other":
            automatable = True
        row = {
            "intervention_id": "int_" + secrets.token_hex(8), "ts": na.utc_now(),
            "category": category, "what_user_did": what, "why_needed": why,
            "task_summary": self._text(task_summary),
            "session": session, "automatable": automatable,
            "fingerprint": _fingerprint(category, why),
        }
        labels = dict(source=source, run_id=run_id, milestone=milestone,
                      project_id=project_id, project_uid=project_uid)
        row.update({k: self._text(v, 128) if v is not None else None for k, v in labels.items()})
        if event_key is not None:
            if not re.fullmatch(r"[a-f0-9]{16}", event_key) or status not in ("waiting", "blocked"):
                raise ValueError("invalid intervention event")
            row.update(intervention_id="int_" + event_key, status=status)
        self._append(row)
        return row

    def outcome(self, event_key: str, status: str) -> None:
        if status not in _OUTCOMES or not re.fullmatch(r"[a-f0-9]{16}", event_key):
            raise ValueError("invalid intervention outcome")
        self._append({"outcome_for": "int_" + event_key, "status": status, "ts": na.utc_now()})

    def _append(self, row: dict[str, Any]) -> None:
        data = (json.dumps(row, ensure_ascii=False) + "\n").encode()
        with self._locked(write=True) as fd:
            # Keep crash debris isolated without rewriting or truncating history.
            size = os.fstat(fd).st_size
            if size and os.pread(fd, 1, size - 1) != b"\n":
                data = b"\n" + data
            if os.write(fd, data) != len(data):
                raise OSError("incomplete intervention write")

    def _entries(self, project_id: str | None, category: str | None = None,
                 project_uid: str | None = None) -> Iterator[dict[str, Any]]:
        if category is not None and category not in CATEGORIES:
            raise ValueError("invalid category")
        try:
            with self._locked(write=False) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
                # Fold the small completion markers into the original incidents.
                # Two passes under one shared lock preserve order without storing free text.
                outcomes = {}
                for row in _rows(stream):
                    key = row.get("outcome_for")
                    if (isinstance(key, str) and re.fullmatch(r"int_[a-f0-9]{16}", key)
                            and isinstance(row.get("status"), str) and row["status"] in _OUTCOMES
                            and isinstance(row.get("ts"), str)
                            and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", row["ts"])):
                        outcomes.setdefault(key, (row["status"], row["ts"]))
                stream.seek(0)
                for row in _rows(stream):
                    if row.get("category") not in CATEGORIES:
                        continue
                    if project_id is not None and row.get("project_id") != project_id:
                        continue
                    if project_uid and row.get("project_uid") != project_uid:
                        continue
                    if category is not None and row["category"] != category:
                        continue
                    if not all(isinstance(row.get(k), str) and row[k] for k in
                               ("intervention_id", "ts", "what_user_did", "why_needed", "fingerprint")):
                        continue
                    if "automatable" not in row or type(row["automatable"]) not in (bool, type(None)):
                        continue
                    # Preserve structural fields even if a literal secret happens
                    # to be a substring of a category. Re-scrub the free text.
                    if not (re.fullmatch(r"[a-f0-9]{24}", row["fingerprint"])
                            and re.fullmatch(r"int_[a-f0-9]{16}", row["intervention_id"])
                            and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", row["ts"])):
                        continue
                    result = {k: row[k] for k in ("category", "automatable", "fingerprint", "intervention_id", "ts")}
                    for field in _TEXT_FIELDS:
                        result[field] = self._text(row[field]) if isinstance(row.get(field), str) else ""
                    for field in (*_LABELS, "session"):
                        result[field] = self._text(row[field], 128) if isinstance(row.get(field), str) else None
                    if type(row.get("session")) is int:
                        result["session"] = row["session"]
                    if row.get("status") in ("waiting", "blocked"):
                        result["status"] = row["status"]
                        outcome = outcomes.get(row["intervention_id"])
                        if outcome:
                            status, ts = outcome
                            result.update(status=status, updated_at=ts, what_user_did=_OUTCOMES[status])
                    yield result
        except FileNotFoundError:
            return

    def list_entries(self, limit: int = 100, project_id: str | None = None,
                     category: str | None = None, *, project_uid: str | None = None) -> list[dict[str, Any]]:
        if type(limit) is not int or limit < 0:
            raise ValueError("invalid limit")
        return list(reversed(deque(self._entries(project_id, category, project_uid), maxlen=limit)))

    def analyze_patterns(self, project_id: str | None = None, *,
                         project_uid: str | None = None, recent: int = 0) -> dict[str, Any]:
        history = deque(maxlen=recent)
        # Partition first. Even identical causes must never count an explicit veto
        # toward the automation threshold.
        friction, decisions = {}, {}
        for row in self._entries(project_id, project_uid=project_uid):
            history.append(row)
            category = row["category"]
            owner = category == "owner_decision" or row["automatable"] is False
            bucket = decisions if owner else friction
            key = (category, row["fingerprint"])
            pattern = bucket.setdefault(key, {
                "category": category, "fingerprint": row["fingerprint"], "count": 0,
                "why_needed": row["why_needed"], "automatable": False,
            })
            pattern["count"] += 1
            pattern["last_seen"] = row["ts"]
            if not owner and (row["automatable"] is True or pattern["count"] >= 2):
                pattern["automatable"] = True
                pattern["suggested_automation"] = _SUGGESTIONS[category]

        def ranked(items):
            return sorted(items, key=lambda p: (-p["count"], p["fingerprint"]))

        return {
            "delegatable_friction": ranked(p for p in friction.values() if p["automatable"]),
            "owner_decisions": ranked(decisions.values()),
            **({"recent": list(reversed(history))} if recent else {}),
        }

    def propose_automation_ideas(
        self, idea_store: ni.IdeaStore, *, project_id: str, project_uid: str, min_occurrences: int = 2,
        fingerprint: str | None = None,
    ) -> list[dict[str, Any]]:
        if not project_id or not project_uid or type(min_occurrences) is not int or min_occurrences < 2:
            raise ValueError("a project and at least two occurrences are required")
        created = []
        patterns = self.analyze_patterns(project_id, project_uid=project_uid)
        for pattern in patterns["delegatable_friction"]:
            if pattern["count"] < min_occurrences or (fingerprint is not None and pattern["fingerprint"] != fingerprint):
                continue
            idea, added = idea_store.add_idea(
                project_uid=project_uid, source={"role": "agent"},
                text=f"{pattern['suggested_automation']} Context: {pattern['why_needed']}",
                why=f"Recorded {pattern['count']} times in the intervention registry.",
                event_id="intervention:" + pattern["fingerprint"], as_candidate=True,
            )
            if added:
                created.append(idea)
        return created


def _blocker(reason: str) -> tuple[str, str]:
    # Only controlled descriptions cross into the read-scoped registry. Never
    # copy prompts, paths, command output or provider errors from the journal.
    reason = reason.casefold()
    if any(s in reason for s in ("tamper", "approval", "owner decision", "owner_decision")):
        return "owner_decision", "The owner must review the approved plan or permissions."
    if "scope" in reason:
        return "scope_fix", "Changes fell outside the approved paths."
    if any(s in reason for s in ("auth", "login", "sign in", "credential", "secret_unavailable", "token")):
        return "auth_login", "A required credential or sign-in was unavailable."
    if "manual_click" in reason or "manual click" in reason:
        return "manual_click", "A manual interface step was required."
    if any(s in reason for s in ("binary", "launch", "not found", "missing", "environment", "env_setup",
                                 "unavailable", "dependency", "unexecutable", "branch_mismatch")):
        return "env_setup", "The worker or verification environment was unavailable."
    if "timeout" in reason or "timed out" in reason:
        return "other", "A verification step timed out."
    return "other", "Run checks failed and require investigation."


def record_run_intervention(
    status: str, *, run_id: str, reason: str = "", milestone: str | None = None,
    session: int | None = None, repo_root: str | None = None,
    redactor: ns.RedactionGuard | None = None, event_key: str | None = None,
    manual_step: str | None = None,
) -> None:
    """Best-effort side channel. Never wait for the registry or a project writer."""
    auth_dir = na.default_auth_dir()
    store = InterventionStore(auth_dir, nonblocking=True, redactor=redactor)
    if status in _OUTCOMES and event_key:
        store.outcome(event_key, status)
        return
    if status == "WAITING_FOR_OWNER" and manual_step in MANUAL_STEPS:
        category, why = manual_step, MANUAL_STEPS[manual_step][1]
    elif status == "WAITING_FOR_OWNER":
        category, why = "owner_decision", "An open Decision Inbox question requires owner judgment."
    elif status == "BLOCKED":
        category, why = _blocker(reason)
    else:
        return
    project = {}
    if repo_root:
        # ProjectRegistry publishes by atomic rename. Read one bounded snapshot
        # without taking its blocking lock, running Git or importing observations.
        try:
            snapshot = ni._read_json(auth_dir / "projects.json", 1024 * 1024)
            project = next((p for p in snapshot["projects"].values()
                            if isinstance(p, dict) and p.get("repo_path") == repo_root), {})
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            pass
    requested = "Owner input requested" if category == "owner_decision" else "Manual recovery requested"
    if status == "WAITING_FOR_OWNER" and category in MANUAL_STEPS:
        requested = MANUAL_STEPS[category][0]
    store.record(
        category, requested, why, event_key=event_key, status="waiting" if status == "WAITING_FOR_OWNER" else "blocked",
        task_summary=MANUAL_STEPS[category][0] if category in MANUAL_STEPS else requested,
        run_id=run_id, milestone=milestone, session=session,
        project_id=project.get("project_id"), project_uid=project.get("project_uid"),
        automatable=category != "owner_decision",
    )
