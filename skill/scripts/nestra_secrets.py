#!/usr/bin/env python3
"""Nestra v0.9.0 — Host-Local SecretProvider, Minimal Subprocess Env & Redaction Guard.

Zero-dependency (Python 3.9+ stdlib) secret containment layer:
- Plans store ONLY secret reference names (`^[A-Z][A-Z0-9_]{1,63}$`). Secret values
  NEVER enter Git, `approval.json`, `journal.jsonl`, API responses, or remote clients.
- Host-local backends: macOS Keychain (`security`), Linux Secret Service
  (`secret-tool`), 1Password CLI (`op`), and explicit `NESTRA_SECRET_<NAME>` env
  provider for CI/tests.
- Minimal subprocess environments strip unrelated host credentials before spawning
  workers or verification checks.
- Preferred secret delivery passes resolved secrets via an inheritable read-only
  pipe file descriptor (`NESTRA_SECRET_FD`) with optional explicit `env` fallback.
- Deterministic `RedactionGuard` scrubs active secret values (raw, base64, URL-
  encoded) and common credential patterns before logs, evidence, SSE, digest, or chat.
"""

from __future__ import annotations

import abc
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from contextlib import contextmanager
from typing import Any, Iterable, Iterator

SECRET_REF_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
REDACTED_PLACEHOLDER = "[REDACTED:SECRET]"

_SENSITIVE_ENV_KEY_RE = re.compile(
    r"(?:^|_)(?:SECRET|TOKEN|PASSWORD|PASSWD|API_KEY|APIKEY|PRIVATE_KEY|ACCESS_KEY|AUTH_KEY|CREDENTIAL|COOKIE|SESSION_KEY)(?:$|_)"
    r"|^(?:AWS_|OPENAI_|ANTHROPIC_|GEMINI_|GOOGLE_API|STRIPE_|GITHUB_TOKEN|GH_TOKEN|NPM_TOKEN|PYPI_TOKEN|CLOUDFLARE_|CF_API|SLACK_|DISCORD_|TELEGRAM_|DATABASE_URL|REDIS_URL)",
    re.IGNORECASE,
)

_SAFE_ENV_ALLOWLIST = frozenset(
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
        "PWD",
        "TZ",
        "SSH_AUTH_SOCK",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_RUNTIME_DIR",
        "PYTHONUTF8",
        "PYTHONDONTWRITEBYTECODE",
        "NODE_PATH",
    }
)

_PATTERN_SCRUBBERS: tuple[re.Pattern[str], ...] = (
    # Private key PEM blocks
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    # Nestra device bearer tokens
    re.compile(r"\bnst_[a-f0-9]{16}\.[A-Za-z0-9_-]{16,}\b"),
    # OpenAI / Stripe / GitHub / AWS / Slack / Bearer tokens
    re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"(?i)(Authorization\s*:\s*Bearer\s+)[^\s\"'`]+"),
)


def validate_secret_refs(refs: Iterable[Any]) -> list[str]:
    """Validate and deduplicate plan secret reference names (names ONLY, never values)."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in refs:
        if not isinstance(raw, str) or not SECRET_REF_RE.fullmatch(raw):
            raise ValueError(
                f"invalid secret reference {raw!r}: must match ^[A-Z][A-Z0-9_]{{1,63}}$ (reference name only, never a value)"
            )
        if raw not in seen:
            seen.add(raw)
            out.append(raw)
    return out


class SecretProvider(abc.ABC):
    """Host-local secret backend interface."""

    name: str

    @abc.abstractmethod
    def available(self) -> bool:
        """Return True if this host backend is usable."""

    @abc.abstractmethod
    def get_secret(self, ref: str) -> str | None:
        """Fetch a single secret value by validated reference name, or None if absent."""

    def set_secret(self, ref: str, value: str) -> None:
        raise NotImplementedError(f"{self.name} provider does not support setting secrets via CLI")

    def resolve_many(self, refs: Iterable[str]) -> dict[str, str]:
        valid = validate_secret_refs(refs)
        resolved: dict[str, str] = {}
        missing: list[str] = []
        for ref in valid:
            val = self.get_secret(ref)
            if val is None or val == "":
                missing.append(ref)
            else:
                resolved[ref] = val
        if missing:
            raise KeyError(f"missing host-local secret(s) in {self.name}: {', '.join(missing)}")
        return resolved


class EnvPrefixSecretProvider(SecretProvider):
    """Explicit opt-in env backend reading ONLY `NESTRA_SECRET_<REF>` (for CI & tests)."""

    name = "env"

    def __init__(self, environ: dict[str, str] | None = None, prefix: str = "NESTRA_SECRET_") -> None:
        self._env = os.environ if environ is None else environ
        self._prefix = prefix

    def available(self) -> bool:
        return True

    def get_secret(self, ref: str) -> str | None:
        validate_secret_refs([ref])
        return self._env.get(self._prefix + ref)


class KeychainSecretProvider(SecretProvider):
    """macOS Keychain backend using `/usr/bin/security`."""

    name = "keychain"

    def __init__(self, service: str = "nestra") -> None:
        self.service = service

    def available(self) -> bool:
        return sys.platform == "darwin" and bool(shutil.which("security"))

    def get_secret(self, ref: str) -> str | None:
        validate_secret_refs([ref])
        if not self.available():
            return None
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", self.service, "-a", ref, "-w"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.rstrip("\r\n")

    def set_secret(self, ref: str, value: str) -> None:
        validate_secret_refs([ref])
        if not self.available():
            raise RuntimeError("macOS Keychain `security` CLI is unavailable")
        if not value:
            raise ValueError("secret value must be non-empty")
        # Pass via stdin to `security -i` so the secret NEVER appears in process argv!
        script = f'add-generic-password -U -s "{self.service}" -a "{ref}" -w "{value.replace(chr(34), chr(92) + chr(34))}"\n'
        proc = subprocess.run(
            ["security", "-i"],
            input=script,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"failed to store secret in Keychain: {proc.stderr.strip()}")


class SecretServiceProvider(SecretProvider):
    """Linux Secret Service backend using `secret-tool`."""

    name = "secret-tool"

    def __init__(self, service: str = "nestra") -> None:
        self.service = service

    def available(self) -> bool:
        return sys.platform.startswith("linux") and bool(shutil.which("secret-tool"))

    def get_secret(self, ref: str) -> str | None:
        validate_secret_refs([ref])
        if not self.available():
            return None
        proc = subprocess.run(
            ["secret-tool", "lookup", "service", self.service, "key", ref],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.rstrip("\r\n")

    def set_secret(self, ref: str, value: str) -> None:
        validate_secret_refs([ref])
        if not self.available():
            raise RuntimeError("Linux `secret-tool` CLI is unavailable")
        proc = subprocess.run(
            ["secret-tool", "store", "--label", f"Nestra {ref}", "service", self.service, "key", ref],
            input=value,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"failed to store secret via secret-tool: {proc.stderr.strip()}")


class OnePasswordSecretProvider(SecretProvider):
    """Optional 1Password CLI backend (`op read op://<vault>/<ref>/credential`)."""

    name = "op"

    def __init__(self, vault: str = "Nestra") -> None:
        self.vault = vault

    def available(self) -> bool:
        return bool(shutil.which("op"))

    def get_secret(self, ref: str) -> str | None:
        validate_secret_refs([ref])
        if not self.available():
            return None
        proc = subprocess.run(
            ["op", "read", f"op://{self.vault}/{ref}/credential"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.rstrip("\r\n")


class ChainedSecretProvider(SecretProvider):
    """Tries an ordered list of host-local backends until one resolves the reference."""

    name = "auto"

    def __init__(self, providers: list[SecretProvider]) -> None:
        self.providers = providers

    def available(self) -> bool:
        return any(p.available() for p in self.providers)

    def get_secret(self, ref: str) -> str | None:
        validate_secret_refs([ref])
        for p in self.providers:
            if not p.available():
                continue
            val = p.get_secret(ref)
            if val is not None and val != "":
                return val
        return None

    def set_secret(self, ref: str, value: str) -> None:
        for p in self.providers:
            if p.available() and p.name in ("keychain", "secret-tool"):
                p.set_secret(ref, value)
                return
        raise RuntimeError("no writable OS secret store available (macOS Keychain or Linux secret-tool)")


def get_secret_provider(backend: str | None = None) -> SecretProvider:
    choice = (backend or os.environ.get("NESTRA_SECRET_BACKEND") or "auto").strip().lower()
    if choice == "env":
        return EnvPrefixSecretProvider()
    if choice == "keychain":
        return KeychainSecretProvider()
    if choice == "secret-tool":
        return SecretServiceProvider()
    if choice == "op":
        return OnePasswordSecretProvider()
    if choice == "auto":
        return ChainedSecretProvider(
            [
                EnvPrefixSecretProvider(),
                KeychainSecretProvider(),
                SecretServiceProvider(),
                OnePasswordSecretProvider(),
            ]
        )
    raise ValueError(f"unsupported NESTRA_SECRET_BACKEND: {choice!r}")


def build_minimal_subprocess_env(
    base_env: dict[str, str] | None = None,
    *,
    extra_allow_keys: Iterable[str] = (),
    overrides: dict[str, str] | None = None,
) -> dict[str, str]:
    """Construct a minimal subprocess environment stripping unrelated host credentials."""
    src = os.environ if base_env is None else base_env
    extra_allow = set(extra_allow_keys)
    out: dict[str, str] = {}
    for k, v in src.items():
        if k.startswith("NESTRA_SECRET_"):
            continue
        if k in _SAFE_ENV_ALLOWLIST or k in extra_allow or k.startswith(("NESTRA_", "GIT_", "CODEX_", "AGY_")):
            if _SENSITIVE_ENV_KEY_RE.search(k) and k not in extra_allow:
                continue
            out[k] = v
    if overrides:
        out.update(overrides)
    return out


@contextmanager
def secret_delivery_context(
    secrets_map: dict[str, str],
    *,
    mode: str = "fd",
) -> Iterator[tuple[dict[str, str], tuple[int, ...]]]:
    """Deliver resolved secrets to an authorized child process via read-only pipe FD (preferred) or env fallback.

    Yields `(extra_env, pass_fds)`. Closes all parent descriptors cleanly on exit.
    """
    if not secrets_map:
        yield {}, ()
        return
    clean_mode = (mode or "fd").strip().lower()
    if clean_mode == "env":
        yield dict(secrets_map), ()
        return
    if clean_mode != "fd":
        raise ValueError(f"unsupported secret delivery mode: {mode!r} (expected 'fd' or 'env')")

    payload = json.dumps(secrets_map, ensure_ascii=False).encode("utf-8")
    r_fd, w_fd = os.pipe()
    try:
        os.set_inheritable(r_fd, True)
        # Write payload in a non-blocking/bounded manner; for >64 KiB use temp unlinked file descriptor!
        if len(payload) <= 32768:
            os.write(w_fd, payload)
            os.close(w_fd)
            w_fd = -1
            yield {"NESTRA_SECRET_FD": str(r_fd), "NESTRA_SECRET_REFS": ",".join(sorted(secrets_map))}, (r_fd,)
        else:
            os.close(r_fd)
            os.close(w_fd)
            r_fd = w_fd = -1
            raise ValueError("resolved secret bundle exceeds 32 KiB safe pipe limit")
    finally:
        if w_fd >= 0:
            try:
                os.close(w_fd)
            except OSError:
                pass
        if r_fd >= 0:
            try:
                os.close(r_fd)
            except OSError:
                pass


class RedactionGuard:
    """Deterministic scrubber removing active secret values and known token shapes."""

    def __init__(self, secret_values: Iterable[str] = ()) -> None:
        variants: set[str] = set()
        for val in secret_values:
            if not isinstance(val, str):
                continue
            stripped = val.strip()
            if len(stripped) < 4:
                continue
            variants.add(stripped)
            variants.add(urllib.parse.quote(stripped, safe=""))
            b64 = base64.b64encode(stripped.encode("utf-8")).decode("ascii")
            if len(b64) >= 8:
                variants.add(b64)
        # Longest first prevents partial substring leaks when one secret embeds another.
        self._literals: tuple[str, ...] = tuple(sorted(variants, key=len, reverse=True))

    def scrub_text(self, text: str) -> str:
        if not text:
            return text
        out = text
        for lit in self._literals:
            if lit in out:
                out = out.replace(lit, REDACTED_PLACEHOLDER)
        for pat in _PATTERN_SCRUBBERS:
            if pat.groups:
                out = pat.sub(r"\1" + REDACTED_PLACEHOLDER, out)
            else:
                out = pat.sub(REDACTED_PLACEHOLDER, out)
        return out

    def scrub_obj(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.scrub_text(obj)
        if isinstance(obj, list):
            return [self.scrub_obj(x) for x in obj]
        if isinstance(obj, dict):
            return {k: self.scrub_obj(v) for k, v in obj.items()}
        return obj
