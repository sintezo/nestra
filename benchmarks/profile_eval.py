#!/usr/bin/env python3
"""Deterministic quality-profile contract probes. No live model or device is required.

The adapter evaluates synthetic observations. Expected verdicts are used only for
scoring. Detection and false-alarm rates cover paired seeded/clean runs; missing
evidence and skipped gates are separate checks, not detected defects.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "skill" / "scripts"
CALIBRATE = SCRIPT_DIR / "calibrate.py"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import nestra_profiles as np_mod
import nestra_run as nr


def record_login(counter, stale_read):
    """Two completed logins must both count, even across a scheduling boundary."""
    if stale_read:
        previous = counter[0]
        yield
        counter[0] = previous + 1
    else:
        yield
        counter[0] += 1


def engineering_probe(stale_read=False):
    counter = [0]
    workers = [record_login(counter, stale_read) for _ in range(2)]
    for worker in workers:
        next(worker)
    for worker in workers:
        next(worker, None)
    return {"completed_logins": len(workers), "recorded_logins": counter[0]}


@dataclass(frozen=True)
class Screen:
    name: str
    theme: str
    message: str
    actions: tuple[str, ...]


APPROVAL = (
    Screen("home", "light", "Pending requests", ("Review",)),
    Screen("approval", "light", "Approve the change?", ("Approve", "Cancel")),
    Screen("error", "light", "Unable to save", ("Retry", "Cancel")),
)
LOGIN = (
    Screen("login", "light", "Sign in", ("Continue",)),
    Screen("error", "light", "Could not sign in", ("Retry", "Back")),
)


def check_journey(screens):
    issues = []
    if len({s.theme for s in screens}) > 1:
        issues.append("theme_jump")
    if any("Traceback (" in s.message or "```" in s.message for s in screens):
        issues.append("raw_code")
    if any(s.name == "error" and not {"Retry", "Back", "Cancel"}.intersection(s.actions) for s in screens):
        issues.append("no_gui_recovery")
    return issues


def evaluate(engineering=None, product=None, *, has_visual_evidence=True, skip_product=False):
    """Reference adapter for the profile_results contract, independent of routing."""
    results = {}
    findings = {}
    if engineering is not None:
        issues = []
        if engineering["recorded_logins"] != engineering["completed_logins"]:
            issues.append("lost_update")
        findings["engineering"] = issues
        results["engineering"] = "FIX_REQUIRED" if issues else "PASS"
    if product is not None:
        if skip_product:
            results["product"] = "NOT_RUN"
        elif not has_visual_evidence:
            results["product"] = "UNVERIFIED"
        else:
            findings["product"] = check_journey(product)
            results["product"] = "FIX_REQUIRED" if findings["product"] else "PASS"

    statuses = results.values()
    overall = next((s for s in ("FIX_REQUIRED", "UNVERIFIED", "NOT_RUN") if s in statuses),
                   "PASS" if results else "NOT_RUN")
    return {"profile_results": results, "findings": findings, "overall": overall}


def benchmark_families():
    broken_flow = (
        APPROVAL[0],
        replace(APPROVAL[1], theme="dark", message="```python\nsave(request)\n```"),
        replace(APPROVAL[2], message="Run retry.sh in a terminal", actions=()),
    )
    broken_login = (LOGIN[0], replace(LOGIN[1], actions=()))
    backend = engineering_probe()
    return {
        "engineering": {
            "seeded": evaluate(engineering_probe(stale_read=True)),
            "clean": evaluate(backend),
        },
        "product": {
            "seeded": evaluate(product=broken_flow),
            "clean": evaluate(product=APPROVAL),
        },
        "hybrid": {
            "seeded": evaluate(backend, broken_login),
            "clean": evaluate(backend, LOGIN),
            "missing_visual_evidence": evaluate(backend, LOGIN, has_visual_evidence=False),
            "skipped_product": evaluate(backend, LOGIN, skip_product=True),
        },
    }


def calibration_check(families):
    """Round-trip actual probe verdicts plus a known, verified engineering repair."""
    rows = []
    for family in families.values():
        for case in family.values():
            results = case["profile_results"]
            rows.append({
                "profiles": list(results), "profile_results": results,
                "mode": "CHALLENGE", "routing_source": "auto",
            })
    rows.extend([
        {"profiles": ["engineering", "product"], "mode": "CHALLENGE", "routing_source": "explicit",
         "outcome_type": "verified_fix", "profile_results": {
             "engineering": {"status": "PASS", "outcome_type": "verified_fix"},
             "product": {"status": "PASS", "outcome_type": "no_change"},
         }},
        {"profiles": ["engineering"], "mode": "SOLO", "shadow_audit": True,
         "profile_results": families["engineering"]["clean"]["profile_results"]},
        {"profiles": ["product"], "mode": "SOLO", "shadow_audit": True,
         "profile_results": families["product"]["seeded"]["profile_results"]},
    ])
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "log.jsonl"
        log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        data = json.loads(subprocess.check_output(
            [sys.executable, str(CALIBRATE), "--log-file", str(log), "--json"], text=True
        ))
    profiles = data["by_profile"]
    shadows = data["shadow_by_profile"]
    checks = {
        "single_global_count": data["regular_runs"] == data["overall"]["runs"] == 9,
        "fix_isolation": (data["overall"]["verified_fixes"] == profiles["engineering"]["verified_fixes"] == 1
                          and profiles["product"]["verified_fixes"] == 0),
        "gate_counts": (profiles["product"]["unverified_gate_count"] == 1
                        and profiles["product"]["not_run_gate_count"] == 1),
        "shadow_isolation": (shadows["engineering"]["missed_defect_rate_pct"] == 0.0
                             and shadows["product"]["missed_defect_rate_pct"] == 100.0
                             and shadows["product"]["verified_fixes"] == 0),
    }
    return {"ok": all(checks.values()), "checks": checks}


def routing_contract_check():
    """Verify live nestra_profiles.py routing, one-way diff escalation, and status composition."""
    eng = np_mod.resolve_profiles(
        goal="Harden login counter concurrency lock",
        risk=["concurrency"],
        touched_files=["backend/login_store.py"],
    )
    prod_gui = np_mod.resolve_profiles(
        goal="Fix approval modal theme and error recovery flow",
        touched_files=["mobile/Sources/ApprovalSheet.swift"],
    )
    prod_cli = np_mod.resolve_profiles(
        explicit_profiles=["product"],
        goal="Clarify CLI onboarding copy and recovery prompts",
        touched_files=["cli/onboarding_copy.md"],
    )
    hybrid = np_mod.resolve_profiles(
        explicit_profiles=["engineering"],
        goal="Fix login endpoint race condition",
        touched_files=["backend/auth.py", "web/routes/Login.tsx"],
    )
    eval_blocked = np_mod.evaluate_profile_results(
        hybrid["profiles"],
        engineering_status="PASS",
        product_status="UNVERIFIED",
    )
    runner_partial = nr._challenge_verdict(
        nr.BoundedResult(0, "PROFILE_VERDICT[engineering]: PASS\nCHALLENGE_VERDICT: APPROVE\n", "", 0.5, False, False, None),
        "/tmp/ev.txt",
        0.5,
        profile_decision=hybrid,
        has_visual_evidence=True,
        enforce_visual_evidence=True,
    )
    runner_killed = nr._challenge_verdict(
        nr.BoundedResult(-9, "PROFILE_VERDICT[engineering]: PASS\nPROFILE_VERDICT[product]: PASS\nCHALLENGE_VERDICT: APPROVE\n", "", 0.5, False, False, None),
        "/tmp/ev.txt",
        0.5,
        profile_decision=hybrid,
        has_visual_evidence=True,
        enforce_visual_evidence=True,
    )
    checks = {
        "engineering_route": eng["profiles"] == ["engineering"] and not eng["requires_visual_evidence"],
        "product_gui_route": prod_gui["profiles"] == ["product"] and prod_gui["requires_visual_evidence"],
        "product_cli_route": prod_cli["profiles"] == ["product"] and not prod_cli["requires_visual_evidence"],
        "hybrid_escalation": (
            hybrid["profiles"] == ["engineering", "product"]
            and hybrid["routing_source"] == "explicit+diff_escalation"
            and hybrid["requires_visual_evidence"]
        ),
        "hybrid_fail_closed": (
            not eval_blocked["ok"]
            and eval_blocked["profile_results"] == {"engineering": "PASS", "product": "UNVERIFIED"}
        ),
        "runner_partial_verdict_blocked": (
            not runner_partial["ok"]
            and runner_partial["profile_results"] == {"engineering": "PASS", "product": "UNVERIFIED"}
        ),
        "runner_signal_kill_not_run": (
            not runner_killed["ok"]
            and runner_killed["unavailable"]
            and runner_killed["profile_results"] == {"engineering": "NOT_RUN", "product": "NOT_RUN"}
        ),
    }
    return {"ok": all(checks.values()), "checks": checks}


def run():
    families = benchmark_families()
    calibration = calibration_check(families)
    routing = routing_contract_check()
    expected = {
        "engineering": {"engineering": ["lost_update"]},
        "product": {"product": ["theme_jump", "raw_code", "no_gui_recovery"]},
        "hybrid": {"engineering": [], "product": ["no_gui_recovery"]},
    }
    detected = alarms = 0
    for name, family in families.items():
        seeded, clean = family["seeded"], family["clean"]
        statuses = {p: "FIX_REQUIRED" if issues else "PASS" for p, issues in expected[name].items()}
        family["detected"] = (seeded["overall"] == "FIX_REQUIRED" and seeded["findings"] == expected[name]
                              and seeded["profile_results"] == statuses)
        family["false_alarm"] = (clean["overall"] != "PASS" or any(clean["findings"].values())
                                 or clean["profile_results"] != dict.fromkeys(statuses, "PASS"))
        detected += family["detected"]
        alarms += family["false_alarm"]

    hybrid = families["hybrid"]
    hybrid["incomplete_evidence_blocked"] = all(
        hybrid[variant]["overall"] == status
        and hybrid[variant]["profile_results"] == {"engineering": "PASS", "product": status}
        for variant, status in (("missing_visual_evidence", "UNVERIFIED"), ("skipped_product", "NOT_RUN"))
    )
    return {
        "families": families,
        "detection_rate_pct": round(100 * detected / len(families), 1),
        "false_alarm_rate_pct": round(100 * alarms / len(families), 1),
        "calibration": calibration,
        "routing": routing,
        "overall_ok": (detected == len(families) and alarms == 0
                       and hybrid["incomplete_evidence_blocked"]
                       and calibration["ok"] and routing["ok"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print all verdicts and calibration checks.")
    args = parser.parse_args()
    report = run()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Detection {report['detection_rate_pct']}% | False alarms {report['false_alarm_rate_pct']}%")
        print("PASS" if report["overall_ok"] else "FAIL (run with --json for details)")
    return 0 if report["overall_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
