#!/usr/bin/env python3
"""Deterministic pixel & geometry visual harness for Nestra RHPI / CRAFT mode (Python stdlib + Playwright)."""

from __future__ import annotations

import math
import re
import shutil
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png_rgb(png_path: Path) -> tuple[int, int, list[tuple[int, int, int]]]:
    """Decode an 8-bit non-interlaced PNG (Gray, RGB, GrayA, RGBA) into RGB tuples using pure stdlib."""
    data = png_path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Not a valid PNG file")

    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat_chunks: list[bytes] = []

    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", chunk)
        elif ctype == b"IDAT":
            idat_chunks.append(chunk)
        elif ctype == b"IEND":
            break

    if bit_depth != 8 or interlace != 0:
        raise ValueError(f"Unsupported PNG format: bit_depth={bit_depth}, interlace={interlace}")

    channels_map = {0: 1, 2: 3, 4: 2, 6: 4}
    if color_type not in channels_map:
        raise ValueError(f"Unsupported PNG color_type={color_type}")
    bpp = channels_map[color_type]
    stride = width * bpp

    raw = zlib.decompress(b"".join(idat_chunks))
    prev = bytearray(stride)
    pixels: list[tuple[int, int, int]] = []
    idx = 0

    for _y in range(height):
        ftype = raw[idx]
        idx += 1
        row = bytearray(raw[idx : idx + stride])
        idx += stride

        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                row[i] = (row[i] + ((a + b) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(a, b, c)) & 0xFF
        elif ftype != 0:
            raise ValueError(f"Unknown PNG filter type {ftype}")

        prev = row
        if color_type == 2:
            for i in range(0, stride, 3):
                pixels.append((row[i], row[i + 1], row[i + 2]))
        elif color_type == 6:
            for i in range(0, stride, 4):
                pixels.append((row[i], row[i + 1], row[i + 2]))
        elif color_type == 0:
            for i in range(stride):
                v = row[i]
                pixels.append((v, v, v))
        elif color_type == 4:
            for i in range(0, stride, 2):
                v = row[i]
                pixels.append((v, v, v))

    return width, height, pixels


def _rel_luminance(rgb: tuple[int, int, int]) -> float:
    def lin(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def wcag_contrast(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
    l1 = _rel_luminance(c1)
    l2 = _rel_luminance(c2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def _color_dist(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])


def _render_svg_single_bg(svg_text: str, bg_hex: str, size: int, out_png: Path) -> bool:
    playwright = shutil.which("playwright")
    if not playwright:
        return False
    wrapper = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<style>html,body{{margin:0;padding:0;width:{size}px;height:{size}px;background:{bg_hex};"
        "display:flex;align-items:center;justify-content:center;overflow:hidden;}"
        f"svg{{width:{size}px;height:{size}px;display:block;}}</style></head>"
        f"<body>{svg_text}</body></html>"
    )
    with tempfile.TemporaryDirectory() as tmp:
        html_file = Path(tmp) / "stage.html"
        html_file.write_text(wrapper, encoding="utf-8")
        proc = subprocess.run(
            [
                playwright,
                "screenshot",
                "--viewport-size",
                f"{size},{size}",
                "--wait-for-timeout",
                "150",
                html_file.as_uri(),
                str(out_png),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
        return proc.returncode == 0 and out_png.is_file()


def _analyze_pixels(
    width: int,
    height: int,
    pixels: list[tuple[int, int, int]],
    bg_rgb: tuple[int, int, int],
) -> dict[str, Any]:
    fg_coords: list[tuple[int, int]] = []
    contrasts: list[float] = []
    # Ignore very faint anti-aliasing halos when measuring core ink contrast
    for idx, rgb in enumerate(pixels):
        if _color_dist(rgb, bg_rgb) > 24:
            y, x = divmod(idx, width)
            fg_coords.append((x, y))
            contrasts.append(wcag_contrast(rgb, bg_rgb))

    total = width * height
    fg_count = len(fg_coords)
    fill_ratio = fg_count / total if total else 0.0

    if not fg_coords:
        return {
            "fill_ratio": 0.0,
            "bbox_span_ratio": 0.0,
            "min_margin_ratio": 0.0,
            "center_offset_ratio": 1.0,
            "median_contrast": 1.0,
            "p25_contrast": 1.0,
        }

    xs = [p[0] for p in fg_coords]
    ys = [p[1] for p in fg_coords]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    span_x = (max_x - min_x + 1) / width
    span_y = (max_y - min_y + 1) / height
    bbox_span = max(span_x, span_y)

    margin_l = min_x / width
    margin_r = (width - 1 - max_x) / width
    margin_t = min_y / height
    margin_b = (height - 1 - max_y) / height
    min_margin = min(margin_l, margin_r, margin_t, margin_b)

    cx = sum(xs) / fg_count
    cy = sum(ys) / fg_count
    offset = math.hypot(cx - (width - 1) / 2.0, cy - (height - 1) / 2.0) / width

    contrasts.sort()
    median_c = contrasts[len(contrasts) // 2]
    p25_c = contrasts[len(contrasts) // 4]

    return {
        "fill_ratio": round(fill_ratio, 4),
        "bbox_span_ratio": round(bbox_span, 4),
        "min_margin_ratio": round(min_margin, 4),
        "center_offset_ratio": round(offset, 4),
        "median_contrast": round(median_c, 2),
        "p25_contrast": round(p25_c, 2),
    }


def _squint_cohesion(width: int, height: int, pixels: list[tuple[int, int, int]], bg_rgb: tuple[int, int, int]) -> float:
    """Held-out 'squint test': 5x5 box-blurred luminance map contrast retention."""
    bg_lum = _rel_luminance(bg_rgb)
    grid = [abs(_rel_luminance(rgb) - bg_lum) for rgb in pixels]
    # Fast 1D separable box blur (radius 3)
    r = 3
    tmp = [0.0] * len(grid)
    for y in range(height):
        row_off = y * width
        for x in range(width):
            x0 = max(0, x - r)
            x1 = min(width - 1, x + r)
            s = sum(grid[row_off + k] for k in range(x0, x1 + 1))
            tmp[row_off + x] = s / (x1 - x0 + 1)
    blurred = [0.0] * len(grid)
    for y in range(height):
        y0 = max(0, y - r)
        y1 = min(height - 1, y + r)
        for x in range(width):
            s = sum(tmp[k * width + x] for k in range(y0, y1 + 1))
            blurred[y * width + x] = s / (y1 - y0 + 1)
    strong = sum(1 for v in blurred if v >= 0.12)
    return round(strong / len(blurred), 4) if blurred else 0.0


def _tonal_richness(pixels: list[tuple[int, int, int]], bg_rgb: tuple[int, int, int]) -> tuple[int, float]:
    """Count distinct quantized luminance buckets (0..15) and std-dev among foreground pixels (measures 3D shading depth)."""
    lums = [_rel_luminance(rgb) for rgb in pixels if _color_dist(rgb, bg_rgb) > 20]
    if not lums:
        return 0, 0.0
    buckets = {min(15, int(l * 16)) for l in lums}
    mean = sum(lums) / len(lums)
    var = sum((l - mean) ** 2 for l in lums) / len(lums)
    return len(buckets), round(math.sqrt(var), 4)


def measure_svg(svg_text: str, run_held_out: bool = False, profile: str = "logo") -> dict[str, Any]:
    """Run deterministic SVG geometry + rendered pixel harness.

    profile='logo': brand mark / favicon constraints.
    profile='illustration': rich 3D-shaded SVG character / illustration constraints.
    """
    failures: list[str] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {"profile": profile}

    valid_xml = False
    has_viewbox = False
    elem_count = 0
    gradient_count = 0
    has_text = False
    external_refs = 0

    try:
        root = ET.fromstring(svg_text.strip())
        valid_xml = root.tag.lower().endswith("svg")
        has_viewbox = "viewBox" in root.attrib or "viewbox" in root.attrib
        for el in root.iter():
            tag = el.tag.split("}")[-1].lower()
            if tag in ("path", "circle", "rect", "polygon", "polyline", "ellipse", "line"):
                elem_count += 1
            if tag in ("lineargradient", "radialgradient"):
                gradient_count += 1
            if tag == "text":
                has_text = True
            for k, v in el.attrib.items():
                if k.lower().endswith("href") and ("http://" in v or "https://" in v):
                    external_refs += 1
    except ET.ParseError as exc:
        failures.append(f"Invalid SVG XML: {exc}")

    if not valid_xml:
        failures.append("Root element is not <svg>.")
    if not has_viewbox:
        failures.append("Missing explicit `viewBox` attribute.")
    if external_refs > 0:
        failures.append(f"Found {external_refs} external URL references.")

    if profile == "illustration":
        if elem_count < 18:
            failures.append(f"Too simplistic for a 3D character ({elem_count} vector shapes, min 18).")
        if gradient_count < 4:
            failures.append(f"Lacks 3D volumetric gradients ({gradient_count} gradients, min 4 for key/rim/specular shading).")
    else:
        if has_text:
            warnings.append("Contains `<text>` element; pure emblem marks should use vector geometry.")
        if elem_count < 1:
            failures.append("No vector primitives found.")
        elif elem_count > 45:
            warnings.append(f"High primitive count ({elem_count}); may lose clarity at 16px.")

    metrics["static"] = {
        "valid_xml": valid_xml,
        "has_viewbox": has_viewbox,
        "primitive_count": elem_count,
        "gradient_count": gradient_count,
        "has_text": has_text,
        "bytes": len(svg_text.encode("utf-8")),
    }

    pixel_checked = False
    if valid_xml and has_viewbox and shutil.which("playwright"):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            if profile == "illustration":
                p_stage = tmp_dir / "stage512.png"
                if _render_svg_single_bg(svg_text, "#111827", 512, p_stage):
                    pixel_checked = True
                    w, h, px = decode_png_rgb(p_stage)
                    m_stage = _analyze_pixels(w, h, px, (17, 24, 39))
                    buckets, lum_std = _tonal_richness(px, (17, 24, 39))
                    m_stage["tonal_buckets_16"] = buckets
                    m_stage["luminance_stddev"] = lum_std
                    metrics["stage_512"] = m_stage

                    if m_stage["fill_ratio"] < 0.14:
                        failures.append(f"Character too small in frame (fill={m_stage['fill_ratio']:.1%}, min 14%).")
                    if m_stage["bbox_span_ratio"] < 0.55:
                        failures.append(f"Character under-fills canvas (span={m_stage['bbox_span_ratio']:.1%}, min 55%).")
                    if m_stage["min_margin_ratio"] < 0.015:
                        warnings.append(f"Character touches or clips canvas edge (min_margin={m_stage['min_margin_ratio']:.1%}).")
                    if buckets < 7 or lum_std < 0.12:
                        failures.append(
                            f"Flat 2D shading detected (tonal_buckets={buckets}/16, lum_std={lum_std}; need >=7 buckets & >=0.12 std for 3D depth)."
                        )
                    if run_held_out:
                        sq = _squint_cohesion(w, h, px, (17, 24, 39))
                        metrics["held_out"] = {
                            "squint_cohesion_dark": sq,
                            "passed": sq >= 0.12 and buckets >= 8,
                        }
            else:
                p_light = tmp_dir / "light256.png"
                p_dark = tmp_dir / "dark256.png"
                p_fav = tmp_dir / "fav16.png"

                ok_l = _render_svg_single_bg(svg_text, "#ffffff", 256, p_light)
                ok_d = _render_svg_single_bg(svg_text, "#0f172a", 256, p_dark)
                ok_f = _render_svg_single_bg(svg_text, "#ffffff", 16, p_fav)

                if ok_l and ok_d and ok_f:
                    pixel_checked = True
                    wl, hl, px_l = decode_png_rgb(p_light)
                    wd, hd, px_d = decode_png_rgb(p_dark)
                    wf, hf, px_f = decode_png_rgb(p_fav)

                    m_light = _analyze_pixels(wl, hl, px_l, (255, 255, 255))
                    m_dark = _analyze_pixels(wd, hd, px_d, (15, 23, 42))
                    m_fav = _analyze_pixels(wf, hf, px_f, (255, 255, 255))

                    metrics["light_256"] = m_light
                    metrics["dark_256"] = m_dark
                    metrics["favicon_16"] = m_fav

                    # Hard pixel gates
                    if m_light["fill_ratio"] < 0.08:
                        failures.append(f"Mark too sparse/thin on light bg (fill={m_light['fill_ratio']:.1%}, min 8%).")
                    elif m_light["fill_ratio"] > 0.72:
                        failures.append(f"Mark too heavy/blocky (fill={m_light['fill_ratio']:.1%}, max 72%).")

                    if m_light["bbox_span_ratio"] < 0.48:
                        failures.append(f"Mark under-fills canvas (span={m_light['bbox_span_ratio']:.1%}, target 55-86%).")
                    if m_light["min_margin_ratio"] < 0.04:
                        failures.append(f"Clipped or cramped edge margin ({m_light['min_margin_ratio']:.1%}, min 4%).")
                    if m_light["center_offset_ratio"] > 0.11:
                        warnings.append(f"Optical center-of-mass off-center by {m_light['center_offset_ratio']:.1%}.")

                    if m_light["median_contrast"] < 2.8:
                        failures.append(f"Weak contrast on white background (median WCAG {m_light['median_contrast']}:1, min 2.8:1).")
                    if m_dark["median_contrast"] < 2.8:
                        failures.append(f"Weak contrast on dark #0f172a background (median WCAG {m_dark['median_contrast']}:1, min 2.8:1).")

                    if m_fav["fill_ratio"] < 0.06 or m_fav["median_contrast"] < 2.2:
                        failures.append(
                            f"Fails 16px favicon legibility (fill={m_fav['fill_ratio']:.1%}, contrast={m_fav['median_contrast']}:1)."
                        )

                    if run_held_out:
                        squint_l = _squint_cohesion(wl, hl, px_l, (255, 255, 255))
                        squint_d = _squint_cohesion(wd, hd, px_d, (15, 23, 42))
                        metrics["held_out"] = {
                            "squint_cohesion_light": squint_l,
                            "squint_cohesion_dark": squint_d,
                            "passed": squint_l >= 0.07 and squint_d >= 0.07,
                        }

    # Compute deterministic 0-100 harness score
    score = 100
    score -= 22 * len(failures)
    score -= 6 * len(warnings)
    if pixel_checked and profile == "logo":
        ml = metrics["light_256"]
        md = metrics["dark_256"]
        if ml["median_contrast"] < 3.5 or md["median_contrast"] < 3.5:
            score -= 5
        if ml["center_offset_ratio"] > 0.06:
            score -= 4
    elif pixel_checked and profile == "illustration":
        ms = metrics["stage_512"]
        if ms["tonal_buckets_16"] < 10:
            score -= 8
        if gradient_count < 8:
            score -= 6
        if elem_count < 30:
            score -= 6
    score = max(0, min(100, score))

    return {
        "pixel_checked": pixel_checked,
        "score": score,
        "passed_hard_gates": len(failures) == 0,
        "failures": failures,
        "warnings": warnings,
        "metrics": metrics,
    }


def format_harness_report(result: dict[str, Any]) -> str:
    m = result.get("metrics", {})
    prof = m.get("profile", "logo")
    lines = [
        f"Deterministic Visual Harness Score ({prof}): {result['score']}/100 "
        f"(hard_gates={'PASS' if result['passed_hard_gates'] else 'FAIL'}, pixels={'checked' if result['pixel_checked'] else 'static-only'})"
    ]
    if result["failures"]:
        lines.append("Hard Failures (MUST FIX):")
        for f in result["failures"]:
            lines.append(f"  - {f}")
    if result["warnings"]:
        lines.append("Warnings:")
        for w in result["warnings"]:
            lines.append(f"  - {w}")
    if "stage_512" in m:
        ms = m["stage_512"]
        st = m.get("static", {})
        lines.append(
            f"3D Illustration Metrics: shapes={st.get('primitive_count')}, gradients={st.get('gradient_count')}, "
            f"fill={ms['fill_ratio']:.1%}, span={ms['bbox_span_ratio']:.1%}, min_margin={ms['min_margin_ratio']:.1%}, "
            f"tonal_buckets={ms['tonal_buckets_16']}/16, lum_std={ms['luminance_stddev']}"
        )
    elif "light_256" in m and "dark_256" in m and "favicon_16" in m:
        l2 = m["light_256"]
        d2 = m["dark_256"]
        f16 = m["favicon_16"]
        lines.append(
            f"Pixel Metrics: fill={l2['fill_ratio']:.1%}, span={l2['bbox_span_ratio']:.1%}, "
            f"min_margin={l2['min_margin_ratio']:.1%}, center_offset={l2['center_offset_ratio']:.1%}, "
            f"contrast(light)={l2['median_contrast']}:1, contrast(dark)={d2['median_contrast']}:1, "
            f"16px_fill={f16['fill_ratio']:.1%}, 16px_contrast={f16['median_contrast']}:1"
        )
    if "held_out" in m:
        ho = m["held_out"]
        if "squint_cohesion_light" in ho:
            lines.append(
                f"Held-Out Squint/Grayscale Test: {'PASS' if ho['passed'] else 'FAIL'} "
                f"(light={ho['squint_cohesion_light']:.1%}, dark={ho['squint_cohesion_dark']:.1%})"
            )
        else:
            lines.append(
                f"Held-Out Silhouette & Shading Depth Test: {'PASS' if ho['passed'] else 'FAIL'} "
                f"(squint={ho.get('squint_cohesion_dark', 0):.1%})"
            )
    return "\n".join(lines)
