"""Conversational actions in General use registered projects and durable turns."""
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
        self.server = server
        self.root = root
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

    def another_project(self, pid="studio"):
        repo = self.root / "other"
        _init_repo(repo)
        self.server.project_registry.register(project_id=pid, repo_path=repo, label="My Studio")

    def test_direct_plan_recovers_empty_planner_reply_in_one_turn(self):
        self.reply = "Ustalmy zakres. " * 30 + "Ukrywać ukończone wpisy. Czy przygotować plan?"
        self.turn("Co z listą?")
        prompts = []

        def planner(mode, prompt, timeout):
            self.assertEqual(mode, "plan")
            prompts.append(prompt)
            if len(prompts) == 1:
                return ""
            return json.dumps({"goal": "Widoczność", "milestones": [
                {"title": "Filtr", "task": "Ukryć ukończone wpisy"}]})

        self.store.llm_adapter = nc.HostLLMAdapter(runner=planner)
        answer = self.turn("Przygotuj plan", client_turn_id="plan-1")
        self.assertEqual(self.turn("Przygotuj plan", client_turn_id="plan-1"), answer)
        self.assertEqual(len(prompts), 2)
        self.assertIn("Ukrywać ukończone wpisy", prompts[1])
        self.assertNotIn("python3", prompts[0])
        self.assertNotIn("draft_failed", answer)
        card = answer["plan_card"]
        self.assertFalse(card["approved"])
        self.assertEqual(card["execution_gate"], "ready")
        self.assertEqual(self.store.get_thread(self.tid)["linked_draft_ids"], [card["draft_id"]])

    def test_direct_plan_retries_are_bounded_and_explain_the_failure(self):
        for reply, reason, attempts in [("", "empty_response", 2), ("PRIVATE_LOG", "invalid_response", 2),
                                        (TimeoutError(), "timeout", 2), (OSError("PRIVATE_LOG"), "process_error", 1)]:
            with self.subTest(reason=reason):
                calls = []

                def planner(mode, prompt, timeout):
                    calls.append(mode)
                    if isinstance(reply, Exception):
                        raise reply
                    return reply

                self.store.llm_adapter = nc.HostLLMAdapter(runner=planner)
                answer = self.turn("Przygotuj plan")
                self.assertEqual(calls, ["plan"] * attempts)
                self.assertEqual(answer["draft_failed"]["error"], reason)
                self.assertNotIn("PRIVATE_LOG", json.dumps(answer))
                self.assertNotIn("plan_card", answer)
        self.store.llm_adapter = nc.HostLLMAdapter(runner=self.runner)
        self.assertFalse(self.turn("Spróbuj ponownie")["plan_card"]["approved"])
        self.assertEqual(self.chat_calls, 0)

    def test_acknowledgements_after_failed_plan_stay_in_chat(self):
        self.another_project()
        self.reply = "Rozumiem."
        for text in ("OK, I'll check the Mac", "Spoko, sprawdzę później", "Tak, dla projektu studio"):
            with self.subTest(text=text):
                self.store.llm_adapter = nc.HostLLMAdapter(runner=lambda *_: "")
                failure = self.turn("Przygotuj plan dla projektu garden")
                self.assertEqual(failure["draft_failed"]["error"], "empty_response")
                self.store.llm_adapter = nc.HostLLMAdapter(runner=self.runner)
                self.assertEqual(self.turn(text)["content"], self.reply)
        self.assertEqual(self.chat_calls, 3)
        self.assertFalse(self.plans)
        self.assertFalse(self.store.get_thread(self.tid)["linked_draft_ids"])

    def test_acknowledgement_after_replaced_registration_is_not_a_retry(self):
        self.store.llm_adapter = nc.HostLLMAdapter(runner=lambda *_: "")
        self.turn("Przygotuj plan")
        self.another_project("garden")
        self.reply = "Understood."
        self.store.llm_adapter = nc.HostLLMAdapter(runner=self.runner)
        self.assertEqual(self.turn("OK, thanks")["content"], self.reply)
        self.assertFalse(self.plans)

    def test_model_cannot_convert_retry_acknowledgement_into_a_draft(self):
        self.store.llm_adapter = nc.HostLLMAdapter(runner=lambda *_: "")
        self.turn("Przygotuj plan", project_id="garden")
        self.reply = json.dumps({"reply": "Rozumiem.", "host_action": "draft_plan"})
        self.store.llm_adapter = nc.HostLLMAdapter(runner=self.runner)
        answer = self.turn("Spoko, sprawdzę później", project_id="garden")
        self.assertEqual(answer["content"], "Rozumiem.")
        self.assertEqual(self.chat_calls, 1)
        self.assertFalse(self.plans)

    def test_retry_uses_the_original_general_project(self):
        self.another_project()
        self.store.llm_adapter = nc.HostLLMAdapter(runner=lambda *_: "")
        self.turn("Przygotuj plan dla projektu studio")
        self.store.llm_adapter = nc.HostLLMAdapter(runner=self.runner)
        self.assertEqual(self.turn("Spróbuj ponownie")["plan_card"]["project_id"], "studio")
        self.assertEqual(len(self.plans), 1)

    def test_retry_rejects_replaced_registration(self):
        self.store.llm_adapter = nc.HostLLMAdapter(runner=lambda *_: "")
        failure = self.turn("Przygotuj plan")
        action, = failure["suggested_actions"]
        self.another_project("garden")
        self.store.llm_adapter = nc.HostLLMAdapter(runner=self.runner)
        for payload in ({"message": "Spróbuj ponownie"},
                        {"message": action["label"], "action_id": action["id"], "project_id": "garden"}):
            status, response = _http_json(self.origin, "POST", self.url, token=self.token, payload=payload)
            self.assertEqual(status, 409, response)
        self.assertFalse(self.plans)

    def test_tak_in_general_and_replay_without_buttons(self):
        offer = self.turn("Pokaż daty kwitnienia w ogrodzie")
        self.assertEqual(offer["suggested_actions"][0]["kind"], "draft_plan")
        card = self.turn("Tak", client_turn_id="confirm-1")["plan_card"]
        self.assertEqual(self.chat_calls, 1)
        self.assertEqual(card["project_id"], "garden")
        self.assertFalse(card["approved"])
        self.assertEqual(self.turn("Tak", client_turn_id="confirm-1")["plan_card"], card)
        self.assertEqual(len(self.plans), 1)
        self.assertIn("daty kwitnienia", self.plans[0])
        self.assertEqual(self.store.get_thread(self.tid)["linked_draft_ids"], [card["draft_id"]])

    def test_both_offer_buttons_reject_replaced_registration(self):
        offer = self.turn("Pokaż daty kwitnienia w ogrodzie")
        actions = offer["suggested_actions"]
        self.assertEqual([a["kind"] for a in actions], ["draft_plan", "negotiate_and_plan"])
        self.another_project("garden")
        for action in actions:
            with self.subTest(kind=action["kind"]):
                status, response = _http_json(self.origin, "POST", self.url, token=self.token,
                                              payload={"project_id": "garden", "action_id": action["id"],
                                                       "intent": action["kind"], "message": action["label"]})
                self.assertEqual(status, 409)
                self.assertEqual(response["error"], "action_already_consumed")
        self.assertFalse(self.store.get_thread(self.tid)["linked_draft_ids"])

    def test_ambiguous_target_can_be_named_in_chat_or_chosen(self):
        self.another_project()
        self.turn("Pokaż daty kwitnienia w ogrodzie")
        ask = self.turn("Tak")
        self.assertIn("studio", ask["content"])
        self.assertFalse(self.plans)
        self.assertEqual(self.turn("My Studio")["plan_card"]["project_id"], "studio")
        ask = self.turn("Przygotuj plan")
        action, = ask["suggested_actions"]
        card = self.turn("Przygotuj plan", project_id="garden", action_id=action["id"], intent="draft_plan")["plan_card"]
        self.assertEqual(card["project_id"], "garden")
        self.assertEqual(len(self.plans), 2)
        self.assertEqual(self.chat_calls, 1)

    def test_direct_and_revised_plans_without_menu(self):
        self.another_project()
        for request in ("Zrób mi plan dla projektu garden", "Popraw ten plan dla projektu garden"):
            card = self.turn(request)["plan_card"]
            self.assertEqual(card["project_id"], "garden")
            self.assertFalse(card["approved"])
        self.assertEqual(len(self.plans), 2)
        self.assertEqual(self.chat_calls, 0)

    def test_explicit_missing_or_replaced_project_never_defaults(self):
        self.assertNotIn("plan_card", self.turn("Przygotuj plan dla projektu unknown"))
        self.another_project("garden")
        self.assertNotIn("plan_card", self.turn("garden"))
        self.assertFalse(self.plans)

    def test_capture_and_check_ideas_in_chat(self):
        for _ in range(2):
            saved = self.turn("Zapisz pomysł – podlewanie róż", client_turn_id="idea-1")
            self.assertIn("podlewanie róż", saved["content"])
        self.assertIn("podlewanie róż", self.turn("Pokaż pomysły")["content"])
        self.assertIn("garden", self.turn("Pokaż projekty")["content"])
        self.assertIn("Aktywne", self.turn("Pokaż status")["content"])
        self.assertEqual(self.chat_calls, 0)
        uid = self.server.project_registry.get("garden")["project_uid"]
        self.assertEqual(self.server.idea_store.list_ideas(project_uid=uid)[0]["occurrences"], 1)

    def test_model_can_read_and_propose_but_cannot_silently_save(self):
        uid = self.server.project_registry.get("garden")["project_uid"]
        self.reply = json.dumps({"reply": "Fake success", "host_action": "save_idea",
                                 "pending_action": {"kind": "save_idea", "summary": "Ogród na dachu"}})
        self.assertIn("Ogród na dachu", self.turn("Co jeszcze można zrobić?")["content"])
        self.assertFalse(self.server.idea_store.list_ideas(project_uid=uid))
        self.assertIn("Zapisano", self.turn("Tak")["content"])
        self.reply = json.dumps({"reply": "Fake list", "host_action": "list_ideas"})
        items = self.turn("Co mamy na liście?")["content"]
        self.assertIn("Ogród na dachu", items)
        self.assertNotIn("Fake", items)
        self.assertFalse(self.plans)

    def test_capture_waits_for_exact_target(self):
        self.another_project()
        self.turn("Zapisz pomysł: spotkania zespołu")
        self.assertIn("studio", self.turn("studio")["content"])
        for pid, count in (("garden", 0), ("studio", 1)):
            uid = self.server.project_registry.get(pid)["project_uid"]
            self.assertEqual(len(self.server.idea_store.list_ideas(project_uid=uid)), count)

    def test_literal_idea_can_be_negative_but_a_declined_save_never_writes(self):
        self.reply = "OK"
        self.turn("Save idea: don't delete archived flowers")
        self.turn("Zapisz pomysł – nie twórz duplikatów")
        self.turn("Save idea for project garden: do not overwrite the calendar")
        self.assertEqual(self.chat_calls, 0)
        self.turn("Don't save idea: archive")
        self.turn("Nie zapisuj pomysłu: archiwum")
        self.turn("Save this idea but don't save it yet")
        self.assertCountEqual(self.ideas(), ["don't delete archived flowers", "nie twórz duplikatów",
                                            "do not overwrite the calendar"])
        self.assertFalse(self.plans)

    def test_status_uses_current_draft_record(self):
        self.assertIn("nie powstał", self.turn("Co z planem?")["content"])
        card = self.turn("Przygotuj plan")["plan_card"]
        self.assertIn("Czeka na zatwierdzenie", self.turn("I jak tam?")["content"])
        self.store.mark_draft_approved(card["draft_id"], "test-run")
        self.reply = json.dumps({"host_action": "plan_status"})
        self.assertIn("Zatwierdzony", self.turn("Na czym stanęło?")["content"])
        self.assertEqual(len(self.plans), 1)

    def test_project_qualifier_and_literal_idea_text(self):
        self.another_project()
        self.turn("Zapisz pomysł w projekcie studio: zmień kolory")
        self.assertIn("garden", self.turn("Zapisz pomysł: w projekcie studio: dodaj blog")["content"])
        self.turn("garden")
        self.turn("Zapisz pomysł w projekcie studio: nie ten projekt", project_id="garden")
        self.turn("Zapisz pomysł: " + "x" * 1025)
        for pid, expected in (("studio", "zmień kolory"), ("garden", "w projekcie studio: dodaj blog")):
            uid = self.server.project_registry.get(pid)["project_uid"]
            idea, = self.server.idea_store.list_ideas(project_uid=uid)
            self.assertEqual(idea["text"], expected)

    def test_mention_does_not_confirm_a_proposed_idea(self):
        self.reply = json.dumps({"pending_action": {"kind": "save_idea", "summary": "New idea"}})
        self.turn("What should we do?")
        self.reply = "OK"
        self.turn("Tell me about project garden")
        self.turn("Yes")
        uid = self.server.project_registry.get("garden")["project_uid"]
        self.assertFalse(self.server.idea_store.list_ideas(project_uid=uid))

    def test_no_accidental_save_when_changing_topic(self):
        self.another_project()
        self.turn("Save idea: combine plant lists")
        self.reply = "OK"
        self.turn("What about project garden?")
        self.turn("garden")
        uid = self.server.project_registry.get("garden")["project_uid"]
        self.assertFalse(self.server.idea_store.list_ideas(project_uid=uid))

    def test_no_phantom_action_or_arbitrary_binding(self):
        for reply in ("Jasne — przygotowuję już plan wdrożenia.",
                      json.dumps({"reply": "Drafting now", "host_action": "draft_plan"})):
            self.reply = reply
            answer = self.turn("Co z tą zmianą?")
            self.assertIn("Przygotować plan dla projektu garden?", answer["content"])
            self.assertNotIn("przygotowuję", answer["content"])
            self.assertNotIn("plan_card", answer)
        self.assertFalse(self.plans)
        self.assertEqual(self.turn("Tak")["plan_card"]["project_id"], "garden")

    def test_suggested_action_only_offer_accepts_typed_confirmation(self):
        self.reply = json.dumps({"reply": "Shall I prepare a plan?",
                                 "suggested_actions": [{"kind": "draft_plan", "label": "Prepare plan"}]})
        self.turn("Show the garden")
        self.assertEqual(self.turn("Yes")["plan_card"]["project_id"], "garden")
        self.assertEqual(self.chat_calls, 1)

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
        self.assertEqual(self.turn("Tak")["plan_card"]["project_id"], "garden")
        self.assertEqual(len(self.plans), 1)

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
        self.another_project()
        result = self.turn("$nestra Dodaj daty kwitnienia w ogrodzie")
        action, = result["suggested_actions"]
        self.assertEqual(action["kind"], "negotiate_and_plan")
        self.assertEqual(self.chat_calls, 0)
        self.assertFalse(self.plans)

    def ideas(self, pid="garden"):
        uid = self.server.project_registry.get(pid)["project_uid"]
        return [idea["text"] for idea in self.server.idea_store.list_ideas(project_uid=uid)]

    def test_polite_save_confirms_the_proposed_text(self):
        for phrase in ("Zapisz ten pomysł proszę", "Save this idea please"):
            with self.subTest(phrase=phrase):
                self.reply = json.dumps({"pending_action": {"kind": "save_idea", "summary": "Ogród na dachu"}})
                self.turn("Co proponujesz?")
                self.assertIn("Ogród na dachu", self.turn(phrase)["content"])
                self.assertEqual(self.ideas(), ["Ogród na dachu"])
        self.turn("Zapisz pomysł: proszę")
        self.assertIn("proszę", self.ideas())

    def test_save_with_project_reference_uses_original_idea(self):
        self.another_project()
        self.turn("Zapisz pomysł: spotkania zespołu")
        self.turn("Zapisz pomysł w projekcie studio")
        self.assertEqual(self.ideas("studio"), ["spotkania zespołu"])
        self.assertFalse(self.ideas())

    def test_comparison_does_not_pin_a_hidden_project(self):
        self.another_project()
        for kind in ("save_idea", "draft_plan"):
            with self.subTest(kind=kind):
                self.reply = json.dumps({"reply": "Zrobić to?", "pending_action": {
                    "kind": kind, "summary": "Podlewanie róż w garden"}})
                self.turn("Porównaj garden z układem w projekcie studio")
                self.assertIn("Dla którego projektu", self.turn("Tak")["content"])
                self.assertFalse(self.ideas("studio"))
                self.assertFalse(self.plans)
                self.turn("garden")
        self.assertEqual(self.ideas(), ["Podlewanie róż w garden"])
        self.assertEqual(len(self.plans), 1)

    def test_project_choice_normalizes_confirmation_and_prefix_together(self):
        self.another_project()
        for choice in ("Tak, projekt studio", "Yes, project studio"):
            with self.subTest(choice=choice):
                self.turn("Zapisz pomysł: nocny tryb")
                self.assertIn("nocny tryb", self.turn(choice)["content"])
                self.assertEqual(self.ideas("studio"), ["nocny tryb"])

    def test_explicit_negotiation_has_priority_over_plan_verb(self):
        self.another_project()
        for request in ("Prepare a plan with $nestra", "Przygotuj plan — niech Nestra to rozkmini"):
            with self.subTest(request=request):
                answer = self.turn(request)
                self.assertEqual(answer["suggested_actions"][0]["kind"], "negotiate_and_plan")
        self.assertFalse(self.plans)

    def test_scoped_plan_accepts_topic_but_rejects_another_registered_project(self):
        self.another_project()
        self.tid = _http_json(self.origin, "POST", "/api/v1/chat/threads", token=self.token,
                              payload={"project_id": "garden"})[1]["thread"]["thread_id"]
        self.url = f"/api/v1/chat/threads/{self.tid}/turns"
        for text in ("Prepare a plan for project garden to add bloom dates", "Prepare a plan for project onboarding"):
            with self.subTest(text=text):
                self.assertEqual(self.turn(text)["plan_card"]["project_id"], "garden")
        for text in ("Prepare a plan for project studio", "Prepare a plan for project My Studio to add dates"):
            self.assertNotIn("plan_card", self.turn(text))
        self.assertEqual(len(self.plans), 2)

    def test_read_actions_preserve_choice_and_expiry(self):
        self.another_project()
        self.turn("Zapisz pomysł: harmonogram")
        before = self.store.get_thread(self.tid)["pending_action"]
        for request in ("Pokaż projekty", "Pokaż pomysły"):
            result = self.turn(request)
            pending = self.store.get_thread(self.tid)["pending_action"]
            self.assertIsNotNone(pending)
            self.assertEqual(pending["expires_at"], before["expires_at"])
            self.assertEqual(pending["source_message_id"], result["message_id"])
        self.turn("studio")
        self.assertEqual(self.ideas("studio"), ["harmonogram"])

    def test_declined_empty_reply_does_not_offer_plan(self):
        self.reply = json.dumps({"reply": "", "host_action": "draft_plan"})
        answer = self.turn("Nie twórz planu")
        self.assertNotIn("?", answer["content"])
        self.assertNotIn("suggested_actions", answer)
        self.assertFalse(self.plans)

    def test_committed_idea_streams_confirmation_once(self):
        text = "Zapisz pomysł: " + "róże " * 40
        result = self.turn(text, client_turn_id="save-once")
        self.assertEqual(self.turn(text, client_turn_id="save-once"), result)
        events = self.store.read_turn_events(self.tid, result["turn_id"])
        self.assertEqual(events[-1]["event"], "completed")
        self.assertEqual("".join(e["delta"] for e in events if e["event"] == "answer.delta"), result["content"])
