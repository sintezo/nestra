#!/usr/bin/env python3
"""Summarize Nestra calibration logs (`~/.nestra/log.jsonl`) with Wilson CIs and SOLO shadow audits."""

from __future__ import annotations

import argparse
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any


DEFAULT_LOG_PATH = Path.home() / ".nestra" / "log.jsonl"
MIN_MODE_SAMPLES = 15
MIN_SHADOW_SAMPLES = 10


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze Nestra calibration logs (verified fix rates, regressions, and SOLO shadow audits)."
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


def wilson_ci_pct(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Return 95% Wilson score confidence interval (low_pct, high_pct)."""
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)
    low = max(0.0, center - half) * 100.0
    high = min(1.0, center + half) * 100.0
    return (round(low, 1), round(high, 1))


def classify_outcome(row: dict[str, Any]) -> str:
    """Normalize v2 and legacy v1 rows into verified_fix | unverified_change | regression | no_change."""
    explicit = row.get("outcome_type")
    if isinstance(explicit, str) and explicit in (
        "verified_fix",
        "unverified_change",
        "regression",
        "no_change",
    ):
        return explicit

    if row.get("introduced_regression") is True:
        return "regression"

    changed = row.get("changed_outcome")
    if changed is None:
        changed = row.get("partner_changed_outcome")

    if changed is True:
        if row.get("verified_by_test") is True or row.get("change_verified_by_test") is True:
            return "verified_fix"
        return "unverified_change"

    return "no_change"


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
    counts = defaultdict(int)
    for r in rows:
        counts[classify_outcome(r)] += 1

    verified = counts["verified_fix"]
    unverified = counts["unverified_change"]
    regressions = counts["regression"]
    changed_total = verified + unverified + regressions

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
    v_low, v_high = wilson_ci_pct(verified, total)
    c_low, c_high = wilson_ci_pct(changed_total, total)

    return {
        "runs": total,
        "verified_fixes": verified,
        "verified_fix_rate_pct": round((verified / total) * 100, 1) if total else 0.0,
        "verified_ci95_pct": [v_low, v_high],
        "unverified_changes": unverified,
        "regressions": regressions,
        "changed_total": changed_total,
        "changed_rate_pct": round((changed_total / total) * 100, 1) if total else 0.0,
        "changed_ci95_pct": [c_low, c_high],
        "new_tests_or_rules": tests,
        "median_extra_minutes": round(statistics.median(minutes), 2) if minutes else None,
    }


def build_summary(entries: list[dict[str, Any]], malformed: int) -> dict[str, Any]:
    by_mode: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_domain: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_lead: dict[str, list[dict[str, Any]]] = defaultdict(list)
    shadow_rows: list[dict[str, Any]] = []
    regular_rows: list[dict[str, Any]] = []

    for row in entries:
        if row.get("shadow_audit") is True:
            shadow_rows.append(row)
        else:
            regular_rows.append(row)
            by_mode[str(row.get("mode", "UNKNOWN")).upper()].append(row)
            by_domain[str(row.get("domain", "other")).lower()].append(row)
            by_lead[str(row.get("lead", "unknown")).lower()].append(row)

    shadow_stats = summarize_group(shadow_rows)
    hints: list[str] = []

    if len(regular_rows) < MIN_MODE_SAMPLES:
        hints.append(
            f"Only {len(regular_rows)} regular runs logged; collect at least {MIN_MODE_SAMPLES} per mode before tuning thresholds."
        )
    else:
        for mode, rows in sorted(by_mode.items()):
            if mode == "SOLO" or len(rows) < MIN_MODE_SAMPLES:
                continue
            stats = summarize_group(rows)
            v_low, v_high = stats["verified_ci95_pct"]
            if stats["regressions"] > 0 and (stats["regressions"] / stats["runs"]) >= 0.1:
                hints.append(
                    f"{mode}: {stats['regressions']}/{stats['runs']} runs introduced regressions — require stricter verification before adopting partner edits."
                )
            if v_high < 20.0:
                hints.append(
                    f"{mode}: low verified-fix rate ({stats['verified_fix_rate_pct']}%, 95% CI {v_low}-{v_high}% over {stats['runs']} runs) — raise threshold to trigger {mode} less often."
                )
            elif v_low > 50.0:
                hints.append(
                    f"{mode}: strong verified-fix rate ({stats['verified_fix_rate_pct']}%, 95% CI {v_low}-{v_high}% over {stats['runs']} runs) — high ROI; consider triggering earlier on similar domains."
                )

    if len(shadow_rows) == 0:
        hints.append(
            "No SOLO shadow audits logged yet (`shadow_audit: true`). Run a random ~10% shadow CHALLENGE on SOLO tasks to measure router false-negative rate."
        )
    elif len(shadow_rows) < MIN_SHADOW_SAMPLES:
        hints.append(
            f"SOLO shadow audits: {len(shadow_rows)}/{MIN_SHADOW_SAMPLES} collected so far; continue sampling ~10% of SOLO tasks."
        )
    else:
        s_low, s_high = shadow_stats["verified_ci95_pct"]
        if s_low > 15.0:
            hints.append(
                f"Router false-negative alert: SOLO shadow audits caught verified defects in {shadow_stats['verified_fix_rate_pct']}% (95% CI {s_low}-{s_high}%) of SOLO runs — tighten SOLO routing criteria."
            )
        elif s_high < 10.0:
            hints.append(
                f"Router looks well-calibrated on SOLO: shadow audit missed-defect rate is {shadow_stats['verified_fix_rate_pct']}% (95% CI {s_low}-{s_high}%)."
            )

    return {
        "total_runs": len(entries),
        "regular_runs": len(regular_rows),
        "shadow_audit_runs": len(shadow_rows),
        "malformed_lines": malformed,
        "overall": summarize_group(regular_rows),
        "shadow_audit": shadow_stats,
        "by_mode": {k: summarize_group(v) for k, v in sorted(by_mode.items())},
        "by_domain": {k: summarize_group(v) for k, v in sorted(by_domain.items())},
        "by_lead": {k: summarize_group(v) for k, v in sorted(by_lead.items())},
        "hints": hints,
    }


def format_report(summary: dict[str, Any], log_path: Path) -> str:
    lines = [f"Nestra Calibration Report v2 ({log_path})", "=" * 64]
    if summary["total_runs"] == 0:
        lines.append("No calibration entries found yet.")
        if summary["malformed_lines"]:
            lines.append(f"Skipped malformed lines: {summary['malformed_lines']}")
        return "\n".join(lines)

    ov = summary["overall"]
    v_low, v_high = ov["verified_ci95_pct"]
    med = f"{ov['median_extra_minutes']}m" if ov["median_extra_minutes"] is not None else "n/a"
    lines.append(
        f"Regular runs: {summary['regular_runs']} | Verified fixes: {ov['verified_fixes']}/{ov['runs']} "
        f"({ov['verified_fix_rate_pct']}%, 95% CI {v_low}-{v_high}%)"
    )
    lines.append(
        f"Unverified changes: {ov['unverified_changes']} | Regressions: {ov['regressions']} | "
        f"New tests/rules: {ov['new_tests_or_rules']} | Median overhead: {med}"
    )

    sh = summary["shadow_audit"]
    if sh["runs"] > 0:
        sl, sh_hi = sh["verified_ci95_pct"]
        lines.append(
            f"SOLO Shadow Audits: {sh['runs']} | Missed verified defects (router FN): "
            f"{sh['verified_fixes']}/{sh['runs']} ({sh['verified_fix_rate_pct']}%, 95% CI {sl}-{sh_hi}%)"
        )
    if summary["malformed_lines"]:
        lines.append(f"Skipped malformed lines: {summary['malformed_lines']}")

    for title, key in (("By Mode", "by_mode"), ("By Domain", "by_domain"), ("By Lead", "by_lead")):
        if not summary[key]:
            continue
        lines.append("")
        lines.append(f"{title}:")
        for name, stats in summary[key].items():
            m = f"{stats['median_extra_minutes']}m" if stats["median_extra_minutes"] is not None else "n/a"
            lo, hi = stats["verified_ci95_pct"]
            lines.append(
                f"  {name:<12} runs={stats['runs']:<4} verified={stats['verified_fix_rate_pct']:>5.1f}% "
                f"[{lo:>4.1f}-{hi:>4.1f}%]  unver={stats['unverified_changes']:<3} "
                f"regr={stats['regressions']:<2}  tests+={stats['new_tests_or_rules']:<3}  med={m}"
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
