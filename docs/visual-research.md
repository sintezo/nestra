# Visual & Brand Research

Use this workflow for a new product upgrade or a brand redesign. Start with a
validated `baseline.json` containing findings and `journey_structure`. Keep source
captures in `evidence/` and your own rendered alternatives in `prototypes/`.
Keep private captures outside version control.

## 1. Collect and inspect source material

Choose references relevant to the user's task. For a review queue, for example,
compare how the [GitHub notifications inbox](https://docs.github.com/en/subscriptions-and-notifications/how-tos/viewing-and-triaging-notifications/managing-notifications-from-your-inbox)
organizes items with how the [VS Code Test Explorer](https://code.visualstudio.com/docs/debugtest/testing)
keeps a selection visible beside its details. Save the two captures locally before running these commands.

```bash
nestra product inspect-evidence --evidence-dir evidence --all
nestra product init-research --baseline baseline.json --evidence-dir evidence \
  --reference 'github=github.png=https://docs.github.com/en/subscriptions-and-notifications/how-tos/viewing-and-triaging-notifications/managing-notifications-from-your-inbox' \
  --reference 'editor=editor.png=https://code.visualstudio.com/docs/debugtest/testing' \
  --out research.json
```

Include `--subject-url` for a public product to exclude its own domain. Set
`--captured-at` to the actual UTC capture time for older files. The default is
the current time. Use images or PDFs from at least two distinct external domains.
HTML can supplement them. The file limit is 50 MiB per file. Raster images must
be at least 64 × 64. Use relative paths without symlinks.

## 2. Analyze before prototyping

Edit the generated `research.json` (schema 2). Replace every TODO and check the
suggested `finding_ids` against the baseline. For each source, describe hierarchy,
navigation, interaction, state transitions, type roles, weights, spacing, surfaces,
borders and theme behavior. Distinguish observed details from hypotheses. Explain
what to adopt and reject. For example, keep the selected request beside the diff,
and drop the separate history tab because it hides the current decision.

In `vision`, describe the user decision, which existing structure to remove and
what domain object the user manipulates. Give a keyboard or single-pointer
alternative to dragging. In `anti_slop_gate`, name at least three clichés,
commit to specific typography, materials and an interaction, and write at least
two distinct checks. A useful check replaces a row of decorative totals with
the next pending request and verifies it is visible without scrolling.

```bash
nestra product pre-prototype-gate --baseline baseline.json \
  --research research.json --evidence-dir evidence --out gate.json
```

Proceed only on exit 0 and `status: PASS`. Carry the baseline ID and hashes from
this report to the next documents. To limit the age of the declared captures,
pass the same `--max-evidence-age-days 30` to this and all later checks.

## 3. Render and compare two directions

Create `target.json` (schema 3) with the report's `research_sha256` and
`evidence_manifest_sha256`. Cite at least two domains via
`reference_patterns[].reference_id`. Include `visual_system.materials`, carry
all banned clichés into `anti_patterns_banned` and add one `anti_slop_compliance`
entry per check with `check_id`, `how_addressed` and `prototype_evidence`.

Each entry in `direction_prototypes` needs a unique rendered `frame_path`
relative to the prototype directory and a lowercase `frame_sha256`.
Use `inspect-evidence` on that directory to obtain the hashes. Reusing the
bytes of a source capture fails validation. Supply different journey structures.
Each must change at least two of five projections, including navigation, steps
or primary object. Include light and dark contrast pairs, accessible controls,
data sources, fallbacks and a behavior test. Explain which direction you chose.

```bash
inputs=(--baseline baseline.json --research research.json --evidence-dir evidence
        --prototype-dir prototypes --target target.json --require-verified-research)
nestra product validate-target "${inputs[@]}"
python3 - <<'PY'
import hashlib, json
with open("target.json", encoding="utf-8") as file:
    payload = json.dumps(json.load(file), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
print(hashlib.sha256(payload.encode()).hexdigest())
PY
```

## 4. Compile the roadmap

Use the printed canonical hash as `target_sha256` in `roadmap.json` (schema 2).
Copy the baseline ID, baseline hash, research hash and manifest hash from the
report. Use a check command appropriate for the project. In the same Bash session run

```bash
nestra product validate-roadmap "${inputs[@]}" --roadmap roadmap.json
nestra product compile-plan "${inputs[@]}" --roadmap roadmap.json \
  --goal 'Compare changed fields while keeping the review queue visible' \
  --default-check '["python3","-m","unittest","discover","-s","tests"]' --out plan.json
```

The plan records all hashes under `product_upgrade`. Milestones carry design
constraints and the Morning Digest displays research and evidence hash prefixes.
Compilation leaves approval and execution to the existing owner workflow.
See [the runnable test fixture](../tests/test_nestra_research_evidence.py) for
complete example documents.

## Scope and compatibility

Validation runs offline. It checks paths, format markers, sizes, declared data
and SHA-256 against local bytes. It uses a domain suffix heuristic and limited
format checks. It cannot authenticate source URLs, capture times or the visual
claims made about a file. Inspect the sources and compare the rendered directions
before accepting an aesthetic change.

Existing validators and Python callers can still read older documents.
The CLI requires verified research by default for `compile-plan`. Use
`--legacy` only to reproduce an archived schema 1 roadmap. New artifacts
cannot be mixed with a legacy chain.
