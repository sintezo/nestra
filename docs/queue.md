# Nestra 0.31 Durable Bounded Queue, Physical Device Evidence & Gated Learning

`skill/scripts/nestra_queue.py` and `skill/scripts/nestra_learning.py` implement the pure Python standard-library 0.31 layer specified in [docs/vision/autonomous-delivery.md](vision/autonomous-delivery.md) and [docs/vision/hill-climbing-027-028.md](vision/hill-climbing-027-028.md):

1. **Durable bounded owner-approved queue** (`queue.json` immutable approval + `queue.jsonl` append-only ledger).
2. **Physical device evidence import** via `nestra_app_perf` with strict provenance binding to candidate/baseline commit HEADs and frozen controls.
3. **Completed pipeline outcome feedback & gated policy learning** via `nestra_efficiency` (300+ disjoint blind balanced PL/EN 5-category pairs, one-shot holdout receipts, zero automatic policy edits, zero auto-added missions).
4. **Zero-side-effect read integration** for single pipelines via `extras(state)` and `device_verified(state, head, scenario)`.

---

## 1. Durable Bounded Queue Contract

### Approval & Hash Binding (`queue.json` + `queue.jsonl`)

The owner explicitly supplies approved pipeline state directories, each containing:
- `pipeline.json` (immutable owner approval, regular non-symlink file)
- `pipeline.jsonl` (append-only pipeline ledger, regular non-symlink file)

At `approve_queue(...)` / `nestra queue approve` time:
- Every item's raw `pipeline.json` SHA-256 (`pipeline_json_sha256`) and `pipeline_id` are bound inside `queue.json` and recorded in the `QUEUE_APPROVED` genesis event of `queue.jsonl`.
- `queue.json` carries a canonical `queue_sha256` digest, and `queue.jsonl[0]` binds the raw file SHA-256 (`queue_json_sha256`) of `queue.json`.
- Dependency graphs (`depends_on`) are validated as strict DAGs (missing dependencies, self-dependencies, and cycles are rejected without creating `queue_dir`).
- Any relative `--wall-s` lifetime is converted to an absolute Unix timestamp (`limits.deadline`) at approval time so restarts never extend the deadline.
- Before every `p.advance()` and on every read, item `pipeline.json` hashes are re-verified; tampering marks the affected item `blocked` (`pipeline_approval_tampered`) and prevents `p.advance()` from running on it.

### Scheduling, Independent Progress & Boundaries

Add `--require-device app_chat` to `nestra pipeline plan` to bind a physical check before delivery. Import paired observations for the approved base and the candidate recorded during verification. Run the queue with `--poll-waiting` to reconcile the evidence. Removing the evidence invalidates the displayed result.

The queue checks token and call thresholds between advances. A running mission can exceed either threshold before the next check. Use the absolute deadline and each mission's own limits to bound work in progress. Cancellation prevents further steps and external writes once observed. It cannot retract a request already sent.

- **Lazy `nestra_pipeline` integration**: `nestra_queue` lazily imports `nestra_pipeline as p` and calls:
  - `p.snapshot(state: Path) -> dict` returning `{pipeline_id, goal, phase, status, verified, next_action, elapsed_s, wall_s, calls, reported, tokens}` (`status` in `ready | running | waiting | blocked | completed | interrupted | expired`).
  - `p.advance(state: Path, *, deadline: float | None = None) -> snapshot`, where `deadline` is absolute Unix seconds computed as the minimum of active queue, wall-budget, item, and caller deadlines. `p.advance` internally rechecks owner authority.
- **Priority & Dependencies**: Among runnable items (`ready` or `running`) whose dependencies have all reached verified `completed` status, the scheduler selects the highest integer `priority` first (default `0`), breaking ties deterministically by approval order (`order_index`, then `pipeline_id`).
- **Independent progress**: A `blocked`, `expired`, `interrupted`, or `waiting` item never stalls independent runnable items. Downstream dependents of a blocked item become `blocked` (`dependency_blocked:<id>`); downstream dependents of a waiting item stay `waiting_dependency` until their predecessor completes with `verified=True` (and `device_verified=True` when `required_device_scenario` is configured).
- **Zero false successes**: A pipeline reporting `status="completed"` with `verified=False` is treated as `blocked` (`unverified_completion`), never unlocks dependents, and never counts toward `completed`.
- **Crash recovery**: Each advance brackets `p.advance()` with `ITEM_ADVANCE_START` and `ITEM_ADVANCE_END` (`fsync`'d). After a crash (including torn trailing JSONL lines), read-only `snapshot_queue()` and `extras()` report `needs_recovery=True` with zero writes; the next write command (`advance` / `run`) atomically repairs any torn tail, reconciles the crashed attempt against `p.snapshot()`, preserves the consumed attempt and elapsed wall time across downtime, and avoids duplicate `p.advance()` if the pipeline already completed.
- **Cancellation & owner revocation**: `cancel_queue()` appends `QUEUE_CANCELLED` under the short ledger lock (even while an advance is in flight) and stops all subsequent mutations. Owner/permission errors raised by `p.advance()` append `QUEUE_OWNER_REVOKED` and halt the queue without ever auto-restoring consent.

### True Incomplete Usage Aggregation

Queue `usage` aggregates across **all** items (including completed, blocked, cancelled, expired, and failed attempts):
- `calls`, `reported`, `unreported_calls`, `token_coverage`
- `tokens`: integer sum **only** when `calls > 0`, `reported == calls`, and every active item has complete token telemetry; otherwise `None` (never replaced with `0`).
- `known_tokens`: honest lower-bound sum across reported calls.
- `incomplete_items`: list of `pipeline_id`s with unreported calls.
- When `limits.max_tokens` is configured and active work has incomplete token telemetry, the queue stops with `incomplete_token_telemetry_for_budget` rather than falsely claiming compliance with a hard token limit.

---

## 2. Physical Device Evidence Provenance (`device_verified`)

In a physical Release build, open the offline performance export. Use a single device, network profile, dataset and warmup protocol. For each batch, capture both builds in the stated order. Use the same first pair number for both builds and advance it by the batch size for the next batch in that order. AB and BA have separate number ranges. For cold starts export one observation per launch and advance by one. Clear the observation buffer before collecting the next batch. Combine the resulting JSONL files without editing rows. A balanced comparison requires at least 100 matched pairs.

Only a scenario bound to the approved mission may gate an external action. A queue inherits the mission’s requirement. Approving a queue with a conflicting or additional delivery requirement fails before dispatch. The Mac links imported records to the supplied commit IDs and checks the approved baseline and verified candidate. The owner is responsible for matching each exported build to its commit.


`import_device_evidence(state, input_path, *, candidate_head, baseline_head, ...)` invokes `nestra_app_perf` offline and appends a tamper-evident (`evidence_sha256`) record to `state/device_evidence.jsonl` bound to:
- `candidate_head` and `baseline_head` (strict 40- or 64-hex Git commit SHAs; must differ; any embedded head metadata in observations must match).
- `pipeline_json_sha256` (raw SHA-256 of `state/pipeline.json`) and `input_sha256` (raw SHA-256 of the observation file).
- Frozen single-valued controls across all pairs: `source="physical_device"`, `build_config="Release"`, `dataset_split in ("holdout", "separate")`, consistent `device`, `os_version`, `network_profile`, `dataset_id`, and optional `warmup`, with exact baseline/candidate control parity on every pair.
- `nestra_app_perf` gates: `>= 100` valid pairs, balanced `AB`/`BA` order, 95% paired bootstrap CI excluding zero, zero functional failures/timeouts/skeletons, and `<= 5%` regression guards.

Read-only verification:
```python
from pathlib import Path
import nestra_queue as nq

ok: bool = nq.device_verified(Path("/path/to/pipeline_state"), head, "app_chat")
```
- Strictly zero side effects (no writes, no locks, no directories created).
- Fails closed (`False`) on missing evidence, tampering, non-physical sources, Debug/dev splits, HEAD drift, or `pipeline.json` modification.

---

## 3. Outcome Feedback & Gated Policy Learning

- `record_pipeline_outcome(learning_dir, state, ...)` and `record_queue_outcomes(queue_dir, learning_dir, ...)` record terminal pipeline outcomes into `learning_dir/outcomes.jsonl` idempotently.
  - Free observations (`split="observation"`) never auto-add missions to any queue and never leak into frozen holdout splits.
  - Non-measured provenance (`synthetic`, `simulated`, `mock`) is strictly separated from `measured` evidence and can never substantiate promotion.
- `evaluate_learning_gates(learning_dir, ...)` delegates paired evaluation and bounded dev hill climbing to `nestra_efficiency.py`:
  - Enforces `>= 300` disjoint blind balanced PL/EN 5-category holdout pairs (`AB`/`BA` order, complete telemetry, zero provider failures, intact guardrails, 95% CIs, `>= 50%` token reduction, `>= 95%` pass / `>= 50%` failure halving, `>= 90%` first-pass).
  - Enforces one-shot holdout receipts under `learning_dir/holdout_receipts/` (re-evaluating the same holdout raises `HoldoutReplayError`).
  - Requires measured reliability of at least 80% across at least five planned pairs before consuming the holdout. Optionally checks physical device verification (`device_verified`).
  - Records versioned proposals in `learning_dir/proposals.jsonl` with rollback lineage, `auto_deploy: false`, `policy_edited: false`, and `requires_owner_approval: true`.

---

## 4. Single-Pipeline Read-Only Integration API

```python
from pathlib import Path
import nestra_queue as nq

info = nq.extras(Path("/path/to/pipeline_state"))
# Optional keys present only when relevant metadata exists:
# {
#   "queue": {"waiting": int, "blocked": int, "completed": int},
#   "learning": {"tasks": int, "eligible": bool},
#   "device_verified": bool,
# }
```

`extras(state)` is strictly read-only, creates no files or locks, and **never** calls `nestra_pipeline.snapshot()` (safe to invoke directly inside `nestra_pipeline.snapshot(state)`).

---

## 5. CLI Reference (`nestra queue ...`)

```sh
# Approve a durable bounded queue of approved pipeline state directories
nestra queue approve \
  --queue-dir /path/to/queue \
  --pipeline /path/to/pipe_a \
  --pipeline /path/to/pipe_b \
  --priority pipe_a=10 --priority pipe_b=5 \
  --depends-on pipe_b=pipe_a \
  --wall-s 28800 \
  --max-attempts 5

# Inspect queue status and honest usage (read-only)
nestra queue status --queue-dir /path/to/queue

# Advance one step or run bounded queue loop
nestra queue advance --queue-dir /path/to/queue
nestra queue run --queue-dir /path/to/queue

# Durably cancel a queue
nestra queue cancel --queue-dir /path/to/queue --reason owner_stop

# Read-only extras for a single pipeline
nestra queue extras --state /path/to/pipe_a

# Import & verify physical Release device observations bound to candidate HEAD
nestra queue device-import \
  --state /path/to/pipe_a \
  --input /path/to/iphone_release_pairs.jsonl \
  --candidate-head <40-or-64-hex-sha> \
  --baseline-head <40-or-64-hex-sha> \
  --device "iPhone 16 Pro" \
  --network-profile LAN \
  --require-all-guards \
  --fail-on-reject

nestra queue device-verify \
  --state /path/to/pipe_a \
  --head <40-or-64-hex-sha> \
  --scenario app_chat

# Record completed outcomes, inspect status, and run 0.28/0.31 learning gates (no auto policy edits)
nestra queue learn-record --learning-dir /path/to/learning --queue-dir /path/to/queue
nestra queue learn-status --learning-dir /path/to/learning
nestra queue learn-evaluate --learning-dir /path/to/learning --dataset /path/to/dataset.json --reliability-json /path/to/reliability.json
```
