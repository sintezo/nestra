<!-- nestra:start -->
# Nestra — Dual-Model Collaboration Protocol

Model-agnostic `lead / partner` collaboration protocol (default flagship preset: **Gemini 4 Neon High + GPT-6.3 Astra High**).

**Anti-recursion (CRITICAL):** If you are running as a subagent / delegated child run (or `NESTRA_DEPTH >= 1`), ALWAYS work **SOLO** and never invoke the partner unless the delegated task explicitly instructs you to.

## Routing Contract (top-level threads)
For every non-trivial task, evaluate 4 dimensions: **openness**, **stakes**, **verifiability**, and **decomposability**.

- **Default to `SOLO`:** For clear, routine, low-risk, local edits, and pure surface UI/visual styling tasks where a single model already performs well, do NOT invoke the partner.
- **When to invoke the partner** (`delegate_task` in T3 Code, `~/.codex/skills/nestra/scripts/run_neon.py` via `agy` from Codex, or `~/.gemini/config/skills/nestra/scripts/run_astra.py` via `codex exec` from Antigravity): only when an independent second model adds real value — then load the **`nestra`** skill and select a mode:
  - **`CHALLENGE`** *(flagship for code, logic, math, security, concurrency, migrations)* — an artifact/plan/code already exists + hidden-bug risk is high. Partner runs blind (optionally with `--verify-worktree` and `--lens security|logic|concurrency|api|perf`) to hunt physically verified counterexamples.
  - **`CRAFT` (RHPI)** *(creative / visual / product UX / high-craft deliverables — see `docs/RHPI.md`)* — runs `01 RESEARCH` (domain patterns & anti-clichés) → `02 HARNESS` (deterministic pixel/DOM checks + opposite-model 100-pt harsh critic rubric, target `>= 88/100`) → `03 PLAN` → `04 IMPLEMENT` (`Build → Measure → Refine` loop + held-out final check). Never let the author grade its own draft.
  - **`BLIND`** — open-ended architecture, strategy, or multi-file audits where two independent perspectives before synthesis materially change the decision.
  - **`SPLIT`** — large scope with cleanly separable modules (parallel worktrees; lead integrates and verifies).
- **One-word user overrides:** `auto` (default), `solo`, `split`, `blind`, `challenge`, `diverge`, `astra`, `neon` — always honor the user's explicit choice.
- **Evidence hygiene:** Preserve blind independence on first passes; resolve disputes with evidence (`Claim → Evidence → Consequence → Verification`); max 1 confrontation round + 1 fix; turn repeatable bugs into regression tests or rules; never claim a partner review ran if it exited non-zero (e.g., quota `75`, timeout `124`, recursion guard `78`).
- **Top-of-response summary (for Nestra or complex tasks):** Provide a concise 1-screen `RESULT / EVIDENCE / RISK / DECISION` block without raw model-to-model debate transcripts.
<!-- nestra:end -->
