#!/usr/bin/env python3
"""Nestra v0.18.0 — Product Baseline, Evidence Importer, Blind Compare Pack & Delta Engine.

Project-agnostic product-building core:
- `capture.json`  : SHA-256 provenance & variant coverage across Light/Dark/viewport/text_scale/states
- `baseline.json` : 6 anchored behavioral dimensions (BROKEN | FUNCTIONAL_GENERIC | COHESIVE | CRAFT),
                    evidence-backed measurement/observation/hypothesis findings, strengths[] & coverage_gaps[]
                    — intentionally ZERO global numeric Product Score.
- `delta.json`    : Fail-closed BEFORE vs AFTER evaluation (LEAP | TIE_NO_LEAP | REGRESSION | UNVERIFIED),
                    strict no-regression check across all 6 dimensions, Tier 1 owner blind vote,
                    and Tier 2 external human panel aggregation (honestly UNVERIFIED until imported).
- Blind Pack      : Randomized, anonymized self-contained HTML comparison pack (A/B/C or Before/After)
                    with separated `blind_key.json` so neither reviewer nor owner sees version labels.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import random
import re
import sys
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1

DIMENSIONS: tuple[str, ...] = (
    "visual_identity",
    "craft_hierarchy",
    "ux_friction",
    "information_architecture",
    "state_completeness",
    "theme_polish",
)

QUALITY_TIERS: tuple[str, ...] = (
    "BROKEN",
    "FUNCTIONAL_GENERIC",
    "COHESIVE",
    "CRAFT",
)
TIER_ORDER: dict[str, int] = {tier: idx for idx, tier in enumerate(QUALITY_TIERS)}

EVIDENCE_KINDS: tuple[str, ...] = ("measurement", "observation", "hypothesis")
DELTA_VERDICTS: tuple[str, ...] = ("LEAP", "TIE_NO_LEAP", "REGRESSION", "UNVERIFIED")
REQUIRED_THEMES: tuple[str, ...] = ("light", "dark")

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_STRUCT_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_BLIND_LABELS: tuple[str, ...] = ("Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta")

JOURNEY_PROJECTIONS: tuple[str, ...] = (
    "navigation",
    "steps",
    "primary_object",
    "visible_fields",
    "primary_actions",
)
TOP3_PROJECTIONS: tuple[str, ...] = ("navigation", "steps", "primary_object")

NAVIGATION_PATTERNS: tuple[str, ...] = (
    "tab_bar",
    "stack",
    "sidebar",
    "top_nav",
    "single_canvas",
    "split_view",
    "command_palette",
    "wizard_linear",
    "drawer",
    "hybrid",
)

STEP_ROLES: tuple[str, ...] = (
    "entry",
    "overview",
    "triage",
    "inspect",
    "compare",
    "compose",
    "configure",
    "decide",
    "confirm",
    "execute",
    "monitor",
    "recover",
    "empty",
    "error",
    "complete",
)

PRIMARY_OBJECT_KINDS: tuple[str, ...] = (
    "form",
    "table_list",
    "card_feed",
    "visual_artifact",
    "comparison_seam",
    "canvas",
    "timeline",
    "document",
    "conversation",
    "media_player",
    "map",
    "dashboard",
    "metric_dial",
)

ACTION_VERBS: tuple[str, ...] = (
    "approve",
    "reject",
    "compare",
    "steer",
    "create",
    "edit",
    "delete",
    "filter",
    "search",
    "navigate",
    "inspect",
    "configure",
    "share",
    "export",
    "retry",
    "pause",
    "resume",
    "undo",
)


def canonical_sha256(obj: Any) -> str:
    """Deterministic SHA-256 over canonical JSON."""
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _reject_symlink_path(path: Path, label: str = "file") -> None:
    """Refuse symlinks on the target path itself (checked BEFORE any .resolve())."""
    if path.is_symlink():
        raise ValueError(f"{label} must not be a symlink: {path}")


def file_sha256(path: Path) -> str:
    """Compute SHA-256 of a regular, non-symlink file."""
    _reject_symlink_path(path, "artifact")
    if not path.is_file():
        raise ValueError(f"artifact must be a regular non-symlink file: {path}")
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _require_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _require_sha256(value: Any, field: str) -> str:
    s = _require_str(value, field).lower()
    if not _SHA256_RE.match(s):
        raise ValueError(f"{field} must be a 64-character lowercase hex SHA-256")
    return s


def _require_id(value: Any, field: str) -> str:
    s = _require_str(value, field)
    if not _SAFE_ID_RE.match(s):
        raise ValueError(f"{field} contains invalid characters: {s!r}")
    return s


def _read_json_no_symlink(path: Path) -> Any:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"JSON file must be a regular non-symlink file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing to write through symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. capture.json — Project-agnostic manifest importer & validator
# ---------------------------------------------------------------------------

def validate_capture(data: Any) -> dict[str, Any]:
    """Validate a `capture.json` payload and compute completeness / coverage_gaps."""
    if not isinstance(data, dict):
        raise ValueError("capture.json must be a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"capture.json schema_version must be {SCHEMA_VERSION}")

    baseline_id = _require_id(data.get("baseline_id"), "baseline_id")
    raw_sub = data.get("subject")
    if not isinstance(raw_sub, dict):
        raise ValueError("capture.subject must be an object")
    subject = {
        "commit": _require_str(raw_sub.get("commit"), "subject.commit"),
        "build_sha256": _require_sha256(raw_sub.get("build_sha256"), "subject.build_sha256"),
        "fixture_sha256": _require_sha256(raw_sub.get("fixture_sha256"), "subject.fixture_sha256"),
        "platform": _require_str(raw_sub.get("platform"), "subject.platform").lower(),
    }

    raw_journeys = data.get("journeys")
    if not isinstance(raw_journeys, list) or not raw_journeys:
        raise ValueError("capture.journeys must be a non-empty list")

    req_themes = data.get("required_themes", list(REQUIRED_THEMES))
    if not isinstance(req_themes, list) or not req_themes or not all(isinstance(t, str) and t.strip() for t in req_themes):
        raise ValueError("capture.required_themes must be a non-empty list of strings")
    req_themes_norm = [t.strip().lower() for t in req_themes]

    journeys: list[dict[str, Any]] = []
    coverage_gaps: list[str] = list(data.get("coverage_gaps") or [])
    seen_journeys: set[str] = set()

    for j_idx, raw_j in enumerate(raw_journeys):
        if not isinstance(raw_j, dict):
            raise ValueError(f"journeys[{j_idx}] must be an object")
        jid = _require_id(raw_j.get("id"), f"journeys[{j_idx}].id")
        if jid in seen_journeys:
            raise ValueError(f"duplicate journey id: {jid}")
        seen_journeys.add(jid)
        user_goal = _require_str(raw_j.get("user_goal"), f"journeys[{j_idx}].user_goal")
        raw_variants = raw_j.get("variants")
        if not isinstance(raw_variants, list) or not raw_variants:
            coverage_gaps.append(f"journey:{jid}:missing_variants")
            journeys.append({"id": jid, "user_goal": user_goal, "variants": []})
            continue

        variants: list[dict[str, Any]] = []
        seen_themes: set[str] = set()
        for v_idx, raw_v in enumerate(raw_variants):
            if not isinstance(raw_v, dict):
                raise ValueError(f"journeys[{j_idx}].variants[{v_idx}] must be an object")
            theme = _require_str(raw_v.get("theme"), f"journeys[{j_idx}].variants[{v_idx}].theme").lower()
            seen_themes.add(theme)
            vp = raw_v.get("viewport")
            if not isinstance(vp, list) or len(vp) != 2 or not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in vp):
                raise ValueError(f"journeys[{j_idx}].variants[{v_idx}].viewport must be [width, height] positive ints")
            text_scale = raw_v.get("text_scale", 1.0)
            if isinstance(text_scale, bool) or not isinstance(text_scale, (int, float)) or text_scale <= 0:
                raise ValueError(f"journeys[{j_idx}].variants[{v_idx}].text_scale must be > 0")
            raw_steps = raw_v.get("steps")
            if not isinstance(raw_steps, list) or not raw_steps:
                coverage_gaps.append(f"journey:{jid}/{theme}:missing_steps")
                variants.append({
                    "theme": theme,
                    "viewport": list(vp),
                    "text_scale": round(float(text_scale), 3),
                    "status": "UNVERIFIED",
                    "steps": [],
                })
                continue

            steps: list[dict[str, Any]] = []
            variant_missing = False
            for s_idx, raw_s in enumerate(raw_steps):
                if not isinstance(raw_s, dict):
                    raise ValueError(f"journeys[{j_idx}].variants[{v_idx}].steps[{s_idx}] must be an object")
                sid = _require_id(raw_s.get("id"), f"steps[{s_idx}].id")
                frame_sha = raw_s.get("frame_sha256")
                if frame_sha:
                    frame_sha = _require_sha256(frame_sha, f"steps[{s_idx}].frame_sha256")
                else:
                    variant_missing = True
                    coverage_gaps.append(f"step:{jid}/{theme}/{sid}:missing_frame")
                    frame_sha = None
                step_obj: dict[str, Any] = {
                    "id": sid,
                    "action": str(raw_s.get("action") or "").strip(),
                    "expected": str(raw_s.get("expected") or "").strip(),
                    "observed": str(raw_s.get("observed") or "").strip(),
                    "frame_sha256": frame_sha,
                    "frame_path": str(raw_s.get("frame_path") or "").strip(),
                    "semantics_ref": str(raw_s.get("semantics_ref") or "").strip(),
                    "elapsed_ms": int(raw_s.get("elapsed_ms", 0)),
                    "scrolls_needed": int(raw_s.get("scrolls_needed", 0)),
                    "taps_needed": int(raw_s.get("taps_needed", 0)),
                }
                if raw_s.get("state"):
                    step_obj["state"] = str(raw_s["state"]).strip().lower()
                steps.append(step_obj)

            v_status = "UNVERIFIED" if variant_missing else "COMPLETE"
            variant_obj: dict[str, Any] = {
                "theme": theme,
                "viewport": list(vp),
                "text_scale": round(float(text_scale), 3),
                "status": v_status,
                "steps": steps,
            }
            if raw_v.get("storyboard_path"):
                variant_obj["storyboard_path"] = str(raw_v["storyboard_path"]).strip()
            if raw_v.get("storyboard_sha256"):
                variant_obj["storyboard_sha256"] = _require_sha256(
                    raw_v["storyboard_sha256"], f"journeys[{j_idx}].variants[{v_idx}].storyboard_sha256"
                )
            variants.append(variant_obj)

        for req_theme in req_themes_norm:
            if req_theme not in seen_themes:
                coverage_gaps.append(f"journey:{jid}:missing_theme:{req_theme}")

        journeys.append({"id": jid, "user_goal": user_goal, "variants": variants})

    dedup_gaps = sorted(set(str(g).strip() for g in coverage_gaps if str(g).strip()))
    raw_status = str(data.get("status") or "").strip().upper()
    status = "UNVERIFIED" if (dedup_gaps or raw_status == "UNVERIFIED") else "COMPLETE"
    return {
        "schema_version": SCHEMA_VERSION,
        "baseline_id": baseline_id,
        "subject": subject,
        "required_themes": req_themes_norm,
        "status": status,
        "journeys": journeys,
        "coverage_gaps": dedup_gaps,
    }


def import_capture_from_dir(
    *,
    capture_dir: Path,
    baseline_id: str,
    commit: str,
    platform: str,
    build_sha256: str | None = None,
    fixture_sha256: str | None = None,
    default_viewport: tuple[int, int] = (390, 844),
    required_themes: list[str] | None = None,
) -> dict[str, Any]:
    """Import a project-agnostic capture directory into a canonical `capture.json`.

    Supports:
    1. Existing `journey_manifest.json` (e.g. XCUITest or Playwright journey runner output).
    2. Flat directories of `storyboard_<journey>_<theme>.png` / `<journey>_<theme>_<step>.png` / `living_eyes_*.png`.
    """
    capture_dir = capture_dir.resolve()
    if not capture_dir.is_dir():
        raise ValueError(f"capture directory does not exist: {capture_dir}")

    manifest_path = None
    raw_manifest = None
    for cand in ("journey_manifest.json", "manifest.json"):
        p_cand = capture_dir / cand
        if p_cand.is_file() and not p_cand.is_symlink():
            parsed = _read_json_no_symlink(p_cand)
            if isinstance(parsed, dict) and isinstance(parsed.get("journeys"), list):
                manifest_path = p_cand
                raw_manifest = parsed
                break
    journeys_map: dict[str, dict[str, Any]] = {}

    if manifest_path is not None and isinstance(raw_manifest, dict):
        entries = raw_manifest.get("journeys")
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                jid = str(entry.get("journey") or entry.get("id") or "journey").strip()
                theme = str(entry.get("appearance") or entry.get("theme") or "light").strip().lower()
                goal = str(entry.get("user_goal") or f"Complete {jid} journey").strip()
                frames_dir_rel = str(entry.get("frames_dir") or "").strip()
                frames_root = (capture_dir / frames_dir_rel) if frames_dir_rel else capture_dir
                raw_frames = entry.get("frames") or entry.get("steps") or []
                vp = entry.get("viewport")
                if not (isinstance(vp, list) and len(vp) == 2):
                    first_fr = raw_frames[0] if raw_frames and isinstance(raw_frames[0], dict) else {}
                    if isinstance(first_fr.get("width"), int) and isinstance(first_fr.get("height"), int) and first_fr["width"] > 0 and first_fr["height"] > 0:
                        vp = [int(first_fr["width"]), int(first_fr["height"])]
                    else:
                        vp = list(default_viewport)
                steps: list[dict[str, Any]] = []
                for idx, fr in enumerate(raw_frames):
                    if not isinstance(fr, dict):
                        continue
                    fname = str(fr.get("filename") or fr.get("file") or fr.get("frame_path") or "").strip()
                    fpath = (frames_root / fname) if fname else None
                    fsha = file_sha256(fpath) if (fpath and fpath.is_file() and not fpath.is_symlink()) else None
                    sid = str(fr.get("id") or fr.get("slug") or fr.get("label") or f"step_{idx + 1:02d}")
                    sid_clean = re.sub(r"[^A-Za-z0-9._-]+", "_", sid).strip("_") or f"step_{idx + 1:02d}"
                    steps.append({
                        "id": sid_clean[:80],
                        "action": str(fr.get("action") or fr.get("label") or sid_clean),
                        "expected": str(fr.get("expected") or ""),
                        "observed": str(fr.get("observed") or fr.get("screen") or ""),
                        "frame_sha256": fsha,
                        "frame_path": str(fpath.relative_to(capture_dir)) if (fpath and fpath.is_file() and not fpath.is_symlink()) else fname,
                        "semantics_ref": str(fr.get("semantics_ref") or ""),
                        "elapsed_ms": int(fr.get("elapsed_ms", 0)),
                        "scrolls_needed": int(fr.get("scrolls_needed", 0)),
                        "taps_needed": int(fr.get("taps_needed", 0)),
                    })
                sb_name = str(entry.get("storyboard") or f"storyboard_{jid}_{theme}.png")
                sb_path = capture_dir / sb_name
                v_obj: dict[str, Any] = {
                    "theme": theme,
                    "viewport": list(vp),
                    "text_scale": float(entry.get("text_scale", 1.0)),
                    "steps": steps,
                }
                if sb_path.is_file() and not sb_path.is_symlink():
                    v_obj["storyboard_path"] = str(sb_path.relative_to(capture_dir))
                    v_obj["storyboard_sha256"] = file_sha256(sb_path)
                j_bucket = journeys_map.setdefault(jid, {"id": jid, "user_goal": goal, "variants": []})
                j_bucket["variants"].append(v_obj)

    if not journeys_map:
        pngs = sorted(p for p in capture_dir.glob("*.png") if p.is_file() and not p.is_symlink())
        flat_pngs = [p for p in pngs if not re.match(r"^storyboard_(.+)_(light|dark)$", p.stem, re.I)]
        flat_stems_lower = {p.stem.lower() for p in flat_pngs}

        def _parse_flat_stem(stem: str) -> tuple[str, str, str]:
            token_matches = list(re.finditer(r"(?<=[_-])(light|dark)(?=$|[_-])", stem, re.I))
            chosen = None
            for m in reversed(token_matches):
                tok = m.group(1).lower()
                opp = "dark" if tok == "light" else "light"
                counterpart = (stem[:m.start(1)] + opp + stem[m.end(1):]).lower()
                if counterpart in flat_stems_lower:
                    chosen = m
                    break
            if chosen is None and token_matches:
                chosen = token_matches[-1]
            if chosen is not None:
                jid_raw = stem[:chosen.start(1)].rstrip("_-")
                theme = chosen.group(1).lower()
                step_raw = stem[chosen.end(1):].lstrip("_-") or "frame_01"
                return jid_raw, theme, step_raw
            return stem, ("dark" if "dark" in stem.lower() else "light"), "frame_01"

        for p in pngs:
            stem = p.stem
            m_sb = re.match(r"^storyboard_(.+)_(light|dark)$", stem, re.I)
            if m_sb:
                jid, theme = m_sb.group(1), m_sb.group(2).lower()
                fsha = file_sha256(p)
                j_bucket = journeys_map.setdefault(jid, {"id": jid, "user_goal": f"Complete {jid} journey", "variants": []})
                j_bucket["variants"].append({
                    "theme": theme,
                    "viewport": list(default_viewport),
                    "text_scale": 1.0,
                    "storyboard_path": p.name,
                    "storyboard_sha256": fsha,
                    "steps": [{
                        "id": "storyboard_overview",
                        "action": f"Inspect {jid} ({theme})",
                        "expected": "Cohesive journey",
                        "observed": p.name,
                        "frame_sha256": fsha,
                        "frame_path": p.name,
                        "semantics_ref": "",
                        "elapsed_ms": 0,
                        "scrolls_needed": 0,
                        "taps_needed": 0,
                    }],
                })
            else:
                jid_raw, theme, step_raw = _parse_flat_stem(stem)
                jid = re.sub(r"[^A-Za-z0-9._-]+", "_", jid_raw).strip("_")[:64] or "capture"
                step_id = re.sub(r"[^A-Za-z0-9._-]+", "_", step_raw).strip("_")[:64] or "frame_01"
                fsha = file_sha256(p)
                j_bucket = journeys_map.setdefault(jid, {"id": jid, "user_goal": f"Inspect {jid}", "variants": []})
                existing_v = next((v for v in j_bucket["variants"] if v["theme"] == theme), None)
                step_entry = {
                    "id": step_id,
                    "action": f"Capture {p.name}",
                    "expected": "Rendered UI",
                    "observed": p.name,
                    "frame_sha256": fsha,
                    "frame_path": p.name,
                    "semantics_ref": "",
                    "elapsed_ms": 0,
                    "scrolls_needed": 0,
                    "taps_needed": 0,
                }
                if existing_v is not None:
                    existing_v["steps"].append(step_entry)
                else:
                    j_bucket["variants"].append({
                        "theme": theme,
                        "viewport": list(default_viewport),
                        "text_scale": 1.0,
                        "steps": [step_entry],
                    })

    if not journeys_map:
        raise ValueError(f"no journey_manifest.json or PNG captures found in {capture_dir}")

    all_hashes = [
        s["frame_sha256"]
        for j in journeys_map.values()
        for v in j["variants"]
        for s in v["steps"]
        if s.get("frame_sha256")
    ]
    computed_build = build_sha256 or canonical_sha256({"commit": commit, "platform": platform})
    computed_fixture = fixture_sha256 or canonical_sha256({"frames": sorted(all_hashes)})

    payload = {
        "schema_version": SCHEMA_VERSION,
        "baseline_id": baseline_id,
        "subject": {
            "commit": commit,
            "build_sha256": computed_build,
            "fixture_sha256": computed_fixture,
            "platform": platform,
        },
        "required_themes": required_themes or list(REQUIRED_THEMES),
        "journeys": [journeys_map[k] for k in sorted(journeys_map.keys())],
    }
    return validate_capture(payload)


# ---------------------------------------------------------------------------
# 2. baseline.json — 6-dimension behavioral rubric + evidence-backed findings
# ---------------------------------------------------------------------------

def _collect_capture_refs(capture: dict[str, Any]) -> set[str]:
    refs: set[str] = set()
    for j in capture.get("journeys", []):
        jid = j["id"]
        refs.add(jid)
        for v in j.get("variants", []):
            theme = v["theme"]
            refs.add(f"{jid}/{theme}")
            for s in v.get("steps", []):
                refs.add(f"{jid}/{theme}/{s['id']}")
    return refs


def validate_baseline(data: Any, *, capture: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate `baseline.json` — strictly NO global numeric Product Score; requires pixel evidence."""
    if not isinstance(data, dict):
        raise ValueError("baseline.json must be a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"baseline.json schema_version must be {SCHEMA_VERSION}")
    for forbidden in ("product_score", "overall_score", "global_score", "score_10"):
        if forbidden in data:
            raise ValueError(f"baseline.json forbids vanity global numeric score field: {forbidden}")

    baseline_id = _require_id(data.get("baseline_id"), "baseline_id")
    capture_sha = _require_sha256(data.get("capture_sha256"), "capture_sha256")
    valid_refs: set[str] | None = None
    capture_gaps: list[str] = []
    capture_unverified = False
    if capture is not None:
        cap_v = validate_capture(capture)
        expected_cap_sha = canonical_sha256(cap_v)
        if capture_sha != expected_cap_sha:
            raise ValueError(f"baseline.capture_sha256 mismatch: expected {expected_cap_sha}, got {capture_sha}")
        if baseline_id != cap_v["baseline_id"]:
            raise ValueError(f"baseline_id mismatch between baseline ({baseline_id}) and capture ({cap_v['baseline_id']})")
        valid_refs = _collect_capture_refs(cap_v)
        capture_gaps = list(cap_v.get("coverage_gaps") or [])
        capture_unverified = cap_v["status"] != "COMPLETE"

    raw_dims = data.get("dimensions")
    if not isinstance(raw_dims, dict):
        raise ValueError("baseline.dimensions must be an object keyed by all 6 dimensions")
    missing_dims = [d for d in DIMENSIONS if d not in raw_dims]
    extra_dims = [d for d in raw_dims if d not in DIMENSIONS]
    if missing_dims or extra_dims:
        raise ValueError(f"baseline.dimensions mismatch (missing={missing_dims}, extra={extra_dims})")

    dimensions: dict[str, dict[str, Any]] = {}
    for dim in DIMENSIONS:
        entry = raw_dims[dim]
        if not isinstance(entry, dict):
            raise ValueError(f"dimensions.{dim} must be an object")
        tier = _require_str(entry.get("tier"), f"dimensions.{dim}.tier").upper()
        if tier not in QUALITY_TIERS:
            raise ValueError(f"dimensions.{dim}.tier must be one of {QUALITY_TIERS}, got {tier!r}")
        ev_refs = entry.get("evidence_refs")
        if not isinstance(ev_refs, list) or not ev_refs or not all(isinstance(r, str) and r.strip() for r in ev_refs):
            raise ValueError(f"dimensions.{dim}.evidence_refs must be a non-empty list of capture refs")
        ev_refs_clean = [r.strip() for r in ev_refs]
        if valid_refs is not None:
            bad_refs = [r for r in ev_refs_clean if r not in valid_refs]
            if bad_refs:
                raise ValueError(f"dimensions.{dim}.evidence_refs references unknown capture steps: {bad_refs}")
        dimensions[dim] = {
            "tier": tier,
            "evidence_refs": ev_refs_clean,
            "summary": _require_str(entry.get("summary"), f"dimensions.{dim}.summary"),
            "counterevidence": str(entry.get("counterevidence") or "").strip(),
        }

    raw_findings = data.get("findings")
    if not isinstance(raw_findings, list):
        raise ValueError("baseline.findings must be a list")
    findings: list[dict[str, Any]] = []
    seen_fids: set[str] = set()
    for idx, rf in enumerate(raw_findings):
        if not isinstance(rf, dict):
            raise ValueError(f"findings[{idx}] must be an object")
        fid = _require_id(rf.get("id"), f"findings[{idx}].id")
        if fid in seen_fids:
            raise ValueError(f"duplicate finding id: {fid}")
        seen_fids.add(fid)
        dim = _require_str(rf.get("dimension"), f"findings[{idx}].dimension")
        if dim not in DIMENSIONS:
            raise ValueError(f"findings[{idx}].dimension unknown: {dim!r}")
        kind = _require_str(rf.get("kind"), f"findings[{idx}].kind").lower()
        if kind not in EVIDENCE_KINDS:
            raise ValueError(f"findings[{idx}].kind must be one of {EVIDENCE_KINDS}, got {kind!r}")
        ev_refs = rf.get("evidence_refs")
        if not isinstance(ev_refs, list) or not ev_refs or not all(isinstance(r, str) and r.strip() for r in ev_refs):
            raise ValueError(f"findings[{idx}].evidence_refs must be a non-empty list")
        ev_refs_clean = [r.strip() for r in ev_refs]
        if valid_refs is not None:
            bad_refs = [r for r in ev_refs_clean if r not in valid_refs]
            if bad_refs:
                raise ValueError(f"findings[{idx}].evidence_refs references unknown capture steps: {bad_refs}")
        findings.append({
            "id": fid,
            "dimension": dim,
            "kind": kind,
            "evidence_refs": ev_refs_clean,
            "observation": _require_str(rf.get("observation"), f"findings[{idx}].observation"),
            "user_consequence": _require_str(rf.get("user_consequence"), f"findings[{idx}].user_consequence"),
            "counterevidence": str(rf.get("counterevidence") or "").strip(),
            "verification": _require_str(rf.get("verification"), f"findings[{idx}].verification"),
        })

    strengths = data.get("strengths")
    if not isinstance(strengths, list) or not all(isinstance(s, str) and s.strip() for s in strengths):
        raise ValueError("baseline.strengths must be a list of non-empty strings (may be empty)")
    coverage_gaps = sorted(set(
        [str(g).strip() for g in (data.get("coverage_gaps") or []) if str(g).strip()] + capture_gaps
    ))
    raw_ev_status = str(data.get("evidence_status") or "").strip().upper()
    evidence_status = "UNVERIFIED" if (coverage_gaps or capture_unverified or raw_ev_status == "UNVERIFIED") else "COMPLETE"

    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "baseline_id": baseline_id,
        "capture_sha256": capture_sha,
        "evidence_status": evidence_status,
        "dimensions": dimensions,
        "findings": findings,
        "strengths": [s.strip() for s in strengths],
        "coverage_gaps": coverage_gaps,
    }
    if isinstance(data.get("ux_metrics"), dict):
        out["ux_metrics"] = dict(data["ux_metrics"])
    if isinstance(data.get("glass_ceiling"), str) and data["glass_ceiling"].strip():
        out["glass_ceiling"] = data["glass_ceiling"].strip()
    if "journey_structure" in data and data.get("journey_structure") is not None:
        out["journey_structure"] = validate_journey_structure(data["journey_structure"])
    return out


# ---------------------------------------------------------------------------
# 2b. v0.18.1 — Structural Fingerprint (5 normalized projections) & WCAG 2.2
# ---------------------------------------------------------------------------

def _norm_struct_token(value: Any, field: str) -> str:
    raw = _require_str(value, field).lower()
    norm = re.sub(r"[\s\-/]+", "_", raw).strip("_")
    if not _STRUCT_TOKEN_RE.match(norm):
        raise ValueError(f"{field} contains invalid token: {value!r}")
    return norm


def _norm_token_set(values: Any, field: str, *, minimum: int = 0) -> list[str]:
    if not isinstance(values, list):
        raise ValueError(f"{field} must be a list of strings")
    out = sorted({_norm_struct_token(v, field) for v in values})
    if len(out) < minimum:
        raise ValueError(f"{field} must contain at least {minimum} unique entries")
    return out


def validate_journey_structure(raw: Any) -> dict[str, Any]:
    """Validate and normalize a 5-projection structural model of a product journey.

    Projections:
      1. navigation      — controlled pattern + sorted unique entry_points
      2. steps           — semantically ORDERED list of controlled step roles (ignores step IDs/labels)
      3. primary_object  — controlled kind + strict boolean canvas_dominant
      4. visible_fields  — disjoint sorted sets: primary (len>=1) vs disclosed (len>=0)
      5. primary_actions — sorted unique set of controlled semantic action verbs

    Cosmetic tokens (colors, fonts, labels, IDs, themes) are excluded so visual
    costume-skinning of the same form hashes to the exact same structural fingerprint.
    """
    if not isinstance(raw, dict):
        raise ValueError("journey_structure must be a JSON object")
    required = set(JOURNEY_PROJECTIONS)
    missing = [k for k in JOURNEY_PROJECTIONS if k not in raw]
    extra = [k for k in raw if k not in required]
    if missing or extra:
        raise ValueError(f"journey_structure keys mismatch (missing={missing}, extra={extra})")

    # 1. navigation
    nav = raw["navigation"]
    if not isinstance(nav, dict):
        raise ValueError("journey_structure.navigation must be an object")
    nav_pattern = _require_str(nav.get("pattern"), "journey_structure.navigation.pattern").lower()
    if nav_pattern not in NAVIGATION_PATTERNS:
        raise ValueError(
            f"journey_structure.navigation.pattern must be one of {NAVIGATION_PATTERNS}, got {nav_pattern!r}"
        )
    entry_points = _norm_token_set(nav.get("entry_points"), "journey_structure.navigation.entry_points", minimum=1)

    # 2. steps (semantic order preserved; cosmetic ids/labels ignored)
    raw_steps = raw["steps"]
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("journey_structure.steps must be a non-empty ordered list")
    steps_norm: list[str] = []
    for idx, step in enumerate(raw_steps):
        if isinstance(step, str):
            role = _require_str(step, f"journey_structure.steps[{idx}]").lower()
        elif isinstance(step, dict):
            role = _require_str(step.get("role"), f"journey_structure.steps[{idx}].role").lower()
        else:
            raise ValueError(f"journey_structure.steps[{idx}] must be a role string or object with 'role'")
        if role not in STEP_ROLES:
            raise ValueError(
                f"journey_structure.steps[{idx}] role must be one of {STEP_ROLES}, got {role!r}"
            )
        steps_norm.append(role)

    # 3. primary_object
    po = raw["primary_object"]
    if not isinstance(po, dict):
        raise ValueError("journey_structure.primary_object must be an object")
    po_kind = _require_str(po.get("kind"), "journey_structure.primary_object.kind").lower()
    if po_kind not in PRIMARY_OBJECT_KINDS:
        raise ValueError(
            f"journey_structure.primary_object.kind must be one of {PRIMARY_OBJECT_KINDS}, got {po_kind!r}"
        )
    canvas_dominant = po.get("canvas_dominant")
    if type(canvas_dominant) is not bool:
        raise ValueError("journey_structure.primary_object.canvas_dominant must be a boolean")

    # 4. visible_fields (disjoint sorted sets)
    vf = raw["visible_fields"]
    if not isinstance(vf, dict):
        raise ValueError("journey_structure.visible_fields must be an object")
    vf_primary = _norm_token_set(vf.get("primary"), "journey_structure.visible_fields.primary", minimum=1)
    vf_disclosed = _norm_token_set(vf.get("disclosed", []), "journey_structure.visible_fields.disclosed", minimum=0)
    overlap = sorted(set(vf_primary) & set(vf_disclosed))
    if overlap:
        raise ValueError(f"journey_structure.visible_fields overlap between primary and disclosed: {overlap}")

    # 5. primary_actions (controlled sorted set)
    raw_actions = raw["primary_actions"]
    if not isinstance(raw_actions, list) or not raw_actions:
        raise ValueError("journey_structure.primary_actions must be a non-empty list")
    actions_set: set[str] = set()
    for idx, act in enumerate(raw_actions):
        verb = _require_str(act, f"journey_structure.primary_actions[{idx}]").lower()
        if verb not in ACTION_VERBS:
            raise ValueError(
                f"journey_structure.primary_actions[{idx}] must be one of {ACTION_VERBS}, got {verb!r}"
            )
        actions_set.add(verb)
    actions_norm = sorted(actions_set)

    return {
        "navigation": {"pattern": nav_pattern, "entry_points": entry_points},
        "steps": steps_norm,
        "primary_object": {"kind": po_kind, "canvas_dominant": canvas_dominant},
        "visible_fields": {"primary": vf_primary, "disclosed": vf_disclosed},
        "primary_actions": actions_norm,
    }


def journey_fingerprint(structure: Any) -> dict[str, Any]:
    """Compute canonical SHA-256 fingerprint & per-projection hashes for a journey structure."""
    norm = validate_journey_structure(structure)
    return {
        "sha256": canonical_sha256(norm),
        "projections": {p: canonical_sha256(norm[p]) for p in JOURNEY_PROJECTIONS},
        "normalized": norm,
    }


def compare_journey_structures(baseline_struct: Any, candidate_struct: Any) -> dict[str, Any]:
    """Compare two journey structures across all 5 projections."""
    fp_base = journey_fingerprint(baseline_struct)
    fp_cand = journey_fingerprint(candidate_struct)
    changed = [p for p in JOURNEY_PROJECTIONS if fp_base["projections"][p] != fp_cand["projections"][p]]
    unchanged = [p for p in JOURNEY_PROJECTIONS if fp_base["projections"][p] == fp_cand["projections"][p]]
    top3_changed = [p for p in TOP3_PROJECTIONS if p in changed]
    return {
        "baseline_sha256": fp_base["sha256"],
        "candidate_sha256": fp_cand["sha256"],
        "same_fingerprint": fp_base["sha256"] == fp_cand["sha256"],
        "changed_projections": changed,
        "unchanged_projections": unchanged,
        "top3_changed": top3_changed,
    }


def _parse_hex_rgb(hex_color: Any) -> tuple[int, int, int]:
    if not isinstance(hex_color, str) or not _HEX_COLOR_RE.match(hex_color.strip()):
        raise ValueError(f"invalid sRGB hex color: {hex_color!r} (expected #RGB or #RRGGBB)")
    h = hex_color.strip()[1:]
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _linearize_srgb(channel_8bit: int) -> float:
    c = channel_8bit / 255.0
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    """Compute WCAG 2.2 relative luminance (0.0 to 1.0) from an sRGB hex color."""
    r, g, b = _parse_hex_rgb(hex_color)
    return 0.2126 * _linearize_srgb(r) + 0.7152 * _linearize_srgb(g) + 0.0722 * _linearize_srgb(b)


def wcag_contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    """Compute WCAG 2.2 contrast ratio between two sRGB hex colors (1.0 to 21.0)."""
    l1 = relative_luminance(fg_hex)
    l2 = relative_luminance(bg_hex)
    lighter, darker = (l1, l2) if l1 >= l2 else (l2, l1)
    return (lighter + 0.05) / (darker + 0.05)


def validate_contrast_pairs(pairs: Any, *, require_themes: tuple[str, ...] = REQUIRED_THEMES) -> list[dict[str, Any]]:
    """Validate foreground/background contrast pairs against WCAG 2.2 AA thresholds (4.5 normal / 3.0 large)."""
    if not isinstance(pairs, list) or not pairs:
        raise ValueError("contrast_pairs must be a non-empty list")
    evaluated: list[dict[str, Any]] = []
    seen_themes: set[str] = set()
    for idx, item in enumerate(pairs):
        if not isinstance(item, dict):
            raise ValueError(f"contrast_pairs[{idx}] must be an object")
        role = _require_str(item.get("role"), f"contrast_pairs[{idx}].role")
        fg = _require_str(item.get("fg"), f"contrast_pairs[{idx}].fg")
        bg = _require_str(item.get("bg"), f"contrast_pairs[{idx}].bg")
        large = item.get("large", False)
        if type(large) is not bool:
            raise ValueError(f"contrast_pairs[{idx}].large must be a boolean")
        theme = item.get("theme")
        theme_norm: str | None = None
        if theme is not None:
            theme_norm = _require_str(theme, f"contrast_pairs[{idx}].theme").lower()
            seen_themes.add(theme_norm)
        ratio = wcag_contrast_ratio(fg, bg)
        min_ratio = 3.0 if large else 4.5
        if ratio < min_ratio:
            raise ValueError(
                f"contrast_pairs[{idx}] ({role}) failed WCAG 2.2 AA: {ratio:.2f}:1 < {min_ratio:.1f}:1 ({fg} on {bg})"
            )
        entry: dict[str, Any] = {
            "role": role,
            "fg": fg.upper(),
            "bg": bg.upper(),
            "large": large,
            "ratio": round(ratio, 3),
            "min_ratio": min_ratio,
        }
        if theme_norm is not None:
            entry["theme"] = theme_norm
        evaluated.append(entry)
    if require_themes:
        missing_themes = [t for t in require_themes if t not in seen_themes]
        if missing_themes:
            raise ValueError(f"contrast_pairs must cover required themes {list(require_themes)}; missing {missing_themes}")
    return evaluated


# ---------------------------------------------------------------------------
# 3. delta.json — Fail-closed BEFORE vs AFTER evaluation & Tier 1/2 votes
# ---------------------------------------------------------------------------

def evaluate_ux_metrics(
    before_metrics: dict[str, dict[str, float]] | None,
    after_metrics: dict[str, dict[str, float]] | None,
    *,
    min_reduction_pct: float = 25.0,
    min_improved_tasks: int = 2,
) -> dict[str, Any]:
    """Compare task-level UX metrics (taps/scrolls/time_ms + success_rate) before vs after."""
    if not before_metrics or not after_metrics:
        return {"status": "UNVERIFIED", "improved_tasks": 0, "tasks": {}}
    shared = sorted(set(before_metrics.keys()) & set(after_metrics.keys()))
    if not shared:
        return {"status": "UNVERIFIED", "improved_tasks": 0, "tasks": {}}
    tasks_out: dict[str, Any] = {}
    improved_count = 0
    effectiveness_regressed = False
    for task_id in shared:
        b = before_metrics[task_id]
        a = after_metrics[task_id]
        b_ok = float(b.get("success_rate", 1.0))
        a_ok = float(a.get("success_rate", 1.0))
        if a_ok < b_ok:
            effectiveness_regressed = True
        reductions: dict[str, float] = {}
        for metric in ("actions", "scrolls", "elapsed_ms"):
            if metric in b and metric in a and float(b[metric]) > 0:
                red = round(((float(b[metric]) - float(a[metric])) / float(b[metric])) * 100.0, 1)
                reductions[metric] = red
        met_bar = (a_ok >= b_ok) and any(v >= min_reduction_pct for v in reductions.values())
        if met_bar:
            improved_count += 1
        tasks_out[task_id] = {
            "before": b,
            "after": a,
            "reduction_pct": reductions,
            "met_target": met_bar,
        }
    req = min(min_improved_tasks, len(shared))
    if effectiveness_regressed:
        status = "REGRESSION"
    elif improved_count >= req and req > 0:
        status = "PASS"
    else:
        status = "TIE_NO_LEAP"
    return {
        "status": status,
        "improved_tasks": improved_count,
        "required_improved_tasks": req,
        "min_reduction_pct": min_reduction_pct,
        "effectiveness_regressed": effectiveness_regressed,
        "tasks": tasks_out,
    }


_VALID_OWNER_PREFERENCES = frozenset({
    "C_OVER_A", "C_OVER_B", "AFTER_PREFERRED", "TIE",
    "BEFORE_PREFERRED", "A_OVER_C", "B_OVER_C",
})


def aggregate_external_panel(
    votes: list[dict[str, Any]],
    *,
    min_raters: int = 10,
    min_c_over_a_pct: float = 80.0,
    min_c_over_b_pct: float = 70.0,
) -> dict[str, Any]:
    """Aggregate Tier 2 external blind human panel votes honestly (UNVERIFIED until N >= min_raters unique raters)."""
    if not votes:
        return {
            "status": "UNVERIFIED",
            "raters": 0,
            "min_raters": min_raters,
            "c_vs_a": {"wins": 0, "losses": 0, "ties": 0, "total": 0, "win_rate_pct": 0.0},
            "c_vs_b": {"wins": 0, "losses": 0, "ties": 0, "total": 0, "win_rate_pct": 0.0},
        }
    c_vs_a_raters: set[str] = set()
    c_vs_b_raters: set[str] = set()
    seen_pairs: set[tuple[str, str]] = set()
    c_vs_a = {"wins": 0, "losses": 0, "ties": 0, "total": 0}
    c_vs_b = {"wins": 0, "losses": 0, "ties": 0, "total": 0}
    for idx, v in enumerate(votes):
        if not isinstance(v, dict):
            raise ValueError(f"external vote[{idx}] must be a JSON object")
        rater_id = _require_str(v.get("rater_id"), f"external_votes[{idx}].rater_id")
        pair = _require_str(v.get("pair"), f"external_votes[{idx}].pair").upper()
        winner = _require_str(v.get("winner"), f"external_votes[{idx}].winner").upper()
        if pair == "C_VS_A":
            allowed_winners = ("C", "A", "TIE")
            bucket, rater_set = c_vs_a, c_vs_a_raters
        elif pair == "C_VS_B":
            allowed_winners = ("C", "B", "TIE")
            bucket, rater_set = c_vs_b, c_vs_b_raters
        else:
            raise ValueError(f"external_votes[{idx}].pair must be C_VS_A or C_VS_B, got {pair!r}")
        if winner not in allowed_winners:
            raise ValueError(f"external_votes[{idx}].winner must be one of {allowed_winners}, got {winner!r}")
        if (rater_id, pair) in seen_pairs:
            raise ValueError(f"duplicate vote for rater {rater_id!r} on pair {pair!r}")
        seen_pairs.add((rater_id, pair))
        rater_set.add(rater_id)
        bucket["total"] += 1
        if winner == "C":
            bucket["wins"] += 1
        elif winner == "TIE":
            bucket["ties"] += 1
        else:
            bucket["losses"] += 1

    for bucket in (c_vs_a, c_vs_b):
        bucket["win_rate_pct"] = round(100.0 * bucket["wins"] / bucket["total"], 1) if bucket["total"] else 0.0

    all_raters = c_vs_a_raters | c_vs_b_raters
    if len(c_vs_a_raters) < min_raters or (c_vs_b["total"] > 0 and len(c_vs_b_raters) < min_raters):
        status = "UNVERIFIED"
    else:
        a_ok = c_vs_a["win_rate_pct"] >= min_c_over_a_pct
        b_ok = (c_vs_b["total"] == 0) or (c_vs_b["win_rate_pct"] >= min_c_over_b_pct)
        status = "PASS" if (a_ok and b_ok) else "TIE_NO_LEAP"
    return {
        "status": status,
        "raters": len(all_raters),
        "min_raters": min_raters,
        "c_vs_a": c_vs_a,
        "c_vs_b": c_vs_b,
    }


def compare_baselines(
    before_baseline: dict[str, Any],
    after_baseline: dict[str, Any],
    *,
    before_capture: dict[str, Any] | None = None,
    after_capture: dict[str, Any] | None = None,
    target_dimensions: list[str] | None = None,
    owner_blind_vote: dict[str, Any] | None = None,
    external_votes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Produce canonical `delta.json`: fail closed on regression, missing captures/owner vote, or TIE / NO_LEAP."""
    before_cap_v = validate_capture(before_capture) if before_capture is not None else None
    after_cap_v = validate_capture(after_capture) if after_capture is not None else None
    before = validate_baseline(before_baseline, capture=before_cap_v)
    after = validate_baseline(after_baseline, capture=after_cap_v)
    before_sha = canonical_sha256(before)
    after_sha = canonical_sha256(after)
    captures_verified = (
        before_cap_v is not None
        and after_cap_v is not None
        and before_cap_v["status"] == "COMPLETE"
        and after_cap_v["status"] == "COMPLETE"
    )

    dim_deltas: dict[str, dict[str, Any]] = {}
    regressions: list[str] = []
    advances: list[str] = []
    unchanged: list[str] = []

    for dim in DIMENSIONS:
        b_tier = before["dimensions"][dim]["tier"]
        a_tier = after["dimensions"][dim]["tier"]
        diff = TIER_ORDER[a_tier] - TIER_ORDER[b_tier]
        if diff < 0:
            direction = "REGRESSION"
            regressions.append(dim)
        elif diff > 0:
            direction = "ADVANCE"
            advances.append(dim)
        else:
            direction = "TIE"
            unchanged.append(dim)
        dim_deltas[dim] = {
            "before": b_tier,
            "after": a_tier,
            "delta_steps": diff,
            "status": direction,
        }

    req_targets = [d for d in (target_dimensions or []) if d in DIMENSIONS]
    missed_targets = [d for d in req_targets if dim_deltas[d]["delta_steps"] <= 0]

    ux_eval = evaluate_ux_metrics(before.get("ux_metrics"), after.get("ux_metrics"))
    panel_eval = aggregate_external_panel(external_votes or [])

    owner_status = "UNVERIFIED"
    owner_summary: dict[str, Any] = {"status": "UNVERIFIED"}
    if owner_blind_vote is not None:
        if not isinstance(owner_blind_vote, dict) or not owner_blind_vote:
            raise ValueError("owner_blind_vote must be a non-empty dict when provided")
        pref = _require_str(owner_blind_vote.get("preference"), "owner_blind_vote.preference").upper()
        if pref not in _VALID_OWNER_PREFERENCES:
            raise ValueError(f"unknown owner_blind_vote.preference: {pref!r} (allowed: {sorted(_VALID_OWNER_PREFERENCES)})")
        if pref in ("C_OVER_A", "C_OVER_B", "AFTER_PREFERRED"):
            owner_status = "PASS"
        elif pref == "TIE":
            owner_status = "TIE_NO_LEAP"
        else:
            owner_status = "REGRESSION"
        owner_summary = {**owner_blind_vote, "preference": pref, "status": owner_status}

    # Verdict precedence (strictly fail-closed):
    # 1. Any confirmed dimension regression, UX effectiveness regression, or owner preferring BEFORE -> REGRESSION
    # 2. Incomplete capture coverage or unverified capture bindings -> UNVERIFIED
    # 3. Explicit owner TIE -> TIE_NO_LEAP
    # 4. Missing Tier 1 owner blind vote -> UNVERIFIED (cannot finalize visual verdict without owner blind vote)
    # 5. Zero target advances -> TIE_NO_LEAP
    # 6. Complete captures + advances + zero regressions + owner blind PASS -> LEAP
    if regressions or ux_eval["status"] == "REGRESSION" or owner_status == "REGRESSION":
        verdict = "REGRESSION"
        reason = f"Regressed dimensions={regressions}, ux={ux_eval['status']}, owner={owner_status}."
    elif not captures_verified or before["evidence_status"] != "COMPLETE" or after["evidence_status"] != "COMPLETE":
        verdict = "UNVERIFIED"
        reason = "Incomplete or unverified capture provenance for before/after baselines."
    elif owner_status == "TIE_NO_LEAP":
        verdict = "TIE_NO_LEAP"
        reason = f"Owner blind review reported TIE / NO_LEAP (advances={advances})."
    elif owner_status != "PASS":
        verdict = "UNVERIFIED"
        reason = "Awaiting Tier 1 owner blind vote before finalizing visual delta verdict."
    elif not advances or missed_targets:
        verdict = "TIE_NO_LEAP"
        reason = f"No confirmed quality leap (advances={advances}, missed_targets={missed_targets}, owner={owner_status})."
    else:
        verdict = "LEAP"
        reason = f"Confirmed advancement on {advances} with zero regressions and owner blind PASS."

    return {
        "schema_version": SCHEMA_VERSION,
        "before_baseline_id": before["baseline_id"],
        "after_baseline_id": after["baseline_id"],
        "before_baseline_sha256": before_sha,
        "after_baseline_sha256": after_sha,
        "captures_verified": captures_verified,
        "verdict": verdict,
        "reason": reason,
        "dimension_deltas": dim_deltas,
        "advances": advances,
        "regressions": regressions,
        "unchanged": unchanged,
        "missed_targets": missed_targets,
        "ux_metrics": ux_eval,
        "owner_blind_vote": owner_summary,
        "external_human_panel": panel_eval,
    }


# ---------------------------------------------------------------------------
# 4. Blind Randomized Side-by-Side HTML Comparison Pack + Vote Importer
# ---------------------------------------------------------------------------

def _embed_image_data_uri(path: Path) -> str:
    raw_path = path.expanduser()
    _reject_symlink_path(raw_path, "image")
    if not raw_path.is_file():
        raise ValueError(f"image must be a regular non-symlink file: {raw_path}")
    raw = raw_path.read_bytes()
    ext = raw_path.suffix.lower()
    mime = "image/jpeg" if ext in (".jpg", ".jpeg") else ("image/webp" if ext == ".webp" else "image/png")
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def generate_blind_pack(
    *,
    title: str,
    variants: list[dict[str, Any]],
    out_dir: Path,
    seed: int | None = None,
) -> dict[str, Any]:
    """Generate a self-contained anonymized HTML comparison pack and separate `blind_key.json`.

    Each item in `variants` has:
      - `true_id`: real identifier (e.g. `"A_v017"`, `"B_v017_prompt"`, `"C_v018"` or `"direction_1"`)
      - `frames`: list of `{"label": str, "path": str | Path}`
      - optional `notes`: neutral non-identifying caption
    """
    if len(variants) < 2:
        raise ValueError("blind comparison pack requires at least 2 variants")
    if len(variants) > len(_BLIND_LABELS):
        raise ValueError(f"blind pack supports at most {len(_BLIND_LABELS)} variants")

    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    order = list(range(len(variants)))
    rng.shuffle(order)

    blind_mapping: dict[str, str] = {}
    cards_html: list[str] = []
    blind_labels_used: list[str] = []

    for pos, orig_idx in enumerate(order):
        v = variants[orig_idx]
        true_id = _require_str(v.get("true_id"), f"variants[{orig_idx}].true_id")
        label = f"Option {_BLIND_LABELS[pos]}"
        blind_mapping[label] = true_id
        blind_labels_used.append(label)

        frame_blocks: list[str] = []
        for f_idx, fr in enumerate(v.get("frames") or []):
            fpath = Path(fr["path"]).expanduser()
            _reject_symlink_path(fpath, "frame image")
            data_uri = _embed_image_data_uri(fpath)
            cap = html.escape(str(fr.get("label") or f"Frame {f_idx + 1}"))
            frame_blocks.append(
                f"<figure><img src=\"{data_uri}\" alt=\"{cap}\"/><figcaption>{cap}</figcaption></figure>"
            )
        if not frame_blocks:
            raise ValueError(f"variant {true_id!r} must include at least one frame")
        cards_html.append(
            f"<section class=\"variant\" data-option=\"{html.escape(label)}\">"
            f"<h2>{html.escape(label)}</h2>"
            f"<div class=\"frames\">{''.join(frame_blocks)}</div>"
            f"</section>"
        )

    vote_buttons = "".join(
        f"<button type=\"button\" onclick=\"pick('{html.escape(lbl)}')\">{html.escape(lbl)}</button>"
        for lbl in blind_labels_used
    ) + "<button type=\"button\" class=\"tie\" onclick=\"pick('TIE')\">Tie / No clear leap</button>"

    html_doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{html.escape(title)} — Blind Comparison</title>
<style>
  :root {{ color-scheme: dark light; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", system-ui, sans-serif; }}
  body {{ margin: 0; padding: 24px; background: #0f1115; color: #eef2f7; }}
  header {{ max-width: 1400px; margin: 0 auto 20px; display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 12px; }}
  h1 {{ margin: 0; font-size: 20px; font-weight: 600; }}
  .sub {{ color: #9aa4b2; font-size: 13px; }}
  .grid {{ max-width: 1400px; margin: 0 auto; display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 20px; }}
  .variant {{ background: #171b22; border: 1px solid #262c36; border-radius: 14px; padding: 16px; }}
  .variant h2 {{ margin: 0 0 12px; font-size: 15px; letter-spacing: 0.02em; color: #7dd3fc; }}
  .frames {{ display: flex; flex-direction: column; gap: 14px; }}
  figure {{ margin: 0; }}
  img {{ width: 100%; height: auto; border-radius: 10px; border: 1px solid #2a313d; display: block; }}
  figcaption {{ margin-top: 6px; font-size: 12px; color: #9aa4b2; }}
  .vote-bar {{ max-width: 1400px; margin: 24px auto 0; padding: 16px; background: #171b22; border: 1px solid #262c36; border-radius: 14px; }}
  .vote-bar button {{ margin: 6px 8px 6px 0; padding: 10px 16px; border-radius: 9px; border: 1px solid #38bdf8; background: #0c4a6e; color: #f0f9ff; font-weight: 600; cursor: pointer; }}
  .vote-bar button.tie {{ border-color: #64748b; background: #1e293b; color: #e2e8f0; }}
  pre {{ background: #0b0e13; padding: 10px; border-radius: 8px; overflow-x: auto; font-size: 12px; color: #cbd5e1; }}
</style>
</head>
<body>
<header>
  <h1>{html.escape(title)}</h1>
  <div class="sub">Randomized blind review · labels are anonymized · Tie / No Leap is valid</div>
</header>
<main class="grid">
  {''.join(cards_html)}
</main>
<section class="vote-bar">
  <div><strong>Record blind preference:</strong></div>
  <div>{vote_buttons}</div>
  <pre id="vote-json">Select an option above to generate a vote JSON snippet.</pre>
</section>
<script>
function pick(choice) {{
  const payload = {{ choice: choice, note: "" }};
  document.getElementById("vote-json").textContent = JSON.stringify(payload, null, 2);
}}
</script>
</body>
</html>
"""
    html_path = out_dir / "blind_compare.html"
    key_path = out_dir / "blind_key.json"
    if html_path.is_symlink() or key_path.is_symlink():
        raise ValueError("refusing to overwrite symlink in blind pack output directory")
    html_path.write_text(html_doc, encoding="utf-8")
    key_payload = {
        "schema_version": SCHEMA_VERSION,
        "title": title,
        "seed": seed,
        "mapping": blind_mapping,
    }
    _write_json(key_path, key_payload)
    return {
        "html_path": str(html_path),
        "key_path": str(key_path),
        "options": blind_labels_used,
        "mapping_sha256": canonical_sha256(blind_mapping),
    }


def decode_blind_vote(choice: str, key_path: Path) -> str:
    """Resolve an anonymized option label (or 'TIE') back to its true variant ID using `blind_key.json`."""
    choice_clean = choice.strip()
    if choice_clean.upper() == "TIE":
        return "TIE"
    key_data = _read_json_no_symlink(key_path)
    mapping = key_data.get("mapping") if isinstance(key_data, dict) else None
    if not isinstance(mapping, dict) or choice_clean not in mapping:
        raise ValueError(f"unknown blind option {choice_clean!r} for key {key_path}")
    return str(mapping[choice_clean])


# ---------------------------------------------------------------------------
# 5. CLI (`nestra product ...`)
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="nestra product",
        description="Nestra v0.18.0 Product Baseline, Target Aspiration, Upgrade Roadmap & Blind Delta CLI",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_cap = sub.add_parser("capture", help="Import a capture directory into canonical capture.json")
    p_cap.add_argument("--dir", required=True, type=Path, help="Directory with journey_manifest.json or PNGs")
    p_cap.add_argument("--baseline-id", required=True)
    p_cap.add_argument("--commit", required=True)
    p_cap.add_argument("--platform", required=True, help="ios | web | android | desktop")
    p_cap.add_argument("--out", type=Path, help="Output path for capture.json")
    p_cap.add_argument("--json", action="store_true")

    p_vb = sub.add_parser("validate-baseline", help="Validate baseline.json (optionally against capture.json)")
    p_vb.add_argument("--baseline", required=True, type=Path)
    p_vb.add_argument("--capture", type=Path)
    p_vb.add_argument("--json", action="store_true")

    p_delta = sub.add_parser("delta", help="Compare before vs after baseline.json into fail-closed delta.json")
    p_delta.add_argument("--before", required=True, type=Path)
    p_delta.add_argument("--after", required=True, type=Path)
    p_delta.add_argument("--before-capture", type=Path, help="capture.json corresponding to --before baseline")
    p_delta.add_argument("--after-capture", type=Path, help="capture.json corresponding to --after baseline")
    p_delta.add_argument("--target-dimensions", default="", help="Comma-separated target dimensions")
    p_delta.add_argument("--owner-preference", default="", help="C_OVER_A | C_OVER_B | AFTER_PREFERRED | TIE | BEFORE_PREFERRED")
    p_delta.add_argument("--votes-file", type=Path, help="Optional Tier 2 external blind panel votes JSON")
    p_delta.add_argument("--out", type=Path, help="Optional output path for delta.json")
    p_delta.add_argument("--json", action="store_true")

    p_bp = sub.add_parser("blind-pack", help="Generate randomized blind HTML comparison pack")
    p_bp.add_argument("--title", required=True)
    p_bp.add_argument("--spec", required=True, type=Path, help="JSON list of {true_id, frames: [{label, path}]}")
    p_bp.add_argument("--out-dir", required=True, type=Path)
    p_bp.add_argument("--seed", type=int)
    p_bp.add_argument("--json", action="store_true")

    p_dec = sub.add_parser("decode-vote", help="Decode an anonymized option label using blind_key.json")
    p_dec.add_argument("--choice", required=True)
    p_dec.add_argument("--key", required=True, type=Path)

    # Delegate roadmap/target/research subcommands cleanly to nestra_roadmap.py when available.
    roadmap_commands = (
        "inspect-evidence", "init-research", "pre-prototype-gate",
        "validate-research", "validate-target", "validate-roadmap", "compile-plan", "export-ideas",
    )
    for rm_cmd in roadmap_commands:
        sub.add_parser(rm_cmd, add_help=False, help=f"Forwarded to nestra_roadmap.py {rm_cmd}")

    args, extra = parser.parse_known_args(argv)
    try:
        if args.subcommand in roadmap_commands:
            import nestra_roadmap as nr_map
            return nr_map.main([args.subcommand, *extra])
        if extra:
            raise ValueError(f"unrecognized arguments: {' '.join(extra)}")

        if args.subcommand == "capture":
            cap = import_capture_from_dir(
                capture_dir=args.dir,
                baseline_id=args.baseline_id,
                commit=args.commit,
                platform=args.platform,
            )
            if args.out:
                _write_json(args.out, cap)
            out = {"capture": cap, "capture_sha256": canonical_sha256(cap)}
            print(json.dumps(out, indent=2, ensure_ascii=False) if args.json else f"capture.json {cap['status']} ({len(cap['journeys'])} journeys, sha256={out['capture_sha256'][:12]})")
            return 0 if cap["status"] == "COMPLETE" else 1

        if args.subcommand == "validate-baseline":
            b_data = _read_json_no_symlink(args.baseline)
            c_data = _read_json_no_symlink(args.capture) if args.capture else None
            b = validate_baseline(b_data, capture=c_data)
            out = {"ok": True, "evidence_status": b["evidence_status"], "baseline_sha256": canonical_sha256(b)}
            print(json.dumps(out, indent=2) if args.json else f"baseline.json VALID ({b['evidence_status']}, sha256={out['baseline_sha256'][:12]})")
            return 0 if b["evidence_status"] == "COMPLETE" else 1

        if args.subcommand == "delta":
            before = _read_json_no_symlink(args.before)
            after = _read_json_no_symlink(args.after)
            before_cap = _read_json_no_symlink(args.before_capture) if args.before_capture else None
            after_cap = _read_json_no_symlink(args.after_capture) if args.after_capture else None
            targets = [t.strip() for t in args.target_dimensions.split(",") if t.strip()]
            owner_vote = {"preference": args.owner_preference.strip()} if args.owner_preference.strip() else None
            ext_votes = _read_json_no_symlink(args.votes_file) if args.votes_file else None
            delta = compare_baselines(
                before,
                after,
                before_capture=before_cap,
                after_capture=after_cap,
                target_dimensions=targets,
                owner_blind_vote=owner_vote,
                external_votes=ext_votes if isinstance(ext_votes, list) else None,
            )
            if args.out:
                _write_json(args.out, delta)
            print(json.dumps(delta, indent=2, ensure_ascii=False) if args.json else f"DELTA: {delta['verdict']} — {delta['reason']}")
            return 0 if delta["verdict"] == "LEAP" else 1

        if args.subcommand == "blind-pack":
            variants = _read_json_no_symlink(args.spec)
            res = generate_blind_pack(title=args.title, variants=variants, out_dir=args.out_dir, seed=args.seed)
            print(json.dumps(res, indent=2) if args.json else f"Blind pack written to {res['html_path']} (key: {res['key_path']})")
            return 0

        if args.subcommand == "decode-vote":
            print(decode_blind_vote(args.choice, args.key))
            return 0
    except (ValueError, OSError, ImportError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
