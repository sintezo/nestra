#!/usr/bin/env python3
"""Nestra v0.8.1 — Private Gateway Security Guards, Project Registry & Live SSE Replay.

Zero-dependency (Python 3.9+ stdlib) gateway primitives layered over `nestra_auth`
and `nestra_run`:
- Strict Host / Origin / CORS / duplicate-header validation (zero reliance on
  untrusted `X-Forwarded-*` headers or network membership).
- Exact normalized loopback Host == Origin matching (prevents cross-hostname
  localhost/127.0.0.1 mixing while preserving SSH port-forwarding support).
- Explicit public-origin allowlist (e.g. `https://<node>.<tailnet>.ts.net`) with
  strict deny-by-default Bearer authentication on all remote API/SSE/evidence routes.
- Registered project registry (`projects.json`, `0o600`, `O_NOFOLLOW`, `flock`) so
  remote clients inspect/approve only owner-registered project IDs (never raw
  host filesystem paths).
- Bounded live SSE event aggregator combining `journal.jsonl` and `v0.7.7`
  `evidence/events_*.jsonl` + `evidence/challenge_events_*.jsonl`, with
  `node_id:run_key:seq` cursors, `Last-Event-ID` replay, gap snapshot reset,
  heartbeat, connection limits, and immediate disconnection on device revocation.
"""

from __future__ import annotations

import fcntl
import hmac
import json
import os
import re
import secrets
import stat
import subprocess
import threading
import time
import urllib.parse
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import nestra_auth as na
import nestra_run as nr
import nestra_secrets as ns

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SSE_REPLAY_LIMIT = 200
_MAX_LIVE_EVENT_SUMMARY = 220
_MAX_SSE_CONNECTIONS = 16


def _normalize_host_header(raw_host: str) -> tuple[str, int | None]:
    raw = (raw_host or "").strip().lower()
    if not raw or any(c in raw for c in "/\\@ \t\r\n"):
        return "", None
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            return "", None
        host = raw[1:end]
        rest = raw[end + 1 :]
        if not host:
            return "", None
        if not rest:
            return host, None
        if rest.startswith(":") and rest[1:].isdigit():
            port = int(rest[1:])
            return (host, port) if 1 <= port <= 65535 else ("", None)
        return "", None
    if ":" in raw:
        host, port_str = raw.rsplit(":", 1)
        if not host or not port_str.isdigit():
            return "", None
        port = int(port_str)
        return (host, port) if 1 <= port <= 65535 else ("", None)
    return raw, None


def normalize_origin(
    raw_origin: str,
    *,
    allow_http_loopback: bool = False,
    reject_loopback: bool = False,
) -> str:
    """Validate and canonicalize an origin (`https://host[:port]` or loopback `http://...`)."""
    raw = (raw_origin or "").strip()
    if not raw:
        raise ValueError("origin must be non-empty")
    parsed = urllib.parse.urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if (
        not host
        or parsed.path
        or parsed.params
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError(f"invalid origin (must be scheme://host[:port] with no path): {raw!r}")
    if reject_loopback and host in LOOPBACK_HOSTS:
        raise ValueError(f"public origin must not use a loopback host: {raw!r}")
    if scheme == "https":
        default_port = 443
    elif scheme == "http" and allow_http_loopback and host in LOOPBACK_HOSTS:
        default_port = 80
    else:
        raise ValueError(f"origin must use https (or loopback http where permitted): {raw!r}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"invalid origin port: {raw!r}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"invalid origin port: {raw!r}")
    host_fmt = f"[{host}]" if ":" in host else host
    if port is None or port == default_port:
        return f"{scheme}://{host_fmt}"
    return f"{scheme}://{host_fmt}:{port}"


def _origin_host_port(canonical_origin: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlparse(canonical_origin)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    default_port = 443 if scheme == "https" else 80
    port = parsed.port if parsed.port is not None else default_port
    return scheme, host, port


def _get_header_values(headers: Any, name: str) -> list[str]:
    if hasattr(headers, "get_all"):
        vals = headers.get_all(name) or []
        return [str(v) for v in vals]
    val = headers.get(name)
    return [str(val)] if val is not None else []


@dataclass(frozen=True)
class GatewayContext:
    principal: na.Principal | None
    is_public_host: bool
    canonical_host: str
    effective_host_port: int
    cors_origin: str | None


def validate_gateway_request(
    *,
    headers: Any,
    method: str,
    path: str,
    server_port: int,
    csrf_token: str,
    identity_provider: na.IdentityProvider,
    public_origins: tuple[str, ...],
    cors_origins: tuple[str, ...],
    required_scope: str | None,
    allow_unauthenticated_remote: bool = False,
) -> tuple[int, dict[str, Any] | None, GatewayContext | None]:
    """Enforce Host, Origin, CORS, duplicate-header, CSRF, and Zero-Trust Bearer auth.

    Returns `(0, None, GatewayContext)` on success, or `(http_status, error_payload, None)` on denial.
    """
    # 1. Reject duplicate security-sensitive headers (prevents proxy/parser smuggling).
    for hdr in ("Host", "Origin", "Authorization", "X-Nestra-CSRF"):
        if len(_get_header_values(headers, hdr)) > 1:
            return 400, {"error": f"duplicate_{hdr.lower().replace('-', '_')}_header"}, None

    host_vals = _get_header_values(headers, "Host")
    host_hdr = host_vals[0].strip() if host_vals else ""
    hostname, host_port = _normalize_host_header(host_hdr)
    if not hostname:
        return 403, {"error": "forbidden_host"}, None

    # 2. Classify Host: check explicitly configured public HTTPS origins BEFORE loopback.
    public_host_map: dict[tuple[str, int], str] = {}
    for orig in public_origins:
        _scheme, p_host, p_port = _origin_host_port(orig)
        public_host_map[(p_host, p_port)] = orig

    public_port_candidate = host_port if host_port is not None else 443
    is_loopback = hostname in LOOPBACK_HOSTS
    is_public_host = False
    effective_port: int

    if (hostname, public_port_candidate) in public_host_map:
        effective_port = public_port_candidate
        is_public_host = True
    elif is_loopback:
        if host_port is None and server_port != 80:
            return 403, {"error": "forbidden_host_port"}, None
        effective_port = host_port if host_port is not None else 80
        if not (1 <= effective_port <= 65535):
            return 403, {"error": "forbidden_host_port"}, None
    else:
        return 403, {"error": "forbidden_host"}, None

    canonical_host_fmt = f"[{hostname}]" if ":" in hostname else hostname
    same_origin_expected = (
        public_host_map[(hostname, effective_port)]
        if is_public_host
        else (f"http://{canonical_host_fmt}" if effective_port == 80 else f"http://{canonical_host_fmt}:{effective_port}")
    )

    # 3. Validate Origin header (exact normalized match for same-origin, or explicit CORS allowlist).
    allowed_cors_set = set(public_origins) | set(cors_origins)
    origin_vals = _get_header_values(headers, "Origin")
    raw_origin = origin_vals[0].strip() if origin_vals else ""
    cors_origin: str | None = None
    origin_is_same = False

    if raw_origin:
        try:
            canon_origin = normalize_origin(raw_origin, allow_http_loopback=True)
        except ValueError:
            return 403, {"error": "forbidden_origin"}, None
        if canon_origin == same_origin_expected:
            origin_is_same = True
            if canon_origin in allowed_cors_set:
                cors_origin = canon_origin
        elif canon_origin in allowed_cors_set:
            cors_origin = canon_origin
        else:
            return 403, {"error": "forbidden_origin"}, None

    # Preflight OPTIONS: only respond for explicitly allowlisted CORS origins (or same-origin).
    if method == "OPTIONS":
        if not raw_origin or (not origin_is_same and cors_origin is None):
            return 403, {"error": "forbidden_origin"}, None
        return 0, None, GatewayContext(
            principal=None,
            is_public_host=is_public_host,
            canonical_host=hostname,
            effective_host_port=effective_port,
            cors_origin=cors_origin or same_origin_expected,
        )

    # 4. Parse Authorization header (Bearer token) if present.
    auth_vals = _get_header_values(headers, "Authorization")
    raw_auth = auth_vals[0].strip() if auth_vals else ""
    principal: na.Principal | None = None

    if raw_auth:
        scheme, sep, token = raw_auth.partition(" ")
        if not sep or scheme.lower() != "bearer" or not token.strip():
            return 401, {"error": "invalid_authorization_header"}, None
        principal = identity_provider.authenticate_bearer(token.strip())
        if principal is None:
            return 401, {"error": "invalid_or_revoked_token"}, None
        # Cross-origin requests with Bearer token MUST come from an explicitly allowlisted origin.
        if raw_origin and not origin_is_same and cors_origin is None:
            return 403, {"error": "forbidden_origin"}, None
    else:
        if is_public_host:
            if not allow_unauthenticated_remote:
                return 401, {"error": "authentication_required"}, None
        else:
            # Cross-origin browser request to loopback WITHOUT Bearer token is denied.
            if raw_origin and not origin_is_same:
                return 403, {"error": "forbidden_origin"}, None
            principal = na.Principal(
                kind="loopback_owner",
                device_id=None,
                label="Local owner",
                scopes=na.ALL_SCOPES,
            )

    # 5. Mutation checks (POST):
    if method == "POST":
        if not raw_origin:
            # Local loopback browsers always send Origin; remote CLI/native Bearer clients may omit Origin.
            if principal is None or principal.is_loopback_owner:
                return 403, {"error": "missing_origin"}, None
        if principal is not None and principal.is_loopback_owner:
            # Loopback session mutation requires exact same-origin + session CSRF token
            # (unauthenticated pairing redemption uses a single-use cryptographic challenge code instead).
            if not origin_is_same:
                return 403, {"error": "forbidden_origin"}, None
            if not (allow_unauthenticated_remote and required_scope is None):
                csrf_vals = _get_header_values(headers, "X-Nestra-CSRF")
                supplied_csrf = csrf_vals[0].strip() if csrf_vals else ""
                if not supplied_csrf or not hmac.compare_digest(supplied_csrf, csrf_token):
                    return 403, {"error": "invalid_csrf_token"}, None

    # 6. Capability scope enforcement (strictly orthogonal for paired devices).
    if required_scope is not None:
        if principal is None:
            return 401, {"error": "authentication_required"}, None
        if not principal.has_scope(required_scope):
            return 403, {
                "error": "insufficient_scope",
                "required_scope": required_scope,
                "granted_scopes": sorted(principal.scopes),
            }, None

    return 0, None, GatewayContext(
        principal=principal,
        is_public_host=is_public_host,
        canonical_host=hostname,
        effective_host_port=effective_port,
        cors_origin=cors_origin,
    )


def has_hidden_t3_ancestry(path: Path) -> bool:
    """Return True if path traverses `.t3` internal workspace directories."""
    return ".t3" in path.parts


class ProjectRegistry:
    """Owner-curated registry mapping safe `project_id`s to local repo paths.

    Remote paired clients reference ONLY registered `project_id`s and can never
    pass arbitrary host filesystem paths or browse the host filesystem.
    """

    def __init__(self, auth_dir: Path) -> None:
        self.auth_dir = auth_dir.expanduser()
        self._mem_lock = threading.Lock()

    @property
    def _path(self) -> Path:
        return self.auth_dir / "projects.json"

    @property
    def _lock_path(self) -> Path:
        return self.auth_dir / ".projects.lck"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        na.reject_symlink_chain(self.auth_dir, label="auth_dir")
        self.auth_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.auth_dir, 0o700)
        except OSError:
            pass
        na.reject_symlink_chain(self._lock_path, label=".projects.lck")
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

    def _load_unlocked(self) -> dict[str, Any]:
        raw = na._read_json_nofollow(self._path)
        if raw is None:
            return {"schema_version": "0.8.1", "projects": {}}
        # Assign legacy identities once, under the same lock as registration.
        migrated = False
        for rec in raw.setdefault("projects", {}).values():
            if not isinstance(rec, dict):
                continue
            if not rec.get("project_uid"):
                rec["project_uid"] = "proj_" + secrets.token_hex(6)
                migrated = True
            if not isinstance(rec.get("idea_capture_muted"), bool):
                rec["idea_capture_muted"] = False
                migrated = True
        if migrated:
            na._atomic_write_json_0600(self._path, raw)
        return raw

    @staticmethod
    def _resolve_repo(path: Path | str | None) -> Path | None:
        if not isinstance(path, (Path, str)) or not path:
            return None
        try:
            candidate = Path(path).expanduser()
            na.reject_symlink_chain(candidate, label="repo_path")
            return candidate.resolve(strict=True) if candidate.is_dir() else None
        except (OSError, ValueError, RuntimeError):
            return None

    def register(self, *, project_id: str, repo_path: Path, plan_path: str = "", label: str = "") -> dict[str, Any]:
        pid = (project_id or "").strip()
        if not _PROJECT_ID_RE.fullmatch(pid):
            raise ValueError("invalid project_id (alphanumeric, dot, underscore, hyphen; 1-64 chars)")
        na.reject_symlink_chain(repo_path, label="repo_path")
        resolved = repo_path.expanduser().resolve()
        if not resolved.is_dir():
            raise FileNotFoundError(f"repository directory not found: {resolved}")
        clean_plan = (plan_path or "").strip()
        if clean_plan:
            p = Path(clean_plan).expanduser()
            na.reject_symlink_chain(p, label="plan_path")
            clean_plan = str(p.resolve())
        clean_label = " ".join((label or resolved.name).split())[:80] or pid
        with self._locked():
            state = self._load_unlocked()
            previous = state["projects"].get(pid)
            same_repo = isinstance(previous, dict) and self._resolve_repo(previous.get("repo_path")) == resolved
            state["projects"][pid] = {
                "project_id": pid,
                "project_uid": previous["project_uid"] if same_repo else "proj_" + secrets.token_hex(6),
                "idea_capture_muted": previous["idea_capture_muted"] if same_repo else False,
                "label": clean_label,
                "repo_path": str(resolved),
                "plan_path": clean_plan,
                "registered_at": na.utc_now(),
            }
            na._atomic_write_json_0600(self._path, state)
            return dict(state["projects"][pid])

    def set_idea_capture_muted(self, project_id: str, muted: bool) -> dict[str, Any]:
        if not isinstance(muted, bool):
            raise ValueError("muted must be a boolean")
        with self._locked():
            state = self._load_unlocked()
            rec = state["projects"][project_id.strip()]
            rec["idea_capture_muted"] = muted
            na._atomic_write_json_0600(self._path, state)
            return dict(rec)

    def find_by_repo_path(self, repo_path: Path | str) -> dict[str, Any] | None:
        target = self._resolve_repo(repo_path)
        if target is None:
            return None
        with self._locked():
            for rec in self._load_unlocked()["projects"].values():
                if isinstance(rec, dict) and self._resolve_repo(rec.get("repo_path")) == target:
                    return dict(rec)
        return None

    def remove(self, project_id: str) -> bool:
        pid = (project_id or "").strip()
        with self._locked():
            state = self._load_unlocked()
            existed = pid in state["projects"]
            state["projects"].pop(pid, None)
            if existed:
                na._atomic_write_json_0600(self._path, state)
            return existed

    def get(self, project_id: str) -> dict[str, Any] | None:
        pid = (project_id or "").strip()
        if not _PROJECT_ID_RE.fullmatch(pid):
            return None
        with self._locked():
            state = self._load_unlocked()
            rec = state["projects"].get(pid)
            return dict(rec) if isinstance(rec, dict) else None

    def chat_targets(self) -> list[dict[str, str]]:
        """Project identities only. No Git probes or filesystem paths in chat choices."""
        with self._locked():
            return [{key: row[key] for key in ("project_id", "project_uid", "label")}
                    for row in self._load_unlocked()["projects"].values()]

    def list_public(self) -> list[dict[str, Any]]:
        """List registered projects without exposing raw host filesystem paths to remote clients."""
        with self._locked():
            state = self._load_unlocked()
            out = []
            for rec in state["projects"].values():
                if not isinstance(rec, dict):
                    continue
                head_sha: str | None = None
                has_plan = False
                raw_repo = str(rec.get("repo_path") or "").strip()
                if raw_repo:
                    repo_p = Path(raw_repo)
                    try:
                        if repo_p.is_dir() and not repo_p.is_symlink():
                            proc = subprocess.run(
                                ["git", "--no-optional-locks", "rev-parse", "HEAD"],
                                cwd=str(repo_p),
                                capture_output=True,
                                text=True,
                                timeout=3,
                                check=False,
                            )
                            cand = proc.stdout.strip()
                            if proc.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", cand):
                                head_sha = cand
                            explicit_plan = str(rec.get("plan_path") or "").strip()
                            if explicit_plan:
                                pp = Path(explicit_plan)
                                has_plan = pp.is_file() and not pp.is_symlink()
                            else:
                                dp = repo_p / ".nestra" / "plan.json"
                                has_plan = dp.is_file() and not dp.is_symlink()
                    except (OSError, subprocess.SubprocessError):
                        pass
                label = str(rec.get("label") or rec.get("project_id") or "")
                out.append(
                    {
                        "project_id": rec.get("project_id"),
                        "project_uid": rec["project_uid"],
                        "idea_capture_muted": rec["idea_capture_muted"],
                        "name": label,
                        "label": label,
                        "head_sha": head_sha,
                        "has_plan": has_plan,
                        "registered_at": rec.get("registered_at"),
                    }
                )
            return sorted(out, key=lambda p: str(p.get("label") or "").lower())


def event_timestamp(row: dict[str, Any]) -> str:
    value = row.get("ts") or row.get("timestamp")
    if isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})?", value
    ):
        return value
    return ""


def _runtime_replay(row: dict[str, Any], guard: ns.RedactionGuard) -> dict[str, Any]:
    # The original activity channel travels alongside live_activity. Don't leak
    # the underlying command, output or model response through cursor replay.
    kind, phase, reason = row.get("kind"), row.get("phase"), row.get("credit_reason")
    summary = row.get("summary")
    legacy = ("runtime" not in row and row.get("credited_progress") is True
              and kind in ("command_execution", "worker", "step", "challenge_check")
              and event_timestamp(row) and isinstance(summary, str))
    if legacy and re.fullmatch(r"[a-z0-9-]{1,40}(?: exit=[0-9]{1,3})?", summary):
        summary = guard.scrub_text(summary)
    else:
        summary = "Worker update"
    return {
        "ts": event_timestamp(row),
        "kind": kind if kind in ("thread.started", "turn.started", "turn.completed", "turn.failed",
                                 "command_execution", "file_change", "mcp_tool_call", "web_search",
                                 "agent_message", "reasoning", "agent_response", "tool", "result",
                                 "init", "planning", "progress", "nestra_progress", "log", "error") else "event",
        "phase": phase if phase in ("started", "updated", "completed", "ACTIVE", "DONE", "failed") else "",
        "credited_progress": row.get("credited_progress") is True,
        "credit_reason": reason if reason in ("accepted", "non_progress_event", "empty_payload",
                                              "unstructured_log", "duplicate_loop", "expired") else "",
        "summary": summary,
    }


def _safe_read_jsonl_fd(dir_fd: int, name: str, window: int = _SSE_REPLAY_LIMIT) -> tuple[int, list[dict[str, Any]]]:
    """Stream JSONL via dir_fd + O_NOFOLLOW, capping individual records at 64 KiB.

    Returns `(total_valid_rows, tail_rows)` so cursors remain strictly monotonic even on
    multi-megabyte event logs with tens of thousands of rows.
    """
    flags = os.O_RDONLY | os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except OSError:
        return 0, []
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return 0, []
        total = 0
        tail: deque[dict[str, Any]] = deque(maxlen=max(1, window))
        with os.fdopen(fd, "rb") as f:
            fd = -1
            for raw_line in iter(lambda: f.readline(65537), b""):
                if len(raw_line) > 65536:
                    while raw_line and not raw_line.endswith(b"\n"):
                        raw_line = f.readline(65537)
                    continue
                line = raw_line.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        total += 1
                        tail.append(obj)
                except (ValueError, RecursionError):
                    continue
        return total, list(tail)
    finally:
        if fd >= 0:
            os.close(fd)


def format_sse_cursor(node_id: str, run_key: str, counts: tuple[int, int, int]) -> str:
    return f"{node_id}:{run_key}:{counts[0]}.{counts[1]}.{counts[2]}"


def parse_sse_cursor(cursor: str) -> tuple[str, str, tuple[int, int, int]] | None:
    raw = (cursor or "").strip()
    if not raw:
        return None
    parts = raw.rsplit(":", 2)
    if len(parts) != 3:
        return None
    vec = parts[2].split(".")
    if len(vec) != 3 or not all(v.isdigit() for v in vec):
        return None
    return parts[0], parts[1], (int(vec[0]), int(vec[1]), int(vec[2]))


def collect_run_stream_state(
    *,
    node_id: str,
    run_key: str,
    state_dir: Path,
    limit: int = _SSE_REPLAY_LIMIT,
) -> dict[str, Any]:
    """Collect per-stream bounded windows (`journal`, `worker`, `challenge`) with independent monotonic sequences.

    Independent per-source sequence numbers guarantee that same-second events across
    `journal.jsonl`, `events_*.jsonl`, and `challenge_events_*.jsonl` can never reorder
    or duplicate already-delivered events on `Last-Event-ID` replay.
    """
    streams: dict[str, list[dict[str, Any]]] = {"journal": [], "worker": [], "challenge": []}
    totals: dict[str, int] = {"journal": 0, "worker": 0, "challenge": 0}
    mins: dict[str, int] = {"journal": 1, "worker": 1, "challenge": 1}

    entries, _ = nr._read_journal(state_dir / "journal.jsonl")
    totals["journal"] = len(entries)
    j_slice = entries[-limit:] if len(entries) > limit else entries
    j_start = max(1, len(entries) - len(j_slice) + 1)
    mins["journal"] = j_start
    for offset, e in enumerate(j_slice):
        s_seq = j_start + offset
        streams["journal"].append(
            {
                "source": "journal",
                "source_seq": s_seq,
                "ts": str(e.get("ts") or ""),
                "kind": str(e.get("event") or "EVENT"),
                "milestone": str(e.get("milestone") or ""),
                "attempt": e.get("attempt"),
                "credited_progress": True,
                "summary": str(e.get("note") or "")[:_MAX_LIVE_EVENT_SUMMARY],
            }
        )

    ev_dir = state_dir / "evidence"
    dir_flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        dir_flags |= os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        dir_flags |= os.O_NOFOLLOW
    ev_fd = -1
    try:
        na.reject_symlink_chain(ev_dir, stop_at=state_dir, label="evidence")
        ev_fd = os.open(str(ev_dir), dir_flags)
        all_names = os.listdir(ev_fd)
        guard = ns.RedactionGuard(
            v for k, v in os.environ.items()
            if k.startswith("NESTRA_SECRET_") or k.endswith(("_TOKEN", "_API_KEY", "_PASSWORD", "_SECRET"))
        )
        worker_files = sorted(n for n in all_names if n.startswith("events_") and n.endswith(".jsonl"))
        challenge_files = sorted(n for n in all_names if n.startswith("challenge_events_") and n.endswith(".jsonl"))
        for group_kind, group_files in (("worker", worker_files), ("challenge", challenge_files)):
            running_total = 0
            collected: list[tuple[str, str, int, dict[str, Any]]] = []
            for name in group_files:
                file_total, file_tail = _safe_read_jsonl_fd(ev_fd, name, window=limit)
                file_start_line = file_total - len(file_tail) + 1
                running_total += file_total
                for offset, row in enumerate(file_tail):
                    event = {"source": group_kind, **_runtime_replay(row, guard)}
                    collected.append((event["ts"], name, file_start_line + offset, event))
            collected.sort(key=lambda item: (item[0], item[1], item[2]))
            windowed = collected[-limit:] if len(collected) > limit else collected
            start_seq = max(1, running_total - len(windowed) + 1)
            items = []
            for offset, (_, _, _, ev) in enumerate(windowed):
                ev["source_seq"] = start_seq + offset
                items.append(ev)
            totals[group_kind] = running_total
            streams[group_kind] = items
            mins[group_kind] = items[0]["source_seq"] if items else 1
    except (OSError, ValueError):
        pass
    finally:
        if ev_fd >= 0:
            os.close(ev_fd)

    return {
        "node_id": node_id,
        "run_key": run_key,
        "streams": streams,
        "totals": (totals["journal"], totals["worker"], totals["challenge"]),
        "mins": (mins["journal"], mins["worker"], mins["challenge"]),
    }


def slice_run_stream_events(
    state: dict[str, Any],
    since: tuple[int, int, int] = (0, 0, 0),
) -> list[dict[str, Any]]:
    """Return ordered events strictly newer than `since=(j, w, c)` with monotonic vector cursors."""
    node_id = state["node_id"]
    run_key = state["run_key"]
    s_j, s_w, s_c = since
    pending: list[tuple[str, int, int, dict[str, Any]]] = []
    source_rank = {"journal": 0, "worker": 1, "challenge": 2}
    for src, cutoff in (("journal", s_j), ("worker", s_w), ("challenge", s_c)):
        for ev in state["streams"][src]:
            if ev["source_seq"] > cutoff:
                pending.append((ev["ts"], source_rank[src], ev["source_seq"], ev))
    pending.sort(key=lambda x: (x[0], x[1], x[2]))

    cur = [s_j, s_w, s_c]
    out: list[dict[str, Any]] = []
    for _, rank, s_seq, ev in pending:
        cur[rank] = max(cur[rank], s_seq)
        vec = (cur[0], cur[1], cur[2])
        cursor = format_sse_cursor(node_id, run_key, vec)
        out.append({"cursor": cursor, "seq": sum(vec), "node_id": node_id, "run_key": run_key, **ev})
    return out


def collect_run_stream_events(
    *,
    node_id: str,
    run_key: str,
    state_dir: Path,
    limit: int = _SSE_REPLAY_LIMIT,
) -> list[dict[str, Any]]:
    """Convenience helper returning the current bounded event list with vector cursors."""
    state = collect_run_stream_state(node_id=node_id, run_key=run_key, state_dir=state_dir, limit=limit)
    return slice_run_stream_events(state, since=(0, 0, 0))


def format_sse_frame(event_name: str, data: dict[str, Any], *, event_id: str | None = None) -> bytes:
    lines: list[str] = []
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_name}")
    lines.append("data: " + json.dumps(data, ensure_ascii=False))
    lines.append("")
    lines.append("")
    return "\n".join(lines).encode("utf-8")


class SSEConnectionLimiter:
    """Bounded concurrent SSE stream counter with device revocation tracking."""

    def __init__(self, max_connections: int = _MAX_SSE_CONNECTIONS) -> None:
        self.max_connections = max(1, int(max_connections))
        self._lock = threading.Lock()
        self._active = 0
        self._device_events: dict[str, list[threading.Event]] = {}

    @contextmanager
    def acquire(self, device_id: str | None) -> Iterator[threading.Event | None]:
        stop_ev: threading.Event | None = None
        with self._lock:
            if self._active >= self.max_connections:
                yield None
                return
            self._active += 1
            stop_ev = threading.Event()
            if device_id:
                self._device_events.setdefault(device_id, []).append(stop_ev)
        try:
            yield stop_ev
        finally:
            with self._lock:
                self._active = max(0, self._active - 1)
                if device_id and stop_ev is not None:
                    lst = self._device_events.get(device_id)
                    if lst and stop_ev in lst:
                        lst.remove(stop_ev)
                        if not lst:
                            self._device_events.pop(device_id, None)

    def notify_revoked(self, device_id: str) -> None:
        with self._lock:
            for ev in self._device_events.get(device_id, ()):
                ev.set()
