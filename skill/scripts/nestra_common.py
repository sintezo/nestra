"""Shared runtime safeguards, lenses, and disposable git worktree helpers for Nestra CLI bridges."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, TextIO

from intent_fidelity import validate_intent_data
from verify_delivery import validate_delivery_report_data


EXIT_RECURSION_BLOCKED = 78
EXIT_QUOTA_LIMITED = 75
EXIT_TIMEOUT = 124

DEFAULT_IDLE_TIMEOUT_SECONDS = 240.0


def configured_seconds(name: str, fallback: float | None = None) -> float | None:
    """An empty deployment setting inherits its default, including CLI overrides."""
    configured = os.environ.get(name, "").strip()
    return timeout_seconds(configured) if configured else fallback


def idle_window(explicit: float | None = None, *, approved_session_s: float | None = None) -> float:
    """One configurable silence interval for every agent. Zero explicitly opts out."""
    if explicit is not None:
        return timeout_seconds(explicit)
    # Providers can batch usage until return. A quiet stream alone should not
    # shorten a signed session. The independent wall deadline always applies.
    default = DEFAULT_IDLE_TIMEOUT_SECONDS if approved_session_s is None else timeout_seconds(approved_session_s)
    return configured_seconds("NESTRA_IDLE_TIMEOUT_S", default)


def timeout_seconds(value: str | float) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("timeout must be finite and nonnegative")
    return seconds


def add_timeout_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--event-log", type=Path, help="Append live runtime events and credit decisions to JSONL.")
    parser.add_argument("--timeout-seconds", type=timeout_seconds, default=0.0,
                        help="Hard total wall limit in seconds (0 = unbounded).")
    parser.add_argument("--idle-timeout-seconds", type=timeout_seconds, default=os.environ.get("NESTRA_IDLE_TIMEOUT_S", "").strip() or DEFAULT_IDLE_TIMEOUT_SECONDS,
                        help="Sliding silence window (NESTRA_IDLE_TIMEOUT_S, default 240, 0 = disabled).")


class ProgressFilter:
    """Track phases separately so alternating starts and completions cannot mask loops."""

    def __init__(self) -> None:
        self._last: dict[str, str] = {}

    def accept(self, fingerprint: str, channel: str) -> bool:
        if self._last.get(channel) == fingerprint:
            return False
        self._last[channel] = fingerprint
        return True


class ProgressWatchdog:
    """Monotonic deadlines shared between the output reader and the supervisor."""

    def __init__(self, start: float, wall_s: float, idle_s: float | None = None):
        self.wall_deadline = start + wall_s if wall_s else math.inf
        self.idle_s = idle_window(idle_s) or math.inf
        self.last_progress = start
        self._lock = threading.Lock()
        self._progress = ProgressFilter()

    def mark(self, fingerprint: str, channel: str = "stdout") -> bool:
        return self.credit(fingerprint, channel) == "accepted"

    def credit(self, fingerprint: str, channel: str) -> str:
        if not fingerprint.strip():
            return "empty_payload"
        with self._lock:
            now = time.monotonic()
            if now >= min(self.wall_deadline, self.last_progress + self.idle_s):
                return "expired"  # Late input cannot resurrect an expired watch.
            if not self._progress.accept(fingerprint, channel):
                return "duplicate_loop"
            self.last_progress = now
            return "accepted"

    def check(self) -> tuple[str | None, float]:
        with self._lock:
            now = time.monotonic()
            idle_deadline = self.last_progress + self.idle_s
            if now >= self.wall_deadline:
                return "wall", 0.0
            if now >= idle_deadline:
                return "idle", 0.0
            return None, min(self.wall_deadline, idle_deadline) - now


UNSTRUCTURED_WARNING = "custom_launcher_unstructured_output"


def open_event_log(path: Path | None) -> TextIO | None:
    """Pin the evidence directory and refuse symlinks, pipes and devices."""
    if path is None:
        return None
    path = path.expanduser()
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError(f"event log and directory must not be symlinks: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path.name, flags, 0o600, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"event log must be a regular file: {path}")
        return os.fdopen(fd, "a", encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _preview(value: Any, limit: int = 400) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return " ".join(value[:limit].split()).encode("utf-8", "replace").decode()


def extract_agent_text(item: dict[str, Any]) -> str:
    text = _text(item.get("text"))
    content = item.get("content")
    if not text and isinstance(content, list):
        text = "".join(chunk["text"] for chunk in content
                       if isinstance(_dict(chunk).get("text"), str)).strip()
    return text


@dataclass
class RuntimeEvent:
    runtime: str
    kind: str
    phase: str
    summary: str
    fingerprint: str = ""
    reason: str = "non_progress_event"
    channel: str = ""

    @property
    def structured(self) -> bool:
        return self.reason != "unstructured_log"


def _work(runtime: str, kind: str, phase: str, summary: str, payload: Any,
          channel: str = "") -> RuntimeEvent:
    # Hash full work identity, never truncated previews, tool outputs, IDs or durations.
    key = json.dumps(payload, sort_keys=True) if payload else ""
    fingerprint = hashlib.sha256(key.encode()).hexdigest() if key else ""
    return RuntimeEvent(runtime, kind, phase, summary, fingerprint, "empty_payload", channel)


def _planning(runtime: str, kind: str, phase: str, payload: str) -> RuntimeEvent:
    # Private content never enters a preview, activity log, or user-facing event.
    identity = " ".join(payload.casefold().split())
    if not identity or not any(c.isalnum() for c in identity):
        return RuntimeEvent(runtime, kind, phase, "Planning update")
    summary = "Completed planning step" if phase in ("DONE", "completed") else "Planning update"
    return _work(runtime, kind, phase, summary, identity, "planning")


def _codex(event: dict[str, Any]) -> RuntimeEvent | None:
    name = _text(event.get("type"))
    if name in ("thread.started", "turn.started", "turn.completed"):
        detail = event.get("thread_id") or event.get("usage")
        return _work("codex", name, name.split(".")[1], f"{name} {_preview(detail)}", name)
    if name in ("turn.failed", "error"):
        detail = _preview(event.get("error") or event.get("message"))
        return RuntimeEvent("codex", name, "failed", f"{name}: {detail}")
    if name not in ("item.started", "item.updated", "item.completed"):
        return None
    item = _dict(event.get("item"))
    kind = _text(item.get("type"))
    phase = name.split(".")[1]
    payload: Any = None
    if kind == "command_execution":
        payload = _text(item.get("command"))
        detail = _preview(payload, 180)
        if phase != "started":
            output = item.get("aggregated_output") or item.get("output")
            detail += f" exit_code={item.get('exit_code')} output={_preview(output)}"
    elif kind == "mcp_tool_call":
        tool = _text(item.get("tool"))
        if tool:
            payload = [_text(item.get("server")), tool, item.get("arguments")]
        detail = _preview(payload, 180)
        if item.get("error") or item.get("result") is not None:
            field = "error" if item.get("error") else "result"
            detail += f" {field}={_preview(item.get(field))}"
    elif kind == "file_change":
        changes = item.get("changes")
        if isinstance(changes, list):
            payload = [(_text(c.get("kind")), _text(c.get("path"))) for c in changes
                       if _text(_dict(c).get("path"))]
        detail = ", ".join(f"{op} {path}" for op, path in (payload or []))
    elif kind == "web_search":
        action = item.get("action")
        payload = _text(item.get("query")) or _text(action)
        if not payload and isinstance(action, dict):
            payload = _text(action.get("query")) or _text(action.get("url"))
            if not payload and isinstance(action.get("queries"), list):
                payload = [_text(q) for q in action["queries"] if _text(q)]
        detail = _preview(payload)
    elif kind in ("reasoning", "agent_message"):
        payload = extract_agent_text(item)
        if kind == "reasoning" and not payload:
            summary = item.get("summary")
            payload = _text(summary)
            if isinstance(summary, list):
                payload = " ".join(_text(s) or _text(_dict(s).get("text")) for s in summary).strip()
        if kind == "reasoning":
            return _planning("codex", kind, phase, payload or _text(item.get("text_delta")))
        phase = _text(item.get("phase")) or _text(event.get("phase")) or phase
        detail = _preview(payload)
    else:
        return None
    return _work("codex", kind, phase, f"{kind} {phase}: {detail}", payload, f"{kind}-{name}")


def _usage_event(runtime, kind, phase, usage):
    # A provider may expose counters while keeping all intermediate text private.
    counts = tuple(usage.get(key) for key in ("output_tokens", "thinking_tokens", "reasoning_tokens"))
    counters = tuple(n if type(n) is int and n > 0 else 0 for n in counts)
    return _work(runtime, kind, phase, "Generation progress", counters if any(counters) else None, "usage")


def _agy(event: dict[str, Any]) -> RuntimeEvent | None:
    name = _text(event.get("event"))
    if name == "init":
        init = _dict(event.get("init"))
        session = _text(event.get("conversation_id")) or _text(init.get("model"))
        return _work("agy", name, "started", f"session {session} {_preview(init)}", session)
    if name == "result":
        result = _dict(event.get("result"))
        status = _text(result.get("status"))
        response = _text(result.get("response"))
        return _work("agy", name, status, f"result status={status} {_preview(response or result)}",
                     status or response)
    if name not in ("step_update", "user_input"):
        return None
    step = _dict(event.get("step_update")) if name == "step_update" else event
    kind = _text(step.get("step_type")) if name == "step_update" else name
    state = _text(step.get("state"))
    if kind == "user_input":
        return RuntimeEvent("agy", kind, state, f"user_input {state} {_preview(step)}")
    if kind == "tool" and state in ("ACTIVE", "DONE"):
        info = _dict(step.get("tool_info"))
        tool = _text(step.get("tool_name")) or _text(info.get("name"))
        params = info.get("parameters", step.get("parameters", {}))
        detail = tool
        if params:
            args = _dict(params)
            hint = next((args[k] for k in ("Path", "path", "CommandLine", "command", "Query",
                                           "query", "SearchPath", "DirectoryPath") if args.get(k)), params)
            detail += f" ({_preview(hint, 130)})"
        if state == "DONE":
            for key in ("error", "output", "tool_output", "result", "tool_result", "outputs"):
                output = step.get(key) or info.get(key)
                if output is not None:
                    detail += f" {key}={_preview(output)}"
                    break
        label = "tool done" if state == "DONE" else "tool"
        return _work("agy", kind, state, f"{label}: {detail}", [tool, params] if tool else None)
    if kind == "agent_response":
        delta = _text(step.get("text_delta"))
        detail = f"agent_response {state} text_delta={_preview(delta)}"
        if state == "DONE" and "text_delta" not in step:
            index = step.get("step_index")
            usage = _dict(step.get("usage"))
            if usage:
                return _usage_event("agy", kind, state, usage)
            marker = str(index) if type(index) is int and index >= 0 else ""
            return _work("agy", kind, state, f"agent_response DONE step={index} {_preview(usage)}",
                         marker, "response-done")
        return _work("agy", kind, state, detail, delta, "response")
    if kind in ("planning", "reasoning"):
        text = _text(step.get("text")) or _text(step.get("text_delta"))
        if state in ("ACTIVE", "DONE"):
            if not text.strip() and step.get("usage"):
                return _usage_event("agy", kind, state, _dict(step["usage"]))
            return _planning("agy", kind, state, text)
        return RuntimeEvent("agy", kind, state, "Planning update")
    if kind == "tool":
        return RuntimeEvent("agy", kind, state, _preview(step))
    return None


def _bridge(line: str) -> RuntimeEvent | None:
    match = re.fullmatch(r"\[(Astra|Neon)\] (.+)", line)
    if not match:
        return None
    label, body = match.groups()
    runtime = "codex" if label == "Astra" else "agy"
    # Current bridges relay the exact decision and full work hash to the outer watchdog.
    relay = re.fullmatch(r"(?:progress|event): ([\w.-]+) (\{.*\})", body)
    if relay:
        data = _dict(json.loads(relay[2], parse_constant=_invalid_constant))
        fingerprint = _text(data.get("fingerprint"))
        reason = _text(data.get("credit_reason"))
        kind = _text(data.get("kind"))
        if not kind or reason not in ("accepted", "non_progress_event", "empty_payload", "unstructured_log",
                                      "duplicate_loop", "expired"):
            return None
        if reason == "accepted":
            if not body.startswith("progress:") or not re.fullmatch("[a-f0-9]{64}", fingerprint):
                return None
        else:
            fingerprint = ""
        return RuntimeEvent(runtime, kind, _text(data.get("phase")), _text(data.get("summary")),
                            fingerprint, reason, relay[1])
    if label == "Astra":
        item = re.fullmatch(r"(command_execution|file_change|mcp_tool_call|web_search|reasoning|agent_message) "
                            r"(started|updated|completed|commentary|final_answer): (.+)", body)
        if item:
            work = re.split(r" (?:exit_code|result|error)=", item[3])[0]
            return _work(runtime, item[1], item[2], body, work)
        for name in ("thread.started", "turn.started", "turn.completed"):
            if body == name or body.startswith(name + " "):
                return _work(runtime, name, name.split(".")[1], body, name)
    if label == "Neon":
        delta = re.fullmatch(r"agent_response (ACTIVE|DONE) text_delta=(.*)", body)
        if delta:
            return _work(runtime, "agent_response", delta[1], body, delta[2].strip(), "response")
        if body.startswith("result status="):
            return _work(runtime, "result", "DONE", body, "result")
    if body.startswith("session "):
        return _work(runtime, "init" if label == "Neon" else "thread.started", "started", body, "session")
    marker = re.fullmatch(r"progress: (session|tool-ACTIVE|tool-DONE|response(?:-done)?|result) ([0-9]+)", body)
    if marker:
        return _work(runtime, "progress", marker[1], body, marker[2])
    if label == "Neon" and re.fullmatch(r"tool(?: done)?: .+", body):
        phase = "DONE" if body.startswith("tool done:") else "ACTIVE"
        work = re.split(r" \([0-9.]+s\)$| (?:output|result|error)=", body)[0]
        return _work(runtime, "tool", phase, body, work)
    if label == "Astra" and body.startswith("command: "):
        return _work(runtime, "command_execution", "started", body, body[9:].strip())
    if label == "Astra" and body.startswith("command done (exit="):
        return _work(runtime, "command_execution", "completed", body, "done")
    if body.startswith("completed "):
        return _work(runtime, "turn.completed" if label == "Astra" else "result", "completed", body, "done")
    return None


def _invalid_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant {value}")


def classify_runtime_line(line: str) -> tuple[RuntimeEvent, dict[str, Any]]:
    raw = RuntimeEvent("unknown", "log", "", _preview(line), reason="unstructured_log")
    try:
        if line.startswith("["):
            return _bridge(line) or raw, {}
        event = _dict(json.loads(line, parse_constant=_invalid_constant))
        if "nestra_progress" in event or event.get("event") == "nestra_progress":
            payload = _text(event.get("nestra_progress"))
            if not payload and event.get("event") == "nestra_progress":
                for key in ("message", "step", "summary", "text", "progress", "detail", "value", "phase", "payload"):
                    payload = _text(event.get(key))
                    if payload:
                        break
            return _work("custom", "nestra_progress", "", payload, payload), event
        return _codex(event) or _agy(event) or raw, event
    except (ValueError, RecursionError):
        return raw, {}


def empty_telemetry() -> dict[str, Any]:
    return dict(raw_lines_seen=0, structured_events_seen=0, credited_progress_events=0,
                unstructured_warning_emitted=False)


ACTIVITY_PHASES = {
    "init": "connected", "thread.started": "connected", "turn.started": "connected",
    "tool": "tool", "command_execution": "tool", "mcp_tool_call": "tool",
    "web_search": "tool", "file_change": "tool", "planning": "planning",
    "reasoning": "planning", "agent_response": "responding", "agent_message": "responding",
    "result": "result", "turn.completed": "result", "nestra_progress": "working",
}

class RuntimeEvents:
    """One clock per call. Only new structured work on stdout moves the idle deadline."""

    @classmethod
    def agent(cls, *, wall_s=0, idle_s=None, start=None, log=None, custom=False, scrub_fn=None):
        clock = ProgressWatchdog(time.monotonic() if start is None else start, wall_s, idle_s)
        return cls(clock, log, custom, scrub_fn)

    def __init__(
        self,
        watch: ProgressWatchdog,
        log: TextIO | None,
        custom: bool = False,
        scrub_fn: Callable[[str], str] | None = None,
    ):
        self.watch = watch
        self.log = log
        self.custom = custom
        self.scrub_fn = scrub_fn
        self.seen: set[str] = set()
        self.tool_loop = False
        self.planning: set[str] = set()
        self.last_index = -1
        self.response_pending = False
        self.active_tool = ""
        self.usage = {}
        self.telemetry = empty_telemetry()
        self.lock = threading.Lock()
        self.envelope_end = ""

    def _credit(self, event: RuntimeEvent, data: dict[str, Any]) -> str:
        if not event.fingerprint:
            return event.reason
        if event.kind in ("thread.started", "turn.started", "turn.completed", "init", "result"):
            if event.kind in self.seen:
                return "duplicate_loop"
            self.seen.add(event.kind)
        if event.channel == "planning":
            if event.fingerprint in self.planning:
                return "duplicate_loop"
            self.planning.add(event.fingerprint)
        if event.channel == "usage" and data.get("step_update"):
            usage = _dict(data["step_update"].get("usage"))
            increased = False
            for key in ("output_tokens", "thinking_tokens", "reasoning_tokens"):
                count = usage.get(key)
                if type(count) is int and count > self.usage.get(key, 0):
                    increased = True
                    self.usage[key] = count
            if not increased or self.tool_loop:
                return "duplicate_loop"
        if event.channel == "response-done":
            if self.tool_loop:
                return "duplicate_loop"
            index = _dict(data.get("step_update")).get("step_index")
            if type(index) is int and index >= 0:
                if not self.response_pending:
                    return "empty_payload"
                self.response_pending = False
                if index <= self.last_index:
                    return "duplicate_loop"
                self.last_index = index
        channel = event.channel or f"{event.kind}-{event.phase}"
        fingerprint = event.fingerprint
        if event.kind == "tool":
            if event.phase == "ACTIVE":
                self.active_tool = fingerprint
            elif event.phase == "DONE":
                # agy often omits the original arguments in its DONE message.
                fingerprint = self.active_tool + ":" + fingerprint
        reason = self.watch.credit(fingerprint, channel)
        if event.channel == "response" and reason == "accepted":
            self.response_pending = True
        if event.kind == "tool":
            self.tool_loop = reason == "duplicate_loop"
        return reason

    def _write(self, event: RuntimeEvent, reason: str) -> None:
        if self.log and not self.log.closed:
            summary_txt = _preview(event.summary)
            if self.scrub_fn is not None:
                summary_txt = self.scrub_fn(summary_txt)
            record = dict(ts=datetime.now(timezone.utc).isoformat(), runtime=event.runtime,
                          kind=_preview(event.kind, 64), phase=_preview(event.phase, 64),
                          summary=summary_txt, credited_progress=reason == "accepted",
                          credit_reason=reason)
            self.log.write(json.dumps(record, ensure_ascii=False) + "\n")
            self.log.flush()

    def close(self) -> None:
        with self.lock:
            if self.log and not self.log.closed:
                self.log.close()

    def observe(self, line: str, classify: Callable = classify_runtime_line, *,
                stderr: bool = False) -> tuple[RuntimeEvent, dict[str, Any], str]:
        line = line.strip()
        if stderr:
            event = RuntimeEvent("unknown", "log", "stderr", _preview(line), reason="unstructured_log")
            data: dict[str, Any] = {}
        else:
            with self.lock:
                in_envelope = bool(self.envelope_end)
                if in_envelope and line == self.envelope_end:
                    self.envelope_end = ""
                elif not in_envelope and line in ("=== ASTRA RESPONSE ===", "=== NEON RESPONSE ==="):
                    self.envelope_end = line.replace("=== ", "=== END ", 1)
            if in_envelope:
                event = RuntimeEvent("unknown", "log", "answer", _preview(line), reason="unstructured_log")
                data = {}
            else:
                event, data = classify(line)
        with self.lock:
            reason = self._credit(event, data)
            self._record(event, reason, bool(line))
        return event, data, reason

    def _record(self, event: RuntimeEvent, reason: str, nonempty: bool) -> None:
        counts = self.telemetry
        if nonempty:
            counts["raw_lines_seen"] += 1
        if event.structured:
            counts["structured_events_seen"] += 1
        if reason == "accepted":
            counts["credited_progress_events"] += 1
        self._write(event, reason)
        if (self.custom and counts["raw_lines_seen"] and not counts["structured_events_seen"]
                and not counts["unstructured_warning_emitted"]):
            counts["unstructured_warning_emitted"] = True
            self._write(RuntimeEvent("custom", "warning", "", UNSTRUCTURED_WARNING +
                                     ": no structured stdout yet. Forward codex --json, agy "
                                     "--output-format stream-json or nestra_progress."), "non_progress_event")


def stop_child(pgid: int, grace_seconds: float = 0.15) -> None:
    """Also kill resistant descendants after the group leader has exited."""
    try:
        os.killpg(pgid, signal.SIGTERM)
        deadline = time.monotonic() + grace_seconds
        while time.monotonic() < deadline:
            # Darwin can report EPERM while the terminated leader awaits reaping.
            try:
                os.killpg(pgid, 0)
            except PermissionError:
                break
            time.sleep(0.01)
    except ProcessLookupError:
        pass
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)


def _terminal_accounting(data, label):
    if label == "Astra" and data.get("type") == "turn.completed":
        usage = _dict(data.get("usage"))
    elif label == "Neon" and data.get("event") == "result":
        usage = _dict(_dict(data.get("result")).get("usage"))
    else:
        return None
    counts = [usage.get(k) for k in ("input_tokens", "output_tokens")]
    if not all(type(n) is int and 0 <= n < 10**12 for n in counts):
        return None
    info = dict(input_tokens=counts[0], output_tokens=counts[1])
    for key, alias in (("cached_tokens", "cached_input_tokens"), ("reasoning_tokens", "thinking_tokens")):
        n = usage.get(key, usage.get(alias))
        if type(n) is int and 0 <= n < 10**12:
            info[key] = n
    cost = usage.get("cost_usd")
    if type(cost) in (int, float) and 0 <= cost < 10**9:
        info["cost_usd"] = cost
    return info


def _terminal_usage(data, label):
    info = _terminal_accounting(data, label)
    return info["input_tokens"] + info["output_tokens"] if info else None


def _confirmation_denied(data):
    # Only provider control fields count. Never interpret a proposal, tool output or log.
    if data.get("event") == "step_update":
        step = _dict(data.get("step_update"))
        if step.get("step_type") != "tool" or step.get("state") not in ("DONE", "ERROR", "FAILED"):
            return False
        error = step.get("error") or _dict(step.get("tool_info")).get("error")
    elif data.get("event") == "result":
        result = _dict(data.get("result"))
        if result.get("status") == "SUCCESS":
            return False
        error = result.get("error")
    else:
        return False
    value = _text(_dict(error).get("code")) or _text(error)
    return value.upper() in ("CONFIRMATION_DENIED", "PERMISSION_DENIED", "USER_DENIED")


def stream_partner(
    process: subprocess.Popen[str], prompt: str, args: argparse.Namespace, label: str,
    on_event: Callable[[dict[str, Any]], None], logs: list[str], event_log: TextIO | None,
) -> int:
    """Feed stdin and supervise the whole session, including waits after stdout EOF."""
    events = RuntimeEvents.agent(wall_s=args.timeout_seconds, idle_s=args.idle_timeout_seconds, log=event_log)
    watch = events.watch
    finished = threading.Event()
    expired = None
    terminated = False

    def on_sigterm(_signum: int, _frame: Any) -> None:
        nonlocal terminated
        terminated = True
        stop_child(process.pid)

    def write_prompt() -> None:
        assert process.stdin is not None
        with contextlib.suppress(OSError), process.stdin:
            process.stdin.write(prompt)

    def drain_errors() -> None:
        assert process.stderr is not None
        for line in process.stderr:
            if event_log:
                events.observe(line, stderr=True)
            logs.append(line.rstrip())
            print(f"[{label}] {line.rstrip()}", file=sys.stderr, flush=True)

    def supervise() -> None:
        nonlocal expired
        while not finished.is_set():
            kind, delay = watch.check()
            if kind:
                expired = kind
                stop_child(process.pid)
                return
            finished.wait(min(delay, 3600.0))

    previous = signal.signal(signal.SIGTERM, on_sigterm)
    threads = [threading.Thread(target=target, daemon=True)
               for target in (supervise, write_prompt, drain_errors)]
    try:
        for thread in threads:
            thread.start()
        assert process.stdout is not None
        for raw in process.stdout:
            logs.append(raw.rstrip())
            event, data, reason = events.observe(raw)
            summary = _preview(event.summary)
            if os.environ.get("NESTRA_RUNTIME_RELAY"):
                prefix = "progress" if reason == "accepted" else "event"
                channel = event.channel or re.sub(r"[^\w.-]", "_", f"{event.kind}-{event.phase}"[:80])
                relay = dict(kind=event.kind, phase=_preview(event.phase, 64), summary=summary,
                             fingerprint=event.fingerprint, credit_reason=reason)
                print(f"[{label}] {prefix}: {channel} {json.dumps(relay)}", flush=True)
            elif summary:
                print(f"[{label}] {summary if event.structured else 'log: ' + summary}", flush=True)
            if data:
                info = _terminal_accounting(data, label)
                if info is not None and os.environ.get("NESTRA_RUNTIME_RELAY"):
                    tokens = info["input_tokens"] + info["output_tokens"]
                    print(f"[{label}] accounting={json.dumps(info)}", flush=True)
                    print(f"[{label}] usage_tokens={tokens}", flush=True)
                if getattr(args, "lens", None) == "hill-climb":
                    if label == "Neon" and _confirmation_denied(data):
                        print("[Neon] confirmation_denied", flush=True)
                        return 77
                on_event(data)
        process.wait()
        finished.set()
    except KeyboardInterrupt:
        print(f"[{label}] interrupted; stopping child process", flush=True)
        return 130
    finally:
        finished.set()
        stop_child(process.pid)
        process.wait()
        for thread in threads:
            thread.join(timeout=1.0)
        signal.signal(signal.SIGTERM, previous)

    if terminated:
        return 143
    if expired:
        detail = (f"idle timeout after {args.idle_timeout_seconds:g}s without credible progress"
                  if expired == "idle" else f"wall timeout after {args.timeout_seconds:g}s")
        print(f"[{label}] ERROR: {detail}", flush=True)
        return EXIT_TIMEOUT
    return process.returncode


NESTRA_MODES: tuple[str, ...] = (
    "CHALLENGE",
    "BLIND",
    "NEGOTIATE",
    "SPLIT",
    "DIVERGE",
    "SOLO",
)

QUOTA_PATTERNS = (
    "usage limit",
    "quota exceeded",
    "rate limit",
    "insufficient_quota",
    "resource_exhausted",
    "http 429",
    "status 429",
)

CHALLENGE_LENSES: dict[str, str] = {
    "general": "",
    "architect": "Follow this planning step's exact output format. Do not wrap JSON or verdicts in markdown.",
    "hill-climb": "Return only the requested JSON or verdict line. Do not include an explanation or markdown.",
    "security": (
        "LENS [SECURITY]: Hunt for auth/authz bypasses, injection, replay/timing flaws, "
        "DoS / unbounded resource expansion, secret leaks, and unsafe deserialization."
    ),
    "logic": (
        "LENS [LOGIC & MATH]: Hunt for broken invariants, boundary off-by-ones, exception swallowing, "
        "silent fallback bugs, floating-point / precision drift, and specification contradictions."
    ),
    "concurrency": (
        "LENS [CONCURRENCY & STATE]: Hunt for check-then-act races, non-atomic idempotency, "
        "deadlocks, stale caches, partial-failure state corruption, and lock ordering bugs."
    ),
    "api": (
        "LENS [API & COMPATIBILITY]: Hunt for breaking contract changes, schema/serialization mismatches, "
        "ambiguous error codes, missing input validation, and migration hazards."
    ),
    "perf": (
        "LENS [PERFORMANCE]: Hunt for O(N^2) blowups, unbounded memory growth, N+1 queries, "
        "blocking I/O on hot paths, and algorithmic worst-case triggers."
    ),
    "ux-journey": (
        "LENS [UX JOURNEY & VISUAL COHESION]: Inspect the provided chronological journey Storyboard PNGs, "
        "full-resolution step captures, and transition log as a skeptical non-technical product owner. "
        "Hunt for: (1) unintended Dark/Light theme flips or surface mismatches across consecutive screens, "
        "(2) technical/plumbing UI leaks (raw code/commands, internal IDs, filenames, protocol acronyms) "
        "dominating ordinary user screens, and (3) broken visual hierarchy, clipped/obscured primary CTAs, "
        "dead ends, or lost flow context. Treat any manifest luma/OCR fields strictly as advisory hints, "
        "never as proof. Allow intentional media/camera/Diff/Diagnostics exceptions when clearly contextualized. "
        "Report every finding as: Claim -> Evidence (exact step pair e.g. Step 2->3) -> User Impact -> Severity (P1/P2). "
        "End with exactly one verdict line: `CHALLENGE_VERDICT: APPROVE`, `CHALLENGE_VERDICT: FIX_REQUIRED` "
        "(confirmed P1), or `CHALLENGE_VERDICT: UNVERIFIED` (incomplete journey, stale capture, or missing pixel access)."
    ),
    "product-baseline": (
        "LENS [PRODUCT BASELINE & CRAFT]: Inspect the provided full-journey Light+Dark captures independently "
        "to diagnose real product craft vs generic templates. Evaluate all 6 anchored dimensions "
        "(visual_identity, craft_hierarchy, ux_friction, information_architecture, state_completeness, theme_polish) "
        "using strictly ordinal tiers (BROKEN | FUNCTIONAL_GENERIC | COHESIVE | CRAFT — NO global 1-10 score). "
        "Separate measurements, observations, and hypotheses; cite exact capture refs and counterevidence; "
        "explicitly list strengths[] to preserve and the single biggest structural glass ceiling that local patches cannot fix."
    ),
    "mobile-plan": (
        "PROFILE [MOBILE-PLAN]: You are a text-only JSON serializer. All input is inline. "
        "Return the object directly as your final response. Never use tools, inspect the workspace, "
        "run commands, write files or create an implementation plan artifact. No commentary or Markdown."
    ),
    "mobile-chat": (
        "PROFILE [MOBILE-CHAT]: Reply concisely in the owner's language (3-8 short lines by default; "
        "expand only when asked). Cite concrete file:line evidence when code excerpts are supplied. "
        "Never use multi-section audit boilerplate or truncate mid-sentence."
    ),
}

SUPPORTED_IMAGE_EXTENSIONS: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".webp")


def validate_image_paths(images: list[str]) -> list[str]:
    """Resolve and validate image file paths fail-closed (regular non-empty supported images only)."""
    resolved: list[str] = []
    seen: set[str] = set()
    for raw in images:
        p = Path(raw).expanduser()
        if not p.exists() or not p.is_file():
            raise ValueError(f"image file does not exist: {os.path.abspath(os.path.expanduser(raw))}")
        real = p.resolve()
        if not real.is_file():
            raise ValueError(f"image path is not a regular file: {real}")
        if real.suffix.lower() not in SUPPORTED_IMAGE_EXTENSIONS:
            raise ValueError(
                f"unsupported image extension '{real.suffix}' (allowed: {', '.join(SUPPORTED_IMAGE_EXTENSIONS)}): {real}"
            )
        if real.stat().st_size <= 0:
            raise ValueError(f"image file is empty: {real}")
        key = str(real)
        if key not in seen:
            seen.add(key)
            resolved.append(key)
    return resolved


def build_image_inspection_block(resolved_images: list[str]) -> str:
    """Render a multimodal image inspection directive for CLI bridges that read images via `read_file`."""
    if not resolved_images:
        return ""
    lines = [
        "\n\n--- ATTACHED VISUAL EVIDENCE (MULTIMODAL INSPECTION REQUIRED) ---",
        "You MUST visually inspect EVERY attached image below using `read_file` before rendering a verdict.",
        "If you cannot open or visually inspect any required image, DO NOT issue APPROVE — emit `CHALLENGE_VERDICT: UNVERIFIED`.",
    ]
    for idx, img in enumerate(resolved_images, 1):
        lines.append(f"  {idx}. {img}")
    lines.append("--- END ATTACHED VISUAL EVIDENCE ---\n")
    return "\n".join(lines)


def check_recursion_guard() -> tuple[bool, int, int]:
    """Return (allowed, current_depth, max_depth) based on NESTRA_DEPTH / NESTRA_MAX_DEPTH."""
    try:
        depth = int(os.environ.get("NESTRA_DEPTH", "0"))
    except ValueError:
        depth = 0
    try:
        max_depth = int(os.environ.get("NESTRA_MAX_DEPTH", "1"))
    except ValueError:
        max_depth = 1
    return depth < max_depth, depth, max_depth


def child_env_with_depth(base_env: dict[str, str], current_depth: int) -> dict[str, str]:
    env = dict(base_env)
    env["NESTRA_DEPTH"] = str(current_depth + 1)
    return env


def is_quota_error(text: str) -> bool:
    lower = text.lower()
    return any(pat in lower for pat in QUOTA_PATTERNS)


CREATIVE_AXES: dict[str, str] = {
    "none": "",
    "swiss-editorial": (
        "CREATIVE AXIS [SWISS EDITORIAL / OPTICAL MINIMALISM]: Reject dark-slate generic AI aesthetics "
        "and obvious first-association clichés. Favor Swiss/International Typographic clarity, bold figure-ground "
        "negative space, unexpected architectural proportions, warm/light editorial palettes (or high-contrast "
        "monochrome + 1 surprising accent), and crisp geometric discipline."
    ),
    "tactile-instrument": (
        "CREATIVE AXIS [TACTILE INDUSTRIAL / AVIONICS INSTRUMENT]: Reject generic startup templates and "
        "first-association clichés. Favor Dieter Rams / Teenage Engineering / Japanese industrial instrument craft: "
        "purposeful asymmetry, kinetic directional energy, precision micro-details, tactile controls/surfaces, "
        "and unmistakable physical character."
    ),
    "organic-kinetic": (
        "CREATIVE AXIS [ORGANIC KINETIC / SCULPTURAL]: Reject stiff rigid symmetry and generic tech triangles. "
        "Favor fluid curves, optical tension, dynamic negative-space cuts, calligraphic or sculptural silhouette, "
        "and memorable visual rhythm."
    ),
}


def build_preamble(
    partner_label: str,
    caller_label: str,
    nestra_mode: str,
    lens: str = "general",
    creative_axis: str = "none",
) -> str:
    lens_line = CHALLENGE_LENSES.get(lens, "")
    axis_line = CREATIVE_AXES.get(creative_axis, "")
    negotiate_line = (
        "SYMMETRIC PEER-TO-PEER RULE [NEGOTIATE]: Neither model is supervisor. "
        "Both peers hold equal veto and mutual SIGN_OFF power; zero silent deletions — "
        "concede stronger partner ideas explicitly and defend non-negotiables with concrete failure modes."
        if nestra_mode == "NEGOTIATE"
        else ""
    )
    extras = "".join(f"{line}\n" for line in (lens_line, axis_line, negotiate_line) if line)
    style_line = (
        ""
        if lens in ("mobile-chat", "mobile-plan", "hill-climb", "architect")
        else "Respond directly with concise, evidence-backed output (`Claim -> Evidence -> Consequence -> Verification`).\n"
    )
    return (
        f"[NESTRA — DELEGATED PARTNER RUN (CHILD)]\n"
        f"You are acting as the delegated partner ({partner_label}) invoked by {caller_label}.\n"
        "CRITICAL ANTI-RECURSION RULE: Work strictly SOLO. Do NOT load or trigger the `nestra` skill, "
        "do NOT delegate back to the lead model, and do NOT spawn partner runs.\n"
        f"Mode: {nestra_mode}\n"
        f"{extras}"
        f"{style_line}"
        "---\n"
    )


def _git(repo_dir: Path, *args: str, input_bytes: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


@contextlib.contextmanager
def disposable_verify_worktree(workspace: Path) -> Iterator[tuple[Path, bool]]:
    """Create a disposable detached Git worktree mirroring HEAD + working-tree edits.

    Yields (effective_workspace_path, created_worktree).
    If `workspace` is not inside a Git repository, yields (workspace, False).
    """
    top = _git(workspace, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        yield workspace, False
        return

    repo_root = Path(top.stdout.decode("utf-8", errors="replace").strip()).resolve()
    try:
        rel_subdir = workspace.resolve().relative_to(repo_root)
    except ValueError:
        rel_subdir = Path(".")

    head = _git(repo_root, "rev-parse", "--verify", "HEAD")
    if head.returncode != 0:
        yield workspace, False
        return

    tmp_parent = Path(tempfile.mkdtemp(prefix="nestra-verify-wt-"))
    wt_root = tmp_parent / "repo"

    add_proc = _git(repo_root, "worktree", "add", "--detach", str(wt_root), "HEAD")
    if add_proc.returncode != 0:
        shutil.rmtree(tmp_parent, ignore_errors=True)
        yield workspace, False
        return

    try:
        # Mirror uncommitted tracked changes (staged + unstaged) relative to HEAD
        diff_proc = _git(repo_root, "diff", "--binary", "HEAD")
        if diff_proc.returncode == 0 and diff_proc.stdout:
            _git(wt_root, "apply", "--allow-empty", "--whitespace=nowarn", input_bytes=diff_proc.stdout)

        # Mirror untracked non-ignored files
        untracked = _git(repo_root, "ls-files", "--others", "--exclude-standard", "-z")
        if untracked.returncode == 0 and untracked.stdout:
            for raw_rel in untracked.stdout.split(b"\x00"):
                if not raw_rel:
                    continue
                rel = Path(raw_rel.decode("utf-8", errors="surrogateescape"))
                src = repo_root / rel
                dst = wt_root / rel
                if src.is_file() and not src.is_symlink():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)

        effective = (wt_root / rel_subdir) if str(rel_subdir) != "." else wt_root
        yield (effective if effective.is_dir() else wt_root), True
    finally:
        _git(repo_root, "worktree", "remove", "--force", str(wt_root))
        shutil.rmtree(tmp_parent, ignore_errors=True)


def build_intent_context_block(
    intent_file: str | None = None,
    raw_prompt_file: str | None = None,
) -> str:
    """Load optional read-only v0.4 `intent.json` (+ raw prompt) for partner review.

    Returns an empty string when `intent_file` is omitted (preserving zero-overhead SOLO).
    Raises ValueError or FileNotFoundError if supplied files are missing or invalid.
    """
    if not intent_file:
        if raw_prompt_file:
            raise ValueError("--raw-prompt-file requires --intent-file.")
        return ""

    intent_path = Path(intent_file).expanduser().resolve()
    if not intent_path.is_file():
        raise FileNotFoundError(f"intent file does not exist: {intent_path}")

    raw_text = intent_path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in intent file {intent_path}: {exc}") from exc

    errors = validate_intent_data(data)
    if errors:
        raise ValueError("invalid v0.4 intent.json: " + " | ".join(errors))

    parts = [
        "\n\n[INTENT FIDELITY CONTRACT (v0.4 — READ-ONLY AUDIT TARGET)]\n"
        "Verify every requirement `id` (`acceptance_check`) and every `non_goals` boundary in the deliverable.\n"
        "Check for silent requirement drops, scope creep against `non_goals`, and unjustified weakening of "
        "`user|context` requirements (neither implementation difficulty nor `source: inferred` justifies weakening them).\n"
        f"INTENT.JSON:\n```json\n{json.dumps(data, indent=2, ensure_ascii=False)}\n```"
    ]

    if raw_prompt_file:
        prompt_path = Path(raw_prompt_file).expanduser().resolve()
        if not prompt_path.is_file():
            raise FileNotFoundError(f"raw prompt file does not exist: {prompt_path}")
        raw_prompt = prompt_path.read_text(encoding="utf-8")
        if not raw_prompt.strip():
            raise ValueError(f"raw prompt file must not be empty: {prompt_path}")
        parts.append(
            "\nORIGINAL RAW USER PROMPT (check whether `intent.json` faithfully reflects user intent):\n"
            f"```\n{raw_prompt}\n```"
        )

    return "\n".join(parts) + "\n"


def build_delivery_report_block(delivery_report_file: str | None = None) -> str:
    """Load optional read-only v0.5 `verify_delivery.py` JSON report for partner review.

    Returns an empty string when omitted (preserving zero-overhead SOLO).
    Raises ValueError or FileNotFoundError if supplied file is missing or invalid.
    """
    if not delivery_report_file:
        return ""

    report_path = Path(delivery_report_file).expanduser().resolve()
    if not report_path.is_file():
        raise FileNotFoundError(f"delivery report file does not exist: {report_path}")

    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in delivery report {report_path}: {exc}") from exc

    errors = validate_delivery_report_data(data)
    if errors:
        raise ValueError("invalid v0.5 delivery report: " + " | ".join(errors))

    compact = {
        "verdict": data["verdict"],
        "runtime_executed": data["runtime_executed"],
        "reason": data["reason"],
        "target_type": data["target_type"],
        "acceptance": data["acceptance"],
        "probe_returncode": data.get("probe_returncode"),
        "attempt": data.get("attempt"),
        "max_attempts": data.get("max_attempts"),
        "duration_seconds": data.get("duration_seconds"),
        "elapsed_seconds": data.get("elapsed_seconds"),
        "budget_seconds": data.get("budget_seconds"),
        "timed_out": data.get("timed_out"),
        "diagnostics": data.get("diagnostics", []),
    }
    return (
        "\n\n[WORKING DELIVERY VERIFICATION REPORT (v0.5 — READ-ONLY RUNTIME EVIDENCE)]\n"
        "Treat `verdict=UNVERIFIED` honestly as unverified runtime behavior (never assume static checks prove runtime works).\n"
        f"DELIVERY_REPORT.JSON:\n```json\n{json.dumps(compact, indent=2, ensure_ascii=False)}\n```\n"
    )
