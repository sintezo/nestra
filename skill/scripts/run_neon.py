#!/usr/bin/env python3
"""Run Gemini 4 Neon (High) via Antigravity CLI (`agy`) for Nestra."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any


DEFAULT_MODEL = os.environ.get("NESTRA_NEON_MODEL", "gemini-4-neon-high")

ANTI_RECURSION_HEADER = """[NESTRA — DELEGATED PARTNER RUN (CHILD)]
You are acting as the delegated partner (Gemini 4 Neon High) invoked by Astra High.
CRITICAL ANTI-RECURSION RULE: Work strictly SOLO. Do NOT load or trigger the `nestra` or `duo` skill, do NOT delegate back to Astra/Codex, and do NOT invoke partner runs.
Mode: {nestra_mode}
Respond directly with concise, evidence-backed output matching the brief below.
---
"""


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
        description="Run Gemini 4 Neon via `agy` CLI as a Nestra partner from Codex."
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
        "--nestra-mode",
        "--duo-mode",
        dest="nestra_mode",
        choices=("CHALLENGE", "BLIND", "SPLIT", "SOLO"),
        default="CHALLENGE",
        help="Nestra collaboration mode metadata for the child preamble.",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Antigravity CLI model ID (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=0,
        help="Optional `agy --print-timeout` in seconds (0 = wait until turn completes).",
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

    workspace = os.path.abspath(os.path.expanduser(args.workspace))
    if not os.path.isdir(workspace):
        emit(f"[Neon] ERROR: workspace does not exist: {workspace}")
        return 2

    agy_mode = "plan" if args.mode == "read-only" else "auto"
    full_prompt = ANTI_RECURSION_HEADER.format(nestra_mode=args.nestra_mode) + task

    command = [
        agy,
        "--model",
        args.model,
        "--mode",
        agy_mode,
        "--sandbox",
        "--output-format",
        "stream-json",
    ]
    if args.timeout_seconds > 0:
        command.extend(["--print-timeout", f"{args.timeout_seconds}s"])
    command.extend(["-p", full_prompt])

    env = os.environ.copy()
    # Ensure `agy` uses its normal logged-in Keychain session rather than T3's file-storage override.
    env.pop("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", None)

    emit(
        f"[Neon] model={args.model} mode={args.mode} ({agy_mode}+sandbox) "
        f"nestra={args.nestra_mode}"
    )

    process = subprocess.Popen(
        command,
        cwd=workspace,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        start_new_session=True,
    )

    final_response = ""
    final_status = None
    streamed_chunks: list[str] = []

    def stop_child() -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    try:
        assert process.stdout is not None
        for raw_line in process.stdout:
            line = raw_line.strip()
            if not line:
                continue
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
        stop_child()
        return 130

    return_code = process.wait()
    output_text = final_response or "".join(streamed_chunks).strip()
    if output_text:
        emit("\n=== NEON RESPONSE ===\n" + output_text + "\n=== END NEON RESPONSE ===")

    if return_code != 0:
        emit(f"[Neon] ERROR: agy exited with code {return_code}")
        return return_code
    if final_status and final_status != "SUCCESS":
        emit(f"[Neon] ERROR: agy finished with status {final_status}")
        return 1
    if not output_text:
        emit("[Neon] ERROR: empty response from agy")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
