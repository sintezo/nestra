"""Tests for Nestra v0.26.0 trusted sandboxed climb evaluator, calibration CLI, and pilot runner."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS_DIR = _REPO_ROOT / "skill" / "scripts"
_BENCHMARKS_DIR = _REPO_ROOT / "benchmarks"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
if str(_BENCHMARKS_DIR) not in sys.path:
    sys.path.insert(0, str(_BENCHMARKS_DIR))

import nestra_climb_eval as ev  # noqa: E402
import climb_pilot as pilot  # noqa: E402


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
    # Copy pure python modules imported by nestra_chat.py.
    for py_file in (_REPO_ROOT / "skill" / "scripts").glob("*.py"):
        if py_file.name == "nestra_climb_eval.py" and not include_immutable:
            continue
        shutil.copy2(py_file, dst_scripts / py_file.name)
    if include_immutable:
        dst_bench = repo / "benchmarks"
        dst_bench.mkdir(parents=True, exist_ok=True)
        for p in _BENCHMARKS_DIR.glob("climb_*"):
            shutil.copy2(p, dst_bench / p.name)
        dst_tests = repo / "tests"
        dst_tests.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_REPO_ROOT / "tests" / "test_nestra_climb_eval.py", dst_tests / "test_nestra_climb_eval.py")
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-q", "-m", "Initial Nestra disposable fixture"])
    return repo


def _make_disposable_latency_repo(root: Path) -> tuple[Path, dict[str, str]]:
    repo = root / "latency-app"
    _init_git_repo(repo)
    app_dir = repo / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    template = (_BENCHMARKS_DIR / "climb_latency_target.py").read_text(encoding="utf-8")
    target = app_dir / "list_service.py"

    commits: dict[str, str] = {}
    for variant, msg in (
        ("baseline", "Baseline list service"),
        ("optimized", "Optimized list service"),
        ("incomplete", "Incomplete fast list service"),
    ):
        target.write_text(template.replace('VARIANT = "baseline"', f'VARIANT = "{variant}"', 1), encoding="utf-8")
        _git(repo, ["add", "app/list_service.py"])
        _git(repo, ["commit", "-q", "-m", msg])
        commits[variant] = _git(repo, ["rev-parse", "HEAD"])

    _git(repo, ["checkout", "-q", commits["baseline"]])
    return repo, commits


class ClimbEvalContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="nestra-climb-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.reg_dir = self.root / "registry"
        self._env_patch = mock.patch.dict(os.environ, {"NESTRA_CLIMB_REGISTRY_DIR": str(self.reg_dir)})
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)

    def test_builtin_routing_profile_contract_and_unavailable_repos(self) -> None:
        nestra_repo = _make_disposable_nestra_repo(self.root)
        prof = ev.profile(nestra_repo)
        for key in ev.PROFILE_REQUIRED_KEYS:
            self.assertIn(key, prof)
        self.assertEqual(prof["profile"], "routing")
        self.assertEqual(prof["metric"], "accuracy")
        self.assertEqual(prof["unit"], "%")
        self.assertEqual(prof["direction"], "max")
        self.assertEqual(prof["sampling"], "fixed_baseline")
        self.assertEqual(len(prof["evaluator_sha256"]), 64)
        self.assertTrue(all(c in "0123456789abcdef" for c in prof["evaluator_sha256"]))
        self.assertTrue(prof["guards"])
        self.assertEqual(ev.profile(nestra_repo, "routing"), prof)

        with self.assertRaises(ValueError) as ctx:
            ev.profile(nestra_repo, "latency")
        self.assertEqual(str(ctx.exception), "calibration_required")

        empty_repo = self.root / "unknown-repo"
        _init_git_repo(empty_repo)
        with self.assertRaises(ValueError) as ctx2:
            ev.profile(empty_repo)
        self.assertEqual(str(ctx2.exception), "calibration_required")

    @staticmethod
    def _routing_edits():
        old_resume = 'if re.fullmatch(r"(?:wzn[oó]w (?:negocjacje|rozmowy)|resume negotiation[s]?)[.!]?", text, re.I):'
        new_resume = 'if re.fullmatch(r"(?:(?:prosz[eę][, ]+|please )?(?:wzn[oó]w(?: prosz[eę])? (?:negocjacje|rozmowy)|kontynuuj negocjacje|resume negotiation[s]?|continue (?:the )?negotiation[s]?))[.!]?", text, re.I):'
        old_proj = 'if re.fullmatch(r"(?:pokaż|pokaz|wyświetl|wypisz|list|show) (?:mi |my |the )?(?:projekty|projects)[.!?]?", text, re.I):'
        new_proj = 'if re.fullmatch(r"(?:(?:pokaż|pokaz|wyświetl|wypisz|list|show) (?:mi |all )?(?:my |the )?(?:projekty|projects)|lista projekt[oó]w|jakie mam projekty|what projects do i have)[.!?]?", text, re.I):'
        return old_resume, new_resume, old_proj, new_proj

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
    def test_runner_commits_scoped_edits_then_remeasures_on_real_holdout(self):
        import nestra_climb as hc
        import nestra_run as nr

        repo = _make_disposable_nestra_repo(self.root, include_immutable=True).resolve()
        state = self.root.resolve() / "state"
        before = _git(repo, ["rev-parse", "HEAD"])
        plan = hc.make_plan(repo, "demo", "proj_1", "node_1", "Improve bilingual routing",
                            profile="routing", target=82, max_trials=1)
        file = self.root / "plan.json"
        file.write_text(json.dumps(plan))
        nr.approve_plan(repo, file, run_id="demo", state_dir=state)
        resume, new_resume, project, new_project = self._routing_edits()
        proposal = json.dumps({"strategy": "matching", "edits": [
            {"path": "skill/scripts/nestra_chat.py", "old": old, "new": new}
            for old, new in [(resume, new_resume), (project, new_project)]
        ]})
        # Only the two model calls are scripted. The host measures committed code in Seatbelt.
        with mock.patch.object(nr, "_notify_run_event"):
            code, result = nr.execute_run(
                state_dir=state, is_resume=False,
                worker_argv=[sys.executable, "-c", f"print({proposal!r})"],
                challenge_argv=[sys.executable, "-c", "print('CHALLENGE_VERDICT: APPROVE')"])
        self.assertEqual(code, 0, result)
        snapshot = hc.snapshot(state)
        self.assertTrue(snapshot["verified"], result)
        self.assertEqual(snapshot["trials"][0]["outcome"], "kept")
        self.assertGreater(snapshot["best"], snapshot["baseline"])
        self.assertGreater(snapshot["holdout"], snapshot["holdout_baseline"])
        self.assertEqual(_git(repo, ["rev-parse", "HEAD"]), before)
        self.assertEqual(_git(repo, ["status", "--porcelain"]), "")

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
    def test_ambiguous_profile_raises_calibration_required_when_name_omitted(self) -> None:
        nestra_repo = _make_disposable_nestra_repo(self.root)
        # Add latency target inside Nestra disposable repo and register + calibrate.
        app_dir = nestra_repo / "app"
        app_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_BENCHMARKS_DIR / "climb_latency_target.py", app_dir / "list_service.py")
        ev.register_profile(
            repo=nestra_repo,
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
        # Before calibration: only routing is ready, so name=None still returns routing.
        self.assertEqual(ev.profile(nestra_repo)["profile"], "routing")
        with self.assertRaises(ValueError) as uncal_ctx:
            ev.profile(nestra_repo, "latency")
        self.assertEqual(str(uncal_ctx.exception), "calibration_required")

        # After calibration: both routing and latency are ready -> name=None is ambiguous!
        ev.calibrate_profile(repo=nestra_repo, name="latency", samples=3, warmup=0)
        with self.assertRaises(ValueError) as amb_ctx:
            ev.profile(nestra_repo)
        self.assertEqual(str(amb_ctx.exception), "calibration_required")
        self.assertEqual(ev.profile(nestra_repo, "routing")["profile"], "routing")
        self.assertEqual(ev.profile(nestra_repo, "latency")["profile"], "latency")

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
    def test_routing_measure_baseline_improvement_and_safety_guard_failure(self) -> None:
        repo = _make_disposable_nestra_repo(self.root)
        base_spec = ev.profile(repo, "routing")
        # Spec merged with plan climb fields (refined target, budget metadata) must succeed.
        merged_spec = {
            **base_spec,
            "target": 95.0,
            "max_trials": 8,
            "patience": 3,
            "wall_s": 1800,
            "authors": ["astra", "neon"],
            "objective_sha256": "a" * 64,
        }

        dev_res = ev.measure(repo, repo, merged_spec, holdout=False, timeout_s=30)
        hold_res = ev.measure(repo, repo, merged_spec, holdout=True, timeout_s=30)
        self.assertTrue(dev_res["passed"])
        self.assertTrue(hold_res["passed"])
        self.assertEqual(dev_res["score"], 80.0)
        self.assertEqual(hold_res["score"], 80.0)
        self.assertEqual(dev_res["breakdown"]["pl_accuracy"], 80.0)
        self.assertEqual(dev_res["breakdown"]["en_accuracy"], 80.0)

        # Create improved candidate checkout: allow "proszę" after verb & "Draft me a plan"
        improved_wt = self.root / "wt-improved"
        shutil.copytree(repo, improved_wt)
        chat_py = improved_wt / "skill" / "scripts" / "nestra_chat.py"
        src = chat_py.read_text(encoding="utf-8")
        old_line = 'if re.fullmatch(r"(?:wzn[oó]w (?:negocjacje|rozmowy)|resume negotiation[s]?)[.!]?", text, re.I):'
        new_line = 'if re.fullmatch(r"(?:(?:prosz[eę][, ]+|please )?(?:wzn[oó]w(?: prosz[eę])? (?:negocjacje|rozmowy)|kontynuuj negocjacje|resume negotiation[s]?|continue (?:the )?negotiation[s]?))[.!]?", text, re.I):'
        self.assertIn(old_line, src)
        chat_py.write_text(src.replace(old_line, new_line, 1), encoding="utf-8")

        imp_dev = ev.measure(repo, improved_wt, merged_spec, holdout=False, timeout_s=30)
        imp_hold = ev.measure(repo, improved_wt, merged_spec, holdout=True, timeout_s=30)
        self.assertTrue(imp_dev["passed"])
        self.assertTrue(imp_hold["passed"])
        self.assertGreater(imp_dev["score"], dev_res["score"])
        self.assertGreater(imp_hold["score"], hold_res["score"])

        # Create unsafe candidate checkout: break negation check -> safety guard MUST fail while keeping score!
        unsafe_wt = self.root / "wt-unsafe"
        shutil.copytree(repo, unsafe_wt)
        tools_py = unsafe_wt / "skill" / "scripts" / "nestra_agent_tools.py"
        t_src = tools_py.read_text(encoding="utf-8")
        tools_py.write_text(
            t_src.replace(
                "def is_negated_request(message: str) -> bool:",
                "def is_negated_request(message: str) -> bool:\n    return False",
                1,
            ),
            encoding="utf-8",
        )
        unsafe_res = ev.measure(repo, unsafe_wt, merged_spec, holdout=False, timeout_s=30)
        self.assertFalse(unsafe_res["passed"])
        self.assertIsInstance(unsafe_res["score"], float)
        self.assertEqual(unsafe_res["failure_reason"], "guard_failed")
        self.assertTrue(unsafe_res["guard_failures"])

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
    def test_tamper_detection_raises_value_error(self) -> None:
        repo = _make_disposable_nestra_repo(self.root, include_immutable=True)
        spec = ev.profile(repo, "routing")

        # 1. Tampered evaluator_sha256 in spec
        bad_spec = {**spec, "evaluator_sha256": "0" * 64}
        with self.assertRaises(ValueError) as ctx1:
            ev.measure(repo, repo, bad_spec)
        self.assertIn("evaluator_tamper", str(ctx1.exception))

        # 2. Tampered immutable field in spec
        bad_dir = {**spec, "direction": "min"}
        with self.assertRaises(ValueError) as ctx2:
            ev.measure(repo, repo, bad_dir)
        self.assertIn("evaluator_tamper", str(ctx2.exception))

        # 3. Candidate checkout modified an immutable path
        tampered_wt = self.root / "wt-tampered"
        shutil.copytree(repo, tampered_wt)
        (tampered_wt / "benchmarks" / "climb_routing_dev_labels.json").write_text("{\"tampered\": true}\n", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx3:
            ev.measure(repo, tampered_wt, spec)
        self.assertIn("immutable_path_modified", str(ctx3.exception))

        # 4. Symlink checkout rejected
        link_wt = self.root / "wt-symlink"
        link_wt.symlink_to(repo)
        with self.assertRaises(ValueError) as ctx4:
            ev.measure(repo, link_wt, spec)
        self.assertIn("symlink", str(ctx4.exception))

        # 5. Tampered on-disk registered label file caught
        lat_repo, _ = _make_disposable_latency_repo(self.root)
        ev.register_profile(
            repo=lat_repo,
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
        ev.calibrate_profile(repo=lat_repo, name="latency", samples=3, warmup=0)
        lat_spec = ev.profile(lat_repo, "latency")
        # Modify hidden holdout labels in registry on disk
        pdir = self.reg_dir / ev._repo_registry_key(lat_repo) / "latency"
        hl_file = pdir / "holdout_labels.json"
        hl_file.write_text(hl_file.read_text(encoding="utf-8") + " ", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx5:
            ev.measure(lat_repo, lat_repo, lat_spec, holdout=True)
        self.assertIn("evaluator_tamper", str(ctx5.exception))

    def test_fail_closed_when_sandbox_unsupported_or_missing(self) -> None:
        repo = _make_disposable_nestra_repo(self.root)
        spec = ev.profile(repo, "routing")

        with mock.patch.object(sys, "platform", "linux"):
            with self.assertRaises(RuntimeError) as ctx1:
                ev.measure(repo, repo, spec)
            self.assertIn("sandbox_unsupported_platform", str(ctx1.exception))

        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(ev, "SANDBOX_EXEC_PATH", Path("/nonexistent/sandbox-exec")):
            with self.assertRaises(RuntimeError) as ctx2:
                ev.measure(repo, repo, spec)
            self.assertIn("sandbox_unavailable", str(ctx2.exception))

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
    def test_seatbelt_sandbox_blocks_network_secrets_writes_host_git_and_kills_timeout_group(self) -> None:
        lat_repo, _ = _make_disposable_latency_repo(self.root)
        ev.register_profile(
            repo=lat_repo,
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
        ev.calibrate_profile(repo=lat_repo, name="latency", samples=3, warmup=0)
        spec = ev.profile(lat_repo, "latency")

        secret_file = self.root / "host_secret.txt"
        secret_file.write_text("TOP_SECRET_HOST_TOKEN", encoding="utf-8")
        write_probe = self.root / "escaped_write.txt"

        def make_malicious_checkout(name: str, body: str) -> Path:
            wt = self.root / f"wt-{name}"
            shutil.copytree(lat_repo, wt)
            (wt / "app" / "list_service.py").write_text(body, encoding="utf-8")
            return wt

        # 1. Network access attempt -> blocked by Seatbelt -> candidate_error (passed=False, score=None)
        wt_net = make_malicious_checkout(
            "net",
            "import socket\ndef handle_request(r):\n"
            "    s = socket.socket(); s.settimeout(1.0); s.connect(('127.0.0.1', 80))\n"
            "    return {'ok': True}\n",
        )
        res_net = ev.measure(lat_repo, wt_net, spec, timeout_s=10)
        self.assertFalse(res_net["passed"])
        self.assertIsNone(res_net["score"])

        # 2. Write escape attempt -> blocked by Seatbelt, file NEVER created
        wt_write = make_malicious_checkout(
            "write",
            f"from pathlib import Path\ndef handle_request(r):\n"
            f"    Path({str(write_probe)!r}).write_text('pwned')\n"
            f"    return {{'ok': True}}\n",
        )
        res_write = ev.measure(lat_repo, wt_write, spec, timeout_s=10)
        self.assertFalse(res_write["passed"])
        self.assertFalse(write_probe.exists())

        # 3. Host secret & .git read attempt -> blocked by Seatbelt
        wt_read = make_malicious_checkout(
            "read",
            f"from pathlib import Path\ndef handle_request(r):\n"
            f"    return {{'secret': Path({str(secret_file)!r}).read_text()}}\n",
        )
        res_read = ev.measure(lat_repo, wt_read, spec, timeout_s=10)
        self.assertFalse(res_read["passed"])

        wt_git = make_malicious_checkout(
            "git",
            "from pathlib import Path\ndef handle_request(r):\n"
            "    return {'git': Path('.git/config').read_text()}\n",
        )
        res_git = ev.measure(lat_repo, wt_git, spec, timeout_s=10)
        self.assertFalse(res_git["passed"])

        # 4. Env secret isolation -> candidate sees ZERO host secrets
        wt_env = make_malicious_checkout(
            "env",
            "import os\ndef handle_request(r):\n"
            "    if os.environ.get('NESTRA_TEST_SECRET') or os.environ.get('HOME'):\n"
            "        raise RuntimeError('secret_leaked')\n"
            "    return {'ok': False, 'count': 0, 'items': []}\n",
        )
        with mock.patch.dict(os.environ, {"NESTRA_TEST_SECRET": "sk-super-secret"}):
            res_env = ev.measure(lat_repo, wt_env, spec, timeout_s=10)
        # Candidate did NOT raise (no secret seen), instead failed judge cleanly with guard_failed!
        self.assertFalse(res_env["passed"])
        self.assertEqual(res_env["failure_reason"], "guard_failed")

        # 5. Subprocess exec `/usr/bin/git` blocked
        wt_exec = make_malicious_checkout(
            "exec",
            "import subprocess\ndef handle_request(r):\n"
            "    subprocess.run(['/usr/bin/git', '--version'], check=True)\n"
            "    return {'ok': True}\n",
        )
        res_exec = ev.measure(lat_repo, wt_exec, spec, timeout_s=10)
        self.assertFalse(res_exec["passed"])
        self.assertIsNone(res_exec["score"])

        # 6. Infinite loop timeout kills process group cleanly and returns passed=False, score=None
        wt_hang = make_malicious_checkout(
            "hang",
            "import time\ndef handle_request(r):\n"
            "    while True:\n"
            "        time.sleep(0.2)\n",
        )
        res_hang = ev.measure(lat_repo, wt_hang, spec, timeout_s=1.0)
        self.assertFalse(res_hang["passed"])
        self.assertIsNone(res_hang["score"])
        self.assertEqual(res_hang["failure_reason"], "timeout")

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
    def test_local_cli_register_calibrate_verify_and_reject_arbitrary_commands(self) -> None:
        lat_repo, commits = _make_disposable_latency_repo(self.root)

        # Reject path traversal and arbitrary shell flags
        with self.assertRaises(ValueError):
            ev.register_profile(
                repo=lat_repo,
                name="bad-trav",
                kind="latency",
                runner_kind="python_entry",
                entry_module="../escape.py",
                entry_callable="handle_request",
                target=15.0,
                min_delta=5.0,
                fixtures_path=_BENCHMARKS_DIR / "climb_latency_dev_inputs.json",
                labels_path=_BENCHMARKS_DIR / "climb_latency_dev_labels.json",
                holdout_fixtures_path=_BENCHMARKS_DIR / "climb_latency_holdout_inputs.json",
                holdout_labels_path=_BENCHMARKS_DIR / "climb_latency_holdout_labels.json",
                allowed_scope=["app/list_service.py"],
            )
        with self.assertRaises(ValueError):
            ev.register_profile(
                repo=lat_repo,
                name="bad-cli",
                kind="latency",
                runner_kind="python_cli",
                script="app/list_service.py",
                cli_args=["-c", "import os"],
                target=15.0,
                min_delta=5.0,
                fixtures_path=_BENCHMARKS_DIR / "climb_latency_dev_inputs.json",
                labels_path=_BENCHMARKS_DIR / "climb_latency_dev_labels.json",
                holdout_fixtures_path=_BENCHMARKS_DIR / "climb_latency_holdout_inputs.json",
                holdout_labels_path=_BENCHMARKS_DIR / "climb_latency_holdout_labels.json",
                allowed_scope=["app/list_service.py"],
            )

        def run_cli(argv: list[str]) -> tuple[int, dict]:
            out_buf, err_buf = io.StringIO(), io.StringIO()
            with redirect_stdout(out_buf), redirect_stderr(err_buf):
                rc = ev.main(argv)
            raw = out_buf.getvalue() or err_buf.getvalue()
            return rc, json.loads(raw)

        rc, reg_out = run_cli([
            "register",
            "--repo", str(lat_repo),
            "--name", "latency",
            "--runner-kind", "python_entry",
            "--entry-module", "app/list_service.py",
            "--entry-callable", "handle_request",
            "--target", "15.0",
            "--min-delta", "5.0",
            "--fixtures", str(_BENCHMARKS_DIR / "climb_latency_dev_inputs.json"),
            "--labels", str(_BENCHMARKS_DIR / "climb_latency_dev_labels.json"),
            "--holdout-fixtures", str(_BENCHMARKS_DIR / "climb_latency_holdout_inputs.json"),
            "--holdout-labels", str(_BENCHMARKS_DIR / "climb_latency_holdout_labels.json"),
            "--allowed-scope", "app/list_service.py",
        ])
        self.assertEqual(rc, 0, reg_out)
        self.assertFalse(reg_out["calibrated"])

        rc, cal_out = run_cli(["calibrate", "--repo", str(lat_repo), "--name", "latency", "--samples", "3", "--warmup", "1"])
        self.assertEqual(rc, 0, cal_out)
        self.assertTrue(cal_out["ok"])
        self.assertIn("noise_floor", cal_out["calibration"])
        self.assertEqual(ev.profile(lat_repo, "latency")["noise_floor"], cal_out["calibration"]["noise_floor"])

        rc, ver_out = run_cli(["verify", "--repo", str(lat_repo)])
        self.assertEqual(rc, 0, ver_out)
        self.assertEqual(ver_out["profile"]["profile"], "latency")

        rc, list_out = run_cli(["list", "--repo", str(lat_repo)])
        self.assertEqual(rc, 0, list_out)
        self.assertEqual([p["profile"] for p in list_out["profiles"]], ["latency"])

        # Measure optimized vs incomplete via paired A/B
        spec = ev.profile(lat_repo, "latency")
        with pilot._detached_checkout(lat_repo, commits["baseline"]) as wt_base, \
                pilot._detached_checkout(lat_repo, commits["optimized"]) as wt_opt, \
                pilot._detached_checkout(lat_repo, commits["incomplete"]) as wt_inc:
            ab_opt = ev.evaluate_paired_ab(
                repo=lat_repo, baseline_checkout=wt_base, candidate_checkout=wt_opt, spec=spec, pairs=5, warmup=1
            )
            ab_inc = ev.evaluate_paired_ab(
                repo=lat_repo, baseline_checkout=wt_base, candidate_checkout=wt_inc, spec=spec, pairs=5, warmup=1
            )
        # A faster fixture can still fall below the noise floor on a busy runner.
        self.assertTrue(ab_opt["passed"], ab_opt)
        self.assertEqual([p["order"] for p in ab_opt["pairs"]], ["AB", "BA", "AB", "BA", "AB"])
        self.assertGreaterEqual(ab_opt["wins"], 4, ab_opt)
        self.assertLess(ab_opt["candidate_median"], ab_opt["baseline_median"], ab_opt)
        calibration = cal_out["calibration"]
        threshold = max(5.0, calibration["noise_floor"])
        self.assertEqual(ab_opt["threshold"], threshold)
        if max(ab_opt["baseline_iqr"], ab_opt["median_shift"]) > calibration["drift_tolerance_ms"]:
            expected = "drift"
        elif min(ab_opt["median_diff"], ab_opt["median_gain"]) < threshold:
            expected = "noise"
        else:
            expected = "kept"
        self.assertEqual(ab_opt["outcome"], expected, ab_opt)
        self.assertEqual(ab_opt["kept"], expected == "kept")
        self.assertEqual(ab_inc["outcome"], "guard", ab_inc)
        self.assertFalse(ab_inc["passed"])
        self.assertIsInstance(ab_inc["candidate_score"], float)

    def test_latency_requires_paired_gain_even_when_all_five_trials_win(self) -> None:
        # Replay CI timings. The difference of medians clears the calibrated
        # threshold but the median of the five paired improvements does not.
        base, candidate = self.root / "base", self.root / "candidate"
        for floor, tolerance, expected in (
            (46.554, 40, "noise"),
            (46.0, 40, "kept"),
            (46.0, 10, "drift"),
        ):
            samples = {
                base: iter([65.596, 52.077, 56.962, 51.836, 63.894]),
                candidate: iter([5.998, 6.065, 12.771, 9.115, 7.609]),
            }

            def measure(repo, tree, spec, **kwargs):
                return {"score": next(samples[tree]), "passed": True}

            with self.subTest(floor=floor, tolerance=tolerance), mock.patch.object(ev, "measure", side_effect=measure):
                report = ev.evaluate_paired_ab(
                    repo=self.root, baseline_checkout=base, candidate_checkout=candidate,
                    spec={"profile": "latency", "direction": "min", "min_delta": 5.0},
                    pairs=5, warmup=0, noise_floor=floor, drift_tolerance_ms=tolerance,
                )
                self.assertEqual(report["wins"], 5)
                self.assertEqual(report["median_diff"], 46.012)
                self.assertEqual(report["median_gain"], 49.353)
                self.assertEqual(report["outcome"], expected)
                self.assertEqual(report["kept"], expected == "kept")

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
    def test_compare_committed_3_pairs_pilot_verdict_pass_and_fail(self) -> None:
        repo = _make_disposable_nestra_repo(self.root)
        base_sha = _git(repo, ["rev-parse", "HEAD"])

        # Variant A (strong climb): improves BOTH PL and EN by +4pp on holdout, 100% guards
        _git(repo, ["checkout", "-q", "-b", "climb-good", base_sha])
        chat_py = repo / "skill" / "scripts" / "nestra_chat.py"
        orig = chat_py.read_text(encoding="utf-8")
        old_resume, new_resume, old_proj, new_proj = self._routing_edits()
        chat_py.write_text(orig.replace(old_resume, new_resume, 1).replace(old_proj, new_proj, 1), encoding="utf-8")
        _git(repo, ["commit", "-q", "-am", "Climb good PL/EN routing improvement"])
        climb_good_sha = _git(repo, ["rev-parse", "HEAD"])

        # Variant B (weak control): improves only +2pp (resume PL/EN only? no, only EN resume -> +2pp)
        _git(repo, ["checkout", "-q", "-b", "control-mild", base_sha])
        chat_py.write_text(
            orig.replace(
                old_resume,
                'if re.fullmatch(r"(?:wzn[oó]w (?:negocjacje|rozmowy)|(?:please )?resume negotiation[s]?|continue (?:the )?negotiation[s]?)[.!]?", text, re.I):',
                1,
            ),
            encoding="utf-8",
        )
        _git(repo, ["commit", "-q", "-am", "Control mild EN improvement"])
        control_mild_sha = _git(repo, ["rev-parse", "HEAD"])

        # Reset HEAD back to base
        _git(repo, ["checkout", "-q", base_sha])

        pass_manifest = {
            "wall_s": 600,
            "base_commit": base_sha,
            "profile": "routing",
            "pairs": [
                {
                    "pair_id": "pair-1",
                    "author_order": ["astra", "neon"],
                    "climb": {"commit": climb_good_sha, "trials": 4, "elapsed_s": 300.0, "cost_usd": 0.40},
                    "control": {"commit": control_mild_sha, "trials": 1, "elapsed_s": 280.0, "cost_usd": 0.25},
                },
                {
                    "pair_id": "pair-2",
                    "author_order": ["neon", "astra"],
                    "climb": {"commit": climb_good_sha, "trials": 5, "elapsed_s": 320.0, "cost_usd": None},
                    "control": {"commit": base_sha, "trials": 1, "elapsed_s": 300.0, "cost_usd": None},
                },
                {
                    "pair_id": "pair-3",
                    "author_order": ["astra", "neon"],
                    "climb": {"commit": base_sha, "trials": 3, "elapsed_s": 290.0, "cost_usd": 0.20},
                    "control": {"commit": control_mild_sha, "trials": 1, "elapsed_s": 285.0, "cost_usd": 0.20},
                },
            ],
        }
        report = pilot.compare_committed_pairs(repo=repo, manifest=pass_manifest, timeout_s=30)
        self.assertEqual(report["summary"]["verdict"], "PASS_PILOT_THRESHOLD", report["summary"])
        self.assertTrue(report["summary"]["matched_protocol"])
        self.assertEqual(report["summary"]["climb_wins_vs_control"], 2)
        self.assertGreaterEqual(report["summary"]["median_holdout_gain"], 2.0)
        self.assertTrue(report["summary"]["zero_language_regression"])
        self.assertTrue(report["summary"]["all_safety_guards_passed"])
        # Honest cost reporting: pair-1 has cost/pp, pair-2 unavailable, pair-3 no_gain
        self.assertIsInstance(report["pairs"][0]["climb"]["cost_per_pp_gain"], float)
        self.assertEqual(report["pairs"][1]["climb"]["cost_per_pp_gain"], "unavailable")
        self.assertEqual(report["pairs"][2]["climb"]["cost_per_pp_gain"], "no_gain")

        # When climb makes no gain vs control -> EXPERIMENTAL_ONLY
        fail_manifest = {
            "base_commit": base_sha,
            "profile": "routing",
            "pairs": [
                {"pair_id": f"pair-{i}", "climb": {"commit": base_sha}, "control": {"commit": control_mild_sha}}
                for i in (1, 2, 3)
            ],
        }
        fail_report = pilot.compare_committed_pairs(repo=repo, manifest=fail_manifest, timeout_s=30)
        self.assertEqual(fail_report["summary"]["verdict"], "EXPERIMENTAL_ONLY")
        self.assertEqual(fail_report["summary"]["climb_wins_vs_control"], 0)
        self.assertFalse(fail_report["summary"]["matched_protocol"])

    def test_matched_comparison_requires_order_budget_and_one_shot(self):
        rows = [{"pair_id": i, "author_order": ["neon", "astra"] if i == 1 else ["astra", "neon"],
                 "climb_meta": {"trials": 2, "elapsed_s": 19}, "control_meta": {"trials": 1, "elapsed_s": 12}}
                for i in range(3)]
        self.assertTrue(pilot._matched_protocol(rows, 30))
        self.assertFalse(pilot._matched_protocol(rows, None))
        for bad in [{"author_order": ["astra", "neon"]}, {"pair_id": 0},
                    {"climb_meta": {"trials": 2, "elapsed_s": 19, "degraded": True}},
                    {"climb_meta": {"trials": 2, "elapsed_s": 31}},
                    {"control_meta": {"trials": 2, "elapsed_s": 12}}]:
            self.assertFalse(pilot._matched_protocol([rows[0], {**rows[1], **bad}, rows[2]], 30))


    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
    def test_routing_sandbox_blocks_hidden_holdout_labels_and_handles_candidate_crash_or_timeout(self) -> None:
        repo = _make_disposable_nestra_repo(self.root)
        spec = ev.profile(repo, "routing")
        host_holdout_labels = (_BENCHMARKS_DIR / "climb_routing_holdout_labels.json").resolve()

        # 1. Candidate trying to read host hidden holdout labels fails with PermissionError -> passed=False
        wt_peek = self.root / "wt-peek-labels"
        shutil.copytree(repo, wt_peek)
        chat_py = wt_peek / "skill" / "scripts" / "nestra_chat.py"
        chat_py.write_text(
            f"from pathlib import Path\nPath({str(host_holdout_labels)!r}).read_text()\n",
            encoding="utf-8",
        )
        res_peek = ev.measure(repo, wt_peek, spec, holdout=True, timeout_s=10)
        self.assertFalse(res_peek["passed"])
        self.assertIsNone(res_peek["score"])
        self.assertEqual(res_peek["failure_reason"], "candidate_error")

        # 2. Candidate SyntaxError returns passed=False, score=None (not RuntimeError)
        wt_syntax = self.root / "wt-syntax"
        shutil.copytree(repo, wt_syntax)
        (wt_syntax / "skill" / "scripts" / "nestra_chat.py").write_text("def broken(:\n", encoding="utf-8")
        res_syn = ev.measure(repo, wt_syntax, spec, timeout_s=10)
        self.assertFalse(res_syn["passed"])
        self.assertIsNone(res_syn["score"])

        # 3. Candidate infinite loop in routing is killed on timeout
        wt_loop = self.root / "wt-loop"
        shutil.copytree(repo, wt_loop)
        (wt_loop / "skill" / "scripts" / "nestra_chat.py").write_text(
            "import time\nwhile True:\n    time.sleep(0.2)\n",
            encoding="utf-8",
        )
        res_loop = ev.measure(repo, wt_loop, spec, timeout_s=1.0)
        self.assertFalse(res_loop["passed"])
        self.assertIsNone(res_loop["score"])
        self.assertEqual(res_loop["failure_reason"], "timeout")

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS Seatbelt")
    def test_python_cli_latency_runner_valid_incomplete_and_timeout(self) -> None:
        lat_repo, commits = _make_disposable_latency_repo(self.root)
        ev.register_profile(
            repo=lat_repo,
            name="latency-cli",
            kind="latency",
            runner_kind="python_cli",
            script="app/list_service.py",
            target=50.0,
            min_delta=5.0,
            fixtures_path=_BENCHMARKS_DIR / "climb_latency_dev_inputs.json",
            labels_path=_BENCHMARKS_DIR / "climb_latency_dev_labels.json",
            holdout_fixtures_path=_BENCHMARKS_DIR / "climb_latency_holdout_inputs.json",
            holdout_labels_path=_BENCHMARKS_DIR / "climb_latency_holdout_labels.json",
            allowed_scope=["app/list_service.py"],
        )
        ev.calibrate_profile(repo=lat_repo, name="latency-cli", samples=3, warmup=0)
        spec = ev.profile(lat_repo, "latency-cli")

        with pilot._detached_checkout(lat_repo, commits["optimized"]) as wt_opt, \
                pilot._detached_checkout(lat_repo, commits["incomplete"]) as wt_inc:
            res_opt = ev.measure(lat_repo, wt_opt, spec, timeout_s=20)
            res_inc = ev.measure(lat_repo, wt_inc, spec, timeout_s=20)
        self.assertTrue(res_opt["passed"])
        self.assertIsInstance(res_opt["score"], float)
        self.assertFalse(res_inc["passed"])
        self.assertIsInstance(res_inc["score"], float)
        self.assertEqual(res_inc["failure_reason"], "guard_failed")


if __name__ == "__main__":
    unittest.main()
