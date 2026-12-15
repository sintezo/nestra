#!/usr/bin/env python3
"""Comprehensive security & functional tests for Nestra v0.8.1 Private Gateway,
Zero-Trust Device Pairing, Scoped Bearer Auth, Project Registry, Live SSE Replay,
CORS/Host/Origin/CSRF hardening, and Federated Multi-Node endpoints.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skill" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import nestra_auth as na  # noqa: E402
import nestra_gateway as ng  # noqa: E402
import nestra_run as nr  # noqa: E402
import nestra_ui as ui  # noqa: E402


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _write_plan(repo: Path) -> Path:
    pdir = repo / ".nestra"
    pdir.mkdir(parents=True, exist_ok=True)
    plan = {
        "version": "0.6",
        "goal": "Gateway test project goal.",
        "criteria": [{"id": "C1", "text": "readme exists", "check": ["test", "-f", "README.md"]}],
        "limits": {"wall_s": 120, "sessions": 2, "retries": 1, "session_s": 60},
        "milestones": [
            {
                "id": "M1",
                "title": "Verify baseline",
                "task": "Keep README intact.",
                "covers": ["C1"],
                "allowed_scope": ["README.md"],
                "verify": [["test", "-f", "README.md"]],
                "risk": [],
            }
        ],
    }
    p = pdir / "plan.json"
    p.write_text(json.dumps(plan), encoding="utf-8")
    return p


def _raw_http(
    port: int,
    method: str,
    path: str,
    *,
    headers: list[tuple[str, str]] | None = None,
    body: bytes = b"",
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    """Low-level socket HTTP/1.1 client supporting duplicate headers and custom Host."""
    hdrs = list(headers or [])
    if body and not any(k.lower() == "content-length" for k, _ in hdrs):
        hdrs.append(("Content-Length", str(len(body))))
    hdrs.append(("Connection", "close"))
    req = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs) + "\r\n"
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(req.encode("latin-1") + body)
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    raw = b"".join(chunks)
    head, _, payload = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    resp_headers: dict[str, str] = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        if k:
            resp_headers[k.strip().lower()] = v.strip()
    return status, resp_headers, payload


class TestPrivateGatewayAndPairing(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.runs_root = self.root / "runs"
        self.auth_dir = self.root / "auth"
        self.repo = self.root / "demo-project"
        _init_git_repo(self.repo)
        self.plan_path = _write_plan(self.repo)
        self.public_origin = "https://mini.tailnet.ts.net"
        self.cors_origin = "https://peer.tailnet.ts.net"
        self.srv, self.base_url = ui.start_ui_server(
            runs_root=self.runs_root,
            auth_dir=self.auth_dir,
            public_origins=[self.public_origin],
            cors_origins=[self.cors_origin],
            max_sse_connections=2,
            sse_poll_interval=0.05,
            sse_heartbeat_interval=0.5,
        )
        self.port = int(self.srv.server_port)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

        res = ui.approve_via_cockpit(
            runs_root=self.runs_root,
            repo_path=str(self.repo),
            plan_path=str(self.plan_path),
            run_id="gw-demo",
        )
        self.run_key = res["run_key"]
        self.state_dir = Path(res["state_dir"])

    def _pair_device(self, scopes: list[str], label: str = "Phone") -> dict:
        ch = self.srv.device_store.create_pairing_challenge(scopes=scopes, label=label)
        st, _, raw = _raw_http(
            self.port,
            "POST",
            "/api/v1/pair/complete",
            headers=[
                ("Host", "mini.tailnet.ts.net"),
                ("Origin", self.public_origin),
                ("Content-Type", "application/json"),
            ],
            body=json.dumps({"code": ch["code"], "label": label}).encode("utf-8"),
        )
        self.assertEqual(st, 200, raw)
        return json.loads(raw)

    def test_loopback_exact_host_origin_and_duplicate_header_rejection(self) -> None:
        # Reject mismatched loopback hostname (Host=127.0.0.1:P vs Origin=http://localhost:P)
        st, _, raw = _raw_http(
            self.port,
            "POST",
            "/api/inspect-plan",
            headers=[
                ("Host", f"127.0.0.1:{self.port}"),
                ("Origin", f"http://localhost:{self.port}"),
                ("X-Nestra-CSRF", self.srv.csrf_token),
                ("Content-Type", "application/json"),
            ],
            body=json.dumps({"repo": str(self.repo)}).encode("utf-8"),
        )
        self.assertEqual(st, 403, raw)
        self.assertEqual(json.loads(raw)["error"], "forbidden_origin")

        # Accept SSH translated loopback port when Host and Origin match identically
        st_ssh, _, raw_ssh = _raw_http(
            self.port,
            "POST",
            "/api/inspect-plan",
            headers=[
                ("Host", "localhost:59938"),
                ("Origin", "http://localhost:59938"),
                ("X-Nestra-CSRF", self.srv.csrf_token),
                ("Content-Type", "application/json"),
            ],
            body=json.dumps({"repo": str(self.repo)}).encode("utf-8"),
        )
        self.assertEqual(st_ssh, 200, raw_ssh)

        # Reject duplicate Host / Origin / Authorization headers
        for hdr_name, hdr_val in (
            ("Host", f"127.0.0.1:{self.port}"),
            ("Origin", f"http://127.0.0.1:{self.port}"),
            ("Authorization", "Bearer abc"),
        ):
            hdrs = [("Host", f"127.0.0.1:{self.port}"), (hdr_name, hdr_val)]
            if hdr_name != "Host":
                hdrs.append((hdr_name, hdr_val))
            st_dup, _, raw_dup = _raw_http(self.port, "GET", "/api/v1/node", headers=hdrs)
            self.assertEqual(st_dup, 400, (hdr_name, raw_dup))

    def test_remote_origin_deny_by_default_and_no_csrf_leak(self) -> None:
        # Static shell on public origin must NOT embed loopback CSRF token
        st_idx, _, raw_idx = _raw_http(
            self.port, "GET", "/", headers=[("Host", "mini.tailnet.ts.net")]
        )
        self.assertEqual(st_idx, 200)
        html = raw_idx.decode("utf-8")
        self.assertNotIn(self.srv.csrf_token, html)
        self.assertIn("IS_REMOTE_GATEWAY = true", html)

        # Untrusted forwarding / tailscale headers NEVER grant access
        for route in (
            "/api/health",
            "/api/runs",
            "/api/v1/node",
            "/api/v1/runs",
            f"/api/runs/{self.run_key}",
            f"/api/v1/runs/{self.run_key}/events?once=1",
            "/api/discover-plans",
            "/api/browse",
            "/api/csrf",
        ):
            st, _, raw = _raw_http(
                self.port,
                "GET",
                route,
                headers=[
                    ("Host", "mini.tailnet.ts.net"),
                    ("Tailscale-User-Login", "owner@example.com"),
                    ("X-Forwarded-Host", f"127.0.0.1:{self.port}"),
                ],
            )
            self.assertIn(st, (401, 403), (route, st, raw))

    def test_pairing_single_use_hashed_storage_expiry_and_rate_limit(self) -> None:
        ch = self.srv.device_store.create_pairing_challenge(scopes=["read"], label="iPhone")
        body = json.dumps({"code": ch["code"], "label": "iPhone"}).encode("utf-8")
        hdrs = [
            ("Host", "mini.tailnet.ts.net"),
            ("Origin", self.public_origin),
            ("Content-Type", "application/json"),
        ]
        st1, _, raw1 = _raw_http(self.port, "POST", "/api/v1/pair/complete", headers=hdrs, body=body)
        self.assertEqual(st1, 200, raw1)
        paired = json.loads(raw1)
        self.assertTrue(paired["token"].startswith("nst_"))

        # Single-use: second redemption of the same code MUST fail
        st2, _, _ = _raw_http(self.port, "POST", "/api/v1/pair/complete", headers=hdrs, body=body)
        self.assertEqual(st2, 401)

        # Raw bearer token & pairing code MUST NOT appear in devices.json, and mode must be 0o600
        dev_file = self.auth_dir / "devices.json"
        self.assertEqual(os.stat(dev_file).st_mode & 0o777, 0o600)
        disk_text = dev_file.read_text(encoding="utf-8")
        self.assertNotIn(paired["token"], disk_text)
        self.assertNotIn(ch["code"].replace("-", ""), disk_text)

        # Rate limit after MAX_PAIR_FAILURES total failed guesses -> 429 (st2 above already counted as failure #1)
        bad_body = json.dumps({"code": "AAAA-BBBB-CCCC-DDDD"}).encode("utf-8")
        for _ in range(na.MAX_PAIR_FAILURES - 1):
            st_bad, _, _ = _raw_http(self.port, "POST", "/api/v1/pair/complete", headers=hdrs, body=bad_body)
            self.assertEqual(st_bad, 401)
        st_rl, _, raw_rl = _raw_http(self.port, "POST", "/api/v1/pair/complete", headers=hdrs, body=bad_body)
        self.assertEqual(st_rl, 429, raw_rl)
        self.assertEqual(json.loads(raw_rl)["error"], "pairing_rate_limited")

    def test_orthogonal_scopes_and_registered_project_only_remote_access(self) -> None:
        read_dev = self._pair_device(["read"], "Viewer")
        decide_dev = self._pair_device(["read", "decide"], "Controller")

        read_hdrs = [
            ("Host", "mini.tailnet.ts.net"),
            ("Origin", self.public_origin),
            ("Authorization", f"Bearer {read_dev['token']}"),
        ]
        # Read device can observe node, runs, detail, changes, projects
        for route in ("/api/v1/node", "/api/v1/runs", f"/api/v1/runs/{self.run_key}", "/api/v1/projects"):
            st, _, raw = _raw_http(self.port, "GET", route, headers=read_hdrs)
            self.assertEqual(st, 200, (route, raw))

        # Detail for remote device strips raw host paths (state_dir / worktree_path)
        _, _, detail_raw = _raw_http(self.port, "GET", f"/api/v1/runs/{self.run_key}", headers=read_hdrs)
        detail = json.loads(detail_raw)
        self.assertNotIn("state_dir", detail)
        self.assertNotIn("worktree_path", detail)

        # Read device CANNOT browse host filesystem, start runs, or manage devices
        self.assertEqual(_raw_http(self.port, "GET", "/api/browse", headers=read_hdrs)[0], 403)
        self.assertEqual(_raw_http(self.port, "GET", "/api/v1/devices", headers=read_hdrs)[0], 403)
        st_act, _, raw_act = _raw_http(
            self.port,
            "POST",
            f"/api/v1/runs/{self.run_key}/actions/stop",
            headers=read_hdrs + [("Content-Type", "application/json")],
            body=b"{}",
        )
        self.assertEqual(st_act, 403, raw_act)
        self.assertEqual(json.loads(raw_act)["error"], "insufficient_scope")

        # Decide device CANNOT pass arbitrary raw repo path remotely
        decide_hdrs = [
            ("Host", "mini.tailnet.ts.net"),
            ("Origin", self.public_origin),
            ("Authorization", f"Bearer {decide_dev['token']}"),
            ("Content-Type", "application/json"),
        ]
        st_raw_repo, _, raw_err = _raw_http(
            self.port,
            "POST",
            "/api/v1/inspect-plan",
            headers=decide_hdrs,
            body=json.dumps({"repo": str(self.repo)}).encode("utf-8"),
        )
        self.assertEqual(st_raw_repo, 403, raw_err)
        self.assertEqual(json.loads(raw_err)["error"], "remote_path_forbidden")

        # Owner registers project_id -> remote decide device CAN inspect & approve using project_id + plan_sha256
        self.srv.project_registry.register(project_id="demo", repo_path=self.repo)
        st_insp, _, raw_insp = _raw_http(
            self.port,
            "POST",
            "/api/v1/inspect-plan",
            headers=decide_hdrs,
            body=json.dumps({"project_id": "demo"}).encode("utf-8"),
        )
        self.assertEqual(st_insp, 200, raw_insp)
        preview = json.loads(raw_insp)
        self.assertNotIn("repo", preview)
        self.assertTrue(preview["plan_sha256"])

        # Missing plan_sha256 rejected for remote approval
        st_no_sha, _, _ = _raw_http(
            self.port,
            "POST",
            "/api/v1/approve",
            headers=decide_hdrs,
            body=json.dumps({"project_id": "demo", "run_id": "remote-r1"}).encode("utf-8"),
        )
        self.assertEqual(st_no_sha, 400)

        # Valid project_id + plan_sha256 succeeds
        st_ok, _, raw_ok = _raw_http(
            self.port,
            "POST",
            "/api/v1/approve",
            headers=decide_hdrs,
            body=json.dumps({"project_id": "demo", "run_id": "remote-r1", "plan_sha256": preview["plan_sha256"]}).encode("utf-8"),
        )
        self.assertEqual(st_ok, 201, raw_ok)
        self.assertNotIn("state_dir", json.loads(raw_ok))

    def test_sse_replay_token_in_url_forbidden_and_live_revocation(self) -> None:
        dev = self._pair_device(["read"], "StreamClient")
        auth_hdrs = [
            ("Host", "mini.tailnet.ts.net"),
            ("Origin", self.public_origin),
            ("Authorization", f"Bearer {dev['token']}"),
        ]
        # Token in query string MUST be refused
        st_url_tok, _, raw_ut = _raw_http(
            self.port, "GET", f"/api/v1/runs/{self.run_key}/events?token=secret&once=1", headers=auth_hdrs
        )
        self.assertEqual(st_url_tok, 400, raw_ut)
        self.assertEqual(json.loads(raw_ut)["error"], "token_in_url_forbidden")

        # Seed two v0.7.7 live runtime events in evidence/events_M1_a1.jsonl
        ev_file = self.state_dir / "evidence" / "events_M1_a1.jsonl"
        ev_file.parent.mkdir(parents=True, exist_ok=True)
        ev_file.write_text(
            json.dumps({"ts": "2026-12-15T20:00:01Z", "kind": "command_execution", "phase": "started", "credited_progress": True, "summary": "pytest -q"}) + "\n"
            + json.dumps({"ts": "2026-12-15T20:00:02Z", "kind": "command_execution", "phase": "completed", "credited_progress": True, "summary": "pytest exit=0"}) + "\n",
            encoding="utf-8",
        )

        # Initial SSE snapshot + activity events
        st_sse, hdrs_sse, raw_sse = _raw_http(
            self.port, "GET", f"/api/v1/runs/{self.run_key}/events?once=1", headers=auth_hdrs
        )
        self.assertEqual(st_sse, 200)
        self.assertIn("text/event-stream", hdrs_sse.get("content-type", ""))
        text = raw_sse.decode("utf-8")
        self.assertIn("event: snapshot", text)
        self.assertIn("pytest exit=0", text)

        # Extract cursor from first event and verify Last-Event-ID replays only newer events
        ids = [line.split(":", 1)[1].strip() for line in text.splitlines() if line.startswith("id:")]
        self.assertGreaterEqual(len(ids), 2)
        first_cursor = ids[1]
        st_rep, _, raw_rep = _raw_http(
            self.port,
            "GET",
            f"/api/v1/runs/{self.run_key}/events?once=1",
            headers=auth_hdrs + [("Last-Event-ID", first_cursor)],
        )
        self.assertEqual(st_rep, 200)
        self.assertNotIn("event: snapshot", raw_rep.decode("utf-8"))
        self.assertIn("pytest exit=0", raw_rep.decode("utf-8"))

        # Stale / mismatched cursor triggers snapshot reset
        st_gap, _, raw_gap = _raw_http(
            self.port,
            "GET",
            f"/api/v1/runs/{self.run_key}/events?once=1",
            headers=auth_hdrs + [("Last-Event-ID", "wrong-node:other:999")],
        )
        self.assertEqual(st_gap, 200)
        self.assertIn('"reason": "cursor_reset"', raw_gap.decode("utf-8"))

        # Live SSE stream disconnects immediately upon device revocation
        received = []

        def read_stream() -> None:
            st_live, _, raw_live = _raw_http(
                self.port, "GET", f"/api/v1/runs/{self.run_key}/events", headers=auth_hdrs, timeout=5.0
            )
            received.append((st_live, raw_live.decode("utf-8", "replace")))

        t = threading.Thread(target=read_stream, daemon=True)
        t.start()
        time.sleep(0.15)
        self.srv.device_store.revoke_device(dev["device_id"])
        t.join(timeout=3.0)
        self.assertFalse(t.is_alive(), "SSE stream did not terminate after device revocation")
        self.assertEqual(received[0][0], 200)
        self.assertIn("event: revoked", received[0][1])

        # Revoked token is immediately rejected on subsequent HTTP calls
        st_after, _, _ = _raw_http(self.port, "GET", "/api/v1/node", headers=auth_hdrs)
        self.assertEqual(st_after, 401)

    def test_cors_explicit_allowlist_and_csrf_refresh(self) -> None:
        dev = self._pair_device(["read"], "FederatedBrowser")
        # Preflight from explicit cors_origin succeeds and echoes exact origin (never '*')
        st_opt, hdrs_opt, _ = _raw_http(
            self.port,
            "OPTIONS",
            "/api/v1/runs",
            headers=[("Host", "mini.tailnet.ts.net"), ("Origin", self.cors_origin)],
        )
        self.assertEqual(st_opt, 204)
        self.assertEqual(hdrs_opt.get("access-control-allow-origin"), self.cors_origin)
        self.assertEqual(hdrs_opt.get("vary"), "Origin")

        # Preflight from unknown origin fails
        st_bad, _, _ = _raw_http(
            self.port,
            "OPTIONS",
            "/api/v1/runs",
            headers=[("Host", "mini.tailnet.ts.net"), ("Origin", "https://evil.example")],
        )
        self.assertEqual(st_bad, 403)

        # Cross-origin authenticated GET from allowlisted origin works
        st_get, hdrs_get, _ = _raw_http(
            self.port,
            "GET",
            "/api/v1/runs",
            headers=[
                ("Host", "mini.tailnet.ts.net"),
                ("Origin", self.cors_origin),
                ("Authorization", f"Bearer {dev['token']}"),
            ],
        )
        self.assertEqual(st_get, 200)
        self.assertEqual(hdrs_get.get("access-control-allow-origin"), self.cors_origin)

        # Loopback CSRF refresh works for same-origin loopback owner, rejected for cross-site / paired remote
        st_csrf, _, raw_csrf = _raw_http(
            self.port,
            "GET",
            "/api/csrf",
            headers=[("Host", f"127.0.0.1:{self.port}"), ("Sec-Fetch-Site", "same-origin")],
        )
        self.assertEqual(st_csrf, 200, raw_csrf)
        self.assertEqual(json.loads(raw_csrf)["csrf_token"], self.srv.csrf_token)

        st_csrf_xs, _, _ = _raw_http(
            self.port,
            "GET",
            "/api/csrf",
            headers=[("Host", f"127.0.0.1:{self.port}"), ("Sec-Fetch-Site", "cross-site")],
        )
        self.assertEqual(st_csrf_xs, 403)

    def test_t3_ancestry_hidden_and_cli_subcommands(self) -> None:
        hidden_t3 = self.root / ".t3" / "scratch" / "secret-repo"
        _init_git_repo(hidden_t3)
        _write_plan(hidden_t3)
        self.assertTrue(ng.has_hidden_t3_ancestry(hidden_t3))
        old_roots = os.environ.get("NESTRA_PROJECT_ROOTS")
        old_inc = os.environ.get("NESTRA_INCLUDE_HIDDEN_ROOTS")
        try:
            os.environ["NESTRA_PROJECT_ROOTS"] = str(hidden_t3)
            os.environ.pop("NESTRA_INCLUDE_HIDDEN_ROOTS", None)
            self.assertEqual(ui._explicit_roots(), [])
        finally:
            if old_roots is None:
                os.environ.pop("NESTRA_PROJECT_ROOTS", None)
            else:
                os.environ["NESTRA_PROJECT_ROOTS"] = old_roots
            if old_inc is not None:
                os.environ["NESTRA_INCLUDE_HIDDEN_ROOTS"] = old_inc

        # CLI: pair, devices list/revoke, projects add/list/remove, gateway
        cli = [sys.executable, str(SCRIPTS / "nestra_ui.py")]
        r_pair = subprocess.run(
            cli + ["pair", "--scopes", "read,decide", "--label", "CLI-Phone", "--auth-dir", str(self.auth_dir), "--json"],
            capture_output=True, text=True, check=True,
        )
        ch = json.loads(r_pair.stdout)
        self.assertEqual(ch["scopes"], ["decide", "read"])
        self.assertEqual(len(ch["code"].replace("-", "")), 16)

        r_gw = subprocess.run(
            cli + ["gateway", "--port", "8787", "--origin", self.public_origin, "--json"],
            capture_output=True, text=True, check=True,
        )
        gw = json.loads(r_gw.stdout)
        self.assertIn("tailscale serve", gw["serve_command"])

        r_add = subprocess.run(
            cli + ["projects", "add", "--id", "cli-proj", "--repo", str(self.repo), "--auth-dir", str(self.auth_dir), "--json"],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(r_add.stdout)["project_id"], "cli-proj")
        r_rm = subprocess.run(
            cli + ["projects", "remove", "--id", "cli-proj", "--auth-dir", str(self.auth_dir), "--json"],
            capture_output=True, text=True, check=True,
        )
        self.assertTrue(json.loads(r_rm.stdout)["removed"])

    def test_challenge_round1_regressions(self) -> None:
        # P1 #1: admin-only device CANNOT mint pairing challenge with scopes it does not hold
        admin_only = self._pair_device(["admin"], "AdminOnly")
        admin_hdrs = [
            ("Host", "mini.tailnet.ts.net"),
            ("Origin", self.public_origin),
            ("Authorization", f"Bearer {admin_only['token']}"),
            ("Content-Type", "application/json"),
        ]
        st_esc, _, raw_esc = _raw_http(
            self.port,
            "POST",
            "/api/v1/pair/start",
            headers=admin_hdrs,
            body=json.dumps({"scopes": ["read", "decide"], "label": "Escalated"}).encode("utf-8"),
        )
        self.assertEqual(st_esc, 403, raw_esc)
        self.assertEqual(json.loads(raw_esc)["error"], "scope_escalation_forbidden")

        # Admin-only device CAN mint a challenge limited to its own subset (["admin"])
        st_sub, _, raw_sub = _raw_http(
            self.port,
            "POST",
            "/api/v1/pair/start",
            headers=admin_hdrs,
            body=json.dumps({"scopes": ["admin"], "label": "SubAdmin"}).encode("utf-8"),
        )
        self.assertEqual(st_sub, 201, raw_sub)

        # P2 #1: public_origin overlapping loopback MUST be rejected at configuration time
        with self.assertRaises(ValueError):
            ng.normalize_origin("https://localhost:8443", allow_http_loopback=False, reject_loopback=True)
        with self.assertRaises(ValueError):
            ui.start_ui_server(runs_root=self.runs_root, auth_dir=self.auth_dir, public_origins=["https://127.0.0.1:8443"])

        # P2 #5: remote /api/runs and /api/v1/runs strip state_dir
        read_dev = self._pair_device(["read"], "ListReader")
        read_hdrs = [
            ("Host", "mini.tailnet.ts.net"),
            ("Origin", self.public_origin),
            ("Authorization", f"Bearer {read_dev['token']}"),
        ]
        for path in ("/api/runs", "/api/v1/runs"):
            st_l, _, raw_l = _raw_http(self.port, "GET", path, headers=read_hdrs)
            self.assertEqual(st_l, 200, raw_l)
            for item in json.loads(raw_l)["runs"]:
                self.assertNotIn("state_dir", item)
                self.assertNotIn("worktree_path", item)

        # P2 #2: SSE cursor stays strictly monotonic past 80 rows AND worker files never displace challenge events
        ev_dir = self.state_dir / "evidence"
        ev_dir.mkdir(parents=True, exist_ok=True)
        wfile = ev_dir / "events_M1_a1.jsonl"
        lines_80 = [
            json.dumps({"ts": f"2026-12-15T21:00:{i // 60:02d}Z", "kind": "command_execution", "credited_progress": True, "summary": f"row-{i}"})
            for i in range(1, 81)
        ]
        wfile.write_text("\n".join(lines_80) + "\n", encoding="utf-8")
        # Also create 4 worker files + 1 challenge file to verify challenge event is never displaced
        for idx in range(2, 6):
            (ev_dir / f"events_M{idx}_a1.jsonl").write_text(
                json.dumps({"ts": f"2026-12-15T21:05:0{idx}Z", "kind": "worker", "credited_progress": True, "summary": f"w-{idx}"}) + "\n",
                encoding="utf-8",
            )
        (ev_dir / "challenge_events_M1_a1.jsonl").write_text(
            json.dumps({"ts": "2026-12-15T21:06:00Z", "kind": "challenge_check", "credited_progress": True, "summary": "challenge-visible"}) + "\n",
            encoding="utf-8",
        )
        evs_before = ng.collect_run_stream_events(node_id=self.srv.node_id, run_key=self.run_key, state_dir=self.state_dir)
        self.assertTrue(any(e["summary"] == "challenge-visible" for e in evs_before))
        last_cursor_80 = evs_before[-1]["cursor"]

        # Append row 81 -> replay from last_cursor_80 MUST deliver row 81 (never empty!)
        with wfile.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": "2026-12-15T21:07:00Z", "kind": "command_execution", "credited_progress": True, "summary": "row-81-new"}) + "\n")
        st_r81, _, raw_r81 = _raw_http(
            self.port,
            "GET",
            f"/api/v1/runs/{self.run_key}/events?once=1",
            headers=read_hdrs + [("Last-Event-ID", last_cursor_80)],
        )
        self.assertEqual(st_r81, 200)
        self.assertIn("row-81-new", raw_r81.decode("utf-8"))

        # P2 #3: MissionControlServer defaults to na.default_auth_dir() even with custom runs_root
        old_ad = os.environ.get("NESTRA_AUTH_DIR")
        try:
            os.environ["NESTRA_AUTH_DIR"] = str(self.auth_dir)
            srv2, _ = ui.start_ui_server(runs_root=self.root / "other-runs")
            try:
                self.assertEqual(srv2.device_store.auth_dir.resolve(), self.auth_dir.resolve())
            finally:
                srv2.server_close()
        finally:
            if old_ad is None:
                os.environ.pop("NESTRA_AUTH_DIR", None)
            else:
                os.environ["NESTRA_AUTH_DIR"] = old_ad

    def test_challenge_round2_same_second_tie_and_large_file_sse_replay(self) -> None:
        read_dev = self._pair_device(["read"], "LargeStreamReader")
        read_hdrs = [
            ("Host", "mini.tailnet.ts.net"),
            ("Origin", self.public_origin),
            ("Authorization", f"Bearer {read_dev['token']}"),
        ]
        # 1) Same-second journal + worker tie: appending a worker event with the exact same timestamp
        #    as the latest journal entry must deliver ONLY the new worker event (no duplicate APPROVED).
        j_path = self.state_dir / "journal.jsonl"
        j_entries, _ = nr._read_journal(j_path)
        same_ts = str(j_entries[-1].get("ts") or "2026-12-15T21:10:00Z")

        st0, _, raw0 = _raw_http(self.port, "GET", f"/api/v1/runs/{self.run_key}/events?once=1", headers=read_hdrs)
        self.assertEqual(st0, 200)
        ids0 = [l.split(":", 1)[1].strip() for l in raw0.decode("utf-8").splitlines() if l.startswith("id:")]
        cur_before = ids0[-1]

        ev_dir = self.state_dir / "evidence"
        ev_dir.mkdir(parents=True, exist_ok=True)
        wfile = ev_dir / "events_M1_a1.jsonl"
        wfile.write_text(
            json.dumps({"ts": same_ts, "kind": "command_execution", "credited_progress": True, "summary": "same-second-worker-ev"}) + "\n",
            encoding="utf-8",
        )
        st1, _, raw1 = _raw_http(
            self.port,
            "GET",
            f"/api/v1/runs/{self.run_key}/events?once=1",
            headers=read_hdrs + [("Last-Event-ID", cur_before)],
        )
        self.assertEqual(st1, 200)
        rep1 = raw1.decode("utf-8")
        self.assertIn("same-second-worker-ev", rep1)
        self.assertNotIn("APPROVED", rep1)

        # 2) Large event file (>2 MiB, 26,000 rows): cursor must keep advancing cleanly with no 2 MiB freeze!
        pad = "x" * 90
        big_lines = [
            f'{{"ts":"2026-12-15T21:15:00Z","kind":"step","credited_progress":true,"summary":"r{i}-{pad}"}}'
            for i in range(1, 26000)
        ]
        wfile.write_text("\n".join(big_lines) + "\n", encoding="utf-8")
        self.assertGreater(wfile.stat().st_size, 2 * 1024 * 1024)

        st_big, _, raw_big = _raw_http(self.port, "GET", f"/api/v1/runs/{self.run_key}/events?once=1", headers=read_hdrs)
        self.assertEqual(st_big, 200)
        ids_big = [l.split(":", 1)[1].strip() for l in raw_big.decode("utf-8").splitlines() if l.startswith("id:")]
        cur_25999 = ids_big[-1]
        self.assertIn(".25999.", cur_25999)

        with wfile.open("a", encoding="utf-8") as f:
            f.write('{"ts":"2026-12-15T21:15:01Z","kind":"step","credited_progress":true,"summary":"row-26000-live"}\n')
        st_26k, _, raw_26k = _raw_http(
            self.port,
            "GET",
            f"/api/v1/runs/{self.run_key}/events?once=1",
            headers=read_hdrs + [("Last-Event-ID", cur_25999)],
        )
        self.assertEqual(st_26k, 200)
        self.assertIn("row-26000-live", raw_26k.decode("utf-8"))
        self.assertIn(".26000.", raw_26k.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
