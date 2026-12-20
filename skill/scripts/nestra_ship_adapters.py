#!/usr/bin/env python3
"""Nestra v0.30 — Trusted Production Delivery Adapters (GitHub & Internal TestFlight).

Zero third-party dependencies (Python 3.9+ stdlib + trusted host executables).

Security invariants:
- NEVER executes mutable scripts or hooks from the target repository checkout.
- Resolves only trusted host executables outside the repository checkout.
- Scrubs secrets, private keys, JWTs, and auth headers from all logs and errors.
- Enforces exact-SHA PR checks, non-stale code review approvals, merge SHA guards,
  and commit-dereferenced tag checks.
- Enforces INTERNAL-ONLY TestFlight distribution via a prebuilt artifact whose
  cryptographic provenance attestation, SHA-256 digest, Info.plist metadata, and
  code signature all match the owner's normalized grant.
- Confirms exact build membership in an internal beta group (`isInternalGroup == true`)
  before reporting group delivery success.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

DEFAULT_GITHUB_API_BASE = "https://api.github.com"
DEFAULT_ASC_API_BASE = "https://api.appstoreconnect.apple.com"
DEFAULT_SHIP_CONFIG = Path.home() / ".nestra" / "ship.json"
DEFAULT_ASC_CONFIG = Path.home() / ".nestra" / "asc.json"

PROVENANCE_SCHEMA = "nestra.artifact_provenance.v1"

_OS_ROOT_SYMLINKS = frozenset({Path("/var"), Path("/tmp"), Path("/etc")})
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_KEY_ID_RE = re.compile(r"^[A-Za-z0-9]{4,32}$")
_ISSUER_ID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_TEAM_ID_RE = re.compile(r"^[A-Z0-9]{10}$")
_BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
_SAFE_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TERM",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TMPDIR",
        "TMP",
        "TEMP",
        "TZ",
        "SSH_AUTH_SOCK",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
    }
)
_SECRET_SCRUB_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(Authorization\s*:\s*Bearer\s+)[^\s\"'`]+"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
)


def scrub_secrets(text: str) -> str:
    """Remove credential patterns from diagnostic/error messages."""
    out = str(text or "")
    for pat in _SECRET_SCRUB_PATTERNS:
        if pat.groups:
            out = pat.sub(r"\1[REDACTED]", out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


def is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def reject_symlink_chain(path: Path, *, label: str = "path", stop_at: Path | None = None) -> None:
    """Reject symlinks on `path` and existing ancestors (ignoring macOS /var, /tmp, /etc)."""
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


def ensure_outside_checkout(path: Path, checkout_roots: list[Path], *, label: str) -> Path:
    """Resolve `path` and fail closed if it resides inside any repository checkout root."""
    resolved = path.expanduser().resolve()
    for root in checkout_roots:
        root_res = root.expanduser().resolve()
        if resolved == root_res or is_relative_to(resolved, root_res):
            raise ValueError(f"{label} must be outside repository checkout: {resolved}")
    return resolved


def read_regular_file_bytes(path: Path, *, label: str, max_bytes: int = 16 * 1024 * 1024) -> bytes:
    """Read a regular file safely with O_NOFOLLOW (rejecting symlinks, FIFOs, devices)."""
    expanded = path.expanduser()
    reject_symlink_chain(expanded, label=label)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    fd = os.open(str(expanded), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{label} must be a regular file: {expanded}")
        if st.st_size > max_bytes:
            raise ValueError(f"{label} exceeds maximum size ({max_bytes} bytes): {expanded}")
        with os.fdopen(fd, "rb") as fh:
            return fh.read(max_bytes + 1)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def sha256_file(path: Path, *, label: str = "file") -> str:
    """Compute SHA-256 of a regular file without following symlinks."""
    expanded = path.expanduser()
    reject_symlink_chain(expanded, label=label)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(expanded), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{label} must be a regular file: {expanded}")
        digest = hashlib.sha256()
        with os.fdopen(fd, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def resolve_trusted_executable(
    name_or_path: str,
    *,
    checkout_roots: list[Path] | None = None,
    allow_temp_dir: bool = False,
) -> Path:
    """Resolve a host executable and fail closed if it lies inside a repo or is world-writable."""
    raw = (name_or_path or "").strip()
    if not raw:
        raise ValueError("executable name or path must not be empty")
    if os.sep in raw or (os.altsep and os.altsep in raw):
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            raise ValueError(f"trusted executable path must be absolute: {raw}")
    else:
        found = shutil.which(raw)
        if not found:
            raise FileNotFoundError(f"trusted host executable not found on PATH: {raw}")
        candidate = Path(found)

    resolved = candidate.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError(f"trusted host executable does not exist: {candidate}")
    st = resolved.stat()
    if not (st.st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)):
        raise PermissionError(f"host executable is not executable: {resolved}")
    if st.st_mode & stat.S_IWOTH:
        raise PermissionError(f"refusing world-writable executable: {resolved}")
    if checkout_roots:
        ensure_outside_checkout(resolved, checkout_roots, label="trusted executable")
    if not allow_temp_dir:
        tmp_roots = {Path("/tmp").resolve(), Path("/var/tmp").resolve()}
        env_tmp = os.environ.get("TMPDIR", "").strip()
        if env_tmp:
            try:
                tmp_roots.add(Path(env_tmp).resolve())
            except OSError:
                pass
        for troot in tmp_roots:
            if is_relative_to(resolved, troot):
                raise PermissionError(f"refusing executable inside temporary directory: {resolved}")
    return resolved


def minimal_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build a minimal subprocess environment stripped of unrelated host secrets."""
    env = {k: v for k, v in os.environ.items() if k in _SAFE_ENV_KEYS}
    if extra:
        env.update(extra)
    return env


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not isinstance(segment, str) or not segment:
        raise ValueError("empty base64url segment")
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def _der_ecdsa_sig_to_p1363(der: bytes, size: int = 32) -> bytes:
    """Convert ASN.1 DER ECDSA signature to raw `r || s`."""
    if len(der) < 8 or der[0] != 0x30 or der[1] != len(der) - 2:
        raise ValueError("invalid DER ECDSA signature header")
    idx = 2
    raw = bytearray()
    for _ in range(2):
        if idx + 2 > len(der) or der[idx] != 2:
            raise ValueError("invalid DER INTEGER")
        length = der[idx + 1]
        idx += 2
        value = der[idx : idx + length]
        idx += length
        if not value or idx > len(der) or (value[0] & 0x80):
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


def _p1363_to_der_ecdsa(sig: bytes, size: int = 32) -> bytes:
    """Convert raw `r || s` ECDSA signature to ASN.1 DER."""
    if len(sig) != size * 2:
        raise ValueError(f"expected {size * 2}-byte P1363 signature, got {len(sig)}")

    def enc_int(scalar: bytes) -> bytes:
        stripped = scalar.lstrip(b"\x00") or b"\x00"
        if stripped[0] & 0x80:
            stripped = b"\x00" + stripped
        return bytes([0x02, len(stripped)]) + stripped

    r_der = enc_int(sig[:size])
    s_der = enc_int(sig[size:])
    body = r_der + s_der
    if len(body) >= 128:
        raise ValueError("unexpected DER length")
    return bytes([0x30, len(body)]) + body


def build_asc_jwt(
    key_path: Path,
    key_id: str,
    issuer_id: str,
    *,
    openssl_bin: Path | None = None,
    now: int | None = None,
    ttl_seconds: int = 1140,
) -> str:
    """Sign an App Store Connect API ES256 JWT (`aud=appstoreconnect-v1`, max 19 min TTL)."""
    path = Path(key_path).expanduser()
    reject_symlink_chain(path, label="ASC private key")
    if not path.is_file():
        raise FileNotFoundError(f"ASC private key not found: {path}")
    if not _KEY_ID_RE.fullmatch(key_id or ""):
        raise ValueError("invalid ASC key_id format")
    if not _ISSUER_ID_RE.fullmatch(issuer_id or ""):
        raise ValueError("invalid ASC issuer_id UUID format")

    openssl = str(openssl_bin or resolve_trusted_executable("openssl"))
    issued_at = int(time.time() if now is None else now)
    bounded_ttl = max(60, min(int(ttl_seconds), 1140))

    def encode(obj: dict[str, Any]) -> str:
        return _b64url_encode(json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    header = encode({"alg": "ES256", "kid": key_id, "typ": "JWT"})
    claims = encode(
        {
            "iss": issuer_id,
            "iat": issued_at,
            "exp": issued_at + bounded_ttl,
            "aud": "appstoreconnect-v1",
        }
    )
    signing_input = f"{header}.{claims}"

    try:
        out_flags = ["-param_enc", "explicit", "-outform", "DER"]
        params = subprocess.run(
            [openssl, "ec", "-in", str(path), "-passin", "pass:", "-param_out", *out_flags],
            capture_output=True,
            check=True,
            timeout=10,
            env=minimal_env(),
        ).stdout
        expected = subprocess.run(
            [openssl, "ecparam", "-name", "prime256v1", *out_flags],
            capture_output=True,
            check=True,
            timeout=10,
            env=minimal_env(),
        ).stdout
        if not params or params != expected:
            raise ValueError("ASC API key must be a P-256 (.p8) EC key")
        der_sig = subprocess.run(
            [openssl, "dgst", "-sha256", "-sign", str(path), "-passin", "pass:"],
            input=signing_input.encode("ascii"),
            capture_output=True,
            check=True,
            timeout=10,
            env=minimal_env(),
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("unable to sign App Store Connect JWT with OpenSSL and .p8 key") from exc

    return f"{signing_input}.{_b64url_encode(_der_ecdsa_sig_to_p1363(der_sig))}"


# ---------------------------------------------------------------------------
# Prebuilt Artifact Inspection & Cryptographic Provenance Attestation
# ---------------------------------------------------------------------------


def _canonical_provenance_bytes(payload: dict[str, Any]) -> bytes:
    unsigned = {k: v for k, v in payload.items() if k != "attestation"}
    return json.dumps(unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sign_artifact_provenance(
    *,
    artifact_path: Path,
    commit: str,
    tree_sha: str,
    bundle_id: str,
    team_id: str,
    version: str,
    build: str,
    key_path: Path,
    alg: str = "ES256",
    key_id: str = "host-builder",
    builder: str = "nestra-host-builder",
    build_params: dict[str, Any] | None = None,
    openssl_bin: Path | None = None,
) -> dict[str, Any]:
    """Create a cryptographically attested provenance record for a prebuilt `.ipa`."""
    if not _HEX40_RE.fullmatch(commit):
        raise ValueError("commit must be a 40-char lowercase hex SHA")
    if not _HEX40_RE.fullmatch(tree_sha):
        raise ValueError("tree_sha must be a 40-char lowercase hex SHA")
    if not _BUNDLE_ID_RE.fullmatch(bundle_id):
        raise ValueError(f"invalid bundle_id: {bundle_id!r}")
    if not _TEAM_ID_RE.fullmatch(team_id):
        raise ValueError(f"invalid team_id: {team_id!r}")

    artifact_sha256 = sha256_file(artifact_path, label="prebuilt artifact")
    record: dict[str, Any] = {
        "schema": PROVENANCE_SCHEMA,
        "commit": commit,
        "tree_sha": tree_sha,
        "artifact_sha256": artifact_sha256,
        "bundle_id": bundle_id,
        "team_id": team_id,
        "version": str(version),
        "build": str(build),
        "internal_only": True,
        "builder": builder,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "build_params": dict(build_params or {"configuration": "Release", "internal_only": True}),
    }
    canonical = _canonical_provenance_bytes(record)
    alg_upper = alg.upper()

    if alg_upper == "HMAC-SHA256":
        secret_key = read_regular_file_bytes(key_path, label="provenance signing key", max_bytes=65536).strip()
        if len(secret_key) < 16:
            raise ValueError("HMAC provenance key must be at least 16 bytes")
        sig = hmac.new(secret_key, canonical, hashlib.sha256).digest()
    elif alg_upper == "ES256":
        reject_symlink_chain(key_path, label="provenance signing key")
        openssl = str(openssl_bin or resolve_trusted_executable("openssl"))
        der_sig = subprocess.run(
            [openssl, "dgst", "-sha256", "-sign", str(key_path), "-passin", "pass:"],
            input=canonical,
            capture_output=True,
            check=True,
            timeout=10,
            env=minimal_env(),
        ).stdout
        sig = _der_ecdsa_sig_to_p1363(der_sig)
    else:
        raise ValueError(f"unsupported provenance attestation algorithm: {alg!r}")

    record["attestation"] = {
        "alg": alg_upper,
        "key_id": key_id,
        "sig": _b64url_encode(sig),
    }
    return record


def inspect_ipa_metadata(artifact_path: Path) -> dict[str, Any]:
    """Safely inspect `Payload/*.app/Info.plist` inside an `.ipa` without extracting untrusted paths."""
    expanded = artifact_path.expanduser()
    reject_symlink_chain(expanded, label="prebuilt artifact")
    if not expanded.is_file():
        raise FileNotFoundError(f"prebuilt artifact not found: {expanded}")
    try:
        zf = zipfile.ZipFile(expanded, "r")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"prebuilt artifact is not a valid IPA/ZIP archive: {expanded}") from exc

    with zf:
        plist_entries: list[str] = []
        for info in zf.infolist():
            name = info.filename
            if name.startswith("/") or name.startswith("\\") or ".." in Path(name).parts:
                raise ValueError(f"unsafe path entry in IPA archive: {name!r}")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise ValueError(f"refusing symlink entry in IPA archive: {name!r}")
            parts = Path(name).parts
            if len(parts) == 3 and parts[0] == "Payload" and parts[1].endswith(".app") and parts[2] == "Info.plist":
                plist_entries.append(name)

        if len(plist_entries) != 1:
            raise ValueError(
                f"IPA must contain exactly one Payload/*.app/Info.plist (found {len(plist_entries)})"
            )
        raw_plist = zf.read(plist_entries[0])

    try:
        plist_data = plistlib.loads(raw_plist)
    except Exception as exc:
        raise ValueError("failed to parse Info.plist inside IPA") from exc
    if not isinstance(plist_data, dict):
        raise ValueError("Info.plist inside IPA must be a dictionary")

    return {
        "app_dir": Path(plist_entries[0]).parent.as_posix(),
        "bundle_id": str(plist_data.get("CFBundleIdentifier") or ""),
        "version": str(plist_data.get("CFBundleShortVersionString") or ""),
        "build": str(plist_data.get("CFBundleVersion") or ""),
        "non_exempt_encryption": plist_data.get("ITSAppUsesNonExemptEncryption"),
    }


def verify_artifact_provenance(
    *,
    artifact_path: Path,
    expected_sha256: str,
    provenance_path: Path,
    checkout_roots: list[Path],
    expected_head: str,
    expected_effective_sha: str,
    expected_tree_sha: str | None,
    expected_bundle_id: str,
    expected_team_id: str,
    expected_version: str,
    expected_build: str,
    verify_key_path: Path,
    expected_alg: str | None = None,
    openssl_bin: Path | None = None,
) -> dict[str, Any]:
    """Fail-closed verification of prebuilt IPA digest, provenance signature, tree/commit parity, and Info.plist."""
    art_resolved = ensure_outside_checkout(artifact_path, checkout_roots, label="prebuilt artifact")
    prov_resolved = ensure_outside_checkout(provenance_path, checkout_roots, label="artifact provenance")
    key_resolved = ensure_outside_checkout(verify_key_path, checkout_roots, label="provenance verification key")

    reject_symlink_chain(artifact_path, label="prebuilt artifact")
    reject_symlink_chain(provenance_path, label="artifact provenance")
    reject_symlink_chain(verify_key_path, label="provenance verification key")

    actual_sha256 = sha256_file(art_resolved, label="prebuilt artifact")
    if expected_sha256 != "attested" and actual_sha256 != expected_sha256:
        raise ValueError(
            f"prebuilt artifact SHA-256 mismatch: expected {expected_sha256}, got {actual_sha256}"
        )

    raw_prov = read_regular_file_bytes(prov_resolved, label="artifact provenance", max_bytes=256 * 1024)
    try:
        prov = json.loads(raw_prov.decode("utf-8"))
    except Exception as exc:
        raise ValueError("artifact provenance is not valid UTF-8 JSON") from exc
    if not isinstance(prov, dict):
        raise ValueError("artifact provenance must be a JSON object")
    if prov.get("schema") != PROVENANCE_SCHEMA:
        raise ValueError(f"unsupported provenance schema: {prov.get('schema')!r}")

    att = prov.get("attestation")
    if not isinstance(att, dict):
        raise ValueError("artifact provenance missing attestation block")
    alg = str(att.get("alg") or "").upper()
    sig_b64 = att.get("sig")
    if not isinstance(sig_b64, str) or not sig_b64:
        raise ValueError("artifact provenance missing signature")
    if expected_alg and alg != expected_alg.upper():
        raise ValueError(f"provenance algorithm mismatch: expected {expected_alg.upper()}, got {alg}")

    canonical = _canonical_provenance_bytes(prov)
    sig_bytes = _b64url_decode(sig_b64)

    if alg == "HMAC-SHA256":
        secret_key = read_regular_file_bytes(key_resolved, label="provenance verification key", max_bytes=65536).strip()
        if len(secret_key) < 16:
            raise ValueError("HMAC provenance key must be at least 16 bytes")
        expected_sig = hmac.new(secret_key, canonical, hashlib.sha256).digest()
        if not hmac.compare_digest(sig_bytes, expected_sig):
            raise PermissionError("artifact provenance HMAC signature verification failed")
    elif alg == "ES256":
        openssl = str(openssl_bin or resolve_trusted_executable("openssl"))
        der_sig = _p1363_to_der_ecdsa(sig_bytes)
        with tempfile.NamedTemporaryFile(prefix="nestra-prov-sig-", suffix=".der", delete=False) as tf:
            tf.write(der_sig)
            sig_file = Path(tf.name)
        try:
            proc = subprocess.run(
                [openssl, "dgst", "-sha256", "-verify", str(key_resolved), "-signature", str(sig_file)],
                input=canonical,
                capture_output=True,
                timeout=10,
                env=minimal_env(),
            )
            if proc.returncode != 0:
                raise PermissionError("artifact provenance ES256 signature verification failed")
        finally:
            try:
                sig_file.unlink()
            except OSError:
                pass
    else:
        raise ValueError(f"unsupported provenance signature algorithm: {alg!r}")

    # Verify strict bindings in attested provenance
    if prov.get("artifact_sha256") != actual_sha256:
        raise ValueError("provenance artifact_sha256 does not match artifact file")
    if prov.get("internal_only") is not True:
        raise PermissionError("provenance must attest internal_only=true")
    if prov.get("bundle_id") != expected_bundle_id:
        raise ValueError(
            f"provenance bundle_id mismatch: expected {expected_bundle_id!r}, got {prov.get('bundle_id')!r}"
        )
    if prov.get("team_id") != expected_team_id:
        raise ValueError(
            f"provenance team_id mismatch: expected {expected_team_id!r}, got {prov.get('team_id')!r}"
        )
    if str(prov.get("version") or "") != str(expected_version):
        raise ValueError(
            f"provenance version mismatch: expected {expected_version!r}, got {prov.get('version')!r}"
        )
    if str(prov.get("build") or "") != str(expected_build):
        raise ValueError(
            f"provenance build mismatch: expected {expected_build!r}, got {prov.get('build')!r}"
        )

    prov_commit = str(prov.get("commit") or "")
    prov_tree = str(prov.get("tree_sha") or "")
    if not _HEX40_RE.fullmatch(prov_commit) or not _HEX40_RE.fullmatch(prov_tree):
        raise ValueError("provenance commit and tree_sha must be 40-char lowercase hex SHAs")

    commit_matches = prov_commit == expected_effective_sha
    post_merge_tree_matches = (
        prov_commit == expected_head
        and expected_tree_sha is not None
        and prov_tree == expected_tree_sha
    )
    if not (commit_matches or post_merge_tree_matches):
        raise ValueError(
            f"provenance commit/tree does not match verified delivery revision "
            f"(provenance commit={prov_commit}, tree={prov_tree}; expected effective={expected_effective_sha})"
        )
    if expected_tree_sha is not None and prov_tree != expected_tree_sha:
        raise ValueError(
            f"provenance tree_sha mismatch: expected {expected_tree_sha}, got {prov_tree}"
        )

    # Verify IPA Info.plist metadata matches grant & export compliance
    ipa_meta = inspect_ipa_metadata(art_resolved)
    if ipa_meta["bundle_id"] != expected_bundle_id:
        raise ValueError(
            f"IPA CFBundleIdentifier mismatch: expected {expected_bundle_id!r}, got {ipa_meta['bundle_id']!r}"
        )
    if ipa_meta["version"] != expected_version:
        raise ValueError(
            f"IPA CFBundleShortVersionString mismatch: expected {expected_version!r}, got {ipa_meta['version']!r}"
        )
    if ipa_meta["build"] != expected_build:
        raise ValueError(
            f"IPA CFBundleVersion mismatch: expected {expected_build!r}, got {ipa_meta['build']!r}"
        )
    if ipa_meta["non_exempt_encryption"] is not False:
        raise ValueError(
            f"IPA ITSAppUsesNonExemptEncryption must be false (got {ipa_meta['non_exempt_encryption']!r})"
        )

    return {
        "artifact_path": str(art_resolved),
        "artifact_sha256": actual_sha256,
        "provenance_path": str(prov_resolved),
        "commit": prov_commit,
        "tree_sha": prov_tree,
        "builder": str(prov.get("builder") or ""),
        "key_id": str(att.get("key_id") or ""),
        "alg": alg,
        "ipa": ipa_meta,
    }


# ---------------------------------------------------------------------------
# Delivery Adapter Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class DeliveryAdapter(Protocol):
    """Unified interface for GitHub and Internal TestFlight delivery operations."""

    # Git / GitHub
    def verify_remote_repo(self, repo: Path, remote: str, expected_repo_slug: str) -> None: ...
    def get_branch_state(self, repo_slug: str, branch: str) -> dict[str, Any]: ...
    def push_branch(self, repo: Path, remote: str, head: str, branch: str) -> dict[str, Any]: ...
    def find_pr(self, repo_slug: str, head_branch: str, target_branch: str) -> dict[str, Any] | None: ...
    def get_pr(self, repo_slug: str, pr_number: int) -> dict[str, Any]: ...
    def create_pr(
        self,
        repo_slug: str,
        head_branch: str,
        target_branch: str,
        title: str,
        body: str,
        head_sha: str,
    ) -> dict[str, Any]: ...
    def get_pr_checks(self, repo_slug: str, head_sha: str) -> list[dict[str, Any]]: ...
    def get_pr_reviews(self, repo_slug: str, pr_number: int, head_sha: str) -> dict[str, Any]: ...
    def merge_pr(
        self,
        repo_slug: str,
        pr_number: int,
        *,
        expected_head_sha: str,
        method: str,
    ) -> dict[str, Any]: ...
    def get_commit_tree_sha(self, repo_slug: str, commit_sha: str) -> str | None: ...
    def is_ancestor(self, repo_slug: str, sha: str, branch: str) -> bool: ...
    def get_tag_state(self, repo_slug: str, tag: str) -> dict[str, Any]: ...
    def push_tag(self, repo: Path, remote: str, sha: str, tag: str) -> dict[str, Any]: ...
    def get_release(self, repo_slug: str, tag: str, *, target_sha: str | None = None) -> dict[str, Any]: ...
    def create_release(self, repo_slug: str, tag: str, target_sha: str) -> dict[str, Any]: ...

    # Internal TestFlight
    def verify_testflight_artifact(
        self,
        *,
        artifact_path: Path,
        expected_sha256: str,
        provenance_path: Path,
        checkout_roots: list[Path],
        expected_head: str,
        expected_effective_sha: str,
        expected_tree_sha: str | None,
        expected_bundle_id: str,
        expected_team_id: str,
        expected_version: str,
        expected_build: str,
    ) -> dict[str, Any]: ...
    def get_testflight_build(self, bundle_id: str, version: str, build: str) -> dict[str, Any]: ...
    def upload_testflight(
        self,
        artifact_path: Path,
        *,
        bundle_id: str,
        team_id: str,
        version: str,
        build: str,
        internal_only: bool = True,
    ) -> dict[str, Any]: ...
    def get_testflight_group(self, bundle_id: str, group_name: str) -> dict[str, Any]: ...
    def is_build_in_group(
        self,
        bundle_id: str,
        group_id: str,
        build_id: str,
        version: str,
        build: str,
    ) -> bool: ...
    def assign_testflight_group(self, bundle_id: str, group_id: str, build_id: str) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# GitHub Production Adapter
# ---------------------------------------------------------------------------


def parse_github_repo_slug(remote_url: str) -> str | None:
    """Extract normalized `owner/repo` from HTTPS/SSH GitHub URLs, or None if unrecognized."""
    raw = (remote_url or "").strip()
    if not raw:
        return None
    # Strip trailing .git
    patterns = (
        r"^https://(?:[^/@]+@)?github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?$",
        r"^git@github\.com:([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?$",
        r"^ssh://git@github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?$",
    )
    for pat in patterns:
        m = re.fullmatch(pat, raw)
        if m:
            return m.group(1)
    return None


@dataclass
class GitHubAdapterConfig:
    git_bin: str = "git"
    gh_bin: str = "gh"
    api_base: str = DEFAULT_GITHUB_API_BASE
    token_provider: Callable[[], str] | None = None
    use_rest_api: bool = False
    timeout_s: float = 30.0
    allow_temp_executables: bool = False
    allowed_remote_slugs: dict[str, str] = field(default_factory=dict)


class GitHubProductionAdapter:
    """Production GitHub adapter backed by trusted `git` + `gh` executables (or direct REST API)."""

    def __init__(self, config: GitHubAdapterConfig | None = None, *, checkout_roots: list[Path] | None = None) -> None:
        self.config = config or GitHubAdapterConfig()
        self._checkout_roots = list(checkout_roots or [])

    def _git_exe(self, repo: Path | None = None) -> str:
        roots = list(self._checkout_roots)
        if repo is not None:
            roots.append(repo)
        return str(
            resolve_trusted_executable(
                self.config.git_bin,
                checkout_roots=roots,
                allow_temp_dir=self.config.allow_temp_executables,
            )
        )

    def _gh_exe(self) -> str:
        return str(
            resolve_trusted_executable(
                self.config.gh_bin,
                checkout_roots=self._checkout_roots,
                allow_temp_dir=self.config.allow_temp_executables,
            )
        )

    def _run_git(self, repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        git_exe = self._git_exe(repo)
        # Harden git invocation: never run repo hooks, fsmonitor, or ext protocol helpers.
        cmd = [
            git_exe,
            "-C",
            str(repo),
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "protocol.ext.allow=never",
            *args,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.config.timeout_s,
                env=minimal_env(),
            )
        except subprocess.SubprocessError as exc:
            raise RuntimeError(f"git command failed: {scrub_secrets(str(exc))}") from exc
        if check and proc.returncode != 0:
            raise RuntimeError(
                f"git {' '.join(args[:3])} failed (exit {proc.returncode}): {scrub_secrets(proc.stderr.strip())}"
            )
        return proc

    def _api(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        if self.config.use_rest_api or self.config.api_base.rstrip("/") != DEFAULT_GITHUB_API_BASE:
            return self._api_http(method, path, query=query, payload=payload)
        return self._api_gh(method, path, query=query, payload=payload)

    def _api_http(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        url = f"{self.config.api_base.rstrip('/')}{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.config.token_provider is not None:
            token = self.config.token_provider()
            if token:
                headers["Authorization"] = f"Bearer {token}"
        data: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                return resp.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace").strip()
            try:
                body = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                body = {"message": scrub_secrets(raw[:400])}
            return exc.code, body
        except urllib.error.URLError as exc:
            raise RuntimeError(f"GitHub API request failed: {scrub_secrets(str(exc))}") from exc

    def _api_gh(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        gh_exe = self._gh_exe()
        endpoint = path.lstrip("/")
        if query:
            endpoint += "?" + urllib.parse.urlencode(query)
        cmd = [
            gh_exe,
            "api",
            "-X",
            method.upper(),
            "-H",
            "Accept: application/vnd.github+json",
            "-H",
            "X-GitHub-Api-Version: 2022-11-28",
            "--include",
            endpoint,
        ]
        stdin_text: str | None = None
        if payload is not None:
            cmd.extend(["--input", "-"])
            stdin_text = json.dumps(payload, separators=(",", ":"))
        extra_env: dict[str, str] = {}
        if self.config.token_provider is not None:
            tok = self.config.token_provider()
            if tok:
                extra_env["GH_TOKEN"] = tok
        proc = subprocess.run(
            cmd,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=self.config.timeout_s,
            env=minimal_env(extra_env),
        )
        raw = proc.stdout or ""
        status_code = 200 if proc.returncode == 0 else 500
        body_text = raw
        if raw.startswith("HTTP/"):
            sep = "\r\n\r\n" if "\r\n\r\n" in raw else "\n\n"
            if sep in raw:
                hdr_block, body_text = raw.split(sep, 1)
                first_line = hdr_block.splitlines()[0]
                parts = first_line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    status_code = int(parts[1])
        body_text = body_text.strip()
        if not body_text:
            if proc.returncode != 0 and status_code == 200:
                status_code = 500
            return status_code, {"message": scrub_secrets(proc.stderr.strip())} if proc.returncode != 0 else {}
        try:
            return status_code, json.loads(body_text)
        except json.JSONDecodeError:
            return status_code, {"raw": scrub_secrets(body_text[:400])}

    def verify_remote_repo(self, repo: Path, remote: str, expected_repo_slug: str) -> None:
        proc = self._run_git(repo, "remote", "get-url", remote)
        remote_url = proc.stdout.strip()
        # Allow explicit local bare remote mappings in offline tests if configured
        if remote_url in self.config.allowed_remote_slugs:
            actual_slug = self.config.allowed_remote_slugs[remote_url]
        else:
            actual_slug = parse_github_repo_slug(remote_url)
        if not actual_slug or actual_slug.lower() != expected_repo_slug.lower():
            raise PermissionError(
                f"git remote '{remote}' URL does not match approved repo '{expected_repo_slug}' "
                f"(resolved: {actual_slug!r})"
            )

    def get_branch_state(self, repo_slug: str, branch: str) -> dict[str, Any]:
        enc_branch = urllib.parse.quote(branch, safe="/")
        code, body = self._api("GET", f"/repos/{repo_slug}/git/ref/heads/{enc_branch}")
        if code == 404:
            return {"exists": False, "sha": None, "url": None}
        if code != 200 or not isinstance(body, dict):
            raise RuntimeError(f"GitHub get_branch_state failed (HTTP {code}): {scrub_secrets(str(body))}")
        sha = str((body.get("object") or {}).get("sha") or "") or None
        return {
            "exists": True,
            "sha": sha,
            "url": f"https://github.com/{repo_slug}/tree/{branch}",
        }

    def push_branch(self, repo: Path, remote: str, head: str, branch: str) -> dict[str, Any]:
        # Strictly non-force push of exact commit SHA to approved branch ref.
        self._run_git(repo, "push", "--no-verify", remote, f"{head}:refs/heads/{branch}")
        return {"pushed": True, "sha": head, "branch": branch}

    def find_pr(self, repo_slug: str, head_branch: str, target_branch: str) -> dict[str, Any] | None:
        owner = repo_slug.split("/", 1)[0]
        code, body = self._api(
            "GET",
            f"/repos/{repo_slug}/pulls",
            query={"state": "all", "head": f"{owner}:{head_branch}", "base": target_branch, "per_page": "10"},
        )
        if code != 200 or not isinstance(body, list):
            raise RuntimeError(f"GitHub find_pr failed (HTTP {code}): {scrub_secrets(str(body))}")
        if not body:
            return None
        # Prefer open PR, otherwise most recent merged PR.
        open_pr = next((p for p in body if isinstance(p, dict) and p.get("state") == "open"), None)
        merged_pr = next((p for p in body if isinstance(p, dict) and p.get("merged_at")), None)
        chosen = open_pr or merged_pr or body[0]
        return self._normalize_pr(chosen)

    def get_pr(self, repo_slug: str, pr_number: int) -> dict[str, Any]:
        code, body = self._api("GET", f"/repos/{repo_slug}/pulls/{int(pr_number)}")
        if code != 200 or not isinstance(body, dict):
            raise RuntimeError(f"GitHub get_pr failed (HTTP {code}): {scrub_secrets(str(body))}")
        return self._normalize_pr(body)

    def _normalize_pr(self, pr: dict[str, Any]) -> dict[str, Any]:
        merged = bool(pr.get("merged") or pr.get("merged_at"))
        state = "merged" if merged else str(pr.get("state") or "unknown").lower()
        return {
            "number": int(pr["number"]),
            "state": state,
            "head_sha": str((pr.get("head") or {}).get("sha") or ""),
            "head_branch": str((pr.get("head") or {}).get("ref") or ""),
            "base_branch": str((pr.get("base") or {}).get("ref") or ""),
            "merge_commit_sha": str(pr.get("merge_commit_sha") or "") or None,
            "mergeable": pr.get("mergeable"),
            "url": str(pr.get("html_url") or "") or None,
        }

    def create_pr(
        self,
        repo_slug: str,
        head_branch: str,
        target_branch: str,
        title: str,
        body: str,
        head_sha: str,
    ) -> dict[str, Any]:
        code, resp = self._api(
            "POST",
            f"/repos/{repo_slug}/pulls",
            payload={"title": title, "body": body, "head": head_branch, "base": target_branch},
        )
        if code not in (200, 201) or not isinstance(resp, dict):
            raise RuntimeError(f"GitHub create_pr failed (HTTP {code}): {scrub_secrets(str(resp))}")
        return self._normalize_pr(resp)

    def get_pr_checks(self, repo_slug: str, head_sha: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        # 1) Check runs for exact SHA
        code_cr, body_cr = self._api(
            "GET",
            f"/repos/{repo_slug}/commits/{head_sha}/check-runs",
            query={"per_page": "100"},
        )
        if code_cr != 200 or not isinstance(body_cr, dict):
            raise RuntimeError(f"GitHub check-runs failed (HTTP {code_cr}): {scrub_secrets(str(body_cr))}")
        for run in body_cr.get("check_runs") or []:
            if not isinstance(run, dict):
                continue
            run_sha = str(run.get("head_sha") or "")
            status = str(run.get("status") or "").lower()
            conclusion = str(run.get("conclusion") or "").lower()
            if status != "completed":
                norm = "pending"
            elif conclusion in ("success", "neutral", "skipped"):
                norm = "passed"
            else:
                norm = "failed"
            results.append(
                {
                    "name": str(run.get("name") or ""),
                    "sha": run_sha,
                    "status": norm,
                    "conclusion": conclusion or status,
                    "url": str(run.get("html_url") or "") or None,
                }
            )

        # 2) Combined commit statuses for exact SHA
        code_st, body_st = self._api("GET", f"/repos/{repo_slug}/commits/{head_sha}/status")
        if code_st != 200 or not isinstance(body_st, dict):
            raise RuntimeError(f"GitHub commit status failed (HTTP {code_st}): {scrub_secrets(str(body_st))}")
        status_sha = str(body_st.get("sha") or "")
        for st in body_st.get("statuses") or []:
            if not isinstance(st, dict):
                continue
            raw_state = str(st.get("state") or "").lower()
            if raw_state == "success":
                norm = "passed"
            elif raw_state == "pending":
                norm = "pending"
            else:
                norm = "failed"
            results.append(
                {
                    "name": str(st.get("context") or ""),
                    "sha": status_sha,
                    "status": norm,
                    "conclusion": raw_state,
                    "url": str(st.get("target_url") or "") or None,
                }
            )
        return results

    def get_pr_reviews(self, repo_slug: str, pr_number: int, head_sha: str) -> dict[str, Any]:
        code, body = self._api(
            "GET",
            f"/repos/{repo_slug}/pulls/{int(pr_number)}/reviews",
            query={"per_page": "100"},
        )
        if code != 200 or not isinstance(body, list):
            raise RuntimeError(f"GitHub PR reviews failed (HTTP {code}): {scrub_secrets(str(body))}")

        # Keep latest decisive review state per reviewer.
        latest_by_user: dict[str, tuple[str, str]] = {}
        for rev in body:
            if not isinstance(rev, dict):
                continue
            state = str(rev.get("state") or "").upper()
            if state not in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
                continue
            user = str((rev.get("user") or {}).get("login") or "").lower()
            if not user:
                continue
            commit_id = str(rev.get("commit_id") or "")
            latest_by_user[user] = (state, commit_id)

        approvals_exact_sha = 0
        changes_requested = 0
        stale_approvals = 0
        for state, commit_id in latest_by_user.values():
            if state == "CHANGES_REQUESTED":
                changes_requested += 1
            elif state == "APPROVED":
                if commit_id == head_sha:
                    approvals_exact_sha += 1
                else:
                    stale_approvals += 1

        # Query unresolved review threads via GraphQL (fail closed if unavailable!).
        owner, name = repo_slug.split("/", 1)
        gql_query = (
            "query($owner:String!,$name:String!,$num:Int!){"
            "repository(owner:$owner,name:$name){"
            "pullRequest(number:$num){"
            "reviewThreads(first:100){nodes{isResolved isOutdated}}"
            "}}}"
        )
        code_gql, body_gql = self._api(
            "POST",
            "/graphql",
            payload={"query": gql_query, "variables": {"owner": owner, "name": name, "num": int(pr_number)}},
        )
        if code_gql != 200 or not isinstance(body_gql, dict) or body_gql.get("errors"):
            raise RuntimeError(
                f"GitHub GraphQL reviewThreads check failed (HTTP {code_gql}): {scrub_secrets(str(body_gql))}"
            )
        nodes = (
            (((body_gql.get("data") or {}).get("repository") or {}).get("pullRequest") or {})
            .get("reviewThreads", {})
            .get("nodes")
            or []
        )
        unresolved_threads = sum(
            1 for n in nodes if isinstance(n, dict) and not n.get("isResolved") and not n.get("isOutdated")
        )

        return {
            "approvals": approvals_exact_sha,
            "stale_approvals": stale_approvals,
            "changes_requested": changes_requested,
            "unresolved_threads": unresolved_threads,
        }

    def merge_pr(
        self,
        repo_slug: str,
        pr_number: int,
        *,
        expected_head_sha: str,
        method: str,
    ) -> dict[str, Any]:
        code, body = self._api(
            "PUT",
            f"/repos/{repo_slug}/pulls/{int(pr_number)}/merge",
            payload={"sha": expected_head_sha, "merge_method": method},
        )
        if code != 200 or not isinstance(body, dict) or not body.get("merged"):
            raise RuntimeError(f"GitHub merge_pr failed (HTTP {code}): {scrub_secrets(str(body))}")
        return {
            "merged": True,
            "merge_commit_sha": str(body.get("sha") or "") or None,
        }

    def get_commit_tree_sha(self, repo_slug: str, commit_sha: str) -> str | None:
        code, body = self._api("GET", f"/repos/{repo_slug}/git/commits/{commit_sha}")
        if code == 404:
            return None
        if code != 200 or not isinstance(body, dict):
            raise RuntimeError(f"GitHub get_commit_tree_sha failed (HTTP {code}): {scrub_secrets(str(body))}")
        tree_sha = str((body.get("tree") or {}).get("sha") or "")
        return tree_sha if _HEX40_RE.fullmatch(tree_sha) else None

    def is_ancestor(self, repo_slug: str, sha: str, branch: str) -> bool:
        enc_branch = urllib.parse.quote(branch, safe="")
        code, body = self._api("GET", f"/repos/{repo_slug}/compare/{sha}...{enc_branch}")
        if code != 200 or not isinstance(body, dict):
            return False
        return str(body.get("status") or "").lower() in ("ahead", "identical")

    def get_tag_state(self, repo_slug: str, tag: str) -> dict[str, Any]:
        enc_tag = urllib.parse.quote(tag, safe="")
        code, body = self._api("GET", f"/repos/{repo_slug}/git/ref/tags/{enc_tag}")
        if code == 404:
            return {"exists": False, "sha": None, "url": None}
        if code != 200 or not isinstance(body, dict):
            raise RuntimeError(f"GitHub get_tag_state failed (HTTP {code}): {scrub_secrets(str(body))}")
        obj = body.get("object") or {}
        obj_type = str(obj.get("type") or "")
        obj_sha = str(obj.get("sha") or "")
        commit_sha = obj_sha
        if obj_type == "tag" and obj_sha:
            # Dereference annotated tag to actual commit SHA.
            t_code, t_body = self._api("GET", f"/repos/{repo_slug}/git/tags/{obj_sha}")
            if t_code != 200 or not isinstance(t_body, dict):
                raise RuntimeError(f"GitHub dereference tag failed (HTTP {t_code}): {scrub_secrets(str(t_body))}")
            commit_sha = str((t_body.get("object") or {}).get("sha") or "")
        return {
            "exists": True,
            "sha": commit_sha or None,
            "url": f"https://github.com/{repo_slug}/releases/tag/{tag}",
        }

    def push_tag(self, repo: Path, remote: str, sha: str, tag: str) -> dict[str, Any]:
        # Resolve approved repo slug from verified remote and create tag ref atomically via GitHub API
        # (works for both local commits and GitHub-created merge/squash commits; never force-overwrites).
        proc = self._run_git(repo, "remote", "get-url", remote)
        remote_url = proc.stdout.strip()
        repo_slug = self.config.allowed_remote_slugs.get(remote_url) or parse_github_repo_slug(remote_url)
        if not repo_slug:
            raise PermissionError(f"unable to resolve approved GitHub repo slug for remote '{remote}'")
        code, body = self._api(
            "POST",
            f"/repos/{repo_slug}/git/refs",
            payload={"ref": f"refs/tags/{tag}", "sha": sha},
        )
        if code not in (200, 201):
            raise RuntimeError(f"GitHub create tag ref failed (HTTP {code}): {scrub_secrets(str(body))}")
        return {"pushed": True, "sha": sha, "tag": tag}

    def get_release(self, repo_slug: str, tag: str, *, target_sha: str | None = None) -> dict[str, Any]:
        enc_tag = urllib.parse.quote(tag, safe="")
        code, body = self._api("GET", f"/repos/{repo_slug}/releases/tags/{enc_tag}")
        if code == 200 and isinstance(body, dict):
            return {
                "exists": True,
                "draft": bool(body.get("draft")),
                "prerelease": bool(body.get("prerelease")),
                "target_sha": None,
                "url": str(body.get("html_url") or "") or None,
                "workflow_status": "completed",
            }
        if code != 404:
            raise RuntimeError(f"GitHub get_release failed (HTTP {code}): {scrub_secrets(str(body))}")

        # Check workflow runs for target_sha if provided so we never race an active release workflow.
        wf_status: str | None = None
        if target_sha:
            r_code, r_body = self._api(
                "GET",
                f"/repos/{repo_slug}/actions/runs",
                query={"head_sha": target_sha, "event": "push", "per_page": "20"},
            )
            if r_code == 200 and isinstance(r_body, dict):
                runs = [r for r in (r_body.get("workflow_runs") or []) if isinstance(r, dict)]
                rel_runs = [
                    r for r in runs
                    if "release" in str(r.get("path") or "").lower()
                    or "release" in str(r.get("name") or "").lower()
                ]
                if rel_runs:
                    latest = rel_runs[0]
                    st = str(latest.get("status") or "").lower()
                    conc = str(latest.get("conclusion") or "").lower()
                    if st in ("queued", "in_progress", "waiting", "requested"):
                        wf_status = "in_progress"
                    elif st == "completed" and conc not in ("success", ""):
                        wf_status = "failed"
                    elif st == "completed":
                        wf_status = "completed"

        return {
            "exists": False,
            "draft": False,
            "prerelease": False,
            "target_sha": None,
            "url": None,
            "workflow_status": wf_status,
        }

    def create_release(self, repo_slug: str, tag: str, target_sha: str) -> dict[str, Any]:
        code, body = self._api(
            "POST",
            f"/repos/{repo_slug}/releases",
            payload={
                "tag_name": tag,
                "target_commitish": target_sha,
                "name": f"Release {tag}",
                "generate_release_notes": True,
                "draft": False,
                "prerelease": False,
            },
        )
        if code not in (200, 201) or not isinstance(body, dict):
            raise RuntimeError(f"GitHub create_release failed (HTTP {code}): {scrub_secrets(str(body))}")
        return {
            "exists": True,
            "draft": bool(body.get("draft")),
            "url": str(body.get("html_url") or "") or None,
        }


# ---------------------------------------------------------------------------
# Internal TestFlight Production Adapter
# ---------------------------------------------------------------------------


@dataclass
class TestFlightAdapterConfig:
    key_path: Path
    key_id: str
    issuer_id: str
    provenance_key_path: Path | None = None
    provenance_alg: str = "ES256"
    api_base: str = DEFAULT_ASC_API_BASE
    xcrun_bin: str = "xcrun"
    codesign_bin: str = "codesign"
    openssl_bin: str = "openssl"
    timeout_s: float = 30.0
    upload_timeout_s: float = 600.0
    allow_temp_executables: bool = False


class TestFlightProductionAdapter:
    """Production internal-only TestFlight adapter using trusted host tools + ASC REST API."""

    def __init__(self, config: TestFlightAdapterConfig, *, checkout_roots: list[Path] | None = None) -> None:
        self.config = config
        self._checkout_roots = list(checkout_roots or [])
        self._jwt_token: str = ""
        self._jwt_expires_at: float = 0.0
        self._app_id_cache: dict[str, str] = {}

    def _exe(self, name: str) -> Path:
        return resolve_trusted_executable(
            name,
            checkout_roots=self._checkout_roots,
            allow_temp_dir=self.config.allow_temp_executables,
        )

    def _bearer(self) -> str:
        now = time.time()
        if not self._jwt_token or now >= self._jwt_expires_at - 120:
            ensure_outside_checkout(self.config.key_path, self._checkout_roots, label="ASC private key")
            openssl = self._exe(self.config.openssl_bin)
            self._jwt_token = build_asc_jwt(
                self.config.key_path,
                self.config.key_id,
                self.config.issuer_id,
                openssl_bin=openssl,
                now=int(now),
            )
            self._jwt_expires_at = now + 1140
        return self._jwt_token

    def _asc_request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        url = f"{self.config.api_base.rstrip('/')}{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {
            "Authorization": f"Bearer {self._bearer()}",
            "Accept": "application/json",
        }
        data: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                parsed = json.loads(raw) if raw else {}
                return resp.status, (parsed if isinstance(parsed, dict) else {"data": parsed})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace").strip()
            try:
                parsed = json.loads(raw) if raw else {}
                body = parsed if isinstance(parsed, dict) else {"raw": scrub_secrets(raw[:400])}
            except json.JSONDecodeError:
                body = {"raw": scrub_secrets(raw[:400])}
            return exc.code, body
        except urllib.error.URLError as exc:
            raise RuntimeError(f"App Store Connect request failed: {scrub_secrets(str(exc))}") from exc

    def _resolve_app_id(self, bundle_id: str) -> str:
        if bundle_id in self._app_id_cache:
            return self._app_id_cache[bundle_id]
        code, body = self._asc_request("GET", "/v1/apps", query={"filter[bundleId]": bundle_id, "limit": "5"})
        if code != 200:
            raise RuntimeError(f"ASC GET /v1/apps failed (HTTP {code}): {scrub_secrets(str(body))}")
        apps = body.get("data") or []
        match = next(
            (a for a in apps if isinstance(a, dict) and (a.get("attributes") or {}).get("bundleId") == bundle_id),
            None,
        )
        if not match:
            raise RuntimeError(f"App not found in App Store Connect for bundleId '{bundle_id}'")
        app_id = str(match["id"])
        self._app_id_cache[bundle_id] = app_id
        return app_id

    def verify_testflight_artifact(
        self,
        *,
        artifact_path: Path,
        expected_sha256: str,
        provenance_path: Path,
        checkout_roots: list[Path],
        expected_head: str,
        expected_effective_sha: str,
        expected_tree_sha: str | None,
        expected_bundle_id: str,
        expected_team_id: str,
        expected_version: str,
        expected_build: str,
    ) -> dict[str, Any]:
        if self.config.provenance_key_path is None:
            raise PermissionError("provenance_key_path must be configured on the host to verify TestFlight artifacts")
        openssl = self._exe(self.config.openssl_bin) if self.config.provenance_alg.upper() == "ES256" else None
        verified = verify_artifact_provenance(
            artifact_path=artifact_path,
            expected_sha256=expected_sha256,
            provenance_path=provenance_path,
            checkout_roots=checkout_roots,
            expected_head=expected_head,
            expected_effective_sha=expected_effective_sha,
            expected_tree_sha=expected_tree_sha,
            expected_bundle_id=expected_bundle_id,
            expected_team_id=expected_team_id,
            expected_version=expected_version,
            expected_build=expected_build,
            verify_key_path=self.config.provenance_key_path,
            expected_alg=self.config.provenance_alg,
            openssl_bin=openssl,
        )
        # Also verify code signature of the packaged .app using trusted `codesign`.
        codesign = str(self._exe(self.config.codesign_bin))
        app_rel = verified["ipa"]["app_dir"]
        with tempfile.TemporaryDirectory(prefix="nestra-ipa-verify-") as tmp_dir:
            os.chmod(tmp_dir, 0o700)
            tmp_root = Path(tmp_dir)
            with zipfile.ZipFile(verified["artifact_path"], "r") as zf:
                for info in zf.infolist():
                    if info.filename.startswith("/") or ".." in Path(info.filename).parts:
                        raise ValueError(f"unsafe zip member: {info.filename}")
                zf.extractall(tmp_root)
            app_bundle = tmp_root / app_rel
            if not app_bundle.is_dir():
                raise ValueError(f"extracted app bundle missing: {app_rel}")
            v_proc = subprocess.run(
                [codesign, "--verify", "--deep", "--strict", "--verbose=2", str(app_bundle)],
                capture_output=True,
                text=True,
                timeout=self.config.timeout_s,
                env=minimal_env(),
            )
            if v_proc.returncode != 0:
                raise PermissionError(
                    f"codesign --verify failed on prebuilt IPA: {scrub_secrets(v_proc.stderr.strip())}"
                )
            d_proc = subprocess.run(
                [codesign, "-dvv", str(app_bundle)],
                capture_output=True,
                text=True,
                timeout=self.config.timeout_s,
                env=minimal_env(),
            )
            if d_proc.returncode != 0:
                raise PermissionError(
                    f"codesign -dvv failed on prebuilt IPA: {scrub_secrets(d_proc.stderr.strip())}"
                )
            lines = (d_proc.stdout + "\n" + d_proc.stderr).splitlines()
            if f"TeamIdentifier={expected_team_id}" not in lines:
                raise PermissionError("prebuilt IPA TeamIdentifier does not match grant team_id")
            if f"Identifier={expected_bundle_id}" not in lines:
                raise PermissionError("prebuilt IPA Identifier does not match grant bundle_id")
        verified["codesign_verified"] = True
        return verified

    def get_testflight_build(self, bundle_id: str, version: str, build: str) -> dict[str, Any]:
        app_id = self._resolve_app_id(bundle_id)
        code, body = self._asc_request(
            "GET",
            "/v1/builds",
            query={
                "filter[app]": app_id,
                "filter[preReleaseVersion.version]": str(version),
                "filter[version]": str(build),
                "limit": "5",
            },
        )
        if code != 200:
            raise RuntimeError(f"ASC GET /v1/builds failed (HTTP {code}): {scrub_secrets(str(body))}")
        builds = body.get("data") or []
        if not builds or not isinstance(builds[0], dict):
            return {"exists": False, "build_id": None, "processing_state": "NOT_FOUND", "url": None}
        b_obj = builds[0]
        build_id = str(b_obj["id"])
        pstate = str((b_obj.get("attributes") or {}).get("processingState") or "UNKNOWN").upper()
        url = f"https://appstoreconnect.apple.com/apps/{app_id}/testflight/ios/{build_id}"
        return {"exists": True, "build_id": build_id, "processing_state": pstate, "url": url}

    def upload_testflight(
        self,
        artifact_path: Path,
        *,
        bundle_id: str,
        team_id: str,
        version: str,
        build: str,
        internal_only: bool = True,
    ) -> dict[str, Any]:
        if internal_only is not True:
            raise PermissionError("Only internal TestFlight upload is permitted")
        ensure_outside_checkout(artifact_path, self._checkout_roots, label="prebuilt artifact")
        ensure_outside_checkout(self.config.key_path, self._checkout_roots, label="ASC private key")
        reject_symlink_chain(artifact_path, label="prebuilt artifact")
        reject_symlink_chain(self.config.key_path, label="ASC private key")

        xcrun = str(self._exe(self.config.xcrun_bin))
        # Stage a private key directory for altool (`AuthKey_<key_id>.p8`) and clean up on exit.
        with tempfile.TemporaryDirectory(prefix="nestra-asc-keys-") as key_dir:
            os.chmod(key_dir, 0o700)
            staged_key = Path(key_dir) / f"AuthKey_{self.config.key_id}.p8"
            key_bytes = read_regular_file_bytes(self.config.key_path, label="ASC private key", max_bytes=65536)
            fd = os.open(str(staged_key), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(key_bytes)
            cmd = [
                xcrun,
                "altool",
                "--upload-app",
                "--type",
                "ios",
                "--file",
                str(artifact_path),
                "--apiKey",
                self.config.key_id,
                "--apiIssuer",
                self.config.issuer_id,
                "--output-format",
                "json",
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.config.upload_timeout_s,
                env=minimal_env({"API_PRIVATE_KEYS_DIR": key_dir}),
            )
        if proc.returncode != 0:
            raise RuntimeError(
                f"TestFlight upload failed (exit {proc.returncode}): {scrub_secrets((proc.stderr or proc.stdout).strip())}"
            )
        return {"uploaded": True, "bundle_id": bundle_id, "version": version, "build": build}

    def get_testflight_group(self, bundle_id: str, group_name: str) -> dict[str, Any]:
        app_id = self._resolve_app_id(bundle_id)
        code, body = self._asc_request("GET", f"/v1/apps/{app_id}/betaGroups", query={"limit": "200"})
        if code != 200:
            raise RuntimeError(f"ASC GET betaGroups failed (HTTP {code}): {scrub_secrets(str(body))}")
        groups = body.get("data") or []
        match = next(
            (g for g in groups if isinstance(g, dict) and (g.get("attributes") or {}).get("name") == group_name),
            None,
        )
        if not match:
            return {"exists": False, "group_id": None, "name": group_name, "is_internal": False, "url": None}
        group_id = str(match["id"])
        is_internal = (match.get("attributes") or {}).get("isInternalGroup") is True
        return {
            "exists": True,
            "group_id": group_id,
            "name": group_name,
            "is_internal": is_internal,
            "url": f"https://appstoreconnect.apple.com/apps/{app_id}/testflight/groups/{group_id}",
        }

    def is_build_in_group(
        self,
        bundle_id: str,
        group_id: str,
        build_id: str,
        version: str,
        build: str,
    ) -> bool:
        app_id = self._resolve_app_id(bundle_id)
        code, body = self._asc_request(
            "GET",
            "/v1/builds",
            query={
                "filter[app]": app_id,
                "filter[betaGroups]": group_id,
                "filter[version]": str(build),
                "filter[preReleaseVersion.version]": str(version),
                "limit": "5",
            },
        )
        if code != 200:
            raise RuntimeError(f"ASC group membership check failed (HTTP {code}): {scrub_secrets(str(body))}")
        return any(
            isinstance(item, dict) and str(item.get("id") or "") == str(build_id)
            for item in (body.get("data") or [])
        )

    def assign_testflight_group(self, bundle_id: str, group_id: str, build_id: str) -> dict[str, Any]:
        # Re-verify group is internal right before mutating (defense in depth).
        app_id = self._resolve_app_id(bundle_id)
        g_code, g_body = self._asc_request("GET", f"/v1/betaGroups/{group_id}")
        if g_code == 200 and isinstance(g_body.get("data"), dict):
            if (g_body["data"].get("attributes") or {}).get("isInternalGroup") is not True:
                raise PermissionError("Refusing to assign build to non-internal TestFlight group")

        code, body = self._asc_request(
            "POST",
            f"/v1/betaGroups/{group_id}/relationships/builds",
            payload={"data": [{"type": "builds", "id": build_id}]},
        )
        if code in (200, 201, 204):
            return {"status": "assigned", "http_status": code, "url": f"https://appstoreconnect.apple.com/apps/{app_id}/testflight/groups/{group_id}"}
        if code == 409:
            return {"status": "conflict", "http_status": code, "url": f"https://appstoreconnect.apple.com/apps/{app_id}/testflight/groups/{group_id}"}
        errors = body.get("errors") if isinstance(body, dict) else None
        if (
            code == 404
            and isinstance(errors, list)
            and any(
                isinstance(err, dict)
                and err.get("code") == "NOT_FOUND"
                and f"'builds' with id '{build_id}'" in str(err.get("detail") or "")
                for err in errors
            )
        ):
            return {"status": "replication_lag", "http_status": code}
        raise RuntimeError(f"ASC internal group assignment failed (HTTP {code}): {scrub_secrets(str(body))}")


# ---------------------------------------------------------------------------
# Composite Adapter & Host Config Loader
# ---------------------------------------------------------------------------


class CompositeDeliveryAdapter:
    """Combines GitHub and TestFlight adapters, failing closed if a requested channel is unconfigured."""

    def __init__(
        self,
        *,
        github: GitHubProductionAdapter | None = None,
        testflight: TestFlightProductionAdapter | None = None,
    ) -> None:
        self._gh = github
        self._tf = testflight

    def _require_gh(self) -> GitHubProductionAdapter:
        if self._gh is None:
            raise RuntimeError("GitHub production adapter is not configured on this host")
        return self._gh

    def _require_tf(self) -> TestFlightProductionAdapter:
        if self._tf is None:
            raise RuntimeError("TestFlight production adapter is not configured on this host")
        return self._tf

    # GitHub delegation
    def verify_remote_repo(self, repo: Path, remote: str, expected_repo_slug: str) -> None:
        self._require_gh().verify_remote_repo(repo, remote, expected_repo_slug)

    def get_branch_state(self, repo_slug: str, branch: str) -> dict[str, Any]:
        return self._require_gh().get_branch_state(repo_slug, branch)

    def push_branch(self, repo: Path, remote: str, head: str, branch: str) -> dict[str, Any]:
        return self._require_gh().push_branch(repo, remote, head, branch)

    def find_pr(self, repo_slug: str, head_branch: str, target_branch: str) -> dict[str, Any] | None:
        return self._require_gh().find_pr(repo_slug, head_branch, target_branch)

    def get_pr(self, repo_slug: str, pr_number: int) -> dict[str, Any]:
        return self._require_gh().get_pr(repo_slug, pr_number)

    def create_pr(
        self, repo_slug: str, head_branch: str, target_branch: str, title: str, body: str, head_sha: str
    ) -> dict[str, Any]:
        return self._require_gh().create_pr(repo_slug, head_branch, target_branch, title, body, head_sha)

    def get_pr_checks(self, repo_slug: str, head_sha: str) -> list[dict[str, Any]]:
        return self._require_gh().get_pr_checks(repo_slug, head_sha)

    def get_pr_reviews(self, repo_slug: str, pr_number: int, head_sha: str) -> dict[str, Any]:
        return self._require_gh().get_pr_reviews(repo_slug, pr_number, head_sha)

    def merge_pr(self, repo_slug: str, pr_number: int, *, expected_head_sha: str, method: str) -> dict[str, Any]:
        return self._require_gh().merge_pr(repo_slug, pr_number, expected_head_sha=expected_head_sha, method=method)

    def get_commit_tree_sha(self, repo_slug: str, commit_sha: str) -> str | None:
        return self._require_gh().get_commit_tree_sha(repo_slug, commit_sha)

    def is_ancestor(self, repo_slug: str, sha: str, branch: str) -> bool:
        return self._require_gh().is_ancestor(repo_slug, sha, branch)

    def get_tag_state(self, repo_slug: str, tag: str) -> dict[str, Any]:
        return self._require_gh().get_tag_state(repo_slug, tag)

    def push_tag(self, repo: Path, remote: str, sha: str, tag: str) -> dict[str, Any]:
        return self._require_gh().push_tag(repo, remote, sha, tag)

    def get_release(self, repo_slug: str, tag: str, *, target_sha: str | None = None) -> dict[str, Any]:
        return self._require_gh().get_release(repo_slug, tag, target_sha=target_sha)

    def create_release(self, repo_slug: str, tag: str, target_sha: str) -> dict[str, Any]:
        return self._require_gh().create_release(repo_slug, tag, target_sha)

    # TestFlight delegation
    def verify_testflight_artifact(self, **kwargs: Any) -> dict[str, Any]:
        return self._require_tf().verify_testflight_artifact(**kwargs)

    def get_testflight_build(self, bundle_id: str, version: str, build: str) -> dict[str, Any]:
        return self._require_tf().get_testflight_build(bundle_id, version, build)

    def upload_testflight(
        self,
        artifact_path: Path,
        *,
        bundle_id: str,
        team_id: str,
        version: str,
        build: str,
        internal_only: bool = True,
    ) -> dict[str, Any]:
        return self._require_tf().upload_testflight(
            artifact_path,
            bundle_id=bundle_id,
            team_id=team_id,
            version=version,
            build=build,
            internal_only=internal_only,
        )

    def get_testflight_group(self, bundle_id: str, group_name: str) -> dict[str, Any]:
        return self._require_tf().get_testflight_group(bundle_id, group_name)

    def is_build_in_group(
        self, bundle_id: str, group_id: str, build_id: str, version: str, build: str
    ) -> bool:
        return self._require_tf().is_build_in_group(bundle_id, group_id, build_id, version, build)

    def assign_testflight_group(self, bundle_id: str, group_id: str, build_id: str) -> dict[str, Any]:
        return self._require_tf().assign_testflight_group(bundle_id, group_id, build_id)


def load_host_adapter(
    *,
    config_path: Path | None = None,
    checkout_roots: list[Path] | None = None,
    need_github: bool = False,
    need_testflight: bool = False,
    need_testflight_upload: bool = False,
) -> CompositeDeliveryAdapter:
    """Load trusted host-local delivery adapter config (never from inside the repo checkout)."""
    roots = list(checkout_roots or [])
    env_cfg = os.environ.get("NESTRA_SHIP_CONFIG", "").strip()
    cfg_path = config_path or (Path(env_cfg).expanduser() if env_cfg else DEFAULT_SHIP_CONFIG)
    raw_cfg: dict[str, Any] = {}
    if cfg_path.exists():
        ensure_outside_checkout(cfg_path, roots, label="ship host config")
        raw_bytes = read_regular_file_bytes(cfg_path, label="ship host config", max_bytes=256 * 1024)
        parsed = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("ship host config must be a JSON object")
        raw_cfg = parsed

    gh_adapter: GitHubProductionAdapter | None = None
    if need_github or isinstance(raw_cfg.get("github"), dict):
        gh_raw = raw_cfg.get("github") if isinstance(raw_cfg.get("github"), dict) else {}
        gh_adapter = GitHubProductionAdapter(
            GitHubAdapterConfig(
                git_bin=str(gh_raw.get("git_bin") or "git"),
                gh_bin=str(gh_raw.get("gh_bin") or "gh"),
                api_base=str(gh_raw.get("api_base") or DEFAULT_GITHUB_API_BASE),
                timeout_s=float(gh_raw.get("timeout_s") or 30.0),
            ),
            checkout_roots=roots,
        )

    tf_adapter: TestFlightProductionAdapter | None = None
    if need_testflight:
        tf_raw = raw_cfg.get("testflight") if isinstance(raw_cfg.get("testflight"), dict) else {}
        asc_raw: dict[str, Any] = {}
        asc_cfg_path = Path(str(tf_raw.get("asc_config") or DEFAULT_ASC_CONFIG)).expanduser()
        if asc_cfg_path.exists():
            ensure_outside_checkout(asc_cfg_path, roots, label="ASC config")
            asc_parsed = json.loads(read_regular_file_bytes(asc_cfg_path, label="ASC config").decode("utf-8"))
            if isinstance(asc_parsed, dict):
                asc_raw = asc_parsed

        key_path_str = str(tf_raw.get("key_path") or asc_raw.get("key_path") or "").strip()
        key_id = str(tf_raw.get("key_id") or asc_raw.get("key_id") or "").strip()
        issuer_id = str(tf_raw.get("issuer_id") or asc_raw.get("issuer_id") or "").strip()
        prov_key_str = str(tf_raw.get("provenance_key_path") or "").strip()
        if not (key_path_str and key_id and issuer_id):
            raise ValueError(
                "TestFlight production adapter requires host-configured key_path, key_id, and issuer_id "
                "in ~/.nestra/ship.json (and/or ~/.nestra/asc.json)"
            )
        if need_testflight_upload and not prov_key_str:
            raise ValueError(
                "TestFlight upload requires host-configured provenance_key_path in ~/.nestra/ship.json"
            )
        tf_adapter = TestFlightProductionAdapter(
            TestFlightAdapterConfig(
                key_path=Path(key_path_str).expanduser(),
                key_id=key_id,
                issuer_id=issuer_id,
                provenance_key_path=(Path(prov_key_str).expanduser() if prov_key_str else None),
                provenance_alg=str(tf_raw.get("provenance_alg") or "ES256"),
                api_base=str(tf_raw.get("api_base") or DEFAULT_ASC_API_BASE),
                xcrun_bin=str(tf_raw.get("xcrun_bin") or "xcrun"),
                codesign_bin=str(tf_raw.get("codesign_bin") or "codesign"),
                openssl_bin=str(tf_raw.get("openssl_bin") or "openssl"),
                timeout_s=float(tf_raw.get("timeout_s") or 30.0),
                upload_timeout_s=float(tf_raw.get("upload_timeout_s") or 600.0),
            ),
            checkout_roots=roots,
        )

    return CompositeDeliveryAdapter(github=gh_adapter, testflight=tf_adapter)
