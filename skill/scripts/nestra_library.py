"""Owner-operated Git tool library. The chat surface uses status/recommendation only."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit


class LibraryError(ValueError):
    """A refused library operation. Nothing should retry with wider permissions."""


def _require(ok, reason):
    if not ok:
        raise LibraryError(reason)


def _json(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _loads(data):
    def unique(items):
        _require(len(dict(items)) == len(items), "duplicate JSON key")
        return dict(items)

    try:
        value = json.loads(data, object_pairs_hook=unique)
        _json(value).encode()
        return value
    except (ValueError, RecursionError) as exc:
        raise LibraryError("invalid JSON") from exc


def _digest(obj):
    return hashlib.sha256(_json(obj).encode()).hexdigest()


def _slug(value):
    _require(isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,62}", value),
             "expected a lowercase slug")
    return value


def _sha(value):
    _require(isinstance(value, str) and re.fullmatch("[a-f0-9]{40}", value), "expected full commit SHA")
    return value


def _project(value):
    _require(isinstance(value, str) and 0 < len(value) <= 256 and value.strip(), "missing project ID")
    return value


def _path(value):
    p = Path(value).expanduser().absolute()
    _require(not p.is_symlink(), "refusing symbolic link")
    return p.resolve()


def _home(home):
    return _path(home or os.environ.get("NESTRA_LIBRARY_HOME") or Path.home() / ".nestra/library")


def _read(p, limit):
    with os.fdopen(os.open(p, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        info = os.fstat(stream.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "expected a standalone regular file")
        data = stream.read(limit + 1)
        _require(len(data) <= limit, "file too large")
        return data


def _state(root):
    p = root / "state.json"
    _require(not p.is_symlink(), "invalid state path")
    if not p.exists():
        return {"config": {}, "decisions": {}, "versions": {}, "pins": {}}
    state = _loads(_read(p, 16 << 20))
    _require(isinstance(state, dict) and set(state) == {"config", "decisions", "versions", "pins"}
             and all(isinstance(v, dict) for v in state.values()), "invalid library state")
    config = state["config"]
    _require(not config or set(config) == {"repo", "host", "library", "hosts", "sync", "destination", "visibility"},
             "invalid host configuration")
    if config:
        _require(_slug(config["host"]) and _slug(config["library"]) and isinstance(config["hosts"], list)
                 and config["host"] in config["hosts"] and all(_slug(peer) for peer in config["hosts"])
                 and config["sync"] in ("remote", "folder", "local")
                 and isinstance(config["repo"], str) and Path(config["repo"]).is_absolute()
                 and isinstance(config["destination"], str), "invalid host settings")
    _require(all(d in ("project", "defer", "library") for d in state["decisions"].values()),
             "invalid project decision")
    for sha, record in state["versions"].items():
        _require(config and _sha(sha) and isinstance(record, dict)
                 and set(record) == {"tool", "host", "parents", "digest"} and _slug(record["tool"])
                 and record["host"] in config["hosts"] and isinstance(record["parents"], list)
                 and all(_sha(parent) in state["versions"] for parent in record["parents"]), "broken version index")
    for pins in state["pins"].values():
        _require(isinstance(pins, dict) and all(
            isinstance(chain, list) and chain and all(
                state["versions"].get(_sha(sha), {}).get("tool") == name for sha in chain)
            for name, chain in pins.items()), "invalid project pin")
    return state


@contextlib.contextmanager
def _edit(home):
    root = _home(home)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(root / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = _state(root)
        yield state
        data = _json(state).encode()
        _require(len(data) <= 16 << 20, "library state too large")
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(out.name, root / "state.json")


def _tips(state):
    tools = {}
    parents = set()
    for sha, record in state["versions"].items():
        tools.setdefault(record["tool"], []).append(sha)
        parents.update(record["parents"])
    return {name: sorted(set(shas) - parents) for name, shas in tools.items()}


def _decision(state, project):
    return state["decisions"].get(_project(project), "library" if state["config"] else "undecided")


def _recommend(project, state, benefit):
    choice = _decision(state, project)
    if choice in ("project", "defer"):
        return ""
    if choice == "undecided":
        return ((benefit or "Wydzielone narzędzie przyda się też w drugim projekcie.") +
                " Dane i historia projektu zostaną na miejscu. Możesz utworzyć bibliotekę Git,"
                " podłączyć istniejącą, zostać przy tym projekcie lub odłożyć decyzję."
                " Przed zgodą sprawdź pliki, uprawnienia, lokalizację, widoczność, hosty i synchronizację.")
    tips = _tips(state)
    conflicts = sorted(name for name, versions in tips.items() if len(versions) > 1)
    if conflicts:
        return "Rozbieżne wersje w bibliotece Git. Porównaj przed aktywacją: " + ", ".join(conflicts)
    return ("Najpierw sprawdź narzędzia w bibliotece Git. " +
            (", ".join(sorted(tips)) or "Biblioteka jest pusta.") + " Każda aktywacja wymaga zgody.")


def recommendation(project, benefit="", *, home=None):
    return _recommend(project, _state(_home(home)), benefit)


def status(project, *, home=None):
    state = _state(_home(home))
    config, tools = state["config"], _tips(state)
    return {"decision": _decision(state, project), "configured": bool(config),
            "host": config.get("host", ""), "sync": config.get("sync", "none"), "tools": tools,
            "conflicts": sorted(name for name in tools if len(tools[name]) > 1),
            "previous_pins": {tool: chain[-2] for tool, chain in state["pins"].get(project, {}).items() if len(chain) > 1},
            "pins": {tool: chain[-1] for tool, chain in state["pins"].get(project, {}).items()},
            "recommendation": _recommend(project, state, "")}


def decide(project, decision, *, home=None):
    _require(decision in ("project", "defer", "library"), "unknown decision")
    with _edit(home) as state:
        _require(decision != "library" or state["config"], "set up the library first")
        state["decisions"][_project(project)] = decision
    return status(project, home=home)


def classify(project, tool, *, owner_action=False, project_bound=False, separable=False,
             private=False, rights_clear=False, independent=False, home=None):
    """Classification is advisory. No frequency threshold or model output grants authority."""
    known = status(project, home=home)["tools"].get(_slug(tool), [])
    if owner_action:
        scope, why = "owner", "The owner must handle accounts, sessions and access."
    elif private or not rights_clear:
        scope, why = "project", "Keep private data and uncertain reuse rights in the project."
    elif project_bound:
        scope, why = (("split", "Extract only the independent interface and keep project rules local.")
                      if separable else ("project", "Depends on project code, types or rules."))
    elif known:
        scope, why = "existing", "Review existing versions before creating a new tool."
    elif independent:
        scope, why = "candidate", "Verify the interface and permissions on a second neutral example."
    else:
        scope, why = "project", "Independence has not been demonstrated."
    return {"scope": scope, "reason": why, "existing": known}


# No shell, working tree, inherited Git directory, credential helper, hooks or local user identity.
def _git(repo, *args, data=b""):
    env = {"PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_ALLOW_PROTOCOL": "file:https:ssh", "GIT_SSH_COMMAND": "ssh -o BatchMode=yes",
           "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": os.devnull,
           "GIT_CONFIG_KEY_1": "gc.auto", "GIT_CONFIG_VALUE_1": "0"}
    if "SSH_AUTH_SOCK" in os.environ:
        env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
    try:
        result = subprocess.run(["git", "-c", "fetch.fsckObjects=true", "-c", "transfer.fsckObjects=true",
                                 *args], cwd=repo, env=env, input=data, capture_output=True, timeout=45)
    except subprocess.TimeoutExpired as exc:
        raise LibraryError("Git timed out") from exc
    _require(result.returncode == 0, "Git " + args[0] + " failed. Check access or retry incomplete sync.")
    return result.stdout


def _init(path):
    _git(path, "init", "-q", "--bare", "--template=", "--object-format=sha1")


def _bare(repo):
    _require(repo.is_dir() and repo == _path(repo) and not (repo / ".git").exists(), "expected bare library")
    for p in ("objects", "refs", "HEAD", "objects/info", "objects/pack"):
        _require(not (repo / p).is_symlink(), "linked Git storage")
    for p in ("objects/info/alternates", "info/grafts", "shallow", "commondir"):
        _require(not os.path.lexists(repo / p), "external or partial Git history")
    config = _read(repo / "config", 4096).decode().lower().strip().splitlines()
    _require(config and config[0] == "[core]" and all(
        re.fullmatch(r"\s*(repositoryformatversion\s*=\s*0|bare\s*=\s*true|"
                     r"(filemode|ignorecase|precomposeunicode|logallrefupdates)\s*=\s*(true|false))\s*", line)
        for line in config[1:]), "use a dedicated bare Git library with default config")
    _require(_git(repo, "rev-parse", "--is-bare-repository").strip() == b"true", "expected bare repository")


def _identity(repo, config, *, attach=False):
    marker = repo / "nestra-host.json"
    identity = {"host": config["host"], "library": config["library"]}
    if attach and not os.path.lexists(marker):
        with marker.open("x") as stream:
            stream.write(_json(identity))
    _require(_loads(_read(marker, 1024)) == identity, "use a dedicated local replica for this host and library")


def _repo(state):
    _require(state["config"], "library not configured")
    path = Path(state["config"]["repo"])
    _bare(path)
    _identity(path, state["config"])
    return path


def _endpoint(remote):
    if "://" not in remote:
        p = _path(remote)
        _bare(p)
        return str(p)
    url = urlsplit(remote)
    _require(url.scheme in ("https", "ssh") and url.hostname and not url.hostname.startswith("-")
             and not url.query and not url.fragment and url.password is None
             and (url.username is None or url.scheme == "ssh" and url.username == "git")
             and re.fullmatch(r"/[a-zA-Z0-9./_~-]+", url.path)
             and re.fullmatch(r"[a-zA-Z0-9.-]+", url.hostname), "use a clean https:// or ssh:// Git URL")
    return remote


def _approve(preview, approval):
    _require(approval == _digest(preview), "owner approval missing or stale, review the exact preview again")


def _preview(obj):
    return dict(obj, approval=_digest(obj))


def setup(project, repo, host, library, *, peers=(), existing=False, folder=None, remote=None,
          visibility="private", approve=None, home=None):
    """Without approve this operation does not create, connect to or alter anything."""
    root, path = _home(home), _path(repo)
    _require(not (remote and folder) and visibility in ("private", "public"), "invalid synchronization")
    _require(root != path and path not in root.parents and root not in path.parents, "state must stay outside repository")
    _require(not any((p / ".git").exists() for p in path.parents), "choose a location outside the project")
    mode = "remote" if remote else "folder" if folder else "local"
    destination = _endpoint(str(remote)) if remote else str(_path(folder)) if folder else ""
    if destination and "://" not in destination:
        target = Path(destination)
        _require(target.is_dir() and not (target / ".git").exists() and
                 all(p != target and target not in p.parents and p not in target.parents for p in (path, root)),
                 "choose a separate exchange location")
        _require(not (target / "nestra-host.json").exists(), "do not use another host's replica as exchange")
        if folder:
            _require(not any((p / ".git").exists() or (p / "objects").exists() and (p / "HEAD").exists()
                             for p in [target, *target.parents]), "use a plain folder outside a Git repository")
    config = {"repo": str(path), "host": _slug(host), "library": _slug(library),
              "hosts": sorted({_slug(peer) for peer in peers} | {host}),
              "sync": mode, "destination": destination, "visibility": visibility}
    if existing:
        _bare(path)
        if os.path.lexists(path / "nestra-host.json"):
            _identity(path, config)
        versions = _catalog(path, config)
    else:
        _require(not os.path.lexists(path), "refusing to overwrite an existing path")
        versions = {}
    previous = _state(root)["config"]
    if previous:
        _require(existing and all(config[k] == previous[k] for k in ("library", "host", "repo")),
                 "keep this host identity and library or use a separate state directory")
    preview = {"action": "connect" if existing else "create", "project": _project(project), **config,
               "previous": previous, "existing_versions": _tips({"versions": versions}),
               "contents": "Only separately approved neutral tools and their history"}
    if approve is None:
        return _preview(preview)
    _approve(preview, approve)
    with _edit(home) as state:
        _require(previous == state["config"], "configuration changed")
        if existing:
            _require(versions == _catalog(path, config), "existing history changed")
        else:
            path.mkdir(mode=0o700, parents=True)
            _init(path)
        _require(state["versions"].items() <= versions.items(), "missing local history")
        _identity(path, config, attach=True)
        state.update(config=config, versions=versions)
        state["decisions"][project] = "library"
    return status(project, home=home)


_FILES = ("manifest.json", "tests.json", "tool.py")
_MAX_FILE = 128 * 1024
_PRIVATE = re.compile(
    r"(?i)(?:/(?:users|home|private|var/folders|tmp|volumes)/|[a-z]:[\\/](?:users|documents)[\\/]|~/|"
    r"-----BEGIN [^\n]*PRIVATE KEY|\b(?:gh[pousr]_|github_pat_|sk-[A-Za-z0-9]|AKIA[A-Z0-9])|"
    r"(?:password|api[_-]?key|secret|token|cookie|session|authorization)[\"']?\s*[:=]|bearer\s+\S+|"
    r"\b(?:https?|ssh)://[^/\s]+@|\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b)"
)


def _files(directory):
    p = _path(directory)
    _require({f.name for f in p.iterdir()} == set(_FILES), "stage exactly manifest.json, tests.json and tool.py")
    return {name: _read(p / name, _MAX_FILE).decode() for name in _FILES}


def _validate(files):
    manifest, cases = _loads(files["manifest.json"]), _loads(files["tests.json"])
    _require(all("\0" not in text and not _PRIVATE.search(text)
                 for text in [*files.values(), _json(manifest), _json(cases)]),
             "remove private paths, credentials, sessions and identifiers")
    fields = {"tool", "purpose", "input", "output", "second_use", "review", "rollback",
              "rights", "scope", "dependencies", "permissions", "platform"}
    _require(isinstance(manifest, dict) and set(manifest) == fields
             and all(isinstance(manifest[k], str) and manifest[k].strip()
                     for k in fields - {"permissions", "dependencies"}), "incomplete tool manifest")
    _slug(manifest["tool"])
    _require(manifest["scope"] == "independent" and manifest["rights"] == "cleared"
             and manifest["review"] == "approved", "require independent, reviewed code with reuse rights")
    _require(manifest["platform"] in ("any", "darwin", "linux")
             and manifest["dependencies"] == ["python3.9+-stdlib"], "unsupported dependencies or platform")
    permissions = manifest["permissions"]
    _require(isinstance(permissions, list) and all(_slug(x) for x in permissions)
             and permissions == sorted(set(permissions)), "list each permission once, sorted")
    _require(isinstance(cases, list) and 2 <= len(cases) <= 16 and
             all(isinstance(c, dict) and set(c) == {"context", "input", "expected"}
                 and _slug(c["context"]) for c in cases)
             and len({c["context"] for c in cases}) == len(cases)
             and len({_json(c["input"]) for c in cases}) >= 2, "require two distinct neutral contexts and inputs")
    return manifest


_RUN = """import json, resource, sys
resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
resource.setrlimit(resource.RLIMIT_FSIZE, (262144, 262144))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
if sys.platform == 'linux':
    resource.setrlimit(resource.RLIMIT_AS, (268435456, 268435456))
    resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))
source, value = json.load(sys.stdin)
namespace = {'__name__': 'neutral_tool'}
exec(compile(source, 'tool.py', 'exec'), namespace)
print(json.dumps(namespace['run'](value), allow_nan=False))
"""


def _test(files):
    """Only invoked after approval. Each process gets exactly one input, never the expected result."""
    manifest = _validate(files)
    _require(manifest["platform"] in ("any", sys.platform) and sys.version_info >= (3, 9),
             "incompatible host")
    executable = str(Path(sys.executable).resolve())
    cmd = [executable, "-I", "-B", "-S", "-c", _RUN]
    if sys.platform == "darwin":
        runtime = " ".join(f"(subpath {_json(str(p))})" for p in sorted({
            Path(sys.base_prefix).resolve(), Path(sys.prefix).resolve()}))
        profile = f"""(version 1)
(deny default)
(import "system.sb")
(allow process-exec (literal {_json(executable)}) {runtime})
(allow file-read-metadata sysctl-read)
(allow file-read* file-map-executable {runtime} (literal {_json(executable)})
       (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom"))
"""
        cmd = ["/usr/bin/sandbox-exec", "-p", profile, *cmd]
    for case in _loads(files["tests.json"]):
        with tempfile.TemporaryDirectory() as work, tempfile.TemporaryFile() as output:
            try:
                child = subprocess.run(cmd, input=_json([files["tool.py"], case["input"]]).encode(),
                                       stdout=output, stderr=subprocess.DEVNULL, env={}, cwd=work, timeout=5)
            except subprocess.TimeoutExpired as exc:
                raise LibraryError("neutral test timed out") from exc
            output.seek(0)
            _require(child.returncode == 0 and _json(_loads(output.read(262145))) == _json(case["expected"]),
                     "failed neutral test in " + case["context"])


def _ref(config, tool, host, sha):
    return f"refs/heads/nestra/{config['library']}/{_slug(tool)}/{_slug(host)}/{_sha(sha)}"


def _write_object(repo, kind, data):
    return _sha(_git(repo, "hash-object", "-w", "-t", kind, "--stdin", data=data).decode().strip())


def _object(repo, kind, sha, limit):
    _require(int(_git(repo, "cat-file", "-s", _sha(sha))) <= limit, "oversized Git object")
    return _git(repo, "cat-file", kind, sha)


def _commit(repo, config, tool, files, parents):
    # Plumbing only. No project index, inherited author, paths or commit messages.
    tree = b"".join(b"100644 " + name.encode() + b"\0" +
                    bytes.fromhex(_write_object(repo, "blob", files[name].encode())) for name in _FILES)
    date = int(time.time())
    identity = f"Nestra <library@localhost> {date} +0000"
    body = ("tree " + _write_object(repo, "tree", tree) + "\n" +
            "".join(f"parent {sha}\n" for sha in parents) +
            f"author {identity}\ncommitter {identity}\n\n"
            f"nestra-v1 {config['library']} {tool} {config['host']}\n")
    return _write_object(repo, "commit", body.encode())


_COMMIT = re.compile(r"tree ([0-9a-f]{40})\n((?:parent [0-9a-f]{40}\n)*)"
                     r"author (Nestra <library@localhost> [0-9]{10} \+0000)\ncommitter \3\n\n"
                     r"nestra-v1 ([a-z0-9-]+) ([a-z0-9-]+) ([a-z0-9-]+)\n")


def _version(repo, config, tool, sha):
    parsed = _COMMIT.fullmatch(_object(repo, "commit", sha, 8192).decode())
    _require(parsed and parsed[4] == config["library"] and parsed[5] == tool and parsed[6] in config["hosts"],
             "unrecognized library, tool, host or commit provenance")
    tree = _object(repo, "tree", parsed[1], 512)
    files = {}
    for name in _FILES:
        prefix = b"100644 " + name.encode() + b"\0"
        _require(tree.startswith(prefix), "unexpected tree entry or file mode")
        n = len(prefix)
        files[name] = _object(repo, "blob", tree[n:n + 20].hex(), _MAX_FILE).decode()
        tree = tree[n + 20:]
    _require(not tree and _validate(files)["tool"] == tool, "unexpected tool contents")
    parents = parsed[2].replace("parent ", "").split()
    return {"tool": tool, "host": parsed[6], "parents": parents, "digest": _digest(files)}, files


def _history(repo, config, versions, tool, host, expected):
    pending = [expected]
    while pending:
        sha = pending.pop()
        if sha not in versions:
            record, _ = _version(repo, config, tool, sha)
            versions[sha] = record
            pending.extend(record["parents"])
        _require(versions[sha]["tool"] == tool, "cross-tool parent")
    _require(versions[expected]["host"] == host, "unexpected origin host")


def _catalog(repo, config):
    versions = {}
    refs = _git(repo, "for-each-ref", "--format=%(objectname) %(refname)").decode().splitlines()
    for entry in refs:
        sha, ref = entry.split(" ", 1)
        parts = ref.split("/")
        _require(len(parts) == 7 and ref == _ref(config, parts[-3], parts[-2], sha),
                 "unrelated history, use a dedicated library")
        _history(repo, config, versions, parts[-3], parts[-2], sha)
    return versions


def _available(state, tool, sha):
    record = state["versions"].get(_sha(sha))
    _require(record and record["tool"] == _slug(tool), "unknown tool revision")
    current, files = _version(_repo(state), state["config"], tool, sha)
    _require(current == record, "local revision changed")
    return files


def _permitted(state, project):
    _require(_decision(state, project) == "library", "owner has not chosen library use for this project")


def _proposal(state, project, directory):
    _permitted(state, project)
    files = _files(directory)
    manifest = _validate(files)
    tool = manifest["tool"]
    return {"action": "test-and-commit", "project": project, "tool": tool, "config": state["config"],
            "parents": _tips(state).get(tool, []), "files": files, "permissions": manifest["permissions"],
            "review": "Confirm all files and test data are neutral. Publishing resolves all listed tips."}


def propose(project, directory, *, home=None):
    return _preview(_proposal(_state(_home(home)), project, directory))


def publish(project, directory, approve, *, home=None):
    with _edit(home) as state:
        proposal = _proposal(state, project, directory)
        _approve(proposal, approve)
        repo, config = _repo(state), state["config"]
        tool, files, parents = (proposal[k] for k in ("tool", "files", "parents"))
        _test(files)
        sha = _commit(repo, config, tool, files, parents)
        ref = _ref(config, tool, config["host"], sha)
        record, _ = _version(repo, config, tool, sha)
        _git(repo, "update-ref", ref, sha, "0" * 40)
        state["versions"][sha] = record
        return {"sha": sha, "host": config["host"], "tool": tool, "parents": parents}


def _exchange(state):
    config = state["config"]
    _require(config.get("sync") in ("remote", "folder"), "configure a remote or folder first")
    target = config["destination"]
    if "://" not in target:
        _require(not (Path(target) / "nestra-host.json").exists(), "exchange became a host replica")
    if config["sync"] == "remote":
        _require(_endpoint(target) == target, "remote location changed")
    else:
        _require(_path(target) == Path(target) and Path(target).is_dir(), "folder location changed")
    return config, target


def _bundle(config, tool, host, sha):
    return Path(config["destination"]) / f"{config['library']}.{tool}.{host}.{sha}.bundle"


def candidates(*, home=None):
    """Unverified advertisements. Never update status or load code from these results."""
    state = _state(_home(home))
    config, target = _exchange(state)
    result = []
    if config["sync"] == "folder":
        entries = [p.name.split(".")[:-1] for p in Path(target).glob("*.bundle")]
    else:
        refs = _git(_repo(state), "ls-remote", "--heads", target, "refs/heads/nestra/*")
        entries = []
        for line in refs.decode().splitlines():
            sha, ref = line.split()
            parts = ref.split("/")
            if parts[:3] == ["refs", "heads", "nestra"] and parts[-1] == sha:
                entries.append(parts[3:])
    for parts in sorted(entries):
        if len(parts) != 4 or parts[0] != config["library"] or parts[2] not in config["hosts"]:
            continue
        _, tool, host, sha = parts
        if re.fullmatch("[a-z][a-z0-9-]{0,62}", tool) and re.fullmatch("[a-f0-9]{40}", sha):
            result.append({"host": host, "tool": tool, "sha": sha, "verified": False})
    return result


def send(tool, sha, *, approve=None, home=None):
    state = _state(_home(home))
    config, target = _exchange(state)
    repo = _repo(state)
    _available(state, tool, sha)
    host = config["host"]
    _require(state["versions"][sha]["host"] == host, "only send your own versions")
    ref = _ref(config, tool, host, sha)
    _require(_git(repo, "rev-parse", "--verify", ref).decode().strip() == sha, "local ref changed")
    preview = {"action": "send-history", "tool": tool, "sha": sha, "config": config,
               "history": _git(repo, "rev-list", sha).decode().splitlines()}
    if approve is None:
        return _preview(preview)
    _approve(preview, approve)
    if config["sync"] == "remote":
        _require(not _git(repo, "ls-remote", "--refs", target, ref), "remote ref already exists")
        _git(repo, "push", "--force-with-lease=" + ref + ":", target, sha + ":" + ref)
    else:
        final = _bundle(config, tool, host, sha)
        with tempfile.TemporaryDirectory(dir=target, prefix=".outgoing-") as work:
            temp = Path(work) / "pack"
            _git(repo, "bundle", "create", str(temp), ref)
            try:
                os.link(temp, final)
            except FileExistsError:
                raise LibraryError("bundle already exists") from None
    return {"tool": tool, "sha": sha, "host": host, "sent": True}


def receive(tool, host, sha, *, home=None):
    """Require the full out-of-band expected SHA. No checkout, tests or automatic activation."""
    with _edit(home) as state:
        config, target = _exchange(state)
        repo = _repo(state)
        _require(host in config["hosts"] and host != config["host"], "unexpected source host")
        ref = _ref(config, tool, host, sha)
        _require(sha not in state["versions"], "version already present")
        with tempfile.TemporaryDirectory() as work:
            quarantine = Path(work) / "incoming"
            quarantine.mkdir()
            _init(quarantine)
            if config["sync"] == "folder":
                bundle = Path(work) / "copy.bundle"
                bundle.write_bytes(_read(_bundle(config, tool, host, sha), 64 << 20))
                target = str(bundle)
                _git(quarantine, "bundle", "verify", target)
            # Even a bundle passing 'verify' can contain a truncated pack. Fetch into
            # an empty store so existing local objects cannot mask the truncation.
            staging = "refs/incoming/verified"
            _git(quarantine, "fetch", "--no-tags", "--no-write-fetch-head", target, ref + ":" + staging)
            actual = _git(quarantine, "rev-parse", "--verify", staging).decode().strip()
            _require(actual == sha, "unexpected commit SHA")
            _git(quarantine, "fsck", "--strict", "--no-dangling")
            verified = {}
            _history(quarantine, config, verified, tool, host, sha)
            _require(not _git(repo, "for-each-ref", "--format=%(refname)", ref), "local ref already exists")
            _git(repo, "fetch", "--no-tags", "--no-write-fetch-head", str(quarantine), staging + ":" + ref)
            _require(_git(repo, "rev-parse", "--verify", ref).decode().strip() == sha, "promotion failed")
            state["versions"].update(verified)
        tips = _tips(state)[tool]
        return {"tool": tool, "host": host, "sha": sha, "conflict": len(tips) > 1, "tips": tips}


def _activation(state, project, tool, sha):
    _permitted(state, project)
    files = _available(state, tool, sha)
    previous = state["pins"].get(project, {}).get(tool, [])
    return {"action": "test-and-pin", "project": project, "tool": tool, "sha": sha,
            "previous": previous[-1] if previous else "", "origin": state["versions"][sha]["host"],
            "library": state["config"]["library"], "host": state["config"]["host"],
            "files": files, "permissions": _validate(files)["permissions"]}


def inspect(project, tool, sha, *, home=None):
    return _preview(_activation(_state(_home(home)), project, tool, sha))


def _snapshot(home, state, project, tool, sha):
    files = _available(state, tool, sha)
    path = _home(home) / "installed" / sha
    _require(not path.parent.is_symlink() and _files(path) == files, "installed version changed")
    return {"project": project, "tool": tool, "sha": sha, "path": str(path),
            "permissions": _validate(files)["permissions"]}


def activate(project, tool, sha, approve, *, allow=(), home=None):
    with _edit(home) as state:
        preview = _activation(state, project, tool, sha)
        _approve(preview, approve)
        _require(sorted(allow) == preview["permissions"], "confirm the exact required permissions")
        _require(sha != preview["previous"], "already active")
        files = preview["files"]
        _test(files)
        parent = _home(home) / "installed"
        _require(not parent.is_symlink(), "invalid installation directory")
        parent.mkdir(mode=0o700, exist_ok=True)
        path = parent / sha
        if not os.path.lexists(path):
            with tempfile.TemporaryDirectory(dir=parent) as work:
                tmp = Path(work) / "snapshot"
                tmp.mkdir(mode=0o700)
                for name, contents in files.items():
                    p = tmp / name
                    p.write_bytes(contents.encode())
                    p.chmod(0o400)
                tmp.rename(path)
        result = _snapshot(home, state, project, tool, sha)
        state["pins"].setdefault(project, {}).setdefault(tool, []).append(sha)
        return result


def pin(project, tool, *, home=None):
    state = _state(_home(home))
    _permitted(state, project)
    chain = state["pins"].get(project, {}).get(_slug(tool))
    _require(chain, "no active version")
    return _snapshot(home, state, project, tool, chain[-1])


def rollback(project, tool, expected_sha, *, target_sha=None, home=None):
    """Compare-and-swap only this project's current pin back by one tested revision."""
    with _edit(home) as state:
        _permitted(state, project)
        chain = state["pins"].get(project, {}).get(_slug(tool))
        _require(chain and chain[-1] == _sha(expected_sha), "current version changed")
        _require(len(chain) > 1 and (target_sha is None or chain[-2] == target_sha),
                 "no matching previous tested version")
        target = _snapshot(home, state, project, tool, chain[-2])
        current = _validate(_available(state, tool, expected_sha))
        _require(set(target["permissions"]) <= set(current["permissions"]),
                 "rollback needs additional permissions, inspect and activate with owner approval")
        chain.pop()
        return {"project": project, "tool": tool, "reverted": expected_sha, "sha": chain[-1]}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="nestra library", description=__doc__)
    parser.add_argument("--home", type=Path, help="host-private library state directory")
    commands = parser.add_subparsers(dest="action", required=True)
    handlers = {"status": status, "decide": decide, "classify": classify, "setup": setup,
                "propose": propose, "publish": publish, "list": candidates, "send": send, "receive": receive,
                "inspect": inspect, "activate": activate, "pin": pin, "rollback": rollback}
    for name in handlers:
        sub = commands.add_parser(name)
        if name not in ("list", "send", "receive"):
            sub.add_argument("--project", required=True, help="stable project ID")
        if name in ("classify", "send", "receive", "inspect", "activate", "pin", "rollback"):
            sub.add_argument("--tool", required=True)
        if name in ("send", "receive", "inspect", "activate", "rollback"):
            sub.add_argument("--sha", required=True, dest="expected_sha" if name == "rollback" else "sha")
        if name in ("propose", "publish"):
            sub.add_argument("--directory", required=True, type=Path)
        if name in ("setup", "receive"):
            sub.add_argument("--host", required=True)
        if name in ("setup", "publish", "send", "activate"):
            sub.add_argument("--approve", required=name in ("publish", "activate"),
                             help="approval digest from an owner-reviewed preview")
        if name == "setup":
            sub.add_argument("--repo", required=True, type=Path)
            sub.add_argument("--library", required=True)
            sub.add_argument("--peer", dest="peers", action="append", default=[])
            sub.add_argument("--existing", action="store_true")
            sub.add_argument("--visibility", choices=["private", "public"], default="private")
            group = sub.add_mutually_exclusive_group()
            group.add_argument("--remote")
            group.add_argument("--folder")
        elif name == "decide":
            sub.add_argument("decision", choices=["project", "defer", "library"])
        elif name == "classify":
            for flag in ("owner-action", "project-bound", "separable", "private", "rights-clear", "independent"):
                sub.add_argument("--" + flag, action="store_true")
        elif name == "activate":
            sub.add_argument("--allow", action="append", default=[])
        elif name == "rollback":
            sub.add_argument("--target-sha")
    args = vars(parser.parse_args(argv))
    try:
        result = handlers[args.pop("action")](**args)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
