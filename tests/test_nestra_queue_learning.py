"""Offline tests for Nestra 0.31 physical device evidence provenance & learning gates."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "scripts"
TESTS_DIR = ROOT / "tests"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import nestra_efficiency as eff  # noqa: E402
import nestra_learning as nl  # noqa: E402
import nestra_queue as nq  # noqa: E402
from test_nestra_queue import FakeClock, MockPipelineService, _tree_fingerprint  # noqa: E402

BASE_HEAD = "a" * 40
CAND_HEAD = "b" * 40
OTHER_HEAD = "c" * 40


def _write_physical_pairs(
    path: Path,
    *,
    scenario: str = "app_chat",
    n_pairs: int = 100,
    source: str = "physical_device",
    device: str = "iPhone 16 Pro",
    os_version: str = "iOS 19.2",
    build_config: str = "Release",
    network_profile: str = "LAN",
    dataset_id: str = "chat-10k-v1",
    dataset_split: str = "holdout",
    warmup: str = "3_discarded",
    baseline_head: str | None = BASE_HEAD,
    candidate_head: str | None = CAND_HEAD,
    cand_device_override: str | None = None,
    base_ms: float = 520.0,
    cand_ms: float = 195.0,
    base_mem: float = 240.0,
    cand_mem: float = 145.0,
    base_hitches: float = 50.0,
    cand_hitches: float = 12.0,
    functional_ok: bool = True,
) -> Path:
    lines: list[str] = []
    for i in range(n_pairs):
        order = "AB" if i % 2 == 0 else "BA"
        jitter = (i % 9) * 1.5
        b_obs: dict[str, Any] = {
            "duration_ms": round(base_ms + jitter, 2),
            "phases_ms": {"network": 18.0, "host": 180.0, "decode": 140.0, "render": 182.0 + jitter},
            "memory_mb": base_mem,
            "hitches_ms_per_min": base_hitches,
            "energy": 14.0,
            "functional_ok": True,
            "source": source,
            "device": device,
            "os_version": os_version,
            "build_config": build_config,
            "network_profile": network_profile,
            "dataset_id": dataset_id,
            "dataset_split": dataset_split,
        }
        c_obs: dict[str, Any] = {
            "duration_ms": round(cand_ms + jitter * 0.5, 2),
            "phases_ms": {"network": 18.0, "host": 55.0, "decode": 58.0, "render": 64.0 + jitter * 0.5},
            "memory_mb": cand_mem,
            "hitches_ms_per_min": cand_hitches,
            "energy": 13.5,
            "functional_ok": functional_ok,
            "source": source,
            "device": cand_device_override or device,
            "os_version": os_version,
            "build_config": build_config,
            "network_profile": network_profile,
            "dataset_id": dataset_id,
            "dataset_split": dataset_split,
        }
        if baseline_head is not None:
            b_obs["head"] = baseline_head
        if candidate_head is not None:
            c_obs["head"] = candidate_head
        rec = {
            "pair_id": i + 1,
            "scenario": scenario,
            "order": order,
            "warmup": warmup,
            "baseline": b_obs,
            "candidate": c_obs,
        }
        lines.append(json.dumps(rec))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _make_balanced_efficiency_dataset(
    *,
    dev_tasks: int = 40,
    holdout_tasks: int = 300,
    provenance: str = "measured",
    blind_review: bool = True,
    single_order: bool = False,
    overlap: bool = False,
    candidate_pass_fail_mod: int | None = 50,
    candidate_tokens_scale: float = 0.40,
    incomplete_tokens_on_zero: bool = False,
) -> dict[str, Any]:
    policies = eff.default_policies()
    langs = eff.REQUIRED_LANGUAGES
    cats = eff.REQUIRED_CATEGORIES
    all_guards = {g: True for g in eff.MANDATORY_GUARDS}

    def _build_split(prefix: str, n: int) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for idx in range(n):
            lang = langs[idx % len(langs)]
            cat = cats[(idx // len(langs)) % len(cats)]
            order = "AB" if single_order else ("AB" if idx % 2 == 0 else "BA")

            # Baseline: 90% pass (10% fail), 10000 tokens
            b_accepted = (idx % 10) != 0
            b_fp = b_accepted and (idx % 5 != 1)
            b_tokens = 10000 + (idx % 5) * 100

            # Candidate: >=98% pass (>=50% fail halving & >=95% floor), >=50% token reduction
            c_accepted = True if candidate_pass_fail_mod is None else ((idx % candidate_pass_fail_mod) != 0)
            c_fp = c_accepted and (idx % 20 != 1)  # >=95% first-pass
            c_tokens: int | None = int(b_tokens * candidate_tokens_scale)
            if incomplete_tokens_on_zero and idx == 0:
                c_tokens = None

            def _run(acc: bool, fp: bool, tok: int | None, lat: float) -> dict[str, Any]:
                prop_t = int(tok * 0.7) if tok is not None else None
                rev_t = (tok - prop_t) if (tok is not None and prop_t is not None) else None
                return {
                    "accepted": acc,
                    "first_pass": fp,
                    "elapsed_s": lat,
                    "guards": dict(all_guards),
                    "calls": [
                        {"role": "propose", "author": "astra", "tokens": prop_t, "cost_usd": None, "failure": None},
                        {"role": "review", "author": "neon", "tokens": rev_t, "cost_usd": None, "failure": None},
                    ],
                }

            rows.append({
                "task_id": f"{prefix}-{idx:04d}",
                "language": lang,
                "category": cat,
                "project": "nestra-mobile" if idx % 2 == 0 else "nestra-host",
                "execution_order": order,
                "blind_review": blind_review,
                "runs": {
                    "v027-full": _run(b_accepted, b_fp, b_tokens, 20.0 + (idx % 4)),
                    "v028-balanced": _run(c_accepted, c_fp, int(b_tokens * 0.75) if c_tokens is not None else None, 19.0),
                    "v028-compact": _run(c_accepted, c_fp, c_tokens, 18.0 + (idx % 4)),
                },
            })
        return rows

    dev = _build_split("dev", dev_tasks)
    holdout = _build_split("dev" if overlap else "holdout", holdout_tasks)
    return {
        "provenance": provenance,
        "baseline_policy_id": "v027-full",
        "policies": policies,
        "dev": dev,
        "holdout": holdout,
    }


class TestDeviceEvidenceProvenance(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.clock = FakeClock()
        self.svc = MockPipelineService(self.clock)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_valid_physical_release_import_and_head_binding(self) -> None:
        state = self.svc.create_pipeline(self.root, "pipe-perf", candidate_head=CAND_HEAD)
        obs = _write_physical_pairs(self.root / "obs.jsonl")

        # Before import: device_verified is False with zero side effects
        fp0 = _tree_fingerprint(state)
        self.assertFalse(nq.device_verified(state, CAND_HEAD, "app_chat"))
        self.assertEqual(fp0, _tree_fingerprint(state))

        res = nq.import_device_evidence(
            state,
            obs,
            candidate_head=CAND_HEAD,
            baseline_head=BASE_HEAD,
            expected_device="iPhone 16 Pro",
            expected_os_version="iOS 19.2",
            expected_network_profile="LAN",
            expected_dataset_id="chat-10k-v1",
            expected_warmup="3_discarded",
            require_all_guards=True,
            require_release_targets=True,
        )
        self.assertTrue(res["all_verified"])
        self.assertEqual(res["overall_verdict"], "ACCEPT")
        self.assertTrue(nq.device_verified(state, CAND_HEAD, "app_chat"))
        self.assertEqual(nq.extras(state), {"device_verified": True})

        # Strictly bound to HEAD and scenario: different HEAD or scenario -> False!
        self.assertFalse(nq.device_verified(state, OTHER_HEAD, "app_chat"))
        self.assertFalse(nq.device_verified(state, BASE_HEAD, "app_chat"))
        self.assertFalse(nq.device_verified(state, CAND_HEAD, "app_start"))
        self.assertFalse(nq.device_verified(state, "short-sha", "app_chat"))

        # Read-only verification leaves zero side effects
        fp1 = _tree_fingerprint(state)
        self.assertTrue(nq.device_verified(state, CAND_HEAD, "app_chat"))
        self.assertEqual(fp1, _tree_fingerprint(state))

        # Advancing pipeline code to OTHER_HEAD invalidates extras()["device_verified"]!
        with (state / "pipeline.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": 2, "event": "COMMIT", "candidate_head": OTHER_HEAD}) + "\n")
        self.assertEqual(nq.extras(state), {"device_verified": False})

    def test_rejects_simulator_debug_dev_split_mismatched_controls_and_tamper(self) -> None:
        cases = [
            ("simulator", {"source": "simulator"}),
            ("host_sandbox", {"source": "host_sandbox"}),
            ("debug_build", {"build_config": "Debug"}),
            ("dev_split", {"dataset_split": "dev"}),
            ("insufficient_pairs", {"n_pairs": 50}),
            ("mismatched_pair_device", {"cand_device_override": "iPhone 15"}),
            ("embedded_head_mismatch", {"candidate_head": OTHER_HEAD}),
            ("functional_failure", {"functional_ok": False}),
        ]
        for label, kwargs in cases:
            with self.subTest(case=label):
                st = self.svc.create_pipeline(self.root, f"pipe-{label}", candidate_head=CAND_HEAD)
                obs = _write_physical_pairs(self.root / f"obs-{label}.jsonl", **kwargs)
                res = nq.import_device_evidence(
                    st,
                    obs,
                    candidate_head=CAND_HEAD,
                    baseline_head=BASE_HEAD,
                )
                self.assertFalse(res["all_verified"], f"{label} must not verify")
                self.assertFalse(nq.device_verified(st, CAND_HEAD, "app_chat"))
                self.assertEqual(nq.extras(st), {"device_verified": False})

        # Tampering device_evidence.jsonl fails closed!
        st_t = self.svc.create_pipeline(self.root, "pipe-tamper-ev", candidate_head=CAND_HEAD)
        obs_sim = _write_physical_pairs(self.root / "obs-sim-t.jsonl", source="simulator")
        nq.import_device_evidence(st_t, obs_sim, candidate_head=CAND_HEAD, baseline_head=BASE_HEAD)
        ev_file = st_t / "device_evidence.jsonl"
        rec = json.loads(ev_file.read_text(encoding="utf-8").strip())
        rec["verified"] = True
        rec["ab_verdict"] = "ACCEPT"
        ev_file.write_text(json.dumps(rec) + "\n", encoding="utf-8")
        self.assertFalse(nq.device_verified(st_t, CAND_HEAD, "app_chat"))

        # Tampering pipeline.json after genuine import invalidates device_verified!
        st_p = self.svc.create_pipeline(self.root, "pipe-tamper-pj", candidate_head=CAND_HEAD)
        obs_ok = _write_physical_pairs(self.root / "obs-ok-t.jsonl")
        nq.import_device_evidence(st_p, obs_ok, candidate_head=CAND_HEAD, baseline_head=BASE_HEAD)
        self.assertTrue(nq.device_verified(st_p, CAND_HEAD, "app_chat"))
        (st_p / "pipeline.json").write_text('{"pipeline_id":"pipe-tamper-pj","edited":true}\n', encoding="utf-8")
        self.assertFalse(nq.device_verified(st_p, CAND_HEAD, "app_chat"))

    def test_queue_item_requires_device_evidence_before_unlocking_dependent(self) -> None:
        p_opt = self.svc.create_pipeline(
            self.root, "opt", candidate_head=CAND_HEAD,
            steps=[{"status": "completed", "verified": True, "calls": 2, "reported": 2, "tokens": 2000, "candidate_head": CAND_HEAD}],
        )
        p_release = self.svc.create_pipeline(self.root, "release")
        qdir = self.root / "q-dev-gate"
        nq.approve_queue(
            qdir,
            [
                {"state_dir": p_opt, "required_device_scenario": "app_chat"},
                {"state_dir": p_release, "depends_on": ["opt"]},
            ],
            clock=self.clock,
            pipeline_mod=self.svc,
        )
        # Opt completes on host, but physical iPhone evidence hasn't been imported yet -> release MUST stay blocked!
        mid = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        by_id = {it["pipeline_id"]: it for it in mid["items"]}
        self.assertEqual(by_id["opt"]["status"], "blocked")
        self.assertEqual(by_id["opt"]["reason"], "missing_device_evidence:app_chat")
        self.assertEqual(by_id["release"]["status"], "blocked")
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["opt"])

        # Import valid physical iPhone evidence bound to CAND_HEAD -> next run unlocks & completes release!
        obs = _write_physical_pairs(self.root / "obs-gate.jsonl")
        nq.import_device_evidence(p_opt, obs, candidate_head=CAND_HEAD, baseline_head=BASE_HEAD)
        done = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(done["status"], "completed")
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["opt", "release"])


class TestLearningFeedbackAndGates(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.clock = FakeClock()
        self.svc = MockPipelineService(self.clock)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_completed_pipeline_outcome_feedback_and_no_auto_mission_or_policy_edit(self) -> None:
        ldir = self.root / "learning"
        p_ok = self.svc.create_pipeline(
            self.root, "p-ok",
            steps=[{"status": "completed", "verified": True, "calls": 2, "reported": 2, "tokens": 4000, "elapsed_s": 12.0}],
        )
        p_unver = self.svc.create_pipeline(
            self.root, "p-unver",
            steps=[{"status": "completed", "verified": False, "calls": 2, "reported": 1, "tokens": None, "elapsed_s": 8.0}],
        )
        p_ready = self.svc.create_pipeline(self.root, "p-ready", status="ready")

        # Non-terminal pipeline rejected from outcome feedback
        with self.assertRaisesRegex(ValueError, "pipeline_not_terminal"):
            nq.record_pipeline_outcome(ldir, p_ready, pipeline_mod=self.svc)

        qdir = self.root / "q-learn"
        nq.approve_queue(qdir, [p_ok, p_unver], learning_dir=ldir, clock=self.clock, pipeline_mod=self.svc)
        qjson_before = (qdir / "queue.json").read_bytes()
        nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)

        # Outcomes were recorded automatically into ldir without mutating queue.json or adding missions!
        self.assertEqual((qdir / "queue.json").read_bytes(), qjson_before)
        st = nq.learning_status(ldir)
        self.assertEqual(st["tasks"], 2)
        self.assertEqual(st["verified_successes"], 1)  # p-unver did NOT count as accepted!
        self.assertFalse(st["eligible"])  # far below 300 disjoint blind pairs
        self.assertFalse(st["auto_deploy"])

        # Re-recording is idempotent (no double-counting)
        nq.record_queue_outcomes(qdir, ldir, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(nq.learning_status(ldir)["tasks"], 2)

        # extras(p_ok) includes both queue and learning with zero side effects!
        fp_l = _tree_fingerprint(ldir)
        ex = nq.extras(p_ok)
        self.assertEqual(ex["queue"], {"waiting": 0, "blocked": 1, "completed": 1})
        self.assertEqual(ex["learning"], {"tasks": 0, "eligible": False})
        self.assertEqual(fp_l, _tree_fingerprint(ldir))

    def test_learning_gates_300_disjoint_blind_pairs_one_shot_and_no_auto_edit(self) -> None:
        # 1. Under 300 holdout tasks -> INCONCLUSIVE & not eligible
        ldir_small = self.root / "learn-small"
        ds_small = _make_balanced_efficiency_dataset(dev_tasks=20, holdout_tasks=100)
        res_small = nq.evaluate_learning_gates(ldir_small, dataset=ds_small, bootstrap_resamples=200)
        self.assertFalse(res_small["eligible"])
        self.assertFalse(res_small["auto_deploy"])
        self.assertFalse(res_small["policy_edited"])
        self.assertEqual(res_small["proposal"]["status"], "INCONCLUSIVE")

        # 2. Dev/holdout overlap -> fails closed immediately!
        ds_overlap = _make_balanced_efficiency_dataset(dev_tasks=20, holdout_tasks=300, overlap=True)
        with self.assertRaisesRegex(ValueError, "dev_holdout_overlap"):
            nq.evaluate_learning_gates(self.root / "learn-overlap", dataset=ds_overlap, bootstrap_resamples=200)

        # 3. Synthetic provenance -> never eligible!
        ldir_syn = self.root / "learn-syn"
        ds_syn = _make_balanced_efficiency_dataset(dev_tasks=20, holdout_tasks=300, provenance="synthetic")
        res_syn = nq.evaluate_learning_gates(ldir_syn, dataset=ds_syn, bootstrap_resamples=200)
        self.assertFalse(res_syn["eligible"])
        self.assertEqual(nq.learning_status(ldir_syn)["matched_tasks"], 0)
        self.assertIn(res_syn["proposal"]["status"], ("KEEP_BASELINE", "INCONCLUSIVE"))

        # 3b. Immutable policy invariant violation -> hard-rejected!
        bad_pols = eff.default_policies()
        bad_pols[1] = {**bad_pols[1], "skip_review": True}
        ds_inv = {**ds_syn, "provenance": "measured", "policies": bad_pols}
        with self.assertRaisesRegex(ValueError, "immutable_policy_violation"):
            nq.evaluate_learning_gates(self.root / "learn-inv", dataset=ds_inv, bootstrap_resamples=200)

        # 4. Missing blind review or single AB order -> never eligible!
        for label, extra in (
            ("unblinded", {"blind_review": False}),
            ("single_order", {"single_order": True}),
            ("incomplete_tokens", {"incomplete_tokens_on_zero": True}),
        ):
            with self.subTest(gate=label):
                ds_bad = _make_balanced_efficiency_dataset(dev_tasks=20, holdout_tasks=300, **extra)
                res_bad = nq.evaluate_learning_gates(
                    self.root / f"learn-{label}", dataset=ds_bad, bootstrap_resamples=200
                )
                self.assertFalse(res_bad["eligible"])

        # 5. Full 300 disjoint blind balanced PL/EN 5-category AB/BA measured pairs -> RECOMMEND_CANDIDATE
        #    with auto_deploy=False, policy_edited=False, requires_owner_approval=True, and one-shot holdout!
        ldir_pass = self.root / "learn-pass"
        nq.record_reliability(ldir_pass, planned_pairs=50, complete_pairs=45, justified_vetoes=5, provenance="measured")
        st_dev = self.svc.create_pipeline(self.root, "pipe-dev-ok", candidate_head=CAND_HEAD)
        obs_ok = _write_physical_pairs(self.root / "obs-learn-ok.jsonl")
        nq.import_device_evidence(st_dev, obs_ok, candidate_head=CAND_HEAD, baseline_head=BASE_HEAD)

        ds_ok = _make_balanced_efficiency_dataset(dev_tasks=20, holdout_tasks=300)
        missing = self.root / "learn-missing"
        pending = nq.evaluate_learning_gates(missing, dataset=ds_ok, require_reliability=False)
        self.assertIn("missing_reliability_experiment", pending["prerequisite_blockers"])
        self.assertFalse((missing / "holdout_receipts").exists())
        self.assertFalse(nq.learning_status(missing)["eligible"])
        res_ok = nq.evaluate_learning_gates(
            ldir_pass,
            dataset=ds_ok,
            bootstrap_resamples=300,
            require_reliability=True,
            required_device_checks=[(st_dev, CAND_HEAD, "app_chat")],
        )
        self.assertTrue(res_ok["eligible"])
        self.assertFalse(res_ok["auto_deploy"])
        self.assertFalse(res_ok["policy_edited"])
        self.assertTrue(res_ok["requires_owner_approval"])
        self.assertEqual(res_ok["proposal"]["status"], "RECOMMEND_CANDIDATE")
        self.assertEqual(res_ok["proposal"]["recommended_policy_id"], "v028-compact")
        self.assertEqual(res_ok["proposal"]["rollback_policy_id"], "v027-full")
        self.assertEqual(nq.learning_status(ldir_pass)["eligible"], True)
        self.assertEqual(nq.learning_status(ldir_pass)["tasks"], 300)
        self.assertEqual(nq.learning_status(ldir_pass)["matched_tasks"], 300)
        with self.assertRaises(eff.HoldoutReplayError):
            nq.evaluate_learning_gates(ldir_pass, dataset=ds_ok, holdout_receipt_path=ldir_pass/"different.json")

        # Re-evaluating the exact same frozen holdout MUST raise HoldoutReplayError!
        with self.assertRaises(eff.HoldoutReplayError):
            nq.evaluate_learning_gates(ldir_pass, dataset=ds_ok, bootstrap_resamples=300)

        # 6. Reliability < 80% or unverified device blocks promotion even with 300 valid pairs!
        ldir_rel_fail = self.root / "learn-rel-fail"
        nq.record_reliability(ldir_rel_fail, planned_pairs=50, complete_pairs=35, provider_failures=15, provenance="measured")
        res_rf = nq.evaluate_learning_gates(ldir_rel_fail, dataset=ds_ok, bootstrap_resamples=200, require_reliability=True)
        self.assertFalse(res_rf["eligible"])
        self.assertIn("reliability_gate_failed", res_rf["prerequisite_blockers"])

        ldir_dev_fail = self.root / "learn-dev-fail"
        res_df = nq.evaluate_learning_gates(
            ldir_dev_fail, dataset=ds_ok, bootstrap_resamples=200,
            required_device_checks=[(st_dev, OTHER_HEAD, "app_chat")],
        )
        self.assertFalse(res_df["eligible"])
        self.assertIn("device_evidence_unverified:app_chat", res_df["prerequisite_blockers"])

    def test_export_dataset_separates_observations_and_synthetic_data(self) -> None:
        ldir = self.root / "learn-export"
        p1 = self.svc.create_pipeline(self.root, "p1", status="completed", verified=True, calls=2, reported=2, tokens=1000)
        p2 = self.svc.create_pipeline(self.root, "p2", status="completed", verified=True, calls=2, reported=2, tokens=500)
        p3 = self.svc.create_pipeline(self.root, "p3", status="completed", verified=True, calls=2, reported=2, tokens=500)

        # Observation outcome must NOT enter dev/holdout splits
        nq.record_pipeline_outcome(ldir, p1, split="observation", provenance="measured", pipeline_mod=self.svc)
        # Mix 1 measured dev outcome + 1 synthetic dev outcome -> dataset provenance MUST NOT be "measured"!
        nq.record_pipeline_outcome(
            ldir, p2, split="dev", task_id="t1", policy_id="v027-full",
            language="EN", category="bugfix", execution_order="AB", blind_review=True,
            provenance="measured", pipeline_mod=self.svc,
        )
        nq.record_pipeline_outcome(
            ldir, p3, split="dev", task_id="t1", policy_id="v028-compact",
            language="EN", category="bugfix", execution_order="AB", blind_review=True,
            provenance="synthetic", pipeline_mod=self.svc,
        )
        ds = nq.export_learning_dataset(ldir)
        self.assertEqual(len(ds["dev"]), 1)
        self.assertEqual(len(ds["holdout"]), 0)
        self.assertNotEqual(ds["provenance"], "measured")
        self.assertEqual(ds["provenance"], "mixed_non_measured")

    def test_cli_device_and_learning_commands(self) -> None:
        old = sys.modules.get("nestra_pipeline")
        sys.modules["nestra_pipeline"] = self.svc.as_module()
        try:
            def run_cli(argv: list[str]) -> tuple[int, str, str]:
                out_buf, err_buf = io.StringIO(), io.StringIO()
                with redirect_stdout(out_buf), redirect_stderr(err_buf):
                    rc = nq.main(argv)
                return rc, out_buf.getvalue(), err_buf.getvalue()

            st = self.svc.create_pipeline(
                self.root, "cli-perf", status="completed", verified=True,
                calls=2, reported=2, tokens=2000, candidate_head=CAND_HEAD,
            )
            obs = _write_physical_pairs(self.root / "cli-obs.jsonl")

            rc, out, err = run_cli([
                "device-import",
                "--state", str(st),
                "--input", str(obs),
                "--candidate-head", CAND_HEAD,
                "--baseline-head", BASE_HEAD,
                "--fail-on-reject",
            ])
            self.assertEqual(rc, 0, err)
            self.assertTrue(json.loads(out)["all_verified"])

            rc, out, err = run_cli([
                "device-verify", "--state", str(st), "--head", CAND_HEAD, "--scenario", "app_chat"
            ])
            self.assertEqual(rc, 0, err)
            self.assertTrue(json.loads(out)["verified"])

            rc, out, _ = run_cli([
                "device-verify", "--state", str(st), "--head", OTHER_HEAD, "--scenario", "app_chat"
            ])
            self.assertEqual(rc, 2)
            self.assertFalse(json.loads(out)["verified"])

            ldir = self.root / "cli-learn"
            rc, out, err = run_cli([
                "learn-record",
                "--learning-dir", str(ldir),
                "--state", str(st),
                "--candidate-head", CAND_HEAD,
                "--required-device-scenario", "app_chat",
            ])
            self.assertEqual(rc, 0, err)
            self.assertTrue(json.loads(out)["accepted"])

            rc, out, err = run_cli(["learn-status", "--learning-dir", str(ldir)])
            self.assertEqual(rc, 0, err)
            ls_data = json.loads(out)
            self.assertEqual(ls_data["tasks"], 1)
            self.assertFalse(ls_data["eligible"])

            # Verify extras reports BOTH learning and device_verified cleanly!
            rc, out, err = run_cli(["extras", "--state", str(st)])
            self.assertEqual(rc, 0, err)
            self.assertEqual(
                json.loads(out),
                {"learning": {"tasks": 0, "eligible": False}, "device_verified": True},
            )

            # Verify CLI learn-evaluate with reliability + device prerequisites + md/json outputs
            ds_path = self.root / "ds-cli.json"
            ds_path.write_text(
                json.dumps(_make_balanced_efficiency_dataset(dev_tasks=20, holdout_tasks=300)),
                encoding="utf-8",
            )
            rel_path = self.root / "rel-cli.json"
            rel_path.write_text(
                json.dumps({"planned_pairs": 40, "complete_pairs": 36, "provenance": "measured"}),
                encoding="utf-8",
            )
            json_out = self.root / "eval-out.json"
            md_out = self.root / "eval-out.md"
            ldir_eval = self.root / "cli-learn-eval"
            rc, out, err = run_cli([
                "learn-evaluate",
                "--learning-dir", str(ldir_eval),
                "--dataset", str(ds_path),
                "--reliability-json", str(rel_path),
                "--require-reliability",
                "--require-device", f"{st}:{CAND_HEAD}:app_chat",
                "--bootstrap", "200",
                "--json-out", str(json_out),
                "--md-out", str(md_out),
            ])
            self.assertEqual(rc, 0, err)
            eval_res = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertTrue(eval_res["eligible"])
            self.assertFalse(eval_res["auto_deploy"])
            self.assertFalse(eval_res["policy_edited"])
            self.assertTrue(md_out.is_file())
        finally:
            if old is not None:
                sys.modules["nestra_pipeline"] = old
            else:
                sys.modules.pop("nestra_pipeline", None)


if __name__ == "__main__":
    unittest.main()
