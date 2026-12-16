"""Integrated Gateway API, CLI, Runner-to-UI import, and Chromium E2E tests for Nestra v0.11.0 Idea Hive."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import nestra_run as nr  # noqa: E402
import nestra_ui as ui  # noqa: E402
import verify_delivery as vd  # noqa: E402


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(path), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(path), check=True)
    (path / "README.md").write_text("# Demo Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(path), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(path), check=True, capture_output=True)
    return path


def _req(url: str, *, method: str = "GET", token: str | None = None, body: dict | None = None, csrf: str | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if method == "POST":
        parts = urllib.request.urlparse(url)
        req.add_header("Origin", f"{parts.scheme}://{parts.netloc}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if csrf:
        req.add_header("X-Nestra-CSRF", csrf)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class TestIdeaHiveV011(unittest.TestCase):
    def setUp(self) -> None:
        offline = mock.patch.dict(os.environ, NESTRA_CHAT_LLM_DISABLED="1")
        offline.start()
        self.addCleanup(offline.stop)
        self.tmp = Path(tempfile.mkdtemp(prefix="nestra-v011-"))
        self.repo_a = _init_repo(self.tmp / "repo_a")
        self.repo_b = _init_repo(self.tmp / "repo_b")
        self.runs_root = self.tmp / "runs"
        self.auth_dir = self.tmp / "auth"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pair_token(self, srv: ui.MissionControlServer, url: str, scopes: list[str], label: str) -> str:
        ch = srv.device_store.create_pairing_challenge(scopes=scopes, label=label)
        code, payload = _req(f"{url}/api/v1/pair/complete", method="POST", body={"code": ch["code"], "label": label})
        self.assertIn(code, (200, 201), payload)
        return payload["token"]

    def test_gateway_scopes_zero_run_explore_linking_and_runner_import(self) -> None:
        srv, url = ui.start_ui_server(runs_root=self.runs_root, auth_dir=self.auth_dir, host="127.0.0.1", port=0)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        try:
            proj_a = srv.project_registry.register(project_id="alpha", repo_path=self.repo_a, label="Alpha")
            proj_b = srv.project_registry.register(project_id="beta", repo_path=self.repo_b, label="Beta")
            self.assertTrue(proj_a["project_uid"].startswith("proj_"))
            self.assertNotEqual(proj_a["project_uid"], proj_b["project_uid"])
            self.assertFalse(proj_a["idea_capture_muted"])

            tok_read = self._pair_token(srv, url, ["read"], "Reader")
            tok_chat = self._pair_token(srv, url, ["read", "chat"], "Chatter")
            tok_decide = self._pair_token(srv, url, ["read", "chat", "decide"], "OwnerPhone")

            # 1) Scope enforcement: read-only device cannot create/explore/mutate
            c, _ = _req(f"{url}/api/v1/projects/alpha/ideas", method="POST", token=tok_read, body={"text": "Nope"})
            self.assertEqual(c, 403)
            c, _ = _req(f"{url}/api/v1/projects/alpha/ideas/settings", method="POST", token=tok_chat, body={"idea_capture_muted": True})
            self.assertEqual(c, 403)

            # 2) Capture before ANY run exists (`chat` scope)
            c1, r1 = _req(f"{url}/api/v1/projects/alpha/ideas", method="POST", token=tok_chat, body={
                "text": "Unify retry backoff across transport adapters",
                "kind": "hypothesis",
                "why": "Seen in three separate modules",
            })
            self.assertEqual(c1, 201, r1)
            idea_a1 = r1["idea"]
            c2, r2 = _req(f"{url}/api/v1/projects/alpha/ideas", method="POST", token=tok_chat, body={
                "text": "Add dry-run summary flag to CLI",
                "kind": "idea",
            })
            self.assertEqual(c2, 201, r2)
            idea_a2 = r2["idea"]
            c3, r3 = _req(f"{url}/api/v1/projects/beta/ideas", method="POST", token=tok_chat, body={"text": "Beta-only note"})
            self.assertEqual(c3, 201, r3)
            idea_b1 = r3["idea"]

            # 3) Project-level Explore works with ZERO runs & supports multi-select (2 ideas)
            ce, re_out = _req(f"{url}/api/v1/projects/alpha/ideas/explore", method="POST", token=tok_chat, body={
                "idea_ids": [idea_a1["id"], idea_a2["id"]],
            })
            self.assertEqual(ce, 200, re_out)
            self.assertFalse(re_out["exchange"]["authorized_execution"])
            self.assertEqual(re_out["exchange"]["idea_ids"], [idea_a1["id"], idea_a2["id"]])

            # 4) State mutation requires `decide` scope (chat gets 403, decide gets 200)
            c_forbid, _ = _req(f"{url}/api/v1/projects/alpha/ideas/{idea_a1['id']}/state", method="POST", token=tok_chat, body={"state": "candidate", "candidate_version": "v0.12"})
            self.assertEqual(c_forbid, 403)
            c_ok, st_out = _req(f"{url}/api/v1/projects/alpha/ideas/{idea_a1['id']}/state", method="POST", token=tok_decide, body={"state": "candidate", "candidate_version": "v0.12", "candidate_note": "High leverage"})
            self.assertEqual(c_ok, 200, st_out)
            self.assertEqual(st_out["idea"]["state"], "candidate")
            self.assertEqual(st_out["idea"]["candidate_version"], "v0.12")

            # 5) Cross-project source_idea_ids rejected; valid source_idea_ids linked informationally without auto-run!
            c_cross, _ = _req(f"{url}/api/v1/drafts", method="POST", token=tok_chat, body={
                "project_id": "alpha",
                "vision": "Build unified retry adapter cleanly",
                "source_idea_ids": [idea_b1["id"]],
            })
            self.assertEqual(c_cross, 400)

            c_draft, draft_out = _req(f"{url}/api/v1/drafts", method="POST", token=tok_chat, body={
                "project_id": "alpha",
                "vision": "Build unified retry adapter cleanly",
                "source_idea_ids": [idea_a1["id"]],
            })
            self.assertEqual(c_draft, 201, draft_out)
            self.assertFalse(draft_out["approved"])
            c_show, show_out = _req(f"{url}/api/v1/projects/alpha/ideas/{idea_a1['id']}", token=tok_read)
            self.assertEqual(c_show, 200, show_out)
            self.assertIn(draft_out["draft_id"], show_out["idea"]["linked_draft_ids"])
            # Confirm zero runs were auto-created by capturing, exploring, marking candidate, or drafting!
            _, runs_res = _req(f"{url}/api/v1/runs", token=tok_read)
            self.assertEqual(runs_res["runs"], [])

            # 6) Real runner emits NESTRA_OBSERVATIONS_OUT_FILE -> Digest gets quiet count -> Gateway imports idempotently!
            worker = self.tmp / "obs_worker.py"
            worker.write_text(
                "import json, os\nfrom pathlib import Path\n"
                "Path('done.txt').write_text('ok\\n', encoding='utf-8')\n"
                "obs = os.environ.get('NESTRA_OBSERVATIONS_OUT_FILE')\n"
                "if obs:\n"
                "    Path(obs).write_text(json.dumps({'text': 'Repeated timeout pattern across workers', 'why': 'Observed during M1'}), encoding='utf-8')\n",
                encoding="utf-8",
            )
            plan_file = self.tmp / "plan.json"
            plan_file.write_text(json.dumps({
                "schema_version": "0.6",
                "goal": "Create done.txt",
                "criteria": [{"id": "C1", "text": "done.txt exists", "check": [sys.executable, "-c", "import pathlib, sys; sys.exit(0 if pathlib.Path('done.txt').is_file() else 1)"]}],
                "limits": {"wall_s": 120, "sessions": 3, "retries": 2, "session_s": 60},
                "permissions": {"allowed_scope": ["worktree"]},
                "milestones": [{"id": "M1", "title": "Write file", "task": "Write done.txt", "covers": ["C1"], "risk": []}],
            }), encoding="utf-8")

            for run_name in ("obs-run-1", "obs-run-2"):
                app = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo_a), plan_path=str(plan_file), run_id=run_name)
                st_dir = Path(app["state_dir"])
                rc, _ = nr.execute_run(state_dir=st_dir, is_resume=False, worker_argv=[sys.executable, str(worker)], push_notifier=lambda: None)
                self.assertEqual(rc, 0)
                digest = json.loads((st_dir / "evidence" / "digest.json").read_text(encoding="utf-8"))
                self.assertEqual(digest.get("observations_captured"), 1)

            # Repeated GETs must import idempotently (occurrences == 2 across the 2 runs, NEVER 4!)
            for _ in range(3):
                c_list, list_out = _req(f"{url}/api/v1/projects/alpha/ideas?source=agent&recurring=1", token=tok_read)
                self.assertEqual(c_list, 200, list_out)
                self.assertEqual(len(list_out["ideas"]), 1)
                self.assertEqual(list_out["ideas"][0]["occurrences"], 2)

            # Remote paired reader on GET /api/v1/runs/<k> receives project_id/project_uid with ZERO absolute host paths!
            _, runs_after = _req(f"{url}/api/v1/runs", token=tok_read)
            rk0 = runs_after["runs"][0]["run_key"]
            c_det, det_out = _req(f"{url}/api/v1/runs/{rk0}", token=tok_read)
            self.assertEqual(c_det, 200, det_out)
            self.assertEqual(det_out.get("project_id"), "alpha")
            self.assertEqual(det_out.get("project_uid"), proj_a["project_uid"])
            self.assertNotIn(str(self.tmp), json.dumps(det_out))

            # 7) Muting agent observations (`decide` scope) skips importing new runs while keeping manual capture!
            c_mute, mute_out = _req(f"{url}/api/v1/projects/alpha/ideas/settings", method="POST", token=tok_decide, body={"idea_capture_muted": True})
            self.assertEqual(c_mute, 200, mute_out)
            self.assertTrue(mute_out["idea_capture_muted"])

            worker2 = self.tmp / "obs_worker_muted.py"
            worker2.write_text(
                "import json, os\nfrom pathlib import Path\n"
                "Path('done.txt').write_text('ok\\n', encoding='utf-8')\n"
                "Path(os.environ['NESTRA_OBSERVATIONS_OUT_FILE']).write_text(json.dumps({'text': 'Should stay muted'}), encoding='utf-8')\n",
                encoding="utf-8",
            )
            app3 = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo_a), plan_path=str(plan_file), run_id="obs-run-3")
            rc3, _ = nr.execute_run(state_dir=Path(app3["state_dir"]), is_resume=False, worker_argv=[sys.executable, str(worker2)], push_notifier=lambda: None)
            self.assertEqual(rc3, 0)
            _, after_mute = _req(f"{url}/api/v1/projects/alpha/ideas?source=agent", token=tok_read)
            self.assertFalse(any("Should stay muted" in i["text"] for i in after_mute["ideas"]))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cli_idea_commands_and_no_idea_run_command(self) -> None:
        reg_cmd = [sys.executable, str(SCRIPTS / "nestra_ui.py"), "projects", "add", "--id", "cli-proj", "--repo", str(self.repo_a), "--auth-dir", str(self.auth_dir), "--json"]
        subprocess.run(reg_cmd, check=True, capture_output=True, text=True)

        # add
        p_add = subprocess.run(
            [sys.executable, str(SCRIPTS / "nestra_ui.py"), "idea", "add", "--project", "cli-proj", "--kind", "hypothesis", "--why", "CLI test", "Cache repo status safely", "--auth-dir", str(self.auth_dir), "--runs-root", str(self.runs_root), "--json"],
            check=True, capture_output=True, text=True,
        )
        added = json.loads(p_add.stdout)["idea"]
        self.assertEqual(added["kind"], "hypothesis")

        # list & show & explore & candidate & archive & mute
        p_list = subprocess.run(
            [sys.executable, str(SCRIPTS / "nestra_ui.py"), "idea", "list", "--project", "cli-proj", "--auth-dir", str(self.auth_dir), "--runs-root", str(self.runs_root), "--json"],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(len(json.loads(p_list.stdout)["ideas"]), 1)

        p_exp = subprocess.run(
            [sys.executable, str(SCRIPTS / "nestra_ui.py"), "idea", "explore", "--project", "cli-proj", added["id"], "--auth-dir", str(self.auth_dir), "--runs-root", str(self.runs_root), "--json"],
            check=True, capture_output=True, text=True,
        )
        self.assertFalse(json.loads(p_exp.stdout)["exchange"]["authorized_execution"])

        p_cand = subprocess.run(
            [sys.executable, str(SCRIPTS / "nestra_ui.py"), "idea", "candidate", "--project", "cli-proj", added["id"], "--version", "v0.12", "--auth-dir", str(self.auth_dir), "--json"],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(json.loads(p_cand.stdout)["state"], "candidate")

        p_arch = subprocess.run(
            [sys.executable, str(SCRIPTS / "nestra_ui.py"), "idea", "archive", "--project", "cli-proj", added["id"], "--auth-dir", str(self.auth_dir), "--json"],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(json.loads(p_arch.stdout)["state"], "archived")

        # `idea run` MUST NOT exist (explicit contract invariant)
        p_bad = subprocess.run(
            [sys.executable, str(SCRIPTS / "nestra_ui.py"), "idea", "run", "--project", "cli-proj", added["id"]],
            capture_output=True, text=True,
        )
        self.assertNotEqual(p_bad.returncode, 0)

    def test_web_ui_chromium_idea_hive_xss_safety_and_vision_handoff(self) -> None:
        ui._configure_living_eyes_path()
        node_bin = shutil.which("node")
        playwright_mod, _ = vd._resolve_trusted_playwright_module(ROOT)
        if not node_bin or not playwright_mod:
            self.skipTest("Local Node Playwright Chromium unavailable")

        srv, url = ui.start_ui_server(runs_root=self.runs_root, auth_dir=self.auth_dir, host="127.0.0.1", port=0)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        try:
            srv.project_registry.register(project_id="alpha-proj", repo_path=self.repo_a, label="Alpha Demo")
            srv.project_registry.register(project_id="beta-proj", repo_path=self.repo_b, label="Beta Demo")
            worker = self.tmp / "beta_worker.py"
            worker.write_text(
                "import json, os\nfrom pathlib import Path\n"
                "Path('done.txt').write_text('ok\\n', encoding='utf-8')\n"
                "Path(os.environ['NESTRA_OBSERVATIONS_OUT_FILE']).write_text(json.dumps({'text': 'Beta agent observation'}), encoding='utf-8')\n",
                encoding="utf-8",
            )
            plan_file = self.tmp / "beta_plan.json"
            plan_file.write_text(json.dumps({
                "schema_version": "0.6",
                "goal": "Beta goal",
                "criteria": [{"id": "C1", "text": "done.txt exists", "check": [sys.executable, "-c", "import pathlib, sys; sys.exit(0 if pathlib.Path('done.txt').is_file() else 1)"]}],
                "limits": {"wall_s": 120, "sessions": 3, "retries": 2, "session_s": 60},
                "permissions": {"allowed_scope": ["worktree"]},
                "milestones": [{"id": "M1", "title": "Write", "task": "Write", "covers": ["C1"], "risk": []}],
            }), encoding="utf-8")
            app_b = ui.approve_via_cockpit(runs_root=self.runs_root, repo_path=str(self.repo_b), plan_path=str(plan_file), run_id="beta-run-1")
            rc_b, _ = nr.execute_run(state_dir=Path(app_b["state_dir"]), is_resume=False, worker_argv=[sys.executable, str(worker)], push_notifier=lambda: None)
            self.assertEqual(rc_b, 0)

            script = r"""
const { chromium } = require(process.argv[1]);
const url = process.argv[2];
(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage();
  await page.goto(url, { waitUntil: "networkidle" });

  // 1) P2 #4: Clicking Beta's Morning Digest footer link MUST open Idea Hive directly on beta-proj (not alpha-proj!)
  await page.waitForSelector('[data-open-ideas="beta-proj"]');
  await page.click('[data-open-ideas="beta-proj"]');
  await page.waitForSelector("#ideas-modal[open]");
  await page.waitForSelector("#ideas-list .idea-act");
  if (await page.inputValue("#sel-ideas-project") !== "beta-proj") {
    throw new Error("Digest link opened wrong project: " + await page.inputValue("#sel-ideas-project"));
  }

  // 2) Switch to alpha-proj, submit XSS payload -> inert plain text, zero <img>
  await page.selectOption("#sel-ideas-project", "alpha-proj");
  const xssText = '<img src=x onerror="window.__xss=1"> Explore modular cache';
  await page.fill("#inp-idea-text", xssText);
  await page.click("#btn-idea-save");
  await page.waitForSelector("#ideas-list .idea-act");
  if (await page.evaluate(() => window.__xss || 0) !== 0) throw new Error("XSS executed");
  if (await page.locator("#ideas-list img").count() !== 0) throw new Error("Injected <img> element found");

  // 3) P2 #1: Explore alpha-proj, then switch to beta-proj -> Explore box MUST reset/hide!
  await page.click('#ideas-list .idea-act[data-act="explore"]');
  await page.waitForSelector("#ideas-explore-box:not([hidden])");
  await page.selectOption("#sel-ideas-project", "beta-proj");
  const exploreHidden = await page.evaluate(() => document.getElementById("ideas-explore-box").hidden);
  if (!exploreHidden) throw new Error("Explore box survived project switch!");

  // 4) P2 #3: Delay save response and type a second note -> completion MUST preserve second note!
  await page.route("**/api/v1/projects/beta-proj/ideas", async route => {
    if (route.request().method() === "POST") {
      await new Promise(r => setTimeout(r, 350));
    }
    await route.continue();
  });
  await page.fill("#inp-idea-text", "First delayed note");
  const clickPromise = page.click("#btn-idea-save");
  await new Promise(r => setTimeout(r, 80));
  await page.fill("#inp-idea-text", "Second note typed mid-flight");
  await clickPromise;
  await new Promise(r => setTimeout(r, 450));
  const afterSaveVal = await page.inputValue("#inp-idea-text");
  if (afterSaveVal !== "Second note typed mid-flight") {
    throw new Error("Delayed save erased subsequent typing: " + afterSaveVal);
  }
  await page.unroute("**/api/v1/projects/beta-proj/ideas");

  // 5) P1 #1: Delayed Alpha draft response MUST NOT restore approval preview after Beta Vision handoff!
  await page.click("#btn-ideas-close");
  await page.route("**/api/v1/drafts", async route => {
    if (route.request().method() === "POST") {
      await new Promise(r => setTimeout(r, 350));
    }
    await route.continue();
  });
  await page.click("#btn-chat");
  await page.click("#tab-plan");
  await page.fill("#inp-draft-target", "alpha-proj");
  await page.fill("#inp-draft-vision", "Build alpha feature cleanly");
  await page.click('#draft-form button.primary');
  await new Promise(r => setTimeout(r, 60));
  await page.click("#btn-chat-close");

  // P2 #1: Delay GET on alpha-proj switch to verify old Beta rows clear immediately during load!
  await page.click("#btn-ideas");
  await page.waitForSelector("#ideas-modal[open]");
  await page.selectOption("#sel-ideas-project", "beta-proj");
  await page.waitForSelector("#ideas-list .idea-act");
  await page.route("**/api/v1/projects/alpha-proj/ideas*", async route => {
    await new Promise(r => setTimeout(r, 250));
    await route.continue();
  });
  const switchPromise = page.selectOption("#sel-ideas-project", "alpha-proj");
  await new Promise(r => setTimeout(r, 40));
  const staleActCount = await page.locator("#ideas-list .idea-act").count();
  if (staleActCount !== 0) throw new Error("Old Beta rows remained clickable while Alpha loaded: " + staleActCount);
  await switchPromise;
  await page.unroute("**/api/v1/projects/alpha-proj/ideas*");

  await page.selectOption("#sel-ideas-project", "beta-proj");
  await page.waitForSelector("#ideas-list .idea-act");
  await page.click('#ideas-list .idea-act[data-act="vision"]');
  await page.waitForSelector("#chat-modal[open]");
  // Wait long enough for the delayed Alpha draft response to arrive and verify it is discarded!
  await new Promise(r => setTimeout(r, 450));
  await page.unroute("**/api/v1/drafts");
  const targetVal = await page.inputValue("#inp-draft-target");
  const previewHidden = await page.evaluate(() => document.getElementById("draft-preview").hidden);
  if (targetVal !== "beta-proj") throw new Error("Unexpected draft target: " + targetVal);
  if (!previewHidden) throw new Error("Delayed Alpha draft approval preview restored after Beta Vision handoff!");

  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
            proc = subprocess.run([node_bin, "-e", script, playwright_mod, url], capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
