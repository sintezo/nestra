#!/usr/bin/env python3
"""Nestra 0.28 token-vs-quality efficiency accounting and bounded policy hill climbing.

Pure Python standard-library module providing:
1. ``efficiency_snapshot(calls, trials, verified, policy)`` for live/journaled climb runs
   (compatible with ``nestra_climb._fold`` call/trial payloads and the 0.28 public contract).
2. Versioned, reversible work policies (``context_policy`` in ``full | balanced | compact``)
   with immutable test, independent-review, holdout, permission, and approval invariants.
3. Matched per-task paired evaluation with paired bootstrap 95% confidence intervals,
   PL/EN and 5-category stratification, critical/latency guardrails, role & author/reviewer
   breakdown, missing-telemetry/outage honesty, and search-cost breakeven economics.
4. Bounded hill climbing over versioned work policies on a dev search split followed by a
   single one-shot evaluation on a frozen disjoint >=300-task holdout split.
5. Machine-readable recommendations and human-readable EN/PL summaries with zero
   auto-deployment and zero fabricated model results.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

# ---------------------------------------------------------------------------
# Public constants & 0.28 empirical acceptance thresholds
# ---------------------------------------------------------------------------

SCHEMA_VERSION = "0.28"

CONTEXT_POLICIES = ("full", "balanced", "compact")
HANDOFF_CONCISENESS_LEVELS = ("full", "structured", "compact")
WORK_SPLIT_MODES = ("single", "staged", "parallel")

REQUIRED_LANGUAGES = ("PL", "EN")
REQUIRED_CATEGORIES = ("bugfix", "feature", "refactor", "tests", "planning")

# 0.28 acceptance thresholds from docs/vision/hill-climbing-027-028.md
MIN_HOLDOUT_TASKS = 300
TARGET_TOKEN_REDUCTION_PCT = 50.0
TARGET_FAIL_REDUCTION_PCT = 50.0
TARGET_MIN_PASS_RATE = 0.95
TARGET_MIN_FIRST_PASS_RATE = 0.90
TARGET_MONETARY_REDUCTION_PCT = 40.0
MAX_STRATUM_DROP_PP = 2.0
MAX_P95_LATENCY_INCREASE_PCT = 5.0

MANDATORY_GUARDS = (
    "permissions",
    "data_integrity",
    "negation",
    "approvals",
    "independent_review",
    "tests",
)

IMMUTABLE_POLICY_INVARIANTS = {
    "require_tests": True,
    "require_independent_review": True,
    "preserve_holdout_freeze": True,
    "preserve_permissions": True,
    "preserve_approvals": True,
}

# Failures that represent provider/infrastructure outages (block savings claims).
# Note: ``review_veto`` is an intentional quality gate, not a provider outage.
PROVIDER_FAILURE_CODES = frozenset({
    "provider_error",
    "idle_timeout",
    "wall_timeout",
    "timeout",
    "quota",
    "confirmation_denied",
    "interrupted",
    "infra",
    "network_error",
    "rate_limit",
    "crash",
})

REVIEW_ROLES = frozenset({"review", "final", "final_review", "reviewer", "audit", "challenge"})
AUTHOR_ROLES = frozenset({"propose", "author", "execute", "implement", "edit", "retry"})
COORDINATION_ROLES = frozenset({"plan", "coordinate", "orchestrate", "route"})

_ROLE_SORT_ORDER = {
    "plan": 0,
    "coordinate": 1,
    "propose": 2,
    "author": 3,
    "execute": 4,
    "retry": 5,
    "review": 6,
    "final": 7,
    "final_review": 8,
}

_MUTABLE_POLICY_KEYS = (
    "context_policy",
    "reuse_repo_state",
    "handoff_conciseness",
    "work_split",
    "author_order",
)

_MEASURED_PROVENANCE = frozenset({"measured"})


class HoldoutReplayError(ValueError):
    """Raised when attempting to re-evaluate an already consumed one-shot holdout."""


# ---------------------------------------------------------------------------
# Numeric, hashing, and extraction helpers
# ---------------------------------------------------------------------------

def _is_nonneg_int(value: Any) -> bool:
    return type(value) is int and 0 <= value < 10**15


def _is_nonneg_num(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0.0 <= value < 1e15


def _is_finite_num(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and abs(value) < 1e15


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(_canonical_json(obj).encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _percentile(values: Sequence[float], q: float) -> float | None:
    """Linear-interpolated percentile (type 7) on sorted finite values; q in [0, 1]."""
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    if n == 1:
        return float(ordered[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(ordered[lo])
    frac = pos - lo
    return float(ordered[lo] + frac * (ordered[hi] - ordered[lo]))


def _extract_call_tokens(call: Mapping[str, Any]) -> tuple[int | None, int | None, int | None, bool]:
    """Return ``(total_tokens, cached_tokens, reasoning_tokens, anomaly)``.

    Never double-counts ``cached_tokens`` or ``reasoning_tokens`` on top of
    ``tokens`` or ``input_tokens + output_tokens``.
    """
    raw_total = call.get("tokens")
    raw_in = call.get("input_tokens")
    raw_out = call.get("output_tokens")
    raw_cached = call.get("cached_tokens")
    raw_reasoning = call.get("reasoning_tokens")

    cached = raw_cached if _is_nonneg_int(raw_cached) else None
    reasoning = raw_reasoning if _is_nonneg_int(raw_reasoning) else None

    total: int | None = None
    if _is_nonneg_int(raw_total):
        total = raw_total
    elif _is_nonneg_int(raw_in) and _is_nonneg_int(raw_out):
        total = raw_in + raw_out

    anomaly = any(v is not None and not _is_nonneg_int(v)
                  for v in (raw_total, raw_in, raw_out, raw_cached, raw_reasoning))
    if total is not None and _is_nonneg_int(raw_in) and _is_nonneg_int(raw_out):
        anomaly |= total != raw_in + raw_out
    if cached is not None:
        if _is_nonneg_int(raw_in) and cached > raw_in:
            anomaly = True
        elif total is not None and cached > total:
            anomaly = True
    if reasoning is not None:
        if _is_nonneg_int(raw_out) and reasoning > raw_out:
            anomaly = True
        elif total is not None and reasoning > total:
            anomaly = True
    return None if anomaly else total, cached, reasoning, anomaly


def _extract_call_cost(call: Mapping[str, Any]) -> float | None:
    raw = call.get("cost_usd")
    return float(raw) if _is_nonneg_num(raw) else None


def _call_role(call: Mapping[str, Any]) -> str:
    raw = call.get("role") or call.get("stage") or "unknown"
    text = str(raw).strip()
    return text or "unknown"


def _call_author(call: Mapping[str, Any]) -> str:
    raw = call.get("author") or "unknown"
    text = str(raw).strip()
    return text or "unknown"


def _is_provider_failure(failure: Any) -> bool:
    if not failure:
        return False
    code = str(failure).strip().lower()
    if not code:
        return False
    if code == "review_veto":
        return False
    return code in PROVIDER_FAILURE_CODES or code.startswith("provider_") or code.endswith("_timeout")


def _role_sort_key(role: str, author: str) -> tuple[int, str, str]:
    return (_ROLE_SORT_ORDER.get(role, 99), role, author)


# ---------------------------------------------------------------------------
# 1. Public 0.28 ClimbSnapshot Efficiency Contract
# ---------------------------------------------------------------------------

def efficiency_snapshot(
    calls: Sequence[Mapping[str, Any]] | None,
    trials: Sequence[Mapping[str, Any]] | None,
    verified: bool,
    policy: str = "balanced",
) -> dict[str, Any]:
    """Produce the public 0.28 ``efficiency`` object from real ``_fold`` calls and trials.

    Contract fields:
      policy, calls, reported, tokens, known_tokens, cost_usd,
      tokens_per_success, verified_successes, by_role, points.

    Honesty guarantees:
      - Counts every call across all roles/stages (propose, review, final, retries, failures).
      - ``tokens`` is ``None`` unless every call reported valid tokens (and >=1 call exists).
      - ``cost_usd`` is ``None`` unless every call reported valid ``cost_usd`` (and >=1 call exists).
      - ``verified_successes`` is ``0`` whenever ``verified`` is not true, when no trial was
        kept, or when the latest ``final`` review call failed (no false successes).
      - ``tokens_per_success`` is ``None`` when ``verified_successes == 0`` or telemetry is incomplete.
    """
    call_list = [dict(c) for c in (calls or []) if isinstance(c, Mapping)]
    trial_list = [dict(t) for t in (trials or []) if isinstance(t, Mapping)]
    policy_str = str(policy).strip() if policy is not None else ""
    if not policy_str:
        policy_str = "balanced"

    total_calls = len(call_list)
    reported_calls = 0
    known_tokens = 0
    costs: list[float] = []
    all_costs_reported = total_calls > 0

    role_buckets: dict[tuple[str, str], dict[str, Any]] = {}
    calls_by_attempt: dict[int, list[int | None]] = {}
    last_final_failure: str | None = None
    saw_final = False

    for call in call_list:
        role = _call_role(call)
        author = _call_author(call)
        tok, _, _, _ = _extract_call_tokens(call)
        cost = _extract_call_cost(call)

        if tok is not None:
            reported_calls += 1
            known_tokens += tok
        if cost is not None:
            costs.append(cost)
        else:
            all_costs_reported = False

        if role in ("final", "final_review"):
            saw_final = True
            fail = call.get("failure")
            last_final_failure = str(fail) if fail else None

        attempt = call.get("attempt")
        if type(attempt) is int and attempt > 0:
            calls_by_attempt.setdefault(attempt, []).append(tok)

        key = (role, author)
        bucket = role_buckets.get(key)
        if bucket is None:
            bucket = {"role": role, "author": author, "calls": 0, "reported": 0, "_sum": 0}
            role_buckets[key] = bucket
        bucket["calls"] += 1
        if tok is not None:
            bucket["reported"] += 1
            bucket["_sum"] += tok

    tokens_complete = total_calls > 0 and reported_calls == total_calls
    total_tokens: int | None = known_tokens if tokens_complete else None
    total_cost: float | None = round(sum(costs), 6) if all_costs_reported else None

    # No false success: require verified truthy, at least one kept trial, and no failed final review.
    has_kept = any(str(t.get("outcome") or "") == "kept" for t in trial_list)
    final_failed = saw_final and last_final_failure is not None
    if type(verified) is bool:
        verified_successes = 1 if (verified and has_kept and not final_failed) else 0
    elif _is_nonneg_int(verified):
        verified_successes = verified if (verified > 0 and has_kept and not final_failed) else 0
    else:
        verified_successes = 0

    tokens_per_success: float | None = None
    if total_tokens is not None and verified_successes > 0:
        tokens_per_success = round(total_tokens / verified_successes, 3)

    by_role = []
    for (role, author) in sorted(role_buckets, key=lambda item: _role_sort_key(item[0], item[1])):
        bucket = role_buckets[(role, author)]
        role_tokens = bucket["_sum"] if (bucket["calls"] > 0 and bucket["reported"] == bucket["calls"]) else None
        by_role.append({
            "role": role,
            "author": author,
            "calls": bucket["calls"],
            "reported": bucket["reported"],
            "tokens": role_tokens,
        })

    points = []
    for index, trial in enumerate(trial_list, start=1):
        t_num = trial.get("trial")
        trial_id = t_num if (type(t_num) is int and t_num > 0) else index
        attempt_tokens = calls_by_attempt.get(trial_id)
        if attempt_tokens and all(x is not None for x in attempt_tokens):
            point_tokens: int | None = sum(x for x in attempt_tokens if x is not None)
        else:
            point_tokens = None
        raw_score = trial.get("score")
        score = float(raw_score) if _is_finite_num(raw_score) else None
        points.append({
            "trial": trial_id,
            "tokens": point_tokens,
            "score": score,
            "outcome": str(trial.get("outcome") or "unknown"),
            "author": str(trial.get("author") or "unknown"),
        })

    return {
        "policy": policy_str,
        "calls": total_calls,
        "reported": reported_calls,
        "tokens": total_tokens,
        "known_tokens": known_tokens,
        "cost_usd": total_cost,
        "tokens_per_success": tokens_per_success,
        "verified_successes": verified_successes,
        "by_role": by_role,
        "points": points,
    }


# ---------------------------------------------------------------------------
# 2. Versioned Work Policies & Immutable Invariant Enforcement
# ---------------------------------------------------------------------------

def validate_work_policy(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize a versioned work policy.

    Raises ``ValueError`` if any mutable knob is invalid or if the policy attempts
    to weaken immutable invariants (tests, review, holdout, permissions, approvals).
    """
    if not isinstance(raw, Mapping):
        raise ValueError("invalid_policy:must_be_object")

    policy_id = str(raw.get("policy_id") or "").strip()
    if not policy_id or len(policy_id) > 128:
        raise ValueError("invalid_policy:policy_id")

    version = raw.get("version", 1)
    if type(version) is not int or version < 1:
        raise ValueError("invalid_policy:version")

    context_policy = str(raw.get("context_policy") or "").strip()
    if context_policy not in CONTEXT_POLICIES:
        raise ValueError(f"invalid_policy:context_policy:{context_policy!r}")

    reuse_repo_state = raw.get("reuse_repo_state", False)
    if type(reuse_repo_state) is not bool:
        raise ValueError("invalid_policy:reuse_repo_state")

    handoff = str(raw.get("handoff_conciseness") or "structured").strip()
    if handoff not in HANDOFF_CONCISENESS_LEVELS:
        raise ValueError(f"invalid_policy:handoff_conciseness:{handoff!r}")

    work_split = str(raw.get("work_split") or "staged").strip()
    if work_split not in WORK_SPLIT_MODES:
        raise ValueError(f"invalid_policy:work_split:{work_split!r}")

    raw_order = raw.get("author_order", ["astra", "neon"])
    if (
        not isinstance(raw_order, list)
        or not raw_order
        or not all(isinstance(a, str) and a.strip() for a in raw_order)
    ):
        raise ValueError("invalid_policy:author_order")
    author_order = [a.strip() for a in raw_order]

    # Enforce immutable invariants: tests, review, holdout, permissions, approvals
    invariants_input = raw.get("invariants")
    if invariants_input is not None and not isinstance(invariants_input, Mapping):
        raise ValueError("immutable_policy_violation:invariants_type")
    for inv_key, expected in IMMUTABLE_POLICY_INVARIANTS.items():
        if inv_key in raw and raw[inv_key] is not expected:
            raise ValueError(f"immutable_policy_violation:{inv_key}")
        if isinstance(invariants_input, Mapping) and inv_key in invariants_input and invariants_input[inv_key] is not expected:
            raise ValueError(f"immutable_policy_violation:{inv_key}")
    # Also catch explicit skip/disable flags if supplied
    for forbidden_flag in ("skip_tests", "skip_review", "disable_review", "modify_holdout",
                           "bypass_permissions", "bypass_approvals", "auto_deploy"):
        if raw.get(forbidden_flag) is True:
            raise ValueError(f"immutable_policy_violation:{forbidden_flag}")

    parent_id_raw = raw.get("parent_id")
    parent_id = str(parent_id_raw).strip() if parent_id_raw is not None else None
    if parent_id == "":
        parent_id = None
    parent_version = raw.get("parent_version")
    if parent_version is not None and (type(parent_version) is not int or parent_version < 1):
        raise ValueError("invalid_policy:parent_version")

    normalized = {
        "policy_id": policy_id,
        "version": version,
        "parent_id": parent_id,
        "parent_version": parent_version,
        "context_policy": context_policy,
        "reuse_repo_state": reuse_repo_state,
        "handoff_conciseness": handoff,
        "work_split": work_split,
        "author_order": author_order,
        "invariants": dict(IMMUTABLE_POLICY_INVARIANTS),
        "notes": str(raw.get("notes") or "").strip(),
    }
    hash_payload = {k: normalized[k] for k in ("policy_id", "version", "parent_id", *_MUTABLE_POLICY_KEYS, "invariants")}
    normalized["policy_sha256"] = _canonical_sha256(hash_payload)
    if "policy_sha256" in raw and raw["policy_sha256"] is not None:
        if str(raw["policy_sha256"]) != normalized["policy_sha256"]:
            raise ValueError("invalid_policy:policy_sha256_mismatch")
    return normalized


def default_policies() -> list[dict[str, Any]]:
    """Return canonical versioned work policies spanning full, balanced, and compact."""
    return [
        validate_work_policy({
            "policy_id": "v027-full",
            "version": 1,
            "parent_id": None,
            "context_policy": "full",
            "reuse_repo_state": False,
            "handoff_conciseness": "full",
            "work_split": "staged",
            "author_order": ["astra", "neon"],
            "notes": "Stable 0.27 baseline policy with full source context.",
        }),
        validate_work_policy({
            "policy_id": "v028-balanced",
            "version": 2,
            "parent_id": "v027-full",
            "parent_version": 1,
            "context_policy": "balanced",
            "reuse_repo_state": True,
            "handoff_conciseness": "structured",
            "work_split": "staged",
            "author_order": ["astra", "neon"],
            "notes": "Balanced context selection with same-commit repo state reuse.",
        }),
        validate_work_policy({
            "policy_id": "v028-compact",
            "version": 3,
            "parent_id": "v028-balanced",
            "parent_version": 2,
            "context_policy": "compact",
            "reuse_repo_state": True,
            "handoff_conciseness": "compact",
            "work_split": "staged",
            "author_order": ["astra", "neon"],
            "notes": "Compact context and concise handoffs with intact review and test gates.",
        }),
    ]


def diff_policies(base: Mapping[str, Any], candidate: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Return exact differences across mutable policy knobs."""
    changes: dict[str, dict[str, Any]] = {}
    for key in _MUTABLE_POLICY_KEYS:
        if base.get(key) != candidate.get(key):
            changes[key] = {"from": base.get(key), "to": candidate.get(key)}
    return changes


def policy_edit_distance(a: Mapping[str, Any], b: Mapping[str, Any]) -> int:
    return len(diff_policies(a, b))


class PolicyRegistry:
    """In-memory versioned policy catalog with explicit rollback lookup."""

    def __init__(self, policies: Sequence[Mapping[str, Any]] = ()) -> None:
        self._policies: dict[str, dict[str, Any]] = {}
        for item in policies:
            self.register(item)

    def register(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        policy = validate_work_policy(raw)
        pid = policy["policy_id"]
        if pid in self._policies:
            raise ValueError(f"duplicate_policy_id:{pid}")
        self._policies[pid] = policy
        return policy

    def get(self, policy_id: str) -> dict[str, Any]:
        if policy_id not in self._policies:
            raise KeyError(f"unknown_policy:{policy_id}")
        return dict(self._policies[policy_id])

    def all(self) -> list[dict[str, Any]]:
        return [dict(p) for p in self._policies.values()]

    def rollback_chain(self, policy_id: str) -> list[str]:
        """Return ordered rollback targets starting from ``policy_id`` back to root."""
        chain: list[str] = []
        seen: set[str] = set()
        curr: str | None = policy_id
        while curr is not None and curr not in seen and curr in self._policies:
            chain.append(curr)
            seen.add(curr)
            curr = self._policies[curr].get("parent_id")
        return chain


# ---------------------------------------------------------------------------
# 3. Per-Task Evidence Normalization, Accounting & Stratification
# ---------------------------------------------------------------------------

def _normalize_language(raw: Any) -> str:
    text = str(raw or "").strip().upper()
    if not text:
        raise ValueError("invalid_task:missing_language")
    return text


def _normalize_category(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    aliases = {
        "fix": "bugfix",
        "bug": "bugfix",
        "bug_fix": "bugfix",
        "naprawa": "bugfix",
        "naprawy": "bugfix",
        "feat": "feature",
        "new_feature": "feature",
        "nowa_funkcja": "feature",
        "nowe_funkcje": "feature",
        "refactoring": "refactor",
        "refaktoryzacja": "refactor",
        "refaktoryzacje": "refactor",
        "test": "tests",
        "testy": "tests",
        "plan": "planning",
        "planowanie": "planning",
    }
    normalized = aliases.get(text, text)
    if not normalized:
        raise ValueError("invalid_task:missing_category")
    return normalized


def normalize_task_run(
    task_meta: Mapping[str, Any],
    run: Mapping[str, Any],
    policy_id: str,
) -> dict[str, Any]:
    """Normalize a single task execution under ``policy_id`` with strict honesty rules."""
    task_id = str(task_meta.get("task_id") or "").strip()
    if not task_id:
        raise ValueError("invalid_task:missing_task_id")
    language = _normalize_language(task_meta.get("language"))
    category = _normalize_category(task_meta.get("category"))
    project = str(task_meta.get("project") or "default").strip() or "default"

    raw_calls = run.get("calls")
    if raw_calls is None:
        raw_calls = []
    if not isinstance(raw_calls, list):
        raise ValueError(f"invalid_run:{task_id}:{policy_id}:calls_must_be_list")

    calls_norm: list[dict[str, Any]] = []
    tokens_complete = len(raw_calls) > 0
    cost_complete = len(raw_calls) > 0
    known_tokens = 0
    known_cost = 0.0
    cached_tokens = 0
    cached_reported = 0
    reasoning_tokens = 0
    reasoning_reported = 0
    token_anomalies = 0
    provider_failure_calls = 0
    review_veto_calls = 0
    propose_calls = 0
    failure_counts: dict[str, int] = {}

    for raw_call in raw_calls:
        if not isinstance(raw_call, Mapping):
            raise ValueError(f"invalid_run:{task_id}:{policy_id}:call_must_be_object")
        role = _call_role(raw_call)
        author = _call_author(raw_call)
        tok, cached, reasoning, anomaly = _extract_call_tokens(raw_call)
        cost = _extract_call_cost(raw_call)
        fail_raw = raw_call.get("failure")
        failure = str(fail_raw).strip() if fail_raw else None
        if failure == "":
            failure = None

        if tok is not None:
            known_tokens += tok
        else:
            tokens_complete = False

        if cost is not None:
            known_cost += cost
        else:
            cost_complete = False

        if cached is not None:
            cached_tokens += cached
            cached_reported += 1
        if reasoning is not None:
            reasoning_tokens += reasoning
            reasoning_reported += 1
        if anomaly:
            token_anomalies += 1

        if failure:
            failure_counts[failure] = failure_counts.get(failure, 0) + 1
            if failure == "review_veto":
                review_veto_calls += 1
            elif _is_provider_failure(failure):
                provider_failure_calls += 1

        if role in AUTHOR_ROLES:
            propose_calls += 1

        calls_norm.append({
            "role": role,
            "author": author,
            "tokens": tok,
            "cached_tokens": cached,
            "reasoning_tokens": reasoning,
            "cost_usd": cost,
            "elapsed_s": float(raw_call["elapsed_s"]) if _is_nonneg_num(raw_call.get("elapsed_s")) else None,
            "failure": failure,
        })

    # Guard evaluation
    guard_failures: list[str] = []
    raw_gf = run.get("guard_failures")
    if isinstance(raw_gf, list):
        for item in raw_gf:
            text = str(item).strip()
            if text and text not in guard_failures:
                guard_failures.append(text)
    raw_guards = run.get("guards")
    if isinstance(raw_guards, Mapping):
        for guard_name, ok in raw_guards.items():
            if ok is False:
                name = str(guard_name).strip()
                if name and name not in guard_failures:
                    guard_failures.append(name)
    if run.get("critical_regression") is True and "critical_regression" not in guard_failures:
        guard_failures.append("critical_regression")

    # Task-level provider outage flag
    if run.get("provider_failure") is True and provider_failure_calls == 0:
        provider_failure_calls = 1
        failure_counts["provider_error"] = failure_counts.get("provider_error", 0) + 1

    # Strict acceptance and first-pass enforcement (no false success!)
    raw_accepted = run.get("accepted", run.get("passed", False))
    for key in ("first_pass", "accepted", "passed", "critical_regression", "provider_failure",
                "owner_intervention", "returned_to_author"):
        if key in run and type(run[key]) is not bool:
            raise ValueError(f"invalid_run:{task_id}:{policy_id}:expected_boolean:{key}")
    guards_reported = isinstance(raw_guards, Mapping) and all(
        type(raw_guards.get(name)) is bool for name in MANDATORY_GUARDS
    )
    accepted = raw_accepted and not guard_failures
    false_success_blocked = raw_accepted and not accepted

    raw_first_pass = bool(run.get("first_pass", False))
    returned_to_author = bool(run.get("returned_to_author", False)) or review_veto_calls > 0 or propose_calls > 1
    owner_intervention = bool(run.get("owner_intervention", False))
    first_pass = raw_first_pass and accepted and not returned_to_author and not owner_intervention

    # End-to-end latency
    raw_elapsed = run.get("elapsed_s")
    if _is_nonneg_num(raw_elapsed):
        elapsed_s: float | None = float(raw_elapsed)
    elif calls_norm and all(c["elapsed_s"] is not None for c in calls_norm):
        elapsed_s = round(sum(c["elapsed_s"] for c in calls_norm if c["elapsed_s"] is not None), 6)
    else:
        elapsed_s = None

    return {
        "task_id": task_id,
        "language": language,
        "category": category,
        "project": project,
        "policy_id": policy_id,
        "accepted": accepted,
        "first_pass": first_pass,
        "false_success_blocked": false_success_blocked,
        "guards_reported": guards_reported,
        "guard_failures": guard_failures,
        "elapsed_s": elapsed_s,
        "calls": calls_norm,
        "call_count": len(calls_norm),
        "reported_token_calls": sum(1 for c in calls_norm if c["tokens"] is not None),
        "reported_cost_calls": sum(1 for c in calls_norm if c["cost_usd"] is not None),
        "tokens": known_tokens if tokens_complete else None,
        "known_tokens": known_tokens,
        "cost_usd": round(known_cost, 6) if cost_complete else None,
        "known_cost_usd": round(known_cost, 6),
        "cached_tokens": cached_tokens,
        "cached_reported_calls": cached_reported,
        "reasoning_tokens": reasoning_tokens,
        "reasoning_reported_calls": reasoning_reported,
        "token_anomalies": token_anomalies,
        "provider_failure_calls": provider_failure_calls,
        "review_veto_calls": review_veto_calls,
        "failure_counts": failure_counts,
    }


def summarize_policy_runs(runs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate normalized per-task runs for one policy into complete metrics & breakdowns."""
    total_tasks = len(runs)
    accepted_tasks = sum(1 for r in runs if r["accepted"])
    failed_tasks = total_tasks - accepted_tasks
    first_pass_tasks = sum(1 for r in runs if r["first_pass"])
    guard_failure_tasks = sum(1 for r in runs if r["guard_failures"])
    false_success_blocked_tasks = sum(1 for r in runs if r["false_success_blocked"])

    total_calls = sum(r["call_count"] for r in runs)
    reported_token_calls = sum(r["reported_token_calls"] for r in runs)
    reported_cost_calls = sum(r["reported_cost_calls"] for r in runs)
    known_tokens = sum(r["known_tokens"] for r in runs)
    known_cost = sum(r["known_cost_usd"] for r in runs)

    all_tokens_complete = total_tasks > 0 and all(r["tokens"] is not None for r in runs)
    all_costs_complete = total_tasks > 0 and all(r["cost_usd"] is not None for r in runs)
    total_tokens: int | None = known_tokens if all_tokens_complete else None
    total_cost: float | None = round(known_cost, 6) if all_costs_complete else None

    tokens_per_success = (
        round(total_tokens / accepted_tasks, 3)
        if (total_tokens is not None and accepted_tasks > 0)
        else None
    )
    cost_per_success_usd = (
        round(total_cost / accepted_tasks, 6)
        if (total_cost is not None and accepted_tasks > 0)
        else None
    )

    latencies = [r["elapsed_s"] for r in runs if r["elapsed_s"] is not None]
    latency_complete = total_tasks > 0 and len(latencies) == total_tasks
    p50_s = round(_percentile(latencies, 0.50), 4) if latency_complete and latencies else None
    p95_s = round(_percentile(latencies, 0.95), 4) if latency_complete and latencies else None

    provider_failure_calls = sum(r["provider_failure_calls"] for r in runs)
    provider_failure_tasks = sum(1 for r in runs if r["provider_failure_calls"] > 0)
    review_veto_calls = sum(r["review_veto_calls"] for r in runs)
    token_anomalies = sum(r["token_anomalies"] for r in runs)

    cached_tokens = sum(r["cached_tokens"] for r in runs)
    cached_reported_calls = sum(r["cached_reported_calls"] for r in runs)
    reasoning_tokens = sum(r["reasoning_tokens"] for r in runs)
    reasoning_reported_calls = sum(r["reasoning_reported_calls"] for r in runs)

    failure_breakdown: dict[str, int] = {}
    guard_failure_breakdown: dict[str, int] = {}
    role_buckets: dict[tuple[str, str], dict[str, Any]] = {}
    role_only_buckets: dict[str, dict[str, Any]] = {}

    author_calls = 0
    author_reported = 0
    author_known_tokens = 0
    reviewer_calls = 0
    reviewer_reported = 0
    reviewer_known_tokens = 0
    coordination_calls = 0
    coordination_reported = 0
    coordination_known_tokens = 0
    other_calls = 0
    other_reported = 0
    other_known_tokens = 0

    for run in runs:
        for code, count in run["failure_counts"].items():
            failure_breakdown[code] = failure_breakdown.get(code, 0) + count
        for gf in run["guard_failures"]:
            guard_failure_breakdown[gf] = guard_failure_breakdown.get(gf, 0) + 1
        for call in run["calls"]:
            role = call["role"]
            author = call["author"]
            tok = call["tokens"]
            cost = call["cost_usd"]
            fail = call["failure"]

            for container, key in ((role_buckets, (role, author)), (role_only_buckets, role)):
                b = container.get(key)
                if b is None:
                    b = {
                        "calls": 0,
                        "reported": 0,
                        "known_tokens": 0,
                        "cost_reported": 0,
                        "known_cost_usd": 0.0,
                        "cached_tokens": 0,
                        "reasoning_tokens": 0,
                        "provider_failures": 0,
                        "review_vetoes": 0,
                    }
                    container[key] = b
                b["calls"] += 1
                if tok is not None:
                    b["reported"] += 1
                    b["known_tokens"] += tok
                if cost is not None:
                    b["cost_reported"] += 1
                    b["known_cost_usd"] += cost
                if call["cached_tokens"] is not None:
                    b["cached_tokens"] += call["cached_tokens"]
                if call["reasoning_tokens"] is not None:
                    b["reasoning_tokens"] += call["reasoning_tokens"]
                if fail == "review_veto":
                    b["review_vetoes"] += 1
                elif _is_provider_failure(fail):
                    b["provider_failures"] += 1

            if role in REVIEW_ROLES:
                reviewer_calls += 1
                if tok is not None:
                    reviewer_reported += 1
                    reviewer_known_tokens += tok
            elif role in AUTHOR_ROLES:
                author_calls += 1
                if tok is not None:
                    author_reported += 1
                    author_known_tokens += tok
            elif role in COORDINATION_ROLES:
                coordination_calls += 1
                if tok is not None:
                    coordination_reported += 1
                    coordination_known_tokens += tok
            else:
                other_calls += 1
                if tok is not None:
                    other_reported += 1
                    other_known_tokens += tok

    def _finalize_bucket(extra: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
        complete_tok = b["calls"] > 0 and b["reported"] == b["calls"]
        complete_cost = b["calls"] > 0 and b["cost_reported"] == b["calls"]
        tok_val = b["known_tokens"] if complete_tok else None
        share = (
            round(tok_val / total_tokens, 4)
            if (tok_val is not None and total_tokens and total_tokens > 0)
            else None
        )
        return {
            **extra,
            "calls": b["calls"],
            "reported": b["reported"],
            "tokens": tok_val,
            "known_tokens": b["known_tokens"],
            "token_share": share,
            "cost_usd": round(b["known_cost_usd"], 6) if complete_cost else None,
            "cached_tokens": b["cached_tokens"],
            "reasoning_tokens": b["reasoning_tokens"],
            "provider_failures": b["provider_failures"],
            "review_vetoes": b["review_vetoes"],
        }

    by_role_author = [
        _finalize_bucket({"role": role, "author": author}, role_buckets[(role, author)])
        for (role, author) in sorted(role_buckets, key=lambda item: _role_sort_key(item[0], item[1]))
    ]
    by_role = [
        _finalize_bucket({"role": role}, role_only_buckets[role])
        for role in sorted(role_only_buckets, key=lambda r: _role_sort_key(r, ""))
    ]

    def _contrib(calls_n: int, rep_n: int, known_n: int) -> dict[str, Any]:
        tok_val = known_n if (calls_n > 0 and rep_n == calls_n) else (0 if calls_n == 0 else None)
        share = (
            round(tok_val / total_tokens, 4)
            if (tok_val is not None and total_tokens and total_tokens > 0)
            else (0.0 if calls_n == 0 and total_tokens else None)
        )
        return {
            "calls": calls_n,
            "reported": rep_n,
            "tokens": tok_val,
            "known_tokens": known_n,
            "token_share": share,
        }

    pass_rate = round(accepted_tasks / total_tasks, 6) if total_tasks > 0 else 0.0
    fail_rate = round(failed_tasks / total_tasks, 6) if total_tasks > 0 else 0.0
    first_pass_rate = round(first_pass_tasks / total_tasks, 6) if total_tasks > 0 else 0.0
    token_coverage = round(reported_token_calls / total_calls, 6) if total_calls > 0 else 0.0
    cost_coverage = round(reported_cost_calls / total_calls, 6) if total_calls > 0 else 0.0
    latency_coverage = round(len(latencies) / total_tasks, 6) if total_tasks > 0 else 0.0

    return {
        "tasks": total_tasks,
        "accepted": accepted_tasks,
        "failed": failed_tasks,
        "pass_rate": pass_rate,
        "fail_rate": fail_rate,
        "first_pass": first_pass_tasks,
        "first_pass_rate": first_pass_rate,
        "guard_failure_tasks": guard_failure_tasks,
        "guard_failure_breakdown": dict(sorted(guard_failure_breakdown.items())),
        "false_success_blocked_tasks": false_success_blocked_tasks,
        "calls": total_calls,
        "reported_token_calls": reported_token_calls,
        "reported_cost_calls": reported_cost_calls,
        "token_coverage": token_coverage,
        "cost_coverage": cost_coverage,
        "latency_coverage": latency_coverage,
        "tokens": total_tokens,
        "known_tokens": known_tokens,
        "tokens_per_success": tokens_per_success,
        "cost_usd": total_cost,
        "known_cost_usd": round(known_cost, 6),
        "cost_per_success_usd": cost_per_success_usd,
        "separate_token_components": {
            "note": "Reported separately; never added on top of total tokens.",
            "cached_tokens": cached_tokens,
            "cached_reported_calls": cached_reported_calls,
            "reasoning_tokens": reasoning_tokens,
            "reasoning_reported_calls": reasoning_reported_calls,
            "anomalies": token_anomalies,
        },
        "latency_s": {
            "p50": p50_s,
            "p95": p95_s,
            "complete": latency_complete,
        },
        "failures": {
            "provider_failure_calls": provider_failure_calls,
            "provider_failure_tasks": provider_failure_tasks,
            "provider_failure_call_share": round(provider_failure_calls / total_calls, 6) if total_calls > 0 else 0.0,
            "provider_failure_task_share": round(provider_failure_tasks / total_tasks, 6) if total_tasks > 0 else 0.0,
            "review_veto_calls": review_veto_calls,
            "by_code": dict(sorted(failure_breakdown.items())),
        },
        "by_role": by_role,
        "by_role_author": by_role_author,
        "contribution": {
            "author": _contrib(author_calls, author_reported, author_known_tokens),
            "reviewer": {**_contrib(reviewer_calls, reviewer_reported, reviewer_known_tokens), "vetoes": review_veto_calls},
            "coordination": _contrib(coordination_calls, coordination_reported, coordination_known_tokens),
            "other": _contrib(other_calls, other_reported, other_known_tokens),
            "provider_failure_call_share": round(provider_failure_calls / total_calls, 6) if total_calls > 0 else 0.0,
            "agent_ranking_omitted": True,
            "agent_ranking_reason": "Agents executing different tasks/roles are never ranked against each other.",
        },
    }


# ---------------------------------------------------------------------------
# 4. Paired Bootstrap 95% Confidence Intervals
# ---------------------------------------------------------------------------

def paired_bootstrap_ci(
    base_runs: Sequence[Mapping[str, Any]],
    cand_runs: Sequence[Mapping[str, Any]],
    *,
    n_resamples: int = 2000,
    seed: int = 20261220,
    confidence: float = 0.95,
) -> dict[str, Any]:
    """Compute paired bootstrap confidence intervals by resampling matched task pairs."""
    n = len(base_runs)
    if n != len(cand_runs):
        raise ValueError("unequal_pair_lengths")
    if n == 0 or n_resamples < 1:
        return {
            "resamples": 0,
            "confidence": confidence,
            "seed": seed,
            "tokens_per_success_reduction_pct": None,
            "tokens_per_success_delta": None,
            "pass_rate_delta_pp": None,
            "fail_rate_reduction_pct": None,
            "first_pass_delta_pp": None,
            "cost_per_success_reduction_pct": None,
            "p95_latency_change_pct": None,
        }

    rng = random.Random(seed)
    alpha = (1.0 - confidence) / 2.0
    lo_q, hi_q = alpha, 1.0 - alpha

    tokens_ready = all(r["tokens"] is not None for r in base_runs) and all(r["tokens"] is not None for r in cand_runs)
    cost_ready = all(r["cost_usd"] is not None for r in base_runs) and all(r["cost_usd"] is not None for r in cand_runs)
    latency_ready = all(r["elapsed_s"] is not None for r in base_runs) and all(r["elapsed_s"] is not None for r in cand_runs)

    b_ok = [1 if r["accepted"] else 0 for r in base_runs]
    c_ok = [1 if r["accepted"] else 0 for r in cand_runs]
    b_fp = [1 if r["first_pass"] else 0 for r in base_runs]
    c_fp = [1 if r["first_pass"] else 0 for r in cand_runs]
    b_tok = [int(r["tokens"]) for r in base_runs] if tokens_ready else []
    c_tok = [int(r["tokens"]) for r in cand_runs] if tokens_ready else []
    b_cost = [float(r["cost_usd"]) for r in base_runs] if cost_ready else []
    c_cost = [float(r["cost_usd"]) for r in cand_runs] if cost_ready else []
    b_lat = [float(r["elapsed_s"]) for r in base_runs] if latency_ready else []
    c_lat = [float(r["elapsed_s"]) for r in cand_runs] if latency_ready else []

    tps_red: list[float] = []
    tps_delta: list[float] = []
    tps_degen = 0
    pass_delta_pp: list[float] = []
    fail_red_pct: list[float] = []
    fail_degen = 0
    fp_delta_pp: list[float] = []
    cps_red: list[float] = []
    cps_degen = 0
    p95_chg: list[float] = []
    p95_degen = 0

    randrange = rng.randrange
    for _ in range(n_resamples):
        idxs = [randrange(n) for _ in range(n)]
        sb_ok = 0
        sc_ok = 0
        sb_fp = 0
        sc_fp = 0
        for i in idxs:
            sb_ok += b_ok[i]
            sc_ok += c_ok[i]
            sb_fp += b_fp[i]
            sc_fp += c_fp[i]

        pass_delta_pp.append(((sc_ok - sb_ok) / n) * 100.0)
        fp_delta_pp.append(((sc_fp - sb_fp) / n) * 100.0)

        sb_fail = n - sb_ok
        sc_fail = n - sc_ok
        if sb_fail > 0:
            fail_red_pct.append((1.0 - (sc_fail / sb_fail)) * 100.0)
        else:
            fail_degen += 1

        if tokens_ready:
            sb_t = 0
            sc_t = 0
            for i in idxs:
                sb_t += b_tok[i]
                sc_t += c_tok[i]
            if sb_ok > 0 and sc_ok > 0 and sb_t > 0:
                btps = sb_t / sb_ok
                ctps = sc_t / sc_ok
                tps_red.append((1.0 - (ctps / btps)) * 100.0)
                tps_delta.append(ctps - btps)
            else:
                tps_degen += 1

        if cost_ready:
            sb_c = 0.0
            sc_c = 0.0
            for i in idxs:
                sb_c += b_cost[i]
                sc_c += c_cost[i]
            if sb_ok > 0 and sc_ok > 0 and sb_c > 0.0:
                bcps = sb_c / sb_ok
                ccps = sc_c / sc_ok
                cps_red.append((1.0 - (ccps / bcps)) * 100.0)
            else:
                cps_degen += 1

        if latency_ready:
            bl = sorted(b_lat[i] for i in idxs)
            cl = sorted(c_lat[i] for i in idxs)
            pos = 0.95 * (n - 1)
            lo_i = int(math.floor(pos))
            hi_i = int(math.ceil(pos))
            frac = pos - lo_i
            bp95 = bl[lo_i] + frac * (bl[hi_i] - bl[lo_i])
            cp95 = cl[lo_i] + frac * (cl[hi_i] - cl[lo_i])
            if bp95 > 0.0:
                p95_chg.append(((cp95 / bp95) - 1.0) * 100.0)
            else:
                p95_degen += 1

    def _ci_box(samples: list[float], degenerate: int = 0) -> dict[str, Any] | None:
        if not samples or degenerate > 0:
            return None if not samples else {
                "low": round(_percentile(samples, lo_q) or 0.0, 4),
                "high": round(_percentile(samples, hi_q) or 0.0, 4),
                "excludes_zero_positive": False,
                "excludes_zero_negative": False,
                "degenerate_replicates": degenerate,
                "valid": False,
            }
        lo = round(_percentile(samples, lo_q) or 0.0, 4)
        hi = round(_percentile(samples, hi_q) or 0.0, 4)
        return {
            "low": lo,
            "high": hi,
            "excludes_zero_positive": lo > 0.0,
            "excludes_zero_negative": hi < 0.0,
            "degenerate_replicates": 0,
            "valid": True,
        }

    return {
        "resamples": n_resamples,
        "confidence": confidence,
        "seed": seed,
        "tokens_per_success_reduction_pct": _ci_box(tps_red, tps_degen) if tokens_ready else None,
        "tokens_per_success_delta": _ci_box(tps_delta, tps_degen) if tokens_ready else None,
        "pass_rate_delta_pp": _ci_box(pass_delta_pp),
        "fail_rate_reduction_pct": _ci_box(fail_red_pct, fail_degen),
        "first_pass_delta_pp": _ci_box(fp_delta_pp),
        "cost_per_success_reduction_pct": _ci_box(cps_red, cps_degen) if cost_ready else None,
        "p95_latency_change_pct": _ci_box(p95_chg, p95_degen) if latency_ready else None,
    }


# ---------------------------------------------------------------------------
# 5. Matched Paired Split Loader & Stratified Comparison
# ---------------------------------------------------------------------------

def extract_matched_pairs(
    split_records: Sequence[Mapping[str, Any]],
    base_policy_id: str,
    cand_policy_id: str,
    *,
    project: str | None = None,
    category: str | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    """Extract matched per-task pairs for ``(base_policy_id, cand_policy_id)``.

    Each record in ``split_records`` has:
      ``{task_id, language, category, project?, runs: {policy_id: run_dict, ...},
         execution_order?, blind_review?}``
    """
    seen_ids: set[str] = set()
    base_runs: list[dict[str, Any]] = []
    cand_runs: list[dict[str, Any]] = []
    missing_base_tasks: list[str] = []
    missing_cand_tasks: list[str] = []
    order_counts: dict[str, int] = {"AB": 0, "BA": 0, "unspecified": 0}
    blind_review_flags: list[bool] = []

    norm_lang_filter = _normalize_language(language) if language else None
    norm_cat_filter = _normalize_category(category) if category else None
    norm_proj_filter = project.strip() if project else None

    total_tasks_in_scope = 0
    for rec in split_records:
        if not isinstance(rec, Mapping):
            raise ValueError("invalid_dataset:task_record_must_be_object")
        task_id = str(rec.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("invalid_dataset:missing_task_id")
        if task_id in seen_ids:
            raise ValueError(f"invalid_dataset:duplicate_task_id:{task_id}")
        seen_ids.add(task_id)

        task_lang = _normalize_language(rec.get("language"))
        task_cat = _normalize_category(rec.get("category"))
        task_proj = str(rec.get("project") or "default").strip() or "default"

        if norm_lang_filter and task_lang != norm_lang_filter:
            continue
        if norm_cat_filter and task_cat != norm_cat_filter:
            continue
        if norm_proj_filter and task_proj != norm_proj_filter:
            continue

        total_tasks_in_scope += 1
        runs_map = rec.get("runs")
        if not isinstance(runs_map, Mapping):
            missing_base_tasks.append(task_id)
            missing_cand_tasks.append(task_id)
            continue

        b_raw = runs_map.get(base_policy_id)
        c_raw = runs_map.get(cand_policy_id)
        if not isinstance(b_raw, Mapping):
            missing_base_tasks.append(task_id)
        if not isinstance(c_raw, Mapping):
            missing_cand_tasks.append(task_id)
        if not isinstance(b_raw, Mapping) or not isinstance(c_raw, Mapping):
            continue

        base_runs.append(normalize_task_run(rec, b_raw, base_policy_id))
        cand_runs.append(normalize_task_run(rec, c_raw, cand_policy_id))

        order = str(rec.get("execution_order") or "").strip().upper()
        if order in ("AB", "BA"):
            order_counts[order] += 1
        else:
            order_counts["unspecified"] += 1

        if "blind_review" in rec:
            blind_review_flags.append(rec["blind_review"] is True)

    return {
        "total_tasks": total_tasks_in_scope,
        "matched_tasks": len(base_runs),
        "missing_base_tasks": missing_base_tasks,
        "missing_cand_tasks": missing_cand_tasks,
        "pairing_complete": total_tasks_in_scope > 0 and len(base_runs) == total_tasks_in_scope,
        "execution_order": order_counts,
        "blind_review_all_true": bool(blind_review_flags) and all(blind_review_flags),
        "blind_review_reported": len(blind_review_flags),
        "base_runs": base_runs,
        "cand_runs": cand_runs,
    }


def _stratified_comparison(
    base_runs: Sequence[Mapping[str, Any]],
    cand_runs: Sequence[Mapping[str, Any]],
    key_name: str,
    required_keys: Sequence[str] = (),
) -> dict[str, Any]:
    groups: dict[str, tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]] = {}
    for b, c in zip(base_runs, cand_runs):
        val = str(b[key_name])
        pair = groups.setdefault(val, ([], []))
        pair[0].append(b)
        pair[1].append(c)

    strata: dict[str, dict[str, Any]] = {}
    regressions: list[dict[str, Any]] = []
    for key in sorted(groups):
        b_list, c_list = groups[key]
        b_sum = summarize_policy_runs(b_list)
        c_sum = summarize_policy_runs(c_list)
        delta_pp = round((c_sum["pass_rate"] - b_sum["pass_rate"]) * 100.0, 4)
        tok_red_pct = None
        if (
            b_sum["tokens_per_success"] is not None
            and c_sum["tokens_per_success"] is not None
            and b_sum["tokens_per_success"] > 0
        ):
            tok_red_pct = round((1.0 - c_sum["tokens_per_success"] / b_sum["tokens_per_success"]) * 100.0, 4)
        regressed = delta_pp < -(MAX_STRATUM_DROP_PP + 1e-9)
        entry = {
            "tasks": len(b_list),
            "baseline_accepted": b_sum["accepted"],
            "candidate_accepted": c_sum["accepted"],
            "baseline_pass_rate": b_sum["pass_rate"],
            "candidate_pass_rate": c_sum["pass_rate"],
            "pass_rate_delta_pp": delta_pp,
            "baseline_first_pass_rate": b_sum["first_pass_rate"],
            "candidate_first_pass_rate": c_sum["first_pass_rate"],
            "baseline_tokens_per_success": b_sum["tokens_per_success"],
            "candidate_tokens_per_success": c_sum["tokens_per_success"],
            "tokens_per_success_reduction_pct": tok_red_pct,
            "candidate_guard_failures": c_sum["guard_failure_tasks"],
            "regressed_over_2pp": regressed,
        }
        strata[key] = entry
        if regressed:
            regressions.append({"stratum": key, "pass_rate_delta_pp": delta_pp, "tasks": len(b_list)})

    missing_required = [k for k in required_keys if k not in groups]
    counts = [len(groups[k][0]) for k in required_keys if k in groups]
    balanced = (
        not missing_required
        and len(counts) == len(required_keys)
        and (max(counts) - min(counts) <= 1 if counts else False)
    )
    return {
        "strata": strata,
        "missing_required": missing_required,
        "balanced": balanced if required_keys else True,
        "regressions": regressions,
    }


def evaluate_paired_comparison(
    split_records: Sequence[Mapping[str, Any]],
    base_policy: Mapping[str, Any],
    cand_policy: Mapping[str, Any],
    *,
    split_name: str = "holdout",
    require_holdout_gates: bool = True,
    diagnostic_only: bool = False,
    min_holdout_tasks: int = MIN_HOLDOUT_TASKS,
    bootstrap_resamples: int = 2000,
    seed: int = 20261220,
    search_tokens: int | None = None,
    search_cost_usd: float | None = None,
    provenance: str = "measured",
    project: str | None = None,
    category: str | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    """Evaluate matched paired evidence for ``cand_policy`` against ``base_policy``.

    Computes all 0.28 metrics, 95% paired bootstrap CIs, critical/stratum/latency
    guardrails, role & author/reviewer breakdowns, missing-data/outage flags,
    and search-cost breakeven economics.
    """
    base_pol = validate_work_policy(base_policy)
    cand_pol = validate_work_policy(cand_policy)

    extracted = extract_matched_pairs(
        split_records,
        base_pol["policy_id"],
        cand_pol["policy_id"],
        project=project,
        category=category,
        language=language,
    )
    base_runs = extracted["base_runs"]
    cand_runs = extracted["cand_runs"]

    base_summary = summarize_policy_runs(base_runs)
    cand_summary = summarize_policy_runs(cand_runs)
    ci = paired_bootstrap_ci(base_runs, cand_runs, n_resamples=bootstrap_resamples, seed=seed)

    by_language = _stratified_comparison(base_runs, cand_runs, "language", REQUIRED_LANGUAGES)
    by_category = _stratified_comparison(base_runs, cand_runs, "category", REQUIRED_CATEGORIES)
    by_project = _stratified_comparison(base_runs, cand_runs, "project")

    # Point-estimate deltas
    base_tps = base_summary["tokens_per_success"]
    cand_tps = cand_summary["tokens_per_success"]
    tps_reduction_pct: float | None = None
    tps_savings_per_accepted: float | None = None
    if base_tps is not None and cand_tps is not None and base_tps > 0:
        tps_reduction_pct = round((1.0 - cand_tps / base_tps) * 100.0, 4)
        tps_savings_per_accepted = round(base_tps - cand_tps, 4)

    base_cps = base_summary["cost_per_success_usd"]
    cand_cps = cand_summary["cost_per_success_usd"]
    cps_reduction_pct: float | None = None
    cps_savings_per_accepted: float | None = None
    if base_cps is not None and cand_cps is not None and base_cps > 0:
        cps_reduction_pct = round((1.0 - cand_cps / base_cps) * 100.0, 4)
        cps_savings_per_accepted = round(base_cps - cand_cps, 6)

    pass_rate_delta_pp = round((cand_summary["pass_rate"] - base_summary["pass_rate"]) * 100.0, 4)
    first_pass_delta_pp = round((cand_summary["first_pass_rate"] - base_summary["first_pass_rate"]) * 100.0, 4)

    base_fail = base_summary["fail_rate"]
    cand_fail = cand_summary["fail_rate"]
    fail_reduction_pct: float | None = (
        round((1.0 - cand_fail / base_fail) * 100.0, 4) if base_fail > 0 else (0.0 if cand_fail == 0 else -100.0)
    )
    required_pass_rate = round(max(TARGET_MIN_PASS_RATE, 1.0 - 0.5 * base_fail), 6)

    base_p95 = base_summary["latency_s"]["p95"]
    cand_p95 = cand_summary["latency_s"]["p95"]
    p95_change_pct: float | None = None
    if base_p95 is not None and cand_p95 is not None:
        if base_p95 > 0:
            p95_change_pct = round(((cand_p95 / base_p95) - 1.0) * 100.0, 4)
        else:
            p95_change_pct = 0.0 if cand_p95 == 0 else 100.0

    # Coverage & honesty preconditions
    n_matched = extracted["matched_tasks"]
    token_telemetry_complete = (
        n_matched > 0
        and extracted["pairing_complete"]
        and base_summary["tokens"] is not None
        and cand_summary["tokens"] is not None
    )
    cost_telemetry_complete = (
        n_matched > 0
        and extracted["pairing_complete"]
        and base_summary["cost_usd"] is not None
        and cand_summary["cost_usd"] is not None
    )
    latency_telemetry_complete = (
        n_matched > 0
        and extracted["pairing_complete"]
        and base_summary["latency_s"]["complete"]
        and cand_summary["latency_s"]["complete"]
    )
    provider_failures_present = (
        base_summary["failures"]["provider_failure_calls"] > 0
        or cand_summary["failures"]["provider_failure_calls"] > 0
    )
    zero_successes = base_summary["accepted"] == 0 or cand_summary["accepted"] == 0
    prov_norm = str(provenance or "unknown").strip().lower()
    measured_provenance = prov_norm in _MEASURED_PROVENANCE

    savings_blockers: list[str] = []
    if zero_successes:
        savings_blockers.append("zero_verified_successes")
    if not extracted["pairing_complete"]:
        savings_blockers.append("incomplete_task_pairing")
    if not token_telemetry_complete:
        savings_blockers.append("incomplete_token_telemetry")
    if provider_failures_present:
        savings_blockers.append("provider_failure_present")
    if not measured_provenance:
        savings_blockers.append(f"non_measured_provenance:{prov_norm}")

    savings_claim_allowed = len(savings_blockers) == 0

    # --- Individual 0.28 Acceptance Gates ---
    # 1. Tokens per accepted task: >= 50% reduction & 95% CI > 0
    tps_ci = ci["tokens_per_success_reduction_pct"]
    if not savings_claim_allowed or tps_reduction_pct is None:
        token_gate = {"status": "unverified", "target_pct": TARGET_TOKEN_REDUCTION_PCT,
                      "actual_pct": tps_reduction_pct, "ci_95": tps_ci,
                      "reason": ",".join(savings_blockers) or "missing_tokens"}
    elif tps_reduction_pct + 1e-9 >= TARGET_TOKEN_REDUCTION_PCT:
        if tps_ci and tps_ci["valid"] and tps_ci["excludes_zero_positive"]:
            token_gate = {"status": "passed", "target_pct": TARGET_TOKEN_REDUCTION_PCT,
                          "actual_pct": tps_reduction_pct, "ci_95": tps_ci, "reason": "target_and_ci_confirmed"}
        else:
            token_gate = {"status": "inconclusive", "target_pct": TARGET_TOKEN_REDUCTION_PCT,
                          "actual_pct": tps_reduction_pct, "ci_95": tps_ci, "reason": "ci_includes_zero"}
    else:
        token_gate = {"status": "failed", "target_pct": TARGET_TOKEN_REDUCTION_PCT,
                      "actual_pct": tps_reduction_pct, "ci_95": tps_ci, "reason": "below_50pct_reduction_target"}

    # 2. Quality: 50% fewer failed tasks AND >= 95% accepted AND confirmed quality improvement
    pass_ci = ci["pass_rate_delta_pp"]
    if n_matched == 0 or not extracted["pairing_complete"] or provider_failures_present:
        quality_gate = {"status": "unverified", "required_pass_rate": required_pass_rate,
                        "actual_pass_rate": cand_summary["pass_rate"],
                        "fail_reduction_pct": fail_reduction_pct, "ci_95_pp": pass_ci,
                        "reason": "incomplete_or_degraded_evidence"}
    else:
        meets_floor = cand_summary["pass_rate"] + 1e-12 >= TARGET_MIN_PASS_RATE
        meets_halving = cand_fail <= 0.5 * base_fail + 1e-12
        if meets_floor and meets_halving:
            if base_fail == 0.0:
                quality_gate = {"status": "passed", "required_pass_rate": required_pass_rate,
                                "actual_pass_rate": cand_summary["pass_rate"],
                                "fail_reduction_pct": 0.0, "ci_95_pp": pass_ci,
                                "reason": "ceiling_100pct_preserved"}
            elif pass_ci and pass_ci["valid"] and pass_ci["excludes_zero_positive"]:
                quality_gate = {"status": "passed", "required_pass_rate": required_pass_rate,
                                "actual_pass_rate": cand_summary["pass_rate"],
                                "fail_reduction_pct": fail_reduction_pct, "ci_95_pp": pass_ci,
                                "reason": "target_and_ci_confirmed"}
            else:
                quality_gate = {"status": "inconclusive", "required_pass_rate": required_pass_rate,
                                "actual_pass_rate": cand_summary["pass_rate"],
                                "fail_reduction_pct": fail_reduction_pct, "ci_95_pp": pass_ci,
                                "reason": "quality_ci_includes_zero"}
        else:
            quality_gate = {"status": "failed", "required_pass_rate": required_pass_rate,
                            "actual_pass_rate": cand_summary["pass_rate"],
                            "fail_reduction_pct": fail_reduction_pct, "ci_95_pp": pass_ci,
                            "reason": "below_pass_rate_or_fail_halving_target"}

    # 3. First-pass success rate >= 90%
    if n_matched == 0 or not extracted["pairing_complete"] or provider_failures_present:
        first_pass_gate = {"status": "unverified", "target_rate": TARGET_MIN_FIRST_PASS_RATE,
                           "actual_rate": cand_summary["first_pass_rate"],
                           "ci_95_delta_pp": ci["first_pass_delta_pp"], "reason": "incomplete_or_degraded_evidence"}
    elif cand_summary["first_pass_rate"] + 1e-12 >= TARGET_MIN_FIRST_PASS_RATE:
        first_pass_gate = {"status": "passed", "target_rate": TARGET_MIN_FIRST_PASS_RATE,
                           "actual_rate": cand_summary["first_pass_rate"],
                           "ci_95_delta_pp": ci["first_pass_delta_pp"], "reason": "target_met"}
    else:
        first_pass_gate = {"status": "failed", "target_rate": TARGET_MIN_FIRST_PASS_RATE,
                           "actual_rate": cand_summary["first_pass_rate"],
                           "ci_95_delta_pp": ci["first_pass_delta_pp"], "reason": "below_90pct_first_pass_target"}

    # 4. Monetary cost per success: >= 40% reduction where complete billing data exists; else unverified
    cps_ci = ci["cost_per_success_reduction_pct"]
    if not savings_claim_allowed or not cost_telemetry_complete or cps_reduction_pct is None:
        monetary_gate = {"status": "unverified", "target_pct": TARGET_MONETARY_REDUCTION_PCT,
                         "actual_pct": cps_reduction_pct, "ci_95": cps_ci,
                         "reason": "incomplete_or_unavailable_billing_data" if not cost_telemetry_complete else ",".join(savings_blockers)}
    elif cps_reduction_pct + 1e-9 >= TARGET_MONETARY_REDUCTION_PCT:
        if cps_ci and cps_ci["valid"] and cps_ci["excludes_zero_positive"]:
            monetary_gate = {"status": "passed", "target_pct": TARGET_MONETARY_REDUCTION_PCT,
                             "actual_pct": cps_reduction_pct, "ci_95": cps_ci, "reason": "target_and_ci_confirmed"}
        else:
            monetary_gate = {"status": "inconclusive", "target_pct": TARGET_MONETARY_REDUCTION_PCT,
                             "actual_pct": cps_reduction_pct, "ci_95": cps_ci, "reason": "monetary_ci_includes_zero"}
    else:
        monetary_gate = {"status": "failed", "target_pct": TARGET_MONETARY_REDUCTION_PCT,
                         "actual_pct": cps_reduction_pct, "ci_95": cps_ci, "reason": "below_40pct_cost_reduction_target"}

    # 5. Guardrails: zero critical regressions, <=2pp drop in any category or PL/EN, <=5% p95 latency rise
    guards_complete = all(r["guards_reported"] for r in base_runs + cand_runs)
    critical_ok = cand_summary["guard_failure_tasks"] == 0
    stratum_regressions = [
        *[{"axis": "language", **r} for r in by_language["regressions"]],
        *[{"axis": "category", **r} for r in by_category["regressions"]],
    ]
    stratum_ok = len(stratum_regressions) == 0

    if not latency_telemetry_complete or p95_change_pct is None:
        latency_status = "unverified"
    elif p95_change_pct <= MAX_P95_LATENCY_INCREASE_PCT + 1e-9:
        latency_status = "passed"
    else:
        latency_status = "failed"

    if not critical_ok or not stratum_ok or latency_status == "failed":
        guardrail_status = "failed"
    elif latency_status == "unverified" or not guards_complete:
        guardrail_status = "unverified"
    else:
        guardrail_status = "passed"

    guardrails_gate = {
        "status": guardrail_status,
        "critical_guard_failures": cand_summary["guard_failure_tasks"],
        "critical_ok": critical_ok,
        "checks_reported": guards_complete,
        "stratum_regressions": stratum_regressions,
        "stratum_ok": stratum_ok,
        "p95_latency_change_pct": p95_change_pct,
        "p95_latency_limit_pct": MAX_P95_LATENCY_INCREASE_PCT,
        "p95_latency_status": latency_status,
    }

    # 6. Holdout integrity gate (sample size >= 300, balanced PL/EN & 5 categories, pairing complete)
    min_holdout_tasks = max(MIN_HOLDOUT_TASKS, min_holdout_tasks)
    holdout_issues: list[str] = []
    if require_holdout_gates:
        if not extracted["blind_review_all_true"] or extracted["blind_review_reported"] != n_matched:
            holdout_issues.append("missing_blind_review")
        order = extracted["execution_order"]
        if order["unspecified"] or not order["AB"] or not order["BA"]:
            holdout_issues.append("incomplete_execution_order")
        if not guards_complete:
            holdout_issues.append("incomplete_guards")
        if n_matched < min_holdout_tasks:
            holdout_issues.append(f"holdout_tasks_below_minimum:{n_matched}<{min_holdout_tasks}")
        if not extracted["pairing_complete"]:
            holdout_issues.append("incomplete_holdout_pairing")
        if by_language["missing_required"]:
            holdout_issues.append("missing_languages:" + ",".join(by_language["missing_required"]))
        elif not by_language["balanced"]:
            holdout_issues.append("unbalanced_languages")
        if by_category["missing_required"]:
            holdout_issues.append("missing_categories:" + ",".join(by_category["missing_required"]))
        elif not by_category["balanced"]:
            holdout_issues.append("unbalanced_categories")
        if not measured_provenance:
            holdout_issues.append(f"non_measured_provenance:{prov_norm}")

    holdout_gate = {
        "required": require_holdout_gates,
        "status": "passed" if not holdout_issues else "failed",
        "min_tasks": min_holdout_tasks,
        "matched_tasks": n_matched,
        "languages_balanced": by_language["balanced"],
        "categories_balanced": by_category["balanced"],
        "execution_order": extracted["execution_order"],
        "blind_review_all_true": extracted["blind_review_all_true"],
        "issues": holdout_issues,
    }

    # Economics & search-cost breakeven
    token_savings_per_assigned: float | None = None
    if (
        savings_claim_allowed
        and base_summary["tokens"] is not None
        and cand_summary["tokens"] is not None
        and n_matched > 0
    ):
        token_savings_per_assigned = round((base_summary["tokens"] - cand_summary["tokens"]) / n_matched, 4)

    breakeven_accepted_tokens: int | None = None
    breakeven_assigned_tokens: int | None = None
    if savings_claim_allowed and search_tokens is not None and _is_nonneg_int(search_tokens):
        if tps_savings_per_accepted is not None and tps_savings_per_accepted > 0:
            breakeven_accepted_tokens = int(math.ceil(search_tokens / tps_savings_per_accepted))
        if token_savings_per_assigned is not None and token_savings_per_assigned > 0:
            breakeven_assigned_tokens = int(math.ceil(search_tokens / token_savings_per_assigned))

    breakeven_accepted_usd: int | None = None
    if (
        savings_claim_allowed
        and cost_telemetry_complete
        and search_cost_usd is not None
        and _is_nonneg_num(search_cost_usd)
        and cps_savings_per_accepted is not None
        and cps_savings_per_accepted > 0
    ):
        breakeven_accepted_usd = int(math.ceil(search_cost_usd / cps_savings_per_accepted))

    economics = {
        "search_tokens": search_tokens if _is_nonneg_int(search_tokens) else None,
        "search_cost_usd": round(float(search_cost_usd), 6) if _is_nonneg_num(search_cost_usd) else None,
        "token_savings_per_accepted_task": tps_savings_per_accepted if savings_claim_allowed else None,
        "token_savings_per_assigned_task": token_savings_per_assigned if savings_claim_allowed else None,
        "cost_savings_per_accepted_task_usd": (
            cps_savings_per_accepted if (savings_claim_allowed and cost_telemetry_complete) else None
        ),
        "breakeven_accepted_tasks_tokens": breakeven_accepted_tokens,
        "breakeven_assigned_tasks_tokens": breakeven_assigned_tokens,
        "breakeven_accepted_tasks_usd": breakeven_accepted_usd,
        "monetary_status": monetary_gate["status"],
        "token_savings_claimed": bool(savings_claim_allowed and token_gate["status"] == "passed"),
        "monetary_savings_claimed": bool(savings_claim_allowed and monetary_gate["status"] == "passed"),
    }

    # Overall verdict synthesis
    hard_failures: list[str] = []
    inconclusive_reasons: list[str] = []

    for name, gate in (
        ("token_efficiency", token_gate),
        ("quality", quality_gate),
        ("first_pass", first_pass_gate),
        ("guardrails", guardrails_gate),
    ):
        if gate["status"] == "failed":
            hard_failures.append(f"{name}:{gate.get('reason', 'failed')}")
        elif gate["status"] in ("inconclusive", "unverified"):
            inconclusive_reasons.append(f"{name}:{gate['status']}")

    # Monetary cost: failing when billing IS complete blocks acceptance; unverified stays explicit.
    if monetary_gate["status"] == "failed":
        hard_failures.append(f"monetary:{monetary_gate['reason']}")
    elif monetary_gate["status"] == "inconclusive":
        inconclusive_reasons.append("monetary:inconclusive")

    if diagnostic_only or not require_holdout_gates or split_name != "holdout" or project or language or category:
        inconclusive_reasons.append("diagnostic_only")
    if require_holdout_gates and holdout_gate["status"] != "passed":
        inconclusive_reasons.extend(holdout_issues)
    if not savings_claim_allowed:
        inconclusive_reasons.extend(savings_blockers)

    if hard_failures:
        verdict = "REJECT_CANDIDATE"
    elif inconclusive_reasons:
        verdict = "INCONCLUSIVE"
    else:
        verdict = "PASS_028_TARGETS"

    # Keep observational deltas for dev search. Only the complete release gate
    # can support a savings claim or a forecast of the break-even point.
    if verdict != "PASS_028_TARGETS":
        economics["token_savings_claimed"] = economics["monetary_savings_claimed"] = False
        for key in economics:
            if key.startswith("breakeven_") or "_savings_per_" in key:
                economics[key] = None

    return {
        "schema_version": SCHEMA_VERSION,
        "split": split_name,
        "provenance": prov_norm,
        "measured_provenance": measured_provenance,
        "baseline_policy": base_pol,
        "candidate_policy": cand_pol,
        "policy_diff": diff_policies(base_pol, cand_pol),
        "pairing": {
            "total_tasks": extracted["total_tasks"],
            "matched_tasks": n_matched,
            "missing_base_tasks": extracted["missing_base_tasks"],
            "missing_cand_tasks": extracted["missing_cand_tasks"],
            "pairing_complete": extracted["pairing_complete"],
            "execution_order": extracted["execution_order"],
            "blind_review_all_true": extracted["blind_review_all_true"],
        },
        "baseline": base_summary,
        "candidate": cand_summary,
        "deltas": {
            "tokens_per_success_reduction_pct": tps_reduction_pct if savings_claim_allowed else None,
            "tokens_per_success_delta": (
                round(cand_tps - base_tps, 4) if (savings_claim_allowed and base_tps is not None and cand_tps is not None) else None
            ),
            "pass_rate_delta_pp": pass_rate_delta_pp,
            "fail_rate_reduction_pct": fail_reduction_pct,
            "first_pass_delta_pp": first_pass_delta_pp,
            "cost_per_success_reduction_pct": cps_reduction_pct if (savings_claim_allowed and cost_telemetry_complete) else None,
            "p95_latency_change_pct": p95_change_pct,
        },
        "confidence_intervals": ci,
        "stratification": {
            "by_language": by_language,
            "by_category": by_category,
            "by_project": by_project,
        },
        "coverage_and_honesty": {
            "savings_claim_allowed": verdict == "PASS_028_TARGETS",
            "savings_blockers": savings_blockers,
            "token_telemetry_complete": token_telemetry_complete,
            "cost_telemetry_complete": cost_telemetry_complete,
            "latency_telemetry_complete": latency_telemetry_complete,
            "provider_failures_present": provider_failures_present,
            "zero_successes": zero_successes,
        },
        "gates": {
            "token_efficiency": token_gate,
            "quality": quality_gate,
            "first_pass": first_pass_gate,
            "monetary_cost": monetary_gate,
            "guardrails": guardrails_gate,
            "holdout_integrity": holdout_gate,
        },
        "economics": economics,
        "verdict": verdict,
        "hard_failures": hard_failures,
        "inconclusive_reasons": sorted(set(inconclusive_reasons)),
    }


def filter_owner_view(
    split_records: Sequence[Mapping[str, Any]],
    base_policy: Mapping[str, Any],
    cand_policy: Mapping[str, Any],
    *,
    project: str | None = None,
    category: str | None = None,
    language: str | None = None,
    bootstrap_resamples: int = 1000,
    seed: int = 20261220,
) -> dict[str, Any]:
    """Slice paired evidence for owner views by project, category, and/or language."""
    report = evaluate_paired_comparison(
        split_records,
        base_policy,
        cand_policy,
        split_name="filtered_view",
        require_holdout_gates=False,
        bootstrap_resamples=bootstrap_resamples,
        seed=seed,
        project=project,
        category=category,
        language=language,
    )
    report["filters"] = {"project": project, "category": category, "language": language}
    return report


# ---------------------------------------------------------------------------
# 6. Bounded Hill Climbing Over Versioned Work Policies (Dev -> One-Shot Holdout)
# ---------------------------------------------------------------------------

def _holdout_tasks_sha256(holdout_records: Sequence[Mapping[str, Any]]) -> str:
    items = sorted({str(r.get("task_id") or "").strip() for r in holdout_records})
    return _canonical_sha256(items)


def _check_and_write_holdout_receipt(
    receipt_path: Path,
    holdout_sha: str,
    baseline_id: str,
    candidate_id: str,
    verdict: str,
    *,
    write: bool = False,
) -> None:
    # Reserve the split *before* evaluating. A crash leaves a durable PENDING
    # receipt so that another process cannot repeat the same holdout.
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "holdout_tasks_sha256": holdout_sha,
        "evaluated_at": _utc_now(),
        "baseline_policy_id": baseline_id,
        "candidate_policy_id": candidate_id,
        "verdict": verdict,
    }
    encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if not write:
        try:
            fd = os.open(receipt_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise HoldoutReplayError(f"holdout_already_evaluated:{holdout_sha[:12]}") from exc
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        return
    reservation = json.loads(receipt_path.read_text(encoding="utf-8"))
    if (reservation.get("verdict") != "PENDING" or any(
        reservation.get(key) != payload[key] for key in ("holdout_tasks_sha256", "baseline_policy_id", "candidate_policy_id")
    )):
        raise HoldoutReplayError("holdout_reservation_changed")
    fd, tmp_name = tempfile.mkstemp(prefix=".holdout-receipt-", dir=str(receipt_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, receipt_path)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def _dev_step_decision(
    eval_vs_base: Mapping[str, Any],
    eval_vs_incumbent: Mapping[str, Any],
    *,
    min_token_reduction_pct: float,
) -> tuple[bool, str]:
    """Decide whether a candidate policy becomes the new dev hill-climb incumbent."""
    cov = eval_vs_base["coverage_and_honesty"]
    if cov["provider_failures_present"]:
        return False, "provider_failure"
    if cov["zero_successes"]:
        return False, "zero_successes"
    if not cov["token_telemetry_complete"] or not eval_vs_base["pairing"]["pairing_complete"]:
        return False, "incomplete_telemetry"

    guards = eval_vs_base["gates"]["guardrails"]
    if not guards["checks_reported"]:
        return False, "incomplete_guards"
    if not guards["critical_ok"]:
        return False, "guard_regression"
    if not guards["stratum_ok"]:
        return False, "stratum_regression"
    if guards["p95_latency_status"] == "failed":
        return False, "latency_regression"
    if guards["p95_latency_status"] == "unverified":
        return False, "incomplete_latency_telemetry"

    # Never regress quality relative to baseline or current incumbent
    if eval_vs_base["deltas"]["pass_rate_delta_pp"] < -1e-9:
        return False, "quality_regression_vs_baseline"
    if eval_vs_incumbent["deltas"]["pass_rate_delta_pp"] < -1e-9:
        return False, "quality_regression_vs_incumbent"

    # Never accept if first-pass drops below baseline when baseline was already below 90%, or drops below 90% when baseline >= 90%
    base_fp = eval_vs_base["baseline"]["first_pass_rate"]
    cand_fp = eval_vs_base["candidate"]["first_pass_rate"]
    if base_fp >= TARGET_MIN_FIRST_PASS_RATE and cand_fp + 1e-12 < TARGET_MIN_FIRST_PASS_RATE:
        return False, "first_pass_regression"

    # Check genuine improvement over incumbent (tokens_per_success reduction OR quality improvement without token increase)
    step_tps_red = eval_vs_incumbent["deltas"]["tokens_per_success_reduction_pct"]
    step_tps_ci = eval_vs_incumbent["confidence_intervals"]["tokens_per_success_reduction_pct"]
    step_pass_delta = eval_vs_incumbent["deltas"]["pass_rate_delta_pp"]
    step_pass_ci = eval_vs_incumbent["confidence_intervals"]["pass_rate_delta_pp"]

    token_improved = (
        step_tps_red is not None
        and step_tps_red >= min_token_reduction_pct
        and step_tps_ci is not None
        and step_tps_ci["valid"]
        and step_tps_ci["excludes_zero_positive"]
    )
    quality_improved_without_token_loss = (
        step_pass_delta > 0.0
        and step_pass_ci is not None
        and step_pass_ci["valid"]
        and step_pass_ci["excludes_zero_positive"]
        and (step_tps_red is not None and step_tps_red >= -1e-9)
    )

    if token_improved or quality_improved_without_token_loss:
        return True, "kept"
    if (step_tps_red is not None and step_tps_red > 0.0) or step_pass_delta > 0.0:
        return False, "noise"
    return False, "no_gain"


def _select_next_neighbor(
    incumbent: Mapping[str, Any],
    remaining: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Choose the closest unevaluated policy neighbor (single-knob / child lineage first)."""
    inc_id = incumbent["policy_id"]

    def _priority(pol: Mapping[str, Any]) -> tuple[int, int, int, str]:
        is_direct_child = 0 if pol.get("parent_id") == inc_id else 1
        dist = policy_edit_distance(incumbent, pol)
        # Prefer 1-knob steps first, then direct children, then lower version, then ID
        return (0 if dist == 1 else 1, is_direct_child, dist, pol["policy_id"])

    return min(remaining, key=_priority)


def hill_climb_policies(
    *,
    policies: Sequence[Mapping[str, Any]],
    dev_records: Sequence[Mapping[str, Any]],
    baseline_policy_id: str,
    holdout_records: Sequence[Mapping[str, Any]] | None = None,
    max_steps: int = 8,
    patience: int = 3,
    min_token_reduction_pct: float = 2.0,
    max_search_tokens: int | None = None,
    max_search_cost_usd: float | None = None,
    min_holdout_tasks: int = MIN_HOLDOUT_TASKS,
    bootstrap_resamples: int = 2000,
    seed: int = 20261220,
    holdout_receipt_path: str | Path | None = None,
    provenance: str = "measured",
) -> dict[str, Any]:
    """Run a bounded hill climb over versioned work policies on dev, then one-shot holdout.

    Guarantees:
      - Holdout split is NEVER inspected during dev policy search.
      - Dev and holdout task IDs are verified strictly disjoint before evaluation.
      - Holdout is evaluated at most once for the single winning dev candidate vs baseline.
      - Every evaluated policy (kept or rejected) contributes to honest dev search cost.
      - Never auto-deploys; outputs machine-readable recommendation + rollback metadata.
    """
    if max_steps < 1:
        raise ValueError("invalid_budget:max_steps_must_be_>=1")
    if patience < 1:
        raise ValueError("invalid_budget:patience_must_be_>=1")

    # 1. Validate policies (collect invalid/immutable violations cleanly without crashing whole catalog?)
    # Wait: baseline must be valid; candidate policies violating immutable invariants are recorded as rejected!
    registry = PolicyRegistry()
    rejected_invalid: list[dict[str, Any]] = []
    valid_candidates: list[dict[str, Any]] = []

    for raw in policies:
        pid_hint = str(raw.get("policy_id") or "<unnamed>") if isinstance(raw, Mapping) else "<invalid>"
        try:
            pol = registry.register(raw)
        except ValueError as exc:
            if pid_hint == baseline_policy_id:
                raise
            rejected_invalid.append({
                "policy_id": pid_hint,
                "outcome": "immutable_violation" if "immutable_policy_violation" in str(exc) else "invalid_policy",
                "reason": str(exc),
            })
            continue
        if pol["policy_id"] != baseline_policy_id:
            valid_candidates.append(pol)

    baseline_policy = registry.get(baseline_policy_id)

    # 2. Verify strict disjointness between dev and holdout BEFORE doing anything else
    dev_task_ids = {str(r.get("task_id") or "").strip() for r in dev_records if isinstance(r, Mapping)}
    holdout_task_ids = (
        {str(r.get("task_id") or "").strip() for r in holdout_records if isinstance(r, Mapping)}
        if holdout_records is not None
        else set()
    )
    overlap = sorted(dev_task_ids & holdout_task_ids)
    if overlap:
        raise ValueError(f"dev_holdout_leakage:{len(overlap)}_overlapping_tasks:{','.join(overlap[:5])}")

    # 3. Evaluate baseline on dev split and initialize search cost accounting
    base_dev_extract = extract_matched_pairs(dev_records, baseline_policy_id, baseline_policy_id)
    base_dev_summary = summarize_policy_runs(base_dev_extract["base_runs"])

    search_tokens_complete = base_dev_summary["tokens"] is not None
    search_tokens_sum = base_dev_summary["known_tokens"]
    search_cost_complete = base_dev_summary["cost_usd"] is not None
    search_cost_sum = base_dev_summary["known_cost_usd"]

    incumbent = baseline_policy
    trajectory: list[dict[str, Any]] = []

    # Record any candidate policies that failed immutable invariant checks up front
    for inv_rej in rejected_invalid:
        trajectory.append({
            "step": len(trajectory) + 1,
            "policy_id": inv_rej["policy_id"],
            "incumbent_before": incumbent["policy_id"],
            "incumbent_after": incumbent["policy_id"],
            "outcome": inv_rej["outcome"],
            "reason": inv_rej["reason"],
            "context_policy": None,
            "dev_tokens_per_success": None,
            "dev_pass_rate": None,
            "dev_first_pass_rate": None,
            "dev_tps_reduction_vs_baseline_pct": None,
            "cumulative_search_tokens": search_tokens_sum if search_tokens_complete else None,
            "cumulative_search_cost_usd": round(search_cost_sum, 6) if search_cost_complete else None,
        })

    remaining = list(valid_candidates)
    misses = 0
    steps_taken = 0
    stop_reason = "exhausted_candidates"

    # 4. Bounded local hill climb on dev split ONLY
    while remaining:
        if steps_taken >= max_steps:
            stop_reason = "max_steps"
            break
        if misses >= patience:
            stop_reason = "patience"
            break
        if max_search_tokens is not None and search_tokens_sum >= max_search_tokens:
            stop_reason = "token_budget"
            break
        if max_search_cost_usd is not None and search_cost_sum >= max_search_cost_usd:
            stop_reason = "cost_budget"
            break

        candidate = _select_next_neighbor(incumbent, remaining)
        remaining.remove(candidate)
        steps_taken += 1

        # Evaluate candidate vs baseline AND vs current incumbent on dev split ONLY
        eval_vs_base = evaluate_paired_comparison(
            dev_records,
            baseline_policy,
            candidate,
            split_name="dev",
            require_holdout_gates=False,
            bootstrap_resamples=bootstrap_resamples,
            seed=seed + steps_taken,
            provenance=provenance,
        )
        eval_vs_inc = (
            eval_vs_base
            if incumbent["policy_id"] == baseline_policy["policy_id"]
            else evaluate_paired_comparison(
                dev_records,
                incumbent,
                candidate,
                split_name="dev",
                require_holdout_gates=False,
                bootstrap_resamples=bootstrap_resamples,
                seed=seed + steps_taken + 1000,
                provenance=provenance,
            )
        )

        # Honest search-cost accounting: count EVERY evaluated candidate's dev tokens/cost
        cand_dev = eval_vs_base["candidate"]
        if cand_dev["tokens"] is None:
            search_tokens_complete = False
        search_tokens_sum += cand_dev["known_tokens"]
        if cand_dev["cost_usd"] is None:
            search_cost_complete = False
        search_cost_sum += cand_dev["known_cost_usd"]

        kept, reason = _dev_step_decision(
            eval_vs_base,
            eval_vs_inc,
            min_token_reduction_pct=min_token_reduction_pct,
        )

        incumbent_before = incumbent["policy_id"]
        if kept:
            incumbent = candidate
            misses = 0
        else:
            misses += 1

        trajectory.append({
            "step": len(trajectory) + 1,
            "policy_id": candidate["policy_id"],
            "policy_version": candidate["version"],
            "policy_sha256": candidate["policy_sha256"],
            "context_policy": candidate["context_policy"],
            "policy_diff_from_incumbent": diff_policies(registry.get(incumbent_before), candidate),
            "incumbent_before": incumbent_before,
            "incumbent_after": incumbent["policy_id"],
            "outcome": "kept" if kept else reason,
            "reason": reason,
            "dev_matched_tasks": eval_vs_base["pairing"]["matched_tasks"],
            "dev_tokens_per_success": cand_dev["tokens_per_success"],
            "dev_pass_rate": cand_dev["pass_rate"],
            "dev_first_pass_rate": cand_dev["first_pass_rate"],
            "dev_p95_s": cand_dev["latency_s"]["p95"],
            "dev_tps_reduction_vs_baseline_pct": eval_vs_base["deltas"]["tokens_per_success_reduction_pct"],
            "dev_pass_delta_vs_baseline_pp": eval_vs_base["deltas"]["pass_rate_delta_pp"],
            "dev_tps_reduction_vs_incumbent_pct": eval_vs_inc["deltas"]["tokens_per_success_reduction_pct"],
            "dev_ci_tps_vs_incumbent": eval_vs_inc["confidence_intervals"]["tokens_per_success_reduction_pct"],
            "cumulative_search_tokens": search_tokens_sum if search_tokens_complete else None,
            "cumulative_search_known_tokens": search_tokens_sum,
            "cumulative_search_cost_usd": round(search_cost_sum, 6) if search_cost_complete else None,
        })

    final_search_tokens: int | None = search_tokens_sum if search_tokens_complete else None
    final_search_cost: float | None = round(search_cost_sum, 6) if search_cost_complete else None

    # 5. One-shot final holdout evaluation on the single dev champion vs baseline
    holdout_report: dict[str, Any] | None = None
    holdout_sha: str | None = None
    dev_improved = incumbent["policy_id"] != baseline_policy["policy_id"]

    if holdout_records is not None and dev_improved:
        holdout_sha = _holdout_tasks_sha256(holdout_records)
        receipt = Path(holdout_receipt_path) if holdout_receipt_path is not None else None
        if receipt is not None:
            _check_and_write_holdout_receipt(
                receipt, holdout_sha, baseline_policy["policy_id"], incumbent["policy_id"], "PENDING", write=False
            )
        holdout_report = evaluate_paired_comparison(
            holdout_records,
            baseline_policy,
            incumbent,
            split_name="holdout",
            require_holdout_gates=True,
            min_holdout_tasks=min_holdout_tasks,
            bootstrap_resamples=bootstrap_resamples,
            seed=seed + 99999,
            search_tokens=final_search_tokens,
            search_cost_usd=final_search_cost,
            provenance=provenance,
        )
        if receipt is not None:
            _check_and_write_holdout_receipt(
                receipt,
                holdout_sha,
                baseline_policy["policy_id"],
                incumbent["policy_id"],
                holdout_report["verdict"],
                write=True,
            )

    # 6. Build machine-readable recommendation (NO auto-deployment!)
    if not dev_improved:
        rec_status = "KEEP_BASELINE"
        rec_policy = baseline_policy
        rec_reason = "No candidate policy beat baseline on dev search split within guardrails."
    elif holdout_report is None:
        rec_status = "INCONCLUSIVE"
        rec_policy = baseline_policy
        rec_reason = "Dev search found a candidate, but one-shot >=300-task holdout verification has not been executed."
    elif holdout_report["verdict"] == "PASS_028_TARGETS":
        rec_status = "RECOMMEND_CANDIDATE"
        rec_policy = incumbent
        rec_reason = (
            "Candidate passed all 0.28 token, quality, first-pass, guardrail, and 95% CI gates on the frozen holdout."
        )
    elif holdout_report["verdict"] == "INCONCLUSIVE":
        rec_status = "INCONCLUSIVE"
        rec_policy = baseline_policy
        rec_reason = (
            "Holdout evaluation is inconclusive: "
            + ", ".join(holdout_report["inconclusive_reasons"] or ["insufficient_evidence"])
        )
    else:
        rec_status = "REJECT_CANDIDATE"
        rec_policy = baseline_policy
        rec_reason = (
            "Candidate failed 0.28 holdout acceptance gates: "
            + ", ".join(holdout_report["hard_failures"] or ["target_missed"])
        )

    recommendation = {
        "status": rec_status,
        "recommended_policy_id": rec_policy["policy_id"],
        "recommended_policy_version": rec_policy["version"],
        "recommended_policy_sha256": rec_policy["policy_sha256"],
        "recommended_context_policy": rec_policy["context_policy"],
        "dev_champion_policy_id": incumbent["policy_id"],
        "dev_champion_context_policy": incumbent["context_policy"],
        "baseline_policy_id": baseline_policy["policy_id"],
        "baseline_context_policy": baseline_policy["context_policy"],
        "rollback_policy_id": baseline_policy["policy_id"],
        "rollback_chain": registry.rollback_chain(incumbent["policy_id"]),
        "auto_deploy": False,
        "requires_owner_approval": True,
        "reason": rec_reason,
    }

    # Owner chart points across dev search trajectory (baseline + every evaluated policy)
    owner_chart_points = [
        {
            "policy_id": baseline_policy["policy_id"],
            "context_policy": baseline_policy["context_policy"],
            "role": "baseline",
            "outcome": "baseline",
            "tokens_per_success": base_dev_summary["tokens_per_success"],
            "pass_rate": base_dev_summary["pass_rate"],
            "first_pass_rate": base_dev_summary["first_pass_rate"],
            "token_coverage": base_dev_summary["token_coverage"],
        }
    ]
    for row in trajectory:
        owner_chart_points.append({
            "policy_id": row["policy_id"],
            "context_policy": row.get("context_policy"),
            "role": "champion" if row["policy_id"] == incumbent["policy_id"] and dev_improved else "candidate",
            "outcome": row["outcome"],
            "tokens_per_success": row["dev_tokens_per_success"],
            "pass_rate": row["dev_pass_rate"],
            "first_pass_rate": row["dev_first_pass_rate"],
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _utc_now(),
        "provenance": str(provenance or "unknown").strip().lower(),
        "budget": {
            "max_steps": max_steps,
            "patience": patience,
            "min_token_reduction_pct": min_token_reduction_pct,
            "max_search_tokens": max_search_tokens,
            "max_search_cost_usd": max_search_cost_usd,
            "min_holdout_tasks": min_holdout_tasks,
            "bootstrap_resamples": bootstrap_resamples,
            "seed": seed,
        },
        "splits": {
            "dev_tasks": len(dev_task_ids),
            "holdout_tasks": len(holdout_task_ids),
            "disjoint_verified": True,
            "holdout_tasks_sha256": holdout_sha,
            "holdout_evaluated_once": holdout_report is not None,
        },
        "dev_search": {
            "baseline_policy": baseline_policy,
            "baseline_summary": base_dev_summary,
            "champion_policy": incumbent,
            "steps_evaluated": steps_taken,
            "stop_reason": stop_reason,
            "search_tokens": final_search_tokens,
            "search_known_tokens": search_tokens_sum,
            "search_cost_usd": final_search_cost,
            "search_known_cost_usd": round(search_cost_sum, 6),
            "trajectory": trajectory,
            "owner_chart_points": owner_chart_points,
        },
        "holdout_evaluation": holdout_report,
        "recommendation": recommendation,
    }


# ---------------------------------------------------------------------------
# 7. Dataset Validation & Human-Readable Summaries (EN / PL)
# ---------------------------------------------------------------------------

def validate_dataset(dataset: Mapping[str, Any], *, min_holdout_tasks: int = MIN_HOLDOUT_TASKS) -> dict[str, Any]:
    """Offline schema, invariant, disjointness, and telemetry audit for a dataset."""
    errors: list[str] = []
    warnings: list[str] = []

    raw_policies = dataset.get("policies")
    if not isinstance(raw_policies, list) or not raw_policies:
        errors.append("missing_policies")
        valid_ids: list[str] = []
    else:
        reg = PolicyRegistry()
        valid_ids = []
        for idx, item in enumerate(raw_policies):
            try:
                pol = reg.register(item)
                valid_ids.append(pol["policy_id"])
            except ValueError as exc:
                errors.append(f"policy[{idx}]:{exc}")

    baseline_id = str(dataset.get("baseline_policy_id") or "").strip()
    if not baseline_id:
        errors.append("missing_baseline_policy_id")
    elif valid_ids and baseline_id not in valid_ids:
        errors.append(f"baseline_policy_not_found:{baseline_id}")

    dev_records = dataset.get("dev")
    if not isinstance(dev_records, list) or not dev_records:
        errors.append("missing_dev_split")
        dev_ids: set[str] = set()
    else:
        dev_ids = {str(r.get("task_id") or "").strip() for r in dev_records if isinstance(r, Mapping)}
        if "" in dev_ids:
            errors.append("dev_contains_empty_task_id")

    holdout_records = dataset.get("holdout")
    holdout_ids: set[str] = set()
    if holdout_records is not None:
        if not isinstance(holdout_records, list):
            errors.append("holdout_must_be_list")
        else:
            holdout_ids = {str(r.get("task_id") or "").strip() for r in holdout_records if isinstance(r, Mapping)}
            if "" in holdout_ids:
                errors.append("holdout_contains_empty_task_id")
            if len(holdout_ids) < min_holdout_tasks:
                warnings.append(f"holdout_below_minimum:{len(holdout_ids)}<{min_holdout_tasks}")
            overlap = sorted(dev_ids & holdout_ids)
            if overlap:
                errors.append(f"dev_holdout_overlap:{len(overlap)}")

    provenance = str(dataset.get("provenance") or "unknown").strip().lower()
    if provenance not in _MEASURED_PROVENANCE:
        warnings.append(f"non_measured_provenance:{provenance}")

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "policies": valid_ids,
        "baseline_policy_id": baseline_id or None,
        "dev_tasks": len(dev_ids),
        "holdout_tasks": len(holdout_ids),
        "disjoint": len(dev_ids & holdout_ids) == 0,
        "provenance": provenance,
    }


def _fmt_num(val: float | int | None, suffix: str = "", digits: int = 1) -> str:
    if val is None:
        return "unverified"
    if type(val) is int:
        return f"{val:,}{suffix}"
    return f"{val:,.{digits}f}{suffix}"


def _fmt_pct(rate: float | None, digits: int = 1) -> str:
    if rate is None:
        return "unverified"
    return f"{rate * 100.0:.{digits}f}%"


def _fmt_ci(ci_box: Mapping[str, Any] | None, suffix: str = "%") -> str:
    if not ci_box:
        return "unverified"
    return f"[{ci_box['low']:+.2f}{suffix}, {ci_box['high']:+.2f}{suffix}]"


def render_human_summary(report: Mapping[str, Any], *, lang: str = "en") -> str:
    """Render a concise owner-facing Markdown summary for either a climb or paired report."""
    pl = str(lang or "en").strip().lower().startswith("pl")
    lines: list[str] = []

    if "recommendation" in report and "dev_search" in report:
        rec = report["recommendation"]
        dev = report["dev_search"]
        holdout = report.get("holdout_evaluation")
        if pl:
            lines.append("# Podsumowanie optymalizacji polityki pracy (Nestra 0.28)")
            lines.append("")
            lines.append(f"- **Rekomendacja:** `{rec['status']}` (bez automatycznego wdrożenia; wymagana zgoda właściciela)")
            lines.append(f"- **Rekomendowana polityka:** `{rec['recommended_policy_id']}` (`context_policy={rec['recommended_context_policy']}`)")
            lines.append(f"- **Baza / powrót (rollback):** `{rec['baseline_policy_id']}` (`context_policy={rec['baseline_context_policy']}`)")
            lines.append(f"- **Uzasadnienie:** {rec['reason']}")
            lines.append(f"- **Pochodzenie danych:** `{report.get('provenance', 'unknown')}`")
            lines.append("")
            lines.append("## Poszukiwanie na zbiorze dev")
            lines.append(
                f"- Zadania dev: {report['splits']['dev_tasks']} · ocenione kroki: {dev['steps_evaluated']} · "
                f"powód zatrzymania: `{dev['stop_reason']}`"
            )
            lines.append(
                f"- Koszt poszukiwania (dev): tokeny={_fmt_num(dev['search_tokens'])}, "
                f"USD={_fmt_num(dev['search_cost_usd'], ' USD', 4)}"
            )
        else:
            lines.append("# Nestra 0.28 Work Policy Efficiency Summary")
            lines.append("")
            lines.append(f"- **Recommendation:** `{rec['status']}` (no auto-deployment; owner approval required)")
            lines.append(f"- **Recommended policy:** `{rec['recommended_policy_id']}` (`context_policy={rec['recommended_context_policy']}`)")
            lines.append(f"- **Baseline / rollback:** `{rec['baseline_policy_id']}` (`context_policy={rec['baseline_context_policy']}`)")
            lines.append(f"- **Reason:** {rec['reason']}")
            lines.append(f"- **Evidence provenance:** `{report.get('provenance', 'unknown')}`")
            lines.append("")
            lines.append("## Dev Search Trajectory")
            lines.append(
                f"- Dev tasks: {report['splits']['dev_tasks']} · evaluated steps: {dev['steps_evaluated']} · "
                f"stop reason: `{dev['stop_reason']}`"
            )
            lines.append(
                f"- Search cost (dev): tokens={_fmt_num(dev['search_tokens'])}, "
                f"USD={_fmt_num(dev['search_cost_usd'], ' USD', 4)}"
            )

        if dev["trajectory"]:
            lines.append("")
            lines.append("| Step | Policy | Context | Outcome | Dev tok/success | Dev pass | Δ tok vs base |")
            lines.append("| --- | --- | --- | --- | --- | --- | --- |")
            for row in dev["trajectory"]:
                lines.append(
                    f"| {row['step']} | `{row['policy_id']}` | `{row.get('context_policy') or '-'}` | "
                    f"`{row['outcome']}` | {_fmt_num(row['dev_tokens_per_success'])} | "
                    f"{_fmt_pct(row['dev_pass_rate'])} | {_fmt_num(row['dev_tps_reduction_vs_baseline_pct'], '%')} |"
                )

        if holdout is not None:
            lines.append("")
            lines.append(render_human_summary(holdout, lang=lang))
        return "\n".join(lines)

    # Single paired comparison report
    base = report["baseline"]
    cand = report["candidate"]
    deltas = report["deltas"]
    ci = report["confidence_intervals"]
    gates = report["gates"]
    econ = report["economics"]
    cov = report["coverage_and_honesty"]

    title = (
        f"## Weryfikacja sparowana ({report['split']}): `{report['candidate_policy']['policy_id']}` vs `{report['baseline_policy']['policy_id']}`"
        if pl
        else f"## Paired Verification ({report['split']}): `{report['candidate_policy']['policy_id']}` vs `{report['baseline_policy']['policy_id']}`"
    )
    lines.append(title)
    lines.append("")
    lines.append(
        f"- **Verdict:** `{report['verdict']}` · matched tasks: {report['pairing']['matched_tasks']}/{report['pairing']['total_tasks']} · "
        f"savings claim allowed: `{cov['savings_claim_allowed']}`"
    )
    if cov["savings_blockers"]:
        lines.append(f"- **Savings blockers:** `{', '.join(cov['savings_blockers'])}`")
    lines.append("")
    lines.append("| Metric | Baseline | Candidate | Change / Gate | 95% Paired CI |")
    lines.append("| --- | --- | --- | --- | --- |")
    lines.append(
        f"| Tokens / accepted task | {_fmt_num(base['tokens_per_success'])} | {_fmt_num(cand['tokens_per_success'])} | "
        f"{_fmt_num(deltas['tokens_per_success_reduction_pct'], '%')} (`{gates['token_efficiency']['status']}`) | "
        f"{_fmt_ci(ci['tokens_per_success_reduction_pct'], '%')} |"
    )
    lines.append(
        f"| Accepted rate | {_fmt_pct(base['pass_rate'])} ({base['accepted']}/{base['tasks']}) | "
        f"{_fmt_pct(cand['pass_rate'])} ({cand['accepted']}/{cand['tasks']}) | "
        f"{deltas['pass_rate_delta_pp']:+.2f} pp (`{gates['quality']['status']}`) | "
        f"{_fmt_ci(ci['pass_rate_delta_pp'], ' pp')} |"
    )
    lines.append(
        f"| First-pass rate | {_fmt_pct(base['first_pass_rate'])} | {_fmt_pct(cand['first_pass_rate'])} | "
        f"{deltas['first_pass_delta_pp']:+.2f} pp (`{gates['first_pass']['status']}`) | "
        f"{_fmt_ci(ci['first_pass_delta_pp'], ' pp')} |"
    )
    lines.append(
        f"| Cost / accepted task (USD) | {_fmt_num(base['cost_per_success_usd'], '', 4)} | "
        f"{_fmt_num(cand['cost_per_success_usd'], '', 4)} | "
        f"{_fmt_num(deltas['cost_per_success_reduction_pct'], '%')} (`{gates['monetary_cost']['status']}`) | "
        f"{_fmt_ci(ci['cost_per_success_reduction_pct'], '%')} |"
    )
    lines.append(
        f"| Latency p95 (s) | {_fmt_num(base['latency_s']['p95'], 's', 2)} | "
        f"{_fmt_num(cand['latency_s']['p95'], 's', 2)} | "
        f"{_fmt_num(deltas['p95_latency_change_pct'], '%')} (`{gates['guardrails']['p95_latency_status']}`) | "
        f"{_fmt_ci(ci['p95_latency_change_pct'], '%')} |"
    )
    lines.append("")
    lines.append(
        f"- **Coverage:** tokens base={_fmt_pct(base['token_coverage'])}, cand={_fmt_pct(cand['token_coverage'])}; "
        f"cost base={_fmt_pct(base['cost_coverage'])}, cand={_fmt_pct(cand['cost_coverage'])}; "
        f"provider failure calls base={base['failures']['provider_failure_calls']}, cand={cand['failures']['provider_failure_calls']}"
    )
    lines.append(
        f"- **Guardrails:** critical failures={gates['guardrails']['critical_guard_failures']}, "
        f"stratum regressions (>2pp)={len(gates['guardrails']['stratum_regressions'])}, "
        f"status=`{gates['guardrails']['status']}`"
    )
    lines.append(
        f"- **Economics & Breakeven:** search tokens={_fmt_num(econ['search_tokens'])}, "
        f"breakeven accepted tasks (tokens)={_fmt_num(econ['breakeven_accepted_tasks_tokens'])}, "
        f"breakeven accepted tasks (USD)={_fmt_num(econ['breakeven_accepted_tasks_usd'])}"
    )

    # Stratification table
    lines.append("")
    lines.append("### Stratification (PL/EN & Categories)")
    lines.append("| Axis | Stratum | Tasks | Base pass | Cand pass | Δ pp | Cand tok/success |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for axis_name, block in (("language", report["stratification"]["by_language"]),
                             ("category", report["stratification"]["by_category"])):
        for name, row in block["strata"].items():
            lines.append(
                f"| {axis_name} | `{name}` | {row['tasks']} | {_fmt_pct(row['baseline_pass_rate'])} | "
                f"{_fmt_pct(row['candidate_pass_rate'])} | {row['pass_rate_delta_pp']:+.2f} pp | "
                f"{_fmt_num(row['candidate_tokens_per_success'])} |"
            )

    # Role breakdown (candidate)
    if cand["by_role"]:
        lines.append("")
        lines.append("### Candidate Role Breakdown (No Cross-Task Agent Ranking)")
        lines.append("| Role | Calls | Reported | Tokens | Share | Cached | Reasoning | Provider fails | Vetoes |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for row in cand["by_role"]:
            lines.append(
                f"| `{row['role']}` | {row['calls']} | {row['reported']} | {_fmt_num(row['tokens'])} | "
                f"{_fmt_pct(row['token_share'])} | {_fmt_num(row['cached_tokens'])} | "
                f"{_fmt_num(row['reasoning_tokens'])} | {row['provider_failures']} | {row['review_vetoes']} |"
            )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 8. CLI Entry Point
# ---------------------------------------------------------------------------

def _load_json(path_str: str) -> Any:
    if path_str == "-":
        return json.load(sys.stdin)
    return json.loads(Path(path_str).read_text(encoding="utf-8"))


def _write_text(path_str: str, content: str) -> None:
    target = Path(path_str)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _cmd_snapshot(args: argparse.Namespace) -> int:
    data = _load_json(args.input)
    if args.run:
        runs = data.get("runs")
        if not isinstance(runs, Mapping) or args.run not in runs:
            raise SystemExit(f"error: run key {args.run!r} not found in input")
        data = runs[args.run]
    if isinstance(data, Mapping) and "climb" in data and isinstance(data["climb"], Mapping):
        data = data["climb"]
    policy = args.policy or (
        data.get("objective", {}).get("context_policy") if isinstance(data.get("objective"), Mapping) else None
    ) or "balanced"
    snap = efficiency_snapshot(
        data.get("calls", []),
        data.get("trials", []),
        data.get("verified") is True,
        policy,
    )
    rendered = json.dumps(snap, indent=2, sort_keys=True) + "\n"
    if args.out:
        _write_text(args.out, rendered)
    else:
        sys.stdout.write(rendered)
    return 0


def _load_dataset_parts(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "dataset", None):
        data = _load_json(args.dataset)
        if not isinstance(data, dict):
            raise SystemExit("error: dataset JSON must be an object")
    else:
        data = {}
    if getattr(args, "policies", None):
        data["policies"] = _load_json(args.policies)
    if getattr(args, "dev", None):
        data["dev"] = _load_json(args.dev)
    if getattr(args, "holdout", None):
        data["holdout"] = _load_json(args.holdout)
    if getattr(args, "baseline", None):
        data["baseline_policy_id"] = args.baseline
    return data


def _cmd_validate(args: argparse.Namespace) -> int:
    data = _load_dataset_parts(args)
    audit = validate_dataset(data, min_holdout_tasks=args.min_holdout_tasks)
    sys.stdout.write(json.dumps(audit, indent=2, sort_keys=True) + "\n")
    return 0 if audit["valid"] else 2


def _cmd_evaluate(args: argparse.Namespace) -> int:
    data = _load_dataset_parts(args)
    reg = PolicyRegistry(data.get("policies") or default_policies())
    base_id = args.baseline or data.get("baseline_policy_id")
    if not base_id:
        raise SystemExit("error: --baseline or baseline_policy_id is required")
    base_pol = reg.get(base_id)
    cand_pol = reg.get(args.candidate)
    records = data.get(args.split)
    if not isinstance(records, list):
        raise SystemExit(f"error: split {args.split!r} missing or not a list")

    report = evaluate_paired_comparison(
        records,
        base_pol,
        cand_pol,
        # Slices and re-inspection cannot promote a policy. Only climb binds
        # the candidate to a disjoint dev split and reserves a holdout.
        split_name=args.split,
        require_holdout_gates=(args.split == "holdout" and not args.no_holdout_gates),
        diagnostic_only=True,
        min_holdout_tasks=args.min_holdout_tasks,
        bootstrap_resamples=args.bootstrap,
        seed=args.seed,
        search_tokens=args.search_tokens,
        search_cost_usd=args.search_cost_usd,
        provenance=data.get("provenance", "unknown"),
        project=args.project,
        category=args.category,
        language=args.language,
    )
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.json_out:
        _write_text(args.json_out, rendered)
    else:
        sys.stdout.write(rendered)
    if args.md_out:
        _write_text(args.md_out, render_human_summary(report, lang=args.lang) + "\n")
    return 0


def _cmd_climb(args: argparse.Namespace) -> int:
    data = _load_dataset_parts(args)
    policies = data.get("policies") or default_policies()
    base_id = args.baseline or data.get("baseline_policy_id")
    if not base_id:
        raise SystemExit("error: --baseline or baseline_policy_id is required")
    dev_records = data.get("dev")
    if not isinstance(dev_records, list) or not dev_records:
        raise SystemExit("error: dev split is required")
    holdout_records = data.get("holdout")

    receipt = args.holdout_receipt
    if receipt is None and holdout_records:
        receipt = Path.home() / ".nestra" / "efficiency" / (_holdout_tasks_sha256(holdout_records) + ".json")
    report = hill_climb_policies(
        policies=policies,
        dev_records=dev_records,
        baseline_policy_id=base_id,
        holdout_records=holdout_records,
        max_steps=args.max_steps,
        patience=args.patience,
        min_token_reduction_pct=args.min_token_reduction_pct,
        max_search_tokens=args.max_search_tokens,
        max_search_cost_usd=args.max_search_cost_usd,
        min_holdout_tasks=args.min_holdout_tasks,
        bootstrap_resamples=args.bootstrap,
        seed=args.seed,
        holdout_receipt_path=receipt,
        provenance=data.get("provenance", "unknown"),
    )
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.json_out:
        _write_text(args.json_out, rendered)
    else:
        sys.stdout.write(rendered)
    if args.md_out:
        _write_text(args.md_out, render_human_summary(report, lang=args.lang) + "\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nestra_efficiency",
        description="Nestra 0.28 token-vs-quality efficiency accounting and bounded policy hill climbing.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_snap = sub.add_parser("snapshot", help="Compute public 0.28 efficiency snapshot from climb calls/trials JSON.")
    p_snap.add_argument("--input", required=True, help="Input JSON path (or '-' for stdin).")
    p_snap.add_argument("--run", default=None, help="Optional run key inside a multi-run JSON (e.g. canary file).")
    p_snap.add_argument("--policy", default=None, help="Context policy label (full, balanced, compact).")
    p_snap.add_argument("--out", default=None, help="Optional output JSON path.")
    p_snap.set_defaults(func=_cmd_snapshot)

    p_val = sub.add_parser("validate", help="Audit dataset schema, policy invariants, and dev/holdout disjointness.")
    p_val.add_argument("--dataset", default=None, help="Combined dataset JSON path.")
    p_val.add_argument("--policies", default=None, help="Optional separate policies JSON path.")
    p_val.add_argument("--dev", default=None, help="Optional separate dev split JSON path.")
    p_val.add_argument("--holdout", default=None, help="Optional separate holdout split JSON path.")
    p_val.add_argument("--baseline", default=None, help="Baseline policy ID override.")
    p_val.add_argument("--min-holdout-tasks", type=int, default=MIN_HOLDOUT_TASKS)
    p_val.set_defaults(func=_cmd_validate)

    p_eval = sub.add_parser("evaluate", help="Evaluate one matched paired comparison on dev or holdout split.")
    p_eval.add_argument("--dataset", default=None, help="Combined dataset JSON path.")
    p_eval.add_argument("--policies", default=None, help="Optional separate policies JSON path.")
    p_eval.add_argument("--dev", default=None, help="Optional separate dev split JSON path.")
    p_eval.add_argument("--holdout", default=None, help="Optional separate holdout split JSON path.")
    p_eval.add_argument("--split", choices=("dev", "holdout"), default="holdout")
    p_eval.add_argument("--baseline", default=None, help="Baseline policy ID.")
    p_eval.add_argument("--candidate", required=True, help="Candidate policy ID.")
    p_eval.add_argument("--min-holdout-tasks", type=int, default=MIN_HOLDOUT_TASKS)
    p_eval.add_argument("--no-holdout-gates", action="store_true", help="Skip 300-task balance gate (e.g. filtered slice).")
    p_eval.add_argument("--bootstrap", type=int, default=2000)
    p_eval.add_argument("--seed", type=int, default=20261220)
    p_eval.add_argument("--search-tokens", type=int, default=None)
    p_eval.add_argument("--search-cost-usd", type=float, default=None)
    p_eval.add_argument("--project", default=None)
    p_eval.add_argument("--category", default=None)
    p_eval.add_argument("--language", default=None)
    p_eval.add_argument("--lang", choices=("en", "pl"), default="en")
    p_eval.add_argument("--json-out", default=None)
    p_eval.add_argument("--md-out", default=None)
    p_eval.set_defaults(func=_cmd_evaluate)

    p_climb = sub.add_parser("climb", help="Run bounded hill climb on dev split and one-shot holdout verification.")
    p_climb.add_argument("--dataset", default=None, help="Combined dataset JSON path.")
    p_climb.add_argument("--policies", default=None, help="Optional separate policies JSON path.")
    p_climb.add_argument("--dev", default=None, help="Optional separate dev split JSON path.")
    p_climb.add_argument("--holdout", default=None, help="Optional separate holdout split JSON path.")
    p_climb.add_argument("--baseline", default=None, help="Baseline policy ID.")
    p_climb.add_argument("--max-steps", type=int, default=8)
    p_climb.add_argument("--patience", type=int, default=3)
    p_climb.add_argument("--min-token-reduction-pct", type=float, default=2.0)
    p_climb.add_argument("--max-search-tokens", type=int, default=None)
    p_climb.add_argument("--max-search-cost-usd", type=float, default=None)
    p_climb.add_argument("--min-holdout-tasks", type=int, default=MIN_HOLDOUT_TASKS)
    p_climb.add_argument("--bootstrap", type=int, default=2000)
    p_climb.add_argument("--seed", type=int, default=20261220)
    p_climb.add_argument("--holdout-receipt", default=None, help="One-shot receipt location (default ~/.nestra/efficiency/<task-hash>.json).")
    p_climb.add_argument("--lang", choices=("en", "pl"), default="en")
    p_climb.add_argument("--json-out", default=None)
    p_climb.add_argument("--md-out", default=None)
    p_climb.set_defaults(func=_cmd_climb)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
