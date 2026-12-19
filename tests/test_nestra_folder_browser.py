"""Folder selection over real HTTP in a disposable Mac-like filesystem."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import test_nestra_shared_folders as fixtures
import nestra_shared_folders as shared


class FolderBrowserTests(unittest.TestCase):
    # Reuse the real gateway and pairing fixtures without rerunning the base suite.
    setUp = fixtures.SharedFolderTests.setUp
    pair = fixtures.SharedFolderTests.pair
    runner = fixtures.SharedFolderTests.runner
    reload = fixtures.SharedFolderTests.reload
    api = fixtures.SharedFolderTests.api
    roots = fixtures.SharedFolderTests.roots
    post = fixtures.SharedFolderTests.post
    thread = fixtures.SharedFolderTests.thread
    turn = fixtures.SharedFolderTests.turn
    change = fixtures.SharedFolderTests.change
    commit = fixtures.SharedFolderTests.commit

    def local(self, route="choose", body=None, expected=200, csrf=True):
        headers = {"X-Nestra-CSRF": self.server.csrf_token} if csrf else {}
        code, result = fixtures.base._http_json(self.origin, "POST", "/api/v1/shared-folders/" + route,
                                                payload=body or {}, extra_headers=headers)
        self.assertEqual(code, expected, result)
        self.assertNotIn(str(self.home), json.dumps(result))
        return result

    def browse(self, location="", status=200, **kw):
        return self.api("browse", dict(location=location, **kw), status)

    def test_select_parent_then_share_and_register_from_mobile(self):
        (self.work / "Clients" / "Invoices").mkdir(parents=True)
        roots = self.browse()
        self.assertEqual([row["location"] for row in roots["folders"]], ["~", "/Volumes"])
        self.assertFalse(roots["can_share"])
        self.assertIsNone(roots["parent"])
        home = self.browse("~")
        self.assertEqual(home["parent"], "")
        self.assertFalse(home["can_share"])
        self.assertIn(dict(name="Work", location="~/Work"), home["folders"])
        self.assertEqual(self.browse("~/Projects")["reason"], "already_shared")
        selection = self.browse(self.browse("~/Work")["folders"][0]["location"])
        self.assertTrue(selection["can_share"])
        self.assertEqual(selection["parent"], "~/Work")
        self.assertEqual(selection["folders"], [dict(name="Invoices", location="~/Work/Clients/Invoices")])
        ticket = self.change(selection["location"])
        self.assertFalse(self.service.file.exists())
        self.commit(ticket)
        self.assertEqual(self.browse("~/Work")["reason"], "folder_conflict")
        self.assertEqual(self.browse(selection["location"])["reason"], "already_shared")
        self.assertEqual(self.post("browse", {"folder": "Clients"})["folders"][0]["folder"], "Clients/Invoices")
        self.commit(self.change("Clients", "remove"))
        self.assertTrue(self.browse(selection["location"])["can_share"])

    def test_browse_excludes_files_links_packages_hidden_and_private_folders(self):
        for name in (".hidden", "Library", "System", "App.app", "node_modules", "Private.photoslibrary"):
            (self.home / name).mkdir()
        (self.home / "link").symlink_to(self.work)
        (self.home / "note").write_text("private")
        names = {row["name"] for row in self.browse("~")["folders"]}
        self.assertFalse(names & {".hidden", "Library", "System", "App.app", "node_modules",
                                  "Private.photoslibrary", "link", "note"})
        for value in ("~/Library/Cloud", "~/Private.photoslibrary", "~/System"):
            self.browse(value, 403)
        for value in ("~/../tmp", "~/", "~/App.app", "~/Work//Nested", "Work", "~/.hidden",
                      "/Users/someone", "~/Work/" + "a" * 181, 2, None, {}):
            self.browse(value, 400)
        for value in ("~/link", "~/note"):
            self.browse(value, 409)
        self.browse("~/Missing", 404)
        (self.work / ".git").mkdir()
        (self.work / "src").mkdir()
        for value in ("~/Work", "~/Work/src"):
            self.assertEqual(self.browse(value, 409)["error"], "unsafe_repository")

    def test_volume_root_is_navigation_only(self):
        # Map a synthetic drive into the same descriptor-based enumeration as a real mount.
        drive = self.home / "SSD"
        (drive / "Clients").mkdir(parents=True)
        original = self.service.open
        def opened(folder, path):
            if folder.location == "/Volumes/SSD":
                return shared._directory(drive, drive)
            return original(folder, path)
        with patch.object(shared.os.path, "ismount", return_value=True), patch.object(self.service, "open", opened):
            mount = self.browse("/Volumes/SSD")
            self.assertFalse(mount["can_share"])
            self.assertEqual(mount["parent"], "/Volumes")
            self.assertEqual(mount["folders"], [{"name": "Clients", "location": "/Volumes/SSD/Clients"}])
            self.change("/Volumes/SSD", expected=400)
        with patch.object(shared.os.path, "ismount", return_value=False):
            self.browse("/Volumes/SSD", 409)
            self.browse("/Volumes/SSD/Clients", 409)

    def test_order_and_pagination(self):
        for n in range(103):
            (self.work / f"Sample {n:03}").mkdir()
        (self.work / "Żółty").mkdir()
        first = self.browse("~/Work")
        self.assertEqual(first["next_offset"], 100)
        second = self.browse("~/Work", offset=first["next_offset"])
        self.assertIsNone(second["next_offset"])
        self.assertEqual([row["name"] for row in first["folders"] + second["folders"]],
                         [f"Sample {n:03}" for n in range(103)] + ["Żółty"])
        self.assertFalse(self.browse("~/Work/Sample 000")["folders"])
        for offset in (-1, 0.1, False, None, "20"):
            self.browse("~/Work", 400, offset=offset)

    def test_policy_scopes_origin_and_local_picker_gate(self):
        with patch.object(shared, "_choose_directory") as picker:
            self.local(csrf=False, expected=401)
            self.local(body={"path": "~/Work"}, expected=400)
            self.assertEqual(self.api("choose", expected=403)["error"], "local_only")
            self.api("browse", {"location": "~", "file": True}, 400)
            self.api("browse", {}, 400)
            self.api("browse", {"location": "~"}, 403, extra_headers={"Origin": "https://example.com"})
            for scope in fixtures.base.SCOPES:
                token = self.pair([s for s in fixtures.base.SCOPES if s != scope])
                self.api("browse", {"location": "~"}, 403, token=token)
            for policy in ("", str(self.work)):
                self.reload(policy)
                self.assertFalse(self.api()["custom_allowed"])
                self.local(expected=403)
                for target in ("", "~", "~/Work", "/Volumes"):
                    self.browse(target, 403)
            picker.assert_not_called()

    def test_native_choose_cancel_busy_and_ticket_binding(self):
        with patch.object(shared, "_choose_directory", return_value=None):
            self.assertTrue(self.local()["cancelled"])
        with self.service._picker_lock:
            self.assertEqual(self.local(expected=409)["error"], "picker_busy")
        with patch.object(shared, "_choose_directory", return_value=self.work):
            preview = self.local()
        self.assertEqual(preview["location"], "~/Work")
        self.assertEqual(preview["action"], "add")
        self.commit(preview, 409)
        self.assertFalse(self.service.file.exists())
        applied = self.local("apply", {"ticket": preview["ticket"]})
        self.assertEqual(applied, self.api())
        self.assertEqual(self.roots(), ["Projects", "Work"])

    def test_native_choice_rechecked_before_confirmation(self):
        for path in (self.home, self.home.parent, self.home / "Library"):
            with patch.object(shared, "_choose_directory", return_value=path):
                self.local(expected=403)
        with patch.object(shared, "_choose_directory", return_value=self.work):
            preview = self.local()
        self.work.rename(self.home / "Other")
        self.work.mkdir()
        self.local("apply", {"ticket": preview["ticket"]}, 409)
        self.assertFalse(self.service.file.exists())

    def test_panel_adapter(self):
        with patch.object(sys, "platform", "darwin"), patch.object(subprocess, "run") as run:
            run.return_value.stdout = json.dumps(str(self.work))
            self.assertEqual(shared._choose_directory(), self.work)
            self.assertNotIn(str(self.work), str(run.call_args))
            run.return_value.stdout = "null"
            self.assertIsNone(shared._choose_directory())
            for value in ("garbage", '"/bad\\u0000path"', '"relative"'):
                run.return_value.stdout = value
                with self.assertRaisesRegex(shared.SetupError, "picker_unavailable"):
                    shared._choose_directory()
            run.side_effect = subprocess.TimeoutExpired("picker", 180)
            with self.assertRaisesRegex(shared.SetupError, "picker_timeout"):
                shared._choose_directory()

    def test_chat_navigation_is_non_mutating(self):
        tid = self.thread()
        for prompt in ("Browse Mac folders", "Choose a folder on my Mac", "Wybierz folder na Macu",
                       "Pokaz foldery na Macu", "Przeglądaj katalogi na Macu"):
            reply = self.turn(tid, prompt)
            self.assertEqual(reply["shared_folders"], {"action": "browse", "target": ""})
            self.assertFalse(reply.get("project_setup"))
        self.assertFalse(self.calls)
        self.assertFalse(self.service.file.exists())
        for prompt in ("Nie pokazuj folderów na Macu", "Choose a folder on my Mac?", "Create a project"):
            self.assertIsNone(shared.parse_shared_request(prompt))

    def test_mission_control_preview_and_cancel(self):
        from tests.test_living_eyes import _playwright_chromium_ready, vd, REPO_ROOT
        if not _playwright_chromium_ready():
            self.skipTest("Local Playwright Chromium unavailable")
        playwright, _ = vd._resolve_trusted_playwright_module(REPO_ROOT)
        sample = self.home / "Work & Studio"
        sample.mkdir()
        probe = r"""
const assert = require("node:assert/strict");
const [pw, url] = process.argv.slice(1);
(async () => {
  const browser = await require(pw).chromium.launch({headless:true});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(4000);
    const errors = [], writes = [];
    page.on("pageerror", e => errors.push(e.message));
    page.on("request", r => { if (r.url().endsWith("/shared-folders/apply")) writes.push(r.url()); });
    await page.goto(url);
    assert.deepEqual(errors,[]);
    await page.click("#btn-shared-folders");
    const modal = page.locator("#shared-folders-modal");
    const click = name => modal.getByRole("button", {name, exact:true}).click();
    await click("Choose folder…");
    await modal.getByText("~/Work & Studio", {exact:true}).waitFor();
    await click("Cancel");
    await click("Choose folder…");
    assert.equal(writes.length,0);
    await click("Share folder");
    await click("Stop sharing Work & Studio");
    await click("Stop sharing");
    await modal.getByText("Shared folders updated on this Mac.").waitFor();
    await click("Choose folder…");
    await modal.getByRole("button", {name:"Refresh"}).click();
    await modal.getByText("~/Projects", {exact:true}).waitFor();
    assert.equal(writes.length,2);
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(err => {console.error(err); process.exitCode = 1;});
"""
        with patch.object(shared, "_choose_directory", side_effect=[sample, sample, None]) as picker:
            proc = subprocess.run(["node", "-e", probe, playwright, self.origin],
                                  capture_output=True, text=True, timeout=24)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(picker.call_count, 3)
        self.assertEqual(self.roots(), ["Projects"])
        self.assertTrue(sample.is_dir())
