#!/usr/bin/env python3
"""Nestra v0.21.1 — Git-Object Read-Only Agent Tools, Strict Verification Profiles,
Structured Conversational Actions & Host-Side Dual-Model NEGOTIATE Coordinator.

Zero third-party dependencies (Python 3.9+ stdlib).
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from nestra_common import configured_seconds, idle_window
import nestra_auth as na
import nestra_secrets as ns

MAX_TOOL_ROUNDS = 2
MAX_FIRST_BATCH_OPS = 6
MAX_TOTAL_OPS = 8
MAX_TOOL_BYTES = 32 * 1024
MAX_READ_LINES = 120
MAX_NEGOTIATE_CALLS = 9  # seven primary calls + at most two retries

_SAFE_REL_PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@-]{0,160}$")
_SAFE_GLOB_RE = re.compile(r"^[A-Za-z0-9_.*?-]{1,80}$")
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,120}$")
_SAFE_PYTEST_K_RE = re.compile(r"^[A-Za-z0-9_ ()notandor-]{1,120}$")
_SAFE_GO_PKG_RE = re.compile(r"^\./[A-Za-z0-9_./-]{0,120}$")

_SENSITIVE_NAME_PATTERNS = (
    re.compile(r"(^|/)\.env(\.|$)", re.IGNORECASE),
    re.compile(r"\.(p8|pem|key|p12|pfx|keystore|jks|mobileprovision|certSigningRequest)$", re.IGNORECASE),
    re.compile(r"(^|/)Local\.xcconfig$", re.IGNORECASE),
    re.compile(r"\.xcconfig\.local$", re.IGNORECASE),
    re.compile(r"(^|/)\.gitmodules$", re.IGNORECASE),
    re.compile(r"(^|/)id_(rsa|ed25519|ecdsa|dsa)(\.|$)", re.IGNORECASE),
    re.compile(r"(^|/)(\.netrc|\.npmrc|\.pypirc|credentials\.json|secrets\.json)$", re.IGNORECASE),
)

_AFFIRMATIVE_RE = re.compile(
    r"^(tak|yes|yep|yeah|ok|okay|oki|spoko|jasne|pewnie|dawaj|lecimy|jedziemy|super|zgoda|"
    r"zrób\s+to|zrob\s+to|przygotuj|go\s+ahead|do\s+it|sure|sounds\s+good|let'?s\s+go)"
    r"(\b|[\s,!?.]|$)",
    re.IGNORECASE,
)
_NEGATIVE_RE = re.compile(
    r"^(nie|no|nope|nie\s+teraz|not\s+now|anuluj|cancel|stop|pomiń|pomin|odpuść|odpusc|rezygnuj\w*)"
    r"(\b|[\s,!?.]|$)",
    re.IGNORECASE,
)
# Speech marks and inline code can be left open in dictated mobile feedback.
_LITERAL_TEXT_RE = re.compile(
    r'''[„“”"][^“”"]*(?:[“”"]|$)|«[^»]*(?:»|$)|`[^`]*(?:`|$)|(?<!\w)['‘][^'’]*(?:['’]|$)'''
)
_NEGOTIATE_INTENT_RE = re.compile(
    r"(niech\s+nestra\s+to\s+rozkmi[nń]\w*|rozkmi[nń]\w*\s+(?:to\s+)?(?:z\s+)?nestr\w*|niech\s+agenci\s+to\s+rozkmi[nń]\w*|"
    r"(?:uruchom|odpal|zrób|zrob|run|start)\s+negotiate|\$nestra\b)",
    re.IGNORECASE,
)
_NEGATION_CLAUSE_RE = re.compile(
    r"(?:^|\b)(?:ale\s+nie|nie\s+(?:r[oó]b|tw[oó]rz|przygot\w*|uruchom\w*|uruchamiaj|odpal\w*|rozkmin\w*|planuj|generuj|chc[eę]|teraz)|"
    r"jeszcze\s+nie|poczekaj|wstrzymaj|don'?t|do\s+not|not\s+yet|never\s+(?:create|draft|make|run|start)|wait\b|hold\s+off)\b",
    re.IGNORECASE,
)


def is_negated_request(message: str) -> bool:
    """Return True when the owner explicitly declines, defers, or negates creating a plan or running NEGOTIATE."""
    text = (message or "").strip()
    if not text:
        return False
    return bool(_NEGATION_CLAUSE_RE.search(text) or _NEGATIVE_RE.match(text))


def is_sensitive_repo_path(rel_path: str) -> bool:
    """Reject hidden secrets, keys, local signing overrides, submodules, and path traversal."""
    norm = (rel_path or "").replace("\\", "/").strip()
    if not norm or norm.startswith("/") or ".." in norm.split("/"):
        return True
    if any(pat.search(norm) for pat in _SENSITIVE_NAME_PATTERNS):
        return True
    low_parts = [p.lower() for p in norm.split("/")]
    for part in low_parts:
        if any(tok in part for tok in ("secret", "credential", "private_key", "apikey", "api_key")):
            # Allow source code files explicitly implementing redaction/secret-management logic (e.g. nestra_secrets.py)
            if not norm.endswith((".py", ".swift", ".ts", ".js", ".go", ".rs", ".md")):
                return True
    return False


def _safe_int(val: Any, default: int) -> int:
    if isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _is_safe_pytest_target(val: str) -> bool:
    if "::" in val:
        file_part, rest = val.split("::", 1)
        return _is_safe_rel_arg(file_part) and bool(_SAFE_IDENT_RE.fullmatch(rest))
    return _is_safe_rel_arg(val)


def _is_safe_rel_arg(val: str) -> bool:
    if not isinstance(val, str) or not _SAFE_REL_PATH_RE.fullmatch(val):
        return False
    if val.startswith("/") or val.startswith("-") or ".." in val.split("/"):
        return False
    return True


def default_behavioral_unittest_check(idx: int) -> list[str]:
    """Approved host verification profile for behavioral RED -> GREEN milestone tests (zero inline `-c`)."""
    return ["python3", "-m", "unittest", "discover", "-v", "-s", "tests", "-p", f"test_m{idx}_*.py"]


def validate_verification_argv(argv: Any) -> tuple[bool, str]:
    """Strictly validate a verification command against host-registered safe profiles (zero arbitrary shell/-c)."""
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv):
        return False, "invalid_argv"
    cmd = argv[0]

    # 1. python_unittest: python3|python -m unittest ...
    if cmd in ("python3", "python"):
        if len(argv) < 3 or argv[1] != "-m" or argv[2] != "unittest":
            return False, f"{cmd}: only `python3 -m unittest` profile is approved"
        rest = argv[3:]
        if not rest:
            return True, "python_unittest"
        if rest[0] == "discover":
            i = 1
            while i < len(rest):
                tok = rest[i]
                if tok in ("-v", "--verbose", "-f", "--failfast"):
                    i += 1
                elif tok in ("-s", "--start-directory", "-t", "--top-level-directory"):
                    if i + 1 >= len(rest) or not _is_safe_rel_arg(rest[i + 1]):
                        return False, "python_unittest: invalid directory argument"
                    i += 2
                elif tok in ("-p", "--pattern"):
                    if i + 1 >= len(rest) or not _SAFE_GLOB_RE.fullmatch(rest[i + 1]):
                        return False, "python_unittest: invalid pattern argument"
                    i += 2
                else:
                    return False, f"python_unittest: unsupported flag {tok}"
            return True, "python_unittest"
        for tok in rest:
            if tok in ("-v", "--verbose", "-f", "--failfast"):
                continue
            if not _is_safe_rel_arg(tok):
                return False, f"python_unittest: unsupported target {tok}"
        return True, "python_unittest"

    # 2. pytest_safe
    if cmd == "pytest":
        i = 1
        while i < len(argv):
            tok = argv[i]
            if tok in ("-q", "-v", "-vv", "-x", "--tb=short", "--tb=line", "--no-header"):
                i += 1
            elif tok == "-k":
                if i + 1 >= len(argv) or not _SAFE_PYTEST_K_RE.fullmatch(argv[i + 1]):
                    return False, "pytest: invalid -k expression"
                i += 2
            elif tok.startswith("--maxfail=") and tok.split("=", 1)[1].isdigit():
                i += 1
            elif not tok.startswith("-") and _is_safe_pytest_target(tok):
                i += 1
            else:
                return False, f"pytest: unsupported flag {tok}"
        return True, "pytest_safe"

    # 3. swift_test
    if cmd == "swift":
        if len(argv) < 2 or argv[1] != "test":
            return False, "swift: only `swift test` profile is approved"
        i = 2
        while i < len(argv):
            tok = argv[i]
            if tok == "--package-path":
                if i + 1 >= len(argv) or not _is_safe_rel_arg(argv[i + 1]):
                    return False, "swift_test: invalid --package-path"
                i += 2
            elif tok == "--filter":
                if i + 1 >= len(argv) or not _SAFE_IDENT_RE.fullmatch(argv[i + 1]):
                    return False, "swift_test: invalid --filter"
                i += 2
            elif tok in ("--parallel", "--quiet"):
                i += 1
            else:
                return False, f"swift_test: unsupported flag {tok}"
        return True, "swift_test"

    # 4. cargo_test
    if cmd == "cargo":
        if len(argv) < 2 or argv[1] != "test":
            return False, "cargo: only `cargo test` profile is approved"
        i = 2
        while i < len(argv):
            tok = argv[i]
            if tok in ("--package", "-p", "--test", "--bin"):
                if i + 1 >= len(argv) or not _SAFE_IDENT_RE.fullmatch(argv[i + 1]):
                    return False, f"cargo_test: invalid {tok} target"
                i += 2
            elif tok in ("--quiet", "--lib", "--bins", "--tests"):
                i += 1
            elif not tok.startswith("-") and _SAFE_IDENT_RE.fullmatch(tok):
                i += 1
            else:
                return False, f"cargo_test: unsupported flag {tok}"
        return True, "cargo_test"

    # 5. go_test
    if cmd == "go":
        if len(argv) < 2 or argv[1] != "test":
            return False, "go: only `go test` profile is approved"
        for tok in argv[2:]:
            if tok in ("-v", "-race", "-count=1"):
                continue
            if _SAFE_GO_PKG_RE.fullmatch(tok):
                continue
            return False, f"go_test: unsupported argument {tok}"
        return True, "go_test"

    # 6. npm_test (exact 2-token command only)
    if cmd == "npm":
        if argv == ["npm", "test"]:
            return True, "npm_test"
        return False, "npm: only exact `npm test` is approved"

    # 7. file_exists: test -f|-s <safe_rel_path>
    if cmd == "test":
        if len(argv) == 3 and argv[1] in ("-f", "-s") and _is_safe_rel_arg(argv[2]):
            return True, "file_exists"
        return False, "test: only `test -f|-s <rel_path>` is approved"

    return False, f"{cmd}: not an approved host verification profile"


def evaluate_plan_execution_gate(plan: dict[str, Any]) -> dict[str, Any]:
    """Validate EVERY criterion and milestone check against strict host-registered verification profiles."""
    if isinstance(plan, dict) and ("climb" in plan or plan.get("schema_version") == "0.7"):
        import nestra_run as nr
        try:
            nr.normalize_and_validate_plan(plan)
        except (ValueError, KeyError, TypeError, IndexError):
            return {"execution_gate": "manual_review_required", "reason": "Review this profile on the Mac."}
        return {"execution_gate": "ready", "reason": "Frozen host profile. Rechecked at approval and launch."}
    criteria = plan.get("criteria") if isinstance(plan, dict) else None
    if not isinstance(criteria, list) or not criteria:
        return {"execution_gate": "manual_review_required", "reason": "No verification criteria defined."}
    unapproved: list[str] = []
    profiles: list[str] = []

    def _inspect(label: str, argv: Any) -> None:
        ok, detail = validate_verification_argv(argv)
        if not ok:
            cmd_head = argv[0] if isinstance(argv, list) and argv and isinstance(argv[0], str) else "invalid"
            unapproved.append(f"{label}: {cmd_head}")
        elif detail not in profiles:
            profiles.append(detail)

    for c in criteria:
        if isinstance(c, dict):
            _inspect(str(c.get("id") or "?"), c.get("check"))

    milestones = plan.get("milestones") if isinstance(plan, dict) else None
    if isinstance(milestones, list):
        for m in milestones:
            if isinstance(m, dict) and m.get("check") is not None:
                _inspect(str(m.get("id") or "?"), m.get("check"))

    if unapproved:
        return {
            "execution_gate": "manual_review_required",
            "reason": f"Custom verification checks require Mac review before mobile launch ({', '.join(unapproved[:3])}).",
        }
    prof_text = ", ".join(profiles) if profiles else "approved profile"
    return {
        "execution_gate": "ready",
        "reason": f"Approved host verification profile ({prof_text}) in isolated worktree.",
    }


def check_behavioral_unittest_executed(argv: list[str], stdout: str, stderr: str) -> tuple[bool, str]:
    """Enforce RED -> GREEN on behavioral `python -m unittest` checks: require >= 1 real passing test (not skipped/xfail)."""
    if len(argv) < 3 or argv[0] not in ("python3", "python") or argv[1] != "-m" or argv[2] != "unittest":
        return True, ""
    err_text = stderr or ""
    combined = f"{err_text}\n{stdout or ''}"
    m = re.search(r"Ran\s+(\d+)\s+tests?\s+in\b", combined)
    if not m:
        return False, "behavioral_unittest_unparseable_summary"
    ran = int(m.group(1))
    if ran <= 0:
        return False, "behavioral_unittest_zero_executed_tests"
    sk = re.search(r"skipped=(\d+)", combined)
    skipped = int(sk.group(1)) if sk else 0
    xf = re.search(r"expected failures=(\d+)", combined)
    xfails = int(xf.group(1)) if xf else 0
    if ran - skipped - xfails >= 1:
        return True, ""
    # Handle setUpClass/setUpModule SkipTest where `skipped` counts class-level skips outside `ran`.
    if "-v" in argv or "--verbose" in argv:
        if re.search(r"\.\.\.\s+ok\s*$", err_text, flags=re.M):
            return True, ""
        return False, "behavioral_unittest_no_real_passing_tests"
    head = err_text.split("----------------------------------------------------------------------", 1)[0]
    progress_lines = [ln.strip() for ln in head.splitlines() if ln.strip() and re.fullmatch(r"[.sFxEu]+", ln.strip())]
    if any("." in ln for ln in progress_lines):
        return True, ""
    return False, "behavioral_unittest_no_real_passing_tests"


class GitReadOnlyInspector:
    """Read-only Git-object repository inspector pinned strictly to `HEAD`.

    Never reads untracked working-tree files, symlinks, submodules, binaries, or sensitive files.
    Enforces strict operation and byte caps and redacts every returned byte with `RedactionGuard`.
    """

    def __init__(
        self,
        repo_path: Path,
        guard: ns.RedactionGuard,
        *,
        commit: str | None = None,
        max_ops: int = MAX_TOTAL_OPS,
        max_bytes: int = MAX_TOOL_BYTES,
    ) -> None:
        na.reject_symlink_chain(repo_path, label="repository")
        root = repo_path.resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"repository missing: {root}")
        self.root = root
        self.guard = guard
        self.max_ops = max(1, int(max_ops))
        self.max_bytes = max(1024, int(max_bytes))
        self.ops_used = 0
        self.bytes_used = 0
        self.verified_spans: list[dict[str, Any]] = []

        if commit is not None and not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", commit):
            raise ValueError("invalid pinned revision")
        rev = subprocess.run(
            ["git", "--no-optional-locks", "--no-replace-objects", "rev-parse", "--verify", (commit or "HEAD") + "^{commit}"],
            cwd=str(self.root), capture_output=True, text=True, timeout=3, check=False,
        )
        sha = rev.stdout.strip()
        if rev.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", sha):
            raise ValueError("git HEAD unavailable")
        self.commit = sha

        # Index regular tracked blobs ONCE at the pinned commit (excluding symlinks 120000 and submodules 160000).
        ls_proc = subprocess.run(
            ["git", "-c", "core.quotePath=false", "--no-optional-locks", "--no-replace-objects", "ls-tree", "-r", "--full-tree", self.commit],
            cwd=str(self.root), capture_output=True, text=True, timeout=4, check=False,
        )
        allowed: list[str] = []
        if ls_proc.returncode == 0:
            for line in ls_proc.stdout.splitlines():
                meta, sep, rel = line.partition("\t")
                if not sep:
                    continue
                parts = meta.split()
                if len(parts) < 2:
                    continue
                mode, obj_type = parts[0], parts[1]
                if obj_type != "blob" or mode not in ("100644", "100755"):
                    continue
                if is_sensitive_repo_path(rel):
                    continue
                allowed.append(rel)
        self._allowed_files = sorted(allowed)
        self._allowed_set = set(self._allowed_files)

    def _consume_budget(self, payload: dict[str, Any]) -> dict[str, Any]:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if self.bytes_used + len(raw) > self.max_bytes:
            return {"ok": False, "error": "byte_budget_exceeded"}
        self.bytes_used += len(raw)
        return payload

    def list_files(self, *, prefix: str = "", limit: int = 80) -> dict[str, Any]:
        norm_pref = (prefix or "").replace("\\", "/").lstrip("/")
        cap = max(1, min(int(limit or 80), 120))
        matched = [p for p in self._allowed_files if not norm_pref or p.startswith(norm_pref)]
        return self._consume_budget({
            "ok": True,
            "op": "list_files",
            "commit": self.commit[:12],
            "total": len(matched),
            "files": [self.guard.scrub_text(p) for p in matched[:cap]],
        })

    def recent_commits(self, *, limit: int = 10) -> dict[str, Any]:
        cap = max(1, min(int(limit or 10), 20))
        proc = subprocess.run(
            ["git", "--no-optional-locks", "--no-replace-objects", "log", "-n", str(cap), "--oneline", self.commit],
            cwd=str(self.root), capture_output=True, text=True, timeout=3, check=False,
        )
        lines = [self.guard.scrub_text(ln.strip()) for ln in proc.stdout.splitlines() if ln.strip()] if proc.returncode == 0 else []
        return self._consume_budget({"ok": True, "op": "recent_commits", "commits": lines[:cap]})

    def search(self, *, query: str, path_prefix: str = "", limit: int = 15) -> dict[str, Any]:
        q = (query or "").strip()
        if not q or len(q) > 120:
            return {"ok": False, "op": "search", "error": "invalid_query"}
        cap = max(1, min(int(limit or 15), 25))
        norm_pref = (path_prefix or "").replace("\\", "/").lstrip("/")
        cmd = ["git", "-c", "core.quotePath=false", "--no-optional-locks", "--no-replace-objects", "grep", "-n", "-I", "-F", "-m", "5", "-e", q, self.commit]
        if norm_pref and not norm_pref.startswith("-") and ".." not in norm_pref.split("/"):
            cmd.extend(["--", norm_pref])
        proc = subprocess.run(cmd, cwd=str(self.root), capture_output=True, text=True, timeout=4, check=False)
        hits: list[dict[str, Any]] = []
        prefix_tag = f"{self.commit}:"
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if not line.startswith(prefix_tag):
                    continue
                rest = line[len(prefix_tag):]
                parts = rest.split(":", 2)
                if len(parts) != 3:
                    continue
                rel, lno_s, snippet = parts
                if rel not in self._allowed_set:
                    continue
                try:
                    lno = int(lno_s)
                except ValueError:
                    continue
                hits.append({
                    "file": self.guard.scrub_text(rel),
                    "line": lno,
                    "snippet": self.guard.scrub_text(snippet.strip())[:200],
                })
                if len(hits) >= cap:
                    break
        return self._consume_budget({
            "ok": True,
            "op": "search",
            "query": self.guard.scrub_text(q),
            "hits": hits,
        })

    def read_lines(self, *, path: str, start_line: int = 1, end_line: int = 80) -> dict[str, Any]:
        rel = (path or "").replace("\\", "/").lstrip("/")
        if rel not in self._allowed_set:
            return {"ok": False, "op": "read_lines", "error": "file_not_found_or_forbidden"}
        s_line = max(1, int(start_line or 1))
        e_line = max(s_line, min(int(end_line or (s_line + 79)), s_line + MAX_READ_LINES - 1))
        proc = subprocess.run(
            ["git", "-c", "core.quotePath=false", "--no-optional-locks", "--no-replace-objects", "show", f"{self.commit}:{rel}"],
            cwd=str(self.root), capture_output=True, timeout=4, check=False,
        )
        if proc.returncode != 0:
            return {"ok": False, "op": "read_lines", "error": "git_show_failed"}
        raw_bytes = proc.stdout
        if len(raw_bytes) > 512_000 or b"\x00" in raw_bytes[:4096]:
            return {"ok": False, "op": "read_lines", "error": "binary_or_oversized_file"}
        all_lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
        if not all_lines or s_line > len(all_lines):
            return {
                "ok": False,
                "op": "read_lines",
                "error": "line_range_out_of_bounds",
                "total_lines": len(all_lines),
            }
        chunk = all_lines[s_line - 1 : e_line]
        actual_end = s_line + len(chunk) - 1
        numbered = "\n".join(f"{s_line + idx}: {self.guard.scrub_text(ln)}" for idx, ln in enumerate(chunk))
        scrubbed_rel = self.guard.scrub_text(rel)
        self.verified_spans.append({"file": scrubbed_rel, "start_line": s_line, "end_line": actual_end})
        return self._consume_budget({
            "ok": True,
            "op": "read_lines",
            "file": scrubbed_rel,
            "start_line": s_line,
            "end_line": actual_end,
            "total_lines": len(all_lines),
            "content": numbered[:6000],
        })

    def execute_call(
        self,
        call: dict[str, Any],
        *,
        emit_activity: Callable[[str], None] | None = None,
        polish: bool = True,
    ) -> dict[str, Any]:
        if self.ops_used >= self.max_ops:
            return {"ok": False, "error": "op_budget_exceeded"}
        if not isinstance(call, dict):
            return {"ok": False, "error": "invalid_tool_call"}
        op = str(call.get("op") or call.get("tool") or "").strip().lower()
        self.ops_used += 1

        if op == "list_files":
            pref = str(call.get("prefix") or "")
            if emit_activity:
                lbl = f"Sprawdzam pliki: {pref}" if (polish and pref) else ("Sprawdzam strukturę repo" if polish else (f"Listing files: {pref}" if pref else "Listing repository files"))
                emit_activity(self.guard.scrub_text(lbl))
            return self.list_files(prefix=pref, limit=_safe_int(call.get("limit"), 80))

        if op == "recent_commits":
            if emit_activity:
                emit_activity("Sprawdzam ostatnie commity" if polish else "Checking recent commits")
            return self.recent_commits(limit=_safe_int(call.get("limit"), 10))

        if op == "search":
            q = str(call.get("query") or "")
            if emit_activity:
                safe_q = self.guard.scrub_text(q)[:48]
                emit_activity(f"Szukam w repo: {safe_q}" if polish else f"Searching repo: {safe_q}")
            return self.search(
                query=q,
                path_prefix=str(call.get("path_prefix") or ""),
                limit=_safe_int(call.get("limit"), 15),
            )

        if op == "read_lines":
            rel = str(call.get("path") or "")
            s_l = _safe_int(call.get("start_line"), 1)
            e_l = _safe_int(call.get("end_line"), s_l + 79)
            if emit_activity:
                safe_name = self.guard.scrub_text(Path(rel).name or rel)[:48]
                emit_activity(f"Czytam {safe_name}:{s_l}-{e_l}" if polish else f"Reading {safe_name}:{s_l}-{e_l}")
            return self.read_lines(path=rel, start_line=s_l, end_line=e_l)

        return {"ok": False, "error": f"unsupported_op:{op}"}


def classify_owner_confirmation(message: str, *, has_pending: bool) -> str:
    """Classify an owner turn against an active pending_action BEFORE running code inspection.

    Returns: `"negotiate" | "confirm" | "decline" | "none"`.
    """
    text = (message or "").strip()
    if not text:
        return "none"
    if is_negated_request(text):
        return "decline" if has_pending else "none"
    # A quoted button label is feedback, even if the sentence starts with "OK".
    # Keep separate, explicit commands outside the quotation actionable.
    instruction = _LITERAL_TEXT_RE.sub(" … ", text)
    if _NEGOTIATE_INTENT_RE.search(instruction):
        if "?" not in instruction or "$nestra" in instruction.lower():
            return "negotiate"
    if instruction != text:
        return "none"
    if not has_pending:
        return "none"
    # Short or direct confirmation while a pending_action is active.
    if _AFFIRMATIVE_RE.match(text) and len(text) <= 180 and "?" not in text:
        return "confirm"
    return "none"


def parse_agent_envelope(raw_text: str) -> dict[str, Any]:
    """Parse an optional structured agent JSON envelope; fall back cleanly to plain text."""
    text = (raw_text or "").strip()
    if not text:
        return {"reply": "", "tool_calls": [], "host_action": None, "pending_action": None, "suggested_actions": []}

    parsed: dict[str, Any] | None = None
    # Support pure JSON or fenced ```json ... ``` envelope when the entire output is an envelope.
    fenced = re.fullmatch(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.S)
    cand = fenced.group(1) if fenced else (text if text.startswith("{") and text.endswith("}") else None)
    if cand:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict) and any(k in obj for k in ("tool_calls", "reply", "host_action", "suggested_actions", "pending_action")):
                parsed = obj
        except json.JSONDecodeError:
            parsed = None

    if parsed is None:
        return {"reply": text, "tool_calls": [], "host_action": None, "pending_action": None, "suggested_actions": []}

    tool_calls = parsed.get("tool_calls")
    if not isinstance(tool_calls, list):
        tool_calls = []
    tool_calls = [tc for tc in tool_calls if isinstance(tc, dict)][:MAX_FIRST_BATCH_OPS]

    raw_host_action = parsed.get("host_action")
    host_action = raw_host_action if raw_host_action in (
        "draft_plan", "negotiate_and_plan", "list_projects", "list_ideas", "project_status", "plan_status",
    ) else None

    raw_pending = parsed.get("pending_action")
    pending_action: dict[str, Any] | None = None
    if isinstance(raw_pending, dict) and raw_pending.get("kind") in ("draft_plan", "negotiate_and_plan", "save_idea"):
        summary = " ".join(str(raw_pending.get("summary") or "").split())[:240]
        if summary:
            pending_action = {
                "kind": str(raw_pending["kind"]),
                "summary": summary,
            }

    raw_suggested = parsed.get("suggested_actions")
    suggested_actions: list[dict[str, str]] = []
    if isinstance(raw_suggested, list):
        seen_kinds: set[str] = set()
        for item in raw_suggested:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "").strip()
            label = " ".join(str(item.get("label") or "").split())[:64]
            if kind in ("draft_plan", "negotiate_and_plan", "open_work") and label and kind not in seen_kinds:
                seen_kinds.add(kind)
                suggested_actions.append({"kind": kind, "label": label})
            if len(suggested_actions) >= 2:
                break

    reply = str(parsed.get("reply") or "").strip()
    return {
        "reply": reply,
        "tool_calls": tool_calls,
        "host_action": host_action,
        "pending_action": pending_action,
        "suggested_actions": suggested_actions,
    }


def _extract_json_block(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    cand = fenced.group(1) if fenced else text
    start = cand.find("{")
    end = cand.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(cand[start : end + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


# Keep the original callback interface for standalone users.
def run_mobile_negotiate(*, invoke_partner, build_canonical_plan, **kwargs) -> dict[str, Any]:
    return coordinate_mobile_negotiation(
        invoke_partner=lambda name, stage, prompt, limit: invoke_partner(name, stage, prompt),
        build_canonical_plan=lambda vision, limit: build_canonical_plan(vision),
        **kwargs,
    )


_FAILURE_LABELS = {
    "timeout": ("przekroczono limit czasu", "time limit exceeded"),
    "quota": ("osiągnięto limit dostawcy", "provider limit reached"),
    "empty_response": ("brak treści odpowiedzi", "empty response"),
    "invalid_response": ("niepoprawny format odpowiedzi", "invalid response format"),
    "process_error": ("błąd procesu na Macu", "process error on the Mac"),
    "missing_binary": ("brakuje programu na Macu", "missing program on the Mac"),
    "disabled": ("modele są wyłączone na Macu", "models disabled on the Mac"),
    "recursion_guard": ("zablokowano zagnieżdżone wywołanie", "nested invocation blocked"),
    "budget_exhausted": ("wykorzystano budżet negocjacji", "negotiation budget exhausted"),
    "unavailable": ("brak odpowiedzi, przyczyna nieznana", "no response, reason unknown"),
    "stale_context": ("zmienił się projekt lub wygasł zapis", "project changed or saved progress expired"),
}


def explain_failure(detail: dict[str, Any], polish: bool) -> str:
    name = {"planner": "Plan", "neon": "Neon", "astra": "Astra"}.get(detail["partner"], "Nestra")
    reason = _FAILURE_LABELS[detail["reason"]][0 if polish else 1]
    elapsed = detail["elapsed_s"]
    limit = detail["limit_s"]
    attempt = "próba" if polish else "attempt"
    timing = f"{elapsed:g} s / {limit:g} s" if elapsed >= 1 else f"limit {limit:g} s"
    return f"{name} · {detail['stage'].upper()} — {reason} ({timing}, {attempt} {detail['attempt']})."


def coordinate_mobile_negotiation(
    *,
    topic: str,
    conversation_json: str,
    repo_evidence: str,
    invoke_partner: Callable[[str, str, str, float | None], tuple[str | None, str]],
    build_canonical_plan: Callable[[str, float | None], tuple[dict[str, Any] | None, str]],
    emit_activity: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    budget_s: float | None = None,
    polish: bool = True,
    saved: dict[str, Any] | None = None,
    checkpoint: Callable[[dict[str, Any]], None] | None = None,
    reconcile: Callable | None = None,
) -> dict[str, Any]:
    """One bounded attempt, including synthesis and retries. Only the coordinator writes progress."""
    if budget_s is None:
        budget_s = configured_seconds("NESTRA_NEGOTIATE_BUDGET_S") or None
    deadline = time.monotonic() + budget_s if budget_s is not None else math.inf
    results = dict(saved or {})
    diagnostics: list[dict[str, Any]] = []
    calls = retries = 0
    stage = "r0"

    def check_cancel() -> None:
        if cancel_check and cancel_check():
            raise InterruptedError("cancelled")

    def emit(pl: str, en: str) -> None:
        if emit_activity:
            emit_activity(pl if polish else en)

    def finish(consensus, message, neon, astra, *, vetoes=None, draft=None, resumable=False):
        check_cancel()
        return dict(consensus=consensus, summary=message, neon_verdict=neon, astra_verdict=astra,
                    vetoes=vetoes or [], draft=draft, calls_used=calls, stage=stage,
                    diagnostics=diagnostics, resumable=resumable, resumed=saved is not None)

    def attempt(name, prompt, limit):
        check_cancel()
        start = time.monotonic()
        try:
            if name == "planner":
                value, status = build_canonical_plan(prompt, limit)
            else:
                value, status = invoke_partner(name, "negotiate_" + stage, prompt, limit)
        except InterruptedError:
            raise
        except (TimeoutError, subprocess.TimeoutExpired):
            value, status = None, "timeout"
        except (OSError, subprocess.SubprocessError):
            value, status = None, "process_error"
        elapsed = time.monotonic() - start
        if status == "cancelled":
            raise InterruptedError("cancelled")
        if status == "llm":
            if not value or (isinstance(value, str) and not value.strip()):
                status = "empty_response"
            elif stage == "r2":
                vote = _extract_json_block(value)
                if not vote or vote.get("verdict") not in ("APPROVE", "VETO"):
                    status = "invalid_response"
                else:
                    # Keep only a structured decision and a short owner-facing explanation.
                    value = {k: str(vote.get(k) or "")[:240] for k in ("verdict", "plan_sha256", "summary", "veto_reason")}
            elif name != "planner":
                value = value.strip()[:2500]
        return value, status, round(elapsed, 2)

    def run_stage(prompts):
        nonlocal calls, retries
        check_cancel()
        missing = {n: p for n, p in prompts.items() if stage + ":" + n not in results}
        if not missing:
            return None
        failures = {}
        # Each partner owns a rolling silence clock. Only an explicit total budget is shared.
        for number in (1, 2):
            check_cancel()
            left = deadline - time.monotonic()
            limit = left if budget_s is not None else None
            if left <= 0 or calls + len(missing) > MAX_NEGOTIATE_CALLS:
                break
            if number == 2:
                for name in missing:
                    emit(f"Ponawiam {stage.upper()} · {name.title()}…", f"Retrying {stage.upper()} · {name.title()}…")
                retries += len(missing)
            calls += len(missing)
            with ThreadPoolExecutor(max_workers=len(missing)) as pool:
                tasks = {pool.submit(attempt, name, prompt, limit): name for name, prompt in missing.items()}
                for future in as_completed(tasks):
                    name = tasks[future]
                    value, status, elapsed = future.result()
                    check_cancel()
                    if time.monotonic() >= deadline:
                        status = "budget_exhausted"
                    if status == "llm":
                        results[stage + ":" + name] = value
                        failures.pop(name, None)
                        if checkpoint:
                            checkpoint(results)
                    else:
                        detail = dict(partner=name, stage=stage, attempt=number, elapsed_s=elapsed,
                                      limit_s=round(limit if limit is not None else idle_window(), 2), reason=status if status in _FAILURE_LABELS else "unavailable")
                        failures[name] = detail
                        diagnostics.append(detail)
            # Retry a transient failure once, never a veto, quota or configuration error.
            retry = [n for n, d in failures.items() if d["reason"] in ("timeout", "empty_response", "invalid_response")]
            missing = {n: prompts[n] for n in retry[:2 - retries]}
            if not missing:
                break

        if time.monotonic() >= deadline or (not failures and any(stage + ":" + n not in results for n in prompts)):
            if not diagnostics or diagnostics[-1]["reason"] != "budget_exhausted":
                diagnostics.append(dict(partner=next(iter(prompts)), reason="budget_exhausted", stage=stage,
                                        attempt=1, elapsed_s=round(budget_s, 2), limit_s=budget_s))
            return finish("veto", explain_failure(diagnostics[-1], polish), "timeout", "timeout",
                          vetoes=["budget_exhausted"], resumable=True)
        if failures:
            message = "\n".join(explain_failure(d, polish) for d in failures.values())
            if stage == "plan":
                return finish("veto", message, "plan_failed", "plan_failed",
                              vetoes=["canonical_plan_failed"], resumable=True)
            return finish("single_model" if len(failures) == 1 else "unavailable", message,
                          failures.get("neon", {}).get("reason", "ok"),
                          failures.get("astra", {}).get("reason", "ok"), resumable=True)
        return None

    check_cancel()
    if saved is not None:
        emit("Wznawiam negocjacje z zapisu…", "Resuming saved negotiation…")
    partners = ("neon", "astra")
    if any("r0:" + name not in results for name in partners):
        emit("NEGOTIATE R0: niezależne propozycje…", "NEGOTIATE R0: independent proposals…")
    failure = run_stage({name: (
        f"You are {name.title()} in Nestra NEGOTIATE Round 0 (read-only). Propose a concise, concrete architecture & scope "
        "for the owner's request based ONLY on the quoted conversation and verified repository evidence. "
        "State key risks and non-goals in max 10 short lines.\n"
        f"OWNER TOPIC: {topic}\nCONVERSATION: {conversation_json}\nREPO EVIDENCE:\n{repo_evidence[:6000]}\n"
    ) for name in partners})
    if failure:
        return failure

    stage = "r1"
    if any("r1:" + name not in results for name in partners):
        emit("NEGOTIATE R1: konfrontacja propozycji…", "NEGOTIATE R1: cross-review…")
    failure = run_stage({name: (
        f"You are {name.title()} in Nestra NEGOTIATE Round 1. Review {other.title()}'s independent proposal. "
        "Respond concisely with ADOPT / DEFEND / VETO (only P1 blockers) / COUNTER-OFFER.\n"
        f"YOUR R0:\n{results['r0:' + name]}\n\n{other.upper()} R0:\n{results['r0:' + other]}\n"
    ) for name, other in (("astra", "neon"), ("neon", "astra"))})
    if failure:
        return failure

    stage = "plan"
    if "plan:planner" not in results:
        emit("Tworzę wspólny plan…", "Drafting a joint plan…")
    vision = (
        f"Synthesize the agreed Neon x Astra architecture for: {' '.join(topic.split())[:550]}\n"
        f"NEON R1:\n{results['r1:neon'][:850]}\nASTRA R1:\n{results['r1:astra'][:850]}\n"
    )
    failure = run_stage({"planner": vision})
    if failure:
        return failure

    draft = results["plan:planner"]
    review_context = ""
    if reconcile:
        import nestra_revision as revision

        def request(prompt, *, reserve=2):
            nonlocal calls
            check_cancel()
            left = deadline - time.monotonic()
            # Charge the impact assessment to the same budget, reserving both votes.
            if left <= 0 or calls + 1 + reserve > MAX_NEGOTIATE_CALLS:
                raise revision.Conflict("budget")
            calls += 1
            reply, status = invoke_partner("astra", "negotiate_impact", prompt, left if budget_s else None)
            check_cancel()
            if time.monotonic() >= deadline:
                raise revision.Conflict("budget")
            if status != "llm" or not reply:
                raise revision.Conflict("response")
            return reply

        try:
            draft, review_context = reconcile(results, request)
        except revision.Conflict as exc:
            detail = revision.explanation(str(exc), polish)
            note = ("Zachowałem plan. Wznów sprawdzanie." if polish else "Plan saved. Resume the review.")
            return finish("unavailable", detail + " " + note, "pending", "pending",
                          vetoes=["revision_conflict"], resumable=True)
        if review_context:
            emit("Ponownie sprawdzam plan", "Reviewing updated plan")
        if checkpoint:
            checkpoint(results)
    plan_sha = draft["plan_sha256"]
    plan_json = json.dumps(draft["plan"], ensure_ascii=False)
    stage = "r2"
    emit("NEGOTIATE R2: głosowanie nad planem…", "NEGOTIATE R2: independent sign-off…")
    failure = run_stage({name: (
        f"You are {name.title()} in Nestra NEGOTIATE Round 2 Final Sign-Off. Review this COMPLETE canonical plan bound to "
        f"plan_sha256={plan_sha}. Output JSON ONLY: "
        '{"verdict": "APPROVE" | "VETO", "plan_sha256": "<exact_hash>", "summary": "<1-2 concise lines>", "veto_reason": "<if VETO else empty>"}.\n'
        f"{review_context}CANONICAL PLAN:\n{plan_json}\n"
    ) for name in partners})
    votes, vetoes, summaries = [], [], []
    for name in partners:
        vote = results.get("r2:" + name)
        if not vote:
            votes.append("UNAVAILABLE")
            continue
        if vote["verdict"] != "APPROVE" or vote["plan_sha256"] != plan_sha:
            reason = "plan_sha256_mismatch" if vote["plan_sha256"] != plan_sha else vote["veto_reason"] or "partner_veto"
            vetoes.append(f"{name.title()}: {reason}")
            votes.append("VETO")
        else:
            votes.append("APPROVE")
            if vote["summary"]:
                summaries.append(f"- **{name.title()}:** {vote['summary'][:220]}")
    if vetoes:
        header = "Rozbieżność w negocjacjach (VETO)" if polish else "Negotiation veto"
        return finish("veto", "\n".join([header, *vetoes]), *votes, vetoes=vetoes)
    if failure:
        return failure
    if reconcile:
        # A first change can arrive while the final votes are in flight. One
        # remaining call can assess it, but votes never carry to a different plan.
        try:
            last, _ = reconcile(results, lambda prompt: request(prompt, reserve=0), late=True)
            if checkpoint:
                checkpoint(results)
            if last["plan_sha256"] != plan_sha:
                raise revision.Conflict("revote")
            draft = last
        except revision.Conflict as exc:
            detail = revision.explanation(str(exc), polish)
            note = ("Zachowałem plan. Wznów sprawdzanie." if polish else "Plan saved. Resume the review.")
            return finish("unavailable", detail + " " + note, "pending", "pending",
                          vetoes=["revision_moved" if str(exc) in ("moved", "revote") else "revision_conflict"],
                          resumable=True)
    header = "**Konsensus Neon × Astra (APPROVE)**" if polish else "**Neon × Astra consensus (APPROVE)**"
    goal = f"- **{'Cel' if polish else 'Goal'}:** {draft['plan']['goal']}"
    return finish("approved", "\n".join([header, goal, *summaries]), *votes, draft=draft)
