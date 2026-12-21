"""Owner control through an isolated loopback host, with deterministic app and model doubles."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_nestra_v021_agentic_mobile import _http_json, nc, ui, ns
import nestra_control as ctl


class ControlTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "demo"
        self.root.mkdir()
        self.src = self.root / "example.txt"
        self.src.write_text("Old text")
        self.folder = dict(path=str(self.root), device=self.root.stat().st_dev,
                           inode=self.root.stat().st_ino, access="edit")
        self.scope = dict(access="control", folder=self.folder)
        self.app = dict(pid=77, bundle="org.nestra.Fixture", name="Example")
        self.calls = []
        self.answers = []
        self.srv, _ = ui.start_ui_server(runs_root=base/"runs", auth_dir=base/"state", host="127.0.0.1", port=0)
        self.addCleanup(self.srv.server_close)
        self.store = self.srv.chat_store
        self.store.llm_adapter = nc.HostLLMAdapter(runner=self.answer)
        threading.Thread(target=self.srv.serve_forever, kwargs=dict(poll_interval=.02), daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.origin = f"http://127.0.0.1:{self.srv.server_port}"
        self.owner = {"extra_headers": {"X-Nestra-CSRF": self.srv.csrf_token}}
        devices = self.srv.device_store
        pair = devices.create_pairing_challenge(scopes=["read","chat","code_read","decide"], label="mobile")
        self.phone = {"token": devices.redeem_pairing_challenge(code=pair["code"], device_label="mobile")[1]["token"]}
        self.tid = self.store.create_thread()["thread_id"]
        self.path = f"/api/v1/chat/threads/{self.tid}/turns"
        self.fake = Mock()
        self.fake.observe.return_value = {"elements":[{"id": 2, "label":"Start"}]}
        self.fake.prepare.return_value = "Example – press Start"
        self.fake.execute.return_value = {"result":"finished"}
        self.ax = Mock(PROMPT="Use press")
        self.ax.Application.return_value = self.fake
        self.cmd = MagicMock(PROMPT="Use run")
        modules = patch.dict(sys.modules, nestra_ax=self.ax, nestra_commands=self.cmd)
        modules.start()
        self.addCleanup(modules.stop)

    def answer(self, mode, prompt, timeout):
        self.calls.append((mode, prompt))
        return json.dumps(self.answers.pop(0))

    def post(self, url, data, who=None):
        return _http_json(self.origin, "POST", url, payload=data, **(who or self.owner))

    def start(self, scope=None):
        self.body = dict(message="Please do the task", intent="solo", computer=scope or self.scope,
                         client_turn_id="unique-" + str(time.monotonic_ns()))
        status, response = self.post(self.path, self.body)
        self.assertEqual(status, 202, response)
        self.turn = response["turn"]["turn_id"]
        self.url = self.path + "/" + self.turn + "/control"

    def finish(self, status="completed"):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            done = self.store.get_turn(self.tid, self.turn)
            if done["status"] != "running":
                break
            time.sleep(.01)
        self.assertEqual(done["status"], status, done)
        return self.store.get_thread_messages(self.tid)[-1]["content"]

    def pending(self):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status, state = self.post(self.url, {})
            self.assertEqual(status, 200, state)
            if state["pending"]:
                return state["pending"]
            time.sleep(.01)
        self.fail(str(self.store.get_turn(self.tid, self.turn)))

    def test_patch_search_undo_and_dedup(self):
        original = "first\n" + "old line\n"*20000 + "needle\n"
        self.src.write_text(original)
        self.answers = [dict(inspect=[dict(op="search", query="needle")]),
                        dict(inspect=[dict(op="read", path=self.src.name, start=20002)]),
                        dict(reply="Done", edits=[dict(path=self.src.name, old="needle", new="changed"),
                                                 dict(path="added.txt", text="New file")])]
        self.start()
        self.assertIn("Done", self.finish())
        self.assertIn('"line": 20002', self.calls[1][1])
        self.assertTrue(self.src.read_text().endswith("changed\n"))
        self.assertTrue(self.post(self.url,{})[1]["undo"])
        self.assertEqual(self.post(self.url, {"undo":True}, self.phone)[0],403)
        self.assertEqual(self.post(self.url, {"undo":True}), (200, {"undo":False, "pending":None}))
        self.assertEqual(self.src.read_text(), original)
        self.assertFalse((self.root/"added.txt").exists())
        self.assertEqual(self.post(self.url, {"undo":True})[0],409)
        self.assertTrue(self.post(self.path,self.body)[1]["reused"])
        self.assertEqual(len(self.calls),3)
        self.assertEqual(self.src.read_text(),original)

    def test_inspection_misses_do_not_cancel_the_batch_or_grant_writes(self):
        (self.root / "binary.dat").write_bytes(b"not\x00text")
        self.answers = [dict(inspect=[dict(op="read", path="missing.txt"),
                                      dict(op="list", path="absent"),
                                      dict(op="read", path="binary.dat"),
                                      dict(op="read", path=self.src.name, start=300),
                                      dict(op="read", path=self.src.name)]),
                        dict(reply="Found the text")]
        self.start()
        self.assertIn("Found the text", self.finish())
        self.assertEqual(self.calls[-1][1].count('"result": "Unavailable"'), 4)
        self.assertIn("Old text", self.calls[-1][1])
        self.answers = [dict(inspect=[dict(op="read", path=self.src.name, start=300)]),
                        dict(reply="Saved", edits=[dict(path=self.src.name, text="blind")])]
        self.start()
        self.assertNotIn("Saved", self.finish())
        self.assertEqual(self.src.read_text(), "Old text")

    def test_inspection_still_stops_on_cancel_root_change_and_app_loss(self):
        self.answers = [dict(inspect=[dict(op="observe")])]
        self.fake.observe.side_effect = [{"elements": []}, ValueError("target_changed")]
        self.start(dict(self.scope, app=self.app))
        self.assertIn("target changed", self.finish().lower())
        self.assertEqual(len(self.calls), 1)
        session = ctl.Session(self.scope, self.root.parent / "state", ns.RedactionGuard())
        response = json.dumps(dict(inspect=[dict(op="read", path=self.src.name)]))
        with patch.object(session, "inspect", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                session.run("Read", [], lambda *_: response, lambda _: None, False, lambda: False)
        def move_folder(*_):
            self.root.rename(self.root.with_name("moved"))
            self.root.mkdir()
            return response
        self.assertIn("Could not verify", session.run("Read", [], move_folder, lambda _: None,
                                                     False, lambda: False))

    def test_refuse_drift_before_any_undo(self):
        self.answers = [dict(inspect=[dict(op="read", path=self.src.name)]),
                        dict(reply="Done", edits=[dict(path="added.txt", text="New file"),
                                                 dict(path=self.src.name, text="changed")])]
        self.start()
        self.finish()
        self.src.write_text("Another edit")
        self.assertEqual(self.post(self.url, {"undo":True})[0],409)
        self.assertEqual(self.src.read_text(), "Another edit")
        self.assertEqual((self.root/"added.txt").read_text(), "New file")

    def test_no_blind_replace_or_edit_readonly(self):
        for kind in ("edit", "read"):
            self.answers = [dict(reply="Done", edits=[dict(path=self.src.name, text="overwrite")])]
            self.start(dict(self.scope,folder=dict(self.folder,access=kind)))
            self.assertNotIn("Done", self.finish())
            self.assertEqual(self.src.read_text(), "Old text")
            self.assertFalse(self.post(self.url,{})[1]["undo"])

    def test_accessibility_advertised_only_to_local_owner_when_ready(self):
        for ready in (False, True):
            self.ax.available.return_value = ready
            for actor in (self.owner, self.phone):
                node = _http_json(self.origin, "GET", "/api/v1/node", **actor)[1]
                self.assertEqual("computer_accessibility" in node["capabilities"], ready and actor is self.owner)

    def test_owner_only_bound_one_shot(self):
        self.answers = [dict(action=dict(op="press",id=2)),dict(reply="Finished")]
        scope = dict(access="control",app=self.app)
        self.assertNotIn("computer_control", _http_json(self.origin,"GET","/api/v1/node",**self.phone)[1]["capabilities"])
        self.assertIn("computer_control", _http_json(self.origin,"GET","/api/v1/node",**self.owner)[1]["capabilities"])
        self.start(scope)
        ticket = self.pending()
        self.assertEqual(ticket["detail"], self.fake.prepare.return_value)
        self.assertGreater(ticket["expires_in"],0)
        self.assertEqual(self.post(self.path,self.body,self.phone)[0],403)
        self.assertEqual(self.post(self.url,{},self.phone)[0],403)
        decision = dict(id=ticket["id"],allow=True)
        self.assertEqual(self.post(self.url,decision,self.phone)[0],403)
        for wrong in [dict(decision,id="old"),dict(decision,allow=1),dict(decision,op="press")]:
            self.assertEqual(self.post(self.url,wrong)[0],409)
        self.assertFalse(self.fake.execute.called)
        self.assertEqual(self.post(self.url,decision)[0],200)
        self.assertEqual(self.post(self.url,decision)[0],409)
        self.assertIn("Finished",self.finish())
        self.fake.execute.assert_called_once()
        self.assertEqual(self.fake.execute.call_args.args, (dict(op="press",id=2),))
        self.assertEqual(self.fake.observe.call_count, 2)
        self.assertTrue(self.post(self.path,self.body)[1]["reused"])
        self.assertEqual(len(self.calls),2)
        events = self.store.read_turn_events(self.tid,self.turn)
        self.assertNotIn(decision["id"], json.dumps(events))
        self.assertNotIn(ticket["detail"],json.dumps(events,ensure_ascii=False))
        self.assertEqual(self.post(self.path,dict(self.body,computer=self.scope))[0],409)

    def test_deny_cancel_and_expiry(self):
        for outcome in ("deny","cancel","expired"):
            with patch.object(ctl,"DECISION_SECONDS",.25 if outcome=="expired" else 10):
                self.answers = [dict(action=dict(op="press",id=2))]
                self.start(dict(access="control", app=self.app))
                ticket = self.pending()
                if outcome=="cancel":
                    self.assertEqual(self.post(self.url.removesuffix("control")+"cancel",{})[0],200)
                if outcome=="deny":
                    self.assertEqual(self.post(self.url,dict(id=ticket["id"],allow=False))[0],200)
                self.finish("cancelled" if outcome=="cancel" else "completed")
                self.assertEqual(self.post(self.url,dict(id=ticket["id"],allow=True))[0],409)
                self.fake.execute.assert_not_called()

    def test_commands_received_once_and_never_approved_by_text(self):
        command = self.cmd.Command.return_value.__enter__.return_value
        command.prepare.return_value = ("Run tests", "python3 -m unittest")
        command.execute.return_value = dict(exit_code=1, output="Test failure")
        self.answers = [dict(action=dict(op="run", argv=["python3","-m","unittest"])),dict(reply="One failed")]
        self.start()
        ticket = self.pending()
        self.assertFalse(command.execute.called)
        self.assertEqual(self.post(self.url,dict(id=ticket["id"],allow=True))[0],200)
        self.assertIn("exit 1",self.finish())
        self.assertIn("Test failure", self.calls[-1][1])
        command.execute.assert_called_once()

    def test_ax_denial_without_model(self):
        self.fake.observe.side_effect = ValueError("accessibility_required")
        self.start(dict(access="control", app=self.app))
        self.assertIn("Accessibility",self.finish())
        self.assertFalse(self.calls)

    def test_restart_no_authority(self):
        self.answers = [dict(action=dict(op="press",id=2))]
        self.start(dict(access="control", app=self.app))
        ticket = self.pending()
        other = nc.ChatAndDraftStore(self.store.auth_dir)
        with self.assertRaises(ValueError):
            other.computer_control(self.tid,self.turn,dict(id=ticket["id"],allow=True))
        self.store.cancel_turn(self.tid,self.turn)
        self.fake.execute.assert_not_called()
