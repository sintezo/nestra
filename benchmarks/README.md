# Nestra Arena — Blind Human Evaluation & Benchmark Suite

Evaluate **Gemini 4 Neon (SOLO)**, **GPT-6.3 Astra (SOLO)**, **Nestra `CHALLENGE`**, and **Nestra `BLIND`** side-by-side — with **true blind voting** (randomized A/B/C/D candidates, hidden model names & timings until you vote) and optional **Visual Screenshot-in-the-Loop `CHALLENGE`** for SVG and HTML artifacts.

## 1. Test Any Prompt Raw ("Na surowo")

### Visual Logo (SVG)
```bash
python3 benchmarks/arena.py \
  --prompt "Design a minimalist geometric SVG logo (no text, viewBox 0 0 256 256, 2 colors, crisp at 16px favicon) for a specialty coffee roastery called KRAK." \
  --artifact svg \
  --lanes neon,astra,challenge,blind
```

### Interactive UI / Landing Page (HTML)
```bash
python3 benchmarks/arena.py \
  --prompt "Build a single-file interactive SaaS pricing calculator with sliders, dark/light toggle, and responsive layout." \
  --artifact html \
  --lanes neon,astra,challenge,blind
```

### Architecture / Strategy Memo (Markdown)
```bash
python3 benchmarks/arena.py \
  --prompt-file my-architecture-question.md \
  --artifact markdown \
  --lanes neon,astra,challenge,blind
```

## 2. Run the Golden Suite

List built-in tasks:
```bash
python3 benchmarks/arena.py --list-tasks
```

Run a task:
```bash
python3 benchmarks/arena.py --task 01-svg-logo
python3 benchmarks/arena.py --task 02-html-microapp
python3 benchmarks/arena.py --task 03-code-trap
```

Each run writes to `benchmarks/runs/<timestamp>-<slug>/`:
- `arena.html` — self-contained blind-voting Arena page (open directly in any browser)
- `run.json` — full manifest, traces, and telemetry
- `lanes/<lane>/artifact.<ext>` — extracted deliverable per lane

## 3. Vote Blind & Track Leaderboard

1. Open the generated `arena.html` in your browser.
2. Inspect candidates blindly (toggle Light/Dark/Checkerboard + 16px favicon preview for SVGs, Desktop/Mobile live iframes for HTML, hidden test counts for Code).
3. Select your winner, optionally score Craft / Correctness / Originality, and click **Cast Blind Vote & Reveal Models**.
4. Copy the generated JSONL append command to record your vote in `benchmarks/votes.jsonl`, then view the leaderboard:

```bash
python3 benchmarks/leaderboard.py
```

## Visual Screenshot-in-the-Loop `CHALLENGE`

For `svg` and `html` tasks, `arena.py` automatically renders the author's draft to PNG (using `rsvg-convert`, `resvg`, `playwright screenshot`, or macOS `qlmanage` if installed) so the blind `CHALLENGE` reviewer inspects the **actual rendered pixels** in addition to the raw source. Pass `--no-visual-challenge` to disable screenshot rendering.
