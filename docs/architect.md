# ARCHITECT in Nestra 0.37

Use ARCHITECT for a project that needs a complete work breakdown and architecture decisions before implementation. An approved project runs on one Git branch. Each task has a bounded writer, a verification gate and an independent reviewer.

## Try a project offline

From this checkout, inspect the [example blueprint](../examples/architect.json).

```sh
python3 skill/scripts/nestra_ui.py architect analyze --blueprint examples/architect.json --task library --outline
```

This reads JSON only. The example filters duplicate names while preserving input order and Polish spelling. It has two tasks. Changing the library affects the CLI, both integration gates and both requirements. The critical path is `library → cli`, estimated at 150 seconds before tests and reviews. The analysis makes no model calls and executes no project commands.

## From vision to a decision

Use a Git repository with an initial commit. If you start inside a subdirectory, ARCHITECT resolves the Git worktree root. All task scopes are relative to that root, and drafts and reviewed plans must live outside it. The following commands assume the 0.37 CLI on the Mac. From this checkout you can substitute `python3 skill/scripts/nestra_ui.py` for `nestra`. Store plans and mission state outside the project. Choose a new run ID and directory each time.

```sh
PROJECT="$HOME/Projects/names"
D="$(mktemp -d)"
nestra architect plan --repo "$PROJECT" \
  --vision "Filter repeated names from standard input. Preserve order and Polish spelling." \
  --scope names.py --scope cli.py --wall-s 1200 --sessions 5 --session-s 180 --retries 2 \
  --out "$D/draft.json"
nestra architect inspect --file "$D/draft.json"
```

ARCHITECT fixes the planning and execution roles to GPT-6.3 Astra High and Gemini 4 Neon High. Unset `NESTRA_CODEX_BIN`, `NESTRA_AGY_BIN`, `NESTRA_ASTRA_MODEL`, `NESTRA_ASTRA_EFFORT` and `NESTRA_NEON_MODEL` before planning, reviewing or running the project.

The two planning models receive the vision, the first 16,000 characters of the tracked path list, the scope and limits, and optional research supplied with `--research notes.txt`. Provide relevant constraints, interface contracts and sources there. Only include material both providers may read. There is no automatic web research. Astra and Neon make independent proposals, then each critiques both. Astra assembles one blueprint. To review a hand-written blueprint, add `--blueprint examples/architect.json` to the planning command. That keeps the supplied design through the same independent review.

Review the requirements, alternate designs, assumptions and proposed commands. The complete exchanges are in the draft. To change it, submit the revised inner blueprint to a fresh planning round. A changed base or missing local negotiation receipt requires a new plan.

## Inspect a draft or reviewed plan offline

Use `nestra architect inspect --file PATH --outline` with an ARCHITECT draft or reviewed plan. Inspection validates the file locally without changing it, contacting providers, running checks or starting a mission. For a bare blueprint, use `architect analyze --blueprint` as shown above.

If you already have the files, set `D` to their directory and skip planning. Run only the commands for the files you have.

```sh
nestra architect inspect --file "$D/draft.json" --outline
nestra architect inspect --file "$D/reviewed.json" --outline
nestra architect inspect --file "$D/reviewed.json" --outline --task library
```

The first line identifies the document as `Draft` or `Reviewed`. **Review does not mean approval.** The outline shows dependencies, waves, the critical path, decisions and check names.

Add `--task ID` to a draft or reviewed outline to see downstream impact. Pick an ID from a wave. The full schedule stays visible and a **Change impact** section lists the selected task, its dependents and affected requirements. In the example, `--task library` lists both `library` and `cli` and the requirements `unique` and `unicode`. With `--task cli`, only `cli` and `unicode` appear in that section.

If the file is missing, malformed or fails validation, or the task ID is unknown, inspection exits with status 1 and writes the error to stderr. It prints no partial outline. For an unknown ID, omit `--task` to see the available tasks.

**Omit `--outline` to view the full JSON before consent.** You can keep `--task` to include impact in the JSON.

```sh
nestra architect inspect --file "$D/draft.json"
nestra architect inspect --file "$D/reviewed.json" --task library
```

Read the exact commands before deciding whether to proceed. The `sha256` field identifies the complete document even when you select a task. Use the draft digest for review and the reviewed plan digest for approval. The outline omits the digest, command arguments, negotiations, research, proof output and token counts.

## Validate assumptions, then authorize the build

**The review command grants permission to run the listed experiments.** Review each argv and its expected result before supplying the exact draft digest. Experiments and later test commands are trusted host programs. They can run arbitrary code with your account's access. Disposable Git worktrees isolate files but provide no OS sandbox. Use only a trusted project and inspect interpreter arguments, dependencies and scripts. Experiments should be repeatable and side-effect free. The first 1,000 characters of filtered stdout go into the review bundle sent to both models.

```sh
nestra architect review --repo "$PROJECT" --file "$D/draft.json" \
  --expect-sha256 "$DRAFT_SHA" --out "$D/reviewed.json"
nestra architect inspect --file "$D/reviewed.json" --task library
```

The task ID in the second command is from the example. Replace it with a generated ID or omit `--task library`. Copy the inspected draft hash into `DRAFT_SHA` before review and the new reviewed hash into `PLAN_SHA` before approval.

Neon checks the safety of proposed experiments before any launches. Each probe runs directly at the root of a fresh checkout of the pinned commit. A timeout, nonzero result or changed checkout stops review. Each successful proof records the decision, base, check digest, output digest and excerpt. Both models must approve the same bundle, then Neon independently checks the plan. Unavailable, malformed or dissenting responses stop the operation. Local receipts in `~/.nestra/architect/reviews` associate the digests with this repository. They rely on the same trusted local account as the Autopilot journal.

Planning uses up to five bridge calls. Review uses up to four more. Each call has a 240-second provider limit. Each approved experiment has a timeout of at most 120 seconds. These stages precede the execution budget. A repeated review runs the approved probes again. Inspect reports unknown token totals whenever a call lacks measurements.

```sh
nestra architect approve --repo "$PROJECT" --file "$D/reviewed.json" \
  --expect-sha256 "$PLAN_SHA" --run-id names-01
```

Approval creates the worktree and prints `state_dir`. Assign this path to `STATE`. Start only when ready to consume the execution budget.

```sh
nestra run --state-dir "$STATE"
nestra architect status --state-dir "$STATE"
nestra resume --state-dir "$STATE"
```

Use resume after an interruption. Completed missions are read-only on resume. This workflow grants no publication or deployment authority.

## Reading the blueprint

* Each functional and quality requirement has an acceptance scenario and an executable check. Every task must cover at least one requirement and cite a decision. Every decision compares alternatives, evidence and costs, explains the choice and states when to reconsider it. Critical decisions require an experiment.
* Milestone dependencies expand to all prerequisite tasks. Task dependencies can cross milestones. Cycles, missing links, out-of-bounds paths, unused decisions, uncovered requirements and estimates exceeding the serial budget prevent compilation. Coverage means that every declared requirement has a task and check. Missing requirements or weak tests still require judgment.
* `waves` shows graph independence. Check `shared_writes` for pairs that lack a dependency but can touch the same path. Add an explicit dependency if order matters. `critical_path` and `slack_s` assume parallel capacity. When the longest paths tie, the schedule shows one path. The impact report flags a change as critical if any affected task has zero slack. Astra actually works in stable wave and task-ID order with one writer. Allow time for Neon, tests and retries beyond `serial_s`. Every task must change the Git tree. `retries` is the maximum total attempts per task.
* Each task runs its own check. The last task of a milestone closes its integration check. The last contributor to a requirement closes its scenario. The last project task adds the system check. Passed checks repeat on subsequent changes and final verification uses a clean commit. Neon reviews each task. A veto or failed check prevents dependent work until resolved.
* The Mac status report includes completed groups, critical path, slack, next task, remaining gates and revision history. The existing Mission Control and iPhone task views use milestone and task titles, scoped instructions, risks, decision summaries and acceptance progress. Detailed analysis and approval stay on the Mac.
* A failed verification can activate the task's approved fallback on retry. This includes checks on interrupted edits and on commits recovered from Git trailers. Only one switch per task and three per project are permitted. Every switch records before and after digests, affected tasks, requirements, groups and critical-path impact. The original authority, graph, task scope and checks stay fixed. A worker reporting an invalid decision or requesting a different plan stops the project for a new blueprint. Keep the old run for evidence and start planning from a deliberately chosen base.

## Commit ownership and recovery

Astra leaves edits in the approved worktree. Only the host stages and commits. This rule
also applies to fallback tasks and takes precedence over older instructions that mention
committing. If a worker commits or moves the branch, ARCHITECT stops before paying for
a review. Inspect the worktree and history against the last completed task before resuming.
The runner preserves unexpected commits and does not treat them as failed technical tests.

For each accepted task the host records the parent, task, attempt and reviewed Git tree
in an `ARCHITECT_COMMIT_INTENT` event before committing. After a crash, a clean single
child matching that intent and the run, task and attempt trailers goes through fresh checks
and review before reconciliation. An unmatched commit, including a commit from an older
runner with no recorded intent, requires inspection. Dirty recovery still checks the
existing edits first. A failed test can select the approved fallback. A Git ownership
error, a launch failure or a reviewer veto cannot select it.

`inspect --outline` displays both the gate count and the number of distinct check commands.
Within one verification pass identical commands with the same behavioral requirements
run once. Every covered gate retains its result and a reference to the first invocation.
Checks must be independent, repeatable and leave the project unchanged. Use temporary
directories for generated data. Each new verification pass runs the commands again.

## Planning diagnostics

Opening proposals use short independent briefs. Only synthesis needs the full blueprint
schema. The CLI reports stage, actor, attempt and available token counts on stderr,
including partial progress if planning fails. A verdict of approval must occupy exactly
one line with no explanation. Any other response blocks approval.

By default no planning calls are repeated automatically. With `architect plan --retry-timeout`
each timed-out opening, exchange or synthesis call can be repeated once at additional
provider cost. Missing usage keeps the token total unknown. The option never retries a
sign-off, safety verdict, challenge or malformed answer. Planning is separate from the
approved execution budget.
