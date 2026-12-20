#!/usr/bin/env python3
"""Deterministic PL/EN hill-climbing chat compiler, refinements, calibration offers, and status formatting.

Security invariants:
- Purely deterministic host-side parsing and formatting (never relies on LLM prose to authorize or mutate).
- Lazy-imports `nestra_climb` so ordinary Nestra deployments remain decoupled when the engine is absent.
- Chat NEVER invokes `hc.control(...)`, approves drafts, or mutates worktrees. Control requests only attach
  a host-generated `climb_control` directive so iPhone / Mission Control can collect explicit owner confirmation.
- Negated requests (`nie uruchamiaj`, `don't optimize`, `nie wstrzymuj`, `don't cancel`) and explanatory
  questions (`jak działa optymalizacja?`, `how does hill climbing work?`) never trigger drafts or controls.
"""

from __future__ import annotations

import importlib
import re
from typing import Any

import nestra_agent_tools as nat
import nestra_run as nr

VALID_CLIMB_CONTROL_ACTIONS = frozenset({"pause", "resume", "finish", "cancel", "keep", "discard"})

_DEFAULT_WALL_S = 1800
_MIN_WALL_S = 60
_MAX_WALL_S = 14400
_DEFAULT_MAX_TRIALS = 8
_MIN_MAX_TRIALS = 1
_MAX_MAX_TRIALS = 50

_EXPLAIN_QUESTION_RE = re.compile(
    r"(?:^\s*(?:jak\s+dzia[łl]a|co\s+to\s+(?:jest|s[ąa])|na\s+czym\s+polega|czym\s+jest|"
    r"wyja[sś]nij|opisz|how\s+does|what\s+is|what\s+are|explain\s+how|describe\s+how)\b|"
    r"\b(?:jak\s+dzia[łl]a\s+(?:optymalizacj\w*|hill[\s-]?climb\w*|pauz\w*|wstrzyman\w*|anulowan\w*)|"
    r"how\s+does\s+(?:hill[\s-]?climb\w*|optimiz\w*|paus\w*|cancel\w*)\s+work)\b)",
    re.IGNORECASE,
)

_EXPLICIT_CLIMB_RE = re.compile(
    r"(?:\bhill[\s-]?climb(?:ing)?\b|"
    r"\b(?:uruchom|odpal|zacznij|rozpocznij|przygotuj|stw[oó]rz|zr[oó]b|zaproponuj)\s+"
    r"(?:(?:mi|nam|now[ąa]|ten|t[ęe])\s+){0,2}(?:plan\s+)?(?:optymalizacj[ęei]|hill[\s-]?climb\w*)\b|"
    r"\b(?:start|run|launch|draft|prepare|create|propose)\s+"
    r"(?:(?:a|an|the|new)\s+){0,2}(?:hill[\s-]?climb\w*|optimiz\w*(?:\s+(?:plan|run|loop|mission))?)\b|"
    r"\b(?:zoptymalizuj|optymalizuj|optimize|optimise)\b)",
    re.IGNORECASE,
)

_SPEED_IMPERATIVE_RE = re.compile(
    r"\b(?:przyspiesz\w*|skr[oó][ćc]\s+(?:zimn\w*\s+start\w*|czas|otwierani\w*|ładowani\w*|ladowani\w*|odpowied[zź]\w*|start\w*)|"
    r"(?:zmniejsz\w*|obni[zż])\s+(?:czas|op[oó][zź]nieni\w*|p95)|"
    r"speed\s+up|make\s+\S+(?:\s+\S+){0,5}\s+faster|"
    r"(?:reduce|lower|cut|decrease)\s+(?:the\s+)?(?:(?:(?:chat|charts?|cold start|app launch|startup)\s+)?p95|latency|response\s+time|load(?:ing)?\s+time|opening\s+time|startup\s+time|runtime))\b",
    re.IGNORECASE,
)

_METRIC_IMPERATIVE_RE = re.compile(
    r"\b(?:popraw\w*|zwi[ęe]ksz\w*|podnie[sś]\w*|improve|increase|boost|raise)\s+"
    r"(?:(?:\S+\s+){0,4}?(?:dok[łl]adno[sś]\w*|trafno[sś]\w*|celno[sś]\w*|skuteczno[sś]\w*|"
    r"accuracy|routing\w*|precision|recall|f1|p95|latency|op[oó][zź]nieni\w*))\b",
    re.IGNORECASE,
)

_EXPLICIT_PROFILE_RE = re.compile(
    r"\b(?:profil(?:u|em|owi)?|profile)\s*(?:[:=]|na|to)?\s*['\"`]?(routing|latency|app_start|app_chat|app_chart|app_latency)['\"`]?\b",
    re.IGNORECASE,
)

_ROUTING_PROFILE_RE = re.compile(
    r"\b(?:routing\w*|klasyfikacj\w*|rozpoznawani\w*\s+akcj\w*|chat\s+routing|intent\s+routing)\b",
    re.IGNORECASE,
)

_LATENCY_PROFILE_RE = re.compile(
    r"\b(?:przyspiesz\w*|szybko[sś]\w*|op[oó][zź]nieni\w*|latenc\w*|speed\s+up|faster|"
    r"response\s+time|load(?:ing)?\s+time|opening\s+time|startup\s+time|"
    r"czas\w*\s+(?:otwierania|odpowiedzi|[łl]adowania|startu|wykonania)|"
    r"p95|ms|milisekund\w*|milliseconds?)\b",
    re.IGNORECASE,
)

_MINUTES_RE = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*(?:minut(?:y|ach|ami|om|ę|e)?|min\.?|minutes?|mins?)\b",
    re.IGNORECASE,
)
_HOURS_RE = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*(?:godzin(?:y|ach|ami|om|ę|e)?|godz\.?|hours?|hrs?)\b",
    re.IGNORECASE,
)
_BUDGET_SECONDS_RE = re.compile(
    r"\b(?:bud[zż]et|budget|limit\s+czasu|wall_s|przez|for)\s*[:=]?\s*(\d+)\s*(?:s|sec(?:onds?)?|sek(?:und[yae]?)?)\b",
    re.IGNORECASE,
)
_TRIALS_RE = re.compile(
    r"\b(?:(?:maks(?:ymalnie)?\.?|max\.?|limit|do|up\s+to|at\s+most|tylko|only)\s+)?(\d+)\s*"
    r"(?:pr[oó]b(?:y|ach|ami|om|ę|e)?|eksperyment(?:[oó]w|y|ach)?|trials?|attempts?|iterations?)\b",
    re.IGNORECASE,
)
_TARGET_PERCENT_RE = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*(?:%|(?:procent(?:ach|y|[oó]w)?|percent)\b)",
    re.IGNORECASE,
)
_TARGET_MS_RE = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*(?:ms|milisekund\w*|milliseconds?)\b",
    re.IGNORECASE,
)
_TARGET_SEC_RE = re.compile(
    r"\b(?:do|poni[zż]ej|to|below|under|cel|target|<=|≤)\s*(\d+(?:[.,]\d+)?)\s*(?:s|sec(?:onds?)?|sek(?:und[yae]?)?)\b",
    re.IGNORECASE,
)
_TARGET_GENERIC_RE = re.compile(
    r"\b(?:cel|target)\s*(?:<=|>=|≤|≥|=|:|na|to|do)?\s*(\d+(?:[.,]\d+)?)\b"
    r"(?!\s*(?:min|minut|godz|hour|hr|pr[oó]b|trial|attempt|eksperyment))",
    re.IGNORECASE,
)

_REFINEMENT_MARKER_RE = re.compile(
    r"\b(?:daj|zmie[nń]|ustaw|skr[oó][ćc]|wyd[łl]u[zż]|zwi[ęe]ksz|zmniejsz|obni[zż]|podnie[sś]|"
    r"tylko|limit|cel|profil|u[zż]yj|maks|max|pr[oó]b|minut|min|godz|ms|%|"
    r"give|make|set|change|update|revise|only|target|profile|use|reduce|increase|bump|lower|cut|extend|trials?|minutes?)\b",
    re.IGNORECASE,
)

_ORDINAL_MAP: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"\b(?:pierwsz\w*|first|1st)\b", re.IGNORECASE), 1),
    (re.compile(r"\b(?:drug\w*|second|2nd)\b", re.IGNORECASE), 2),
    (re.compile(r"\b(?:trzeci\w*|third|3rd)\b", re.IGNORECASE), 3),
    (re.compile(r"\b(?:czwart\w*|fourth|4th)\b", re.IGNORECASE), 4),
    (re.compile(r"\b(?:pi[ąa]t\w*|fifth|5th)\b", re.IGNORECASE), 5),
    (re.compile(r"\b(?:sz[oó]st\w*|sixth|6th)\b", re.IGNORECASE), 6),
    (re.compile(r"\b(?:si[oó]dm\w*|seventh|7th)\b", re.IGNORECASE), 7),
    (re.compile(r"\b(?:[oó]sm\w*|eighth|8th)\b", re.IGNORECASE), 8),
    (re.compile(r"\b(?:dziewi[ąa]t\w*|ninth|9th)\b", re.IGNORECASE), 9),
    (re.compile(r"\b(?:dziesi[ąa]t\w*|tenth|10th)\b", re.IGNORECASE), 10),
)

_TRIAL_NUMBER_RE = re.compile(
    r"\b(?:pr[oó]b[ęeyaio]?\w*|zmian[ęeyaio]?\w*|trial|attempt|change|iteration)\s*#?\s*(\d{1,3})\b|"
    r"#(\d{1,3})\b",
    re.IGNORECASE,
)
_TRIAL_TOPIC_RE = re.compile(
    r"\b(?:pr[oó]b\w*|zmian\w*|trial\w*|attempt\w*|change\w*|odrzuc\w*|odpad\w*|reject\w*|dlaczego|czemu|why|wyja[sś]nij|explain|poka[zż]|show|co\s+si[ęe]\s+sta[łl]o|what\s+happened)\b",
    re.IGNORECASE,
)
_AUTHOR_ASTRA_RE = re.compile(r"\bastr(?:a|y|ze|ę|e|ą|o)?\b", re.IGNORECASE)
_AUTHOR_NEON_RE = re.compile(r"\bneon(?:a|owi|em|ie|u)?\b", re.IGNORECASE)
_AUTHOR_QUERY_RE = re.compile(
    r"\b(?:pr[oó]b\w*|wynik\w*|wk[łl]ad\w*|stat\w*|zrobi[łl]\w*|radzi\w*|poka[zż]\w*|ile|"
    r"trial\w*|attempt\w*|result\w*|gain\w*|stat\w*|show|how\s+is|doing|did)\b",
    re.IGNORECASE,
)
_STATUS_QUERY_RE = re.compile(
    r"(?:^\s*(?:jak\s+idzie|jak\s+tam|i\s+jak\s+tam|co\s+s[łl]ycha[ćc]|jaki\s+(?:jest\s+)?post[ęe]p|"
    r"how(?:'s|’s|\s+is)\s+it\s+going|how\s+are\s+(?:they|the\s+agents)\s+doing|what(?:'s|’s|\s+is)\s+the\s+progress|any\s+update)\b|"
    r"\b(?:jak\s+idzie\s+(?:optymalizacj\w*|misj\w*|climb\w*)|"
    r"(?:status|stan|post[ęe]p|wyniki)\s+(?:optymalizacj\w*|misj\w*|hill[\s-]?climb\w*|climb\w*)|"
    r"(?:climb|optimization|hill[\s-]?climb)\s+(?:status|progress|results?)|"
    r"jak\s+(?:sobie\s+)?radz[ąa]\s+agenci|how\s+are\s+(?:the\s+)?agents\s+doing|"
    r"poka[zż]\s+(?:stan|status|post[ęe]p|wyniki|wykres|pr[oó]by)|"
    r"show\s+(?:status|progress|results?|chart|trials?))\b)",
    re.IGNORECASE,
)
_CALIBRATION_OPT_IN_RE = re.compile(
    r"^(?:tak|yes|ok|okay|jasne|pewnie|dawaj|lecimy|zgoda|sure|go\s+ahead|"
    r"(?:tak[, ]+)?(?:przygotuj|zr[oó]b|stw[oó]rz)\s+(?:mi\s+)?(?:ten\s+)?pomiar|"
    r"(?:yes[, ]+)?(?:prepare|create|draft)\s+(?:the\s+)?(?:measurement|calibration)(?:\s+(?:plan|draft))?)[.!]?$",
    re.IGNORECASE,
)


def load_climb_engine() -> Any | None:
    """Lazily import the host hill-climbing engine (`nestra_climb`), returning None if unavailable."""
    try:
        return importlib.import_module("nestra_climb")
    except ImportError:
        return None


def _parse_float(raw: str) -> float | None:
    try:
        return float(raw.replace(",", "."))
    except ValueError:
        return None


def _clamp_int(val: int, low: int, high: int) -> int:
    return max(low, min(high, val))


def _context_policy(text):
    """Match a context instruction, never infer a policy from the metric or project name."""
    for policy, adjectives in (
        ("compact", r"compact|short|kr[oó]tki|zwi[eę]z[lł]y|oszcz[eę]dny|kompaktowy"),
        ("full", r"full|pe[lł]ny"),
        ("balanced", r"balanced|zr[oó]wnowa[zż]ony|standardowy"),
    ):
        if re.search(rf"\b(?:(?:{adjectives}) (?:context|kontekst)|(?:context(?: policy)?|kontekst)[: ]+{policy})\b", text, re.I):
            return policy
    return None


def extract_climb_params(text: str) -> dict[str, Any]:
    """Deterministically extract optional climb parameters (wall_s, target, profile, max_trials) from PL/EN text."""
    raw = (text or "").strip()
    wall_s: int | None = None
    m_min = _MINUTES_RE.search(raw)
    if m_min:
        val = _parse_float(m_min.group(1))
        if val is not None and val > 0:
            wall_s = _clamp_int(int(round(val * 60)), _MIN_WALL_S, _MAX_WALL_S)
    if wall_s is None:
        m_hr = _HOURS_RE.search(raw)
        if m_hr:
            val = _parse_float(m_hr.group(1))
            if val is not None and val > 0:
                wall_s = _clamp_int(int(round(val * 3600)), _MIN_WALL_S, _MAX_WALL_S)
    if wall_s is None:
        m_sec = _BUDGET_SECONDS_RE.search(raw)
        if m_sec:
            val = _parse_float(m_sec.group(1))
            if val is not None and val > 0:
                wall_s = _clamp_int(int(round(val)), _MIN_WALL_S, _MAX_WALL_S)

    max_trials: int | None = None
    m_trials = _TRIALS_RE.search(raw)
    if m_trials:
        try:
            max_trials = _clamp_int(int(m_trials.group(1)), _MIN_MAX_TRIALS, _MAX_MAX_TRIALS)
        except ValueError:
            max_trials = None

    target: float | None = None
    target_unit: str | None = None
    m_pct = _TARGET_PERCENT_RE.search(raw)
    m_ms = _TARGET_MS_RE.search(raw)
    m_tsec = _TARGET_SEC_RE.search(raw)
    if m_ms:
        target = _parse_float(m_ms.group(1))
        target_unit = "ms"
    elif m_pct:
        target = _parse_float(m_pct.group(1))
        target_unit = "%"
    elif m_tsec:
        val = _parse_float(m_tsec.group(1))
        if val is not None and 0 < val <= 60:
            target = round(val * 1000.0, 3)
            target_unit = "ms"
    else:
        m_gen = _TARGET_GENERIC_RE.search(raw)
        if m_gen:
            target = _parse_float(m_gen.group(1))

    profile: str | None = None
    m_prof = _EXPLICIT_PROFILE_RE.search(raw)
    if m_prof:
        profile = m_prof.group(1).lower()
    else:
        has_routing = bool(_ROUTING_PROFILE_RE.search(raw))
        has_latency = target_unit == "ms" or bool(_LATENCY_PROFILE_RE.search(raw))
        scenarios = [profile_id for profile_id, pattern in (
            ("app_chart", r"\b(?:wykres\w*|charts?|graphs?)\b"),
            ("app_chat", r"\b(?:czat\w*|chat|conversations?|rozmow\w*)\b"),
            ("app_start", r"\b(?:cold start|startup|launch(?!\s+(?:(?:a|an|the|new)\s+){0,2}(?:optimi[sz]|hill))|zimn\w* start\w*|(?:cold )?(?:app|application) (?:launch|startup)|(?:zimn\w* )?start\w* aplikacj\w*|uruch(?:om|am)\w* aplikacj\w*)\b"),
        ) if re.search(pattern, raw, re.I)]
        if len(scenarios) == 1 and not has_routing and (has_latency or _SPEED_IMPERATIVE_RE.search(raw)):
            profile = scenarios[0]
        elif has_routing and has_latency:
            if target_unit == "ms":
                profile = "latency"
            elif target_unit == "%":
                profile = "routing"
            else:
                profile = "routing"
        elif has_routing:
            profile = "routing"
        elif has_latency:
            profile = "latency"

    return {
        "wall_s": wall_s,
        "target": target,
        "profile": profile,
        "max_trials": max_trials,
        "target_unit": target_unit,
        "context_policy": _context_policy(raw),
    }


def parse_climb_draft_request(text: str, *, intent: str | None = None) -> dict[str, Any] | None:
    """Detect and compile a PL/EN hill-climbing draft request without calling any LLM."""
    raw = (text or "").strip()
    if not raw:
        return None
    norm_intent = (intent or "").strip().lower()
    forced = norm_intent in ("draft_climb", "hill_climb", "climb_plan", "revise_climb")
    if not forced:
        if nat.is_negated_request(raw):
            return None
        if _EXPLAIN_QUESTION_RE.search(raw):
            return None
        if raw.endswith("?"):
            return None

    params = extract_climb_params(raw)
    has_metric_or_budget = any(
        params[k] is not None for k in ("target", "wall_s", "max_trials")
    )
    matched = forced
    if not matched:
        if _EXPLICIT_CLIMB_RE.search(raw):
            matched = True
        elif _SPEED_IMPERATIVE_RE.search(raw) and (has_metric_or_budget or params["profile"] in ("latency", "app_start", "app_chat", "app_chart", "app_latency")):
            matched = True
        elif _METRIC_IMPERATIVE_RE.search(raw) and (has_metric_or_budget or params["profile"] is not None):
            matched = True

    if not matched:
        return None

    return {
        "goal": " ".join(raw.split())[:240],
        "wall_s": params["wall_s"] if params["wall_s"] is not None else _DEFAULT_WALL_S,
        "target": params["target"],
        "profile": params["profile"],
        "max_trials": params["max_trials"] if params["max_trials"] is not None else _DEFAULT_MAX_TRIALS,
        "context_policy": params["context_policy"] or "balanced",
        **({"strategic": True} if re.search(r"(?<!\S)--strategic\b|\b(?:strategic mode|tryb(?:ie)? strategiczn(?:y|ym))\b", raw, re.I) else {}),
        "is_refinement": False,
    }


def parse_climb_refinement(text: str, prev_draft: dict[str, Any] | None) -> dict[str, Any] | None:
    """Parse a follow-up parameter refinement ('Daj im tylko 15 minut', 'Make it 6 trials') on an unapproved climb draft."""
    if not isinstance(prev_draft, dict) or prev_draft.get("approved"):
        return None
    plan = prev_draft.get("plan")
    if not isinstance(plan, dict) or plan.get("plan_kind") != "hill_climb":
        return None
    prev_climb = plan.get("climb")
    if not isinstance(prev_climb, dict):
        return None

    raw = (text or "").strip()
    if not raw or len(raw) > 220 or raw.endswith("?") or nat.is_negated_request(raw):
        return None
    if _EXPLAIN_QUESTION_RE.search(raw):
        return None
    if parse_climb_control_request(raw, has_linked_climb=True) is not None:
        return None

    params = extract_climb_params(raw)
    changed_any = any(params[k] is not None for k in ("wall_s", "target", "profile", "max_trials"))
    if not changed_any and not params["context_policy"]:
        return None
    if not params["context_policy"] and not _REFINEMENT_MARKER_RE.search(raw):
        return None

    changed_profile = params["profile"] is not None and params["profile"] != prev_climb.get("profile")
    prev_limits = plan.get("limits") if isinstance(plan.get("limits"), dict) else {}
    prev_wall = prev_climb.get("wall_s") or prev_limits.get("wall_s") or _DEFAULT_WALL_S
    prev_trials = prev_climb.get("max_trials") or _DEFAULT_MAX_TRIALS
    return {
        "goal": str(plan.get("goal") or "").strip() or "Optimize project metric",
        "wall_s": params["wall_s"] if params["wall_s"] is not None else int(prev_wall),
        "target": params["target"] if params["target"] is not None else (None if changed_profile else prev_climb.get("target")),
        "profile": params["profile"] if params["profile"] is not None else prev_climb.get("profile"),
        "max_trials": params["max_trials"] if params["max_trials"] is not None else int(prev_trials),
        "context_policy": params["context_policy"] or prev_climb.get("context_policy", "balanced"),
        **({"strategic": True} if prev_climb.get("study_seconds") else {}),
        "is_refinement": True,
    }


def _extract_trial_number(raw: str) -> int | None:
    m = _TRIAL_NUMBER_RE.search(raw)
    if m:
        digits = m.group(1) or m.group(2)
        if digits and digits.isdigit():
            n = int(digits)
            if 1 <= n <= 500:
                return n
    if _TRIAL_TOPIC_RE.search(raw):
        for pat, num in _ORDINAL_MAP:
            if pat.search(raw):
                return num
    return None


def _extract_author(raw: str) -> str | None:
    has_astra = bool(_AUTHOR_ASTRA_RE.search(raw))
    has_neon = bool(_AUTHOR_NEON_RE.search(raw))
    if has_astra and not has_neon:
        return "astra"
    if has_neon and not has_astra:
        return "neon"
    return None


_CONTROL_NEGATION_RE = re.compile(
    r"(?:^|\b)(?:nie\b|don'?t\b|do\s+not\b|never\b|no[, ]|not\s+now\b|bez\s+(?:wstrzym|anul|odrzuc|ko[nń]cz))",
    re.IGNORECASE,
)


def parse_climb_control_request(text: str, *, has_linked_climb: bool) -> dict[str, Any] | None:
    """Parse PL/EN climb status or control requests. Never returns mutations on negated text or questions."""
    raw = (text or "").strip()
    if not raw or _CONTROL_NEGATION_RE.search(raw):
        return None
    if _EXPLAIN_QUESTION_RE.search(raw):
        return None

    low = raw.lower().strip()
    is_question = low.endswith("?")

    # 1. Explicit mutating control directives (never match questions).
    if not is_question:
        control_patterns: tuple[tuple[str, re.Pattern[str], bool], ...] = (
            (
                "finish",
                re.compile(
                    r"^(?:prosz[ęe][, ]+|please\s+)?(?:zako[nń]cz\s+(?:i\s+(?:sprawd[zź]|zweryfikuj)(?:\s+najlepsz[ąa](?:\s+wersj[ęe])?)?|"
                    r"(?:t[ęe]\s+)?(?:optymalizacj[ęe]|misj[ęe]|climb))|"
                    r"wystarczy[, ]+(?:sprawd[zź]|zweryfikuj)\s+najlepsz[ąa](?:\s+wersj[ęe])?|"
                    r"(?:finish|stop)\s+and\s+verify(?:\s+(?:the\s+)?best(?:\s+version)?)?|"
                    r"finish\s+(?:the\s+)?(?:climb|optimization|run|mission))[.!]?$",
                    re.IGNORECASE,
                ),
                True,
            ),
            (
                "pause",
                re.compile(
                    r"^(?:prosz[ęe][, ]+|please\s+)?(?:wstrzymaj|zapauzuj|pauzuj|pauza|"
                    r"zatrzymaj\s+na\s+chwil[ęe]|pause)(?:\s+(?:t[ęe]\s+|the\s+)?(?:optymalizacj[ęe]|misj[ęe]|climb|optimization|run|mission))?[.!]?$",
                    re.IGNORECASE,
                ),
                False,
            ),
            (
                "resume",
                re.compile(
                    r"^(?:prosz[ęe][, ]+|please\s+)?(?:wzn[oó]w|kontynuuj|resume|continue)"
                    r"(?:\s+(?:t[ęe]\s+|the\s+)?(?:optymalizacj[ęe]|misj[ęe]|climb|optimization|run|mission))?[.!]?$",
                    re.IGNORECASE,
                ),
                False,
            ),
            (
                "cancel",
                re.compile(
                    r"^(?:prosz[ęe][, ]+|please\s+)?(?:anuluj|przerwij|cancel|abort)"
                    r"(?:\s+(?:t[ęe]\s+|the\s+)?(?:optymalizacj[ęe]|misj[ęe]|climb|optimization|run|mission))?[.!]?$",
                    re.IGNORECASE,
                ),
                False,
            ),
            (
                "keep",
                re.compile(
                    r"^(?:prosz[ęe][, ]+|please\s+)?(?:zachowaj|zostaw|keep)\s+"
                    r"(?:(?:t[ęe]|ten|the|this)\s+)?(?:ga[łl][ąa][zź]|branch|wynik|result|najlepsz[ąa](?:\s+wersj[ęe])?|best(?:\s+version)?|zmiany|changes|propozycj[ęe]|proposal)(?:\s+(?:do\s+przegl[ąa]du|for\s+review))?[.!]?$",
                    re.IGNORECASE,
                ),
                True,
            ),
            (
                "discard",
                re.compile(
                    r"^(?:prosz[ęe][, ]+|please\s+)?(?:odrzu[ćc]|discard|drop)\s+"
                    r"(?:(?:t[ęe]|ten|the|this)\s+)?(?:propozycj[ęe]|proposal|wynik|result|ga[łl][ąa][zź]|branch|zmiany|changes|najlepsz[ąa](?:\s+wersj[ęe])?|best(?:\s+version)?)(?:\s+(?:z\s+optymalizacji|from\s+climb))?[.!]?$",
                    re.IGNORECASE,
                ),
                True,
            ),
        )
        explicit_climb_mention = bool(re.search(r"\b(?:optymalizacj\w*|climb\w*|hill[\s-]?climb|najlepsz\w*\s+wersj|best\s+version)\b", low))
        for action, pat, specific in control_patterns:
            if pat.fullmatch(low):
                # Never collide with "wznów negocjacje" / "resume negotiation".
                if action == "resume" and re.search(r"\b(?:negocjac|rozmow|negotiat)\b", low):
                    continue
                if has_linked_climb or specific or explicit_climb_mention:
                    return {"action": action}

    # 2. Read-only status / trial / author inspection (only when a linked climb run exists!).
    if not has_linked_climb:
        return None

    trial_num = _extract_trial_number(raw)
    author = _extract_author(raw)
    if trial_num is not None and _TRIAL_TOPIC_RE.search(raw):
        out: dict[str, Any] = {"action": "status", "trial": trial_num}
        if author:
            out["author"] = author
        return out
    if author is not None and _AUTHOR_QUERY_RE.search(raw):
        return {"action": "status", "author": author}
    if _STATUS_QUERY_RE.search(raw):
        out = {"action": "status"}
        if trial_num is not None:
            out["trial"] = trial_num
        if author:
            out["author"] = author
        return out
    return None


def is_calibration_opt_in(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or nat.is_negated_request(raw) or raw.endswith("?"):
        return False
    return bool(_CALIBRATION_OPT_IN_RE.fullmatch(raw))


def build_calibration_plan(
    *,
    goal: str,
    profile: str | None = None,
    target: float | None = None,
    polish: bool = False,
) -> dict[str, Any]:
    """Build a standard v0.6 calibration-only plan using approved host verification profiles (no climb loop yet)."""
    clean_goal = " ".join((goal or "").split())[:180] or ("pomiar wydajności" if polish else "metric measurement")
    prof_hint = f" ({profile})" if profile else ""
    target_hint = f" (target {target})" if target is not None else ""
    plan_goal = (
        f"Przygotuj powtarzalny pomiar kalibracyjny i raport rozrzutu dla: {clean_goal}{prof_hint}"
        if polish
        else f"Prepare reproducible calibration measurement and variance report for: {clean_goal}{prof_hint}"
    )
    raw_plan = {
        "schema_version": nr.SCHEMA_VERSION,
        "goal": plan_goal,
        "criteria": [
            {
                "id": "C1",
                "text": (
                    f"Powtarzalny test pomiarowy na bezpiecznych, rzeczywistych przykładach{target_hint} bez modyfikacji kodu produkcyjnego"
                    if polish
                    else f"Reproducible fixture measurement test on realistic examples{target_hint} without modifying production code"
                ),
                "check": ["python3", "-m", "unittest", "discover", "-v", "-s", "tests", "-p", "test_climb_calibration*.py"],
                "behavioral": True,
            },
            {
                "id": "C2",
                "text": (
                    "Raport kalibracji i rozrzutu zapisany w tests/calibration_report.json do lokalnego przeglądu profilu na Macu"
                    if polish
                    else "Calibration variance/spread report written to tests/calibration_report.json for local Mac profile review"
                ),
                "check": ["test", "-s", "tests/calibration_report.json"],
                "behavioral": False,
            },
        ],
        "milestones": [
            {
                "id": "M1",
                "title": "Przygotuj przykłady i test pomiaru" if polish else "Build calibration fixtures and measurement test",
                "task": (
                    f"Utwórz bezpieczne, jednorazowe przykłady testowe i deterministyczny test w tests/test_climb_calibration.py "
                    f"dla celu: {clean_goal}. Nie modyfikuj kodu produkcyjnego i nie uruchamiaj pętli optymalizacji."
                    if polish
                    else f"Create safe disposable realistic fixtures and a reproducible unittest in tests/test_climb_calibration.py "
                    f"for goal: {clean_goal}. Do not modify production code or run hill-climbing experiments."
                ),
                "covers": ["C1"],
                "risk": [],
                "check": ["python3", "-m", "unittest", "discover", "-v", "-s", "tests", "-p", "test_climb_calibration*.py"],
            },
            {
                "id": "M2",
                "title": "Zmierz rozrzut i zapisz raport kalibracji" if polish else "Measure variance and write calibration report",
                "task": (
                    "Wykonaj powtórzone pomiary bazowe na przygotowanych przykładach i zapisz raport rozrzutu, szumu oraz "
                    "proponowanych kontroli w tests/calibration_report.json. Uruchomienie optymalizacji wymaga osobnego zatwierdzenia planu."
                    if polish
                    else "Run repeated baseline measurements on the fixture suite and write baseline spread, noise floor, and "
                    "guard check findings to tests/calibration_report.json. Running optimization later requires its own approved plan."
                ),
                "covers": ["C2"],
                "risk": [],
                "check": ["test", "-s", "tests/calibration_report.json"],
            },
        ],
        "limits": {
            "wall_s": 1200,
            "sessions": 4,
            "retries": 2,
            "session_s": 300,
        },
        "permissions": {
            "allowed_scope": ["tests"],
            "allow_production_actions": False,
        },
    }
    return nr.normalize_and_validate_plan(raw_plan)


def _fmt_num(value: Any, unit: str = "") -> str:
    if value is None:
        return "—"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    s = f"{int(num)}" if num.is_integer() else f"{num:.2f}".rstrip("0").rstrip(".")
    if not unit:
        return s
    return f"{s}{unit}" if unit == "%" else f"{s} {unit}"


def _fmt_duration(seconds: Any, *, polish: bool) -> str:
    try:
        sec = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return "0 s"
    if sec < 60:
        return f"{sec} s"
    mins, rem = divmod(sec, 60)
    if rem == 0:
        return f"{mins} min"
    return f"{mins} min {rem} s"


def _fmt_outcome(outcome: str, *, polish: bool) -> str:
    mapping = {
        "kept": ("Zachowano", "Kept"),
        "regression": ("Regresja", "Regression"),
        "noise": ("Za mały zysk / szum", "Below threshold / noise"),
        "guard": ("Nie przeszło kontroli", "Guard check failed"),
        "challenge": ("Weto recenzenta", "Reviewer veto"),
        "infra": ("Błąd środowiska", "Infrastructure error"),
        "interrupted": ("Przerwano", "Interrupted"),
    }
    pair = mapping.get(str(outcome or "").lower())
    if not pair:
        return str(outcome or "unknown")
    return pair[0] if polish else pair[1]


def format_climb_draft_reply(
    draft: dict[str, Any],
    gate: dict[str, Any],
    *,
    polish: bool,
    is_refinement: bool = False,
) -> str:
    plan = draft["plan"]
    climb = plan.get("climb") if isinstance(plan.get("climb"), dict) else {}
    metric = str(climb.get("metric") or "metric")
    unit = str(climb.get("unit") or "")
    gain_unit = ("p.p." if polish else "pp") if unit == "%" else unit
    direction = str(climb.get("direction") or "max")
    target = climb.get("target")
    min_delta = climb.get("min_delta")
    max_trials = climb.get("max_trials")
    wall_s = climb.get("wall_s") or plan.get("limits", {}).get("wall_s")
    profile = str(climb.get("profile") or "")
    authors = ", ".join(str(a).capitalize() for a in (climb.get("authors") or []))
    roles = ""
    if authors in ("Astra", "Neon"):
        reviewer = "Neon" if authors == "Astra" else "Astra"
        roles = (f" · Kod i poprawki — {authors} · Recenzja — {reviewer}" if polish else
                 f" · Code and repairs — {authors} · Review — {reviewer}")
    dir_sym = "≤" if direction == "min" else "≥"
    target_txt = f"{dir_sym} {_fmt_num(target, unit)}" if target is not None else ("maksymalizacja" if direction == "max" else "minimalizacja")
    gate_ready = gate.get("execution_gate") == "ready"

    if polish:
        head = "Zaktualizowana karta Optymalizacja" if is_refinement else "Karta Optymalizacja gotowa do przeglądu"
        lines = [
            f"{head}: **{plan['goal']}**.",
            f"Profil: {profile or 'domyślny'} · Metryka: {metric} ({target_txt}, min. poprawa {_fmt_num(min_delta, gain_unit)})",
            f"Limit: maks. {max_trials} prób · {_fmt_duration(wall_s, polish=True)}" + (roles or (f" · Autorzy: {authors}" if authors else "")),
            (
                "Zatwierdź kartę poniżej przez Face ID, aby uruchomić misję."
                if gate_ready
                else "Ten plan wymaga lokalnego przeglądu na Macu przed uruchomieniem z telefonu."
            ),
        ]
    else:
        head = "Updated Optimization card" if is_refinement else "Optimization card ready for review"
        lines = [
            f"{head}: **{plan['goal']}**.",
            f"Profile: {profile or 'default'} · Metric: {metric} ({target_txt}, min delta {_fmt_num(min_delta, gain_unit)})",
            f"Budget: max {max_trials} trials · {_fmt_duration(wall_s, polish=False)}" + (roles or (f" · Authors: {authors}" if authors else "")),
            (
                "Review the card below and confirm with Face ID to start."
                if gate_ready
                else "This plan requires Mac review before launching from mobile."
            ),
        ]
    if climb.get("study_seconds"):
        cap = climb["study_seconds"]
        lines.insert(-1, f"Strategia · Astra i Neon niezależnie porównają metody. Dwa wywołania do {cap} s każde w budżecie misji."
                     if polish else f"Strategy · Astra and Neon compare methods independently. Two calls up to {cap}s each within budget.")
    if climb.get("repair_policy"):
        lines.insert(-1, "Do dwóch poprawek w limicie prób. Recenzja po przejściu kontroli Maca."
                     if polish else "Up to two repairs within the trial limit. Review follows successful Mac checks.")
    elif climb.get("review_policy"):
        lines.insert(-1, "Mac odtwarza błędy. Poprawka tego samego autora zużywa kolejną z zatwierdzonych prób."
                     if polish else "The Mac replays regressions. A repair by the same author uses the next approved trial.")
    policy = climb.get("context_policy", "balanced")
    if polish:
        name = {"balanced": "zrównoważony", "compact": "zwięzły", "full": "pełny"}.get(policy, policy)
        lines.insert(-1, f"Kontekst autora · {name}. Niezależna recenzja pozostaje obowiązkowa.")
    else:
        lines.insert(-1, f"Proposal context · {policy}. Independent review stays mandatory.")
    return "\n".join(lines)


def format_calibration_offer_reply(goal: str, *, polish: bool) -> str:
    clean = " ".join((goal or "").split())[:140]
    if polish:
        return (
            f"Ten projekt nie ma jeszcze zarejestrowanego i skalibrowanego pomiaru dla: „{clean}”.\n"
            "Mogę przygotować osobny szkic **Przygotuj pomiar** na bezpiecznych przykładach testowych, "
            "który wygeneruje powtarzalny test i raport rozrzutu (bez uruchamiania optymalizacji).\n"
            "Uruchomienie eksperymentów będzie wymagało osobnego zatwierdzenia planu po kalibracji. Przygotować ten szkic?"
        )
    return (
        f"This project does not have a registered calibrated measurement profile yet for: “{clean}”.\n"
        "I can draft a separate **Prepare measurement** task with safe realistic fixtures "
        "to build a reproducible benchmark and variance report (without starting optimization trials).\n"
        "Running optimization later requires approving its own plan after calibration. Shall I prepare this calibration draft?"
    )


def _review_note(item, polish):
    parts = []
    if item.get("repair_of"):
        parts.append(("Poprawka próby" if polish else "Repair of trial") + f' #{item["repair_of"]}')
    case_list = item.get("cases") or []
    if item.get("verdict") == "veto":
        parts.append(("Weto" if polish else "Veto") + f' · {item["reviewer"].capitalize()}')
    if item.get("evidence") == "unconfirmed":
        parts.append("Nie potwierdzono wskazanego błędu" if polish else "Reported issue not reproduced")
    if case_list:
        example = case_list[0]
        parts.append((f'Odtworzone błędy ({len(case_list)})' if polish else f'Regressions ({len(case_list)})')
                     + f' · “{example["message"]}” · {example.get("expected", "chat")} → {example["actual"]}')
    if item.get("repair_of") and item.get("outcome") == "kept":
        parts.append("Przyjęto po ponownej recenzji" if polish else "Accepted after fresh review")
    return " · ".join(parts)


def format_climb_status_reply(
    snapshot: dict[str, Any] | None,
    *,
    polish: bool,
    trial: int | None = None,
    author: str | None = None,
    updated_at: str | None = None,
) -> str:
    if not isinstance(snapshot, dict):
        return (
            "Brak danych z dziennika optymalizacji dla tej misji. Sprawdź, czy misja została uruchomiona."
            if polish
            else "No optimization journal snapshot is available for this run yet."
        )
    obj = snapshot.get("objective") if isinstance(snapshot.get("objective"), dict) else {}
    unit = str(obj.get("unit") or "")
    gain_unit = ("p.p." if polish else "pp") if unit == "%" else unit
    metric = str(obj.get("metric") or "metric")
    direction = str(obj.get("direction") or "max")
    target = obj.get("target")
    wall_s = obj.get("wall_s")
    max_trials = obj.get("max_trials")
    trials = snapshot.get("trials") if isinstance(snapshot.get("trials"), list) else []
    agents = snapshot.get("agents") if isinstance(snapshot.get("agents"), list) else []
    ts_note = f"\nOstatnia aktualizacja: {updated_at}" if (polish and updated_at) else (f"\nLast updated: {updated_at}" if updated_at else "")

    checks = snapshot.get("review_checks") or []
    from nestra_search import summary, next_study
    experiments = snapshot.get("experiments", [])
    # 1. Specific trial explanation
    if trial is not None:
        hit = next((t for t in trials if isinstance(t, dict) and int(t.get("trial") or 0) == trial), None)
        if hit is None:
            return (
                f"Próba #{trial} nie istnieje jeszcze w dzienniku (zapisano prób: {len(trials)}).{ts_note}"
                if polish
                else f"Trial #{trial} is not in the journal yet ({len(trials)} recorded).{ts_note}"
            )
        record = next((row for row in checks if row["trial"] == trial), None)
        if record and (note := _review_note(record, polish)):
            ts_note = "\n" + note + ts_note
        for experiment in experiments:
            if experiment["trial"] == trial:
                ts_note = "\n" + summary(experiment, polish) + ts_note
        t_author = str(hit.get("author") or "unknown").capitalize()
        outcome = _fmt_outcome(str(hit.get("outcome") or ""), polish=polish)
        score_txt = _fmt_num(hit.get("score"), unit) if hit.get("score") is not None else ("brak pomiaru" if polish else "no metric")
        before_txt = _fmt_num(hit.get("before"), unit)
        after_txt = _fmt_num(hit.get("after"), unit)
        gain_txt = _fmt_num(hit.get("gain"), gain_unit)
        hyp = str(hit.get("hypothesis") or "").strip()
        for item in snapshot.get("strategy", {}).get("experiments", []):
            if item["trial"] == trial:
                from nestra_strategy import caption
                hyp = caption(item, polish)
        reviewer = str(hit.get("reviewer") or "").strip()
        files_n = hit.get("changed_files")
        dur_txt = _fmt_duration(hit.get("elapsed_s"), polish=polish)
        if polish:
            extra = f" · Pliki: {files_n}" if files_n is not None else ""
            if reviewer:
                extra += f" · Recenzent: {reviewer.capitalize()}"
            return (
                f"Próba #{trial} ({t_author}) — {outcome}.\n"
                f"Pomiar: {score_txt} · {before_txt} → {after_txt} (zysk: {gain_txt}) · Czas: {dur_txt}{extra}\n"
                f"{hyp or 'Brak opisu hipotezy.'}{ts_note}"
            )
        extra = f" · Files: {files_n}" if files_n is not None else ""
        if reviewer:
            extra += f" · Reviewer: {reviewer.capitalize()}"
        return (
            f"Trial #{trial} ({t_author}) — {outcome}.\n"
            f"Score: {score_txt} · {before_txt} → {after_txt} (gain: {gain_txt}) · Duration: {dur_txt}{extra}\n"
            f"{hyp or 'No hypothesis recorded.'}{ts_note}"
        )

    # 2. Author-filtered summary & trials
    if author is not None:
        a_low = author.lower()
        a_label = a_low.capitalize()
        a_stat = next((a for a in agents if isinstance(a, dict) and str(a.get("author") or "").lower() == a_low), None)
        a_trials = [t for t in trials if isinstance(t, dict) and str(t.get("author") or "").lower() == a_low]
        if not a_stat and not a_trials:
            authors = obj.get("authors")
            if (authors, a_low) in ((["astra"], "neon"), (["neon"], "astra")):
                reviews = [c for c in snapshot.get("calls") or [] if isinstance(c, dict)
                           and c.get("author") == a_low and c.get("stage") in ("review", "final")]
                vetoes = sum(c.get("failure") == "review_veto" for c in reviews)
                return (f"{a_label} · recenzent · wywołania {len(reviews)} · weta {vetoes}.{ts_note}" if polish else
                        f"{a_label} · reviewer · calls {len(reviews)} · vetoes {vetoes}.{ts_note}")
            return (
                f"Brak zapisanych prób dla autora {a_label}.{ts_note}"
                if polish
                else f"No recorded trials for {a_label} yet.{ts_note}"
            )
        lines: list[str] = []
        if a_stat:
            kept = int(a_stat.get("kept") or 0)
            valid = int(a_stat.get("valid") or 0)
            attempts = int(a_stat.get("attempts") or len(a_trials))
            infra = int(a_stat.get("infra") or 0)
            ratio = f"{kept}/{valid}" if valid else ("brak danych" if polish else "no data")
            gain_txt = _fmt_num(a_stat.get("gain"), gain_unit)
            med_txt = _fmt_num(a_stat.get("median_gain"), gain_unit) if kept > 0 else ("brak danych" if polish else "no data")
            dur_txt = _fmt_duration(a_stat.get("elapsed_s"), polish=polish)
            if polish:
                lines.append(
                    f"{a_label}: zysk {gain_txt} · mediana {med_txt} · zachowano {ratio} rozstrzygniętych "
                    f"(łącznie {attempts}, błędy środ.: {infra}) · {dur_txt}."
                )
            else:
                lines.append(
                    f"{a_label}: total gain {gain_txt} · median {med_txt} · kept {ratio} resolved "
                    f"({attempts} started, {infra} infra errors) · {dur_txt}."
                )
        for t in a_trials[:8]:
            t_num = t.get("trial")
            t_score = _fmt_num(t.get("score"), unit) if t.get("score") is not None else ("brak pomiaru" if polish else "no metric")
            t_out = _fmt_outcome(str(t.get("outcome") or ""), polish=polish)
            t_hyp = str(t.get("hypothesis") or "").strip()[:100]
            lines.append(f"• #{t_num}: {t_score} ({t_out})" + (f" — {t_hyp}" if t_hyp else ""))
        return "\n".join(lines) + ts_note

    # 3. Overall status summary
    status = str(snapshot.get("status") or "unknown")
    reason_txt = str(snapshot.get("reason") or "").strip()
    baseline = snapshot.get("baseline")
    best = snapshot.get("best")
    elapsed = _fmt_duration(snapshot.get("elapsed_s"), polish=polish)
    wall_txt = f" / {_fmt_duration(wall_s, polish=polish)}" if wall_s else ""
    active_auth = str(snapshot.get("active_author") or "").strip()
    dir_sym = "≤" if direction == "min" else "≥"
    target_part = f" (cel {dir_sym} {_fmt_num(target, unit)})" if (polish and target is not None) else (
        f" (target {dir_sym} {_fmt_num(target, unit)})" if target is not None else ""
    )
    trials_part = f"{len(trials)}/{max_trials}" if max_trials else str(len(trials))
    holdout = snapshot.get("holdout")
    verified = bool(snapshot.get("verified"))
    if polish:
        lines = [
            f"Optymalizacja ({metric}): {_fmt_num(baseline, unit)} → {_fmt_num(best, unit)}{target_part}",
            f"Stan: {status}" + (f" ({reason_txt})" if reason_txt else "") + f" · Próby: {trials_part} · Czas: {elapsed}{wall_txt}",
        ]
        if active_auth:
            lines.append(f"Aktywny autor: {active_auth.capitalize()}")
        if verified or holdout is not None:
            lines.append(f"Weryfikacja końcowa: {'tak' if verified else 'nie'}" + (f" · zbiór końcowy: {_fmt_num(holdout, unit)}" if holdout is not None else ""))
    else:
        lines = [
            f"Optimization ({metric}): {_fmt_num(baseline, unit)} → {_fmt_num(best, unit)}{target_part}",
            f"Status: {status}" + (f" ({reason_txt})" if reason_txt else "") + f" · Trials: {trials_part} · Time: {elapsed}{wall_txt}",
        ]
        if active_auth:
            lines.append(f"Active author: {active_auth.capitalize()}")
        if verified or holdout is not None:
            lines.append(f"Final verification: {'yes' if verified else 'no'}" + (f" · holdout: {_fmt_num(holdout, unit)}" if holdout is not None else ""))
    if snapshot.get("strategy"):
        import nestra_strategy
        lines.extend(nestra_strategy.lines(snapshot, polish))
    if experiments:
        lines.append(summary(experiments[-1], polish))
    if snapshot.get("next_study"):
        lines.append(next_study(snapshot["next_study"], polish))
    for check in checks[-2:]:
        if note := _review_note(check, polish):
            lines.append(f'#{check["trial"]} · {note}')
    usage = snapshot.get("efficiency")
    if usage and usage["calls"]:
        coverage = f"{usage['reported']}/{usage['calls']}"
        total = usage["tokens"]
        if total is None:
            lines.append(f"Brak pełnego kosztu. Dane o tokenach dla {coverage} wywołań." if polish else
                         f"Total unknown. Token counts for {coverage} calls.")
        else:
            lines.append(f"Zużycie tokenów · {total} ({coverage} wywołań)" if polish else
                         f"Tokens used · {total} ({coverage} calls)")
    perf = snapshot.get("app_performance")
    if perf:
        label = "Czas odpowiedzi" if polish else "Response time"
        lines.append(f"{label} · p50 {perf['p50_ms']:g} ms · p95 {perf['p95_ms']:g} ms · n={perf['samples']}")
    if snapshot.get("degraded"):
        lines.append("Niepełne próby. Pomiń tę misję w porównaniach." if polish else
                     "Incomplete trials. Exclude this mission from comparisons.")
    if reason_txt in ("repair_limit", "repair_failed", "veto_unconfirmed", "review_probe"):
        engine = load_climb_engine()
        if engine:
            lines.append(engine.failure_hint(reason_txt, polish))
            if reason_txt == "repair_failed" and (cause := engine.repair_failure(snapshot)):
                lines.append(engine.failure_hint(cause, polish))
    elif snapshot.get("last_failure") and not verified:
        engine = load_climb_engine()
        if engine:
            lines.append(engine.failure_hint(snapshot["last_failure"], polish))
    return "\n".join(lines) + ts_note


def format_climb_control_reply(
    action: str,
    snapshot: dict[str, Any] | None,
    *,
    polish: bool,
    updated_at: str | None = None,
) -> str:
    labels = {
        "pause": ("Wstrzymaj optymalizację", "Pause optimization"),
        "resume": ("Wznów optymalizację", "Resume optimization"),
        "finish": ("Zakończ i sprawdź najlepszą wersję", "Finish and verify best version"),
        "cancel": ("Anuluj optymalizację", "Cancel optimization"),
        "keep": ("Zachowaj gałąź do przeglądu", "Keep branch for review"),
        "discard": ("Odrzuć propozycję", "Discard proposal"),
    }
    label = labels.get(action, (action, action))[0 if polish else 1]
    notes = {
        "pause": (
            "Pauza zatrzymuje pracę na bezpiecznej granicy i nie przedłuża limitu czasu.",
            "Pausing stops at a safe boundary and does not extend the time budget.",
        ),
        "resume": (
            "Wznowienie ponownie sprawdza tożsamość projektu i wznawia pętlę z ostatniego trwałego stanu.",
            "Resuming re-validates project identity and continues from the last durable checkpoint.",
        ),
        "finish": (
            "Zakończenie zamyka próby i uruchamia końcową weryfikację najlepszej wersji.",
            "Finishing stops new trials and runs final verification on the best version.",
        ),
        "cancel": (
            "Anulowanie zatrzymuje procesy, zachowuje historię i nie uruchamia dalszych testów.",
            "Cancelling stops processes, keeps history, and starts no further tests.",
        ),
        "keep": (
            "Zachowanie zapisuje decyzję do przeglądu (bez automatycznego scalania do głównej gałęzi).",
            "Keeping records your decision for review (without automatically merging to main).",
        ),
        "discard": (
            "Odrzucenie zapisuje decyzję bez automatycznego usuwania danych.",
            "Discarding records your decision without automatic deletion.",
        ),
    }
    note = notes.get(action, ("", ""))[0 if polish else 1]
    seq_txt = ""
    if isinstance(snapshot, dict) and snapshot.get("seq") is not None:
        seq_txt = f" (stan #{snapshot.get('seq')})" if polish else f" (state #{snapshot.get('seq')})"
    ts_note = f"\nOstatnia aktualizacja: {updated_at}" if (polish and updated_at) else (f"\nLast updated: {updated_at}" if updated_at else "")
    if polish:
        return (
            f"Przygotowano akcję **{label}**{seq_txt}. {note}\n"
            f"Czat sam nie zmienia stanu misji — potwierdź akcję poniżej (np. przez Face ID).{ts_note}"
        )
    return (
        f"Prepared action **{label}**{seq_txt}. {note}\n"
        f"Chat does not mutate run state automatically — confirm the action below (e.g. with Face ID).{ts_note}"
    )
