#!/usr/bin/env python3
"""Nestra v0.8.1 — Zero-Trust Device Pairing, Scoped Bearer Auth & Transport Abstractions.

Zero-dependency (Python 3.9+ stdlib) identity and transport layer shared across
`nestra_ui.py`, `nestra_gateway.py`, and the `nestra` CLI.

Security invariants:
- Per-device bearer tokens are generated with 256-bit OS randomness (`secrets`)
  and stored ONLY as salted HMAC-SHA256 digests in `devices.json` (`0o600`,
  `O_NOFOLLOW`, `flock`-serialized atomic writes).
- Pairing challenges are high-entropy (80-bit), short-lived (default 300 s),
  single-use, atomically redeemed under `flock`, and rate-limited against
  brute-force attempts.
- Capabilities (`read`, `chat`, `decide`, `admin`) are strictly orthogonal with
  zero implicit scope escalation.
- Revocation takes effect immediately on disk (`revocation_epoch`) so both HTTP
  requests and live SSE streams disconnect revoked devices without restart.
- Network membership (e.g. Tailscale) NEVER grants authentication on its own.
"""

from __future__ import annotations

import abc
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

ALL_SCOPES = frozenset({"read", "code_read", "chat", "decide", "admin"})
ROLE_PRESETS: dict[str, tuple[str, ...]] = {
    "viewer": ("read",),
    "advisor": ("read", "chat"),
    "owner": ("read", "chat", "code_read", "decide"),
}
DEFAULT_PAIR_TTL_SECONDS = 300


class PermissionConflictError(RuntimeError):
    """Raised when an optimistic expected_revision check fails on device scope update."""


class DeviceRevokedError(RuntimeError):
    """Raised when attempting to modify permissions of a revoked device."""
MIN_PAIR_TTL_SECONDS = 30
MAX_PAIR_TTL_SECONDS = 900
MAX_PAIR_FAILURES = 5
PAIR_LOCKOUT_SECONDS = 60.0
TOKEN_PREFIX = "nst_"
_DEVICE_ID_RE = re.compile(r"^[a-f0-9]{16}$")
_PAIR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 32 unambiguous chars (5 bits each)
_OS_ROOT_SYMLINKS = frozenset({Path("/var"), Path("/tmp"), Path("/etc")})


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_auth_dir() -> Path:
    override = os.environ.get("NESTRA_AUTH_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".nestra" / "auth"


def reject_symlink_chain(path: Path, stop_at: Path | None = None, label: str = "path") -> None:
    """Reject symlinks on `path` and ancestors up to `stop_at` (ignoring macOS /var,/tmp,/etc)."""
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


def normalize_scopes(scopes: Iterable[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in scopes:
        if not isinstance(raw, str):
            raise ValueError("scope must be a string")
        s = raw.strip().lower()
        if not s:
            continue
        if s not in ALL_SCOPES:
            raise ValueError(f"unsupported scope: {s!r} (allowed: {', '.join(sorted(ALL_SCOPES))})")
        if s not in seen:
            seen.add(s)
            cleaned.append(s)
    if not cleaned:
        raise ValueError("at least one valid scope is required")
    return sorted(cleaned)


def _hmac_digest(salt_hex: str, secret_value: str) -> str:
    return hmac.new(
        bytes.fromhex(salt_hex),
        secret_value.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _normalize_pair_code(raw: str) -> str:
    return re.sub(r"[\s-]+", "", (raw or "").strip().upper())


def _format_pair_code(compact: str) -> str:
    return "-".join(compact[i : i + 4] for i in range(0, len(compact), 4))


def _atomic_write_json_0600(path: Path, data: dict[str, Any]) -> None:
    reject_symlink_chain(path, label=path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    payload = (json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, payload)
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(str(tmp_path), str(path))
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _read_json_nofollow(path: Path) -> dict[str, Any] | None:
    reject_symlink_chain(path, label=path.name)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{path.name} must be a regular file")
        with os.fdopen(fd, "rb") as f:
            fd = -1
            raw = f.read(1024 * 1024)
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError(f"{path.name} must contain a JSON object")
        return obj
    finally:
        if fd >= 0:
            os.close(fd)


def scopes_for_role(role: str) -> list[str]:
    key = (role or "").strip().lower()
    if key not in ROLE_PRESETS:
        raise ValueError(f"unsupported role: {role!r} (allowed: {', '.join(sorted(ROLE_PRESETS))})")
    return sorted(ROLE_PRESETS[key])


def infer_role(scopes: Iterable[str]) -> str:
    norm = frozenset(s.strip().lower() for s in scopes if isinstance(s, str) and s.strip())
    for name, preset in ROLE_PRESETS.items():
        if norm == frozenset(preset):
            return name
    return "custom"


@dataclass(frozen=True)
class Principal:
    """Authenticated caller identity for every HTTP / SSE request."""

    kind: str  # "loopback_owner" | "paired_device"
    device_id: str | None
    label: str
    scopes: frozenset[str]
    permissions_revision: int = 0
    credential_generation: int = 0

    @property
    def is_loopback_owner(self) -> bool:
        return self.kind == "loopback_owner"

    @property
    def role(self) -> str:
        if self.is_loopback_owner:
            return "owner"
        return infer_role(self.scopes)

    def has_scope(self, scope: str) -> bool:
        if self.is_loopback_owner:
            return True
        return scope in self.scopes


class TransportAdapter(abc.ABC):
    """Pluggable network transport metadata (keeps Nestra core cloud-agnostic)."""

    name: str

    @abc.abstractmethod
    def describe(self, *, host: str, port: int, public_origins: list[str]) -> dict[str, Any]:
        """Return non-secret transport metadata and setup guidance."""


class LoopbackTransport(TransportAdapter):
    name = "loopback"

    def describe(self, *, host: str, port: int, public_origins: list[str]) -> dict[str, Any]:
        url_host = f"[{host}]" if ":" in host else host
        return {
            "name": self.name,
            "bind": f"http://{url_host}:{port}",
            "ssh_forward_hint": f"ssh -N -L {port}:127.0.0.1:{port} <user>@<host>",
            "public_origins": list(public_origins),
        }


class TailscaleServeTransport(TransportAdapter):
    name = "tailscale-serve"

    def describe(self, *, host: str, port: int, public_origins: list[str]) -> dict[str, Any]:
        origin = public_origins[0] if public_origins else "https://<your-node>.<tailnet>.ts.net"
        return {
            "name": self.name,
            "bind": f"http://127.0.0.1:{port}",
            "public_origins": list(public_origins),
            "serve_command": f"tailscale serve --bg http://127.0.0.1:{port}",
            "launch_command": f"nestra ui --port {port} --public-origin {origin}",
            "status_command": "tailscale serve status",
            "reset_command": "tailscale serve reset",
            "zero_trust_note": "Tailscale Serve provides private HTTPS transport only; every device must still pair with a scoped bearer token.",
        }


class IdentityProvider(abc.ABC):
    """Pluggable caller authentication interface."""

    name: str

    @abc.abstractmethod
    def authenticate_bearer(self, token: str) -> Principal | None:
        """Validate a bearer credential and return a Principal or None."""

    @abc.abstractmethod
    def is_principal_active(self, principal: Principal) -> bool:
        """Check whether an already-authenticated principal is still active (not revoked)."""


class DeviceStore(IdentityProvider):
    """File-backed, flock-serialized Zero-Trust device & pairing store."""

    name = "paired-device"

    def __init__(self, auth_dir: Path | None = None) -> None:
        self.auth_dir = (auth_dir or default_auth_dir()).expanduser()
        self._mem_lock = threading.Lock()
        self._revocation_listeners: list[Callable[[str], None]] = []
        self._permission_listeners: list[Callable[[str], None]] = []

    def add_permission_listener(self, fn: Callable[[str], None]) -> None:
        with self._mem_lock:
            self._permission_listeners.append(fn)

    def _ensure_dir(self) -> None:
        reject_symlink_chain(self.auth_dir, label="auth_dir")
        self.auth_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.auth_dir, 0o700)
        except OSError:
            pass

    @property
    def _devices_path(self) -> Path:
        return self.auth_dir / "devices.json"

    @property
    def _lock_path(self) -> Path:
        return self.auth_dir / ".auth.lck"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._ensure_dir()
        reject_symlink_chain(self._lock_path, label=".auth.lck")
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

    def _fallback_node_id(self) -> str:
        raw = f"{socket.gethostname()}:{self.auth_dir.resolve()}".encode("utf-8", "replace")
        return "node-" + hashlib.sha256(raw).hexdigest()[:16]

    def _load_state_unlocked(self) -> dict[str, Any]:
        raw = _read_json_nofollow(self._devices_path)
        if raw is None:
            return {
                "schema_version": "0.8.1",
                "node_id": self._fallback_node_id(),
                "revocation_epoch": 0,
                "devices": {},
                "challenges": {},
                "pair_rate_limit": {"failures": 0, "locked_until": 0.0},
            }
        raw.setdefault("schema_version", "0.8.1")
        raw.setdefault("node_id", self._fallback_node_id())
        raw.setdefault("revocation_epoch", 0)
        raw.setdefault("devices", {})
        raw.setdefault("challenges", {})
        raw.setdefault("pair_rate_limit", {"failures": 0, "locked_until": 0.0})
        return raw

    def _save_state_unlocked(self, state: dict[str, Any]) -> None:
        _atomic_write_json_0600(self._devices_path, state)

    def get_node_id(self) -> str:
        if not self._devices_path.exists():
            return self._fallback_node_id()
        with self._locked():
            state = self._load_state_unlocked()
            return str(state["node_id"])

    def add_revocation_listener(self, fn: Callable[[str], None]) -> None:
        with self._mem_lock:
            self._revocation_listeners.append(fn)

    def create_pairing_challenge(
        self,
        *,
        scopes: Iterable[str] | None = None,
        role: str | None = None,
        label: str = "Paired device",
        ttl_seconds: int = DEFAULT_PAIR_TTL_SECONDS,
    ) -> dict[str, Any]:
        if role is not None and scopes is not None:
            raise ValueError("specify either role or scopes, not both")
        if role is not None:
            norm_scopes = scopes_for_role(role)
        else:
            norm_scopes = normalize_scopes(scopes or ["read"])
        clean_label = " ".join((label or "Paired device").split())[:64] or "Paired device"
        ttl = int(ttl_seconds)
        if ttl < MIN_PAIR_TTL_SECONDS or ttl > MAX_PAIR_TTL_SECONDS:
            raise ValueError(f"ttl_seconds must be between {MIN_PAIR_TTL_SECONDS} and {MAX_PAIR_TTL_SECONDS}")

        compact_code = "".join(secrets.choice(_PAIR_ALPHABET) for _ in range(16))  # 80 bits entropy
        display_code = _format_pair_code(compact_code)
        challenge_id = secrets.token_hex(8)
        salt_hex = secrets.token_hex(16)
        code_hash = _hmac_digest(salt_hex, compact_code)

        with self._locked():
            now = time.time()
            expires_at = now + ttl
            state = self._load_state_unlocked()
            self._prune_expired_challenges(state, now)
            state["challenges"][challenge_id] = {
                "challenge_id": challenge_id,
                "salt": salt_hex,
                "code_hash": code_hash,
                "scopes": norm_scopes,
                "label": clean_label,
                "created_at": utc_now(),
                "expires_at": expires_at,
                "used": False,
            }
            self._save_state_unlocked(state)

        return {
            "challenge_id": challenge_id,
            "code": display_code,
            "scopes": norm_scopes,
            "role": infer_role(norm_scopes),
            "label": clean_label,
            "ttl_seconds": ttl,
            "expires_at": datetime.fromtimestamp(expires_at, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "node_id": state["node_id"],
        }

    def _prune_expired_challenges(self, state: dict[str, Any], now: float) -> None:
        challenges = state.get("challenges")
        if not isinstance(challenges, dict):
            state["challenges"] = {}
            return
        stale = [
            cid
            for cid, ch in challenges.items()
            if not isinstance(ch, dict) or ch.get("used") or float(ch.get("expires_at") or 0) <= now
        ]
        for cid in stale:
            challenges.pop(cid, None)

    def redeem_pairing_challenge(
        self,
        *,
        code: str,
        device_label: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Atomically redeem a single-use pairing code for a per-device bearer token."""
        compact = _normalize_pair_code(code)

        with self._locked():
            now = time.time()
            state = self._load_state_unlocked()
            rl = state.setdefault("pair_rate_limit", {"failures": 0, "locked_until": 0.0})
            locked_until = float(rl.get("locked_until") or 0.0)
            if locked_until > now:
                retry_after = max(1, int(locked_until - now + 0.999))
                return 429, {
                    "ok": False,
                    "error": "pairing_rate_limited",
                    "retry_after_s": retry_after,
                    "message": f"Too many failed pairing attempts. Try again in {retry_after}s.",
                }

            self._prune_expired_challenges(state, now)

            matched_id: str | None = None
            matched_ch: dict[str, Any] | None = None
            if len(compact) == 16:
                for cid, ch in list(state["challenges"].items()):
                    if ch.get("used"):
                        continue
                    expected = str(ch.get("code_hash") or "")
                    salt_hex = str(ch.get("salt") or "")
                    if not expected or not salt_hex:
                        continue
                    cand = _hmac_digest(salt_hex, compact)
                    if hmac.compare_digest(cand, expected):
                        matched_id = cid
                        matched_ch = ch
                        break

            if matched_id is None or matched_ch is None:
                failures = int(rl.get("failures") or 0) + 1
                rl["failures"] = failures
                if failures >= MAX_PAIR_FAILURES:
                    rl["locked_until"] = now + PAIR_LOCKOUT_SECONDS
                    rl["failures"] = 0
                self._save_state_unlocked(state)
                return 401, {"ok": False, "error": "invalid_or_expired_pairing_code"}

            # Single-use atomic redemption: consume challenge and reset rate limiter.
            state["challenges"].pop(matched_id, None)
            rl["failures"] = 0
            rl["locked_until"] = 0.0

            device_id = secrets.token_hex(8)
            secret_part = secrets.token_urlsafe(32)
            raw_token = f"{TOKEN_PREFIX}{device_id}.{secret_part}"
            salt_hex = secrets.token_hex(16)
            token_hash = _hmac_digest(salt_hex, secret_part)
            final_label = " ".join((device_label or matched_ch.get("label") or "Paired device").split())[:64]
            if not final_label:
                final_label = "Paired device"
            scopes = normalize_scopes(matched_ch.get("scopes") or ["read"])

            state["devices"][device_id] = {
                "device_id": device_id,
                "label": final_label,
                "scopes": scopes,
                "permissions_revision": 0,
                "credential_generation": 0,
                "salt": salt_hex,
                "token_hash": token_hash,
                "created_at": utc_now(),
                "revoked_at": None,
                "last_used_at": None,
            }
            self._save_state_unlocked(state)

            return 200, {
                "ok": True,
                "node_id": state["node_id"],
                "hostname": socket.gethostname().split(".")[0],
                "device_id": device_id,
                "label": final_label,
                "scopes": scopes,
                "role": infer_role(scopes),
                "permissions_revision": 0,
                "credential_generation": 0,
                "token": raw_token,
            }

    def authenticate_bearer(self, token: str) -> Principal | None:
        raw = (token or "").strip()
        if not raw.startswith(TOKEN_PREFIX):
            return None
        rest = raw[len(TOKEN_PREFIX) :]
        device_id, sep, secret_part = rest.partition(".")
        if not sep or not _DEVICE_ID_RE.fullmatch(device_id) or len(secret_part) < 16:
            return None

        with self._locked():
            state = self._load_state_unlocked()
            rec = state.get("devices", {}).get(device_id)
            if not isinstance(rec, dict) or rec.get("revoked_at"):
                return None
            salt_hex = str(rec.get("salt") or "")
            expected_hash = str(rec.get("token_hash") or "")
            if not salt_hex or not expected_hash:
                return None
            actual_hash = _hmac_digest(salt_hex, secret_part)
            if not hmac.compare_digest(actual_hash, expected_hash):
                return None
            scopes = frozenset(normalize_scopes(rec.get("scopes") or []))
            return Principal(
                kind="paired_device",
                device_id=device_id,
                label=str(rec.get("label") or device_id),
                scopes=scopes,
                permissions_revision=int(rec.get("permissions_revision") or 0),
                credential_generation=int(rec.get("credential_generation") or 0),
            )

    def is_principal_active(self, principal: Principal) -> bool:
        if principal.is_loopback_owner:
            return True
        if not principal.device_id:
            return False
        with self._locked():
            state = self._load_state_unlocked()
            rec = state.get("devices", {}).get(principal.device_id)
            return isinstance(rec, dict) and not rec.get("revoked_at")

    def check_principal_access(
        self,
        principal: Principal | None,
        *,
        required_scopes: Iterable[str] = (),
    ) -> tuple[bool, str]:
        """Re-check live device revocation, revision, generation, and scopes (for SSE replay & mid-stream)."""
        if principal is None or principal.is_loopback_owner:
            return True, "ok"
        if not principal.device_id:
            return False, "device_revoked"
        req = {s.strip().lower() for s in required_scopes if s and s.strip()}
        with self._locked():
            state = self._load_state_unlocked()
            rec = state.get("devices", {}).get(principal.device_id)
            if not isinstance(rec, dict) or rec.get("revoked_at"):
                return False, "device_revoked"
            cur_rev = int(rec.get("permissions_revision") or 0)
            cur_gen = int(rec.get("credential_generation") or 0)
            cur_scopes = frozenset(normalize_scopes(rec.get("scopes") or []))
            if cur_gen != principal.credential_generation:
                return False, "credential_rotated"
            if not req.issubset(cur_scopes):
                return False, "insufficient_scope"
            if cur_rev != principal.permissions_revision:
                return False, "permissions_changed"
            return True, "ok"

    def get_device(self, device_id: str) -> dict[str, Any]:
        target = (device_id or "").strip()
        if not _DEVICE_ID_RE.fullmatch(target):
            raise ValueError("invalid device_id")
        with self._locked():
            state = self._load_state_unlocked()
            dev = state.get("devices", {}).get(target)
            if not isinstance(dev, dict):
                raise FileNotFoundError(f"device not found: {target}")
            scopes = list(dev.get("scopes") or [])
            return {
                "device_id": dev.get("device_id"),
                "label": dev.get("label"),
                "scopes": scopes,
                "role": infer_role(scopes),
                "permissions_revision": int(dev.get("permissions_revision") or 0),
                "credential_generation": int(dev.get("credential_generation") or 0),
                "created_at": dev.get("created_at"),
                "revoked_at": dev.get("revoked_at"),
                "active": not bool(dev.get("revoked_at")),
            }

    def update_device_scopes(
        self,
        device_id: str,
        *,
        scopes: Iterable[str] | None = None,
        role: str | None = None,
        grant: Iterable[str] = (),
        remove: Iterable[str] = (),
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        """Atomically update a paired device's materialized scopes in place (host-owner only)."""
        target = (device_id or "").strip()
        if not _DEVICE_ID_RE.fullmatch(target):
            raise ValueError("invalid device_id")
        grant_list = list(grant)
        remove_list = list(remove)
        if sum(bool(x) for x in (scopes is not None, role is not None, bool(grant_list) or bool(remove_list))) != 1:
            raise ValueError("specify exactly one of scopes, role, or grant/remove")

        listeners: list[Callable[[str], None]] = []
        with self._locked():
            state = self._load_state_unlocked()
            dev = state.get("devices", {}).get(target)
            if not isinstance(dev, dict):
                raise FileNotFoundError(f"device not found: {target}")
            if dev.get("revoked_at"):
                raise DeviceRevokedError(f"device_revoked: {target}")

            cur_rev = int(dev.get("permissions_revision") or 0)
            cur_gen = int(dev.get("credential_generation") or 0)
            if expected_revision is not None and int(expected_revision) != cur_rev:
                raise PermissionConflictError(
                    f"permissions_revision conflict: expected {expected_revision}, current {cur_rev}"
                )

            cur_scopes = normalize_scopes(dev.get("scopes") or ["read"])
            if role is not None:
                new_scopes = scopes_for_role(role)
            elif scopes is not None:
                new_scopes = normalize_scopes(scopes)
            else:
                updated = set(cur_scopes)
                if grant_list:
                    updated.update(normalize_scopes(grant_list))
                if remove_list:
                    for rem in normalize_scopes(remove_list):
                        updated.discard(rem)
                new_scopes = normalize_scopes(updated)

            if "read" not in new_scopes:
                raise ValueError("read scope is required for paired devices")

            added = sorted(set(new_scopes) - set(cur_scopes))
            removed = sorted(set(cur_scopes) - set(new_scopes))
            changed = bool(added or removed)
            new_rev = cur_rev + 1 if changed else cur_rev

            if changed:
                dev["scopes"] = new_scopes
                dev["permissions_revision"] = new_rev
                dev.setdefault("credential_generation", cur_gen)
                dev["permissions_updated_at"] = utc_now()
                history = dev.setdefault("permission_history", [])
                if not isinstance(history, list):
                    history = []
                    dev["permission_history"] = history
                history.append(
                    {
                        "ts": dev["permissions_updated_at"],
                        "revision": new_rev,
                        "role": infer_role(new_scopes),
                        "added": added,
                        "removed": removed,
                    }
                )
                if len(history) > 20:
                    del history[:-20]
                self._save_state_unlocked(state)
                listeners = list(self._permission_listeners)

        for fn in listeners:
            try:
                fn(target)
            except Exception:
                pass

        return {
            "ok": True,
            "device_id": target,
            "label": dev.get("label"),
            "scopes": new_scopes,
            "role": infer_role(new_scopes),
            "previous_scopes": cur_scopes,
            "added": added,
            "removed": removed,
            "changed": changed,
            "permissions_revision": new_rev,
            "credential_generation": cur_gen,
        }

    def list_devices(self) -> list[dict[str, Any]]:
        with self._locked():
            state = self._load_state_unlocked()
            out: list[dict[str, Any]] = []
            for dev in state.get("devices", {}).values():
                if not isinstance(dev, dict):
                    continue
                scopes = list(dev.get("scopes") or [])
                out.append(
                    {
                        "device_id": dev.get("device_id"),
                        "label": dev.get("label"),
                        "scopes": scopes,
                        "role": infer_role(scopes),
                        "permissions_revision": int(dev.get("permissions_revision") or 0),
                        "credential_generation": int(dev.get("credential_generation") or 0),
                        "created_at": dev.get("created_at"),
                        "revoked_at": dev.get("revoked_at"),
                        "active": not bool(dev.get("revoked_at")),
                    }
                )
            return sorted(out, key=lambda d: (not d["active"], str(d.get("created_at") or "")))

    def revoke_device(self, device_id: str) -> dict[str, Any]:
        target = (device_id or "").strip()
        if not _DEVICE_ID_RE.fullmatch(target):
            raise ValueError("invalid device_id")
        listeners: list[Callable[[str], None]]
        with self._locked():
            state = self._load_state_unlocked()
            dev = state.get("devices", {}).get(target)
            if not isinstance(dev, dict):
                raise FileNotFoundError(f"device not found: {target}")
            already_revoked = bool(dev.get("revoked_at"))
            if not already_revoked:
                dev["revoked_at"] = utc_now()
                state["revocation_epoch"] = int(state.get("revocation_epoch") or 0) + 1
                self._save_state_unlocked(state)
            listeners = list(self._revocation_listeners)
            revoked_at = dev["revoked_at"]
        # Never acquire the push lock while holding the auth lock. A failed
        # cleanup cannot reactivate a device. Dispatch also prunes stale entries.
        try:
            from nestra_push import PushStore
            PushStore(self.auth_dir).purge_device(target)
        except (OSError, ValueError):
            pass
        for fn in listeners:
            try:
                fn(target)
            except Exception:
                pass
        return {
            "ok": True,
            "device_id": target,
            "revoked": True,
            "already_revoked": already_revoked,
            "revoked_at": revoked_at,
        }
