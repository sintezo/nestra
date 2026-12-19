"""Disposable Mission Control process and HTTP evidence for verify_live_simulator_qa.sh."""

from __future__ import annotations

import json
import os
import plistlib
import re
import signal
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit


OWNER_SCOPES = ["read", "code_read", "chat", "decide"]


def journey_reply(prompt: str) -> str:
    # Return only an outline. The real thread endpoint validates and fills in
    # the approved behavioral unittest profile before persisting the draft.
    if prompt.startswith("You are Nestra Architect"):
        if "listy faktur" in prompt:
            return json.dumps({
                "goal": "Dodaj listę faktur",
                "milestones": [{"id": "M1", "title": "Lista faktur",
                                "task": "Pokaż numer, datę i kwotę każdej faktury.",
                                "risk": ["logic"]}],
            })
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
    if "Show dates for each flower" in current:
        return "Keep the earliest bloom date. Shall I prepare a plan?"
    if "first bloom date" in current:
        return "Add a **first bloom** field to each flower. Keep the earliest date when a new bloom is logged."
    return "Start with **tulips and daffodils**. Record when each flower blooms."


def make_journey_runner():
    """Deterministic in-process runner keeping negotiate_recovery isolated from chat_plan_review."""
    lock = threading.Lock()
    r0_counter = 0
    astra_r1_calls: dict[str, int] = {}

    def runner(mode: str, prompt: str, timeout_s: float) -> str:
        nonlocal r0_counter
        if mode in ("negotiate_r0:neon", "r0:neon"):
            return (
                "Propose an overnight frost threshold check against forecast lows for planted "
                "seedlings, with unit tests covering freezing and safe nights."
            )
        if mode in ("negotiate_r0:astra", "r0:astra"):
            with lock:
                r0_counter += 1
                pass_id = r0_counter
            return (
                f"Propose a seedling frost-risk monitor (pass {pass_id}) storing minimum safe "
                "temperatures per plant and warning when forecast lows drop below freezing."
            )
        if mode in ("negotiate_r1:neon", "r1:neon"):
            return (
                "ADOPT Astra's per-plant threshold check; keep scope to one milestone with "
                "deterministic forecast-low unit tests."
            )
        if mode in ("negotiate_r1:astra", "r1:astra"):
            match = re.search(r"pass (\d+)", prompt)
            session_key = match.group(1) if match else "default"
            with lock:
                attempt = astra_r1_calls.get(session_key, 0) + 1
                astra_r1_calls[session_key] = attempt
            if attempt <= 2:
                raise TimeoutError("Synthetic Astra R1 timeout")
            return (
                "ADOPT Neon's single-milestone scope and boundary test coverage for overnight "
                "frost warnings."
            )
        if mode in ("negotiate_r2:neon", "r2:neon", "negotiate_r2:astra", "r2:astra"):
            sha_match = (
                re.search(r"plan_sha256=([0-9a-fA-F]{16,128})", prompt)
                or re.search(r'"plan_sha256"\s*:\s*"([0-9a-fA-F]{16,128})"', prompt)
            )
            plan_sha = sha_match.group(1) if sha_match else ""
            is_neon = mode.endswith(":neon")
            return json.dumps({
                "verdict": "APPROVE",
                "plan_sha256": plan_sha,
                "summary": (
                    "Frost threshold scope and behavioral unit tests are clear and bounded."
                    if is_neon
                    else "Confirmed single-milestone frost alert plan matches exact plan hash."
                ),
                "veto_reason": "",
            })
        if (mode == "plan" or mode.startswith("plan:") or prompt.startswith("You are Nestra Architect")) and (
            "frost alert" in prompt.lower() or "seedling" in prompt.lower()
        ):
            return json.dumps({
                "goal": "Add frost alerts for spring seedlings",
                "milestones": [{
                    "id": "M1",
                    "title": "Track overnight frost risk",
                    "task": "Warn when forecast lows drop below freezing for planted seedlings.",
                    "risk": ["logic"],
                }],
            })
        return journey_reply(prompt)

    return runner


def journey_config(root: Path, origin: str, template: Path, destination: Path, output: Path) -> None:
    import nestra_auth
    import nestra_gateway
    import nestra_qr

    # Each appearance starts with Garden Journal as its only registered project.
    # Keep the previous appearance's files, threads, drafts and Garden history.
    registry = nestra_gateway.ProjectRegistry(root / "auth")
    for previous in (root / "raw").glob("*/project_setup/steps.jsonl"):
        suffix = previous.parents[1].name.capitalize()
        for label in ("Cedar" + suffix, "Faktury" + suffix, "Orchard"):
            project = registry.get(label.lower())
            if project and Path(project["repo_path"]) == (root / "Projects" / label).resolve():
                registry.remove(project["project_id"])

    store = nestra_auth.DeviceStore(root / "auth")
    config = plistlib.loads(template.read_bytes())
    env = config["NestraMobileUITests"]["EnvironmentVariables"]
    env["NESTRA_JOURNEY_ORIGIN"] = origin
    env["NESTRA_JOURNEY_OUT_DIR"] = str(output)
    env["NESTRA_JOURNEY_APPEARANCE"] = output.name
    for name in (
        "onboarding_pairing",
        "chat_plan_review",
        "mission_detail_hosts",
        "negotiate_recovery",
        "intervention_history",
        "general_plan_recovery",
        "project_setup",
        "shared_folders",
        "folder_browser",
    ):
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
        import nestra_interventions
        store = nestra_interventions.InterventionStore(auth)
        for i in (1, 2):
            key = f"{i:016x}"
            store.record("env_setup", "Finish local setup", "The garden import needs a local calendar.",
                         run_id="spring", milestone="M1", session=i, project_id="garden", project_uid=uid,
                         task_summary="Connect the planting calendar", event_key=key, status="waiting")
            if i == 1:
                store.outcome(key, "confirmed")
        store.record("owner_decision", "Choose planting dates", "The planting dates need your judgment.",
                     project_id="garden", project_uid=uid, status="waiting", event_key="f" * 16)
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
        (root / "Projects" / "Orchard").mkdir(parents=True, exist_ok=True)
        (root / "Work" / "Sample").mkdir(parents=True, exist_ok=True)
        (root / "Studio" / "Clients" / "Sample").mkdir(parents=True, exist_ok=True)
        os.environ["HOME"] = str(root.resolve())
        os.environ.pop("NESTRA_MOBILE_PROJECT_ROOTS", None)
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
    with ExitStack() as stack:
        stack.enter_context(patch.object(nestra_ui._MissionControlHandler, "log_request", record))
        if journey:
            import nestra_chat
            # Lose the first stream and status read for this one synthetic exchange.
            original_chat = nestra_ui._MissionControlHandler._handle_chat_threads
            interrupted = set()

            def flaky_chat(handler, path, tail):
                if handler.command == "GET" and len(tail) in (3, 4) and tail[1] == "turns":
                    messages = handler.server.chat_store.get_thread_messages(tail[0])
                    if (messages and messages[0]["content"] == "Show dates for each flower"
                            and messages[0]["turn_id"] == tail[2]
                            and path not in interrupted):
                        interrupted.add(path)
                        return handler._send_json(503, {"error": "temporarily_offline"})
                return original_chat(handler, path, tail)

            stack.enter_context(patch.object(nestra_ui._MissionControlHandler, "_handle_chat_threads", flaky_chat))
            # Each synthetic phone cancels its first preview, then encounters
            # an expired ticket, a failed refresh, then cancels the next refresh.
            import nestra_shared_folders
            original_preview = nestra_shared_folders.SharedFolders.preview
            work_previews = {}

            def delayed_preview(service, owner, action, target):
                result = original_preview(service, owner, action, target)
                if action == "add" and target == "~/Work":
                    with lock:
                        count = work_previews.get(owner, 0) + 1
                        work_previews[owner] = count
                    if count == 2:
                        with service.registry._locked():
                            service.tickets[result["ticket"]].expires = 0
                    elif count == 3:
                        raise nestra_shared_folders.SetupError("folder_unavailable", 409)
                    elif count == 4:
                        time.sleep(4)  # No registry lock held during simulated latency.
                return result

            stack.enter_context(patch.object(nestra_shared_folders.SharedFolders, "preview", delayed_preview))
            journey_runner = make_journey_runner()
            orig_adapter_init = nestra_chat.HostLLMAdapter.__init__

            def _journey_adapter_init(self, runner=None, *args, **kwargs):
                return orig_adapter_init(self, runner=journey_runner if runner is None else runner, *args, **kwargs)

            stack.enter_context(patch.object(nestra_chat.HostLLMAdapter, "__init__", _journey_adapter_init))
        return nestra_ui.main(["ui", "--port", "0", "--runs-root", str(root / "runs"),
                               "--auth-dir", str(root / "auth")])


PAIR = "/api/v1/pair/complete"
REQUIRED = {PAIR, "/api/v1/runs", "/api/v1/projects", "/api/v1/projects/garden/ideas", "/api/v1/chat/threads"}


def check_journey_turns(root: Path) -> None:
    """Match captured chat and negotiate-recovery journeys to actual authenticated HTTP and durable records."""
    import nestra_chat

    chat_count = len(list((root / "raw").glob("*/chat_plan_review/steps.jsonl")))
    neg_count = len(list((root / "raw").glob("*/negotiate_recovery/steps.jsonl")))
    history_count = len(list((root / "raw").glob("*/intervention_history/steps.jsonl")))
    if history_count:
        import nestra_gateway
        import nestra_ideas
        auth = root / "auth"
        project = nestra_gateway.ProjectRegistry(auth).get("garden")
        candidates = nestra_ideas.IdeaStore(auth).list_ideas(project_uid=project["project_uid"], state="candidate")
        if len(candidates) != 1 or "local calendar" not in candidates[0]["text"] or candidates[0]["linked_draft_ids"]:
            sys.exit("Expected one deduplicated calendar candidate with no draft.")
        calls = [json.loads(line) for line in (root / "requests").read_text().splitlines()]
        if calls.count([200, "/api/v1/interventions/propose-one"]) != history_count:
            sys.exit("Expected one successful candidate save per journey.")
        if any(path.endswith(("/approve", "/start", "/resume", "/answer")) for _, path in calls):
            sys.exit("Saving an idea must not execute a run or answer an owner question.")
    general_count = len(list((root / "raw").glob("*/general_plan_recovery/steps.jsonl")))
    setup_count = len(list((root / "raw").glob("*/project_setup/steps.jsonl")))
    shared_count = len(list((root / "raw").glob("*/shared_folders/steps.jsonl")))
    browser_count = len(list((root / "raw").glob("*/folder_browser/steps.jsonl")))
    expected_threads = chat_count + neg_count + general_count + 2 * setup_count + shared_count + browser_count
    if not expected_threads:
        return
    requests = [json.loads(line) for line in (root / "requests").read_text().splitlines()]
    submissions = [path for status, path in requests if status == 202 and path.endswith("/turns")]
    streams = {path for status, path in requests if status == 200 and path.endswith("/stream")}
    expected_submissions = (
        2 * chat_count + 2 * neg_count + 3 * general_count + 3 * setup_count + shared_count + browser_count
    )
    if len(submissions) != expected_submissions or len(set(submissions)) != expected_threads:
        sys.exit(
            f"Expected {expected_threads} fresh threads with {expected_submissions} turns "
            f"(observed {len(set(submissions))} threads, {len(submissions)} submissions)."
        )
    store = nestra_chat.ChatDraftStore(root / "auth")
    verified_chat = 0
    verified_neg = 0
    verified_general = 0
    verified_shared = 0
    verified_browser = 0
    setup_projects, draft_projects = [], []
    for path in sorted(set(submissions)):
        thread_id = path.split("/")[-2]
        messages = store.get_thread_messages(thread_id)
        if messages and messages[0]["content"] == "Pokaż foldery na Macu":
            thread = store.get_thread(thread_id)
            if [m["role"] for m in messages] != ["user", "assistant"]:
                sys.exit("Folder browser chat command must complete a single user/assistant exchange.")
            if messages[1].get("shared_folders") != {"action": "browse", "target": ""}:
                sys.exit(f"Expected host shared_folders browse instruction on assistant reply: {messages[1]}")
            if thread.get("project_id") is not None or messages[1].get("plan_card") is not None:
                sys.exit("Folder browser chat turn must not switch project context or draft a plan.")
            verified_browser += 1
            continue
        if messages and messages[0]["content"] == "Przestań udostępniać folder Work":
            thread = store.get_thread(thread_id)
            if [m["role"] for m in messages] != ["user", "assistant"]:
                sys.exit("Shared folders chat command must complete a single user/assistant exchange.")
            if messages[1].get("shared_folders") != {"action": "remove", "target": "Work"}:
                sys.exit(f"Expected host shared_folders remove Work instruction on assistant reply: {messages[1]}")
            if thread.get("project_id") is not None or messages[1].get("plan_card") is not None:
                sys.exit("Shared folders chat turn must not switch project context or draft a plan.")
            verified_shared += 1
            continue
        if messages and messages[0]["content"].startswith("Załóż nowy projekt"):
            if [m["role"] for m in messages] != ["user", "assistant"]:
                sys.exit("Project setup typed command must complete a single user/assistant exchange.")
            setup = messages[1].get("project_setup") or {}
            if setup.get("mode") != "create" or setup.get("folder") != "Projects" or not setup.get("name"):
                sys.exit(f"Expected host project_setup instruction on assistant reply: {messages[1]}")
            setup_projects.append(setup["name"].lower())
            continue
        if messages and messages[0]["content"] == "Przygotuj plan dodania listy faktur":
            thread = store.get_thread(thread_id)
            if ([m["role"] for m in messages] != ["user", "assistant"] * 2
                    or messages[2]["content"] != "Utworz projekt w folderze Unknown"
                    or messages[3].get("project_setup") != dict(mode="create", folder="Unknown", name="")):
                sys.exit("Expected a second setup request with an unknown workspace and no name.")
            card = messages[1].get("plan_card") or {}
            if (not thread.get("project_uid")
                    or thread.get("project_id") != card.get("project_id")
                    or card.get("goal") != "Dodaj listę faktur" or card.get("approved") is not False
                    or card.get("execution_gate") != "ready" or thread["linked_draft_ids"] != [card["draft_id"]]):
                sys.exit("Expected one ready, unapproved invoice draft in a fresh project thread.")
            draft_projects.append(thread["project_id"])
            continue
        if messages and messages[0]["content"] == "Show dates for each flower":
            if [m["role"] for m in messages] != ["user", "assistant"] * 3:
                sys.exit("General recovery duplicated or lost a message.")
            first = f"{path}/{messages[0]['turn_id']}"
            if not all([code, endpoint] in requests for code, endpoint in
                       [(503, first + "/stream"), (503, first), (200, first)]):
                sys.exit("Missing recovery evidence for interrupted stream and status read.")
            card = messages[3].get("plan_card", {})
            if (messages[2]["content"] != "Tak" or any(m.get("action_id") for m in messages[::2])
                    or messages[4]["content"] != "Show ideas" or "Track the first bloom date" not in messages[5]["content"]
                    or messages[5].get("plan_card")
                    or card.get("project_id") != "garden" or card.get("approved") is not False
                    or store.get_thread(thread_id)["linked_draft_ids"] != [card["draft_id"]]):
                sys.exit("General chat must draft once on confirmation and retrieve ideas without button actions.")
            verified_general += 1
            continue
        if [m["role"] for m in messages] != ["user", "assistant", "user", "assistant"]:
            sys.exit("Expected two complete chat exchanges.")
        for message in messages[::2]:
            turn_id = message["turn_id"]
            turn = store.get_turn(thread_id, turn_id)
            if (not turn["code_read_enabled"] or turn["status"] != "completed"
                    or f"{path}/{turn_id}/stream" not in streams):
                sys.exit("Expected a completed, streamed turn with code inspection enabled.")
        first_content = messages[0]["content"]
        if first_content == "Explore this idea.":
            if (not messages[0].get("context", {}).get("idea_ids")
                    or [a["kind"] for a in messages[1].get("suggested_actions", [])] != ["draft_plan", "negotiate_and_plan"]
                    or messages[2]["content"] != "Prepare plan"
                    or store.get_turn(thread_id, messages[2]["turn_id"]).get("routed_action") != "draft_plan"):
                sys.exit("Expected clean message content and a separate idea attachment.")
            card = messages[-1].get("plan_card") or {}
            if card.get("execution_gate") != "ready" or card.get("approved") is not False:
                sys.exit("Expected an unapproved inline plan card with an approved verification profile.")
            verified_chat += 1
        elif first_content.startswith("$nestra"):
            turn1 = store.get_turn(thread_id, messages[0]["turn_id"])
            turn2 = store.get_turn(thread_id, messages[2]["turn_id"])
            if turn1.get("routed_action") != "negotiate_and_plan":
                sys.exit("Expected Turn 1 of negotiate_recovery to route to negotiate_and_plan.")
            if messages[1].get("plan_card") is not None:
                sys.exit("Expected paused negotiate Turn 1 to have no plan_card.")
            paused_summary = messages[1].get("negotiate_summary") or {}
            paused_diags = paused_summary.get("diagnostics") or []
            astra_r1_timeouts = [
                d for d in paused_diags
                if d.get("partner") == "astra" and d.get("stage") == "r1" and d.get("reason") == "timeout"
            ]
            if (paused_summary.get("resumable") is not True
                    or paused_summary.get("stage") != "r1"
                    or len(astra_r1_timeouts) < 2):
                sys.exit(f"Expected resumable R1 negotiation pause with >=2 Astra timeouts: {paused_summary}")
            actions = messages[1].get("suggested_actions") or []
            action_kinds = [a.get("kind") for a in actions]
            resume_action = next((a for a in actions if a.get("kind") == "resume_negotiate"), None)
            if resume_action is None or "draft_plan" not in action_kinds or not resume_action.get("id"):
                sys.exit(f"Expected resume_negotiate next to draft_plan SOLO: {actions}")
            if (turn2.get("routed_action") != "resume_negotiate"
                    or messages[2]["content"] != "Resume negotiation"
                    or messages[2].get("action_id") != resume_action["id"]):
                sys.exit("Expected Turn 2 to submit native Resume negotiation with matching action_id and intent.")
            resumed_summary = messages[3].get("negotiate_summary") or {}
            resumed_diags = resumed_summary.get("diagnostics") or []
            prior_timeouts = [
                d for d in resumed_diags
                if d.get("partner") == "astra" and d.get("stage") == "r1" and d.get("reason") == "timeout"
            ]
            card = messages[3].get("plan_card") or {}
            if (resumed_summary.get("consensus") != "approved"
                    or resumed_summary.get("resumed") is not True
                    or resumed_summary.get("neon_verdict") != "APPROVE"
                    or resumed_summary.get("astra_verdict") != "APPROVE"
                    or not card.get("plan_sha256")
                    or resumed_summary.get("plan_sha256") != card.get("plan_sha256")
                    or len(prior_timeouts) < 2):
                sys.exit(f"Expected approved resumed summary preserving prior timeout diagnostics and exact plan_sha256: {resumed_summary}")
            if (card.get("execution_gate") != "ready"
                    or card.get("approved") is not False
                    or card.get("goal") != "Add frost alerts for spring seedlings"):
                sys.exit(f"Expected unapproved ready frost-alerts plan card: {card}")
            verified_neg += 1
        else:
            sys.exit(f"Unexpected journey thread starting with: {first_content!r}")
    verified_setup = len(setup_projects)
    if sorted(setup_projects) != sorted(draft_projects):
        sys.exit("Invoice drafts must belong to the projects created in chat.")
    if (verified_chat != chat_count or verified_neg != neg_count
            or verified_general != general_count or verified_setup != setup_count
            or verified_shared != shared_count or verified_browser != browser_count):
        sys.exit(
            f"Journey thread count mismatch: verified chat={verified_chat}/{chat_count}, "
            f"negotiate_recovery={verified_neg}/{neg_count}, general_plan_recovery={verified_general}/{general_count}, "
            f"project_setup={verified_setup}/{setup_count}, shared_folders={verified_shared}/{shared_count}, "
            f"folder_browser={verified_browser}/{browser_count}."
        )
    if setup_count:
        if requests.count([400, "/api/v1/project-setup/browse"]) != setup_count:
            sys.exit("Expected exactly one unknown workspace response per setup journey.")
        if requests.count([200, "/api/v1/project-setup/apply"]) != 3 * setup_count:
            sys.exit("Expected exactly three confirmations per setup journey, including one after reopening.")
        for endpoint in ("/api/v1/project-setup/browse", "/api/v1/project-setup/preview", "/api/v1/project-setup/apply"):
            if [200, endpoint] not in requests:
                sys.exit(f"Missing successful project setup request for {endpoint}.")
    if shared_count or browser_count:
        expected_applies = 2 * (shared_count + browser_count)
        expected_min_previews = 4 * shared_count + 3 * browser_count
        if requests.count([409, "/api/v1/shared-folders/preview"]) != shared_count:
            sys.exit("Expected one failed shared-folder preview refresh per shared_folders journey.")
        if requests.count([409, "/api/v1/shared-folders/apply"]) != shared_count:
            sys.exit("Expected one expired shared-folder confirmation per shared_folders journey.")
        if requests.count([200, "/api/v1/shared-folders/apply"]) != expected_applies:
            sys.exit(
                f"Expected exactly {expected_applies} shared-folder confirmations (add + remove) "
                f"(observed {requests.count([200, '/api/v1/shared-folders/apply'])})."
            )
        if requests.count([200, "/api/v1/shared-folders/preview"]) < expected_min_previews:
            sys.exit("Expected cancel + confirm previews for shared folder journeys.")
        for endpoint in (
            "/api/v1/shared-folders/list",
            "/api/v1/shared-folders/preview",
            "/api/v1/shared-folders/apply",
            "/api/v1/project-setup/browse",
        ):
            if [200, endpoint] not in requests:
                sys.exit(f"Missing successful shared-folder journey request for {endpoint}.")
    if shared_count and not (root / "Work" / "Sample").is_dir():
        sys.exit("Stopping folder sharing must never delete Work/Sample on the Mac.")
    if browser_count:
        if not (root / "Studio" / "Clients" / "Sample").is_dir():
            sys.exit("Stopping folder sharing must never delete Studio/Clients/Sample on the Mac.")
        if requests.count([200, "/api/v1/shared-folders/browse"]) < 5 * browser_count:
            sys.exit("Expected remote folder browse navigation requests in folder_browser journey.")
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
