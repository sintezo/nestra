#!/usr/bin/env python3
"""Nestra v0.17.0 — Mission Control: standalone local Web UI & terminal watch TUI.

Zero-dependency (Python 3.9+ stdlib) control room layered cleanly over
`nestra_run.py` and `~/.nestra/runs/` so Nestra runs completely independently
of T3 Code while remaining 100% compatible with T3 Code sessions.

Key guarantees:
- Strictly loopback-only HTTP server (`127.0.0.1` / `localhost` / `::1`).
- Per-launch cryptographic CSRF token + Host/Origin validation on all POST actions.
- Strictly read-only GET endpoints & non-locking active-runner inspection.
- Symlink refusal & strict directory containment on every run & evidence file.
- Detached background execution (`start_new_session=True`): closing the browser
  or pressing `q` in terminal `watch` leaves Autopilot running undisturbed.
- Clean JSON API ready for future MCP / remote assistant connectors.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import errno
import fcntl
import hashlib
import heapq
import hmac
import http.server
import importlib
import json
import os
import pwd
import re
import secrets
import select
import shlex
import shutil
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import tty
import urllib.parse
import webbrowser
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import nestra_auth as na  # noqa: E402
import nestra_chat as nc  # noqa: E402
import nestra_climb_chat as ncc  # noqa: E402
from nestra_common import classify_runtime_line  # noqa: E402
import nestra_gateway as ng  # noqa: E402
import nestra_ideas as ni  # noqa: E402
import nestra_interventions as interventions  # noqa: E402
import nestra_project_setup as setup  # noqa: E402
import nestra_push as np  # noqa: E402
import nestra_qr as nqr  # noqa: E402
import nestra_run as nr  # noqa: E402
import nestra_secrets as ns  # noqa: E402

import nestra_pipeline as pipeline

import nestra_update as updates
import nestra_live as live

VERSION = "0.51.0"
NESTRA_RUN_SCRIPT = SCRIPT_DIR / "nestra_run.py"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_OS_ROOT_SYMLINKS = frozenset({Path("/var"), Path("/tmp"), Path("/etc")})
_LAUNCH_LOCKS_GUARD = threading.Lock()
_LAUNCH_LOCKS: dict[str, threading.Lock] = {}
_DETACHED_PROCS: list[subprocess.Popen[Any]] = []
_HANDOFF_WATCHERS_LOCK = threading.Lock()
_HANDOFF_WATCHERS: dict[str, int] = {}


def _is_run_lock_file_busy(state_dir: Path) -> bool:
    """Non-blocking `lock` probe for write/launch paths ONLY (never called by read-only GETs)."""
    lock_path = state_dir / nr.STATE_LOCK_FILENAME
    if not lock_path.exists():
        return False
    nr._reject_symlink(lock_path, "lock file")
    lflags = os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        lflags |= os.O_NOFOLLOW
    fd = os.open(str(lock_path), lflags, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _has_pending_answer_for_open_question(state_dir: Path) -> bool:
    st_now = nr.get_status(state_dir)
    if st_now.get("status") == "COMPLETED":
        return False
    oq = st_now.get("open_question")
    if not isinstance(oq, dict):
        return False
    qid = str(oq.get("question_id") or "")
    try:
        qseq = int(oq.get("seq") or 0)
    except (TypeError, ValueError):
        return False
    for item in nr._read_inbox_queue(state_dir):
        if str(item.get("question_id") or "") == qid and int(item.get("expected_state_seq") or 0) == qseq:
            return True
    return False


def _schedule_handoff_resume_watcher(
    runs_root: Path,
    run_key: str,
    st_dir: Path,
    *,
    worker_argv: list[str] | None,
    challenge_argv: list[str] | None,
    auth_dir: Path | None = None,
) -> bool:
    """Block on the runner's `lock` + exiting runner PID teardown, then resume if an open question has a queued answer.

    Eliminates arbitrary polling timeouts when an owner submits an answer during slow runner exit/teardown.
    """
    key = str(st_dir.resolve())
    with _HANDOFF_WATCHERS_LOCK:
        if key in _HANDOFF_WATCHERS:
            _HANDOFF_WATCHERS[key] += 1
            return True
        _HANDOFF_WATCHERS[key] = 1

    def _watch() -> None:
        seen_gen = 0
        try:
            lock_path = st_dir / nr.STATE_LOCK_FILENAME
            nr._reject_symlink(lock_path, "lock file")
            lflags = os.O_CREAT | os.O_RDWR
            if hasattr(os, "O_NOFOLLOW"):
                lflags |= os.O_NOFOLLOW
            while True:
                with _HANDOFF_WATCHERS_LOCK:
                    seen_gen = _HANDOFF_WATCHERS.get(key, seen_gen)

                # 1) Kernel-block on the runner's `lock` (0% CPU) until the active runner releases it.
                fd = os.open(str(lock_path), lflags, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

                # 2) If the exiting runner dropped `lock` but is still tearing down in `ps`,
                #    wait cleanly until it exits (or re-acquires `lock` -> back to blocking flock).
                while _find_active_runner_pid(st_dir) is not None:
                    if not _has_pending_answer_for_open_question(st_dir):
                        break
                    if _is_run_lock_file_busy(st_dir):
                        break
                    time.sleep(0.05)

                if not _has_pending_answer_for_open_question(st_dir):
                    with _HANDOFF_WATCHERS_LOCK:
                        if _HANDOFF_WATCHERS.get(key, 0) > seen_gen:
                            continue
                        _HANDOFF_WATCHERS.pop(key, None)
                    return

                code, result = launch_detached_run(
                    runs_root,
                    run_key,
                    force_resume=True,
                    worker_argv=worker_argv,
                    challenge_argv=challenge_argv,
                    auth_dir=auth_dir,
                )
                # Only a runner race is transient. Restoring visibility must never restart an archived run.
                if code != 409 or result.get("error") != "already_running":
                    with _HANDOFF_WATCHERS_LOCK:
                        if _HANDOFF_WATCHERS.get(key, 0) > seen_gen:
                            continue
                        _HANDOFF_WATCHERS.pop(key, None)
                    return
                # Another runner or slow exit raced in between unlock and launch -> loop and wait cleanly.
                time.sleep(0.05)
        except Exception:
            with _HANDOFF_WATCHERS_LOCK:
                _HANDOFF_WATCHERS.pop(key, None)

    threading.Thread(target=_watch, daemon=True).start()
    return True


def _get_launch_mutex(state_dir: Path) -> threading.Lock:
    key = str(state_dir)
    with _LAUNCH_LOCKS_GUARD:
        lock = _LAUNCH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LAUNCH_LOCKS[key] = lock
        return lock


def _reap_detached_procs() -> None:
    alive: list[subprocess.Popen[Any]] = []
    for p in _DETACHED_PROCS:
        if p.poll() is None:
            alive.append(p)
    _DETACHED_PROCS[:] = alive


def _default_runs_root() -> Path:
    env_override = os.environ.get("NESTRA_RUNS_ROOT", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    return Path.home() / ".nestra" / "runs"


def _is_loopback_host(host: str) -> bool:
    return host.strip().lower() in LOOPBACK_HOSTS


def _reject_symlink_chain(path: Path, stop_at: Path | None = None, label: str = "path") -> None:
    """Reject symlinks on `path` and every ancestor up to `stop_at` (ignoring macOS /var,/tmp,/etc)."""
    cur = path.expanduser()
    if not cur.is_absolute():
        cur = Path.cwd() / cur
    stop_resolved = stop_at.expanduser().resolve() if stop_at is not None else None
    visited: set[Path] = set()
    while True:
        if cur not in _OS_ROOT_SYMLINKS and cur.is_symlink():
            raise ValueError(f"{label} must not traverse symlink: {cur}")
        if stop_resolved is not None:
            try:
                if cur.resolve() == stop_resolved:
                    break
            except OSError:
                pass
        parent = cur.parent
        if parent == cur or cur in visited:
            break
        visited.add(cur)
        cur = parent


def _validate_runs_root(runs_root: Path) -> Path:
    raw_root = runs_root.expanduser()
    _reject_symlink_chain(raw_root, stop_at=None, label="runs_root")
    return raw_root.resolve()


_WORKSPACES = ("Projects", "Developer", "Code", "src", "workspace")
_SKIP_DIRS = {"node_modules", "venv", ".venv", "target", "dist", "build", "vendor", "__pycache__"}
_PLAN_LIMIT = 2 * 1024 * 1024


def _browse_root() -> Path:
    root = Path(os.environ.get("NESTRA_BROWSE_ROOT") or Path.home()).expanduser()
    _reject_symlink_chain(root, label="browse_root")
    return root.resolve()


def _existing_roots(paths: Iterable[Path]) -> list[Path]:
    include_hidden = os.environ.get("NESTRA_INCLUDE_HIDDEN_ROOTS", "").strip() == "1"
    roots = []
    for path in paths:
        try:
            path = path.expanduser()
            _reject_symlink_chain(path, label="project_root")
            if path.is_dir():
                resolved = path.resolve(strict=True)
                if not include_hidden and ng.has_hidden_t3_ancestry(resolved):
                    continue
                roots.append(resolved)
        except (OSError, RuntimeError, ValueError):
            continue
    return list(dict.fromkeys(roots))


def _explicit_roots() -> list[Path]:
    return _existing_roots(Path(p) for p in os.environ.get("NESTRA_PROJECT_ROOTS", "").split(os.pathsep) if p)


def _default_workspaces(root: Path) -> list[Path]:
    return [p for p in (root / name for name in _WORKSPACES) if not p.is_symlink() and p.is_dir()]


def _project_search_roots() -> list[Path]:
    return list(dict.fromkeys(_explicit_roots() + _default_workspaces(_browse_root())))


@contextmanager
def _open_folder(path: Path, parent: int | None = None) -> Iterator[int]:
    """Pin each component, including .nestra, against concurrent symlink swaps."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parts = path.parts
    fd = os.open(parts[0], flags, dir_fd=parent)
    try:
        for part in parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _plan_summary(folder: int) -> tuple[str, int]:
    try:
        fd = os.open("plan.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > _PLAN_LIMIT:
                return "", 0
            raw = source.read(_PLAN_LIMIT + 1)
        if len(raw) <= _PLAN_LIMIT:
            plan = json.loads(raw.decode("utf-8"), parse_int=lambda _: None)
            if isinstance(plan, dict):
                goal, steps = plan.get("goal"), plan.get("milestones")
                preview = " ".join(goal[:160].split()) if isinstance(goal, str) else ""
                preview = re.split(r"(?<=[.!?])\s", preview, maxsplit=1)[0]
                preview.encode("utf-8")  # Reject unpaired surrogates before serializing the response.
                return preview, len(steps) if isinstance(steps, list) else 0
    except (OSError, ValueError, RecursionError):
        pass
    return "", 0


def _folder_info(fd: int, *, discover: bool = False) -> dict[str, Any]:
    try:
        git = os.stat(".git", dir_fd=fd, follow_symlinks=False)
        is_git = not stat.S_ISLNK(git.st_mode)
    except OSError:
        is_git = False
    if discover and not is_git:
        return {}
    try:
        with _open_folder(Path(".nestra"), fd) as meta:
            plan = os.stat("plan.json", dir_fd=meta, follow_symlinks=False)
            has_plan = stat.S_ISREG(plan.st_mode)
            if discover and has_plan:
                goal, count = _plan_summary(meta) if plan.st_size <= _PLAN_LIMIT else ("", 0)
                return {"goal": goal, "milestones_count": count}
    except OSError:
        has_plan = False
    return {} if discover else {"has_plan": has_plan, "is_git": is_git}


def _discover_plans() -> list[dict[str, Any]]:
    deadline = time.monotonic() + 0.040
    roots = _project_search_roots()
    projects = []
    visited = 0

    def exhausted() -> bool:
        return visited >= 500 or len(projects) >= 25 or time.monotonic() >= deadline

    def scan(path: Path, depth: int, parent: int | None = None) -> None:
        nonlocal visited
        visited += 1
        try:
            with _open_folder(path if parent is None else Path(path.name), parent) as fd:
                summary = _folder_info(fd, discover=True)
                if summary:
                    projects.append({"name": path.name, "path": str(path), **summary})
                if depth == 3 or exhausted():
                    return
                with os.scandir(fd) as entries:
                    for entry in entries:
                        if exhausted():
                            break
                        if entry.name.startswith(".") or entry.name in _SKIP_DIRS:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            child = path / entry.name
                            if child not in roots:
                                scan(child, depth + 1, fd)
        except OSError:
            pass  # An unreadable or disappearing folder should not hide its siblings.

    for root in roots:
        if exhausted():
            break
        scan(root, 0)
    return sorted(projects, key=lambda project: project["name"].lower())


def _browse(path: str) -> dict[str, Any]:
    home = _browse_root()
    root = home
    if path:
        current = Path(path)
        if not current.is_absolute() or ".." in current.parts:
            raise ValueError("path_outside_home")
        # macOS returns /var/... for temp folders, while configured roots resolve to /private/var/...
        if sys.platform == "darwin" and len(current.parts) > 1:
            prefix = Path("/", current.parts[1])
            if prefix in _OS_ROOT_SYMLINKS:
                current = prefix.resolve().joinpath(*current.parts[2:])

        def visible_under(base: Path) -> bool:
            if not current.is_relative_to(base):
                return False
            if os.environ.get("NESTRA_INCLUDE_HIDDEN_ROOTS", "").strip() != "1" and ng.has_hidden_t3_ancestry(current):
                return False
            return not any(part.startswith(".") for part in current.relative_to(base).parts)

        if not visible_under(home):
            root = next((p for p in _explicit_roots() if visible_under(p)), None)
            if root is None:
                raise ValueError("path_outside_home")
    else:
        defaults = _default_workspaces(home)
        current = defaults[0] if defaults else home

    def children(fd: int) -> Iterator[dict[str, Any]]:
        with os.scandir(fd) as entries:
            for entry in entries:
                if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                    continue
                try:
                    with _open_folder(Path(entry.name), fd) as child:
                        flags = _folder_info(child)
                except OSError:
                    continue
                yield {"name": entry.name, "path": str(current / entry.name), **flags}

    try:
        _reject_symlink_chain(current)
        with _open_folder(current) as fd:
            entries = heapq.nsmallest(200, children(fd), key=lambda e: (
                not e["has_plan"], not e["is_git"], e["name"].lower()
            ))
            return {"path": str(current), "parent": str(current.parent) if current != root else None,
                    "root": str(root), **_folder_info(fd), "entries": entries}
    except OSError as exc:
        raise ValueError("folder_unavailable") from exc


# Anchor the executable so a worker mentioning a command in its arguments
# cannot be mistaken for the process to signal.
_RUNNER_COMMAND = re.compile(
    r"^(?:(?:\S*/)?(?i:python)[\d.]*(?:\s+-[BEIous]+)*\s+)?"
    rf"(?:(?:{re.escape(str(SCRIPT_DIR))}|\S*)/)?nestra_(?:run|ui|pipeline)\.py\s+(?:run|resume)\s+"
)


def _cmdline_matches_runner(cmd: str, state_dir: str) -> bool:
    """Match nestra_run.py or the nestra_ui.py run/resume forwarder in ps output."""
    text = cmd.strip()
    runner = _RUNNER_COMMAND.match(text)
    if not runner or not state_dir:
        return False
    args = text[runner.end():]
    directory = Path(state_dir)
    for target in {str(directory), str(directory.resolve())}:
        # ps drops argv quoting. A following option or end of line delimits a
        # directory containing spaces, and a trailing slash is immaterial.
        pattern = r"(?:^|\s)--state-dir(?:\s+|=)" + re.escape(target) + r"/*(?=\s+--|$)"
        if re.search(pattern, args):
            return True
    return False


def _find_active_runner_pid(state_dir: Path) -> int | None:
    """Strictly read-only active-runner check WITHOUT acquiring any `flock` (zero lock contention!)."""
    ev_dir = state_dir / "evidence"
    if not ev_dir.is_symlink() and ev_dir.is_dir():
        pid_file = ev_dir / "runner_pid.json"
        if not pid_file.is_symlink() and pid_file.is_file():
            try:
                info = json.loads(pid_file.read_text(encoding="utf-8"))
                pid = info.get("pid")
                if isinstance(pid, int) and pid > 1 and pid != os.getpid():
                    os.kill(pid, 0)
                    ps_proc = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, check=False)
                    if _cmdline_matches_runner(ps_proc.stdout, str(state_dir)):
                        return pid
            except Exception:
                pass
    ps_all = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=False)
    if ps_all.returncode == 0:
        for line in ps_all.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2:
                continue
            try:
                pid = int(parts[0])
            except ValueError:
                continue
            if pid > 1 and pid != os.getpid() and _cmdline_matches_runner(parts[1], str(state_dir)):
                return pid
    return None


def _is_run_lock_held(state_dir: Path) -> bool:
    """Strictly read-only active-run probe (zero flock calls -> never blocks runner startup!)."""
    return _find_active_runner_pid(state_dir) is not None


def _run_key_for(runs_root: Path, state_dir: Path) -> str:
    """Bijective URL-safe base64 encoding of relative path (handles `__` and nested layouts unambiguously)."""
    rel = state_dir.resolve().relative_to(runs_root.resolve()).as_posix()
    return base64.urlsafe_b64encode(rel.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_run_key(run_key: str) -> list[str]:
    if not _KEY_RE.match(run_key):
        raise ValueError(f"invalid run_key: {run_key}")
    pad = "=" * ((4 - (len(run_key) % 4)) % 4)
    try:
        rel = base64.urlsafe_b64decode((run_key + pad).encode("ascii")).decode("utf-8")
    except Exception as exc:
        raise ValueError(f"invalid run_key encoding: {exc}") from exc
    # Enforce strict canonical base64 so no two keys ever alias the same run
    canonical = base64.urlsafe_b64encode(rel.encode("utf-8")).decode("ascii").rstrip("=")
    if canonical != run_key:
        raise ValueError(f"noncanonical run_key: {run_key}")
    if not rel or rel.startswith("/") or "\\" in rel:
        raise ValueError(f"invalid run_key path: {run_key}")
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"invalid run_key segments: {run_key}")
    return parts


_REVIEWER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")


def _extract_seam_comparison(
    folder: int | None,
    open_question: dict[str, Any] | None,
    available_images: set[str],
) -> dict[str, Any] | None:
    """Read authentic multi-model comparison options from `evidence/seam_comparisons.json`.

    Never fabricates a dual-model split: requires an active `open_question`,
    matching `question_id`, at least 2 valid options from >= 2 distinct reviewers,
    and verifies any `evidence_ref` exists as a regular PNG in `available_images`.
    """
    if folder is None or not isinstance(open_question, dict):
        return None
    qid = str(open_question.get("question_id") or "").strip()
    if not qid:
        return None
    raw = _evidence_object(folder, "seam_comparisons.json")
    if not isinstance(raw, dict):
        return None
    candidates: list[dict[str, Any]] = []
    if isinstance(raw.get("comparisons"), list):
        candidates = [c for c in raw["comparisons"] if isinstance(c, dict)]
    elif "question_id" in raw:
        candidates = [raw]
    raw_qseq = open_question.get("seq")
    if isinstance(raw_qseq, bool) or not isinstance(raw_qseq, int) or raw_qseq <= 0:
        return None
    qseq = raw_qseq

    def _matches_question(entry: dict[str, Any]) -> bool:
        if str(entry.get("question_id") or "").strip() != qid:
            return False
        eseq = entry.get("question_seq") if "question_seq" in entry else entry.get("seq")
        if isinstance(eseq, bool) or not isinstance(eseq, int):
            return False
        return eseq == qseq

    match = next((c for c in candidates if _matches_question(c)), None)
    if not isinstance(match, dict):
        return None
    raw_opts = match.get("options")
    if not isinstance(raw_opts, list) or len(raw_opts) < 2:
        return None
    allowed_options = [
        str(opt).strip() for opt in (open_question.get("options") or [])
        if isinstance(opt, str) and opt.strip()
    ]
    allowed_set = set(allowed_options) if allowed_options else None

    clean_opts: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    reviewers: set[str] = set()
    for item in raw_opts:
        if not isinstance(item, dict):
            continue
        opt_text = str(item.get("option") or "").strip()
        reviewer = str(item.get("reviewer") or "").strip().lower()
        summary = str(item.get("summary") or "").strip()[:160]
        consequence = str(item.get("consequence") or "").strip()[:280]
        if not opt_text or not summary or not consequence or not _REVIEWER_RE.fullmatch(reviewer):
            continue
        if allowed_set is not None and opt_text not in allowed_set:
            continue
        pair = (reviewer, opt_text)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        reviewers.add(reviewer)
        entry: dict[str, Any] = {
            "option": opt_text,
            "reviewer": reviewer,
            "summary": summary,
            "consequence": consequence,
        }
        verdict = str(item.get("verdict") or "").strip().upper()
        if verdict:
            entry["verdict"] = verdict[:32]
        ev_ref = str(item.get("evidence_ref") or "").strip()
        if ev_ref and _SAFE_FILENAME_RE.fullmatch(ev_ref) and ev_ref in available_images:
            entry["evidence_ref"] = ev_ref
        clean_opts.append(entry)

    has_divergent_pair = any(
        a["reviewer"] != b["reviewer"] and a["option"] != b["option"]
        for i, a in enumerate(clean_opts)
        for b in clean_opts[i + 1 :]
    )
    if not has_divergent_pair:
        return None
    return {
        "question_id": qid,
        "question_seq": qseq,
        "consensus_status": "divergent",
        "options": clean_opts,
    }


def _derive_consensus_status(
    status: str,
    entries: list[dict[str, Any]],
    digest: dict[str, Any] | None,
    seam_comparison: dict[str, Any] | None,
) -> str:
    """Compute honest consensus state strictly from persisted run evidence.

    NEVER claims `verified_dual` on blocked/failed/ready runs, or when work
    advanced to a newer milestone/attempt after an earlier `CHALLENGE_PASS`.
    """
    if seam_comparison is not None:
        return "divergent"

    status_up = str(status or "").strip().upper()
    if status_up in (
        "BLOCKED",
        "STALLED",
        "ERROR",
        "FAILED",
        "CORRUPT",
        "BUDGET_EXHAUSTED",
        "BUDGET_EXCEEDED",
        "READY",
        "STOPPED",
    ):
        return "unverified"

    # Track challenge verification scoped to the latest milestone & attempt.
    verified_ms: str | None = None
    verified_attempt: int | None = None
    verified_for_latest = False
    saw_challenge_event = False
    has_work = False

    for ev in entries:
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get("event") or "").strip().upper()
        ms = str(ev.get("milestone") or "").strip() or None
        raw_att = ev.get("attempt")
        att = raw_att if (isinstance(raw_att, int) and not isinstance(raw_att, bool)) else None

        if kind in ("START", "VERIFY_PASS"):
            has_work = True
            verified_for_latest = False
            verified_ms = None
            verified_attempt = None
        elif kind in ("DONE", "RECONCILED_DONE"):
            has_work = True
            # Keep verified_for_latest ONLY if CHALLENGE_PASS already approved this exact milestone & attempt.
            same_ms = ms is not None and ms == verified_ms
            same_att = (att is None or verified_attempt is None or att == verified_attempt)
            if not (verified_for_latest and same_ms and same_att):
                verified_for_latest = False
                verified_ms = None
                verified_attempt = None
        elif kind in (
            "CHALLENGE_FAIL",
            "CHALLENGE_FIX_REQUIRED",
            "VERIFY_FAIL",
            "WORKER_FAIL",
            "TIMEOUT",
            "BLOCKED",
            "QUESTION_OPENED",
            "REPLAN",
        ):
            saw_challenge_event = saw_challenge_event or kind in ("CHALLENGE_FAIL", "CHALLENGE_FIX_REQUIRED")
            verified_for_latest = False
            verified_ms = None
            verified_attempt = None
        elif kind in ("CHALLENGE_PASS", "CHALLENGE_APPROVE"):
            saw_challenge_event = True
            verified_for_latest = True
            verified_ms = ms
            verified_attempt = att
        elif kind == "CHALLENGE":
            v = str(ev.get("verdict") or "").strip().upper()
            if v == "APPROVE":
                saw_challenge_event = True
                verified_for_latest = True
                verified_ms = ms
                verified_attempt = att
            elif v in ("FIX_REQUIRED", "UNVERIFIED"):
                saw_challenge_event = True
                verified_for_latest = False
                verified_ms = None
                verified_attempt = None

    if not saw_challenge_event and not has_work and isinstance(digest, dict) and status_up == "COMPLETED":
        ch_list = digest.get("challenge")
        if isinstance(ch_list, list) and ch_list:
            verdicts = [
                str(c.get("verdict") or "").strip().upper()
                for c in ch_list
                if isinstance(c, dict) and str(c.get("verdict") or "").strip()
            ]
            if verdicts and verdicts[-1] == "APPROVE":
                verified_for_latest = True

    if verified_for_latest and status_up in ("COMPLETED", "IN_PROGRESS", "RUNNING", "PAUSED", "INTERRUPTED"):
        return "verified_dual"
    if has_work and status_up in ("COMPLETED", "RUNNING", "IN_PROGRESS", "WAITING_FOR_OWNER", "PAUSED", "INTERRUPTED"):
        return "single_model"
    return "unverified"


def _scan_run_evidence_summary(
    st_dir: Path,
    status: str,
    open_question: dict[str, Any] | None,
) -> tuple[str | None, str, dict[str, Any] | None]:
    """Read primary image, authentic consensus_status, and seam_comparison without locks."""
    images: list[str] = []
    image_times: dict[str, int] = {}
    digest: dict[str, Any] | None = None
    seam_comparison: dict[str, Any] | None = None
    try:
        with _open_folder(st_dir / "evidence") as folder:
            for name in sorted(os.listdir(folder)):
                if not _SAFE_FILENAME_RE.fullmatch(name):
                    continue
                try:
                    info = os.stat(name, dir_fd=folder, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                if name.lower().endswith(".png"):
                    image_times[name] = info.st_mtime_ns
                    images.append(name)
                elif name == "digest.json":
                    digest = _evidence_object(folder, name)
            seam_comparison = _extract_seam_comparison(folder, open_question, set(images))
    except OSError:
        pass
    images.sort(key=lambda name: (not name.lower().startswith("living_eyes_"), -image_times[name]))
    try:
        entries, _ = nr._read_journal(st_dir / "journal.jsonl")
    except Exception:
        entries = []
    consensus = _derive_consensus_status(status, entries, digest, seam_comparison)
    return (images[0] if images else None), consensus, seam_comparison


def _managed_status(state, status):
    if (state / "pipeline.json").exists():
        view = pipeline.snapshot(state)
        status["status"] = {"ready":"READY", "running":"IN_PROGRESS", "waiting":"WAITING",
                            "interrupted":"INTERRUPTED", "expired":"BUDGET_EXHAUSTED",
                            "blocked":"BLOCKED", "completed":"COMPLETED"}[view["status"]]
        if view["status"] == "waiting" and (status.get("open_question") or view["next_action"] == "answer_question"):
            status["status"] = "WAITING_FOR_OWNER"
        status.update(reason=view["next_action"], wall_limit_s=view["wall_s"], wall_used_s=view["elapsed_s"])
    return status


def discover_runs(runs_root: Path, *, include_archived: bool = False) -> list[dict[str, Any]]:
    """Read approved runs without taking runner locks. Invalid markers never hide a run."""
    resolved_root = _validate_runs_root(runs_root)
    if not resolved_root.is_dir():
        return []
    candidates: list[Path] = []

    def _scan(directory: Path, depth: int) -> None:
        if depth > 2:
            return
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for entry in entries:
            if entry.is_symlink() or not entry.is_dir():
                continue
            app = entry / "approval.json"
            if (app.is_file() and not app.is_symlink()) or pipeline.is_mirror(entry):
                candidates.append(entry)
            elif depth < 2 and entry.name not in ("worktree", "evidence", ".git"):
                _scan(entry, depth + 1)

    _scan(resolved_root, 0)

    runs: list[dict[str, Any]] = []
    host_name = socket.gethostname().split(".")[0]
    for st_dir in candidates:
        archived = False
        if os.path.lexists(st_dir / "archived.json"):
            try:
                with _open_folder(st_dir) as folder:
                    archived = _has_archive_marker(folder)
            except (OSError, ValueError):
                pass
        if archived and not include_archived:
            continue
        key = _run_key_for(resolved_root, st_dir)
        is_running = _is_run_lock_held(st_dir)
        try:
            if pipeline.is_mirror(st_dir):
                row = pipeline.mirror_detail(st_dir, key, host_name)
                row["archived"] = archived
                runs.append(row)
                continue
            st = _managed_status(st_dir, nr.get_status(st_dir))
            app_raw = json.loads((st_dir / "approval.json").read_text(encoding="utf-8"))
            goal = str((app_raw.get("plan_snapshot") or {}).get("goal") or "")
            approved_at = str(app_raw.get("approved_at") or "")
            live_status = "RUNNING" if is_running else st["status"]
            primary_image, consensus_status, seam_comparison = _scan_run_evidence_summary(
                st_dir, live_status, st.get("open_question")
            )
            runs.append(
                {
                    "run_key": key,
                    "host_name": host_name,
                    "run_id": st["run_id"],
                    "archived": archived,
                    "state_dir": str(st_dir),
                    "status": live_status,
                    "persisted_status": st["status"],
                    "is_running": is_running,
                    "reason": st["reason"],
                    "goal": goal,
                    "branch": st["branch"],
                    "current_branch": st["current_branch"],
                    "milestones_done": st["milestones_done"],
                    "milestones_total": st["milestones_total"],
                    "sessions_used": st["sessions_used"],
                    "sessions_limit": st["sessions_limit"],
                    "wall_used_s": st["wall_used_s"],
                    "wall_limit_s": st["wall_limit_s"],
                    "replan_added": st["replan_added"],
                    "worktree_dirty": st["worktree_dirty"],
                    "worktree_head": st["worktree_head"],
                    "approved_at": approved_at,
                    "journal_entries": st["journal_entries"],
                    "has_open_question": bool(st.get("open_question")),
                    "open_question": st.get("open_question"),
                    "primary_image": primary_image,
                    "consensus_status": consensus_status,
                    "seam_comparison": seam_comparison,
                }
            )
        except Exception as exc:
            runs.append(
                {
                    "run_key": key,
                    "host_name": host_name,
                    "run_id": st_dir.name,
                    "archived": archived,
                    "state_dir": str(st_dir),
                    "status": "CORRUPT",
                    "persisted_status": "CORRUPT",
                    "is_running": is_running,
                    "reason": str(exc),
                    "goal": "",
                    "branch": "",
                    "milestones_done": 0,
                    "milestones_total": 0,
                    "sessions_used": 0,
                    "sessions_limit": 0,
                    "wall_used_s": 0.0,
                    "wall_limit_s": 0.0,
                    "approved_at": "",
                    "journal_entries": 0,
                }
            )

    # Stable sorts keep newest approvals first within each group. Anything
    # inactive and unfinished (including unreadable runs) needs attention.
    priority = {"RUNNING": 1, "COMPLETED": 2}
    runs.sort(key=lambda r: r["approved_at"], reverse=True)
    runs.sort(key=lambda r: priority.get(r["status"], 0))
    return runs


def resolve_run_dir(runs_root: Path, run_key: str) -> Path:
    """Resolve a run_key strictly inside `runs_root` without symlinks or traversal."""
    parts = _decode_run_key(run_key)
    resolved_root = _validate_runs_root(runs_root)
    candidate = resolved_root.joinpath(*parts)
    _reject_symlink_chain(candidate, stop_at=resolved_root, label="state_dir")
    resolved = candidate.resolve()
    if not nr._is_relative_to(resolved, resolved_root) or resolved == resolved_root:
        raise ValueError("run_key escapes runs_root")
    if any((parent / "pipeline.json").is_file() for parent in resolved.parents
           if parent != resolved_root and nr._is_relative_to(parent, resolved_root)):
        raise FileNotFoundError("nested stage belongs to a pipeline")
    if pipeline.is_mirror(resolved):
        return resolved
    if not (resolved / "approval.json").is_file() or (resolved / "approval.json").is_symlink():
        raise FileNotFoundError(f"run not found: {run_key}")
    return resolved


def _has_archive_marker(folder: int) -> bool:
    try:
        info = os.stat("archived.json", dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
        raise ValueError("archived.json must be a regular archive marker, not a symlink")
    marker = _evidence_object(folder, "archived.json")
    if not marker or not all(isinstance(marker.get(k), str) for k in ("archived_at", "archived_by")):
        raise ValueError("invalid archived.json")
    return True


@contextmanager
def _archive_lock(folder: int, name: str) -> Iterator[None]:
    try:
        fd = os.open(name, os.O_CREAT | os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"{name} must not be a symlink") from exc
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{name} must be a regular file")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def archive_run(
    runs_root: Path, run_key: str, *, archived_by: str = "cli", undo: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Change only the visibility marker, serialized with detached launches and CLI runners."""
    state = resolve_run_dir(runs_root, run_key)
    busy = 409, {"ok": False, "error": "run_is_running", "run_key": run_key}
    with _get_launch_mutex(state), _open_folder(state) as folder:
        marker = "mirror.json" if pipeline.is_mirror(state) else "approval.json"
        if not stat.S_ISREG(os.stat(marker, dir_fd=folder, follow_symlinks=False).st_mode):
            raise ValueError("invalid " + marker)
        try:
            with _archive_lock(folder, "launch.lock"):
                # Check for a just-spawned runner before trying to take its state lock.
                if _is_run_lock_held(state):
                    return busy
                with _archive_lock(folder, nr.STATE_LOCK_FILENAME):
                    archived = _has_archive_marker(folder)
                    if undo and archived:
                        os.unlink("archived.json", dir_fd=folder)
                    elif not undo and not archived:
                        _publish_archive_marker(folder, archived_by)
                    os.fsync(folder)
        except BlockingIOError:
            return busy
    return 200, {"ok": True, "run_key": run_key, "archived": not undo, "noop": archived == (not undo)}


def _publish_archive_marker(folder: int, archived_by: str) -> None:
    temp = f".archive-{secrets.token_hex(16)}.tmp"
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump({"archived_at": nr._utc_now(), "archived_by": archived_by}, out)
            out.flush()
            os.fsync(out.fileno())
        # Atomic create without replacing even a dangling symlink or another writer's marker.
        os.link(temp, "archived.json", src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
    finally:
        os.unlink(temp, dir_fd=folder)


def _read_evidence_bytes(folder: int, filename: str) -> bytes:
    """Open only a regular, bounded file in the pinned evidence directory."""
    if not _SAFE_FILENAME_RE.fullmatch(filename):
        raise ValueError(f"invalid evidence filename: {filename}")
    limit = 15 * 1024 * 1024
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise FileNotFoundError(f"evidence file not found: {filename}")
        if info.st_size > limit:
            raise ValueError("evidence file exceeds 15MB view limit")
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("evidence file exceeds 15MB view limit")
    return data


def _evidence_object(folder: int, filename: str) -> dict[str, Any] | None:
    """Optional reports must never break polling of the rest of the run."""
    try:
        data = json.loads(_read_evidence_bytes(folder, filename).decode("utf-8"))
        if isinstance(data, dict):
            # Reject non-finite numbers and lone surrogates before embedding in the API response.
            json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
            return data
    except (OSError, ValueError, RecursionError):
        pass
    return None


_LIVE_TAIL_BYTES = 128 * 1024
_LIVE_LINE_BYTES = 16 * 1024


def _worker_step(raw: bytes) -> tuple[str, str, str, str] | None:
    """Only fixed vocabulary leaves this boundary. Never relay even a 'scrubbed' command."""
    try:
        line = raw.decode("utf-8").strip()
        row = json.loads(line)
        if not isinstance(row, dict):
            return None
        if "kind" in row:  # RuntimeEvents._write
            kind, runtime = row["kind"], row.get("runtime", "")
            stage, hint = row.get("phase", ""), row.get("summary", "")
        else:  # Native Codex / agy
            event, _ = classify_runtime_line(line)
            kind, runtime, stage, hint = event.kind, event.runtime, event.phase, event.summary
    except (ValueError, RecursionError):
        return None
    if not all(isinstance(s, str) for s in (kind, runtime, stage, hint)):
        return None
    if kind in ("log", "user_input", "warning", "") or row.get("credit_reason", "accepted") != "accepted":
        return None
    if not runtime and kind not in ("nestra_progress", "progress"):
        runtime = "agy" if kind in ("init", "tool", "agent_response", "result") else "codex"
    actor = {"codex": "Astra", "astra": "Astra", "agy": "Neon", "neon": "Neon",
             "gemini": "Neon"}.get(runtime.lower(), "Nestra")
    if kind == "climb_activity":
        action = {"propose": "Proposal", "review": "Trial review", "final": "Final review"}.get(
            str(row.get("stage")))
        activity = {"starting": "Waiting for model", "connected": "Connected", "planning": "Planning",
                    "tool": "Tool activity", "working": "Working", "responding": "Receiving response",
                    "result": "Received result", "returned": "Call finished", "stopped": "Call stopped"}.get(stage)
        counts = [row.get("updates"), row.get("tools")]
        if row.get("tokens") is not None:
            counts.append(row["tokens"])
        if not action or not activity or any(type(n) is not int or not 0 <= n < 10**13 for n in counts):
            return None
        summary = f"{action} · {activity} · {counts[0]} updates · {counts[1]} tool events"
        if row.get("tokens") is not None:
            summary += f" · {counts[2]} tokens"
        return ng.event_timestamp(row), actor, "running" if action == "Proposal" else "reviewing", summary
    done = stage.lower() in ("completed", "done", "success")
    # Ignore tool output when identifying the action. It can describe unrelated commands.
    hint = re.split(r" (?:output|result|error|tool_output|tool_result)=", hint[:512], maxsplit=1)[0].lower()
    if kind in ("thread.started", "turn.started", "init"):
        phase, summary = "thinking", "Planning the next steps"
    elif kind in ("turn.completed", "result"):
        phase, summary = "reviewing", "Finished the worker session"
    elif kind in ("error", "turn.failed"):
        phase, summary = "running", "A worker step failed"
    elif kind in ("agent_message", "agent_response"):
        phase, summary = "thinking", "Preparing a progress update"
    elif kind in ("reasoning", "planning", "thinking"):
        phase, summary = "thinking", "Considering the next change"
    elif kind == "web_search":
        phase, summary = "reviewing", "Checked references" if done else "Checking references"
    elif kind == "file_change" or re.search(
        r"\b(apply_patch|write_to_file|write_file|edit_file|(?:multi_)?replace_file_content)\b", hint
    ):
        phase, summary = "editing", "Updated project files" if done else "Editing project files"
    elif re.search(r"\b(pytest|unittest|swift test|cargo test|go test|npm test|vitest|jest|xcodebuild\b.*\btest)\b", hint):
        phase, summary = "testing", "Finished running tests" if done else "Running tests"
    elif re.search(r"\b(xcodebuild|swift build|cargo build|npm run build|make)\b", hint):
        phase, summary = "running", "Finished the build step" if done else "Building the project"
    elif re.search(r"\bgit (diff|status|show|log)\b", hint):
        phase, summary = "reviewing", "Reviewed changes" if done else "Reviewing changes"
    elif re.search(r"\b(cat|rg|sed|grep|ls|find|head|tail|view_file|read_file|grep_search|list_dir|find_by_name)\b", hint):
        phase, summary = "reviewing", "Inspected project files" if done else "Inspecting project files"
    elif kind in ("command_execution", "tool", "mcp_tool_call", "progress", "nestra_progress"):
        phase, summary = "running", "Finished a project task" if done else "Running a project task"
    else:
        return None
    return ng.event_timestamp(row), actor, phase, summary


def read_live_worker_activity(state_dir: Path, max_items: int = 12) -> list[dict[str, Any]]:
    """Read a bounded tail of the newest worker log, in chronological order."""
    if max_items <= 0:
        return []
    latest = None
    try:
        # macOS returns /var/folders/... for temporary runs. Resolve only the
        # system alias, leaving every user-controlled component to _open_folder.
        if sys.platform == "darwin" and state_dir.is_absolute() and len(state_dir.parts) > 1:
            prefix = Path("/", state_dir.parts[1])
            if prefix in _OS_ROOT_SYMLINKS:
                state_dir = prefix.resolve().joinpath(*state_dir.parts[2:])
        with _open_folder(state_dir / "evidence") as folder:
            with os.scandir(folder) as entries:
                for index, entry in enumerate(entries):
                    if index >= 4096:
                        return []  # Don't guess which file is current on an incomplete scan.
                    name = entry.name
                    if not (name.startswith("events_") and name.endswith(".jsonl") and _SAFE_FILENAME_RE.fullmatch(name)):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISREG(info.st_mode):
                        candidate = (info.st_mtime_ns, name, info.st_ino)
                        if latest is None or candidate > latest:
                            latest = candidate
            if latest is None:
                return []
            _, name, inode = latest
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_ino != inode:
                    return []
                start = max(0, info.st_size - _LIVE_TAIL_BYTES)
                data = os.pread(fd, info.st_size - start, start)
            finally:
                os.close(fd)
    except OSError:
        return []

    steps = []
    end = len(data)
    for _ in range(512):
        if not end:
            break
        pos = data.rfind(b"\n", 0, end - 1) + 1
        raw, end = data[pos:end], pos
        if (start and not pos) or len(raw) > _LIVE_LINE_BYTES:
            continue
        step = _worker_step(raw)
        if not step:
            continue
        ts, actor, phase, summary = step
        # An agent response can arrive as hundreds of text deltas.
        if steps and steps[-1]["actor"] == actor and steps[-1]["summary"] == summary:
            continue
        step_id = hashlib.sha256(f"{inode}:{start + pos}".encode()).hexdigest()[:16]
        steps.append(dict(id=step_id, ts=ts, actor=actor, phase=phase, summary=summary))
        if len(steps) >= min(12, max_items):
            break
    return steps[::-1]


def get_run_detail(runs_root: Path, run_key: str) -> dict[str, Any]:
    """Strictly read-only detailed snapshot of a single Autopilot run."""
    st_dir = resolve_run_dir(runs_root, run_key)
    if pipeline.is_mirror(st_dir):
        detail = pipeline.mirror_detail(st_dir, run_key, socket.gethostname().split(".")[0])
        with _open_folder(st_dir) as folder:
            detail["archived"] = _has_archive_marker(folder)
        return detail
    st = _managed_status(st_dir, nr.get_status(st_dir))
    is_running = _is_run_lock_held(st_dir)
    _, approval = nr._load_and_verify_approval(st_dir)
    entries, truncated_tail = nr._read_journal(st_dir / "journal.jsonl")
    derived = nr._derive_state(approval, entries)
    plan = derived["plan"]

    ev_dir = st_dir / "evidence"
    images: list[str] = []
    image_times: dict[str, int] = {}
    challenges: list[str] = []
    worker_logs: list[str] = []
    other_files: list[str] = []
    final_report: dict[str, Any] | None = None
    digest: dict[str, Any] | None = None
    seam_comparison: dict[str, Any] | None = None
    try:
        with _open_folder(ev_dir) as folder:
            for name in sorted(os.listdir(folder)):
                if not _SAFE_FILENAME_RE.fullmatch(name):
                    continue
                try:
                    info = os.stat(name, dir_fd=folder, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                low = name.lower()
                if low.endswith(".png"):
                    image_times[name] = info.st_mtime_ns
                    images.append(name)
                elif low.startswith("challenge_"):
                    challenges.append(name)
                elif low.startswith("worker_") or low == "runner_stdio.log":
                    worker_logs.append(name)
                elif low == "final_report.json":
                    final_report = _evidence_object(folder, name)
                elif name == "digest.json":
                    digest = _evidence_object(folder, name)
                elif low not in ("runner_pid.json", "seam_comparisons.json"):
                    other_files.append(name)
            seam_comparison = _extract_seam_comparison(folder, st.get("open_question"), set(images))
    except OSError:
        pass  # An unavailable evidence directory must not hide the run.

    # Prefer the newest Living Eyes capture even if other PNGs sort later by name.
    images.sort(key=lambda name: (not name.lower().startswith("living_eyes_"), -image_times[name]))
    live_status = "RUNNING" if is_running else st["status"]
    consensus_status = _derive_consensus_status(live_status, entries, digest, seam_comparison)
    done_map = derived["done_milestones"]
    milestones_view = []
    for m in derived["milestones"]:
        mid = m["id"]
        done_info = done_map.get(mid)
        milestones_view.append(
            {
                "id": mid,
                "title": m.get("title", mid),
                "task": m.get("task", ""),
                "covers": m.get("covers", []),
                "risk": m.get("risk", []),
                "status": "DONE" if done_info else "PENDING",
                "commit_sha": (done_info or {}).get("commit_sha"),
                "attempt": derived["attempts_by_ms"].get(mid, 0),
                "last_error": derived["last_error_by_ms"].get(mid, ""),
            }
        )

    return {
        "run_key": run_key,
        "host_name": socket.gethostname().split(".")[0],
        "run_id": st["run_id"],
        "state_dir": str(st_dir),
        "status": "RUNNING" if is_running else st["status"],
        "persisted_status": st["status"],
        "is_running": is_running,
        "reason": st["reason"],
        "goal": plan["goal"],
        "branch": approval["branch"],
        "current_branch": st["current_branch"],
        "worktree_path": st["worktree_path"],
        "worktree_head": st["worktree_head"],
        "worktree_dirty": st["worktree_dirty"],
        "approved_at": approval.get("approved_at", ""),
        "plan_sha256": approval["plan_sha256"],
        "limits": plan["limits"],
        "permissions": plan["permissions"],
        "criteria": [{"id": c["id"], "text": c["text"]} for c in plan["criteria"]],
        "milestones": milestones_view,
        "milestones_done": st["milestones_done"],
        "milestones_total": st["milestones_total"],
        "sessions_used": st["sessions_used"],
        "sessions_limit": st["sessions_limit"],
        "wall_used_s": st["wall_used_s"],
        "wall_limit_s": st["wall_limit_s"],
        "replan_added": st["replan_added"],
        "pipeline": pipeline.snapshot(st_dir),
        "journal_truncated_tail": truncated_tail,
        "live_activity": read_live_worker_activity(st_dir) if is_running else [],
        "journal": [{k: v for k, v in entry.items() if k not in ("ideas", "choice")}
                    if entry.get("stage") == "study" or entry.get("choice") else entry
                    for entry in entries[-120:]],
        "journal_entries": len(entries),
        "evidence": {
            "images": images,
            "image_times": image_times,
            "challenges": challenges,
            "worker_logs": worker_logs,
            "other": other_files,
            "has_final_report": final_report is not None,
            "has_digest": digest is not None,
        },
        "final_report": final_report,
        "digest": digest,
        "open_question": st.get("open_question"),
        "answered_questions": st.get("answered_questions", {}),
        "committed_answers_by_idem": st.get("committed_answers_by_idem", {}),
        "pending_answers": _pending_inbox_summary(st_dir, st.get("open_question")),
        "consensus_status": consensus_status,
        "primary_image": images[0] if images else None,
        "seam_comparison": seam_comparison,
        "secrets": list(plan.get("secrets") or []),
        **(
            {"climb": climb_snap}
            if (climb_snap := _get_climb_snapshot(st_dir)) is not None
            else {}
        ),
    }


def _pending_inbox_summary(state_dir: Path, open_question: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Strictly read-only summary of queued (uncommitted) inbox answers matching the open question."""
    if not isinstance(open_question, dict):
        return []
    qid = str(open_question.get("question_id") or "")
    try:
        qseq = int(open_question.get("seq") or 0)
    except (TypeError, ValueError):
        return []
    out: list[dict[str, Any]] = []
    for item in nr._read_inbox_queue(state_dir):
        if str(item.get("question_id") or "") == qid and int(item.get("expected_state_seq") or 0) == qseq:
            out.append(
                {
                    "question_id": qid,
                    "expected_state_seq": qseq,
                    "idempotency_key": str(item.get("idempotency_key") or ""),
                    "queued_at": str(item.get("queued_at") or ""),
                    "state": "queued",
                }
            )
    return out


def read_evidence_file(runs_root: Path, run_key: str, filename: str) -> tuple[bytes, str]:
    """Read an evidence artifact strictly inside `state_dir/evidence/` via single O_NOFOLLOW fd.

    Allowlists ONLY safe non-active MIME types (`image/png`, `application/json`, `text/plain`)
    so untrusted `.html`/`.svg`/`.js` evidence can never execute same-origin scripts.
    """
    state_dir = resolve_run_dir(runs_root, run_key)
    try:
        with _open_folder(state_dir / "evidence") as folder:
            data = _read_evidence_bytes(folder, filename)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOENT, errno.ENOTDIR, errno.EISDIR):
            raise FileNotFoundError(f"evidence file not found: {filename}") from exc
        raise
    low = filename.lower()
    if low.endswith(".png"):
        ctype = "image/png"
    elif low.endswith(".json"):
        ctype = "application/json; charset=utf-8"
    else:
        # Force text/plain for all other extensions (including .html, .svg, .js) to prevent same-origin XSS!
        ctype = "text/plain; charset=utf-8"
    return data, ctype


def _read_git(repo: Path, *args: str, limit: int | None = None) -> bytes:
    """Read Git output without refreshing the index or buffering an unbounded patch."""
    cmd = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args]
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    with subprocess.Popen(cmd, cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        assert proc.stdout is not None
        data = proc.stdout.read(-1 if limit is None else limit + 1)
        if limit is not None and len(data) > limit:
            proc.kill()
        elif proc.wait():
            raise ValueError(f"Git could not read {repo}")
        return data


def _plan_paths(repo_path: str, plan_path: str) -> tuple[Path, Path]:
    repo = Path(repo_path).expanduser()
    plan = Path(plan_path).expanduser() if plan_path else repo / ".nestra" / "plan.json"
    _reject_symlink_chain(repo, stop_at=None, label="repository")
    _reject_symlink_chain(plan, stop_at=None, label="plan")
    if not repo.is_dir():
        raise FileNotFoundError(f"Repository directory not found: {repo}")
    if not plan.is_file():
        if not plan_path:
            raise FileNotFoundError(
                f"No Nestra plan found in {repo} (.nestra/plan.json). "
                "Ask Nestra in chat to turn your vision into a plan first, or specify a custom plan file."
            )
        raise FileNotFoundError(f"Plan file not found: {plan}")
    return repo.resolve(), plan.resolve()


def inspect_plan(repo_path: str, plan_path: str = "") -> dict[str, Any]:
    repo, path = _plan_paths(repo_path, plan_path)
    top = _read_git(repo, "rev-parse", "--show-toplevel")
    if Path(os.fsdecode(top.rstrip(b"\n"))).resolve() != repo:
        raise ValueError("Choose the root directory of the Git repository.")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="utf-8") as source:
        st_info = os.fstat(source.fileno())
        if not stat.S_ISREG(st_info.st_mode):
            raise ValueError("Plan must be a regular file.")
        if st_info.st_size > _PLAN_LIMIT:
            raise ValueError("Plan file exceeds 2MB size limit.")
        plan = nr.normalize_and_validate_plan(json.load(source))
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", repo.name).strip("._-")[:64].rstrip(".")
    slug = re.sub(r"\.{2,}", ".", slug).removesuffix(".lock")
    return {
        "valid": True, "repo": str(repo), "plan_path": str(path),
        "plan_sha256": nr._canonical_hash(plan), "suggested_run_id": slug or "project",
        "goal": plan["goal"], "limits": plan["limits"], "permissions": plan["permissions"],
        "milestones": [{k: m[k] for k in ("id", "title", "task", "covers", "risk")} for m in plan["milestones"]],
        "criteria": [{"id": c["id"], "text": c["text"]} for c in plan["criteria"]],
    }


_DIFF_LIMIT = 65536


def get_run_changes(runs_root: Path, run_key: str) -> dict[str, Any]:
    """Read one committed range and list dirty paths separately, without taking a run lock."""
    st_dir = resolve_run_dir(runs_root, run_key)
    if pipeline.is_mirror(st_dir):
        return {"available": False, "reason": "read_only", "base_sha": "", "head_sha": "", "commits": [], "files": [],
                "total_insertions": 0, "total_deletions": 0, "dirty_files": [], "diff_preview": "", "diff_truncated": False}
    _, approval = nr._load_and_verify_approval(st_dir)
    base = approval["base_sha"]
    if approval.get("pipeline_sha256") and (st_dir/"optimization"/"approval.json").exists():
        _, approval = nr._load_and_verify_approval(st_dir/"optimization")
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", base):
        raise ValueError("Invalid approval base SHA.")
    unavailable = {
        "available": False, "reason": "worktree_unavailable", "base_sha": base, "head_sha": "",
        "commits": [], "files": [], "total_insertions": 0, "total_deletions": 0,
        "dirty_files": [], "diff_preview": "", "diff_truncated": False,
    }
    wt = Path(approval["worktree_path"])
    try:
        _reject_symlink_chain(wt, stop_at=None, label="worktree")
        if not wt.is_dir() or not (wt / ".git").exists() or (wt / ".git").is_symlink():
            return unavailable
        head = _read_git(wt, "rev-parse", "HEAD").decode("ascii").strip()
        # Pin HEAD once so an active runner cannot split the log and diff across commits.
        rev = f"{base}..{head}"
        log = _read_git(wt, "log", "--format=%H%x1f%s", "--max-count=30", rev, "--")
        diff = ("diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color")
        stats = _read_git(wt, *diff, "--numstat", "-z", rev, "--")
        status = _read_git(wt, "status", "--porcelain", "--untracked-files=normal", "-z")
        patch = _read_git(wt, *diff, "--unified=2", rev, "--", limit=_DIFF_LIMIT)
    except (OSError, ValueError):
        return unavailable

    commits = []
    for line in log.decode("utf-8", "replace").split("\n"):
        sha, sep, subject = line.partition("\x1f")
        if sep:
            commits.append({"sha": sha, "short_sha": sha[:7], "subject": subject})
    files = []
    for record in stats.decode("utf-8", "replace").split("\0"):
        if not record:
            continue
        added, removed, path = record.split("\t", 2)
        binary = added == "-"
        files.append({"path": path, "insertions": 0 if binary else int(added),
                      "deletions": 0 if binary else int(removed), "binary": binary})
    dirty = []
    records = iter(status.decode("utf-8", "replace").split("\0"))
    for record in records:
        if not record or len(dirty) == 50:
            break
        dirty.append(record[3:])
        if "R" in record[:2] or "C" in record[:2]:
            next(records, None)  # porcelain -z includes the original name after a rename/copy
    return {
        "available": True, "base_sha": base, "head_sha": head, "commits": commits, "files": files,
        "total_insertions": sum(f["insertions"] for f in files),
        "total_deletions": sum(f["deletions"] for f in files),
        "dirty_files": dirty, "diff_preview": patch[:_DIFF_LIMIT].decode("utf-8", "replace"),
        "diff_truncated": len(patch) > _DIFF_LIMIT,
    }


def approve_via_cockpit(
    *,
    runs_root: Path,
    repo_path: str,
    plan_path: str = "",
    run_id: str,
    expected_plan_sha256: str | None = None,
    expected_base_sha: str | None = None,
    reviewed_on_mac: bool = True,
    architect_consent: bool = False,
    worker_version: str | None = None,
    climb_owner: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Approve an existing `.nestra/plan.json` storing state cleanly inside `runs_root` (no symlink escapes)."""
    resolved_root = _validate_runs_root(runs_root)
    resolved_repo, resolved_plan = _plan_paths(repo_path, plan_path)
    repo_hash = hashlib.sha256(str(resolved_repo).encode("utf-8")).hexdigest()[:12]
    repo_hash_dir = resolved_root / repo_hash
    nr._reject_symlink(repo_hash_dir, "repo_hash dir")
    state_dir = repo_hash_dir / run_id
    nr._reject_symlink(state_dir, "state_dir")
    _reject_symlink_chain(state_dir, stop_at=resolved_root, label="state_dir")
    if not nr._is_relative_to(state_dir.resolve(), resolved_root):
        raise ValueError("state_dir escapes runs_root")

    generation = live.resolve(worker_version)
    approval = nr.approve_plan(
        worker_version=generation.version if generation else None,
        repo_path=resolved_repo,
        plan_path=resolved_plan,
        expected_plan_sha256=expected_plan_sha256,
        expected_base_sha=expected_base_sha,
        climb_owner=climb_owner,
        architect_consent=architect_consent,
        run_id=run_id,
        state_dir=state_dir,
    )
    if reviewed_on_mac:
        na._atomic_write_json_0600(
            state_dir / "mac_reviewed.json",
            {"reviewed_on_mac": True, "plan_sha256": approval["plan_sha256"], "ts": na.utc_now()},
        )
    key = _run_key_for(resolved_root, state_dir)
    return {"approved": True, "run_key": key, "run_id": approval["run_id"], "state_dir": str(state_dir), "branch": approval["branch"]}


def launch_detached_run(
    runs_root: Path,
    run_key: str,
    *,
    force_resume: bool = False,
    auth_dir: Path | None = None,
    worker_argv: list[str] | None = None,
    challenge_argv: list[str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Atomically spawn `nestra_run.py` in a detached OS session (serialized against parallel races)."""
    st_dir = resolve_run_dir(runs_root, run_key)
    if pipeline.is_mirror(st_dir):
        return 409, {"error": "read_only"}
    _reap_detached_procs()

    # Serialize concurrent start/resume calls in-process AND across processes via dedicated `launch.lock`.
    with _get_launch_mutex(st_dir):
        launch_lock_path = st_dir / "launch.lock"
        nr._reject_symlink(launch_lock_path, "launch.lock")
        lflags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            lflags |= os.O_NOFOLLOW
        lfd = os.open(str(launch_lock_path), lflags, 0o600)
        try:
            try:
                fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 409, {"ok": False, "error": "already_running", "run_key": run_key}

            if _is_run_lock_held(st_dir) or _is_run_lock_file_busy(st_dir):
                return 409, {"ok": False, "error": "already_running", "run_key": run_key}

            if os.path.lexists(st_dir / "archived.json"):
                return 409, {"ok": False, "error": "run_is_archived", "run_key": run_key}

            st = nr.get_status(st_dir)
            if st.get("climb") is not None:
                # Detached handoffs can outlive the request that authorized a resume.
                _, approval = nr._load_and_verify_approval(st_dir)
                try:
                    _check_climb_launch_owner(approval)
                except ClimbValidationError as exc:
                    return exc.status, {"ok": False, "error": exc.code}
            managed = (st_dir / "pipeline.json").exists()
            if managed:
                import nestra_delivery
                contract, _, events = nestra_delivery._load(st_dir)
                nestra_delivery._check_owner(contract)
                if events[-1]["status"] in ("expired", "blocked"):
                    return 409, {"error": "pipeline_closed"}
                st["status"] = events[-1]["status"].upper()
            if st["status"] == "COMPLETED":
                return 200, {
                    "ok": True,
                    "noop": True,
                    "status": "COMPLETED",
                    "run_key": run_key,
                    "message": "Run already COMPLETED (strict no-op; 0 new sessions).",
                }

            subcmd = "resume" if (force_resume or st["sessions_used"] > 0) else "run"
            _, approval = nr._load_and_verify_approval(st_dir)
            try:
                generation = live.resolve(approval.get("worker_version") or (
                    VERSION if live.version() else None))
            except updates.UpdateError:
                return 409, {"error": "worker_unavailable", "run_key": run_key}
            scripts = generation.scripts if generation else SCRIPT_DIR
            runner = scripts / "nestra_run.py" if generation else NESTRA_RUN_SCRIPT
            cmd = [sys.executable, str(runner), subcmd, "--state-dir", str(st_dir), "--json"]
            if worker_argv is not None:
                cmd.extend(["--worker-argv", json.dumps(worker_argv)])
            if challenge_argv is not None:
                cmd.extend(["--challenge-argv", json.dumps(challenge_argv)])

            if managed:
                cmd = [sys.executable, str(scripts / "nestra_pipeline.py"), "run",
                       "--state-dir", str(st_dir), "--follow"]

            # Validate ALL output paths BEFORE spawning so PID publication cannot fail after launch!
            ev_dir = st_dir / "evidence"
            nr._reject_symlink(ev_dir, "evidence dir")
            ev_dir.mkdir(parents=True, exist_ok=True)
            log_path = ev_dir / "runner_stdio.log"
            pid_path = ev_dir / "runner_pid.json"
            nr._reject_symlink(log_path, "runner_stdio.log")
            nr._reject_symlink(pid_path, "runner_pid.json")

            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            log_fd = os.open(str(log_path), flags, 0o600)
            proc: subprocess.Popen[Any] | None = None
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(st_dir),
                    env={**os.environ, "NESTRA_AUTH_DIR": str(auth_dir.absolute())} if auth_dir else None,
                    stdin=subprocess.DEVNULL,
                    stdout=log_fd,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    close_fds=True,
                )
            finally:
                os.close(log_fd)

            try:
                nr._atomic_write_json(
                    pid_path,
                    {
                        "pid": proc.pid,
                        "pgid": proc.pid,
                        "subcmd": subcmd,
                        "started_at": nr._utc_now(),
                        "state_dir": str(st_dir),
                    },
                )
            except Exception:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except OSError:
                    pass
                raise

            _DETACHED_PROCS.append(proc)
            # Briefly hold launch.lock until the child is visible in ps or exits so a back-to-back call sees it!
            deadline = time.monotonic() + 0.2
            while time.monotonic() < deadline:
                if proc.poll() is not None or _find_active_runner_pid(st_dir) == proc.pid:
                    break
                time.sleep(0.02)

            return 202, {
                "ok": True,
                "started": True,
                "subcmd": subcmd,
                "pid": proc.pid,
                "run_key": run_key,
            }
        finally:
            try:
                fcntl.flock(lfd, fcntl.LOCK_UN)
            finally:
                os.close(lfd)


def stop_detached_run(runs_root: Path, run_key: str) -> tuple[int, dict[str, Any]]:
    """Send graceful SIGINT to an active detached `nestra_run.py` process (exact argv match, no symlinks)."""
    st_dir = resolve_run_dir(runs_root, run_key)
    ev_dir = st_dir / "evidence"
    nr._reject_symlink(ev_dir, "evidence dir")
    pid_file = ev_dir / "runner_pid.json"
    nr._reject_symlink(pid_file, "runner_pid.json")

    active_pid = _find_active_runner_pid(st_dir)
    if active_pid is None:
        return 200, {"ok": True, "stopped": False, "message": "Run is not currently active."}
    if not pid_file.is_file():
        return 409, {"ok": False, "error": "runner_pid_unknown", "message": "Run is active in an external terminal; stop it there."}
    info = json.loads(pid_file.read_text(encoding="utf-8"))
    pid = info.get("pid")
    if not isinstance(pid, int) or pid <= 1 or pid == os.getpid():
        return 409, {"ok": False, "error": "invalid_runner_pid"}
    ps_proc = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, check=False)
    if not _cmdline_matches_runner(ps_proc.stdout, str(st_dir)):
        return 409, {"ok": False, "error": "runner_pid_mismatch", "message": "PID no longer matches this Autopilot run."}
    try:
        os.kill(pid, signal.SIGINT)
    except ProcessLookupError:
        return 200, {"ok": True, "stopped": False, "message": "Runner already exited."}
    return 202, {"ok": True, "stopped": True, "pid": pid, "signal": "SIGINT"}


def _make_solid_png(width: int = 192, height: int = 192, rgb: tuple[int, int, int] = (15, 118, 110)) -> bytes:
    """Generate a valid minimal PNG icon using stdlib `zlib` + `struct` (zero dependencies)."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    row = b"\x00" + bytes(rgb) * width
    raw = row * height
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


PWA_ICON_PNG = _make_solid_png()
PWA_ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#FAF7F2"/>'
    '<path d="M12 50V14l34 36V14M20 50V30l18 20M26 14l9 10V14M52 14v36" '
    'fill="none" stroke="#0F766E" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round"/>'
    "</svg>\n"
).encode("utf-8")

PWA_MANIFEST = json.dumps(
    {
        "name": "Nestra Mission Control",
        "short_name": "Nestra",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#FAF7F2",
        "theme_color": "#0F766E",
        "icons": [
            {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"},
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
        ],
    },
    indent=2,
).encode("utf-8")

PWA_SW_JS = (
    'const CACHE = "nestra-shell-v0.9.0";\n'
    'const SHELL_ASSETS = ["/manifest.webmanifest", "/icon.svg", "/icon-192.png"];\n'
    'self.addEventListener("install", e => {\n'
    '  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL_ASSETS)).then(() => self.skipWaiting()));\n'
    '});\n'
    'self.addEventListener("activate", e => {\n'
    '  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith("nestra-shell-") && k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));\n'
    '});\n'
    'self.addEventListener("fetch", e => {\n'
    '  const req = e.request;\n'
    '  if (req.method !== "GET") return;\n'
    '  if (req.headers.get("Authorization") || req.headers.get("X-Nestra-CSRF")) return;\n'
    '  const url = new URL(req.url);\n'
    '  if (url.origin !== self.location.origin || url.pathname.startsWith("/api/") || !SHELL_ASSETS.includes(url.pathname)) return;\n'
    '  e.respondWith(caches.match(req).then(hit => hit || fetch(req)));\n'
    '});\n'
    'self.addEventListener("push", e => {\n'
    '  e.waitUntil(self.registration.showNotification("Nestra", { body: "Nestra czeka na decyzj\\u0119", icon: "/icon-192.png", tag: "nestra-decision" }));\n'
    '});\n'
    'self.addEventListener("notificationclick", e => {\n'
    '  e.notification.close();\n'
    '  e.waitUntil(clients.openWindow("/"));\n'
    '});\n'
).encode("utf-8")


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#0F766E">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<title>Nestra · Mission Control</title>
<link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/icon-192.png">
<style>
  :root {
    --paper:#FAF7F2; --white:#FFFFFF; --ink:#1A1D1A; --muted:#626963; --line:#E4E2DA;
    --green:#0F766E; --terra:#C85A32; --serif:Georgia, "Times New Roman", serif;
    --climb-astra:#4263D8; --climb-neon:#B35A13; --climb-good:#087D5D; --climb-wash:#EFF3F7;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --climb-astra:#93AEFF; --climb-neon:#FFB966; --climb-good:#56D4AD; --climb-wash:#252B33;
    }
  }
  * { box-sizing:border-box }
  body { margin:0; background:var(--paper); color:var(--ink); font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; overflow-wrap:anywhere }
  h1,h2,h3,p,ol,dl,dd { margin:0 }
  button,input { font:inherit; color:inherit }
  button,summary { cursor:pointer }
  button { display:inline-flex; align-items:center; justify-content:center; gap:8px; padding:10px 16px; border:1px solid #D6D7CF; border-radius:9px; background:white; font-size:14px; font-weight:550 }
  button:hover { border-color:var(--green); color:var(--green) }
  button:disabled { opacity:.6; cursor:wait }
  :focus-visible { outline:3px solid #428F89; outline-offset:3px }
  svg { width:17px; height:17px; flex:none; fill:none; stroke:currentColor; stroke-width:1.75; stroke-linecap:round; stroke-linejoin:round }
  .primary { color:white; background:var(--green); border-color:transparent; flex:none }
  .primary:hover { color:white; background:#0B5F59 }
  .plain { background:none; border-color:transparent; padding:8px; color:var(--muted) }
  header { border-bottom:1px solid var(--line) }
  .wrap { width:min(1220px,92%); margin:auto }
  .masthead,.row,.actions,.brand,.host,.step-label,.meta,.frame-bar,summary { display:flex; align-items:center; gap:12px }
  .masthead,.step-label,.meta,.frame-bar { justify-content:space-between }
  .masthead { min-height:86px }
  h1 { font: bold 31px var(--serif); letter-spacing:-1.3px }
  .mark { width:35px; height:35px; color:var(--green); stroke-width:3 }
  .brand span { border-left:1px solid #D3D3CA; padding-left:18px; margin-left:6px; color:var(--muted); font-size:15px }
  #poll-indicator { display:flex; gap:8px; align-items:center; color:var(--muted); font-size:13px }
  #poll-indicator::before,.pill::before { content:""; width:7px; height:7px; background:currentColor; border-radius:50%; flex:none }
  #poll-indicator::before { background:var(--green) }
  #poll-indicator.offline::before { background:var(--terra) }
  main.wrap { display:grid; grid-template-columns: minmax(290px,28%) minmax(0,1fr); gap:clamp(24px,3.8vw,60px); padding:40px 0 64px }
  aside,.stage,.row > * { min-width:0 }
  aside h2 { font:normal 26px var(--serif); letter-spacing:-.7px; margin:4px 0 18px 4px }
  #runs-list,#detail-root { display:grid; grid-template-columns:minmax(0,1fr); gap:10px }
  #detail-root { gap:22px }
  .run-card { display:block; text-align:left; background:transparent; border:1px solid transparent; padding:18px; border-radius:14px; font-weight:400 }
  .run-card:hover { background:#FFFFFF80; border-color:var(--line) }
  .run-card.active { background:var(--white); border-color:#84B4AC; box-shadow:0 2px 6px #17372A08 }
  .row { flex-wrap:wrap }
  .run-card .row { justify-content:space-between; gap:8px }
  .run-name { font-size:16px; font-weight:600; letter-spacing:-.25px; flex:1 1 100px }
  .meta,.host { color:var(--muted); font-size:13px; font-weight:400 }
  .meta { margin-top:10px; align-items:baseline; flex-wrap:wrap; gap:4px 10px }
  .host { gap:6px; margin-top:7px }
  .host svg { width:15px }
  .good { --tone:#0C685F; --tint:#E7F5F0; --dot:var(--green) }
  .ready { --tone:#885408; --tint:#FFF3D9; --dot:#CE8618 }
  .attention { --tone:#993E20; --tint:#FCEDE5; --dot:var(--terra) }
  .pill { display:inline-flex; align-items:center; gap:6px; background:var(--tint); color:var(--tone); font-size:12px; font-weight:600; letter-spacing:0; padding:4px 10px; border-radius:99px; white-space:nowrap }
  .pill::before { background:var(--dot) }
  .panel,.tech-drawer,dialog { background:var(--white); border:1px solid var(--line); border-radius:18px; box-shadow:0 3px 8px #463B2105 }
  .hero,.report,.digest,.empty { padding:clamp(22px,3vw,40px) }
  .hero h2,.empty h2 { font:normal clamp(32px,3.3vw,48px)/1.07 var(--serif); letter-spacing:-.04em }
  .hero .row { gap:10px 18px }
  .goal { color:#454A46; font-size:17px; line-height:1.55; margin:18px 0 24px; max-width:68ch }
  .decision { display:flex; align-items:center; gap:14px; padding:17px 20px; background:var(--tint); color:var(--tone); border-radius:12px }
  .decision > svg { width:22px; height:22px }
  .decision > div { flex:1; min-width:0 }
  .decision.attention { flex-wrap:wrap }
  .decision.attention > div { flex-basis:210px }
  .decision .actions { margin-left:auto; flex-wrap:wrap; gap:8px }
  #btn-brainstorm { background:transparent; color:var(--ink); border-color:#DFBDAE; font-size:13px }
  #btn-brainstorm:hover { background:#FFFFFF80 }
  .decision p { margin-top:3px; font-size:14px }
  .step-label { font-weight:600; margin:27px 0 10px; font-size:14px }
  .step-label span { color:var(--green); font-variant-numeric:tabular-nums }
  progress { appearance:none; border:0; display:block; width:100%; height:7px; border-radius:6px; overflow:hidden; background:#EEEFEA; accent-color:var(--green) }
  progress::-webkit-progress-bar { background:#EEEFEA }
  progress::-webkit-progress-value { background:var(--green); border-radius:6px }
  progress::-moz-progress-bar { background:var(--green) }
  .steps { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:14px 28px; padding:0; margin-top:22px; list-style:none; font-size:14px }
  .steps li { display:flex; align-items:baseline; gap:10px }
  .steps i { flex:none; width:17px; height:17px; border:1.5px solid #C7CCC6; border-radius:50%; align-self:flex-start; margin-top:2px }
  .steps .done i { border:none; background:var(--green); display:grid; place-items:center; color:white }
  .done svg { width:13px; height:13px; stroke-width:2.5 }
  .current { font-weight:600 }
  .current i { background:var(--dot); border:4px solid white; box-shadow:0 0 0 1.5px var(--dot) }
  .upcoming { color:var(--muted) }
  .preview { overflow:hidden }
  .frame-bar { padding:0 16px 0 24px; height:54px; color:var(--muted) }
  .frame-bar h3,.tech-drawer h3 { font-size:14px; font-weight:600; color:var(--ink) }
  .dots { width:8px; height:8px; border-radius:50%; margin:0 14px; background:#D7D6CF; box-shadow:-14px 0 #D7D6CF,14px 0 #D7D6CF }
  .capture { display:block; width:100%; padding:0; border:none; border-top:1px solid var(--line); border-radius:0; cursor:zoom-in }
  .capture img,.thumb img,#lightbox img { width:100%; display:block }
  .capture img { max-height:540px; object-fit:cover; object-position:top }
  .thumbs { display:flex; gap:12px; padding:14px 20px; overflow-x:auto; border-top:1px solid var(--line) }
  .thumb { padding:3px; width:96px; flex:none }
  .thumb img { height:54px; object-fit:cover; object-position:top; border-radius:6px }
  .report h3,dialog h2 { font:normal 26px var(--serif); margin-bottom:12px }
  .changes { padding:24px clamp(22px,3vw,40px) 0; font-size:14px }
  .changes h3,.digest h3 { font:normal 26px var(--serif) }
  .digest { padding-block:24px }
  .digest .row { justify-content:space-between }
  .digest a { color:var(--green); font-size:13px; text-underline-offset:3px }
  .digest p { margin-top:12px }
  .digest p strong { display:block; font-size:14px; margin-bottom:2px }
  .digest .blocker { color:#993E20 }
  .digest details { margin-top:18px; border-top:1px solid var(--line); font-size:14px }
  .digest summary { padding:16px 0 0 }
  .digest dt { margin-top:14px; font-weight:550 }
  .digest dd { margin-top:4px }
  .changes .row { justify-content:space-between; gap:6px; margin-bottom:15px }
  .changes small,.plan-facts { color:var(--muted); font-size:13px }
  .file { display:flex; gap:6px; align-items:baseline; padding:9px 0; border-top:1px solid var(--line) }
  .file code { flex:1; min-width:0; font:13px/1.5 ui-monospace,Menlo,monospace }
  .file span { border-radius:5px; padding:1px 6px; font-size:12px; font-variant-numeric:tabular-nums }
  .added { color:#0C685F; background:#E7F5F0 }
  .removed { color:#993E20; background:#FCEDE5 }
  .hunk { color:#465E7B; background:#E9EFF6 }
  .diff-drawer { border-top:1px solid var(--line); margin-top:6px }
  .diff-drawer summary { padding:16px 0 }
  .diff-drawer pre { padding:12px 0; margin:0 0 20px; white-space:pre }
  .diff-drawer pre span { display:block; min-width:100%; width:max-content; padding:0 12px }
  .tech-drawer { border-radius:13px; font-size:14px }
  summary { padding:18px 22px; list-style:none; font-weight:550; color:#525A54 }
  summary::-webkit-details-marker { display:none }
  summary small { margin-left:auto; font-size:12px; color:var(--muted); font-weight:400; text-align:right }
  summary svg { transition:transform .15s }
  details[open] summary svg { transform:rotate(90deg) }
  .diagnostics { border-top:1px solid var(--line); padding:22px }
  .facts { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr)); gap:14px }
  dt,.record small,.event time { color:var(--muted) }
  dd,.event,.log-btn,pre { font:13px/1.6 ui-monospace,Menlo,monospace }
  .tech-drawer h3 { margin:22px 0 10px }
  .record,.event { border-top:1px solid var(--line); padding:10px 0 }
  .record small { display:block; font-size:13px }
  .timeline,pre { max-height:320px; overflow:auto }
  .log-btn { padding:6px 10px; max-width:100%; display:inline-block; white-space:normal }
  .log-btn[aria-pressed=true] { border-color:var(--green); color:var(--green) }
  pre { background:var(--paper); padding:16px; white-space:pre-wrap; border-radius:8px }
  dialog { color:var(--ink); width:min(94vw,480px); padding:28px; max-height:92dvh }
  dialog::backdrop { background:#161F1C88 }
  label { display:block; margin:16px 0 6px; font-size:14px; font-weight:550 }
  input { width:100%; padding:10px; border:1px solid #C8CBC4; border-radius:8px }
  form .actions { justify-content:flex-end; margin-top:24px; flex-wrap:wrap }
  #approve-modal { width:min(94vw,540px) }
  #btn-shared-folders { margin-bottom:16px }
  #btn-shared-folders[hidden] { display:none }
  #shared-folders-modal { width:min(94vw,560px) }
  #shared-folders-modal .frame-bar { padding:0; height:auto }
  #shared-folders-modal h2 { margin:0 }
  #shared-folders-modal p { color:var(--muted); margin:12px 0 }
  #shared-folders-content { display:grid; gap:12px; margin-top:20px }
  #shared-folders-content .actions { margin-top:8px; flex-wrap:wrap }
  #shared-folders-status:not(:empty) { margin-top:16px; font-size:14px }
  .shared-folder-row { display:flex; gap:10px; align-items:center; flex-wrap:wrap; padding:12px 0; border-top:1px solid var(--line) }
  .shared-folder-row svg { color:var(--green); width:21px; height:21px }
  .shared-folder-row div { flex:1 1 135px; min-width:0 }
  .shared-folder-row small { display:block; color:var(--muted); white-space:pre-wrap }
  #approve-modal [hidden] { display:none }
  #approve-modal fieldset { border:none; margin:0; padding:0; min-width:0 }
  #approve-modal .plain { margin-right:auto }
  #ready-projects h3 { margin:18px 0 8px; font-size:14px; font-weight:550 }
  #ready-list { max-height:190px; overflow:auto; display:grid; gap:7px; grid-template-columns:minmax(0,1fr) }
  .ready-project,.folder-bar,.folder-row,.folder-open,.folder-input { display:flex; align-items:center; gap:10px }
  .ready-project { padding:10px 12px; text-align:left; border-color:var(--line); border-radius:11px }
  .ready-project:hover,.folder-open:hover { background:var(--paper) }
  .ready-project:focus-visible,.folder-row button:focus-visible { outline-offset:-3px }
  .ready-project > span:first-child,.folder-open,.folder-name,.folder-input input { min-width:0; flex:1 }
  .ready-project strong,.ready-project small,.folder-name,#folder-path { display:block; white-space:nowrap; overflow:hidden; text-overflow:ellipsis }
  .ready-project strong { font-weight:600; font-size:15px }
  .ready-project small,.folder-row small { color:var(--muted); font-weight:400; font-size:13px }
  .ready-project svg,.folder-row svg { color:var(--muted) }
  .step-count { font-size:12px; padding:3px 9px; border-radius:99px; background:var(--paper); color:var(--muted) }
  #btn-browse-folders[aria-expanded=true] { border-color:var(--green); color:var(--green) }
  #folder-browser { margin-top:10px; border:1px solid var(--line); border-radius:10px }
  .folder-bar { background:var(--paper); padding:7px 10px; border-radius:10px 10px 0 0 }
  #folder-path { flex:1; font-size:13px; direction:rtl; text-align:left }
  .folder-bar button,.folder-select { font-size:13px; padding:5px 10px; gap:4px; white-space:nowrap }
  #use-folder,.folder-select { color:var(--green) }
  #folder-up:disabled { cursor:default; opacity:.45 }
  #folder-list { max-height:220px; overflow:auto }
  #folder-list p { padding:12px; color:var(--muted); font-size:14px }
  .folder-row { border-top:1px solid var(--line); padding-right:10px; gap:6px }
  .folder-open { background:transparent; min-height:44px; border:none; padding:8px 10px; text-align:left; font-weight:450 }
  .folder-row .pill { font-size:11px; padding:3px 8px }
  .folder-select { border-radius:99px }
  #plan-paths summary { padding:14px 0 4px; gap:5px; font-size:13px; font-weight:500; justify-content:flex-start }
  #plan-paths details input { margin-top:5px }
  .plan-steps { margin:16px 0; padding-left:22px; font-size:14px }
  .plan-steps li { padding:4px 0 4px 4px }
  .plan-steps li::marker { color:var(--muted) }
  .challenge-tag { color:var(--green); background:#E7F5F0; padding:3px 6px; margin-left:8px; border-radius:5px; font-size:10px; font-weight:600; letter-spacing:.04em }
  .plan-facts { border-block:1px solid var(--line); padding:12px 0; line-height:1.75 }
  .modal-hint { color:var(--muted); font-size:14px; line-height:1.5; margin-bottom:4px }
  #approve-error { color:#993E20; margin-top:10px }
  #lightbox { padding:0; width:min(95vw,1600px) }
  #lightbox .frame-bar { position:sticky; top:0; background:white; border-bottom:1px solid var(--line) }
  #toast { position:fixed; bottom:24px; left:50%; transform:translateX(-50%); background:var(--ink); color:white; border-radius:10px; padding:14px 20px; width:max-content; max-width:92vw; z-index:1 }
  #toast:empty { display:none }
  @media(max-width:980px) {
    main.wrap { grid-template-columns:260px minmax(0,1fr); gap:20px }
    .run-card { padding:14px }
    .steps { grid-template-columns:1fr }
    .decision { flex-wrap:wrap }
    .decision > div { flex-basis:65% }
  }
  @media(max-width:760px) {
    main.wrap { display:block; padding-top:20px }
    .brand span,#poll-indicator,.dots,summary small { display:none }
    .masthead { min-height:68px }
    .brand,.actions { gap:5px }
    h1 { font-size:25px }
    .mark { width:28px }
    #btn-new-approve { padding:8px 10px; gap:4px; font-size:13px }
    aside h2 { font-size:21px; margin:0 0 8px }
    #runs-list { display:flex; overflow-x:auto; padding:4px; margin:0 -4px 16px; scroll-snap-type:x proximity }
    .run-card { flex:0 0 min(82vw,300px); scroll-snap-align:center; border-color:var(--line) }
    .goal { margin:14px 0 18px; font-size:16px }
    .decision { padding:14px; gap:10px }
    .decision .actions,.decision button { width:100% }
    #approve-modal { padding:22px }
    #approve-modal .primary { width:100% }
    #plan-paths:not([hidden]) ~ .actions .primary { width:auto }
    .folder-bar,.folder-open { gap:6px; padding-inline:6px }
    .folder-select,.folder-bar button { padding:8px }
    .folder-row { gap:2px; padding-right:5px }
    .folder-open .pill::before { display:none }
    .folder-open .pill { padding-inline:5px }
    .step-label { margin-top:20px }
    .steps { margin-top:16px; gap:10px }
    #detail-root { gap:16px }
    summary,.diagnostics { padding:16px }
  }
  .live-feed { margin-top:18px; padding:14px 16px; border:1px solid var(--line); border-radius:12px; background:#FCFBF8; font-size:13px }
  .live-feed-head { display:flex; align-items:center; justify-content:space-between; margin-bottom:8px; color:var(--muted); font-weight:600 }
  .live-feed-list { display:grid; gap:6px; max-height:150px; overflow-y:auto }
  .live-item { display:flex; gap:8px; align-items:baseline; font-size:13px }
  .live-item time { color:var(--muted); font-variant-numeric:tabular-nums; white-space:nowrap }
  .live-item .badge { font-size:11px; padding:1px 6px; border-radius:6px; background:#EEEFEA; color:var(--muted); white-space:nowrap }
  .live-item.credited .badge { background:#E7F5F0; color:#0C685F }
  .node-tag { font-size:11px; padding:2px 7px; border-radius:99px; background:#F0EFEA; color:var(--muted); font-weight:500 }
  .node-status-bar { display:flex; flex-wrap:wrap; gap:6px; margin:0 0 12px 4px }
  .node-chip { display:inline-flex; align-items:center; gap:5px; font-size:12px; padding:3px 9px; border-radius:99px; background:var(--white); border:1px solid var(--line); color:var(--muted) }
  .node-chip::before { content:""; width:6px; height:6px; border-radius:50%; background:var(--green) }
  .node-chip.offline::before { background:var(--terra) }
  #nodes-modal { width:min(560px,94vw); padding:28px }
  #nodes-modal h3 { font-size:15px; font-weight:600; margin:18px 0 8px }
  #nodes-modal input, #nodes-modal select { width:100%; padding:10px 12px; border:1px solid #D6D7CF; border-radius:9px; background:var(--white); font:inherit }
  .pair-box { padding:14px; border-radius:12px; background:#E7F5F0; color:#0C685F; margin-top:10px; font-family:ui-monospace,SFMono-Regular,monospace; font-size:15px; letter-spacing:.06em; text-align:center }
  .device-row { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:10px 12px; border:1px solid var(--line); border-radius:10px; margin-bottom:8px; font-size:13px }
  .device-row small { display:block; color:var(--muted) }
  .pair-gate { max-width:460px; margin:40px auto; padding:32px }
  .pair-gate input { width:100%; padding:12px; border:1px solid #D6D7CF; border-radius:9px; margin:12px 0; font:inherit }
  @media (max-width:640px) {
    .masthead { position:relative; flex-wrap:wrap; padding:12px 0 }
    .masthead .actions { width:100%; flex-wrap:wrap }
    .masthead .actions button { white-space:nowrap; padding:8px 10px; font-size:13px; flex:auto }
    .masthead #btn-refresh { position:absolute; top:12px; right:0 }
  }
  #chat-modal { width:min(620px,95vw); padding:28px }
  #chat-modal textarea, #chat-modal input { width:100%; padding:10px 12px; border:1px solid #D6D7CF; border-radius:9px; background:var(--white); font:inherit }
  .chat-tabs { display:flex; gap:8px; margin-bottom:14px }
  .chat-tabs button[aria-selected="true"] { background:var(--green); color:white; border-color:transparent }
  .chat-log { max-height:260px; overflow-y:auto; display:grid; gap:10px; margin:12px 0; padding:12px; border:1px solid var(--line); border-radius:12px; background:#FCFBF8 }
  .chat-msg { font-size:14px; white-space:pre-wrap }
  .chat-msg strong { display:block; font-size:12px; color:var(--muted) }
  .inbox-form { margin-top:12px; display:grid; gap:8px }
  .inbox-opts { display:flex; flex-wrap:wrap; gap:6px }
  .inbox-form input { width:100%; padding:9px 11px; border:1px solid #DFBDAE; border-radius:8px; background:var(--white) }
  .pipeline-summary { border-left:3px solid var(--green); padding:4px 14px; margin:16px 0; overflow-wrap:anywhere; font-size:14px }
  .pipeline-summary p { margin:5px 0; color:var(--muted) }
  .climb-panel { padding:clamp(22px,3vw,36px); font-variant-numeric:tabular-nums }
  .climb-panel h3 { font:normal 24px var(--serif); letter-spacing:-.5px; margin:0 }
  .climb-panel h4 { font-size:15px; font-weight:600; margin:18px 0 4px }
  .climb-head,.climb-summary,.climb-tags,.climb-controls,.climb-confirm { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap }
  .climb-summary { align-items:baseline; margin:10px 0 6px }
  .climb-summary strong { font-size:28px; letter-spacing:-.8px; line-height:1.15 }
  .climb-gain { color:var(--climb-good); font-weight:600; font-size:15px }
  .climb-tags { justify-content:flex-start; gap:8px 14px; font-size:12px; color:var(--muted); margin:8px 0 }
  .climb-tags button { padding:5px 10px; font-size:12px }
  .climb-tags button[aria-pressed=true] { background:var(--climb-wash); border-color:var(--ink); color:var(--ink) }
  .climb-legend-line { display:inline-block; width:16px; border-top:2px solid var(--ink); vertical-align:middle; margin-right:4px }
  .climb-legend-goal { border-color:var(--climb-good); border-top-style:dashed }
  .climb-chart { display:block; width:100%; height:auto; max-height:245px; overflow:visible; margin:6px 0 }
  .climb-chart text { fill:var(--muted); font-size:11px; stroke:none }
  .climb-chart .climb-hit { cursor:pointer; fill:transparent; stroke:none }
  .climb-detail { margin:10px 0 16px; background:var(--paper); border:1px solid var(--line); padding:14px 16px; border-radius:12px }
  .perf-row { display:grid; grid-template-columns: minmax(68px, auto) 1fr; gap:4px 12px; align-items:center; font-size:12px; margin:14px 0; font-variant-numeric:tabular-nums }
  .perf-row > span { grid-column:2 }
  .perf-track { height:16px; position:relative }
  .perf-track i,.perf-track b { display:block; height:7px; background:var(--green); border-radius:2px }
  .perf-track b { margin-top:2px; background:var(--muted) }
  .perf-track span { position:absolute; border-left:2px dashed currentColor; top:-2px; bottom:-2px }
  .climb-detail p { font-size:13px; margin:6px 0 }
  .climb-slider { width:100%; margin:8px 0 0; padding:0; border:none; accent-color:var(--green) }
  .climb-stat { display:grid; grid-template-columns:84px 1fr 78px; gap:8px 12px; align-items:center; margin-top:12px }
  .climb-stat b { text-align:right; font-size:13px }
  .climb-track { height:9px; border-radius:5px; background:var(--paper); border:1px solid var(--line); overflow:hidden }
  .climb-track div { height:100%; border-radius:4px }
  .climb-stat small { grid-column:2/-1; margin-top:-4px; color:var(--muted); font-size:12px }
  .review-check { margin:12px 0; padding:14px; border:1px solid var(--line); border-radius:14px; overflow-wrap:anywhere }
  .review-check ul { padding-left:20px; margin:8px 0 }
  .review-check .climb-head { margin-bottom:8px }
  .review-check .climb-tags { margin-top:10px }
  .climb-controls { justify-content:flex-start; margin-top:16px; padding-top:14px; border-top:1px solid var(--line) }
  .climb-controls button { padding:8px 13px; font-size:13px }
  .climb-confirm { margin-top:12px; padding:12px 14px; border-radius:10px; background:#FCEDE5; border:1px solid #DFBDAE; color:#7A2F17; font-size:13px }
  @media (prefers-color-scheme: dark) {
    .climb-confirm { background:#38271F; border-color:#975F46; color:#FFDBB8 }
  }
  .climb-table-wrap { overflow-x:auto; margin-top:14px; border-top:1px solid var(--line); font-size:13px }
  .climb-study { margin-block:12px; padding:0 12px; border:1px solid var(--line); border-radius:12px }
  .climb-study summary { padding:12px 0; font-weight:600 }
  .climb-study .meta { font-size:13px; line-height:1.45; overflow-wrap:anywhere; margin:0 0 10px }
  .climb-table-wrap summary { padding:12px 0 4px }
  .climb-table { border-collapse:collapse; width:100%; font-size:12px; margin-top:6px }
  .climb-table th,.climb-table td { text-align:left; padding:6px 4px; border-bottom:1px solid var(--line); vertical-align:top }
  .climb-table th { color:var(--muted); font-weight:600 }
  @media (prefers-reduced-motion: reduce) {
    .climb-panel * { transition:none !important; animation:none !important }
  }
</style>
</head>
<body>
<header>
  <div class="wrap masthead">
    <div class="brand">
      <svg class="mark" viewBox="0 0 36 36" aria-hidden="true"><path d="M4 29V7l22 22V7M10 29V17l12 12M14 7l6 6V7M32 7v22"/></svg>
      <h1>Nestra</h1><span>Mission Control</span>
    </div>
    <div class="actions">
      <span id="poll-indicator">Connecting</span>
      <button class="plain" id="btn-refresh" aria-label="Refresh" title="Refresh">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 5v6h-6M20 11a8 8 0 1 0-2 7"/></svg>
      </button>
      <button id="btn-ideas" title="Project Idea Hive (pre-decision notes)">Ideas</button>
      <button id="btn-chat" title="Project Chat (Consult &amp; Plan)">Chat</button>
      <button id="btn-nodes" title="Devices &amp; federated nodes">Nodes</button>
      <button id="btn-new-approve"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>Add project</button>
    </div>
  </div>
</header>
<main class="wrap">
  <aside>
    <h2>Projects</h2>
    <div id="nodes-bar" class="node-status-bar" hidden></div>
    <button id="btn-shared-folders" hidden>Shared folders</button>
    <nav id="runs-list" aria-label="Projects"></nav>
  </aside>
  <section class="stage">
    <div id="toast" role="status"></div>
    <div id="detail-root"></div>
  </section>
</main>
<dialog id="approve-modal" aria-labelledby="approve-title">
  <form>
    <h2 id="approve-title" tabindex="-1" autofocus>Add a project</h2>
    <fieldset id="plan-paths">
      <p class="modal-hint">Choose a project to review its goal, steps, and limits before confirming.</p>
      <section id="ready-projects" hidden>
        <h3>Ready to add</h3>
        <div id="ready-list"></div>
      </section>
      <label for="inp-repo">Project folder</label>
      <div class="folder-input">
        <input required id="inp-repo" placeholder="/path/to/project">
        <button type="button" id="btn-browse-folders" aria-expanded="false" aria-controls="folder-browser">Browse</button>
      </div>
      <section id="folder-browser" aria-label="Browse folders" hidden>
        <div class="folder-bar">
          <button type="button" id="folder-up" disabled><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20V4m-7 7 7-7 7 7"/></svg>Up</button>
          <span id="folder-path" aria-live="polite"></span>
          <button type="button" id="use-folder" hidden>Use this folder</button>
        </div>
        <div id="folder-list"></div>
      </section>
      <details id="custom-plan">
        <summary><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg>Custom plan file (optional)</summary>
        <input id="inp-plan" aria-label="Custom plan file" placeholder="Leave blank to use .nestra/plan.json">
      </details>
    </fieldset>
    <fieldset id="plan-review" hidden disabled>
      <div id="plan-preview"></div>
      <label for="inp-runid">Project name (ID)</label>
      <input required id="inp-runid" maxlength="64" pattern="[A-Za-z0-9][A-Za-z0-9._\-]*" title="Start with a letter or number. Letters, numbers, dots, underscores and hyphens only.">
    </fieldset>
    <p id="approve-error" role="alert"></p>
    <div class="actions">
      <button type="button" class="plain" id="btn-modal-cancel">Cancel</button>
      <button type="button" id="btn-modal-back" hidden>Back</button>
      <button id="btn-modal-submit" class="primary">Review plan</button>
    </div>
  </form>
</dialog>
<dialog id="lightbox" aria-label="Full screenshot">
  <div class="frame-bar"><h3>Living Eyes</h3><button class="plain" aria-label="Close preview" autofocus>Close ×</button></div>
  <img alt="Full project preview">
</dialog>
<dialog id="shared-folders-modal" aria-labelledby="folders-title">
  <div class="frame-bar">
    <h2 id="folders-title">Shared folders</h2>
    <button type="button" class="plain" id="btn-folders-close">Close ×</button>
  </div>
  <p>Choose parent folders on this Mac. Each project lives in a subfolder.</p>
  <div id="shared-folders-content"></div>
  <div id="shared-folders-status" role="status"></div>
</dialog>
<dialog id="nodes-modal" aria-labelledby="nodes-title">
  <div class="frame-bar" style="padding:0;height:auto;margin-bottom:12px">
    <h2 id="nodes-title" style="font:normal 26px var(--serif)">Nodes &amp; Devices</h2>
    <button type="button" class="plain" id="btn-nodes-close" aria-label="Close">Close ×</button>
  </div>
  <section id="pair-create-section">
    <h3>Pair a phone or laptop</h3>
    <p class="meta" style="margin-top:0">Generate a 5-minute single-use code for Zero-Trust access over Tailscale Serve.</p>
    <div class="row" style="margin-top:10px">
      <input id="inp-pair-label" placeholder="Device label (e.g. iPhone)" style="flex:1 1 160px">
      <select id="inp-pair-scopes" style="flex:0 1 160px">
        <option value="read">Read only</option>
        <option value="read,decide">Read + Decide</option>
        <option value="read,chat,decide">Read + Chat + Decide</option>
      </select>
      <button type="button" id="btn-pair-create" class="primary">Create code</button>
    </div>
    <div id="pair-code-out" class="pair-box" hidden></div>
    <h3>Paired devices</h3>
    <div id="devices-list"><p class="meta">No paired devices yet.</p></div>
  </section>
  <section>
    <h3>Federated peer nodes</h3>
    <p class="meta" style="margin-top:0">Observe projects across multiple autonomous Nestra computers in one view.</p>
    <div class="row" style="margin-top:10px">
      <input id="inp-peer-url" placeholder="https://peer-node.tailnet.ts.net" style="flex:1 1 200px">
      <input id="inp-peer-code" placeholder="Pairing code or token" style="flex:1 1 160px">
      <button type="button" id="btn-peer-add">Connect node</button>
    </div>
    <p id="nodes-error" role="alert" style="color:#993E20;font-size:13px;margin-top:8px"></p>
    <div id="peers-list" style="margin-top:10px"></div>
  </section>
</dialog>
<dialog id="chat-modal" aria-labelledby="chat-title">
  <div class="frame-bar" style="padding:0;height:auto;margin-bottom:10px">
    <h2 id="chat-title" style="font:normal 26px var(--serif)">Project Chat</h2>
    <button type="button" class="plain" id="btn-chat-close" aria-label="Close">Close ×</button>
  </div>
  <p class="meta" style="margin:0 0 12px">Chat is strictly separated from execution — messages never start runs or approve plans automatically.</p>
  <div class="chat-tabs" role="tablist">
    <button type="button" id="tab-consult" role="tab" aria-selected="true">Consult (read-only)</button>
    <button type="button" id="tab-plan" role="tab" aria-selected="false">Plan (Vision → Draft)</button>
  </div>
  <section id="panel-consult">
    <div id="chat-history" class="chat-log"><p class="meta">Ask about progress, diffs, blockers, or Morning Digest.</p></div>
    <form id="consult-form" class="row">
      <input id="inp-consult" placeholder="Ask Nestra about the selected project…" required style="flex:1 1 260px">
      <button class="primary">Ask</button>
    </form>
  </section>
  <section id="panel-plan" hidden>
    <form id="draft-form" style="display:grid;gap:10px">
      <label for="inp-draft-target">Project ID or local folder</label>
      <input id="inp-draft-target" placeholder="Registered project_id (remote) or /path/to/repo (local)" required>
      <label for="inp-draft-vision">Vision</label>
      <textarea id="inp-draft-vision" rows="3" placeholder="Describe what you want Nestra to build and verify…" required></textarea>
      <button class="primary">Generate immutable draft</button>
    </form>
    <div id="draft-preview" hidden style="margin-top:14px;padding:14px;border:1px solid var(--line);border-radius:12px">
      <div id="draft-details" style="font-size:13px"></div>
      <label for="inp-draft-runid" style="display:block;margin-top:10px;font-size:13px;font-weight:600">Project run ID</label>
      <input id="inp-draft-runid" style="margin-top:4px">
      <button type="button" id="btn-draft-approve" class="primary" style="width:100%;margin-top:10px">Approve bound plan (decide)</button>
    </div>
  </section>
  <p id="chat-error" role="alert" style="color:#993E20;font-size:13px;margin-top:8px"></p>
</dialog>
<dialog id="ideas-modal" aria-labelledby="ideas-title" style="width:min(680px,calc(100vw - 24px))">
  <div class="row" style="justify-content:space-between;align-items:center;margin-bottom:8px">
    <h2 id="ideas-title" style="margin:0">Idea Hive</h2>
    <button type="button" class="plain" id="btn-ideas-close">Close ×</button>
  </div>
  <p class="meta" style="margin:0 0 12px">Loose ideas, hypotheses, and agent observations — never auto-creates tasks or interrupts active runs.</p>
  <div class="row" style="gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:10px">
    <label for="sel-ideas-project" style="font-size:13px;font-weight:600">Project</label>
    <select id="sel-ideas-project" style="flex:1 1 180px;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--white)"></select>
    <label style="font-size:12px;display:inline-flex;align-items:center;gap:5px;color:var(--muted)">
      <input type="checkbox" id="chk-ideas-agent-enabled" checked> Agent observations
    </label>
  </div>
  <form id="idea-add-form" style="display:grid;gap:8px;margin-bottom:12px;padding:12px;border:1px solid var(--line);border-radius:12px;background:#FCFBF8">
    <textarea id="inp-idea-text" rows="2" placeholder="Drop a thought, hypothesis, or observation…" required></textarea>
    <div class="row" style="gap:8px;flex-wrap:wrap">
      <select id="sel-idea-kind" style="padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--white)">
        <option value="idea">Idea</option>
        <option value="hypothesis">Hypothesis</option>
        <option value="observation">Observation</option>
      </select>
      <input id="inp-idea-why" placeholder="Why / context (optional)" style="flex:1 1 180px">
      <button class="primary" id="btn-idea-save">Save note</button>
    </div>
  </form>
  <div class="chat-tabs" id="ideas-filters" role="tablist" style="margin-bottom:8px">
    <button type="button" data-filter="all" aria-selected="true">All</button>
    <button type="button" data-filter="owner" aria-selected="false">Mine</button>
    <button type="button" data-filter="agent" aria-selected="false">Agents</button>
    <button type="button" data-filter="candidate" aria-selected="false">Candidates</button>
    <button type="button" data-filter="recurring" aria-selected="false">Recurring ≥2×</button>
  </div>
  <div class="row" style="justify-content:space-between;align-items:center;margin-bottom:8px;font-size:12px">
    <label style="display:inline-flex;align-items:center;gap:5px;color:var(--muted)">
      <input type="checkbox" id="chk-ideas-stale"> Include stale agent notes (&gt;30d)
    </label>
    <button type="button" id="btn-ideas-explore-multi" class="primary" hidden>Explore together</button>
  </div>
  <div id="ideas-list" class="chat-log" style="max-height:280px"></div>
  <div id="ideas-explore-box" hidden style="margin-top:10px;padding:12px;border:1px solid var(--line);border-radius:12px;background:#FCFBF8">
    <div class="row" style="justify-content:space-between;align-items:center">
      <strong style="font-size:13px">Explore (Project Consult · read-only)</strong>
      <button type="button" id="btn-explore-to-vision" class="primary">Turn into Vision → Plan</button>
    </div>
    <div id="ideas-explore-reply" class="chat-msg" style="margin-top:8px"></div>
  </div>
  <p id="ideas-error" role="alert" style="color:#993E20;font-size:13px;margin-top:8px"></p>
</dialog>
<script>
let csrfToken = __CSRF_TOKEN_JSON__;
const IS_REMOTE_GATEWAY = __IS_REMOTE_GATEWAY_JSON__;
const LOCAL_NODE_ID = __NODE_ID_JSON__;
const TOKEN_STORAGE_KEY = "nestra_device_token::" + location.origin;
const PEERS_STORAGE_KEY = "nestra_peer_nodes_v1";
const byId = id => document.getElementById(id);
const root = byId("detail-root");
const lightbox = byId("lightbox");
const modal = byId("approve-modal");
const nodesModal = byId("nodes-modal");
let runs = [];
let selectedKey = null;
let techDrawerOpen = false;
let diffDrawerOpen = false;
let changesCache = null;
let currentDetail = null;
let activeLogName = "";
let detailRequest = 0;
let listRequest = 0;
let refreshing = false;
let toastTimer;
let sseAbort = null;
let sseTargetKey = "";
let liveActivity = [];
let peerStatuses = [];
let climbUiState = {
  selectedTrial: null,
  focusAuthor: "",
  xAxis: "trial",
  pendingAction: null,
  tableOpen: false,
  lastSeq: -1,
  lastUpdatedAt: "",
};
function resetClimbUiState() {
  climbUiState = {
    selectedTrial: null,
    focusAuthor: "",
    xAxis: "trial",
    pendingAction: null,
    tableOpen: false,
    lastSeq: -1,
    lastUpdatedAt: "",
  };
}

function getLocalToken() {
  try { return localStorage.getItem(TOKEN_STORAGE_KEY) || ""; } catch { return ""; }
}
function setLocalToken(tok) {
  try { if (tok) localStorage.setItem(TOKEN_STORAGE_KEY, tok); else localStorage.removeItem(TOKEN_STORAGE_KEY); } catch {}
}
function getPeers() {
  try {
    const raw = JSON.parse(localStorage.getItem(PEERS_STORAGE_KEY) || "[]");
    return Array.isArray(raw) ? raw.filter(p => p && p.url && p.token) : [];
  } catch { return []; }
}
function savePeers(peers) {
  try { localStorage.setItem(PEERS_STORAGE_KEY, JSON.stringify(peers)); } catch {}
}
function splitCompositeKey(ckey) {
  if (!ckey || !ckey.includes("::")) return { peerUrl: "", runKey: ckey || "" };
  const idx = ckey.indexOf("::");
  return { peerUrl: ckey.slice(0, idx), runKey: ckey.slice(idx + 2) };
}
function findPeer(peerUrl) {
  return getPeers().find(p => p.url === peerUrl) || null;
}

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
function intVal(v) {
  const n = Number(v);
  return Number.isFinite(n) ? Math.max(0, Math.trunc(n)) : 0;
}
const activeBlobUrls = new Set();
function revokeBlobUrls() {
  for (const u of activeBlobUrls) {
    try { URL.revokeObjectURL(u); } catch {}
  }
  activeBlobUrls.clear();
}
function useAuthBlobForCurrent() {
  const { peerUrl } = splitCompositeKey(selectedKey);
  return Boolean(peerUrl || IS_REMOTE_GATEWAY || getLocalToken());
}
async function fetchBlobUrl(url, peerUrl = "", mode = "text") {
  const res = await fetch(url, { headers: authHeadersFor(peerUrl) });
  if (!res.ok) throw new Error("HTTP " + res.status);
  const buf = await res.arrayBuffer();
  let mime = "text/plain; charset=utf-8";
  if (mode === "image") {
    const bytes = new Uint8Array(buf);
    const isPng = bytes.length >= 8 && bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4E && bytes[3] === 0x47
      && bytes[4] === 0x0D && bytes[5] === 0x0A && bytes[6] === 0x1A && bytes[7] === 0x0A;
    if (!isPng) throw new Error("invalid_png_signature");
    mime = "image/png";
  }
  const blob = new Blob([buf], { type: mime });
  const objUrl = URL.createObjectURL(blob);
  activeBlobUrls.add(objUrl);
  return objUrl;
}
function hydrateAuthImages(container) {
  if (!container) return;
  const { peerUrl } = splitCompositeKey(selectedKey);
  container.querySelectorAll("img[data-auth-src]").forEach(async img => {
    const src = img.dataset.authSrc;
    if (!src || img.dataset.loadedSrc === src) return;
    img.dataset.loadedSrc = src;
    try {
      const objUrl = await fetchBlobUrl(src, peerUrl, "image");
      if (img.isConnected && img.dataset.authSrc === src) img.src = objUrl;
    } catch {}
  });
}
function authHeadersFor(peerUrl) {
  const headers = { "Accept": "application/json" };
  if (peerUrl) {
    const peer = findPeer(peerUrl);
    if (peer?.token) headers["Authorization"] = "Bearer " + peer.token;
  } else {
    const tok = getLocalToken();
    if (tok) headers["Authorization"] = "Bearer " + tok;
  }
  return headers;
}
async function refreshCsrfToken() {
  if (IS_REMOTE_GATEWAY) return false;
  try {
    const res = await fetch("/api/csrf", { headers: { "Accept": "application/json" } });
    if (!res.ok) return false;
    const data = await res.json();
    if (data && typeof data.csrf_token === "string" && data.csrf_token) {
      csrfToken = data.csrf_token;
      return true;
    }
  } catch {}
  return false;
}
async function apiGet(path, peerUrl = "") {
  const res = await fetch((peerUrl || "") + path, { headers: authHeadersFor(peerUrl) });
  const data = await res.json();
  if (!res.ok) {
    const err = new Error(data.error || data.message || ("HTTP " + res.status));
    err.status = res.status;
    throw err;
  }
  return data;
}
async function apiPost(path, body, peerUrl = "") {
  const headers = Object.assign({ "Content-Type": "application/json" }, authHeadersFor(peerUrl));
  if (!peerUrl && !headers["Authorization"] && csrfToken) {
    headers["X-Nestra-CSRF"] = csrfToken;
  }
  const res = await fetch((peerUrl || "") + path, {
    method: "POST",
    headers,
    body: JSON.stringify(body || {}),
  });
  const data = await res.json();
  if (!res.ok) {
    // Friendly session-bound CSRF recovery after UI restart: refresh token, keep form inputs, require explicit re-click.
    if (!peerUrl && res.status === 403 && data.error === "invalid_csrf_token") {
      const ok = await refreshCsrfToken();
      if (ok) {
        const msg = "Mission Control restarted — session refreshed. Your inputs were kept; click again to confirm.";
        showToast(msg);
        throw new Error(msg);
      }
    }
    const err = new Error(data.error || data.message || ("HTTP " + res.status));
    err.status = res.status;
    throw err;
  }
  return data;
}

function showToast(message) {
  byId("toast").textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { byId("toast").textContent = ""; }, 4500);
}

const icons = {
  host:"M3 4h18v13H3zM12 17v3M8 20h8",
  check:"M5 12l5 5L19 7",
  good:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M8 12l3 3 5-6",
  ready:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M12 6v6l4 2",
  attention:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M12 7v6M12 17h.01",
  expand:"M4 10V4h6M14 4h6v6M20 14v6h-6M10 20H4v-6",
  folder:"M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  arrow:"M9 5l7 7-7 7"
};
function icon(name) {
  return `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${icons[name]}"/></svg>`;
}
function projectName(d) {
  return esc(d.run_id.replace(/[-_]+/g, " ").replace(/\b[a-z]/g, c => c.toUpperCase()));
}
function tone(status) {
  if (status === "COMPLETED" || status === "RUNNING") return "good";
  return status === "READY" || status === "OBSERVING" ? "ready" : "attention";
}
function pill(status) {
  const labels = {OBSERVING:"Read only", RUNNING:"Working", READY:"Ready", COMPLETED:"Completed", INTERRUPTED:"Paused", IN_PROGRESS:"Paused"};
  return `<span class="pill ${tone(status)}">${labels[status] || "Needs decision"}</span>`;
}
function reason(d) {
  switch (d.status) {
    case "INTERRUPTED": case "IN_PROGRESS": return "Work paused before it finished. Resume when you’re ready.";
    case "CORRUPT": return "The saved project could not be read. Check the project files before continuing.";
    case "BUDGET_EXHAUSTED": return /wall_s|timed out/.test(d.reason)
      ? "The approved time has run out. Review the plan before allowing more time."
      : "The project has used its approved budget. Review the plan before continuing.";
    case "STALLED": return "Repeated attempts made no progress. Review the current step before trying again.";
  }
  if (/challenge/i.test(d.reason)) return "The independent review could not finish. Try again when the reviewer is available.";
  if (/branch_mismatch|plan_tamper/.test(d.reason)) return "The project no longer matches the approved plan. Review the changes before resuming.";
  if (/scope_violation/.test(d.reason)) return "Changes went beyond the approved scope. Review them before resuming.";
  if (/verification failed|Living Eyes failed/i.test(d.reason)) return "The result failed a final check. Review the result before continuing.";
  if (/codex_binary_unavailable/.test(d.reason)) return "Autopilot is unavailable on this computer. Check the installation before resuming.";
  return "Autopilot could not continue safely. Review the issue before resuming.";
}

function renderNodesBar() {
  const bar = byId("nodes-bar");
  if (!peerStatuses.length) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  bar.hidden = false;
  update(bar, peerStatuses.map(n =>
    `<span class="node-chip ${n.online ? "" : "offline"}">${esc(n.label)}</span>`
  ).join(""));
}

function renderRuns(list) {
  const html = list.map(r => {
    const ckey = r._ckey || r.run_key;
    const nodeBadge = r._peerLabel ? `<span class="node-tag">${esc(r._peerLabel)}</span>` : "";
    return `
    <button class="run-card ${ckey === selectedKey ? 'active' : ''}" data-key="${esc(ckey)}"
            aria-current="${ckey === selectedKey}">
      <span class="row"><span class="run-name">${projectName(r)}</span>${pill(r.status)}</span>
      <span class="meta"><span>${r.status === "OBSERVING" ? "T3 activity" : intVal(r.milestones_done)+" / "+intVal(r.milestones_total)+" steps"}</span><span>on ${esc(r.host_name)}</span>${nodeBadge}</span>
    </button>`;
  }).join("") || "<p>No approved projects yet.</p>";
  update(byId("runs-list"), html);
}

function decision(d, current) {
  // The climb panel owns all controls once started, except recovery of a crashed runner.
  if (d.climb && d.status !== "READY" && (d.is_running || d.climb.status !== "IN_PROGRESS")) return "";
  if (d.status === "WAITING_FOR_OWNER" && d.open_question) {
    const q = d.open_question;
    const opts = Array.isArray(q.options) ? q.options : [];
    const optBtns = opts.map(o => `<button type="button" class="inbox-opt" data-opt="${esc(o)}">${esc(o)}</button>`).join("");
    return `<div class="decision attention" style="display:block">
      <div class="row">${icon("attention")}<strong>Decision needed</strong></div>
      <p style="margin-top:8px">${esc(q.prompt || "")}</p>
      <form class="inbox-form" data-qid="${esc(q.question_id)}" data-seq="${intVal(q.seq)}">
        ${optBtns ? `<div class="inbox-opts">${optBtns}</div>` : ""}
        <input class="inbox-answer" placeholder="Type your decision…" required>
        <div class="actions"><button class="primary">Submit decision &amp; resume</button></div>
      </form>
    </div>`;
  }
  const style = tone(d.status);
  let title = "Needs your decision", text = "", action = "";
  if (d.status === "RUNNING") {
    title = "No decision needed from you right now.";
    text = current ? "Now working on “" + current.title + "”." : "Checking the final result.";
    action = "Pause";
  } else if (d.status === "COMPLETED") {
    title = "Project complete — ready for your review.";
  } else if (d.status === "READY") {
    title = "Approved and ready to launch when you are.";
    action = "Start Autopilot";
  } else {
    text = reason(d);
    const outOfRetries = current && current.attempt >= d.limits?.retries;
    if (!(d.pipeline?.managed && d.status === "BLOCKED") &&
        ["INTERRUPTED","IN_PROGRESS","BLOCKED","STALLED"].includes(d.status) && !outOfRetries) action = "Resume";
  }
  const command = d.is_running ? "stop" : d.status === "READY" ? "start" : "resume";
  const id = d.is_running ? "btn-run-stop" : "btn-run-start";
  const brainstorm = ["STALLED","BLOCKED","BUDGET_EXHAUSTED","INTERRUPTED","IN_PROGRESS"].includes(d.status);
  return `<div class="decision ${style}">${icon(style)}
    <div><strong>${title}</strong>${text ? `<p>${esc(text)}</p>` : ""}</div>
    ${action || brainstorm ? `<span class="actions">
      ${action ? `<button id="${id}" class="primary" data-command="${command}">${action}</button>` : ""}
      ${brainstorm ? '<button id="btn-brainstorm">Copy brainstorm prompt</button>' : ""}
    </span>` : ""}
  </div>`;
}

async function copyBrainstorm(d) {
  const step = d.milestones?.find(m => m.status !== "DONE");
  const prompt = [
    "NEGOTIATE a safe next step for this paused project. Compare options and recommend a decision before resuming.",
    "Run: " + d.run_id, "Goal: " + d.goal, "Status: " + d.status,
    step && `Current step: ${step.id} — ${step.title}`,
    "Reason: " + (d.reason || reason(d))
  ].filter(Boolean).join("\n");
  try {
    await navigator.clipboard.writeText(prompt);
  } catch {
    const field = document.createElement("textarea");
    field.value = prompt;
    field.readOnly = true;
    field.style.cssText = "position:fixed;top:0;left:0;opacity:0";
    document.body.append(field);
    try {
      field.select();
      if (!document.execCommand("copy")) throw new Error();
    } catch {
      showToast("Clipboard unavailable. Allow clipboard access and try again.");
      return;
    } finally {
      field.remove();
      byId("btn-brainstorm")?.focus({preventScroll:true});
    }
  }
  showToast("Copied NEGOTIATE prompt.");
}

function pipelineSummary(p) {
  if (!p) return "";
  const measured = p.tokens == null ? "Token total unknown" : intVal(p.tokens).toLocaleString() + " tokens";
  const signal = p.activity;
  const name = p.verified ? "Goal verified" : p.next_action.replaceAll("_"," ");
  return `<div class="pipeline-summary" aria-live="polite">
    <strong>${p.verified ? "Goal verified" : esc(p.phase.toUpperCase())+" · "+esc(name)}</strong>
    ${signal ? `<p>T3 · ${esc(signal.actor)} · ${esc(signal.connected ? signal.phase : "Connection lost")} · ${esc(new Date(signal.updated_at).toLocaleTimeString())}</p>` : ""}
    ${p.wall_s ? `<p>${Math.ceil(p.elapsed_s)} / ${Math.ceil(p.wall_s)} s · ${measured} · Usage reported for ${intVal(p.reported)} of ${intVal(p.calls)} calls</p>` : ""}
    ${p.queue ? `<p>Queue · ${intVal(p.queue.completed)} completed · ${intVal(p.queue.waiting)} waiting · ${intVal(p.queue.blocked)} blocked</p>` : ""}
    ${p.learning ? `<p>Learning · ${intVal(p.learning.tasks)} ${intVal(p.learning.tasks) === 1 ? "task" : "tasks"} · ${p.learning.eligible === true ? "Ready for owner review" : "Policy unchanged"}</p>` : ""}
    ${typeof p.device_verified === "boolean" ? `<p>Physical device · ${p.device_verified ? "Verified" : "Evidence required"}</p>` : ""}
    ${(p.delivery||[]).map(d=>`<p>${esc(d.action)} · ${esc(d.status)} ${/^https:\/\/(github\.com|appstoreconnect\.apple\.com)\//.test(d.url||"")?`<a href="${esc(d.url)}" rel="noopener noreferrer" target="_blank">Evidence</a>`:""}</p>`).join("")}
    ${(p.criteria||[]).map(c=>`<p>${c.passed?"✓":"○"} ${esc(c.name)}</p>`).join("")}
  </div>`;
}

function hero(d) {
  const steps = Array.isArray(d.milestones) ? d.milestones : [];
  const current = steps.find(m => m.status !== "DONE");
  const done = intVal(d.milestones_done), total = intVal(d.milestones_total);
  const pct = total ? Math.min(100, Math.round(100 * done / total)) : 0;
  const checklist = steps.map(m => {
    const state = m.status === "DONE" ? "done" : m === current ? "current" : "upcoming";
    return `<li class="${state}"><i role="img" aria-label="${state}">${state === "done" ? icon("check") : ""}</i>${esc(m.title)}</li>`;
  }).join("");
  const goal = String(d.goal || "").trim().split(/(?<=[.!?])\s+|\n/)[0];
  return `<div class="row"><h2>${projectName(d)}</h2>${pill(d.status)}</div>
    <p class="host">${icon("host")} ${d.is_running ? "Running" : "Last run"} on ${esc(d.host_name)}</p>
    <p class="goal">${esc(goal)}</p>
    <div class="mission-outcome">${pipelineSummary(d.pipeline)}</div>
    ${d.pipeline?.phase === "observe" ? "" : decision(d, current)}
    ${total ? `<div class="step-label">${done} of ${total} steps complete<span>${pct}%</span></div>
      <progress aria-label="Steps complete" value="${done}" max="${total}"></progress>
      <ol class="steps ${tone(d.status)}">${checklist}</ol>` : ""}`;
}

function evidenceUrl(name) {
  const { peerUrl, runKey } = splitCompositeKey(selectedKey);
  return `${peerUrl}/api/v1/runs/${encodeURIComponent(runKey)}/evidence/${encodeURIComponent(name)}`;
}
function morningDigest(d) {
  const g = d.digest;
  // A resumed run can still have the previous stop's evidence on disk.
  if (!g || d.is_running || typeof g.next_decision !== "string" ||
      (g.status && g.status !== d.status) || (g.run_id && g.run_id !== d.run_id)) return "";
  const text = value => typeof value === "string" || typeof value === "number" ? esc(value) : "";
  const list = value => Array.isArray(value) ? value : [];
  const commitId = sha => typeof sha === "string" && /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/i.test(sha)
    ? `<span title="${text(sha)}">${text(sha.slice(0, 12))}</span>` : text(sha);
  const commits = Object.entries(g.commits && typeof g.commits === "object" ? g.commits : {})
    .map(([id, sha]) => `${text(id)} · ${commitId(sha)}`);
  const checks = list(g.tests);
  const latest = checks[checks.length - 1];
  const label = item => [text(item?.milestone) || "Final", item?.attempt && `Attempt ${text(item.attempt)}`,
    text(item?.event)].filter(Boolean).join(" · ");
  const tests = checks.map(t => [label(t), t?.total_checks != null && `${text(t.passed_checks)}/${text(t.total_checks)} passed`,
    ...list(t?.failed).map(text)].filter(Boolean).join(" · "));
  const reviews = list(g.challenge).map(r => [label(r), text(r?.reason)].filter(Boolean).join(" · "));
  const group = (title, rows) => rows.length
    ? `<dt>${title}</dt>${rows.map(row => `<dd>${row}</dd>`).join("")}` : "";
  const links = [["digest.md","Markdown"], ["digest.html","HTML source"], ["digest.json","JSON"]]
    .filter(([name]) => name === "digest.json" || d.evidence.other.includes(name))
    .map(([name, title]) => `<a href="${esc(evidenceUrl(name))}" data-evidence-link="1" target="_blank" rel="noopener">${title}</a>`).join("");
  const stats = [
    latest?.total_checks != null && `${text(latest.passed_checks)} of ${text(latest.total_checks)} checks passed`,
    g.sessions_used != null && `${text(g.sessions_used)} ${g.sessions_used === 1 ? "session" : "sessions"}`,
    g.wall_used_s != null && `${text(g.wall_used_s)} s used`
  ];
  return `<section class="panel digest" aria-labelledby="digest-title">
    <div class="row"><h3 id="digest-title">Morning Digest</h3><div class="row">${links}</div></div>
    <div class="meta">${stats.filter(Boolean).join(" · ")}</div>
    ${list(g.blockers).map(b => `<p class="blocker"><strong>Blocker ${text(g.milestone)}</strong> ${text(b)}</p>`).join("")}
    <p><strong>Next decision</strong> ${text(g.next_decision)}</p>
    ${intVal(g.observations_captured) > 0 ? `<p class="meta">Idea Hive: ${intVal(g.observations_captured)} observation${intVal(g.observations_captured) === 1 ? "" : "s"} captured during this run — <button type="button" class="plain" data-open-ideas="${esc(d.project_id || "")}">View in Idea Hive</button></p>` : ""}
    <details><summary>${icon("arrow")}Run evidence</summary><dl>
      ${group("Branch", [text(g.branch)].filter(Boolean))}${group("Commits", commits)}
      ${group("Verification", tests)}${group("CHALLENGE", reviews)}
      ${group("Living Eyes", list(g.living_eyes).map(text))}
    </dl></details>
  </section>`;
}
function result(d, hasDigest) {
  const images = Array.isArray(d.evidence?.images) ? d.evidence.images : [];
  if (images.length) {
    const url = name => evidenceUrl(name) + "?v=" + encodeURIComponent(d.evidence.image_times?.[name] || "");
    const useBlob = useAuthBlobForCurrent();
    const imgAttr = u => useBlob ? `data-auth-src="${esc(u)}"` : `src="${esc(u)}"`;
    const thumbs = images.length > 1 ? images.map((name,i) => `
      <button class="thumb" data-preview="${esc(url(name))}"><img loading="lazy" ${imgAttr(url(name))} alt="View screenshot ${i+1}"></button>`).join("") : "";
    return `<section class="panel preview">
      <div class="frame-bar"><span class="dots"></span><h3>Living Eyes</h3>
        <button class="plain" aria-label="Expand preview" data-preview="${esc(url(images[0]))}">${icon("expand")}</button>
      </div>
      <button class="capture" data-preview="${esc(url(images[0]))}"><img ${imgAttr(url(images[0]))} alt="Latest project preview"></button>
      ${thumbs ? `<div class="thumbs">${thumbs}</div>` : ""}
    </section>`;
  }
  if (!d.final_report || (hasDigest && d.digest.tests?.length)) return "";
  const checks = d.final_report.final_verify;
  const summary = checks?.total_checks != null
    ? `${esc(checks.passed_checks)} of ${esc(checks.total_checks)} final checks passed.`
    : esc(d.final_report.summary || "The final report is available for review.");
  return `<section class="panel report"><h3>Final report</h3><p>${summary}</p></section>`;
}

function renderChanges(card, data) {
  const files = Array.isArray(data.files) ? data.files : [];
  const commits = Array.isArray(data.commits) ? data.commits : [];
  const dirty_files = Array.isArray(data.dirty_files) ? data.dirty_files : [];
  const total_insertions = intVal(data.total_insertions);
  const total_deletions = intVal(data.total_deletions);
  card.hidden = !data.available || !(files.length || commits.length || dirty_files.length);
  if (card.hidden) return;
  const rows = files.map(f => `<div class="file"><code>${esc(f.path)}</code>${f.binary
    ? "<small>Binary</small>"
    : `<span class="added">+${intVal(f.insertions)}</span><span class="removed">-${intVal(f.deletions)}</span>`}</div>`);
  for (const path of dirty_files) rows.push(`<div class="file"><code>${esc(path)}</code><small>Uncommitted</small></div>`);
  const count = commits.length;
  const summary = `${files.length} file${files.length === 1 ? "" : "s"} · +${total_insertions} / -${total_deletions} · ${count}${count === 30 ? "+" : ""} commit${count === 1 ? "" : "s"}`;
  card.innerHTML = `<div class="row"><h3>What changed</h3><small>${summary}</small></div>
    ${rows.slice(0,8).join("")}
    ${rows.length > 8 ? `<div id="more-files" hidden>${rows.slice(8).join("")}</div>
      <button class="plain" aria-controls="more-files" aria-expanded="false">Show all ${rows.length} files</button>` : ""}
    ${data.diff_preview ? `<details class="diff-drawer">
      <summary>${icon("arrow")} View full diff${data.diff_truncated ? " <span>· First 64 KiB</span>" : ""}</summary>
      <pre></pre></details>` : ""}`;
  const toggle = card.querySelector("button");
  if (toggle) toggle.onclick = () => {
    const more = byId("more-files");
    more.hidden = !more.hidden;
    toggle.setAttribute("aria-expanded", String(!more.hidden));
    toggle.textContent = more.hidden ? `Show all ${rows.length} files` : "Show fewer files";
  };
  const drawer = card.querySelector(".diff-drawer");
  if (!drawer) return;
  const showDiff = () => {
    const pre = drawer.querySelector("pre");
    if (!drawer.open || pre.hasChildNodes()) return;
    pre.innerHTML = data.diff_preview.split("\n").map(line => {
      const cls = line.startsWith("@@") ? "hunk" : line.startsWith("+") ? "added" : line.startsWith("-") ? "removed" : "";
      return `<span class="${cls}">${esc(line)}</span>`;
    }).join("");
  };
  drawer.open = diffDrawerOpen;
  showDiff();
  drawer.ontoggle = () => {
    if (!drawer.isConnected) return;
    diffDrawerOpen = drawer.open;
    showDiff();
  };
}

async function loadChanges(d, request) {
  const card = root.querySelector(".changes");
  if (d.status === "CORRUPT" || d.status === "OBSERVING") {
    card.hidden = true;
    changesCache = null;
    return;
  }
  const { peerUrl, runKey } = splitCompositeKey(selectedKey);
  const key = JSON.stringify([selectedKey,d.worktree_head,d.worktree_dirty]);
  if (changesCache?.key !== key) {
    card.hidden = true;
    changesCache = {key, pending:apiGet(`/api/v1/runs/${encodeURIComponent(runKey)}/changes`, peerUrl)};
  }
  const cache = changesCache;
  if (cache.rendered) return;
  try {
    const data = await cache.pending;
    if (request !== detailRequest || cache !== changesCache) return;
    renderChanges(card, data);
    cache.rendered = true;
  } catch {
    if (cache === changesCache) changesCache = null;
  }
}

function diagnostics(d) {
  const worktree = !d.worktree_head ? "Unavailable" : d.worktree_dirty ? "Uncommitted changes" : "Clean";
  const facts = {
    "Run ID":d.run_id, "Branch":d.branch, "Current branch":d.current_branch,
    "HEAD Commit":d.worktree_head, "Worktree status":worktree,
    "Sessions":`${d.sessions_used} / ${d.sessions_limit}`,
    "Wall Time":`${Number(d.wall_used_s).toFixed(1)}s / ${d.wall_limit_s}s`
  };
  return `<dl class="facts">${Object.entries(facts).map(([k,v]) => `<div><dt>${k}</dt><dd>${esc(v || "—")}</dd></div>`).join("")}</dl>
    ${d.reason ? `<p class="record">${esc(d.reason)}</p>` : ""}
    ${d.goal ? `<h3>Full goal</h3><p>${esc(d.goal)}</p>` : ""}
    ${d.milestones ? "<h3>Milestones</h3>" : ""}
    ${(d.milestones || []).map(m => `<div class="record"><strong>${esc(m.id)} · ${esc(m.title)}</strong>
      <small>${esc(m.status)} · Attempts ${esc(m.attempt)} · ${esc(m.commit_sha || "No commit")}</small>
      ${esc(m.task)}<p>${esc(m.last_error)}</p></div>`).join("")}`;
}

// Keep live DOM (focus, scroll positions and loaded screenshots) when data is unchanged.
function update(node, html) {
  if (node.rendered === html) return;
  node.innerHTML = html;
  node.rendered = html;
}
let sseCursor = "";
let sseTimer = null;

function stopLiveStream() {
  if (sseTimer) {
    clearTimeout(sseTimer);
    sseTimer = null;
  }
  if (sseAbort) {
    try { sseAbort.abort(); } catch {}
    sseAbort = null;
  }
  sseTargetKey = "";
  sseCursor = "";
}

function fmtClimbMetric(val, unit = "") {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const num = Number(val);
  const str = Number.isInteger(num) ? String(num) : num.toFixed(2).replace(/\.?0+$/, "");
  if (!unit) return str;
  return unit === "%" ? `${str}%` : `${str} ${unit}`;
}
function fmtClimbDuration(seconds) {
  const exact = Math.max(0, Number(seconds) || 0);
  if (exact < 10) return fmtClimbMetric(exact, "s");
  const sec = Math.round(exact);
  if (sec < 60) return `${sec} s`;
  const m = Math.floor(sec / 60), r = sec % 60;
  return r ? `${m} min ${r} s` : `${m} min`;
}
function climbAuthorColor(author) {
  const low = String(author || "").toLowerCase();
  if (low === "astra") return "var(--climb-astra)";
  if (low === "neon") return "var(--climb-neon)";
  return "var(--green)";
}
function climbAuthorGlyph(author) {
  const low = String(author || "").toLowerCase();
  if (low === "astra") return "●";
  if (low === "neon") return "◆";
  return "■";
}
function climbOutcomeLabel(outcome) {
  const map = {
    kept: "Kept",
    regression: "Regression",
    noise: "Below threshold",
    guard: "Guard failed",
    challenge: "Reviewer veto",
    infra: "Infra error",
    interrupted: "Interrupted",
  };
  return map[String(outcome || "").toLowerCase()] || String(outcome || "Unknown");
}
function climbStatusTone(status) {
  const low = String(status || "").toLowerCase();
  if (["running", "active", "in_progress", "verifying", "completed", "verified", "kept", "target"].includes(low)) return "good";
  if (["paused", "ready", "awaiting_decision", "finished"].includes(low)) return "ready";
  return "attention";
}
function climbControlActionsFor(climb) {
  if (climb?.decision || (climb?.pending && climb.pending !== "resume")) return [];
  const low = String(climb?.status || "").toLowerCase();
  if (["running", "active", "verifying", "in_progress"].includes(low)) {
    return [
      { action: "pause", label: "Pause", desc: "Pause at the next safe boundary (does not extend the time budget)." },
      { action: "finish", label: "Finish & verify best", desc: "Stop new trials and run final holdout/CHALLENGE verification on the best version." },
      { action: "cancel", label: "Cancel", desc: "Stop processes, keep history, and run no further tests." },
    ].filter(a => a.action !== "finish" || (!climb.verifying && low !== "verifying"));
  }
  if (low === "paused" || (low === "interrupted" && climb.reason === "paused")) {
    return [
      { action: "resume", label: "Resume", primary: true, desc: "Re-validate project registration and resume from the last durable checkpoint." },
      { action: "cancel", label: "Cancel", desc: "Cancel this climb mission while keeping full history." },
    ];
  }
  if (low !== "completed" || climb.verified !== true) return [];
  return [
    { action: "keep", label: "Keep branch for review", primary: true, desc: "Record keep decision for review (never auto-merges into main)." },
    { action: "discard", label: "Discard proposal", desc: "Record discard decision (never deletes history automatically)." },
  ];
}
function buildClimbSvg(climb, state) {
  const obj = climb.objective || {};
  const unit = obj.unit || "";
  const direction = obj.direction === "min" ? "min" : "max";
  const trials = Array.isArray(climb.trials) ? climb.trials : [];
  const baseline = typeof climb.baseline === "number" ? climb.baseline : null;
  const target = typeof obj.target === "number" ? obj.target : null;
  const compact = window.innerWidth < 650;
  const W = compact ? 350 : 680, padL = 60, padR = 26, yTop = 18, yBot = 158, yMissing = 188, yAxisLbl = 216;

  const nums = [];
  if (baseline !== null) nums.push(baseline);
  if (target !== null) nums.push(target);
  for (const t of trials) {
    if (typeof t.score === "number") nums.push(t.score);
    if (typeof t.before === "number") nums.push(t.before);
    if (typeof t.after === "number") nums.push(t.after);
  }
  let vMin = nums.length ? Math.min(...nums) : 0;
  let vMax = nums.length ? Math.max(...nums) : 100;
  if (vMin === vMax) { vMin -= 5; vMax += 5; }
  const span = vMax - vMin;
  vMin -= span * 0.08;
  vMax += span * 0.08;
  if (unit === "%" && nums.every(x => x >= 0 && x <= 100)) {
    vMin = Math.max(0, vMin);
    vMax = Math.min(100, vMax);
  }
  const yFor = val => {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return yMissing;
    const ratio = (Number(val) - vMin) / (vMax - vMin);
    return Number((yBot - ratio * (yBot - yTop)).toFixed(1));
  };

  let cum = 0;
  const cumTimes = trials.map(t => { cum += Math.max(0, Number(t.elapsed_s) || 0); return cum; });
  const maxTime = Math.max(0.001, cum);
  const count = Math.max(1, trials.length);
  const xFor = idx => {
    if (idx <= 0) return padL;
    if (state.xAxis === "time") {
      return Number((padL + (cumTimes[idx - 1] / maxTime) * (W - padL - padR)).toFixed(1));
    }
    return Number((padL + (idx / count) * (W - padL - padR)).toFixed(1));
  };

  let html = "";
  for (let k = 0; k <= 4; k++) {
    const tv = vMin + (k / 4) * (vMax - vMin);
    const ty = yFor(tv);
    html += `<text x="0" y="${ty + 4}">${esc(fmtClimbMetric(tv, ""))}</text>`;
    html += `<path d="M${padL - 8} ${ty}H${W - padR}" stroke="var(--line)" stroke-width="1"/>`;
  }
  if (target !== null) {
    const gy = yFor(target);
    html += `<path d="M${padL - 8} ${gy}H${W - padR}" stroke="var(--climb-good)" stroke-width="1.5" stroke-dasharray="5 4"/>`;
  }
  html += `<path d="M${padL - 8} ${yMissing}H${W - padR}" stroke="var(--line)" stroke-dasharray="2 3" stroke-width="1"/>`;
  html += `<text x="0" y="${yMissing + 4}">No score</text>`;
  html += `<text x="${padL}" y="${yAxisLbl}" text-anchor="middle">Start</text>`;

  if (baseline !== null) {
    let bestSoFar = baseline;
    let dPath = `M${padL} ${yFor(baseline)}`;
    trials.forEach((t, idx) => {
      if (typeof t.after === "number") bestSoFar = t.after;
      dPath += `H${xFor(idx + 1)}V${yFor(bestSoFar)}`;
    });
    html += `<path d="${dPath}" fill="none" stroke="var(--ink)" stroke-width="2.1" stroke-linejoin="round"/>`;
    html += `<circle cx="${padL}" cy="${yFor(baseline)}" r="4" fill="var(--ink)" stroke="none"/>`;
  }

  const tickGap = state.xAxis === "time" ? 51 : 26;
  let previousTick = padL;
  trials.forEach((t, idx) => {
    const tNum = Number(t.trial || (idx + 1));
    const cx = xFor(idx + 1);
    const hasScore = typeof t.score === "number";
    const cy = hasScore ? yFor(t.score) : yMissing;
    const authorLow = String(t.author || "").toLowerCase();
    const color = climbAuthorColor(authorLow);
    const active = tNum === state.selectedTrial;
    const dim = state.focusAuthor && authorLow !== state.focusAuthor && !active;
    const outcome = String(t.outcome || "").toLowerCase();
    const isKept = outcome === "kept";
    const isFailedCheck = !hasScore || ["guard", "challenge", "infra", "interrupted"].includes(outcome);
    const shape = authorLow === "astra"
      ? `<circle r="5.6" fill="${color}" stroke="none"/>`
      : authorLow === "neon"
        ? `<path d="M0 -7L7 0 0 7 -7 0Z" fill="${color}" stroke="none"/>`
        : `<rect x="-5.5" y="-5.5" width="11" height="11" fill="${color}" stroke="none"/>`;
    let overlay = "";
    if (!isKept && isFailedCheck) {
      overlay = `<path d="M-3 -3L3 3M-3 3L3 -3" stroke="var(--white)" stroke-width="1.8"/>`;
    } else if (!isKept) {
      overlay = `<circle r="2.8" fill="var(--white)" stroke="none"/>`;
    }
    html += `<g transform="translate(${cx} ${cy})" opacity="${dim ? 0.22 : 1}">`;
    if (active) html += `<circle r="11" fill="none" stroke="var(--ink)" stroke-width="1.6"/>`;
    html += `${shape}${overlay}</g>`;
    const xLbl = state.xAxis === "time" ? fmtClimbDuration(cumTimes[idx]) : String(tNum);
    const last = idx === trials.length - 1;
    if (cx - previousTick >= tickGap && (last || W - padR - cx >= tickGap)) {
      html += `<text x="${cx}" y="${yAxisLbl}" text-anchor="middle" font-weight="${active ? 700 : 400}">${esc(xLbl)}</text>`;
      previousTick = cx;
    }
    const hitX = (cx + xFor(idx)) / 2;
    const hitW = (last ? W : (cx + xFor(idx + 2)) / 2) - hitX;
    const titleTxt = `Trial #${tNum} · ${t.author || "agent"} · ${hasScore ? fmtClimbMetric(t.score, unit) : "No score"} · ${climbOutcomeLabel(outcome)}`;
    html += `<rect class="climb-hit" data-climb-trial="${tNum}" x="${hitX}" y="0" width="${hitW}" height="224"><title>${esc(titleTxt)}</title></rect>`;
  });

  const dirLabel = direction === "min" ? "Lower is better." : "Higher is better.";
  return `<svg class="climb-chart" viewBox="0 0 ${W} 226" role="img" aria-label="Optimization trajectory in ${esc(unit || obj.metric || "units")}. ${dirLabel} Full values are in the table below.">${html}</svg>`;
}
function renderClimbEfficiency(climb, selected) {
  const stats = climb.efficiency;
  if (!stats || !Number.isInteger(stats.calls)) return "";
  const number = n => Number.isFinite(n) ? n.toLocaleString("en-US", {maximumFractionDigits:2}) : "Unknown";
  const complete = stats.calls > 0 && stats.reported === stats.calls && Number.isFinite(stats.tokens);
  const unit = climb.objective?.unit || "";
  const rows = (stats.points || []).filter(p => Number.isInteger(p.trial));
  const measured = rows.filter(p => Number.isFinite(p.tokens) && Number.isFinite(p.score));
  const tokenMax = Math.max(1, ...measured.map(p => p.tokens));
  const scores = measured.map(p => p.score);
  const bottom = Math.min(...scores), top = Math.max(...scores);
  const description = p => [
    "#" + p.trial, p.author, number(p.tokens) + " tokens",
    Number.isFinite(p.score) ? fmtClimbMetric(p.score, unit) : "No score",
    climbOutcomeLabel(p.outcome)
  ].join(" · ");
  const chart = measured.length ? `<svg class="climb-chart" viewBox="0 0 360 170" role="img"
      aria-label="Score by trial token use. Select a trial below to inspect it.">
    <path d="M64 18H324 M64 75H324 M64 132H324" stroke="currentColor" opacity=".18" />
    <text x="50" y="${top === bottom ? 79 : 22}" text-anchor="end">${number(top)}</text>
    ${top !== bottom ? `<text x="50" y="136" text-anchor="end">${number(bottom)}</text>` : ""}
    <text x="64" y="158">0</text><text x="194" y="158" text-anchor="middle">Tokens</text>
    <text x="324" y="158" text-anchor="end">${number(tokenMax)}</text>
    ${measured.map(p => {
      const x = 64 + p.tokens / tokenMax * 260;
      const y = top === bottom ? 75 : 132 - (p.score - bottom) / (top - bottom) * 114;
      return `<g transform="translate(${x},${y})" data-climb-trial="${p.trial}" stroke="none" style="cursor:pointer" fill="${climbAuthorColor(p.author)}">
        <title>${esc(description(p))}</title>
        ${p.trial === selected?.trial ? '<circle r="10" stroke="currentColor" fill="none"/>' : ""}
        ${p.author === "neon" ? '<path d="M0 -7L7 0L0 7L-7 0Z"/>' : '<circle r="5"/>'}
        <circle class="climb-hit" r="11"/>
      </g>`;
    }).join("")}
  </svg>` : '<p class="meta">No trials with both a score and a token count.</p>';
  const buttons = rows.map(p => `<button type="button" data-climb-trial="${p.trial}" aria-pressed="${p.trial === selected?.trial}" aria-label="${esc(description(p))}">${climbAuthorGlyph(p.author)} #${p.trial} · ${number(p.tokens)}</button>`).join("");
  const roles = (stats.by_role || []).map(r => `<div class="climb-head"><span>${esc(r.author)} · ${esc(r.role)}</span><span>${number(r.tokens)} tokens · ${number(r.reported)}/${number(r.calls)} calls reported</span></div>`).join("");
  const point = rows.find(p => p.trial === selected?.trial);
  return `<section class="climb-detail" aria-label="Token use">
    <h4>Token use · ${esc(stats.policy)} context</h4>
    <p>${number(stats.reported)}/${number(stats.calls)} calls reported · ${complete ? number(stats.tokens) + " total tokens" : number(stats.known_tokens) + " known tokens · Total unknown"}</p>
    <p class="meta">Tokens per verified success · ${complete && stats.verified_successes > 0 && climb.verified ? number(stats.tokens_per_success) : "Unknown"} · Cost ${Number.isFinite(stats.cost_usd) ? "$" + stats.cost_usd.toFixed(4) : "unknown"}</p>
    <strong>${esc(climb.objective?.metric || "Score")} ${esc(unit)} by trial token use</strong>
    ${chart}
    <div class="climb-tags">${buttons}</div>
    ${point ? `<p>${esc(description(point))}</p>` : ""}
    <p class="meta">Trials missing a score or token count stay off the plot. Totals include reviews and failed calls.</p>
    ${roles}
    <p class="meta">Roles have different costs. A single run cannot establish savings.</p>
  </section>`;
}

function renderAppPerformance(climb, trial) {
  const best = climb.app_performance;
  if (!best) return "";
  const sample = trial ? trial.app_performance : best;
  const rows = [["Baseline", climb.app_baseline], ["Best", best],
                ...(trial ? [["Trial " + trial.trial, sample]] : []), ["Holdout", climb.app_holdout]]
    .filter(([, p]) => p);
  const target = climb.objective?.target;
  const scale = Math.max(1, Number(target) || 0, ...rows.map(([, p]) => p.p95_ms));
  const pct = x => Math.max(0, Math.min(100, 100 * x / scale));
  const ms = x => esc(fmtClimbMetric(x, "ms"));
  const value = (x, unit) => Number.isFinite(x) ? esc(fmtClimbMetric(x, unit)) : "No data";
  const bars = rows.map(([name, p]) => `<div class="perf-row">
    <strong>${esc(name)}</strong>
    <div class="perf-track" aria-hidden="true">
      <i style="width:${pct(p.p95_ms)}%"></i><b style="width:${pct(p.p50_ms)}%"></b>
      ${Number.isFinite(target) ? `<span style="left:${pct(target)}%"></span>` : ""}
    </div>
    <span>p50 ${ms(p.p50_ms)} · p95 ${ms(p.p95_ms)}</span>
  </div>`).join("");
  const names = {app_chat:"Chat", app_chart:"Charts", app_start:"Startup", app_latency:"Response time"};
  const sources = {host_sandbox:"Mac sandbox", physical_device:"Physical device", simulator:"Simulator"};
  return `<section class="climb-detail" aria-label="App performance">
    <h4>App performance · ${esc(names[best.scenario] || "Latency")}</h4>
    <p class="meta">Median and p95 · Lower is better${Number.isFinite(target) ? " · Target " + ms(target) : ""}</p>
    ${bars}
    ${sample ? `<p><strong>${esc(sources[sample.source] || "Measurement")}</strong> · ${esc(sample.samples)} samples · ${sample.verified && sample.source === "physical_device" ? "Verified on device" : "Device verification pending"}</p>
    <p>${Object.entries(sample.phases_ms || {}).map(([k,v]) => esc(k) + " " + ms(v)).join(" · ")}</p>
    <p class="meta">Memory ${value(sample.memory_mb, "MB")} · Hitches ${value(sample.hitches_ms_per_min,"ms/min")} · Energy ${value(sample.energy,"")}</p>` : "<p>Selected trial has no measurements.</p>"}
    ${climb.app_holdout ? `<small>${esc(sources[climb.app_holdout.source] || "Measurement")} holdout · ${ms(climb.app_holdout.p95_ms)} · ${climb.verified ? "Objective verified" : "Unverified"}</small>` : ""}
  </section>`;
}

function renderReviewChecks(climb, selected) {
  const checks = Array.isArray(climb.review_checks) ? climb.review_checks : [];
  if (!checks.length) return "";
  const item = checks.find(c => c.trial === selected?.trial) || (!selected && checks[checks.length-1]);
  if (!item) return "";
  const previous = checks.find(c => c.trial === item.repair_of);
  const next = checks.find(c => c.repair_of === item.trial);
  const pending = next && !climb.trials?.some(t => t.trial === next.trial);
  const cases = Array.isArray(item.cases) ? item.cases : [];
  const passed = item.evidence === "passed";
  const evidence = {passed:"Public checks passed", reproduced:"Regression reproduced",
                    unconfirmed:"Veto not reproduced", unavailable:"Check unavailable"}[item.evidence] || "Pending";
  const who = actor => actor === "astra" ? "Astra" : actor === "neon" ? "Neon" : "Unknown";
  const verdict = {veto:"Veto", approved:"Approved", unavailable:"No verdict"}[item.verdict] || "No verdict";
  const nav = (n, title) => n ? `<button type="button" data-climb-trial="${esc(n)}">${title} #${esc(n)}</button>` : "";
  const action = value => value === "chat" ? "conversation" : String(value).replaceAll("_"," ");
  const line = c => `<li>“${esc(c.message)}”<br><small>Expected ${esc(action(c.expected ?? "chat"))} · Got ${esc(action(c.actual))}</small></li>`;
  const groups = new Map();
  for (const c of cases) {
    const key = JSON.stringify([c.expected ?? "chat", c.actual]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(c);
  }
  const examples = Array.from(groups.values(), ([first, ...others]) =>
    `<ul>${line(first)}</ul>` + (others.length
      ? `<details><summary>More examples (${others.length})</summary><ul>${others.map(line).join("")}</ul></details>`
      : "")).join("");
  return `<section class="review-check" aria-label="Review and repair">
    <div class="climb-head"><strong>Review · #${esc(item.trial)}</strong>
    <span>${who(item.author)} → ${who(item.reviewer)} · ${esc(verdict)}</span></div>
    <strong>${esc(evidence)}</strong>${item.veto_code && !(item.veto_code === "regression" && item.evidence === "reproduced") ? " · " + esc(item.veto_code.replaceAll("_"," ")) : ""}
    ${previous && passed && item.outcome === "kept" ? `<p>Repair accepted after a fresh review of the revised code.</p>` : ""}
    ${examples}
    ${item.evidence === "unconfirmed" ? "<p>The change is blocked. Inspect the objection on the Mac.</p>" : ""}
    ${!next && item.outcome !== "kept" && climb.status === "BLOCKED" && climb.reason === "repair_limit" ? "<p>No approved trial or time left for a repair.</p>" : ""}
    ${(previous || next) && climb.status === "BLOCKED" && climb.reason === "repair_failed" ? "<p>The repair failed verification. The previous best is unchanged.</p>" : ""}
    ${pending ? `<p>Repair #${esc(next.trial)} in progress</p>` : ""}
    ${previous || (next && !pending) ? `<div class="climb-tags">${nav(previous?.trial,"Original trial")}${nav(next?.trial,"Repair")}</div>` : ""}
  </section>`;
}

function renderClimbSection() {
  const box = root.querySelector(".climb-panel");
  if (!box) return;
  const climb = currentDetail?.climb;
  if (!climb || typeof climb !== "object") {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const obj = climb.objective || {};
  const unit = obj.unit || "";
  const metric = obj.metric || "metric";
  const gainUnit = unit === "%" ? "pp" : unit;
  const direction = obj.direction === "min" ? "min" : "max";
  const trials = Array.isArray(climb.trials) ? climb.trials : [];
  const agents = Array.isArray(climb.agents) ? climb.agents : [];
  const seq = Number(climb.seq || 0);
  if (seq >= climbUiState.lastSeq) {
    climbUiState.lastSeq = seq;
    if (!climbUiState.lastUpdatedAt) climbUiState.lastUpdatedAt = new Date().toTimeString().slice(0, 8);
  }
  if (climbUiState.pendingAction && climbUiState.pendingAction.seq !== seq) {
    climbUiState.pendingAction = null;
  }
  const trialNums = trials.map((t, i) => Number(t.trial || (i + 1)));
  if (!trialNums.includes(climbUiState.selectedTrial)) {
    climbUiState.selectedTrial = trialNums.length ? trialNums[trialNums.length - 1] : null;
  }

  const baseline = typeof climb.baseline === "number" ? climb.baseline : null;
  const best = typeof climb.best === "number" ? climb.best : null;
  let gainText = "No gain yet";
  if (baseline !== null && best !== null) {
    const rawDelta = direction === "min" ? (baseline - best) : (best - baseline);
    if (Math.abs(rawDelta) > 1e-9) {
      const pct = unit !== "%" && baseline !== 0 ? ` (${Math.abs((rawDelta / baseline) * 100).toFixed(1)}%)` : "";
      const sign = rawDelta > 0 ? "+" : "-";
      gainText = `${sign}${fmtClimbMetric(Math.abs(rawDelta), gainUnit)}${pct} ${direction === "min" ? "faster" : "gain"}`;
    }
  } else {
    gainText = "Waiting for baseline";
  }

  const wallS = Math.max(1, Number(obj.wall_s) || 1800);
  const elapsedS = Math.max(0, Number(climb.elapsed_s) || 0);
  const maxTrials = Number(obj.max_trials) || trials.length || 8;
  const dirSym = direction === "min" ? "≤" : "≥";
  const targetBadge = obj.target != null ? `Target ${dirSym} ${fmtClimbMetric(obj.target, unit)}` : (direction === "min" ? "Minimize" : "Maximize");
  const confirmedTarget = climb.verified && climb.holdout != null && obj.target != null &&
    (direction === "min" ? climb.holdout <= obj.target : climb.holdout >= obj.target);
  const stateText = climb.decision === "keep" ? "Kept for review" : climb.decision === "discard" ? "Discarded" :
    climb.verifying ? "Final verification" : String(climb.status || "unknown").toLowerCase().replaceAll("_", " ");
  const reason = climb.reason === "target" ? (confirmedTarget ? "target confirmed" : "") :
    String(climb.reason || "").replaceAll("_", " ");
  const verifiedBadge = climb.verified
    ? `<span class="pill good">Verified${climb.holdout != null ? " · Holdout " + esc(fmtClimbMetric(climb.holdout, unit)) : ""}</span>`
    : (climb.holdout != null ? `<span class="pill ready">Holdout ${esc(fmtClimbMetric(climb.holdout, unit))}</span>` : "");

  const authorSet = new Set();
  for (const a of (obj.authors || [])) authorSet.add(String(a).toLowerCase());
  for (const a of agents) if (a?.author) authorSet.add(String(a.author).toLowerCase());
  for (const t of trials) if (t?.author) authorSet.add(String(t.author).toLowerCase());
  const authorsList = Array.from(authorSet).filter(Boolean);

  const selTrial = trials.find((t, i) => Number(t.trial || (i + 1)) === climbUiState.selectedTrial) || null;
  let inspectorHtml = '<div class="climb-detail"><p class="meta">No trials recorded yet. Waiting for the first hypothesis.</p></div>';
  if (selTrial) {
    const tNum = Number(selTrial.trial || climbUiState.selectedTrial);
    const tAuthor = String(selTrial.author || "agent");
    const tName = tAuthor.charAt(0).toUpperCase() + tAuthor.slice(1);
    const scoreTxt = typeof selTrial.score === "number" ? fmtClimbMetric(selTrial.score, unit) : "No score";
    const gainTxt = Number(selTrial.gain) ? ` · gain ${fmtClimbMetric(selTrial.gain, gainUnit)}` : "";
    const spreadTxt = selTrial.spread != null ? " · Spread " + esc(fmtClimbMetric(selTrial.spread, gainUnit)) : "";
    const revTxt = selTrial.reviewer ? ` · Reviewer: ${esc(selTrial.reviewer)}` : "";
    const filesTxt = selTrial.changed_files != null ? ` · ${intVal(selTrial.changed_files)} file${intVal(selTrial.changed_files) === 1 ? "" : "s"}` : "";
    inspectorHtml = `<div class="climb-detail">
      <div aria-live="polite">
        <div class="climb-head">
          <strong>Trial #${tNum} · ${esc(tName)}</strong>
          <span><strong>${esc(climbOutcomeLabel(selTrial.outcome))}</strong> · ${esc(scoreTxt)}</span>
        </div>
        <p>${esc(selTrial.hypothesis || "No hypothesis recorded.")}</p>
        <small class="meta">Best: ${esc(fmtClimbMetric(selTrial.before, unit))} → ${esc(fmtClimbMetric(selTrial.after, unit))}${esc(gainTxt)} · ${esc(fmtClimbDuration(selTrial.elapsed_s))}${spreadTxt}${filesTxt}${revTxt}</small>
      </div>
      ${trials.length > 1 ? `<input class="climb-slider" type="range" aria-label="Select trial to inspect" min="1" max="${trials.length}" value="${trials.indexOf(selTrial) + 1}">` : ""}
    </div>`;
  }

  const totalAgentGain = agents.reduce((s, a) => s + Math.max(0, Number(a?.gain) || 0), 0);
  const totalAgentTime = elapsedS;
  const agentsHtml = agents.length
    ? agents.map(a => {
        const aName = String(a.author || "agent");
        const cap = aName.charAt(0).toUpperCase() + aName.slice(1);
        const gainVal = Number(a.gain) || 0;
        const pctW = totalAgentGain > 0 ? Math.max(0, Math.min(100, (Math.max(0, gainVal) / totalAgentGain) * 100)) : 0;
        const kept = intVal(a.kept), valid = intVal(a.valid), attempts = intVal(a.attempts), infra = intVal(a.infra);
        const medTxt = kept > 0 ? fmtClimbMetric(a.median_gain, gainUnit) : "No data";
        const timePct = totalAgentTime > 0 ? `${Math.round(((Number(a.elapsed_s) || 0) / totalAgentTime) * 100)}%` : "No data";
        return `<div class="climb-stat">
          <strong><span style="color:${climbAuthorColor(aName)}">${climbAuthorGlyph(aName)}</span> ${esc(cap)}</strong>
          <div class="climb-track"><div style="width:${pctW.toFixed(1)}%;background:${climbAuthorColor(aName)}"></div></div>
          <b>${esc(fmtClimbMetric(gainVal, gainUnit))}</b>
          <small>Kept ${valid ? kept + "/" + valid : "—"} resolved (${attempts} started, ${infra} infra, ${intVal(a.interrupted)} interrupted) · Median ${esc(medTxt)} · ${esc(fmtClimbDuration(a.elapsed_s))} (${timePct} of run) · ${intVal(a.reviews)} reviews, ${intVal(a.vetoes)} vetoes</small>
        </div>`;
      }).join("")
    : '<p class="meta">No agent statistics yet.</p>';

  const actions = currentDetail?.pipeline?.managed ? [] : climbControlActionsFor(climb);
  let confirmHtml = "";
  if (climbUiState.pendingAction) {
    const spec = actions.find(a => a.action === climbUiState.pendingAction.action);
    if (spec) {
      confirmHtml = `<div class="climb-confirm" role="region" aria-label="Confirm climb action">
        <div><strong>Confirm: ${esc(spec.label)}</strong> (state #${seq})<br>${esc(spec.desc)}</div>
        <div class="actions">
          <button type="button" class="primary" data-climb-confirm="${esc(spec.action)}">Confirm ${esc(spec.label)}</button>
          <button type="button" data-climb-abort="1">Cancel</button>
        </div>
      </div>`;
    }
  }
  const controlsHtml = `<div class="climb-controls">
    ${actions.map(a => `<button type="button" class="${a.primary ? "primary" : ""}" data-climb-action="${esc(a.action)}">${esc(a.label)}</button>`).join("")}
    <button type="button" class="plain" data-climb-refresh="1">Refresh snapshot</button>
  </div>${confirmHtml}`;

  const tableRows = trials.map((t, i) => `<tr>
    <td>${intVal(t.trial || (i + 1))}</td>
    <td>${esc(t.author || "—")}</td>
    <td>${typeof t.score === "number" ? esc(fmtClimbMetric(t.score, unit)) : "No score"}</td>
    <td>${esc(fmtClimbMetric(t.after, unit))}</td>
    <td>${esc(fmtClimbMetric(t.gain, gainUnit))}</td>
    <td>${esc(climbOutcomeLabel(t.outcome))}</td>
    <td>${esc(fmtClimbDuration(t.elapsed_s))}</td>
    <td>${t.changed_files != null ? intVal(t.changed_files) : "—"}</td>
    <td>${esc(t.reviewer || "—")}</td>
    <td>${esc(t.hypothesis || "—")}</td>
  </tr>`).join("") || '<tr><td colspan="10">No trials yet.</td></tr>';

  const html = `
    <div class="climb-head">
      <div>
        <h3>Hill Climbing · ${esc(metric)}</h3>
        <div class="meta">Profile: ${esc(obj.profile || "default")} · ${esc(obj.sampling || "fixed_baseline")} · ${direction === "min" ? "Lower is better" : "Higher is better"} · State #${seq}${climbUiState.lastUpdatedAt ? " · Updated " + esc(climbUiState.lastUpdatedAt) : ""}</div>
      </div>
      <div class="row" style="gap:6px">
        <span class="pill ${climbStatusTone(climb.status)}">${esc(stateText)}${reason ? " · " + esc(reason) : ""}</span>
        ${verifiedBadge}
      </div>
    </div>
    <div class="climb-summary">
      <strong>${esc(fmtClimbMetric(baseline, unit))} → ${esc(fmtClimbMetric(best, unit))}</strong>
      <span class="climb-gain">${esc(gainText)}</span>
    </div>
    <div class="meta" style="margin-top:0">
      <span>${trials.length} / ${maxTrials} trials · ${esc(fmtClimbDuration(elapsedS))} / ${esc(fmtClimbDuration(wallS))}</span>
      ${climb.active_author ? `<span>Active: <strong>${esc(climb.active_author)}</strong></span>` : ""}
    </div>
    <progress aria-label="Climb wall time used" max="${wallS}" value="${Math.min(wallS, elapsedS)}" style="margin:6px 0 10px"></progress>
    <div class="climb-head">
      <div class="climb-tags">
        <span><i class="climb-legend-line"></i>Kept best</span>
        <span><i class="climb-legend-line climb-legend-goal"></i>${esc(targetBadge)}</span>
        <span>× Failed check / error</span>
        <span>○ Below threshold</span>
      </div>
      <div class="climb-tags" aria-label="X-axis mode">
        <button type="button" data-climb-xaxis="trial" aria-pressed="${climbUiState.xAxis === "trial"}">By trial</button>
        <button type="button" data-climb-xaxis="time" aria-pressed="${climbUiState.xAxis === "time"}">By time</button>
      </div>
    </div>
    ${climb.strategy?.report?.length ? `<details class="climb-study" ${climbUiState.studyOpen ? "open" : ""}>
      <summary>${icon("arrow")} Strategy study · ${intVal(climb.strategy.options?.length)} options</summary>
      ${climb.strategy.report.map(line => `<p class="meta">${esc(line)}</p>`).join("")}</details>` : ""}
    ${buildClimbSvg(climb, climbUiState)}
    <div class="climb-tags" aria-label="Highlight author trials">
      <button type="button" data-climb-author="" aria-pressed="${climbUiState.focusAuthor === ""}">All authors</button>
      ${authorsList.map(a => {
        const cap = a.charAt(0).toUpperCase() + a.slice(1);
        return `<button type="button" data-climb-author="${esc(a)}" aria-pressed="${climbUiState.focusAuthor === a}"><span style="color:${climbAuthorColor(a)}">${climbAuthorGlyph(a)}</span> ${esc(cap)}</button>`;
      }).join("")}
    </div>
    ${inspectorHtml}
    ${renderReviewChecks(climb, selTrial)}
    ${renderAppPerformance(climb, selTrial)}
    ${renderClimbEfficiency(climb, selTrial)}
    <h4>Agent contributions</h4>
    <small class="meta" style="display:block">Total kept gain in this mission (order and task difficulty influence attribution; no global winner).</small>
    ${agentsHtml}
    ${controlsHtml}
    <details class="climb-table-wrap" ${climbUiState.tableOpen ? "open" : ""}>
      <summary>${icon("arrow")} Full trials table (${trials.length})</summary>
      <table class="climb-table">
        <thead><tr><th>#</th><th>Author</th><th>Score</th><th>Best</th><th>Gain</th><th>Outcome</th><th>Time</th><th>Files</th><th>Reviewer</th><th>Hypothesis</th></tr></thead>
        <tbody>${tableRows}</tbody>
      </table>
    </details>`;
  update(box, html);
  const study = box.querySelector(".climb-study");
  if (study) study.ontoggle = () => { if (study.isConnected) climbUiState.studyOpen = study.open; };
  const tbl = box.querySelector(".climb-table-wrap");
  if (tbl) tbl.ontoggle = () => { if (tbl.isConnected) climbUiState.tableOpen = tbl.open; };
}
async function refreshClimbOnly() {
  if (!selectedKey) return;
  const key = selectedKey, state = climbUiState;
  const { peerUrl, runKey } = splitCompositeKey(selectedKey);
  try {
    const res = await apiGet(`/api/v1/runs/${encodeURIComponent(runKey)}/climb`, peerUrl);
    if (res && res.climb && currentDetail && key === selectedKey && state === climbUiState && Number(res.climb.seq) >= state.lastSeq) {
      currentDetail.climb = res.climb;
      climbUiState.lastUpdatedAt = new Date().toTimeString().slice(0, 8);
      renderClimbSection();
    }
  } catch (e) {
    if (key !== selectedKey || state !== climbUiState) return;
    if (e.status === 401 || e.status === 403) {
      if (currentDetail) { currentDetail.climb = null; currentDetail.pipeline = null; root.querySelector(".mission-outcome")?.replaceChildren(); }
      resetClimbUiState();
      renderClimbSection();
    }
  }
}

function renderLiveFeed() {
  const box = root.querySelector(".live-feed");
  if (!box) return;
  if (!currentDetail?.is_running || !liveActivity.length) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const localTime = ts => Number.isFinite(Date.parse(ts)) ? new Date(ts).toLocaleTimeString() : "";
  const summary = ev => (ev.summary || "").replace(/\b1 updates\b/g, "1 update").replace(/\b1 tool events\b/g, "1 tool event");
  const rows = liveActivity.slice(-12).reverse().map((ev, index) => `
    <div class="live-item credited">
      <time data-live-at="${index === 0 ? esc(ev.ts || "") : ""}">${esc(localTime(ev.ts))}</time>
      <span class="badge">${esc(ev.actor)}</span>
      <span>${esc(summary(ev))}</span>
    </div>`).join("");
  update(box.querySelector(".live-feed-list"), rows);
}

setInterval(() => {
  const clock = root.querySelector(".live-feed time[data-live-at]");
  const ts = Date.parse(clock?.dataset.liveAt || "");
  if (Number.isFinite(ts)) clock.textContent = Math.max(0, Math.floor((Date.now() - ts) / 1000)) + "s ago";
}, 1000);

async function pollLiveStreamStep(ckey) {
  if (sseTargetKey !== ckey) return;
  const { peerUrl, runKey } = splitCompositeKey(ckey);
  try {
    const headers = Object.assign({ "Accept": "text/event-stream" }, authHeadersFor(peerUrl));
    if (sseCursor) headers["Last-Event-ID"] = sseCursor;
    const res = await fetch(`${peerUrl}/api/v1/runs/${encodeURIComponent(runKey)}/events?once=1`, { headers });
    if (sseTargetKey !== ckey) return;
    if (res.status === 401 && !peerUrl && IS_REMOTE_GATEWAY) {
      setLocalToken("");
      renderPairingGate("This device was revoked. Pair again to continue.");
      stopLiveStream();
      return;
    }
    if (res.status === 401 || res.status === 403) {
      if (currentDetail) { currentDetail.climb = null; currentDetail.pipeline = null; root.querySelector(".mission-outcome")?.replaceChildren(); }
      resetClimbUiState();
      renderClimbSection();
      stopLiveStream();
      return;
    }
    if (!res.ok) return;
    const text = await res.text();
    if (sseTargetKey !== ckey) return;
    for (const block of text.split("\n\n")) {
      let evName = "message";
      const dataLines = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("id:")) sseCursor = line.slice(3).trim();
        else if (line.startsWith("event:")) evName = line.slice(6).trim();
        else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
      }
      if (!dataLines.length) continue;
      try {
        const payload = JSON.parse(dataLines.join("\n"));
        if (evName === "revoked") {
          if (!peerUrl) { setLocalToken(""); renderPairingGate("This device was revoked. Pair again to continue."); }
          stopLiveStream();
          return;
        }
        if (evName === "permissions_changed") {
          resetClimbUiState();
          if (currentDetail) { currentDetail.climb = null; currentDetail.pipeline = null; root.querySelector(".mission-outcome")?.replaceChildren(); }
          renderClimbSection();
          showToast("Permissions changed — view cleared. Refreshing…");
          stopLiveStream();
          refreshAll();
          return;
        }
        if (evName === "climb" && payload.run_key === runKey && payload.climb) {
          const nextSeq = Number(payload.climb.seq ?? -1);
          if (currentDetail && nextSeq >= 0 && nextSeq >= climbUiState.lastSeq) {
            currentDetail.climb = payload.climb;
            climbUiState.lastSeq = Math.max(climbUiState.lastSeq, nextSeq);
            climbUiState.lastUpdatedAt = new Date().toTimeString().slice(0, 8);
            renderClimbSection();
          }
        }
        if (evName === "pipeline" && payload.run_key === runKey && currentDetail) {
          currentDetail.pipeline = payload.pipeline;
          const area = root.querySelector(".mission-outcome");
          if (area) update(area, pipelineSummary(payload.pipeline));
        }
        if (evName === "live_activity" && payload.run_key === runKey) {
          if (currentDetail) currentDetail.is_running = Boolean(payload.is_running);
          liveActivity = payload.is_running && Array.isArray(payload.live_activity) ? payload.live_activity : [];
        }
      } catch {}
    }
    renderLiveFeed();
  } catch {}
  if (sseTargetKey === ckey) {
    sseTimer = setTimeout(() => pollLiveStreamStep(ckey), currentDetail?.pipeline?.activity ? 600 : 2000);
  }
}

function connectLiveStream(ckey) {
  if (!ckey || sseTargetKey === ckey) return;
  stopLiveStream();
  sseTargetKey = ckey;
  sseCursor = "";
  pollLiveStreamStep(ckey);
}

function renderDetail(d) {
  if (d.climb && currentDetail?.climb && d.run_key === currentDetail.run_key &&
      Number(d.climb.seq) < climbUiState.lastSeq) d.climb = currentDetail.climb;
  currentDetail = d;
  liveActivity = Array.isArray(d.live_activity) ? d.live_activity : [];
  if (!root.querySelector(".hero")) {
    root.innerHTML = `<section class="panel hero"></section>
      ${d.climb ? '<section class="panel climb-panel" hidden></section>' : ""}
      <section class="panel changes" hidden></section>
      <section class="panel live-feed" hidden><div class="live-feed-head"><span>Happening Now</span><span>Live</span></div><div class="live-feed-list"></div></section>
      <details class="tech-drawer">
        <summary>${icon("arrow")} Technical details &amp; diagnostics<small></small></summary>
        <div class="diagnostics">
          <div class="metadata"></div>
          <h3>Live Journal Timeline</h3><div class="timeline"></div>
          <h3>CHALLENGE &amp; Worker Logs</h3><div class="row logs"></div>
          <pre class="log-view" hidden></pre>
        </div>
      </details>`;
    root.querySelector(".climb-panel")?.before(root.querySelector(".live-feed"));
    const drawer = root.querySelector(".tech-drawer");
    drawer.open = techDrawerOpen;
    drawer.ontoggle = () => { if (drawer.isConnected) techDrawerOpen = drawer.open; };
  }
  update(root.querySelector(".hero"), hero(d));
  renderClimbSection();
  renderLiveFeed();
  const drawer = root.querySelector(".tech-drawer");
  const digest = morningDigest(d);
  if (drawer.digest !== digest) {
    root.querySelector(".digest")?.remove();
    (root.querySelector(".climb-panel") || root.querySelector(".hero")).insertAdjacentHTML("afterend", digest);
    drawer.digest = digest;
  }
  const preview = result(d, !!digest);
  if (drawer.preview !== preview) {
    root.querySelector(".preview,.report")?.remove();
    root.querySelector(".changes").insertAdjacentHTML("beforebegin", preview);
    drawer.preview = preview;
    hydrateAuthImages(root.querySelector(".preview"));
  }
  drawer.querySelector("small").textContent = `${intVal(d.journal_entries)} events`;
  update(drawer.querySelector(".metadata"), diagnostics(d));
  const events = (d.journal || []).slice().reverse().map(e => `
    <div class="event"><time>#${esc(e.seq)} · ${esc((e.ts || "").slice(11,19))}</time>
      <strong>${esc(e.event)}</strong> ${esc(e.milestone)} ${esc(e.note)}</div>`).join("");
  update(drawer.querySelector(".timeline"), events || "No events yet.");
  const logs = [...(d.evidence?.challenges || []), ...(d.evidence?.worker_logs || [])];
  update(drawer.querySelector(".logs"), logs.map(name =>
    `<button class="log-btn" aria-pressed="${activeLogName === name}" data-log="${esc(name)}">${esc(name)}</button>`
  ).join("") || "No logs yet.");
}

function renderPairingGate(message = "") {
  stopLiveStream();
  byId("runs-list").replaceChildren();
  const existingForm = byId("pair-gate-form");
  if (existingForm) {
    if (message) byId("pair-gate-err").textContent = message;
    return;
  }
  root.innerHTML = `<section class="panel pair-gate">
    <h2>Pair this device</h2>
    <p class="goal" style="margin:10px 0 14px">Enter the single-use pairing code generated on your Nestra host (<code>nestra pair</code> or Nodes → Create code).</p>
    <form id="pair-gate-form">
      <label for="inp-gate-code">Pairing code</label>
      <input id="inp-gate-code" required placeholder="XXXX-XXXX-XXXX-XXXX" autocomplete="off">
      <label for="inp-gate-label">Device name</label>
      <input id="inp-gate-label" placeholder="Phone / Laptop" value="Browser">
      <p id="pair-gate-err" role="alert" style="color:#993E20;font-size:13px">${esc(message)}</p>
      <button class="primary" style="width:100%;margin-top:8px">Pair &amp; connect</button>
    </form>
  </section>`;
  byId("pair-gate-form").onsubmit = async ev => {
    ev.preventDefault();
    const code = byId("inp-gate-code").value.trim();
    const label = byId("inp-gate-label").value.trim() || "Browser";
    byId("pair-gate-err").textContent = "";
    try {
      const res = await fetch("/api/v1/pair/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({ code, label }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.message || data.error || ("HTTP " + res.status));
      setLocalToken(data.token);
      showToast("Device paired (" + (data.scopes || []).join(", ") + ").");
      refreshAll();
    } catch (err) {
      byId("pair-gate-err").textContent = err.message;
    }
  };
}

async function chooseProject(key) {
  const request = ++detailRequest;
  if (key !== selectedKey) {
    selectedKey = key;
    currentDetail = null;
    activeLogName = "";
    techDrawerOpen = false;
    diffDrawerOpen = false;
    changesCache = null;
    liveActivity = [];
    resetClimbUiState();
    stopLiveStream();
    revokeBlobUrls();
    lightbox.close();
    root.replaceChildren();
  }
  if (!key) {
    root.innerHTML = '<section class="panel empty"><h2>Start your first project</h2><p class="goal">Add a project prepared with Nestra to begin.</p></section>';
    return;
  }
  try {
    const run = runs.find(r => (r._ckey || r.run_key) === key);
    if (!run) return;
    const { peerUrl, runKey } = splitCompositeKey(key);
    const detail = run.status === "CORRUPT" ? run : await apiGet("/api/v1/runs/" + encodeURIComponent(runKey), peerUrl);
    if (request === detailRequest) {
      if (detail.climb) climbUiState.lastUpdatedAt = new Date().toTimeString().slice(0, 8);
      renderDetail(detail);
      loadChanges(detail, request);
      if (detail.is_running || detail.climb || detail.pipeline?.activity || detail.pipeline?.phase === "observe") connectLiveStream(key);
      else stopLiveStream();
    }
  } catch (e) {
    if (request === detailRequest) showToast("Could not update this project. Try refreshing.");
  }
}

async function refreshAll(preferredKey) {
  if (IS_REMOTE_GATEWAY && !getLocalToken()) {
    const indicator = byId("poll-indicator");
    indicator.textContent = "Pair required";
    indicator.className = "offline";
    renderPairingGate();
    return;
  }
  const request = ++listRequest;
  refreshing = true;
  const indicator = byId("poll-indicator");
  try {
    const data = await apiGet("/api/v1/runs");
    if (request !== listRequest) return;
    const combined = (data.runs || []).map(r => Object.assign({}, r, { _ckey: r.run_key, _peerUrl: "", _peerLabel: "" }));
    const peers = getPeers();
    const statuses = peers.length ? [{ label: "This node", online: true }] : [];
    await Promise.all(peers.map(async peer => {
      try {
        const pData = await apiGet("/api/v1/runs", peer.url);
        statuses.push({ label: peer.label || peer.url, online: true });
        for (const r of (pData.runs || [])) {
          combined.push(Object.assign({}, r, {
            _ckey: peer.url + "::" + r.run_key,
            _peerUrl: peer.url,
            _peerLabel: peer.label || r.host_name || "Peer",
          }));
        }
      } catch {
        statuses.push({ label: peer.label || peer.url, online: false });
      }
    }));
    if (request !== listRequest) return;
    peerStatuses = statuses;
    renderNodesBar();
    runs = combined;
    const preferred = preferredKey || selectedKey;
    const key = runs.some(r => r._ckey === preferred) ? preferred : runs[0]?._ckey;
    const pending = chooseProject(key);
    renderRuns(runs);
    await pending;
    if (request !== listRequest) return;
    indicator.textContent = "Live";
    indicator.className = "";
  } catch (e) {
    if (request !== listRequest) return;
    if (e.status === 401 && IS_REMOTE_GATEWAY) {
      setLocalToken("");
      renderPairingGate("Session unauthorized or revoked. Pair this device again.");
      return;
    }
    indicator.textContent = "Offline";
    indicator.className = "offline";
  } finally {
    if (request === listRequest) refreshing = false;
  }
}

byId("runs-list").onclick = event => {
  const card = event.target.closest("[data-key]");
  if (!card || card.dataset.key === selectedKey) return;
  chooseProject(card.dataset.key);
  renderRuns(runs);
};
root.addEventListener("input", event => {
  const slider = event.target.closest(".climb-slider");
  if (!slider || !currentDetail?.climb) return;
  const trials = Array.isArray(currentDetail.climb.trials) ? currentDetail.climb.trials : [];
  const idx = Math.max(0, Math.min(trials.length - 1, Number(slider.value) - 1));
  const hit = trials[idx];
  if (hit) {
    climbUiState.selectedTrial = Number(hit.trial || (idx + 1));
    renderClimbSection();
  }
});
root.onclick = async event => {
  const hit = event.target.closest("[data-climb-trial]");
  if (hit && currentDetail?.climb) {
    climbUiState.selectedTrial = Number(hit.dataset.climbTrial);
    renderClimbSection();
    return;
  }
  const link = event.target.closest("a[data-evidence-link]");
  if (link && useAuthBlobForCurrent()) {
    event.preventDefault();
    try {
      const { peerUrl } = splitCompositeKey(selectedKey);
      const blobUrl = await fetchBlobUrl(link.getAttribute("href"), peerUrl, "text");
      window.open(blobUrl, "_blank", "noopener");
    } catch { showToast("Unable to open evidence file."); }
    return;
  }
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.climbXaxis) {
    climbUiState.xAxis = button.dataset.climbXaxis === "time" ? "time" : "trial";
    renderClimbSection();
    return;
  }
  if (Object.hasOwn(button.dataset, "climbAuthor")) {
    const auth = button.dataset.climbAuthor || "";
    climbUiState.focusAuthor = auth;
    if (auth && currentDetail?.climb?.trials) {
      const first = currentDetail.climb.trials.find(t => String(t.author || "").toLowerCase() === auth);
      if (first) climbUiState.selectedTrial = Number(first.trial || climbUiState.selectedTrial);
    }
    renderClimbSection();
    return;
  }
  if (button.dataset.climbRefresh) {
    await refreshClimbOnly();
    showToast("Climb snapshot refreshed.");
    return;
  }
  if (button.dataset.climbAction && currentDetail?.climb) {
    climbUiState.pendingAction = { action: button.dataset.climbAction, seq: Number(currentDetail.climb.seq || 0) };
    renderClimbSection();
    return;
  }
  if (button.dataset.climbAbort) {
    climbUiState.pendingAction = null;
    renderClimbSection();
    return;
  }
  if (button.dataset.climbConfirm && currentDetail?.climb) {
    const act = button.dataset.climbConfirm;
    const seq = Number(currentDetail.climb.seq || 0);
    button.disabled = true;
    try {
      const { peerUrl, runKey } = splitCompositeKey(selectedKey);
      await apiPost(`/api/v1/runs/${encodeURIComponent(runKey)}/actions/climb`, { action: act, seq }, peerUrl);
      climbUiState.pendingAction = null;
      showToast(`Climb action "${act}" applied.`);
      await refreshClimbOnly();
      await refreshAll();
    } catch (e) {
      climbUiState.pendingAction = null;
      if (e.status === 409 && e.message === "stale_climb") {
        showToast("Climb state changed — refreshed latest snapshot. Confirm again if still needed.");
      } else {
        showToast(e.message || `Could not apply climb action "${act}".`);
      }
      await refreshClimbOnly();
      await refreshAll();
    } finally {
      button.disabled = false;
    }
    return;
  }
  if (button.id === "btn-brainstorm") return copyBrainstorm(currentDetail);
  if (button.dataset.preview) {
    const imgEl = lightbox.querySelector("img");
    if (useAuthBlobForCurrent()) {
      const { peerUrl } = splitCompositeKey(selectedKey);
      imgEl.removeAttribute("src");
      lightbox.showModal();
      lightbox.scrollTop = 0;
      try { imgEl.src = await fetchBlobUrl(button.dataset.preview, peerUrl, "image"); } catch {}
    } else {
      imgEl.src = button.dataset.preview;
      lightbox.showModal();
      lightbox.scrollTop = 0;
    }
    return;
  }
  const key = selectedKey;
  if (button.dataset.log) {
    const name = activeLogName = button.dataset.log;
    root.querySelectorAll(".log-btn").forEach(b => b.setAttribute("aria-pressed", b === button));
    const viewer = root.querySelector(".log-view");
    viewer.hidden = false;
    viewer.textContent = "Loading…";
    try {
      const { peerUrl } = splitCompositeKey(key);
      const response = await fetch(evidenceUrl(name), { headers: authHeadersFor(peerUrl) });
      if (!response.ok) throw new Error();
      const text = await response.text();
      if (key === selectedKey && name === activeLogName) viewer.textContent = text;
    } catch (e) {
      if (name === activeLogName) viewer.textContent = "Unable to open this log.";
    }
    return;
  }
  const command = button.dataset.command;
  if (!command) return;
  button.disabled = true;
  try {
    const { peerUrl, runKey } = splitCompositeKey(key);
    const res = await apiPost(`/api/v1/runs/${encodeURIComponent(runKey)}/actions/${command}`, {}, peerUrl);
    if (command === "stop") showToast(res.stopped ? "Pause requested." : "Autopilot is already stopped.");
    else showToast(res.noop ? "Project already complete." : "Autopilot started. You can close this window.");
    await refreshAll();
  } catch (e) {
    showToast(e.message === "runner_pid_unknown" ? "Pause this project where it was started."
      : e.message.includes("restarted") ? e.message
      : "Could not " + (command === "stop" ? "pause" : command) + " Autopilot. Refresh and try again.");
  } finally {
    button.disabled = false;
  }
};

lightbox.querySelector("button").onclick = () => lightbox.close();
byId("btn-refresh").onclick = () => {
  changesCache = null;
  refreshAll();
};

const form = modal.querySelector("form");
const submit = byId("btn-modal-submit");
const back = byId("btn-modal-back");
let inspection = null;
let modalRequest = 0;

const repoInput = byId("inp-repo");
const browseButton = byId("btn-browse-folders");
const browserPanel = byId("folder-browser");
let folderRequest = 0;

function closeBrowser() {
  ++folderRequest;
  browserPanel.hidden = true;
  browseButton.setAttribute("aria-expanded", "false");
}

function chooseFolder(path, review = false) {
  if (submit.disabled) return;
  repoInput.value = path;
  byId("inp-plan").value = "";
  byId("approve-error").textContent = "";
  closeBrowser();
  if (review) form.requestSubmit(submit);
  else submit.focus();
}

async function discoverPlans(request) {
  try {
    const {projects} = await apiGet("/api/discover-plans");
    if (request !== modalRequest || !modal.open || !projects.length) return;
    byId("ready-list").replaceChildren(...projects.map(project => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "ready-project";
      card.title = project.path;
      const count = project.milestones_count;
      card.innerHTML = `<span><strong>${esc(project.name)}</strong><small>${esc(project.goal)}</small></span>
        <span class="step-count">${count} ${count === 1 ? "step" : "steps"}</span>${icon("arrow")}`;
      card.onclick = () => chooseFolder(project.path, true);
      return card;
    }));
    byId("ready-projects").hidden = false;
  } catch {
    // Discovery is optional. Browsing and direct entry remain available.
  }
}

async function browseFolders(path = "") {
  const request = ++folderRequest;
  browserPanel.hidden = false;
  browseButton.setAttribute("aria-expanded", "true");
  const list = byId("folder-list"), up = byId("folder-up"), use = byId("use-folder");
  const location = byId("folder-path");
  up.disabled = use.hidden = true;
  location.textContent = location.title = path;
  list.innerHTML = "<p>Loading folders…</p>";
  try {
    const folder = await apiGet("/api/browse?path=" + encodeURIComponent(path));
    if (request !== folderRequest) return;
    location.title = folder.path;
    const trail = folder.path.slice(folder.root.lastIndexOf("/") + 1).split("/").join(" / ");
    location.innerHTML = `<bdi>${esc(trail || "/")}</bdi>`;
    up.disabled = !folder.parent;
    up.onclick = () => browseFolders(folder.parent);
    use.hidden = !folder.has_plan && !folder.is_git;
    use.onclick = () => chooseFolder(folder.path);
    list.replaceChildren(...folder.entries.map(entry => {
      const row = document.createElement("div");
      row.className = "folder-row";
      const hint = entry.has_plan ? '<span class="pill good">Plan ready</span>'
        : entry.is_git ? "<small>Git</small>" : "";
      row.innerHTML = `<button type="button" class="folder-open">${icon("folder")}
        <span class="folder-name">${esc(entry.name)}</span>${hint}${icon("arrow")}</button>`;
      row.firstElementChild.onclick = () => browseFolders(entry.path);
      if (entry.has_plan) {
        const select = document.createElement("button");
        select.type = "button";
        select.className = "folder-select";
        select.textContent = "Select";
        select.title = "Select " + entry.name;
        select.onclick = () => chooseFolder(entry.path);
        row.append(select);
      }
      return row;
    }));
    if (!folder.entries.length) list.innerHTML = "<p>No subfolders here.</p>";
    list.scrollTop = 0;
  } catch {
    if (request === folderRequest) list.innerHTML = "<p>Can’t open this folder. Check the path or enter it manually.</p>";
  }
}

browseButton.onclick = () => {
  if (browserPanel.hidden) browseFolders(repoInput.value.trim());
  else closeBrowser();
};

function showPlanStep(plan) {
  inspection = plan;
  byId("approve-error").textContent = "";
  byId("approve-title").textContent = plan ? "Review project plan" : "Add a project";
  const paths = byId("plan-paths"), review = byId("plan-review");
  paths.hidden = paths.disabled = !!plan;
  review.hidden = review.disabled = back.hidden = !plan;
  submit.textContent = plan ? "Confirm & add project" : "Review plan";
  byId("inp-runid").value = plan?.suggested_run_id || "";
  const preview = byId("plan-preview");
  preview.replaceChildren();
  if (plan) {
    const {wall_s, sessions, retries} = plan.limits;
    const scope = plan.permissions.allowed_scope;
    const access = scope.includes("worktree") ? "Unrestricted" : scope.length <= 2
      ? esc(scope.join(", ")) : `${scope.length} allowed paths`;
    preview.innerHTML = `<p>${esc(plan.goal)}</p>
      <ol class="plan-steps">${plan.milestones.map(m => `<li>${esc(m.title)}
        ${m.risk.length ? '<span class="challenge-tag">CHALLENGE</span>' : ""}</li>`).join("")}</ol>
      <p class="plan-facts">${plan.criteria.length} ${plan.criteria.length === 1 ? "criterion" : "criteria"} · ${wall_s}s · ${sessions} session${sessions === 1 ? "" : "s"} · ${retries} ${retries === 1 ? "retry" : "retries"}
        <br>Scope · ${access}</p>`;
  }
  if (modal.open) byId(plan ? "inp-runid" : "inp-repo").focus();
  modal.scrollTop = 0;
}
function resetModal() {
  ++modalRequest;
  form.reset();
  closeBrowser();
  byId("custom-plan").open = false;
  byId("ready-projects").hidden = true;
  byId("ready-list").replaceChildren();
  back.disabled = submit.disabled = false;
  showPlanStep(null);
}
byId("btn-new-approve").onclick = () => {
  resetModal();
  modal.showModal();
  discoverPlans(modalRequest);
};
modal.onclose = () => { if (!modal.open) resetModal(); };
byId("btn-modal-cancel").onclick = () => modal.close();
back.onclick = () => showPlanStep(null);
form.onsubmit = async event => {
  event.preventDefault();
  if (submit.disabled) return;
  const request = ++modalRequest;
  back.disabled = submit.disabled = true;
  byId("approve-error").textContent = "";
  try {
    if (!inspection) {
      const repo = byId("inp-repo").value.trim();
      const plan = byId("inp-plan").value.trim();
      const preview = await apiPost("/api/inspect-plan", {repo, plan});
      if (request === modalRequest && modal.open) showPlanStep(preview);
      return;
    }
    const {repo, plan_path, plan_sha256} = inspection;
    const run_id = byId("inp-runid").value.trim();
    const res = await apiPost("/api/approve", {repo, plan:plan_path, plan_sha256, run_id});
    if (request === modalRequest) modal.close();
    showToast("Project added.");
    await refreshAll(res.run_key);
  } catch (e) {
    if (request === modalRequest) byId("approve-error").textContent = e.message;
  } finally {
    if (request === modalRequest) back.disabled = submit.disabled = false;
  }
};

async function renderNodesModal() {
  byId("nodes-error").textContent = "";
  byId("pair-code-out").hidden = true;
  const peersEl = byId("peers-list");
  const peers = getPeers();
  peersEl.innerHTML = peers.map((p, idx) => `
    <div class="device-row">
      <div><strong>${esc(p.label || p.url)}</strong><small>${esc(p.url)}</small></div>
      <button type="button" data-remove-peer="${idx}">Remove</button>
    </div>`).join("") || '<p class="meta">No peer nodes connected yet.</p>';
  const devEl = byId("devices-list");
  try {
    const data = await apiGet("/api/v1/devices");
    byId("pair-create-section").hidden = false;
    devEl.innerHTML = (data.devices || []).map(d => {
      const role = d.role || "custom";
      const rev = Number(d.permissions_revision || 0);
      const scopes = d.scopes || [];
      const canUpgradeOwner = d.active && role !== "owner" && scopes.includes("read") && scopes.includes("chat") && scopes.includes("decide") && !scopes.includes("code_read");
      return `
      <div class="device-row">
        <div>
          <strong>${esc(d.label)}</strong>
          <small>${esc(role)} · rev ${rev} · ${esc(scopes.join(", "))} · ${d.active ? "Active" : "Revoked"}</small>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          ${canUpgradeOwner ? `<button type="button" data-upgrade-owner="${esc(d.device_id)}" data-rev="${rev}" data-label="${esc(d.label)}" data-scopes="${esc(scopes.join(","))}">Enable code analysis</button>` : ""}
          ${d.active ? `<button type="button" data-revoke="${esc(d.device_id)}">Revoke</button>` : ""}
        </div>
      </div>`;
    }).join("") || '<p class="meta">No paired devices yet.</p>';
  } catch {
    byId("pair-create-section").hidden = IS_REMOTE_GATEWAY;
  }
}

function initSharedFolders() {
  const foldersModal = byId("shared-folders-modal");
  const foldersBody = byId("shared-folders-content");
  const foldersStatus = byId("shared-folders-status");
  const foldersButton = byId("btn-shared-folders");
  let foldersBusy = false;
  let foldersList = null;
  const folderErrors = {
    picker_busy: "Finish choosing a folder in the open Mac window first.",
    picker_timeout: "The folder window timed out. Choose a folder again.",
    picker_unavailable: "Open Mission Control in a logged-in Mac desktop session to choose a folder.",
    restricted_folder: "Choose an allowed folder inside your home folder or on a mounted drive.",
    invalid_folder: "Choose a regular folder inside your home folder or on a mounted drive.",
    unsafe_repository: "Choose the parent folder of your projects, outside a Git repository.",
    folder_not_found: "That folder moved or was removed. Choose it again.",
    folder_unavailable: "The folder is unavailable. Check the drive and Mac permissions.",
    folder_conflict: "Choose a folder with a different name that doesn’t overlap a shared location.",
    already_shared: "This folder is already shared.",
    too_many_folders: "Stop sharing a folder before adding another.",
    not_shared: "Sharing has already stopped. Refresh the list.",
    stale_preview: "The folder or sharing settings changed. Refresh and review again."
  };
  function folderAction(text, handler, primary = false) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.className = primary ? "primary" : "";
    button.onclick = handler;
    return button;
  }
  function renderFolders() {
    foldersBody.replaceChildren();
    const refresh = folderAction("Refresh", () => sharedFolderRequest("list"));
    if (!foldersList) { foldersBody.append(refresh); return; }
    const {folders, suggestions, custom_allowed} = foldersList;
    const note = text => {
      const line = document.createElement("div");
      line.textContent = text;
      foldersBody.append(line);
    };
    if (!folders.length) note("No folders are shared.");
    const rows = [...folders, ...suggestions.filter(f => f.available && (!custom_allowed || f.location === "~/Projects"))];
    for (const entry of rows) {
      const active = folders.includes(entry);
      const row = document.createElement("div");
      row.className = "shared-folder-row";
      const label = active ? "Stop sharing" : "Share…";
      const action = folderAction(label, () => sharedFolderRequest("preview", {
        action: active ? "remove" : "add", target: active ? entry.name : entry.location
      }));
      action.setAttribute("aria-label", label + " " + entry.name);
      row.innerHTML = icon("folder") + '<div><strong>' + esc(entry.name) + '</strong><small>' +
        esc(entry.location) + (entry.available ? "" : " · Unavailable") + '</small></div>';
      row.append(action);
      foldersBody.append(row);
    }
    const controls = document.createElement("div");
    controls.className = "actions";
    if (custom_allowed) {
      controls.append(folderAction("Choose folder…", () => sharedFolderRequest("choose"), true));
    } else {
      note("Folder choices are managed on this Mac.");
    }
    controls.append(refresh);
    foldersBody.append(controls);
  }
  function reviewFolder(change) {
    const add = change.action === "add";
    const title = add ? "Share this folder?" : "Stop sharing this folder?";
    const note = add ? "Devices with project setup access can browse this folder and create projects inside it."
      : (change.remaining === 0 ? "This is the last shared folder. " : "") +
        "Existing projects and files will stay on this Mac.";
    foldersBody.innerHTML = '<h3>' + title + '</h3><div class="shared-folder-row">' + icon("folder") +
      '<div><strong>' + esc(change.name) + '</strong><small>' + esc(change.location) +
      '</small></div></div><p>' + note + '</p>';
    const controls = document.createElement("div");
    controls.className = "actions";
    controls.append(folderAction(add ? "Share folder" : "Stop sharing", () =>
      sharedFolderRequest("apply", {ticket: change.ticket}), true), folderAction("Cancel", renderFolders));
    foldersBody.append(controls);
  }
  async function sharedFolderRequest(route, body = {}) {
    if (foldersBusy) return;
    foldersBusy = true;
    foldersModal.querySelectorAll("button").forEach(button => button.disabled = true);
    foldersStatus.textContent = route === "choose" ? "Choose a folder in the Mac window…" : "Checking folders…";
    try {
      const result = await apiPost("/api/v1/shared-folders/" + route, body);
      if (result.node_id !== LOCAL_NODE_ID) throw new Error("node_changed");
      foldersStatus.textContent = "";
      if (result.cancelled) return;
      if (route === "preview" || route === "choose") {
        reviewFolder(result);
      } else {
        foldersList = result;
        renderFolders();
        if (route === "apply") foldersStatus.textContent = "Shared folders updated on this Mac.";
      }
    } catch (error) {
      if (route === "apply" || route === "list" || ["already_shared", "not_shared", "folder_conflict"].includes(error.message)) {
        foldersList = null;
      }
      renderFolders();
      foldersStatus.textContent = Object.hasOwn(folderErrors, error.message) ? folderErrors[error.message]
        : "Couldn’t verify sharing on this Mac. Refresh the list to check its current state.";
    } finally {
      foldersBusy = false;
      foldersModal.querySelectorAll("button").forEach(button => button.disabled = false);
    }
  }
  foldersButton.hidden = IS_REMOTE_GATEWAY || !csrfToken || Boolean(getLocalToken());
  foldersButton.innerHTML = icon("folder") + "Shared folders";
  foldersButton.onclick = () => {
    foldersList = null;
    foldersBody.replaceChildren();
    foldersModal.showModal();
    sharedFolderRequest("list");
  };
  foldersModal.oncancel = event => { if (foldersBusy) event.preventDefault(); };
  byId("btn-folders-close").onclick = () => foldersModal.close();
}
initSharedFolders();

byId("btn-nodes").onclick = () => { nodesModal.showModal(); renderNodesModal(); };
byId("btn-nodes-close").onclick = () => nodesModal.close();
byId("btn-pair-create").onclick = async () => {
  byId("nodes-error").textContent = "";
  try {
    const label = byId("inp-pair-label").value.trim() || "Paired device";
    const scopes = byId("inp-pair-scopes").value.split(",").map(s => s.trim()).filter(Boolean);
    const ch = await apiPost("/api/v1/pair/start", { label, scopes });
    const out = byId("pair-code-out");
    out.textContent = "";
    const codeLine = document.createElement("div");
    codeLine.textContent = `${ch.code}  (valid ${ch.ttl_seconds}s · single-use)`;
    out.appendChild(codeLine);
    if (ch.qr_svg && String(ch.qr_svg).trim().startsWith("<svg")) {
      const img = document.createElement("img");
      img.alt = "Nestra pairing QR code";
      img.width = 180;
      img.height = 180;
      img.style.display = "block";
      img.style.marginTop = "10px";
      img.style.borderRadius = "8px";
      img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(ch.qr_svg);
      out.appendChild(img);
    }
    if (ch.pairing_uri) {
      const uriLine = document.createElement("div");
      uriLine.className = "meta";
      uriLine.style.wordBreak = "break-all";
      uriLine.style.marginTop = "6px";
      uriLine.textContent = ch.pairing_uri;
      out.appendChild(uriLine);
    }
    out.hidden = false;
  } catch (e) {
    byId("nodes-error").textContent = e.message;
  }
};
nodesModal.onclick = async ev => {
  const upgBtn = ev.target.closest("[data-upgrade-owner]");
  if (upgBtn) {
    const devId = upgBtn.dataset.upgradeOwner;
    const rev = Number(upgBtn.dataset.rev || 0);
    const label = upgBtn.dataset.label || devId;
    const curScopes = String(upgBtn.dataset.scopes || "").split(",").map(s => s.trim()).filter(Boolean);
    const nextScopes = Array.from(new Set([...curScopes, "code_read"])).sort();
    if (!window.confirm(`Grant read-only code analysis (+code_read) to ${label} (${devId})? Existing scopes stay intact without QR re-pairing.`)) {
      return;
    }
    try {
      await apiPost(`/api/v1/devices/${encodeURIComponent(devId)}/scopes`, { scopes: nextScopes, expected_revision: rev });
      showToast("Updated device permissions in place (no QR needed).");
      renderNodesModal();
    } catch (e) { byId("nodes-error").textContent = e.message; }
    return;
  }
  const revBtn = ev.target.closest("[data-revoke]");
  if (revBtn) {
    try {
      await apiPost(`/api/v1/devices/${encodeURIComponent(revBtn.dataset.revoke)}/revoke`, {});
      showToast("Device revoked immediately.");
      renderNodesModal();
    } catch (e) { byId("nodes-error").textContent = e.message; }
    return;
  }
  const remBtn = ev.target.closest("[data-remove-peer]");
  if (remBtn) {
    const peers = getPeers();
    peers.splice(Number(remBtn.dataset.removePeer), 1);
    savePeers(peers);
    renderNodesModal();
    refreshAll();
  }
};
byId("btn-peer-add").onclick = async () => {
  byId("nodes-error").textContent = "";
  const rawUrl = byId("inp-peer-url").value.trim().replace(/\/+$/, "");
  const credential = byId("inp-peer-code").value.trim();
  if (!rawUrl || !credential) {
    byId("nodes-error").textContent = "Enter both the peer node URL and a pairing code or bearer token.";
    return;
  }
  try {
    let token = credential;
    let label = rawUrl;
    if (!credential.startsWith("nst_")) {
      const res = await fetch(rawUrl + "/api/v1/pair/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({ code: credential, label: "Federated Mission Control" }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.message || data.error || ("HTTP " + res.status));
      token = data.token;
      label = data.hostname || rawUrl;
    } else {
      const info = await fetch(rawUrl + "/api/v1/node", { headers: { "Authorization": "Bearer " + token, "Accept": "application/json" } });
      const data = await info.json();
      if (!info.ok) throw new Error(data.error || ("HTTP " + info.status));
      label = data.hostname || rawUrl;
    }
    const peers = getPeers().filter(p => p.url !== rawUrl);
    peers.push({ url: rawUrl, token, label });
    savePeers(peers);
    byId("inp-peer-url").value = "";
    byId("inp-peer-code").value = "";
    showToast("Connected peer node: " + label);
    renderNodesModal();
    refreshAll();
  } catch (e) {
    byId("nodes-error").textContent = e.message;
  }
};

root.onsubmit = async event => {
  const formEl = event.target.closest(".inbox-form");
  if (!formEl) return;
  event.preventDefault();
  const qid = formEl.dataset.qid;
  const expSeq = intVal(formEl.dataset.seq);
  const answer = formEl.querySelector(".inbox-answer")?.value.trim() || "";
  if (!qid || !answer) return;
  const btn = formEl.querySelector("button.primary");
  if (btn) btn.disabled = true;
  try {
    const { peerUrl, runKey } = splitCompositeKey(selectedKey);
    const idem = "ui-" + Date.now() + "-" + Math.random().toString(36).slice(2, 10);
    await apiPost(`/api/v1/runs/${encodeURIComponent(runKey)}/questions/${encodeURIComponent(qid)}/answer`, {
      answer, expected_state_seq: expSeq, idempotency_key: idem, resume: true
    }, peerUrl);
    showToast("Decision queued for Autopilot runner.");
    await refreshAll();
  } catch (e) {
    showToast(e.message || "Could not submit decision.");
  } finally {
    if (btn) btn.disabled = false;
  }
};
root.addEventListener("click", ev => {
  const openIdeas = ev.target.closest("[data-open-ideas]");
  if (openIdeas) { openIdeasModal(openIdeas.dataset.openIdeas || ""); return; }
  const opt = ev.target.closest(".inbox-opt");
  if (!opt) return;
  const inp = opt.closest(".inbox-form")?.querySelector(".inbox-answer");
  if (inp) { inp.value = opt.dataset.opt || ""; inp.focus(); }
});

const chatModal = byId("chat-modal");
let activeDraft = null;
let pendingSourceIdeaIds = [];
let draftRequestEpoch = 0;
function setChatTab(mode) {
  const isConsult = mode === "consult";
  byId("tab-consult").setAttribute("aria-selected", String(isConsult));
  byId("tab-plan").setAttribute("aria-selected", String(!isConsult));
  byId("panel-consult").hidden = !isConsult;
  byId("panel-plan").hidden = isConsult;
  byId("chat-error").textContent = "";
}
async function loadChatHistory() {
  const box = byId("chat-history");
  if (!selectedKey) { box.innerHTML = '<p class="meta">Select a project first to consult on its status.</p>'; return; }
  const { peerUrl, runKey } = splitCompositeKey(selectedKey);
  try {
    const data = await apiGet(`/api/v1/runs/${encodeURIComponent(runKey)}/chat`, peerUrl);
    const msgs = Array.isArray(data.messages) ? data.messages : [];
    box.innerHTML = msgs.map(m =>
      `<div class="chat-msg"><strong>${esc(m.author || "Owner")}</strong>${esc(m.question)}</div>` +
      `<div class="chat-msg"><strong>Nestra (Consult · read-only)</strong>${esc(m.reply)}</div>`
    ).join("") || '<p class="meta">Ask about progress, diffs, blockers, or Morning Digest.</p>';
    box.scrollTop = box.scrollHeight;
  } catch (e) {
    box.innerHTML = `<p class="meta">${esc(e.message || "Chat requires chat scope.")}</p>`;
  }
}
byId("btn-chat").onclick = () => { chatModal.showModal(); setChatTab("consult"); loadChatHistory(); };
byId("btn-chat-close").onclick = () => chatModal.close();
byId("tab-consult").onclick = () => { setChatTab("consult"); loadChatHistory(); };
byId("tab-plan").onclick = () => setChatTab("plan");
byId("consult-form").onsubmit = async ev => {
  ev.preventDefault();
  byId("chat-error").textContent = "";
  if (!selectedKey) { byId("chat-error").textContent = "Select a project first."; return; }
  const inp = byId("inp-consult");
  const msg = inp.value.trim();
  if (!msg) return;
  try {
    const { peerUrl, runKey } = splitCompositeKey(selectedKey);
    await apiPost(`/api/v1/runs/${encodeURIComponent(runKey)}/chat/consult`, { message: msg }, peerUrl);
    inp.value = "";
    await loadChatHistory();
  } catch (e) { byId("chat-error").textContent = e.message; }
};
byId("draft-form").onsubmit = async ev => {
  ev.preventDefault();
  byId("chat-error").textContent = "";
  const target = byId("inp-draft-target").value.trim();
  const vision = byId("inp-draft-vision").value.trim();
  if (!target || !vision) return;
  const epoch = ++draftRequestEpoch;
  const body = target.includes("/") ? { repo: target, vision } : { project_id: target, vision };
  if (!target.includes("/") && pendingSourceIdeaIds.length) {
    body.source_idea_ids = pendingSourceIdeaIds.slice(0, 5);
  }
  try {
    const draft = await apiPost("/api/v1/drafts", body);
    if (epoch !== draftRequestEpoch || byId("inp-draft-target").value.trim() !== target) return;
    pendingSourceIdeaIds = [];
    activeDraft = draft;
    byId("draft-details").innerHTML =
      `<p><strong>Draft ${esc(draft.draft_id)}</strong> (immutable)</p>` +
      `<p>Goal: ${esc(draft.goal)}</p>` +
      `<p>Base commit: <code>${esc((draft.base_commit || "").slice(0, 12))}</code> · Plan hash: <code>${esc((draft.plan_sha256 || "").slice(0, 12))}</code></p>`;
    byId("inp-draft-runid").value = draft.suggested_run_id || "";
    byId("draft-preview").hidden = false;
  } catch (e) {
    if (epoch === draftRequestEpoch) byId("chat-error").textContent = e.message;
  }
};
byId("btn-draft-approve").onclick = async () => {
  if (!activeDraft) return;
  byId("chat-error").textContent = "";
  try {
    const run_id = byId("inp-draft-runid").value.trim();
    const res = await apiPost(`/api/v1/drafts/${encodeURIComponent(activeDraft.draft_id)}/approve`, {
      node_id: activeDraft.node_id,
      base_commit: activeDraft.base_commit,
      plan_sha256: activeDraft.plan_sha256,
      run_id,
    });
    activeDraft = null;
    byId("draft-preview").hidden = true;
    chatModal.close();
    showToast("Draft approved and added.");
    await refreshAll(res.run_key);
  } catch (e) { byId("chat-error").textContent = e.message; }
};

const ideasModal = byId("ideas-modal");
let ideasFilter = "all";
let ideasProjects = [];
let ideasItems = [];
let selectedIdeaIds = new Set();
let lastExploredIdeas = [];
let lastExploredProjectId = "";
let ideasRequestEpoch = 0;

function resetPendingDraftPreview() {
  draftRequestEpoch++;
  activeDraft = null;
  byId("draft-preview").hidden = true;
  byId("draft-details").innerHTML = "";
  byId("inp-draft-runid").value = "";
}
function resetIdeasExploreBox() {
  lastExploredIdeas = [];
  lastExploredProjectId = "";
  byId("ideas-explore-box").hidden = true;
  byId("ideas-explore-reply").textContent = "";
}
byId("inp-draft-target").addEventListener("input", () => {
  pendingSourceIdeaIds = [];
  resetPendingDraftPreview();
});

async function openIdeasModal(preferredProjectId = "") {
  byId("ideas-error").textContent = "";
  resetIdeasExploreBox();
  ideasModal.showModal();
  await loadIdeaProjects(preferredProjectId);
}
async function loadIdeaProjects(preferredProjectId = "") {
  const sel = byId("sel-ideas-project");
  try {
    const data = await apiGet("/api/v1/projects");
    ideasProjects = Array.isArray(data.projects) ? data.projects : [];
    const prev = sel.value;
    sel.innerHTML = ideasProjects.map(p => `<option value="${esc(p.project_id)}">${esc(p.name || p.project_id)}</option>`).join("");
    if (preferredProjectId && ideasProjects.some(p => p.project_id === preferredProjectId)) {
      sel.value = preferredProjectId;
    } else if (prev && ideasProjects.some(p => p.project_id === prev)) {
      sel.value = prev;
    }
    if (!ideasProjects.length) {
      byId("ideas-list").innerHTML = '<p class="meta">Register a project first via <code>nestra projects add --id &lt;slug&gt; --repo &lt;path&gt;</code>.</p>';
      return;
    }
    await loadIdeasList();
  } catch (e) {
    byId("ideas-error").textContent = e.message;
  }
}
async function loadIdeasList() {
  const pid = byId("sel-ideas-project").value;
  if (!pid) return;
  const epoch = ++ideasRequestEpoch;
  byId("ideas-error").textContent = "";
  ideasItems = [];
  selectedIdeaIds.clear();
  updateMultiExploreBtn();
  resetIdeasExploreBox();
  byId("ideas-list").innerHTML = '<p class="meta">Loading…</p>';
  const params = new URLSearchParams();
  if (ideasFilter === "owner" || ideasFilter === "agent") {
    params.set("source", ideasFilter);
    params.set("state", "active");
  } else if (ideasFilter === "candidate") {
    params.set("source", "all");
    params.set("state", "candidate");
  } else if (ideasFilter === "recurring") {
    params.set("source", "all");
    params.set("state", "active");
    params.set("recurring", "1");
  } else {
    params.set("source", "all");
    params.set("state", "active");
  }
  if (byId("chk-ideas-stale").checked) params.set("include_stale", "1");
  try {
    const data = await apiGet(`/api/v1/projects/${encodeURIComponent(pid)}/ideas?${params.toString()}`);
    if (epoch !== ideasRequestEpoch || byId("sel-ideas-project").value !== pid) return;
    byId("chk-ideas-agent-enabled").checked = !data.idea_capture_muted;
    ideasItems = Array.isArray(data.ideas) ? data.ideas : [];
    renderIdeasList(pid);
  } catch (e) {
    if (epoch === ideasRequestEpoch) byId("ideas-error").textContent = e.message;
  }
}
function updateMultiExploreBtn() {
  const btn = byId("btn-ideas-explore-multi");
  const n = selectedIdeaIds.size;
  btn.hidden = n === 0;
  btn.textContent = `Explore together (${n}/5)`;
}
function renderIdeasList(pid = byId("sel-ideas-project").value) {
  const box = byId("ideas-list");
  if (!ideasItems.length) {
    box.innerHTML = '<p class="meta">No ideas in this view yet. Add a loose note above — it never creates a task.</p>';
    return;
  }
  box.innerHTML = ideasItems.map(it => {
    const src = it.source || {};
    const occ = intVal(it.occurrences) > 1 ? ` · ×${intVal(it.occurrences)}` : "";
    const ver = it.candidate_version ? ` · ${esc(it.candidate_version)}` : "";
    const fromRun = src.run_id ? ` · run ${esc(src.run_id)}${src.milestone ? " (" + esc(src.milestone) + ")" : ""}` : "";
    const drafts = Array.isArray(it.linked_draft_ids) && it.linked_draft_ids.length
      ? `<div class="meta">Linked drafts: ${it.linked_draft_ids.map(esc).join(", ")}</div>` : "";
    return `<div class="chat-msg" style="border-bottom:1px solid var(--line);padding-bottom:8px">
      <div class="row" style="justify-content:space-between;align-items:center;gap:6px">
        <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--muted)">
          <input type="checkbox" class="idea-pick" data-pid="${esc(pid)}" data-id="${esc(it.id)}" ${selectedIdeaIds.has(it.id) ? "checked" : ""}>
          <span>${esc(it.state)} · ${esc(it.kind)} · ${esc(src.role || "owner")}${occ}${ver}${fromRun}</span>
        </label>
        <div class="row" style="gap:4px">
          <button type="button" class="plain idea-act" data-pid="${esc(pid)}" data-act="explore" data-id="${esc(it.id)}">Explore</button>
          <button type="button" class="plain idea-act" data-pid="${esc(pid)}" data-act="candidate" data-id="${esc(it.id)}">Candidate</button>
          <button type="button" class="plain idea-act" data-pid="${esc(pid)}" data-act="vision" data-id="${esc(it.id)}">Vision</button>
          <button type="button" class="plain idea-act" data-pid="${esc(pid)}" data-act="archive" data-id="${esc(it.id)}">Archive</button>
        </div>
      </div>
      <div style="margin-top:4px">${esc(it.text)}</div>
      ${it.why ? `<div class="meta">${esc(it.why)}</div>` : ""}
      ${drafts}
    </div>`;
  }).join("");
}
async function runExploreIdeas(ids) {
  const pid = byId("sel-ideas-project").value;
  if (!pid || !ids.length) return;
  const epoch = ideasRequestEpoch;
  const snapshotItems = ideasItems.filter(it => ids.includes(it.id));
  byId("ideas-error").textContent = "";
  try {
    const res = await apiPost(`/api/v1/projects/${encodeURIComponent(pid)}/ideas/explore`, { idea_ids: ids.slice(0, 5) });
    if (epoch !== ideasRequestEpoch || byId("sel-ideas-project").value !== pid) return;
    lastExploredIdeas = snapshotItems;
    lastExploredProjectId = pid;
    byId("ideas-explore-reply").textContent = res.exchange?.reply || "";
    byId("ideas-explore-box").hidden = false;
  } catch (e) {
    if (epoch === ideasRequestEpoch) byId("ideas-error").textContent = e.message;
  }
}
function handoffIdeasToVision(items, expectedPid = "") {
  const pid = byId("sel-ideas-project").value;
  if (!pid || !items.length) return;
  if (expectedPid && expectedPid !== pid) return;
  const text = items.length === 1 ? items[0].text : items.map(it => "- " + it.text + (it.why ? " (" + it.why + ")" : "")).join("\n");
  resetPendingDraftPreview();
  pendingSourceIdeaIds = items.slice(0, 5).map(it => it.id);
  ideasModal.close();
  chatModal.showModal();
  setChatTab("plan");
  byId("inp-draft-target").value = pid;
  byId("inp-draft-vision").value = text;
  byId("inp-draft-vision").focus();
  showToast("Pre-filled editable Vision from Idea Hive — edit freely before generating a draft.");
}
byId("btn-ideas").onclick = () => openIdeasModal(currentDetail?.project_id || "");
byId("btn-ideas-close").onclick = () => ideasModal.close();
byId("sel-ideas-project").onchange = loadIdeasList;
byId("chk-ideas-stale").onchange = loadIdeasList;
byId("chk-ideas-agent-enabled").onchange = async ev => {
  const pid = byId("sel-ideas-project").value;
  if (!pid) return;
  const enabled = ev.target.checked;
  try {
    await apiPost(`/api/v1/projects/${encodeURIComponent(pid)}/ideas/settings`, { idea_capture_muted: !enabled });
    showToast(enabled ? "Agent observations enabled for project." : "Agent observations muted for project.");
  } catch (e) {
    ev.target.checked = !enabled;
    byId("ideas-error").textContent = e.message;
  }
};
byId("ideas-filters").addEventListener("click", ev => {
  const btn = ev.target.closest("button[data-filter]");
  if (!btn) return;
  ideasFilter = btn.dataset.filter;
  byId("ideas-filters").querySelectorAll("button[data-filter]").forEach(b => b.setAttribute("aria-selected", String(b === btn)));
  loadIdeasList();
});
byId("idea-add-form").onsubmit = async ev => {
  ev.preventDefault();
  const pid = byId("sel-ideas-project").value;
  const textEl = byId("inp-idea-text");
  const whyEl = byId("inp-idea-why");
  const saveBtn = byId("btn-idea-save");
  const rawText = textEl.value;
  const rawWhy = whyEl.value;
  const text = rawText.trim();
  if (!pid || !text) return;
  byId("ideas-error").textContent = "";
  if (saveBtn) saveBtn.disabled = true;
  try {
    await apiPost(`/api/v1/projects/${encodeURIComponent(pid)}/ideas`, {
      text,
      kind: byId("sel-idea-kind").value,
      why: rawWhy.trim(),
    });
    // Preserve subsequent typing if user started entering a second note while request was in flight.
    if (textEl.value === rawText) textEl.value = "";
    if (whyEl.value === rawWhy) whyEl.value = "";
    showToast("Saved note to Idea Hive.");
    if (byId("sel-ideas-project").value === pid) await loadIdeasList();
  } catch (e) {
    byId("ideas-error").textContent = e.message;
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
};
byId("ideas-list").addEventListener("change", ev => {
  const chk = ev.target.closest(".idea-pick");
  if (!chk) return;
  const id = chk.dataset.id;
  if (chk.checked) {
    if (selectedIdeaIds.size >= 5) { chk.checked = false; showToast("Select at most 5 ideas to explore together."); return; }
    selectedIdeaIds.add(id);
  } else {
    selectedIdeaIds.delete(id);
  }
  updateMultiExploreBtn();
});
byId("ideas-list").addEventListener("click", async ev => {
  const btn = ev.target.closest(".idea-act");
  if (!btn) return;
  const pid = byId("sel-ideas-project").value;
  if (btn.dataset.pid && btn.dataset.pid !== pid) return;
  const id = btn.dataset.id;
  const act = btn.dataset.act;
  const item = ideasItems.find(it => it.id === id);
  if (!pid || !item) return;
  byId("ideas-error").textContent = "";
  try {
    if (act === "explore") { await runExploreIdeas([id]); return; }
    if (act === "vision") { handoffIdeasToVision([item], pid); return; }
    if (act === "archive") {
      await apiPost(`/api/v1/projects/${encodeURIComponent(pid)}/ideas/${encodeURIComponent(id)}/state`, { state: "archived" });
      showToast("Idea archived.");
      await loadIdeasList();
      return;
    }
    if (act === "candidate") {
      const ver = window.prompt("Optional candidate version (e.g. v0.12) — leave blank for undated:", item.candidate_version || "");
      if (ver === null) return;
      await apiPost(`/api/v1/projects/${encodeURIComponent(pid)}/ideas/${encodeURIComponent(id)}/state`, {
        state: "candidate",
        candidate_version: ver.trim(),
      });
      showToast("Marked as candidate.");
      await loadIdeasList();
    }
  } catch (e) {
    byId("ideas-error").textContent = e.message;
  }
});
byId("btn-ideas-explore-multi").onclick = () => runExploreIdeas(Array.from(selectedIdeaIds));
byId("btn-explore-to-vision").onclick = () => handoffIdeasToVision(lastExploredIdeas, lastExploredProjectId);

if ("serviceWorker" in navigator && (location.protocol === "https:" || location.hostname === "localhost" || location.hostname === "127.0.0.1")) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

refreshAll();
setInterval(() => { if (!refreshing) refreshAll(); }, 2500);
</script>
</body>
</html>
"""


class ClimbValidationError(Exception):
    """Raised when a hill-climbing plan or run fails live identity/registration validation."""

    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _load_climb_engine() -> Any | None:
    """Lazy-import `nestra_climb` so ordinary runs work cleanly when the climb engine is absent."""
    try:
        return importlib.import_module("nestra_climb")
    except ImportError:
        return None


def _check_climb_launch_owner(approval: dict[str, Any]) -> None:
    if not approval.get("climb_owner"):
        return
    hc = _load_climb_engine()
    if hc is None:
        raise ClimbValidationError("hill_climb_unavailable", 503)
    try:
        hc.check_approval_owner(approval)
    except ValueError as exc:
        raise ClimbValidationError("owner_changed") from exc


def _get_climb_snapshot(st_dir: Path) -> dict[str, Any] | None:
    if pipeline.is_mirror(st_dir):
        return None
    hc = _load_climb_engine()
    if hc is None:
        return None
    if (st_dir / "pipeline.json").exists() and (st_dir / "optimization" / "approval.json").exists():
        nr._reject_symlink(st_dir / "optimization")
        st_dir = st_dir / "optimization"
    snap = hc.snapshot(st_dir)
    if isinstance(snap, dict) and snap.get("strategy"):
        # Older iPhone clients already render the trial hypothesis verbatim.
        # Keep the original label separate in the ledger and in CLI metrics.
        import nestra_strategy
        summary = snap["strategy"]
        summary["report"] = list(nestra_strategy.lines(snap))
        for study in summary["experiments"]:
            if 1 <= study["trial"] <= len(snap["trials"]):
                row = snap["trials"][study["trial"] - 1]
                row["hypothesis"] = nestra_strategy.caption(study)
    return snap if isinstance(snap, dict) else None


def _climb_snapshot_timestamp(st_dir: Path, snap: dict[str, Any] | None) -> str | None:
    if isinstance(snap, dict) and isinstance(snap.get("updated_at"), str) and snap["updated_at"].strip():
        return str(snap["updated_at"]).strip()
    try:
        jpath = st_dir / "journal.jsonl"
        if jpath.is_file():
            mtime = jpath.stat().st_mtime
            return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except OSError:
        pass
    return na.utc_now() if isinstance(snap, dict) else None


def _is_climb_plan(plan: Any) -> bool:
    return isinstance(plan, dict) and (plan.get("plan_kind") == "hill_climb" or isinstance(plan.get("climb"), dict))


def _climb_owner(server, principal):
    if not principal or (not principal.is_loopback_owner and
                         not {"read", "chat", "code_read", "decide"} <= set(principal.scopes)):
        raise PermissionError("insufficient_scope")
    return {
        "auth_dir": str(server.device_store.auth_dir.resolve()),
        "device_id": None if principal.is_loopback_owner else principal.device_id,
        "permissions_revision": principal.permissions_revision,
        "credential_generation": principal.credential_generation,
    }


def _validate_climb_identity(
    server: MissionControlServer,
    plan: Any,
    *,
    expected_repo_path: Path | None = None,
    expected_base_sha: str | None = None,
    expected_project_id: str | None = None,
    expected_project_uid: str | None = None,
    require_head_match: bool = False,
) -> dict[str, Any] | None:
    """Validate that a climb plan's identity still matches the live project registration, node, and base_sha."""
    if not _is_climb_plan(plan):
        return None
    if not isinstance(plan, dict) or plan.get("plan_kind") != "hill_climb" or not isinstance(plan.get("climb"), dict):
        raise ClimbValidationError("invalid_climb_plan", 400)
    if str(plan.get("schema_version") or "").strip() != "0.7":
        raise ClimbValidationError("invalid_climb_schema_version", 400)
    climb = plan["climb"]
    c_pid = str(climb.get("project_id") or "").strip()
    c_puid = str(climb.get("project_uid") or "").strip()
    c_nid = str(climb.get("node_id") or "").strip()
    c_base = str(climb.get("base_sha") or "").strip()
    if not (c_pid and c_puid and c_nid and c_base):
        raise ClimbValidationError("climb_identity_incomplete", 400)
    if c_nid != server.node_id:
        raise ClimbValidationError("climb_node_mismatch", 409)
    if expected_project_id and expected_project_id != c_pid:
        raise ClimbValidationError("climb_project_mismatch", 409)
    if expected_project_uid and expected_project_uid != c_puid:
        raise ClimbValidationError("climb_project_uid_mismatch", 409)
    proj = server.project_registry.get(c_pid)
    if proj is None:
        raise ClimbValidationError("climb_project_unregistered", 409)
    if str(proj.get("project_uid") or "") != c_puid:
        raise ClimbValidationError("climb_project_uid_mismatch", 409)
    try:
        proj_repo = Path(str(proj["repo_path"])).expanduser().resolve()
    except OSError as exc:
        raise ClimbValidationError("climb_repo_unavailable", 409) from exc
    if expected_repo_path is not None:
        try:
            exp_repo = expected_repo_path.expanduser().resolve()
        except OSError as exc:
            raise ClimbValidationError("climb_repo_unavailable", 409) from exc
        if proj_repo != exp_repo:
            raise ClimbValidationError("climb_repo_mismatch", 409)
    if expected_base_sha and c_base != expected_base_sha:
        raise ClimbValidationError("climb_base_sha_mismatch", 409)
    if require_head_match:
        try:
            head_sha = _read_git(proj_repo, "rev-parse", "HEAD").decode("ascii").strip()
        except (OSError, ValueError) as exc:
            raise ClimbValidationError("climb_base_sha_mismatch", 409) from exc
        if head_sha != c_base:
            raise ClimbValidationError("climb_base_sha_mismatch", 409)
    return proj


def _load_climb_snapshot_for_chat(
    server: MissionControlServer,
    run_key: str,
    project: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read-only, project-scoped climb snapshot loader for chat status/control turns."""
    try:
        st_dir = resolve_run_dir(server.runs_root, run_key)
        app_rec = na._read_json_nofollow(st_dir / "approval.json")
        if project and isinstance(app_rec, dict):
            app_repo = str(app_rec.get("repo_root") or app_rec.get("repo_path") or "").strip()
            if app_repo and Path(app_repo).expanduser().resolve() != Path(str(project["repo_path"])).expanduser().resolve():
                return None, None
            plan_snap = app_rec.get("plan_snapshot")
            if isinstance(plan_snap, dict) and isinstance(plan_snap.get("climb"), dict):
                c_pid = str(plan_snap["climb"].get("project_id") or "").strip()
                c_puid = str(plan_snap["climb"].get("project_uid") or "").strip()
                if (c_pid and c_pid != project.get("project_id")) or (c_puid and c_puid != project.get("project_uid")):
                    return None, None
        snap = _get_climb_snapshot(st_dir)
        return snap, _climb_snapshot_timestamp(st_dir, snap)
    except (FileNotFoundError, ValueError, OSError):
        return None, None


def _redact_remote_host_paths(obj: Any) -> Any:
    """Recursively strip absolute host filesystem paths from remote `/api/v1/runs/<k>` payloads."""
    _HOST_PATH_KEYS = frozenset({
        "state_dir", "worktree_path", "repo_root", "repo_path", "plan_path",
        "prompt_file", "log_file", "evidence_path", "event_log", "worker_log",
        "challenge_log", "report_path", "stdout_path", "stderr_path",
    })
    _BASENAME_KEYS = frozenset({
        "log", "final_report", "report", "challenge", "events", "prompt", "digest", "evidence",
    })
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k in _HOST_PATH_KEYS:
                continue
            if isinstance(v, str) and (v.startswith("/") or v.startswith("~/")) and (
                k in _BASENAME_KEYS or k.endswith(("_path", "_dir", "_file", "_log"))
            ):
                out[k] = Path(v).name
                continue
            out[k] = _redact_remote_host_paths(v)
        return out
    if isinstance(obj, list):
        return [_redact_remote_host_paths(item) for item in obj]
    return obj


def _build_project_snapshot(proj_rec: dict[str, Any]) -> dict[str, Any]:
    """Read-only, path-redacted repository snapshot for Project-level Consult (works with 0 runs)."""
    repo_raw = str(proj_rec.get("repo_path") or "").strip()
    head_sha: str | None = None
    branch: str | None = None
    top_entries: list[str] = []
    if repo_raw:
        repo_p = Path(repo_raw)
        try:
            na.reject_symlink_chain(repo_p, label="repo_path")
            if repo_p.is_dir():
                for cmd, slot in (
                    (["git", "--no-optional-locks", "rev-parse", "HEAD"], "head"),
                    (["git", "--no-optional-locks", "rev-parse", "--abbrev-ref", "HEAD"], "branch"),
                ):
                    proc = subprocess.run(cmd, cwd=str(repo_p), capture_output=True, text=True, timeout=2.0)
                    if proc.returncode == 0:
                        val = proc.stdout.strip()
                        if slot == "head":
                            head_sha = val[:40] if val else None
                        else:
                            branch = val[:80] if val else None
                for child in sorted(repo_p.iterdir(), key=lambda p: p.name):
                    if child.name == ".git" or child.is_symlink():
                        continue
                    top_entries.append(child.name + ("/" if child.is_dir() else ""))
                    if len(top_entries) >= 30:
                        break
        except Exception:
            pass
    return {
        "project_id": proj_rec.get("project_id", ""),
        "project_uid": proj_rec.get("project_uid", ""),
        "label": proj_rec.get("label", proj_rec.get("project_id", "")),
        "branch": branch,
        "head_sha": head_sha,
        "top_level_entries": top_entries,
    }


def _chat_snapshot(server: MissionControlServer, project: dict[str, Any] | None) -> dict[str, Any]:
    """Collect live, path-free evidence. A project thread only sees its own runs and ideas."""
    projects = [project] if project else server.project_registry.list_public()
    guard = ns.RedactionGuard()

    def excerpt(value: Any, limit: int) -> str:
        return guard.scrub_text(str(value or ""))[:limit]

    runs = discover_runs(server.runs_root)
    if project:
        def belongs_to_project(run: dict[str, Any]) -> bool:
            if not run.get("state_dir"):  # Standalone observations have no project approval.
                return False
            try:
                approval = na._read_json_nofollow(Path(run["state_dir"]) / "approval.json") or {}
                repo = approval.get("repo_root") or approval.get("repo_path")
                return bool(repo and Path(repo).resolve() == Path(project["repo_path"]))
            except (OSError, ValueError, TypeError):
                return False

        runs = [r for r in runs if belongs_to_project(r)]
    runs.sort(key=lambda r: r["approved_at"], reverse=True)
    pending = [r for r in runs if r.get("open_question")]
    active = [r for r in runs if r["is_running"]]
    recent = [r for r in runs if not r["is_running"]]
    ideas = []
    for proj in projects:
        for idea in server.idea_store.list_ideas(project_uid=proj["project_uid"])[:4]:
            ideas.append({
                "project_id": proj["project_id"], "updated_at": idea["updated_at"],
                "text": excerpt(idea["text"], 160),
            })
    ideas.sort(key=lambda idea: idea["updated_at"], reverse=True)
    snapshot = {
        "scope": "project" if project else "cluster",
        "registered_projects": [{"project_id": p["project_id"], "label": p["label"]} for p in projects[:8]],
        "project_count": len(projects), "active_count": len(active), "pending_count": len(pending),
        "pending_decisions": [
            {"run_id": r["run_id"], "prompt": excerpt(r["open_question"].get("prompt"), 180)}
            for r in pending[:3]
        ],
        "recent_ideas": ideas[:4],
        "active_and_recent_runs": [
            {"run_id": r["run_id"], "status": r["status"], "goal": excerpt(r["goal"], 120),
             "progress": f'{r["milestones_done"]}/{r["milestones_total"]}'}
            for r in active[:3] + recent[:3]
        ],
    }
    if project:
        snapshot["repo_summary"] = _build_project_snapshot(project)
    return snapshot


def _sync_project_observations(
    idea_store: ni.IdeaStore,
    runs_root: Path,
    proj_rec: dict[str, Any],
) -> dict[str, int]:
    """Idempotently import staged runner observations belonging to `proj_rec` (never locks runner!)."""
    stats = {"imported": 0, "deduplicated": 0, "skipped_muted": 0}
    proj_uid = str(proj_rec.get("project_uid") or "").strip()
    raw_repo = str(proj_rec.get("repo_path") or "").strip()
    if not proj_uid or not raw_repo or not runs_root.is_dir():
        return stats
    try:
        target_repo = Path(raw_repo).expanduser().resolve()
    except OSError:
        return stats
    muted = bool(proj_rec.get("idea_capture_muted"))
    try:
        for repo_bucket in sorted(runs_root.iterdir(), key=lambda p: p.name):
            if repo_bucket.is_symlink() or not repo_bucket.is_dir():
                continue
            for run_dir in sorted(repo_bucket.iterdir(), key=lambda p: p.name):
                if run_dir.is_symlink() or not run_dir.is_dir():
                    continue
                ev_dir = run_dir / "evidence"
                obs_dir = ev_dir / "observations"
                if obs_dir.is_symlink() or not obs_dir.is_dir():
                    continue
                try:
                    approval = na._read_json_nofollow(run_dir / "approval.json")
                except (OSError, ValueError):
                    continue
                if not isinstance(approval, dict):
                    continue
                app_repo_raw = str(approval.get("repo_root") or approval.get("repo_path") or "").strip()
                if not app_repo_raw:
                    continue
                try:
                    if Path(app_repo_raw).expanduser().resolve() != target_repo:
                        continue
                except OSError:
                    continue
                sub = ni.import_staged_observations(
                    idea_store,
                    project_uid=proj_uid,
                    evidence_dir=ev_dir,
                    muted=muted,
                )
                for k in stats:
                    stats[k] += sub.get(k, 0)
    except OSError:
        pass
    return stats


class MissionControlServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self) -> None:
        # Skip slow reverse-DNS `socket.getfqdn()` on loopback so UI starts instantaneously on macOS/Linux.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        runs_root: Path,
        csrf_token: str,
        worker_argv: list[str] | None = None,
        challenge_argv: list[str] | None = None,
        auth_dir: Path | None = None,
        public_origins: Iterable[str] = (),
        cors_origins: Iterable[str] = (),
        max_sse_connections: int = ng._MAX_SSE_CONNECTIONS,
        sse_poll_interval: float = 0.5,
        sse_heartbeat_interval: float = 10.0,
    ) -> None:
        self.address_family = socket.AF_INET6 if ":" in str(server_address[0]) else socket.AF_INET
        self.admission = updates.Admission()
        self.runs_root = runs_root
        self.csrf_token = csrf_token
        self.worker_argv = worker_argv
        self.challenge_argv = challenge_argv
        resolved_auth_dir = auth_dir if auth_dir is not None else na.default_auth_dir()
        self.device_store = na.DeviceStore(resolved_auth_dir)
        self.node_id = self.device_store.get_node_id()
        self.project_registry = ng.ProjectRegistry(self.device_store.auth_dir)
        self.project_setup = setup.ProjectSetup(self.project_registry)
        self.chat_store = nc.ChatDraftStore(self.device_store.auth_dir)
        self.idea_store = ni.IdeaStore(self.device_store.auth_dir)
        self.intervention_store = interventions.InterventionStore(self.device_store.auth_dir)
        self.push_manager = np.PushManager(self.device_store.auth_dir)
        self.push_store = np.PushStore(self.device_store.auth_dir)
        self.public_origins = tuple(
            dict.fromkeys(
                ng.normalize_origin(o, allow_http_loopback=False, reject_loopback=True)
                for o in public_origins
                if o and o.strip()
            )
        )
        self.cors_origins = tuple(
            dict.fromkeys(ng.normalize_origin(o, allow_http_loopback=True) for o in cors_origins if o and o.strip())
        )
        self.sse_limiter = ng.SSEConnectionLimiter(max_sse_connections)
        self.sse_poll_interval = max(0.05, float(sse_poll_interval))
        self.sse_heartbeat_interval = max(0.5, float(sse_heartbeat_interval))
        self.device_store.add_revocation_listener(self.sse_limiter.notify_revoked)
        self.device_store.add_permission_listener(self.sse_limiter.notify_revoked)
        self._scan_lock = threading.Lock()
        self._scan: concurrent.futures.Future | None = None
        super().__init__(server_address, _MissionControlHandler)

    def busy_for_update(self) -> bool:
        # Called with write admission locked. All asynchronous submissions register
        # their thread or detached process before the initiating request returns.
        if any(t.name.startswith(("nestra-turn-", "nestra-workspace-")) for t in threading.enumerate()):
            return True
        if _HANDOFF_WATCHERS or any(p.poll() is None for p in _DETACHED_PROCS):
            return True
        return any(run["is_running"] for run in discover_runs(self.runs_root, include_archived=True))

    def discover_plans(self) -> list[dict[str, Any]]:
        """Bound the HTTP wait even if a mounted workspace stalls inside a filesystem call."""
        with self._scan_lock:
            scan = self._scan
            if scan is None or scan.done():
                scan = self._scan = concurrent.futures.Future()

                def discover() -> None:
                    try:
                        scan.set_result(_discover_plans())
                    except Exception as exc:
                        scan.set_exception(exc)

                threading.Thread(target=discover, daemon=True).start()
        try:
            return scan.result(timeout=0.045)
        except concurrent.futures.TimeoutError:
            return []


class _MissionControlHandler(http.server.BaseHTTPRequestHandler):
    server: MissionControlServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _cors_headers(self, ctx: ng.GatewayContext | None) -> dict[str, str]:
        if ctx is None or not ctx.cors_origin:
            return {}
        return {
            "Access-Control-Allow-Origin": ctx.cors_origin,
            "Vary": "Origin",
            "Access-Control-Allow-Headers": "Authorization, Content-Type, Last-Event-ID",
            "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
        }

    def _send_bytes(
        self,
        code: int,
        body: bytes,
        content_type: str,
        *,
        extra_headers: dict[str, str] | None = None,
        ctx: ng.GatewayContext | None = None,
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        merged = self._cors_headers(ctx)
        if extra_headers:
            merged.update(extra_headers)
        for k, v in merged.items():
            self.send_header(k, v)
        try:
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # A mobile client can leave mid-response. Don't try to send a second (500) response.
            self.close_connection = True

    def _send_json(
        self,
        code: int,
        payload: dict[str, Any],
        *,
        ctx: ng.GatewayContext | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self._send_bytes(
            code,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
            extra_headers=extra_headers,
            ctx=ctx,
        )

    def _authorize(
        self,
        *,
        method: str,
        path: str,
        required_scope: str | None,
        allow_unauthenticated_remote: bool = False,
    ) -> ng.GatewayContext | None:
        err_code, err_body, ctx = ng.validate_gateway_request(
            headers=self.headers,
            method=method,
            path=path,
            server_port=int(self.server.server_port),
            csrf_token=self.server.csrf_token,
            identity_provider=self.server.device_store,
            public_origins=self.server.public_origins,
            cors_origins=self.server.cors_origins,
            required_scope=required_scope,
            allow_unauthenticated_remote=allow_unauthenticated_remote,
        )
        if err_code:
            self._send_json(err_code, err_body or {"error": "forbidden"})
            return None
        return ctx

    def _node_info_payload(self, ctx: ng.GatewayContext) -> dict[str, Any]:
        principal = ctx.principal
        computer_features = []
        if principal and principal.is_loopback_owner and not ctx.is_public_host:
            import nestra_ax
            computer_features = ["computer_agent", "computer_control"]
            if nestra_ax.available():
                computer_features.append("computer_accessibility")
        transport = (
            na.TailscaleServeTransport() if self.server.public_origins else na.LoopbackTransport()
        ).describe(
            host=str(self.server.server_address[0]),
            port=int(self.server.server_port),
            public_origins=list(self.server.public_origins),
        )
        return {
            "node_id": self.server.node_id,
            "hostname": socket.gethostname().split(".")[0],
            "version": VERSION,
            "host_update": dict(updates.status(VERSION), worker_version=live.version() or VERSION),
            "api_version": "v1",
            "capabilities": [
                "runs", "changes", "digest", "sse_events", "device_pairing", "device_scope_sync",
                "project_registry", "project_setup", "shared_folders", "shared_folder_browse", "pwa", "project_chat", "chat_threads", "plan_drafts",
                "decision_inbox", "zero_content_push", "apns", "secret_refs",
                "agent_tools", "pending_actions", "mobile_negotiate", "hill_climb", "pipeline", "conversation_workspace",
            ] + computer_features + (["managed_host_updates"] if getattr(self.server, "supervised", False) else []),
            "is_loopback_owner": bool(principal and principal.is_loopback_owner),
            "role": principal.role if principal else "viewer",
            "scopes": sorted(principal.scopes) if principal else [],
            "permissions_revision": int(principal.permissions_revision) if principal else 0,
            "credential_generation": int(principal.credential_generation) if principal else 0,
            "device_id": principal.device_id if principal else None,
            "device_label": principal.label if principal else None,
            "transport": transport,
            "projects_count": len(self.server.project_registry.list_public()),
        }

    def _handle_sse_events(self, ctx: ng.GatewayContext, run_key: str, query: dict[str, list[str]]) -> None:
        # Never allow bearer tokens in URLs (prevents proxy/history/Referer leakage).
        if "token" in query or "access_token" in query or "auth" in query:
            self._send_json(400, {"error": "token_in_url_forbidden"}, ctx=ctx)
            return
        st_dir = resolve_run_dir(self.server.runs_root, run_key)
        once = (query.get("once", [""])[0] or "").strip() in ("1", "true", "yes")
        device_id = ctx.principal.device_id if ctx.principal else None

        with self.server.sse_limiter.acquire(device_id) as stop_ev:
            if stop_ev is None:
                self._send_json(429, {"error": "too_many_streams"}, ctx=ctx)
                return

            last_id = (self.headers.get("Last-Event-ID") or "").strip()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Accel-Buffering", "no")
            for k, v in self._cors_headers(ctx).items():
                self.send_header(k, v)
            self.end_headers()

            def send_raw(raw: bytes) -> bool:
                try:
                    self.wfile.write(raw)
                    self.wfile.flush()
                    return True
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return False

            def check_access() -> bool:
                ok_access, reason = self.server.device_store.check_principal_access(
                    ctx.principal, required_scopes=("read",)
                )
                if ok_access:
                    return True
                if reason == "device_revoked":
                    send_raw(ng.format_sse_frame("revoked", {"error": "device_revoked"}))
                else:
                    send_raw(ng.format_sse_frame("permissions_changed", {"reason": reason}))
                return False

            def send_frame(raw: bytes) -> bool:
                if not check_access():
                    return False
                return send_raw(raw)

            last_pulse: tuple[bool, list[dict[str, Any]]] | None = None
            last_climb_sig: tuple[Any, ...] | None = None

            last_pipeline = None

            def send_climb(force: bool = False) -> bool:
                nonlocal last_climb_sig, last_pipeline
                card = pipeline.snapshot(st_dir)
                if ctx.principal and not ctx.principal.is_loopback_owner:
                    card = _redact_remote_host_paths(card)
                if force or card != last_pipeline:
                    last_pipeline = card
                    if not send_frame(ng.format_sse_frame("pipeline", {
                        "node_id": self.server.node_id, "run_key": run_key, "pipeline": card
                    })):
                        return False
                snap = _get_climb_snapshot(st_dir)
                if snap is None:
                    return True
                if ctx.principal and not ctx.principal.is_loopback_owner:
                    snap = _redact_remote_host_paths(snap)
                sig = (
                    snap.get("seq"),
                    snap.get("status"),
                    snap.get("reason"),
                    len(snap.get("trials") or []),
                    snap.get("best"),
                    snap.get("active_author"),
                    snap.get("verified"),
                )
                if not force and last_climb_sig == sig:
                    return True
                last_climb_sig = sig
                return send_frame(ng.format_sse_frame("climb", {"run_key": run_key, "climb": snap}))

            def send_activity(event: dict[str, Any]) -> bool:
                # Even pre-v0.15 replay labels are unnecessary during a live run.
                if last_pulse and last_pulse[0] and event["source"] != "journal":
                    event = {**event, "summary": "Worker update"}
                return send_frame(ng.format_sse_frame("activity", event, event_id=event["cursor"]))

            def send_pulse(running: bool, steps: list[dict[str, Any]]) -> bool:
                # This is a replaceable window, not a fourth replay cursor. Send
                # the current window on reconnect, even with an up-to-date ID.
                nonlocal last_pulse
                if last_pulse == (running, steps):
                    return True
                initial = last_pulse is None
                last_pulse = running, steps
                if initial and not running and not last_id:
                    return True
                return send_frame(ng.format_sse_frame("live_activity", {
                    "node_id": self.server.node_id, "run_key": run_key,
                    "is_running": running, "live_activity": steps,
                }))

            def send_snapshot(state: dict[str, Any], reason: str) -> bool:
                detail = get_run_detail(self.server.runs_root, run_key)
                latest_cursor = ng.format_sse_cursor(self.server.node_id, run_key, state["totals"])
                snap = {
                    "node_id": self.server.node_id,
                    "run_key": run_key,
                    "reason": reason,
                    "status": detail["status"],
                    "is_running": detail["is_running"],
                    "milestones_done": detail["milestones_done"],
                    "milestones_total": detail["milestones_total"],
                    "latest_cursor": latest_cursor,
                }
                return (send_frame(ng.format_sse_frame("snapshot", snap, event_id=latest_cursor))
                        and send_pulse(detail["is_running"], detail["live_activity"]))

            def cursor_has_gap(vec: tuple[int, int, int], state: dict[str, Any]) -> bool:
                mins = state["mins"]
                totals = state["totals"]
                for idx in range(3):
                    if vec[idx] > totals[idx]:
                        return True
                    if totals[idx] > 0 and vec[idx] < mins[idx] - 1:
                        return True
                return False

            state = ng.collect_run_stream_state(
                node_id=self.server.node_id, run_key=run_key, state_dir=st_dir
            )
            cur_vec: tuple[int, int, int] = (0, 0, 0)
            if last_id:
                parsed_cur = ng.parse_sse_cursor(last_id)
                if (
                    parsed_cur is None
                    or parsed_cur[0] != self.server.node_id
                    or parsed_cur[1] != run_key
                    or cursor_has_gap(parsed_cur[2], state)
                ):
                    if not send_snapshot(state, "cursor_reset"):
                        return
                    if not send_climb(force=True):
                        return
                    cur_vec = state["totals"]
                else:
                    cur_vec = parsed_cur[2]
                    running = _is_run_lock_held(st_dir)
                    if not send_pulse(running, read_live_worker_activity(st_dir) if running else []):
                        return
                    if not send_climb(force=True):
                        return
                    for ev in ng.slice_run_stream_events(state, since=cur_vec):
                        if not send_activity(ev):
                            return
                        p_ev = ng.parse_sse_cursor(ev["cursor"])
                        if p_ev is not None:
                            cur_vec = p_ev[2]
            else:
                if not send_snapshot(state, "initial"):
                    return
                if not send_climb(force=True):
                    return
                recent = ng.slice_run_stream_events(state, since=(0, 0, 0))[-30:]
                for ev in recent:
                    if not send_activity(ev):
                        return
                cur_vec = state["totals"]

            if once:
                return

            last_heartbeat = time.monotonic()
            while not stop_ev.is_set():
                if not check_access():
                    return
                stop_ev.wait(timeout=self.server.sse_poll_interval)
                if not check_access():
                    return
                if stop_ev.is_set():
                    send_raw(ng.format_sse_frame("permissions_changed", {"reason": "permissions_changed"}))
                    return
                state = ng.collect_run_stream_state(
                    node_id=self.server.node_id, run_key=run_key, state_dir=st_dir
                )
                if cursor_has_gap(cur_vec, state):
                    if not send_snapshot(state, "gap_reset"):
                        return
                    if not send_climb(force=True):
                        return
                    cur_vec = state["totals"]
                else:
                    # The runner can release its lock after the last journal entry.
                    if state["totals"] != cur_vec or (last_pulse and last_pulse[0]):
                        running = _is_run_lock_held(st_dir)
                        if not send_pulse(running, read_live_worker_activity(st_dir) if running else []):
                            return
                    if not send_climb(force=False):
                        return
                    for ev in ng.slice_run_stream_events(state, since=cur_vec):
                        if not send_activity(ev):
                            return
                        p_ev = ng.parse_sse_cursor(ev["cursor"])
                        if p_ev is not None:
                            cur_vec = p_ev[2]
                now = time.monotonic()
                if now - last_heartbeat >= self.server.sse_heartbeat_interval:
                    if not send_frame(b": heartbeat\n\n"):
                        return
                    last_heartbeat = now

    def do_OPTIONS(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        ctx = self._authorize(method="OPTIONS", path=parsed.path, required_scope=None, allow_unauthenticated_remote=True)
        if ctx is None:
            return
        self._send_bytes(204, b"", "text/plain; charset=utf-8", ctx=ctx)

    def _handle_device_push(self, path: str) -> None:
        ctx = self._authorize(method=self.command, path=path, required_scope=None)
        if ctx is None:
            return
        if not ctx.principal or not ctx.principal.device_id:
            self._send_json(403, {"error": "paired_device_required"}, ctx=ctx)
            return
        device_id = ctx.principal.device_id
        store = self.server.push_store
        try:
            if self.command == "POST":
                body = self._read_json_body(ctx)
                if body is None:
                    return
                environment = body.get("environment")
                if "environment" in body and environment not in ("production", "sandbox"):
                    raise ValueError("invalid environment")
                store.register_token(device_id, body.get("device_token"), environment,
                                     device_store=self.server.device_store)
            elif self.command == "DELETE":
                store.unregister_token(device_id)
            self._send_json(200, store.get_device_status(device_id), ctx=ctx)
        except PermissionError:
            self._send_json(403, {"error": "device_revoked"}, ctx=ctx)
        except ValueError:
            self._send_json(400, {"error": "invalid_push_registration"}, ctx=ctx)
        except OSError:
            self._send_json(500, {"error": "push_store_unavailable"}, ctx=ctx)

    def do_DELETE(self) -> None:  # noqa: N802
        with self.server.admission.admit() as accepted:
            if not accepted:
                self._send_json(503, {"error": "host_restarting"}, extra_headers={"Retry-After": "2"})
                return
            self._delete()

    def _delete(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/v1/push/unregister":
            self._handle_device_push(path)
        else:
            self._send_json(404, {"error": "not_found"})

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/") if p]

        try:
            # Static PWA shell assets (never cached with credentials; zero CSRF tokens embedded).
            if path == "/manifest.webmanifest":
                ctx = self._authorize(method="GET", path=path, required_scope=None, allow_unauthenticated_remote=True)
                if ctx is None:
                    return
                self._send_bytes(200, PWA_MANIFEST, "application/manifest+json; charset=utf-8", ctx=ctx)
                return

            if path == "/sw.js":
                ctx = self._authorize(method="GET", path=path, required_scope=None, allow_unauthenticated_remote=True)
                if ctx is None:
                    return
                self._send_bytes(
                    200,
                    PWA_SW_JS,
                    "application/javascript; charset=utf-8",
                    extra_headers={"Service-Worker-Allowed": "/"},
                    ctx=ctx,
                )
                return

            if path == "/icon.svg":
                ctx = self._authorize(method="GET", path=path, required_scope=None, allow_unauthenticated_remote=True)
                if ctx is None:
                    return
                self._send_bytes(200, PWA_ICON_SVG, "image/svg+xml", ctx=ctx)
                return

            if path == "/icon-192.png":
                ctx = self._authorize(method="GET", path=path, required_scope=None, allow_unauthenticated_remote=True)
                if ctx is None:
                    return
                self._send_bytes(200, PWA_ICON_PNG, "image/png", ctx=ctx)
                return

            # Static UI shell (never embeds loopback CSRF token on remote public origins!).
            if path == "/" or path == "/index.html":
                ctx = self._authorize(method="GET", path=path, required_scope=None, allow_unauthenticated_remote=True)
                if ctx is None:
                    return
                csrf_val = "" if ctx.is_public_host else self.server.csrf_token
                html = (
                    HTML_TEMPLATE
                    .replace("__CSRF_TOKEN_JSON__", json.dumps(csrf_val))
                    .replace("__IS_REMOTE_GATEWAY_JSON__", json.dumps(ctx.is_public_host))
                    .replace("__NODE_ID_JSON__", json.dumps(self.server.node_id))
                )
                self._send_bytes(200, html.encode("utf-8"), "text/html; charset=utf-8", ctx=ctx)
                return

            # Loopback-only session CSRF renewal after UI server restart (RFC 6265 §8.5 safe: no cookies).
            if path == "/api/csrf":
                ctx = self._authorize(method="GET", path=path, required_scope=None, allow_unauthenticated_remote=False)
                if ctx is None:
                    return
                sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
                if ctx.is_public_host or not (ctx.principal and ctx.principal.is_loopback_owner) or sfs in ("cross-site", "same-site"):
                    self._send_json(403, {"error": "forbidden_csrf_refresh"}, ctx=ctx)
                    return
                self._send_json(200, {"csrf_token": self.server.csrf_token}, ctx=ctx)
                return

            # Loopback-only host filesystem discovery & browse (forbidden for remote paired devices!).
            if path in ("/api/discover-plans", "/api/browse"):
                ctx = self._authorize(method="GET", path=path, required_scope="read")
                if ctx is None:
                    return
                if ctx.is_public_host or not (ctx.principal and ctx.principal.is_loopback_owner):
                    self._send_json(403, {"error": "remote_browse_forbidden"}, ctx=ctx)
                    return
                if path == "/api/discover-plans":
                    self._send_json(200, {"projects": self.server.discover_plans()}, ctx=ctx)
                else:
                    self._send_json(200, _browse(query.get("path", [""])[0]), ctx=ctx)
                return

            # Admin device & push subscription listing (loopback owner OR `admin` scope).
            if path == "/api/v1/devices":
                ctx = self._authorize(method="GET", path=path, required_scope="admin")
                if ctx is None:
                    return
                self._send_json(
                    200,
                    {"node_id": self.server.node_id, "devices": self.server.device_store.list_devices()},
                    ctx=ctx,
                )
                return

            if path == "/api/v1/push/status":
                self._handle_device_push(path)
                return

            if path == "/api/v1/push/subscriptions":
                ctx = self._authorize(method="GET", path=path, required_scope="admin")
                if ctx is None:
                    return
                self._send_json(
                    200,
                    {"node_id": self.server.node_id, "subscriptions": self.server.push_manager.list_subscriptions()},
                    ctx=ctx,
                )
                return

            if parts[:4] == ["api", "v1", "chat", "threads"]:
                self._handle_chat_threads(path, parts[4:])
                return

            # Chat history requires `chat` scope (or loopback owner).
            if len(parts) == 5 and parts[:3] == ["api", "v1", "runs"] and parts[4] == "chat":
                ctx = self._authorize(method="GET", path=path, required_scope="chat")
                if ctx is None:
                    return
                resolve_run_dir(self.server.runs_root, parts[3])
                hist = self.server.chat_store.get_history(f"run:{parts[3]}")
                self._send_json(200, {"node_id": self.server.node_id, "run_key": parts[3], "messages": hist}, ctx=ctx)
                return

            if path in ("/api/v1/interventions", "/api/v1/interventions/patterns"):
                self._handle_interventions(path, query)
                return

            # All other read endpoints require `read` scope (or loopback owner).
            ctx = self._authorize(method="GET", path=path, required_scope="read")
            if ctx is None:
                return

            if path in ("/api/health", "/api/v1/health"):
                payload: dict[str, Any] = {"ok": True, "version": VERSION, "node_id": self.server.node_id}
                if ctx.principal and ctx.principal.is_loopback_owner:
                    payload["runs_root"] = str(self.server.runs_root)
                self._send_json(200, payload, ctx=ctx)
                return

            if path == "/api/v1/node":
                self._send_json(200, self._node_info_payload(ctx), ctx=ctx)
                return

            if path == "/api/v1/projects":
                self._send_json(
                    200,
                    {"node_id": self.server.node_id, "projects": self.server.project_registry.list_public()},
                    ctx=ctx,
                )
                return

            if len(parts) == 5 and parts[:3] == ["api", "v1", "projects"] and parts[4] == "ideas":
                pid = urllib.parse.unquote(parts[3])
                proj = self.server.project_registry.get(pid)
                if proj is None:
                    raise FileNotFoundError(f"project_not_found: {pid}")
                _sync_project_observations(self.server.idea_store, self.server.runs_root, proj)
                source = (query.get("source", ["all"])[0] or "all").strip()
                state = (query.get("state", ["active"])[0] or "active").strip()
                recurring = (query.get("recurring", ["0"])[0] or "0").strip().lower() in ("1", "true", "yes")
                include_stale = (query.get("include_stale", ["0"])[0] or "0").strip().lower() in ("1", "true", "yes")
                ideas = self.server.idea_store.list_ideas(
                    project_uid=proj["project_uid"],
                    source=source,
                    state=state,
                    recurring_only=recurring,
                    include_stale=include_stale,
                )
                self._send_json(
                    200,
                    {
                        "node_id": self.server.node_id,
                        "project_id": proj["project_id"],
                        "project_uid": proj["project_uid"],
                        "idea_capture_muted": bool(proj.get("idea_capture_muted")),
                        "ideas": ideas,
                    },
                    ctx=ctx,
                )
                return

            if len(parts) == 6 and parts[:3] == ["api", "v1", "projects"] and parts[4] == "ideas":
                pid = urllib.parse.unquote(parts[3])
                idea_id = urllib.parse.unquote(parts[5])
                proj = self.server.project_registry.get(pid)
                if proj is None:
                    raise FileNotFoundError(f"project_not_found: {pid}")
                _sync_project_observations(self.server.idea_store, self.server.runs_root, proj)
                idea = self.server.idea_store.get_idea(project_uid=proj["project_uid"], idea_id=idea_id)
                if idea is None:
                    raise FileNotFoundError(f"idea_not_found: {idea_id}")
                self._send_json(
                    200,
                    {
                        "node_id": self.server.node_id,
                        "project_id": proj["project_id"],
                        "project_uid": proj["project_uid"],
                        "idea": idea,
                    },
                    ctx=ctx,
                )
                return

            if path == "/api/v1/inbox":
                runs = discover_runs(self.server.runs_root)
                items = []
                for r in runs:
                    if r.get("open_question"):
                        st_d = resolve_run_dir(self.server.runs_root, r["run_key"])
                        pending = _pending_inbox_summary(st_d, r["open_question"])
                        items.append(
                            {
                                "node_id": self.server.node_id,
                                "run_key": r["run_key"],
                                "run_id": r["run_id"],
                                "host_name": r["host_name"],
                                "status": r["status"],
                                "open_question": r["open_question"],
                                "seam_comparison": r.get("seam_comparison"),
                                "consensus_status": r.get("consensus_status", "unverified"),
                                "managed": (st_d / "pipeline.json").exists(),
                                "decision_state": "queued" if pending else "open",
                                "pending_answers": pending,
                            }
                        )
                self._send_json(200, {"node_id": self.server.node_id, "items": items}, ctx=ctx)
                return

            if path == "/api/v1/drafts":
                is_owner = bool(ctx.principal and ctx.principal.is_loopback_owner)
                self._send_json(
                    200,
                    {"node_id": self.server.node_id, "drafts": self.server.chat_store.list_drafts(include_paths=is_owner)},
                    ctx=ctx,
                )
                return

            if len(parts) == 4 and parts[:3] == ["api", "v1", "drafts"]:
                is_owner = bool(ctx.principal and ctx.principal.is_loopback_owner)
                draft = self.server.chat_store.get_draft(parts[3])
                self._send_json(200, nc.ChatAndDraftStore.public_draft_view(draft, include_paths=is_owner), ctx=ctx)
                return

            if path == "/api/v1/push/vapid-key":
                self._send_json(200, self.server.push_manager.ensure_vapid_keys(), ctx=ctx)
                return

            if path == "/api/v1/secrets/status":
                provider = ns.get_secret_provider()
                raw_refs = (query.get("refs", [""])[0] or "").strip()
                refs = ns.validate_secret_refs([r.strip() for r in raw_refs.split(",") if r.strip()]) if raw_refs else []
                present = {ref: bool(provider.get_secret(ref)) for ref in refs}
                self._send_json(
                    200,
                    {"provider": provider.name, "available": provider.available(), "refs": present},
                    ctx=ctx,
                )
                return

            if path in ("/api/runs", "/api/v1/runs"):
                runs = discover_runs(self.server.runs_root, include_archived=query.get("include_archived") == ["1"])
                is_owner = bool(ctx.principal and ctx.principal.is_loopback_owner)
                for r in runs:
                    r["node_id"] = self.server.node_id
                    if not is_owner:
                        r.pop("state_dir", None)
                        r.pop("worktree_path", None)
                self._send_json(200, {"node_id": self.server.node_id, "runs": runs}, ctx=ctx)
                return

            # Normalize `/api/v1/runs/...` and legacy `/api/runs/...` into a single route list.
            run_parts = parts[2:] if parts[:2] == ["api", "v1"] else parts[1:] if parts[:1] == ["api"] else []
            if run_parts[:1] == ["runs"]:
                if len(run_parts) == 2:
                    detail = get_run_detail(self.server.runs_root, run_parts[1])
                    detail["node_id"] = self.server.node_id
                    detail["presentation"] = live.presentation(detail)
                    try:
                        st_d = resolve_run_dir(self.server.runs_root, run_parts[1])
                        app_rec = na._read_json_nofollow(st_d / "approval.json")
                        app_repo = str((app_rec or {}).get("repo_root") or (app_rec or {}).get("repo_path") or "").strip()
                        if app_repo:
                            matched_proj = self.server.project_registry.find_by_repo_path(app_repo)
                            if matched_proj:
                                detail["project_id"] = matched_proj["project_id"]
                                detail["project_uid"] = matched_proj["project_uid"]
                    except Exception:
                        pass
                    if ctx.principal and not ctx.principal.is_loopback_owner:
                        detail = _redact_remote_host_paths(detail)
                    self._send_json(200, detail, ctx=ctx)
                    return
                if len(run_parts) == 3 and run_parts[2] == "climb":
                    st_d = resolve_run_dir(self.server.runs_root, run_parts[1])
                    snap = _get_climb_snapshot(st_d)
                    if snap is None:
                        self._send_json(404, {"error": "climb_not_found"}, ctx=ctx)
                        return
                    if ctx.principal and not ctx.principal.is_loopback_owner:
                        snap = _redact_remote_host_paths(snap)
                    self._send_json(
                        200,
                        {"node_id": self.server.node_id, "run_key": run_parts[1], "climb": snap},
                        ctx=ctx,
                    )
                    return
                if len(run_parts) == 3 and run_parts[2] == "changes":
                    self._send_json(200, get_run_changes(self.server.runs_root, run_parts[1]), ctx=ctx)
                    return
                if len(run_parts) == 3 and run_parts[2] == "digest":
                    detail = get_run_detail(self.server.runs_root, run_parts[1])
                    if not detail.get("digest"):
                        self._send_json(404, {"error": "digest_not_found"}, ctx=ctx)
                        return
                    self._send_json(200, detail["digest"], ctx=ctx)
                    return
                if len(run_parts) == 3 and run_parts[2] == "events":
                    self._handle_sse_events(ctx, run_parts[1], query)
                    return
                if len(run_parts) == 4 and run_parts[2] == "evidence":
                    raw, ctype = read_evidence_file(self.server.runs_root, run_parts[1], run_parts[3])
                    self._send_bytes(
                        200,
                        raw,
                        ctype,
                        extra_headers={"Content-Security-Policy": "default-src 'none'; img-src 'self'; sandbox"},
                        ctx=ctx,
                    )
                    return

            self._send_json(404, {"error": "not_found"}, ctx=ctx)
        except FileNotFoundError as exc:
            self._send_json(404, {"error": str(exc)})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})

    def _read_json_body(self, ctx: ng.GatewayContext) -> dict[str, Any] | None:
        raw_len = (self.headers.get("Content-Length") or "0").strip()
        if not raw_len.isdigit():
            self._send_json(400, {"error": "invalid_content_length"}, ctx=ctx)
            return None
        length = int(raw_len)
        if length > 262144:
            self._send_json(413, {"error": "payload_too_large"}, ctx=ctx)
            return None
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw_body.decode("utf-8") or "{}")
            if not isinstance(body, dict):
                raise ValueError("JSON body must be an object")
            return body
        except Exception as exc:
            self._send_json(400, {"error": f"invalid_json: {exc}"}, ctx=ctx)
            return None

    def _resolve_project_inputs(self, ctx: ng.GatewayContext, body: dict[str, Any]) -> tuple[str, str]:
        """Resolve (repo_path, plan_path) enforcing registered-project-only access for remote callers."""
        project_id = str(body.get("project_id") or "").strip()
        if project_id:
            rec = self.server.project_registry.get(project_id)
            if rec is None:
                raise FileNotFoundError(f"registered project not found: {project_id}")
            return str(rec["repo_path"]), str(rec.get("plan_path") or "")
        if ctx.is_public_host or not (ctx.principal and ctx.principal.is_loopback_owner):
            raise PermissionError("remote_path_forbidden")
        repo = body.get("repo")
        plan = body.get("plan", "")
        if not isinstance(repo, str) or not repo.strip() or not isinstance(plan, str):
            raise ValueError("A repository path is required. Plan must be a path if supplied.")
        return repo.strip(), plan.strip()

    def _thread_project(self, project_id: Any, thread: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Resolve only registered projects and pin existing threads to the original registration."""
        bound_id = thread.get("project_id") if thread else None
        if project_id is None:
            project_id = bound_id
        if project_id is None:
            return None
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("invalid project_id")
        project = self.server.project_registry.get(project_id)
        if not project:
            raise FileNotFoundError("project_not_found")
        if bound_id and (bound_id != project["project_id"] or thread["project_uid"] != project["project_uid"]):
            raise ValueError("thread_project_mismatch")
        return project

    def _authorize_private(self, path: str, *, write_scope: str | None = "chat") -> ng.GatewayContext | None:
        """Require credentials even on loopback and pin writes to this exact Origin."""
        mutate = self.command == "POST"
        # Unlike the public loopback shell, private records always require credentials.
        # Report absent credentials consistently before the gateway's POST CSRF check.
        if not self.headers.get("Authorization") and not self.headers.get("X-Nestra-CSRF"):
            self._send_json(401, {"error": "authentication_required"})
            return None
        ctx = self._authorize(method=self.command, path=path, required_scope=write_scope if mutate else "read")
        if ctx is None:
            return None
        principal = ctx.principal
        if principal is None or (principal.is_loopback_owner and not hmac.compare_digest(
            self.headers.get("X-Nestra-CSRF", ""), self.server.csrf_token
        )):
            self._send_json(401, {"error": "authentication_required"}, ctx=ctx)
            return None
        if not mutate:
            return ctx
        host = ctx.canonical_host
        host = f"[{host}]" if ":" in host else host
        scheme = "https" if ctx.is_public_host else "http"
        explicit = f"{scheme}://{host}:{ctx.effective_host_port}"
        expected = ng.normalize_origin(explicit, allow_http_loopback=True)
        origin = self.headers.get("Origin", "").strip().lower()
        if origin not in (expected, explicit):
            self._send_json(403, {"error": "forbidden_origin"}, ctx=ctx)
            return None
        return ctx

    def _handle_project_setup(self, path: str) -> None:
        ctx = self._authorize_private(path, write_scope="decide")
        if ctx is None:
            return
        principal = ctx.principal
        if not principal or not all(principal.has_scope(scope) for scope in setup.SCOPES):
            self._send_json(403, {"error": "insufficient_scope"}, ctx=ctx)
            return
        body = self._read_json_body(ctx)
        if body is None:
            return
        service = self.server.project_setup
        owner = (principal.device_id or "local", principal.credential_generation, principal.permissions_revision)
        def recheck() -> None:
            active, reason = self.server.device_store.check_principal_access(principal, required_scopes=setup.SCOPES)
            if not active:
                raise setup.SetupError(reason, 401 if reason == "device_revoked" else 403)

        try:
            recheck()
            if path == "/api/v1/shared-folders/list" and not body:
                data = service.shared.list()
            elif path == "/api/v1/shared-folders/choose" and not body:
                if ctx.is_public_host or not principal.is_loopback_owner:
                    raise setup.SetupError("local_only", 403)
                data = service.shared.choose(owner)
            elif (path == "/api/v1/shared-folders/browse" and "location" in body
                  and body.keys() <= {"location", "offset"}):
                data = service.shared.browse(body["location"], body.get("offset", 0))
                recheck()
            elif path == "/api/v1/shared-folders/preview" and set(body) == {"action", "target"}:
                data = service.shared.preview(owner, body["action"], body["target"])
            elif path == "/api/v1/shared-folders/apply" and set(body) == {"ticket"}:
                data = service.shared.apply(owner, body["ticket"], recheck=recheck)
            elif path == "/api/v1/project-setup/browse" and set(body) == {"folder"}:
                data = service.browse(body["folder"])
            elif (path == "/api/v1/project-setup/preview" and {"mode", "folder"} <= body.keys()
                  and body.keys() <= {"mode", "folder", "name"}):
                data = service.preview(owner, body["mode"], body["folder"], body.get("name", ""))
            elif path == "/api/v1/project-setup/apply" and set(body) == {"ticket"}:
                data = service.apply(owner, body["ticket"], recheck=recheck)
            else:
                raise setup.SetupError("invalid_folder")
            self._send_json(200, {"node_id": self.server.node_id, **data}, ctx=ctx)
        except setup.SetupError as exc:
            self._send_json(exc.status, {"error": exc.code}, ctx=ctx)
        except FileNotFoundError:
            self._send_json(404, {"error": "folder_not_found"}, ctx=ctx)
        except FileExistsError:
            self._send_json(409, {"error": "folder_exists"}, ctx=ctx)
        except (OSError, ValueError, RuntimeError):
            self._send_json(409, {"error": "unsafe_repository"}, ctx=ctx)

    def _handle_interventions(self, path: str, query: dict[str, list[str]]) -> None:
        ctx = self._authorize_private(path)
        if ctx is None:
            return
        store = self.server.intervention_store
        payload = {"node_id": self.server.node_id}
        if self.command == "POST":
            body = self._read_json_body(ctx)
            if body is None:
                return
            project = self._thread_project(body.get("project_id"))
            if not project:
                raise ValueError("project_id is required")
            fingerprint = None
            if path.endswith("/propose-one"):
                fingerprint = body.get("fingerprint")
                if not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{24}", fingerprint):
                    raise ValueError("invalid intervention fingerprint")
                if body.get("project_uid") != project["project_uid"]:
                    raise ValueError("project registration changed")
            ideas = store.propose_automation_ideas(
                self.server.idea_store, project_id=project["project_id"], project_uid=project["project_uid"],
                min_occurrences=body.get("min_occurrences", 2), fingerprint=fingerprint,
            )
            payload.update(project_id=project["project_id"], project_uid=project["project_uid"], created=len(ideas))
            if fingerprint is None:
                payload["ideas"] = ideas
        else:
            project_id = query.get("project_id", [None])[0]
            uid = query.get("project_uid", [None])[0]
            if project_id:
                project = self._thread_project(project_id)
                if uid is not None and uid != project["project_uid"]:
                    empty = ({"delegatable_friction": [], "owner_decisions": [], "recent": []}
                             if path.endswith("/patterns") else {"interventions": []})
                    self._send_json(200, {**payload, **empty}, ctx=ctx)
                    return
                uid = project["project_uid"]
                payload.update(project_id=project_id, project_uid=uid)
            if path.endswith("/patterns"):
                payload.update(store.analyze_patterns(project_id, project_uid=uid, recent=20 if project_id else 0))
            else:
                limit = int(query.get("limit", ["100"])[0])
                if not 1 <= limit <= 1000:
                    raise ValueError("limit must be between 1 and 1000")
                payload["interventions"] = store.list_entries(limit, project_id, query.get("category", [None])[0], project_uid=uid)
        self._send_json(200, payload, ctx=ctx)

    def _stream_turn_sse(self, ctx: ng.GatewayContext, thread_id: str, turn_id: str, *, allow_code_read: bool = False) -> None:
        store = self.server.chat_store
        # Verify turn and thread access before sending 200 SSE headers.
        initial = store.get_turn(thread_id, turn_id)
        needs_code = bool(initial.get("code_read_enabled") or store.thread_has_code_read_turns(thread_id))
        if needs_code and not allow_code_read:
            self._send_json(403, {"error": "insufficient_scope", "required_scope": "code_read"}, ctx=ctx)
            return
        req_scopes = ("chat", "code_read") if needs_code else ("chat",)
        ok_init, reason_init = self.server.device_store.check_principal_access(ctx.principal, required_scopes=req_scopes)
        if not ok_init:
            if reason_init == "device_revoked":
                self._send_json(401, {"error": "device_revoked"}, ctx=ctx)
            else:
                self._send_json(403, {"error": "insufficient_scope", "detail": reason_init}, ctx=ctx)
            return
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        raw_last = self.headers.get("Last-Event-ID") or (query.get("after_seq", ["0"])[0])
        try:
            cursor = max(0, int(str(raw_last).strip() or "0"))
        except ValueError:
            cursor = 0

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        last_write = time.monotonic()
        terminal_events = {"completed", "failed", "cancelled"}

        def _check_turn_access() -> bool:
            ok_acc, reason = self.server.device_store.check_principal_access(ctx.principal, required_scopes=req_scopes)
            if ok_acc:
                return True
            ev_name = "revoked" if reason == "device_revoked" else "permissions_changed"
            payload = {"error": "device_revoked"} if reason == "device_revoked" else {"reason": reason}
            frame = f"event: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            self.wfile.write(frame.encode("utf-8"))
            self.wfile.flush()
            return False

        def _emit_events(batch: list[dict[str, Any]]) -> bool:
            nonlocal cursor, last_write
            for ev in batch:
                if not _check_turn_access():
                    return True
                seq = int(ev.get("seq") or 0)
                ev_name = str(ev.get("event") or "message")
                data_json = (
                    json.dumps(ev, ensure_ascii=False)
                    .replace("\u2028", "\\u2028")
                    .replace("\u2029", "\\u2029")
                )
                frame = f"id: {seq}\nevent: {ev_name}\ndata: {data_json}\n\n"
                self.wfile.write(frame.encode("utf-8"))
                self.wfile.flush()
                cursor = max(cursor, seq)
                last_write = time.monotonic()
                if ev_name in terminal_events:
                    return True
            return False

        try:
            while True:  # A live turn ends on a terminal event, disconnection or lost access.
                if not _check_turn_access():
                    return
                if _emit_events(store.read_turn_events(thread_id, turn_id, after_seq=cursor)):
                    return
                cur = store.get_turn(thread_id, turn_id)
                if cur.get("status") in terminal_events:
                    _emit_events(store.read_turn_events(thread_id, turn_id, after_seq=cursor))
                    return
                if time.monotonic() - last_write >= 15.0:
                    if not _check_turn_access():
                        return
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    last_write = time.monotonic()
                time.sleep(0.15)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _handle_chat_threads(self, path: str, tail: list[str]) -> None:
        mutate = self.command == "POST"
        ctx = self._authorize_private(path)
        if ctx is None:
            return
        principal = ctx.principal
        # Strict scope separation: `admin` on paired devices NEVER implies `code_read`.
        allow_code_read = bool(
            principal and (
                principal.is_loopback_owner
                or "code_read" in principal.scopes
            )
        )
        store = self.server.chat_store
        node_id = self.server.node_id
        if len(tail) == 2 and tail[1] == "workspace":
            import nestra_workspace as workspace
            try:
                _climb_owner(self.server, principal)
                api = workspace.Workspace(self.server, principal, tail[0], discover_runs, approve_via_cockpit)
                if mutate:
                    body = self._read_json_body(ctx)
                    if body is None:
                        return
                    if isinstance(body, dict) and body.get("action") == "library":
                        self._send_json(200, api.library_choice(body), ctx=ctx)
                        return
                    api.submit(body)
                self._send_json(202 if mutate else 200, api.view(), ctx=ctx)
            except PermissionError as exc:
                reason = "manual_review_required_on_mac" if str(exc) == "manual_review_required_on_mac" else "insufficient_scope"
                self._send_json(403, {"error": reason}, ctx=ctx)
            except updates.UpdateError:
                self._send_json(409, {"error": "worker_unavailable"}, ctx=ctx)
            except workspace.Conflict as exc:
                self._send_json(409, {"error": str(exc)}, ctx=ctx)
            except FileNotFoundError:
                self._send_json(404, {"error": "not_found"}, ctx=ctx)
            except (ValueError, KeyError, TypeError, RuntimeError, OSError):
                self._send_json(400, {"error": "invalid_workspace_request"}, ctx=ctx)
            return
        if not mutate:
            if not tail:
                self._send_json(
                    200,
                    {"node_id": node_id, "threads": store.list_threads(allow_code_read=allow_code_read)},
                    ctx=ctx,
                )
            elif len(tail) == 2 and tail[1] == "messages":
                if not allow_code_read and store.thread_has_code_read_turns(tail[0]):
                    self._send_json(403, {"error": "insufficient_scope", "required_scope": "code_read"}, ctx=ctx)
                    return
                messages = store.get_thread_messages(tail[0])
                self._send_json(200, {"node_id": node_id, "thread_id": tail[0], "messages": messages}, ctx=ctx)
            elif len(tail) == 3 and tail[1] == "turns":
                turn = store.get_turn(tail[0], tail[2])
                if not allow_code_read and (turn.get("code_read_enabled") or store.thread_has_code_read_turns(tail[0])):
                    self._send_json(403, {"error": "insufficient_scope", "required_scope": "code_read"}, ctx=ctx)
                    return
                events = store.read_turn_events(tail[0], tail[2])
                self._send_json(200, {"node_id": node_id, "turn": turn, "events": events}, ctx=ctx)
            elif len(tail) == 4 and tail[1] == "turns" and tail[3] == "stream":
                self._stream_turn_sse(ctx, tail[0], tail[2], allow_code_read=allow_code_read)
            else:
                self._send_json(404, {"error": "not_found"}, ctx=ctx)
            return

        body = self._read_json_body(ctx)
        if body is None:
            return
        if not tail:
            project = self._thread_project(body.get("project_id"))
            thread = store.create_thread(
                title=body.get("title", ""),
                project_id=project["project_id"] if project else None,
                project_uid=project["project_uid"] if project else None,
            )
            self._send_json(201, {"node_id": node_id, "thread": thread}, ctx=ctx)
            return
        if len(tail) == 4 and tail[1] == "turns" and tail[3] == "control":
            if ctx.is_public_host or not (principal and principal.is_loopback_owner):
                self._send_json(403, {"error": "local_owner_required"}, ctx=ctx)
                return
            try:
                result = store.computer_control(tail[0], tail[2], body)
            except (OSError, ValueError, TypeError):
                self._send_json(409, {"error": "computer_action_unavailable"}, ctx=ctx)
                return
            self._send_json(200, result, ctx=ctx)
            return
        if len(tail) == 4 and tail[1] == "turns" and tail[3] == "cancel":
            existing = store.get_turn(tail[0], tail[2])
            if not allow_code_read and (existing.get("code_read_enabled") or store.thread_has_code_read_turns(tail[0])):
                self._send_json(403, {"error": "insufficient_scope", "required_scope": "code_read"}, ctx=ctx)
                return
            turn = store.cancel_turn(tail[0], tail[2])
            self._send_json(200, {"node_id": node_id, "turn": turn}, ctx=ctx)
            return
        if len(tail) != 2 or tail[1] not in ("messages", "plan", "turns"):
            self._send_json(404, {"error": "not_found"}, ctx=ctx)
            return
        thread_id, action = tail
        try:
            if not allow_code_read and store.thread_has_code_read_turns(thread_id):
                self._send_json(403, {"error": "insufficient_scope", "required_scope": "code_read"}, ctx=ctx)
                return
            if action == "turns":
                if "computer" in body:
                    if ctx.is_public_host or not (principal and principal.is_loopback_owner):
                        self._send_json(403, {"error": "local_owner_required"}, ctx=ctx)
                        return
                    if not isinstance(body["computer"], dict):
                        raise ValueError("invalid_computer_scope")
                thread = store.get_thread(thread_id)
                project = self._thread_project(body.get("project_id"), thread)
                repo_path = Path(project["repo_path"]) if (project and project.get("repo_path")) else None
                result = store.submit_turn(
                    thread_id,
                    body.get("message"),
                    client_turn_id=body.get("client_turn_id"),
                    context=body.get("context"),
                    intent=body.get("intent"),
                    action_id=body.get("action_id"),
                    allow_project_setup=bool(principal and all(principal.has_scope(s) for s in setup.SCOPES)),
                    setup_default_folder=self.server.project_setup.chat_default,
                    computer_selection=body.get("computer"),
                    targets=self.server.project_registry.chat_targets(),
                    resolve_project=self.server.project_registry.get,
                    planning_access=lambda: self.server.device_store.check_principal_access(
                        principal, required_scopes=("chat", "code_read") if allow_code_read else ("chat",))[0],
                    project_id=project["project_id"] if project else None,
                    project_uid=project["project_uid"] if project else None,
                    node_id=node_id,
                    repo_path=repo_path,
                    allow_code_read=allow_code_read,
                    snapshot=lambda th: _chat_snapshot(self.server, self._thread_project(body.get("project_id"), th)),
                    climb_snapshot=lambda rk: _load_climb_snapshot_for_chat(self.server, rk, project),
                    author=principal.label if principal else "owner",
                )
                self._send_json(202, {"node_id": node_id, **result}, ctx=ctx)
                return
            if action == "messages":
                result = store.send_thread_message(
                    thread_id, body.get("message"),
                    snapshot=lambda thread: _chat_snapshot(self.server, self._thread_project(None, thread)),
                )
                self._send_json(200, {"node_id": node_id, **result}, ctx=ctx)
                return
            thread = store.get_thread(thread_id)
            project = self._thread_project(body.get("project_id"), thread)
            if not project:
                raise ValueError("project_id required for cluster chat plan")
            draft = store.create_plan_from_thread(
                thread_id, project["project_id"], project_uid=project["project_uid"],
                node_id=node_id, repo_path=Path(project["repo_path"]), author=principal.label,
                allow_code_read=allow_code_read,
            )
            self._send_json(201, store.public_draft_view(draft, include_paths=principal.is_loopback_owner), ctx=ctx)
        except PermissionError:
            self._send_json(403, {"error": "insufficient_scope", "required_scope": "code_read"}, ctx=ctx)
        except nc.ActionConsumedError as exc:
            self._send_json(409, {"error": "action_already_consumed", "detail": str(exc)}, ctx=ctx)
        except nc.TurnConflictError as exc:
            self._send_json(409, {"error": "active_turn_in_progress", "detail": str(exc)}, ctx=ctx)
        except nc.ModelUnavailable:
            self._send_json(503, {"error": "model_unavailable", "thread_id": thread_id}, ctx=ctx)

    def do_POST(self) -> None:  # noqa: N802
        with self.server.admission.admit() as accepted:
            if not accepted:
                self._send_json(503, {"error": "host_restarting"}, extra_headers={"Retry-After": "2"})
                return
            self._post()

    def _post(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/") if p]

        try:
            # Unauthenticated single-use pairing completion (rate-limited + exact Origin enforced!).
            if path == "/api/v1/pair/complete":
                ctx = self._authorize(
                    method="POST", path=path, required_scope=None, allow_unauthenticated_remote=True
                )
                if ctx is None:
                    return
                body = self._read_json_body(ctx)
                if body is None:
                    return
                code_str = str(body.get("code") or "")
                label = str(body.get("label") or "").strip() or None
                status_code, payload = self.server.device_store.redeem_pairing_challenge(
                    code=code_str, device_label=label
                )
                self._send_json(status_code, payload, ctx=ctx)
                return

            if path.startswith(("/api/v1/project-setup/", "/api/v1/shared-folders/")):
                self._handle_project_setup(path)
                return

            # Admin endpoints: pairing start, device revoke, project registration.
            if path == "/api/v1/pair/start":
                ctx = self._authorize(method="POST", path=path, required_scope="admin")
                if ctx is None:
                    return
                body = self._read_json_body(ctx)
                if body is None:
                    return
                raw_scopes = body.get("scopes", ["read"])
                if isinstance(raw_scopes, str):
                    raw_scopes = [s.strip() for s in raw_scopes.split(",") if s.strip()]
                if not isinstance(raw_scopes, list):
                    raise ValueError("scopes must be a list of scope names")
                norm_scopes = na.normalize_scopes(raw_scopes)
                if ctx.principal and not ctx.principal.is_loopback_owner:
                    if not set(norm_scopes).issubset(ctx.principal.scopes):
                        self._send_json(
                            403,
                            {
                                "error": "scope_escalation_forbidden",
                                "requested_scopes": norm_scopes,
                                "granted_scopes": sorted(ctx.principal.scopes),
                            },
                            ctx=ctx,
                        )
                        return
                ttl = int(body.get("ttl_seconds") or na.DEFAULT_PAIR_TTL_SECONDS)
                label = str(body.get("label") or "Paired device")
                challenge = self.server.device_store.create_pairing_challenge(
                    scopes=norm_scopes, label=label, ttl_seconds=ttl
                )
                raw_origin = str(body.get("origin") or "").strip()
                pair_origin = ""
                if raw_origin:
                    cand = ng.normalize_origin(raw_origin, allow_http_loopback=True)
                    is_owner = bool(ctx.principal and ctx.principal.is_loopback_owner)
                    allowed_origins = set(self.server.public_origins)
                    if is_owner:
                        allowed_origins.add(f"http://127.0.0.1:{self.server.server_port}")
                        allowed_origins.add(f"http://localhost:{self.server.server_port}")
                    if cand not in allowed_origins:
                        raise ValueError("pairing_origin_not_allowed")
                    pair_origin = cand
                elif self.server.public_origins:
                    pair_origin = self.server.public_origins[0]
                if pair_origin:
                    uri = nqr.build_pairing_uri(
                        origin=pair_origin,
                        node_id=self.server.node_id,
                        code=challenge["code"],
                        scopes=challenge["scopes"],
                        expires_at=challenge["expires_at"],
                        label=challenge["label"],
                    )
                    challenge["pairing_uri"] = uri
                    challenge["origin"] = pair_origin
                    challenge["qr_svg"] = nqr.render_qr_svg(uri)
                self._send_json(201, challenge, ctx=ctx)
                return

            if len(parts) == 5 and parts[:3] == ["api", "v1", "devices"] and parts[4] == "scopes":
                ctx = self._authorize(method="POST", path=path, required_scope="admin")
                if ctx is None:
                    return
                # Only the local loopback Mac owner may edit device permissions (never a remote paired device).
                if ctx.is_public_host or not (ctx.principal and ctx.principal.is_loopback_owner):
                    self._send_json(403, {"error": "loopback_admin_required"}, ctx=ctx)
                    return
                body = self._read_json_body(ctx)
                if body is None:
                    return
                expected_rev = body.get("expected_revision")
                if expected_rev is not None and (isinstance(expected_rev, bool) or not isinstance(expected_rev, int)):
                    raise ValueError("expected_revision must be an integer")
                role_val = body.get("role")
                scopes_val = body.get("scopes")
                if scopes_val is not None and not isinstance(scopes_val, list):
                    raise ValueError("scopes must be a list of scope names")
                if role_val is not None and not isinstance(role_val, str):
                    raise ValueError("role must be a string")
                try:
                    res = self.server.device_store.update_device_scopes(
                        parts[3],
                        scopes=scopes_val,
                        role=role_val,
                        expected_revision=expected_rev,
                    )
                except (na.PermissionConflictError, na.DeviceRevokedError) as exc:
                    self._send_json(409, {"error": "permission_conflict", "detail": str(exc)}, ctx=ctx)
                    return
                self._send_json(200, res, ctx=ctx)
                return

            if len(parts) == 5 and parts[:3] == ["api", "v1", "devices"] and parts[4] == "revoke":
                ctx = self._authorize(method="POST", path=path, required_scope="admin")
                if ctx is None:
                    return
                res = self.server.device_store.revoke_device(parts[3])
                self._send_json(200, res, ctx=ctx)
                return

            if path == "/api/v1/projects":
                ctx = self._authorize(method="POST", path=path, required_scope="admin")
                if ctx is None:
                    return
                if ctx.is_public_host or not (ctx.principal and ctx.principal.is_loopback_owner):
                    self._send_json(403, {"error": "loopback_admin_required"}, ctx=ctx)
                    return
                body = self._read_json_body(ctx)
                if body is None:
                    return
                rec = self.server.project_registry.register(
                    project_id=str(body.get("project_id") or ""),
                    repo_path=Path(str(body.get("repo") or "")),
                    plan_path=str(body.get("plan") or ""),
                    label=str(body.get("label") or ""),
                )
                self._send_json(201, rec, ctx=ctx)
                return

            if path == "/api/v1/push/register":
                self._handle_device_push(path)
                return

            if path == "/api/v1/push/test":
                ctx = self._authorize(method="POST", path=path, required_scope="admin")
                if ctx is None:
                    return
                res = self.server.push_manager.notify_decision_needed()
                self._send_json(200, res, ctx=ctx)
                return

            if path == "/api/v1/push/subscribe":
                ctx = self._authorize(method="POST", path=path, required_scope="read")
                if ctx is None:
                    return
                body = self._read_json_body(ctx)
                if body is None:
                    return
                sub = self.server.push_manager.register_subscription(
                    endpoint=str(body.get("endpoint") or ""),
                    device_id=ctx.principal.device_id if ctx.principal else None,
                    keys=body.get("keys") if isinstance(body.get("keys"), dict) else None,
                )
                self._send_json(201, sub, ctx=ctx)
                return

            if parts[:4] == ["api", "v1", "chat", "threads"]:
                self._handle_chat_threads(path, parts[4:])
                return

            # Project Chat (`chat` scope ONLY: read-only Consult + immutable Plan drafts; NEVER executes or approves!).
            if len(parts) == 6 and parts[:3] == ["api", "v1", "runs"] and parts[4:] == ["chat", "consult"]:
                ctx = self._authorize(method="POST", path=path, required_scope="chat")
                if ctx is None:
                    return
                body = self._read_json_body(ctx)
                if body is None:
                    return
                run_key = parts[3]
                detail = get_run_detail(self.server.runs_root, run_key)
                changes = get_run_changes(self.server.runs_root, run_key)
                worker_version = None
                if live.version():
                    directory = resolve_run_dir(self.server.runs_root, run_key)
                    if not pipeline.is_mirror(directory):
                        _, approval = nr._load_and_verify_approval(directory)
                        worker_version = approval.get("worker_version")
                entry = self.server.chat_store.append_consult_exchange(
                    worker_version=worker_version,
                    scope_key=f"run:{run_key}",
                    question=str(body.get("message") or ""),
                    run_snapshot=detail,
                    changes=changes,
                    author=(ctx.principal.label if ctx.principal else "owner"),
                )
                self._send_json(200, {"node_id": self.server.node_id, "run_key": run_key, "entry": entry}, ctx=ctx)
                return

            if path == "/api/v1/drafts":
                ctx = self._authorize(method="POST", path=path, required_scope="chat")
                if ctx is None:
                    return
                body = self._read_json_body(ctx)
                if body is None:
                    return
                repo_str, _ = self._resolve_project_inputs(ctx, body)
                project_id = str(body.get("project_id") or "").strip() or None
                raw_source_ids = body.get("source_idea_ids")
                source_idea_ids: list[str] = []
                linked_proj_uid: str | None = None
                if raw_source_ids is not None:
                    if not isinstance(raw_source_ids, list) or not all(isinstance(x, str) and x.strip() for x in raw_source_ids):
                        raise ValueError("source_idea_ids must be a list of idea IDs")
                    source_idea_ids = [x.strip() for x in raw_source_ids]
                    if source_idea_ids:
                        if not project_id:
                            raise ValueError("project_id is required when linking source_idea_ids")
                        proj = self.server.project_registry.get(project_id)
                        if proj is None:
                            raise FileNotFoundError(f"project_not_found: {project_id}")
                        linked_proj_uid = proj["project_uid"]
                        self.server.idea_store.get_ideas_by_ids(project_uid=linked_proj_uid, idea_ids=source_idea_ids)
                allow_code_read_draft = bool(
                    ctx.principal and (ctx.principal.is_loopback_owner or "code_read" in ctx.principal.scopes)
                )
                draft = self.server.chat_store.create_plan_draft(
                    node_id=self.server.node_id,
                    repo_path=Path(repo_str),
                    project_id=project_id,
                    vision=str(body.get("vision") or ""),
                    allowed_scope=body.get("allowed_scope") if isinstance(body.get("allowed_scope"), list) else None,
                    limits=body.get("limits") if isinstance(body.get("limits"), dict) else None,
                    secret_refs=body.get("secrets") if isinstance(body.get("secrets"), list) else None,
                    author=(ctx.principal.label if ctx.principal else "owner"),
                    allow_code_read=allow_code_read_draft,
                )
                if linked_proj_uid and source_idea_ids:
                    for iid in source_idea_ids:
                        self.server.idea_store.link_draft(
                            project_uid=linked_proj_uid,
                            idea_id=iid,
                            draft_id=draft["draft_id"],
                        )
                is_owner = bool(ctx.principal and ctx.principal.is_loopback_owner)
                self._send_json(201, nc.ChatAndDraftStore.public_draft_view(draft, include_paths=is_owner), ctx=ctx)
                return

            if path in ("/api/v1/interventions/propose-ideas", "/api/v1/interventions/propose-one"):
                self._handle_interventions(path, {})
                return

            # Idea Hive capture & read-only Explore (`chat` scope — NEVER executes or approves!).
            if len(parts) == 5 and parts[:3] == ["api", "v1", "projects"] and parts[4] == "ideas":
                ctx = self._authorize(method="POST", path=path, required_scope="chat")
                if ctx is None:
                    return
                body = self._read_json_body(ctx)
                if body is None:
                    return
                pid = urllib.parse.unquote(parts[3])
                proj = self.server.project_registry.get(pid)
                if proj is None:
                    raise FileNotFoundError(f"project_not_found: {pid}")
                idea, created = self.server.idea_store.add_idea(
                    project_uid=proj["project_uid"],
                    text=body.get("text") if isinstance(body.get("text"), str) else "",
                    kind=body.get("kind") if isinstance(body.get("kind"), str) else "idea",
                    why=body.get("why") if isinstance(body.get("why"), str) else "",
                    source={"role": "owner"},
                )
                self._send_json(
                    201 if created else 200,
                    {"node_id": self.server.node_id, "created": created, "idea": idea},
                    ctx=ctx,
                )
                return

            if len(parts) == 6 and parts[:3] == ["api", "v1", "projects"] and parts[4:] == ["ideas", "explore"]:
                ctx = self._authorize(method="POST", path=path, required_scope="chat")
                if ctx is None:
                    return
                body = self._read_json_body(ctx)
                if body is None:
                    return
                pid = urllib.parse.unquote(parts[3])
                proj = self.server.project_registry.get(pid)
                if proj is None:
                    raise FileNotFoundError(f"project_not_found: {pid}")
                _sync_project_observations(self.server.idea_store, self.server.runs_root, proj)
                idea_ids = body.get("idea_ids")
                selected = self.server.idea_store.get_ideas_by_ids(
                    project_uid=proj["project_uid"],
                    idea_ids=idea_ids,
                )
                question = body.get("question", "")
                if not isinstance(question, str):
                    raise ValueError("question must be a string")
                exchange = self.server.chat_store.append_project_consult_exchange(
                    project_uid=proj["project_uid"],
                    project_snapshot=_build_project_snapshot(proj),
                    selected_ideas=selected,
                    question=question,
                    author=(ctx.principal.label if ctx.principal else "owner"),
                )
                self._send_json(
                    200,
                    {
                        "node_id": self.server.node_id,
                        "project_id": proj["project_id"],
                        "project_uid": proj["project_uid"],
                        "exchange": exchange,
                    },
                    ctx=ctx,
                )
                return

            # POST /api/v1/runs/<key>/actions/archive allows either independent capability.
            if len(parts) == 6 and parts[:3] == ["api", "v1", "runs"] and parts[4:] == ["actions", "archive"]:
                ctx = self._authorize_private(path, write_scope=None)
                if ctx is None:
                    return
                principal = ctx.principal
                if not principal or not (principal.has_scope("decide") or principal.has_scope("admin")):
                    self._send_json(403, {"error": "insufficient_scope"}, ctx=ctx)
                    return
                if self._read_json_body(ctx) is None:
                    return
                code, payload = archive_run(self.server.runs_root, parts[3], archived_by=principal.device_id or "owner")
                payload["node_id"] = self.server.node_id
                self._send_json(code, payload, ctx=ctx)
                return

            # Decide endpoints: inspect-plan, approve, draft approve, decision inbox answer, run actions, Idea Hive state/settings.
            ctx = self._authorize(method="POST", path=path, required_scope="decide")
            if ctx is None:
                return
            body = self._read_json_body(ctx)
            if body is None:
                return

            if len(parts) == 7 and parts[:3] == ["api", "v1", "projects"] and parts[4] == "ideas" and parts[6] == "state":
                pid = urllib.parse.unquote(parts[3])
                idea_id = urllib.parse.unquote(parts[5])
                proj = self.server.project_registry.get(pid)
                if proj is None:
                    raise FileNotFoundError(f"project_not_found: {pid}")
                try:
                    updated = self.server.idea_store.set_state(
                        project_uid=proj["project_uid"],
                        idea_id=idea_id,
                        state=body.get("state") if isinstance(body.get("state"), str) else "",
                        candidate_version=body["candidate_version"] if "candidate_version" in body and body["candidate_version"] is not None else None,
                        candidate_note=body["candidate_note"] if "candidate_note" in body and body["candidate_note"] is not None else None,
                    )
                except KeyError as exc:
                    raise FileNotFoundError(f"idea_not_found: {idea_id}") from exc
                self._send_json(
                    200,
                    {
                        "node_id": self.server.node_id,
                        "project_id": proj["project_id"],
                        "project_uid": proj["project_uid"],
                        "idea": updated,
                    },
                    ctx=ctx,
                )
                return

            if len(parts) == 6 and parts[:3] == ["api", "v1", "projects"] and parts[4:] == ["ideas", "settings"]:
                pid = urllib.parse.unquote(parts[3])
                muted = body.get("idea_capture_muted")
                if not isinstance(muted, bool):
                    raise ValueError("idea_capture_muted must be a boolean")
                try:
                    updated_proj = self.server.project_registry.set_idea_capture_muted(pid, muted)
                except KeyError as exc:
                    raise FileNotFoundError(f"project_not_found: {pid}") from exc
                self._send_json(
                    200,
                    {
                        "node_id": self.server.node_id,
                        "project_id": updated_proj["project_id"],
                        "project_uid": updated_proj["project_uid"],
                        "idea_capture_muted": bool(updated_proj.get("idea_capture_muted")),
                    },
                    ctx=ctx,
                )
                return

            if len(parts) == 5 and parts[:3] == ["api", "v1", "drafts"] and parts[4] == "approve":
                # Require explicit binding of node_id, base_commit, plan_sha256, and run_id —
                # serialized atomically per draft under ChatAndDraftStore lock (prevents parallel double approval!).
                req_node = str(body.get("node_id") or "").strip()
                req_base = str(body.get("base_commit") or "").strip()
                req_sha = str(body.get("plan_sha256") or "").strip()
                run_id = str(body.get("run_id") or "").strip()
                if not run_id:
                    raise ValueError("run_id is required")

                is_loopback = bool(ctx.principal and ctx.principal.is_loopback_owner)

                def _do_approve(draft: dict[str, Any]) -> dict[str, Any]:
                    if req_node != self.server.node_id or draft.get("node_id") != self.server.node_id:
                        raise ValueError("draft_node_mismatch")
                    if req_sha != draft.get("plan_sha256") or nr._canonical_hash(draft["plan"]) != draft.get("plan_sha256"):
                        raise ValueError("draft_plan_sha256_mismatch")
                    if req_base != draft.get("base_commit"):
                        raise ValueError("draft_base_commit_mismatch")
                    if draft.get("planning_target"):
                        repo = Path(draft["repo_path"])
                        if nc.revision.branch(repo) != draft["planning_target"]:
                            raise ValueError("draft_target_changed")
                        if draft.get("project_uid"):
                            reg = self.server.project_registry.get(draft["project_id"])
                            if (not reg or reg.get("project_uid") != draft["project_uid"]
                                    or Path(reg["repo_path"]).resolve() != repo.resolve()):
                                raise ValueError("draft_project_changed")
                    _validate_climb_identity(
                        self.server,
                        draft["plan"],
                        expected_repo_path=Path(str(draft["repo_path"])),
                        expected_base_sha=draft["base_commit"],
                        expected_project_id=draft.get("project_id"),
                        expected_project_uid=draft.get("project_uid"),
                        require_head_match=True,
                    )
                    if not is_loopback:
                        gate = nc.evaluate_plan_execution_gate(draft["plan"])
                        if gate["execution_gate"] != "ready":
                            raise PermissionError(f"manual_review_required_on_mac:{gate['reason']}")
                    repo_path = Path(str(draft["repo_path"]))
                    # Materialize canonical plan cleanly outside the repo, passing verified `expected_base_sha`
                    # all the way into `approve_plan()` so worktree creation pins that exact SHA (zero TOCTOU!).
                    tmp_fd, tmp_plan_name = tempfile.mkstemp(
                        prefix=".draft-approve-", suffix=".json", dir=str(self.server.device_store.auth_dir)
                    )
                    tmp_plan_path = Path(tmp_plan_name)
                    try:
                        os.fchmod(tmp_fd, 0o600)
                        os.write(tmp_fd, json.dumps(draft["plan"], indent=2, ensure_ascii=False).encode("utf-8"))
                        os.fsync(tmp_fd)
                        os.close(tmp_fd)
                        tmp_fd = -1
                        approved = approve_via_cockpit(
                            runs_root=self.server.runs_root,
                            repo_path=str(repo_path),
                            plan_path=str(tmp_plan_path),
                            run_id=run_id,
                            expected_plan_sha256=draft["plan_sha256"],
                            expected_base_sha=draft["base_commit"],
                            worker_version=draft.get("worker_version"),
                            reviewed_on_mac=is_loopback,
                            climb_owner=_climb_owner(self.server, ctx.principal) if "climb" in draft["plan"] else None,
                        )
                        for item in draft.get("planning_calls", []):
                            nr._append_journal_entry(Path(approved["state_dir"]) / "calls.jsonl", item)
                        return approved
                    finally:
                        if tmp_fd >= 0:
                            os.close(tmp_fd)
                        try:
                            tmp_plan_path.unlink()
                        except OSError:
                            pass

                try:
                    res = self.server.chat_store.approve_draft_atomically(
                        parts[3], run_id=run_id, approve_fn=_do_approve, reviewed_on_mac=is_loopback,
                    )
                except PermissionError as exc:
                    msg = str(exc)
                    if msg.startswith("manual_review_required_on_mac:"):
                        self._send_json(
                            403,
                            {"error": "manual_review_required_on_mac", "reason": msg.split(":", 1)[1]},
                            ctx=ctx,
                        )
                        return
                    raise
                except FileExistsError as exc:
                    msg = str(exc)
                    if msg.startswith("draft_already_approved:"):
                        self._send_json(409, {"error": "draft_already_approved", "run_key": msg.split(":", 1)[1]}, ctx=ctx)
                        return
                    raise
                if res.get("run_key"):
                    self.server.chat_store.link_draft_run(parts[3], str(res["run_key"]), self.server.node_id)
                if ctx.principal and not ctx.principal.is_loopback_owner:
                    res.pop("state_dir", None)
                self._send_json(201, res, ctx=ctx)
                return

            # Decision Inbox answer: Gateway queues into inbox_queue.jsonl ONLY; runner alone commits under flock!
            if len(parts) == 7 and parts[:3] == ["api", "v1", "runs"] and parts[4] == "questions" and parts[6] == "answer":
                run_key = parts[3]
                question_id = parts[5]
                st_dir = resolve_run_dir(self.server.runs_root, run_key)
                queued = nr.enqueue_owner_decision(
                    st_dir,
                    question_id=question_id,
                    answer=str(body.get("answer") or ""),
                    expected_state_seq=int(body.get("expected_state_seq") or 0),
                    idempotency_key=str(body.get("idempotency_key") or ""),
                    answered_by_device_id=ctx.principal.device_id if ctx.principal else None,
                    answered_by_scopes=sorted(ctx.principal.scopes) if ctx.principal else [],
                )
                payload: dict[str, Any] = {"ok": True, "run_key": run_key, **queued}
                if body.get("resume") is True and (st_dir / "pipeline.json").exists() and not (
                        ctx.principal and ctx.principal.is_loopback_owner):
                    # A queued answer is independent of permission to launch the managed pipeline.
                    payload["launch"] = {"ok": False, "error": "mac_launch_required"}
                elif body.get("resume") is True:
                    _code, launch_res = launch_detached_run(
                        self.server.runs_root,
                        run_key,
                        force_resume=True,
                        worker_argv=self.server.worker_argv,
                        auth_dir=self.server.device_store.auth_dir,
                        challenge_argv=self.server.challenge_argv,
                    )
                    # If a runner is still holding `lock` (e.g. exiting WAITING_FOR_OWNER),
                    # arm a kernel-blocking `flock(lock)` handoff watcher with no arbitrary timeout!
                    if _code == 409 and launch_res.get("error") == "already_running":
                        _schedule_handoff_resume_watcher(
                            self.server.runs_root,
                            run_key,
                            st_dir,
                            worker_argv=self.server.worker_argv,
                            auth_dir=self.server.device_store.auth_dir,
                            challenge_argv=self.server.challenge_argv,
                        )
                        launch_res = dict(launch_res, handoff_scheduled=True)
                    payload["launch"] = launch_res
                self._send_json(202, payload, ctx=ctx)
                return

            if path in ("/api/inspect-plan", "/api/v1/inspect-plan", "/api/approve", "/api/v1/approve"):
                repo_str, plan_str = self._resolve_project_inputs(ctx, body)
                if path in ("/api/inspect-plan", "/api/v1/inspect-plan"):
                    try:
                        preview = inspect_plan(repo_str, plan_str)
                    except FileNotFoundError:
                        raise
                    except (OSError, OverflowError, RecursionError) as exc:
                        raise ValueError(f"Unable to inspect plan: {exc}") from exc
                    if ctx.principal and not ctx.principal.is_loopback_owner:
                        preview.pop("repo", None)
                        preview.pop("plan_path", None)
                    self._send_json(200, preview, ctx=ctx)
                    return
                run_id = str(body.get("run_id") or "").strip()
                if not run_id:
                    raise ValueError("run_id is required")
                expected_sha = body.get("plan_sha256")
                if ctx.principal and not ctx.principal.is_loopback_owner and not expected_sha:
                    raise ValueError("plan_sha256 is required for remote approval")
                _, resolved_plan_file = _plan_paths(repo_str, plan_str)
                raw_plan_obj = nr.normalize_and_validate_plan(na._read_json_nofollow(resolved_plan_file))
                plan_hash = nr._canonical_hash(raw_plan_obj)
                if expected_sha and expected_sha != plan_hash:
                    raise ValueError("The plan changed since inspection. Go back and inspect it again.")
                is_loopback = bool(ctx.principal and ctx.principal.is_loopback_owner)
                climb_owner = None
                if _is_climb_plan(raw_plan_obj):
                    climb_owner = _climb_owner(self.server, ctx.principal)
                    if not is_loopback and nc.evaluate_plan_execution_gate(raw_plan_obj)["execution_gate"] != "ready":
                        raise PermissionError("manual_review_required_on_mac")
                    _validate_climb_identity(
                        self.server,
                        raw_plan_obj,
                        expected_repo_path=Path(repo_str),
                        expected_project_id=str(body.get("project_id") or "").strip() or None,
                        require_head_match=True,
                    )
                res = approve_via_cockpit(
                    runs_root=self.server.runs_root,
                    repo_path=repo_str,
                    plan_path=plan_str,
                    run_id=run_id,
                    expected_plan_sha256=plan_hash,
                    reviewed_on_mac=is_loopback,
                    climb_owner=climb_owner,
                )
                if ctx.principal and not ctx.principal.is_loopback_owner:
                    res.pop("state_dir", None)
                self._send_json(201, res, ctx=ctx)
                return

            # Actions: `/api/v1/runs/<key>/actions/<act>` OR legacy `/api/runs/<key>/<act>`
            run_key = ""
            action = ""
            if len(parts) == 6 and parts[:3] == ["api", "v1", "runs"] and parts[4] == "actions":
                run_key, action = parts[3], parts[5]
            elif len(parts) == 4 and parts[:2] == ["api", "runs"]:
                run_key, action = parts[2], parts[3]

            if run_key and action == "climb":
                ok_access, acc_reason = self.server.device_store.check_principal_access(
                    ctx.principal, required_scopes=("decide",)
                )
                if not ok_access:
                    self._send_json(
                        401 if acc_reason == "device_revoked" else 403,
                        {"error": acc_reason},
                        ctx=ctx,
                    )
                    return
                climb_action = body.get("action")
                if not isinstance(climb_action, str) or climb_action not in ncc.VALID_CLIMB_CONTROL_ACTIONS:
                    raise ValueError("invalid_climb_action")
                seq_val = body.get("seq")
                if isinstance(seq_val, bool) or not isinstance(seq_val, int) or seq_val < 0:
                    raise ValueError("invalid_climb_seq")
                st_dir_climb = resolve_run_dir(self.server.runs_root, run_key)
                if (st_dir_climb / "pipeline.json").exists():
                    self._send_json(409, {"error":"managed_pipeline"}, ctx=ctx)
                    return
                _, app_obj = nr._load_and_verify_approval(st_dir_climb)
                plan_obj = app_obj.get("plan_snapshot") if isinstance(app_obj, dict) else None
                if not _is_climb_plan(plan_obj):
                    self._send_json(404, {"error": "not_a_climb_run"}, ctx=ctx)
                    return
                app_repo = str(app_obj.get("repo_root") or app_obj.get("repo_path") or "").strip()
                _validate_climb_identity(
                    self.server,
                    plan_obj,
                    expected_repo_path=Path(app_repo) if app_repo else None,
                    expected_base_sha=str(app_obj.get("base_sha") or "").strip() or None,
                    require_head_match=False,
                )
                if climb_action == "resume" and ctx.principal and not ctx.principal.is_loopback_owner:
                    gate = nc.evaluate_plan_execution_gate(plan_obj)
                    if gate["execution_gate"] != "ready":
                        mac_rev = na._read_json_nofollow(st_dir_climb / "mac_reviewed.json")
                        app_sha = app_obj.get("plan_sha256") if isinstance(app_obj, dict) else None
                        reviewed_ok = (
                            isinstance(mac_rev, dict)
                            and mac_rev.get("reviewed_on_mac") is True
                            and app_sha
                            and mac_rev.get("plan_sha256") == app_sha
                        )
                        if not reviewed_ok:
                            self._send_json(
                                403,
                                {"error": "manual_review_required_on_mac", "reason": gate["reason"]},
                                ctx=ctx,
                            )
                            return
                hc = _load_climb_engine()
                if hc is None:
                    self._send_json(503, {"error": "hill_climb_unavailable"}, ctx=ctx)
                    return
                try:
                    hc.control(st_dir_climb, climb_action, seq_val)
                except ValueError as exc:
                    if str(exc) in ("stale_climb", "owner_changed"):
                        self._send_json(409, {"error": str(exc)}, ctx=ctx)
                        return
                    raise
                resp_payload: dict[str, Any] = {
                    "ok": True,
                    "action": climb_action,
                    "run_key": run_key,
                    "node_id": self.server.node_id,
                }
                if climb_action == "resume":
                    _lcode, launch_res = launch_detached_run(
                        self.server.runs_root,
                        run_key,
                        force_resume=True,
                        worker_argv=self.server.worker_argv,
                        auth_dir=self.server.device_store.auth_dir,
                        challenge_argv=self.server.challenge_argv,
                    )
                    if _lcode == 409 and launch_res.get("error") == "already_running":
                        _schedule_handoff_resume_watcher(
                            self.server.runs_root,
                            run_key,
                            st_dir_climb,
                            worker_argv=self.server.worker_argv,
                            auth_dir=self.server.device_store.auth_dir,
                            challenge_argv=self.server.challenge_argv,
                        )
                        launch_res = dict(launch_res, handoff_scheduled=True)
                    resp_payload["launch"] = launch_res
                self._send_json(200, resp_payload, ctx=ctx)
                return

            if run_key and action in ("start", "run", "resume"):
                st_dir_check = resolve_run_dir(self.server.runs_root, run_key)
                if pipeline.is_mirror(st_dir_check):
                    self._send_json(409, {"error":"read_only"}, ctx=ctx)
                    return
                if (st_dir_check / "pipeline.json").exists() and not ctx.principal.is_loopback_owner:
                    self._send_json(403, {"error":"mac_launch_required"}, ctx=ctx)
                    return
                app_obj = na._read_json_nofollow(st_dir_check / "approval.json")
                plan_obj = app_obj.get("plan_snapshot") if isinstance(app_obj, dict) else None
                if _is_climb_plan(plan_obj):
                    _, app_obj = nr._load_and_verify_approval(st_dir_check)
                    plan_obj = app_obj.get("plan_snapshot")
                    app_repo = str(app_obj.get("repo_root") or app_obj.get("repo_path") or "").strip() if isinstance(app_obj, dict) else ""
                    _validate_climb_identity(
                        self.server,
                        plan_obj,
                        expected_repo_path=Path(app_repo) if app_repo else None,
                        expected_base_sha=str(app_obj.get("base_sha") or "").strip() or None if isinstance(app_obj, dict) else None,
                        require_head_match=False,
                    )
                    _check_climb_launch_owner(app_obj)
                if ctx.principal and not ctx.principal.is_loopback_owner:
                    if isinstance(plan_obj, dict):
                        gate = nc.evaluate_plan_execution_gate(plan_obj)
                        if gate["execution_gate"] != "ready":
                            mac_rev = na._read_json_nofollow(st_dir_check / "mac_reviewed.json")
                            app_sha = app_obj.get("plan_sha256") if isinstance(app_obj, dict) else None
                            reviewed_ok = (
                                isinstance(mac_rev, dict)
                                and mac_rev.get("reviewed_on_mac") is True
                                and app_sha
                                and mac_rev.get("plan_sha256") == app_sha
                            )
                            if not reviewed_ok:
                                self._send_json(
                                    403,
                                    {"error": "manual_review_required_on_mac", "reason": gate["reason"]},
                                    ctx=ctx,
                                )
                                return
                code, payload = launch_detached_run(
                    self.server.runs_root,
                    run_key,
                    force_resume=(action == "resume"),
                    worker_argv=self.server.worker_argv,
                    auth_dir=self.server.device_store.auth_dir,
                    challenge_argv=self.server.challenge_argv,
                )
                self._send_json(code, payload, ctx=ctx)
                return
            if run_key and action == "stop":
                code, payload = stop_detached_run(self.server.runs_root, run_key)
                self._send_json(code, payload, ctx=ctx)
                return

            self._send_json(404, {"error": "not_found"}, ctx=ctx)
        except updates.UpdateError:
            self._send_json(409, {"error": "worker_unavailable"})
        except ClimbValidationError as exc:
            self._send_json(exc.status, {"error": exc.code})
        except PermissionError as exc:
            self._send_json(403, {"error": str(exc)})
        except FileNotFoundError as exc:
            self._send_json(404, {"error": str(exc)})
        except FileExistsError as exc:
            self._send_json(409, {"error": str(exc)})
        except (ValueError, RuntimeError) as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})


def _configure_living_eyes_path() -> None:
    """Desktop launches may lack shell initialization for the user's NVM default."""
    uid = os.getuid()
    if not uid or uid != os.geteuid() or shutil.which("node"):
        return
    try:
        # Never source shell files or search projects for executables. Only trust
        # an exact version in the account's own, non-writable-by-others NVM tree.
        home = Path(pwd.getpwuid(uid).pw_dir)
        if not home.is_absolute() or os.pathsep in str(home) or home != Path.home():
            return

        def trusted(path: Path) -> bool:
            info = path.lstat()
            return info.st_uid == uid and not info.st_mode & 0o022 and not stat.S_ISLNK(info.st_mode)

        nvm = home / ".nvm"
        alias = nvm / "alias" / "default"
        if not all(map(trusted, (home, nvm, alias.parent, alias))) or not alias.is_file():
            return
        with alias.open("rb") as source:
            raw = source.read(64)
        version = raw.decode("ascii").strip()
        if len(raw) == 64 or not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", version):
            return
        versions = nvm / "versions" / "node"
        folder = versions / ("v" + version.lstrip("v")) / "bin"
        node = folder / "node"
        if not all(map(trusted, (versions.parent, versions, folder.parent, folder, node))):
            return
        if node.is_file() and os.access(node, os.X_OK):
            # Keep all existing command precedence for the UI and detached runs.
            os.environ["PATH"] = (os.environ.get("PATH") or os.defpath) + os.pathsep + str(folder)
    except (KeyError, OSError, UnicodeError, RuntimeError):
        return  # Node is optional for Mission Control itself.


def start_ui_server(
    *,
    runs_root: Path,
    host: str = "127.0.0.1",
    port: int = 0,
    worker_argv: list[str] | None = None,
    challenge_argv: list[str] | None = None,
    auth_dir: Path | None = None,
    public_origins: Iterable[str] = (),
    cors_origins: Iterable[str] = (),
    max_sse_connections: int = ng._MAX_SSE_CONNECTIONS,
    sse_poll_interval: float = 0.5,
    sse_heartbeat_interval: float = 10.0,
) -> tuple[MissionControlServer, str]:
    """Create a loopback-only MissionControlServer (with optional Private Gateway origins)."""
    if not _is_loopback_host(host):
        raise ValueError(
            f"v{VERSION} Mission Control binds loopback-only ('127.0.0.1', 'localhost', '::1'); "
            f"refused --host '{host}'. Expose via `tailscale serve` + `--public-origin` or SSH tunnel."
        )
    resolved_root = _validate_runs_root(runs_root)
    token = secrets.token_urlsafe(32)
    srv = MissionControlServer(
        (host, port),
        runs_root=resolved_root,
        csrf_token=token,
        worker_argv=worker_argv,
        challenge_argv=challenge_argv,
        auth_dir=auth_dir,
        public_origins=public_origins,
        cors_origins=cors_origins,
        max_sse_connections=max_sse_connections,
        sse_poll_interval=sse_poll_interval,
        sse_heartbeat_interval=sse_heartbeat_interval,
    )
    _configure_living_eyes_path()
    bound_host, bound_port = srv.server_address[:2]
    url_host = f"[{bound_host}]" if ":" in str(bound_host) else str(bound_host)
    return srv, f"http://{url_host}:{bound_port}/"


def _render_watch_frame(runs: list[dict[str, Any]], selected_idx: int, detail: dict[str, Any] | None, status_msg: str) -> str:
    lines: list[str] = []
    lines.append(f"NESTRA v{VERSION} · MISSION CONTROL WATCH  (j/k move · Enter detail · r run/resume · s stop · q quit without stopping runner)")
    lines.append("=" * 98)
    if not runs:
        lines.append("  No approved Autopilot runs found. Run `nestra approve --repo <repo> --plan <plan> --run-id <id>`.")
    else:
        for i, r in enumerate(runs):
            marker = ">" if i == selected_idx else " "
            lines.append(
                f" {marker} {r['run_id']:<20s} [{r['status']:<16s}]  MS {r['milestones_done']}/{r['milestones_total']}  "
                f"SES {r['sessions_used']}/{r['sessions_limit']}  WALL {r['wall_used_s']:.1f}s/{r['wall_limit_s']:.0f}s"
                + ("  [archived]" if r.get("archived") else "")
            )
    if detail is not None:
        lines.append("-" * 98)
        lines.append(f" GOAL   : {detail['goal'][:88]}")
        lines.append(f" BRANCH : {detail['branch']}  HEAD={(detail.get('worktree_head') or '-')[:12]}  DIRTY={detail['worktree_dirty']}")
        if detail.get("reason"):
            lines.append(f" REASON : {detail['reason'][:88]}")
        if detail.get("climb"):
            import nestra_climb as hc
            lines.extend(hc.terminal_lines(detail["climb"]))
        lines.append(" LAST EVENTS:")
        for e in (detail.get("journal") or [])[-6:]:
            lines.append(f"   #{e.get('seq')} {(e.get('ts') or '')[11:19]} {str(e.get('event')):<16s} {str(e.get('milestone') or '-'):<4s} {str(e.get('note') or '')[:55]}")
    if status_msg:
        lines.append("-" * 98)
        lines.append(f" {status_msg}")
    return "\n".join(lines)


def _safe_load_detail(runs_root: Path, run_key: str) -> tuple[dict[str, Any] | None, str]:
    try:
        return get_run_detail(runs_root, run_key), ""
    except Exception as exc:
        return None, f"Failed to inspect selected run: {exc}"


def run_watch_tui(
    *,
    runs_root: Path,
    interval: float = 2.0,
    once: bool = False,
    as_json: bool = False,
    include_archived: bool = False,
) -> int:
    """Lightweight ANSI terminal TUI over read-only `discover_runs` / `get_run_detail`."""
    if once or as_json or not sys.stdin.isatty() or not sys.stdout.isatty():
        runs = discover_runs(runs_root, include_archived=include_archived)
        if as_json:
            print(json.dumps({"version": VERSION, "runs_root": str(runs_root), "runs": runs}, indent=2, ensure_ascii=False))
        else:
            detail, err_msg = _safe_load_detail(runs_root, runs[0]["run_key"]) if runs else (None, "")
            print(_render_watch_frame(runs, 0, detail, err_msg))
        return 0

    selected = 0
    show_detail = True
    status_msg = ""
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while True:
            runs = discover_runs(runs_root, include_archived=include_archived)
            if runs:
                selected = max(0, min(selected, len(runs) - 1))
                if show_detail:
                    detail, d_err = _safe_load_detail(runs_root, runs[selected]["run_key"])
                    if d_err and not status_msg:
                        status_msg = d_err
                else:
                    detail = None
            else:
                selected = 0
                detail = None
            frame = _render_watch_frame(runs, selected, detail, status_msg)
            sys.stdout.write("\x1b[2J\x1b[H" + frame + "\n")
            sys.stdout.flush()

            rlist, _, _ = select.select([sys.stdin], [], [], max(0.2, interval))
            if not rlist:
                continue
            ch = sys.stdin.read(1)
            if ch in ("q", "Q", "\x03"):
                # Quit TUI WITHOUT stopping any detached Autopilot runner!
                break
            elif ch in ("j", "J") and runs:
                selected = min(len(runs) - 1, selected + 1)
            elif ch in ("k", "K") and runs:
                selected = max(0, selected - 1)
            elif ch in ("\r", "\n"):
                show_detail = not show_detail
            elif ch in ("r", "R") and runs:
                code, res = launch_detached_run(runs_root, runs[selected]["run_key"])
                status_msg = f"launch ({code}): {res.get('message') or res.get('error') or ('PID ' + str(res.get('pid')))}"
            elif ch in ("s", "S") and runs:
                code, res = stop_detached_run(runs_root, runs[selected]["run_key"])
                status_msg = f"stop ({code}): {res.get('message') or res.get('error') or ('SIGINT -> PID ' + str(res.get('pid')))}"
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="nestra",
        description=f"Nestra v{VERSION} Mission Control — standalone local Web UI, terminal watch TUI, and Autopilot CLI.",
    )
    sub = parser.add_subparsers(dest="command")

    p_ui = sub.add_parser("ui", help="Launch loopback-only Web Mission Control & Private Gateway.")
    sub.add_parser("update", help="Manage automatic host updates on this Mac.")
    p_ui.add_argument("--runs-root", default="", help="Root directory for Autopilot runs (default: ~/.nestra/runs).")
    p_ui.add_argument("--auth-dir", default="", help="Auth/pairing store directory (default: ~/.nestra/auth).")
    p_ui.add_argument("--projects-dir", action="append", default=[],
                      help="Additional folder to search and browse (repeatable, extends NESTRA_PROJECT_ROOTS).")
    p_ui.add_argument("--public-origin", action="append", default=[],
                      help="Trusted HTTPS origin served via Tailscale Serve (repeatable, e.g. https://host.ts.net).")
    p_ui.add_argument("--cors-origin", action="append", default=[],
                      help="Explicit CORS origin allowed for federated multi-node browsers (repeatable).")
    p_ui.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1).")
    p_ui.add_argument("--port", type=int, default=8787, help="Port to listen on (0 for ephemeral; default: 8787).")
    p_ui.add_argument("--open", dest="open_browser", action="store_true", help="Open the UI in the default browser.")

    p_watch = sub.add_parser("watch", help="Launch lightweight terminal TUI cockpit (non-TTY prints snapshot).")
    p_watch.add_argument("--runs-root", default="", help="Root directory for Autopilot runs (default: ~/.nestra/runs).")
    p_watch.add_argument("--interval", type=float, default=2.0, help="Refresh interval in seconds (default: 2.0).")
    p_watch.add_argument("--once", action="store_true", help="Render one snapshot and exit.")
    p_watch.add_argument("--json", action="store_true", help="Emit JSON runs list and exit.")
    p_watch.add_argument("--include-archived", action="store_true", help="Also list archived runs.")

    p_archive = sub.add_parser("archive", help="Hide a stopped run without deleting its state or evidence.")
    p_archive.add_argument("--state-dir", required=True, help="Approved run state directory.")
    p_archive.add_argument("--undo", action="store_true", help="Restore the run to normal discovery.")
    p_archive.add_argument("--json", action="store_true", help="Emit JSON result.")

    p_pair = sub.add_parser("pair", help="Create a single-use short-lived Zero-Trust device pairing code.")
    p_pair.add_argument("--role", default="", help="Named role preset: owner, advisor, viewer (overrides --scopes).")
    p_pair.add_argument("--scopes", default="read", help="Comma-separated scopes: read,code_read,chat,decide,admin (default: read).")
    p_pair.add_argument("--label", default="Paired device", help="Human-readable device label (e.g. 'iPhone').")
    p_pair.add_argument("--ttl", type=int, default=na.DEFAULT_PAIR_TTL_SECONDS, help="Challenge TTL in seconds (30-900).")
    p_pair.add_argument("--origin", default="", help="Approved HTTPS origin (e.g. https://host.ts.net) to emit QR & nestra://pair URI.")
    p_pair.add_argument("--auth-dir", default="", help="Auth store directory (default: ~/.nestra/auth).")
    p_pair.add_argument("--json", action="store_true", help="Emit JSON challenge payload.")

    p_dev = sub.add_parser("devices", help="List, update permissions, or revoke paired Zero-Trust devices.")
    p_dev.add_argument("action", choices=("list", "revoke", "grant", "remove-scope", "set-role"), help="Sub-action: list, set-role, grant, remove-scope, or revoke.")
    p_dev.add_argument("device_id", nargs="?", default="", help="Device ID (required for set-role, grant, remove-scope, revoke).")
    p_dev.add_argument("values", nargs="*", help="Role name (for set-role) or scope name(s) (for grant / remove-scope).")
    p_dev.add_argument("--expected-revision", type=int, default=None, help="Optional optimistic permissions_revision check.")
    p_dev.add_argument("--auth-dir", default="", help="Auth store directory (default: ~/.nestra/auth).")
    p_dev.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_proj = sub.add_parser("projects", help="Manage owner-registered project IDs for remote access.")
    p_proj.add_argument("action", choices=("list", "add", "remove"), help="Sub-action: list, add, remove.")
    p_proj.add_argument("--id", dest="project_id", default="", help="Registered project ID.")
    p_proj.add_argument("--repo", default="", help="Local repository path (required for add).")
    p_proj.add_argument("--plan", default="", help="Optional custom plan file path.")
    p_proj.add_argument("--label", default="", help="Optional display label.")
    p_proj.add_argument("--auth-dir", default="", help="Auth store directory (default: ~/.nestra/auth).")
    p_proj.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_gw = sub.add_parser("gateway", help="Show Tailscale Serve & SSH tunnel setup commands for Private Gateway.")
    p_gw.add_argument("--port", type=int, default=8787, help="Local Mission Control port (default: 8787).")
    p_gw.add_argument("--origin", default="", help="Your Tailscale Serve HTTPS origin (e.g. https://host.ts.net).")
    p_gw.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_sec = sub.add_parser("secrets", help="Check or store host-local secret references (never prints values).")
    p_sec.add_argument("action", choices=("check", "set"), help="Sub-action: check or set (reads value from stdin).")
    p_sec.add_argument("--ref", default="", help="Single secret reference name (for set).")
    p_sec.add_argument("--refs", default="", help="Comma-separated secret reference names (for check).")
    p_sec.add_argument("--backend", default="", help="Optional backend override: auto, keychain, secret-tool, op, env.")
    p_sec.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_push = sub.add_parser("push", help="Configure local APNs delivery or manage Web Push.")
    p_push.add_argument("action", choices=("configure", "status", "test", "vapid-key", "subscriptions"))
    p_push.add_argument("--key-path", help="Local APNs .p8 file. Only its path is saved.")
    p_push.add_argument("--key-id", help="Apple signing key ID.")
    p_push.add_argument("--team-id", help="Apple developer team ID.")
    p_push.add_argument("--bundle-id", help="Application bundle ID for the apns-topic header.")
    p_push.add_argument("--sandbox", action="store_true", help="Default new registrations to the sandbox.")
    p_push.add_argument("--auth-dir", default="", help="Auth store directory (default: ~/.nestra/auth).")
    p_push.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_int = sub.add_parser("interventions", help="Record manual steps and analyze recurring friction.")
    actions = p_int.add_subparsers(dest="action", required=True)
    for action in ("list", "analyze", "record"):
        cmd = actions.add_parser(action)
        cmd.add_argument("--auth-dir", default="", help="Auth store directory.")
        cmd.add_argument("--project", "--project-id", dest="project", help="Project ID.")
        cmd.add_argument("--json", action="store_true", help="Emit JSON output.")
        if action != "analyze":
            cmd.add_argument("--category", choices=interventions.CATEGORIES, required=action == "record")
        if action == "list":
            cmd.add_argument("--limit", type=int, default=100)
        if action == "record":
            cmd.add_argument("--what", "--what-user-did", required=True)
            cmd.add_argument("--why", "--why-needed", required=True)
            cmd.add_argument("--task-summary", default="")
            cmd.add_argument("--run-id")
            cmd.add_argument("--milestone")
            cmd.add_argument("--session", type=int)
            cmd.add_argument("--automatable", action=argparse.BooleanOptionalAction, default=None)

    p_idea = sub.add_parser("idea", help="Manage project-scoped Idea Hive notes (pre-decision memory; never auto-runs).")
    p_idea.add_argument(
        "action",
        choices=("add", "list", "show", "explore", "candidate", "archive", "mute"),
        help="Sub-action: add, list, show, explore, candidate, archive, mute.",
    )
    p_idea.add_argument("items", nargs="*", help="Idea text (for add) or idea ID(s) (for show/explore/candidate/archive).")
    p_idea.add_argument("--project", required=True, help="Registered project_id.")
    p_idea.add_argument("--kind", choices=ni.VALID_KINDS, default="idea", help="Note kind for add (default: idea).")
    p_idea.add_argument("--why", default="", help="Optional context/rationale for add.")
    p_idea.add_argument("--source", choices=("all", "owner", "agent"), default="all", help="Filter by source for list.")
    p_idea.add_argument("--state", choices=("active", "captured", "candidate", "archived", "all"), default="active", help="Filter by state for list.")
    p_idea.add_argument("--recurring", action="store_true", help="Show only ideas appearing >=2 times.")
    p_idea.add_argument("--include-stale", action="store_true", help="Include untouched agent observations older than 30 days.")
    p_idea.add_argument("--question", default="", help="Optional exploration question for explore.")
    p_idea.add_argument("--version", default=None, help="Optional candidate version tag (e.g. v0.12) for candidate.")
    p_idea.add_argument("--note", default=None, help="Optional candidate rationale note for candidate.")
    p_idea.add_argument("--unmute", action="store_true", help="Re-enable agent observations (used with mute).")
    p_idea.add_argument("--auth-dir", default="", help="Auth store directory (default: ~/.nestra/auth).")
    p_idea.add_argument("--runs-root", default="", help="Runs root for staged observation import (default: ~/.nestra/runs).")
    p_idea.add_argument("--json", action="store_true", help="Emit JSON output.")

    sub.add_parser("queue", add_help=False, help="Manage approved delivery queues and evidence.")
    sub.add_parser("library", add_help=False, help="Review, sync and activate project tools in Git.")
    sub.add_parser("improvements", add_help=False, help="Measure proposed changes on a second project.")
    imported = sub.add_parser("import-chat", help="Import text from an explicitly exported T3 thread JSON.")
    imported.add_argument("--project", required=True)
    imported.add_argument("--file", type=Path, required=True)
    imported.add_argument("--auth-dir", type=Path)
    sub.add_parser("architect", add_help=False, help="Design, review and track a complete project before execution.")
    sub.add_parser("pipeline", add_help=False, help="Track a mission or observe a T3 thread.")
    sub.add_parser("efficiency", add_help=False, help="Compare quality and total token use across matched tasks.")
    sub.add_parser("app-perf", add_help=False, help="Validate or compare matched physical-device measurements.")
    # Delegate core Autopilot commands seamlessly
    for name in ("validate", "approve", "run", "resume", "status", "climb-plan", "climb-replay", "climb-control"):
        p_del = sub.add_parser(name, add_help=False, help=f"Forward `{name}` directly to nestra_run.py.")
        p_del.add_argument("rest", nargs=argparse.REMAINDER)

    arg_list = list(sys.argv[1:] if argv is None else argv)
    if arg_list and arg_list[0] == "idea" and "-h" not in arg_list and "--help" not in arg_list:
        parsed = p_idea.parse_intermixed_args(arg_list[1:])
        parsed.command = "idea"
        return parsed

    return parser.parse_args(arg_list)


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "update":
        try:
            return updates.command(Path(__file__).resolve(), raw_argv[1:])
        except (OSError, ValueError, updates.BadZipFile, subprocess.SubprocessError) as error:
            print(f"Nestra update: {error}", file=sys.stderr)
            return 1
    if raw_argv and raw_argv[0] == "library":
        import nestra_library
        return nestra_library.main(raw_argv[1:])
    if raw_argv and raw_argv[0] == "improvements":
        import nestra_improvements
        return nestra_improvements.main(raw_argv[1:])
    if raw_argv and raw_argv[0] == "architect":
        import nestra_architect
        return nestra_architect.main(raw_argv[1:])
    if raw_argv and raw_argv[0] == "queue":
        import nestra_queue
        return nestra_queue.main(raw_argv[1:])
    if raw_argv and raw_argv[0] == "pipeline":
        return pipeline.main(raw_argv[1:])
    if raw_argv and raw_argv[0] == "efficiency":
        import nestra_efficiency
        return nestra_efficiency.main(raw_argv[1:])
    if raw_argv and raw_argv[0] == "app-perf":
        import nestra_app_perf
        return nestra_app_perf.main(raw_argv[1:])
    # Forward Autopilot and v0.18 Product Baseline subcommands verbatim
    if raw_argv and raw_argv[0] in ("validate", "approve", "run", "resume", "status", "climb-plan", "climb-replay", "climb-control"):
        return nr.main(raw_argv)
    if raw_argv and raw_argv[0] == "product":
        import nestra_baseline as nbase
        return nbase.main(raw_argv[1:])

    args = parse_args(raw_argv)
    if args.command is None:
        return run_watch_tui(runs_root=_default_runs_root())

    try:
        if args.command == "import-chat":
            directory = args.auth_dir or na.default_auth_dir()
            project = ng.ProjectRegistry(directory).get(args.project)
            if not project or args.file.is_symlink() or not args.file.is_file() or args.file.stat().st_size > 512 * 1024:
                raise ValueError("registered project and a regular export of up to 512 KiB required")
            print(json.dumps(nc.ChatAndDraftStore(directory).import_transcript(
                na._read_json_nofollow(args.file), project)))
            return 0
        if args.command == "archive":
            state = Path(args.state_dir).expanduser().absolute()
            _reject_symlink_chain(state, label="state_dir")
            state = state.resolve(strict=True)
            code, result = archive_run(state.parent, _run_key_for(state.parent, state), undo=args.undo)
            if args.json:
                # An explicit state directory may not belong to the gateway's configured runs root.
                result.pop("run_key")
                result["state_dir"] = str(state)
                print(json.dumps(result))
            elif code == 200:
                print("Restored" if args.undo else "Archived", state)
            else:
                print(result["error"], file=sys.stderr)
            return 0 if code == 200 else 1

        if args.command == "watch":
            rr = Path(args.runs_root).expanduser() if args.runs_root else _default_runs_root()
            return run_watch_tui(runs_root=rr, interval=args.interval, once=args.once, as_json=args.json,
                                 include_archived=args.include_archived)

        if args.command == "pair":
            ad = Path(args.auth_dir).expanduser() if args.auth_dir else na.default_auth_dir()
            store = na.DeviceStore(ad)
            if args.role:
                ch = store.create_pairing_challenge(role=args.role, label=args.label, ttl_seconds=args.ttl)
            else:
                scopes = [s.strip() for s in args.scopes.split(",") if s.strip()]
                ch = store.create_pairing_challenge(scopes=scopes, label=args.label, ttl_seconds=args.ttl)
            if args.origin:
                pair_origin = ng.normalize_origin(args.origin, allow_http_loopback=True)
                uri = nqr.build_pairing_uri(
                    origin=pair_origin,
                    node_id=store.get_node_id(),
                    code=ch["code"],
                    scopes=ch["scopes"],
                    expires_at=ch["expires_at"],
                    label=ch["label"],
                )
                ch["origin"] = pair_origin
                ch["pairing_uri"] = uri
            if args.json:
                print(json.dumps(ch, indent=2, ensure_ascii=False))
            else:
                print(f"Pairing code: {ch['code']}")
                print(f"Node ID     : {store.get_node_id()}")
                print(f"Label       : {ch['label']}")
                print(f"Scopes      : {', '.join(ch['scopes'])}")
                print(f"Expires     : {ch['expires_at']} ({ch['ttl_seconds']}s, single-use)")
                if ch.get("pairing_uri"):
                    print(f"Pairing URI : {ch['pairing_uri']}\n")
                    print(nqr.render_qr_terminal(ch["pairing_uri"]))
            return 0

        if args.command == "devices":
            ad = Path(args.auth_dir).expanduser() if args.auth_dir else na.default_auth_dir()
            store = na.DeviceStore(ad)
            if args.action == "list":
                devs = store.list_devices()
                if args.json:
                    print(json.dumps({"node_id": store.get_node_id(), "devices": devs}, indent=2, ensure_ascii=False))
                elif not devs:
                    print("No paired devices yet. Run `nestra pair --role owner --label 'iPhone'` to pair one.")
                else:
                    for d in devs:
                        state_lbl = "ACTIVE" if d["active"] else f"REVOKED({d['revoked_at']})"
                        print(
                            f"  {d['device_id']}  [{state_lbl}]  role={d['role']}  "
                            f"rev={d['permissions_revision']}  scopes={','.join(d['scopes'])}  label={d['label']}"
                        )
                return 0
            if not args.device_id:
                raise ValueError(f"device_id is required for `nestra devices {args.action} <device_id>`")
            if args.action == "set-role":
                if len(args.values) != 1:
                    raise ValueError("specify one role: owner, advisor, or viewer")
                res = store.update_device_scopes(
                    args.device_id, role=args.values[0], expected_revision=args.expected_revision
                )
                if args.json:
                    print(json.dumps(res, indent=2, ensure_ascii=False))
                else:
                    diff_parts = [f"+{s}" for s in res["added"]] + [f"-{s}" for s in res["removed"]]
                    diff_str = " ".join(diff_parts) if diff_parts else "(no change)"
                    print(
                        f"Updated {res['device_id']} ({res['label']}): role={res['role']} "
                        f"rev={res['permissions_revision']} [{diff_str}] scopes={','.join(res['scopes'])}"
                    )
                return 0
            if args.action in ("grant", "remove-scope"):
                raw_vals = [s.strip() for v in args.values for s in v.split(",") if s.strip()]
                if not raw_vals:
                    raise ValueError(f"at least one scope is required for `nestra devices {args.action}`")
                kwargs: dict[str, Any] = {"expected_revision": args.expected_revision}
                if args.action == "grant":
                    kwargs["grant"] = raw_vals
                else:
                    kwargs["remove"] = raw_vals
                res = store.update_device_scopes(args.device_id, **kwargs)
                if args.json:
                    print(json.dumps(res, indent=2, ensure_ascii=False))
                else:
                    diff_parts = [f"+{s}" for s in res["added"]] + [f"-{s}" for s in res["removed"]]
                    diff_str = " ".join(diff_parts) if diff_parts else "(no change)"
                    print(
                        f"Updated {res['device_id']} ({res['label']}): role={res['role']} "
                        f"rev={res['permissions_revision']} [{diff_str}] scopes={','.join(res['scopes'])}"
                    )
                return 0
            res = store.revoke_device(args.device_id)
            if args.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                print(f"Revoked device {res['device_id']} at {res['revoked_at']}.")
            return 0

        if args.command == "projects":
            ad = Path(args.auth_dir).expanduser() if args.auth_dir else na.default_auth_dir()
            reg = ng.ProjectRegistry(ad)
            if args.action == "list":
                projs = reg.list_public()
                if args.json:
                    print(json.dumps({"projects": projs}, indent=2, ensure_ascii=False))
                elif not projs:
                    print("No registered projects. Add one with `nestra projects add --id <slug> --repo <path>`.")
                else:
                    for p in projs:
                        print(f"  {p['project_id']:<20s}  {p['label']}")
                return 0
            if args.action == "add":
                if not args.project_id or not args.repo:
                    raise ValueError("--id and --repo are required for `nestra projects add`")
                rec = reg.register(project_id=args.project_id, repo_path=Path(args.repo), plan_path=args.plan, label=args.label)
                if args.json:
                    print(json.dumps(rec, indent=2, ensure_ascii=False))
                else:
                    print(f"Registered project '{rec['project_id']}' ({rec['label']}).")
                return 0
            if not args.project_id:
                raise ValueError("--id is required for `nestra projects remove`")
            removed = reg.remove(args.project_id)
            if args.json:
                print(json.dumps({"removed": removed, "project_id": args.project_id}, indent=2, ensure_ascii=False))
            else:
                print(f"{'Removed' if removed else 'Not found'}: {args.project_id}")
            return 0

        if args.command == "secrets":
            provider = ns.get_secret_provider(args.backend or None)
            if args.action == "check":
                refs = ns.validate_secret_refs([r.strip() for r in args.refs.split(",") if r.strip()]) if args.refs else []
                status = {ref: bool(provider.get_secret(ref)) for ref in refs}
                out = {"provider": provider.name, "available": provider.available(), "refs": status}
                if args.json:
                    print(json.dumps(out, indent=2, ensure_ascii=False))
                else:
                    print(f"SecretProvider: {provider.name} (available={provider.available()})")
                    for r, ok in status.items():
                        print(f"  {r}: {'PRESENT' if ok else 'MISSING'}")
                return 0
            if not args.ref:
                raise ValueError("--ref is required for `nestra secrets set`")
            ns.validate_secret_refs([args.ref])
            val = sys.stdin.read().rstrip("\r\n")
            if not val:
                raise ValueError("secret value must be supplied on stdin (never via CLI argv)")
            provider.set_secret(args.ref, val)
            if args.json:
                print(json.dumps({"ok": True, "ref": args.ref, "provider": provider.name}))
            else:
                print(f"Stored secret reference '{args.ref}' in {provider.name}.")
            return 0

        if args.command == "interventions":
            ad = Path(args.auth_dir).expanduser() if args.auth_dir else na.default_auth_dir()
            store = interventions.InterventionStore(ad)
            project = ng.ProjectRegistry(ad).get(args.project) if args.project else None
            uid = project["project_uid"] if project else None
            if args.action == "analyze":
                report = store.analyze_patterns(args.project, project_uid=uid)
                if args.json:
                    print(json.dumps(report, indent=2, ensure_ascii=False))
                else:
                    for group, patterns in report.items():
                        print(group.replace("_", " ").capitalize())
                        for pattern in patterns:
                            print(f"  {pattern['count']}× [{pattern['category']}] {pattern['why_needed']}")
                            if pattern.get("suggested_automation"):
                                print(f"    {pattern['suggested_automation']}")
                return 0
            if args.action == "record":
                entry = store.record(
                    args.category, args.what, args.why, source="cli", task_summary=args.task_summary,
                    run_id=args.run_id, milestone=args.milestone, session=args.session,
                    project_id=args.project, project_uid=project["project_uid"] if project else None,
                    automatable=args.automatable,
                )
                rows = [entry]
            else:
                rows = store.list_entries(args.limit, args.project, args.category, project_uid=uid)
            if args.json:
                result = {"intervention": rows[0]} if args.action == "record" else {"interventions": rows}
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                for row in rows:
                    context = " · ".join(str(row[k]) for k in ("run_id", "milestone", "session") if row.get(k) is not None)
                    print(f"{row['ts']} [{row['category']}] {context} {row['what_user_did']} — {row['why_needed']}")
            return 0

        if args.command == "idea":
            ad = Path(args.auth_dir).expanduser() if args.auth_dir else na.default_auth_dir()
            rr = Path(args.runs_root).expanduser() if args.runs_root else _default_runs_root()
            reg = ng.ProjectRegistry(ad)
            proj = reg.get(args.project)
            if proj is None:
                raise FileNotFoundError(f"registered project not found: {args.project}")
            store = ni.IdeaStore(ad)
            puid = proj["project_uid"]

            if args.action == "add":
                text = " ".join(args.items).strip()
                if not text:
                    raise ValueError("idea text is required for `nestra idea add --project <id> \"...\"`")
                idea, created = store.add_idea(
                    project_uid=puid,
                    text=text,
                    kind=args.kind,
                    why=args.why,
                    source={"role": "owner"},
                )
                if args.json:
                    print(json.dumps({"created": created, "idea": idea}, indent=2, ensure_ascii=False))
                else:
                    verb = "Saved" if created else f"Merged (×{idea['occurrences']})"
                    print(f"{verb} {idea['id']} [{idea['kind']}] in {proj['project_id']}: {idea['text']}")
                return 0

            if args.action == "list":
                _sync_project_observations(store, rr, proj)
                ideas = store.list_ideas(
                    project_uid=puid,
                    source=args.source,
                    state=args.state,
                    recurring_only=args.recurring,
                    include_stale=args.include_stale,
                )
                if args.json:
                    print(json.dumps({
                        "project_id": proj["project_id"],
                        "project_uid": puid,
                        "idea_capture_muted": bool(proj.get("idea_capture_muted")),
                        "ideas": ideas,
                    }, indent=2, ensure_ascii=False))
                elif not ideas:
                    print(f"No ideas in {proj['project_id']} for this filter.")
                else:
                    for it in ideas:
                        occ = f" ×{it['occurrences']}" if it["occurrences"] > 1 else ""
                        ver = f" ({it['candidate_version']})" if it.get("candidate_version") else ""
                        print(f"  {it['id']}  [{it['state']}/{it['kind']}/{it['source']['role']}{occ}{ver}]  {it['text']}")
                return 0

            if args.action == "show":
                if len(args.items) != 1:
                    raise ValueError("exactly one idea_id is required for `nestra idea show`")
                _sync_project_observations(store, rr, proj)
                idea = store.get_idea(project_uid=puid, idea_id=args.items[0])
                if idea is None:
                    raise FileNotFoundError(f"idea_not_found: {args.items[0]}")
                if args.json:
                    print(json.dumps(idea, indent=2, ensure_ascii=False))
                else:
                    print(f"ID        : {idea['id']}")
                    print(f"State     : {idea['state']} ({idea['kind']}) · occurrences={idea['occurrences']}")
                    print(f"Source    : {idea['source']}")
                    if idea.get("candidate_version"):
                        print(f"Candidate : {idea['candidate_version']} {idea.get('candidate_note', '')}".rstrip())
                    print(f"Text      : {idea['text']}")
                    if idea.get("why"):
                        print(f"Why       : {idea['why']}")
                    if idea.get("linked_draft_ids"):
                        print(f"Drafts    : {', '.join(idea['linked_draft_ids'])}")
                return 0

            if args.action == "explore":
                if not 1 <= len(args.items) <= 5:
                    raise ValueError("provide 1 to 5 idea IDs for `nestra idea explore`")
                _sync_project_observations(store, rr, proj)
                selected = store.get_ideas_by_ids(project_uid=puid, idea_ids=args.items)
                chat_store = nc.ChatAndDraftStore(ad)
                exchange = chat_store.append_project_consult_exchange(
                    project_uid=puid,
                    project_snapshot=_build_project_snapshot(proj),
                    selected_ideas=selected,
                    question=args.question,
                    author="owner",
                )
                if args.json:
                    print(json.dumps({"project_id": proj["project_id"], "exchange": exchange}, indent=2, ensure_ascii=False))
                else:
                    print(exchange["reply"])
                return 0

            if args.action in ("candidate", "archive"):
                if len(args.items) != 1:
                    raise ValueError(f"exactly one idea_id is required for `nestra idea {args.action}`")
                target_state = "archived" if args.action == "archive" else "candidate"
                try:
                    updated = store.set_state(
                        project_uid=puid,
                        idea_id=args.items[0],
                        state=target_state,
                        candidate_version=args.version,
                        candidate_note=args.note,
                    )
                except KeyError as exc:
                    raise FileNotFoundError(f"idea_not_found: {args.items[0]}") from exc
                if args.json:
                    print(json.dumps(updated, indent=2, ensure_ascii=False))
                else:
                    print(f"Updated {updated['id']} -> {updated['state']}.")
                return 0

            if args.action == "mute":
                updated_proj = reg.set_idea_capture_muted(proj["project_id"], not args.unmute)
                if args.json:
                    print(json.dumps({
                        "project_id": updated_proj["project_id"],
                        "idea_capture_muted": bool(updated_proj.get("idea_capture_muted")),
                    }, indent=2, ensure_ascii=False))
                else:
                    lbl = "enabled" if args.unmute else "muted"
                    print(f"Agent observations {lbl} for project '{updated_proj['project_id']}'.")
                return 0

        if args.command == "push":
            ad = Path(args.auth_dir).expanduser() if args.auth_dir else na.default_auth_dir()
            pm = np.PushManager(ad)
            if args.action == "vapid-key":
                keys = pm.ensure_vapid_keys()
                print(json.dumps(keys, indent=2) if args.json else f"VAPID public key ({keys['alg']}): {keys['public_key']}")
                return 0
            if args.action == "subscriptions":
                subs = pm.list_subscriptions()
                print(json.dumps({"subscriptions": subs}, indent=2) if args.json else f"Registered push subscriptions: {len(subs)}")
                return 0
            store = np.PushStore(ad)
            if args.action == "configure":
                if not all((args.key_path, args.key_id, args.team_id, args.bundle_id)):
                    raise ValueError("configure requires --key-path, --key-id, --team-id and --bundle-id")
                store.configure(args.key_path, args.key_id, args.team_id, args.bundle_id, args.sandbox)
            config = store.get_config()
            if args.action == "test":
                if not config and pm.list_subscriptions():
                    # Preserve the existing Web Push test for Web Push-only installations.
                    res = pm.notify_decision_needed()
                    message = f"Web Push delivered {res['delivered']}/{res['attempted']}."
                else:
                    res = np.notify_run_event(ad, "TEST", "test")
                    message = f"APNs accepted {res['delivered']}/{res['attempted']}."
                    if res.get("error"):
                        message += f" {res['error']}"
                print(json.dumps(res, indent=2) if args.json else message)
                return 0 if res["delivered"] else 1
            count = len(store.list_active_tokens(na.DeviceStore(ad)))
            default = "sandbox" if config.get("sandbox") else "production"
            status = {"apns_configured": bool(config), "registered_devices": count, "environment": default}
            label = f"configured (default {default})" if config else "unconfigured"
            print(json.dumps(status, indent=2) if args.json else f"APNs {label}. Registered devices: {count}.")
            return 0

        if args.command == "gateway":
            origins = [ng.normalize_origin(args.origin, allow_http_loopback=False, reject_loopback=True)] if args.origin else []
            info = na.TailscaleServeTransport().describe(host="127.0.0.1", port=args.port, public_origins=origins)
            if args.json:
                print(json.dumps(info, indent=2, ensure_ascii=False))
            else:
                print("Nestra Private Gateway (Zero-Trust over Tailscale Serve)")
                print(f"  1. Start Mission Control : {info['launch_command']}")
                print(f"  2. Expose privately      : {info['serve_command']}")
                print("  3. Pair your phone/laptop: nestra pair --scopes read,decide --label 'iPhone'")
                print(f"  4. Check status / reset  : {info['status_command']}  |  {info['reset_command']}")
            return 0

        if args.command == "ui":
            rr = Path(args.runs_root).expanduser() if args.runs_root else _default_runs_root()
            ad = Path(args.auth_dir).expanduser() if args.auth_dir else None
            if args.projects_dir:
                roots = [os.environ.get("NESTRA_PROJECT_ROOTS", ""), *args.projects_dir]
                os.environ["NESTRA_PROJECT_ROOTS"] = os.pathsep.join(filter(None, roots))
            srv, url = start_ui_server(
                runs_root=rr,
                host=args.host,
                port=args.port,
                auth_dir=ad,
                public_origins=args.public_origin,
                cors_origins=args.cors_origin,
            )
            control = os.environ.pop("NESTRA_CONTROL_FD", None)
            if control is not None:
                srv.supervised = True
                seed = os.environ.pop("NESTRA_SUPERVISOR_SEED", None)
                if seed:
                    srv.live_seed = Path(seed)
                    live.start(srv.live_seed, SCRIPT_DIR / "nestra_ui.py")
                srv.admission.closed = True
                channel = socket.socket(fileno=int(control))
                threading.Thread(target=updates.child_control,
                                 args=(srv, channel, srv.busy_for_update, VERSION), daemon=True).start()
            extra = f" | public_origins={list(args.public_origin)}" if args.public_origin else ""
            print(f"Nestra v{VERSION} Mission Control listening at {url} (loopback-only{extra}; Ctrl+C stops UI without killing detached runs)", flush=True)
            if args.open_browser:
                webbrowser.open(url)
            try:
                srv.serve_forever(poll_interval=0.25)
            except KeyboardInterrupt:
                print("\nMission Control UI stopped (any running Autopilot processes continue in background).", flush=True)
            finally:
                srv.server_close()
            return 0
    except (ValueError, OSError, na.PermissionConflictError, na.DeviceRevokedError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
