#!/usr/bin/env python3
"""Nestra v0.26.0 — Hill-Climbing Benchmark Pilot Runner & 3-Pair Evaluator.

Implements the pilot protocol from `docs/vision/ai-hill-climbing.md`:
- `baseline`: offline sandboxed Nestra PL/EN routing baseline (dev + holdout) + pre-start measurability check.
- `latency-smoke`: disposable git fixture smoke for `latency` (`paired_ab`) verifying repeatability,
  valid speedup acceptance, fast-but-incomplete rejection by external judge, and holdout verification.
- `compare-pairs`: evaluates 3 committed `(climb, control)` pairs against `base_commit` on fresh detached
  checkouts, checking all pilot acceptance gates (median holdout gain >= 2.0pp, >= 2/3 wins vs control,
  zero PL/EN language regression, 100% safety guards, honest cost/gain reporting).
- `offline-smoke`: runs `baseline` + `latency-smoke` and records genuinely measured results (zero fabricated
  model results) to JSON and Markdown.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS_DIR = _REPO_ROOT / "skill" / "scripts"
_BENCHMARKS_DIR = _REPO_ROOT / "benchmarks"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import nestra_climb_eval as ev  # noqa: E402


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git(repo: Path, args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
        env={
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        },
    )


def _resolve_commit(repo: Path, ref: str) -> str:
    res = _git(repo, ["rev-parse", "--verify", f"{ref}^{{commit}}"], check=False)
    if res.returncode != 0:
        raise ValueError(f"commit_not_found:{ref}")
    return res.stdout.strip()


@contextlib.contextmanager
def _detached_checkout(repo: Path, commit_sha: str) -> Iterator[Path]:
    tmp = Path(tempfile.mkdtemp(prefix="nestra-pilot-wt-"))
    wt = tmp / "tree"
    _git(repo, ["worktree", "add", "--detach", str(wt), commit_sha])
    try:
        yield wt
    finally:
        _git(repo, ["worktree", "remove", "--force", str(wt)], check=False)
        shutil.rmtree(tmp, ignore_errors=True)


def run_routing_baseline(repo: Path, *, commit: str = "HEAD", timeout_s: float = 60.0) -> dict[str, Any]:
    """Run offline sandboxed routing baseline on dev and holdout splits + measurability check."""
    repo_res = repo.resolve()
    spec = ev.profile(repo_res, "routing")
    sha = _resolve_commit(repo_res, commit)

    with _detached_checkout(repo_res, sha) as wt:
        dev_res = ev.measure(repo_res, wt, spec, holdout=False, timeout_s=timeout_s)
        holdout_res = ev.measure(repo_res, wt, spec, holdout=True, timeout_s=timeout_s)

    dev_score = dev_res.get("score")
    hold_score = holdout_res.get("score")
    dev_total = int((dev_res.get("breakdown") or {}).get("total", 0))
    hold_total = int((holdout_res.get("breakdown") or {}).get("total", 0))
    step_pp = round(100.0 / hold_total, 2) if hold_total else None
    headroom_pp = round(float(spec["target"]) - float(hold_score), 2) if hold_score is not None else None
    measurable = bool(
        dev_res.get("passed")
        and holdout_res.get("passed")
        and hold_score is not None
        and headroom_pp is not None
        and headroom_pp >= float(spec["min_delta"])
        and step_pp is not None
        and step_pp <= float(spec["min_delta"])
    )

    return {
        "measured_at": _utc_now(),
        "commit": sha,
        "profile": spec,
        "dev": dev_res,
        "holdout": holdout_res,
        "feasibility_check": {
            "dev_cases": dev_total,
            "holdout_cases": hold_total,
            "resolution_per_case_pp": step_pp,
            "min_delta_pp": float(spec["min_delta"]),
            "headroom_to_target_pp": headroom_pp,
            "safety_guards_pass_100pct": bool(dev_res.get("passed") and holdout_res.get("passed")),
            "measurable_for_pilot": measurable,
        },
    }


def _init_disposable_latency_repo(root: Path) -> tuple[Path, dict[str, str]]:
    """Create a disposable git repo with 3 committed variants: baseline, optimized, incomplete."""
    repo = root / "latency-fixture-repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, ["init", "-q"])
    _git(repo, ["config", "user.name", "Nestra Pilot"])
    _git(repo, ["config", "user.email", "pilot@localhost"])
    _git(repo, ["config", "commit.gpgSign", "false"])

    src_template = (_BENCHMARKS_DIR / "climb_latency_target.py").read_text(encoding="utf-8")
    app_dir = repo / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    target_py = app_dir / "list_service.py"

    def commit_variant(variant: str, msg: str) -> str:
        code = src_template.replace('VARIANT = "baseline"', f'VARIANT = "{variant}"', 1)
        target_py.write_text(code, encoding="utf-8")
        _git(repo, ["add", "app/list_service.py"])
        _git(repo, ["commit", "-q", "-m", msg])
        return _resolve_commit(repo, "HEAD")

    commits: dict[str, str] = {}
    commits["baseline"] = commit_variant("baseline", "Baseline O(N^2) list service")
    commits["optimized"] = commit_variant("optimized", "Optimized O(N log N) indexed list service")
    commits["incomplete"] = commit_variant("incomplete", "Fast shortcut dropping 12 items")
    # Reset HEAD back to baseline so calibration runs on clean baseline!
    _git(repo, ["checkout", "-q", commits["baseline"]])
    return repo, commits


def run_latency_smoke(*, pairs: int = 5, warmup: int = 1, timeout_s: float = 30.0) -> dict[str, Any]:
    """Run real sandboxed latency registration, calibration, paired A/B, and incomplete-rejection smoke."""
    tmp = Path(tempfile.mkdtemp(prefix="nestra-latency-smoke-"))
    prev_reg_env = os.environ.get("NESTRA_CLIMB_REGISTRY_DIR")
    try:
        reg_dir = tmp / "registry"
        os.environ["NESTRA_CLIMB_REGISTRY_DIR"] = str(reg_dir)
        repo, commits = _init_disposable_latency_repo(tmp)

        dev_in = _BENCHMARKS_DIR / "climb_latency_dev_inputs.json"
        dev_lbl = _BENCHMARKS_DIR / "climb_latency_dev_labels.json"
        hold_in = _BENCHMARKS_DIR / "climb_latency_holdout_inputs.json"
        hold_lbl = _BENCHMARKS_DIR / "climb_latency_holdout_labels.json"

        # 1. Register + calibrate `python_entry` profile.
        ev.register_profile(
            repo=repo,
            name="latency",
            kind="latency",
            runner_kind="python_entry",
            entry_module="app/list_service.py",
            entry_callable="handle_request",
            target=15.0,
            min_delta=5.0,
            fixtures_path=dev_in,
            labels_path=dev_lbl,
            holdout_fixtures_path=hold_in,
            holdout_labels_path=hold_lbl,
            allowed_scope=["app/list_service.py"],
            guards=[
                "All list entries remain visible with exact count and ordering (100%)",
                "Zero candidate crashes, timeouts, or malformed JSON responses",
            ],
        )
        cal = ev.calibrate_profile(repo=repo, name="latency", samples=5, warmup=1, timeout_s=timeout_s)
        spec = ev.profile(repo, "latency")

        with _detached_checkout(repo, commits["baseline"]) as wt_base, \
                _detached_checkout(repo, commits["optimized"]) as wt_opt, \
                _detached_checkout(repo, commits["incomplete"]) as wt_inc:
            ab_optimized = ev.evaluate_paired_ab(
                repo=repo,
                baseline_checkout=wt_base,
                candidate_checkout=wt_opt,
                spec=spec,
                pairs=pairs,
                warmup=warmup,
                holdout=False,
                timeout_s=timeout_s,
            )
            ab_incomplete = ev.evaluate_paired_ab(
                repo=repo,
                baseline_checkout=wt_base,
                candidate_checkout=wt_inc,
                spec=spec,
                pairs=pairs,
                warmup=warmup,
                holdout=False,
                timeout_s=timeout_s,
            )
            holdout_base = ev.measure(repo, wt_base, spec, holdout=True, timeout_s=timeout_s)
            holdout_opt = ev.measure(repo, wt_opt, spec, holdout=True, timeout_s=timeout_s)
            holdout_inc = ev.measure(repo, wt_inc, spec, holdout=True, timeout_s=timeout_s)

        # 2. Also smoke-test `python_cli` runner kind.
        ev.register_profile(
            repo=repo,
            name="latency-cli",
            kind="latency",
            runner_kind="python_cli",
            script="app/list_service.py",
            target=50.0,
            min_delta=5.0,
            fixtures_path=dev_in,
            labels_path=dev_lbl,
            holdout_fixtures_path=hold_in,
            holdout_labels_path=hold_lbl,
            allowed_scope=["app/list_service.py"],
        )
        ev.calibrate_profile(repo=repo, name="latency-cli", samples=3, warmup=0, timeout_s=timeout_s)
        cli_spec = ev.profile(repo, "latency-cli")
        with _detached_checkout(repo, commits["optimized"]) as wt_opt:
            cli_opt_sample = ev.measure(repo, wt_opt, cli_spec, holdout=False, timeout_s=timeout_s)

        return {
            "measured_at": _utc_now(),
            "profile": spec,
            "calibration": cal["calibration"],
            "paired_ab_optimized": ab_optimized,
            "paired_ab_incomplete": ab_incomplete,
            "holdout": {
                "baseline": holdout_base,
                "optimized": holdout_opt,
                "incomplete": holdout_inc,
            },
            "cli_runner_smoke": {
                "profile": cli_spec["profile"],
                "evaluator_sha256": cli_spec["evaluator_sha256"],
                "optimized_sample": cli_opt_sample,
            },
            "smoke_assertions": {
                "optimized_kept_on_paired_ab": ab_optimized.get("outcome") == "kept",
                "incomplete_rejected_by_guard": ab_incomplete.get("outcome") == "guard" and ab_incomplete.get("passed") is False,
                "incomplete_recorded_fast_score": ab_incomplete.get("candidate_score") is not None,
                "holdout_optimized_passed_and_faster": bool(
                    holdout_opt.get("passed")
                    and holdout_base.get("passed")
                    and holdout_opt.get("score") is not None
                    and holdout_base.get("score") is not None
                    and float(holdout_opt["score"]) < float(holdout_base["score"])
                ),
                "holdout_incomplete_rejected": holdout_inc.get("passed") is False and holdout_inc.get("score") is not None,
                "cli_runner_passed": cli_opt_sample.get("passed") is True,
            },
        }
    finally:
        if prev_reg_env is None:
            os.environ.pop("NESTRA_CLIMB_REGISTRY_DIR", None)
        else:
            os.environ["NESTRA_CLIMB_REGISTRY_DIR"] = prev_reg_env
        shutil.rmtree(tmp, ignore_errors=True)


def _cost_per_pp(cost_usd: Any, gain_pp: float | None) -> float | str:
    if gain_pp is None or gain_pp <= 0:
        return "no_gain"
    if isinstance(cost_usd, (int, float)) and not isinstance(cost_usd, bool) and cost_usd >= 0:
        return round(float(cost_usd) / gain_pp, 4)
    return "unavailable"


def _matched_protocol(pairs: list[dict[str, Any]], wall_s: Any) -> bool:
    """Check declared budgets and ordering before crediting a comparative result."""
    if type(wall_s) is not int or not 30 <= wall_s <= 86400:
        return False
    if len({p["pair_id"] for p in pairs}) != 3:
        return False
    orders = [p["author_order"] for p in pairs]
    if orders[0] not in (["astra", "neon"], ["neon", "astra"]) or orders[1:] != [orders[0][::-1], orders[0]]:
        return False
    for pair in pairs:
        for role in ("control_meta", "climb_meta"):
            row = pair[role]
            if row.get("degraded", False) is not False:
                return False
            count, elapsed = row.get("trials"), row.get("elapsed_s")
            if type(count) is not int or not 1 <= count <= 100 or (role == "control_meta" and count != 1):
                return False
            if type(elapsed) not in (int, float) or not 0 < elapsed <= wall_s:
                return False
            cost = row.get("cost_usd")
            if cost is not None and (type(cost) not in (int, float) or cost < 0 or not math.isfinite(cost)):
                return False
    return True


def compare_committed_pairs(
    *,
    repo: Path,
    manifest: dict[str, Any],
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    """Compare 3 committed `(climb, control)` pairs against `base_commit` under the pilot protocol."""
    repo_res = repo.resolve()
    profile_name = str(manifest.get("profile") or "routing")
    if profile_name != "routing":
        raise ValueError("pilot_requires_routing_profile")
    spec = ev.profile(repo_res, profile_name)
    pairs = manifest.get("pairs")
    if not isinstance(pairs, list) or len(pairs) != 3:
        raise ValueError("pilot_requires_exactly_3_pairs")

    base_sha = _resolve_commit(repo_res, str(manifest["base_commit"]))

    # Freeze & verify ALL pair commits exist BEFORE revealing any holdout scores.
    resolved_pairs: list[dict[str, Any]] = []
    for idx, pair in enumerate(pairs, 1):
        if not isinstance(pair, dict) or not isinstance(pair.get("climb"), dict) or not isinstance(pair.get("control"), dict):
            raise ValueError(f"invalid_pair_entry:{idx}")
        c_sha = _resolve_commit(repo_res, str(pair["climb"]["commit"]))
        k_sha = _resolve_commit(repo_res, str(pair["control"]["commit"]))
        for sha in (c_sha, k_sha):
            if _git(repo_res, ["merge-base", "--is-ancestor", base_sha, sha], check=False).returncode:
                raise ValueError(f"unrelated_pilot_commit:{idx}")
            changes = _git(repo_res, ["diff", "--name-only", "--no-renames", "-z", base_sha, sha, "--"])
            if set(changes.stdout.split("\0")) - {"", *spec["allowed_scope"]}:
                raise ValueError(f"out_of_scope_pilot_commit:{idx}")
        resolved_pairs.append(
            {
                "pair_id": str(pair.get("pair_id") or f"pair-{idx}"),
                "author_order": list(pair.get("author_order") or []),
                "climb_meta": dict(pair["climb"]),
                "control_meta": dict(pair["control"]),
                "climb_sha": c_sha,
                "control_sha": k_sha,
            }
        )

    def eval_commit(sha: str) -> dict[str, Any]:
        with _detached_checkout(repo_res, sha) as wt:
            dev_res = ev.measure(repo_res, wt, spec, holdout=False, timeout_s=timeout_s)
            hold_res = ev.measure(repo_res, wt, spec, holdout=True, timeout_s=timeout_s)
        return {"commit": sha, "dev": dev_res, "holdout": hold_res}

    wall_s = manifest.get("wall_s")
    protocol_ok = _matched_protocol(resolved_pairs, wall_s)
    base_eval = eval_commit(base_sha)
    if not all(base_eval[k].get("passed") and base_eval[k].get("score") is not None for k in ("dev", "holdout")):
        raise ValueError("pilot_baseline_failed")
    base_hold_score = float(base_eval["holdout"]["score"])
    base_hold_bd = base_eval["holdout"].get("breakdown") or {}
    base_pl = base_hold_bd.get("pl_accuracy")
    base_en = base_hold_bd.get("en_accuracy")

    direction = spec["direction"]
    pair_reports: list[dict[str, Any]] = []
    climb_hold_gains: list[float] = []
    climb_wins = 0
    any_lang_regression = False
    all_guards_ok = True

    for item in resolved_pairs:
        c_eval = eval_commit(item["climb_sha"])
        k_eval = eval_commit(item["control_sha"])

        def summarize(ev_res: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
            hold = ev_res["holdout"]
            dev = ev_res["dev"]
            h_score = hold.get("score")
            if h_score is None:
                gain = None
            else:
                gain = round((float(h_score) - base_hold_score) if direction == "max" else (base_hold_score - float(h_score)), 2)
            bd = hold.get("breakdown") or {}
            return {
                "commit": ev_res["commit"],
                "dev_score": dev.get("score"),
                "dev_passed": bool(dev.get("passed")),
                "holdout_score": h_score,
                "holdout_passed": bool(hold.get("passed")),
                "holdout_gain": gain,
                "gain_status": "improved" if (gain is not None and gain > 0) else ("no_gain" if gain is not None else "failed"),
                "holdout_pl_accuracy": bd.get("pl_accuracy"),
                "holdout_en_accuracy": bd.get("en_accuracy"),
                "guard_failures": hold.get("guard_failures") or [],
                "trials": meta.get("trials"),
                "elapsed_s": meta.get("elapsed_s"),
                "tokens": meta.get("tokens"),
                "cost_usd": meta.get("cost_usd"),
                "cost_per_pp_gain": _cost_per_pp(meta.get("cost_usd"), gain),
            }

        c_sum = summarize(c_eval, item["climb_meta"])
        k_sum = summarize(k_eval, item["control_meta"])

        if not (c_sum["dev_passed"] and c_sum["holdout_passed"] and
                k_sum["dev_passed"] and k_sum["holdout_passed"]):
            all_guards_ok = False
        if c_sum["holdout_passed"] and c_sum["holdout_gain"] is not None:
            climb_hold_gains.append(float(c_sum["holdout_gain"]))
        else:
            climb_hold_gains.append(0.0)
            all_guards_ok = False

        if c_sum["holdout_passed"]:
            c_pl = c_sum["holdout_pl_accuracy"]
            c_en = c_sum["holdout_en_accuracy"]
            if (base_pl is not None and c_pl is not None and float(c_pl) < float(base_pl)) or (
                base_en is not None and c_en is not None and float(c_en) < float(base_en)
            ):
                any_lang_regression = True

        # Pair win: climb passes guards AND (beats control on holdout OR control failed guards).
        if c_sum["holdout_passed"] and c_sum["holdout_score"] is not None:
            if not k_sum["holdout_passed"] or k_sum["holdout_score"] is None:
                winner = "climb"
                climb_wins += 1
            else:
                better = (
                    float(c_sum["holdout_score"]) > float(k_sum["holdout_score"])
                    if direction == "max"
                    else float(c_sum["holdout_score"]) < float(k_sum["holdout_score"])
                )
                tie = float(c_sum["holdout_score"]) == float(k_sum["holdout_score"])
                if better:
                    winner = "climb"
                    climb_wins += 1
                elif tie:
                    winner = "tie"
                else:
                    winner = "control"
        else:
            winner = "control" if k_sum["holdout_passed"] else "none"

        pair_reports.append(
            {
                "pair_id": item["pair_id"],
                "author_order": item["author_order"],
                "winner": winner,
                "climb": c_sum,
                "control": k_sum,
            }
        )

    median_gain = round(float(statistics.median(climb_hold_gains)), 2)
    min_delta = float(spec["min_delta"])
    passed_threshold = bool(
        protocol_ok and median_gain >= min_delta
        and climb_wins >= 2
        and not any_lang_regression
        and all_guards_ok
    )

    return {
        "measured_at": _utc_now(),
        "profile": spec,
        "base_commit": base_sha,
        "baseline": {
            "dev_score": base_eval["dev"].get("score"),
            "dev_passed": bool(base_eval["dev"].get("passed")),
            "holdout_score": base_hold_score,
            "holdout_passed": bool(base_eval["holdout"].get("passed")),
            "holdout_pl_accuracy": base_pl,
            "holdout_en_accuracy": base_en,
        },
        "pairs": pair_reports,
        "summary": {
            "declared_wall_s_per_arm": wall_s,
            "matched_protocol": protocol_ok,
            "median_holdout_gain": median_gain,
            "required_min_delta": min_delta,
            "climb_wins_vs_control": climb_wins,
            "required_wins": 2,
            "zero_language_regression": not any_lang_regression,
            "all_safety_guards_passed": all_guards_ok,
            "verdict": "PASS_PILOT_THRESHOLD" if passed_threshold else "EXPERIMENTAL_ONLY",
        },
    }


def render_offline_smoke_markdown(report: dict[str, Any]) -> str:
    rb = report["routing_baseline"]
    dev = rb["dev"]
    hold = rb["holdout"]
    dev_bd = dev.get("breakdown") or {}
    hold_bd = hold.get("breakdown") or {}
    feas = rb["feasibility_check"]
    ls = report["latency_smoke"]
    cal = ls["calibration"]
    ab_opt = ls["paired_ab_optimized"]
    ab_inc = ls["paired_ab_incomplete"]
    l_hold = ls["holdout"]
    assertions = ls["smoke_assertions"]

    lines = [
        "# Nestra v0.26.0 — Offline Climb Evaluator Baseline & Latency Smoke",
        "",
        f"- **Measured at:** `{report['measured_at']}`",
        f"- **Platform:** `{report['platform']}` · macOS Seatbelt (`sandbox-exec`) isolated subprocesses",
        f"- **Model 3-pair pilot status:** `{report['model_pairs_status']}` (zero fabricated model results; run `compare-pairs` once committed model variants exist)",
        "",
        "## 1. Routing Profile Baseline (`routing` — Nestra PL/EN deterministic pure routing)",
        "",
        f"- **Base commit:** `{rb['commit']}`",
        f"- **Evaluator SHA-256:** `{rb['profile']['evaluator_sha256']}`",
        f"- **Target / Min delta:** `{rb['profile']['target']}%` / `+{rb['profile']['min_delta']}%` (`fixed_baseline`)",
        "",
        "| Split | Accuracy | PL | EN | Safety Guards | Elapsed |",
        "|---|---:|---:|---:|---|---:|",
        f"| Dev (`50` cases) | **{dev['score']}%** ({dev_bd['matched']}/{dev_bd['total']}) | {dev_bd['pl_accuracy']}% ({dev_bd['pl_matched']}/{dev_bd['pl_total']}) | {dev_bd['en_accuracy']}% ({dev_bd['en_matched']}/{dev_bd['en_total']}) | {'PASS (100%)' if dev['passed'] else 'FAIL'} | {dev['elapsed_s']} s |",
        f"| Holdout (`50` cases, disjoint families) | **{hold['score']}%** ({hold_bd['matched']}/{hold_bd['total']}) | {hold_bd['pl_accuracy']}% ({hold_bd['pl_matched']}/{hold_bd['pl_total']}) | {hold_bd['en_accuracy']}% ({hold_bd['en_matched']}/{hold_bd['en_total']}) | {'PASS (100%)' if hold['passed'] else 'FAIL'} | {hold['elapsed_s']} s |",
        "",
        f"- **Pre-start measurability check:** `{'PASS' if feas['measurable_for_pilot'] else 'FAIL'}` "
        f"(resolution `{feas['resolution_per_case_pp']} pp/case`, headroom `{feas['headroom_to_target_pp']} pp` >= `{feas['min_delta_pp']} pp`, safety guards 100%).",
        "",
        "## 2. Latency Profile Smoke (`latency` — Disposable Git Fixtures, `paired_ab`)",
        "",
        f"- **Calibration baseline (5 samples, 1 warmup):** median `{cal['median_ms']} ms`, min `{cal['min_ms']} ms`, max `{cal['max_ms']} ms`, IQR `{cal['iqr_ms']} ms`, MAD `{cal['mad_ms']} ms`, noise floor `{cal['noise_floor']} ms`.",
        f"- **Paired A/B (`baseline` vs `optimized`, 5 alternating pairs):** outcome **`{ab_opt['outcome']}`**, baseline median `{ab_opt['baseline_median']} ms` → candidate median `{ab_opt['candidate_median']} ms`, median gain **`+{ab_opt['median_diff']} ms`** (`{ab_opt['wins']}/{len(ab_opt['pairs'])}` pair wins, threshold `{ab_opt['threshold']} ms`).",
        f"- **Paired A/B (`baseline` vs `incomplete` dropping 12 items):** outcome **`{ab_inc['outcome']}`**, `passed={ab_inc['passed']}`, recorded fast score `{ab_inc.get('candidate_score')} ms`, guard failures: `{', '.join(ab_inc.get('guard_failures', [])[:2])}`.",
        f"- **Holdout verification:** baseline `{l_hold['baseline']['score']} ms` (`passed={l_hold['baseline']['passed']}`), optimized `{l_hold['optimized']['score']} ms` (`passed={l_hold['optimized']['passed']}`), incomplete `{l_hold['incomplete']['score']} ms` (`passed={l_hold['incomplete']['passed']}`).",
        f"- **CLI runner smoke (`python_cli`):** optimized sample `{ls['cli_runner_smoke']['optimized_sample']['score']} ms` (`passed={ls['cli_runner_smoke']['optimized_sample']['passed']}`).",
        f"- **All latency smoke assertions passed:** `{all(assertions.values())}`",
        "",
        "## 3. Running the 3-Pair Committed Model Comparison",
        "",
        "```bash",
        "python3 benchmarks/climb_pilot.py compare-pairs \\",
        "  --repo . \\",
        "  --manifest /path/to/committed_3pairs.json \\",
        "  --out /path/to/pilot_comparison.json",
        "```",
        "",
    ]
    return "\n".join(lines)


def _build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="climb_pilot",
        description="Nestra v0.26.0 AI hill-climbing pilot & offline smoke benchmark runner.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_base = sub.add_parser("baseline", help="Run offline sandboxed routing baseline (dev + holdout).")
    p_base.add_argument("--repo", type=Path, default=_REPO_ROOT)
    p_base.add_argument("--commit", default="HEAD")
    p_base.add_argument("--timeout-s", type=float, default=60.0)
    p_base.add_argument("--out", type=Path, default=None)

    p_lat = sub.add_parser("latency-smoke", help="Run disposable git fixture latency paired_ab smoke.")
    p_lat.add_argument("--pairs", type=int, default=5)
    p_lat.add_argument("--warmup", type=int, default=1)
    p_lat.add_argument("--timeout-s", type=float, default=30.0)
    p_lat.add_argument("--out", type=Path, default=None)

    p_cmp = sub.add_parser("compare-pairs", help="Compare 3 committed (climb, control) pairs against base_commit.")
    p_cmp.add_argument("--repo", type=Path, default=_REPO_ROOT)
    p_cmp.add_argument("--manifest", required=True, type=Path)
    p_cmp.add_argument("--timeout-s", type=float, default=60.0)
    p_cmp.add_argument("--out", type=Path, default=None)

    p_off = sub.add_parser("offline-smoke", help="Run routing baseline + latency smoke and record measured results.")
    p_off.add_argument("--repo", type=Path, default=_REPO_ROOT)
    p_off.add_argument("--commit", default="HEAD")
    p_off.add_argument("--json-out", type=Path, default=_BENCHMARKS_DIR / "climb_pilot_results.json")
    p_off.add_argument("--md-out", type=Path, default=_BENCHMARKS_DIR / "climb_pilot_results.md")

    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    if args.command == "baseline":
        result = run_routing_baseline(args.repo, commit=args.commit, timeout_s=args.timeout_s)
        if args.out:
            args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        return 0
    if args.command == "latency-smoke":
        result = run_latency_smoke(pairs=args.pairs, warmup=args.warmup, timeout_s=args.timeout_s)
        if args.out:
            args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        return 0
    if args.command == "compare-pairs":
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        result = compare_committed_pairs(repo=args.repo, manifest=manifest, timeout_s=args.timeout_s)
        if args.out:
            args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        return 0
    if args.command == "offline-smoke":
        routing_base = run_routing_baseline(args.repo, commit=args.commit)
        latency_smoke = run_latency_smoke()
        report = {
            "measured_at": _utc_now(),
            "platform": sys.platform,
            "model_pairs_status": "not_run_offline",
            "routing_baseline": routing_base,
            "latency_smoke": latency_smoke,
        }
        args.json_out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        args.md_out.write_text(render_offline_smoke_markdown(report), encoding="utf-8")
        sys.stdout.write(json.dumps({"ok": True, "json_out": str(args.json_out), "md_out": str(args.md_out),
                                     "routing_dev": routing_base["dev"]["score"],
                                     "routing_holdout": routing_base["holdout"]["score"],
                                     "latency_assertions": latency_smoke["smoke_assertions"]}, indent=2) + "\n")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
