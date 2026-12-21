"""Opt-in native AX probe on a disposable NSButton. Never requests a privacy grant."""
from pathlib import Path
import plistlib
import select
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "skill" / "scripts"))
import nestra_ax as ax
from nestra_secrets import RedactionGuard


@unittest.skipUnless(sys.platform == "darwin", "Needs an interactive Mac desktop and Swift")
class MacSessionSmoke(unittest.TestCase):
    def test_native_counter(self):
        with tempfile.TemporaryDirectory() as tmp:
            contents = Path(tmp) / "PaperSample.app/Contents"
            executable = contents / "MacOS/PaperSample"
            executable.parent.mkdir(parents=True)
            bundle = "org.example.PaperSample"
            (contents / "Info.plist").write_bytes(plistlib.dumps({
                "CFBundleName": executable.name, "CFBundleIdentifier": bundle,
                "CFBundleExecutable": executable.name, "CFBundlePackageType": "APPL",
            }))
            subprocess.run(["xcrun", "swiftc", HERE / "fixtures/Counter.swift", "-o", executable],
                           check=True, timeout=60)
            with subprocess.Popen([executable], stdout=subprocess.PIPE) as process:
                try:
                    self.assertTrue(select.select([process.stdout], [], [], 10)[0])
                    self.assertEqual(process.stdout.readline(), b"READY\n")
                    native = ax._Native()
                    identity, name, _ = native.identity(process.pid)
                    self.assertEqual(identity, bundle)
                    app = ax.Application(dict(pid=process.pid, bundle=bundle, name=name), RedactionGuard())
                    if not native.trusted():
                        with self.assertRaisesRegex(ValueError, "^accessibility_required$"):
                            app.observe()
                        self.skipTest("Denial confirmed. Native press unverified without Accessibility.")
                    button, = [e for e in app.observe()["elements"]
                               if e["label"] == "Increment" and "press" in e["ops"]]
                    action = dict(op="press", id=button["id"])
                    self.assertIn("Increment", app.prepare(action))
                    app.execute(action)
                    until = time.monotonic() + 2
                    while time.monotonic() < until:
                        if any(e["label"] == "Done" for e in app.observe()["elements"]):
                            return
                        time.sleep(.05)
                    self.fail("Counter failed to change after pressing the button")
                finally:
                    if process.poll() is None:
                        process.terminate()


if __name__ == "__main__":
    unittest.main(verbosity=2)
