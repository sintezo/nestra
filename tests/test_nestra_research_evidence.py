"""Comprehensive tests for verified Visual & Brand Research evidence, deconstruction, and Anti-AI-Slop gates."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = ROOT / "skill" / "scripts"
BENCHMARK_DIR = ROOT / "benchmarks"
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(BENCHMARK_DIR))

import nestra_baseline as nb
import nestra_roadmap as rm
from nestra_run import normalize_and_validate_plan
from product_upgrade_eval import digest, example_documents, example_v2_documents


def make_png(width: int = 96, height: int = 80, seed: int = 1) -> bytes:
    """Build a real, valid, non-trivial PNG image in pure stdlib Python."""
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            rows.extend(((x * 3 + seed * 17) % 256, (y * 5 + seed * 31) % 256, ((x + y + seed * 13) % 256)))
    idat = zlib.compress(bytes(rows), level=1)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def make_jpeg(width: int = 96, height: int = 80, seed: int = 1) -> bytes:
    """Build a minimal structurally valid JPEG header + SOF0 + SOS + EOI for parser tests."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0_payload = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    sof0 = b"\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
    sos_payload = bytes([3, 1, 0, 2, 0, 3, 0, 0, 63, 0])
    sos = b"\xff\xda" + struct.pack(">H", len(sos_payload) + 2) + sos_payload
    body = bytes([(i + seed * 7) % 250 for i in range(64)])
    return b"\xff\xd8" + app0 + sof0 + sos + body + b"\xff\xd9"


def make_gif(width: int = 80, height: int = 72, seed: int = 1) -> bytes:
    header = b"GIF89a" + struct.pack("<HHBBB", width, height, 0x80, 0, 0)
    gct = bytes([seed % 255, 20, 40, 220, 230, 240])
    img_desc = b"\x2c" + struct.pack("<HHHHB", 0, 0, 2, 2, 0) + b"\x02\x02\x4c\x01\x00"
    padding = b"\x21\xfe\x08" + f"ref-{seed:04d}".encode("ascii") + b"\x00"
    return header + gct + padding + img_desc + b"\x3b"


def make_webp_vp8x(width: int = 120, height: int = 90, seed: int = 1) -> bytes:
    w_m1 = (width - 1).to_bytes(3, "little")
    h_m1 = (height - 1).to_bytes(3, "little")
    vp8x_data = b"\x00\x00\x00\x00" + w_m1 + h_m1
    vp8x = b"VP8X" + struct.pack("<I", len(vp8x_data)) + vp8x_data
    payload = b"ALPH" + struct.pack("<I", 16) + bytes([(seed * 11 + i) % 256 for i in range(16)])
    body = b"WEBP" + vp8x + payload
    return b"RIFF" + struct.pack("<I", len(body)) + body


def make_svg(seed: int = 1) -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200" viewBox="0 0 320 200">'
        f'<rect x="0" y="0" width="320" height="200" fill="#F7F5F0"/>'
        f'<text x="20" y="48">Reference Specimen {seed}</text>'
        f"</svg>"
    ).encode("utf-8")


def make_pdf(seed: int = 1) -> bytes:
    body = (
        f"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        f"2 0 obj\n<< /Type /Pages /Count 1 /Kids [3 0 R] >>\nendobj\n"
        f"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Note (specimen-{seed}) >>\nendobj\n"
        f"%%EOF\n"
    )
    return body.encode("ascii")


def make_html(seed: int = 1) -> bytes:
    return (
        f"<!DOCTYPE html><html><head><title>Captured Specimen {seed}</title></head>"
        f"<body><main><h1>Editorial Typography Specimen {seed}</h1>"
        f"<p>Captured reference markup with structured layout and contrast metrics.</p></main></body></html>"
    ).encode("utf-8")


def build_verified_chain(tmp_path: Path) -> dict:
    """Build a complete, realistic, verified v2 research -> v3 target -> v2 roadmap chain on disk."""
    evidence_dir = tmp_path / "evidence"
    prototype_dir = tmp_path / "prototypes"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    prototype_dir.mkdir(parents=True, exist_ok=True)

    ref1_bytes = make_png(128, 96, seed=11)
    ref2_bytes = make_png(144, 108, seed=29)
    proto1_bytes = make_png(160, 120, seed=41)
    proto2_bytes = make_png(160, 120, seed=53)

    (evidence_dir / "linear-inbox.png").write_bytes(ref1_bytes)
    (evidence_dir / "things-editorial.png").write_bytes(ref2_bytes)
    (prototype_dir / "dir-split.png").write_bytes(proto1_bytes)
    (prototype_dir / "dir-focus.png").write_bytes(proto2_bytes)

    ref1_sha = hashlib.sha256(ref1_bytes).hexdigest()
    ref2_sha = hashlib.sha256(ref2_bytes).hexdigest()
    proto1_sha = hashlib.sha256(proto1_bytes).hexdigest()
    proto2_sha = hashlib.sha256(proto2_bytes).hexdigest()

    legacy_v2 = example_v2_documents("web")
    baseline = legacy_v2["baseline"]
    binding = {"baseline_id": baseline["baseline_id"], "baseline_sha256": digest(baseline)}
    alternative = "Previous and Next revision buttons with keyboard arrows and screen reader announcements"

    references = [
        {
            "id": "linear-inbox",
            "title": "Linear split triage inbox",
            "url": "https://linear.app/features",
            "artifact_sha256": ref1_sha,
            "evidence": {
                "path": "linear-inbox.png",
                "sha256": ref1_sha,
                "byte_size": len(ref1_bytes),
                "media_type": "image/png",
                "dimensions": [128, 96],
                "capture_method": "screenshot",
                "captured_at": "2026-12-17T18:00:00Z",
            },
            "finding_ids": ["F1"],
            "grammar": {
                "hierarchy": "Pending decision title leads row density while secondary metadata stays quiet and tabular",
                "navigation": "Persistent queue rail sits beside active detail pane so reviewers never lose place",
                "interaction": "Single-keystroke selection updates detail pane immediately without modal round-trips",
                "state_transition": "Approval settles inline with reversible toast rather than abrupt screen reload",
                "typography": {
                    "typefaces": "Inter semibold headings paired with crisp system sans body and tabular numerals",
                    "scale_and_weights": "22px semibold pane title, 14px regular body, 12px medium muted metadata labels",
                    "craft_rule": "Align numeric columns with tabular-nums and tighten display tracking without cramping body copy",
                },
                "materials": {
                    "surfaces": "Matte tonal canvas separates queue and detail without stacking decorative drop shadows",
                    "elevation_and_borders": "1px low-alpha hairline dividers carry structural boundaries cleanly across panes",
                    "light_dark_behavior": "Dark theme shifts to calm charcoal surfaces with subtle top-edge luminance separation",
                },
            },
            "adopt": "Keep persistent queue context beside the active approval detail with hairline separation",
            "reject": "Auto-advancing on accidental click without clear confirmation of the settled item",
        },
        {
            "id": "things-editorial",
            "title": "Cultured Code Things editorial checklist craft",
            "url": "https://culturedcode.com/things/",
            "artifact_sha256": ref2_sha,
            "evidence": {
                "path": "things-editorial.png",
                "sha256": ref2_sha,
                "byte_size": len(ref2_bytes),
                "media_type": "image/png",
                "dimensions": [144, 108],
                "capture_method": "browser_capture",
                "captured_at": "2026-12-17T18:05:00Z",
            },
            "finding_ids": ["F2"],
            "grammar": {
                "hierarchy": "Generous whitespace isolates the active decision block from historical audit trails",
                "navigation": "Focused inline disclosure expands revision history in place without tab hopping",
                "interaction": "Direct inline controls and keyboard shortcuts keep review calm and deliberate",
                "state_transition": "Checked items transition with crisp tactile feedback and clear undo visibility",
                "typography": {
                    "typefaces": "Humanist grotesque display titles paired with high-legibility body copy and monospaced IDs",
                    "scale_and_weights": "26px bold section headers over 15px relaxed body line-height for effortless scanning",
                    "craft_rule": "Use optical whitespace and weight contrast instead of colored badges to signal priority",
                },
                "materials": {
                    "surfaces": "Warm paper-like matte primary surface contrasts with subtly recessed utility rail",
                    "elevation_and_borders": "Restrained elevation reserved strictly for active focused sheet rather than every row",
                    "light_dark_behavior": "Dark appearance preserves warm neutral ink contrast without harsh neon highlights",
                },
            },
            "adopt": "Use calm editorial whitespace and inline history disclosure instead of noisy card grids",
            "reject": "Hiding revision diffs behind multi-level modal dialogs disconnected from approval actions",
        },
    ]

    research = {
        **binding,
        "schema_version": 2,
        "subject_url": "https://review.example-internal-app.io/queue",
        "evidence_manifest_sha256": rm.compute_evidence_manifest_sha256(references),
        "references": references,
        "anti_slop_gate": {
            "banned_cliches": [
                "purple-indigo gradient SaaS hero banner",
                "generic KPI bento card grid with sparkle icons",
                "decorative glassmorphism cards over dark neon mesh",
            ],
            "differentiation_thesis": "Ground approval decisions in a matte editorial split-canvas with an inline revision rail rather than generic dashboard cards",
            "typography_commitment": "Use 24px semibold editorial headers, 15px generous-leading body text, and tabular monospace figures for amounts and revision SHAs",
            "material_commitment": "Use matte tonal paper/charcoal surfaces separated by 1px hairlines with elevation reserved strictly for active focus",
            "interaction_signature": "Direct-manipulation inline revision comparison rail paired with full single-pointer toggle buttons and arrow keys",
            "slop_audit_checks": [
                {
                    "id": "no-bento-slop",
                    "cliche": "generic KPI bento card grid with sparkle icons",
                    "replacement_rule": "Replace decorative stat cards with a persistent queue-beside-detail comparison workspace",
                    "verification": "Inspect both light and dark prototype frames to confirm zero decorative stat cards or sparkle glyphs",
                },
                {
                    "id": "no-glass-neon",
                    "cliche": "decorative glassmorphism cards over dark neon mesh",
                    "replacement_rule": "Use solid matte tonal surfaces with 1px hairline boundaries meeting WCAG AA contrast in both themes",
                    "verification": "Verify contrast pairs >= 4.5:1 for normal text and flat matte background tokens in both themes",
                },
            ],
        },
        "vision": {
            "product_thesis": "Compare changed request fields inline where the approval decision happens",
            "emotional_job": "Feel calm certainty about exactly which revision is being approved",
            "anti_costume_check": "Can a reviewer compare two revisions and approve without switching tabs or losing queue position?",
            "sacred_cows_removed": [
                {
                    "item": "Separate history tab",
                    "projection": "navigation",
                    "reason": "Switching to a separate history tab breaks queue context and forces memory recall",
                }
            ],
            "bespoke_signature_object": {
                "name": "Inline revision rail",
                "object": "Selected request revision pair",
                "gesture": "Drag revision handle to scrub diffs",
                "data_binding": "Immutable request revision IDs and field diffs",
                "accessible_alternative": alternative,
            },
        },
    }

    research_norm = rm.validate_research(research, baseline=baseline, evidence_dir=evidence_dir)
    research_sha = digest(research_norm)

    target = copy.deepcopy(legacy_v2["target"])
    target.update(
        **binding,
        schema_version=3,
        research_sha256=research_sha,
        evidence_manifest_sha256=research_norm["evidence_manifest_sha256"],
        product_promise="Review and compare request revisions inline without losing queue context",
        primary_owner_decision="Approve this exact revision or return it with inline context?",
        chosen_rationale="Keeping the queue rail visible beside the inline revision comparison removes tab switching completely.",
        reference_patterns=[
            {
                "reference_id": "linear-inbox",
                "name": "Persistent split triage rail",
                "rationale": "Keeps pending approvals anchored beside active detail using 1px hairline boundaries",
            },
            {
                "reference_id": "things-editorial",
                "name": "Editorial inline history disclosure",
                "rationale": "Isolates changed fields with generous whitespace and tabular typography instead of modal chrome",
            },
        ],
        visual_system={
            "hierarchy": "Active revision decision and changed fields lead above secondary request metadata",
            "typography": "24px semibold editorial headers with 15px body text and tabular monospace amounts",
            "surfaces": "Two matte tonal panes separated by a 1px hairline without stacked card shadows",
            "materials": "Warm matte paper light canvas and deep charcoal dark canvas with restrained 1px ink hairlines",
            "signature_motif": "Inline revision rail with synchronized keyboard and button controls",
        },
        anti_patterns_banned=[
            "purple-indigo gradient SaaS hero banner",
            "generic KPI bento card grid with sparkle icons",
            "decorative glassmorphism cards over dark neon mesh",
            "Hidden approval action below fold",
        ],
        anti_slop_compliance=[
            {
                "check_id": "no-bento-slop",
                "how_addressed": "Direction split replaces multi-card dashboards with a two-pane queue and comparison canvas",
                "prototype_evidence": "dir-split.png shows queue rail and inline comparison canvas with zero decorative KPI cards",
            },
            {
                "check_id": "no-glass-neon",
                "how_addressed": "Both light and dark themes use solid matte surfaces and 1px hairline dividers verified above 4.5:1 AA",
                "prototype_evidence": "Contrast pairs pass WCAG AA on matte #FFF/#111 surfaces with zero blurred glass overlays",
            },
        ],
    )
    target["direction_prototypes"][0]["frame_sha256"] = proto1_sha
    target["direction_prototypes"][0]["frame_path"] = "dir-split.png"
    target["direction_prototypes"][1]["frame_sha256"] = proto2_sha
    target["direction_prototypes"][1]["frame_path"] = "dir-focus.png"

    roadmap = copy.deepcopy(legacy_v2["roadmap"])
    roadmap.update(
        **binding,
        schema_version=2,
        target_sha256=digest(target),
        research_sha256=research_sha,
        evidence_manifest_sha256=research_norm["evidence_manifest_sha256"],
    )

    return {
        "evidence_dir": evidence_dir,
        "prototype_dir": prototype_dir,
        "baseline": baseline,
        "research": research,
        "target": target,
        "roadmap": roadmap,
    }


class EvidenceInspectionTests(unittest.TestCase):
    def test_valid_media_formats_and_directory_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixtures = {
                "ref-a.png": (make_png(96, 80, 1), "image/png", [96, 80]),
                "sub/ref-b.jpg": (make_jpeg(104, 76, 2), "image/jpeg", [104, 76]),
                "ref-c.gif": (make_gif(80, 72, 3), "image/gif", [80, 72]),
                "ref-d.webp": (make_webp_vp8x(120, 90, 4), "image/webp", [120, 90]),
                "ref-e.svg": (make_svg(5), "image/svg+xml", None),
                "ref-f.pdf": (make_pdf(6), "application/pdf", None),
                "ref-g.html": (make_html(7), "text/html", None),
            }
            (root / ".hidden.png").write_bytes(make_png(96, 80, 9))
            for rel, (raw, _, _) in fixtures.items():
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(raw)
            for rel, (raw, media_type, dims) in fixtures.items():
                with self.subTest(rel=rel):
                    info = rm.inspect_evidence_file(root, rel)
                    self.assertEqual(info["path"], rel)
                    self.assertEqual(info["sha256"], hashlib.sha256(raw).hexdigest())
                    self.assertEqual(info["byte_size"], len(raw))
                    self.assertEqual(info["media_type"], media_type)
                    if dims is not None:
                        self.assertEqual(info["dimensions"], dims)
                    else:
                        self.assertNotIn("dimensions", info)

            scan = rm.inspect_evidence_directory(root)
            self.assertEqual(scan["count"], len(fixtures))
            self.assertNotIn(".hidden.png", [f["path"] for f in scan["files"]])

    def test_rejects_corrupted_tiny_mismatched_and_escaping_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "evidence"
            root.mkdir()
            outside = Path(tmp) / "outside.png"
            outside.write_bytes(make_png(96, 80, 1))

            # Build PNG without IDAT (header-only fake)
            ihdr = struct.pack(">IIBBBBB", 128, 128, 8, 2, 0, 0, 0)
            ihdr_chunk = struct.pack(">I", 13) + b"IHDR" + ihdr + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr) & 0xFFFFFFFF)
            iend_chunk = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND") & 0xFFFFFFFF)
            no_idat_png = b"\x89PNG\r\n\x1a\n" + ihdr_chunk + iend_chunk

            mutated = bytearray(make_png())
            mutated[mutated.index(b"IDAT") + 4] ^= 1
            bad_files = {
                "broken-crc.png": bytes(mutated),
                "trailing-data.png": make_png() + b"junk",
                "empty.png": b"",
                "text-as-png.png": b"not actually a png image at all",
                "tiny-1x1.png": make_png(1, 1, 1),
                "tiny-32x32.jpg": make_jpeg(32, 32, 1),
                "truncated.png": make_png(96, 80, 1)[:40],
                "no-idat.png": no_idat_png,
                "wrong-ext.jpg": make_png(96, 80, 2),
                "xxe.svg": b'<!DOCTYPE svg [<!ENTITY xxe "boom">]><svg><rect width="10" height="10"/></svg>',
                "empty-svg.svg": b'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200">          </svg>',
                "short.pdf": b"%PDF-1.4\n%%EOF",
                "short.html": b"<html><body>hi</body></html>",
            }
            for name, raw in bad_files.items():
                (root / name).write_bytes(raw)
                with self.subTest(bad_file=name), self.assertRaises(ValueError):
                    rm.inspect_evidence_file(root, name)

            # Path traversal and symlink checks
            link_file = root / "link.png"
            link_file.symlink_to(outside)
            sub_outside = Path(tmp) / "sub_outside"
            sub_outside.mkdir()
            (sub_outside / "pic.png").write_bytes(make_png(96, 80, 3))
            (root / "linked_dir").symlink_to(sub_outside)

            for bad_path in ("../outside.png", "/etc/passwd", "sub\\file.png", "link.png", "linked_dir/pic.png", "missing.png"):
                with self.subTest(bad_path=bad_path), self.assertRaises(ValueError):
                    rm.inspect_evidence_file(root, bad_path)


class ExternalSourceAndDeconstructionTests(unittest.TestCase):
    def test_external_source_domain_normalization_and_rejections(self) -> None:
        self.assertEqual(rm._external_source_domain("https://linear.app/features"), "linear.app")
        self.assertEqual(rm._external_source_domain("https://docs.linear.app/guide"), "linear.app")
        self.assertEqual(rm._external_source_domain("https://WWW.STRIPE.COM./payments"), "stripe.com")
        self.assertEqual(rm._external_source_domain("https://news.bbc.co.uk/tech"), "bbc.co.uk")
        self.assertEqual(rm._external_source_domain("https://brand-a.webflow.io/home"), "brand-a.webflow.io")
        self.assertNotEqual(
            rm._external_source_domain("https://brand-a.webflow.io/home"),
            rm._external_source_domain("https://brand-b.webflow.io/home"),
        )

        for bad_url in (
            "http://localhost:3000/app",
            "http://sub.localhost/app",
            "http://127.0.0.1/app",
            "http://192.168.1.10/app",
            "http://10.0.0.5/app",
            "http://169.254.169.254/latest",
            "http://[::1]/app",
            "https://[::ffff:127.0.0.1]/app",
            "https://93.184.216.34/page",
            "http://intranet/dashboard",
            "https://mydev.local/app",
            "https://service.internal/ui",
            "https://inbox.example/review",
            "https://example.com/pricing",
            "https://sub.example.org/docs",
            "https://brand.test/home",
            "https://brand.invalid/home",
            "https://fake@linear.app/features",
            "https://co.uk/home",
        ):
            with self.subTest(bad_url=bad_url), self.assertRaises(ValueError):
                rm._external_source_domain(bad_url)

    def test_rejects_same_brand_subdomains_self_citations_and_html_only_references(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chain = build_verified_chain(Path(tmp))
            ev_dir = chain["evidence_dir"]
            baseline = chain["baseline"]

            # Same apex domain via different subdomains
            same_brand = copy.deepcopy(chain["research"])
            same_brand["references"][1]["url"] = "https://docs.linear.app/guides"
            with self.assertRaisesRegex(ValueError, "distinct external source"):
                rm.validate_research(same_brand, baseline=baseline, evidence_dir=ev_dir)

            # Self-referential citation matching subject_url domain
            self_ref = copy.deepcopy(chain["research"])
            self_ref["subject_url"] = "https://app.linear.app/workspace"
            with self.assertRaisesRegex(ValueError, "subject_url"):
                rm.validate_research(self_ref, baseline=baseline, evidence_dir=ev_dir)

            self_ref["subject_url"] = "https://owner@app.linear.app/workspace"
            with self.assertRaisesRegex(ValueError, "userinfo"):
                rm.validate_research(self_ref, baseline=baseline, evidence_dir=ev_dir)
            self_ref["subject_url"] = "http://localhost:3000/workspace"
            rm.validate_research(self_ref, baseline=baseline, evidence_dir=ev_dir)

            # HTML-only references cannot satisfy visual capture requirement
            html_only = copy.deepcopy(chain["research"])
            for idx, ref in enumerate(html_only["references"], 1):
                raw = make_html(idx)
                fname = f"page-{idx}.html"
                (ev_dir / fname).write_bytes(raw)
                sha = hashlib.sha256(raw).hexdigest()
                ref["artifact_sha256"] = sha
                ref["evidence"].update(path=fname, sha256=sha, byte_size=len(raw), media_type="text/html")
                ref["evidence"].pop("dimensions", None)
            html_only["evidence_manifest_sha256"] = rm.compute_evidence_manifest_sha256(html_only["references"])
            with self.assertRaisesRegex(ValueError, "visual media captures"):
                rm.validate_research(html_only, baseline=baseline, evidence_dir=ev_dir)

    def test_rejects_fluff_placeholders_and_missing_typography_materials_or_antislop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chain = build_verified_chain(Path(tmp))
            ev_dir = chain["evidence_dir"]
            baseline = chain["baseline"]
            base_res = chain["research"]

            # Fluff and placeholder rejections across typography, materials, and anti_slop_gate
            mutations = [
                lambda r: r["references"][0].__setitem__("title", "TODO: fill later"),
                lambda r: r["references"][0]["grammar"]["typography"].__setitem__("typefaces", "Inter"),
                lambda r: r["references"][0]["grammar"]["typography"].__setitem__("craft_rule", "TBD"),
                lambda r: r["references"][0]["grammar"]["materials"].__setitem__("surfaces", "clean glass"),
                lambda r: r["references"][0]["grammar"]["materials"].__setitem__("light_dark_behavior", "same as above"),
                lambda r: r["references"][0]["grammar"].pop("typography"),
                lambda r: r["references"][0]["grammar"].pop("materials"),
                lambda r: r["references"][0].__setitem__("reject", r["references"][0]["adopt"]),
                lambda r: r["anti_slop_gate"].__setitem__("banned_cliches", ["purple gradient hero", "generic bento grid"]),
                lambda r: r["anti_slop_gate"]["banned_cliches"].__setitem__(1, r["anti_slop_gate"]["banned_cliches"][0].upper()),
                lambda r: r["anti_slop_gate"].__setitem__("differentiation_thesis", "Lorem ipsum dolor sit amet"),
                lambda r: r["anti_slop_gate"].__setitem__("slop_audit_checks", r["anti_slop_gate"]["slop_audit_checks"][:1]),
                lambda r: r["vision"]["bespoke_signature_object"].update(accessible_alternative="TODO: use the keyboard button"),
                lambda r: r["anti_slop_gate"]["slop_audit_checks"][1].update(
                    verification=r["anti_slop_gate"]["slop_audit_checks"][0]["verification"]
                ),
                lambda r: r.pop("anti_slop_gate"),
            ]
            for idx, mutate in enumerate(mutations):
                edited = copy.deepcopy(base_res)
                mutate(edited)
                with self.subTest(case=idx), self.assertRaises(ValueError):
                    rm.validate_research(edited, baseline=baseline, evidence_dir=ev_dir)

    def test_scaffold_research_creates_verified_hashes_but_blocks_gate_until_completed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chain = build_verified_chain(Path(tmp))
            scaffold = rm.scaffold_research(
                baseline=chain["baseline"],
                evidence_dir=chain["evidence_dir"],
                references=[
                    ("linear", "linear-inbox.png", "https://linear.app/features?tab=triage"),
                    ("things", "things-editorial.png", "https://culturedcode.com/things/"),
                ],
                captured_at="2026-12-17T18:00:00Z",
            )
            self.assertEqual(scaffold["schema_version"], 2)
            self.assertEqual(scaffold["evidence_manifest_sha256"], rm.compute_evidence_manifest_sha256(scaffold["references"]))
            self.assertEqual(scaffold["references"][0]["url"], "https://linear.app/features?tab=triage")
            # Scaffolded TODO markers must fail closed until authored
            with self.assertRaisesRegex(ValueError, "placeholder"):
                rm.validate_research(scaffold, baseline=chain["baseline"], evidence_dir=chain["evidence_dir"])
            with self.assertRaisesRegex(ValueError, "placeholder"):
                rm.pre_prototype_gate(scaffold, baseline=chain["baseline"], evidence_dir=chain["evidence_dir"])


class PrePrototypeGateAndBindingTests(unittest.TestCase):
    def test_full_v2_v3_v2_chain_compiles_and_passes_runner_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chain = build_verified_chain(Path(tmp))
            gate = rm.pre_prototype_gate(
                chain["research"],
                baseline=chain["baseline"],
                evidence_dir=chain["evidence_dir"],
            )
            self.assertEqual(gate["status"], "PASS")
            self.assertEqual(gate["required_target_schema_version"], 3)
            self.assertEqual(gate["required_roadmap_schema_version"], 2)
            self.assertEqual(gate["distinct_external_sources"], ["culturedcode.com", "linear.app"])
            self.assertEqual(len(gate["verified_references"]), 2)

            # Normalization idempotence for research v2
            norm1 = rm.validate_research(chain["research"], baseline=chain["baseline"], evidence_dir=chain["evidence_dir"])
            norm2 = rm.validate_research(norm1, baseline=chain["baseline"], evidence_dir=chain["evidence_dir"])
            self.assertEqual(norm1, norm2)
            self.assertEqual(digest(norm1), gate["research_sha256"])

            # Dimensions mismatch & manifest hash tampering rejected
            bad_dims = copy.deepcopy(chain["research"])
            bad_dims["references"][0]["evidence"]["dimensions"] = [1280, 800]
            with self.assertRaisesRegex(ValueError, "dimensions mismatch"):
                rm.validate_research(bad_dims, baseline=chain["baseline"], evidence_dir=chain["evidence_dir"])

            bad_manifest = copy.deepcopy(chain["research"])
            bad_manifest["evidence_manifest_sha256"] = "f" * 64
            with self.assertRaisesRegex(ValueError, "evidence_manifest_sha256 mismatch"):
                rm.validate_research(bad_manifest, baseline=chain["baseline"], evidence_dir=chain["evidence_dir"])

            plan = rm.compile_roadmap_to_plan(
                roadmap=chain["roadmap"],
                target=chain["target"],
                baseline=chain["baseline"],
                research=chain["research"],
                evidence_dir=chain["evidence_dir"],
                prototype_dir=chain["prototype_dir"],
                require_verified_research=True,
                goal="Deliver researched editorial review workspace",
                default_check=["python3", "-m", "unittest"],
            )
            normalized = normalize_and_validate_plan(plan)
            self.assertEqual(normalized["product_upgrade"], plan["product_upgrade"])
            self.assertEqual(normalized["product_upgrade"]["evidence_manifest_sha256"], gate["evidence_manifest_sha256"])
            invalid = copy.deepcopy(plan)
            del invalid["product_upgrade"]["research_sha256"]
            with self.assertRaisesRegex(ValueError, "requires research_sha256"):
                normalize_and_validate_plan(invalid)
            with self.assertRaisesRegex(ValueError, "prototype-dir"):
                rm.validate_target(chain["target"], baseline=chain["baseline"],
                                   research=chain["research"], evidence_dir=chain["evidence_dir"])
            with self.assertRaisesRegex(ValueError, "requires --target"):
                rm.validate_roadmap(chain["roadmap"])
            self.assertEqual(plan["product_upgrade"]["research_sha256"], gate["research_sha256"])
            self.assertEqual(plan["product_upgrade"]["target_sha256"], digest(chain["target"]))
            self.assertEqual(plan["product_upgrade"]["roadmap_sha256"], digest(chain["roadmap"]))
            first_task = plan["milestones"][0]["task"]
            self.assertIn("Typography:", first_task)
            self.assertIn("Materials:", first_task)
            self.assertIn("Anti-AI-Slop banned:", first_task)
            self.assertIn(gate["evidence_manifest_sha256"][:12], first_task)

            # Idea Hive export works on roadmap v2
            ideas = rm.export_initiatives_to_idea_hive_payload(chain["roadmap"])
            self.assertEqual(len(ideas), 2)

    def test_null_dimensions_are_equivalent_to_omitting_optional_dimensions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chain = build_verified_chain(Path(tmp))
            research = chain["research"]
            evidence = research["references"][0]["evidence"]
            kwargs = {"baseline": chain["baseline"], "evidence_dir": chain["evidence_dir"]}
            evidence.pop("dimensions")
            omitted = rm.validate_research(research, **kwargs)
            evidence["dimensions"] = None
            self.assertEqual(rm.validate_research(research, **kwargs), omitted)
            evidence["dimensions"] = [999, 999]
            with self.assertRaisesRegex(ValueError, "dimensions mismatch"):
                rm.validate_research(research, **kwargs)

    def test_tampered_or_stale_evidence_breaks_every_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chain = build_verified_chain(Path(tmp))
            # Tamper with 1 evidence file on disk after research/target/roadmap were authored
            (chain["evidence_dir"] / "linear-inbox.png").write_bytes(make_png(128, 96, seed=99))

            with self.assertRaisesRegex(ValueError, "SHA-256|byte_size"):
                rm.validate_research(chain["research"], baseline=chain["baseline"], evidence_dir=chain["evidence_dir"])
            with self.assertRaisesRegex(ValueError, "SHA-256|byte_size"):
                rm.pre_prototype_gate(chain["research"], baseline=chain["baseline"], evidence_dir=chain["evidence_dir"])
            with self.assertRaisesRegex(ValueError, "SHA-256|byte_size"):
                rm.validate_target(
                    chain["target"],
                    baseline=chain["baseline"],
                    research=chain["research"],
                    evidence_dir=chain["evidence_dir"],
                )
            with self.assertRaisesRegex(ValueError, "SHA-256|byte_size"):
                rm.compile_roadmap_to_plan(
                    roadmap=chain["roadmap"],
                    target=chain["target"],
                    baseline=chain["baseline"],
                    research=chain["research"],
                    evidence_dir=chain["evidence_dir"],
                    goal="Blocked by tampered evidence",
                    default_check=["python3", "-m", "unittest"],
                )

    def test_evidence_age_staleness_and_future_timestamp_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chain = build_verified_chain(Path(tmp))
            ref_time = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
            # Captured 2026-12-17T18:00:00Z -> fresh within 7 days
            rm.pre_prototype_gate(
                chain["research"],
                baseline=chain["baseline"],
                evidence_dir=chain["evidence_dir"],
                max_evidence_age_days=7,
                now=ref_time,
            )
            # Stale when checked 45 days later
            with self.assertRaisesRegex(ValueError, "stale"):
                rm.pre_prototype_gate(
                    chain["research"],
                    baseline=chain["baseline"],
                    evidence_dir=chain["evidence_dir"],
                    max_evidence_age_days=30,
                    now=ref_time + timedelta(days=45),
                )
            # Future timestamp rejected
            with self.assertRaisesRegex(ValueError, "future"):
                rm.pre_prototype_gate(
                    chain["research"],
                    baseline=chain["baseline"],
                    evidence_dir=chain["evidence_dir"],
                    max_evidence_age_days=30,
                    now=ref_time - timedelta(days=3),
                )

    def test_target_v3_traceability_and_prototype_frame_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chain = build_verified_chain(Path(tmp))
            kw = dict(
                baseline=chain["baseline"],
                research=chain["research"],
                evidence_dir=chain["evidence_dir"],
                prototype_dir=chain["prototype_dir"],
            )

            # Reference pattern citing unknown reference_id
            bad_ref = copy.deepcopy(chain["target"])
            bad_ref["reference_patterns"][0]["reference_id"] = "invented-ref"
            with self.assertRaisesRegex(ValueError, "unknown research reference"):
                rm.validate_target(bad_ref, **kw)

            # Reference patterns citing only 1 external source
            one_source = copy.deepcopy(chain["target"])
            one_source["reference_patterns"][1]["reference_id"] = "linear-inbox"
            with self.assertRaisesRegex(ValueError, "two distinct external sources"):
                rm.validate_target(one_source, **kw)

            # Dropping a banned cliché from target anti_patterns_banned
            dropped_cliche = copy.deepcopy(chain["target"])
            dropped_cliche["anti_patterns_banned"] = dropped_cliche["anti_patterns_banned"][1:]
            with self.assertRaisesRegex(ValueError, "banned_cliches"):
                rm.validate_target(dropped_cliche, **kw)

            # Missing an anti_slop_compliance item
            missing_check = copy.deepcopy(chain["target"])
            missing_check["anti_slop_compliance"] = missing_check["anti_slop_compliance"][:1]
            with self.assertRaisesRegex(ValueError, "anti_slop_compliance"):
                rm.validate_target(missing_check, **kw)

            # Reusing external reference artifact SHA as prototype frame_sha256
            reused_ref = copy.deepcopy(chain["target"])
            reused_ref["direction_prototypes"][0]["frame_sha256"] = chain["research"]["references"][0]["artifact_sha256"]
            with self.assertRaisesRegex(ValueError, "cannot reuse an external research reference"):
                rm.validate_target(reused_ref, baseline=chain["baseline"], research=chain["research"], evidence_dir=chain["evidence_dir"])

            # Missing visual_system.materials or placeholder chosen_rationale rejected
            no_materials = copy.deepcopy(chain["target"])
            no_materials["visual_system"].pop("materials")
            with self.assertRaisesRegex(ValueError, "materials"):
                rm.validate_target(no_materials, **kw)

            todo_rationale = copy.deepcopy(chain["target"])
            todo_rationale["chosen_rationale"] = "TODO: explain later why we chose split"
            with self.assertRaisesRegex(ValueError, "placeholder"):
                rm.validate_target(todo_rationale, **kw)

            # Tampered prototype frame bytes on disk
            (chain["prototype_dir"] / "dir-split.png").write_bytes(make_png(160, 120, seed=77))
            with self.assertRaisesRegex(ValueError, "prototype frame SHA-256 mismatch"):
                rm.validate_target(chain["target"], **kw)

    def test_anti_downgrade_blocks_all_legacy_bypass_combinations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chain = build_verified_chain(Path(tmp))
            legacy_v1 = example_documents()
            legacy_v2 = example_v2_documents("web")

            # Existing legacy fixtures still validate cleanly when not in strict verified mode
            self.assertEqual(rm.validate_target(legacy_v1["target"]), legacy_v1["target"])
            self.assertEqual(
                rm.validate_target(legacy_v2["target"], baseline=legacy_v2["baseline"], research=legacy_v2["research"]),
                legacy_v2["target"],
            )

            # Pre-prototype gate rejects v1 research
            with self.assertRaisesRegex(ValueError, "legacy v1 downgrade forbidden"):
                rm.pre_prototype_gate(legacy_v2["research"], baseline=legacy_v2["baseline"], evidence_dir=chain["evidence_dir"])

            # Passing evidence_dir with legacy v1 research rejected
            with self.assertRaisesRegex(ValueError, "schema_version 2"):
                rm.validate_research(legacy_v2["research"], baseline=legacy_v2["baseline"], evidence_dir=chain["evidence_dir"])

            # Omitting evidence_dir with v2 research / v3 target rejected
            with self.assertRaisesRegex(ValueError, "requires evidence_dir"):
                rm.validate_research(chain["research"], baseline=chain["baseline"])
            with self.assertRaisesRegex(ValueError, "requires evidence_dir"):
                rm.validate_target(chain["target"], baseline=chain["baseline"], research=chain["research"])

            # research v2 paired with legacy target v1 or v2 rejected
            with self.assertRaisesRegex(ValueError, "legacy target downgrade forbidden"):
                rm.validate_target(legacy_v1["target"], baseline=chain["baseline"], research=chain["research"], evidence_dir=chain["evidence_dir"])
            with self.assertRaisesRegex(ValueError, "legacy target downgrade forbidden"):
                rm.validate_target(legacy_v2["target"], baseline=chain["baseline"], research=chain["research"], evidence_dir=chain["evidence_dir"])

            # target v3 paired with legacy research v1 rejected
            with self.assertRaisesRegex(ValueError, "legacy v1 research downgrade forbidden"):
                rm.validate_target(chain["target"], baseline=chain["baseline"], research=legacy_v2["research"], evidence_dir=chain["evidence_dir"])

            # target v3 paired with legacy roadmap v1 rejected
            downgraded_roadmap = copy.deepcopy(legacy_v2["roadmap"])
            downgraded_roadmap["target_sha256"] = digest(chain["target"])
            with self.assertRaisesRegex(ValueError, "legacy roadmap downgrade forbidden"):
                rm.validate_roadmap(
                    downgraded_roadmap,
                    target=chain["target"],
                    baseline=chain["baseline"],
                    research=chain["research"],
                    evidence_dir=chain["evidence_dir"],
                )

            # roadmap v2 paired with legacy target v2 rejected
            with self.assertRaisesRegex(ValueError, "legacy target downgrade forbidden"):
                rm.validate_roadmap(
                    chain["roadmap"],
                    target=legacy_v2["target"],
                    baseline=legacy_v2["baseline"],
                    research=legacy_v2["research"],
                )

            # require_verified_research blocks legacy compile-plan downgrade
            with self.assertRaisesRegex(ValueError, "legacy downgrade forbidden"):
                rm.compile_roadmap_to_plan(
                    roadmap=legacy_v2["roadmap"],
                    target=legacy_v2["target"],
                    baseline=legacy_v2["baseline"],
                    research=legacy_v2["research"],
                    require_verified_research=True,
                    goal="Should not downgrade",
                    default_check=["python3", "-m", "unittest"],
                )

            # Tampering roadmap evidence_manifest_sha256 fails closed
            tampered_roadmap = copy.deepcopy(chain["roadmap"])
            tampered_roadmap["evidence_manifest_sha256"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "evidence_manifest_sha256"):
                rm.validate_roadmap(
                    tampered_roadmap,
                    target=chain["target"],
                    baseline=chain["baseline"],
                    research=chain["research"],
                    evidence_dir=chain["evidence_dir"],
                    prototype_dir=chain["prototype_dir"],
                )


class OfflineCliSmokeTests(unittest.TestCase):
    def test_end_to_end_offline_cli_workflow_and_forwarded_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            chain = build_verified_chain(tmp_path)
            for name in ("baseline", "research", "target", "roadmap"):
                (tmp_path / f"{name}.json").write_text(json.dumps(chain[name], indent=2), encoding="utf-8")

            def run_roadmap(*args: str, expected: int = 0) -> subprocess.CompletedProcess:
                proc = subprocess.run(
                    [sys.executable, str(SCRIPT_DIR / "nestra_ui.py"), "product", *args],
                    cwd=tmp,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(proc.returncode, expected, proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                return proc

            # 1. inspect-evidence offline
            insp = json.loads(run_roadmap("inspect-evidence", "--evidence-dir", "evidence", "--all").stdout)
            self.assertEqual(insp["count"], 2)

            # 2. init-research scaffold -> fails gate until TODOs authored
            run_roadmap(
                "init-research",
                "--baseline", "baseline.json",
                "--evidence-dir", "evidence",
                "--reference", "linear=linear-inbox.png=https://linear.app/features",
                "--reference", "things=things-editorial.png=https://culturedcode.com/things/",
                "--captured-at", "2026-12-17T18:00:00Z",
                "--out", "scaffold.json",
            )
            fail_scaffold = run_roadmap(
                "pre-prototype-gate",
                "--research", "scaffold.json",
                "--baseline", "baseline.json",
                "--evidence-dir", "evidence",
                expected=2,
            )
            self.assertIn("placeholder", fail_scaffold.stderr)

            # 3. pre-prototype-gate passes authored research.json
            gate = json.loads(
                run_roadmap(
                    "pre-prototype-gate",
                    "--research", "research.json",
                    "--baseline", "baseline.json",
                    "--evidence-dir", "evidence",
                ).stdout
            )
            self.assertEqual(gate["status"], "PASS")

            # 4. Existing forwarded nestra_baseline.py validate-research --gate also works
            fwd = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_DIR / "nestra_baseline.py"),
                    "validate-research",
                    "--research", "research.json",
                    "--baseline", "baseline.json",
                    "--evidence-dir", "evidence",
                    "--gate",
                    "--json",
                ],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(fwd.returncode, 0, fwd.stderr)
            self.assertEqual(json.loads(fwd.stdout)["research_sha256"], gate["research_sha256"])

            # 5. validate-target, validate-roadmap, compile-plan with --require-verified-research & --prototype-dir
            run_roadmap(
                "validate-target",
                "--target", "target.json",
                "--baseline", "baseline.json",
                "--research", "research.json",
                "--evidence-dir", "evidence",
                "--prototype-dir", "prototypes",
                "--require-verified-research",
            )
            run_roadmap(
                "validate-roadmap",
                "--roadmap", "roadmap.json",
                "--target", "target.json",
                "--baseline", "baseline.json",
                "--research", "research.json",
                "--evidence-dir", "evidence",
                "--prototype-dir", "prototypes",
                "--require-verified-research",
            )
            run_roadmap(
                "compile-plan",
                "--baseline", "baseline.json",
                "--research", "research.json",
                "--target", "target.json",
                "--roadmap", "roadmap.json",
                "--evidence-dir", "evidence",
                "--prototype-dir", "prototypes",
                "--require-verified-research",
                "--goal", "Deliver researched editorial review workspace",
                "--default-check", '["python3","-m","unittest"]',
                "--out", "plan.json",
            )
            plan = json.loads((tmp_path / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan["product_upgrade"]["research_sha256"], gate["research_sha256"])

            # 6. Tampering evidence on disk fails CLI compile-plan cleanly
            (tmp_path / "evidence" / "things-editorial.png").write_bytes(make_png(144, 108, seed=123))
            tampered = run_roadmap(
                "compile-plan",
                "--baseline", "baseline.json",
                "--research", "research.json",
                "--target", "target.json",
                "--roadmap", "roadmap.json",
                "--evidence-dir", "evidence",
                "--require-verified-research",
                "--goal", "Should fail on tampered evidence",
                "--default-check", '["python3","-m","unittest"]',
                expected=2,
            )
            self.assertIn("SHA-256", tampered.stderr)

            # 7. Symlinked JSON input rejected cleanly by CLI
            sym_res = tmp_path / "sym-research.json"
            sym_res.symlink_to(tmp_path / "research.json")
            sym_fail = run_roadmap(
                "validate-research",
                "--research", "sym-research.json",
                "--baseline", "baseline.json",
                "--evidence-dir", "evidence",
                expected=2,
            )
            self.assertIn("symlink", sym_fail.stderr)

    def test_no_arbitrary_url_fetching_imports_present(self) -> None:
        source = (SCRIPT_DIR / "nestra_roadmap.py").read_text(encoding="utf-8")
        for forbidden in ("urllib.request", "urlopen", "http.client", "import requests", "import httpx"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
