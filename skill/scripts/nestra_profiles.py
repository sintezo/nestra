#!/usr/bin/env python3
"""Nestra v0.17.0 — Orthogonal Quality Profiles (`engineering` + `product`).

Separates *how models collaborate* (`mode`: SOLO/CHALLENGE/NEGOTIATE/BLIND/SPLIT)
from *how quality is proven* (`profiles[]`: `engineering`, `product`).

Key invariants:
- Project-agnostic: zero hardcoded repository or app names.
- One-way escalation: actual post-execution diffs can ONLY add required profiles,
  never silently remove a required check.
- Strict hybrid composition: an overall PASS requires EVERY required profile to PASS.
- Honest status taxonomy: `PASS`, `FIX_REQUIRED`, `UNVERIFIED` (missing/stale evidence),
  and `NOT_RUN` (an earlier gate halted execution). Both `UNVERIFIED` and `NOT_RUN`
  fail closed for required profiles.
"""

from __future__ import annotations

import re
from typing import Any, Iterable


VALID_PROFILES: tuple[str, ...] = ("engineering", "product")
PROFILE_STATUSES: tuple[str, ...] = ("PASS", "FIX_REQUIRED", "UNVERIFIED", "NOT_RUN")

# Project-agnostic GUI/UI path patterns (explicitly excluding pure unit/contract test files).
_TEST_FILE_RE = re.compile(
    r"(?i)(^|/)(tests?|__tests__|specs?|uitests?|fixtures?|mocks?)/|"
    r"(^|/)test_[^/]+\.[^/]+$|(_test|\.test|\.spec|tests?)\.[^/]+$"
)
_GUI_EXT_RE = re.compile(
    r"(?i)\.(swift|tsx|jsx|vue|svelte|html|css|scss|less|storyboard|xib|qml|dart)$"
)
_ANDROID_RES_UI_RE = re.compile(
    r"(?i)((^|/)res/(layout|navigation|menu|drawable|values)[^/]*/[^/]+\.xml$|"
    r"(^|/)(ui|views?|screens?|compose|activity|fragment|android)/.*\.(kt|java)$)"
)
_ANDROID_CLASS_UI_RE = re.compile(
    r"(Activity|Fragment|Screen|View|Dialog|Sheet)\.(kt|java)$"
)
_GUI_DIR_RE = re.compile(
    r"(?i)(^|/)(ui|views?|screens?|pages?|components?|routes?|templates?|frontend|mobile|ios|android|web|app/sources)/"
)
_BACKEND_ONLY_EXT_RE = re.compile(
    r"(?i)\.(py|go|rs|java|c|cc|cpp|h|hpp|sql|sh|bash|zsh|rb|php|toml|yaml|yml|json|proto|graphql)$"
)
_NON_GUI_SWIFT_RE = re.compile(
    r"(?i)(^|/)(packages/|core/|networking/|models?/|storage/|client/|auth/|crypto/|api/)[^/]*\.swift$"
)
_DOC_COPY_EXT_RE = re.compile(r"(?i)\.(md|markdown|txt|rst|adoc)$")
_ENGINEERING_PATH_RE = re.compile(
    r"(?i)(\.(py|go|rs|java|kt|kts|gradle|c|cc|cpp|h|hpp|sql|sh|bash|zsh|toml|yaml|yml|json|proto|graphql)$|"
    r"(^|/)pom\.xml$|"
    r"(^|/)(api|auth|backend|server|core|db|migrations?|scripts?|cli|security|crypto|workers?|infra|packages)/)"
)

# Goal/task/risk signal regexes (project-agnostic).
_PRODUCT_TEXT_RE = re.compile(
    r"(?i)\b(ux|ui|user\s+journey|user\s+flow|onboarding|screen|screens|sheet|modal|navigation|"
    r"dark\s*mode|light\s*mode|theme|hierarchy|copy|wording|usability|workflow|storyboard|"
    r"decision\s+ux|error\s+recovery|visual|layout|mobile\s+app|web\s+ui|frontend|design\s+system)\b"
)
_PRODUCT_GUI_TEXT_RE = re.compile(
    r"(?i)\b(ui|screen|screens|sheet|modal|dark\s*mode|light\s*mode|theme|visual|layout|"
    r"storyboard|swiftui|mobile|ios|android|frontend|web\s+ui|css|html|button|tab\s*bar|dialog)\b"
)
_ENGINEERING_TEXT_RE = re.compile(
    r"(?i)\b(backend|api|endpoint|auth|security|concurrency|race|lock|migration|database|sqlite|"
    r"schema|cli|daemon|runner|protocol|timeout|retry|idempoten|crypto|token|keychain|parser|"
    r"refactor|performance|benchmark|algorithm|script|webhook|apns|push|server|cache|test\s+suite)\b"
)
_PRODUCT_RISKS = frozenset({"ui", "ux", "ux-journey", "visual", "product", "workflow", "onboarding"})
_ENGINEERING_RISKS = frozenset({"security", "auth", "concurrency", "data", "migration", "payments", "logic", "api", "perf", "backend", "infra", "engineering"})


def normalize_profiles(raw: Any) -> list[str]:
    """Validate and canonically order a profile list (subset of VALID_PROFILES)."""
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [p.strip().lower() for p in raw.split(",") if p.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(p).strip().lower() for p in raw if str(p).strip()]
    else:
        raise ValueError(f"profiles must be a list of strings (allowed: {', '.join(VALID_PROFILES)})")
    unknown = [p for p in items if p not in VALID_PROFILES]
    if unknown:
        raise ValueError(f"unknown profile(s): {', '.join(unknown)} (allowed: {', '.join(VALID_PROFILES)})")
    return [p for p in VALID_PROFILES if p in items]


def _classify_path(path: str) -> tuple[bool, bool, bool]:
    """Return (is_engineering_file, is_product_file, is_gui_file) for a single repo-relative path."""
    norm = path.replace("\\", "/").strip()
    if not norm:
        return False, False, False
    if _TEST_FILE_RE.search(norm):
        return True, False, False
    if _DOC_COPY_EXT_RE.search(norm):
        return False, False, False
    low = norm.lower()
    is_android_ui = bool(_ANDROID_RES_UI_RE.search(norm) or _ANDROID_CLASS_UI_RE.search(norm))
    is_backend_ext = bool(_BACKEND_ONLY_EXT_RE.search(norm))
    is_gui = (
        bool(_GUI_EXT_RE.search(norm))
        or is_android_ui
        or (bool(_GUI_DIR_RE.search(norm)) and not is_backend_ext and not low.endswith((".xml", ".kt", ".kts")))
    )
    is_eng = bool(_ENGINEERING_PATH_RE.search(norm)) and not is_android_ui
    # Core Swift/TS modules under Packages/Core are engineering unless inside Views/Screens/UI.
    if low.endswith(".swift") and _NON_GUI_SWIFT_RE.search(norm):
        is_eng = True
        is_gui = False
    is_prod = is_gui
    return is_eng, is_prod, is_gui


_UI_MARKUP_RE = re.compile(
    r"(preferredColorScheme|NavigationStack|TabView|ViewBuilder|@State\s+private\s+var|aria-label|<button)"
)
_DIFF_UI_MARKUP_RE = re.compile(
    r"(?m)^\+.*(preferredColorScheme|NavigationStack|TabView|ViewBuilder|@State\s+private\s+var|aria-label|<button)"
)


_DIFF_HEADER_RE = re.compile(r"(?m)^diff --git a/(.+?) b/(.+?)$")


def _is_ignored_markup_path(path: str) -> bool:
    norm = path.replace("\\", "/").strip()
    if not norm:
        return False
    return bool(_TEST_FILE_RE.search(norm) or _DOC_COPY_EXT_RE.search(norm))


def _diff_has_source_ui_markup(diff_text: str, touched_files: list[str]) -> bool:
    """Detect added UI markup ONLY inside non-test, non-documentation source diffs."""
    if not diff_text:
        return False
    headers = list(_DIFF_HEADER_RE.finditer(diff_text))
    if headers:
        for i, match in enumerate(headers):
            path = match.group(2).strip().strip('"')
            if _is_ignored_markup_path(path):
                continue
            start = match.end()
            end = headers[i + 1].start() if i + 1 < len(headers) else len(diff_text)
            if _DIFF_UI_MARKUP_RE.search(diff_text[start:end]):
                return True
        return False
    if touched_files and all(_is_ignored_markup_path(f) for f in touched_files):
        return False
    return bool(_DIFF_UI_MARKUP_RE.search(diff_text))


def resolve_profiles(
    *,
    explicit_profiles: Any = None,
    goal: str = "",
    task: str = "",
    risk: Iterable[str] | None = None,
    criteria: Iterable[dict[str, Any]] | None = None,
    touched_files: Iterable[str] | None = None,
    diff_text: str = "",
    untracked_ui_hit: bool = False,
) -> dict[str, Any]:
    """Resolve required quality profiles with one-way post-execution diff escalation.

    Used identically across execute, recovery, reconcile, CLI, and calibration.
    """
    explicit = normalize_profiles(explicit_profiles)
    risk_tokens = [str(r).strip().lower() for r in (risk or []) if str(r).strip()]
    criteria_text = " ".join(
        str(c.get("text", "")) for c in (criteria or []) if isinstance(c, dict)
    )
    combined_text = " ".join(part for part in (goal, task, criteria_text) if part)

    base_profiles: set[str] = set()
    reasons: list[str] = []
    requires_visual = False

    if explicit:
        base_profiles.update(explicit)
        reasons.append(f"explicit:{','.join(explicit)}")
        if "product" in explicit and (_PRODUCT_GUI_TEXT_RE.search(combined_text) or any(r in ("ui", "ux-journey", "visual") for r in risk_tokens)):
            requires_visual = True
        routing_base = "explicit"
    else:
        routing_base = "auto"
        for r in risk_tokens:
            if r in _PRODUCT_RISKS or r.startswith(("plan_risk:ui", "plan_risk:ux", "plan_risk:product")):
                base_profiles.add("product")
                reasons.append(f"risk:{r}")
                if r in ("ui", "ux-journey", "visual") or "ui" in r:
                    requires_visual = True
            if r in _ENGINEERING_RISKS or r.startswith(("plan_risk:security", "plan_risk:concurrency", "plan_risk:logic", "diff_")):
                base_profiles.add("engineering")
                reasons.append(f"risk:{r}")
        if _PRODUCT_TEXT_RE.search(combined_text):
            base_profiles.add("product")
            reasons.append("text:product_signal")
            if _PRODUCT_GUI_TEXT_RE.search(combined_text):
                requires_visual = True
        if _ENGINEERING_TEXT_RE.search(combined_text):
            base_profiles.add("engineering")
            reasons.append("text:engineering_signal")

    # One-way diff escalation: touched files can ONLY add profiles, never remove them.
    escalated_profiles: set[str] = set()
    files = [str(f).strip() for f in (touched_files or []) if str(f).strip()]
    eng_hits: list[str] = []
    gui_hits: list[str] = []
    for f in files:
        is_eng, is_prod, is_gui = _classify_path(f)
        if is_eng:
            eng_hits.append(f)
        if is_prod:
            gui_hits.append(f)
            if is_gui:
                requires_visual = True

    if eng_hits and "engineering" not in base_profiles:
        if base_profiles:
            escalated_profiles.add("engineering")
            reasons.append(f"diff_escalation:engineering({eng_hits[0]})")
        else:
            base_profiles.add("engineering")
            reasons.append(f"diff_auto:engineering({eng_hits[0]})")
    if gui_hits and "product" not in base_profiles:
        escalated_profiles.add("product")
        reasons.append(f"diff_escalation:product({gui_hits[0]})")
    if not gui_hits and (untracked_ui_hit or _diff_has_source_ui_markup(diff_text, files)):
        requires_visual = True
        if "product" not in base_profiles and "product" not in escalated_profiles:
            escalated_profiles.add("product")
            reasons.append("diff_escalation:product(ui_markup)")

    final_set = base_profiles | escalated_profiles
    if not final_set:
        final_set.add("engineering")
        reasons.append("default:engineering")

    profiles = [p for p in VALID_PROFILES if p in final_set]
    escalated = bool(escalated_profiles)
    routing_source = f"{routing_base}+diff_escalation" if escalated else routing_base

    return {
        "profiles": profiles,
        "routing_source": routing_source,
        "reasons": reasons,
        "escalated": escalated,
        "requires_visual_evidence": requires_visual and ("product" in profiles),
    }


def evaluate_profile_results(
    required_profiles: Iterable[str],
    *,
    engineering_status: str | None = None,
    product_status: str | None = None,
) -> dict[str, Any]:
    """Evaluate per-profile verdicts fail-closed.

    Overall `ok` is True ONLY when EVERY required profile has status == 'PASS'.
    Distinguishes `NOT_RUN` (halted by an earlier gate) from `UNVERIFIED` (missing proof).
    """
    required = normalize_profiles(list(required_profiles)) or ["engineering"]
    raw_map = {
        "engineering": engineering_status,
        "product": product_status,
    }
    results: dict[str, str] = {}
    blocking: list[str] = []
    unverified_profiles: list[str] = []
    not_run_profiles: list[str] = []

    for prof in required:
        st = (raw_map.get(prof) or "NOT_RUN").strip().upper()
        if st == "APPROVE":
            st = "PASS"
        elif st == "BLOCKED":
            st = "FIX_REQUIRED"
        if st not in PROFILE_STATUSES:
            st = "UNVERIFIED"
        results[prof] = st
        if st != "PASS":
            blocking.append(prof)
        if st == "UNVERIFIED":
            unverified_profiles.append(prof)
        elif st == "NOT_RUN":
            not_run_profiles.append(prof)

    return {
        "ok": len(blocking) == 0,
        "profiles": required,
        "profile_results": results,
        "blocking_profiles": blocking,
        "unverified_profiles": unverified_profiles,
        "not_run_profiles": not_run_profiles,
        "summary": format_profile_summary(results),
    }


def format_profile_summary(profile_results: dict[str, Any]) -> str:
    """Format concise human-readable profile status line for journal & Morning Digest."""
    if not profile_results:
        return ""
    parts: list[str] = []
    for prof in VALID_PROFILES:
        if prof not in profile_results:
            continue
        val = profile_results[prof]
        st = val.get("status", "UNKNOWN") if isinstance(val, dict) else str(val)
        parts.append(f"{prof.capitalize()}: {st}")
    return " · ".join(parts)


_PROFILE_VERDICT_RE = re.compile(
    r"(?mi)^\s*[`*_]*PROFILE_VERDICT\[(engineering|product)\]\s*:\s*([A-Z_]+)[`*_]*\s*$"
)


def parse_profile_verdicts(text: str) -> dict[str, str]:
    """Extract optional per-profile verdict lines (`PROFILE_VERDICT[engineering]: PASS`, etc.)."""
    found: dict[str, str] = {}
    for prof, raw_status in _PROFILE_VERDICT_RE.findall(text or ""):
        key = prof.lower()
        st = raw_status.strip().upper()
        if st == "APPROVE":
            st = "PASS"
        elif st == "BLOCKED":
            st = "FIX_REQUIRED"
        if st in PROFILE_STATUSES:
            # Fail-closed if repeated with conflicting verdicts: non-PASS wins over PASS.
            if key in found and found[key] != st:
                if found[key] == "FIX_REQUIRED" or st == "FIX_REQUIRED":
                    found[key] = "FIX_REQUIRED"
                else:
                    found[key] = "UNVERIFIED"
            else:
                found[key] = st
    return found
