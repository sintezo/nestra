#!/usr/bin/env python3
"""Nestra v0.9.0 — Two-Way Project Chat (`Consult` Read-Only + `Plan` Immutable Drafts).

Security invariants:
- `Consult` mode is strictly read-only over redacted run snapshots (status, digest,
  diff stats, recent events). It has ZERO execution tools, ZERO writes to any
  worktree, and CANNOT approve plans, start/stop runs, or answer blocking questions.
- `Plan` mode (`Vision -> Plan`) generates an immutable versioned draft stored in
  `<auth_dir>/drafts/<draft_id>.json` (`0o600`, `O_NOFOLLOW`, `flock`) bound to:
  `node_id`, target `project_id`/`repo`, `base_commit`, canonical `plan_sha256`,
  `permissions`, `limits`, and secret reference names (`secrets`).
- Chat messages NEVER approve or execute a plan. Turning a draft into an approved
  Autopilot run requires a separate explicit `decide`-scoped approval call binding
  `(node_id, base_commit, plan_sha256, run_id)`.
- All chat context and replies pass through `RedactionGuard` before persistence or return.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import nestra_auth as na
import nestra_run as nr
import nestra_secrets as ns

_DRAFT_ID_RE = re.compile(r"^draft_[a-f0-9]{16}$")
_SCOPE_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_MAX_MESSAGE_CHARS = 4000
_MAX_CHAT_HISTORY = 100


def _git_head_sha(repo_path: Path) -> str:
    proc = subprocess.run(
        ["git", "--no-optional-locks", "rev-parse", "HEAD"],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        check=False,
    )
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", sha):
        raise ValueError(f"Unable to read Git HEAD commit for {repo_path}")
    return sha


def _synthesize_consult_reply(
    *,
    question: str,
    run_snapshot: dict[str, Any],
    changes: dict[str, Any] | None = None,
    redactor: ns.RedactionGuard,
) -> str:
    """Grounded, strictly read-only consultation reply (zero tool execution, zero writes)."""
    q_low = question.lower()
    run_id = str(run_snapshot.get("run_id") or "project")
    status = str(run_snapshot.get("status") or "UNKNOWN")
    done = int(run_snapshot.get("milestones_done") or 0)
    total = int(run_snapshot.get("milestones_total") or 0)
    goal = str(run_snapshot.get("goal") or "")
    reason = str(run_snapshot.get("reason") or "")
    digest = run_snapshot.get("digest") if isinstance(run_snapshot.get("digest"), dict) else None
    milestones = run_snapshot.get("milestones") if isinstance(run_snapshot.get("milestones"), list) else []
    open_q = run_snapshot.get("open_question") if isinstance(run_snapshot.get("open_question"), dict) else None

    lines: list[str] = [f"Project `{run_id}` is currently **{status}** ({done}/{total} steps complete)."]
    if goal:
        lines.append(f"Goal: {goal[:240]}")

    if open_q:
        lines.append(
            f"Waiting for owner decision (`{open_q.get('question_id')}`): {open_q.get('prompt', '')}. "
            "Use the explicit Decision Inbox action (`decide` scope) to submit your answer — chat text alone does not submit decisions."
        )

    if any(k in q_low for k in ("diff", "change", "file", "commit", "zmian")):
        if changes and changes.get("available"):
            files = changes.get("files") or []
            commits = changes.get("commits") or []
            lines.append(
                f"Changes: {len(files)} file(s), +{int(changes.get('total_insertions') or 0)}/-{int(changes.get('total_deletions') or 0)}, "
                f"{len(commits)} commit(s)."
            )
            if files:
                top = ", ".join(str(f.get("path")) for f in files[:6])
                lines.append(f"Touched files: {top}")
        else:
            lines.append("No committed diff is available yet for this run.")

    if any(k in q_low for k in ("block", "fail", "error", "why", "dlacz", "problem", "stop", "next", "co dalej", "digest", "raport")):
        if reason:
            lines.append(f"Latest status note: {reason}")
        if digest:
            if digest.get("blockers"):
                lines.append("Blockers: " + "; ".join(str(b) for b in digest["blockers"][:3]))
            if digest.get("next_decision"):
                lines.append(f"Recommended next decision: {digest['next_decision']}")

    if any(k in q_low for k in ("step", "milestone", "plan", "etap", "krok", "progress", "postęp")):
        for m in milestones[:8]:
            lines.append(f"- {m.get('id')} ({m.get('status')}): {m.get('title')}")

    if len(lines) <= 2:
        current = next((m for m in milestones if m.get("status") != "DONE"), None)
        if current:
            lines.append(f"Current step: {current.get('id')} — {current.get('title')} (attempt {current.get('attempt', 0)}).")
        elif digest and digest.get("next_decision"):
            lines.append(f"Next decision: {digest['next_decision']}")
        if reason:
            lines.append(f"Status detail: {reason}")

    return redactor.scrub_text("\n".join(lines))


def build_plan_from_vision(
    *,
    vision: str,
    allowed_scope: list[str] | None = None,
    limits: dict[str, Any] | None = None,
    secret_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Build a valid canonical v0.6/v0.9 Autopilot plan draft from an owner's vision."""
    clean_vision = " ".join((vision or "").split()).strip()
    if len(clean_vision) < 8:
        raise ValueError("vision must be at least 8 characters describing the desired outcome")
    if len(clean_vision) > 2000:
        raise ValueError("vision must be at most 2000 characters")

    # Split vision into 1-4 concise sentences/clauses for structured milestones.
    raw_clauses = [c.strip(" -•*\t") for c in re.split(r"(?:\n+|(?<=[.!?])\s+|;\s+)", clean_vision) if c.strip(" -•*\t")]
    clauses = raw_clauses[:4] if raw_clauses else [clean_vision]
    scope = [str(s).strip() for s in (allowed_scope or ["worktree"]) if str(s).strip()]
    if not scope:
        scope = ["worktree"]
    validated_secrets = ns.validate_secret_refs(secret_refs or [])

    lim = dict(limits or {})
    wall_s = int(lim.get("wall_s") or 3600)
    sessions = int(lim.get("sessions") or max(4, len(clauses) * 2))
    retries = int(lim.get("retries") or 2)
    session_s = int(lim.get("session_s") or 900)

    criteria = []
    milestones = []
    for idx, clause in enumerate(clauses, 1):
        cid = f"C{idx}"
        mid = f"M{idx}"
        title = clause[:72].rstrip(".,;:")
        criteria.append(
            {
                "id": cid,
                "text": clause[:240],
                "check": ["git", "status", "--porcelain"],
            }
        )
        milestones.append(
            {
                "id": mid,
                "title": title or f"Milestone {idx}",
                "task": clause[:500],
                "covers": [cid],
                "allowed_scope": list(scope),
                "verify": [["git", "status", "--porcelain"]],
                "risk": ["logic"] if idx == len(clauses) else [],
            }
        )

    plan_raw: dict[str, Any] = {
        "version": "0.6",
        "goal": clean_vision[:500],
        "criteria": criteria,
        "limits": {
            "wall_s": wall_s,
            "sessions": sessions,
            "retries": retries,
            "session_s": session_s,
        },
        "permissions": {"allowed_scope": list(scope)},
        "milestones": milestones,
    }
    if validated_secrets:
        plan_raw["secrets"] = validated_secrets
    if lim.get("deadline_utc"):
        plan_raw["limits"]["deadline_utc"] = str(lim["deadline_utc"])
    return nr.normalize_and_validate_plan(plan_raw)


class ChatAndDraftStore:
    """Flock-serialized, `0o600` + `O_NOFOLLOW` store for redacted chat logs and immutable plan drafts."""

    def __init__(self, auth_dir: Path) -> None:
        self.auth_dir = auth_dir.expanduser()
        self._mem_lock = threading.Lock()

    @property
    def _drafts_dir(self) -> Path:
        return self.auth_dir / "drafts"

    @property
    def _chat_dir(self) -> Path:
        return self.auth_dir / "chat"

    @property
    def _lock_path(self) -> Path:
        return self.auth_dir / ".chat.lck"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        na.reject_symlink_chain(self.auth_dir, label="auth_dir")
        self.auth_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.auth_dir, 0o700)
        except OSError:
            pass
        na.reject_symlink_chain(self._lock_path, label=".chat.lck")
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        with self._mem_lock:
            fd = os.open(str(self._lock_path), flags, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _chat_file(self, scope_key: str) -> Path:
        if not _SCOPE_KEY_RE.fullmatch(scope_key):
            raise ValueError("invalid chat scope key")
        digest = hashlib.sha256(scope_key.encode("utf-8")).hexdigest()[:24]
        return self._chat_dir / f"{digest}.json"

    def append_consult_exchange(
        self,
        *,
        scope_key: str,
        question: str,
        run_snapshot: dict[str, Any],
        changes: dict[str, Any] | None = None,
        author: str = "owner",
        redactor: ns.RedactionGuard | None = None,
    ) -> dict[str, Any]:
        clean_q = (question or "").strip()
        if not clean_q:
            raise ValueError("message must be non-empty")
        if len(clean_q) > _MAX_MESSAGE_CHARS:
            raise ValueError(f"message exceeds {_MAX_MESSAGE_CHARS} characters")
        guard = redactor or ns.RedactionGuard()
        scrubbed_q = guard.scrub_text(clean_q)
        reply = _synthesize_consult_reply(
            question=scrubbed_q,
            run_snapshot=guard.scrub_obj(run_snapshot),
            changes=guard.scrub_obj(changes) if changes else None,
            redactor=guard,
        )
        entry = {
            "mode": "consult",
            "ts": na.utc_now(),
            "author": author[:64],
            "question": scrubbed_q,
            "reply": reply,
            "authorized_execution": False,
        }
        with self._locked():
            self._chat_dir.mkdir(parents=True, exist_ok=True)
            path = self._chat_file(scope_key)
            existing = na._read_json_nofollow(path) or {"scope_key": scope_key, "messages": []}
            msgs = existing.get("messages") if isinstance(existing.get("messages"), list) else []
            msgs.append(entry)
            existing["messages"] = msgs[-_MAX_CHAT_HISTORY:]
            na._atomic_write_json_0600(path, existing)
        return entry

    def get_history(self, scope_key: str) -> list[dict[str, Any]]:
        path = self._chat_file(scope_key)
        if not path.exists():
            return []
        with self._locked():
            data = na._read_json_nofollow(path) or {}
            msgs = data.get("messages")
            return list(msgs) if isinstance(msgs, list) else []

    def create_plan_draft(
        self,
        *,
        node_id: str,
        repo_path: Path,
        project_id: str | None,
        vision: str,
        allowed_scope: list[str] | None = None,
        limits: dict[str, Any] | None = None,
        secret_refs: list[str] | None = None,
        author: str = "owner",
        redactor: ns.RedactionGuard | None = None,
    ) -> dict[str, Any]:
        """Generate and persist an IMMUTABLE plan draft bound to node, repo, base_commit, and canonical plan_sha256."""
        na.reject_symlink_chain(repo_path, label="repo_path")
        resolved_repo = repo_path.expanduser().resolve()
        if not resolved_repo.is_dir():
            raise FileNotFoundError(f"repository not found: {resolved_repo}")
        base_commit = _git_head_sha(resolved_repo)
        guard = redactor or ns.RedactionGuard()
        scrubbed_vision = guard.scrub_text(vision)
        plan = build_plan_from_vision(
            vision=scrubbed_vision,
            allowed_scope=allowed_scope,
            limits=limits,
            secret_refs=secret_refs,
        )
        plan_sha = nr._canonical_hash(plan)
        draft_id = f"draft_{secrets.token_hex(8)}"
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", resolved_repo.name).strip("._-")[:48] or "project"
        suggested_run_id = f"{slug}-{draft_id[-6:]}"

        draft = {
            "draft_id": draft_id,
            "version": 1,
            "immutable": True,
            "node_id": node_id,
            "project_id": project_id,
            "repo_path": str(resolved_repo),
            "base_commit": base_commit,
            "plan_sha256": plan_sha,
            "suggested_run_id": suggested_run_id,
            "plan": plan,
            "permissions": plan["permissions"],
            "limits": plan["limits"],
            "secrets": list(plan.get("secrets") or []),
            "created_at": na.utc_now(),
            "created_by": author[:64],
            "approved": False,
            "approved_run_key": None,
        }
        with self._locked():
            self._drafts_dir.mkdir(parents=True, exist_ok=True)
            path = self._drafts_dir / f"{draft_id}.json"
            if path.exists():
                raise FileExistsError(f"draft already exists: {draft_id}")
            na._atomic_write_json_0600(path, draft)
        return draft

    def get_draft(self, draft_id: str) -> dict[str, Any]:
        did = (draft_id or "").strip()
        if not _DRAFT_ID_RE.fullmatch(did):
            raise ValueError("invalid draft_id")
        with self._locked():
            raw = na._read_json_nofollow(self._drafts_dir / f"{did}.json")
            if raw is None:
                raise FileNotFoundError(f"draft not found: {did}")
            return raw

    def list_drafts(self, *, include_paths: bool = False) -> list[dict[str, Any]]:
        if not self._drafts_dir.is_dir():
            return []
        with self._locked():
            out: list[dict[str, Any]] = []
            for p in sorted(self._drafts_dir.glob("draft_*.json")):
                try:
                    raw = na._read_json_nofollow(p)
                except (OSError, ValueError):
                    continue
                if not isinstance(raw, dict):
                    continue
                item = self.public_draft_view(raw, include_paths=include_paths)
                out.append(item)
            return sorted(out, key=lambda d: str(d.get("created_at") or ""), reverse=True)

    @staticmethod
    def public_draft_view(draft: dict[str, Any], *, include_paths: bool = False) -> dict[str, Any]:
        view = {
            "draft_id": draft["draft_id"],
            "version": draft.get("version", 1),
            "immutable": True,
            "node_id": draft["node_id"],
            "project_id": draft.get("project_id"),
            "base_commit": draft["base_commit"],
            "plan_sha256": draft["plan_sha256"],
            "suggested_run_id": draft.get("suggested_run_id"),
            "goal": draft["plan"]["goal"],
            "milestones": [{k: m[k] for k in ("id", "title", "task", "covers", "risk")} for m in draft["plan"]["milestones"]],
            "criteria": [{"id": c["id"], "text": c["text"]} for c in draft["plan"]["criteria"]],
            "permissions": draft["permissions"],
            "limits": draft["limits"],
            "secrets": list(draft.get("secrets") or []),
            "created_at": draft.get("created_at"),
            "approved": bool(draft.get("approved")),
            "approved_run_key": draft.get("approved_run_key"),
        }
        if include_paths:
            view["repo_path"] = draft.get("repo_path")
        return view

    def mark_draft_approved(self, draft_id: str, run_key: str) -> None:
        did = (draft_id or "").strip()
        if not _DRAFT_ID_RE.fullmatch(did):
            raise ValueError("invalid draft_id")
        with self._locked():
            path = self._drafts_dir / f"{did}.json"
            raw = na._read_json_nofollow(path)
            if raw is None:
                raise FileNotFoundError(f"draft not found: {did}")
            raw["approved"] = True
            raw["approved_run_key"] = run_key
            raw["approved_at"] = na.utc_now()
            raw.pop("approving_run_id", None)
            na._atomic_write_json_0600(path, raw)

    def approve_draft_atomically(
        self,
        draft_id: str,
        *,
        run_id: str,
        approve_fn: Any,
    ) -> dict[str, Any]:
        """Serialize the complete draft verification + approval transaction under lock.

        Prevents parallel approvals of the same immutable draft and supports recovery
        if a prior process crashed mid-approval.
        """
        did = (draft_id or "").strip()
        if not _DRAFT_ID_RE.fullmatch(did):
            raise ValueError("invalid draft_id")
        with self._locked():
            path = self._drafts_dir / f"{did}.json"
            raw = na._read_json_nofollow(path)
            if raw is None:
                raise FileNotFoundError(f"draft not found: {did}")
            if raw.get("approved"):
                raise FileExistsError(f"draft_already_approved:{raw.get('approved_run_key') or ''}")
            # Record in-flight intent before invoking approve_fn so crash recovery stays deterministic.
            raw["approving_run_id"] = run_id
            na._atomic_write_json_0600(path, raw)
            try:
                res = approve_fn(raw)
            except Exception:
                raw.pop("approving_run_id", None)
                na._atomic_write_json_0600(path, raw)
                raise
            raw["approved"] = True
            raw["approved_run_key"] = res.get("run_key")
            raw["approved_at"] = na.utc_now()
            raw.pop("approving_run_id", None)
            na._atomic_write_json_0600(path, raw)
            return res
