#!/usr/bin/env python3
"""Unit & HTTP/SSE integration tests for Nestra v0.20.1 In-Place Permission Migration, Role Presets & Live SSE Guards."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import nestra_auth as na
import nestra_chat as nc
import nestra_ui as ui


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for args in (
        ["init", "-q", "-b", "main"],
        ["-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "init"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "App.swift").write_text("struct App { let marker = 42 }\n", encoding="utf-8")
    subprocess.run(["git", "add", "App.swift"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "Add App.swift"],
        cwd=repo,
        check=True,
    )


class TestV0201PermissionMigration(unittest.TestCase):
    def test_legacy_devices_preserve_exact_scopes_and_lazy_zero_counters(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            auth = Path(td) / "auth"
            store = na.DeviceStore(auth)
            combos = [
                (["read"], "viewer"),
                (["read", "chat"], "advisor"),
                (["read", "chat", "decide"], "custom"),
                (["read", "chat", "decide", "code_read"], "owner"),
            ]
            tokens: list[tuple[str, list[str], str]] = []
            for scopes, expected_role in combos:
                ch = store.create_pairing_challenge(scopes=scopes, label=f"dev-{expected_role}")
                _, redeemed = store.redeem_pairing_challenge(code=ch["code"], device_label=f"dev-{expected_role}")
                tokens.append((redeemed["token"], sorted(scopes), expected_role))
            # Strip new revision/generation keys to simulate a pre-v0.20.1 devices.json file.
            raw_path = auth / "devices.json"
            data = json.loads(raw_path.read_text(encoding="utf-8"))
            for dev in data["devices"].values():
                dev.pop("permissions_revision", None)
                dev.pop("credential_generation", None)
            raw_path.write_text(json.dumps(data), encoding="utf-8")

            for tok, expected_scopes, expected_role in tokens:
                p = store.authenticate_bearer(tok)
                self.assertIsNotNone(p)
                assert p is not None
                self.assertEqual(sorted(p.scopes), expected_scopes)
                self.assertEqual(p.role, expected_role)
                self.assertEqual(p.permissions_revision, 0)
                self.assertEqual(p.credential_generation, 0)

    def test_in_place_scope_updates_http_concurrency_loopback_only_and_no_admin_code_read_implication(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            srv, _ = ui.start_ui_server(runs_root=tmp / "runs", auth_dir=tmp / "auth", host="127.0.0.1", port=0)
            srv.chat_store.llm_adapter = nc.HostLLMAdapter(
                runner=lambda mode, prompt, t: (
                    json.dumps({
                        "goal": "Update App",
                        "criteria": [{"id": "C1", "text": "Tests", "check": ["python3", "-m", "unittest"]}],
                        "milestones": [{"id": "M1", "title": "Update", "task": "Edit", "covers": ["C1"], "risk": []}],
                    })
                    if mode == "plan"
                    else f"Reply code_seen={'READ-ONLY REPO INSPECTION' in prompt}"
                )
            )
            srv.project_registry.register(project_id="demo", repo_path=repo, label="Demo")
            origin = f"http://127.0.0.1:{srv.server_port}"
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            t.start()
            try:
                # Pair an owner-like legacy device (`read,chat,decide`) and a remote `admin` device (WITHOUT `code_read`).
                ch_phone = srv.device_store.create_pairing_challenge(scopes=["read", "chat", "decide"], label="Phone")
                _, r_phone = srv.device_store.redeem_pairing_challenge(code=ch_phone["code"], device_label="Phone")
                tok_phone = r_phone["token"]
                dev_phone = r_phone["device_id"]

                ch_admin = srv.device_store.create_pairing_challenge(scopes=["read", "chat", "admin"], label="RemoteAdmin")
                _, r_admin = srv.device_store.redeem_pairing_challenge(code=ch_admin["code"], device_label="RemoteAdmin")
                tok_admin = r_admin["token"]

                def req(method: str, path: str, *, token: str | None = None, loopback: bool = False, body: dict | None = None) -> tuple[int, dict]:
                    headers = {"Origin": origin, "Accept": "application/json"}
                    if token:
                        headers["Authorization"] = f"Bearer {token}"
                    if loopback:
                        headers["X-Nestra-CSRF"] = srv.csrf_token
                    raw = json.dumps(body).encode("utf-8") if body is not None else None
                    if raw is not None:
                        headers["Content-Type"] = "application/json"
                    r = urllib.request.Request(origin + path, data=raw, method=method, headers=headers)
                    with urllib.request.urlopen(r, timeout=10) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))

                # 1) Remote admin MUST NOT edit device scopes (403 loopback_admin_required).
                with self.assertRaises(urllib.error.HTTPError) as err_admin_edit:
                    req("POST", f"/api/v1/devices/{dev_phone}/scopes", token=tok_admin, body={"role": "owner", "expected_revision": 0})
                self.assertEqual(err_admin_edit.exception.code, 403)

                # 2) Phone starts at rev=0 without code_read.
                st_n0, n0 = req("GET", "/api/v1/node", token=tok_phone)
                self.assertEqual(st_n0, 200)
                self.assertEqual(n0["permissions_revision"], 0)
                self.assertEqual(n0["role"], "custom")
                self.assertNotIn("code_read", n0["scopes"])

                # 3) Loopback owner upgrades Phone to role=owner in place (expected_revision=0) -> rev=1, no QR!
                st_u1, u1 = req("POST", f"/api/v1/devices/{dev_phone}/scopes", loopback=True, body={"role": "owner", "expected_revision": 0})
                self.assertEqual(st_u1, 200)
                self.assertTrue(u1["changed"])
                self.assertEqual(u1["permissions_revision"], 1)
                self.assertEqual(u1["added"], ["code_read"])
                self.assertEqual(u1["role"], "owner")

                # 4) Stale expected_revision=0 returns 409 conflict; identical scope set with rev=1 is a no-op (stays rev=1).
                with self.assertRaises(urllib.error.HTTPError) as err_conf:
                    req("POST", f"/api/v1/devices/{dev_phone}/scopes", loopback=True, body={"role": "advisor", "expected_revision": 0})
                self.assertEqual(err_conf.exception.code, 409)

                st_noop, noop = req("POST", f"/api/v1/devices/{dev_phone}/scopes", loopback=True, body={"role": "owner", "expected_revision": 1})
                self.assertEqual(st_noop, 200)
                self.assertFalse(noop["changed"])
                self.assertEqual(noop["permissions_revision"], 1)

                # 5) Same bearer token now sees role=owner, rev=1, code_read in /api/v1/node and can run a code_read turn!
                _, n1 = req("GET", "/api/v1/node", token=tok_phone)
                self.assertEqual(n1["permissions_revision"], 1)
                self.assertEqual(n1["role"], "owner")
                self.assertIn("code_read", n1["scopes"])

                _, th = req("POST", "/api/v1/chat/threads", token=tok_phone, body={"project_id": "demo", "title": "Code thread"})
                tid = th["thread"]["thread_id"]
                st_turn, turn_res = req("POST", f"/api/v1/chat/threads/{tid}/turns", token=tok_phone, body={"message": "Inspect App.swift"})
                self.assertEqual(st_turn, 202)
                self.assertTrue(turn_res["turn"]["code_read_enabled"])
                turn_id = turn_res["turn"]["turn_id"]
                for _ in range(40):
                    _, t_stat = req("GET", f"/api/v1/chat/threads/{tid}/turns/{turn_id}", token=tok_phone)
                    if t_stat["turn"]["status"] == "completed":
                        break
                    time.sleep(0.05)
                self.assertEqual(t_stat["turn"]["status"], "completed")

                # 6) Remote `admin` WITHOUT `code_read` MUST NOT bypass `code_read`:
                #    - code-backed thread is hidden from GET /threads
                #    - direct GET messages, POST messages, POST plan, POST turns, GET turn, GET stream all return 403!
                _, admin_threads = req("GET", "/api/v1/chat/threads", token=tok_admin)
                self.assertEqual([x["thread_id"] for x in admin_threads["threads"]], [])
                for m, p, b in (
                    ("GET", f"/api/v1/chat/threads/{tid}/messages", None),
                    ("POST", f"/api/v1/chat/threads/{tid}/messages", {"message": "Hi"}),
                    ("POST", f"/api/v1/chat/threads/{tid}/plan", {"project_id": "demo"}),
                    ("POST", f"/api/v1/chat/threads/{tid}/turns", {"message": "Hi"}),
                    ("GET", f"/api/v1/chat/threads/{tid}/turns/{turn_id}", None),
                    ("GET", f"/api/v1/chat/threads/{tid}/turns/{turn_id}/stream", None),
                ):
                    with self.assertRaises(urllib.error.HTTPError) as err_403:
                        req(m, p, token=tok_admin, body=b)
                    self.assertEqual(err_403.exception.code, 403)

                # 7) Downgrade Phone to advisor (removes code_read & decide) -> rev=2, Phone immediately loses access to code thread!
                st_down, down = req("POST", f"/api/v1/devices/{dev_phone}/scopes", loopback=True, body={"role": "advisor", "expected_revision": 1})
                self.assertEqual(st_down, 200)
                self.assertEqual(down["permissions_revision"], 2)
                self.assertEqual(down["removed"], ["code_read", "decide"])
                with self.assertRaises(urllib.error.HTTPError) as err_down:
                    req("GET", f"/api/v1/chat/threads/{tid}/messages", token=tok_phone)
                self.assertEqual(err_down.exception.code, 403)

                # 8) Revoke wins: editing scopes of a revoked device returns 409.
                req("POST", f"/api/v1/devices/{dev_phone}/revoke", loopback=True, body={})
                with self.assertRaises(urllib.error.HTTPError) as err_rev:
                    req("POST", f"/api/v1/devices/{dev_phone}/scopes", loopback=True, body={"role": "owner", "expected_revision": 2})
                self.assertEqual(err_rev.exception.code, 409)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_cli_external_process_permission_change_cuts_off_active_chat_and_runs_sse(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo = tmp / "repo"
            _init_repo(repo)
            runs_root = tmp / "runs"
            plan = tmp / "plan.json"
            plan.write_text(
                json.dumps({
                    "schema_version": "0.6",
                    "goal": "Demo SSE run",
                    "criteria": [{"id": "C1", "text": "Passes", "check": ["python3", "-m", "unittest"]}],
                    "limits": {"wall_s": 300, "sessions": 4, "retries": 1, "session_s": 60},
                    "permissions": {"allowed_scope": ["worktree"]},
                    "milestones": [{"id": "M1", "title": "Step 1", "task": "Do work", "covers": ["C1"], "risk": []}],
                }),
                encoding="utf-8",
            )
            ui.approve_via_cockpit(runs_root=runs_root, repo_path=str(repo), plan_path=str(plan), run_id="demo-sse")
            discovered = ui.discover_runs(runs_root)
            self.assertTrue(discovered)
            run_key = discovered[0]["run_key"]

            entered = threading.Event()
            release = threading.Event()

            def slow_llm(mode: str, prompt: str, t: float) -> str:
                entered.set()
                release.wait(timeout=6)
                return "Finished reply"

            srv, _ = ui.start_ui_server(runs_root=runs_root, auth_dir=tmp / "auth", host="127.0.0.1", port=0)
            srv.sse_poll_interval = 0.05
            srv.chat_store.llm_adapter = nc.HostLLMAdapter(runner=slow_llm)
            srv.project_registry.register(project_id="demo", repo_path=repo, label="Demo")
            origin = f"http://127.0.0.1:{srv.server_port}"
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            t.start()
            try:
                ch = srv.device_store.create_pairing_challenge(role="owner", label="Phone")
                _, r = srv.device_store.redeem_pairing_challenge(code=ch["code"], device_label="Phone")
                tok = r["token"]
                dev_id = r["device_id"]

                # Create a running code_read turn
                req_th = urllib.request.Request(
                    origin + "/api/v1/chat/threads",
                    data=json.dumps({"project_id": "demo", "title": "SSE test"}).encode(),
                    method="POST",
                    headers={"Authorization": f"Bearer {tok}", "Origin": origin, "Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req_th, timeout=5) as resp:
                    tid = json.loads(resp.read())["thread"]["thread_id"]

                req_turn = urllib.request.Request(
                    origin + f"/api/v1/chat/threads/{tid}/turns",
                    data=json.dumps({"message": "Inspect App.swift"}).encode(),
                    method="POST",
                    headers={"Authorization": f"Bearer {tok}", "Origin": origin, "Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req_turn, timeout=5) as resp:
                    turn_id = json.loads(resp.read())["turn"]["turn_id"]
                self.assertTrue(entered.wait(timeout=5))

                chat_sse_lines: list[str] = []
                run_sse_lines: list[str] = []

                def read_sse(url: str, sink: list[str]) -> None:
                    rq = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}", "Accept": "text/event-stream"})
                    with urllib.request.urlopen(rq, timeout=8) as resp:
                        for raw in resp:
                            sink.append(raw.decode("utf-8", "replace").strip())

                t_chat = threading.Thread(target=read_sse, args=(origin + f"/api/v1/chat/threads/{tid}/turns/{turn_id}/stream", chat_sse_lines), daemon=True)
                t_run = threading.Thread(target=read_sse, args=(origin + f"/api/v1/runs/{run_key}/events", run_sse_lines), daemon=True)
                t_chat.start()
                t_run.start()
                time.sleep(0.25)

                # Separate CLI process removes `code_read`! Both active SSE streams must close cleanly with `permissions_changed` (not `revoked`).
                cli_proc = subprocess.run(
                    [sys.executable, str(SCRIPTS / "nestra_ui.py"), "devices", "remove-scope", dev_id, "code_read", "--auth-dir", str(tmp / "auth"), "--json"],
                    capture_output=True, text=True, check=True,
                )
                cli_out = json.loads(cli_proc.stdout)
                self.assertEqual(cli_out["permissions_revision"], 1)
                self.assertEqual(cli_out["removed"], ["code_read"])

                t_chat.join(timeout=5)
                t_run.join(timeout=5)
                self.assertFalse(t_chat.is_alive())
                self.assertFalse(t_run.is_alive())
                self.assertIn("event: permissions_changed", chat_sse_lines)
                self.assertIn("event: permissions_changed", run_sse_lines)
                self.assertNotIn("event: revoked", chat_sse_lines)
                self.assertNotIn("event: revoked", run_sse_lines)
            finally:
                release.set()
                srv.shutdown()
                srv.server_close()

    def test_p2_enable_code_analysis_preserves_admin_and_cli_handles_conflicts_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            auth = Path(td) / "auth"
            store = na.DeviceStore(auth)
            ch = store.create_pairing_challenge(scopes=["read", "chat", "decide", "admin"], label="AdminPhone")
            _, r = store.redeem_pairing_challenge(code=ch["code"], device_label="AdminPhone")
            dev_id = r["device_id"]

            # Adding code_read via materialized scopes preserves `admin` (matches UI "Enable code analysis").
            res = store.update_device_scopes(dev_id, scopes=["read", "chat", "decide", "admin", "code_read"], expected_revision=0)
            self.assertEqual(res["added"], ["code_read"])
            self.assertEqual(res["removed"], [])
            self.assertIn("admin", res["scopes"])
            self.assertIn("code_read", res["scopes"])
            self.assertEqual(res["permissions_revision"], 1)

            # Verify Mac UI HTML/JS sends `scopes: nextScopes` (preserving existing scopes), NOT `role: "owner"`.
            html = (SCRIPTS / "nestra_ui.py").read_text(encoding="utf-8")
            self.assertIn('data-scopes="${esc(scopes.join(","))}"', html)
            self.assertIn("scopes: nextScopes, expected_revision: rev", html)

            # P3: CLI stale expected_revision and revoked-device grant exit cleanly with code 2 and no traceback.
            stale = subprocess.run(
                [sys.executable, str(SCRIPTS / "nestra_ui.py"), "devices", "set-role", dev_id, "owner", "--expected-revision", "0", "--auth-dir", str(auth)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(stale.returncode, 2)
            self.assertNotIn("Traceback", stale.stderr)
            self.assertIn("ERROR:", stale.stderr)

            store.revoke_device(dev_id)
            revoked = subprocess.run(
                [sys.executable, str(SCRIPTS / "nestra_ui.py"), "devices", "grant", dev_id, "code_read", "--auth-dir", str(auth)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(revoked.returncode, 2)
            self.assertNotIn("Traceback", revoked.stderr)
            self.assertIn("ERROR:", revoked.stderr)


if __name__ == "__main__":
    unittest.main()
