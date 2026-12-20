"""Adaptive development experiments. Never consult a holdout or execute scoped code."""
from __future__ import annotations

import ast
import json
import re
from collections import Counter
from urllib.request import build_opener, HTTPRedirectHandler

POLICY = "adaptive_v1"

# Closed vocabulary. No arbitrary model text, source, paths or reviewer rationale
# belongs in the journal projection or in a subsequent mission's plan.
METHODS = {
    "parsing": ("Equivalent inputs may reach different representations. Normalize once at the input boundary.",
                "Równoważne dane mogą mieć różne reprezentacje. Ujednolić je na wejściu."),
    "validation": ("A valid match may be accepted in the wrong context. Separate recognition from eligibility.",
                   "Dopasowanie może być poprawne w złym kontekście. Oddzielić rozpoznanie od decyzji."),
    "ordering": ("An earlier decision may hide a valid result. Trace precedence at the caller.",
                 "Wcześniejsza decyzja może zasłaniać poprawny wynik. Sprawdzić kolejność u wywołującego."),
    "algorithm": ("The current representation may limit progress. Test a different decomposition or data structure.",
                  "Obecna reprezentacja może ograniczać wynik. Sprawdzić inny podział problemu lub strukturę danych."),
    "batching": ("Repeated calls may dominate the cost. Move invariant work outside the loop.",
                 "Koszt mogą powodować powtórne wywołania. Wynieść stałą pracę poza pętlę."),
    "allocation": ("Intermediate copies may dominate the cost. Test a single pass.",
                   "Koszt mogą powodować kopie pośrednie. Sprawdzić przetwarzanie w jednym przebiegu."),
    "cache": ("Duplicate computations may dominate the cost. Reuse a result within one request.",
              "Koszt mogą powodować te same obliczenia. Wykorzystać wynik ponownie w obrębie żądania."),
}
SIGNALS = {
    "noise": ("No consistent gain", "Brak wyraźnej poprawy"),
    "regression": ("Worse metric", "Gorszy wynik"),
    "guard": ("Failed a check", "Niezaliczona kontrola"),
    "challenge": ("Reviewer objection", "Sprzeciw recenzenta"),
    "route_loss": ("Existing action lost", "Utracono obsługę polecenia"),
    "false_action": ("Conversation treated as an action", "Rozmowa rozpoznana jako polecenie"),
    "duplicate": ("Repeated implementation", "Powtórzona implementacja"),
    "pace": ("Last gain insufficient at this pace", "Ostatni zysk przy tym tempie nie wystarczy"),
}
SOURCES = {
    "vns": "https://www.sciencedirect.com/science/article/pii/S0377221700001004",
    "checklist": "https://aclanthology.org/2020.acl-main.442/",
}


def measured(trial):
    # A guard can fail during execution without returning a numerical score.
    # Skipped proposals cost a slot but say nothing about the implementation.
    return (trial["outcome"] not in ("infra", "interrupted")
            and trial["hypothesis"] not in ("Repeated strategy", "Repeated implementation"))


def observation(trial, cases):
    if any(c["expected"] != "chat" for c in cases):
        return "route_loss"
    if cases:
        return "false_action"
    return trial["outcome"] if trial["outcome"] in SIGNALS else None


def observations(view, hypotheses):
    cases = {c["trial"]: c["cases"] for c in view.get("review_checks", [])}
    names = {label: key for key, label in hypotheses.items()}
    for t in view["trials"]:
        if not measured(t):
            continue
        yield t, names.get(t["hypothesis"], "other"), observation(t, cases.get(t["trial"], []))


def decide(view, spec, hypotheses, n, repair):
    """Choose a new direction before spending a slot. No new call or patience reset."""
    history = list(observations(view, hypotheses))
    prior = spec.get("prior_misses", [])
    if not history and not prior:
        return None
    imported = Counter()
    for item in prior:
        imported[item["strategy"]] += item["count"]
    # A previous mission is only a tie breaker. Give every untried approach
    # priority over the current streak, even with very large historical counts.
    blocked = Counter()
    streak = set()
    for _, strategy, signal in history:
        if signal:
            blocked[strategy] += 1
            streak.add(strategy)
        else:
            streak.clear()
    gap = abs(spec["target"] - view["best"])
    if history:
        last, strategy, signal = history[-1]
        if not signal:
            if last["gain"] * (spec["max_trials"] - n + 1) >= gap:
                return None
            signal = "pace"
            streak.add(strategy)
    else:
        signal = max(prior, key=lambda x: x["count"])["signal"]
    if spec["unit"] == "ms" or spec["sampling"] == "paired_ab":
        methods = ["batching", "algorithm", "allocation", "cache", "ordering"]
    elif signal in ("guard", "challenge", "false_action"):
        methods = ["validation", "ordering", "parsing", "algorithm"]
    elif spec.get("review_policy") or spec["metric"] == "accuracy":
        methods = ["parsing", "ordering", "validation", "algorithm"]
    else:
        methods = ["algorithm", "ordering", "validation", "parsing"]
    # Count the actual declared method once, never an unused recommendation.
    recent = history[-1][1] if history else None
    references = spec.get("research_refs", {})
    matched = {method for key, (method, _, _) in TECHNIQUES.items() if key in references}
    ranked = sorted(methods, key=lambda key: (key == recent, key in streak, blocked[key],
                                              imported[key], key not in matched))
    avoid = (streak | set(blocked) | set(imported)) - set(ranked[:2])
    techniques = [key for key, (method, _, _) in TECHNIQUES.items()
                  if key in references and method in ranked[:2]]
    return dict(trial=n, signal=signal, direction=ranked[0], alternative=ranked[1], techniques=techniques,
                avoid=sorted(avoid), recent=sorted(streak),
                mode="repair" if repair else "pivot", prior=sum(x["count"] for x in prior),
                reference="checklist" if spec.get("review_policy") else "vns",
                threshold=max(spec["min_delta"], spec["noise_floor"]), gap=gap)


def research(sources, changed, experiment, *, anchors=()):
    """Inspect scoped definitions and neighbors. Identifiers remain local to the proposal."""
    definitions = []
    focus = {(path, start) for path, start, _ in anchors}
    for path, text in sources.items():
        if not path.endswith(".py"):
            continue
        try:
            module = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            continue
        lines = text.splitlines(keepends=True)
        for obj in module.body:
            for fn in obj.body if isinstance(obj, ast.ClassDef) else [obj]:
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                calls = set()
                loops = False
                for node in ast.walk(fn):
                    if isinstance(node, ast.Call):
                        calls.add(getattr(node.func, "id", getattr(node.func, "attr", "")))
                    if isinstance(node, (ast.For, ast.While, ast.comprehension)):
                        loops = True
                start = min([fn.lineno] + [d.lineno for d in fn.decorator_list])
                touched = any(start <= line <= fn.end_lineno for line in changed.get(path, ()))
                definitions.append((fn.name, calls, loops, touched,
                                    (path, start, "".join(lines[start-1:fn.end_lineno]))))
    seeds = [(name, calls) for name, calls, _, hit, block in definitions if hit or block[:2] in focus]
    touched = {name for name, _ in seeds}
    dependencies = set().union(*(calls for _, calls in seeds))
    neighbors, original, hints = [], [], []
    for name, calls, loops, hit, block in definitions:
        if hit:
            original.append(block)
        elif block[:2] in focus:
            continue
        elif name in dependencies or calls & touched:
            neighbors.append(block)
        elif focus:
            continue
        elif ((loops and experiment["direction"] in ("batching", "allocation", "cache"))
              or (experiment["direction"] == "parsing" and calls & {"strip", "lower", "casefold", "split", "sub"})
              or (experiment["direction"] == "validation" and calls & {"match", "fullmatch", "search", "is_valid"})):
            hints.append(block)
    experiment.update(touched=len(original), neighbors=len(neighbors), related=len(hints))
    # Prefer the caller hypothesis when an actual call site was discovered
    # and there's no local evidence for the proposed low-level mechanism.
    if (neighbors and not hints and experiment["alternative"] == "ordering"
            and experiment["signal"] == "noise" and "ordering" not in experiment.get("recent", ())):
        experiment["direction"], experiment["alternative"] = experiment["alternative"], experiment["direction"]
    return list(anchors) + neighbors[:6] + original[:4] + hints[:6]


def changed_lines(diff, *, accepted=False):
    # git diff -U0 --no-renames against the last parent (never load a rejected tree).
    result = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("--- a/"):
            path = line[6:]
        elif path and (match := re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)):
            # An accepted patch is already in the current AST. A discarded
            # candidate is inspected using coordinates on its unchanged parent.
            result.setdefault(path, set()).add(max(1, int(match[2 if accepted else 1])))
    return result


def prompt(item):
    method, rival = item["direction"], item["alternative"]
    ideas = " ".join(TECHNIQUES[key][2] for key in item["techniques"])
    return ("\nDevelopment experiment. Treat both hypotheses as uncertain. "
            + json.dumps({**item, "observation": SIGNALS[item["signal"]][0]})
            + f"\nPrimary ({method}): {METHODS[method][0]} Rival ({rival}): {METHODS[rival][0]} "
            + ("Use the public failures to guide the mandatory correction. Respect its exact scope and base. "
               if item["mode"] == "repair" else
               "Compare the mechanisms against the scoped code, including relevant callers or dependencies. "
               "Test the primary if applicable, otherwise the rival. Use its strategy ID. "
               "Do not repeat a failed edit or just relabel it. ")
            + ("Contrast equivalent inputs with nearby counterexamples. " if item["reference"] == "checklist"
               else "Change the kind of transformation rather than tuning the last change. ")
            + (f"Literature leads to test, not verified claims: {ideas} " if ideas else "")
            + "Predict at least the threshold gain with all guards passing. Return only the specified edit JSON.")


def summary(item, polish=False):
    lang = int(polish)
    outcome = {"pending": ("pending", "w toku"), "gain": ("dev gain", "zysk roboczy"),
               "miss": ("not confirmed", "brak potwierdzenia"), "duplicate": ("duplicate skipped", "pominięto kopię"),
               "unknown": ("inconclusive", "brak rozstrzygnięcia")}[item["result"]][lang]
    label = "Hipoteza" if polish else "Hypothesis"
    chosen = item.get("strategy")
    direction = item["direction"]
    if chosen == item["alternative"]:
        direction = chosen
    elif chosen and chosen != direction and item["result"] in ("gain", "miss"):
        label = "Zaproponowana hipoteza" if polish else "Suggested hypothesis"
        outcome = ("Inna metoda autora · " if polish else "Different author strategy · ") + outcome
    return (f'#{item["trial"]} · {SIGNALS[item["signal"]][lang]} · {label} · '
            f'{METHODS[direction][lang]} · {outcome}')


def project(entries, trials, hypotheses):
    """Project the chosen experiment, never infer what the author actually tried from the plan."""
    labels = {label: key for key, label in hypotheses.items()}
    for entry in entries:
        if entry["event"] != "START" or "experiment" not in entry:
            continue
        n = entry["attempt"]
        data = entry["experiment"]
        if not isinstance(data, dict):
            continue
        numeric = ("threshold", "gap", "prior", "touched", "neighbors", "related")
        if not (all(type(data.get(k)) in (int, float) for k in numeric)
                and all(isinstance(data.get(k), str) for k in ("signal", "direction", "alternative", "reference"))
                and isinstance(data.get("techniques"), list)
                and data.get("signal") in SIGNALS and data.get("direction") in METHODS
                and data.get("alternative") in METHODS and data.get("reference") in SOURCES
                and data.get("mode") in ("pivot", "repair")):
            continue
        item = {key: data[key] for key in ("signal", "direction", "alternative", "reference", "mode")}
        item.update({k: data[k] for k in numeric})
        item.update(trial=n, result="pending", techniques=[k for k in TECHNIQUES if k in data.get("techniques", [])])
        if n <= len(trials):
            trial = trials[n-1]
            strategy = labels.get(trial["hypothesis"], "other")
            result = "miss"
            if trial["hypothesis"] == "Repeated implementation":
                result = "duplicate"
            elif trial["outcome"] in ("interrupted", "infra") or trial["hypothesis"] == "Repeated strategy":
                result = "unknown"
            elif trial["outcome"] == "kept":
                result = "gain"
            item["result"] = result
            if measured(trial):
                item["strategy"] = strategy
        yield item


def retrospective(view, spec, hypotheses):
    """Report untested directions even if a veto or the last slot ended search."""
    history = list(observations(view, hypotheses))
    if not history:
        return None
    last, _, signal = history[-1]
    if not signal:
        return None
    idea = decide(view, spec, hypotheses, len(view["trials"])+1, False)
    return dict(after=last["trial"], signal=signal, direction=idea["direction"],
                alternative=idea["alternative"], misses=sum(bool(row[2]) for row in history))


def next_study(lesson, polish=False):
    lang = int(polish)
    title = ("Kierunki do zbadania w nowym planie" if polish else "Untested directions for a new plan")
    return (f'{title} · #{lesson["after"]} · {SIGNALS[lesson["signal"]][lang]}. '
            f'{METHODS[lesson["direction"]][lang]} {METHODS[lesson["alternative"]][lang]}')


# Only the drafter can explicitly fetch a bibliography. The search worker
# never receives raw remote text, URLs, credentials or a network capability.
TOPICS = {
    "routing": "natural language intent classification multilingual slot filling",
    "speed": "software performance optimization batching caching memory allocation",
    "general": "automated program repair search space test validation",
}
TECHNIQUES = {
    "slots": ("parsing", r"slot filling", "Separate action, object and qualifiers into typed slots. "
              "Compose the result only when all required slots agree. Keep the existing fallback."),
    "joint": ("validation", r"joint intent", "Check the proposed intent against its extracted arguments "
              "before selecting it. Keep ambiguous requests undecided."),
    "reuse": ("cache", r"caching", "Find duplicate transformations of the same immutable input. "
              "Share their result within this request only."),
    "batch": ("batching", r"batching", "Group adjacent independent operations and preserve stable output ordering."),
    "copies": ("allocation", r"allocation", "Trace the largest temporary buffers. Test a bounded streaming pass."),
    "neighborhood": ("algorithm", r"search space", "Search sibling implementations of the same operation. "
                     "Transfer an invariant or representation instead of tuning the existing condition."),
    "contrast": ("validation", r"test cases", "Contrast a valid input with a minimally different invalid one. "
                 "Find the missing decision boundary, without introducing example-specific rules."),
}
DOI = re.compile(r"10\.[0-9]{4,9}/[A-Za-z0-9._():-]{1,120}")


def bibliography(spec):
    """Fixed public query, no repository terms. Only keep typed topic matches and citations."""
    from urllib.parse import urlencode
    from urllib.error import URLError
    from http.client import HTTPException

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    topic = ("routing" if spec.get("review_policy") else
             "speed" if spec["unit"] == "ms" else "general")
    query = urlencode({"query.title": TOPICS[topic], "rows": 5, "select": "DOI,title,abstract"})
    try:
        with build_opener(NoRedirect()).open("https://api.crossref.org/works?" + query, timeout=10) as response:
            payload = response.read(128001)
        if len(payload) > 128000:
            raise ValueError
        items = json.loads(payload)["message"]["items"]
        if not isinstance(items, list):
            raise ValueError
    except (OSError, URLError, HTTPException, KeyError, ValueError, TypeError, RecursionError):
        raise ValueError("research_unavailable") from None
    references = {}
    for item in items[:5]:
        if not isinstance(item, dict):
            continue
        doi = item.get("DOI")
        if not isinstance(doi, str) or not DOI.fullmatch(doi):
            continue
        words = " ".join(str(item.get(k, "")) for k in ("title", "abstract")).casefold()
        for key, (_, pattern, _) in TECHNIQUES.items():
            if re.search(pattern, words):
                references.setdefault(key, doi)
    if not references:
        raise ValueError("research_no_matches")
    return references
