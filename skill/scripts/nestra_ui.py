#!/usr/bin/env python3
"""Nestra v0.7 — Mission Control: standalone local Web UI & terminal watch TUI.

Zero-dependency (Python 3.9+ stdlib) control room layered cleanly over
`nestra_run.py` and `~/.nestra/runs/` so Nestra runs completely independently
of T3 Code while remaining 100% compatible with T3 Code sessions.

Key guarantees:
- Strictly loopback-only HTTP server (`127.0.0.1` / `localhost` / `::1`).
- Per-launch cryptographic CSRF token + Host/Origin validation on all POST actions.
- Strictly read-only GET endpoints & read-only lock inspection (`O_RDONLY` + `LOCK_SH`).
- Symlink refusal & strict directory containment on every run & evidence file.
- Detached background execution (`start_new_session=True`): closing the browser
  or pressing `q` in terminal `watch` leaves Autopilot running undisturbed.
- Clean JSON API ready for future MCP / remote assistant connectors.
"""

from __future__ import annotations

import argparse
import base64
import errno
import fcntl
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import select
import shlex
import signal
import socket
import socketserver
import subprocess
import sys
import termios
import threading
import time
import tty
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import nestra_run as nr  # noqa: E402

VERSION = "0.7.0"
NESTRA_RUN_SCRIPT = SCRIPT_DIR / "nestra_run.py"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_OS_ROOT_SYMLINKS = frozenset({Path("/var"), Path("/tmp"), Path("/etc")})
_LAUNCH_LOCKS_GUARD = threading.Lock()
_LAUNCH_LOCKS: dict[str, threading.Lock] = {}
_DETACHED_PROCS: list[subprocess.Popen[Any]] = []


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


def _cmdline_matches_run(cmdline: str, state_dir: Path) -> bool:
    """Exact argv check: matches `nestra_run.py` + `--state-dir <exact state_dir>` (handles spaces & rejects prefixes)."""
    text = cmdline.strip()
    if not text:
        return False
    for target in {str(state_dir), str(state_dir.resolve())}:
        pattern = r"(?:^|\s)\S*nestra_run\.py\s+.*?(?:--state-dir(?:\s+|=))" + re.escape(target) + r"(?:\s+--|\s*$)"
        if re.search(pattern, text):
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
                    if _cmdline_matches_run(ps_proc.stdout.strip(), state_dir):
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
            if pid > 1 and pid != os.getpid() and _cmdline_matches_run(parts[1], state_dir):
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


def discover_runs(runs_root: Path) -> list[dict[str, Any]]:
    """Strictly read-only discovery of all approved Autopilot runs under `runs_root`."""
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
            if app.is_file() and not app.is_symlink():
                candidates.append(entry)
            elif depth < 2 and entry.name not in ("worktree", "evidence", ".git"):
                _scan(entry, depth + 1)

    _scan(resolved_root, 0)

    runs: list[dict[str, Any]] = []
    for st_dir in candidates:
        key = _run_key_for(resolved_root, st_dir)
        is_running = _is_run_lock_held(st_dir)
        try:
            st = nr.get_status(st_dir)
            app_raw = json.loads((st_dir / "approval.json").read_text(encoding="utf-8"))
            goal = str((app_raw.get("plan_snapshot") or {}).get("goal") or "")
            approved_at = str(app_raw.get("approved_at") or "")
            runs.append(
                {
                    "run_key": key,
                    "run_id": st["run_id"],
                    "state_dir": str(st_dir),
                    "status": "RUNNING" if is_running else st["status"],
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
                }
            )
        except Exception as exc:
            runs.append(
                {
                    "run_key": key,
                    "run_id": st_dir.name,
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

    runs.sort(key=lambda r: (0 if r["is_running"] else 1, r.get("approved_at") or "", r["run_key"]), reverse=False)
    # Put most recently approved runs first within running/not-running groups
    runs.sort(key=lambda r: r.get("approved_at") or "", reverse=True)
    runs.sort(key=lambda r: 0 if r["is_running"] else 1)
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
    if not (resolved / "approval.json").is_file() or (resolved / "approval.json").is_symlink():
        raise FileNotFoundError(f"run not found: {run_key}")
    return resolved


def get_run_detail(runs_root: Path, run_key: str) -> dict[str, Any]:
    """Strictly read-only detailed snapshot of a single Autopilot run."""
    st_dir = resolve_run_dir(runs_root, run_key)
    st = nr.get_status(st_dir)
    is_running = _is_run_lock_held(st_dir)
    _, approval = nr._load_and_verify_approval(st_dir)
    entries, truncated_tail = nr._read_journal(st_dir / "journal.jsonl")
    derived = nr._derive_state(approval, entries)
    plan = derived["plan"]

    ev_dir = st_dir / "evidence"
    images: list[str] = []
    challenges: list[str] = []
    worker_logs: list[str] = []
    other_files: list[str] = []
    final_report: dict[str, Any] | None = None
    if ev_dir.is_dir() and not ev_dir.is_symlink():
        for p in sorted(ev_dir.iterdir(), key=lambda x: x.name):
            if p.is_symlink() or not p.is_file():
                continue
            if not _SAFE_FILENAME_RE.match(p.name):
                continue
            low = p.name.lower()
            if low.endswith(".png"):
                images.append(p.name)
            elif low.startswith("challenge_"):
                challenges.append(p.name)
            elif low.startswith("worker_") or low == "runner_stdio.log":
                worker_logs.append(p.name)
            elif low == "final_report.json":
                try:
                    final_report = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    final_report = None
            elif low != "runner_pid.json":
                other_files.append(p.name)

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
        "journal_truncated_tail": truncated_tail,
        "journal": entries[-120:],
        "evidence": {
            "images": images,
            "challenges": challenges,
            "worker_logs": worker_logs,
            "other": other_files,
            "has_final_report": final_report is not None,
        },
        "final_report": final_report,
    }


def read_evidence_file(runs_root: Path, run_key: str, filename: str) -> tuple[bytes, str]:
    """Read an evidence artifact strictly inside `state_dir/evidence/` via single O_NOFOLLOW fd.

    Allowlists ONLY safe non-active MIME types (`image/png`, `application/json`, `text/plain`)
    so untrusted `.html`/`.svg`/`.js` evidence can never execute same-origin scripts.
    """
    if not _SAFE_FILENAME_RE.match(filename):
        raise ValueError(f"invalid evidence filename: {filename}")
    st_dir = resolve_run_dir(runs_root, run_key)
    ev_dir = st_dir / "evidence"
    if ev_dir.is_symlink() or not ev_dir.is_dir():
        raise FileNotFoundError("evidence directory unavailable")
    target = ev_dir / filename
    resolved_ev = ev_dir.resolve()
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(target), flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOENT):
            raise FileNotFoundError(f"evidence file not found: {filename}") from exc
        raise
    try:
        st_info = os.fstat(fd)
        if not os.path.isfile(target) or target.is_symlink():
            raise FileNotFoundError(f"evidence file not found: {filename}")
        if not nr._is_relative_to(target.resolve(), resolved_ev):
            raise ValueError("evidence path escape rejected")
        if st_info.st_size > 15 * 1024 * 1024:
            raise ValueError("evidence file exceeds 15MB view limit")
        chunks: list[bytes] = []
        remaining = 15 * 1024 * 1024 + 1
        while remaining > 0:
            buf = os.read(fd, min(65536, remaining))
            if not buf:
                break
            chunks.append(buf)
            remaining -= len(buf)
        data = b"".join(chunks)
        if len(data) > 15 * 1024 * 1024:
            raise ValueError("evidence file exceeds 15MB view limit")
    finally:
        os.close(fd)

    low = filename.lower()
    if low.endswith(".png"):
        ctype = "image/png"
    elif low.endswith(".json"):
        ctype = "application/json; charset=utf-8"
    else:
        # Force text/plain for all other extensions (including .html, .svg, .js) to prevent same-origin XSS!
        ctype = "text/plain; charset=utf-8"
    return data, ctype


def approve_via_cockpit(
    *,
    runs_root: Path,
    repo_path: str,
    plan_path: str,
    run_id: str,
) -> dict[str, Any]:
    """Approve an existing `.nestra/plan.json` storing state cleanly inside `runs_root` (no symlink escapes)."""
    resolved_root = _validate_runs_root(runs_root)
    resolved_repo = Path(repo_path).expanduser().resolve()
    repo_hash = hashlib.sha256(str(resolved_repo).encode("utf-8")).hexdigest()[:12]
    repo_hash_dir = resolved_root / repo_hash
    nr._reject_symlink(repo_hash_dir, "repo_hash dir")
    state_dir = repo_hash_dir / run_id
    nr._reject_symlink(state_dir, "state_dir")
    _reject_symlink_chain(state_dir, stop_at=resolved_root, label="state_dir")
    if not nr._is_relative_to(state_dir.resolve(), resolved_root):
        raise ValueError("state_dir escapes runs_root")

    approval = nr.approve_plan(
        repo_path=resolved_repo,
        plan_path=Path(plan_path).expanduser(),
        run_id=run_id,
        state_dir=state_dir,
    )
    key = _run_key_for(resolved_root, state_dir)
    return {"approved": True, "run_key": key, "run_id": approval["run_id"], "state_dir": str(state_dir), "branch": approval["branch"]}


def launch_detached_run(
    runs_root: Path,
    run_key: str,
    *,
    force_resume: bool = False,
    worker_argv: list[str] | None = None,
    challenge_argv: list[str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Atomically spawn `nestra_run.py` in a detached OS session (serialized against parallel races)."""
    st_dir = resolve_run_dir(runs_root, run_key)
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

            if _is_run_lock_held(st_dir):
                return 409, {"ok": False, "error": "already_running", "run_key": run_key}

            st = nr.get_status(st_dir)
            if st["status"] == "COMPLETED":
                return 200, {
                    "ok": True,
                    "noop": True,
                    "status": "COMPLETED",
                    "run_key": run_key,
                    "message": "Run already COMPLETED (strict no-op; 0 new sessions).",
                }

            subcmd = "resume" if (force_resume or st["sessions_used"] > 0) else "run"
            cmd = [sys.executable, str(NESTRA_RUN_SCRIPT), subcmd, "--state-dir", str(st_dir), "--json"]
            if worker_argv is not None:
                cmd.extend(["--worker-argv", json.dumps(worker_argv)])
            if challenge_argv is not None:
                cmd.extend(["--challenge-argv", json.dumps(challenge_argv)])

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
    if not _cmdline_matches_run(ps_proc.stdout.strip(), st_dir):
        return 409, {"ok": False, "error": "runner_pid_mismatch", "message": "PID no longer matches this Autopilot run."}
    try:
        os.kill(pid, signal.SIGINT)
    except ProcessLookupError:
        return 200, {"ok": True, "stopped": False, "message": "Runner already exited."}
    return 202, {"ok": True, "stopped": True, "pid": pid, "signal": "SIGINT"}


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Nestra v0.7 · Mission Control</title>
<style>
  :root {
    --bg: #FAF7F2;
    --surface: #FFFFFF;
    --surface-soft: #F3EEE5;
    --ink: #1A1D1A;
    --muted: #5C635D;
    --border: #E2DACB;
    --emerald: #0F766E;
    --emerald-soft: #E6F4F1;
    --terra: #C85A32;
    --terra-soft: #FCECE6;
    --amber: #B45309;
    --amber-soft: #FEF3C7;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Helvetica, Arial, sans-serif;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: var(--sans);
    line-height: 1.45;
  }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 14px 24px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    gap: 16px;
    flex-wrap: wrap;
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .logo-box {
    width: 30px; height: 30px; border-radius: 7px;
    background: var(--ink); color: var(--bg);
    display: grid; place-items: center; font-weight: 800; font-size: 16px;
  }
  .brand h1 { margin: 0; font-size: 17px; letter-spacing: -0.02em; }
  .badge {
    font-family: var(--mono); font-size: 11px; font-weight: 600;
    padding: 3px 8px; border-radius: 999px;
    background: var(--emerald-soft); color: var(--emerald);
  }
  .badge.terra { background: var(--terra-soft); color: var(--terra); }
  .badge.amber { background: var(--amber-soft); color: var(--amber); }
  .badge.neutral { background: var(--surface-soft); color: var(--muted); }
  .hdr-actions { display: flex; align-items: center; gap: 10px; }
  button {
    font-family: inherit; font-size: 13px; font-weight: 600;
    padding: 8px 14px; border-radius: 8px; border: 1px solid var(--border);
    background: var(--surface); color: var(--ink); cursor: pointer;
    transition: background 0.15s, border-color 0.15s;
  }
  button:hover:not(:disabled) { background: var(--surface-soft); }
  button.primary { background: var(--emerald); color: #fff; border-color: var(--emerald); }
  button.primary:hover:not(:disabled) { background: #0C605A; }
  button.danger { background: var(--terra-soft); color: var(--terra); border-color: #F3C7B8; }
  button.danger:hover:not(:disabled) { background: #F9DDD3; }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  main {
    display: grid;
    grid-template-columns: 310px 1fr;
    min-height: calc(100vh - 61px);
  }
  @media (max-width: 860px) {
    main { grid-template-columns: 1fr; }
    aside { border-right: none; border-bottom: 1px solid var(--border); }
  }
  aside {
    background: var(--surface);
    border-right: 1px solid var(--border);
    padding: 16px;
    overflow-y: auto;
  }
  .section-title {
    font-family: var(--mono); font-size: 11px; text-transform: uppercase;
    letter-spacing: 0.08em; color: var(--muted); margin: 0 0 10px;
  }
  .run-card {
    border: 1px solid var(--border); border-radius: 10px; padding: 12px;
    margin-bottom: 10px; cursor: pointer; background: var(--bg);
    transition: border-color 0.15s, background 0.15s;
  }
  .run-card:hover { border-color: var(--emerald); }
  .run-card.active { background: var(--emerald-soft); border-color: var(--emerald); }
  .run-card-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .run-id { font-weight: 700; font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .run-meta { font-family: var(--mono); font-size: 11px; color: var(--muted); margin-top: 6px; display: flex; gap: 10px; flex-wrap: wrap; }
  .content { padding: 22px 26px; overflow-y: auto; max-width: 1120px; }
  .panel {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 12px; padding: 18px 20px; margin-bottom: 16px;
  }
  .hero-row { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap; }
  .goal-text { margin: 8px 0 0; color: var(--muted); font-size: 14px; max-width: 72ch; }
  .controls { display: flex; gap: 8px; flex-wrap: wrap; }
  .kpis {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 12px; margin-top: 16px;
  }
  .kpi { background: var(--bg); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; }
  .kpi-label { font-family: var(--mono); font-size: 11px; color: var(--muted); text-transform: uppercase; }
  .kpi-val { font-size: 19px; font-weight: 700; margin-top: 2px; font-family: var(--mono); }
  .ms-list { display: grid; gap: 10px; }
  .ms-item {
    border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px;
    background: var(--bg);
  }
  .ms-item.done { border-left: 4px solid var(--emerald); }
  .ms-item.pending { border-left: 4px solid var(--border); }
  .ms-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
  .ms-title { font-weight: 700; font-size: 14px; }
  .ms-task { font-size: 13px; color: var(--muted); margin-top: 6px; }
  .ms-err { font-family: var(--mono); font-size: 12px; color: var(--terra); margin-top: 6px; background: var(--terra-soft); padding: 6px 8px; border-radius: 6px; }
  .timeline { font-family: var(--mono); font-size: 12px; max-height: 290px; overflow-y: auto; display: grid; gap: 6px; }
  .ev-row {
    display: grid; grid-template-columns: 42px 72px 140px 54px 1fr;
    gap: 8px; padding: 6px 8px; border-radius: 6px; background: var(--bg); align-items: baseline;
  }
  @media (max-width: 700px) { .ev-row { grid-template-columns: 1fr; } }
  .gallery { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 14px; }
  .shot-card { border: 1px solid var(--border); border-radius: 10px; overflow: hidden; background: var(--bg); }
  .shot-card img { display: block; width: 100%; height: auto; border-bottom: 1px solid var(--border); }
  .shot-cap { padding: 8px 10px; font-family: var(--mono); font-size: 11px; color: var(--muted); }
  .ev-links { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; }
  pre.log-view {
    background: #171A18; color: #E8ECE8; padding: 14px; border-radius: 10px;
    font-family: var(--mono); font-size: 12px; overflow-x: auto; max-height: 320px; white-space: pre-wrap;
  }
  .banner {
    padding: 10px 14px; border-radius: 8px; margin-bottom: 14px; font-size: 13px;
    background: var(--emerald-soft); color: var(--emerald); border: 1px solid #BCE3DC; display: none;
  }
  .banner.err { background: var(--terra-soft); color: var(--terra); border-color: #F3C7B8; }
  .modal-bg {
    position: fixed; inset: 0; background: rgba(20, 24, 20, 0.45);
    display: none; place-items: center; padding: 16px; z-index: 40;
  }
  .modal-bg.open { display: grid; }
  .modal {
    background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
    padding: 20px; width: 100%; max-width: 480px;
  }
  .field { margin-bottom: 12px; }
  .field label { display: block; font-family: var(--mono); font-size: 11px; color: var(--muted); margin-bottom: 4px; text-transform: uppercase; }
  .field input {
    width: 100%; padding: 9px 10px; border-radius: 8px; border: 1px solid var(--border);
    font-family: var(--mono); font-size: 13px; background: var(--bg);
  }
  .empty-state { padding: 48px 24px; text-align: center; color: var(--muted); }
</style>
</head>
<body>
<header>
  <div class="brand">
    <div class="logo-box">N</div>
    <h1>Nestra Mission Control</h1>
    <span class="badge">v0.7.0 · LOOPBACK ONLY</span>
  </div>
  <div class="hdr-actions">
    <span id="poll-indicator" class="badge neutral">Syncing...</span>
    <button id="btn-new-approve" class="primary">+ Approve Plan</button>
    <button id="btn-refresh">Refresh</button>
  </div>
</header>
<main>
  <aside>
    <h2 class="section-title">Autopilot Runs</h2>
    <div id="runs-list"></div>
  </aside>
  <section class="content">
    <div id="toast" class="banner"></div>
    <div id="detail-root">
      <div class="panel empty-state">
        <h2>No Autopilot run selected</h2>
        <p>Approve an existing <code>.nestra/plan.json</code> or select a run on the left to inspect live milestones, <code>CHALLENGE</code> reviews, and <code>Living Eyes</code> screenshots.</p>
      </div>
    </div>
  </section>
</main>

<div id="approve-modal" class="modal-bg" role="dialog" aria-modal="true" aria-label="Approve Plan">
  <div class="modal">
    <h2 style="margin-top:0;font-size:17px;">Approve Existing Plan</h2>
    <div class="field">
      <label for="inp-repo">Git Repository Path</label>
      <input id="inp-repo" placeholder="/path/to/repo">
    </div>
    <div class="field">
      <label for="inp-plan">Plan JSON Path</label>
      <input id="inp-plan" placeholder="/path/to/repo/.nestra/plan.json">
    </div>
    <div class="field">
      <label for="inp-runid">Run ID (alphanumeric/._-)</label>
      <input id="inp-runid" placeholder="project-v1">
    </div>
    <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px;">
      <button id="btn-modal-cancel">Cancel</button>
      <button id="btn-modal-submit" class="primary">Approve &amp; Create Worktree</button>
    </div>
  </div>
</div>

<script>
const CSRF_TOKEN = __CSRF_TOKEN_JSON__;
let runsCache = [];
let selectedKey = null;
let selectedDetail = null;
let logContent = "";
let activeLogName = "";

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function badgeClass(status) {
  if (status === "COMPLETED" || status === "DONE" || status === "RUNNING") return "badge";
  if (status === "STALLED" || status === "INTERRUPTED" || status === "READY") return "badge amber";
  if (status === "BLOCKED" || status === "BUDGET_EXHAUSTED" || status === "CORRUPT") return "badge terra";
  return "badge neutral";
}

function showToast(msg, isErr) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = isErr ? "banner err" : "banner";
  el.style.display = "block";
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => { el.style.display = "none"; }, 4500);
}

async function apiGet(path) {
  const res = await fetch(path, { headers: { "Accept": "application/json" } });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || data.message || ("HTTP " + res.status));
  return data;
}

async function apiPost(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Nestra-CSRF": CSRF_TOKEN,
    },
    body: JSON.stringify(body || {}),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || data.message || ("HTTP " + res.status));
  return data;
}

function renderRuns() {
  const root = document.getElementById("runs-list");
  if (!runsCache.length) {
    root.innerHTML = '<div style="color:var(--muted);font-size:13px;padding:8px 2px;">No approved runs yet. Click <strong>+ Approve Plan</strong> to start.</div>';
    return;
  }
  root.innerHTML = runsCache.map(r => `
    <div class="run-card ${r.run_key === selectedKey ? 'active' : ''}" data-key="${esc(r.run_key)}">
      <div class="run-card-top">
        <span class="run-id">${esc(r.run_id)}</span>
        <span class="${badgeClass(r.status)}">${esc(r.status)}</span>
      </div>
      <div class="run-meta">
        <span>MS ${r.milestones_done}/${r.milestones_total}</span>
        <span>SES ${r.sessions_used}/${r.sessions_limit}</span>
        <span>${Number(r.wall_used_s || 0).toFixed(1)}s</span>
      </div>
    </div>
  `).join("");
  root.querySelectorAll(".run-card").forEach(card => {
    card.addEventListener("click", () => {
      selectedKey = card.dataset.key;
      activeLogName = "";
      logContent = "";
      renderRuns();
      loadDetail();
    });
  });
}

function renderDetail() {
  const root = document.getElementById("detail-root");
  if (!selectedDetail) {
    root.innerHTML = `<div class="panel empty-state"><h2>No Autopilot run selected</h2><p>Approve an existing <code>.nestra/plan.json</code> or pick a run on the left.</p></div>`;
    return;
  }
  const d = selectedDetail;
  const canStart = !d.is_running && d.persisted_status !== "COMPLETED";
  const canStop = d.is_running;
  const startLabel = d.sessions_used > 0 ? "Resume Autopilot" : "Run Autopilot";

  const msHtml = (d.milestones || []).map(m => `
    <div class="ms-item ${m.status === 'DONE' ? 'done' : 'pending'}">
      <div class="ms-head">
        <span class="ms-title">${esc(m.id)} · ${esc(m.title)}</span>
        <span class="${badgeClass(m.status)}">${esc(m.status)}${m.commit_sha ? ' · ' + esc(m.commit_sha.slice(0, 8)) : ''}</span>
      </div>
      <div class="ms-task">${esc(m.task)}</div>
      ${m.last_error ? `<div class="ms-err">${esc(m.last_error)}</div>` : ''}
    </div>
  `).join("");

  const evHtml = (d.journal || []).slice().reverse().map(e => `
    <div class="ev-row">
      <span>#${esc(e.seq)}</span>
      <span>${esc((e.ts || '').slice(11, 19))}</span>
      <strong>${esc(e.event)}</strong>
      <span>${esc(e.milestone || '—')}</span>
      <span>${esc(e.note || '')}</span>
    </div>
  `).join("");

  const imgs = (d.evidence && d.evidence.images) || [];
  const imgHtml = imgs.length ? `
    <div class="panel">
      <h3 class="section-title">Living Eyes Visual Evidence</h3>
      <div class="gallery">
        ${imgs.map(fn => `
          <div class="shot-card">
            <img src="/api/runs/${encodeURIComponent(d.run_key)}/evidence/${encodeURIComponent(fn)}" alt="${esc(fn)}">
            <div class="shot-cap">${esc(fn)}</div>
          </div>
        `).join("")}
      </div>
    </div>
  ` : "";

  const textLogs = [...((d.evidence && d.evidence.challenges) || []), ...((d.evidence && d.evidence.worker_logs) || [])];
  const logsHtml = textLogs.length ? `
    <div class="panel">
      <h3 class="section-title">CHALLENGE &amp; Worker Logs</h3>
      <div class="ev-links">
        ${textLogs.map(fn => `<button class="log-btn" data-fn="${esc(fn)}">${esc(fn)}</button>`).join("")}
      </div>
      ${activeLogName ? `<pre class="log-view">${esc(logContent)}</pre>` : '<div style="font-size:13px;color:var(--muted);">Select a log file above to inspect it read-only.</div>'}
    </div>
  ` : "";

  root.innerHTML = `
    <div class="panel">
      <div class="hero-row">
        <div>
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <h2 style="margin:0;font-size:20px;">${esc(d.run_id)}</h2>
            <span class="${badgeClass(d.status)}">${esc(d.status)}</span>
            <span class="badge neutral">${esc(d.branch)}</span>
          </div>
          <p class="goal-text">${esc(d.goal)}</p>
          ${d.reason ? `<div class="ms-err" style="margin-top:10px;">Stop / Status reason: ${esc(d.reason)}</div>` : ''}
        </div>
        <div class="controls">
          <button id="btn-run-start" class="primary" ${canStart ? '' : 'disabled'}>${esc(startLabel)}</button>
          <button id="btn-run-stop" class="danger" ${canStop ? '' : 'disabled'}>Stop (SIGINT)</button>
        </div>
      </div>
      <div class="kpis">
        <div class="kpi"><div class="kpi-label">Milestones</div><div class="kpi-val">${d.milestones_done} / ${d.milestones_total}</div></div>
        <div class="kpi"><div class="kpi-label">Sessions</div><div class="kpi-val">${d.sessions_used} / ${d.sessions_limit}</div></div>
        <div class="kpi"><div class="kpi-label">Wall Time</div><div class="kpi-val">${Number(d.wall_used_s || 0).toFixed(1)}s / ${d.wall_limit_s}s</div></div>
        <div class="kpi"><div class="kpi-label">HEAD Commit</div><div class="kpi-val">${esc((d.worktree_head || '—').slice(0, 8))}</div></div>
      </div>
    </div>

    <div class="panel">
      <h3 class="section-title">Milestones (${d.milestones_done}/${d.milestones_total})</h3>
      <div class="ms-list">${msHtml}</div>
    </div>

    ${imgHtml}

    <div class="panel">
      <h3 class="section-title">Live Journal Timeline (${(d.journal || []).length} events)</h3>
      <div class="timeline">${evHtml || '<div style="color:var(--muted);">No events yet.</div>'}</div>
    </div>

    ${logsHtml}
  `;

  const btnStart = document.getElementById("btn-run-start");
  if (btnStart) {
    btnStart.addEventListener("click", async () => {
      try {
        const res = await apiPost(`/api/runs/${encodeURIComponent(d.run_key)}/start`, {});
        showToast(res.noop ? res.message : `Started detached Autopilot (PID ${res.pid}). Safe to close browser.`, false);
        await refreshAll();
      } catch (e) { showToast(e.message, true); }
    });
  }
  const btnStop = document.getElementById("btn-run-stop");
  if (btnStop) {
    btnStop.addEventListener("click", async () => {
      try {
        const res = await apiPost(`/api/runs/${encodeURIComponent(d.run_key)}/stop`, {});
        showToast(res.stopped ? `Sent graceful SIGINT to PID ${res.pid}.` : res.message, false);
        await refreshAll();
      } catch (e) { showToast(e.message, true); }
    });
  }
  root.querySelectorAll(".log-btn").forEach(btn => {
    btn.addEventListener("click", async () => {
      try {
        const fn = btn.dataset.fn;
        const r = await fetch(`/api/runs/${encodeURIComponent(d.run_key)}/evidence/${encodeURIComponent(fn)}`);
        activeLogName = fn;
        logContent = await r.text();
        renderDetail();
      } catch (e) { showToast(e.message, true); }
    });
  });
}

async function loadDetail() {
  if (!selectedKey) { selectedDetail = null; renderDetail(); return; }
  try {
    selectedDetail = await apiGet(`/api/runs/${encodeURIComponent(selectedKey)}`);
    renderDetail();
  } catch (e) {
    showToast(e.message, true);
  }
}

async function refreshAll() {
  try {
    const data = await apiGet("/api/runs");
    runsCache = data.runs || [];
    if (!selectedKey && runsCache.length) selectedKey = runsCache[0].run_key;
    if (selectedKey && !runsCache.some(r => r.run_key === selectedKey)) {
      selectedKey = runsCache.length ? runsCache[0].run_key : null;
    }
    renderRuns();
    await loadDetail();
    document.getElementById("poll-indicator").textContent = "Live · " + new Date().toLocaleTimeString();
  } catch (e) {
    document.getElementById("poll-indicator").textContent = "Offline";
  }
}

const modal = document.getElementById("approve-modal");
document.getElementById("btn-new-approve").addEventListener("click", () => modal.classList.add("open"));
document.getElementById("btn-modal-cancel").addEventListener("click", () => modal.classList.remove("open"));
document.getElementById("btn-refresh").addEventListener("click", () => refreshAll());
document.getElementById("btn-modal-submit").addEventListener("click", async () => {
  try {
    const repo = document.getElementById("inp-repo").value.trim();
    const plan = document.getElementById("inp-plan").value.trim();
    const run_id = document.getElementById("inp-runid").value.trim();
    const res = await apiPost("/api/approve", { repo, plan, run_id });
    modal.classList.remove("open");
    selectedKey = res.run_key;
    showToast(`Approved '${res.run_id}' on branch ${res.branch}.`, false);
    await refreshAll();
  } catch (e) {
    showToast(e.message, true);
  }
});

refreshAll();
setInterval(refreshAll, 2500);
</script>
</body>
</html>
"""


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
    ) -> None:
        self.address_family = socket.AF_INET6 if ":" in str(server_address[0]) else socket.AF_INET
        self.runs_root = runs_root
        self.csrf_token = csrf_token
        self.worker_argv = worker_argv
        self.challenge_argv = challenge_argv
        super().__init__(server_address, _MissionControlHandler)


class _MissionControlHandler(http.server.BaseHTTPRequestHandler):
    server: MissionControlServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_bytes(
        self,
        code: int,
        body: bytes,
        content_type: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self._send_bytes(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _parse_host_header(self, host_hdr: str) -> tuple[str, int | None]:
        raw = host_hdr.strip().lower()
        if not raw:
            return "", None
        if raw.startswith("["):
            end = raw.find("]")
            if end < 0:
                return "", None
            host = raw[1:end]
            rest = raw[end + 1 :]
            if not rest:
                return host, None
            if rest.startswith(":") and rest[1:].isdigit():
                return host, int(rest[1:])
            return "", None
        if ":" in raw:
            h, p = raw.rsplit(":", 1)
            if not p.isdigit():
                return "", None
            return h, int(p)
        return raw, None

    def _validate_host_and_csrf(self, *, require_csrf: bool) -> bool:
        expected_port = int(self.server.server_port)
        host_hdr = (self.headers.get("Host") or "").strip()
        hostname, host_port = self._parse_host_header(host_hdr)
        if not hostname or hostname not in LOOPBACK_HOSTS:
            self._send_json(403, {"error": "forbidden_host"})
            return False
        # Require an explicit port unless serving on default port 80; allow any valid loopback port
        # so SSH/IDE port-forwarding (e.g. localhost:59938 -> 127.0.0.1:8787) works seamlessly.
        if host_port is None and expected_port != 80:
            self._send_json(403, {"error": "forbidden_host_port"})
            return False
        effective_host_port = host_port if host_port is not None else 80
        if not (1 <= effective_host_port <= 65535):
            self._send_json(403, {"error": "forbidden_host_port"})
            return False

        if require_csrf:
            origin = (self.headers.get("Origin") or "").strip()
            if not origin:
                self._send_json(403, {"error": "missing_origin"})
                return False
            parsed = urllib.parse.urlparse(origin)
            o_scheme = (parsed.scheme or "").lower()
            o_host = (parsed.hostname or "").lower()
            o_port = parsed.port if parsed.port is not None else (80 if o_scheme == "http" else 443)
            # Match Origin port strictly against the request's Host port (blocks cross-port localhost CSRF while supporting port-forwarding).
            if (
                o_scheme != "http"
                or o_host not in LOOPBACK_HOSTS
                or o_port != effective_host_port
                or parsed.path
                or parsed.params
                or parsed.query
                or parsed.fragment
                or parsed.username is not None
                or parsed.password is not None
            ):
                self._send_json(403, {"error": "forbidden_origin"})
                return False
            token = (self.headers.get("X-Nestra-CSRF") or "").strip()
            if not token or not hmac.compare_digest(token, self.server.csrf_token):
                self._send_json(403, {"error": "invalid_csrf_token"})
                return False
        return True

    def do_GET(self) -> None:  # noqa: N802
        if not self._validate_host_and_csrf(require_csrf=False):
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if path == "/" or path == "/index.html":
                html = HTML_TEMPLATE.replace("__CSRF_TOKEN_JSON__", json.dumps(self.server.csrf_token))
                self._send_bytes(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return

            if path == "/api/health":
                self._send_json(200, {"ok": True, "version": VERSION, "runs_root": str(self.server.runs_root)})
                return

            if path == "/api/runs":
                runs = discover_runs(self.server.runs_root)
                self._send_json(200, {"runs": runs})
                return

            parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/") if p]
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "runs":
                detail = get_run_detail(self.server.runs_root, parts[2])
                self._send_json(200, detail)
                return

            if len(parts) == 5 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "evidence":
                raw, ctype = read_evidence_file(self.server.runs_root, parts[2], parts[4])
                self._send_bytes(
                    200,
                    raw,
                    ctype,
                    extra_headers={"Content-Security-Policy": "default-src 'none'; img-src 'self'; sandbox"},
                )
                return

            self._send_json(404, {"error": "not_found"})
        except FileNotFoundError as exc:
            self._send_json(404, {"error": str(exc)})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})

    def do_POST(self) -> None:  # noqa: N802
        if not self._validate_host_and_csrf(require_csrf=True):
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length") or "0")
        if length > 262144:
            self._send_json(413, {"error": "payload_too_large"})
            return
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw_body.decode("utf-8") or "{}")
            if not isinstance(body, dict):
                raise ValueError("JSON body must be an object")
        except Exception as exc:
            self._send_json(400, {"error": f"invalid_json: {exc}"})
            return

        try:
            if path == "/api/approve":
                repo = str(body.get("repo") or "").strip()
                plan = str(body.get("plan") or "").strip()
                run_id = str(body.get("run_id") or "").strip()
                if not repo or not plan or not run_id:
                    self._send_json(400, {"error": "repo, plan, and run_id are required"})
                    return
                res = approve_via_cockpit(runs_root=self.server.runs_root, repo_path=repo, plan_path=plan, run_id=run_id)
                self._send_json(201, res)
                return

            parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/") if p]
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs":
                run_key, action = parts[2], parts[3]
                if action in ("start", "run", "resume"):
                    code, payload = launch_detached_run(
                        self.server.runs_root,
                        run_key,
                        force_resume=(action == "resume"),
                        worker_argv=self.server.worker_argv,
                        challenge_argv=self.server.challenge_argv,
                    )
                    self._send_json(code, payload)
                    return
                if action == "stop":
                    code, payload = stop_detached_run(self.server.runs_root, run_key)
                    self._send_json(code, payload)
                    return

            self._send_json(404, {"error": "not_found"})
        except FileNotFoundError as exc:
            self._send_json(404, {"error": str(exc)})
        except FileExistsError as exc:
            self._send_json(409, {"error": str(exc)})
        except (ValueError, RuntimeError) as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})


def start_ui_server(
    *,
    runs_root: Path,
    host: str = "127.0.0.1",
    port: int = 0,
    worker_argv: list[str] | None = None,
    challenge_argv: list[str] | None = None,
) -> tuple[MissionControlServer, str]:
    """Create a loopback-only MissionControlServer and return (server, base_url)."""
    if not _is_loopback_host(host):
        raise ValueError(
            f"v0.7 Mission Control is strictly loopback-only ('127.0.0.1', 'localhost', '::1'); "
            f"refused --host '{host}'. For remote access use an SSH tunnel."
        )
    resolved_root = _validate_runs_root(runs_root)
    token = secrets.token_urlsafe(32)
    srv = MissionControlServer(
        (host, port),
        runs_root=resolved_root,
        csrf_token=token,
        worker_argv=worker_argv,
        challenge_argv=challenge_argv,
    )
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
            )
    if detail is not None:
        lines.append("-" * 98)
        lines.append(f" GOAL   : {detail['goal'][:88]}")
        lines.append(f" BRANCH : {detail['branch']}  HEAD={(detail.get('worktree_head') or '-')[:12]}  DIRTY={detail['worktree_dirty']}")
        if detail.get("reason"):
            lines.append(f" REASON : {detail['reason'][:88]}")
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
) -> int:
    """Lightweight ANSI terminal TUI over read-only `discover_runs` / `get_run_detail`."""
    if once or as_json or not sys.stdin.isatty() or not sys.stdout.isatty():
        runs = discover_runs(runs_root)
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
            runs = discover_runs(runs_root)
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
        description="Nestra v0.7 Mission Control — standalone local Web UI, terminal watch TUI, and Autopilot CLI.",
    )
    sub = parser.add_subparsers(dest="command")

    p_ui = sub.add_parser("ui", help="Launch loopback-only local Web Mission Control.")
    p_ui.add_argument("--runs-root", default="", help="Root directory for Autopilot runs (default: ~/.nestra/runs).")
    p_ui.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1).")
    p_ui.add_argument("--port", type=int, default=8787, help="Port to listen on (0 for ephemeral; default: 8787).")
    p_ui.add_argument("--open", dest="open_browser", action="store_true", help="Open the UI in the default browser.")

    p_watch = sub.add_parser("watch", help="Launch lightweight terminal TUI cockpit (non-TTY prints snapshot).")
    p_watch.add_argument("--runs-root", default="", help="Root directory for Autopilot runs (default: ~/.nestra/runs).")
    p_watch.add_argument("--interval", type=float, default=2.0, help="Refresh interval in seconds (default: 2.0).")
    p_watch.add_argument("--once", action="store_true", help="Render one snapshot and exit.")
    p_watch.add_argument("--json", action="store_true", help="Emit JSON runs list and exit.")

    # Delegate core Autopilot commands seamlessly
    for name in ("validate", "approve", "run", "resume", "status"):
        p_del = sub.add_parser(name, add_help=False, help=f"Forward `{name}` directly to nestra_run.py.")
        p_del.add_argument("rest", nargs=argparse.REMAINDER)

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # Forward Autopilot subcommands verbatim to nestra_run.py
    if raw_argv and raw_argv[0] in ("validate", "approve", "run", "resume", "status"):
        return nr.main(raw_argv)

    args = parse_args(raw_argv)
    if args.command is None:
        return run_watch_tui(runs_root=_default_runs_root())

    try:
        if args.command == "watch":
            rr = Path(args.runs_root).expanduser() if args.runs_root else _default_runs_root()
            return run_watch_tui(runs_root=rr, interval=args.interval, once=args.once, as_json=args.json)

        if args.command == "ui":
            rr = Path(args.runs_root).expanduser() if args.runs_root else _default_runs_root()
            srv, url = start_ui_server(runs_root=rr, host=args.host, port=args.port)
            print(f"Nestra v{VERSION} Mission Control listening at {url} (loopback-only; Ctrl+C stops UI without killing detached runs)", flush=True)
            if args.open_browser:
                webbrowser.open(url)
            try:
                srv.serve_forever(poll_interval=0.25)
            except KeyboardInterrupt:
                print("\nMission Control UI stopped (any running Autopilot processes continue in background).", flush=True)
            finally:
                srv.server_close()
            return 0
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
