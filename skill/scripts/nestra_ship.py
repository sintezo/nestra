#!/usr/bin/env python3
"""Nestra v0.30 — Trusted Delivery Engine (GitHub & Internal TestFlight).

Zero third-party dependencies (Python 3.9+ stdlib).

Public API:
- `validate_grant(grant: dict) -> dict`
  Validates and returns the exact normalized owner delivery mandate.
  `{}` represents local-only completion (zero external mutations).
- `advance(state: Path, repo: Path, head: str, grant: dict, *, recheck: Callable[[], Any], adapter=None) -> dict`
  Advances one non-blocking delivery step using durable operation intent +
  reconciliation. Never repeats uncertain mutations. Returns:
  `{"status": "completed"|"waiting"|"blocked", "next_action": str, "delivery": [{"action": str, "status": str, "url": str|None}]}`.
- `snapshot(state: Path) -> dict | None`
  Strictly read-only inspection of persisted delivery state. Never creates or
  mutates files or directories.

Security invariants:
- `state` MUST be a trusted directory outside the repository checkout (and git
  working tree / `.git` dir), with zero symlink traversal.
- Caller enforces verified candidate & owner authority before `advance()`, and
  `recheck()` is called at entry and immediately before every external mutation.
- Never executes mutable scripts or hooks from `repo` with release credentials.
- Enforces exact-SHA PR checks, exact-SHA code review approvals, merge SHA and
  tree parity, implicit release-workflow tag permission, internal-only
  TestFlight via trusted prebuilt artifact with attested provenance, and
  verified internal beta group membership.
"""

from __future__ import annotations

import argparse
import copy
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from nestra_ship_adapters import (  # noqa: E402
    DeliveryAdapter,
    ensure_outside_checkout,
    is_relative_to,
    load_host_adapter,
    minimal_env,
    read_regular_file_bytes,
    reject_symlink_chain,
    resolve_trusted_executable,
    scrub_secrets,
    sign_artifact_provenance,
)

STATE_SCHEMA = "nestra.ship.state.v1"
STATE_FILENAME = "delivery_state.json"
JOURNAL_FILENAME = "delivery_journal.jsonl"
LOCK_FILENAME = ".delivery.lock"

ACTION_ORDER: tuple[str, ...] = (
    "push_branch",
    "open_pr",
    "merge_pr",
    "push_tag",
    "github_release",
    "testflight_upload",
    "testflight_group",
)
ALL_ACTIONS = frozenset(ACTION_ORDER)
GITHUB_ACTIONS = frozenset({"push_branch", "open_pr", "merge_pr", "push_tag", "github_release"})
TESTFLIGHT_ACTIONS = frozenset({"testflight_upload", "testflight_group"})

ALLOWED_GRANT_FIELDS = frozenset(
    {
        "repo",
        "remote",
        "target_branch",
        "head_branch",
        "actions",
        "checks",
        "require_review",
        "min_approvals",
        "merge_method",
        "pr_title",
        "pr_body",
        "tag",
        "version",
        "build",
        "bundle_id",
        "team_id",
        "group",
        "internal_only",
        "artifact",
        "grant_id",
    }
)
ALLOWED_ARTIFACT_FIELDS = frozenset({"path", "sha256", "provenance_path"})
ALLOWED_MERGE_METHODS = frozenset({"merge", "squash", "rebase"})

_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_REMOTE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_STABLE_TAG_RE = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_VERSION_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:\.(0|[1-9][0-9]*))?$")
_BUILD_RE = re.compile(r"^[1-9][0-9]*$")
_BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
_TEAM_ID_RE = re.compile(r"^[A-Z0-9]{10}$")
_GRANT_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_FORBIDDEN_REF_CHARS_RE = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")
_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{16,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_safe_ref(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    ref = value.strip()
    if not ref or len(ref) > 200:
        raise ValueError(f"{field_name} must be a non-empty ref name (<= 200 chars)")
    if (
        ref.startswith("-")
        or ref.startswith("/")
        or ref.endswith("/")
        or ref.startswith(".")
        or ref.endswith(".")
        or ref.endswith(".lock")
        or ".." in ref
        or "//" in ref
        or "@{" in ref
        or "/." in ref
        or _FORBIDDEN_REF_CHARS_RE.search(ref)
    ):
        raise ValueError(f"invalid git ref name for {field_name}: {ref!r}")
    return ref


def _reject_embedded_secrets(obj: Any, *, path: str = "grant") -> None:
    if isinstance(obj, str):
        for pat in _SECRET_VALUE_PATTERNS:
            if pat.search(obj):
                raise ValueError(f"{path} must not contain secret values or tokens")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _reject_embedded_secrets(v, path=f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _reject_embedded_secrets(item, path=f"{path}[{idx}]")


def _is_bool(val: Any) -> bool:
    return isinstance(val, bool)


def validate_grant(grant: dict[str, Any]) -> dict[str, Any]:
    """Validate and return the exact normalized owner delivery mandate.

    - `{}` represents local-only completion (zero external mutations).
    - Non-empty grants must explicitly enumerate allowed fields and actions.
    - Fails closed on unknown fields, missing required fields, implicit tag->release
      workflows, external TestFlight requests, or embedded secrets.
    """
    if not isinstance(grant, dict):
        raise ValueError("grant must be a dict")
    if len(grant) == 0:
        return {}

    unknown = sorted(set(grant.keys()) - ALLOWED_GRANT_FIELDS)
    if unknown:
        raise ValueError(f"unsupported grant field(s): {', '.join(unknown)}")

    _reject_embedded_secrets(grant)

    raw_actions = grant.get("actions")
    if not isinstance(raw_actions, list) or not raw_actions:
        raise ValueError("external grant must specify a non-empty 'actions' list")
    seen_actions: set[str] = set()
    for item in raw_actions:
        if not isinstance(item, str) or item not in ALL_ACTIONS:
            raise ValueError(f"unsupported delivery action: {item!r} (allowed: {', '.join(ACTION_ORDER)})")
        if item in seen_actions:
            raise ValueError(f"duplicate delivery action: {item!r}")
        seen_actions.add(item)
    actions = [a for a in ACTION_ORDER if a in seen_actions]
    action_set = set(actions)

    # Explicit action prerequisite checks (no implicit permission escalation).
    if "open_pr" in action_set and "push_branch" not in action_set:
        raise ValueError("'open_pr' requires explicit 'push_branch' permission in actions")
    if "merge_pr" in action_set and "open_pr" not in action_set:
        raise ValueError("'merge_pr' requires explicit 'open_pr' permission in actions")

    has_gh = bool(action_set & GITHUB_ACTIONS)
    has_tf = bool(action_set & TESTFLIGHT_ACTIONS)
    normalized: dict[str, Any] = {"actions": actions}

    if "grant_id" in grant and grant["grant_id"] is not None:
        gid = grant["grant_id"]
        if not isinstance(gid, str) or not _GRANT_ID_RE.fullmatch(gid.strip()):
            raise ValueError("grant_id must match ^[A-Za-z0-9._:-]{1,128}$")
        normalized["grant_id"] = gid.strip()

    # --- GitHub fields ---
    if has_gh or "repo" in grant:
        repo = grant.get("repo")
        if not isinstance(repo, str) or not _REPO_SLUG_RE.fullmatch(repo.strip()) or ".." in repo:
            raise ValueError("repo must be in exact 'owner/repo' format")
        normalized["repo"] = repo.strip()

    if has_gh or "remote" in grant:
        raw_remote = grant.get("remote", "origin")
        if not isinstance(raw_remote, str) or not _REMOTE_RE.fullmatch(raw_remote.strip()):
            raise ValueError("remote must match ^[A-Za-z0-9._-]{1,64}$")
        normalized["remote"] = raw_remote.strip()

    need_target_branch = bool(action_set & {"open_pr", "merge_pr", "push_tag", "github_release"})
    target_branch: str | None = None
    if need_target_branch or ("target_branch" in grant and grant["target_branch"] is not None):
        target_branch = _validate_safe_ref(grant.get("target_branch"), field_name="target_branch")
        normalized["target_branch"] = target_branch

    if "head_branch" in grant and grant["head_branch"] is not None:
        head_branch = _validate_safe_ref(grant.get("head_branch"), field_name="head_branch")
        if target_branch is not None and head_branch == target_branch:
            raise ValueError("head_branch must not equal target_branch")
        normalized["head_branch"] = head_branch

    # PR checks & code review
    need_pr = bool(action_set & {"open_pr", "merge_pr"})
    if need_pr or "checks" in grant:
        raw_checks = grant.get("checks")
        if not isinstance(raw_checks, list) or (need_pr and not raw_checks):
            raise ValueError("PR actions require a non-empty 'checks' list of required CI check names")
        checks: list[str] = []
        seen_checks: set[str] = set()
        for ch in raw_checks:
            if not isinstance(ch, str) or not ch.strip() or any(ord(c) < 32 for c in ch):
                raise ValueError(f"invalid check name: {ch!r}")
            cleaned = ch.strip()
            if cleaned not in seen_checks:
                seen_checks.add(cleaned)
                checks.append(cleaned)
        normalized["checks"] = checks

    if need_pr or "require_review" in grant:
        raw_rr = grant.get("require_review", True)
        if not _is_bool(raw_rr):
            raise ValueError("require_review must be a boolean")
        if "merge_pr" in action_set and raw_rr is not True:
            raise ValueError("'merge_pr' requires code review (require_review must be true)")
        normalized["require_review"] = raw_rr

        if raw_rr:
            raw_min = grant.get("min_approvals", 1)
            if _is_bool(raw_min) or not isinstance(raw_min, int) or raw_min < 1:
                raise ValueError("min_approvals must be an integer >= 1")
            normalized["min_approvals"] = raw_min
        elif "min_approvals" in grant:
            raw_min = grant.get("min_approvals")
            if _is_bool(raw_min) or not isinstance(raw_min, int) or raw_min < 0:
                raise ValueError("min_approvals must be an integer >= 0")
            normalized["min_approvals"] = raw_min

    if "merge_pr" in action_set or "merge_method" in grant:
        mm = grant.get("merge_method", "squash")
        if not isinstance(mm, str) or mm.strip().lower() not in ALLOWED_MERGE_METHODS:
            raise ValueError(f"merge_method must be one of {sorted(ALLOWED_MERGE_METHODS)}")
        normalized["merge_method"] = mm.strip().lower()

    if "pr_title" in grant and grant["pr_title"] is not None:
        title = grant["pr_title"]
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200 or "\n" in title or "\r" in title:
            raise ValueError("pr_title must be a single-line non-empty string (<= 200 chars)")
        normalized["pr_title"] = title.strip()

    if "pr_body" in grant and grant["pr_body"] is not None:
        body = grant["pr_body"]
        if not isinstance(body, str) or len(body) > 16000:
            raise ValueError("pr_body must be a string (<= 16000 chars)")
        normalized["pr_body"] = body

    # Tag & GitHub Release (with implicit workflow permission enforcement!)
    need_tag = bool(action_set & {"push_tag", "github_release"})
    tag: str | None = None
    if need_tag or ("tag" in grant and grant["tag"] is not None):
        tag = _validate_safe_ref(grant.get("tag"), field_name="tag")
        if "github_release" in action_set and not _STABLE_TAG_RE.fullmatch(tag):
            raise ValueError(f"github_release requires a stable tag vMAJOR.MINOR.PATCH (got {tag!r})")
        if "push_tag" in action_set and "github_release" not in action_set:
            # `.github/workflows/release.yml` triggers on push tags matching `v*.*.*`.
            if fnmatch.fnmatchcase(tag, "v*.*.*"):
                raise ValueError(
                    f"pushing tag {tag!r} matches release workflow pattern 'v*.*.*' and implicitly "
                    f"triggers a public GitHub Release; explicitly grant 'github_release' or use an "
                    f"internal distribution path without a release tag"
                )
        normalized["tag"] = tag

    # --- TestFlight fields (strictly internal-only + prebuilt attested artifact) ---
    if has_tf or "internal_only" in grant:
        raw_int = grant.get("internal_only", True)
        if not _is_bool(raw_int) or raw_int is not True:
            raise ValueError("external TestFlight distribution is forbidden; internal_only must be true")
        normalized["internal_only"] = True

    if has_tf or ("version" in grant and grant["version"] is not None):
        ver = grant.get("version")
        if not isinstance(ver, str) or not _VERSION_RE.fullmatch(ver.strip()):
            raise ValueError("version must match MAJOR.MINOR or MAJOR.MINOR.PATCH (e.g. '0.30.0')")
        ver_clean = ver.strip()
        if tag is not None and tag.startswith("v"):
            tag_ver = tag[1:].split("-", 1)[0]
            if _VERSION_RE.fullmatch(tag_ver) and tag_ver != ver_clean:
                raise ValueError(f"version {ver_clean!r} does not match tag {tag!r}")
        normalized["version"] = ver_clean

    if has_tf or ("build" in grant and grant["build"] is not None):
        raw_build = grant.get("build")
        if _is_bool(raw_build):
            raise ValueError("build must be a positive integer >= 1")
        if isinstance(raw_build, int):
            if raw_build < 1:
                raise ValueError("build must be a positive integer >= 1")
            build_str = str(raw_build)
        elif isinstance(raw_build, str) and _BUILD_RE.fullmatch(raw_build.strip()):
            build_str = raw_build.strip()
        else:
            raise ValueError("build must be a positive integer >= 1")
        normalized["build"] = build_str

    if has_tf or ("bundle_id" in grant and grant["bundle_id"] is not None):
        bid = grant.get("bundle_id")
        if not isinstance(bid, str) or not _BUNDLE_ID_RE.fullmatch(bid.strip()):
            raise ValueError("bundle_id must be a reverse-DNS Apple bundle identifier")
        normalized["bundle_id"] = bid.strip()

    need_team = "testflight_upload" in action_set
    if need_team or ("team_id" in grant and grant["team_id"] is not None):
        tid = grant.get("team_id")
        if not isinstance(tid, str) or not _TEAM_ID_RE.fullmatch(tid.strip()):
            raise ValueError("team_id must be a 10-character uppercase alphanumeric Apple Team ID")
        normalized["team_id"] = tid.strip()

    if "testflight_group" in action_set or ("group" in grant and grant["group"] is not None):
        grp = grant.get("group")
        if not isinstance(grp, str) or not grp.strip() or any(ord(c) < 32 for c in grp) or len(grp.strip()) > 128:
            raise ValueError("group must be a non-empty internal TestFlight beta group name")
        normalized["group"] = grp.strip()

    if "testflight_upload" in action_set or ("artifact" in grant and grant["artifact"] is not None):
        art = grant.get("artifact")
        if not isinstance(art, dict):
            raise ValueError("testflight_upload requires an 'artifact' dict with path, sha256, and provenance_path")
        extra_art = sorted(set(art.keys()) - ALLOWED_ARTIFACT_FIELDS)
        if extra_art:
            raise ValueError(f"unsupported artifact field(s): {', '.join(extra_art)}")
        art_path = art.get("path")
        art_sha = art.get("sha256")
        prov_path = art.get("provenance_path")
        if not isinstance(art_path, str) or not art_path.strip() or not Path(art_path).expanduser().is_absolute():
            raise ValueError("artifact.path must be a non-empty absolute path to a prebuilt IPA outside checkout")
        if not isinstance(art_sha, str) or (art_sha != "attested" and not _HEX64_RE.fullmatch(art_sha.strip())):
            raise ValueError("artifact.sha256 must be a 64-character lowercase hex SHA-256 digest or attested")
        if not isinstance(prov_path, str) or not prov_path.strip() or not Path(prov_path).expanduser().is_absolute():
            raise ValueError("artifact.provenance_path must be a non-empty absolute path to an attested provenance file")
        normalized["artifact"] = {
            "path": str(Path(art_path.strip()).expanduser()),
            "sha256": art_sha.strip(),
            "provenance_path": str(Path(prov_path.strip()).expanduser()),
        }

    return normalized


def _grant_digest(normalized_grant: dict[str, Any]) -> str:
    raw = json.dumps(normalized_grant, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# Read-Only GitHub Workflow Tag-Trigger Scanner (Zero Execution)
# ---------------------------------------------------------------------------


def _parse_inline_yaml_list(text: str) -> list[str]:
    inner = text.strip()
    if inner.startswith("[") and inner.endswith("]"):
        inner = inner[1:-1].strip()
    if not inner:
        return []
    out: list[str] = []
    for part in inner.split(","):
        tok = part.strip()
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ("'", '"'):
            tok = tok[1:-1]
        if tok:
            out.append(tok)
    return out


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:i]
    return line


def _workflow_triggers_tag(yaml_text: str, tag: str) -> bool:
    """Return True if a GitHub Actions workflow YAML triggers on pushing `tag`."""
    lines = yaml_text.splitlines()
    in_on = False
    on_indent = -1
    in_push = False
    push_indent = -1
    list_key: str | None = None
    list_indent = -1
    saw_push = False
    push_has_branches = False
    tags: list[str] = []
    tags_ignore: list[str] = []

    for raw_line in lines:
        cleaned = _strip_yaml_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        stripped = cleaned.strip()

        if not in_on:
            m_on = re.match(r"^(?:on|'on'|\"on\")\s*:(.*)$", stripped)
            if m_on and indent == 0:
                rest = m_on.group(1).strip()
                if rest:
                    # Inline `on: push` or `on: [push, pull_request]`
                    items = _parse_inline_yaml_list(rest) if rest.startswith("[") else [rest.strip("'\"")]
                    if "push" in items:
                        return True
                    return False
                in_on = True
                on_indent = indent
            continue

        if indent <= on_indent:
            break

        if in_push and indent <= push_indent:
            in_push = False
            list_key = None

        if not in_push:
            m_push = re.match(r"^push\s*:(.*)$", stripped)
            if m_push:
                saw_push = True
                rest = m_push.group(1).strip()
                if rest and rest.startswith("{"):
                    # Minimal inline mapping e.g. `{ tags: ['v*'] }`
                    if "tags" in rest:
                        m_inline = re.search(r"tags\s*:\s*(\[[^\]]*\])", rest)
                        if m_inline:
                            tags.extend(_parse_inline_yaml_list(m_inline.group(1)))
                    elif "branches" in rest:
                        push_has_branches = True
                    continue
                in_push = True
                push_indent = indent
            continue

        # Inside `on.push:`
        if list_key is not None:
            if stripped.startswith("-") and indent >= list_indent:
                val = stripped[1:].strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                    val = val[1:-1]
                if val:
                    (tags if list_key == "tags" else tags_ignore).append(val)
                continue
            elif indent <= list_indent:
                list_key = None

        m_key = re.match(r"^(tags|tags-ignore|branches|branches-ignore)\s*:(.*)$", stripped)
        if m_key:
            k = m_key.group(1)
            rest = m_key.group(2).strip()
            if k in ("branches", "branches-ignore"):
                push_has_branches = True
                list_key = None
            elif k in ("tags", "tags-ignore"):
                if rest:
                    vals = _parse_inline_yaml_list(rest) if rest.startswith("[") else [rest.strip("'\"")]
                    (tags if k == "tags" else tags_ignore).extend(vals)
                    list_key = None
                else:
                    list_key = k
                    list_indent = indent

    if not saw_push:
        return False
    if tags:
        matched = any(fnmatch.fnmatchcase(tag, pat) for pat in tags)
        ignored = any(fnmatch.fnmatchcase(tag, pat) for pat in tags_ignore)
        return matched and not ignored
    if tags_ignore:
        return not any(fnmatch.fnmatchcase(tag, pat) for pat in tags_ignore)
    # Plain `on: push:` with no branches/tags filter triggers on ALL pushes including tags.
    if not push_has_branches:
        return True
    return False


def detect_tag_triggered_workflows(repo: Path, tag: str) -> list[str]:
    """Read-only inspection of `.github/workflows/*.y(a)ml` for workflows triggered by pushing `tag`."""
    wf_dir = repo / ".github" / "workflows"
    if not wf_dir.exists() or wf_dir.is_symlink() or not wf_dir.is_dir():
        return []
    triggered: list[str] = []
    for entry in sorted(wf_dir.iterdir()):
        if entry.suffix.lower() not in (".yml", ".yaml"):
            continue
        if entry.is_symlink():
            # Fail closed: unexpected symlink workflow file cannot be trusted as non-triggering.
            triggered.append(entry.name)
            continue
        try:
            raw = read_regular_file_bytes(entry, label="workflow file", max_bytes=512 * 1024).decode("utf-8")
        except Exception:
            triggered.append(entry.name)
            continue
        if _workflow_triggers_tag(raw, tag):
            triggered.append(entry.name)
    return triggered


# ---------------------------------------------------------------------------
# Repo & Trusted State Storage Helpers
# ---------------------------------------------------------------------------


def _git_checkout_roots(repo: Path) -> tuple[Path, list[Path], str]:
    """Validate `repo` is a git repository, collect checkout roots, and return git exe path."""
    repo_expanded = repo.expanduser()
    if not repo_expanded.exists() or not repo_expanded.is_dir():
        raise ValueError(f"repo does not exist or is not a directory: {repo}")
    repo_resolved = repo_expanded.resolve()
    roots: list[Path] = [repo_resolved]
    git_exe = str(resolve_trusted_executable("git", checkout_roots=roots))

    for rev_flag in ("--show-toplevel", "--git-common-dir", "--git-dir"):
        proc = subprocess.run(
            [git_exe, "-C", str(repo_resolved), "rev-parse", rev_flag],
            capture_output=True,
            text=True,
            timeout=10,
            env=minimal_env(),
        )
        if proc.returncode != 0:
            raise ValueError(f"repo is not a valid git repository: {repo}")
        out = proc.stdout.strip()
        if out:
            p = Path(out)
            if not p.is_absolute():
                p = (repo_resolved / p).resolve()
            else:
                p = p.resolve()
            if p not in roots:
                roots.append(p)
    return repo_resolved, roots, git_exe


def _resolve_local_commit_and_tree(git_exe: str, repo_resolved: Path, head: str) -> tuple[str, str]:
    """Verify `head` is a full 40-char commit SHA present in `repo` and return `(commit_sha, tree_sha)`."""
    if not isinstance(head, str) or not _HEX40_RE.fullmatch(head):
        raise ValueError("head must be a 40-character lowercase hex git commit SHA")
    c_proc = subprocess.run(
        [git_exe, "-C", str(repo_resolved), "rev-parse", "--verify", f"{head}^{{commit}}"],
        capture_output=True,
        text=True,
        timeout=10,
        env=minimal_env(),
    )
    if c_proc.returncode != 0 or c_proc.stdout.strip() != head:
        raise ValueError(f"verified candidate commit {head} not found in repo {repo_resolved}")
    t_proc = subprocess.run(
        [git_exe, "-C", str(repo_resolved), "rev-parse", "--verify", f"{head}^{{tree}}"],
        capture_output=True,
        text=True,
        timeout=10,
        env=minimal_env(),
    )
    if t_proc.returncode != 0 or not _HEX40_RE.fullmatch(t_proc.stdout.strip()):
        raise ValueError(f"unable to resolve tree SHA for commit {head}")
    return head, t_proc.stdout.strip()


def _validate_trusted_state_dir(state: Path, checkout_roots: list[Path] | None = None) -> Path:
    """Ensure `state` is a trusted directory outside checkout roots with no symlinks."""
    if not isinstance(state, Path):
        state = Path(state)
    expanded = state.expanduser()
    reject_symlink_chain(expanded, label="state directory")
    if expanded.exists() and not expanded.is_dir():
        raise ValueError(f"state must be a directory path, not a file: {expanded}")
    if checkout_roots:
        ensure_outside_checkout(expanded, checkout_roots, label="state directory")
        # Also ensure no checkout root is nested inside `state`
        st_res = expanded.resolve()
        for root in checkout_roots:
            if is_relative_to(root.resolve(), st_res):
                raise ValueError(f"state directory must not enclose repository checkout: {st_res}")
    return expanded


def _ensure_state_dir(state_dir: Path) -> None:
    reject_symlink_chain(state_dir, label="state directory")
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    reject_symlink_chain(state_dir, label="state directory")
    try:
        os.chmod(state_dir, 0o700)
    except OSError:
        pass


@contextmanager
def _state_lock(state_dir: Path) -> Iterator[None]:
    _ensure_state_dir(state_dir)
    lock_path = state_dir / LOCK_FILENAME
    reject_symlink_chain(lock_path, label="state lock")
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(lock_path), flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"state lock must be a regular file: {lock_path}")
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    reject_symlink_chain(path, label="state file")
    text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        reject_symlink_chain(path, label="state file")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _append_journal(state_dir: Path, event: dict[str, Any]) -> None:
    journal_path = state_dir / JOURNAL_FILENAME
    reject_symlink_chain(journal_path, label="delivery journal")
    line = json.dumps(event, separators=(",", ":"), sort_keys=True, ensure_ascii=False) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(journal_path), flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"delivery journal must be a regular file: {journal_path}")
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_state_file(state_dir: Path) -> dict[str, Any] | None:
    """Strictly read-only load of `delivery_state.json`; returns None if absent."""
    reject_symlink_chain(state_dir, label="state directory")
    if not state_dir.exists():
        return None
    if not state_dir.is_dir():
        raise ValueError(f"state must be a directory path, not a file: {state_dir}")
    state_file = state_dir / STATE_FILENAME
    if not state_file.exists():
        if state_file.is_symlink():
            raise ValueError(f"state file must not be a symlink: {state_file}")
        return None
    raw = read_regular_file_bytes(state_file, label="state file", max_bytes=4 * 1024 * 1024)
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"corrupted delivery state file: {state_file}") from exc
    if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA:
        raise ValueError(f"invalid delivery state schema in {state_file}")
    return data


def snapshot(state: Path) -> dict[str, Any] | None:
    """Strictly read-only snapshot of durable delivery state, or None if uninitialized."""
    state_dir = _validate_trusted_state_dir(Path(state))
    data = _read_state_file(state_dir)
    if data is None:
        return None
    return copy.deepcopy(data)


# ---------------------------------------------------------------------------
# Engine State Helpers
# ---------------------------------------------------------------------------


def _op_key(head: str, grant: dict[str, Any], action: str, head_branch: str | None) -> str:
    payload = {
        "action": action,
        "head": head,
        "repo": grant.get("repo"),
        "target_branch": grant.get("target_branch"),
        "head_branch": head_branch,
        "tag": grant.get("tag"),
        "version": grant.get("version"),
        "build": grant.get("build"),
        "bundle_id": grant.get("bundle_id"),
        "group": grant.get("group"),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def _public_delivery(record: dict[str, Any]) -> list[dict[str, Any]]:
    actions = list((record.get("grant") or {}).get("actions") or [])
    ops = record.get("operations") or {}
    out: list[dict[str, Any]] = []
    for action in actions:
        op = ops.get(action) or {}
        raw_status = str(op.get("status") or "pending")
        if raw_status in ("intent_recorded", "uncertain"):
            pub_status = "blocked"
        elif raw_status in ("pending", "waiting", "completed", "blocked"):
            pub_status = raw_status
        else:
            pub_status = "blocked"
        url = op.get("url")
        out.append({"action": action, "status": pub_status, "url": str(url) if url else None})
    return out


def _result(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": str(record["status"]),
        "next_action": str(record["next_action"]),
        "delivery": _public_delivery(record),
    }


def _persist(state_dir: Path, record: dict[str, Any], *, event: str, action: str | None = None, detail: str = "") -> None:
    record["updated_at"] = _utc_now()
    record["delivery"] = _public_delivery(record)
    _atomic_write_json(state_dir / STATE_FILENAME, record)
    _append_journal(
        state_dir,
        {
            "ts": record["updated_at"],
            "event": event,
            "action": action,
            "status": record["status"],
            "next_action": record["next_action"],
            "detail": scrub_secrets(detail)[:500],
        },
    )


def _new_record(head: str, tree_sha: str, grant: dict[str, Any]) -> dict[str, Any]:
    actions = list(grant.get("actions") or [])
    head_branch: str | None = None
    if "push_branch" in actions or "open_pr" in actions:
        head_branch = grant.get("head_branch") or f"nestra/delivery-{head[:12]}"
    ops: dict[str, Any] = {}
    for action in actions:
        ops[action] = {
            "action": action,
            "op_key": _op_key(head, grant, action, head_branch),
            "status": "pending",
            "url": None,
            "evidence": {},
            "error": None,
            "updated_at": None,
        }
    return {
        "schema": STATE_SCHEMA,
        "status": "waiting" if actions else "completed",
        "next_action": "initialize" if actions else "none",
        "head": head,
        "head_tree_sha": tree_sha,
        "effective_sha": head,
        "effective_tree_sha": tree_sha,
        "head_branch": head_branch,
        "grant": grant,
        "grant_digest": _grant_digest(grant),
        "delivery": [],
        "operations": ops,
        "revoked": False,
        "blocked_reason": None,
        "created_at": _utc_now(),
        "updated_at": _utc_now(),
    }


class _RecheckBlocked(Exception):
    def __init__(self, reason: str, *, is_timeout: bool) -> None:
        super().__init__(reason)
        self.reason = reason
        self.is_timeout = is_timeout


def _invoke_recheck(recheck: Callable[[], Any]) -> None:
    try:
        res = recheck()
    except TimeoutError as exc:
        raise _RecheckBlocked(scrub_secrets(str(exc) or "delivery deadline exceeded"), is_timeout=True) from exc
    except Exception as exc:
        raise _RecheckBlocked(scrub_secrets(str(exc) or exc.__class__.__name__), is_timeout=False) from exc
    if res is False:
        raise _RecheckBlocked("authority recheck returned False", is_timeout=False)


# ---------------------------------------------------------------------------
# Action Execution & Reconciliation Handlers
# ---------------------------------------------------------------------------


def _evaluate_pr_gates(
    *,
    grant: dict[str, Any],
    head: str,
    pr: dict[str, Any],
    adapter: Any,
) -> tuple[str, str, dict[str, Any]]:
    """Evaluate exact-SHA checks and review gates on an open PR.

    Returns `(status, next_action, evidence)` where status is `'completed'|'waiting'|'blocked'`.
    """
    repo_slug = grant["repo"]
    pr_number = int(pr["number"])
    if pr.get("head_sha") != head:
        return (
            "blocked",
            f"PR #{pr_number} head SHA {pr.get('head_sha')!r} does not match verified candidate {head}",
            {"pr_number": pr_number, "pr_head_sha": pr.get("head_sha")},
        )

    # 1) Required CI checks pinned to EXACT head SHA
    required_checks = list(grant.get("checks") or [])
    raw_checks = adapter.get_pr_checks(repo_slug, head)
    by_name: dict[str, dict[str, Any]] = {}
    for item in raw_checks or []:
        if not isinstance(item, dict):
            continue
        # Strictly ignore/reject checks whose SHA is not the exact candidate head!
        if str(item.get("sha") or "") != head:
            continue
        name = str(item.get("name") or "")
        if not name:
            continue
        prev = by_name.get(name)
        status = str(item.get("status") or "").lower()
        # Fail closed if duplicate check contexts disagree: failed > pending > passed
        rank = {"failed": 3, "pending": 2, "passed": 1}
        if prev is None or rank.get(status, 3) > rank.get(str(prev.get("status") or ""), 0):
            by_name[name] = item

    failed_checks: list[str] = []
    pending_checks: list[str] = []
    passed_checks: list[str] = []
    for req in required_checks:
        entry = by_name.get(req)
        if entry is None:
            pending_checks.append(req)
        elif entry.get("status") == "passed":
            passed_checks.append(req)
        elif entry.get("status") == "pending":
            pending_checks.append(req)
        else:
            failed_checks.append(req)

    # 2) Code review requirements
    require_review = bool(grant.get("require_review", True))
    min_approvals = int(grant.get("min_approvals", 1)) if require_review else 0
    review_info = adapter.get_pr_reviews(repo_slug, pr_number, head) if require_review else {
        "approvals": 0,
        "stale_approvals": 0,
        "changes_requested": 0,
        "unresolved_threads": 0,
    }
    approvals = int(review_info.get("approvals") or 0)
    changes_requested = int(review_info.get("changes_requested") or 0)
    unresolved_threads = int(review_info.get("unresolved_threads") or 0)

    evidence = {
        "pr_number": pr_number,
        "head_sha": head,
        "passed_checks": passed_checks,
        "pending_checks": pending_checks,
        "failed_checks": failed_checks,
        "reviews": {
            "approvals": approvals,
            "stale_approvals": int(review_info.get("stale_approvals") or 0),
            "changes_requested": changes_requested,
            "unresolved_threads": unresolved_threads,
            "min_approvals": min_approvals,
        },
    }

    if failed_checks:
        return (
            "blocked",
            f"PR #{pr_number} failed required CI check(s) on {head[:12]}: {', '.join(failed_checks)}",
            evidence,
        )
    if require_review and changes_requested > 0:
        return (
            "blocked",
            f"PR #{pr_number} has {changes_requested} active CHANGES_REQUESTED review(s); fix required before proceeding",
            evidence,
        )
    if require_review and unresolved_threads > 0:
        return (
            "blocked",
            f"PR #{pr_number} has {unresolved_threads} unresolved review thread(s); resolve before proceeding",
            evidence,
        )
    if pending_checks:
        return (
            "waiting",
            f"Waiting for required CI check(s) on {head[:12]}: {', '.join(pending_checks)}",
            evidence,
        )
    if require_review and approvals < min_approvals:
        return (
            "waiting",
            f"Waiting for code review approval on PR #{pr_number} ({approvals}/{min_approvals} for {head[:12]})",
            evidence,
        )
    return "completed", "PR checks and code review verified", evidence


def _step_push_branch(
    state_dir: Path,
    repo_resolved: Path,
    record: dict[str, Any],
    op: dict[str, Any],
    *,
    recheck: Callable[[], Any],
    adapter: Any,
) -> tuple[str, str]:
    grant = record["grant"]
    repo_slug = grant["repo"]
    remote = grant.get("remote", "origin")
    head = record["head"]
    branch = str(record["head_branch"])

    adapter.verify_remote_repo(repo_resolved, remote, repo_slug)
    bstate = adapter.get_branch_state(repo_slug, branch)

    if bstate.get("exists"):
        if bstate.get("sha") == head:
            op["status"] = "completed"
            op["url"] = bstate.get("url") or f"https://github.com/{repo_slug}/tree/{branch}"
            op["evidence"] = {"branch": branch, "sha": head}
            op["error"] = None
            op["updated_at"] = _utc_now()
            _persist(state_dir, record, event="reconciled_completed", action="push_branch", detail=f"{branch}@{head[:12]}")
            return "completed", "Branch verified on remote"
        op["status"] = "blocked"
        op["error"] = f"Remote branch '{branch}' points to {bstate.get('sha')}, expected {head}; refusing overwrite"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    # Branch does not exist on remote yet.
    if op["status"] in ("intent_recorded", "uncertain"):
        op["status"] = "uncertain"
        op["error"] = (
            f"Previous push_branch intent for '{branch}' ({head[:12]}) is not visible on remote; "
            f"refusing to blindly repeat uncertain mutation"
        )
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    _invoke_recheck(recheck)
    op["status"] = "intent_recorded"
    op["updated_at"] = _utc_now()
    _persist(state_dir, record, event="intent_recorded", action="push_branch", detail=f"{branch}@{head[:12]}")

    try:
        adapter.push_branch(repo_resolved, remote, head, branch)
    except Exception as exc:
        err = scrub_secrets(str(exc))
        # Reconcile once to see if push actually succeeded before transport failure.
        try:
            after = adapter.get_branch_state(repo_slug, branch)
            if after.get("exists") and after.get("sha") == head:
                op["status"] = "completed"
                op["url"] = after.get("url") or f"https://github.com/{repo_slug}/tree/{branch}"
                op["evidence"] = {"branch": branch, "sha": head, "recovered_after_error": True}
                op["error"] = None
                op["updated_at"] = _utc_now()
                _persist(state_dir, record, event="recovered_completed", action="push_branch", detail=f"{branch}@{head[:12]}")
                return "completed", "Branch push reconciled after error"
        except Exception:
            pass
        op["status"] = "uncertain"
        op["error"] = f"push_branch failed with uncertain outcome: {err}"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    op["status"] = "completed"
    op["url"] = f"https://github.com/{repo_slug}/tree/{branch}"
    op["evidence"] = {"branch": branch, "sha": head}
    op["error"] = None
    op["updated_at"] = _utc_now()
    _persist(state_dir, record, event="completed", action="push_branch", detail=f"{branch}@{head[:12]}")
    return "completed", "Branch pushed"


def _step_open_pr(
    state_dir: Path,
    record: dict[str, Any],
    op: dict[str, Any],
    *,
    recheck: Callable[[], Any],
    adapter: Any,
) -> tuple[str, str]:
    grant = record["grant"]
    repo_slug = grant["repo"]
    head = record["head"]
    head_branch = str(record["head_branch"])
    target_branch = str(grant["target_branch"])

    pr = adapter.find_pr(repo_slug, head_branch, target_branch)

    if pr is None:
        if op["status"] in ("intent_recorded", "uncertain"):
            op["status"] = "uncertain"
            op["error"] = (
                f"Previous open_pr intent for '{head_branch}' -> '{target_branch}' not observed; "
                f"refusing to repeat uncertain PR creation"
            )
            op["updated_at"] = _utc_now()
            return "blocked", op["error"]

        _invoke_recheck(recheck)
        op["status"] = "intent_recorded"
        op["updated_at"] = _utc_now()
        _persist(state_dir, record, event="intent_recorded", action="open_pr", detail=f"{head_branch}->{target_branch}")

        title = grant.get("pr_title") or f"Nestra delivery {head[:12]}"
        body = grant.get("pr_body") or f"Verified candidate commit `{head}` targeting `{target_branch}`."
        try:
            pr = adapter.create_pr(repo_slug, head_branch, target_branch, title, body, head)
        except Exception as exc:
            err = scrub_secrets(str(exc))
            try:
                pr = adapter.find_pr(repo_slug, head_branch, target_branch)
            except Exception:
                pr = None
            if pr is None:
                op["status"] = "uncertain"
                op["error"] = f"open_pr failed with uncertain outcome: {err}"
                op["updated_at"] = _utc_now()
                return "blocked", op["error"]

        op["url"] = pr.get("url")
        op["evidence"] = {"pr_number": pr["number"], "head_sha": pr.get("head_sha")}
        op["status"] = "waiting"
        op["updated_at"] = _utc_now()
        _persist(state_dir, record, event="pr_opened", action="open_pr", detail=f"PR #{pr['number']}")

    # Reconcile PR state
    op["url"] = pr.get("url") or op.get("url")
    pr_state = str(pr.get("state") or "").lower()
    if pr_state == "merged":
        # PR was already merged (e.g., crash after merge_pr before state flush).
        if pr.get("head_sha") and pr.get("head_sha") != head:
            op["status"] = "blocked"
            op["error"] = f"Merged PR #{pr['number']} head SHA {pr.get('head_sha')} != verified candidate {head}"
            op["updated_at"] = _utc_now()
            return "blocked", op["error"]
        op["status"] = "completed"
        op["evidence"] = {"pr_number": pr["number"], "state": "merged", "head_sha": head}
        op["error"] = None
        op["updated_at"] = _utc_now()
        _persist(state_dir, record, event="reconciled_completed", action="open_pr", detail=f"PR #{pr['number']} merged")
        return "completed", f"PR #{pr['number']} already merged"

    if pr_state != "open":
        op["status"] = "blocked"
        op["error"] = f"PR #{pr['number']} is '{pr_state}' (expected open)"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    gate_status, gate_msg, gate_evidence = _evaluate_pr_gates(grant=grant, head=head, pr=pr, adapter=adapter)
    op["evidence"] = gate_evidence
    op["status"] = gate_status
    op["error"] = gate_msg if gate_status == "blocked" else None
    op["updated_at"] = _utc_now()
    if gate_status == "completed":
        _persist(state_dir, record, event="completed", action="open_pr", detail=f"PR #{pr['number']} green & approved")
    elif gate_status == "waiting":
        _persist(state_dir, record, event="waiting", action="open_pr", detail=gate_msg)
    return gate_status, gate_msg


def _verify_merge_tree_parity(
    record: dict[str, Any],
    repo_slug: str,
    merge_commit_sha: str,
    adapter: Any,
) -> tuple[bool, str | None, str]:
    """Verify post-merge commit tree matches verified candidate tree when commit SHA changes."""
    head = record["head"]
    head_tree = record["head_tree_sha"]
    if merge_commit_sha == head:
        return True, head_tree, "Merge commit matches verified candidate SHA"
    merge_tree = adapter.get_commit_tree_sha(repo_slug, merge_commit_sha)
    if not merge_tree:
        return False, None, f"Unable to verify source tree SHA for merge commit {merge_commit_sha}"
    if merge_tree != head_tree:
        return (
            False,
            merge_tree,
            f"Post-merge tree SHA {merge_tree} diverges from verified candidate tree {head_tree}; "
            f"re-verification required before downstream delivery",
        )
    return True, merge_tree, f"Post-merge commit {merge_commit_sha[:12]} verified via matching tree {merge_tree[:12]}"


def _step_merge_pr(
    state_dir: Path,
    record: dict[str, Any],
    op: dict[str, Any],
    *,
    recheck: Callable[[], Any],
    adapter: Any,
) -> tuple[str, str]:
    grant = record["grant"]
    repo_slug = grant["repo"]
    head = record["head"]
    open_op = record["operations"].get("open_pr") or {}
    pr_number = (open_op.get("evidence") or {}).get("pr_number")
    if pr_number is None:
        pr = adapter.find_pr(repo_slug, str(record["head_branch"]), str(grant["target_branch"]))
        if pr is None:
            op["status"] = "blocked"
            op["error"] = "Cannot merge: pull request not found"
            op["updated_at"] = _utc_now()
            return "blocked", op["error"]
        pr_number = int(pr["number"])
    else:
        pr = adapter.get_pr(repo_slug, int(pr_number))

    op["url"] = pr.get("url") or op.get("url")
    pr_state = str(pr.get("state") or "").lower()

    if pr_state == "merged":
        merge_sha = str(pr.get("merge_commit_sha") or "")
        if not _HEX40_RE.fullmatch(merge_sha):
            op["status"] = "blocked"
            op["error"] = f"Merged PR #{pr_number} missing valid merge_commit_sha"
            op["updated_at"] = _utc_now()
            return "blocked", op["error"]
        ok_tree, merge_tree, tree_msg = _verify_merge_tree_parity(record, repo_slug, merge_sha, adapter)
        if not ok_tree:
            op["status"] = "blocked"
            op["error"] = tree_msg
            op["updated_at"] = _utc_now()
            return "blocked", tree_msg
        record["effective_sha"] = merge_sha
        record["effective_tree_sha"] = merge_tree or record["head_tree_sha"]
        op["status"] = "completed"
        op["evidence"] = {
            "pr_number": int(pr_number),
            "merge_commit_sha": merge_sha,
            "tree_sha": record["effective_tree_sha"],
        }
        op["error"] = None
        op["updated_at"] = _utc_now()
        _persist(state_dir, record, event="reconciled_completed", action="merge_pr", detail=f"merged {merge_sha[:12]}")
        return "completed", tree_msg

    if pr_state != "open":
        op["status"] = "blocked"
        op["error"] = f"PR #{pr_number} is '{pr_state}' and cannot be merged"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    if op["status"] in ("intent_recorded", "uncertain"):
        op["status"] = "uncertain"
        op["error"] = (
            f"Previous merge_pr intent for PR #{pr_number} had uncertain outcome and PR is still open; "
            f"refusing to repeat uncertain merge"
        )
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    # Re-verify PR checks, exact head SHA, review, and mergeability right before merge!
    gate_status, gate_msg, _ = _evaluate_pr_gates(grant=grant, head=head, pr=pr, adapter=adapter)
    if gate_status != "completed":
        op["status"] = gate_status
        op["error"] = gate_msg if gate_status == "blocked" else None
        op["updated_at"] = _utc_now()
        return gate_status, gate_msg
    if pr.get("mergeable") is False:
        op["status"] = "blocked"
        op["error"] = f"PR #{pr_number} has merge conflicts and is not mergeable"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    _invoke_recheck(recheck)
    op["status"] = "intent_recorded"
    op["updated_at"] = _utc_now()
    _persist(state_dir, record, event="intent_recorded", action="merge_pr", detail=f"PR #{pr_number}@{head[:12]}")

    try:
        mres = adapter.merge_pr(
            repo_slug,
            int(pr_number),
            expected_head_sha=head,
            method=str(grant.get("merge_method", "squash")),
        )
    except Exception as exc:
        err = scrub_secrets(str(exc))
        # Reconcile once: maybe merge succeeded before response arrived!
        try:
            after = adapter.get_pr(repo_slug, int(pr_number))
            if str(after.get("state") or "").lower() == "merged":
                merge_sha = str(after.get("merge_commit_sha") or "")
                if _HEX40_RE.fullmatch(merge_sha):
                    ok_tree, merge_tree, tree_msg = _verify_merge_tree_parity(record, repo_slug, merge_sha, adapter)
                    if not ok_tree:
                        op["status"] = "blocked"
                        op["error"] = tree_msg
                        op["updated_at"] = _utc_now()
                        return "blocked", tree_msg
                    record["effective_sha"] = merge_sha
                    record["effective_tree_sha"] = merge_tree or record["head_tree_sha"]
                    op["status"] = "completed"
                    op["evidence"] = {
                        "pr_number": int(pr_number),
                        "merge_commit_sha": merge_sha,
                        "tree_sha": record["effective_tree_sha"],
                        "recovered_after_error": True,
                    }
                    op["error"] = None
                    op["updated_at"] = _utc_now()
                    _persist(state_dir, record, event="recovered_completed", action="merge_pr", detail=f"merged {merge_sha[:12]}")
                    return "completed", tree_msg
        except Exception:
            pass
        op["status"] = "uncertain"
        op["error"] = f"merge_pr failed with uncertain outcome: {err}"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    merge_sha = str(mres.get("merge_commit_sha") or "")
    if not _HEX40_RE.fullmatch(merge_sha):
        op["status"] = "blocked"
        op["error"] = f"PR #{pr_number} merged but merge_commit_sha was missing or invalid"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    ok_tree, merge_tree, tree_msg = _verify_merge_tree_parity(record, repo_slug, merge_sha, adapter)
    if not ok_tree:
        op["status"] = "blocked"
        op["error"] = tree_msg
        op["updated_at"] = _utc_now()
        return "blocked", tree_msg

    record["effective_sha"] = merge_sha
    record["effective_tree_sha"] = merge_tree or record["head_tree_sha"]
    op["status"] = "completed"
    op["evidence"] = {
        "pr_number": int(pr_number),
        "merge_commit_sha": merge_sha,
        "tree_sha": record["effective_tree_sha"],
    }
    op["error"] = None
    op["updated_at"] = _utc_now()
    _persist(state_dir, record, event="completed", action="merge_pr", detail=f"merged {merge_sha[:12]}")
    return "completed", tree_msg


def _step_push_tag(
    state_dir: Path,
    repo_resolved: Path,
    record: dict[str, Any],
    op: dict[str, Any],
    *,
    recheck: Callable[[], Any],
    adapter: Any,
) -> tuple[str, str]:
    grant = record["grant"]
    repo_slug = grant["repo"]
    remote = grant.get("remote", "origin")
    tag = str(grant["tag"])
    target_branch = str(grant["target_branch"])
    target_sha = str(record["effective_sha"])

    # Runtime implicit release workflow guard (read-only scan of .github/workflows/).
    if "github_release" not in grant["actions"]:
        triggered = detect_tag_triggered_workflows(repo_resolved, tag)
        if triggered:
            op["status"] = "blocked"
            op["error"] = (
                f"Tag '{tag}' triggers repository workflow(s) {', '.join(triggered)}, which requires "
                f"explicit 'github_release' permission in the owner grant"
            )
            op["updated_at"] = _utc_now()
            return "blocked", op["error"]

    adapter.verify_remote_repo(repo_resolved, remote, repo_slug)
    tstate = adapter.get_tag_state(repo_slug, tag)

    if tstate.get("exists"):
        if tstate.get("sha") == target_sha:
            op["status"] = "completed"
            op["url"] = tstate.get("url") or f"https://github.com/{repo_slug}/releases/tag/{tag}"
            op["evidence"] = {"tag": tag, "sha": target_sha}
            op["error"] = None
            op["updated_at"] = _utc_now()
            _persist(state_dir, record, event="reconciled_completed", action="push_tag", detail=f"{tag}@{target_sha[:12]}")
            return "completed", f"Tag {tag} verified on remote"
        op["status"] = "blocked"
        op["error"] = f"Tag '{tag}' already exists pointing to {tstate.get('sha')}, expected {target_sha}"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    if op["status"] in ("intent_recorded", "uncertain"):
        op["status"] = "uncertain"
        op["error"] = (
            f"Previous push_tag intent for '{tag}' ({target_sha[:12]}) is not visible on remote; "
            f"refusing to repeat uncertain tag push"
        )
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    # Ensure target_sha is on target_branch before tagging.
    if not adapter.is_ancestor(repo_slug, target_sha, target_branch):
        op["status"] = "blocked"
        op["error"] = f"Commit {target_sha[:12]} is not an ancestor of target branch '{target_branch}'"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    _invoke_recheck(recheck)
    op["status"] = "intent_recorded"
    op["updated_at"] = _utc_now()
    _persist(state_dir, record, event="intent_recorded", action="push_tag", detail=f"{tag}@{target_sha[:12]}")

    try:
        adapter.push_tag(repo_resolved, remote, target_sha, tag)
    except Exception as exc:
        err = scrub_secrets(str(exc))
        try:
            after = adapter.get_tag_state(repo_slug, tag)
            if after.get("exists") and after.get("sha") == target_sha:
                op["status"] = "completed"
                op["url"] = after.get("url") or f"https://github.com/{repo_slug}/releases/tag/{tag}"
                op["evidence"] = {"tag": tag, "sha": target_sha, "recovered_after_error": True}
                op["error"] = None
                op["updated_at"] = _utc_now()
                _persist(state_dir, record, event="recovered_completed", action="push_tag", detail=f"{tag}@{target_sha[:12]}")
                return "completed", f"Tag {tag} reconciled after error"
        except Exception:
            pass
        op["status"] = "uncertain"
        op["error"] = f"push_tag failed with uncertain outcome: {err}"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    op["status"] = "completed"
    op["url"] = f"https://github.com/{repo_slug}/releases/tag/{tag}"
    op["evidence"] = {"tag": tag, "sha": target_sha}
    op["error"] = None
    op["updated_at"] = _utc_now()
    _persist(state_dir, record, event="completed", action="push_tag", detail=f"{tag}@{target_sha[:12]}")
    return "completed", f"Tag {tag} pushed"


def _step_github_release(
    state_dir: Path,
    repo_resolved: Path,
    record: dict[str, Any],
    op: dict[str, Any],
    *,
    recheck: Callable[[], Any],
    adapter: Any,
) -> tuple[str, str]:
    grant = record["grant"]
    repo_slug = grant["repo"]
    tag = str(grant["tag"])
    target_sha = str(record["effective_sha"])

    # Always confirm tag points to the exact verified commit before confirming/creating release.
    tstate = adapter.get_tag_state(repo_slug, tag)
    if not tstate.get("exists"):
        op["status"] = "blocked"
        op["error"] = f"Cannot publish GitHub Release: tag '{tag}' does not exist on remote"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]
    if tstate.get("sha") != target_sha:
        op["status"] = "blocked"
        op["error"] = f"Tag '{tag}' points to {tstate.get('sha')}, expected {target_sha}"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    rel = adapter.get_release(repo_slug, tag, target_sha=target_sha)
    if rel.get("exists"):
        if rel.get("draft"):
            op["status"] = "blocked"
            op["error"] = f"Draft GitHub Release already exists for '{tag}'; refusing to overwrite draft"
            op["updated_at"] = _utc_now()
            return "blocked", op["error"]
        op["status"] = "completed"
        op["url"] = rel.get("url") or f"https://github.com/{repo_slug}/releases/tag/{tag}"
        op["evidence"] = {"tag": tag, "sha": target_sha}
        op["error"] = None
        op["updated_at"] = _utc_now()
        _persist(state_dir, record, event="completed", action="github_release", detail=f"release {tag}")
        return "completed", f"GitHub Release {tag} confirmed"

    wf_status = str(rel.get("workflow_status") or "").lower()
    if wf_status in ("queued", "in_progress", "expected_pending"):
        op["status"] = "waiting"
        op["updated_at"] = _utc_now()
        msg = f"Waiting for GitHub Release workflow to publish '{tag}'"
        _persist(state_dir, record, event="waiting", action="github_release", detail=msg)
        return "waiting", msg
    if wf_status == "failed":
        op["status"] = "blocked"
        op["error"] = f"GitHub Release workflow failed for tag '{tag}'; inspect logs before retrying"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    # If the repository has a tag-triggered release workflow and we just pushed the tag,
    # wait for the workflow rather than racing it with a direct release creation call.
    if detect_tag_triggered_workflows(repo_resolved, tag) and wf_status != "none":
        op["status"] = "waiting"
        op["updated_at"] = _utc_now()
        msg = f"Waiting for tag-triggered GitHub Release workflow for '{tag}'"
        _persist(state_dir, record, event="waiting", action="github_release", detail=msg)
        return "waiting", msg

    if op["status"] in ("intent_recorded", "uncertain"):
        op["status"] = "uncertain"
        op["error"] = (
            f"Previous github_release intent for '{tag}' not observed; refusing to repeat uncertain release creation"
        )
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    _invoke_recheck(recheck)
    op["status"] = "intent_recorded"
    op["updated_at"] = _utc_now()
    _persist(state_dir, record, event="intent_recorded", action="github_release", detail=f"{tag}@{target_sha[:12]}")

    try:
        created = adapter.create_release(repo_slug, tag, target_sha)
    except Exception as exc:
        err = scrub_secrets(str(exc))
        try:
            after = adapter.get_release(repo_slug, tag, target_sha=target_sha)
            if after.get("exists") and not after.get("draft"):
                op["status"] = "completed"
                op["url"] = after.get("url") or f"https://github.com/{repo_slug}/releases/tag/{tag}"
                op["evidence"] = {"tag": tag, "sha": target_sha, "recovered_after_error": True}
                op["error"] = None
                op["updated_at"] = _utc_now()
                _persist(state_dir, record, event="recovered_completed", action="github_release", detail=f"release {tag}")
                return "completed", f"GitHub Release {tag} reconciled after error"
        except Exception:
            pass
        op["status"] = "uncertain"
        op["error"] = f"github_release failed with uncertain outcome: {err}"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    op["status"] = "completed"
    op["url"] = created.get("url") or f"https://github.com/{repo_slug}/releases/tag/{tag}"
    op["evidence"] = {"tag": tag, "sha": target_sha}
    op["error"] = None
    op["updated_at"] = _utc_now()
    _persist(state_dir, record, event="completed", action="github_release", detail=f"release {tag}")
    return "completed", f"GitHub Release {tag} published"


def _step_testflight_upload(
    state_dir: Path,
    checkout_roots: list[Path],
    record: dict[str, Any],
    op: dict[str, Any],
    *,
    recheck: Callable[[], Any],
    adapter: Any,
) -> tuple[str, str]:
    grant = record["grant"]
    bundle_id = str(grant["bundle_id"])
    team_id = str(grant["team_id"])
    version = str(grant["version"])
    build = str(grant["build"])
    art = grant["artifact"]
    artifact_path = Path(art["path"])
    provenance_path = Path(art["provenance_path"])
    expected_sha256 = str(art["sha256"])

    # 1) ALWAYS reconcile against App Store Connect FIRST (prevents duplicate upload on restart!).
    bstate = adapter.get_testflight_build(bundle_id, version, build)
    if bstate.get("exists") and expected_sha256 == "attested" and not (op.get("evidence") or {}).get("provenance_verified"):
        op.update(status="blocked", error="Build number already exists without a recorded signed upload",
                  updated_at=_utc_now())
        return "blocked", op["error"]
    if bstate.get("exists"):
        pstate = str(bstate.get("processing_state") or "UNKNOWN").upper()
        build_id = str(bstate.get("build_id") or "")
        url = bstate.get("url")
        if url:
            op["url"] = url
        if pstate == "VALID":
            # Ensure local artifact provenance matches what we are confirming if not yet verified.
            if not (op.get("evidence") or {}).get("provenance_verified"):
                try:
                    prov_info = adapter.verify_testflight_artifact(
                        artifact_path=artifact_path,
                        expected_sha256=expected_sha256,
                        provenance_path=provenance_path,
                        checkout_roots=checkout_roots,
                        expected_head=record["head"],
                        expected_effective_sha=record["effective_sha"],
                        expected_tree_sha=record["effective_tree_sha"],
                        expected_bundle_id=bundle_id,
                        expected_team_id=team_id,
                        expected_version=version,
                        expected_build=build,
                    )
                except Exception as exc:
                    op["status"] = "blocked"
                    op["error"] = f"Artifact provenance verification failed: {scrub_secrets(str(exc))}"
                    op["updated_at"] = _utc_now()
                    return "blocked", op["error"]
                op["evidence"] = {
                    **dict(op.get("evidence") or {}),
                    "provenance_verified": True,
                    "artifact_sha256": prov_info.get("artifact_sha256", expected_sha256),
                    "commit": prov_info.get("commit"),
                    "tree_sha": prov_info.get("tree_sha"),
                }
            op["status"] = "completed"
            op["evidence"] = {
                **dict(op.get("evidence") or {}),
                "build_id": build_id,
                "processing_state": "VALID",
                "version": version,
                "build": build,
                "internal_only": True,
            }
            op["error"] = None
            op["updated_at"] = _utc_now()
            _persist(state_dir, record, event="completed", action="testflight_upload", detail=f"{version} ({build}) VALID")
            return "completed", f"TestFlight build {version} ({build}) is VALID"
        if pstate in ("INVALID", "FAILED"):
            op["status"] = "blocked"
            op["error"] = f"TestFlight build {version} ({build}) failed Apple processing (state={pstate})"
            op["updated_at"] = _utc_now()
            return "blocked", op["error"]
        # Build exists and is still PROCESSING / WAITING -> never re-upload!
        op["status"] = "waiting"
        op["evidence"] = {
            **dict(op.get("evidence") or {}),
            "build_id": build_id,
            "processing_state": pstate,
            "version": version,
            "build": build,
        }
        op["updated_at"] = _utc_now()
        msg = f"Waiting for App Store Connect processing of build {version} ({build}) (state={pstate}); will not re-upload"
        _persist(state_dir, record, event="waiting", action="testflight_upload", detail=msg)
        return "waiting", msg

    # 2) Build is NOT yet visible in App Store Connect.
    if op["status"] == "waiting":
        # Upload was already acknowledged earlier; Apple simply hasn't indexed the build yet.
        # NEVER re-upload the IPA!
        msg = (
            f"Uploaded build {version} ({build}) is not yet listed by App Store Connect; "
            f"waiting for Apple indexing (will not re-upload IPA)"
        )
        _persist(state_dir, record, event="waiting", action="testflight_upload", detail=msg)
        return "waiting", msg

    if op["status"] in ("intent_recorded", "uncertain"):
        # Crash/error happened during upload without ack, and Apple does not list the build.
        # NEVER blindly repeat an uncertain IPA upload!
        op["status"] = "uncertain"
        op["error"] = (
            f"Previous TestFlight upload intent for {version} ({build}) had an uncertain outcome and "
            f"Apple does not list the build; refusing to re-upload automatically"
        )
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    if expected_sha256 == "attested" and not (artifact_path.exists() and provenance_path.exists()):
        # No upload intent yet. Wait for the trusted builder to publish its signed manifest last.
        return "waiting", "Waiting for a signed build of the verified commit"
    # 3) Pre-upload verification of trusted prebuilt artifact + attested provenance (BEFORE intent!).
    try:
        prov_info = adapter.verify_testflight_artifact(
            artifact_path=artifact_path,
            expected_sha256=expected_sha256,
            provenance_path=provenance_path,
            checkout_roots=checkout_roots,
            expected_head=record["head"],
            expected_effective_sha=record["effective_sha"],
            expected_tree_sha=record["effective_tree_sha"],
            expected_bundle_id=bundle_id,
            expected_team_id=team_id,
            expected_version=version,
            expected_build=build,
        )
    except Exception as exc:
        op["status"] = "blocked"
        op["error"] = f"Prebuilt artifact verification failed: {scrub_secrets(str(exc))}"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    op["evidence"] = {
        "provenance_verified": True,
        "artifact_sha256": prov_info.get("artifact_sha256", expected_sha256),
        "commit": prov_info.get("commit"),
        "tree_sha": prov_info.get("tree_sha"),
        "internal_only": True,
    }

    _invoke_recheck(recheck)
    op["status"] = "intent_recorded"
    op["updated_at"] = _utc_now()
    _persist(state_dir, record, event="intent_recorded", action="testflight_upload", detail=f"{version} ({build})")

    try:
        adapter.upload_testflight(
            artifact_path,
            bundle_id=bundle_id,
            team_id=team_id,
            version=version,
            build=build,
            internal_only=True,
        )
    except Exception as exc:
        err = scrub_secrets(str(exc))
        # Reconcile once in case Apple already received the build before transport error.
        try:
            after = adapter.get_testflight_build(bundle_id, version, build)
            if after.get("exists"):
                pstate = str(after.get("processing_state") or "UNKNOWN").upper()
                op["url"] = after.get("url") or op.get("url")
                if pstate == "VALID":
                    op["status"] = "completed"
                    op["evidence"]["build_id"] = after.get("build_id")
                    op["evidence"]["processing_state"] = "VALID"
                    op["error"] = None
                    op["updated_at"] = _utc_now()
                    _persist(state_dir, record, event="recovered_completed", action="testflight_upload", detail=f"{version} ({build}) VALID")
                    return "completed", f"TestFlight build {version} ({build}) reconciled as VALID"
                if pstate in ("PROCESSING", "WAITING"):
                    op["status"] = "waiting"
                    op["evidence"]["build_id"] = after.get("build_id")
                    op["evidence"]["processing_state"] = pstate
                    op["updated_at"] = _utc_now()
                    msg = f"TestFlight build {version} ({build}) found in state={pstate} after upload error; waiting"
                    _persist(state_dir, record, event="waiting", action="testflight_upload", detail=msg)
                    return "waiting", msg
        except Exception:
            pass
        op["status"] = "uncertain"
        op["error"] = f"testflight_upload failed with uncertain outcome: {err}"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    # Upload acknowledged -> record durable `waiting` state FIRST (sending to Apple is intermediate!).
    op["status"] = "waiting"
    op["evidence"]["uploaded_at"] = _utc_now()
    op["updated_at"] = _utc_now()
    _persist(state_dir, record, event="uploaded_waiting", action="testflight_upload", detail=f"{version} ({build})")

    # Immediately reconcile once in case Apple already reports VALID.
    after = adapter.get_testflight_build(bundle_id, version, build)
    if after.get("exists"):
        pstate = str(after.get("processing_state") or "UNKNOWN").upper()
        op["url"] = after.get("url") or op.get("url")
        op["evidence"]["build_id"] = after.get("build_id")
        op["evidence"]["processing_state"] = pstate
        if pstate == "VALID":
            op["status"] = "completed"
            op["error"] = None
            op["updated_at"] = _utc_now()
            _persist(state_dir, record, event="completed", action="testflight_upload", detail=f"{version} ({build}) VALID")
            return "completed", f"TestFlight build {version} ({build}) uploaded and VALID"
        if pstate in ("INVALID", "FAILED"):
            op["status"] = "blocked"
            op["error"] = f"TestFlight build {version} ({build}) rejected by Apple (state={pstate})"
            op["updated_at"] = _utc_now()
            return "blocked", op["error"]
        msg = f"Waiting for App Store Connect processing of build {version} ({build}) (state={pstate})"
        _persist(state_dir, record, event="waiting", action="testflight_upload", detail=msg)
        return "waiting", msg

    msg = f"Uploaded build {version} ({build}) to Apple; waiting for App Store Connect to list build as VALID"
    return "waiting", msg


def _step_testflight_group(
    state_dir: Path,
    record: dict[str, Any],
    op: dict[str, Any],
    *,
    recheck: Callable[[], Any],
    adapter: Any,
) -> tuple[str, str]:
    grant = record["grant"]
    bundle_id = str(grant["bundle_id"])
    version = str(grant["version"])
    build = str(grant["build"])
    group_name = str(grant["group"])

    # 1) Resolve beta group and FAIL CLOSED if missing or external!
    grp = adapter.get_testflight_group(bundle_id, group_name)
    if not grp.get("exists") or not grp.get("group_id"):
        op["status"] = "blocked"
        op["error"] = f"TestFlight group '{group_name}' not found for {bundle_id}"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]
    if grp.get("is_internal") is not True:
        op["status"] = "blocked"
        op["error"] = f"Refusing external TestFlight group '{group_name}'; internal groups ONLY"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    group_id = str(grp["group_id"])
    if grp.get("url"):
        op["url"] = grp["url"]

    # 2) Confirm exact build is VALID in App Store Connect.
    bstate = adapter.get_testflight_build(bundle_id, version, build)
    if not bstate.get("exists"):
        op["status"] = "waiting"
        op["updated_at"] = _utc_now()
        msg = f"Waiting for build {version} ({build}) to appear in App Store Connect before assigning '{group_name}'"
        _persist(state_dir, record, event="waiting", action="testflight_group", detail=msg)
        return "waiting", msg
    pstate = str(bstate.get("processing_state") or "UNKNOWN").upper()
    build_id = str(bstate.get("build_id") or "")
    if pstate in ("INVALID", "FAILED"):
        op["status"] = "blocked"
        op["error"] = f"Build {version} ({build}) failed Apple processing (state={pstate})"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]
    if pstate != "VALID" or not build_id:
        op["status"] = "waiting"
        op["updated_at"] = _utc_now()
        msg = f"Waiting for build {version} ({build}) to become VALID (state={pstate}) before assigning '{group_name}'"
        _persist(state_dir, record, event="waiting", action="testflight_group", detail=msg)
        return "waiting", msg

    # 3) Reconcile exact group membership BEFORE mutating (or after restart / conflict!).
    if adapter.is_build_in_group(bundle_id, group_id, build_id, version, build):
        op["status"] = "completed"
        op["evidence"] = {
            "group_id": group_id,
            "group_name": group_name,
            "internal_only": True,
            "build_id": build_id,
            "version": version,
            "build": build,
            "membership_confirmed": True,
        }
        op["error"] = None
        op["updated_at"] = _utc_now()
        _persist(state_dir, record, event="completed", action="testflight_group", detail=f"{version} ({build}) in '{group_name}'")
        return "completed", f"Confirmed build {version} ({build}) access in internal group '{group_name}'"

    # Not yet confirmed in group.
    if op["status"] == "waiting":
        # Assignment was already accepted earlier (or waiting for Apple replication after 404).
        if not (op.get("evidence") or {}).get("replication_lag_retry"):
            msg = f"Waiting for App Store Connect to confirm build {version} ({build}) membership in '{group_name}'"
            _persist(state_dir, record, event="waiting", action="testflight_group", detail=msg)
            return "waiting", msg
        # Specific Apple 404 missing-build replication lag explicitly did not mutate; allow clean retry.
        op["evidence"].pop("replication_lag_retry", None)
        op["status"] = "pending"

    if op["status"] in ("intent_recorded", "uncertain"):
        op["status"] = "uncertain"
        op["error"] = (
            f"Previous testflight_group assignment intent for {version} ({build}) -> '{group_name}' "
            f"is not confirmed in group membership; refusing to repeat uncertain mutation"
        )
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    _invoke_recheck(recheck)
    op["status"] = "intent_recorded"
    op["updated_at"] = _utc_now()
    _persist(state_dir, record, event="intent_recorded", action="testflight_group", detail=f"{build_id}->{group_id}")

    try:
        ares = adapter.assign_testflight_group(bundle_id, group_id, build_id)
    except Exception as exc:
        err = scrub_secrets(str(exc))
        try:
            if adapter.is_build_in_group(bundle_id, group_id, build_id, version, build):
                op["status"] = "completed"
                op["evidence"] = {
                    "group_id": group_id,
                    "group_name": group_name,
                    "internal_only": True,
                    "build_id": build_id,
                    "version": version,
                    "build": build,
                    "membership_confirmed": True,
                    "recovered_after_error": True,
                }
                op["error"] = None
                op["updated_at"] = _utc_now()
                _persist(state_dir, record, event="recovered_completed", action="testflight_group", detail=f"{version} ({build}) in '{group_name}'")
                return "completed", f"Confirmed build {version} ({build}) in internal group '{group_name}' after error"
        except Exception:
            pass
        op["status"] = "uncertain"
        op["error"] = f"testflight_group assignment failed with uncertain outcome: {err}"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    astatus = str(ares.get("status") or "").lower()
    if ares.get("url"):
        op["url"] = ares["url"]

    if astatus == "replication_lag":
        # Specific Apple 404 `'builds' with id '<build_id>'` right after VALID: no mutation occurred.
        op["status"] = "waiting"
        op["evidence"] = {**dict(op.get("evidence") or {}), "replication_lag_retry": True, "build_id": build_id}
        op["updated_at"] = _utc_now()
        msg = f"Waiting for App Store Connect to replicate build {version} ({build}) to betaGroups endpoint"
        _persist(state_dir, record, event="waiting", action="testflight_group", detail=msg)
        return "waiting", msg

    # Both normal assignment AND 409 conflict MUST confirm exact build membership!
    confirmed = adapter.is_build_in_group(bundle_id, group_id, build_id, version, build)
    if confirmed:
        op["status"] = "completed"
        op["evidence"] = {
            "group_id": group_id,
            "group_name": group_name,
            "internal_only": True,
            "build_id": build_id,
            "version": version,
            "build": build,
            "membership_confirmed": True,
            "already_assigned": astatus == "conflict",
        }
        op["error"] = None
        op["updated_at"] = _utc_now()
        _persist(state_dir, record, event="completed", action="testflight_group", detail=f"{version} ({build}) in '{group_name}'")
        return "completed", f"Confirmed build {version} ({build}) access in internal group '{group_name}'"

    if astatus == "conflict":
        # 409 conflict WITHOUT verified membership is a hard failure (matches distribute_testflight.py).
        op["status"] = "blocked"
        op["error"] = f"ASC assignment conflict (HTTP 409) without verified group membership for '{group_name}'"
        op["updated_at"] = _utc_now()
        return "blocked", op["error"]

    # Assignment succeeded (200/201/204), waiting for Apple group filter replication.
    op["status"] = "waiting"
    op["evidence"] = {
        "group_id": group_id,
        "group_name": group_name,
        "internal_only": True,
        "build_id": build_id,
        "membership_confirmed": False,
    }
    op["updated_at"] = _utc_now()
    msg = f"Assigned build {version} ({build}) to '{group_name}'; waiting for Apple membership confirmation"
    _persist(state_dir, record, event="waiting", action="testflight_group", detail=msg)
    return "waiting", msg


# ---------------------------------------------------------------------------
# Main `advance` Entry Point
# ---------------------------------------------------------------------------


def advance(
    state: Path,
    repo: Path,
    head: str,
    grant: dict[str, Any],
    *,
    recheck: Callable[[], Any],
    adapter: DeliveryAdapter | Any = None,
) -> dict[str, Any]:
    """Advance trusted delivery using durable operation intent and reconciliation.

    Caller MUST enforce verified candidate & owner authority before calling
    `advance()`, and `recheck()` MUST raise on revocation or deadline timeout.
    """
    if not callable(recheck):
        raise TypeError("recheck must be a callable")

    normalized_grant = validate_grant(grant)
    repo_resolved, checkout_roots, git_exe = _git_checkout_roots(Path(repo))
    state_dir = _validate_trusted_state_dir(Path(state), checkout_roots)
    verified_head, head_tree_sha = _resolve_local_commit_and_tree(git_exe, repo_resolved, head)
    grant_digest = _grant_digest(normalized_grant)

    with _state_lock(state_dir):
        record = _read_state_file(state_dir)
        if record is None:
            record = _new_record(verified_head, head_tree_sha, normalized_grant)
            _persist(state_dir, record, event="initialized", detail=f"head={verified_head[:12]}")
        else:
            # Never auto-restore a revoked delivery state!
            if record.get("revoked"):
                record["status"] = "blocked"
                record["next_action"] = (
                    f"Delivery authority was revoked ({record.get('blocked_reason') or 'revoked'}); "
                    f"owner must issue a new authorization in a fresh state"
                )
                _persist(state_dir, record, event="revoked_blocked", detail=record["next_action"])
                return _result(record)

            # Reject candidate SHA or grant scope drift against initialized durable state.
            if record.get("head") != verified_head:
                record["status"] = "blocked"
                record["blocked_reason"] = (
                    f"Candidate head changed from {record.get('head')} to {verified_head}; "
                    f"prior evidence is invalidated and a new verified delivery state is required"
                )
                record["next_action"] = record["blocked_reason"]
                _persist(state_dir, record, event="head_mismatch_blocked", detail=record["blocked_reason"])
                return _result(record)

            if record.get("grant_digest") != grant_digest:
                record["status"] = "blocked"
                record["blocked_reason"] = (
                    "Delivery grant differs from initialized owner mandate; "
                    "cannot expand or alter scope without a new owner approval"
                )
                record["next_action"] = record["blocked_reason"]
                _persist(state_dir, record, event="grant_mismatch_blocked", detail=record["blocked_reason"])
                return _result(record)

        # Check live authority / timeout at entry before making any progress claim or external call.
        try:
            _invoke_recheck(recheck)
        except _RecheckBlocked as rb:
            record["status"] = "blocked"
            if not rb.is_timeout:
                record["revoked"] = True
                record["blocked_reason"] = f"revoked: {rb.reason}"
                record["next_action"] = (
                    f"Authority revoked ({rb.reason}); halted all further delivery mutations. "
                    f"Prior confirmed effects remain visible."
                )
            else:
                record["blocked_reason"] = f"timeout: {rb.reason}"
                record["next_action"] = (
                    f"Delivery deadline reached ({rb.reason}); paused before further mutations. "
                    f"Owner decision required."
                )
            _persist(state_dir, record, event="recheck_blocked", detail=record["blocked_reason"])
            return _result(record)

        actions = list(normalized_grant.get("actions") or [])
        if not actions:
            record["status"] = "completed"
            record["next_action"] = "none"
            record["blocked_reason"] = None
            _persist(state_dir, record, event="completed", detail="local-only grant completed")
            return _result(record)

        # Already completed idempotent fast-path.
        if record.get("status") == "completed" and all(
            (record["operations"].get(a) or {}).get("status") == "completed" for a in actions
        ):
            record["next_action"] = "none"
            return _result(record)

        # Resolve production adapter when caller didn't inject one.
        active_adapter = adapter
        if active_adapter is None:
            try:
                active_adapter = load_host_adapter(
                    checkout_roots=checkout_roots,
                    need_github=bool(set(actions) & GITHUB_ACTIONS),
                    need_testflight=bool(set(actions) & TESTFLIGHT_ACTIONS),
                    need_testflight_upload=("testflight_upload" in actions),
                )
            except Exception as exc:
                record["status"] = "blocked"
                record["blocked_reason"] = f"adapter configuration error: {scrub_secrets(str(exc))}"
                record["next_action"] = record["blocked_reason"]
                _persist(state_dir, record, event="adapter_error", detail=record["blocked_reason"])
                return _result(record)

        # Execute/reconcile authorized actions in canonical order.
        for action in actions:
            op = record["operations"][action]
            if op["status"] == "completed":
                continue

            try:
                if action == "push_branch":
                    step_status, step_msg = _step_push_branch(
                        state_dir, repo_resolved, record, op, recheck=recheck, adapter=active_adapter
                    )
                elif action == "open_pr":
                    step_status, step_msg = _step_open_pr(
                        state_dir, record, op, recheck=recheck, adapter=active_adapter
                    )
                elif action == "merge_pr":
                    step_status, step_msg = _step_merge_pr(
                        state_dir, record, op, recheck=recheck, adapter=active_adapter
                    )
                elif action == "push_tag":
                    step_status, step_msg = _step_push_tag(
                        state_dir, repo_resolved, record, op, recheck=recheck, adapter=active_adapter
                    )
                elif action == "github_release":
                    step_status, step_msg = _step_github_release(
                        state_dir, repo_resolved, record, op, recheck=recheck, adapter=active_adapter
                    )
                elif action == "testflight_upload":
                    step_status, step_msg = _step_testflight_upload(
                        state_dir, checkout_roots, record, op, recheck=recheck, adapter=active_adapter
                    )
                elif action == "testflight_group":
                    step_status, step_msg = _step_testflight_group(
                        state_dir, record, op, recheck=recheck, adapter=active_adapter
                    )
                else:  # pragma: no cover - guarded by validate_grant
                    raise ValueError(f"unsupported action: {action}")
            except _RecheckBlocked as rb:
                record["status"] = "blocked"
                if not rb.is_timeout:
                    record["revoked"] = True
                    record["blocked_reason"] = f"revoked before {action}: {rb.reason}"
                    record["next_action"] = (
                        f"Authority revoked before '{action}' ({rb.reason}); halted all further mutations. "
                        f"Prior confirmed effects remain visible."
                    )
                else:
                    record["blocked_reason"] = f"timeout before {action}: {rb.reason}"
                    record["next_action"] = (
                        f"Delivery deadline reached before '{action}' ({rb.reason}); paused. "
                        f"Owner decision required."
                    )
                _persist(state_dir, record, event="recheck_blocked", action=action, detail=record["blocked_reason"])
                return _result(record)
            except Exception as exc:
                err = scrub_secrets(str(exc))
                op["status"] = "blocked"
                op["error"] = err
                op["updated_at"] = _utc_now()
                record["status"] = "blocked"
                record["blocked_reason"] = f"{action} failed: {err}"
                record["next_action"] = record["blocked_reason"]
                _persist(state_dir, record, event="blocked", action=action, detail=err)
                return _result(record)

            if step_status == "waiting":
                record["status"] = "waiting"
                record["blocked_reason"] = None
                record["next_action"] = step_msg
                _persist(state_dir, record, event="waiting", action=action, detail=step_msg)
                return _result(record)
            if step_status == "blocked":
                record["status"] = "blocked"
                record["blocked_reason"] = step_msg
                record["next_action"] = step_msg
                _persist(state_dir, record, event="blocked", action=action, detail=step_msg)
                return _result(record)

        record["status"] = "completed"
        record["blocked_reason"] = None
        record["next_action"] = "none"
        _persist(state_dir, record, event="completed", detail="all granted delivery actions confirmed")
        return _result(record)


# ---------------------------------------------------------------------------
# CLI Usage Interface
# ---------------------------------------------------------------------------


def _load_json_arg(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("{"):
        parsed = json.loads(text)
    else:
        p = Path(text).expanduser()
        parsed = json.loads(read_regular_file_bytes(p, label="grant file", max_bytes=256 * 1024).decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("grant JSON must be an object")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="nestra_ship.py",
        description="Nestra v0.30 Trusted Delivery Engine (GitHub & Internal TestFlight).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate-grant", help="Validate and print a normalized delivery grant JSON.")
    p_val.add_argument("--grant", required=True, help="Grant JSON string or path to JSON file.")

    p_snap = sub.add_parser("snapshot", help="Read-only inspection of a durable delivery state directory.")
    p_snap.add_argument("--state", required=True, type=Path, help="Trusted state directory outside repo checkout.")

    p_adv = sub.add_parser("advance", help="Advance one durable delivery step with production host adapters.")
    p_adv.add_argument("--state", required=True, type=Path, help="Trusted state directory outside repo checkout.")
    p_adv.add_argument("--repo", required=True, type=Path, help="Target git repository checkout path.")
    p_adv.add_argument("--head", required=True, help="Verified 40-char candidate commit SHA.")
    p_adv.add_argument("--grant", required=True, help="Grant JSON string or path to JSON file.")
    p_adv.add_argument("--config", type=Path, default=None, help="Host ship config JSON (default ~/.nestra/ship.json).")
    p_adv.add_argument("--deadline-epoch", type=float, default=None, help="Optional Unix epoch deadline for recheck().")
    p_adv.add_argument("--revocation-file", type=Path, default=None, help="Optional host file whose existence revokes authority.")

    p_att = sub.add_parser("attest-artifact", help="Create a signed provenance attestation for a prebuilt IPA.")
    p_att.add_argument("--artifact", required=True, type=Path)
    p_att.add_argument("--provenance-out", required=True, type=Path)
    p_att.add_argument("--commit", required=True)
    p_att.add_argument("--tree-sha", required=True)
    p_att.add_argument("--bundle-id", required=True)
    p_att.add_argument("--team-id", required=True)
    p_att.add_argument("--version", required=True)
    p_att.add_argument("--build", required=True)
    p_att.add_argument("--key", required=True, type=Path)
    p_att.add_argument("--alg", default="ES256", choices=["ES256", "HMAC-SHA256"])
    p_att.add_argument("--key-id", default="host-builder")

    args = parser.parse_args(argv)

    try:
        if args.command == "validate-grant":
            norm = validate_grant(_load_json_arg(args.grant))
            print(json.dumps(norm, indent=2, sort_keys=True, ensure_ascii=False))
            return 0

        if args.command == "snapshot":
            snap = snapshot(args.state)
            print(json.dumps(snap, indent=2, sort_keys=True, ensure_ascii=False))
            return 0

        if args.command == "advance":
            grant_obj = validate_grant(_load_json_arg(args.grant))
            actions = set(grant_obj.get("actions") or [])
            _, roots, _ = _git_checkout_roots(args.repo)
            adapter = None
            if actions:
                adapter = load_host_adapter(
                    config_path=args.config,
                    checkout_roots=roots,
                    need_github=bool(actions & GITHUB_ACTIONS),
                    need_testflight=bool(actions & TESTFLIGHT_ACTIONS),
                    need_testflight_upload=("testflight_upload" in actions),
                )

            def _recheck() -> None:
                if args.revocation_file is not None and args.revocation_file.expanduser().exists():
                    raise PermissionError(f"revocation marker present: {args.revocation_file}")
                if args.deadline_epoch is not None and time.time() >= float(args.deadline_epoch):
                    raise TimeoutError("delivery deadline exceeded")

            res = advance(args.state, args.repo, args.head, grant_obj, recheck=_recheck, adapter=adapter)
            print(json.dumps(res, indent=2, sort_keys=True, ensure_ascii=False))
            return 0 if res["status"] != "blocked" else 1

        if args.command == "attest-artifact":
            rec = sign_artifact_provenance(
                artifact_path=args.artifact,
                commit=args.commit,
                tree_sha=args.tree_sha,
                bundle_id=args.bundle_id,
                team_id=args.team_id,
                version=args.version,
                build=args.build,
                key_path=args.key,
                alg=args.alg,
                key_id=args.key_id,
            )
            reject_symlink_chain(args.provenance_out, label="provenance output")
            args.provenance_out.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_json(args.provenance_out, rec)
            print(json.dumps({"ok": True, "provenance_path": str(args.provenance_out), "artifact_sha256": rec["artifact_sha256"]}))
            return 0
    except Exception as exc:
        print(f"ERROR: {scrub_secrets(str(exc))}", file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
