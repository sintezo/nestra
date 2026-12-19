"""Owner-confirmed project setup inside named workspaces. No raw remote paths."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

import nestra_auth as na
import nestra_gateway as ng

SCOPES = ("read", "chat", "code_read", "decide")
_BLOCKED = {"node_modules", "__pycache__", "venv", "vendor", "target", "dist", "build", "deriveddata"}
_FLAGS = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
_TTL = 600
_COMMIT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


class SetupError(Exception):
    def __init__(self, code: str, status: int = 400):
        self.code, self.status = code, status
        super().__init__(code)


def _component(value: Any, error: str = "invalid_folder") -> str:
    if (not isinstance(value, str) or not value or value != value.strip()
            or value.startswith((".", "-", "~")) or value.endswith(".")
            or any(c in "/\\:" or unicodedata.category(c).startswith("C") for c in value)
            or len(value.encode()) > 180 or value.casefold() in _BLOCKED
            or value.casefold().endswith((".app", ".bundle", ".framework", ".xcodeproj", ".xcworkspace"))):
        raise SetupError(error)
    return value


def _slug(label: str) -> str:
    plain = unicodedata.normalize("NFKD", label.casefold().replace("ł", "l")).encode("ascii", "ignore").decode()
    slug = re.sub("[^a-z0-9]+", "-", plain)[:64].strip("-")
    return slug or "project-" + hashlib.sha256(label.encode()).hexdigest()[:12]


def _chat_folder(value: str) -> str:
    # A phone can only resolve named workspaces. Open the picker for physical
    # paths or malformed input instead of sending an undecodable instruction.
    value = value.strip(" \"'„”").removeprefix("~/").rstrip("/")
    if not value:
        return ""
    try:
        for part in value.split("/"):
            _component(part)
    except SetupError:
        return ""
    return value


def parse_request(message: str, *, default_folder: str = "Projects") -> dict[str, str] | None:
    """Parse only direct owner imperatives. A match can open a preview, never mutate."""
    text = message.strip().rstrip(".!").strip()
    if "?" in text or "\n" in text:
        return None
    text = re.sub(r"^(?:prosz[eę]|please)[, ]+", "", text, flags=re.I)
    if re.fullmatch(r"(?:dodaj|pod[lł][aą]cz|otw[oó]rz) istniej[aą]cy projekt|(?:add|open|import) (?:an )?existing project", text, re.I):
        return {"mode": "existing", "folder": "", "name": ""}
    if re.match(r"^(?:create|make|start|set up|add) (?:a )?(?:new )?project "
                r"(?:plan|roadmap|review|notes|status|report|documentation|proposal|summary)\b", text, re.I):
        return None
    existing = re.fullmatch(
        r"(?:(?:dodaj|otw[oó]rz|zarejestruj|pod[lł][aą]cz|add|open|register|import) (?:an? )?"
        r"(?:istniej[aą]cy |existing )?(?:folder|katalog|directory)|"
        r"(?:dodaj|otw[oó]rz|zarejestruj|pod[lł][aą]cz|utw[oó]rz|za[lł][oó][zż]|stw[oó]rz|add|open|register|import|create) "
        r"(?:a )?(?:nowy |new )?(?:projekt z|project from)"
        r"(?: (?:an? )?(?:istniej[aą]cego |existing )?(?:folderu?|katalogu|directory))?)"
        r"(?: (.+?))?(?: jako projekt| as (?:a )?project)?", text, re.I)
    if existing:
        path = _chat_folder(existing[1] or "")
        if path.casefold() in ("jako projekt", "as a project", "as project"):
            path = ""
        return {"mode": "existing", "folder": path, "name": ""}
    match = re.fullmatch(
        r"(?:załóż|zaloz|utwórz|utworz|stwórz|stworz|dodaj|create|start|add|make|set up) "
        r"(?:(?:mi|a|an) )?(?:(?:nowy|new) )?(?:projekt|project)"
        r"(?: (?:o nazwie|pod nazw[aą]|named|called))?(?:[ :]+(.+))?", text, re.I)
    if not match:
        return None
    body = match[1] or ""
    parts = re.split(r"(?:^|\s+)(?:w (?:folderze|katalogu)|in (?:the )?(?:folder|directory)|in)(?:\s+|$)", body, maxsplit=1, flags=re.I)
    name, folder = parts if len(parts) == 2 else (parts[0], default_folder)
    if not name:
        reversed_parts = re.split(r"\s+(?:o nazwie|pod nazw[aą]|named|called)\s+", folder, maxsplit=1, flags=re.I)
        if len(reversed_parts) == 2:
            folder, name = reversed_parts
    return {"mode": "create", "name": name.strip(" \"'„”"), "folder": _chat_folder(folder)}


def _exists(fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def _identity(fd: int) -> tuple[int, int]:
    st = os.fstat(fd)
    return st.st_dev, st.st_ino


def _repository(fd: int) -> bool:
    return _exists(fd, ".git") or (_exists(fd, "HEAD") and _exists(fd, "objects") and _exists(fd, "refs"))


@contextmanager
def _directory(path: Path, root: Path) -> Iterator[int]:
    """Never follow a symlink, including in an ancestor. Stop at repo boundaries."""
    fd = os.open("/", _FLAGS)
    try:
        for i, part in enumerate(path.parts[1:], 1):
            if i >= len(root.parts) and _repository(fd):
                raise SetupError("unsafe_repository", 409)
            child = os.open(part, _FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _git(fd: int, *args: str, optional: bool = False) -> str:
    # fchdir only in the child. No inherited Git overrides, hooks or user identity.
    command = [sys.executable, "-I", "-S", "-c",
               "import os,sys; os.fchdir(int(sys.argv[1])); os.execvp('git',sys.argv[2:])",
               str(fd), "git", "--no-optional-locks", "-c", "core.hooksPath=/dev/null",
               "-c", "core.fsmonitor=false", "-c", "commit.gpgSign=false",
               "-c", "user.name=Nestra", "-c", "user.email=nestra@localhost", *args]
    try:
        result = subprocess.run(command, input=b"", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                pass_fds=(fd,), timeout=8, check=False,
                                env={"PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_NOSYSTEM": "1",
                                     "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired):
        raise SetupError("git_unavailable", 503) from None
    if optional and result.returncode == 1:
        return ""
    if result.returncode == 128 and args[0] in ("rev-parse", "symbolic-ref"):
        raise SetupError("unsafe_repository", 409)
    if result.returncode:
        raise SetupError("git_unavailable", 503)
    return os.fsdecode(result.stdout).strip()


def _inspect(fd: int, path: Path) -> tuple[str, str, tuple[int, int] | None]:
    if not _exists(fd, ".git"):
        if _repository(fd):
            raise SetupError("unsafe_repository", 409)
        with os.scandir(fd) as entries:
            return ("untracked" if next(entries, None) else "empty"), "", None
    gitfd = os.open(".git", _FLAGS, dir_fd=fd)
    try:
        for entry in ("HEAD", "objects", "refs", "config", "commondir", "gitdir"):
            if _exists(gitfd, entry) and (entry in ("commondir", "gitdir") or
                    stat.S_ISLNK(os.stat(entry, dir_fd=gitfd, follow_symlinks=False).st_mode)):
                raise SetupError("unsafe_repository", 409)
        if not _exists(gitfd, "HEAD") or not _exists(gitfd, "objects"):
            raise SetupError("unsafe_repository", 409)
        if not os.path.samefile(_git(fd, "rev-parse", "--show-toplevel"), path):
            raise SetupError("unsafe_repository", 409)
        head = _git(fd, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", optional=True)
        if not head and not _git(fd, "symbolic-ref", "--quiet", "HEAD", optional=True).startswith("refs/heads/"):
            raise SetupError("unsafe_repository", 409)
        return ("ready" if head else "unborn"), head, _identity(gitfd)
    finally:
        os.close(gitfd)


def _prepare(fd: int, state: str) -> str:
    # An empty tree avoids changing the user's index, including staged files.
    if state != "unborn":
        os.mkdir(".git", 0o700, dir_fd=fd)
        _git(fd, "init", "--quiet", "--template=", "-b", "main")
    tree = _git(fd, "mktree")
    commit = _git(fd, "commit-tree", tree, "-m", "Initialize Nestra project")
    if not _COMMIT_ID.fullmatch(commit):
        raise SetupError("unsafe_repository", 409)
    _git(fd, "update-ref", "HEAD", commit, "0" * len(commit))
    return commit


@dataclass(frozen=True)
class Preview:
    mode: str
    folder: str
    label: str
    project_id: str
    git_state: str
    head: str
    uid: str
    identity: tuple[int, int]
    git_identity: tuple[int, int] | None

    def public(self) -> dict[str, Any]:
        return dict(folder=self.folder, label=self.label, project_id=self.project_id,
                    git_state=self.git_state, already_registered=bool(self.uid))


@dataclass
class Ticket:
    owner: tuple[str, int, int]
    expires: float
    preview: Preview
    requested_name: str
    result: dict[str, Any] | None = None


class ProjectSetup:
    def __init__(self, registry: ng.ProjectRegistry):
        self.registry = registry
        self._lock = threading.Lock()
        self._tickets: dict[str, Ticket] = {}
        configured = os.environ.get("NESTRA_MOBILE_PROJECT_ROOTS")
        self.roots: dict[str, Path] = {}
        self.default_root = Path.home().resolve() / "Projects" if configured is None else None
        for path in ([self.default_root] if configured is None else
                     [Path(p).expanduser() for p in configured.split(os.pathsep) if p]):
            if (not path.is_absolute() or path in (Path("/"), Path.home()) or ".." in path.parts
                    or any(part.startswith(".") for part in path.parts)):
                continue
            try:
                name = _component(path.name)
                na.reject_symlink_chain(path, label="workspace")
            except (OSError, ValueError, SetupError):
                continue
            if (path.is_dir() or (path == self.default_root and not path.exists())) and name not in self.roots:
                self.roots[name] = path.resolve()
        self.chat_default = next(iter(self.roots)) if len(self.roots) == 1 else ""

    def _path(self, folder: str) -> tuple[Path, Path]:
        if not isinstance(folder, str) or len(folder) > 1024:
            raise SetupError("invalid_folder")
        parts = [_component(s) for s in folder.split("/")]
        if len(parts) > 16 or parts[0] not in self.roots:
            raise SetupError("invalid_folder")
        root = self.roots[parts[0]]
        return root, root.joinpath(*parts[1:])

    def browse(self, folder: str) -> dict[str, Any]:
        if folder == "":
            rows = [{"folder": name, "name": name} for name in sorted(self.roots)]
            return dict(folder="", folders=rows, can_select=False, can_create=False, truncated=False)
        root, path = self._path(folder)
        rows = []
        can_create = True
        if not (path == self.default_root and not path.exists()):
            with _directory(path, root) as fd:
                can_create = not _repository(fd)
                if can_create:
                    with os.scandir(fd) as entries:
                        for entry in entries:
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            try:
                                name = _component(entry.name)
                            except SetupError:
                                continue
                            rows.append({"name": name, "folder": folder + "/" + name})
                            if len(rows) > 250:
                                break
        rows.sort(key=lambda row: row["name"].casefold())
        return dict(folder=folder, folders=rows[:250], can_select=path != root,
                    can_create=can_create and len(folder.split("/")) < 16, truncated=len(rows) > 250)

    def _preview(self, projects: dict, mode: str, folder: str, name: str) -> Preview:
        root, path = self._path(folder)
        if mode not in ("create", "existing") or not isinstance(name, str):
            raise SetupError("invalid_name")
        if mode == "create":
            name = _component(name, "invalid_name")
            folder += "/" + name
            _, target = self._path(folder)
            missing = path == self.default_root and not path.exists()
            with _directory(path.parent if missing else path, root) as parent:
                if _repository(parent):
                    raise SetupError("unsafe_repository", 409)
                if _exists(parent, path.name if missing else name):
                    raise SetupError("folder_exists", 409)
                identity = _identity(parent)
            state, head, git_id = "new", "", None
        else:
            if path == root:
                raise SetupError("invalid_folder")
            target = path
            with _directory(path, root) as fd:
                identity = _identity(fd)
                state, head, git_id = _inspect(fd, path)
        if len(name) > 80:
            raise SetupError("invalid_name")
        label = _component(name or target.name, "invalid_name")[:80].rstrip()
        pid, uid = _slug(label), ""
        for rec in projects.values():
            repo = self.registry._resolve_repo(rec.get("repo_path"))
            if repo and mode == "existing" and os.path.samefile(repo, target):
                pid, label, uid = rec["project_id"], rec["label"], rec["project_uid"]
                break
        if not uid and pid in projects:
            raise SetupError("project_conflict", 409)
        return Preview(mode, folder, label, pid, state, head, uid, identity, git_id)

    def preview(self, owner: tuple[str, int, int], mode: str, folder: str, name: str) -> dict[str, Any]:
        with self._lock, self.registry._locked():
            projects = self.registry._load_unlocked()["projects"]
            preview = self._preview(projects, mode, folder, name)
            now = time.monotonic()
            self._tickets = {k: v for k, v in self._tickets.items() if v.expires > now}
            if len(self._tickets) >= 512:
                self._tickets.pop(next(iter(self._tickets)))
            token = secrets.token_urlsafe(32)
            self._tickets[token] = Ticket(owner, now + _TTL, preview, name)
            return dict(ticket=token, **preview.public())

    def apply(self, owner: tuple[str, int, int], ticket: str, *, recheck: Callable[[], None]) -> dict[str, Any]:
        with self._lock, self.registry._locked():
            entry = self._tickets.get(ticket) if isinstance(ticket, str) else None
            if not entry or entry.owner != owner or entry.expires <= time.monotonic():
                raise SetupError("stale_preview", 409)
            preview = entry.preview
            root, path = self._path(preview.folder)
            state = self.registry._load_unlocked()
            projects = state["projects"]
            pid = preview.project_id
            if entry.result:
                if projects.get(pid, {}).get("project_uid") != entry.result["project"]["project_uid"]:
                    raise SetupError("stale_preview", 409)
                return entry.result

            create = preview.mode == "create"
            parent = preview.folder.rsplit("/", 1)[0] if create else preview.folder
            try:
                # The label may come from the registry or a shortened folder name.
                # Replay the original inputs and compare the entire resolved preview.
                current = self._preview(projects, preview.mode, parent, entry.requested_name)
            except (OSError, SetupError):
                raise SetupError("stale_preview", 409) from None
            if preview != current:
                raise SetupError("stale_preview", 409)
            if not preview.head:
                # Check that Git actually runs before creating a folder or .git.
                base = path.parent if create else path
                with _directory(base.parent if base == self.default_root and not base.exists() else base, root) as fd:
                    _git(fd, "--version")
            recheck()
            if create:
                missing = path.parent == self.default_root and not root.exists()
                if missing:
                    with _directory(root.parent, root) as home:
                        if _identity(home) != preview.identity:
                            raise SetupError("stale_preview", 409)
                        os.mkdir(root.name, 0o700, dir_fd=home)
                with _directory(path.parent, root) as parent_fd:
                    if not missing and _identity(parent_fd) != preview.identity:
                        raise SetupError("stale_preview", 409)
                    os.mkdir(path.name, 0o700, dir_fd=parent_fd)
                    created = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
                    identity = (created.st_dev, created.st_ino)
            else:
                identity = preview.identity

            with _directory(path, root) as fd:
                if _identity(fd) != identity:
                    raise SetupError("stale_preview", 409)
                expected = ("empty", "", None) if create else (preview.git_state, preview.head, preview.git_identity)
                if _inspect(fd, path) != expected:
                    raise SetupError("stale_preview", 409)
                head = preview.head or _prepare(fd, preview.git_state)
                with _directory(path, root) as check:
                    if (_identity(check) != identity or _inspect(check, path)[1] != head
                            or not _COMMIT_ID.fullmatch(head)):
                        raise SetupError("stale_preview", 409)
                    if not preview.uid:
                        projects[pid] = dict(project_id=pid, project_uid="proj_" + secrets.token_hex(6),
                                             repo_path=str(path), plan_path="", registered_at=na.utc_now(),
                                             label=preview.label, idea_capture_muted=False)
                        na._atomic_write_json_0600(self.registry._path, state)
                    rec = projects[pid]
                    public = {key: rec[key] for key in ("project_id", "project_uid", "label",
                                                         "registered_at", "idea_capture_muted")}
                    plan = Path(rec["plan_path"]) if rec.get("plan_path") else path / ".nestra" / "plan.json"
                    public.update(name=rec["label"], head_sha=head,
                                  has_plan=plan.is_file() and not plan.is_symlink())
                    entry.result = dict(project=public, created=not preview.uid)
                    return entry.result
