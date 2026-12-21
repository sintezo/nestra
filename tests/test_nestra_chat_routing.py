"""Offline chat routing through the durable store and real launcher scripts."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skill" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import nestra_chat as chat

if __package__:
    from .test_nestra_v020_durable_turns import _init_repo
else:
    from test_nestra_v020_durable_turns import _init_repo


_STUB = """
import json, sys
from pathlib import Path
path = Path(sys.argv[0])
path.with_suffix(".json").write_text(json.dumps([sys.argv, sys.stdin.read()]))
if path.name == "codex":
    print(json.dumps({"type":"thread.started", "thread_id":"fixture"}))
    for n in range(3):
        print(json.dumps({"type":"item.updated","item":{"type":"reasoning","text":f"private-{n}"}}))
    Path(sys.argv[sys.argv.index("-o") + 1]).write_text("Astra reply")
else:
    print(json.dumps({"event":"result","result":{"status":"SUCCESS","response":"Neon reply"}}))
"""


class ChatRouting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name in ("codex", "agy"):
            binary = self.root / name
            binary.write_text(f"#!{sys.executable}\n" + _STUB)
            binary.chmod(0o700)
        env = patch.dict(os.environ, NESTRA_CODEX_BIN=str(self.root / "codex"),
                         NESTRA_AGY_BIN=str(self.root / "agy"), NESTRA_DEPTH="0",
                         NESTRA_CHAT_LLM_ARGV="", NESTRA_CHAT_LLM_DISABLED="",
                         NESTRA_ASTRA_MODEL="fixture-astra", NESTRA_NEON_MODEL="fixture-neon")
        env.start()
        self.addCleanup(env.stop)
        self.store = chat.ChatAndDraftStore(self.root / "auth")
        self.tid = self.store.create_thread()["thread_id"]

    def turn(self, message, **kwargs):
        tid = self.store.submit_turn(self.tid, message, **kwargs)["turn"]["turn_id"]
        # A terminal event is readable before the worker finishes replacing
        # turn.json. Finish that write before inspecting or removing the fixture.
        control = self.store._turn_controls.get(f"{self.tid}::{tid}")
        if control is not None:
            worker = control["worker"]
            worker.join(timeout=8)
            self.assertFalse(worker.is_alive(), "chat worker did not finish")
        state = self.store.get_turn(self.tid, tid)
        self.assertEqual(state["status"], "completed", state)
        events = self.store.read_turn_events(self.tid, tid)
        activity = [e["text"] for e in events if e["event"] == "activity"]
        for marker in ("Analizuję", "Thinking", "private-", "Planowanie", "Planning"):
            self.assertNotIn(marker, str(activity))
        return events[-1]["assistant_message"]

    def astra(self, effort):
        record = self.root / "codex.json"
        argv, prompt = json.loads(record.read_text())
        record.unlink()
        self.assertIn("model_reasoning_effort=" + effort, argv)
        self.assertIn("fixture-astra", argv)
        self.assertEqual(argv[argv.index("-s") + 1], "read-only")
        self.assertIn("--ephemeral", argv)
        return prompt

    def test_durable_bridge_history_and_no_prefetch_for_small_talk(self):
        snapshot = Mock(return_value={"scope": "project"})
        with patch.object(chat.nat, "GitReadOnlyInspector") as inspect:
            self.turn("Cześć, jak się masz?", repo_path=self.root, allow_code_read=True, snapshot=snapshot)
            self.assertNotIn("OPTIONAL READ-ONLY REPO TOOLS", self.astra("low"))
            snapshot.assert_not_called()
            with self.assertRaises(PermissionError):
                self.turn("Przeanalizuj kod w App.swift", repo_path=self.root, snapshot=snapshot)
            self.turn("Przeanalizuj kod w App.swift", allow_code_read=True, snapshot=snapshot)
            inspect.assert_not_called()
            prompt = self.astra("high")
            self.assertIn("Cześć, jak się masz?", prompt)
            self.assertIn("Astra reply", prompt)
            self.assertNotIn("OPTIONAL READ-ONLY REPO TOOLS", prompt)
        self.store = chat.ChatAndDraftStore(self.root / "auth")
        for followup in ("Kontynuuj", "Go on"):
            self.turn(followup, allow_code_read=True)
            self.assertIn("Przeanalizuj kod", self.astra("high"))
        self.turn("Thanks!", allow_code_read=True)
        self.astra("low")
        self.turn("Write a function in Python", allow_code_read=True)
        self.astra("high")

    def test_manual_roles_and_pinned_generation(self):
        scripts = self.root / "release"
        scripts.symlink_to(SCRIPTS, target_is_directory=True)
        pinned = chat.live.Generation("0.48.0", scripts, {"instructions": {"chat": "Pinned instruction"}})
        with patch.object(chat.live, "resolve", return_value=pinned):
            for message, intent, effort in (("Hi", None, "low"), ("Hi", "solo", "high"),
                                            ("Design a migration", None, "high")):
                self.turn(message, intent=intent)
                self.assertIn("Pinned instruction", self.astra(effort))
            self.assertEqual(self.turn("Review code", intent="challenge")["content"], "Neon reply")
            argv, prompt = json.loads((self.root / "agy.json").read_text())
            self.assertIn("fixture-neon", argv)
            self.assertIn("--sandbox", argv)
            self.assertIn("independent reviewer", prompt)
        adapter = self.store.llm_adapter
        for mode in ("plan", "negotiate_r0", "negotiate_r2", "consult"):
            argv = adapter._resolve_partner_argv(partner="astra", mode=mode)
            self.assertEqual(argv[argv.index("--effort") + 1], "medium")
            self.assertEqual(Path(adapter._resolve_default_argv(mode=mode)[1]).name, "run_neon.py")

    def test_project_agent_can_inspect_architecture_without_code_keywords(self):
        repo = self.root / "project"
        _init_repo(repo)
        for message in ("Audit authentication security", "Przeanalizuj architekturę"):
            snapshot = Mock(return_value={"scope": "project"})
            self.turn(message, repo_path=repo, allow_code_read=True, snapshot=snapshot)
            snapshot.assert_called_once()
            self.assertIn("OPTIONAL READ-ONLY REPO TOOLS", self.astra("high"))

    def test_code_rounds_keep_effort_and_require_read_scope(self):
        repo = self.root / "project"
        _init_repo(repo)
        prompts = []
        def bridge(argv, **kwargs):
            self.assertIn("high", argv)
            prompts.append(kwargs["stdin_text"])
            body = ('{"tool_calls":[{"op":"list_files","prefix":""}]}'
                    if len(prompts) == 2 else "Done")
            output = f"=== ASTRA RESPONSE ===\n{body}\n=== END ASTRA RESPONSE ==="
            return chat.nr.BoundedResult(0, output, "", 0, None, False, None)

        with patch.object(chat.nr, "_run_bounded_argv", side_effect=bridge):
            self.turn("Check IdeaHiveView.swift", repo_path=repo)
            self.turn("Sprawdź IdeaHiveView.swift", repo_path=repo, allow_code_read=True)
        self.assertEqual(len(prompts), 3)
        self.assertNotIn("Explore button handler", prompts[0])
        self.assertIn("Explore button handler", prompts[1])
        self.assertIn("VERIFIED TOOL RESULTS", prompts[2])
        self.assertEqual(self.store.list_drafts(), [])

    def test_custom_runners_keep_actions_and_manual_role_boundaries(self):
        reply = json.dumps({"reply": "reply", "host_action": "list_ideas"})
        snapshot = Mock(return_value={"recent_ideas": [{"project_id": "garden", "text": "Water roses"}]})
        runner = Mock(return_value=reply)
        self.store.llm_adapter = chat.HostLLMAdapter(runner=runner)
        for text in ("Hello", "Review the code"):
            self.assertIn("Water roses", self.turn(text, snapshot=snapshot)["content"])
        self.assertEqual(snapshot.call_count, 2)
        for intent in ("solo", "challenge"):
            self.assertEqual(self.turn("Hello", intent=intent)["content"], "reply")
        self.assertEqual([c.args[0] for c in runner.call_args_list], ["chat", "chat", "chat:astra", "chat:neon"])
        self.store.llm_adapter = chat.HostLLMAdapter()
        with patch.dict(os.environ, NESTRA_CHAT_LLM_ARGV=json.dumps([sys.executable, "-c", "print('custom')"])):
            self.assertEqual(self.turn("Write code")["content"], "custom")
        self.assertFalse((self.root / "codex.json").exists())

    def test_bilingual_effort_hints_and_topic_changes(self):
        for text in ("Hello!", "Co słychać?", "Tell me a joke", "Dzięki!", "What can you do?",
                     "Why is the sky blue?", "Tak, dzięki", "test"):
            self.assertEqual(chat._chat_profile(text, [{"role": "assistant", "chat_profile": "code"}]), "chat", text)
        for text in ("Zaprojektuj architekturę", "Napisz raport", "Compare migration trade-offs",
                     "Analyze this data", "Fix the bug", "Napisz testy", "Sprawdź plik api.py",
                     "Explain this code", "Refactor the parser", "Napraw błąd", "Sprawdź exploreIdea",
                     "Create a website", "Dodaj obsługę logowania"):
            self.assertNotEqual(chat._chat_profile(text), "chat", text)
        old = [{"role": "user", "content": "Review main.rs"}, {"role": "assistant", "content": "OK"}]
        self.assertEqual(chat._chat_profile("Dalej", old), "code")
        old[0]["content"] = "Hej"
        old[1]["content"] = "Review main.rs"
        self.assertEqual(chat._chat_profile("Dalej", old), "chat")
