"""Public HTTP API and runner integration with synthetic proposals and measurements."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import test_nestra_climb as fixtures
from test_nestra_v021_agentic_mobile import _http_json, _wait_turn, ui, nc


class RoundTrip(unittest.TestCase):
    def setUp(self):
        self.fixture = fx = fixtures.ClimbTests()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        self.runs = fx.root / "runs"
        self.srv, _ = ui.start_ui_server(runs_root=self.runs, auth_dir=fx.root / "auth",
                                         host="127.0.0.1", port=0)
        self.addCleanup(self.srv.server_close)
        self.srv.chat_store.llm_adapter = nc.HostLLMAdapter(runner=lambda *args: "Unexpected fallback")
        self.project = self.srv.project_registry.register(project_id="garden", repo_path=fx.repo, label="Garden")
        self.owner = self.pair(["read", "code_read", "chat", "decide"])
        self.origin = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.04}, daemon=True).start()
        self.addCleanup(self.srv.shutdown)

    def pair(self, scopes):
        store = self.srv.device_store
        challenge = store.create_pairing_challenge(scopes=scopes, label="QA")
        _, pair = store.redeem_pairing_challenge(code=challenge["code"], device_label="QA")
        return pair

    def request(self, path, payload=None, expected=200, device=None):
        code, body = _http_json(self.origin, "POST" if payload is not None else "GET",
                                "/api/v1/" + path, token=(device or self.owner)["token"], payload=payload)
        self.assertEqual(code, expected, (path, body))
        return body

    def test_owner_climb(self):
        self.assertIn("hill_climb", self.request("node")["capabilities"])
        tid = self.request("chat/threads", {"project_id": "garden"}, 201)["thread"]["thread_id"]

        def say(message, i):
            base = f"chat/threads/{tid}"
            turn = self.request(base + "/turns", {"message": message, "client_turn_id": f"climb-test-{i}"}, 202)
            terminal = _wait_turn(self.origin, self.owner["token"], tid, turn["turn"]["turn_id"])
            self.assertEqual(terminal["turn"]["status"], "completed", terminal)
            return self.request(base + "/messages")["messages"][-1]

        answer = say("Optymalizuj routing czatu do 40% przez 30 minut, zwięzły kontekst", 1)
        card = answer["plan_card"]
        self.assertEqual(card["climb"]["target"], 40)
        self.assertEqual(card["climb"]["authors"], ["astra"])
        self.fixture.worker = self.fixture.fixture_worker(["astra"])
        self.assertEqual(card["climb"]["context_policy"], "compact")
        self.assertEqual(card["project_id"], "garden")
        self.assertFalse(card["approved"])
        self.assertEqual(card["execution_gate"], "ready")
        self.assertFalse(list(self.runs.rglob("approval.json")))
        path = f"drafts/{card['draft_id']}"
        draft = self.request(path)
        self.assertEqual(card["climb"]["objective_sha256"], draft["climb"]["objective_sha256"])
        approve = {k: draft[k] for k in ("node_id", "base_commit", "plan_sha256")}
        approve["run_id"] = "demo"
        key = self.request(path + "/approve", approve, 201)["run_key"]
        self.fixture.state = ui.resolve_run_dir(self.runs, key)
        self.assertEqual(self.request(f"runs/{key}/climb")["climb"]["status"], "READY")
        rc, result = self.fixture.execute()
        self.assertEqual(rc, 0, result)
        view = self.request(f"runs/{key}/climb")["climb"]
        self.assertTrue(view["verified"])
        self.assertEqual(view["best"], 40)
        self.assertEqual({t["author"] for t in view["trials"]}, {"astra"})
        self.assertEqual(view["final_reviewer"], "neon")
        self.assertEqual(view["trials"], result["climb"]["trials"])
        self.assertEqual(view["efficiency"]["policy"], "compact")
        self.assertEqual(view["efficiency"]["calls"], len(view["calls"]))
        self.assertIsNone(view["efficiency"]["tokens"])
        self.assertEqual(self.request(f"runs/{key}")["climb"], view)
        self.assertNotIn(str(self.fixture.root), json.dumps(view))
        self.assertEqual(say("Jak idzie optymalizacja?", 2)["climb_control"]["run_key"], key)
        self.assertTrue(self.request(f"runs/{key}/actions/climb", dict(action="keep", seq=view["seq"]))["ok"])
        self.request(f"runs/{key}/actions/climb", dict(action="discard", seq=view["seq"]), 409)
        self.assertEqual(self.request(f"runs/{key}/climb")["climb"]["decision"], "keep")

    def test_cli_plan_can_start_and_record_owner_decision_via_registered_host(self):
        fx = self.fixture
        file = fx.root / "plan.json"
        fx.state = self.runs / "garden" / "demo"
        with patch.dict(os.environ, NESTRA_AUTH_DIR=str(fx.root / "auth")), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fixtures.nr.main(["climb-plan", "--repo", str(fx.repo), "--profile", "routing",
                                               "--goal", "Improve accuracy", "--out", str(file)]), 0)
            spec = json.loads(file.read_text())["climb"]
            self.assertEqual(spec["node_id"], self.srv.node_id)
            self.assertEqual(spec["authors"], ["astra"])
            fx.worker = fx.fixture_worker(["astra"])
            self.assertEqual(spec["project_uid"], self.project["project_uid"])
            self.assertEqual(spec["project_id"], "garden")
            self.assertEqual(fixtures.nr.main(["approve", "--repo", str(fx.repo), "--plan", str(file),
                                               "--run-id", "demo", "--state-dir", str(fx.state)]), 0)
        key = ui._run_key_for(self.runs, fx.state)
        with patch.object(ui, "launch_detached_run", return_value=(202, {"ok": True})) as launch:
            self.request(f"runs/{key}/actions/start", {}, 202)
            launch.assert_called_once()
        self.assertEqual(fx.execute()[0], 0)
        view = self.request(f"runs/{key}/climb")["climb"]
        self.request(f"runs/{key}/actions/climb", dict(action="keep", seq=view["seq"]))
        self.assertEqual(fixtures.hc.snapshot(fx.state)["decision"], "keep")
        self.srv.project_registry.remove("garden")
        self.request(f"runs/{key}/actions/start", {}, 409)
        approval = json.loads((fx.state / "approval.json").read_text())
        with self.assertRaisesRegex(ValueError, "owner_changed"):
            fixtures.hc.check_owner(approval["climb_owner"], fx.repo, spec)

    @unittest.skipUnless(sys.platform == "darwin", "Requires the macOS Swift toolchain")
    def test_swift_decodes_every_durable_snapshot_from_approval_to_decision(self):
        fx = self.fixture
        fx.approve()
        code, result = fx.execute()
        self.assertEqual(code, 0, result)
        fixtures.hc.control(fx.state, "keep", result["climb"]["seq"])
        entries, _ = fixtures.nr._read_journal(fx.state / "journal.jsonl")
        frames = [fixtures.hc._fold(fx.approval, entries[:i])[0] for i in range(1, len(entries) + 1)]
        source = (Path(__file__).resolve().parents[1] / "apps/NestraMobile/Packages/NestraCore"
                  / "Sources/NestraCore/HillClimbModels.swift")
        main = fx.root / "main.swift"
        main.write_text("""
import Foundation
let data = FileHandle.standardInput.readDataToEndOfFile()
let frames = try JSONDecoder().decode([ClimbSnapshot].self, from: data)
precondition(frames.first?.normalizedStatus == "READY")
precondition(frames.last?.isDecisionRecorded == true)
precondition(frames.contains(where: { $0.holdoutTargetConfirmed }))
precondition(frames.contains(where: { $0.activeAuthor != nil }))
for (index, snapshot) in frames.enumerated() {
    precondition(snapshot.seq == index + 1)
    if let gain = snapshot.totalGain {
        precondition(abs(snapshot.agentGainSum - gain) < 0.00001)
    }
    precondition(snapshot.agents.allSatisfy { $0.interrupted == 0 })
}
""", encoding="utf-8")
        probe = fx.root / "check-frames"
        subprocess.run(["swiftc", source, main, "-o", probe], check=True, timeout=90)
        subprocess.run([probe], input=json.dumps(frames), text=True, check=True, timeout=10, cwd=fx.root)

    def approve_registered(self):
        fx = self.fixture
        plan = fixtures.hc.make_plan(fx.repo, "garden", self.project["project_uid"],
                                     self.srv.node_id, "Improve accuracy", profile="routing")
        path = fx.repo / ".nestra" / "plan.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(plan))
        payload = dict(project_id="garden", run_id="demo", plan_sha256=fixtures.nr._canonical_hash(plan))
        self.request("approve", payload, 403, self.pair(["read", "decide"]))
        self.assertFalse(list(self.runs.rglob("approval.json")))
        key = self.request("approve", payload, 201)["run_key"]
        fx.state = ui.resolve_run_dir(self.runs, key)
        approval = json.loads((fx.state / "approval.json").read_text())
        self.assertEqual(approval["climb_owner"]["device_id"], self.owner["device_id"])
        self.assertFalse((fx.state / "mac_reviewed.json").exists())
        return key

    def test_registered_plan_approval_binds_device_and_revocation(self):
        fx = self.fixture
        key = self.approve_registered()
        other = self.pair(["read", "code_read", "chat", "decide"])
        self.srv.device_store.revoke_device(self.owner["device_id"])
        with patch.object(ui, "launch_detached_run") as launch:
            for action in ("start", "run", "resume"):
                result = self.request(f"runs/{key}/actions/{action}", {}, 409, other)
                self.assertEqual(result["error"], "owner_changed")
            launch.assert_not_called()
        with patch.object(ui.subprocess, "Popen", wraps=subprocess.Popen) as spawn:
            code, result = ui.launch_detached_run(self.runs, key, force_resume=True)
            self.assertEqual((code, result["error"]), (409, "owner_changed"))
            self.assertFalse(any(str(ui.NESTRA_RUN_SCRIPT) in call.args[0]
                                 for call in spawn.call_args_list if call.args))
        self.assertEqual(fx.execute()[0], fixtures.nr.EXIT_BLOCKED)
        self.assertFalse(fx.readings)

    def test_revocation_prevents_recording_decision_from_cli_and_other_owner(self):
        fx = self.fixture
        key = self.approve_registered()
        self.assertEqual(fx.execute()[0], 0)
        view = fixtures.hc.snapshot(fx.state)
        self.assertTrue(view["verified"])
        files = [fx.state / "journal.jsonl", fx.state / "evidence" / "digest.json"]
        before = [f.read_bytes() for f in files]
        other = self.pair(["read", "code_read", "chat", "decide"])
        self.srv.device_store.revoke_device(self.owner["device_id"])
        result = self.request(f"runs/{key}/actions/climb", dict(action="keep", seq=view["seq"]), 409, other)
        self.assertEqual(result["error"], "owner_changed")
        self.srv.project_registry.remove("garden")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            rc = fixtures.nr.main(["climb-control", "--state-dir", str(fx.state),
                                   "--seq", str(view["seq"]), "discard"])
        self.assertNotEqual(rc, 0)
        self.assertIn("owner_changed", err.getvalue())
        self.assertEqual([f.read_bytes() for f in files], before)
