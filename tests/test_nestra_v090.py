#!/usr/bin/env python3
"""Comprehensive security & functional tests for Nestra v0.9.0:
- Installable PWA shell (static-shell-only sw.js, manifest, icons)
- Two-Way Project Chat (read-only Consult + immutable Plan drafts + bound decide approval)
- Decision Inbox (QUESTION_OPENED -> WAITING_FOR_OWNER -> durable inbox queue -> runner-only flock commit)
- Crash-replay idempotency & deadline preservation
- Host-local SecretProvider, minimal subprocess env, FD delivery & RedactionGuard canary checks
- Zero-content WebPush with audited system OpenSSL VAPID ES256 signing & SSRF endpoint checks
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skill" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import nestra_auth as na  # noqa: E402
import nestra_chat as nc  # noqa: E402
import nestra_push as np  # noqa: E402
import nestra_run as nr  # noqa: E402
import nestra_secrets as ns  # noqa: E402
import nestra_ui as ui  # noqa: E402


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _raw_http(
    port: int,
    method: str,
    path: str,
    *,
    headers: list[tuple[str, str]] | None = None,
    body: bytes = b"",
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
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


class TestNestraV090(unittest.TestCase):
    def setUp(self) -> None:
        offline = mock.patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED="1")
        offline.start()
        self.addCleanup(offline.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.runs_root = self.root / "runs"
        self.auth_dir = self.root / "auth"
        self.repo = self.root / "app-repo"
        _init_git_repo(self.repo)
        self.public_origin = "https://node.tailnet.ts.net"
        self.srv, _ = ui.start_ui_server(
            runs_root=self.runs_root,
            auth_dir=self.auth_dir,
            public_origins=[self.public_origin],
        )
        self.port = int(self.srv.server_port)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def _pair(self, scopes: list[str], label: str) -> list[tuple[str, str]]:
        ch = self.srv.device_store.create_pairing_challenge(scopes=scopes, label=label)
        st, _, raw = _raw_http(
            self.port,
            "POST",
            "/api/v1/pair/complete",
            headers=[("Host", "node.tailnet.ts.net"), ("Origin", self.public_origin), ("Content-Type", "application/json")],
            body=json.dumps({"code": ch["code"], "label": label}).encode("utf-8"),
        )
        self.assertEqual(st, 200, raw)
        tok = json.loads(raw)["token"]
        return [
            ("Host", "node.tailnet.ts.net"),
            ("Origin", self.public_origin),
            ("Authorization", f"Bearer {tok}"),
            ("Content-Type", "application/json"),
        ]

    def test_pwa_static_shell_only_and_icons(self) -> None:
        hdrs = [("Host", "node.tailnet.ts.net")]
        st_m, h_m, raw_m = _raw_http(self.port, "GET", "/manifest.webmanifest", headers=hdrs)
        self.assertEqual(st_m, 200)
        self.assertIn("manifest+json", h_m.get("content-type", ""))
        manifest = json.loads(raw_m)
        self.assertEqual(manifest["display"], "standalone")

        st_sw, h_sw, raw_sw = _raw_http(self.port, "GET", "/sw.js", headers=hdrs)
        self.assertEqual(st_sw, 200)
        sw = raw_sw.decode("utf-8")
        # Must NEVER cache /api/, Authorization, X-Nestra-CSRF, or authenticated shell HTML
        self.assertIn('pathname.startsWith("/api/")', sw)
        self.assertIn('req.headers.get("Authorization")', sw)
        self.assertIn("Nestra czeka na decyzj", sw)

        st_png, h_png, raw_png = _raw_http(self.port, "GET", "/icon-192.png", headers=hdrs)
        self.assertEqual(st_png, 200)
        self.assertEqual(h_png.get("content-type"), "image/png")
        self.assertTrue(raw_png.startswith(b"\x89PNG\r\n\x1a\n"))

        st_svg, h_svg, raw_svg = _raw_http(self.port, "GET", "/icon.svg", headers=hdrs)
        self.assertEqual(st_svg, 200)
        self.assertEqual(h_svg.get("content-type"), "image/svg+xml")
        self.assertIn(b"<svg", raw_svg)

    def test_project_chat_consult_and_immutable_plan_draft_binding(self) -> None:
        self.srv.project_registry.register(project_id="app", repo_path=self.repo)
        read_hdrs = self._pair(["read"], "Reader")
        chat_hdrs = self._pair(["read", "chat"], "Chatter")
        decide_hdrs = self._pair(["read", "decide"], "Decider")

        # Read-only cannot create drafts
        st_ro, _, _ = _raw_http(
            self.port,
            "POST",
            "/api/v1/drafts",
            headers=read_hdrs,
            body=json.dumps({"project_id": "app", "vision": "Add dark mode toggle and verify cleanly."}).encode("utf-8"),
        )
        self.assertEqual(st_ro, 403)

        # Chat device CANNOT pass raw repo path remotely
        st_raw, _, raw_err = _raw_http(
            self.port,
            "POST",
            "/api/v1/drafts",
            headers=chat_hdrs,
            body=json.dumps({"repo": str(self.repo), "vision": "Add feature X cleanly."}).encode("utf-8"),
        )
        self.assertEqual(st_raw, 403, raw_err)

        # Chat device creates immutable draft via registered project_id
        st_dr, _, raw_dr = _raw_http(
            self.port,
            "POST",
            "/api/v1/drafts",
            headers=chat_hdrs,
            body=json.dumps({
                "project_id": "app",
                "vision": "Build invoice export. Verify PDF output.",
                "secrets": ["INVOICE_API_KEY"],
            }).encode("utf-8"),
        )
        self.assertEqual(st_dr, 201, raw_dr)
        draft = json.loads(raw_dr)
        self.assertNotIn("repo_path", draft)
        self.assertEqual(draft["secrets"], ["INVOICE_API_KEY"])

        # Chat-only device CANNOT approve the draft (hard separation of chat vs decide!)
        approve_payload = {
            "node_id": draft["node_id"],
            "base_commit": draft["base_commit"],
            "plan_sha256": draft["plan_sha256"],
            "run_id": "draft-run-1",
        }
        st_chat_app, _, _ = _raw_http(
            self.port,
            "POST",
            f"/api/v1/drafts/{draft['draft_id']}/approve",
            headers=chat_hdrs,
            body=json.dumps(approve_payload).encode("utf-8"),
        )
        self.assertEqual(st_chat_app, 403)

        # Decide device fails if plan_sha256 or node_id or base_commit mismatches
        for bad_field, bad_val in (
            ("node_id", "node-wrong"),
            ("base_commit", "0" * 40),
            ("plan_sha256", "f" * 64),
        ):
            bad = dict(approve_payload, **{bad_field: bad_val})
            st_m, _, _ = _raw_http(
                self.port,
                "POST",
                f"/api/v1/drafts/{draft['draft_id']}/approve",
                headers=decide_hdrs,
                body=json.dumps(bad).encode("utf-8"),
            )
            self.assertEqual(st_m, 400, bad_field)

        # Decide device approves with exact bindings -> 201
        st_ok, _, raw_ok = _raw_http(
            self.port,
            "POST",
            f"/api/v1/drafts/{draft['draft_id']}/approve",
            headers=decide_hdrs,
            body=json.dumps(approve_payload).encode("utf-8"),
        )
        self.assertEqual(st_ok, 201, raw_ok)
        run_key = json.loads(raw_ok)["run_key"]

        # Re-approving same draft -> 409
        st_dup, _, _ = _raw_http(
            self.port,
            "POST",
            f"/api/v1/drafts/{draft['draft_id']}/approve",
            headers=decide_hdrs,
            body=json.dumps(approve_payload).encode("utf-8"),
        )
        self.assertEqual(st_dup, 409)

        # Consult read-only chat works for `chat` scope and never touches worktree or approves
        st_c, _, raw_c = _raw_http(
            self.port,
            "POST",
            f"/api/v1/runs/{run_key}/chat/consult",
            headers=chat_hdrs,
            body=json.dumps({"message": "What is the current progress? Use token sk-live-secretcanary999999999999"}).encode("utf-8"),
        )
        self.assertEqual(st_c, 200, raw_c)
        c_data = json.loads(raw_c)
        self.assertFalse(c_data["entry"]["authorized_execution"])
        self.assertNotIn("sk-live-secretcanary999999999999", json.dumps(c_data))
        self.assertIn("[REDACTED:SECRET]", c_data["entry"]["question"])

        # Base-commit drift detection: new commit on repo invalidates earlier draft approval
        st_dr2, _, raw_dr2 = _raw_http(
            self.port,
            "POST",
            "/api/v1/drafts",
            headers=chat_hdrs,
            body=json.dumps({"project_id": "app", "vision": "Second vision before head moves."}).encode("utf-8"),
        )
        self.assertEqual(st_dr2, 201)
        draft2 = json.loads(raw_dr2)
        (self.repo / "README.md").write_text("moved\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "advance"], cwd=self.repo, check=True, capture_output=True)
        st_drift, _, raw_drift = _raw_http(
            self.port,
            "POST",
            f"/api/v1/drafts/{draft2['draft_id']}/approve",
            headers=decide_hdrs,
            body=json.dumps({
                "node_id": draft2["node_id"],
                "base_commit": draft2["base_commit"],
                "plan_sha256": draft2["plan_sha256"],
                "run_id": "draft-drift",
            }).encode("utf-8"),
        )
        self.assertEqual(st_drift, 400, raw_drift)
        self.assertIn("draft_base_commit_mismatch", raw_drift.decode("utf-8"))

    def test_decision_inbox_single_writer_crash_replay_and_zero_content_push(self) -> None:
        # Prepare a plan + worker that opens a question on attempt 1, then uses the committed owner answer on attempt 2!
        plan = {
            "version": "0.6",
            "goal": "PrivateProjectNameShouldNeverLeakInPush",
            "criteria": [{"id": "C1", "text": "decision recorded", "check": ["sh", "-c", "grep -q OptionB answer.txt"]}],
            "limits": {"wall_s": 120, "sessions": 4, "retries": 3, "session_s": 60},
            "milestones": [
                {
                    "id": "M1",
                    "title": "Ask owner then implement",
                    "task": "Write decision to answer.txt",
                    "covers": ["C1"],
                    "allowed_scope": ["answer.txt"],
                    "verify": [["sh", "-c", "grep -q OptionB answer.txt"]],
                    "risk": [],
                }
            ],
        }
        pdir = self.repo / ".nestra"
        pdir.mkdir(exist_ok=True)
        pfile = pdir / "plan.json"
        pfile.write_text(json.dumps(plan), encoding="utf-8")
        res = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pfile), run_id="inbox-run")
        run_key = res["run_key"]
        state_dir = Path(res["state_dir"])

        worker_script = self.root / "ask_worker.py"
        worker_script.write_text(
            "import json, os\n"
            "from pathlib import Path\n"
            "prompt = Path(os.environ['NESTRA_PROMPT_FILE']).read_text(encoding='utf-8')\n"
            "if 'Owner answer: OptionB' not in prompt:\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({\n"
            "        'question_id': 'q-choice-1',\n"
            "        'prompt': 'Pick storage engine (secret project details)?',\n"
            "        'options': ['OptionA', 'OptionB'],\n"
            "    }), encoding='utf-8')\n"
            "else:\n"
            "    Path('answer.txt').write_text('OptionB\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )

        # Register push subscription & capture dispatched push payload
        push_captured: list[tuple[str, dict[str, str], bytes]] = []
        self.srv.push_manager.register_subscription(endpoint="https://push.example.com/sub/1")

        def fake_sender(ep: str, hdrs: dict[str, str], body: bytes) -> int:
            push_captured.append((ep, hdrs, body))
            return 201

        rc1, out1 = nr.execute_run(
            state_dir=state_dir,
            is_resume=False,
            worker_argv=[sys.executable, str(worker_script)],
            push_notifier=lambda: self.srv.push_manager.notify_decision_needed(sender=fake_sender),
        )
        self.assertEqual(rc1, nr.EXIT_WAITING, out1)
        self.assertEqual(out1["status"], "WAITING_FOR_OWNER")

        # Verify zero-content push invariant: ONLY generic body + opaque notification_id (zero project/question text!)
        self.assertEqual(len(push_captured), 1)
        _, p_hdrs, p_body = push_captured[0]
        self.assertTrue(p_hdrs["Authorization"].startswith("vapid t="))
        p_json = json.loads(p_body.decode("utf-8"))
        self.assertEqual(p_json["body"], np.GENERIC_PUSH_MESSAGE)
        self.assertNotIn("PrivateProjectName", p_body.decode("utf-8"))
        self.assertNotIn("storage engine", p_body.decode("utf-8"))
        self.assertNotIn("inbox-run", p_body.decode("utf-8"))
        self.assertTrue(p_json["notification_id"].startswith("notif_"))

        # Verify GET /api/v1/inbox returns the open question
        chat_hdrs = self._pair(["read", "chat"], "ChatOnly")
        decide_hdrs = self._pair(["read", "decide"], "DecidePhone")
        st_in, _, raw_in = _raw_http(self.port, "GET", "/api/v1/inbox", headers=decide_hdrs)
        self.assertEqual(st_in, 200, raw_in)
        items = json.loads(raw_in)["items"]
        self.assertEqual(len(items), 1)
        oq = items[0]["open_question"]
        self.assertEqual(oq["question_id"], "q-choice-1")

        # Chat-only device CANNOT answer blocking question (403)
        st_deny, _, _ = _raw_http(
            self.port,
            "POST",
            f"/api/v1/runs/{run_key}/questions/q-choice-1/answer",
            headers=chat_hdrs,
            body=json.dumps({"answer": "OptionB", "expected_state_seq": oq["seq"], "idempotency_key": "idem-0001"}).encode("utf-8"),
        )
        self.assertEqual(st_deny, 403)

        # Wrong expected_state_seq rejected (400)
        st_bad_seq, _, _ = _raw_http(
            self.port,
            "POST",
            f"/api/v1/runs/{run_key}/questions/q-choice-1/answer",
            headers=decide_hdrs,
            body=json.dumps({"answer": "OptionB", "expected_state_seq": oq["seq"] + 99, "idempotency_key": "idem-bad"}).encode("utf-8"),
        )
        self.assertEqual(st_bad_seq, 400)

        # Journal BEFORE gateway answer
        journal_before = (state_dir / "journal.jsonl").read_text(encoding="utf-8")

        # Decide device queues answer via Gateway -> 202 (journal.jsonl MUST NOT be mutated by Gateway!)
        st_ans, _, raw_ans = _raw_http(
            self.port,
            "POST",
            f"/api/v1/runs/{run_key}/questions/q-choice-1/answer",
            headers=decide_hdrs,
            body=json.dumps({"answer": "OptionB", "expected_state_seq": oq["seq"], "idempotency_key": "idem-0001"}).encode("utf-8"),
        )
        self.assertEqual(st_ans, 202, raw_ans)
        self.assertEqual((state_dir / "journal.jsonl").read_text(encoding="utf-8"), journal_before)

        # Managed questions accept the answer but a paired device cannot launch or schedule a handoff.
        marker = state_dir / "pipeline.json"
        marker.write_text("{}")
        try:
            with mock.patch.object(ui, "launch_detached_run") as spawn:
                code, _, raw = _raw_http(self.port, "POST",
                    f"/api/v1/runs/{run_key}/questions/q-choice-1/answer", headers=decide_hdrs,
                    body=json.dumps(dict(answer="OptionB", expected_state_seq=oq["seq"],
                                         idempotency_key="idem-0001", resume=True)).encode())
                self.assertEqual(code, 202)
                self.assertEqual(json.loads(raw)["launch"]["error"], "mac_launch_required")
                spawn.assert_not_called()
        finally:
            marker.unlink()

        # Duplicate with same idempotency_key -> idempotent 202 (duplicate=True)
        st_dup, _, raw_dup = _raw_http(
            self.port,
            "POST",
            f"/api/v1/runs/{run_key}/questions/q-choice-1/answer",
            headers=decide_hdrs,
            body=json.dumps({"answer": "OptionB", "expected_state_seq": oq["seq"], "idempotency_key": "idem-0001"}).encode("utf-8"),
        )
        self.assertEqual(st_dup, 202)
        self.assertTrue(json.loads(raw_dup)["duplicate"])

        # Runner alone resumes under flock, commits QUESTION_ANSWERED once, and completes milestone!
        rc2, out2 = nr.execute_run(
            state_dir=state_dir,
            is_resume=True,
            worker_argv=[sys.executable, str(worker_script)],
        )
        self.assertEqual(rc2, nr.EXIT_OK, out2)
        self.assertEqual(out2["status"], "COMPLETED")
        entries, _ = nr._read_journal(state_dir / "journal.jsonl")
        answered_events = [e for e in entries if e.get("event") == "QUESTION_ANSWERED"]
        self.assertEqual(len(answered_events), 1)
        self.assertEqual(answered_events[0]["evidence"]["answer"], "OptionB")

    def test_host_local_secret_fd_delivery_minimal_env_and_canary_redaction(self) -> None:
        canary_approved = "CANARY_APPROVED_VALUE_99441122"
        canary_unrelated = "sk_live_UNRELATED_HOST_CRED_77889900"

        # Invalid secret reference (looks like a value, not a ref name) rejected
        with self.assertRaises(ValueError):
            ns.validate_secret_refs(["sk-live-not-a-ref"])

        plan = {
            "version": "0.6",
            "goal": "Use host-local secret safely via FD without leaking canary.",
            "secrets": ["CANARY_API_KEY"],
            "criteria": [{"id": "C1", "text": "verified secret len", "check": ["sh", "-c", "grep -q OK_FD sec_check.txt"]}],
            "limits": {"wall_s": 120, "sessions": 2, "retries": 1, "session_s": 60},
            "milestones": [
                {
                    "id": "M1",
                    "title": "Read secret from FD",
                    "task": "Verify FD delivery and minimal env",
                    "covers": ["C1"],
                    "allowed_scope": ["sec_check.txt"],
                    "verify": [["sh", "-c", "grep -q OK_FD sec_check.txt"]],
                    "risk": [],
                }
            ],
        }
        pdir = self.repo / ".nestra"
        pdir.mkdir(exist_ok=True)
        pfile = pdir / "plan.json"
        pfile.write_text(json.dumps(plan), encoding="utf-8")
        res = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pfile), run_id="sec-run")
        state_dir = Path(res["state_dir"])

        # Worker checks: (1) unrelated host secret stripped from env, (2) approved secret NOT in env,
        # (3) approved secret readable from NESTRA_SECRET_FD, (4) deliberately prints canary to stdout & structured event!
        worker_script = self.root / "sec_worker.py"
        worker_script.write_text(
            "import json, os\n"
            "from pathlib import Path\n"
            "assert 'STRIPE_SECRET_KEY' not in os.environ, 'unrelated host secret leaked into worker env!'\n"
            "assert 'CANARY_API_KEY' not in os.environ, 'FD-delivered secret leaked into env!'\n"
            "assert 'NESTRA_SECRET_CANARY_API_KEY' not in os.environ, 'NESTRA_SECRET_* leaked into env!'\n"
            "fd = int(os.environ['NESTRA_SECRET_FD'])\n"
            "with os.fdopen(fd, 'r', encoding='utf-8') as f:\n"
            "    bundle = json.load(f)\n"
            "val = bundle['CANARY_API_KEY']\n"
            "print(json.dumps({'nestra_progress': 'leaked=' + val}), flush=True)\n"
            "print('raw_leak=' + val, flush=True)\n"
            "Path('sec_check.txt').write_text('OK_FD\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )

        old_env = dict(os.environ)
        try:
            os.environ["STRIPE_SECRET_KEY"] = canary_unrelated
            os.environ["NESTRA_SECRET_CANARY_API_KEY"] = canary_approved
            provider = ns.EnvPrefixSecretProvider(os.environ)
            rc, out = nr.execute_run(
                state_dir=state_dir,
                is_resume=False,
                worker_argv=[sys.executable, str(worker_script)],
                secret_provider=provider,
                secret_delivery="fd",
            )
        finally:
            os.environ.clear()
            os.environ.update(old_env)

        self.assertEqual(rc, nr.EXIT_OK, out)
        # Canary MUST NOT appear ANYWHERE in state_dir (approval, journal, worker logs, events_*.jsonl, digest.*)!
        for path in state_dir.rglob("*"):
            if path.is_file() and ".git" not in path.parts:
                content = path.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn(canary_approved, content, f"Canary leaked into {path}")
                self.assertNotIn(canary_unrelated, content, f"Unrelated host secret leaked into {path}")
        ev_text = (state_dir / "evidence" / "events_M1_a1.jsonl").read_text(encoding="utf-8")
        self.assertIn("[REDACTED:SECRET]", ev_text)

    def test_push_ssrf_endpoint_rejection_and_openssl_vapid_signing(self) -> None:
        for bad_ep in (
            "http://push.example.com/sub",
            "https://127.0.0.1/sub",
            "https://localhost/sub",
            "https://169.254.169.254/latest/meta-data",
            "https://10.0.0.1/sub",
            "https://user:pass@push.example.com/sub",
        ):
            with self.assertRaises(ValueError, msg=bad_ep):
                np.validate_push_endpoint(bad_ep)

        vapid = self.srv.push_manager.sign_vapid_jwt(audience="https://push.example.com")
        self.assertEqual(len(vapid["jwt"].split(".")), 3)
        self.assertEqual(os.stat(self.auth_dir / "vapid.pem").st_mode & 0o777, 0o600)

    def test_v090_challenge_round1_regressions(self) -> None:
        # P2 #6: sw.js only deletes nestra-shell-* caches, preserving unrelated same-origin caches
        self.assertIn('k.startsWith("nestra-shell-") && k !== CACHE', ui.PWA_SW_JS.decode("utf-8"))
        # P2 #5: setInterval only calls refreshAll(), never resets activeDraft
        self.assertIn("setInterval(() => { if (!refreshing) refreshAll(); }, 2500);", ui.HTML_TEMPLATE)

        # P1 #1: Concurrent parallel draft approvals -> strictly ONE 201 and ONE 409!
        self.srv.project_registry.register(project_id="race-app", repo_path=self.repo)
        chat_hdrs = self._pair(["read", "chat"], "RaceChat")
        decide_hdrs = self._pair(["read", "decide"], "RaceDecide")
        st_d, _, raw_d = _raw_http(
            self.port,
            "POST",
            "/api/v1/drafts",
            headers=chat_hdrs,
            body=json.dumps({"project_id": "race-app", "vision": "Concurrent draft approval serialization test."}).encode("utf-8"),
        )
        self.assertEqual(st_d, 201, raw_d)
        draft = json.loads(raw_d)

        barrier = threading.Barrier(2)
        results: list[int] = []
        lock = threading.Lock()

        def approve_worker(rid: str) -> None:
            barrier.wait()
            st, _, _ = _raw_http(
                self.port,
                "POST",
                f"/api/v1/drafts/{draft['draft_id']}/approve",
                headers=decide_hdrs,
                body=json.dumps({
                    "node_id": draft["node_id"],
                    "base_commit": draft["base_commit"],
                    "plan_sha256": draft["plan_sha256"],
                    "run_id": rid,
                }).encode("utf-8"),
            )
            with lock:
                results.append(st)

        t1 = threading.Thread(target=approve_worker, args=("race-1",))
        t2 = threading.Thread(target=approve_worker, args=("race-2",))
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)
        self.assertEqual(sorted(results), [201, 409])

        # P1 #3 + P2 #1 + P2 #2: Provisional OptionA in dirty worktree MUST NOT be committed when owner selects OptionB,
        # torn inbox tail MUST be repaired atomically, and conflicting committed idempotency_key MUST return 400!
        plan = {
            "version": "0.6",
            "goal": "Decision overrides provisional dirty worktree",
            "criteria": [{"id": "C1", "text": "choice file exists", "check": ["sh", "-c", "test -f choice.txt"]}],
            "limits": {"wall_s": 120, "sessions": 4, "retries": 3, "session_s": 60},
            "milestones": [
                {
                    "id": "M1",
                    "title": "Choice milestone",
                    "task": "Honor owner decision",
                    "covers": ["C1"],
                    "allowed_scope": ["choice.txt"],
                    "verify": [["sh", "-c", "test -f choice.txt"]],
                    "risk": [],
                }
            ],
        }
        pdir = self.repo / ".nestra"
        pdir.mkdir(exist_ok=True)
        pfile = pdir / "plan.json"
        pfile.write_text(json.dumps(plan), encoding="utf-8")
        app_res = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pfile), run_id="override-run")
        run_key = app_res["run_key"]
        st_dir = Path(app_res["state_dir"])

        # Worker writes provisional OptionA AND asks question on attempt 1; writes OptionB on attempt 2!
        w_prov = self.root / "prov_worker.py"
        w_prov.write_text(
            "import json, os\nfrom pathlib import Path\n"
            "prompt = Path(os.environ['NESTRA_PROMPT_FILE']).read_text(encoding='utf-8')\n"
            "if 'Owner answer: OptionB' not in prompt:\n"
            "    Path('choice.txt').write_text('OptionA\\n', encoding='utf-8')\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q-ov', 'prompt': 'Pick A or B?'}), encoding='utf-8')\n"
            "else:\n"
            "    Path('choice.txt').write_text('OptionB\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )
        rc1, out1 = nr.execute_run(state_dir=st_dir, is_resume=False, worker_argv=[sys.executable, str(w_prov)], push_notifier=lambda: None)
        self.assertEqual(rc1, nr.EXIT_WAITING, out1)
        q_seq = out1["open_question"]["seq"]

        # P2 #1: Simulate a torn trailing line (no newline) in inbox_queue.jsonl before queueing OptionB!
        q_path = st_dir / "evidence" / "inbox_queue.jsonl"
        q_path.write_text('{"corrupt_partial_line": true', encoding="utf-8")
        st_q, _, raw_q = _raw_http(
            self.port,
            "POST",
            f"/api/v1/runs/{run_key}/questions/q-ov/answer",
            headers=decide_hdrs,
            body=json.dumps({"answer": "OptionB", "expected_state_seq": q_seq, "idempotency_key": "idem-ov-1"}).encode("utf-8"),
        )
        self.assertEqual(st_q, 202, raw_q)

        # Resume MUST suppress dirty-worktree recovery of OptionA and run fresh worker producing OptionB!
        rc2, out2 = nr.execute_run(state_dir=st_dir, is_resume=True, worker_argv=[sys.executable, str(w_prov)], push_notifier=lambda: None)
        self.assertEqual(rc2, nr.EXIT_OK, out2)
        wt_choice = (st_dir / "worktree" / "choice.txt").read_text(encoding="utf-8").strip()
        self.assertEqual(wt_choice, "OptionB")

        # P2 #2: Conflicting retry with already-committed idempotency_key MUST return 400 (NOT 202 already_committed)!
        st_conf, _, raw_conf = _raw_http(
            self.port,
            "POST",
            f"/api/v1/runs/{run_key}/questions/q-ov/answer",
            headers=decide_hdrs,
            body=json.dumps({"answer": "OptionA", "expected_state_seq": q_seq + 5, "idempotency_key": "idem-ov-1"}).encode("utf-8"),
        )
        self.assertEqual(st_conf, 400, raw_conf)
        self.assertIn("idempotency_key_conflict", raw_conf.decode("utf-8"))

        # P2 #3 & P2 #4: Answer arriving during slow push delivery is consumed immediately AND push time charges wall_s!
        plan_push = dict(plan, limits={"wall_s": 1, "sessions": 4, "retries": 3, "session_s": 60})
        pfile.write_text(json.dumps(plan_push), encoding="utf-8")
        app_push = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pfile), run_id="push-wall")
        st_push = Path(app_push["state_dir"])
        import time as _t
        rc_pw, out_pw = nr.execute_run(
            state_dir=st_push,
            is_resume=False,
            worker_argv=[sys.executable, str(w_prov)],
            push_notifier=lambda: _t.sleep(1.1),
        )
        self.assertEqual(rc_pw, nr.EXIT_BUDGET, out_pw)
        self.assertGreaterEqual(nr.get_status(st_push)["wall_used_s"], 1.0)

    def test_v090_challenge_round2_regressions(self) -> None:
        # 1) P1: Missing-executable launch_err (and SIGKILL after START) MUST NOT consume pending answer
        #    or allow dirty-worktree recovery to commit provisional OptionA!
        plan = {
            "version": "0.6",
            "goal": "Post-START failure must not commit provisional OptionA",
            "criteria": [{"id": "C1", "text": "choice exists", "check": ["sh", "-c", "test -f choice.txt"]}],
            "limits": {"wall_s": 120, "sessions": 6, "retries": 5, "session_s": 60},
            "milestones": [
                {
                    "id": "M1",
                    "title": "Choice after failure",
                    "task": "Honor owner decision",
                    "covers": ["C1"],
                    "allowed_scope": ["choice.txt"],
                    "verify": [["sh", "-c", "test -f choice.txt"]],
                    "risk": [],
                }
            ],
        }
        pdir = self.repo / ".nestra"
        pdir.mkdir(exist_ok=True)
        pfile = pdir / "plan.json"
        pfile.write_text(json.dumps(plan), encoding="utf-8")
        app_res = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pfile), run_id="post-start-fail")
        st_dir = Path(app_res["state_dir"])

        w_prov = self.root / "prov_r2.py"
        w_prov.write_text(
            "import json, os\nfrom pathlib import Path\n"
            "prompt = Path(os.environ['NESTRA_PROMPT_FILE']).read_text(encoding='utf-8')\n"
            "if 'Owner answer: OptionB' not in prompt:\n"
            "    Path('choice.txt').write_text('OptionA\\n', encoding='utf-8')\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q-same', 'prompt': 'Pick?'}), encoding='utf-8')\n"
            "elif 'Owner answer: FinalC' not in prompt and not Path('second_asked.flag').exists():\n"
            "    Path('choice.txt').write_text('OptionB\\n', encoding='utf-8')\n"
            "    Path('second_asked.flag').write_text('1', encoding='utf-8')\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q-same', 'prompt': 'Confirm final?'}), encoding='utf-8')\n"
            "else:\n"
            "    Path('choice.txt').write_text('FinalC\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )
        # Allow second_asked.flag only in worktree? Keep clean: don't write extra file, track via prompt!
        w_prov.write_text(
            "import json, os\nfrom pathlib import Path\n"
            "prompt = Path(os.environ['NESTRA_PROMPT_FILE']).read_text(encoding='utf-8')\n"
            "if 'Owner answer: OptionB' not in prompt and 'Owner answer: FinalC' not in prompt:\n"
            "    Path('choice.txt').write_text('OptionA\\n', encoding='utf-8')\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q-same', 'prompt': 'Pick?'}), encoding='utf-8')\n"
            "elif 'Owner answer: FinalC' not in prompt:\n"
            "    Path('choice.txt').write_text('OptionB\\n', encoding='utf-8')\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q-same', 'prompt': 'Confirm?'}), encoding='utf-8')\n"
            "else:\n"
            "    Path('choice.txt').write_text('FinalC\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )

        # Attempt 1 opens q-same (seq1) with provisional OptionA
        rc1, out1 = nr.execute_run(state_dir=st_dir, is_resume=False, worker_argv=[sys.executable, str(w_prov)], push_notifier=lambda: None)
        self.assertEqual(rc1, nr.EXIT_WAITING)
        seq1 = out1["open_question"]["seq"]
        nr.enqueue_owner_decision(st_dir, question_id="q-same", answer="OptionB", expected_state_seq=seq1, idempotency_key="idem-first-1")

        # Attempt 2 commits QUESTION_ANSWERED + START, then FAILS TO LAUNCH (missing executable)!
        rc_fail, out_fail = nr.execute_run(state_dir=st_dir, is_resume=True, worker_argv=["/nonexistent/nestra-missing-bin"], push_notifier=lambda: None)
        self.assertEqual(rc_fail, nr.EXIT_BLOCKED, out_fail)

        # Attempt 3 resumes with real worker -> MUST NOT commit provisional OptionA via dirty recovery; must run worker with OptionB!
        rc3, out3 = nr.execute_run(state_dir=st_dir, is_resume=True, worker_argv=[sys.executable, str(w_prov)], push_notifier=lambda: None)
        self.assertEqual(rc3, nr.EXIT_WAITING, out3)
        self.assertEqual((st_dir / "worktree" / "choice.txt").read_text(encoding="utf-8").strip(), "OptionB")

        # 2) P2: Second question reuses question_id='q-same' -> after committing idem-second-2,
        #    retrying idem-first-1 MUST STILL recognize its original committed entry (and reject conflicts)!
        seq2 = out3["open_question"]["seq"]
        nr.enqueue_owner_decision(st_dir, question_id="q-same", answer="FinalC", expected_state_seq=seq2, idempotency_key="idem-second-2")
        rc4, out4 = nr.execute_run(state_dir=st_dir, is_resume=True, worker_argv=[sys.executable, str(w_prov)], push_notifier=lambda: None)
        self.assertEqual(rc4, nr.EXIT_OK, out4)
        self.assertEqual((st_dir / "worktree" / "choice.txt").read_text(encoding="utf-8").strip(), "FinalC")

        # Historical identical retry on idem-first-1 -> already_committed=True!
        hist_ok = nr.enqueue_owner_decision(st_dir, question_id="q-same", answer="OptionB", expected_state_seq=seq1, idempotency_key="idem-first-1")
        self.assertTrue(hist_ok["already_committed"])
        # Historical conflicting retry on idem-first-1 -> ValueError('idempotency_key_conflict')!
        with self.assertRaisesRegex(ValueError, "idempotency_key_conflict"):
            nr.enqueue_owner_decision(st_dir, question_id="q-same", answer="Wrong", expected_state_seq=seq1, idempotency_key="idem-first-1")

    def test_v090_challenge_round3_exit1_timeout_and_slow_handoff_watcher(self) -> None:
        # 1) P1: Worker exit 1 AND worker timeout after QUESTION_ANSWERED MUST NOT verify/commit provisional OptionA!
        plan = {
            "version": "0.6",
            "goal": "Exit 1 and timeout must not commit provisional OptionA",
            "criteria": [{"id": "C1", "text": "choice exists", "check": ["sh", "-c", "test -f choice.txt"]}],
            "limits": {"wall_s": 120, "sessions": 6, "retries": 5, "session_s": 1},
            "milestones": [
                {
                    "id": "M1",
                    "title": "Choice guarded",
                    "task": "Honor owner decision",
                    "covers": ["C1"],
                    "allowed_scope": ["choice.txt"],
                    "verify": [["sh", "-c", "test -f choice.txt"]],
                    "risk": [],
                }
            ],
        }
        pdir = self.repo / ".nestra"
        pdir.mkdir(exist_ok=True)
        pfile = pdir / "plan.json"
        pfile.write_text(json.dumps(plan), encoding="utf-8")
        app_res = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pfile), run_id="guard-r3")
        st_dir = Path(app_res["state_dir"])

        # Attempt 1: write provisional OptionA + open question; Attempt 2: exit 1; Attempt 3: timeout; Attempt 4: write OptionB!
        w_r3 = self.root / "w_r3.py"
        w_r3.write_text(
            "import json, os, sys, time\nfrom pathlib import Path\n"
            "att = int(os.environ['NESTRA_ATTEMPT'])\n"
            "if att == 1:\n"
            "    Path('choice.txt').write_text('OptionA\\n', encoding='utf-8')\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q-r3', 'prompt': 'Pick?'}), encoding='utf-8')\n"
            "elif att == 2:\n"
            "    sys.exit(1)\n"
            "elif att == 3:\n"
            "    time.sleep(3)\n"
            "else:\n"
            "    Path('choice.txt').write_text('OptionB\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )
        rc1, out1 = nr.execute_run(state_dir=st_dir, is_resume=False, worker_argv=[sys.executable, str(w_r3)], push_notifier=lambda: None)
        self.assertEqual(rc1, nr.EXIT_WAITING)
        nr.enqueue_owner_decision(st_dir, question_id="q-r3", answer="OptionB", expected_state_seq=out1["open_question"]["seq"], idempotency_key="idem-r3-1")
        rc2, out2 = nr.execute_run(state_dir=st_dir, is_resume=True, worker_argv=[sys.executable, str(w_r3)], push_notifier=lambda: None)
        self.assertEqual(rc2, nr.EXIT_OK, out2)
        self.assertEqual((st_dir / "worktree" / "choice.txt").read_text(encoding="utf-8").strip(), "OptionB")

        # 2) P2: Kernel flock handoff watcher handles 1.0s runner exit delay cleanly with zero stranded answers!
        app_ho = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pfile), run_id="handoff-slow")
        ho_key = app_ho["run_key"]
        ho_dir = Path(app_ho["state_dir"])
        w_ho = self.root / "w_ho.py"
        w_ho.write_text(
            "import json, os\nfrom pathlib import Path\n"
            "prompt = Path(os.environ['NESTRA_PROMPT_FILE']).read_text(encoding='utf-8')\n"
            "if 'Owner answer: OptionB' not in prompt:\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q-ho', 'prompt': 'Go?'}), encoding='utf-8')\n"
            "else:\n"
            "    Path('choice.txt').write_text('OptionB\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )
        rc_h1, out_h1 = nr.execute_run(state_dir=ho_dir, is_resume=False, worker_argv=[sys.executable, str(w_ho)], push_notifier=lambda: None)
        self.assertEqual(rc_h1, nr.EXIT_WAITING)
        self.srv.worker_argv = [sys.executable, str(w_ho)]

        # Simulate runner still holding the actual runner lock (`lock`) for 1.0s while exiting WAITING_FOR_OWNER!
        import fcntl as _fcntl, time as _time
        lock_fd = os.open(str(ho_dir / nr.STATE_LOCK_FILENAME), os.O_CREAT | os.O_RDWR, 0o600)
        _fcntl.flock(lock_fd, _fcntl.LOCK_EX)
        def release_slow() -> None:
            _time.sleep(1.0)
            _fcntl.flock(lock_fd, _fcntl.LOCK_UN)
            os.close(lock_fd)
        threading.Thread(target=release_slow, daemon=True).start()

        decide_hdrs = self._pair(["read", "decide"], "HandoffDecider")
        st_ho, _, raw_ho = _raw_http(
            self.port,
            "POST",
            f"/api/v1/runs/{ho_key}/questions/q-ho/answer",
            headers=decide_hdrs,
            body=json.dumps({"answer": "OptionB", "expected_state_seq": out_h1["open_question"]["seq"], "idempotency_key": "idem-ho-1", "resume": True}).encode("utf-8"),
        )
        self.assertEqual(st_ho, 202, raw_ho)
        self.assertTrue(json.loads(raw_ho)["launch"].get("handoff_scheduled"))

        # Wait up to 4s for watcher to launch detached resume after 1.0s lock release and reach COMPLETED!
        deadline = _time.monotonic() + 4.0
        final_st = ""
        while _time.monotonic() < deadline:
            final_st = nr.get_status(ho_dir)["status"]
            if final_st == "COMPLETED":
                break
            _time.sleep(0.05)
        self.assertEqual(final_st, "COMPLETED")

        # 3) P2 (Round 4 counterexample): Real relative-path CLI (`--state-dir .`) delayed 1.1s before unlock!
        app_cli = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo), plan_path=str(pfile), run_id="handoff-cli-rel")
        cli_key = app_cli["run_key"]
        cli_dir = Path(app_cli["state_dir"])
        ready_flag = cli_dir / "evidence" / "ready.flag"
        scripts_dir = str(Path(nr.__file__).resolve().parent)
        cli_harness = (
            "import contextlib, json, sys, time\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {scripts_dir!r})\n"
            "import nestra_run as nr\n"
            "orig_lock = nr._state_lock\n"
            "@contextlib.contextmanager\n"
            "def slow_unlock(sd):\n"
            "    with orig_lock(sd):\n"
            "        try:\n"
            "            yield\n"
            "        finally:\n"
            "            if nr.get_status(sd).get('open_question') is not None:\n"
            f"                Path({str(ready_flag)!r}).write_text('ready', encoding='utf-8')\n"
            "                time.sleep(1.1)\n"
            "nr._state_lock = slow_unlock\n"
            "sys.exit(nr.main(['run', '--state-dir', '.', '--worker-argv', json.dumps([sys.executable, sys.argv[1]])]))\n"
        )
        cli_proc = subprocess.Popen(
            [sys.executable, "-c", cli_harness, str(w_ho)],
            cwd=str(cli_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            wait_dl = _time.monotonic() + 5.0
            while _time.monotonic() < wait_dl and not ready_flag.exists():
                _time.sleep(0.02)
            self.assertTrue(ready_flag.exists(), "CLI runner did not reach post-queue-read delay")
            oq_cli = nr.get_status(cli_dir)["open_question"]
            self.assertIsNotNone(oq_cli)
            st_cli, _, raw_cli = _raw_http(
                self.port,
                "POST",
                f"/api/v1/runs/{cli_key}/questions/q-ho/answer",
                headers=decide_hdrs,
                body=json.dumps({"answer": "OptionB", "expected_state_seq": oq_cli["seq"], "idempotency_key": "idem-cli-rel-1", "resume": True}).encode("utf-8"),
            )
            self.assertEqual(st_cli, 202, raw_cli)
            self.assertTrue(json.loads(raw_cli)["launch"].get("handoff_scheduled"), raw_cli)
            self.assertEqual(cli_proc.wait(timeout=5), nr.EXIT_WAITING)
        finally:
            if cli_proc.poll() is None:
                cli_proc.kill()
                cli_proc.wait(timeout=3)

        deadline2 = _time.monotonic() + 5.0
        final_cli = ""
        while _time.monotonic() < deadline2:
            final_cli = nr.get_status(cli_dir)["status"]
            if final_cli == "COMPLETED":
                break
            _time.sleep(0.05)
        self.assertEqual(final_cli, "COMPLETED")
        self.assertEqual((cli_dir / "worktree" / "choice.txt").read_text(encoding="utf-8").strip(), "OptionB")


if __name__ == "__main__":
    unittest.main()
