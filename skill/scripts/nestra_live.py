"""One gateway owns the journal, permissions and admission for all generations.

Only bridges, worker policy and native card order can change under a running
gateway. Workers receive a concrete scripts directory, never a 'latest' link.
Persist only a release number in private host records, never an executable path.
"""
from __future__ import annotations

import contextlib
import contextvars
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

import nestra_update as updates
import nestra_worker

HERE = Path(__file__).resolve().parent
HOT = {"nestra_worker.py", "run_astra.py", "run_neon.py"}
SECTIONS = {"progress", "milestones", "sessions", "duration"}
_guard = threading.Lock()
_gateway = _active = _seed = None
_bound = contextvars.ContextVar("nestra_worker", default=None)


@dataclass(frozen=True)
class Generation:
    version: str
    scripts: Path
    policy: dict

    def available(self, partner):
        discovery = {"astra": "from run_astra import find_codex_binary as find",
                     "neon": "from run_neon import find_agy_binary as find"}
        probe = ("import sys; sys.path.insert(0,sys.argv[1]); " + discovery[partner]
                 + "; sys.exit(0 if find() else 1)")
        try:
            result = subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(self.scripts)],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=5)
            return result.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def prompt(self, kind, text):
        instruction = self.policy["instructions"].get(kind)
        return instruction + "\n" + text if instruction else text


def version():
    return _active.version if _active else None


def presentation(detail):
    current = _active
    layouts = (current.policy if current else nestra_worker.policy())["layouts"]
    key = "completed" if detail.get("status") == "COMPLETED" else "active"
    return {"schema": 1, "sections": layouts[key]}


def start(seed, gateway):
    global _gateway, _active, _seed
    _seed = seed
    _active = _gateway = Generation(updates.version_of(gateway), gateway.parent, nestra_worker.policy())


def compatible(source, candidate):
    # Shared request handlers, validation, execution protocol and approval
    # readers must remain byte-identical. An unknown new module is a cold update.
    def core(folder):
        return {p.name: hashlib.sha256(p.read_bytes()).digest() for p in folder.glob("*.py")
                if p.name not in HOT and p.name != "nestra_ui.py"}
    def benchmarks(script):
        folder = script.parent.parent / "benchmarks"
        return {p.name: hashlib.sha256(p.read_bytes()).digest() for p in folder.glob("*.json")
                if updates.allowed("benchmarks/" + p.name)}
    return (benchmarks(source) == benchmarks(candidate)
            and core(source.parent) == core(candidate.parent)
            and source.read_bytes().replace(f'VERSION = "{updates.version_of(source)}"'.encode(),
                                            f'VERSION = "{updates.version_of(candidate)}"'.encode(), 1)
            == candidate.read_bytes())


def warm(script):
    # Never import candidate code into the gateway. Use a disposable home and
    # supply no project, auth, provider, listening socket or control descriptors.
    with tempfile.TemporaryDirectory() as home:
        result = subprocess.run([sys.executable, "-I", "-B", str(script.with_name("nestra_worker.py"))],
                                env={"HOME": home, "PATH": os.defpath, "TMPDIR": home},
                                cwd=home, stdin=subprocess.DEVNULL, capture_output=True,
                                check=True, timeout=20)
    updates.require(len(result.stdout) <= 8192, "oversize policy")
    release, data = json.loads(result.stdout)
    updates.require(release == updates.version_of(script) and isinstance(data, dict)
                    and data.get("api") == 1 and set(data) == {"api", "instructions", "layouts"},
                    "incompatible worker")
    rules = data["instructions"]
    updates.require(isinstance(rules, dict) and rules.keys() == nestra_worker.policy()["instructions"].keys()
                    and all(isinstance(s, str) and 0 < len(s) <= 1024 for s in rules.values()),
                    "invalid worker instructions")
    layouts = data["layouts"]
    updates.require(isinstance(layouts, dict) and set(layouts) == {"active", "completed"}
                    and all(isinstance(xs, list) and xs and all(isinstance(x, str) for x in xs)
                            and len(xs) == len(set(xs)) and set(xs) <= SECTIONS for xs in layouts.values()),
                    "invalid native layout")
    return Generation(release, script.parent, data)


def prepare(candidate):
    """Cold changes require a drain. Validate live releases again after probing."""
    global _active
    source = _gateway.scripts / "nestra_ui.py"
    if not compatible(source, candidate):
        return b"C"
    target = candidate.parent.parent.name
    if version() == target:
        return b"L"
    try:
        generation = warm(candidate)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        with updates.lock("download.lock"):
            if updates.read("pending") == target:
                updates.write("quarantine", target)
                updates.write("state", "rolled_back")
        return b"N"
    with updates.lock("download.lock"):
        if updates.candidate(source) != candidate:
            return b"N"
        with _guard:
            # Commit both selections here, before acknowledging the supervisor.
            # A newer download may replace pending immediately after this block.
            updates.write("previous", updates.read("current"))
            updates.write("current", target)
            _active = generation
            updates.write("state", "current")
    return b"L"


def resolve(release=None):
    """Capture once per admission. Lost pins block that operation before writes."""
    global _active
    current = _active
    if current is None and not release:
        return None
    if current is None:
        # A manually launched gateway can still resume its own version.
        script = HERE / "nestra_ui.py"
        updates.require(release == updates.version_of(script), "worker unavailable")
        return Generation(release, HERE, nestra_worker.policy())
    target = release if release is not None else current.version
    updates.number(target)
    if target == _gateway.version and _gateway.scripts == _seed.parent:
        return _gateway
    try:
        if target == updates.version_of(_seed):
            return warm(_seed)
        script = updates.validate_slot(updates.ROOT / target, target)
        if current.version == target:
            return current
        if _gateway.version == target:
            return _gateway
        return warm(script)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        # Do not retry an already submitted operation or redirect an explicit pin.
        if current.version == target and current is not _gateway:
            with _guard:
                if _active is current:
                    # Only this control thread promotes hot slots. The downloader
                    # owns pending, never current/previous. Repair the durable
                    # selection even during a long download, without lock inversion.
                    fallback = updates.recover(_seed)
                    if fallback == _gateway.scripts / "nestra_ui.py":
                        _active = _gateway
                    elif compatible(_gateway.scripts / "nestra_ui.py", fallback):
                        _active = warm(fallback)
                    else:
                        # If even the previous slot is gone, never mix an older
                        # cold runtime with this gateway.
                        raise updates.UpdateError("worker unavailable") from error
            if release is None:
                return resolve(_active.version)
        raise updates.UpdateError("pinned worker unavailable") from error


@contextlib.contextmanager
def bind(release):
    token = _bound.set(resolve(release))
    try:
        yield
    finally:
        _bound.reset(token)


def bound():
    return _bound.get()


def inherit(fn):
    context = contextvars.copy_context()
    return lambda actor: context.copy().run(fn, actor)
