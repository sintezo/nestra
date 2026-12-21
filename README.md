# Nestra

**Nestra** brings two coding agents into one conversation. Start on [macOS](apps/NestraDesktop/README.md) or [iPhone](apps/NestraMobile/README.md). The Mac hosts the work and calls the providers directly. Astra writes and repairs code, Neon reviews it, and both can negotiate a plan. The [skill](skill/SKILL.md) also works inside T3 Code, Codex and Antigravity.

## Nestra Studio 0.51.0

Open **This Mac → General → Mac Session** to work in a folder, a running application or both. Ask Agent to locate a function, edit it and then run its Python tests in a separate message. Review each command or app action in the conversation. [See how the session works](docs/conversation.md#mac-session-in-051), including what leaves your Mac and which changes you can undo.

## Nestra Studio 0.50.0

Start in **Auto**. Everyday chat uses Astra Low. For demanding writing and code questions, Nestra can switch to **Agent** in the same conversation. You can also select Agent yourself.

In a general conversation on **This Mac**, [choose a folder and work on text files](docs/conversation.md#work-with-files-on-this-mac) without registering a Git project. Read access is the default. Editing is a separate choice for each request.

This release includes the 0.49 [device confirmation profiles](docs/conversation.md#confirmation-profiles). Standard keeps routine actions quick. You still decide when a task can start.

## Nestra Studio 0.48.0

A managed Mac can [update the agents behind the conversation](docs/background-updates.md) while work continues. The next independent task can use new prompts and provider bridges. A paused review resumes with its original version. Native task cards refresh their numbers in place and pick up a new layout when you open them again.

In the direct Mac edition, open **Nestra → Software Updates** to enable background downloads and, separately, **Restart when hidden or minimized**. The Mac host and the Apple-distributed apps each have their own update settings.

## Nestra Studio 0.47.0

[Background updates](docs/background-updates.md) let each Mac download signed host releases while you work and switch between tasks. On a managed 0.47 installation, use `nestra update enable` once per Mac. Apple clients reconnect without resending messages or approvals. The direct Mac distribution has a separate Sparkle update channel.

## Nestra Studio 0.46.0

The [Mac workspace](apps/NestraDesktop/README.md) and [iPhone and iPad app](apps/NestraMobile/README.md) share a violet theme, project shortcuts and syntax-highlighted code. In a project conversation, choose **Plan**, **Compare** or **Review** before sending, or leave **Auto** on. Press **Command-K** on Mac or tap the sidebar icon on iPhone to search conversations and tasks on the selected Mac.

Keep working while Nestra compares approaches. Both models plan on the same saved Git revision. The host checks new commits before approval, identifies affected steps and saves unfinished review work. [How revision checks and resuming work](docs/conversation.md#planning-while-the-project-changes-in-046)

## Project conversations in 0.44.0 (build 48)

Tap the chat title to search projects by name and Mac. Tasks puts decisions and ongoing work first. [Product roadmap (Polish)](docs/vision/nestra-042.md)

iPhone saves drafts in protected, backup-excluded app storage. Reopen the conversation to recover text, a plan brief and any unresolved submission ID. Drafts are local to the pairing, access grant, project registration and conversation. Changing devices does not transfer unsent text. Previously submitted work is still on the project Mac. Restore never sends a turn or approves a plan.

Open a completed task in the conversation to inspect its evidence and recorded file changes. Code access follows the host grant. Viewing a result never publishes it.

Build and open the standalone Mac app from this checkout with Swift 6 and the macOS SDK.

```sh
apps/NestraDesktop/Scripts/build-app.sh
open apps/NestraDesktop/dist/Nestra.app
```

Choose **Manage hosts** to start a local host or pair another Mac. A host running 0.37 needs an update to offer conversation-based ARCHITECT decisions. The packaged host starts on loopback. A paired iPhone needs the [private gateway](apps/NestraMobile/README.md) on the executing Mac.

- **0.38** brings together the [conversation, approval cards and work inspector](docs/conversation.md).
- **0.39** checks [task readiness](docs/readiness.md) on the executing host and groups prerequisites.
- **0.40** offers an [optional Git library](docs/tool-library.md) with separate synchronization and activation.
- **0.41** measures [tool changes on a second project](docs/improvements.md) and supports owner-authorized rollback.

## Project planning in 0.37.0 (40)

[ARCHITECT](docs/architect.md) takes a project vision through a complete task breakdown, dependency analysis, architecture experiments and independent review before implementation. Try `python3 skill/scripts/nestra_ui.py architect analyze --blueprint examples/architect.json --task library --outline` from the checkout to see how a change affects other tasks. This example runs offline.

The [0.38–0.41 roadmap (Polish)](docs/vision/nestra-038-041.md) describes the cross-device acceptance scenarios.

## Strategic exploration and command preservation in 0.36.0 (39)

Astra writes code and repairs by default. Neon reviews the resulting change. Both agents propose methods independently. [Strategic routing repairs](docs/hill-climbing.md#keeping-a-promising-experiment) keep the rejected source isolated and count how many original development fixes survive each correction.

[Compare approaches before editing](docs/hill-climbing.md#strategic-exploration-in-036) with `nestra climb-plan --strategic` or ask “Optimize routing to 98% in strategic mode”. Two independent planning calls share the mission budget. The host compares potential gains and costs, measures how often attempts change the same decisions and switches to an untried method.

[Check a past routing change](docs/hill-climbing.md#command-preservation-in-036) with `nestra climb-replay --state-dir "$STATE" --trial 1 --current-suite`. The Mac can now show when a command like “Show projekty” stopped listing projects, started a different action, or when ordinary text triggered a command. New plans use 182 public examples. Earlier approvals keep their signed checks.

## Focused optimization in 0.35.0 (38)

[Inspect a proposal and its repair](docs/hill-climbing.md#focused-routing-trials-in-035). In 0.35 routing plans, Astra and Neon start with the same focused source selection, see the approved guards and can correct rejected edits without rewriting the proposal. The Mac tests the rebuilt change against 37 public requests and asks the other model for a fresh review. Old missions retain their original checks.

## T3 activity in 0.34

[Share a progress report](docs/pipeline.md#sharing-a-progress-report) to show a goal, current work, last result and next step on one iPhone card. The default observer shares metadata only.

## Review and repair in 0.33.0 (36)

[Follow a rejected proposal through repair](docs/hill-climbing.md#reproducing-a-veto-and-repairing-it-in-033). On new built-in routing missions the Mac checks both authors against public PL/EN requests. A reproducible objection can use the next approved trial for a replacement by the same author. Inspect the original example and fresh verdict on iPhone or in Mission Control. Run `nestra climb-replay --state-dir "$STATE" --trial 1` on the Mac to reproduce the differences locally.

## Final review in 0.32.0 (35)

Open a hill-climb mission on iPhone to see who authored the accepted changes and who reviewed the final revision. The host checks the built-in Codex and Antigravity routes, distinct temporary workspaces and the full chain of accepted edits. A co-author reviewing a cumulative diff, custom workers, or missing evidence cannot establish separation. A veto blocks handoff even if it has no reason code. See the [review evidence contract](docs/hill-climbing.md#final-review-evidence).

## Queues and evidence in 0.31.0 (34)

[Queue approved missions on the Mac](docs/queue.md) with dependencies and a shared deadline. Open Work on iPhone to check progress and see which missions need evidence. Use the offline export on a physical iPhone running a Release build to collect observations. Simulation data cannot certify a release. A policy change still requires measured reliability, paired evaluation and an explicit owner decision.

## Verified delivery in 0.30.0 (33)

[Review one mission on Mac](docs/pipeline.md#composed-missions-in-030) to combine a build with optional optimization and final checks. The default result is a local branch. Authorize GitHub and internal TestFlight steps individually on the Mac. The phone shows progress, pending steps and delivery evidence. Internal distribution requires a trusted builder and confirmation from Apple.

## Mission outcomes in 0.29.0 (32)

Open **Work** on iPhone or select a run in Mission Control to see the goal, acceptance checks, next step, time and token coverage. A verified outcome requires intact Git evidence. Missing usage stays unknown. [Link a T3 observation](docs/pipeline.md) from the Mac to see its current activity without copying messages or granting control. If the source disconnects, Nestra keeps the last observation and marks it stale.

## Agent quality and token use in 0.28.0 (31)

Ask **Optymalizuj routing czatu do 98% przez 30 minut, zwięzły kontekst** in a selected project. Change the draft with **Pełny kontekst** or **Balanced context** before approval. The mission chart shows trial scores, token counts, and coverage by role. Missing measurements stay separate. See the [policy comparison guide](docs/efficiency.md) to compare matched tasks and inspect the evidence required for a savings claim.

## App performance in v0.27.0

Ask **Przyspiesz otwieranie czatu do 25 ms przez 30 minut** in a selected Nestra project. Check the scenario, target, scope and budget before approval. Inspect the p50 and p95 measurements, phase times and source in the mission chart. The built-in chat profile measures the Mac's conversation processing. Startup and chart profiles require calibration on your project. [Measurement guide](docs/app-performance.md).

## Experimental AI hill climbing in v0.26.0

Set a measurable goal from a selected project in chat. Review a bounded plan, follow individual trials and agent contributions on iPhone or in Mission Control, then inspect the verified branch. See the [owner guide and CLI example](docs/hill-climbing.md).

## What 7 Blind Benchmarks Actually Proved (Honest Empirical Baseline)

Most multi-agent repos claim two models beat one everywhere. We built [**Nestra Arena**](benchmarks/README.md) and ran **7 real blind evaluations** across `v0.2.0` (`7543d62`, lanes `neon/astra/challenge/blind`) through `main` (`e2c39ca..70b4402`, adding experimental `diverge/craft`) to test where dual-model collaboration genuinely pays off — and where it doesn't:

| # | Blind Evaluation | Repo Revision | Dual-Model ROI | Empirical Finding | Default Route |
| :---: | :--- | :---: | :---: | :--- | :--- |
| 1–3 | **3× SVG Logos** (`01-svg-logo`, `04-creative-brand`, `05-rhpi-brand`) | `v0.2.0..e2c39ca` | **Statistical Noise** | Dual-model (`CHALLENGE`, `DIVERGE`, `CRAFT`) took **2–3× longer** with negligible perceptual gain over `Astra High SOLO`. | **`SOLO`** |
| 4 | **Interactive UI + Pricing Math** (`02-html-microapp`) | `v0.2.0` | **Split: Noise on CSS / High ROI on Math** | Surface CSS stayed visual noise (`SOLO` won aesthetics & speed), **but** `CHALLENGE` exposed broken unit economics (`$56k/mo` GPU recommended for an 8 RPS MVP) and self-contradictory copy (`"0 ms faster · $351/mo above API"`). | **`SOLO`** for CSS / **`CHALLENGE`** for logic |
| 5–6 | **2× 3D SVG Characters** (`06-svg-character-3d`) | `cdc4292..70b4402` | **Statistical Noise** | Even with dedicated 3D harness profiles, dual-model creative iteration did not beat `Astra High SOLO` blindly. | **`SOLO`** *(keep `docs/RHPI.md` & `benchmarks/` as verification toolkit)* |
| 7 | **Strategic Roadmap** (`v0.3–v0.6` blind strategy run) | `70b4402` | **Role Complementarity + Capture Risk** | **Gemini 4 Neon High** won the blind roadmap vote (`132s`); across the 7 blind runs **GPT-6.3 Astra High** won `4/7` overall. Supervisor-driven `BLIND` suffered from **Synthesizer Capture (Last-Writer Bias)** (~70–80% pull toward whichever model held the final pen). | **`NEGOTIATE`** (symmetric P2P, mutual `SIGN_OFF`) |

> **Dedicated Adversarial Code Baseline (`03-code-trap`, `v0.2.0`):** Separate from the 7 blind human-voted runs above, hidden-test code benchmarks (`6/7` hidden tests solved by Astra High; blind `CHALLENGE` critique by Neon High) caught three non-obvious production bugs inside already-strong code: BigInt DoS (`"1." + "0"*500_000 + "1"` bypassing `Decimal.adjusted()`), swallowed `WebhookError` subclasses (`except ValueError:`), and trailing-whitespace idempotency double-credit (`"evt_1"` vs `"evt_1 "`).
>
> **v0.4–v0.7 Architecture (Empirically Calibrated):** **v0.2** hardened the **Adversarial Engineering Core** (`CHALLENGE` with `--lens`, `--verify-worktree`, hard `NESTRA_DEPTH` guards, and Calibration v2). **v0.3** introduced symmetric peer-to-peer **`NEGOTIATE`** (zero supervisor, explicit `ADOPT`/`DEFEND`/`VETO` concessions, mutual `SIGN_OFF: APPROVE|VETO`, hard stop-rule after Round 2 — blindly voted winner over both `SOLO` baselines on the v0.3–v0.6 roadmap). **v0.4 — Question Discipline & Targeted Intent Fidelity** added the proven low-friction question rule globally (`5` vs `19` questions across 13 blind runs) plus an **opt-in** 4-field `intent.json` contract (`intent_fidelity.py`). **v0.5 — Working Delivery** adds bounded, rollback-safe runtime verification (`verify_delivery.py`, shared `30s` OS-enforced budget, honest `PASS | FAIL | UNVERIFIED` verdicts) — passing all 5 pre-committed gates in a 12-task paired blind pilot (`6/12 → 0/12` timeouts, `-27%` median build time, `0` false `PASS`, `1:1` blind visual parity). **v0.5.1** added the explicit Failure-to-Brainstorm offer on stalled gates, **v0.5.2 — Living Eyes** extended `verify_delivery.py eyes` to verify the exact URL handed to the owner in headless Chromium, **v0.6 — Autopilot** added deterministic, crash-safe multi-milestone orchestration (`nestra_run.py`) after a single owner `approve`, and **v0.7 — Mission Control** adds a standalone loopback-only local Web UI & terminal `watch` cockpit (`nestra ui` / `nestra watch`) decoupling Nestra from any single IDE/chat host while staying 100% compatible with T3 Code.

---

## Core Design Guarantees (v0.2)

1. **`SOLO` by default** — routine tasks, local edits, and pure surface UI styling stay single-model with zero overhead.
2. **Hard recursion guard in code (`NESTRA_DEPTH`)** — not just a prompt request; both CLI bridges enforce `NESTRA_DEPTH < NESTRA_MAX_DEPTH` and exit `78` on nested attempts.
3. **Disposable `--verify-worktree` for `CHALLENGE`** — solves the classic conflict between `read-only` sandboxes and *"physically verify counterexamples"*: mirrors `HEAD` + uncommitted edits into a temporary detached Git worktree so the reviewer can run `pytest` / `cargo test` / repro scripts freely, then deletes the worktree cleanly.
4. **Symmetric `stdin` transport and progress watchdog (v0.7.5)** — chat, planning, negotiation, approvals, missions and both CLI bridges measure silence since the last distinct work event (`NESTRA_IDLE_TIMEOUT_S`, default 240 seconds, exit 124). New tool, planning and response events restart the interval. Signed budgets and absolute deadlines stay fixed. If a provider sends no updates, its internal progress is unknown. Logs and repeated tool loops cannot keep a review alive. Quota exhaustion returns `75`. See [watchdog settings](skill/SKILL.md#2d-progress-watchdog-v075).
5. **Honest Calibration v2** — separates `verified_fix` from `unverified_change` and `regression`, supports ~10% random **SOLO shadow audits** (`shadow_audit: true`) to measure router false-negative rate, and computes **95% Wilson confidence intervals** instead of tuning on noisy small samples.

---

## Routing Flow

```mermaid
flowchart TD
    Start["Top-level task"] --> Sub{"Delegated child or NESTRA_DEPTH >= 1?"}
    Sub -- "Yes" --> Solo["SOLO (hard anti-recursion)"]
    Sub -- "No" --> Override{"User override? (solo/challenge/negotiate/blind/split/astra/neon)"}
    Override -- "Yes" --> Honor["Honor exact user choice"]
    Override -- "No" --> Stakes{"High hidden-bug risk in code/logic/security/math?"}
    Stakes -- "Existing artifact/code" --> Challenge["CHALLENGE (--verify-worktree + --lens)"]
    Stakes -- "No" --> Strategy{"High-stakes open strategy, product, or architecture?"}
    Strategy -- "Yes" --> Negotiate["NEGOTIATE (symmetric P2P, mutual SIGN_OFF)"]
    Strategy -- "No" --> Second{"Lightweight 2nd view helps audit?"}
    Second -- "Yes" --> Blind["BLIND (independent first passes)"]
    Second -- "No" --> Divisible{"Cleanly divisible large scope?"}
    Divisible -- "Yes" --> Split["SPLIT (parallel worktrees + integration)"]
    Divisible -- "No" --> Solo
```

---

## Collaboration Modes

| Mode | Best for | How it works |
| :--- | :--- | :--- |
| **`SOLO`** | Clear, routine, local edits, pure visual/UI styling, SVG generation | Single model executes directly (default builder: Astra High). Zero partner overhead. |
| **`CHALLENGE`** | Code, logic, math, security, concurrency, migrations, high-stakes plans | Partner receives **only** requirements + finished artifact (no author commentary), runs in a disposable `--verify-worktree` with an optional `--lens` (`security`, `logic`, `concurrency`, `api`, `perf`), and hunts verified counterexamples. |
| **`NEGOTIATE`** | High-stakes open-ended strategy, product roadmaps, system architecture | **Symmetric peer-to-peer (zero supervisor, max 2 rounds):** Round 0 parallel blind openings → Round 1 parallel `ADOPT` (≥2 partner wins) / `DEFEND` (≤2 evidence-backed non-negotiables) / `VETO` / `COUNTER-OFFER` → Round 2 unified deliverable + parallel mutual `SIGN_OFF: APPROVE\|VETO` gate. If split after Round 2, hard stop-rule escalates only the 1–2 unresolved trade-offs to the human. |
| **`BLIND`** | Lightweight independent second opinion, multi-file audits | Lead writes its full position first while the partner receives **only** the raw fact packet. Differences are confronted with evidence after both finish. |
| **`SPLIT`** | Large scope with cleanly separable modules/files | Lead defines explicit interfaces and file boundaries, delegates a disjoint slice in an isolated Git worktree, integrates both streams, and runs final verification. |

> *Empirical verification toolkit:* `docs/RHPI.md`, `benchmarks/visual_harness.py`, `CRAFT`, and `DIVERGE` remain available on explicit override for benchmarking and measurement, rather than automatic routing on surface visuals.

### One-Word User Overrides

Drop any of these words into your prompt to override automatic routing:
`auto` · `solo` · `challenge` · `negotiate` · `blind` · `split` · `craft` · `diverge` · `astra` · `neon`

### Clean 1-Screen Output

```text
RESULT    What was done or what we recommend
EVIDENCE  How it was verified (tests, counterexamples, sources)
RISK      What remains unknown or constrained
DECISION  Whether a user decision is needed (or "None")
```

---

## Quick Start

### Prerequisites

- **Python 3.10+** (standard library only — zero `pip` installs)
- At least one supported runtime:
  - **T3 Code** configured with both Codex and Antigravity providers, **and/or**
  - **`codex` CLI** (authenticated) + **`agy` CLI** (Antigravity CLI, authenticated)

### Install

```bash
git clone https://github.com/sintezo/nestra.git
cd nestra
./install.sh
```

Installer options:

```bash
./install.sh --dry-run                 # Preview changes without touching disk
./install.sh --target codex            # Install only for Codex (~/.codex)
./install.sh --target antigravity      # Install only for Antigravity (~/.gemini/config)
./install.sh --no-agents-md            # Install skill & scripts only; skip AGENTS.md
./install.sh --uninstall               # Cleanly remove skill files & AGENTS.md block
```

---

## Direct CLI Bridge Usage

### Adversarial Engineering `CHALLENGE` (Neon reviewing in a disposable worktree)

```bash
python3 ~/.codex/skills/nestra/scripts/run_neon.py \
  --workspace "$PWD" \
  --nestra-mode CHALLENGE \
  --lens security \
  --verify-worktree \
  --task "Review git diff HEAD~1 for auth, replay, or DoS defects and verify findings with repro tests."
```

### Adversarial Engineering `CHALLENGE` (Astra reviewing in a disposable worktree)

```bash
python3 ~/.gemini/config/skills/nestra/scripts/run_astra.py \
  --workspace "$PWD" \
  --nestra-mode CHALLENGE \
  --lens concurrency \
  --verify-worktree \
  --task "Audit src/ledger/ for check-then-act race conditions and prove any defect with a test."
```

For multi-line specs or diffs, pass `--task-file /tmp/brief.md` or pipe via stdin (`--task-file -`).

---

## Question Discipline & Targeted Intent Fidelity (`v0.4`)

`v0.4` introduces two empirically calibrated additions via [`skill/SKILL.md`](skill/SKILL.md) and [`skill/scripts/intent_fidelity.py`](skill/scripts/intent_fidelity.py) (zero third-party dependencies):

1. **Always-on Question Discipline (`SOLO` & dual-model):** Decide reversible choices autonomously; ask at most 1 consolidated round **only** on irreversible product forks (`0` questions on clear prompts).
2. **Targeted / Opt-In `intent.json` Contract:** Use the minimal 4-field `intent.json` (`outcome`, `requirements[]`, `non_goals[]`, `assumptions[]`) on **logic, CLI/backend tools, business/admin workflows, multi-session resumes, and `CHALLENGE` reviews** — and skip it in `SOLO` on pure visual, creative UI/UX, and game tasks.

```bash
# Validate minimal 4-field intent.json and render a 1-screen human summary
python3 skill/scripts/intent_fidelity.py validate intent.json
python3 skill/scripts/intent_fidelity.py summary intent.json

# Verify delivery report covers every requirement ID (with evidence) and every non-goal
python3 skill/scripts/intent_fidelity.py check --intent intent.json --report delivery_report.json

# Optional: pass intent.json + original raw prompt into an existing CHALLENGE review
python3 skill/scripts/run_neon.py \
  --workspace "$PWD" --nestra-mode CHALLENGE --verify-worktree \
  --intent-file intent.json --raw-prompt-file prompt.txt \
  --task "Audit implementation against requirements, non-goals, and original user prompt."

# Non-blocking external-baseline drift observation (store-dir MUST live outside executor workspace)
python3 skill/scripts/intent_fidelity.py snapshot --task-id task-01 --workspace "$PWD" --intent intent.json --raw-prompt prompt.txt --store-dir /tmp/nestra-pilot
python3 skill/scripts/intent_fidelity.py observe --task-id task-01 --checkpoint resume --intent intent.json --store-dir /tmp/nestra-pilot
python3 skill/scripts/intent_fidelity.py observe --task-id task-01 --checkpoint final --intent intent.json --store-dir /tmp/nestra-pilot
python3 skill/scripts/intent_fidelity.py pilot-summary --store-dir /tmp/nestra-pilot --expected-tasks 10
```

### Honest 10+3 Blind Product Pilot Results (`v0.3` vs `v0.4`, Same `Astra High SOLO`)

Before merging `v0.4`, we tested mandatory `intent.json` in `SOLO` against `v0.3` across **10 real blind A/B tasks** (including 2 controlled session resumes) plus a **3-task blind re-test** of the lost UX/game/resume cases after adding an anti-flattening rule:

| Metric | `v0.3` (`SOLO`) | `v0.4` (`intent.json` in `SOLO`) | Honest Takeaway |
| :--- | :---: | :---: | :--- |
| **10-task blind A/B preference** | `4/10` | `5/10` *(1 neither)* | Delta **`+1/10`** — **below** our pre-committed `+2/10` bar for mandatory `SOLO` rollout. |
| **3-task re-test (`#4` UX, `#8` admin inbox, `#10` game)** | `2/3` (`#4`, `#10`) | `1/3` (`#8` functional win) | Even with anti-flattening, pre-coding `intent.json` lost `0:2` on mobile UX and `0:2` on games, **but** prevented fake/broken mocks on the admin workflow (`#8`). |
| **Questions asked (all 13 runs)** | `19` *(2 on clear prompts)* | **`5`** *(`0` on clear prompts)* | **~3.8× reduction in nagging** with zero quality loss — kept globally. |
| **Unacceptable / truncated builds** | `1/13` | **`0/13`** | No latency penalty (`-2.5%` total build time on 10-task cohort). |
| **Silent contract erosion (`pilot-summary`)** | — | **`0/13`** *(4 resumes verified)* | Empirically confirmed **`DEFER_HARD_PROTECTION`** — no hashes/ledgers/mutation locks needed. |

**Resulting `v0.4` calibration:** Keep **Question Discipline** always on, keep **`intent.json` + `intent_fidelity.py`** strictly opt-in for logic/business/resume/`CHALLENGE` workflows, and explicitly **skip `intent.json` in `SOLO`** for visual, creative UX, and game tasks.

---

## Working Delivery (`v0.5` — Bounded Runtime Verification & Rollback)

`v0.5` adds [`skill/scripts/verify_delivery.py`](skill/scripts/verify_delivery.py) (zero third-party dependencies) to standardize **complete-first artifact snapshots/rollback, isolated local HTTP/CLI probe execution, a shared `30s` OS-enforced (`killpg`) verifier budget across max 2 attempts, and honest `PASS | FAIL | UNVERIFIED` verdicts** — while keeping the acceptance assertion specific to each task (`action -> observable outcome`):

```bash
# Run a task-specific web probe (auto-snapshots complete artifact on attempt 1, serves on 127.0.0.1:0)
python3 skill/scripts/verify_delivery.py run \
  --target-type web --target ./index.html \
  --acceptance "Open ticket, change status, reload, and verify status persists" \
  --probe-script /tmp/probe.js --session-dir /tmp/nestra-verify-session --json

# Run a CLI smoke/test probe in an isolated temp cwd (shared 30s budget, max 2 attempts)
python3 skill/scripts/verify_delivery.py run \
  --target-type cli --target ./app.py \
  --acceptance "CLI validates sample Markdown links and exits 0" \
  --probe-cmd "python3 -m unittest discover -s /path/to/app -v" \
  --session-dir /tmp/nestra-verify-cli --json

# Roll back immediately if a fix attempt breaks or truncates the artifact
python3 skill/scripts/verify_delivery.py restore --session-dir /tmp/nestra-verify-session
```

### Honest 12-Task Paired Blind Pilot Results (`v0.4` vs `v0.5`, Same `Astra High SOLO`)

Tested across **12 frozen tasks** (`4` reproductions, `4` new interactive web apps, `2` CLI/backend Python modules, `2` visual/creative controls; identical `480s` task cap, identical `Astra High SOLO`) against all 5 pre-committed release gates:

| Pre-Committed Release Gate | `v0.4` (`main`) | `v0.5` (`Working Delivery`) | Verdict |
| :--- | :---: | :---: | :---: |
| **1. Verified functional deliveries (`>= +2` net)** | `5/12` | **`7/12`** *(raw generic script)* / **`12/12`** *(audited Chromium/CLI probes)* | **PASS (`+2` raw)** |
| **2. Timeouts / incomplete artifacts (`0` increase)** | `6/12` (`480s` timeouts) | **`0/12`** | **PASS (`-6`)** |
| **3. False `PASS` declarations (`0` allowed)** | — | **`0/12`** *(all 5 generic-selector misses verified as real Chromium assertions)* | **PASS** |
| **4. Median wall-clock overhead (`<= +25s` and `<= +20%`)** | `476.6s` | **`347.3s`** *(median verifier runtime: **`0.85s`**)* | **PASS (`-129.2s` / `-27.1%`)** |
| **5. Blind visual controls (must not lose both)** | won `1/2` (`p12` game) | **won `1/2`** (`p11` mobile PIN) · `2:2` across 4 blind human-voted pairs | **PASS** |

**Key empirical insight:** Giving the executor one fast, bounded (`~0.85s` median) verification tool with rollback protection not only caught real runtime behavior, it eliminated the unbounded ad-hoc browser loops that caused `v0.4` to time out on `6/12` tasks — cutting median end-to-end build time by **27%**.

---

## Autopilot (`v0.6` — Crash-Safe Multi-Milestone Orchestration)

`v0.6` adds [`skill/scripts/nestra_run.py`](skill/scripts/nestra_run.py) (zero third-party dependencies, Python 3.9+ stdlib) — a deterministic Git-native supervisor for multi-milestone projects after a **single owner `approve`**:

- **External control plane (`--state-dir`, default `~/.nestra/runs/<repo_id>/<run_id>/`):** freezes `approval.json` (`plan_sha256`, `criteria_sha256`, `permissions_sha256`, `limits_sha256`), acquires an exclusive `fcntl.flock`, appends `fsync`-backed `journal.jsonl` (tolerant of torn trailing lines after `SIGKILL`), and stores commit-pinned evidence outside the worktree.
- **Honest isolation boundary:** the default `codex exec` worker runs under `--sandbox workspace-write` confined to the worktree; custom unsandboxed `--worker-argv` commands rely on hash verification and OS permissions rather than filesystem-level confinement.
- **Live events (v0.7.7)** — `--worker-argv` and `--challenge-argv` wrappers should flush `codex exec --json`, `agy --output-format stream-json`, Nestra bridge lines, or `{"nestra_progress":"distinct step"}` to stdout. Tail `<state-dir>/evidence/events_*.jsonl` or use `--event-log PATH` on either bridge. Each record explains whether it reset the rolling idle clock. Text alone triggers `custom_launcher_unstructured_output` and earns no credit.
- **Crash & timeout recovery (`rc=124` / `SIGINT` / `SIGKILL`):** reconciles `Nestra-Run / Nestra-Milestone / Nestra-Attempt` Git trailers, preserves dirty/untracked worktree state (zero `git reset --hard`), **verifies recovered work before spawning another worker**, and makes `resume` on `COMPLETED` a strict no-op (`0` new sessions, `0` new commits).
- **CHALLENGE idle extension** — after an idle timeout, Neon can justify one longer interval (up to 600 seconds by default). Astra must approve it explicitly. The decision calls and retry share the original `wall_s` budget. The journal enforces one extension per milestone attempt across resumes.
- **Cross-milestone regression + fail-closed `CHALLENGE`:** re-runs all previously passed milestone/criteria checks on every milestone (counted inside `wall_s`), and triggers an independent read-only `CHALLENGE` (`run_neon.py`) whenever risk comes from `milestone.risk` or the actual diff (unavailable reviewer → `BLOCKED`).
- **Bounded `REPLAN` & stagnation stop:** allows at most `+3` added technical steps on future milestones while keeping `criteria`, checks, risk classes, `limits`, and `permissions.allowed_scope` strictly immutable without fresh owner `approve`. Two consecutive non-improving failures stop cleanly as `STALLED` with an explicit `NEGOTIATE` offer.
- **Opt-in CLI only:** zero additional Autopilot invocations or LLM calls on the `SOLO` path.

```bash
# 1. Validate & approve an owner-reviewed .nestra/plan.json (one explicit OK)
python3 skill/scripts/nestra_run.py validate --plan .nestra/plan.json
python3 skill/scripts/nestra_run.py approve  --repo "$PWD" --plan .nestra/plan.json --run-id proj-v1 --state-dir ~/.nestra/runs/proj-v1

# 2. Execute unattended across milestones (or resume after SIGINT/crash; no-op once COMPLETED)
python3 skill/scripts/nestra_run.py run    --state-dir ~/.nestra/runs/proj-v1
python3 skill/scripts/nestra_run.py resume --state-dir ~/.nestra/runs/proj-v1

# 3. Strictly read-only status inspection (never mutates journal, approval, or worktree)
python3 skill/scripts/nestra_run.py status --state-dir ~/.nestra/runs/proj-v1 --json
```

---

## Mission Control (`v0.7` — Standalone Local Web UI & Terminal `watch`)

`v0.7` adds [`skill/scripts/nestra_ui.py`](skill/scripts/nestra_ui.py) and the `nestra` CLI wrapper (`~/.local/bin/nestra`, installed by `./install.sh`) so you can run, monitor, pause, and inspect Autopilot projects completely outside T3 Code — while keeping full shared-state compatibility with T3 Code and Codex CLI:

- **Loopback-only Local Web UI (`nestra ui`):** zero-dependency Python stdlib server bound strictly to `127.0.0.1` (`localhost` / `::1`) with per-launch CSRF + Origin/Host checks, symlink & path-traversal refusal, live milestone & `journal.jsonl` timeline, `CHALLENGE` & worker log viewer, inline `Living Eyes` PNG gallery, and detached `Approve / Run / Resume / Stop (SIGINT)` controls.
- **Terminal `watch` TUI (`nestra watch` / `nestra` in TTY):** lightweight 2-second ANSI cockpit (`j/k` move, `Enter` detail, `r` launch/resume detached, `s` graceful `SIGINT`, `q` quit without stopping Autopilot; non-TTY emits a clean snapshot or `--json`).
- **Detached execution:** closing the browser tab or exiting `watch` never kills a running Autopilot process; reopening Mission Control reattaches live to `status --json` and refuses duplicate starts (`409 already_running`).

```bash
nestra ui --port 8787 --open     # Standalone local Web UI (loopback-only)
nestra watch                     # Live ANSI terminal cockpit (q quits without stopping runs)
nestra watch --json              # Visible runs and their state directories
nestra watch --json --include-archived
nestra archive --state-dir <dir>
nestra archive --state-dir <dir> --undo
nestra status --state-dir <dir>  # Direct passthrough to nestra_run.py
```

Archiving hides a stopped run from Command, the inbox and normal discovery. Its worktree,
journal and evidence stay in place. Use `--undo` before restarting it. Running jobs refuse
archival. The HTTP action `POST /api/v1/runs/<key>/actions/archive` requires the host's
exact Origin and either `decide` or `admin`. Use `GET /api/v1/runs?include_archived=1`
to include archived runs in the list.

---

## v0.8 — Overnight Mode

Set the overnight limits **before approval**, then use the usual Autopilot commands. For example, to allow up to four hours and stop by 06:00 UTC, choose a future date and merge these fields into the plan’s `limits` object.

```json
{
  "wall_s": 14400,
  "deadline_utc": "2030-01-15T06:00:00Z",
  "quota_backoff_s": 30,
  "max_quota_retries": 2
}
```

The first time limit reached stops the run with `BUDGET_EXHAUSTED`. The optional UTC deadline also bounds workers, checks, CHALLENGE and Living Eyes. To pause earlier, use **Pause** in Mission Control or send `SIGINT`. Resuming preserves the worktree, deadline and spent budgets.

When a worker exits with code `75`, Autopilot records `WORKER_QUOTA` and waits before retrying if budget remains. The defaults allow two quota retries across the run with a 30-second wait each. Set `max_quota_retries` to `0` to stop immediately. Each retry still needs an available session and milestone attempt. The journal records actual wait time in `QUOTA_BACKOFF` and charges it to `wall_s`. An unavailable CHALLENGE reviewer still blocks the run.

**In the morning**, open `nestra ui` and select the project. The **Morning Digest** shows blockers and the next decision. Expand **Run evidence** for commits, checks, CHALLENGE outcomes and Living Eyes filenames. Completed and stopped runs also save `digest.md`, `digest.html` and `digest.json` in the run’s `evidence/` directory. Mission Control renders escaped JSON values and opens **HTML source** as sandboxed plain text.

Mission Control uses the Python standard library. Living Eyes also needs a local Node.js, Playwright and Chromium installation. If a desktop launch lacks `node` on `PATH`, Mission Control appends the user’s NVM default `bin` directory to its process path when the default names an exact version and the installation passes ownership and permission checks. It never runs shell startup scripts.

---

## v0.8.1 — Private Gateway, Zero-Trust Device Pairing & Federated Nodes

`v0.8.1` adds [`skill/scripts/nestra_auth.py`](skill/scripts/nestra_auth.py) and [`skill/scripts/nestra_gateway.py`](skill/scripts/nestra_gateway.py) so you can safely observe and control Mission Control from a phone or second computer (e.g. over `tailscale serve` or SSH forwarding) while keeping the server bound strictly to loopback:

- **Zero-Trust Device Pairing (`nestra pair`, `nestra devices`):** single-use, short-lived, rate-limited pairing codes redeem atomically into 256-bit per-device bearer tokens stored only as salted HMAC-SHA256 digests (`0o600`, `O_NOFOLLOW`) with strictly orthogonal scopes (`read`, `chat`, `decide`, `admin`). Revocation disconnects live SSE streams immediately.
- **Deny-by-default remote API (`/api/v1` + SSE replay):** public origins never receive loopback CSRF tokens, reject untrusted `X-Forwarded-*` / tailnet headers, block raw host filesystem browsing (`GET /api/browse` and raw `repo` paths — use `nestra projects add --id <slug> --repo <path>`), and forbid bearer tokens in URLs. `/api/v1/runs/<key>/events` streams `journal.jsonl` + `v0.7.7` live runtime events with `Last-Event-ID` replay and snapshot gap resets.
- **Federated Multi-Node UI:** every Nestra host is an equal autonomous node (zero central SPOF); Mission Control aggregates runs from multiple paired peer nodes client-side with explicit CORS allowlists and online/offline indicators.
- **Stale CSRF recovery & clean discovery:** restarting Mission Control refreshes session-bound CSRF tokens gracefully while preserving form fields (requiring deliberate confirmation), and default project discovery excludes `.t3` internal ancestry.

```bash
nestra gateway --port 8787 --origin https://host.tailnet.ts.net
nestra ui --port 8787 --public-origin https://host.tailnet.ts.net
nestra pair --scopes read,decide --label "Phone"
nestra devices list
nestra devices revoke <device_id>
nestra projects add --id my-app --repo ~/Projects/my-app
```

---

## v0.9 — PWA, Project Chat, Decision Inbox & Host-Local Secrets

`v0.9` adds [`skill/scripts/nestra_chat.py`](skill/scripts/nestra_chat.py), [`skill/scripts/nestra_push.py`](skill/scripts/nestra_push.py), and [`skill/scripts/nestra_secrets.py`](skill/scripts/nestra_secrets.py) so you can create, approve, consult, and unblock projects directly from a phone PWA without migrating secrets off the executing host:

- **Installable PWA (`manifest.webmanifest`, static-shell-only `sw.js`):** ready for Safari "Add to Home Screen"; the service worker caches only static shell icons/manifest and never caches `/api/*`, authenticated requests, or CSRF tokens.
- **Two-Way Project Chat (`Consult` + `Plan`):** strictly separated from execution. `Consult` (`chat` scope) is read-only over redacted run state/diffs/digest. `Plan` (`chat` scope) creates immutable versioned drafts bound to `(node_id, project_id, base_commit, plan_sha256, limits, permissions, secrets)`; turning a draft into an active run requires an explicit separate `decide`-scoped approval verifying all bindings and live Git `HEAD`.
- **Decision Inbox (`WAITING_FOR_OWNER`):** workers can pause for owner input (`QUESTION_OPENED`), triggering a strictly **zero-content push notification** (`"Nestra czeka na decyzję"` + opaque `notification_id` only, signed via audited system `openssl` VAPID ES256). The Gateway queues `decide`-scoped answers durably in `evidence/inbox_queue.jsonl` (`question_id`, `expected_state_seq`, `idempotency_key`); **only** `nestra_run.py` under exclusive `flock` validates and commits `QUESTION_ANSWERED` into `journal.jsonl`.
- **Host-Local `SecretProvider` & `RedactionGuard`:** plans store reference names only (`secrets: ["API_KEY"]`); host backends (`keychain`, `secret-tool`, `op`, or `env` prefix for CI) deliver secrets via an inheritable read-only FD (`NESTRA_SECRET_FD`) inside a minimal stripped subprocess environment, scrubbing active secret values and token shapes before logs, live events, digests, or chat.

```bash
nestra secrets check --refs STRIPE_TEST_KEY
printf '%s' "$MY_VAL" | nestra secrets set --ref STRIPE_TEST_KEY
nestra push vapid-key
```

---

## v0.10 — Native SwiftUI Mobile App (`apps/NestraMobile`) & Honest Verification

`v0.10` adds a native SwiftUI iOS / iPadOS app ([`apps/NestraMobile`](apps/NestraMobile/README.md)) powered by the zero-dependency SwiftPM core (`NestraCore`), plus backend and Autopilot verification upgrades:

- **Native SwiftUI App (`apps/NestraMobile`, Swift 6, iOS 17+, zero 3rd-party Swift deps):**
  - **QR & Deep-Link Pairing (`nestra_qr.py`):** pure-stdlib ISO 18004 QR generator (`nestra pair --origin https://...`), native camera scanner, and mandatory confirmation screen displaying origin, `node_id`, TTL, and scopes. Per-node tokens live strictly in iOS Keychain (`kSecAttrAccessibleWhenUnlockedThisDeviceOnly`); cross-origin redirects are blocked.
  - **3-Second Federated Dashboard & Project Detail:** parallel multi-node refresh, protected read-only offline summary cache (`NSFileProtectionComplete`), live authenticated SSE streaming (`Last-Event-ID`), pinch-to-zoom Living Eyes gallery, and colored What Changed diff viewer.
  - **Biometric-Gated Decision Inbox & Chat (`Consult` + `Vision → Plan`):** mandatory Face ID / Touch ID (`deviceOwnerAuthenticationWithBiometrics`) before `decide` / `admin` actions; explicit `Open` → `Queued (202)` → `Committed` states; best-effort zero-content local notifications deduplicated by `(node_id, notification_id)` (APNs arrives in `v0.10.1`).
  - **Repeatable Internal TestFlight Promotion (`scripts/promote-testflight.sh`):** single-command tag promotion from a detached worktree using local Xcode Apple Developer signing (no `.p8` required), `testFlightInternalTestingOnly = true`, `manageAppVersionAndBuildNumber = false`, and mandatory Swift/signature/version/Bundle ID verification before upload ([docs/TESTFLIGHT_RELEASE.md](docs/TESTFLIGHT_RELEASE.md)).
- **Backend `/api/v1` & Honest Autopilot Verification:**
  - `GET /api/v1/health`, enriched `GET /api/v1/projects` (`name`, `head_sha`, `has_plan`, zero host paths), host-side read-only `HostLLMAdapter` with explicit `model_status` (`llm` vs `model_unavailable`).
  - Unconditional ban on empty milestone commits, ban on tautological checks (`git status`, `true`, `echo`), and fail-closed **RED on base commit → GREEN after change** verification for behavioral criteria.

---

## v0.11 — Idea Hive (Pre-Decision Project Memory)

`v0.11` adds [`skill/scripts/nestra_ideas.py`](skill/scripts/nestra_ideas.py), project-level `Consult` (works from day 0 with zero runs), non-blocking runner observation staging, Mission Control Web UI + Mobile `Ideas` tab, and `nestra idea` CLI commands:

- **Project-Owned Memory Outside Git (`~/.nestra/auth/ideas/<project_uid>/ideas.json`):** bound to an immutable `project_uid` in `ProjectRegistry` (never touches repo/worktree or runner locks).
- **Non-Blocking Agent Observations (ON by default, per-project mute toggle):** workers and reviewers optionally write at most **1 observation / milestone** and **3 unique observations / run** (combined across retries, 0 extra LLM calls) to `NESTRA_OBSERVATIONS_OUT_FILE`. Runner validates, redacts (`RedactionGuard`), clamps size, stamps provenance, and stages into `evidence/observations/` without ever affecting verdicts, budgets, or journal sequencing. Gateway / CLI imports idempotently by `event_id` while separately counting recurring normalized observations (`occurrences ≥ 2`).
- **Zero Prompt Injection & Zero Attention Spam:** Idea Hive notes NEVER auto-inject into worker/reviewer/planner prompts, NEVER auto-create tasks/drafts, and emit zero push notifications, red badges, or Decision Inbox noise (only one quiet footer line in Morning Digest when observations were captured).
- **Explore → Optional Editable Vision → Plan:** select 1–5 ideas for read-only **Project Consult** (`Explore together`), mark soft `candidate` labels (`decide` scope + Face ID on iOS), or consciously hand off into an editable `Vision → Plan` draft (recording informational `linked_draft_ids`).

```bash
nestra idea add --project my-app "Unify retry handling across adapters" --kind hypothesis --why "Seen in 3 modules"
nestra idea list --project my-app --source agent --recurring
nestra idea show --project my-app idea_8fe2a1b4
nestra idea explore --project my-app idea_8fe2a1b4
nestra idea candidate --project my-app idea_8fe2a1b4 --version v0.12
nestra idea archive --project my-app idea_8fe2a1b4
nestra idea mute --project my-app           # or --unmute
```

---

## Nestra Arena (Blind Human Benchmark & Raw Mode)

Don't guess whether dual-model collaboration pays off — test it **blind** on visual and code tasks:

```bash
# Run any ad-hoc prompt "raw" across Neon SOLO, Astra SOLO, and symmetric NEGOTIATE:
python3 benchmarks/arena.py \
  --prompt "Design our Q3 architecture roadmap with concrete milestones, verification gates, and anti-scope..." \
  --artifact markdown \
  --lanes neon,astra,negotiate

# Or run the Golden Suite (SVG logo, interactive HTML micro-app, or code trap with hidden tests):
python3 benchmarks/arena.py --list-tasks
python3 benchmarks/arena.py --task 03-code-trap
```

Track cumulative Elo and win-rates with `python3 benchmarks/leaderboard.py` — see [`benchmarks/README.md`](benchmarks/README.md).

---

## v0.17 — Orthogonal Quality Profiles (`engineering` + `product`)

`v0.17.0` separates **how models collaborate** (`mode`: `SOLO`, `CHALLENGE`, `NEGOTIATE`, `BLIND`, `SPLIT`) from **how quality is proven** (`profiles[]`: `engineering`, `product`) via [`skill/scripts/nestra_profiles.py`](skill/scripts/nestra_profiles.py):

- **Composable per-milestone profiles:** `["engineering"]`, `["product"]` (covering both GUI journeys and non-GUI user workflows), or hybrid `["engineering", "product"]`.
- **Project-agnostic one-way diff escalation:** actual post-execution diffs can **add** required profiles across execute, recovery, and reconcile, never silently drop them.
- **Fail-closed honest statuses:** `PASS`, `FIX_REQUIRED`, `UNVERIFIED` (missing/stale evidence), and `NOT_RUN` (halted by an earlier gate). Hybrid milestones pass only when **every** required profile passes, and `journal.jsonl` + Morning Digest report per-profile outcomes.
- **Per-profile calibration & 3-family evaluation harness:**

```bash
python3 ~/.codex/skills/nestra/scripts/calibrate.py --profile product --json
python3 benchmarks/profile_eval.py --json
```

---

## Intervention history

An approved worker that needs a manual step can write one of the following
requests to `NESTRA_QUESTION_OUT_FILE` and exit successfully. Use the existing
question format for choices that require the owner’s judgment.

| Request | Action in Decision Inbox |
| --- | --- |
| `{"manual_step":"auth_login"}` | Sign in on the Mac |
| `{"manual_step":"env_setup"}` | Finish local setup |
| `{"manual_step":"manual_click"}` | Complete the manual step |

The runner pauses, sends the existing zero-content notification and waits for
the owner. Keep credentials on the device where they are needed. Never paste
passwords or codes in the inbox. The answer becomes effective only when the
runner commits it on resume. A worker must verify the prerequisite independently.
Each attempt consumes the approved session and retry budgets.

The private registry records the time, project, run, milestone, session, action
and reason. Automatic entries use fixed descriptions. They never copy a worker
prompt, an inbox answer, a file path or a command log into the registry. A
completion marker updates the original stop without counting it twice.
The registry is best effort. A locked or unavailable file can leave gaps and
the run journal remains authoritative. Old entries without a registration UID
are available in the unfiltered local list. They do not enter a new project's
suggestions. Keep manually recorded descriptions free of sensitive information.

```bash
nestra interventions list --project garden --limit 20 --json
nestra interventions analyze --project garden --json
```

In [Nestra for iPhone and iPad](apps/NestraMobile/README.md#intervention-history-and-automation-ideas),
review the history under **Work → Saved Ideas → Friction Insights**. Select
**Save as candidate** for an individual recurring cause. This creates a draft
idea for review, leaves the run untouched and never delegates owner decisions.

---

## v0.18 — Product Baseline & Ambitious UX/UI Upgrade Roadmap

`v0.18.0` turns the `product` quality profile from defensive bug-catching into **measurable product-craft leaps** via [`skill/scripts/nestra_baseline.py`](skill/scripts/nestra_baseline.py) and [`skill/scripts/nestra_roadmap.py`](skill/scripts/nestra_roadmap.py):

- **Four versioned SHA-256 artifacts (`capture.json → baseline.json → target.json → roadmap.json`) + `delta.json`:** project-agnostic manifest importer across Light/Dark/viewport/states, 6 anchored behavioral dimensions (`BROKEN | FUNCTIONAL_GENERIC | COHESIVE | CRAFT`, zero vanity global 1–10 score), explicit `measurement / observation / hypothesis`, `strengths[]` & `preserve[]`.
- **Two visually & structurally distinct rendered prototypes** before locking `target.json`, plus a 3-wave structural-first roadmap (rejecting cosmetic-only Wave 1 patches and failing closed when the partner model is unavailable) compiled directly into a hash-bound `plan.json` (`product_upgrade`).
- **Blind randomized BEFORE vs AFTER comparison packs (`nestra product blind-pack` / `delta`)** with explicit `LEAP | TIE_NO_LEAP | REGRESSION | UNVERIFIED` verdicts, Tier 1 owner blind vote, and Tier 2 external human panel support (`external_human_panel: "UNVERIFIED"` until votes are imported).
- **[Visual & Brand Research](docs/visual-research.md)** runs before prototyping. Capture visual references from at least two external domains, analyze their typography, materials and interactions, and define observable checks for generic design patterns. The gate checks local files and their SHA-256 hashes. Source attribution and design quality still require review.
- New plans bind research v2, target v3 and roadmap v2. Both rendered alternatives need files whose hashes match their declarations. The chosen design must change the user journey. The Morning Digest includes the research and evidence fingerprints. Use `compile-plan --legacy` only to reproduce a schema 1 roadmap.

After collecting the files and filling in the research template, run

```bash
nestra product pre-prototype-gate --research research.json --baseline baseline.json --evidence-dir evidence
python3 benchmarks/product_upgrade_eval.py --json
```

---

## Honest Calibration Log & SOLO Shadow Audits

Append 1 anonymous JSON line per dual-model run — **and on ~10% of `SOLO` tasks as a shadow `CHALLENGE` audit** (`shadow_audit: true`) — to `~/.nestra/log.jsonl`:

```json
{"ts":"2026-12-14","domain":"code","mode":"CHALLENGE","lead":"astra","outcome_type":"verified_fix","verified_by_test":true,"shadow_audit":false,"new_tests_or_rules":2,"extra_minutes":3}
```

Inspect **verified fix rates**, **regression rates**, **SOLO false-negative rates**, and **95% Wilson CIs**:

```bash
python3 ~/.codex/skills/nestra/scripts/calibrate.py
python3 ~/.codex/skills/nestra/scripts/calibrate.py --json
```

---

## v0.24 — Add a Mac project from iPhone

In [Nestra for iPhone and iPad](apps/NestraMobile/README.md#mac-projects), type **“Create a project named Invoices in Projects”** or **“Dodaj folder Projects/Faktury jako projekt”**. You can also use the project menu. Review the location and Git changes before confirming. The app opens a separate project conversation, where “Prepare a plan” uses that project automatically. The original conversation stays in Threads.

### Choose shared folders in v0.25.0

- **On the Mac**, open local Mission Control → **Shared folders → Choose folder…**. Select a parent folder in the system dialog, check the location, then click **Share folder**. Closing either dialog leaves sharing unchanged. Only the local Mac session can open the system dialog.
- **On the iPhone**, open **Macs → your Mac → Shared Folders** or type **“Wybierz folder na Macu”** in chat. Browse to a parent folder, review sharing and confirm with Face ID. For example, share **Work** to select **Work/Invoices** in **New Project**. You can also reach the browser through **Manage Shared Folders** in the project picker.

With the default settings, paired devices with all four owner scopes can request directory names one level at a time under Home and mounted drives, including locations outside the current project roots. Browsing returns no file names or contents. To limit discovery to specific workspaces, configure `NESTRA_MOBILE_PROJECT_ROOTS` before connecting phones. This disables both the general browser and the Mac system picker. You can still enable or disable the named locations.

You can still type **“Udostępnij folder ~/Work”**. The setting affects all owner devices on that Mac and survives a restart. No other folder is shared during the upgrade.

By default, you can add existing workspace folders under your home directory (for example `~/Work/Clients`) or inside mounted volumes (`/Volumes/SSD/Work`). Use a parent folder with a unique name. Home itself, hidden or protected folders, symbolic links, overlapping workspaces and Git repositories as workspace roots are excluded. If a folder moves or a disk is unavailable, you can remove the unavailable entry and confirm its new location. **Stop Sharing** removes that workspace from project setup. It preserves files, registrations and access to projects already registered.

By default the Mac offers `~/Projects` for project setup with paired devices that have all four scopes (`read`, `chat`, `code_read`, `decide`). To replace this default, set `NESTRA_MOBILE_PROJECT_ROOTS` in the host process to a colon-separated list of existing absolute workspace paths with unique final names, then restart the host. With this setting, the phone can only enable or disable the named locations. An empty value disables folder access. The local discovery options `NESTRA_PROJECT_ROOTS` and `--projects-dir` do not expand mobile access.

## Configuration & Environment Overrides

| Environment Variable | Default | Purpose |
| :--- | :--- | :--- |
| `NESTRA_NEON_MODEL` | `gemini-4-neon-high` | Model ID passed to `agy --model` |
| `NESTRA_ASTRA_MODEL` | `gpt-6.3-astra` | Model ID passed to `codex exec -m` |
| `NESTRA_ASTRA_EFFORT` | `high` | Reasoning effort passed to `codex exec -c model_reasoning_effort=...` |
| `NESTRA_MAX_DEPTH` | `1` | Hard recursion limit enforced via `NESTRA_DEPTH` (exit `78` when exceeded) |
| `NESTRA_AGY_BIN` | auto-detected `agy` | Explicit path to `agy` binary |
| `NESTRA_CODEX_BIN` | auto-detected `codex` | Explicit path to `codex` binary |

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

Includes unit tests, end-to-end installer tests, Arena tests, and an optional CLI flag-drift smoke test (`tests/test_cli_smoke.py`) that validates real `agy --help` and `codex exec --help` flags whenever those binaries are present in `PATH`.

---

## Repository Structure

```text
nestra/
├── install.sh                    # Idempotent installer & uninstaller
├── agents/
│   └── AGENTS.snippet.md         # Routing contract injected into AGENTS.md
├── skill/
│   ├── SKILL.md                  # Full Nestra protocol skill (CHALLENGE, NEGOTIATE, BLIND, SPLIT, Intent Fidelity, Working Delivery)
│   └── scripts/
│       ├── nestra_common.py      # Shared recursion guard, lenses, quota detection, disposable worktree, intent & delivery context
│       ├── nestra_profiles.py    # v0.17.0 orthogonal Quality Profiles (engineering + product), one-way diff escalation & verdicts
│       ├── nestra_baseline.py    # v0.18/v0.18.1 Product Baseline, 5-projection structural fingerprint, WCAG 2.2 & delta
│       ├── nestra_roadmap.py     # Verified visual research, target v3, roadmap v2 & plan compiler
│       ├── intent_fidelity.py    # v0.4 minimal 4-field intent.json validator, compliance checker & pilot drift observer
│       ├── verify_delivery.py    # v0.5/v0.5.2 bounded Working Delivery & Living Eyes verifier (30s budget, Chromium checks)
│       ├── nestra_run.py         # Autopilot with v0.8 Overnight Mode, Morning Digest & intervention hooks
│       ├── nestra_ui.py          # Mission Control loopback Web UI, SSE live worker pulse, Chat, APNs & interventions API
│       ├── nestra_shared_folders.py # Mac workspace policy and owner confirmations
│       ├── nestra_project_setup.py # Mobile workspace picker, previews, Git initialization and registration
│       ├── nestra_interventions.py # v0.15.0 zero-secret User Intervention Registry & owner-vs-friction pattern analyzer
│       ├── nestra_push.py        # v0.9/v0.13.0 zero-dependency WebPush & native APNs ES256 push delivery
│       ├── nestra_ideas.py       # v0.11.0 Idea Hive project memory & observation intake
│       ├── nestra_chat.py        # v0.13/v0.14.0 default-on multi-turn Chat & Vision -> Plan drafts
│       ├── run_neon.py           # Partner Neon via agy (--input-format stream-json)
│       ├── run_astra.py          # Partner Astra via codex exec (stdin + --image)
│       └── calibrate.py          # Calibration v2 (Wilson 95% CI + SOLO shadow audits)
├── docs/
│   └── RHPI.md                   # Research -> Harness -> Plan -> Implement methodology
├── benchmarks/                   # Nestra Arena blind human evaluation, visual_harness.py & Golden Suite
└── tests/                        # Unit, installer, Arena, and CLI flag-drift smoke tests
```

---

## License

MIT © 2026 [Sintezo](https://github.com/sintezo)

### Autonomous delivery

See [mission outcomes and T3 observation](docs/pipeline.md) for the read-only activity view and verification rules.
