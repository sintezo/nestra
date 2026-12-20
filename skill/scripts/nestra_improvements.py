"""Offline cross-project suggestions and owner-bound tool trials (Nestra 0.41)."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import stat
from decimal import Decimal
from pathlib import Path

import nestra_auth as auth
import nestra_interventions as interventions
import nestra_learning as learning


# Only closed labels leave the registry. Never quote a cause, job, project or library listing.
_ACTIONS = {
    "env_setup": ("environment-check", "Sprawdź wymagane programy i wersje przed startem. "
                  "Zwróć listę braków bez instalowania oprogramowania."),
    "auth_login": ("session-check", "Sprawdź dostępność sesji przed startem. "
                   "Logowanie i odnowienie dostępu pozostają po stronie właściciela."),
    "manual_click": ("step-check", "Sprawdź, czy ręczny krok ma odpowiednik w CLI. "
                     "Na neutralnym przykładzie porównaj wynik obu metod."),
    "scope_fix": ("scope-check", "Porównaj planowane ścieżki z zatwierdzonym zakresem "
                  "i zgłoś rozbieżności bez zmiany uprawnień."),
    "other": ("preflight-check", "Dodaj kontrolę warunku wstępnego z opisem ręcznego odblokowania."),
}
_METRICS = ("elapsed_s", "interventions", "cost_usd", "success_rate")
_ERRORS = (ValueError, OSError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, ImportError)
_BUDGET = {"pairs": 1, "max_elapsed_s": 600, "max_cost_usd": 1.0}


def _paths(auth_dir, home, learning_dir):
    base = Path(auth_dir or auth.default_auth_dir()).expanduser()
    library = Path(home or os.environ.get("NESTRA_LIBRARY_HOME") or base.parent / "library").expanduser()
    return base, library, Path(learning_dir or base.parent / "learning").expanduser()


def _digest(obj):
    raw = json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable() and value.strip() == value


def _groups(base, project):
    """Use the registry's bounded parser, without its create-directory/chmod read path."""
    path = interventions.InterventionStore(base).path
    auth.reject_symlink_chain(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    groups = {}
    seen, declined = set(), set()
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ValueError("invalid intervention ledger")
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        for row in interventions._rows(stream):
            if row.get("status") == "declined" and isinstance(row.get("outcome_for"), str):
                declined.add(row["outcome_for"])
        stream.seek(0)
        for row in interventions._rows(stream):
            event = row.get("intervention_id")
            category, cause = row.get("category"), row.get("fingerprint")
            uid, run = row.get("project_uid"), row.get("run_id")
            if (not _identifier(event) or not re.fullmatch("int_[a-f0-9]{16}", event)
                    or event in seen or event in declined or row.get("automatable") is not True
                    or not _identifier(category) or category not in _ACTIONS
                    or not _identifier(cause) or not re.fullmatch("[a-f0-9]{24}", cause)
                    or not _identifier(uid)):
                continue
            seen.add(event)
            item = groups.setdefault((category, cause), dict(
                category=category, occurrences=0, projects=set(), runs=set()))
            item["projects"].add(uid)
            item["occurrences"] += 1
            if uid == project and _identifier(run):
                item["runs"].add(run)
    return [g for g in groups.values() if project in g["projects"] and len(g["projects"]) > 1]


def _jobs(directory, project):
    """Index unambiguous measured terminal outcomes only, within one project UID."""
    path = directory / learning.LEARNING_OUTCOMES_FILENAME
    auth.reject_symlink_chain(path)
    if not path.exists():
        return {}
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 32 << 20:
        raise ValueError("invalid learning ledger")
    rows, valid = learning._read_outcomes_readonly(directory)
    if not valid:
        raise ValueError("invalid learning ledger")
    result = {}
    for row in rows:
        key = row.get("pipeline_id")
        if row.get("project") != project or not _identifier(key):
            continue
        if (key in result or row.get("provenance") != "measured"
                or row.get("status") not in learning._TERMINAL_PIPELINE_STATUSES):
            result[key] = None
        else:
            result[key] = row
    return result


def _amount(value):
    return type(value) in (int, float) and 0 <= value <= 1e12 and math.isfinite(value)


def _metrics(row):
    usage = row.get("usage") if isinstance(row.get("usage"), dict) else {}
    elapsed = usage.get("elapsed_s")
    # The upstream ledger normalizes unavailable elapsed time to zero.
    elapsed = elapsed if _amount(elapsed) and elapsed > 0 else None
    count = row.get("owner_interventions")
    count = count if type(count) is int and _amount(count) else None
    calls = row.get("calls")
    cost = None
    if (isinstance(calls, list) and calls and type(usage.get("calls")) is int
            and len(calls) == usage["calls"]
            and all(isinstance(c, dict) and _amount(c.get("cost_usd")) for c in calls)):
        cost = float(sum(Decimal(str(c["cost_usd"])) for c in calls))
    accepted = row.get("accepted")
    success = None
    if type(accepted) is bool and type(row.get("verified")) is bool:
        if not accepted or (row["status"] == "completed" and row["verified"]):
            success = int(accepted)
    return dict(elapsed_s=elapsed, interventions=count, cost_usd=cost, success_rate=success)


def _means(samples):
    return {key: (float(sum(Decimal(str(s[key])) for s in samples) / len(samples))
                  if samples and all(s[key] is not None for s in samples) else None)
            for key in _METRICS}


def _proposal(group, jobs, state):
    category = group["category"]
    tool, action = _ACTIONS[category]
    samples = [_metrics(jobs[run]) for run in group["runs"] if jobs.get(run)]
    means = _means(samples)
    estimate = None if means["cost_usd"] is None else 2 * means["cost_usd"]
    why = (f'Ta sama przeszkoda wystąpiła {group["occurrences"]} razy '
           f'w {len(group["projects"])} projektach.')
    if samples:
        def display(key, scale=1):
            return "brak danych" if means[key] is None else f"{means[key] * scale:.4g}"

        why += (f' Średnie w bieżącym projekcie ({len(samples)} prób) — czas w sekundach '
                f'{display("elapsed_s")}, interwencje {display("interventions")}, koszt w USD '
                f'{display("cost_usd")}, poprawne wyniki w procentach {display("success_rate", 100)}.')
    if not state["configured"]:
        scope = "choose_repository"
        next_step = ("Możesz utworzyć lub podłączyć bibliotekę Git, pozostać przy projekcie "
                     "albo odłożyć decyzję. Dane projektu zostają na miejscu.")
    elif tool in state["conflicts"]:
        scope = "resolve_conflict"
        next_step = "Porównaj rozbieżne wersje w bibliotece przed próbą."
    elif tool in state["tools"]:
        scope = "inspect_existing"
        next_step = "Najpierw sprawdź istniejącą wersję w bibliotece."
    else:
        scope = "project_first"
        next_step = "Sprawdź bibliotekę. Wydziel tylko niezależny, sprawdzony fragment po zgodzie właściciela."
    test = ("W drugim projekcie powtórz ten sam test przed zmianą i po niej. "
            "Oczekujemy poprawnego wyniku i poprawy co najmniej jednej miary bez pogorszenia pozostałych.")
    return dict(category=category, tool=tool, occurrences=group["occurrences"],
                project_count=len(group["projects"]), action=action, rationale=why,
                scope=scope, next_step=next_step, measured_jobs=len(samples), means=means,
                estimated_cost_usd=estimate, test_budget=dict(_BUDGET), test=test,
                requires_owner_approval=True)


def conversation_context(project: str, *, auth_dir=None, home=None, learning_dir=None) -> dict:
    """Read-only projection for a host-validated project. Never call rollback here."""
    empty = dict(summary="", proposals=[])
    try:
        import nestra_library as library

        if not _identifier(project):
            raise ValueError("invalid project")
        base, home, directory = _paths(auth_dir, home, learning_dir)
        state = library.status(project, home=home)
        if state["decision"] in ("project", "defer"):
            return dict(status="suppressed", **empty)
        if state["decision"] not in ("library", "undecided"):
            raise ValueError("invalid decision")
        groups = _groups(base, project)
        if not groups:
            return dict(status="empty", **empty)
        jobs = _jobs(directory, project)
        proposals = [_proposal(group, jobs, state) for group in groups]
        proposals.sort(key=lambda p: (-p["occurrences"], -p["project_count"], p["category"]))
        first = proposals[0]
        cost = first["estimated_cost_usd"]
        estimate = "brak danych" if cost is None else f"{cost:.4g} USD"
        summary = (f'{first["rationale"]} {first["action"]} {first["next_step"]} {first["test"]} '
                   f'Proponowany limit próby wynosi {_BUDGET["max_elapsed_s"]} s '
                   f'i {_BUDGET["max_cost_usd"]:g} USD. Szacowany koszt — {estimate}.')
        return dict(status="available", summary=summary, proposals=proposals[:5])
    except _ERRORS:
        return dict(status="unavailable", **empty)


def _pinned(row, tool, sha):
    # The job recorder copies immutable pins at launch. Never infer past use from today's pin.
    seen = False
    if not isinstance(row.get("calls"), list):
        return False
    for call in row["calls"]:
        if not isinstance(call, dict) or not isinstance(call.get("tool_pins", {}), dict):
            return False
        pins = call.get("tool_pins", {})
        if tool in pins:
            if pins[tool] != sha:
                return False
            seen = True
    return seen


def _measure(jobs, pairs, tool, before_sha, after_sha):
    samples, missing = [], set()
    for i, (old, new) in enumerate(pairs, 1):
        a, b = jobs.get(old), jobs.get(new)
        sample = {"pair": i}
        for phase, key, row, sha in (("before", old, a, before_sha), ("after", new, b, after_sha)):
            sample[phase + "_job"] = _digest(key)
            if not row:
                missing.add("missing_or_ambiguous_job")
                sample[phase] = dict.fromkeys(_METRICS)
                continue
            sample[phase + "_record"] = row["record_sha256"]
            sample[phase] = _metrics(row)
            missing.update(k for k, v in sample[phase].items() if v is None)
            if not _pinned(row, tool, sha):
                missing.add("revision_binding")
        if a and b:
            if not _identifier(a.get("task_id")) or a["task_id"] != b.get("task_id"):
                missing.add("scenario_mismatch")
            if not _identifier(a.get("policy_id")) or a["policy_id"] != b.get("policy_id"):
                missing.add("policy_mismatch")
            if a.get("policy_id") == "isolated-local-v1":
                hosts = [x.get("host_hash") for row in (a,b) for x in row.get("calls") or [] if isinstance(x,dict)]
                if len(hosts) != 2 or not hosts[0] or hosts[0] != hosts[1]:
                    missing.add("host_mismatch")
            if a["seq"] >= b["seq"] or a.get("pipeline_json_sha256") == b.get("pipeline_json_sha256"):
                missing.add("independent_ordered_runs")
        samples.append(sample)
    before, after = (_means([s[phase] for s in samples]) for phase in ("before", "after"))
    delta = {k: after[k] - before[k] if None not in (after[k], before[k]) else None for k in _METRICS}
    worse = []
    if missing:
        verdict = "incomplete"
    else:
        worse = [k for k in _METRICS if (delta[k] < 0 if k == "success_rate" else delta[k] > 0)]
        if worse:
            verdict = "regressed"
        elif not after["success_rate"]:
            verdict = "failed"
        elif any(delta.values()):
            verdict = "improved"
        else:
            verdict = "unchanged"
    return dict(pairs=samples, before=before, after=after, delta=delta, missing=sorted(missing),
                verdict=verdict, regressed_metrics=worse)


def _rollback_check(library, source, project, tool, before_sha, after_sha, home):
    for uid in (source, project):
        state = library.status(uid, home=home)
        if state["decision"] != "library" or state["configured"] is not True:
            return "library_not_selected"
    if state["pins"].get(tool) != after_sha:
        return "candidate_not_active"
    if state.get("previous_pins", {}).get(tool) != before_sha:
        return "baseline_not_previous_pin"
    if tool in state["conflicts"]:
        return "conflict"
    prior, current = [library.inspect(project, tool, sha, home=home) for sha in (before_sha, after_sha)]
    for info, sha in ((prior, before_sha), (current, after_sha)):
        if (info["tool"], info["project"], info["sha"]) != (tool, project, sha):
            return "revision_mismatch"
    if not set(prior["permissions"]).issubset(current["permissions"]):
        return "additional_permissions"
    return "owner_approval_required"


def _save_once(path, record):
    """Exclusive durable receipt. Even a torn authorization prevents automatic replay."""
    auth.reject_symlink_chain(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = (json.dumps(dict(record, ts=auth.utc_now()), sort_keys=True, allow_nan=False) + "\n").encode()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _reviewed(path, report):
    auth.reject_symlink_chain(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        return False
    old = auth._read_json_nofollow(path)
    return bool(old) and all(old.get(k) == v for k, v in report.items())


def compare(source: str, project: str, tool: str, before_sha: str, after_sha: str, pairs, *,
            authorize_rollback=None, auth_dir=None, home=None, learning_dir=None) -> dict:
    """Owner CLI only. Compare existing outcomes. Only an exact, pre-reviewed trial can revert."""
    if not all(_identifier(v) for v in (source, project, tool, before_sha, after_sha)) or source == project:
        raise ValueError("two different project UIDs required")
    if (not re.fullmatch("[a-z][a-z0-9-]{0,62}", tool) or before_sha == after_sha
            or not all(re.fullmatch("[a-f0-9]{40}", sha) for sha in (before_sha, after_sha))):
        raise ValueError("invalid tool or revisions")
    if (not isinstance(pairs, (list, tuple)) or not 1 <= len(pairs) <= 100
            or any(not isinstance(p, (list, tuple)) or len(p) != 2 for p in pairs)):
        raise ValueError("expected 1 to 100 pairs")
    keys = [k for pair in pairs for k in pair]
    if not all(map(_identifier, keys)) or len(set(keys)) != len(keys):
        raise ValueError("distinct pipeline IDs required")
    base, home, directory = _paths(auth_dir, home, learning_dir)
    try:
        jobs = _jobs(directory, project)
    except _ERRORS:
        jobs = {}
    evidence = _measure(jobs, pairs, tool, before_sha, after_sha)
    evidence.update(schema="0.41", source_uid_hash=_digest(source), project_uid_hash=_digest(project),
                    library_home_hash=_digest(str(home.resolve())), tool_hash=_digest(tool),
                    before_sha=before_sha, after_sha=after_sha)
    eligibility = "not_applicable"
    if evidence["verdict"] == "regressed":
        try:
            import nestra_library as library

            eligibility = _rollback_check(library, source, project, tool, before_sha, after_sha, home)
        except _ERRORS:
            eligibility = "library_unavailable"
    trial = _digest(dict(evidence, rollback=eligibility))
    root = base / "improvements"
    path = root / (trial + ".json")
    report = dict(evidence, trial_sha256=trial, rollback=eligibility)
    if authorize_rollback is None:
        try:
            _save_once(path, report)
        except FileExistsError:
            if not _reviewed(path, report):
                raise ValueError("invalid trial receipt")
        return report
    if authorize_rollback != trial or report["rollback"] != "owner_approval_required":
        raise ValueError("rollback not authorized or ineligible")
    if not _reviewed(path, report):
        raise ValueError("missing reviewed trial")
    _save_once(root / (trial + ".authorized.json"), dict(trial_sha256=trial, rollback="requested"))
    try:
        result = library.rollback(project, tool, after_sha, target_sha=before_sha, home=home)
        restored = (result["project"], result["tool"], result["sha"], result["reverted"])
        report["rollback"] = "restored" if restored == (project, tool, before_sha, after_sha) else "unconfirmed"
    except _ERRORS:
        report["rollback"] = "refused"
    _save_once(root / (trial + ".result.json"), report)
    return report


def measure(project, tool, cases, *, auth_dir=None, home=None, learning_dir=None):
    """Run a local acceptance probe against one activated Git revision. No provider calls."""
    import nestra_library as lib
    import time
    import uuid
    if not _identifier(project):
        raise ValueError("project required")
    base, home, directory = _paths(auth_dir, home, learning_dir)
    # Copy once and check against the immutable commit before invoking anything.
    binding = lib.pin(project, tool, home=home)
    sha = binding["sha"]
    package = lib._available(lib._state(home), tool, sha)
    suite = lib._read(Path(cases), 128 * 1024).decode("utf-8")
    inputs = lib._loads(suite)
    package["tests.json"] = suite
    lib._validate(package)
    scenario = _digest([tool, inputs])
    run = "measure-" + uuid.uuid4().hex
    state = base / "tool-trials" / run
    policy = "isolated-local-v1"
    host = auth.DeviceStore(base).get_node_id()
    _save_once(state / "pipeline.json", dict(pipeline_id=run, project=project, tool=tool,
               revision=sha, task_id=scenario, policy_id=policy, host=host))
    started = time.monotonic()
    passed = True
    try:
        lib._test(package)
    except lib.LibraryError:
        passed = False
    elapsed = time.monotonic() - started
    # This is one local process batch, with zero provider charges. No prompts or inputs are retained.
    snapshot = dict(pipeline_id=run, status="completed" if passed else "blocked",
                    verified=passed, elapsed_s=elapsed, calls=1, reported=1, tokens=0)
    detail = dict(role="local_acceptance", cost_usd=0, tokens=0, tool_pins={tool: sha},
                  host_hash=_digest(host), cases=len(inputs))
    learning.record_pipeline_outcome(directory, state, snapshot=snapshot, project=project,
                                     task_id=scenario, policy_id=policy, calls_detail=[detail],
                                     owner_interventions=0, provenance="measured", link_state=False)
    return dict(pipeline_id=run, scenario=scenario, sha=sha, passed=passed, elapsed_s=elapsed,
                provider_cost_usd=0, owner_interventions=0)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="nestra improvements", description=__doc__, allow_abbrev=False)
    parser.add_argument("--auth-dir", type=Path)
    parser.add_argument("--home", type=Path, help="host-private library state directory")
    parser.add_argument("--learning-dir", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    suggest = commands.add_parser("suggest", help="read-only project suggestions")
    suggest.add_argument("--project", required=True, help="stable project UID")
    measure_cmd = commands.add_parser("measure", help="Check the active tool on independent project cases")
    for arg in ("project", "tool", "cases"):
        measure_cmd.add_argument("--" + arg, required=True)
    trial = commands.add_parser("compare", help="owner-only measured comparison", allow_abbrev=False)
    for arg in ("source", "project", "tool", "before-sha", "after-sha"):
        trial.add_argument("--" + arg, required=True)
    trial.add_argument("--pair", nargs=2, action="append", required=True, dest="pairs", metavar=("BEFORE", "AFTER"))
    trial.add_argument("--authorize-rollback", metavar="TRIAL_SHA256",
                       help="explicitly authorize one rollback of the exact reviewed regression")
    kwargs = vars(parser.parse_args(argv))
    command = kwargs.pop("command")
    try:
        result = {"suggest": conversation_context, "measure": measure, "compare": compare}[command](**kwargs)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True))
        if result.get("passed") is False or result.get("status") == "unavailable" or result.get("rollback") in ("refused", "unconfirmed"):
            return 1
        return 0
    except _ERRORS:
        print(json.dumps({"error": "invalid_or_unavailable_trial", "rollback": "check_local_receipts"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
