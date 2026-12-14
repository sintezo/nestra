#!/usr/bin/env python3
"""Optional local SVG/HTML -> PNG screenshot helper for Visual Screenshot-in-the-Loop CHALLENGE."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path


def _run(cmd: list[str], timeout: int = 30) -> bool:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def render_svg_to_png(svg_path: Path, out_png: Path, size: int = 1024) -> Path | None:
    """Render an SVG file to PNG using whichever local renderer is available."""
    svg_path = svg_path.resolve()
    out_png = out_png.resolve()
    out_png.parent.mkdir(parents=True, exist_ok=True)

    rsvg = shutil.which("rsvg-convert")
    if rsvg and _run([rsvg, "-w", str(size), "-o", str(out_png), str(svg_path)]) and out_png.is_file():
        return out_png

    resvg = shutil.which("resvg")
    if resvg and _run([resvg, "-w", str(size), str(svg_path), str(out_png)]) and out_png.is_file():
        return out_png

    playwright = shutil.which("playwright")
    if playwright:
        svg_text = svg_path.read_text(encoding="utf-8", errors="replace")
        wrapper_html = (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<style>body{margin:0;display:grid;grid-template-columns:1fr 1fr;width:100vw;height:100vh;}"
            ".cell{display:flex;align-items:center;justify-content:center;padding:32px;box-sizing:border-box;}"
            ".light{background:#ffffff;}.dark{background:#0f172a;}"
            "svg{max-width:100%;max-height:100%;width:85%;height:85%;}</style></head>"
            f"<body><div class='cell light'>{svg_text}</div><div class='cell dark'>{svg_text}</div></body></html>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            html_file = Path(tmp) / "svg_preview.html"
            html_file.write_text(wrapper_html, encoding="utf-8")
            cmd = [
                playwright,
                "screenshot",
                "--viewport-size",
                f"{size},{size // 2}",
                "--wait-for-timeout",
                "250",
                html_file.as_uri(),
                str(out_png),
            ]
            if _run(cmd, timeout=45) and out_png.is_file():
                return out_png

    qlmanage = shutil.which("qlmanage")
    if qlmanage:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            if _run([qlmanage, "-t", "-s", str(size), "-o", str(tmp_dir), str(svg_path)]):
                produced = tmp_dir / f"{svg_path.name}.png"
                if produced.is_file():
                    shutil.move(str(produced), str(out_png))
                    return out_png

    return None


def render_html_to_png(html_path: Path, out_png: Path, width: int = 1280, height: int = 800) -> Path | None:
    """Render an HTML file to PNG using Playwright CLI if available."""
    html_path = html_path.resolve()
    out_png = out_png.resolve()
    out_png.parent.mkdir(parents=True, exist_ok=True)

    playwright = shutil.which("playwright")
    if not playwright:
        return None

    cmd = [
        playwright,
        "screenshot",
        "--viewport-size",
        f"{width},{height}",
        "--wait-for-timeout",
        "500",
        html_path.as_uri(),
        str(out_png),
    ]
    if _run(cmd, timeout=45) and out_png.is_file():
        return out_png
    return None
