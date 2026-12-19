"""Persistent owner-controlled mobile workspaces. All changes share the project registry lock."""
from __future__ import annotations

import hashlib
import json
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

_BLOCKED = {"node_modules", "__pycache__", "venv", "vendor", "target", "dist", "build", "deriveddata"}
_PRIVATE_PACKAGES = (".photoslibrary", ".photolibrary", ".sparsebundle", ".backupbundle")
_FLAGS = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
_TTL = 600


class SetupError(Exception):
    def __init__(self, code: str, status: int = 400):
        self.code, self.status = code, status
        super().__init__(code)


def _component(value: Any, error: str = "invalid_folder", *, stored: bool = False) -> str:
    if (not isinstance(value, str) or not value or value != value.strip()
            or value.startswith((".", "-", "~")) or value.endswith(".")
            or any(c in "/\\:" or unicodedata.category(c).startswith("C") for c in value)
            or len(value.encode()) > 180 or value.casefold() in _BLOCKED
            or value.casefold().endswith((".app", ".bundle", ".framework", ".xcodeproj", ".xcworkspace"))):
        raise SetupError(error)
    if not stored and value.casefold().endswith(_PRIVATE_PACKAGES):
        raise SetupError("restricted_folder", 403)
    return value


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
def _directory(path: Path, root: Path, pin: tuple[int, int] | None = None,
               *, boundary: Path | None = None) -> Iterator[int]:
    """Never follow a symlink, including in an ancestor. Stop at repo boundaries."""
    boundary = boundary or root
    fd = os.open("/", _FLAGS)
    try:
        for i, part in enumerate(path.parts[1:], 1):
            if i >= len(boundary.parts) and _repository(fd):
                raise SetupError("unsafe_repository", 409)
            child = os.open(part, _FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
            if pin and i == len(root.parts) - 1 and _identity(fd) != pin:
                raise SetupError("folder_unavailable", 409)
        yield fd
    finally:
        os.close(fd)


def _key(value: str) -> str:
    return unicodedata.normalize("NFC", value.casefold())


@dataclass(frozen=True)
class Folder:
    path: Path
    location: str
    pin: tuple[int, int] | None = None

    @property
    def name(self) -> str:
        return self.path.name


@dataclass
class Change:
    owner: tuple[str, int, int]
    expires: float
    revision: str
    action: str
    folder: Folder
    available: bool
    applied: bool = False


# An AppKit panel in a short-lived process keeps the HTTP server independent
# of the GUI event loop. The script is static. No request values enter it.
_PANEL = """
ObjC.import('AppKit')
function run() {
    const app = $.NSApplication.sharedApplication
    app.setActivationPolicy($.NSApplicationActivationPolicyAccessory)
    const panel = $.NSOpenPanel.openPanel
    panel.canChooseDirectories = true
    panel.canChooseFiles = false
    panel.allowsMultipleSelection = false
    panel.canCreateDirectories = false
    panel.resolvesAliases = false
    panel.message = 'Choose a parent folder for projects. Review sharing in Nestra after choosing.'
    panel.prompt = 'Choose Folder'
    app.activateIgnoringOtherApps(true)
    return JSON.stringify(panel.runModal === $.NSModalResponseOK ? ObjC.unwrap(panel.URL.path) : null)
}
"""


def _choose_directory() -> Path | None:
    if sys.platform != "darwin":
        raise SetupError("picker_unavailable", 503)
    try:
        result = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _PANEL],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=180, check=True)
        value = json.loads(result.stdout)
        if value is None:
            return None
        if isinstance(value, str) and value.startswith("/") and "\x00" not in value:
            return Path(value)
    except subprocess.TimeoutExpired:
        raise SetupError("picker_timeout", 408) from None
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    raise SetupError("picker_unavailable", 503)


class SharedFolders:
    """Mac policy is the ceiling. Only an unconfigured Mac accepts custom locations."""

    def __init__(self, registry: ng.ProjectRegistry):
        self.registry = registry
        self._picker_lock = threading.Lock()
        self.file = registry.auth_dir / "shared_folders.json"
        self.tickets: dict[str, Change] = {}
        self.home = Path.home().resolve()
        configured = os.environ.get("NESTRA_MOBILE_PROJECT_ROOTS")
        self.default_root = self.home / "Projects" if configured is None else None
        self.policy = hashlib.sha256(repr((self.home, configured)).encode()).hexdigest()
        self.base: dict[str, Folder] = {}
        # Reserve the default alias even while the location is unavailable.
        # Removing a file or symlink must not change the stored policy on restart.
        if self.default_root is not None:
            self.base["Projects"] = Folder(self.default_root, "~/Projects")
            return
        for item in configured.split(os.pathsep):
            if not item:
                continue
            try:
                path = Path(item).expanduser()
                if not path.is_absolute() or ".." in path.parts or any(p.startswith(".") for p in path.parts):
                    continue
                na.reject_symlink_chain(path, label="workspace")
                path = path.resolve(strict=True)  # includes the system /tmp and /var aliases
                name = _component(path.name)
                if path != self.home and path.is_dir() and name not in self.base:
                    self.base[name] = Folder(path, "@" + name)
            except (OSError, ValueError, RuntimeError, SetupError):
                continue

    def _custom(self, target: str, *, stored: bool = False) -> Folder:
        if self.default_root is None:
            raise SetupError("restricted_folder", 403)
        if target.startswith("/Volumes/"):
            parent, relative = Path("/Volumes"), target[9:]
        elif target.startswith("/"):
            raise SetupError("restricted_folder", 403)
        else:
            parent = self.home
            relative = target[2:] if target.startswith("~/") else target
        parts = [_component(part, stored=stored) for part in relative.split("/")]
        if len(parts) > 16 or (parent != self.home and len(parts) < 2):
            raise SetupError("invalid_folder")
        if parent == self.home and _key(parts[0]) in {"library", "applications", "system", "bin", "private", "users"}:
            raise SetupError("restricted_folder", 403)
        path = parent.joinpath(*parts)
        return Folder(path, "~/" + relative if parent == self.home else str(path))

    def active(self) -> tuple[str, dict[str, Folder]]:
        """Caller holds the same registry lock as project setup and registration."""
        state = na._read_json_nofollow(self.file)
        if state is None:
            return self.policy, self.base.copy()
        if (state.get("version") != 1 or not re.fullmatch("[a-f0-9]{64}", str(state.get("policy")))
                or not isinstance(state.get("disabled"), list) or not isinstance(state.get("extra"), dict)
                or not isinstance(state.get("revision"), str) or not state["revision"]):
            raise SetupError("folder_unavailable", 409)
        if state["policy"] != self.policy:
            return self.policy, self.base.copy()
        folders = {k: v for k, v in self.base.items() if k not in state["disabled"]}
        for location, pin in state["extra"].items():
            # Older versions could store package locations. Keep these records
            # removable, but never let them pass open() or a new preview.
            folder = self._custom(location, stored=True)
            if (folder.name in folders or folder.location != location or not isinstance(pin, list)
                    or len(pin) != 2 or not all(type(n) is int for n in pin)):
                raise SetupError("folder_unavailable", 409)
            folders[folder.name] = Folder(folder.path, location, tuple(pin))
        return state["revision"], folders

    def open(self, folder: Folder, path: Path):
        if any(part.casefold().endswith(_PRIVATE_PACKAGES) for part in path.parts):
            raise SetupError("restricted_folder", 403)
        # Keep the existing default usable on Macs that track home dotfiles in Git.
        boundary = folder.path
        if folder.location.startswith("~/"):
            boundary = self.home / folder.path.relative_to(self.home).parts[0]
        elif folder.location.startswith("/Volumes/"):
            boundary = Path(*folder.path.parts[:3])
            if not os.path.ismount(boundary):
                raise SetupError("folder_unavailable", 409)
        return _directory(path, folder.path, folder.pin, boundary=boundary)

    def _inspect(self, folder: Folder) -> tuple[int, int] | None:
        path = folder.path
        if path == self.default_root and not os.path.lexists(path):
            return None  # The project creation flow alone may create ~/Projects.
        try:
            with self.open(folder, path) as fd:
                if _repository(fd):
                    raise SetupError("unsafe_repository", 409)
                return _identity(fd)
        except FileNotFoundError:
            raise SetupError("folder_not_found", 404) from None
        except OSError:
            raise SetupError("folder_unavailable", 409) from None

    def available(self, folder: Folder) -> bool:
        try:
            self._inspect(folder)
            return True
        except SetupError:
            return False

    def _listing(self, folders: dict[str, Folder]) -> dict[str, Any]:
        def row(f: Folder) -> dict[str, Any]:
            return dict(name=f.name, location=f.location, available=self.available(f))

        suggestions = [row(f) for k, f in self.base.items() if k not in folders]
        if self.default_root:
            # Do not enumerate home or open Documents/Desktop until explicitly requested.
            for name in ("Work", "Developer", "Code", "Documents", "Desktop"):
                path = self.home / name
                if any(self._overlaps(path, f.path) for f in folders.values()):
                    continue
                try:
                    if stat.S_ISDIR(path.lstat().st_mode):
                        suggestions.append(dict(name=name, location="~/" + name, available=True))
                except OSError:
                    continue
        return dict(folders=[row(folders[k]) for k in sorted(folders)], suggestions=suggestions,
                    custom_allowed=self.default_root is not None)

    def list(self) -> dict[str, Any]:
        with self.registry._locked():
            return self._listing(self.active()[1])

    @staticmethod
    def _overlaps(a: Path, b: Path) -> bool:
        x, y = _key(str(a)), _key(str(b))
        return _key(a.name) == _key(b.name) or x == y or x.startswith(y + "/") or y.startswith(x + "/")

    def _browser_folder(self, location: str) -> Folder:
        if location == "~":
            return Folder(self.home, location)
        if location == "/Volumes":
            return Folder(Path("/Volumes"), location)
        if location.startswith("/Volumes/") and location.count("/") == 2:
            mount = Path("/Volumes") / _component(location[9:])
            if mount.is_symlink() or not os.path.ismount(mount):
                raise SetupError("folder_unavailable", 409)
            return Folder(mount, location)
        if not location.startswith(("~/", "/Volumes/")):
            raise SetupError("invalid_folder")
        return self._custom(location)

    def browse(self, location: str, offset: int = 0) -> dict[str, Any]:
        """Read a single level. Only return logical names, never file paths or contents."""
        if self.default_root is None:
            raise SetupError("restricted_folder", 403)
        if (not isinstance(location, str) or len(location) > 1024
                or type(offset) is not int or offset < 0):
            raise SetupError("invalid_folder")
        if not location:
            return dict(location="", parent=None, can_share=False, reason=None, next_offset=None,
                        folders=[dict(name="Home", location="~"), dict(name="Volumes", location="/Volumes")])

        folder = self._browser_folder(location)
        top = location in ("~", "/Volumes")
        volume = location.startswith("/Volumes/") and location.count("/") == 2
        parent = "" if top else location.rsplit("/", 1)[0]
        rows = []
        # Avoid holding the registry lock across filesystem access or a slow external disk.
        try:
            with self.open(folder, folder.path) as fd:
                if not top and not volume and _repository(fd):
                    raise SetupError("unsafe_repository", 409)
                with os.scandir(fd) as entries:
                    for entry in entries:
                        try:
                            if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                                continue
                            child = location + "/" + _component(entry.name)
                            if len(child) > 1024:
                                continue
                            self._browser_folder(child)
                        except (OSError, SetupError):
                            continue
                        rows.append(dict(name=entry.name, location=child))
        except FileNotFoundError:
            if location != "/Volumes":
                raise SetupError("folder_not_found", 404) from None
        except OSError:
            raise SetupError("folder_unavailable", 409) from None
        rows.sort(key=lambda row: (_key(row["name"]), row["name"]))
        reason = None
        if not top and not volume:
            with self.registry._locked():
                _, active = self.active()
                try:
                    self._check_add(folder, active)
                except SetupError as exc:
                    reason = exc.code
        end = offset + 100
        return dict(location=location, parent=parent, can_share=not (top or volume or reason),
                    reason=reason, folders=rows[offset:end], next_offset=end if end < len(rows) else None)

    def choose(self, owner: tuple[str, int, int]) -> dict[str, Any]:
        """Called only by the authenticated local Mac UI. Selection never applies a share."""
        if self.default_root is None:
            raise SetupError("restricted_folder", 403)
        if not self._picker_lock.acquire(blocking=False):
            raise SetupError("picker_busy", 409)
        try:
            selected = _choose_directory()
        finally:
            self._picker_lock.release()
        if selected is None:
            return {"cancelled": True}
        if selected == self.home or ".." in selected.parts:
            raise SetupError("restricted_folder", 403)
        if self.home in selected.parents:
            location = "~/" + str(selected.relative_to(self.home))
        elif Path("/Volumes") in selected.parents:
            location = str(selected)
        else:
            raise SetupError("restricted_folder", 403)
        self._browser_folder(location)
        return self.preview(owner, "add", location)

    def _resolve(self, action: str, target: str, folders: dict[str, Folder]) -> Folder:
        if not isinstance(target, str) or not target or len(target) > 1024:
            raise SetupError("invalid_folder")
        target = target.rstrip("/") or "/"
        if action == "remove":
            if target in folders:
                return folders[target]
            for folder in folders.values():
                if target == folder.location or "~/" + target == folder.location:
                    return folder
            raise SetupError("not_shared", 409)
        if action != "add":
            raise SetupError("invalid_folder")
        folder = next((f for f in self.base.values() if target in (f.name, f.location)), None)
        if not folder:
            folder = self._custom(target)
        self._check_add(folder, folders)
        return Folder(folder.path, folder.location, self._inspect(folder))

    def _check_add(self, folder: Folder, folders: dict[str, Folder]) -> None:
        if any(f.path == folder.path for f in folders.values()):
            raise SetupError("already_shared", 409)
        if folder.name not in self.base:
            if len(folders) >= 64:
                raise SetupError("too_many_folders", 409)
            if any(self._overlaps(folder.path, f.path) for f in (*folders.values(), *self.base.values())):
                raise SetupError("folder_conflict", 409)
        elif self.base[folder.name].path != folder.path:
            raise SetupError("folder_conflict", 409)

    def preview(self, owner: tuple[str, int, int], action: str, target: str) -> dict[str, Any]:
        with self.registry._locked():
            revision, folders = self.active()
            folder = self._resolve(action, target, folders)
            available = action == "add" or self.available(folder)
            now = time.monotonic()
            self.tickets = {k: v for k, v in self.tickets.items() if v.expires > now}
            if len(self.tickets) >= 512:
                self.tickets.pop(next(iter(self.tickets)))
            ticket = secrets.token_urlsafe(32)
            self.tickets[ticket] = Change(owner, now + _TTL, revision, action, folder, available)
            return dict(ticket=ticket, action=action, name=folder.name, location=folder.location,
                        available=available, remaining=len(folders) + (1 if action == "add" else -1))

    def apply(self, owner: tuple[str, int, int], ticket: str, *, recheck: Callable[[], None]) -> dict[str, Any]:
        with self.registry._locked():
            change = self.tickets.get(ticket) if isinstance(ticket, str) else None
            revision, folders = self.active()
            if (not change or change.owner != owner or change.expires <= time.monotonic()
                    or change.revision != revision):
                raise SetupError("stale_preview", 409)
            if change.applied:
                return self._listing(folders)
            folder = change.folder
            if change.action == "add":
                try:
                    current = self._resolve("add", folder.location, folders)
                except SetupError:
                    raise SetupError("stale_preview", 409) from None
                if current != folder or (folder.name not in self.base and folder.pin is None):
                    raise SetupError("stale_preview", 409)
                folders[folder.name] = self.base.get(folder.name, folder)
            else:
                if folders.get(folder.name) != folder or self.available(folder) != change.available:
                    raise SetupError("stale_preview", 409)
                del folders[folder.name]
            revision = secrets.token_hex(16)
            state = dict(version=1, policy=self.policy, revision=revision,
                         disabled=sorted(self.base.keys() - folders.keys()),
                         extra={f.location: f.pin for k, f in folders.items() if k not in self.base})
            recheck()
            na._atomic_write_json_0600(self.file, state)
            change.revision, change.applied = revision, True
            return self._listing(folders)


def parse_shared_request(message: str) -> dict[str, str] | None:
    """Only direct owner commands can open the sheet. No chat command can confirm."""
    text = re.sub(r"^(?:prosz[eę]|please)[, ]+", "", message.strip(), flags=re.I).rstrip(".!")
    if re.fullmatch(r"(?:(?:poka[zż]|przegl[aą]daj|otw[oó]rz|wybierz) (?:folder(?:y)?|katalogi?)(?: na Macu| Maca)?|"
                    r"(?:browse|show|choose|pick|select|open) (?:a |the |my )?(?:Mac folders?|folders? on (?:my |the )?Mac)|"
                    r"(?:browse folders|choose a folder|pick a folder))", text, re.I):
        return dict(action="browse", target="")
    if re.fullmatch(r"(?:(?:show|list|manage|open) (?:my )?shared folders|"
                    r"(?:poka[zż]|otw[oó]rz) udost[eę]pnione (?:katalogi|foldery)|"
                    r"zarz[aą]dzaj udost[eę]pnionymi (?:katalogami|folderami))", text, re.I):
        return dict(action="list", target="")
    if "?" in text or "\n" in text:
        return None
    text = re.sub(r"^dodaj (?:folder|katalog) (.+?) do udost[eę]pnionych(?: (?:katalog[oó]w|folder[oó]w))?$",
                  r"udostępnij folder \1", text, flags=re.I)
    text = re.sub(r"^add (?:the |a )?folder (.+?) to shared folders$", r"share folder \1", text, flags=re.I)
    patterns = (
        ("remove", r"(?:(?:stop sharing|unshare) (?:the )?folder|"
                   r"przesta[nń] udost[eę]pnia[cć] (?:folder|katalog)|"
                   r"cofnij udost[eę]pnianie (?:folderu|katalogu))"),
        ("add", r"(?:share (?:the )?folder|udost[eę]pnij (?:folder|katalog)|"
                r"add (?:the |a )?folder to shared folders|"
                r"dodaj (?:folder|katalog) do udost[eę]pnionych(?: (?:katalog[oó]w|folder[oó]w))?)"),
    )
    for action, pattern in patterns:
        match = re.fullmatch(pattern + r"(?:\s+(.+))?", text, re.I)
        if match:
            target = (match[1] or "").strip().strip('"“”„\'')
            target = target.rstrip("/")
            if target:
                try:
                    relative = re.sub(r"^(?:~/|/Volumes/)", "", target)
                    for part in relative.split("/"):
                        _component(part)
                except SetupError:
                    target = ""
            return dict(action=action, target=target)
    return None
