"""Shared runtime safeguards, lenses, and disposable git worktree helpers for Nestra CLI bridges."""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from intent_fidelity import validate_intent_data
from verify_delivery import validate_delivery_report_data


EXIT_RECURSION_BLOCKED = 78
EXIT_QUOTA_LIMITED = 75
EXIT_TIMEOUT = 124

DEFAULT_IDLE_TIMEOUT_SECONDS = 240.0
MAX_CONSECUTIVE_DUPLICATE_PROGRESS = 3


def timeout_seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("timeout must be finite and nonnegative")
    return seconds


def add_timeout_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--timeout-seconds", type=timeout_seconds, default=0.0,
                        help="Hard total wall limit in seconds (0 = unbounded).")
    parser.add_argument("--idle-timeout-seconds", type=timeout_seconds, default=DEFAULT_IDLE_TIMEOUT_SECONDS,
                        help="Seconds without credible progress (default 240, 0 = disabled).")


class ProgressFilter:
    """Track phases separately so alternating starts and completions cannot mask loops."""

    def __init__(self) -> None:
        self._repeats: dict[str, tuple[str, int]] = {}

    def accept(self, fingerprint: str, channel: str) -> bool:
        previous, count = self._repeats.get(channel, ("", 0))
        count = count + 1 if previous == fingerprint else 1
        self._repeats[channel] = fingerprint, count
        return count <= MAX_CONSECUTIVE_DUPLICATE_PROGRESS


class ProgressWatchdog:
    """Monotonic deadlines shared between the output reader and the supervisor."""

    def __init__(self, start: float, wall_s: float, idle_s: float):
        self.wall_deadline = start + wall_s if wall_s else math.inf
        self.idle_s = idle_s or math.inf
        self.last_progress = start
        self._lock = threading.Lock()
        self._progress = ProgressFilter()

    def mark(self, fingerprint: str, channel: str = "stdout") -> bool:
        if not fingerprint.strip():
            return False
        with self._lock:
            now = time.monotonic()
            if now >= min(self.wall_deadline, self.last_progress + self.idle_s):
                return False  # Late input cannot resurrect an expired watch.
            if not self._progress.accept(fingerprint, channel):
                return False
            self.last_progress = now
            return True

    def check(self) -> tuple[str | None, float]:
        with self._lock:
            now = time.monotonic()
            idle_deadline = self.last_progress + self.idle_s
            if now >= self.wall_deadline:
                return "wall", 0.0
            if now >= idle_deadline:
                return "idle", 0.0
            return None, min(self.wall_deadline, idle_deadline) - now


def stop_child(pgid: int, grace_seconds: float = 0.15) -> None:
    """Also kill resistant descendants after the group leader has exited."""
    try:
        os.killpg(pgid, signal.SIGTERM)
        deadline = time.monotonic() + grace_seconds
        while time.monotonic() < deadline:
            os.killpg(pgid, 0)
            time.sleep(0.01)
    except ProcessLookupError:
        pass
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pgid, signal.SIGKILL)


def stream_partner(
    process: subprocess.Popen[str], prompt: str, args: argparse.Namespace, label: str,
    on_event: Callable[[dict[str, Any], ProgressWatchdog], None], logs: list[str],
) -> int:
    """Feed stdin and supervise the whole session, including waits after stdout EOF."""
    watch = ProgressWatchdog(time.monotonic(), args.timeout_seconds, args.idle_timeout_seconds)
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
            line = raw.strip()
            if not line:
                continue
            logs.append(line)
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                print(f"[{label}] log: {line}", flush=True)
                continue
            if isinstance(event, dict):
                on_event(event, watch)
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
}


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
    return (
        f"[NESTRA — DELEGATED PARTNER RUN (CHILD)]\n"
        f"You are acting as the delegated partner ({partner_label}) invoked by {caller_label}.\n"
        "CRITICAL ANTI-RECURSION RULE: Work strictly SOLO. Do NOT load or trigger the `nestra` skill, "
        "do NOT delegate back to the lead model, and do NOT spawn partner runs.\n"
        f"Mode: {nestra_mode}\n"
        f"{extras}"
        "Respond directly with concise, evidence-backed output (`Claim -> Evidence -> Consequence -> Verification`).\n"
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
