"""Project-local Idea Hive and one-way import of optional runner observations."""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import stat
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import nestra_auth as na
import nestra_secrets as ns

VALID_KINDS = ("idea", "hypothesis", "observation")
VALID_STATES = ("captured", "candidate", "archived")
MAX_OBS_PER_MILESTONE = 1
MAX_OBS_PER_RUN = 3
MAX_TEXT_CHARS = 1024
MAX_WHY_CHARS = 1024
MAX_CANDIDATE_VERSION_CHARS = 32
MAX_CANDIDATE_NOTE_CHARS = 512
DEFAULT_STALE_AGENT_DAYS = 30
_MAX_OBS_BYTES = 64 * 1024


def normalize_idea_text(text: str) -> str:
    return " ".join(text.lower().split())


def _plain(text: str, limit: int, guard: ns.RedactionGuard) -> str:
    if not isinstance(text, str):
        raise ValueError("expected plain text")
    value = guard.scrub_text(text).replace("\r\n", "\n").replace("\r", "\n")
    value = "".join(c for c in value if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs", "Cf"))
    return guard.scrub_text(value).strip()[:limit]


def _source(source: dict[str, Any] | None, guard: ns.RedactionGuard) -> dict[str, Any]:
    source = source or {}
    role = source.get("role", "owner")
    if role not in ("owner", "worker", "reviewer", "agent"):
        raise ValueError("invalid idea source role")
    result = {"role": role}
    for key in ("run_id", "milestone", "commit"):
        value = source.get(key)
        result[key] = (_plain(value, 128, guard) or None) if isinstance(value, str) else None
    return result


def _read_json(path: Path, limit: int | None = None) -> Any:
    """Never wait for a writer on a FIFO. Bound untrusted evidence before decoding."""
    na.reject_symlink_chain(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("expected a regular file with one link")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read() if limit is None else stream.read(limit + 1)
    finally:
        os.close(fd)
    if limit is not None and len(data) > limit:
        raise ValueError("observation file too large")
    return json.loads(data.decode("utf-8"))


class IdeaStore:
    """Serialize each project's read-modify-write transactions independently."""

    def __init__(self, auth_dir: Path):
        self.auth_dir = auth_dir.expanduser()

    @contextmanager
    def _locked(self, uid: str) -> Iterator[tuple[Path, dict[str, Any]]]:
        if not re.fullmatch(r"proj_[0-9a-f]{12}", uid):
            raise ValueError("invalid project_uid")
        directory = self.auth_dir / "ideas" / uid
        lock = directory / ".ideas.lck"
        na.reject_symlink_chain(lock)
        # A linked worktree has a .git file, a regular checkout has a directory.
        if any((folder / ".git").exists() for folder in lock.resolve().parents):
            raise ValueError("idea storage must be outside a Git worktree")
        for folder in (self.auth_dir, directory.parent, directory):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(folder, 0o700)
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("invalid idea lock")
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            path = directory / "ideas.json"
            try:
                data = _read_json(path)
            except FileNotFoundError:
                data = {"ideas": [], "imported_event_ids": {}}
            yield path, data
        finally:
            os.close(fd)

    @staticmethod
    def _update(path: Path, data: dict[str, Any], idea: dict[str, Any]) -> None:
        idea["updated_at"] = na.utc_now()
        idea["revision"] += 1
        # Keep mutation order as the tiebreaker for timestamps in the same second.
        data["ideas"].remove(idea)
        data["ideas"].append(idea)
        na._atomic_write_json_0600(path, data)

    def add_idea(
        self, *, project_uid: str, text: str, kind: str = "idea", why: str = "",
        source: dict[str, Any] | None = None, event_id: str | None = None,
        redactor: ns.RedactionGuard | None = None, as_candidate: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        guard = redactor or ns.RedactionGuard()
        with self._locked(project_uid) as (path, data):
            ideas = data["ideas"]
            events = data["imported_event_ids"]
            if event_id and event_id in events:
                key = events[event_id]
                return next((i for i in ideas if i["id"] == key), {"id": key}), False

            text = _plain(text, MAX_TEXT_CHARS, guard)
            why = _plain(why, MAX_WHY_CHARS, guard)
            if not text or kind not in VALID_KINDS:
                raise ValueError("invalid idea text or kind")
            origin = _source(source, guard)
            now = na.utc_now()
            captured_at = (source or {}).get("captured_at")
            if not isinstance(captured_at, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", captured_at):
                captured_at = now
            occurrence = {**origin, "captured_at": captured_at}
            normalized = normalize_idea_text(text)
            for idea in ideas:
                if idea["state"] == "archived" or normalize_idea_text(idea["text"]) != normalized:
                    continue
                idea["occurrences"] += 1
                idea["sources"] = (idea["sources"] + [occurrence])[-20:]
                if event_id:
                    events[event_id] = idea["id"]
                self._update(path, data, idea)
                return idea, False

            key = "idea_" + secrets.token_hex(4)
            while any(i["id"] == key for i in ideas):
                key = "idea_" + secrets.token_hex(4)
            idea = {
                "id": key, "project_uid": project_uid, "kind": kind, "text": text, "why": why,
                "source": origin, "sources": [occurrence], "state": "candidate" if as_candidate else "captured",
                "candidate_version": None, "candidate_note": "", "linked_draft_ids": [],
                "occurrences": 1, "created_at": now, "updated_at": now, "revision": 1,
            }
            ideas.append(idea)
            if event_id:
                events[event_id] = key
            na._atomic_write_json_0600(path, data)
            return idea, True

    def list_ideas(
        self, *, project_uid: str, source: str = "all", state: str = "active",
        recurring_only: bool = False, include_stale: bool = False,
        stale_agent_days: int = DEFAULT_STALE_AGENT_DAYS, now_utc: datetime | None = None,
    ) -> list[dict[str, Any]]:
        if source not in ("all", "owner", "agent") or state not in ("active", "all", *VALID_STATES):
            raise ValueError("invalid idea filter")
        now = now_utc or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        cutoff = now - timedelta(days=stale_agent_days)
        with self._locked(project_uid) as (_, data):
            ideas = data["ideas"]
        result = []
        for idea in reversed(ideas):
            owner = idea["source"]["role"] == "owner"
            if source != "all" and (source == "owner") != owner:
                continue
            if state == "active" and idea["state"] == "archived":
                continue
            if state not in ("all", "active", idea["state"]):
                continue
            if recurring_only and idea["occurrences"] < 2:
                continue
            if (not include_stale and state in ("active", "captured") and not owner
                    and idea["state"] == "captured" and idea["occurrences"] == 1
                    and not idea["linked_draft_ids"]
                    and datetime.fromisoformat(idea["updated_at"].replace("Z", "+00:00")) < cutoff):
                continue
            result.append(idea)
        return sorted(result, key=lambda idea: idea["updated_at"], reverse=True)

    def get_idea(self, *, project_uid: str, idea_id: str) -> dict[str, Any] | None:
        with self._locked(project_uid) as (_, data):
            return next((i for i in data["ideas"] if i["id"] == idea_id), None)

    def get_ideas_by_ids(self, *, project_uid: str, idea_ids: list[str]) -> list[dict[str, Any]]:
        if not isinstance(idea_ids, list) or not 1 <= len(idea_ids) <= 5:
            raise ValueError("select 1 to 5 ideas")
        with self._locked(project_uid) as (_, data):
            by_id = {i["id"]: i for i in data["ideas"]}
            if any(not isinstance(key, str) or key not in by_id for key in idea_ids):
                raise ValueError("unknown idea ID")
            return [by_id[key] for key in idea_ids]

    def set_state(
        self, *, project_uid: str, idea_id: str, state: str,
        candidate_version: str | None = None, candidate_note: str | None = None,
        redactor: ns.RedactionGuard | None = None,
    ) -> dict[str, Any]:
        if state not in VALID_STATES:
            raise ValueError("invalid idea state")
        guard = redactor or ns.RedactionGuard()
        if candidate_version is not None and (
            not isinstance(candidate_version, str) or len(candidate_version) > MAX_CANDIDATE_VERSION_CHARS
        ):
            raise ValueError("invalid candidate version")
        with self._locked(project_uid) as (path, data):
            idea = next((i for i in data["ideas"] if i["id"] == idea_id), None)
            if not idea:
                raise KeyError(idea_id)
            idea["state"] = state
            if candidate_version is not None:
                idea["candidate_version"] = _plain(candidate_version, MAX_CANDIDATE_VERSION_CHARS, guard) or None
            if candidate_note is not None:
                idea["candidate_note"] = _plain(candidate_note, MAX_CANDIDATE_NOTE_CHARS, guard)
            self._update(path, data, idea)
            return idea

    def link_draft(self, *, project_uid: str, idea_id: str, draft_id: str) -> dict[str, Any] | None:
        if not isinstance(draft_id, str) or not draft_id.strip():
            raise ValueError("invalid draft ID")
        with self._locked(project_uid) as (path, data):
            idea = next((i for i in data["ideas"] if i["id"] == idea_id), None)
            if idea and draft_id not in idea["linked_draft_ids"]:
                idea["linked_draft_ids"].append(draft_id)
                self._update(path, data, idea)
            return idea


def _records(payload: Any) -> list[Any]:
    if isinstance(payload, dict):
        payload = payload.get("observations", [payload])
    return payload if isinstance(payload, list) else []


def _staged(evidence_dir: Path) -> Iterator[dict[str, Any]]:
    directory = evidence_dir / "observations"
    try:
        na.reject_symlink_chain(directory)
        paths = sorted(directory.glob("*.json"))
    except (OSError, ValueError):
        return
    seen = set()
    counts: dict[str, int] = {}
    guard = ns.RedactionGuard()
    for path in paths:
        try:
            records = _records(_read_json(path, _MAX_OBS_BYTES))
        except (OSError, ValueError, RecursionError):
            continue
        for record in records:
            if not isinstance(record, dict) or record.get("role") not in ("worker", "reviewer"):
                continue
            if not all(isinstance(record.get(k), str) and record[k].strip()
                       for k in ("text", "milestone", "run_id", "event_id")):
                continue
            if not isinstance(record.get("why", ""), str) or not record["event_id"].isprintable():
                continue
            milestone = record["milestone"]
            record["text"] = _plain(record["text"], MAX_TEXT_CHARS, guard)
            normalized = normalize_idea_text(record["text"])
            if not normalized or normalized in seen or counts.get(milestone, 0) >= MAX_OBS_PER_MILESTONE:
                continue
            seen.add(normalized)
            counts[milestone] = counts.get(milestone, 0) + 1
            yield record
            if len(seen) >= MAX_OBS_PER_RUN:
                return


def count_staged_observations(evidence_dir: Path) -> tuple[int, dict[str, int], set[str]]:
    counts: dict[str, int] = {}
    seen = set()
    for rec in _staged(evidence_dir):
        mid = rec["milestone"]
        counts[mid] = counts.get(mid, 0) + 1
        seen.add(normalize_idea_text(rec["text"]))
    return len(seen), counts, seen


def stage_observations_from_file(
    *, out_file: Path, evidence_dir: Path, role: str, run_id: str, milestone: str,
    attempt_id: str, commit_sha: str | None = None, redactor: ns.RedactionGuard | None = None,
) -> list[dict[str, Any]]:
    """Best-effort side channel. Never wait for another writer or propagate a failure."""
    try:
        if role not in ("worker", "reviewer") or not (run_id and milestone and attempt_id):
            return []
        rows = _records(_read_json(out_file, _MAX_OBS_BYTES))
        if not rows:
            return []
        guard = redactor or ns.RedactionGuard()
        directory = evidence_dir / "observations"
        na.reject_symlink_chain(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            total, counts, seen = count_staged_observations(evidence_dir)
            if total >= MAX_OBS_PER_RUN or counts.get(milestone, 0) >= MAX_OBS_PER_MILESTONE:
                return []
            safe_id = re.sub(r"[^a-zA-Z0-9._-]", "_", attempt_id)[:200]
            path = directory / f"{safe_id}.json"
            if path.exists() or path.is_symlink():
                return []
            for idx, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                try:
                    text = _plain(row.get("text", ""), MAX_TEXT_CHARS, guard)
                    why = _plain(row.get("why", ""), MAX_WHY_CHARS, guard)
                except ValueError:
                    continue
                if not text or normalize_idea_text(text) in seen:
                    continue
                record = {
                    "text": text, "why": why, "role": role, "run_id": run_id,
                    "milestone": milestone, "attempt_id": attempt_id, "commit": commit_sha,
                    "captured_at": na.utc_now(), "event_id": f"{run_id}:{attempt_id}:{idx}",
                }
                na._atomic_write_json_0600(path, {"observations": [record]})
                return [record]
        finally:
            os.close(fd)
    except Exception:
        return []
    return []


def import_staged_observations(
    idea_store: IdeaStore, *, project_uid: str, evidence_dir: Path, muted: bool = False,
) -> dict[str, int]:
    stats = {"imported": 0, "deduplicated": 0, "skipped_muted": 0}
    for record in _staged(evidence_dir):
        if muted:
            stats["skipped_muted"] += 1
            continue
        _, created = idea_store.add_idea(
            project_uid=project_uid, kind="observation", text=record["text"],
            why=record.get("why", ""), source=record, event_id=record["event_id"],
        )
        stats["imported" if created else "deduplicated"] += 1
    return stats
