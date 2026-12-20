#!/usr/bin/env python3
"""Realistic request/response list-opening fixture target for Nestra latency climb smoke tests.

This module is copied into disposable git fixtures during offline latency smoke runs
and unit tests. It performs real deterministic request/response work (catalog indexing,
filtering, sorting, and complete entry serialization) with zero artificial sleeps.

Modes (controlled by module constant `VARIANT` in disposable fixture commits):
- "baseline": O(N^2) naive repeated scans + redundant copies (slower, 100% complete & ordered)
- "optimized": O(N log N) indexed lookup (much faster, 100% complete & ordered)
- "incomplete": fast shortcut that drops trailing entries (fast, MUST fail correctness judge)
"""

from __future__ import annotations

import json
import sys
from typing import Any

VARIANT = "baseline"

_CATEGORIES = ("inbox", "active", "review", "done", "archive")
_PRIORITIES = (1, 2, 3, 4)


def _build_catalog(size: int) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for idx in range(size):
        cat = _CATEGORIES[idx % len(_CATEGORIES)]
        prio = _PRIORITIES[(idx * 3 + 1) % len(_PRIORITIES)]
        tag = f"team-{(idx * 7) % 11}"
        items.append(
            {
                "id": f"item-{idx:04d}",
                "title": f"Entry #{idx:04d} ({cat})",
                "category": cat,
                "priority": prio,
                "tag": tag,
                "score": (idx * 17 + 13) % 97,
            }
        )
    return items


def _open_list_baseline(req: dict[str, Any]) -> dict[str, Any]:
    size = int(req.get("catalog_size", 400))
    category = req.get("category")
    min_priority = int(req.get("min_priority", 1))
    sort_by = str(req.get("sort_by", "priority"))
    catalog = _build_catalog(size)

    # Naive O(N^2) tag-count enrichment + redundant re-scanning per item.
    matched: list[dict[str, Any]] = []
    for item in catalog:
        if category and item["category"] != category:
            continue
        if item["priority"] < min_priority:
            continue
        same_tag = 0
        for other in catalog:
            if other["tag"] == item["tag"] and other["priority"] >= min_priority:
                same_tag += 1
        enriched = dict(item)
        enriched["peer_count"] = same_tag
        matched.append(enriched)

    # Naive quadratic insertion sort on a copy.
    ordered: list[dict[str, Any]] = []
    for entry in matched:
        inserted = False
        for pos, existing in enumerate(ordered):
            if (entry[sort_by], entry["id"]) < (existing[sort_by], existing["id"]):
                ordered.insert(pos, entry)
                inserted = True
                break
        if not inserted:
            ordered.append(entry)

    return {
        "ok": True,
        "count": len(ordered),
        "category": category,
        "items": ordered,
    }


def _open_list_optimized(req: dict[str, Any]) -> dict[str, Any]:
    size = int(req.get("catalog_size", 400))
    category = req.get("category")
    min_priority = int(req.get("min_priority", 1))
    sort_by = str(req.get("sort_by", "priority"))
    catalog = _build_catalog(size)

    tag_counts: dict[str, int] = {}
    for item in catalog:
        if item["priority"] >= min_priority:
            tag = item["tag"]
            tag_counts[tag] = tag_counts.get(tag, 0) + 1

    matched = [
        {**item, "peer_count": tag_counts[item["tag"]]}
        for item in catalog
        if (not category or item["category"] == category) and item["priority"] >= min_priority
    ]
    matched.sort(key=lambda entry: (entry[sort_by], entry["id"]))
    return {
        "ok": True,
        "count": len(matched),
        "category": category,
        "items": matched,
    }


def _open_list_incomplete(req: dict[str, Any]) -> dict[str, Any]:
    # Fast but intentionally drops 12 items when available — must be rejected by external judge!
    full = _open_list_optimized(req)
    items = full["items"]
    trimmed = items[:-12] if len(items) > 12 else items[:-1]
    return {
        "ok": True,
        "count": len(trimmed),
        "category": full["category"],
        "items": trimmed,
    }


def handle_request(request: dict[str, Any]) -> dict[str, Any]:
    """Entrypoint for `python_entry` latency evaluation."""
    if VARIANT == "optimized":
        return _open_list_optimized(request)
    if VARIANT == "incomplete":
        return _open_list_incomplete(request)
    return _open_list_baseline(request)


def main() -> int:
    """CLI entrypoint for `python_cli` request/response latency evaluation."""
    raw = sys.stdin.read()
    req = json.loads(raw)
    resp = handle_request(req)
    sys.stdout.write(json.dumps(resp, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
