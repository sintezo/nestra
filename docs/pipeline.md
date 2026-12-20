# Autonomous missions

Every approved build or optimization has a mission card in run details. Check it locally with
`nestra pipeline status --state-dir ~/.nestra/runs/<project>/<run>`. The card separates completion from a verified outcome. A finished search below the requested threshold retains its local work. No release follows from a local approval.

## Read-only T3 activity

Use `t3 thread list --project "$PWD"` to choose a thread. Link it to the matching run directory, or create a standalone observer under a new, non-sensitive display name.

```sh
nestra pipeline mirror --repo "$PWD" --thread "$THREAD_ID" \
  --state-dir "$HOME/.nestra/runs/observers/maintenance"
```

Leave this process running while observing. Use `--once` for one reading. The interval controls polling, independently of worker silence. The CLI asks T3 for project thread metadata and saves fingerprints, timestamps, actor, phase, whether work is waiting on another task and available background-task and open pull request counts. All paired readers with run access can see those fields and the display name. No title, messages, credentials, tool details or reasoning enter the feed. Stop the observer with Ctrl-C. The last sample goes stale. A lost source cannot kill or restart a worker. Standalone observers have no approval, branch or execution rights.

### Sharing a progress report

For a standalone observer, the owner or an authorized local agent can add a short report visible to **every paired reader with run access**. Use public task facts only. Never copy a conversation, a private project name, file paths or logs. With the observer running, send JSON on stdin from another terminal on the Mac.

```sh
observer="$HOME/.nestra/runs/observers/maintenance"
nestra pipeline report --state-dir "$observer" <<'JSON'
{"goal":"Release readiness","current":"Checking the signed build","result":"All tests passed","next":"Verify distribution","done":3,"total":5}
JSON
```

Only `goal` and `current` are required. Each text field has a 180-character limit. Include both counts only for a known total. Replace the report on each material change or remove it with `nestra pipeline report --state-dir "$observer" --clear`. Reports are tied to the observed T3 run. A new run hides the previous report. Clearing removes the local report and cannot recall information already displayed. The iPhone distinguishes report age from the last T3 change. If the connection drops, the last known state remains visible with a warning. Without a report, the card shows only observed activity and explains what is missing.

The call ledger records planning calls associated with a draft turn, workers, retries, reviews and optimization. Usage for custom launchers, prior chat turns, external T3 work and earlier releases can be unavailable. A missing count means the total is unknown. A planning call without an associated draft does not belong to an approved mission. The dashboard does not estimate monetary savings from incomplete figures.

Reliability and latency goals in [the roadmap](vision/autonomous-delivery.md) require a measured pilot. No simulated test or successful CLI sample establishes that either threshold has been met.

## Composed missions in 0.30

On the registered Mac, draft a single version 0.8 contract. The first plan can be an ordinary Autopilot plan or a measured search. For a build followed by a search, supply the existing 0.6 plan and an additional 0.7 template calibrated on the same initial commit. The owner reviews both scopes. Each build milestone receives an independent review.

```sh
nestra pipeline plan --repo "$PWD" --run-id chat-speed \
  --plan build.json --optimize search.json --wall-s 3600 --reserve-s 300 \
  --out mission.json
# After inspecting the printed contract and digest, choose a fresh state directory.
STATE="$HOME/.nestra/runs/local/chat-speed"
nestra pipeline approve --contract mission.json --sha256 "$REVIEWED_SHA256" --state-dir "$STATE"
nestra pipeline run --state-dir "$STATE" --follow
nestra pipeline status --state-dir "$STATE"
```

Omit `--optimize` for a single stage. The default destination is a local branch. Add `--grant grant.json` only when explicitly authorizing external effects. See [delivery configuration](ship.md). No credentials belong in any of these files. The grant cannot be added to an approved mission. The existing remote draft route does not authorize an external operation. Start a composed mission on the Mac. The phone can monitor its outcome.

The wall clock starts at first execution. Waiting, restart time and any earlier approved deadline count. Each stage also keeps its own limits. The outer reserve protects the final integrated checks and handoff. A nested search needs its own review reserve inside the remaining time. The follow option reconciles external waits without calling another model. A decision, terminal block or expiry exits the command. Repeating the same command after a process crash resumes from evidence. A failed gate does not create a replacement budget.

Build and search share Git history. The search uses the exact verified build as its working baseline. Its independent final review and held-out comparison cover the cumulative change from the original base. The final candidate must meet the approved target and pass all original build criteria again in a clean checkout. Changing the evaluator, losing project registration or moving a verified branch blocks handoff. An interrupted final measurement cannot be repeated. When the destination is local, the final branch and commit can be inspected with `nestra status --state-dir "$STATE/optimization"` for a composed search or with the original state directory for a single stage.
