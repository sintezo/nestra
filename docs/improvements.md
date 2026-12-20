# Measured tool improvements in Nestra 0.41

```sh
nestra improvements suggest --project "$SOURCE_UID"
```

Use the stable project UID from the host registry. The command is local and read-only. It returns up to five suggestions, most frequent first. A suggestion can be useful before enough measurements exist to judge the result.

## What appears in the conversation

The host can call `nestra_improvements.conversation_context(project_uid, auth_dir=store.auth_dir)` after validating the current conversation and project binding. The result has `status`, a Polish `summary` and structured `proposals`. Only `available` has a nonempty summary. Other states are `empty`, `suppressed` and `unavailable`. Keep the comparison and rollback CLI outside model and remote tools.

* The private [intervention registry](../skill/scripts/nestra_interventions.py) groups events by category and cause fingerprint. A group must include this project and at least one other project UID. Duplicate event IDs count once. Owner decisions, declined events and entries without affirmative automation eligibility are excluded. Sign-in remains an owner action even if a session check is proposed.
* Only event and project counts cross project boundaries. The host generates actions from fixed categories. It omits free text, cause digests, identifiers, paths, library contents and other projects' measurements. Counts indicate recurrence and do not establish reuse rights.
* The host reads [terminal pipeline outcomes](queue.md) for this UID, matching intervention `run_id` to `pipeline_id`. It includes only unique measured jobs with valid ledger sequencing and digests. A job contributes once per group. The result shows sample count, mean elapsed seconds, interventions, USD and fraction of accepted results. A missing measurement stays null. An unlinked incident contributes to recurrence only.
* The proposed experiment has one pair, 600 seconds and USD 1 total as planning limits. Its cost estimate is twice the mean observed job cost, or null without complete call costs. Check affordability and set actual runner limits separately before starting. The comparison never starts work or spends this budget.
* The host checks library status and flags existing matching tools and conflicting revisions. With no library it offers creating one, connecting one, keeping changes local or deferring. A saved `project` or `defer` choice suppresses suggestions. Use the library's separate owner workflow for decisions, scope changes, review, independent examples and activation. Keep project-specific rules, account data and private inputs local.

The optional global arguments `--auth-dir PATH`, `--learning-dir PATH` and `--home PATH` go before the subcommand. Defaults are the host auth directory, its sibling `learning`, and `NESTRA_LIBRARY_HOME` or the sibling `library`. Select the same outcome ledger for both measurements. A corrupt or oversized ledger (above 32 MiB) cannot justify an improvement or rollback.

## Record a pair on a second project

Choose a neutral scenario in another project and hold its inputs, acceptance checks, host and policy constant. Run it once with the approved baseline and once after separate approval and activation of the candidate. Give the two jobs distinct pipeline IDs and approvals. Record them in execution order with the same scenario `task_id` and the second project's UID. Capture the pin at job start and keep that snapshot through completion.

```python
# In the trusted job runner at launch
pin = nestra_library.pin(target_uid, tool, home=library_home)
used = {tool: pin["sha"]}

# At completion, attach the captured revision to a measured call.
# call_details has one entry per actual call and actual cost_usd for each.
call_details[0]["tool_pins"] = used
nestra_learning.record_pipeline_outcome(
    learning_dir, pipeline_state, project=target_uid, task_id=scenario,
    policy_id=policy_id, calls_detail=call_details,
    owner_interventions=observed_count, provenance="measured",
)
```

The recorder is trusted to supply real counts, call costs and launch pins. Existing queue summaries may lack costs or pins. Never reconstruct old pins from the active version. A job without per-call telemetry needs better instrumentation before comparison. The ledger contains private data and stays outside the tool repository.

```sh
nestra improvements compare --source "$SOURCE_UID" --project "$TARGET_UID" \
  --tool environment-check --before-sha "$BASE_SHA" --after-sha "$CANDIDATE_SHA" \
  --pair "$BEFORE_JOB" "$AFTER_JOB"
```

Supply full 40-character commit IDs. Repeat `--pair` for additional scenarios, up to 100 pairs with no reused jobs. The owner identifies the originating project. Both members of each pair must belong to the distinct target project. The tool checks the job records and matching scenario and policy IDs. The owner verifies the underlying scenario and controls.

The report includes individual observations, equally weighted before and after means and after-minus-before deltas. A lower success fraction or higher elapsed time, cost or intervention count is a regression, even with gains elsewhere. A complete trial without a regression is `failed` if no candidate result was accepted, otherwise `improved` for at least one gain or `unchanged` for a tie. These are sample comparisons without a statistical significance claim. Missing, ambiguous, synthetic, mismatched or unbound evidence gives `incomplete`. Zero seconds is ambiguous in the upstream ledger. Explicit zero cost and zero interventions are valid.

## Authorize a measured rollback

Review the complete report. Only a regression marked `owner_approval_required` is eligible. The local owner repeats the exact command with the printed trial digest.

```sh
nestra improvements compare --source "$SOURCE_UID" --project "$TARGET_UID" \
  --tool environment-check --before-sha "$BASE_SHA" --after-sha "$CANDIDATE_SHA" \
  --pair "$BEFORE_JOB" "$AFTER_JOB" --authorize-rollback "$TRIAL_SHA256"
```

Both projects must allow library use. The candidate must still be active and conflict-free. The host inspects both revisions and rejects extra permissions. It rechecks the evidence and calls `library.rollback` only for that target project, exact candidate and immediate prior approved baseline. The library checks the pin again under its lock. Running jobs retain their snapshots. This command never grants access, edits policy, publishes code or activates a new revision.

Inspect private receipts under `AUTH_DIR/improvements/`. The digest binds the project UIDs, library location, tool, revisions, jobs, measurements and eligibility. Identifiers other than commit IDs are hashed. Files have mode 0600. A review creates `DIGEST.json`, authorization exclusively creates `DIGEST.authorized.json` before mutation, and the result goes to `DIGEST.result.json`. A consumed authorization cannot be replayed. If a crash leaves authorization without a result, check the current library pin manually. An incomplete report is a successful measurement query. CLI exit 1 indicates an unavailable suggestion or refused/unconfirmed rollback. Exit 2 indicates invalid arguments, ineligible authorization or a local receipt error.

## Run a local before and after experiment

The Mac can measure an activated Python tool directly on a second project's independent acceptance cases. Supply the same local JSON array of 2–16 objects with distinct `context`, `input` and `expected` values as in [the package format](tool-library.md). Use neutral data that the activated code is allowed to see.

```sh
nestra improvements measure --project "$TARGET_UID" --tool offset --cases "$CASES"
```

Record the returned pipeline ID. Activate the approved candidate separately, repeat the command and compare the two pipeline IDs using the procedure above. A failed check exits with status 1 and still produces a measured record. The runner captures the active revision and loads those exact committed bytes once, passes only the input to each isolated process and binds the scenario to a digest of the suite. Only references, measurements and digests are recorded. The runner checks the source of each measurement and the host before comparison.

This experiment measures one local batch, including interpreter startup, with zero provider charges and no interactive prompts. It does not measure a full coding mission or its cost. Small elapsed-time differences may be noise. Repeat the pair with independent inputs before drawing conclusions. A regression requires explicit approval of the comparison receipt to restore the previous version.
