<!-- nestra:start -->
# Nestra — Dual-Model Collaboration Protocol

Model-agnostic `lead / partner` collaboration protocol (default flagship preset: **Gemini 4 Neon High + GPT-6.3 Astra High**).

**Anti-recursion (CRITICAL):** If you are running as a subagent / delegated child run (or `NESTRA_DEPTH >= 1`), ALWAYS work **SOLO** and never invoke the partner unless the delegated task explicitly instructs you to.

## Routing Contract (top-level threads)
For every non-trivial task, evaluate 4 dimensions: **openness**, **stakes**, **verifiability**, and **decomposability**.

- **Default to `SOLO`:** Routine tasks, local edits, and pure visual/UI styling or SVG generation stay single-model (7 blind benchmarks proved dual-model visuals are 2–3× slower for statistical noise).
- **Empirical role preference:** **GPT-6.3 Astra High** is the default **builder / executor**; **Gemini 4 Neon High** is the default **adversarial security/logic critic & broad product/ecosystem synthesizer**.
- **When to invoke the partner** (`delegate_task` in T3 Code, `~/.codex/skills/nestra/scripts/run_neon.py` via `agy` from Codex, or `~/.gemini/config/skills/nestra/scripts/run_astra.py` via `codex exec` from Antigravity): only when an independent second model adds real value — then load the **`nestra`** skill and select a mode:
  - **`CHALLENGE`** *(flagship for code, logic, math, security, concurrency, migrations)* — an artifact/plan/code already exists + hidden-bug risk is high. Partner runs blind (optionally with `--verify-worktree` and `--lens security|logic|concurrency|api|perf`) to hunt physically verified counterexamples.
  - **`NEGOTIATE`** *(flagship for open-ended strategy, product roadmaps & architecture — zero supervisor)* — eliminates Synthesizer Capture via symmetric Round 0 (blind openings) → Round 1 (`ADOPT` / `DEFEND` / `VETO` / `COUNTER-OFFER`) → Round 2 (unified deliverable + mutual `SIGN_OFF: APPROVE|VETO` gate; hard stop-rule after Round 2 escalates unresolved trade-offs to the human).
  - **`BLIND`** — lightweight independent second perspective for audits/analysis where full negotiation is unnecessary.
  - **`SPLIT`** — large scope with cleanly separable modules (parallel worktrees; lead integrates and verifies).
- **One-word user overrides:** `auto` (default), `solo`, `split`, `negotiate`, `blind`, `challenge`, `craft`, `diverge`, `astra`, `neon` — always honor the user's explicit choice.
- **Question Discipline (`v0.4`, always on):** Resolve reversible choices autonomously; ask at most **1 consolidated round** only when `>= 2` plausible interpretations lead to materially different, hard-to-reverse products (`0` questions on clear prompts).
- **Targeted Intent Fidelity (`v0.4`, opt-in):** For logic, backend/CLI tools, business/admin workflows, multi-session resumes, or `CHALLENGE` reviews, optionally anchor work in one minimal 4-field `intent.json` (`outcome`, `requirements[]` with `id/text/source/acceptance_check`, `non_goals[]`, `assumptions[]`) treated as a **commitment floor, never a creative ceiling** (skip `intent.json` in `SOLO` on pure visual, UX-driven, or game tasks). Reload `intent.json` across resumes; neither implementation difficulty nor `source: inferred` justifies weakening `user|context` requirements; pass `--intent-file` + `--raw-prompt-file` into `CHALLENGE` when `CHALLENGE` runs. Hard contract locking stays deferred (`0/13` pilot erosion).
- **Working Delivery (`v0.5`, works natively in `SOLO`):** Before handing off an executable web app or CLI, finish a complete runnable artifact first, snapshot it for rollback, and run 1 task-specific runtime acceptance probe (`action -> observable outcome`) via `verify_delivery.py` inside a shared `30s` OS-enforced budget (max 1 fix + 1 retest). Never claim `PASS` from static syntax alone (`UNVERIFIED` when runtime cannot execute); put the launch link/command first + 1 plain sentence of what was verified.
- **Evidence hygiene:** Preserve blind independence on first passes; resolve disputes with evidence (`Claim → Evidence → Consequence → Verification`); max 2 negotiation rounds or 1 challenge confrontation + 1 fix; when a non-trivial approach, pilot, benchmark, or architectural path fails a verification gate or hits a dead end, explicitly offer a fresh dual-model `NEGOTIATE` brainstorm from first principles in `DECISION` (requires explicit user approval; never on minor local `SOLO` bugfixes); turn repeatable bugs into regression tests or rules; never claim a partner review ran if it exited non-zero (e.g., quota `75`, timeout `124`, recursion guard `78`).
- **Top-of-response summary (for Nestra or complex tasks):** Provide a concise 1-screen `RESULT / EVIDENCE / RISK / DECISION` block without raw model-to-model debate transcripts.
<!-- nestra:end -->
