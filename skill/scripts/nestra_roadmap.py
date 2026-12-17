#!/usr/bin/env python3
"""Validate a product direction and compile its evidence-linked roadmap into a Nestra plan."""
from __future__ import annotations

import argparse
import ipaddress
import json
import re
import socket
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from urllib.parse import urlsplit

from nestra_baseline import (
    DELTA_VERDICTS, DIMENSIONS, JOURNEY_PROJECTIONS, QUALITY_TIERS, REQUIRED_THEMES,
    canonical_sha256, compare_journey_structures, validate_baseline, validate_contrast_pairs,
    validate_journey_structure,
)


class PartnerUnavailableError(RuntimeError):
    """Synthesis needs an independent partner."""


def require_partner_synthesis(partner_available: bool, reason: str = "") -> None:
    if partner_available is not True:
        raise PartnerUnavailableError("Partner unavailable for roadmap synthesis" + (f": {reason}" if reason else ""))


def _text(value: object, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _fields(obj: dict, *keys: str) -> None:
    if not isinstance(obj, dict):
        raise ValueError(f"expected an object with fields {', '.join(keys)}")
    for key in keys:
        _text(obj.get(key), key)


def _sha(obj: dict, key: str) -> str:
    value = _text(obj.get(key), key)
    if not re.fullmatch(r"[a-fA-F0-9]{64}", value):
        raise ValueError(f"{key} must be a 64-digit hexadecimal SHA-256")
    return value


def _header(data: dict, versions: tuple[int, ...] = (1,)) -> None:
    _fields(data, "baseline_id")
    if type(data.get("schema_version")) is not int or data["schema_version"] not in versions:
        raise ValueError(f"schema_version must be {' or '.join(map(str, versions))}")
    _sha(data, "baseline_sha256")


def _items(data: dict, key: str, minimum: int = 1) -> list:
    values = data.get(key)
    if not isinstance(values, list) or len(values) < minimum:
        raise ValueError(f"{key} must be a list with at least {minimum} entries")
    return values


def _strings(data: dict, key: str, minimum: int = 1) -> list[str]:
    values = _items(data, key, minimum)
    for value in values:
        _text(value, key)
    return values


def _unique_id(item: dict, seen: set[str]) -> None:
    identifier = item["id"]
    if identifier != identifier.strip() or identifier in seen:
        raise ValueError(f"duplicate id or surrounding whitespace: {identifier!r}")
    seen.add(identifier)


def _check_baseline(data: dict, baseline: dict, label: str) -> None:
    if data["baseline_id"] != baseline["baseline_id"]:
        raise ValueError(f"{label} baseline_id mismatch")
    if data["baseline_sha256"] != canonical_sha256(baseline):
        raise ValueError(f"{label} baseline_sha256 mismatch")


def _hostname(url: str) -> str:
    """Compare hosts independently of scheme, port, case, IPv4/IPv6 encoding and DNS trailing dot."""
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or re.search(r"[\s\\\x00-\x1f]", url)):
        raise ValueError("reference url requires an HTTP(S) hostname")
    # Accessing port also rejects malformed or out-of-range ports.
    _ = parsed.port
    host = parsed.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    if ":" in host:
        v6 = ipaddress.IPv6Address(host)
        return str(v6.ipv4_mapped) if v6.ipv4_mapped is not None else str(v6)
    if not re.fullmatch(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*", host):
        raise ValueError("invalid reference url hostname")
    labels = host.split(".")
    if labels and all(re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", part) for part in labels):
        try:
            return socket.inet_ntoa(socket.inet_aton(host))
        except OSError as exc:
            raise ValueError(f"invalid IPv4 reference hostname: {host!r}") from exc
    return host


_DRAG_PHRASE_RE = re.compile(
    r"\b(drag\w*|swipe\w*|panning|pinch\w*|przeciąg\w*|przesuw\w*)\b"
)
_NON_DRAG_ALT_RE = re.compile(
    r"\b(tap\w*|click\w*|press\w*|enter|space|button\w*|toggle\w*|segment\w*|switch\w*|picker\w*|"
    r"keyboard|key\w*|arrow\w*|tab\b|shortcut\w*|hotkey\w*|voiceover|talkback|assistive|"
    r"single[\s-]*pointer|stepper\w*|menu\w*|radio\w*|"
    r"przycisk\w*|przełącznik\w*|stuknięci\w*|klik\w*|naciśni\w*|klawiatur\w*|klawisz\w*|strzałk\w*|"
    r"wybór|wybierz|pojedyncz\w*)\b"
)


def _validate_accessible_alternative(value: object, field: str, *, gesture: str | None = None) -> str:
    text = _text(value, field).strip()
    norm = " ".join(text.casefold().split())
    if gesture is not None and norm == " ".join(gesture.casefold().split()):
        raise ValueError(f"{field} must provide a non-drag alternative, not repeat gesture")
    clauses = re.split(r"[,.;\n]|\b(?:or|alternatively|instead|lub|albo|zamiast)\b", norm)
    has_non_drag_clause = any(
        _NON_DRAG_ALT_RE.search(clause) and not _DRAG_PHRASE_RE.search(clause)
        for clause in clauses
        if clause.strip()
    )
    if not has_non_drag_clause:
        raise ValueError(
            f"{field} must specify a concrete non-drag single-pointer, keyboard, or assistive control"
        )
    return text


def _clean_fields(obj: dict, *keys: str) -> dict:
    _fields(obj, *keys)
    return {**obj, **{key: obj[key].strip() for key in keys}}


def validate_research(data: dict, *, baseline: dict | None = None) -> dict:
    _header(data)
    if data["baseline_sha256"] != data["baseline_sha256"].lower():
        raise ValueError("research baseline_sha256 must be lowercase")
    findings = None
    if baseline is not None:
        baseline_v = validate_baseline(baseline)
        _check_baseline(data, baseline_v, "research")
        findings = _finding_ids(baseline_v)

    references = []
    ids, hosts, artifacts = set(), set(), set()
    for raw in _items(data, "references", 2):
        _fields(raw, "id")
        _unique_id(raw, ids)
        ref = _clean_fields(raw, "title", "url", "adopt", "reject")
        hosts.add(_hostname(ref["url"]))
        artifact = _sha(ref, "artifact_sha256").lower()
        if artifact in artifacts:
            raise ValueError("duplicate reference artifact_sha256")
        artifacts.add(artifact)
        ref["artifact_sha256"] = artifact
        ref["grammar"] = _clean_fields(ref.get("grammar"), "hierarchy", "navigation", "interaction", "state_transition")
        ref["finding_ids"] = _strings(ref, "finding_ids")
        if findings is not None and not findings.issuperset(ref["finding_ids"]):
            raise ValueError(f"{ref['id']}: unknown baseline finding_ids")
        references.append(ref)
    if len(hosts) < 2:
        raise ValueError("references must include at least two distinct hostnames")

    vision = _clean_fields(data.get("vision"), "product_thesis", "emotional_job", "anti_costume_check")
    removals = []
    for raw in _items(vision, "sacred_cows_removed"):
        removal = _clean_fields(raw, "item", "projection", "reason")
        if removal["projection"] not in JOURNEY_PROJECTIONS:
            raise ValueError("unknown sacred_cows_removed projection")
        removals.append(removal)
    vision["sacred_cows_removed"] = removals
    sig = _clean_fields(
        vision.get("bespoke_signature_object"), "name", "object", "gesture", "data_binding", "accessible_alternative",
    )
    sig["accessible_alternative"] = _validate_accessible_alternative(
        sig["accessible_alternative"],
        "vision.bespoke_signature_object.accessible_alternative",
        gesture=sig["gesture"],
    )
    vision["bespoke_signature_object"] = sig
    return {**data, "references": references, "vision": vision}


def _validate_directions(target: dict, baseline: dict, research: dict) -> set[str]:
    """Return only the projections changed by the chosen direction."""
    fingerprints, chosen_changes = set(), set()
    sig_gesture = research["vision"]["bespoke_signature_object"]["gesture"]
    for proto in target["direction_prototypes"]:
        structure = validate_journey_structure(proto.get("journey_structure"))
        diff = compare_journey_structures(baseline["journey_structure"], structure)
        changed = set(diff["changed_projections"])
        if len(changed) < 2 or not diff["top3_changed"]:
            raise ValueError(f"{proto['id']}: change at least two projections including navigation, steps or primary_object")
        if diff["candidate_sha256"] in fingerprints:
            raise ValueError("duplicate prototype journey fingerprint")
        fingerprints.add(diff["candidate_sha256"])
        if proto["id"] == target["chosen_direction_id"]:
            chosen_changes = changed
        validate_contrast_pairs(proto.get("contrast_pairs"), require_themes=REQUIRED_THEMES)
        _validate_accessible_alternative(
            proto.get("accessible_alternative"),
            f"{proto['id']}.accessible_alternative",
            gesture=sig_gesture,
        )
        _fields(proto.get("buildability"), "data_source", "implementation_mechanism", "fallback_when_missing", "behavior_test")
    claimed = {r["projection"] for r in research["vision"]["sacred_cows_removed"]}
    if claimed - chosen_changes:
        raise ValueError(f"sacred_cows_removed claims unchanged projections: {sorted(claimed - chosen_changes)}")
    return chosen_changes


def _validate_target_changes(data: dict, baseline: dict | None, research: dict | None) -> set[str] | None:
    """Validate against a normalized baseline. Legacy targets have no projection claims."""
    _header(data, (1, 2))
    _fields(data, "product_promise", "primary_owner_decision", "chosen_direction_id", "chosen_rationale")
    for pattern in _items(data, "reference_patterns", 2):
        _fields(pattern, "name", "rationale")
    _fields(data.get("visual_system"), "hierarchy", "typography", "surfaces", "signature_motif")
    _strings(data, "anti_patterns_banned")
    _strings(data, "preserve_strengths", 0)
    _strings(data, "simplified_core_flow")
    ids, frames, theses = set(), set(), set()
    for prototype in _items(data, "direction_prototypes", 2):
        _fields(prototype, "id", "title", "structural_thesis", "journey_id")
        _unique_id(prototype, ids)
        frame = _sha(prototype, "frame_sha256").lower()
        thesis = " ".join(prototype["structural_thesis"].casefold().split())
        if frame in frames:
            raise ValueError("duplicate prototype frame_sha256")
        if thesis in theses:
            raise ValueError("duplicate prototype structural_thesis")
        frames.add(frame)
        theses.add(thesis)
    if data["chosen_direction_id"] not in ids:
        raise ValueError("chosen_direction_id must refer to a direction prototype")
    if data["schema_version"] == 1:
        return None
    _sha(data, "research_sha256")
    if baseline is None or research is None:
        raise ValueError("target v2 requires baseline and research")
    if not baseline.get("journey_structure"):
        raise ValueError("target v2 requires baseline journey_structure")
    _check_baseline(data, baseline, "target")
    research_v = validate_research(research, baseline=baseline)
    if data["research_sha256"] != canonical_sha256(research_v):
        raise ValueError("target research_sha256 mismatch")
    return _validate_directions(data, baseline, research_v)


def validate_target(data: dict, *, baseline: dict | None = None, research: dict | None = None) -> dict:
    baseline_v = validate_baseline(baseline) if baseline is not None else None
    _validate_target_changes(data, baseline_v, research)
    return data


_COSMETIC = re.compile(
    r"\b(colou?rs?|recolou?r\w*|palettes?|hues?|gradients?|backgrounds?|borders?|radius|radii|"
    r"round(?:ed|ing)? corners?|paddings?|margins?|spacing|gaps?|fonts?|typeface|typography|"
    r"(?:text|font|type|icon)\s+sizes?|line\s+height|letter\s+spacing|icons?|iconography|"
    r"glyphs?|shadows?|tints?|opacity|strokes?|cosmetic|restyl\w*|reskin\w*|cień|tł(?:o|a|u|em)|tle|"
    r"(?:rozmiar|wielkoś\w*)\s+(?:tekstu|czcionk\w*|pisma|ikon\w*)|"
    r"(?:kolor|barw|palet|czcionk|obramow|cieni|zaokrągl|odstęp|margines|przemalow|"
    r"kosmetyczn|motyw|gradient|typografi|ikon|piktogram|interlini)\w*)\b"
)
_STRUCTURE = re.compile(
    r"\b(information architecture|ia|hierarchy|flows?|workflows?|navigation|layout|states?|"
    r"decisions?|steps?|screens?|panels?|sections?|columns?|routes?|tabs?|actions?|menus?|"
    r"sidebars?|forms?|journeys?|wizard|checkout|recovery|dashboard|queue|"
    r"(?:nawigacj|przepływ|układ|hierarchi|krok|etap|ekran|panel|sekcj|kolumn|zakładk|"
    r"kart|formularz|ścieżk|akcj|decyzj|widok|kolejk|proces|menu|pole|pola|pól)\w*)\b"
)
_RESHAPE = re.compile(
    r"\b(restructur|reorganiz|reorganis|redesign|rebuild|reorder|regroup|replac|rework|"
    r"rearrang|simplif|collaps|consolidat|merg|combin|split|flatten|remov|eliminat|"
    r"introduc|add|mov|reduc|promot|prioritiz|unif|convert|refram|rerout|"
    r"rethink|creat|shorten|streamlin|new|chang|updat|revis|"
    r"przebud|przeprojekt|przeorganiz|zmień|zmien|zmian|uproś|uprośc|uprosz|połącz|scal|"
    r"rozdziel|podziel|zastąp|usuń|usun|dodaj|przenieś|przenies|skróć|skróc|ogranicz)\w*\b"
)


_STRONG_STRUCT_VERB = re.compile(
    r"\b(replac\w*|restructur\w*|reorganiz\w*|reorganis\w*|redesign\w*|rebuild\w*|collaps\w*|"
    r"consolidat\w*|merg\w*|split\w*|flatten\w*|remov\w*|eliminat\w*|convert\w*|"
    r"zastąp\w*|przebud\w*|przeprojekt\w*|przeorganiz\w*|połącz\w*|scal\w*|rozdziel\w*|"
    r"usuń\w*|usun\w*|zamień\w*|zamien\w*)\b"
)
_COSMETIC_DIRECT_OBJECT = re.compile(
    r"\b(?:replac\w*|remov\w*|zastąp\w*|zamień\w*|zamien\w*|usuń\w*|usun\w*)\s+"
    r"(?:only\s+|just\s+|the\s+|wyłącznie\s+|jedynie\s+|tylko\s+)?"
    r"(?:colou?r\w*|palett\w*|font\w*|text\s+size|"
    r"icon\w*(?!\s+(?:only\s+)?(?:navigation|tab|side)?\s*(?:bar|rail|panel|menu|sidebar|strip)\b)|"
    r"shadow\w*|border\w*|background\w*|gradient\w*|"
    r"kolor\w*|barw\w*|palet\w*|czcionk\w*|rozmiar\w*|ikon\w*|cień|cieni\w*|obramow\w*|tł[oa]\w*|styl\w*)\b"
)


def is_cosmetic_only_change(text: str) -> bool:
    """Look for a separate structural change in English or Polish."""
    words = re.sub(r"[-_]+", " ", text.casefold())
    if not _COSMETIC.search(words):
        return False
    # Check whole-sentence structural replacement (e.g. "Replace icon-only navigation bar with sidebar"
    # or "Zastąp pasek ikon nawigacji bocznym panelem") while still rejecting cosmetic swaps
    # like "Zastąp ikony nawigacji" or "Replace the color of the form".
    positive_full = re.split(r"\b(?:without|no|not|keeping|preserving|bez|nie|zachowując|pozostawiając)\b", words)[0]
    if (
        _STRONG_STRUCT_VERB.search(positive_full)
        and _STRUCTURE.search(positive_full)
        and not _COSMETIC_DIRECT_OBJECT.search(positive_full)
    ):
        # Ensure at least one structural target exists outside cosmetic property nouns
        if re.search(
            r"\b(sidebar\w*|panel\w*|stack\w*|drawer\w*|wizard\w*|tab\s+bar|navigation\s+bar|"
            r"split\s+view|single\s+canvas|flow\w*|workflow\w*|step\w*|screen\w*|journey\w*|"
            r"przepływ\w*|krok\w*|ekran\w*|zakładk\w*|ścieżk\w*|układ\w*)\b",
            positive_full,
        ):
            return False
    separators = r"[,.;\n]|\b(?:and|but|then|plus|with|while|alongside|i|oraz|ale|następnie|przy czym|wraz z)\b"
    for clause in re.split(separators, words):
        clause = re.split(r"\b(?:without|no|not|keeping|preserving|bez|nie|zachowując|pozostawiając)\b", clause)[0]
        if not _COSMETIC.search(clause) and _RESHAPE.search(clause) and _STRUCTURE.search(clause):
            return False
    return True


def _validate_jumps(jumps: object) -> None:
    if not isinstance(jumps, dict) or not jumps:
        raise ValueError("target_dimension_jumps must be a non-empty object")
    for dim, pair in jumps.items():
        if dim not in DIMENSIONS:
            raise ValueError(f"unknown dimension {dim!r}")
        if not isinstance(pair, list) or len(pair) != 2 or any(t not in QUALITY_TIERS for t in pair):
            raise ValueError(f"{dim} requires two quality tiers")
        if QUALITY_TIERS.index(pair[1]) <= QUALITY_TIERS.index(pair[0]):
            raise ValueError(f"{dim} must jump to a strictly higher quality tier")


def _ordered_initiatives(
    data: dict, finding_ids: set[str] | None = None, *, target: dict | None = None,
    baseline: dict | None = None, research: dict | None = None,
) -> list[dict]:
    """Validate all initiatives, then return a deterministic dependency-first order."""
    _header(data)
    _sha(data, "target_sha256")
    changes = None
    if baseline is not None:
        known = _finding_ids(baseline)
        if known is not None:
            finding_ids = known if finding_ids is None else finding_ids & known
    if target is not None:
        changes = _validate_target_changes(target, baseline, research)
        if baseline is not None and target["schema_version"] == 1:
            _check_baseline(target, baseline, "target")
        for key in ("baseline_id", "baseline_sha256"):
            if data[key] != target[key]:
                raise ValueError(f"roadmap {key} mismatch")
        if data["target_sha256"] != canonical_sha256(target):
            raise ValueError("roadmap target_sha256 mismatch")
    elif research is not None:
        validate_research(research, baseline=baseline)
    items = _items(data, "initiatives")
    seen = set()
    for item in items:
        _fields(item, "id", "title", "target_principle", "structural_change", "expected_delta")
        _unique_id(item, seen)
        wave = item.get("wave")
        if type(wave) is not int or wave not in (1, 2, 3):
            raise ValueError("wave must be 1, 2 or 3")
        if type(item.get("vertical_slice")) is not bool:
            raise ValueError("vertical_slice must be a boolean")
        if item.get("effort") not in ("S", "M", "L"):
            raise ValueError("effort must be S, M or L")
        for key in ("finding_ids", "affected_journeys", "acceptance_checks", "evidence_required"):
            _strings(item, key)
        for key in ("preserve", "dependencies", "risk"):
            _strings(item, key, 0)
        if "changed_projections" in item or changes is not None:
            declared = set(_strings(item, "changed_projections"))
            unknown_proj = declared - set(JOURNEY_PROJECTIONS)
            if unknown_proj:
                raise ValueError(f"{item['id']}: unknown changed_projections: {sorted(unknown_proj)}")
            if changes is not None:
                unsupported = declared - changes
                if unsupported:
                    raise ValueError(f"{item['id']}: unsupported changed_projections: {sorted(unsupported)}")
        if finding_ids is not None:
            missing = set(item["finding_ids"]) - finding_ids
            if missing:
                raise ValueError(f"unknown baseline finding_ids: {sorted(missing)}")
        _validate_jumps(item.get("target_dimension_jumps"))
        if (wave == 1 or item["vertical_slice"]) and is_cosmetic_only_change(item["structural_change"]):
            raise ValueError(f"{item['id']}: cosmetic-only structural_change is insufficient")
    if not any(item["wave"] == 1 and item["vertical_slice"] for item in items):
        raise ValueError("wave 1 must contain a vertical_slice initiative")

    by_id = {item["id"]: item for item in items}
    for item in items:
        for dep in item["dependencies"]:
            if dep not in by_id:
                raise ValueError(f"missing dependency {dep!r}")
            if by_id[dep]["wave"] > item["wave"]:
                raise ValueError(f"{item['id']} depends on a later wave: {dep}")
    sorter = TopologicalSorter({key: item["dependencies"] for key, item in by_id.items()})
    try:
        # Stable wave grouping preserves same-wave dependencies. Edges to later waves are forbidden.
        return sorted((by_id[key] for key in sorter.static_order()), key=lambda item: item["wave"])
    except CycleError as exc:
        raise ValueError(f"dependency cycle: {' -> '.join(exc.args[1])}") from exc


def validate_roadmap(
    data: dict, *, baseline_finding_ids: set[str] | None = None, target: dict | None = None,
    baseline: dict | None = None, research: dict | None = None,
) -> dict:
    # Standalone v1 roadmap checks also accept a findings-only baseline.
    if target is not None and baseline is not None:
        baseline = validate_baseline(baseline)
    _ordered_initiatives(data, baseline_finding_ids, target=target, baseline=baseline, research=research)
    return data


def _select(items: list[dict], wave: int | None, initiative_ids: list[str] | None) -> list[dict]:
    if wave is not None and (type(wave) is not int or wave not in (1, 2, 3)):
        raise ValueError("wave must be 1, 2 or 3")
    selected = {i["id"] for i in items if wave is None or i["wave"] == wave}
    if initiative_ids is not None:
        requested = set(_strings({"initiative_ids": initiative_ids}, "initiative_ids"))
        if requested - selected:
            raise ValueError(f"unknown initiatives in selection: {sorted(requested - selected)}")
        selected = requested
    if not selected:
        raise ValueError("no initiatives in selected wave")
    for item in reversed(items):
        if item["id"] in selected:
            selected.update(item["dependencies"])
    return [i for i in items if i["id"] in selected]


def _finding_ids(baseline: dict) -> set[str] | None:
    if "findings" not in baseline:
        return None
    ids = set()
    for finding in _items(baseline, "findings", 0):
        if not isinstance(finding, dict):
            raise ValueError("baseline findings must be objects")
        ids.add(_text(finding.get("id", finding.get("finding_id")), "finding id"))
    return ids


def compile_roadmap_to_plan(
    *, roadmap: dict, target: dict, baseline: dict, goal: str, research: dict | None = None,
    wave: int | None = None, initiative_ids: list[str] | None = None,
    default_check: list[str], limits: dict | None = None, permissions: dict | None = None,
) -> dict:
    """Bind the complete source documents, even when compiling only a subset."""
    from nestra_profiles import resolve_profiles
    from nestra_run import normalize_and_validate_plan

    baseline_norm = validate_baseline(baseline)
    if target is None:
        raise ValueError("compile-plan requires a target")
    ordered = _ordered_initiatives(roadmap, target=target, baseline=baseline_norm, research=research)
    selected = _select(ordered, wave, initiative_ids)
    criteria, milestones = [], []
    direction = next(p for p in target["direction_prototypes"] if p["id"] == target["chosen_direction_id"])
    for item in selected:
        covers = []
        for n, check in enumerate(item["acceptance_checks"], 1):
            cid = f"{item['id']}.{n}"
            covers.append(cid)
            criteria.append({"id": cid, "text": check, "check": default_check})
        risk = sorted({"ui", "ux-journey", *(r.lower().strip() for r in item["risk"])})
        jumps = ", ".join(f"{key} {a} -> {b}" for key, (a, b) in sorted(item["target_dimension_jumps"].items()))
        task = "\n".join([
            item["structural_change"],
            f"Direction: {direction['title']} — {direction['structural_thesis']}",
            f"Principle: {item['target_principle']}",
            f"Journeys: {', '.join(item['affected_journeys'])}",
            f"Expected delta: {item['expected_delta']} ({jumps})",
            f"Preserve: {', '.join(target['preserve_strengths'] + item['preserve'])}",
            f"Evidence: {', '.join(item['evidence_required'])}",
        ])
        profiles = resolve_profiles(risk=risk, task=task + "\n" + " ".join(risk))["profiles"]
        milestones.append({"id": item["id"], "title": item["title"], "task": task,
                           "covers": covers, "risk": risk, "profiles": profiles})
    plan = normalize_and_validate_plan({
        "schema_version": "0.6", "goal": goal, "criteria": criteria, "milestones": milestones,
        "limits": {} if limits is None else limits,
        "permissions": {} if permissions is None else permissions,
    })
    plan["product_upgrade"] = {
        "baseline_id": baseline_norm["baseline_id"], "baseline_sha256": target["baseline_sha256"],
        "target_sha256": roadmap["target_sha256"], "roadmap_sha256": canonical_sha256(roadmap),
        "chosen_direction_id": direction["id"], "initiative_ids": [i["id"] for i in selected],
    }
    if target["schema_version"] == 2:
        # Already verified against the canonical research document by _validate_target_changes.
        plan["product_upgrade"]["research_sha256"] = target["research_sha256"]
    elif research is not None:
        plan["product_upgrade"]["research_sha256"] = canonical_sha256(validate_research(research, baseline=baseline_norm))
    return plan


def export_initiatives_to_idea_hive_payload(roadmap: dict, *, version: str = "v0.18.0") -> list[dict]:
    validate_roadmap(roadmap)
    if len(_text(version, "version")) > 32:
        raise ValueError("candidate_version exceeds 32 characters")
    ideas = []
    for item in roadmap["initiatives"]:
        note = f"Baseline {roadmap['baseline_id']} / initiative {item['id']} / wave {item['wave']}"
        if len(note) > 512:
            raise ValueError("candidate_note exceeds 512 characters")
        ideas.append({
            "text": f"{item['title']} — {item['structural_change']}"[:1024],
            "why": f"{item['expected_delta']} ({item['target_principle']})"[:1024],
            "candidate_version": version, "candidate_note": note,
        })
    return ideas


def _load(path: Path) -> dict:
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return obj


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate-research", "validate-target", "validate-roadmap", "export-ideas"):
        sub = commands.add_parser(name)
        key = "roadmap" if name == "export-ideas" else name.removeprefix("validate-")
        inputs = sub.add_mutually_exclusive_group(required=True)
        inputs.add_argument("path", nargs="?", type=Path)
        inputs.add_argument(f"--{key}", dest="source", type=Path)
        if name.startswith("validate-"):
            sub.add_argument("--json", action="store_true", help="Emit JSON (default)")
            sub.add_argument("--baseline", type=Path)
        if name in ("validate-target", "validate-roadmap"):
            sub.add_argument("--research", type=Path)
        if name == "validate-roadmap":
            sub.add_argument("--target", type=Path)
        if name == "export-ideas":
            sub.add_argument("--version", default="v0.18.0")
            sub.add_argument("--out", "--output", type=Path)
    compile_cmd = commands.add_parser("compile-plan")
    for key in ("baseline", "target", "roadmap"):
        compile_cmd.add_argument(f"--{key}", type=Path, required=True)
    compile_cmd.add_argument("--research", type=Path)
    compile_cmd.add_argument("--goal", required=True)
    compile_cmd.add_argument("--wave", type=int, choices=(1, 2, 3))
    compile_cmd.add_argument("--initiative-id", action="append", dest="initiative_ids")
    compile_cmd.add_argument("--default-check", "--check-json", required=True, type=json.loads,
                             help='JSON argv, e.g. ["python3","-m","unittest"]')
    compile_cmd.add_argument("--limits", type=json.loads)
    compile_cmd.add_argument("--permissions", type=json.loads)
    compile_cmd.add_argument("--out", "--output", type=Path)
    args = parser.parse_args(argv)
    try:
        baseline = _load(args.baseline) if getattr(args, "baseline", None) else None
        research = _load(args.research) if getattr(args, "research", None) else None
        if args.command == "compile-plan":
            result = compile_roadmap_to_plan(
                roadmap=_load(args.roadmap), target=_load(args.target), baseline=baseline, research=research,
                goal=args.goal, wave=args.wave, initiative_ids=args.initiative_ids,
                default_check=args.default_check, limits=args.limits, permissions=args.permissions,
            )
        else:
            data = _load(args.path or args.source)
            if args.command == "validate-research":
                result = validate_research(data, baseline=baseline)
            elif args.command == "validate-target":
                result = validate_target(data, baseline=baseline, research=research)
            elif args.command == "validate-roadmap":
                target = _load(args.target) if args.target else None
                result = validate_roadmap(data, target=target, baseline=baseline, research=research)
            else:
                result = export_initiatives_to_idea_hive_payload(data, version=args.version)
        output = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
        if getattr(args, "out", None):
            args.out.write_text(output, encoding="utf-8")
        else:
            print(output, end="")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
