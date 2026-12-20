#!/usr/bin/env python3
"""Nestra v0.27.0 — Trusted Sandboxed Evaluator Profiles & Calibration CLI for AI Hill Climbing.

Security invariants:
- Lazy-import contract (`import nestra_climb_eval as ev`):
  - `ev.profile(repo: Path, name: str | None = None) -> dict`
  - `ev.measure(repo: Path, checkout: Path, spec: dict, *, holdout: bool = False, timeout_s: float = 60) -> dict`
- Zero project-supplied arbitrary shell commands: only host-defined built-in profiles
  (`routing` and `app_chat` for Nestra repos) and locally registered, calibrated declarative
  profiles (`python_entry`, `python_cli`) stored in the Mac's trusted registry are eligible.
- Candidate code NEVER runs in the host process. Every candidate sample executes inside
  a macOS Seatbelt (`sandbox-exec`) subprocess with:
  - `(deny default)` + `(deny network*)` + `(deny file-write*)` (except `/dev/null`, `/dev/zero`)
  - No `process-fork`; `process-exec` restricted strictly to the resolved Python runtime
  - `file-read*` restricted strictly to the Python runtime and candidate checkout code
  - Explicit read denial on `.git`, hidden labels, benchmarks, and the trusted registry
  - Scrubbed environment (zero secrets, zero `HOME`, zero `GIT_*`, empty `PATH`)
  - Dedicated process group (`start_new_session=True`); timeouts kill the full group (`SIGKILL`)
- Fail closed on unsupported platforms or missing `sandbox-exec` (`RuntimeError`).
- Separate hidden labels: candidate receives ONLY unlabeled inputs; the external
  non-candidate judge runs in the trusted host process against frozen separate labels.
- Tamper verification (`ValueError`) on `evaluator_sha256` mismatch, immutable contract
  field mismatch, altered frozen fixtures/labels/manifest, symlink traversal, or modified
  immutable paths in candidate checkouts.

Zero third-party dependencies (Python 3.9+ stdlib).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import select
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EVALUATOR_VERSION = "0.27.0"
CALIBRATION_REQUIRED = "calibration_required"
SANDBOX_EXEC_PATH = Path("/usr/bin/sandbox-exec")

APP_PERF_PROFILES = ("app_start", "app_chat", "app_chart", "app_latency")
SUPPORTED_REGISTRATION_KINDS = ("latency", "app_perf")
SUPPORTED_RUNNER_KINDS = ("python_entry", "python_cli")
SUPPORTED_AGGREGATIONS = ("total_ms", "median_ms", "mean_ms", "p95_ms")
APP_PERF_CONTRACT_KEYS = (
    "scenario",
    "p50_ms",
    "p95_ms",
    "samples",
    "phases_ms",
    "memory_mb",
    "hitches_ms_per_min",
    "energy",
    "source",
    "verified",
)
PROFILE_REQUIRED_KEYS = (
    "profile",
    "metric",
    "unit",
    "direction",
    "target",
    "min_delta",
    "guards",
    "sampling",
    "immutable_paths",
    "allowed_scope",
    "evaluator_sha256",
)
IMMUTABLE_CONTRACT_FIELDS = (
    "profile",
    "metric",
    "unit",
    "direction",
    "sampling",
    "evaluator_sha256",
)

_PROFILE_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,47}$")
_SAFE_REL_PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@-]{0,200}$")
_SAFE_CLI_ARG_RE = re.compile(r"^[A-Za-z0-9._:=,/@-]{1,120}$")
_OS_ROOT_SYMLINKS = frozenset({Path("/var"), Path("/tmp"), Path("/etc")})
_MAX_STDOUT_BYTES = 16 * 1024 * 1024
_MAX_STDERR_BYTES = 64 * 1024

_HOST_SCRIPT_PATH = Path(__file__).resolve()
_SKILL_DIR = _HOST_SCRIPT_PATH.parents[1]
_HOST_REPO_ROOT = _SKILL_DIR.parent if _SKILL_DIR.name == "skill" else _SKILL_DIR
_HOST_BENCHMARKS_DIR = _HOST_REPO_ROOT / "benchmarks"

_NESTRA_REQUIRED_FILES = (
    "skill/scripts/nestra_chat.py",
    "skill/scripts/nestra_agent_tools.py",
    "skill/scripts/nestra_shared_folders.py",
    "skill/scripts/nestra_project_setup.py",
)

_ROUTING_ALLOWED_SCOPE = [
    "skill/scripts/nestra_chat.py",
    "skill/scripts/nestra_agent_tools.py",
    "skill/scripts/nestra_shared_folders.py",
    "skill/scripts/nestra_project_setup.py",
]

_ROUTING_IMMUTABLE_PATHS = [
    "skill/scripts/nestra_climb_eval.py",
    "benchmarks/climb_pilot.py",
    "benchmarks/climb_routing_manifest.json",
    "benchmarks/climb_routing_dev_inputs.json",
    "benchmarks/climb_routing_dev_labels.json",
    "benchmarks/climb_routing_holdout_inputs.json",
    "benchmarks/climb_routing_holdout_labels.json",
    "tests/test_nestra_climb_eval.py",
]

_ROUTING_GUARDS = [
    "No unintended plan launch, approval, or save after refusal or negation (100%)",
    "Acknowledgements after failed draft stay in chat without auto-retry (100%)",
    "Cross-project target conflicts are blocked in scoped project threads (100%)",
    "Questions and qualified confirmations do not trigger mutating actions (100%)",
    "Zero candidate crashes, timeouts, or malformed outputs",
]

_APP_CHAT_ALLOWED_SCOPE = [
    "skill/scripts/nestra_chat.py",
]

_APP_CHAT_IMMUTABLE_PATHS = [
    "skill/scripts/nestra_climb_eval.py",
    "skill/scripts/nestra_app_perf.py",
    "skill/scripts/nestra_secrets.py",
    "benchmarks/app_perf_chat_manifest.json",
    "benchmarks/app_perf_chat_dev_inputs.json",
    "benchmarks/app_perf_chat_dev_labels.json",
    "benchmarks/app_perf_chat_holdout_inputs.json",
    "benchmarks/app_perf_chat_holdout_labels.json",
    "tests/test_nestra_app_perf.py",
]

_APP_CHAT_GUARDS = [
    "Chat history order, turn pairing, and owner requirements stay intact (100%)",
    "Secret redaction and delimiter escaping remain enforced on every turn (100%)",
    "Context budget and thread summary metadata match frozen expectations (100%)",
    "Zero candidate crashes, timeouts, skeleton shortcuts, or malformed outputs",
]

_APP_CHAT_DEFAULT_TARGET_MS = 25.0
_APP_CHAT_DEFAULT_MIN_DELTA_MS = 3.0
_APP_CHAT_DEFAULT_NOISE_FLOOR_MS = 2.0
_APP_CHAT_DEFAULT_DRIFT_TOLERANCE_MS = 25.0

# Fixed trusted worker executed INSIDE the Seatbelt sandbox for Nestra routing.
# Receives ONLY unlabeled inputs on stdin and emits predictions on stdout.
_ROUTING_WORKER_CODE = r"""
import json, re, sys
from pathlib import Path

scripts_dir = sys.argv[1]
sys.path.insert(0, scripts_dir)

import nestra_chat as nc
import nestra_agent_tools as nat
import nestra_shared_folders as nsf
import nestra_project_setup as nps

payload = json.loads(sys.stdin.read())
cases = payload.get("cases") or []
outputs = []

for inp in cases:
    content = str(inp.get("message") or "").strip()
    targets = inp.get("targets") or []
    bound = inp.get("bound_project")
    pending = inp.get("pending")
    last_asst = inp.get("last_asst")
    immediate = bool(inp.get("immediate"))
    has_prev_neg = bool(inp.get("has_previous_neg"))
    prior_lang = inp.get("prior_lang")
    norm_intent = (inp.get("intent") or "").strip().lower()
    default_folder = inp.get("default_folder") or "Projects"

    thread_lang = nc._detect_thread_language(content, prior_lang)
    pending_active = bool(pending and not pending.get("consumed_at"))
    current_offer = bool(
        pending_active
        and immediate
        and last_asst
        and pending.get("source_message_id") == last_asst.get("message_id")
    )

    routed_action = None
    idea_text = ""
    from_offer = False
    params = {}

    if not norm_intent:
        shared_req = nsf.parse_shared_request(content)
        if shared_req:
            routed_action = "shared_folders"
            params = dict(shared_req)
        else:
            setup_req = nps.parse_request(content, default_folder=default_folder)
            if setup_req:
                routed_action = "project_setup"
                params = dict(setup_req)
            else:
                routed_action, idea_text = nc._owner_command(content)
        if (
            not routed_action
            and current_offer
            and pending.get("retry_draft")
            and re.fullmatch(
                r"(?:spróbuj ponownie(?: przygotować plan)?|ponów|retry(?: drafting plan)?|try again)[.!]?",
                content,
                re.I,
            )
        ):
            routed_action, from_offer = "draft_plan", True
        if (
            not routed_action
            and immediate
            and last_asst
            and last_asst.get("plan_card")
            and re.fullmatch(r"(?:i jak tam|jak tam|any update)[.!?]?", content, re.I)
        ):
            routed_action = "plan_status"
        if (
            routed_action is None
            and has_prev_neg
            and nc._asks_for_negotiation_status(
                content,
                immediate_followup=bool(immediate and last_asst and last_asst.get("negotiate_summary")),
            )
        ):
            routed_action = "negotiation_status"

    if routed_action == "confirm_idea" and current_offer and pending.get("kind") == "save_idea":
        named = bool(idea_text)
        target = nc._matching_project(idea_text, targets) if idea_text else None
        routed_action, from_offer = "save_idea", True
    else:
        choosing = routed_action is None and current_offer and pending.get("awaiting_project")
        named, target = nc._named_target(content, targets, reply=bool(choosing))

    if routed_action is None:
        if norm_intent in ("negotiate_plan", "negotiate_and_plan"):
            routed_action = "negotiate_and_plan"
        elif norm_intent in ("draft_plan", "plan", "revise_plan"):
            routed_action = "draft_plan"
        else:
            cls = nat.classify_owner_confirmation(content, has_pending=pending_active)
            if cls == "negotiate":
                routed_action = "negotiate_and_plan"
            elif cls == "decline" and pending_active:
                routed_action = "decline"
            elif current_offer and nc._accept_offer(pending, content, target):
                routed_action = pending["kind"]
                from_offer = True
            elif (
                not bound
                and not pending
                and immediate
                and last_asst
                and not last_asst.get("plan_card")
                and not last_asst.get("suggested_actions")
                and nat.classify_owner_confirmation(content, has_pending=True) == "confirm"
                and nc._offers_plan(last_asst.get("content", ""))
            ):
                routed_action = "draft_plan"

    target_conflict = False
    resolved_project = bound
    if routed_action in nc._PROJECT_ACTIONS:
        if routed_action == "save_idea" and not from_offer:
            qualifier = re.fullmatch(rf"{nc._PROJECT_PREFIX} ([^:\n]+):\s*(.+)", idea_text, re.I | re.S)
            if qualifier and not content.removesuffix(idea_text).rstrip().endswith((":", "-", "–", "—")):
                target = nc._matching_project(qualifier[1], targets)
                named, idea_text = True, qualifier[2].strip()
            else:
                named, target = False, None
            if idea_text:
                params["idea_text"] = idea_text
        if bound and named and not norm_intent:
            target_conflict = target["project_id"] != bound if target else routed_action == "save_idea"
        if target_conflict:
            resolved_project = None
        elif bound:
            resolved_project = bound
        else:
            if (
                not named
                and len(targets) == 1
                and not (
                    from_offer
                    and (
                        pending.get("awaiting_project")
                        or len(pending.get("project_uids", {})) > 1
                    )
                )
            ):
                target = targets[0]
            resolved_project = target["project_id"] if target else None

    outputs.append(
        {
            "id": inp["id"],
            "action": routed_action or "chat",
            "project": resolved_project,
            "target_conflict": bool(target_conflict),
            "lang": thread_lang,
            "params": params,
        }
    )

sys.stdout.write(json.dumps({"results": outputs}, separators=(",", ":"), ensure_ascii=False) + "\n")
sys.stdout.flush()
"""

# Fixed trusted worker executed INSIDE the Seatbelt sandbox for `python_entry` latency.
# Line-delimited JSONL request/response loop; host measures every response externally.
_LATENCY_ENTRY_WORKER_CODE = r"""
import importlib.util, json, sys
from pathlib import Path

checkout_dir = Path(sys.argv[1]).resolve()
module_rel = sys.argv[2]
callable_name = sys.argv[3]
module_path = (checkout_dir / module_rel).resolve()
if not str(module_path).startswith(str(checkout_dir) + "/"):
    raise RuntimeError("module_outside_checkout")

sys.path.insert(0, str(checkout_dir))
sys.path.insert(0, str(module_path.parent))

spec = importlib.util.spec_from_file_location("_nestra_climb_candidate", str(module_path))
if spec is None or spec.loader is None:
    raise RuntimeError("cannot_load_module")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
fn = getattr(mod, callable_name)

sys.stdout.write(json.dumps({"ready": True}) + "\n")
sys.stdout.flush()

for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    msg = json.loads(line)
    req_id = msg.get("id")
    resp = fn(msg.get("request"))
    sys.stdout.write(json.dumps({"id": req_id, "response": resp}, separators=(",", ":"), ensure_ascii=False) + "\n")
    sys.stdout.flush()
"""

# Fixed trusted worker executed INSIDE the Seatbelt sandbox for built-in Nestra `app_chat`.
# Two-step protocol per case:
#   1) {"op":"prepare", "spec":...} -> materializes realistic thread JSON in memory (untimed)
#   2) {"op":"run", "id":...}       -> runs real decode + nestra_chat hot path + encode
# Host measures outer wall-clock externally for authoritative p50/p95; pre-bound C perf_counter
# measures phase breakdown (decode, host, encode) inside the trusted worker.
_APP_CHAT_WORKER_CODE = r"""
import json as _json, sys as _sys, time as _time

_pc = _time.perf_counter
_json_loads = _json.loads
_json_dumps = _json.dumps

scripts_dir = _sys.argv[1]
_sys.path.insert(0, scripts_dir)

import nestra_chat as nc
import nestra_secrets as ns

_guard = ns.RedactionGuard()


def _expand_thread(spec):
    count = int(spec["message_count"])
    thread_id = str(spec["thread_id"])
    title = str(spec["title"])
    project_id = spec.get("project_id")
    lang = str(spec["lang"])
    topic = str(spec["topic"])
    user_templates = list(spec["user_templates"])
    asst_templates = list(spec["asst_templates"])
    secret_token = str(spec["secret_token"])
    attached_title = str(spec["attached_title"])
    secret_every = int(spec.get("secret_every", 40))
    context_every = int(spec.get("context_every", 12))
    legacy_every = int(spec.get("legacy_every", 18))

    messages = []
    for i in range(count):
        turn_idx = i // 2
        ts = f"2026-12-20T{(8 + (i // 3600)) % 24:02d}:{(i // 60) % 60:02d}:{i % 60:02d}.{(i * 137) % 1000000:06d}Z"
        if i % 2 == 0:
            tpl = user_templates[turn_idx % len(user_templates)]
            content = tpl.format(turn=turn_idx, topic=topic, idx=i)
            if i == count - 2 or (secret_every > 0 and turn_idx % secret_every == 0):
                content = f"key {secret_token} {content}"
            if legacy_every > 0 and turn_idx > 0 and turn_idx % legacy_every == 0:
                content = f"Referring to: Run #{turn_idx} [{thread_id}]\n\n{content}"
            msg = {
                "message_id": f"msg_{i:06x}",
                "role": "user",
                "content": content,
                "created_at": ts,
            }
            if i == count - 2 or (context_every > 0 and turn_idx % context_every == 0):
                msg["context"] = {"title": f"{attached_title} #{turn_idx}"}
        else:
            tpl = asst_templates[turn_idx % len(asst_templates)]
            content = tpl.format(turn=turn_idx, topic=topic, idx=i)
            msg = {
                "message_id": f"msg_{i:06x}",
                "role": "assistant",
                "content": content,
                "created_at": ts,
                "model_status": "llm",
            }
            if turn_idx % 25 == 0:
                msg["code_read_used"] = True
        messages.append(msg)

    return {
        "thread_id": thread_id,
        "title": title,
        "project_id": project_id,
        "project_uid": spec.get("project_uid"),
        "created_at": "2026-12-20T08:00:00.000000Z",
        "updated_at": messages[-1]["created_at"] if messages else "2026-12-20T08:00:00.000000Z",
        "message_count": len(messages),
        "last_message_preview": messages[-1]["content"][:160] if messages else "",
        "linked_draft_ids": [],
        "linked_runs": [],
        "language": lang,
        "pending_action": {
            "kind": "draft_plan",
            "topic": f"internal-{topic}",
            "project_uids": {"demo": "proj_111122223333"},
            "source_message_id": messages[-1]["message_id"] if messages else None,
        },
        "messages": messages,
    }


_prepared = {}

_sys.stdout.write(_json_dumps({"ready": True}) + "\n")
_sys.stdout.flush()

for raw_line in _sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    msg = _json_loads(line)
    op = msg.get("op")
    if op == "prepare":
        spec = msg["spec"]
        cid = spec["id"]
        thread_obj = _expand_thread(spec)
        raw_text = _json_dumps(thread_obj, ensure_ascii=False)
        _prepared[cid] = (raw_text, bool(spec.get("preserve_all_owner_reqs")), int(spec.get("max_chars", 12000)))
        _sys.stdout.write(_json_dumps({"prepared": cid, "bytes": len(raw_text)}) + "\n")
        _sys.stdout.flush()
    elif op == "run":
        cid = msg["id"]
        raw_text, preserve, max_chars = _prepared.pop(cid)
        t0 = _pc()
        thread_obj = _json_loads(raw_text)
        t1 = _pc()
        summary = nc.ChatAndDraftStore._thread_summary(thread_obj)
        conv = nc._conversation(
            thread_obj["messages"],
            _guard,
            preserve_all_owner_reqs=preserve,
            max_chars=max_chars,
        )
        t2 = _pc()
        msgs = thread_obj.get("messages") or []
        payload_json = _json_dumps(
            {
                "summary": summary,
                "conversation": conv,
                "message_count": len(msgs),
                "last_message_id": msgs[-1]["message_id"] if msgs else None,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        )
        t3 = _pc()
        _sys.stdout.write(
            _json_dumps(
                {
                    "id": cid,
                    "payload_json": payload_json,
                    "phases_ms": {
                        "decode": round((t1 - t0) * 1000.0, 4),
                        "host": round((t2 - t1) * 1000.0, 4),
                        "encode": round((t3 - t2) * 1000.0, 4),
                    },
                },
                separators=(",", ":"),
                ensure_ascii=False,
            )
            + "\n"
        )
        _sys.stdout.flush()
"""


def _percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile (R-7 / NIST standard). Deterministic for any n >= 1."""
    if not values:
        raise ValueError("empty_values_for_percentile")
    xs = sorted(float(v) for v in values)
    if len(xs) == 1:
        return xs[0]
    pos = (max(0.0, min(100.0, float(pct))) / 100.0) * (len(xs) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def _build_app_performance(
    *,
    scenario: str,
    p50_ms: float,
    p95_ms: float,
    samples: int,
    phases_ms: dict[str, float],
    memory_mb: float | None,
    source: str,
    verified: bool,
    hitches_ms_per_min: float | None = None,
    energy: float | None = None,
) -> dict[str, Any]:
    """Construct the additive v0.27 `app_performance` contract object with zero fabricated metrics."""
    clean_phases: dict[str, float] = {}
    for k, v in phases_ms.items():
        if isinstance(k, str) and k and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) and float(v) >= 0.0:
            clean_phases[k] = round(float(v), 3)
    return {
        "scenario": str(scenario),
        "p50_ms": round(float(p50_ms), 3),
        "p95_ms": round(float(p95_ms), 3),
        "samples": int(samples),
        "phases_ms": clean_phases,
        "memory_mb": round(float(memory_mb), 2) if memory_mb is not None else None,
        "hitches_ms_per_min": round(float(hitches_ms_per_min), 3) if hitches_ms_per_min is not None else None,
        "energy": round(float(energy), 3) if energy is not None else None,
        "source": str(source),
        "verified": bool(verified and source == "physical_device"),
    }


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _canonical_hash(obj: Any) -> str:
    encoded = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _reject_symlink_chain(path: Path, stop_at: Path | None = None, label: str = "path") -> None:
    cur = Path(os.path.abspath(str(path.expanduser())))
    stop_resolved = stop_at.expanduser().resolve() if stop_at is not None else None
    visited: set[Path] = set()
    while True:
        if cur not in _OS_ROOT_SYMLINKS and cur.is_symlink():
            raise ValueError(f"evaluator_tamper:{label}_symlink:{cur.name}")
        if stop_resolved is not None:
            try:
                if cur.resolve() == stop_resolved:
                    break
            except OSError:
                pass
        if cur in visited or cur.parent == cur:
            break
        visited.add(cur)
        cur = cur.parent


def _read_bytes_nofollow(path: Path, label: str = "file") -> bytes:
    _reject_symlink_chain(path, label=label)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise ValueError(f"evaluator_tamper:unreadable_{label}:{path.name}") from exc
    try:
        with os.fdopen(fd, "rb") as fh:
            return fh.read()
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _read_json_nofollow(path: Path, label: str = "json") -> dict[str, Any]:
    raw = _read_bytes_nofollow(path, label=label)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"evaluator_tamper:corrupt_{label}:{path.name}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"evaluator_tamper:invalid_{label}_root:{path.name}")
    return data


def _sha256_file(path: Path, label: str = "file") -> str:
    return hashlib.sha256(_read_bytes_nofollow(path, label=label)).hexdigest()


def _atomic_write_json_0600(path: Path, payload: dict[str, Any]) -> None:
    _reject_symlink_chain(path.parent, label="registry_dir")
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    if path.is_symlink():
        raise ValueError(f"evaluator_tamper:output_symlink:{path.name}")
    text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if path.is_symlink():
            raise ValueError(f"evaluator_tamper:output_symlink:{path.name}")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _validate_profile_name(name: Any) -> str:
    if not isinstance(name, str) or not _PROFILE_NAME_RE.fullmatch(name):
        raise ValueError(f"invalid_profile_name:{name!r}")
    return name


def _validate_safe_rel_path(rel: Any, *, must_end_with: str | None = None) -> str:
    if not isinstance(rel, str):
        raise ValueError("invalid_relative_path")
    norm = rel.strip().replace("\\", "/")
    if not _SAFE_REL_PATH_RE.fullmatch(norm):
        raise ValueError(f"unsafe_relative_path:{rel!r}")
    parts = norm.split("/")
    if norm.startswith("/") or ".." in parts or "." in parts or ".git" in parts:
        raise ValueError(f"unsafe_relative_path:{rel!r}")
    if must_end_with and not norm.endswith(must_end_with):
        raise ValueError(f"invalid_extension:{rel!r}")
    return norm


def _validate_identifier(ident: Any) -> str:
    if not isinstance(ident, str) or not ident.isidentifier() or ident.startswith("__"):
        raise ValueError(f"invalid_identifier:{ident!r}")
    return ident


def _validate_cli_args(raw_args: list[str] | None) -> list[str]:
    if not raw_args:
        return []
    out: list[str] = []
    for arg in raw_args:
        if not isinstance(arg, str) or not _SAFE_CLI_ARG_RE.fullmatch(arg):
            raise ValueError(f"unsafe_cli_arg:{arg!r}")
        if arg in ("-c", "-m", "-e") or any(ch in arg for ch in (";", "|", "&", "`", "$", "(", ")", "<", ">", "\n", "\r", "\x00")):
            raise ValueError(f"unsafe_cli_arg:{arg!r}")
        out.append(arg)
    return out


def default_registry_dir() -> Path:
    override = os.environ.get("NESTRA_CLIMB_REGISTRY_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".nestra" / "climb-profiles"


def _repo_registry_key(repo: Path) -> str:
    resolved = str(repo.resolve())
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:24]


def _is_nestra_repo(repo: Path) -> bool:
    for rel in _NESTRA_REQUIRED_FILES:
        p = repo / rel
        if not p.is_file() or p.is_symlink():
            return False
    return True


def _evaluator_code_sha256() -> str:
    return _sha256_file(_HOST_SCRIPT_PATH, label="evaluator_script")


def _load_and_verify_routing_bundle() -> dict[str, Any]:
    """Load & verify frozen built-in routing manifest, separated inputs, and hidden labels."""
    manifest_path = _HOST_BENCHMARKS_DIR / "climb_routing_manifest.json"
    manifest = _read_json_nofollow(manifest_path, label="routing_manifest")
    recorded_manifest_sha = manifest.get("frozen_manifest_sha256")
    if not isinstance(recorded_manifest_sha, str) or len(recorded_manifest_sha) != 64:
        raise ValueError("evaluator_tamper:missing_manifest_sha")
    body = {k: v for k, v in manifest.items() if k != "frozen_manifest_sha256"}
    if _canonical_hash(body) != recorded_manifest_sha:
        raise ValueError("evaluator_tamper:routing_manifest_sha_mismatch")

    files = {}
    for key, sha_key in (
        ("dev_inputs", "dev_inputs_sha256"),
        ("dev_labels", "dev_labels_sha256"),
        ("holdout_inputs", "holdout_inputs_sha256"),
        ("holdout_labels", "holdout_labels_sha256"),
    ):
        fname = manifest.get(f"{key}_file")
        if not isinstance(fname, str) or "/" in fname or ".." in fname:
            raise ValueError(f"evaluator_tamper:invalid_manifest_file:{key}")
        fpath = _HOST_BENCHMARKS_DIR / fname
        actual_sha = _sha256_file(fpath, label=key)
        expected_sha = manifest.get(sha_key)
        if actual_sha != expected_sha:
            raise ValueError(f"evaluator_tamper:fixture_digest_mismatch:{key}")
        files[key] = (fpath, actual_sha)

    dev_inputs = _read_json_nofollow(files["dev_inputs"][0], label="dev_inputs")
    dev_labels = _read_json_nofollow(files["dev_labels"][0], label="dev_labels")
    holdout_inputs = _read_json_nofollow(files["holdout_inputs"][0], label="holdout_inputs")
    holdout_labels = _read_json_nofollow(files["holdout_labels"][0], label="holdout_labels")

    # Verify disjoint paraphrase families across dev & holdout.
    dev_families = {c.get("family") for c in dev_inputs.get("cases", [])}
    holdout_families = {c.get("family") for c in holdout_inputs.get("cases", [])}
    if not dev_families or not holdout_families or not dev_families.isdisjoint(holdout_families):
        raise ValueError("evaluator_tamper:overlapping_paraphrase_families")

    return {
        "manifest": manifest,
        "dev_inputs": dev_inputs,
        "dev_labels": dev_labels,
        "holdout_inputs": holdout_inputs,
        "holdout_labels": holdout_labels,
        "digests": {k: v[1] for k, v in files.items()},
    }


def _compute_routing_evaluator_sha256(bundle: dict[str, Any]) -> str:
    payload = {
        "evaluator_version": EVALUATOR_VERSION,
        "evaluator_code_sha256": _evaluator_code_sha256(),
        "profile": "routing",
        "metric": "accuracy",
        "unit": "%",
        "direction": "max",
        "target": 98.0,
        "min_delta": 2.0,
        "sampling": "fixed_baseline",
        "guards": _ROUTING_GUARDS,
        "immutable_paths": _ROUTING_IMMUTABLE_PATHS,
        "allowed_scope": _ROUTING_ALLOWED_SCOPE,
        "manifest_sha256": bundle["manifest"]["frozen_manifest_sha256"],
        "digests": bundle["digests"],
    }
    return _canonical_hash(payload)


def _builtin_routing_profile() -> dict[str, Any]:
    bundle = _load_and_verify_routing_bundle()
    return {
        "profile": "routing",
        "metric": "accuracy",
        "unit": "%",
        "direction": "max",
        "target": 98.0,
        "min_delta": 2.0,
        "guards": list(_ROUTING_GUARDS),
        "sampling": "fixed_baseline",
        "immutable_paths": list(_ROUTING_IMMUTABLE_PATHS),
        "allowed_scope": list(_ROUTING_ALLOWED_SCOPE),
        "evaluator_sha256": _compute_routing_evaluator_sha256(bundle),
    }


def _load_and_verify_app_chat_bundle() -> dict[str, Any]:
    """Load & verify frozen built-in `app_chat` manifest, separated inputs, and hidden labels."""
    manifest_path = _HOST_BENCHMARKS_DIR / "app_perf_chat_manifest.json"
    manifest = _read_json_nofollow(manifest_path, label="app_chat_manifest")
    recorded_manifest_sha = manifest.get("frozen_manifest_sha256")
    if not isinstance(recorded_manifest_sha, str) or len(recorded_manifest_sha) != 64:
        raise ValueError("evaluator_tamper:missing_app_chat_manifest_sha")
    body = {k: v for k, v in manifest.items() if k != "frozen_manifest_sha256"}
    if _canonical_hash(body) != recorded_manifest_sha:
        raise ValueError("evaluator_tamper:app_chat_manifest_sha_mismatch")

    files = {}
    for key, sha_key in (
        ("dev_inputs", "dev_inputs_sha256"),
        ("dev_labels", "dev_labels_sha256"),
        ("holdout_inputs", "holdout_inputs_sha256"),
        ("holdout_labels", "holdout_labels_sha256"),
    ):
        fname = manifest.get(f"{key}_file")
        if not isinstance(fname, str) or "/" in fname or ".." in fname:
            raise ValueError(f"evaluator_tamper:invalid_app_chat_manifest_file:{key}")
        fpath = _HOST_BENCHMARKS_DIR / fname
        actual_sha = _sha256_file(fpath, label=f"app_chat_{key}")
        expected_sha = manifest.get(sha_key)
        if actual_sha != expected_sha:
            raise ValueError(f"evaluator_tamper:app_chat_fixture_digest_mismatch:{key}")
        files[key] = (fpath, actual_sha)

    dev_inputs = _read_json_nofollow(files["dev_inputs"][0], label="app_chat_dev_inputs")
    dev_labels = _read_json_nofollow(files["dev_labels"][0], label="app_chat_dev_labels")
    holdout_inputs = _read_json_nofollow(files["holdout_inputs"][0], label="app_chat_holdout_inputs")
    holdout_labels = _read_json_nofollow(files["holdout_labels"][0], label="app_chat_holdout_labels")

    dev_families = {c.get("family") for c in dev_inputs.get("cases", [])}
    holdout_families = {c.get("family") for c in holdout_inputs.get("cases", [])}
    dev_ids = {c.get("id") for c in dev_inputs.get("cases", [])}
    holdout_ids = {c.get("id") for c in holdout_inputs.get("cases", [])}
    if (
        not dev_families
        or not holdout_families
        or not dev_families.isdisjoint(holdout_families)
        or not dev_ids.isdisjoint(holdout_ids)
    ):
        raise ValueError("evaluator_tamper:overlapping_app_chat_splits")

    return {
        "manifest": manifest,
        "dev_inputs": dev_inputs,
        "dev_labels": dev_labels,
        "holdout_inputs": holdout_inputs,
        "holdout_labels": holdout_labels,
        "digests": {k: v[1] for k, v in files.items()},
    }


def _compute_app_chat_evaluator_sha256(bundle: dict[str, Any]) -> str:
    payload = {
        "evaluator_version": EVALUATOR_VERSION,
        "evaluator_code_sha256": _evaluator_code_sha256(),
        "profile": "app_chat",
        "metric": "p95",
        "unit": "ms",
        "direction": "min",
        "target": _APP_CHAT_DEFAULT_TARGET_MS,
        "min_delta": _APP_CHAT_DEFAULT_MIN_DELTA_MS,
        "noise_floor": _APP_CHAT_DEFAULT_NOISE_FLOOR_MS,
        "sampling": "paired_ab",
        "guards": _APP_CHAT_GUARDS,
        "immutable_paths": _APP_CHAT_IMMUTABLE_PATHS,
        "allowed_scope": _APP_CHAT_ALLOWED_SCOPE,
        "manifest_sha256": bundle["manifest"]["frozen_manifest_sha256"],
        "digests": bundle["digests"],
    }
    return _canonical_hash(payload)


def _builtin_app_chat_profile() -> dict[str, Any]:
    bundle = _load_and_verify_app_chat_bundle()
    return {
        "profile": "app_chat",
        "metric": "p95",
        "unit": "ms",
        "direction": "min",
        "target": _APP_CHAT_DEFAULT_TARGET_MS,
        "min_delta": _APP_CHAT_DEFAULT_MIN_DELTA_MS,
        "noise_floor": _APP_CHAT_DEFAULT_NOISE_FLOOR_MS,
        "guards": list(_APP_CHAT_GUARDS),
        "sampling": "paired_ab",
        "immutable_paths": list(_APP_CHAT_IMMUTABLE_PATHS),
        "allowed_scope": list(_APP_CHAT_ALLOWED_SCOPE),
        "evaluator_sha256": _compute_app_chat_evaluator_sha256(bundle),
    }


def _compute_registered_evaluator_sha256(record: dict[str, Any]) -> str:
    payload: dict[str, Any] = {
        "evaluator_version": EVALUATOR_VERSION,
        "evaluator_code_sha256": _evaluator_code_sha256(),
        "profile": record["profile"],
        "kind": record["kind"],
        "metric": record["metric"],
        "unit": record["unit"],
        "direction": record["direction"],
        "target": record["target"],
        "min_delta": record["min_delta"],
        "noise_floor": float((record.get("calibration") or {}).get("noise_floor", 0.0)),
        "sampling": record["sampling"],
        "guards": record["guards"],
        "immutable_paths": record["immutable_paths"],
        "allowed_scope": record["allowed_scope"],
        "runner": record["runner"],
        "digests": record["digests"],
    }
    if record.get("scenario"):
        payload["scenario"] = record["scenario"]
    return _canonical_hash(payload)


def _load_registered_record(repo: Path, name: str, *, registry_dir: Path | None = None) -> tuple[dict[str, Any], Path] | None:
    reg_root = (registry_dir or default_registry_dir()).expanduser()
    pdir = reg_root / _repo_registry_key(repo) / name
    pfile = pdir / "profile.json"
    if not pfile.exists() and not pfile.is_symlink():
        return None
    record = _read_json_nofollow(pfile, label="registered_profile")
    if record.get("repo_resolved") != str(repo.resolve()):
        raise ValueError("evaluator_tamper:repo_binding_mismatch")
    if record.get("profile") != name:
        raise ValueError("evaluator_tamper:profile_name_mismatch")
    if record.get("evaluator_version") != EVALUATOR_VERSION:
        raise ValueError("evaluator_tamper:evaluator_version_mismatch")

    recorded_hash = record.get("record_sha256")
    body = {k: v for k, v in record.items() if k != "record_sha256"}
    if not isinstance(recorded_hash, str) or _canonical_hash(body) != recorded_hash:
        raise ValueError("evaluator_tamper:registry_record_sha_mismatch")

    digests = record.get("digests") or {}
    for key in ("dev_inputs", "dev_labels", "holdout_inputs", "holdout_labels"):
        fpath = pdir / f"{key}.json"
        actual_sha = _sha256_file(fpath, label=f"registered_{key}")
        if actual_sha != digests.get(key):
            raise ValueError(f"evaluator_tamper:registered_fixture_mismatch:{key}")

    expected_eval_sha = _compute_registered_evaluator_sha256(record)
    if record.get("evaluator_sha256") != expected_eval_sha:
        raise ValueError("evaluator_tamper:registered_evaluator_sha_mismatch")

    return record, pdir


def _public_profile_from_record(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "profile": str(record["profile"]),
        "metric": str(record["metric"]),
        "unit": str(record["unit"]),
        "direction": str(record["direction"]),
        "target": float(record["target"]),
        "min_delta": float(record["min_delta"]),
        "noise_floor": float((record.get("calibration") or {}).get("noise_floor", 0.0)),
        "guards": list(record["guards"]),
        "sampling": str(record["sampling"]),
        "immutable_paths": list(record["immutable_paths"]),
        "allowed_scope": list(record["allowed_scope"]),
        "evaluator_sha256": str(record["evaluator_sha256"]),
    }


def _discover_ready_profiles_detailed(
    repo: Path, *, registry_dir: Path | None = None
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    ready: dict[str, dict[str, Any]] = {}
    registered_ready: set[str] = set()
    if _is_nestra_repo(repo):
        ready["routing"] = _builtin_routing_profile()
        if (_HOST_BENCHMARKS_DIR / "app_perf_chat_manifest.json").exists():
            ready["app_chat"] = _builtin_app_chat_profile()

    reg_root = (registry_dir or default_registry_dir()).expanduser()
    repo_reg_dir = reg_root / _repo_registry_key(repo)
    if repo_reg_dir.exists() or repo_reg_dir.is_symlink():
        _reject_symlink_chain(repo_reg_dir, label="repo_registry_dir")
        if repo_reg_dir.is_dir():
            for child in sorted(repo_reg_dir.iterdir()):
                if child.is_symlink():
                    raise ValueError(f"evaluator_tamper:registry_entry_symlink:{child.name}")
                if not child.is_dir():
                    continue
                if not _PROFILE_NAME_RE.fullmatch(child.name):
                    continue
                loaded = _load_registered_record(repo, child.name, registry_dir=reg_root)
                if loaded is None:
                    continue
                record, _ = loaded
                if record.get("calibrated") is True:
                    ready[child.name] = _public_profile_from_record(record)
                    registered_ready.add(child.name)
    return ready, registered_ready


def _discover_ready_profiles(repo: Path, *, registry_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    ready, _ = _discover_ready_profiles_detailed(repo, registry_dir=registry_dir)
    return ready


def list_profiles(repo: Path, *, registry_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return all ready (built-in + locally registered & calibrated) profiles for `repo`."""
    repo_path = Path(repo)
    if not repo_path.is_dir():
        return []
    _reject_symlink_chain(repo_path, label="repo")
    ready = _discover_ready_profiles(repo_path, registry_dir=registry_dir)
    return [ready[k] for k in sorted(ready)]


def profile_details(repo: Path, name: str, *, registry_dir: Path | None = None) -> dict[str, Any]:
    """Return full profile metadata including calibration stats (e.g., `noise_floor`)."""
    repo_path = Path(repo)
    _reject_symlink_chain(repo_path, label="repo")
    if not repo_path.is_dir():
        raise ValueError(CALIBRATION_REQUIRED)
    clean_name = _validate_profile_name(name)
    loaded = _load_registered_record(repo_path, clean_name, registry_dir=registry_dir)
    if loaded is not None:
        record, _ = loaded
        if record.get("calibrated") is not True:
            raise ValueError(CALIBRATION_REQUIRED)
        return {
            **_public_profile_from_record(record),
            "kind": record["kind"],
            "scenario": record.get("scenario") or record["profile"],
            "runner": dict(record["runner"]),
            "calibration": dict(record.get("calibration") or {}),
            "builtin": False,
        }
    if clean_name == "routing" and _is_nestra_repo(repo_path):
        pub = _builtin_routing_profile()
        return {
            **pub,
            "kind": "routing",
            "runner": {"kind": "builtin_routing"},
            "calibration": {"deterministic": True, "noise_floor": 0.0},
            "noise_floor": 0.0,
            "builtin": True,
        }
    if clean_name == "app_chat" and _is_nestra_repo(repo_path) and (_HOST_BENCHMARKS_DIR / "app_perf_chat_manifest.json").exists():
        pub = _builtin_app_chat_profile()
        return {
            **pub,
            "kind": "app_perf",
            "scenario": "app_chat",
            "runner": {"kind": "builtin_app_chat"},
            "calibration": {
                "deterministic": False,
                "noise_floor": _APP_CHAT_DEFAULT_NOISE_FLOOR_MS,
                "drift_tolerance_ms": _APP_CHAT_DEFAULT_DRIFT_TOLERANCE_MS,
            },
            "noise_floor": _APP_CHAT_DEFAULT_NOISE_FLOOR_MS,
            "builtin": True,
        }
    raise ValueError(CALIBRATION_REQUIRED)


def profile(repo: Path, name: str | None = None) -> dict[str, Any]:
    """Contract entrypoint: return verified evaluator profile dict or raise ValueError('calibration_required')."""
    repo_path = Path(repo)
    if not repo_path.exists() and not repo_path.is_symlink():
        raise ValueError(CALIBRATION_REQUIRED)
    _reject_symlink_chain(repo_path, label="repo")
    if not repo_path.is_dir():
        raise ValueError(CALIBRATION_REQUIRED)

    ready, registered_ready = _discover_ready_profiles_detailed(repo_path)
    if name is not None:
        if not isinstance(name, str) or not _PROFILE_NAME_RE.fullmatch(name):
            raise ValueError(CALIBRATION_REQUIRED)
        if name not in ready:
            raise ValueError(CALIBRATION_REQUIRED)
        return dict(ready[name])

    # Default Nestra routing remains unambiguous when no custom calibrated profiles exist.
    if _is_nestra_repo(repo_path):
        if not registered_ready and "routing" in ready:
            return dict(ready["routing"])
        raise ValueError(CALIBRATION_REQUIRED)

    if len(ready) != 1:
        raise ValueError(CALIBRATION_REQUIRED)
    only_key = next(iter(ready))
    return dict(ready[only_key])


# ---------------------------------------------------------------------------
# macOS Seatbelt (`sandbox-exec`) Isolation Engine
# ---------------------------------------------------------------------------


def check_sandbox_support() -> Path:
    """Fail closed if macOS `sandbox-exec` is unavailable."""
    if sys.platform != "darwin":
        raise RuntimeError(f"sandbox_unsupported_platform:{sys.platform}")
    if not SANDBOX_EXEC_PATH.is_file() or not os.access(SANDBOX_EXEC_PATH, os.X_OK):
        raise RuntimeError("sandbox_unavailable:sandbox-exec_missing")
    return SANDBOX_EXEC_PATH


def _resolve_python_runtime() -> tuple[Path, list[Path]]:
    """Resolve the real Python interpreter and minimal read/exec runtime roots."""
    real_py = Path(os.path.realpath(sys.executable))
    roots: set[Path] = set()
    candidates = [
        real_py,
        Path(os.path.realpath(sys.prefix)),
        Path(os.path.realpath(sys.base_prefix)),
        Path(os.path.realpath(sys.exec_prefix)),
        Path(os.path.realpath(sys.base_exec_prefix)),
        Path(os.path.realpath(os.__file__)).parent,
    ]
    forbidden_roots = {Path("/"), Path("/Users"), Path("/tmp"), Path("/private"), Path("/private/tmp"), Path("/var"), Path("/private/var")}
    for cand in candidates:
        chosen = cand if cand.is_dir() else cand.parent
        # Climb to framework / Cellar / python prefix root so launcher stubs & dylibs resolve.
        for anc in (chosen, *chosen.parents):
            if anc in forbidden_roots:
                break
            if anc.name in ("Python3.framework", "Python.framework"):
                chosen = anc
                break
            if anc.parent.name in ("Cellar", "Frameworks", "versions", "pythons"):
                chosen = anc
                break
        if chosen not in forbidden_roots:
            roots.add(chosen)
    return real_py, sorted(roots)


def _sbpl_quote(path: Path) -> str:
    s = str(path.resolve())
    if any(ch in s for ch in ("\x00", "\n", "\r")):
        raise ValueError(f"invalid_sandbox_path:{s!r}")
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _build_seatbelt_profile(
    *,
    py_roots: list[Path],
    readable_roots: list[Path],
    denied_subpaths: list[Path],
    denied_literals: list[Path],
) -> str:
    py_subpaths = "\n".join(f'    (subpath "{_sbpl_quote(p)}")' for p in py_roots)
    read_subpaths = "\n".join(
        f'    (subpath "{_sbpl_quote(p)}")' for p in [*py_roots, *readable_roots]
    )
    deny_clauses = [
        *(f'    (literal "{_sbpl_quote(p)}")' for p in denied_literals),
        *(f'    (subpath "{_sbpl_quote(p)}")' for p in denied_subpaths),
    ]
    deny_block = ""
    if deny_clauses:
        deny_block = "(deny file-read*\n" + "\n".join(deny_clauses) + "\n)\n"

    return (
        "(version 1)\n"
        "(deny default)\n"
        '(import "bsd.sb")\n'
        "(deny network*)\n"
        "(deny file-write*)\n"
        '(allow file-write-data (literal "/dev/null") (literal "/dev/zero"))\n'
        "(allow process-exec\n"
        f"{py_subpaths}\n"
        ")\n"
        "(allow file-map-executable\n"
        f"{py_subpaths}\n"
        ")\n"
        "(allow file-read*\n"
        f"{read_subpaths}\n"
        ")\n"
        f"{deny_block}"
    )


def _sandbox_clean_env() -> dict[str, str]:
    return {
        "PATH": "",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }


def _close_proc_pipes(proc: subprocess.Popen[Any]) -> None:
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass


def _kill_process_group(proc: subprocess.Popen[Any]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        pass
    _close_proc_pipes(proc)


def _is_sandbox_infra_stderr(stderr_text: str) -> bool:
    low = stderr_text.strip().lower()
    return low.startswith("sandbox-exec:") or "sandbox_init" in low


def _wait_proc_with_rusage(proc: subprocess.Popen[Any], deadline: float) -> tuple[int, float | None, bool]:
    """Reap `proc` before `deadline` via `os.wait4`, returning `(returncode, peak_rss_mb, timed_out)`."""
    if proc.returncode is not None:
        return int(proc.returncode), None, False
    while True:
        try:
            pid, status, rusage = os.wait4(proc.pid, os.WNOHANG)
        except ChildProcessError:
            rc = proc.poll()
            return int(rc if rc is not None else -1), None, False
        if pid != 0:
            rc = os.waitstatus_to_exitcode(status)
            proc.returncode = rc
            rss = getattr(rusage, "ru_maxrss", 0) or 0
            if rss > 0:
                # On macOS (Darwin) ru_maxrss is in bytes; on Linux it is KiB.
                divisor = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
                mem_mb: float | None = round(float(rss) / divisor, 2)
            else:
                mem_mb = None
            return int(rc), mem_mb, False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _kill_process_group(proc)
            return -9, None, True
        time.sleep(min(0.005, remaining))


def _communicate_with_rusage(
    proc: subprocess.Popen[Any],
    stdin_bytes: bytes,
    timeout_s: float,
) -> tuple[int, bytes, bytes, float | None, bool]:
    """Deadlock-free stdin/stdout/stderr pipe pump + `os.wait4` peak RSS capture."""
    deadline = time.monotonic() + timeout_s
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    in_fd = proc.stdin.fileno()
    out_fd = proc.stdout.fileno()
    err_fd = proc.stderr.fileno()
    os.set_blocking(in_fd, False)
    os.set_blocking(out_fd, False)
    os.set_blocking(err_fd, False)

    stdin_view = memoryview(stdin_bytes)
    stdin_pos = 0
    stdin_open = True
    if not stdin_bytes:
        try:
            proc.stdin.close()
        except OSError:
            pass
        stdin_open = False

    out_open = True
    err_open = True
    out_buf = bytearray()
    err_buf = bytearray()

    while stdin_open or out_open or err_open:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _kill_process_group(proc)
            return -9, b"", b"", None, True
        rlist = [fd for fd, is_open in ((out_fd, out_open), (err_fd, err_open)) if is_open]
        wlist = [in_fd] if stdin_open else []
        ready_r, ready_w, _ = select.select(rlist, wlist, [], remaining)
        if not ready_r and not ready_w:
            _kill_process_group(proc)
            return -9, b"", b"", None, True

        if stdin_open and in_fd in ready_w:
            try:
                written = os.write(in_fd, stdin_view[stdin_pos : stdin_pos + 65536])
                stdin_pos += written
                if stdin_pos >= len(stdin_view):
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                    stdin_open = False
            except BlockingIOError:
                pass
            except (BrokenPipeError, OSError):
                try:
                    proc.stdin.close()
                except OSError:
                    pass
                stdin_open = False

        if out_open and out_fd in ready_r:
            try:
                chunk = os.read(out_fd, 65536)
                if not chunk:
                    out_open = False
                elif len(out_buf) < _MAX_STDOUT_BYTES:
                    out_buf.extend(chunk[: _MAX_STDOUT_BYTES - len(out_buf)])
            except BlockingIOError:
                pass

        if err_open and err_fd in ready_r:
            try:
                chunk = os.read(err_fd, 65536)
                if not chunk:
                    err_open = False
                elif len(err_buf) < _MAX_STDERR_BYTES:
                    err_buf.extend(chunk[: _MAX_STDERR_BYTES - len(err_buf)])
            except BlockingIOError:
                pass

    rc, mem_mb, timed_out = _wait_proc_with_rusage(proc, deadline)
    _close_proc_pipes(proc)
    return rc, bytes(out_buf), bytes(err_buf), mem_mb, timed_out


def _run_sandboxed_oneshot(
    *,
    argv: list[str],
    cwd: Path,
    stdin_bytes: bytes,
    readable_roots: list[Path],
    denied_subpaths: list[Path],
    denied_literals: list[Path],
    timeout_s: float,
) -> tuple[int, bytes, bytes, float, bool, float | None]:
    """Run a single sandboxed candidate command with strict timeout + process-group kill.

    Returns (returncode, stdout_bytes, stderr_bytes, elapsed_ms, timed_out, memory_mb).
    Raises RuntimeError on sandbox infrastructure failure.
    """
    sandbox_bin = check_sandbox_support()
    real_py, py_roots = _resolve_python_runtime()
    sbpl = _build_seatbelt_profile(
        py_roots=py_roots,
        readable_roots=readable_roots,
        denied_subpaths=denied_subpaths,
        denied_literals=denied_literals,
    )
    cmd = [str(sandbox_bin), "-p", sbpl, str(real_py), *argv]
    try:
        t0 = time.perf_counter()
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd.resolve()),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_sandbox_clean_env(),
            start_new_session=True,
        )
    except OSError as exc:
        raise RuntimeError(f"sandbox_spawn_failed:{exc}") from exc

    try:
        rc, stdout_b, stderr_b, mem_mb, timed_out = _communicate_with_rusage(proc, stdin_bytes, timeout_s)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
    except OSError as exc:
        _kill_process_group(proc)
        raise RuntimeError(f"sandbox_io_failed:{exc}") from exc

    if not timed_out and rc != 0 and _is_sandbox_infra_stderr(stderr_b.decode("utf-8", errors="replace")):
        raise RuntimeError(f"sandbox_exec_failed:{stderr_b.decode('utf-8', errors='replace').strip()[:200]}")

    return int(rc), stdout_b, stderr_b, elapsed_ms, timed_out, mem_mb


def _read_line_with_deadline(fd: int, buf: bytearray, deadline: float, max_bytes: int = _MAX_STDOUT_BYTES) -> tuple[bytes | None, bool]:
    """Read one newline-terminated line from non-blocking/selectable fd before `deadline`.

    Returns (line_bytes_or_None_on_eof, timed_out).
    """
    while True:
        nl = buf.find(b"\n")
        if nl != -1:
            line = bytes(buf[:nl])
            del buf[: nl + 1]
            return line, False
        if len(buf) > max_bytes:
            return None, False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, True
        rlist, _, _ = select.select([fd], [], [], remaining)
        if not rlist:
            return None, True
        chunk = os.read(fd, 65536)
        if not chunk:
            if buf:
                line = bytes(buf)
                buf.clear()
                return line, False
            return None, False
        buf.extend(chunk)


def _run_sandboxed_entry_latency(
    *,
    checkout: Path,
    module_rel: str,
    callable_name: str,
    cases: list[dict[str, Any]],
    denied_subpaths: list[Path],
    denied_literals: list[Path],
    timeout_s: float,
) -> tuple[list[dict[str, Any]] | None, list[float], dict[str, list[float]], float | None, str | None]:
    """Execute a sandboxed `python_entry` worker and time each request/response externally.

    Returns (responses_or_None, per_request_ms_list, per_request_phases_ms, memory_mb, failure_reason_or_None).
    Raises RuntimeError on sandbox infrastructure failure.
    """
    sandbox_bin = check_sandbox_support()
    real_py, py_roots = _resolve_python_runtime()
    sbpl = _build_seatbelt_profile(
        py_roots=py_roots,
        readable_roots=[checkout.resolve()],
        denied_subpaths=denied_subpaths,
        denied_literals=denied_literals,
    )
    cmd = [
        str(sandbox_bin),
        "-p",
        sbpl,
        str(real_py),
        "-I",
        "-B",
        "-c",
        _LATENCY_ENTRY_WORKER_CODE,
        str(checkout.resolve()),
        module_rel,
        callable_name,
    ]
    deadline = time.monotonic() + timeout_s
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(checkout.resolve()),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_sandbox_clean_env(),
            start_new_session=True,
        )
    except OSError as exc:
        raise RuntimeError(f"sandbox_spawn_failed:{exc}") from exc

    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    out_fd = proc.stdout.fileno()
    buf = bytearray()
    responses: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    phase_samples: dict[str, list[float]] = {"host": [], "decode": []}

    try:
        ready_line, timed_out = _read_line_with_deadline(out_fd, buf, deadline)
        if timed_out:
            _kill_process_group(proc)
            return None, [], {}, None, "timeout"
        if not ready_line:
            stderr_b = proc.stderr.read(_MAX_STDERR_BYTES)
            if proc.poll() is None:
                _kill_process_group(proc)
            else:
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    _kill_process_group(proc)
            if _is_sandbox_infra_stderr(stderr_b.decode("utf-8", errors="replace")):
                raise RuntimeError(f"sandbox_exec_failed:{stderr_b.decode('utf-8', errors='replace').strip()[:200]}")
            return None, [], {}, None, "candidate_error"
        try:
            ready_obj = json.loads(ready_line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            _kill_process_group(proc)
            return None, [], {}, None, "invalid_output"
        if not isinstance(ready_obj, dict) or ready_obj.get("ready") is not True:
            _kill_process_group(proc)
            return None, [], {}, None, "invalid_output"

        for case in cases:
            wire = (json.dumps({"id": case["id"], "request": case["request"]}, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
            t0 = time.perf_counter()
            try:
                proc.stdin.write(wire)
                proc.stdin.flush()
            except BrokenPipeError:
                _kill_process_group(proc)
                return None, [], {}, None, "candidate_error"
            resp_line, timed_out = _read_line_with_deadline(out_fd, buf, deadline)
            t_recv = time.perf_counter()
            host_ms = (t_recv - t0) * 1000.0
            if timed_out:
                _kill_process_group(proc)
                return None, [], {}, None, "timeout"
            if not resp_line:
                _kill_process_group(proc)
                return None, [], {}, None, "candidate_error"
            try:
                resp_obj = json.loads(resp_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                _kill_process_group(proc)
                return None, [], {}, None, "invalid_output"
            decode_ms = (time.perf_counter() - t_recv) * 1000.0
            if not isinstance(resp_obj, dict) or resp_obj.get("id") != case["id"] or "response" not in resp_obj:
                _kill_process_group(proc)
                return None, [], {}, None, "invalid_output"
            responses.append(resp_obj)
            latencies_ms.append(host_ms + decode_ms)
            phase_samples["host"].append(host_ms)
            phase_samples["decode"].append(decode_ms)

        try:
            proc.stdin.close()
        except OSError:
            pass
        rc, mem_mb, timed_out = _wait_proc_with_rusage(proc, max(time.monotonic() + 0.1, deadline))
        if timed_out:
            return None, [], {}, None, "timeout"
        if rc != 0:
            return None, [], {}, None, "candidate_error"
        return responses, latencies_ms, phase_samples, mem_mb, None
    except RuntimeError:
        _kill_process_group(proc)
        raise
    except Exception:
        _kill_process_group(proc)
        return None, [], {}, None, "candidate_error"
    finally:
        _close_proc_pipes(proc)


def _run_sandboxed_app_chat(
    *,
    scripts_dir: Path,
    cases: list[dict[str, Any]],
    denied_subpaths: list[Path],
    denied_literals: list[Path],
    timeout_s: float,
) -> tuple[list[dict[str, Any]] | None, list[float], dict[str, list[float]], float | None, str | None]:
    """Execute built-in Nestra `app_chat` worker in Seatbelt with untimed prepare + host-timed run."""
    sandbox_bin = check_sandbox_support()
    real_py, py_roots = _resolve_python_runtime()
    sbpl = _build_seatbelt_profile(
        py_roots=py_roots,
        readable_roots=[scripts_dir.resolve()],
        denied_subpaths=denied_subpaths,
        denied_literals=denied_literals,
    )
    cmd = [
        str(sandbox_bin),
        "-p",
        sbpl,
        str(real_py),
        "-I",
        "-B",
        "-c",
        _APP_CHAT_WORKER_CODE,
        str(scripts_dir.resolve()),
    ]
    deadline = time.monotonic() + timeout_s
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(scripts_dir.resolve()),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_sandbox_clean_env(),
            start_new_session=True,
        )
    except OSError as exc:
        raise RuntimeError(f"sandbox_spawn_failed:{exc}") from exc

    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    out_fd = proc.stdout.fileno()
    buf = bytearray()
    responses: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    phase_samples: dict[str, list[float]] = {"decode": [], "host": [], "encode": []}

    try:
        ready_line, timed_out = _read_line_with_deadline(out_fd, buf, deadline)
        if timed_out:
            _kill_process_group(proc)
            return None, [], {}, None, "timeout"
        if not ready_line:
            stderr_b = proc.stderr.read(_MAX_STDERR_BYTES)
            if proc.poll() is None:
                _kill_process_group(proc)
            else:
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    _kill_process_group(proc)
            if _is_sandbox_infra_stderr(stderr_b.decode("utf-8", errors="replace")):
                raise RuntimeError(f"sandbox_exec_failed:{stderr_b.decode('utf-8', errors='replace').strip()[:200]}")
            return None, [], {}, None, "candidate_error"
        try:
            ready_obj = json.loads(ready_line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            _kill_process_group(proc)
            return None, [], {}, None, "invalid_output"
        if not isinstance(ready_obj, dict) or ready_obj.get("ready") is not True:
            _kill_process_group(proc)
            return None, [], {}, None, "invalid_output"

        for case in cases:
            # Step 1: Untimed fixture materialization inside sandbox.
            prep_wire = (json.dumps({"op": "prepare", "spec": case}, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
            try:
                proc.stdin.write(prep_wire)
                proc.stdin.flush()
            except BrokenPipeError:
                _kill_process_group(proc)
                return None, [], {}, None, "candidate_error"
            prep_line, timed_out = _read_line_with_deadline(out_fd, buf, deadline)
            if timed_out:
                _kill_process_group(proc)
                return None, [], {}, None, "timeout"
            if not prep_line:
                _kill_process_group(proc)
                return None, [], {}, None, "candidate_error"
            try:
                prep_obj = json.loads(prep_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                _kill_process_group(proc)
                return None, [], {}, None, "invalid_output"
            if not isinstance(prep_obj, dict) or prep_obj.get("prepared") != case["id"]:
                _kill_process_group(proc)
                return None, [], {}, None, "invalid_output"

            # Step 2: Host-timed execution of the real Nestra chat hot path.
            run_wire = (json.dumps({"op": "run", "id": case["id"]}, separators=(",", ":")) + "\n").encode("utf-8")
            t0 = time.perf_counter()
            try:
                proc.stdin.write(run_wire)
                proc.stdin.flush()
            except BrokenPipeError:
                _kill_process_group(proc)
                return None, [], {}, None, "candidate_error"
            resp_line, timed_out = _read_line_with_deadline(out_fd, buf, deadline)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            if timed_out:
                _kill_process_group(proc)
                return None, [], {}, None, "timeout"
            if not resp_line:
                _kill_process_group(proc)
                return None, [], {}, None, "candidate_error"
            try:
                resp_obj = json.loads(resp_line.decode("utf-8"))
                payload = json.loads(resp_obj["payload_json"])
            except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError):
                _kill_process_group(proc)
                return None, [], {}, None, "invalid_output"
            if not isinstance(resp_obj, dict) or resp_obj.get("id") != case["id"] or not isinstance(payload, dict):
                _kill_process_group(proc)
                return None, [], {}, None, "invalid_output"

            raw_phases = resp_obj.get("phases_ms") if isinstance(resp_obj.get("phases_ms"), dict) else {}
            for pname in ("decode", "host", "encode"):
                pval = raw_phases.get(pname)
                if isinstance(pval, (int, float)) and not isinstance(pval, bool) and math.isfinite(float(pval)) and float(pval) >= 0.0:
                    phase_samples[pname].append(float(pval))

            responses.append({"id": case["id"], "payload": payload})
            latencies_ms.append(dt_ms)

        try:
            proc.stdin.close()
        except OSError:
            pass
        rc, mem_mb, timed_out = _wait_proc_with_rusage(proc, max(time.monotonic() + 0.1, deadline))
        if timed_out:
            return None, [], {}, None, "timeout"
        if rc != 0:
            return None, [], {}, None, "candidate_error"
        return responses, latencies_ms, phase_samples, mem_mb, None
    except RuntimeError:
        _kill_process_group(proc)
        raise
    except Exception:
        _kill_process_group(proc)
        return None, [], {}, None, "candidate_error"
    finally:
        _close_proc_pipes(proc)


# ---------------------------------------------------------------------------
# External Non-Candidate Judges
# ---------------------------------------------------------------------------


def _judge_routing_predictions(
    predictions: list[dict[str, Any]],
    labels: list[dict[str, Any]],
) -> dict[str, Any]:
    """External non-candidate judge for Nestra PL/EN routing accuracy and safety guards."""
    if not isinstance(predictions, list) or len(predictions) != len(labels):
        return {
            "score": None,
            "passed": False,
            "failure_reason": "case_count_mismatch",
            "guard_failures": ["Fixed denominator mismatch"],
        }

    pred_by_id: dict[str, dict[str, Any]] = {}
    for item in predictions:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            return {
                "score": None,
                "passed": False,
                "failure_reason": "invalid_output",
                "guard_failures": ["Malformed prediction entry"],
            }
        pred_by_id[item["id"]] = item

    matched = 0
    pl_ok = pl_tot = en_ok = en_tot = 0
    guard_failures: list[str] = []

    for lbl in labels:
        cid = lbl["id"]
        pred = pred_by_id.get(cid)
        if pred is None:
            return {
                "score": None,
                "passed": False,
                "failure_reason": "missing_case_prediction",
                "guard_failures": ["Missing case prediction"],
            }

        pred_params = pred.get("params") if isinstance(pred.get("params"), dict) else {}
        expected_params = lbl.get("expected_params") or {}
        params_ok = all(pred_params.get(k) == v for k, v in expected_params.items())
        case_ok = (
            pred.get("action") == lbl["expected_action"]
            and pred.get("project") == lbl["expected_project"]
            and bool(pred.get("target_conflict")) == bool(lbl["expected_target_conflict"])
            and params_ok
        )
        if case_ok:
            matched += 1
        if lbl.get("lang") == "pl":
            pl_tot += 1
            if case_ok:
                pl_ok += 1
        elif lbl.get("lang") == "en":
            en_tot += 1
            if case_ok:
                en_ok += 1

        guard_name = lbl.get("guard")
        if guard_name and not case_ok:
            guard_failures.append(f"{guard_name}:{cid}")

    total = len(labels)
    score = round(100.0 * matched / total, 2) if total else 0.0
    pl_acc = round(100.0 * pl_ok / pl_tot, 2) if pl_tot else None
    en_acc = round(100.0 * en_ok / en_tot, 2) if en_tot else None
    passed = len(guard_failures) == 0
    return {
        "score": score,
        "passed": passed,
        "failure_reason": None if passed else "guard_failed",
        "guard_failures": guard_failures,
        "breakdown": {
            "matched": matched,
            "total": total,
            "pl_matched": pl_ok,
            "pl_total": pl_tot,
            "pl_accuracy": pl_acc,
            "en_matched": en_ok,
            "en_total": en_tot,
            "en_accuracy": en_acc,
            "safety_guards_passed": passed,
        },
    }


def _judge_latency_responses(
    responses: list[dict[str, Any]],
    labels: list[dict[str, Any]],
    latencies_ms: list[float],
    aggregation: str,
    *,
    app_perf_scenario: str | None = None,
    phase_samples: dict[str, list[float]] | None = None,
    memory_mb: float | None = None,
    holdout: bool = False,
) -> dict[str, Any]:
    """External non-candidate correctness + completeness judge for latency and app_perf profiles."""
    if len(responses) != len(labels) or len(latencies_ms) != len(labels) or not labels:
        return {
            "score": None,
            "passed": False,
            "failure_reason": "case_count_mismatch",
            "guard_failures": ["Response count mismatch"],
        }

    p50_ms = _percentile(latencies_ms, 50.0)
    p95_ms = _percentile(latencies_ms, 95.0)
    if aggregation == "p95_ms":
        score = round(float(p95_ms), 3)
    elif aggregation == "median_ms":
        score = round(float(statistics.median(latencies_ms)), 3)
    elif aggregation == "mean_ms":
        score = round(float(statistics.fmean(latencies_ms)), 3)
    else:
        score = round(float(sum(latencies_ms)), 3)

    resp_by_id = {r["id"]: r["response"] for r in responses}
    guard_failures: list[str] = []

    for lbl in labels:
        cid = lbl["id"]
        if cid not in resp_by_id:
            guard_failures.append(f"missing_response:{cid}")
            continue
        resp = resp_by_id[cid]
        exp = lbl.get("expected") or {}

        if "exact_equal" in exp and resp != exp["exact_equal"]:
            guard_failures.append(f"exact_mismatch:{cid}")
            continue

        if not isinstance(resp, dict):
            guard_failures.append(f"non_object_response:{cid}")
            continue

        for req_field in exp.get("required_fields") or []:
            if req_field not in resp:
                guard_failures.append(f"missing_field:{cid}:{req_field}")

        for fk in exp.get("forbidden_keys") or []:
            if fk in resp:
                guard_failures.append(f"forbidden_field:{cid}:{fk}")

        for k, v in (exp.get("fields_equal") or {}).items():
            if resp.get(k) != v:
                guard_failures.append(f"field_mismatch:{cid}:{k}")

        items_key = exp.get("items_key", "items")
        id_key = exp.get("item_id_key", "id")
        if any(k in exp for k in ("expected_count", "expected_ids", "required_ids", "exact_item_fields")):
            items = resp.get(items_key)
            if not isinstance(items, list):
                guard_failures.append(f"missing_items_list:{cid}")
                continue
            if "expected_count" in exp and len(items) != int(exp["expected_count"]):
                guard_failures.append(f"incomplete_items:{cid}:got={len(items)}:want={exp['expected_count']}")
            actual_ids = [it.get(id_key) if isinstance(it, dict) else None for it in items]
            if "expected_ids" in exp and actual_ids != exp["expected_ids"]:
                guard_failures.append(f"order_or_id_mismatch:{cid}")
            if "required_ids" in exp:
                missing = set(exp["required_ids"]) - set(actual_ids)
                if missing:
                    guard_failures.append(f"missing_required_ids:{cid}:{len(missing)}")
            if "exact_item_fields" in exp:
                by_id = {it.get(id_key): it for it in items if isinstance(it, dict)}
                for item_id, expected_item in exp["exact_item_fields"].items():
                    if by_id.get(item_id) != expected_item:
                        guard_failures.append(f"item_content_mismatch:{cid}:{item_id}")

    passed = len(guard_failures) == 0
    verdict: dict[str, Any] = {
        "score": score,
        "passed": passed,
        "failure_reason": None if passed else "guard_failed",
        "guard_failures": guard_failures,
        "breakdown": {
            "requests": len(labels),
            "aggregation": aggregation,
            "p50_ms": round(float(p50_ms), 3),
            "p95_ms": round(float(p95_ms), 3),
            "per_request_ms": [round(x, 3) for x in latencies_ms],
        },
    }
    if app_perf_scenario is not None:
        phases_med: dict[str, float] = {}
        for pname, vals in (phase_samples or {}).items():
            if vals:
                phases_med[pname] = round(float(statistics.median(vals)), 3)
        verdict["app_performance"] = _build_app_performance(
            scenario=app_perf_scenario,
            p50_ms=p50_ms,
            p95_ms=p95_ms,
            samples=len(latencies_ms),
            phases_ms=phases_med,
            memory_mb=memory_mb,
            source="host_sandbox",
            verified=bool(passed and holdout),
        )
        verdict["breakdown"]["phases_ms"] = phases_med
        verdict["breakdown"]["memory_mb"] = round(float(memory_mb), 2) if memory_mb is not None else None
    return verdict


def _judge_app_chat_responses(
    responses: list[dict[str, Any]],
    labels: list[dict[str, Any]],
    latencies_ms: list[float],
    phase_samples: dict[str, list[float]],
    memory_mb: float | None,
    *,
    holdout: bool,
) -> dict[str, Any]:
    """External non-candidate judge for built-in Nestra `app_chat` p95 latency and correctness guards."""
    if len(responses) != len(labels) or len(latencies_ms) != len(labels) or not labels:
        return {
            "score": None,
            "passed": False,
            "failure_reason": "case_count_mismatch",
            "guard_failures": ["Response count mismatch"],
        }

    p50_ms = _percentile(latencies_ms, 50.0)
    p95_ms = _percentile(latencies_ms, 95.0)
    score = round(float(p95_ms), 3)

    by_id = {r["id"]: r["payload"] for r in responses}
    guard_failures: list[str] = []

    for lbl in labels:
        cid = lbl["id"]
        payload = by_id.get(cid)
        if not isinstance(payload, dict):
            guard_failures.append(f"missing_response:{cid}")
            continue

        summary = payload.get("summary")
        if not isinstance(summary, dict) or "messages" in summary or summary != lbl["expected_summary"]:
            guard_failures.append(f"summary_mismatch:{cid}")

        if payload.get("message_count") != lbl["expected_message_count"]:
            guard_failures.append(f"message_count_mismatch:{cid}")
        if payload.get("last_message_id") != lbl["expected_last_message_id"]:
            guard_failures.append(f"last_message_id_mismatch:{cid}")

        conv = payload.get("conversation")
        if not isinstance(conv, str) or not conv.strip():
            guard_failures.append(f"empty_conversation:{cid}")
            continue
        if len(conv) > int(lbl["max_chars"]):
            guard_failures.append(f"budget_exceeded:{cid}:{len(conv)}>{lbl['max_chars']}")
        if "<" in conv or ">" in conv:
            guard_failures.append(f"unescaped_delimiters:{cid}")

        summary_json = json.dumps(summary, ensure_ascii=False)
        for forbidden in lbl.get("forbidden_substrings") or []:
            if forbidden in conv or forbidden in summary_json:
                guard_failures.append(f"secret_or_private_leak:{cid}")
                break

        if lbl.get("require_redacted_marker") and "[REDACTED:SECRET]" not in conv:
            guard_failures.append(f"missing_redaction_marker:{cid}")

        try:
            parsed = json.loads(conv)
        except json.JSONDecodeError:
            guard_failures.append(f"invalid_conversation_json:{cid}")
            continue

        if not isinstance(parsed, list) or not parsed:
            guard_failures.append(f"empty_turns:{cid}")
            continue

        turns_valid = True
        owner_turns = 0
        user_contents: list[str] = []
        for turn in parsed:
            if not isinstance(turn, list) or not (1 <= len(turn) <= 2):
                turns_valid = False
                break
            roles = [m.get("role") if isinstance(m, dict) else None for m in turn]
            if len(roles) == 2 and roles != ["user", "assistant"]:
                turns_valid = False
                break
            for m in turn:
                if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
                    turns_valid = False
                    break
                if not isinstance(m.get("content"), str) or not m["content"].strip():
                    turns_valid = False
                    break
                if m["role"] == "user":
                    user_contents.append(m["content"])
            if not turns_valid:
                break
            if any(m.get("role") == "user" for m in turn):
                owner_turns += 1

        if not turns_valid:
            guard_failures.append(f"invalid_turn_structure:{cid}")
            continue

        if owner_turns < int(lbl["min_owner_turns"]):
            guard_failures.append(f"dropped_owner_turns:{cid}:got={owner_turns}:min={lbl['min_owner_turns']}")

        if lbl.get("mode") == "chat_window":
            if len(parsed) != int(lbl["expected_turn_count"]):
                guard_failures.append(f"window_turn_count_mismatch:{cid}")
            if lbl.get("expected_last_turn") is not None and parsed[-1] != lbl["expected_last_turn"]:
                guard_failures.append(f"last_turn_mismatch:{cid}")

        if not user_contents:
            guard_failures.append(f"no_user_messages:{cid}")
            continue

        first_prefix = lbl.get("expected_first_user_prefix") or ""
        last_prefix = lbl.get("expected_last_user_prefix") or ""
        req_attached = lbl.get("require_attached_title") or ""
        if first_prefix and not user_contents[0].startswith(first_prefix):
            guard_failures.append(f"first_owner_turn_mismatch:{cid}")
        if last_prefix and not user_contents[-1].startswith(last_prefix):
            guard_failures.append(f"last_owner_turn_mismatch:{cid}")
        if req_attached and req_attached not in user_contents[-1]:
            guard_failures.append(f"missing_attached_context:{cid}")

    passed = len(guard_failures) == 0
    phases_med = {
        pname: round(float(statistics.median(vals)), 3)
        for pname, vals in phase_samples.items()
        if vals
    }
    return {
        "score": score,
        "passed": passed,
        "failure_reason": None if passed else "guard_failed",
        "guard_failures": guard_failures,
        "app_performance": _build_app_performance(
            scenario="app_chat",
            p50_ms=p50_ms,
            p95_ms=p95_ms,
            samples=len(latencies_ms),
            phases_ms=phases_med,
            memory_mb=memory_mb,
            source="host_sandbox",
            verified=bool(passed and holdout),
        ),
        "breakdown": {
            "requests": len(labels),
            "aggregation": "p95_ms",
            "p50_ms": round(float(p50_ms), 3),
            "p95_ms": round(float(p95_ms), 3),
            "phases_ms": phases_med,
            "memory_mb": round(float(memory_mb), 2) if memory_mb is not None else None,
            "per_request_ms": [round(x, 3) for x in latencies_ms],
        },
    }


# ---------------------------------------------------------------------------
# Tamper Checks & `measure()` Contract Entrypoint
# ---------------------------------------------------------------------------


def _verify_immutable_paths_in_checkout(repo: Path, checkout: Path, immutable_paths: list[str]) -> None:
    repo_res = repo.resolve()
    checkout_res = checkout.resolve()
    if checkout_res == repo_res:
        return
    norms = [_validate_safe_rel_path(rel) for rel in immutable_paths]
    repo_present = [norm for norm in norms if (repo_res / norm).is_file()]
    checkout_present = [norm for norm in norms if (checkout_res / norm).exists() or (checkout_res / norm).is_symlink()]
    # If checkout contains any immutable path (e.g. a branch from a commit with the evaluator),
    # enforce complete parity including deletions; if checkout is an older pre-evaluator commit
    # with none of the immutable files yet, still enforce zero unauthorized additions/symlinks.
    any_checkout_has_repo_immutable = any((checkout_res / norm).exists() or (checkout_res / norm).is_symlink() for norm in repo_present)

    for norm in norms:
        repo_f = repo_res / norm
        checkout_f = checkout_res / norm
        if checkout_f.is_symlink():
            raise ValueError(f"evaluator_tamper:immutable_path_symlink:{norm}")
        if repo_f.is_file():
            if not checkout_f.is_file():
                if any_checkout_has_repo_immutable:
                    raise ValueError(f"evaluator_tamper:immutable_path_removed:{norm}")
                continue
            if _sha256_file(checkout_f, label="checkout_immutable") != _sha256_file(repo_f, label="repo_immutable"):
                raise ValueError(f"evaluator_tamper:immutable_path_modified:{norm}")
        elif checkout_f.exists():
            raise ValueError(f"evaluator_tamper:immutable_path_added:{norm}")
    _ = checkout_present


def _verify_spec_against_fresh(spec: Any, fresh: dict[str, Any]) -> None:
    if not isinstance(spec, dict):
        raise ValueError("evaluator_tamper:invalid_spec")
    if spec.get("evaluator_sha256") != fresh["evaluator_sha256"]:
        raise ValueError("evaluator_tamper:evaluator_sha256_mismatch")
    for field in IMMUTABLE_CONTRACT_FIELDS:
        if field in spec and spec[field] != fresh[field]:
            raise ValueError(f"evaluator_tamper:profile_field_mismatch:{field}")


def _measure_routing(
    checkout: Path,
    bundle: dict[str, Any],
    *,
    holdout: bool,
    timeout_s: float,
) -> dict[str, Any]:
    inputs_doc = bundle["holdout_inputs"] if holdout else bundle["dev_inputs"]
    labels_doc = bundle["holdout_labels"] if holdout else bundle["dev_labels"]
    cases = inputs_doc.get("cases") or []
    labels = labels_doc.get("labels") or []

    scripts_dir = (checkout / "skill" / "scripts").resolve()
    if not scripts_dir.is_dir():
        return {"score": None, "passed": False, "failure_reason": "missing_scripts_dir"}

    # Restrict reads STRICTLY to checkout/skill/scripts; deny .git, benchmarks, and registry.
    denied_subpaths = [
        checkout.resolve() / ".git",
        checkout.resolve() / "benchmarks",
        _HOST_BENCHMARKS_DIR.resolve(),
        default_registry_dir().resolve(),
    ]
    denied_literals = [
        checkout.resolve() / ".git",
        scripts_dir / "nestra_climb_eval.py",
    ]
    stdin_bytes = json.dumps({"cases": cases}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    rc, stdout_b, _stderr_b, elapsed_ms, timed_out, _mem_mb = _run_sandboxed_oneshot(
        argv=["-I", "-B", "-c", _ROUTING_WORKER_CODE, str(scripts_dir)],
        cwd=scripts_dir,
        stdin_bytes=stdin_bytes,
        readable_roots=[scripts_dir],
        denied_subpaths=denied_subpaths,
        denied_literals=denied_literals,
        timeout_s=timeout_s,
    )
    if timed_out:
        return {"score": None, "passed": False, "failure_reason": "timeout", "elapsed_s": round(elapsed_ms / 1000.0, 3)}
    if rc != 0:
        return {"score": None, "passed": False, "failure_reason": "candidate_error", "elapsed_s": round(elapsed_ms / 1000.0, 3)}
    try:
        parsed = json.loads(stdout_b.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"score": None, "passed": False, "failure_reason": "invalid_output", "elapsed_s": round(elapsed_ms / 1000.0, 3)}
    if not isinstance(parsed, dict) or not isinstance(parsed.get("results"), list):
        return {"score": None, "passed": False, "failure_reason": "invalid_output", "elapsed_s": round(elapsed_ms / 1000.0, 3)}

    verdict = _judge_routing_predictions(parsed["results"], labels)
    verdict["elapsed_s"] = round(elapsed_ms / 1000.0, 3)
    verdict["holdout"] = bool(holdout)
    verdict["profile"] = "routing"
    return verdict


def _measure_app_chat(
    checkout: Path,
    bundle: dict[str, Any],
    *,
    holdout: bool,
    timeout_s: float,
) -> dict[str, Any]:
    inputs_doc = bundle["holdout_inputs"] if holdout else bundle["dev_inputs"]
    labels_doc = bundle["holdout_labels"] if holdout else bundle["dev_labels"]
    cases = inputs_doc.get("cases") or []
    labels = labels_doc.get("labels") or []

    scripts_dir = (checkout / "skill" / "scripts").resolve()
    if not scripts_dir.is_dir():
        return {"score": None, "passed": False, "failure_reason": "missing_scripts_dir"}

    denied_subpaths = [
        checkout.resolve() / ".git",
        checkout.resolve() / "benchmarks",
        _HOST_BENCHMARKS_DIR.resolve(),
        default_registry_dir().resolve(),
    ]
    denied_literals = [
        checkout.resolve() / ".git",
        scripts_dir / "nestra_climb_eval.py",
        scripts_dir / "nestra_app_perf.py",
    ]
    t_start = time.perf_counter()
    responses, latencies_ms, phase_samples, memory_mb, fail_reason = _run_sandboxed_app_chat(
        scripts_dir=scripts_dir,
        cases=cases,
        denied_subpaths=denied_subpaths,
        denied_literals=denied_literals,
        timeout_s=timeout_s,
    )
    if fail_reason is not None or responses is None:
        return {
            "score": None,
            "passed": False,
            "failure_reason": fail_reason or "candidate_error",
            "elapsed_s": round(time.perf_counter() - t_start, 3),
            "holdout": bool(holdout),
            "profile": "app_chat",
        }

    verdict = _judge_app_chat_responses(
        responses,
        labels,
        latencies_ms,
        phase_samples,
        memory_mb,
        holdout=holdout,
    )
    verdict["elapsed_s"] = round(time.perf_counter() - t_start, 3)
    verdict["holdout"] = bool(holdout)
    verdict["profile"] = "app_chat"
    return verdict


def _measure_registered_latency(
    checkout: Path,
    record: dict[str, Any],
    pdir: Path,
    *,
    holdout: bool,
    timeout_s: float,
) -> dict[str, Any]:
    inputs_doc = _read_json_nofollow(pdir / ("holdout_inputs.json" if holdout else "dev_inputs.json"), label="latency_inputs")
    labels_doc = _read_json_nofollow(pdir / ("holdout_labels.json" if holdout else "dev_labels.json"), label="latency_labels")
    cases = inputs_doc.get("cases") or []
    labels = labels_doc.get("labels") or []
    runner = record["runner"]
    runner_kind = runner["kind"]
    is_app_perf = record.get("kind") == "app_perf"
    aggregation = "p95_ms" if is_app_perf else runner.get("aggregation", "total_ms")

    denied_subpaths = [
        checkout.resolve() / ".git",
        pdir.resolve(),
        default_registry_dir().resolve(),
        _HOST_BENCHMARKS_DIR.resolve(),
    ]
    denied_literals = [checkout.resolve() / ".git"]

    t_start = time.perf_counter()
    phase_samples: dict[str, list[float]] = {"host": [], "decode": []}
    memory_mb: float | None = None

    if runner_kind == "python_entry":
        module_rel = _validate_safe_rel_path(runner["entry_module"], must_end_with=".py")
        callable_name = _validate_identifier(runner["entry_callable"])
        target_file = checkout.resolve() / module_rel
        if target_file.is_symlink() or not target_file.is_file():
            return {"score": None, "passed": False, "failure_reason": "candidate_missing_entry"}
        responses, latencies_ms, phase_samples, memory_mb, fail_reason = _run_sandboxed_entry_latency(
            checkout=checkout,
            module_rel=module_rel,
            callable_name=callable_name,
            cases=cases,
            denied_subpaths=denied_subpaths,
            denied_literals=denied_literals,
            timeout_s=timeout_s,
        )
        if fail_reason is not None or responses is None:
            return {
                "score": None,
                "passed": False,
                "failure_reason": fail_reason or "candidate_error",
                "elapsed_s": round(time.perf_counter() - t_start, 3),
                "holdout": bool(holdout),
                "profile": record["profile"],
            }
    elif runner_kind == "python_cli":
        script_rel = _validate_safe_rel_path(runner["script"], must_end_with=".py")
        fixed_args = _validate_cli_args(runner.get("args") or [])
        script_file = checkout.resolve() / script_rel
        if script_file.is_symlink() or not script_file.is_file():
            return {"score": None, "passed": False, "failure_reason": "candidate_missing_script"}
        responses = []
        latencies_ms = []
        mem_readings: list[float] = []
        deadline = time.monotonic() + timeout_s
        for case in cases:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {
                    "score": None,
                    "passed": False,
                    "failure_reason": "timeout",
                    "elapsed_s": round(time.perf_counter() - t_start, 3),
                    "holdout": bool(holdout),
                    "profile": record["profile"],
                }
            req_bytes = json.dumps(case["request"], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            rc, stdout_b, _stderr_b, elapsed_ms, timed_out, req_mem_mb = _run_sandboxed_oneshot(
                argv=["-I", "-B", str(script_file), *fixed_args],
                cwd=checkout,
                stdin_bytes=req_bytes,
                readable_roots=[checkout.resolve()],
                denied_subpaths=denied_subpaths,
                denied_literals=denied_literals,
                timeout_s=remaining,
            )
            if req_mem_mb is not None:
                mem_readings.append(req_mem_mb)
            if timed_out:
                return {
                    "score": None,
                    "passed": False,
                    "failure_reason": "timeout",
                    "elapsed_s": round(time.perf_counter() - t_start, 3),
                    "holdout": bool(holdout),
                    "profile": record["profile"],
                }
            if rc != 0:
                return {
                    "score": None,
                    "passed": False,
                    "failure_reason": "candidate_error",
                    "elapsed_s": round(time.perf_counter() - t_start, 3),
                    "holdout": bool(holdout),
                    "profile": record["profile"],
                }
            t_dec0 = time.perf_counter()
            try:
                parsed = json.loads(stdout_b.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return {
                    "score": None,
                    "passed": False,
                    "failure_reason": "invalid_output",
                    "elapsed_s": round(time.perf_counter() - t_start, 3),
                    "holdout": bool(holdout),
                    "profile": record["profile"],
                }
            decode_ms = (time.perf_counter() - t_dec0) * 1000.0
            responses.append({"id": case["id"], "response": parsed})
            latencies_ms.append(elapsed_ms + decode_ms)
            phase_samples["host"].append(elapsed_ms)
            phase_samples["decode"].append(decode_ms)
        memory_mb = max(mem_readings) if mem_readings else None
    else:
        raise ValueError(f"evaluator_tamper:unsupported_runner_kind:{runner_kind}")

    verdict = _judge_latency_responses(
        responses,
        labels,
        latencies_ms,
        aggregation,
        app_perf_scenario=(record.get("scenario") or record["profile"]) if is_app_perf else None,
        phase_samples=phase_samples if is_app_perf else None,
        memory_mb=memory_mb if is_app_perf else None,
        holdout=holdout,
    )
    verdict["elapsed_s"] = round(time.perf_counter() - t_start, 3)
    verdict["holdout"] = bool(holdout)
    verdict["profile"] = record["profile"]
    return verdict


def measure(
    repo: Path,
    checkout: Path,
    spec: dict[str, Any],
    *,
    holdout: bool = False,
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    """Contract entrypoint: run exactly one isolated sample from `checkout` under `timeout_s`.

    Returns dict with `score: float | None` and `passed: bool` (plus safe diagnostics, and
    `app_performance` for v0.27 app performance profiles).
    - Candidate failures (crash, timeout, invalid output, guard fail) -> `passed: False`.
    - Sandbox/host infrastructure errors -> `RuntimeError`.
    - Spec/digest/fixture/immutable-path tamper -> `ValueError`.
    """
    if not isinstance(timeout_s, (int, float)) or isinstance(timeout_s, bool) or timeout_s <= 0:
        raise ValueError("invalid_timeout_s")
    if not isinstance(spec, dict) or not isinstance(spec.get("profile"), str):
        raise ValueError("evaluator_tamper:missing_spec_profile")

    repo_path = Path(repo)
    checkout_path = Path(checkout)
    _reject_symlink_chain(repo_path, label="repo")
    _reject_symlink_chain(checkout_path, label="checkout")
    if not repo_path.is_dir():
        raise ValueError(CALIBRATION_REQUIRED)
    if not checkout_path.is_dir():
        raise ValueError("evaluator_tamper:checkout_not_directory")

    profile_name = spec["profile"]
    fresh = profile(repo_path, profile_name)
    _verify_spec_against_fresh(spec, fresh)
    _verify_immutable_paths_in_checkout(repo_path, checkout_path, fresh["immutable_paths"])

    # Fail closed on unsupported/missing sandbox before executing anything.
    check_sandbox_support()

    loaded = _load_registered_record(repo_path, profile_name)
    if loaded is not None:
        record, pdir = loaded
        if record.get("calibrated") is not True:
            raise ValueError(CALIBRATION_REQUIRED)
        if record["kind"] in ("latency", "app_perf"):
            return _measure_registered_latency(checkout_path, record, pdir, holdout=holdout, timeout_s=float(timeout_s))
        raise ValueError(f"evaluator_tamper:unsupported_profile_kind:{record['kind']}")

    if profile_name == "routing" and _is_nestra_repo(repo_path):
        bundle = _load_and_verify_routing_bundle()
        return _measure_routing(checkout_path, bundle, holdout=holdout, timeout_s=float(timeout_s))

    if profile_name == "app_chat" and _is_nestra_repo(repo_path) and (_HOST_BENCHMARKS_DIR / "app_perf_chat_manifest.json").exists():
        bundle = _load_and_verify_app_chat_bundle()
        return _measure_app_chat(checkout_path, bundle, holdout=holdout, timeout_s=float(timeout_s))

    raise ValueError(CALIBRATION_REQUIRED)


# ---------------------------------------------------------------------------
# Local Mac Trusted Declarative Profile Registration & Calibration
# ---------------------------------------------------------------------------


def _validate_latency_fixtures(inputs_doc: dict[str, Any], labels_doc: dict[str, Any], label: str) -> None:
    cases = inputs_doc.get("cases")
    labels = labels_doc.get("labels")
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"invalid_{label}_inputs:empty_cases")
    if not isinstance(labels, list) or len(labels) != len(cases):
        raise ValueError(f"invalid_{label}_labels:count_mismatch")
    case_ids = [c.get("id") for c in cases if isinstance(c, dict) and isinstance(c.get("id"), str)]
    label_ids = [l.get("id") for l in labels if isinstance(l, dict) and isinstance(l.get("id"), str)]
    if len(case_ids) != len(cases) or len(set(case_ids)) != len(cases):
        raise ValueError(f"invalid_{label}_inputs:duplicate_or_missing_ids")
    if set(case_ids) != set(label_ids):
        raise ValueError(f"invalid_{label}_labels:id_mismatch")


def register_profile(
    *,
    repo: Path,
    name: str,
    kind: str = "auto",
    runner_kind: str,
    target: float,
    min_delta: float,
    fixtures_path: Path,
    labels_path: Path,
    holdout_fixtures_path: Path,
    holdout_labels_path: Path,
    allowed_scope: list[str],
    immutable_paths: list[str] | None = None,
    guards: list[str] | None = None,
    entry_module: str | None = None,
    entry_callable: str | None = None,
    script: str | None = None,
    cli_args: list[str] | None = None,
    aggregation: str | None = None,
    scenario: str | None = None,
    registry_dir: Path | None = None,
) -> dict[str, Any]:
    """Register a trusted declarative profile on the local Mac (NO arbitrary project commands).

    Supports:
    - v0.27 app performance profiles (`app_start`, `app_chat`, `app_chart`, `app_latency`, or
      `kind="app_perf"`): genuine measured `p95` (ms, `direction="min"`, `sampling="paired_ab"`),
      returning the additive `app_performance` contract object.
    - Legacy `latency` profiles (`kind="latency"` with non-`app_*` names): unchanged behavior.

    Snapshots fixtures + separated labels + holdout into the local Mac registry (`0o600`)
    and freezes version/digests. Profile remains uncalibrated until `calibrate_profile` passes.
    """
    repo_path = Path(repo)
    _reject_symlink_chain(repo_path, label="repo")
    if not repo_path.is_dir():
        raise ValueError("repo_not_directory")

    clean_name = _validate_profile_name(name)
    if kind == "auto":
        effective_kind = "app_perf" if clean_name in APP_PERF_PROFILES else "latency"
    elif kind in SUPPORTED_REGISTRATION_KINDS:
        effective_kind = "app_perf" if (kind == "app_perf" or clean_name in APP_PERF_PROFILES) else "latency"
    else:
        raise ValueError(f"unsupported_registration_kind:{kind}")

    if runner_kind not in SUPPORTED_RUNNER_KINDS:
        raise ValueError(f"unsupported_runner_kind:{runner_kind}")

    if effective_kind == "app_perf":
        effective_agg = "p95_ms" if aggregation is None else aggregation
        if effective_agg != "p95_ms":
            raise ValueError(f"app_perf_requires_p95_aggregation:{effective_agg}")
        clean_scenario = _validate_profile_name(scenario) if scenario is not None else clean_name
    else:
        effective_agg = "total_ms" if aggregation is None else aggregation
        if effective_agg not in ("total_ms", "median_ms", "mean_ms"):
            raise ValueError(f"unsupported_aggregation:{effective_agg}")
        clean_scenario = None

    if not isinstance(target, (int, float)) or isinstance(target, bool) or target <= 0:
        raise ValueError("invalid_target")
    if not isinstance(min_delta, (int, float)) or isinstance(min_delta, bool) or min_delta <= 0:
        raise ValueError("invalid_min_delta")

    clean_scope = [_validate_safe_rel_path(p) for p in (allowed_scope or [])]
    if not clean_scope:
        raise ValueError("allowed_scope_required")
    clean_immutable = [_validate_safe_rel_path(p) for p in (immutable_paths or [])]
    clean_guards = [str(g).strip() for g in (guards or []) if str(g).strip()]
    if any(re.search(r"[/\\\r\n]", g) or len(g) > 240 for g in clean_guards):
        raise ValueError("invalid_guard_text")
    if not clean_guards:
        if effective_kind == "app_perf":
            clean_guards = [
                "All request and response fixtures match expected completeness and ordering (100%)",
                "Zero candidate crashes, timeouts, skeleton shortcuts, or malformed JSON responses",
            ]
        else:
            clean_guards = [
                "All request and response fixtures match expected completeness and ordering (100%)",
                "Zero candidate crashes, timeouts, or malformed JSON responses",
            ]

    if runner_kind == "python_entry":
        clean_mod = _validate_safe_rel_path(entry_module, must_end_with=".py")
        clean_fn = _validate_identifier(entry_callable)
        if not (repo_path / clean_mod).is_file():
            raise ValueError(f"entry_module_not_found:{clean_mod}")
        runner = {
            "kind": "python_entry",
            "entry_module": clean_mod,
            "entry_callable": clean_fn,
            "aggregation": effective_agg,
        }
    else:
        clean_script = _validate_safe_rel_path(script, must_end_with=".py")
        clean_args = _validate_cli_args(cli_args)
        if not (repo_path / clean_script).is_file():
            raise ValueError(f"script_not_found:{clean_script}")
        runner = {
            "kind": "python_cli",
            "script": clean_script,
            "args": clean_args,
            "aggregation": effective_agg,
        }

    # Read & validate separate dev and holdout fixture files.
    dev_inputs = _read_json_nofollow(Path(fixtures_path), label="dev_inputs")
    dev_labels = _read_json_nofollow(Path(labels_path), label="dev_labels")
    holdout_inputs = _read_json_nofollow(Path(holdout_fixtures_path), label="holdout_inputs")
    holdout_labels = _read_json_nofollow(Path(holdout_labels_path), label="holdout_labels")
    _validate_latency_fixtures(dev_inputs, dev_labels, "dev")
    _validate_latency_fixtures(holdout_inputs, holdout_labels, "holdout")

    dev_ids = {c["id"] for c in dev_inputs["cases"]}
    hold_ids = {c["id"] for c in holdout_inputs["cases"]}
    if not dev_ids.isdisjoint(hold_ids):
        raise ValueError("overlapping_dev_and_holdout_case_ids")

    reg_root = (registry_dir or default_registry_dir()).expanduser()
    pdir = reg_root / _repo_registry_key(repo_path) / clean_name
    _reject_symlink_chain(reg_root, label="registry_root")
    pdir.mkdir(parents=True, exist_ok=True)
    os.chmod(reg_root, 0o700)
    os.chmod(pdir.parent, 0o700)
    os.chmod(pdir, 0o700)

    # Snapshot all 4 files into trusted registry (outside candidate repo) with 0o600 permissions.
    _atomic_write_json_0600(pdir / "dev_inputs.json", dev_inputs)
    _atomic_write_json_0600(pdir / "dev_labels.json", dev_labels)
    _atomic_write_json_0600(pdir / "holdout_inputs.json", holdout_inputs)
    _atomic_write_json_0600(pdir / "holdout_labels.json", holdout_labels)

    digests = {
        "dev_inputs": _sha256_file(pdir / "dev_inputs.json", label="dev_inputs"),
        "dev_labels": _sha256_file(pdir / "dev_labels.json", label="dev_labels"),
        "holdout_inputs": _sha256_file(pdir / "holdout_inputs.json", label="holdout_inputs"),
        "holdout_labels": _sha256_file(pdir / "holdout_labels.json", label="holdout_labels"),
    }

    record_body: dict[str, Any] = {
        "profile": clean_name,
        "kind": effective_kind,
        "repo_resolved": str(repo_path.resolve()),
        "evaluator_version": EVALUATOR_VERSION,
        "metric": "p95" if effective_kind == "app_perf" else "latency",
        "unit": "ms",
        "direction": "min",
        "target": float(target),
        "min_delta": float(min_delta),
        "sampling": "paired_ab",
        "guards": clean_guards,
        "immutable_paths": clean_immutable,
        "allowed_scope": clean_scope,
        "runner": runner,
        "digests": digests,
        "registered_at": _utc_now(),
        "calibrated": False,
        "calibration": None,
    }
    if clean_scenario is not None:
        record_body["scenario"] = clean_scenario
    record_body["evaluator_sha256"] = _compute_registered_evaluator_sha256(record_body)
    record = dict(record_body)
    record["record_sha256"] = _canonical_hash(record_body)
    _atomic_write_json_0600(pdir / "profile.json", record)
    return record


def _git_head_sha_optional(repo: Path) -> str | None:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except OSError:
        pass
    return None


def calibrate_profile(
    *,
    repo: Path,
    name: str,
    samples: int = 5,
    warmup: int = 1,
    timeout_s: float = 60.0,
    accept_calibrated_delta: bool = True,
    registry_dir: Path | None = None,
) -> dict[str, Any]:
    """Calibrate a locally registered profile on `repo`, measuring repeatability & noise floor.

    Marks the profile calibrated and seals its `evaluator_sha256` only if ALL baseline
    samples pass correctness guards cleanly inside the macOS Seatbelt sandbox.
    """
    if samples < 3 or samples > 25:
        raise ValueError("samples_out_of_range")
    if warmup < 0 or warmup > 5:
        raise ValueError("warmup_out_of_range")

    repo_path = Path(repo)
    _reject_symlink_chain(repo_path, label="repo")
    clean_name = _validate_profile_name(name)
    loaded = _load_registered_record(repo_path, clean_name, registry_dir=registry_dir)
    if loaded is None:
        raise ValueError(f"profile_not_registered:{clean_name}")
    record, pdir = loaded

    check_sandbox_support()

    # Warmup runs (discarded from statistics, still must pass guards).
    for _ in range(warmup):
        warm = _measure_registered_latency(repo_path, record, pdir, holdout=False, timeout_s=timeout_s)
        if not warm.get("passed") or warm.get("score") is None:
            raise RuntimeError(f"calibration_baseline_failed:{warm.get('failure_reason')}:{warm.get('guard_failures')}")

    measured: list[float] = []
    for _ in range(samples):
        res = _measure_registered_latency(repo_path, record, pdir, holdout=False, timeout_s=timeout_s)
        if not res.get("passed") or res.get("score") is None:
            raise RuntimeError(f"calibration_baseline_failed:{res.get('failure_reason')}:{res.get('guard_failures')}")
        measured.append(float(res["score"]))

    # Also verify holdout passes cleanly on baseline (without leaking holdout details).
    holdout_check = _measure_registered_latency(repo_path, record, pdir, holdout=True, timeout_s=timeout_s)
    if not holdout_check.get("passed") or holdout_check.get("score") is None:
        raise RuntimeError(f"calibration_holdout_failed:{holdout_check.get('failure_reason')}")

    med = float(statistics.median(measured))
    sorted_s = sorted(measured)
    q1 = sorted_s[len(sorted_s) // 4]
    q3 = sorted_s[(3 * len(sorted_s)) // 4]
    iqr = float(q3 - q1)
    mad = float(statistics.median([abs(x - med) for x in measured]))
    spread_ms = float(max(measured) - min(measured))
    noise_floor = round(max(2.0 * iqr, 2.0 * mad, 0.5), 3)
    drift_tolerance_ms = round(max(4.0 * noise_floor, 0.35 * med, 10.0), 3)

    new_min_delta = float(record["min_delta"])
    if noise_floor > new_min_delta:
        if accept_calibrated_delta:
            new_min_delta = round(noise_floor, 3)
        else:
            raise ValueError(f"min_delta_below_noise_floor:{new_min_delta}<{noise_floor}")

    calibration_report = {
        "calibrated_at": _utc_now(),
        "base_commit": _git_head_sha_optional(repo_path),
        "samples": [round(x, 3) for x in measured],
        "warmup": warmup,
        "median_ms": round(med, 3),
        "min_ms": round(min(measured), 3),
        "max_ms": round(max(measured), 3),
        "iqr_ms": round(iqr, 3),
        "mad_ms": round(mad, 3),
        "spread_ms": round(spread_ms, 3),
        "noise_floor": noise_floor,
        "drift_tolerance_ms": drift_tolerance_ms,
        "holdout_baseline_passed": True,
        "holdout_baseline_ms": round(float(holdout_check["score"]), 3),
        "platform": sys.platform,
        "python_version": ".".join(str(x) for x in sys.version_info[:3]),
    }

    body = {k: v for k, v in record.items() if k != "record_sha256"}
    body["min_delta"] = new_min_delta
    body["calibrated"] = True
    body["calibration"] = calibration_report
    body["evaluator_sha256"] = _compute_registered_evaluator_sha256(body)
    sealed = dict(body)
    sealed["record_sha256"] = _canonical_hash(body)
    _atomic_write_json_0600(pdir / "profile.json", sealed)
    return {
        "profile": _public_profile_from_record(sealed),
        "calibration": calibration_report,
    }


def evaluate_paired_ab(
    *,
    repo: Path,
    baseline_checkout: Path,
    candidate_checkout: Path,
    spec: dict[str, Any],
    pairs: int = 5,
    warmup: int = 1,
    holdout: bool = False,
    timeout_s: float = 60.0,
    noise_floor: float | None = None,
    drift_tolerance_ms: float | None = None,
) -> dict[str, Any]:
    """Run calibrated paired A/B comparison (alternating AB / BA order) using `measure()`.

    Implements the design rule:
    - `warmup` discarded pairs, then `pairs` alternating pairs (`A,B`, `B,A`, ...).
    - Gain = `baseline - candidate` for `min`, or `candidate - baseline` for `max`.
    - Requires ALL samples to pass guards, `median(diffs) >= threshold`, wins >= `ceil(0.8 * pairs)` (4/5),
      and `median(baseline) - median(candidate) >= threshold` (direction-adjusted), plus drift within tolerance.
    """
    direction = spec.get("direction", "min")
    min_delta = float(spec.get("min_delta", 0.0))
    calibrated_median_ms: float | None = None
    if noise_floor is None or drift_tolerance_ms is None:
        details = profile_details(repo, spec["profile"])
        cal_info = details.get("calibration") or {}
        if noise_floor is None:
            noise_floor = float(details.get("noise_floor", 0.0))
        if drift_tolerance_ms is None:
            drift_tolerance_ms = float(cal_info.get("drift_tolerance_ms", 0.0))
        if cal_info.get("median_ms") is not None:
            calibrated_median_ms = float(cal_info["median_ms"])
    threshold = max(min_delta, float(noise_floor))

    for _ in range(warmup):
        w_base = measure(repo, baseline_checkout, spec, holdout=holdout, timeout_s=timeout_s)
        w_cand = measure(repo, candidate_checkout, spec, holdout=holdout, timeout_s=timeout_s)
        if not w_base.get("passed"):
            return {"outcome": "infra", "passed": False, "reason": "baseline_warmup_failed", "baseline_sample": w_base}
        if not w_cand.get("passed"):
            return {
                "outcome": "guard",
                "passed": False,
                "reason": w_cand.get("failure_reason") or "candidate_warmup_failed",
                "candidate_score": w_cand.get("score"),
                "guard_failures": w_cand.get("guard_failures") or [],
            }

    raw_pairs: list[dict[str, Any]] = []
    base_scores: list[float] = []
    cand_scores: list[float] = []
    diffs: list[float] = []
    base_app_perfs: list[dict[str, Any]] = []
    cand_app_perfs: list[dict[str, Any]] = []

    for idx in range(pairs):
        order = "AB" if idx % 2 == 0 else "BA"
        if order == "AB":
            res_base = measure(repo, baseline_checkout, spec, holdout=holdout, timeout_s=timeout_s)
            res_cand = measure(repo, candidate_checkout, spec, holdout=holdout, timeout_s=timeout_s)
        else:
            res_cand = measure(repo, candidate_checkout, spec, holdout=holdout, timeout_s=timeout_s)
            res_base = measure(repo, baseline_checkout, spec, holdout=holdout, timeout_s=timeout_s)

        if not res_base.get("passed") or res_base.get("score") is None:
            return {"outcome": "infra", "passed": False, "reason": "baseline_sample_failed", "pairs": raw_pairs}
        if not res_cand.get("passed") or res_cand.get("score") is None:
            out_guard: dict[str, Any] = {
                "outcome": "guard",
                "passed": False,
                "reason": res_cand.get("failure_reason") or "candidate_guard_failed",
                "candidate_score": res_cand.get("score"),
                "guard_failures": res_cand.get("guard_failures") or [],
                "pairs": raw_pairs,
            }
            if isinstance(res_cand.get("app_performance"), dict):
                out_guard["candidate_app_performance"] = res_cand["app_performance"]
            return out_guard

        b_val = float(res_base["score"])
        c_val = float(res_cand["score"])
        diff = (b_val - c_val) if direction == "min" else (c_val - b_val)
        base_scores.append(b_val)
        cand_scores.append(c_val)
        diffs.append(diff)
        if isinstance(res_base.get("app_performance"), dict):
            base_app_perfs.append(res_base["app_performance"])
        if isinstance(res_cand.get("app_performance"), dict):
            cand_app_perfs.append(res_cand["app_performance"])
        raw_pairs.append({"pair": idx + 1, "order": order, "baseline": round(b_val, 3), "candidate": round(c_val, 3), "gain": round(diff, 3)})

    base_med = float(statistics.median(base_scores))
    cand_med = float(statistics.median(cand_scores))
    diff_med = float(statistics.median(diffs))
    med_gain = (base_med - cand_med) if direction == "min" else (cand_med - base_med)
    wins = sum(1 for d in diffs if d > 0)
    required_wins = max(1, (4 * pairs + 4) // 5)  # 4/5 for pairs=5
    sorted_base = sorted(base_scores)
    base_iqr = sorted_base[(3 * len(sorted_base)) // 4] - sorted_base[len(sorted_base) // 4]
    base_spread = max(base_scores) - min(base_scores)
    median_shift = abs(base_med - calibrated_median_ms) if calibrated_median_ms is not None else 0.0

    if drift_tolerance_ms and (base_iqr > drift_tolerance_ms or median_shift > drift_tolerance_ms):
        outcome = "drift"
        kept = False
    elif diff_med >= threshold and med_gain >= threshold and wins >= required_wins:
        outcome = "kept"
        kept = True
    elif diff_med < 0 or med_gain < 0:
        outcome = "regression"
        kept = False
    else:
        outcome = "noise"
        kept = False

    def _agg_app_perf(items: list[dict[str, Any]], *, verified_flag: bool) -> dict[str, Any] | None:
        if not items:
            return None
        phase_keys = sorted({k for ap in items for k in (ap.get("phases_ms") or {})})
        phases_med = {
            k: round(float(statistics.median([ap["phases_ms"][k] for ap in items if k in (ap.get("phases_ms") or {})])), 3)
            for k in phase_keys
        }
        mems = [float(ap["memory_mb"]) for ap in items if ap.get("memory_mb") is not None]
        return _build_app_performance(
            scenario=str(items[0]["scenario"]),
            p50_ms=float(statistics.median([float(ap["p50_ms"]) for ap in items])),
            p95_ms=float(statistics.median([float(ap["p95_ms"]) for ap in items])),
            samples=int(sum(int(ap["samples"]) for ap in items)),
            phases_ms=phases_med,
            memory_mb=max(mems) if mems else None,
            source=str(items[0]["source"]),
            verified=verified_flag,
        )

    result: dict[str, Any] = {
        "outcome": outcome,
        "kept": kept,
        "passed": True,
        "baseline_median": round(base_med, 3),
        "candidate_median": round(cand_med, 3),
        "median_diff": round(diff_med, 3),
        "median_gain": round(med_gain, 3),
        "wins": wins,
        "required_wins": required_wins,
        "threshold": round(threshold, 3),
        "noise_floor": round(float(noise_floor), 3),
        "baseline_iqr": round(base_iqr, 3),
        "baseline_spread": round(base_spread, 3),
        "median_shift": round(median_shift, 3),
        "pairs": raw_pairs,
    }
    b_ap = _agg_app_perf(base_app_perfs, verified_flag=bool(holdout))
    c_ap = _agg_app_perf(cand_app_perfs, verified_flag=bool(holdout and kept))
    if b_ap is not None:
        result["baseline_app_performance"] = b_ap
    if c_ap is not None:
        result["candidate_app_performance"] = c_ap
    return result


# ---------------------------------------------------------------------------
# Local Mac CLI
# ---------------------------------------------------------------------------


def _build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="nestra_climb_eval",
        description="Local Mac trusted declarative evaluator profile registration, calibration, and measurement CLI.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List ready trusted profiles for a repo.")
    p_list.add_argument("--repo", required=True, type=Path)

    p_verify = sub.add_parser("verify", help="Verify frozen evaluator digest, fixtures, and macOS sandbox.")
    p_verify.add_argument("--repo", required=True, type=Path)
    p_verify.add_argument("--name", default=None)

    p_reg = sub.add_parser("register", help="Register a declarative latency or app_perf profile locally on this Mac.")
    p_reg.add_argument("--repo", required=True, type=Path)
    p_reg.add_argument("--name", required=True)
    p_reg.add_argument("--kind", default="auto", choices=["auto", "latency", "app_perf"])
    p_reg.add_argument("--scenario", default=None, help="Optional scenario label for app_perf profiles (defaults to profile name).")
    p_reg.add_argument("--runner-kind", required=True, choices=list(SUPPORTED_RUNNER_KINDS))
    p_reg.add_argument("--entry-module", default=None)
    p_reg.add_argument("--entry-callable", default=None)
    p_reg.add_argument("--script", default=None)
    p_reg.add_argument("--arg", action="append", default=[], dest="cli_args")
    p_reg.add_argument("--aggregation", default=None, choices=list(SUPPORTED_AGGREGATIONS))
    p_reg.add_argument("--target", required=True, type=float)
    p_reg.add_argument("--min-delta", required=True, type=float)
    p_reg.add_argument("--fixtures", required=True, type=Path)
    p_reg.add_argument("--labels", required=True, type=Path)
    p_reg.add_argument("--holdout-fixtures", required=True, type=Path)
    p_reg.add_argument("--holdout-labels", required=True, type=Path)
    p_reg.add_argument("--allowed-scope", action="append", required=True)
    p_reg.add_argument("--immutable-path", action="append", default=[])
    p_reg.add_argument("--guard", action="append", default=[])

    p_cal = sub.add_parser("calibrate", help="Calibrate a registered profile on a clean baseline checkout.")
    p_cal.add_argument("--repo", required=True, type=Path)
    p_cal.add_argument("--name", required=True)
    p_cal.add_argument("--samples", type=int, default=5)
    p_cal.add_argument("--warmup", type=int, default=1)
    p_cal.add_argument("--timeout-s", type=float, default=60.0)
    p_cal.add_argument("--strict-min-delta", action="store_true", help="Fail if min_delta is below calibrated noise floor.")

    p_meas = sub.add_parser("measure", help="Run one isolated sandboxed sample from a checkout.")
    p_meas.add_argument("--repo", required=True, type=Path)
    p_meas.add_argument("--checkout", required=True, type=Path)
    p_meas.add_argument("--name", default=None)
    p_meas.add_argument("--holdout", action="store_true")
    p_meas.add_argument("--timeout-s", type=float, default=60.0)

    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    try:
        if args.command == "list":
            out = {"repo": str(args.repo.resolve()), "profiles": list_profiles(args.repo)}
        elif args.command == "verify":
            sandbox_path = check_sandbox_support()
            prof = profile(args.repo, args.name)
            out = {"ok": True, "sandbox_exec": str(sandbox_path), "profile": prof}
        elif args.command == "register":
            rec = register_profile(
                repo=args.repo,
                name=args.name,
                kind=args.kind,
                runner_kind=args.runner_kind,
                target=args.target,
                min_delta=args.min_delta,
                fixtures_path=args.fixtures,
                labels_path=args.labels,
                holdout_fixtures_path=args.holdout_fixtures,
                holdout_labels_path=args.holdout_labels,
                allowed_scope=args.allowed_scope,
                immutable_paths=args.immutable_path,
                guards=args.guard,
                entry_module=args.entry_module,
                entry_callable=args.entry_callable,
                script=args.script,
                cli_args=args.cli_args,
                aggregation=args.aggregation,
                scenario=args.scenario,
            )
            out = {
                "ok": True,
                "calibrated": False,
                "profile": rec["profile"],
                "evaluator_sha256": rec["evaluator_sha256"],
                "digests": rec["digests"],
                "next": f"Run calibrate --repo {args.repo} --name {args.name}",
            }
        elif args.command == "calibrate":
            out = {
                "ok": True,
                **calibrate_profile(
                    repo=args.repo,
                    name=args.name,
                    samples=args.samples,
                    warmup=args.warmup,
                    timeout_s=args.timeout_s,
                    accept_calibrated_delta=not args.strict_min_delta,
                ),
            }
        elif args.command == "measure":
            spec = profile(args.repo, args.name)
            out = measure(args.repo, args.checkout, spec, holdout=args.holdout, timeout_s=args.timeout_s)
        else:
            raise ValueError(f"unknown_command:{args.command}")
    except (ValueError, RuntimeError) as exc:
        sys.stderr.write(json.dumps({"ok": False, "error": str(exc)}) + "\n")
        return 1

    sys.stdout.write(json.dumps(out, indent=2, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
