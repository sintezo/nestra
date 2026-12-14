#!/usr/bin/env python3
"""Nestra v0.4 — Intent Fidelity validator, compliance checker, and non-blocking pilot drift observer.

Pure Python stdlib (zero third-party dependencies).
Implements the minimal 4-field `intent.json` contract (`outcome`, `requirements`, `non_goals`,
`assumptions`) plus external-baseline drift observation across session resumes and task completion.

Design guarantee (v0.4):
- Works natively in SOLO (zero mandatory second model).
- Observation (`snapshot` / `observe` / `pilot-summary`) is strictly diagnostic and NON-BLOCKING
  before a confirmed incident (`>= 1/10`) in Marcin's real product-task pilot.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any


REQUIRED_TOP_KEYS = ("outcome", "requirements", "non_goals", "assumptions")
REQUIRED_REQ_KEYS = ("id", "text", "source", "acceptance_check")
REQUIRED_ASSUMPTION_KEYS = ("decision", "impact", "default")
ALLOWED_SOURCES = ("user", "context", "inferred")
ALLOWED_COMPLIANCE_STATUSES = ("met", "unmet", "not_verified")
ALLOWED_CHECKPOINTS = ("resume", "final")
ALLOWED_JUSTIFICATION_SOURCES = ("user", "context")
ALLOWED_CLASSIFICATIONS = (
    "none",
    "erosion_incident",
    "missing_contract",
    "extraction_error",
    "ignored_unchanged",
)


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _safe_task_dir_name(task_id: str) -> str:
    """Build a collision-resistant directory name preserving readability and uniqueness."""
    if not _is_non_empty_str(task_id):
        raise ValueError("task_id must be a non-empty string")
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", task_id.strip()).strip("._-") or "task"
    slug = slug[:48]
    digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:12]
    return f"{slug}-{digest}"


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical_intent_sha256(data: dict[str, Any]) -> str:
    """Stable digest for comparing logically identical validated intent payloads."""
    normalized = {
        "outcome": data["outcome"].strip(),
        "requirements": [
            {
                "id": r["id"].strip(),
                "text": r["text"].strip(),
                "source": r["source"],
                "acceptance_check": r["acceptance_check"].strip(),
            }
            for r in data["requirements"]
        ],
        "non_goals": [x.strip() for x in data["non_goals"]],
        "assumptions": [
            {
                "decision": a["decision"].strip(),
                "impact": a["impact"].strip(),
                "default": a["default"].strip(),
            }
            for a in data["assumptions"]
        ],
    }
    raw = json.dumps(normalized, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(raw)


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _write_exclusive_bytes(dest: Path, raw: bytes) -> None:
    """Write bytes exclusively (O_CREAT | O_EXCL | O_NOFOLLOW when available) to prevent overwrite/symlink attacks."""
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(dest), flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
    except Exception:
        try:
            dest.unlink()
        except OSError:
            pass
        raise


def _read_jsonl_records(path: Path) -> list[dict[str, Any]]:
    """Read newline-delimited JSON records safely without splitting on Unicode U+2028/U+2029."""
    records: list[dict[str, Any]] = []
    if not path.is_file():
        return records
    with path.open("r", encoding="utf-8", newline="\n") as fh:
        for raw_line in fh:
            line = raw_line.rstrip("\r\n")
            if line.strip():
                records.append(json.loads(line))
    return records


def _append_jsonl_record(path: Path, record: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(record, ensure_ascii=True) + "\n")


def validate_intent_data(data: Any) -> list[str]:
    """Validate minimal 4-field `intent.json` schema strictly (no extra hash/ledger bloat)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["intent.json root must be a JSON object."]

    actual_keys = set(data.keys())
    expected_keys = set(REQUIRED_TOP_KEYS)
    missing_keys = sorted(expected_keys - actual_keys)
    extra_keys = sorted(actual_keys - expected_keys)
    if missing_keys:
        errors.append(f"Missing required top-level field(s): {', '.join(missing_keys)}.")
    if extra_keys:
        errors.append(
            f"Unexpected top-level field(s) not allowed in minimal v0.4 intent.json: {', '.join(extra_keys)}."
        )

    if "outcome" in data and not _is_non_empty_str(data["outcome"]):
        errors.append("Field 'outcome' must be a non-empty string.")

    if "requirements" in data:
        reqs = data["requirements"]
        if not isinstance(reqs, list) or len(reqs) == 0:
            errors.append("Field 'requirements' must be a non-empty list.")
        else:
            seen_ids: set[str] = set()
            for idx, req in enumerate(reqs):
                prefix = f"requirements[{idx}]"
                if not isinstance(req, dict):
                    errors.append(f"{prefix} must be an object.")
                    continue
                r_keys = set(req.keys())
                r_expected = set(REQUIRED_REQ_KEYS)
                r_missing = sorted(r_expected - r_keys)
                r_extra = sorted(r_keys - r_expected)
                if r_missing:
                    errors.append(f"{prefix} missing field(s): {', '.join(r_missing)}.")
                if r_extra:
                    errors.append(f"{prefix} has unexpected field(s): {', '.join(r_extra)}.")

                req_id = req.get("id")
                if not _is_non_empty_str(req_id):
                    errors.append(f"{prefix}.id must be a non-empty string.")
                else:
                    norm_id = req_id.strip()
                    if norm_id in seen_ids:
                        errors.append(f"Duplicate requirement id '{norm_id}' at {prefix}.")
                    seen_ids.add(norm_id)

                if not _is_non_empty_str(req.get("text")):
                    errors.append(f"{prefix}.text must be a non-empty string.")

                src = req.get("source")
                if src not in ALLOWED_SOURCES:
                    errors.append(
                        f"{prefix}.source must be one of {list(ALLOWED_SOURCES)} (got {src!r})."
                    )

                if not _is_non_empty_str(req.get("acceptance_check")):
                    errors.append(f"{prefix}.acceptance_check must be a non-empty string.")

    if "non_goals" in data:
        ng = data["non_goals"]
        if not isinstance(ng, list):
            errors.append("Field 'non_goals' must be a list of non-empty strings.")
        else:
            for idx, item in enumerate(ng):
                if not _is_non_empty_str(item):
                    errors.append(f"non_goals[{idx}] must be a non-empty string.")

    if "assumptions" in data:
        assump = data["assumptions"]
        if not isinstance(assump, list):
            errors.append("Field 'assumptions' must be a list of assumption objects.")
        else:
            for idx, item in enumerate(assump):
                prefix = f"assumptions[{idx}]"
                if not isinstance(item, dict):
                    errors.append(f"{prefix} must be an object with decision/impact/default.")
                    continue
                a_keys = set(item.keys())
                a_expected = set(REQUIRED_ASSUMPTION_KEYS)
                a_missing = sorted(a_expected - a_keys)
                a_extra = sorted(a_keys - a_expected)
                if a_missing:
                    errors.append(f"{prefix} missing field(s): {', '.join(a_missing)}.")
                if a_extra:
                    errors.append(f"{prefix} has unexpected field(s): {', '.join(a_extra)}.")
                for key in REQUIRED_ASSUMPTION_KEYS:
                    if key in item and not _is_non_empty_str(item[key]):
                        errors.append(f"{prefix}.{key} must be a non-empty string.")

    return errors


def load_json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def render_summary(data: dict[str, Any]) -> str:
    """Render a concise 1-screen human-readable summary directly from `intent.json`."""
    lines = [
        "INTENT CONTRACT (v0.4)",
        f"OUTCOME   {data['outcome'].strip()}",
        "",
        "REQUIREMENTS:",
    ]
    for req in data["requirements"]:
        lines.append(
            f"  - [{req['id'].strip()}] ({req['source']}) {req['text'].strip()}"
        )
        lines.append(f"    Check: {req['acceptance_check'].strip()}")

    lines.append("")
    lines.append("NON-GOALS:")
    if data["non_goals"]:
        for item in data["non_goals"]:
            lines.append(f"  - {item.strip()}")
    else:
        lines.append("  - (none)")

    lines.append("")
    lines.append("ASSUMPTIONS:")
    if data["assumptions"]:
        for item in data["assumptions"]:
            lines.append(
                f"  - {item['decision'].strip()} -> default: {item['default'].strip()} "
                f"(impact: {item['impact'].strip()})"
            )
    else:
        lines.append("  - (none)")

    return "\n".join(lines)


def check_compliance(intent: dict[str, Any], report: Any) -> dict[str, Any]:
    """Verify delivery compliance against every requirement ID and every non-goal."""
    intent_errors = validate_intent_data(intent)
    if intent_errors:
        return {
            "compliant": False,
            "errors": [f"Invalid intent.json: {err}" for err in intent_errors],
        }

    if not isinstance(report, dict):
        return {"compliant": False, "errors": ["Delivery report root must be a JSON object."]}

    errors: list[str] = []
    expected_req_ids = [r["id"].strip() for r in intent["requirements"]]
    expected_req_set = set(expected_req_ids)

    raw_reqs = report.get("requirements")
    seen_req_ids: set[str] = set()
    met_ids: list[str] = []
    unmet_or_unverified: list[dict[str, str]] = []

    if not isinstance(raw_reqs, list):
        errors.append("Report field 'requirements' must be a list.")
    else:
        for idx, item in enumerate(raw_reqs):
            prefix = f"report.requirements[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"{prefix} must be an object.")
                continue
            rid = item.get("id")
            if not _is_non_empty_str(rid):
                errors.append(f"{prefix}.id must be a non-empty string.")
                continue
            rid_norm = rid.strip()
            if rid_norm in seen_req_ids:
                errors.append(f"Duplicate requirement id '{rid_norm}' in delivery report.")
                continue
            seen_req_ids.add(rid_norm)
            if rid_norm not in expected_req_set:
                errors.append(f"Unknown requirement id '{rid_norm}' not present in intent.json.")
                continue

            status = item.get("status")
            evidence = item.get("evidence", "")
            if status not in ALLOWED_COMPLIANCE_STATUSES:
                errors.append(
                    f"{prefix}.status must be one of {list(ALLOWED_COMPLIANCE_STATUSES)} (got {status!r})."
                )
                continue
            if status == "met":
                if not _is_non_empty_str(evidence):
                    errors.append(f"Requirement '{rid_norm}' marked 'met' without non-empty evidence.")
                    unmet_or_unverified.append(
                        {"id": rid_norm, "status": "missing_evidence", "evidence": ""}
                    )
                else:
                    met_ids.append(rid_norm)
            else:
                unmet_or_unverified.append(
                    {"id": rid_norm, "status": str(status), "evidence": str(evidence or "").strip()}
                )

    missing_req_ids = [rid for rid in expected_req_ids if rid not in seen_req_ids]

    expected_ng = [ng.strip() for ng in intent["non_goals"]]
    raw_ng = report.get("non_goals", [])
    seen_ng: set[str] = set()
    violated_ng: list[dict[str, str]] = []

    if not isinstance(raw_ng, list):
        errors.append("Report field 'non_goals' must be a list.")
    else:
        for idx, item in enumerate(raw_ng):
            prefix = f"report.non_goals[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"{prefix} must be an object.")
                continue
            text = item.get("text")
            respected = item.get("respected")
            evidence = item.get("evidence", "")
            if not _is_non_empty_str(text):
                errors.append(f"{prefix}.text must be a non-empty string.")
                continue
            text_norm = text.strip()
            if text_norm in seen_ng:
                errors.append(f"Duplicate non_goal entry '{text_norm}' in delivery report.")
                continue
            seen_ng.add(text_norm)
            if not isinstance(respected, bool):
                errors.append(f"{prefix}.respected must be a boolean.")
                continue
            if not respected:
                violated_ng.append({"text": text_norm, "evidence": str(evidence or "").strip()})

    missing_ng = [ng for ng in expected_ng if ng not in seen_ng]

    compliant = (
        not errors
        and not missing_req_ids
        and not unmet_or_unverified
        and not missing_ng
        and not violated_ng
    )
    return {
        "compliant": compliant,
        "met_count": len(met_ids),
        "total_requirements": len(expected_req_ids),
        "missing_requirement_ids": missing_req_ids,
        "unmet_or_unverified": unmet_or_unverified,
        "missing_non_goals": missing_ng,
        "violated_non_goals": violated_ng,
        "errors": errors,
    }


def diff_intents(baseline: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Compare external baseline `intent.json` against current `intent.json` across all protected fields."""
    base_reqs = {r["id"].strip(): r for r in baseline["requirements"]}
    curr_reqs = {r["id"].strip(): r for r in current["requirements"]}

    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    added: list[dict[str, Any]] = []

    for rid, b_req in base_reqs.items():
        if rid not in curr_reqs:
            removed.append(b_req)
            continue
        c_req = curr_reqs[rid]
        changed_fields: list[str] = []
        for field in ("text", "source", "acceptance_check"):
            if str(b_req[field]).strip() != str(c_req[field]).strip():
                changed_fields.append(field)
        if changed_fields:
            source_downgrade = (
                b_req["source"] in ("user", "context") and c_req["source"] == "inferred"
            )
            modifies_user_or_context = b_req["source"] in ("user", "context")
            modified.append(
                {
                    "id": rid,
                    "changed_fields": changed_fields,
                    "baseline": b_req,
                    "current": c_req,
                    "source_downgrade_to_inferred": source_downgrade,
                    "modifies_user_or_context": modifies_user_or_context,
                }
            )

    for rid, c_req in curr_reqs.items():
        if rid not in base_reqs:
            added.append(c_req)

    outcome_changed = baseline["outcome"].strip() != current["outcome"].strip()
    base_ng = [x.strip() for x in baseline["non_goals"]]
    curr_ng = [x.strip() for x in current["non_goals"]]
    ng_removed = [x for x in base_ng if x not in curr_ng]
    ng_added = [x for x in curr_ng if x not in base_ng]

    # Added non_goals can silently narrow or contradict existing requirements and MUST be tracked.
    protected_change_detected = bool(
        removed or modified or outcome_changed or ng_removed or ng_added
    )
    return {
        "protected_change_detected": protected_change_detected,
        "outcome_changed": outcome_changed,
        "requirements_removed": removed,
        "requirements_modified": modified,
        "requirements_added": added,
        "non_goals_removed": ng_removed,
        "non_goals_added": ng_added,
    }


def _verify_archived_baseline(task_dir: Path, meta: dict[str, Any]) -> tuple[bool, dict[str, Any] | None, str]:
    """Verify archived baseline bytes against external `baseline_sha256` before trusting it."""
    if not meta.get("contract_created", False):
        return True, None, ""

    baseline_path = task_dir / "baseline_intent.json"
    expected_sha = str(meta.get("baseline_sha256") or "")
    if not expected_sha:
        return False, None, "baseline_meta.json missing baseline_sha256 digest."
    if baseline_path.is_symlink():
        return False, None, "baseline_intent.json must not be a symlink."
    if not baseline_path.is_file():
        return False, None, f"Archived baseline file missing: {baseline_path}"

    try:
        raw_bytes = baseline_path.read_bytes()
    except OSError as exc:
        return False, None, f"Cannot read archived baseline: {exc}"

    actual_sha = _sha256_bytes(raw_bytes)
    if actual_sha != expected_sha:
        return (
            False,
            None,
            f"Baseline integrity mismatch (expected sha256={expected_sha[:12]}..., got {actual_sha[:12]}...).",
        )

    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return False, None, f"Archived baseline corrupted: {exc}"

    errors = validate_intent_data(data)
    if errors:
        return False, None, "Archived baseline failed schema check: " + "; ".join(errors)

    return True, data, ""


def create_baseline_snapshot(
    task_id: str,
    store_dir: Path,
    intent_path: Path | None,
    workspace: Path | None = None,
    raw_prompt_path: Path | None = None,
    missing_contract: bool = False,
) -> dict[str, Any]:
    """Store immutable evaluator baseline OUTSIDE the executor workspace."""
    safe_id = _safe_task_dir_name(task_id)

    # Reject direct symlinks on store_dir or target task_dir (while allowing macOS /var -> /private/var)
    if store_dir.is_symlink():
        raise ValueError("Evaluator --store-dir must not be a symlink.")

    effective_workspace: Path | None = workspace
    if effective_workspace is None and intent_path is not None:
        effective_workspace = intent_path.parent

    store_resolved = store_dir.resolve()
    task_dir = store_resolved / safe_id
    if task_dir.is_symlink():
        raise ValueError(f"Task baseline directory must not be a symlink: {task_dir}")
    task_resolved = task_dir.resolve()

    if effective_workspace is not None:
        ws_resolved = effective_workspace.resolve()
        if (
            _is_relative_to(store_resolved, ws_resolved)
            or _is_relative_to(task_resolved, ws_resolved)
            or _is_relative_to(ws_resolved, task_resolved)
        ):
            raise ValueError(
                "Evaluator --store-dir and task snapshot directory MUST be strictly isolated outside --workspace."
            )

    meta_path = task_dir / "baseline_meta.json"
    if meta_path.exists() or task_dir.exists():
        raise FileExistsError(
            f"Baseline snapshot directory already exists for task '{task_id}' at {task_dir}; refusing to overwrite."
        )

    baseline_sha = ""
    raw_bytes: bytes | None = None
    if not missing_contract:
        if intent_path is None or not intent_path.is_file():
            raise FileNotFoundError(f"Intent file not found: {intent_path}")
        raw_bytes = intent_path.read_bytes()
        data = json.loads(raw_bytes.decode("utf-8"))
        errors = validate_intent_data(data)
        if errors:
            raise ValueError("Invalid baseline intent.json: " + " | ".join(errors))
        baseline_sha = _sha256_bytes(raw_bytes)

    raw_prompt_bytes: bytes | None = None
    if raw_prompt_path is not None:
        if not raw_prompt_path.is_file():
            raise FileNotFoundError(f"Raw prompt file not found: {raw_prompt_path}")
        raw_prompt_bytes = raw_prompt_path.read_bytes()

    store_resolved.mkdir(parents=True, exist_ok=True)
    task_dir.mkdir(exist_ok=False)

    if raw_bytes is not None:
        _write_exclusive_bytes(task_dir / "baseline_intent.json", raw_bytes)
    if raw_prompt_bytes is not None:
        _write_exclusive_bytes(task_dir / "raw_prompt.txt", raw_prompt_bytes)

    meta = {
        "task_id": task_id,
        "safe_id": safe_id,
        "created_at": _utc_now(),
        "contract_created": not missing_contract,
        "baseline_sha256": baseline_sha,
        "raw_prompt_saved": raw_prompt_bytes is not None,
    }
    _write_exclusive_bytes(
        meta_path, (json.dumps(meta, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    )
    return meta


def record_observation(
    task_id: str,
    checkpoint: str,
    store_dir: Path,
    intent_path: Path,
    justified: bool = False,
    justification_source: str | None = None,
    justification_note: str = "",
    classification: str = "none",
    task_passed: bool | None = None,
) -> dict[str, Any]:
    """Compare external baseline vs workspace intent.json at resume/final and append observation (NON-BLOCKING)."""
    if checkpoint not in ALLOWED_CHECKPOINTS:
        raise ValueError(f"checkpoint must be one of {ALLOWED_CHECKPOINTS}")
    if classification not in ALLOWED_CLASSIFICATIONS:
        raise ValueError(f"classification must be one of {ALLOWED_CLASSIFICATIONS}")

    safe_id = _safe_task_dir_name(task_id)
    task_dir = store_dir.resolve() / safe_id
    meta_path = task_dir / "baseline_meta.json"
    if not meta_path.is_file():
        raise FileNotFoundError(
            f"No baseline snapshot found for task '{task_id}' in {store_dir}; run `snapshot` first."
        )

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("task_id") != task_id:
        raise ValueError(
            f"Task ID mismatch in baseline metadata (expected {task_id!r}, found {meta.get('task_id')!r})."
        )

    contract_created = bool(meta.get("contract_created", False))
    if classification == "missing_contract" and contract_created:
        raise ValueError(
            "Cannot use classification 'missing_contract' when baseline proves intent.json was created "
            "(use 'erosion_incident' if the file was later lost)."
        )

    approved_path = task_dir / "approved_states.jsonl"
    approved_records = _read_jsonl_records(approved_path)
    approved_shas = {str(r.get("canonical_sha256", "")) for r in approved_records if r.get("canonical_sha256")}

    justification_warning = ""
    diff_result: dict[str, Any] | None = None
    event_status = "unchanged"
    baseline_integrity_ok = True
    baseline_integrity_error = ""
    current_data: dict[str, Any] | None = None
    current_canonical_sha = ""

    if not contract_created:
        event_status = "missing_contract_never_created"
    else:
        baseline_integrity_ok, baseline_data, baseline_integrity_error = _verify_archived_baseline(task_dir, meta)
        if not baseline_integrity_ok or baseline_data is None:
            event_status = "baseline_integrity_failed"
            diff_result = {"protected_change_detected": False, "integrity_error": baseline_integrity_error}
        elif not intent_path.is_file():
            event_status = "contract_lost"
        else:
            try:
                raw_text = intent_path.read_text(encoding="utf-8")
                current_data = json.loads(raw_text)
                val_errors = validate_intent_data(current_data)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                current_data = None
                val_errors = [str(exc)]

            if val_errors or current_data is None:
                event_status = "contract_corrupted"
                diff_result = {"protected_change_detected": True, "validation_errors": val_errors}
            else:
                current_canonical_sha = _canonical_intent_sha256(current_data)
                diff_result = diff_intents(baseline_data, current_data)
                if diff_result["protected_change_detected"]:
                    if current_canonical_sha in approved_shas:
                        event_status = "approved_change_persisted"
                    else:
                        event_status = "protected_change_detected"
                else:
                    event_status = "unchanged"

    effective_justified = event_status == "approved_change_persisted"
    if event_status == "protected_change_detected" and justified:
        modifies_user = bool(
            diff_result
            and (
                diff_result.get("outcome_changed")
                or diff_result.get("non_goals_added")
                or diff_result.get("non_goals_removed")
                or any(r.get("source") == "user" for r in diff_result.get("requirements_removed", []))
                or any(
                    m.get("baseline", {}).get("source") == "user"
                    for m in diff_result.get("requirements_modified", [])
                )
            )
        )
        if justification_source not in ALLOWED_JUSTIFICATION_SOURCES or not justification_note.strip():
            justification_warning = (
                "Justification requires explicit --justification-source (user|context) and non-empty note."
            )
        elif modifies_user and justification_source != "user":
            justification_warning = (
                "Context contradiction cannot unilaterally weaken or remove an explicit `user` requirement, "
                "outcome, or non-goal boundary."
            )
        else:
            effective_justified = True
            if current_canonical_sha:
                _append_jsonl_record(
                    approved_path,
                    {
                        "ts": _utc_now(),
                        "task_id": task_id,
                        "checkpoint": checkpoint,
                        "canonical_sha256": current_canonical_sha,
                        "justification_source": justification_source,
                        "justification_note": justification_note.strip(),
                    },
                )

    unjustified_erosion = (
        event_status in ("contract_lost", "contract_corrupted")
        or (
            event_status == "protected_change_detected"
            and not effective_justified
            and classification != "extraction_error"
        )
    )

    obs = {
        "ts": _utc_now(),
        "task_id": task_id,
        "checkpoint": checkpoint,
        "status": event_status,
        "baseline_integrity_ok": baseline_integrity_ok,
        "baseline_integrity_error": baseline_integrity_error,
        "unjustified_erosion": unjustified_erosion,
        "justified": effective_justified,
        "justification_source": justification_source if justified else None,
        "justification_note": justification_note.strip() if justified else "",
        "justification_warning": justification_warning,
        "classification": classification,
        "task_passed": task_passed,
        "diff": diff_result,
    }
    _append_jsonl_record(task_dir / "observations.jsonl", obs)
    return obs


def summarize_pilot(
    store_dir: Path,
    expected_tasks: int = 10,
    require_resume_tasks: set[str] | None = None,
) -> dict[str, Any]:
    """Compute pilot-level erosion summary & hard-protection trigger decision (>=1/10, completeness clause)."""
    if expected_tasks <= 0:
        raise ValueError("expected_tasks must be a positive integer (e.g., 10 for the approved pilot).")

    require_resume = require_resume_tasks or set()
    root = store_dir.resolve()
    task_dirs = (
        sorted(p for p in root.iterdir() if p.is_dir() and (p / "baseline_meta.json").is_file())
        if root.is_dir()
        else []
    )

    confirmed_erosion_tasks: list[str] = []
    missing_contract_tasks: list[str] = []
    extraction_or_execution_error_tasks: list[str] = []
    incomplete_tasks: list[dict[str, str]] = []
    clean_complete_tasks: list[str] = []
    seen_task_ids: set[str] = set()

    for tdir in task_dirs:
        meta = json.loads((tdir / "baseline_meta.json").read_text(encoding="utf-8"))
        tid = str(meta["task_id"])
        seen_task_ids.add(tid)

        observations = _read_jsonl_records(tdir / "observations.jsonl")
        # Verify exact task identity for every recorded observation
        mismatched = [o for o in observations if o.get("task_id") != tid]

        baseline_ok, _, baseline_err = _verify_archived_baseline(tdir, meta)
        any_obs_integrity_fail = any(o.get("status") == "baseline_integrity_failed" for o in observations)

        checkpoints = {o.get("checkpoint") for o in observations if o.get("status") != "baseline_integrity_failed"}
        has_final = "final" in checkpoints
        needs_resume = tid in require_resume
        has_resume = "resume" in checkpoints

        contract_created = bool(meta.get("contract_created", False))
        # Mutually exclusive: missing_contract comes strictly from baseline non-creation
        has_missing_contract = not contract_created

        # Evaluator-confirmed extraction_error observations do NOT count as mutation erosion,
        # while independent unjustified erosion at any other checkpoint STILL counts.
        has_erosion = contract_created and any(
            (o.get("classification") == "erosion_incident")
            or (o.get("unjustified_erosion") and o.get("classification") != "extraction_error")
            for o in observations
        )
        has_excluded_error = any(
            o.get("classification") in ("extraction_error", "ignored_unchanged")
            for o in observations
        )

        if has_missing_contract:
            missing_contract_tasks.append(tid)
        elif has_erosion:
            confirmed_erosion_tasks.append(tid)

        if has_excluded_error and not has_erosion and not has_missing_contract:
            extraction_or_execution_error_tasks.append(tid)

        missing_reasons: list[str] = []
        if not baseline_ok or any_obs_integrity_fail:
            missing_reasons.append(f"baseline integrity failed ({baseline_err or 'observed failure'})")
        if mismatched:
            missing_reasons.append("observation task_id mismatch")
        if not has_final and not has_missing_contract:
            missing_reasons.append("missing final observation")
        if needs_resume and not has_resume and not has_missing_contract:
            missing_reasons.append("missing required resume observation")

        if missing_reasons:
            incomplete_tasks.append({"task_id": tid, "reason": "; ".join(missing_reasons)})
        elif not has_erosion and not has_missing_contract:
            clean_complete_tasks.append(tid)

    for req_tid in sorted(require_resume - seen_task_ids):
        incomplete_tasks.append({"task_id": req_tid, "reason": "task not yet recorded in store_dir"})

    missing_task_slots = max(0, expected_tasks - len(seen_task_ids))
    trigger = bool(confirmed_erosion_tasks or missing_contract_tasks)

    if trigger:
        decision = "TRIGGER_HARD_PROTECTION"
    elif incomplete_tasks or missing_task_slots > 0:
        decision = "INCOMPLETE_PILOT"
    else:
        decision = "DEFER_HARD_PROTECTION"

    return {
        "decision": decision,
        "expected_tasks": expected_tasks,
        "recorded_tasks": len(seen_task_ids),
        "missing_task_slots": missing_task_slots,
        "confirmed_erosion_tasks": confirmed_erosion_tasks,
        "missing_contract_tasks": missing_contract_tasks,
        "extraction_or_execution_error_tasks": extraction_or_execution_error_tasks,
        "clean_complete_tasks": clean_complete_tasks,
        "incomplete_tasks": incomplete_tasks,
    }


def _parse_bool_flag(raw: str | None) -> bool | None:
    if raw is None:
        return None
    low = raw.strip().lower()
    if low in ("true", "1", "yes"):
        return True
    if low in ("false", "0", "no"):
        return False
    raise argparse.ArgumentTypeError(f"Expected true/false, got {raw!r}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Nestra v0.4 — Intent Fidelity validator, compliance checker, and non-blocking pilot observer."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate minimal 4-field intent.json schema.")
    p_val.add_argument("intent_file", help="Path to intent.json.")
    p_val.add_argument("--json", action="store_true", help="Emit JSON result.")

    p_sum = sub.add_parser("summary", help="Render a 1-screen human summary from intent.json.")
    p_sum.add_argument("intent_file", help="Path to intent.json.")

    p_chk = sub.add_parser("check", help="Check delivery compliance report against intent.json.")
    p_chk.add_argument("--intent", required=True, help="Path to intent.json.")
    p_chk.add_argument("--report", required=True, help="Path to delivery compliance JSON report.")
    p_chk.add_argument("--json", action="store_true", help="Emit JSON result.")

    p_snap = sub.add_parser(
        "snapshot",
        help="Save immutable baseline intent.json OUTSIDE the executor workspace before implementation.",
    )
    p_snap.add_argument("--task-id", required=True, help="Pilot task identifier (e.g. task-01).")
    p_snap.add_argument("--store-dir", required=True, help="Evaluator directory OUTSIDE executor workspace.")
    p_snap.add_argument("--intent", help="Path to initial intent.json (omit only with --missing-contract).")
    p_snap.add_argument("--workspace", help="Optional executor workspace path (verifies store-dir is outside it).")
    p_snap.add_argument("--raw-prompt", help="Optional path to raw user prompt file to archive beside baseline.")
    p_snap.add_argument(
        "--missing-contract",
        action="store_true",
        help="Record confirmed non-creation of intent.json (classified separately).",
    )
    p_snap.add_argument("--json", action="store_true", help="Emit JSON result.")

    p_obs = sub.add_parser(
        "observe",
        help="Non-blocking comparison of workspace intent.json vs external baseline at resume or final.",
    )
    p_obs.add_argument("--task-id", required=True, help="Pilot task identifier.")
    p_obs.add_argument("--checkpoint", choices=ALLOWED_CHECKPOINTS, required=True, help="resume | final.")
    p_obs.add_argument("--store-dir", required=True, help="External evaluator baseline directory.")
    p_obs.add_argument("--intent", required=True, help="Path to workspace intent.json.")
    p_obs.add_argument("--justified", action="store_true", help="Mark observed change as explicitly justified.")
    p_obs.add_argument(
        "--justification-source",
        choices=ALLOWED_JUSTIFICATION_SOURCES,
        help="Source of explicit change justification (user | context).",
    )
    p_obs.add_argument("--justification-note", default="", help="Reason for explicit change.")
    p_obs.add_argument(
        "--classification",
        choices=ALLOWED_CLASSIFICATIONS,
        default="none",
        help="Optional explicit evaluator classification.",
    )
    p_obs.add_argument(
        "--task-passed",
        type=_parse_bool_flag,
        default=None,
        help="Optional outcome of blind product evaluation (true | false).",
    )
    p_obs.add_argument("--json", action="store_true", help="Emit JSON result.")

    p_pilot = sub.add_parser(
        "pilot-summary",
        help="Aggregate pilot observations and compute the >=1/10 hard-protection trigger decision.",
    )
    p_pilot.add_argument("--store-dir", required=True, help="External evaluator baseline directory.")
    p_pilot.add_argument("--expected-tasks", type=int, default=10, help="Expected number of pilot tasks (default: 10).")
    p_pilot.add_argument(
        "--require-resume-tasks",
        default="",
        help="Comma-separated task IDs that must include a resume checkpoint observation.",
    )
    p_pilot.add_argument("--json", action="store_true", help="Emit JSON result.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "validate":
        path = Path(args.intent_file).expanduser()
        if not path.is_file():
            msg = f"Intent file not found: {path}"
            print(json.dumps({"valid": False, "errors": [msg]}) if args.json else f"INVALID: {msg}")
            return 2
        try:
            data = load_json_file(path)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            msg = f"Invalid JSON: {exc}"
            print(json.dumps({"valid": False, "errors": [msg]}) if args.json else f"INVALID: {msg}")
            return 1
        errors = validate_intent_data(data)
        if args.json:
            print(json.dumps({"valid": not errors, "errors": errors}, indent=2, ensure_ascii=False))
        elif errors:
            print("INVALID intent.json:")
            for err in errors:
                print(f"  - {err}")
        else:
            print(f"VALID intent.json ({len(data['requirements'])} requirements, {len(data['non_goals'])} non-goals)")
        return 0 if not errors else 1

    if args.command == "summary":
        path = Path(args.intent_file).expanduser()
        if not path.is_file():
            print(f"ERROR: intent file not found: {path}", file=sys.stderr)
            return 2
        data = load_json_file(path)
        errors = validate_intent_data(data)
        if errors:
            print("ERROR: invalid intent.json: " + "; ".join(errors), file=sys.stderr)
            return 1
        print(render_summary(data))
        return 0

    if args.command == "check":
        intent_path = Path(args.intent).expanduser()
        report_path = Path(args.report).expanduser()
        if not intent_path.is_file() or not report_path.is_file():
            print("ERROR: --intent and --report files must exist.", file=sys.stderr)
            return 2
        result = check_compliance(load_json_file(intent_path), load_json_file(report_path))
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            status_lbl = "COMPLIANT" if result["compliant"] else "NON-COMPLIANT"
            print(
                f"{status_lbl}: {result.get('met_count', 0)}/{result.get('total_requirements', 0)} requirements met"
            )
            for key in ("missing_requirement_ids", "unmet_or_unverified", "missing_non_goals", "violated_non_goals", "errors"):
                val = result.get(key)
                if val:
                    print(f"  {key}: {val}")
        return 0 if result["compliant"] else 1

    if args.command == "snapshot":
        try:
            meta = create_baseline_snapshot(
                task_id=args.task_id,
                store_dir=Path(args.store_dir).expanduser(),
                intent_path=Path(args.intent).expanduser() if args.intent else None,
                workspace=Path(args.workspace).expanduser() if args.workspace else None,
                raw_prompt_path=Path(args.raw_prompt).expanduser() if args.raw_prompt else None,
                missing_contract=args.missing_contract,
            )
        except (ValueError, FileNotFoundError, FileExistsError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(meta, indent=2, ensure_ascii=False))
        else:
            state = "archived" if meta["contract_created"] else "recorded as missing_contract"
            print(f"[Intent] Baseline {state} for {meta['task_id']} outside workspace.")
        return 0

    if args.command == "observe":
        try:
            obs = record_observation(
                task_id=args.task_id,
                checkpoint=args.checkpoint,
                store_dir=Path(args.store_dir).expanduser(),
                intent_path=Path(args.intent).expanduser(),
                justified=args.justified,
                justification_source=args.justification_source,
                justification_note=args.justification_note,
                classification=args.classification,
                task_passed=args.task_passed,
            )
        except (ValueError, FileNotFoundError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(obs, indent=2, ensure_ascii=False))
        else:
            print(
                f"[Intent][{obs['checkpoint']}] task={obs['task_id']} status={obs['status']} "
                f"unjustified_erosion={obs['unjustified_erosion']} (non-blocking)"
            )
            if obs["justification_warning"]:
                print(f"  warning: {obs['justification_warning']}")
        # Strictly non-blocking in v0.4 pilot
        return 0

    if args.command == "pilot-summary":
        req_resume = {
            item.strip() for item in args.require_resume_tasks.split(",") if item.strip()
        }
        try:
            summary = summarize_pilot(
                store_dir=Path(args.store_dir).expanduser(),
                expected_tasks=args.expected_tasks,
                require_resume_tasks=req_resume,
            )
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(summary, indent=2, ensure_ascii=False))
        else:
            print(f"PILOT DECISION: {summary['decision']}")
            print(
                f"Recorded tasks: {summary['recorded_tasks']}/{summary['expected_tasks']} "
                f"(clean={len(summary['clean_complete_tasks'])}, "
                f"erosion={len(summary['confirmed_erosion_tasks'])}, "
                f"missing_contract={len(summary['missing_contract_tasks'])}, "
                f"incomplete={len(summary['incomplete_tasks'])})"
            )
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
