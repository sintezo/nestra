#!/usr/bin/env python3
"""Tests for v0.26.0 AI hill-climbing chat compiler, refinements, calibration fallback, API, SSE, and Mission Control UI."""

from __future__ import annotations

import copy
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import nestra_chat as nc  # noqa: E402
import nestra_climb_chat as ncc  # noqa: E402
import nestra_run as nr  # noqa: E402
import nestra_ui as ui  # noqa: E402


def _init_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test Owner"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "app.py").write_text("def open_list():\n    return [1, 2, 3]\n", encoding="utf-8")
    (repo_dir / "tests").mkdir(exist_ok=True)
    (repo_dir / "tests" / "test_app.py").write_text(
        "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1, 1)\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo_dir, check=True, capture_output=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo_dir, check=True, capture_output=True, text=True
    ).stdout.strip()


import nestra_climb as engine
from contextlib import contextmanager


@contextmanager
def _chat_fixture(mod):
    with mock.patch.multiple(engine, _load_profile=mod.load_profile, make_plan=mod.make_plan,
                             snapshot=mod.snapshot, control=mod.control):
        yield


def _build_mock_climb_module(
    *,
    calibration_required_profiles: set[str | None] | None = None,
    snapshots_by_dir: dict[str, dict[str, Any] | None] | None = None,
    stale_seqs: set[int] | None = None,
) -> tuple[types.ModuleType, dict[str, list[Any]]]:
    """Build a disposable mock `nestra_climb` module matching the engine contract."""
    calls: dict[str, list[Any]] = {"make_plan": [], "snapshot": [], "control": []}
    cal_set = calibration_required_profiles or set()
    snaps = snapshots_by_dir if snapshots_by_dir is not None else {}
    stale = stale_seqs or set()

    mod = types.ModuleType("nestra_climb")

    def make_plan(
        repo: Path,
        project_id: str,
        project_uid: str,
        node_id: str,
        goal: str,
        *,
        wall_s: int = 1800,
        target: float | None = None,
        profile: str | None = None,
        max_trials: int = 8,
        context_policy: str = "balanced",
    ) -> dict[str, Any]:
        calls["make_plan"].append(
            {
                "repo": repo,
                "project_id": project_id,
                "project_uid": project_uid,
                "node_id": node_id,
                "goal": goal,
                "wall_s": wall_s,
                "target": target,
                "profile": profile,
                "max_trials": max_trials,
            }
        )
        if profile in cal_set or ("__all__" in cal_set):
            raise ValueError("calibration_required")
        return real_make_plan(repo, project_id, project_uid, node_id, goal, wall_s=wall_s,
                              target=target, profile=profile, max_trials=max_trials, context_policy=context_policy)

    real_make_plan = engine.make_plan

    def load_profile(repo, name):
        latency = name == "latency"
        return dict(profile=name or "routing", metric="open_ms" if latency else "accuracy",
                    unit="ms" if latency else "%", direction="min" if latency else "max",
                    target=500 if latency else 98, min_delta=20 if latency else 2,
                    guards=["Preserve all items"], sampling="paired_ab" if latency else "fixed_baseline",
                    allowed_scope=["app.py"], immutable_paths=["tests"], evaluator_sha256="b"*64)

    mod.load_profile = load_profile

    def snapshot(state_dir: Path) -> dict[str, Any] | None:
        key = str(Path(state_dir).resolve())
        calls["snapshot"].append(key)
        return copy.deepcopy(snaps.get(key))

    def control(state_dir: Path, action: str, seq: int) -> None:
        key = str(Path(state_dir).resolve())
        calls["control"].append({"state_dir": key, "action": action, "seq": seq})
        if seq in stale:
            raise ValueError("stale_climb")
        cur = snaps.get(key)
        if isinstance(cur, dict):
            cur["seq"] = int(cur.get("seq") or 0) + 1
            if action == "pause":
                cur["status"] = "paused"
                cur["reason"] = "paused"
            elif action == "resume":
                cur["status"] = "running"
                cur["reason"] = ""
            elif action == "finish":
                cur["status"] = "completed"
                cur["reason"] = "owner_finish"
            elif action == "cancel":
                cur["status"] = "cancelled"
                cur["reason"] = "cancelled"
            elif action in ("keep", "discard"):
                cur["status"] = "kept" if action == "keep" else "discarded"

    mod.make_plan = make_plan  # type: ignore[attr-defined]
    mod.snapshot = snapshot  # type: ignore[attr-defined]
    mod.control = control  # type: ignore[attr-defined]
    return mod, calls


def _sample_climb_snapshot(*, seq: int = 5, status: str = "running", direction: str = "min") -> dict[str, Any]:
    if direction == "min":
        return {
            "objective": {
                "profile": "latency",
                "metric": "open_ms",
                "unit": "ms",
                "direction": "min",
                "target": 500.0,
                "min_delta": 20.0,
                "max_trials": 8,
                "patience": 3,
                "wall_s": 1800,
                "authors": ["astra", "neon"],
                "guards": ["tests/test_app.py"],
                "sampling": "paired_ab",
                "objective_sha256": "a" * 64,
            },
            "seq": seq,
            "status": status,
            "reason": "",
            "baseline": 840.0,
            "best": 690.0,
            "elapsed_s": 720,
            "active_author": "astra" if status == "running" else None,
            "verified": False,
            "holdout": None,
            "trials": [
                {
                    "trial": 1,
                    "author": "astra",
                    "score": 755.0,
                    "before": 840.0,
                    "after": 755.0,
                    "gain": 85.0,
                    "elapsed_s": 180,
                    "outcome": "kept",
                    "hypothesis": "Defer thumbnail decoding until rows are visible.",
                    "changed_files": 2,
                    "reviewer": "neon",
                },
                {
                    "trial": 2,
                    "author": "neon",
                    "score": 690.0,
                    "before": 755.0,
                    "after": 690.0,
                    "gain": 65.0,
                    "elapsed_s": 240,
                    "outcome": "kept",
                    "hypothesis": "Batch metadata queries into one fetch.",
                    "changed_files": 1,
                    "reviewer": "astra",
                },
                {
                    "trial": 3,
                    "author": "astra",
                    "score": 460.0,
                    "before": 690.0,
                    "after": 690.0,
                    "gain": 0.0,
                    "elapsed_s": 120,
                    "outcome": "guard",
                    "hypothesis": "Dropped 12 rows; completeness guard failed.",
                    "changed_files": 1,
                    "reviewer": "neon",
                },
                {
                    "trial": 4,
                    "author": "neon",
                    "score": None,
                    "before": 690.0,
                    "after": 690.0,
                    "gain": 0.0,
                    "elapsed_s": 180,
                    "outcome": "infra",
                    "hypothesis": "Harness exited before reporting latency.",
                    "changed_files": 1,
                    "reviewer": None,
                },
            ],
            "agents": [
                {
                    "author": "astra",
                    "attempts": 2,
                    "valid": 2,
                    "kept": 1,
                    "infra": 0,
                    "gain": 85.0,
                    "median_gain": 85.0,
                    "elapsed_s": 300,
                },
                {
                    "author": "neon",
                    "attempts": 2,
                    "valid": 1,
                    "kept": 1,
                    "infra": 1,
                    "gain": 65.0,
                    "median_gain": 65.0,
                    "elapsed_s": 420,
                },
            ],
        }
    return {
        "objective": {
            "profile": "routing",
            "metric": "accuracy",
            "unit": "%",
            "direction": "max",
            "target": 98.0,
            "min_delta": 2.0,
            "max_trials": 8,
            "patience": 3,
            "wall_s": 1800,
            "authors": ["astra", "neon"],
            "guards": ["safety_suite"],
            "sampling": "fixed_baseline",
            "objective_sha256": "b" * 64,
        },
        "seq": seq,
        "status": status,
        "reason": "target" if status == "completed" else "",
        "baseline": 88.0,
        "best": 96.5,
        "elapsed_s": 540,
        "active_author": None,
        "verified": True,
        "holdout": 95.8,
        "trials": [
            {
                "trial": 1,
                "author": "astra",
                "score": 93.0,
                "before": 88.0,
                "after": 93.0,
                "gain": 5.0,
                "elapsed_s": 260,
                "outcome": "kept",
                "hypothesis": "Add negation guard before imperative verbs.",
                "changed_files": 1,
                "reviewer": "neon",
            },
            {
                "trial": 2,
                "author": "neon",
                "score": 96.5,
                "before": 93.0,
                "after": 96.5,
                "gain": 3.5,
                "elapsed_s": 280,
                "outcome": "kept",
                "hypothesis": "Disambiguate Polish project qualifiers.",
                "changed_files": 1,
                "reviewer": "astra",
            },
        ],
        "agents": [
            {"author": "astra", "attempts": 1, "valid": 1, "kept": 1, "infra": 0, "gain": 5.0, "median_gain": 5.0, "elapsed_s": 260},
            {"author": "neon", "attempts": 1, "valid": 1, "kept": 1, "infra": 0, "gain": 3.5, "median_gain": 3.5, "elapsed_s": 280},
        ],
    }


def _wait_turn_done(store: nc.ChatAndDraftStore, thread_id: str, turn_id: str, timeout: float = 5.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        turn = store.get_turn(thread_id, turn_id)
        if turn.get("status") in ("completed", "failed", "cancelled"):
            return turn
        time.sleep(0.02)
    raise TimeoutError(f"turn {turn_id} did not finish")


class TestClimbHostCompiler(unittest.TestCase):
    def test_reviewer_totals_exclude_strategy_calls(self):
        for author, reviewer in (("astra", "neon"), ("neon", "astra")):
            snap = {"objective": {"authors": [author]}, "calls": [
                {"author": reviewer, "stage": "study"},
                {"author": reviewer, "stage": "review", "failure": "review_veto"},
                {"author": reviewer, "stage": "review"},
            ]}
            self.assertIn("recenzent · wywołania 2 · weta 1",
                          ncc.format_climb_status_reply(snap, author=reviewer, polish=True))
            self.assertIn("reviewer · calls 2 · vetoes 1",
                          ncc.format_climb_status_reply(snap, author=reviewer, polish=False))
            self.assertNotIn("reviewer", ncc.format_climb_status_reply(snap, author="other", polish=False))

    def test_chat_distinguishes_accuracy_from_gain(self):
        snap = _sample_climb_snapshot(seq=9, status="completed", direction="max")
        self.assertIn("5 p.p.", ncc.format_climb_status_reply(snap, polish=True, trial=1))
        self.assertIn("5 pp", ncc.format_climb_status_reply(snap, polish=False, author="astra"))
        snap["agents"][0].update(valid=0, kept=0)
        self.assertNotIn("0/0", ncc.format_climb_status_reply(snap, polish=True, author="astra"))


    def test_context_is_explicit_and_never_revises_approved_work(self):
        spec = ncc.parse_climb_draft_request("Optymalizuj routing czatu do 98% przez 30 minut, zwięzły kontekst")
        self.assertEqual(spec["context_policy"], "compact")
        draft = {"plan": {"plan_kind": "hill_climb", "climb": spec}}
        for text, mode in [("Pełny kontekst", "full"), ("Balanced context", "balanced"),
                           ("Give them 10 minutes", "compact")]:
            change = ncc.parse_climb_refinement(text, draft)
            self.assertEqual((change["context_policy"], change["target"]), (mode, 98))
        self.assertIsNone(ncc.parse_climb_refinement("Full context", dict(draft, approved=True)))

    def test_app_latency_scenarios(self):
        for text, profile, target in (
            ("Przyspiesz otwieranie czatu do 25 ms przez 30 minut", "app_chat", 25),
            ("Przyspiesz zimny start do 1,2 s", "app_start", 1200),
            ("Speed up startup to 1200 ms", "app_start", 1200),
            ("Zoptymalizuj uruchomienie aplikacji do 1.2 s", "app_start", 1200),
            ("Optymalizuj otwieranie czatu do 0.25 s", "app_chat", 250),
            ("Improve chat p95 to 25 ms", "app_chat", 25),
            ("Popraw p95 czatu do 25 ms", "app_chat", 25),
            ("Improve chat p95 for 30 minutes", "app_chat", None),
            ("Popraw p95 czatu przez 30 minut", "app_chat", None),
            ("Optimize chart p95 for 20 minutes", "app_chart", None),
            ("Reduce chat p95 to 25 ms", "app_chat", 25),
            ("Lower chart p95 to 350 ms", "app_chart", 350),
            ("Reduce cold start p95 to 1200 ms", "app_start", 1200),
            ("Obniż p95 czatu do 200 ms", "app_chat", 200),
            ("Zmniejsz p95 wykresu do 350 ms", "app_chart", 350),
            ("Skróć zimny start do 1.2 s", "app_start", 1200),
            ("Launch optimization of chat to 25 ms", "app_chat", 25),
            ("Launch optimization to 250 ms", "latency", 250),
            ("Speed up app launch to 1200 ms", "app_start", 1200),
            ("Przyspiesz wykres do 350 ms", "app_chart", 350),
            ("Optimize chart p95 to 350 ms", "app_chart", 350),
        ):
            plan = ncc.parse_climb_draft_request(text)
            self.assertEqual((plan["profile"], plan["target"]), (profile, target))
        self.assertIsNone(ncc.parse_climb_draft_request("Nie przyspieszaj otwierania czatu."))

    def test_pl_and_en_draft_parsing(self) -> None:
        pl = ncc.parse_climb_draft_request(
            "Przyspiesz otwieranie listy do 500 ms. Masz 30 minut. Wszystkie wpisy mają pozostać widoczne."
        )
        self.assertIsNotNone(pl)
        assert pl is not None
        self.assertEqual(pl["profile"], "latency")
        self.assertEqual(pl["target"], 500.0)
        self.assertEqual(pl["wall_s"], 1800)
        self.assertEqual(pl["max_trials"], 8)

        en = ncc.parse_climb_draft_request(
            "Optimize routing accuracy to 98% within 20 minutes, max 10 trials"
        )
        self.assertIsNotNone(en)
        assert en is not None
        self.assertEqual(en["profile"], "routing")
        self.assertEqual(en["target"], 98.0)
        self.assertEqual(en["wall_s"], 1200)
        self.assertEqual(en["max_trials"], 10)

        sole = ncc.parse_climb_draft_request("Run hill climbing for 15 minutes, 6 trials")
        self.assertIsNotNone(sole)
        assert sole is not None
        self.assertIsNone(sole["profile"])
        self.assertEqual(sole["wall_s"], 900)
        self.assertEqual(sole["max_trials"], 6)

    def test_negation_questions_and_ordinary_fixes_do_not_trigger_climb(self) -> None:
        non_triggers = [
            "Nie uruchamiaj optymalizacji",
            "Don't optimize latency right now",
            "Jak działa optymalizacja?",
            "How does hill climbing work?",
            "Napraw przycisk logowania",
            "Fix the crash when opening settings",
            "Przygotuj plan na v0.27",
        ]
        for msg in non_triggers:
            self.assertIsNone(ncc.parse_climb_draft_request(msg), msg=f"Should not trigger climb: {msg}")

    def test_control_and_status_parsing_pl_en(self) -> None:
        self.assertEqual(
            ncc.parse_climb_control_request("Jak idzie?", has_linked_climb=True),
            {"action": "status"},
        )
        self.assertEqual(
            ncc.parse_climb_control_request("Pokaż próby Neona", has_linked_climb=True),
            {"action": "status", "author": "neon"},
        )
        self.assertEqual(
            ncc.parse_climb_control_request("Dlaczego odrzuciliście trzecią zmianę?", has_linked_climb=True),
            {"action": "status", "trial": 3},
        )
        self.assertEqual(
            ncc.parse_climb_control_request("Why was trial 4 rejected?", has_linked_climb=True),
            {"action": "status", "trial": 4},
        )
        self.assertEqual(
            ncc.parse_climb_control_request("Wstrzymaj", has_linked_climb=True),
            {"action": "pause"},
        )
        self.assertEqual(
            ncc.parse_climb_control_request("Wznów", has_linked_climb=True),
            {"action": "resume"},
        )
        self.assertEqual(
            ncc.parse_climb_control_request("Zakończ i sprawdź najlepszą wersję", has_linked_climb=True),
            {"action": "finish"},
        )
        self.assertEqual(
            ncc.parse_climb_control_request("Anuluj", has_linked_climb=True),
            {"action": "cancel"},
        )
        self.assertEqual(
            ncc.parse_climb_control_request("Zachowaj gałąź", has_linked_climb=True),
            {"action": "keep"},
        )
        self.assertEqual(
            ncc.parse_climb_control_request("Odrzuć propozycję", has_linked_climb=True),
            {"action": "discard"},
        )
        # Negations and questions must NEVER return a control action.
        for blocked in ("Nie wstrzymuj", "Don't cancel", "Nie odrzucaj propozycji", "Jak działa pauza?"):
            self.assertIsNone(ncc.parse_climb_control_request(blocked, has_linked_climb=True))
        # Bare words without a linked climb run must NOT hijack ordinary threads.
        self.assertIsNone(ncc.parse_climb_control_request("Jak idzie?", has_linked_climb=False))
        self.assertIsNone(ncc.parse_climb_control_request("Wstrzymaj", has_linked_climb=False))


class TestClimbChatFlowsAndAPI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.auth_dir = self.tmp_dir / "auth"
        self.runs_root = self.tmp_dir / "runs"
        self.runs_root.mkdir(parents=True, exist_ok=True)
        self.repo_a = self.tmp_dir / "repo-alpha"
        self.repo_b = self.tmp_dir / "repo-beta"
        self.sha_a = _init_git_repo(self.repo_a)
        self.sha_b = _init_git_repo(self.repo_b)

        self.csrf = "test-csrf-climb-token"
        self.server = ui.MissionControlServer(
            ("127.0.0.1", 0),
            runs_root=self.runs_root,
            csrf_token=self.csrf,
            auth_dir=self.auth_dir,
            sse_poll_interval=0.05,
            sse_heartbeat_interval=5.0,
        )
        self.port = self.server.server_port
        self.origin = f"http://127.0.0.1:{self.port}"
        self.node_id = self.server.node_id
        self.proj_a = self.server.project_registry.register(project_id="alpha", repo_path=self.repo_a, label="Alpha")
        self.proj_b = self.server.project_registry.register(project_id="beta", repo_path=self.repo_b, label="Beta")
        self._srv_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._srv_thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        bearer: str | None = None,
        include_csrf: bool = True,
        include_origin: bool = True,
    ) -> tuple[int, dict[str, Any], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers: dict[str, str] = {"Accept": "application/json"}
        if include_origin:
            headers["Origin"] = self.origin
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        elif include_csrf:
            headers["X-Nestra-CSRF"] = self.csrf
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        try:
            parsed = json.loads(data.decode("utf-8")) if data else {}
        except ValueError:
            parsed = {"raw": data.decode("utf-8", "replace")}
        return resp.status, parsed, data

    def _pair_device(self, scopes: list[str], label: str = "iPhone") -> tuple[str, str]:
        ch = self.server.device_store.create_pairing_challenge(scopes=scopes, label=label)
        code, payload = self.server.device_store.redeem_pairing_challenge(code=ch["code"], device_label=label)
        self.assertEqual(code, 200)
        return str(payload["device_id"]), str(payload["token"])

    def _post_turn_and_wait(
        self,
        thread_id: str,
        message: str,
        *,
        project_id: str | None = None,
        action_id: str | None = None,
        intent: str | None = None,
        bearer: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        body: dict[str, Any] = {"message": message}
        if project_id is not None:
            body["project_id"] = project_id
        if action_id is not None:
            body["action_id"] = action_id
        if intent is not None:
            body["intent"] = intent
        status, res, _ = self._req("POST", f"/api/v1/chat/threads/{thread_id}/turns", body, bearer=bearer)
        self.assertEqual(status, 202, res)
        turn = _wait_turn_done(self.server.chat_store, thread_id, res["turn"]["turn_id"])
        msgs = self.server.chat_store.get_thread_messages(thread_id)
        asst = next(m for m in reversed(msgs) if m.get("message_id") == turn.get("assistant_message_id"))
        return turn, asst

    def test_capabilities_include_hill_climb(self) -> None:
        code, info, _ = self._req("GET", "/api/v1/node")
        self.assertEqual(code, 200)
        self.assertIn("hill_climb", info["capabilities"])

    def test_polish_strategic_draft_recomputes_and_discloses_study_budget(self) -> None:
        with mock.patch.object(sys, "path", [str(ROOT / "tests"), *sys.path]):
            import test_nestra_climb_eval as fx
        repo = fx._make_disposable_nestra_repo(self.tmp_dir, include_immutable=True)
        self.server.project_registry.register(project_id="routing", repo_path=repo, label="Routing")
        code, result, _ = self._req("POST", "/api/v1/chat/threads", {"project_id": "routing"})
        self.assertEqual(code, 201)
        with mock.patch.dict(os.environ, {"NESTRA_CHAT_LLM_DISABLED": "1"}):
            for message, cap in [("Optymalizuj routing do 98% w trybie strategicznym", 120),
                                 ("Daj im tylko 10 minut", 80)]:
                turn, answer = self._post_turn_and_wait(result["thread"]["thread_id"], message)
                self.assertEqual(turn["status"], "completed")
                spec = answer["plan_card"]["climb"]
                self.assertEqual(spec["search_policy"], "paradigm_v1")
                self.assertEqual(spec["study_seconds"], cap)
                self.assertIn(f"Dwa wywołania do {cap} s", answer["content"])

    def test_project_chat_draft_refine_approve_status_and_controls(self) -> None:
        snaps: dict[str, dict[str, Any] | None] = {}
        mock_hc, calls = _build_mock_climb_module(snapshots_by_dir=snaps)
        with _chat_fixture(mock_hc):
            # 1. Project-scoped thread routes directly to selected project (no project prompt).
            code, th_res, _ = self._req("POST", "/api/v1/chat/threads", {"project_id": "alpha", "title": "Alpha"})
            self.assertEqual(code, 201)
            tid = th_res["thread"]["thread_id"]

            turn1, asst1 = self._post_turn_and_wait(
                tid, "Przyspiesz otwieranie listy do 500 ms. Masz 30 minut. Wszystkie wpisy mają pozostać widoczne."
            )
            self.assertEqual(turn1["status"], "completed")
            pc1 = asst1.get("plan_card")
            self.assertIsNotNone(pc1)
            self.assertEqual(pc1["plan_kind"], "hill_climb")
            self.assertEqual(pc1["climb"]["profile"], "latency")
            self.assertEqual(pc1["climb"]["authors"], ["astra"])
            self.assertEqual(pc1["climb"]["wall_s"], 1800)
            self.assertEqual(pc1["climb"]["target"], 500.0)
            self.assertEqual(calls["make_plan"][-1]["project_id"], "alpha")
            self.assertEqual(calls["make_plan"][-1]["project_uid"], self.proj_a["project_uid"])
            self.assertEqual(calls["make_plan"][-1]["node_id"], self.node_id)

            # Check public draft view exposes climb metadata
            code, draft_view, _ = self._req("GET", f"/api/v1/drafts/{pc1['draft_id']}")
            self.assertEqual(code, 200)
            self.assertEqual(draft_view["schema_version"], "0.7")
            self.assertEqual(draft_view["plan_kind"], "hill_climb")
            self.assertEqual(draft_view["climb"]["wall_s"], 1800)

            # 2. Refinement updates card and plan hash without re-asking project.
            turn2, asst2 = self._post_turn_and_wait(tid, "Daj im tylko 15 minut")
            self.assertEqual(turn2["status"], "completed")
            pc2 = asst2.get("plan_card")
            self.assertIsNotNone(pc2)
            self.assertNotEqual(pc2["draft_id"], pc1["draft_id"])
            self.assertNotEqual(pc2["plan_sha256"], pc1["plan_sha256"])
            self.assertEqual(pc2["climb"]["wall_s"], 900)
            self.assertEqual(pc2["climb"]["target"], 500.0)
            self.assertEqual(pc2["climb"]["profile"], "latency")

            # 3. Approve refined draft via existing flow; links approved_run_key back onto plan_card.
            code, app_res, _ = self._req(
                "POST",
                f"/api/v1/drafts/{pc2['draft_id']}/approve",
                {
                    "node_id": self.node_id,
                    "base_commit": self.sha_a,
                    "plan_sha256": pc2["plan_sha256"],
                    "run_id": "alpha-climb-1",
                },
            )
            self.assertEqual(code, 201, app_res)
            run_key = app_res["run_key"]
            st_dir = ui.resolve_run_dir(self.runs_root, run_key)
            snaps[str(st_dir.resolve())] = _sample_climb_snapshot(seq=5, status="running", direction="min")

            # Verify approved card in thread messages has approved_run_key + climb preserved.
            code, msgs_res, _ = self._req("GET", f"/api/v1/chat/threads/{tid}/messages")
            self.assertEqual(code, 200)
            approved_card = next(
                m["plan_card"] for m in msgs_res["messages"] if (m.get("plan_card") or {}).get("draft_id") == pc2["draft_id"]
            )
            self.assertTrue(approved_card["approved"])
            self.assertEqual(approved_card["approved_run_key"], run_key)
            self.assertEqual(approved_card["climb"]["wall_s"], 900)

            # 4. Status queries from linked approved run_key (general, author, trial).
            _, asst_st = self._post_turn_and_wait(tid, "Jak idzie?")
            self.assertEqual(asst_st.get("climb_control"), {"run_key": run_key, "action": "status"})
            self.assertIn("840 ms", asst_st["content"])
            self.assertIn("690 ms", asst_st["content"])
            self.assertIn("Ostatnia aktualizacja:", asst_st["content"])

            _, asst_neon = self._post_turn_and_wait(tid, "Pokaż próby Neona")
            self.assertEqual(asst_neon.get("climb_control"), {"run_key": run_key, "action": "status", "author": "neon"})
            self.assertIn("Neon", asst_neon["content"])

            _, asst_t3 = self._post_turn_and_wait(tid, "Dlaczego odrzuciliście trzecią zmianę?")
            self.assertEqual(asst_t3.get("climb_control"), {"run_key": run_key, "action": "status", "trial": 3})
            self.assertIn("460 ms", asst_t3["content"])
            self.assertIn("Dropped 12 rows", asst_t3["content"])

            # 5. Control directives attach climb_control WITHOUT calling hc.control (zero implicit mutations!).
            for prompt, expected_action in (
                ("Wstrzymaj", "pause"),
                ("Wznów", "resume"),
                ("Zakończ i sprawdź najlepszą wersję", "finish"),
                ("Anuluj", "cancel"),
                ("Zachowaj gałąź", "keep"),
                ("Odrzuć propozycję", "discard"),
            ):
                _, asst_c = self._post_turn_and_wait(tid, prompt)
                self.assertEqual(asst_c.get("climb_control"), {"run_key": run_key, "action": expected_action})
            self.assertEqual(calls["control"], [], "Chat must NEVER invoke hc.control implicitly!")

            # 6. Negated control must NOT emit climb_control.
            with mock.patch.object(
                self.server.chat_store.llm_adapter,
                "chat_with_tools",
                return_value=({"reply": "OK, nic nie wstrzymuję."}, "llm"),
            ):
                _, asst_neg = self._post_turn_and_wait(tid, "Nie wstrzymuj optymalizacji")
                self.assertNotIn("climb_control", asst_neg)

    def test_general_chat_ambiguity_and_calibration_opt_in_flow(self) -> None:
        mock_hc, calls = _build_mock_climb_module(calibration_required_profiles={"latency"})
        with _chat_fixture(mock_hc):
            # General thread (no bound project) with 2 registered projects -> asks which project.
            code, th_res, _ = self._req("POST", "/api/v1/chat/threads", {"title": "General"})
            self.assertEqual(code, 201)
            tid = th_res["thread"]["thread_id"]

            _, asst1 = self._post_turn_and_wait(tid, "Speed up list opening to 500 ms in 20 minutes")
            self.assertIsNone(asst1.get("plan_card"))
            self.assertIn("alpha", asst1["content"].lower())
            self.assertIn("beta", asst1["content"].lower())
            self.assertEqual(len(calls["make_plan"]), 0)

            # User replies with "alpha" -> hits calibration_required -> offers separate calibration draft (NO auto-draft!).
            _, asst2 = self._post_turn_and_wait(tid, "alpha")
            self.assertIsNone(asst2.get("plan_card"))
            self.assertEqual(len(calls["make_plan"]), 1)
            self.assertEqual(calls["make_plan"][0]["project_id"], "alpha")
            self.assertTrue(asst2.get("suggested_actions"))
            cal_action = asst2["suggested_actions"][0]
            self.assertEqual(cal_action["kind"], "draft_plan")
            self.assertIn("measurement", cal_action["label"].lower())

            # Declining must NOT create a draft.
            with mock.patch.object(
                self.server.chat_store.llm_adapter,
                "chat_with_tools",
                return_value=({"reply": "Understood, not creating a calibration draft."}, "llm"),
            ):
                _, asst_no = self._post_turn_and_wait(tid, "No, don't prepare it")
            self.assertIsNone(asst_no.get("plan_card"))
            self.assertEqual(len(self.server.chat_store.list_drafts()), 0)

            # Trigger again explicitly for alpha, then opt in via action button -> creates usual v0.6 draft_plan!
            _, asst3 = self._post_turn_and_wait(tid, "Speed up list opening in project alpha to 500 ms")
            self.assertIsNone(asst3.get("plan_card"))
            btn_id = asst3["suggested_actions"][0]["id"]

            _, asst4 = self._post_turn_and_wait(tid, "Prepare measurement", action_id=btn_id)
            cal_card = asst4.get("plan_card")
            self.assertIsNotNone(cal_card)
            self.assertNotIn("climb", cal_card)
            self.assertEqual(cal_card["execution_gate"], "ready")
            saved_draft = self.server.chat_store.get_draft(cal_card["draft_id"])
            self.assertEqual(saved_draft["plan"]["schema_version"], nr.SCHEMA_VERSION)
            self.assertNotIn("climb", saved_draft["plan"])
            self.assertIn("tests", saved_draft["plan"]["permissions"]["allowed_scope"])

    def test_cross_project_rejection_and_identity_validation_on_approve_and_controls(self) -> None:
        snaps: dict[str, dict[str, Any] | None] = {}
        stale_seqs: set[int] = {1}
        mock_hc, calls = _build_mock_climb_module(snapshots_by_dir=snaps, stale_seqs=stale_seqs)
        with _chat_fixture(mock_hc):
            # Cross-project mention inside alpha thread is rejected safely.
            code, th_res, _ = self._req("POST", "/api/v1/chat/threads", {"project_id": "alpha"})
            self.assertEqual(code, 201)
            tid = th_res["thread"]["thread_id"]
            _, asst_bad = self._post_turn_and_wait(tid, "Optimize routing for project beta to 98%")
            self.assertIsNone(asst_bad.get("plan_card"))
            self.assertEqual(len(calls["make_plan"]), 0)

            # Create valid climb draft for alpha
            _, asst_ok = self._post_turn_and_wait(tid, "Optimize routing accuracy to 98% in 20 minutes")
            pc = asst_ok["plan_card"]
            draft_id = pc["draft_id"]

            # Tamper test 1: base_sha mismatch if repo advances before approve
            (self.repo_a / "extra.txt").write_text("drift\n", encoding="utf-8")
            subprocess.run(["git", "add", "extra.txt"], cwd=self.repo_a, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "drift"], cwd=self.repo_a, check=True, capture_output=True)
            code, err_res, _ = self._req(
                "POST",
                f"/api/v1/drafts/{draft_id}/approve",
                {"node_id": self.node_id, "base_commit": self.sha_a, "plan_sha256": pc["plan_sha256"], "run_id": "bad-sha"},
            )
            self.assertEqual(code, 409, err_res)
            self.assertEqual(err_res["error"], "climb_base_sha_mismatch")

            # Reset repo back to sha_a
            subprocess.run(["git", "reset", "--hard", self.sha_a], cwd=self.repo_a, check=True, capture_output=True)

            # Tamper test 2: re-registering alpha gives a new project_uid -> approve MUST fail!
            self.server.project_registry.remove("alpha")
            self.server.project_registry.register(project_id="alpha", repo_path=self.repo_a, label="Alpha New")
            code, err_uid, _ = self._req(
                "POST",
                f"/api/v1/drafts/{draft_id}/approve",
                {"node_id": self.node_id, "base_commit": self.sha_a, "plan_sha256": pc["plan_sha256"], "run_id": "bad-uid"},
            )
            self.assertEqual(code, 409, err_uid)
            self.assertEqual(err_uid["error"], "climb_project_uid_mismatch")

            # Fresh draft under the new registration succeeds
            new_proj_a = self.server.project_registry.get("alpha")
            assert new_proj_a is not None
            code, th2, _ = self._req("POST", "/api/v1/chat/threads", {"project_id": "alpha"})
            tid2 = th2["thread"]["thread_id"]
            _, asst_ok2 = self._post_turn_and_wait(tid2, "Optimize routing accuracy to 98% in 20 minutes")
            pc2 = asst_ok2["plan_card"]
            code, app_res, _ = self._req(
                "POST",
                f"/api/v1/drafts/{pc2['draft_id']}/approve",
                {"node_id": self.node_id, "base_commit": self.sha_a, "plan_sha256": pc2["plan_sha256"], "run_id": "alpha-climb-2"},
            )
            self.assertEqual(code, 201, app_res)
            run_key = app_res["run_key"]
            st_dir = ui.resolve_run_dir(self.runs_root, run_key)
            snaps[str(st_dir.resolve())] = _sample_climb_snapshot(seq=5, status="running", direction="max")

            # GET /api/v1/runs/<key> includes climb AND GET /api/v1/runs/<key>/climb returns contract shape
            code, detail, _ = self._req("GET", f"/api/v1/runs/{run_key}")
            self.assertEqual(code, 200)
            self.assertEqual(detail["climb"]["seq"], 5)

            code, climb_res, _ = self._req("GET", f"/api/v1/runs/{run_key}/climb")
            self.assertEqual(code, 200)
            self.assertEqual(climb_res["node_id"], self.node_id)
            self.assertEqual(climb_res["run_key"], run_key)
            self.assertEqual(climb_res["climb"]["seq"], 5)

            # SSE includes `event: climb` with `{run_key, climb}`
            code, _, sse_raw = self._req("GET", f"/api/v1/runs/{run_key}/events?once=1")
            self.assertEqual(code, 200)
            sse_text = sse_raw.decode("utf-8")
            self.assertIn("event: climb\n", sse_text)
            m_climb = re.search(r"event: climb\ndata: (.+)\n", sse_text)
            self.assertIsNotNone(m_climb)
            sse_climb = json.loads(m_climb.group(1))
            self.assertEqual(sse_climb["run_key"], run_key)
            self.assertEqual(sse_climb["climb"]["seq"], 5)

            # Permissions: read-only device can GET climb, CANNOT POST control (403)
            _, ro_tok = self._pair_device(["read"], label="ReadOnly")
            code, _, _ = self._req("GET", f"/api/v1/runs/{run_key}/climb", bearer=ro_tok, include_origin=False)
            self.assertEqual(code, 200)
            code, err_perm, _ = self._req(
                "POST",
                f"/api/v1/runs/{run_key}/actions/climb",
                {"action": "pause", "seq": 5},
                bearer=ro_tok,
                include_origin=False,
            )
            self.assertEqual(code, 403, err_perm)

            # Decide device: stale_climb returns 409 and does NOT call launch_detached_run
            dev_id, dec_tok = self._pair_device(["read", "decide"], label="OwnerPhone")
            with mock.patch.object(ui, "launch_detached_run", return_value=(202, {"ok": True})) as launch_mock:
                code, stale_res, _ = self._req(
                    "POST",
                    f"/api/v1/runs/{run_key}/actions/climb",
                    {"action": "resume", "seq": 1},
                    bearer=dec_tok,
                    include_origin=False,
                )
                self.assertEqual(code, 409, stale_res)
                self.assertEqual(stale_res["error"], "stale_climb")
                launch_mock.assert_not_called()

                # Non-resume control (pause, finish, keep, discard, cancel) -> 200 {ok:true}, NO launch_detached_run!
                code, pause_res, _ = self._req(
                    "POST",
                    f"/api/v1/runs/{run_key}/actions/climb",
                    {"action": "pause", "seq": 5},
                    bearer=dec_tok,
                    include_origin=False,
                )
                self.assertEqual(code, 200, pause_res)
                self.assertTrue(pause_res["ok"])
                launch_mock.assert_not_called()

                # Resume -> calls hc.control(..., 'resume', seq) AND launch_detached_run(force_resume=True)!
                code, res_res, _ = self._req(
                    "POST",
                    f"/api/v1/runs/{run_key}/actions/climb",
                    {"action": "resume", "seq": 6},
                    bearer=dec_tok,
                    include_origin=False,
                )
                self.assertEqual(code, 200, res_res)
                self.assertTrue(res_res["ok"])
                launch_mock.assert_called_once()
                self.assertTrue(launch_mock.call_args.kwargs.get("force_resume"))

            # Revoked device gets 401 on GET and POST
            self.server.device_store.revoke_device(dev_id)
            code, _, _ = self._req("GET", f"/api/v1/runs/{run_key}/climb", bearer=dec_tok, include_origin=False)
            self.assertEqual(code, 401)
            code, _, _ = self._req(
                "POST",
                f"/api/v1/runs/{run_key}/actions/climb",
                {"action": "pause", "seq": 7},
                bearer=dec_tok,
                include_origin=False,
            )
            self.assertEqual(code, 401)

            # Registration removed AFTER approval -> controls AND /actions/resume MUST fail with 409!
            self.server.project_registry.remove("alpha")
            code, unreg_ctrl, _ = self._req(
                "POST", f"/api/v1/runs/{run_key}/actions/climb", {"action": "pause", "seq": 7}
            )
            self.assertEqual(code, 409, unreg_ctrl)
            self.assertEqual(unreg_ctrl["error"], "climb_project_unregistered")

            code, unreg_res, _ = self._req("POST", f"/api/v1/runs/{run_key}/actions/resume", {})
            self.assertEqual(code, 409, unreg_res)
            self.assertEqual(unreg_res["error"], "climb_project_unregistered")

    def test_ordinary_run_has_no_climb_and_returns_404_on_climb_endpoint(self) -> None:
        # Ordinary v0.6 plan works identically even when nestra_climb is absent.
        plan = ncc.build_calibration_plan(goal="ordinary run", polish=False)
        plan_file = self.repo_b / ".nestra" / "plan.json"
        plan_file.parent.mkdir(parents=True, exist_ok=True)
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        app = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo_b), run_id="ordinary-1")
        rk = app["run_key"]

        code, detail, _ = self._req("GET", f"/api/v1/runs/{rk}")
        self.assertEqual(code, 200)
        self.assertNotIn("climb", detail)

        code, err, _ = self._req("GET", f"/api/v1/runs/{rk}/climb")
        self.assertEqual(code, 404)
        self.assertEqual(err["error"], "climb_not_found")

        code, err_act, _ = self._req("POST", f"/api/v1/runs/{rk}/actions/climb", {"action": "pause", "seq": 0})
        self.assertEqual(code, 404)
        self.assertEqual(err_act["error"], "not_a_climb_run")

    def test_general_chat_sole_project_and_refinement_and_approved_immutability(self) -> None:
        snaps: dict[str, dict[str, Any] | None] = {}
        mock_hc, calls = _build_mock_climb_module(snapshots_by_dir=snaps)
        with _chat_fixture(mock_hc):
            # Remove beta so alpha is sole registered project -> General chat routes directly!
            self.server.project_registry.remove("beta")
            code, th_res, _ = self._req("POST", "/api/v1/chat/threads", {"title": "General Sole"})
            self.assertEqual(code, 201)
            tid = th_res["thread"]["thread_id"]

            _, asst1 = self._post_turn_and_wait(tid, "Zoptymalizuj ten projekt przez 30 minut, maks 8 prób")
            pc1 = asst1.get("plan_card")
            self.assertIsNotNone(pc1)
            self.assertEqual(pc1["project_id"], "alpha")
            self.assertIsNone(calls["make_plan"][-1]["profile"])

            # Re-add beta (now 2 projects) and refine the unapproved climb card in General chat -> stays pinned to alpha!
            self.server.project_registry.register(project_id="beta", repo_path=self.repo_b, label="Beta")
            _, asst2 = self._post_turn_and_wait(tid, "Zmień limit na 5 prób i 10 minut")
            pc2 = asst2.get("plan_card")
            self.assertIsNotNone(pc2)
            self.assertEqual(pc2["project_id"], "alpha")
            self.assertEqual(pc2["climb"]["max_trials"], 5)
            self.assertEqual(pc2["climb"]["wall_s"], 600)

            # Approve pc2 -> subsequent "Daj im tylko 15 minut" must NOT refine an approved card!
            code, app_res, _ = self._req(
                "POST",
                f"/api/v1/drafts/{pc2['draft_id']}/approve",
                {"node_id": self.node_id, "base_commit": self.sha_a, "plan_sha256": pc2["plan_sha256"], "run_id": "sole-1"},
            )
            self.assertEqual(code, 201, app_res)
            with mock.patch.object(
                self.server.chat_store.llm_adapter,
                "chat_with_tools",
                return_value=({"reply": "Plan jest już zatwierdzony."}, "llm"),
            ):
                _, asst3 = self._post_turn_and_wait(tid, "Daj im tylko 15 minut")
            self.assertIsNone(asst3.get("plan_card"))

    def test_polish_calibration_text_opt_in_and_security_guards(self) -> None:
        snaps: dict[str, dict[str, Any] | None] = {}
        mock_hc, _ = _build_mock_climb_module(
            calibration_required_profiles={"latency"},
            snapshots_by_dir=snaps,
        )
        with _chat_fixture(mock_hc):
            # Polish calibration opt-in via plain text "Przygotuj pomiar"
            code, th_res, _ = self._req("POST", "/api/v1/chat/threads", {"project_id": "alpha"})
            self.assertEqual(code, 201)
            tid = th_res["thread"]["thread_id"]
            _, asst_offer = self._post_turn_and_wait(tid, "Przyspiesz otwieranie listy do 500 ms. Masz 30 minut.")
            self.assertIsNone(asst_offer.get("plan_card"))
            self.assertEqual(asst_offer["suggested_actions"][0]["label"], "Przygotuj pomiar")

            _, asst_cal = self._post_turn_and_wait(tid, "Przygotuj pomiar")
            self.assertIsNotNone(asst_cal.get("plan_card"))
            self.assertEqual(asst_cal["plan_card"]["execution_gate"], "ready")
            self.assertNotIn("climb", asst_cal["plan_card"])

            # Create valid routing climb run to test CSRF, input validation, and remote path redaction
            _, asst_r = self._post_turn_and_wait(tid, "Zoptymalizuj dokładność routingu do 98% w 20 minut")
            pc = asst_r["plan_card"]
            code, app_res, _ = self._req(
                "POST",
                f"/api/v1/drafts/{pc['draft_id']}/approve",
                {"node_id": self.node_id, "base_commit": self.sha_a, "plan_sha256": pc["plan_sha256"], "run_id": "sec-1"},
            )
            self.assertEqual(code, 201, app_res)
            rk = app_res["run_key"]
            st_dir = ui.resolve_run_dir(self.runs_root, rk)
            snap = _sample_climb_snapshot(seq=3, status="running", direction="max")
            snap["worktree_path"] = "/Users/secret/host/path"
            snaps[str(st_dir.resolve())] = snap

            # Remote GET redacts host paths
            _, ro_tok = self._pair_device(["read"], label="RemoteRead")
            code, remote_climb, _ = self._req("GET", f"/api/v1/runs/{rk}/climb", bearer=ro_tok, include_origin=False)
            self.assertEqual(code, 200)
            self.assertNotIn("worktree_path", remote_climb["climb"])

            # Loopback POST without CSRF -> 403
            code, csrf_err, _ = self._req(
                "POST", f"/api/v1/runs/{rk}/actions/climb", {"action": "pause", "seq": 3}, include_csrf=False
            )
            self.assertEqual(code, 403, csrf_err)

            # Invalid action and invalid seq (bool / negative) -> 400
            for bad_body in (
                {"action": "merge", "seq": 3},
                {"action": "pause", "seq": True},
                {"action": "pause", "seq": -1},
                {"action": "pause", "seq": "3"},
            ):
                code, bad_res, _ = self._req("POST", f"/api/v1/runs/{rk}/actions/climb", bad_body)
                self.assertEqual(code, 400, f"Expected 400 for {bad_body}, got {code}: {bad_res}")

            # Node mismatch validation in _validate_climb_identity
            tampered_plan = copy.deepcopy(self.server.chat_store.get_draft(pc["draft_id"])["plan"])
            tampered_plan["climb"]["node_id"] = "other-node-id"
            with self.assertRaises(ui.ClimbValidationError) as ctx_err:
                ui._validate_climb_identity(self.server, tampered_plan)
            self.assertEqual(ctx_err.exception.code, "climb_node_mismatch")


class TestMissionControlClimbJS(unittest.TestCase):
    def test_embedded_js_syntax_and_climb_chart_runtime(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")
        m = re.search(r"<script>([\s\S]*?)</script>", ui.HTML_TEMPLATE)
        self.assertIsNotNone(m)
        assert m is not None
        script_src = (
            m.group(1)
            .replace("__CSRF_TOKEN_JSON__", '"csrf-test"')
            .replace("__IS_REMOTE_GATEWAY_JSON__", "false")
            .replace("__NODE_ID_JSON__", '"node-test"')
        )

        # 1. Strict syntax check with `node --check`
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
            tf.write(script_src)
            js_path = tf.name
        try:
            chk = subprocess.run([node_bin, "--check", js_path], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, msg=f"JS syntax error: {chk.stderr}")
        finally:
            os.unlink(js_path)

        # 2. Runtime execution of buildClimbSvg, climbControlActionsFor, fmtClimbMetric, and renderClimbSection
        min_snap = _sample_climb_snapshot(seq=5, status="running", direction="min")
        max_snap = _sample_climb_snapshot(seq=9, status="completed", direction="max")
        zero_snap = copy.deepcopy(min_snap)
        zero_snap["trials"] = []
        zero_snap["agents"] = [
            {"author": "astra", "attempts": 0, "valid": 0, "kept": 0, "infra": 0, "gain": 0, "median_gain": 0, "elapsed_s": 0}
        ]
        harness = f"""
const vm = require('vm');
const noop = () => {{}};
const makeEl = () => ({{
  hidden: true, innerHTML: '', textContent: '', value: '', checked: false, dataset: {{}},
  style: {{}}, children: [], rendered: '',
  querySelector: () => makeEl(),
  querySelectorAll: () => [],
  replaceChildren: noop, addEventListener: noop, setAttribute: noop, removeAttribute: noop,
  showModal: noop, close: noop, focus: noop, append: noop, appendChild: noop, remove: noop,
}});
const els = new Map();
const getEl = id => {{ if (!els.has(id)) els.set(id, makeEl()); return els.get(id); }};
const climbBox = makeEl();
const rootEl = makeEl();
rootEl.querySelector = sel => sel === '.climb-panel' ? climbBox : makeEl();
els.set('detail-root', rootEl);
const ctx = {{
  console, Math, Number, String, Array, Object, Set, Map, JSON, Date, RegExp, Error, URL, URLSearchParams,
  encodeURIComponent, decodeURIComponent, setTimeout: () => 0, clearTimeout: noop, setInterval: () => 0, clearInterval: noop,
  location: {{ origin: 'http://127.0.0.1:8765', protocol: 'http:', hostname: '127.0.0.1' }},
  navigator: {{}}, localStorage: {{ getItem: () => '', setItem: noop, removeItem: noop }},
  fetch: () => Promise.resolve({{ ok: true, status: 200, json: () => Promise.resolve({{ runs: [] }}), text: () => Promise.resolve('') }}),
  document: {{ getElementById: getEl, createElement: () => makeEl(), querySelectorAll: () => [] }},
  window: {{ confirm: () => true, prompt: () => '', open: noop }},
  __climbBox: climbBox,
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(script_src)}, ctx);

vm.runInContext(`
const minSnap = {json.dumps(min_snap)};
const maxSnap = {json.dumps(max_snap)};
const zeroSnap = {json.dumps(zero_snap)};
const perf = {{scenario:'app_chat', source:'host_sandbox', p50_ms:4, p95_ms:7, samples:20, phases_ms:{{host:3}}}};
const billing = {{ ...minSnap, efficiency: {{policy:"compact", calls:3, reported:2, known_tokens:330,
    tokens:null, points:[{{trial:1,author:"neon",outcome:"kept",score:20,tokens:330}},
    {{trial:2,author:"astra",outcome:"infra",score:null,tokens:null}}],
    by_role:[{{author:"neon",role:"review",calls:1,reported:1,tokens:330}}]}} }};
const costs = renderClimbEfficiency(billing, {{trial:2}});
if (!costs.includes("Total unknown") || !costs.includes("No score") || !costs.includes("review")
    || !costs.includes('data-climb-trial="1"') || costs.includes("NaN") || renderClimbEfficiency(minSnap,null)) throw Error(costs);
// The global SVG stroke must not outline invisible hit targets or unselected points.
if (costs.includes('r="10"')) throw Error("missing measurement drew a selection");
billing.efficiency.points.push({{trial:3,author:"astra",outcome:"kept",score:25,tokens:120}});
const scatter = renderClimbEfficiency(billing, {{trial:1}});
if (scatter.split('class="climb-hit"').length !== 3 || scatter.split('r="10" stroke="currentColor"').length !== 2
    || scatter.split('stroke="none"').length !== 3 || !scatter.includes('translate(324,132)')
    || !scatter.includes('x="324" y="158"')) throw Error(scatter);
const perfSnap = {{app_performance:perf, objective:{{target:25}}}};
const bars = renderAppPerformance(perfSnap, null);
if (!bars.includes("Mac sandbox") || !bars.includes("p95") || !bars.includes("No data")) throw Error(bars);
if (!renderAppPerformance(perfSnap, {{trial:1}}).includes("no measurements")) throw Error("missing trial");

// Test SVG rendering for min (with null missing score!) and max directions + time axis
const svgMin = buildClimbSvg(minSnap, {{ selectedTrial: 3, focusAuthor: '', xAxis: 'trial' }});
if (!svgMin.includes('<svg class="climb-chart"') || !svgMin.includes('No score') || !svgMin.includes('data-climb-trial="4"')) {{
  throw new Error('min SVG missing expected elements');
}}
const svgTime = buildClimbSvg(maxSnap, {{ selectedTrial: 2, focusAuthor: 'neon', xAxis: 'time' }});
if (!svgTime.includes('opacity="0.22"') || !svgTime.includes('stroke-dasharray="5 4"')) {{
  throw new Error('max time-axis SVG missing author highlight or target line');
}}

// Test renderClimbSection + agent stats + confirmation bar + zero-denominator safety
currentDetail = {{ run_key: 'rk', climb: minSnap }};
climbUiState.pendingAction = {{ action: 'pause', seq: 5 }};
renderClimbSection();
if (__climbBox.hidden) throw new Error('climb panel remained hidden');
if (!__climbBox.innerHTML.includes('data-climb-confirm="pause"') || !__climbBox.innerHTML.includes('Agent contributions')) {{
  throw new Error('climb panel missing confirmation bar or agent stats');
}}

// Test completed actions (keep / discard)
const doneActs = climbControlActionsFor(maxSnap).map(a => a.action);
if (doneActs.join(',') !== 'keep,discard') throw new Error('unexpected completed actions: ' + doneActs);

for (const state of [{{status:'ready'}}, {{status:'blocked'}}, {{status:'interrupted',reason:'cancelled'}},
  {{status:'completed',verified:false}}, {{...maxSnap,decision:'keep'}}, {{...minSnap,pending:'pause'}}]) {{
  if (climbControlActionsFor(state).length) throw new Error('ineligible climb controls');
}}
for (const state of [{{status:'interrupted',reason:'paused'}}, {{status:'in_progress',verifying:true}}]) {{
  if (climbControlActionsFor(state).some(a => a.action === 'finish')) throw new Error('duplicate finish');
}}
// Percent-point gains and elapsed time must agree with the native chart.
currentDetail = {{ run_key: 'rk', climb: {{ ...maxSnap, verified: false, holdout: null }} }};
renderClimbSection();
if (!__climbBox.innerHTML.includes('+8.5 pp') || __climbBox.innerHTML.includes('target confirmed')) {{
  throw new Error('inaccurate gain or target verdict');
}}
window.innerWidth = 390;
const small = buildClimbSvg({{ ...maxSnap, trials: maxSnap.trials.map(t => ({{...t, elapsed_s: 0.15}})) }},
  {{ xAxis: 'time', focusAuthor: '' }});
if (!small.includes('0.3 s') || !small.includes('0 0 350 226')) throw new Error('mobile time axis');
// Test zero-denominator safety (no NaN)
currentDetail = {{ run_key: 'rk', climb: zeroSnap }};
renderClimbSection();
if (__climbBox.innerHTML.includes('NaN') || !__climbBox.innerHTML.includes('No data')) {{
  throw new Error('zero-denominator produced NaN or missed No data');
}}
console.log('JS_CLIMB_OK');
`, ctx);
"""
        run_res = subprocess.run([node_bin, "-e", harness], capture_output=True, text=True)
        self.assertEqual(run_res.returncode, 0, msg=f"JS runtime error: {run_res.stderr}\n{run_res.stdout}")
        self.assertIn("JS_CLIMB_OK", run_res.stdout)


if __name__ == "__main__":
    unittest.main()
