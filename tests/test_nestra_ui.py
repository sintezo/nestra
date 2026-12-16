from __future__ import annotations

import base64
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skill" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import nestra_run as nr  # noqa: E402
import nestra_ui as ui  # noqa: E402
import verify_delivery as vd  # noqa: E402
from tests.test_living_eyes import _playwright_chromium_ready  # noqa: E402
from tests.test_nestra_run import _base_plan, _init_git_repo, _make_worker, _write_plan  # noqa: E402


def _http_req(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict | None = None,
) -> tuple[int, bytes, str]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = dict(headers or {})
    if data is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read(), exc.headers.get("Content-Type", "")
        finally:
            exc.close()


class TestNestraMissionControl(unittest.TestCase):
    @unittest.skipIf(os.getuid() == 0, "NVM discovery is disabled for root")
    def test_ui_finds_only_trusted_default_node_when_path_is_minimal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ui.pwd, "getpwuid") as account:
            home = Path(tmp).resolve()
            account.return_value.pw_dir = str(home)
            nvm = home / ".nvm"
            alias = nvm / "alias" / "default"
            folder = nvm / "versions" / "node" / "v22.1.0" / "bin"
            for directory in (nvm, alias.parent, nvm / "versions", folder.parent.parent, folder.parent, folder):
                directory.mkdir(mode=0o700)
            node = folder / "node"
            node.touch(mode=0o700)
            initial = str(home / "bin")
            with mock.patch.dict(os.environ, HOME=str(home), PATH=initial):
                alias.write_text("../../bin")
                ui._configure_living_eyes_path()
                self.assertEqual(os.environ["PATH"], initial)
                alias.write_text("22.1.0\n")
                alias.chmod(0o600)
                folder.chmod(0o777)
                ui._configure_living_eyes_path()
                self.assertEqual(os.environ["PATH"], initial)
                folder.chmod(0o700)
                with ui.start_ui_server(runs_root=home / "runs")[0]:
                    self.assertEqual(ui.shutil.which("node"), str(node))
                    self.assertEqual(os.environ["PATH"], initial + os.pathsep + str(folder))
                os.environ["PATH"] = str(folder)
                ui._configure_living_eyes_path()
                self.assertEqual(os.environ["PATH"], str(folder))

    def test_loopback_only_and_symlink_runs_root_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            with self.assertRaises(ValueError):
                ui.start_ui_server(runs_root=t / "runs", host="0.0.0.0", port=0)
            with self.assertRaises(ValueError):
                ui.start_ui_server(runs_root=t / "runs", host="192.168.1.5", port=0)

            real_runs = t / "real_runs"
            real_runs.mkdir()
            sym_runs = t / "sym_runs"
            sym_runs.symlink_to(real_runs)
            with self.assertRaises(ValueError):
                ui.start_ui_server(runs_root=sym_runs, host="127.0.0.1", port=0)
            with self.assertRaises(ValueError):
                ui.discover_runs(sym_runs)

    def test_csrf_origin_traversal_symlink_and_readonly_get_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            runs_root = t / "runs"
            runs_root.mkdir()
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan())

            srv, base = ui.start_ui_server(runs_root=runs_root, host="127.0.0.1", port=0)
            th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                # 1) POST without CSRF -> 403
                st, raw, _ = _http_req(
                    f"{base}api/approve",
                    method="POST",
                    headers={"Origin": base.rstrip("/")},
                    body={"repo": str(repo), "plan": str(plan_path), "run_id": "ui1"},
                )
                self.assertEqual(st, 403, raw)

                # 2) POST without Origin OR wrong localhost port -> 403 (locks P1.5)
                st_no_orig, _, _ = _http_req(
                    f"{base}api/approve",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv.csrf_token},
                    body={"repo": str(repo), "plan": str(plan_path), "run_id": "ui1"},
                )
                self.assertEqual(st_no_orig, 403)
                st_bad_port, _, _ = _http_req(
                    f"{base}api/approve",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv.csrf_token, "Origin": "http://127.0.0.1:9"},
                    body={"repo": str(repo), "plan": str(plan_path), "run_id": "ui1"},
                )
                self.assertEqual(st_bad_port, 403)

                # 2b) POST with bad Origin -> 403
                st, raw, _ = _http_req(
                    f"{base}api/approve",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv.csrf_token, "Origin": "https://evil.example"},
                    body={"repo": str(repo), "plan": str(plan_path), "run_id": "ui1"},
                )
                self.assertEqual(st, 403, raw)

                # 3) Valid CSRF POST approve -> 201
                st, raw, _ = _http_req(
                    f"{base}api/approve",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv.csrf_token, "Origin": base.rstrip("/")},
                    body={"repo": str(repo), "plan": str(plan_path), "run_id": "ui1"},
                )
                self.assertEqual(st, 201, raw)
                app_res = json.loads(raw)
                run_key = app_res["run_key"]
                st_dir = Path(app_res["state_dir"])

                # 4) Verify GET /api/runs and GET /api/runs/<key> are strictly read-only (no lock created, .git/index unchanged!)
                wt = Path(json.loads((st_dir / "approval.json").read_text())["worktree_path"])
                readme = wt / "README.md"
                os.utime(readme, (time.time() + 20, time.time() + 20))
                git_dir = Path(
                    subprocess.run(["git", "rev-parse", "--git-dir"], cwd=str(wt), capture_output=True, text=True, check=True).stdout.strip()
                )
                if not git_dir.is_absolute():
                    git_dir = (wt / git_dir).resolve()
                idx_before = hashlib.sha256((git_dir / "index").read_bytes()).hexdigest()
                self.assertFalse((st_dir / "lock").exists())

                st_l, raw_l, _ = _http_req(f"{base}api/runs")
                self.assertEqual(st_l, 200)
                runs = json.loads(raw_l)["runs"]
                self.assertEqual(len(runs), 1)
                self.assertEqual(runs[0]["status"], "READY")

                st_d, raw_d, _ = _http_req(f"{base}api/runs/{run_key}")
                self.assertEqual(st_d, 200)
                detail = json.loads(raw_d)
                self.assertEqual(detail["run_id"], "ui1")
                self.assertFalse((st_dir / "lock").exists())
                self.assertEqual(hashlib.sha256((git_dir / "index").read_bytes()).hexdigest(), idx_before)

                # 5) Evidence path traversal, symlink escape, and HTML active-content neutralization (locks P1.6)
                secret = t / "secret.txt"
                secret.write_text("TOP_SECRET", encoding="utf-8")
                (st_dir / "evidence" / "leak.txt").symlink_to(secret)
                st_sym, _, _ = _http_req(f"{base}api/runs/{run_key}/evidence/leak.txt")
                self.assertEqual(st_sym, 404)
                st_trav, _, _ = _http_req(f"{base}api/runs/{run_key}/evidence/..%2Fapproval.json")
                self.assertEqual(st_trav, 400)
                (st_dir / "evidence" / "report.html").write_text("<script>alert(1)</script>", encoding="utf-8")
                st_html, _, ct_html = _http_req(f"{base}api/runs/{run_key}/evidence/report.html")
                self.assertEqual(st_html, 200)
                self.assertTrue(ct_html.startswith("text/plain"), ct_html)
            finally:
                srv.shutdown()
                srv.server_close()

    def _project_server(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        repo = root / ".Sample Project"
        _init_git_repo(repo)
        _write_plan(repo, _base_plan(m1_risk=["logic"]))
        srv, url = ui.start_ui_server(runs_root=root / "runs", host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return repo, url, {"Origin": url.rstrip("/"), "X-Nestra-CSRF": srv.csrf_token}

    def test_digest_unavailable_for_invalid_or_symlinked_evidence(self) -> None:
        repo, base, headers = self._project_server()
        code, raw, _ = _http_req(
            base + "api/approve", method="POST", headers=headers,
            body={"repo": str(repo), "plan": str(repo / ".nestra/plan.json"), "run_id": "digest"},
        )
        self.assertEqual(code, 201, raw)
        app = json.loads(raw)
        url = base + "api/runs/" + app["run_key"]
        evidence = Path(app["state_dir"]) / "evidence"
        digest = evidence / "digest.json"

        def unavailable():
            status, body, _ = _http_req(url)
            self.assertEqual(status, 200, body)
            detail = json.loads(body)
            self.assertIsNone(detail["digest"])
            self.assertIs(detail["evidence"]["has_digest"], False)

        unavailable()
        for invalid in (b"{", b"[]", b'{"value":NaN}', b'{"value":"\\ud800"}', b"\xff"):
            with self.subTest(invalid=invalid):
                digest.write_bytes(invalid)
                unavailable()
        digest.unlink()
        outside = repo.parent / "outside"
        outside.mkdir()
        secret = outside / "digest.json"
        secret.write_text('{"next_decision":"private"}')
        digest.symlink_to(secret)
        (evidence / "digest.html").symlink_to(secret)
        unavailable()
        self.assertEqual(_http_req(url + "/evidence/digest.json")[0], 404)
        self.assertEqual(_http_req(url + "/evidence/digest.html")[0], 404)
        digest.unlink()
        evidence.rename(evidence.with_name("saved"))
        evidence.symlink_to(outside, target_is_directory=True)
        unavailable()
        self.assertEqual(_http_req(url + "/evidence/digest.json")[0], 404)

    def _picker_server(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        home, extra = base / "home", base / "external"
        home.mkdir()
        extra.mkdir()
        env = mock.patch.dict(os.environ, NESTRA_BROWSE_ROOT=str(home), NESTRA_PROJECT_ROOTS=str(extra))
        env.start()
        self.addCleanup(env.stop)
        srv, url = ui.start_ui_server(runs_root=base / "runs")
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return home, extra, url

    def test_discover_plans_scope_previews_and_guards(self) -> None:
        home, extra, url = self._picker_server()
        workspace = home / "Projects"

        def project(folder: Path, data: str = "{}") -> Path:
            (folder / ".git").mkdir(parents=True)
            plan = folder / ".nestra" / "plan.json"
            plan.parent.mkdir()
            plan.write_text(data)
            return plan

        project(extra, '{"goal":"A concise goal. Further detail.","milestones":[{},{}]}')
        project(workspace / "one" / "two" / "Alpha", '{"goal":"' + "x" * 300 + '"}')
        project(workspace / "one" / "two" / "three" / "too-deep")
        project(workspace / "broken", "{")
        project(workspace / "large", " " * (2 * 1024 * 1024) + '{"goal":"Too large"}')
        project(workspace / "no-git")
        (workspace / "no-git" / ".git").rmdir()
        for skip in [".private", "node_modules", "vendor", "target", "build", "dist", "venv", "__pycache__"]:
            project(workspace / skip / "skipped")
        outside = home.parent / "outside"
        real = project(outside)
        (workspace / "linked").symlink_to(outside)
        (home / "Developer").symlink_to(outside)
        for name in ("linked-plan", "linked-meta", "pipe"):
            plan = project(workspace / name)
            plan.unlink()
            if name == "linked-plan":
                plan.symlink_to(real)
            elif name == "linked-meta":
                plan.parent.rmdir()
                plan.parent.symlink_to(real.parent)
            else:
                os.mkfifo(plan)
        os.environ["NESTRA_PROJECT_ROOTS"] = os.pathsep.join(map(str, (
            extra, "", extra, workspace, home / "Developer", home / "missing", home / "Developer" / ".nestra"
        )))
        self.assertEqual(ui._project_search_roots(), [extra, workspace])
        endpoint = url + "api/discover-plans"
        self.assertEqual(_http_req(endpoint, headers={"Host": "invalid.example"})[0], 403)
        status, raw, _ = _http_req(endpoint)
        self.assertEqual(status, 200, raw)
        projects = json.loads(raw)["projects"]
        self.assertEqual([p["name"] for p in projects], ["Alpha", "broken", "external", "large"])
        self.assertLessEqual(len(projects[0]["goal"]), 160)
        self.assertEqual(projects[1]["goal"], "")
        self.assertEqual(projects[2], {"path": str(extra), "name": "external",
                                       "goal": "A concise goal.", "milestones_count": 2})
        self.assertEqual(projects[3]["goal"], "")
        self.assertFalse((home.parent / "runs").exists())

    def test_stalled_discovery_is_bounded_and_shared(self) -> None:
        _, _, url = self._picker_server()
        release = threading.Event()

        def stalled():
            return [] if release.wait(2) else [{"name": "waited too long"}]

        with mock.patch.object(ui, "_discover_plans", side_effect=stalled) as scan:
            try:
                for _ in range(2):
                    status, raw, _ = _http_req(url + "api/discover-plans")
                    self.assertEqual(status, 200)
                    self.assertEqual(json.loads(raw), {"projects": []})
                scan.assert_called_once()
            finally:
                release.set()

    def test_browse_visibility_sorting_boundaries_and_host(self) -> None:
        home, extra, url = self._picker_server()
        endpoint = url + "api/browse"

        def browse(folder: Path | str, expected: int = 200) -> dict:
            status, raw, _ = _http_req(endpoint + "?" + urllib.parse.urlencode({"path": str(folder)}))
            self.assertEqual(status, expected, raw)
            return json.loads(raw)

        self.assertEqual(_http_req(endpoint, headers={"Host": "invalid.example:8888"})[0], 403)
        self.assertIsNone(browse("")["parent"])
        if sys.platform == "darwin" and home.is_relative_to("/private/var"):
            self.assertEqual(browse(Path("/") / home.relative_to("/private")), browse(""))
        workspace = home / "Projects"
        repo = workspace / "Z & B"
        (repo / ".nestra").mkdir(parents=True)
        (repo / ".nestra" / "plan.json").write_text("{}")
        (repo / ".git").touch()  # A worktree has a .git file.
        for child in ("alpha", "Beta", "gamma/.git", ".ssh", ".git", ".cache", "copy", "alias"):
            (workspace / child).mkdir(parents=True)
        (workspace / "file").touch()
        (workspace / "link").symlink_to(repo)
        (workspace / "copy" / ".nestra").symlink_to(repo / ".nestra")
        (workspace / "alias" / ".nestra").mkdir()
        (workspace / "alias" / ".nestra" / "plan.json").symlink_to(repo / ".nestra" / "plan.json")
        listing = json.loads(_http_req(endpoint)[1])
        self.assertEqual(listing, browse(""))
        self.assertEqual(listing["root"], str(home))
        self.assertEqual(listing["path"], str(workspace))
        self.assertEqual(listing["parent"], str(home))
        self.assertEqual([(e["name"], e["has_plan"], e["is_git"]) for e in listing["entries"]], [
            ("Z & B", True, True), ("gamma", False, True), ("alias", False, False),
            ("alpha", False, False), ("Beta", False, False), ("copy", False, False),
        ])
        self.assertEqual(browse(repo), {"root": str(home), "path": str(repo), "parent": str(workspace),
                                        "is_git": True, "has_plan": True, "entries": []})
        (extra / "sub").mkdir()
        self.assertIsNone(browse(extra)["parent"])
        self.assertEqual(browse(extra / "sub")["parent"], str(extra))
        self.assertEqual(browse(extra)["root"], str(extra))
        for forbidden in (home.parent, home.parent / "home2", home / ".." / "external",
                          workspace / ".ssh", workspace / ".git", "../outside"):
            self.assertEqual(browse(forbidden, 400)["error"], "path_outside_home")
        browse(workspace / "link", 400)
        browse(workspace / "link" / "nested", 400)
        browse(workspace / "file", 400)
        self.assertFalse((home.parent / "runs").exists())

    def test_picker_caps_and_cli_roots(self) -> None:
        home, extra, url = self._picker_server()
        workspace = home / "Code"
        workspace.mkdir()
        for n in range(510):
            (workspace / str(n)).mkdir()
        with mock.patch.object(ui, "_folder_info", return_value={}) as info, mock.patch.object(
            ui.time, "monotonic", return_value=0
        ):
            self.assertEqual(ui._discover_plans(), [])
            self.assertEqual(info.call_count, 500)
        for n in range(480, 510):
            folder = workspace / str(n)
            (folder / ".git").mkdir()
            (folder / ".nestra").mkdir()
            (folder / ".nestra" / "plan.json").write_text("{}")
        with mock.patch.object(ui.time, "monotonic", return_value=0):
            self.assertEqual(len(ui._discover_plans()), 25)
        entries = json.loads(_http_req(url + "api/browse")[1])["entries"]
        self.assertEqual(len(entries), 200)
        self.assertTrue(all(entry["has_plan"] for entry in entries[:30]))
        other = home / "other"
        other.mkdir()
        with mock.patch.object(ui, "start_ui_server", return_value=(mock.Mock(), url)):
            self.assertEqual(ui.main(["ui", "--projects-dir", str(other), "--projects-dir", str(workspace)]), 0)
            self.assertEqual(ui._project_search_roots(), [extra, other, workspace])

    def test_folder_picker_in_chromium(self) -> None:
        if not _playwright_chromium_ready():
            self.skipTest("Local Playwright Chromium unavailable")
        playwright, _ = vd._resolve_trusted_playwright_module(REPO_ROOT)
        home, _, url = self._picker_server()
        repo = home / "Projects" / "Samples & demos" / "Field Notes"
        _init_git_repo(repo)
        _write_plan(repo, dict(_base_plan(), goal="Publish a field guide."))
        probe = r"""
const assert = require("node:assert/strict");
const [modulePath, url, repo] = process.argv.slice(1);
(async () => {
  const browser = await require(modulePath).chromium.launch({headless:true});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors = [], posts = [];
    page.on("pageerror", e => errors.push(e.message));
    page.on("response", r => { if (!r.ok()) errors.push(r.url()); });
    page.on("request", r => { if (r.method() === "POST") posts.push(new URL(r.url()).pathname); });
    await page.goto(url);
    const review = page.getByRole("heading", {name:"Review project plan"});
    await page.click("#btn-new-approve");
    const card = page.locator(".ready-project");
    await card.getByText("Field Notes").waitFor();
    await card.getByText("Publish a field guide.").waitFor();
    await card.getByText("2 steps").waitFor();
    await card.click();
    await review.waitFor();
    assert.equal(await page.inputValue("#inp-repo"), repo);
    assert.equal(await page.inputValue("#inp-plan"), "");
    await page.click("#btn-modal-cancel");
    await page.setViewportSize({width:375,height:812});
    await page.click("#btn-new-approve");
    await page.click("#btn-browse-folders");
    const open = name => page.locator(".folder-open").filter({hasText:name}).click();
    await open("Samples & demos");
    await page.getByText("Plan ready").waitFor();
    assert(await page.locator("#approve-modal").evaluate(d => d.scrollWidth <= d.clientWidth));
    await open("Field Notes");
    await page.getByText("Use this folder").waitFor();
    assert.equal(await page.inputValue("#inp-repo"), "");
    await page.click("#folder-up");
    await page.click(".folder-select");
    assert.equal(await page.inputValue("#inp-repo"), repo);
    assert(await page.locator("#folder-browser").isHidden());
    await page.click("#btn-modal-submit");
    await review.waitFor();
    await page.click("#btn-modal-back");
    await page.click("#btn-browse-folders");
    await page.click("#use-folder");
    assert.equal(await page.inputValue("#inp-repo"), repo);
    assert.deepEqual(posts, ["/api/inspect-plan", "/api/inspect-plan"]);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        proc = subprocess.run(["node", "-e", probe, playwright, url, str(repo)],
                              text=True, capture_output=True, timeout=25)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_inspect_plan_read_only_and_approve_default(self) -> None:
        repo, url, headers = self._project_server()
        endpoint = url + "api/inspect-plan"
        plan = repo / ".nestra" / "plan.json"
        explicit = repo.parent / "custom.json"
        explicit.write_text(json.dumps(dict(_base_plan(), goal="Custom goal.")))
        normalized = nr.normalize_and_validate_plan(json.loads(plan.read_text()))

        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in repo.parent.rglob("*")}

        before = snapshot()
        for extra in ({}, {"plan": ""}, {"plan": str(explicit)}):
            st, raw, _ = _http_req(endpoint, method="POST", headers=headers, body={"repo": str(repo), **extra})
            self.assertEqual(st, 200, raw)
            preview = json.loads(raw)
            self.assertTrue(preview["valid"])
            self.assertEqual(preview["repo"], str(repo))
            self.assertEqual(preview["suggested_run_id"], "Sample-Project")
            self.assertEqual(preview["plan_path"], extra.get("plan") or str(plan))
            if extra.get("plan"):
                self.assertEqual(preview["goal"], "Custom goal.")
            else:
                self.assertEqual(preview["plan_sha256"], nr._canonical_hash(normalized))
                for key in ("goal", "limits", "permissions", "milestones"):
                    self.assertEqual(preview[key], normalized[key])
                self.assertEqual(preview["criteria"], [{"id": c["id"], "text": c["text"]} for c in normalized["criteria"]])
        self.assertEqual(before, snapshot())
        body = {"repo": str(repo), "run_id": "sample"}
        st, raw, _ = _http_req(url + "api/approve", method="POST", headers=headers,
                               body=dict(body, plan_sha256=preview["plan_sha256"]))
        self.assertEqual(st, 400, raw)
        self.assertIn("changed", json.loads(raw)["error"])
        self.assertEqual(before, snapshot())
        st, raw, _ = _http_req(url + "api/approve", method="POST", headers=headers, body=body)
        self.assertEqual(st, 201, raw)
        _, approval = nr._load_and_verify_approval(Path(json.loads(raw)["state_dir"]))
        self.assertEqual(approval["plan_sha256"], nr._canonical_hash(normalized))

    def test_inspect_plan_guards_and_invalid_inputs(self) -> None:
        repo, url, headers = self._project_server()
        endpoint = url + "api/inspect-plan"
        for missing in headers:
            partial = {k: v for k, v in headers.items() if k != missing}
            st, _, _ = _http_req(endpoint, method="POST", headers=partial, body={"repo": str(repo)})
            self.assertEqual(st, 403)
        invalid = repo.parent / "invalid.json"
        invalid.write_text(json.dumps(dict(_base_plan(), milestones=[])))
        alias = repo.parent / "alias"
        alias.symlink_to(repo)
        for payload, expected in (
            ({}, 400), ({"repo": str(repo.parent), "plan": str(invalid)}, 400),
            ({"repo": str(repo), "plan": str(invalid)}, 400),
            ({"repo": str(repo), "plan": str(repo / "missing")}, 404),
            ({"repo": str(repo / "missing")}, 404), ({"repo": str(alias)}, 400),
            ({"repo": str(repo), "plan": str(alias / ".nestra" / "plan.json")}, 400),
        ):
            st, raw, _ = _http_req(endpoint, method="POST", headers=headers, body=payload)
            self.assertEqual(st, expected, raw)
            self.assertTrue(json.loads(raw)["error"])
        plan = repo / ".nestra" / "plan.json"
        original = plan.rename(repo.parent / "original.json")
        plan.symlink_to(original)
        for action in ("inspect-plan", "approve"):
            st, raw, _ = _http_req(url + "api/" + action, method="POST", headers=headers,
                                   body={"repo": str(repo), "run_id": "sample"})
            self.assertEqual(st, 400, raw)
            self.assertIn("symlink", json.loads(raw)["error"])

    def test_changes_read_only_git_and_unavailable_worktree(self) -> None:
        repo, url, _ = self._project_server()
        app = ui.approve_via_cockpit(runs_root=repo.parent / "runs", repo_path=str(repo), run_id="changes")
        state = Path(app["state_dir"])
        _, approval = nr._load_and_verify_approval(state)
        wt = Path(approval["worktree_path"])
        endpoint = url + "api/runs/" + app["run_key"] + "/changes"
        self.assertEqual(_http_req(endpoint, headers={"Host": "invalid.example:80"})[0], 403)
        self.assertEqual(_http_req(url + "api/runs/../changes")[0], 400)

        def changes():
            with mock.patch.object(ui.fcntl, "flock", side_effect=AssertionError("unexpected flock")):
                st, raw, _ = _http_req(endpoint)
            self.assertEqual(st, 200, raw)
            return json.loads(raw)

        empty = changes()
        self.assertTrue(empty["available"])
        self.assertEqual(empty["base_sha"], approval["base_sha"])
        self.assertEqual(empty["files"], [])
        (wt / "README.md").write_text("one\ntwo\n")
        (wt / "binary").write_bytes(b"\0binary")
        (wt / "text\tfile").write_text("x" * 80000 + "\n")
        nr._git(wt, ["add", "."])
        nr._git(wt, ["commit", "-m", "Update the module"])
        head = nr._git_head(wt)
        for n in range(55):
            (wt / f"dirty {n:02}").touch()
        os.utime(wt / "README.md", (1, 1))
        index = Path(nr._git(wt, ["rev-parse", "--absolute-git-dir"]).stdout.strip()) / "index"
        before = index.stat()
        data = changes()
        after = index.stat()
        self.assertEqual((before.st_mtime_ns, before.st_size), (after.st_mtime_ns, after.st_size))
        self.assertEqual(list(repo.parent.rglob("*.lock")), [])
        self.assertFalse((state / "lock").exists())
        self.assertEqual(data["head_sha"], head)
        self.assertEqual(data["commits"], [{"sha": head, "short_sha": head[:7], "subject": "Update the module"}])
        self.assertEqual(data["files"], [
            {"path": "README.md", "insertions": 2, "deletions": 1, "binary": False},
            {"path": "binary", "insertions": 0, "deletions": 0, "binary": True},
            {"path": "text\tfile", "insertions": 1, "deletions": 0, "binary": False},
        ])
        self.assertEqual((data["total_insertions"], data["total_deletions"]), (3, 1))
        self.assertEqual(data["dirty_files"], [f"dirty {n:02}" for n in range(50)])
        self.assertTrue(data["diff_truncated"])
        self.assertEqual(len(data["diff_preview"].encode()), 65536)
        self.assertIn("+one\n+two", data["diff_preview"])
        moved = wt.rename(state / "saved")
        unavailable = dict(empty, available=False, reason="worktree_unavailable", head_sha="")
        self.assertEqual(changes(), unavailable)
        wt.symlink_to(moved)
        self.assertEqual(changes(), unavailable)
        wt.unlink()
        wt.mkdir()
        self.assertEqual(changes(), unavailable)

    def test_plan_inspector_and_changes_html_contract(self) -> None:
        for element in ("approve-modal", "inp-repo", "inp-plan", "inp-runid", "approve-error",
                        "btn-modal-cancel", "btn-modal-submit", "btn-modal-back", "plan-preview", "btn-brainstorm"):
            self.assertIn(f'id="{element}"', ui.HTML_TEMPLATE)
        for text in ("Add project", "Add a project", "Review plan", "Leave blank to use .nestra/plan.json",
                     "/api/inspect-plan", "Review project plan", "Confirm & add project",
                     "What changed", "View full diff", "diff-drawer",
                     "Copy brainstorm prompt", "Copied NEGOTIATE prompt."):
            self.assertIn(text, ui.HTML_TEMPLATE)

    def test_runner_commands_require_run_or_resume_and_exact_state_directory(self) -> None:
        directory = "/tmp/example run"
        for script in ("nestra_run.py", "nestra_ui.py"):
            for action in ("run", "resume"):
                cmd = f"/usr/bin/python3 /x/{script} {action} --json --state-dir"
                for suffix in (f" {directory}/", f"={directory} --json"):
                    self.assertTrue(ui._cmdline_matches_runner(cmd + suffix, directory))
                for suffix in ("-2", "/child", " other"):
                    self.assertFalse(ui._cmdline_matches_runner(f"{cmd} {directory}{suffix}", directory))
        for command in ("nestra_ui.py ui", "nestra_ui.py status", "nestra_run.py approve",
                        "other_nestra_run.py run", "worker.py nestra_ui.py run", "nestra_ui.py ui nestra_run.py run"):
            self.assertFalse(ui._cmdline_matches_runner(f"python3 {command} --state-dir {directory}", directory))

    def test_cli_run_and_resume_are_live_only_until_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo, runs = root / "repo", root / "my runs"
            _init_git_repo(repo)
            runs.mkdir()
            plan = _base_plan()
            plan["milestones"].pop()
            plan["criteria"].pop()
            approved = ui.approve_via_cockpit(runs_root=runs, repo_path=str(repo),
                                              plan_path=str(_write_plan(repo, plan)), run_id="cli")
            state, key = Path(approved["state_dir"]), approved["run_key"]
            worker = _make_worker(root, """
import time
from pathlib import Path
gate = Path(__file__).with_name("release")
while not gate.exists():
    time.sleep(0.02)
Path("m1.txt").write_text("OK1")
""")
            gate = root / "release"
            for action in ("run", "resume"):
                with subprocess.Popen([sys.executable, ui.__file__, action, "--state-dir", str(state) + "/",
                                       "--worker-argv", json.dumps(worker), "--json"],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
                    try:
                        for _ in range(100):
                            if (state / "active_worker.json").is_file() or proc.poll() is not None:
                                break
                            time.sleep(0.03)
                        self.assertEqual(ui._find_active_runner_pid(state), proc.pid)
                        self.assertTrue(ui.get_run_detail(runs, key)["is_running"])
                        self.assertTrue(ui.discover_runs(runs)[0]["is_running"])
                    finally:
                        if action == "run":
                            proc.send_signal(signal.SIGINT)
                        else:
                            gate.touch()
                        out, err = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, nr.EXIT_INTERRUPTED if action == "run" else nr.EXIT_OK, (out, err))
                self.assertFalse(ui.get_run_detail(runs, key)["is_running"])

    def test_detached_runner_survives_ui_restart_blocks_double_start_and_matches_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            runs_root = t / "runs"
            runs_root.mkdir()
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan())

            # Slow worker (1.2s on M1) so we can verify UI close mid-run, double-start 409, and reopen!
            w_slow = _make_worker(
                t,
                """
import os, time
from pathlib import Path
ms = os.environ["NESTRA_MILESTONE_ID"]
if ms == "M1":
    time.sleep(1.2)
    Path("m1.txt").write_text("OK1", encoding="utf-8")
else:
    Path("m2.txt").write_text("OK2", encoding="utf-8")
""",
                "w_slow.py",
            )

            # Start UI instance #1
            srv1, base1 = ui.start_ui_server(runs_root=runs_root, host="127.0.0.1", port=0, worker_argv=w_slow)
            th1 = threading.Thread(target=srv1.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th1.start()
            try:
                st, raw, _ = _http_req(
                    f"{base1}api/approve",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv1.csrf_token, "Origin": base1.rstrip("/")},
                    body={"repo": str(repo), "plan": str(plan_path), "run_id": "detach1"},
                )
                self.assertEqual(st, 201, raw)
                app_res = json.loads(raw)
                run_key = app_res["run_key"]
                st_dir = Path(app_res["state_dir"])

                # Launch detached run
                st_go, raw_go, _ = _http_req(
                    f"{base1}api/runs/{run_key}/start",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv1.csrf_token, "Origin": base1.rstrip("/")},
                    body={},
                )
                self.assertEqual(st_go, 202, raw_go)

                # Wait briefly until active runner is visible, then verify parallel resume returns 409 already_running!
                locked_seen = False
                for _ in range(30):
                    if ui._is_run_lock_held(st_dir):
                        locked_seen = True
                        break
                    time.sleep(0.05)
                self.assertTrue(locked_seen, "detached runner should be active")

                st_dup, raw_dup, _ = _http_req(
                    f"{base1}api/runs/{run_key}/resume",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv1.csrf_token, "Origin": base1.rstrip("/")},
                    body={},
                )
                self.assertEqual(st_dup, 409, raw_dup)
                self.assertEqual(json.loads(raw_dup)["error"], "already_running")
            finally:
                # CLOSE UI #1 COMPLETELY while runner is mid-flight!
                srv1.shutdown()
                srv1.server_close()

            # Wait for detached runner to finish completely without ANY UI running!
            for _ in range(100):
                if not ui._is_run_lock_held(st_dir) and nr.get_status(st_dir)["status"] == "COMPLETED":
                    break
                time.sleep(0.1)
            cli_status = nr.get_status(st_dir)
            self.assertEqual(cli_status["status"], "COMPLETED")
            self.assertEqual(cli_status["milestones_done"], 2)

            # Reopen fresh UI instance #2 -> must match CLI status & return strict no-op on resume!
            srv2, base2 = ui.start_ui_server(runs_root=runs_root, host="127.0.0.1", port=0, worker_argv=w_slow)
            th2 = threading.Thread(target=srv2.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th2.start()
            try:
                st_d, raw_d, _ = _http_req(f"{base2}api/runs/{run_key}")
                self.assertEqual(st_d, 200)
                detail = json.loads(raw_d)
                self.assertEqual(detail["status"], cli_status["status"])
                self.assertEqual(detail["milestones_done"], cli_status["milestones_done"])
                self.assertEqual(detail["sessions_used"], cli_status["sessions_used"])
                self.assertIs(detail["evidence"]["has_digest"], True)
                self.assertEqual(detail["digest"], json.loads((st_dir / "evidence/digest.json").read_bytes()))
                self.assertEqual(detail["digest"]["status"], "COMPLETED")
                with urllib.request.urlopen(f"{base2}api/runs/{run_key}/evidence/digest.html", timeout=5) as response:
                    self.assertEqual(response.headers.get_content_type(), "text/plain")
                    self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                    self.assertIn("sandbox", response.headers["Content-Security-Policy"].split("; "))
                    self.assertIn(b"Morning Digest", response.read())

                # Strict no-op on completed run
                st_noop, raw_noop, _ = _http_req(
                    f"{base2}api/runs/{run_key}/resume",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv2.csrf_token, "Origin": base2.rstrip("/")},
                    body={},
                )
                self.assertEqual(st_noop, 200, raw_noop)
                self.assertTrue(json.loads(raw_noop)["noop"])

                # Terminal watch --json matches Web UI & CLI!
                p_watch = subprocess.run(
                    [sys.executable, str(SCRIPTS_DIR / "nestra_ui.py"), "watch", "--runs-root", str(runs_root), "--json"],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                w_data = json.loads(p_watch.stdout)
                self.assertEqual(w_data["runs"][0]["status"], "COMPLETED")
                self.assertEqual(w_data["runs"][0]["sessions_used"], cli_status["sessions_used"])
            finally:
                srv2.shutdown()
                srv2.server_close()

    def test_owner_priority_and_short_host_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runs"
            repo = Path(tmp) / "repo"
            _init_git_repo(repo)
            plan = _write_plan(repo, _base_plan())
            decisions = {"STALLED", "BLOCKED", "BUDGET_EXHAUSTED", "INTERRUPTED", "CORRUPT", "READY"}
            for status in sorted(decisions) + ["RUNNING", "COMPLETED"]:
                app = ui.approve_via_cockpit(
                    runs_root=root, repo_path=str(repo), plan_path=str(plan), run_id=status.lower()
                )
                state = Path(app["state_dir"])
                if status == "CORRUPT":
                    (state / "approval.json").write_text("{", encoding="utf-8")
                elif status not in {"READY", "RUNNING"}:
                    nr._append_journal_entry(state / "journal.jsonl", {"event": status})

            with mock.patch.object(ui, "_is_run_lock_held", lambda path: path.name == "running"), \
                    mock.patch.object(ui.socket, "gethostname", return_value="studio.local"):
                runs = ui.discover_runs(root)
                self.assertCountEqual([r["status"] for r in runs[:-2]], decisions)
                self.assertEqual([r["status"] for r in runs[-2:]], ["RUNNING", "COMPLETED"])
                self.assertEqual({r["host_name"] for r in runs}, {"studio"})
                self.assertEqual(ui.get_run_detail(root, runs[-1]["run_key"])["host_name"], "studio")

    def test_owner_screen_in_chromium(self) -> None:
        """Exercise the real HTTP app, including a poll with the drawer, log and preview open."""
        if not _playwright_chromium_ready():
            self.skipTest("Local Playwright Chromium unavailable")
        playwright, _ = vd._resolve_trusted_playwright_module(REPO_ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runs"
            repo = Path(tmp) / "repo"
            _init_git_repo(repo)
            plan = _write_plan(repo, _base_plan())
            for name in ("ready", "working", "blocked", "paused", "budget", "complete", "report"):
                app = ui.approve_via_cockpit(
                    runs_root=root, repo_path=str(repo), plan_path=str(plan), run_id="project-" + name
                )
                state = Path(app["state_dir"])
                journal = state / "journal.jsonl"
                evidence = state / "evidence"
                if name == "ready":
                    continue
                nr._append_journal_entry(journal, {"event": "DONE", "milestone": "M1", "head": "abcdef1234"})
                if name == "blocked":
                    nr._append_journal_entry(journal, {"event": "BLOCKED", "note": "challenge_unavailable_rc_75"})
                    attack = '<img src=x onerror="throw 1">'
                    nr._atomic_write_json(evidence / "digest.json", {
                        "status": "BLOCKED", "next_decision": "Review " + attack, "branch": "feature",
                        "blockers": ["Missing <script>throw 1</script>"], "commits": {attack: "1234"},
                        "tests": [{"event": "VERIFY_FAIL", "passed_checks": 1, "total_checks": 2, "failed": [attack]}],
                        "challenge": [{"event": "CHALLENGE_FAIL", "reason": attack}], "living_eyes": [attack],
                    })
                    (evidence / "digest.html").write_text("<script>throw 1</script>")
                elif name == "working":
                    nr._atomic_write_json(evidence / "digest.json", {"next_decision": "Old decision"})
                elif name == "paused":
                    nr._append_journal_entry(journal, {"event": "INTERRUPTED", "note": "SIGINT"})
                    nr._atomic_write_json(evidence / "digest.json", {
                        "status": "BLOCKED", "next_decision": "Previous stop",
                    })
                elif name == "budget":
                    nr._append_journal_entry(journal, {"event": "BUDGET_EXHAUSTED", "note": "wall_s exhausted"})
                elif name in ("complete", "report"):
                    nr._append_journal_entry(journal, {"event": "DONE", "milestone": "M2"})
                    nr._append_journal_entry(journal, {"event": "COMPLETED"})
                    nr._atomic_write_json(evidence / "final_report.json", {"final_verify": {"passed_checks": 2, "total_checks": 2}})
                if name == "complete":
                    nr._atomic_write_json(evidence / "digest.json", {
                        "status": "COMPLETED", "next_decision": "Review the branch.",
                        "commits": {"M1": "1234567890" * 4},
                        "tests": [{"event": "FINAL_VERIFY_PASS", "passed_checks": 2, "total_checks": 2}],
                    })
                    completed_journal = journal
                    _, approval = nr._load_and_verify_approval(state)
                    wt = Path(approval["worktree_path"])
                    for i in range(9):
                        (wt / f"part-{i}.txt").write_text("<script>throw 1</script>\n", encoding="utf-8")
                    nr._git(wt, ["add", "."])
                    nr._git(wt, ["commit", "-m", "Add examples"])
                    (evidence / "runner_stdio.log").write_text("Example <output>", encoding="utf-8")
                    png = base64.b64decode(
                        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
                    )
                    for filename in ("living_eyes_C2.png", "living_eyes_C10.png", "other.png"):
                        (evidence / filename).write_bytes(png)
                    os.utime(evidence / "living_eyes_C2.png", (1, 1))

            probe = r"""
const assert = require("node:assert/strict");
const [modulePath, url, journal, repo] = process.argv.slice(1);
(async () => {
  const browser = await require(modulePath).chromium.launch({headless:true});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    const errors = [];
    let changesRequests = 0;
    page.on("request", r => { if (r.url().endsWith("/changes")) changesRequests++; });
    page.on("pageerror", e => errors.push(e.message));
    page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
    page.on("response", r => { if (!r.ok()) errors.push(r.url()); });
    page.on("requestfailed", r => errors.push(r.url()));
    await page.goto(url);
    const drawer = page.locator("details.tech-drawer");
    const hero = page.locator(".hero");
    const cards = page.locator(".run-card");
    await cards.first().waitFor();
    const statuses = await cards.locator(".pill").allTextContents();
    assert.deepEqual(statuses.slice(0,4).sort(), ["Needs decision","Needs decision","Paused","Ready"]);
    assert.deepEqual(statuses.slice(4), ["Working","Completed","Completed"]);
    for (const [name, status, message, action] of [
      ["Ready", "Ready", "Approved and ready to launch when you are.", "Start Autopilot"],
      ["Working", "Working", "No decision needed from you right now.", "Pause"],
      ["Blocked", "Needs decision", "Needs your decision", "Resume"],
      ["Paused", "Paused", "Needs your decision", "Resume"],
      ["Budget", "Needs decision", "Needs your decision", ""],
      ["Report", "Completed", "Project complete — ready for your review.", ""],
      ["Complete", "Completed", "Project complete — ready for your review.", ""]
    ]) {
      await cards.filter({hasText:"Project " + name}).click();
      await hero.getByRole("heading", {name:"Project " + name, exact:true}).waitFor();
      assert.equal(await hero.locator(".pill").innerText(), status);
      assert.equal(await hero.locator(".decision strong").innerText(), message);
      const expected = action ? [action] : [];
      if (["Blocked", "Paused", "Budget"].includes(name)) expected.push("Copy brainstorm prompt");
      assert.deepEqual(await hero.locator("button").allTextContents(), expected);
      assert.equal(await drawer.getAttribute("open"), null);
      assert.equal(await hero.locator(".steps li").count(), 2);
      assert.match(await hero.locator(".host").innerText(), /^(Running|Last run) on .+/);
      if (name === "Blocked") assert.match(await hero.innerText(), /independent review/);
      if (name === "Working") assert.match(await hero.locator(".decision").innerText(), /Stage 2/);
      if (name === "Report") assert.match(await page.locator(".report").innerText(), /2 of 2 final checks passed/);
      const digest = page.locator(".digest");
      if (name === "Blocked") {
        await digest.getByRole("heading", {name:"Morning Digest"}).waitFor();
        assert.match(await digest.innerText(), /Review <img src=x onerror="throw 1">/);
        assert.match(await digest.innerText(), /Missing <script>throw 1<\/script>/);
        assert.match(await digest.innerText(), /1 of 2 checks passed/);
        assert.match(await digest.getByText("HTML source").getAttribute("href"), /\/evidence\/digest\.html$/);
        await digest.locator("summary").click();
        assert.match(await digest.innerText(), /CHALLENGE_FAIL/);
        assert.equal(await digest.locator("img,script,iframe").count(), 0);
      } else if (name === "Complete") {
        assert.match(await digest.innerText(), /Review the branch\./);
        await digest.locator("summary").click();
        const commit = digest.locator("span[title]");
        assert.equal(await commit.innerText(), "123456789012");
        assert.equal(await commit.getAttribute("title"), "1234567890".repeat(4));
      } else {
        assert.equal(await digest.count(), 0);
      }
      const text = await page.locator("body").innerText();
      assert.doesNotMatch(text, /HEAD Commit|Wall Time|Sessions|SES\b|Worktree|Live Journal|runner_stdio|challenge_|abcdef|BLOCKED|RUNNING|COMPLETED|READY|SIGINT|wall_s/);
      for (const width of [375,1280]) {
        await page.setViewportSize({width,height:860});
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name + " overflow");
      }
    }
    const preview = page.locator(".hero + .digest + .preview .capture img");
    assert.match(await preview.getAttribute("src"), /living_eyes_C10\.png/);
    await preview.evaluate(img => img.decode());
    const changes = page.locator(".preview + .changes");
    await changes.waitFor();
    assert.equal(await changes.locator(".file:visible").count(), 8);
    await changes.getByText("Show all 9 files").click();
    const diff = changes.locator(".diff-drawer");
    assert.equal(await diff.evaluate(d => d.open), false);
    await diff.locator("summary").click();
    await diff.locator("pre .added").first().waitFor();
    assert.match(await diff.innerText(), /<script>throw 1/);
    assert.equal(await diff.locator("script").count(), 0);
    const beforePoll = changesRequests;
    await drawer.locator("summary").click();
    assert.match(await drawer.innerText(), /HEAD Commit/);
    await drawer.getByText("runner_stdio.log").click();
    await drawer.getByText("Example <output>").waitFor();
    await preview.click();
    await page.locator("#lightbox[open] img").evaluate(img => img.decode());
    require("node:fs").appendFileSync(journal, JSON.stringify({event:"NOTE",note:"Fresh update"}) + "\n");
    await drawer.locator(".timeline").getByText("Fresh update").waitFor({state:"attached"});
    assert(await page.locator("#lightbox").isVisible());
    await page.keyboard.press("Escape");
    assert(await drawer.evaluate(d => d.open));
    assert.equal(await drawer.locator(".log-view").innerText(), "Example <output>");
    assert.equal(await drawer.locator(".log-btn").getAttribute("aria-pressed"), "true");
    assert.equal(changesRequests, beforePoll);
    assert(await page.locator(".digest details").evaluate(d => d.open));
    assert(await diff.evaluate(d => d.open));
    assert.equal(await changes.locator(".file:visible").count(), 9);
    await page.click("#btn-new-approve");
    await page.fill("#inp-repo", repo);
    await page.click("#btn-modal-submit");
    await page.locator("#plan-preview").getByText("Stage 1").waitFor();
    assert.equal(await page.inputValue("#inp-runid"), "repo");
    await page.click("#btn-modal-back");
    assert.equal(await page.inputValue("#inp-repo"), repo);
    await page.click("#btn-modal-submit");
    await page.locator("#inp-runid").waitFor();
    await page.click("#btn-modal-cancel");
    await page.click("#btn-new-approve");
    assert.equal(await page.inputValue("#inp-repo"), "");
    assert.equal(await page.textContent("#plan-preview"), "");
    assert.equal(await page.textContent("#btn-modal-submit"), "Review plan");
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
            with mock.patch.dict(os.environ, NESTRA_BROWSE_ROOT=tmp, NESTRA_PROJECT_ROOTS=""), \
                    mock.patch.object(ui, "_is_run_lock_held", lambda path: path.name == "project-working"):
                srv, base = ui.start_ui_server(runs_root=root, host="127.0.0.1", port=0)
                threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
                try:
                    proc = subprocess.run(
                        ["node", "-e", probe, playwright, base, str(completed_journal), str(repo)],
                        text=True, capture_output=True, timeout=30,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                finally:
                    srv.shutdown()
                    srv.server_close()

    @mock.patch.dict(os.environ, NESTRA_PROJECT_ROOTS="")
    def test_living_eyes_visual_gate_on_mission_control_ui(self) -> None:
        """Runs v0.5.2 Living Eyes (real Chromium) directly against Mission Control Web UI if Playwright is available."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            runs_root = t / "runs"
            runs_root.mkdir()
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan())
            app = ui.approve_via_cockpit(runs_root=runs_root, repo_path=str(repo), plan_path=str(plan_path), run_id="eyes-demo")

            srv, base = ui.start_ui_server(runs_root=runs_root, host="127.0.0.1", port=0)
            th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                os.environ["NESTRA_BROWSE_ROOT"] = tmp
                shot = t / "mission_control_eyes.png"
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(SCRIPTS_DIR / "verify_delivery.py"),
                        "eyes",
                        "--url",
                        base,
                        "--action-click",
                        "#btn-new-approve",
                        "--expect-text",
                        "Add a project",
                        "--screenshot",
                        str(shot),
                        "--json",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=35,
                )
                rep = json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}
                if rep.get("verdict") == "UNVERIFIED" and "playwright" in str(rep.get("reason", "")).lower():
                    self.skipTest("Playwright not installed in this environment")
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(rep.get("verdict"), "PASS", rep)
                self.assertEqual(rep.get("console_errors"), [])
                self.assertEqual(rep.get("page_errors"), [])
                self.assertTrue(rep.get("action_executed"))
                self.assertTrue(shot.is_file() and shot.stat().st_size > 2000)
                self.assertTrue(app["approved"])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_graceful_stop_sigint_preserves_worktree_and_resumes_to_completed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            runs_root = t / "runs"
            runs_root.mkdir()
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan())

            w_sig = _make_worker(
                t,
                """
import os, time
from pathlib import Path
ms = os.environ["NESTRA_MILESTONE_ID"]
att = int(os.environ["NESTRA_ATTEMPT"])
if ms == "M1" and att == 1:
    Path("partial_keep.txt").write_text("KEEP", encoding="utf-8")
    time.sleep(10.0)
elif ms == "M1":
    assert Path("partial_keep.txt").read_text(encoding="utf-8") == "KEEP"
    Path("m1.txt").write_text("OK1", encoding="utf-8")
else:
    Path("m2.txt").write_text("OK2", encoding="utf-8")
""",
                "w_sig.py",
            )

            srv, base = ui.start_ui_server(runs_root=runs_root, host="127.0.0.1", port=0, worker_argv=w_sig)
            th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                st, raw, _ = _http_req(
                    f"{base}api/approve",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv.csrf_token, "Origin": base.rstrip("/")},
                    body={"repo": str(repo), "plan": str(plan_path), "run_id": "stop1"},
                )
                self.assertEqual(st, 201, raw)
                app_res = json.loads(raw)
                run_key = app_res["run_key"]
                st_dir = Path(app_res["state_dir"])
                wt = Path(json.loads((st_dir / "approval.json").read_text())["worktree_path"])

                st_go, _, _ = _http_req(
                    f"{base}api/runs/{run_key}/start",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv.csrf_token, "Origin": base.rstrip("/")},
                    body={},
                )
                self.assertEqual(st_go, 202)
                for _ in range(50):
                    if (wt / "partial_keep.txt").is_file() and ui._is_run_lock_held(st_dir):
                        break
                    time.sleep(0.05)
                self.assertTrue((wt / "partial_keep.txt").is_file())

                st_stop, raw_stop, _ = _http_req(
                    f"{base}api/runs/{run_key}/stop",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv.csrf_token, "Origin": base.rstrip("/")},
                    body={},
                )
                self.assertEqual(st_stop, 202, raw_stop)
                self.assertTrue(json.loads(raw_stop)["stopped"])

                for _ in range(80):
                    if not ui._is_run_lock_held(st_dir) and nr.get_status(st_dir)["status"] == "INTERRUPTED":
                        break
                    time.sleep(0.05)
                self.assertEqual(nr.get_status(st_dir)["status"], "INTERRUPTED")
                self.assertTrue((wt / "partial_keep.txt").is_file())

                # Resume via UI -> finishes cleanly preserving partial_keep.txt!
                st_res, _, _ = _http_req(
                    f"{base}api/runs/{run_key}/resume",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv.csrf_token, "Origin": base.rstrip("/")},
                    body={},
                )
                self.assertEqual(st_res, 202)
                for _ in range(100):
                    if not ui._is_run_lock_held(st_dir) and nr.get_status(st_dir)["status"] == "COMPLETED":
                        break
                    time.sleep(0.1)
                self.assertEqual(nr.get_status(st_dir)["status"], "COMPLETED")
            finally:
                srv.shutdown()
                srv.server_close()

    def test_challenge_p1_p2_races_symlinks_exact_pid_ipv6_underscore_and_corrupt_watch(self) -> None:
        """Locks P1.1, P1.2, P1.3, P1.7, P1.8, P1.9, P2.1, P2.2, P2.4."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            runs_root = t / "runs"
            runs_root.mkdir()
            repo = t / "repo"
            _init_git_repo(repo)
            plan_path = _write_plan(repo, _base_plan())

            # P1.2: symlinked repo_hash subdir inside runs_root rejected BEFORE writing anything outside!
            outside = t / "outside"
            outside.mkdir()
            repo_hash = hashlib.sha256(str(repo.resolve()).encode("utf-8")).hexdigest()[:12]
            (runs_root / repo_hash).symlink_to(outside)
            with self.assertRaises(ValueError):
                ui.approve_via_cockpit(runs_root=runs_root, repo_path=str(repo), plan_path=str(plan_path), run_id="esc1")
            self.assertEqual(list(outside.iterdir()), [])
            (runs_root / repo_hash).unlink()

            # P2.1: run_id containing `__` round-trips cleanly through run_key and watch --once!
            app_u = ui.approve_via_cockpit(runs_root=runs_root, repo_path=str(repo), plan_path=str(plan_path), run_id="a__b")
            self.assertEqual(ui.get_run_detail(runs_root, app_u["run_key"])["run_id"], "a__b")

            # P1.7: symlinked runner_pid.json rejected BEFORE spawning child!
            st_u = Path(app_u["state_dir"])
            (st_u / "evidence" / "runner_pid.json").symlink_to(outside / "pid.json")
            with self.assertRaises(ValueError):
                ui.launch_detached_run(runs_root, app_u["run_key"], worker_argv=_make_worker(t, "pass", "noop_u.py"))
            self.assertFalse(ui._is_run_lock_held(st_u))
            (st_u / "evidence" / "runner_pid.json").unlink()

            # P1.1: two synchronized parallel launch calls -> exactly ONE 202 and ONE 409!
            w_slow = _make_worker(t, 'import os, time; from pathlib import Path; time.sleep(0.8); ms=os.environ["NESTRA_MILESTONE_ID"]; Path(ms.lower()+".txt").write_text("OK"+ms[1:])', "w_race.py")
            barrier = threading.Barrier(2)
            codes: list[int] = []

            def _do_start() -> None:
                barrier.wait()
                c, _ = ui.launch_detached_run(runs_root, app_u["run_key"], worker_argv=w_slow)
                codes.append(c)

            t1 = threading.Thread(target=_do_start)
            t2 = threading.Thread(target=_do_start)
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)
            self.assertEqual(sorted(codes), [202, 409], codes)
            for _ in range(100):
                if not ui._is_run_lock_held(st_u) and nr.get_status(st_u)["status"] == "COMPLETED":
                    break
                time.sleep(0.1)
            self.assertEqual(nr.get_status(st_u)["status"], "COMPLETED")

            # P1.9: CLI resume on COMPLETED run with no lock and stale active_worker.json leaves BOTH untouched!
            (st_u / "lock").unlink(missing_ok=True)
            stale_aw = st_u / "active_worker.json"
            stale_aw.write_text('{"pgid": 999999}', encoding="utf-8")
            rc_noop = ui.main(["resume", "--state-dir", str(st_u), "--json"])
            self.assertEqual(rc_noop, 0)
            self.assertFalse((st_u / "lock").exists())
            self.assertTrue(stale_aw.exists())

            # P2.2: IPv6 `::1` bind works cleanly!
            srv6, url6 = ui.start_ui_server(runs_root=runs_root, host="::1", port=0)
            try:
                self.assertIn("[::1]:", url6)
            finally:
                srv6.server_close()

            # P2.4: a corrupt run does NOT crash `watch --once`!
            bad_dir = runs_root / "bad_run"
            bad_dir.mkdir()
            (bad_dir / "approval.json").write_text('{"broken": true}', encoding="utf-8")
            p_w = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "nestra_ui.py"), "watch", "--runs-root", str(runs_root), "--once"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_w.returncode, 0, p_w.stderr)
            self.assertIn("CORRUPT", p_w.stdout)

            # Round 2 locks:
            # 1) P1.1, P1.3, P1.8: runs_root WITH SPACES handles parallel launch (202+409), active detection, and stop!
            sp_root = t / "my runs dir"
            sp_root.mkdir()
            app_sp = ui.approve_via_cockpit(runs_root=sp_root, repo_path=str(repo), plan_path=str(plan_path), run_id="sp1")
            st_sp = Path(app_sp["state_dir"])
            w_sp = _make_worker(t, 'import time; time.sleep(8.0)', "w_sp.py")
            b_sp = threading.Barrier(2)
            sp_codes: list[int] = []

            def _sp_go() -> None:
                b_sp.wait()
                c, _ = ui.launch_detached_run(sp_root, app_sp["run_key"], worker_argv=w_sp)
                sp_codes.append(c)

            ts1, ts2 = threading.Thread(target=_sp_go), threading.Thread(target=_sp_go)
            ts1.start()
            ts2.start()
            ts1.join(timeout=5)
            ts2.join(timeout=5)
            self.assertEqual(sorted(sp_codes), [202, 409], sp_codes)
            self.assertTrue(ui._is_run_lock_held(st_sp))
            sc_stop, res_stop = ui.stop_detached_run(sp_root, app_sp["run_key"])
            self.assertEqual(sc_stop, 202, res_stop)
            self.assertTrue(res_stop["stopped"])
            for _ in range(60):
                if not ui._is_run_lock_held(st_sp):
                    break
                time.sleep(0.05)

            # 2) P2.1: noncanonical Base64 key rejected!
            noncanon = app_u["run_key"][:-1] + ("B" if app_u["run_key"][-1] != "B" else "C")
            # Specifically construct a non-canonical encoding with altered unused padding bits:
            raw_b = base64.urlsafe_b64decode(app_u["run_key"] + "=" * ((4 - len(app_u["run_key"]) % 4) % 4))
            b64_std = base64.urlsafe_b64encode(raw_b).decode("ascii").rstrip("=")
            if len(b64_std) % 4 != 0:
                last_idx = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_".index(b64_std[-1])
                alt_char = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"[last_idx ^ 1]
                alt_key = b64_std[:-1] + alt_char
                with self.assertRaises(ValueError):
                    ui._decode_run_key(alt_key)

            # 3) P1.5: portless Host and Origin containing a path rejected with 403!
            srv_h, base_h = ui.start_ui_server(runs_root=runs_root, host="127.0.0.1", port=0)
            th_h = threading.Thread(target=srv_h.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th_h.start()
            try:
                import http.client
                conn = http.client.HTTPConnection("127.0.0.1", srv_h.server_port, timeout=5)
                conn.putrequest("GET", "/api/health", skip_host=True)
                conn.putheader("Host", "127.0.0.1")
                conn.endheaders()
                r_portless = conn.getresponse()
                self.assertEqual(r_portless.status, 403)
                r_portless.read()
                conn.close()

                # Forwarded loopback port (e.g. SSH/T3 port-forward localhost:59938 -> 127.0.0.1:<port>) works cleanly
                conn2 = http.client.HTTPConnection("127.0.0.1", srv_h.server_port, timeout=5)
                conn2.putrequest("GET", "/api/health", skip_host=True)
                conn2.putheader("Host", "localhost:59938")
                conn2.endheaders()
                r_fwd = conn2.getresponse()
                self.assertEqual(r_fwd.status, 200)
                r_fwd.read()
                conn2.close()

                st_opath, _, _ = _http_req(
                    f"{base_h}api/approve",
                    method="POST",
                    headers={"X-Nestra-CSRF": srv_h.csrf_token, "Origin": base_h.rstrip("/") + "/extra"},
                    body={"repo": str(repo), "plan": str(plan_path), "run_id": "x"},
                )
                self.assertEqual(st_opath, 403)
            finally:
                srv_h.shutdown()
                srv_h.server_close()


if __name__ == "__main__":
    unittest.main()
