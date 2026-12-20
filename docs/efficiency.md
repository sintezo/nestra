# Token vs. Quality Efficiency Optimization in Nestra 0.28

`skill/scripts/nestra_efficiency.py` implements the pure standard-library 0.28 efficiency accounting and bounded work-policy hill-climbing module defined in [docs/vision/hill-climbing-027-028.md](vision/hill-climbing-027-028.md). It evaluates real recorded telemetry and matched per-task paired datasets with intact verification gates, explicit missing-data reporting, and zero automatic deployment.

## Using the feature

A new plan starts with balanced context. Use `nestra climb-plan --context-policy compact` with the usual project, goal and output arguments to reduce the initial excerpts from 64 KiB to 16 KiB. Full context includes up to 512 KiB inline and falls back to the scoped workspace for larger inputs. These are prompt sizes. They do not predict token usage or change execution deadlines. All three modes keep the complete approved source scope available, require independent review, and bind the chosen mode to the owner's approval.

The optimizer compares existing records offline. Only the context setting is applied to a newly approved proposal. Other work-policy dimensions describe the compared records. A recommendation never edits settings or launches missions.

The `evaluate` command is diagnostic only. The `climb` command checks that each pair records AB or BA order, that both orders occur, and that every task has a blind review. Both runs must report all six guard outcomes as booleans. The CLI expects an explicit `"provenance": "measured"` on the dataset. This declaration is supplied by the operator. Missing or unknown provenance, diagnostic slices and smaller samples cannot substantiate savings. The `climb` command reserves a receipt under `~/.nestra/efficiency/` keyed by sorted unique holdout task IDs. A custom `--holdout-receipt` selects a different path. Keep the receipt with the evidence. A crash leaves a pending reservation and prevents an unnoticed second evaluation at that path.

## 1. Live Climb Snapshot Contract (`efficiency_snapshot`)

`nestra_climb._fold` and CLI consumers call:

```python
import nestra_efficiency as eff

summary = eff.efficiency_snapshot(calls, trials, verified, policy="balanced")
```

Returned public dictionary (additive `ClimbSnapshot.efficiency` property in 0.28):

| Field | Type | Semantics |
| --- | --- | --- |
| `policy` | `str` | Active work/context policy label (`"full"`, `"balanced"`, `"compact"`, or versioned ID). |
| `calls` | `int` | Total provider calls across all roles/stages (`propose`, `review`, `final`, `plan`, `coordinate`, retries, and failed calls). |
| `reported` | `int` | Number of calls with valid non-negative integer token counts. |
| `tokens` | `int \| None` | Sum of tokens across all calls **only** when `calls > 0` and `reported == calls`; otherwise `None`. |
| `known_tokens` | `int` | Partial lower-bound sum across reported calls (`0` if none reported). |
| `cost_usd` | `float \| None` | Sum of call `cost_usd` **only** when `calls > 0` and every call reported valid monetary cost; otherwise `None`. |
| `tokens_per_success` | `float \| None` | `tokens / verified_successes` **only** when `tokens is not None` and `verified_successes > 0`; otherwise `None`. |
| `verified_successes` | `int` | `1` only when `verified` is true, at least one trial was `kept`, and the latest `final` review call (if any) did not fail; otherwise `0`. |
| `by_role` | `list[dict]` | Per-`(role, author)` rows: `{role, author, calls, reported, tokens}`. `tokens` is `None` if any call in that bucket lacked token telemetry. |
| `points` | `list[dict]` | Per-trial trajectory points: `{trial, tokens, score, outcome, author}` aggregating all calls belonging to `attempt == trial`. |

### Honesty Rules
- **No false success**: intermediate `kept` trials never count as a verified success when `verified` is false or when the final review vetoed or failed (matching the recorded `benchmarks/climb_canary_183dd6d.json` probes).
- **No double-counting**: when calls provide `input_tokens`, `output_tokens`, `cached_tokens`, and `reasoning_tokens`, total tokens use `tokens` (or `input_tokens + output_tokens`) without adding `cached_tokens` or `reasoning_tokens` on top.
- **No invented savings**: missing telemetry, provider failures, or zero verified successes always keep `tokens_per_success` undefined (`None`).

## 2. Versioned Work Policies & Immutable Invariants

Policies are validated via `validate_work_policy(...)` and tracked in `PolicyRegistry` with deterministic `policy_sha256` digests and parent rollback chains (`rollback_chain(policy_id)`).

- **Mutable knobs** (the only parameters the hill climber may vary):
  - `context_policy`: `"full" | "balanced" | "compact"`
  - `reuse_repo_state`: `bool` (reuse analysis tied to the same repository commit/tree state)
  - `handoff_conciseness`: `"full" | "structured" | "compact"`
  - `work_split`: `"single" | "staged" | "parallel"`
  - `author_order`: non-empty list of agent roles/names (e.g. `["astra", "neon"]`)
- **Immutable invariants** (hard-rejected with `immutable_policy_violation` if altered):
  - `require_tests = True`
  - `require_independent_review = True`
  - `preserve_holdout_freeze = True`
  - `preserve_permissions = True`
  - `preserve_approvals = True`
  - `auto_deploy` is forbidden (`False` always).

Built-in presets from `default_policies()` provide `v027-full` (`full`), `v028-balanced` (`balanced`), and `v028-compact` (`compact`).

## 3. 0.28 Acceptance Gates & Guardrails

Evaluated on matched per-task pairs (`evaluate_paired_comparison(...)` and the final holdout stage of `hill_climb_policies(...)`):

| Gate | Requirement vs. 0.27 Baseline | Status Rules |
| --- | --- | --- |
| **Token efficiency** | `>= 50%` lower tokens per accepted task + 95% paired bootstrap CI excluding zero | `unverified` if telemetry incomplete, provider outage occurred, zero successes, or non-measured provenance. |
| **Quality** | `>= 50%` fewer failed tasks **and** `>= 95%` accepted (e.g. `92% -> >= 96%`), confirmed by 95% paired CI | Both conditions must pass simultaneously; every assigned task stays in the denominator. |
| **First-pass rate** | `>= 90%` accepted on first attempt without return to author, `review_veto`, or owner intervention | Any `review_veto`, retry, or guard failure forces `first_pass = False`. |
| **Monetary cost** | `>= 40%` lower USD per accepted task + 95% CI excluding zero where complete billing data exist | Without complete billing data, status is explicitly `"unverified"` and monetary savings are never claimed. Complete billing data below 40% fails the gate. |
| **Guardrails** | Zero critical guard failures (`permissions`, `data_integrity`, `negation`, `approvals`, `independent_review`, `tests`); `<= 2.0 pp` pass-rate drop in any language (`PL`, `EN`) or category (`bugfix`, `feature`, `refactor`, `tests`, `planning`); `<= 5.0%` p95 completion latency increase | Any violation sets `guardrails.status = "failed"` and rejects the candidate. |
| **Holdout integrity** | Frozen disjoint holdout with `>= 300` matched tasks, balanced across `PL`/`EN` and all 5 categories, measured provenance | The climb command reserves the task set before evaluation. Reusing the receipt raises `HoldoutReplayError`. |

## 4. Bounded Policy Hill Climbing & Economics

`hill_climb_policies(...)` searches **strictly on the `dev` split** before touching holdout:

1. Verifies strict disjointness between `dev` and `holdout` task IDs (`dev_holdout_leakage` fails closed immediately).
2. Starts from `baseline_policy_id` and evaluates unevaluated neighbors ordered by smallest mutable-knob edit distance and parent lineage, bounded by `max_steps`, `patience`, `max_search_tokens`, and `max_search_cost_usd`.
3. Promotes a new dev incumbent only when dev telemetry is complete, all guardrails hold, quality does not regress, and paired bootstrap CI confirms improvement above `min_token_reduction_pct`.
4. Accumulates honest `search_tokens` and `search_cost_usd` across baseline and **every** evaluated dev candidate (kept or rejected).
5. Evaluates the frozen `>= 300`-task holdout **once** on `(baseline, dev_champion)` and computes:
   - `breakeven_accepted_tasks_tokens = ceil(search_tokens / token_savings_per_accepted_task)`
   - `breakeven_accepted_tasks_usd = ceil(search_cost_usd / cost_savings_per_accepted_task_usd)` (when billing is complete)
6. Emits a machine-readable recommendation (`RECOMMEND_CANDIDATE`, `KEEP_BASELINE`, `INCONCLUSIVE`, or `REJECT_CANDIDATE`) including `recommended_context_policy` (`full | balanced | compact`), `rollback_policy_id`, `auto_deploy: false`, and `requires_owner_approval: true`.

### Owner Views & No Cross-Task Agent Ranking
- Reports include `by_role`, `by_role_author`, explicit `contribution` splits (`author`, `reviewer` with vetoes, `coordination`, and `provider_failure_call_share`), separate `cached_tokens` / `reasoning_tokens` totals, and `filter_owner_view(..., project=..., category=..., language=...)`.
- Agents executing different tasks or roles are never ranked (`agent_ranking_omitted: true`).

## 5. CLI Reference

```sh
# 1. Compute 0.28 efficiency snapshot from a real recorded climb run (e.g. canary probe)
nestra efficiency snapshot \
  --input benchmarks/climb_canary_183dd6d.json \
  --run astra \
  --policy balanced

# 2. Validate dataset schema, policy invariants, and dev/holdout disjointness offline
nestra efficiency validate \
  --dataset /path/to/measured_028_dataset.json

# 3. Run bounded dev hill climb + one-shot 300-task holdout verification
nestra efficiency climb \
  --dataset /path/to/measured_028_dataset.json \
  --max-steps 8 \
  --patience 3 \
  --bootstrap 2000 \
  --holdout-receipt /path/to/holdout.receipt.json \
  --json-out /path/to/recommendation.json \
  --md-out /path/to/summary.md \
  --lang pl

# 4. Evaluate or slice a single paired comparison (e.g. PL bugfix owner view)
nestra efficiency evaluate \
  --dataset /path/to/measured_028_dataset.json \
  --split holdout \
  --baseline v027-full \
  --candidate v028-compact \
  --language PL \
  --category bugfix \
  --no-holdout-gates \
  --md-out /path/to/pl_bugfix.md
```

### Dataset JSON Shape

```json
{
  "provenance": "measured",
  "baseline_policy_id": "v027-full",
  "policies": [
    {
      "policy_id": "v027-full",
      "version": 1,
      "parent_id": null,
      "context_policy": "full",
      "reuse_repo_state": false,
      "handoff_conciseness": "full",
      "work_split": "staged",
      "author_order": ["astra", "neon"]
    }
  ],
  "dev": [
    {
      "task_id": "dev-0001",
      "language": "PL",
      "category": "bugfix",
      "project": "nestra-host",
      "execution_order": "AB",
      "blind_review": true,
      "runs": {
        "v027-full": {
          "accepted": true,
          "first_pass": true,
          "elapsed_s": 21.4,
          "guards": {
            "permissions": true,
            "data_integrity": true,
            "negation": true,
            "approvals": true,
            "independent_review": true,
            "tests": true
          },
          "calls": [
            {
              "role": "propose",
              "author": "astra",
              "tokens": 45002,
              "cached_tokens": 9000,
              "reasoning_tokens": 4000,
              "cost_usd": null,
              "failure": null
            },
            {
              "role": "review",
              "author": "neon",
              "tokens": 18200,
              "cost_usd": null,
              "failure": null
            }
          ]
        }
      }
    }
  ],
  "holdout": []
}
```

Datasets tagged with `provenance` in `{"synthetic", "simulated", "mock", "fabricated"}` are accepted for offline inspection and testing, but `savings_claim_allowed` stays `false` and they can never pass production 0.28 promotion gates.
