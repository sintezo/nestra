---
name: nestra
description: >-
  Nestra — project-agnostic dual-model collaboration protocol (default flagship preset: Gemini 4 Neon High
  + GPT-6.3 Astra High) across T3 Code, ChatGPT Desktop Codex / codex CLI, and Antigravity CLI (agy).
  ALWAYS consider for non-trivial top-level tasks and ACTIVATE whenever:
  (1) the user specifies a mode or lead override (solo, split, negotiate, blind, challenge, craft, diverge, astra, neon),
  (2) stakes or hidden-bug risk are high on code, logic, math, security, concurrency, or migrations (CHALLENGE),
  (3) open-ended strategic, product, or architectural decisions benefit from symmetric peer-to-peer consensus with mutual veto & sign-off (NEGOTIATE),
  (4) fast independent second-opinion audits help without full negotiation (BLIND),
  or (5) a large, cleanly divisible scope benefits from parallel execution (SPLIT).
  Skip for simple, routine, or pure visual/UI styling tasks (SOLO). NEVER activate inside a delegated child run unless explicitly instructed.
---

# Nestra — Dual-Model Collaboration Protocol

**Nestra** is a lightweight, model-agnostic `lead / partner` collaboration protocol born from pairing **Gemini 4 Neon (High)** and **GPT-6.3 Astra (High)** (the default flagship preset; configurable to any two orthogonal model families).

Most tasks stay `SOLO`. When hidden-bug risk, strategic/architectural uncertainty, or cleanly divisible scope justify a second independent brain, Nestra routes the work into `CHALLENGE`, `NEGOTIATE`, `BLIND`, or `SPLIT` with hard anti-recursion, blind isolation, mutual veto/sign-off, and evidence-first stop rules.

## 0. Anti-Recursion Rule (CRITICAL)

If you are running as a subagent or delegated child run (or `NESTRA_DEPTH >= 1`), **DO NOT load this skill and DO NOT invoke the partner** — complete your assigned scope strictly `SOLO`.

Both CLI bridges enforce this mechanically in code via `NESTRA_DEPTH` / `NESTRA_MAX_DEPTH` (exiting with code `78` if a child attempts nested delegation).

## 1. Router (Decision Order)

Nestra separates **two orthogonal axes** (`v0.17.0`):
- **Collaboration Mode (`mode`)** — *how models collaborate*: `SOLO`, `CHALLENGE`, `NEGOTIATE`, `BLIND`, `SPLIT`.
- **Quality Profiles (`profiles[]`)** — *how quality is proven*: composable set of **`engineering`** (correctness, contracts, data, security, concurrency, performance) and **`product`** (user outcome, end-to-end flow — including non-GUI workflows — UX/theme continuity, clear decisions, error recovery). Hybrid work activates both (`["engineering", "product"]`). Post-execution diffs can **only add** required profiles (one-way escalation via `skill/scripts/nestra_profiles.py`); each required profile reports `PASS`, `FIX_REQUIRED`, `UNVERIFIED` (missing proof), or `NOT_RUN` (halted by an earlier gate). Pure backend keeps 0% visual overhead, and hybrid changes cannot pass until EVERY required profile passes.

Score every non-trivial top-level task across 4 axes: **openness**, **stakes**, **verifiability**, and **decomposability**.

```text
1. Did the user specify a mode (solo / split / negotiate / blind / challenge / craft / diverge) or lead (astra / neon)?
   → Honor that exact choice.
2. Are stakes or hidden-bug risk high in code, logic, math, security, concurrency, or migrations?
   → Existing solution / code / diff / plan → CHALLENGE (with appropriate --lens + --verify-worktree)
3. Is it a high-stakes open-ended strategic, product, or architectural decision?
   → NEGOTIATE (symmetric P2P: Round 0 blind openings → Round 1 ADOPT/DEFEND/VETO/COUNTER-OFFER → Round 2 unified draft + mutual SIGN_OFF gate; max 2 rounds)
4. Could a lightweight independent second perspective materially improve an audit or analysis?
   → BLIND
5. Would an independent split genuinely reduce wall-clock time on separable modules?
   → SPLIT
6. Everything else (routine work, small local edits, pure visual/UI styling, logos/illustrations, covered by existing tests)
   → SOLO (do NOT invoke the partner!)
```

Do **not** invoke the partner when both models are missing the same external fact or data — gather the missing ground truth first.

> **Empirical routing calibration (from 7 blind Nestra Arena benchmarks + v0.16 mobile UX postmortem):**
> - **Single-screen surface styling & SVG generation → `SOLO`:** Across 6 blind visual runs (3× SVG logos, 1× single-screen UI, 2× 3D SVG characters), dual-model (`CHALLENGE`, `DIVERGE`, `CRAFT`) took 2–3× longer for statistical noise over `Astra High SOLO`. Keep `docs/RHPI.md` and `benchmarks/` as an empirical verification toolkit, not an automatic routing rule for isolated styling.
> - **Multi-screen user journeys, navigation, theme continuity & mobile releases → `CHALLENGE --lens ux-journey`:** Isolated builds and presence-only OCR miss cross-screen Dark/Light flips, technical/code leaks on approval screens, and broken flow hierarchy. Whenever a change touches multi-screen navigation, shared themes, user-facing data presentation, primary owner actions, or precedes a mobile release, capture real interactive Light + Dark journey Storyboards (full-res PNGs + chronological contact sheet + advisory manifest) and run a blind multimodal `ux-journey` CHALLENGE (`APPROVE` / `FIX_REQUIRED` / `UNVERIFIED` — never treat `UNVERIFIED` as release-ready). Zero overhead on backend/CLI work.
> - **Adversarial code / logic / security / math → `CHALLENGE`:** Consistently caught deep production defects inside already-strong solutions (BigInt DoS bypass, swallowed exceptions, whitespace idempotency double-credit, broken unit economics).
> - **Observed role complementarity:** **GPT-6.3 Astra High** is the default **builder / executor** (strongest empirical rigor & code execution); **Gemini 4 Neon High** is the default **adversarial security/logic critic & broad product/ecosystem synthesizer**.
> - **Why `NEGOTIATE` replaces supervisor `BLIND` on strategy:** Supervisor-driven synthesis suffers from *Synthesizer Capture (Last-Writer Bias)* — whoever holds the final pen pulls the output 70–80% toward its own style. Symmetric `NEGOTIATE` enforces explicit `ADOPT`/`DEFEND`/`VETO` concessions and mutual `SIGN_OFF`.

## 2. Partner Execution Backends

Use whichever backend matches your current runtime.

### 2A. T3 Code (`delegate_task` available)

Call `orchestrator_capabilities` once per thread before the first `delegate_task`.

If the owner opts into sharing progress on a specific standalone T3 observer, update it at meaningful stage changes. Send a concise public JSON object on stdin to `nestra pipeline report --state-dir "$OBSERVER"` with `goal`, `current`, optional `result` and `next`, plus `done` and `total` only for measured steps. Every paired reader with run access can see it. Use only public task facts. Never copy chats, reasoning, paths, credentials, or tool output. Without opt-in, keep the metadata-only feed.

- **Default Flagship Preset — Lead Neon (Antigravity) invoking Partner Astra:**
  ```json
  {
    "providerInstanceId": "codex",
    "model": "gpt-6.3-astra",
    "options": { "reasoningEffort": "high" }
  }
  ```
- **Default Flagship Preset — Lead Astra (Codex) invoking Partner Neon:**
  ```json
  {
    "providerInstanceId": "antigravity",
    "model": "gemini-4-neon",
    "options": { "thought_level": "high" }
  }
  ```
- Whenever the partner will modify code in parallel with you (`SPLIT` or code-editing `BLIND`), set `isolation: "worktree"`. For read-only audits, strategy, and reviews, use `isolation: "shared"`.
- If the user forced a lead other than your current model (`astra` while you are Neon, or `neon` while you are Astra), delegate primary execution to that model (and serve as the partner in dual-model modes).

### 2B. ChatGPT Desktop Codex / `codex` CLI (no `delegate_task`)

Invoke Partner Neon via the bundled Antigravity CLI (`agy`) bridge (transports the brief over `stdin` NDJSON — never leaks prompts into `ps` or hits `ARG_MAX` — enforces `NESTRA_DEPTH` and wrapper-side hard timeouts):

```bash
python3 ~/.codex/skills/nestra/scripts/run_neon.py \
  --workspace "$PWD" \
  --nestra-mode CHALLENGE \
  --lens security \
  --verify-worktree \
  --task-file /tmp/nestra-brief.md
```

- `--verify-worktree`: creates a disposable detached Git worktree (mirroring HEAD + uncommitted edits), runs Neon in `auto`+sandbox inside it so tests/repro scripts execute cleanly without touching your checkout, and removes the worktree automatically on exit.
- `--mode read-only` (default when `--verify-worktree` is omitted): uses `agy --mode plan --sandbox` for pure strategy, docs, or non-git audits.
- `--lens`: `general` (default), `security`, `logic`, `concurrency`, `api`, `perf`, `ux-journey`, `product-baseline`.
- `--image <path>` (repeatable): exposes validated PNG/JPG/WEBP screenshots/Storyboards read-only via `--add-dir` for multimodal inspection (parity with `run_astra.py`).
- `--intent-file <path>` (optional, with optional `--raw-prompt-file <path>`): injects a validated v0.4 `intent.json` contract (and original user prompt) read-only into `CHALLENGE` reviews so the partner checks requirement coverage, `non_goals`, and interpretation fidelity.
- `--delivery-report-file <path>` (optional): injects a validated v0.5 `verify_delivery.py` JSON report read-only into `CHALLENGE` reviews as objective runtime evidence.
- Exit codes: `0` success, `75` provider quota/rate-limit, `78` recursion blocked (`NESTRA_DEPTH`), `124` timeout, `127` binary missing. Never claim a partner review ran on non-zero exit.

### 2C. Antigravity CLI / IDE (`agy`, no `delegate_task`)

Invoke Partner Astra via the bundled Codex CLI (`codex exec`) bridge:

```bash
python3 ~/.gemini/config/skills/nestra/scripts/run_astra.py \
  --workspace "$PWD" \
  --nestra-mode CHALLENGE \
  --lens concurrency \
  --verify-worktree \
  --task-file /tmp/nestra-brief.md
```

- `--verify-worktree`: runs Astra inside a disposable detached Git worktree (`workspace-write` sandbox) so tests/repro scripts can write caches/build outputs safely, then cleans up automatically.
- `--mode read-only` (default): `codex exec -s read-only`.
- `--mode auto --worktree`: persistent managed Git worktree for parallel `SPLIT` edits.
- `--image <path>` (repeatable): attaches rendered PNG screenshots for visual inspection.
- `--intent-file <path>` (optional, with optional `--raw-prompt-file <path>`): injects a validated v0.4 `intent.json` contract (and original user prompt) read-only into `CHALLENGE` reviews.
- `--delivery-report-file <path>` (optional): injects a validated v0.5 `verify_delivery.py` JSON report read-only into `CHALLENGE` reviews.
- Same exit codes (`0`, `75`, `78`, `124`, `127`) and `--lens` choices as `run_neon.py`.

### 2D. Progress watchdog (v0.7.5)

Chat, planning, negotiation, CLI bridges, Autopilot and hill climbing share a rolling silence clock. Each new structured work event starts a fresh interval. Set `NESTRA_IDLE_TIMEOUT_S` on the host to override the default. Signed Autopilot calls inherit the approved session length as their silence interval. Standalone calls default to 240 seconds. Each partner has a separate clock. `NESTRA_NEGOTIATE_BUDGET_S` optionally caps total negotiation time. A blank value or zero leaves that total uncapped and preserves the rolling clock. Set `--idle-timeout-seconds 0` to disable the idle check. The independent `--timeout-seconds` wall limit defaults to 0 (unbounded) on standalone bridges. Only a positive wall limit reaches `agy --print-timeout`, rounded up to whole seconds. Either timeout returns 124 with a distinct diagnostic.

Neon reports session start, tool transitions, response text, planning updates and results. Astra reports thread and turn starts, typed items and turn completion. When available, distinct intermediate planning updates or rising generation counters count as activity. Private planning text stays out of the activity feed. If the provider emits nothing, Nestra cannot distinguish internal computation from a stall. Logs, heartbeats, blank text and repeated errors do not reset the clock. Identical consecutive calls or chunks count only once.

**Live events (v0.7.7)** — Use `--event-log PATH` on either bridge or tail Autopilot’s `<state-dir>/evidence/events_*.jsonl`. Each line includes a bounded preview, `credited_progress` and `credit_reason`. Treat previews as sensitive tool and model output.

Custom `--worker-argv` and `--challenge-argv` launchers must flush progress to stdout as it happens. Forward `codex exec --json`, `agy --output-format stream-json` or Nestra bridge lines, or emit `{"nestra_progress":"checked file A"}` or `{"event":"nestra_progress","message":"checked file A"}`. Raw output before the first structured event raises a live `custom_launcher_unstructured_output` warning. Raw text and stderr never reset the rolling idle timer. The wall deadline stays fixed.

## 3. Isolation Rules & Mode Playbooks

### A. `CHALLENGE` (Flagship Engineering Mode — Adversarial Counterexample Hunting)

1. The lead builds the solution and runs its own verification.
2. The partner receives **only the requirements/spec + the finished artifact (code, diff, plan, or document)** — **NO** author self-assessment and **NO** hints about where to look.
3. Prefer `--verify-worktree` on Git repos so the partner can **physically execute** tests or repro scripts without polluting the working tree.
4. Partner mission: find and verify defects that break invariants, security, concurrency, math, or contracts (use `--lens security|logic|concurrency|api|perf` when appropriate). Zero hand-waving or "just in case" nitpicks.
5. The lead responds with evidence only, fixes confirmed defects, and **locks in every repeatable failure mode** (regression test or guardrail rule).

### B. `NEGOTIATE` (Symmetric Peer-to-Peer Strategy, Product & Architecture — Zero Supervisor)

Replaces supervisor-driven synthesis on high-stakes open-ended decisions so neither model can silently capture the final output. **Hard Stop-Rule: Max 2 Rounds.**

1. **Round 0 — Blind Opening Positions (Parallel, Zero Anchoring):**
   - Lead and Partner independently write their full opening proposals without seeing each other.
2. **Round 1 — Symmetric Cross-Offer (Parallel, Zero Boss):**
   - Both models simultaneously inspect the partner's Round 0 proposal and MUST output 4 strict sections:
     - **`ADOPT`** *(anti-ego)*: at least 2 concrete elements from the partner's proposal that are objectively stronger than own (and why).
     - **`DEFEND`** *(anti-sycophancy)*: at most 2 evidence-backed non-negotiables from own proposal (must cite concrete risk/failure mode, not preference).
     - **`VETO`**: specific flaws, blind spots, or risks in the partner's proposal.
     - **`COUNTER-OFFER`**: unified draft integrating adopted points + optional *"Third Door"* breaking a hidden assumption silently shared by both models.
3. **Round 2 — Unified Deliverable + Mutual `SIGN_OFF` Gate:**
   - Produce **ONE** unified deliverable honoring both models' `DEFEND` non-negotiables and `ADOPT` concessions (**zero silent deletions** — any omitted point must be explicitly justified).
   - **BOTH** models independently inspect the unified deliverable and emit strictly `SIGN_OFF: APPROVE` or `SIGN_OFF: VETO` (listing only the 1–2 concrete unresolved trade-offs).
   - **Hard Stop-Rule:**
     - If **2/2 `APPROVE`** → deliver the mutually signed-off joint plan.
     - If **still split after Round 2** → stop debating immediately; present the ~80% mutually agreed plan + the 1–2 explicit unresolved trade-offs (2-sentence case from each side) for human tie-break.

### C. `BLIND` (Lightweight Independent Second Opinion / Multi-File Audits)

1. **First**, write down your own full position or draft before seeing the partner's output.
2. In parallel, send the partner **only the clean fact packet and requirements** — strip out your own hypotheses and conclusions.
3. Only after both independent outputs are ready, diff the two — paying special attention to unique risks or options spotted by only one model.
4. If the models disagree: at most 1 round of evidence confrontation. (For major strategic/product decisions where Synthesizer Capture matters, escalate to `NEGOTIATE`.)

### D. `SPLIT` (Large, Cleanly Divisible Scope)

1. Define an explicit interface contract (file ownership boundaries, API/type contracts, acceptance criteria).
2. Delegate the disjoint slice to the partner (with `isolation: "worktree"` or `--worktree` when editing code in parallel).
3. Integrate both streams and run end-to-end verification on the combined result.

### E. Experimental Verification Lanes (`CRAFT` / `DIVERGE`, Explicit Override Only)

`docs/RHPI.md`, `benchmarks/visual_harness.py`, `CRAFT`, and `DIVERGE` remain available on explicit user override as an empirical verification toolkit and benchmark harness — they are **not** auto-routed for pure visual/UI styling, where `SOLO` is faster and perceptually equivalent.

## 3.5. Question Discipline & Targeted Intent Fidelity (`v0.4`, Empirically Calibrated)

Across 13 blind A/B product runs (`10`-task pilot + `3`-task re-test, `v0.3` vs `v0.4`), two clear empirical boundaries emerged:

1. **Question Discipline (Always On — `SOLO` and dual-model):**
   - Resolve reversible choices autonomously and document key defaults only when helpful.
   - Ask the user **only** when `>= 2` plausible interpretations lead to materially different products and available context does not resolve them — **max 1 consolidated round of questions** (`0` questions on clear prompts). *(Across 13 blind runs: `5` vs `19` total questions, `0` unnecessary questions on clear prompts.)*

2. **Targeted / Optional `intent.json` Contract (Opt-In, NOT Forced on Creative `SOLO`):**
   - **Use** ONE minimal 4-field `intent.json` contract for **logic, backend/CLI tools, business/admin workflows, multi-session resumes, and `CHALLENGE` reviews** — where structured acceptance criteria prevent incomplete/mocked flows and keep long work aligned without requiring a second model:
     ```json
     {
       "outcome": "Who, in what situation, achieves what product result",
       "requirements": [
         {
           "id": "REQ-1",
           "text": "Concrete requirement",
           "source": "user",
           "acceptance_check": "Observable way to verify REQ-1 before delivery"
         }
       ],
       "non_goals": ["Explicit boundary against unwanted scope creep or bloat"],
       "assumptions": [
         {
           "decision": "Reversible choice taken autonomously",
           "impact": "What changes if wrong",
           "default": "Chosen default"
         }
       ]
     }
     ```
   - **Skip `intent.json` in `SOLO`** on **minor local fixes, unambiguous one-liners, and creative/visual/UX-driven or game tasks** (e.g., mobile onboarding UX, micro-games, visual styling), where pre-coding JSON contracts consistently over-constrained craft (`0:2` on mobile UX and `0:2` on browser games in blind testing).

**Lifecycle rules whenever `intent.json` is used (`intent.json` is a commitment floor, never a creative ceiling):**
1. **Before coding (Interpretation & Anti-Flattening):** Separate `user` and `context` requirements from `inferred` requirements and `assumptions`. Use `non_goals` **only** to block unwanted scope creep or infrastructure bloat (e.g., unsolicited auth, backend/DB, network multiplayer, multi-page suites) — **never** to strip core interactivity or UX polish. Keep `assumptions` lean without freezing bare-bones layouts before building.
2. **During execution & after session resumes (Continuity):** Reload `intent.json` on every session resume or delegation to preserve all commitments while still delivering a complete, ergonomic end-to-end product. Every change to a requirement requires an explicit cause and source (`user` directive or documented `context` contradiction that never unilaterally overrides explicit user instructions). Neither implementation difficulty nor `source: inferred` justifies weakening `user|context` requirements.
3. **Before delivery (Verification):** Verify every `requirement.id` (`acceptance_check`) and every `non_goal` (`intent_fidelity.py validate` / `summary` / `check`). When the existing router invokes `CHALLENGE`, pass `--intent-file intent.json --raw-prompt-file <raw-prompt>` so the blind reviewer audits both requirement fulfillment and initial interpretation fidelity.
4. **Hard mechanical locking deferred (`DEFER_HARD_PROTECTION`):** Across all `13/13` pilot & re-test runs (including 4 controlled session resumes), external-baseline drift observation (`intent_fidelity.py snapshot` / `observe` / `pilot-summary`) confirmed **`0/13` silent contract erosion** and **`0/13` missing contracts** — no hashes, ledgers, or automatic mutation locks are warranted.

### Visual & Brand Research for product upgrades

For a product upgrade or brand redesign, complete research before generating prototypes or choosing a target. Routine local styling retains the normal SOLO route.

1. Establish a baseline with findings and journey structure. Inspect relevant visual captures from at least two external domains. Keep them locally and record the actual URLs and capture times. Run `nestra product inspect-evidence --evidence-dir evidence --all`.
2. Run `nestra product init-research --baseline baseline.json --evidence-dir evidence --reference 'a=a.png=SOURCE_URL_A' --reference 'b=b.png=SOURCE_URL_B' --out research.json` with real paths and URLs. Include `--subject-url` when available. Replace all TODOs. Tie each source to findings and explain what to adopt or reject about hierarchy, typography, materials, navigation, interaction and state changes. Define a distinctive interaction with an accessible alternative, at least three clichés to avoid and two observable checks.
3. Require a successful `nestra product pre-prototype-gate --baseline baseline.json --research research.json --evidence-dir evidence --out gate.json`. If evidence is unavailable, report the gap as UNVERIFIED. Never invent captures or provenance. The offline checks verify file integrity only.
4. Render at least two structurally different directions. Inspect them and bind each file via `frame_path` and `frame_sha256`. Use target v3 and roadmap v2 with the research and manifest hashes from the gate. Map each check to prototype evidence. Pass `--research research.json --evidence-dir evidence --prototype-dir prototypes --require-verified-research` to `nestra product validate-target`, `validate-roadmap` and `compile-plan` with the corresponding baseline, target and roadmap inputs. Reserve `--legacy` for reproducing archived roadmaps. See `docs/visual-research.md` in the repository for the complete workflow.

## 3.6. Working Delivery (`v0.5` — Verified Runtime Gate, Works Natively in `SOLO`)

Empirically validated across a 12-task paired blind pilot (`v0.4` vs `v0.5` on `Astra High SOLO`: timeouts dropped `6/12 → 0/12`, median build time dropped `-27%`, `0` false `PASS`, `1:1` visual parity). Works natively in **`SOLO`** (zero mandatory 2nd model, Python stdlib only) for executable web apps and CLI/backend deliverables via `skill/scripts/verify_delivery.py`:

1. **Complete-First + Rollback Snapshot:** Finish writing a complete, runnable artifact *before* running verification. Archive it via `verify_delivery.py snapshot` (or automatic attempt-1 snapshot) so a failed/timed-out fix can always restore the last working version (`verify_delivery.py restore`).
2. **Task-Specific Acceptance Trial (1 sentence, no extra file/questions):** Formulate the core user action (+ 1 key secondary action if present) → expected observable business outcome. Do **not** rely on blind random button clicking or static syntax alone.
3. **Bounded Execution (`<= 30s` shared verifier budget, max 2 attempts):** Run `verify_delivery.py run --target-type web|cli --target <path> --acceptance "<action -> outcome>" --probe-script|--probe-cmd ... --session-dir <outside-dir>`. Both the initial check and optional retest share **one `30s` OS-enforced (`killpg`) verifier budget** (and the full verify+fix cycle stays inside the final `20%` of the task budget). **Hard Stop-Rule:** max 1 probe → max 1 fix → max 1 retest. General static checks (`node --check`, `</html>`, `TODO`) remain strictly `diagnostic_only`.
4. **Honest Verdict Taxonomy:**
   - **`PASS`** — ONLY when the runtime probe actually executed within budget and confirmed the expected outcome.
   - **`FAIL`** — the runtime probe observed a concrete defect or non-zero exit.
   - **`UNVERIFIED`** — runtime execution was unavailable (e.g., no local Playwright/browser), timed out, or hit the attempt/budget cap. Static checks **never** produce `PASS`.
5. **Living Eyes (`v0.5.2` — Web/UI deliverables only; `0%` overhead on backend/CLI):**
   - Before handing off any web app or UI feature, run `verify_delivery.py eyes --url <exact-owner-url> --screenshot <outside-dir>/living_eyes.png` (or `--target <dir>` for static files; optionally add `--action-click <selector> --expect-text <text>` for the core interaction) against the **exact URL** you give the user — never only `127.0.0.1` if handing over `localhost` or a LAN/Tailscale URL.
   - Visually inspect the saved PNG screenshot (`read_file`) to confirm the screen is readable and matches intent; fix any detected `http_error`, `unreachable`, `blank_page`, `page_error`, `console_error`, `failed_asset`, `horizontal_overflow`, or `action_failed`/`expect_text_missing` fault before handoff.
   - Skip `eyes` completely on backend, library, or CLI tasks (`0%` overhead).
6. **Human-First Handover:** Put the verified launch link or run command FIRST, followed by 1 plain sentence stating what was actually verified (or honestly stating what could not be verified when `UNVERIFIED`). Optionally pass `--delivery-report-file <session-dir>/last_report.json` when `CHALLENGE` runs.

## 3.7. Autopilot (`v0.6` — Opt-In Multi-Milestone Project Runner; Zero Invocations on `SOLO`)

For large, multi-session projects where the owner wants a **Vision → Measurable Criteria → Negotiated Roadmap → One `"OK"` → Unattended Execution** workflow, use `skill/scripts/nestra_run.py` (opt-in CLI only — **never invoked on routine `SOLO` tasks**):

1. **Frame & Negotiate:** Convert the owner's raw vision into 3–5 concrete, testable `criteria[]`, run `NEGOTIATE` with the partner to decompose into `milestones[]` (covering 100% of `criteria[]`, with explicit `risk[]`, `limits`, and `permissions.allowed_scope`), and save `.nestra/plan.json`.
2. **One Explicit Approval:** Validate (`nestra_run.py validate --plan .nestra/plan.json`) and present the concise 1-screen plan to the owner. Only after explicit approval, run `nestra_run.py approve --repo <repo> --plan .nestra/plan.json --run-id <id>`, which freezes `criteria_sha256`, `permissions_sha256`, and `limits_sha256` outside the worktree (`~/.nestra/runs/...` or `--state-dir`) and creates a dedicated branch + persistent Git worktree.
3. **Unattended Execution & Crash Recovery (`run` / `resume` / `status`):**
   - Runs each milestone in a fresh bounded worker session (`NESTRA_DEPTH=1`, `killpg` timeout, default `--sandbox workspace-write`), recording `START` + `fsync` before launch so every attempt counts toward `limits.sessions` even after `SIGKILL`.
   - Reconciles `HEAD` against `journal.jsonl` via `Nestra-Run / Nestra-Milestone / Nestra-Attempt` commit trailers, preserves dirty worktrees (zero `git reset --hard`), and **verifies recovered work first** before spawning another worker (`rc=124` timeout auto-continues within limits; `SIGINT` stops cleanly until `resume`; `resume` on `COMPLETED` is a strict no-op; `status` is strictly read-only).
   - Enforces full **cross-milestone regression** after every milestone (counted inside `wall_s`) and fail-closed independent **`CHALLENGE`** whenever `milestone.risk` or the actual diff touches high-risk areas (auth, payments, migrations, security) — never bypassing owner approval for irreversible production actions.
   - `run` and `resume` use the approved time budgets. The rolling clock runs by default. The approved `wall_s` and worker `session_s` still apply. Only a CHALLENGE idle timeout allows a single extended retry per milestone attempt, including across resume. Neon must supply `RETRY_REQUEST_IDLE_S` (whole seconds above the current idle limit, at most 600 and within the remaining budget) and a concrete `RETRY_REASON`. Read-only Astra must explicitly return `RETRY_APPROVAL: APPROVE`. Each decision uses the rolling clock. Both calls and the retry consume the original wall budget. Rejection, missing evidence or a second idle timeout blocks the review. Exhausting the wall budget stops the run.
   - Set a positive `--idle-timeout-seconds` to override the host interval for workers and reviews, or override reviews with `NESTRA_CHALLENGE_IDLE_TIMEOUT_S` and `NESTRA_CHALLENGE_MAX_EXTENDED_IDLE_S`. The optional JSON argv hooks `--challenge-justify-argv` and `--challenge-approver-argv` receive context on stdin. The journal stores requests, decisions, durations and evidence paths.
   - Allows bounded post-milestone **`REPLAN`** (max `+3` added technical steps total) ONLY on future pending milestones while keeping `criteria_sha256`, acceptance checks, risk classes, `limits`, `permissions`, and `allowed_scope` strictly immutable (any expansion requires fresh owner `approve`). Stops with `STALLED` + `NEGOTIATE` brainstorm offer after 2 consecutive non-improving failures.

### Standalone conversations and tools (0.38–0.41)

Use the Mac or iPhone conversation for project work. AUTO may suggest an ARCHITECT brief. Planning, experiment review, approval and Start each require a separate owner action. Keep the same host, project UID, thread and request ID on a retry. Link an existing task only inside its registered project. A method suggestion grants no new permissions.

Run `nestra architect readiness --file "$DRAFT" --repo "$PROJECT" --outline` to group prerequisites. Use `--models` only for an explicitly requested two-model assessment. Distinguish tool gaps from access, physical devices and human decisions. Before creating a reusable tool, offer a project-local solution, a Git library or deferral. Respect refusal. Check the exact revision locally before activation. Use `nestra improvements suggest --project "$PROJECT_UID"` for advisory findings. Require separate approval of the measured comparison before rollback.

### Full project planning with ARCHITECT (0.37)

For an explicit upfront project plan, use `nestra architect plan --repo <repo> --vision <goal> --scope <relative-path> --out <new-external-draft>`. Repeat scope as needed. Include grounded constraints with `--research <file>`. Astra and Neon negotiate the task graph and architecture. Use `architect inspect --file <draft> [--task <id>]` to explain coverage, critical path, risks and commands. An offline `architect analyze --blueprint <file>` only validates a local blueprint.

Obtain owner consent for the exact proposed experiments before `architect review --repo <repo> --file <draft> --expect-sha256 <draft-hash> --out <new-reviewed-plan>`. These are real host commands in temporary Git worktrees. Require both sign-offs and Neon CHALLENGE. Show the reviewed plan and its separate hash before owner-approved `architect approve --repo <repo> --file <plan> --expect-sha256 <plan-hash> --run-id <id>`. Use the usual run, resume and status lifecycle. Astra implements and Neon reviews. Report fallback revisions and affected tasks. If a decision is invalidated, stop for a new blueprint. See `docs/architect.md`.

### Measured optimization (0.36.0, experimental)

Use Astra as the sole default code author and repairer. Neon reviews independently. Both participate in negotiations and blind strategy openings. Keep explicit owner overrides and existing signed plans. Never rotate in a different coder on timeout. For parallel work give Neon analysis, test design or review unless the owner explicitly requests a different author.

New strategic routing plans bind `retain_v1`. Reproduce failures before paying for review. Keep the rejected source isolated as the edit basis and carry forward the hypothesis, forecast and grouped constraints. Count retained development fixes separately from score and holdout. A second repair requires strict progress within approved slots. A host rejection before review is not an agent veto.

For explicit hill-climbing requests, use a selected project and a registered Mac profile. Draft with `nestra climb-plan --repo <repo> --profile <id> --goal <goal> --out <new-file>`. Preserve the 0.7 objective and require owner approval. If there is no profile, prepare a separate calibration task. Run and inspect the same Autopilot state with `status --json`, mission charts and the final digest. Report the baseline, accepted gains and failed attempts by author, budget used and held-out verdict. Never infer approval to merge or publish. See `docs/hill-climbing.md`.

When the owner explicitly requests strategic mode, add `--strategic` to a new climb draft. Disclose both independent strategy calls and their signed time caps before approval. Inspect `climb.strategy` for component errors, projected versus measured gains, repeated decision changes and required capabilities. Report any missing response. Weights, additional dependencies, network use or wider edits require a separate plan. Keep existing approvals unchanged.

New 0.36 built-in routing missions use `evidence_v3`. Preserve working commands, including mixed-language variants, and check for unintended or substituted actions. The author gets the mission guards. Standard trials start with a focused first step. Built-in repairs edit only files in the rejected proposal. The host reconstructs the whole change on the last accepted parent for fresh measurement and review. A failed correction uses its approved slot. Keep v1 and v2 missions on their original public suites and report timeouts separately from reviewer vetoes. Allow at least two approved trials for one correction by the original author. Report the reviewer verdict separately from reproduced differences. Use `nestra climb-replay --state-dir <state> --trial <n>` on the Mac to inspect a trial without another provider call or holdout. Add `--current-suite` for a diagnostic comparison without changing the historical verdict. At the search boundary, a reproduced regression in a speculative change can leave an earlier approved gain eligible for verification. An unconfirmed veto stays blocked.

### Owner intervention history

For a necessary manual prerequisite inside an approved Autopilot worker, write
`{"manual_step":"auth_login"}`, `{"manual_step":"env_setup"}` or
`{"manual_step":"manual_click"}` to `NESTRA_QUESTION_OUT_FILE` and exit 0.
Keep product, permission and scope choices in a standard owner question.
Never ask for secrets in the inbox. After resume, verify a confirmed step.
Respect a declined step. For repeated blockers, inspect
`nestra interventions analyze --project <id> --json` and offer the owner an
individual candidate under **Saved Ideas → Friction Insights**. A saved idea
does not authorize execution.

## 3.8. Mission Control (`v0.7` — Standalone Local Web UI & Terminal `watch`)

To operate Nestra independently of T3 Code (while remaining 100% compatible with T3 Code sessions and Codex CLI via shared `~/.nestra/runs/` state), use `skill/scripts/nestra_ui.py` or the installed `nestra` CLI wrapper:

- **`nestra ui [--port 8787] [--open]`:** Launches a strictly loopback-only (`127.0.0.1`) local Web UI with per-launch CSRF protection, live milestone & `journal.jsonl` timeline, `CHALLENGE` & worker log viewer, inline `Living Eyes` PNG gallery, and detached `Approve / Run / Resume / Stop (SIGINT)` controls (`start_new_session=True` — closing the browser never kills Autopilot).
- **`nestra watch` (or `nestra` in TTY):** Lightweight ANSI terminal cockpit (`j/k` navigate, `Enter` detail, `r` run/resume detached, `s` graceful `SIGINT`, `q` quit without stopping runner; non-TTY prints clean read-only snapshot or `--json`).
- **`nestra validate|approve|run|resume|status ...`:** Forwards directly to `nestra_run.py` (works seamlessly from standalone terminals, T3 Code, and local Codex agents).

## 3.9. v0.8 — Overnight Mode

1. Before approval, add any overnight settings to the existing plan’s `limits`. Use an absolute UTC instant for `deadline_utc` (for example `2030-01-15T06:00:00Z`). Omit it for no calendar cutoff. The earlier of the deadline and remaining `wall_s` bounds workers, verification, CHALLENGE and Living Eyes. Expiry stops execution with `BUDGET_EXHAUSTED`. Use Pause or `SIGINT` for a graceful interruption.
2. A worker exit of `75` records `WORKER_QUOTA`. Set `quota_backoff_s` to a positive delay in seconds (default 30) and `max_quota_retries` to a nonnegative integer (default 2 across the run, 0 disables retries). The interruptible wait records actual `elapsed_s` in `QUOTA_BACKOFF` and consumes `wall_s`. Resume preserves prior charges and retry counts. Session and milestone limits still apply. An unavailable CHALLENGE stays `BLOCKED`.
3. On `COMPLETED`, `INTERRUPTED`, `BLOCKED`, `STALLED` or `BUDGET_EXHAUSTED`, inspect the **Morning Digest** in `nestra ui` or read `evidence/digest.md`, `evidence/digest.html` or `evidence/digest.json` under the run state directory. Review blockers, milestone commits, verification, CHALLENGE, Living Eyes and `next_decision` before proceeding. Revised limits require new approval.

Mission Control exposes the parsed object as `digest` and its availability as `evidence.has_digest` in `GET /api/runs/<run_key>`. Missing, unreadable or symlinked JSON yields `null` and `false`. Treat all fields as untrusted text. Serve HTML evidence as `text/plain` with a sandboxed Content Security Policy.

## 4. Evidence Format & Stop-Rule

- Every material objection or finding must follow:
  `Claim → Evidence → Consequence → Verification`
- **Agreement between both models does not replace independent verification** (running tests, builds, linters, or checking real data).
- **Default budget:** at most **1 independent round + 1 evidence confrontation + 1 fix**.
- If no decisive evidence resolves a dispute within budget, stop debating — present the uncertainty and 2 concrete options with trade-offs to the user.
- **Failure-to-Brainstorm Offer (`v0.5.1`):** When a non-trivial approach, pilot, benchmark, or architectural path fails a verification gate or hits a dead end after the allowed budget, stop patching it and explicitly offer a fresh dual-model **`NEGOTIATE` brainstorm from first principles** as an option in `DECISION` (requires explicit owner approval; zero automatic loops; never trigger on minor local `SOLO` bugfixes).

## 5. User-Facing Response Format

At the top of the response (for Nestra or complex tasks), include a 1-screen summary block — **never** paste raw model-to-model debate transcripts:

```text
RESULT    What was done or what we recommend
EVIDENCE  How it was verified (tests, counterexamples, sources)
RISK      What remains unknown or constrained
DECISION  Whether a user decision is needed (or "None")
```

## 6. Honest Calibration Log & SOLO Shadow Audits (Optional)

After finishing a `SPLIT`, `NEGOTIATE`, `BLIND`, or `CHALLENGE` task, append 1 anonymous JSON line (**NO** task text and **NO** private project names!) to `~/.nestra/log.jsonl`:

```json
{"ts":"YYYY-MM-DD","domain":"code|arch|strategy|research|writing|debug|other","mode":"CHALLENGE|NEGOTIATE|BLIND|SPLIT|SOLO","lead":"astra|neon","outcome_type":"verified_fix|unverified_change|regression|no_change","verified_by_test":true,"shadow_audit":false,"new_tests_or_rules":2,"extra_minutes":3}
```

**Why `shadow_audit` matters:** Logging only dual-model runs never tells you how many bugs your router *missed* in `SOLO`. Periodically (~10% of non-trivial `SOLO` tasks), run a silent background `CHALLENGE` and log it with `"mode":"SOLO","shadow_audit":true`.

Run `python3 ~/.codex/skills/nestra/scripts/calibrate.py` to inspect **verified fix rates**, **regression rates**, **SOLO false-negative rates**, and **95% Wilson confidence intervals** before adjusting router thresholds.
