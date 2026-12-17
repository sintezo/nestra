# Visual & Brand Research Evidence Gate

This guide documents Nestra's offline, evidence-verified **Visual & Brand Research** workflow built on top of the v0.18.1 research and 5-projection structural gate in [`skill/scripts/nestra_roadmap.py`](../skill/scripts/nestra_roadmap.py).

## Why This Exists

In v0.18.1, `research.json` (`schema_version: 1`) checked metadata structure, two distinct hostnames, and a 64-hex `artifact_sha256` string, but left substantive gaps:

1. **Unverified artifact hashes**: `artifact_sha256` could be any synthetic 64-hex string without checking actual captured bytes on disk.
2. **Weak external source checks**: subdomains of the same brand (`a.brand.com`, `b.brand.com`), loopback/private IPs, or placeholder domains (`.example`) passed as distinct hostnames.
3. **Incomplete craft deconstruction**: `grammar` covered hierarchy, navigation, interaction, and state transitions, but did not require actionable **typography** and **materials** deconstruction.
4. **No explicit pre-prototype Anti-AI-Slop gate**: banned AI-slop clichés and audit checks were not enforced as a fail-closed gate before generating `target.json` and direction prototypes.
5. **No downgrade protection**: downstream validation could accept legacy v1/v2 shapes without binding captured evidence bytes through `target` → `roadmap` → `plan`.

The verified flow (`research` v2 → `target` v3 → `roadmap` v2 → `plan`) closes these gaps completely **offline**, with **zero arbitrary URL fetching**.

---

## Offline CLI Workflow

All commands live in [`skill/scripts/nestra_roadmap.py`](../skill/scripts/nestra_roadmap.py). Existing `validate-research`, `validate-target`, `validate-roadmap`, and `compile-plan` commands also work when forwarded via `skill/scripts/nestra_baseline.py` (`nestra product <cmd>`).

### Step 1: Capture External Visual References Locally

Capture screenshots, browser snapshots, device captures, design exports, or PDFs of at least **two distinct external public brands/products** into a dedicated local directory (for example, `research_evidence/`). Nestra never fetches URLs over the network; you bring real local files.

Verify captured files offline:

```bash
python3 skill/scripts/nestra_roadmap.py inspect-evidence \
  --evidence-dir research_evidence \
  --all \
  --json
```

Each file is checked for:
- Regular non-symlink path strictly contained within `--evidence-dir` (no `..`, absolute paths, or symlink traversal).
- Non-empty size within safety cap (`1..52,428,800` bytes).
- Format integrity via pure-stdlib byte inspection (`image/png`, `image/jpeg`, `image/webp`, `image/gif`, `image/svg+xml`, `application/pdf`, `text/html`) and matching file extension.
- Minimum raster resolution of `64×64` pixels (blocks `1×1` placeholder pixels), PNG `IHDR`/`IDAT`/`IEND` + `IHDR` CRC verification, SVG XML parsing with `DOCTYPE`/`ENTITY` blocked, and exact SHA-256 computation.

### Step 2: Scaffold `research.json` v2

Generate a `research.json` (`schema_version: 2`) skeleton with real verified `artifact_sha256`, `evidence` metadata, `baseline_sha256`, and `evidence_manifest_sha256`:

```bash
python3 skill/scripts/nestra_roadmap.py init-research \
  --baseline baseline.json \
  --evidence-dir research_evidence \
  --reference linear=linear-inbox.png=https://linear.app/features \
  --reference things=things-editorial.png=https://culturedcode.com/things/ \
  --subject-url https://app.yourproduct.io \
  --capture-method screenshot \
  --out research.json
```

> **Fail-closed by design:** `init-research` populates verified hashes and writes explicit `TODO:` markers into all deconstruction, `anti_slop_gate`, and `vision` fields. The scaffold intentionally **fails** validation and the pre-prototype gate until real deconstruction and Anti-AI-Slop rules are authored.

### Step 3: Author Deconstruction & Anti-AI-Slop Rules, Then Pass Pre-Prototype Gate

Fill in every reference's `grammar` (including structured `typography` and `materials`), `adopt`, `reject`, `anti_slop_gate`, and `vision`. Then run the **Pre-Prototype Gate** *before* creating prototypes or `target.json`:

```bash
python3 skill/scripts/nestra_roadmap.py pre-prototype-gate \
  --research research.json \
  --baseline baseline.json \
  --evidence-dir research_evidence \
  --max-evidence-age-days 30 \
  --json
```

You can also invoke the identical gate through the existing forwarded command:

```bash
python3 skill/scripts/nestra_baseline.py validate-research \
  --research research.json \
  --baseline baseline.json \
  --evidence-dir research_evidence \
  --gate \
  --json
```

On success, the gate outputs a deterministic `PASS` verdict containing `baseline_sha256`, `research_sha256`, `evidence_manifest_sha256`, `distinct_external_sources`, and `verified_references`. Copy `research_sha256` and `evidence_manifest_sha256` into `target.json` (`schema_version: 3`).

### Step 4: Validate `target.json` v3, `roadmap.json` v2, and Compile `plan.json`

```bash
python3 skill/scripts/nestra_roadmap.py validate-target \
  --target target.json \
  --baseline baseline.json \
  --research research.json \
  --evidence-dir research_evidence \
  --prototype-dir prototypes \
  --require-verified-research

python3 skill/scripts/nestra_roadmap.py validate-roadmap \
  --roadmap roadmap.json \
  --target target.json \
  --baseline baseline.json \
  --research research.json \
  --evidence-dir research_evidence \
  --prototype-dir prototypes \
  --require-verified-research

python3 skill/scripts/nestra_roadmap.py compile-plan \
  --baseline baseline.json \
  --research research.json \
  --target target.json \
  --roadmap roadmap.json \
  --evidence-dir research_evidence \
  --prototype-dir prototypes \
  --require-verified-research \
  --goal "Ship researched editorial review workspace" \
  --default-check '["python3","-m","unittest"]' \
  --out plan.json
```

---

## Schema Reference & Minimal Examples

### `research.json` (`schema_version: 2`)

```json
{
  "schema_version": 2,
  "baseline_id": "review-01",
  "baseline_sha256": "<64-char-lowercase-sha256-of-baseline>",
  "subject_url": "https://app.yourproduct.io",
  "evidence_manifest_sha256": "<64-char-lowercase-sha256-of-sorted-evidence-records>",
  "references": [
    {
      "id": "linear-inbox",
      "title": "Linear split triage inbox",
      "url": "https://linear.app/features",
      "artifact_sha256": "<sha256-of-linear-inbox.png>",
      "evidence": {
        "path": "linear-inbox.png",
        "sha256": "<sha256-of-linear-inbox.png>",
        "byte_size": 24819,
        "media_type": "image/png",
        "dimensions": [1280, 800],
        "capture_method": "screenshot",
        "captured_at": "2026-12-17T18:00:00Z"
      },
      "finding_ids": ["F1"],
      "grammar": {
        "hierarchy": "Pending title leads row density while metadata stays quiet and tabular",
        "navigation": "Persistent queue rail sits beside active detail without tab hops",
        "interaction": "Single-keystroke row selection updates detail inline immediately",
        "state_transition": "Approval settles inline with reversible toast feedback",
        "typography": {
          "typefaces": "Inter semibold headings paired with crisp system sans body and tabular numerals",
          "scale_and_weights": "22px semibold pane title, 14px regular body, 12px medium metadata labels",
          "craft_rule": "Align numeric columns with tabular-nums and preserve airy body line height"
        },
        "materials": {
          "surfaces": "Matte tonal canvas separates queue and detail without decorative card shadows",
          "elevation_and_borders": "1px low-alpha hairline dividers carry structural boundaries cleanly",
          "light_dark_behavior": "Dark mode uses calm charcoal surfaces with subtle top-edge luminance separation"
        }
      },
      "adopt": "Keep persistent queue context beside active approval detail with hairline separation",
      "reject": "Auto-advancing on accidental click without clear confirmation of the settled item"
    }
  ],
  "anti_slop_gate": {
    "banned_cliches": [
      "purple-indigo gradient SaaS hero banner",
      "generic KPI bento card grid with sparkle icons",
      "decorative glassmorphism cards over dark neon mesh"
    ],
    "differentiation_thesis": "Ground approval decisions in a matte editorial split-canvas rather than generic dashboard cards",
    "typography_commitment": "Use 24px semibold headers, 15px relaxed body copy, and tabular monospace amounts",
    "material_commitment": "Use solid matte paper/charcoal surfaces separated by 1px hairlines without neon glows",
    "interaction_signature": "Direct-manipulation inline revision rail paired with single-pointer buttons and arrow keys",
    "slop_audit_checks": [
      {
        "id": "no-bento-slop",
        "cliche": "generic KPI bento card grid with sparkle icons",
        "replacement_rule": "Replace decorative stat cards with a persistent queue-beside-detail comparison workspace",
        "verification": "Inspect both light and dark prototype frames to confirm zero decorative stat cards"
      },
      {
        "id": "no-glass-neon",
        "cliche": "decorative glassmorphism cards over dark neon mesh",
        "replacement_rule": "Use solid matte surfaces with 1px hairlines meeting WCAG AA contrast in both themes",
        "verification": "Verify contrast pairs >= 4.5:1 on flat matte background tokens in both themes"
      }
    ]
  },
  "vision": {
    "product_thesis": "Compare changed request fields inline where the approval decision happens",
    "emotional_job": "Feel calm certainty about exactly which revision is being approved",
    "anti_costume_check": "Can a reviewer compare two revisions and approve without switching tabs?",
    "sacred_cows_removed": [
      {
        "item": "Separate history tab",
        "projection": "navigation",
        "reason": "Switching to a separate history tab breaks queue context and forces memory recall"
      }
    ],
    "bespoke_signature_object": {
      "name": "Inline revision rail",
      "object": "Selected request revision pair",
      "gesture": "Drag revision handle to scrub diffs",
      "data_binding": "Immutable request revision IDs and field diffs",
      "accessible_alternative": "Previous and Next revision buttons with keyboard arrows and screen reader support"
    }
  }
}
```

### `target.json` (`schema_version: 3`) Key Additions over v2

- `schema_version: 3`
- `evidence_manifest_sha256`: must match `research["evidence_manifest_sha256"]`.
- `reference_patterns[]`: each entry must include `reference_id` referring to an entry in `research.references`, and together they must cover at least **two distinct external source domains**.
- `visual_system`: requires actionable `hierarchy`, `typography`, `surfaces`, **`materials`**, and `signature_motif`.
- `anti_patterns_banned`: must include every cliché declared in `research.anti_slop_gate.banned_cliches`.
- `anti_slop_compliance[]`: exact 1-to-1 coverage of every `id` in `research.anti_slop_gate.slop_audit_checks`, each with `check_id`, `how_addressed`, and `prototype_evidence`.
- `direction_prototypes[]`:
  - All v2 5-axis checks (5-projection structural diff, distinct fingerprints, WCAG 2.2 light+dark contrast, non-drag accessible alternative, buildability, sacred cows verification).
  - Lowercase `frame_sha256` that **cannot** reuse any external reference's `artifact_sha256`.
  - Optional `frame_path` (required when `--prototype-dir` is passed) verified against actual local image bytes on disk.

### `roadmap.json` (`schema_version: 2`) Key Additions over v1

- `schema_version: 2`
- Explicit lowercase `research_sha256` and `evidence_manifest_sha256` bound to both `target.json` v3 and live-verified `research.json` v2.
- All compiled milestones in `plan.json` carry the verified `product_upgrade.research_sha256`, `target_sha256`, `roadmap_sha256`, `baseline_sha256` (fully compatible with `nestra_run.normalize_and_validate_plan`), and include Typography, Materials, Anti-AI-Slop bans, and provenance prefixes inside milestone tasks.

---

## Migration Guide (v1 / v2 Fixtures → Verified v2 / v3 / v2 Flow)

### Backwards Compatibility

Existing legacy fixtures continue to validate and compile untouched when you do not opt into the verified flow:
- `research` v1 + `target` v1/v2 + `roadmap` v1 still work with `validate-research`, `validate-target`, `validate-roadmap`, and `compile-plan`.

### Anti-Downgrade Rules

Once any artifact or flag enters the verified flow, **legacy downgrades are rejected fail-closed**:
- `pre-prototype-gate` (and `validate-research --gate`) always requires `research` v2 + `--evidence-dir` + baseline `journey_structure`.
- Passing `--require-verified-research` or `--evidence-dir` forbids `research` v1, `target` v1/v2, and `roadmap` v1.
- Pairing `research` v2 with `target` v1/v2 or `roadmap` v1 fails.
- Pairing `target` v3 with `research` v1 or `roadmap` v1 fails.
- Pairing `roadmap` v2 with `target` v1/v2 or `research` v1 fails.
- Omitting `--evidence-dir` when validating `research` v2, `target` v3, or `roadmap` v2 fails.

### Migration Steps

1. Save real visual reference captures (PNG/JPEG/WebP/GIF/SVG/PDF, >= `64×64` for raster) into `research_evidence/`.
2. Replace placeholder URLs (`.example`, `example.com`, `localhost`, IPs) with real public external URLs from at least 2 distinct registrable domains.
3. Run `init-research` to generate a v2 skeleton with computed `evidence` objects and `evidence_manifest_sha256`, then port your existing deconstruction and add `grammar.typography`, `grammar.materials`, and `anti_slop_gate`.
4. Run `pre-prototype-gate` to get the canonical `research_sha256` and `evidence_manifest_sha256`.
5. Upgrade `target.json` to `schema_version: 3`: add `evidence_manifest_sha256`, `reference_id` on each `reference_patterns[]` item, `visual_system.materials`, `anti_slop_compliance[]`, ensure `anti_patterns_banned` covers all `banned_cliches`, and add `frame_path` if verifying prototype images via `--prototype-dir`.
6. Upgrade `roadmap.json` to `schema_version: 2`: add `research_sha256`, `evidence_manifest_sha256`, and recompute `target_sha256`.
7. Compile with `--evidence-dir` and `--require-verified-research`.

---

## What IS Proven vs. What is NOT Proven

Being explicit about trust boundaries avoids false confidence:

### What IS Cryptographically & Deterministically Proven
- **Real local artifact bytes exist and are un-tampered**: every reference file exists as a regular non-symlink file inside `--evidence-dir`, is non-empty, passes structural format & minimum-dimension (`>= 64×64` raster) validation, and matches its exact `byte_size`, `media_type`, `artifact_sha256`, and `evidence_manifest_sha256`.
- **Optional prototype frame integrity**: when `--prototype-dir` is supplied, every prototype's `frame_path` resolves to a real visual file matching `frame_sha256`, and cannot reuse an external reference's `artifact_sha256`.
- **Distinct external public sources**: references come from at least two distinct registrable public domains (preventing subdomain spoofing, loopback/private/raw IPs, RFC 2606 `.example`/`example.com` placeholders, and optional `subject_url` self-citations), with at least two distinct visual captures.
- **Complete, non-placeholder deconstruction & Anti-AI-Slop traceability**: typography, materials, interactions, banned clichés, and audit checks are present, non-placeholder, and bound into `target` v3 (`reference_id`, `anti_patterns_banned`, `anti_slop_compliance`) and compiled milestone tasks.
- **Unbroken hash chain with zero silent downgrade**: tampering any evidence byte or upstream JSON breaks every downstream check (`research` → `target` → `roadmap` → `plan`), and legacy downgrades are rejected.

### What is NOT Proven (Out of Scope for Offline Verification)
- **Live URL-to-pixel authenticity**: because Nestra intentionally performs **no arbitrary network fetching**, it cannot cryptographically prove that `linear-inbox.png` was actually screenshot from `https://linear.app/features` rather than another valid `>= 64×64` PNG captured locally. Human review or a trusted capture pipeline remains responsible for capture provenance.
- **Aesthetic taste or semantic truthfulness of prose**: actionable text checks reject `TODO:` markers, placeholders, and single-word fluff, and WCAG / 5-projection gates enforce objective structural and contrast invariants, but deterministic validation cannot judge whether a written typographic critique is insightful or whether a prototype looks genuinely tasteful—that belongs to human/owner review and blind comparison (`nestra product blind-pack` / `delta`).
- **Capture timestamp truthfulness**: `captured_at` freshness (`--max-evidence-age-days`) verifies declared timestamps against verification time, not a trusted timestamping authority.
- **Runtime implementation compliance**: compiling `plan.json` binds research hashes and embeds typography/materials/anti-slop constraints into milestone tasks, while final implementation quality still requires Living Eyes capture and `delta.json` evaluation.
