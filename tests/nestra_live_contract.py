"""Loopback server for NestraCore's live contract test.

Only the external model and worker are deterministic local programs. The server,
pairing, runner, persistence, Git commits and HTTP responses use production code.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path


def model(prompt: str) -> str:
    # Exercise the actual subprocess budget and URLSession read timeout, with no external model.
    if "slow response" in prompt or ("VISION:\n" in prompt and "slow plan" in prompt):
        if "OWNER QUESTION:\n" in prompt:
            time.sleep(36)  # Also exceeds the old 35-second host cutoff.
            return "Maps are ready."
        time.sleep(25)
    if "VISION:\n" in prompt:
        vision = prompt.split("VISION:\n", 1)[1]
        if "Save offline maps" not in vision and not all(
            turn in vision for turn in ("Cache the route", "Choose a map format.")
        ):
            raise ValueError("Missing chat context")
        check = "from pathlib import Path; assert Path('format.txt').read_text() == 'MBTiles'"
        return json.dumps({
            "goal": "Save offline maps",
            "criteria": [{"id": "C1", "text": "Map format saved",
                          "check": ["python3", "-c", check]}],
            "milestones": [{"id": "M1", "task": "Save the chosen format", "covers": ["C1"]}],
        })
    if "OWNER QUESTION:\n" in prompt:
        snapshot = json.loads(prompt.split("SNAPSHOT:\n", 1)[1].split("\n\nOWNER QUESTION:", 1)[0])
        if snapshot["run"]["run_id"] == "stop-test":
            return "model_unavailable"
        return snapshot["run"]["open_question"]["prompt"]
    if "<quoted_ideas_untrusted_data>" in prompt:
        return "Try a local tile pack."
    if "Cache the route" in prompt:
        return "Choose a map format."
    raise ValueError("Unexpected model request")


def worker() -> None:
    if os.environ["NESTRA_RUN_ID"] == "stop-test":
        import nestra_ui as ui
        print(json.dumps({"type": "item.started", "item": {
            "type": "command_execution", "command": "QA_ENV=hidden-value swift test",
        }}), flush=True)
        # The client waits for this evidence before stopping the active worker.
        image = Path.cwd().parent / "evidence" / "map.png"
        pending = image.with_suffix(".tmp")
        pending.write_bytes(ui.PWA_ICON_PNG)
        pending.replace(image)
        time.sleep(20)
        return
    prompt = Path(os.environ["NESTRA_PROMPT_FILE"]).read_text()
    if "Owner answer: MBTiles" in prompt:
        Path("format.txt").write_text("MBTiles")
    else:
        Path(os.environ["NESTRA_QUESTION_OUT_FILE"]).write_text(json.dumps({
            "question_id": "format", "prompt": "Which map format?", "options": ["MBTiles", "PMTiles"],
        }))


def serve(root: Path) -> None:
    import nestra_qr as qr
    import nestra_ui as ui
    from test_nestra_v010 import _init_repo

    repo = root / "maps"
    _init_repo(repo)
    command = [sys.executable, str(Path(__file__).resolve())]
    os.environ["NESTRA_AUTH_DIR"] = str(root / "auth")
    os.environ["NESTRA_CHAT_LLM_ARGV"] = json.dumps(command + ["model"])
    server, url = ui.start_ui_server(runs_root=root / "runs", auth_dir=root / "auth",
                                     worker_argv=command + ["worker"])
    with server:
        project = server.project_registry.register(project_id="maps", repo_path=repo, label="Route Maps")
        for session in (1, 2):
            server.intervention_store.record("env_setup", "Installed a tool", "Missing SDK", session=session,
                                             project_id="maps", project_uid=project["project_uid"])
        challenge = server.device_store.create_pairing_challenge(scopes=["read", "chat", "decide"])
        uri = qr.build_pairing_uri(origin=url, node_id=server.node_id, code=challenge["code"],
                                   scopes=challenge["scopes"], expires_at=challenge["expires_at"], label="Phone")
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            print(uri, flush=True)
            sys.stdin.readline()
        finally:
            server.shutdown()
            # Also clean up an in-flight child if the Swift test throws mid-run.
            for child in ui._DETACHED_PROCS:
                if child.poll() is None:
                    child.send_signal(signal.SIGINT)
                    child.wait(timeout=5)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill" / "scripts"))
    if sys.argv[1] == "serve":
        tmp = tempfile.mkdtemp(prefix="nestra-live-contract-")
        try:
            serve(Path(tmp).resolve())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    elif sys.argv[1] == "model":
        print(model(sys.stdin.read()))
    elif sys.argv[1] == "worker":
        worker()
