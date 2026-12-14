# Nestra

**Nestra** (**Ne**on + A**stra**) is a lightweight, project-agnostic dual-model collaboration protocol for **Gemini 4 Neon (High)** and **GPT-6.3 Astra (High)**.

It is not a heavyweight agent framework or a noisy multi-agent chatroom. It is a single skill ([`SKILL.md`](skill/SKILL.md)), a concise routing contract ([`AGENTS.snippet.md`](agents/AGENTS.snippet.md)), and two zero-dependency Python CLI bridges ([`run_neon.py`](skill/scripts/run_neon.py) & [`run_astra.py`](skill/scripts/run_astra.py)) that work across:

- **T3 Code** (native bidirectional delegation via `delegate_task`)
- **ChatGPT Desktop Codex / `codex` CLI** (Astra invoking Neon via `agy`)
- **Antigravity CLI / IDE (`agy`)** (Neon invoking Astra via `codex exec`)

---

## Why Nestra?

Running two frontier models blindly on every prompt wastes time and tokens — and letting them read each other's drafts causes confirmation bias and sycophantic agreement.

Nestra solves this with four rules:

1. **`SOLO` by default** — routine tasks, small local edits, and well-tested changes stay single-model with zero overhead.
2. **Blind isolation** — in `CHALLENGE` and `BLIND`, the partner never sees the author's self-assessment or hypotheses before forming its own judgment.
3. **Evidence over consensus** — every finding follows `Claim → Evidence → Consequence → Verification`. Two models agreeing does **not** replace running tests or checking real data.
4. **Hard stop-rule** — at most **1 independent round + 1 evidence confrontation + 1 fix**. No infinite back-and-forth, and no raw debate transcripts dumped in your chat.

---

## Routing Flow

```mermaid
flowchart TD
    Start["Top-level task"] --> Sub{"Running as delegated child?"}
    Sub -- "Yes" --> Solo["SOLO (anti-recursion)"]
    Sub -- "No" --> Override{"User override? (solo/challenge/blind/split/astra/neon)"}
    Override -- "Yes" --> Honor["Honor exact user choice"]
    Override -- "No" --> Stakes{"High stakes or hidden-bug risk?"}
    Stakes -- "Existing code/plan" --> Challenge["CHALLENGE (counterexample hunting)"]
    Stakes -- "Open-ended problem" --> Blind["BLIND (independent first passes)"]
    Stakes -- "No" --> Second{"Independent 2nd view changes decision?"}
    Second -- "Yes" --> Blind
    Second -- "No" --> Divisible{"Cleanly divisible large scope?"}
    Divisible -- "Yes" --> Split["SPLIT (parallel worktrees + integration)"]
    Divisible -- "No" --> Solo
```

---

## Collaboration Modes

| Mode | When it triggers | How it works |
| :--- | :--- | :--- |
| **`SOLO`** | Clear, routine, low-risk, or local tasks | Single model executes directly. No partner overhead. |
| **`CHALLENGE`** | Existing code, diff, plan, or audit with high stakes / hidden-bug risk | Partner receives **only** requirements + finished artifact (no author commentary) and hunts for physically verified counterexamples. Confirmed bugs become regression tests or rules. |
| **`BLIND`** | Open-ended architecture, strategy, design, or multi-file audits | Lead writes its full position first while the partner receives **only** the raw fact packet. Only after both finish are differences compared and resolved with evidence. |
| **`SPLIT`** | Large scope with cleanly separable modules/files | Lead defines explicit interfaces and ownership boundaries, delegates a disjoint slice (using isolated Git worktrees for parallel edits), integrates both streams, and runs final verification. |

### One-Word User Overrides

Drop any of these words into your prompt to override automatic routing:

- `auto` — default Nestra router
- `solo` — force single-model execution
- `challenge` — build and run a blind counterexample review with the opposite model
- `blind` — run independent dual-model analysis before comparing
- `split` — partition work across both models in parallel
- `astra` / `neon` — force which model leads the task

### Clean 1-Screen Output

For dual-model or complex tasks, Nestra puts a compact summary at the top of the response instead of raw model transcripts:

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
  - **T3 Code** configured with both Codex (`gpt-6.3-astra`) and Antigravity (`gemini-4-neon`) providers, **and/or**
  - **`codex` CLI** (authenticated) + **`agy` CLI** (Antigravity CLI, authenticated)

### Install

```bash
git clone https://github.com/sintezo/nestra.git
cd nestra
./install.sh
```

What `./install.sh` does (safely and idempotently):

1. Installs `SKILL.md` and `scripts/{run_neon.py, run_astra.py, calibrate.py}` into:
   - `~/.codex/skills/nestra/`
   - `~/.gemini/config/skills/nestra/`
2. Inserts or updates the `<!-- nestra:start --> ... <!-- nestra:end -->` routing block in:
   - `~/.codex/AGENTS.md`
   - `~/.gemini/config/AGENTS.md`
   *(Automatically creates timestamped `.bak` backups before editing any existing file.)*
3. Creates `~/.nestra/` for the optional anonymous calibration log.

#### Installer Options

```bash
./install.sh --dry-run                 # Preview changes without touching disk
./install.sh --target codex            # Install only for Codex (~/.codex)
./install.sh --target antigravity      # Install only for Antigravity (~/.gemini/config)
./install.sh --no-agents-md            # Install skill & scripts only; skip AGENTS.md
./install.sh --uninstall               # Cleanly remove skill files & AGENTS.md block
```

> **T3 Code tip:** T3 Code automatically discovers skills from `~/.codex/skills/` (Codex) and `~/.gemini/config/skills/` (Antigravity, when linked to your Antigravity profile). Start a fresh thread after installing.

---

## Direct CLI Bridge Usage

You can also invoke either partner directly from your terminal or CI/scripts. Both wrappers automatically prepend the anti-recursion preamble, enforce sandboxing, and stream live tool progress.

### Call Gemini 4 Neon (High) from Codex / Shell

```bash
python3 ~/.codex/skills/nestra/scripts/run_neon.py \
  --workspace "$PWD" \
  --nestra-mode CHALLENGE \
  --mode read-only \
  --task "Review git diff HEAD~1 for race conditions and verify any finding with a concrete trigger."
```

For multi-line specs or diffs, pass `--task-file /tmp/brief.md` or pipe via stdin (`--task-file -`).

### Call GPT-6.3 Astra (High) from Antigravity / Shell

```bash
python3 ~/.gemini/config/skills/nestra/scripts/run_astra.py \
  --workspace "$PWD" \
  --nestra-mode CHALLENGE \
  --mode read-only \
  --task "Audit src/auth/ for token replay bugs and prove any issue with a test case."
```

Pass `--mode auto` only when the partner needs to run tests or modify files (`--worktree` adds an isolated Git worktree for `codex exec`).

---

## Nestra Arena (Blind Human Benchmark & Raw Mode)

Don't guess whether dual-model collaboration is worth the latency — test it **blind** on visual and engineering tasks:

```bash
# Run any ad-hoc prompt "raw" across Neon SOLO, Astra SOLO, Nestra CHALLENGE, and Nestra BLIND:
python3 benchmarks/arena.py \
  --prompt "Design a minimalist geometric SVG logo (viewBox 0 0 256 256, 2 colors, legible at 16px) for a specialty coffee roastery." \
  --artifact svg \
  --lanes neon,astra,challenge,blind

# Or run a Golden Suite task (SVG logo, interactive HTML micro-app, or code trap with hidden tests):
python3 benchmarks/arena.py --list-tasks
python3 benchmarks/arena.py --task 01-svg-logo
```

`arena.py` shuffles outputs into randomized **Candidate A / B / C / D** cards (hiding model names and timings), renders a self-contained blind-voting **`arena.html`** (Light/Dark/16px favicon strips for SVGs, live Desktop/Mobile sandboxed iframes for HTML, hidden test counts for Code), and supports **Visual Screenshot-in-the-Loop `CHALLENGE`** so the blind reviewer inspects rendered PNG pixels before critiquing. Track cumulative Elo and win-rates with `python3 benchmarks/leaderboard.py` — see [`benchmarks/README.md`](benchmarks/README.md).

---

## Calibration Log (Optional)

To measure whether dual-model calls actually pay off in your workflow, Nestra can append one **anonymous** JSON line per dual-model run to `~/.nestra/log.jsonl` (never storing task text or private project names):

```json
{"ts":"2026-12-14","domain":"code","mode":"CHALLENGE","lead":"astra","partner_changed_outcome":true,"new_tests_or_rules":2,"extra_minutes":3}
```

After ~20–30 runs, check your hit rates and get threshold-tuning hints:

```bash
python3 ~/.codex/skills/nestra/scripts/calibrate.py
# or JSON output:
python3 ~/.codex/skills/nestra/scripts/calibrate.py --json
```

---

## Configuration & Overrides

Override default model IDs or binary paths via environment variables or CLI flags:

| Environment Variable | Default | Purpose |
| :--- | :--- | :--- |
| `NESTRA_NEON_MODEL` | `gemini-4-neon-high` | Model ID passed to `agy --model` |
| `NESTRA_ASTRA_MODEL` | `gpt-6.3-astra` | Model ID passed to `codex exec -m` |
| `NESTRA_ASTRA_EFFORT` | `high` | Reasoning effort passed to `codex exec -c model_reasoning_effort=...` |
| `NESTRA_AGY_BIN` | auto-detected `agy` | Explicit path to `agy` binary |
| `NESTRA_CODEX_BIN` | auto-detected `codex` | Explicit path to `codex` binary |

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## Repository Structure

```text
nestra/
├── install.sh                    # Idempotent installer & uninstaller
├── agents/
│   └── AGENTS.snippet.md         # Routing contract injected into AGENTS.md
├── skill/
│   ├── SKILL.md                  # Full Nestra protocol skill
│   └── scripts/
│       ├── run_neon.py           # Codex -> Gemini 4 Neon (High) via agy CLI
│       ├── run_astra.py          # Antigravity -> GPT-6.3 Astra (High) via codex exec
│       └── calibrate.py          # Hit-rate analyzer for ~/.nestra/log.jsonl
├── benchmarks/                   # Blind human evaluation Arena & Golden Suite
│   ├── arena.py                  # Raw & Golden Suite runner (SOLO / CHALLENGE / BLIND)
│   ├── render.py                 # Self-contained blind-voting arena.html generator
│   ├── screenshot.py             # Optional SVG/HTML -> PNG visual challenge renderer
│   ├── leaderboard.py            # Win-rate & pairwise Elo aggregator over votes.jsonl
│   └── tasks/                    # 01-svg-logo, 02-html-microapp, 03-code-trap
├── tests/                        # Unit, installer, and Arena tests (stdlib unittest)
└── LICENSE                       # MIT
```

---

## License

MIT © 2026 [Sintezo](https://github.com/sintezo)
