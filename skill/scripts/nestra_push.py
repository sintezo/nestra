#!/usr/bin/env python3
"""Web Push and native APNs, using system OpenSSL for ES256 signatures.

Security invariants:
- Web Push payloads NEVER include project names, run IDs, repository paths, question text,
  or secrets. Every notification contains ONLY the fixed generic message
  `"Nestra czeka na decyzję"` and an opaque random `notification_id`.
- APNs alerts use fixed text and carry only event, run and node routing metadata.
- VAPID ECDSA P-256 (ES256, RFC 8292) key generation and JWT signing use audited
  platform `openssl` exclusively — zero handwritten elliptic-curve crypto and zero
  third-party Python dependencies.
- Push subscription endpoints are strictly validated (`https://` only, rejecting
  loopback, link-local, private RFC1918/ULA, and metadata IP addresses to prevent SSRF).
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import nestra_auth as na

GENERIC_PUSH_MESSAGE = "Nestra czeka na decyzję"
_VAPID_SUBJECT_DEFAULT = "mailto:nestra-owner@localhost"
_P256_DER_SPKI_PREFIX = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _der_ecdsa_sig_to_p1363(der: bytes, size: int = 32) -> bytes:
    """Convert ASN.1 DER ECDSA signature (`SEQUENCE { r INTEGER, s INTEGER }`) to raw `r || s`."""
    # For P-256 the sequence and both integers always fit in short-form lengths.
    if len(der) < 8 or der[0] != 0x30 or der[1] != len(der) - 2:
        raise ValueError("invalid DER ECDSA signature header")
    idx = 2
    raw = bytearray()
    for _ in range(2):
        if idx + 2 > len(der) or der[idx] != 2:
            raise ValueError("invalid DER INTEGER")
        length = der[idx + 1]
        idx += 2
        value = der[idx:idx + length]
        idx += length
        if not value or idx > len(der) or value[0] & 0x80:
            raise ValueError("invalid DER INTEGER length or sign")
        if value[0] == 0:
            if len(value) < 2 or value[1] < 128:
                raise ValueError("invalid DER INTEGER padding")
            value = value[1:]
        if len(value) > size:
            raise ValueError("oversized ECDSA scalar")
        raw.extend(value.rjust(size, b"\0"))
    if idx != len(der):
        raise ValueError("trailing DER signature bytes")
    return bytes(raw)


def validate_push_endpoint(endpoint: str) -> str:
    """Allow only public HTTPS push endpoints (blocks SSRF against loopback/private/metadata IPs)."""
    raw = (endpoint or "").strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("push endpoint must be a valid https:// URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("push endpoint must not contain credentials")
    host = parsed.hostname.lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("push endpoint must not target local/internal hostnames")
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            raise ValueError("push endpoint IP must be globally routable")
    except ValueError as exc:
        if "globally routable" in str(exc):
            raise
        # Hostname: ensure DNS resolution (if resolvable locally) does not point to private/loopback IP.
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
            for info in infos:
                addr = ipaddress.ip_address(info[4][0])
                if not addr.is_global:
                    raise ValueError(f"push endpoint resolves to non-global IP: {addr}")
        except OSError:
            # Offline/unresolvable during validation is allowed; dispatch will fail safely if unreachable.
            pass
    return raw


def build_zero_content_payload(notification_id: str | None = None) -> dict[str, str]:
    """Construct the Web Push payload: fixed generic message + opaque ID."""
    nid = notification_id or f"notif_{secrets.token_hex(12)}"
    return {
        "title": "Nestra",
        "body": GENERIC_PUSH_MESSAGE,
        "notification_id": nid,
    }


class _PushFiles:
    def __init__(self, auth_dir: Path) -> None:
        self.auth_dir = Path(auth_dir).expanduser()
        self._mem_lock = threading.Lock()

    @property
    def _lock_path(self) -> Path:
        return self.auth_dir / ".push.lck"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        na.reject_symlink_chain(self.auth_dir, label="auth_dir")
        self.auth_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.auth_dir, 0o700)
        except OSError:
            pass
        na.reject_symlink_chain(self._lock_path, label=".push.lck")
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


class PushManager(_PushFiles):
    """Manages VAPID keys, Web Push subscriptions, and zero-content dispatch."""

    @property
    def _vapid_pem_path(self) -> Path:
        return self.auth_dir / "vapid.pem"

    @property
    def _subs_path(self) -> Path:
        return self.auth_dir / "push_subscriptions.json"

    def _require_openssl(self) -> str:
        bin_path = shutil.which("openssl")
        if not bin_path:
            raise RuntimeError("system `openssl` is required for VAPID ES256 signing")
        return bin_path

    def ensure_vapid_keys(self) -> dict[str, str]:
        """Ensure P-256 VAPID keypair exists (0o600, O_NOFOLLOW) and return base64url public key."""
        openssl = self._require_openssl()
        with self._locked():
            na.reject_symlink_chain(self._vapid_pem_path, label="vapid.pem")
            if not self._vapid_pem_path.exists():
                gen = subprocess.run(
                    [openssl, "ecparam", "-name", "prime256v1", "-genkey", "-noout"],
                    capture_output=True,
                    check=True,
                )
                fd, tmp_name = tempfile.mkstemp(prefix=".vapid.", suffix=".pem", dir=str(self.auth_dir))
                tmp_path = Path(tmp_name)
                try:
                    os.fchmod(fd, 0o600)
                    os.write(fd, gen.stdout)
                    os.fsync(fd)
                    os.close(fd)
                    fd = -1
                    os.replace(str(tmp_path), str(self._vapid_pem_path))
                except Exception:
                    if fd >= 0:
                        os.close(fd)
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
                    raise

            pub_der = subprocess.run(
                [openssl, "ec", "-in", str(self._vapid_pem_path), "-pubout", "-outform", "DER"],
                capture_output=True,
                check=True,
            ).stdout
            if len(pub_der) == 91 and pub_der.startswith(_P256_DER_SPKI_PREFIX):
                raw_pub = pub_der[len(_P256_DER_SPKI_PREFIX) :]
            elif len(pub_der) >= 65 and pub_der[-65] == 0x04:
                raw_pub = pub_der[-65:]
            else:
                raise RuntimeError("unexpected OpenSSL P-256 public key DER format")
            return {"public_key": _b64url(raw_pub), "alg": "ES256"}

    def sign_vapid_jwt(self, *, audience: str, subject: str = _VAPID_SUBJECT_DEFAULT, ttl_seconds: int = 3600) -> dict[str, str]:
        """Sign an RFC 8292 VAPID ES256 JWT using audited system `openssl`."""
        openssl = self._require_openssl()
        keys = self.ensure_vapid_keys()
        parsed = urllib.parse.urlparse(audience)
        if parsed.scheme.lower() != "https" or not parsed.netloc:
            raise ValueError("VAPID audience must be an https:// origin")
        aud = f"https://{parsed.netloc}"
        header = _b64url(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode("utf-8"))
        exp = int(time.time()) + max(60, min(int(ttl_seconds), 43200))
        claims = _b64url(
            json.dumps({"aud": aud, "exp": exp, "sub": subject}, separators=(",", ":")).encode("utf-8")
        )
        signing_input = f"{header}.{claims}".encode("ascii")
        sig_proc = subprocess.run(
            [openssl, "dgst", "-sha256", "-sign", str(self._vapid_pem_path)],
            input=signing_input,
            capture_output=True,
            check=True,
        )
        raw_sig = _der_ecdsa_sig_to_p1363(sig_proc.stdout, size=32)
        jwt = f"{header}.{claims}.{_b64url(raw_sig)}"
        return {
            "jwt": jwt,
            "public_key": keys["public_key"],
            "authorization": f"vapid t={jwt}, k={keys['public_key']}",
        }

    def _load_subs_unlocked(self) -> dict[str, Any]:
        raw = na._read_json_nofollow(self._subs_path)
        if raw is None:
            return {"schema_version": "0.9.0", "subscriptions": {}}
        raw.setdefault("subscriptions", {})
        return raw

    def register_subscription(
        self,
        *,
        endpoint: str,
        device_id: str | None = None,
        keys: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        valid_ep = validate_push_endpoint(endpoint)
        sub_id = secrets.token_hex(8)
        clean_keys = {}
        if isinstance(keys, dict):
            for k in ("p256dh", "auth"):
                if isinstance(keys.get(k), str) and keys[k].strip():
                    clean_keys[k] = keys[k].strip()[:256]
        with self._locked():
            state = self._load_subs_unlocked()
            # Deduplicate by endpoint
            for existing_id, existing in list(state["subscriptions"].items()):
                if existing.get("endpoint") == valid_ep:
                    sub_id = existing_id
                    break
            rec = {
                "subscription_id": sub_id,
                "endpoint": valid_ep,
                "device_id": device_id,
                "keys": clean_keys,
                "created_at": na.utc_now(),
            }
            state["subscriptions"][sub_id] = rec
            na._atomic_write_json_0600(self._subs_path, state)
            return {"subscription_id": sub_id, "endpoint_host": urllib.parse.urlparse(valid_ep).hostname, "created_at": rec["created_at"]}

    def list_subscriptions(self) -> list[dict[str, Any]]:
        if not self._subs_path.exists():
            return []
        with self._locked():
            state = self._load_subs_unlocked()
            return [
                {
                    "subscription_id": s.get("subscription_id"),
                    "endpoint_host": urllib.parse.urlparse(str(s.get("endpoint") or "")).hostname,
                    "device_id": s.get("device_id"),
                    "created_at": s.get("created_at"),
                }
                for s in state["subscriptions"].values()
                if isinstance(s, dict)
            ]

    def remove_subscription(self, subscription_id: str) -> bool:
        with self._locked():
            state = self._load_subs_unlocked()
            existed = subscription_id in state["subscriptions"]
            state["subscriptions"].pop(subscription_id, None)
            if existed:
                na._atomic_write_json_0600(self._subs_path, state)
            return existed

    def notify_decision_needed(
        self,
        *,
        sender: Callable[[str, dict[str, str], bytes], int] | None = None,
        timeout_s: float = 5.0,
    ) -> dict[str, Any]:
        """Dispatch a strictly zero-content push notification to all registered subscriptions."""
        payload = build_zero_content_payload()
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if not self._subs_path.exists():
            return {"notification_id": payload["notification_id"], "attempted": 0, "delivered": 0}
        with self._locked():
            subs = list(self._load_subs_unlocked()["subscriptions"].values())
        delivered = 0
        errors: list[str] = []
        for sub in subs:
            endpoint = str(sub.get("endpoint") or "")
            try:
                validate_push_endpoint(endpoint)
                parsed = urllib.parse.urlparse(endpoint)
                vapid = self.sign_vapid_jwt(audience=f"https://{parsed.netloc}")
                headers = {
                    "Authorization": vapid["authorization"],
                    "TTL": "300",
                    "Urgency": "high",
                    "Content-Type": "application/json; charset=utf-8",
                }
                if sender is not None:
                    code = int(sender(endpoint, headers, body))
                else:
                    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
                    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                        code = int(resp.status)
                if 200 <= code < 300:
                    delivered += 1
                else:
                    errors.append(f"HTTP {code}")
            except Exception as exc:
                errors.append(str(exc)[:120])
        return {
            "notification_id": payload["notification_id"],
            "body": payload["body"],
            "attempted": len(subs),
            "delivered": delivered,
            "errors": errors,
        }


def build_apns_jwt(key_path: Path, key_id: str, team_id: str, now: int | None = None) -> str:
    """Sign Apple's provider token. Only the key path is passed to OpenSSL."""
    path = Path(key_path).expanduser()
    if not path.is_file() or not all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9]+", v)
                                     for v in (key_id, team_id)):
        raise ValueError("APNs requires a local signing key, key ID and team ID")

    def encode(data: dict[str, Any]) -> str:
        return _b64url(json.dumps(data, separators=(",", ":")).encode())

    header = encode({"alg": "ES256", "kid": key_id})
    claims = encode({"iss": team_id, "iat": int(time.time() if now is None else now)})
    signing_input = f"{header}.{claims}"
    try:
        # A 64-byte signature alone cannot distinguish P-256 from other curves.
        # Normalize both named and explicit curve encodings produced by LibreSSL.
        output = ["-param_enc", "explicit", "-outform", "DER"]
        params = subprocess.run(
            ["openssl", "ec", "-in", str(path), "-passin", "pass:", "-param_out", *output],
            capture_output=True, check=True, timeout=8,
        ).stdout
        expected = subprocess.run(
            ["openssl", "ecparam", "-name", "prime256v1", *output],
            capture_output=True, check=True, timeout=8,
        ).stdout
        if not params or params != expected:
            raise ValueError("APNs requires a P-256 signing key")
        signature = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(path), "-passin", "pass:"],
            input=signing_input.encode("ascii"), capture_output=True, check=True, timeout=8,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Cannot sign APNs token with OpenSSL and the supplied key") from None
    return f"{signing_input}.{_b64url(_der_ecdsa_sig_to_p1363(signature))}"


def _validate_token(device_token: str, environment: str) -> None:
    if not isinstance(device_token, str) or not re.fullmatch(r"[a-f0-9]{64,256}", device_token):
        raise ValueError("device_token must contain 64 to 256 lowercase hexadecimal characters")
    if environment not in ("production", "sandbox"):
        raise ValueError("environment must be production or sandbox")


class PushStore(_PushFiles):
    """Local APNs settings, per-pairing tokens and bounded event replay protection."""

    def __init__(self, auth_dir: Path) -> None:
        super().__init__(auth_dir)
        self.config_path = self.auth_dir / "apns_config.json"
        self._tokens_path = self.auth_dir / "apns_tokens.json"

    def configure(self, key_path: Path, key_id: str, team_id: str, bundle_id: str,
                  sandbox: bool = False) -> None:
        if not isinstance(bundle_id, str) or not re.fullmatch(r"[A-Za-z0-9.-]{1,255}", bundle_id):
            raise ValueError("Invalid APNs bundle ID")
        path = Path(key_path).expanduser().resolve()
        build_apns_jwt(path, key_id, team_id)  # Verify locally before replacing a working configuration.
        with self._locked():
            na._atomic_write_json_0600(self.config_path, {
                "key_path": str(path), "key_id": key_id, "team_id": team_id,
                "bundle_id": bundle_id, "sandbox": sandbox,
            })

    def get_config(self) -> dict[str, Any]:
        with self._locked():
            return na._read_json_nofollow(self.config_path) or {}

    def _load_unlocked(self) -> dict[str, Any]:
        return na._read_json_nofollow(self._tokens_path) or {"tokens": {}, "recent": []}

    def register_token(self, device_id: str, device_token: str, environment: str | None = None,
                       *, device_store: na.DeviceStore | None = None) -> None:
        if not isinstance(device_id, str) or not device_id:
            raise ValueError("device_id required")
        with self._locked():
            if environment is None:
                config = na._read_json_nofollow(self.config_path) or {}
                environment = "sandbox" if config.get("sandbox") else "production"
            _validate_token(device_token, environment)
            # Recheck after authentication under the push lock. Revocation releases
            # the auth lock before purging, so registration cannot undo a purge.
            if device_store and device_id not in self._active_ids(device_store):
                raise PermissionError("device_revoked")
            state = self._load_unlocked()
            state["tokens"][device_id] = {
                "device_token": device_token, "environment": environment,
                "updated_at": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
            }
            na._atomic_write_json_0600(self._tokens_path, state)

    def unregister_token(self, device_id: str, *, expected: dict[str, Any] | None = None) -> bool:
        with self._locked():
            state = self._load_unlocked()
            record = state["tokens"].get(device_id)
            if not record or (expected is not None and dict(record, device_id=device_id) != expected):
                return False
            del state["tokens"][device_id]
            na._atomic_write_json_0600(self._tokens_path, state)
            return True

    def purge_device(self, device_id: str) -> bool:
        return self.unregister_token(device_id)

    def get_device_status(self, device_id: str) -> dict[str, Any]:
        with self._locked():
            record = self._load_unlocked()["tokens"].get(device_id)
            return {
                "registered": bool(record),
                "apns_configured": bool(na._read_json_nofollow(self.config_path)),
                "environment": record["environment"] if record else None,
            }

    @staticmethod
    def _active_ids(device_store: na.DeviceStore) -> set[str]:
        return {d["device_id"] for d in device_store.list_devices() if d["active"]}

    def list_active_tokens(self, device_store: na.DeviceStore) -> list[dict[str, Any]]:
        with self._locked():
            state = self._load_unlocked()
            tokens = state["tokens"]
            stale = tokens.keys() - self._active_ids(device_store)
            if stale:
                for device_id in stale:
                    del tokens[device_id]
                na._atomic_write_json_0600(self._tokens_path, state)
            return [dict(record, device_id=device_id) for device_id, record in tokens.items()]

    def is_current(self, target: dict[str, Any], devices: na.DeviceStore) -> bool:
        with self._locked():
            device_id = target["device_id"]
            record = self._load_unlocked()["tokens"].get(device_id)
            return (record is not None and dict(record, device_id=device_id) == target
                    and device_id in self._active_ids(devices))

    def claim_event(self, run_id: str, event: str, seq: int) -> bool:
        """Reserve a journal entry before network I/O, including across runner restarts."""
        key = hashlib.sha256(json.dumps([run_id, event, seq]).encode()).hexdigest()
        with self._locked():
            state = self._load_unlocked()
            if key in state["recent"]:
                return False
            state["recent"] = (state["recent"] + [key])[-1024:]
            na._atomic_write_json_0600(self._tokens_path, state)
            return True


_ALERTS = {
    "WAITING_FOR_OWNER": "A decision is needed.",
    "BLOCKED": "A run is blocked.",
    "STALLED": "A run has stalled.",
    "BUDGET_EXHAUSTED": "A run reached its limit.",
    "COMPLETED": "A run has completed.",
    "TEST": "Test notification.",
}


def build_notification_payload(event: str, run_id: str, milestone: str | None = None,
                               node_id: str | None = None, title: str | None = None,
                               body: str | None = None) -> dict[str, Any]:
    """Only fixed copy may appear on the lock screen. Ignore all free-form input."""
    if event not in _ALERTS or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", run_id):
        raise ValueError("Invalid notification event or run ID")
    urgent = event in ("WAITING_FOR_OWNER", "BLOCKED", "STALLED")
    return {
        "aps": {
            "alert": {"title": "Nestra", "body": _ALERTS[event]},
            "sound": "default",
            "thread-id": f"nestra-{run_id}",
            "interruption-level": "time-sensitive" if urgent else "active",
        },
        "nestra": {"event": event, "run_id": run_id, "node_id": node_id},
    }


# Injectable transport receives the HTTPS URL, headers and JSON bytes.
APNsTransport = Callable[[str, dict[str, str], bytes], tuple[int, str]]


def _curl_apns(url: str, headers: dict[str, str], body: bytes) -> tuple[int, str]:
    # Feed the request through stdin so neither the bearer nor the device token
    # appears in process listings. Ignore user curlrc settings (including redirects).
    lines = [f"url = {json.dumps(url)}"]
    lines.extend("header = " + json.dumps(f"{k}: {v}") for k, v in headers.items())
    lines.append("data-binary = " + json.dumps(body.decode("ascii")))
    proc = subprocess.run(
        ["curl", "--disable", "--http2", "--silent", "--max-time", "8",
         "--write-out", "\n%{http_code}", "--config", "-"],
        input=("\n".join(lines) + "\n").encode(), capture_output=True, check=True, timeout=8,
    )
    response, _, code = proc.stdout.rstrip().rpartition(b"\n")
    try:
        reason = json.loads(response).get("reason", "") if response else ""
    except (ValueError, AttributeError):
        # The HTTP status alone is sufficient to retire a token on 410.
        reason = ""
    return int(code), reason


def send_apns_notification(device_token: str, payload: dict[str, Any], *, jwt: str, bundle_id: str,
                           environment: str = "production",
                           transport: APNsTransport | None = None) -> tuple[int, str]:
    """Return HTTP status and APNs reason, or a generic failure on transport errors."""
    _validate_token(device_token, environment)
    host = "api.sandbox.push.apple.com" if environment == "sandbox" else "api.push.apple.com"
    headers = {
        "authorization": f"bearer {jwt}", "apns-topic": bundle_id,
        "apns-push-type": "alert", "apns-priority": "10", "content-type": "application/json",
    }
    body = json.dumps(payload, separators=(",", ":")).encode()
    try:
        return (transport or _curl_apns)(f"https://{host}/3/device/{device_token}", headers, body)
    except Exception:
        return 0, "transport_error"


def _launch_delivery(store: PushStore, event: str, run_id: str, seq: int, web_push: bool) -> None:
    """Survive immediate CLI exit, without inheriting the journal lock or runner pipes."""
    has_web_push = web_push and PushManager(store.auth_dir)._subs_path.is_file()
    if not store.config_path.is_file() and not has_web_push:
        return
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), event, run_id, str(seq), str(int(web_push))],
        env={**os.environ, "NESTRA_AUTH_DIR": str(store.auth_dir.absolute())},
        start_new_session=True, close_fds=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    threading.Thread(target=proc.wait, daemon=True).start()


def notify_run_event(auth_dir: Path, event: str, run_id: str, *, seq: int = 0,
                     milestone: str | None = None, node_id: str | None = None,
                     transport: APNsTransport | None = None, background: bool = False,
                     web_push: bool = False) -> dict[str, Any]:
    """Best-effort delivery. Runners enqueue only, CLI and tests get synchronous counts."""
    result: dict[str, Any] = {"attempted": 0, "delivered": 0, "pruned": 0}
    try:
        store = PushStore(auth_dir)
        if background:
            # Injected callables cannot cross a process boundary. Never substitute
            # production delivery when the caller supplied a test transport.
            if transport is not None:
                return dict(result, error="background_transport_unsupported")
            _launch_delivery(store, event, run_id, seq, web_push)
            return result
        config = store.get_config()
        if not config:
            return dict(result, error="apns_unconfigured")
        devices = na.DeviceStore(store.auth_dir)
        targets = store.list_active_tokens(devices)
        if not targets:
            return result
        payload = build_notification_payload(event, run_id, milestone, node_id or devices.get_node_id())
        jwt = build_apns_jwt(config["key_path"], config["key_id"], config["team_id"])
        if event != "TEST" and not store.claim_event(run_id, event, seq):
            return dict(result, duplicate=True)
        for target in targets:
            device_id = target["device_id"]
            token = target["device_token"]
            # Earlier requests may have taken seconds. Skip pairings or tokens
            # that have since been removed or replaced.
            if not store.is_current(target, devices):
                continue
            result["attempted"] += 1
            status, reason = send_apns_notification(
                token, payload, jwt=jwt, bundle_id=config["bundle_id"],
                environment=target["environment"], transport=transport,
            )
            if status == 200:
                result["delivered"] += 1
            elif status == 410 or reason in ("Unregistered", "BadDeviceToken"):
                result["pruned"] += int(store.unregister_token(device_id, expected=target))
    except Exception:
        result["error"] = "apns_unavailable"
    return result


if __name__ == "__main__":
    # Internal detached worker. All notification data comes from fixed templates.
    event, run_id, seq, web_push = sys.argv[1:]
    auth_dir = na.default_auth_dir()
    notify_run_event(auth_dir, event, run_id, seq=int(seq))
    if event == "WAITING_FOR_OWNER" and web_push == "1":
        PushManager(auth_dir).notify_decision_needed()
