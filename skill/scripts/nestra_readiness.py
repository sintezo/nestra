"""Advisory ARCHITECT prerequisites. Never run a draft command or grant authority."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import stat
import time

import nestra_architect as arch
import nestra_auth as auth
import nestra_run as nr
import nestra_secrets as secrets

# Keep project prose, command arguments, provider replies and local paths out of cards.
TOOLS = frozenset("git python python3 node npm npx pytest swift xcodebuild cargo go make "
                  "docker curl gh java ruby gradle codex agy".split())
HINTS = {
    "browser": r"\b(browser|playwright|chromium|przeglądar\w*)\b",
    "session": r"\b(log[ -]?in|sign[ -]?in|session|logged in|zalog\w*|logowani\w*|sesj\w*)\b",
    "account": r"\b(account|konto|konta)\b",
    "permission": r"\b(permissions?|consent|authorization|uprawnie\w*|zgod[ayę])\b",
    "device": r"\b(physical (?:device|iphone|phone)|real device|fizyczn\w+ (?:urządzeni\w*|telefon\w*))\b",
    "owner": r"\b(manual(?:ly)?|human action|owner approval|2fa|mfa|ręczn\w*|właściciel\w*)\b",
}
NEEDS = sorted(TOOLS | HINTS.keys() | {"unknown"})
MAX_AGE_S = 900
MODEL_PROMPT = """Independently assess the external prerequisites for EVERY task, even trivial ones.
Include fallback work, integration and acceptance checks. Return only a JSON object mapping
each exact task ID to a list of prerequisite codes. Use [] for no additional needs and
["unknown"] for uncertainty. Allowed codes: %s. browser means Playwright, session means
authenticated service login, device means physical hardware, owner means a human action.
Predict requirements only. Never assume host availability. No prose or credentials.""" % ", ".join(NEEDS)


def _paths(repo, node_id, draft):
    # Model predictions describe a plan. Observations describe one host's access to it.
    key = arch.digest([str(repo), arch.digest(draft)])
    binding = arch.digest([key, node_id])
    directory = Path.home() / ".nestra" / "architect" / "readiness"
    arch.require(not nr._is_relative_to(directory.resolve(), repo), "readiness store inside project")
    return directory / (key + ".models.json"), directory / (binding + ".json")


def _read(path):
    try:
        auth.reject_symlink_chain(path)
        info = path.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > 1024 * 1024):
            return {}
        return auth._read_json_nofollow(path) or {}
    except (OSError, ValueError, RecursionError):
        return {}


def _validate_predictions(rows, order):
    arch.require(isinstance(rows, dict) and set(rows) == set(order),
                 "readiness requires every task exactly once")
    for needs in rows.values():
        arch.require(isinstance(needs, list) and all(isinstance(n, str) and n in NEEDS for n in needs)
                     and len(needs) == len(set(needs)), "invalid readiness prerequisite")
    return rows


def _unique_pairs(pairs):
    arch.require(len(dict(pairs)) == len(pairs), "duplicate readiness task")
    return dict(pairs)


def predict(repo, draft, *, recheck=None):
    """Two explicit read-only calls. Publish the pair atomically only after full coverage."""
    arch.require_builtin_models()
    repo = arch.project_root(repo)
    graph, _ = arch.analyze(draft)
    path, _ = _paths(repo, "", draft)
    auth.reject_symlink_chain(path)
    arch.require(nr._git_head(repo, read_only=True) == draft["base_sha"], "base changed")
    material = dict(goal=draft["goal"], blueprint=draft["blueprint"], gates=graph["gates"])
    calls = arch.pair("readiness", MODEL_PROMPT, material)
    models = {}
    for call in calls:
        rows = json.loads(call["reply"], object_pairs_hook=_unique_pairs)
        models[call["actor"]] = _validate_predictions(rows, graph["order"])
    arch.require(models.keys() == arch.MODELS.keys(), "both assessments required")
    arch.require(nr._git_head(repo, read_only=True) == draft["base_sha"], "base changed")
    if recheck:
        recheck()
    auth._atomic_write_json_0600(path, dict(draft_sha256=arch.digest(draft), providers=arch.MODELS,
                                           models=models, usage=arch.planning_usage({"negotiations": []}, calls)))


def _predictions(path, draft_sha256, order):
    data = _read(path)
    if data.get("draft_sha256") != draft_sha256 or data.get("providers") != arch.MODELS:
        return {}, None
    try:
        rows = data["models"]
        arch.fields(rows, "astra neon")
        for predictions in rows.values():
            _validate_predictions(predictions, order)
        usage = data["usage"]
        arch.fields(usage, "calls reported tokens")
        if (usage["calls"] != 2 or type(usage["reported"]) is not int or usage["reported"] not in range(3)
                or not (usage["tokens"] is None or type(usage["tokens"]) is int and usage["tokens"] >= 0)):
            return {}, None
        return rows, usage
    except (KeyError, ValueError):
        return {}, None


def _current(item, now):
    if not isinstance(item, dict):
        return False
    start, end = item.get("checked_at"), item.get("expires_at")
    return type(start) is int and type(end) is int and start <= now < end <= start + MAX_AGE_S


def _observation(observations, key, now):
    item = observations.get(key)
    if item is None:
        return "unknown", "No current host observation"
    if not _current(item, now):
        return "unknown", "Stale or invalid observation"
    state = item.get("state")
    if state == "present":
        return "ready", "Current host observation confirms availability"
    if state == "expired" and key.split(":")[0] == "session":
        return "missing_access", "Host reports an expired session"
    if state == "missing":
        kind = key.split(":")[0]
        if kind == "browser":
            return "missing_tool", "Host reports a failed browser launch"
        if kind in ("account", "permission", "session"):
            return "missing_access", "Host reports missing access"
        return "owner_action", "Host reports an outstanding owner action"
    return "unknown", "Invalid host observation"


def _probe(key, commands, observations, now):
    kind = key.split(":")[0]
    if kind == "unknown":
        return "unknown", "Prerequisite needs clarification", "Clarify the dependency and check again."
    if kind in ("session", "account", "permission", "device", "owner"):
        action = {
            "session": "Owner signs in on this host and rechecks the session.",
            "account": "Owner verifies or obtains the required account.",
            "permission": "Owner checks and decides the requested access.",
            "device": "Owner connects the required physical device and verifies it.",
            "owner": "Owner completes the manual step and confirms it.",
        }[kind]
        if kind == "owner" and key not in observations:
            return "owner_action", "Manual step requested with no confirmation", action
        return (*_observation(observations, key, now), action)
    if kind == "browser":
        import verify_delivery
        action = "Switch to a verified host or prepare Node and Playwright here, then recheck."
        if not shutil.which("node") or not verify_delivery._resolve_trusted_playwright_module(
                None, include_workspace=False)[0]:
            return "missing_tool", "Node or the host Playwright integration is absent", action
        state, evidence = _observation(observations, key, now)
        return state, "Node and Playwright found. " + evidence, action
    command = commands.get(key, key)
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,95}", command):
        return "unknown", "Path or nonstandard executable", "Check the executable in a clean checkout."
    if command in ("codex", "agy"):
        import run_astra
        import run_neon
        finder = run_astra.find_codex_binary if command == "codex" else run_neon.find_agy_binary
        if finder():
            return "ready", "Model bridge found the executable", ""
    elif shutil.which(command):
        return "ready", "Executable found on PATH", ""
    return ("missing_tool", "Executable absent from PATH",
            "Switch to a verified host or prepare the executable and recheck PATH.")


def _requirements(task, checks, predictions, commands):
    needs = {"codex", "agy", "git"}
    for check in checks:
        cmd = check[0]
        key = cmd if cmd in TOOLS else "check-" + arch.digest(cmd)[:12]
        commands[key] = cmd
        needs.add(key)
        if cmd == "playwright" or check[:2] == ["npx", "playwright"]:
            needs.add("browser")
    text = " ".join(task[k] for k in ("title", "work", "fallback"))
    for kind, pattern in HINTS.items():
        if re.search(pattern, text, re.IGNORECASE):
            needs.add(kind)
    for row in predictions.values():
        needs.update(row)
    # Numeric slots let two services use separate sessions without exposing their names.
    for kind, slot in re.findall(r"\[needs:(session|account|permission|device|owner):([1-9]\d?)\]", text):
        needs.discard(kind)
        needs.add(kind + ":" + slot)
    return sorted(needs)


def _prepare(key):
    browser = key == "browser"
    return dict(estimate_s=300 if browser else 120, limit_s=600 if browser else 300,
                max_attempts=1, authorized=False,
                acceptance=("Launch a blank page with host Playwright and refresh the observation."
                            if browser else "Recheck the required executable on the host PATH."))


def assess(draft, *, repo: Path, node_id: str) -> dict:
    """Fresh local assessment. No provider calls, project checks, installs or permission changes."""
    arch.require(isinstance(node_id, str) and node_id.strip(), "host identity required")
    graph, base = arch.analyze(draft)
    try:
        repo = arch.project_root(repo)
    except (OSError, RuntimeError, ValueError):
        repo = repo.expanduser().resolve()
    order = graph["order"]
    models_path, host_path = _paths(repo, node_id, draft)
    draft_sha256 = arch.digest(draft)
    models, usage = _predictions(models_path, draft_sha256, order)
    data = _read(host_path)
    observations = data.get("observations") if data.get("binding") == host_path.stem else None
    if not isinstance(observations, dict):
        observations = {}
    now = int(time.time())
    tasks = {t["id"]: t for g in draft["blueprint"]["milestones"] for t in g["tasks"]}
    gates = {c["id"]: c["check"] for c in base["criteria"]}
    guard = secrets.RedactionGuard()
    labels = {k: k if guard.scrub_text(k) == k else f"#{i}" for i, k in enumerate(order, 1)}
    checks, commands, rows = {}, {}, []
    try:
        same = nr._git_head(repo, read_only=True) == draft["base_sha"]
    except (OSError, RuntimeError):
        same = False
    if not same:
        checks["base"] = dict(state="unknown", evidence="Project base changed or unavailable",
                              unblock="Restore the reviewed base or plan again.", tasks=[])
    for tid in order:
        forecasts = {actor: sorted(by_task[tid]) for actor, by_task in models.items()}
        argv = [tasks[tid]["check"], *(gates[k] for k in graph["gates"][tid])]
        if tid == order[0]:
            # Architecture experiments run before any implementation can begin.
            argv.extend(probe["argv"] for probe in graph["experiments"])
        needs = _requirements(tasks[tid], argv, forecasts, commands)
        if not same:
            needs.insert(0, "base")
        for key in needs:
            if key not in checks:
                try:
                    state, evidence, unblock = _probe(key, commands, observations, now)
                except (OSError, RuntimeError, ValueError):
                    state, evidence, unblock = "unknown", "Host check unavailable", "Repeat the host check."
                checks[key] = dict(state=state, evidence=evidence, unblock=unblock, tasks=[])
                observation = observations.get(key)
                if key.split(":")[0] in HINTS and _current(observation, now):
                    checks[key].update(checked_at=observation["checked_at"], expires_at=observation["expires_at"])
            checks[key]["tasks"].append(tid)
        states = sorted({checks[key]["state"] for key in needs} - {"ready"})
        rows.append(dict(id=labels[tid], predictions=forecasts, needs=needs, states=states or ["ready"]))
    blockers = []
    for key, check in checks.items():
        direct = check.pop("tasks")
        if check["state"] == "ready":
            continue
        affected = set(direct)
        for tid in order:
            if affected.intersection(graph["dependencies"][tid]):
                affected.add(tid)
        item = dict(key=key, **check, first_task=labels[direct[0]], tasks=[labels[t] for t in direct],
                    dependents=[labels[t] for t in order if t in affected and t not in direct])
        if check["state"] == "missing_tool":
            item["preparation"] = _prepare(key)
        blockers.append(item)
    first = blockers[0]["first_task"] if blockers else None
    return dict(binding=host_path.stem, host=arch.digest(node_id)[:12], draft_sha256=draft_sha256,
                model_usage=usage, tasks=rows, checks=checks, blockers=blockers,
                can_start=first != rows[0]["id"], stop_before=first)


def summary(report) -> str:
    """Describe serial impact without exposing project material or implying consent."""
    models = "Astra and Neon assessed every task" if report["model_usage"] else "Model assessment pending"
    stop = report["stop_before"]
    start = "Can start" if report["can_start"] else "Wait before starting"
    lines = [f"Host {report['host']} · {models}",
             f"{start} · " + (f"stop before {stop}" if stop else "checked prerequisites available"),
             "Advisory only. Recheck after host or access changes."]
    for item in report["blockers"]:
        tasks = ", ".join(item["tasks"])
        extra = ", ".join(item["dependents"])
        lines.append(f"{item['key']} · {item['state'].replace('_', ' ')} · before {item['first_task']} "
                     f"· tasks {tasks}" + (f" · downstream {extra}" if extra else ""))
        lines.append(f"  {item['evidence']}. {item['unblock']}")
        if "preparation" in item:
            prep = item["preparation"]
            lines.append(f"  Separate preparation needs approval · estimate {prep['estimate_s']} s · "
                         f"limit {prep['limit_s']} s · one attempt. {prep['acceptance']}")
    return "\n".join(lines)


def cli(repo, file, models):
    data = json.loads(file.read_text())
    if "architect" in data:
        data = nr.normalize_and_validate_plan(data)["architect"]["draft"]
    node = auth.DeviceStore(auth.default_auth_dir()).get_node_id()
    if models:
        predict(repo, data)
    return assess(data, repo=repo, node_id=node)
