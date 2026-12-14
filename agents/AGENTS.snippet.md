<!-- nestra:start -->
# Nestra — Dual-Model Collaboration Protocol (Neon High + Astra High)

**Anti-recursion (CRITICAL):** If you are running as a subagent / delegated child run, ALWAYS work **SOLO** and never invoke the partner unless the delegated task explicitly instructs you to.

## Routing Contract (top-level threads)
For every non-trivial task, evaluate 4 dimensions: **openness**, **stakes**, **verifiability**, and **decomposability**.

- **Default to `SOLO`:** For clear, routine, low-risk, or small local tasks, do NOT invoke the partner.
- **When to invoke the partner** (`delegate_task` in T3 Code, `~/.codex/skills/nestra/scripts/run_neon.py` via `agy` from Codex, or `~/.gemini/config/skills/nestra/scripts/run_astra.py` via `codex exec` from Antigravity): only when an independent second cognitive path adds real value — then load the **`nestra`** skill and select a mode:
  - **`CHALLENGE`** — a solution, plan, or code already exists + high stakes or hidden-bug risk (partner hunts for physically verified counterexamples).
  - **`BLIND`** — open-ended problem, high uncertainty, architecture/strategy/audit (both models work independently without seeing each other's conclusions, then confront evidence).
  - **`SPLIT`** — large scope with cleanly separable parts (parallel execution; lead integrates and runs final verification).
- **Role preferences (reversible):** Astra High is preferred for fast implementation and empirical environment verification; Neon High for broad synthesis, complex system interactions, and security/edge-case analysis. In `CHALLENGE`, the reviewer is always the opposite model.
- **One-word user overrides:** `auto` (default), `solo`, `split`, `blind`, `challenge`, `astra`, `neon` — always honor the user's explicit choice.
- **Evidence hygiene:** Preserve blind independence on first passes; resolve disputes with evidence (`Claim → Evidence → Consequence → Verification`); max 1 confrontation round + 1 fix; turn repeatable bugs into regression tests or rules; never claim a partner review ran if it did not succeed.
- **Top-of-response summary (for Nestra or complex tasks):** Provide a concise 1-screen `RESULT / EVIDENCE / RISK / DECISION` block without raw model-to-model debate transcripts.
<!-- nestra:end -->
