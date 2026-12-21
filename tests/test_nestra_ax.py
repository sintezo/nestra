"""AX tests never inspect another process, even on an already trusted Mac."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill" / "scripts"))
import nestra_ax as ax
from nestra_secrets import RedactionGuard


PID = 2147483646
SELECTION = dict(pid=PID, bundle="org.example.Paper", name="Advisory")
GUARD = RedactionGuard(["sensitive-content"])


class Element:
    def __init__(self, role, title="", *children, actions=(), writable=False, **attrs):
        self.pid = PID
        self.children = list(children)
        self.attrs = dict(AXRole=role, AXTitle=title, AXEnabled=True)
        self.attrs.update(attrs)
        self.actions = actions
        self.writable = writable
        self.reads = []


class SyntheticApp:
    def __init__(self):
        self.identity_data = (SELECTION["bundle"], "Paper", (123, 456))
        self.permission = True
        self.button = Element("AXButton", "Next", actions=("AXPress",), AXIdentifier="next")
        self.field = Element("AXTextField", "Find", writable=True, AXValue="old text")
        self.scroll = Element("AXScrollBar", actions=("AXDecrement", "AXIncrement"),
                              AXOrientation="AXVerticalOrientation", AXValue=0.25)
        self.group = Element("AXGroup", "Editor", self.button, self.field, self.scroll)
        self.main = Element("AXWindow", "Document", self.group)
        self.operations = []
        self.visits = []
        self.queries = []

    def trusted(self):
        return self.permission

    def identity(self, pid):
        assert pid == PID
        self.queries.append("identity")
        return self.identity_data

    def window(self, pid):
        assert pid == PID
        self.queries.append("window")
        return self.main

    def check(self, element, pid):
        assert pid == PID
        self.visits.append(element)
        if element.pid != PID:
            raise ValueError("target_changed")

    def attr(self, element, key):
        element.reads.append(key)
        return element.attrs.get(key)

    def actions(self, element):
        return element.actions

    def settable(self, element):
        return element.writable

    def children(self, element, start, count):
        assert 0 < count <= ax._CHILDREN
        return element.children[start:start + count]

    def perform(self, element, name, value):
        self.operations.append((element, name, value))


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.api = SyntheticApp()
        factory = patch.object(ax, "_Native", return_value=self.api)
        self.addCleanup(factory.stop)
        self.factory = factory.start()
        self.app = ax.Application(dict(SELECTION), GUARD)
        self.factory.assert_not_called()

    def observe(self):
        view = self.app.observe()
        self.assertEqual(view["name"], "Paper")
        self.assertNotIn("old text", json.dumps(view))
        return {item["role"]: item for item in view["elements"]}

    def press(self):
        return dict(op="press", id=self.observe()["AXButton"]["id"])

    def test_selection_validation_before_loading_frameworks(self):
        for bad in [None, {}, dict(SELECTION, more=True), dict(SELECTION, pid=True),
                    dict(SELECTION, pid=os.getpid()), dict(SELECTION, pid=0),
                    dict(SELECTION, pid=2**31), dict(SELECTION, bundle=""),
                    dict(SELECTION, name=""), dict(SELECTION, name="Any\nLabel"),
                    dict(SELECTION, bundle="com.💡"), dict(SELECTION, bundle="com.foo;ls")]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ax.Application(bad, GUARD)
        for bundle in ("com.apple.systempreferences", "dev.nestra.desktop", "com.apple.Terminal",
                       "com.googlecode.iterm2", "com.apple.keychainaccess", "com.agilebits.onepassword7",
                       "com.apple.PasswordManager", "com.bitwarden.desktop", "com.apple.ScriptEditor2",
                       "com.mitchellh.ghostty", "com.apple.securityagent", "dev.warp.Warp-Stable"):
            with self.subTest(bundle=bundle), self.assertRaises(ValueError):
                ax.Application(dict(SELECTION, bundle=bundle), GUARD)
        self.factory.assert_not_called()

    def test_refuse_real_name_or_bundle_before_window(self):
        for bundle, name in [("org.other.Paper", "Paper"), (SELECTION["bundle"], "System Settings"),
                             (SELECTION["bundle"], "Terminal"), (SELECTION["bundle"], "1Password"),
                             (SELECTION["bundle"], "sensitive-content")]:
            self.api.identity_data = bundle, name, (12, 4)
            with self.assertRaisesRegex(ValueError, "target_changed"):
                self.app.observe()
            self.assertNotIn("window", self.api.queries)

    def test_no_permission_no_application_query(self):
        self.api.permission = False
        with self.assertRaisesRegex(ValueError, "^accessibility_required$"):
            self.app.observe()
        self.assertFalse(self.api.queries)

    def test_press_and_scroll_through_advertised_actions_only(self):
        for role, op, args, expected, target in [
                ("AXButton", "press", {}, "AXPress", self.api.button),
                ("AXScrollBar", "scroll", {"value": "up"}, "AXDecrement", self.api.scroll),
                ("AXScrollBar", "scroll", {"value": "down"}, "AXIncrement", self.api.scroll)]:
            view = self.observe()[role]
            self.assertEqual(view["ops"], [op])
            proposal = dict(op=op, id=view["id"], **args)
            detail = self.app.prepare(proposal)
            for s in ("Paper", SELECTION["bundle"], str(PID), "Document", "Editor", role, expected):
                self.assertIn(s, detail)
            self.assertNotIn("Advisory", detail)
            self.assertIn(args.get("value", "Press"), detail)
            self.assertEqual(self.app.execute(proposal), dict(op=op, id=view["id"], performed=True))
            self.assertEqual(self.api.operations.pop(), (target, expected, args.get("value")))
            with self.assertRaises(ValueError):
                self.app.execute(proposal)
            self.assertFalse(self.api.operations)
        self.api.scroll.attrs.update(AXOrientation="AXHorizontalOrientation")
        self.api.group.attrs.update(AXRole="AXScrollArea")
        self.api.group.actions = ("AXScrollDownByPage", "unsupported")
        view = self.observe()
        self.assertNotIn("AXScrollBar", view)
        self.assertEqual(view["AXScrollArea"]["directions"], ["down"])
        action = dict(op="scroll", id=view["AXScrollArea"]["id"], value="down")
        with self.assertRaises(ValueError):
            self.app.prepare(dict(action, value="up"))
        self.app.prepare(action)
        self.app.execute(action)
        self.assertEqual(self.api.operations, [(self.api.group, "AXScrollDownByPage", "down")])

    def test_stop_during_final_revalidation(self):
        view = self.observe()["AXButton"]
        proposal = dict(op="press", id=view["id"])
        self.app.prepare(proposal)
        with self.assertRaises(InterruptedError):
            self.app.execute(proposal, stopped=lambda: True)
        self.assertFalse(self.api.operations)
        with self.assertRaises(ValueError):
            self.app.execute(proposal)

    def test_exact_unicode_value_and_no_old_text_in_approval(self):
        value = '  Łódź "café" 🗒  '
        proposal = dict(op="set_value", id=self.observe()["AXTextField"]["id"], value=value)
        detail = self.app.prepare(proposal)
        self.assertFalse(self.api.operations)
        self.assertNotIn("old text", detail)
        self.assertEqual(json.loads(detail.splitlines()[-2].split(" → ", 1)[1]), value)
        self.app.execute(dict(proposal))
        self.assertEqual(self.api.operations, [(self.api.field, "AXValue", value)])

    def test_reject_unsafe_or_malformed_requests(self):
        view = self.observe()
        btn, field = view["AXButton"]["id"], view["AXTextField"]["id"]
        proposal = dict(op="press", id=btn)
        for bad in [None, "", [], {}, dict(proposal, id=True), dict(proposal, id=float(btn)),
                    dict(proposal, id=-1), dict(proposal, id=field), dict(proposal, value=None),
                    dict(proposal, x=1, y=2), dict(proposal, op="AXPress"), dict(proposal, op=[]),
                    dict(proposal, op="scroll", value="up"), dict(proposal, op="scroll", value=12),
                    dict(proposal, op="set_value"), dict(proposal, op="set_value", value="hello")]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.app.prepare(bad)
        for value in (True, [], "", "   ", "a"*1025, "a\x00b", "bad\nline", "a\u202eb",
                      "a\ud83d", "sensitive-content", "my password"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.app.prepare(dict(op="set_value", id=field, value=value))
        self.assertFalse(self.api.operations)

    def test_private_ancestry_secure_metadata_and_redaction(self):
        secret = Element("AXStaticText", AXValue="should never be read")
        hidden = [
            Element("AXTextField", "Find", writable=True, AXSubrole="AXSecureTextField"),
            Element("AXTextField", "Find", writable=True, AXProtectedContent=True),
            Element("AXTextField", "Find", writable=True, AXPlaceholderValue="API key"),
            Element("AXTextField", "Find", writable=True, AXDescription="PIN"),
            Element("AXTextField", "Find", writable=True, AXIdentifier="otpField"),
            Element("AXTextField", "Find", writable=True, AXHelp="one-time code"),
            Element("AXTextField", "Find", writable=True, AXIdentifier="passwordField"),
            Element("AXTextArea", "Notes", writable=True, AXNumberOfCharacters=99999.0),
            Element("AXTextArea", "Notes", writable=True),
            Element("AXTextField", "sensitive-content", writable=True),
            Element("AXGroup", "Unlock vault", secret),
            Element("AXUnknown", "Anything", secret)]
        for node in hidden:
            node.attrs["AXValue"] = "untouchable"
        self.api.group.children = hidden + [
            Element("AXStaticText", AXValue="sensitive-content"),
            Element("AXStaticText", AXValue="Ready"),
            Element("AXButton", "Delete", actions=("AXPress",)),
            Element("AXButton", "Allow", actions=("AXPress",)),
            Element("AXButton", "Next", actions=("AXPress",), AXEnabled=False)]
        view = self.app.observe()
        self.assertNotIn(secret, self.api.visits)
        for element in hidden:
            self.assertNotIn("AXValue", element.reads)
        self.assertFalse(any(item["ops"] for item in view["elements"]))
        self.assertEqual([x["label"] for x in view["elements"]],
                         ["Document", "Editor", "Ready", "Delete", "Allow", "Next"])

    def test_stale_before_approval_and_single_use_after_changed_request(self):
        action = self.press()
        self.api.button.attrs["AXTitle"] = "Other"
        with self.assertRaisesRegex(ValueError, "target_changed"):
            self.app.prepare(action)
        action = dict(op="set_value", id=self.observe()["AXTextField"]["id"], value="proposed")
        self.app.prepare(action)
        original = dict(action)
        action["value"] = "changed"
        with self.assertRaisesRegex(ValueError, "target_changed"):
            self.app.execute(action)
        with self.assertRaises(ValueError):
            self.app.execute(original)
        self.assertFalse(self.api.operations)

    def test_reobserve_invalidates_prior_ids_and_pending(self):
        old = self.press()
        with self.assertRaises(ValueError):
            self.app.execute(old)
        old = self.press()
        self.app.prepare(old)
        new = self.press()
        self.assertNotEqual(new, old)
        with self.assertRaises(ValueError):
            self.app.prepare(old)
        with self.assertRaises(ValueError):
            self.app.execute(old)
        self.assertFalse(self.api.operations)

    def test_reject_drift_between_approval_and_dispatch(self):
        for mutation in (
                lambda a: a.main.attrs.update(AXTitle="Another document"),
                lambda a: setattr(a, "main", Element("AXWindow", "Document", a.group)),
                lambda a: a.group.attrs.update(AXTitle="Different editor"),
                lambda a: a.group.attrs.update(AXProtectedContent=True),
                lambda a: a.group.children.reverse(),
                lambda a: a.group.children.clear(),
                lambda a: a.group.children.__setitem__(0, Element(
                    "AXButton", "Next", actions=("AXPress",), AXIdentifier="next")),
                lambda a: a.button.attrs.update(AXTitle="Finish"),
                lambda a: a.button.attrs.update(AXIdentifier="different"),
                lambda a: a.button.attrs.update(AXDescription="password"),
                lambda a: a.button.attrs.update(AXEnabled=False),
                lambda a: setattr(a.button, "actions", ()),
                lambda a: setattr(a.button, "pid", 999),
                lambda a: setattr(a, "identity_data", (SELECTION["bundle"], "Paper", (123, 457))),
                lambda a: setattr(a, "identity_data", ("org.other.example", "Paper", (123, 456))),
                lambda a: setattr(a, "identity_data", (SELECTION["bundle"], "Other", (123, 456)))):
            with self.subTest(line=mutation.__code__.co_firstlineno):
                self.api.__init__()
                action = self.press()
                self.app.prepare(action)
                mutation(self.api)
                with self.assertRaisesRegex(ValueError, "target_changed"):
                    self.app.execute(action)
                self.assertFalse(self.api.operations)

    def test_field_and_scroll_state_drift(self):
        for role, op, value, element, changed in (
                ("AXTextField", "set_value", "new", self.api.field, {"AXValue": "changed"}),
                ("AXTextField", "set_value", "new", self.api.field, {"AXSubrole": "AXSecureTextField"}),
                ("AXScrollBar", "scroll", "down", self.api.scroll, {"AXValue": 0.9})):
            action = dict(op=op, id=self.observe()[role]["id"], value=value)
            self.app.prepare(action)
            element.attrs.update(changed)
            with self.assertRaisesRegex(ValueError, "target_changed"):
                self.app.execute(action)
            self.assertFalse(self.api.operations)

    def test_denied_reobservation_revokes_prior_paths(self):
        action = self.press()
        self.app.prepare(action)
        self.api.permission = False
        with self.assertRaisesRegex(ValueError, "accessibility_required"):
            self.app.observe()
        self.api.permission = True
        with self.assertRaisesRegex(ValueError, "target_changed"):
            self.app.execute(action)
        self.assertFalse(self.api.operations)

    def test_recheck_trust_at_dispatch_and_never_retry_on_error(self):
        action = self.press()
        self.app.prepare(action)
        with patch.object(self.api, "trusted", side_effect=[True, False]):
            with self.assertRaisesRegex(ValueError, "accessibility_required"):
                self.app.execute(action)
        self.assertFalse(self.api.operations)
        action = self.press()
        self.app.prepare(action)
        with patch.object(self.api, "perform", side_effect=ValueError("action_unconfirmed")) as attempt:
            for _ in range(2):
                with self.assertRaises(ValueError):
                    self.app.execute(action)
            attempt.assert_called_once()

    def test_foreign_element_never_read(self):
        self.api.group.pid = 100
        with self.assertRaisesRegex(ValueError, "target_changed"):
            self.app.observe()
        self.assertFalse(self.api.group.reads)

    def test_bounded_tree_cycles_and_deadline(self):
        self.api.group.children = [self.api.group] * 100
        self.app.observe()
        self.assertEqual(len(self.api.visits), ax._NODES)
        self.api.visits.clear()
        self.api.group.children = [self.api.group]
        self.app.observe()
        self.assertEqual(len(self.api.visits), ax._DEPTH)
        with patch.object(ax.time, "monotonic", side_effect=[0, 0, 0, 20]):
            with self.assertRaisesRegex(ValueError, "accessibility_timeout"):
                self.app.observe()


class NativeTests(unittest.TestCase):
    def test_regular_running_app_owned_by_this_user_only(self):
        # Exercise the native adapter with no AppKit or process calls.
        n = object.__new__(ax._Native)
        n.pool, n.drain = Mock(return_value=123), Mock()
        n.app_class = object()
        n.selector = lambda s: s
        n.running = Mock(return_value=object())
        n.pid, n.policy, n.terminated = Mock(return_value=PID), Mock(return_value=0), Mock(return_value=False)
        n.object = lambda app, key: {b"bundleIdentifier": SELECTION["bundle"], b"localizedName": "Paper"}[key]
        n._text = lambda s: s

        def kernel(pid, flavor, offset, pointer, size):
            self.assertEqual((pid, flavor, offset, size), (PID, 3, 0, 136))
            info = ax.C.cast(pointer, ax.C.POINTER(ax._BSDInfo)).contents
            info.uid, info.pid, info.seconds, info.micros = os.getuid(), pid, 33, 99
            return size

        n.proc_info = kernel
        self.assertEqual(n.identity(PID), (SELECTION["bundle"], "Paper", (33, 99)))
        for name, result in [("running", None), ("pid", PID-1), ("policy", 1), ("policy", 2),
                             ("terminated", True), ("proc_info", 0), ("proc_info", 136)]:
            with self.subTest(name=name), patch.object(n, name, return_value=result):
                with self.assertRaisesRegex(ValueError, "target_changed"):
                    n.identity(PID)
        self.assertEqual(n.pool.call_count, n.drain.call_count)
        n.drain.assert_called_with(123)

    def test_native_dispatch_uses_only_exact_semantic_action(self):
        n = object.__new__(ax._Native)
        n._str = lambda s: s
        n.action, n.set_value = Mock(return_value=0), Mock(return_value=0)
        element = object()
        n.perform(element, "AXValue", "new")
        n.set_value.assert_called_once_with(element, "AXValue", "new")
        n.action.assert_not_called()
        n.perform(element, "AXIncrement", "down")
        n.action.assert_called_once_with(element, "AXIncrement")
        for code, error in [(-25211, "accessibility_required"), (-25204, "action_unconfirmed")]:
            n.action.return_value = code
            with self.assertRaisesRegex(ValueError, error):
                n.perform(element, "AXPress", None)
        self.assertEqual(n.action.call_count, 3)

    def test_unsupported_platform(self):
        with patch.object(ax.sys, "platform", "linux"):
            with self.assertRaisesRegex(ValueError, "accessibility_unavailable"):
                ax.Application(SELECTION, GUARD).observe()

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_native_strings_and_permission_only(self):
        native = ax._Native()
        sample = "Łódź 🗒"
        self.assertEqual(native._text(native._str(sample)), sample)
        self.assertEqual(native._str(sample), native._str(sample))
        self.assertNotEqual(native._str(sample), native._str("different"))
        self.assertEqual(ax.C.sizeof(ax._BSDInfo), 136)
        if not native.trusted():
            with patch.object(ax, "_Native", return_value=native), \
                    patch.object(native, "identity", side_effect=AssertionError("unexpected app read")):
                with self.assertRaisesRegex(ValueError, "^accessibility_required$"):
                    ax.Application(SELECTION, GUARD).observe()


if __name__ == "__main__":
    unittest.main()
