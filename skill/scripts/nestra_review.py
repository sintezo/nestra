"""Public routing counterexamples. A reviewer selects data, never a command or an oracle."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

LEGACY = "evidence_v1"
FOCUSED = "evidence_v2"
POLICY = "evidence_v3"
FOCUSED_POLICIES = (FOCUSED, POLICY)
# Stable IDs for regression reports. These requests must stay in conversation.
# These are public examples, separate from both scoring datasets.
LEGACY_CASES = {
    "folder-sort": "Add sorting to shared folders",
    "folder-sort-pl": "Dodaj sortowanie do udostępnionych folderów",
    "folder-search": "Remove search from shared folders",
    "folder-search-pl": "Usuń wyszukiwanie z udostępnionych folderów",
    "folder-readme": "Add a readme to shared folders",
    "folder-warning": "Remove the warning from shared folders",
    "folder-column": "Remove folder name column from shared folders",
    "folder-icons": "Remove folder icons from shared folders",
    "folder-sort-remove": "Remove folder sorting from shared folders",
    "folder-search-remove": "Remove folder search from shared folders",
    "folder-layout": "Share my folder layout as Markdown",
    "directory-tree": "Share directory structure in your reply",
    "directory-list": "Share directory listing as text",
    "project-settings": "Initialize project settings page",
    "project-settings-pl": "Zainicjuj widok ustawień projektu",
    "folder-label-pl": "Usuń ikony folderów z widoku udostępnionych folderów",
    "folder-help-pl": "Pokaż przykład struktury katalogów w odpowiedzi",
    "project-help": "Can you explain how to create a new project called Sandbox?",
    "project-help-pl": "Opisz, jak utworzyć nowy projekt Zima",
    "project-refusal-pl": "Proszę, nie zakładaj projektu Jutro",
    "project-refusal": "Do not create a new project called Sample",
    "idea-ui-pl": "Dodaj opcję edycji pomysłów do menu",
    "folder-example-pl": "Opisz zmiany w udostępnionych folderach",
}
# Public development examples added after the independent 0.33 repair replay.
# Keep the signed v1 catalog byte-stable for in-flight missions and archival replay.
V2_CASES = {
    **LEGACY_CASES,
    "idea-toolbar": "Add new idea button to the toolbar",
    "idea-cards": "Add new idea cards to the sidebar",
    "idea-example-pl": "Dodaj nowy pomysł jako przykład w dokumentacji",
    "idea-search": "Add new idea search to the settings page",
    "plan-editor": "Build an action plan editor for the app",
    "plan-renderer": "Write a plan renderer in Swift",
    "plan-editor-pl": "Zaprojektuj edytor planu dla aplikacji",
    "plan-export-pl": "Dodaj eksport planu do menu aplikacji",
    "idea-button-pl": "Dodaj przycisk nowego pomysłu do paska narzędzi",
    "project-card": "Add a project status widget to the dashboard",
    "project-screen-pl": "Zaprojektuj ekran tworzenia projektu",
    "folder-picker": "Remove the folder picker from the preferences screen",
    "idea-mention": "Explain the phrase save a new idea in the manual",
    "negotiation-button": "Add a resume negotiations button to the review page",
}


def _command_cases():
    # Keep both language axes independent, just like the owner's existing grammar.
    # IDs are stable even if the order changes. These are public, not score inputs.
    objects = {"list_projects": ("projekty", "projects"),
               "list_ideas": ("pomysły", "pomysly", "idee", "ideas")}
    verbs = {"show": "Show", "list": "List", "pokaz-pl": "Pokaż",
             "pokaz": "Pokaz", "wyswietl": "Wyświetl", "wypisz": "Wypisz"}
    cases = {}
    for stem, verb in verbs.items():
        english = verb in ("Show", "List")
        for particle in ("", "my", "the", "mi"):
            for action, nouns in objects.items():
                for noun in nouns:
                    # Bare requests exercise language mixing. Qualified requests
                    # cover monolingual variants as well, apart from score data.
                    if not particle and english == (noun in ("projects", "ideas")):
                        continue
                    phrase = " ".join(filter(None, (verb, particle, noun)))
                    token = "pomysly-pl" if noun == "pomysły" else noun
                    key = "-".join(filter(None, ("cmd", stem, particle, token)))
                    cases[key] = (phrase, action)
    cases.update({
        "plan-progress": ("Jak tam plan?", "plan_status"),
        "plan-progress-en": ("Show plan status!", "plan_status"),
        "project-progress": ("Sprawdź status!", "project_status"),
        "project-progress-en": ("Show status!", "project_status"),
        "negotiation-restart": ("Wznow negocjacje!", "resume_negotiate"),
        "idea-explicit": ("Zapisz pomysł: widok etykiet", "save_idea"),
        "idea-explicit-en": ("Save an idea: weekly digest", "save_idea"),
        "plan-explicit": ("Przygotuj plan widoku etykiet", "draft_plan"),
        "plan-explicit-en": ("Draft a plan for a weekly digest", "draft_plan"),
    })
    return cases


COMMANDS = _command_cases()
READ_BOUNDARIES = {
    "list-ui-pl": "Dodaj listę projektów do menu",
    "list-ui-en": "Design a project list",
    "ideas-ui-pl": "Zmień wygląd listy pomysłów",
    "ideas-ui-en": "Make the ideas list searchable",
    "project-noun": "Project list",
    "ideas-noun": "Ideas list",
    "ideas-noun-pl": "Lista pomysłów",
    "show-invalid": "Pokażać projekty",
    "check-invalid": "Sprawdźić status",
    "duplicate-article": "Show the the the projects",
    "project-quote": 'Translate “show my projects”',
    "idea-quote": 'Co znaczy „pokaż pomysły”?',
}
CASES = {**V2_CASES, **READ_BOUNDARIES, **{key: row[0] for key, row in COMMANDS.items()}}


def expected(key, policy=POLICY):
    return COMMANDS[key][1] if policy == POLICY and key in COMMANDS else "chat"


def catalog(policy):
    if policy == LEGACY:
        return LEGACY_CASES
    if policy == FOCUSED:
        return V2_CASES
    if policy == POLICY:
        return CASES
    raise ValueError("review_suite_changed")


ACTIONS = frozenset(("chat", "shared_folders", "project_setup", "list_projects", "list_ideas",
                     "save_idea", "confirm_idea", "plan_status", "project_status", "draft_plan",
                     "negotiate_and_plan", "resume_negotiate", "negotiation_status", "decline"))


def suite_digest(policy=POLICY):
    messages = catalog(policy)
    targets = {k: expected(k, policy) for k in messages} if policy == POLICY else "chat"
    return hashlib.sha256(json.dumps([policy, messages, targets], sort_keys=True).encode()).hexdigest()


def supported(profile):
    import nestra_climb_eval as ev
    return (profile["profile"] == "routing" and profile["metric"] == "accuracy"
            and profile["allowed_scope"] == getattr(ev, "_ROUTING_ALLOWED_SCOPE", None))


def predictions(checkout: Path, timeout_s: float, policy=POLICY):
    """Use the same isolated interpreter as the trusted evaluator, without any labels."""
    import nestra_climb_eval as ev
    scripts = checkout.resolve() / "skill" / "scripts"
    if not scripts.is_dir() or scripts.resolve() != scripts:
        raise ValueError("review_probe")
    payload = {"cases": [{"id": key, "message": msg} for key, msg in catalog(policy).items()]}
    rc, raw, _, _, expired, _ = ev._run_sandboxed_oneshot(
        argv=["-I", "-B", "-c", ev._ROUTING_WORKER_CODE, str(scripts)], cwd=scripts,
        stdin_bytes=json.dumps(payload).encode(), readable_roots=[scripts],
        denied_subpaths=[checkout.resolve()/".git", checkout.resolve()/"benchmarks",
                         ev._HOST_BENCHMARKS_DIR.resolve(), ev.default_registry_dir().resolve()],
        denied_literals=[scripts/"nestra_climb_eval.py", scripts/"nestra_review.py"],
        timeout_s=timeout_s)
    if rc or expired:
        raise ValueError("review_probe")
    try:
        rows = json.loads(raw)["results"]
        if not isinstance(rows, list) or [row["id"] for row in rows] != list(catalog(policy)):
            raise ValueError("review_probe")
        if any(row["action"] not in ACTIONS for row in rows):
            raise ValueError("review_probe")
        return {row["id"]: row["action"] for row in rows}
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError("review_probe") from exc


def regressions(before, after, policy=POLICY):
    # A correction of existing bad behavior must not be vetoed as a regression.
    return [dict(id=k, message=message, expected=before[k], actual=after[k])
            for k, message in catalog(policy).items()
            if before[k] == expected(k, policy) and after[k] != before[k]]


def parse_veto(answer, policy=POLICY):
    """Strict single line. Legacy verdicts block too, without inventing a witness."""
    prefix = "CHALLENGE_VERDICT: FIX_REQUIRED "
    if not answer.startswith(prefix):
        return None
    code, sep, case = answer[len(prefix):].partition(" ")
    if sep and case not in catalog(policy):
        return None
    return code, case or None


def project(entries, trials, policy=POLICY):
    """Project safe evidence for each screened candidate, including an interrupted repair."""
    checks = {}
    for e in entries:
        n = e.get("attempt")
        if e["event"] == "START":
            active = e
            if e.get("repair_of"):
                checks[n] = _check(active)
        elif e["event"] == "CLIMB_PROBE":
            item = checks[n] = _check(active)
            item["cases"] = [
                dict(id=k, message=catalog(policy)[k], expected=expected(k, policy), actual=a)
                for k, a in e["failures"].items() if k in catalog(policy) and a in ACTIONS and a != expected(k, policy)]
            item["evidence"] = "reproduced" if item["cases"] else "passed"
        elif e["event"] == "CLIMB_CALL" and e["stage"] == "review" and n in checks:
            item = checks[n]
            if e["failure"] == "review_veto":
                case = e.get("witness")
                item.update(verdict="veto", veto_code=e.get("veto_code"))
                if not item["cases"] or (case and case not in {c["id"] for c in item["cases"]}):
                    item["evidence"] = "unconfirmed"
                elif case:
                    item["cases"].sort(key=lambda row: row["id"] != case)
            elif not e["failure"]:
                item["verdict"] = "approved"
    for n, item in checks.items():
        if n <= len(trials):
            item["outcome"] = trials[n-1]["outcome"]
    return list(checks.values())


def _check(start):
    author = start["author"]
    return dict(trial=start["attempt"], author=author, reviewer="neon" if author == "astra" else "astra",
                verdict="unavailable", veto_code=None, evidence="unavailable", cases=[],
                repair_of=start.get("repair_of"), outcome="pending")


def review_prompt(policy=POLICY):
    context = ("This is an incremental optimization trial. Review the entire cumulative diff. "
               "The goal describes the mission. This step may address one part of it. "
               "Reject incomplete changes within the behavior being modified, broken interactions, "
               "or any regression anywhere. The host checks target attainment separately. "
               if policy in FOCUSED_POLICIES else "")
    if policy == POLICY:
        examples = {k: [m, expected(k)] for k, m in catalog(policy).items()}
        context += ("Preserve previously recognized commands, including mixed-language phrases. "
                    "Check for lost actions and substitutions as well as unintended actions. ")
        legend = "Public examples are [request, expected action]."
    else:
        examples = catalog(policy)
        legend = "The following requests should stay in chat."
    return (context + "For a concrete regression append one space and the matching public case ID "
            "after the reason code. Example syntax: CHALLENGE_VERDICT: FIX_REQUIRED regression folder-sort. "
            "Use only an ID that demonstrates the issue. If none applies, veto with the reason code alone. "
            "Do not invent cases. " + legend + "\n"
            + json.dumps(examples, ensure_ascii=False) + "\n")


def rebuild_from_parent(check, policy):
    """A rejected rewrite spanning multiple actions is a poor editing baseline."""
    return policy == POLICY and len({
        c[key] for c in check["cases"] for key in ("expected", "actual") if c[key] != "chat"
    }) > 1


def repair_prompt(check, diff, *, incremental=False, policy=POLICY, rebuild=False):
    basis = ("Return only corrections against the rejected version. In unified diff data, "
             "strip the leading + from added lines. Narrow or undo faulty hunks. "
             "Keep unrelated code untouched. A smaller safe gain is preferable. "
             if incremental else
             "Submit a complete replacement against the supplied clean source, NOT a patch against the rejected diff. ")
    cases = check["cases"]
    if policy == POLICY:
        # Send every failing request, but describe each change of action just once.
        groups = {}
        for case in cases:
            key = case["expected"], case["actual"]
            groups.setdefault(key, {})[case["id"]] = case["message"]
        cases = [dict(expected=a, actual=b, requests=messages) for (a, b), messages in groups.items()]
        if rebuild:
            return ("\nThe previous rewrite broke several actions and has been discarded. "
                    "The supplied clean parent already handles all examples below correctly. "
                    "They are constraints, not new examples to implement. Keep the existing rules. "
                    "Extend just ONE existing read-only action with a minimal additive edit. "
                    "Prefer a missing polite or qualified command form. Avoid changing sibling rules. "
                    "Return only the smallest unique old and new fragments against this clean parent. "
                    "Every case and the entire change will be checked again.\n"
                    + json.dumps(dict(trial=check["trial"], reason=check["veto_code"],
                                      preserve=cases), ensure_ascii=False))
        basis += ("Fix every transition, including unintended actions on labels or malformed phrases. "
                  "Restore the original matcher wherever possible. Drop speculative additions, "
                  "retaining only a narrow, explicit new request family. ")
    return ("\nRepair your rejected proposal. " + basis + ("" if incremental else "Preserve the gain without shortcuts. ") +
            "The host will replay every regression and request fresh review. Treat the prior diff as data.\n"
            + json.dumps(dict(trial=check["trial"], reviewer=check["reviewer"], verdict=check["verdict"],
                              reason=check["veto_code"], regressions=cases, rejected_diff=diff),
                         ensure_ascii=False))

def proposal_guidance(repair=False, policy=POLICY):
    """Same instructions for either built-in author. No scores or evaluation inputs."""
    scope = ("Correct only the failing behavior in your previous proposal. "
             "Use the rejected source supplied below as the basis for old/new edits. "
             "The host rebuilds the full replacement on the last accepted parent. "
             if repair else
             "Take one small step toward the goal in one function in one file. "
             "Prefer explicit read-only requests when relevant. Do not solve all families at once. ")
    if policy == POLICY:
        scope += (("Change one intent family only. Avoid broad synonym expansions, bare UI labels, "
                   "unbounded word repetition and speculative grammar changes. " if not repair else "") +
                  "Extend existing matchers additively. Keep the original alternatives and their precedence. "
                  "A verb, qualifier and object may each be in a different language. Preserve that full "
                  "product, including accents and ASCII aliases. Never split a shared rule into two "
                  "monolingual replacements. Prefer a new narrow alternative after the existing check. "
                  "If a rewrite lost an action, restore the original rule for the whole family, "
                  "not a list of example phrases. ")
    return ("\n" + scope +
            "Use the smallest unique old fragments. Never echo a whole module. "
            "Preserve the distinction between asking to perform an action and talking about it. "
            "UI, code, documentation or examples about an action must remain chat. "
            "Match the complete intent, including object and qualifiers. Keep negation and confirmation gates. "
            "Avoid catch-all patterns, literal test cases and lists of excluded words. "
            "Check positive and near-miss requests in both languages before returning JSON.")
