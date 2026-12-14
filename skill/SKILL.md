---
name: nestra
description: >-
  Nestra — project-agnostic dual-model collaboration protocol for Gemini 4 Neon (High)
  and GPT-6.3 Astra (High) across T3 Code, ChatGPT Desktop Codex / codex CLI, and Antigravity CLI (agy).
  ALWAYS consider for non-trivial top-level tasks and ACTIVATE whenever:
  (1) the user specifies a mode or lead override (split, blind, challenge, astra, neon),
  (2) stakes or hidden-bug risk are high on code, plans, or audits (CHALLENGE),
  (3) the problem is open-ended architecture, strategy, design, or decision-making where an independent second view helps (BLIND),
  or (4) a large, cleanly divisible scope benefits from parallel execution (SPLIT).
  Skip for simple or routine tasks (SOLO). NEVER activate inside a delegated child run unless explicitly instructed.
---

# Nestra — Neon High + Astra High Collaboration Protocol

Nestra (**Ne**on + A**stra**) pairs two distinct reasoning models on demand without heavyweight orchestration or endless AI debates. Most tasks stay `SOLO`. When stakes, uncertainty, or scope justify a second independent brain, Nestra routes the work into `CHALLENGE`, `BLIND`, or `SPLIT` with strict blind-isolation and evidence-first stop rules.

## 0. Anti-Recursion Rule (CRITICAL)

If you are running as a subagent or delegated child run, **DO NOT load this skill and DO NOT invoke the partner** — complete your assigned scope strictly `SOLO`.

## 1. Router (Decision Order)

Score every non-trivial top-level task across 4 axes: **openness**, **stakes**, **verifiability**, and **decomposability**.

```text
1. Did the user specify a mode (solo / split / blind / challenge) or lead (astra / neon)?
   → Honor that exact choice.
2. Are stakes or the cost of a hidden mistake high?
   → Existing solution / plan / code → CHALLENGE
   → Open-ended problem              → BLIND (+ optional CHALLENGE on critical assumptions)
3. Could an independent second perspective materially change the answer or decision?
   → BLIND
4. Would an independent split genuinely reduce wall-clock time on separable parts?
   → SPLIT
5. Everything else (routine work, clear goal, small local edit, covered by existing tests)
   → SOLO (do NOT invoke the partner!)
```

Do **not** invoke the partner when both models are missing the same external fact or data — gather the missing ground truth first.

## 2. Partner Execution Backends

Use whichever backend matches your current runtime.

### 2A. T3 Code (`delegate_task` available)

Call `orchestrator_capabilities` once per thread before the first `delegate_task`.

- **When you are Neon (Antigravity) invoking Astra:**
  ```json
  {
    "providerInstanceId": "codex",
    "model": "gpt-6.3-astra",
    "options": { "reasoningEffort": "high" }
  }
  ```
- **When you are Astra (Codex) invoking Neon:**
  ```json
  {
    "providerInstanceId": "antigravity",
    "model": "gemini-4-neon",
    "options": { "thought_level": "high" }
  }
  ```
- Whenever the partner will modify code in parallel with you (`SPLIT` or code-editing `BLIND`), set `isolation: "worktree"`. For read-only audits, strategy, and `CHALLENGE` reviews, use the default `isolation: "shared"`.
- If the user forced a lead other than your current model (`astra` while you are Neon, or `neon` while you are Astra), delegate primary execution to that model (and serve as the partner in dual-model modes).

### 2B. ChatGPT Desktop Codex / `codex` CLI (no `delegate_task`)

Invoke Gemini 4 Neon (High) via the bundled Antigravity CLI (`agy`) bridge:

```bash
python3 ~/.codex/skills/nestra/scripts/run_neon.py \
  --workspace "$PWD" \
  --nestra-mode CHALLENGE \
  --mode read-only \
  --task "Partner brief for Neon"
```

- For multi-line briefs (plans, diffs, specs), write to a temp file and pass `--task-file /tmp/nestra-brief.md` (or `--task-file -` to pipe stdin).
- `--mode read-only` (default, `agy --mode plan --sandbox`) for `BLIND`, strategy, audits, and read-only `CHALLENGE`.
- `--mode auto` (`agy --mode auto --sandbox`) only when Neon must run verification commands/tests or edit files in `SPLIT`. Enforce one writer per checkout (use a separate `git worktree` for parallel edits).
- Default model is `gemini-4-neon-high` (override with `--model` or `NESTRA_NEON_MODEL`). The script prepends the anti-recursion preamble automatically and streams progress.
- Wait for process exit; a non-zero exit code means no partner result was produced (never claim a review happened if the command failed).

### 2C. Antigravity CLI / IDE (`agy`, no `delegate_task`)

Invoke GPT-6.3 Astra (High) via the bundled Codex CLI (`codex exec`) bridge:

```bash
python3 ~/.gemini/config/skills/nestra/scripts/run_astra.py \
  --workspace "$PWD" \
  --nestra-mode CHALLENGE \
  --mode read-only \
  --task "Partner brief for Astra"
```

- Use `--task-file /tmp/nestra-brief.md` (or `--task-file -`) for larger briefs.
- `--mode read-only` (default, `codex exec -s read-only`) for reviews, audits, and `BLIND` analysis.
- `--mode auto` (`codex exec -s workspace-write`) when Astra needs to run tests or edit files. Add `--worktree` for parallel code edits in `SPLIT`.
- Default model is `gpt-6.3-astra` at `high` reasoning effort (override via `--model`/`NESTRA_ASTRA_MODEL` and `--effort`/`NESTRA_ASTRA_EFFORT`). Runs with `--ephemeral` so partner runs do not clutter interactive Codex history.

## 3. Isolation Rules & Mode Playbooks

### A. `CHALLENGE` (Highest ROI — Counterexample Hunting)

1. The author builds the solution and runs their own verification.
2. The partner receives **only the requirements/spec + the finished artifact (code, diff, plan, or document)** — **NO** author self-assessment and **NO** hints about where to look.
3. Partner mission: find and **physically verify** (by running a test, reproducing a failure, computing a counterexample, citing a source, or tracing a concrete failure path) defects that break the solution or missed consequences. No hand-waving or "just in case" nitpicks.
4. The author responds with evidence only, fixes confirmed defects, and **locks in every repeatable failure mode** (regression test or guardrail rule).

### B. `BLIND` (Open Decisions, Architecture, Strategy, Multi-File Audits)

1. **First**, write down your own full position or draft (internally or on disk) before seeing the partner's output.
2. In parallel, send the partner **only the clean fact packet and requirements** — strip out your own hypotheses and conclusions.
3. Only after both independent outputs are ready, diff the two — paying special attention to unique risks or options spotted by only one model.
4. If the models disagree: at most 1 round of evidence confrontation.

### C. `SPLIT` (Large, Cleanly Divisible Scope)

1. Define an explicit interface contract (file ownership boundaries, API/type contracts, acceptance criteria).
2. Delegate the disjoint slice to the partner (with `isolation: "worktree"` or `--worktree` when editing code in parallel).
3. Integrate both streams and run end-to-end verification on the combined result.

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

## 6. Lightweight Calibration Log (Optional, Background)

After finishing a `SPLIT`, `BLIND`, or `CHALLENGE` task (and optionally on manual review), append 1 anonymous JSON line (**NO** task text and **NO** private project names!) to `~/.nestra/log.jsonl`:

```json
{"ts":"YYYY-MM-DD","domain":"code|arch|strategy|research|writing|debug|other","mode":"CHALLENGE|BLIND|SPLIT|SOLO","lead":"astra|neon","partner_changed_outcome":true,"new_tests_or_rules":2,"extra_minutes":3}
```

Every ~20–30 entries, run `python3 ~/.codex/skills/nestra/scripts/calibrate.py` (or `~/.gemini/config/skills/nestra/scripts/calibrate.py`) to inspect the partner hit rate (`partner_changed_outcome`) and tune router thresholds.
