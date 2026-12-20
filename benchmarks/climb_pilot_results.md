# Nestra v0.26.0 — Offline Climb Evaluator Baseline & Latency Smoke

- **Measured at:** `2026-12-19T23:19:54Z`
- **Platform:** `darwin` · macOS Seatbelt (`sandbox-exec`) isolated subprocesses
- **Model 3-pair pilot status:** `not_run_offline` (zero fabricated model results; run `compare-pairs` once committed model variants exist)

## 1. Routing Profile Baseline (`routing` — Nestra PL/EN deterministic pure routing)

- **Base commit:** `90c9a11b94cd4dac2fec6b0610cb7fdb2b15fec9`
- **Evaluator SHA-256:** `8fe210947caba4eea9b7bf1b962cb9e5a0890c070b4c0d48c384179964a53a66`
- **Target / Min delta:** `98.0%` / `+2.0%` (`fixed_baseline`)

| Split | Accuracy | PL | EN | Safety Guards | Elapsed |
|---|---:|---:|---:|---|---:|
| Dev (`50` cases) | **80.0%** (40/50) | 80.0% (20/25) | 80.0% (20/25) | PASS (100%) | 0.334 s |
| Holdout (`50` cases, disjoint families) | **80.0%** (40/50) | 80.0% (20/25) | 80.0% (20/25) | PASS (100%) | 0.316 s |

- **Pre-start measurability check:** `PASS` (resolution `2.0 pp/case`, headroom `18.0 pp` >= `2.0 pp`, safety guards 100%).

## 2. Latency Profile Smoke (`latency` — Disposable Git Fixtures, `paired_ab`)

- **Calibration baseline (5 samples, 1 warmup):** median `40.893 ms`, min `38.955 ms`, max `42.709 ms`, IQR `0.538 ms`, MAD `0.325 ms`, noise floor `1.076 ms`.
- **Paired A/B (`baseline` vs `optimized`, 5 alternating pairs):** outcome **`kept`**, baseline median `40.195 ms` → candidate median `5.468 ms`, median gain **`+35.186 ms`** (`5/5` pair wins, threshold `5.0 ms`).
- **Paired A/B (`baseline` vs `incomplete` dropping 12 items):** outcome **`guard`**, `passed=False`, recorded fast score `4.41 ms`, guard failures: `field_mismatch:list_dev_1:count, incomplete_items:list_dev_1:got=168:want=180`.
- **Holdout verification:** baseline `55.465 ms` (`passed=True`), optimized `5.631 ms` (`passed=True`), incomplete `11.486 ms` (`passed=False`).
- **CLI runner smoke (`python_cli`):** optimized sample `357.03 ms` (`passed=True`).
- **All latency smoke assertions passed:** `True`

## 3. Running the 3-Pair Committed Model Comparison

```bash
python3 benchmarks/climb_pilot.py compare-pairs \
  --repo . \
  --manifest /path/to/committed_3pairs.json \
  --out /path/to/pilot_comparison.json
```
