"""Disposable Mission Control process and HTTP evidence for verify_live_simulator_qa.sh."""

from __future__ import annotations

import json
import os
import plistlib
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit


OWNER_SCOPES = ["read", "code_read", "chat", "decide"]


def journey_reply(prompt: str) -> str:
    # Return only an outline. The real thread endpoint validates and fills in
    # the approved behavioral unittest profile before persisting the draft.
    if prompt.startswith("You are Nestra Architect"):
        return json.dumps({
            "goal": "Record the first bloom of each spring flower",
            "milestones": [{"id": "M1", "title": "Track first blooms",
                            "task": "Save a flower and its first bloom date in the garden journal.",
                            "risk": ["logic"]}],
        })
    current = prompt.rpartition("CURRENT USER: ")[-1]
    if "ATTACHED CONTEXT CHIP:" in prompt and "READ-ONLY REPO INSPECTION" in prompt:
        # Keep the actual host activity visible long enough to inspect during the journey.
        time.sleep(3)
        return json.dumps({
            "reply": "Keep the earliest bloom date for each flower. Shall I prepare a plan?",
            "pending_action": {"kind": "draft_plan", "summary": "Track first blooms"},
            "suggested_actions": [
                {"kind": "draft_plan", "label": "Prepare plan"},
                {"kind": "negotiate_and_plan", "label": "Negotiate (Neon × Astra)"},
            ],
        })
    if "first bloom date" in current:
        return "Add a **first bloom** field to each flower. Keep the earliest date when a new bloom is logged."
    return "Start with **tulips and daffodils**. Record when each flower blooms."


def journey_config(root: Path, origin: str, template: Path, destination: Path, output: Path) -> None:
    import nestra_auth
    import nestra_qr

    store = nestra_auth.DeviceStore(root / "auth")
    config = plistlib.loads(template.read_bytes())
    env = config["NestraMobileUITests"]["EnvironmentVariables"]
    env["NESTRA_JOURNEY_ORIGIN"] = origin
    env["NESTRA_JOURNEY_OUT_DIR"] = str(output)
    for name in ("onboarding_pairing", "chat_plan_review", "mission_detail_hosts"):
        challenge = store.create_pairing_challenge(scopes=OWNER_SCOPES, ttl_seconds=300)
        if name == "onboarding_pairing":
            env["NESTRA_JOURNEY_URI"] = nestra_qr.build_pairing_uri(
                origin=origin, node_id=challenge["node_id"], code=challenge["code"],
                scopes=OWNER_SCOPES, expires_at=challenge["expires_at"])
        else:
            env["NESTRA_JOURNEY_CODE_" + name] = challenge["code"]
    destination.write_bytes(plistlib.dumps(config))


def seed(root: Path, journey: bool = False) -> None:
    import nestra_chat
    import nestra_gateway
    import nestra_ideas
    import nestra_ui

    repo = root / "garden"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"],
                 ["-c", "user.name=Simulator", "-c", "user.email=qa@example.invalid",
                  "commit", "-q", "--allow-empty", "-m", "Start garden journal"]):
        subprocess.run(["git", *args], cwd=repo, check=True)

    plan = root / "garden.json"
    plan.write_text(json.dumps({
        "schema_version": "0.6",
        "goal": "Build a garden journal",
        "criteria": [{"id": "C1", "text": "Plant list saved", "check": ["test", "-s", "plants.txt"]}],
        "limits": {"wall_s": 120, "sessions": 2, "retries": 1, "session_s": 60},
        "permissions": {"allowed_scope": ["worktree"]},
        "milestones": [{"id": "M1", "title": "List spring flowers", "task": "Save a list of spring flowers",
                        "covers": ["C1"], "risk": []}],
    }))
    nestra_ui.approve_via_cockpit(runs_root=root / "runs", repo_path=str(repo),
                                  plan_path=str(plan), run_id="spring")
    auth = root / "auth"
    project = nestra_gateway.ProjectRegistry(auth).register(
        project_id="garden", repo_path=repo, plan_path=str(plan), label="Garden Journal")
    uid = project["project_uid"]
    nestra_ideas.IdeaStore(auth).add_idea(project_uid=uid, text="Track the first bloom date.")
    chat = nestra_chat.ChatDraftStore(auth)
    thread = chat.create_thread(title="Spring planting", project_id="garden", project_uid=uid)
    chat.send_thread_message(thread["thread_id"], "Which flowers should we add first?",
                             snapshot={"project": project["label"]})

    if journey:
        chat.send_thread_message(thread["thread_id"], "Can we save the first bloom date for each flower?",
                                 snapshot={"project": project["label"]})
        run, = nestra_ui.discover_runs(root / "runs")

        def journal(state_dir: str, *events: dict) -> None:
            with (Path(state_dir) / "journal.jsonl").open("a") as log:
                for seq, event in enumerate(events, 1):
                    print(json.dumps({"seq": seq, "milestone": "M1", "attempt": 1, **event}), file=log)

        journal(run["state_dir"],
                {"event": "START", "note": "Catalog spring flowers."},
                {"event": "DONE", "elapsed_s": 32, "note": "Saved the spring collection."},
                {"event": "CHALLENGE_PASS", "note": "Independent review approved the journal."},
                {"event": "COMPLETED", "note": "The spring collection is ready."})
        evidence = Path(run["state_dir"]) / "evidence"
        evidence.mkdir(exist_ok=True)
        (evidence / "living_eyes_garden.png").write_bytes((root / "garden.png").read_bytes())

        layout = root / "layout.json"
        spec = json.loads(plan.read_text())
        spec["goal"] = "Choose a layout for the garden journal"
        spec["milestones"][0].update(title="Garden layout", task="Compare gallery and timeline layouts.")
        layout.write_text(json.dumps(spec))
        choice = nestra_ui.approve_via_cockpit(runs_root=root / "runs", repo_path=str(repo),
                                               plan_path=str(layout), run_id="bloom_choice")
        prompt = "How should the journal show spring blooms?"
        question = {"question_id": "bloom-layout", "prompt": prompt, "options": ["Gallery", "Timeline"]}
        journal(choice["state_dir"], {"event": "START", "note": "Compare layouts."},
                {"event": "QUESTION_OPENED", "elapsed_s": 24, "evidence": question, "note": prompt})
        evidence = Path(choice["state_dir"]) / "evidence"
        evidence.mkdir(exist_ok=True)
        for name in ("seam_a.png", "seam_b.png"):
            (evidence / name).write_bytes((root / name).read_bytes())
        (evidence / "seam_comparisons.json").write_text(json.dumps({
            "question_id": question["question_id"],
            "question_seq": 2,
            "options": [
                {"option": "Gallery", "reviewer": "neon", "summary": "A grid of illustrated flowers",
                 "consequence": "Larger flowers make identification easier, with fewer dates visible at once.",
                 "evidence_ref": "seam_a.png"},
                {"option": "Timeline", "reviewer": "astra", "summary": "A compact list by bloom date",
                 "consequence": "Readers can compare bloom dates at a glance, with smaller illustrations.",
                 "evidence_ref": "seam_b.png"},
            ],
        }))


def run_fixture(root: Path) -> None:
    """Run the approved disposable mission with deterministic worker output."""
    import nestra_ui

    run, = nestra_ui.discover_runs(root / "runs")
    worker = [sys.executable, str(Path(__file__).resolve()), "worker", str(root)]
    script = str(nestra_ui.NESTRA_RUN_SCRIPT)
    os.execv(sys.executable, [sys.executable, script, "run", "--state-dir", run["state_dir"],
                              "--worker-argv", json.dumps(worker), "--json"])


def worker(root: Path) -> None:
    print(json.dumps({"type": "item.completed", "item": {
        "type": "file_change", "changes": [{"kind": "add", "path": "plants.txt"}],
    }}), flush=True)
    Path("plants.txt").write_text("Tulips\nDaffodils\n")
    # Keep the test step visible until Vision confirms it. The preceding
    # file change needs no fixed delay between its write and this event.
    print(json.dumps({"type": "item.started", "item": {
        "type": "command_execution", "command": "QA_ENV=hidden-value swift test",
    }}), flush=True)
    while not (root / "finish").exists():
        time.sleep(0.1)


def serve(root: Path, journey: bool = False) -> int:
    import nestra_ui

    os.environ["NESTRA_AUTH_DIR"] = str(root / "auth")
    os.environ["NESTRA_CHAT_LLM_ARGV"] = json.dumps([
        sys.executable, "-c", "print('Start with **tulips and daffodils**. Record when each flower blooms.')"
    ])
    if journey:
        os.environ["NESTRA_CHAT_LLM_ARGV"] = json.dumps([
            sys.executable, str(Path(__file__).resolve()), "journey-reply", str(root),
        ])
    seed(root, journey)
    lock = threading.Lock()

    def record(handler, code, size="-"):
        # Seed directly through the stores. Only the simulator makes HTTP requests.
        path = urlsplit(handler.path).path
        with lock, (root / "requests").open("a") as log:
            print(json.dumps([int(code), path]), file=log)

    # Keep the workstation name off screen. Use the actual CLI, ephemeral bind,
    # request handlers, authentication and shutdown path without changing production.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with patch.object(nestra_ui._MissionControlHandler, "log_request", record):
        return nestra_ui.main(["ui", "--port", "0", "--runs-root", str(root / "runs"),
                               "--auth-dir", str(root / "auth")])


PAIR = "/api/v1/pair/complete"
REQUIRED = {PAIR, "/api/v1/runs", "/api/v1/projects", "/api/v1/projects/garden/ideas", "/api/v1/chat/threads"}


def check_journey_turns(root: Path) -> None:
    """Match captured chat journeys to actual authenticated HTTP and durable records."""
    import nestra_chat

    count = len(list((root / "raw").glob("*/chat_plan_review/steps.jsonl")))
    if not count:
        return
    requests = [json.loads(line) for line in (root / "requests").read_text().splitlines()]
    submissions = [path for status, path in requests if status == 202 and path.endswith("/turns")]
    streams = {path for status, path in requests if status == 200 and path.endswith("/stream")}
    if len(submissions) != 2 * count or len(set(submissions)) != count:
        sys.exit("Expected a fresh thread with two accepted turns per chat journey.")
    store = nestra_chat.ChatDraftStore(root / "auth")
    for path in set(submissions):
        thread_id = path.split("/")[-2]
        messages = store.get_thread_messages(thread_id)
        if [m["role"] for m in messages] != ["user", "assistant", "user", "assistant"]:
            sys.exit("Expected two complete chat exchanges.")
        if (messages[0]["content"] != "Explore this idea."
                or not messages[0].get("context", {}).get("idea_ids")
                or [a["kind"] for a in messages[1].get("suggested_actions", [])] != ["draft_plan", "negotiate_and_plan"]
                or messages[2]["content"] != "Prepare plan"
                or store.get_turn(thread_id, messages[2]["turn_id"]).get("routed_action") != "draft_plan"):
            sys.exit("Expected clean message content and a separate idea attachment.")
        for message in messages[::2]:
            turn_id = message["turn_id"]
            turn = store.get_turn(thread_id, turn_id)
            if (not turn["code_read_enabled"] or turn["status"] != "completed"
                    or f"{path}/{turn_id}/stream" not in streams):
                sys.exit("Expected a completed, streamed turn with code inspection enabled.")
        card = messages[-1].get("plan_card") or {}
        if card.get("execution_gate") != "ready" or card.get("approved") is not False:
            sys.exit("Expected an unapproved inline plan card with an approved verification profile.")
    if any(path.endswith(("/approve", "/start", "/resume", "/answer")) for _, path in requests):
        sys.exit("Review-only journeys must never take an approval action.")
    print(f"Verified {len(submissions)} durable submissions and matching SSE streams.")


def synced(paths: list[str], screen: str) -> bool:
    if not REQUIRED.issubset(paths):
        return False
    if screen == "chat":
        return any(p.startswith("/api/v1/chat/threads/") and p.endswith("/messages") for p in paths)
    if screen == "detail":
        return (any(p.startswith("/api/v1/runs/") and p.count("/") == 4 for p in paths)
                and any(p.startswith("/api/v1/runs/") and p.endswith("/events") for p in paths))
    return screen == "command"


def check(root: Path, count: int) -> None:
    # Each launch must have its own successful pairing and sync. No probe requests.
    deadline = time.monotonic() + 40
    screens = ["command", "chat", "detail"]
    log = root / "requests"
    while True:
        lines = log.read_text().splitlines(keepends=True) if log.exists() else []
        requests = [json.loads(line) for line in lines if line.endswith("\n")]
        paths = []
        starts = []
        for status, path in requests:
            if status != 200:
                sys.exit(f"Live QA: HTTP {status} on {path}")
            if path == PAIR:
                starts.append(len(paths))
            paths.append(path)
        ends = starts[1:] + [len(paths)]
        if len(starts) == count and all(synced(paths[a:b], screen)
                                        for a, b, screen in zip(starts, ends, screens)):
            if count == 3:
                (root / "live_http_trace.json").write_text(json.dumps({"paths": paths}, indent=2) + "\n")
            return
        if time.monotonic() >= deadline:
            sys.exit(f"Live QA: missing sync for {screens[count - 1]}. Observed paths: {paths}")
        time.sleep(0.2)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "skill" / "scripts"))
    directory = Path(sys.argv[2]).resolve()
    # The host name contributes to node identity, including on first pairing.
    with patch("socket.gethostname", return_value="Garden Mac"):
        if sys.argv[1] == "serve":
            sys.exit(serve(directory))
        elif sys.argv[1] == "journey-serve":
            sys.exit(serve(directory, journey=True))
        elif sys.argv[1] == "journey-reply":
            print(journey_reply(sys.stdin.read()))
        elif sys.argv[1] == "journey-check":
            check_journey_turns(directory)
        elif sys.argv[1] == "journey-config":
            journey_config(directory, sys.argv[3], *map(Path, sys.argv[4:]))
        elif sys.argv[1] == "run":
            run_fixture(directory)
        elif sys.argv[1] == "worker":
            worker(directory)
        elif sys.argv[1] == "code":
            import nestra_auth
            store = nestra_auth.DeviceStore(directory / "auth")
            print(store.create_pairing_challenge(scopes=["read", "chat"], ttl_seconds=60)["code"])
        else:
            check(directory, int(sys.argv[3]))
