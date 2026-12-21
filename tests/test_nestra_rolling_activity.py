"""One rolling silence rule across live bridges, chat, missions and reviews."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill" / "scripts"))
import nestra_common as common
import nestra_chat as chat
import nestra_climb as climb
import nestra_run as runner


def update(kind="planning", **fields):
    return json.dumps(dict(event="step_update", step_update=dict(step_type=kind, state="ACTIVE", **fields)))


class RollingActivity(unittest.TestCase):
    def test_silent_provider_inherits_signed_session_unless_explicit(self):
        for value in ("", "  ", "72", "0"):
            with patch.dict(os.environ, NESTRA_IDLE_TIMEOUT_S=value):
                expected = float(value) if value.strip() else 600
                self.assertEqual(common.idle_window(approved_session_s=600), expected)
                self.assertEqual(common.idle_window(20, approved_session_s=600), 20)
                self.assertEqual(common.idle_window(0, approved_session_s=600), 0)
                if not value.strip():
                    self.assertEqual(common.idle_window(), common.DEFAULT_IDLE_TIMEOUT_SECONDS)


    @patch("nestra_common.time.monotonic")
    def test_only_real_work_moves_deadline(self, now):
        for vendor in ("agy", "codex"):
            log = io.StringIO()
            stream = common.RuntimeEvents.agent(start=0, idle_s=240, log=log)
            for i in range(1, 10):
                now.return_value = i * 225
                text = f"private work {i}"
                raw = (update(text_delta=text) if vendor == "agy" else
                       json.dumps(dict(type="item.updated", item=dict(type="reasoning", text=text))))
                self.assertEqual(stream.observe(raw)[2], "accepted")
            now.return_value += 239
            for line in (raw, update(text_delta=" "), "heartbeat", update("tool"), update(),
                         update("reasoning", text="private work 1")):
                self.assertNotEqual(stream.observe(line)[2], "accepted")
            self.assertNotEqual(stream.observe(update(text="stderr only"), stderr=True)[2], "accepted")
            self.assertEqual(stream.watch.check(), (None, 1))
            now.return_value += 1
            self.assertEqual(stream.observe(update(text="too late"))[2], "expired")
            self.assertEqual(stream.watch.check(), ("idle", 0))
            self.assertNotIn("private work", log.getvalue())

    @patch("nestra_common.time.monotonic")
    def test_counters_and_independent_budget(self, now):
        stream = common.RuntimeEvents.agent(start=0, idle_s=5, wall_s=13)
        for t in (4, 8, 12):
            now.return_value = t
            self.assertEqual(stream.observe(update(usage={"thinking_tokens": t}))[2], "accepted")
            for n in (t, t - 1):
                self.assertNotEqual(stream.observe(update(usage={"thinking_tokens": n}))[2], "accepted")
        now.return_value = 13
        self.assertEqual(stream.watch.check()[0], "wall")
        self.assertEqual(stream.observe(update(usage={"thinking_tokens": 99}))[2], "expired")

    def test_blank_and_zero_wall_settings_leave_rolling_clock_in_force(self):
        from nestra_agent_tools import coordinate_mobile_negotiation
        for override in ("", "  ", "0", "0.0", "15"):
            with self.subTest(override=override), patch.dict(
                os.environ, NESTRA_NEGOTIATE_BUDGET_S=override, NESTRA_IDLE_TIMEOUT_S="  ",
                NESTRA_CHALLENGE_IDLE_TIMEOUT_S=" "):
                limits = []
                def review(name, stage, prompt, limit):
                    limits.append(limit)
                    return None, "quota"
                result = coordinate_mobile_negotiation(
                    topic="x", conversation_json="[]", repo_evidence="", invoke_partner=review,
                    build_canonical_plan=lambda *args: self.fail("Unexpected plan"))
                self.assertEqual(result["calls_used"], 2)
                if override == "15":
                    self.assertTrue(all(0 < n <= 15 for n in limits))
                else:
                    self.assertEqual(limits, [None, None])
                self.assertEqual(common.idle_window(), common.DEFAULT_IDLE_TIMEOUT_SECONDS)
                self.assertEqual(common.configured_seconds("NESTRA_CHALLENGE_IDLE_TIMEOUT_S", 77), 77)

    def test_settings_and_feed(self):
        with patch.dict(os.environ, NESTRA_IDLE_TIMEOUT_S="27"):
            self.assertEqual(chat.HostLLMAdapter().timeout_s, 27)
            self.assertEqual(common.RuntimeEvents.agent().watch.idle_s, 27)
            self.assertEqual(common.RuntimeEvents.agent(idle_s=0).watch.idle_s, float("inf"))
        feed = io.StringIO()
        activity = climb._CallActivity(feed, "neon", "propose")
        for reason in ("non_progress_event", "empty_payload", "expired", "duplicate_loop"):
            activity("planning", reason)
            activity("tool", reason)
        self.assertEqual((activity.count, activity.tools), (0, 0))
        self.assertEqual(len(feed.getvalue().splitlines()), 1)

    def assert_quiet_chat(self, adapter, lane, reply):
        # Connect both activity sources just like a durable chat turn. The
        # provider can keep the watchdog alive, but only the host names the lane.
        messages = []
        adapter.activity = messages.append
        envelope, status = adapter.chat_with_tools(
            message="Hello", history="", snapshot={}, redactor=chat.ns.RedactionGuard(),
            emit_activity=messages.append, polish=False,
        )
        self.assertEqual(status, "llm")
        self.assertEqual(envelope["reply"], reply)
        self.assertEqual(messages, [lane])

    def test_chat_uses_live_neon_bridge_without_exposing_private_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "agy"
            binary.write_text(f"#!{sys.executable}\n" + """
import sys, time, json
sys.stdin.read()
for n in range(10):
    print(json.dumps(dict(event='step_update', step_update=dict(
        step_type='reasoning', state='ACTIVE', text_delta='PRIVATE-'+str(n)))), flush=True)
    time.sleep(.13)
print(json.dumps(dict(event='result', result=dict(status='SUCCESS', response='done'))))
""")
            binary.chmod(0o700)
            with patch.dict(os.environ, NESTRA_AGY_BIN=str(binary), NESTRA_DEPTH="0",
                            NESTRA_CHAT_LLM_DISABLED="", NESTRA_IDLE_TIMEOUT_S=".8"):
                adapter = chat.HostLLMAdapter()
                adapter._conversation_role = "neon"
                self.assert_quiet_chat(adapter, "Review", "done")

    def test_custom_chat_strips_progress_from_reply(self):
        argv = [sys.executable, "-c", """print('{"nestra_progress":"private marker"}');print('answer')"""]
        with patch.dict(os.environ, NESTRA_CHAT_LLM_ARGV=json.dumps(argv), NESTRA_CHAT_LLM_DISABLED=""):
            self.assert_quiet_chat(chat.HostLLMAdapter(), "Chat", "answer")

    def test_silence_after_last_signal(self):
        result = runner._run_bounded_argv([sys.executable, "-c", """
import time
for i in range(4):
    print('{"nestra_progress":"step %d"}' % i, flush=True)
    time.sleep(.15)
time.sleep(5)
"""], cwd=None, env=os.environ.copy(), timeout_seconds=4, idle_timeout_seconds=.55)
        self.assertEqual(result.timeout_kind, "idle")
        self.assertGreaterEqual(result.elapsed_s, .98)
