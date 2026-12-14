#!/usr/bin/env python3
"""Aggregate Nestra Arena blind votes (`benchmarks/votes.jsonl`) into win-rates and Elo ratings."""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any


DEFAULT_VOTES_PATH = Path(__file__).resolve().parent / "votes.jsonl"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Summarize Nestra Arena blind human votes.")
    parser.add_argument(
        "--votes-file",
        default=str(DEFAULT_VOTES_PATH),
        help=f"Path to JSONL votes file (default: {DEFAULT_VOTES_PATH}).",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary.")
    return parser.parse_args(argv)


def load_votes(path: Path) -> tuple[list[dict[str, Any]], int]:
    votes: list[dict[str, Any]] = []
    malformed = 0
    if not path.is_file():
        return votes, malformed
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            malformed += 1
            continue
        if isinstance(obj, dict):
            votes.append(obj)
        else:
            malformed += 1
    return votes, malformed


def compute_leaderboard(votes: list[dict[str, Any]], malformed: int) -> dict[str, Any]:
    elo: dict[str, float] = defaultdict(lambda: 1500.0)
    wins: dict[str, int] = defaultdict(int)
    appearances: dict[str, int] = defaultdict(int)
    durations: dict[str, list[float]] = defaultdict(list)
    dim_scores: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    by_artifact: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    k_factor = 32.0

    for vote in votes:
        lanes = [str(x) for x in (vote.get("lanes") or []) if isinstance(x, str)]
        winner = vote.get("winner_lane")
        art = str(vote.get("artifact_type") or "unknown")

        for lane in lanes:
            appearances[lane] += 1
            # Ensure lane appears in Elo table
            _ = elo[lane]

        if isinstance(winner, str) and winner in lanes:
            wins[winner] += 1
            by_artifact[art][winner] += 1
            # Pairwise Elo update: winner beats every other participating lane in the same arena run
            losers = [lane for lane in lanes if lane != winner]
            if losers:
                scaled_k = k_factor / len(losers)
                for loser in losers:
                    exp_w = 1.0 / (1.0 + 10.0 ** ((elo[loser] - elo[winner]) / 400.0))
                    exp_l = 1.0 - exp_w
                    elo[winner] += scaled_k * (1.0 - exp_w)
                    elo[loser] += scaled_k * (0.0 - exp_l)

        durs = vote.get("durations_seconds")
        if isinstance(durs, dict):
            for lane, secs in durs.items():
                if isinstance(secs, (int, float)):
                    durations[str(lane)].append(float(secs))

        scores = vote.get("scores")
        if isinstance(scores, dict):
            for lane, dims in scores.items():
                if isinstance(dims, dict):
                    for dim, val in dims.items():
                        if isinstance(val, (int, float)):
                            dim_scores[str(lane)][str(dim)].append(float(val))

    ranked = []
    for lane in sorted(appearances.keys(), key=lambda x: (-elo[x], -wins[x], x)):
        app = appearances[lane]
        w = wins[lane]
        avg_dims = {
            dim: round(statistics.mean(vals), 2)
            for dim, vals in sorted(dim_scores[lane].items())
            if vals
        }
        ranked.append(
            {
                "lane": lane,
                "elo": round(elo[lane], 1),
                "wins": w,
                "appearances": app,
                "win_rate_pct": round((w / app) * 100, 1) if app else 0.0,
                "median_seconds": round(statistics.median(durations[lane]), 1) if durations[lane] else None,
                "avg_scores": avg_dims,
            }
        )

    return {
        "total_votes": len(votes),
        "malformed_lines": malformed,
        "leaderboard": ranked,
        "wins_by_artifact": {k: dict(v) for k, v in sorted(by_artifact.items())},
    }


def format_leaderboard(data: dict[str, Any], path: Path) -> str:
    lines = [f"Nestra Arena Leaderboard ({path})", "=" * 62]
    if data["total_votes"] == 0:
        lines.append("No votes recorded yet. Open an arena.html, vote blind, and append to votes.jsonl.")
        return "\n".join(lines)

    lines.append(f"Total blind arena runs voted: {data['total_votes']}")
    if data["malformed_lines"]:
        lines.append(f"Skipped malformed lines: {data['malformed_lines']}")
    lines.append("")
    lines.append(f"{'LANE':<12} {'ELO':>7} {'WINS':>8} {'WIN%':>7} {'MED TIME':>9}  AVG SCORES (craft/corr/orig)")
    lines.append("-" * 76)
    for row in data["leaderboard"]:
        med = f"{row['median_seconds']}s" if row["median_seconds"] is not None else "n/a"
        sc = row["avg_scores"]
        sc_str = (
            f"{sc.get('craft', '-')}/{sc.get('correctness', '-')}/{sc.get('originality', '-')}"
            if sc
            else "-"
        )
        lines.append(
            f"{row['lane']:<12} {row['elo']:>7.1f} {row['wins']:>3}/{row['appearances']:<4} "
            f"{row['win_rate_pct']:>6.1f}% {med:>9}  {sc_str}"
        )

    if data["wins_by_artifact"]:
        lines.append("")
        lines.append("Wins by Artifact Type:")
        for art, counts in data["wins_by_artifact"].items():
            summary = ", ".join(f"{lane}={cnt}" for lane, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
            lines.append(f"  {art:<10} {summary}")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    path = Path(args.votes_file).expanduser()
    votes, malformed = load_votes(path)
    data = compute_leaderboard(votes, malformed)
    if args.as_json:
        print(json.dumps(data, indent=2))
    else:
        print(format_leaderboard(data, path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
