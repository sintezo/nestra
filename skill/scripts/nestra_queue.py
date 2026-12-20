#!/usr/bin/env python3
"""Nestra 0.31 durable bounded owner-approved queue, device evidence, and learning CLI.

Pure Python standard-library module providing:
1. Immutable owner-approved queue (``queue.json``) + append-only ledger (``queue.jsonl``)
   binding SHA-256 hashes of every item's ``pipeline.json`` at approval time.
2. Lazy integration with ``nestra_pipeline`` (``snapshot`` & ``advance(state, deadline=...)``),
   enforcing DAG dependencies, priority ordering (higher integer runs first),
   crash recovery, cancellation, owner-revocation stop, absolute Unix deadlines,
   wall-time / attempt / call / token budgets, and independent progress past
   blocked or waiting items.
3. Honest incomplete usage aggregation (``tokens=None`` whenever any active item
   has unreported calls; never drops failed/blocked/cancelled work).
4. Read-only, zero-side-effect integration entry points:
   - ``extras(state: Path) -> dict`` (optional ``queue``, ``learning``, ``device_verified``)
   - ``device_verified(state: Path, head: str, scenario: str) -> bool``
5. CLI ``main(argv)`` invoked as ``nestra queue ...``.

Zero third-party dependencies (Python 3.9+ stdlib).
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

import nestra_learning as learning

SCHEMA_VERSION = "0.31"
QUEUE_APPROVAL_FILENAME = "queue.json"
QUEUE_LEDGER_FILENAME = "queue.jsonl"
QUEUE_LOCK_FILENAME = ".queue.lock"
QUEUE_RUN_LOCK_FILENAME = ".queue.run.lock"
QUEUE_REF_FILENAME = "queue_ref.json"
DEFAULT_MAX_ATTEMPTS_PER_ITEM = 5

PIPELINE_STATUSES = frozenset({
    "ready",
    "running",
    "waiting",
    "blocked",
    "completed",
    "interrupted",
    "expired",
})
_TERMINAL_ITEM_STATUSES = frozenset({"completed", "blocked", "expired", "interrupted", "cancelled"})
_OWNER_ERROR_MARKERS = (
    "owner_changed",
    "owner_revoked",
    "permission_revoked",
    "approval_revoked",
    "unauthorized",
    "revoked",
    "owner_mismatch",
)
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

# Re-export learning & device evidence APIs directly from nestra_queue
device_verified = learning.device_verified
import_device_evidence = learning.import_device_evidence
read_device_evidence = learning.read_device_evidence
record_pipeline_outcome = learning.record_pipeline_outcome
record_reliability = learning.record_reliability
register_policies = learning.register_policies
export_learning_dataset = learning.export_learning_dataset
evaluate_learning_gates = learning.evaluate_learning_gates
learning_status = learning.learning_status


class QueueError(ValueError):
    """Base error for durable queue validation and runtime invariants."""


class QueueIntegrityError(QueueError):
    """Raised when queue.json or queue.jsonl fails hash or sequence verification."""


class QueueAuthorityError(QueueError):
    """Raised on owner revocation or invalid authority state."""


# ---------------------------------------------------------------------------
# Lazy pipeline module loader & snapshot normalization
# ---------------------------------------------------------------------------

def _load_pipeline_module() -> Any:
    import nestra_pipeline as p  # noqa: PLC0415
    return p


def _normalize_pipeline_snapshot(raw: Any, *, expected_pipeline_id: str | None = None) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise QueueError("invalid_pipeline_snapshot:expected_mapping")
    pid = str(raw.get("pipeline_id") or "").strip()
    if not pid:
        raise QueueError("invalid_pipeline_snapshot:missing_pipeline_id")
    if expected_pipeline_id is not None and pid != expected_pipeline_id:
        raise QueueIntegrityError(f"pipeline_id_mismatch:{pid}!={expected_pipeline_id}")

    status = str(raw.get("status") or "").strip().lower()
    if status not in PIPELINE_STATUSES:
        raise QueueError(f"invalid_pipeline_snapshot:invalid_status:{status!r}")

    verified_raw = raw.get("verified")
    if type(verified_raw) is not bool:
        raise QueueError("invalid_pipeline_snapshot:verified_must_be_bool")

    calls_raw = raw.get("calls", 0)
    reported_raw = raw.get("reported", 0)
    if not learning._is_nonneg_int(calls_raw):
        raise QueueError("invalid_pipeline_snapshot:invalid_calls")
    if not learning._is_nonneg_int(reported_raw) or reported_raw > calls_raw:
        raise QueueError("invalid_pipeline_snapshot:invalid_reported")

    tokens_raw = raw.get("tokens")
    if tokens_raw is not None and not learning._is_nonneg_int(tokens_raw):
        raise QueueError("invalid_pipeline_snapshot:invalid_tokens")

    complete_tokens = calls_raw > 0 and reported_raw == calls_raw and tokens_raw is not None
    tokens: int | None = tokens_raw if complete_tokens else None
    raw_known = raw.get("known_tokens")
    if tokens_raw is not None:
        known_tokens = tokens_raw
    elif learning._is_nonneg_int(raw_known):
        known_tokens = raw_known
    else:
        known_tokens = 0

    elapsed_raw = raw.get("elapsed_s", 0.0)
    if not learning._is_nonneg_num(elapsed_raw):
        raise QueueError("invalid_pipeline_snapshot:invalid_elapsed_s")
    wall_raw = raw.get("wall_s")
    if wall_raw is not None and not learning._is_nonneg_num(wall_raw):
        raise QueueError("invalid_pipeline_snapshot:invalid_wall_s")

    out: dict[str, Any] = {
        "pipeline_id": pid,
        "goal": str(raw.get("goal") or ""),
        "phase": str(raw.get("phase") or ""),
        "status": status,
        "verified": verified_raw,
        "next_action": raw.get("next_action"),
        "elapsed_s": round(float(elapsed_raw), 4),
        "wall_s": round(float(wall_raw), 4) if wall_raw is not None else None,
        "calls": calls_raw,
        "reported": reported_raw,
        "tokens": tokens,
        "known_tokens": known_tokens,
    }
    for opt_key in ("candidate_head", "head", "candidate_sha"):
        cand = learning._normalize_sha(raw.get(opt_key))
        if cand is not None:
            out["candidate_head"] = cand
            break
    return out


def _is_owner_error(exc: BaseException) -> bool:
    if isinstance(exc, (PermissionError, QueueAuthorityError)):
        return True
    msg = str(exc).strip().lower()
    return any(marker in msg for marker in _OWNER_ERROR_MARKERS)


# ---------------------------------------------------------------------------
# Queue locking & ledger I/O
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _queue_lock(queue_dir: Path, filename: str = QUEUE_LOCK_FILENAME) -> Iterator[None]:
    if queue_dir.is_symlink():
        raise QueueIntegrityError(f"symlink_forbidden:{queue_dir}")
    queue_dir.mkdir(parents=True, exist_ok=True)
    lock_path = queue_dir / filename
    if lock_path.is_symlink():
        raise QueueIntegrityError(f"symlink_forbidden:{lock_path}")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _rewrite_jsonl_valid(path: Path, entries: Sequence[Mapping[str, Any]]) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise QueueIntegrityError(f"symlink_forbidden:{path}")
    data = "".join(learning._canonical_json(e) + "\n" for e in entries)
    tmp_path = path.parent / f".{path.name}.repair.{os.getpid()}.tmp"
    if tmp_path.is_symlink():
        raise QueueIntegrityError(f"symlink_forbidden:{tmp_path}")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _read_queue_jsonl_readonly(path: Path) -> tuple[list[dict[str, Any]], bool]:
    """Read ``queue.jsonl`` without side effects.

    Returns ``(valid_entries, has_torn_tail)``. Only a trailing partial line
    (typical of crash mid-append) is treated as a torn tail; mid-file corruption
    raises ``QueueIntegrityError``.
    """
    if not learning._is_regular_non_symlink(path):
        raise QueueIntegrityError(f"missing_queue_ledger:{path}")
    raw = path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    entries: list[dict[str, Any]] = []
    has_torn_tail = False
    for idx, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line:
            continue
        is_last = idx == len(lines) - 1
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            if is_last:
                has_torn_tail = True
                break
            raise QueueIntegrityError(f"corrupted_queue_ledger_line:{idx + 1}:{exc.msg}") from exc
        if not isinstance(item, dict):
            if is_last:
                has_torn_tail = True
                break
            raise QueueIntegrityError(f"corrupted_queue_ledger_line:{idx + 1}:expected_object")
        entries.append(item)
    return entries, has_torn_tail


def _queue_approval_digest(approval: Mapping[str, Any]) -> str:
    payload = {k: v for k, v in approval.items() if k != "queue_sha256"}
    return learning._canonical_sha256(payload)


def _load_and_verify_queue_readonly(queue_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
    """Read and verify immutable ``queue.json`` and append-only ``queue.jsonl`` (zero side effects)."""
    qdir = Path(queue_dir)
    if not learning._is_dir_non_symlink(qdir):
        raise QueueIntegrityError(f"missing_queue_dir:{qdir}")
    qjson = qdir / QUEUE_APPROVAL_FILENAME
    qjsonl = qdir / QUEUE_LEDGER_FILENAME
    if not learning._is_regular_non_symlink(qjson):
        raise QueueIntegrityError(f"missing_queue_approval:{qjson}")
    if not learning._is_regular_non_symlink(qjsonl):
        raise QueueIntegrityError(f"missing_queue_ledger:{qjsonl}")

    try:
        qjson_sha = learning._file_sha256(qjson)
        approval = json.loads(qjson.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise QueueIntegrityError(f"invalid_queue_approval:{exc}") from exc

    if not isinstance(approval, dict):
        raise QueueIntegrityError("invalid_queue_approval:expected_object")
    if approval.get("schema_version") != SCHEMA_VERSION:
        raise QueueIntegrityError(f"unsupported_queue_schema:{approval.get('schema_version')!r}")
    if approval.get("queue_sha256") != _queue_approval_digest(approval):
        raise QueueIntegrityError("queue_approval_sha256_mismatch")

    entries, has_torn_tail = _read_queue_jsonl_readonly(qjsonl)
    if not entries or entries[0].get("event") != "QUEUE_APPROVED":
        raise QueueIntegrityError("missing_queue_approved_genesis_event")
    if entries[0].get("queue_json_sha256") != qjson_sha:
        raise QueueIntegrityError("queue_json_file_hash_mismatch")
    if entries[0].get("queue_sha256") != approval.get("queue_sha256"):
        raise QueueIntegrityError("queue_genesis_sha256_mismatch")

    for seq, entry in enumerate(entries, start=1):
        if entry.get("seq") != seq:
            raise QueueIntegrityError(f"queue_ledger_sequence_error:expected_{seq}_got_{entry.get('seq')}")

    return approval, entries, has_torn_tail


def _append_queue_event(
    queue_dir: Path,
    entries: list[dict[str, Any]],
    event: str,
    *,
    now: float,
    **payload: Any,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "seq": len(entries) + 1,
        "ts": learning._utc_now(),
        "at": round(float(now), 6),
        "event": event,
    }
    record.update(payload)
    learning._append_jsonl_record(queue_dir / QUEUE_LEDGER_FILENAME, record)
    entries.append(record)
    return record


# ---------------------------------------------------------------------------
# Dependency graph validation & topological ordering
# ---------------------------------------------------------------------------

def _topological_order(items: Sequence[Mapping[str, Any]]) -> list[str]:
    """Validate DAG dependencies and return deterministic topological order."""
    by_id = {str(it["pipeline_id"]): it for it in items}
    indegree: dict[str, int] = {pid: 0 for pid in by_id}
    dependents: dict[str, list[str]] = {pid: [] for pid in by_id}

    for it in items:
        pid = str(it["pipeline_id"])
        deps = it.get("depends_on") or []
        for dep in deps:
            if dep == pid:
                raise QueueError(f"self_dependency:{pid}")
            if dep not in by_id:
                raise QueueError(f"unknown_dependency:{pid}->{dep}")
            dependents[dep].append(pid)
            indegree[pid] += 1

    ready = sorted(
        [pid for pid, deg in indegree.items() if deg == 0],
        key=lambda p: (-int(by_id[p]["priority"]), int(by_id[p]["order_index"]), p),
    )
    order: list[str] = []
    while ready:
        curr = ready.pop(0)
        order.append(curr)
        for nxt in dependents[curr]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                ready.append(nxt)
                ready.sort(key=lambda p: (-int(by_id[p]["priority"]), int(by_id[p]["order_index"]), p))

    if len(order) != len(by_id):
        raise QueueError("dependency_cycle")
    return order


# ---------------------------------------------------------------------------
# Queue Approval
# ---------------------------------------------------------------------------

def _parse_iso_deadline(iso_str: str) -> float:
    text = iso_str.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return float(dt.timestamp())


def _verify_pipeline_dir_and_hash(state_dir: Path, expected_sha256: str) -> tuple[bool, str | None]:
    """Read-only verification of ``state_dir/pipeline.json`` hash and ``pipeline.jsonl``."""
    if not learning._is_dir_non_symlink(state_dir):
        return False, "pipeline_dir_missing_or_symlink"
    pjson = state_dir / "pipeline.json"
    pjsonl = state_dir / "pipeline.jsonl"
    if not learning._is_regular_non_symlink(pjson):
        return False, "pipeline_json_missing_or_symlink"
    if not learning._is_regular_non_symlink(pjsonl):
        return False, "pipeline_jsonl_missing_or_symlink"
    try:
        actual = learning._file_sha256(pjson)
    except OSError:
        return False, "pipeline_json_unreadable"
    if actual != expected_sha256:
        return False, "pipeline_approval_tampered"
    return True, None


def _write_queue_ref_best_effort(state_dir: Path, queue_dir: Path, queue_id: str, pipeline_id: str) -> None:
    """Best-effort sidecar pointer ``state/queue_ref.json`` (NEVER touches pipeline.json/jsonl)."""
    try:
        ref_path = state_dir / QUEUE_REF_FILENAME
        if ref_path.is_symlink():
            return
        learning._atomic_write_json(ref_path, {
            "schema_version": SCHEMA_VERSION,
            "queue_id": queue_id,
            "queue_dir": str(queue_dir.resolve()),
            "pipeline_id": pipeline_id,
            "linked_at": learning._utc_now(),
        })
    except OSError:
        pass


def approve_queue(
    queue_dir: Path,
    items: Sequence[Mapping[str, Any] | Path | str],
    *,
    queue_id: str | None = None,
    deadline: float | None = None,
    wall_s: float | None = None,
    max_wall_s: float | None = None,
    max_attempts_per_item: int = DEFAULT_MAX_ATTEMPTS_PER_ITEM,
    max_total_attempts: int | None = None,
    max_item_wall_s: float | None = None,
    max_tokens: int | None = None,
    max_calls: int | None = None,
    owner: Mapping[str, Any] | None = None,
    learning_dir: Path | None = None,
    clock: Callable[[], float] = time.time,
    pipeline_mod: Any | None = None,
    link_states: bool = True,
) -> dict[str, Any]:
    """Create an immutable owner-approved queue (``queue.json`` + ``queue.jsonl``).

    Binds raw SHA-256 hashes of every item's ``pipeline.json``, validates DAG
    dependencies, priorities, and finite bounds, and records initial pipeline
    snapshots without invoking ``p.advance``.
    """
    qdir = Path(queue_dir)
    if qdir.is_symlink():
        raise QueueIntegrityError(f"symlink_forbidden:{qdir}")
    if (qdir / QUEUE_APPROVAL_FILENAME).exists() or (qdir / QUEUE_LEDGER_FILENAME).exists():
        raise QueueError(f"queue_already_exists:{qdir}")
    if not items:
        raise QueueError("empty_queue_items")

    if type(max_attempts_per_item) is not int or max_attempts_per_item < 1 or max_attempts_per_item > 10000:
        raise QueueError("invalid_max_attempts_per_item")
    if max_total_attempts is not None and (type(max_total_attempts) is not int or max_total_attempts < 1):
        raise QueueError("invalid_max_total_attempts")
    if max_tokens is not None and (type(max_tokens) is not int or max_tokens < 1):
        raise QueueError("invalid_max_tokens")
    if max_calls is not None and (type(max_calls) is not int or max_calls < 1):
        raise QueueError("invalid_max_calls")
    if wall_s is not None and (not learning._is_nonneg_num(wall_s) or float(wall_s) <= 0.0):
        raise QueueError("invalid_wall_s")
    if max_wall_s is not None and (not learning._is_nonneg_num(max_wall_s) or float(max_wall_s) <= 0.0):
        raise QueueError("invalid_max_wall_s")
    if max_item_wall_s is not None and (not learning._is_nonneg_num(max_item_wall_s) or float(max_item_wall_s) <= 0.0):
        raise QueueError("invalid_max_item_wall_s")
    if deadline is not None and (not learning._is_nonneg_num(deadline) or float(deadline) <= 0.0):
        raise QueueError("invalid_deadline")

    now = float(clock())
    eff_deadline = float(deadline) if deadline is not None else None
    if wall_s is not None:
        from_wall = now + float(wall_s)
        eff_deadline = from_wall if eff_deadline is None else min(eff_deadline, from_wall)

    pmod = pipeline_mod if pipeline_mod is not None else _load_pipeline_module()

    approved_items: list[dict[str, Any]] = []
    initial_snapshots: dict[str, dict[str, Any]] = {}
    seen_pids: set[str] = set()
    seen_dirs: set[str] = set()

    for order_idx, raw_item in enumerate(items):
        if isinstance(raw_item, (str, Path)):
            spec: Mapping[str, Any] = {"state_dir": raw_item}
        elif isinstance(raw_item, Mapping):
            spec = raw_item
        else:
            raise QueueError(f"invalid_item_spec:index_{order_idx}")

        raw_state = spec.get("state_dir") or spec.get("state") or spec.get("path")
        if not raw_state:
            raise QueueError(f"missing_state_dir:index_{order_idx}")
        state_path = Path(raw_state)
        learning._require_dir_non_symlink(state_path, f"item[{order_idx}].state_dir")
        pjson = learning._require_regular_non_symlink(state_path / "pipeline.json", f"item[{order_idx}].pipeline.json")
        learning._require_regular_non_symlink(state_path / "pipeline.jsonl", f"item[{order_idx}].pipeline.jsonl")

        resolved_dir = str(state_path.resolve())
        if resolved_dir in seen_dirs:
            raise QueueError(f"duplicate_state_dir:{resolved_dir}")
        seen_dirs.add(resolved_dir)

        pjson_sha = learning._file_sha256(pjson)
        p_approval = json.loads(pjson.read_text(encoding="utf-8"))
        if not isinstance(p_approval, dict):
            raise QueueError(f"invalid_pipeline_json:{pjson}")

        snap = _normalize_pipeline_snapshot(pmod.snapshot(state_path))
        pid = snap["pipeline_id"]
        if isinstance(p_approval.get("pipeline_id"), str) and p_approval["pipeline_id"].strip():
            if p_approval["pipeline_id"].strip() != pid:
                raise QueueIntegrityError(f"pipeline_id_mismatch:{pid}!={p_approval['pipeline_id']}")
        if pid in seen_pids:
            raise QueueError(f"duplicate_pipeline_id:{pid}")
        seen_pids.add(pid)

        priority = spec.get("priority", 0)
        if type(priority) is not int:
            raise QueueError(f"invalid_priority:{pid}")

        raw_deps = spec.get("depends_on") or []
        if not isinstance(raw_deps, list) or not all(isinstance(d, str) and d.strip() for d in raw_deps):
            raise QueueError(f"invalid_depends_on:{pid}")
        deps = sorted({d.strip() for d in raw_deps})

        item_max_attempts = spec.get("max_attempts")
        if item_max_attempts is not None:
            if type(item_max_attempts) is not int or item_max_attempts < 1:
                raise QueueError(f"invalid_item_max_attempts:{pid}")

        item_deadline = spec.get("deadline")
        if item_deadline is not None:
            if not learning._is_nonneg_num(item_deadline) or float(item_deadline) <= 0.0:
                raise QueueError(f"invalid_item_deadline:{pid}")
            item_deadline = float(item_deadline)

        item_wall = spec.get("max_item_wall_s")
        if item_wall is not None:
            if not learning._is_nonneg_num(item_wall) or float(item_wall) <= 0.0:
                raise QueueError(f"invalid_item_max_wall_s:{pid}")
            item_wall = float(item_wall)

        req_dev_scen = spec.get("required_device_scenario")
        if req_dev_scen is not None:
            req_dev_scen = str(req_dev_scen).strip() or None

        bound_scenario = p_approval.get("required_device_scenario")
        if req_dev_scen and req_dev_scen != bound_scenario and (bound_scenario or p_approval.get("grant")):
            raise QueueError(f"device_requirement_must_be_in_delivery_contract:{pid}")
        req_dev_scen = bound_scenario or req_dev_scen

        policy_id = spec.get("policy_id")
        if policy_id is not None:
            policy_id = str(policy_id).strip() or None

        task_meta = spec.get("task_meta")
        if task_meta is not None and not isinstance(task_meta, Mapping):
            raise QueueError(f"invalid_task_meta:{pid}")

        approved_items.append({
            "pipeline_id": pid,
            "state_dir": resolved_dir,
            "pipeline_json_sha256": pjson_sha,
            "goal": snap["goal"],
            "priority": priority,
            "order_index": order_idx,
            "depends_on": deps,
            "max_attempts": item_max_attempts,
            "deadline": item_deadline,
            "max_item_wall_s": item_wall,
            "required_device_scenario": req_dev_scen,
            "policy_id": policy_id,
            "task_meta": dict(task_meta) if isinstance(task_meta, Mapping) else None,
        })
        initial_snapshots[pid] = snap

    # Validate DAG (no missing deps, no self-deps, no cycles)
    _topological_order(approved_items)

    owner_clean = dict(owner) if isinstance(owner, Mapping) else {}
    limits: dict[str, Any] = {
        "deadline": round(eff_deadline, 6) if eff_deadline is not None else None,
        "max_wall_s": round(float(max_wall_s), 6) if max_wall_s is not None else None,
        "max_attempts_per_item": max_attempts_per_item,
        "max_total_attempts": max_total_attempts,
        "max_item_wall_s": round(float(max_item_wall_s), 6) if max_item_wall_s is not None else None,
        "max_tokens": max_tokens,
        "max_calls": max_calls,
    }

    qid = str(queue_id).strip() if queue_id else f"q-{learning._canonical_sha256([i['pipeline_json_sha256'] for i in approved_items])[:12]}"
    if not _SLUG_RE.fullmatch(qid):
        raise QueueError(f"invalid_queue_id:{qid!r}")

    approval: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "queue_id": qid,
        "created_at": learning._utc_now(),
        "approved_at": round(now, 6),
        "owner": owner_clean,
        "limits": limits,
        "items": approved_items,
    }
    approval["queue_sha256"] = _queue_approval_digest(approval)

    with _queue_lock(qdir, QUEUE_LOCK_FILENAME):
        qjson_path = qdir / QUEUE_APPROVAL_FILENAME
        learning._atomic_write_json(qjson_path, approval)
        qjson_file_sha = learning._file_sha256(qjson_path)
        genesis = {
            "seq": 1,
            "ts": learning._utc_now(),
            "at": round(now, 6),
            "event": "QUEUE_APPROVED",
            "queue_id": qid,
            "queue_sha256": approval["queue_sha256"],
            "queue_json_sha256": qjson_file_sha,
            "item_hashes": {it["pipeline_id"]: it["pipeline_json_sha256"] for it in approved_items},
            "initial_snapshots": initial_snapshots,
        }
        learning._append_jsonl_record(qdir / QUEUE_LEDGER_FILENAME, genesis)

        if learning_dir is not None:
            ldir_resolved = Path(learning_dir).resolve()
            learning._atomic_write_json(qdir / learning.LEARNING_REF_FILENAME, {
                "schema_version": SCHEMA_VERSION,
                "learning_dir": str(ldir_resolved),
                "updated_at": learning._utc_now(),
            })

    if link_states:
        for it in approved_items:
            _write_queue_ref_best_effort(Path(it["state_dir"]), qdir, qid, it["pipeline_id"])

    return snapshot_queue(qdir, refresh=False, clock=clock)


# ---------------------------------------------------------------------------
# Pure Deterministic Queue Folder (Read-Only)
# ---------------------------------------------------------------------------

def _fold_queue(
    approval: Mapping[str, Any],
    entries: Sequence[Mapping[str, Any]],
    *,
    now: float,
    live_snapshots: Mapping[str, Mapping[str, Any]] | None = None,
    verify_hashes: bool = True,
    has_torn_tail: bool = False,
) -> dict[str, Any]:
    """Pure, deterministic, zero-side-effect fold of ``queue.json`` + ``queue.jsonl``."""
    limits = approval["limits"]
    items_spec: list[dict[str, Any]] = list(approval["items"])
    by_id: dict[str, dict[str, Any]] = {it["pipeline_id"]: it for it in items_spec}
    topo = _topological_order(items_spec)

    snapshots: dict[str, dict[str, Any]] = {}
    attempts: dict[str, int] = {pid: 0 for pid in by_id}
    item_wall_used: dict[str, float] = {pid: 0.0 for pid in by_id}
    item_errors: dict[str, str | None] = {pid: None for pid in by_id}
    item_forced_status: dict[str, tuple[str, str]] = {}
    total_attempts = 0
    total_wall_used = 0.0
    in_flight: dict[str, Any] | None = None
    cancelled = False
    cancel_reason: str | None = None
    queue_expired = False
    budget_exhausted = False
    budget_reason: str | None = None
    owner_revoked = False
    owner_revoked_reason: str | None = None

    for entry in entries:
        ev = entry.get("event")
        if ev == "QUEUE_APPROVED":
            init_snaps = entry.get("initial_snapshots")
            if isinstance(init_snaps, Mapping):
                for pid, snap in init_snaps.items():
                    if pid in by_id and isinstance(snap, Mapping):
                        snapshots[pid] = dict(snap)
        elif ev == "ITEM_ADVANCE_START":
            pid = str(entry.get("pipeline_id") or "")
            if pid in by_id:
                attempts[pid] = attempts.get(pid, 0) + 1
                total_attempts += 1
                in_flight = {
                    "pipeline_id": pid,
                    "attempt": entry.get("attempt", attempts[pid]),
                    "at": float(entry.get("at", now)),
                    "deadline": entry.get("deadline"),
                }
        elif ev == "ITEM_ADVANCE_END":
            pid = str(entry.get("pipeline_id") or "")
            in_flight = None
            dur = float(entry.get("duration_s") or 0.0)
            if dur > 0.0:
                item_wall_used[pid] = item_wall_used.get(pid, 0.0) + dur
                total_wall_used += dur
            if isinstance(entry.get("snapshot"), Mapping):
                snapshots[pid] = dict(entry["snapshot"])
            err = entry.get("error")
            if err:
                item_errors[pid] = str(err)
            if entry.get("owner_revoked") is True:
                item_forced_status[pid] = ("blocked", f"owner_revoked:{err or 'revoked'}")
        elif ev == "ITEM_RECOVERED":
            pid = str(entry.get("pipeline_id") or "")
            in_flight = None
            dur = float(entry.get("elapsed_s") or 0.0)
            if dur > 0.0:
                item_wall_used[pid] = item_wall_used.get(pid, 0.0) + dur
                total_wall_used += dur
            if isinstance(entry.get("snapshot"), Mapping):
                snapshots[pid] = dict(entry["snapshot"])
            if entry.get("hash_ok") is False:
                item_forced_status[pid] = ("blocked", str(entry.get("reason") or "pipeline_approval_tampered"))
        elif ev == "ITEM_STATUS_SYNC":
            pid = str(entry.get("pipeline_id") or "")
            if isinstance(entry.get("snapshot"), Mapping):
                snapshots[pid] = dict(entry["snapshot"])
            if entry.get("forced_status"):
                item_forced_status[pid] = (
                    str(entry["forced_status"]),
                    str(entry.get("reason") or ""),
                )
        elif ev == "ITEM_EXPIRED":
            pid = str(entry.get("pipeline_id") or "")
            if pid in by_id:
                item_forced_status[pid] = ("expired", str(entry.get("reason") or "item_deadline_expired"))
        elif ev == "ITEM_BLOCKED":
            pid = str(entry.get("pipeline_id") or "")
            if pid in by_id:
                item_forced_status[pid] = ("blocked", str(entry.get("reason") or "blocked"))
        elif ev == "QUEUE_CANCELLED":
            cancelled = True
            cancel_reason = str(entry.get("reason") or "owner_cancelled")
        elif ev == "QUEUE_EXPIRED":
            queue_expired = True
        elif ev == "QUEUE_BUDGET_EXHAUSTED":
            budget_exhausted = True
            budget_reason = str(entry.get("reason") or "budget_exhausted")
        elif ev == "QUEUE_OWNER_REVOKED":
            owner_revoked = True
            owner_revoked_reason = str(entry.get("reason") or "owner_revoked")

    # Apply read-only hash check & optional live snapshots
    hash_status: dict[str, tuple[bool, str | None]] = {}
    for pid, spec in by_id.items():
        if verify_hashes:
            hash_status[pid] = _verify_pipeline_dir_and_hash(Path(spec["state_dir"]), spec["pipeline_json_sha256"])
        else:
            hash_status[pid] = (True, None)
        if live_snapshots and pid in live_snapshots and hash_status[pid][0]:
            snapshots[pid] = dict(live_snapshots[pid])

    # Evaluate each item in topological order so dependencies propagate cleanly
    effective_items: dict[str, dict[str, Any]] = {}
    for pid in topo:
        spec = by_id[pid]
        state_path = Path(spec["state_dir"])
        snap = snapshots.get(pid) or {
            "pipeline_id": pid,
            "goal": spec["goal"],
            "phase": "",
            "status": "ready",
            "verified": False,
            "next_action": None,
            "elapsed_s": 0.0,
            "wall_s": None,
            "calls": 0,
            "reported": 0,
            "tokens": None,
            "known_tokens": 0,
        }
        hash_ok, hash_err = hash_status[pid]
        p_status = str(snap.get("status") or "ready")
        verified = snap.get("verified") is True
        item_limit = spec.get("max_attempts") or limits["max_attempts_per_item"]
        used_attempts = attempts[pid]
        used_wall = round(item_wall_used[pid], 4)
        item_deadline = spec.get("deadline")
        item_wall_cap = spec.get("max_item_wall_s") or limits.get("max_item_wall_s")
        req_dev_scen = spec.get("required_device_scenario")

        dev_ok: bool | None = None
        if req_dev_scen is not None:
            head = snap.get("candidate_head") or learning._extract_current_pipeline_head_readonly(
                state_path, learning._read_pipeline_approval_readonly(state_path)[0]
            )
            dev_ok = bool(head is not None and learning.device_verified(state_path, head, req_dev_scen))

        # Determine item's own status before dependency overlay
        eff_status: str
        reason: str = ""
        waiting_on: list[str] = []

        if not hash_ok:
            eff_status = "blocked"
            reason = hash_err or "pipeline_approval_tampered"
        elif pid in item_forced_status:
            eff_status, reason = item_forced_status[pid]
        elif p_status == "completed":
            if not verified:
                eff_status = "blocked"
                reason = "unverified_completion"
            elif req_dev_scen is not None and not dev_ok:
                eff_status = "blocked"
                reason = f"missing_device_evidence:{req_dev_scen}"
            else:
                eff_status = "completed"
                reason = ""
        elif p_status == "expired":
            eff_status = "expired"
            reason = "pipeline_expired"
        elif p_status == "interrupted":
            eff_status = "interrupted"
            reason = "pipeline_interrupted"
        elif p_status == "blocked":
            eff_status = "blocked"
            reason = "pipeline_blocked"
        elif item_deadline is not None and now >= item_deadline:
            eff_status = "expired"
            reason = "item_deadline_expired"
        elif item_wall_cap is not None and used_wall >= item_wall_cap:
            eff_status = "blocked"
            reason = "item_wall_exhausted"
        elif in_flight is not None and in_flight["pipeline_id"] == pid:
            eff_status = "running"
            reason = "in_flight"
        elif used_attempts >= item_limit:
            eff_status = "blocked"
            reason = "attempts_exhausted"
        elif p_status == "waiting":
            eff_status = "waiting"
            reason = "pipeline_waiting"
        elif p_status in ("ready", "running"):
            eff_status = p_status
        else:
            eff_status = "blocked"
            reason = f"unknown_status:{p_status}"

        # Overlay dependencies for non-terminal items
        if eff_status not in _TERMINAL_ITEM_STATUSES and spec["depends_on"]:
            blocked_deps: list[str] = []
            pending_deps: list[str] = []
            for dep in spec["depends_on"]:
                dep_st = effective_items[dep]["status"]
                if dep_st == "completed":
                    continue
                if dep_st in _TERMINAL_ITEM_STATUSES:
                    blocked_deps.append(dep)
                else:
                    pending_deps.append(dep)
            if blocked_deps:
                eff_status = "blocked"
                reason = "dependency_blocked:" + ",".join(blocked_deps)
            elif pending_deps:
                eff_status = "waiting_dependency"
                waiting_on = pending_deps
                reason = "waiting_on:" + ",".join(pending_deps)

        # Normalize per-item usage
        calls = snap["calls"] if learning._is_nonneg_int(snap.get("calls")) else 0
        reported = snap["reported"] if learning._is_nonneg_int(snap.get("reported")) else 0
        if reported > calls:
            reported = calls
        raw_tok = snap.get("tokens")
        tok_complete = calls > 0 and reported == calls and learning._is_nonneg_int(raw_tok)
        tok_val: int | None = raw_tok if tok_complete else None
        if learning._is_nonneg_int(raw_tok):
            known_tok = raw_tok
        elif learning._is_nonneg_int(snap.get("known_tokens")):
            known_tok = snap["known_tokens"]
        else:
            known_tok = 0

        effective_items[pid] = {
            "pipeline_id": pid,
            "state_dir": spec["state_dir"],
            "pipeline_json_sha256": spec["pipeline_json_sha256"],
            "hash_ok": hash_ok,
            "goal": snap.get("goal") or spec["goal"],
            "phase": snap.get("phase") or "",
            "priority": spec["priority"],
            "order_index": spec["order_index"],
            "depends_on": list(spec["depends_on"]),
            "waiting_on": waiting_on,
            "status": eff_status,
            "pipeline_status": p_status,
            "verified": verified,
            "device_verified": dev_ok,
            "required_device_scenario": req_dev_scen,
            "reason": reason,
            "next_action": snap.get("next_action"),
            "attempts": used_attempts,
            "max_attempts": item_limit,
            "wall_used_s": used_wall,
            "deadline": item_deadline,
            "elapsed_s": round(float(snap.get("elapsed_s") or 0.0), 4),
            "wall_s": snap.get("wall_s"),
            "calls": calls,
            "reported": reported,
            "tokens": tok_val,
            "known_tokens": known_tok,
            "tokens_complete": tok_complete,
            "last_error": item_errors[pid],
        }

    # Aggregate true incomplete usage across ALL items (including blocked/failed/cancelled)
    ordered_items = [effective_items[it["pipeline_id"]] for it in items_spec]
    total_calls = sum(it["calls"] for it in ordered_items)
    total_reported = sum(it["reported"] for it in ordered_items)
    total_known_tokens = sum(it["known_tokens"] for it in ordered_items)
    incomplete_items = [
        it["pipeline_id"]
        for it in ordered_items
        if it["calls"] > 0 and not it["tokens_complete"]
    ]
    all_tokens_complete = total_calls > 0 and total_reported == total_calls and not incomplete_items
    total_tokens: int | None = total_known_tokens if all_tokens_complete else None
    total_elapsed_s = round(sum(it["elapsed_s"] for it in ordered_items), 4)
    usage = {
        "calls": total_calls,
        "reported": total_reported,
        "unreported_calls": total_calls - total_reported,
        "tokens": total_tokens,
        "known_tokens": total_known_tokens,
        "tokens_complete": all_tokens_complete,
        "token_coverage": round(total_reported / total_calls, 6) if total_calls > 0 else 0.0,
        "incomplete_items": incomplete_items,
        "elapsed_s": total_elapsed_s,
        "wall_used_s": round(total_wall_used, 4),
        "attempts": total_attempts,
    }

    # Queue counts matching extras contract: {waiting, blocked, completed} (+ running, total)
    completed_count = sum(1 for it in ordered_items if it["status"] == "completed")
    running_count = sum(1 for it in ordered_items if it["status"] == "running")
    waiting_count = sum(1 for it in ordered_items if it["status"] in ("ready", "waiting", "waiting_dependency"))
    blocked_count = sum(1 for it in ordered_items if it["status"] in ("blocked", "expired", "interrupted", "cancelled"))
    counts = {
        "waiting": waiting_count,
        "blocked": blocked_count,
        "completed": completed_count,
        "running": running_count,
        "total": len(ordered_items),
    }

    # Runnable items ordered by priority (higher runs first), then approval order
    runnable = [
        it for it in ordered_items
        if it["status"] in ("ready", "running") and it["hash_ok"]
    ]
    runnable.sort(key=lambda it: (-it["priority"], it["order_index"], it["pipeline_id"]))
    next_runnable_id = runnable[0]["pipeline_id"] if runnable else None

    # Overall queue status
    q_deadline = limits.get("deadline")
    deadline_passed = q_deadline is not None and now >= float(q_deadline)
    if cancelled:
        q_status = "cancelled"
        q_reason = cancel_reason or "owner_cancelled"
    elif owner_revoked:
        q_status = "blocked"
        q_reason = f"owner_revoked:{owner_revoked_reason or 'revoked'}"
    elif completed_count == len(ordered_items):
        q_status = "completed"
        q_reason = ""
    elif queue_expired or deadline_passed:
        q_status = "expired"
        q_reason = "queue_deadline_expired"
    elif budget_exhausted:
        q_status = "blocked"
        q_reason = budget_reason or "budget_exhausted"
    elif in_flight is not None:
        q_status = "running"
        q_reason = f"in_flight:{in_flight['pipeline_id']}"
    elif runnable:
        q_status = "ready"
        q_reason = ""
    elif waiting_count > 0:
        q_status = "waiting"
        q_reason = "awaiting_external_or_dependency"
    else:
        q_status = "blocked"
        q_reason = "no_runnable_items"

    unverified_completed = sum(
        1 for it in ordered_items if it["pipeline_status"] == "completed" and not it["verified"]
    )
    autonomy = {
        "total_approved": len(ordered_items),
        "verified_completed": completed_count,
        "unverified_completed": unverified_completed,
        "blocked": blocked_count,
        "waiting": waiting_count,
        "cancelled": int(cancelled),
        "expired": sum(1 for it in ordered_items if it["status"] == "expired"),
        "interrupted": sum(1 for it in ordered_items if it["status"] == "interrupted"),
        "false_successes": 0,
        "verified_completion_rate": round(completed_count / len(ordered_items), 6) if ordered_items else 0.0,
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "queue_id": approval["queue_id"],
        "queue_sha256": approval["queue_sha256"],
        "status": q_status,
        "reason": q_reason,
        "cancelled": cancelled,
        "owner_revoked": owner_revoked,
        "in_flight": in_flight,
        "needs_recovery": bool(in_flight is not None or has_torn_tail),
        "seq": len(entries),
        "limits": dict(limits),
        "counts": counts,
        "usage": usage,
        "autonomy": autonomy,
        "next_runnable": next_runnable_id if q_status in ("ready", "running") else None,
        "items": ordered_items,
        "updated_at": entries[-1].get("ts") if entries else approval.get("created_at"),
    }


def snapshot_queue(
    queue_dir: Path,
    *,
    refresh: bool = True,
    clock: Callable[[], float] = time.time,
    pipeline_mod: Any | None = None,
) -> dict[str, Any]:
    """Read-only queue snapshot. Zero side effects (never writes or locks)."""
    approval, entries, has_torn_tail = _load_and_verify_queue_readonly(Path(queue_dir))
    live_snaps: dict[str, dict[str, Any]] | None = None
    if refresh:
        pmod = pipeline_mod
        if pmod is None:
            try:
                pmod = _load_pipeline_module()
            except ImportError:
                pmod = None
        if pmod is not None:
            live_snaps = {}
            for spec in approval["items"]:
                pid = spec["pipeline_id"]
                st_dir = Path(spec["state_dir"])
                ok, _ = _verify_pipeline_dir_and_hash(st_dir, spec["pipeline_json_sha256"])
                if not ok:
                    continue
                try:
                    live_snaps[pid] = _normalize_pipeline_snapshot(
                        pmod.snapshot(st_dir), expected_pipeline_id=pid
                    )
                except Exception:
                    # Preserve last recorded ledger snapshot on transient read failure
                    continue
    return _fold_queue(
        approval,
        entries,
        now=float(clock()),
        live_snapshots=live_snaps,
        verify_hashes=True,
        has_torn_tail=has_torn_tail,
    )


# ---------------------------------------------------------------------------
# Crash Recovery, Cancellation, Advance & Bounded Run
# ---------------------------------------------------------------------------

def _recover_if_needed(
    queue_dir: Path,
    approval: Mapping[str, Any],
    entries: list[dict[str, Any]],
    has_torn_tail: bool,
    *,
    now: float,
    pmod: Any,
) -> None:
    """Repair torn tail and reconcile any unclosed ``ITEM_ADVANCE_START`` under lock."""
    if has_torn_tail:
        _rewrite_jsonl_valid(queue_dir / QUEUE_LEDGER_FILENAME, entries)

    folded = _fold_queue(approval, entries, now=now, verify_hashes=True)
    in_flight = folded.get("in_flight")
    if in_flight is None:
        return

    pid = in_flight["pipeline_id"]
    spec = next(it for it in approval["items"] if it["pipeline_id"] == pid)
    st_dir = Path(spec["state_dir"])
    hash_ok, hash_err = _verify_pipeline_dir_and_hash(st_dir, spec["pipeline_json_sha256"])
    recovered_snap: dict[str, Any] | None = None
    if hash_ok:
        try:
            recovered_snap = _normalize_pipeline_snapshot(pmod.snapshot(st_dir), expected_pipeline_id=pid)
        except Exception as exc:
            hash_err = f"recovery_snapshot_error:{exc}"
    elapsed = max(0.0, now - float(in_flight["at"]))
    _append_queue_event(
        queue_dir,
        entries,
        "ITEM_RECOVERED",
        now=now,
        pipeline_id=pid,
        attempt=in_flight["attempt"],
        elapsed_s=round(elapsed, 4),
        hash_ok=hash_ok,
        reason=hash_err or "recovered_after_crash",
        snapshot=recovered_snap,
    )


def cancel_queue(
    queue_dir: Path,
    *,
    reason: str = "owner_cancelled",
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Durably cancel a queue. Stops all further ``p.advance`` mutations."""
    qdir = Path(queue_dir)
    with _queue_lock(qdir, QUEUE_LOCK_FILENAME):
        approval, entries, has_torn_tail = _load_and_verify_queue_readonly(qdir)
        if has_torn_tail:
            _rewrite_jsonl_valid(qdir / QUEUE_LEDGER_FILENAME, entries)
        now = float(clock())
        folded = _fold_queue(approval, entries, now=now, verify_hashes=True)
        if not folded["cancelled"] and folded["status"] != "completed":
            _append_queue_event(
                qdir,
                entries,
                "QUEUE_CANCELLED",
                now=now,
                reason=str(reason or "owner_cancelled").strip(),
            )
    return snapshot_queue(qdir, refresh=False, clock=clock)


def _compute_effective_deadline(
    approval: Mapping[str, Any],
    folded: Mapping[str, Any],
    item_spec: Mapping[str, Any],
    item_view: Mapping[str, Any],
    *,
    now: float,
    call_deadline: float | None,
) -> float | None:
    limits = approval["limits"]
    candidates: list[float] = []
    if limits.get("deadline") is not None:
        candidates.append(float(limits["deadline"]))
    if limits.get("max_wall_s") is not None:
        rem_wall = float(limits["max_wall_s"]) - float(folded["usage"]["wall_used_s"])
        candidates.append(now + max(0.0, rem_wall))
    if item_spec.get("deadline") is not None:
        candidates.append(float(item_spec["deadline"]))
    item_wall_cap = item_spec.get("max_item_wall_s") or limits.get("max_item_wall_s")
    if item_wall_cap is not None:
        rem_item = float(item_wall_cap) - float(item_view["wall_used_s"])
        candidates.append(now + max(0.0, rem_item))
    if call_deadline is not None:
        candidates.append(float(call_deadline))
    return round(min(candidates), 6) if candidates else None


def _check_queue_limits_and_record(
    queue_dir: Path,
    approval: Mapping[str, Any],
    entries: list[dict[str, Any]],
    folded: Mapping[str, Any],
    *,
    now: float,
) -> bool:
    """Return True if a queue-wide terminal limit was hit (recording it durably)."""
    limits = approval["limits"]
    if folded["cancelled"] or folded["owner_revoked"] or folded["status"] == "completed":
        return True
    if limits.get("deadline") is not None and now >= float(limits["deadline"]):
        if not any(e.get("event") == "QUEUE_EXPIRED" for e in entries):
            _append_queue_event(queue_dir, entries, "QUEUE_EXPIRED", now=now, reason="queue_deadline_expired")
        return True
    if limits.get("max_wall_s") is not None and folded["usage"]["wall_used_s"] >= float(limits["max_wall_s"]):
        _append_queue_event(queue_dir, entries, "QUEUE_BUDGET_EXHAUSTED", now=now, reason="max_wall_s_exhausted")
        return True
    if limits.get("max_total_attempts") is not None and folded["usage"]["attempts"] >= int(limits["max_total_attempts"]):
        _append_queue_event(queue_dir, entries, "QUEUE_BUDGET_EXHAUSTED", now=now, reason="max_total_attempts_exhausted")
        return True
    if limits.get("max_calls") is not None and folded["usage"]["calls"] >= int(limits["max_calls"]):
        _append_queue_event(queue_dir, entries, "QUEUE_BUDGET_EXHAUSTED", now=now, reason="max_calls_exhausted")
        return True
    if limits.get("max_tokens") is not None:
        max_tok = int(limits["max_tokens"])
        if folded["usage"]["known_tokens"] >= max_tok:
            _append_queue_event(queue_dir, entries, "QUEUE_BUDGET_EXHAUSTED", now=now, reason="max_tokens_exhausted")
            return True
        if folded["usage"]["calls"] > 0 and not folded["usage"]["tokens_complete"]:
            _append_queue_event(
                queue_dir,
                entries,
                "QUEUE_BUDGET_EXHAUSTED",
                now=now,
                reason="incomplete_token_telemetry_for_budget",
            )
            return True
    return False


def _advance_once_locked(
    queue_dir: Path,
    *,
    deadline: float | None,
    poll_waiting: bool,
    yielded_waiting: set[str],
    polled_waiting: set[str],
    learning_dir: Path | None,
    clock: Callable[[], float],
    pmod: Any,
) -> tuple[dict[str, Any], bool]:
    """Execute at most one bounded step while holding ``.queue.run.lock``.

    Returns ``(snapshot, advanced_an_item)``.
    """
    chosen_spec: dict[str, Any] | None = None
    chosen_attempt = 0
    effective_deadline: float | None = None

    with _queue_lock(queue_dir, QUEUE_LOCK_FILENAME):
        approval, entries, has_torn_tail = _load_and_verify_queue_readonly(queue_dir)
        now = float(clock())
        _recover_if_needed(queue_dir, approval, entries, has_torn_tail, now=now, pmod=pmod)

        # Refresh read-only snapshots of hash-verified items so external changes
        # (e.g. a waiting item becoming ready or completed) are immediately visible.
        live_snaps: dict[str, dict[str, Any]] = {}
        last_recorded_snaps: dict[str, Mapping[str, Any]] = {}
        for ev in entries:
            if ev.get("event") == "QUEUE_APPROVED" and isinstance(ev.get("initial_snapshots"), Mapping):
                for k, v in ev["initial_snapshots"].items():
                    if isinstance(v, Mapping):
                        last_recorded_snaps[k] = v
            elif ev.get("event") in ("ITEM_ADVANCE_END", "ITEM_RECOVERED", "ITEM_STATUS_SYNC"):
                if isinstance(ev.get("snapshot"), Mapping):
                    last_recorded_snaps[str(ev.get("pipeline_id") or "")] = ev["snapshot"]

        for spec in approval["items"]:
            pid = spec["pipeline_id"]
            st_dir = Path(spec["state_dir"])
            hash_ok, hash_err = _verify_pipeline_dir_and_hash(st_dir, spec["pipeline_json_sha256"])
            if not hash_ok:
                # Persist tamper detection once so read-only extras() sees it too
                already_blocked = any(
                    e.get("event") == "ITEM_BLOCKED" and e.get("pipeline_id") == pid and e.get("reason") == (hash_err or "pipeline_approval_tampered")
                    for e in entries
                )
                if not already_blocked:
                    _append_queue_event(
                        queue_dir, entries, "ITEM_BLOCKED", now=now,
                        pipeline_id=pid, reason=hash_err or "pipeline_approval_tampered",
                    )
                continue
            try:
                snap = _normalize_pipeline_snapshot(pmod.snapshot(st_dir), expected_pipeline_id=pid)
                if snap.get("next_action") == "owner_changed" and not any(
                        e["event"] == "QUEUE_OWNER_REVOKED" for e in entries):
                    _append_queue_event(queue_dir, entries, "QUEUE_OWNER_REVOKED", now=now,
                                        pipeline_id=pid, reason="owner_changed")
                live_snaps[pid] = snap
                prev = last_recorded_snaps.get(pid)
                if prev is None or (
                    prev.get("status") != snap.get("status")
                    or prev.get("verified") != snap.get("verified")
                    or prev.get("calls") != snap.get("calls")
                    or prev.get("reported") != snap.get("reported")
                    or prev.get("tokens") != snap.get("tokens")
                ):
                    _append_queue_event(
                        queue_dir, entries, "ITEM_STATUS_SYNC", now=now,
                        pipeline_id=pid, snapshot=snap,
                    )
            except Exception as exc:
                if _is_owner_error(exc):
                    _append_queue_event(
                        queue_dir, entries, "ITEM_BLOCKED", now=now,
                        pipeline_id=pid, reason=f"owner_revoked:{exc}",
                    )
                    _append_queue_event(
                        queue_dir, entries, "QUEUE_OWNER_REVOKED", now=now,
                        pipeline_id=pid, reason=str(exc),
                    )
                    return _fold_queue(approval, entries, now=now, live_snapshots=live_snaps, verify_hashes=True), False

        folded = _fold_queue(approval, entries, now=now, live_snapshots=live_snaps, verify_hashes=True)

        # Record any item-level expiry durably
        for it in folded["items"]:
            if it["status"] == "expired" and it["reason"] == "item_deadline_expired":
                already_exp = any(
                    e.get("event") == "ITEM_EXPIRED" and e.get("pipeline_id") == it["pipeline_id"]
                    for e in entries
                )
                if not already_exp:
                    _append_queue_event(
                        queue_dir, entries, "ITEM_EXPIRED", now=now,
                        pipeline_id=it["pipeline_id"], reason="item_deadline_expired",
                    )

        # Check queue-wide stops & budgets
        if _check_queue_limits_and_record(queue_dir, approval, entries, folded, now=now):
            return _fold_queue(approval, entries, now=now, live_snapshots=live_snaps, verify_hashes=True), False

        if deadline is not None and now >= float(deadline):
            return folded, False

        # Select highest-priority runnable item (skipping items that just yielded waiting)
        by_id = {it["pipeline_id"]: it for it in approval["items"]}
        candidates = [
            it for it in folded["items"]
            if it["status"] in ("ready", "running")
            and it["hash_ok"]
            and it["pipeline_id"] not in yielded_waiting
        ]
        if not candidates and poll_waiting:
            candidates = [
                it for it in folded["items"]
                if it["status"] == "waiting"
                and it["hash_ok"]
                and it["pipeline_id"] not in polled_waiting
            ]
        candidates.sort(key=lambda it: (-it["priority"], it["order_index"], it["pipeline_id"]))

        if not candidates:
            return folded, False

        chosen_view = candidates[0]
        pid = chosen_view["pipeline_id"]
        chosen_spec = by_id[pid]

        # Re-verify pipeline.json hash right before advancing
        hash_ok, hash_err = _verify_pipeline_dir_and_hash(Path(chosen_spec["state_dir"]), chosen_spec["pipeline_json_sha256"])
        if not hash_ok:
            _append_queue_event(
                queue_dir, entries, "ITEM_BLOCKED", now=now,
                pipeline_id=pid, reason=hash_err or "pipeline_approval_tampered",
            )
            return _fold_queue(approval, entries, now=now, live_snapshots=live_snaps, verify_hashes=True), False

        if chosen_view["status"] == "waiting":
            polled_waiting.add(pid)

        chosen_attempt = chosen_view["attempts"] + 1
        effective_deadline = _compute_effective_deadline(
            approval, folded, chosen_spec, chosen_view, now=now, call_deadline=deadline
        )
        _append_queue_event(
            queue_dir,
            entries,
            "ITEM_ADVANCE_START",
            now=now,
            pipeline_id=pid,
            attempt=chosen_attempt,
            deadline=effective_deadline,
            pipeline_json_sha256=chosen_spec["pipeline_json_sha256"],
        )

    # Execute p.advance OUTSIDE the short ledger lock so cancel_queue can be recorded concurrently
    assert chosen_spec is not None
    pid = chosen_spec["pipeline_id"]
    state_path = Path(chosen_spec["state_dir"])
    t0 = float(clock())
    new_snap: dict[str, Any] | None = None
    err_str: str | None = None
    is_owner_err = False

    try:
        def recheck_dispatch():
            current, log, torn = _load_and_verify_queue_readonly(queue_dir)
            stops = {"QUEUE_CANCELLED", "QUEUE_EXPIRED", "QUEUE_OWNER_REVOKED", "QUEUE_BUDGET_EXHAUSTED"}
            if (torn or current != approval or any(row["event"] in stops for row in log)
                    or learning._file_sha256(state_path / "pipeline.json") != chosen_spec["pipeline_json_sha256"]):
                raise ValueError("queue_stopped")

        raw_snap = pmod.advance(state_path, deadline=effective_deadline, queue_guard=recheck_dispatch)
        new_snap = _normalize_pipeline_snapshot(raw_snap, expected_pipeline_id=pid)
    except Exception as exc:
        err_str = f"{type(exc).__name__}:{exc}"
        is_owner_err = _is_owner_error(exc)
        if not is_owner_err:
            try:
                new_snap = _normalize_pipeline_snapshot(pmod.snapshot(state_path), expected_pipeline_id=pid)
            except Exception:
                new_snap = None

    if new_snap is not None and new_snap.get("next_action") == "owner_changed":
        is_owner_err = True
        err_str = "owner_changed"

    t1 = float(clock())
    duration_s = round(max(0.0, t1 - t0), 4)

    with _queue_lock(queue_dir, QUEUE_LOCK_FILENAME):
        approval, entries, _ = _load_and_verify_queue_readonly(queue_dir)
        _append_queue_event(
            queue_dir,
            entries,
            "ITEM_ADVANCE_END",
            now=t1,
            pipeline_id=pid,
            attempt=chosen_attempt,
            duration_s=duration_s,
            snapshot=new_snap,
            error=err_str,
            owner_revoked=is_owner_err,
        )
        if is_owner_err:
            _append_queue_event(
                queue_dir,
                entries,
                "QUEUE_OWNER_REVOKED",
                now=t1,
                pipeline_id=pid,
                reason=err_str or "owner_revoked",
            )
        final_snap = _fold_queue(approval, entries, now=t1, verify_hashes=True)

    if new_snap is not None and new_snap["status"] == "waiting":
        yielded_waiting.add(pid)

    # Optional automatic feedback recording for terminal pipelines (never edits policies or adds missions)
    if learning_dir is not None and new_snap is not None and new_snap["status"] in ("completed", "blocked", "interrupted", "expired"):
        try:
            task_meta = chosen_spec.get("task_meta") or {}
            learning.record_pipeline_outcome(
                learning_dir,
                state_path,
                snapshot=new_snap,
                policy_id=chosen_spec.get("policy_id"),
                split=str(task_meta.get("split") or "observation"),
                task_id=task_meta.get("task_id"),
                language=task_meta.get("language"),
                category=task_meta.get("category"),
                project=task_meta.get("project"),
                execution_order=task_meta.get("execution_order"),
                blind_review=task_meta.get("blind_review"),
                guards=task_meta.get("guards"),
                provenance=str(task_meta.get("provenance") or "measured"),
                attempts=chosen_attempt,
                required_device_scenario=chosen_spec.get("required_device_scenario"),
                pipeline_mod=pmod,
            )
        except Exception:
            pass

    return final_snap, True


def advance_queue(
    queue_dir: Path,
    *,
    deadline: float | None = None,
    poll_waiting: bool = False,
    learning_dir: Path | None = None,
    clock: Callable[[], float] = time.time,
    pipeline_mod: Any | None = None,
) -> dict[str, Any]:
    """Advance the queue by at most ONE eligible step (recovering any crash first)."""
    qdir = Path(queue_dir)
    pmod = pipeline_mod if pipeline_mod is not None else _load_pipeline_module()
    resolved_learn = learning_dir or learning.resolve_learning_dir_for_state(
        qdir, queue_dir=qdir, require_exists=False
    )
    with _queue_lock(qdir, QUEUE_RUN_LOCK_FILENAME):
        snap, _ = _advance_once_locked(
            qdir,
            deadline=deadline,
            poll_waiting=poll_waiting,
            yielded_waiting=set(),
            polled_waiting=set(),
            learning_dir=resolved_learn,
            clock=clock,
            pmod=pmod,
        )
        return snap


def run_queue(
    queue_dir: Path,
    *,
    deadline: float | None = None,
    max_steps: int | None = None,
    poll_waiting: bool = False,
    learning_dir: Path | None = None,
    clock: Callable[[], float] = time.time,
    pipeline_mod: Any | None = None,
) -> dict[str, Any]:
    """Run the bounded queue until completed, waiting, blocked, expired, cancelled, or budget/step cap."""
    if max_steps is not None and (type(max_steps) is not int or max_steps < 1):
        raise QueueError("invalid_max_steps")
    qdir = Path(queue_dir)
    pmod = pipeline_mod if pipeline_mod is not None else _load_pipeline_module()
    resolved_learn = learning_dir or learning.resolve_learning_dir_for_state(
        qdir, queue_dir=qdir, require_exists=False
    )

    yielded_waiting: set[str] = set()
    polled_waiting: set[str] = set()
    steps = 0

    with _queue_lock(qdir, QUEUE_RUN_LOCK_FILENAME):
        while True:
            snap, did_advance = _advance_once_locked(
                qdir,
                deadline=deadline,
                poll_waiting=poll_waiting,
                yielded_waiting=yielded_waiting,
                polled_waiting=polled_waiting,
                learning_dir=resolved_learn,
                clock=clock,
                pmod=pmod,
            )
            if not did_advance:
                return snap
            steps += 1
            if max_steps is not None and steps >= max_steps:
                return snap
            if snap["status"] in ("completed", "cancelled", "expired"):
                return snap
            if snap["owner_revoked"]:
                return snap


def record_queue_outcomes(
    queue_dir: Path,
    learning_dir: Path,
    *,
    provenance: str = "measured",
    clock: Callable[[], float] = time.time,
    pipeline_mod: Any | None = None,
) -> dict[str, Any]:
    """Record outcomes of all terminal items in ``queue_dir`` into ``learning_dir``."""
    qdir = Path(queue_dir)
    approval, entries, has_torn_tail = _load_and_verify_queue_readonly(qdir)
    folded = _fold_queue(approval, entries, now=float(clock()), verify_hashes=True, has_torn_tail=has_torn_tail)
    specs_by_id = {it["pipeline_id"]: it for it in approval["items"]}
    recorded: list[dict[str, Any]] = []
    skipped: list[str] = []

    for item in folded["items"]:
        pid = item["pipeline_id"]
        if item["pipeline_status"] not in ("completed", "blocked", "interrupted", "expired"):
            skipped.append(pid)
            continue
        if not item["hash_ok"]:
            skipped.append(pid)
            continue
        spec = specs_by_id[pid]
        tmeta = spec.get("task_meta") or {}
        snap = {
            "pipeline_id": pid,
            "goal": item["goal"],
            "phase": item["phase"],
            "status": item["pipeline_status"],
            "verified": item["verified"],
            "next_action": item["next_action"],
            "elapsed_s": item["elapsed_s"],
            "wall_s": item["wall_s"],
            "calls": item["calls"],
            "reported": item["reported"],
            "tokens": item["tokens"],
            "known_tokens": item["known_tokens"],
        }
        rec = learning.record_pipeline_outcome(
            learning_dir,
            Path(item["state_dir"]),
            snapshot=snap,
            policy_id=spec.get("policy_id"),
            split=str(tmeta.get("split") or "observation"),
            task_id=tmeta.get("task_id"),
            language=tmeta.get("language"),
            category=tmeta.get("category"),
            project=tmeta.get("project"),
            execution_order=tmeta.get("execution_order"),
            blind_review=tmeta.get("blind_review"),
            guards=tmeta.get("guards"),
            provenance=str(tmeta.get("provenance") or provenance),
            attempts=max(1, int(item["attempts"])),
            required_device_scenario=spec.get("required_device_scenario"),
            pipeline_mod=pipeline_mod,
        )
        recorded.append(rec)

    return {
        "schema_version": SCHEMA_VERSION,
        "queue_id": folded["queue_id"],
        "recorded_count": len(recorded),
        "skipped_non_terminal": skipped,
        "autonomy": folded["autonomy"],
        "usage": folded["usage"],
        "records": recorded,
    }


# ---------------------------------------------------------------------------
# Public Single-Pipeline Read-Only Extras Integration API
# ---------------------------------------------------------------------------

def _resolve_queue_dir_for_state_readonly(state_dir: Path) -> Path | None:
    ref = state_dir / QUEUE_REF_FILENAME
    if not learning._is_regular_non_symlink(ref):
        return None
    try:
        data = json.loads(ref.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("queue_dir"), str):
        return None
    qdir = Path(data["queue_dir"])
    if not learning._is_dir_non_symlink(qdir):
        return None
    return qdir


def extras(state: Path) -> dict[str, Any]:
    """Pure read-only 0.31 extras for a single pipeline state directory.

    Returns a dict with optional keys:
      - ``queue``: ``{"waiting": int, "blocked": int, "completed": int}``
      - ``learning``: ``{"tasks": int, "eligible": bool}``
      - ``device_verified``: ``bool``

    Zero side effects: never writes files, never acquires locks, and never calls
    ``nestra_pipeline.snapshot`` (safe to invoke from inside ``nestra_pipeline.snapshot``).
    """
    state_dir = Path(state)
    if not learning._is_dir_non_symlink(state_dir):
        return {}

    result: dict[str, Any] = {}
    found_queue_dir: Path | None = None

    # 1. Queue extra (purely from durable queue.json + queue.jsonl)
    qdir = _resolve_queue_dir_for_state_readonly(state_dir)
    if qdir is not None:
        try:
            approval, entries, has_torn_tail = _load_and_verify_queue_readonly(qdir)
            resolved_state = str(state_dir.resolve())
            if any(it.get("state_dir") == resolved_state for it in approval.get("items", [])):
                found_queue_dir = qdir
                folded = _fold_queue(
                    approval,
                    entries,
                    now=time.time(),
                    live_snapshots=None,
                    verify_hashes=True,
                    has_torn_tail=has_torn_tail,
                )
                counts = folded["counts"]
                result["queue"] = {
                    "waiting": int(counts["waiting"]),
                    "blocked": int(counts["blocked"]),
                    "completed": int(counts["completed"]),
                }
        except (QueueError, OSError, ValueError):
            pass

    # 2. Learning extra (purely from outcomes.jsonl / proposals.jsonl)
    ldir = learning.resolve_learning_dir_for_state(state_dir, queue_dir=found_queue_dir)
    if ldir is not None:
        try:
            lstat = learning.learning_status(ldir)
            if lstat.get("exists"):
                result["learning"] = {
                    "tasks": int(lstat.get("matched_tasks", 0)),
                    "eligible": bool(lstat["eligible"]),
                }
        except (OSError, ValueError):
            pass

    # 3. Device verification extra (purely from device_evidence.jsonl + pipeline.json)
    try:
        dv = learning.pipeline_device_verified_extra(state_dir)
        if dv is not None:
            result["device_verified"] = bool(dv)
    except (OSError, ValueError):
        pass

    return result


# ---------------------------------------------------------------------------
# CLI Entry Point: `nestra queue ...`
# ---------------------------------------------------------------------------

def _parse_kv_pairs(raw_list: Sequence[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in raw_list or ():
        if "=" not in item:
            raise QueueError(f"invalid_key_value_arg:{item!r}:expected_KEY=VALUE")
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _cmd_approve(args: argparse.Namespace) -> int:
    items: list[dict[str, Any]] = []
    if args.items_json:
        raw = json.loads(Path(args.items_json).read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise QueueError("items_json_must_be_list")
        items.extend(raw)

    priorities = _parse_kv_pairs(args.priority)
    deps_map = _parse_kv_pairs(args.depends_on)
    dev_map = _parse_kv_pairs(args.require_device)

    for p_dir in args.pipeline or ():
        st = Path(p_dir)
        pjson = st / "pipeline.json"
        pid_hint: str | None = None
        if learning._is_regular_non_symlink(pjson):
            data = json.loads(pjson.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("pipeline_id"), str):
                pid_hint = data["pipeline_id"].strip()
        key = pid_hint or st.name
        entry: dict[str, Any] = {"state_dir": str(st)}
        if key in priorities:
            entry["priority"] = int(priorities[key])
        if key in deps_map:
            entry["depends_on"] = [d.strip() for d in deps_map[key].split(",") if d.strip()]
        if key in dev_map:
            entry["required_device_scenario"] = dev_map[key]
        items.append(entry)

    deadline = args.deadline
    if args.deadline_iso:
        iso_dl = _parse_iso_deadline(args.deadline_iso)
        deadline = iso_dl if deadline is None else min(deadline, iso_dl)

    owner_obj = None
    if args.owner_json:
        owner_obj = json.loads(Path(args.owner_json).read_text(encoding="utf-8"))
        if not isinstance(owner_obj, dict):
            raise QueueError("owner_json_must_be_object")

    snap = approve_queue(
        Path(args.queue_dir),
        items,
        queue_id=args.queue_id,
        deadline=deadline,
        wall_s=args.wall_s,
        max_wall_s=args.max_wall_s,
        max_attempts_per_item=args.max_attempts,
        max_total_attempts=args.max_total_attempts,
        max_item_wall_s=args.max_item_wall_s,
        max_tokens=args.max_tokens,
        max_calls=args.max_calls,
        owner=owner_obj,
        learning_dir=Path(args.learning_dir) if args.learning_dir else None,
    )
    sys.stdout.write(json.dumps(snap, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    snap = snapshot_queue(Path(args.queue_dir), refresh=not args.no_refresh)
    sys.stdout.write(json.dumps(snap, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def _cmd_advance(args: argparse.Namespace) -> int:
    snap = advance_queue(
        Path(args.queue_dir),
        deadline=args.deadline,
        poll_waiting=args.poll_waiting,
        learning_dir=Path(args.learning_dir) if args.learning_dir else None,
    )
    sys.stdout.write(json.dumps(snap, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    snap = run_queue(
        Path(args.queue_dir),
        deadline=args.deadline,
        max_steps=args.max_steps,
        poll_waiting=args.poll_waiting,
        learning_dir=Path(args.learning_dir) if args.learning_dir else None,
    )
    sys.stdout.write(json.dumps(snap, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def _cmd_cancel(args: argparse.Namespace) -> int:
    snap = cancel_queue(Path(args.queue_dir), reason=args.reason)
    sys.stdout.write(json.dumps(snap, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def _cmd_extras(args: argparse.Namespace) -> int:
    out = extras(Path(args.state))
    sys.stdout.write(json.dumps(out, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def _cmd_device_import(args: argparse.Namespace) -> int:
    res = import_device_evidence(
        Path(args.state),
        Path(args.input),
        candidate_head=args.candidate_head,
        baseline_head=args.baseline_head,
        scenario=args.scenario,
        expected_device=args.device,
        expected_os_version=args.os_version,
        expected_network_profile=args.network_profile,
        expected_dataset_id=args.dataset_id,
        expected_warmup=args.warmup,
        min_pairs=args.min_pairs,
        max_regression_pct=args.max_regression_pct,
        target_ms=args.target_ms,
        bootstrap_iters=args.bootstrap_iters,
        seed=args.seed,
        require_all_guards=args.require_all_guards,
        require_release_targets=args.require_release_targets,
    )
    sys.stdout.write(json.dumps(res, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    if args.fail_on_reject and not res["all_verified"]:
        return 2
    return 0


def _cmd_device_verify(args: argparse.Namespace) -> int:
    ok = device_verified(Path(args.state), args.head, args.scenario)
    out = {
        "verified": ok,
        "state": str(Path(args.state)),
        "head": args.head,
        "scenario": args.scenario,
    }
    sys.stdout.write(json.dumps(out, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0 if ok else 2


def _cmd_learn_record(args: argparse.Namespace) -> int:
    if bool(args.state) == bool(args.queue_dir):
        raise QueueError("specify_exactly_one_of_state_or_queue_dir")
    if args.queue_dir:
        out = record_queue_outcomes(
            Path(args.queue_dir),
            Path(args.learning_dir),
            provenance=args.provenance,
        )
    else:
        guards = None
        if args.guards_json:
            guards = json.loads(Path(args.guards_json).read_text(encoding="utf-8"))
        out = record_pipeline_outcome(
            Path(args.learning_dir),
            Path(args.state),
            policy_id=args.policy_id,
            split=args.split,
            task_id=args.task_id,
            language=args.language,
            category=args.category,
            project=args.project,
            execution_order=args.execution_order,
            blind_review=True if args.blind_review else None,
            guards=guards,
            provenance=args.provenance,
            owner_interventions=args.owner_interventions,
            unnecessary_interventions=args.unnecessary_interventions,
            candidate_head=args.candidate_head,
            required_device_scenario=args.required_device_scenario,
        )
    sys.stdout.write(json.dumps(out, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def _cmd_learn_status(args: argparse.Namespace) -> int:
    out = learning_status(Path(args.learning_dir), min_holdout_tasks=args.min_holdout_tasks)
    sys.stdout.write(json.dumps(out, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def _cmd_learn_evaluate(args: argparse.Namespace) -> int:
    dataset = None
    if args.dataset:
        dataset = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    if args.reliability_json:
        rel = json.loads(Path(args.reliability_json).read_text(encoding="utf-8"))
        record_reliability(
            Path(args.learning_dir),
            planned_pairs=int(rel["planned_pairs"]),
            complete_pairs=int(rel["complete_pairs"]),
            justified_vetoes=int(rel.get("justified_vetoes", 0)),
            provider_failures=int(rel.get("provider_failures", 0)),
            provenance=str(rel.get("provenance", "unknown")),
            notes=str(rel.get("notes", "")),
        )
    dev_checks: list[tuple[Path, str, str]] = []
    for raw_chk in args.require_device or ():
        parts = raw_chk.rsplit(":", 2)
        if len(parts) != 3:
            raise QueueError(f"invalid_require_device:{raw_chk!r}:expected_STATE:HEAD:SCENARIO")
        dev_checks.append((Path(parts[0]), parts[1], parts[2]))

    res = evaluate_learning_gates(
        Path(args.learning_dir),
        dataset=dataset,
        baseline_policy_id=args.baseline,
        max_steps=args.max_steps,
        patience=args.patience,
        min_holdout_tasks=args.min_holdout_tasks,
        bootstrap_resamples=args.bootstrap,
        seed=args.seed,
        require_reliability=args.require_reliability,
        required_device_checks=dev_checks,
        holdout_receipt_path=Path(args.holdout_receipt) if args.holdout_receipt else None,
    )
    rendered = json.dumps(res, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    if args.md_out:
        import nestra_efficiency as eff
        md_p = Path(args.md_out)
        md_p.parent.mkdir(parents=True, exist_ok=True)
        md_p.write_text(eff.render_human_summary(res["efficiency_report"], lang=args.lang) + "\n", encoding="utf-8")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nestra queue",
        description="Nestra 0.31 durable bounded owner-approved queue, device evidence, and gated learning CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_app = sub.add_parser("approve", help="Approve a durable bounded queue of approved pipeline state directories.")
    p_app.add_argument("--queue-dir", required=True, help="New directory for queue.json and queue.jsonl.")
    p_app.add_argument("--pipeline", action="append", default=[], help="Approved pipeline state directory (repeatable).")
    p_app.add_argument("--items-json", default=None, help="JSON file containing item specifications.")
    p_app.add_argument("--priority", action="append", default=[], help="Item priority PIN: PIPELINE_ID=INT (higher runs first).")
    p_app.add_argument("--depends-on", action="append", default=[], help="Dependencies: PIPELINE_ID=DEP1,DEP2.")
    p_app.add_argument("--require-device", action="append", default=[], help="Required physical scenario: PIPELINE_ID=SCENARIO.")
    p_app.add_argument("--queue-id", default=None, help="Optional queue identifier slug.")
    p_app.add_argument("--deadline", type=float, default=None, help="Absolute Unix timestamp deadline (seconds).")
    p_app.add_argument("--deadline-iso", default=None, help="ISO-8601 deadline with timezone.")
    p_app.add_argument("--wall-s", type=float, default=None, help="Wall-clock lifetime converted to absolute deadline at approval.")
    p_app.add_argument("--max-wall-s", type=float, default=None, help="Cumulative active wall-time budget across restarts.")
    p_app.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS_PER_ITEM, help="Max attempts per item.")
    p_app.add_argument("--max-total-attempts", type=int, default=None, help="Max total attempts across all items.")
    p_app.add_argument("--max-item-wall-s", type=float, default=None, help="Max cumulative active wall-time per item.")
    p_app.add_argument("--max-tokens", type=int, default=None, help="Shared token budget (stops on incomplete telemetry).")
    p_app.add_argument("--max-calls", type=int, default=None, help="Shared provider call budget across all items.")
    p_app.add_argument("--owner-json", default=None, help="Optional owner metadata JSON file.")
    p_app.add_argument("--learning-dir", default=None, help="Optional learning store directory.")
    p_app.set_defaults(func=_cmd_approve)

    p_st = sub.add_parser("status", help="Read-only queue snapshot with true usage aggregation.")
    p_st.add_argument("--queue-dir", required=True)
    p_st.add_argument("--no-refresh", action="store_true", help="Fold queue.jsonl only without calling nestra_pipeline.snapshot.")
    p_st.set_defaults(func=_cmd_status)

    p_adv = sub.add_parser("advance", help="Advance at most one eligible step in the approved queue.")
    p_adv.add_argument("--queue-dir", required=True)
    p_adv.add_argument("--deadline", type=float, default=None, help="Optional caller absolute Unix deadline.")
    p_adv.add_argument("--poll-waiting", action="store_true", help="Allow polling one waiting item when no ready items exist.")
    p_adv.add_argument("--learning-dir", default=None)
    p_adv.set_defaults(func=_cmd_advance)

    p_run = sub.add_parser("run", help="Run bounded queue loop until completed, waiting, blocked, expired, or cancelled.")
    p_run.add_argument("--queue-dir", required=True)
    p_run.add_argument("--deadline", type=float, default=None, help="Optional caller absolute Unix deadline.")
    p_run.add_argument("--max-steps", type=int, default=None, help="Optional maximum advance steps for this invocation.")
    p_run.add_argument("--poll-waiting", action="store_true", help="Allow one probe per waiting item when no ready items exist.")
    p_run.add_argument("--learning-dir", default=None)
    p_run.set_defaults(func=_cmd_run)

    p_can = sub.add_parser("cancel", help="Durably cancel a queue and stop further mutations.")
    p_can.add_argument("--queue-dir", required=True)
    p_can.add_argument("--reason", default="owner_cancelled")
    p_can.set_defaults(func=_cmd_cancel)

    p_ext = sub.add_parser("extras", help="Read-only 0.31 extras (queue, learning, device_verified) for a single pipeline.")
    p_ext.add_argument("--state", required=True, help="Pipeline state directory.")
    p_ext.set_defaults(func=_cmd_extras)

    p_di = sub.add_parser("device-import", help="Import paired physical device evidence via nestra_app_perf with strict provenance binding.")
    p_di.add_argument("--state", required=True, help="Pipeline state directory.")
    p_di.add_argument("--input", required=True, help="Paired physical observations JSON or JSONL.")
    p_di.add_argument("--candidate-head", required=True, help="40- or 64-char hex commit SHA of candidate.")
    p_di.add_argument("--baseline-head", required=True, help="40- or 64-char hex commit SHA of baseline.")
    p_di.add_argument("--scenario", default=None)
    p_di.add_argument("--device", default=None)
    p_di.add_argument("--os-version", default=None)
    p_di.add_argument("--network-profile", default=None)
    p_di.add_argument("--dataset-id", default=None)
    p_di.add_argument("--warmup", default=None)
    p_di.add_argument("--min-pairs", type=int, default=100)
    p_di.add_argument("--max-regression-pct", type=float, default=5.0)
    p_di.add_argument("--target-ms", type=float, default=None)
    p_di.add_argument("--bootstrap-iters", type=int, default=2000)
    p_di.add_argument("--seed", type=int, default=20261220)
    p_di.add_argument("--require-all-guards", action="store_true")
    p_di.add_argument("--require-release-targets", action="store_true")
    p_di.add_argument("--fail-on-reject", action="store_true")
    p_di.set_defaults(func=_cmd_device_import)

    p_dv = sub.add_parser("device-verify", help="Read-only check whether (head, scenario) is physically verified for state.")
    p_dv.add_argument("--state", required=True)
    p_dv.add_argument("--head", required=True)
    p_dv.add_argument("--scenario", required=True)
    p_dv.set_defaults(func=_cmd_device_verify)

    p_lr = sub.add_parser("learn-record", help="Record completed pipeline or queue outcomes into learning store (no auto policy edits).")
    p_lr.add_argument("--learning-dir", required=True)
    p_lr.add_argument("--state", default=None)
    p_lr.add_argument("--queue-dir", default=None)
    p_lr.add_argument("--policy-id", default=None)
    p_lr.add_argument("--split", choices=("observation", "dev", "holdout"), default="observation")
    p_lr.add_argument("--task-id", default=None)
    p_lr.add_argument("--language", default=None)
    p_lr.add_argument("--category", default=None)
    p_lr.add_argument("--project", default=None)
    p_lr.add_argument("--execution-order", choices=("AB", "BA"), default=None)
    p_lr.add_argument("--blind-review", action="store_true")
    p_lr.add_argument("--guards-json", default=None)
    p_lr.add_argument("--provenance", default="measured")
    p_lr.add_argument("--owner-interventions", type=int, default=0)
    p_lr.add_argument("--unnecessary-interventions", type=int, default=0)
    p_lr.add_argument("--candidate-head", default=None)
    p_lr.add_argument("--required-device-scenario", default=None)
    p_lr.set_defaults(func=_cmd_learn_record)

    p_ls = sub.add_parser("learn-status", help="Read-only learning store summary and 0.31 eligibility.")
    p_ls.add_argument("--learning-dir", required=True)
    p_ls.add_argument("--min-holdout-tasks", type=int, default=300)
    p_ls.set_defaults(func=_cmd_learn_status)

    p_le = sub.add_parser("learn-evaluate", help="Run 0.28/0.31 learning gates via nestra_efficiency (never edits policies automatically).")
    p_le.add_argument("--learning-dir", required=True)
    p_le.add_argument("--dataset", default=None, help="Optional dataset JSON path (defaults to outcomes in learning-dir).")
    p_le.add_argument("--baseline", default=None)
    p_le.add_argument("--max-steps", type=int, default=8)
    p_le.add_argument("--patience", type=int, default=3)
    p_le.add_argument("--min-holdout-tasks", type=int, default=300)
    p_le.add_argument("--bootstrap", type=int, default=2000)
    p_le.add_argument("--seed", type=int, default=20261220)
    p_le.add_argument("--reliability-json", default=None)
    p_le.add_argument("--require-reliability", action="store_true")
    p_le.add_argument("--require-device", action="append", default=[], help="STATE:HEAD:SCENARIO prerequisite (repeatable).")
    p_le.add_argument("--holdout-receipt", default=None)
    p_le.add_argument("--lang", choices=("en", "pl"), default="en")
    p_le.add_argument("--json-out", default=None)
    p_le.add_argument("--md-out", default=None)
    p_le.set_defaults(func=_cmd_learn_evaluate)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (QueueError, ValueError, OSError) as exc:
        sys.stderr.write(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
