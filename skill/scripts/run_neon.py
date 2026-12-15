#!/usr/bin/env python3
"""Run Gemini 4 Neon (High) via Antigravity CLI (`agy`) for Nestra."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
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
    build_delivery_report_block,
    build_intent_context_block,
    build_preamble,
    check_recursion_guard,
    child_env_with_depth,
    disposable_verify_worktree,
    is_quota_error,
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


def summarize_tool(tool_name: str, tool_info: dict[str, Any]) -> str:
    params = tool_info.get("parameters") if isinstance(tool_info.get("parameters"), dict) else {}
    for key in (
        "Path",
        "path",
        "CommandLine",
        "command",
        "Query",
        "query",
        "SearchPath",
        "DirectoryPath",
    ):
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            short = val.strip().replace("\n", " ")
            if len(short) > 120:
                short = short[:117] + "..."
            return f"{tool_name} ({short})"
    return tool_name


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
        "--timeout-seconds",
        type=int,
        default=0,
        help="Optional hard wall-clock timeout in seconds (0 = wait until turn completes).",
    )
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
        intent_block = build_intent_context_block(
            args.intent_file or None, args.raw_prompt_file or None
        )
        delivery_block = build_delivery_report_block(args.delivery_report_file or None)
    except (OSError, ValueError) as exc:
        emit(f"[Neon] ERROR: {exc}")
        return 2

    full_prompt = (
        build_preamble(
            "Gemini 4 Neon High", "the lead model", args.nestra_mode, args.lens, args.creative_axis
        )
        + task
        + intent_block
        + delivery_block
    )

    wt_ctx = (
        disposable_verify_worktree(workspace_path)
        if args.verify_worktree
        else contextlib.nullcontext((workspace_path, False))
    )

    with wt_ctx as (effective_ws, using_wt):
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
            command.extend(["--print-timeout", f"{args.timeout_seconds}s"])

        env = child_env_with_depth(os.environ, depth)
        # Ensure `agy` uses its normal logged-in Keychain session rather than T3's file-storage override.
        env.pop("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", None)

        wt_tag = " verify-worktree=on" if using_wt else ""
        lens_tag = f" lens={args.lens}" if args.lens != "general" else ""
        emit(
            f"[Neon] model={args.model} mode={effective_mode} ({agy_mode}+sandbox) "
            f"nestra={args.nestra_mode}{lens_tag}{wt_tag}"
        )

        process = subprocess.Popen(
            command,
            cwd=str(effective_ws),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            start_new_session=True,
        )

        timed_out = False
        final_response = ""
        final_status: str | None = None
        streamed_chunks: list[str] = []
        raw_log_lines: list[str] = []

        def stop_child(*, grace_seconds: float = 0.5) -> None:
            pgid = process.pid
            try:
                os.killpg(pgid, signal.SIGTERM)
            except (ProcessLookupError, OSError):
                return
            deadline = time.monotonic() + max(0.05, grace_seconds)
            while time.monotonic() < deadline:
                try:
                    os.killpg(pgid, 0)
                except (ProcessLookupError, OSError):
                    break
                time.sleep(0.02)
            # Always SIGKILL any SIGTERM-resistant descendants still alive in the process group!
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass
            try:
                process.wait(timeout=1.0)
            except Exception:
                pass

        terminated_by_signal = False
        prev_sigterm = signal.getsignal(signal.SIGTERM)

        def _on_sigterm(_signum: int, _frame: Any) -> None:
            nonlocal terminated_by_signal
            terminated_by_signal = True
            stop_child(grace_seconds=0.15)

        signal.signal(signal.SIGTERM, _on_sigterm)

        def write_prompt() -> None:
            assert process.stdin is not None
            payload = json.dumps({"event": "user", "message": {"content": full_prompt}}, ensure_ascii=False) + "\n"
            try:
                process.stdin.write(payload)
                process.stdin.flush()
            except BrokenPipeError:
                pass
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass

        writer_thread = threading.Thread(target=write_prompt, daemon=True)
        writer_thread.start()

        timer: threading.Timer | None = None
        if args.timeout_seconds > 0:
            # Give agy's internal --print-timeout a tiny grace window, then enforce hard killpg.
            hard_seconds = args.timeout_seconds + 5

            def on_timeout() -> None:
                nonlocal timed_out
                timed_out = True
                emit(f"[Neon] ERROR: timed out after {args.timeout_seconds}s; stopping child process")
                stop_child()

            timer = threading.Timer(hard_seconds, on_timeout)
            timer.daemon = True
            timer.start()

        try:
            assert process.stdout is not None
            for raw_line in process.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                raw_log_lines.append(line)
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    emit(f"[Neon] {line}")
                    continue
                if not isinstance(event, dict):
                    continue

                kind = str(event.get("event", ""))
                if kind == "init":
                    init = event.get("init") if isinstance(event.get("init"), dict) else {}
                    conv_id = event.get("conversation_id", "unknown")
                    emit(
                        f"[Neon] session {conv_id} (model={init.get('model', args.model)}, "
                        f"perm={init.get('permission_mode', '?')})"
                    )
                elif kind == "step_update":
                    su = event.get("step_update") if isinstance(event.get("step_update"), dict) else {}
                    step_type = str(su.get("step_type", ""))
                    state = str(su.get("state", ""))
                    if step_type == "tool":
                        tool_name = str(su.get("tool_name") or "tool")
                        tool_info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                        if state == "ACTIVE":
                            emit(f"[Neon] tool: {summarize_tool(tool_name, tool_info)}")
                        elif state == "DONE":
                            dur = su.get("duration_seconds")
                            dur_str = f" ({dur:.1f}s)" if isinstance(dur, (int, float)) else ""
                            emit(f"[Neon] tool done: {tool_name}{dur_str}")
                    elif step_type == "agent_response":
                        delta = su.get("text_delta")
                        if isinstance(delta, str) and delta:
                            streamed_chunks.append(delta)
                elif kind == "result":
                    res = event.get("result") if isinstance(event.get("result"), dict) else {}
                    final_status = str(res.get("status", "UNKNOWN"))
                    resp = res.get("response")
                    if isinstance(resp, str) and resp.strip():
                        final_response = resp.strip()
                    usage = res.get("usage") if isinstance(res.get("usage"), dict) else {}
                    dur = res.get("duration_seconds")
                    dur_str = f"{dur:.1f}s" if isinstance(dur, (int, float)) else "?"
                    emit(
                        f"[Neon] completed status={final_status} duration={dur_str} "
                        f"(in={usage.get('input_tokens', '?')}, out={usage.get('output_tokens', '?')}, "
                        f"think={usage.get('thinking_tokens', '?')})"
                    )
        except KeyboardInterrupt:
            emit("[Neon] interrupted; stopping child process")
            if timer is not None:
                timer.cancel()
            stop_child()
            return 130
        finally:
            signal.signal(signal.SIGTERM, prev_sigterm)
            if timer is not None:
                timer.cancel()
            writer_thread.join(timeout=2)
            stop_child(grace_seconds=0.15)

        if terminated_by_signal:
            return 143

        return_code = process.wait()
        output_text = final_response or "".join(streamed_chunks).strip()
        if output_text:
            emit("\n=== NEON RESPONSE ===\n" + output_text + "\n=== END NEON RESPONSE ===")

        combined_log = "\n".join(raw_log_lines)
        if timed_out:
            return EXIT_TIMEOUT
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
