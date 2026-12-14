from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path


def _find_bin(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / name,
        Path("/opt/homebrew/bin") / name,
        Path("/usr/local/bin") / name,
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


class TestCliFlagSmoke(unittest.TestCase):
    """Guard against upstream CLI flag drift whenever real `agy` or `codex` binaries are installed."""

    def test_agy_cli_flags_exist(self) -> None:
        agy = _find_bin("agy")
        if not agy:
            self.skipTest("`agy` binary not installed in this environment")
        proc = subprocess.run([agy, "--help"], capture_output=True, text=True, check=False)
        help_text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        for flag in (
            "--model",
            "--mode",
            "--sandbox",
            "--input-format",
            "--output-format",
            "--print-timeout",
            "--disable-slash-commands",
        ):
            self.assertIn(flag, help_text, f"Missing expected `agy` flag: {flag}")

    def test_codex_exec_flags_exist(self) -> None:
        codex = _find_bin("codex")
        if not codex:
            self.skipTest("`codex` binary not installed in this environment")
        proc = subprocess.run([codex, "exec", "--help"], capture_output=True, text=True, check=False)
        help_text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        for flag in (
            "--model",
            "--config",
            "--sandbox",
            "--cd",
            "--ephemeral",
            "--skip-git-repo-check",
            "--json",
            "--output-last-message",
            "--worktree",
            "--image",
        ):
            self.assertIn(flag, help_text, f"Missing expected `codex exec` flag: {flag}")


if __name__ == "__main__":
    unittest.main()
