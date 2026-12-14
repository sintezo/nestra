#!/usr/bin/env python3
"""Summarize Nestra calibration logs (`~/.nestra/log.jsonl`) to tune router thresholds."""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any


DEFAULT_LOG_PATH = Path.home() / ".nestra" / "log.jsonl"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze Nestra calibration logs and report partner hit rates."
    )
    parser.add_argument(
        "--log-file",
        default=str(DEFAULT_LOG_PATH),
        help=f"Path to JSONL calibration log (default: {DEFAULT_LOG_PATH}).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print summary as JSON instead of human-readable text.",
    )
    return parser.parse_args(argv)


def load_entries(path: Path) -> tuple[list[dict[str, Any]], int]:
    entries: list[dict[str, Any]] = []
    malformed = 0
    if not path.is_file():
        return entries, malformed
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            malformed += 1
            continue
        if isinstance(parsed, dict):
            entries.append(parsed)
        else:
            malformed += 1
    return entries, malformed


def summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    changed = sum(1 for r in rows if r.get("partner_changed_outcome") is True)
    tests = sum(
        int(r["new_tests_or_rules"])
        for r in rows
        if isinstance(r.get("new_tests_or_rules"), (int, float))
    )
    minutes = [
        float(r["extra_minutes"])
        for r in rows
        if isinstance(r.get("extra_minutes"), (int, float))
    ]
    return {
        "runs": total,
        "partner_changed": changed,
        "hit_rate_pct": round((changed / total) * 100, 1) if total else 0.0,
        "new_tests_or_rules": tests,
        "median_extra_minutes": round(statistics.median(minutes), 2) if minutes else None,
    }


def build_summary(entries: list[dict[str, Any]], malformed: int) -> dict[str, Any]:
    by_mode: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_domain: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_lead: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for row in entries:
        by_mode[str(row.get("mode", "UNKNOWN")).upper()].append(row)
        by_domain[str(row.get("domain", "other")).lower()].append(row)
        by_lead[str(row.get("lead", "unknown")).lower()].append(row)

    hints: list[str] = []
    if len(entries) < 20:
        hints.append(
            f"Only {len(entries)} entries logged so far; collect ~20-30 runs before adjusting router thresholds."
        )
    else:
        for mode, rows in sorted(by_mode.items()):
            if mode == "SOLO" or len(rows) < 5:
                continue
            stats = summarize_group(rows)
            rate = stats["hit_rate_pct"]
            if rate < 20.0:
                hints.append(
                    f"{mode}: low hit rate ({rate}% over {len(rows)} runs) — raise the threshold to trigger {mode} less often."
                )
            elif rate > 70.0:
                hints.append(
                    f"{mode}: high hit rate ({rate}% over {len(rows)} runs) — strong signal; consider using {mode} earlier on similar tasks."
                )

    return {
        "total_runs": len(entries),
        "malformed_lines": malformed,
        "overall": summarize_group(entries),
        "by_mode": {k: summarize_group(v) for k, v in sorted(by_mode.items())},
        "by_domain": {k: summarize_group(v) for k, v in sorted(by_domain.items())},
        "by_lead": {k: summarize_group(v) for k, v in sorted(by_lead.items())},
        "hints": hints,
    }


def format_report(summary: dict[str, Any], log_path: Path) -> str:
    lines = [f"Nestra Calibration Report ({log_path})", "=" * 52]
    total = summary["total_runs"]
    if total == 0:
        lines.append("No calibration entries found yet.")
        if summary["malformed_lines"]:
            lines.append(f"Skipped malformed lines: {summary['malformed_lines']}")
        return "\n".join(lines)

    ov = summary["overall"]
    med = f"{ov['median_extra_minutes']}m" if ov["median_extra_minutes"] is not None else "n/a"
    lines.append(
        f"Total runs: {total} | Partner changed outcome: {ov['partner_changed']}/{total} "
        f"({ov['hit_rate_pct']}%) | New tests/rules: {ov['new_tests_or_rules']} | Median overhead: {med}"
    )
    if summary["malformed_lines"]:
        lines.append(f"Skipped malformed lines: {summary['malformed_lines']}")

    for title, key in (("By Mode", "by_mode"), ("By Domain", "by_domain"), ("By Lead", "by_lead")):
        lines.append("")
        lines.append(f"{title}:")
        for name, stats in summary[key].items():
            m = f"{stats['median_extra_minutes']}m" if stats["median_extra_minutes"] is not None else "n/a"
            lines.append(
                f"  {name:<12} runs={stats['runs']:<4} hit={stats['hit_rate_pct']:>5.1f}% "
                f"({stats['partner_changed']}/{stats['runs']})  tests+={stats['new_tests_or_rules']:<3}  med={m}"
            )

    if summary["hints"]:
        lines.append("")
        lines.append("Calibration Hints:")
        for hint in summary["hints"]:
            lines.append(f"  - {hint}")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    path = Path(args.log_file).expanduser()
    entries, malformed = load_entries(path)
    summary = build_summary(entries, malformed)
    if args.as_json:
        print(json.dumps(summary, indent=2))
    else:
        print(format_report(summary, path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
