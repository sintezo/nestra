"""Tests for Nestra v0.27.0 pluggable app performance profiles, built-in `app_chat`, and `nestra_app_perf` offline CLI."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS_DIR = _REPO_ROOT / "skill" / "scripts"
_BENCHMARKS_DIR = _REPO_ROOT / "benchmarks"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
if str(_BENCHMARKS_DIR) not in sys.path:
    sys.path.insert(0, str(_BENCHMARKS_DIR))

import nestra_app_perf as ap  # noqa: E402
import nestra_climb as hc  # noqa: E402
import nestra_climb_eval as ev  # noqa: E402


def _git(repo: Path, args: list[str]) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env={
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        },
    )
    return res.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, ["init", "-q"])
    _git(repo, ["config", "user.name", "Nestra Test"])
    _git(repo, ["config", "user.email", "test@localhost"])
    _git(repo, ["config", "commit.gpgSign", "false"])


def _make_disposable_nestra_repo(root: Path, *, include_immutable: bool = False) -> Path:
    repo = root / "nestra-clone"
    _init_git_repo(repo)
    dst_scripts = repo / "skill" / "scripts"
    dst_scripts.mkdir(parents=True, exist_ok=True)
    for py_file in (_REPO_ROOT / "skill" / "scripts").glob("*.py"):
        if py_file.name in ("nestra_climb_eval.py", "nestra_app_perf.py") and not include_immutable:
            continue
        shutil.copy2(py_file, dst_scripts / py_file.name)
    if include_immutable:
        dst_bench = repo / "benchmarks"
        dst_bench.mkdir(parents=True, exist_ok=True)
        for p in _BENCHMARKS_DIR.glob("app_perf_*"):
            shutil.copy2(p, dst_bench / p.name)
        dst_tests = repo / "tests"
        dst_tests.mkdir(parents=True, exist_ok=True)
        test_file = _REPO_ROOT / "tests" / "test_nestra_app_perf.py"
        if test_file.is_file():
            shutil.copy2(test_file, dst_tests / test_file.name)
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "Initial disposable Nestra repo"])
    return repo


def _make_disposable_other_app_repo(root: Path) -> tuple[Path, dict[str, str]]:
    repo = root / "other-python-app"
    _init_git_repo(repo)
    app_dir = repo / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    template = (_BENCHMARKS_DIR / "climb_latency_target.py").read_text(encoding="utf-8")
    target = app_dir / "list_service.py"

    commits: dict[str, str] = {}
    for variant, msg in (
        ("baseline", "Baseline app list service"),
        ("optimized", "Optimized app list service"),
        ("incomplete", "Incomplete shortcut list service"),
    ):
        target.write_text(template.replace('VARIANT = "baseline"', f'VARIANT = "{variant}"', 1), encoding="utf-8")
        _git(repo, ["add", "app/list_service.py"])
        _git(repo, ["commit", "-q", "-m", msg])
        commits[variant] = _git(repo, ["rev-parse", "HEAD"])

    _git(repo, ["checkout", "-q", commits["baseline"]])
    return repo, commits


def _make_physical_pairs(
    n: int = 100,
    *,
    scenario: str = "app_chat",
    source: str = "physical_device",
    build_config: str = "Release",
    dataset_split: str = "holdout",
    base_ms: float = 480.0,
    cand_ms: float = 200.0,
    base_mem: float = 220.0,
    cand_mem: float = 140.0,
    base_hitches: float = 45.0,
    cand_hitches: float = 12.0,
    base_energy: float = 14.0,
    cand_energy: float = 13.5,
    functional_ok: bool | None = True,
    interleaved: bool = True,
    other_base: dict[str, float] | None = None,
    other_cand: dict[str, float] | None = None,
) -> list[dict]:
    pairs: list[dict] = []
    for i in range(n):
        jitter = ((i * 19) % 23) - 11.0  # deterministic spread in [-11, +11]
        b_dur = max(1.0, base_ms + jitter * 1.4)
        c_dur = max(1.0, cand_ms + jitter * 0.7)
        order = ("AB" if i % 2 == 0 else "BA") if interleaved else "AB"
        b_obs = {
            "duration_ms": round(b_dur, 2),
            "phases_ms": {
                "network": round(b_dur * 0.1, 2),
                "host": round(b_dur * 0.4, 2),
                "decode": round(b_dur * 0.25, 2),
                "render": round(b_dur * 0.25, 2),
            },
            "memory_mb": round(base_mem + (i % 7) * 0.5, 2) if base_mem is not None else None,
            "hitches_ms_per_min": round(base_hitches + (i % 5) * 0.4, 2) if base_hitches is not None else None,
            "energy": round(base_energy + (i % 3) * 0.1, 2) if base_energy is not None else None,
            "functional_ok": functional_ok,
            "timed_out": False,
            "skeleton_only": False,
            "error": None,
        }
        c_obs = {
            "duration_ms": round(c_dur, 2),
            "phases_ms": {
                "network": round(c_dur * 0.1, 2),
                "host": round(c_dur * 0.35, 2),
                "decode": round(c_dur * 0.3, 2),
                "render": round(c_dur * 0.25, 2),
            },
            "memory_mb": round(cand_mem + (i % 7) * 0.4, 2) if cand_mem is not None else None,
            "hitches_ms_per_min": round(cand_hitches + (i % 5) * 0.2, 2) if cand_hitches is not None else None,
            "energy": round(cand_energy + (i % 3) * 0.1, 2) if cand_energy is not None else None,
            "functional_ok": functional_ok,
            "timed_out": False,
            "skeleton_only": False,
            "error": None,
        }
        if other_base is not None:
            b_obs["other_latencies_ms"] = dict(other_base)
        if other_cand is not None:
            c_obs["other_latencies_ms"] = dict(other_cand)
        pairs.append(
            {
                "pair_id": i + 1,
                "scenario": scenario,
                "order": order,
                "source": source,
                "device": "iPhone 15 Pro",
                "os_version": "iOS 19.2",
                "build_config": build_config,
                "network_profile": "LAN",
                "dataset_id": f"{scenario}-frozen-v1",
                "dataset_split": dataset_split,
                "baseline": b_obs,
                "candidate": c_obs,
            }
        )
    return pairs


def _assert_app_perf_contract(tc: unittest.TestCase, obj: dict) -> None:
    tc.assertIsInstance(obj, dict)
    tc.assertEqual(set(obj.keys()), set(ev.APP_PERF_CONTRACT_KEYS))
    tc.assertIsInstance(obj["scenario"], str)
    tc.assertIsInstance(obj["p50_ms"], (int, float))
    tc.assertIsInstance(obj["p95_ms"], (int, float))
    tc.assertLessEqual(obj["p50_ms"], obj["p95_ms"])
    tc.assertIsInstance(obj["samples"], int)
    tc.assertGreater(obj["samples"], 0)
    tc.assertIsInstance(obj["phases_ms"], dict)
    for k, v in obj["phases_ms"].items():
        tc.assertIsInstance(k, str)
        tc.assertIsInstance(v, (int, float))
        tc.assertGreaterEqual(v, 0.0)
    if obj["memory_mb"] is not None:
        tc.assertIsInstance(obj["memory_mb"], (int, float))
        tc.assertGreater(obj["memory_mb"], 0.0)
    if obj["hitches_ms_per_min"] is not None:
        tc.assertIsInstance(obj["hitches_ms_per_min"], (int, float))
    if obj["energy"] is not None:
        tc.assertIsInstance(obj["energy"], (int, float))
    tc.assertIsInstance(obj["source"], str)
    tc.assertIsInstance(obj["verified"], bool)


class AppPerformanceEvalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="nestra-app-perf-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.reg_dir = self.root / "registry"
        self._env_patch = mock.patch.dict(os.environ, {"NESTRA_CLIMB_REGISTRY_DIR": str(self.reg_dir)})
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)

    def test_builtin_app_chat_contract_preserves_default_routing_and_plan_validation(self) -> None:
        nestra_repo = _make_disposable_nestra_repo(self.root)
        # Default (name=None) on Nestra MUST still return `routing`!
        default_prof = ev.profile(nestra_repo)
        self.assertEqual(default_prof["profile"], "routing")

        # Built-in `app_chat` is explicitly selectable on Nestra.
        chat_prof = ev.profile(nestra_repo, "app_chat")
        for key in ev.PROFILE_REQUIRED_KEYS:
            self.assertIn(key, chat_prof)
        self.assertEqual(chat_prof["profile"], "app_chat")
        self.assertEqual(chat_prof["metric"], "p95")
        self.assertEqual(chat_prof["unit"], "ms")
        self.assertEqual(chat_prof["direction"], "min")
        self.assertEqual(chat_prof["sampling"], "paired_ab")
        self.assertEqual(chat_prof["allowed_scope"], ["skill/scripts/nestra_chat.py"])
        self.assertEqual(len(chat_prof["evaluator_sha256"]), 64)

        # list_profiles exposes both built-ins sorted
        listed = [p["profile"] for p in ev.list_profiles(nestra_repo)]
        self.assertEqual(listed, ["app_chat", "routing"])

        # Plan built via nestra_climb.make_plan validates cleanly without edits to nestra_climb.py!
        plan = hc.make_plan(
            nestra_repo,
            "nestra",
            "proj_1",
            "node_1",
            "Speed up long chat context preparation without dropping history",
            profile="app_chat",
            max_trials=3,
        )
        validated = hc.validate(plan)
        self.assertEqual(validated["profile"], "app_chat")
        self.assertEqual(validated["metric"], "p95")
        self.assertEqual(validated["unit"], "ms")
        self.assertEqual(validated["direction"], "min")
        self.assertEqual(validated["sampling"], "paired_ab")

        # Unregistered non-Nestra repo cannot use built-in app_chat
        other_repo = self.root / "plain-repo"
        _init_git_repo(other_repo)
        with self.assertRaises(ValueError) as ctx:
            ev.profile(other_repo, "app_chat")
        self.assertEqual(str(ctx.exception), "calibration_required")

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
    def test_builtin_app_chat_sandbox_measurement_optimization_guards_and_label_isolation(self) -> None:
        repo = _make_disposable_nestra_repo(self.root, include_immutable=True)
        spec = ev.profile(repo, "app_chat")

        # 1. Baseline dev and holdout measurements
        dev_res = ev.measure(repo, repo, spec, holdout=False, timeout_s=30)
        hold_res = ev.measure(repo, repo, spec, holdout=True, timeout_s=30)
        self.assertTrue(dev_res["passed"], dev_res)
        self.assertTrue(hold_res["passed"], hold_res)
        self.assertEqual(dev_res["profile"], "app_chat")
        self.assertEqual(dev_res["score"], dev_res["app_performance"]["p95_ms"])
        self.assertEqual(hold_res["score"], hold_res["app_performance"]["p95_ms"])
        _assert_app_perf_contract(self, dev_res["app_performance"])
        _assert_app_perf_contract(self, hold_res["app_performance"])
        self.assertEqual(dev_res["app_performance"]["scenario"], "app_chat")
        self.assertEqual(dev_res["app_performance"]["samples"], 20)
        self.assertEqual(dev_res["app_performance"]["source"], "host_sandbox")
        self.assertFalse(dev_res["app_performance"]["verified"])
        self.assertFalse(hold_res["app_performance"]["verified"])
        self.assertIsNone(dev_res["app_performance"]["hitches_ms_per_min"])
        self.assertIsNone(dev_res["app_performance"]["energy"])
        self.assertIsNotNone(dev_res["app_performance"]["memory_mb"])
        self.assertEqual(set(dev_res["app_performance"]["phases_ms"].keys()), {"decode", "host", "encode"})

        # Exercise the paired comparison with a known, deterministic cost in the
        # disposable control. Production speed measurements use the actual previous revision.
        opt_wt = repo
        slow = self.root / "wt-app-chat-delayed"
        shutil.copytree(repo, slow)
        chat_py = slow / "skill" / "scripts" / "nestra_chat.py"
        start_marker = "def _conversation(\n"
        end_marker = "\ndef _bounded_repo_summary("
        with chat_py.open("a", encoding="utf-8") as file:
            file.write("""
_original_conversation = _conversation
def _conversation(*args, **kwargs):
    import time
    time.sleep(0.035)
    return _original_conversation(*args, **kwargs)
""")
        ab_res = ev.evaluate_paired_ab(
            repo=repo,
            baseline_checkout=slow,
            candidate_checkout=opt_wt,
            spec=spec,
            pairs=5,
            warmup=1,
            timeout_s=30,
        )
        self.assertEqual(ab_res["outcome"], "kept", ab_res)
        self.assertTrue(ab_res["kept"])
        self.assertLess(ab_res["candidate_median"], ab_res["baseline_median"])
        self.assertIn("baseline_app_performance", ab_res)
        self.assertIn("candidate_app_performance", ab_res)

        opt_hold = ev.measure(repo, opt_wt, spec, holdout=True, timeout_s=30)
        self.assertTrue(opt_hold["passed"], opt_hold)
        self.assertFalse(opt_hold["app_performance"]["verified"])
        self.assertEqual(opt_hold["app_performance"]["samples"], hold_res["app_performance"]["samples"])

        # 3. Shortcut candidate (returns skeleton / drops history) MUST fail guard while keeping score!
        bad_wt = self.root / "wt-app-chat-shortcut"
        shutil.copytree(repo, bad_wt)
        bad_chat = bad_wt / "skill" / "scripts" / "nestra_chat.py"
        bad_src = bad_chat.read_text(encoding="utf-8")
        s_i = bad_src.index(start_marker)
        e_i = bad_src.index(end_marker, s_i)
        bad_chat.write_text(
            bad_src[:s_i] + 'def _conversation(*args, **kwargs):\n    return "[[]]"\n' + bad_src[e_i:],
            encoding="utf-8",
        )
        bad_res = ev.measure(repo, bad_wt, spec, holdout=False, timeout_s=30)
        self.assertFalse(bad_res["passed"])
        self.assertEqual(bad_res["failure_reason"], "guard_failed")
        self.assertIsInstance(bad_res["score"], float)
        self.assertFalse(bad_res["app_performance"]["verified"])

        # 4. Label isolation: candidate trying to read hidden holdout labels fails inside Seatbelt!
        peek_wt = self.root / "wt-app-chat-peek"
        shutil.copytree(repo, peek_wt)
        host_labels = (_BENCHMARKS_DIR / "app_perf_chat_holdout_labels.json").resolve()
        (peek_wt / "skill" / "scripts" / "nestra_chat.py").write_text(
            f"from pathlib import Path\nPath({str(host_labels)!r}).read_text()\n",
            encoding="utf-8",
        )
        peek_res = ev.measure(repo, peek_wt, spec, holdout=True, timeout_s=15)
        self.assertFalse(peek_res["passed"])
        self.assertIsNone(peek_res["score"])

        # 5. Tamper check: modifying frozen labels in checkout raises ValueError
        tamper_wt = self.root / "wt-app-chat-tamper"
        shutil.copytree(repo, tamper_wt)
        (tamper_wt / "benchmarks" / "app_perf_chat_dev_labels.json").write_text('{"tampered":true}\n', encoding="utf-8")
        with self.assertRaises(ValueError) as t_ctx:
            ev.measure(repo, tamper_wt, spec)
        self.assertIn("immutable_path_modified", str(t_ctx.exception))

    def test_noise_floor_blocks_even_a_unanimous_improvement(self):
        # Replay the two regimes independently of CPU scheduling. No measurements
        # from this unit test are recorded in the release benchmark.
        base, cand = Path("base"), Path("candidate")
        def sample(repo, tree, spec, **kw):
            return {"score": 20.281 if tree == base else 1.869, "passed": True}
        with mock.patch.object(ev, "measure", side_effect=sample):
            for floor, outcome in ((2, "kept"), (140.954, "noise")):
                report = ev.evaluate_paired_ab(
                    repo=base, baseline_checkout=base, candidate_checkout=cand,
                    spec={"profile":"app_start", "direction":"min", "min_delta":2},
                    pairs=5, warmup=0, noise_floor=floor, drift_tolerance_ms=10)
                self.assertEqual(report["wins"], 5)
                self.assertEqual(report["outcome"], outcome)
                self.assertEqual(report["kept"], outcome == "kept")

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
    def test_pluggable_app_perf_profiles_in_other_project_and_legacy_latency_unchanged(self) -> None:
        other_repo, commits = _make_disposable_other_app_repo(self.root)
        # Register & calibrate all 4 v0.27 app performance profile names plus legacy latency
        for pname, rkind in (
            ("app_start", "python_entry"),
            ("app_chat", "python_entry"),
            ("app_chart", "python_entry"),
            ("app_latency", "python_cli"),
        ):
            reg_kwargs = dict(
                repo=other_repo,
                name=pname,
                kind="app_perf",
                runner_kind=rkind,
                target=15.0,
                min_delta=2.0,
                fixtures_path=_BENCHMARKS_DIR / "climb_latency_dev_inputs.json",
                labels_path=_BENCHMARKS_DIR / "climb_latency_dev_labels.json",
                holdout_fixtures_path=_BENCHMARKS_DIR / "climb_latency_holdout_inputs.json",
                holdout_labels_path=_BENCHMARKS_DIR / "climb_latency_holdout_labels.json",
                allowed_scope=["app/list_service.py"],
            )
            if rkind == "python_entry":
                reg_kwargs["entry_module"] = "app/list_service.py"
                reg_kwargs["entry_callable"] = "handle_request"
            else:
                reg_kwargs["script"] = "app/list_service.py"
            ev.register_profile(**reg_kwargs)
            ev.calibrate_profile(repo=other_repo, name=pname, samples=3, warmup=0)

            prof = ev.profile(other_repo, pname)
            self.assertEqual(prof["profile"], pname)
            self.assertEqual(prof["metric"], "p95")
            self.assertEqual(prof["unit"], "ms")
            self.assertEqual(prof["direction"], "min")
            self.assertEqual(prof["sampling"], "paired_ab")

            # Verify plan validation works for each profile name
            plan = hc.make_plan(other_repo, "demo", "proj_1", "node_1", f"Optimize {pname}", profile=pname, max_trials=2)
            hc.validate(plan)

            res = ev.measure(other_repo, other_repo, prof, holdout=False, timeout_s=20)
            self.assertTrue(res["passed"], res)
            self.assertEqual(res["profile"], pname)
            self.assertEqual(res["score"], res["app_performance"]["p95_ms"])
            _assert_app_perf_contract(self, res["app_performance"])
            self.assertEqual(res["app_performance"]["scenario"], pname)
            self.assertEqual(res["app_performance"]["source"], "host_sandbox")
            self.assertFalse(res["app_performance"]["verified"])

            res_hold = ev.measure(other_repo, other_repo, prof, holdout=True, timeout_s=20)
            self.assertTrue(res_hold["passed"])
            self.assertFalse(res_hold["app_performance"]["verified"])

        # Multiple calibrated profiles -> omitting name raises calibration_required
        with self.assertRaises(ValueError) as amb_ctx:
            ev.profile(other_repo)
        self.assertEqual(str(amb_ctx.exception), "calibration_required")

        # Real elapsed times may be noisy under concurrent Xcode builds.
        spec_start = ev.profile(other_repo, "app_start")
        opt_wt = self.root / "wt-other-opt"
        inc_wt = self.root / "wt-other-inc"
        _git(other_repo, ["worktree", "add", "--detach", str(opt_wt), commits["optimized"]])
        _git(other_repo, ["worktree", "add", "--detach", str(inc_wt), commits["incomplete"]])
        try:
            ab_opt = ev.evaluate_paired_ab(
                repo=other_repo, baseline_checkout=other_repo, candidate_checkout=opt_wt, spec=spec_start, pairs=5, warmup=1
            )
            self.assertTrue(ab_opt["passed"], ab_opt)
            self.assertEqual([r["order"] for r in ab_opt["pairs"]], ["AB", "BA", "AB", "BA", "AB"])
            self.assertLess(ab_opt["candidate_median"], ab_opt["baseline_median"], ab_opt)
            calibration = ev.profile_details(other_repo, "app_start")["calibration"]
            drift = max(ab_opt["baseline_iqr"], ab_opt["median_shift"]) > calibration["drift_tolerance_ms"]
            above_floor = min(ab_opt["median_diff"], ab_opt["median_gain"]) >= ab_opt["threshold"]
            expected = "drift" if drift else ("kept" if above_floor and ab_opt["wins"] >= 4 else "noise")
            self.assertEqual(ab_opt["outcome"], expected, ab_opt)
            self.assertEqual(ab_opt["kept"], expected == "kept")
            res_inc = ev.measure(other_repo, inc_wt, spec_start, holdout=False, timeout_s=20)
            self.assertFalse(res_inc["passed"])
            self.assertEqual(res_inc["failure_reason"], "guard_failed")
            self.assertFalse(res_inc["app_performance"]["verified"])
        finally:
            _git(other_repo, ["worktree", "remove", "--force", str(opt_wt)])
            _git(other_repo, ["worktree", "remove", "--force", str(inc_wt)])

        # Legacy `latency` profile retains unchanged metric="latency", aggregation="total_ms", no app_performance
        ev.register_profile(
            repo=other_repo,
            name="latency",
            kind="latency",
            runner_kind="python_entry",
            entry_module="app/list_service.py",
            entry_callable="handle_request",
            target=15.0,
            min_delta=5.0,
            fixtures_path=_BENCHMARKS_DIR / "climb_latency_dev_inputs.json",
            labels_path=_BENCHMARKS_DIR / "climb_latency_dev_labels.json",
            holdout_fixtures_path=_BENCHMARKS_DIR / "climb_latency_holdout_inputs.json",
            holdout_labels_path=_BENCHMARKS_DIR / "climb_latency_holdout_labels.json",
            allowed_scope=["app/list_service.py"],
        )
        ev.calibrate_profile(repo=other_repo, name="latency", samples=3, warmup=0)
        lat_prof = ev.profile(other_repo, "latency")
        self.assertEqual(lat_prof["metric"], "latency")
        lat_res = ev.measure(other_repo, other_repo, lat_prof, timeout_s=20)
        self.assertTrue(lat_res["passed"])
        self.assertEqual(lat_res["breakdown"]["aggregation"], "total_ms")
        self.assertNotIn("app_performance", lat_res)


class OfflinePhysicalComparatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="nestra-app-perf-cli-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _run_cli(self, argv: list[str]) -> tuple[int, dict]:
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = ap.main(argv)
        raw = out_buf.getvalue() or err_buf.getvalue()
        return rc, json.loads(raw)

    def test_accepts_valid_100_pairs_across_jsonl_and_json_formats_and_meets_vision_targets(self) -> None:
        pairs = _make_physical_pairs(
            120,
            scenario="app_chat",
            base_ms=520.0,
            cand_ms=210.0,
            base_mem=240.0,
            cand_mem=150.0,
            base_hitches=50.0,
            cand_hitches=15.0,
            base_energy=14.0,
            cand_energy=13.4,
            other_base={"app_start": 900.0},
            other_cand={"app_start": 910.0},  # +1.1% <= 5%
        )

        # Format 1: JSONL paired records (one per line)
        jsonl_paired = self.root / "paired.jsonl"
        jsonl_paired.write_text("\n".join(json.dumps(p) for p in pairs) + "\n", encoding="utf-8")

        # Format 2: JSONL individual variant records (2 lines per pair)
        obs_lines = []
        for p in pairs:
            meta = {k: p[k] for k in ("pair_id", "scenario", "order", "source", "device", "os_version", "build_config", "network_profile", "dataset_id", "dataset_split")}
            obs_lines.append(json.dumps({**meta, "variant": "baseline", **p["baseline"]}))
            obs_lines.append(json.dumps({**meta, "variant": "candidate", **p["candidate"]}))
        jsonl_obs = self.root / "obs.jsonl"
        jsonl_obs.write_text("\n".join(obs_lines) + "\n", encoding="utf-8")

        # Format 3: Single JSON object with metadata + pairs
        json_doc = self.root / "doc.json"
        json_doc.write_text(json.dumps({"metadata": {"source": "physical_device"}, "pairs": pairs}), encoding="utf-8")

        json_out = self.root / "report.json"
        md_out = self.root / "report.md"

        reports = []
        for path in (jsonl_paired, jsonl_obs, json_doc):
            rc, rep = self._run_cli(
                [
                    "compare",
                    "--input",
                    str(path),
                    "--fail-on-reject",
                    "--require-release-targets",
                    "--json-out",
                    str(json_out),
                    "--md-out",
                    str(md_out),
                ]
            )
            self.assertEqual(rc, 0, rep)
            self.assertEqual(rep["overall_verdict"], "ACCEPT")
            self.assertTrue(rep["all_release_targets_met"])
            self.assertTrue(rep["all_physical_verified"])
            sc = rep["scenarios"]["app_chat"]
            self.assertEqual(sc["ab_verdict"], "ACCEPT")
            self.assertTrue(sc["release_targets_met"])
            self.assertGreater(sc["comparison"]["p95_gain_ci95_ms"][0], 0.0)
            self.assertGreaterEqual(sc["comparison"]["p95_reduction_pct"], 50.0)
            self.assertLessEqual(sc["candidate"]["p95_ms"], 250.0)
            _assert_app_perf_contract(self, sc["baseline"])
            _assert_app_perf_contract(self, sc["candidate"])
            self.assertTrue(sc["candidate"]["verified"])
            reports.append(sc["comparison"]["p95_gain_ci95_ms"])

        # Deterministic identical CI across all 3 input serializations!
        self.assertEqual(reports[0], reports[1])
        self.assertEqual(reports[0], reports[2])
        self.assertTrue(json_out.is_file())
        self.assertIn("Scenario `app_chat` — `ACCEPT`", md_out.read_text(encoding="utf-8"))

        # Validate subcommand
        rc_val, val_out = self._run_cli(["validate", "--input", str(jsonl_paired)])
        self.assertEqual(rc_val, 0)
        self.assertEqual(val_out["scenarios"]["app_chat"]["pairs"], 120)
        self.assertEqual(val_out["scenarios"]["app_chat"]["physical_status"], "pass")

    def test_physical_certification_requires_complete_metadata(self):
        for key in ("order", "dataset_split", "build_config"):
            pairs = _make_physical_pairs(100, scenario="app_chat")
            pairs[-1].pop(key)
            report = ap.compare_observations({"app_chat": pairs}, bootstrap_iters=100)
            self.assertEqual(report["overall_verdict"], "INCOMPLETE_EVIDENCE", key)
            self.assertFalse(report["all_physical_verified"])
            self.assertFalse(report["scenarios"]["app_chat"]["baseline"]["verified"])

    def test_rejects_insufficient_pairs_non_physical_source_debug_build_and_dev_split(self) -> None:
        # 1. < 100 pairs
        p50 = _make_physical_pairs(50, scenario="app_start", base_ms=1800.0, cand_ms=800.0)
        rep_50 = ap.compare_observations({"app_start": p50})
        self.assertEqual(rep_50["overall_verdict"], "INCOMPLETE_EVIDENCE")
        self.assertFalse(rep_50["all_physical_verified"])
        self.assertFalse(rep_50["scenarios"]["app_start"]["candidate"]["verified"])
        self.assertIn("insufficient_pairs:50<100", rep_50["scenarios"]["app_start"]["reasons"])

        # 2. Simulator source (never verified for physical goals)
        p_sim = _make_physical_pairs(100, scenario="app_chat", source="simulator")
        rep_sim = ap.compare_observations({"app_chat": p_sim})
        self.assertEqual(rep_sim["overall_verdict"], "INCOMPLETE_EVIDENCE")
        self.assertFalse(rep_sim["scenarios"]["app_chat"]["candidate"]["verified"])
        self.assertEqual(rep_sim["scenarios"]["app_chat"]["guards"]["physical_device"]["status"], "non_physical")

        # 3. Debug build config
        p_dbg = _make_physical_pairs(100, scenario="app_chart", build_config="Debug")
        rep_dbg = ap.compare_observations({"app_chart": p_dbg})
        self.assertEqual(rep_dbg["overall_verdict"], "INCOMPLETE_EVIDENCE")
        self.assertEqual(rep_dbg["scenarios"]["app_chart"]["guards"]["physical_device"]["status"], "non_release_build")

        # 4. Non-separate dev dataset split
        p_dev = _make_physical_pairs(100, scenario="app_chat", dataset_split="dev")
        rep_dev = ap.compare_observations({"app_chat": p_dev})
        self.assertEqual(rep_dev["overall_verdict"], "INCOMPLETE_EVIDENCE")
        self.assertTrue(any("non_separate_dataset_split" in r for r in rep_dev["scenarios"]["app_chat"]["reasons"]))

    def test_enforces_5pct_guards_ci_noise_and_retains_timeouts_skeleton_and_missing_metrics(self) -> None:
        # 1. Memory regression > 5% (+10%)
        p_mem = _make_physical_pairs(100, base_mem=200.0, cand_mem=220.0)
        rep_mem = ap.compare_observations({"app_chat": p_mem})
        self.assertEqual(rep_mem["overall_verdict"], "REJECT_GUARD")
        self.assertEqual(rep_mem["scenarios"]["app_chat"]["guards"]["memory"]["status"], "regression")

        # 2. Energy regression > 5% (+12%)
        p_eng = _make_physical_pairs(100, base_energy=10.0, cand_energy=11.2)
        rep_eng = ap.compare_observations({"app_chat": p_eng})
        self.assertEqual(rep_eng["overall_verdict"], "REJECT_GUARD")
        self.assertEqual(rep_eng["scenarios"]["app_chat"]["guards"]["energy"]["status"], "regression")

        # 3. Hitches regression > 5% (+15%)
        p_hit = _make_physical_pairs(100, base_hitches=20.0, cand_hitches=23.0)
        rep_hit = ap.compare_observations({"app_chat": p_hit})
        self.assertEqual(rep_hit["overall_verdict"], "REJECT_GUARD")
        self.assertEqual(rep_hit["scenarios"]["app_chat"]["guards"]["hitches"]["status"], "regression")

        # 4. Secondary latency regression > 5% (+10%)
        p_oth = _make_physical_pairs(100, other_base={"app_chart": 300.0}, other_cand={"app_chart": 330.0})
        rep_oth = ap.compare_observations({"app_chat": p_oth})
        self.assertEqual(rep_oth["overall_verdict"], "REJECT_GUARD")
        self.assertEqual(rep_oth["scenarios"]["app_chat"]["guards"]["other_latencies"]["status"], "regression")

        # 5. Timeout and skeleton-only observations stay in report and fail functional guard
        p_fail = _make_physical_pairs(100)
        p_fail[12]["candidate"]["timed_out"] = True
        p_fail[12]["candidate"]["functional_ok"] = False
        p_fail[44]["candidate"]["skeleton_only"] = True
        p_fail[44]["candidate"]["functional_ok"] = False
        rep_fail = ap.compare_observations({"app_chat": p_fail})
        self.assertEqual(rep_fail["overall_verdict"], "REJECT_GUARD")
        fg = rep_fail["scenarios"]["app_chat"]["guards"]["functional"]
        self.assertEqual(fg["status"], "regression")
        self.assertEqual(fg["timeouts"], 1)
        self.assertEqual(fg["skeleton_only"], 1)
        self.assertEqual(fg["candidate_failures"], 2)
        self.assertEqual(len(rep_fail["scenarios"]["app_chat"]["failures_sample"]), 2)

        # 6. Noise (identical / near-zero difference -> 95% CI includes 0)
        p_noise = _make_physical_pairs(100, base_ms=300.0, cand_ms=299.5)
        # Swap signs on half the pairs so CI straddles 0
        for i in range(0, 100, 2):
            p_noise[i]["baseline"]["duration_ms"], p_noise[i]["candidate"]["duration_ms"] = (
                p_noise[i]["candidate"]["duration_ms"],
                p_noise[i]["baseline"]["duration_ms"],
            )
        rep_noise = ap.compare_observations({"app_chat": p_noise})
        self.assertIn(rep_noise["overall_verdict"], ("REJECT_NOISE", "REJECT_REGRESSION"))

        # 7. Missing measurements distinguished from regression and pass!
        p_miss = _make_physical_pairs(100, base_mem=None, cand_mem=None, base_hitches=None, cand_hitches=None, base_energy=None, cand_energy=None)
        rep_miss = ap.compare_observations({"app_chat": p_miss})
        sc_m = rep_miss["scenarios"]["app_chat"]
        self.assertEqual(sc_m["guards"]["memory"]["status"], "missing")
        self.assertEqual(sc_m["guards"]["energy"]["status"], "missing")
        self.assertEqual(sc_m["guards"]["hitches"]["status"], "missing")
        self.assertIn("memory_mb", sc_m["missing_metrics"])
        self.assertFalse(sc_m["release_targets_met"])  # Cannot claim release targets with missing memory/hitches!

        # CLI --fail-on-reject --require-all-guards returns exit code 2 on missing guards
        p_miss_file = self.root / "missing.json"
        p_miss_file.write_text(json.dumps({"pairs": p_miss}), encoding="utf-8")
        rc, out_m = self._run_cli(["compare", "--input", str(p_miss_file), "--require-all-guards", "--fail-on-reject"])
        self.assertEqual(rc, 2)
        self.assertEqual(out_m["overall_verdict"], "INCOMPLETE_EVIDENCE")


if __name__ == "__main__":
    unittest.main()
