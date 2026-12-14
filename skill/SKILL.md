---
name: nestra
description: >-
  Nestra — project-agnostic dual-model collaboration protocol (default flagship preset: Gemini 4 Neon High
  + GPT-6.3 Astra High) across T3 Code, ChatGPT Desktop Codex / codex CLI, and Antigravity CLI (agy).
  ALWAYS consider for non-trivial top-level tasks and ACTIVATE whenever:
  (1) the user specifies a mode or lead override (solo, split, blind, challenge, craft, diverge, astra, neon),
  (2) stakes or hidden-bug risk are high on code, logic, math, security, concurrency, or plans (CHALLENGE),
  (3) high-craft creative/visual/product/brand work where Research + Harness + opposite-model rubric iteration beats 1-shot clichés (CRAFT / RHPI),
  (4) the problem is open-ended architecture, strategy, or multi-file audit where an independent second view helps (BLIND),
  or (5) a large, cleanly divisible scope benefits from parallel execution (SPLIT).
  Skip for simple, routine, or pure surface UI-polish tasks (SOLO). NEVER activate inside a delegated child run unless explicitly instructed.
---

# Nestra — Dual-Model Collaboration Protocol

**Nestra** is a lightweight, model-agnostic `lead / partner` collaboration protocol born from pairing **Gemini 4 Neon (High)** and **GPT-6.3 Astra (High)** (the default flagship preset; configurable to any two orthogonal model families).

Most tasks stay `SOLO`. When hidden-bug risk, architectural uncertainty, or cleanly divisible scope justify a second independent brain, Nestra routes the work into `CHALLENGE`, `BLIND`, or `SPLIT` with hard anti-recursion, blind isolation, and evidence-first stop rules.

## 0. Anti-Recursion Rule (CRITICAL)

If you are running as a subagent or delegated child run (or `NESTRA_DEPTH >= 1`), **DO NOT load this skill and DO NOT invoke the partner** — complete your assigned scope strictly `SOLO`.

Both CLI bridges enforce this mechanically in code via `NESTRA_DEPTH` / `NESTRA_MAX_DEPTH` (exiting with code `78` if a child attempts nested delegation).

## 1. Router (Decision Order)

Score every non-trivial top-level task across 4 axes: **openness**, **stakes**, **verifiability**, and **decomposability**.

```text
1. Did the user specify a mode (solo / split / blind / challenge / craft / diverge) or lead (astra / neon)?
   → Honor that exact choice.
2. Are stakes or hidden-bug risk high in code, logic, math, security, concurrency, or migrations?
   → Existing solution / code / diff / plan → CHALLENGE (with appropriate --lens + --verify-worktree)
   → Open-ended architecture / strategy     → BLIND (+ optional CHALLENGE on critical assumptions)
3. Is high-craft creative, visual, brand, or product design quality the primary goal?
   → CRAFT (RHPI: Research → Deterministic Harness + Opposite-Model Rubric Critic → Plan → Iterate + Held-Out Check)
4. Could an independent second perspective materially change an analytical/strategic decision?
   → BLIND
5. Would an independent split genuinely reduce wall-clock time on separable modules?
   → SPLIT
6. Everything else (routine work, small local edits, minor UI tweaks, covered by existing tests)
   → SOLO (do NOT invoke the partner!)
```

Do **not** invoke the partner when both models are missing the same external fact or data — gather the missing ground truth first.

> **Empirical note (from Nestra Arena benchmarks):** Pure surface UI/visual polish rarely benefits from `CHALLENGE` — single-model `SOLO` is faster and visually equivalent. Reserve `CHALLENGE` for **logic, math, security, concurrency, API contracts, and high-stakes plans**, where blind adversarial review consistently catches deep defects inside already-polished solutions.

## 2. Partner Execution Backends

Use whichever backend matches your current runtime.

### 2A. T3 Code (`delegate_task` available)

Call `orchestrator_capabilities` once per thread before the first `delegate_task`.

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
- `--lens`: `general` (default), `security`, `logic`, `concurrency`, `api`, `perf`.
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
- Same exit codes (`0`, `75`, `78`, `124`, `127`) and `--lens` choices as `run_neon.py`.

## 3. Isolation Rules & Mode Playbooks

### A. `CHALLENGE` (Flagship Engineering Mode — Adversarial Counterexample Hunting)

1. The lead builds the solution and runs its own verification.
2. The partner receives **only the requirements/spec + the finished artifact (code, diff, plan, or document)** — **NO** author self-assessment and **NO** hints about where to look.
3. Prefer `--verify-worktree` on Git repos so the partner can **physically execute** tests or repro scripts without polluting the working tree.
4. Partner mission: find and verify defects that break invariants, security, concurrency, math, or contracts (use `--lens security|logic|concurrency|api|perf` when appropriate). Zero hand-waving or "just in case" nitpicks.
5. The lead responds with evidence only, fixes confirmed defects, and **locks in every repeatable failure mode** (regression test or guardrail rule).

### B. `BLIND` (Open Decisions, Architecture, Strategy, Multi-File Audits)

1. **First**, write down your own full position or draft before seeing the partner's output.
2. In parallel, send the partner **only the clean fact packet and requirements** — strip out your own hypotheses and conclusions.
3. Only after both independent outputs are ready, diff the two — paying special attention to unique risks or options spotted by only one model.
4. If the models disagree: at most 1 round of evidence confrontation.

### C. `SPLIT` (Large, Cleanly Divisible Scope)

1. Define an explicit interface contract (file ownership boundaries, API/type contracts, acceptance criteria).
2. Delegate the disjoint slice to the partner (with `isolation: "worktree"` or `--worktree` when editing code in parallel).
3. Integrate both streams and run end-to-end verification on the combined result.

### D. `CRAFT` — RHPI Mode (`Research → Harness → Plan → Implement`, see `docs/RHPI.md`)

For creative, visual, brand, and product-craft tasks, 1-shot prompting stops as soon as output "looks OK", and letting a single model judge its own work triggers self-preference bias. `CRAFT` applies the full 4-step **RHPI** loop across two orthogonal models:

1. **`01 RESEARCH` (Partner):** Study real-world studio/master patterns, geometric/optical rules, and explicit clichés to avoid (`research.md`) before drawing a single pixel.
2. **`02 HARNESS` (Deterministic + Opposite-Model Harsh Critic):**
   - **Deterministic layer** (`benchmarks/visual_harness.py`): pixel fill/span/margin, optical centering, WCAG contrast on light + dark, 16px favicon survival.
   - **Opposite-model 100-pt rubric** (NEVER the author grading itself!): strict scoring with an ambitious bar (`>= 88/100`) and a **held-out test** (e.g., grayscale + squint cohesion check) evaluated ONLY at the end.
3. **`03 PLAN`:** Quick pre-flight checklist (research ready, harness working, target > "good enough", max 3 loop iterations).
4. **`04 IMPLEMENT`:** `Build → Measure with Harness → Opposite-Model Rubric Critique → Surgical Fix` until passing hard gates + target score (always tracking best candidate so quality never regresses), followed by the held-out final check.

*(For quick multi-direction brainstorming where the human wants to choose taste directly, `DIVERGE` generates 2–3 orthogonal concepts in parallel without an AI judge.)*

## 4. Evidence Format & Stop-Rule

- Every material objection or finding must follow:
  `Claim → Evidence → Consequence → Verification`
- **Agreement between both models does not replace independent verification** (running tests, builds, linters, or checking real data).
- **Default budget:** at most **1 independent round + 1 evidence confrontation + 1 fix**.
- If no decisive evidence resolves a dispute within budget, stop debating — present the uncertainty and 2 concrete options with trade-offs to the user.

## 5. User-Facing Response Format

At the top of the response (for Nestra or complex tasks), include a 1-screen summary block — **never** paste raw model-to-model debate transcripts:

```text
RESULT    What was done or what we recommend
EVIDENCE  How it was verified (tests, counterexamples, sources)
RISK      What remains unknown or constrained
DECISION  Whether a user decision is needed (or "None")
```

## 6. Honest Calibration Log & SOLO Shadow Audits (Optional)

After finishing a `SPLIT`, `BLIND`, or `CHALLENGE` task, append 1 anonymous JSON line (**NO** task text and **NO** private project names!) to `~/.nestra/log.jsonl`:

```json
{"ts":"YYYY-MM-DD","domain":"code|arch|strategy|research|writing|debug|other","mode":"CHALLENGE|BLIND|SPLIT|SOLO","lead":"astra|neon","outcome_type":"verified_fix|unverified_change|regression|no_change","verified_by_test":true,"shadow_audit":false,"new_tests_or_rules":2,"extra_minutes":3}
```

**Why `shadow_audit` matters:** Logging only dual-model runs never tells you how many bugs your router *missed* in `SOLO`. Periodically (~10% of non-trivial `SOLO` tasks), run a silent background `CHALLENGE` and log it with `"mode":"SOLO","shadow_audit":true`.

Run `python3 ~/.codex/skills/nestra/scripts/calibrate.py` to inspect **verified fix rates**, **regression rates**, **SOLO false-negative rates**, and **95% Wilson confidence intervals** before adjusting router thresholds.
