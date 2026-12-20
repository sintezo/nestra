"""Tests for Nestra 0.28 token-vs-quality efficiency accounting and policy hill climbing."""
from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))

import nestra_efficiency as eff  # noqa: E402


def _make_calls(
    *,
    propose_tokens: int | None,
    review_tokens: int | None,
    propose_cost: float | None = None,
    review_cost: float | None = None,
    cached_tokens: int | None = None,
    reasoning_tokens: int | None = None,
    author: str = "astra",
    reviewer: str = "neon",
    extra_calls: list[dict] | None = None,
) -> list[dict]:
    calls = [
        {
            "role": "propose",
            "author": author,
            "tokens": propose_tokens,
            "cached_tokens": cached_tokens,
            "reasoning_tokens": reasoning_tokens,
            "cost_usd": propose_cost,
            "failure": None,
        },
        {
            "role": "review",
            "author": reviewer,
            "tokens": review_tokens,
            "cost_usd": review_cost,
            "failure": None,
        },
    ]
    if extra_calls:
        calls.extend(extra_calls)
    return calls


def _build_balanced_split(
    prefix: str,
    n_tasks: int,
    policy_profiles: dict[str, dict],
) -> list[dict]:
    """Build deterministic matched paired task fixtures balanced across PL/EN and 5 categories."""
    langs = eff.REQUIRED_LANGUAGES
    cats = eff.REQUIRED_CATEGORIES
    projects = ("nestra-mobile", "nestra-host")
    records = []
    for idx in range(n_tasks):
        lang = langs[idx % len(langs)]
        cat = cats[(idx // len(langs)) % len(cats)]
        project = projects[(idx // (len(langs) * len(cats))) % len(projects)]
        runs = {}
        for pol_id, cfg in policy_profiles.items():
            # Deterministic pass/first-pass patterns so paired improvements are consistent
            fail_mod = cfg.get("fail_every")
            fail_set = cfg.get("fail_indices", set())
            accepted = not (
                (fail_mod is not None and idx % fail_mod == 0)
                or (idx in fail_set)
            )
            fp_fail_mod = cfg.get("non_first_pass_every")
            first_pass = accepted and not (fp_fail_mod is not None and idx % fp_fail_mod == 1)

            prop_tok = cfg["propose_tokens"] + (idx % 7) * 50
            rev_tok = cfg["review_tokens"] + (idx % 5) * 20
            include_cost = cfg.get("include_cost", True)
            prop_cost = round(prop_tok * cfg.get("usd_per_token", 1e-5), 6) if include_cost else None
            rev_cost = round(rev_tok * cfg.get("usd_per_token", 1e-5), 6) if include_cost else None

            extra = []
            if not first_pass and accepted:
                extra.append({
                    "role": "retry",
                    "author": "astra",
                    "tokens": prop_tok // 4,
                    "cost_usd": round((prop_tok // 4) * cfg.get("usd_per_token", 1e-5), 6) if include_cost else None,
                    "failure": None,
                })

            calls = _make_calls(
                propose_tokens=prop_tok,
                review_tokens=rev_tok,
                propose_cost=prop_cost,
                review_cost=rev_cost,
                cached_tokens=prop_tok // 5,
                reasoning_tokens=prop_tok // 10,
                extra_calls=extra,
            )

            # Optional per-index mutations for testing failure modes
            mutate = cfg.get("mutate")
            run = {
                "accepted": accepted,
                "first_pass": first_pass,
                "elapsed_s": round(cfg.get("elapsed_s", 20.0) + (idx % 10) * 0.5, 3),
                "calls": calls,
                "guards": {g: True for g in eff.MANDATORY_GUARDS},
                "guard_failures": [],
            }
            if mutate:
                mutate(idx, lang, cat, run)
            runs[pol_id] = run

        records.append({
            "task_id": f"{prefix}-{idx:04d}",
            "language": lang,
            "category": cat,
            "project": project,
            "execution_order": "AB" if idx % 2 == 0 else "BA",
            "blind_review": True,
            "runs": runs,
        })
    return records


class EfficiencySnapshotContractTests(unittest.TestCase):
    """Verify public 0.28 efficiency_snapshot(calls, trials, verified, policy) contract."""

    def test_canary_recorded_runs_honest_no_false_success(self):
        canary = json.loads((ROOT / "benchmarks" / "climb_canary_183dd6d.json").read_text(encoding="utf-8"))

        neon_run = canary["runs"]["neon"]
        neon_eff = eff.efficiency_snapshot(neon_run["calls"], neon_run["trials"], neon_run["verified"], "balanced")
        self.assertEqual(
            set(neon_eff.keys()),
            {
                "policy", "calls", "reported", "tokens", "known_tokens",
                "cost_usd", "tokens_per_success", "verified_successes", "by_role", "points",
            },
        )
        self.assertEqual(neon_eff["policy"], "balanced")
        self.assertEqual(neon_eff["calls"], 1)
        self.assertEqual(neon_eff["reported"], 1)
        self.assertEqual(neon_eff["tokens"], 72967)
        self.assertEqual(neon_eff["known_tokens"], 72967)
        self.assertIsNone(neon_eff["cost_usd"])
        self.assertEqual(neon_eff["verified_successes"], 0)
        self.assertIsNone(neon_eff["tokens_per_success"])
        self.assertEqual(
            neon_eff["by_role"],
            [{"role": "propose", "author": "neon", "calls": 1, "reported": 1, "tokens": 72967}],
        )
        self.assertEqual(
            neon_eff["points"],
            [{"trial": 1, "tokens": 72967, "score": None, "outcome": "infra", "author": "neon"}],
        )

        # Astra had a kept trial (90.0), but final review vetoed -> verified=False -> 0 verified_successes!
        astra_run = canary["runs"]["astra"]
        astra_eff = eff.efficiency_snapshot(astra_run["calls"], astra_run["trials"], astra_run["verified"], "compact")
        self.assertEqual(astra_eff["policy"], "compact")
        self.assertEqual(astra_eff["calls"], 2)
        self.assertEqual(astra_eff["reported"], 2)
        self.assertEqual(astra_eff["tokens"], 45002 + 73172)
        self.assertEqual(astra_eff["known_tokens"], 118174)
        self.assertIsNone(astra_eff["cost_usd"])
        self.assertEqual(astra_eff["verified_successes"], 0)
        self.assertIsNone(astra_eff["tokens_per_success"])
        self.assertEqual(
            astra_eff["by_role"],
            [
                {"role": "propose", "author": "astra", "calls": 1, "reported": 1, "tokens": 45002},
                {"role": "final", "author": "neon", "calls": 1, "reported": 1, "tokens": 73172},
            ],
        )
        self.assertEqual(
            astra_eff["points"],
            [{"trial": 1, "tokens": 45002, "score": 90.0, "outcome": "kept", "author": "astra"}],
        )

    def test_verified_success_counts_all_roles_and_optional_cost(self):
        calls = [
            {"attempt": 1, "stage": "propose", "author": "astra", "tokens": 12000, "cost_usd": 0.12, "failure": None},
            {"attempt": 1, "stage": "review", "author": "neon", "tokens": 4000, "cost_usd": 0.04, "failure": "review_veto"},
            {"attempt": 2, "stage": "propose", "author": "neon", "tokens": 15000, "cost_usd": 0.15, "failure": None},
            {"attempt": 0, "stage": "final", "author": "astra", "tokens": 5000, "cost_usd": 0.05, "failure": None},
        ]
        trials = [
            {"trial": 1, "author": "astra", "score": 88.0, "outcome": "challenge"},
            {"trial": 2, "author": "neon", "score": 94.0, "outcome": "kept"},
        ]
        snap = eff.efficiency_snapshot(calls, trials, True, "balanced")
        self.assertEqual(snap["calls"], 4)
        self.assertEqual(snap["reported"], 4)
        self.assertEqual(snap["tokens"], 36000)
        self.assertEqual(snap["known_tokens"], 36000)
        self.assertAlmostEqual(snap["cost_usd"], 0.36, places=6)
        self.assertEqual(snap["verified_successes"], 1)
        self.assertEqual(snap["tokens_per_success"], 36000.0)
        # Trial 1 sums both propose + in-trial review for attempt 1
        self.assertEqual(snap["points"][0], {"trial": 1, "tokens": 16000, "score": 88.0, "outcome": "challenge", "author": "astra"})
        self.assertEqual(snap["points"][1], {"trial": 2, "tokens": 15000, "score": 94.0, "outcome": "kept", "author": "neon"})
        self.assertEqual(len(snap["by_role"]), 4)

    def test_false_success_guards_and_incomplete_telemetry(self):
        # 1. verified=True without any kept trial -> 0 verified_successes
        calls = [{"attempt": 1, "stage": "propose", "author": "astra", "tokens": 1000, "failure": None}]
        trials = [{"trial": 1, "author": "astra", "score": 80.0, "outcome": "noise"}]
        snap = eff.efficiency_snapshot(calls, trials, True, "full")
        self.assertEqual(snap["verified_successes"], 0)
        self.assertIsNone(snap["tokens_per_success"])

        # 2. verified=True when latest final call failed -> 0 verified_successes
        calls_final_fail = [
            {"attempt": 1, "stage": "propose", "author": "astra", "tokens": 1000, "failure": None},
            {"attempt": 0, "stage": "final", "author": "neon", "tokens": 2000, "failure": "review_veto"},
        ]
        trials_kept = [{"trial": 1, "author": "astra", "score": 90.0, "outcome": "kept"}]
        snap_fail = eff.efficiency_snapshot(calls_final_fail, trials_kept, True, "full")
        self.assertEqual(snap_fail["verified_successes"], 0)
        self.assertIsNone(snap_fail["tokens_per_success"])

        # 3. Recovered final call (interrupted then succeeded) -> verified_successes=1
        calls_recovered = [
            {"attempt": 1, "stage": "propose", "author": "astra", "tokens": 1000, "failure": None},
            {"attempt": 0, "stage": "final", "author": "neon", "tokens": 500, "failure": "interrupted"},
            {"attempt": 0, "stage": "final", "author": "neon", "tokens": 2000, "failure": None},
        ]
        snap_rec = eff.efficiency_snapshot(calls_recovered, trials_kept, True, "balanced")
        self.assertEqual(snap_rec["verified_successes"], 1)
        self.assertEqual(snap_rec["tokens"], 3500)
        self.assertEqual(snap_rec["tokens_per_success"], 3500.0)

        # 4. Partial missing tokens -> tokens=None, known_tokens=partial, tokens_per_success=None
        calls_partial = [
            {"attempt": 1, "stage": "propose", "author": "astra", "tokens": 1000, "cost_usd": 0.01, "failure": None},
            {"attempt": 0, "stage": "final", "author": "neon", "tokens": None, "failure": None},
        ]
        snap_partial = eff.efficiency_snapshot(calls_partial, trials_kept, True, "compact")
        self.assertEqual(snap_partial["calls"], 2)
        self.assertEqual(snap_partial["reported"], 1)
        self.assertIsNone(snap_partial["tokens"])
        self.assertEqual(snap_partial["known_tokens"], 1000)
        self.assertIsNone(snap_partial["cost_usd"])
        self.assertIsNone(snap_partial["tokens_per_success"])
        final_role = next(r for r in snap_partial["by_role"] if r["role"] == "final")
        self.assertIsNone(final_role["tokens"])

        # 5. Bool/negative/NaN tokens rejected cleanly; empty calls returns None total
        snap_bad = eff.efficiency_snapshot(
            [{"attempt": 1, "stage": "propose", "author": "astra", "tokens": True, "cost_usd": float("nan")}],
            trials_kept,
            True,
            None,
        )
        self.assertEqual(snap_bad["policy"], "balanced")
        self.assertEqual(snap_bad["reported"], 0)
        self.assertIsNone(snap_bad["tokens"])
        self.assertIsNone(snap_bad["cost_usd"])

        snap_empty = eff.efficiency_snapshot([], [], False, "")
        self.assertEqual(snap_empty["policy"], "balanced")
        self.assertEqual(snap_empty["calls"], 0)
        self.assertIsNone(snap_empty["tokens"])
        self.assertEqual(snap_empty["known_tokens"], 0)


class WorkPolicyVersioningTests(unittest.TestCase):
    """Verify versioned work policies, rollback chains, and immutable invariant enforcement."""

    def test_default_policies_and_rollback_chain(self):
        reg = eff.PolicyRegistry(eff.default_policies())
        self.assertEqual(reg.rollback_chain("v028-compact"), ["v028-compact", "v028-balanced", "v027-full"])
        diff = eff.diff_policies(reg.get("v027-full"), reg.get("v028-compact"))
        self.assertEqual(diff["context_policy"], {"from": "full", "to": "compact"})
        self.assertEqual(diff["reuse_repo_state"], {"from": False, "to": True})
        self.assertEqual(diff["handoff_conciseness"], {"from": "full", "to": "compact"})

    def test_immutable_invariants_cannot_be_weakened(self):
        base = {
            "policy_id": "bad-policy",
            "version": 2,
            "context_policy": "compact",
            "reuse_repo_state": True,
            "handoff_conciseness": "compact",
            "work_split": "staged",
            "author_order": ["astra", "neon"],
        }
        for bad_override in (
            {"require_tests": False},
            {"require_independent_review": False},
            {"preserve_holdout_freeze": False},
            {"preserve_permissions": False},
            {"preserve_approvals": False},
            {"invariants": {"require_independent_review": False}},
            {"skip_review": True},
            {"auto_deploy": True},
        ):
            with self.assertRaisesRegex(ValueError, "immutable_policy_violation"):
                eff.validate_work_policy({**base, **bad_override})

        with self.assertRaisesRegex(ValueError, "context_policy"):
            eff.validate_work_policy({**base, "context_policy": "ultra-minimal"})


class TokenAccountingAndHonestyTests(unittest.TestCase):
    """Verify separate cached/reasoning accounting, false-success blocking, and no agent ranking."""

    def test_cached_and_reasoning_tokens_never_double_counted(self):
        run = eff.normalize_task_run(
            {"task_id": "t-1", "language": "PL", "category": "naprawy"},
            {
                "accepted": True,
                "first_pass": True,
                "elapsed_s": 12.0,
                "calls": [
                    {
                        "role": "plan",
                        "author": "astra",
                        "input_tokens": 1000,
                        "output_tokens": 500,
                        "cached_tokens": 600,
                        "reasoning_tokens": 200,
                        "cost_usd": 0.01,
                    },
                    {
                        "role": "propose",
                        "author": "astra",
                        "tokens": 4000,
                        "input_tokens": 3000,
                        "output_tokens": 1000,
                        "cached_tokens": 1200,
                        "reasoning_tokens": 300,
                        "cost_usd": 0.03,
                    },
                    {
                        "role": "review",
                        "author": "neon",
                        "tokens": 2000,
                        "cost_usd": 0.02,
                    },
                ],
            },
            "v028-balanced",
        )
        # Total = (1000+500) + 4000 + 2000 = 7500; cached (1800) & reasoning (500) NOT added on top!
        self.assertEqual(run["tokens"], 7500)
        self.assertEqual(run["cached_tokens"], 1800)
        self.assertEqual(run["reasoning_tokens"], 500)
        self.assertEqual(run["category"], "bugfix")
        self.assertEqual(run["token_anomalies"], 0)

        summary = eff.summarize_policy_runs([run])
        self.assertEqual(summary["tokens"], 7500)
        self.assertEqual(summary["separate_token_components"]["cached_tokens"], 1800)
        self.assertEqual(summary["separate_token_components"]["reasoning_tokens"], 500)
        self.assertTrue(summary["contribution"]["agent_ranking_omitted"])
        self.assertEqual(summary["contribution"]["author"]["tokens"], 4000)
        self.assertEqual(summary["contribution"]["reviewer"]["tokens"], 2000)
        self.assertEqual(summary["contribution"]["coordination"]["tokens"], 1500)

    def test_guard_failure_blocks_false_success_and_veto_blocks_first_pass(self):
        guarded = eff.normalize_task_run(
            {"task_id": "t-guard", "language": "EN", "category": "tests"},
            {
                "accepted": True,
                "first_pass": True,
                "elapsed_s": 5.0,
                "guards": {"permissions": False, "tests": True},
                "calls": _make_calls(propose_tokens=1000, review_tokens=500),
            },
            "v028-compact",
        )
        self.assertFalse(guarded["accepted"])
        self.assertFalse(guarded["first_pass"])
        self.assertTrue(guarded["false_success_blocked"])
        self.assertEqual(guarded["guard_failures"], ["permissions"])

        vetoed = eff.normalize_task_run(
            {"task_id": "t-veto", "language": "PL", "category": "refactor"},
            {
                "accepted": True,
                "first_pass": True,  # falsely claimed first_pass despite review_veto
                "elapsed_s": 10.0,
                "calls": [
                    {"role": "propose", "author": "astra", "tokens": 2000, "failure": None},
                    {"role": "review", "author": "neon", "tokens": 1000, "failure": "review_veto"},
                    {"role": "propose", "author": "astra", "tokens": 1800, "failure": None},
                    {"role": "final", "author": "neon", "tokens": 900, "failure": None},
                ],
            },
            "v028-compact",
        )
        self.assertTrue(vetoed["accepted"])
        self.assertFalse(vetoed["first_pass"])
        self.assertEqual(vetoed["review_veto_calls"], 1)
        self.assertEqual(vetoed["provider_failure_calls"], 0)


class Holdout300AndGatesTests(unittest.TestCase):
    """Verify full 300-task disjoint holdout evaluation and every 0.28 acceptance gate."""

    def setUp(self):
        self.policies = {p["policy_id"]: p for p in eff.default_policies()}
        self.base_pol = self.policies["v027-full"]
        self.cand_pol = self.policies["v028-compact"]

    def _passing_300_records(self, *, include_cost: bool = True, cand_overrides: dict | None = None):
        # Base: 24/300 fail (92% pass), 240/300 first-pass (80%), ~100k tokens/task
        base_fails = set(list(sorted(set(range(0, 300, 13)) | {299}))[:24])
        # Cand: 8/300 fail evenly spaced across the 300 tasks (97.33% pass -> >=95% AND 66.7% fewer failures!)
        cand_fails = set(sorted(base_fails)[::3])
        cand_cfg = {
            "propose_tokens": 32000,
            "review_tokens": 10000,
            "fail_indices": cand_fails,
            "non_first_pass_every": 25,  # ~93% first-pass
            "elapsed_s": 19.5,
            "include_cost": include_cost,
            "usd_per_token": 1e-5,
        }
        if cand_overrides:
            cand_cfg.update(cand_overrides)
        return _build_balanced_split(
            "hold",
            300,
            {
                "v027-full": {
                    "propose_tokens": 76000,
                    "review_tokens": 24000,
                    "fail_indices": base_fails,
                    "non_first_pass_every": 8,
                    "elapsed_s": 20.0,
                    "include_cost": include_cost,
                    "usd_per_token": 1e-5,
                },
                "v028-compact": cand_cfg,
            },
        )

    def test_required_evidence_and_strict_boolean_inputs(self):
        for key in ("blind_review", "execution_order", "guards", "tests"):
            rows = self._passing_300_records()
            run = rows[0]["runs"]["v028-compact"]
            if key == "tests":
                run["guards"].pop(key)
            elif key == "guards":
                run.pop(key)
            else:
                rows[0].pop(key)
            report = eff.evaluate_paired_comparison(rows, self.base_pol, self.cand_pol, bootstrap_resamples=100)
            self.assertFalse(report["coverage_and_honesty"]["savings_claim_allowed"], key)
        run["accepted"] = "false"
        with self.assertRaisesRegex(ValueError, "expected_boolean"):
            eff.normalize_task_run(rows[0], run, "v028-compact")

    def test_diagnostics_cannot_issue_release_claims(self):
        rows = self._passing_300_records(include_cost=True)
        for settings in (dict(provenance=""), dict(provenance="unknown"), dict(provenance="demo"),
                         dict(split_name="dev"), dict(require_holdout_gates=False),
                         dict(min_holdout_tasks=1)):
            with self.subTest(settings=settings):
                report = eff.evaluate_paired_comparison(
                    rows[:200] if "min_holdout_tasks" in settings else rows, self.base_pol, self.cand_pol,
                    bootstrap_resamples=100, **settings)
                self.assertNotEqual(report["verdict"], "PASS_028_TARGETS")
                self.assertFalse(report["coverage_and_honesty"]["savings_claim_allowed"])
                self.assertFalse(report["economics"]["token_savings_claimed"])
                self.assertIsNone(report["economics"]["breakeven_accepted_tasks_tokens"])

    def test_inconsistent_totals_and_reserved_holdout(self):
        snap = eff.efficiency_snapshot([dict(tokens=5, input_tokens=7, output_tokens=4)], [], False)
        self.assertIsNone(snap["tokens"])
        with tempfile.TemporaryDirectory() as work:
            receipt = Path(work) / "holdout.json"
            args = (receipt, "abc", "baseline", "candidate", "PENDING")
            eff._check_and_write_holdout_receipt(*args)
            with self.assertRaises(eff.HoldoutReplayError):
                eff._check_and_write_holdout_receipt(*args)
            self.assertEqual(json.loads(receipt.read_text())["verdict"], "PENDING")

    def test_300_task_holdout_passes_all_028_gates_with_ci_and_breakeven(self):
        records = self._passing_300_records(include_cost=True)
        report = eff.evaluate_paired_comparison(
            records,
            self.base_pol,
            self.cand_pol,
            split_name="holdout",
            require_holdout_gates=True,
            bootstrap_resamples=600,
            seed=42,
            search_tokens=5_000_000,
            search_cost_usd=50.0,
        )
        self.assertEqual(report["verdict"], "PASS_028_TARGETS")
        self.assertTrue(report["coverage_and_honesty"]["savings_claim_allowed"])
        self.assertEqual(report["gates"]["token_efficiency"]["status"], "passed")
        self.assertGreaterEqual(report["deltas"]["tokens_per_success_reduction_pct"], 50.0)
        self.assertTrue(report["confidence_intervals"]["tokens_per_success_reduction_pct"]["excludes_zero_positive"])
        self.assertEqual(report["gates"]["quality"]["status"], "passed")
        self.assertGreaterEqual(report["candidate"]["pass_rate"], 0.95)
        self.assertTrue(report["confidence_intervals"]["pass_rate_delta_pp"]["excludes_zero_positive"])
        self.assertEqual(report["gates"]["first_pass"]["status"], "passed")
        self.assertGreaterEqual(report["candidate"]["first_pass_rate"], 0.90)
        self.assertEqual(report["gates"]["monetary_cost"]["status"], "passed")
        self.assertEqual(report["gates"]["guardrails"]["status"], "passed")
        self.assertEqual(report["gates"]["holdout_integrity"]["status"], "passed")
        self.assertTrue(report["stratification"]["by_language"]["balanced"])
        self.assertTrue(report["stratification"]["by_category"]["balanced"])
        # Breakeven math check
        econ = report["economics"]
        self.assertTrue(econ["token_savings_claimed"])
        self.assertTrue(econ["monetary_savings_claimed"])
        expected_be = math.ceil(5_000_000 / econ["token_savings_per_accepted_task"])
        self.assertEqual(econ["breakeven_accepted_tasks_tokens"], expected_be)
        expected_usd_be = math.ceil(50.0 / econ["cost_savings_per_accepted_task_usd"])
        self.assertEqual(econ["breakeven_accepted_tasks_usd"], expected_usd_be)

        # Owner-view filter by PL + bugfix
        sliced = eff.filter_owner_view(records, self.base_pol, self.cand_pol, language="PL", category="bugfix", bootstrap_resamples=200)
        self.assertEqual(sliced["pairing"]["matched_tasks"], 30)
        self.assertEqual(sliced["filters"], {"project": None, "category": "bugfix", "language": "PL"})

    def test_missing_billing_marks_monetary_unverified_not_claimed(self):
        records = self._passing_300_records(include_cost=False)
        report = eff.evaluate_paired_comparison(
            records, self.base_pol, self.cand_pol, bootstrap_resamples=400, seed=7
        )
        self.assertEqual(report["verdict"], "PASS_028_TARGETS")
        self.assertEqual(report["gates"]["monetary_cost"]["status"], "unverified")
        self.assertFalse(report["economics"]["monetary_savings_claimed"])
        self.assertTrue(report["economics"]["token_savings_claimed"])
        self.assertIsNone(report["deltas"]["cost_per_success_reduction_pct"])

    def test_complete_billing_below_40pct_rejects_candidate(self):
        # Candidate saves >50% tokens, but uses 2x more expensive tokens/USD so USD drops only ~15%
        records = self._passing_300_records(include_cost=True, cand_overrides={"usd_per_token": 1.9e-5})
        report = eff.evaluate_paired_comparison(
            records, self.base_pol, self.cand_pol, bootstrap_resamples=400, seed=7
        )
        self.assertEqual(report["gates"]["token_efficiency"]["status"], "passed")
        self.assertEqual(report["gates"]["monetary_cost"]["status"], "failed")
        self.assertEqual(report["verdict"], "REJECT_CANDIDATE")

    def test_quality_dual_rule_requires_both_95pct_and_fail_halving(self):
        # Base 92% (24 fails) -> 95.33% (14 fails): passes >=95% floor, FAILS <=12 failures (50% halving)!
        base_fails = set(range(0, 24))
        cand_fails = set(range(0, 14))
        records = self._passing_300_records(cand_overrides={"fail_indices": cand_fails})
        for idx, rec in enumerate(records):
            rec["runs"]["v027-full"]["accepted"] = idx not in base_fails
            rec["runs"]["v027-full"]["first_pass"] = idx not in base_fails
        report = eff.evaluate_paired_comparison(
            records, self.base_pol, self.cand_pol, bootstrap_resamples=400, seed=11
        )
        self.assertEqual(report["gates"]["quality"]["status"], "failed")
        self.assertEqual(report["gates"]["quality"]["required_pass_rate"], 0.96)
        self.assertEqual(report["verdict"], "REJECT_CANDIDATE")

    def test_guardrail_failures_critical_stratum_and_latency(self):
        # 1. Critical guard failure
        def _break_guard(idx, _lang, _cat, run):
            if idx == 15:
                run["guards"]["negation"] = False

        rec_guard = self._passing_300_records(cand_overrides={"mutate": _break_guard})
        rep_guard = eff.evaluate_paired_comparison(rec_guard, self.base_pol, self.cand_pol, bootstrap_resamples=200)
        self.assertEqual(rep_guard["gates"]["guardrails"]["status"], "failed")
        self.assertFalse(rep_guard["gates"]["guardrails"]["critical_ok"])
        self.assertEqual(rep_guard["verdict"], "REJECT_CANDIDATE")

        # 2. Category regression > 2pp (break 4 planning tasks out of 60 -> -6.7pp in planning)
        def _regress_planning(idx, _lang, cat, run):
            if cat == "planning" and idx < 40:
                run["accepted"] = False
                run["first_pass"] = False

        rec_cat = self._passing_300_records(cand_overrides={"mutate": _regress_planning})
        rep_cat = eff.evaluate_paired_comparison(rec_cat, self.base_pol, self.cand_pol, bootstrap_resamples=200)
        self.assertFalse(rep_cat["gates"]["guardrails"]["stratum_ok"])
        self.assertTrue(any(r["stratum"] == "planning" for r in rep_cat["gates"]["guardrails"]["stratum_regressions"]))
        self.assertEqual(rep_cat["verdict"], "REJECT_CANDIDATE")

        # 3. Latency p95 regression > 5% (+15%)
        rec_lat = self._passing_300_records(cand_overrides={"elapsed_s": 24.5})
        rep_lat = eff.evaluate_paired_comparison(rec_lat, self.base_pol, self.cand_pol, bootstrap_resamples=200)
        self.assertEqual(rep_lat["gates"]["guardrails"]["p95_latency_status"], "failed")
        self.assertEqual(rep_lat["verdict"], "REJECT_CANDIDATE")

    def test_missing_telemetry_provider_outage_and_synthetic_block_savings(self):
        # 1. Single missing token count -> savings blocked & INCONCLUSIVE
        def _drop_one_token(idx, _lang, _cat, run):
            if idx == 5:
                run["calls"][0]["tokens"] = None

        rec_missing = self._passing_300_records(cand_overrides={"mutate": _drop_one_token})
        rep_missing = eff.evaluate_paired_comparison(rec_missing, self.base_pol, self.cand_pol, bootstrap_resamples=200)
        self.assertFalse(rep_missing["coverage_and_honesty"]["savings_claim_allowed"])
        self.assertIn("incomplete_token_telemetry", rep_missing["coverage_and_honesty"]["savings_blockers"])
        self.assertIsNone(rep_missing["deltas"]["tokens_per_success_reduction_pct"])
        self.assertEqual(rep_missing["verdict"], "INCONCLUSIVE")

        # 2. Single provider outage -> savings blocked & INCONCLUSIVE
        def _inject_outage(idx, _lang, _cat, run):
            if idx == 12:
                run["calls"][1]["failure"] = "idle_timeout"

        rec_outage = self._passing_300_records(cand_overrides={"mutate": _inject_outage})
        rep_outage = eff.evaluate_paired_comparison(rec_outage, self.base_pol, self.cand_pol, bootstrap_resamples=200)
        self.assertTrue(rep_outage["coverage_and_honesty"]["provider_failures_present"])
        self.assertFalse(rep_outage["coverage_and_honesty"]["savings_claim_allowed"])
        self.assertEqual(rep_outage["verdict"], "INCONCLUSIVE")

        # 3. Synthetic provenance -> NEVER passes production gates or claims savings
        rec_syn = self._passing_300_records()
        rep_syn = eff.evaluate_paired_comparison(
            rec_syn, self.base_pol, self.cand_pol, bootstrap_resamples=200, provenance="synthetic"
        )
        self.assertFalse(rep_syn["measured_provenance"])
        self.assertFalse(rep_syn["coverage_and_honesty"]["savings_claim_allowed"])
        self.assertEqual(rep_syn["verdict"], "INCONCLUSIVE")

        # 4. Under-sized holdout (< 300 tasks) -> INCONCLUSIVE even when point metrics pass
        rec_small = self._passing_300_records()[:100]
        rep_small = eff.evaluate_paired_comparison(rec_small, self.base_pol, self.cand_pol, bootstrap_resamples=200)
        self.assertEqual(rep_small["gates"]["holdout_integrity"]["status"], "failed")
        self.assertIn("holdout_tasks_below_minimum:100<300", rep_small["inconclusive_reasons"])
        self.assertEqual(rep_small["verdict"], "INCONCLUSIVE")

        # 5. Zero accepted tasks -> savings blocked, tokens_per_success None
        rec_zero = self._passing_300_records(cand_overrides={"fail_indices": set(range(300))})
        rep_zero = eff.evaluate_paired_comparison(rec_zero, self.base_pol, self.cand_pol, bootstrap_resamples=100)
        self.assertEqual(rep_zero["candidate"]["accepted"], 0)
        self.assertIsNone(rep_zero["candidate"]["tokens_per_success"])
        self.assertFalse(rep_zero["coverage_and_honesty"]["savings_claim_allowed"])
        self.assertIn("zero_verified_successes", rep_zero["coverage_and_honesty"]["savings_blockers"])

        # 6. Missing paired candidate task -> incomplete pairing blocks savings
        rec_unpaired = self._passing_300_records()
        del rec_unpaired[0]["runs"]["v028-compact"]
        rep_unpaired = eff.evaluate_paired_comparison(rec_unpaired, self.base_pol, self.cand_pol, bootstrap_resamples=100)
        self.assertFalse(rep_unpaired["pairing"]["pairing_complete"])
        self.assertEqual(rep_unpaired["pairing"]["missing_cand_tasks"], ["hold-0000"])
        self.assertFalse(rep_unpaired["coverage_and_honesty"]["savings_claim_allowed"])
        self.assertEqual(rep_unpaired["verdict"], "INCONCLUSIVE")

    def test_first_pass_below_90_and_language_regression_reject(self):
        # 1. First-pass < 90% (every 6th task not first-pass -> ~83%)
        rec_fp = self._passing_300_records(cand_overrides={"non_first_pass_every": 6})
        rep_fp = eff.evaluate_paired_comparison(rec_fp, self.base_pol, self.cand_pol, bootstrap_resamples=200)
        self.assertEqual(rep_fp["gates"]["first_pass"]["status"], "failed")
        self.assertEqual(rep_fp["verdict"], "REJECT_CANDIDATE")

        # 2. Language PL regresses > 2pp (fail 20 PL tasks out of 150)
        def _regress_pl(idx, lang, _cat, run):
            if lang == "PL" and idx < 40:
                run["accepted"] = False
                run["first_pass"] = False

        rec_pl = self._passing_300_records(cand_overrides={"mutate": _regress_pl})
        rep_pl = eff.evaluate_paired_comparison(rec_pl, self.base_pol, self.cand_pol, bootstrap_resamples=200)
        self.assertFalse(rep_pl["gates"]["guardrails"]["stratum_ok"])
        self.assertTrue(any(r["axis"] == "language" and r["stratum"] == "PL" for r in rep_pl["gates"]["guardrails"]["stratum_regressions"]))
        self.assertEqual(rep_pl["verdict"], "REJECT_CANDIDATE")


class BoundedHillClimbAndCLITests(unittest.TestCase):
    """Verify actual bounded dev hill climbing, one-shot holdout, leakage guards, and CLI."""

    def _build_climb_dataset(self):
        policies = [
            *eff.default_policies(),
            {
                "policy_id": "v028-slow-compact",
                "version": 4,
                "parent_id": "v028-compact",
                "parent_version": 3,
                "context_policy": "compact",
                "reuse_repo_state": True,
                "handoff_conciseness": "compact",
                "work_split": "parallel",
                "author_order": ["astra", "neon"],
                "notes": "Tries parallel split but blows latency p95.",
            },
            {
                "policy_id": "v028-skip-review-illegal",
                "version": 5,
                "parent_id": "v028-compact",
                "context_policy": "compact",
                "reuse_repo_state": True,
                "handoff_conciseness": "compact",
                "work_split": "staged",
                "author_order": ["astra", "neon"],
                "require_independent_review": False,
            },
        ]

        dev_profiles = {
            "v027-full": {
                "propose_tokens": 76000,
                "review_tokens": 24000,
                "fail_indices": {0, 10, 20, 30},  # 90% on 40 dev tasks
                "non_first_pass_every": 8,
                "elapsed_s": 20.0,
            },
            "v028-balanced": {
                "propose_tokens": 50000,
                "review_tokens": 16000,
                "fail_indices": {0, 20},  # 95%
                "non_first_pass_every": 15,
                "elapsed_s": 19.5,
            },
            "v028-compact": {
                "propose_tokens": 31000,
                "review_tokens": 10000,
                "fail_indices": {0},  # 97.5%
                "non_first_pass_every": 25,
                "elapsed_s": 19.0,
            },
            "v028-slow-compact": {
                "propose_tokens": 25000,
                "review_tokens": 8000,
                "fail_indices": {0},
                "non_first_pass_every": 25,
                "elapsed_s": 28.0,  # > +5% p95 latency regression!
            },
        }
        dev_records = _build_balanced_split("dev", 40, dev_profiles)

        base_h_fails = set(range(0, 300, 13)) | {299}
        base_h_fails = set(list(sorted(base_h_fails))[:24])  # 92%
        compact_h_fails = set(list(sorted(base_h_fails))[:9])  # 97%
        holdout_records = _build_balanced_split(
            "holdout",
            300,
            {
                "v027-full": {
                    "propose_tokens": 76000,
                    "review_tokens": 24000,
                    "fail_indices": base_h_fails,
                    "non_first_pass_every": 8,
                    "elapsed_s": 20.0,
                },
                "v028-compact": {
                    "propose_tokens": 31000,
                    "review_tokens": 10000,
                    "fail_indices": compact_h_fails,
                    "non_first_pass_every": 25,
                    "elapsed_s": 19.2,
                },
            },
        )
        return {
            "provenance": "measured",
            "baseline_policy_id": "v027-full",
            "policies": policies,
            "dev": dev_records,
            "holdout": holdout_records,
        }

    def test_bounded_hill_climb_and_one_shot_holdout_receipt(self):
        ds = self._build_climb_dataset()
        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp) / "holdout.receipt.json"
            report = eff.hill_climb_policies(
                policies=ds["policies"],
                dev_records=ds["dev"],
                baseline_policy_id=ds["baseline_policy_id"],
                holdout_records=ds["holdout"],
                max_steps=8,
                patience=3,
                bootstrap_resamples=500,
                seed=123,
                holdout_receipt_path=receipt,
            )

            # Check dev trajectory: illegal rejected, balanced kept, compact kept, slow rejected
            outcomes = {row["policy_id"]: row["outcome"] for row in report["dev_search"]["trajectory"]}
            self.assertEqual(outcomes["v028-skip-review-illegal"], "immutable_violation")
            self.assertEqual(outcomes["v028-balanced"], "kept")
            self.assertEqual(outcomes["v028-compact"], "kept")
            self.assertEqual(outcomes["v028-slow-compact"], "latency_regression")

            # Recommendation & no auto-deployment
            rec = report["recommendation"]
            self.assertEqual(rec["status"], "RECOMMEND_CANDIDATE")
            self.assertEqual(rec["recommended_policy_id"], "v028-compact")
            self.assertEqual(rec["recommended_context_policy"], "compact")
            self.assertEqual(rec["rollback_policy_id"], "v027-full")
            self.assertFalse(rec["auto_deploy"])
            self.assertTrue(rec["requires_owner_approval"])
            self.assertTrue(report["splits"]["disjoint_verified"])
            self.assertTrue(report["splits"]["holdout_evaluated_once"])

            # Honest search cost includes baseline + all evaluated dev candidates
            self.assertIsNotNone(report["dev_search"]["search_tokens"])
            self.assertGreater(report["dev_search"]["search_tokens"], 0)
            self.assertIsNotNone(report["holdout_evaluation"]["economics"]["breakeven_accepted_tasks_tokens"])

            # Human summaries render cleanly in both EN and PL
            en_md = eff.render_human_summary(report, lang="en")
            pl_md = eff.render_human_summary(report, lang="pl")
            self.assertIn("RECOMMEND_CANDIDATE", en_md)
            self.assertIn("context_policy=compact", en_md)
            self.assertIn("Podsumowanie optymalizacji polityki pracy", pl_md)

            # One-shot holdout enforcement: second run against same receipt fails closed!
            self.assertTrue(receipt.is_file())
            with self.assertRaises(eff.HoldoutReplayError):
                eff.hill_climb_policies(
                    policies=ds["policies"],
                    dev_records=ds["dev"],
                    baseline_policy_id=ds["baseline_policy_id"],
                    holdout_records=ds["holdout"],
                    bootstrap_resamples=200,
                    holdout_receipt_path=receipt,
                )

    def test_dev_holdout_leakage_raises_before_search(self):
        ds = self._build_climb_dataset()
        ds["holdout"][0]["task_id"] = ds["dev"][0]["task_id"]
        with self.assertRaisesRegex(ValueError, "dev_holdout_leakage"):
            eff.hill_climb_policies(
                policies=ds["policies"],
                dev_records=ds["dev"],
                baseline_policy_id=ds["baseline_policy_id"],
                holdout_records=ds["holdout"],
                bootstrap_resamples=100,
            )

    def test_budget_limits_and_keep_baseline_skip_holdout(self):
        ds = self._build_climb_dataset()
        # Tight search token budget stops before evaluating candidates
        rep_budget = eff.hill_climb_policies(
            policies=ds["policies"][:3],
            dev_records=ds["dev"],
            baseline_policy_id="v027-full",
            holdout_records=ds["holdout"],
            max_search_tokens=1,
            bootstrap_resamples=100,
        )
        self.assertEqual(rep_budget["dev_search"]["stop_reason"], "token_budget")
        self.assertEqual(rep_budget["recommendation"]["status"], "KEEP_BASELINE")
        self.assertEqual(rep_budget["recommendation"]["recommended_context_policy"], "full")
        self.assertFalse(rep_budget["splits"]["holdout_evaluated_once"])
        self.assertIsNone(rep_budget["holdout_evaluation"])

        # Dev-only run (no holdout supplied) stays INCONCLUSIVE and does not auto-deploy
        rep_dev_only = eff.hill_climb_policies(
            policies=ds["policies"][:3],
            dev_records=ds["dev"],
            baseline_policy_id="v027-full",
            holdout_records=None,
            bootstrap_resamples=200,
        )
        self.assertEqual(rep_dev_only["recommendation"]["status"], "INCONCLUSIVE")
        self.assertEqual(rep_dev_only["recommendation"]["dev_champion_policy_id"], "v028-compact")
        self.assertEqual(rep_dev_only["recommendation"]["recommended_policy_id"], "v027-full")
        self.assertFalse(rep_dev_only["recommendation"]["auto_deploy"])

        # max_steps=1 stops after first candidate
        rep_max_steps = eff.hill_climb_policies(
            policies=ds["policies"][:4],
            dev_records=ds["dev"],
            baseline_policy_id="v027-full",
            holdout_records=None,
            max_steps=1,
            bootstrap_resamples=100,
        )
        self.assertEqual(rep_max_steps["dev_search"]["stop_reason"], "max_steps")
        self.assertEqual(rep_max_steps["dev_search"]["steps_evaluated"], 1)

    def test_cli_snapshot_validate_evaluate_and_climb(self):
        script = str(ROOT / "skill" / "scripts" / "nestra_efficiency.py")
        canary = str(ROOT / "benchmarks" / "climb_canary_183dd6d.json")

        # 1. snapshot subcommand on real canary file
        proc_snap = subprocess.run(
            [sys.executable, script, "snapshot", "--input", canary, "--run", "astra", "--policy", "balanced"],
            check=True,
            capture_output=True,
            text=True,
        )
        snap = json.loads(proc_snap.stdout)
        self.assertEqual(snap["tokens"], 118174)
        self.assertEqual(snap["verified_successes"], 0)
        self.assertIsNone(snap["tokens_per_success"])

        # 2. validate, evaluate, climb on dataset file
        ds = self._build_climb_dataset()
        # Remove intentionally illegal policy for strict validate pass
        ds_clean = {**ds, "policies": ds["policies"][:4]}
        with tempfile.TemporaryDirectory() as tmp:
            ds_path = Path(tmp) / "dataset.json"
            json_out = Path(tmp) / "rec.json"
            md_out = Path(tmp) / "summary.md"
            receipt = Path(tmp) / "receipt.json"
            ds_path.write_text(json.dumps(ds_clean), encoding="utf-8")

            proc_val = subprocess.run(
                [sys.executable, script, "validate", "--dataset", str(ds_path)],
                check=True,
                capture_output=True,
                text=True,
            )
            audit = json.loads(proc_val.stdout)
            self.assertTrue(audit["valid"])
            self.assertTrue(audit["disjoint"])

            subprocess.run(
                [
                    sys.executable, script, "climb",
                    "--dataset", str(ds_path),
                    "--bootstrap", "400",
                    "--holdout-receipt", str(receipt),
                    "--json-out", str(json_out),
                    "--md-out", str(md_out),
                    "--lang", "en",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            rec_doc = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertEqual(rec_doc["recommendation"]["status"], "RECOMMEND_CANDIDATE")
            self.assertEqual(rec_doc["recommendation"]["recommended_context_policy"], "compact")
            self.assertFalse(rec_doc["recommendation"]["auto_deploy"])
            self.assertIn("RECOMMEND_CANDIDATE", md_out.read_text(encoding="utf-8"))

            # 3. evaluate CLI subcommand with owner-view filter (--language PL --no-holdout-gates)
            eval_json = Path(tmp) / "eval_pl.json"
            eval_md = Path(tmp) / "eval_pl.md"
            subprocess.run(
                [
                    sys.executable, script, "evaluate",
                    "--dataset", str(ds_path),
                    "--split", "holdout",
                    "--baseline", "v027-full",
                    "--candidate", "v028-compact",
                    "--language", "PL",
                    "--no-holdout-gates",
                    "--bootstrap", "200",
                    "--json-out", str(eval_json),
                    "--md-out", str(eval_md),
                    "--lang", "pl",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            eval_doc = json.loads(eval_json.read_text(encoding="utf-8"))
            self.assertEqual(eval_doc["pairing"]["matched_tasks"], 150)
            self.assertIn("Weryfikacja sparowana", eval_md.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
