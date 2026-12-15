from __future__ import annotations

import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skill" / "scripts"
VERIFY_SCRIPT = SCRIPTS_DIR / "verify_delivery.py"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import verify_delivery as vd  # noqa: E402


class _ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


def _start_route_server(
    routes: dict[str, tuple[int, str, str]],
    reject_localhost_host: bool = False,
    delay_seconds: float = 0.0,
):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if delay_seconds > 0:
                time.sleep(delay_seconds)
            host_hdr = (self.headers.get("Host") or "").lower()
            if reject_localhost_host and host_hdr.startswith("localhost"):
                body = b"Local access only"
                self.send_response(403)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            path = self.path.split("?", 1)[0]
            if path in routes:
                status, ctype, text = routes[path]
            else:
                status, ctype, text = 404, "text/plain; charset=utf-8", "Not found"
            body = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = _ThreadingServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return server, port


def _playwright_chromium_ready() -> bool:
    if not shutil.which("node"):
        return False
    pw_paths = vd._find_local_playwright_node_paths(REPO_ROOT)
    if not pw_paths:
        return False
    env = os.environ.copy()
    existing_np = env.get("NODE_PATH", "")
    env["NODE_PATH"] = os.pathsep.join(pw_paths + ([existing_np] if existing_np else []))
    probe = (
        "const pw = (() => { for (const n of ['playwright','playwright-core','@playwright/test']) "
        "{ try { const m = require(n); if (m && m.chromium) return m; } catch {} } return null; })();"
        "if (!pw) process.exit(2);"
        "pw.chromium.launch({headless:true}).then(b => b.close()).then(() => process.exit(0)).catch(() => process.exit(3));"
    )
    proc = subprocess.run([shutil.which("node"), "-e", probe], env=env, capture_output=True, text=True, timeout=15)
    return proc.returncode == 0


class TestLivingEyesUnit(unittest.TestCase):
    def test_validate_url_and_viewport(self) -> None:
        self.assertEqual(vd._parse_viewport("desktop"), (1440, 900))
        self.assertEqual(vd._parse_viewport("mobile"), (390, 844))
        self.assertEqual(vd._parse_viewport("1280x720"), (1280, 720))
        with self.assertRaises(ValueError):
            vd._parse_viewport("10x10")
        with self.assertRaises(ValueError):
            vd._parse_viewport("wide")

        self.assertEqual(vd._validate_eyes_url("http://localhost:4531/app"), "http://localhost:4531/app")
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "ftp://example.com", "http://localhost\nfoo"):
            with self.assertRaises(ValueError):
                vd._validate_eyes_url(bad)

    def test_rejects_symlink_screenshot_and_entry_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            real = t / "real.png"
            real.write_bytes(b"x")
            link = t / "link.png"
            link.symlink_to(real)
            with self.assertRaises(ValueError):
                vd.run_living_eyes(url="http://localhost:9999/", screenshot_path=link)

            web_dir = t / "site"
            web_dir.mkdir()
            (web_dir / "index.html").write_text("<html><body>Hello world</body></html>", encoding="utf-8")
            with self.assertRaises(ValueError):
                vd.run_living_eyes(target_path=web_dir, entry="../secret.html")

    def test_playwright_discovery_supports_playwright_core_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            nm = Path(tmp) / "node_modules"
            (nm / "playwright-core").mkdir(parents=True)
            old = os.environ.get("NESTRA_PLAYWRIGHT_NODE_PATH")
            os.environ["NESTRA_PLAYWRIGHT_NODE_PATH"] = str(nm)
            try:
                found = vd._find_local_playwright_node_paths(Path(tmp))
                self.assertIn(str(nm.resolve()), found)
            finally:
                if old is None:
                    os.environ.pop("NESTRA_PLAYWRIGHT_NODE_PATH", None)
                else:
                    os.environ["NESTRA_PLAYWRIGHT_NODE_PATH"] = old

    def test_missing_playwright_returns_honest_unverified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env.pop("NODE_PATH", None)
            env.pop("NESTRA_PLAYWRIGHT_NODE_PATH", None)
            # Point HOME to empty temp dir so ~/.npm/_npx is not searched
            env["HOME"] = tmp
            # Ensure global paths do not interfere by mocking inside subprocess using isolated PATH/no node
            env["PATH"] = "/usr/bin:/bin"
            proc = subprocess.run(
                [sys.executable, str(VERIFY_SCRIPT), "eyes", "--url", "http://localhost:1/", "--json"],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, vd.EXIT_UNVERIFIED, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["verdict"], "UNVERIFIED")
            self.assertFalse(report["runtime_executed"])

    def test_cli_target_has_zero_living_eyes_overhead(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            app = t / "cli_tool.py"
            app.write_text("import sys; print('OK:' + sys.argv[1])\n", encoding="utf-8")
            session_dir = t / "session"
            report = vd.run_verification(
                target_type="cli",
                target_path=app,
                acceptance="Running cli_tool.py hello prints OK:hello",
                session_dir=session_dir,
                probe_argv=[sys.executable, "-c", f"import subprocess,sys; out=subprocess.check_output([sys.executable,{str(app)!r},'hello'],text=True); assert out.strip()=='OK:hello'"],
            )
            self.assertEqual(report["verdict"], "PASS")
            self.assertNotIn("mode", report)

    def test_png_structural_validator_rejects_nine_byte_stub_and_no_idat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "stub.png"
            stub.write_bytes(vd._PNG_MAGIC + b"x")
            self.assertFalse(vd._is_valid_png_file(stub))

            # 45-byte PNG with valid IHDR + IEND but zero IDAT chunks must fail
            import struct
            ihdr_data = struct.pack(">IIBBBBB", 10, 10, 8, 2, 0, 0, 0)
            ihdr = struct.pack(">I4s", 13, b"IHDR") + ihdr_data + b"\x00\x00\x00\x00"
            iend = struct.pack(">I4s", 0, b"IEND") + b"\x00\x00\x00\x00"
            no_idat = Path(tmp) / "no_idat.png"
            no_idat.write_bytes(vd._PNG_MAGIC + ihdr + iend)
            self.assertEqual(no_idat.stat().st_size, 45)
            self.assertFalse(vd._is_valid_png_file(no_idat))

    def test_directory_without_index_rejected_for_entry_dot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / "site"
            site.mkdir()
            (site / "sample.txt").write_text("just text", encoding="utf-8")
            with self.assertRaises(FileNotFoundError):
                vd.run_living_eyes(target_path=site, entry=".")

    def test_untrusted_static_target_node_modules_excluded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / "site"
            (site / "node_modules" / "playwright").mkdir(parents=True)
            (site / "node_modules" / "playwright" / "index.js").write_text("throw new Error('hijacked');", encoding="utf-8")
            chosen, _ = vd._resolve_trusted_playwright_module(site, include_workspace=False)
            if chosen is not None:
                self.assertNotIn(str(site.resolve()), chosen)


class TestLivingEyesFiveFaultGate(unittest.TestCase):
    """v0.5.2 release gate: 5/5 injected access/UI faults detected + 1 valid control app passes."""

    @classmethod
    def setUpClass(cls) -> None:
        if not _playwright_chromium_ready():
            raise unittest.SkipTest("Local Playwright Chromium not available in this environment")

    def test_control_valid_app_passes_with_png_screenshot(self) -> None:
        html = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Control Valid App</title>
<style>body{margin:0;font-family:sans-serif;padding:24px;max-width:900px;}</style></head>
<body>
  <h1>Pricing Calculator</h1>
  <p>Select a plan and calculate your monthly estimate.</p>
  <button id="calc" onclick="document.getElementById('out').textContent='Total: 1200 PLN'">Calculate</button>
  <div id="out">Total: 0 PLN</div>
</body></html>"""
        server, port = _start_route_server({"/": (200, "text/html; charset=utf-8", html)})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                shot = Path(tmp) / "control.png"
                report = vd.run_living_eyes(
                    url=f"http://localhost:{port}/",
                    screenshot_path=shot,
                    action_click="#calc",
                    expect_text="Total: 1200 PLN",
                )
                self.assertEqual(report["verdict"], "PASS", json.dumps(report, indent=2))
                self.assertEqual(report["faults"], [])
                self.assertTrue(report["action_executed"])
                self.assertTrue(shot.is_file())
                self.assertTrue(shot.read_bytes().startswith(vd._PNG_MAGIC))
                self.assertGreater(shot.stat().st_size, 1000)
        finally:
            server.shutdown()
            server.server_close()

    def test_fault_1_host_403_local_access_only(self) -> None:
        html = "<!doctype html><html><body><h1>Should be blocked on localhost</h1></body></html>"
        server, port = _start_route_server({"/": (200, "text/html; charset=utf-8", html)}, reject_localhost_host=True)
        try:
            report = vd.run_living_eyes(url=f"http://localhost:{port}/")
            self.assertEqual(report["verdict"], "FAIL")
            self.assertEqual(report["http_status"], 403)
            codes = {f["code"] for f in report["faults"]}
            self.assertIn("http_error", codes)
        finally:
            server.shutdown()
            server.server_close()

    def test_fault_2_blank_unrendered_page(self) -> None:
        html = "<!doctype html><html><head><title>Blank</title></head><body><div id='root'></div></body></html>"
        server, port = _start_route_server({"/": (200, "text/html; charset=utf-8", html)})
        try:
            report = vd.run_living_eyes(url=f"http://localhost:{port}/")
            self.assertEqual(report["verdict"], "FAIL")
            codes = {f["code"] for f in report["faults"]}
            self.assertIn("blank_page", codes)
        finally:
            server.shutdown()
            server.server_close()

    def test_fault_3_runtime_js_error_and_missing_asset(self) -> None:
        html = """<!doctype html><html><body>
<h1>Broken Bundle App</h1>
<p>This app has a broken script asset and an uncaught runtime exception.</p>
<script src="/missing-bundle.js"></script>
<script>window.nonExistentInitFn();</script>
</body></html>"""
        server, port = _start_route_server({"/": (200, "text/html; charset=utf-8", html)})
        try:
            report = vd.run_living_eyes(url=f"http://localhost:{port}/")
            self.assertEqual(report["verdict"], "FAIL")
            codes = {f["code"] for f in report["faults"]}
            self.assertIn("page_error", codes)
            self.assertIn("failed_asset", codes)
        finally:
            server.shutdown()
            server.server_close()

    def test_fault_4_horizontal_layout_overflow(self) -> None:
        html = """<!doctype html><html><body style="margin:0;">
<div style="width:2400px;background:#eef;padding:24px;">
  <h1>Wide Overflowing Dashboard</h1>
  <p>This layout blows past the 1440px viewport horizontally.</p>
</div></body></html>"""
        server, port = _start_route_server({"/": (200, "text/html; charset=utf-8", html)})
        try:
            report = vd.run_living_eyes(url=f"http://localhost:{port}/", viewport="desktop")
            self.assertEqual(report["verdict"], "FAIL")
            codes = {f["code"] for f in report["faults"]}
            self.assertIn("horizontal_overflow", codes)
            self.assertGreater(report["metrics"]["horizontal_overflow_px"], 500)
        finally:
            server.shutdown()
            server.server_close()

    def test_fault_5_dead_primary_action_button(self) -> None:
        html = """<!doctype html><html><body style="margin:0;padding:24px;font-family:sans-serif;">
<h1>Pretty Calculator</h1>
<p>Looks great, zero console errors, zero overflow — but the button does nothing.</p>
<button id="calc" type="button">Calculate</button>
<div id="out">Total: 0 PLN</div>
</body></html>"""
        server, port = _start_route_server({"/": (200, "text/html; charset=utf-8", html)})
        try:
            report = vd.run_living_eyes(
                url=f"http://localhost:{port}/",
                action_click="#calc",
                expect_text="Total: 1200 PLN",
            )
            self.assertEqual(report["verdict"], "FAIL")
            codes = {f["code"] for f in report["faults"]}
            self.assertIn("expect_text_missing", codes)
        finally:
            server.shutdown()
            server.server_close()

    def test_static_target_directory_mode_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / "site"
            site.mkdir()
            (site / "index.html").write_text(
                "<!doctype html><html><body><h1>Static Local Preview</h1><p>Verified cleanly via ephemeral server.</p></body></html>",
                encoding="utf-8",
            )
            shot = Path(tmp) / "static.png"
            env = os.environ.copy()
            _, pw_paths = vd._resolve_trusted_playwright_module(REPO_ROOT, include_workspace=True)
            if pw_paths:
                env["NESTRA_PLAYWRIGHT_NODE_PATH"] = os.pathsep.join(pw_paths)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(VERIFY_SCRIPT),
                    "eyes",
                    "--target",
                    str(site),
                    "--screenshot",
                    str(shot),
                    "--json",
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, vd.EXIT_PASS, proc.stderr + proc.stdout)
            report = json.loads(proc.stdout)
            self.assertEqual(report["verdict"], "PASS")
            self.assertTrue(shot.is_file())
            self.assertTrue(vd._is_valid_png_file(shot))

    def test_challenge_regression_p1_symlink_escape_hardlink_and_late_console_error(self) -> None:
        # P1 #3: symlinked file outside static target must return 403 and never leak
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            secret = t / "outside_secret.txt"
            secret.write_text("TOP_SECRET_LEAK_TOKEN", encoding="utf-8")
            site = t / "site"
            site.mkdir()
            (site / "leak.txt").symlink_to(secret)
            (site / "index.html").write_text(
                """<!doctype html><html><body><h1>Static App</h1><p id="out">Waiting for fetch...</p>
<script>fetch('/leak.txt').then(r => r.text()).then(t => { document.getElementById('out').textContent = t; });</script>
</body></html>""",
                encoding="utf-8",
            )
            report = vd.run_living_eyes(target_path=site)
            self.assertEqual(report["verdict"], "FAIL")
            self.assertNotIn("TOP_SECRET_LEAK_TOKEN", (report.get("metrics") or {}).get("text_preview", ""))
            self.assertIn("failed_asset", {f["code"] for f in report["faults"]})

        # P1 #4: hard-linked unrelated file must NOT be overwritten when writing screenshot
        html_ok = "<!doctype html><html><body><h1>Hardlink Safe</h1><p>Valid page for atomic screenshot replace.</p></body></html>"
        server, port = _start_route_server({"/": (200, "text/html; charset=utf-8", html_ok)})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                t = Path(tmp)
                victim = t / "unrelated.txt"
                victim.write_text("DO_NOT_OVERWRITE", encoding="utf-8")
                shot = t / "link.png"
                os.link(victim, shot)
                report = vd.run_living_eyes(url=f"http://localhost:{port}/", screenshot_path=shot)
                self.assertEqual(report["verdict"], "PASS")
                self.assertEqual(victim.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")
                self.assertTrue(vd._is_valid_png_file(shot))
        finally:
            server.shutdown()
            server.server_close()

        # P1 #1: late console error emitted just after initial load must never produce PASS
        html_late = """<!doctype html><html><body><h1>Late Console Error</h1><p>Triggers delayed console error.</p>
<script>setTimeout(() => console.error('late fault'), 250);</script>
</body></html>"""
        server2, port2 = _start_route_server({"/": (200, "text/html; charset=utf-8", html_late)})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                shot = Path(tmp) / "late.png"
                report = vd.run_living_eyes(url=f"http://localhost:{port2}/", screenshot_path=shot)
                self.assertEqual(report["verdict"], "FAIL")
                self.assertIn("console_error", {f["code"] for f in report["faults"]})
        finally:
            server2.shutdown()
            server2.server_close()

    def test_challenge_regression_p2_blank_canvas_opacity_minimal_ui_nav_timeout_and_unicode(self) -> None:
        # P2 #1a: untouched canvas must FAIL blank_page
        html_canvas = "<!doctype html><html><body><canvas width='300' height='200'></canvas></body></html>"
        s1, p1 = _start_route_server({"/": (200, "text/html; charset=utf-8", html_canvas)})
        try:
            r1 = vd.run_living_eyes(url=f"http://localhost:{p1}/")
            self.assertEqual(r1["verdict"], "FAIL")
            self.assertIn("blank_page", {f["code"] for f in r1["faults"]})
        finally:
            s1.shutdown()
            s1.server_close()

        # P2 #1b: opacity:0 text container must FAIL blank_page
        html_hidden = "<!doctype html><html><body><div style='opacity:0'>Lots of hidden invisible text that nobody can see on screen</div></body></html>"
        s2, p2 = _start_route_server({"/": (200, "text/html; charset=utf-8", html_hidden)})
        try:
            r2 = vd.run_living_eyes(url=f"http://localhost:{p2}/")
            self.assertEqual(r2["verdict"], "FAIL")
            self.assertIn("blank_page", {f["code"] for f in r2["faults"]})
        finally:
            s2.shutdown()
            s2.server_close()

        # P2 #2: minimal visible Save -> Saved button (<20 chars) must PASS
        html_min = """<!doctype html><html><body style="padding:24px;">
<button id="save" style="padding:12px 24px;" onclick="this.textContent='Saved'">Save</button>
</body></html>"""
        s3, p3 = _start_route_server({"/": (200, "text/html; charset=utf-8", html_min)})
        try:
            r3 = vd.run_living_eyes(url=f"http://localhost:{p3}/", action_click="#save", expect_text="Saved")
            self.assertEqual(r3["verdict"], "PASS", json.dumps(r3, indent=2))
        finally:
            s3.shutdown()
            s3.server_close()

        # P2 #3: action navigation to 404 updates final_url and http_status=404 -> FAIL http_error
        html_link = "<!doctype html><html><body><h1>Home</h1><p>Click link below to go to missing page.</p><a id='go' href='/missing'>Go</a></body></html>"
        s4, p4 = _start_route_server({"/": (200, "text/html; charset=utf-8", html_link)})
        try:
            r4 = vd.run_living_eyes(url=f"http://localhost:{p4}/", action_click="#go")
            self.assertEqual(r4["verdict"], "FAIL")
            self.assertEqual(r4["http_status"], 404)
            self.assertTrue(r4["final_url"].endswith("/missing"))
            self.assertIn("http_error", {f["code"] for f in r4["faults"]})
        finally:
            s4.shutdown()
            s4.server_close()

        # P2 #4: slow navigation timeout must return UNVERIFIED (not FAIL/unreachable)
        s5, p5 = _start_route_server({"/": (200, "text/html; charset=utf-8", html_min)}, delay_seconds=3.5)
        try:
            r5 = vd.run_living_eyes(url=f"http://localhost:{p5}/", timeout_seconds=2.8)
            self.assertEqual(r5["verdict"], "UNVERIFIED", json.dumps(r5, indent=2))
            self.assertTrue(r5["timed_out"])
        finally:
            s5.shutdown()
            s5.server_close()

        # P2 #8: 239 ASCII chars (word-wrapped) + emoji must serialize cleanly as JSON without surrogate crash
        text_239_emoji = ("aaaa " * 47) + "aaaa🚀 extra tail"
        self.assertEqual(len(text_239_emoji.split("🚀")[0]), 239)
        html_uni = f"<!doctype html><html><body><p>{text_239_emoji}</p></body></html>"
        s6, p6 = _start_route_server({"/": (200, "text/html; charset=utf-8", html_uni)})
        try:
            env = os.environ.copy()
            _, pw_paths = vd._resolve_trusted_playwright_module(REPO_ROOT, include_workspace=True)
            if pw_paths:
                env["NESTRA_PLAYWRIGHT_NODE_PATH"] = os.pathsep.join(pw_paths)
            proc = subprocess.run(
                [sys.executable, str(VERIFY_SCRIPT), "eyes", "--url", f"http://localhost:{p6}/", "--json"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, vd.EXIT_PASS, proc.stderr)
            parsed = json.loads(proc.stdout)
            self.assertEqual(parsed["verdict"], "PASS")
            self.assertTrue(parsed["metrics"]["text_preview"].endswith("🚀"))
        finally:
            s6.shutdown()
            s6.server_close()

    def test_challenge_regression_recheck_canvas_fallback_inline_span_and_timeout_url(self) -> None:
        # 1a. Untouched canvas with fallback text must FAIL blank_page
        html_fb = "<!doctype html><html><body><canvas width='400' height='300'>Fallback text that is hidden in browsers supporting canvas</canvas></body></html>"
        s1, p1 = _start_route_server({"/": (200, "text/html; charset=utf-8", html_fb)})
        try:
            r1 = vd.run_living_eyes(url=f"http://localhost:{p1}/")
            self.assertEqual(r1["verdict"], "FAIL")
            self.assertIn("blank_page", {f["code"] for f in r1["faults"]})
        finally:
            s1.shutdown()
            s1.server_close()

        # 1b. Painted rectangle outside 200x200 (at x=300, y=260) must PASS
        html_far_canvas = """<!doctype html><html><body><canvas id='c' width='500' height='400'></canvas>
<script>const ctx = document.getElementById('c').getContext('2d'); ctx.fillStyle='#2563eb'; ctx.fillRect(300, 260, 80, 60);</script>
</body></html>"""
        s2, p2 = _start_route_server({"/": (200, "text/html; charset=utf-8", html_far_canvas)})
        try:
            r2 = vd.run_living_eyes(url=f"http://localhost:{p2}/")
            self.assertEqual(r2["verdict"], "PASS", json.dumps(r2, indent=2))
        finally:
            s2.shutdown()
            s2.server_close()

        # 2. Inline span inside word: Sa<span>ved</span> must match expect_text="Saved"
        html_span = """<!doctype html><html><body style="padding:24px;">
<button id="save" style="padding:12px 24px;" onclick="this.innerHTML='Sa<span>ved</span>'">Save</button>
</body></html>"""
        s3, p3 = _start_route_server({"/": (200, "text/html; charset=utf-8", html_span)})
        try:
            r3 = vd.run_living_eyes(url=f"http://localhost:{p3}/", action_click="#save", expect_text="Saved")
            self.assertEqual(r3["verdict"], "PASS", json.dumps(r3, indent=2))
        finally:
            s3.shutdown()
            s3.server_close()

        # 3. ERR_CONNECTION_REFUSED on URL path '/timeout' must classify as FAIL/unreachable, NOT UNVERIFIED timeout
        # Grab an unused ephemeral port then immediately close it
        s_dead, p_dead = _start_route_server({"/": (200, "text/plain", "x")})
        s_dead.shutdown()
        s_dead.server_close()
        r4 = vd.run_living_eyes(url=f"http://localhost:{p_dead}/timeout", timeout_seconds=8.0)
        self.assertEqual(r4["verdict"], "FAIL", json.dumps(r4, indent=2))
        self.assertFalse(r4["timed_out"])
        self.assertIn("unreachable", {f["code"] for f in r4["faults"]})


if __name__ == "__main__":
    unittest.main()
