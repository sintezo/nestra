#!/usr/bin/env python3
"""Nestra v0.5 — Working Delivery bounded runtime verifier.

Standardizes artifact snapshot/rollback, isolated web/CLI probe execution,
hard OS-level process-group timeouts & descendant cleanup, interprocess-locked
shared 30s verifier budget across at most 2 attempts, diagnostic-only static
hints, and honest PASS/FAIL/UNVERIFIED reports.

Zero third-party dependencies (Python 3.9+ stdlib only).
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import functools
import hashlib
import http.server
import importlib.util
import itertools
import json
import math
import os
import re
import shlex
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote


EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_UNVERIFIED = 3

VALID_VERDICTS = ("PASS", "FAIL", "UNVERIFIED")
VALID_TARGET_TYPES = ("web", "cli")

DEFAULT_BUDGET_SECONDS = 30.0
DEFAULT_MAX_ATTEMPTS = 2
MIN_REMAINING_BUDGET_SECONDS = 0.05
IGNORED_DIR_NAMES = frozenset({".git", "__pycache__", ".pytest_cache", ".mypy_cache"})

_SCRIPT_TAG_RE = re.compile(
    r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_TODO_RE = re.compile(r"\b(?:TODO|FIXME)\b")
_PLAYWRIGHT_JS_RE = re.compile(
    r"""(?:require\(\s*['"]playwright['"]\s*\)|from\s+['"]playwright['"]|import\(\s*['"]playwright['"]\s*\))"""
)
_PLAYWRIGHT_PY_RE = re.compile(
    r"""^\s*(?:import\s+playwright\b|from\s+playwright(?:\.\w+)*\s+import\b)""",
    re.MULTILINE,
)

# Recognized missing-runtime / missing-browser error signatures -> UNVERIFIED (not product FAIL)
_MISSING_RUNTIME_PATTERNS = (
    "executable doesn't exist",
    "please run the following command to download new browsers",
    "cannot find module 'playwright'",
    'cannot find module "playwright"',
    "modulenotfounderror: no module named 'playwright'",
    "command not found",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".nestra-vd-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_copy_file(src: Path, dst: Path) -> None:
    """Copy src to dst via a fresh sibling temp file + atomic os.replace (hard-link safe)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".nestra-cp-", suffix=".tmp", dir=str(dst.parent))
    os.close(fd)
    try:
        shutil.copy2(src, tmp_name)
        os.replace(tmp_name, dst)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _check_no_overlap(resolved_session: Path, resolved_target: Path) -> None:
    """Reject equal or overlapping session_dir and target paths in BOTH directions."""
    if resolved_session == resolved_target:
        raise ValueError("session_dir must not equal target")
    if _is_relative_to(resolved_session, resolved_target):
        raise ValueError("session_dir must live outside target directory")
    if _is_relative_to(resolved_target, resolved_session):
        raise ValueError("target must not live inside session_dir")


def _validate_session_and_target(session_dir: Path, target_path: Path) -> tuple[Path, Path]:
    """Validate that session_dir and target_path do not overlap or use direct symlinks."""
    if session_dir.is_symlink():
        raise ValueError(f"session_dir must not be a symlink: {session_dir}")
    if target_path.is_symlink():
        raise ValueError(f"target must not be a symlink: {target_path}")
    if not target_path.exists():
        raise FileNotFoundError(f"target does not exist: {target_path}")

    resolved_session = session_dir.resolve()
    resolved_target = target_path.resolve()
    _check_no_overlap(resolved_session, resolved_target)
    return resolved_session, resolved_target


def _assert_no_symlink_ancestors_changed(recorded_canonical: Path) -> None:
    """Verify recorded_canonical has not been redirected through any newly symlinked ancestor."""
    # Check every path component starting from the filesystem root down to recorded_canonical.
    # Recorded paths are already resolved canonical paths (e.g. /private/tmp/... on macOS),
    # so any symlink encountered along recorded_canonical itself means an ancestor was replaced.
    cur = Path(recorded_canonical.anchor)
    for part in recorded_canonical.parts[1:]:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"refusing to mutate path with symlinked ancestor/component: {cur}")
    if recorded_canonical.exists() and recorded_canonical.resolve() != recorded_canonical:
        raise ValueError(
            f"canonical destination mismatch: {recorded_canonical} resolves to {recorded_canonical.resolve()}"
        )


@contextlib.contextmanager
def _session_lock(resolved_session: Path) -> Iterator[None]:
    """Serialize all mutations/runs against a session via an OS-level flock file."""
    resolved_session.mkdir(parents=True, exist_ok=True)
    lock_path = resolved_session / ".session.lock"
    if lock_path.is_symlink():
        raise ValueError(f"session lock file must not be a symlink: {lock_path}")
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _collect_target_entries(target: Path) -> tuple[dict[str, Path], list[str]]:
    """Return (files_map, rel_dirs) for a file or directory target; fail closed on errors/symlinks."""
    if target.is_file():
        if target.stat().st_size == 0:
            raise ValueError(f"cannot snapshot empty file: {target}")
        return {target.name: target}, []

    if not target.is_dir():
        raise ValueError(f"target must be a regular file or directory: {target}")

    files: dict[str, Path] = {}
    rel_dirs: list[str] = []

    def _on_walk_error(exc: OSError) -> None:
        raise ValueError(f"unreadable path during snapshot traversal: {exc}") from exc

    for root, dirs, filenames in os.walk(target, followlinks=False, onerror=_on_walk_error):
        root_path = Path(root)
        # Filter ignored dirs first, then explicitly reject ANY directory symlink (fail closed).
        kept_dirs: list[str] = []
        for d in sorted(dirs):
            if d in IGNORED_DIR_NAMES:
                continue
            dpath = root_path / d
            if dpath.is_symlink():
                raise ValueError(f"target directory contains symlink directory (unsupported for snapshot): {dpath}")
            kept_dirs.append(d)
            rel_dirs.append(dpath.relative_to(target).as_posix())
        dirs[:] = kept_dirs

        for fname in sorted(filenames):
            src = root_path / fname
            if src.is_symlink():
                raise ValueError(f"target directory contains symlink (unsupported for snapshot): {src}")
            if not src.is_file():
                continue
            rel = src.relative_to(target).as_posix()
            files[rel] = src

    if not files:
        raise ValueError(f"cannot snapshot empty directory: {target}")
    return files, sorted(rel_dirs)


def _load_session(session_dir: Path) -> dict[str, Any] | None:
    session_file = session_dir / "session.json"
    if not session_file.exists():
        return None
    if session_file.is_symlink():
        raise ValueError(f"session metadata must not be a symlink: {session_file}")
    try:
        data = json.loads(session_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"corrupted session metadata {session_file}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"invalid session metadata object in {session_file}")
    return data


def _validate_positive_float(val: float, name: str) -> float:
    if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val) or val <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return float(val)


def _has_existing_snapshot_dir(resolved_session: Path) -> bool:
    snap_dir = resolved_session / "snapshot"
    if snap_dir.is_symlink():
        return True
    if not snap_dir.is_dir():
        return False
    try:
        return any(snap_dir.iterdir())
    except OSError:
        return True


def _create_snapshot_locked(
    resolved_target: Path,
    resolved_session: Path,
    *,
    budget_seconds: float,
    max_attempts: int,
    force: bool,
) -> dict[str, Any]:
    existing = _load_session(resolved_session)
    snap_dir = resolved_session / "snapshot"
    if snap_dir.is_symlink():
        raise ValueError(f"snapshot dir must not be a symlink: {snap_dir}")

    # Treat an existing non-empty snapshot directory as a protected baseline even if session.json was deleted.
    if not force and (
        (existing and existing.get("snapshot_created")) or _has_existing_snapshot_dir(resolved_session)
    ):
        raise FileExistsError(
            f"snapshot already exists in {resolved_session} (refusing to overwrite complete-first baseline)"
        )

    files, rel_dirs = _collect_target_entries(resolved_target)

    # Stage replacement into a fresh temporary directory and verify all hashes BEFORE replacing old archive.
    staging_dir = Path(tempfile.mkdtemp(prefix=".snapshot-stage-", dir=str(resolved_session)))
    backup_dir: Path | None = None
    try:
        manifest: dict[str, str] = {}
        for rel_d in rel_dirs:
            (staging_dir / rel_d).mkdir(parents=True, exist_ok=True)
        for rel, src in files.items():
            dst = staging_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            manifest[rel] = _sha256_file(dst)

        # Verify staged files match computed manifest before swap.
        for rel, digest in manifest.items():
            if _sha256_file(staging_dir / rel) != digest:
                raise ValueError(f"staged snapshot checksum verification failed for {rel}")

        if snap_dir.exists():
            backup_dir = resolved_session / f".snapshot-old-{os.getpid()}-{time.time_ns()}"
            os.replace(snap_dir, backup_dir)
        os.replace(staging_dir, snap_dir)
        if backup_dir is not None and backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
    except Exception:
        # Roll back swap if anything failed before completion
        if backup_dir is not None and backup_dir.exists() and not snap_dir.exists():
            try:
                os.replace(backup_dir, snap_dir)
            except OSError:
                pass
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    session = existing if isinstance(existing, dict) else {}
    eff_budget = float(session.get("budget_seconds", budget_seconds))
    eff_max_attempts = int(session.get("max_attempts", max_attempts))
    session.update(
        {
            "schema_version": "0.5",
            "created_at": session.get("created_at") or _utc_now(),
            "snapshot_at": _utc_now(),
            "snapshot_created": True,
            "target_path": str(resolved_target),
            "target_kind": "file" if resolved_target.is_file() else "dir",
            "snapshot_files": manifest,
            "snapshot_dirs": rel_dirs,
            "budget_seconds": eff_budget,
            "max_attempts": eff_max_attempts,
            "elapsed_seconds": float(session.get("elapsed_seconds", 0.0)),
            "attempts": session.get("attempts") if isinstance(session.get("attempts"), list) else [],
        }
    )
    _atomic_write_json(resolved_session / "session.json", session)
    return session


def create_snapshot(
    target_path: Path,
    session_dir: Path,
    *,
    budget_seconds: float = DEFAULT_BUDGET_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    force: bool = False,
) -> dict[str, Any]:
    """Archive a complete working artifact before verification/fixes for safe rollback."""
    budget = _validate_positive_float(budget_seconds, "budget_seconds")
    if isinstance(max_attempts, bool) or max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")

    resolved_session, resolved_target = _validate_session_and_target(session_dir, target_path)
    with _session_lock(resolved_session):
        return _create_snapshot_locked(
            resolved_target,
            resolved_session,
            budget_seconds=budget,
            max_attempts=max_attempts,
            force=force,
        )


def verify_snapshot_integrity(session_dir: Path, session: dict[str, Any]) -> list[str]:
    """Verify every archived snapshot file against its recorded SHA-256 digest."""
    errors: list[str] = []
    if not session.get("snapshot_created"):
        return ["no snapshot recorded in session"]
    snap_dir = session_dir / "snapshot"
    if snap_dir.is_symlink() or not snap_dir.is_dir():
        return [f"snapshot directory missing or invalid: {snap_dir}"]

    manifest = session.get("snapshot_files")
    if not isinstance(manifest, dict) or not manifest:
        return ["snapshot file manifest is missing or empty"]

    actual_files: set[str] = set()
    for root, dirs, filenames in os.walk(snap_dir, followlinks=False):
        root_path = Path(root)
        for d in list(dirs):
            if (root_path / d).is_symlink():
                errors.append(f"unexpected symlink directory in snapshot: {root_path / d}")
                dirs.remove(d)
        for fname in filenames:
            fpath = root_path / fname
            if fpath.is_symlink():
                errors.append(f"unexpected symlink file in snapshot: {fpath}")
                continue
            if fpath.is_file():
                actual_files.add(fpath.relative_to(snap_dir).as_posix())

    expected_files = set(manifest.keys())
    for missing in sorted(expected_files - actual_files):
        errors.append(f"missing archived snapshot file: {missing}")
    for extra in sorted(actual_files - expected_files):
        errors.append(f"unexpected extra file in snapshot: {extra}")

    for rel, expected_digest in sorted(manifest.items()):
        archived = snap_dir / rel
        if archived.is_file() and not archived.is_symlink():
            actual_digest = _sha256_file(archived)
            if actual_digest != expected_digest:
                errors.append(f"checksum mismatch for snapshot file {rel}")

    return errors


def restore_snapshot(session_dir: Path) -> dict[str, Any]:
    """Verify snapshot integrity and safely restore the saved complete-first artifact."""
    if session_dir.is_symlink():
        raise ValueError(f"session_dir must not be a symlink: {session_dir}")
    resolved_session = session_dir.resolve()
    if not resolved_session.is_dir():
        raise FileNotFoundError(f"session_dir does not exist: {resolved_session}")

    with _session_lock(resolved_session):
        session = _load_session(resolved_session)
        if not session:
            raise FileNotFoundError(f"no session found in {resolved_session}")

        integrity_errors = verify_snapshot_integrity(resolved_session, session)
        if integrity_errors:
            raise ValueError("snapshot integrity check failed: " + "; ".join(integrity_errors))

        target = Path(str(session["target_path"]))
        target_kind = str(session["target_kind"])

        # Reject any symlinked ancestor or changed canonical destination BEFORE any mutation.
        _assert_no_symlink_ancestors_changed(target)
        # Re-enforce BOTH overlap directions immediately before restore (e.g., if session was moved inside target).
        resolved_target = target.resolve(strict=False)
        _check_no_overlap(resolved_session, resolved_target)

        snap_dir = resolved_session / "snapshot"
        manifest: dict[str, str] = session["snapshot_files"]
        expected_dirs: list[str] = list(session.get("snapshot_dirs") or [])

        if target_kind == "file":
            rel = next(iter(manifest.keys()))
            src = snap_dir / rel
            _atomic_copy_file(src, target)
            restored_count = 1
        elif target_kind == "dir":
            target.mkdir(parents=True, exist_ok=True)
            _assert_no_symlink_ancestors_changed(target)

            # Copy all archived files atomically via fresh sibling temp files first (prevents hard-link aliasing).
            for rel_d in sorted(expected_dirs):
                dpath = target / rel_d
                if dpath.is_symlink():
                    dpath.unlink()
                dpath.mkdir(parents=True, exist_ok=True)

            for rel in sorted(manifest.keys()):
                src = snap_dir / rel
                dst = target / rel
                # Ensure no intermediate path inside target is a symlink
                cur = target
                for part in Path(rel).parts[:-1]:
                    cur = cur / part
                    if cur.is_symlink():
                        cur.unlink()
                    cur.mkdir(parents=True, exist_ok=True)
                _atomic_copy_file(src, dst)

            # Remove extra files/dirs added after snapshot (preserving ignored dirs like .git and expected_dirs).
            expected_file_set = set(manifest.keys())
            expected_dir_set = set(expected_dirs)
            for rel in expected_file_set:
                for p in Path(rel).parents:
                    if str(p) != ".":
                        expected_dir_set.add(p.as_posix())

            def _on_cleanup_error(exc: OSError) -> None:
                raise ValueError(f"cannot inspect target during restore cleanup: {exc}") from exc

            for root, dirs, filenames in os.walk(
                target, topdown=False, followlinks=False, onerror=_on_cleanup_error
            ):
                root_path = Path(root)
                rel_root = root_path.relative_to(target)
                if any(part in IGNORED_DIR_NAMES for part in rel_root.parts):
                    continue
                for fname in filenames:
                    fpath = root_path / fname
                    rel = fpath.relative_to(target).as_posix()
                    if rel not in expected_file_set:
                        fpath.unlink()
                for dname in dirs:
                    if dname in IGNORED_DIR_NAMES:
                        continue
                    dpath = root_path / dname
                    rel_d = dpath.relative_to(target).as_posix()
                    if dpath.is_symlink():
                        dpath.unlink()
                    elif rel_d not in expected_dir_set:
                        try:
                            dpath.rmdir()
                        except OSError:
                            pass
            restored_count = len(manifest)
        else:
            raise ValueError(f"unsupported target_kind: {target_kind}")

        return {
            "restored": True,
            "target_path": str(target),
            "target_kind": target_kind,
            "files_restored": restored_count,
            "restored_at": _utc_now(),
        }


def _find_local_playwright_node_paths(workspace: Path) -> list[str]:
    """Locate locally installed Playwright `node_modules` directories (zero network calls, Py3.9-safe)."""
    candidates: list[Path] = []
    env_node_path = os.environ.get("NODE_PATH", "")
    for entry in env_node_path.split(os.pathsep):
        if entry.strip():
            candidates.append(Path(entry).expanduser())

    cur = workspace.resolve()
    for parent in itertools.chain((cur,), itertools.islice(cur.parents, 4)):
        candidates.append(parent / "node_modules")

    home = Path.home()
    npx_cache = home / ".npm" / "_npx"
    if npx_cache.is_dir():
        try:
            for sub in sorted(npx_cache.iterdir()):
                nm = sub / "node_modules"
                if (nm / "playwright").is_dir() or (nm / "playwright-core").is_dir():
                    candidates.append(nm)
        except OSError:
            pass

    for global_nm in (
        Path("/opt/homebrew/lib/node_modules"),
        Path("/usr/local/lib/node_modules"),
    ):
        candidates.append(global_nm)

    found: list[str] = []
    seen: set[str] = set()
    for nm in candidates:
        if (nm / "playwright").is_dir():
            resolved = str(nm.resolve())
            if resolved not in seen:
                seen.add(resolved)
                found.append(resolved)
    return found


def _pgid_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _kill_process_group(pgid: int, proc: subprocess.Popen[str]) -> None:
    """Terminate and escalate an entire process group, checking descendants independently of leader."""
    if not _pgid_alive(pgid):
        if proc.poll() is None:
            try:
                proc.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
        return

    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        try:
            proc.terminate()
        except OSError:
            pass

    # Poll group liveness independently of leader exit for up to 0.25s, then SIGKILL survivors.
    grace_deadline = time.monotonic() + 0.25
    while time.monotonic() < grace_deadline:
        if proc.poll() is None:
            try:
                proc.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                pass
        if not _pgid_alive(pgid):
            return
        time.sleep(0.03)

    if _pgid_alive(pgid):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            try:
                proc.kill()
            except OSError:
                pass
        kill_deadline = time.monotonic() + 0.5
        while time.monotonic() < kill_deadline and _pgid_alive(pgid):
            if proc.poll() is None:
                try:
                    proc.wait(timeout=0.05)
                except subprocess.TimeoutExpired:
                    pass
            time.sleep(0.02)


def _run_bounded_command(
    cmd: list[str] | str,
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: float,
    shell: bool = False,
) -> tuple[int | None, str, str, float, bool, str | None]:
    """Run command in its own process group; clean up ALL descendants on every exit path.

    Returns (rc, stdout, stderr, duration_s, timed_out, launch_error).
    """
    started = time.monotonic()
    if timeout_seconds <= 0:
        return None, "", "", 0.0, True, None

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=shell,
            start_new_session=True,
        )
    except (FileNotFoundError, PermissionError, OSError) as exc:
        dur = round(time.monotonic() - started, 3)
        return None, "", str(exc), dur, False, f"launch_failed: {exc}"

    pgid = proc.pid
    timed_out = False
    stdout = ""
    stderr = ""
    rc: int | None = None
    try:
        try:
            stdout, stderr = proc.communicate(timeout=timeout_seconds)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_group(pgid, proc)
            try:
                stdout, stderr = proc.communicate(timeout=0.3)
            except subprocess.TimeoutExpired:
                stdout, stderr = "", ""
            rc = 124
    finally:
        # Always reap and kill any surviving background descendants even on normal exit!
        _kill_process_group(pgid, proc)

    dur = round(time.monotonic() - started, 3)
    return rc, stdout, stderr, dur, timed_out, None


def _is_static_only_invocation(tokens: list[str]) -> str | None:
    """Return a reason if tokens represent a known static-only check or no-op command."""
    if not tokens:
        return "empty_probe_command"

    # Strip leading env-var assignments (FOO=bar ...)
    idx = 0
    while idx < len(tokens) and "=" in tokens[idx] and not tokens[idx].startswith("-"):
        key = tokens[idx].split("=", 1)[0]
        if key.replace("_", "").isalnum():
            idx += 1
        else:
            break
    if idx >= len(tokens):
        return "empty_probe_command"

    cmd = Path(tokens[idx]).name.lower()
    rest = tokens[idx + 1 :]
    rest_lower = [t.lower() for t in rest]

    if cmd in ("true", ":"):
        return "static_only_probe_rejected"
    if cmd in ("node", "nodejs") and ("--check" in rest_lower or "-c" in rest_lower):
        return "static_only_probe_rejected"
    if cmd in ("bash", "sh", "zsh") and any(t in ("-n", "--noexec") for t in rest_lower):
        return "static_only_probe_rejected"
    if cmd.startswith("python") and len(rest_lower) >= 2 and rest_lower[0] == "-m" and rest_lower[1] == "py_compile":
        return "static_only_probe_rejected"
    if cmd in ("tsc",) and "--noemit" in rest_lower:
        return "static_only_probe_rejected"
    if cmd in ("eslint", "flake8", "pylint", "mypy", "pyright", "shellcheck", "htmlhint"):
        return "static_only_probe_rejected"
    if cmd == "ruff" and rest_lower and rest_lower[0] in ("check", "format"):
        return "static_only_probe_rejected"
    return None


def _is_missing_runtime_output(rc: int | None, stdout: str, stderr: str) -> str | None:
    combined = f"{stdout}\n{stderr}".lower()
    if rc == 127:
        return "probe_command_not_found"
    for pat in _MISSING_RUNTIME_PATTERNS:
        if pat in combined:
            if "playwright" in pat or "download new browsers" in pat or "executable doesn't exist" in pat:
                return "playwright_browser_unavailable"
            return "probe_runtime_unavailable"
    return None


def _collect_web_static_diagnostics(entry_file: Path, max_seconds: float) -> list[dict[str, Any]]:
    """Collect strictly diagnostic-only static hints for an HTML entry file within max_seconds."""
    diagnostics: list[dict[str, Any]] = []
    diag_deadline = time.monotonic() + max(0.0, max_seconds)

    if not entry_file.is_file():
        diagnostics.append(
            {"code": "missing_entry_file", "severity": "warning", "message": f"Entry file not found: {entry_file.name}"}
        )
        return diagnostics

    try:
        text = entry_file.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        diagnostics.append(
            {"code": "non_utf8_entry", "severity": "warning", "message": f"Entry file is not valid UTF-8: {exc}"}
        )
        return diagnostics

    if "</html>" not in text.lower()[-500:]:
        diagnostics.append(
            {
                "code": "missing_html_closing_tag",
                "severity": "info",
                "message": "No closing </html> tag found near end of file (diagnostic only).",
            }
        )

    todo_count = len(_TODO_RE.findall(text))
    if todo_count > 0:
        diagnostics.append(
            {
                "code": "todo_placeholders_present",
                "severity": "warning",
                "message": f"Found {todo_count} TODO/FIXME marker(s) in {entry_file.name} (diagnostic only).",
            }
        )

    node_bin = shutil.which("node")
    if node_bin and (diag_deadline - time.monotonic()) >= 0.25:
        for idx, match in enumerate(_SCRIPT_TAG_RE.finditer(text), start=1):
            left = diag_deadline - time.monotonic()
            if left < 0.15:
                diagnostics.append(
                    {
                        "code": "js_syntax_check_skipped_budget",
                        "severity": "info",
                        "message": "Skipped remaining inline <script> syntax checks to preserve verifier budget.",
                    }
                )
                break
            attrs = match.group("attrs") or ""
            body = match.group("body") or ""
            if re.search(r"\bsrc\s*=", attrs, re.IGNORECASE):
                continue
            type_match = re.search(r"""\btype\s*=\s*['"]?([^'">\s]+)""", attrs, re.IGNORECASE)
            if type_match:
                script_type = type_match.group(1).lower()
                if script_type not in ("text/javascript", "application/javascript", "module"):
                    continue
            if not body.strip():
                continue
            fd, tmp_js = tempfile.mkstemp(prefix="nestra-js-", suffix=".js")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(body)
                rc, _, stderr, _, timed_out, launch_err = _run_bounded_command(
                    [node_bin, "--check", tmp_js],
                    cwd=entry_file.parent,
                    env=os.environ.copy(),
                    timeout_seconds=min(1.5, left),
                )
                if timed_out or launch_err:
                    diagnostics.append(
                        {
                            "code": "js_syntax_check_timeout",
                            "severity": "info",
                            "message": f"Inline <script> #{idx} syntax check timed out (diagnostic only).",
                        }
                    )
                elif rc != 0:
                    diagnostics.append(
                        {
                            "code": "js_syntax_error",
                            "severity": "warning",
                            "message": f"Inline <script> #{idx} failed node --check: {stderr.strip()[:240]}",
                        }
                    )
            finally:
                try:
                    os.unlink(tmp_js)
                except OSError:
                    pass

    return diagnostics


class _QuietHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class _ThreadingLocalHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self) -> None:
        # Avoid HTTPServer.server_bind()'s socket.getfqdn() reverse-DNS lookup (can stall 30s+ on macOS).
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


def _start_ephemeral_server(serve_dir: Path) -> tuple[_ThreadingLocalHTTPServer, threading.Thread, str]:
    handler = functools.partial(_QuietHTTPRequestHandler, directory=str(serve_dir))
    server = _ThreadingLocalHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{port}"


def _build_human_summary(
    verdict: str,
    target_type: str,
    acceptance: str,
    duration_seconds: float,
    attempt: int,
    max_attempts: int,
    reason: str,
) -> str:
    if verdict == "PASS":
        return (
            f"PASS ({target_type}, {duration_seconds:.2f}s, attempt {attempt}/{max_attempts}): "
            f"Verified '{acceptance}'."
        )
    if verdict == "FAIL":
        return (
            f"FAIL ({target_type}, {duration_seconds:.2f}s, attempt {attempt}/{max_attempts}): "
            f"Acceptance probe failed for '{acceptance}' ({reason})."
        )
    return (
        f"UNVERIFIED ({target_type}, attempt {attempt}/{max_attempts}): "
        f"Could not verify '{acceptance}' ({reason})."
    )


def _prepare_probe_command(
    probe_script: Path | None,
    probe_cmd: str | None,
    probe_argv: list[str] | None,
    workspace: Path,
    env: dict[str, str],
) -> tuple[list[str] | str | None, bool, str | None]:
    """Resolve probe execution command. Returns (cmd, use_shell, unverified_reason)."""
    if probe_argv is not None:
        cleaned = [x for x in probe_argv if x]
        if not cleaned or not cleaned[0].strip():
            return None, False, "empty_probe_command"
        static_reason = _is_static_only_invocation(cleaned)
        if static_reason:
            return None, False, static_reason
        return list(probe_argv), False, None

    if probe_cmd is not None:
        stripped = probe_cmd.strip()
        if not stripped:
            return None, False, "empty_probe_command"
        try:
            tokens = shlex.split(stripped)
        except ValueError:
            tokens = stripped.split()
        static_reason = _is_static_only_invocation(tokens)
        if static_reason:
            return None, False, static_reason
        return stripped, True, None

    if not probe_script:
        return None, False, "no_runtime_probe_provided"

    if not probe_script.is_file():
        return None, False, f"probe_script_not_found: {probe_script}"

    suffix = probe_script.suffix.lower()
    script_text = probe_script.read_text(encoding="utf-8", errors="replace")

    if suffix in (".js", ".mjs", ".cjs"):
        node_bin = shutil.which("node")
        if not node_bin:
            return None, False, "node_unavailable"
        if _PLAYWRIGHT_JS_RE.search(script_text):
            pw_paths = _find_local_playwright_node_paths(workspace)
            if not pw_paths:
                return None, False, "playwright_unavailable"
            existing_np = env.get("NODE_PATH", "")
            merged = os.pathsep.join(pw_paths + ([existing_np] if existing_np else []))
            env["NODE_PATH"] = merged
        return [node_bin, str(probe_script)], False, None

    if suffix == ".py":
        if _PLAYWRIGHT_PY_RE.search(script_text):
            if importlib.util.find_spec("playwright") is None:
                return None, False, "playwright_unavailable"
        return [sys.executable, str(probe_script)], False, None

    if os.access(probe_script, os.X_OK):
        return [str(probe_script)], False, None

    return None, False, f"unsupported_probe_script_type: {suffix or '(no extension)'}"


def run_verification(
    *,
    target_type: str,
    target_path: Path,
    acceptance: str,
    session_dir: Path,
    entry: str | None = None,
    probe_script: Path | None = None,
    probe_cmd: str | None = None,
    probe_argv: list[str] | None = None,
    cwd: Path | None = None,
    budget_seconds: float = DEFAULT_BUDGET_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    attempt_timeout: float | None = None,
    auto_snapshot: bool = True,
) -> dict[str, Any]:
    """Execute one bounded runtime verification attempt within an interprocess-locked session."""
    if target_type not in VALID_TARGET_TYPES:
        raise ValueError(f"invalid target_type: {target_type}")
    clean_acceptance = acceptance.strip()
    if not clean_acceptance:
        raise ValueError("acceptance statement must not be empty")

    budget = _validate_positive_float(budget_seconds, "budget_seconds")
    if isinstance(max_attempts, bool) or max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    if attempt_timeout is not None:
        _validate_positive_float(attempt_timeout, "attempt_timeout")

    resolved_session, resolved_target = _validate_session_and_target(session_dir, target_path)

    with _session_lock(resolved_session):
        session = _load_session(resolved_session)

        if session is None:
            if auto_snapshot:
                session = _create_snapshot_locked(
                    resolved_target,
                    resolved_session,
                    budget_seconds=budget,
                    max_attempts=max_attempts,
                    force=False,
                )
            else:
                resolved_session.mkdir(parents=True, exist_ok=True)
                session = {
                    "schema_version": "0.5",
                    "created_at": _utc_now(),
                    "snapshot_created": False,
                    "target_path": str(resolved_target),
                    "target_kind": "file" if resolved_target.is_file() else "dir",
                    "snapshot_files": {},
                    "snapshot_dirs": [],
                    "budget_seconds": budget,
                    "max_attempts": max_attempts,
                    "elapsed_seconds": 0.0,
                    "attempts": [],
                }
                _atomic_write_json(resolved_session / "session.json", session)
        else:
            recorded_target = str(session.get("target_path", ""))
            if recorded_target and Path(recorded_target).resolve(strict=False) != resolved_target:
                raise ValueError(
                    f"session_dir belongs to a different target ({recorded_target} != {resolved_target})"
                )

        eff_budget = float(session["budget_seconds"])
        eff_max_attempts = int(session["max_attempts"])
        elapsed_so_far = float(session.get("elapsed_seconds", 0.0))
        prior_attempts = list(session.get("attempts", []))
        attempt_num = len(prior_attempts) + 1

        def _build_and_save_report(
            *,
            verdict: str,
            runtime_executed: bool,
            reason: str,
            duration_seconds: float,
            probe_returncode: int | None,
            timed_out: bool,
            diagnostics: list[dict[str, Any]],
            stdout_tail: str = "",
            stderr_tail: str = "",
            record_attempt: bool = True,
            reservation_idx: int | None = None,
        ) -> dict[str, Any]:
            new_elapsed = round(elapsed_so_far + duration_seconds, 3)
            # Hard invariant: PASS is impossible without executed runtime probe rc=0 within budget & deadline.
            if verdict == "PASS" and not (
                runtime_executed
                and not timed_out
                and probe_returncode == 0
                and new_elapsed <= eff_budget
            ):
                verdict = "UNVERIFIED"
                if new_elapsed > eff_budget:
                    timed_out = True
                    reason = "budget_exceeded"
                else:
                    reason = "invariant_guard_no_runtime_pass"

            remaining = round(max(0.0, eff_budget - new_elapsed), 3)
            reported_attempt = attempt_num if record_attempt else len(prior_attempts)
            report = {
                "schema_version": "0.5",
                "ts": _utc_now(),
                "verdict": verdict,
                "runtime_executed": runtime_executed,
                "reason": reason,
                "target_type": target_type,
                "target_path": str(resolved_target),
                "acceptance": clean_acceptance,
                "attempt": reported_attempt,
                "max_attempts": eff_max_attempts,
                "duration_seconds": round(duration_seconds, 3),
                "budget_seconds": eff_budget,
                "elapsed_seconds": new_elapsed,
                "remaining_budget_seconds": remaining,
                "timed_out": timed_out,
                "probe_returncode": probe_returncode,
                "snapshot_available": bool(session.get("snapshot_created")),
                "diagnostics_only": True,
                "diagnostics": diagnostics,
                "stdout_tail": stdout_tail[-1200:],
                "stderr_tail": stderr_tail[-1200:],
                "human_summary": _build_human_summary(
                    verdict,
                    target_type,
                    clean_acceptance,
                    duration_seconds,
                    reported_attempt,
                    eff_max_attempts,
                    reason,
                ),
            }
            if record_attempt:
                entry_obj = {
                    "attempt": attempt_num,
                    "ts": report["ts"],
                    "verdict": verdict,
                    "runtime_executed": runtime_executed,
                    "reason": reason,
                    "duration_seconds": report["duration_seconds"],
                    "timed_out": timed_out,
                    "probe_returncode": probe_returncode,
                }
                if reservation_idx is not None and reservation_idx < len(session["attempts"]):
                    session["attempts"][reservation_idx] = entry_obj
                else:
                    session["attempts"] = prior_attempts + [entry_obj]
                session["elapsed_seconds"] = new_elapsed
            session["last_verdict"] = verdict
            session["last_report_at"] = report["ts"]
            _atomic_write_json(resolved_session / "session.json", session)
            _atomic_write_json(resolved_session / "last_report.json", report)
            return report

        # Hard attempt cap check
        if len(prior_attempts) >= eff_max_attempts:
            return _build_and_save_report(
                verdict="UNVERIFIED",
                runtime_executed=False,
                reason="max_attempts_exceeded",
                duration_seconds=0.0,
                probe_returncode=None,
                timed_out=False,
                diagnostics=[],
                record_attempt=False,
            )

        remaining_budget = eff_budget - elapsed_so_far
        if remaining_budget < MIN_REMAINING_BUDGET_SECONDS:
            return _build_and_save_report(
                verdict="UNVERIFIED",
                runtime_executed=False,
                reason="budget_exhausted",
                duration_seconds=0.0,
                probe_returncode=None,
                timed_out=False,
                diagnostics=[],
                record_attempt=False,
            )

        effective_budget = (
            min(remaining_budget, float(attempt_timeout))
            if attempt_timeout is not None
            else remaining_budget
        )

        # Single monotonic admission clock & deadline covering ALL verifier work (diagnostics + probe).
        admitted_at = time.monotonic()
        deadline = admitted_at + effective_budget

        # Persist conservative attempt reservation BEFORE executing any work.
        session["attempts"] = prior_attempts + [
            {
                "attempt": attempt_num,
                "ts": _utc_now(),
                "verdict": "UNVERIFIED",
                "runtime_executed": False,
                "reason": "in_progress_or_interrupted",
                "duration_seconds": 0.0,
                "timed_out": False,
                "probe_returncode": None,
            }
        ]
        reservation_idx = len(session["attempts"]) - 1
        _atomic_write_json(resolved_session / "session.json", session)

        diagnostics: list[dict[str, Any]] = []
        env = os.environ.copy()
        env["NESTRA_DEPTH"] = str(max(1, int(os.environ.get("NESTRA_DEPTH", "0") or 0)))
        env["NESTRA_VERIFY_TARGET"] = str(resolved_target)
        env["NESTRA_VERIFY_ACCEPTANCE"] = clean_acceptance

        diag_fd, diag_file = tempfile.mkstemp(prefix="nestra-vd-diag-", suffix=".json")
        os.close(diag_fd)
        os.unlink(diag_file)
        env["NESTRA_VERIFY_DIAGNOSTICS_FILE"] = diag_file

        server: _ThreadingLocalHTTPServer | None = None
        tmp_cli_cwd: Path | None = None
        finalized = False

        try:
            if target_type == "web":
                if resolved_target.is_file():
                    serve_dir = resolved_target.parent
                    entry_rel = resolved_target.name
                    entry_file = resolved_target
                else:
                    serve_dir = resolved_target
                    entry_rel = (entry or "index.html").lstrip("/")
                    entry_file = (serve_dir / entry_rel).resolve()
                    if not _is_relative_to(entry_file, serve_dir):
                        raise ValueError(f"entry escapes target directory: {entry}")

                # Cap static diagnostics strictly to <=25% of remaining window (max 1.5s) so they never eat the budget.
                diag_allowance = min(1.5, max(0.0, (deadline - time.monotonic()) * 0.25))
                diagnostics.extend(_collect_web_static_diagnostics(entry_file, max_seconds=diag_allowance))
                workspace_for_probe = serve_dir
            else:
                workspace_for_probe = resolved_target.parent if resolved_target.is_file() else resolved_target
                existing_pp = env.get("PYTHONPATH", "")
                env["PYTHONPATH"] = os.pathsep.join(
                    [str(workspace_for_probe)] + ([existing_pp] if existing_pp else [])
                )

            cmd, use_shell, unverified_reason = _prepare_probe_command(
                probe_script.resolve() if probe_script else None,
                probe_cmd,
                probe_argv,
                workspace_for_probe,
                env,
            )
            if unverified_reason is not None or cmd is None:
                total_dur = time.monotonic() - admitted_at
                finalized = True
                return _build_and_save_report(
                    verdict="UNVERIFIED",
                    runtime_executed=False,
                    reason=unverified_reason or "no_runtime_probe_provided",
                    duration_seconds=total_dur,
                    probe_returncode=None,
                    timed_out=False,
                    diagnostics=diagnostics,
                    reservation_idx=reservation_idx,
                )

            probe_window = deadline - time.monotonic()
            if probe_window <= 0:
                total_dur = time.monotonic() - admitted_at
                finalized = True
                return _build_and_save_report(
                    verdict="UNVERIFIED",
                    runtime_executed=False,
                    reason="budget_exhausted_before_probe",
                    duration_seconds=total_dur,
                    probe_returncode=None,
                    timed_out=True,
                    diagnostics=diagnostics,
                    reservation_idx=reservation_idx,
                )

            if target_type == "web":
                server, _, base_url = _start_ephemeral_server(serve_dir)
                url_entry = "/".join(quote(part) for part in Path(entry_rel).parts)
                env["NESTRA_VERIFY_BASE_URL"] = base_url
                env["NESTRA_VERIFY_URL"] = f"{base_url}/{url_entry}"
                env["NESTRA_VERIFY_ENTRY"] = str(entry_file)
                run_cwd = cwd.resolve() if cwd else serve_dir
            else:
                if cwd is not None:
                    run_cwd = cwd.resolve()
                else:
                    tmp_cli_cwd = Path(tempfile.mkdtemp(prefix="nestra-cli-verify-"))
                    run_cwd = tmp_cli_cwd

            rc, stdout, stderr, _, timed_out, launch_err = _run_bounded_command(
                cmd,
                cwd=run_cwd,
                env=env,
                timeout_seconds=probe_window,
                shell=use_shell,
            )
            finished_at = time.monotonic()
            total_dur = finished_at - admitted_at

            # Optionally ingest diagnostic-only notes emitted by the probe script.
            diag_path = Path(diag_file)
            if diag_path.is_file():
                try:
                    extra_diag = json.loads(diag_path.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(extra_diag, list):
                        for item in extra_diag[:50]:
                            if isinstance(item, dict):
                                diagnostics.append(item)
                except (OSError, json.JSONDecodeError):
                    pass

            if launch_err:
                finalized = True
                return _build_and_save_report(
                    verdict="UNVERIFIED",
                    runtime_executed=False,
                    reason=launch_err,
                    duration_seconds=total_dur,
                    probe_returncode=None,
                    timed_out=False,
                    diagnostics=diagnostics,
                    stdout_tail=stdout,
                    stderr_tail=stderr,
                    reservation_idx=reservation_idx,
                )

            if timed_out or finished_at > deadline:
                finalized = True
                return _build_and_save_report(
                    verdict="UNVERIFIED",
                    runtime_executed=True,
                    reason=f"timeout_after_{effective_budget:.2f}s",
                    duration_seconds=total_dur,
                    probe_returncode=rc,
                    timed_out=True,
                    diagnostics=diagnostics,
                    stdout_tail=stdout,
                    stderr_tail=stderr,
                    reservation_idx=reservation_idx,
                )

            if rc == 0:
                finalized = True
                return _build_and_save_report(
                    verdict="PASS",
                    runtime_executed=True,
                    reason="probe_passed",
                    duration_seconds=total_dur,
                    probe_returncode=0,
                    timed_out=False,
                    diagnostics=diagnostics,
                    stdout_tail=stdout,
                    stderr_tail=stderr,
                    reservation_idx=reservation_idx,
                )

            # Normalize missing-runtime / missing-browser environment errors to UNVERIFIED (not product FAIL).
            env_reason = _is_missing_runtime_output(rc, stdout, stderr)
            if env_reason is not None:
                finalized = True
                return _build_and_save_report(
                    verdict="UNVERIFIED",
                    runtime_executed=False,
                    reason=env_reason,
                    duration_seconds=total_dur,
                    probe_returncode=rc,
                    timed_out=False,
                    diagnostics=diagnostics,
                    stdout_tail=stdout,
                    stderr_tail=stderr,
                    reservation_idx=reservation_idx,
                )

            finalized = True
            return _build_and_save_report(
                verdict="FAIL",
                runtime_executed=True,
                reason=f"probe_exit_{rc}",
                duration_seconds=total_dur,
                probe_returncode=rc,
                timed_out=False,
                diagnostics=diagnostics,
                stdout_tail=stdout,
                stderr_tail=stderr,
                reservation_idx=reservation_idx,
            )
        finally:
            if not finalized:
                # Always finalize accounting even if an unexpected exception occurs mid-attempt.
                try:
                    total_dur = time.monotonic() - admitted_at
                    _build_and_save_report(
                        verdict="UNVERIFIED",
                        runtime_executed=False,
                        reason="internal_error_during_attempt",
                        duration_seconds=total_dur,
                        probe_returncode=None,
                        timed_out=False,
                        diagnostics=diagnostics,
                        reservation_idx=reservation_idx,
                    )
                except Exception:
                    pass
            if server is not None:
                server.shutdown()
                server.server_close()
            if tmp_cli_cwd is not None:
                shutil.rmtree(tmp_cli_cwd, ignore_errors=True)
            try:
                os.unlink(diag_file)
            except OSError:
                pass


def validate_delivery_report_data(data: Any) -> list[str]:
    """Validate a verify_delivery.py JSON report (strict consistency checks for PASS)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["delivery report must be a JSON object"]

    verdict = data.get("verdict")
    if verdict not in VALID_VERDICTS:
        errors.append(f"verdict must be one of {VALID_VERDICTS}")

    runtime_executed = data.get("runtime_executed")
    if not isinstance(runtime_executed, bool):
        errors.append("runtime_executed must be a boolean")

    if data.get("target_type") not in VALID_TARGET_TYPES:
        errors.append(f"target_type must be one of {VALID_TARGET_TYPES}")

    acceptance = data.get("acceptance")
    if not isinstance(acceptance, str) or not acceptance.strip():
        errors.append("acceptance must be a non-empty string")

    reason = data.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        errors.append("reason must be a non-empty string")

    timed_out = data.get("timed_out")
    if timed_out is not None and not isinstance(timed_out, bool):
        errors.append("timed_out must be a boolean when present")

    probe_rc = data.get("probe_returncode")
    if probe_rc is not None and (isinstance(probe_rc, bool) or not isinstance(probe_rc, int)):
        errors.append("probe_returncode must be an integer or null")

    elapsed = data.get("elapsed_seconds")
    budget = data.get("budget_seconds")
    if elapsed is not None and (isinstance(elapsed, bool) or not isinstance(elapsed, (int, float)) or elapsed < 0):
        errors.append("elapsed_seconds must be a non-negative number")
    if budget is not None and (isinstance(budget, bool) or not isinstance(budget, (int, float)) or budget <= 0):
        errors.append("budget_seconds must be a positive number")

    attempt = data.get("attempt")
    max_attempts = data.get("max_attempts")
    if attempt is not None and (isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0):
        errors.append("attempt must be a non-negative integer")
    if max_attempts is not None and (
        isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1
    ):
        errors.append("max_attempts must be an integer >= 1")

    # Strict cross-field consistency for PASS verdicts (prevents forged/contradictory PASS)
    if verdict == "PASS":
        if runtime_executed is not True:
            errors.append("verdict PASS requires runtime_executed=true")
        if timed_out is True:
            errors.append("verdict PASS is incompatible with timed_out=true")
        if probe_rc != 0:
            errors.append("verdict PASS requires probe_returncode=0")
        if reason != "probe_passed":
            errors.append("verdict PASS requires reason='probe_passed'")
        if (
            isinstance(elapsed, (int, float))
            and not isinstance(elapsed, bool)
            and isinstance(budget, (int, float))
            and not isinstance(budget, bool)
            and elapsed > budget
        ):
            errors.append("verdict PASS is incompatible with elapsed_seconds > budget_seconds")
        if (
            isinstance(attempt, int)
            and not isinstance(attempt, bool)
            and isinstance(max_attempts, int)
            and not isinstance(max_attempts, bool)
            and (attempt < 1 or attempt > max_attempts)
        ):
            errors.append("verdict PASS requires 1 <= attempt <= max_attempts")

    return errors


def _emit_output(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        summary = payload.get("human_summary")
        if isinstance(summary, str) and summary:
            print(summary)
            if payload.get("diagnostics"):
                print(f"Diagnostics (info only): {len(payload['diagnostics'])} note(s)")
        else:
            print(json.dumps(payload, indent=2, ensure_ascii=False))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Nestra v0.5 Working Delivery — bounded runtime verification & rollback helper."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_snap = sub.add_parser("snapshot", help="Archive complete-first artifact for safe rollback.")
    p_snap.add_argument("--target", required=True, help="Path to target file or directory.")
    p_snap.add_argument("--session-dir", required=True, help="Session directory outside target.")
    p_snap.add_argument("--budget-seconds", type=float, default=DEFAULT_BUDGET_SECONDS)
    p_snap.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    p_snap.add_argument("--force", action="store_true", help="Overwrite an existing snapshot.")
    p_snap.add_argument("--json", action="store_true")

    p_restore = sub.add_parser("restore", help="Verify and restore the archived complete-first snapshot.")
    p_restore.add_argument("--session-dir", required=True, help="Session directory containing snapshot.")
    p_restore.add_argument("--json", action="store_true")

    p_run = sub.add_parser("run", help="Run one bounded task-specific runtime verification probe.")
    p_run.add_argument("--target-type", choices=VALID_TARGET_TYPES, required=True)
    p_run.add_argument("--target", required=True, help="Target file or directory to verify.")
    p_run.add_argument(
        "--acceptance",
        required=True,
        help="One-sentence core user action -> expected observable outcome.",
    )
    p_run.add_argument("--session-dir", required=True, help="Session directory outside target.")
    p_run.add_argument("--entry", default="", help="Relative HTML entry path when web target is a directory.")
    probe_group = p_run.add_mutually_exclusive_group()
    probe_group.add_argument("--probe-script", default="", help="Path to .js/.mjs/.py/executable probe script.")
    probe_group.add_argument("--probe-cmd", default=None, help="Shell command asserting the expected outcome.")
    probe_group.add_argument(
        "--probe-argv",
        default="",
        help="JSON array of command arguments (alternative to --probe-cmd without shell quoting).",
    )
    p_run.add_argument("--cwd", default="", help="Optional working directory override for the probe.")
    p_run.add_argument("--budget-seconds", type=float, default=DEFAULT_BUDGET_SECONDS)
    p_run.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    p_run.add_argument("--attempt-timeout", type=float, default=None)
    p_run.add_argument("--no-auto-snapshot", action="store_true", help="Do not auto-create snapshot on attempt 1.")
    p_run.add_argument("--json", action="store_true")

    p_status = sub.add_parser("status", help="Inspect session budget, attempts, and last report.")
    p_status.add_argument("--session-dir", required=True)
    p_status.add_argument("--json", action="store_true")

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "snapshot":
            session = create_snapshot(
                Path(args.target).expanduser(),
                Path(args.session_dir).expanduser(),
                budget_seconds=args.budget_seconds,
                max_attempts=args.max_attempts,
                force=args.force,
            )
            _emit_output(session, args.json)
            return EXIT_PASS

        if args.command == "restore":
            result = restore_snapshot(Path(args.session_dir).expanduser())
            _emit_output(result, args.json)
            return EXIT_PASS

        if args.command == "run":
            probe_argv: list[str] | None = None
            if args.probe_argv:
                raw_argv = json.loads(args.probe_argv)
                if not isinstance(raw_argv, list) or not raw_argv or not all(isinstance(x, str) for x in raw_argv):
                    raise ValueError("--probe-argv must be a non-empty JSON array of strings")
                probe_argv = raw_argv

            report = run_verification(
                target_type=args.target_type,
                target_path=Path(args.target).expanduser(),
                acceptance=args.acceptance,
                session_dir=Path(args.session_dir).expanduser(),
                entry=args.entry or None,
                probe_script=Path(args.probe_script).expanduser() if args.probe_script else None,
                probe_cmd=args.probe_cmd,
                probe_argv=probe_argv,
                cwd=Path(args.cwd).expanduser() if args.cwd else None,
                budget_seconds=args.budget_seconds,
                max_attempts=args.max_attempts,
                attempt_timeout=args.attempt_timeout,
                auto_snapshot=not args.no_auto_snapshot,
            )
            _emit_output(report, args.json)
            if report["verdict"] == "PASS":
                return EXIT_PASS
            if report["verdict"] == "FAIL":
                return EXIT_FAIL
            return EXIT_UNVERIFIED

        if args.command == "status":
            sdir = Path(args.session_dir).expanduser()
            if sdir.is_symlink():
                raise ValueError(f"session_dir must not be a symlink: {sdir}")
            resolved = sdir.resolve()
            if not resolved.is_dir():
                raise FileNotFoundError(f"session_dir does not exist: {resolved}")
            with _session_lock(resolved):
                session = _load_session(resolved)
                if not session:
                    raise FileNotFoundError(f"no session found in {resolved}")
                last_report_path = resolved / "last_report.json"
                last_report = (
                    json.loads(last_report_path.read_text(encoding="utf-8"))
                    if last_report_path.is_file() and not last_report_path.is_symlink()
                    else None
                )
                integrity_errors = (
                    verify_snapshot_integrity(resolved, session) if session.get("snapshot_created") else []
                )
            payload = {
                "session": session,
                "snapshot_integrity_ok": not integrity_errors if session.get("snapshot_created") else False,
                "snapshot_integrity_errors": integrity_errors,
                "last_report": last_report,
            }
            _emit_output(payload, args.json)
            return EXIT_PASS

    except (OSError, ValueError, FileExistsError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_USAGE

    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
