#!/usr/bin/env python3
"""Nestra Arena — blind human evaluation & raw benchmark harness for Neon, Astra, CHALLENGE, and BLIND."""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "skill" / "scripts"
RUN_NEON = SCRIPTS_DIR / "run_neon.py"
RUN_ASTRA = SCRIPTS_DIR / "run_astra.py"
TASKS_DIR = BENCH_DIR / "tasks"
RUNS_DIR = BENCH_DIR / "runs"

sys.path.insert(0, str(BENCH_DIR))
import render as arena_render  # noqa: E402
import screenshot as arena_screenshot  # noqa: E402


QUOTA_PATTERNS = (
    "usage limit",
    "quota exceeded",
    "rate limit",
    "insufficient_quota",
    "429",
)

SUPPORTED_LANES = ("neon", "astra", "challenge", "blind")
SUPPORTED_ARTIFACTS = ("svg", "html", "markdown", "code")


def slugify(text: str, max_len: int = 36) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return (slug[:max_len].strip("-") or "custom-task")


def is_quota_error(text: str) -> bool:
    lower = text.lower()
    return any(pat in lower for pat in QUOTA_PATTERNS)


def extract_between_markers(stdout: str, start_marker: str, end_marker: str) -> str:
    start = stdout.find(start_marker)
    if start == -1:
        return ""
    start += len(start_marker)
    end = stdout.find(end_marker, start)
    if end == -1:
        return stdout[start:].strip()
    return stdout[start:end].strip()


def extract_artifact(raw_text: str, artifact_type: str) -> tuple[str, dict[str, Any]]:
    """Extract clean deliverable and run lightweight objective checks without leaking model identity."""
    text = raw_text.strip()
    meta: dict[str, Any] = {}

    if artifact_type == "svg":
        # Prefer fenced svg block or raw <svg ...>...</svg>
        match = re.search(r"<svg\b[\s\S]*?</svg>", text, re.IGNORECASE)
        svg = match.group(0).strip() if match else text
        valid_xml = False
        has_viewbox = False
        try:
            root = ET.fromstring(svg)
            valid_xml = root.tag.lower().endswith("svg")
            has_viewbox = "viewBox" in root.attrib or "viewbox" in root.attrib
        except ET.ParseError:
            valid_xml = False
        meta = {
            "valid_svg_xml": valid_xml,
            "has_viewbox": has_viewbox,
            "bytes": len(svg.encode("utf-8")),
        }
        return svg, meta

    if artifact_type == "html":
        fenced = re.search(r"```html\s*([\s\S]*?)```", text, re.IGNORECASE)
        candidate = fenced.group(1).strip() if fenced else text
        doc_match = re.search(r"(<!DOCTYPE html>[\s\S]*?</html>|<html\b[\s\S]*?</html>)", candidate, re.IGNORECASE)
        html_doc = doc_match.group(1).strip() if doc_match else candidate
        meta = {
            "has_html_tag": "<html" in html_doc.lower(),
            "has_script": "<script" in html_doc.lower(),
            "bytes": len(html_doc.encode("utf-8")),
        }
        return html_doc, meta

    if artifact_type == "code":
        fenced = re.search(r"```(?:python|py)\s*([\s\S]*?)```", text, re.IGNORECASE)
        code = fenced.group(1).strip() if fenced else text
        meta = {"bytes": len(code.encode("utf-8"))}
        return code, meta

    meta = {"bytes": len(text.encode("utf-8"))}
    return text, meta


def artifact_format_instruction(artifact_type: str, code_target: str | None = None) -> str:
    if artifact_type == "svg":
        return (
            "OUTPUT REQUIREMENT: Do NOT call tools or create files. Return a single complete, self-contained, "
            "valid SVG document starting with `<svg` and ending with `</svg>` with an explicit `viewBox`. "
            "Use ZERO external images, URLs, or web fonts. No surrounding commentary."
        )
    if artifact_type == "html":
        return (
            "OUTPUT REQUIREMENT: Do NOT call tools or create files. Return a single complete, self-contained "
            "HTML5 document (`<!DOCTYPE html>...</html>`) with all CSS and JS inline. "
            "Use ZERO external CDN scripts, stylesheets, images, or fonts. No surrounding commentary."
        )
    if artifact_type == "code":
        target_note = f"Edit `{code_target}` directly in the workspace." if code_target else "Provide the complete updated code."
        return (
            f"OUTPUT REQUIREMENT: {target_note} Keep the API compatible with existing callers and "
            "also include the final complete code in a single fenced ```python block."
        )
    return "OUTPUT REQUIREMENT: Return a clear, well-structured Markdown response with concrete recommendations."


def call_model(
    model_role: str,
    prompt: str,
    workspace: Path,
    nestra_mode: str,
    exec_mode: str = "read-only",
    timeout_seconds: int = 300,
    images: list[Path] | None = None,
) -> dict[str, Any]:
    """Invoke Neon or Astra via Nestra CLI wrappers and return structured telemetry."""
    started = time.monotonic()
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as tf:
        tf.write(prompt)
        brief_path = Path(tf.name)

    try:
        if model_role == "neon":
            cmd = [
                sys.executable,
                str(RUN_NEON),
                "--workspace",
                str(workspace),
                "--nestra-mode",
                nestra_mode,
                "--mode",
                exec_mode,
                "--task-file",
                str(brief_path),
            ]
            if timeout_seconds > 0:
                cmd.extend(["--timeout-seconds", str(timeout_seconds)])
            start_m, end_m = "=== NEON RESPONSE ===", "=== END NEON RESPONSE ==="
        elif model_role == "astra":
            cmd = [
                sys.executable,
                str(RUN_ASTRA),
                "--workspace",
                str(workspace),
                "--nestra-mode",
                nestra_mode,
                "--mode",
                exec_mode,
                "--task-file",
                str(brief_path),
            ]
            if timeout_seconds > 0:
                cmd.extend(["--timeout-seconds", str(timeout_seconds)])
            for img in images or []:
                cmd.extend(["--image", str(img)])
            start_m, end_m = "=== ASTRA RESPONSE ===", "=== END ASTRA RESPONSE ==="
        else:
            raise ValueError(f"Unknown model role: {model_role}")

        proc = subprocess.run(
            cmd,
            cwd=str(workspace),
            capture_output=True,
            text=True,
            check=False,
        )
        duration = round(time.monotonic() - started, 2)
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        response = extract_between_markers(proc.stdout or "", start_m, end_m)
        status = "ok"
        error_msg = ""
        if proc.returncode != 0 or not response:
            if proc.returncode == 75 or is_quota_error(combined):
                status = "unavailable_quota"
                error_msg = "Provider usage/quota limit reached."
            else:
                status = "error"
                tail = [line.strip() for line in combined.splitlines() if line.strip()][-4:]
                error_msg = " | ".join(tail) or f"exit code {proc.returncode}"

        return {
            "model": model_role,
            "status": status,
            "exit_code": proc.returncode,
            "duration_seconds": duration,
            "response": response,
            "error": error_msg,
            "raw_log": combined[-4000:],
        }
    finally:
        try:
            brief_path.unlink()
        except OSError:
            pass


def run_hidden_tests(workspace: Path, hidden_tests_path: Path) -> dict[str, Any]:
    """Run hidden unittest file against an isolated lane workspace."""
    test_copy = workspace / "_nestra_hidden_tests.py"
    shutil.copy2(hidden_tests_path, test_copy)
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", "-v", test_copy.name],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        output = (proc.stdout or "") + "\n" + (proc.stderr or "")
        ran_match = re.search(r"Ran (\d+) tests?", output)
        total = int(ran_match.group(1)) if ran_match else 0
        fails = len(re.findall(r"^(?:FAIL|ERROR):", output, re.MULTILINE))
        passed = max(0, total - fails) if proc.returncode != 0 else total
        return {
            "ran": True,
            "passed": passed,
            "total": total,
            "all_passed": proc.returncode == 0 and total > 0,
            "output": output.strip()[-4000:],
        }
    except subprocess.TimeoutExpired:
        return {
            "ran": True,
            "passed": 0,
            "total": 0,
            "all_passed": False,
            "output": "Hidden test suite timed out after 60s.",
        }
    finally:
        try:
            test_copy.unlink()
        except OSError:
            pass


def prepare_workspace(base_dir: Path, starter_dir: Path | None) -> Path:
    base_dir.mkdir(parents=True, exist_ok=True)
    if starter_dir and starter_dir.is_dir():
        for item in starter_dir.iterdir():
            dest = base_dir / item.name
            if item.is_dir():
                shutil.copytree(item, dest, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dest)
    return base_dir


def read_code_deliverable(
    workspace: Path,
    code_target: str | None,
    fallback_text: str,
    starter_dir: Path | None = None,
) -> str:
    extracted, _ = extract_artifact(fallback_text, "code")
    if code_target:
        target = workspace / code_target
        if target.is_file():
            disk_text = target.read_text(encoding="utf-8")
            starter_text = None
            if starter_dir and (starter_dir / code_target).is_file():
                starter_text = (starter_dir / code_target).read_text(encoding="utf-8")
            # If the model returned updated code in text without writing disk, sync it to disk
            if starter_text is not None and disk_text == starter_text and extracted and extracted != starter_text:
                target.write_text(extracted, encoding="utf-8")
                return extracted
            return disk_text
    return extracted


def execute_lane(
    lane: str,
    task_prompt: str,
    artifact_type: str,
    lane_dir: Path,
    starter_dir: Path | None,
    code_target: str | None,
    hidden_tests_path: Path | None,
    challenge_lead: str,
    visual_challenge: bool,
    timeout_seconds: int,
) -> dict[str, Any]:
    """Execute one Arena lane in an isolated workspace and return full telemetry + final artifact."""
    ws = prepare_workspace(lane_dir / "workspace", starter_dir)
    fmt = artifact_format_instruction(artifact_type, code_target)
    base_prompt = f"{task_prompt.strip()}\n\n{fmt}"
    exec_mode = "auto" if artifact_type == "code" else "read-only"

    started = time.monotonic()
    trace: list[dict[str, Any]] = []
    critique_text = ""
    final_raw = ""
    status = "ok"
    error = ""

    if lane in ("neon", "astra"):
        res = call_model(lane, base_prompt, ws, "SOLO", exec_mode=exec_mode, timeout_seconds=timeout_seconds)
        trace.append({"step": "solo", "model": lane, "duration_seconds": res["duration_seconds"], "status": res["status"]})
        status, error, final_raw = res["status"], res["error"], res["response"]

    elif lane == "challenge":
        lead = challenge_lead
        reviewer = "neon" if lead == "astra" else "astra"

        # Step 1: Author builds draft
        draft_res = call_model(lead, base_prompt, ws, "SOLO", exec_mode=exec_mode, timeout_seconds=timeout_seconds)
        trace.append({"step": "draft", "model": lead, "duration_seconds": draft_res["duration_seconds"], "status": draft_res["status"]})
        if draft_res["status"] != "ok":
            status, error = draft_res["status"], f"draft ({lead}) failed: {draft_res['error']}"
        else:
            draft_artifact = (
                read_code_deliverable(ws, code_target, draft_res["response"], starter_dir)
                if artifact_type == "code"
                else extract_artifact(draft_res["response"], artifact_type)[0]
            )
            preview_images: list[Path] = []
            visual_note = ""
            if visual_challenge and artifact_type in ("svg", "html"):
                draft_file = ws / (f"draft.{artifact_type}")
                draft_file.write_text(draft_artifact, encoding="utf-8")
                png_out = ws / "draft_preview.png"
                rendered = (
                    arena_screenshot.render_svg_to_png(draft_file, png_out)
                    if artifact_type == "svg"
                    else arena_screenshot.render_html_to_png(draft_file, png_out)
                )
                if rendered and rendered.is_file():
                    preview_images.append(rendered)
                    if reviewer == "neon":
                        visual_note = (
                            f"\nA rendered screenshot of the artifact is saved at `{rendered}`. "
                            "Inspect it visually with your file-reading tool before writing your critique!\n"
                        )
                    else:
                        visual_note = (
                            "\nA rendered screenshot of the artifact is attached. "
                            "Inspect it visually for alignment, contrast, proportions, clipping, and craft defects!\n"
                        )

            # Step 2: Blind Reviewer hunts concrete defects (NO author commentary!)
            tool_guard = (
                "Do NOT execute shell commands or create files; only read the screenshot image if mentioned, "
                "and write your critique directly in text.\n"
            )
            review_prompt = (
                "You are performing a BLIND Nestra CHALLENGE review. You have NOT seen the author's reasoning.\n"
                "Find concrete, verifiable defects, visual/layout flaws, missing requirements, or broken edge cases.\n"
                "Format every finding as: `Claim -> Evidence -> Consequence -> Concrete Fix`.\n"
                "No fluff or 'just in case' nitpicks. If the artifact is already strong, point out the top 2-4 highest-impact upgrades.\n"
                f"{tool_guard}\n"
                f"ORIGINAL REQUIREMENTS:\n{task_prompt.strip()}\n"
                f"{visual_note}\n"
                f"FINISHED ARTIFACT TO CHALLENGE:\n```\n{draft_artifact}\n```\n"
            )
            rev_res = call_model(
                reviewer,
                review_prompt,
                ws,
                "CHALLENGE",
                exec_mode="read-only",
                timeout_seconds=timeout_seconds,
                images=preview_images if reviewer == "astra" else None,
            )
            trace.append(
                {
                    "step": "blind_challenge",
                    "model": reviewer,
                    "duration_seconds": rev_res["duration_seconds"],
                    "status": rev_res["status"],
                    "visual_screenshot": bool(preview_images),
                }
            )
            if rev_res["status"] != "ok":
                status, error = rev_res["status"], f"challenge reviewer ({reviewer}) failed: {rev_res['error']}"
            else:
                critique_text = rev_res["response"]
                # Step 3: Author addresses verified findings and produces final artifact
                fix_prompt = (
                    "An independent blind reviewer inspected your finished artifact against the original requirements.\n"
                    "Evaluate each finding strictly on evidence, fix every real defect, and elevate the final artifact.\n\n"
                    f"ORIGINAL REQUIREMENTS:\n{task_prompt.strip()}\n\n"
                    f"YOUR PREVIOUS DRAFT:\n```\n{draft_artifact}\n```\n\n"
                    f"BLIND REVIEWER FINDINGS:\n{critique_text}\n\n"
                    f"{fmt}"
                )
                fix_res = call_model(lead, fix_prompt, ws, "CHALLENGE", exec_mode=exec_mode, timeout_seconds=timeout_seconds)
                trace.append({"step": "author_fix", "model": lead, "duration_seconds": fix_res["duration_seconds"], "status": fix_res["status"]})
                status, error, final_raw = fix_res["status"], fix_res["error"], fix_res["response"]

    elif lane == "blind":
        ws_neon = prepare_workspace(lane_dir / "ws_neon", starter_dir)
        ws_astra = prepare_workspace(lane_dir / "ws_astra", starter_dir)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_neon = pool.submit(call_model, "neon", base_prompt, ws_neon, "BLIND", exec_mode, timeout_seconds)
            f_astra = pool.submit(call_model, "astra", base_prompt, ws_astra, "BLIND", exec_mode, timeout_seconds)
            res_neon = f_neon.result()
            res_astra = f_astra.result()

        trace.append({"step": "blind_neon", "model": "neon", "duration_seconds": res_neon["duration_seconds"], "status": res_neon["status"]})
        trace.append({"step": "blind_astra", "model": "astra", "duration_seconds": res_astra["duration_seconds"], "status": res_astra["status"]})

        if res_neon["status"] != "ok" or res_astra["status"] != "ok":
            bad = [r for r in (res_neon, res_astra) if r["status"] != "ok"]
            status = "unavailable_quota" if any(r["status"] == "unavailable_quota" for r in bad) else "error"
            error = "; ".join(f"{r['model']}: {r['error']}" for r in bad)
        else:
            art_neon = (
                read_code_deliverable(ws_neon, code_target, res_neon["response"], starter_dir)
                if artifact_type == "code"
                else extract_artifact(res_neon["response"], artifact_type)[0]
            )
            art_astra = (
                read_code_deliverable(ws_astra, code_target, res_astra["response"], starter_dir)
                if artifact_type == "code"
                else extract_artifact(res_astra["response"], artifact_type)[0]
            )
            critique_text = (
                "Both models produced fully independent solutions before synthesis.\n"
                f"- Solution 1 (Neon): {len(art_neon)} chars\n"
                f"- Solution 2 (Astra): {len(art_astra)} chars"
            )
            synth_prompt = (
                "Two independent models solved the exact same task BLIND (without seeing each other's work).\n"
                "Compare both solutions critically, take the strongest architectural/visual/correctness elements "
                "(do NOT create a bland average — pick the sharpest concept and reinforce it with any edge cases or "
                "details only the other solution caught), and produce ONE final cohesive deliverable.\n\n"
                f"ORIGINAL REQUIREMENTS:\n{task_prompt.strip()}\n\n"
                f"INDEPENDENT SOLUTION 1:\n```\n{art_neon}\n```\n\n"
                f"INDEPENDENT SOLUTION 2:\n```\n{art_astra}\n```\n\n"
                f"{fmt}"
            )
            synth_model = challenge_lead
            synth_res = call_model(synth_model, synth_prompt, ws, "BLIND", exec_mode=exec_mode, timeout_seconds=timeout_seconds)
            trace.append({"step": "synthesis", "model": synth_model, "duration_seconds": synth_res["duration_seconds"], "status": synth_res["status"]})
            status, error, final_raw = synth_res["status"], synth_res["error"], synth_res["response"]
    else:
        raise ValueError(f"Unsupported lane: {lane}")

    total_duration = round(time.monotonic() - started, 2)

    if artifact_type == "code":
        final_artifact = read_code_deliverable(ws, code_target, final_raw, starter_dir) if status == "ok" else ""
        if status == "ok" and code_target:
            target_path = ws / code_target
            if final_artifact and not target_path.exists():
                target_path.write_text(final_artifact, encoding="utf-8")
        artifact_meta: dict[str, Any] = {"bytes": len(final_artifact.encode("utf-8"))}
    else:
        final_artifact, artifact_meta = extract_artifact(final_raw, artifact_type) if status == "ok" else ("", {})

    test_report: dict[str, Any] | None = None
    if status == "ok" and artifact_type == "code" and hidden_tests_path and hidden_tests_path.is_file():
        test_report = run_hidden_tests(ws, hidden_tests_path)

    # Save final artifact file for easy inspection
    if status == "ok" and final_artifact:
        ext = {"svg": "svg", "html": "html", "markdown": "md", "code": "py"}.get(artifact_type, "txt")
        (lane_dir / f"artifact.{ext}").write_text(final_artifact, encoding="utf-8")

    return {
        "lane": lane,
        "status": status,
        "error": error,
        "duration_seconds": total_duration,
        "artifact": final_artifact,
        "artifact_meta": artifact_meta,
        "test_report": test_report,
        "critique": critique_text,
        "trace": trace,
    }


def load_task_spec(task_arg: str) -> dict[str, Any]:
    """Load a Golden Suite task by name/slug or explicit path."""
    candidate = Path(task_arg)
    if not candidate.exists():
        # Search benchmarks/tasks/
        json_direct = TASKS_DIR / f"{task_arg}.json"
        dir_task = TASKS_DIR / task_arg / "task.json"
        if json_direct.is_file():
            candidate = json_direct
        elif dir_task.is_file():
            candidate = dir_task
        else:
            matches = sorted(TASKS_DIR.glob(f"*{task_arg}*"))
            for m in matches:
                if m.is_file() and m.suffix == ".json":
                    candidate = m
                    break
                if m.is_dir() and (m / "task.json").is_file():
                    candidate = m / "task.json"
                    break

    if not candidate.is_file():
        available = list_available_tasks()
        raise FileNotFoundError(f"Task '{task_arg}' not found. Available tasks: {', '.join(available)}")

    spec = json.loads(candidate.read_text(encoding="utf-8"))
    base = candidate.parent
    if spec.get("starter_dir"):
        spec["starter_dir_abs"] = str((base / spec["starter_dir"]).resolve())
    if spec.get("hidden_tests"):
        spec["hidden_tests_abs"] = str((base / spec["hidden_tests"]).resolve())
    return spec


def list_available_tasks() -> list[str]:
    names: list[str] = []
    if not TASKS_DIR.is_dir():
        return names
    for item in sorted(TASKS_DIR.iterdir()):
        if item.is_file() and item.suffix == ".json":
            names.append(item.stem)
        elif item.is_dir() and (item / "task.json").is_file():
            names.append(item.name)
    return names


def build_run_manifest(
    run_id: str,
    title: str,
    prompt: str,
    artifact_type: str,
    lane_results: list[dict[str, Any]],
    blind_seed: int | None = None,
) -> dict[str, Any]:
    """Assign randomized blind candidate labels (A, B, C, D) to results."""
    rng = secrets.SystemRandom() if blind_seed is None else __import__("random").Random(blind_seed)
    shuffled = list(lane_results)
    rng.shuffle(shuffled)

    labels = [chr(ord("A") + i) for i in range(len(shuffled))]
    candidates: list[dict[str, Any]] = []
    for label, res in zip(labels, shuffled):
        entry = dict(res)
        entry["blind_id"] = label
        candidates.append(entry)

    return {
        "run_id": run_id,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "title": title,
        "prompt": prompt,
        "artifact_type": artifact_type,
        "candidates": candidates,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Nestra Arena — run blind side-by-side human evaluations across SOLO, CHALLENGE, and BLIND."
    )
    src = parser.add_mutually_exclusive_group(required=False)
    src.add_argument("--task", help="Golden Suite task name/path (use --list-tasks to see all).")
    src.add_argument("--prompt", help="Raw ad-hoc prompt to test 'na surowo'.")
    src.add_argument("--prompt-file", help="Path to a UTF-8 prompt file.")
    src.add_argument("--render-only", help="Re-render arena.html from an existing run directory.")

    parser.add_argument("--list-tasks", action="store_true", help="List available Golden Suite tasks and exit.")
    parser.add_argument("--title", default="", help="Optional display title for raw prompts.")
    parser.add_argument(
        "--artifact",
        choices=SUPPORTED_ARTIFACTS,
        default="markdown",
        help="Artifact type for raw prompts (default: markdown; overridden by --task).",
    )
    parser.add_argument(
        "--lanes",
        default="neon,astra,challenge,blind",
        help="Comma-separated lanes to run (choices: neon,astra,challenge,blind).",
    )
    parser.add_argument(
        "--challenge-lead",
        choices=("astra", "neon"),
        default="astra",
        help="Author/synthesis lead for challenge & blind lanes (default: astra).",
    )
    parser.add_argument(
        "--no-visual-challenge",
        action="store_true",
        help="Disable PNG screenshot rendering during visual CHALLENGE reviews.",
    )
    parser.add_argument(
        "--sequential",
        action="store_true",
        help="Run lanes one-by-one instead of in parallel.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=300,
        help="Per-model-call timeout in seconds (default: 300).",
    )
    parser.add_argument(
        "--neon-model",
        default="",
        help="Optional override for Neon model ID (default: run_neon.py default).",
    )
    parser.add_argument(
        "--astra-model",
        default="",
        help="Optional override for Astra model ID (default: run_astra.py default).",
    )
    parser.add_argument(
        "--astra-effort",
        default="",
        help="Optional override for Astra reasoning effort (low|medium|high|xhigh).",
    )
    parser.add_argument(
        "--out-dir",
        default="",
        help="Optional custom output directory (default: benchmarks/runs/<timestamp>-<slug>).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.list_tasks:
        tasks = list_available_tasks()
        if not tasks:
            print("No tasks found in benchmarks/tasks/.")
            return 0
        print("Available Golden Suite tasks:")
        for name in tasks:
            spec = load_task_spec(name)
            print(f"  - {name:<20} [{spec.get('artifact_type', '?'):<8}] {spec.get('title', '')}")
        return 0

    if args.render_only:
        run_dir = Path(args.render_only).expanduser().resolve()
        manifest_path = run_dir / "run.json"
        if not manifest_path.is_file():
            print(f"[Arena] ERROR: run.json not found in {run_dir}", file=sys.stderr)
            return 2
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        out_html = run_dir / "arena.html"
        out_html.write_text(arena_render.render_arena_html(manifest), encoding="utf-8")
        print(f"[Arena] Re-rendered {out_html}")
        return 0

    starter_dir: Path | None = None
    hidden_tests_path: Path | None = None
    code_target: str | None = None

    if args.task:
        spec = load_task_spec(args.task)
        title = spec.get("title", args.task)
        prompt = spec["prompt"]
        artifact_type = spec.get("artifact_type", "markdown")
        code_target = spec.get("code_target")
        if spec.get("starter_dir_abs"):
            starter_dir = Path(spec["starter_dir_abs"])
        if spec.get("hidden_tests_abs"):
            hidden_tests_path = Path(spec["hidden_tests_abs"])
        slug = slugify(spec.get("id", args.task))
    elif args.prompt or args.prompt_file:
        prompt = args.prompt.strip() if args.prompt else Path(args.prompt_file).expanduser().read_text(encoding="utf-8").strip()
        if not prompt:
            print("[Arena] ERROR: prompt must not be empty", file=sys.stderr)
            return 2
        artifact_type = args.artifact
        title = args.title.strip() or (prompt.splitlines()[0][:64])
        slug = slugify(title)
    else:
        print("[Arena] ERROR: provide --task, --prompt, --prompt-file, --render-only, or --list-tasks", file=sys.stderr)
        return 2

    lanes = [lane.strip().lower() for lane in args.lanes.split(",") if lane.strip()]
    invalid = [lane for lane in lanes if lane not in SUPPORTED_LANES]
    if not lanes or invalid:
        print(f"[Arena] ERROR: invalid lanes {invalid}; supported: {', '.join(SUPPORTED_LANES)}", file=sys.stderr)
        return 2

    if args.neon_model:
        os.environ["NESTRA_NEON_MODEL"] = args.neon_model
    if args.astra_model:
        os.environ["NESTRA_ASTRA_MODEL"] = args.astra_model
    if args.astra_effort:
        os.environ["NESTRA_ASTRA_EFFORT"] = args.astra_effort

    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_id = f"{ts}-{slug}"
    run_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else (RUNS_DIR / run_id)
    run_dir.mkdir(parents=True, exist_ok=True)

    print(f"[Arena] Run ID: {run_id}")
    print(f"[Arena] Task: {title} (artifact={artifact_type}, lanes={len(lanes)})")
    print("[Arena] Progress is anonymized to preserve blind evaluation...")

    results: list[dict[str, Any]] = []
    completed = 0

    def run_one(lane_name: str) -> dict[str, Any]:
        return execute_lane(
            lane=lane_name,
            task_prompt=prompt,
            artifact_type=artifact_type,
            lane_dir=run_dir / "lanes" / lane_name,
            starter_dir=starter_dir,
            code_target=code_target,
            hidden_tests_path=hidden_tests_path,
            challenge_lead=args.challenge_lead,
            visual_challenge=not args.no_visual_challenge,
            timeout_seconds=args.timeout_seconds,
        )

    if args.sequential or len(lanes) == 1:
        for lane_name in lanes:
            res = run_one(lane_name)
            results.append(res)
            completed += 1
            print(f"[Arena] Completed {completed}/{len(lanes)} lanes")
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(lanes)) as pool:
            futures = [pool.submit(run_one, lane_name) for lane_name in lanes]
            for fut in concurrent.futures.as_completed(futures):
                results.append(fut.result())
                completed += 1
                print(f"[Arena] Completed {completed}/{len(lanes)} lanes")

    manifest = build_run_manifest(run_id, title, prompt, artifact_type, results)
    manifest_path = run_dir / "run.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    arena_html = run_dir / "arena.html"
    arena_html.write_text(arena_render.render_arena_html(manifest), encoding="utf-8")

    ok_count = sum(1 for c in manifest["candidates"] if c["status"] == "ok")
    quota_count = sum(1 for c in manifest["candidates"] if c["status"] == "unavailable_quota")
    print(f"[Arena] Ready: {ok_count}/{len(lanes)} candidates succeeded" + (f" ({quota_count} hit provider quota)" if quota_count else ""))
    print(f"[Arena] Open blind Arena: {arena_html}")
    return 0 if ok_count > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
