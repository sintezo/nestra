"""General chat needs an explicit target before creating a plan."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_nestra_v021_agentic_mobile import _http_json, _init_repo, _wait_turn, nc, ui


class GeneralChatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        repo = root / "repo"
        _init_repo(repo)
        server, self.origin = ui.start_ui_server(runs_root=root / "runs", auth_dir=root / "auth", port=0)
        self.origin = self.origin.rstrip("/")
        server.project_registry.register(project_id="garden", repo_path=repo, label="Garden")
        self.store = server.chat_store
        self.store.llm_adapter = nc.HostLLMAdapter(runner=self.runner)
        challenge = server.device_store.create_pairing_challenge(scopes=["read", "chat"], label="Phone")
        self.token = server.device_store.redeem_pairing_challenge(code=challenge["code"], device_label="Phone")[1]["token"]
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.chat_calls = 0
        self.plans = []
        self.reply = "Chcesz, żebym przygotował tu od razu plan wdrożenia do zatwierdzenia przez Face ID?"
        self.tid = _http_json(self.origin, "POST", "/api/v1/chat/threads", token=self.token,
                              payload={})[1]["thread"]["thread_id"]
        self.url = f"/api/v1/chat/threads/{self.tid}/turns"

    def runner(self, mode, prompt, timeout):
        if mode == "plan":
            self.plans.append(prompt)
            return json.dumps({"goal": "Track flowers", "criteria": [
                {"id": "C1", "text": "Test", "check": ["python3", "-m", "unittest"]}],
                "milestones": [{"id": "M1", "title": "Test", "task": "Check", "covers": ["C1"], "risk": []}]})
        self.chat_calls += 1
        return self.reply

    def turn(self, message, **payload):
        status, response = _http_json(self.origin, "POST", self.url, token=self.token,
                                      payload={"message": message, **payload})
        self.assertEqual(status, 202, response)
        result = _wait_turn(self.origin, self.token, self.tid, response["turn"]["turn_id"])
        self.assertEqual(result["turn"]["status"], "completed", result)
        return result["events"][-1]["assistant_message"]

    def test_tak_in_general_select_project_and_replay(self):
        offer = self.turn("Pokaż daty kwitnienia w ogrodzie")
        self.assertEqual(offer["suggested_actions"][0]["kind"], "draft_plan")
        ask = self.turn("Tak")
        self.assertEqual(self.chat_calls, 1)
        self.assertIn("Wybierz projekt", ask["content"])
        self.assertNotIn("draft_failed", ask)
        self.assertEqual(self.plans, [])
        action, = ask["suggested_actions"]
        choice = dict(project_id="garden", action_id=action["id"], intent="draft_plan", client_turn_id="select-1")
        card = self.turn("Przygotuj plan", **choice)["plan_card"]
        self.assertEqual(card["project_id"], "garden")
        self.assertFalse(card["approved"])
        self.assertEqual(self.turn("Przygotuj plan", **choice)["plan_card"], card)
        self.assertEqual(len(self.plans), 1)
        self.assertIn("daty kwitnienia", self.plans[0])
        self.assertEqual(self.store.get_thread(self.tid)["linked_draft_ids"], [card["draft_id"]])

    def test_no_phantom_action_or_arbitrary_binding(self):
        for reply in ("Jasne — przygotowuję już plan wdrożenia.",
                      json.dumps({"reply": "Drafting now", "host_action": "draft_plan"})):
            self.reply = reply
            answer = self.turn("Co z tą zmianą?")
            self.assertIn("Wybierz projekt", answer["content"])
            self.assertNotIn("przygotowuję", answer["content"])
            self.assertNotIn("plan_card", answer)
        self.assertFalse(self.plans)

    def test_no_action_on_decline_or_unrelated_tak(self):
        self.turn("Pokaż daty kwitnienia")
        self.reply = "W porządku."
        self.turn("Nie")
        self.assertNotIn("suggested_actions", self.turn("Tak"))
        self.assertEqual(self.chat_calls, 3)
        self.assertFalse(self.plans)

    def test_old_general_thread_missing_action(self):
        self.reply = "Mogę od razu ponownie przygotować ten plan tutaj w czacie. Potwierdź („Tak”)."
        self.store.send_thread_message(self.tid, "Pokaż kwiaty", snapshot={})
        self.reply = "OK"
        self.assertIn("Wybierz projekt", self.turn("Tak")["content"])
        self.assertFalse(self.plans)

    def test_refusal_or_declined_offer_does_not_prompt(self):
        self.reply = "Nie mogę przygotować planu. Czy to jasne?"
        self.assertNotIn("suggested_actions", self.turn("Wyjaśnij ograniczenia"))
        self.reply = "Nie przygotowuję planu."
        self.assertNotIn("suggested_actions", self.turn("Tak"))
        self.reply = json.dumps({"reply": "Shall I prepare a plan?",
                                 "pending_action": {"kind": "draft_plan", "summary": "Draft"}})
        self.assertNotIn("suggested_actions", self.turn("Nie twórz planu"))
        self.assertIsNone(self.store.get_thread(self.tid).get("pending_action"))
        self.assertFalse(self.plans)

    def test_general_negotiation_requires_selection_and_preserves_kind(self):
        result = self.turn("$nestra Dodaj daty kwitnienia w ogrodzie")
        action, = result["suggested_actions"]
        self.assertEqual(action["kind"], "negotiate_and_plan")
        self.assertEqual(self.chat_calls, 0)
        self.assertFalse(self.plans)
