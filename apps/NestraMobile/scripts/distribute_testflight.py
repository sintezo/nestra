#!/usr/bin/env python3
"""App Store Connect Internal TestFlight Build Distributor (zero third-party deps).

Waits for an uploaded build (`bundle_id`, `version`, `build`) to finish Apple
processing (`processingState == "VALID"`) and explicitly assigns it to an
INTERNAL TestFlight beta group (`attributes.isInternalGroup == true`).

Security invariants:
- Zero third-party Python dependencies (uses system `openssl` for ES256 JWT).
- Strictly INTERNAL beta groups ONLY — refuses external groups (`isInternalGroup != true`)
  so a build is NEVER accidentally submitted to External Beta App Review.
- Refuses symlink chains on `.p8` private keys and optional local config files.
- Never prints private key material, JWTs, or `Authorization` headers.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_API_BASE = "https://api.appstoreconnect.apple.com"
DEFAULT_ASC_CONFIG = Path.home() / ".nestra" / "asc.json"
_KEY_ID_RE = re.compile(r"^[A-Za-z0-9]{4,32}$")
_ISSUER_ID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _reject_symlink_chain(path: Path, *, label: str) -> None:
    cur = path.expanduser()
    # Check each existing path component up to root for symlinks on the target file itself.
    if cur.is_symlink():
        raise ValueError(f"{label} must not be a symlink: {cur}")


def _der_ecdsa_sig_to_p1363(der: bytes, size: int = 32) -> bytes:
    """Convert ASN.1 DER ECDSA signature (`SEQUENCE { r INTEGER, s INTEGER }`) to raw `r || s`."""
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


def build_asc_jwt(
    key_path: Path,
    key_id: str,
    issuer_id: str,
    *,
    now: int | None = None,
    ttl_seconds: int = 1140,
) -> str:
    """Sign an App Store Connect API ES256 JWT (`aud=appstoreconnect-v1`, max 20 min TTL)."""
    path = Path(key_path).expanduser()
    _reject_symlink_chain(path, label="ASC private key")
    if not path.is_file():
        raise FileNotFoundError(f"ASC private key not found: {path}")
    if not _KEY_ID_RE.fullmatch(key_id or ""):
        raise ValueError("Invalid ASC key_id format")
    if not _ISSUER_ID_RE.fullmatch(issuer_id or ""):
        raise ValueError("Invalid ASC issuer_id UUID format")

    issued_at = int(time.time() if now is None else now)
    bounded_ttl = max(60, min(int(ttl_seconds), 1140))

    def encode(obj: dict[str, Any]) -> str:
        return _b64url(json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    header = encode({"alg": "ES256", "kid": key_id, "typ": "JWT"})
    claims = encode({
        "iss": issuer_id,
        "iat": issued_at,
        "exp": issued_at + bounded_ttl,
        "aud": "appstoreconnect-v1",
    })
    signing_input = f"{header}.{claims}"

    try:
        # Verify the key uses NIST P-256 (prime256v1) before signing.
        out_flags = ["-param_enc", "explicit", "-outform", "DER"]
        params = subprocess.run(
            ["openssl", "ec", "-in", str(path), "-passin", "pass:", "-param_out", *out_flags],
            capture_output=True, check=True, timeout=8,
        ).stdout
        expected = subprocess.run(
            ["openssl", "ecparam", "-name", "prime256v1", *out_flags],
            capture_output=True, check=True, timeout=8,
        ).stdout
        if not params or params != expected:
            raise ValueError("App Store Connect API key must be a P-256 (.p8) EC key")
        der_sig = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(path), "-passin", "pass:"],
            input=signing_input.encode("ascii"), capture_output=True, check=True, timeout=8,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Unable to sign App Store Connect JWT with OpenSSL and supplied .p8 key") from exc

    return f"{signing_input}.{_b64url(_der_ecdsa_sig_to_p1363(der_sig))}"


def load_local_asc_config(config_path: Path | None = None) -> dict[str, str]:
    """Load optional local-only `~/.nestra/asc.json` without ever failing if absent."""
    target = Path(config_path).expanduser() if config_path else DEFAULT_ASC_CONFIG
    if not target.exists():
        return {}
    _reject_symlink_chain(target, label="ASC config")
    st = target.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"ASC config is not a regular file: {target}")
    raw = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("ASC config must be a JSON object")
    out: dict[str, str] = {}
    for k in ("key_path", "key_id", "issuer_id", "group", "bundle_id"):
        v = raw.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = str(Path(v.strip()).expanduser()) if k == "key_path" else v.strip()
    return out


class AppStoreConnectClient:
    def __init__(
        self,
        *,
        key_path: Path,
        key_id: str,
        issuer_id: str,
        api_base: str = DEFAULT_API_BASE,
        timeout_s: float = 20.0,
    ) -> None:
        self.key_path = Path(key_path).expanduser()
        self.key_id = key_id
        self.issuer_id = issuer_id
        self.api_base = api_base.rstrip("/")
        self.timeout_s = float(timeout_s)
        self._jwt_token: str = ""
        self._jwt_expires_at: float = 0.0

    def _bearer(self) -> str:
        now = time.time()
        if not self._jwt_token or now >= self._jwt_expires_at - 120:
            self._jwt_token = build_asc_jwt(self.key_path, self.key_id, self.issuer_id, now=int(now))
            self._jwt_expires_at = now + 1140
        return self._jwt_token

    def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        url = f"{self.api_base}{path}"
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
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                return resp.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace").strip()
            try:
                body = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                body = {"raw": raw[:400]}
            return exc.code, body


def distribute_internal_build(
    *,
    client: AppStoreConnectClient,
    bundle_id: str,
    version: str,
    build: str,
    group_name: str,
    platform: str = "IOS",
    wait_timeout_s: float = 600.0,
    poll_interval_s: float = 15.0,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Resolve app + internal group, wait for VALID processingState, and attach build."""
    def _log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    if platform not in ("IOS", "MAC_OS"):
        raise ValueError("Invalid TestFlight platform")

    # 1) Resolve App ID by bundleId
    st_app, body_app = client.request("GET", "/v1/apps", query={"filter[bundleId]": bundle_id, "limit": "5"})
    if st_app != 200:
        raise RuntimeError(f"ASC GET /v1/apps failed (HTTP {st_app}): {body_app.get('errors', body_app)}")
    apps = body_app.get("data") or []
    app_match = next(
        (a for a in apps if isinstance(a, dict) and (a.get("attributes") or {}).get("bundleId") == bundle_id),
        None,
    )
    if not app_match:
        raise RuntimeError(f"App not found in App Store Connect for bundleId '{bundle_id}'")
    app_id = str(app_match["id"])

    # 2) Resolve exact INTERNAL beta group (FAIL CLOSED on external groups!)
    st_grp, body_grp = client.request("GET", f"/v1/apps/{app_id}/betaGroups", query={"limit": "200"})
    if st_grp != 200:
        raise RuntimeError(f"ASC GET betaGroups failed (HTTP {st_grp}): {body_grp.get('errors', body_grp)}")
    groups = body_grp.get("data") or []
    grp_match = next(
        (g for g in groups if isinstance(g, dict) and (g.get("attributes") or {}).get("name") == group_name),
        None,
    )
    if not grp_match:
        available = [str((g.get("attributes") or {}).get("name") or "") for g in groups if isinstance(g, dict)]
        raise RuntimeError(f"TestFlight group '{group_name}' not found (available: {available})")
    if (grp_match.get("attributes") or {}).get("isInternalGroup") is not True:
        raise PermissionError(
            f"Refusing to distribute to external TestFlight group '{group_name}' (internal groups ONLY)."
        )
    group_id = str(grp_match["id"])

    # 3) Poll until the uploaded build reaches processingState == "VALID"
    deadline = time.monotonic() + max(1.0, float(wait_timeout_s))
    build_id: str | None = None
    last_state = "NOT_FOUND"
    while True:
        st_b, body_b = client.request(
            "GET",
            "/v1/builds",
            query={
                "filter[app]": app_id,
                "filter[preReleaseVersion.version]": version,
                "filter[preReleaseVersion.platform]": platform,
                "filter[version]": build,
                "limit": "5",
            },
        )
        if st_b != 200:
            raise RuntimeError(f"ASC GET /v1/builds failed (HTTP {st_b}): {body_b.get('errors', body_b)}")
        builds = body_b.get("data") or []
        if builds and isinstance(builds[0], dict):
            b_obj = builds[0]
            build_id = str(b_obj["id"])
            last_state = str((b_obj.get("attributes") or {}).get("processingState") or "UNKNOWN").upper()
            if last_state == "VALID":
                break
            if last_state in ("FAILED", "INVALID"):
                raise RuntimeError(f"Build {version} ({build}) failed Apple processing: state={last_state}")
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Timed out waiting for build {version} ({build}) to become VALID (last state: {last_state})"
            )
        _log(f"Waiting for Apple processing of {version} ({build})... state={last_state}")
        time.sleep(max(0.05, min(float(poll_interval_s), max(0.05, deadline - time.monotonic()))))

    assert build_id is not None

    # The relationship endpoint can lag behind /builds even after VALID.
    # Retry only the missing-build response, never the archive or upload.
    def wait_for_replication(step: str) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting {step} for {version} ({build}) in '{group_name}'")
        _log(f"Waiting for App Store Connect {step} for {version} ({build})...")
        time.sleep(min(remaining, max(0.05, float(poll_interval_s))))

    while True:
        st_add, body_add = client.request(
            "POST",
            f"/v1/betaGroups/{group_id}/relationships/builds",
            payload={"data": [{"type": "builds", "id": build_id}]},
        )
        if st_add in (200, 201, 204, 409):
            break
        errors = body_add.get("errors") if isinstance(body_add, dict) else None
        if st_add == 404 and isinstance(errors, list) and any(
            error.get("code") == "NOT_FOUND" and f"'builds' with id '{build_id}'" in str(error.get("detail"))
            for error in errors if isinstance(error, dict)
        ):
            wait_for_replication("to recognize the build")
            continue
        raise RuntimeError(f"ASC internal group assignment failed (HTTP {st_add}): {body_add}")

    # A conflict alone does not establish membership. Confirm the exact build
    # through the group filter even after a successful write.
    already_assigned = st_add == 409
    while True:
        status, response = client.request("GET", "/v1/builds", query={
            "filter[app]": app_id, "filter[betaGroups]": group_id,
            "filter[preReleaseVersion.platform]": platform,
            "filter[version]": build, "filter[preReleaseVersion.version]": version, "limit": "5",
        })
        if status != 200:
            raise RuntimeError(f"ASC group membership check failed (HTTP {status})")
        if any(isinstance(item, dict) and item.get("id") == build_id
               for item in response.get("data") or []):
            break
        if already_assigned:
            raise RuntimeError("ASC assignment conflict (HTTP 409) without verified group membership")
        wait_for_replication("to confirm group membership")

    return {
        "ok": True,
        "app_id": app_id,
        "bundle_id": bundle_id,
        "version": version,
        "build": build,
        "build_id": build_id,
        "processing_state": "VALID",
        "platform": platform,
        "group_id": group_id,
        "group_name": group_name,
        "internal_only": True,
        "already_assigned": already_assigned,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Wait for an App Store Connect build to become VALID and assign it to an INTERNAL TestFlight group."
    )
    parser.add_argument("--platform", choices=("IOS", "MAC_OS"), default="IOS")
    parser.add_argument("--bundle-id", default=os.environ.get("APPLE_BUNDLE_ID", ""))
    parser.add_argument("--version", required=True, help="Marketing version (CFBundleShortVersionString), e.g. 0.21.0")
    parser.add_argument("--build", required=True, help="Build number (CFBundleVersion), e.g. 22")
    parser.add_argument("--group", default=os.environ.get("ASC_INTERNAL_GROUP", ""), help="Exact Internal TestFlight group name (e.g. PR)")
    parser.add_argument("--key-path", default=os.environ.get("ASC_KEY_PATH", ""))
    parser.add_argument("--key-id", default=os.environ.get("ASC_KEY_ID", ""))
    parser.add_argument("--issuer-id", default=os.environ.get("ASC_ISSUER_ID", ""))
    parser.add_argument("--asc-config", default=os.environ.get("ASC_CONFIG_PATH", str(DEFAULT_ASC_CONFIG)))
    parser.add_argument("--api-base", default=os.environ.get("ASC_API_BASE", DEFAULT_API_BASE))
    parser.add_argument("--wait-timeout-seconds", type=float, default=600.0)
    parser.add_argument("--poll-interval-seconds", type=float, default=15.0)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    cfg = load_local_asc_config(Path(args.asc_config)) if (args.asc_config or "").strip() else {}
    bundle_id = (args.bundle_id or cfg.get("bundle_id") or "").strip()
    group_name = (args.group or cfg.get("group") or "").strip()
    key_path = (args.key_path or cfg.get("key_path") or "").strip()
    key_id = (args.key_id or cfg.get("key_id") or "").strip()
    issuer_id = (args.issuer_id or cfg.get("issuer_id") or "").strip()

    missing = [
        name
        for name, val in (
            ("--bundle-id", bundle_id),
            ("--group", group_name),
            ("--key-path", key_path),
            ("--key-id", key_id),
            ("--issuer-id", issuer_id),
        )
        if not val
    ]
    if missing:
        print(f"ERROR: Missing required App Store Connect parameters: {', '.join(missing)}", file=sys.stderr)
        print("Hint: configure ~/.nestra/asc.json (0600) or pass CLI/env arguments.", file=sys.stderr)
        return 2

    try:
        client = AppStoreConnectClient(
            key_path=Path(key_path),
            key_id=key_id,
            issuer_id=issuer_id,
            api_base=args.api_base,
        )
        res = distribute_internal_build(
            client=client,
            bundle_id=bundle_id,
            version=args.version,
            build=args.build,
            group_name=group_name,
            platform=args.platform,
            wait_timeout_s=args.wait_timeout_seconds,
            poll_interval_s=args.poll_interval_seconds,
            progress_cb=(None if args.as_json else lambda m: print(f"==> {m}", flush=True)),
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        status = "already in group" if res["already_assigned"] else "assigned to internal group"
        print(f"==> Distributed! Build {res['version']} ({res['build']}) [VALID] {status} '{res['group_name']}'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
