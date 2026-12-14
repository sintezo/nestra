#!/usr/bin/env python3
"""Run GPT-6.3 Astra (High) via Codex CLI (`codex exec`) for Nestra."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any


DEFAULT_MODEL = os.environ.get("NESTRA_ASTRA_MODEL", "gpt-6.3-astra")
DEFAULT_EFFORT = os.environ.get("NESTRA_ASTRA_EFFORT", "high")

ANTI_RECURSION_HEADER = """[NESTRA — DELEGATED PARTNER RUN (CHILD)]
You are acting as the delegated partner (GPT-6.3 Astra High) invoked by Neon High.
CRITICAL ANTI-RECURSION RULE: Work strictly SOLO. Do NOT load or trigger the `nestra` or `duo` skill, do NOT delegate back to Neon/Antigravity, and do NOT invoke partner runs.
Mode: {nestra_mode}
Respond directly with concise, evidence-backed output matching the brief below.
---
"""


def emit(message: str) -> None:
    print(message, flush=True)


def find_codex_binary() -> str | None:
    override = os.environ.get("NESTRA_CODEX_BIN")
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        return None
    found = shutil.which("codex")
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / "codex",
        Path("/opt/homebrew/bin/codex"),
        Path("/usr/local/bin/codex"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def short_text(value: str, limit: int = 120) -> str:
    clean = value.strip().replace("\n", " ")
    if len(clean) > limit:
        return clean[: limit - 3] + "..."
    return clean


def extract_agent_text(item: dict[str, Any]) -> str:
    text = item.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    content = item.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for chunk in content:
            if isinstance(chunk, dict):
                val = chunk.get("text")
                if isinstance(val, str) and val:
                    parts.append(val)
        return "".join(parts).strip()
    return ""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run GPT-6.3 Astra via `codex exec` as a Nestra partner from Antigravity/CLI."
    )
    task_group = parser.add_mutually_exclusive_group(required=True)
    task_group.add_argument("--task", help="Inline prompt/brief for Astra.")
    task_group.add_argument(
        "--task-file",
        help="Path to a UTF-8 file containing the prompt/brief, or '-' to read from stdin.",
    )
    parser.add_argument("--workspace", default=os.getcwd(), help="Working directory for `codex exec`.")
    parser.add_argument(
        "--mode",
        choices=("read-only", "auto"),
        default="read-only",
        help="read-only uses `-s read-only`; auto uses `-s workspace-write`.",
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
        help=f"Codex model ID (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--effort",
        default=DEFAULT_EFFORT,
        help=f"Codex reasoning effort override (default: {DEFAULT_EFFORT}).",
    )
    parser.add_argument(
        "--worktree",
        action="store_true",
        help="Run Codex inside a managed Git worktree (useful for parallel SPLIT edits).",
    )
    parser.add_argument(
        "--image",
        action="append",
        default=[],
        help="Optional image file(s) to attach to the Codex prompt (repeatable).",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=0,
        help="Optional wall-clock timeout in seconds (0 = wait until turn completes).",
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
        emit(f"[Astra] ERROR: cannot read task file: {exc}")
        return 2

    if not task:
        emit("[Astra] ERROR: task must not be empty")
        return 2

    codex = find_codex_binary()
    if not codex:
        emit("[Astra] ERROR: `codex` executable not found in PATH or ~/.local/bin/codex")
        return 127

    workspace = os.path.abspath(os.path.expanduser(args.workspace))
    if not os.path.isdir(workspace):
        emit(f"[Astra] ERROR: workspace does not exist: {workspace}")
        return 2

    sandbox_mode = "read-only" if args.mode == "read-only" else "workspace-write"
    full_prompt = ANTI_RECURSION_HEADER.format(nestra_mode=args.nestra_mode) + task

    fd, output_path = tempfile.mkstemp(prefix="nestra-astra-", suffix=".txt")
    os.close(fd)

    command = [
        codex,
        "exec",
        "-m",
        args.model,
        "-c",
        f"model_reasoning_effort={args.effort}",
        "-s",
        sandbox_mode,
        "-C",
        workspace,
        "--ephemeral",
        "--skip-git-repo-check",
        "--json",
        "-o",
        output_path,
    ]
    if args.worktree:
        command.append("--worktree")
    for img in args.image:
        img_path = os.path.abspath(os.path.expanduser(img))
        if not os.path.isfile(img_path):
            emit(f"[Astra] ERROR: image file does not exist: {img_path}")
            return 2
        command.extend(["-i", img_path])
    command.append("-")

    emit(
        f"[Astra] model={args.model} effort={args.effort} mode={args.mode} "
        f"(sandbox={sandbox_mode}) nestra={args.nestra_mode}"
    )

    process = subprocess.Popen(
        command,
        cwd=workspace,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        start_new_session=True,
    )

    timed_out = False
    failed_error: str | None = None
    last_agent_messages: list[str] = []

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

    def write_prompt() -> None:
        assert process.stdin is not None
        try:
            process.stdin.write(full_prompt)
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
        def on_timeout() -> None:
            nonlocal timed_out
            timed_out = True
            emit(f"[Astra] ERROR: timed out after {args.timeout_seconds}s; stopping child process")
            stop_child()

        timer = threading.Timer(args.timeout_seconds, on_timeout)
        timer.daemon = True
        timer.start()

    try:
        assert process.stdout is not None
        for raw_line in process.stdout:
            line = raw_line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                emit(f"[Astra] {line}")
                continue
            if not isinstance(event, dict):
                continue

            ev_type = str(event.get("type", ""))
            if ev_type == "thread.started":
                emit(f"[Astra] session {event.get('thread_id', 'unknown')}")
            elif ev_type == "item.started":
                item = event.get("item") if isinstance(event.get("item"), dict) else {}
                item_type = str(item.get("type", ""))
                if item_type == "command_execution":
                    cmd = item.get("command")
                    if isinstance(cmd, str) and cmd.strip():
                        emit(f"[Astra] command: {short_text(cmd)}")
            elif ev_type == "item.completed":
                item = event.get("item") if isinstance(event.get("item"), dict) else {}
                item_type = str(item.get("type", ""))
                if item_type == "command_execution":
                    exit_code = item.get("exit_code")
                    emit(f"[Astra] command done (exit={exit_code})")
                elif item_type == "agent_message":
                    msg = extract_agent_text(item)
                    if msg:
                        last_agent_messages.append(msg)
            elif ev_type == "turn.completed":
                usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
                emit(
                    f"[Astra] completed (in={usage.get('input_tokens', '?')}, "
                    f"cached={usage.get('cached_input_tokens', '?')}, "
                    f"out={usage.get('output_tokens', '?')})"
                )
            elif ev_type in ("turn.failed", "error"):
                err = event.get("error")
                if isinstance(err, dict):
                    failed_error = str(err.get("message") or err)
                else:
                    failed_error = str(event.get("message") or err or ev_type)
                emit(f"[Astra] ERROR event: {failed_error}")
    except KeyboardInterrupt:
        emit("[Astra] interrupted; stopping child process")
        if timer is not None:
            timer.cancel()
        stop_child()
        try:
            os.unlink(output_path)
        except OSError:
            pass
        return 130
    finally:
        if timer is not None:
            timer.cancel()
        writer_thread.join(timeout=2)

    return_code = process.wait()

    file_output = ""
    try:
        file_output = Path(output_path).read_text(encoding="utf-8").strip()
    except OSError:
        file_output = ""
    finally:
        try:
            os.unlink(output_path)
        except OSError:
            pass

    output_text = file_output or (last_agent_messages[-1] if last_agent_messages else "")
    if output_text:
        emit("\n=== ASTRA RESPONSE ===\n" + output_text + "\n=== END ASTRA RESPONSE ===")

    if timed_out:
        return 124
    if return_code != 0:
        emit(f"[Astra] ERROR: codex exited with code {return_code}")
        return return_code
    if failed_error:
        emit(f"[Astra] ERROR: codex turn failed: {failed_error}")
        return 1
    if not output_text:
        emit("[Astra] ERROR: empty response from codex")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
