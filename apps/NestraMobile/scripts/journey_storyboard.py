#!/usr/bin/env python3
"""Assemble chronological Journey Storyboard PNGs and advisory manifest.json from XCUITest captures."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build chronological Journey Storyboards and manifest.json.")
    parser.add_argument("--raw-dir", required=True, help="Directory containing <appearance>/<journey>/steps.jsonl & PNGs.")
    parser.add_argument("--output-dir", required=True, help="Destination directory for storyboards, frames, and manifest.json.")
    parser.add_argument("--git-sha", default="unknown", help="Git commit SHA being evaluated.")
    parser.add_argument("--device", default="iPhone Simulator", help="Simulator device label.")
    parser.add_argument("--os-version", default="iOS", help="Simulator OS version.")
    parser.add_argument("--scopes", default="read,code_read,chat,decide", help="Comma-separated scopes used during capture.")
    parser.add_argument("--helper-bin", default="", help="Optional precompiled journey_storyboard binary path.")
    args = parser.parse_args(argv)

    raw_dir = Path(args.raw_dir).resolve()
    out_dir = Path(args.output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    frames_root = out_dir / "frames"
    frames_root.mkdir(parents=True, exist_ok=True)

    script_dir = Path(__file__).resolve().parent
    swift_src = script_dir / "journey_storyboard.swift"

    tmp_bin_dir: Path | None = None
    try:
        if args.helper_bin and Path(args.helper_bin).is_file():
            helper = Path(args.helper_bin)
        else:
            tmp_bin_dir = Path(tempfile.mkdtemp(prefix="nestra-sb-bin-"))
            helper = tmp_bin_dir / "journey_storyboard"
            subprocess.run(
                ["xcrun", "swiftc", str(swift_src), "-o", str(helper)],
                check=True,
                capture_output=True,
                text=True,
            )

        journeys_manifest: list[dict[str, Any]] = []
        appearances_seen: list[str] = []

        for app_dir in sorted(p for p in raw_dir.iterdir() if p.is_dir()):
            appearance = app_dir.name
            for j_dir in sorted(p for p in app_dir.iterdir() if p.is_dir()):
                trace = j_dir / "steps.jsonl"
                if not trace.is_file():
                    continue
                journey_id = j_dir.name
                sb_name = f"storyboard_{journey_id}_{appearance}.png"
                sb_path = out_dir / sb_name
                metrics_path = j_dir / "_metrics.json"

                proc = subprocess.run(
                    [
                        str(helper),
                        str(j_dir),
                        journey_id,
                        appearance,
                        args.git_sha,
                        f"{args.device} ({args.os_version})",
                        str(sb_path),
                        str(metrics_path),
                    ],
                    capture_output=True,
                    text=True,
                )
                if proc.returncode != 0:
                    print(proc.stdout + proc.stderr, file=sys.stderr)
                    return proc.returncode

                result = json.loads(metrics_path.read_text(encoding="utf-8"))
                dest_frames = frames_root / f"{journey_id}_{appearance}"
                dest_frames.mkdir(parents=True, exist_ok=True)
                for png in sorted(j_dir.glob("*.png")):
                    shutil.copy2(png, dest_frames / png.name)
                shutil.copy2(trace, dest_frames / "steps.jsonl")

                if appearance not in appearances_seen:
                    appearances_seen.append(appearance)
                journeys_manifest.append({
                    "id": journey_id,
                    "appearance": appearance,
                    "storyboard": sb_name,
                    "frames_dir": f"frames/{journey_id}_{appearance}",
                    "jump_hints": sum(1 for st in result["steps"] if st.get("appearance_jump_hint")),
                    "steps": result["steps"],
                })
                if proc.stdout.strip():
                    print(proc.stdout.strip())

        if not journeys_manifest:
            print("journey_storyboard.py: no journey captures found in raw-dir", file=sys.stderr)
            return 1

        manifest = {
            "schema_version": "0.16",
            "git_sha": args.git_sha,
            "device": args.device,
            "os_version": args.os_version,
            "scopes": [s.strip() for s in args.scopes.split(",") if s.strip()],
            "appearances": appearances_seen,
            "advisory_note": "mean_luma, delta_luma, appearance_jump_hint, and ocr_preview are strictly advisory hints for multimodal reviewers.",
            "journeys": journeys_manifest,
        }
        (out_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"Journey manifest written: {out_dir / 'manifest.json'} ({len(journeys_manifest)} journey runs)")
        return 0
    finally:
        if tmp_bin_dir is not None:
            shutil.rmtree(tmp_bin_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
