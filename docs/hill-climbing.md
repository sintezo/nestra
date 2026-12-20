# AI hill climbing in Nestra 0.26.0

This experimental Autopilot mode improves a measured property of a selected project. It needs a registered evaluator and a repository with an initial commit. Astra writes all proposals and corrections by default. Neon reviews eligible changes. The Mac measures changes, enforces the approved scope and keeps a separate branch. The owner decides what to integrate.

## Start in chat

Select the project on your Mac or iPhone, then ask for a measurable goal. For the routing pilot in a Nestra checkout, try **Optymalizuj routing czatu do 98% przez 30 minut**. Check the project, profile, direction, threshold, scope and budget. Edit the draft in the same conversation. Approve once after checking those values. An unavailable or ambiguous measurement requires calibration first. The host resolves profiles locally and never accepts a shell command from the model as a measurement.

Look at the mission details or the linked chat card to follow the experiment. Read individual points before drawing conclusions about an agent. The second author builds on the first author's accepted work. The gain bars only describe one mission. A crash in the candidate counts against it. An environment failure counts separately. A gap represents an absent measurement.

## Reproducible CLI workflow

Run these commands from a registered project on the Mac. The CLI uses the same project and node identity as Mission Control. If your host uses a custom authentication directory, set `NESTRA_AUTH_DIR` to match it before drafting and approval. Drafts for unregistered repositories stay local to the CLI. Replace the goal, profile and output directory for a different experiment. Generating the plan has no approval or execution side effects.

```sh
work=$(mktemp -d)
nestra climb-plan --repo "$PWD" --profile routing --goal "Improve chat action selection" \
  --target 98 --wall-s 1800 --max-trials 8 --out "$work/plan.json"
nestra validate --plan "$work/plan.json" --json
cat "$work/plan.json"
```

The default is `--authors astra`. To conduct an explicit comparison use `--authors neon`, `--authors astra,neon` or `--authors neon,astra`. The two-name forms rotate authors and cannot demonstrate independent review of a coauthored result. A separate reviewer is still required. The order is part of the approval.

Only after owner approval, choose a unique run ID. The example uses explicit persistent state outside the checkout. Omit `--state-dir` at approval to use the normal Mission Control runs directory, and use the returned state directory for subsequent commands.

```sh
id="routing-$(date +%Y%m%d-%H%M%S)"
state="$HOME/.nestra/experiments/$id"
nestra approve --repo "$PWD" --plan "$work/plan.json" --run-id "$id" --state-dir "$state"
nestra run --state-dir "$state"
nestra status --state-dir "$state" --json
```

While running, use another terminal to read `climb.seq` with `status --json`. Pass that revision to an action, for example `nestra climb-control --state-dir "$state" --seq 8 pause`. Stale actions require a fresh read. Use `nestra resume --state-dir "$state"` for a paused or interrupted process. A pause consumes wall time. Use `finish` to validate the current best, or `cancel` to end without further verification. After successful verification, `keep` and `discard` record a decision. Neither action merges, publishes, deletes files or rewrites history.

## Decision rules

- The authority is the approved 0.7 plan, including the objective digest, base commit, immutable inputs, metric, guard policy, permitted files, trial count and time. Ordinary plans retain their existing behavior. A pre-0.26 host refuses the new schema.
- The worker sees a copy of eligible tracked text sources and proposes exact replacements. It cannot supply an executable check. Each trial starts from the best accepted SHA. The candidate is retained under a local trial ref. A scope violation blocks the run.
- Both built-in proposers get the same scrubbed context. Up to 64 KiB of JSON goes inline. For larger tasks the host ranks complete source definitions using the goal, identifiers and file paths, labels the excerpts and retains the full scoped workspace. When no whole excerpt fits, only file access is used. Reviews include the full bounded diff. Neon also gets the complete scrubbed context inline up to 512 KiB, otherwise through scoped files.
- A failed proposal consumes its approved slot. It contributes no score and does not advance stagnation. The next authorized slot can continue. Two consecutive outages end search. An existing gain still requires independent review and a single final check. Quota, approval changes, scope violations or a missing required reviewer stop execution. The only approving response is the exact line `CHALLENGE_VERDICT: APPROVE`.
- Run `nestra validate --plan PLAN --climb-repo REPO --json` before approval to check the binding, profile, sandbox availability and source payload size offline. This does not test provider availability. In `status --json`, `climb.calls` reports stage, author, transport, prompt bytes, seconds, progress count, failure and reported input plus output tokens. Missing usage remains null. Treat `degraded` runs as inconclusive in pair manifests. Historical reports without telemetry remain unchanged.
- Deterministic profiles measure a fixed baseline once. Timing profiles warm both sides, alternate measurement order, require four wins in five pairs and check the median against the approved noise threshold and previous best. Missing or failing controls cannot promote a change.
- A rejected attempt never changes the best score. A worker interruption consumes its slot. Infrastructure gets one bounded remeasurement of the same candidate. Provider quota, a changed registration, unavailable review or inconsistent state block progress. Cost is limited by elapsed time and proposal count. There is no monetary cap or guaranteed token accounting.
- The default stagnation limit is three unsuccessful decisions. A separate reserve covers final independent review and a single held-out evaluation of the original and best commits. Reaching the search target alone does not verify the result. An interrupted holdout cannot be replayed. A verified improvement can remain short of the target.
- Inspect `evidence/digest.html`, `digest.md`, `digest.json` or `trajectory.jsonl` in the state directory. The durable journal drives recovery and the chart, including rejected trials. The initial branch, candidate refs and local records are retained for review.

## Scope of this release

Use the [profile instructions](climb-profiles.md) to prepare measurements. The [design and pilot criteria](vision/ai-hill-climbing.md) describe the acceptance experiment. The [illustrative chart](vision/hill-climbing-demo.html) uses simulated data. A successful smoke test demonstrates operation of the loop. Comparative effectiveness requires the matched multi-run pilot and held-out results.

### First six-run pilot on `183dd6d`

The [recorded trial data](../benchmarks/climb_pilot_183dd6d.json) cover three pairs of isolated runs, each with a 900-second limit. Each pair compared up to three trials with a single proposal. The proposer order was Astra first, Neon first, then Astra first. The runner was `467d718` and the evaluator was frozen at the target revision.

All six runs stopped when the unattended Neon CLI requested interactive shell confirmation. Four stops occurred during proposals and two during final review. Four Astra proposals passed the working guards and reproduced 43 or 44 correct decisions out of 50, up from 40. No candidate reached the held-out evaluation. There are zero completed comparisons, so the pilot cannot establish an advantage for either strategy or agent. The mode remains experimental.

The subsequent input change supplies bounded source snapshots directly to Neon. Offline regression tests exercise both author orders and a missing reviewer.

### Repeat with the corrected input transport

The [second series](../benchmarks/climb_pilot_183dd6d_repeat.json) used six fresh copies of the same revision and the same frozen evaluator, limits, and author order. Only the runner changed to `d48bddd`. None of the four Neon proposals returned a usable response before the 240-second idle cutoff. One control stopped during final review. The logs do not establish the underlying cause of inactivity or distinguish a veto from an invalid review response.

Astra's single proposal in the third control passed Neon's review and all mandatory checks. On the 50 held-out inputs, the score increased from 40 to 43 correct decisions (22/25 Polish, 21/25 English). The isolated control commit `f08be213` also passed 67 chat tests. The change remains separate from the product code. Neither series produced a complete pair. The 98% target and comparative benefit remain unproven. Token counts and monetary cost were unavailable.

### Two one-trial reliability probes

On 20 December 2026 the [two authorized probes](../benchmarks/climb_canary_183dd6d.json) ran on separate remote-free copies of `183dd6d`. Both used the frozen routing evaluator from that revision, runner `c9c3a66`, the same four editable files, one proposal and a 600-second limit. Both started at 40/50 on the working set, with a target of 49/50.

- Astra's proposal scored 45/50. Neon returned an explicit veto on final review. The strict one-line verdict carries no rationale. The candidate remained isolated and did not proceed to the held-out evaluation.
- Neon as proposer recorded one credited progress event. The 240-second idle watchdog ended the call without a usable proposal. The candidate score is absent. The diagnostics establish inactivity under the watchdog rule and do not establish its cause.

The providers reported 45,002 input-plus-output tokens for the Astra proposal, 73,172 for the Neon review and 72,967 for the timed-out Neon call. These are provider-reported counts with unknown monetary cost. There are zero verified successes, so cost per success is undefined. Neither run supports a ranking of the agents or a claim that the 98% target was met.

Later deadline and crash-recovery corrections in `1d3d43f` were exercised offline. The probes did not run on that revision. Keep unattended optimization experimental until a new authorized evaluation demonstrates reliable completion.

### Live agent activity and time budgets

The mission view on iPhone and Mac reads a separate stream of model activity as it arrives. You can see the author, proposal or review stage, tool activity, time since the last signal, and token totals when the provider supplies them. A quiet provider can leave the display on “Waiting for model”. The elapsed time keeps increasing without fabricating progress. Activity never advances the approval sequence. The activity file contains fixed labels and counters only. Commands, responses, private reasoning and source text stay out of it.

Each agent call starts a rolling silence clock. A new tool operation, planning update, higher generation counter or response chunk restarts it. Empty updates, repeated work, generic logs and heartbeats do not. If the provider sends no signals, the host cannot distinguish a busy model from a stalled one. The feed shows the last observed activity.

Use `NESTRA_IDLE_TIMEOUT_S` to configure the shared interval. Override it with `--idle-timeout-seconds` on a bridge, run or resume. Zero disables the inactivity check. Without an override, signed Autopilot calls use their approved session length as the silence interval because some providers only report usage at completion. Standalone calls default to 240 seconds. New climb plans allocate time from the signed mission budget and reserve time for independent verification. Existing session caps, absolute deadlines, cancellation and permission checks still apply even during continuous progress.

## Final review evidence

In 0.32, each built-in proposal and review gets a new temporary directory and a separate read-only CLI invocation. The final reviewer receives the scrubbed goal, cumulative diff and scoped source. The controller excludes the proposal transcript, author label, development score and holdout results from this prompt. The source change itself is visible and can contain identifying comments.

The local ledger binds each call to the source revision, the base of the review, a digest of its workspace path and the recognized built-in bridge. The mobile snapshot and digest expose only author roles, reviewer, separation result, verdict and an optional category. The indicator requires the expected distinct bridge configurations and workspaces, the original base and the final candidate. All accepted authors count. A pipeline that adds an earlier build of unknown authorship, a mixed-author result, unknown bridge, custom worker or missing verdict cannot earn the indicator. Historical calls without this evidence remain unconfirmed. This documents operational separation within the trusted host. It cannot attest to a remote provider’s internals or prove statistical independence.

A reviewer may append one of `regression`, `scope`, `weakened_check`, `shortcut`, or `incomplete` after `CHALLENGE_VERDICT: FIX_REQUIRED`. A category records an objection. It requires separate evidence to count as a justified veto in a reliability study. Approval still requires the exact approval line. Vetoes and unparseable answers stop the run before the holdout.

## Command preservation in 0.36

New built-in routing plans sign `evidence_v3`. Its digest covers both the request and its expected action. The 182 public checks include the 37 earlier conversation examples, mixed Polish and English commands, explicit requests for a plan or status, and malformed or ambiguous requests. They are separate from both scoring datasets.

In the 0.35 pilot, Astra vetoed five changes by Neon with the category `regression` and no example ID. One earlier proposal by Neon had passed. Each vetoed change split a shared command matcher into separate language branches. For example, “Show projekty” stopped listing projects. All five changes lost the same 100 previously recognized requests in the expanded catalog. They also treated some bare labels or malformed phrases as commands. None of the five accepted changes reproduced those failures. These are retrospective findings on one task. The precise motivation for each veto and the effect on unseen examples are unknown.

The Mac checks three kinds of change. A working command can disappear, trigger a different action, or an ordinary message can trigger an action. A case counts only if the parent produced the expected result and the proposal changed it. Existing errors can still be corrected. Outside strategic mode the author is asked for a small additive change to one intent family. On later trials, the dispatcher remains visible alongside related definitions whenever it fits the approved excerpt budget.

For plans without `retain_v1`, after a reproduced regression the author gets all failing requests grouped by expected and observed action. A single affected action can be repaired in the rejected diff. When multiple actions are affected, built-in authors start from the last accepted parent, see the working source and make a narrow replacement in the same file scope. The ledger records the discarded revision separately from the clean edit base. Either path consumes the next approved slot. The Mac rechecks the full correction and requires fresh independent review. An agent's approval cannot override a failing check. No extra trials, provider retries or extensions are granted.

If a speculative change introduces a reproduced regression at the search boundary, the host may verify an earlier accepted gain. It discards the rejected revision, checks the exact earlier cumulative approval and replays the public suite from the origin. The single holdout records both revision IDs. An unconfirmed veto, a failed repair, or a scope objection still blocks verification. Existing v1 and v2 plans retain their original behavior.

### Compare an archived trial

```sh
nestra climb-replay --state-dir "$STATE" --trial 1
nestra climb-replay --state-dir "$STATE" --trial 1 --current-suite
```

The first command uses the recorded suite. The second reports `diagnostic_only`, the recorded and current policies and the new differences. Neither command changes the original decision, contacts a model or opens the holdout. The CLI, chat, web view and iPhone report expected and actual actions. On the web and iPhone each distinct transition shows one example with the rest available on expansion.

## Focused routing trials in 0.35

Built-in routing plans approved in 0.35 sign `evidence_v2` and the digest of 37 public examples. The additional examples cover software features and documentation that mention commands. For instance, “Add new idea button to the toolbar” describes a UI change. It must not save an idea. Both the original 23 cases and the expanded catalog remain available for replay. Existing v1 approvals continue using exactly their original catalog.

The two built-in authors follow the same rules.

1. The first balanced or compact trial looks for a function returning public action identifiers. The Mac ranks these dispatchers by overlap with the goal and breadth of actions, and includes referenced module constants. If the selection is unavailable or too large, it falls back to the existing context policy. Full context stays full. Later independent trials can explore other parts of the scope.
2. The author sees the approved guards and is asked for one local improvement. The reviewer sees the entire cumulative diff, mission goal, guards and public catalog. It judges completeness of the changed behavior and unintended effects across the whole diff. Only the evaluator can establish target attainment. An unconfirmed veto still blocks delivery.
3. When a regression is reproduced, a built-in author can send corrections against the rejected text in the next approved slot. Only files changed in that proposal are eligible. The Mac reconstructs the complete change on the previous accepted parent and applies all evaluations and review again. The call records both the accepted parent and rejected edit basis. A custom author still submits a complete replacement on the clean parent.
4. The mission uses the existing rolling silence clock, approved session and wall limits, and final verification reserve. A repair that runs out of time gets a distinct timing explanation in the digest and chat. No hidden retries, model substitution or extra holdout runs occur.

The five original ten-minute pairs ended with five first-proposal vetoes for Neon. Each subsequent repair ran out of search time. A longer diagnostic repair passed all 23 original examples but still misrouted six new requests. The expanded catalog reproduces these six errors on the archived revision. These examples were selected after inspecting the failure and cannot establish generalization or a 98% accuracy result.

## Reproducing a veto and repairing it in 0.33

In 0.33, new built-in `routing` plans bind `review_policy=evidence_v1` and a digest of a public PL/EN regression suite into the approved objective. Use at least two trials to leave room for a correction. With one trial there is no automatic second turn. Existing approved runs retain their original semantics. Redraft older unapproved routing plans before approval. Registered custom profiles and app performance measurements do not use the routing oracle.

1. Only a gain that passes development checks goes to review. A failed trial cannot claim a repair or displace a previous gain. The Mac runs the same public requests against the clean parent and candidate under Seatbelt. A crash confined to the candidate rejects that trial. A failed control stops the run. A change from conversation to an action is a regression. The cases are public, separate from the dev score and the single final holdout. They cover wording such as “Add sorting to shared folders” and “Initialize project settings page”. The host checks both authors equally and blocks regressions even when the reviewer approves.
2. Before accepting a gain the opposite model reviews the cumulative diff in a fresh session. The reviewer may return `CHALLENGE_VERDICT: FIX_REQUIRED regression folder-sort`. The ID refers to a host-owned case. The reviewer receives the catalog and no predictions. Arbitrary test code, labels and unknown IDs are not accepted. The journal binds the check to the parent, candidate and suite. A named case that does not reproduce blocks the change for manual review. A bare veto can be backed by an independently reproduced regression, without attributing that specific example to the reviewer.
3. When the Mac reproduces an issue and another slot remains, the original author receives the public examples and the rejected diff. The author submits a complete replacement on top of the last accepted revision. The rejected commit never advances the branch. This consumes the next approved trial and uses the existing session, search, silence and wall budgets. A failed correction ends the run. There is no chain of automatic repairs. A process restart cannot reset the trial count.
4. The Mac scores the replacement. An eligible improvement must pass the public suite and fresh cross-review. Before opening the holdout the Mac checks that the cumulative approval covers exactly the final revision, then replays the public checks against the origin. A previously rejected proposal cannot obtain a holdout by exhausting the budget. A mixed-author chain or a custom provider still cannot establish independent authorship.

### Inspect a recorded trial

```sh
nestra climb-replay --state-dir "$STATE" --trial 1
```

This local Mac command requires the original repository, retained commits and matching evaluator. It also works on compatible 0.32 routing records. It prints the two revision IDs, applicable public suite digest, number of cases checked and reproduced differences. It runs no provider or private holdout and does not change the approval, ledger or decision. A successful command means replay completed. Inspect `cases` for differences. An empty list cannot clear a veto.

The web view, iPhone, run status, chat and digest distinguish evidence from a review decision. Inspect the trial number and `repair_of` to follow a replacement. A passing public check says nothing about requests outside that catalog. A category such as `scope` is the reviewer's objection, not a diagnosis proven by a routing counterexample.

### What the 0.32 replay establishes

The [archived replay report](../benchmarks/climb_review_replay_033.json) records the original verdict and the actions observed when replaying each of the ten archived first proposals from the same parent. All five vetoed candidates switched 8–14 public requests from conversation to an action. None of the five approved candidates changed those requests. For example, “Add sorting to shared folders” opened the shared-folder flow instead of staying in chat.

The examples were chosen after inspecting the pilot. They are regression tests for known mistakes. This replay cannot measure future model quality, the reviewer's original reasoning, or the probability that a live repair will succeed. It cost no extra model calls and did not open the holdout.

## Changing direction in 0.36

Ordinary new plans bind `search_policy=adaptive_v1` to the objective. Existing approvals keep their original behavior. A development miss starts an investigation before the next proposal, even with just two authorized trials. A small gain can also trigger it if repeating the same gain in every remaining slot would still miss the target. That extrapolation is a warning, not a forecast. An interrupted or unavailable provider supplies no evidence against a method.

The host compares the last patch with its parent and scans scoped Python definitions for call sites, dependencies and related operations. These are static hints. In excerpt mode a relevant neighbor can appear ahead of the previously edited function. Other languages retain the regular source context. The author receives a primary hypothesis, a rival and a minimum gain to test. For example, when a matcher keeps regressing, try validating intent against arguments or normalizing the input before matching. The approach draws on [variable neighborhood search](https://www.sciencedirect.com/science/article/pii/S0377221700001004) and [behavioral tests for language understanding](https://aclanthology.org/2020.acl-main.442/).

Run `nestra status --state-dir "$STATE" --json` to inspect `climb.experiments`. Each entry records the signal, suggested methods, evidence counts, the author's declared strategy when available, and the development outcome. A strategy label cannot prove which mechanism caused a gain. The CLI digest includes citations and the chat explains the latest experiment. When the search ends after a miss without verification, `next_study` suggests two directions for a future plan. A suggestion never starts a new mission.

### Optional research at drafting time

```sh
nestra climb-plan --repo "$REPO" --goal "Improve bilingual routing" --profile routing \
  --target 98 --max-trials 4 --learn-from "$PREVIOUS_STATE" --research-web --out next.json
```

- By default runs are isolated. Repeat `--learn-from` for up to 16 distinct finished ledgers with the same base commit, pipeline origin, scope, profile, evaluator, review policy, public suite digest and measurement rules. This works across isolated copies. Only counts of unsuccessful development strategies and signal types enter the new plan. Current failures take priority over historical counts. An older suite can still be studied with `climb-replay --current-suite` as a separate diagnostic. No holdout values, task text, source, paths or model replies transfer. Treat linked runs as informed experiments, not independent samples.
- `--research-web` makes one public Crossref metadata query while drafting. The query comes from a fixed list for language routing, performance or program repair. No project terms enter it. The draft freezes matching technique IDs and DOIs. Titles and abstracts never enter prompts. The host uses topic matches as a tie breaker between less tried methods and supplies local implementation suggestions when the experiment starts. These are literature leads, not a full-text review. An explicit lookup with no usable matches or an unavailable service fails the draft. Ordinary planning and all in-run research work offline.
- Proposals consume the original slots. A repeated measured Git tree consumes its slot without another evaluation even if renamed. A skipped proposal leaves its tree eligible for a later measurement. Skips never count as evidence against a method or transfer to a later plan. A mandatory repair retains its restricted edit basis and priority. The reviewer sees no research transcript. Patience, owner controls, the verification reserve and the single holdout remain in force. No failed check or veto can be overruled by a hypothesis.


## Strategic exploration in 0.36

Ask for “Optimize routing to 98% in strategic mode” or “Optymalizuj routing do 98% w trybie strategicznym”. The equivalent CLI command creates a draft for review.

```sh
nestra climb-plan --repo "$REPO" --profile routing --goal "Improve bilingual routing" \
  --strategic --target 98 --wall-s 600 --max-trials 4 --out strategy.json
nestra validate --plan strategy.json --climb-repo "$REPO" --json
```

**What you approve.** The signed `paradigm_v1` policy allows two extra model calls before the first edit, one per agent. Each can spend up to one sixth of the search time, capped at 120 seconds and bounded by the session clock. In this example each gets at most 80 seconds within the 600-second mission, preserving the 120-second verification reserve. A recorded dispatch without a receipt stops recovery to avoid a second charge. An unusable response can leave the host with proposals from just one agent. Missing both sets of proposals blocks the search. Already approved missions keep their original policy.

**How a direction is chosen.** Both agents get the same problem, metric, guard requirements and budget in separate empty workspaces. They see coarse development failure counts on the built-in routing profile. Each proposes two or three mechanisms, with a target component, estimated share of the remaining gap, cost and requirements. They can propose an open method, slot parsing, local character vectors, decision models or a hybrid. The host limits a component forecast to the errors observed there and ranks feasible options by projected gain per relative cost, penalizing earlier failures from compatible `--learn-from` runs. Forecasts rank experiments. A forecast below the minimum gain can still be tested. The actual measurement must clear the original threshold. An option requiring pretrained embeddings, new dependencies, network access or wider scope must wait for a separate plan. No model or dataset is downloaded.

**What changes after a miss.** The author gets implementation guidance and relevant definitions across editable files. Optional `--research-web` leads are frozen at drafting time. Each experiment has its own Git reference and is compared to the accepted revision. The routing host replays only the development split in the sandbox, checks the score against the original measurement and counts first faults in action, project, conflict and arguments. Individual decisions stay in memory. For two trials on the same parent, overlap is the number of identical changed decisions divided by the union of their changes. A failed trial with at least 75% overlap is flagged as a repeated effect. A trial that changes nothing is also flagged. Either signal favors a different target when available. Similarity never vetoes an accepted gain. Other profiles use measured scores and edit summaries without routing diagnostics.

When a provider fails or a trial is interrupted, the attempt still consumes a slot. The method remains eligible for a later approved slot. Submitting the same Git tree again counts as a repetition without a second measurement. If the optional decision replay fails, the report marks the missing diagnostics and retains the original measurements. Mandatory checks still apply.

The next experiment must use an untried mechanism. Mandatory repairs keep priority and inherit the original forecast. A successful repair links back to the rejected attempt and clears its penalty for future `--learn-from` plans. When the portfolio runs out, the host stops or reports the missing capability. Only the accepted revision can go through final review and the single holdout. The checks establish a change in behavior, without proving that the proposed algorithm caused it.

### Keeping a promising experiment

New strategic routing drafts bind `repair_policy=retain_v1` into the objective. Astra can implement a strategy suggested by either agent. An earlier approval retains its author list, repair rules, call limits and review policy. Explicit author overrides remain available for paired research runs.

1. The Mac measures the full candidate on development data and checks eligible gains against all 182 public requests. A public regression closes the attempt as a host rejection before a paid review. It is never a reviewer veto. The candidate stays on an isolated trial reference, outside the accepted branch.
2. With a slot left, the same author gets the selected hypothesis, forecast, measured effect, grouped public differences, rejected diff and scoped source context. The built-in author edits the rejected version even when several actions broke. The host reconstructs the whole correction directly on the accepted parent. A custom worker keeps its complete-replacement interface.
3. The host counts which previously incorrect development decisions the original candidate fixed and how many of those remain correct. Only aggregate counts leave the evaluator. Fixing another case in exchange does not count as retaining a fix. A smaller clean gain may still qualify. The family label names the intended experiment and cannot prove which algorithm survived.
4. A second correction needs another approved slot, strictly fewer public failures with no new failures, all original fixes retained, and no score decline. Otherwise the search can switch to an untried method within the remaining patience, slots and time. There is no third correction. Missing measurements cannot authorize the second correction.
5. The author gets at most half the remaining search time when another slot exists or two thirds on the last slot. The final verification reserve remains separate. These caps leave room for checks and review without guaranteeing completion. Review includes the entire accumulated diff. Missing review, vetoes and failing controls cannot promote a candidate. Only the accepted revision can reach the one-shot holdout.

For example, a proposal that fixes five cases and a repair that preserves only one will show **1/5 original fixes retained** even when the repair independently clears the development threshold. A development score alone cannot verify the target.

Inspect `climb.strategy` in JSON status, the digest, a chat status reply or **Strategy study** in Mission Control. The report separates estimated potential from measured results, explains each switch and lists outstanding requirements. Existing iPhone clients receive the strategy summary in the trial hypothesis.
