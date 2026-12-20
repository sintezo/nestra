"""Offline tests for Nestra 0.31 durable bounded owner-approved queue (`nestra_queue`)."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import nestra_queue as nq  # noqa: E402


class FakeClock:
    def __init__(self, start: float = 1_766_000_000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def tick(self, delta: float) -> float:
        self.now += float(delta)
        return self.now


class MockPipelineService:
    """In-memory mock implementation of ``nestra_pipeline`` (snapshot + advance)."""

    def __init__(self, clock: FakeClock | None = None) -> None:
        self.clock = clock or FakeClock()
        self.states: dict[str, dict[str, Any]] = {}
        self.step_scripts: dict[str, list[Any]] = {}
        self.advance_calls: list[tuple[str, float | None]] = []
        self.snapshot_calls: list[str] = []
        self.call_extras_in_snapshot: bool = False

    def create_pipeline(
        self,
        root: Path,
        pipeline_id: str,
        *,
        goal: str = "Deliver verified change",
        status: str = "ready",
        verified: bool = False,
        phase: str = "build",
        calls: int = 0,
        reported: int = 0,
        tokens: int | None = None,
        elapsed_s: float = 0.0,
        wall_s: float | None = 600.0,
        steps: list[Any] | None = None,
        extra_approval: dict[str, Any] | None = None,
        candidate_head: str | None = None,
    ) -> Path:
        st_dir = root / pipeline_id
        st_dir.mkdir(parents=True, exist_ok=True)
        approval = {
            "schema_version": "0.8",
            "pipeline_id": pipeline_id,
            "goal": goal,
            "owner": {"node_id": "mac-owner-1"},
        }
        if candidate_head is not None:
            approval["candidate_head"] = candidate_head
        if extra_approval:
            approval.update(extra_approval)
        (st_dir / "pipeline.json").write_text(
            json.dumps(approval, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        (st_dir / "pipeline.jsonl").write_text(
            json.dumps({"seq": 1, "event": "APPROVED", "pipeline_id": pipeline_id}) + "\n",
            encoding="utf-8",
        )
        resolved = str(st_dir.resolve())
        snap: dict[str, Any] = {
            "pipeline_id": pipeline_id,
            "goal": goal,
            "phase": phase,
            "status": status,
            "verified": verified,
            "next_action": "advance" if status in ("ready", "running") else None,
            "elapsed_s": elapsed_s,
            "wall_s": wall_s,
            "calls": calls,
            "reported": reported,
            "tokens": tokens,
        }
        if candidate_head is not None:
            snap["candidate_head"] = candidate_head
        self.states[resolved] = snap
        self.step_scripts[resolved] = list(steps or [])
        return st_dir

    def set_state(self, state: Path, **updates: Any) -> None:
        resolved = str(Path(state).resolve())
        self.states[resolved].update(updates)

    def snapshot(self, state: Path) -> dict[str, Any]:
        resolved = str(Path(state).resolve())
        self.snapshot_calls.append(resolved)
        if self.call_extras_in_snapshot:
            # Verify calling nestra_queue.extras inside nestra_pipeline.snapshot never recurses!
            _ = nq.extras(Path(state))
        return dict(self.states[resolved])

    def advance(self, state: Path, *, deadline: float | None = None, queue_guard=None) -> dict[str, Any]:
        if queue_guard:
            queue_guard()
        resolved = str(Path(state).resolve())
        snap = self.states[resolved]
        self.advance_calls.append((snap["pipeline_id"], deadline))
        script = self.step_scripts.get(resolved) or []
        if script:
            action = script.pop(0)
            if callable(action):
                action(self, Path(state), snap, deadline)
            elif isinstance(action, BaseException):
                raise action
            elif isinstance(action, dict):
                dt = float(action.pop("_tick_s", 1.0))
                self.clock.tick(dt)
                snap.update(action)
        else:
            self.clock.tick(1.0)
            snap["status"] = "completed"
            snap["verified"] = True
            snap["phase"] = "done"
            snap["calls"] += 1
            snap["reported"] += 1
            snap["tokens"] = (snap["tokens"] or 0) + 1000
            snap["elapsed_s"] = round(snap["elapsed_s"] + 1.0, 3)
        return dict(snap)

    def as_module(self) -> types.ModuleType:
        mod = types.ModuleType("nestra_pipeline")
        mod.snapshot = self.snapshot  # type: ignore[attr-defined]
        mod.advance = self.advance  # type: ignore[attr-defined]
        return mod


def _tree_fingerprint(root: Path) -> dict[str, tuple[int, int]]:
    """Capture exact file set, sizes, and mtime_ns under ``root`` to assert zero side effects."""
    out: dict[str, tuple[int, int]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            p = Path(dirpath) / name
            st = os.lstat(p)
            out[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns)
    return out


class TestNestraQueueCore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.clock = FakeClock()
        self.svc = MockPipelineService(self.clock)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_lazy_import_of_nestra_pipeline(self) -> None:
        """Module loads cleanly without nestra_pipeline and uses sys.modules['nestra_pipeline'] lazily."""
        old = sys.modules.pop("nestra_pipeline", None)
        try:
            self.assertNotIn("nestra_pipeline", sys.modules)
            # Pure read-only extras on missing dir works without nestra_pipeline
            self.assertEqual(nq.extras(self.root / "nonexistent"), {})
            self.assertNotIn("nestra_pipeline", sys.modules)

            # Inject mock module into sys.modules and verify approve/run use it lazily
            sys.modules["nestra_pipeline"] = self.svc.as_module()
            p1 = self.svc.create_pipeline(self.root, "pipe-lazy")
            qdir = self.root / "q-lazy"
            snap = nq.approve_queue(qdir, [p1], clock=self.clock)
            self.assertEqual(snap["status"], "ready")
            done = nq.run_queue(qdir, clock=self.clock)
            self.assertEqual(done["status"], "completed")
            self.assertEqual(self.svc.advance_calls[0][0], "pipe-lazy")
        finally:
            if old is not None:
                sys.modules["nestra_pipeline"] = old
            else:
                sys.modules.pop("nestra_pipeline", None)

    def test_approval_validation_hashes_cycles_and_tamper_detection(self) -> None:
        p1 = self.svc.create_pipeline(self.root, "p1")
        p2 = self.svc.create_pipeline(self.root, "p2")

        # Reject cycle at approval without creating queue_dir
        q_cycle = self.root / "q-cycle"
        with self.assertRaisesRegex(nq.QueueError, "dependency_cycle"):
            nq.approve_queue(
                q_cycle,
                [
                    {"state_dir": p1, "depends_on": ["p2"]},
                    {"state_dir": p2, "depends_on": ["p1"]},
                ],
                pipeline_mod=self.svc,
            )
        self.assertFalse(q_cycle.exists())

        # Reject missing pipeline.jsonl
        bad_dir = self.root / "bad-pipe"
        bad_dir.mkdir()
        (bad_dir / "pipeline.json").write_text('{"pipeline_id":"bad"}\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "missing_file:.*pipeline.jsonl"):
            nq.approve_queue(self.root / "q-bad", [bad_dir], pipeline_mod=self.svc)

        # Approve valid queue and tamper p1's pipeline.json -> p1 blocked, p2 still completes!
        qdir = self.root / "q-tamper"
        nq.approve_queue(qdir, [p1, p2], clock=self.clock, pipeline_mod=self.svc)
        (p1 / "pipeline.json").write_text('{"pipeline_id":"p1","tampered":true}\n', encoding="utf-8")

        res = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(res["status"], "blocked")
        by_id = {it["pipeline_id"]: it for it in res["items"]}
        self.assertEqual(by_id["p1"]["status"], "blocked")
        self.assertEqual(by_id["p1"]["reason"], "pipeline_approval_tampered")
        self.assertFalse(by_id["p1"]["hash_ok"])
        self.assertEqual(by_id["p2"]["status"], "completed")
        # p1 was NEVER passed to p.advance!
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["p2"])

        # Tampering queue.json itself raises QueueIntegrityError
        qjson = qdir / "queue.json"
        data = json.loads(qjson.read_text(encoding="utf-8"))
        data["limits"]["max_attempts_per_item"] = 999
        qjson.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(nq.QueueIntegrityError):
            nq.snapshot_queue(qdir, refresh=False)

    def test_dependency_and_priority_ordering(self) -> None:
        # Graph: a (prio 1), b (prio 10, depends on a), c (prio 5, independent), d (prio 5, independent)
        # Expected execution order: c (highest ready prio 5, order_index 2), d (prio 5, order_index 3),
        # a (prio 1), then b (prio 10 unlocked after a completes)!
        pa = self.svc.create_pipeline(self.root, "a")
        pb = self.svc.create_pipeline(self.root, "b")
        pc = self.svc.create_pipeline(self.root, "c")
        pd = self.svc.create_pipeline(self.root, "d")

        qdir = self.root / "q-dag"
        nq.approve_queue(
            qdir,
            [
                {"state_dir": pa, "priority": 1},
                {"state_dir": pb, "priority": 10, "depends_on": ["a"]},
                {"state_dir": pc, "priority": 5},
                {"state_dir": pd, "priority": 5},
            ],
            clock=self.clock,
            pipeline_mod=self.svc,
        )
        done = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(done["status"], "completed")
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["c", "d", "a", "b"])
        self.assertEqual(done["counts"]["completed"], 4)
        self.assertEqual(done["counts"]["waiting"], 0)
        self.assertEqual(done["counts"]["blocked"], 0)

    def test_progress_independent_of_blocked_and_waiting(self) -> None:
        # p_blocked fails -> dep_of_blocked becomes blocked
        # p_waiting enters waiting -> dep_of_waiting stays waiting_dependency
        # p_indep is completely independent -> MUST complete!
        p_blocked = self.svc.create_pipeline(
            self.root, "p_blocked",
            steps=[{"status": "blocked", "verified": False, "calls": 1, "reported": 1, "tokens": 500}],
        )
        p_dep_blocked = self.svc.create_pipeline(self.root, "p_dep_blocked")
        p_waiting = self.svc.create_pipeline(
            self.root, "p_waiting",
            steps=[{"status": "waiting", "verified": False, "calls": 1, "reported": 1, "tokens": 300}],
        )
        p_dep_waiting = self.svc.create_pipeline(self.root, "p_dep_waiting")
        p_indep = self.svc.create_pipeline(self.root, "p_indep")

        qdir = self.root / "q-indep"
        nq.approve_queue(
            qdir,
            [
                {"state_dir": p_blocked, "priority": 100},
                {"state_dir": p_dep_blocked, "priority": 90, "depends_on": ["p_blocked"]},
                {"state_dir": p_waiting, "priority": 80},
                {"state_dir": p_dep_waiting, "priority": 70, "depends_on": ["p_waiting"]},
                {"state_dir": p_indep, "priority": 1},
            ],
            clock=self.clock,
            pipeline_mod=self.svc,
        )

        mid = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(mid["status"], "waiting")
        by_id = {it["pipeline_id"]: it for it in mid["items"]}
        self.assertEqual(by_id["p_blocked"]["status"], "blocked")
        self.assertEqual(by_id["p_dep_blocked"]["status"], "blocked")
        self.assertIn("dependency_blocked:p_blocked", by_id["p_dep_blocked"]["reason"])
        self.assertEqual(by_id["p_waiting"]["status"], "waiting")
        self.assertEqual(by_id["p_dep_waiting"]["status"], "waiting_dependency")
        self.assertEqual(by_id["p_indep"]["status"], "completed")
        self.assertEqual(mid["counts"]["completed"], 1)
        self.assertEqual(mid["counts"]["waiting"], 2)
        self.assertEqual(mid["counts"]["blocked"], 2)

        # External CI finishes p_waiting -> next run_queue finishes p_waiting & unlocks p_dep_waiting!
        self.svc.set_state(p_waiting, status="ready")
        after = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        by_id2 = {it["pipeline_id"]: it for it in after["items"]}
        self.assertEqual(by_id2["p_waiting"]["status"], "completed")
        self.assertEqual(by_id2["p_dep_waiting"]["status"], "completed")
        self.assertEqual(after["counts"]["completed"], 3)
        self.assertEqual(after["counts"]["blocked"], 2)
        self.assertEqual(after["counts"]["waiting"], 0)
        self.assertEqual(after["status"], "blocked")

    def test_unverified_completion_blocks_dependents_zero_false_success(self) -> None:
        p1 = self.svc.create_pipeline(
            self.root, "p1",
            steps=[{"status": "completed", "verified": False, "calls": 2, "reported": 2, "tokens": 2000}],
        )
        p2 = self.svc.create_pipeline(self.root, "p2")
        qdir = self.root / "q-unverified"
        nq.approve_queue(
            qdir,
            [{"state_dir": p1}, {"state_dir": p2, "depends_on": ["p1"]}],
            clock=self.clock,
            pipeline_mod=self.svc,
        )
        res = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        by_id = {it["pipeline_id"]: it for it in res["items"]}
        self.assertEqual(by_id["p1"]["status"], "blocked")
        self.assertEqual(by_id["p1"]["reason"], "unverified_completion")
        self.assertEqual(by_id["p2"]["status"], "blocked")
        self.assertEqual(res["counts"]["completed"], 0)
        self.assertEqual(res["autonomy"]["verified_completed"], 0)
        self.assertEqual(res["autonomy"]["unverified_completed"], 1)
        self.assertEqual(res["autonomy"]["false_successes"], 0)
        # p2 was never executed because p1 was unverified!
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["p1"])

    def test_crash_recovery_preserves_attempts_wall_time_and_tolerates_torn_tail(self) -> None:
        p1 = self.svc.create_pipeline(
            self.root, "p1",
            steps=[{"status": "running", "verified": False, "calls": 1, "reported": 1, "tokens": 1000}],
        )
        p2 = self.svc.create_pipeline(self.root, "p2")
        qdir = self.root / "q-crash"
        nq.approve_queue(
            qdir,
            [p1, p2],
            max_attempts_per_item=1,
            max_wall_s=30.0,
            clock=self.clock,
            pipeline_mod=self.svc,
        )

        # Simulate a hard crash right after ITEM_ADVANCE_START + a torn trailing JSONL line!
        ledger_path = qdir / "queue.jsonl"
        start_time = self.clock()
        crash_event = {
            "seq": 2,
            "ts": "2026-12-20T10:00:00Z",
            "at": start_time,
            "event": "ITEM_ADVANCE_START",
            "pipeline_id": "p1",
            "attempt": 1,
            "deadline": start_time + 30.0,
        }
        with ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(crash_event) + "\n")
            fh.write('{"seq": 3, "event": "ITEM_ADV')  # torn tail!

        # Read-only snapshot & extras MUST NOT repair or touch any files!
        before_fp = _tree_fingerprint(qdir)
        ro_snap = nq.snapshot_queue(qdir, refresh=False, clock=self.clock)
        self.assertTrue(ro_snap["needs_recovery"])
        self.assertEqual(ro_snap["in_flight"]["pipeline_id"], "p1")
        _ = nq.extras(p1)
        self.assertEqual(before_fp, _tree_fingerprint(qdir))

        # Advance clock by 5s during downtime; run_queue recovers p1 (attempt 1 consumed -> attempts_exhausted)
        # and still completes independent p2 within remaining 25s wall budget!
        self.clock.tick(5.0)
        res = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        self.assertFalse(res["needs_recovery"])
        by_id = {it["pipeline_id"]: it for it in res["items"]}
        self.assertEqual(by_id["p1"]["attempts"], 1)
        self.assertEqual(by_id["p1"]["status"], "blocked")
        self.assertEqual(by_id["p1"]["reason"], "attempts_exhausted")
        self.assertEqual(by_id["p2"]["status"], "completed")
        # p1 was NOT given a free retry after crashing; only p2 ran!
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["p2"])
        # Effective deadline passed to p2 accounted for the 5s elapsed during crash!
        _, p2_deadline = self.svc.advance_calls[0]
        self.assertIsNotNone(p2_deadline)
        self.assertAlmostEqual(p2_deadline, start_time + 30.0, places=3)

    def test_crash_recovery_avoids_duplicate_advance_if_pipeline_already_completed(self) -> None:
        p1 = self.svc.create_pipeline(self.root, "p1")
        qdir = self.root / "q-crash-done"
        nq.approve_queue(qdir, [p1], max_attempts_per_item=2, clock=self.clock, pipeline_mod=self.svc)
        # Simulate crash AFTER p1 actually completed on disk, before queue wrote ITEM_ADVANCE_END
        self.svc.set_state(p1, status="completed", verified=True, calls=2, reported=2, tokens=1500)
        with (qdir / "queue.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "seq": 2, "ts": "2026-12-20T10:00:00Z", "at": self.clock(),
                "event": "ITEM_ADVANCE_START", "pipeline_id": "p1", "attempt": 1,
            }) + "\n")
        res = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(res["status"], "completed")
        self.assertEqual(self.svc.advance_calls, [])

    def test_deadlines_and_expiry_enforced_across_restarts(self) -> None:
        t0 = self.clock()
        p1 = self.svc.create_pipeline(self.root, "p1")
        p2 = self.svc.create_pipeline(self.root, "p2")
        qdir = self.root / "q-deadline"
        nq.approve_queue(
            qdir,
            [
                {"state_dir": p1, "deadline": t0 + 10.0, "priority": 10},
                {"state_dir": p2, "deadline": t0 + 100.0, "priority": 1},
            ],
            wall_s=50.0,  # queue deadline = t0 + 50.0
            clock=self.clock,
            pipeline_mod=self.svc,
        )
        # Jump to t0 + 15s -> p1's item deadline expired, p2 still valid with effective deadline min(t0+50, t0+100) = t0+50!
        self.clock.tick(15.0)
        res = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        by_id = {it["pipeline_id"]: it for it in res["items"]}
        self.assertEqual(by_id["p1"]["status"], "expired")
        self.assertEqual(by_id["p2"]["status"], "completed")
        self.assertEqual(len(self.svc.advance_calls), 1)
        self.assertEqual(self.svc.advance_calls[0][0], "p2")
        self.assertAlmostEqual(self.svc.advance_calls[0][1], t0 + 50.0, places=3)

        # Separate queue that expires completely before run -> zero p.advance calls!
        p3 = self.svc.create_pipeline(self.root, "p3")
        q_exp = self.root / "q-expired"
        nq.approve_queue(q_exp, [p3], wall_s=5.0, clock=self.clock, pipeline_mod=self.svc)
        self.clock.tick(10.0)
        exp_res = nq.run_queue(q_exp, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(exp_res["status"], "expired")
        self.assertEqual(len(self.svc.advance_calls), 1)  # still only p2 from earlier

    def test_cancellation_before_and_during_run(self) -> None:
        qdir = self.root / "q-cancel"

        def cancel_mid_step(svc: MockPipelineService, state: Path, snap: dict[str, Any], dl: float | None) -> None:
            nq.cancel_queue(qdir, reason="owner_stop", clock=self.clock)
            snap["status"] = "completed"
            snap["verified"] = True
            snap["calls"] = 1
            snap["reported"] = 1
            snap["tokens"] = 400

        p1 = self.svc.create_pipeline(self.root, "p1", steps=[cancel_mid_step])
        p2 = self.svc.create_pipeline(self.root, "p2")
        nq.approve_queue(qdir, [p1, p2], clock=self.clock, pipeline_mod=self.svc)

        res = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(res["status"], "cancelled")
        self.assertTrue(res["cancelled"])
        # Only p1 ran; p2 was never started after concurrent cancel_queue!
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["p1"])
        # Subsequent run_queue refuses to advance anything
        res2 = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(res2["status"], "cancelled")
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["p1"])

    def test_owner_revocation_from_pipeline_advance_stops_queue(self) -> None:
        p1 = self.svc.create_pipeline(self.root, "p1", steps=[PermissionError("owner_changed")])
        p2 = self.svc.create_pipeline(self.root, "p2")
        qdir = self.root / "q-revoke"
        nq.approve_queue(qdir, [p1, p2], clock=self.clock, pipeline_mod=self.svc)

        res = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(res["status"], "blocked")
        self.assertTrue(res["owner_revoked"])
        self.assertIn("owner_revoked", res["reason"])
        # p2 must NEVER run once owner authority is revoked!
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["p1"])
        # Re-running does not auto-restore consent
        res2 = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        self.assertTrue(res2["owner_revoked"])
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["p1"])

    def test_aggregate_true_incomplete_usage_and_strict_token_budget(self) -> None:
        # p1 complete tokens (2/2 calls, 5000 tokens); p2 incomplete (3 calls, 2 reported, tokens=None)
        p1 = self.svc.create_pipeline(
            self.root, "p1",
            steps=[{"status": "completed", "verified": True, "calls": 2, "reported": 2, "tokens": 5000, "elapsed_s": 4.0}],
        )
        p2 = self.svc.create_pipeline(
            self.root, "p2",
            steps=[{"status": "blocked", "verified": False, "calls": 3, "reported": 2, "tokens": None, "known_tokens": 1200, "elapsed_s": 6.0}],
        )
        p3 = self.svc.create_pipeline(self.root, "p3")

        qdir = self.root / "q-usage"
        nq.approve_queue(qdir, [p1, p2, p3], max_tokens=50000, clock=self.clock, pipeline_mod=self.svc)
        res = nq.run_queue(qdir, clock=self.clock, pipeline_mod=self.svc)

        # Because p2 reported incomplete telemetry while max_tokens is enforced, p3 must NOT run
        # under a falsely guaranteed token budget!
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["p1", "p2"])
        self.assertEqual(res["reason"], "incomplete_token_telemetry_for_budget")
        u = res["usage"]
        self.assertEqual(u["calls"], 5)
        self.assertEqual(u["reported"], 4)
        self.assertEqual(u["unreported_calls"], 1)
        self.assertIsNone(u["tokens"])
        self.assertFalse(u["tokens_complete"])
        self.assertEqual(u["known_tokens"], 6200)
        self.assertEqual(u["incomplete_items"], ["p2"])
        self.assertAlmostEqual(u["elapsed_s"], 10.0, places=3)

        # Without max_tokens, verify complete aggregation when all calls report tokens
        p4 = self.svc.create_pipeline(
            self.root, "p4",
            steps=[{"status": "completed", "verified": True, "calls": 2, "reported": 2, "tokens": 3000}],
        )
        p5 = self.svc.create_pipeline(
            self.root, "p5",
            steps=[{"status": "blocked", "verified": False, "calls": 1, "reported": 1, "tokens": 900}],
        )
        q_ok = self.root / "q-usage-complete"
        nq.approve_queue(q_ok, [p4, p5], clock=self.clock, pipeline_mod=self.svc)
        res_ok = nq.run_queue(q_ok, clock=self.clock, pipeline_mod=self.svc)
        # Blocked p5's tokens are included in the bill!
        self.assertTrue(res_ok["usage"]["tokens_complete"])
        self.assertEqual(res_ok["usage"]["tokens"], 3900)
        self.assertEqual(res_ok["usage"]["calls"], 3)
        self.assertEqual(res_ok["usage"]["reported"], 3)

    def test_extras_zero_side_effects_and_no_recursion_from_pipeline_snapshot(self) -> None:
        self.svc.call_extras_in_snapshot = True
        p1 = self.svc.create_pipeline(self.root, "p1")
        p2 = self.svc.create_pipeline(
            self.root, "p2",
            steps=[{"status": "blocked", "verified": False, "calls": 1, "reported": 1, "tokens": 100}],
        )
        p3 = self.svc.create_pipeline(self.root, "p3")

        # Standalone pipeline before queue approval -> empty extras, zero side effects
        fp_pre = _tree_fingerprint(p1)
        self.assertEqual(nq.extras(p1), {})
        self.assertEqual(fp_pre, _tree_fingerprint(p1))

        qdir = self.root / "q-extras"
        nq.approve_queue(qdir, [p1, p2, p3], clock=self.clock, pipeline_mod=self.svc)

        # Immediately after approval: 3 waiting, 0 blocked, 0 completed
        ex0 = nq.extras(p1)
        self.assertEqual(ex0, {"queue": {"waiting": 3, "blocked": 0, "completed": 0}})

        # Advance 1 step (p1 completes) and 1 step (p2 blocks); p3 remains waiting
        nq.advance_queue(qdir, clock=self.clock, pipeline_mod=self.svc)
        nq.advance_queue(qdir, clock=self.clock, pipeline_mod=self.svc)

        fp_q = _tree_fingerprint(qdir)
        fp_p1 = _tree_fingerprint(p1)
        ex1 = nq.extras(p1)
        self.assertEqual(ex1, {"queue": {"waiting": 1, "blocked": 1, "completed": 1}})
        # Also invoke snapshot_queue with refresh=True while svc.snapshot calls nq.extras() -> no recursion!
        snap = nq.snapshot_queue(qdir, refresh=True, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(snap["counts"]["completed"], 1)
        # Strictly zero side effects on both queue_dir and pipeline state dir!
        self.assertEqual(fp_q, _tree_fingerprint(qdir))
        self.assertEqual(fp_p1, _tree_fingerprint(p1))

    def test_cli_main_approve_status_advance_run_cancel_extras(self) -> None:
        old = sys.modules.get("nestra_pipeline")
        sys.modules["nestra_pipeline"] = self.svc.as_module()
        try:
            p1 = self.svc.create_pipeline(self.root, "cli-a")
            p2 = self.svc.create_pipeline(self.root, "cli-b")
            qdir = self.root / "q-cli"

            def run_cli(argv: list[str]) -> tuple[int, str, str]:
                out_buf, err_buf = io.StringIO(), io.StringIO()
                with redirect_stdout(out_buf), redirect_stderr(err_buf):
                    rc = nq.main(argv)
                return rc, out_buf.getvalue(), err_buf.getvalue()

            rc, out, err = run_cli([
                "approve",
                "--queue-dir", str(qdir),
                "--pipeline", str(p1),
                "--pipeline", str(p2),
                "--priority", "cli-a=1",
                "--priority", "cli-b=10",
                "--depends-on", "cli-b=cli-a",
                "--max-attempts", "3",
            ])
            self.assertEqual(rc, 0, err)
            app_json = json.loads(out)
            self.assertEqual(app_json["status"], "ready")
            self.assertEqual(app_json["next_runnable"], "cli-a")

            rc, out, err = run_cli(["status", "--queue-dir", str(qdir)])
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["counts"]["waiting"], 2)

            rc, out, err = run_cli(["advance", "--queue-dir", str(qdir)])
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["counts"]["completed"], 1)

            rc, out, err = run_cli(["extras", "--state", str(p1)])
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out), {"queue": {"waiting": 1, "blocked": 0, "completed": 1}})

            rc, out, err = run_cli(["run", "--queue-dir", str(qdir)])
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["status"], "completed")

            # Test cancel CLI on a fresh queue
            p3 = self.svc.create_pipeline(self.root, "cli-c")
            qdir2 = self.root / "q-cli-cancel"
            rc, _, err = run_cli(["approve", "--queue-dir", str(qdir2), "--pipeline", str(p3)])
            self.assertEqual(rc, 0, err)
            rc, out, err = run_cli(["cancel", "--queue-dir", str(qdir2), "--reason", "done_for_night"])
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["status"], "cancelled")
        finally:
            if old is not None:
                sys.modules["nestra_pipeline"] = old
            else:
                sys.modules.pop("nestra_pipeline", None)

    def test_poll_waiting_and_shared_call_attempt_and_item_wall_budgets(self) -> None:
        # 1. poll_waiting=False skips waiting items; poll_waiting=True probes once
        p_wait = self.svc.create_pipeline(
            self.root, "p-wait", status="waiting",
            steps=[{"status": "completed", "verified": True, "calls": 1, "reported": 1, "tokens": 200}],
        )
        q_wait = self.root / "q-wait"
        nq.approve_queue(q_wait, [p_wait], clock=self.clock, pipeline_mod=self.svc)
        r0 = nq.run_queue(q_wait, poll_waiting=False, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(r0["status"], "waiting")
        self.assertEqual(self.svc.advance_calls, [])
        r1 = nq.run_queue(q_wait, poll_waiting=True, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(r1["status"], "completed")
        self.assertEqual([pid for pid, _ in self.svc.advance_calls], ["p-wait"])

        # 2. max_item_wall_s blocks only slow item; independent item finishes
        p_slow = self.svc.create_pipeline(
            self.root, "p-slow",
            steps=[
                {"status": "running", "verified": False, "calls": 1, "reported": 1, "tokens": 500, "_tick_s": 12.0},
                {"status": "completed", "verified": True, "calls": 2, "reported": 2, "tokens": 1000, "_tick_s": 1.0},
            ],
        )
        p_fast = self.svc.create_pipeline(self.root, "p-fast")
        q_wall = self.root / "q-item-wall"
        nq.approve_queue(
            q_wall,
            [
                {"state_dir": p_slow, "priority": 10, "max_item_wall_s": 10.0},
                {"state_dir": p_fast, "priority": 1, "max_item_wall_s": 10.0},
            ],
            clock=self.clock,
            pipeline_mod=self.svc,
        )
        rw = nq.run_queue(q_wall, clock=self.clock, pipeline_mod=self.svc)
        by_id = {it["pipeline_id"]: it for it in rw["items"]}
        self.assertEqual(by_id["p-slow"]["status"], "blocked")
        self.assertEqual(by_id["p-slow"]["reason"], "item_wall_exhausted")
        self.assertEqual(by_id["p-fast"]["status"], "completed")

        # 3. max_total_attempts and max_calls stop queue cleanly
        pa = self.svc.create_pipeline(self.root, "pa")
        pb = self.svc.create_pipeline(self.root, "pb")
        q_att = self.root / "q-max-att"
        nq.approve_queue(q_att, [pa, pb], max_total_attempts=1, clock=self.clock, pipeline_mod=self.svc)
        ra = nq.run_queue(q_att, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(ra["reason"], "max_total_attempts_exhausted")
        self.assertEqual(ra["counts"]["completed"], 1)

        pc = self.svc.create_pipeline(
            self.root, "pc",
            steps=[{"status": "completed", "verified": True, "calls": 3, "reported": 3, "tokens": 900}],
        )
        pd = self.svc.create_pipeline(self.root, "pd")
        q_calls = self.root / "q-max-calls"
        nq.approve_queue(q_calls, [pc, pd], max_calls=3, clock=self.clock, pipeline_mod=self.svc)
        rc_res = nq.run_queue(q_calls, clock=self.clock, pipeline_mod=self.svc)
        self.assertEqual(rc_res["reason"], "max_calls_exhausted")
        self.assertEqual(rc_res["counts"]["completed"], 1)

    def test_symlink_rejection(self) -> None:
        p1 = self.svc.create_pipeline(self.root, "p-real")
        sym = self.root / "p-symlink"
        sym.symlink_to(p1)
        with self.assertRaisesRegex(ValueError, "symlink_forbidden"):
            nq.approve_queue(self.root / "q-sym", [sym], pipeline_mod=self.svc)
        self.assertEqual(nq.extras(sym), {})


if __name__ == "__main__":
    unittest.main()
