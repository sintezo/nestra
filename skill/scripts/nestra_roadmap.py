#!/usr/bin/env python3
"""Validate a product direction and compile its evidence-linked roadmap into a Nestra plan."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

DIMENSIONS = ("visual_identity", "craft_hierarchy", "ux_friction",
              "information_architecture", "state_completeness", "theme_polish")
QUALITY_TIERS = ("BROKEN", "FUNCTIONAL_GENERIC", "COHESIVE", "CRAFT")
DELTA_VERDICTS = ("LEAP", "TIE_NO_LEAP", "REGRESSION", "UNVERIFIED")


def canonical_sha256(obj: object) -> str:
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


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


def _header(data: dict) -> None:
    _fields(data, "baseline_id")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("schema_version must be 1")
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


def validate_target(data: dict) -> dict:
    _header(data)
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
    return data


_COSMETIC = re.compile(
    r"\b(colou?rs?|recolou?r\w*|palettes?|hues?|gradients?|backgrounds?|borders?|radius|radii|"
    r"round(?:ed|ing)? corners?|paddings?|margins?|spacing|gaps?|fonts?|typeface|typography|"
    r"shadows?|tints?|opacity|strokes?|cosmetic|restyl\w*|reskin\w*)\b"
)
_STRUCTURE = re.compile(
    r"\b(information architecture|ia|hierarchy|flows?|workflows?|navigation|layout|states?|"
    r"decisions?|steps?|screens?|panels?|sections?|columns?|routes?|tabs?|actions?|menus?|"
    r"sidebars?|forms?|journeys?|wizard|checkout|recovery|dashboard|queue)\b"
)
_RESHAPE = re.compile(
    r"\b(restructur|reorganiz|reorganis|redesign|rebuild|reorder|regroup|replac|rework|"
    r"rearrang|simplif|collaps|consolidat|merg|combin|split|flatten|remov|eliminat|"
    r"introduc|add|mov|reduc|promot|prioritiz|unif|convert|refram|rerout|"
    r"rethink|creat|shorten|streamlin|new|chang|updat|revis)\w*\b"
)


def is_cosmetic_only_change(text: str) -> bool:
    """Conservative English heuristic. A navigation icon tint alone is still cosmetic."""
    words = re.sub(r"[-_]+", " ", text.casefold())
    if not _COSMETIC.search(words):
        return False
    for clause in re.split(r"[,.;\n]|\b(?:and|but|then|plus|with|while|alongside)\b", words):
        clause = re.split(r"\b(?:without|no|not|keeping|preserving)\b", clause)[0]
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


def _ordered_initiatives(data: dict, finding_ids: set[str] | None = None) -> list[dict]:
    """Validate all initiatives, then return a deterministic dependency-first order."""
    _header(data)
    _sha(data, "target_sha256")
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


def validate_roadmap(data: dict, *, baseline_finding_ids: set[str] | None = None) -> dict:
    _ordered_initiatives(data, baseline_finding_ids)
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
    *, roadmap: dict, target: dict, baseline: dict, goal: str,
    wave: int | None = None, initiative_ids: list[str] | None = None,
    default_check: list[str], limits: dict | None = None, permissions: dict | None = None,
) -> dict:
    """Bind the complete source documents, even when compiling only a subset."""
    from nestra_baseline import validate_baseline
    from nestra_profiles import resolve_profiles
    from nestra_run import normalize_and_validate_plan

    target_norm = validate_target(target)
    baseline_norm = validate_baseline(baseline)
    if target_norm["baseline_sha256"] != canonical_sha256(baseline_norm):
        raise ValueError("target baseline_sha256 mismatch")
    ordered = _ordered_initiatives(roadmap, _finding_ids(baseline_norm))
    baseline_id = target_norm["baseline_id"]
    if roadmap["baseline_id"] != baseline_id or baseline_norm["baseline_id"] != baseline_id:
        raise ValueError("baseline_id mismatch")
    if roadmap["baseline_sha256"] != target_norm["baseline_sha256"]:
        raise ValueError("roadmap baseline_sha256 mismatch")
    if roadmap["target_sha256"] != canonical_sha256(target_norm):
        raise ValueError("roadmap target_sha256 mismatch")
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
        "baseline_id": baseline_id, "baseline_sha256": target["baseline_sha256"],
        "target_sha256": roadmap["target_sha256"], "roadmap_sha256": canonical_sha256(roadmap),
        "chosen_direction_id": direction["id"], "initiative_ids": [i["id"] for i in selected],
    }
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
    for name in ("validate-target", "validate-roadmap", "export-ideas"):
        sub = commands.add_parser(name)
        key = "target" if name == "validate-target" else "roadmap"
        inputs = sub.add_mutually_exclusive_group(required=True)
        inputs.add_argument("path", nargs="?", type=Path)
        inputs.add_argument(f"--{key}", dest="source", type=Path)
        if name == "validate-roadmap":
            sub.add_argument("--baseline", type=Path)
        if name == "export-ideas":
            sub.add_argument("--version", default="v0.18.0")
            sub.add_argument("--out", "--output", type=Path)
    compile_cmd = commands.add_parser("compile-plan")
    for key in ("baseline", "target", "roadmap"):
        compile_cmd.add_argument(f"--{key}", type=Path, required=True)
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
        if args.command == "compile-plan":
            result = compile_roadmap_to_plan(
                roadmap=_load(args.roadmap), target=_load(args.target), baseline=_load(args.baseline),
                goal=args.goal, wave=args.wave, initiative_ids=args.initiative_ids,
                default_check=args.default_check, limits=args.limits, permissions=args.permissions,
            )
        else:
            data = _load(args.path or args.source)
            if args.command == "validate-target":
                result = validate_target(data)
            elif args.command == "validate-roadmap":
                ids = _finding_ids(_load(args.baseline)) if args.baseline else None
                result = validate_roadmap(data, baseline_finding_ids=ids)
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
