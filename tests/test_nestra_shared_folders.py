"""Owner folder management through a real HTTP server with a disposable HOME."""
import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import test_nestra_project_setup as base
import nestra_gateway as gateway
import nestra_shared_folders as shared
from nestra_shared_folders import parse_shared_request


class SharedFolderTests(unittest.TestCase):
    pair = base.ProjectSetupTests.pair
    post = base.ProjectSetupTests.post
    runner = base.ProjectSetupTests.runner
    thread = base.ProjectSetupTests.thread
    turn = base.ProjectSetupTests.turn
    preview = base.ProjectSetupTests.preview
    apply = base.ProjectSetupTests.apply

    def setUp(self):
        base.ProjectSetupTests.setUp(self)
        self.work = self.home / "Work"
        self.work.mkdir()
        self.reload()

    def reload(self, policy=None):
        with patch.dict(os.environ, HOME=str(self.home)):
            if policy is None:
                os.environ.pop("NESTRA_MOBILE_PROJECT_ROOTS", None)
            else:
                os.environ["NESTRA_MOBILE_PROJECT_ROOTS"] = policy
            self.server.project_setup = base.ui.setup.ProjectSetup(self.server.project_registry)
        self.service = self.server.project_setup.shared

    def api(self, route="list", body=None, expected=200, token=None, **kw):
        code, result = base._http_json(self.origin, "POST", "/api/v1/shared-folders/" + route,
                                      token=token or self.token, payload=body or {}, **kw)
        self.assertEqual(code, expected, result)
        self.assertNotIn(str(self.home), json.dumps(result))
        if code == 200:
            self.assertEqual(result["node_id"], self.server.node_id)
        return result

    def change(self, target="~/Work", action="add", expected=200):
        return self.api("preview", dict(action=action, target=target), expected)

    def commit(self, preview, expected=200, **kw):
        return self.api("apply", {"ticket": preview["ticket"]}, expected, **kw)

    def roots(self):
        return [r["name"] for r in self.post("browse", {"folder": ""})["folders"]]

    def test_roundtrip_chat_setup_then_remove_keeps_registered_project(self):
        sample = self.work / "Sample"
        sample.mkdir()
        (sample / "doc").write_text("intact")
        tid = self.thread()
        self.assertEqual(self.roots(), ["Projects"])
        self.assertIn(dict(name="Work", location="~/Work", available=True), self.api()["suggestions"])
        self.assertTrue(self.api()["custom_allowed"])
        self.assertEqual(self.turn(tid, "Show shared folders")["shared_folders"]["action"], "list")
        request = self.turn(tid, "Udostępnij katalog ~/Work")["shared_folders"]
        self.assertEqual(request, dict(action="add", target="~/Work"))
        preview = self.api("preview", request)
        self.assertEqual(preview["remaining"], 2)
        self.assertFalse(self.service.file.exists())
        self.post("browse", {"folder": "Work"}, 400)
        result = self.commit(preview)
        self.assertEqual(result, self.commit(preview))
        self.assertEqual(self.service.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.roots(), ["Projects", "Work"])
        self.assertEqual(self.api(token=self.pair()), result)
        self.reload()
        self.assertEqual(self.api(), result)
        self.assertEqual(self.post("browse", {"folder": "Work"})["folders"][0]["folder"], "Work/Sample")
        setup = self.turn(tid, "Dodaj folder Work/Sample jako projekt")["project_setup"]
        project = self.apply(self.post("preview", setup))["project"]
        pending = self.preview("Work", "Pending")
        request = self.turn(tid, "Przestań udostępniać folder Work")["shared_folders"]
        self.assertEqual(request, dict(action="remove", target="Work"))
        self.assertEqual(self.roots(), ["Projects", "Work"])
        self.commit(self.api("preview", request))
        self.apply(pending, 409)
        self.assertFalse((self.work / "Pending").exists())
        self.reload()
        self.assertEqual(self.roots(), ["Projects"])
        self.assertEqual((sample / "doc").read_text(), "intact")
        self.assertEqual(self.server.project_registry.list_public(), [project])
        self.assertFalse(self.calls)
        card = self.turn(self.thread("sample"), "Przygotuj plan")["plan_card"]
        self.assertEqual(card["project_id"], "sample")
        self.assertFalse(card["approved"])

    def test_unavailable_default_keeps_reserved_alias_and_can_recover(self):
        self.root.rmdir()
        for kind in ("file", "link", "dangling"):
            with self.subTest(kind=kind):
                if kind == "file":
                    self.root.write_text("unchanged")
                else:
                    self.root.symlink_to(self.work if kind == "link" else self.home / "Missing")
                self.reload()
                self.assertEqual(self.roots(), [])
                self.assertFalse(self.api()["folders"][0]["available"])
                self.assertEqual(self.server.project_setup.chat_default, "")
                self.post("browse", {"folder": "Projects"}, 409)
                self.preview(expected=409)
                self.assertFalse((self.home / "Missing").exists())
                (self.work / "Projects").mkdir(exist_ok=True)
                self.change("Work/Projects", expected=409)
                self.commit(self.change("Projects", "remove"))
                self.root.unlink()
                self.commit(self.change("~/Projects"))
                self.assertEqual(json.loads(self.service.file.read_text())["extra"], {})
                self.reload()
                self.assertEqual(self.roots(), ["Projects"])
                self.assertFalse(self.root.exists())

    def test_system_aliases_and_configured_home(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            home = Path(tmp)
            (home / "Work").mkdir()
            with patch.dict(os.environ, HOME=tmp, NESTRA_MOBILE_PROJECT_ROOTS=tmp + os.pathsep + "~/Work"):
                self.server.project_setup = base.ui.setup.ProjectSetup(self.server.project_registry)
            self.assertEqual(self.roots(), ["Work"])
            self.assertTrue(self.post("browse", {"folder": "Work"})["can_create"])

    def test_chat_polish_word_order_and_relative_path(self):
        tid = self.thread()
        for content in ("Dodaj folder ~/Work do udostępnionych", "Dodaj folder do udostepnionych ~/Work/",
                        "Dodaj katalog ~/Work do udostępnionych katalogów",
                        "Dodaj folder do udostępnionych katalogów ~/Work", "Add folder ~/Work to shared folders"):
            message = self.turn(tid, content)
            self.assertEqual(message["shared_folders"], dict(action="add", target="~/Work"))
            self.assertNotIn("project_setup", message)
        for content in ("Dodaj folder do udostępnionych katalogów", "Dodaj folder do udostępnionych folderów",
                        "Add a folder to shared folders", "Add folder to shared folders"):
            self.assertEqual(parse_shared_request(content), dict(action="add", target=""))
        (self.work / "Clients").mkdir()
        self.commit(self.change("Work/Clients/"))
        self.commit(self.change("Work/Clients", "remove"))
        self.assertEqual(self.roots(), ["Projects"])
        self.assertFalse(self.calls)

    def test_disabled_default_and_empty_policy(self):
        self.root.rmdir()
        change = self.change("Projects", "remove")
        self.assertEqual(change["remaining"], 0)
        self.commit(change)
        self.reload()
        self.assertEqual(self.roots(), [])
        self.assertEqual(self.api()["suggestions"][0]["location"], "~/Projects")
        self.commit(self.change("Projects"))
        self.assertFalse(self.root.exists())
        self.assertEqual(self.roots(), ["Projects"])
        self.reload("")
        self.assertFalse(self.api()["custom_allowed"])
        self.assertEqual(self.roots(), [])
        self.change("Work", expected=403)

    def test_admin_policy_only_configured_paths(self):
        self.commit(self.change())
        self.reload(str(self.root))
        self.assertEqual(self.roots(), ["Projects"])
        self.assertFalse(self.api()["custom_allowed"])
        self.change("~/Work", expected=403)
        self.commit(self.change("Projects", "remove"))
        self.assertEqual(self.roots(), [])
        self.reload(str(self.root))
        self.assertEqual(self.api()["suggestions"], [dict(name="Projects", location="@Projects", available=True)])
        self.commit(self.change("@Projects"))
        self.assertEqual(self.roots(), ["Projects"])

    def test_origin_scopes_generation_and_exact_payloads(self):
        pending = self.change()
        for scope in base.SCOPES:
            token = self.pair([s for s in base.SCOPES if s != scope])
            self.api(expected=403, token=token)
            self.commit(pending, 403, token=token)
        self.commit(pending, 403, extra_headers={"Origin": "https://example.com"})
        self.commit(pending, 409, token=self.pair())
        self.api("apply", {"ticket": pending["ticket"], "target": "Projects"}, 400)
        for value in (None, {}, [], "", 123):
            self.change(value, expected=400)
            self.change(action=value, expected=400)
        with patch.object(self.server.device_store, "check_principal_access",
                          side_effect=[(True, "ok"), (False, "permissions_changed")]):
            self.commit(pending, 403)
        self.assertFalse(self.service.file.exists())
        self.service.tickets[pending["ticket"]].expires = 0
        self.commit(pending, 409)

    def test_confirmation_conflicts_and_concurrent_replay(self):
        first = self.change()
        other = self.change("Projects", "remove")
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.map(self.commit, [first, first])
        self.assertEqual(a, b)
        self.commit(other, 409)
        self.assertEqual(self.change("Work", expected=409)["error"], "already_shared")
        self.commit(self.change("Work", "remove"))
        self.commit(first, 409)
        self.assertEqual(self.change("Work", "remove", 409)["error"], "not_shared")

    def test_independent_host_instances_serialize_competing_changes(self):
        (self.home / "Team").mkdir()
        with patch.dict(os.environ, HOME=str(self.home)):
            os.environ.pop("NESTRA_MOBILE_PROJECT_ROOTS", None)
            other = shared.SharedFolders(gateway.ProjectRegistry(self.home / "auth"))
        barrier = threading.Barrier(2)

        def confirm(service, name):
            owner = (name, 1, 1)
            ticket = service.preview(owner, "add", name)["ticket"]
            barrier.wait(timeout=5)
            try:
                service.apply(owner, ticket, recheck=lambda: None)
                return "applied"
            except shared.SetupError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(confirm, [self.service, other], ["Work", "Team"]))
        self.assertCountEqual(outcomes, ["applied", "stale_preview"])
        self.assertEqual(len(self.roots()), 2)

    def test_external_volume_disconnect_and_reconnect(self):
        # Map a synthetic mount to a real disposable directory. No real /Volumes access.
        drive = self.home / "Drive"
        child = drive / "Clients" / "Invoices"
        child.mkdir(parents=True)
        original = shared._directory

        def temporary_drive(path, root, pin=None, *, boundary):
            if str(path).startswith("/Volumes/External/"):
                root = drive / "Clients"
                path = drive / path.relative_to("/Volumes/External")
                boundary = drive
            return original(path, root, pin, boundary=boundary)

        with patch.object(shared, "_directory", temporary_drive), patch.object(os.path, "ismount", return_value=True) as mounted:
            change = self.change("/Volumes/External/Clients")
            self.assertEqual(change["name"], "Clients")
            self.commit(change)
            self.assertEqual(self.post("browse", {"folder": "Clients"})["folders"][0]["name"], "Invoices")
            mounted.return_value = False
            self.assertFalse(self.api()["folders"][0]["available"])
            self.assertEqual(self.roots(), ["Projects"])
            mounted.return_value = True
            self.assertIn("Clients", self.roots())
            mounted.return_value = False
            self.commit(self.change("Clients", "remove"))
        self.assertTrue(child.exists())

    def test_folder_replaced_before_and_after_confirmation(self):
        first = self.change()
        self.work.rename(self.home / "Old")
        self.work.mkdir()
        self.commit(first, 409)
        self.commit(self.change())
        self.work.rename(self.home / "Original")
        self.work.mkdir()
        self.reload()
        self.assertEqual(self.roots(), ["Projects"])
        self.assertFalse(self.api()["folders"][1]["available"])
        self.post("browse", {"folder": "Work"}, 409)
        self.preview("Work", "No", expected=409)
        self.commit(self.change("Work", "remove"))
        self.assertTrue(self.work.exists())

    def test_missing_custom_folder_remains_removable(self):
        self.commit(self.change())
        self.work.rmdir()
        self.reload()
        self.assertFalse(self.api()["folders"][1]["available"])
        self.commit(self.change("Work", "remove"))
        self.assertEqual(self.roots(), ["Projects"])

    def test_location_rules_and_collisions(self):
        for target in ("~/", "../Work", "~/.ssh", "Work/.git", "Work//Foo", "Work/../Other", "/Volumes/SSD"):
            self.change(target, expected=400)
        for target in ("/", "/Users/test", "~/Library/Secrets", "~/Applications", "/etc"):
            self.change(target, expected=403)
        self.change("Unknown", expected=404)
        (self.home / "Link").symlink_to(self.work)
        self.change("Link", expected=409)
        (self.work / "Client").mkdir()
        (self.work / "Projects").mkdir()
        self.change("Work/Projects", expected=409)
        self.commit(self.change("Work/Client"))
        self.assertEqual(self.roots(), ["Client", "Projects"])
        self.change("Work", expected=409)
        self.change("Work/Client/Child", expected=409)
        self.commit(self.change("Client", "remove"))
        (self.work / ".git").mkdir()
        self.change("Work", expected=409)
        self.change("Work/Client", expected=409)

    def test_new_repository_above_workspace_stops_browsing(self):
        (self.work / "Client").mkdir()
        self.commit(self.change("Work/Client"))
        (self.work / ".git").mkdir()
        self.assertEqual(self.roots(), ["Projects"])
        self.post("browse", {"folder": "Client"}, 409)
        self.preview("Client", "Draft", expected=409)

    def test_corrupt_storage_fails_closed(self):
        self.service.file.write_text("{}")
        self.api(expected=409)
        self.post("browse", {"folder": ""}, 409)
        self.assertIsNone(self.turn(self.thread(), "Hello").get("shared_folders"))

    def test_chat_requires_owner_and_explicit_command(self):
        for text in ("Show shared folders", "Pokaż udostępnione katalogi", "Zarządzaj udostępnionymi folderami"):
            self.assertEqual(parse_shared_request(text), dict(action="list", target=""))
        self.assertEqual(parse_shared_request("Udostepnij folder „Work”"), dict(action="add", target="Work"))
        self.assertEqual(parse_shared_request("Stop sharing folder Work"), dict(action="remove", target="Work"))
        self.assertEqual(parse_shared_request("Share folder /Users/test")["target"], "")
        for text in ("Do not share folder Work", "Udostępnij folder Work?", "Dodaj folder jako projekt"):
            self.assertIsNone(parse_shared_request(text))
        token = self.pair(["read", "chat"])
        denied = self.turn(self.thread(token=token), "Share folder Work", token)
        self.assertNotIn("shared_folders", denied)
        self.assertFalse(self.calls)
        self.assertFalse(self.service.file.exists())
