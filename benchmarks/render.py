#!/usr/bin/env python3
"""Generate a self-contained, zero-dependency blind-voting HTML Arena from a run manifest."""

from __future__ import annotations

import base64
import html
import json
from typing import Any


LANE_LABELS = {
    "neon": "Gemini 4 Neon (SOLO)",
    "astra": "GPT-6.3 Astra (SOLO)",
    "challenge": "Nestra CHALLENGE (Neon + Astra)",
    "blind": "Nestra BLIND (Neon + Astra)",
    "negotiate": "Nestra NEGOTIATE (Symmetric P2P Mutual Sign-Off)",
    "diverge": "Nestra DIVERGE (Creative Anti-Cliché)",
    "craft": "Nestra CRAFT (RHPI: Research → Harness → Iterate)",
}


def _safe_json_for_script(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def _b64_utf8(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _svg_data_uri(svg_text: str) -> str:
    return f"data:image/svg+xml;base64,{_b64_utf8(svg_text)}"


def render_arena_html(manifest: dict[str, Any]) -> str:
    """Build a standalone HTML5 blind evaluation page."""
    run_id = manifest.get("run_id", "unknown")
    title = manifest.get("title", "Nestra Arena")
    prompt = manifest.get("prompt", "")
    artifact_type = manifest.get("artifact_type", "markdown")
    candidates = manifest.get("candidates", [])

    # Prepare client payload (identities live in payload, strictly hidden until vote/reveal)
    client_candidates = []
    for c in candidates:
        entry = {
            "blind_id": c.get("blind_id", "?"),
            "lane": c.get("lane", "unknown"),
            "lane_label": LANE_LABELS.get(c.get("lane", ""), c.get("lane", "unknown")),
            "status": c.get("status", "error"),
            "error": c.get("error", ""),
            "duration_seconds": c.get("duration_seconds", 0),
            "artifact": "" if artifact_type == "html" else c.get("artifact", ""),
            "artifact_b64": _b64_utf8(c["artifact"]) if artifact_type == "html" and c.get("artifact") else "",
            "svg_uri": _svg_data_uri(c["artifact"]) if artifact_type == "svg" and c.get("artifact") else "",
            "artifact_meta": c.get("artifact_meta", {}),
            "test_report": c.get("test_report"),
            "critique": c.get("critique", ""),
            "trace": c.get("trace", []),
        }
        client_candidates.append(entry)

    payload = {
        "run_id": run_id,
        "created_at": manifest.get("created_at", ""),
        "title": title,
        "prompt": prompt,
        "artifact_type": artifact_type,
        "candidates": client_candidates,
    }

    safe_title = html.escape(title)
    safe_type = html.escape(artifact_type.upper())
    safe_prompt = html.escape(prompt)
    payload_json = _safe_json_for_script(payload)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Nestra Arena — {safe_title}</title>
<style>
  :root {{
    --bg: #0b0e14;
    --surface: #121722;
    --surface-2: #192131;
    --border: #263147;
    --text: #e6edf7;
    --muted: #8b9bb4;
    --accent: #6ee7b7;
    --accent-2: #60a5fa;
    --warn: #fbbf24;
    --danger: #f87171;
    --radius: 14px;
    --font: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: var(--font);
    background: var(--bg);
    color: var(--text);
    line-height: 1.5;
  }}
  header {{
    position: sticky;
    top: 0;
    z-index: 20;
    background: rgba(11, 14, 20, 0.92);
    backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border);
    padding: 16px 24px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }}
  .brand {{
    display: flex;
    align-items: center;
    gap: 12px;
  }}
  .pill {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.04em;
    padding: 4px 10px;
    border-radius: 999px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--accent-2);
  }}
  .pill.blind {{ color: var(--warn); border-color: rgba(251,191,36,0.35); }}
  .pill.revealed {{ color: var(--accent); border-color: rgba(110,231,183,0.4); }}
  h1 {{ margin: 0; font-size: 18px; font-weight: 700; }}
  .controls {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }}
  button {{
    font-family: var(--font);
    font-size: 13px;
    font-weight: 600;
    padding: 8px 14px;
    border-radius: 10px;
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--text);
    cursor: pointer;
    transition: all 0.15s ease;
  }}
  button:hover:not(:disabled) {{ border-color: var(--accent-2); transform: translateY(-1px); }}
  button:disabled {{ opacity: 0.45; cursor: not-allowed; }}
  button.primary {{
    background: linear-gradient(135deg, #10b981, #3b82f6);
    border: none;
    color: #061018;
  }}
  button.active {{
    border-color: var(--accent);
    background: rgba(110, 231, 183, 0.14);
    color: var(--accent);
  }}
  main {{
    max-width: 1680px;
    margin: 0 auto;
    padding: 20px 24px 64px;
  }}
  details.prompt-box {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 12px 16px;
    margin-bottom: 20px;
  }}
  details.prompt-box summary {{
    cursor: pointer;
    font-weight: 600;
    color: var(--muted);
    font-size: 13px;
  }}
  details.prompt-box pre {{
    margin: 12px 0 0;
    white-space: pre-wrap;
    font-family: var(--mono);
    font-size: 12.5px;
    color: var(--text);
  }}
  .toolbar {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 18px;
  }}
  .grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
    gap: 16px;
  }}
  .card {{
    background: var(--surface);
    border: 2px solid var(--border);
    border-radius: var(--radius);
    overflow: hidden;
    display: flex;
    flex-direction: column;
    transition: border-color 0.2s ease, box-shadow 0.2s ease;
  }}
  .card.selected {{
    border-color: var(--accent);
    box-shadow: 0 0 0 3px rgba(110, 231, 183, 0.16);
  }}
  .card-head {{
    padding: 14px 16px;
    border-bottom: 1px solid var(--border);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
  }}
  .cand-title {{
    font-size: 15px;
    font-weight: 700;
    display: flex;
    align-items: center;
    gap: 8px;
  }}
  .badge-ok {{ color: var(--accent); font-size: 12px; font-weight: 600; }}
  .badge-warn {{ color: var(--warn); font-size: 12px; font-weight: 600; }}
  .badge-err {{ color: var(--danger); font-size: 12px; font-weight: 600; }}
  .reveal-banner {{
    display: none;
    padding: 10px 16px;
    background: rgba(96, 165, 250, 0.12);
    border-bottom: 1px solid var(--border);
    font-size: 13px;
  }}
  .reveal-banner.show {{ display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; align-items: center; }}
  .stage {{
    position: relative;
    min-height: 300px;
    background: #ffffff;
    border-bottom: 1px solid var(--border);
  }}
  .stage.bg-dark {{ background: #0f172a; }}
  .stage.bg-check {{
    background-image: linear-gradient(45deg, #cbd5e1 25%, transparent 25%),
      linear-gradient(-45deg, #cbd5e1 25%, transparent 25%),
      linear-gradient(45deg, transparent 75%, #cbd5e1 75%),
      linear-gradient(-45deg, transparent 75%, #cbd5e1 75%);
    background-size: 20px 20px;
    background-position: 0 0, 0 10px, 10px -10px, -10px 0px;
    background-color: #f8fafc;
  }}
  .svg-hero {{
    display: flex;
    align-items: center;
    justify-content: center;
    min-height: 320px;
    padding: 16px;
  }}
  .svg-split {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    min-height: 300px;
  }}
  .svg-split > div {{
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 20px;
  }}
  .svg-split .s-light {{ background: #ffffff; }}
  .svg-split .s-dark {{ background: #0f172a; }}
  .svg-hero img {{
    max-width: 100%;
    max-height: 340px;
    object-fit: contain;
  }}
  .svg-split img {{
    max-width: 100%;
    max-height: 260px;
    object-fit: contain;
  }}
  .scale-strip {{
    display: flex;
    align-items: center;
    justify-content: space-around;
    gap: 12px;
    padding: 10px 14px;
    background: var(--surface-2);
    border-bottom: 1px solid var(--border);
    font-size: 11px;
    color: var(--muted);
  }}
  .scale-item {{
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 4px;
  }}
  .scale-box {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    background: #ffffff;
    border-radius: 6px;
    padding: 4px;
    border: 1px solid var(--border);
  }}
  .scale-box.dark {{ background: #0f172a; }}
  .iframe-wrap {{
    width: 100%;
    height: 440px;
    background: #ffffff;
    display: flex;
    justify-content: center;
  }}
  .iframe-wrap iframe {{
    width: 100%;
    height: 100%;
    border: 0;
    background: #ffffff;
  }}
  .iframe-wrap.mobile {{ background: #0f172a; padding: 12px; }}
  .iframe-wrap.mobile iframe {{
    width: 390px;
    border-radius: 14px;
    border: 1px solid var(--border);
  }}
  .code-stage {{
    background: #0d1117;
    color: #e6edf3;
    max-height: 440px;
    overflow: auto;
    padding: 16px;
    font-family: var(--mono);
    font-size: 12px;
    white-space: pre;
  }}
  .md-stage {{
    background: var(--surface);
    color: var(--text);
    max-height: 440px;
    overflow: auto;
    padding: 18px;
    font-size: 13.5px;
    white-space: pre-wrap;
  }}
  .error-stage {{
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    min-height: 220px;
    padding: 24px;
    background: rgba(248, 113, 113, 0.06);
    color: var(--danger);
    text-align: center;
    font-size: 13px;
  }}
  .vote-panel {{
    padding: 14px 16px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}
  .sliders {{
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 10px;
  }}
  .slider-box {{
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: 11.5px;
    color: var(--muted);
  }}
  .slider-box strong {{ color: var(--text); }}
  input[type="range"] {{ width: 100%; accent-color: var(--accent-2); }}
  .meta-details {{
    padding: 0 16px 14px;
    font-size: 12px;
    color: var(--muted);
  }}
  .meta-details pre {{
    background: #0d1117;
    padding: 10px;
    border-radius: 8px;
    overflow: auto;
    max-height: 240px;
    color: var(--text);
    font-family: var(--mono);
    font-size: 11.5px;
    white-space: pre-wrap;
  }}
  .export-box {{
    display: none;
    margin-top: 24px;
    background: var(--surface);
    border: 1px solid var(--accent);
    border-radius: var(--radius);
    padding: 18px 20px;
  }}
  .export-box.show {{ display: block; }}
  .export-box pre {{
    background: #0d1117;
    padding: 12px;
    border-radius: 10px;
    overflow: auto;
    font-family: var(--mono);
    font-size: 12px;
    color: var(--accent);
  }}
  .modal {{
    display: none;
    position: fixed;
    inset: 0;
    z-index: 50;
    background: rgba(0, 0, 0, 0.85);
    padding: 20px;
    flex-direction: column;
  }}
  .modal.open {{ display: flex; }}
  .modal-bar {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 10px;
  }}
  .modal iframe {{
    flex: 1;
    width: 100%;
    border: 1px solid var(--border);
    border-radius: 12px;
    background: #ffffff;
  }}
</style>
</head>
<body>
<header>
  <div class="brand">
    <span class="pill">NESTRA ARENA</span>
    <span class="pill">{safe_type}</span>
    <h1>{safe_title}</h1>
    <span id="mode-pill" class="pill blind">🔒 Blind Mode — Vote to Reveal</span>
  </div>
  <div class="controls">
    <button id="reveal-btn" class="primary" disabled>🔓 Cast Blind Vote &amp; Reveal Models</button>
    <button id="peek-btn" title="Reveal without casting a winner vote">Peek Anyway</button>
  </div>
</header>

<main>
  <details class="prompt-box">
    <summary>Task Prompt (click to expand)</summary>
    <pre>{safe_prompt}</pre>
  </details>

  <div id="view-toolbar" class="toolbar"></div>
  <div id="arena-grid" class="grid"></div>

  <section id="export-box" class="export-box">
    <h2 style="margin:0 0 8px;font-size:16px;">Vote Recorded — Add to Leaderboard</h2>
    <p style="margin:0 0 10px;font-size:13px;color:var(--muted);">
      Copy this single-line JSONL record into <code>benchmarks/votes.jsonl</code>, then run <code>python3 benchmarks/leaderboard.py</code>.
    </p>
    <pre id="vote-json"></pre>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px;">
      <button id="copy-vote-btn" class="primary">Copy JSONL Line</button>
      <button id="copy-cmd-btn">Copy Shell Append Command</button>
      <button id="download-vote-btn">Download vote.json</button>
    </div>
  </section>
</main>

<div id="fs-modal" class="modal">
  <div class="modal-bar">
    <strong id="fs-title">Fullscreen Preview</strong>
    <button id="fs-close">Close (Esc)</button>
  </div>
  <iframe id="fs-iframe" sandbox="allow-scripts"></iframe>
</div>

<script>
const ARENA = {payload_json};

const isLargeIllustration = ARENA.artifact_type === "svg" && ARENA.candidates.some(c => (c.artifact_meta && c.artifact_meta.bytes > 4000));

const state = {{
  winnerBlindId: null,
  revealed: false,
  svgBg: isLargeIllustration ? "dark" : "split",
  htmlViewport: "desktop",
  scores: {{}},
  notes: "",
}};

ARENA.candidates.forEach(c => {{
  state.scores[c.blind_id] = {{ craft: 3, correctness: 3, originality: 3 }};
}});

function decodeUtf8B64(b64) {{
  if (!b64) return "";
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return new TextDecoder("utf-8").decode(bytes);
}}

function getArtifactText(c) {{
  if (c._decodedArtifact !== undefined) return c._decodedArtifact;
  c._decodedArtifact = c.artifact_b64 ? decodeUtf8B64(c.artifact_b64) : (c.artifact || "");
  return c._decodedArtifact;
}}

function escapeHtml(str) {{
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}}

function renderToolbar() {{
  const bar = document.getElementById("view-toolbar");
  if (ARENA.artifact_type === "svg") {{
    bar.innerHTML = `
      <div class="controls">
        <span style="font-size:12px;color:var(--muted);">SVG Stage Background:</span>
        <button data-bg="split" class="${{state.svgBg === "split" ? "active" : ""}}">Split Light / Dark</button>
        <button data-bg="light" class="${{state.svgBg === "light" ? "active" : ""}}">Light</button>
        <button data-bg="dark" class="${{state.svgBg === "dark" ? "active" : ""}}">Dark</button>
        <button data-bg="check" class="${{state.svgBg === "check" ? "active" : ""}}">Checkerboard</button>
      </div>
      <div style="font-size:12px;color:var(--muted);">Run ID: <code>${{escapeHtml(ARENA.run_id)}}</code></div>
    `;
    bar.querySelectorAll("button[data-bg]").forEach(btn => {{
      btn.addEventListener("click", () => {{
        state.svgBg = btn.dataset.bg;
        renderToolbar();
        renderCards();
      }});
    }});
  }} else if (ARENA.artifact_type === "html") {{
    bar.innerHTML = `
      <div class="controls">
        <span style="font-size:12px;color:var(--muted);">Viewport:</span>
        <button data-vp="desktop" class="${{state.htmlViewport === "desktop" ? "active" : ""}}">Desktop</button>
        <button data-vp="mobile" class="${{state.htmlViewport === "mobile" ? "active" : ""}}">Mobile (390px)</button>
      </div>
      <div style="font-size:12px;color:var(--muted);">Run ID: <code>${{escapeHtml(ARENA.run_id)}}</code></div>
    `;
    bar.querySelectorAll("button[data-vp]").forEach(btn => {{
      btn.addEventListener("click", () => {{
        state.htmlViewport = btn.dataset.vp;
        renderToolbar();
        renderCards();
      }});
    }});
  }} else {{
    bar.innerHTML = `<div style="font-size:12px;color:var(--muted);">Run ID: <code>${{escapeHtml(ARENA.run_id)}}</code></div>`;
  }}
}}

function renderStage(c) {{
  if (c.status !== "ok") {{
    const errText = state.revealed
      ? (c.error || "No output produced.")
      : "Diagnostics hidden during blind evaluation — reveal models to inspect failure details.";
    return `<div class="error-stage">
      <strong>Candidate unavailable (${{escapeHtml(c.status)}})</strong>
      <p style="margin:6px 0 0;color:var(--muted);">${{escapeHtml(errText)}}</p>
    </div>`;
  }}

  if (ARENA.artifact_type === "svg") {{
    const uri = c.svg_uri;
    let heroHtml = "";
    if (state.svgBg === "split") {{
      heroHtml = `<div class="svg-split">
        <div class="s-light"><img src="${{uri}}" alt="Candidate ${{c.blind_id}} light" /></div>
        <div class="s-dark"><img src="${{uri}}" alt="Candidate ${{c.blind_id}} dark" /></div>
      </div>`;
    }} else {{
      const cls = state.svgBg === "dark" ? "bg-dark" : state.svgBg === "check" ? "bg-check" : "";
      heroHtml = `<div class="stage ${{cls}}"><div class="svg-hero"><img src="${{uri}}" alt="Candidate ${{c.blind_id}}" /></div></div>`;
    }}
    const scaleStrip = isLargeIllustration ? "" : `
      <div class="scale-strip">
        <div class="scale-item"><span class="scale-box"><img src="${{uri}}" width="48" height="48" /></span><span>48px</span></div>
        <div class="scale-item"><span class="scale-box"><img src="${{uri}}" width="32" height="32" /></span><span>32px</span></div>
        <div class="scale-item"><span class="scale-box"><img src="${{uri}}" width="16" height="16" /></span><span>16px favicon</span></div>
        <div class="scale-item"><span class="scale-box dark"><img src="${{uri}}" width="24" height="24" /></span><span>24px dark</span></div>
      </div>
    `;
    return `${{heroHtml}}${{scaleStrip}}`;
  }}

  if (ARENA.artifact_type === "html") {{
    return `<div class="iframe-wrap ${{state.htmlViewport === "mobile" ? "mobile" : ""}}">
      <iframe sandbox="allow-scripts" data-cand="${{c.blind_id}}"></iframe>
    </div>`;
  }}

  if (ARENA.artifact_type === "code") {{
    return `<div class="code-stage">${{escapeHtml(c.artifact)}}</div>`;
  }}

  return `<div class="md-stage">${{escapeHtml(c.artifact)}}</div>`;
}}

function renderObjectiveBadge(c) {{
  if (c.status !== "ok") {{
    return `<span class="badge-err">${{escapeHtml(c.status)}}</span>`;
  }}
  if (ARENA.artifact_type === "svg") {{
    const m = c.artifact_meta || {{}};
    const ok = m.valid_svg_xml && m.has_viewbox;
    return `<span class="${{ok ? "badge-ok" : "badge-warn"}}">${{ok ? "✓ valid SVG + viewBox" : "⚠ SVG check"}} (${{m.bytes || 0}} B)</span>`;
  }}
  if (ARENA.artifact_type === "code" && c.test_report && c.test_report.ran) {{
    const tr = c.test_report;
    return `<span class="${{tr.all_passed ? "badge-ok" : "badge-err"}}">${{tr.all_passed ? "✓" : "✗"}} Hidden tests: ${{tr.passed}}/${{tr.total}}</span>`;
  }}
  const bytes = (c.artifact_meta && c.artifact_meta.bytes) || c.artifact.length;
  return `<span class="badge-ok">${{bytes}} B</span>`;
}}

function renderCards() {{
  const grid = document.getElementById("arena-grid");
  grid.innerHTML = "";

  ARENA.candidates.forEach(c => {{
    const card = document.createElement("article");
    card.className = "card" + (state.winnerBlindId === c.blind_id ? " selected" : "");
    const sc = state.scores[c.blind_id];

    const traceSummary = (c.trace || [])
      .map(t => `${{t.step}}(${{t.model}}, ${{t.duration_seconds}}s${{t.verdict ? `, ${{t.verdict}}` : ""}}${{t.visual_screenshot ? ", +PNG" : ""}})`)
      .join(" → ");

    const negotiatePill = (state.revealed && c.artifact_meta && c.artifact_meta.negotiate_sign_off)
      ? `<span class="${{c.artifact_meta.negotiate_sign_off === "APPROVED" ? "badge-ok" : "badge-warn"}}" style="margin-left:8px;">${{c.artifact_meta.negotiate_sign_off === "APPROVED" ? "✓ 2/2 SIGN_OFF" : "⚠ ESCALATED (VETO)"}}</span>`
      : "";

    const fsBtn = (ARENA.artifact_type === "html" && c.status === "ok")
      ? `<button data-fs="${{c.blind_id}}" style="padding:4px 10px;font-size:12px;">⤢ Fullscreen</button>`
      : "";

    const critiqueTitle = c.lane === "negotiate"
      ? "Symmetric Negotiation Trace (ADOPT / DEFEND / VETO / SIGN_OFF)"
      : "Blind Partner Critique / Synthesis Notes";

    const critiqueBlock = (state.revealed && c.critique)
      ? `<details class="meta-details"><summary style="cursor:pointer;color:var(--accent-2);">${{critiqueTitle}}</summary><pre>${{escapeHtml(c.critique)}}</pre></details>`
      : "";

    const testBlock = (c.test_report && c.test_report.output)
      ? `<details class="meta-details"><summary style="cursor:pointer;">Hidden Test Output (${{c.test_report.passed}}/${{c.test_report.total}})</summary><pre>${{escapeHtml(c.test_report.output)}}</pre></details>`
      : "";

    const sourceBlock = (ARENA.artifact_type === "svg" || ARENA.artifact_type === "html") && c.status === "ok"
      ? `<details class="meta-details"><summary style="cursor:pointer;">Inspect Source</summary><pre>${{escapeHtml(getArtifactText(c))}}</pre></details>`
      : "";

    card.innerHTML = `
      <div class="card-head">
        <div class="cand-title">
          <span>Candidate ${{escapeHtml(c.blind_id)}}</span>
          ${{renderObjectiveBadge(c)}}
        </div>
        <div class="controls">
          ${{fsBtn}}
          <button data-pick="${{c.blind_id}}" class="${{state.winnerBlindId === c.blind_id ? "active" : ""}}" ${{c.status !== "ok" ? "disabled" : ""}}>
            ${{state.winnerBlindId === c.blind_id ? "🏆 Winner Selected" : "Pick Winner"}}
          </button>
        </div>
      </div>

      <div class="reveal-banner ${{state.revealed ? "show" : ""}}">
        <strong>${{escapeHtml(c.lane_label)}}</strong>${{negotiatePill}}
        <span style="color:var(--muted);">${{c.duration_seconds}}s · ${{escapeHtml(traceSummary || c.lane)}}</span>
      </div>

      ${{renderStage(c)}}

      <div class="vote-panel">
        <div class="sliders">
          <label class="slider-box">
            <span>Craft / Aesthetics: <strong id="v-${{c.blind_id}}-craft">${{sc.craft}}</strong>/5</span>
            <input type="range" min="1" max="5" value="${{sc.craft}}" data-score="${{c.blind_id}}:craft" ${{c.status !== "ok" ? "disabled" : ""}} />
          </label>
          <label class="slider-box">
            <span>Spec / Correctness: <strong id="v-${{c.blind_id}}-correctness">${{sc.correctness}}</strong>/5</span>
            <input type="range" min="1" max="5" value="${{sc.correctness}}" data-score="${{c.blind_id}}:correctness" ${{c.status !== "ok" ? "disabled" : ""}} />
          </label>
          <label class="slider-box">
            <span>Originality: <strong id="v-${{c.blind_id}}-originality">${{sc.originality}}</strong>/5</span>
            <input type="range" min="1" max="5" value="${{sc.originality}}" data-score="${{c.blind_id}}:originality" ${{c.status !== "ok" ? "disabled" : ""}} />
          </label>
        </div>
      </div>

      ${{critiqueBlock}}
      ${{testBlock}}
      ${{sourceBlock}}
    `;

    grid.appendChild(card);

    if (ARENA.artifact_type === "html" && c.status === "ok") {{
      const frame = card.querySelector("iframe[data-cand]");
      if (frame) frame.srcdoc = getArtifactText(c);
    }}
  }});

  grid.querySelectorAll("button[data-pick]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      state.winnerBlindId = btn.dataset.pick;
      document.getElementById("reveal-btn").disabled = false;
      renderCards();
      if (state.revealed) updateExportBox();
    }});
  }});

  grid.querySelectorAll("input[data-score]").forEach(inp => {{
    inp.addEventListener("input", () => {{
      const [bid, dim] = inp.dataset.score.split(":");
      state.scores[bid][dim] = Number(inp.value);
      const lbl = document.getElementById(`v-${{bid}}-${{dim}}`);
      if (lbl) lbl.textContent = inp.value;
      if (state.revealed) updateExportBox();
    }});
  }});

  grid.querySelectorAll("button[data-fs]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      const cand = ARENA.candidates.find(x => x.blind_id === btn.dataset.fs);
      if (!cand) return;
      document.getElementById("fs-title").textContent =
        `Candidate ${{cand.blind_id}}` + (state.revealed ? ` — ${{cand.lane_label}}` : "");
      document.getElementById("fs-iframe").srcdoc = getArtifactText(cand);
      document.getElementById("fs-modal").classList.add("open");
    }});
  }});
}}

function buildVoteRecord() {{
  const winner = ARENA.candidates.find(c => c.blind_id === state.winnerBlindId);
  const scoresByLane = {{}};
  const durationsByLane = {{}};
  const lanesEvaluated = [];
  ARENA.candidates.forEach(c => {{
    if (c.status === "ok") {{
      lanesEvaluated.push(c.lane);
      scoresByLane[c.lane] = state.scores[c.blind_id];
      durationsByLane[c.lane] = c.duration_seconds;
    }}
  }});
  return {{
    ts: new Date().toISOString().slice(0, 10),
    run_id: ARENA.run_id,
    title: ARENA.title,
    artifact_type: ARENA.artifact_type,
    lanes: lanesEvaluated,
    winner_lane: winner ? winner.lane : null,
    winner_blind_id: state.winnerBlindId,
    scores: scoresByLane,
    durations_seconds: durationsByLane,
  }};
}}

function updateExportBox() {{
  const box = document.getElementById("export-box");
  const record = buildVoteRecord();
  const line = JSON.stringify(record);
  document.getElementById("vote-json").textContent = line;
  box.classList.add("show");
}}

function reveal(requireVote) {{
  if (requireVote && !state.winnerBlindId) return;
  state.revealed = true;
  const pill = document.getElementById("mode-pill");
  pill.className = "pill revealed";
  pill.textContent = "🔓 Models Revealed";
  renderCards();
  if (state.winnerBlindId) updateExportBox();
}}

document.getElementById("reveal-btn").addEventListener("click", () => reveal(true));
document.getElementById("peek-btn").addEventListener("click", () => reveal(false));

document.getElementById("copy-vote-btn").addEventListener("click", async () => {{
  const text = document.getElementById("vote-json").textContent;
  await navigator.clipboard.writeText(text);
  document.getElementById("copy-vote-btn").textContent = "✓ Copied JSONL";
  setTimeout(() => document.getElementById("copy-vote-btn").textContent = "Copy JSONL Line", 1800);
}});

document.getElementById("copy-cmd-btn").addEventListener("click", async () => {{
  const text = document.getElementById("vote-json").textContent.replaceAll("'", "'\\''");
  const cmd = `printf '%s\\n' '${{text}}' >> benchmarks/votes.jsonl && python3 benchmarks/leaderboard.py`;
  await navigator.clipboard.writeText(cmd);
  document.getElementById("copy-cmd-btn").textContent = "✓ Copied Command";
  setTimeout(() => document.getElementById("copy-cmd-btn").textContent = "Copy Shell Append Command", 1800);
}});

document.getElementById("download-vote-btn").addEventListener("click", () => {{
  const text = document.getElementById("vote-json").textContent + "\\n";
  const blob = new Blob([text], {{ type: "application/json" }});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `vote-${{ARENA.run_id}}.json`;
  a.click();
}});

document.getElementById("fs-close").addEventListener("click", () => {{
  document.getElementById("fs-modal").classList.remove("open");
}});
window.addEventListener("keydown", (e) => {{
  if (e.key === "Escape") document.getElementById("fs-modal").classList.remove("open");
}});

renderToolbar();
renderCards();
</script>
</body>
</html>
"""
