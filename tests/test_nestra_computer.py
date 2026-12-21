"""One-request folder access through the same HTTP endpoint as the native Mac."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unicodedata
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_nestra_v021_agentic_mobile import _http_json, nc, ui, ns
from nestra_computer import Folder


class ComputerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.auth = self.base / "state"
        self.auth.mkdir()
        self.root = self.base / "notes"
        self.root.mkdir()
        self.src = self.root / "ołówek.txt"
        self.src.write_text("Cena 4 zł")
        self.selection = self.select(self.root)

    def select(self, path):
        return dict(path=str(path), device=path.stat().st_dev, inode=path.stat().st_ino, access="edit")

    def scope(self):
        return Folder(self.selection, self.auth, ns.RedactionGuard(["private-value"]))

    def test_round_trip_directory_and_optional_response_fields(self):
        area = self.root / "chapters"
        area.mkdir()
        (area / "draft.txt").write_text("ok")
        f = self.scope()
        listed = f.inspect({"op": "list", "path": "."})
        directory = next(name for name in listed if name.endswith("/"))
        self.assertEqual(f.inspect({"op": "list", "path": directory}), ["draft.txt"])
        for invalid in ["/", "//", "chapters//", "../", "/chapters/"]:
            with self.assertRaises(ValueError):
                f.inspect({"op": "list", "path": invalid})
        fenced = '```json\n{"reply":"OK","edits":null,"inspect":[]}\n```'
        def result(raw):
            return f.run("read", "", lambda *_: raw, lambda _: None, False, lambda: False)
        self.assertEqual(result(fenced), "OK")
        self.assertNotEqual(result("prose\n" + fenced), "OK")
        self.assertNotEqual(result('{"reply":"OK","inspect":[{"op":"list"}]}'), "OK")

    def test_normalized_aliases_require_identical_file_and_cannot_repeat(self):
        f = self.scope()
        name = self.src.name
        alias = unicodedata.normalize("NFD", name)
        f.inspect({"op":"read", "path":name})
        if (self.root / alias).exists():
            f.prepare([dict(path=alias, text="Cena 6 zł")])
            self.assertTrue(f.apply(self.auth, True)[0])
            self.assertEqual(self.src.read_text(), "Cena 6 zł")
        else:
            (self.root / alias).write_text("different file")
            with self.assertRaises(ValueError):
                f.prepare([dict(path=alias, text="Cena 6 zł")])
        with self.assertRaises(ValueError):
            self.scope().prepare([dict(path="new-" + item, text="new") for item in (alias, name)])
        self.assertFalse((self.root / ("new-" + alias)).exists())

    def test_owner_turn(self):
        requests = []
        def answer(mode, prompt, timeout):
            requests.append((mode, prompt))
            if len(requests) == 1:
                return json.dumps({"inspect": [{"op": "read", "path": self.src.name}]})
            return json.dumps({"reply": "Cena po korekcie to 5 zł.",
                               "edits": [{"path": self.src.name, "text": "Cena 5 zł"},
                                         {"path": "new.txt", "text": "Nowy"}]})
        srv, _ = ui.start_ui_server(runs_root=self.base/"runs", auth_dir=self.auth, host="127.0.0.1", port=0)
        self.addCleanup(srv.server_close)
        srv.chat_store.llm_adapter = nc.HostLLMAdapter(runner=answer)
        worker = threading.Thread(target=srv.serve_forever, kwargs=dict(poll_interval=.03), daemon=True)
        worker.start()
        self.addCleanup(srv.shutdown)
        origin = f"http://127.0.0.1:{srv.server_port}"
        local = {"extra_headers": {"X-Nestra-CSRF": srv.csrf_token}}
        def pair(scopes):
            ch = srv.device_store.create_pairing_challenge(scopes=scopes, label="mobile")
            return srv.device_store.redeem_pairing_challenge(code=ch["code"], device_label="mobile")[1]["token"]
        phone = pair(["read", "code_read", "chat", "decide"])
        self.assertIn("computer_agent", _http_json(origin, "GET", "/api/v1/node", **local)[1]["capabilities"])
        self.assertNotIn("computer_agent", _http_json(origin, "GET", "/api/v1/node", token=phone)[1]["capabilities"])
        tid = srv.chat_store.create_thread()["thread_id"]
        url = f"/api/v1/chat/threads/{tid}/turns"
        body = dict(message="Proszę popraw cenę", intent="solo", computer=self.selection, client_turn_id="unique")
        self.assertEqual(_http_json(origin, "POST", url, token=phone, payload=body)[0], 403)
        for invalid in [dict(client_turn_id=None), dict(intent=None), dict(computer=None),
                        dict(context={"title": "wrong"}), dict(computer=dict(self.selection, inode=0))]:
            self.assertEqual(_http_json(origin, "POST", url, payload=dict(body, **invalid), **local)[0], 400)
        self.assertFalse(requests)
        status, response = _http_json(origin, "POST", url, payload=body, **local)
        self.assertEqual(status, 202, response)
        turn = response["turn"]["turn_id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            done = srv.chat_store.get_turn(tid, turn)
            if done["status"] != "running":
                break
            time.sleep(.02)
        self.assertEqual(done["status"], "completed", done)
        self.assertTrue(done["code_read_enabled"])
        self.assertEqual(requests[0][0], "computer:astra")
        self.assertIn("Cena 4 zł", requests[1][1])
        self.assertNotIn(str(self.root), requests[1][1])
        self.assertEqual(self.src.read_text(), "Cena 5 zł")
        self.assertEqual((self.root/"new.txt").read_text(), "Nowy")
        backup = srv.chat_store._turn_dir(tid, turn)/"original-0.json"
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(backup.read_text())["text"], "Cena 4 zł")
        self.assertIn("new.txt", srv.chat_store.get_thread_messages(tid)[-1]["content"])
        self.assertEqual(nc._chat_profile("Kontynuuj", srv.chat_store.get_thread_messages(tid)), "agent")
        self.assertEqual(_http_json(origin, "GET", url+"/"+turn, token=pair(["read","chat"]))[0], 403)
        self.assertTrue(_http_json(origin, "POST", url, payload=body, **local)[1]["reused"])
        self.assertEqual(_http_json(origin, "POST", url, payload=dict(body, message="changed"), **local)[0], 409)
        self.assertEqual(len(requests), 2)

    def test_boundaries(self):
        outside = self.base/"other"
        outside.write_text("not copied")
        (self.root/"link").symlink_to(outside)
        (self.root/"folder").symlink_to(self.base)
        os.link(outside, self.root/"alias")
        for name, value in [(".env","do not read"), ("key.pem","key"), ("binary","abc\0"), ("a","private-value")]:
            (self.root/name).write_text(value)
        f = self.scope()
        for name in ("../other", str(outside), "link", "folder/other", "alias", ".env", "key.pem", "binary", "a"):
            with self.subTest(path=name), self.assertRaises((ValueError, OSError)):
                f.inspect({"op": "read", "path": name})
            with self.assertRaises((ValueError, OSError)):
                f.prepare([dict(path=name, text="x")])
        with self.assertRaises(ValueError):
            Folder(self.select(self.auth), self.auth, ns.RedactionGuard())
        self.assertEqual(outside.read_text(), "not copied")

    def test_stale_and_readonly(self):
        self.selection["access"] = "read"
        f = self.scope()
        f.inspect(dict(op="read",path=self.src.name))
        with self.assertRaises(ValueError):
            f.prepare([dict(path=self.src.name,text="write")])
        self.selection["access"] = "edit"
        f = self.scope()
        with self.assertRaises(ValueError):
            f.prepare([dict(path=self.src.name,text="unread")])
        f.inspect(dict(op="read",path=self.src.name))
        f.prepare([dict(path=self.src.name,text="replace")])
        self.src.write_text("external edit")
        self.assertFalse(f.apply(self.auth, False)[0])
        self.assertEqual(self.src.read_text(),"external edit")
        f.expiry = 0
        with self.assertRaises(ValueError):
            f.listing([])
        self.root.rename(self.base/"away")
        self.root.mkdir()
        with self.assertRaises(ValueError):
            self.scope()

    def test_bad_batch_never_partially_commits(self):
        f = self.scope()
        def invalid(*_):
            return json.dumps({"reply":"Success","edits":[dict(path="new",text="x"),dict(path="../out",text="z")]})
        reply = f.run("write", "", invalid, lambda _: None, False, lambda: False)
        self.assertNotIn("Success", reply)
        self.assertFalse(f.changes)
        self.assertFalse((self.root/"new").exists())

    def test_cancel_before_result_prevents_write(self):
        started = threading.Event()
        finish = threading.Event()
        def proposal(*_):
            started.set()
            finish.wait(3)
            return json.dumps({"reply": "Draft", "edits": [{"path":"cancelled.txt", "text":"x"}]})
        store = nc.ChatAndDraftStore(self.auth, llm_adapter=nc.HostLLMAdapter(runner=proposal))
        tid = store.create_thread()["thread_id"]
        response = store.submit_turn(tid, "Write a note", client_turn_id="cancel", intent="solo",
                                     computer_selection=self.selection, allow_code_read=True)
        self.assertTrue(started.wait(3))
        turn = response["turn"]["turn_id"]
        control = store._turn_controls[f"{tid}::{turn}"]
        def release():
            control["cancel"].wait(3)
            finish.set()
        thread = threading.Thread(target=release)
        thread.start()
        self.assertEqual(store.cancel_turn(tid, turn)["status"], "cancelled")
        thread.join()
        self.assertFalse((self.root/"cancelled.txt").exists())

    def test_folder_binding_rejects_project_and_keeps_high_effort(self):
        store = nc.ChatAndDraftStore(self.auth)
        tid = store.create_thread(project_id="demo", project_uid="proj_123456789abc")["thread_id"]
        with self.assertRaises(ValueError):
            store.submit_turn(tid, "List folder", client_turn_id="bound", intent="solo",
                              computer_selection=self.selection, allow_code_read=True)
        self.assertEqual(store.get_thread_messages(tid), [])
        from unittest.mock import patch
        with patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED=""), patch("run_astra.find_codex_binary", return_value="codex"):
            argv = store.llm_adapter._resolve_partner_argv(partner="astra", mode="computer")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        self.assertEqual(argv[argv.index("--mode") + 1], "read-only")
