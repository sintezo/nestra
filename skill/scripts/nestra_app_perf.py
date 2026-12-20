#!/usr/bin/env python3
"""Nestra v0.27.0 — Offline Paired Physical App Performance Comparator CLI.

Evaluates paired A/B physical-device performance observations (JSONL one-per-line or JSON)
against the v0.27 acceptance rules in `docs/vision/hill-climbing-027-028.md`:
- Separate per-scenario evaluation (`app_start`, `app_chat`, `app_chart`, `app_latency`, or custom).
- Minimum paired sample count (`>= 100` pairs per scenario by default).
- Interleaved `AB` / `BA` ordering audit.
- Deterministic paired bootstrap 95% confidence intervals on `p95` and `p50` improvement
  (requiring the 95% CI on `p95` improvement to exclude zero).
- Guard limits: zero functional failures/timeouts/errors/skeleton-only completions, and
  no regression > 5% on peak memory, energy, hitches (`ms/min`), or secondary latencies.
- Honest provenance & missing-evidence separation:
  - Distinguishes `"missing"` from `"regression"` from `"pass"` for every guard.
  - Non-physical sources (simulator, host sandbox, synthetic) are never marked physically verified.
  - Timeouts, errors, and skeleton-only completions stay in the report and are never silently dropped.
- Emits additive v0.27 `app_performance` contract objects for baseline and candidate.

Zero third-party dependencies (Python 3.9+ stdlib).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from pathlib import Path
from typing import Any

VERSION = "0.27.0"
MIN_ACCEPTANCE_PAIRS = 100
DEFAULT_MAX_REGRESSION_PCT = 5.0
DEFAULT_BOOTSTRAP_ITERS = 2000
DEFAULT_BOOTSTRAP_SEED = 20261220

VISION_P95_REDUCTION_TARGET_PCT = 50.0
VISION_HITCHES_REDUCTION_TARGET_PCT = 60.0
VISION_MEMORY_REDUCTION_TARGET_PCT = 30.0
VISION_ABSOLUTE_P95_MS: dict[str, float] = {
    "app_start": 1200.0,
    "app_chat": 250.0,
    "app_chart": 350.0,
}
SCROLL_SCENARIOS = frozenset({"app_chat", "app_chart"})
PHYSICAL_SOURCES = frozenset({"physical_device"})
NON_PHYSICAL_SOURCES = frozenset({"simulator", "host_sandbox", "synthetic", "emulator"})


def percentile(values: list[float], pct: float) -> float:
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


def _finite_nonneg(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        f = float(val)
        if math.isfinite(f) and f >= 0.0:
            return f
    return None


def _extract_duration_ms(obs: dict[str, Any]) -> float | None:
    for key in ("duration_ms", "latency_ms", "ms"):
        if key in obs and obs[key] is not None:
            return _finite_nonneg(obs[key])
    return None


def _extract_functional_ok(obs: dict[str, Any]) -> bool | None:
    if obs.get("timed_out") is True or obs.get("skeleton_only") is True:
        return False
    err = obs.get("error")
    if isinstance(err, str) and err.strip():
        return False
    if err is not None and err is not False:
        return False
    for key in ("functional_ok", "ok"):
        if key in obs and obs[key] is not None:
            if isinstance(obs[key], bool):
                return obs[key]
            return False
    return None


def _normalize_observation(raw: Any, defaults: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("invalid_observation:expected_object")
    merged = {**defaults, **raw}
    phases_raw = merged.get("phases_ms")
    phases: dict[str, float] = {}
    if isinstance(phases_raw, dict):
        for k, v in phases_raw.items():
            fv = _finite_nonneg(v)
            if isinstance(k, str) and k.strip() and fv is not None:
                phases[k.strip()] = fv

    other_raw = merged.get("other_latencies_ms")
    other_latencies: dict[str, float] = {}
    if isinstance(other_raw, dict):
        for k, v in other_raw.items():
            fv = _finite_nonneg(v)
            if isinstance(k, str) and k.strip() and fv is not None:
                other_latencies[k.strip()] = fv

    timed_out = bool(merged.get("timed_out") is True)
    skeleton_only = bool(merged.get("skeleton_only") is True)
    raw_err = merged.get("error")
    error_str = str(raw_err).strip() if isinstance(raw_err, str) and raw_err.strip() else (str(raw_err) if raw_err not in (None, False, "") else None)

    return {
        "duration_ms": _extract_duration_ms(merged),
        "phases_ms": phases,
        "memory_mb": _finite_nonneg(merged.get("memory_mb")),
        "hitches_ms_per_min": _finite_nonneg(merged.get("hitches_ms_per_min")),
        "energy": _finite_nonneg(merged.get("energy")),
        "other_latencies_ms": other_latencies,
        "functional_ok": _extract_functional_ok(merged),
        "timed_out": timed_out,
        "skeleton_only": skeleton_only,
        "error": error_str,
        "source": str(merged["source"]).strip() if isinstance(merged.get("source"), str) and merged["source"].strip() else None,
        "device": str(merged["device"]).strip() if isinstance(merged.get("device"), str) and merged["device"].strip() else None,
        "os_version": str(merged["os_version"]).strip() if isinstance(merged.get("os_version"), str) and merged["os_version"].strip() else None,
        "build_config": str(merged["build_config"]).strip() if isinstance(merged.get("build_config"), str) and merged["build_config"].strip() else None,
        "network_profile": str(merged["network_profile"]).strip() if isinstance(merged.get("network_profile"), str) and merged["network_profile"].strip() else None,
        "dataset_id": str(merged["dataset_id"]).strip() if isinstance(merged.get("dataset_id"), str) and merged["dataset_id"].strip() else None,
        "dataset_split": str(merged["dataset_split"]).strip() if isinstance(merged.get("dataset_split"), str) and merged["dataset_split"].strip() else None,
    }


def _parse_input_text(raw_text: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse either a single JSON document (object or array) or JSONL (one JSON object per line)."""
    stripped = raw_text.strip()
    if not stripped:
        raise ValueError("empty_input")

    defaults: dict[str, Any] = {}
    try:
        doc = json.loads(stripped)
    except json.JSONDecodeError:
        records: list[dict[str, Any]] = []
        for line_no, raw_line in enumerate(raw_text.splitlines(), 1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid_jsonl_line:{line_no}:{exc.msg}") from exc
            if not isinstance(item, dict):
                raise ValueError(f"invalid_jsonl_line:{line_no}:expected_object")
            records.append(item)
        if not records:
            raise ValueError("empty_input")
        return records, defaults

    if isinstance(doc, list):
        if not doc or not all(isinstance(x, dict) for x in doc):
            raise ValueError("invalid_json_array:expected_nonempty_objects")
        return list(doc), defaults

    if isinstance(doc, dict):
        meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
        for k in ("scenario", "source", "device", "os_version", "build_config", "network_profile", "dataset_id", "dataset_split"):
            if k in meta and meta[k] is not None:
                defaults[k] = meta[k]
            if k in doc and doc[k] is not None:
                defaults[k] = doc[k]
        if isinstance(doc.get("pairs"), list):
            if not doc["pairs"] or not all(isinstance(x, dict) for x in doc["pairs"]):
                raise ValueError("invalid_json_pairs:expected_nonempty_objects")
            return list(doc["pairs"]), defaults
        if isinstance(doc.get("observations"), list):
            if not doc["observations"] or not all(isinstance(x, dict) for x in doc["observations"]):
                raise ValueError("invalid_json_observations:expected_nonempty_objects")
            return list(doc["observations"]), defaults
        if "baseline" in doc and "candidate" in doc:
            return [doc], defaults
        raise ValueError("invalid_json_root:expected_pairs_or_observations")

    raise ValueError("invalid_json_root")


def load_paired_records(raw_text: str) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    """Load JSON or JSONL observations into per-scenario paired records plus unpaired counts."""
    records, top_defaults = _parse_input_text(raw_text)
    pairs_by_scenario: dict[str, list[dict[str, Any]]] = {}
    pending_obs: dict[tuple[str, str], dict[str, Any]] = {}
    unpaired_counts: dict[str, int] = {}

    for idx, rec in enumerate(records):
        scenario = str(rec.get("scenario") or top_defaults.get("scenario") or "").strip()
        if not scenario:
            raise ValueError(f"missing_scenario:record_{idx + 1}")
        rec_defaults = {
            **top_defaults,
            **{
                k: rec[k]
                for k in ("source", "device", "os_version", "build_config", "network_profile", "dataset_id", "dataset_split")
                if k in rec and rec[k] is not None
            },
        }
        order_raw = rec.get("order")
        order = str(order_raw).strip().upper() if isinstance(order_raw, str) and order_raw.strip() else "UNKNOWN"
        if order not in ("AB", "BA"):
            order = "UNKNOWN"

        if "baseline" in rec and "candidate" in rec:
            pair_id = str(rec.get("pair_id") if rec.get("pair_id") is not None else idx + 1)
            pair = {
                "pair_id": pair_id,
                "scenario": scenario,
                "order": order,
                "baseline": _normalize_observation(rec["baseline"], rec_defaults),
                "candidate": _normalize_observation(rec["candidate"], rec_defaults),
            }
            pairs_by_scenario.setdefault(scenario, []).append(pair)
        elif "variant" in rec:
            variant = str(rec["variant"]).strip().lower()
            if variant not in ("baseline", "candidate"):
                raise ValueError(f"invalid_variant:record_{idx + 1}:{variant!r}")
            if rec.get("pair_id") is None:
                raise ValueError(f"missing_pair_id:record_{idx + 1}")
            pair_id = str(rec["pair_id"])
            key = (scenario, pair_id)
            slot = pending_obs.setdefault(key, {"pair_id": pair_id, "scenario": scenario, "order": order})
            if order != "UNKNOWN" and slot["order"] == "UNKNOWN":
                slot["order"] = order
            if variant in slot:
                raise ValueError(f"duplicate_variant_in_pair:{scenario}:{pair_id}:{variant}")
            slot[variant] = _normalize_observation(rec, rec_defaults)
        else:
            raise ValueError(f"unrecognized_record_shape:record_{idx + 1}")

    for (scenario, _pair_id), slot in pending_obs.items():
        if "baseline" in slot and "candidate" in slot:
            pairs_by_scenario.setdefault(scenario, []).append(slot)
        else:
            unpaired_counts[scenario] = unpaired_counts.get(scenario, 0) + 1
            pairs_by_scenario.setdefault(scenario, [])

    return pairs_by_scenario, unpaired_counts


def load_file(path: Path) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    raw = path.read_text(encoding="utf-8")
    return load_paired_records(raw)


def _paired_bootstrap_ci(
    base_vals: list[float],
    cand_vals: list[float],
    *,
    pct: float,
    iters: int,
    seed: int,
) -> tuple[float, float]:
    """Deterministic paired bootstrap 95% CI for `percentile(baseline, pct) - percentile(candidate, pct)`."""
    n = len(base_vals)
    if n == 0 or len(cand_vals) != n:
        raise ValueError("mismatched_bootstrap_lengths")
    if n == 1:
        diff = base_vals[0] - cand_vals[0]
        return round(diff, 3), round(diff, 3)

    rng = random.Random(seed)
    gains: list[float] = []
    pos = (pct / 100.0) * (n - 1)
    lo_idx = int(math.floor(pos))
    hi_idx = int(math.ceil(pos))
    frac = pos - lo_idx

    for _ in range(iters):
        idxs = [rng.randrange(n) for _ in range(n)]
        bs = sorted(base_vals[i] for i in idxs)
        cs = sorted(cand_vals[i] for i in idxs)
        b_p = bs[lo_idx] + (bs[hi_idx] - bs[lo_idx]) * frac
        c_p = cs[lo_idx] + (cs[hi_idx] - cs[lo_idx]) * frac
        gains.append(b_p - c_p)

    return round(percentile(gains, 2.5), 3), round(percentile(gains, 97.5), 3)


def _pct_change(baseline: float | None, candidate: float | None) -> float | None:
    if baseline is None or candidate is None:
        return None
    if baseline == 0.0:
        if candidate == 0.0:
            return 0.0
        return float("inf")
    return round(100.0 * (candidate - baseline) / baseline, 2)


def _pct_reduction(baseline: float | None, candidate: float | None) -> float | None:
    if baseline is None or candidate is None or baseline <= 0.0:
        return None
    return round(100.0 * (baseline - candidate) / baseline, 2)


def _evaluate_secondary_guard(
    baseline_val: float | None,
    candidate_val: float | None,
    *,
    max_regression_pct: float,
) -> dict[str, Any]:
    if baseline_val is None or candidate_val is None:
        return {
            "status": "missing",
            "baseline": round(baseline_val, 3) if baseline_val is not None else None,
            "candidate": round(candidate_val, 3) if candidate_val is not None else None,
            "change_pct": None,
            "reduction_pct": None,
            "limit_pct": max_regression_pct,
        }
    chg = _pct_change(baseline_val, candidate_val)
    red = _pct_reduction(baseline_val, candidate_val)
    regressed = (chg is None) or (not math.isfinite(chg)) or (chg > max_regression_pct)
    return {
        "status": "regression" if regressed else "pass",
        "baseline": round(baseline_val, 3),
        "candidate": round(candidate_val, 3),
        "change_pct": chg if (chg is not None and math.isfinite(chg)) else None,
        "reduction_pct": red,
        "limit_pct": max_regression_pct,
    }


def _aggregate_phases(observations: list[dict[str, Any]]) -> tuple[dict[str, float], dict[str, float]]:
    by_phase: dict[str, list[float]] = {}
    for obs in observations:
        for k, v in obs["phases_ms"].items():
            by_phase.setdefault(k, []).append(v)
    med: dict[str, float] = {}
    p95: dict[str, float] = {}
    for k in sorted(by_phase):
        med[k] = round(percentile(by_phase[k], 50.0), 3)
        p95[k] = round(percentile(by_phase[k], 95.0), 3)
    return med, p95


def _summarize_source(observations: list[dict[str, Any]]) -> tuple[str, str]:
    """Return `(source_label, physical_guard_status)` across all observations."""
    sources = {obs["source"] for obs in observations}
    if not sources or sources == {None}:
        return "missing", "missing"
    if None in sources:
        return "mixed_missing", "missing"
    if len(sources) > 1:
        return "mixed", "non_physical"
    only = next(iter(sources))
    assert only is not None
    if only in PHYSICAL_SOURCES:
        if any((obs.get("build_config") or "").lower() != "release" for obs in observations):
            return only, "non_release_build"
        return only, "pass"
    return only, "non_physical"


def _ensure_normalized_pair(pair: dict[str, Any], scenario: str, idx: int) -> dict[str, Any]:
    """Ensure a pair dict is normalized even when passed directly to `compare_scenario` / `compare_observations`."""
    defaults = {
        k: pair[k]
        for k in ("source", "device", "os_version", "build_config", "network_profile", "dataset_id", "dataset_split")
        if k in pair and pair[k] is not None
    }
    order_raw = pair.get("order")
    order = str(order_raw).strip().upper() if isinstance(order_raw, str) and order_raw.strip() else "UNKNOWN"
    if order not in ("AB", "BA"):
        order = "UNKNOWN"
    return {
        "pair_id": str(pair.get("pair_id") if pair.get("pair_id") is not None else idx + 1),
        "scenario": str(pair.get("scenario") or scenario),
        "order": order,
        "baseline": _normalize_observation(pair["baseline"], defaults),
        "candidate": _normalize_observation(pair["candidate"], defaults),
    }


def compare_scenario(
    scenario: str,
    pairs: list[dict[str, Any]],
    *,
    unpaired_count: int = 0,
    min_pairs: int = MIN_ACCEPTANCE_PAIRS,
    max_regression_pct: float = DEFAULT_MAX_REGRESSION_PCT,
    target_ms: float | None = None,
    bootstrap_iters: int = DEFAULT_BOOTSTRAP_ITERS,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
    require_all_guards: bool = False,
) -> dict[str, Any]:
    """Evaluate one scenario's paired observations against v0.27 A/B and release criteria."""
    norm_pairs = [_ensure_normalized_pair(p, scenario, i) for i, p in enumerate(pairs)]
    pairs = norm_pairs
    total_pairs = len(pairs)
    all_base = [p["baseline"] for p in pairs]
    all_cand = [p["candidate"] for p in pairs]
    all_obs = all_base + all_cand

    source_label, physical_status = _summarize_source(all_obs)

    order_counts = {"AB": 0, "BA": 0, "UNKNOWN": 0}
    for p in pairs:
        order_counts[p["order"]] = order_counts.get(p["order"], 0) + 1

    # Failure & timeout accounting (NEVER silently drop failures).
    base_failures = 0
    cand_failures = 0
    timeouts = 0
    skeleton_only = 0
    errors = 0
    missing_functional = 0
    failure_samples: list[dict[str, Any]] = []

    valid_base_ms: list[float] = []
    valid_cand_ms: list[float] = []
    valid_base_obs: list[dict[str, Any]] = []
    valid_cand_obs: list[dict[str, Any]] = []

    for p in pairs:
        b = p["baseline"]
        c = p["candidate"]
        for side_name, obs in (("baseline", b), ("candidate", c)):
            if obs["timed_out"]:
                timeouts += 1
            if obs["skeleton_only"]:
                skeleton_only += 1
            if obs["error"] is not None:
                errors += 1
            f_ok = obs["functional_ok"]
            if f_ok is None:
                missing_functional += 1
            elif f_ok is False:
                if side_name == "baseline":
                    base_failures += 1
                else:
                    cand_failures += 1
                if len(failure_samples) < 10:
                    failure_samples.append(
                        {
                            "pair_id": p["pair_id"],
                            "variant": side_name,
                            "timed_out": obs["timed_out"],
                            "skeleton_only": obs["skeleton_only"],
                            "error": obs["error"],
                        }
                    )

        if (
            b["duration_ms"] is not None
            and c["duration_ms"] is not None
            and b["functional_ok"] is not False
            and c["functional_ok"] is not False
        ):
            valid_base_ms.append(b["duration_ms"])
            valid_cand_ms.append(c["duration_ms"])
            valid_base_obs.append(b)
            valid_cand_obs.append(c)

    valid_pairs = len(valid_base_ms)

    # Latency p50/p95 & paired bootstrap 95% CIs
    if valid_pairs > 0:
        b_p50 = round(percentile(valid_base_ms, 50.0), 3)
        b_p95 = round(percentile(valid_base_ms, 95.0), 3)
        c_p50 = round(percentile(valid_cand_ms, 50.0), 3)
        c_p95 = round(percentile(valid_cand_ms, 95.0), 3)
        p95_gain_ms = round(b_p95 - c_p95, 3)
        p50_gain_ms = round(b_p50 - c_p50, 3)
        p95_red_pct = _pct_reduction(b_p95, c_p95)
        p50_red_pct = _pct_reduction(b_p50, c_p50)
        pair_wins = sum(1 for bv, cv in zip(valid_base_ms, valid_cand_ms) if cv < bv)
        p95_ci_lo, p95_ci_hi = _paired_bootstrap_ci(
            valid_base_ms, valid_cand_ms, pct=95.0, iters=bootstrap_iters, seed=seed
        )
        p50_ci_lo, p50_ci_hi = _paired_bootstrap_ci(
            valid_base_ms, valid_cand_ms, pct=50.0, iters=bootstrap_iters, seed=seed + 1
        )
        ci95_excludes_zero = bool(p95_ci_lo > 0.0)
    else:
        b_p50 = b_p95 = c_p50 = c_p95 = None
        p95_gain_ms = p50_gain_ms = p95_red_pct = p50_red_pct = None
        pair_wins = 0
        p95_ci_lo = p95_ci_hi = p50_ci_lo = p50_ci_hi = None
        ci95_excludes_zero = False

    b_phases_med, b_phases_p95 = _aggregate_phases(valid_base_obs)
    c_phases_med, c_phases_p95 = _aggregate_phases(valid_cand_obs)
    phases_delta_ms = {
        k: round(c_phases_med[k] - b_phases_med[k], 3)
        for k in sorted(set(b_phases_med) & set(c_phases_med))
    }

    # Memory (peak max per vision), Hitches (median ms/min), Energy (median)
    b_mems = [o["memory_mb"] for o in all_base if o["memory_mb"] is not None]
    c_mems = [o["memory_mb"] for o in all_cand if o["memory_mb"] is not None]
    b_peak_mem = max(b_mems) if b_mems else None
    c_peak_mem = max(c_mems) if c_mems else None

    b_hitches = [o["hitches_ms_per_min"] for o in all_base if o["hitches_ms_per_min"] is not None]
    c_hitches = [o["hitches_ms_per_min"] for o in all_cand if o["hitches_ms_per_min"] is not None]
    b_med_hitches = float(statistics.median(b_hitches)) if b_hitches else None
    c_med_hitches = float(statistics.median(c_hitches)) if c_hitches else None

    b_energies = [o["energy"] for o in all_base if o["energy"] is not None]
    c_energies = [o["energy"] for o in all_cand if o["energy"] is not None]
    b_med_energy = float(statistics.median(b_energies)) if b_energies else None
    c_med_energy = float(statistics.median(c_energies)) if c_energies else None

    # Secondary latencies guard (no other latency worsens by > max_regression_pct)
    other_keys = sorted(
        {k for o in valid_base_obs for k in o["other_latencies_ms"]}
        & {k for o in valid_cand_obs for k in o["other_latencies_ms"]}
    )
    other_lat_details: dict[str, dict[str, Any]] = {}
    for k in other_keys:
        b_vals = [o["other_latencies_ms"][k] for o in valid_base_obs if k in o["other_latencies_ms"]]
        c_vals = [o["other_latencies_ms"][k] for o in valid_cand_obs if k in o["other_latencies_ms"]]
        if b_vals and c_vals:
            other_lat_details[k] = _evaluate_secondary_guard(
                percentile(b_vals, 95.0),
                percentile(c_vals, 95.0),
                max_regression_pct=max_regression_pct,
            )

    if not other_lat_details:
        other_lat_status = "missing"
    elif any(v["status"] == "regression" for v in other_lat_details.values()):
        other_lat_status = "regression"
    else:
        other_lat_status = "pass"

    mem_guard = _evaluate_secondary_guard(b_peak_mem, c_peak_mem, max_regression_pct=max_regression_pct)
    hitch_guard = _evaluate_secondary_guard(b_med_hitches, c_med_hitches, max_regression_pct=max_regression_pct)
    energy_guard = _evaluate_secondary_guard(b_med_energy, c_med_energy, max_regression_pct=max_regression_pct)

    # Functional guard
    if cand_failures > 0 or base_failures > 0 or timeouts > 0 or skeleton_only > 0 or errors > 0:
        functional_status = "regression"
    elif missing_functional > 0 or total_pairs == 0:
        functional_status = "missing"
    else:
        functional_status = "pass"

    # Interleaved AB / BA ordering audit
    ordered_total = order_counts["AB"] + order_counts["BA"]
    if not ordered_total or ordered_total != total_pairs:
        order_status = "missing"
    elif order_counts["AB"] > 0 and order_counts["BA"] > 0:
        ratio = max(order_counts["AB"], order_counts["BA"]) / ordered_total
        order_status = "pass" if ratio <= 0.6 else "unbalanced"
    else:
        order_status = "unbalanced"

    # CI guard
    if valid_pairs == 0 or p95_gain_ms is None:
        ci_status = "missing"
    elif p95_gain_ms < 0:
        ci_status = "regression"
    elif ci95_excludes_zero:
        ci_status = "pass"
    else:
        ci_status = "noise"

    min_pairs = max(MIN_ACCEPTANCE_PAIRS, min_pairs)
    min_pairs_status = "pass" if valid_pairs >= min_pairs else "insufficient"

    guards: dict[str, Any] = {
        "physical_device": {"status": physical_status, "source": source_label},
        "min_pairs": {"status": min_pairs_status, "valid_pairs": valid_pairs, "required": min_pairs},
        "interleaved_order": {"status": order_status, "counts": order_counts},
        "ci95_p95": {
            "status": ci_status,
            "ci95_ms": [p95_ci_lo, p95_ci_hi] if p95_ci_lo is not None else None,
            "excludes_zero": ci95_excludes_zero,
        },
        "functional": {
            "status": functional_status,
            "baseline_failures": base_failures,
            "candidate_failures": cand_failures,
            "timeouts": timeouts,
            "skeleton_only": skeleton_only,
            "errors": errors,
            "missing_checks": missing_functional,
        },
        "memory": mem_guard,
        "energy": energy_guard,
        "hitches": hitch_guard,
        "other_latencies": {"status": other_lat_status, "metrics": other_lat_details},
    }

    missing_metrics = [
        name
        for name, st in (
            ("memory_mb", mem_guard["status"]),
            ("energy", energy_guard["status"]),
            ("hitches_ms_per_min", hitch_guard["status"]),
            ("functional_ok", functional_status),
            ("interleaved_order", order_status),
        )
        if st == "missing"
    ]

    # Determine A/B verdict (priority: guard regression > latency regression > incomplete evidence > noise > accept)
    reasons: list[str] = []
    guard_regressions: list[str] = []
    if functional_status == "regression":
        guard_regressions.append("functional_failure")
    if mem_guard["status"] == "regression":
        guard_regressions.append("memory_regression_gt_limit")
    if energy_guard["status"] == "regression":
        guard_regressions.append("energy_regression_gt_limit")
    if hitch_guard["status"] == "regression":
        guard_regressions.append("hitches_regression_gt_limit")
    if other_lat_status == "regression":
        guard_regressions.append("other_latency_regression_gt_limit")

    incomplete_reasons: list[str] = []
    if physical_status != "pass":
        incomplete_reasons.append(f"physical_evidence_required:{physical_status}")
    if min_pairs_status != "pass":
        incomplete_reasons.append(f"insufficient_pairs:{valid_pairs}<{min_pairs}")
    if unpaired_count > 0:
        incomplete_reasons.append(f"unpaired_observations:{unpaired_count}")
    if functional_status == "missing":
        incomplete_reasons.append("missing_functional_checks")
    if order_status == "missing":
        incomplete_reasons.append("missing_ab_ba_order")
    elif order_status == "unbalanced":
        incomplete_reasons.append("unbalanced_ab_ba_order")
    if require_all_guards:
        for req_name in ("memory", "energy", "hitches"):
            if guards[req_name]["status"] == "missing":
                incomplete_reasons.append(f"missing_{req_name}")

    dataset_splits = sorted({o["dataset_split"] for o in all_obs if o.get("dataset_split")})
    if any((obs.get("dataset_split") or "").lower() not in ("holdout", "separate") for obs in all_obs):
        incomplete_reasons.append(f"non_separate_dataset_split:{','.join(dataset_splits)}")

    if guard_regressions:
        ab_verdict = "REJECT_GUARD"
        reasons = guard_regressions
    elif p95_gain_ms is not None and p95_gain_ms < 0:
        ab_verdict = "REJECT_REGRESSION"
        reasons = ["p95_regressed"]
    elif incomplete_reasons:
        ab_verdict = "INCOMPLETE_EVIDENCE"
        reasons = incomplete_reasons
    elif not ci95_excludes_zero:
        ab_verdict = "REJECT_NOISE"
        reasons = ["ci95_includes_zero"]
    else:
        ab_verdict = "ACCEPT"
        reasons = []

    # Separate v0.27 release target checks (from docs/vision/hill-climbing-027-028.md)
    abs_target_ms = target_ms if target_ms is not None else VISION_ABSOLUTE_P95_MS.get(scenario)
    p95_50pct_status = (
        "missing"
        if p95_red_pct is None
        else ("pass" if p95_red_pct >= VISION_P95_REDUCTION_TARGET_PCT else "not_met")
    )
    abs_p95_status = (
        "not_applicable"
        if abs_target_ms is None
        else ("missing" if c_p95 is None else ("pass" if c_p95 <= abs_target_ms else "not_met"))
    )
    mem_30pct_status = (
        "missing"
        if mem_guard["reduction_pct"] is None
        else ("pass" if mem_guard["reduction_pct"] >= VISION_MEMORY_REDUCTION_TARGET_PCT else "not_met")
    )
    if scenario in SCROLL_SCENARIOS:
        hitches_60pct_status = (
            "missing"
            if hitch_guard["reduction_pct"] is None
            else ("pass" if hitch_guard["reduction_pct"] >= VISION_HITCHES_REDUCTION_TARGET_PCT else "not_met")
        )
    else:
        hitches_60pct_status = (
            "not_applicable"
            if hitch_guard["reduction_pct"] is None
            else ("pass" if hitch_guard["reduction_pct"] >= VISION_HITCHES_REDUCTION_TARGET_PCT else "not_met")
        )

    release_targets = {
        "p95_reduction_50pct": {
            "status": p95_50pct_status,
            "observed_pct": p95_red_pct,
            "target_pct": VISION_P95_REDUCTION_TARGET_PCT,
        },
        "absolute_p95_ms": {
            "status": abs_p95_status,
            "observed_ms": c_p95,
            "target_ms": abs_target_ms,
        },
        "memory_reduction_30pct": {
            "status": mem_30pct_status,
            "observed_pct": mem_guard["reduction_pct"],
            "target_pct": VISION_MEMORY_REDUCTION_TARGET_PCT,
        },
        "hitches_reduction_60pct": {
            "status": hitches_60pct_status,
            "observed_pct": hitch_guard["reduction_pct"],
            "target_pct": VISION_HITCHES_REDUCTION_TARGET_PCT,
        },
    }

    release_targets_met = (
        ab_verdict == "ACCEPT"
        and p95_50pct_status == "pass"
        and abs_p95_status in ("pass", "not_applicable")
        and mem_30pct_status == "pass"
        and hitches_60pct_status in ("pass", "not_applicable")
    )

    # Emit exact v0.27 `app_performance` contract dicts
    baseline_verified = bool(
        physical_status == "pass"
        and min_pairs_status == "pass"
        and not incomplete_reasons
        and base_failures == 0
        and missing_functional == 0
    )
    candidate_verified = bool(ab_verdict == "ACCEPT" and physical_status == "pass")

    baseline_contract = (
        {
            "scenario": scenario,
            "p50_ms": b_p50,
            "p95_ms": b_p95,
            "samples": valid_pairs,
            "phases_ms": b_phases_med,
            "memory_mb": round(b_peak_mem, 2) if b_peak_mem is not None else None,
            "hitches_ms_per_min": round(b_med_hitches, 3) if b_med_hitches is not None else None,
            "energy": round(b_med_energy, 3) if b_med_energy is not None else None,
            "source": source_label,
            "verified": baseline_verified,
        }
        if b_p50 is not None and b_p95 is not None
        else None
    )
    candidate_contract = (
        {
            "scenario": scenario,
            "p50_ms": c_p50,
            "p95_ms": c_p95,
            "samples": valid_pairs,
            "phases_ms": c_phases_med,
            "memory_mb": round(c_peak_mem, 2) if c_peak_mem is not None else None,
            "hitches_ms_per_min": round(c_med_hitches, 3) if c_med_hitches is not None else None,
            "energy": round(c_med_energy, 3) if c_med_energy is not None else None,
            "source": source_label,
            "verified": candidate_verified,
        }
        if c_p50 is not None and c_p95 is not None
        else None
    )

    devices = sorted({o["device"] for o in all_obs if o.get("device")})
    os_versions = sorted({o["os_version"] for o in all_obs if o.get("os_version")})
    build_configs = sorted({o["build_config"] for o in all_obs if o.get("build_config")})
    network_profiles = sorted({o["network_profile"] for o in all_obs if o.get("network_profile")})
    dataset_ids = sorted({o["dataset_id"] for o in all_obs if o.get("dataset_id")})

    return {
        "scenario": scenario,
        "ab_verdict": ab_verdict,
        "reasons": reasons,
        "release_targets_met": release_targets_met,
        "pairs": {
            "total": total_pairs,
            "valid": valid_pairs,
            "unpaired": unpaired_count,
            "pair_wins": pair_wins,
            "order_counts": order_counts,
        },
        "baseline": baseline_contract,
        "candidate": candidate_contract,
        "comparison": {
            "p95_gain_ms": p95_gain_ms,
            "p95_reduction_pct": p95_red_pct,
            "p95_gain_ci95_ms": [p95_ci_lo, p95_ci_hi] if p95_ci_lo is not None else None,
            "p50_gain_ms": p50_gain_ms,
            "p50_reduction_pct": p50_red_pct,
            "p50_gain_ci95_ms": [p50_ci_lo, p50_ci_hi] if p50_ci_lo is not None else None,
            "phases_delta_ms": phases_delta_ms,
            "baseline_phases_p95_ms": b_phases_p95,
            "candidate_phases_p95_ms": c_phases_p95,
        },
        "guards": guards,
        "missing_metrics": missing_metrics,
        "release_targets": release_targets,
        "failures_sample": failure_samples,
        "environment": {
            "source": source_label,
            "devices": devices,
            "os_versions": os_versions,
            "build_configs": build_configs,
            "network_profiles": network_profiles,
            "dataset_ids": dataset_ids,
            "dataset_splits": dataset_splits,
        },
    }


def compare_observations(
    pairs_by_scenario: dict[str, list[dict[str, Any]]],
    *,
    unpaired_counts: dict[str, int] | None = None,
    scenario_filter: str | None = None,
    min_pairs: int = MIN_ACCEPTANCE_PAIRS,
    max_regression_pct: float = DEFAULT_MAX_REGRESSION_PCT,
    target_ms: float | None = None,
    bootstrap_iters: int = DEFAULT_BOOTSTRAP_ITERS,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
    require_all_guards: bool = False,
) -> dict[str, Any]:
    """Compare paired baseline vs candidate observations across all (or one filtered) scenario."""
    if min_pairs < 1:
        raise ValueError("min_pairs_must_be_positive")
    if max_regression_pct < 0:
        raise ValueError("max_regression_pct_must_be_nonnegative")
    if bootstrap_iters < 100:
        raise ValueError("bootstrap_iters_too_small")

    unpaired = unpaired_counts or {}
    scenarios = sorted(pairs_by_scenario.keys())
    if scenario_filter is not None:
        if scenario_filter not in pairs_by_scenario:
            raise ValueError(f"scenario_not_found:{scenario_filter}")
        scenarios = [scenario_filter]
    if not scenarios:
        raise ValueError("no_scenarios_found")

    results: dict[str, dict[str, Any]] = {}
    for idx, scen in enumerate(scenarios):
        results[scen] = compare_scenario(
            scen,
            pairs_by_scenario[scen],
            unpaired_count=unpaired.get(scen, 0),
            min_pairs=min_pairs,
            max_regression_pct=max_regression_pct,
            target_ms=target_ms,
            bootstrap_iters=bootstrap_iters,
            seed=seed + idx * 17,
            require_all_guards=require_all_guards,
        )

    verdicts = [r["ab_verdict"] for r in results.values()]
    if any(v == "REJECT_GUARD" for v in verdicts):
        overall = "REJECT_GUARD"
    elif any(v == "REJECT_REGRESSION" for v in verdicts):
        overall = "REJECT_REGRESSION"
    elif any(v == "INCOMPLETE_EVIDENCE" for v in verdicts):
        overall = "INCOMPLETE_EVIDENCE"
    elif any(v == "REJECT_NOISE" for v in verdicts):
        overall = "REJECT_NOISE"
    else:
        overall = "ACCEPT"

    all_release_targets = all(r["release_targets_met"] for r in results.values())
    all_physical_verified = all(
        (r["candidate"] or {}).get("verified") is True for r in results.values()
    )

    return {
        "version": VERSION,
        "overall_verdict": overall,
        "all_release_targets_met": all_release_targets,
        "all_physical_verified": all_physical_verified,
        "config": {
            "min_pairs": min_pairs,
            "max_regression_pct": max_regression_pct,
            "bootstrap_iters": bootstrap_iters,
            "seed": seed,
            "require_all_guards": require_all_guards,
        },
        "scenarios": results,
    }


def render_markdown(report: dict[str, Any]) -> str:
    """Render concise human-readable Markdown summary with zero fabricated numbers."""
    lines = [
        "# Nestra v0.27 App Performance Paired Comparison",
        "",
        f"- **Overall A/B Verdict**: `{report['overall_verdict']}`",
        f"- **All Physical Verified**: `{report['all_physical_verified']}`",
        f"- **All 0.27 Release Targets Met**: `{report['all_release_targets_met']}`",
        f"- **Config**: min pairs `{report['config']['min_pairs']}`, max regression `{report['config']['max_regression_pct']}%`, bootstrap `{report['config']['bootstrap_iters']}` iters",
        "",
    ]

    def _fmt(v: Any, suffix: str = "") -> str:
        return "missing" if v is None else f"{v}{suffix}"

    for scen, res in report["scenarios"].items():
        b = res["baseline"] or {}
        c = res["candidate"] or {}
        comp = res["comparison"]
        g = res["guards"]
        lines.extend(
            [
                f"## Scenario `{scen}` — `{res['ab_verdict']}`",
                "",
                f"- **Source**: `{res['environment']['source']}` · **Valid pairs**: `{res['pairs']['valid']}/{res['pairs']['total']}` (unpaired: `{res['pairs']['unpaired']}`, order AB/BA: `{res['pairs']['order_counts']['AB']}/{res['pairs']['order_counts']['BA']}`)",
                f"- **p50**: `{_fmt(b.get('p50_ms'), ' ms')}` -> `{_fmt(c.get('p50_ms'), ' ms')}` (gain `{_fmt(comp['p50_gain_ms'], ' ms')}`, 95% CI `{comp['p50_gain_ci95_ms']}`)",
                f"- **p95**: `{_fmt(b.get('p95_ms'), ' ms')}` -> `{_fmt(c.get('p95_ms'), ' ms')}` (gain `{_fmt(comp['p95_gain_ms'], ' ms')}`, `{_fmt(comp['p95_reduction_pct'], '%')}`, 95% CI `{comp['p95_gain_ci95_ms']}`)",
                f"- **Guards**: physical=`{g['physical_device']['status']}`, functional=`{g['functional']['status']}`, memory=`{g['memory']['status']}`, energy=`{g['energy']['status']}`, hitches=`{g['hitches']['status']}`, other_latencies=`{g['other_latencies']['status']}`",
                f"- **Release targets met**: `{res['release_targets_met']}`",
            ]
        )
        if res["reasons"]:
            lines.append(f"- **Reasons**: `{', '.join(res['reasons'])}`")
        if res["missing_metrics"]:
            lines.append(f"- **Missing measurements**: `{', '.join(res['missing_metrics'])}`")
        if comp["phases_delta_ms"]:
            phase_str = ", ".join(f"{k}: {v:+.3f} ms" for k, v in comp["phases_delta_ms"].items())
            lines.append(f"- **Phase median delta**: {phase_str}")
        lines.append("")
    return "\n".join(lines)


def _build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="nestra_app_perf",
        description="Offline CLI comparing paired physical app performance observations against v0.27 gates.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_cmp = sub.add_parser("compare", help="Compare paired baseline vs candidate app observations (JSONL or JSON).")
    p_cmp.add_argument("--input", required=True, type=Path, help="Path to JSONL (one observation/pair per line) or JSON file.")
    p_cmp.add_argument("--scenario", default=None, help="Filter to a single scenario name.")
    p_cmp.add_argument("--min-pairs", type=int, default=MIN_ACCEPTANCE_PAIRS, help=f"Minimum valid pairs required (default {MIN_ACCEPTANCE_PAIRS}).")
    p_cmp.add_argument("--max-regression-pct", type=float, default=DEFAULT_MAX_REGRESSION_PCT, help=f"Max allowed degradation %% for memory/energy/hitches/secondary latencies (default {DEFAULT_MAX_REGRESSION_PCT}).")
    p_cmp.add_argument("--target-ms", type=float, default=None, help="Override absolute p95 target in ms.")
    p_cmp.add_argument("--bootstrap-iters", type=int, default=DEFAULT_BOOTSTRAP_ITERS, help=f"Paired bootstrap resamples for 95%% CI (default {DEFAULT_BOOTSTRAP_ITERS}).")
    p_cmp.add_argument("--seed", type=int, default=DEFAULT_BOOTSTRAP_SEED, help="Deterministic bootstrap RNG seed.")
    p_cmp.add_argument("--require-all-guards", action="store_true", help="Treat missing memory/energy/hitches as INCOMPLETE_EVIDENCE.")
    p_cmp.add_argument("--require-release-targets", action="store_true", help="With --fail-on-reject, also require all v0.27 release targets to pass.")
    p_cmp.add_argument("--fail-on-reject", action="store_true", help="Exit with code 2 if verdict is not ACCEPT (or release targets unmet when --require-release-targets).")
    p_cmp.add_argument("--json-out", type=Path, default=None, help="Optional path to write JSON report.")
    p_cmp.add_argument("--md-out", type=Path, default=None, help="Optional path to write Markdown report.")

    p_val = sub.add_parser("validate", help="Validate observation file schema and summarize completeness/sources.")
    p_val.add_argument("--input", required=True, type=Path)

    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    try:
        pairs_by_scenario, unpaired_counts = load_file(args.input)
        if args.command == "validate":
            summary = {}
            for scen, pairs in sorted(pairs_by_scenario.items()):
                all_obs = [p["baseline"] for p in pairs] + [p["candidate"] for p in pairs]
                source_label, phys_status = _summarize_source(all_obs)
                summary[scen] = {
                    "pairs": len(pairs),
                    "unpaired": unpaired_counts.get(scen, 0),
                    "source": source_label,
                    "physical_status": phys_status,
                    "has_memory": any(o["memory_mb"] is not None for o in all_obs),
                    "has_energy": any(o["energy"] is not None for o in all_obs),
                    "has_hitches": any(o["hitches_ms_per_min"] is not None for o in all_obs),
                    "missing_functional": sum(1 for o in all_obs if o["functional_ok"] is None),
                    "timeouts": sum(1 for o in all_obs if o["timed_out"]),
                    "skeleton_only": sum(1 for o in all_obs if o["skeleton_only"]),
                }
            out: dict[str, Any] = {"ok": True, "scenarios": summary}
            sys.stdout.write(json.dumps(out, indent=2, ensure_ascii=False) + "\n")
            return 0

        report = compare_observations(
            pairs_by_scenario,
            unpaired_counts=unpaired_counts,
            scenario_filter=args.scenario,
            min_pairs=args.min_pairs,
            max_regression_pct=args.max_regression_pct,
            target_ms=args.target_ms,
            bootstrap_iters=args.bootstrap_iters,
            seed=args.seed,
            require_all_guards=args.require_all_guards,
        )
        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if args.md_out is not None:
            args.md_out.parent.mkdir(parents=True, exist_ok=True)
            args.md_out.write_text(render_markdown(report), encoding="utf-8")
        sys.stdout.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")

        if args.fail_on_reject:
            if report["overall_verdict"] != "ACCEPT":
                return 2
            if args.require_release_targets and not report["all_release_targets_met"]:
                return 2
        return 0
    except (OSError, ValueError) as exc:
        sys.stderr.write(json.dumps({"ok": False, "error": str(exc)}) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
