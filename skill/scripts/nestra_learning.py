#!/usr/bin/env python3
"""Nestra 0.31 physical device evidence provenance binding and gated policy learning.

Pure Python standard-library module integrating:
1. Physical device evidence import via ``nestra_app_perf`` with strict provenance
   binding to candidate/baseline commit HEADs, frozen hardware/OS/Release/network/
   dataset/warmup controls, and ``pipeline.json`` immutability.
2. Read-only, zero-side-effect ``device_verified(state, head, scenario) -> bool``.
3. Completed pipeline outcome feedback recording (honest incomplete usage, zero
   false successes, autonomy metrics, strict real-vs-synthetic separation, and
   never auto-adding missions or auto-editing policies).
4. Policy promotion gates via ``nestra_efficiency`` (>=300 disjoint blind balanced
   PL/EN 5-category matched pairs, AB/BA order, measured provenance, one-shot
   holdout receipt, 95% CIs, guardrails, optional reliability >=80% and physical
   device prerequisites, versioned rollback chain, ``auto_deploy=False``).

Zero third-party dependencies (Python 3.9+ stdlib).
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

import nestra_app_perf as app_perf
import nestra_efficiency as eff

SCHEMA_VERSION = "0.31"
MIN_RELIABILITY_PAIR_RATE = 0.80
DEVICE_EVIDENCE_FILENAME = "device_evidence.jsonl"
DEVICE_EVIDENCE_LOCK = ".device_evidence.lock"
LEARNING_OUTCOMES_FILENAME = "outcomes.jsonl"
LEARNING_PROPOSALS_FILENAME = "proposals.jsonl"
LEARNING_RELIABILITY_FILENAME = "reliability.json"
LEARNING_POLICIES_FILENAME = "policies.json"
LEARNING_LOCK = ".learning.lock"
LEARNING_REF_FILENAME = "learning_ref.json"

_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$|^[0-9a-fA-F]{64}$")
_TERMINAL_PIPELINE_STATUSES = frozenset({"completed", "blocked", "interrupted", "expired"})
_MEASURED_PROVENANCES = frozenset({"measured"})
_NON_MEASURED_PROVENANCES = frozenset({"synthetic", "simulated", "mock", "fabricated", "unknown"})
_REQUIRED_CONTROL_FIELDS = ("source", "device", "os_version", "build_config", "network_profile", "dataset_id", "dataset_split")
_HEAD_KEYS = ("head", "commit", "git_head", "sha", "commit_sha")


# ---------------------------------------------------------------------------
# Shared low-level helpers (strictly stdlib, symlink-safe, read/write split)
# ---------------------------------------------------------------------------

def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(_canonical_json(obj).encode("utf-8")).hexdigest()


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _is_nonneg_int(val: Any) -> bool:
    return type(val) is int and 0 <= val < 10**15


def _is_nonneg_num(val: Any) -> bool:
    return type(val) in (int, float) and math.isfinite(val) and 0.0 <= float(val) < 1e15


def _normalize_sha(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not _SHA_RE.fullmatch(text):
        return None
    return text.lower()


def _is_regular_non_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode)


def _is_dir_non_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode)


def _require_dir_non_symlink(path: Path, label: str = "directory") -> Path:
    if path.is_symlink():
        raise ValueError(f"symlink_forbidden:{label}:{path}")
    if not _is_dir_non_symlink(path):
        raise ValueError(f"missing_directory:{label}:{path}")
    return path


def _require_regular_non_symlink(path: Path, label: str = "file") -> Path:
    if path.is_symlink():
        raise ValueError(f"symlink_forbidden:{label}:{path}")
    if not _is_regular_non_symlink(path):
        raise ValueError(f"missing_file:{label}:{path}")
    return path


def _atomic_write_json(path: Path, payload: Any) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError(f"symlink_forbidden:{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        os.chmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _append_jsonl_record(path: Path, record: Mapping[str, Any]) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError(f"symlink_forbidden:{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
        fd = os.open(path.name, flags, 0o600, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"not_regular_file:{path}")
        line = _canonical_json(record) + "\n"
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _read_jsonl_readonly(path: Path) -> tuple[list[dict[str, Any]], bool]:
    """Read a JSONL ledger without side effects. Returns ``(entries, corrupted)``."""
    if not _is_regular_non_symlink(path):
        return [], False
    entries: list[dict[str, Any]] = []
    corrupted = False
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return [], True
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            corrupted = True
            break
        if not isinstance(item, dict):
            corrupted = True
            break
        entries.append(item)
    return entries, corrupted


@contextlib.contextmanager
def _write_lock(directory: Path, lock_name: str) -> Iterator[None]:
    if directory.is_symlink():
        raise ValueError(f"symlink_forbidden:{directory}")
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / lock_name
    if lock_path.is_symlink():
        raise ValueError(f"symlink_forbidden:{lock_path}")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_pipeline_approval_readonly(state: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Read ``state/pipeline.json`` and its raw SHA-256 without side effects."""
    if not _is_dir_non_symlink(state):
        return None, None
    pjson = state / "pipeline.json"
    if not _is_regular_non_symlink(pjson):
        return None, None
    try:
        sha = _file_sha256(pjson)
        data = json.loads(pjson.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    return data, sha


def _extract_current_pipeline_head_readonly(state: Path, approval: Mapping[str, Any] | None) -> str | None:
    """Best-effort read-only extraction of latest candidate HEAD from pipeline ledger/approval."""
    head: str | None = None
    if isinstance(approval, Mapping):
        for key in ("candidate_head", "head", "candidate_sha", "commit_sha"):
            cand = _normalize_sha(approval.get(key))
            if cand is not None:
                head = cand
                break
    pjsonl = state / "pipeline.jsonl"
    entries, _ = _read_jsonl_readonly(pjsonl)
    for entry in entries:
        for key in ("candidate", "candidate_head", "candidate_sha", "head", "commit_sha", "commit"):
            cand = _normalize_sha(entry.get(key))
            if cand is not None:
                head = cand
        snap = entry.get("snapshot")
        if isinstance(snap, Mapping):
            for key in ("candidate_head", "candidate_sha", "head", "commit_sha"):
                cand = _normalize_sha(snap.get(key))
                if cand is not None:
                    head = cand
    return head


def _load_pipeline_module() -> Any:
    import nestra_pipeline as p  # noqa: PLC0415
    return p


# ---------------------------------------------------------------------------
# 1. Physical Device Evidence Import & Strict Provenance Binding
# ---------------------------------------------------------------------------

def _extract_embedded_head(mapping: Mapping[str, Any], side: str | None = None) -> str | None:
    keys: list[str] = []
    if side == "baseline":
        keys.extend(["baseline_head", "baseline_sha", "baseline_commit"])
    elif side == "candidate":
        keys.extend(["candidate_head", "candidate_sha", "candidate_commit"])
    keys.extend(_HEAD_KEYS)
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_warmup(mapping: Mapping[str, Any]) -> str | None:
    for key in ("warmup", "warmup_runs", "warmup_rule", "warmup_policy"):
        val = mapping.get(key)
        if val is not None and str(val).strip() != "":
            return str(val).strip()
    return None


def _audit_raw_provenance(
    raw_text: str,
    scenario_name: str,
    pairs: Sequence[Mapping[str, Any]],
    *,
    baseline_head: str,
    candidate_head: str,
    expected_controls: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Audit raw input records + normalized pairs for strict HEAD & frozen control binding."""
    errors: list[str] = []
    raw_records, top_defaults = app_perf._parse_input_text(raw_text)

    # Also capture top-level metadata from JSON doc if present
    top_meta: dict[str, Any] = {}
    try:
        parsed_doc = json.loads(raw_text.strip())
    except json.JSONDecodeError:
        parsed_doc = None
    if isinstance(parsed_doc, dict):
        if isinstance(parsed_doc.get("metadata"), dict):
            top_meta.update(parsed_doc["metadata"])
        for k, v in parsed_doc.items():
            if k not in ("pairs", "observations", "metadata") and v is not None:
                top_meta[k] = v

    embedded_base_heads: set[str] = set()
    embedded_cand_heads: set[str] = set()
    warmups: set[str] = set()

    top_base_h = _extract_embedded_head(top_meta, "baseline")
    if top_base_h is not None:
        embedded_base_heads.add(top_base_h.lower())
    top_cand_h = _extract_embedded_head(top_meta, "candidate")
    if top_cand_h is not None:
        embedded_cand_heads.add(top_cand_h.lower())
    top_warmup = _extract_warmup(top_meta)
    if top_warmup is not None:
        warmups.add(top_warmup)

    for rec in raw_records:
        rec_scen = str(rec.get("scenario") or top_defaults.get("scenario") or "").strip()
        if rec_scen != scenario_name:
            continue
        rw = _extract_warmup(rec)
        if rw is not None:
            warmups.add(rw)
        if "baseline" in rec and "candidate" in rec:
            b_rec = rec["baseline"] if isinstance(rec["baseline"], Mapping) else {}
            c_rec = rec["candidate"] if isinstance(rec["candidate"], Mapping) else {}
            bh = _extract_embedded_head(b_rec, "baseline") or _extract_embedded_head(rec, "baseline")
            ch = _extract_embedded_head(c_rec, "candidate") or _extract_embedded_head(rec, "candidate")
            if bh is not None:
                embedded_base_heads.add(bh.lower())
            if ch is not None:
                embedded_cand_heads.add(ch.lower())
            for side_rec in (b_rec, c_rec):
                sw = _extract_warmup(side_rec)
                if sw is not None:
                    warmups.add(sw)
        elif "variant" in rec:
            var = str(rec.get("variant") or "").strip().lower()
            if var == "baseline":
                bh = _extract_embedded_head(rec, "baseline")
                if bh is not None:
                    embedded_base_heads.add(bh.lower())
            elif var == "candidate":
                ch = _extract_embedded_head(rec, "candidate")
                if ch is not None:
                    embedded_cand_heads.add(ch.lower())

    if len(embedded_base_heads) > 1:
        errors.append("mixed_embedded_baseline_heads")
    elif embedded_base_heads and next(iter(embedded_base_heads)) != baseline_head:
        errors.append("embedded_baseline_head_mismatch")

    if len(embedded_cand_heads) > 1:
        errors.append("mixed_embedded_candidate_heads")
    elif embedded_cand_heads and next(iter(embedded_cand_heads)) != candidate_head:
        errors.append("embedded_candidate_head_mismatch")

    if len(warmups) > 1:
        errors.append("mixed_warmup_controls")
    observed_warmup = next(iter(warmups)) if len(warmups) == 1 else None
    exp_warmup = expected_controls.get("warmup")
    if exp_warmup is not None:
        if observed_warmup is None:
            errors.append("missing_expected_warmup_control")
        elif observed_warmup != str(exp_warmup).strip():
            errors.append(f"warmup_control_mismatch:{observed_warmup}!={exp_warmup}")

    # Audit per-pair and scenario-wide frozen controls on normalized observations
    control_sets: dict[str, set[str]] = {field: set() for field in _REQUIRED_CONTROL_FIELDS}
    missing_control_fields: set[str] = set()
    pair_control_mismatches = 0

    for pair in pairs:
        b = pair["baseline"]
        c = pair["candidate"]
        pair_mismatch = False
        for field in _REQUIRED_CONTROL_FIELDS:
            bv = b.get(field)
            cv = c.get(field)
            if not bv or not cv:
                missing_control_fields.add(field)
            if bv:
                norm_bv = bv.lower() if field in ("build_config", "dataset_split") else bv
                control_sets[field].add(norm_bv)
            if cv:
                norm_cv = cv.lower() if field in ("build_config", "dataset_split") else cv
                control_sets[field].add(norm_cv)
            if bv and cv:
                nb = bv.lower() if field in ("build_config", "dataset_split") else bv
                nc = cv.lower() if field in ("build_config", "dataset_split") else cv
                if nb != nc:
                    pair_mismatch = True
        if pair_mismatch:
            pair_control_mismatches += 1

    if not pairs:
        errors.append("no_paired_observations")
    if pair_control_mismatches > 0:
        errors.append(f"mismatched_pair_controls:{pair_control_mismatches}")

    frozen_controls: dict[str, Any] = {"warmup": observed_warmup}
    for field in _REQUIRED_CONTROL_FIELDS:
        vals = sorted(control_sets[field])
        if field in missing_control_fields or not vals:
            errors.append(f"missing_control:{field}")
            frozen_controls[field] = None
        elif len(vals) > 1:
            errors.append(f"mixed_control:{field}:{','.join(vals)}")
            frozen_controls[field] = vals
        else:
            frozen_controls[field] = vals[0]

    if frozen_controls.get("source") != "physical_device":
        errors.append(f"non_physical_source:{frozen_controls.get('source')}")
    if str(frozen_controls.get("build_config") or "").lower() != "release":
        errors.append(f"non_release_build_config:{frozen_controls.get('build_config')}")
    if str(frozen_controls.get("dataset_split") or "").lower() not in ("holdout", "separate"):
        errors.append(f"non_separate_dataset_split:{frozen_controls.get('dataset_split')}")

    # Normalize canonical display for build_config if exact "release"
    if frozen_controls.get("build_config") == "release":
        frozen_controls["build_config"] = "Release"

    # Check caller-specified expected controls
    for field in ("device", "os_version", "network_profile", "dataset_id", "build_config", "dataset_split"):
        exp = expected_controls.get(field)
        if exp is None or str(exp).strip() == "":
            continue
        exp_str = str(exp).strip()
        obs = frozen_controls.get(field)
        if not isinstance(obs, str):
            errors.append(f"expected_control_unmet:{field}")
        else:
            cmp_obs = obs.lower() if field in ("build_config", "dataset_split") else obs
            cmp_exp = exp_str.lower() if field in ("build_config", "dataset_split") else exp_str
            if cmp_obs != cmp_exp:
                errors.append(f"control_mismatch:{field}:{obs}!={exp_str}")

    return frozen_controls, sorted(set(errors))


def _device_evidence_digest(record: Mapping[str, Any]) -> str:
    payload = {k: v for k, v in record.items() if k != "evidence_sha256"}
    return _canonical_sha256(payload)


def import_device_evidence(
    state: Path,
    input_path: Path,
    *,
    candidate_head: str,
    baseline_head: str,
    scenario: str | None = None,
    expected_device: str | None = None,
    expected_os_version: str | None = None,
    expected_network_profile: str | None = None,
    expected_dataset_id: str | None = None,
    expected_warmup: str | int | None = None,
    min_pairs: int = app_perf.MIN_ACCEPTANCE_PAIRS,
    max_regression_pct: float = app_perf.DEFAULT_MAX_REGRESSION_PCT,
    target_ms: float | None = None,
    bootstrap_iters: int = app_perf.DEFAULT_BOOTSTRAP_ITERS,
    seed: int = app_perf.DEFAULT_BOOTSTRAP_SEED,
    require_all_guards: bool = False,
    require_release_targets: bool = False,
    provenance_controls: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Import paired physical-device evidence via ``nestra_app_perf`` and bind provenance to ``state``.

    Appends tamper-evident records to ``state/device_evidence.jsonl`` bound to
    ``candidate_head``, ``baseline_head``, frozen controls, ``input_sha256``, and
    ``pipeline.json`` SHA-256. Never fabricates or drops failures.
    """
    state_dir = _require_dir_non_symlink(Path(state), "pipeline_state")
    pjson = _require_regular_non_symlink(state_dir / "pipeline.json", "pipeline.json")
    approval_data = json.loads(pjson.read_text(encoding="utf-8"))
    if not isinstance(approval_data, dict):
        raise ValueError("invalid_pipeline_approval:expected_object")
    pipeline_json_sha256 = _file_sha256(pjson)
    pipeline_id = str(approval_data.get("pipeline_id") or state_dir.name).strip()

    inp = _require_regular_non_symlink(Path(input_path), "device_observations")
    input_sha256 = _file_sha256(inp)
    raw_text = inp.read_text(encoding="utf-8")

    norm_cand = _normalize_sha(candidate_head)
    norm_base = _normalize_sha(baseline_head)
    if norm_cand is None:
        raise ValueError("invalid_candidate_head:expected_40_or_64_hex_sha")
    if norm_base is None:
        raise ValueError("invalid_baseline_head:expected_40_or_64_hex_sha")
    if norm_cand == norm_base:
        raise ValueError("invalid_heads:candidate_head_equals_baseline_head")

    if "base_sha" in approval_data:
        if (approval_data["base_sha"] != norm_base or
                _extract_current_pipeline_head_readonly(state_dir, approval_data) != norm_cand):
            raise ValueError("device_heads_do_not_match_pipeline")

    expected_controls: dict[str, Any] = dict(provenance_controls or {})
    for k, v in (
        ("device", expected_device),
        ("os_version", expected_os_version),
        ("network_profile", expected_network_profile),
        ("dataset_id", expected_dataset_id),
        ("warmup", expected_warmup),
    ):
        if v is not None:
            expected_controls[k] = v

    pairs_by_scenario, unpaired_counts = app_perf.load_paired_records(raw_text)
    report = app_perf.compare_observations(
        pairs_by_scenario,
        unpaired_counts=unpaired_counts,
        scenario_filter=scenario,
        min_pairs=max(app_perf.MIN_ACCEPTANCE_PAIRS, int(min_pairs)),
        max_regression_pct=max_regression_pct,
        target_ms=target_ms,
        bootstrap_iters=bootstrap_iters,
        seed=seed,
        require_all_guards=require_all_guards,
    )

    imported_records: list[dict[str, Any]] = []
    with _write_lock(state_dir, DEVICE_EVIDENCE_LOCK):
        ledger_path = state_dir / DEVICE_EVIDENCE_FILENAME
        existing, corrupted = _read_jsonl_readonly(ledger_path)
        if corrupted:
            raise ValueError("corrupted_device_evidence_ledger")
        seq = len(existing)
        for scen_name, res in sorted(report["scenarios"].items()):
            norm_pairs = [
                app_perf._ensure_normalized_pair(p, scen_name, i)
                for i, p in enumerate(pairs_by_scenario.get(scen_name, []))
            ]
            controls, prov_errors = _audit_raw_provenance(
                raw_text,
                scen_name,
                norm_pairs,
                baseline_head=norm_base,
                candidate_head=norm_cand,
                expected_controls=expected_controls,
            )
            comparator_accepted = (
                res.get("ab_verdict") == "ACCEPT"
                and isinstance(res.get("candidate"), Mapping)
                and res["candidate"].get("verified") is True
            )
            targets_ok = (not require_release_targets) or (res.get("release_targets_met") is True)
            provenance_ok = len(prov_errors) == 0
            verified = bool(comparator_accepted and targets_ok and provenance_ok)

            reasons = list(res.get("reasons") or [])
            for pe in prov_errors:
                if pe not in reasons:
                    reasons.append(pe)
            if require_release_targets and not res.get("release_targets_met"):
                if "release_targets_not_met" not in reasons:
                    reasons.append("release_targets_not_met")

            seq += 1
            record: dict[str, Any] = {
                "seq": seq,
                "ts": _utc_now(),
                "schema_version": SCHEMA_VERSION,
                "pipeline_id": pipeline_id,
                "pipeline_json_sha256": pipeline_json_sha256,
                "scenario": scen_name,
                "baseline_head": norm_base,
                "candidate_head": norm_cand,
                "input_sha256": input_sha256,
                "controls": controls,
                "provenance_ok": provenance_ok,
                "provenance_errors": prov_errors,
                "ab_verdict": res.get("ab_verdict"),
                "release_targets_met": bool(res.get("release_targets_met")),
                "require_release_targets": bool(require_release_targets),
                "pairs": res.get("pairs"),
                "baseline": res.get("baseline"),
                "candidate": res.get("candidate"),
                "comparison": res.get("comparison"),
                "guards": res.get("guards"),
                "reasons": reasons,
                "verified": verified,
            }
            record["evidence_sha256"] = _device_evidence_digest(record)
            _append_jsonl_record(ledger_path, record)
            imported_records.append(record)

    all_verified = bool(imported_records) and all(r["verified"] for r in imported_records)
    return {
        "schema_version": SCHEMA_VERSION,
        "pipeline_id": pipeline_id,
        "pipeline_json_sha256": pipeline_json_sha256,
        "baseline_head": norm_base,
        "candidate_head": norm_cand,
        "input_sha256": input_sha256,
        "all_verified": all_verified,
        "overall_verdict": report["overall_verdict"],
        "records": imported_records,
    }


def read_device_evidence(state: Path) -> tuple[list[dict[str, Any]], bool]:
    """Read and verify tamper-evident device evidence records without side effects.

    Returns ``(records, integrity_ok)``.
    """
    state_dir = Path(state)
    if not _is_dir_non_symlink(state_dir):
        return [], False
    ledger_path = state_dir / DEVICE_EVIDENCE_FILENAME
    if not _is_regular_non_symlink(ledger_path):
        return [], True
    entries, corrupted = _read_jsonl_readonly(ledger_path)
    if corrupted:
        return [], False
    for idx, rec in enumerate(entries, start=1):
        if rec.get("seq") != idx:
            return [], False
        expected_sha = rec.get("evidence_sha256")
        if not isinstance(expected_sha, str) or expected_sha != _device_evidence_digest(rec):
            return [], False
    return entries, True


def _is_record_physically_verified(rec: Mapping[str, Any], current_pipeline_sha: str) -> bool:
    if rec.get("pipeline_json_sha256") != current_pipeline_sha:
        return False
    if rec.get("verified") is not True:
        return False
    if rec.get("provenance_ok") is not True:
        return False
    if rec.get("provenance_errors"):
        return False
    if rec.get("ab_verdict") != "ACCEPT":
        return False
    if rec.get("require_release_targets") is True and rec.get("release_targets_met") is not True:
        return False
    base_h = _normalize_sha(rec.get("baseline_head"))
    cand_h = _normalize_sha(rec.get("candidate_head"))
    if base_h is None or cand_h is None or base_h == cand_h:
        return False
    cand = rec.get("candidate")
    if not isinstance(cand, Mapping) or cand.get("verified") is not True or cand.get("source") != "physical_device":
        return False
    controls = rec.get("controls")
    if not isinstance(controls, Mapping):
        return False
    if controls.get("source") != "physical_device":
        return False
    if str(controls.get("build_config") or "").lower() != "release":
        return False
    if str(controls.get("dataset_split") or "").lower() not in ("holdout", "separate"):
        return False
    for req_field in ("device", "os_version", "network_profile", "dataset_id"):
        v = controls.get(req_field)
        if not isinstance(v, str) or not v.strip():
            return False
    pairs = rec.get("pairs")
    if not isinstance(pairs, Mapping) or not _is_nonneg_int(pairs.get("valid")):
        return False
    if pairs["valid"] < app_perf.MIN_ACCEPTANCE_PAIRS:
        return False
    return True


def device_verified(state: Path, head: str, scenario: str) -> bool:
    """Strictly read-only check: is ``(head, scenario)`` physically verified for ``state``?

    Zero side effects: never creates files, locks, or directories. Fails closed
    (returns ``False``) on missing evidence, tampering, non-physical sources,
    HEAD mismatch, control mismatch, or ``pipeline.json`` drift.
    """
    norm_head = _normalize_sha(head)
    scen = scenario.strip() if isinstance(scenario, str) else ""
    if norm_head is None or not scen:
        return False
    state_dir = Path(state)
    approval, pipeline_sha = _read_pipeline_approval_readonly(state_dir)
    if approval is None or pipeline_sha is None:
        return False
    entries, integrity_ok = read_device_evidence(state_dir)
    if not integrity_ok or not entries:
        return False

    matching = [
        rec for rec in entries
        if rec.get("candidate_head") == norm_head and rec.get("scenario") == scen
    ]
    if not matching:
        return False
    latest = matching[-1]
    if "base_sha" in approval and (latest.get("baseline_head") != approval["base_sha"] or
            _extract_current_pipeline_head_readonly(state_dir, approval) != norm_head):
        return False
    return _is_record_physically_verified(latest, pipeline_sha)


def pipeline_device_verified_extra(state: Path) -> bool | None:
    """Compute optional ``device_verified`` extra for a single pipeline (read-only).

    Returns ``None`` if no device evidence exists and none is declared in ``pipeline.json``.
    Otherwise returns ``True`` only if verified evidence matches the current HEAD and
    ``pipeline.json`` hash; returns ``False`` on drift, tampering, or unverified evidence.
    """
    state_dir = Path(state)
    approval, pipeline_sha = _read_pipeline_approval_readonly(state_dir)
    if approval is None or pipeline_sha is None:
        return None
    ledger_path = state_dir / DEVICE_EVIDENCE_FILENAME
    has_ledger = _is_regular_non_symlink(ledger_path)
    required_scenario = None
    for key in ("required_device_scenario", "device_scenario", "physical_scenario"):
        raw = approval.get(key)
        if isinstance(raw, str) and raw.strip():
            required_scenario = raw.strip()
            break
    if not has_ledger and required_scenario is None:
        return None

    entries, integrity_ok = read_device_evidence(state_dir)
    if not integrity_ok or not entries:
        return False

    current_head = _extract_current_pipeline_head_readonly(state_dir, approval)
    if required_scenario is not None:
        if current_head is not None:
            return device_verified(state_dir, current_head, required_scenario)
        matching = [r for r in entries if r.get("scenario") == required_scenario]
        return bool(matching) and _is_record_physically_verified(matching[-1], pipeline_sha)

    if current_head is not None:
        matching_head = [r for r in entries if r.get("candidate_head") == current_head]
        if not matching_head:
            return False
        # Latest record per scenario for current_head must all be verified
        latest_by_scen: dict[str, Mapping[str, Any]] = {}
        for rec in matching_head:
            scen = str(rec.get("scenario") or "")
            if scen:
                latest_by_scen[scen] = rec
        return bool(latest_by_scen) and all(
            _is_record_physically_verified(rec, pipeline_sha) for rec in latest_by_scen.values()
        )

    latest_by_scen = {}
    for rec in entries:
        scen = str(rec.get("scenario") or "")
        if scen:
            latest_by_scen[scen] = rec
    return bool(latest_by_scen) and all(
        _is_record_physically_verified(rec, pipeline_sha) for rec in latest_by_scen.values()
    )


# ---------------------------------------------------------------------------
# 2. Completed Pipeline Outcome Feedback & Autonomy Accounting
# ---------------------------------------------------------------------------

def _normalize_usage(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    raw_calls = snapshot.get("calls")
    raw_reported = snapshot.get("reported")
    raw_tokens = snapshot.get("tokens")
    raw_elapsed = snapshot.get("elapsed_s")
    raw_wall = snapshot.get("wall_s")

    calls = raw_calls if _is_nonneg_int(raw_calls) else 0
    reported = raw_reported if _is_nonneg_int(raw_reported) else 0
    if reported > calls:
        reported = calls
    tokens_valid = _is_nonneg_int(raw_tokens)
    complete_tokens = calls > 0 and reported == calls and tokens_valid
    tokens: int | None = raw_tokens if complete_tokens else None
    raw_known = snapshot.get("known_tokens")
    if tokens_valid:
        known_tokens = raw_tokens
    elif _is_nonneg_int(raw_known):
        known_tokens = raw_known
    else:
        known_tokens = 0

    return {
        "calls": calls,
        "reported": reported,
        "tokens": tokens,
        "known_tokens": known_tokens,
        "complete_tokens": complete_tokens,
        "elapsed_s": round(float(raw_elapsed), 4) if _is_nonneg_num(raw_elapsed) else 0.0,
        "wall_s": round(float(raw_wall), 4) if _is_nonneg_num(raw_wall) else None,
    }


def _outcome_digest(record: Mapping[str, Any]) -> str:
    payload = {k: v for k, v in record.items() if k != "record_sha256"}
    return _canonical_sha256(payload)


def _link_learning_ref(state_dir: Path, learning_dir: Path) -> None:
    """Best-effort write of read-only pointer ``state/learning_ref.json`` (never touches pipeline.json)."""
    try:
        ref_path = state_dir / LEARNING_REF_FILENAME
        if ref_path.is_symlink():
            return
        _atomic_write_json(ref_path, {
            "schema_version": SCHEMA_VERSION,
            "learning_dir": str(learning_dir.resolve()),
            "updated_at": _utc_now(),
        })
    except OSError:
        pass


def record_pipeline_outcome(
    learning_dir: Path,
    state: Path,
    *,
    snapshot: Mapping[str, Any] | None = None,
    policy_id: str | None = None,
    split: str = "observation",
    task_id: str | None = None,
    language: str | None = None,
    category: str | None = None,
    project: str | None = None,
    execution_order: str | None = None,
    blind_review: bool | None = None,
    guards: Mapping[str, bool] | None = None,
    calls_detail: Sequence[Mapping[str, Any]] | None = None,
    provenance: str = "measured",
    owner_interventions: int = 0,
    unnecessary_interventions: int = 0,
    returned_to_author: bool = False,
    attempts: int = 1,
    candidate_head: str | None = None,
    required_device_scenario: str | None = None,
    pipeline_mod: Any | None = None,
    link_state: bool = True,
) -> dict[str, Any]:
    """Record completed/terminal pipeline outcome into ``learning_dir/outcomes.jsonl``.

    - Never auto-adds new missions to any queue.
    - Never edits any policy or config.
    - Enforces zero false successes (unverified completion or missing required device
      evidence forces ``accepted=False``).
    - Preserves true incomplete usage (``tokens=None`` when telemetry is incomplete).
    - Idempotent by ``(pipeline_id, pipeline_json_sha256, policy_id, split)``.
    """
    state_dir = _require_dir_non_symlink(Path(state), "pipeline_state")
    pjson = _require_regular_non_symlink(state_dir / "pipeline.json", "pipeline.json")
    approval_data = json.loads(pjson.read_text(encoding="utf-8"))
    if not isinstance(approval_data, dict):
        raise ValueError("invalid_pipeline_approval:expected_object")
    pipeline_json_sha256 = _file_sha256(pjson)

    if snapshot is None:
        pmod = pipeline_mod if pipeline_mod is not None else _load_pipeline_module()
        snap = dict(pmod.snapshot(state_dir))
    else:
        snap = dict(snapshot)

    status = str(snap.get("status") or "").strip().lower()
    if status not in _TERMINAL_PIPELINE_STATUSES:
        raise ValueError(f"pipeline_not_terminal:{status}")

    split_norm = str(split or "observation").strip().lower()
    if split_norm not in ("observation", "dev", "holdout"):
        raise ValueError(f"invalid_split:{split_norm}")

    prov_norm = str(provenance or "unknown").strip().lower()
    if not prov_norm:
        prov_norm = "unknown"

    if not _is_nonneg_int(owner_interventions) or not _is_nonneg_int(unnecessary_interventions):
        raise ValueError("invalid_intervention_counts")
    if not _is_nonneg_int(attempts) or attempts < 1:
        raise ValueError("invalid_attempts_count")

    pipeline_id = str(snap.get("pipeline_id") or approval_data.get("pipeline_id") or state_dir.name).strip()
    if not pipeline_id:
        raise ValueError("missing_pipeline_id")

    pol_id = str(policy_id or approval_data.get("policy_id") or "v028-balanced").strip()
    t_id = str(task_id or pipeline_id).strip()
    usage = _normalize_usage(snap)

    verified_flag = snap.get("verified") is True
    dev_ev_info: dict[str, Any] | None = None
    device_ok = True
    if required_device_scenario is not None:
        scen = str(required_device_scenario).strip()
        head = candidate_head or _extract_current_pipeline_head_readonly(state_dir, approval_data)
        dv = bool(head is not None and device_verified(state_dir, head, scen))
        device_ok = dv
        dev_ev_info = {"scenario": scen, "candidate_head": head, "verified": dv}

    guards_clean: dict[str, bool] | None = None
    guard_failed = False
    if guards is not None:
        if not isinstance(guards, Mapping):
            raise ValueError("invalid_guards:expected_mapping")
        guards_clean = {}
        for k, v in guards.items():
            if type(v) is not bool:
                raise ValueError(f"invalid_guard_boolean:{k}")
            guards_clean[str(k)] = v
            if v is False:
                guard_failed = True

    accepted = bool(status == "completed" and verified_flag and device_ok and not guard_failed)
    first_pass = bool(
        accepted
        and owner_interventions == 0
        and not returned_to_author
        and attempts <= 1
    )
    autonomous_success = bool(accepted and owner_interventions == 0)

    order_norm: str | None = None
    if execution_order is not None:
        o = str(execution_order).strip().upper()
        if o not in ("AB", "BA"):
            raise ValueError(f"invalid_execution_order:{execution_order!r}")
        order_norm = o

    if blind_review is not None and type(blind_review) is not bool:
        raise ValueError("invalid_blind_review:expected_boolean")

    lang_norm = str(language).strip().upper() if language else None
    cat_norm = eff._normalize_category(category) if category else None
    proj_norm = str(project).strip() if project else None

    calls_list: list[dict[str, Any]] | None = None
    if calls_detail is not None:
        calls_list = [dict(c) for c in calls_detail if isinstance(c, Mapping)]
    elif usage["calls"] > 0:
        # Synthesize honest summary call entry only when tokens are complete or explicitly None
        if usage["complete_tokens"]:
            calls_list = [{
                "role": "execute",
                "author": "pipeline",
                "tokens": usage["tokens"],
                "cost_usd": None,
                "elapsed_s": usage["elapsed_s"],
                "failure": None if accepted else status,
            }]
        else:
            calls_list = [{
                "role": "execute",
                "author": "pipeline",
                "tokens": None,
                "cost_usd": None,
                "elapsed_s": usage["elapsed_s"],
                "failure": None if accepted else status,
            }]

    ldir = Path(learning_dir)
    dedup_key = f"{pipeline_id}:{pipeline_json_sha256}:{pol_id}:{split_norm}"
    with _write_lock(ldir, LEARNING_LOCK):
        outcomes_path = ldir / LEARNING_OUTCOMES_FILENAME
        existing, corrupted = _read_jsonl_readonly(outcomes_path)
        if corrupted:
            raise ValueError("corrupted_learning_outcomes_ledger")
        for prev in existing:
            if prev.get("dedup_key") == dedup_key:
                if link_state:
                    _link_learning_ref(state_dir, ldir)
                return dict(prev)

        record: dict[str, Any] = {
            "seq": len(existing) + 1,
            "ts": _utc_now(),
            "schema_version": SCHEMA_VERSION,
            "dedup_key": dedup_key,
            "pipeline_id": pipeline_id,
            "pipeline_json_sha256": pipeline_json_sha256,
            "state_dir": str(state_dir.resolve()),
            "goal": str(snap.get("goal") or approval_data.get("goal") or ""),
            "phase": str(snap.get("phase") or ""),
            "status": status,
            "verified": verified_flag,
            "accepted": accepted,
            "first_pass": first_pass,
            "autonomous_success": autonomous_success,
            "owner_interventions": owner_interventions,
            "unnecessary_interventions": unnecessary_interventions,
            "returned_to_author": bool(returned_to_author),
            "attempts": attempts,
            "policy_id": pol_id,
            "task_id": t_id,
            "split": split_norm,
            "language": lang_norm,
            "category": cat_norm,
            "project": proj_norm,
            "execution_order": order_norm,
            "blind_review": blind_review,
            "guards": guards_clean,
            "calls": calls_list or [],
            "usage": usage,
            "device_evidence": dev_ev_info,
            "provenance": prov_norm,
        }
        record["record_sha256"] = _outcome_digest(record)
        _append_jsonl_record(outcomes_path, record)

    if link_state:
        _link_learning_ref(state_dir, ldir)
    return record


def record_reliability(
    learning_dir: Path,
    *,
    planned_pairs: int,
    complete_pairs: int,
    justified_vetoes: int = 0,
    provider_failures: int = 0,
    provenance: str = "measured",
    notes: str = "",
) -> dict[str, Any]:
    """Record a 0.29 reliability experiment summary (requires >=80% complete pairs)."""
    if not _is_nonneg_int(planned_pairs) or planned_pairs < 1:
        raise ValueError("invalid_reliability:planned_pairs_must_be_positive")
    if not _is_nonneg_int(complete_pairs) or complete_pairs > planned_pairs:
        raise ValueError("invalid_reliability:complete_pairs_out_of_range")
    if not _is_nonneg_int(justified_vetoes) or not _is_nonneg_int(provider_failures):
        raise ValueError("invalid_reliability:negative_counts")
    prov_norm = str(provenance or "unknown").strip().lower()
    rate = round(complete_pairs / planned_pairs, 6)
    passed = bool(prov_norm in _MEASURED_PROVENANCES and planned_pairs >= 5
                  and complete_pairs * 5 >= planned_pairs * 4)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "recorded_at": _utc_now(),
        "planned_pairs": planned_pairs,
        "complete_pairs": complete_pairs,
        "completion_rate": rate,
        "min_required_rate": MIN_RELIABILITY_PAIR_RATE,
        "justified_vetoes": justified_vetoes,
        "provider_failures": provider_failures,
        "provenance": prov_norm,
        "passed": passed,
        "notes": str(notes or "").strip(),
    }
    payload["reliability_sha256"] = _canonical_sha256(payload)
    ldir = Path(learning_dir)
    with _write_lock(ldir, LEARNING_LOCK):
        _atomic_write_json(ldir / LEARNING_RELIABILITY_FILENAME, payload)
    return payload


def register_policies(learning_dir: Path, policies: Sequence[Mapping[str, Any]], *, baseline_policy_id: str) -> dict[str, Any]:
    """Persist validated versioned work policies in ``learning_dir/policies.json`` (no auto-deploy)."""
    reg = eff.PolicyRegistry(policies)
    reg.get(baseline_policy_id)  # ensure baseline exists
    payload = {
        "schema_version": SCHEMA_VERSION,
        "updated_at": _utc_now(),
        "baseline_policy_id": baseline_policy_id,
        "policies": reg.all(),
        "auto_deploy": False,
    }
    ldir = Path(learning_dir)
    with _write_lock(ldir, LEARNING_LOCK):
        _atomic_write_json(ldir / LEARNING_POLICIES_FILENAME, payload)
    return payload


# ---------------------------------------------------------------------------
# 3. Exporting Learning Dataset & Gated Evaluation via nestra_efficiency
# ---------------------------------------------------------------------------

def _read_outcomes_readonly(learning_dir: Path) -> tuple[list[dict[str, Any]], bool]:
    ldir = Path(learning_dir)
    if not _is_dir_non_symlink(ldir):
        return [], False
    path = ldir / LEARNING_OUTCOMES_FILENAME
    if not _is_regular_non_symlink(path):
        return [], True
    entries, corrupted = _read_jsonl_readonly(path)
    if corrupted:
        return [], False
    for idx, rec in enumerate(entries, start=1):
        if rec.get("seq") != idx:
            return [], False
        if rec.get("record_sha256") != _outcome_digest(rec):
            return [], False
    return entries, True


def _read_proposals_readonly(learning_dir: Path) -> tuple[list[dict[str, Any]], bool]:
    ldir = Path(learning_dir)
    if not _is_dir_non_symlink(ldir):
        return [], False
    path = ldir / LEARNING_PROPOSALS_FILENAME
    if not _is_regular_non_symlink(path):
        return [], True
    entries, corrupted = _read_jsonl_readonly(path)
    if corrupted:
        return [], False
    for idx, rec in enumerate(entries, start=1):
        if rec.get("seq") != idx:
            return [], False
        expected = rec.get("proposal_sha256")
        calc = _canonical_sha256({k: v for k, v in rec.items() if k != "proposal_sha256"})
        if not isinstance(expected, str) or expected != calc:
            return [], False
    return entries, True


def _read_reliability_readonly(learning_dir: Path) -> tuple[dict[str, Any] | None, bool]:
    ldir = Path(learning_dir)
    path = ldir / LEARNING_RELIABILITY_FILENAME
    if not _is_regular_non_symlink(path):
        return None, True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None, False
    if not isinstance(data, dict):
        return None, False
    expected = data.get("reliability_sha256")
    calc = _canonical_sha256({k: v for k, v in data.items() if k != "reliability_sha256"})
    if not isinstance(expected, str) or expected != calc:
        return None, False
    return data, True


def export_learning_dataset(
    learning_dir: Path,
    *,
    baseline_policy_id: str | None = None,
    policies: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a ``nestra_efficiency`` dataset strictly from ``learning_dir/outcomes.jsonl`` (read-only).

    - Observations (``split="observation"``) are excluded from ``dev``/``holdout``.
    - If ANY contributing outcome has non-measured provenance, dataset provenance is
      never marked ``"measured"`` (strict real vs synthetic separation).
    """
    ldir = Path(learning_dir)
    outcomes, ok = _read_outcomes_readonly(ldir)
    if not ok:
        raise ValueError("corrupted_learning_outcomes_ledger")

    stored_policies_path = ldir / LEARNING_POLICIES_FILENAME
    stored_policies: list[dict[str, Any]] | None = None
    stored_baseline: str | None = None
    if _is_regular_non_symlink(stored_policies_path):
        raw_pol = json.loads(stored_policies_path.read_text(encoding="utf-8"))
        if isinstance(raw_pol, dict):
            if isinstance(raw_pol.get("policies"), list):
                stored_policies = raw_pol["policies"]
            if isinstance(raw_pol.get("baseline_policy_id"), str):
                stored_baseline = raw_pol["baseline_policy_id"]

    pol_list = list(policies) if policies is not None else (stored_policies or eff.default_policies())
    base_id = baseline_policy_id or stored_baseline or pol_list[0]["policy_id"]

    splits: dict[str, dict[str, dict[str, Any]]] = {"dev": {}, "holdout": {}}
    provs: set[str] = set()

    for rec in outcomes:
        sp = rec.get("split")
        if sp not in splits:
            continue
        provs.add(str(rec.get("provenance") or "unknown").strip().lower())
        t_id = str(rec.get("task_id") or "").strip()
        pol_id = str(rec.get("policy_id") or "").strip()
        if not t_id or not pol_id:
            continue
        slot = splits[sp].setdefault(t_id, {
            "task_id": t_id,
            "language": rec.get("language"),
            "category": rec.get("category"),
            "project": rec.get("project") or "default",
            "execution_order": rec.get("execution_order"),
            "blind_review": rec.get("blind_review"),
            "runs": {},
        })
        if slot["execution_order"] is None and rec.get("execution_order") is not None:
            slot["execution_order"] = rec.get("execution_order")
        if slot["blind_review"] is None and rec.get("blind_review") is not None:
            slot["blind_review"] = rec.get("blind_review")
        elif rec.get("blind_review") is False:
            slot["blind_review"] = False

        run_obj: dict[str, Any] = {
            "accepted": bool(rec.get("accepted") is True),
            "first_pass": bool(rec.get("first_pass") is True),
            "elapsed_s": (rec.get("usage") or {}).get("elapsed_s"),
            "owner_intervention": bool((rec.get("owner_interventions") or 0) > 0),
            "returned_to_author": bool(rec.get("returned_to_author") is True),
            "calls": list(rec.get("calls") or []),
        }
        if isinstance(rec.get("guards"), Mapping):
            run_obj["guards"] = dict(rec["guards"])
        slot["runs"][pol_id] = run_obj

    if not provs:
        dataset_prov = "unknown"
    elif provs == {"measured"}:
        dataset_prov = "measured"
    elif len(provs) == 1:
        dataset_prov = next(iter(provs))
    else:
        dataset_prov = "mixed_non_measured"

    return {
        "provenance": dataset_prov,
        "baseline_policy_id": base_id,
        "policies": pol_list,
        "dev": [splits["dev"][k] for k in sorted(splits["dev"])],
        "holdout": [splits["holdout"][k] for k in sorted(splits["holdout"])],
    }


def _check_holdout_readiness_readonly(dataset: Mapping[str, Any], *, min_holdout_tasks: int = eff.MIN_HOLDOUT_TASKS) -> tuple[bool, int, list[str]]:
    """Pure read-only structural/precondition check for holdout eligibility (never consumes receipt)."""
    blockers: list[str] = []
    min_req = max(eff.MIN_HOLDOUT_TASKS, int(min_holdout_tasks))
    audit = eff.validate_dataset(dataset, min_holdout_tasks=min_req)
    if not audit["valid"]:
        blockers.extend(audit["errors"])
    if audit["provenance"] not in _MEASURED_PROVENANCES:
        blockers.append(f"non_measured_provenance:{audit['provenance']}")

    holdout = dataset.get("holdout")
    if not isinstance(holdout, list) or not holdout:
        return False, 0, sorted(set(blockers + [f"holdout_below_minimum:0<{min_req}"]))

    base_id = audit.get("baseline_policy_id")
    policy_ids = [p for p in audit.get("policies", []) if p != base_id]
    if not base_id or not policy_ids:
        return False, 0, sorted(set(blockers + ["no_candidate_policy_to_compare"]))

    best_matched = 0
    any_candidate_ready = False
    cand_blockers: list[str] = []

    for cand_id in policy_ids:
        try:
            ext = eff.extract_matched_pairs(holdout, base_id, cand_id)
        except ValueError as exc:
            cand_blockers.append(str(exc))
            continue
        matched = ext["matched_tasks"]
        best_matched = max(best_matched, matched)
        c_issues: list[str] = []
        if matched < min_req:
            c_issues.append(f"holdout_tasks_below_minimum:{matched}<{min_req}")
        if not ext["pairing_complete"]:
            c_issues.append("incomplete_holdout_pairing")
        if not ext["blind_review_all_true"] or ext["blind_review_reported"] != matched:
            c_issues.append("missing_blind_review")
        order = ext["execution_order"]
        if order["unspecified"] or not order["AB"] or not order["BA"]:
            c_issues.append("incomplete_execution_order")
        base_runs = ext["base_runs"]
        cand_runs = ext["cand_runs"]
        if not all(r["guards_reported"] for r in base_runs + cand_runs):
            c_issues.append("incomplete_guards")
        b_sum = eff.summarize_policy_runs(base_runs)
        c_sum = eff.summarize_policy_runs(cand_runs)
        if b_sum["tokens"] is None or c_sum["tokens"] is None:
            c_issues.append("incomplete_token_telemetry")
        if b_sum["failures"]["provider_failure_calls"] > 0 or c_sum["failures"]["provider_failure_calls"] > 0:
            c_issues.append("provider_failure_present")
        by_lang = eff._stratified_comparison(base_runs, cand_runs, "language", eff.REQUIRED_LANGUAGES)
        by_cat = eff._stratified_comparison(base_runs, cand_runs, "category", eff.REQUIRED_CATEGORIES)
        if by_lang["missing_required"] or not by_lang["balanced"]:
            c_issues.append("unbalanced_or_missing_languages")
        if by_cat["missing_required"] or not by_cat["balanced"]:
            c_issues.append("unbalanced_or_missing_categories")

        if not c_issues:
            any_candidate_ready = True
            break
        cand_blockers = c_issues

    if not any_candidate_ready:
        blockers.extend(cand_blockers)
    return (len(blockers) == 0 and any_candidate_ready), best_matched, sorted(set(blockers))


def evaluate_learning_gates(
    learning_dir: Path,
    *,
    dataset: Mapping[str, Any] | None = None,
    baseline_policy_id: str | None = None,
    max_steps: int = 8,
    patience: int = 3,
    min_token_reduction_pct: float = 2.0,
    max_search_tokens: int | None = None,
    max_search_cost_usd: float | None = None,
    min_holdout_tasks: int = eff.MIN_HOLDOUT_TASKS,
    bootstrap_resamples: int = 2000,
    seed: int = 20261220,
    require_reliability: bool = True,
    required_device_checks: Sequence[tuple[Path, str, str]] = (),
    holdout_receipt_path: Path | None = None,
) -> dict[str, Any]:
    """Run 0.31/0.28 learning promotion gates via ``nestra_efficiency`` with ZERO automatic policy edits.

    - Enforces >=300 disjoint blind balanced PL/EN 5-category matched pairs and one-shot
      holdout receipt (reusing the same holdout raises ``eff.HoldoutReplayError``).
    - Checks reliability prerequisite (>=80% complete pairs) if recorded or required.
    - Checks physical device verification prerequisites via ``device_verified`` if supplied.
    - Records an immutable proposal in ``learning_dir/proposals.jsonl`` with
      ``auto_deploy=False``, ``policy_edited=False``, ``requires_owner_approval=True``.
    """
    ldir = Path(learning_dir)
    ds = dict(dataset) if dataset is not None else export_learning_dataset(ldir, baseline_policy_id=baseline_policy_id)

    min_req = max(eff.MIN_HOLDOUT_TASKS, int(min_holdout_tasks))
    audit = eff.validate_dataset(ds, min_holdout_tasks=min_req)
    if not audit["valid"]:
        raise ValueError("invalid_learning_dataset:" + ",".join(audit["errors"]))

    policies = ds.get("policies") or eff.default_policies()
    base_id = baseline_policy_id or ds.get("baseline_policy_id")
    if not base_id:
        raise ValueError("missing_baseline_policy_id")
    dev_records = ds.get("dev")
    if not isinstance(dev_records, list) or not dev_records:
        raise ValueError("missing_dev_split")
    holdout_records = ds.get("holdout")

    # Prerequisite checks: reliability & physical device evidence
    prereq_blockers: list[str] = []
    rel_data, rel_ok = _read_reliability_readonly(ldir)
    if not rel_ok:
        prereq_blockers.append("corrupted_reliability_record")
    elif rel_data is not None:
        if rel_data.get("passed") is not True:
            prereq_blockers.append("reliability_gate_failed")
    else:
        prereq_blockers.append("missing_reliability_experiment")

    device_checks_summary: list[dict[str, Any]] = []
    for st_path, head_sha, scen in required_device_checks:
        ok_dev = device_verified(Path(st_path), head_sha, scen)
        device_checks_summary.append({
            "state": str(Path(st_path)),
            "head": head_sha,
            "scenario": scen,
            "verified": ok_dev,
        })
        if not ok_dev:
            prereq_blockers.append(f"device_evidence_unverified:{scen}")

    if prereq_blockers:
        holdout_records = None
        holdout_receipt_path = None

    # One-shot holdout receipt inside learning_dir/holdout_receipts/
    receipt_path: Path | None = None
    if isinstance(holdout_records, list) and holdout_records:
        holdout_sha = eff._holdout_tasks_sha256(holdout_records)
        receipt_path = ldir / "holdout_receipts" / f"{holdout_sha}.json"

        if holdout_receipt_path is not None and Path(holdout_receipt_path).absolute() != receipt_path.absolute():
            if receipt_path.exists():
                raise eff.HoldoutReplayError("holdout_already_evaluated")
            raise ValueError("use_canonical_holdout_receipt")

    climb_report = eff.hill_climb_policies(
        policies=policies,
        dev_records=dev_records,
        baseline_policy_id=base_id,
        holdout_records=holdout_records,
        max_steps=max_steps,
        patience=patience,
        min_token_reduction_pct=min_token_reduction_pct,
        max_search_tokens=max_search_tokens,
        max_search_cost_usd=max_search_cost_usd,
        min_holdout_tasks=min_req,
        bootstrap_resamples=bootstrap_resamples,
        seed=seed,
        holdout_receipt_path=receipt_path,
        provenance=ds.get("provenance", "unknown"),
    )

    rec = dict(climb_report["recommendation"])
    # Enforce zero automatic edits and prerequisite blockers
    if prereq_blockers and rec["status"] == "RECOMMEND_CANDIDATE":
        rec["status"] = "INCONCLUSIVE"
        rec["recommended_policy_id"] = rec["baseline_policy_id"]
        rec["recommended_context_policy"] = rec["baseline_context_policy"]
        rec["reason"] = "Blocked by 0.31 prerequisites: " + ", ".join(sorted(set(prereq_blockers)))

    eligible_for_owner_approval = bool(
        rec["status"] == "RECOMMEND_CANDIDATE"
        and climb_report.get("provenance") in _MEASURED_PROVENANCES
        and (climb_report.get("splits") or {}).get("disjoint_verified") is True
        and (climb_report.get("splits") or {}).get("holdout_tasks", 0) >= min_req
        and not prereq_blockers
    )

    matched = 0
    if (holdout_records and audit["provenance"] in _MEASURED_PROVENANCES
            and (climb_report.get("splits") or {}).get("disjoint_verified") is True):
        _, matched, _ = _check_holdout_readiness_readonly(ds, min_holdout_tasks=min_req)
    with _write_lock(ldir, LEARNING_LOCK):
        proposals_path = ldir / LEARNING_PROPOSALS_FILENAME
        existing_props, props_ok = _read_proposals_readonly(ldir)
        if not props_ok:
            raise ValueError("corrupted_learning_proposals_ledger")
        proposal: dict[str, Any] = {
            "seq": len(existing_props) + 1,
            "ts": _utc_now(),
            "schema_version": SCHEMA_VERSION,
            "provenance": climb_report.get("provenance"),
            "status": rec["status"],
            "eligible": eligible_for_owner_approval,
            "recommended_policy_id": rec["recommended_policy_id"],
            "recommended_policy_version": rec["recommended_policy_version"],
            "recommended_policy_sha256": rec["recommended_policy_sha256"],
            "recommended_context_policy": rec["recommended_context_policy"],
            "baseline_policy_id": rec["baseline_policy_id"],
            "rollback_policy_id": rec["rollback_policy_id"],
            "rollback_chain": rec["rollback_chain"],
            "matched_tasks": matched,
            "dev_tasks": (climb_report.get("splits") or {}).get("dev_tasks", 0),
            "holdout_tasks": (climb_report.get("splits") or {}).get("holdout_tasks", 0),
            "disjoint_verified": bool((climb_report.get("splits") or {}).get("disjoint_verified")),
            "holdout_tasks_sha256": (climb_report.get("splits") or {}).get("holdout_tasks_sha256"),
            "prerequisite_blockers": sorted(set(prereq_blockers)),
            "device_checks": device_checks_summary,
            "reliability_passed": rel_data.get("passed") if rel_data is not None else None,
            "auto_deploy": False,
            "policy_edited": False,
            "requires_owner_approval": True,
            "reason": rec["reason"],
        }
        proposal["proposal_sha256"] = _canonical_sha256(proposal)
        _append_jsonl_record(proposals_path, proposal)

    return {
        "schema_version": SCHEMA_VERSION,
        "eligible": eligible_for_owner_approval,
        "auto_deploy": False,
        "policy_edited": False,
        "requires_owner_approval": True,
        "prerequisite_blockers": sorted(set(prereq_blockers)),
        "device_checks": device_checks_summary,
        "reliability": rel_data,
        "proposal": proposal,
        "efficiency_report": climb_report,
    }


def learning_status(learning_dir: Path, *, min_holdout_tasks: int = eff.MIN_HOLDOUT_TASKS) -> dict[str, Any]:
    """Read-only summary of recorded learning outcomes and 0.31 promotion eligibility.

    Zero side effects: never creates files, locks, or directories.
    """
    ldir = Path(learning_dir)
    if not _is_dir_non_symlink(ldir):
        return {
            "exists": False,
            "tasks": 0,
            "eligible": False,
            "measured_tasks": 0,
            "synthetic_tasks": 0,
            "dev_tasks": 0,
            "holdout_tasks": 0,
            "observation_tasks": 0,
            "verified_successes": 0,
            "autonomous_successes": 0,
            "proposals": 0,
            "latest_proposal": None,
            "blockers": ["learning_store_missing"],
            "auto_deploy": False,
        }

    outcomes, outcomes_ok = _read_outcomes_readonly(ldir)
    proposals, proposals_ok = _read_proposals_readonly(ldir)
    rel_data, rel_ok = _read_reliability_readonly(ldir)
    if not outcomes_ok or not proposals_ok or not rel_ok:
        return {
            "exists": True,
            "tasks": 0,
            "eligible": False,
            "measured_tasks": 0,
            "synthetic_tasks": 0,
            "dev_tasks": 0,
            "holdout_tasks": 0,
            "observation_tasks": 0,
            "verified_successes": 0,
            "autonomous_successes": 0,
            "proposals": 0,
            "latest_proposal": None,
            "blockers": ["corrupted_learning_store"],
            "auto_deploy": False,
        }

    measured_ids: set[str] = set()
    synthetic_ids: set[str] = set()
    dev_ids: set[str] = set()
    holdout_ids: set[str] = set()
    obs_ids: set[str] = set()
    verified_successes = 0
    autonomous_successes = 0

    for rec in outcomes:
        t_id = str(rec.get("task_id") or rec.get("pipeline_id") or "")
        prov = str(rec.get("provenance") or "unknown").strip().lower()
        sp = str(rec.get("split") or "observation").strip().lower()
        if prov in _MEASURED_PROVENANCES:
            measured_ids.add(f"{sp}:{t_id}")
        else:
            synthetic_ids.add(f"{sp}:{t_id}")
        if sp == "dev":
            dev_ids.add(t_id)
        elif sp == "holdout":
            holdout_ids.add(t_id)
        else:
            obs_ids.add(t_id)
        if rec.get("accepted") is True:
            verified_successes += 1
        if rec.get("autonomous_success") is True:
            autonomous_successes += 1

    all_unique_tasks = len(measured_ids | synthetic_ids)
    latest_prop = proposals[-1] if proposals else None
    blockers: list[str] = []

    if rel_data is None:
        blockers.append("missing_reliability_experiment")
    elif rel_data.get("passed") is not True:
        blockers.append("reliability_gate_failed")

    if latest_prop is not None:
        # If an explicit one-shot evaluation proposal exists, eligibility reflects its outcome!
        min_req = max(eff.MIN_HOLDOUT_TASKS, int(min_holdout_tasks))
        eligible = bool(
            latest_prop.get("eligible") is True
            and latest_prop.get("status") == "RECOMMEND_CANDIDATE"
            and latest_prop.get("provenance") in _MEASURED_PROVENANCES
            and latest_prop.get("disjoint_verified") is True
            and _is_nonneg_int(latest_prop.get("holdout_tasks"))
            and latest_prop["holdout_tasks"] >= min_req
            and latest_prop.get("auto_deploy") is False
            and latest_prop.get("requires_owner_approval") is True
            and not blockers
        )
        if not eligible and not blockers:
            blockers.append(f"latest_proposal_status:{latest_prop.get('status')}")
        matched_progress = int(latest_prop.get("matched_tasks") or 0) if (
            latest_prop.get("provenance") in _MEASURED_PROVENANCES and latest_prop.get("disjoint_verified")) else 0
        tasks_count = max(all_unique_tasks, matched_progress)
    else:
        try:
            ds = export_learning_dataset(ldir)
            ready, matched_h, read_blockers = _check_holdout_readiness_readonly(ds, min_holdout_tasks=min_holdout_tasks)
        except ValueError as exc:
            ready, matched_h, read_blockers = False, 0, [str(exc)]
        blockers.extend(read_blockers)
        eligible = False  # Readiness alone never proves a successful evaluation.
        matched_progress = 0 if any(b.startswith(("non_measured_provenance", "dev_holdout_overlap")) for b in blockers) else matched_h
        tasks_count = max(all_unique_tasks, matched_progress)

    return {
        "exists": True,
        "tasks": tasks_count,
        "matched_tasks": matched_progress,
        "eligible": eligible,
        "measured_tasks": len(measured_ids),
        "synthetic_tasks": len(synthetic_ids),
        "dev_tasks": len(dev_ids),
        "holdout_tasks": len(holdout_ids),
        "observation_tasks": len(obs_ids),
        "verified_successes": verified_successes,
        "autonomous_successes": autonomous_successes,
        "proposals": len(proposals),
        "latest_proposal": latest_prop,
        "blockers": sorted(set(blockers)),
        "auto_deploy": False,
    }


def resolve_learning_dir_for_state(
    state: Path,
    queue_dir: Path | None = None,
    *,
    require_exists: bool = True,
) -> Path | None:
    """Read-only lookup of a learning store associated with a pipeline ``state``."""
    def _valid_candidate(candidate: Path) -> bool:
        if candidate.is_symlink():
            return False
        if require_exists:
            return _is_dir_non_symlink(candidate)
        return True

    state_dir = Path(state)
    ref = state_dir / LEARNING_REF_FILENAME
    if _is_regular_non_symlink(ref):
        try:
            data = json.loads(ref.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("learning_dir"), str):
                candidate = Path(data["learning_dir"])
                if _valid_candidate(candidate):
                    return candidate
        except (OSError, ValueError, UnicodeDecodeError):
            pass
    if queue_dir is not None:
        q_learn = Path(queue_dir) / "learning"
        if _is_dir_non_symlink(q_learn):
            return q_learn
        q_ref = Path(queue_dir) / LEARNING_REF_FILENAME
        if _is_regular_non_symlink(q_ref):
            try:
                data = json.loads(q_ref.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("learning_dir"), str):
                    candidate = Path(data["learning_dir"])
                    if _valid_candidate(candidate):
                        return candidate
            except (OSError, ValueError, UnicodeDecodeError):
                pass
    local_learn = state_dir / "learning"
    if _is_dir_non_symlink(local_learn):
        return local_learn
    return None
