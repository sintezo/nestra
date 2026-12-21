"""Unit and contract tests for repeatable internal-only Nestra Mobile TestFlight promotion."""

from __future__ import annotations

import base64
import http.server
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPLOAD_SCRIPT = ROOT / "apps" / "NestraMobile" / "scripts" / "upload_testflight.sh"
DISTRIBUTE_SCRIPT = ROOT / "apps" / "NestraMobile" / "scripts" / "distribute_testflight.py"
PROMOTE_SCRIPT = ROOT / "scripts" / "promote-testflight.sh"
WORKFLOW_FILE = ROOT / ".github" / "workflows" / "testflight.yml"


def _make_executable(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    for k in ("APPLE_TEAM_ID", "APPLE_BUNDLE_ID", "ASC_KEY_PATH", "ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_INTERNAL_GROUP", "ASC_API_BASE"):
        env.pop(k, None)
    env["ASC_CONFIG_PATH"] = ""
    if extra:
        env.update(extra)
    return env


class TestTestFlightPromotion(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="nestra-tf-test-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_shell_syntax_and_workflow_manual_only(self) -> None:
        for script in (UPLOAD_SCRIPT, PROMOTE_SCRIPT):
            self.assertTrue(script.is_file(), f"Missing {script}")
            proc = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)

        wf = WORKFLOW_FILE.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", wf)
        self.assertNotIn("\n  push:", wf)
        self.assertNotIn("\n  pull_request:", wf)
        self.assertIn("--upload", wf)

    def test_export_options_plist_enforces_internal_only_and_upload_flag(self) -> None:
        # 1) Default (no --upload) MUST set destination = export (NEVER upload!)
        plist_export = self.tmp / "export.plist"
        proc1 = subprocess.run(
            [
                "bash", str(UPLOAD_SCRIPT),
                "--team-id", "ABCDE12345",
                "--bundle-id", "dev.example.nestra",
                "--version", "0.11.0",
                "--build", "2",
                "--write-plist", str(plist_export),
            ],
            env=_clean_env(), capture_output=True, text=True,
        )
        self.assertEqual(proc1.returncode, 0, proc1.stderr)
        data1 = plistlib.loads(plist_export.read_bytes())
        self.assertEqual(data1["method"], "app-store-connect")
        self.assertEqual(data1["destination"], "export")
        self.assertEqual(data1["signingStyle"], "automatic")
        self.assertEqual(data1["teamID"], "ABCDE12345")
        self.assertIs(data1["testFlightInternalTestingOnly"], True)
        self.assertIs(data1["manageAppVersionAndBuildNumber"], False)

        # 2) Explicit --upload MUST set destination = upload + internal-only flags
        plist_upload = self.tmp / "upload.plist"
        proc2 = subprocess.run(
            [
                "bash", str(UPLOAD_SCRIPT),
                "--team-id", "ABCDE12345",
                "--bundle-id", "dev.example.nestra",
                "--version", "0.11.0",
                "--build", "2",
                "--upload",
                "--write-plist", str(plist_upload),
            ],
            env=_clean_env(), capture_output=True, text=True,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        data2 = plistlib.loads(plist_upload.read_bytes())
        self.assertEqual(data2["method"], "app-store-connect")
        self.assertEqual(data2["destination"], "upload")
        self.assertEqual(data2["signingStyle"], "automatic")
        self.assertIs(data2["testFlightInternalTestingOnly"], True)
        self.assertIs(data2["manageAppVersionAndBuildNumber"], False)

    def test_local_xcconfig_parsing_and_partial_p8_rejection(self) -> None:
        xcconfig = self.tmp / "Local.xcconfig"
        xcconfig.write_text(
            "// Local overrides\r\n"
            'DEVELOPMENT_TEAM = "Z9Y8X7W6V5" // trailing comment\r\n'
            'PRODUCT_BUNDLE_IDENTIFIER = "org.example.nestra.test"\r\n',
            encoding="utf-8",
        )
        plist_out = self.tmp / "from_xcconfig.plist"
        proc = subprocess.run(
            [
                "bash", str(UPLOAD_SCRIPT),
                "--local-xcconfig", str(xcconfig),
                "--version", "0.11.0",
                "--build", "3",
                "--write-plist", str(plist_out),
            ],
            env=_clean_env(), capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = plistlib.loads(plist_out.read_bytes())
        self.assertEqual(data["teamID"], "Z9Y8X7W6V5")

        # Placeholder Team ID must fail closed
        bad_xc = self.tmp / "Bad.xcconfig"
        bad_xc.write_text("DEVELOPMENT_TEAM = YOUR_APPLE_TEAM_ID\nPRODUCT_BUNDLE_IDENTIFIER = org.example.app\n", encoding="utf-8")
        p_bad = subprocess.run(
            ["bash", str(UPLOAD_SCRIPT), "--local-xcconfig", str(bad_xc), "--version", "0.11.0", "--build", "2", "--write-plist", str(self.tmp / "x.plist")],
            env=_clean_env(), capture_output=True, text=True,
        )
        self.assertNotEqual(p_bad.returncode, 0)

        # Empty --write-plist '' MUST fail closed (never proceed to archive/export!)
        p_empty_plist = subprocess.run(
            ["bash", str(UPLOAD_SCRIPT), "--team-id", "ABCDE12345", "--bundle-id", "dev.example.nestra", "--version", "0.11.0", "--build", "2", "--write-plist", ""],
            env=_clean_env(), capture_output=True, text=True,
        )
        self.assertEqual(p_empty_plist.returncode, 2)
        self.assertIn("requires a non-empty value", p_empty_plist.stderr)

        # Trailing option without value MUST exit 2 cleanly (never unbound variable!)
        p_trailing = subprocess.run(
            ["bash", str(UPLOAD_SCRIPT), "--team-id"],
            env=_clean_env(), capture_output=True, text=True,
        )
        self.assertEqual(p_trailing.returncode, 2)
        self.assertNotIn("unbound variable", p_trailing.stderr)

        # Partial .p8 credentials must fail closed
        p_partial = subprocess.run(
            ["bash", str(UPLOAD_SCRIPT), "--local-xcconfig", str(xcconfig), "--version", "0.11.0", "--build", "2", "--key-id", "KEY123", "--write-plist", str(self.tmp / "x2.plist")],
            env=_clean_env(), capture_output=True, text=True,
        )
        self.assertNotEqual(p_partial.returncode, 0)
        self.assertIn("Partial App Store Connect API key", p_partial.stderr)

    def test_local_xcode_account_mode_and_archive_verification_gates(self) -> None:
        """Exercise upload_testflight.sh end-to-end with stubbed xcodebuild/codesign/PlistBuddy (portable Linux+macOS)."""
        trace_log = self.tmp / "xcodebuild.trace"
        captured_plist = self.tmp / "captured_export.plist"

        fake_xcodebuild = _make_executable(
            self.tmp / "fake_xcodebuild.py",
            f"""#!/usr/bin/env python3
import os, plistlib, shutil, sys
from pathlib import Path

args = sys.argv[1:]
with open({str(trace_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(" ".join(args) + "\\n")

if args and args[0] == "archive":
    ap = Path(args[args.index("-archivePath") + 1])
    mac = args[args.index("-scheme") + 1] == "NestraDesktop"
    app = ap / "Products" / "Applications" / ("Nestra.app/Contents" if mac else "NestraMobile.app")
    app.mkdir(parents=True, exist_ok=True)
    bid = os.environ.get("FAKE_BUNDLE_ID", "dev.example.nestra")
    ver = os.environ.get("FAKE_VERSION", "0.11.0")
    bld = os.environ.get("FAKE_BUILD", "2")
    with open(app / "Info.plist", "wb") as pf:
        plistlib.dump({{
            "CFBundleIdentifier": bid,
            "CFBundleShortVersionString": ver,
            "CFBundleVersion": bld,
            "ITSAppUsesNonExemptEncryption": False,
        }}, pf)
    raise SystemExit(0)

if args and args[0] == "-exportArchive":
    ep = Path(args[args.index("-exportPath") + 1])
    plist_in = Path(args[args.index("-exportOptionsPlist") + 1])
    shutil.copy2(plist_in, {str(captured_plist)!r})
    ep.mkdir(parents=True, exist_ok=True)
    (ep / "NestraMobile.ipa").write_bytes(b"fake-ipa")
    raise SystemExit(0)

raise SystemExit(1)
""",
        )
        fake_plistbuddy = _make_executable(
            self.tmp / "fake_plistbuddy.py",
            """#!/usr/bin/env python3
import plistlib, sys
from pathlib import Path
cmd = sys.argv[2]
key = cmd.split(":", 1)[1]
data = plistlib.loads(Path(sys.argv[3]).read_bytes())
val = data[key]
if isinstance(val, bool):
    print("true" if val else "false")
else:
    print(val)
""",
        )
        fake_codesign = _make_executable(
            self.tmp / "fake_codesign.py",
            """#!/usr/bin/env python3
import os, sys
if "-dvv" in sys.argv:
    if os.environ.get("FAKE_DVV_FAIL") == "1":
        sys.stderr.write("codesign display error\\n")
        raise SystemExit(1)
    team = os.environ.get("FAKE_TEAM_ID", "ABCDE12345")
    ident = os.environ.get("FAKE_SIGN_ID", "dev.example.nestra")
    sys.stderr.write(f"Authority=Apple Distribution\\nIdentifier={ident}\\nTeamIdentifier={team}\\n")
raise SystemExit(0)
""",
        )

        env = _clean_env({
            "XCODEBUILD_BIN": str(fake_xcodebuild),
            "PLISTBUDDY_BIN": str(fake_plistbuddy),
            "CODESIGN_BIN": str(fake_codesign),
        })

        # 1) Local Xcode account mode WITHOUT --upload (zero .p8 args, destination=export, -allowProvisioningUpdates on BOTH commands!)
        export_dir = self.tmp / "out_ipa"
        proc = subprocess.run(
            [
                "bash", str(UPLOAD_SCRIPT),
                "--team-id", "ABCDE12345",
                "--bundle-id", "dev.example.nestra",
                "--version", "0.11.0",
                "--build", "2",
                "--export-dir", str(export_dir),
            ],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
        lines = [ln for ln in trace_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(lines[0].startswith("archive ") and "-allowProvisioningUpdates" in lines[0])
        self.assertTrue(lines[1].startswith("-exportArchive ") and "-allowProvisioningUpdates" in lines[1])
        self.assertNotIn("-authenticationKeyPath", "\n".join(lines))
        self.assertTrue((export_dir / "NestraMobile.ipa").is_file())
        exported = plistlib.loads(captured_plist.read_bytes())
        self.assertEqual(exported["destination"], "export")
        self.assertIs(exported["testFlightInternalTestingOnly"], True)
        self.assertIs(exported["manageAppVersionAndBuildNumber"], False)

        self.assertIn("-scheme NestraMobile", lines[0])
        self.assertIn("generic/platform=iOS", lines[0])
        trace_log.unlink()
        mac = subprocess.run([*proc.args, "--platform", "macos"], env=env, capture_output=True, text=True)
        self.assertEqual(mac.returncode, 0, mac.stdout + mac.stderr)
        archive = trace_log.read_text().splitlines()[0]
        self.assertIn("-scheme NestraDesktop", archive)
        self.assertIn("generic/platform=macOS", archive)
        self.assertTrue(plistlib.loads(captured_plist.read_bytes())["testFlightInternalTestingOnly"])

        # 2) Explicit --upload sets destination = upload
        trace_log.unlink()
        proc_up = subprocess.run(
            [
                "bash", str(UPLOAD_SCRIPT),
                "--team-id", "ABCDE12345",
                "--bundle-id", "dev.example.nestra",
                "--version", "0.11.0",
                "--build", "2",
                "--upload",
            ],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(proc_up.returncode, 0, proc_up.stdout + "\n" + proc_up.stderr)
        uploaded = plistlib.loads(captured_plist.read_bytes())
        self.assertEqual(uploaded["destination"], "upload")
        self.assertIs(uploaded["testFlightInternalTestingOnly"], True)

        # 3) Mismatched Bundle ID, Team ID, signing Identifier, or codesign -dvv failure MUST block export/upload!
        for extra_env, err_substr in (
            ({"FAKE_BUNDLE_ID": "com.wrong.app"}, "CFBundleIdentifier mismatch"),
            ({"FAKE_TEAM_ID": "ABCDE12345EXTRA"}, "TeamIdentifier does not match"),
            ({"FAKE_SIGN_ID": "com.wrong.signed"}, "Identifier does not match"),
            ({"FAKE_SIGN_ID": "dev-example.nestra"}, "Identifier does not match"),
            ({"FAKE_DVV_FAIL": "1"}, "codesign -dvv failed"),
        ):
            if trace_log.exists():
                trace_log.unlink()
            res = subprocess.run(
                [
                    "bash", str(UPLOAD_SCRIPT),
                    "--team-id", "ABCDE12345",
                    "--bundle-id", "dev.example.nestra",
                    "--version", "0.11.0",
                    "--build", "2",
                    "--upload",
                ],
                env=dict(env, **extra_env), capture_output=True, text=True,
            )
            self.assertNotEqual(res.returncode, 0, f"Expected failure for {extra_env}")
            self.assertIn(err_substr, res.stderr)
            self.assertNotIn("-exportArchive", trace_log.read_text(encoding="utf-8"))

    def test_promote_rejects_bad_args_partial_p8_and_works_via_symlink(self) -> None:
        env = _clean_env()
        # Invalid build number 0
        p0 = subprocess.run(["bash", str(PROMOTE_SCRIPT), "v0.10.0-rc.2", "0"], env=env, capture_output=True, text=True)
        self.assertNotEqual(p0.returncode, 0)
        # Nonexistent tag
        p_tag = subprocess.run(["bash", str(PROMOTE_SCRIPT), "v99.99.99-nonexistent", "2"], env=env, capture_output=True, text=True)
        self.assertNotEqual(p_tag.returncode, 0)
        # Cannot combine --upload and --preflight-only
        p_combo = subprocess.run(["bash", str(PROMOTE_SCRIPT), "v0.10.0-rc.2", "2", "--upload", "--preflight-only"], env=env, capture_output=True, text=True)
        self.assertNotEqual(p_combo.returncode, 0)
        # Standalone --key-id or --issuer-id MUST fail closed (never silently ignored!)
        for bad_flag in (["--key-id", "ONLYKEY"], ["--issuer-id", "00000000-0000-0000-0000-000000000000"]):
            p_p8 = subprocess.run(["bash", str(PROMOTE_SCRIPT), "v0.10.0-rc.2", "2", *bad_flag], env=env, capture_output=True, text=True)
            self.assertEqual(p_p8.returncode, 2)
            self.assertIn("Partial App Store Connect API key", p_p8.stderr)
        # Trailing option without value MUST exit 2 cleanly (never unbound variable!)
        p_trail = subprocess.run(["bash", str(PROMOTE_SCRIPT), "v0.10.0-rc.2", "2", "--team-id"], env=env, capture_output=True, text=True)
        self.assertEqual(p_trail.returncode, 2)
        self.assertNotIn("unbound variable", p_trail.stderr)
        # Invoking promote-testflight.sh via external symlink resolves repo cleanly
        link = self.tmp / "promote-link.sh"
        link.symlink_to(PROMOTE_SCRIPT)
        p_sym = subprocess.run(["bash", str(link), "v99.99.99-nonexistent", "2"], env=env, capture_output=True, text=True)
        self.assertEqual(p_sym.returncode, 2)
        self.assertIn("does not resolve to a valid commit", p_sym.stderr)

        # Placeholder Team ID in APPLE_TEAM_ID / Local.xcconfig still allows --preflight-only preview plist check
        if shutil.which("plutil") and shutil.which("swift") and shutil.which("xcrun"):
            p_pre = subprocess.run(
                ["bash", str(link), "v0.10.0-rc.2", "2", "--preflight-only"],
                env=_clean_env({"APPLE_TEAM_ID": "YOUR_APPLE_TEAM_ID"}),
                capture_output=True, text=True,
            )
            self.assertEqual(p_pre.returncode, 0, p_pre.stdout + "\n" + p_pre.stderr)
            self.assertIn("Preflight passed cleanly", p_pre.stdout)

    def test_promote_detects_xcode26_apple_id_lists_account_key(self) -> None:
        script_text = PROMOTE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("DVTDeveloperAccountManagerAccounts", script_text)
        self.assertIn("DVTDeveloperAccountManagerAppleIDLists", script_text)

        # Exercise count_xcode_accounts with mocked `defaults` returning only Xcode 26 key
        fake_bin = self.tmp / "xcode26-bin"
        fake_bin.mkdir()
        defaults_stub = fake_bin / "defaults"
        defaults_stub.write_text(
            "#!/usr/bin/env bash\n"
            "if [[ \"$2\" == \"com.apple.dt.Xcode\" && \"$3\" == \"DVTDeveloperAccountManagerAppleIDLists\" ]]; then\n"
            "  echo '{\"IDE.Identifiers.Prod\" = ({ identifier = \"dev@example.com\"; });}'\n"
            "  exit 0\n"
            "fi\n"
            "exit 1\n",
            encoding="utf-8",
        )
        defaults_stub.chmod(0o755)
        func_src = script_text.split("count_xcode_accounts() {", 1)[1].split("\n}\n", 1)[0]
        res = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", f"count_xcode_accounts() {{{func_src}\n}}\ncount_xcode_accounts"],
            env=_clean_env({"PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}),
            capture_output=True, text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "1")

    def test_conflict_requires_verified_membership_and_missing_group_is_not_retried(self):
        from unittest.mock import Mock
        sys.path.insert(0, str(DISTRIBUTE_SCRIPT.parent))
        import distribute_testflight as dt
        missing = {"errors": [{"code": "NOT_FOUND", "detail": "No such group"}]}
        for code, body, verified in [
            (404, missing, False), (404, {"errors": None}, False), (404, None, False),
            (404, {"errors": 42}, False), (409, {}, False), (409, {}, True),
        ]:
            client = Mock()
            client.request.side_effect = [
                (200, {"data": [{"id": "app", "attributes": {"bundleId": "example"}}]}),
                (200, {"data": [{"id": "g", "attributes": {"name": "team", "isInternalGroup": True}}]}),
                (200, {"data": [{"id": "b", "attributes": {"processingState": "VALID"}}]}),
                (code, body),
                (200, {"data": [{"id": "b" if verified else "another-build"}]}),
            ]
            kwargs = dict(client=client, bundle_id="example", version="1", build="2", group_name="team")
            if verified:
                self.assertTrue(dt.distribute_internal_build(platform="MAC_OS", **kwargs)["already_assigned"])
                for idx in (2, 4):
                    self.assertEqual(client.request.call_args_list[idx].kwargs["query"]["filter[preReleaseVersion.platform]"], "MAC_OS")
            else:
                with self.assertRaisesRegex(RuntimeError, str(code)):
                    dt.distribute_internal_build(**kwargs)
            self.assertEqual(client.request.call_count, 4 if code == 404 else 5)

    def test_asc_internal_distribute_jwt_polling_and_external_group_refusal(self) -> None:
        """Verify ES256 JWT generation, PROCESSING->VALID polling, internal group assignment, and external refusal."""
        sys.path.insert(0, str(DISTRIBUTE_SCRIPT.parent))
        import distribute_testflight as dt

        # 1) Generate ephemeral P-256 key (.p8) and verify ES256 JWT structure + OpenSSL cryptographic signature
        p8_path = self.tmp / "AuthKey_TEST1234AB.p8"
        pub_path = self.tmp / "pub.pem"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(p8_path)], check=True, capture_output=True)
        subprocess.run(["openssl", "ec", "-in", str(p8_path), "-pubout", "-out", str(pub_path)], check=True, capture_output=True)

        issuer = "11111111-2222-3333-4444-555555555555"
        token = dt.build_asc_jwt(p8_path, "TEST1234AB", issuer, now=1_700_000_000)
        parts = token.split(".")
        self.assertEqual(len(parts), 3)

        def b64d(seg: str) -> bytes:
            return base64.urlsafe_b64decode(seg + "=" * ((4 - len(seg) % 4) % 4))

        hdr = json.loads(b64d(parts[0]))
        claims = json.loads(b64d(parts[1]))
        raw_sig = b64d(parts[2])
        self.assertEqual(hdr, {"alg": "ES256", "kid": "TEST1234AB", "typ": "JWT"})
        self.assertEqual(claims["iss"], issuer)
        self.assertEqual(claims["aud"], "appstoreconnect-v1")
        self.assertEqual(claims["exp"] - claims["iat"], 1140)
        self.assertEqual(len(raw_sig), 64)

        # Re-encode P1363 raw signature to DER and verify with OpenSSL public key
        def int_der(val: bytes) -> bytes:
            stripped = val.lstrip(b"\x00") or b"\x00"
            if stripped[0] & 0x80:
                stripped = b"\x00" + stripped
            return bytes([0x02, len(stripped)]) + stripped

        r_der = int_der(raw_sig[:32])
        s_der = int_der(raw_sig[32:])
        sig_der = bytes([0x30, len(r_der) + len(s_der)]) + r_der + s_der
        sig_file = self.tmp / "sig.der"
        sig_file.write_bytes(sig_der)
        verify = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", str(pub_path), "-signature", str(sig_file)],
            input=f"{parts[0]}.{parts[1]}".encode("ascii"),
            capture_output=True,
        )
        self.assertEqual(verify.returncode, 0, verify.stderr)

        # 2) Mock App Store Connect HTTP server: PROCESSING -> VALID -> POST internal group; refuse external group
        state = {"polls": 0, "assigned": [], "auth_headers": [], "fail_state": None}

        class MockASC(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def _send(self, code: int, obj: dict | None = None) -> None:
                self.send_response(code)
                if obj is not None:
                    raw = json.dumps(obj).encode("utf-8")
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                else:
                    self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                state["auth_headers"].append(self.headers.get("Authorization", ""))
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/v1/apps":
                    self._send(200, {"data": [{"id": "app-1", "attributes": {"bundleId": "dev.example.nestra"}}]})
                    return
                if parsed.path == "/v1/apps/app-1/betaGroups":
                    self._send(200, {"data": [
                        {"id": "grp-int", "attributes": {"name": "PR", "isInternalGroup": True}},
                        {"id": "grp-ext", "attributes": {"name": "PublicBeta", "isInternalGroup": False}},
                    ]})
                    return
                if parsed.path == "/v1/builds":
                    query = urllib.parse.parse_qs(parsed.query)
                    if "filter[betaGroups]" in query:
                        state["confirmed"] = query["filter[betaGroups]"]
                        self._send(200, {"data": [{"id": "build-22"}]})
                        return
                    state["polls"] += 1
                    pstate = state["fail_state"] or ("PROCESSING" if state["polls"] == 1 else "VALID")
                    self._send(200, {"data": [{"id": "build-22", "attributes": {"version": "22", "processingState": pstate}}]})
                    return
                self._send(404, {"errors": [{"detail": "not found"}]})

            def do_POST(self) -> None:  # noqa: N802
                ln = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(ln).decode("utf-8"))
                state["assigned"].append((self.path, body))
                if len(state["assigned"]) == 1:
                    self._send(404, {"errors": [{"code": "NOT_FOUND",
                        "detail": "There is no resource of type 'builds' with id 'build-22'"}]})
                    return
                self._send(204)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockASC)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{srv.server_port}"
        try:
            # External group MUST fail closed with zero POSTs!
            p_ext = subprocess.run(
                [
                    sys.executable, str(DISTRIBUTE_SCRIPT),
                    "--bundle-id", "dev.example.nestra",
                    "--version", "0.21.0",
                    "--build", "22",
                    "--group", "PublicBeta",
                    "--key-path", str(p8_path),
                    "--key-id", "TEST1234AB",
                    "--issuer-id", issuer,
                    "--asc-config", "",
                    "--api-base", base,
                    "--poll-interval-seconds", "0.05",
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(p_ext.returncode, 0)
            self.assertIn("external TestFlight group", p_ext.stderr)
            self.assertEqual(state["assigned"], [])

            # Internal group via ~/.nestra/asc.json config -> polls PROCESSING -> VALID -> assigns build-22!
            asc_cfg = self.tmp / "asc.json"
            asc_cfg.write_text(json.dumps({
                "key_path": str(p8_path),
                "key_id": "TEST1234AB",
                "issuer_id": issuer,
                "group": "PR",
                "bundle_id": "dev.example.nestra",
            }), encoding="utf-8")
            p_ok = subprocess.run(
                [
                    sys.executable, str(DISTRIBUTE_SCRIPT),
                    "--version", "0.21.0",
                    "--build", "22",
                    "--asc-config", str(asc_cfg),
                    "--api-base", base,
                    "--poll-interval-seconds", "0.05",
                    "--json",
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
            out = json.loads(p_ok.stdout)
            self.assertTrue(out["ok"])
            self.assertTrue(out["internal_only"])
            self.assertEqual(out["group_name"], "PR")
            self.assertEqual(out["build_id"], "build-22")
            self.assertEqual(state["polls"], 2)
            self.assertEqual(len(state["assigned"]), 2)
            self.assertEqual(state["assigned"][0], state["assigned"][1])
            self.assertEqual(state["confirmed"], ["grp-int"])
            self.assertEqual(state["assigned"][0][0], "/v1/betaGroups/grp-int/relationships/builds")
            self.assertTrue(all(h.startswith("Bearer ") for h in state["auth_headers"]))

            # INVALID processingState fails fast
            state["fail_state"] = "INVALID"
            p_inv = subprocess.run(
                [
                    sys.executable, str(DISTRIBUTE_SCRIPT),
                    "--version", "0.21.0",
                    "--build", "22",
                    "--asc-config", str(asc_cfg),
                    "--api-base", base,
                    "--poll-interval-seconds", "0.05",
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(p_inv.returncode, 0)
            self.assertIn("INVALID", p_inv.stderr)

            # upload_testflight.sh --group PR --upload WITHOUT .p8 credentials fails closed before archiving
            p_no_p8 = subprocess.run(
                [
                    "bash", str(UPLOAD_SCRIPT),
                    "--team-id", "ABCDE12345",
                    "--bundle-id", "dev.example.nestra",
                    "--version", "0.21.0",
                    "--build", "22",
                    "--group", "PR",
                    "--upload",
                ],
                env=_clean_env(),
                capture_output=True, text=True,
            )
            self.assertEqual(p_no_p8.returncode, 2)
            self.assertIn("requires App Store Connect API (.p8)", p_no_p8.stderr)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
