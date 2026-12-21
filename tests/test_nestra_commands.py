"""Owner-approved command boundaries. Only disposable inputs, never launch Finder."""
import shlex
import os
from pathlib import Path
import signal
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill" / "scripts"))
import nestra_commands as commands
from nestra_computer import Folder
from nestra_secrets import RedactionGuard


def run_action(*tail):
    return {"op": "run", "argv": ["python3", "-m", *tail]}


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        auth = base / "state"
        auth.mkdir()
        self.root = base / "project"
        self.root.mkdir()
        info = self.root.stat()
        selection = dict(path=str(self.root), device=info.st_dev, inode=info.st_ino, access="read")
        self.folder = Folder(selection, auth, RedactionGuard(["private-value"]))
        self.test_file = self.root / "test_sample.py"
        self.test_file.write_text("pass\n")

    def command(self, action, stopped=lambda: False):
        return commands.Command(self.folder, action, stopped)

    def test_unsupported_platform_and_missing_runtime_never_launch(self):
        with patch.object(commands.subprocess, "Popen") as launch:
            with patch.object(commands.sys, "platform", "linux"):
                for action in (run_action("unittest"), {"op": "reveal", "path": "."}):
                    with self.assertRaises(ValueError):
                        self.command(action).prepare()
            with patch.object(commands.sys, "platform", "darwin"), patch.object(commands.os, "access", return_value=False):
                with self.assertRaises(ValueError):
                    self.command(run_action("unittest")).prepare()
            launch.assert_not_called()

    @patch.object(commands.sys, "platform", "darwin")
    @patch.object(commands, "_runtime", return_value=("runtime", "exe"))
    def test_strict_shapes_and_relative_targets(self, _):
        for bad in (None, {}, {"op": "run", "argv": "python3 -m unittest"},
                    {"op": "run", "argv": ["sh", "-c", "true"]},
                    {"op": "run", "argv": ["python3", "-c", "pass"]},
                    dict(run_action("unittest"), cwd="/"), run_action("unittest", None),
                    run_action("unittest", "discover", "-s", "/"), run_action("pip"),
                    run_action("py_compile", "../other.py"), run_action("py_compile", "-x.py"),
                    run_action("py_compile", str(self.test_file)), run_action("compileall", "/"),
                    {"op": "reveal", "path": "../state"}, {"op": "reveal", "path": ".", "open": True}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.command(bad).prepare()

    @patch.object(commands.sys, "platform", "darwin")
    @patch.object(commands, "_runtime", return_value=("runtime", "exe"))
    def test_approval_is_bound_to_exact_action_sources_and_scope(self, _):
        with patch.object(commands.subprocess, "Popen") as launch:
            for change in ("argv", "source", "addition", "expiry", "folder"):
                action = run_action("unittest")
                with self.subTest(change=change), self.command(action) as cmd:
                    _, detail = cmd.prepare()
                    self.assertEqual(shlex.split(detail.splitlines()[0]), action["argv"])
                    self.assertIn(str(self.root), detail)
                    if change == "argv":
                        action["argv"][2:] = ["compileall", "."]
                    if change == "source":
                        self.test_file.write_text("# changed")
                    if change == "addition":
                        (self.root / "more.py").write_text("pass")
                    if change == "expiry":
                        self.folder.expiry = 0
                    if change == "folder":
                        self.root.rename(self.root.with_name("moved"))
                        self.root.mkdir()
                    with self.assertRaises(ValueError):
                        cmd.execute()
                    self.folder.expiry = time.monotonic() + 60
                    with self.assertRaises(ValueError):
                        cmd.execute()
            launch.assert_not_called()

    @patch.object(commands.sys, "platform", "darwin")
    @patch.object(commands, "_runtime", return_value=("runtime", "exe"))
    def test_unprepared_cancelled_closed_and_over_budget(self, _):
        with self.assertRaises(ValueError):
            commands.Command(None, run_action("unittest"), lambda: False).prepare()
        with self.assertRaises(InterruptedError):
            self.command(run_action("unittest"), lambda: True).prepare()
        with self.command(run_action("unittest")) as cmd:
            with self.assertRaises(ValueError):
                cmd.execute()
            cmd.prepare()
        with self.assertRaises(ValueError):
            cmd.execute()
        with patch.object(commands, "_MAX_BYTES", 1), self.assertRaises(ValueError):
            self.command(run_action("unittest")).prepare()

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS file-ID paths")
    @patch.object(commands, "_run", return_value=(0, ""))
    def test_finder_is_separate_and_revalidates_identity(self, launch):
        for name in (".", self.test_file.name):
            item = self.root / name
            info = item.stat()
            with self.command({"op": "reveal", "path": name}) as cmd:
                self.assertEqual(cmd.prepare(), ("Reveal in Finder", str(item)))
                launch.assert_not_called()
                self.assertEqual(cmd.execute(), {"exit_code": 0})
                self.assertEqual(launch.call_args.args[0],
                                 ["/usr/bin/open", "-R", f"/.vol/{info.st_dev}/{info.st_ino}"])
                with self.assertRaises(ValueError):
                    cmd.execute()
            launch.reset_mock()
        with self.command({"op": "reveal", "path": self.test_file.name}) as cmd:
            cmd.prepare()
            self.test_file.unlink()
            self.test_file.symlink_to(self.root.parent / "state")
            with self.assertRaises(ValueError):
                cmd.execute()
        launch.assert_not_called()

    def sandbox(self, *tail, stopped=lambda: False):
        with self.command(run_action(*tail), stopped) as cmd:
            cmd.prepare()
            result = cmd.execute()
            with self.assertRaises(ValueError):
                cmd.execute()
            return result

    @unittest.skipUnless(sys.platform == "darwin", "Requires Mac Seatbelt")
    def test_actual_sandbox_filtered_copy_no_user_access_no_network(self):
        outside = self.root.parent / "other.py"
        outside.write_text("pass")
        (self.root / "link.py").symlink_to(outside)
        os.link(outside, self.root / "hard.py")
        (self.root / "alias").symlink_to(self.root.parent)
        for name, value in (("credentials.py", "pass"), ("blocked.py", "private-value"),
                            (".env", "hidden"), (".hidden.py", "pass"), ("big.py", " " * 65537),
                            ("binary.py", "a\0b"), ("notes.txt", "ordinary")):
            (self.root / name).write_text(value)
        (self.root / "lib").mkdir()
        (self.root / "lib" / "maths.py").write_text("answer = 42")
        self.test_file.write_text(f"""
import os, socket, unittest
from lib.maths import answer
class Boundaries(unittest.TestCase):
    def test_isolated(self):
        self.assertEqual(answer, 42)
        self.assertEqual(set(os.listdir('.')), {{'test_sample.py', 'lib'}})
        self.assertEqual(os.environ['HOME'], os.getcwd())
        self.assertNotIn('INHERITED_VALUE', os.environ)
        for path in ({str(outside)!r}, {str(self.test_file)!r}):
            with self.assertRaises(PermissionError):
                open(path).close()
            with self.assertRaises(PermissionError):
                open(path, 'a').close()
        with self.assertRaises(PermissionError):
            open('scratch-write', 'w').close()
        with self.assertRaises(PermissionError):
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
        with self.assertRaises(PermissionError):
            if os.fork() == 0:
                os._exit(1)
        print('private-' + 'value')
""")
        with patch.dict(os.environ, INHERITED_VALUE="private-value"):
            result = self.sandbox("unittest", "discover")
        self.assertEqual(result["exit_code"], 0, result)
        self.assertIn("Ran 1 test", result["output"])
        self.assertNotIn("private-value", result["output"])
        self.assertNotIn(".nestra-", result["output"])

    @unittest.skipUnless(sys.platform == "darwin", "Requires Mac Seatbelt")
    def test_explicit_tests_directory_and_failure_exit(self):
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_nested.py").write_text(
            "import unittest\nclass Test(unittest.TestCase):\n"
            "    def test_nested(self): self.fail('expected failure')\n")
        result = self.sandbox("unittest", "discover", "-s", "tests")
        self.assertNotEqual(result["exit_code"], 0, result)
        self.assertIn("Ran 1 test", result["output"])
        self.assertIn("AssertionError: expected failure", result["output"])

    @unittest.skipUnless(sys.platform == "darwin", "Requires Mac Seatbelt")
    def test_actual_compilers_no_original_changes_no_execution(self):
        self.test_file.write_text("raise RuntimeError('must never execute')")
        for tail in (("py_compile", self.test_file.name), ("compileall", ".")):
            result = self.sandbox(*tail)
            self.assertEqual(result["exit_code"], 0, result)
        self.test_file.write_text("def broken(")
        self.assertNotEqual(self.sandbox("py_compile", self.test_file.name)["exit_code"], 0)
        self.assertEqual(list(self.root.iterdir()), [self.test_file])

    @unittest.skipUnless(sys.platform == "darwin", "Requires Mac Seatbelt")
    def test_actual_output_flood_timeout_stop_reap_and_cleanup(self):
        for reason in ("output", "timeout", "stop"):
            self.test_file.write_text("import os\n" + (
                "while True: os.write(2, b'x' * 8192)" if reason == "output" else
                "os.close(1)\nos.close(2)\nwhile True: pass"))
            spawned = []
            popen = commands.subprocess.Popen

            def launch(*args, **kwargs):
                child = popen(*args, **kwargs)
                spawned.append((child, Path(kwargs["cwd"]), time.monotonic()))
                return child

            def stopped():
                return reason == "stop" and bool(spawned) and time.monotonic() - spawned[0][2] > 0.15

            with self.subTest(reason=reason), patch.object(commands, "_TIMEOUT", 0.45 if reason == "timeout" else 3), \
                    patch.object(commands.subprocess, "Popen", side_effect=launch), \
                    patch.object(commands.os, "killpg", wraps=os.killpg) as kill:
                if reason == "stop":
                    with self.assertRaises(InterruptedError):
                        self.sandbox("unittest", stopped=stopped)
                else:
                    with self.assertRaisesRegex(ValueError, "command_" + reason):
                        self.sandbox("unittest", stopped=stopped)
                child, scratch, _ = spawned[0]
                kill.assert_called_once_with(child.pid, signal.SIGKILL)
                self.assertEqual(child.returncode, -signal.SIGKILL)
                self.assertFalse(scratch.exists())


if __name__ == "__main__":
    unittest.main()
