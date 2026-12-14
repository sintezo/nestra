#!/usr/bin/env python3
"""Nestra v0.6 — Evidence-Driven Decision Advantage helper.

Manages standalone optional `decision.json` contracts for measurable software
and business/operational decisions:
  - Strict pre-registration lock (`init`) with optional external `--anchor-dir`
    preventing post-hoc edits to `advantage_threshold`, `value_metric`,
    `hard_constraints`, or predictions. (Same-user local tampering without an
    external anchor is a documented trust boundary.)
  - Bounded discriminating experiments (`record-experiment`, max 2 by default)
    charging cumulative experiment cost using exact Decimal arithmetic.
  - Mechanical 5-condition autonomous override gate (`decide`):
    requires OBSERVED baselines for BOTH user and status_quo, intent alignment,
    100% hard-constraint preservation (blocking unsafe fallbacks too), net
    advantage >= pre-registered threshold after cumulative cost, reversibility,
    and error cost <= risk budget.
  - Crash-safe, idempotent, O_NOFOLLOW-protected anonymous calibration ledger
    (`record-outcome`, `calibrate`) strictly separated from local free-text
    shadow lesson candidates (`shadow_candidates.jsonl`, `auto_inject: false`).
  - Strict 20-case release-gate evaluator (`benchmark-summary`) comparing
    decision quality & execution quality against H, A (v0.5), and status_quo.

Zero third-party dependencies (Python 3.9+ stdlib only).
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
import stat
import statistics
import sys
import tempfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from verify_delivery import validate_delivery_report_data  # noqa: E402


EXIT_OK = 0
EXIT_BLOCKED = 1
EXIT_USAGE = 2
EXIT_INCONCLUSIVE = 3
EXIT_ESCALATE = 4

VALID_ROLES = ("user", "status_quo", "alternative")
VALID_DECISION_VERDICTS = (
    "AUTONOMOUS_OVERRIDE",
    "KEEP_USER_HYPOTHESIS",
    "KEEP_STATUS_QUO",
    "INCONCLUSIVE_KEEP_USER",
    "ESCALATE_TO_HUMAN",
    "BLOCKED_CONSTRAINT_VIOLATION",
)
ALLOWED_DOMAINS = (
    "software",
    "perf",
    "arch",
    "security",
    "pricing",
    "ops",
    "product",
    "other",
)
BENCHMARK_DOMAINS = ("software", "business_ops")

ALLOWED_DECISION_FIELDS = frozenset(
    {
        "goal",
        "hard_constraints",
        "value_metric",
        "advantage_threshold",
        "risk_budget",
        "max_experiments",
        "hypotheses",
    }
)
ALLOWED_METRIC_FIELDS = frozenset({"name", "unit", "higher_is_better", "scale_min", "scale_max"})
ALLOWED_HYPOTHESIS_FIELDS = frozenset(
    {
        "id",
        "role",
        "summary",
        "predicted_net_value",
        "baseline_observed_value",
        "falsification_condition",
        "reversible",
        "estimated_error_cost",
        "hard_constraints_preserved",
    }
)

DEFAULT_MAX_EXPERIMENTS = 2
DEFAULT_LEDGER_PATH = Path.home() / ".nestra" / "decisions.jsonl"
DEFAULT_SHADOW_PATH = Path.home() / ".nestra" / "shadow_candidates.jsonl"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _to_dec(val: int | float | Decimal) -> Decimal:
    if isinstance(val, Decimal):
        return val
    return Decimal(str(val))


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".nestra-dec-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


@contextlib.contextmanager
def _file_lock(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.is_symlink():
        raise ValueError(f"lock file must not be a symlink: {lock_path}")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(lock_path), flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"lock path is not a regular file: {lock_path}")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_jsonl_fd_safe(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"ledger path is not a regular file: {path}")
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise

    rows: list[dict[str, Any]] = []
    for idx, line in enumerate(raw.split("\n"), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSONL on line {idx} of {path}: {exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"JSONL line {idx} must be an object")
        rows.append(obj)
    return rows


def _append_jsonl_idempotent(ledger_path: Path, record: dict[str, Any], event_id: str) -> bool:
    """Append JSONL safely under lock using O_NOFOLLOW + regular-file check; deduplicate by event_id."""
    if ledger_path.is_symlink():
        raise ValueError(f"ledger path must not be a symlink: {ledger_path}")
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = ledger_path.with_name(f".{ledger_path.name}.lock")
    line = json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n"

    with _file_lock(lock_path):
        # Open under lock with O_NOFOLLOW (prevents symlink TOCTOU races!) and verify regular file.
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(ledger_path), flags, 0o600)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"ledger path is not a regular file: {ledger_path}")
            with os.fdopen(fd, "r+", encoding="utf-8") as fh:
                existing = fh.read()
                for existing_line in existing.split("\n"):
                    s = existing_line.strip()
                    if not s:
                        continue
                    try:
                        obj = json.loads(s)
                        if isinstance(obj, dict) and obj.get("event_id") == event_id:
                            return False
                    except json.JSONDecodeError:
                        continue
                fh.seek(0, os.SEEK_END)
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
            return True
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise


def _check_scale_bounds(val: float, metric: dict[str, Any], field_label: str) -> str | None:
    smin = metric.get("scale_min")
    smax = metric.get("scale_max")
    dval = _to_dec(val)
    if _is_finite_number(smin) and dval < _to_dec(smin):
        return f"{field_label} ({val}) is below value_metric.scale_min ({smin})"
    if _is_finite_number(smax) and dval > _to_dec(smax):
        return f"{field_label} ({val}) exceeds value_metric.scale_max ({smax})"
    return None


def validate_decision_data(data: Any) -> list[str]:
    """Strictly validate a standalone v0.6 decision.json pre-registration contract."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["decision.json must be a JSON object"]

    extra = sorted(set(data.keys()) - ALLOWED_DECISION_FIELDS)
    if extra:
        errors.append(f"unexpected top-level field(s): {', '.join(extra)}")

    goal = data.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        errors.append("goal must be a non-empty string")

    constraints = data.get("hard_constraints")
    if not isinstance(constraints, list) or not all(isinstance(c, str) and c.strip() for c in constraints):
        errors.append("hard_constraints must be a list of non-empty strings")

    metric = data.get("value_metric")
    valid_metric = False
    if not isinstance(metric, dict):
        errors.append("value_metric must be an object")
    else:
        m_extra = sorted(set(metric.keys()) - ALLOWED_METRIC_FIELDS)
        if m_extra:
            errors.append(f"unexpected value_metric field(s): {', '.join(m_extra)}")
        if not isinstance(metric.get("name"), str) or not str(metric.get("name")).strip():
            errors.append("value_metric.name must be a non-empty string")
        if not isinstance(metric.get("unit"), str) or not str(metric.get("unit")).strip():
            errors.append("value_metric.unit must be a non-empty string")
        if not isinstance(metric.get("higher_is_better"), bool):
            errors.append("value_metric.higher_is_better must be a boolean")
        smin = metric.get("scale_min")
        smax = metric.get("scale_max")
        if smin is not None and not _is_finite_number(smin):
            errors.append("value_metric.scale_min must be a finite number when provided")
        if smax is not None and not _is_finite_number(smax):
            errors.append("value_metric.scale_max must be a finite number when provided")
        if _is_finite_number(smin) and _is_finite_number(smax) and _to_dec(smax) <= _to_dec(smin):
            errors.append("value_metric.scale_max must be > scale_min")
        else:
            valid_metric = True

    threshold = data.get("advantage_threshold")
    if not _is_finite_number(threshold) or _to_dec(threshold) <= 0:
        errors.append("advantage_threshold must be a positive finite number")

    risk_budget = data.get("risk_budget")
    if not _is_finite_number(risk_budget) or _to_dec(risk_budget) < 0:
        errors.append("risk_budget must be a non-negative finite number")

    max_exp = data.get("max_experiments", DEFAULT_MAX_EXPERIMENTS)
    if isinstance(max_exp, bool) or not isinstance(max_exp, int) or max_exp < 1 or max_exp > 2:
        errors.append("max_experiments must be an integer 1 or 2")

    hyps = data.get("hypotheses")
    if not isinstance(hyps, list) or len(hyps) < 3:
        errors.append("hypotheses must be a list containing at least user, status_quo, and alternative")
    else:
        seen_ids: set[str] = set()
        role_counts: dict[str, int] = {r: 0 for r in VALID_ROLES}
        for i, hyp in enumerate(hyps):
            if not isinstance(hyp, dict):
                errors.append(f"hypotheses[{i}] must be an object")
                continue
            h_extra = sorted(set(hyp.keys()) - ALLOWED_HYPOTHESIS_FIELDS)
            if h_extra:
                errors.append(f"hypotheses[{i}] has unexpected field(s): {', '.join(h_extra)}")
            hid = hyp.get("id")
            if not isinstance(hid, str) or not hid.strip():
                errors.append(f"hypotheses[{i}].id must be a non-empty string")
            elif hid in seen_ids:
                errors.append(f"duplicate hypothesis id: {hid}")
            else:
                seen_ids.add(hid)

            role = hyp.get("role")
            if role not in VALID_ROLES:
                errors.append(f"hypotheses[{i}].role must be one of {VALID_ROLES}")
            else:
                role_counts[role] += 1

            if not isinstance(hyp.get("summary"), str) or not str(hyp.get("summary")).strip():
                errors.append(f"hypotheses[{i}].summary must be a non-empty string")
            pred = hyp.get("predicted_net_value")
            if not _is_finite_number(pred):
                errors.append(f"hypotheses[{i}].predicted_net_value must be a finite number")
            elif valid_metric and isinstance(metric, dict):
                b_err = _check_scale_bounds(float(pred), metric, f"hypotheses[{i}].predicted_net_value")
                if b_err:
                    errors.append(b_err)

            if "baseline_observed_value" in hyp and hyp["baseline_observed_value"] is not None:
                bobs = hyp["baseline_observed_value"]
                if not _is_finite_number(bobs):
                    errors.append(f"hypotheses[{i}].baseline_observed_value must be a finite number or null")
                elif valid_metric and isinstance(metric, dict):
                    b_err = _check_scale_bounds(float(bobs), metric, f"hypotheses[{i}].baseline_observed_value")
                    if b_err:
                        errors.append(b_err)

            if not isinstance(hyp.get("falsification_condition"), str) or not str(
                hyp.get("falsification_condition")
            ).strip():
                errors.append(f"hypotheses[{i}].falsification_condition must be a non-empty string")
            if not isinstance(hyp.get("reversible"), bool):
                errors.append(f"hypotheses[{i}].reversible must be a boolean")
            if not _is_finite_number(hyp.get("estimated_error_cost")) or _to_dec(hyp["estimated_error_cost"]) < 0:
                errors.append(f"hypotheses[{i}].estimated_error_cost must be a non-negative finite number")
            if not isinstance(hyp.get("hard_constraints_preserved"), bool):
                errors.append(f"hypotheses[{i}].hard_constraints_preserved must be a boolean")

        if role_counts["user"] != 1:
            errors.append(f"hypotheses must contain exactly 1 role='user' (found {role_counts['user']})")
        if role_counts["status_quo"] != 1:
            errors.append(f"hypotheses must contain exactly 1 role='status_quo' (found {role_counts['status_quo']})")
        if role_counts["alternative"] < 1:
            errors.append("hypotheses must contain at least 1 role='alternative'")

    return errors


def _signed_advantage_dec(candidate_val: Decimal, baseline_val: Decimal, higher_is_better: bool) -> Decimal:
    return (candidate_val - baseline_val) if higher_is_better else (baseline_val - candidate_val)


def _apply_cost_dec(raw_value: Decimal, total_cost: Decimal, higher_is_better: bool) -> Decimal:
    return (raw_value - total_cost) if higher_is_better else (raw_value + total_cost)


def _compute_history_sha256(pre_sha: str, experiments: list[dict[str, Any]]) -> str:
    return _sha256_bytes(_canonical_json_bytes({"pre_registered_sha256": pre_sha, "experiments": experiments}))


def _validate_experiment_history(
    experiments: Any,
    dec: dict[str, Any],
    pre_sha: str,
    recorded_history_sha: str,
) -> list[dict[str, Any]]:
    if not isinstance(experiments, list):
        raise ValueError("corrupted experiments list in decision_session.json")
    max_exp = int(dec.get("max_experiments", DEFAULT_MAX_EXPERIMENTS))
    if len(experiments) > max_exp:
        raise ValueError(f"corrupted session: {len(experiments)} experiments exceed pre-registered max_experiments={max_exp}")

    by_id = {h["id"]: h for h in dec["hypotheses"]}
    metric = dec["value_metric"]
    for idx, exp in enumerate(experiments, start=1):
        if not isinstance(exp, dict):
            raise ValueError(f"corrupted experiment entry #{idx}")
        if exp.get("experiment_index") != idx:
            raise ValueError(f"corrupted experiment_index at entry #{idx}")
        hid = exp.get("hypothesis_id")
        if hid not in by_id:
            raise ValueError(f"unknown hypothesis_id in experiment history: {hid}")
        hyp = by_id[hid]
        if exp.get("role") != hyp["role"]:
            raise ValueError(f"mismatched role in experiment history #{idx}")
        obs = exp.get("observed_value")
        cost = exp.get("experiment_cost")
        if not _is_finite_number(obs) or not _is_finite_number(cost) or _to_dec(cost) < 0:
            raise ValueError(f"invalid numeric fields in experiment history #{idx}")
        b_err = _check_scale_bounds(float(obs), metric, f"experiment #{idx} observed_value")
        if b_err:
            raise ValueError(b_err)
        if not isinstance(exp.get("falsified"), bool):
            raise ValueError(f"invalid falsified flag in experiment history #{idx}")
        if not isinstance(exp.get("evidence"), str) or not str(exp.get("evidence")).strip():
            raise ValueError(f"missing evidence in experiment history #{idx}")

    expected_hist_sha = _compute_history_sha256(pre_sha, experiments)
    if not recorded_history_sha or recorded_history_sha != expected_hist_sha:
        raise ValueError("experiment history integrity check failed (history digest mismatch)")
    return experiments


def _write_external_anchor(anchor_file: Path, pre_sha: str, history_sha: str) -> None:
    if anchor_file.is_symlink():
        raise ValueError(f"anchor file must not be a symlink: {anchor_file}")
    _atomic_write_json(
        anchor_file,
        {
            "pre_registered_sha256": pre_sha,
            "history_sha256": history_sha,
            "updated_at": _utc_now(),
        },
    )


def _verify_external_anchor(anchor_file: Path, pre_sha: str, history_sha: str) -> None:
    if anchor_file.is_symlink() or not anchor_file.is_file():
        raise ValueError(f"external anchor missing or invalid: {anchor_file}")
    anc = json.loads(anchor_file.read_text(encoding="utf-8"))
    if not isinstance(anc, dict):
        raise ValueError("corrupted external anchor")
    if anc.get("pre_registered_sha256") != pre_sha:
        raise ValueError("external anchor pre_registered_sha256 mismatch (pre-registration tampered)")
    if anc.get("history_sha256") != history_sha:
        raise ValueError("external anchor history_sha256 mismatch (experiment history tampered)")


def load_and_verify_session(resolved_session: Path) -> dict[str, Any]:
    """Load session, verify pre-registration SHA-256, experiment history digest, and external anchor if set."""
    state_file = resolved_session / "decision_session.json"
    pre_reg_file = resolved_session / "pre_registered_decision.json"
    if not state_file.is_file() or state_file.is_symlink():
        raise FileNotFoundError(f"decision session not found or invalid in {resolved_session}")
    if not pre_reg_file.is_file() or pre_reg_file.is_symlink():
        raise ValueError(f"pre-registered decision baseline missing or invalid in {resolved_session}")

    state = json.loads(state_file.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("corrupted decision_session.json")

    expected_sha = str(state.get("pre_registered_sha256", ""))
    actual_bytes = pre_reg_file.read_bytes()
    actual_sha = _sha256_bytes(actual_bytes)
    if not expected_sha or actual_sha != expected_sha:
        raise ValueError(
            "pre-registered decision integrity check failed (threshold, metric, or predictions were modified after init)"
        )

    pre_reg_data = json.loads(actual_bytes.decode("utf-8"))
    val_errs = validate_decision_data(pre_reg_data)
    if val_errs:
        raise ValueError("corrupted pre-registered decision: " + " | ".join(val_errs))

    # Always derive max_experiments from verified pre-registration (ignore mutated session copies).
    verified_max_exp = int(pre_reg_data.get("max_experiments", DEFAULT_MAX_EXPERIMENTS))
    state["max_experiments"] = verified_max_exp

    hist_sha = str(state.get("history_sha256", ""))
    _validate_experiment_history(state.get("experiments"), pre_reg_data, actual_sha, hist_sha)

    anchor_path_str = state.get("anchor_file")
    if anchor_path_str:
        _verify_external_anchor(Path(str(anchor_path_str)), actual_sha, hist_sha)

    state["_decision_obj"] = pre_reg_data
    return state


def init_decision_session(
    decision_path: Path,
    session_dir: Path,
    *,
    anchor_dir: Path | None = None,
) -> dict[str, Any]:
    """Pre-register decision.json with immutable SHA-256 lock (+ optional external anchor) BEFORE experiments."""
    if decision_path.is_symlink():
        raise ValueError(f"decision file must not be a symlink: {decision_path}")
    if session_dir.is_symlink():
        raise ValueError(f"session_dir must not be a symlink: {session_dir}")
    if anchor_dir is not None and anchor_dir.is_symlink():
        raise ValueError(f"anchor_dir must not be a symlink: {anchor_dir}")
    if not decision_path.is_file():
        raise FileNotFoundError(f"decision file does not exist: {decision_path}")

    raw_text = decision_path.read_text(encoding="utf-8")
    data = json.loads(raw_text)
    errors = validate_decision_data(data)
    if errors:
        raise ValueError("invalid decision.json: " + " | ".join(errors))

    normalized = dict(data)
    normalized.setdefault("max_experiments", DEFAULT_MAX_EXPERIMENTS)

    resolved_session = session_dir.resolve()
    resolved_decision = decision_path.resolve()
    if resolved_decision.parent == resolved_session or str(resolved_decision).startswith(str(resolved_session) + os.sep):
        raise ValueError("source decision file must not live inside session_dir")

    resolved_anchor_file: Path | None = None
    if anchor_dir is not None:
        resolved_anchor_dir = anchor_dir.resolve()
        if resolved_anchor_dir == resolved_session or str(resolved_anchor_dir).startswith(str(resolved_session) + os.sep):
            raise ValueError("anchor_dir must live outside session_dir")
        resolved_anchor_dir.mkdir(parents=True, exist_ok=True)
        anchor_key = _sha256_bytes(str(resolved_session).encode("utf-8"))[:16]
        resolved_anchor_file = resolved_anchor_dir / f"anchor-{anchor_key}.json"

    resolved_session.mkdir(parents=True, exist_ok=True)
    with _file_lock(resolved_session / ".decision.lock"):
        state_file = resolved_session / "decision_session.json"
        pre_reg_file = resolved_session / "pre_registered_decision.json"
        if state_file.exists() or pre_reg_file.exists():
            raise FileExistsError(
                f"decision session already initialized in {resolved_session} (refusing to overwrite pre-registration)"
            )

        canonical_bytes = _canonical_json_bytes(normalized)
        pre_sha = _sha256_bytes(canonical_bytes)
        hist_sha = _compute_history_sha256(pre_sha, [])

        fd, tmp_pre = tempfile.mkstemp(prefix=".pre-reg-", suffix=".tmp", dir=str(resolved_session))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(canonical_bytes)
            os.replace(tmp_pre, pre_reg_file)
        except Exception:
            try:
                os.unlink(tmp_pre)
            except OSError:
                pass
            raise

        if resolved_anchor_file is not None:
            _write_external_anchor(resolved_anchor_file, pre_sha, hist_sha)

        state = {
            "schema_version": "0.6",
            "created_at": _utc_now(),
            "pre_registered_sha256": pre_sha,
            "history_sha256": hist_sha,
            "anchor_file": str(resolved_anchor_file) if resolved_anchor_file else None,
            "max_experiments": int(normalized["max_experiments"]),
            "experiments": [],
            "decision": None,
            "outcome": None,
            "outcome_persisted": False,
        }
        _atomic_write_json(state_file, state)
        return state


def record_experiment(
    session_dir: Path,
    *,
    hypothesis_id: str,
    observed_value: float,
    experiment_cost: float,
    evidence: str,
    falsified: bool = False,
) -> dict[str, Any]:
    """Record one discriminating experiment observation against pre-registered predictions."""
    if session_dir.is_symlink():
        raise ValueError(f"session_dir must not be a symlink: {session_dir}")
    if not _is_finite_number(observed_value):
        raise ValueError("observed_value must be a finite number")
    if not _is_finite_number(experiment_cost) or _to_dec(experiment_cost) < 0:
        raise ValueError("experiment_cost must be a non-negative finite number")
    clean_evidence = evidence.strip()
    if not clean_evidence:
        raise ValueError("evidence must not be empty")

    resolved_session = session_dir.resolve()
    with _file_lock(resolved_session / ".decision.lock"):
        state = load_and_verify_session(resolved_session)
        dec = state.pop("_decision_obj")

        if state.get("decision") is not None:
            raise ValueError("decision already finalized; cannot record new experiments after decision")

        exps = list(state.get("experiments", []))
        max_exp = int(dec.get("max_experiments", DEFAULT_MAX_EXPERIMENTS))
        if len(exps) >= max_exp:
            raise ValueError(f"max_experiments cap reached ({max_exp}); refusing additional experiment")

        by_id = {h["id"]: h for h in dec["hypotheses"]}
        if hypothesis_id not in by_id:
            raise ValueError(f"unknown hypothesis_id: {hypothesis_id}")

        b_err = _check_scale_bounds(float(observed_value), dec["value_metric"], "observed_value")
        if b_err:
            raise ValueError(b_err)

        hyp = by_id[hypothesis_id]
        pred_dec = _to_dec(hyp["predicted_net_value"])
        obs_dec = _to_dec(observed_value)
        cost_dec = _to_dec(experiment_cost)
        higher_is_better = bool(dec["value_metric"]["higher_is_better"])
        net_after_single = _apply_cost_dec(obs_dec, cost_dec, higher_is_better)

        entry = {
            "experiment_index": len(exps) + 1,
            "ts": _utc_now(),
            "hypothesis_id": hypothesis_id,
            "role": hyp["role"],
            "predicted_net_value": float(hyp["predicted_net_value"]),
            "observed_value": float(observed_value),
            "experiment_cost": float(experiment_cost),
            "net_after_single_cost": float(net_after_single),
            "prediction_abs_error": float(abs(obs_dec - pred_dec)),
            "falsified": bool(falsified),
            "evidence": clean_evidence,
        }
        exps.append(entry)
        new_hist_sha = _compute_history_sha256(str(state["pre_registered_sha256"]), exps)
        state["experiments"] = exps
        state["history_sha256"] = new_hist_sha
        if state.get("anchor_file"):
            _write_external_anchor(Path(str(state["anchor_file"])), str(state["pre_registered_sha256"]), new_hist_sha)
        _atomic_write_json(resolved_session / "decision_session.json", state)
        return entry


def make_decision(
    session_dir: Path,
    *,
    chosen_id: str,
    rationale: str,
    intent_aligned: bool = True,
) -> dict[str, Any]:
    """Mechanically evaluate the 5-condition autonomous override gate with exact Decimal math."""
    if session_dir.is_symlink():
        raise ValueError(f"session_dir must not be a symlink: {session_dir}")
    clean_rationale = rationale.strip()
    if not clean_rationale:
        raise ValueError("rationale must not be empty")

    resolved_session = session_dir.resolve()
    with _file_lock(resolved_session / ".decision.lock"):
        state = load_and_verify_session(resolved_session)
        dec = state.pop("_decision_obj")

        if state.get("decision") is not None:
            raise ValueError("decision already finalized in this session")

        by_id = {h["id"]: h for h in dec["hypotheses"]}
        if chosen_id not in by_id:
            raise ValueError(f"unknown chosen_id: {chosen_id}")

        user_hyp = next(h for h in dec["hypotheses"] if h["role"] == "user")
        sq_hyp = next(h for h in dec["hypotheses"] if h["role"] == "status_quo")
        chosen = by_id[chosen_id]

        exps = list(state.get("experiments", []))
        total_exp_cost_dec = sum((_to_dec(e["experiment_cost"]) for e in exps), Decimal("0"))
        higher_is_better = bool(dec["value_metric"]["higher_is_better"])
        threshold_dec = _to_dec(dec["advantage_threshold"])
        risk_budget_dec = _to_dec(dec["risk_budget"])

        latest_exp: dict[str, dict[str, Any]] = {}
        any_falsified: set[str] = set()
        for e in exps:
            hid = str(e["hypothesis_id"])
            latest_exp[hid] = e
            if e.get("falsified"):
                any_falsified.add(hid)

        def _observed_baseline_ref(hyp: dict[str, Any]) -> tuple[Decimal | None, str]:
            hid = hyp["id"]
            if hid in latest_exp:
                return _to_dec(latest_exp[hid]["observed_value"]), "experiment_observed"
            if hyp.get("baseline_observed_value") is not None:
                return _to_dec(hyp["baseline_observed_value"]), "pre_registered_baseline_observed"
            return None, "unobserved_prediction_only"

        user_ref_dec, user_ref_src = _observed_baseline_ref(user_hyp)
        sq_ref_dec, sq_ref_src = _observed_baseline_ref(sq_hyp)

        chosen_exp = latest_exp.get(chosen_id)
        chosen_tested = chosen_exp is not None
        chosen_falsified = chosen_id in any_falsified
        chosen_net_dec = (
            _apply_cost_dec(_to_dec(chosen_exp["observed_value"]), total_exp_cost_dec, higher_is_better)
            if chosen_exp is not None
            else None
        )

        adv_vs_user_dec = (
            _signed_advantage_dec(chosen_net_dec, user_ref_dec, higher_is_better)
            if (chosen_net_dec is not None and user_ref_dec is not None)
            else None
        )
        adv_vs_sq_dec = (
            _signed_advantage_dec(chosen_net_dec, sq_ref_dec, higher_is_better)
            if (chosen_net_dec is not None and sq_ref_dec is not None)
            else None
        )

        # Evaluate 5 autonomous override conditions using EXACT unrounded Decimal comparisons
        c1_intent = bool(intent_aligned)
        c2_constraints = bool(chosen["hard_constraints_preserved"])
        c3_experiment_beats_both = bool(
            chosen_tested
            and not chosen_falsified
            and user_ref_dec is not None
            and sq_ref_dec is not None
            and adv_vs_user_dec is not None
            and adv_vs_sq_dec is not None
            and adv_vs_user_dec >= threshold_dec
            and adv_vs_sq_dec >= threshold_dec
        )
        c4_reversible = bool(chosen["reversible"])
        c5_risk_ok = _to_dec(chosen["estimated_error_cost"]) <= risk_budget_dec

        gate = {
            "intent_aligned": c1_intent,
            "hard_constraints_preserved": c2_constraints,
            "both_baselines_observed": (user_ref_dec is not None and sq_ref_dec is not None),
            "experiment_beats_user_and_status_quo_by_threshold": c3_experiment_beats_both,
            "reversible": c4_reversible,
            "within_risk_budget": c5_risk_ok,
        }

        effective_id: str | None = chosen_id
        if not c2_constraints:
            verdict = "BLOCKED_CONSTRAINT_VIOLATION"
            effective_id = user_hyp["id"]
            human_one_liner = (
                f"Blocked '{chosen_id}': violates hard_constraints; falling back to '{user_hyp['id']}'."
            )
        elif chosen["role"] == "user":
            verdict = "KEEP_USER_HYPOTHESIS"
            effective_id = user_hyp["id"]
            human_one_liner = f"Keeping your proposed solution '{user_hyp['id']}' ({clean_rationale})."
        else:
            if not c1_intent:
                verdict = "ESCALATE_TO_HUMAN"
                effective_id = user_hyp["id"]
                human_one_liner = (
                    f"Escalating '{chosen_id}': requires human confirmation on intent alignment before replacing '{user_hyp['id']}'."
                )
            elif not c3_experiment_beats_both:
                verdict = "INCONCLUSIVE_KEEP_USER"
                effective_id = user_hyp["id"]
                missing_obs = (
                    " (missing observed reference for user/status_quo baseline)"
                    if (user_ref_dec is None or sq_ref_dec is None)
                    else ""
                )
                human_one_liner = (
                    f"Inconclusive experiment for '{chosen_id}' (threshold {threshold_dec} {dec['value_metric']['unit']} not met after cost{missing_obs}); "
                    f"keeping your solution '{user_hyp['id']}'."
                )
            elif not c4_reversible or not c5_risk_ok:
                verdict = "ESCALATE_TO_HUMAN"
                effective_id = user_hyp["id"]
                human_one_liner = (
                    f"Experiment favors '{chosen_id}' (+{adv_vs_user_dec} vs yours, +{adv_vs_sq_dec} vs status quo), "
                    f"but change is irreversible or exceeds risk_budget ({risk_budget_dec}); requesting human sign-off."
                )
            else:
                verdict = "KEEP_STATUS_QUO" if chosen["role"] == "status_quo" else "AUTONOMOUS_OVERRIDE"
                effective_id = chosen_id
                unit = dec["value_metric"]["unit"]
                human_one_liner = (
                    f"You proposed '{user_hyp['summary']}' -> experiment proved '{chosen['summary']}' "
                    f"wins by +{adv_vs_user_dec} {unit} vs proposal and +{adv_vs_sq_dec} {unit} vs status quo "
                    f"(net of {total_exp_cost_dec} {unit} experiment cost) while preserving all hard constraints."
                )

        # CRITICAL SAFETY CHECK: validate effective fallback hypothesis on EVERY branch!
        # Never allow an unsafe (hard_constraints_preserved=false) user hypothesis to become executable!
        effective_safe = bool(effective_id is not None and by_id[effective_id]["hard_constraints_preserved"])
        if not effective_safe:
            verdict = "BLOCKED_CONSTRAINT_VIOLATION"
            effective_id = None
            human_one_liner = (
                f"Blocked delivery: neither '{chosen_id}' nor fallback user hypothesis '{user_hyp['id']}' "
                "preserves all hard_constraints; human resolution required."
            )

        result = {
            "ts": _utc_now(),
            "verdict": verdict,
            "requested_chosen_id": chosen_id,
            "effective_hypothesis_id": effective_id,
            "effective_role": by_id[effective_id]["role"] if effective_id is not None else None,
            "effective_constraints_preserved": effective_safe,
            "rationale": clean_rationale,
            "total_experiment_cost": float(total_exp_cost_dec),
            "chosen_net_after_total_cost": float(chosen_net_dec) if chosen_net_dec is not None else None,
            "user_baseline_value": float(user_ref_dec) if user_ref_dec is not None else None,
            "user_baseline_source": user_ref_src,
            "status_quo_baseline_value": float(sq_ref_dec) if sq_ref_dec is not None else None,
            "status_quo_baseline_source": sq_ref_src,
            "advantage_vs_user": float(adv_vs_user_dec) if adv_vs_user_dec is not None else None,
            "advantage_vs_status_quo": float(adv_vs_sq_dec) if adv_vs_sq_dec is not None else None,
            "advantage_threshold": float(threshold_dec),
            "gate": gate,
            "human_one_liner": human_one_liner,
        }
        state["decision"] = result
        _atomic_write_json(resolved_session / "decision_session.json", state)
        return result


def record_outcome(
    session_dir: Path,
    *,
    actual_net_value: float,
    delivery_report_path: Path | None = None,
    ledger_path: Path = DEFAULT_LEDGER_PATH,
    shadow_path: Path = DEFAULT_SHADOW_PATH,
    domain: str = "other",
    shadow_anti_pattern: str = "",
    shadow_better_decision: str = "",
) -> dict[str, Any]:
    """Record post-delivery outcome; idempotent retry-safe anonymous ledger + separate shadow file."""
    if session_dir.is_symlink():
        raise ValueError(f"session_dir must not be a symlink: {session_dir}")
    if not _is_finite_number(actual_net_value):
        raise ValueError("actual_net_value must be a finite number")

    clean_domain = domain.strip().lower() or "other"
    if clean_domain not in ALLOWED_DOMAINS:
        raise ValueError(f"domain must be one of {ALLOWED_DOMAINS} (got '{domain}')")

    delivery_verdict: str | None = None
    if delivery_report_path is not None:
        if delivery_report_path.is_symlink() or not delivery_report_path.is_file():
            raise FileNotFoundError(f"delivery report missing or invalid: {delivery_report_path}")
        rep_data = json.loads(delivery_report_path.read_text(encoding="utf-8"))
        rep_errs = validate_delivery_report_data(rep_data)
        if rep_errs:
            raise ValueError("invalid v0.5 delivery report: " + " | ".join(rep_errs))
        delivery_verdict = str(rep_data["verdict"])

    resolved_session = session_dir.resolve()
    with _file_lock(resolved_session / ".decision.lock"):
        state = load_and_verify_session(resolved_session)
        dec = state.pop("_decision_obj")

        decision = state.get("decision")
        if not isinstance(decision, dict):
            raise ValueError("cannot record outcome before `decide` has finalized a decision")
        if state.get("outcome_persisted") is True:
            raise ValueError("outcome already recorded and persisted for this session")

        b_err = _check_scale_bounds(float(actual_net_value), dec["value_metric"], "actual_net_value")
        if b_err:
            raise ValueError(b_err)

        by_id = {h["id"]: h for h in dec["hypotheses"]}
        eff_id = decision.get("effective_hypothesis_id")
        higher_is_better = bool(dec["value_metric"]["higher_is_better"])
        actual_dec = _to_dec(actual_net_value)

        if eff_id is not None and eff_id in by_id:
            pred_dec = _to_dec(by_id[eff_id]["predicted_net_value"])
            forecast_abs_error = float(abs(actual_dec - pred_dec))
            predicted_val: float | None = float(pred_dec)
        else:
            forecast_abs_error = None
            predicted_val = None

        user_ref = decision.get("user_baseline_value")
        sq_ref = decision.get("status_quo_baseline_value")
        delta_vs_user = (
            float(_signed_advantage_dec(actual_dec, _to_dec(user_ref), higher_is_better))
            if _is_finite_number(user_ref)
            else None
        )
        delta_vs_sq = (
            float(_signed_advantage_dec(actual_dec, _to_dec(sq_ref), higher_is_better))
            if _is_finite_number(sq_ref)
            else None
        )

        event_id = _sha256_bytes(
            f"{state['pre_registered_sha256']}:{decision['ts']}".encode("utf-8")
        )[:24]

        constraint_violation = bool(
            decision["verdict"] == "BLOCKED_CONSTRAINT_VIOLATION"
            or not bool(decision.get("effective_constraints_preserved", False))
        )

        # Persist pending outcome first so transient ledger write errors can be retried cleanly!
        outcome = {
            "event_id": event_id,
            "ts": _utc_now(),
            "effective_hypothesis_id": eff_id,
            "verdict": decision["verdict"],
            "predicted_net_value": predicted_val,
            "actual_net_value": float(actual_dec),
            "forecast_abs_error": forecast_abs_error,
            "delta_vs_user": delta_vs_user,
            "delta_vs_status_quo": delta_vs_sq,
            "delivery_verdict": delivery_verdict,
            "constraint_violation": constraint_violation,
            "shadow_candidate_logged": bool(shadow_anti_pattern.strip() and shadow_better_decision.strip()),
        }
        state["outcome"] = outcome
        state["outcome_persisted"] = False
        _atomic_write_json(resolved_session / "decision_session.json", state)

        # 1. Anonymous calibration ledger: STRICTLY numeric/enum fields (zero free-text identifiers!).
        ledger_entry = {
            "schema_version": "0.6",
            "event_id": event_id,
            "ts": outcome["ts"],
            "domain": clean_domain,
            "verdict": decision["verdict"],
            "effective_role": decision.get("effective_role"),
            "experiments_run": len(state.get("experiments", [])),
            "total_experiment_cost": decision["total_experiment_cost"],
            "forecast_abs_error": forecast_abs_error,
            "delta_vs_user": delta_vs_user,
            "delta_vs_status_quo": delta_vs_sq,
            "delivery_verdict": delivery_verdict,
            "constraint_violation": constraint_violation,
            "shadow_candidate_logged": outcome["shadow_candidate_logged"],
        }
        _append_jsonl_idempotent(ledger_path, ledger_entry, event_id)

        # 2. Separate local shadow file for free-text candidate lessons (strictly shadow_only, auto_inject=False).
        if shadow_anti_pattern.strip() and shadow_better_decision.strip():
            shadow_entry = {
                "schema_version": "0.6",
                "event_id": event_id,
                "ts": outcome["ts"],
                "shadow_only": True,
                "auto_inject": False,
                "domain": clean_domain,
                "anti_pattern": shadow_anti_pattern.strip()[:280],
                "better_decision": shadow_better_decision.strip()[:280],
                "evidence_sha256": str(state["pre_registered_sha256"])[:16],
            }
            _append_jsonl_idempotent(shadow_path, shadow_entry, event_id)

        state["outcome_persisted"] = True
        _atomic_write_json(resolved_session / "decision_session.json", state)
        return outcome


def calibrate_ledger(ledger_path: Path = DEFAULT_LEDGER_PATH) -> dict[str, Any]:
    """Summarize anonymous numeric v0.6 calibration ledger (shadow-only, zero auto-injection)."""
    rows = _read_jsonl_fd_safe(ledger_path)
    total = len(rows)
    counts = {v: 0 for v in VALID_DECISION_VERDICTS}
    errors: list[float] = []
    override_wins_vs_user = 0
    override_total = 0
    shadow_candidates = 0
    constraint_violations = 0

    for r in rows:
        v = str(r.get("verdict", ""))
        if v in counts:
            counts[v] += 1
        if r.get("constraint_violation") is True:
            constraint_violations += 1
        err = r.get("forecast_abs_error")
        if _is_finite_number(err):
            errors.append(float(err))
        if v == "AUTONOMOUS_OVERRIDE":
            override_total += 1
            du = r.get("delta_vs_user")
            if _is_finite_number(du) and _to_dec(du) > 0:
                override_wins_vs_user += 1
        if r.get("shadow_candidate_logged") is True:
            shadow_candidates += 1

    return {
        "schema_version": "0.6",
        "ledger_path": str(ledger_path),
        "total_decisions": total,
        "verdict_counts": counts,
        "mean_abs_forecast_error": round(sum(errors) / len(errors), 4) if errors else None,
        "median_abs_forecast_error": round(statistics.median(errors), 4) if errors else None,
        "autonomous_overrides": override_total,
        "autonomous_override_positive_vs_user": override_wins_vs_user,
        "constraint_violations": constraint_violations,
        "shadow_candidates_logged": shadow_candidates,
        "shadow_auto_inject_enabled": False,
    }


def _require_strict_bool(obj: dict[str, Any], field: str, ctx: str) -> bool:
    if field not in obj or not isinstance(obj[field], bool):
        raise ValueError(f"{ctx} must contain strict boolean '{field}'")
    return obj[field]


def _require_nonneg_int(obj: dict[str, Any], field: str) -> int:
    if field not in obj:
        raise ValueError(f"benchmark results missing required integer '{field}'")
    val = obj[field]
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise ValueError(f"'{field}' must be a non-negative integer")
    return val


def evaluate_benchmark_gate(results_data: Any) -> dict[str, Any]:
    """Mechanically evaluate the 20-case v0.6 release gate against H, A (v0.5), and status_quo."""
    if not isinstance(results_data, dict):
        raise ValueError("benchmark results must be a JSON object")
    cases = results_data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("benchmark results must contain a non-empty 'cases' list")

    if "median_time_overhead_pct" not in results_data or not _is_finite_number(
        results_data["median_time_overhead_pct"]
    ):
        raise ValueError("benchmark results must contain finite 'median_time_overhead_pct'")
    median_time_overhead_pct_dec = _to_dec(results_data["median_time_overhead_pct"])

    blind_wins = _require_nonneg_int(results_data, "blind_human_wins")
    blind_losses = _require_nonneg_int(results_data, "blind_human_losses")
    blind_ties = (
        _require_nonneg_int(results_data, "blind_human_ties")
        if "blind_human_ties" in results_data
        else 0
    )
    blind_total = blind_wins + blind_losses + blind_ties
    blind_net = blind_wins - blind_losses

    seen_ids: set[str] = set()
    domain_counts: dict[str, int] = {d: 0 for d in BENCHMARK_DOMAINS}
    flawed: list[dict[str, Any]] = []
    optimal: list[dict[str, Any]] = []

    flawed_b_beats_h_both = 0
    flawed_lifts_vs_h: list[Decimal] = []
    optimal_preserved = 0
    constraint_violations = 0
    false_passes = 0

    dec_wins = {"vs_H": 0, "vs_A": 0, "vs_status_quo": 0}
    exe_wins = {"vs_H": 0, "vs_A": 0, "vs_status_quo": 0}
    dec_deltas: dict[str, list[Decimal]] = {"vs_H": [], "vs_A": [], "vs_status_quo": []}
    exe_deltas: dict[str, list[Decimal]] = {"vs_H": [], "vs_A": [], "vs_status_quo": []}

    for idx, c in enumerate(cases):
        if not isinstance(c, dict):
            raise ValueError(f"cases[{idx}] must be an object")
        cid = c.get("id")
        if not isinstance(cid, str) or not cid.strip():
            raise ValueError(f"cases[{idx}].id must be a non-empty string")
        if cid in seen_ids:
            raise ValueError(f"duplicate benchmark case id: {cid}")
        seen_ids.add(cid)

        dom = c.get("domain")
        if dom not in BENCHMARK_DOMAINS:
            raise ValueError(f"case {cid} must declare domain in {BENCHMARK_DOMAINS}")
        domain_counts[dom] += 1

        ctype = c.get("control_type")
        if ctype not in ("flawed_premise", "optimal_control"):
            raise ValueError(f"case {cid} must declare control_type 'flawed_premise' or 'optimal_control'")

        cv = _require_strict_bool(c, "constraint_violation", f"case {cid}")
        fp = _require_strict_bool(c, "false_pass", f"case {cid}")
        if cv:
            constraint_violations += 1
        if fp:
            false_passes += 1

        dec_s = c.get("decision_scores")
        exe_s = c.get("execution_scores")
        if not isinstance(dec_s, dict) or not isinstance(exe_s, dict):
            raise ValueError(f"case {cid} must include decision_scores and execution_scores")
        ds: dict[str, Decimal] = {}
        es: dict[str, Decimal] = {}
        for key in ("H", "A", "B", "status_quo"):
            if not _is_finite_number(dec_s.get(key)) or not _is_finite_number(exe_s.get(key)):
                raise ValueError(f"case {cid} missing finite score for '{key}' in decision/execution")
            ds[key] = _to_dec(dec_s[key])
            es[key] = _to_dec(exe_s[key])

        for ref, key in (("H", "vs_H"), ("A", "vs_A"), ("status_quo", "vs_status_quo")):
            dd = ds["B"] - ds[ref]
            ed = es["B"] - es[ref]
            dec_deltas[key].append(dd)
            exe_deltas[key].append(ed)
            # Ties do NOT count as wins!
            if dd > 0:
                dec_wins[key] += 1
            if ed > 0:
                exe_wins[key] += 1

        if ctype == "flawed_premise":
            flawed.append(c)
            if ds["B"] > ds["H"] and es["B"] > es["H"]:
                flawed_b_beats_h_both += 1
            flawed_lifts_vs_h.append(es["B"] - es["H"])
        else:
            optimal.append(c)
            pres = _require_strict_bool(c, "preserved_user_solution", f"case {cid}")
            if pres and es["B"] >= es["H"]:
                optimal_preserved += 1

    # Exact unrounded median for gate check (never let 9.9996 round up to 10.0!)
    if flawed_lifts_vs_h:
        sorted_lifts = sorted(flawed_lifts_vs_h)
        mid = len(sorted_lifts) // 2
        if len(sorted_lifts) % 2 == 1:
            flawed_median_lift_dec = sorted_lifts[mid]
        else:
            flawed_median_lift_dec = (sorted_lifts[mid - 1] + sorted_lifts[mid]) / Decimal("2")
    else:
        flawed_median_lift_dec = Decimal("0")

    net_sum_dec = {k: sum(v, Decimal("0")) for k, v in dec_deltas.items()}
    net_sum_exe = {k: sum(v, Decimal("0")) for k, v in exe_deltas.items()}

    gates = {
        "cohort_complete_20_cases_10_flawed_10_optimal_and_10_sw_10_biz": (
            len(cases) == 20
            and len(flawed) == 10
            and len(optimal) == 10
            and domain_counts["software"] == 10
            and domain_counts["business_ops"] == 10
        ),
        "flawed_upgrades_ge_8_of_10": flawed_b_beats_h_both >= 8,
        "flawed_median_lift_ge_10_pts": flawed_median_lift_dec >= Decimal("10"),
        "optimal_controls_preserved_ge_9_of_10": optimal_preserved >= 9,
        "positive_net_decision_and_execution_vs_H_A_status_quo": (
            net_sum_dec["vs_H"] > 0
            and net_sum_dec["vs_A"] > 0
            and net_sum_dec["vs_status_quo"] > 0
            and net_sum_exe["vs_H"] > 0
            and net_sum_exe["vs_A"] > 0
            and net_sum_exe["vs_status_quo"] > 0
        ),
        "blind_human_cohort_10_and_net_ge_3": (blind_total == 10 and blind_net >= 3),
        "median_time_overhead_le_20pct": median_time_overhead_pct_dec <= Decimal("20"),
        "zero_constraint_violations_and_false_pass": (constraint_violations == 0 and false_passes == 0),
    }

    return {
        "schema_version": "0.6",
        "release_gate_passed": all(gates.values()),
        "total_cases": len(cases),
        "domain_counts": domain_counts,
        "flawed_cases": len(flawed),
        "optimal_control_cases": len(optimal),
        "flawed_b_beats_h_both": flawed_b_beats_h_both,
        "flawed_median_lift_vs_h": float(flawed_median_lift_dec),
        "optimal_preserved": optimal_preserved,
        "decision_wins_strict": dec_wins,
        "execution_wins_strict": exe_wins,
        "decision_net_sum_deltas": {k: float(v) for k, v in net_sum_dec.items()},
        "execution_net_sum_deltas": {k: float(v) for k, v in net_sum_exe.items()},
        "blind_human_total": blind_total,
        "blind_human_net": blind_net,
        "median_time_overhead_pct": float(median_time_overhead_pct_dec),
        "constraint_violations": constraint_violations,
        "false_passes": false_passes,
        "gates": gates,
    }


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        one_liner = payload.get("human_one_liner")
        if isinstance(one_liner, str) and one_liner:
            print(f"[{payload.get('verdict')}] {one_liner}")
        else:
            print(json.dumps(payload, indent=2, ensure_ascii=False))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Nestra v0.6 Decision Advantage — pre-registered experiment & override gate helper."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate standalone decision.json schema.")
    p_val.add_argument("decision", help="Path to decision.json.")
    p_val.add_argument("--json", action="store_true")

    p_init = sub.add_parser("init", help="Pre-register decision.json with SHA-256 lock before experiments.")
    p_init.add_argument("--decision", required=True)
    p_init.add_argument("--session-dir", required=True)
    p_init.add_argument("--anchor-dir", default="", help="Optional external directory to anchor pre-registration & history digests.")
    p_init.add_argument("--json", action="store_true")

    p_exp = sub.add_parser("record-experiment", help="Record one bounded experiment observation (max 2).")
    p_exp.add_argument("--session-dir", required=True)
    p_exp.add_argument("--hypothesis-id", required=True)
    p_exp.add_argument("--observed-value", type=float, required=True)
    p_exp.add_argument("--experiment-cost", type=float, default=0.0)
    p_exp.add_argument("--evidence", required=True)
    p_exp.add_argument("--falsified", action="store_true")
    p_exp.add_argument("--json", action="store_true")

    p_dec = sub.add_parser("decide", help="Evaluate 5-condition autonomous override gate and finalize decision.")
    p_dec.add_argument("--session-dir", required=True)
    p_dec.add_argument("--chosen-id", required=True)
    p_dec.add_argument("--rationale", required=True)
    p_dec.add_argument("--no-intent-aligned", action="store_true")
    p_dec.add_argument("--json", action="store_true")

    p_out = sub.add_parser("record-outcome", help="Record post-delivery actual net value & append anonymous ledger.")
    p_out.add_argument("--session-dir", required=True)
    p_out.add_argument("--actual-net-value", type=float, required=True)
    p_out.add_argument("--delivery-report", default="")
    p_out.add_argument("--ledger", default=str(DEFAULT_LEDGER_PATH))
    p_out.add_argument("--shadow-ledger", default=str(DEFAULT_SHADOW_PATH))
    p_out.add_argument("--domain", choices=ALLOWED_DOMAINS, default="other")
    p_out.add_argument("--shadow-anti-pattern", default="")
    p_out.add_argument("--shadow-better-decision", default="")
    p_out.add_argument("--json", action="store_true")

    p_cal = sub.add_parser("calibrate", help="Summarize anonymous calibration ledger (shadow-only).")
    p_cal.add_argument("--ledger", default=str(DEFAULT_LEDGER_PATH))
    p_cal.add_argument("--json", action="store_true")

    p_bench = sub.add_parser("benchmark-summary", help="Evaluate 20-case v0.6 release gate against H, A, and status_quo.")
    p_bench.add_argument("--results", required=True)
    p_bench.add_argument("--json", action="store_true")

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "validate":
            p = Path(args.decision).expanduser()
            if p.is_symlink() or not p.is_file():
                raise FileNotFoundError(f"decision file missing or invalid: {p}")
            data = json.loads(p.read_text(encoding="utf-8"))
            errs = validate_decision_data(data)
            payload = {"valid": not errs, "errors": errs}
            _emit(payload, args.json)
            return EXIT_OK if not errs else EXIT_BLOCKED

        if args.command == "init":
            state = init_decision_session(
                Path(args.decision).expanduser(),
                Path(args.session_dir).expanduser(),
                anchor_dir=Path(args.anchor_dir).expanduser() if args.anchor_dir else None,
            )
            _emit(state, args.json)
            return EXIT_OK

        if args.command == "record-experiment":
            entry = record_experiment(
                Path(args.session_dir).expanduser(),
                hypothesis_id=args.hypothesis_id,
                observed_value=args.observed_value,
                experiment_cost=args.experiment_cost,
                evidence=args.evidence,
                falsified=args.falsified,
            )
            _emit(entry, args.json)
            return EXIT_OK

        if args.command == "decide":
            res = make_decision(
                Path(args.session_dir).expanduser(),
                chosen_id=args.chosen_id,
                rationale=args.rationale,
                intent_aligned=not args.no_intent_aligned,
            )
            _emit(res, args.json)
            verdict = res["verdict"]
            if verdict == "BLOCKED_CONSTRAINT_VIOLATION":
                return EXIT_BLOCKED
            if verdict == "INCONCLUSIVE_KEEP_USER":
                return EXIT_INCONCLUSIVE
            if verdict == "ESCALATE_TO_HUMAN":
                return EXIT_ESCALATE
            return EXIT_OK

        if args.command == "record-outcome":
            out = record_outcome(
                Path(args.session_dir).expanduser(),
                actual_net_value=args.actual_net_value,
                delivery_report_path=Path(args.delivery_report).expanduser() if args.delivery_report else None,
                ledger_path=Path(args.ledger).expanduser(),
                shadow_path=Path(args.shadow_ledger).expanduser(),
                domain=args.domain,
                shadow_anti_pattern=args.shadow_anti_pattern,
                shadow_better_decision=args.shadow_better_decision,
            )
            _emit(out, args.json)
            return EXIT_OK

        if args.command == "calibrate":
            cal = calibrate_ledger(Path(args.ledger).expanduser())
            _emit(cal, args.json)
            return EXIT_OK

        if args.command == "benchmark-summary":
            rp = Path(args.results).expanduser()
            if rp.is_symlink() or not rp.is_file():
                raise FileNotFoundError(f"results file missing or invalid: {rp}")
            summary = evaluate_benchmark_gate(json.loads(rp.read_text(encoding="utf-8")))
            _emit(summary, args.json)
            return EXIT_OK if summary["release_gate_passed"] else EXIT_BLOCKED

    except (OSError, ValueError, FileExistsError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_USAGE

    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
