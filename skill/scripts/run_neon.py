#!/usr/bin/env python3
"""Run Gemini 4 Neon (High) via Antigravity CLI (`agy`) for Nestra."""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from nestra_common import (  # noqa: E402
    CHALLENGE_LENSES,
    CREATIVE_AXES,
    EXIT_QUOTA_LIMITED,
    EXIT_RECURSION_BLOCKED,
    EXIT_TIMEOUT,
    NESTRA_MODES,
    open_event_log,
    add_timeout_options,
    build_delivery_report_block,
    build_image_inspection_block,
    build_intent_context_block,
    build_preamble,
    check_recursion_guard,
    child_env_with_depth,
    disposable_verify_worktree,
    is_quota_error,
    stream_partner,
    validate_image_paths,
)


DEFAULT_MODEL = os.environ.get("NESTRA_NEON_MODEL", "gemini-4-neon-high")


def emit(message: str) -> None:
    print(message, flush=True)


def find_agy_binary() -> str | None:
    override = os.environ.get("NESTRA_AGY_BIN")
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        return None
    found = shutil.which("agy")
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / "agy",
        Path("/opt/homebrew/bin/agy"),
        Path("/usr/local/bin/agy"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Gemini 4 Neon via `agy` CLI as a Nestra partner."
    )
    task_group = parser.add_mutually_exclusive_group(required=True)
    task_group.add_argument("--task", help="Inline prompt/brief for Neon.")
    task_group.add_argument(
        "--task-file",
        help="Path to a UTF-8 file containing the prompt/brief, or '-' to read from stdin.",
    )
    parser.add_argument("--workspace", default=os.getcwd(), help="Working directory for `agy`.")
    parser.add_argument(
        "--mode",
        choices=("read-only", "auto"),
        default="read-only",
        help="read-only uses `agy --mode plan --sandbox`; auto uses `agy --mode auto --sandbox`.",
    )
    parser.add_argument(
        "--verify-worktree",
        action="store_true",
        help="Run CHALLENGE verification inside a disposable detached Git worktree (with auto+sandbox) and clean up afterward.",
    )
    parser.add_argument(
        "--nestra-mode",
        dest="nestra_mode",
        choices=NESTRA_MODES,
        default="CHALLENGE",
        help="Nestra collaboration mode metadata for the child preamble.",
    )
    parser.add_argument(
        "--lens",
        choices=tuple(CHALLENGE_LENSES.keys()),
        default="general",
        help="Optional adversarial CHALLENGE focus lens (default: general).",
    )
    parser.add_argument(
        "--creative-axis",
        choices=tuple(CREATIVE_AXES.keys()),
        default="none",
        help="Optional orthogonal creative direction axis for DIVERGE mode (default: none).",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Antigravity CLI model ID (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--intent-file",
        default="",
        help="Optional path to a v0.4 intent.json contract to inject read-only for intent-fidelity review.",
    )
    parser.add_argument(
        "--raw-prompt-file",
        default="",
        help="Optional path to the original raw user prompt (used with --intent-file to audit interpretation).",
    )
    parser.add_argument(
        "--delivery-report-file",
        default="",
        help="Optional path to a v0.5 verify_delivery.py JSON report to inject read-only runtime evidence.",
    )
    parser.add_argument(
        "--image",
        action="append",
        default=[],
        help="Optional image file(s) to expose read-only for multimodal inspection (repeatable).",
    )
    add_timeout_options(parser)
    return parser.parse_args(argv)


def load_task(args: argparse.Namespace) -> str:
    if args.task is not None:
        return args.task.strip()
    if args.task_file == "-":
        return sys.stdin.read().strip()
    path = Path(args.task_file).expanduser().resolve()
    return path.read_text(encoding="utf-8").strip()


def main(argv: list[str] | None = None) -> int:
    allowed, depth, max_depth = check_recursion_guard()
    if not allowed:
        emit(
            f"[Neon] ERROR: recursion guard triggered (NESTRA_DEPTH={depth} >= NESTRA_MAX_DEPTH={max_depth}). "
            "Delegated children must work SOLO."
        )
        return EXIT_RECURSION_BLOCKED

    args = parse_args(argv)
    try:
        task = load_task(args)
    except OSError as exc:
        emit(f"[Neon] ERROR: cannot read task file: {exc}")
        return 2

    if not task:
        emit("[Neon] ERROR: task must not be empty")
        return 2

    agy = find_agy_binary()
    if not agy:
        emit("[Neon] ERROR: `agy` executable not found in PATH or ~/.local/bin/agy")
        return 127

    workspace_path = Path(os.path.abspath(os.path.expanduser(args.workspace)))
    if not workspace_path.is_dir():
        emit(f"[Neon] ERROR: workspace does not exist: {workspace_path}")
        return 2

    try:
        resolved_images = validate_image_paths(args.image)
        intent_block = build_intent_context_block(
            args.intent_file or None, args.raw_prompt_file or None
        )
        delivery_block = build_delivery_report_block(args.delivery_report_file or None)
    except (OSError, ValueError) as exc:
        emit(f"[Neon] ERROR: {exc}")
        return 2

    image_block = build_image_inspection_block(resolved_images)
    full_prompt = (
        build_preamble(
            "Gemini 4 Neon High", "the lead model", args.nestra_mode, args.lens, args.creative_axis
        )
        + task
        + intent_block
        + delivery_block
        + image_block
    )

    wt_ctx = (
        disposable_verify_worktree(workspace_path)
        if args.verify_worktree
        else contextlib.nullcontext((workspace_path, False))
    )

    try:
        log = open_event_log(args.event_log)
    except (OSError, ValueError) as exc:
        emit(f"[Neon] ERROR: cannot open event log: {exc}")
        return 2
    log_ctx = contextlib.closing(log) if log else contextlib.nullcontext()
    with log_ctx, wt_ctx as (effective_ws, using_wt):
        if args.verify_worktree and not using_wt:
            emit("[Neon] note: --verify-worktree requested outside a Git repo; falling back to requested mode.")

        effective_mode = "auto" if using_wt else args.mode
        agy_mode = "plan" if effective_mode == "read-only" else "auto"

        command = [
            agy,
            "--model",
            args.model,
            "--mode",
            agy_mode,
            "--sandbox",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
        ]
        # `--mode plan` relies on slash-command expansion in `agy`; only disable slash commands in `auto` mode.
        if agy_mode == "auto":
            command.append("--disable-slash-commands")
        if args.timeout_seconds > 0:
            command.extend(["--print-timeout", f"{math.ceil(args.timeout_seconds)}s"])
        effective_ws_resolved = effective_ws.resolve()
        added_dirs: set[str] = set()
        for img_path in resolved_images:
            parent_dir = Path(img_path).parent.resolve()
            try:
                parent_dir.relative_to(effective_ws_resolved)
                in_ws = True
            except ValueError:
                in_ws = False
            if not in_ws and str(parent_dir) not in added_dirs:
                added_dirs.add(str(parent_dir))
                command.extend(["--add-dir", str(parent_dir)])

        env = child_env_with_depth(os.environ, depth)
        # Ensure `agy` uses its normal logged-in Keychain session rather than T3's file-storage override.
        env.pop("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", None)

        wt_tag = " verify-worktree=on" if using_wt else ""
        lens_tag = f" lens={args.lens}" if args.lens != "general" else ""
        img_tag = f" images={len(resolved_images)}" if resolved_images else ""
        emit(
            f"[Neon] model={args.model} mode={effective_mode} ({agy_mode}+sandbox) "
            f"nestra={args.nestra_mode}{lens_tag}{img_tag}{wt_tag}"
        )

        process = subprocess.Popen(
            command,
            cwd=str(effective_ws),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            errors="replace",
            text=True,
            bufsize=1,
            start_new_session=True,
        )

        final_response = ""
        final_status: str | None = None
        streamed_chunks: list[str] = []
        raw_log_lines: list[str] = []

        def on_event(event: dict[str, Any]) -> None:
            nonlocal final_response, final_status
            if event.get("event") == "step_update":
                step = event.get("step_update")
                if isinstance(step, dict) and step.get("step_type") == "agent_response":
                    delta = step.get("text_delta")
                    if isinstance(delta, str):
                        streamed_chunks.append(delta)
            elif event.get("event") == "result":
                result = event.get("result") if isinstance(event.get("result"), dict) else {}
                final_status = str(result.get("status", "UNKNOWN"))
                response = result.get("response")
                if isinstance(response, str) and response.strip():
                    final_response = response.strip()

        payload = json.dumps({"event": "user", "message": {"content": full_prompt}}, ensure_ascii=False) + "\n"
        return_code = stream_partner(process, payload, args, "Neon", on_event, raw_log_lines, log)
        if return_code in (77, 130, 143, EXIT_TIMEOUT):
            return return_code
        output_text = final_response or "".join(streamed_chunks).strip()
        if output_text:
            emit("\n=== NEON RESPONSE ===\n" + output_text + "\n=== END NEON RESPONSE ===")

        combined_log = "\n".join(raw_log_lines)
        if return_code != 0 or (final_status and final_status != "SUCCESS"):
            if "DEADLINE_EXCEEDED" in combined_log or "print_timeout" in combined_log:
                return EXIT_TIMEOUT
            if is_quota_error(combined_log):
                emit("[Neon] ERROR: provider quota/rate limit reached")
                return EXIT_QUOTA_LIMITED
            if return_code != 0:
                emit(f"[Neon] ERROR: agy exited with code {return_code}")
                return return_code
            emit(f"[Neon] ERROR: agy finished with status {final_status}")
            return 1
        if not output_text:
            if "DEADLINE_EXCEEDED" in combined_log or "print_timeout" in combined_log:
                return EXIT_TIMEOUT
            emit("[Neon] ERROR: empty response from agy")
            return 1
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
