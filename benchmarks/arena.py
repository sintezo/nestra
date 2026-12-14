#!/usr/bin/env python3
"""Nestra Arena — blind human evaluation & raw benchmark harness for Neon, Astra, CHALLENGE, BLIND, and NEGOTIATE."""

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
import visual_harness as arena_harness  # noqa: E402


QUOTA_PATTERNS = (
    "usage limit",
    "quota exceeded",
    "rate limit",
    "insufficient_quota",
    "resource_exhausted",
    "http 429",
    "status 429",
)

SUPPORTED_LANES = ("neon", "astra", "challenge", "blind", "negotiate", "diverge", "craft")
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


_NEGOTIATE_HEADING_MD_RE = re.compile(
    r"^\s*#{1,6}\s*(?:\d+[\.\)]\s*)?(?:\*\*|__)?\s*"
    r"(ADOPT|DEFEND|VETO|COUNTER[\s\-_]?OFFER)"
    r"(?:\s*\([^)]*\))?\s*(?:\*\*|__)?\s*:?\s*$",
    re.IGNORECASE,
)

_NEGOTIATE_HEADING_COLON_RE = re.compile(
    r"^\s*(?:\d+[\.\)]\s*)?(?:\*\*|__)?\s*"
    r"(ADOPT|DEFEND|VETO|COUNTER[\s\-_]?OFFER)"
    r"(?:\s*\([^)]*\))?\s*(?:\*\*|__)?\s*:(.*)$",
    re.IGNORECASE,
)

_NEGOTIATE_HEADING_STANDALONE_RE = re.compile(
    r"^\s*(?:\d+[\.\)]\s*)?(?:\*\*|__)?\s*"
    r"(ADOPT|DEFEND|VETO|COUNTER[\s\-_]?OFFER)"
    r"(?:\s*\([^)]*\))?\s*(?:\*\*|__)?\s*$",
    re.IGNORECASE,
)

_SIGN_OFF_STRICT_LINE_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*|__)?\s*SIGN[_\-\s]?OFF\s*(?:\*\*|__)?\s*:\s*"
    r"(?:\*\*|__)?\s*(APPROVE|VETO)\s*(?:\*\*|__)?\s*$",
    re.IGNORECASE,
)

_SIGN_OFF_VETO_LINE_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*|__)?\s*SIGN[_\-\s]?OFF\s*(?:\*\*|__)?\s*:\s*"
    r"(?:\*\*|__)?\s*VETO\b",
    re.IGNORECASE,
)

REQUIRED_NEGOTIATE_SECTIONS = ("adopt", "defend", "veto", "counter_offer")


def parse_negotiation_sections(text: str) -> dict[str, str]:
    """Extract unambiguous ADOPT / DEFEND / VETO / COUNTER-OFFER headings from a Round 1 cross-offer."""
    sections: dict[str, list[str]] = {k: [] for k in REQUIRED_NEGOTIATE_SECTIONS}
    current_key: str | None = None
    in_fence = False
    for line in (text or "").splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            if current_key is not None:
                sections[current_key].append(line)
            continue

        if not in_fence:
            match = (
                _NEGOTIATE_HEADING_MD_RE.match(line)
                or _NEGOTIATE_HEADING_COLON_RE.match(line)
                or _NEGOTIATE_HEADING_STANDALONE_RE.match(line)
            )
            if match:
                raw_key = re.sub(r"[\s\-]+", "_", match.group(1).strip().lower())
                if raw_key == "counteroffer":
                    raw_key = "counter_offer"
                current_key = raw_key
                inline = (match.group(2) if match.lastindex and match.lastindex >= 2 else "").strip()
                if inline:
                    sections[current_key].append(inline)
                continue

        if current_key is not None:
            sections[current_key].append(line)

    return {k: "\n".join(v).strip() for k, v in sections.items()}


def missing_negotiation_sections(sections: dict[str, str]) -> list[str]:
    """Return required Round 1 section keys that are absent or empty."""
    return [k for k in REQUIRED_NEGOTIATE_SECTIONS if not sections.get(k, "").strip()]


def parse_sign_off(text: str) -> tuple[str, str]:
    """Parse a Round 2 SIGN_OFF verdict fail-closed on the first non-empty line.

    Requires an exact full-line `SIGN_OFF: APPROVE` or `SIGN_OFF: VETO` header on the
    first non-empty line. Malformed headers, trailing qualifiers (e.g. `APPROVE only if...`),
    ambiguous tokens (`APPROVE|VETO`), fenced examples, or conflicting VETO lines all fail
    closed to `VETO`.
    """
    lines = (text or "").splitlines()
    first_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip():
            first_idx = idx
            break

    if first_idx is None:
        return "VETO", "Empty SIGN_OFF response (fail-closed VETO)."

    first_line = lines[first_idx]
    match = _SIGN_OFF_STRICT_LINE_RE.match(first_line)
    if not match:
        snippet = (text or "").strip()[:400]
        return (
            "VETO",
            f"Invalid or non-strict SIGN_OFF header on first non-empty line (fail-closed VETO): {first_line.strip()!r}. Raw: {snippet}",
        )

    verdict = match.group(1).upper()
    remaining_lines = lines[first_idx + 1 :]
    rationale = "\n".join(remaining_lines).strip()

    # Fail closed if a subsequent non-fenced line issues a conflicting SIGN_OFF: VETO
    if verdict == "APPROVE":
        in_fence = False
        for line in remaining_lines:
            if line.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if not in_fence and _SIGN_OFF_VETO_LINE_RE.match(line):
                return (
                    "VETO",
                    f"Conflicting SIGN_OFF: VETO found after APPROVE (fail-closed VETO). {rationale}".strip(),
                )

    return verdict, rationale or f"SIGN_OFF: {verdict}"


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
    lens: str = "general",
    creative_axis: str = "none",
    intent_file: Path | None = None,
    raw_prompt_file: Path | None = None,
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
                "--lens",
                lens,
                "--creative-axis",
                creative_axis,
                "--mode",
                exec_mode,
                "--task-file",
                str(brief_path),
            ]
            if timeout_seconds > 0:
                cmd.extend(["--timeout-seconds", str(timeout_seconds)])
            if intent_file is not None:
                cmd.extend(["--intent-file", str(intent_file)])
                if raw_prompt_file is not None:
                    cmd.extend(["--raw-prompt-file", str(raw_prompt_file)])
            start_m, end_m = "=== NEON RESPONSE ===", "=== END NEON RESPONSE ==="
        elif model_role == "astra":
            cmd = [
                sys.executable,
                str(RUN_ASTRA),
                "--workspace",
                str(workspace),
                "--nestra-mode",
                nestra_mode,
                "--lens",
                lens,
                "--creative-axis",
                creative_axis,
                "--mode",
                exec_mode,
                "--task-file",
                str(brief_path),
            ]
            if timeout_seconds > 0:
                cmd.extend(["--timeout-seconds", str(timeout_seconds)])
            if intent_file is not None:
                cmd.extend(["--intent-file", str(intent_file)])
                if raw_prompt_file is not None:
                    cmd.extend(["--raw-prompt-file", str(raw_prompt_file)])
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
    visual_profile: str = "logo",
    intent_file: Path | None = None,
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
    extra_meta: dict[str, Any] = {}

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
            raw_prompt_copy: Path | None = None
            try:
                if intent_file is not None:
                    with tempfile.NamedTemporaryFile(
                        "w", encoding="utf-8", prefix="nestra-raw-prompt-", suffix=".txt", delete=False
                    ) as tf_prompt:
                        tf_prompt.write(task_prompt)
                        raw_prompt_copy = Path(tf_prompt.name)
                rev_res = call_model(
                    reviewer,
                    review_prompt,
                    ws,
                    "CHALLENGE",
                    exec_mode="read-only",
                    timeout_seconds=timeout_seconds,
                    images=preview_images if reviewer == "astra" else None,
                    intent_file=intent_file,
                    raw_prompt_file=raw_prompt_copy,
                )
            finally:
                if raw_prompt_copy is not None:
                    try:
                        raw_prompt_copy.unlink()
                    except OSError:
                        pass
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

    elif lane == "negotiate":
        # Symmetric Peer-to-Peer NEGOTIATE (Zero Supervisor, Mutual Veto & Sign-Off, Hard Stop-Rule: Max 2 Rounds)
        ws_neon = prepare_workspace(lane_dir / "ws_neon", starter_dir)
        ws_astra = prepare_workspace(lane_dir / "ws_astra", starter_dir)

        # Round 0 — Blind Opening Positions (Parallel, Zero Anchoring)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_neon_r0 = pool.submit(call_model, "neon", base_prompt, ws_neon, "NEGOTIATE", exec_mode, timeout_seconds)
            f_astra_r0 = pool.submit(call_model, "astra", base_prompt, ws_astra, "NEGOTIATE", exec_mode, timeout_seconds)
            r0_neon = f_neon_r0.result()
            r0_astra = f_astra_r0.result()

        trace.append({"step": "negotiate_r0_open", "model": "neon", "duration_seconds": r0_neon["duration_seconds"], "status": r0_neon["status"]})
        trace.append({"step": "negotiate_r0_open", "model": "astra", "duration_seconds": r0_astra["duration_seconds"], "status": r0_astra["status"]})

        if r0_neon["status"] != "ok" or r0_astra["status"] != "ok":
            bad = [r for r in (r0_neon, r0_astra) if r["status"] != "ok"]
            status = "unavailable_quota" if any(r["status"] == "unavailable_quota" for r in bad) else "error"
            error = "; ".join(f"round0 {r['model']}: {r['error']}" for r in bad)
        else:
            art_neon_r0 = (
                read_code_deliverable(ws_neon, code_target, r0_neon["response"], starter_dir)
                if artifact_type == "code"
                else extract_artifact(r0_neon["response"], artifact_type)[0]
            )
            art_astra_r0 = (
                read_code_deliverable(ws_astra, code_target, r0_astra["response"], starter_dir)
                if artifact_type == "code"
                else extract_artifact(r0_astra["response"], artifact_type)[0]
            )

            # Round 1 — Symmetric Cross-Offer (Parallel, Zero Boss)
            def build_r1_prompt(own_art: str, partner_art: str) -> str:
                return (
                    "ROUND 1 — SYMMETRIC PEER-TO-PEER CROSS-OFFER (NEGOTIATE MODE, ZERO SUPERVISOR).\n"
                    "Neither model is boss; both hold equal veto and mutual SIGN_OFF power.\n"
                    "Do NOT execute shell commands or create files. Inspect your own Round 0 proposal alongside "
                    "your partner's Round 0 proposal and output EXACTLY these 4 strict sections:\n\n"
                    "ADOPT:\n"
                    "- List at least 2 concrete elements from the partner's Round 0 proposal that are objectively "
                    "stronger than yours, and explain WHY (anti-ego).\n\n"
                    "DEFEND:\n"
                    "- List at most 2 evidence-backed non-negotiables from your own Round 0 proposal "
                    "(MUST cite concrete risk/failure mode, not personal preference — anti-sycophancy).\n\n"
                    "VETO:\n"
                    "- List specific flaws, blind spots, or risks in the partner's Round 0 proposal.\n\n"
                    "COUNTER-OFFER:\n"
                    "- Present a unified counter-offer integrating both sides' strongest points + an optional "
                    "'Third Door' breaking a hidden assumption silently shared by both Round 0 proposals.\n\n"
                    f"ORIGINAL REQUIREMENTS:\n{task_prompt.strip()}\n\n"
                    f"YOUR ROUND 0 PROPOSAL:\n```\n{own_art}\n```\n\n"
                    f"PARTNER'S ROUND 0 PROPOSAL:\n```\n{partner_art}\n```\n"
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f_neon_r1 = pool.submit(
                    call_model, "neon", build_r1_prompt(art_neon_r0, art_astra_r0), ws_neon, "NEGOTIATE", "read-only", timeout_seconds
                )
                f_astra_r1 = pool.submit(
                    call_model, "astra", build_r1_prompt(art_astra_r0, art_neon_r0), ws_astra, "NEGOTIATE", "read-only", timeout_seconds
                )
                r1_neon = f_neon_r1.result()
                r1_astra = f_astra_r1.result()

            trace.append({"step": "negotiate_r1_cross_offer", "model": "neon", "duration_seconds": r1_neon["duration_seconds"], "status": r1_neon["status"]})
            trace.append({"step": "negotiate_r1_cross_offer", "model": "astra", "duration_seconds": r1_astra["duration_seconds"], "status": r1_astra["status"]})

            if r1_neon["status"] != "ok" or r1_astra["status"] != "ok":
                bad = [r for r in (r1_neon, r1_astra) if r["status"] != "ok"]
                status = "unavailable_quota" if any(r["status"] == "unavailable_quota" for r in bad) else "error"
                error = "; ".join(f"round1 {r['model']}: {r['error']}" for r in bad)
            else:
                sec_neon = parse_negotiation_sections(r1_neon["response"])
                sec_astra = parse_negotiation_sections(r1_astra["response"])
                missing_neon = missing_negotiation_sections(sec_neon)
                missing_astra = missing_negotiation_sections(sec_astra)

                if missing_neon or missing_astra:
                    missing_parts: list[str] = []
                    if missing_astra:
                        missing_parts.append(f"astra missing {', '.join(missing_astra)}")
                    if missing_neon:
                        missing_parts.append(f"neon missing {', '.join(missing_neon)}")
                    status = "error"
                    error = "round1 protocol violation (fail-closed): " + "; ".join(missing_parts)
                    critique_text = (
                        "NEGOTIATE VERDICT: PROTOCOL_ERROR (Round 1 missing mandatory sections — fail-closed)\n"
                        f"Details: {'; '.join(missing_parts)}"
                    )
                else:
                    # Round 2A — Unified Deliverable honoring both peers' ADOPT + DEFEND + VETO (Zero Silent Deletions)
                    drafter = challenge_lead
                    unified_prompt = (
                        "ROUND 2 — UNIFIED NEGOTIATED DELIVERABLE (ANTI-CAPTURE CONTRACT).\n"
                        "You are drafting the single unified deliverable from BOTH peers' Round 1 Cross-Offers.\n"
                        "CRITICAL ANTI-CAPTURE RULES:\n"
                        "1. You are NOT the supervisor — BOTH peers will independently audit your deliverable immediately "
                        "and hold mutual `SIGN_OFF: VETO` power if you silently drop partner ideas or capture the output.\n"
                        "2. Honor BOTH peers' `DEFEND` non-negotiables and BOTH peers' `ADOPT` concessions.\n"
                        "3. Address every valid `VETO` flaw. Zero silent deletions — if two items genuinely conflict, "
                        "resolve them via a concrete 'Third Door' or document the trade-off explicitly.\n\n"
                        f"ORIGINAL REQUIREMENTS:\n{task_prompt.strip()}\n\n"
                        f"PEER A (ASTRA) ROUND 1 CROSS-OFFER:\n{r1_astra['response']}\n\n"
                        f"PEER B (NEON) ROUND 1 CROSS-OFFER:\n{r1_neon['response']}\n\n"
                        f"{fmt}"
                    )
                    r2_draft = call_model(drafter, unified_prompt, ws, "NEGOTIATE", exec_mode=exec_mode, timeout_seconds=timeout_seconds)
                    trace.append({"step": "negotiate_r2_unified_draft", "model": drafter, "duration_seconds": r2_draft["duration_seconds"], "status": r2_draft["status"]})

                    if r2_draft["status"] != "ok":
                        status, error = r2_draft["status"], f"round2 unified draft ({drafter}) failed: {r2_draft['error']}"
                    else:
                        unified_artifact = (
                            read_code_deliverable(ws, code_target, r2_draft["response"], starter_dir)
                            if artifact_type == "code"
                            else extract_artifact(r2_draft["response"], artifact_type)[0]
                        )

                        # Round 2B — Parallel Mutual SIGN_OFF Gate (Hard Stop-Rule: Max 2 Rounds)
                        def build_sign_off_prompt(own_r1: str, partner_r1: str) -> str:
                            return (
                                "ROUND 2 — MUTUAL SIGN-OFF GATE (HARD STOP-RULE: FINAL CHECK).\n"
                                "Do NOT execute shell commands or create files. Independently audit the Unified Deliverable below "
                                "against BOTH Round 1 Cross-Offers:\n"
                                "- Were YOUR `DEFEND` non-negotiables honored?\n"
                                "- Were BOTH peers' `ADOPT` concessions preserved without Synthesizer Capture (last-writer bias)?\n"
                                "- Were concrete `VETO` flaws resolved?\n\n"
                                "Your FIRST non-empty line MUST be strictly and ONLY either:\n"
                                "SIGN_OFF: APPROVE\n"
                                "or:\n"
                                "SIGN_OFF: VETO\n\n"
                                "- If APPROVE: briefly state (2 sentences) why the unified deliverable is sound and honors both sides.\n"
                                "- If VETO: list ONLY the 1–2 concrete unresolved trade-offs with a crisp 2-sentence case "
                                "for human tie-break (Hard Stop-Rule: debate ends after Round 2).\n\n"
                                f"ORIGINAL REQUIREMENTS:\n{task_prompt.strip()}\n\n"
                                f"YOUR ROUND 1 CROSS-OFFER:\n{own_r1}\n\n"
                                f"PARTNER'S ROUND 1 CROSS-OFFER:\n{partner_r1}\n\n"
                                f"UNIFIED ROUND 2 DELIVERABLE:\n```\n{unified_artifact}\n```\n"
                            )

                        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                            f_neon_so = pool.submit(
                                call_model, "neon", build_sign_off_prompt(r1_neon["response"], r1_astra["response"]), ws_neon, "NEGOTIATE", "read-only", timeout_seconds
                            )
                            f_astra_so = pool.submit(
                                call_model, "astra", build_sign_off_prompt(r1_astra["response"], r1_neon["response"]), ws_astra, "NEGOTIATE", "read-only", timeout_seconds
                            )
                            so_neon = f_neon_so.result()
                            so_astra = f_astra_so.result()

                        if so_neon["status"] != "ok" or so_astra["status"] != "ok":
                            bad = [r for r in (so_neon, so_astra) if r["status"] != "ok"]
                            status = "unavailable_quota" if any(r["status"] == "unavailable_quota" for r in bad) else "error"
                            error = "; ".join(f"round2 sign_off {r['model']}: {r['error']}" for r in bad)
                            trace.append({"step": "negotiate_r2_sign_off", "model": "neon", "duration_seconds": so_neon["duration_seconds"], "status": so_neon["status"]})
                            trace.append({"step": "negotiate_r2_sign_off", "model": "astra", "duration_seconds": so_astra["duration_seconds"], "status": so_astra["status"]})
                        else:
                            verdict_neon, notes_neon = parse_sign_off(so_neon["response"])
                            verdict_astra, notes_astra = parse_sign_off(so_astra["response"])
                            trace.append({
                                "step": "negotiate_r2_sign_off",
                                "model": "neon",
                                "duration_seconds": so_neon["duration_seconds"],
                                "status": so_neon["status"],
                                "verdict": verdict_neon,
                            })
                            trace.append({
                                "step": "negotiate_r2_sign_off",
                                "model": "astra",
                                "duration_seconds": so_astra["duration_seconds"],
                                "status": so_astra["status"],
                                "verdict": verdict_astra,
                            })

                            both_approved = verdict_neon == "APPROVE" and verdict_astra == "APPROVE"
                            sign_off_state = "APPROVED" if both_approved else "ESCALATED"
                            # When split, preserve BOTH peers' balanced two-sided cases for human tie-break
                            unresolved: list[dict[str, str]] = []
                            if not both_approved:
                                unresolved = [
                                    {
                                        "peer": "astra",
                                        "verdict": verdict_astra,
                                        "case": notes_astra,
                                        "defended_non_negotiables": sec_astra["defend"],
                                    },
                                    {
                                        "peer": "neon",
                                        "verdict": verdict_neon,
                                        "case": notes_neon,
                                        "defended_non_negotiables": sec_neon["defend"],
                                    },
                                ]

                            extra_meta = {
                                "negotiate_sign_off": sign_off_state,
                                "sign_off_verdicts": {"astra": verdict_astra, "neon": verdict_neon},
                                "unresolved_tradeoffs": unresolved,
                            }

                            header_line = (
                                "NEGOTIATE VERDICT: APPROVED (2/2 Mutual SIGN_OFF — Zero Supervisor)"
                                if both_approved
                                else "NEGOTIATE VERDICT: ESCALATED (SPLIT SIGN_OFF — Hard Stop-Rule triggered after Round 2)"
                            )
                            trace_parts = [
                                header_line,
                                "",
                                "=== ROUND 1: WHAT ASTRA ADOPTED FROM NEON ===",
                                sec_astra["adopt"],
                                "",
                                "=== ROUND 1: WHAT ASTRA DEFENDED (NON-NEGOTIABLES) ===",
                                sec_astra["defend"],
                                "",
                                "=== ROUND 1: ASTRA VETOES ON NEON ===",
                                sec_astra["veto"],
                                "",
                                "=== ROUND 1: WHAT NEON ADOPTED FROM ASTRA ===",
                                sec_neon["adopt"],
                                "",
                                "=== ROUND 1: WHAT NEON DEFENDED (NON-NEGOTIABLES) ===",
                                sec_neon["defend"],
                                "",
                                "=== ROUND 1: NEON VETOES ON ASTRA ===",
                                sec_neon["veto"],
                                "",
                                "=== ROUND 2: MUTUAL SIGN-OFF GATE ===",
                                f"Astra: SIGN_OFF: {verdict_astra}\n{notes_astra}",
                                "",
                                f"Neon: SIGN_OFF: {verdict_neon}\n{notes_neon}",
                            ]
                            if unresolved:
                                trace_parts.extend([
                                    "",
                                    "=== UNRESOLVED TRADE-OFFS FOR HUMAN TIE-BREAK (BOTH SIDES) ===",
                                    *(
                                        f"- {item['peer'].title()} ({item['verdict']}): {item['case']}\n"
                                        f"  Non-negotiables defended: {item['defended_non_negotiables']}"
                                        for item in unresolved
                                    ),
                                ])
                            critique_text = "\n".join(trace_parts)

                            # Keep the blind artifact 100% free of model/lane metadata (revealed only after vote)
                            final_raw = r2_draft["response"]
                            status, error = "ok", ""
    elif lane == "diverge":
        ws_neon = prepare_workspace(lane_dir / "ws_neon", starter_dir)
        ws_astra = prepare_workspace(lane_dir / "ws_astra", starter_dir)

        if artifact_type == "svg":
            axis_neon, axis_astra = "swiss-editorial", "organic-kinetic"
            ban_neon = (
                "ANTI-CLICHÉ DIRECTIVE: Reject obvious first-association clip-art (symmetrical generic triangles, "
                "floating dot-on-chevron clichés, generic tech hexagons). Push Swiss/optical negative-space "
                "cleverness, bold unmistakable silhouette, and an unexpected, museum-grade color story."
            )
            ban_astra = (
                "ANTI-CLICHÉ DIRECTIVE: Reject stiff rigid symmetry and generic startup chevrons. Push "
                "sculptural asymmetric motion, refined curves or interlocking tension, bold craft, and a "
                "distinctive color palette that stands apart immediately."
            )
        elif artifact_type == "html":
            axis_neon, axis_astra = "swiss-editorial", "tactile-instrument"
            ban_neon = (
                "ANTI-CLICHÉ DIRECTIVE: BANNED — generic dark-slate (#0f172a) + cyan/emerald SaaS dashboard cards! "
                "Design a Light-First Swiss Editorial / Architectural Studio interface (warm paper canvas, "
                "razor-sharp 1px hairlines, bold editorial typography, disciplined vermilion/cobalt accent) "
                "with a working dark-mode toggle."
            )
            ban_astra = (
                "ANTI-CLICHÉ DIRECTIVE: BANNED — generic Tailwind SaaS dark-blue card grids! "
                "Design a Dieter Rams / Teenage Engineering / precision hardware instrument interface with "
                "tactile controls, calibrated visual meters, crisp monospace telemetry, and unmistakable physical craft."
            )
        else:
            axis_neon, axis_astra = "swiss-editorial", "tactile-instrument"
            ban_neon = "ANTI-CLICHÉ DIRECTIVE: Explore a bold, contrarian, first-principles minimalist direction."
            ban_astra = "ANTI-CLICHÉ DIRECTIVE: Explore an unconventional, high-craft operational/industrial direction."

        prompt_neon = f"{task_prompt.strip()}\n\n{ban_neon}\n\n{fmt}"
        prompt_astra = f"{task_prompt.strip()}\n\n{ban_astra}\n\n{fmt}"

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_neon = pool.submit(
                call_model, "neon", prompt_neon, ws_neon, "DIVERGE", exec_mode, timeout_seconds, None, "general", axis_neon
            )
            f_astra = pool.submit(
                call_model, "astra", prompt_astra, ws_astra, "DIVERGE", exec_mode, timeout_seconds, None, "general", axis_astra
            )
            res_neon = f_neon.result()
            res_astra = f_astra.result()

        trace.append({"step": f"diverge_neon({axis_neon})", "model": "neon", "duration_seconds": res_neon["duration_seconds"], "status": res_neon["status"]})
        trace.append({"step": f"diverge_astra({axis_astra})", "model": "astra", "duration_seconds": res_astra["duration_seconds"], "status": res_astra["status"]})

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

            visual_notes = ""
            rendered_count = 0
            if visual_challenge and artifact_type in ("svg", "html"):
                f1 = ws / f"concept_1.{artifact_type}"
                f2 = ws / f"concept_2.{artifact_type}"
                f1.write_text(art_neon, encoding="utf-8")
                f2.write_text(art_astra, encoding="utf-8")
                p1 = ws / "concept_1.png"
                p2 = ws / "concept_2.png"
                r1 = (
                    arena_screenshot.render_svg_to_png(f1, p1)
                    if artifact_type == "svg"
                    else arena_screenshot.render_html_to_png(f1, p1)
                )
                r2 = (
                    arena_screenshot.render_svg_to_png(f2, p2)
                    if artifact_type == "svg"
                    else arena_screenshot.render_html_to_png(f2, p2)
                )
                paths_info = []
                if r1 and r1.is_file():
                    rendered_count += 1
                    paths_info.append(f"- Concept 1 rendered PNG: `{r1}`")
                if r2 and r2.is_file():
                    rendered_count += 1
                    paths_info.append(f"- Concept 2 rendered PNG: `{r2}`")
                if paths_info:
                    visual_notes = (
                        "\nRendered screenshots of BOTH concepts are saved on disk:\n"
                        + "\n".join(paths_info)
                        + "\nInspect BOTH PNGs visually with your file-reading tool before deciding! "
                        "Do NOT execute shell commands.\n"
                    )

            dir_fmt = (
                fmt.replace("Do NOT call tools or create files. ", "After inspecting the rendered PNGs, do NOT create files or run shell commands. ")
                if visual_notes
                else fmt
            )
            art_dir_prompt = (
                "You are the Art Director & Principal Craft Lead for a Nestra DIVERGE run.\n"
                "Two models created two STRICTLY ORTHOGONAL concepts to break AI mode collapse.\n"
                "CRITICAL NON-AVERAGING RULE: DO NOT blend or average Concept 1 and Concept 2 into a safe compromise!\n"
                "1. Judge both concepts (and their rendered PNGs if provided) on Originality, Anti-Cliché Courage, Memorability, and Craft.\n"
                "2. COMMIT decisively to the single bolder, more iconic direction.\n"
                "3. Elevate that winning concept to studio-grade perfection — fix every proportion, spacing, contrast, legibility, or edge-case defect you spot.\n"
                f"{visual_notes}\n"
                f"ORIGINAL REQUIREMENTS:\n{task_prompt.strip()}\n\n"
                f"CONCEPT 1 ({axis_neon}):\n```\n{art_neon}\n```\n\n"
                f"CONCEPT 2 ({axis_astra}):\n```\n{art_astra}\n```\n\n"
                f"{dir_fmt}"
            )
            # Use Neon as Art Director when visual PNGs exist (reads PNGs natively + fast)
            director = "neon"
            dir_res = call_model(director, art_dir_prompt, ws, "DIVERGE", exec_mode=exec_mode, timeout_seconds=timeout_seconds)
            trace.append(
                {
                    "step": "art_direction_commit",
                    "model": director,
                    "duration_seconds": dir_res["duration_seconds"],
                    "status": dir_res["status"],
                    "visual_screenshot": rendered_count == 2,
                }
            )
            critique_text = (
                f"Orthogonal DIVERGE axes: Concept 1 ({axis_neon}, {len(art_neon)} chars) vs "
                f"Concept 2 ({axis_astra}, {len(art_astra)} chars). "
                f"Art Director ({director}) inspected {rendered_count} rendered PNG(s) and committed to the stronger direction without averaging."
            )
            status, error, final_raw = dir_res["status"], dir_res["error"], dir_res["response"]

    elif lane == "craft":
        # RHPI Mode: 01 RESEARCH -> 02 HARNESS -> 03 PLAN -> 04 IMPLEMENT (iterative loop + held-out test)
        author = challenge_lead  # default: astra
        critic = "neon" if author == "astra" else "astra"
        target_score = 88
        max_rounds = 2  # initial draft + up to 1-2 targeted refinement rounds (3 attempts max)

        # 01 RESEARCH (opposite model distills real-world mastery & anti-cliché brief)
        research_prompt = (
            "STEP 01 — RHPI RESEARCH (do NOT generate the final artifact yet; do NOT run shell commands).\n"
            "Before anyone creates a single pixel or line of code, synthesize how the world's top design studios "
            "and canonical masters solve this exact class of brief.\n"
            "Deliver a concise, high-signal Research Brief (max 250 words) with:\n"
            "1. 3–4 concrete real-world design/engineering principles (e.g., figure-ground dual meaning, optical grid ratios, stroke-to-gap thresholds for 16px, color luminance pairing).\n"
            "2. Top 4 clichés / amateur traps to explicitly AVOID.\n"
            "3. 2 sharp conceptual angles that create instant 'aha!' memorability.\n\n"
            f"BRIEF:\n{task_prompt.strip()}\n"
        )
        res_research = call_model(critic, research_prompt, ws, "CHALLENGE", exec_mode="read-only", timeout_seconds=timeout_seconds)
        trace.append({"step": "01_research", "model": critic, "duration_seconds": res_research["duration_seconds"], "status": res_research["status"]})

        if res_research["status"] != "ok":
            status, error = res_research["status"], f"RHPI research ({critic}) failed: {res_research['error']}"
        else:
            research_brief = res_research["response"]
            (ws / "research.md").write_text(research_brief, encoding="utf-8")

            rhpi_log: list[str] = [
                f"=== 01 RESEARCH ({critic}) ===",
                research_brief,
            ]
            best_artifact = ""
            best_raw = ""
            best_rank = (-1, -1, -1)  # (hard_gates_pass, rubric_score, harness_score)
            last_critique = ""
            last_harness_txt = ""

            for attempt in range(1, max_rounds + 2):
                if attempt == 1:
                    harness_target_note = (
                        "- Deterministic 3D Illustration Harness: 0 hard failures (>= 18 layered vector shapes, >= 4 volumetric gradients, "
                        "rich 3D tonal depth >= 7/16 luminance bands & >= 0.12 stddev, clean 55%+ framing without clipped limbs)."
                        if visual_profile == "illustration"
                        else "- Deterministic Visual Harness: 0 hard failures (valid XML/viewBox, balanced fill 12–65%, optical centering, "
                        "WCAG contrast >= 3.0:1 on BOTH #ffffff and #0f172a, crisp 16px favicon legibility)."
                    )
                    build_prompt = (
                        "STEP 03/04 — RHPI PLAN & IMPLEMENT (Attempt 1).\n"
                        "Use the Research Brief below and aim ABOVE the ambitious quality bar:\n"
                        f"{harness_target_note}\n"
                        f"- Independent Harsh Critic Rubric (scored by the opposite model): >= {target_score}/100.\n"
                        "Aim for genuinely jaw-dropping studio-grade craft (not safe filler).\n\n"
                        f"ORIGINAL BRIEF:\n{task_prompt.strip()}\n\n"
                        f"RESEARCH BRIEF:\n{research_brief}\n\n"
                        f"{fmt}"
                    )
                else:
                    build_prompt = (
                        f"STEP 04 — RHPI IMPLEMENT REFINEMENT (Attempt {attempt}).\n"
                        "Your previous attempt was measured by the deterministic harness AND graded by an independent harsh critic.\n"
                        "Fix EVERY hard harness failure first, then execute the critic's highest-impact upgrades to push the score "
                        f"above {target_score}/100 without losing concept clarity.\n\n"
                        f"ORIGINAL BRIEF:\n{task_prompt.strip()}\n\n"
                        f"YOUR PREVIOUS ARTIFACT:\n```\n{best_artifact}\n```\n\n"
                        f"DETERMINISTIC HARNESS REPORT:\n{last_harness_txt}\n\n"
                        f"HARSH CRITIC RUBRIC & FIXES:\n{last_critique}\n\n"
                        f"{fmt}"
                    )

                res_build = call_model(author, build_prompt, ws, "CHALLENGE", exec_mode=exec_mode, timeout_seconds=timeout_seconds)
                trace.append({"step": f"04_implement_v{attempt}", "model": author, "duration_seconds": res_build["duration_seconds"], "status": res_build["status"]})
                if res_build["status"] != "ok":
                    if best_artifact:
                        break
                    status, error = res_build["status"], f"RHPI implement v{attempt} ({author}) failed: {res_build['error']}"
                    break

                cand_raw = res_build["response"]
                cand_art = (
                    read_code_deliverable(ws, code_target, cand_raw, starter_dir)
                    if artifact_type == "code"
                    else extract_artifact(cand_raw, artifact_type)[0]
                )

                # 02 HARNESS — Layer 1: Deterministic measurement (held-out withheld during loop!)
                harness_res: dict[str, Any] = {"score": 100, "passed_hard_gates": True, "failures": [], "warnings": [], "pixel_checked": False}
                if artifact_type == "svg":
                    harness_res = arena_harness.measure_svg(cand_art, run_held_out=False, profile=visual_profile)
                harness_txt = arena_harness.format_harness_report(harness_res) if artifact_type == "svg" else "Static check OK."

                # Render PNG for opposite-model harsh critic
                preview_images: list[Path] = []
                visual_note = ""
                if visual_challenge and artifact_type in ("svg", "html"):
                    cand_file = ws / f"attempt_{attempt}.{artifact_type}"
                    cand_file.write_text(cand_art, encoding="utf-8")
                    png_out = ws / f"attempt_{attempt}.png"
                    rendered = (
                        arena_screenshot.render_svg_to_png(cand_file, png_out)
                        if artifact_type == "svg"
                        else arena_screenshot.render_html_to_png(cand_file, png_out)
                    )
                    if rendered and rendered.is_file():
                        preview_images.append(rendered)
                        if critic == "neon":
                            visual_note = (
                                f"\nA rendered side-by-side Light/Dark PNG of Attempt {attempt} is saved at `{rendered}`. "
                                "Inspect it visually with your file-reading tool before scoring! Do NOT run shell commands.\n"
                            )
                        else:
                            visual_note = (
                                f"\nA rendered PNG of Attempt {attempt} is attached. Inspect it visually before scoring!\n"
                            )

                # 02 HARNESS — Layer 2: Independent Opposite-Model Harsh Critic Rubric
                rubric_lines = (
                    "- 3D Volumetric Depth, Key/Rim Lighting & Material Speculars: 0–30\n"
                    "- Anatomy, Joint Attachment, Perspective & Silhouette Appeal: 0–25\n"
                    "- Facial Expression, Character Personality & Storytelling Detail: 0–20\n"
                    "- Composition, Z-Layering & Grounded Contact Shadow: 0–15\n"
                    "- Vector Craft Cleanliness (no stray gaps/clipping/artifacts): 0–10\n\n"
                    if visual_profile == "illustration"
                    else "- Concept Cleverness & Multi-Layered Meaning: 0–25\n"
                    "- Silhouette Memorability & 16px Recognizability: 0–25\n"
                    "- Optical Balance, Proportions & Grid Discipline: 0–20\n"
                    "- Anti-Cliché Originality (vs Research Brief): 0–20\n"
                    "- Vector / Technical Craft Precision: 0–10\n\n"
                )
                critic_prompt = (
                    "STEP 02/04 — RHPI INDEPENDENT HARSH CRITIC (BLIND RUBRIC).\n"
                    "Do NOT execute shell commands or create files; only read the rendered PNG if provided.\n"
                    "Grade the candidate strictly against this 100-point rubric (be demanding — generic 'looks fine' work scores 60–72, only truly jaw-dropping studio work scores >= 88):\n"
                    f"{rubric_lines}"
                    "Output MUST include a line strictly formatted as: `TOTAL_SCORE: <integer>/100`\n"
                    "Followed by the top 3–5 concrete, surgical coordinate/lighting/anatomy fixes (`Claim -> Evidence -> Concrete Fix`).\n\n"
                    f"ORIGINAL BRIEF:\n{task_prompt.strip()}\n\n"
                    f"RESEARCH BRIEF:\n{research_brief}\n\n"
                    f"DETERMINISTIC HARNESS:\n{harness_txt}\n"
                    f"{visual_note}\n"
                    f"CANDIDATE ARTIFACT (Attempt {attempt}):\n```\n{cand_art}\n```\n"
                )
                res_critic = call_model(
                    critic,
                    critic_prompt,
                    ws,
                    "CHALLENGE",
                    exec_mode="read-only",
                    timeout_seconds=timeout_seconds,
                    images=preview_images if critic == "astra" else None,
                )
                trace.append(
                    {
                        "step": f"02_harness_critic_v{attempt}",
                        "model": critic,
                        "duration_seconds": res_critic["duration_seconds"],
                        "status": res_critic["status"],
                        "visual_screenshot": bool(preview_images),
                        "harness_score": harness_res["score"],
                    }
                )

                rubric_score = 0
                critic_out = res_critic["response"] if res_critic["status"] == "ok" else f"Critic error: {res_critic['error']}"
                m_score = re.search(r"TOTAL_SCORE\s*:\s*(\d{1,3})\s*/\s*100", critic_out, re.IGNORECASE)
                if m_score:
                    rubric_score = min(100, max(0, int(m_score.group(1))))

                rank = (1 if harness_res["passed_hard_gates"] else 0, rubric_score, harness_res["score"])
                if rank >= best_rank:
                    best_rank = rank
                    best_artifact = cand_art
                    best_raw = cand_raw

                rhpi_log.append(
                    f"\n=== ATTEMPT {attempt}: harness={harness_res['score']}/100 "
                    f"(gates={'PASS' if harness_res['passed_hard_gates'] else 'FAIL'}), "
                    f"critic={rubric_score}/100 ===\n{harness_txt}\n\n{critic_out}"
                )
                last_critique = critic_out
                last_harness_txt = harness_txt

                if harness_res["passed_hard_gates"] and rubric_score >= target_score:
                    rhpi_log.append(f"\n[RHPI] Target met on Attempt {attempt} ({rubric_score}/100 >= {target_score}/100) — stopping early.")
                    break

            if best_artifact:
                # Final HELD-OUT verification (never shown during iteration loop!)
                if artifact_type == "svg":
                    held_res = arena_harness.measure_svg(best_artifact, run_held_out=True, profile=visual_profile)
                    rhpi_log.append("\n=== HELD-OUT FINAL CHECK ===\n" + arena_harness.format_harness_report(held_res))
                status, error, final_raw = "ok", "", best_raw
                critique_text = "\n".join(rhpi_log)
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

    if status == "ok" and extra_meta:
        artifact_meta.update(extra_meta)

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
        description="Nestra Arena — run blind side-by-side human evaluations across SOLO, CHALLENGE, BLIND, and NEGOTIATE."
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
        help="Comma-separated lanes to run (choices: neon,astra,challenge,blind,negotiate,diverge,craft).",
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
        "--intent-file",
        default="",
        help="Optional v0.4 intent.json contract passed read-only (with raw prompt) into CHALLENGE reviews.",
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
    visual_profile = "logo"

    if args.task:
        spec = load_task_spec(args.task)
        title = spec.get("title", args.task)
        prompt = spec["prompt"]
        artifact_type = spec.get("artifact_type", "markdown")
        visual_profile = spec.get("visual_profile", "logo")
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

    intent_file_path: Path | None = None
    if args.intent_file:
        intent_file_path = Path(args.intent_file).expanduser().resolve()
        if not intent_file_path.is_file():
            print(f"[Arena] ERROR: intent file not found: {intent_file_path}", file=sys.stderr)
            return 2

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
            visual_profile=visual_profile,
            intent_file=intent_file_path,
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
