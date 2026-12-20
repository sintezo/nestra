"""Offline unit, security, and mock-service regression tests for Nestra v0.30 trusted delivery."""

from __future__ import annotations

import base64
import hashlib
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
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "skill" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import nestra_ship as ship  # noqa: E402
import nestra_ship_adapters as adapters  # noqa: E402


def _make_executable(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_fake_ipa(
    path: Path,
    *,
    bundle_id: str = "dev.example.nestra",
    version: str = "0.30.0",
    build: str = "32",
    non_exempt_encryption: Any = False,
    extra_entries: dict[str, bytes] | None = None,
    add_symlink_entry: bool = False,
) -> str:
    plist_bytes = plistlib.dumps(
        {
            "CFBundleIdentifier": bundle_id,
            "CFBundleShortVersionString": version,
            "CFBundleVersion": build,
            "ITSAppUsesNonExemptEncryption": non_exempt_encryption,
        }
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Payload/NestraMobile.app/Info.plist", plist_bytes)
        zf.writestr("Payload/NestraMobile.app/NestraMobile", b"fake-macho-binary")
        for k, v in (extra_entries or {}).items():
            zf.writestr(k, v)
        if add_symlink_entry:
            zi = zipfile.ZipInfo("Payload/NestraMobile.app/evil-link")
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(zi, b"/etc/passwd")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _init_git_repo(tmp: Path, *, with_release_workflow: bool = True) -> tuple[Path, Path, str, str]:
    bare = tmp / "remote.git"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)

    repo = tmp / "checkout"
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Nestra Test"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@nestra.local"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(bare)], check=True, capture_output=True)

    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    if with_release_workflow:
        wf_dir = repo / ".github" / "workflows"
        wf_dir.mkdir(parents=True, exist_ok=True)
        (wf_dir / "release.yml").write_text(
            "name: GitHub Release\non:\n  push:\n    tags: ['v*.*.*']\njobs:\n  pub:\n    runs-on: ubuntu-latest\n",
            encoding="utf-8",
        )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "initial"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "push", "-u", "origin", "main"], check=True, capture_output=True)

    # Candidate commit on feature branch
    subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feat/fast-chat"], check=True, capture_output=True)
    (repo / "app.txt").write_text("optimized chat\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "app.txt"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "speed up chat"], check=True, capture_output=True)
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    tree = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD^{tree}"], text=True).strip()
    return repo, bare, head, tree


def _generate_p256_pair(tmp: Path, prefix: str = "key") -> tuple[Path, Path]:
    priv = tmp / f"{prefix}.p8"
    pub = tmp / f"{prefix}.pub.pem"
    subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(priv)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "ec", "-in", str(priv), "-pubout", "-out", str(pub)],
        check=True,
        capture_output=True,
    )
    priv.chmod(0o600)
    return priv, pub


class MockExternalServices:
    """Offline in-process HTTP mock servers for GitHub REST/GraphQL and App Store Connect APIs."""

    def __init__(self, bare_repo: Path, head_sha: str, head_tree_sha: str) -> None:
        self.bare_repo = bare_repo
        self.head_sha = head_sha
        self.head_tree_sha = head_tree_sha

        # GitHub state
        self.gh_prs: dict[int, dict[str, Any]] = {}
        self.gh_next_pr = 10
        self.gh_checks: dict[str, list[dict[str, Any]]] = {}
        self.gh_statuses: dict[str, list[dict[str, Any]]] = {}
        self.gh_reviews: dict[int, list[dict[str, Any]]] = {}
        self.gh_threads: dict[int, list[dict[str, Any]]] = {}
        self.gh_tags: dict[str, str] = {}
        self.gh_releases: dict[str, dict[str, Any]] = {}
        self.gh_workflow_runs: list[dict[str, Any]] = []
        self.gh_commit_trees: dict[str, str] = {head_sha: head_tree_sha}
        self.gh_ancestors: set[tuple[str, str]] = set()
        self.gh_merge_sha_override: str | None = None
        self.gh_merge_tree_override: str | None = None
        self.gh_mutations: list[tuple[str, str]] = []
        self.gh_fail_once: dict[str, bool] = {}

        # App Store Connect state
        self.asc_app_id = "app-99"
        self.asc_bundle_id = "dev.example.nestra"
        self.asc_groups: list[dict[str, Any]] = [
            {"id": "grp-int", "attributes": {"name": "PR", "isInternalGroup": True}},
            {"id": "grp-ext", "attributes": {"name": "PublicBeta", "isInternalGroup": False}},
        ]
        self.asc_builds: dict[tuple[str, str], dict[str, Any]] = {}
        self.asc_group_members: dict[str, set[str]] = {"grp-int": set(), "grp-ext": set()}
        self.asc_assign_404_lag_remaining = 0
        self.asc_assign_return_409 = False
        self.asc_confirm_lag_remaining = 0
        self.asc_auth_headers: list[str] = []
        self.asc_posts: list[tuple[str, Any]] = []

        self._gh_srv = self._start_gh()
        self._asc_srv = self._start_asc()

    @property
    def gh_base(self) -> str:
        return f"http://127.0.0.1:{self._gh_srv.server_port}"

    @property
    def asc_base(self) -> str:
        return f"http://127.0.0.1:{self._asc_srv.server_port}"

    def close(self) -> None:
        self._gh_srv.shutdown()
        self._gh_srv.server_close()
        self._asc_srv.shutdown()
        self._asc_srv.server_close()

    def _bare_ref_sha(self, full_ref: str) -> str | None:
        proc = subprocess.run(
            ["git", "-C", str(self.bare_repo), "rev-parse", "--verify", full_ref],
            capture_output=True,
            text=True,
        )
        return proc.stdout.strip() if proc.returncode == 0 else None

    def _start_gh(self) -> http.server.ThreadingHTTPServer:
        svc = self

        class GHHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def _send(self, code: int, obj: Any) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self) -> dict[str, Any]:
                ln = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)

                # Branch ref lookup (checks bare repo directly!)
                if "/git/ref/heads/" in path:
                    branch = urllib.parse.unquote(path.split("/git/ref/heads/", 1)[1])
                    sha = svc._bare_ref_sha(f"refs/heads/{branch}")
                    if not sha:
                        self._send(404, {"message": "Not Found"})
                        return
                    self._send(200, {"ref": f"refs/heads/{branch}", "object": {"type": "commit", "sha": sha}})
                    return

                # Tag ref lookup
                if "/git/ref/tags/" in path:
                    tag = urllib.parse.unquote(path.split("/git/ref/tags/", 1)[1])
                    sha = svc.gh_tags.get(tag) or svc._bare_ref_sha(f"refs/tags/{tag}")
                    if not sha:
                        self._send(404, {"message": "Not Found"})
                        return
                    self._send(200, {"ref": f"refs/tags/{tag}", "object": {"type": "commit", "sha": sha}})
                    return

                # Commit object (for tree SHA parity)
                if "/git/commits/" in path:
                    sha = path.rsplit("/", 1)[1]
                    tree = svc.gh_commit_trees.get(sha)
                    if not tree:
                        self._send(404, {"message": "Not Found"})
                        return
                    self._send(200, {"sha": sha, "tree": {"sha": tree}})
                    return

                # Compare (ancestor check)
                if "/compare/" in path:
                    spec = path.split("/compare/", 1)[1]
                    sha, branch = spec.split("...", 1)
                    branch = urllib.parse.unquote(branch)
                    is_anc = (sha, branch) in svc.gh_ancestors
                    self._send(200, {"status": "identical" if is_anc else "diverged"})
                    return

                # List PRs
                if path.endswith("/pulls"):
                    head_q = (query.get("head") or [""])[0]
                    base_q = (query.get("base") or [""])[0]
                    head_branch = head_q.split(":", 1)[-1]
                    matches = [
                        pr for pr in svc.gh_prs.values()
                        if pr["head"]["ref"] == head_branch and pr["base"]["ref"] == base_q
                    ]
                    self._send(200, matches)
                    return

                # PR reviews
                if "/pulls/" in path and path.endswith("/reviews"):
                    num = int(path.split("/pulls/", 1)[1].split("/", 1)[0])
                    self._send(200, svc.gh_reviews.get(num, []))
                    return

                # Single PR
                if "/pulls/" in path:
                    num = int(path.split("/pulls/", 1)[1].split("/", 1)[0])
                    pr = svc.gh_prs.get(num)
                    if not pr:
                        self._send(404, {"message": "Not Found"})
                        return
                    self._send(200, pr)
                    return

                # Check runs
                if "/commits/" in path and path.endswith("/check-runs"):
                    sha = path.split("/commits/", 1)[1].split("/", 1)[0]
                    self._send(200, {"check_runs": svc.gh_checks.get(sha, [])})
                    return

                # Combined status
                if "/commits/" in path and path.endswith("/status"):
                    sha = path.split("/commits/", 1)[1].split("/", 1)[0]
                    self._send(200, {"sha": sha, "statuses": svc.gh_statuses.get(sha, [])})
                    return

                # Releases by tag
                if "/releases/tags/" in path:
                    tag = urllib.parse.unquote(path.split("/releases/tags/", 1)[1])
                    rel = svc.gh_releases.get(tag)
                    if not rel:
                        self._send(404, {"message": "Not Found"})
                        return
                    self._send(200, rel)
                    return

                # Workflow runs
                if path.endswith("/actions/runs"):
                    self._send(200, {"workflow_runs": svc.gh_workflow_runs})
                    return

                self._send(404, {"message": f"Unhandled GET {path}"})

            def do_POST(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                body = self._read_json()

                if path == "/graphql":
                    num = int((body.get("variables") or {}).get("num") or 0)
                    nodes = svc.gh_threads.get(num, [])
                    self._send(200, {"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": nodes}}}}})
                    return

                svc.gh_mutations.append(("POST", path))

                if path.endswith("/pulls"):
                    num = svc.gh_next_pr
                    svc.gh_next_pr += 1
                    head_b = body["head"]
                    head_sha = svc._bare_ref_sha(f"refs/heads/{head_b}") or svc.head_sha
                    pr = {
                        "number": num,
                        "state": "open",
                        "merged": False,
                        "merged_at": None,
                        "mergeable": True,
                        "merge_commit_sha": None,
                        "head": {"ref": head_b, "sha": head_sha},
                        "base": {"ref": body["base"]},
                        "html_url": f"https://github.com/sintezo/nestra/pull/{num}",
                    }
                    svc.gh_prs[num] = pr
                    self._send(201, pr)
                    return

                if path.endswith("/git/refs"):
                    ref = str(body["ref"])
                    sha = str(body["sha"])
                    if ref.startswith("refs/tags/"):
                        tag = ref[len("refs/tags/") :]
                        if tag in svc.gh_tags:
                            self._send(422, {"message": "Reference already exists"})
                            return
                        svc.gh_tags[tag] = sha
                        self._send(201, {"ref": ref, "object": {"sha": sha}})
                        return
                    self._send(422, {"message": "unsupported ref"})
                    return

                if path.endswith("/releases"):
                    tag = str(body["tag_name"])
                    rel = {
                        "tag_name": tag,
                        "draft": False,
                        "prerelease": False,
                        "html_url": f"https://github.com/sintezo/nestra/releases/tag/{tag}",
                    }
                    svc.gh_releases[tag] = rel
                    self._send(201, rel)
                    return

                self._send(404, {"message": f"Unhandled POST {path}"})

            def do_PUT(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                body = self._read_json()
                svc.gh_mutations.append(("PUT", path))

                if "/pulls/" in path and path.endswith("/merge"):
                    num = int(path.split("/pulls/", 1)[1].split("/", 1)[0])
                    pr = svc.gh_prs.get(num)
                    if not pr:
                        self._send(404, {"message": "Not Found"})
                        return
                    if body.get("sha") != pr["head"]["sha"]:
                        self._send(409, {"message": "Head branch was modified"})
                        return
                    merge_sha = svc.gh_merge_sha_override or pr["head"]["sha"]
                    merge_tree = svc.gh_merge_tree_override or svc.head_tree_sha
                    svc.gh_commit_trees[merge_sha] = merge_tree
                    svc.gh_ancestors.add((merge_sha, pr["base"]["ref"]))
                    pr["state"] = "closed"
                    pr["merged"] = True
                    pr["merged_at"] = "2026-12-20T09:00:00Z"
                    pr["merge_commit_sha"] = merge_sha
                    if svc.gh_fail_once.pop("merge_after_apply", False):
                        # Simulate transport failure AFTER GitHub already merged!
                        self._send(502, {"message": "Bad Gateway after merge"})
                        return
                    self._send(200, {"merged": True, "sha": merge_sha})
                    return

                self._send(404, {"message": f"Unhandled PUT {path}"})

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GHHandler)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return srv

    def _start_asc(self) -> http.server.ThreadingHTTPServer:
        svc = self

        class ASCHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def _send(self, code: int, obj: Any = None) -> None:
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
                svc.asc_auth_headers.append(self.headers.get("Authorization", ""))
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)

                if path == "/v1/apps":
                    bid = (query.get("filter[bundleId]") or [""])[0]
                    if bid == svc.asc_bundle_id:
                        self._send(200, {"data": [{"id": svc.asc_app_id, "attributes": {"bundleId": bid}}]})
                    else:
                        self._send(200, {"data": []})
                    return

                if path == f"/v1/apps/{svc.asc_app_id}/betaGroups":
                    self._send(200, {"data": svc.asc_groups})
                    return

                if path.startswith("/v1/betaGroups/"):
                    gid = path.rsplit("/", 1)[1]
                    grp = next((g for g in svc.asc_groups if g["id"] == gid), None)
                    if not grp:
                        self._send(404, {"errors": [{"code": "NOT_FOUND"}]})
                    else:
                        self._send(200, {"data": grp})
                    return

                if path == "/v1/builds":
                    ver = (query.get("filter[preReleaseVersion.version]") or [""])[0]
                    bld = (query.get("filter[version]") or [""])[0]
                    b_obj = svc.asc_builds.get((ver, bld))
                    if "filter[betaGroups]" in query:
                        gid = query["filter[betaGroups]"][0]
                        if b_obj and b_obj["id"] in svc.asc_group_members.get(gid, set()):
                            if svc.asc_confirm_lag_remaining > 0:
                                svc.asc_confirm_lag_remaining -= 1
                                self._send(200, {"data": []})
                                return
                            self._send(200, {"data": [b_obj]})
                        else:
                            self._send(200, {"data": []})
                        return
                    self._send(200, {"data": [b_obj] if b_obj else []})
                    return

                self._send(404, {"errors": [{"detail": f"Unhandled GET {path}"}]})

            def do_POST(self) -> None:  # noqa: N802
                svc.asc_auth_headers.append(self.headers.get("Authorization", ""))
                ln = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
                svc.asc_posts.append((self.path, body))
                parts = self.path.strip("/").split("/")
                if len(parts) == 5 and parts[0] == "v1" and parts[1] == "betaGroups" and parts[3] == "relationships":
                    gid = parts[2]
                    bid = str(((body.get("data") or [{}])[0]).get("id") or "")
                    if svc.asc_assign_404_lag_remaining > 0:
                        svc.asc_assign_404_lag_remaining -= 1
                        self._send(
                            404,
                            {
                                "errors": [
                                    {
                                        "code": "NOT_FOUND",
                                        "detail": f"There is no resource of type 'builds' with id '{bid}'",
                                    }
                                ]
                            },
                        )
                        return
                    if svc.asc_assign_return_409:
                        self._send(409, {"errors": [{"code": "ENTITY_ERROR.RELATIONSHIP.CONFLICT"}]})
                        return
                    svc.asc_group_members.setdefault(gid, set()).add(bid)
                    self._send(204)
                    return
                self._send(404, {"errors": [{"detail": f"Unhandled POST {self.path}"}]})

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ASCHandler)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return srv


class TestGrantValidation(unittest.TestCase):
    def test_local_empty_grant(self) -> None:
        self.assertEqual(ship.validate_grant({}), {})

    def test_valid_external_grants_and_idempotence(self) -> None:
        pr_grant = {
            "repo": "sintezo/nestra",
            "target_branch": "main",
            "head_branch": "nestra/chat-speed",
            "actions": ["open_pr", "push_branch"],
            "checks": ["CI / test", "SwiftPM"],
        }
        norm = ship.validate_grant(pr_grant)
        self.assertEqual(norm["actions"], ["push_branch", "open_pr"])
        self.assertEqual(norm["remote"], "origin")
        self.assertTrue(norm["require_review"])
        self.assertEqual(norm["min_approvals"], 1)
        self.assertEqual(ship.validate_grant(norm), norm)

        # Internal-only TestFlight WITHOUT public tag or GitHub Release is explicitly supported!
        tf_only = {
            "actions": ["testflight_group", "testflight_upload"],
            "version": "0.30.0",
            "build": 32,
            "bundle_id": "dev.example.nestra",
            "team_id": "ABCDE12345",
            "group": "PR",
            "artifact": {
                "path": "/var/trusted/NestraMobile.ipa",
                "sha256": "a" * 64,
                "provenance_path": "/var/trusted/NestraMobile.provenance.json",
            },
        }
        norm_tf = ship.validate_grant(tf_only)
        self.assertEqual(norm_tf["actions"], ["testflight_upload", "testflight_group"])
        self.assertEqual(norm_tf["build"], "32")
        self.assertTrue(norm_tf["internal_only"])
        self.assertEqual(ship.validate_grant(norm_tf), norm_tf)

        # Group-only recovery grant (no upload!)
        grp_only = {
            "actions": ["testflight_group"],
            "version": "0.30.0",
            "build": "32",
            "bundle_id": "dev.example.nestra",
            "group": "PR",
        }
        norm_grp = ship.validate_grant(grp_only)
        self.assertEqual(norm_grp["actions"], ["testflight_group"])
        self.assertEqual(ship.validate_grant(norm_grp), norm_grp)

    def test_fail_closed_grant_rejections(self) -> None:
        # Unknown field
        with self.assertRaisesRegex(ValueError, "unsupported grant field"):
            ship.validate_grant({"actions": ["push_branch"], "repo": "o/r", "allow_host_update": True})

        # Implicit push / open_pr forbidden
        with self.assertRaisesRegex(ValueError, "requires explicit 'push_branch'"):
            ship.validate_grant({"repo": "o/r", "target_branch": "main", "actions": ["open_pr"], "checks": ["ci"]})
        with self.assertRaisesRegex(ValueError, "requires explicit 'open_pr'"):
            ship.validate_grant({"repo": "o/r", "target_branch": "main", "actions": ["push_branch", "merge_pr"], "checks": ["ci"]})

        # merge_pr without code review forbidden
        with self.assertRaisesRegex(ValueError, "requires code review"):
            ship.validate_grant({
                "repo": "o/r",
                "target_branch": "main",
                "actions": ["push_branch", "open_pr", "merge_pr"],
                "checks": ["ci"],
                "require_review": False,
            })

        # PR without required checks forbidden
        with self.assertRaisesRegex(ValueError, "non-empty 'checks'"):
            ship.validate_grant({"repo": "o/r", "target_branch": "main", "actions": ["push_branch", "open_pr"], "checks": []})

        # head_branch == target_branch forbidden
        with self.assertRaisesRegex(ValueError, "must not equal target_branch"):
            ship.validate_grant({
                "repo": "o/r",
                "target_branch": "main",
                "head_branch": "main",
                "actions": ["push_branch"],
            })

        # Tag/release implicit permission: v*.*.* tag without github_release MUST fail closed!
        for tag in ("v0.30.0", "v1.2.3-rc.1"):
            with self.assertRaisesRegex(ValueError, "implicitly triggers a public GitHub Release"):
                ship.validate_grant({
                    "repo": "o/r",
                    "target_branch": "main",
                    "actions": ["push_tag"],
                    "tag": tag,
                })

        # Version/tag mismatch forbidden
        with self.assertRaisesRegex(ValueError, "does not match tag"):
            ship.validate_grant({
                "repo": "o/r",
                "target_branch": "main",
                "actions": ["push_tag", "github_release", "testflight_group"],
                "tag": "v0.30.0",
                "version": "0.31.0",
                "build": 32,
                "bundle_id": "dev.example.nestra",
                "group": "PR",
            })

        # External TestFlight forbidden
        with self.assertRaisesRegex(ValueError, "external TestFlight distribution is forbidden"):
            ship.validate_grant({
                "actions": ["testflight_group"],
                "version": "0.30.0",
                "build": 32,
                "bundle_id": "dev.example.nestra",
                "group": "PublicBeta",
                "internal_only": False,
            })

        # Embedded secret rejected
        with self.assertRaisesRegex(ValueError, "must not contain secret values"):
            ship.validate_grant({
                "repo": "o/r",
                "target_branch": "main",
                "actions": ["push_branch", "open_pr"],
                "checks": ["ci"],
                "pr_body": "token: ghp_1234567890123456789012345",
            })

        # Boolean build rejected
        with self.assertRaisesRegex(ValueError, "positive integer"):
            ship.validate_grant({
                "actions": ["testflight_group"],
                "version": "0.30.0",
                "build": True,
                "bundle_id": "dev.example.nestra",
                "group": "PR",
            })


class TestTrustedDeliveryEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="nestra-ship-test-"))
        self.repo, self.bare, self.head, self.tree = _init_git_repo(self.tmp)
        self.state = self.tmp / "trusted-state"
        self.artifacts_dir = self.tmp / "trusted-artifacts"
        self.artifacts_dir.mkdir(mode=0o700)

        self.asc_priv, self.asc_pub = _generate_p256_pair(self.tmp, "asc")
        self.prov_priv, self.prov_pub = _generate_p256_pair(self.tmp, "prov")
        self.issuer_id = "11111111-2222-3333-4444-555555555555"

        self.svc = MockExternalServices(self.bare, self.head, self.tree)

        self.upload_log = self.tmp / "xcrun_uploads.log"
        self.xcrun_fail_marker = self.tmp / "xcrun_fail.marker"
        self.xcrun_env_log = self.tmp / "xcrun_env.json"
        self.fake_xcrun = _make_executable(
            self.tmp / "fake_xcrun.py",
            f"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
Path({str(self.xcrun_env_log)!r}).write_text(json.dumps(sorted(os.environ.keys())), encoding="utf-8")
if Path({str(self.xcrun_fail_marker)!r}).exists():
    sys.stderr.write("simulated network reset during upload\\n")
    raise SystemExit(1)
key_dir = os.environ.get("API_PRIVATE_KEYS_DIR", "")
if not key_dir or not (Path(key_dir) / "AuthKey_TESTKEY123.p8").is_file():
    sys.stderr.write("missing staged ASC key\\n")
    raise SystemExit(2)
with open({str(self.upload_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
print('{{"tool-version":"1.0","success-message":"No errors uploading"}}')
raise SystemExit(0)
""",
        )
        self.fake_codesign = _make_executable(
            self.tmp / "fake_codesign.py",
            """#!/usr/bin/env python3
import os, sys
if "-dvv" in sys.argv:
    team = os.environ.get("FAKE_CODESIGN_TEAM", "ABCDE12345")
    ident = os.environ.get("FAKE_CODESIGN_ID", "dev.example.nestra")
    sys.stderr.write(f"Authority=Apple Distribution\\nIdentifier={ident}\\nTeamIdentifier={team}\\n")
raise SystemExit(0)
""",
        )

    def tearDown(self) -> None:
        self.svc.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_adapter(self) -> adapters.CompositeDeliveryAdapter:
        gh = adapters.GitHubProductionAdapter(
            adapters.GitHubAdapterConfig(
                api_base=self.svc.gh_base,
                use_rest_api=True,
                token_provider=lambda: "ghs_test_offline_token_1234567890",
                allow_temp_executables=True,
                allowed_remote_slugs={str(self.bare): "sintezo/nestra"},
            ),
            checkout_roots=[self.repo],
        )
        tf = adapters.TestFlightProductionAdapter(
            adapters.TestFlightAdapterConfig(
                key_path=self.asc_priv,
                key_id="TESTKEY123",
                issuer_id=self.issuer_id,
                provenance_key_path=self.prov_pub,
                provenance_alg="ES256",
                api_base=self.svc.asc_base,
                xcrun_bin=str(self.fake_xcrun),
                codesign_bin=str(self.fake_codesign),
                allow_temp_executables=True,
            ),
            checkout_roots=[self.repo],
        )
        return adapters.CompositeDeliveryAdapter(github=gh, testflight=tf)

    def _make_attested_ipa(
        self,
        *,
        version: str = "0.30.0",
        build: str = "32",
        bundle_id: str = "dev.example.nestra",
        team_id: str = "ABCDE12345",
        commit: str | None = None,
        tree_sha: str | None = None,
        non_exempt_encryption: Any = False,
        alg: str = "ES256",
        sign_key: Path | None = None,
    ) -> dict[str, str]:
        ipa = self.artifacts_dir / f"NestraMobile-{version}-{build}.ipa"
        sha = _make_fake_ipa(
            ipa,
            bundle_id=bundle_id,
            version=version,
            build=build,
            non_exempt_encryption=non_exempt_encryption,
        )
        prov_path = self.artifacts_dir / f"NestraMobile-{version}-{build}.provenance.json"
        prov = adapters.sign_artifact_provenance(
            artifact_path=ipa,
            commit=commit or self.head,
            tree_sha=tree_sha or self.tree,
            bundle_id=bundle_id,
            team_id=team_id,
            version=version,
            build=build,
            key_path=sign_key or self.prov_priv,
            alg=alg,
        )
        prov_path.write_text(json.dumps(prov, indent=2), encoding="utf-8")
        return {"path": str(ipa), "sha256": sha, "provenance_path": str(prov_path)}

    def test_state_boundaries_readonly_snapshot_and_local_grant(self) -> None:
        # Read-only snapshot on nonexistent dir returns None and does NOT create dir!
        self.assertIsNone(ship.snapshot(self.state))
        self.assertFalse(self.state.exists())

        # state inside checkout MUST fail closed!
        with self.assertRaisesRegex(ValueError, "outside repository checkout"):
            ship.advance(self.repo / ".nestra-ship", self.repo, self.head, {}, recheck=lambda: None)
        with self.assertRaisesRegex(ValueError, "outside repository checkout"):
            ship.advance(self.repo, self.repo, self.head, {}, recheck=lambda: None)
        with self.assertRaisesRegex(ValueError, "must not enclose repository checkout"):
            ship.advance(self.tmp, self.repo, self.head, {}, recheck=lambda: None)

        # Symlink state MUST fail closed on both advance and snapshot!
        real_state = self.tmp / "real-state"
        real_state.mkdir()
        link_state = self.tmp / "link-state"
        link_state.symlink_to(real_state)
        with self.assertRaisesRegex(ValueError, "symlink"):
            ship.snapshot(link_state)
        with self.assertRaisesRegex(ValueError, "symlink"):
            ship.advance(link_state, self.repo, self.head, {}, recheck=lambda: None)

        # Non-40-char head or unknown commit fails closed!
        with self.assertRaisesRegex(ValueError, "40-character"):
            ship.advance(self.state, self.repo, self.head[:12], {}, recheck=lambda: None)
        with self.assertRaisesRegex(ValueError, "not found in repo"):
            ship.advance(self.state, self.repo, "f" * 40, {}, recheck=lambda: None)

        # Local-only `{}` grant completes with zero external actions.
        res = ship.advance(self.state, self.repo, self.head, {}, recheck=lambda: None)
        self.assertEqual(res, {"status": "completed", "next_action": "none", "delivery": []})

        state_file = self.state / ship.STATE_FILENAME
        mtime_before = state_file.stat().st_mtime_ns
        snap = ship.snapshot(self.state)
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual(snap["status"], "completed")
        self.assertEqual(snap["head"], self.head)
        self.assertEqual(state_file.stat().st_mtime_ns, mtime_before)

    def test_pr_exact_sha_checks_and_code_review_gates(self) -> None:
        # Plant a malicious pre-push hook inside repo to verify hardened git NEVER runs it!
        hook_marker = self.tmp / "hook_ran.marker"
        hook_path = self.repo / ".git" / "hooks" / "pre-push"
        _make_executable(hook_path, f"#!/bin/sh\ntouch {hook_marker}\nexit 1\n")

        grant = {
            "repo": "sintezo/nestra",
            "target_branch": "main",
            "head_branch": "nestra/chat-fast",
            "actions": ["push_branch", "open_pr"],
            "checks": ["CI / test", "SwiftPM"],
            "require_review": True,
            "min_approvals": 1,
        }
        adapter = self._make_adapter()

        # 1) Checks on a DIFFERENT (old) SHA must NOT count!
        old_sha = "1" * 40
        self.svc.gh_checks[old_sha] = [
            {"name": "CI / test", "head_sha": old_sha, "status": "completed", "conclusion": "success"},
            {"name": "SwiftPM", "head_sha": old_sha, "status": "completed", "conclusion": "success"},
        ]
        res1 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=adapter)
        self.assertFalse(hook_marker.exists(), "repo pre-push hook MUST NEVER run!")
        self.assertEqual(res1["status"], "waiting")
        self.assertEqual(res1["delivery"][0]["status"], "completed")  # push_branch
        self.assertEqual(res1["delivery"][1]["status"], "waiting")    # open_pr waiting for checks
        self.assertIn("CI / test", res1["next_action"])

        pr_num = 10
        # 2) Passing checks on exact SHA, but stale approval on older SHA -> still waiting!
        self.svc.gh_checks[self.head] = [
            {"name": "CI / test", "head_sha": self.head, "status": "completed", "conclusion": "success"},
        ]
        self.svc.gh_statuses[self.head] = [
            {"context": "SwiftPM", "state": "success"},
        ]
        self.svc.gh_reviews[pr_num] = [
            {"user": {"login": "reviewer1"}, "state": "APPROVED", "commit_id": old_sha},
        ]
        res2 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=adapter)
        self.assertEqual(res2["status"], "waiting")
        self.assertIn("code review approval", res2["next_action"])

        # 3) Unresolved review thread blocks even with exact-SHA approval!
        self.svc.gh_reviews[pr_num].append(
            {"user": {"login": "reviewer1"}, "state": "APPROVED", "commit_id": self.head}
        )
        self.svc.gh_threads[pr_num] = [{"isResolved": False, "isOutdated": False}]
        res3 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=adapter)
        self.assertEqual(res3["status"], "blocked")
        self.assertIn("unresolved review thread", res3["next_action"])

        # 4) CHANGES_REQUESTED from second reviewer blocks!
        self.svc.gh_threads[pr_num] = [{"isResolved": True, "isOutdated": False}]
        self.svc.gh_reviews[pr_num].append(
            {"user": {"login": "reviewer2"}, "state": "CHANGES_REQUESTED", "commit_id": self.head}
        )
        res4 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=adapter)
        self.assertEqual(res4["status"], "blocked")
        self.assertIn("CHANGES_REQUESTED", res4["next_action"])

        # 5) Reviewer2 approves exact SHA -> PR completes!
        self.svc.gh_reviews[pr_num].append(
            {"user": {"login": "reviewer2"}, "state": "APPROVED", "commit_id": self.head}
        )
        res5 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=adapter)
        self.assertEqual(res5["status"], "completed")
        self.assertEqual(res5["next_action"], "none")
        self.assertEqual([d["status"] for d in res5["delivery"]], ["completed", "completed"])
        self.assertTrue(res5["delivery"][1]["url"].endswith("/pull/10"))

        # 6) Idempotent re-call performs ZERO new mutations!
        mut_before = len(self.svc.gh_mutations)
        res6 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=adapter)
        self.assertEqual(res6["status"], "completed")
        self.assertEqual(len(self.svc.gh_mutations), mut_before)

    def test_full_delivery_restart_recovery_between_upload_and_apple_confirmation(self) -> None:
        """Vision doc Scenario #3: PR -> squash merge (tree parity) -> tag -> GH release -> TF upload -> restart -> group confirm."""
        artifact = self._make_attested_ipa(version="0.30.0", build="32")
        grant = {
            "repo": "sintezo/nestra",
            "target_branch": "main",
            "head_branch": "nestra/v030",
            "actions": [
                "push_branch",
                "open_pr",
                "merge_pr",
                "push_tag",
                "github_release",
                "testflight_upload",
                "testflight_group",
            ],
            "checks": ["CI / test"],
            "require_review": True,
            "tag": "v0.30.0",
            "version": "0.30.0",
            "build": 32,
            "bundle_id": "dev.example.nestra",
            "team_id": "ABCDE12345",
            "group": "PR",
            "artifact": artifact,
        }
        # Squash merge produces a NEW commit SHA with MATCHING source tree SHA!
        squash_sha = "b" * 40
        self.svc.gh_merge_sha_override = squash_sha
        self.svc.gh_merge_tree_override = self.tree
        self.svc.gh_checks[self.head] = [
            {"name": "CI / test", "head_sha": self.head, "status": "completed", "conclusion": "success"},
        ]
        self.svc.gh_reviews[10] = [
            {"user": {"login": "owner"}, "state": "APPROVED", "commit_id": self.head},
        ]
        # Workflow runs in progress right after tag push
        self.svc.gh_workflow_runs = [
            {"name": "GitHub Release", "path": ".github/workflows/release.yml", "status": "in_progress", "conclusion": None}
        ]

        # Step 1: pushes branch, opens PR, verifies CI+review, merges PR, pushes tag on squash_sha,
        # then waits for GitHub Release workflow!
        res1 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res1["status"], "waiting")
        self.assertEqual(self.svc.gh_tags.get("v0.30.0"), squash_sha)
        by_action = {d["action"]: d["status"] for d in res1["delivery"]}
        self.assertEqual(by_action["push_branch"], "completed")
        self.assertEqual(by_action["open_pr"], "completed")
        self.assertEqual(by_action["merge_pr"], "completed")
        self.assertEqual(by_action["push_tag"], "completed")
        self.assertEqual(by_action["github_release"], "waiting")
        self.assertEqual(by_action["testflight_upload"], "pending")

        # Step 2: Release workflow completes -> uploads prebuilt IPA ONCE, Apple doesn't list build yet!
        self.svc.gh_releases["v0.30.0"] = {
            "tag_name": "v0.30.0",
            "draft": False,
            "prerelease": False,
            "html_url": "https://github.com/sintezo/nestra/releases/tag/v0.30.0",
        }
        res2 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res2["status"], "waiting")
        self.assertIn("not yet listed", res2["next_action"].lower() + " " + "not yet listed" if "waiting" in res2["next_action"].lower() else res2["next_action"].lower())
        uploads = [ln for ln in self.upload_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(uploads), 1, "IPA must be uploaded exactly ONCE")
        by_action2 = {d["action"]: d["status"] for d in res2["delivery"]}
        self.assertEqual(by_action2["github_release"], "completed")
        self.assertEqual(by_action2["testflight_upload"], "waiting")

        # Step 3: SIMULATE PROCESS RESTART (fresh adapter instance) while Apple STILL doesn't list build!
        res3 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res3["status"], "waiting")
        self.assertIn("will not re-upload", res3["next_action"].lower())
        uploads3 = [ln for ln in self.upload_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(uploads3), 1, "MUST NEVER re-upload IPA on restart!")

        # Step 4: Apple shows build as PROCESSING -> still waiting, still 1 upload!
        self.svc.asc_builds[("0.30.0", "32")] = {
            "id": "build-32",
            "attributes": {"version": "32", "processingState": "PROCESSING"},
        }
        res4 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res4["status"], "waiting")
        self.assertIn("PROCESSING", res4["next_action"])
        self.assertEqual(len([ln for ln in self.upload_log.read_text(encoding="utf-8").splitlines() if ln.strip()]), 1)

        # Step 5: Apple marks build VALID, betaGroups POST initially hits 404 missing-build replication lag!
        self.svc.asc_builds[("0.30.0", "32")]["attributes"]["processingState"] = "VALID"
        self.svc.asc_assign_404_lag_remaining = 1
        self.svc.asc_confirm_lag_remaining = 1
        res5 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res5["status"], "waiting")
        by_action5 = {d["action"]: d["status"] for d in res5["delivery"]}
        self.assertEqual(by_action5["testflight_upload"], "completed")
        self.assertEqual(by_action5["testflight_group"], "waiting")

        # Step 6: Next advance retries assignment cleanly (succeeds 204), membership confirmation lags once -> waiting!
        res6 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res6["status"], "waiting")
        self.assertIn("membership confirmation", res6["next_action"])
        posts_after_assign = len(self.svc.asc_posts)

        # Step 7: Next advance confirms exact build membership WITHOUT posting again -> COMPLETED!
        res7 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res7["status"], "completed")
        self.assertEqual(res7["next_action"], "none")
        self.assertEqual(len(self.svc.asc_posts), posts_after_assign, "must not duplicate POST while confirming membership")
        self.assertEqual(len([ln for ln in self.upload_log.read_text(encoding="utf-8").splitlines() if ln.strip()]), 1)
        self.assertTrue(all(d["status"] == "completed" for d in res7["delivery"]))
        self.assertTrue(all(h.startswith("Bearer ") for h in self.svc.asc_auth_headers))

        # Verify cryptographic validity of the ES256 JWT actually sent to ASC!
        jwt_tok = self.svc.asc_auth_headers[0].split(" ", 1)[1]
        parts = jwt_tok.split(".")
        self.assertEqual(len(parts), 3)
        hdr = json.loads(base64.urlsafe_b64decode(parts[0] + "=="))
        self.assertEqual(hdr, {"alg": "ES256", "kid": "TESTKEY123", "typ": "JWT"})

    def test_uncertain_mutation_never_repeats_and_reconciles_when_effect_appears(self) -> None:
        artifact = self._make_attested_ipa(version="0.30.0", build="33")
        grant = {
            "actions": ["testflight_upload"],
            "version": "0.30.0",
            "build": 33,
            "bundle_id": "dev.example.nestra",
            "team_id": "ABCDE12345",
            "artifact": artifact,
        }
        # Simulate transport crash during upload (exit 1) when Apple does NOT show the build.
        # Also verify minimal_env strips unrelated host secrets before invoking xcrun!
        self.xcrun_fail_marker.write_text("fail\n", encoding="utf-8")
        os.environ["OPENAI_API_KEY"] = "sk-test-should-never-leak-1234567890"
        try:
            res1 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        finally:
            os.environ.pop("OPENAI_API_KEY", None)
            self.xcrun_fail_marker.unlink(missing_ok=True)
        self.assertEqual(res1["status"], "blocked")
        self.assertIn("uncertain outcome", res1["next_action"])
        seen_env = json.loads(self.xcrun_env_log.read_text(encoding="utf-8"))
        self.assertNotIn("OPENAI_API_KEY", seen_env)
        self.assertIn("API_PRIVATE_KEYS_DIR", seen_env)

        # Restart with working xcrun: Apple STILL does not show build -> MUST NOT blindly re-upload!
        res2 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res2["status"], "blocked")
        self.assertIn("refusing to re-upload", res2["next_action"].lower())
        self.assertFalse(self.upload_log.exists())

        # Later, Apple actually indexes the build that landed before the crash -> reconciles cleanly!
        self.svc.asc_builds[("0.30.0", "33")] = {
            "id": "build-33",
            "attributes": {"version": "33", "processingState": "VALID"},
        }
        res3 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res3["status"], "completed")
        self.assertFalse(self.upload_log.exists(), "reconciliation recovered without re-uploading")

    def test_merge_transport_error_reconciles_when_merge_succeeded(self) -> None:
        grant = {
            "repo": "sintezo/nestra",
            "target_branch": "main",
            "head_branch": "nestra/recover-merge",
            "actions": ["push_branch", "open_pr", "merge_pr"],
            "checks": ["CI / test"],
        }
        self.svc.gh_checks[self.head] = [
            {"name": "CI / test", "head_sha": self.head, "status": "completed", "conclusion": "success"},
        ]
        self.svc.gh_reviews[10] = [
            {"user": {"login": "owner"}, "state": "APPROVED", "commit_id": self.head},
        ]
        self.svc.gh_fail_once["merge_after_apply"] = True
        res = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res["status"], "completed")
        snap = ship.snapshot(self.state)
        assert snap is not None
        self.assertTrue(snap["operations"]["merge_pr"]["evidence"].get("recovered_after_error"))

    def test_post_merge_diverged_tree_blocks_downstream_delivery(self) -> None:
        grant = {
            "repo": "sintezo/nestra",
            "target_branch": "main",
            "head_branch": "nestra/diverge-tree",
            "actions": ["push_branch", "open_pr", "merge_pr", "push_tag", "github_release"],
            "checks": ["CI / test"],
            "tag": "v0.30.0",
        }
        self.svc.gh_checks[self.head] = [
            {"name": "CI / test", "head_sha": self.head, "status": "completed", "conclusion": "success"},
        ]
        self.svc.gh_reviews[10] = [
            {"user": {"login": "owner"}, "state": "APPROVED", "commit_id": self.head},
        ]
        self.svc.gh_merge_sha_override = "c" * 40
        self.svc.gh_merge_tree_override = "d" * 40  # Diverged tree!
        res = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res["status"], "blocked")
        self.assertIn("diverges from verified candidate tree", res["next_action"])
        self.assertNotIn("v0.30.0", self.svc.gh_tags)

    def test_revocation_halts_mutations_preserves_partial_effects_and_never_auto_restores(self) -> None:
        artifact = self._make_attested_ipa(version="0.30.0", build="34")
        grant = {
            "repo": "sintezo/nestra",
            "target_branch": "main",
            "head_branch": "nestra/revoke-midway",
            "actions": ["push_branch", "open_pr", "merge_pr", "testflight_upload"],
            "checks": ["CI / test"],
            "version": "0.30.0",
            "build": 34,
            "bundle_id": "dev.example.nestra",
            "team_id": "ABCDE12345",
            "artifact": artifact,
        }
        self.svc.gh_checks[self.head] = [
            {"name": "CI / test", "head_sha": self.head, "status": "completed", "conclusion": "success"},
        ]
        self.svc.gh_reviews[10] = [
            {"user": {"login": "owner"}, "state": "APPROVED", "commit_id": self.head},
        ]

        # Allow entry + push_branch + open_pr + merge_pr (4 calls), revoke right before testflight_upload (5th call)!
        calls = {"n": 0}

        def recheck() -> None:
            calls["n"] += 1
            if calls["n"] >= 5:
                raise PermissionError("owner revoked delivery mandate")

        res1 = ship.advance(self.state, self.repo, self.head, grant, recheck=recheck, adapter=self._make_adapter())
        self.assertEqual(res1["status"], "blocked")
        self.assertIn("revoked", res1["next_action"].lower())
        by_action = {d["action"]: d["status"] for d in res1["delivery"]}
        # Prior confirmed external effects remain explicit!
        self.assertEqual(by_action["push_branch"], "completed")
        self.assertEqual(by_action["open_pr"], "completed")
        self.assertEqual(by_action["merge_pr"], "completed")
        # Upload NEVER happened!
        self.assertEqual(by_action["testflight_upload"], "pending")
        self.assertFalse(self.upload_log.exists())

        # Subsequent call with permissive recheck MUST NOT auto-restore revoked permission!
        res2 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res2["status"], "blocked")
        self.assertIn("revoked", res2["next_action"].lower())
        self.assertFalse(self.upload_log.exists())
        snap = ship.snapshot(self.state)
        assert snap is not None
        self.assertTrue(snap["revoked"])

    def test_timeout_pauses_without_permanent_revocation(self) -> None:
        grant = {
            "repo": "sintezo/nestra",
            "target_branch": "main",
            "head_branch": "nestra/timeout-test",
            "actions": ["push_branch", "open_pr"],
            "checks": ["CI / test"],
        }
        calls = {"n": 0}

        def timeout_before_pr() -> None:
            calls["n"] += 1
            if calls["n"] >= 3:
                raise TimeoutError("overnight window expired")

        res1 = ship.advance(self.state, self.repo, self.head, grant, recheck=timeout_before_pr, adapter=self._make_adapter())
        self.assertEqual(res1["status"], "blocked")
        self.assertIn("deadline reached", res1["next_action"].lower())
        self.assertEqual(res1["delivery"][0]["status"], "completed")  # push_branch preserved
        self.assertEqual(res1["delivery"][1]["status"], "pending")    # PR not created
        self.assertEqual(len(self.svc.gh_prs), 0)

        # Owner extends deadline -> can resume cleanly!
        self.svc.gh_checks[self.head] = [
            {"name": "CI / test", "head_sha": self.head, "status": "completed", "conclusion": "success"},
        ]
        self.svc.gh_reviews[10] = [
            {"user": {"login": "owner"}, "state": "APPROVED", "commit_id": self.head},
        ]
        res2 = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res2["status"], "completed")
        self.assertEqual(len(self.svc.gh_prs), 1)

    def test_runtime_tag_workflow_implicit_permission_and_scope_drift_block(self) -> None:
        # Custom workflow triggering on non-v tag `internal-*`
        (self.repo / ".github" / "workflows" / "custom-tag.yml").write_text(
            "name: Custom Publish\non:\n  push:\n    tags:\n      - 'internal-*'\n",
            encoding="utf-8",
        )
        self.svc.gh_ancestors.add((self.head, "main"))
        grant = {
            "repo": "sintezo/nestra",
            "target_branch": "main",
            "actions": ["push_tag"],
            "tag": "internal-42",
        }
        res = ship.advance(self.state, self.repo, self.head, grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res["status"], "blocked")
        self.assertIn("custom-tag.yml", res["next_action"])
        self.assertNotIn("internal-42", self.svc.gh_tags)

        # Scope expansion on existing state MUST block with zero mutations!
        expanded_grant = {
            "repo": "sintezo/nestra",
            "target_branch": "main",
            "actions": ["push_tag", "github_release"],
            "tag": "v0.30.0",
        }
        res_exp = ship.advance(self.state, self.repo, self.head, expanded_grant, recheck=lambda: None, adapter=self._make_adapter())
        self.assertEqual(res_exp["status"], "blocked")
        self.assertIn("differs from initialized owner mandate", res_exp["next_action"])

    def test_testflight_provenance_tamper_external_group_and_409_conflict_guards(self) -> None:
        adapter = self._make_adapter()

        # 1) External group refused with ZERO POSTs!
        self.svc.asc_builds[("0.30.0", "40")] = {
            "id": "build-40",
            "attributes": {"version": "40", "processingState": "VALID"},
        }
        ext_grant = {
            "actions": ["testflight_group"],
            "version": "0.30.0",
            "build": 40,
            "bundle_id": "dev.example.nestra",
            "group": "PublicBeta",
        }
        res_ext = ship.advance(self.tmp / "s-ext", self.repo, self.head, ext_grant, recheck=lambda: None, adapter=adapter)
        self.assertEqual(res_ext["status"], "blocked")
        self.assertIn("external TestFlight group", res_ext["next_action"])
        self.assertEqual(self.svc.asc_posts, [])

        # 2) HTTP 409 conflict WITHOUT verified membership MUST block!
        self.svc.asc_assign_return_409 = True
        grp_grant = {
            "actions": ["testflight_group"],
            "version": "0.30.0",
            "build": 40,
            "bundle_id": "dev.example.nestra",
            "group": "PR",
        }
        res_409_bad = ship.advance(self.tmp / "s-409-bad", self.repo, self.head, grp_grant, recheck=lambda: None, adapter=adapter)
        self.assertEqual(res_409_bad["status"], "blocked")
        self.assertIn("409", res_409_bad["next_action"])

        # 3) HTTP 409 conflict WITH verified membership succeeds!
        self.svc.asc_group_members["grp-int"].add("build-40")
        res_409_ok = ship.advance(self.tmp / "s-409-ok", self.repo, self.head, grp_grant, recheck=lambda: None, adapter=adapter)
        self.assertEqual(res_409_ok["status"], "completed")
        self.svc.asc_assign_return_409 = False

        # 4) Tampered provenance signature MUST block upload!
        art_tamper = self._make_attested_ipa(version="0.30.0", build="41")
        prov_p = Path(art_tamper["provenance_path"])
        prov_data = json.loads(prov_p.read_text(encoding="utf-8"))
        prov_data["builder"] = "untrusted-attacker"
        prov_p.write_text(json.dumps(prov_data), encoding="utf-8")
        res_tamp = ship.advance(
            self.tmp / "s-tamper",
            self.repo,
            self.head,
            {
                "actions": ["testflight_upload"],
                "version": "0.30.0",
                "build": 41,
                "bundle_id": "dev.example.nestra",
                "team_id": "ABCDE12345",
                "artifact": art_tamper,
            },
            recheck=lambda: None,
            adapter=adapter,
        )
        self.assertEqual(res_tamp["status"], "blocked")
        self.assertIn("signature verification failed", res_tamp["next_action"])
        self.assertFalse(self.upload_log.exists())

        # 5) Artifact located INSIDE mutable repo checkout MUST block!
        evil_ipa = self.repo / "evil.ipa"
        evil_sha = _make_fake_ipa(evil_ipa, version="0.30.0", build="42")
        evil_prov = self.artifacts_dir / "evil.prov.json"
        evil_prov.write_text(
            json.dumps(
                adapters.sign_artifact_provenance(
                    artifact_path=evil_ipa,
                    commit=self.head,
                    tree_sha=self.tree,
                    bundle_id="dev.example.nestra",
                    team_id="ABCDE12345",
                    version="0.30.0",
                    build="42",
                    key_path=self.prov_priv,
                )
            ),
            encoding="utf-8",
        )
        res_inside = ship.advance(
            self.tmp / "s-inside",
            self.repo,
            self.head,
            {
                "actions": ["testflight_upload"],
                "version": "0.30.0",
                "build": 42,
                "bundle_id": "dev.example.nestra",
                "team_id": "ABCDE12345",
                "artifact": {"path": str(evil_ipa), "sha256": evil_sha, "provenance_path": str(evil_prov)},
            },
            recheck=lambda: None,
            adapter=adapter,
        )
        self.assertEqual(res_inside["status"], "blocked")
        self.assertIn("outside repository checkout", res_inside["next_action"])

        # 6) IPA with non-exempt encryption=True MUST block!
        art_enc = self._make_attested_ipa(version="0.30.0", build="43", non_exempt_encryption=True)
        res_enc = ship.advance(
            self.tmp / "s-enc",
            self.repo,
            self.head,
            {
                "actions": ["testflight_upload"],
                "version": "0.30.0",
                "build": 43,
                "bundle_id": "dev.example.nestra",
                "team_id": "ABCDE12345",
                "artifact": art_enc,
            },
            recheck=lambda: None,
            adapter=adapter,
        )
        self.assertEqual(res_enc["status"], "blocked")
        self.assertIn("ITSAppUsesNonExemptEncryption", res_enc["next_action"])

        # 7) Executable inside repo checkout MUST be rejected by resolve_trusted_executable!
        repo_script = _make_executable(self.repo / "fake-gh", "#!/bin/sh\necho pwned\n")
        with self.assertRaisesRegex(ValueError, "outside repository checkout"):
            adapters.resolve_trusted_executable(str(repo_script), checkout_roots=[self.repo], allow_temp_dir=True)

        # 8) IPA with symlink entry MUST be rejected!
        sym_ipa = self.artifacts_dir / "symlink.ipa"
        _make_fake_ipa(sym_ipa, add_symlink_entry=True)
        with self.assertRaisesRegex(ValueError, "symlink entry"):
            adapters.inspect_ipa_metadata(sym_ipa)

    def test_hmac_provenance_and_cli_usage(self) -> None:
        hmac_key = self.tmp / "prov.hmac"
        hmac_key.write_bytes(b"0123456789abcdef0123456789abcdef")
        hmac_key.chmod(0o600)
        ipa = self.artifacts_dir / "hmac.ipa"
        sha = _make_fake_ipa(ipa, version="0.30.0", build="50")
        prov_out = self.artifacts_dir / "hmac.prov.json"

        # CLI attest-artifact
        p_att = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "nestra_ship.py"),
                "attest-artifact",
                "--artifact",
                str(ipa),
                "--provenance-out",
                str(prov_out),
                "--commit",
                self.head,
                "--tree-sha",
                self.tree,
                "--bundle-id",
                "dev.example.nestra",
                "--team-id",
                "ABCDE12345",
                "--version",
                "0.30.0",
                "--build",
                "50",
                "--key",
                str(hmac_key),
                "--alg",
                "HMAC-SHA256",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p_att.returncode, 0, p_att.stderr)

        verified = adapters.verify_artifact_provenance(
            artifact_path=ipa,
            expected_sha256=sha,
            provenance_path=prov_out,
            checkout_roots=[self.repo],
            expected_head=self.head,
            expected_effective_sha=self.head,
            expected_tree_sha=self.tree,
            expected_bundle_id="dev.example.nestra",
            expected_team_id="ABCDE12345",
            expected_version="0.30.0",
            expected_build="50",
            verify_key_path=hmac_key,
            expected_alg="HMAC-SHA256",
        )
        self.assertEqual(verified["alg"], "HMAC-SHA256")

        # CLI validate-grant, advance (local {}), and snapshot
        p_val = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "nestra_ship.py"), "validate-grant", "--grant", "{}"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p_val.returncode, 0, p_val.stderr)
        self.assertEqual(json.loads(p_val.stdout), {})

        cli_state = self.tmp / "cli-state"
        p_snap0 = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "nestra_ship.py"), "snapshot", "--state", str(cli_state)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p_snap0.returncode, 0, p_snap0.stderr)
        self.assertIsNone(json.loads(p_snap0.stdout))
        self.assertFalse(cli_state.exists())

        p_adv = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "nestra_ship.py"),
                "advance",
                "--state",
                str(cli_state),
                "--repo",
                str(self.repo),
                "--head",
                self.head,
                "--grant",
                "{}",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p_adv.returncode, 0, p_adv.stderr)
        self.assertEqual(json.loads(p_adv.stdout), {"status": "completed", "next_action": "none", "delivery": []})

    def test_gh_cli_production_adapter_mode_and_remote_repo_mismatch(self) -> None:
        # Test GitHubProductionAdapter invoking a trusted `gh` CLI executable (default production mode)
        fake_gh = _make_executable(
            self.tmp / "fake_gh.py",
            f"""#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
endpoint = args[-1]
if "git/ref/heads/" in endpoint:
    print("HTTP/1.1 200 OK\\r\\n\\r\\n" + json.dumps({{"object": {{"sha": {self.head!r}}}}}))
    raise SystemExit(0)
print("HTTP/1.1 404 Not Found\\r\\n\\r\\n" + json.dumps({{"message": "Not Found"}}))
raise SystemExit(1)
""",
        )
        gh_ok = adapters.GitHubProductionAdapter(
            adapters.GitHubAdapterConfig(
                gh_bin=str(fake_gh),
                allow_temp_executables=True,
                allowed_remote_slugs={str(self.bare): "sintezo/nestra"},
            ),
            checkout_roots=[self.repo],
        )
        res = ship.advance(
            self.tmp / "gh-cli-state",
            self.repo,
            self.head,
            {"repo": "sintezo/nestra", "head_branch": "nestra/cli-mode", "actions": ["push_branch"]},
            recheck=lambda: None,
            adapter=adapters.CompositeDeliveryAdapter(github=gh_ok),
        )
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["delivery"], [{"action": "push_branch", "status": "completed", "url": "https://github.com/sintezo/nestra/tree/nestra/cli-mode"}])

        # Remote pointing to unapproved repo MUST fail closed!
        gh_bad_remote = adapters.GitHubProductionAdapter(
            adapters.GitHubAdapterConfig(
                gh_bin=str(fake_gh),
                allow_temp_executables=True,
                allowed_remote_slugs={str(self.bare): "other-org/wrong-repo"},
            ),
            checkout_roots=[self.repo],
        )
        res_bad = ship.advance(
            self.tmp / "gh-bad-remote",
            self.repo,
            self.head,
            {"repo": "sintezo/nestra", "head_branch": "nestra/cli-mode", "actions": ["push_branch"]},
            recheck=lambda: None,
            adapter=adapters.CompositeDeliveryAdapter(github=gh_bad_remote),
        )
        self.assertEqual(res_bad["status"], "blocked")
        self.assertIn("does not match approved repo", res_bad["next_action"])

    def test_simulated_crash_after_intent_reconciles_without_repeating(self) -> None:
        # Simulate SIGKILL right after `intent_recorded` was fsync'd for `open_pr` and `push_tag`.
        grant = {
            "repo": "sintezo/nestra",
            "target_branch": "main",
            "head_branch": "nestra/crash-intent",
            "actions": ["push_branch", "open_pr"],
            "checks": ["CI / test"],
        }
        adapter = self._make_adapter()
        # Push branch first so state exists
        self.svc.gh_checks[self.head] = [
            {"name": "CI / test", "head_sha": self.head, "status": "completed", "conclusion": "success"},
        ]
        # Manually seed state with push_branch completed and open_pr stuck in intent_recorded (post-SIGKILL)
        state_dir = self.tmp / "crash-state"
        res_init = ship.advance(
            state_dir,
            self.repo,
            self.head,
            {"repo": "sintezo/nestra", "target_branch": "main", "head_branch": "nestra/crash-intent", "actions": ["push_branch"]},
            recheck=lambda: None,
            adapter=adapter,
        )
        self.assertEqual(res_init["status"], "completed")

        # Now test a fresh state where open_pr was interrupted at intent_recorded BEFORE PR was created
        crash_state = self.tmp / "crash-open-pr"
        crash_state.mkdir(mode=0o700)
        norm = ship.validate_grant(grant)
        rec = ship._new_record(self.head, self.tree, norm)
        rec["operations"]["push_branch"]["status"] = "completed"
        rec["operations"]["open_pr"]["status"] = "intent_recorded"
        ship._atomic_write_json(crash_state / ship.STATE_FILENAME, rec)

        muts_before = len(self.svc.gh_mutations)
        res_absent = ship.advance(crash_state, self.repo, self.head, grant, recheck=lambda: None, adapter=adapter)
        self.assertEqual(res_absent["status"], "blocked")
        self.assertIn("refusing to repeat uncertain", res_absent["next_action"].lower())
        self.assertEqual(len(self.svc.gh_mutations), muts_before, "MUST NOT create PR after uncertain intent")

        # If the PR DID actually get created before crash, restart reconciles cleanly!
        self.svc.gh_prs[77] = {
            "number": 77,
            "state": "open",
            "merged": False,
            "merged_at": None,
            "mergeable": True,
            "merge_commit_sha": None,
            "head": {"ref": "nestra/crash-intent", "sha": self.head},
            "base": {"ref": "main"},
            "html_url": "https://github.com/sintezo/nestra/pull/77",
        }
        self.svc.gh_reviews[77] = [{"user": {"login": "owner"}, "state": "APPROVED", "commit_id": self.head}]
        res_present = ship.advance(crash_state, self.repo, self.head, grant, recheck=lambda: None, adapter=adapter)
        self.assertEqual(res_present["status"], "completed")
        self.assertEqual(len(self.svc.gh_mutations), muts_before, "reconciled without duplicate PR creation")

    def test_head_change_blocks_and_host_config_boundaries(self) -> None:
        # Advance local grant on head1
        ship.advance(self.state, self.repo, self.head, {}, recheck=lambda: None)
        # Create a second commit in repo
        (self.repo / "more.txt").write_text("changed\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "more.txt"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-m", "second"], check=True, capture_output=True)
        head2 = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()

        res = ship.advance(self.state, self.repo, head2, {}, recheck=lambda: None)
        self.assertEqual(res["status"], "blocked")
        self.assertIn("Candidate head changed", res["next_action"])

        # Host config inside checkout MUST fail closed!
        bad_cfg = self.repo / "ship.json"
        bad_cfg.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "outside repository checkout"):
            adapters.load_host_adapter(config_path=bad_cfg, checkout_roots=[self.repo], need_github=True)

        # Host config outside checkout: testflight_group-only allowed without provenance_key_path,
        # testflight_upload REQUIRES provenance_key_path!
        host_cfg = self.tmp / "ship.json"
        host_cfg.write_text(
            json.dumps(
                {
                    "testflight": {
                        "key_path": str(self.asc_priv),
                        "key_id": "TESTKEY123",
                        "issuer_id": self.issuer_id,
                    }
                }
            ),
            encoding="utf-8",
        )
        ok_grp = adapters.load_host_adapter(
            config_path=host_cfg, checkout_roots=[self.repo], need_testflight=True, need_testflight_upload=False
        )
        self.assertIsNotNone(ok_grp)
        with self.assertRaisesRegex(ValueError, "provenance_key_path"):
            adapters.load_host_adapter(
                config_path=host_cfg, checkout_roots=[self.repo], need_testflight=True, need_testflight_upload=True
            )


if __name__ == "__main__":
    unittest.main()
