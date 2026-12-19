"""Owner project onboarding on a disposable Mac-like workspace via the real HTTP gateway."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
from test_nestra_v021_agentic_mobile import _http_json, _init_repo, _wait_turn, nc, ui

SCOPES = ["read", "chat", "code_read", "decide"]


def git(path, *args):
    return subprocess.check_output(["git", *args], cwd=path, text=True).strip()


class ProjectSetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = self.home = Path(tmp.name).resolve()
        self.root = home / "Projects"
        self.root.mkdir()
        with patch.dict(os.environ, NESTRA_MOBILE_PROJECT_ROOTS=str(self.root)):
            self.server, origin = ui.start_ui_server(runs_root=home / "runs", auth_dir=home / "auth", port=0)
        self.origin = origin.rstrip("/")
        self.token = self.pair()
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.calls = []
        self.server.chat_store.llm_adapter = nc.HostLLMAdapter(runner=self.runner)

    def pair(self, scopes=SCOPES):
        store = self.server.device_store
        challenge = store.create_pairing_challenge(scopes=scopes, label="Phone")
        return store.redeem_pairing_challenge(code=challenge["code"], device_label="QA")[1]["token"]

    def runner(self, mode, prompt, timeout):
        self.calls.append(mode)
        if mode == "plan":
            return json.dumps({"goal": "Faktury", "milestones": [{"id": "M1", "task": "Test invoices"}]})
        return json.dumps({"reply": "OK", "project_setup": {"mode": "create", "name": "Forged"}})

    def post(self, action, body, expected=200, token=None, **kw):
        code, result = _http_json(self.origin, "POST", "/api/v1/project-setup/" + action, token=token or self.token,
                                  payload=body, **kw)
        self.assertEqual(code, expected, result)
        self.assertNotIn(str(self.home), json.dumps(result))
        if code == 200:
            self.assertEqual(result["node_id"], self.server.node_id)
        return result

    def preview(self, folder="Projects", name="Faktury", mode="create", expected=200):
        return self.post("preview", dict(mode=mode, folder=folder, name=name), expected)

    def existing(self, name):
        return self.preview("Projects/" + name, "", "existing")

    def apply(self, preview, expected=200, **kw):
        return self.post("apply", {"ticket": preview["ticket"]}, expected, **kw)

    def thread(self, project_id=None, token=None):
        code, data = _http_json(self.origin, "POST", "/api/v1/chat/threads", token=token or self.token,
                               payload={"project_id": project_id})
        self.assertEqual(code, 201)
        return data["thread"]["thread_id"]

    def turn(self, tid, message, token=None):
        token = token or self.token
        code, res = _http_json(self.origin, "POST", f"/api/v1/chat/threads/{tid}/turns",
                               token=token, payload={"message": message})
        self.assertEqual(code, 202, res)
        done = _wait_turn(self.origin, token, tid, res["turn"]["turn_id"])
        self.assertEqual(done["turn"]["status"], "completed", done)
        return done["events"][-1]["assistant_message"]

    def test_chat_to_new_project_to_draft(self):
        tid = self.thread()
        response = self.turn(tid, "Załóż nowy projekt o nazwie Faktury w folderze Projects")
        request = response["project_setup"]
        self.assertEqual(request, dict(mode="create", folder="Projects", name="Faktury"))
        self.assertFalse(self.calls)
        preview = self.post("preview", request)
        self.assertEqual(preview["git_state"], "new")
        folder = self.root / "Faktury"
        self.assertFalse(folder.exists())
        self.assertEqual(self.server.project_registry.list_public(), [])
        result = self.apply(preview)
        self.assertTrue(result["created"])
        self.assertEqual(result, self.apply(preview))
        self.assertEqual(git(folder, "rev-list", "--count", "HEAD"), "1")
        self.assertEqual(git(folder, "ls-tree", "HEAD"), "")
        self.assertEqual(result["project"]["head_sha"], git(folder, "rev-parse", "HEAD"))
        self.assertEqual(self.server.project_registry.list_public(), [result["project"]])
        self.assertEqual(self.server.chat_store.get_thread(tid)["project_id"], None)
        scoped = self.thread("faktury")
        card = self.turn(scoped, "Przygotuj plan")["plan_card"]
        self.assertEqual(card["project_id"], "faktury")
        self.assertFalse(card["approved"])
        self.assertEqual(self.calls, ["plan"])

    def test_browse_and_select_existing_without_adding_files(self):
        (self.root / "Team").mkdir()
        repo = self.root / "Team" / "Łódź 2026"
        repo.mkdir()
        (repo / ".env").write_text("PRIVATE")
        (repo / "app.py").write_text("pass")
        (self.root / ".private").mkdir()
        (self.root / "plain.txt").touch()
        (self.root / "alias").symlink_to(self.home)
        roots = self.post("browse", {"folder": ""})
        self.assertEqual(roots["folders"], [{"name": "Projects", "folder": "Projects"}])
        listing = self.post("browse", {"folder": "Projects"})
        self.assertEqual(listing["folders"], [{"name": "Team", "folder": "Projects/Team"}])
        self.assertFalse(listing["can_select"])
        folder = self.post("browse", {"folder": "Projects/Team"})["folders"][0]["folder"]
        request = self.turn(self.thread(), f"Dodaj folder {folder} jako projekt")["project_setup"]
        self.assertEqual(request, dict(mode="existing", name="", folder=folder))
        preview = self.post("preview", request)
        self.assertEqual(preview["git_state"], "untracked")
        self.assertFalse((repo / ".git").exists())
        result = self.apply(preview)
        self.assertEqual(result["project"]["project_id"], "lodz-2026")
        self.assertEqual(git(repo, "ls-files"), "")
        self.assertEqual((repo / ".env").read_text(), "PRIVATE")
        self.assertEqual((repo / "app.py").read_text(), "pass")

    def test_preserve_existing_history_and_registration(self):
        repo = self.root / "Garden"
        _init_repo(repo)
        (repo / "README.md").write_text("unsaved")
        old = git(repo, "rev-parse", "HEAD")
        rec = self.server.project_registry.register(project_id="garden-1", repo_path=repo, label="Garden team")
        preview = self.existing("Garden")
        self.assertTrue(preview["already_registered"])
        self.assertEqual(preview["git_state"], "ready")
        result = self.apply(preview)
        self.assertFalse(result["created"])
        self.assertEqual(result["project"]["project_uid"], rec["project_uid"])
        self.assertEqual(git(repo, "rev-parse", "HEAD"), old)
        self.assertEqual((repo / "README.md").read_text(), "unsaved")
        self.assertFalse(self.post("browse", {"folder": "Projects/Garden"})["can_create"])
        self.preview("Projects/Garden", "Nested", expected=409)

    def test_reopen_preserves_display_labels_and_rejects_changed_registration(self):
        repo = self.root / "Billing"
        _init_repo(repo)
        registry = self.server.project_registry
        for label in ("Acme: Billing", "Web / API", "Build", "MyApp.app", "Release v1.", "-internal"):
            with self.subTest(label=label):
                record = registry.register(project_id="billing", repo_path=repo, label=label)
                preview = self.existing("Billing")
                self.assertEqual(preview["label"], label)
                result = self.apply(preview)
                self.assertFalse(result["created"])
                self.assertEqual(result["project"]["project_uid"], record["project_uid"])
        stale = self.existing("Billing")
        registry.register(project_id="billing", repo_path=repo, label="Renamed")
        self.apply(stale, 409)

    def test_long_folder_uses_original_input_on_confirmation(self):
        for name in ("a" * 79 + ".x", "b" * 79 + " x", "c" * 76 + ".app.bak"):
            with self.subTest(name=name):
                repo = self.root / name
                repo.mkdir()
                preview = self.existing(name)
                result = self.apply(preview)
                self.assertEqual(result["project"]["label"], preview["label"])
                self.assertEqual(preview["folder"], "Projects/" + name)
                self.assertEqual(git(repo, "ls-tree", "HEAD"), "")

    def test_project_plan_stays_in_current_chat(self):
        self.apply(self.preview())
        for command in ("Create a project plan", "Create a project plan for Faktury",
                        "Create a new project plan in Polish"):
            with self.subTest(command=command):
                result = self.turn(self.thread("faktury"), command)
                self.assertNotIn("project_setup", result)
                self.assertEqual(result["plan_card"]["project_id"], "faktury")
                self.assertFalse(result["plan_card"]["approved"])
        self.assertEqual(self.calls, ["plan"] * 3)

    def test_chat_uses_configured_workspaces_and_polish_without_accents(self):
        work = self.home / "Work"
        (work / "Moon").mkdir(parents=True)
        with patch.dict(os.environ, NESTRA_MOBILE_PROJECT_ROOTS=str(work)):
            self.server.project_setup = ui.setup.ProjectSetup(self.server.project_registry)
        message = self.turn(self.thread(), "Zaloz nowy projekt Faktury")
        self.assertIn("Sprawdź folder", message["content"])
        self.assertEqual(self.post("preview", message["project_setup"])["folder"], "Work/Faktury")
        tid = self.thread()
        self.turn(tid, "Show projects")
        existing = self.turn(tid, "Utworz projekt z folderu Work/Moon")
        self.assertIn("Sprawdź folder", existing["content"])
        self.assertEqual(existing["project_setup"], dict(mode="existing", folder="Work/Moon", name=""))
        with patch.dict(os.environ, NESTRA_MOBILE_PROJECT_ROOTS=os.pathsep.join(map(str, (work, self.root)))):
            self.server.project_setup = ui.setup.ProjectSetup(self.server.project_registry)
        self.assertEqual(self.turn(self.thread(), "Create a project named Invoices")["project_setup"]["folder"], "")

    def test_unusable_workspace_and_corrupt_repository(self):
        repo = self.root / "Broken"
        _init_repo(repo)
        (repo / ".git/HEAD").write_text("bad head")
        self.assertEqual(self.preview("Projects/Broken", "", "existing", 409)["error"], "unsafe_repository")
        with patch.dict(os.environ, HOME=str(self.home / "other-home")):
            os.environ.pop("NESTRA_MOBILE_PROJECT_ROOTS", None)
            Path.home().mkdir()
            (Path.home() / "Projects").touch()
            self.server.project_setup = ui.setup.ProjectSetup(self.server.project_registry)
            self.assertEqual(self.post("browse", {"folder": ""})["folders"], [])

    def test_initial_commit_preserves_staging_and_ignores_hooks(self):
        repo = self.root / "Garden"
        repo.mkdir()
        git(repo, "init", "-q")
        (repo / "data").write_text("private")
        git(repo, "add", "data")
        hook = repo / ".git/hooks/reference-transaction"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\ntouch triggered\n")
        hook.chmod(0o700)
        preview = self.existing("Garden")
        self.assertEqual(preview["git_state"], "unborn")
        self.apply(preview)
        self.assertFalse((repo / "triggered").exists())
        self.assertEqual(git(repo, "ls-tree", "HEAD"), "")
        self.assertEqual(git(repo, "diff", "--cached", "--name-only"), "data")

    def test_existing_sha256_repository(self):
        repo = self.root / "Journal"
        repo.mkdir()
        git(repo, "init", "-q", "--object-format=sha256")
        result = self.apply(self.existing("Journal"))
        self.assertEqual(len(result["project"]["head_sha"]), 64)
        self.assertEqual(self.server.project_registry.list_public(), [result["project"]])

    def test_scopes_and_origin_required_and_no_raw_registration(self):
        for scope in SCOPES:
            token = self.pair([s for s in SCOPES if s != scope])
            self.post("browse", {"folder": ""}, 403, token)
            self.post("apply", {"ticket": "fake"}, 403, token)
        self.post("browse", {"folder": "Projects"}, 403, extra_headers={"Origin": "https://example.com"})
        self.post("apply", {"ticket": self.preview()["ticket"], "repo": "untrusted"}, 400)
        admin = self.pair(SCOPES + ["admin"])
        status, _ = _http_json(self.origin, "POST", "/api/v1/projects", token=admin,
                               payload={"repo": str(self.home), "project_id": "other"})
        self.assertEqual(status, 403)
        self.assertEqual(self.server.project_registry.list_public(), [])

    def test_no_traversal_and_no_symlink_selection(self):
        (self.root / "Alias").symlink_to(self.home)
        for folder in ("/", str(self.home), "Projects/../../home", "Projects/.git", "Projects//dir",
                       "Projects/Alias", "Projects/.", "Projects/.t3"):
            with self.subTest(folder=folder):
                status, result = _http_json(self.origin, "POST", "/api/v1/project-setup/browse",
                                            token=self.token, payload={"folder": folder})
                self.assertIn(status, (400, 409))
                self.assertNotIn(str(self.home), str(result))
        for name in ("", " ", "two/parts", "..", ".env", "-option", "a\\b", "a\x00b", "x" * 81):
            self.preview(name=name, expected=400)
        self.preview("Projects", "", "existing", expected=400)

    def test_revalidate_owner_folder_and_ticket(self):
        repo = self.root / "A"
        repo.mkdir()
        preview = self.existing("A")
        self.apply(preview, 409, token=self.pair())
        repo.rename(self.root / "Old")
        repo.mkdir()
        self.apply(preview, 409)
        self.assertFalse((repo / ".git").exists())
        next_preview = self.existing("A")
        self.server.project_setup._tickets[next_preview["ticket"]].expires = 0
        self.apply(next_preview, 409)
        self.assertEqual(self.server.project_registry.list_public(), [])

    def test_collision_and_concurrent_apply(self):
        preview = self.preview()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = list(pool.map(self.apply, [preview, preview]))
        self.assertEqual(a, b)
        self.assertEqual(self.preview(expected=409)["error"], "folder_exists")
        self.assertEqual(self.preview(name="Faktury!", expected=409)["error"], "project_conflict")
        self.assertEqual(len(self.server.project_registry.list_public()), 1)

    def test_default_root_created_only_on_confirmation(self):
        with patch.dict(os.environ, HOME=str(self.home / "new-home")):
            os.environ.pop("NESTRA_MOBILE_PROJECT_ROOTS", None)
            Path.home().mkdir()
            self.server.project_setup = ui.setup.ProjectSetup(self.server.project_registry)
            preview = self.preview()
            self.assertFalse((Path.home() / "Projects").exists())
            self.apply(preview)
            self.assertTrue((Path.home() / "Projects/Faktury/.git/HEAD").exists())

    def test_no_git_no_partial_project(self):
        preview = self.preview()
        with patch.object(ui.setup, "_git", side_effect=ui.setup.SetupError("git_unavailable", 503)):
            self.apply(preview, 503)
        self.assertFalse((self.root / "Faktury").exists())
        self.assertFalse(self.server.project_registry.list_public())

    def test_mobile_roots_are_independent_of_local_discovery(self):
        with patch.dict(os.environ, NESTRA_PROJECT_ROOTS=str(self.home), NESTRA_MOBILE_PROJECT_ROOTS=""):
            self.server.project_setup = ui.setup.ProjectSetup(self.server.project_registry)
        self.assertEqual(self.post("browse", {"folder": ""})["folders"], [])
        self.preview(expected=400)

    def test_access_change_while_waiting_for_confirmation(self):
        preview = self.preview()
        with patch.object(self.server.device_store, "check_principal_access",
                          side_effect=[(True, "ok"), (False, "permissions_changed")]):
            self.apply(preview, 403)
        self.assertFalse((self.root / "Faktury").exists())
        self.assertFalse(self.server.project_registry.list_public())

    def test_head_change_and_parent_swap_invalidate_preview(self):
        repo = self.root / "Team"
        _init_repo(repo)
        preview = self.existing("Team")
        git(repo, "-c", "user.name=Test", "-c", "user.email=t@example.org",
            "commit", "-q", "--allow-empty", "-m", "New base")
        self.apply(preview, 409)
        parent = self.root / "Group"
        parent.mkdir()
        preview = self.preview("Projects/Group")
        parent.rename(self.root / "Old")
        parent.symlink_to(self.home)
        self.apply(preview, 409)
        self.assertFalse((self.home / "Faktury").exists())
        self.assertFalse(self.server.project_registry.list_public())

    def test_project_request_variants(self):
        for text in ("Dodaj folder jako projekt", "Dodaj istniejący projekt", "Add folder as a project",
                     "Add folder /Users/local/Pictures", "Dodaj folder Projects/../Pictures"):
            self.assertEqual(ui.setup.parse_request(text), dict(folder="", mode="existing", name=""))
        for text in ("Załóż projekt w folderze ~/Projects o nazwie Faktury",
                     "Zaloz projekt pod nazwa Faktury", "Zaloz projekt w folderze Projects pod nazwa Faktury",
                     "Create a project in Projects/ named Faktury"):
            self.assertEqual(ui.setup.parse_request(text), dict(folder="Projects", mode="create", name="Faktury"))
        for text in ("Załóż projekt w folderze", "Create a project in folder"):
            self.assertEqual(ui.setup.parse_request(text), dict(folder="", mode="create", name=""))
        for text in ("Zarejestruj folder Projects/Moon", "Podlacz folder Projects/Moon"):
            self.assertEqual(nc._detect_thread_language(text, "en"), "pl")
        for text in ("Create a project plan for a new app", "Start a project review",
                     "Make a project roadmap", "Add project notes"):
            self.assertIsNone(ui.setup.parse_request(text))
        for text in ("Utwórz projekt z folderu Projects/Moon", "Create a project from existing folder Projects/Moon",
                     "Add folder Projects/Moon as a project", "Dodaj folder Projects/Moon jako projekt"):
            self.assertEqual(ui.setup.parse_request(text), dict(folder="Projects/Moon", mode="existing", name=""))
        self.assertEqual(ui.setup.parse_request("Utwórz projekt w folderze Projects"),
                         dict(folder="Projects", mode="create", name=""))

    def test_only_direct_owner_request_can_offer_setup(self):
        tid = self.thread()
        for message in ("Nie twórz projektu", "How do I create a project?", "Tell me about imports"):
            self.assertNotIn("project_setup", self.turn(tid, message))
        self.assertEqual(self.turn(tid, "Create a new project named Reports in Projects")["project_setup"],
                         dict(mode="create", folder="Projects", name="Reports"))
        limited = self.pair(["read", "chat"])
        self.assertNotIn("project_setup", self.turn(self.thread(token=limited), "Utwórz projekt Test", limited))
        self.assertEqual(list(self.root.iterdir()), [])
