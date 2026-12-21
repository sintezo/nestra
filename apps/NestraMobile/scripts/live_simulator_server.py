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
    if (root / "workspace-mode").exists():
        env["NESTRA_JOURNEY_CODE_workspace"] = store.create_pairing_challenge(scopes=OWNER_SCOPES, ttl_seconds=300)["code"]
        destination.write_bytes(plistlib.dumps(config))
        return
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
        "hill_climb",
        "autonomous_delivery",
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


def serve(root: Path, journey: bool = False, workspace: bool = False) -> int:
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

            # QA-only disposable fixture for Journey #10 (`hill_climb`).
            # Stubs v0.26.0 climb draft, snapshot, SSE `event: climb`, and owner control endpoints
            # purely inside this test server without modifying host files or launching real workers.
            climb_fixture = _HillClimbJourneyFixture(root)
            climb_fixture.install(stack, nestra_ui._MissionControlHandler)

            # QA-only disposable fixture for Journey #11 (`autonomous_delivery`, v0.29-0.31).
            pipeline_fixture = _AutonomousDeliveryJourneyFixture(root)
            pipeline_fixture.install(stack, nestra_ui._MissionControlHandler)
            if workspace:
                _WorkspaceJourneyFixture(root).install(stack, nestra_ui._MissionControlHandler)
                (root / "workspace-mode").touch()
        return nestra_ui.main(["ui", "--port", "0", "--runs-root", str(root / "runs"),
                               "--auth-dir", str(root / "auth")])


class _WorkspaceJourneyFixture:
    """Standalone workspace-serve mode. No provider, experiment, worker or production approval runs."""

    def __init__(self, root: Path) -> None:
        import nestra_ui
        self.root = root
        self.lock = threading.Lock()
        self.threads = {}
        self.runs = {}
        self.requests = {}
        self.events = []
        self.show_result_card = True
        self.old = next(run for run in nestra_ui.discover_runs(root / "runs") if run["run_id"] == "spring")

    def record(self, action, thread_id, request_id):
        self.events.append([action, thread_id, request_id])
        (self.root / "workspace_events.json").write_text(json.dumps(self.events))

    def apply(self, value, body):
        import uuid
        action = body.get("action")
        rid = body.get("request_id")
        tid = value["thread_id"]
        jobs = value["jobs"]
        try:
            uuid.UUID(str(rid))
        except ValueError:
            return 400
        if rid in self.requests:
            if self.requests[rid] != (tid, body):
                return 409
            self.record("replay", tid, rid)
            return 200
        if action == "plan":
            if jobs or body.get("scope") != ["Sources"] or body.get("sessions") != 20:
                return 409
            goal = body["goal"]
            pl = goal.startswith("Zbuduj")
            limits = {k: body[k] for k in ("wall_s", "session_s", "sessions", "retries")}
            details = dict(scope=body["scope"], limits=limits, experiments=[dict(argv=["swift", "test"], timeout_s=60)])
            jobs.append(dict(id=rid, stage="draft", goal=goal, sha256="1"*64, run_key="", error="", mac_only=False,
                             summary=("Zakres · Sources\nGotowość · Dostęp potwierdzony" if pl else
                                      "Scope · Sources\nReadiness · Tools available"),
                             details=json.dumps(details, indent=2)))
        elif action == "link":
            old = value["runs"][0]
            if old["linked"] or old["run_key"] != body.get("run_key"):
                return 409
            old["linked"] = True
        elif action in ("review", "approve", "decline") and jobs:
            job = jobs[0]
            if job["id"] != body.get("job_id") or job["sha256"] != body.get("expected_sha256"):
                return 409
            if action == "review" and job["stage"] == "draft":
                job.update(stage="reviewing", sha256="2"*64)
            elif action == "decline" and job["stage"] in ("draft", "reviewed"):
                job.update(stage="declined")
            elif action == "approve" and job["stage"] == "reviewed":
                job.update(stage="approving")
            else:
                return 409
        else:
            return 400
        self.record(action, tid, rid)
        self.requests[rid] = (tid, body)
        # Persist before losing the response. A new request ID on retry is rejected.
        if action == "plan" and body["goal"].startswith("Build"):
            return 503
        return 202

    def install(self, stack, cls):
        original_node = cls._node_info_payload
        original_chat = cls._handle_chat_threads
        original_get, original_post = cls.do_GET, cls.do_POST

        def node(handler, ctx):
            result = original_node(handler, ctx)
            if "conversation_workspace" not in result["capabilities"]:
                result["capabilities"].append("conversation_workspace")
            return result

        def chat(handler, path, tail):
            if tail[1:] == ["turns", "turn_timeline", "stream"] and handler.command == "GET":
                if handler._authorize_private(path) is None:
                    return
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
                handler.end_headers()
                phases = ["Planuję na zapisanej wersji abcd1234", "NEGOTIATE R0: niezależne propozycje…",
                          "Neon · Odebrano wynik", "Astra · Odebrano wynik", "NEGOTIATE R1: konfrontacja propozycji…",
                          "Sprawdzam wpływ zmian", "Neon · Połączono", "Astra · Odebrano wynik"] + ["Neon · Odbieranie odpowiedzi"] * 40
                for seq, text in enumerate(phases, 1):
                    payload = dict(seq=seq, event="activity", text=text, ts="2026-01-01T00:00:00Z")
                    handler.wfile.write(f"id: {seq}\ndata: {json.dumps(payload)}\n\n".encode())
                handler.wfile.flush()
                time.sleep(18)
                return
            if len(tail) == 2 and tail[1] == "turns" and handler.command == "POST":
                ctx = handler._authorize_private(path)
                if ctx is None:
                    return
                body = handler._read_json_body(ctx)
                if body is None:
                    return
                if body.get("message") == "Porównaj układy ekranu rozmowy":
                    thread = dict(handler.server.chat_store.get_thread(tail[0]), language="pl")
                    turn = dict(turn_id="turn_timeline", thread_id=tail[0], status="running",
                                created_at=thread["created_at"], updated_at=thread["updated_at"], code_read_enabled=False)
                    return handler._send_json(202, dict(node_id=handler.server.node_id, turn=turn, thread=thread,
                                                        reused=False), ctx=ctx)
                with self.lock:
                    expected = {"Review my changes": "challenge", "Review my changes?": None}
                    text = body.get("message", "")
                    valid = text in expected and body.get("intent") == expected[text]
                    if not valid:
                        print("Unexpected synthetic turn", repr(text), body.get("intent"), flush=True)
                    self.record(("question" if text.endswith("?") else "challenge") if valid else "wrong_route",
                                tail[0], body.get("client_turn_id"))
                return handler._send_json(409, {"error": "simulated_failure"}, ctx=ctx)
            if len(tail) != 2 or tail[1] != "workspace":
                return original_chat(handler, path, tail)
            ctx = handler._authorize_private(path)
            if ctx is None:
                return
            if not set(OWNER_SCOPES).issubset(ctx.principal.scopes):
                return handler._send_json(403, {"error": "insufficient_scope"}, ctx=ctx)
            tid = tail[0]
            thread = handler.server.chat_store.get_thread(tid)
            if thread.get("project_id") != "garden":
                return handler._send_json(404, {"error": "project_missing"}, ctx=ctx)
            body = handler._read_json_body(ctx) if handler.command == "POST" else None
            if handler.command == "POST" and body is None:
                return
            with self.lock:
                old = dict(run_key=self.old["run_key"], title="Build a garden journal", status="COMPLETED", linked=False)
                value = self.threads.setdefault(tid, dict(node_id=handler.server.node_id, thread_id=tid,
                    project_id="garden", project_uid=thread["project_uid"], jobs=[], runs=[old]))
                if body is None and value["jobs"] and value["jobs"][0]["stage"] == "reviewing":
                    job = value["jobs"][0]
                    job.update(stage="reviewed", summary=job["summary"] + "\nNeon + Astra · swift test passed")
                if body is None and value["jobs"] and value["jobs"][0]["stage"] == "approving":
                    job = value["jobs"][0]
                    key = "workspace-" + job["id"]
                    job.update(stage="approved", run_key=key)
                    value["runs"].append(dict(run_key=key, title=job["goal"], status="READY", linked=True))
                    self.runs[key] = dict(node_id=value["node_id"], run_key=key, run_id=key, host_name="Garden Mac",
                                      goal=job["goal"], status="READY", persisted_status="READY", is_running=False,
                                      milestones_done=0, milestones_total=1, sessions_used=0, sessions_limit=20,
                                      wall_used_s=0, approved_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
                status = self.apply(value, body) if body is not None else 200
                payload = value if status < 300 else {"error": "simulated_failure"}
                return handler._send_json(status, payload, ctx=ctx)

        def get(handler):
            path = urlsplit(handler.path).path
            if path == "/api/v1/runs":
                original_send = handler._send_json

                def with_runs(code, payload, ctx=None):
                    if code == 200 and isinstance(payload.get("runs"), list):
                        with self.lock:
                            payload = {**payload, "runs": [dict(row) for row in self.runs.values()] + payload["runs"]}
                    return original_send(code, payload, ctx=ctx)

                with patch.object(handler, "_send_json", with_runs):
                    return original_get(handler)
            # Show the linked result with cards, then simulate an older host on the next visit.
            if path == "/api/v1/runs/" + self.old["run_key"]:
                original_send = handler._send_json

                def legacy_detail(code, payload, ctx=None):
                    if code == 200:
                        payload = dict(payload)
                        with self.lock:
                            if self.show_result_card:
                                payload["presentation"] = dict(schema=1, sections=["sessions", "duration"])
                                self.show_result_card = False
                            else:
                                payload.pop("presentation", None)
                    return original_send(code, payload, ctx=ctx)

                with patch.object(handler, "_send_json", legacy_detail):
                    return original_get(handler)
            match = re.fullmatch(r"/api/v1/runs/(workspace-[^/]+)(/events)?", path)
            if not match or match[1] not in self.runs:
                return original_get(handler)
            ctx = handler._authorize(method="GET", path=path, required_scope="read")
            if ctx is None:
                return
            if match[2]:
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            with self.lock:
                detail = dict(self.runs[match[1]], project_id="garden", branch="garden", wall_limit_s=7200,
                              milestones=[dict(id="M1", title="Plan spring planting")],
                              journal=[], pending_answers=[], answered_questions={},
                              committed_answers_by_idem={}, evidence=dict(images=[], challenges=[], worker_logs=[],
                                  has_final_report=False, has_digest=False))
                # Simulate a host upgrade between the initial GET and the Start response.
                order = (["sessions", "duration"] if detail["is_running"]
                         else ["duration", "sessions", "progress", "milestones"])
                detail["presentation"] = dict(schema=1, sections=order)
            return handler._send_json(200, detail, ctx=ctx)

        def post(handler):
            path = urlsplit(handler.path).path
            match = re.fullmatch(r"/api/v1/runs/(workspace-[^/]+)/actions/start", path)
            if not match:
                return original_post(handler)
            ctx = handler._authorize(method="POST", path=path, required_scope="decide")
            if ctx is None or handler._read_json_body(ctx) is None:
                return
            with self.lock:
                key = match[1]
                row = self.runs.get(key)
                if not row or row["status"] != "READY":
                    return handler._send_json(409, {"error": "not_ready"}, ctx=ctx)
                row.update(status="RUNNING", persisted_status="RUNNING", is_running=True, sessions_used=1)
                tid = next(t for t, w in self.threads.items() if w["jobs"] and w["jobs"][0]["run_key"] == key)
                self.record("start", tid, key)
                return handler._send_json(200, dict(ok=True, started=True, run_key=key, status="RUNNING"), ctx=ctx)

        for name, method in [("_node_info_payload", node), ("_handle_chat_threads", chat), ("do_GET", get), ("do_POST", post)]:
            stack.enter_context(patch.object(cls, name, method))


def check_workspace(root: Path) -> None:
    events = json.loads((root / "workspace_events.json").read_text())
    actions = [row[0] for row in events]
    if actions != ["plan", "decline", "plan", "replay", "review", "approve", "start", "link", "challenge", "question"]:
        sys.exit(f"Unexpected workspace journey actions: {actions}")
    if (events[2][2] != events[3][2] or len({row[1] for row in events[:2]}) != 1
            or len({row[1] for row in events[2:8]}) != 1 or any(row[1] != events[0][1] for row in events[8:]) or events[1][1] == events[2][1]):
        sys.exit("Workspace retries or thread identity changed unexpectedly.")
    if events[-1][2] == events[-2][2] or sum(json.loads(line)[1].endswith("/turns") for line in (root / "requests").read_text().splitlines()) != 2:
        sys.exit("Workspace goal also sent as an ordinary turn.")


class _HillClimbJourneyFixture:
    """Disposable QA-only stub for Journey #10 (`hill_climb`).

    Assumptions documented for iOS QA verification:
    - Intercepts `'Przyspiesz otwieranie czatu do 200 ms przez 30 minut'` in the `garden` project chat
      to inject a canned `schema_version: "0.7"`, `plan_kind: "hill_climb"` draft & `plan_card`.
    - Stubs `/api/v1/node` capability `"hill_climb"`, `/api/v1/drafts/<id>/approve`,
      `/api/v1/runs/<key>`, `/api/v1/runs/<key>/climb`, `/api/v1/runs/<key>/events` (`event: climb`),
      `/api/v1/runs/<key>/actions/start`, and `/api/v1/runs/<key>/actions/climb` in memory.
    - Never launches real workers, never touches git worktrees, and isolates each run per thread
      so Light and Dark appearances run cleanly back-to-back without affecting journeys 1-9.
    """

    PROMPT = "Przyspiesz otwieranie czatu do 200 ms przez 30 minut"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.lock = threading.Lock()
        self.counter = 0
        self.threads: dict[str, dict] = {}
        self.drafts: dict[str, dict] = {}
        self.runs: dict[str, dict] = {}
        self.actions_log: list[dict] = []

    def _persist_meta(self) -> None:
        meta = {
            "threads": {
                tid: {
                    "project_id": entry["project_id"],
                    "prompt": entry["prompt"],
                    "draft_id": entry["draft_id"],
                    "run_key": entry.get("run_key"),
                }
                for tid, entry in self.threads.items()
            },
            "actions": list(self.actions_log),
        }
        (self.root / "hill_climb_fixture.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def _head_sha(self) -> str:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=self.root / "garden",
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    @staticmethod
    def _objective() -> dict:
        return {
            "profile": "app_chat",
            "metric": "p95",
            "unit": "ms",
            "direction": "min",
            "target": 200.0,
            "min_delta": 15.0,
            "max_trials": 8,
            "patience": 3,
            "wall_s": 1800,
            "authors": ["astra", "neon"],
            "guards": [
                "Zero niezamierzonych uruchomień po odmowie",
                "Zestaw bezpieczeństwa PL/EN 100%",
            ],
            "sampling": "paired_ab",
            "context_policy": "balanced",
            "review_policy": "evidence_v3",
            "objective_sha256": "c1a2b3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90",
        }

    @classmethod
    def _initial_running_snapshot(cls) -> dict:
        from nestra_efficiency import efficiency_snapshot
        snapshot = {
            "objective": cls._objective(),
            "seq": 7,
            "status": "IN_PROGRESS",
            "reason": "",
            "baseline": 430.0,
            "best": 212.0,
            "elapsed_s": 1180,
            "active_author": "astra",
            "verified": False,
            "holdout": None,
            "app_performance": {
                "scenario": "app_chat",
                "p50_ms": 148.0,
                "p95_ms": 212.0,
                "samples": 24,
                "phases_ms": {
                    "network": 42.0,
                    "host": 58.0,
                    "decode": 19.0,
                    "render": 29.0,
                },
                "memory_mb": 134.5,
                "hitches_ms_per_min": 14.0,
                "energy": None,
                "source": "host_sandbox",
                "verified": False,
            },
            "trials": [
                {
                    "trial": 1,
                    "author": "astra",
                    "score": 334.0,
                    "before": 430.0,
                    "after": 334.0,
                    "gain": 96.0,
                    "elapsed_s": 180,
                    "outcome": "kept",
                    "hypothesis": "Wyświetl najnowsze wiadomości przed wczytaniem pełnej historii.",
                    "changed_files": 2,
                    "reviewer": "neon",
                    "app_performance": {
                        "scenario": "app_chat",
                        "p50_ms": 218.0,
                        "p95_ms": 334.0,
                        "samples": 24,
                        "phases_ms": {"network": 48.0, "host": 76.0, "decode": 36.0, "render": 58.0},
                        "memory_mb": 168.0,
                        "hitches_ms_per_min": 31.0,
                        "energy": None,
                        "source": "host_sandbox",
                        "verified": False,
                    },
                },
                {
                    "trial": 2,
                    "author": "neon",
                    "score": 322.0,
                    "before": 334.0,
                    "after": 334.0,
                    "gain": 0.0,
                    "elapsed_s": 150,
                    "outcome": "challenge",
                    "hypothesis": "Skróć czas dekodowania (niepotwierdzone zastrzeżenie recenzenta nadal blokuje zmianę).",
                    "changed_files": 1,
                    "reviewer": "astra",
                    "app_performance": {
                        "scenario": "app_chat",
                        "p50_ms": 210.0,
                        "p95_ms": 322.0,
                        "samples": 24,
                        "phases_ms": {"network": 47.0, "host": 74.0, "decode": 34.0, "render": 55.0},
                        "memory_mb": 165.0,
                        "hitches_ms_per_min": 29.0,
                        "energy": None,
                        "source": "host_sandbox",
                        "verified": False,
                    },
                },
                {
                    "trial": 3,
                    "author": "astra",
                    "score": 296.0,
                    "before": 334.0,
                    "after": 334.0,
                    "gain": 0.0,
                    "elapsed_s": 140,
                    "outcome": "guard",
                    "hypothesis": "Pominięcie kontroli dostępu naruszyło zasady wyświetlania danych.",
                    "changed_files": 2,
                    "reviewer": "neon",
                    "app_performance": {
                        "scenario": "app_chat",
                        "p50_ms": 195.0,
                        "p95_ms": 296.0,
                        "samples": 24,
                        "phases_ms": {"network": 46.0, "host": 69.0, "decode": 31.0, "render": 49.0},
                        "memory_mb": 158.0,
                        "hitches_ms_per_min": 26.0,
                        "energy": None,
                        "source": "host_sandbox",
                        "verified": False,
                    },
                },
                {
                    "trial": 4,
                    "author": "neon",
                    "score": None,
                    "before": 334.0,
                    "after": 334.0,
                    "gain": 0.0,
                    "elapsed_s": 110,
                    "outcome": "infra",
                    "hypothesis": "Przerwany pomiar w izolowanym środowisku (brak metryki).",
                    "changed_files": 1,
                    "reviewer": None,
                    "app_performance": None,
                },
                {
                    "trial": 5,
                    "author": "neon",
                    "score": 248.0,
                    "before": 334.0,
                    "after": 248.0,
                    "gain": 86.0,
                    "elapsed_s": 170,
                    "outcome": "kept",
                    "hypothesis": "Przechowuj sformatowane wiadomości w pamięci.",
                    "changed_files": 2,
                    "reviewer": "astra",
                    "app_performance": {
                        "scenario": "app_chat",
                        "p50_ms": 172.0,
                        "p95_ms": 248.0,
                        "samples": 24,
                        "phases_ms": {"network": 44.0, "host": 64.0, "decode": 25.0, "render": 39.0},
                        "memory_mb": 146.0,
                        "hitches_ms_per_min": 19.0,
                        "energy": None,
                        "source": "host_sandbox",
                        "verified": False,
                    },
                },
                {
                    "trial": 6,
                    "author": "astra",
                    "score": 226.0,
                    "before": 248.0,
                    "after": 248.0,
                    "gain": 0.0,
                    "elapsed_s": 130,
                    "outcome": "challenge",
                    "hypothesis": "Przyspiesz odświeżanie wierszy skrótem routingu (zablokowane po odtworzeniu błędów).",
                    "changed_files": 2,
                    "reviewer": "neon",
                    "app_performance": {
                        "scenario": "app_chat",
                        "p50_ms": 158.0,
                        "p95_ms": 226.0,
                        "samples": 24,
                        "phases_ms": {"network": 43.0, "host": 61.0, "decode": 22.0, "render": 32.0},
                        "memory_mb": 140.0,
                        "hitches_ms_per_min": 16.0,
                        "energy": None,
                        "source": "host_sandbox",
                        "verified": False,
                    },
                },
                {
                    "trial": 7,
                    "author": "astra",
                    "score": 212.0,
                    "before": 248.0,
                    "after": 212.0,
                    "gain": 36.0,
                    "elapsed_s": 190,
                    "outcome": "kept",
                    "hypothesis": "Naprawa #6: zachowaj odpowiedzi informacyjne w czacie i odświeżaj tylko zmienione wiersze.",
                    "changed_files": 2,
                    "reviewer": "neon",
                    "app_performance": {
                        "scenario": "app_chat",
                        "p50_ms": 148.0,
                        "p95_ms": 212.0,
                        "samples": 24,
                        "phases_ms": {"network": 42.0, "host": 58.0, "decode": 19.0, "render": 29.0},
                        "memory_mb": 134.5,
                        "hitches_ms_per_min": 14.0,
                        "energy": None,
                        "source": "host_sandbox",
                        "verified": False,
                    },
                },
            ],
            "review_checks": [
                {
                    "trial": 1,
                    "author": "astra",
                    "reviewer": "neon",
                    "verdict": "approved",
                    "veto_code": None,
                    "evidence": "passed",
                    "cases": [],
                    "repair_of": None,
                    "outcome": "kept",
                },
                {
                    "trial": 2,
                    "author": "neon",
                    "reviewer": "astra",
                    "verdict": "veto",
                    "veto_code": "scope",
                    "evidence": "unconfirmed",
                    "cases": [],
                    "repair_of": None,
                    "outcome": "challenge",
                },
                {
                    "trial": 3,
                    "author": "astra",
                    "reviewer": "neon",
                    "verdict": "approved",
                    "veto_code": None,
                    "evidence": "reproduced",
                    "cases": [
                        {
                            "id": "project-settings",
                            "message": "Initialize project settings page",
                            "expected": "chat",
                            "actual": "project_setup",
                        }
                    ],
                    "repair_of": None,
                    "outcome": "guard",
                },
                {
                    "trial": 5,
                    "author": "neon",
                    "reviewer": "astra",
                    "verdict": "approved",
                    "veto_code": None,
                    "evidence": "passed",
                    "cases": [],
                    "repair_of": None,
                    "outcome": "kept",
                },
                {
                    "trial": 6,
                    "author": "astra",
                    "reviewer": "neon",
                    "verdict": "veto",
                    "veto_code": "regression",
                    "evidence": "reproduced",
                    "cases": [
                        {
                            "id": "folder-sort-pl",
                            "message": "Dodaj sortowanie do udostępnionych folderów",
                            "expected": "chat",
                            "actual": "shared_folders",
                        },
                        {
                            "id": "folder-sort",
                            "message": "Add sorting to shared folders",
                            "expected": "chat",
                            "actual": "shared_folders",
                        },
                        {
                            "id": "cmd-show-projekty",
                            "message": "Show projekty",
                            "expected": "list_projects",
                            "actual": "chat",
                        },
                    ],
                    "repair_of": None,
                    "outcome": "challenge",
                },
                {
                    "trial": 7,
                    "author": "astra",
                    "reviewer": "neon",
                    "verdict": "approved",
                    "veto_code": None,
                    "evidence": "passed",
                    "cases": [],
                    "repair_of": 6,
                    "outcome": "kept",
                },
            ],
            "agents": [
                {
                    "author": "astra",
                    "attempts": 4,
                    "valid": 4,
                    "kept": 2,
                    "infra": 0,
                    "reviews": 2,
                    "vetoes": 1,
                    "gain": 132.0,
                    "median_gain": 66.0,
                    "elapsed_s": 640,
                },
                {
                    "author": "neon",
                    "attempts": 3,
                    "valid": 2,
                    "kept": 1,
                    "infra": 1,
                    "reviews": 4,
                    "vetoes": 1,
                    "gain": 86.0,
                    "median_gain": 86.0,
                    "elapsed_s": 430,
                },
            ],
            "calls": [
                {"attempt": 1, "stage": "propose", "author": "astra", "elapsed_s": 92.0, "tokens": 7400, "failure": None},
                {"attempt": 1, "stage": "review", "author": "neon", "elapsed_s": 28.0, "tokens": 2600, "failure": None},
                {"attempt": 2, "stage": "propose", "author": "neon", "elapsed_s": 88.0, "tokens": 6900, "failure": None},
                {"attempt": 2, "stage": "review", "author": "astra", "elapsed_s": 24.0, "tokens": 2100, "failure": None},
                {"attempt": 3, "stage": "propose", "author": "astra", "elapsed_s": 84.0, "tokens": 7100, "failure": None},
                {"attempt": 3, "stage": "review", "author": "neon", "elapsed_s": 22.0, "tokens": 2200, "failure": None},
                {"attempt": 4, "stage": "propose", "author": "neon", "elapsed_s": 110.0, "tokens": None, "failure": "idle_timeout"},
                {"attempt": 5, "stage": "propose", "author": "neon", "elapsed_s": 96.0, "tokens": 7600, "failure": None},
                {"attempt": 5, "stage": "review", "author": "astra", "elapsed_s": 24.0, "tokens": 2400, "failure": None},
                {"attempt": 6, "stage": "propose", "author": "astra", "elapsed_s": 94.0, "tokens": 7800, "failure": None},
                {"attempt": 6, "stage": "review", "author": "neon", "elapsed_s": 25.0, "tokens": 2500, "failure": None},
                {"attempt": 7, "stage": "propose", "author": "astra", "elapsed_s": 102.0, "tokens": 8200, "failure": None},
                {"attempt": 7, "stage": "review", "author": "neon", "elapsed_s": 26.0, "tokens": 2600, "failure": None},
            ],
        }
        snapshot["efficiency"] = efficiency_snapshot(snapshot["calls"], snapshot["trials"], False)
        return snapshot

    def install(self, stack: ExitStack, handler_cls) -> None:
        fixture = self
        orig_do_get = handler_cls.do_GET
        orig_do_post = handler_cls.do_POST
        orig_chat = handler_cls._handle_chat_threads

        def patched_chat(handler, path: str, tail: list[str]) -> None:
            if handler.command == "POST" and len(tail) == 2 and tail[1] == "turns":
                ctx = handler._authorize_private(path)
                if ctx is None:
                    return
                body = handler._read_json_body(ctx)
                if body is None:
                    return
                msg_text = str(body.get("message") or "").strip()
                if msg_text == fixture.PROMPT:
                    thread_id = tail[0]
                    thread = handler.server.chat_store.get_thread(thread_id)
                    project_id = body.get("project_id") or thread.get("project_id") or "garden"
                    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    with fixture.lock:
                        fixture.counter += 1
                        idx = fixture.counter
                        draft_id = f"climb-draft-{idx}"
                        turn_id = f"climb-turn-{idx}"
                        plan_sha = f"{idx:064x}"
                        head_sha = fixture._head_sha()
                        objective = fixture._objective()
                        goal = fixture.PROMPT
                        draft = {
                            "draft_id": draft_id,
                            "version": 1,
                            "schema_version": "0.7",
                            "plan_kind": "hill_climb",
                            "immutable": True,
                            "node_id": handler.server.node_id,
                            "project_id": project_id,
                            "base_commit": head_sha,
                            "plan_sha256": plan_sha,
                            "suggested_run_id": f"chat-speed-{idx}",
                            "planner_status": "llm",
                            "goal": goal,
                            "milestones": [],
                            "criteria": [
                                {
                                    "id": "C1",
                                    "text": "Czas otwarcia czatu p95 ≤ 200 ms przy 100% zgodności kontroli bezpieczeństwa.",
                                    "check": ["python3", "-m", "unittest"],
                                    "behavioral": False,
                                }
                            ],
                            "permissions": {"allowed_scope": ["skill/scripts/nestra_chat.py"]},
                            "limits": {"wall_s": 1800, "sessions": 8, "retries": 1, "session_s": 240},
                            "secrets": [],
                            "created_at": now,
                            "approved": False,
                            "approved_run_key": None,
                            "reviewed_on_mac": True,
                            "execution_gate": "ready",
                            "execution_gate_reason": None,
                            "climb": objective,
                        }
                        plan_card = {
                            "draft_id": draft_id,
                            "project_id": project_id,
                            "goal": goal,
                            "milestone_count": 0,
                            "plan_sha256": plan_sha,
                            "execution_gate": "ready",
                            "execution_gate_reason": None,
                            "approved": False,
                            "node_id": handler.server.node_id,
                            "approved_run_key": None,
                            "plan_kind": "hill_climb",
                            "climb": objective,
                        }
                        user_msg = {
                            "message_id": f"climb-u-{idx}",
                            "role": "user",
                            "content": msg_text,
                            "created_at": now,
                            "turn_id": turn_id,
                        }
                        asst_msg = {
                            "message_id": f"climb-a-{idx}",
                            "role": "assistant",
                            "content": "Przygotowałem kartę optymalizacji dla projektu Garden Journal (cel ≤ 200 ms, limit 30 min, 8 prób). Sprawdź granice i zatwierdź przez Face ID.",
                            "created_at": now,
                            "model_status": "host",
                            "turn_id": turn_id,
                            "plan_card": plan_card,
                        }
                        turn_obj = {
                            "turn_id": turn_id,
                            "thread_id": thread_id,
                            "client_turn_id": body.get("client_turn_id"),
                            "status": "completed",
                            "user_message_id": user_msg["message_id"],
                            "assistant_message_id": asst_msg["message_id"],
                            "code_read_enabled": True,
                            "plan_card": plan_card,
                            "error": None,
                            "created_at": now,
                            "updated_at": now,
                            "routed_action": "hill_climb_draft",
                        }
                        events = [
                            {"seq": 1, "ts": now, "event": "activity", "text": "Sprawdzam profil szybkości czatu…"},
                            {"seq": 2, "ts": now, "event": "completed", "assistant_message": asst_msg, "plan_card": plan_card},
                        ]
                        updated_thread = dict(thread)
                        updated_thread["language"] = "pl"
                        updated_thread["project_id"] = project_id
                        updated_thread["message_count"] = 2
                        updated_thread["last_message_preview"] = asst_msg["content"]
                        updated_thread["linked_draft_ids"] = [draft_id]

                        fixture.drafts[draft_id] = draft
                        fixture.threads[thread_id] = {
                            "project_id": project_id,
                            "prompt": msg_text,
                            "draft_id": draft_id,
                            "turn_id": turn_id,
                            "turn": turn_obj,
                            "messages": [user_msg, asst_msg],
                            "events": events,
                            "plan_card": plan_card,
                            "run_key": None,
                        }
                        fixture._persist_meta()
                    handler._send_json(
                        202,
                        {
                            "node_id": handler.server.node_id,
                            "turn": turn_obj,
                            "user_message": user_msg,
                            "thread": updated_thread,
                            "reused": False,
                        },
                        ctx=ctx,
                    )
                    return
                # Non-climb message: fall back by re-injecting the parsed body into original handler.
                raw_re = json.dumps(body, ensure_ascii=False).encode("utf-8")
                from io import BytesIO
                handler.rfile = BytesIO(raw_re)
                if "Content-Length" in handler.headers:
                    del handler.headers["Content-Length"]
                handler.headers["Content-Length"] = str(len(raw_re))
                return orig_chat(handler, path, tail)

            if handler.command == "GET" and tail and tail[0] in fixture.threads:
                ctx = handler._authorize_private(path)
                if ctx is None:
                    return
                with fixture.lock:
                    entry = fixture.threads[tail[0]]
                    if len(tail) == 2 and tail[1] == "messages":
                        handler._send_json(
                            200,
                            {
                                "node_id": handler.server.node_id,
                                "thread_id": tail[0],
                                "messages": entry["messages"],
                            },
                            ctx=ctx,
                        )
                        return
                    if len(tail) == 3 and tail[1] == "turns" and tail[2] == entry["turn_id"]:
                        handler._send_json(
                            200,
                            {
                                "node_id": handler.server.node_id,
                                "turn": entry["turn"],
                                "events": entry["events"],
                            },
                            ctx=ctx,
                        )
                        return
                    if len(tail) == 4 and tail[1] == "turns" and tail[2] == entry["turn_id"] and tail[3] == "stream":
                        handler.send_response(200)
                        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
                        handler.send_header("Cache-Control", "no-cache")
                        handler.end_headers()
                        for ev in entry["events"]:
                            frame = f"id: {ev['seq']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
                            handler.wfile.write(frame)
                            handler.wfile.flush()
                        return
            return orig_chat(handler, path, tail)

        def patched_do_get(handler) -> None:
            path = urlsplit(handler.path).path
            parts = [p for p in path.strip("/").split("/") if p]

            if path == "/api/v1/node":
                orig_send = handler._send_json

                def send_with_cap(code, payload, ctx=None):
                    if code == 200 and isinstance(payload, dict):
                        caps = list(payload.get("capabilities") or [])
                        if "hill_climb" not in caps:
                            caps.append("hill_climb")
                        payload = {**payload, "capabilities": caps}
                    return orig_send(code, payload, ctx=ctx)

                handler._send_json = send_with_cap
                try:
                    return orig_do_get(handler)
                finally:
                    handler._send_json = orig_send

            if path == "/api/v1/drafts":
                orig_send = handler._send_json

                def send_with_drafts(code, payload, ctx=None):
                    if code == 200 and isinstance(payload, dict) and isinstance(payload.get("drafts"), list):
                        with fixture.lock:
                            extra = list(fixture.drafts.values())
                        payload = {**payload, "drafts": extra + list(payload["drafts"])}
                    return orig_send(code, payload, ctx=ctx)

                handler._send_json = send_with_drafts
                try:
                    return orig_do_get(handler)
                finally:
                    handler._send_json = orig_send

            if path == "/api/v1/runs":
                orig_send = handler._send_json

                def send_with_runs(code, payload, ctx=None):
                    if code == 200 and isinstance(payload, dict) and isinstance(payload.get("runs"), list):
                        with fixture.lock:
                            extra = [r["summary"] for r in fixture.runs.values()]
                        payload = {**payload, "runs": extra + list(payload["runs"])}
                    return orig_send(code, payload, ctx=ctx)

                handler._send_json = send_with_runs
                try:
                    return orig_do_get(handler)
                finally:
                    handler._send_json = orig_send

            if len(parts) == 4 and parts[:3] == ["api", "v1", "runs"] and parts[3] in fixture.runs:
                ctx = handler._authorize(method="GET", path=path, required_scope="read")
                if ctx is None:
                    return
                with fixture.lock:
                    detail = dict(fixture.runs[parts[3]]["detail"])
                    detail["climb"] = dict(fixture.runs[parts[3]]["climb"])
                handler._send_json(200, detail, ctx=ctx)
                return

            if len(parts) == 5 and parts[:3] == ["api", "v1", "runs"] and parts[4] == "climb" and parts[3] in fixture.runs:
                ctx = handler._authorize(method="GET", path=path, required_scope="read")
                if ctx is None:
                    return
                with fixture.lock:
                    snap = dict(fixture.runs[parts[3]]["climb"])
                handler._send_json(
                    200,
                    {"node_id": handler.server.node_id, "run_key": parts[3], "climb": snap},
                    ctx=ctx,
                )
                return

            if len(parts) == 5 and parts[:3] == ["api", "v1", "runs"] and parts[4] == "events" and parts[3] in fixture.runs:
                ctx = handler._authorize(method="GET", path=path, required_scope="read")
                if ctx is None:
                    return
                run_key = parts[3]
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
                handler.send_header("Cache-Control", "no-cache")
                handler.end_headers()
                last_seq = -1
                deadline = time.monotonic() + 25.0
                try:
                    while time.monotonic() < deadline:
                        with fixture.lock:
                            run_rec = fixture.runs.get(run_key)
                            snap = dict(run_rec["climb"]) if run_rec else None
                        if snap is None:
                            break
                        if snap["seq"] > last_seq:
                            last_seq = snap["seq"]
                            payload = json.dumps(
                                {"node_id": handler.server.node_id, "run_key": run_key, "climb": snap},
                                ensure_ascii=False,
                            )
                            frame = f"id: {last_seq}\nevent: climb\ndata: {payload}\n\n".encode("utf-8")
                            handler.wfile.write(frame)
                            handler.wfile.flush()
                        time.sleep(0.25)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return

            return orig_do_get(handler)

        def patched_do_post(handler) -> None:
            path = urlsplit(handler.path).path
            parts = [p for p in path.strip("/").split("/") if p]

            if len(parts) == 5 and parts[:3] == ["api", "v1", "drafts"] and parts[4] == "approve" and parts[3] in fixture.drafts:
                ctx = handler._authorize(method="POST", path=path, required_scope="decide")
                if ctx is None:
                    return
                body = handler._read_json_body(ctx)
                if body is None:
                    return
                draft_id = parts[3]
                with fixture.lock:
                    draft = fixture.drafts[draft_id]
                    if draft["approved"]:
                        handler._send_json(409, {"error": "draft_already_approved"}, ctx=ctx)
                        return
                    if body.get("plan_sha256") != draft["plan_sha256"] or body.get("base_commit") != draft["base_commit"]:
                        handler._send_json(409, {"error": "plan_hash_mismatch"}, ctx=ctx)
                        return
                    run_id = str(body.get("run_id") or draft["suggested_run_id"])
                    run_key = f"climb-run-{draft_id.split('-')[-1]}"
                    branch = f"nestra/{run_id}"
                    draft["approved"] = True
                    draft["approved_run_key"] = run_key
                    for entry in fixture.threads.values():
                        if entry["draft_id"] == draft_id:
                            entry["plan_card"]["approved"] = True
                            entry["plan_card"]["approved_run_key"] = run_key
                            entry["run_key"] = run_key
                    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    initial_snap = {
                        "objective": fixture._objective(),
                        "seq": 1,
                        "status": "READY",
                        "reason": "",
                        "baseline": None,
                        "best": None,
                        "elapsed_s": 0,
                        "active_author": None,
                        "verified": False,
                        "holdout": None,
                        "trials": [],
                        "review_checks": [],
                        "agents": [],
                    }
                    summary = {
                        "node_id": handler.server.node_id,
                        "run_key": run_key,
                        "host_name": "Garden Mac",
                        "run_id": run_id,
                        "status": "READY",
                        "persisted_status": "READY",
                        "is_running": False,
                        "goal": draft["goal"],
                        "reason": None,
                        "milestones_done": 0,
                        "milestones_total": 1,
                        "sessions_used": 0,
                        "sessions_limit": 8,
                        "wall_used_s": 0,
                        "approved_at": now,
                    }
                    detail = {
                        **summary,
                        "project_id": draft["project_id"],
                        "branch": branch,
                        "milestones": [],
                        "wall_limit_s": 1800,
                        "evidence": {
                            "images": [],
                            "challenges": [],
                            "worker_logs": [],
                            "has_final_report": False,
                            "has_digest": False,
                        },
                        "journal": [
                            {"seq": 1, "ts": now, "event": "START", "note": "Zatwierdzono plan optymalizacji."}
                        ],
                        "live_activity": [{"id": "pulse-1", "ts": now, "actor": "Astra", "phase": "running",
                                           "summary": "Proposal · Tool activity · 3 updates · 2 tool events"}],
                        "pending_answers": [],
                        "answered_questions": {},
                        "committed_answers_by_idem": {},
                    }
                    fixture.runs[run_key] = {"summary": summary, "detail": detail, "climb": initial_snap}
                    fixture._persist_meta()
                handler._send_json(
                    201,
                    {"approved": True, "run_key": run_key, "run_id": run_id, "branch": branch},
                    ctx=ctx,
                )
                return

            if len(parts) == 6 and parts[:3] == ["api", "v1", "runs"] and parts[4] == "actions" and parts[3] in fixture.runs:
                ctx = handler._authorize(method="POST", path=path, required_scope="decide")
                if ctx is None:
                    return
                body = handler._read_json_body(ctx)
                if body is None:
                    return
                run_key = parts[3]
                action_seg = parts[5]
                if action_seg == "start":
                    with fixture.lock:
                        rec = fixture.runs[run_key]
                        rec["climb"] = fixture._initial_running_snapshot()
                        rec["summary"]["status"] = "RUNNING"
                        rec["summary"]["persisted_status"] = "RUNNING"
                        rec["summary"]["is_running"] = True
                        rec["summary"]["sessions_used"] = 1
                        rec["summary"]["wall_used_s"] = 1080
                        rec["detail"].update(rec["summary"])
                    handler._send_json(
                        200,
                        {"ok": True, "started": True, "run_key": run_key, "status": "RUNNING"},
                        ctx=ctx,
                    )
                    return
                if action_seg == "climb":
                    action = str(body.get("action") or "")
                    req_seq = body.get("seq")
                    if action not in ("pause", "resume", "finish", "cancel", "keep", "discard"):
                        handler._send_json(400, {"error": "invalid_climb_action"}, ctx=ctx)
                        return
                    with fixture.lock:
                        rec = fixture.runs[run_key]
                        snap = rec["climb"]
                        if req_seq != snap["seq"]:
                            handler._send_json(409, {"error": "stale_climb"}, ctx=ctx)
                            return
                        snap["seq"] += 1
                        if action == "pause":
                            snap["status"] = "INTERRUPTED"
                            snap["reason"] = "paused"
                            snap["active_author"] = None
                            rec["summary"]["status"] = "PAUSED"
                            rec["summary"]["is_running"] = False
                        elif action == "resume":
                            snap["status"] = "IN_PROGRESS"
                            snap["reason"] = ""
                            snap["active_author"] = "neon"
                            rec["summary"]["status"] = "RUNNING"
                            rec["summary"]["is_running"] = True
                        elif action == "finish":
                            snap["status"] = "COMPLETED"
                            snap["reason"] = "owner_finish"
                            from nestra_efficiency import efficiency_snapshot
                            snap["verified"] = True
                            snap["cross_review"] = dict(authors=["astra", "neon"], reviewer="neon",
                                                        decision="approved", separated=False)
                            snap["calls"].append({"attempt": 0, "stage": "final", "author": "neon",
                                                  "elapsed_s": 18.0, "tokens": 1900, "failure": None})
                            snap["efficiency"] = efficiency_snapshot(snap["calls"], snap["trials"], True)
                            snap["holdout"] = 197.0
                            snap["holdout_baseline"] = 429.0
                            snap["active_author"] = None
                            rec["summary"]["status"] = "COMPLETED"
                            rec["summary"]["is_running"] = False
                        elif action == "cancel":
                            snap["status"] = "CANCELLED"
                            snap["reason"] = "cancelled"
                            snap["active_author"] = None
                            rec["summary"]["status"] = "STOPPED"
                            rec["summary"]["is_running"] = False
                        elif action == "keep":
                            snap["decision"] = "keep"
                            snap["reason"] = "owner_finish"
                            rec["summary"]["status"] = "COMPLETED"
                            rec["summary"]["is_running"] = False
                        elif action == "discard":
                            snap["decision"] = "discard"
                            snap["reason"] = "owner_finish"
                            rec["summary"]["status"] = "COMPLETED"
                            rec["summary"]["is_running"] = False
                        rec["detail"].update(rec["summary"])
                        fixture.actions_log.append({"run_key": run_key, "action": action, "seq": snap["seq"]})
                        fixture._persist_meta()
                    handler._send_json(200, {"ok": True}, ctx=ctx)
                    return

            return orig_do_post(handler)

        stack.enter_context(patch.object(handler_cls, "_handle_chat_threads", patched_chat))
        stack.enter_context(patch.object(handler_cls, "do_GET", patched_do_get))
        stack.enter_context(patch.object(handler_cls, "do_POST", patched_do_post))


class _AutonomousDeliveryJourneyFixture:
    """Disposable QA-only stub for Journey #11 (`autonomous_delivery`).

    Exposes a read-only pipeline run (`pipeline-chat-speed`) with additive `RunDetail.pipeline`
    and live SSE `event: pipeline` updates without touching git worktrees or host permissions.
    """

    RUN_KEY = "pipeline-chat-speed"
    GOAL = "Przyspiesz otwieranie czatu z 10 000 wiadomości do 250 ms"

    def __init__(self, root: Path) -> None:
        self.root = root

    @classmethod
    def _initial_pipeline(cls, now: str) -> dict:
        return {
            "pipeline_id": "pipe-029-chat",
            "managed": True,
            "goal": cls.GOAL,
            "phase": "build",
            "status": "RUNNING",
            "verified": False,
            "next_action": "Potwierdź wynik p95 na fizycznym iPhonie po zmianach w oknie czatu",
            "elapsed_s": 420.0,
            "wall_s": 1800.0,
            "calls": 5,
            "reported": 4,
            "tokens": None,
            "criteria": [
                {"name": "Zachowana pełna historia i pozycja przewijania", "passed": True},
                {"name": "Czas otwierania czatu p95 <= 250 ms", "passed": False},
            ],
            "activity": {
                "source": "T3",
                "actor": "astra",
                "phase": "build",
                "updated_at": now,
                "connected": True,
            },
        }

    @classmethod
    def _sse_pipeline(cls, now: str) -> dict:
        return {
            "pipeline_id": "pipe-029-chat",
            "managed": True,
            "goal": cls.GOAL,
            "phase": "deliver",
            "status": "BLOCKED",
            "verified": False,
            "next_action": "Potwierdź przypisanie grupy wewnętrznej TestFlight na Macu",
            "elapsed_s": 540.0,
            "wall_s": 1800.0,
            "calls": 6,
            "reported": 5,
            "tokens": 19400,
            "criteria": [
                {"name": "Zachowana pełna historia i pozycja przewijania", "passed": True},
                {"name": "Czas otwierania czatu p95 <= 250 ms", "passed": True},
                {"name": "Potwierdzony dostęp grupy TestFlight", "passed": False},
            ],
            "activity": {
                "source": "T3",
                "actor": "neon",
                "phase": "deliver",
                "updated_at": now,
                "connected": False,
            },
            "delivery": [
                {
                    "action": "open_pr",
                    "status": "confirmed",
                    "url": "https://github.com/sintezo/nestra/pull/52",
                },
                {
                    "action": "testflight_upload",
                    "status": "uploaded",
                    "url": "https://appstoreconnect.apple.com/apps/12345/testflight/ios",
                },
                {
                    "action": "testflight_group",
                    "status": "blocked",
                    "url": "javascript:alert(1)",
                },
            ],
            "queue": {"waiting": 2, "blocked": 1, "completed": 3},
            "learning": {"tasks": 240, "eligible": False},
            "device_verified": False,
        }

    def _summary(self, node_id: str, now: str) -> dict:
        return {
            "node_id": node_id,
            "run_key": self.RUN_KEY,
            "host_name": "Garden Mac",
            "run_id": self.RUN_KEY,
            "status": "RUNNING",
            "persisted_status": "RUNNING",
            "is_running": True,
            "goal": self.GOAL,
            "reason": None,
            "milestones_done": 1,
            "milestones_total": 2,
            "sessions_used": 1,
            "sessions_limit": 8,
            "wall_used_s": 420,
            "approved_at": now,
        }

    def _detail(self, node_id: str, now: str) -> dict:
        return {
            **self._summary(node_id, now),
            "project_id": "garden",
            "branch": "nestra/pipeline-chat-speed",
            "milestones": [
                {"id": "M1", "title": "Okno 10 000 wiadomości", "task": "Zachowaj historię i przewijanie", "status": "DONE"},
                {"id": "M2", "title": "Pomiar p95", "task": "Potwierdź wynik <= 250 ms", "status": "IN_PROGRESS"},
            ],
            "wall_limit_s": 1800,
            "evidence": {
                "images": [],
                "challenges": [],
                "worker_logs": [],
                "has_final_report": False,
                "has_digest": False,
            },
            "journal": [
                {"seq": 1, "ts": now, "event": "START", "milestone": "M1", "note": "Rozpoczęto budowę okna czatu."},
                {"seq": 2, "ts": now, "event": "DONE", "milestone": "M1", "note": "Zachowano historię i pozycję przewijania."},
            ],
            "live_activity": [
                {"id": "pipe-step-1", "ts": now, "actor": "Astra", "phase": "running", "summary": "Working · 2 updates"}
            ],
            "pending_answers": [],
            "answered_questions": {},
            "committed_answers_by_idem": {},
            "pipeline": self._initial_pipeline(now),
        }

    @staticmethod
    def _observer(node, now, live=False):
        goal = "Wydanie Nestry · weryfikacja i dostawa"
        return dict(node_id=node, run_key="observer-qa", host_name="Garden Mac",
                    run_id="observer-qa", status="OBSERVING", persisted_status="OBSERVING",
                    is_running=False, goal=goal, reason="read_only", approved_at=now,
                    sessions_used=0, sessions_limit=0, milestones_done=0, milestones_total=0,
                    milestones=[], journal=[], wall_used_s=0, wall_limit_s=0,
                    evidence=dict(images=[], challenges=[], worker_logs=[], has_final_report=False, has_digest=False),
                    pipeline=dict(pipeline_id="observer-qa", status="observing", phase="observe", goal=goal,
                                  next_action="read_only", elapsed_s=0, wall_s=0, verified=False,
                                  calls=0, reported=0, tokens=None, criteria=[],
                                  activity=dict(source="T3", actor="Astra", phase="running", connected=True,
                                                updated_at=now, background_count=2, open_pr_count=0,
                                                brief=dict(goal=goal, recorded_at=now,
                                                           current="Sprawdzam poprawkę Neona po wecie Astry.",
                                                           result="Mac odtworzył 14 błędnych akcji. Zmiana została odrzucona.",
                                                           next="Ponowna recenzja i test końcowy.",
                                                           done=4 if live else 3, total=5))))

    def install(self, stack: ExitStack, handler_cls) -> None:
        fixture = self
        orig_do_get = handler_cls.do_GET

        def observer_sample(key, node, now, live=False):
            entry = fixture._observer(node, now, live)
            if key == "observer-stale":
                entry.update(run_id=key, run_key=key, goal="T3 · dostawa aplikacji")
                entry["pipeline"].update(pipeline_id="dostawa aplikacji", goal=entry["goal"])
                entry["pipeline"]["activity"] = dict(source="T3", actor="Neon", phase="running",
                                                     connected=False, updated_at=now)
            return entry

        def patched_do_get(handler) -> None:
            path = urlsplit(handler.path).path
            parts = [p for p in path.strip("/").split("/") if p]
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

            if path == "/api/v1/runs":
                orig_send = handler._send_json

                def send_with_pipeline_run(code, payload, ctx=None):
                    if code == 200 and isinstance(payload, dict) and isinstance(payload.get("runs"), list):
                        runs = list(payload["runs"])
                        if not any(r.get("run_key") == fixture.RUN_KEY for r in runs):
                            runs.append(fixture._summary(handler.server.node_id, now))
                        runs.append(fixture._observer(handler.server.node_id, now))
                        runs.append(observer_sample("observer-stale", handler.server.node_id, now))
                        payload = {**payload, "runs": runs}
                    return orig_send(code, payload, ctx=ctx)

                handler._send_json = send_with_pipeline_run
                try:
                    return orig_do_get(handler)
                finally:
                    handler._send_json = orig_send

            if len(parts) == 4 and parts[:3] == ["api", "v1", "runs"] and parts[3] in (fixture.RUN_KEY, "observer-qa", "observer-stale"):
                ctx = handler._authorize(method="GET", path=path, required_scope="read")
                if ctx is None:
                    return
                detail = (fixture._detail(handler.server.node_id, now) if parts[3] == fixture.RUN_KEY
                          else observer_sample(parts[3], handler.server.node_id, now))
                handler._send_json(200, detail, ctx=ctx)
                return

            if len(parts) == 5 and parts[:3] == ["api", "v1", "runs"] and parts[3] == fixture.RUN_KEY and parts[4] == "changes":
                ctx = handler._authorize(method="GET", path=path, required_scope="read")
                if ctx is None:
                    return
                handler._send_json(
                    200,
                    {
                        "available": True,
                        "base_sha": "abc1234",
                        "head_sha": "def5678",
                        "commits": [{"sha": "def5678", "subject": "Window long chat transcript"}],
                        "files": [{"path": "ChatView.swift", "insertions": 18, "deletions": 4}],
                        "total_insertions": 18,
                        "total_deletions": 4,
                        "dirty_files": [],
                        "diff_preview": "diff --git a/ChatView.swift b/ChatView.swift\n@@ -1,2 +1,4 @@\n+let window = ChatMessageWindow(totalCount: messages.count, visibleLimit: 80)\n",
                        "diff_truncated": False,
                    },
                    ctx=ctx,
                )
                return

            if len(parts) == 5 and parts[:3] == ["api", "v1", "runs"] and parts[3] in (fixture.RUN_KEY, "observer-qa", "observer-stale") and parts[4] == "events":
                ctx = handler._authorize(method="GET", path=path, required_scope="read")
                if ctx is None:
                    return
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
                handler.send_header("Cache-Control", "no-cache")
                handler.end_headers()
                try:
                    time.sleep(0.35)
                    live_now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    payload = json.dumps(
                        {
                            "node_id": handler.server.node_id,
                            "run_key": parts[3],
                            "pipeline": (observer_sample(parts[3], handler.server.node_id, live_now, True)["pipeline"]
                                         if parts[3] != fixture.RUN_KEY else fixture._sse_pipeline(live_now)),
                        },
                        ensure_ascii=False,
                    )
                    frame = f"id: 2\nevent: pipeline\ndata: {payload}\n\n".encode("utf-8")
                    handler.wfile.write(frame)
                    handler.wfile.flush()
                    deadline = time.monotonic() + 20.0
                    while time.monotonic() < deadline:
                        time.sleep(0.5)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return

            return orig_do_get(handler)

        stack.enter_context(patch.object(handler_cls, "do_GET", patched_do_get))


PAIR = "/api/v1/pair/complete"
REQUIRED = {PAIR, "/api/v1/runs", "/api/v1/projects", "/api/v1/projects/garden/ideas", "/api/v1/chat/threads"}


def check_journey_actions(requests: list, meta: dict, climb_count: int) -> None:
    """Only the isolated climb fixture may approve, start and control its own runs."""
    from collections import Counter

    threads = list(meta.get("threads", {}).values())
    keys = {row.get("run_key") for row in threads}
    drafts = {row.get("draft_id") for row in threads}
    if (len(threads) != climb_count or len(keys) != climb_count or len(drafts) != climb_count
            or not all(keys) or not all(drafts)):
        sys.exit("Expected one separate fixture run and draft per climb journey.")
    expected = Counter()
    for entry in threads:
        run = "/api/v1/runs/" + entry["run_key"]
        expected[201, "/api/v1/drafts/" + entry["draft_id"] + "/approve"] += 1
        expected[200, run + "/actions/start"] += 1
        expected[200, run + "/actions/climb"] += 4
        commands = [a["action"] for a in meta.get("actions", []) if a.get("run_key") == entry["run_key"]]
        if commands != ["pause", "resume", "finish", "keep"] or [200, run + "/climb"] not in requests:
            sys.exit("Each climb must read its snapshot and pause, resume, finish and keep in order.")
    actual = Counter((status, path) for status, path in requests
                     if path.endswith(("/approve", "/start", "/resume", "/answer", "/actions/climb", "/actions/run")))
    if actual != expected:
        sys.exit(f"Unexpected owner actions in journey suite: extra {actual - expected}, missing {expected - actual}.")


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
    general_count = len(list((root / "raw").glob("*/general_plan_recovery/steps.jsonl")))
    setup_count = len(list((root / "raw").glob("*/project_setup/steps.jsonl")))
    shared_count = len(list((root / "raw").glob("*/shared_folders/steps.jsonl")))
    browser_count = len(list((root / "raw").glob("*/folder_browser/steps.jsonl")))
    climb_count = len(list((root / "raw").glob("*/hill_climb/steps.jsonl")))
    pipeline_count = len(list((root / "raw").glob("*/autonomous_delivery/steps.jsonl")))
    expected_threads = chat_count + neg_count + general_count + 2 * setup_count + shared_count + browser_count + climb_count
    requests = [json.loads(line) for line in (root / "requests").read_text().splitlines()]
    if pipeline_count:
        if [200, f"/api/v1/runs/{_AutonomousDeliveryJourneyFixture.RUN_KEY}"] not in requests:
            sys.exit("Expected autonomous_delivery journey to fetch pipeline run detail.")
        if [200, f"/api/v1/runs/{_AutonomousDeliveryJourneyFixture.RUN_KEY}/events"] not in requests:
            sys.exit("Expected autonomous_delivery journey to subscribe to live pipeline SSE events.")
    climb_meta_path = root / "hill_climb_fixture.json"
    climb_meta = json.loads(climb_meta_path.read_text(encoding="utf-8")) if climb_meta_path.is_file() else {"threads": {}, "actions": []}
    climb_threads = climb_meta.get("threads", {})
    check_journey_actions(requests, climb_meta, climb_count)
    if not expected_threads:
        return
    submissions = [path for status, path in requests if status == 202 and path.endswith("/turns")]
    streams = {path for status, path in requests if status == 200 and path.endswith("/stream")}
    expected_submissions = (
        2 * chat_count + 2 * neg_count + 3 * general_count + 3 * setup_count + shared_count + browser_count + climb_count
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
    verified_climb = 0
    setup_projects, draft_projects = [], []
    for path in sorted(set(submissions)):
        thread_id = path.split("/")[-2]
        if thread_id in climb_threads:
            entry = climb_threads[thread_id]
            if entry.get("project_id") != "garden" or entry.get("prompt") != _HillClimbJourneyFixture.PROMPT or not entry.get("run_key"):
                sys.exit(f"Invalid hill_climb journey thread state: {entry}")
            verified_climb += 1
            continue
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
            or verified_shared != shared_count or verified_browser != browser_count
            or verified_climb != climb_count):
        sys.exit(
            f"Journey thread count mismatch: verified chat={verified_chat}/{chat_count}, "
            f"negotiate_recovery={verified_neg}/{neg_count}, general_plan_recovery={verified_general}/{general_count}, "
            f"project_setup={verified_setup}/{setup_count}, shared_folders={verified_shared}/{shared_count}, "
            f"folder_browser={verified_browser}/{browser_count}, hill_climb={verified_climb}/{climb_count}."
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
        elif sys.argv[1] == "workspace-serve":
            sys.exit(serve(directory, journey=True, workspace=True))
        elif sys.argv[1] == "workspace-check":
            check_workspace(directory)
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
