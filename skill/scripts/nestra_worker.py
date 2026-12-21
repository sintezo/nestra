"""Release-specific worker policy. Only data crosses the readiness boundary."""
from __future__ import annotations

import json
from pathlib import Path
import sys


def policy():
    return {
        "api": 1,
        "instructions": {
            "chat": "Answer the immediate question first. Keep progress updates concise.",
            "negotiate_r0": "Identify the main uncertainty and a concrete way to resolve it.",
            "negotiate_r1": "Check the competing approach against the same constraints.",
            "negotiate_r2": "Base your verdict only on the exact proposal under review.",
            "plan": "Make each proposed milestone independently verifiable.",
            "build": "Verify this milestone against the owner criteria and preserve prior completed work.",
            "repair": "Reproduce the previous failure first. Keep successful checks passing as you fix it.",
            "architect": "Preserve the exact response format and make dependencies explicit.",
        },
        "layouts": {
            "active": ["progress", "milestones", "sessions", "duration"],
            "completed": ["progress", "duration", "sessions", "milestones"],
        },
    }


def ready():
    # Exercise imports and the real CLI parsers without starting any provider,
    # acquiring a run lock, opening a listener or reading the owner's home.
    import subprocess
    import nestra_ui as ui
    import nestra_workspace
    import nestra_architect
    import nestra_climb
    ui.parse_args(["ui"])
    import run_astra
    import run_neon
    for module, finder in ((run_astra, run_astra.find_codex_binary), (run_neon, run_neon.find_agy_binary)):
        if not callable(finder):
            raise ValueError("missing provider discovery")
        for lens in ("mobile-chat", "mobile-plan"):
            args = ["--task-file", "-", "--mode", "read-only", "--nestra-mode", "SOLO",
                    "--idle-timeout-seconds", "30", "--timeout-seconds", "60", "--lens", lens]
            if module is run_astra:
                args.extend(["--effort", "high"])
            module.parse_args(args)
    for bridge in ("run_astra.py", "run_neon.py", "nestra_run.py", "nestra_pipeline.py"):
        subprocess.run([sys.executable, "-E", "-s", "-B", str(Path(__file__).with_name(bridge)), "--help"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True, timeout=5)
    print(json.dumps([ui.VERSION, policy()]))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    ready()
