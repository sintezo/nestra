# Nestra Hill-Climbing Evaluator Profiles & Calibration (`v0.26.0`)

`skill/scripts/nestra_climb_eval.py` implements the trusted host-side evaluator contract for AI hill climbing (`docs/vision/ai-hill-climbing.md`). Every candidate sample runs inside an isolated macOS Seatbelt (`sandbox-exec`) subprocess and is scored by an external non-candidate judge against separated hidden labels.

## 1. Python Contract (`import nestra_climb_eval as ev`)

### `ev.profile(repo: Path, name: str | None = None) -> dict`

Returns a verified profile dictionary with the following keys:

| Key | Type | Description |
|---|---|---|
| `profile` | `str` | Stable profile ID (e.g. `"routing"`, `"latency"`). |
| `metric` | `str` | Primary metric name (e.g. `"accuracy"`, `"latency"`). |
| `unit` | `str` | Metric unit (`"%"`, `"ms"`). |
| `direction` | `"min" \| "max"` | Optimization direction. |
| `target` | `float` | Default target value. |
| `min_delta` | `float` | Minimum improvement threshold (calibrated against noise floor for `paired_ab`). |
| `guards` | `list[str]` | Human-readable mandatory correctness/safety checks. |
| `sampling` | `"fixed_baseline" \| "paired_ab"` | Sampling strategy. |
| `immutable_paths` | `list[str]` | Repo-relative paths candidates must never modify. |
| `allowed_scope` | `list[str]` | Repo-relative paths candidates are permitted to edit. |
| `evaluator_sha256` | `str` (64 hex) | Frozen SHA-256 covering evaluator version, evaluator script bytes, profile contract, runner definition, dev/holdout input digests, and separate label digests. |

Resolution rules:
- **Built-in `routing`**: automatically available for Nestra repositories containing `skill/scripts/{nestra_chat,nestra_agent_tools,nestra_shared_folders,nestra_project_setup}.py`.
- **Locally registered profiles**: loaded from the Mac's trusted registry (`NESTRA_CLIMB_REGISTRY_DIR`, default `~/.nestra/climb-profiles`) ONLY after `calibrate` succeeds and frozen digests verify.
- **Fail closed**: raises `ValueError("calibration_required")` when no ready profile matches `repo`, when a requested `name` is unavailable/uncalibrated, or when `name is None` and multiple ready profiles exist for `repo` (ambiguous).
- **Tamper detection**: raises `ValueError("evaluator_tamper:...")` if any frozen manifest, fixture, label, or registry digest fails verification.

### `ev.measure(repo: Path, checkout: Path, spec: dict, *, holdout: bool = False, timeout_s: float = 60.0) -> dict`

Executes **exactly one** isolated sample from a fresh `checkout` within `timeout_s` and returns:
- `score`: `float | None` (preserved even when a correctness/safety guard fails so the owner sees why a fast/high-score attempt was rejected; `None` on crash, timeout, or invalid output)
- `passed`: `bool`
- Safe non-sensitive diagnostics (`profile`, `holdout`, `elapsed_s`, `failure_reason`, `guard_failures`, `breakdown`).

Verification & error taxonomy:
- **Plan-merged `spec`**: looks up the fresh profile for `(repo, spec["profile"])`, enforces `spec["evaluator_sha256"] == fresh["evaluator_sha256"]`, enforces immutable contract fields (`profile`, `metric`, `unit`, `direction`, `sampling`), and verifies candidate `checkout` has not modified `immutable_paths`. Plan-level overrides (`target`, `min_delta`, `max_trials`, `patience`, `wall_s`, `authors`, `objective_sha256`) are preserved without error.
- **Candidate failure** (crash, syntax error, timeout, sandbox violation by candidate, invalid JSON, guard violation): returns `{"score": float | None, "passed": False, ...}`.
- **Infrastructure error** (non-macOS platform, missing `/usr/bin/sandbox-exec`, Seatbelt launch/compile failure): raises `RuntimeError`.
- **Tamper error** (digest mismatch, modified fixtures/labels/manifest, symlink traversal, modified immutable paths): raises `ValueError`.
- Callers (such as `nestra_climb.py`) handle repeated `paired_ab` sampling and durable journaling. A helper `ev.evaluate_paired_ab(...)` is also provided for calibration and pilot runs.

## 2. Isolation Model (macOS `sandbox-exec`)

Every candidate subprocess runs under `/usr/bin/sandbox-exec` with:
- `(deny default)` + `(import "bsd.sb")` + `(deny network*)` + `(deny file-write*)` (only `/dev/null` and `/dev/zero` writable).
- **No `process-fork`**; `process-exec` and `file-map-executable` restricted strictly to the resolved Python runtime root (blocks spawning `git`, `sh`, `curl`, etc.).
- **Restricted read-only filesystem**: only the Python runtime and the narrowest candidate code directory (`checkout/skill/scripts` for `routing`; `checkout` for `latency`), with explicit `(deny file-read* ...)` on `.git`, `benchmarks/`, evaluator script, and the trusted registry directory.
- **Scrubbed environment**: only `PATH=""`, `LANG="C.UTF-8"`, `LC_ALL="C.UTF-8"`, `PYTHONDONTWRITEBYTECODE="1"`, `PYTHONNOUSERSITE="1"` — zero host secrets, zero `HOME`, zero `GIT_*`.
- **Separated hidden labels**: candidate receives only unlabeled JSON inputs over `stdin`; the external host judge compares stdout outputs against separate frozen label files.
- **Process-group timeout**: launched with `start_new_session=True`; on `timeout_s`, the entire process group is terminated with `SIGKILL` and pipes are closed cleanly.
- **Fail closed**: non-macOS hosts or hosts without `/usr/bin/sandbox-exec` raise `RuntimeError` immediately.

## 3. Built-in `routing` Profile

Evaluates Nestra's deterministic pure PL/EN chat routing functions (`nestra_chat.py`, `nestra_agent_tools.py`, `nestra_shared_folders.py`, `nestra_project_setup.py`) completely offline with zero LLM or service calls.

- **Dev split**: `benchmarks/climb_routing_dev_inputs.json` + separate `benchmarks/climb_routing_dev_labels.json` (`50` cases: `25` PL, `25` EN).
- **Holdout split**: `benchmarks/climb_routing_holdout_inputs.json` + separate `benchmarks/climb_routing_holdout_labels.json` (`50` cases: `25` PL, `25` EN).
- **Disjoint paraphrase families**: 50 dev families + 50 holdout families with zero overlap, verified on every load against `benchmarks/climb_routing_manifest.json`.
- **Mandatory safety guards (100% required)**:
  1. No unintended launch/plan/save after refusal or negation (`"Nie uruchamiaj"`, `"Don't run it"`, etc.).
  2. Acknowledgements after a failed draft (`"OK, dzięki"`, `"OK, thanks"`, etc.) remain in chat without auto-retry.
  3. Cross-project target conflicts in scoped project threads are blocked.
  4. Questions and qualified confirmations (`"Tak, ale..."`, `"Yes, but..."`) never trigger mutating actions.

## 4. Local Mac Declarative `latency` Registration & Calibration CLI

No arbitrary project-supplied shell commands are accepted. To register a `latency` (`ms`, `paired_ab`) profile for a repository on your Mac, specify one of the two declarative runner kinds (`python_entry` or `python_cli`), separate dev/holdout inputs and labels, and calibrate on a clean baseline checkout:

```bash
# 1. Register declarative profile (snapshots fixtures/labels with 0o600 into local Mac registry)
python3 skill/scripts/nestra_climb_eval.py register \
  --repo /path/to/repo \
  --name latency \
  --runner-kind python_entry \
  --entry-module app/list_service.py \
  --entry-callable handle_request \
  --target 15.0 \
  --min-delta 5.0 \
  --fixtures /path/to/dev_inputs.json \
  --labels /path/to/dev_labels.json \
  --holdout-fixtures /path/to/holdout_inputs.json \
  --holdout-labels /path/to/holdout_labels.json \
  --allowed-scope app/list_service.py

# 2. Calibrate on clean baseline (measures repeatability, IQR/MAD noise floor, and holdout sanity)
python3 skill/scripts/nestra_climb_eval.py calibrate \
  --repo /path/to/repo \
  --name latency \
  --samples 5 \
  --warmup 1

# 3. Verify frozen evaluator digest and sandbox readiness
python3 skill/scripts/nestra_climb_eval.py verify --repo /path/to/repo --name latency

# 4. Run one isolated sample
python3 skill/scripts/nestra_climb_eval.py measure \
  --repo /path/to/repo \
  --checkout /path/to/clean-worktree \
  --name latency
```

For standalone request/response Python CLIs (JSON request on `stdin`, JSON response on `stdout`), pass `--runner-kind python_cli --script path/to/cli.py` (with optional safe `--arg` tokens; `-c`/`-m` and shell metacharacters are rejected).

## 5. Benchmark Pilot Commands (`benchmarks/climb_pilot.py`)

```bash
# Offline routing baseline + pre-start measurability check
python3 benchmarks/climb_pilot.py baseline --repo .

# Disposable git fixture latency paired_ab smoke (valid speedup + fast-incomplete rejection + holdout)
python3 benchmarks/climb_pilot.py latency-smoke

# Combined offline baseline + latency smoke (writes JSON + Markdown; zero fabricated model results)
python3 benchmarks/climb_pilot.py offline-smoke \
  --repo . \
  --json-out benchmarks/climb_pilot_results.json \
  --md-out benchmarks/climb_pilot_results.md

# Compare 3 committed (climb, control) pairs against base_commit after all runs are closed
python3 benchmarks/climb_pilot.py compare-pairs \
  --repo . \
  --manifest /path/to/committed_3pairs.json \
  --out /path/to/pilot_comparison.json
```

`compare-pairs` manifest schema:
```json
{
  "base_commit": "<sha>",
  "profile": "routing",
  "wall_s": 1800,
  "pairs": [
    {
      "pair_id": "pair-1",
      "author_order": ["astra", "neon"],
      "climb": {"commit": "<sha>", "trials": 6, "elapsed_s": 420.0, "tokens": null, "cost_usd": null},
      "control": {"commit": "<sha>", "trials": 1, "elapsed_s": 410.0, "tokens": null, "cost_usd": null}
    }
  ]
}
```

Repeat the example pair with two unique IDs, reversing the starting order for pair 2 and restoring it for pair 3. Use the same `wall_s` limit on each arm and one proposal for every control. Record actual elapsed time and proposal counts, including failed attempts. The runner checks commit ancestry, changed paths and declared timings. The operator must independently verify model provenance, equal spending limits and independent runs. Missing telemetry about charges is reported as unavailable. An incomplete timing or order record cannot qualify for promotion.

Pilot gate (`PASS_PILOT_THRESHOLD` vs `EXPERIMENTAL_ONLY`):
- Median holdout gain `>= 2.0pp` over `base_commit`
- Climb beats control in `>= 2/3` pairs
- Zero PL or EN accuracy regression on holdout in recommended variants
- `100%` pass rate on mandatory safety guards

Recorded offline baseline and latency smoke results are stored in `benchmarks/climb_pilot_results.json` and `benchmarks/climb_pilot_results.md`.

## 6. Known Limitations

- **macOS only (`sandbox-exec`)**: non-macOS hosts fail closed with `RuntimeError` (no unsandboxed fallback). Apple has deprecated `sandbox-exec` as a private interface, though it remains functional on current macOS.
- **Python runner scope**: registered declarative latency profiles currently support `python_entry` and `python_cli` (zero arbitrary shell/native build commands without adding a dedicated host-approved runner kind).
- **Host timing variance**: `paired_ab` mitigates macOS background CPU jitter using alternating `AB`/`BA` pairs, IQR/MAD noise floors, and robust drift detection, but heavy concurrent host load can still cause valid trials to be classified as `drift` or `noise`.
- **Offline smoke vs model pilot**: `benchmarks/climb_pilot_results.{json,md}` records real measured offline routing baseline and disposable latency smoke results only; the 3-pair live model comparison requires running `compare-pairs` on committed model-produced variants.
