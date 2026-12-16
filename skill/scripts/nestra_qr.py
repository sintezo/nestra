#!/usr/bin/env python3
"""Nestra v0.10.0 — Pure-Stdlib ISO 18004 QR Code Generator & Versioned Pairing URI.

Zero third-party dependencies. Supports Byte-mode QR Codes (Versions 1-10, Error
Correction Level L, up to 271 UTF-8 bytes) for iPhone Camera / AVFoundation
scanning of `nestra://pair?...` URIs and terminal/SVG rendering.
"""

from __future__ import annotations

import urllib.parse
from typing import Any

# Version -> (size, total_codewords, ec_codewords_per_block, num_blocks_g1, data_cw_g1, num_blocks_g2, data_cw_g2, align_centers)
# All tables strictly follow ISO/IEC 18004 Error Correction Level L (format bits 01).
_VERSION_TABLE: dict[int, tuple[int, int, int, int, int, int, int, tuple[int, ...]]] = {
    1: (21, 26, 7, 1, 19, 0, 0, ()),
    2: (25, 44, 10, 1, 34, 0, 0, (6, 18)),
    3: (29, 70, 15, 1, 55, 0, 0, (6, 22)),
    4: (33, 100, 20, 1, 80, 0, 0, (6, 26)),
    5: (37, 134, 26, 1, 108, 0, 0, (6, 30)),
    6: (41, 172, 18, 2, 68, 0, 0, (6, 34)),
    7: (45, 196, 20, 2, 78, 0, 0, (6, 22, 38)),
    8: (49, 242, 24, 2, 97, 0, 0, (6, 24, 42)),
    9: (53, 292, 30, 2, 116, 0, 0, (6, 26, 46)),
    10: (57, 346, 18, 2, 68, 2, 69, (6, 28, 50)),
}

# Precomputed GF(256) exp/log tables with primitive polynomial 0x11D.
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_remainder(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        factor = rem[i]
        if factor != 0:
            for j, g in enumerate(gen):
                rem[i + j] ^= _gf_mul(g, factor)
    return rem[len(data) :]


def _pick_version(payload_len: int) -> int:
    for ver in range(1, 11):
        _, _, _, g1, d1, g2, d2, _ = _VERSION_TABLE[ver]
        data_bytes = g1 * d1 + g2 * d2
        header_bits = 4 + (8 if ver <= 9 else 16)
        max_bytes = (data_bytes * 8 - header_bits) // 8
        if payload_len <= max_bytes:
            return ver
    raise ValueError(f"QR payload too large ({payload_len} bytes; max 271 bytes)")


def _encode_data_codewords(payload: bytes, ver: int) -> list[int]:
    _, _, _, g1, d1, g2, d2, _ = _VERSION_TABLE[ver]
    total_data_cw = g1 * d1 + g2 * d2
    bits: list[int] = []

    def append_bits(val: int, count: int) -> None:
        for shift in range(count - 1, -1, -1):
            bits.append((val >> shift) & 1)

    append_bits(0b0100, 4)  # Byte mode indicator
    append_bits(len(payload), 8 if ver <= 9 else 16)
    for b in payload:
        append_bits(b, 8)

    cap_bits = total_data_cw * 8
    term_len = min(4, cap_bits - len(bits))
    append_bits(0, term_len)
    while len(bits) % 8 != 0:
        bits.append(0)

    cw: list[int] = []
    for i in range(0, len(bits), 8):
        byte = 0
        for j in range(8):
            byte = (byte << 1) | bits[i + j]
        cw.append(byte)

    pad_cycle = (0xEC, 0x11)
    idx = 0
    while len(cw) < total_data_cw:
        cw.append(pad_cycle[idx & 1])
        idx += 1
    return cw


def _interleave_codewords(data_cw: list[int], ver: int) -> list[int]:
    _, _, ec_len, g1, d1, g2, d2, _ = _VERSION_TABLE[ver]
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    pos = 0
    for count, length in ((g1, d1), (g2, d2)):
        for _ in range(count):
            blk = data_cw[pos : pos + length]
            pos += length
            data_blocks.append(blk)
            ec_blocks.append(_rs_remainder(blk, ec_len))

    out: list[int] = []
    max_d = max(len(b) for b in data_blocks)
    for i in range(max_d):
        for blk in data_blocks:
            if i < len(blk):
                out.append(blk[i])
    for i in range(ec_len):
        for blk in ec_blocks:
            out.append(blk[i])
    return out


def _format_bits(mask: int) -> int:
    # EC level L = 01
    data = (0b01 << 3) | (mask & 0b111)
    rem = data << 10
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= 0x537 << shift
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(ver: int) -> int:
    rem = ver << 12
    for shift in range(5, -1, -1):
        if rem & (1 << (shift + 12)):
            rem ^= 0x1F25 << shift
    return (ver << 12) | rem


def _build_base_matrix(ver: int) -> tuple[list[list[int]], list[list[bool]]]:
    size, _, _, _, _, _, _, align = _VERSION_TABLE[ver]
    mat = [[0] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, val: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            mat[r][c] = val
            func[r][c] = True

    def place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                    set_func(r, c, 1 if (in_outer and (on_border or in_center)) else 0)

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        val = 1 if (i % 2 == 0) else 0
        set_func(6, i, val)
        set_func(i, 6, val)

    # Alignment patterns (skip only the 3 finder-pattern corners; overlap timing strip normally!)
    for ar in align:
        for ac in align:
            in_finder = (
                (ar <= 8 and ac <= 8)
                or (ar <= 8 and ac >= size - 8)
                or (ar >= size - 8 and ac <= 8)
            )
            if in_finder:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = 1 if (max(abs(dr), abs(dc)) in (0, 2)) else 0
                    set_func(ar + dr, ac + dc, val)

    # Reserved format info areas + mandatory dark module at (size - 8, 8)
    for i in range(9):
        if i != 6:
            set_func(8, i, 0)
            set_func(i, 8, 0)
    for i in range(8):
        set_func(8, size - 1 - i, 0)
    for i in range(7):
        set_func(size - 1 - i, 8, 0)
    set_func(size - 8, 8, 1)

    # Version information (versions >= 7)
    if ver >= 7:
        vbits = _version_bits(ver)
        for i in range(18):
            bit = (vbits >> i) & 1
            a = size - 11 + (i % 3)
            b = i // 3
            set_func(a, b, bit)
            set_func(b, a, bit)

    return mat, func


def _apply_format(mat: list[list[int]], mask: int) -> None:
    size = len(mat)
    fb = _format_bits(mask)
    for i in range(6):
        mat[8][i] = (fb >> (14 - i)) & 1
    mat[8][7] = (fb >> 8) & 1
    mat[8][8] = (fb >> 7) & 1
    mat[7][8] = (fb >> 6) & 1
    for i in range(6):
        mat[5 - i][8] = (fb >> (5 - i)) & 1

    for i in range(8):
        mat[8][size - 1 - i] = (fb >> i) & 1
    for i in range(7):
        mat[size - 1 - i][8] = (fb >> (14 - i)) & 1


def _mask_bit(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _penalty(mat: list[list[int]]) -> int:
    size = len(mat)
    score = 0
    # Rule 1: runs of 5+ same color in rows and columns
    for line in mat:
        run = 1
        for i in range(1, size):
            if line[i] == line[i - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    for c in range(size):
        run = 1
        for r in range(1, size):
            if mat[r][c] == mat[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    # Rule 2: 2x2 blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = mat[r][c]
            if v == mat[r][c + 1] == mat[r + 1][c] == mat[r + 1][c + 1]:
                score += 3
    # Rule 4: dark ratio balance
    dark = sum(sum(row) for row in mat)
    pct = (dark * 100) // (size * size)
    score += (abs(pct - 50) // 5) * 10
    return score


def encode_qr_matrix(text: str) -> list[list[int]]:
    """Encode UTF-8 text into a 2D QR module matrix (`1` = dark, `0` = light)."""
    payload = text.encode("utf-8")
    ver = _pick_version(len(payload))
    data_cw = _encode_data_codewords(payload, ver)
    all_cw = _interleave_codewords(data_cw, ver)
    base_mat, func = _build_base_matrix(ver)
    size = len(base_mat)

    bit_stream: list[int] = []
    for cw in all_cw:
        for shift in range(7, -1, -1):
            bit_stream.append((cw >> shift) & 1)

    # Zigzag placement (right-to-left, 2 columns at a time, skipping timing col 6)
    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not func[r][c]:
                    base_mat[r][c] = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    bit_idx += 1
        upward = not upward
        col -= 2

    best_mat: list[list[int]] | None = None
    best_score = 10**9
    for mask in range(8):
        cand = [row[:] for row in base_mat]
        for r in range(size):
            for c in range(size):
                if not func[r][c] and _mask_bit(mask, r, c):
                    cand[r][c] ^= 1
        _apply_format(cand, mask)
        sc = _penalty(cand)
        if sc < best_score:
            best_score = sc
            best_mat = cand

    assert best_mat is not None
    return best_mat


def render_qr_svg(text: str, *, quiet_zone: int = 4, module_px: int = 6) -> str:
    """Render text as a compact, crisp inline SVG QR code."""
    mat = encode_qr_matrix(text)
    size = len(mat)
    total = (size + quiet_zone * 2) * module_px
    parts: list[str] = []
    for r, row in enumerate(mat):
        y = (r + quiet_zone) * module_px
        for c, val in enumerate(row):
            if val:
                x = (c + quiet_zone) * module_px
                parts.append(f"M{x} {y}h{module_px}v{module_px}h-{module_px}z")
    d = "".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="{total}" height="{total}" shape-rendering="crispEdges">'
        f'<rect width="{total}" height="{total}" fill="#FFFFFF"/>'
        f'<path d="{d}" fill="#111111"/>'
        f"</svg>"
    )


def render_qr_terminal(text: str, *, quiet_zone: int = 2) -> str:
    """Render text as a compact Unicode half-block QR code for terminal output."""
    mat = encode_qr_matrix(text)
    size = len(mat)
    pad_w = size + quiet_zone * 2
    padded = [[0] * pad_w for _ in range(quiet_zone)]
    for row in mat:
        padded.append([0] * quiet_zone + row + [0] * quiet_zone)
    padded.extend([[0] * pad_w for _ in range(quiet_zone)])
    if len(padded) % 2 == 1:
        padded.append([0] * pad_w)

    lines: list[str] = []
    for r in range(0, len(padded), 2):
        top = padded[r]
        bot = padded[r + 1]
        chars = []
        for t, b in zip(top, bot):
            if t and b:
                chars.append("█")
            elif t and not b:
                chars.append("▀")
            elif not t and b:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return "\n".join(lines)


def build_pairing_uri(
    *,
    origin: str,
    node_id: str,
    code: str,
    scopes: list[str],
    expires_at: str,
    label: str = "",
) -> str:
    """Build a versioned `nestra://pair` URI for QR pairing (never persisted by clients)."""
    params: dict[str, Any] = {
        "v": "1",
        "origin": origin.strip().rstrip("/"),
        "node": node_id.strip(),
        "code": code.strip(),
        "scopes": ",".join(sorted(set(s.strip() for s in scopes if s.strip()))),
        "exp": expires_at.strip(),
    }
    if label.strip():
        params["label"] = label.strip()[:64]
    return "nestra://pair?" + urllib.parse.urlencode(params)
