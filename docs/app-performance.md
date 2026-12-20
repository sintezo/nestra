# Nestra v0.27 App Performance Hill Climbing & Physical Metrics Comparator

This document describes the v0.27 app performance evaluator profiles in `skill/scripts/nestra_climb_eval.py` and the offline paired physical metrics comparator CLI in `skill/scripts/nestra_app_perf.py`, implementing the measurement and acceptance rules from `docs/vision/hill-climbing-027-028.md`.

## 1. Pluggable App Performance Profiles (`nestra_climb_eval.py`)

Nestra v0.27 extends the trusted macOS Seatbelt (`sandbox-exec`) evaluator contract (`ev.profile`, `ev.measure`) with four calibrated Python app performance profiles:

| Profile | Metric | Unit | Direction | Sampling | Scope |
| --- | --- | --- | --- | --- | --- |
| `app_start` | `p95` | `ms` | `min` | `paired_ab` | Locally registered & calibrated per repo |
| `app_chat` | `p95` | `ms` | `min` | `paired_ab` | Built-in on Nestra; locally registered & calibrated in other repos |
| `app_chart` | `p95` | `ms` | `min` | `paired_ab` | Locally registered & calibrated per repo |
| `app_latency` | `p95` | `ms` | `min` | `paired_ab` | Locally registered & calibrated per repo |

Legacy `latency` (`kind="latency"`, `metric="latency"`, default `aggregation="total_ms"`) remains completely unchanged for backward compatibility.

### Default Profile Resolution on Nestra
- `ev.profile(nestra_repo)` (when `name is None` and no custom locally calibrated profiles exist) still resolves to built-in **`routing`** so existing default Nestra workflows are unaffected.
- Built-in `app_chat` is selected explicitly via `ev.profile(nestra_repo, "app_chat")`.
- If a user registers and calibrates any additional profile on a Nestra repo (or registers more than one calibrated profile on another repo), omitting `name` raises `ValueError("calibration_required")` to prevent ambiguity.

### Additive `app_performance` Contract Object

Every measured `ev.measure(...)` result for built-in `app_chat` and registered `kind="app_perf"` profiles includes an `app_performance` object matching the v0.27 snapshot/trial contract:

```json
{
  "scenario": "app_chat",
  "p50_ms": 16.127,
  "p95_ms": 47.708,
  "samples": 20,
  "phases_ms": {
    "decode": 0.898,
    "host": 12.279,
    "encode": 0.079
  },
  "memory_mb": 79.8,
  "hitches_ms_per_min": null,
  "energy": null,
  "source": "host_sandbox",
  "verified": false
}
```

Field semantics:
- `scenario` (`str`): Scenario identifier (`app_start`, `app_chat`, `app_chart`, `app_latency`, or registered scenario).
- `p50_ms` / `p95_ms` (`float`): Host-measured R-7 linear-interpolated 50th and 95th percentile latency across all request cases in the sample. `verdict["score"] == app_performance["p95_ms"]`.
- `samples` (`int`): Number of timed request operations in the sample.
- `phases_ms` (`dict[str, float]`): Median genuine phase timings in ms (`decode`, `host`, `encode` for built-in `app_chat`; `host`, `decode` for registered `app_*` profiles). Unmeasured phases (such as iOS `render` or `network`) are omitted rather than fabricated.
- `memory_mb` (`float | null`): Genuine peak subprocess resident set size (MiB) captured externally via `os.wait4` `rusage.ru_maxrss`.
- `hitches_ms_per_min` / `energy` (`float | null`): Always `null` in the headless Mac host sandbox; populated only from physical device measurements in `nestra_app_perf.py`.
- `source` (`str`): `"host_sandbox"` for Seatbelt sandbox runs (never conflated with `"physical_device"`).
- `verified` (`bool`): `True` only for verified physical evidence. A Mac sandbox holdout may verify a host objective and still leaves this flag false.

## 2. Built-in Nestra `app_chat` Profile

Measures a real Nestra Mac host chat hot path in `skill/scripts/nestra_chat.py` (`ChatAndDraftStore._thread_summary` + `_conversation` + JSON thread decode/encode) across 20 dev cases and 20 disjoint holdout cases (10 Polish, 10 English per split):
- **Long chat windowing (`chat_window`)**: 2,000 to 10,000 messages per thread (matching the 10,000-message chat scenario in the v0.27 vision).
- **Full owner-requirement preservation (`plan_context`)**: 240 to 540 messages per thread with attached contexts, legacy referring prefixes, and embedded test secret tokens.
- **Approved editable scope**: `["skill/scripts/nestra_chat.py"]` only.
- **Frozen separate fixtures & hidden labels**: `benchmarks/app_perf_chat_{manifest,dev_inputs,dev_labels,holdout_inputs,holdout_labels}.json`. Seatbelt explicitly denies candidate read access to `.git`, `benchmarks/`, `nestra_climb_eval.py`, `nestra_app_perf.py`, and the local registry.
- **Mandatory correctness guards (100%)**:
  - Thread summary metadata matches frozen expectations and strips `messages` and internal pending keys.
  - Chronological turn ordering, valid `[user, assistant]` pairing, attached context preservation, and minimum preserved owner turns stay intact.
  - Secret tokens are scrubbed (`[REDACTED:SECRET]` present; zero raw secret leaks) and `<`/`>` delimiters remain escaped.
  - Character budget (`max_chars`) is strictly respected; empty/skeleton shortcuts fail with `passed=False` while retaining their measured `score`.

### Recorded Real Local Host Baseline (`app_chat`)

Measured locally on this Mac inside `/usr/bin/sandbox-exec` (1 warmup + 5 runs × 20 cases per split on unmodified `skill/scripts/nestra_chat.py`, `source="host_sandbox"`):

| Split | Runs × Cases | Median `p50_ms` | Median `p95_ms` (min–max) | Median `phases_ms` (`decode` / `host` / `encode`) | Peak `memory_mb` | `hitches` / `energy` |
| --- | --- | --- | --- | --- | --- | --- |
| Dev | 5 × 20 | `20.769 ms` | `64.835 ms` (`55.932–86.632 ms`) | `1.069` / `16.399` / `0.111 ms` | `81.48 MB` | `null` / `null` |
| Holdout | 5 × 20 | `16.127 ms` | `47.708 ms` (`47.419–53.267 ms`) | `0.898` / `12.279` / `0.079 ms` | `79.80 MB` | `null` / `null` |

> Note: This is a **Mac host sandbox baseline** (`source="host_sandbox"`), not an iPhone physical-device measurement. Physical iOS latency, scroll hitches, and battery/energy require real device observations evaluated with `nestra_app_perf.py`.

## 3. Registering App Performance Profiles in Other Projects

Use `skill/scripts/nestra_climb_eval.py` on your Mac to register and calibrate any of `app_start`, `app_chat`, `app_chart`, or `app_latency` for another Python repository (supports declarative `python_entry` or `python_cli` runners — zero arbitrary shell commands):

```bash
# 1. Register an app_perf profile (`--kind app_perf` is automatic for app_start/app_chat/app_chart/app_latency)
python3 skill/scripts/nestra_climb_eval.py register \
  --repo /path/to/your-project \
  --name app_start \
  --kind app_perf \
  --runner-kind python_entry \
  --entry-module app/startup.py \
  --entry-callable handle_request \
  --target 120.0 \
  --min-delta 10.0 \
  --fixtures /path/to/dev_inputs.json \
  --labels /path/to/dev_labels.json \
  --holdout-fixtures /path/to/holdout_inputs.json \
  --holdout-labels /path/to/holdout_labels.json \
  --allowed-scope app/startup.py

# 2. Calibrate on clean baseline (measures repeatability & IQR/MAD noise floor)
python3 skill/scripts/nestra_climb_eval.py calibrate \
  --repo /path/to/your-project \
  --name app_start \
  --samples 5 \
  --warmup 1

# 3. Verify and run one isolated measurement
python3 skill/scripts/nestra_climb_eval.py verify --repo /path/to/your-project --name app_start
python3 skill/scripts/nestra_climb_eval.py measure --repo /path/to/your-project --checkout /path/to/worktree --name app_start
```

## 4. Offline Physical App Metrics Comparator (`nestra_app_perf.py`)

`skill/scripts/nestra_app_perf.py` compares paired physical-device baseline vs candidate observations completely offline against the v0.27 statistical and guard rules.

### Supported Input Formats

1. **JSONL — one paired record per line**:
```json
{"pair_id": 1, "scenario": "app_chat", "order": "AB", "source": "physical_device", "device": "iPhone 15 Pro", "os_version": "iOS 19.2", "build_config": "Release", "network_profile": "LAN", "dataset_id": "chat-10k-v1", "dataset_split": "holdout", "baseline": {"duration_ms": 512.4, "phases_ms": {"network": 18.2, "host": 190.5, "decode": 148.1, "render": 155.6}, "memory_mb": 238.0, "hitches_ms_per_min": 48.0, "energy": 14.2, "functional_ok": true, "timed_out": false, "skeleton_only": false, "error": null}, "candidate": {"duration_ms": 208.1, "phases_ms": {"network": 18.0, "host": 62.1, "decode": 64.0, "render": 64.0}, "memory_mb": 149.5, "hitches_ms_per_min": 14.2, "energy": 13.7, "functional_ok": true, "timed_out": false, "skeleton_only": false, "error": null}}
```
2. **JSONL — one individual variant observation per line** (`"variant": "baseline"` or `"variant": "candidate"`, paired by `(scenario, pair_id)`):
```json
{"pair_id": 1, "scenario": "app_chat", "variant": "baseline", "order": "AB", "source": "physical_device", "build_config": "Release", "duration_ms": 512.4, "memory_mb": 238.0, "hitches_ms_per_min": 48.0, "energy": 14.2, "functional_ok": true}
{"pair_id": 1, "scenario": "app_chat", "variant": "candidate", "order": "AB", "source": "physical_device", "build_config": "Release", "duration_ms": 208.1, "memory_mb": 149.5, "hitches_ms_per_min": 14.2, "energy": 13.7, "functional_ok": true}
```
3. **Single JSON file**: either `{"metadata": {...}, "pairs": [...]}` / `{"metadata": {...}, "observations": [...]}` or a top-level JSON array `[...]` of pairs or observations.

Optional fields per observation:
- `duration_ms` (aliases: `latency_ms`, `ms`): end-to-end duration in ms to fully rendered, interactive screen.
- `phases_ms`: object mapping measured phase names (e.g., `network`, `host`, `decode`, `render`) to ms.
- `memory_mb`: peak memory in MB.
- `hitches_ms_per_min`: frame budget overrun ms per minute of scrolling.
- `energy`: device energy reading (consistent unit across paired baseline/candidate).
- `other_latencies_ms`: optional dict of secondary latency checks (`{metric: ms}`) guarded against `> +5%` p95 regression.
- `functional_ok` (alias `ok`): explicit boolean; `timed_out: true`, `skeleton_only: true`, or non-empty `error` automatically record a functional failure and stay in the report.

### How to Run

```bash
# Validate input schema, pair counts, provenance, and missing fields
python3 skill/scripts/nestra_app_perf.py validate --input observations.jsonl

# Compare paired observations against v0.27 gates and write JSON + Markdown reports
nestra app-perf compare \
  --input observations.jsonl \
  --min-pairs 100 \
  --max-regression-pct 5.0 \
  --json-out report.json \
  --md-out report.md \
  --fail-on-reject

# Enforce both A/B acceptance and v0.27 release targets (-50% p95, absolute cap, -60% hitches, -30% memory)
nestra app-perf compare \
  --input observations.jsonl \
  --require-all-guards \
  --require-release-targets \
  --fail-on-reject
```

Exit codes:
- `0`: Valid report produced (and accepted when `--fail-on-reject` is set).
- `2`: Rejected or incomplete evidence when `--fail-on-reject` is set.
- `1`: Parse, schema, or I/O error.

### Acceptance Gates & Guard Rules

- **Physical evidence required**: Observations from `"simulator"`, `"host_sandbox"`, `"synthetic"`, missing source, or non-`Release` builds yield `INCOMPLETE_EVIDENCE` (`verified=false`).
- **Sample count & dataset split**: Requires `>= 100` valid pairs per scenario (configurable via `--min-pairs`) and rejects `"dev"`/`"train"` dataset splits.
- **Interleaved order**: Audits `AB`/`BA` balance; single-order runs are flagged as `unbalanced`.
- **95% Bootstrap CI**: Deterministic paired bootstrap resampling (`2000` iterations, fixed seed) over `(p95(baseline*) - p95(candidate*))`; the lower bound must strictly exceed `0.0 ms`.
- **Guard limits (`<= +5%` default)**: Peak memory, median energy, median hitches, and secondary latency p95s must not degrade by more than `5%`. Missing metrics are labeled `"missing"` (distinct from `"regression"` and `"pass"`).
- **Zero functional loss**: Any timeout, error, skeleton-only completion, or `functional_ok=false` triggers `REJECT_GUARD` and stays visible in `guards.functional` and `failures_sample`.
- **Release targets (v0.27 vision)**: Evaluated per scenario separately: `>= 50%` p95 reduction, absolute p95 cap (`app_start <= 1200 ms`, `app_chat <= 250 ms`, `app_chart <= 350 ms`, or `--target-ms`), `>= 30%` peak memory reduction, and `>= 60%` hitches reduction on scrolling scenarios (`app_chat`, `app_chart`).

## 5. Limitations

- **macOS Seatbelt only**: `nestra_climb_eval.py` requires macOS `/usr/bin/sandbox-exec` and fails closed with `RuntimeError` on unsupported platforms.
- **Headless sandbox vs physical device**: The Mac host sandbox measures genuine Python host CPU/decode/encode p50/p95 and subprocess peak RSS (`memory_mb`), but cannot measure iPhone GPU rendering, CoreAnimation scroll hitches, LTE network jitter, or battery/energy (`hitches_ms_per_min` and `energy` stay `null`). Physical-device release acceptance requires collecting real device measurements and evaluating them through `nestra_app_perf.py`.
- **Host load jitter**: Heavy concurrent CPU load on the Mac can inflate single-run host latencies and trigger `drift` or `noise` classification in `paired_ab`; run calibration and comparisons on an idle host.
- **Declarative Python runner scope**: Registered `app_*` profiles execute Python callables (`python_entry`) or Python CLIs (`python_cli`) inside the Seatbelt sandbox; native iOS/Swift execution is intentionally out of scope for the sandboxed evaluator and handled via offline physical observation ingestion.


## Recorded Mac experiment

The [A/B record](../benchmarks/app_chat_comparison.json) compares the chat module from the 0.26 release candidate with the optimized module under the same 0.27 evaluator. Five alternating pairs per split followed a warmup. Each pass processed 20 PL/EN conversations. The median of the five p95 measurements fell from 48.272 to 7.164 ms on development inputs and from 49.046 to 7.361 ms on the separate evaluation inputs. All five pairs improved on each split and passed the output checks. The change sanitizes a message once per call and avoids repeatedly encoding the full history when dropping an older turn.

These numbers cover local decoding, context construction and encoding. They exclude model inference, network transfer and iPhone rendering. The physical-device targets for cold launch, long conversations, charts, memory and hitches remain unverified. The test suite also has a deliberately delayed control to check the comparison logic. That control contributed no data to this experiment.
