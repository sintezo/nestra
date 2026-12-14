#!/usr/bin/env python3
"""Nestra v0.3.0 Proof of Concept — Interactive Symmetric Peer-to-Peer NEGOTIATE Demo.

Demonstrates Round 0 (Blind Openings) -> Round 1 (ADOPT/DEFEND/VETO/COUNTER-OFFER) ->
Round 2 (Unified Deliverable + Mutual SIGN_OFF Gate + Hard Stop-Rule) using the real
fail-closed parsers in `benchmarks/arena.py`.

Usage:
  python3 benchmarks/demo_negotiate_poc.py --scenario approve
  python3 benchmarks/demo_negotiate_poc.py --scenario veto
  python3 benchmarks/demo_negotiate_poc.py --scenario approve --json
  python3 benchmarks/demo_negotiate_poc.py --live --prompt "Design our intent-lock spec..."
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH_DIR))
import arena as arena_mod  # noqa: E402


SCENARIOS: dict[str, dict[str, Any]] = {
    "approve": {
        "title": "Prompt-to-Project Intent Lock (2/2 Mutual SIGN_OFF)",
        "prompt": (
            "Design the Intent Lock layer that turns a 3-sentence user prompt into an "
            "executable, drift-free project contract before autonomous coding begins."
        ),
        "r0_astra": (
            "Generate a machine-checkable `intent.json` schema with acceptance tests, "
            "file-ownership manifest, and hard budget caps. Reject vague prose specs."
        ),
        "r0_neon": (
            "Run a 3-question interactive Intent Interview (Goals, Non-Goals, Verification), "
            "then freeze a human-readable `INTENT.md` North Star with explicit rollback criteria."
        ),
        "r1_astra": (
            "ADOPT:\n"
            "- Neon's 3-question Intent Interview (catches hidden user assumptions before code).\n"
            "- Neon's explicit Non-Goals / Anti-Scope section (prevents autonomous scope creep).\n\n"
            "DEFEND:\n"
            "- Machine-checkable acceptance gates (`intent.json`) — prose-only specs cannot block broken merges.\n"
            "- Hard token/wall-clock budget caps — prevents runaway autonomous loops.\n\n"
            "VETO:\n"
            "- Relying exclusively on prose `INTENT.md` without executable verification hooks.\n\n"
            "COUNTER-OFFER:\n"
            "Third Door: Dual-artifact Intent Lock — run a max-3-question Intent Interview, "
            "compile answers into BOTH human-readable `INTENT.md` (with Non-Goals) and "
            "machine-checkable `intent.lock.json` (acceptance tests + budget caps)."
        ),
        "r1_neon": (
            "ADOPT:\n"
            "- Astra's machine-checkable acceptance gates (`intent.lock.json`) so CI can enforce intent mechanically.\n"
            "- Astra's hard token/time budget caps to guarantee bounded autonomy.\n\n"
            "DEFEND:\n"
            "- Human-readable `INTENT.md` summary with explicit Non-Goals — users cannot audit raw JSON contracts quickly.\n"
            "- Max-3-question upfront disambiguation — zero silent guessing on ambiguous goals.\n\n"
            "VETO:\n"
            "- Generating JSON-only contracts that force the user to debug schema files to confirm intent.\n\n"
            "COUNTER-OFFER:\n"
            "Third Door: Dual-View Intent Lock generated from one 3-question interview: "
            "`INTENT.md` (1-screen human contract + Non-Goals) paired 1:1 with `intent.lock.json` "
            "(executable verification commands + budget limits)."
        ),
        "r2_unified": (
            "# Dual-View Intent Lock Specification\n"
            "1. Pre-Flight Disambiguation (max 3 targeted questions when ambiguity > threshold).\n"
            "2. Human Contract (`INTENT.md`): 1-screen Goals, Non-Goals (Anti-Scope), and Rollback Criteria.\n"
            "3. Executable Contract (`intent.lock.json`): machine-checkable test commands, file boundaries, and hard budget caps.\n"
            "4. Drift Guard: every autonomous milestone runs `CHALLENGE` against `intent.lock.json` before PR delivery."
        ),
        "so_astra": (
            "SIGN_OFF: APPROVE\n"
            "Preserves machine-checkable acceptance gates and hard budget caps while adopting "
            "Neon's 3-question interview and 1-screen human contract cleanly."
        ),
        "so_neon": (
            "SIGN_OFF: APPROVE\n"
            "Honors the human-readable INTENT.md + Non-Goals contract and integrates Astra's "
            "executable drift guard without Synthesizer Capture."
        ),
    },
    "veto": {
        "title": "Autonomous Delivery Policy (1/2 VETO — Hard Stop-Rule Escalation)",
        "prompt": (
            "Decide whether Nestra's autonomous project runner should auto-merge PRs to `main` "
            "when CI + adversarial CHALLENGE pass, or enforce mandatory human PR approval."
        ),
        "r0_astra": (
            "Auto-merge to `main` when all deterministic tests, linters, and blind CHALLENGE pass, "
            "with instant git revert on post-merge health failure."
        ),
        "r0_neon": (
            "Never push or merge autonomously to `main`; always open a verified draft/ready PR "
            "in an isolated branch and require 1-click human sign-off."
        ),
        "r1_astra": (
            "ADOPT:\n"
            "- Neon's isolated feature branch + full PR audit trail (clean rollback & visibility).\n"
            "- Neon's risk tiering for schema/auth migrations.\n\n"
            "DEFEND:\n"
            "- Zero-touch auto-merge for low-risk green-CI iterations — manual approval stalls overnight autonomy.\n\n"
            "VETO:\n"
            "- Blocking every single typo/test commit behind a human review queue.\n\n"
            "COUNTER-OFFER:\n"
            "PR-backed branches with auto-merge enabled on low-risk green CI, human gate only on security/schema."
        ),
        "r1_neon": (
            "ADOPT:\n"
            "- Astra's automated post-merge health check + instant revert script.\n"
            "- Astra's strict deterministic CI + CHALLENGE gate before PR readiness.\n\n"
            "DEFEND:\n"
            "- Mandatory human sign-off before mutating `main` — an adversarial blind spot in spec interpretation "
            "can pass all self-written tests while shipping the wrong product.\n\n"
            "VETO:\n"
            "- Unattended auto-merge to `main` based on agent-authored test suites.\n\n"
            "COUNTER-OFFER:\n"
            "Autonomous staging branch (`nestra/auto`) with full preview + 1-click human promotion PR to `main`."
        ),
        "r2_unified": (
            "# Autonomous Delivery Policy (Unified Draft)\n"
            "- All work executes on isolated feature branches with full CI + blind CHALLENGE gates.\n"
            "- Automated staging preview + instant revert hooks enabled.\n"
            "- Low-risk iterations auto-merge to `main` on green CI; security/schema PRs require human approval."
        ),
        "so_astra": (
            "SIGN_OFF: APPROVE\n"
            "Keeps overnight zero-touch velocity for low-risk green CI while adopting Neon's "
            "isolated PR trail and mandatory human gate on security/schema changes."
        ),
        "so_neon": (
            "SIGN_OFF: VETO\n"
            "Unresolved trade-off: allowing auto-merge to `main` when tests are agent-authored risks shipping "
            "spec-drifted behavior silently. Keep `main` strictly human-promoted (1-click PR from staging) "
            "until external ground-truth acceptance oracles exist."
        ),
    },
}


def run_simulation(scenario_name: str) -> dict[str, Any]:
    sc = SCENARIOS[scenario_name]
    sec_astra = arena_mod.parse_negotiation_sections(sc["r1_astra"])
    sec_neon = arena_mod.parse_negotiation_sections(sc["r1_neon"])
    missing_a = arena_mod.missing_negotiation_sections(sec_astra)
    missing_n = arena_mod.missing_negotiation_sections(sec_neon)
    assert not missing_a and not missing_n, f"Malformed scenario: {missing_a} / {missing_n}"

    v_astra, n_astra = arena_mod.parse_sign_off(sc["so_astra"])
    v_neon, n_neon = arena_mod.parse_sign_off(sc["so_neon"])
    approved = v_astra == "APPROVE" and v_neon == "APPROVE"

    unresolved: list[dict[str, str]] = []
    if not approved:
        unresolved = [
            {
                "peer": "astra",
                "verdict": v_astra,
                "case": n_astra,
                "defended_non_negotiables": sec_astra["defend"],
            },
            {
                "peer": "neon",
                "verdict": v_neon,
                "case": n_neon,
                "defended_non_negotiables": sec_neon["defend"],
            },
        ]

    return {
        "scenario": scenario_name,
        "title": sc["title"],
        "prompt": sc["prompt"],
        "round0": {"astra": sc["r0_astra"], "neon": sc["r0_neon"]},
        "round1_parsed": {"astra": sec_astra, "neon": sec_neon},
        "round2_unified": sc["r2_unified"],
        "sign_off": {
            "status": "APPROVED" if approved else "ESCALATED",
            "verdicts": {"astra": v_astra, "neon": v_neon},
            "notes": {"astra": n_astra, "neon": n_neon},
            "hard_stop_rule_triggered": not approved,
            "unresolved_tradeoffs": unresolved,
        },
    }


def print_pretty(result: dict[str, Any], use_color: bool = True) -> None:
    b = "\033[1m" if use_color else ""
    dim = "\033[2m" if use_color else ""
    grn = "\033[32m" if use_color else ""
    ylw = "\033[33m" if use_color else ""
    cyn = "\033[36m" if use_color else ""
    rst = "\033[0m" if use_color else ""

    print(f"{b}══ NESTRA v0.3.0 NEGOTIATE PoC — {result['title']} ══{rst}")
    print(f"{dim}Prompt: {result['prompt']}{rst}\n")

    print(f"{cyn}[ROUND 0 — Blind Opening Positions (Parallel, Zero Anchoring)]{rst}")
    print(f"  • Astra: {result['round0']['astra']}")
    print(f"  • Neon : {result['round0']['neon']}\n")

    print(f"{cyn}[ROUND 1 — Symmetric Cross-Offer (Parsed & Validated: 4/4 Mandatory Sections)]{rst}")
    for peer in ("astra", "neon"):
        sec = result["round1_parsed"][peer]
        print(f"  {b}{peer.upper()}{rst}")
        print(f"    ADOPT : {sec['adopt'].splitlines()[0]}")
        print(f"    DEFEND: {sec['defend'].splitlines()[0]}")
        print(f"    VETO  : {sec['veto'].splitlines()[0]}")
    print()

    print(f"{cyn}[ROUND 2 — Unified Deliverable + Parallel Mutual SIGN_OFF Gate]{rst}")
    for line in result["round2_unified"].splitlines():
        print(f"  {line}")
    print()

    so = result["sign_off"]
    badge_color = grn if so["status"] == "APPROVED" else ylw
    print(
        f"  Astra -> {b}SIGN_OFF: {so['verdicts']['astra']}{rst} — {so['notes']['astra']}"
    )
    print(
        f"  Neon  -> {b}SIGN_OFF: {so['verdicts']['neon']}{rst} — {so['notes']['neon']}\n"
    )
    print(f"{badge_color}{b}FINAL VERDICT: {so['status']}{rst}")
    if so["hard_stop_rule_triggered"]:
        print(f"{ylw}Hard Stop-Rule triggered after Round 2 (zero Round 3 debate). Both sides escalated to human tie-break:{rst}")
        for item in so["unresolved_tradeoffs"]:
            print(f"  - {item['peer'].title()} ({item['verdict']}): {item['case']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nestra v0.3.0 Symmetric NEGOTIATE PoC Runner.")
    parser.add_argument(
        "--scenario",
        choices=tuple(SCENARIOS.keys()),
        default="approve",
        help="Offline PoC scenario to simulate (approve | veto).",
    )
    parser.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI color codes.")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run a LIVE Neon + Astra NEGOTIATE session via benchmarks/arena.py instead of offline simulation.",
    )
    parser.add_argument("--prompt", default="", help="Prompt to use with --live.")
    args = parser.parse_args(argv)

    if args.live:
        prompt = args.prompt.strip() or SCENARIOS[args.scenario]["prompt"]
        cmd = [
            sys.executable,
            str(BENCH_DIR / "arena.py"),
            "--prompt",
            prompt,
            "--artifact",
            "markdown",
            "--lanes",
            "negotiate",
            "--title",
            f"NEGOTIATE Live PoC ({args.scenario})",
        ]
        return subprocess.run(cmd, check=False).returncode

    result = run_simulation(args.scenario)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print_pretty(result, use_color=not args.no_color and sys.stdout.isatty())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
