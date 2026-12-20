# ARCHITECT readiness in 0.39

Check the [draft or reviewed plan](architect.md) on the Mac that will execute it. The command accepts either file and uses the local host identity. It reads the Git base and checks prerequisites without executing project commands, changing permissions or starting work.

```sh
nestra architect readiness --repo "$PROJECT" --file "$D/draft.json" --outline
nestra architect readiness --repo "$PROJECT" --file "$D/draft.json"
```

The outline groups preparations in serial execution order. JSON adds a row for every task, the source predictions, check evidence, downstream dependencies and the host binding. A successful command means the report was produced. Check `can_start`, `stop_before` and `blockers` before proceeding. An unresolved prerequisite on a later task allows earlier work to start. A blocker on the first task gives `can_start=false`. These are advisory recommendations. The runner still requires the usual exact approvals, checks and review.

## Ask both models

```sh
nestra architect readiness --repo "$PROJECT" --file "$D/draft.json" --models
nestra architect readiness --repo "$PROJECT" --file "$D/reviewed.json" --outline
```

Only `--models` requests new predictions. It sends the goal, blueprint and gate assignments to the built-in Astra High and Neon High bridges. Use it only with material both providers may read. Each receives the same input independently, with up to 240 seconds per provider and no retry. Budget two additional provider calls per explicit request. Usage is shown separately in `model_usage`. The usual planning, safety, sign-off and challenge calls are unchanged.

Each model returns a list of prerequisite codes for every task. An empty list means no additional requirement. A duplicate, missing or extra task or an unsupported code rejects the pair. A complete pair is saved privately under `~/.nestra/architect/readiness` for this repository and exact draft. A failed refresh returns an error and leaves any previous complete pair intact. Refreshing a card or omitting `--models` only reads this cache. The outline says when the model assessment is pending. The signed document, its digest and approval receipts remain unchanged.

## What the host can verify

The host checks the union of both predictions, task hints and known execution needs. It looks up Git, Codex, agy and direct check executables on PATH. It associates integration, acceptance and system checks with the task closing each gate. A changed or unreadable Git base requires a recheck before the first task. A program found on PATH confirms executable discovery only. It gives no assurance about versions, provider quotas, credentials or test results. Paths and nonstandard commands stay unverified. Unlisted executable names appear as opaque check identifiers. Inspect the corresponding task and gate commands locally to identify them.

| State | Interpretation |
| --- | --- |
| `ready` | Available according to the stated evidence |
| `missing_tool` | An executable or browser integration is unavailable |
| `missing_access` | A host observation reports a missing account, permission, login or expired session |
| `owner_action` | A manual step or physical device needs the owner's attention |
| `unknown` | No reliable current evidence, a stale base or an unresolved prediction |

English and Polish task titles, work and fallback instructions supply hints. These can miss requirements or flag a phrase out of context. Check the per-task list before relying on it. Use `[needs:session:1]` in task text for one service and `[needs:session:2]` for another. Reuse a slot wherever the same login is needed. The same convention works for `account`, `permission`, `device` and `owner` with slots 1–99. Without slots all occurrences of a kind share one check. Set these in the blueprint before negotiation.

Tool preparation is a proposal requiring separate approval. The time cost estimate is 120 seconds per missing executable with a 300-second limit, or 300 seconds for browser setup with a 600-second limit. Each proposal allows one attempt followed by its stated acceptance check. These defaults describe a separate time budget. No setup runs, no money is spent on installation and no mission budget is extended by this report.

## Fresh access and browser evidence

The host reads an optional local observation file. Without a trusted observation, session and device availability stay unknown. Readiness never reads browser profiles, cookies or tokens. Browser checks use the same host Node and Playwright discovery as Living Eyes, excluding project-local modules. Confirmation additionally needs a fresh successful browser launch observation.

A trusted local integration can write `~/.nestra/architect/readiness/<binding>.json` after checking the relevant service or device on this Mac. Use the full `binding` from the JSON report for both the filename and the field. This value covers the repository, exact draft and node. Write an owner-only regular file (mode 0600) atomically, outside the project, without symlinks. Use integer Unix seconds and a lifetime of at most 900 seconds, shortened to any known earlier access expiry. For example, the following illustrates the shape with fixed timestamps.

```json
{
  "binding": "<binding>",
  "observations": {
    "browser": {"state": "present", "checked_at": 1800000000, "expires_at": 1800000300},
    "session:1": {"state": "expired", "checked_at": 1800000000, "expires_at": 1800000300}
  }
}
```

Use `present` or `missing` for a checked prerequisite. Only a session accepts `expired` to report an observed sign-out. The freshness window belongs to the observation. Once it ends, even an earlier positive result becomes `unknown`. Replace or remove the observation immediately on revocation. The local integration is trusted as the account owner. A report cannot authenticate a service by itself or grant access.

Run the same check on each Mac after a switch, before starting and after any access change. For a browser task, one Mac can have a confirmed integration while a second lacks Playwright. The second offers switching hosts or preparing the integration. On either Mac an expired service session separately asks the owner to sign in. A single login shared across five tasks produces one intervention with all five task IDs and any additional downstream dependents.
