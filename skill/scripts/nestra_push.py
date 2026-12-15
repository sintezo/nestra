#!/usr/bin/env python3
"""Nestra v0.9.0 — Zero-Content Push Notification Layer (VAPID ES256 via system OpenSSL).

Security invariants:
- Push payloads NEVER include project names, run IDs, repository paths, question text,
  or secrets. Every notification contains ONLY the fixed generic message
  `"Nestra czeka na decyzję"` and an opaque random `notification_id`.
- VAPID ECDSA P-256 (ES256, RFC 8292) key generation and JWT signing use audited
  platform `openssl` exclusively — zero handwritten elliptic-curve crypto and zero
  third-party Python dependencies.
- Push subscription endpoints are strictly validated (`https://` only, rejecting
  loopback, link-local, private RFC1918/ULA, and metadata IP addresses to prevent SSRF).
"""

from __future__ import annotations

import base64
import fcntl
import ipaddress
import json
import os
import secrets
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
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
    if len(der) < 8 or der[0] != 0x30:
        raise ValueError("invalid DER ECDSA signature header")
    idx = 2
    if der[1] & 0x80:
        len_bytes = der[1] & 0x7F
        idx = 2 + len_bytes
    if idx >= len(der) or der[idx] != 0x02:
        raise ValueError("invalid DER INTEGER tag for r")
    r_len = der[idx + 1]
    r_bytes = der[idx + 2 : idx + 2 + r_len]
    idx = idx + 2 + r_len
    if idx >= len(der) or der[idx] != 0x02:
        raise ValueError("invalid DER INTEGER tag for s")
    s_len = der[idx + 1]
    s_bytes = der[idx + 2 : idx + 2 + s_len]
    r = int.from_bytes(r_bytes, "big")
    s = int.from_bytes(s_bytes, "big")
    return r.to_bytes(size, "big") + s.to_bytes(size, "big")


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
    """Construct the ONLY permitted push payload: fixed generic message + opaque ID."""
    nid = notification_id or f"notif_{secrets.token_hex(12)}"
    return {
        "title": "Nestra",
        "body": GENERIC_PUSH_MESSAGE,
        "notification_id": nid,
    }


class PushManager:
    """Manages VAPID P-256 keys (via system OpenSSL), push subscriptions, and zero-content dispatch."""

    def __init__(self, auth_dir: Path) -> None:
        self.auth_dir = auth_dir.expanduser()
        self._mem_lock = threading.Lock()

    @property
    def _vapid_pem_path(self) -> Path:
        return self.auth_dir / "vapid.pem"

    @property
    def _subs_path(self) -> Path:
        return self.auth_dir / "push_subscriptions.json"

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
