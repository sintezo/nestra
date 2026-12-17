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
PROFILES = ("engineering", "product")
GATE_STATUSES = ("PASS", "FIX_REQUIRED", "UNVERIFIED", "NOT_RUN")
DELTA_VERDICTS = ("LEAP", "TIE_NO_LEAP", "REGRESSION", "UNVERIFIED")
BLIND_PREFERENCES = ("C_OVER_A", "C_OVER_B", "TIE", "BEFORE_PREFERRED")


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
    parser.add_argument("--profile", choices=PROFILES, help="Report only this profile, including its part of hybrid runs.")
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
    for raw_line in path.read_bytes().splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            malformed += 1
            continue
        if isinstance(parsed, dict):
            entries.append(parsed)
        else:
            malformed += 1
    return entries, malformed


def finite_number(value: Any) -> bool:
    try:
        return isinstance(value, (int, float)) and math.isfinite(value)
    except OverflowError:
        return False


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
        if finite_number(r.get("new_tests_or_rules"))
    )
    minutes = [
        float(r["extra_minutes"])
        for r in rows
        if finite_number(r.get("extra_minutes"))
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


def profile_rows(row: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Project one run onto its gates. Never apportion hybrid totals to individual profiles."""
    names = row.get("profiles")
    selected = [p for p in PROFILES if isinstance(names, list) and p in names]
    if not selected:
        return {"unclassified": row}

    results = row.get("profile_results")
    projections = {}
    for name in selected:
        result = results.get(name) if isinstance(results, dict) else None
        # A single-profile run can also log outcome, cost and shadow detection at run level.
        gate = row.copy() if len(selected) == 1 else {"profiles": [name]}
        if isinstance(result, dict):
            gate.update(result)
            if len(selected) == 1 and row.get("missed_defect") is True:
                gate["missed_defect"] = True
        elif isinstance(result, str):
            gate["status"] = result
        if gate.get("status") not in GATE_STATUSES:
            gate["status"] = "NOT_RUN"
        projections[name] = gate
    return projections


def missed_defect(row: dict[str, Any]) -> bool:
    if row.get("missed_defect") is True or row.get("status") == "FIX_REQUIRED":
        return True
    # Historical logs had no detection signal separate from the verified fix.
    return "missed_defect" not in row and "profiles" not in row and classify_outcome(row) == "verified_fix"


def _shadow_evaluated(row: dict[str, Any]) -> bool:
    """Return True iff a shadow audit actually produced an evaluated verdict (not NOT_RUN / UNVERIFIED)."""
    if missed_defect(row):
        return True
    status = row.get("status")
    if status in ("NOT_RUN", "UNVERIFIED"):
        return False
    if status in ("PASS", "FIX_REQUIRED"):
        return True
    if row.get("_shadow_unevaluated") is True:
        return False
    return True


def run_result(row: dict[str, Any], gates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Prefer the logged global outcome. For gate-only logs, use the most adverse change."""
    if "unclassified" in gates:
        return row
    run = row.copy()
    if not any(k in row for k in ("outcome_type", "changed_outcome", "partner_changed_outcome", "introduced_regression")):
        outcomes = {classify_outcome(gate) for gate in gates.values()}
        for outcome in ("regression", "unverified_change", "verified_fix"):
            if outcome in outcomes:
                run["outcome_type"] = outcome
                break
    if row.get("shadow_audit") is True:
        run["missed_defect"] = missed_defect(row) or any(missed_defect(gate) for gate in gates.values())
        if not run["missed_defect"] and gates and all(gate.get("status") in ("NOT_RUN", "UNVERIFIED") for gate in gates.values()):
            run["_shadow_unevaluated"] = True
    return run


def summarize_profile(rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {status: 0 for status in GATE_STATUSES}
    for row in rows:
        status = row.get("status")
        if status in GATE_STATUSES:
            counts[status] += 1
    return {
        **summarize_group(rows),
        "status_counts": counts,
        "unverified_gate_count": counts["UNVERIFIED"],
        "not_run_gate_count": counts["NOT_RUN"],
    }


def summarize_shadow(rows: list[dict[str, Any]], *, per_profile: bool = False) -> dict[str, Any]:
    evaluated = [row for row in rows if _shadow_evaluated(row)]
    missed = sum(missed_defect(row) for row in evaluated)
    denom = len(evaluated)
    return {
        **(summarize_profile(rows) if per_profile else summarize_group(rows)),
        "evaluated_runs": denom,
        "missed_defects": missed,
        "missed_defect_rate_pct": round(100 * missed / denom, 1) if denom else 0.0,
        "missed_defect_ci95_pct": list(wilson_ci_pct(missed, denom)),
    }


def summarize_product_upgrades(rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts = dict.fromkeys(DELTA_VERDICTS, 0)
    wins = total = 0
    for row in rows:
        counts[row["delta_verdict"]] += 1
        preference = row.get("owner_blind_preference")
        if preference in BLIND_PREFERENCES:
            total += 1
            wins += preference in ("C_OVER_A", "C_OVER_B")
    evaluated = len(rows) - counts["UNVERIFIED"]
    return {
        "runs": len(rows),
        "verdict_counts": counts,
        "evaluated_runs": evaluated,
        "leap_rate_pct": round(100 * counts["LEAP"] / evaluated, 1) if evaluated else 0.0,
        "regression_count": counts["REGRESSION"],
        "tie_count": counts["TIE_NO_LEAP"],
        "owner_blind_wins": wins,
        "owner_blind_total": total,
    }


def build_summary(entries: list[dict[str, Any]], malformed: int, profile: str | None = None) -> dict[str, Any]:
    by_mode = defaultdict(list)
    by_domain = defaultdict(list)
    by_lead = defaultdict(list)
    by_profile = defaultdict(list)
    by_profile_mode = defaultdict(list)
    by_source = defaultdict(list)
    shadow_by_profile = defaultdict(list)
    shadow_rows = []
    regular_rows = []
    upgrade_rows = []

    for row in entries:
        gates = profile_rows(row)
        if profile is not None:
            if profile not in gates:
                continue
            gates = {profile: gates[profile]}
            run = gates[profile]
        else:
            run = run_result(row, gates)
        # Count a hybrid run once, even if its product gate repeats the verdict.
        if profile in (None, "product"):
            upgrade = row if "delta_verdict" in row else gates.get("product", {})
            if upgrade.get("delta_verdict") in DELTA_VERDICTS:
                upgrade_rows.append(upgrade)
        if row.get("shadow_audit") is True:
            shadow_rows.append(run)
            for name, gate in gates.items():
                shadow_by_profile[name].append(gate)
            continue

        mode = str(row.get("mode", "UNKNOWN")).upper()
        regular_rows.append(run)
        by_mode[mode].append(run)
        by_domain[str(row.get("domain", "other")).lower()].append(run)
        by_lead[str(row.get("lead", "unknown")).lower()].append(run)
        by_source[str(row.get("routing_source", "legacy"))].append(run)
        for name, gate in gates.items():
            by_profile[name].append(gate)
            by_profile_mode[f"{name}:{mode}"].append(gate)

    profile_stats = {k: summarize_profile(v) for k, v in sorted(by_profile.items())}
    shadow_stats = {k: summarize_shadow(v, per_profile=True) for k, v in sorted(shadow_by_profile.items())}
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

    for name, stats in profile_stats.items():
        for status, action in (("UNVERIFIED", "collect missing evidence"), ("NOT_RUN", "check gate scheduling")):
            count = stats["status_counts"][status]
            if count and count / stats["runs"] >= 0.2:
                hints.append(f"{name}: {count}/{stats['runs']} gates {status} — {action} before accepting runs.")

    if not shadow_rows:
        hints.append(
            "No SOLO shadow audits logged yet (`shadow_audit: true`). Run a random ~10% shadow CHALLENGE on SOLO tasks to measure router false-negative rate."
        )
    for name, stats in shadow_stats.items():
        s_low, s_high = stats["missed_defect_ci95_pct"]
        evaluated_n = stats["evaluated_runs"]
        unevaluated_n = stats["runs"] - evaluated_n
        if unevaluated_n and (unevaluated_n / stats["runs"]) >= 0.2:
            hints.append(
                f"{name}: {unevaluated_n}/{stats['runs']} SOLO shadow audits were NOT_RUN/UNVERIFIED — fix shadow execution before trusting calibration."
            )
        if evaluated_n < MIN_SHADOW_SAMPLES:
            hints.append(
                f"{name}: SOLO shadow audits: {evaluated_n}/{MIN_SHADOW_SAMPLES} evaluated so far "
                f"({stats['missed_defect_rate_pct']}% missed defects) — continue sampling ~10% of SOLO tasks."
            )
        elif s_low > 15.0:
            hints.append(
                f"{name}: Router false-negative alert: SOLO shadow audits caught missed defects in "
                f"{stats['missed_defect_rate_pct']}% (95% CI {s_low}-{s_high}%) of sampled runs — tighten SOLO routing criteria."
            )
        elif s_high < 10.0:
            hints.append(
                f"{name}: Router looks well-calibrated on SOLO: shadow audit missed-defect rate is {stats['missed_defect_rate_pct']}% (95% CI {s_low}-{s_high}%)."
            )

    return {
        "total_runs": len(regular_rows) + len(shadow_rows),
        "regular_runs": len(regular_rows),
        "shadow_audit_runs": len(shadow_rows),
        "malformed_lines": malformed,
        "overall": summarize_group(regular_rows),
        "shadow_audit": summarize_shadow(shadow_rows),
        "by_profile": profile_stats,
        "by_profile_mode": {k: summarize_profile(v) for k, v in sorted(by_profile_mode.items())},
        "by_routing_source": {k: summarize_group(v) for k, v in sorted(by_source.items())},
        "shadow_by_profile": shadow_stats,
        "by_mode": {k: summarize_group(v) for k, v in sorted(by_mode.items())},
        "by_domain": {k: summarize_group(v) for k, v in sorted(by_domain.items())},
        "by_lead": {k: summarize_group(v) for k, v in sorted(by_lead.items())},
        "hints": hints,
        **({"product_upgrades": summarize_product_upgrades(upgrade_rows)} if upgrade_rows else {}),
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

    upgrades = summary.get("product_upgrades")
    if upgrades:
        counts = upgrades["verdict_counts"]
        lines.append(
            f"Product upgrades: {upgrades['runs']} runs | LEAP: {counts['LEAP']}/{upgrades['evaluated_runs']} "
            f"evaluated ({upgrades['leap_rate_pct']}%) | TIE_NO_LEAP: {upgrades['tie_count']} | "
            f"REGRESSION: {upgrades['regression_count']} | UNVERIFIED: {counts['UNVERIFIED']} | "
            f"Owner blind wins: {upgrades['owner_blind_wins']}/{upgrades['owner_blind_total']}"
        )

    sh = summary["shadow_audit"]
    if sh["runs"] > 0:
        sl, sh_hi = sh["missed_defect_ci95_pct"]
        eval_n = sh["evaluated_runs"]
        uneval_n = sh["runs"] - eval_n
        uneval_suffix = f" ({uneval_n} unevaluated)" if uneval_n else ""
        lines.append(
            f"SOLO Shadow Audits: {sh['runs']}{uneval_suffix} | Missed defects (router FN): "
            f"{sh['missed_defects']}/{eval_n} ({sh['missed_defect_rate_pct']}%, 95% CI {sl}-{sh_hi}%) "
            f"| Verified fixes: {sh['verified_fixes']}"
        )
    if summary["malformed_lines"]:
        lines.append(f"Skipped malformed lines: {summary['malformed_lines']}")

    for title, key in (("By Profile", "by_profile"), ("By Profile × Mode", "by_profile_mode")):
        if not summary[key]:
            continue
        lines.extend(["", f"{title}:", f"  {'Profile':<24} Runs  Fix rate   PASS  FIX_REQUIRED  UNVERIFIED  NOT_RUN   Median"])
        for name, stats in summary[key].items():
            counts = stats["status_counts"]
            med = stats["median_extra_minutes"]
            lines.append(
                f"  {name:<24} {stats['runs']:>4}  {stats['verified_fix_rate_pct']:>7.1f}% "
                f"{counts['PASS']:>6} {counts['FIX_REQUIRED']:>13} {counts['UNVERIFIED']:>11} "
                f"{counts['NOT_RUN']:>8}   {str(med) + 'm' if med is not None else 'n/a':>6}"
            )

    if summary["shadow_by_profile"]:
        lines.extend(["", "Shadow Audits by Profile:", "  Profile          Runs  Eval  Missed   Miss rate       95% CI     Verified fixes"])
        for name, stats in summary["shadow_by_profile"].items():
            lo, hi = stats["missed_defect_ci95_pct"]
            lines.append(
                f"  {name:<16} {stats['runs']:>4}  {stats['evaluated_runs']:>4}  {stats['missed_defects']:>6} "
                f"{stats['missed_defect_rate_pct']:>10.1f}%   {lo:>5.1f}-{hi:>5.1f}%  {stats['verified_fixes']:>15}"
            )

    for title, key in (("By Routing Source", "by_routing_source"), ("By Mode", "by_mode"),
                       ("By Domain", "by_domain"), ("By Lead", "by_lead")):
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
    summary = build_summary(entries, malformed, args.profile)
    if args.as_json:
        print(json.dumps(summary, indent=2))
    else:
        print(format_report(summary, path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
