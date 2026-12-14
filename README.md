# Nestra

**Nestra** is a lightweight, project-agnostic **dual-model collaboration protocol** — born from pairing **Gemini 4 Neon (High)** and **GPT-6.3 Astra (High)** (`Ne`on + A`stra`), and designed to stay model-agnostic (`lead / partner`) across model generations.

It is not a heavyweight agent framework or a noisy multi-agent chatroom. It is a single skill ([`SKILL.md`](skill/SKILL.md)), a concise routing contract ([`AGENTS.snippet.md`](agents/AGENTS.snippet.md)), two hardened zero-dependency Python CLI bridges ([`run_neon.py`](skill/scripts/run_neon.py) & [`run_astra.py`](skill/scripts/run_astra.py)), and a blind human evaluation harness ([`benchmarks/`](benchmarks/README.md)) that work across:

- **T3 Code** (native bidirectional delegation via `delegate_task`)
- **ChatGPT Desktop Codex / `codex` CLI** (calling Neon via `agy` over `stdin` NDJSON)
- **Antigravity CLI / IDE (`agy`)** (calling Astra via `codex exec` over `stdin`)

---

## What Benchmarks Actually Proved (Honest Case Study)

Most multi-agent repos claim two models beat one everywhere. We built [**Nestra Arena**](benchmarks/README.md) to test that blind — and the empirical results were sharper and more honest:

- **Where `SOLO` wins:** On pure surface UI/visual polish (`02-html-microapp`), a single model was **2.5× faster** and won blind visual preference — `CHALLENGE` did not make the CSS prettier. Nestra explicitly routes pure UI styling to **`SOLO`**.
- **Where Nestra `CHALLENGE` is unfair-level good:** On **logic, math, security, finance, and concurrency** (`03-code-trap` + the underlying math of `02-html-microapp`), blind adversarial review caught deep production bugs *even inside an already-strong solution*:
  - **BigInt DoS bypass:** Lead bounded `Decimal.adjusted()` to `[-2, 999]` before calling `as_integer_ratio()`; partner proved `"1." + "0"*500_000 + "1"` has `adjusted() == 0` and still allocates `10**500_001`.
  - **Swallowed custom exceptions:** `WebhookError` subclassed `ValueError`, so `except ValueError:` silently erased custom duplicate-key and non-finite-JSON errors.
  - **Whitespace idempotency bypass:** `event_id.strip()` checked emptiness while keying state on unstripped strings (`"evt_1"` vs `"evt_1 "` double-credited).
  - **Self-contradictory UI math:** In the cost simulator, `CHALLENGE` proved Dedicated GPU won every preset (recommending $56k/mo GPUs for an 8 RPS MVP) and caught `"0 ms faster · $351 / mo above API"` when Serverless API compared against itself.

> **Architecture:** **v0.2** hardened the **Adversarial Engineering Core** (`CHALLENGE` with `--lens`, `--verify-worktree`, hard `NESTRA_DEPTH` guards, and honest SOLO shadow-audit calibration). **v0.3** adds **`CRAFT` — the RHPI methodology (`Research → Harness → Plan → Implement`)** documented in [`docs/RHPI.md`](docs/RHPI.md), combining deterministic pixel/geometry harnesses (`benchmarks/visual_harness.py`) with an independent opposite-model 100-point rubric loop and held-out verification.

---

## Core Design Guarantees (v0.2)

1. **`SOLO` by default** — routine tasks, local edits, and pure surface UI styling stay single-model with zero overhead.
2. **Hard recursion guard in code (`NESTRA_DEPTH`)** — not just a prompt request; both CLI bridges enforce `NESTRA_DEPTH < NESTRA_MAX_DEPTH` and exit `78` on nested attempts.
3. **Disposable `--verify-worktree` for `CHALLENGE`** — solves the classic conflict between `read-only` sandboxes and *"physically verify counterexamples"*: mirrors `HEAD` + uncommitted edits into a temporary detached Git worktree so the reviewer can run `pytest` / `cargo test` / repro scripts freely, then deletes the worktree cleanly.
4. **Symmetric `stdin` transport & hard timeouts** — both `run_neon.py` (`agy --input-format stream-json`) and `run_astra.py` (`codex exec -`) stream briefs over `stdin` (no `ARG_MAX` limits, no prompt leaks in `ps`), enforce wrapper-side `killpg` timeouts (`exit 124`), and report quota exhaustion explicitly (`exit 75`).
5. **Honest Calibration v2** — separates `verified_fix` from `unverified_change` and `regression`, supports ~10% random **SOLO shadow audits** (`shadow_audit: true`) to measure router false-negative rate, and computes **95% Wilson confidence intervals** instead of tuning on noisy small samples.

---

## Routing Flow

```mermaid
flowchart TD
    Start["Top-level task"] --> Sub{"Delegated child or NESTRA_DEPTH >= 1?"}
    Sub -- "Yes" --> Solo["SOLO (hard anti-recursion)"]
    Sub -- "No" --> Override{"User override? (solo/challenge/blind/split/astra/neon)"}
    Override -- "Yes" --> Honor["Honor exact user choice"]
    Override -- "No" --> Stakes{"High hidden-bug risk in code/logic/security/math?"}
    Stakes -- "Existing artifact/code" --> Challenge["CHALLENGE (--verify-worktree + --lens)"]
    Stakes -- "Open-ended arch/strategy" --> Blind["BLIND (independent first passes)"]
    Stakes -- "No" --> Second{"Independent 2nd view changes decision?"}
    Second -- "Yes" --> Blind
    Second -- "No" --> Divisible{"Cleanly divisible large scope?"}
    Divisible -- "Yes" --> Split["SPLIT (parallel worktrees + integration)"]
    Divisible -- "No" --> Solo
```

---

## Collaboration Modes

| Mode | Best for | How it works |
| :--- | :--- | :--- |
| **`SOLO`** | Clear, routine, local edits, pure surface UI styling | Single model executes directly. Zero partner overhead. |
| **`CHALLENGE`** | Code, logic, math, security, concurrency, migrations, high-stakes plans | Partner receives **only** requirements + finished artifact (no author commentary), runs in a disposable `--verify-worktree` with an optional `--lens` (`security`, `logic`, `concurrency`, `api`, `perf`), and hunts verified counterexamples. |
| **`CRAFT` (RHPI)** | Creative, visual, brand, product design, high-craft deliverables ([`docs/RHPI.md`](docs/RHPI.md)) | Runs **01 Research** → **02 Harness** (`visual_harness.py` pixel/WCAG/16px gates + opposite-model 100-pt harsh rubric, target `≥ 88/100`) → **03 Plan** → **04 Implement** (up to 3 `Build → Measure → Refine` iterations + held-out squint/grayscale check). |
| **`BLIND`** | Open-ended architecture, strategy, design tradeoffs, multi-file audits | Lead writes its full position first while the partner receives **only** the raw fact packet. Differences are confronted with evidence after both finish. |
| **`SPLIT`** | Large scope with cleanly separable modules/files | Lead defines explicit interfaces and file boundaries, delegates a disjoint slice in an isolated Git worktree, integrates both streams, and runs final verification. |

### One-Word User Overrides

Drop any of these words into your prompt to override automatic routing:
`auto` · `solo` · `challenge` · `craft` · `blind` · `split` · `diverge` · `astra` · `neon`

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

## Nestra Arena (Blind Human Benchmark & Raw Mode)

Don't guess whether dual-model collaboration pays off — test it **blind** on visual and code tasks:

```bash
# Run any ad-hoc prompt "raw" across Neon SOLO, Astra SOLO, Nestra CHALLENGE, and Nestra BLIND:
python3 benchmarks/arena.py \
  --prompt "Design a minimalist geometric SVG logo..." \
  --artifact svg \
  --lanes neon,astra,challenge,blind

# Or run the Golden Suite (SVG logo, interactive HTML micro-app, or code trap with hidden tests):
python3 benchmarks/arena.py --list-tasks
python3 benchmarks/arena.py --task 03-code-trap
```

Track cumulative Elo and win-rates with `python3 benchmarks/leaderboard.py` — see [`benchmarks/README.md`](benchmarks/README.md).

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
│   ├── SKILL.md                  # Full Nestra v0.2 protocol skill
│   └── scripts/
│       ├── nestra_common.py      # Shared recursion guard, lenses, quota detection, disposable worktree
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
