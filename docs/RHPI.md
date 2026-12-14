# RHPI Methodology in Nestra (`Research → Harness → Plan → Implement`)

> *"Research saves compute. The harness shapes the output. The plan checks readiness. Implementation iterates against the harness — never stopping just because something 'looks OK'."*

## Why RHPI + Dual-Model Nestra?

Unstructured AI agents fail in three predictable ways:
1. **Reinventing from scratch** — skipping research and paying time/tokens to re-discover dead ends others already solved.
2. **Working by eye ("looks fine")** — no measurable criteria means every retry is a blind guess.
3. **Stopping too early (and self-preference bias)** — when the *same* model builds an artifact and grades its own rubric, it rationalizes flaws and congratulates itself prematurely.

**Nestra solves the single-model RHPI blind spot** by pairing deterministic harnesses with an **opposite-model harsh critic** (Lead implements; Partner researches and grades blind against an ambitious rubric).

---

## The 4 Steps (Always in Order)

### 01. `RESEARCH` — Borrow What Others Already Paid to Learn

Before writing code or drawing a single pixel, investigate how top practitioners, studios, or engineering teams solved the problem class:
- What structural patterns, invariants, or visual grammars consistently work?
- What fails in production or collapses into generic clichés?
- Where is the concrete opportunity / differentiation gap?

**Done when:** You have a concise, cited `research.md` with actionable principles and an explicit **anti-cliché / anti-pattern list** — not vague adjectives.

**Reusable prompt:**
```text
Before building anything, run focused RESEARCH: how have the best teams/studios solved [problem]?
What concrete patterns work, what fails or turns into generic cliché, and where is our sharpest opportunity?
Cite concrete references/examples and distill 5–7 actionable design or engineering rules.
```

---

### 02. `HARNESS` — Build the Formwork Before Pouring Concrete

The harness is the **most important step**. It gives work objective shape *before* implementation starts and works across every domain:

| Domain | Deterministic Layer (Code / Scripts) | Independent Critic Layer (Opposite Model) | Held-Out Test (Evaluated Only at the End) |
| :--- | :--- | :--- | :--- |
| **Code & Security** | Unit, concurrency, fuzz, and property tests; latency/memory checks | Blind `CHALLENGE` counterexample hunting (`--lens security\|logic\|concurrency`, `--verify-worktree`) | Hidden edge-case / regression test suite unseen during edits |
| **Visual / Brand (SVG)** | `benchmarks/visual_harness.py`: valid XML, pixel fill ratio, optical centering, WCAG contrast on light + dark, 16px favicon survival | Blind 100-point rubric scored by the **opposite model** inspecting rendered PNGs (target **≥ 88/100**) | Grayscale / 3-pass box-blur "squint test" cohesion check |
| **Web UI / Micro-Apps** | Headless Playwright render (Desktop + Mobile 390px), zero console errors, zero overflow, DOM interaction checks | Opposite-model visual + domain-math `CHALLENGE` inspecting rendered screenshots | Unseen viewport sizes & extreme boundary slider inputs |
| **Strategy / Proposals** | Hard constraint checklist (budget, timeline, team size, required sections) | Opposite-model adversarial rubric + counterexample audit | Sanity-check control questions with known ground truth |

**Two critical harness rules:**
1. **Set the bar above "good enough":** If an agent hits 100% on attempt 1, the harness is saturated and stops driving quality upward.
2. **Hold back a final test:** Keep part of the evaluation unseen during the iteration loop so you verify genuine quality rather than overfitting to the metric.

---

### 03. `PLAN` — A Pre-Flight Checklist, Not a Novel

Keep planning short and verifiable. Do not start `IMPLEMENT` until every box is checked:
- [ ] Research brief (`research.md`) completed with concrete principles & anti-clichés
- [ ] Deterministic harness built and confirmed working (returns numbers / pass-fail)
- [ ] Ambitious target set (e.g., `0` hard harness failures + `≥ 88/100` independent rubric score)
- [ ] Held-out final check defined
- [ ] Explicit iteration budget set (default: max **3** `Build → Measure → Refine` loops)

---

### 04. `IMPLEMENT` — Iterate Against the Harness

Run a bounded autonomous quality loop:

```text
Draft / Change  →  Deterministic Harness  →  Opposite-Model Harsh Critic (Rubric)  →  Surgical Fix
       ▲                                                                                    │
       └──────────────────────── repeat until target met or budget hit ─────────────────────┘
                                              │
                                              ▼
                                    Held-Out Final Test
```

- Always track the **best-scoring candidate** across iterations so a late tweak can never cause a silent regression.
- Stop as soon as the ambitious target is met (or the iteration budget expires — then report exact scores and remaining tradeoffs).

---

## Using RHPI in Nestra Arena

Test RHPI (`craft` lane) blind against single-model baselines:

```bash
python3 benchmarks/arena.py \
  --task 05-rhpi-brand \
  --lanes neon,astra,craft
```

Open the generated `arena.html`, vote blind, and inspect the full `RESEARCH → HARNESS → RUBRIC SCORES → HELD-OUT` trace after revealing models.
