#!/usr/bin/env python3
"""Nestra v0.21.0 — Git-Object Read-Only Agent Tools, Strict Verification Profiles,
Structured Conversational Actions & Host-Side Dual-Model NEGOTIATE Coordinator.

Zero third-party dependencies (Python 3.9+ stdlib).
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import nestra_auth as na
import nestra_secrets as ns

MAX_TOOL_ROUNDS = 2
MAX_FIRST_BATCH_OPS = 6
MAX_TOTAL_OPS = 8
MAX_TOOL_BYTES = 32 * 1024
MAX_READ_LINES = 120
DEFAULT_NEGOTIATE_BUDGET_S = 300.0
MAX_NEGOTIATE_CALLS = 7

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
_NEGOTIATE_INTENT_RE = re.compile(
    r"(niech\s+nestra\s+to\s+rozkmin\w*|rozkmin\w*\s+(?:to\s+)?(?:z\s+)?nestr\w*|niech\s+agenci\s+to\s+rozkmin\w*|"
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

        rev = subprocess.run(
            ["git", "--no-optional-locks", "rev-parse", "HEAD"],
            cwd=str(self.root), capture_output=True, text=True, timeout=3, check=False,
        )
        sha = rev.stdout.strip()
        if rev.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", sha):
            raise ValueError("git HEAD unavailable")
        self.commit = sha

        # Index regular tracked blobs ONCE at the pinned commit (excluding symlinks 120000 and submodules 160000).
        ls_proc = subprocess.run(
            ["git", "-c", "core.quotePath=false", "--no-optional-locks", "ls-tree", "-r", "--full-tree", self.commit],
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
            ["git", "--no-optional-locks", "log", "-n", str(cap), "--oneline", self.commit],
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
        cmd = ["git", "-c", "core.quotePath=false", "--no-optional-locks", "grep", "-n", "-I", "-F", "-m", "5", "-e", q, self.commit]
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
            ["git", "-c", "core.quotePath=false", "--no-optional-locks", "show", f"{self.commit}:{rel}"],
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
    if _NEGOTIATE_INTENT_RE.search(text):
        if "?" not in text or "$nestra" in text.lower():
            return "negotiate"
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
    host_action = raw_host_action if raw_host_action in ("draft_plan", "negotiate_and_plan") else None

    raw_pending = parsed.get("pending_action")
    pending_action: dict[str, Any] | None = None
    if isinstance(raw_pending, dict) and raw_pending.get("kind") in ("draft_plan", "negotiate_and_plan"):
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


def run_mobile_negotiate(
    *,
    topic: str,
    conversation_json: str,
    repo_evidence: str,
    invoke_partner: Callable[[str, str, str], tuple[str | None, str]],
    build_canonical_plan: Callable[[str], tuple[dict[str, Any] | None, str]],
    emit_activity: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    budget_s: float = DEFAULT_NEGOTIATE_BUDGET_S,
    polish: bool = True,
) -> dict[str, Any]:
    """Run bounded host-side Neon x Astra NEGOTIATE (R0 parallel -> R1 cross-offer -> R2 dual sign-off on plan_sha256).

    `invoke_partner(partner_name, stage, prompt) -> (text, status)` runs Neon or Astra in read-only mode.
    Returns dict with:
      - `consensus`: `"approved" | "veto" | "single_model" | "unavailable"`
      - `summary`: concise owner-facing summary
      - `neon_verdict`, `astra_verdict`
      - `vetoes`: list[str]
      - `draft`: canonical draft dict if consensus == "approved", else None
      - `calls_used`: int
    """
    t0 = time.monotonic()
    calls_used = 0

    def _stopped() -> bool:
        return bool(cancel_check and cancel_check())

    def _budget_left() -> bool:
        return (time.monotonic() - t0) < budget_s and calls_used < MAX_NEGOTIATE_CALLS

    def _emit(pl_txt: str, en_txt: str) -> None:
        if emit_activity:
            emit_activity(pl_txt if polish else en_txt)

    if _stopped():
        raise InterruptedError("cancelled")

    # Round 0: Parallel independent Neon & Astra proposals
    _emit("NEGOTIATE R0: Neon i Astra tworzą niezależne propozycje…", "NEGOTIATE R0: Neon & Astra drafting independent proposals…")
    def _r0_prompt(partner: str) -> str:
        return (
            f"You are {partner} in Nestra NEGOTIATE Round 0 (read-only). Propose a concise, concrete architecture & scope "
            "for the owner's request based ONLY on the quoted conversation and verified repository evidence. "
            "State key risks and non-goals in max 10 short lines.\n"
            f"OWNER TOPIC: {topic}\nCONVERSATION: {conversation_json}\nREPO EVIDENCE:\n{repo_evidence[:6000]}\n"
        )
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_neon = pool.submit(invoke_partner, "neon", "negotiate_r0", _r0_prompt("Neon"))
        f_astra = pool.submit(invoke_partner, "astra", "negotiate_r0", _r0_prompt("Astra"))
        neon_r0, neon_st = f_neon.result()
        astra_r0, astra_st = f_astra.result()
    calls_used += 2

    if _stopped():
        raise InterruptedError("cancelled")

    neon_ok = neon_st == "llm" and bool((neon_r0 or "").strip())
    astra_ok = astra_st == "llm" and bool((astra_r0 or "").strip())
    if not neon_ok and not astra_ok:
        return {
            "consensus": "unavailable",
            "summary": "Oba modele (Neon i Astra) są obecnie niedostępne — nie udało się przeprowadzić NEGOTIATE." if polish else "Both Neon and Astra are currently unavailable.",
            "neon_verdict": "unavailable",
            "astra_verdict": "unavailable",
            "vetoes": [],
            "draft": None,
            "calls_used": calls_used,
        }
    if not neon_ok or not astra_ok:
        avail = "Neon" if neon_ok else "Astra"
        missing = "Astra" if neon_ok else "Neon"
        avail_text = (neon_r0 if neon_ok else astra_r0) or ""
        return {
            "consensus": "single_model",
            "summary": (
                f"Brak pełnego konsensusu — partner **{missing}** jest niedostępny. Propozycja **{avail}**:\n\n{avail_text[:1200]}"
                if polish
                else f"No dual consensus — partner **{missing}** is unavailable. **{avail}** proposal:\n\n{avail_text[:1200]}"
            ),
            "neon_verdict": "single_model" if neon_ok else "unavailable",
            "astra_verdict": "single_model" if astra_ok else "unavailable",
            "vetoes": [],
            "draft": None,
            "calls_used": calls_used,
        }

    if not _budget_left():
        return {
            "consensus": "veto",
            "summary": "Przekroczono budżet czasu NEGOTIATE przed rundą 1." if polish else "NEGOTIATE time budget exhausted before Round 1.",
            "neon_verdict": "timeout",
            "astra_verdict": "timeout",
            "vetoes": ["budget_exhausted"],
            "draft": None,
            "calls_used": calls_used,
        }

    # Round 1: Parallel Cross-Offer / Veto resolution
    _emit("NEGOTIATE R1: Neon × Astra konfrontują propozycje…", "NEGOTIATE R1: Neon × Astra cross-reviewing proposals…")
    r1_prompt_neon = (
        "You are Neon in Nestra NEGOTIATE Round 1. Review Astra's independent proposal. "
        "Respond concisely with ADOPT / DEFEND / VETO (only P1 blockers) / COUNTER-OFFER.\n"
        f"YOUR R0:\n{neon_r0[:2500]}\n\nASTRA R0:\n{astra_r0[:2500]}\n"
    )
    r1_prompt_astra = (
        "You are Astra in Nestra NEGOTIATE Round 1. Review Neon's independent proposal. "
        "Respond concisely with ADOPT / DEFEND / VETO (only P1 blockers) / COUNTER-OFFER.\n"
        f"YOUR R0:\n{astra_r0[:2500]}\n\nNEON R0:\n{neon_r0[:2500]}\n"
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_n1 = pool.submit(invoke_partner, "neon", "negotiate_r1", r1_prompt_neon)
        f_a1 = pool.submit(invoke_partner, "astra", "negotiate_r1", r1_prompt_astra)
        neon_r1, n1_st = f_n1.result()
        astra_r1, a1_st = f_a1.result()
    calls_used += 2

    if _stopped():
        raise InterruptedError("cancelled")
    if n1_st != "llm" or a1_st != "llm":
        return {
            "consensus": "single_model",
            "summary": "Partner przerwał w trakcie Rundy 1 NEGOTIATE — brak pełnego konsensusu." if polish else "A partner dropped during NEGOTIATE Round 1 — no full consensus.",
            "neon_verdict": "ok" if n1_st == "llm" else "unavailable",
            "astra_verdict": "ok" if a1_st == "llm" else "unavailable",
            "vetoes": [],
            "draft": None,
            "calls_used": calls_used,
        }
    if not _budget_left():
        return {
            "consensus": "veto",
            "summary": "Przekroczono budżet czasu NEGOTIATE po Rundzie 1." if polish else "NEGOTIATE time budget exhausted after Round 1.",
            "neon_verdict": "timeout",
            "astra_verdict": "timeout",
            "vetoes": ["budget_exhausted"],
            "draft": None,
            "calls_used": calls_used,
        }

    # Round 2: Build ONE canonical plan and obtain TWO independent APPROVE/VETO votes bound to identical plan_sha256!
    _emit("NEGOTIATE R2: buduję kanoniczny plan do obustronnego sign-off…", "NEGOTIATE R2: building canonical plan for dual sign-off…")
    topic_short = " ".join((topic or "").split())[:550]
    synthesis_vision = (
        f"Synthesize the agreed Neon x Astra architecture for: {topic_short}\n"
        f"NEON R1:\n{(neon_r1 or '')[:850]}\nASTRA R1:\n{(astra_r1 or '')[:850]}\n"
    )
    draft, plan_st = build_canonical_plan(synthesis_vision)
    calls_used += 1

    if _stopped():
        raise InterruptedError("cancelled")
    if draft is None or plan_st != "llm":
        return {
            "consensus": "veto",
            "summary": "Nie udało się zbudować kanonicznego planu po Rundzie 1." if polish else "Could not build a canonical plan after Round 1.",
            "neon_verdict": "plan_failed",
            "astra_verdict": "plan_failed",
            "vetoes": ["canonical_plan_failed"],
            "draft": None,
            "calls_used": calls_used,
        }

    if not _budget_left():
        return {
            "consensus": "veto",
            "summary": "Przekroczono budżet czasu NEGOTIATE przed głosowaniem R2." if polish else "NEGOTIATE time budget exhausted before Round 2 vote.",
            "neon_verdict": "timeout",
            "astra_verdict": "timeout",
            "vetoes": ["budget_exhausted"],
            "draft": None,
            "calls_used": calls_used,
        }

    plan_sha = str(draft["plan_sha256"])
    # Never truncate the canonical plan for R2 sign-off: both partners MUST review every milestone & criterion!
    plan_json = json.dumps(draft["plan"], ensure_ascii=False)
    _emit("NEGOTIATE R2: niezależne głosowanie Neon × Astra nad hashem planu…", "NEGOTIATE R2: independent Neon × Astra sign-off on plan hash…")

    def _vote_prompt(partner: str) -> str:
        return (
            f"You are {partner} in Nestra NEGOTIATE Round 2 Final Sign-Off. Review this COMPLETE canonical plan bound to "
            f"plan_sha256={plan_sha}. Output JSON ONLY: "
            '{"verdict": "APPROVE" | "VETO", "plan_sha256": "<exact_hash>", "summary": "<1-2 concise lines>", "veto_reason": "<if VETO else empty>"}.\n'
            f"CANONICAL PLAN:\n{plan_json}\n"
        )
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_nv = pool.submit(invoke_partner, "neon", "negotiate_r2", _vote_prompt("Neon"))
        f_av = pool.submit(invoke_partner, "astra", "negotiate_r2", _vote_prompt("Astra"))
        nv_raw, nv_st = f_nv.result()
        av_raw, av_st = f_av.result()
    calls_used += 2

    if _stopped():
        raise InterruptedError("cancelled")
    if (time.monotonic() - t0) > budget_s:
        return {
            "consensus": "veto",
            "summary": "Przekroczono budżet czasu NEGOTIATE podczas głosowania R2." if polish else "NEGOTIATE time budget exhausted during Round 2 vote.",
            "neon_verdict": "timeout",
            "astra_verdict": "timeout",
            "vetoes": ["budget_exhausted"],
            "draft": None,
            "calls_used": calls_used,
        }

    def _parse_vote(raw: str | None, st: str) -> tuple[str, str, str]:
        if st != "llm" or not raw:
            return "UNAVAILABLE", "", "partner_unavailable"
        obj = _extract_json_block(raw)
        if obj:
            v = str(obj.get("verdict") or "").strip().upper()
            v_sha = str(obj.get("plan_sha256") or "").strip()
            summ = str(obj.get("summary") or "").strip()
            reason = str(obj.get("veto_reason") or "").strip()
            if v == "APPROVE" and v_sha == plan_sha:
                return "APPROVE", summ, ""
            if v == "APPROVE" and v_sha != plan_sha:
                return "VETO", summ, "plan_sha256_mismatch"
            return "VETO", summ, reason or "partner_veto"
        up = raw.upper()
        if "SIGN_OFF: APPROVE" in up and plan_sha[:12].upper() in up and "VETO" not in up:
            return "APPROVE", raw.strip()[:240], ""
        return "VETO", raw.strip()[:240], raw.strip()[:240]

    n_verdict, n_summ, n_veto = _parse_vote(nv_raw, nv_st)
    a_verdict, a_summ, a_veto = _parse_vote(av_raw, av_st)

    if n_verdict == "APPROVE" and a_verdict == "APPROVE":
        summary_lines = [
            f"**Konsensus Neon × Astra (`APPROVE`)** — `{plan_sha[:12]}`" if polish else f"**Neon × Astra Consensus (`APPROVE`)** — `{plan_sha[:12]}`",
            f"- **{'Cel' if polish else 'Goal'}:** {draft['plan']['goal']}",
        ]
        if n_summ:
            summary_lines.append(f"- **Neon:** {n_summ[:220]}")
        if a_summ:
            summary_lines.append(f"- **Astra:** {a_summ[:220]}")
        return {
            "consensus": "approved",
            "summary": "\n".join(summary_lines),
            "neon_verdict": "APPROVE",
            "astra_verdict": "APPROVE",
            "vetoes": [],
            "draft": draft,
            "calls_used": calls_used,
        }

    vetoes = [v for v in (f"Neon: {n_veto}" if n_veto else "", f"Astra: {a_veto}" if a_veto else "") if v]
    if "UNAVAILABLE" in (n_verdict, a_verdict):
        consensus_kind = "single_model"
        header = "Brak pełnego konsensusu — jeden z partnerów nie odpowiedział w R2." if polish else "No full consensus — one partner was unavailable in R2."
    else:
        consensus_kind = "veto"
        header = "**Rozbieżność w NEGOTIATE (VETO)** — wymagana decyzja właściciela:" if polish else "**NEGOTIATE VETO** — owner decision needed:"
    body = "\n".join([header, *[f"- {v}" for v in vetoes]])
    return {
        "consensus": consensus_kind,
        "summary": body,
        "neon_verdict": n_verdict,
        "astra_verdict": a_verdict,
        "vetoes": vetoes,
        "draft": None,
        "calls_used": calls_used,
    }
