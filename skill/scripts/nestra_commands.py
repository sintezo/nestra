"""One-use, owner-approved Mac actions. Project code runs only in Seatbelt."""
from __future__ import annotations

import shlex
import os
from pathlib import Path
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time

from nestra_computer import parts, stamp


PROMPT = """Request one action for separate owner approval.
{"action":{"op":"run","argv":["python3","-m","unittest"]}}
Allowed argv only: python3 -m unittest, python3 -m unittest discover,
python3 -m unittest discover -s tests,
python3 -m py_compile FILE.py, python3 -m compileall .
Use a relative file path. Tests run read-only on a filtered copy of small UTF-8
.py sources only, with Apple Python, no packages, network or child processes.
Compilation writes only to the copy. Report limitations and zero tests honestly.
{"action":{"op":"reveal","path":"relative/file.txt"}} selects a file or directory
in Finder (use "." for the selected folder). Never claim a file was opened.
"""

_SANDBOX = "/usr/bin/sandbox-exec"
_OPEN = "/usr/bin/open"
_TIMEOUT = 15
_MAX_OUTPUT = 16384
_MAX_FILES = 256
_MAX_BYTES = 2 * 1024 * 1024
_PRIVATE = re.compile(r"secret|credential|private[_-]?key|api[_-]?key|password|token|vault|keychain", re.I)


def _require(ok):
    if not ok:
        raise ValueError("command_unavailable")


def _runtime():
    """Use the interpreter behind Apple's python3, never a project venv or PATH."""
    _require(sys.platform == "darwin" and os.access(_SANDBOX, os.X_OK))
    for developer in ("/Library/Developer/CommandLineTools", "/Applications/Xcode.app/Contents/Developer"):
        versions = Path(developer) / "Library/Frameworks/Python3.framework/Versions"
        runtime = (versions / "Current").resolve()
        exe = runtime / "Resources/Python.app/Contents/MacOS/Python"
        if (runtime.parent == versions and re.fullmatch(r"3\.\d+", runtime.name)
                and exe.resolve() == exe and os.access(exe, os.X_OK)
                and all(p.stat().st_uid == 0 and not p.stat().st_mode & 0o022
                        for p in (exe, *exe.parents) if p != Path("/Applications"))):
            return str(runtime), str(exe)
    raise ValueError("command_unavailable")


def _sandbox(runtime, exe, scratch, argv):
    # Only paths controlled by the host enter the profile. dyld needs the root
    # directory itself (not its descendants) and Python needs entropy at startup.
    profile = f"""(version 1)
(deny default)
(deny network*)
(deny process-fork)
(allow process-exec (literal "{exe}"))
(allow file-read* file-map-executable (subpath "{runtime}"))
(allow file-read-data (literal "/") (literal "/dev/urandom"))
(allow file-read* (subpath "{scratch}"))
"""
    if argv[2] in ("py_compile", "compileall"):
        # -I -S keeps the project off the import path of the stdlib compilers.
        profile += f'(allow file-write* (subpath "{scratch}"))'
    return [_SANDBOX, "-p", profile, exe, "-I", "-S", "-B", *argv[1:]]


def _run(argv, cwd, env, check):
    """Bound even a continuous stderr flood or a child that closes both pipes."""
    check()
    deadline = time.monotonic() + _TIMEOUT
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            start_new_session=True, close_fds=True)
    data = bytearray()
    try:
        eof = False
        while True:
            check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("command_timeout")
            interval = min(remaining, 0.05)
            if eof:
                try:
                    return proc.wait(timeout=interval), data.decode("utf-8", "replace")
                except subprocess.TimeoutExpired:
                    continue
            if select.select([proc.stdout], [], [], interval)[0]:
                chunk = os.read(proc.stdout.fileno(), min(4096, _MAX_OUTPUT + 1 - len(data)))
                eof = not chunk
                data.extend(chunk)
                if len(data) > _MAX_OUTPUT:
                    raise ValueError("command_output_limit")
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=1)
        proc.stdout.close()


class Command:
    def __init__(self, folder, action, stopped):
        self.folder = folder
        self.action = action
        self.stopped = stopped
        self._prepared = None
        self._used = False
        self.polish = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._used = True
        self._prepared = None

    def _check(self):
        if self.stopped():
            raise InterruptedError()
        _require(self.folder is not None and time.monotonic() < self.folder.expiry)

    def _clean(self, text):
        return text == self.folder.guard.scrub_text(text)

    def _sources(self, target):
        files = {}
        total = entries = 0

        def collect(parents):
            nonlocal total, entries
            self._check()
            with self.folder.directory(parents) as fd, os.scandir(fd) as children:
                for item in children:
                    self._check()
                    entries += 1
                    _require(entries <= 4096)
                    path = "/".join([*parents, item.name])
                    if _PRIVATE.search(path) or not self._clean(path):
                        continue
                    try:
                        names = parts(path)
                        info = item.stat(follow_symlinks=False)
                    except (ValueError, OSError):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if item.name.casefold() not in ("venv", "build", "dist", "vendor", "site-packages"):
                            collect(names)
                    elif path.endswith(".py") and stat.S_ISREG(info.st_mode):
                        try:
                            info, text = self.folder.read(fd, item.name)
                        except (ValueError, OSError):
                            continue
                        total += info.st_size
                        _require(total <= _MAX_BYTES and len(files) < _MAX_FILES)
                        files[path] = stamp(info), text

        if target:
            *parents, name = parts(target)
            _require(not _PRIVATE.search(target) and self._clean(target))
            with self.folder.directory(parents) as fd:
                info, text = self.folder.read(fd, name)
                files[target] = stamp(info), text
        else:
            collect([])
        _require(files)
        return files

    def _inspect(self):
        self._check()
        action = self.action
        _require(isinstance(action, dict) and sys.platform == "darwin")
        root = Path("/", *self.folder.root)
        _require(self._clean(str(root)) and not _PRIVATE.search(str(root)))
        if action.get("op") == "reveal":
            _require(set(action) == {"op", "path"} and os.access(_OPEN, os.X_OK))
            path = action["path"]
            names = [] if path == "." else parts(path)
            _require(self._clean(path) and not _PRIVATE.search(path))
            with self.folder.directory(names[:-1]) as fd:
                info = os.stat(names[-1], dir_fd=fd, follow_symlinks=False) if names else os.fstat(fd)
                if stat.S_ISDIR(info.st_mode):
                    with self.folder.directory(names) as child:
                        _require(os.path.samestat(info, os.fstat(child)))
                else:
                    info, _ = self.folder.read(fd, names[-1])
            absolute = str(root.joinpath(*names))
            return ("Pokaż w Finderze" if self.polish else "Reveal in Finder", absolute), "reveal", stamp(info)

        _require(set(action) == {"op", "argv"} and action["op"] == "run")
        args = action["argv"]
        _require(isinstance(args, list) and 3 <= len(args) <= 6
                 and all(isinstance(a, str) for a in args) and args[:2] == ["python3", "-m"])
        argv = tuple(args)
        target = None
        if argv[2] == "py_compile":
            _require(len(argv) == 4 and argv[3].endswith(".py") and not argv[3].startswith("-"))
            target = argv[3]
        else:
            _require(argv[2:] in (("unittest",), ("unittest", "discover"),
                                  ("unittest", "discover", "-s", "tests"), ("compileall", ".")))
        runtime = _runtime()
        files = self._sources(target)
        if argv[-2:] == ("-s", "tests"):
            _require(any(path.startswith("tests/") for path in files))
        # The complete private snapshot is re-compared by execute(). Display
        # the exact arguments as one quoted line, never interpreted by a shell.
        title = "Uruchomić w odizolowanej kopii?" if self.polish else "Run in an isolated copy?"
        scope = (f"Pliki .py: {len(files)} · bez sieci · do {_TIMEOUT} s" if self.polish else
                 f"{len(files)} .py file(s) · no network · up to {_TIMEOUT} s")
        note = ("Kod z folderu może zostać wykonany. Wynik trafi do modelu." if self.polish else
                "May execute project code. Output goes to the model.")
        detail = f"{shlex.join(argv)}\n{root}\n{scope}\n{note}"
        return (title, detail), "run", (argv, runtime, files)

    def prepare(self):
        _require(not self._used and self._prepared is None)
        try:
            self._prepared = self._inspect()
            return self._prepared[0]
        except InterruptedError:
            raise
        except (OSError, RuntimeError):
            raise ValueError("command_unavailable") from None

    def execute(self):
        _require(not self._used and self._prepared is not None)
        self._used = True
        try:
            prepared, self._prepared = self._prepared, None
            if self._inspect() != prepared:
                raise ValueError("target_changed")
            _, op, payload = prepared
            if op == "reveal":
                identity = payload
                # File-ID paths keep Finder bound to the approved inode even
                # if the last path component is swapped after validation.
                ref = f"/.vol/{identity[0]}/{identity[1]}"
                _require(stamp(os.stat(ref, follow_symlinks=False)) == identity)
                code, _ = _run([_OPEN, "-R", ref], "/", {}, self._check)
                self._check()
                return {"exit_code": code}

            argv, runtime, files = payload
            # No scratch data exists while waiting for the owner's decision.
            with tempfile.TemporaryDirectory(prefix=".nestra-", dir="/private/tmp") as scratch:
                for path, (_, text) in files.items():
                    self._check()
                    dest = Path(scratch, path)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with dest.open("xb") as out:
                        out.write(text.encode())
                launch = _sandbox(*runtime, scratch, argv)
                code, output = _run(launch, scratch, {"HOME": scratch, "TMPDIR": scratch}, self._check)
                self._check()
                if output.startswith("sandbox-exec:"):
                    raise ValueError("command_unavailable")
                output = "".join(c for c in output if c.isprintable() or c in "\n\t")
                output = self.folder.guard.scrub_text(output.replace(scratch, "."))
                if len(output.encode()) > _MAX_OUTPUT:
                    raise ValueError("command_output_limit")
                return {"exit_code": code, "output": output}
        except InterruptedError:
            raise
        except (OSError, RuntimeError, subprocess.SubprocessError):
            raise ValueError("command_unavailable") from None
