#!/usr/bin/env python3
"""Validate a product direction and compile its evidence-linked roadmap into a Nestra plan."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import re
import socket
import struct
import xml.etree.ElementTree as ET
import zlib
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from nestra_baseline import (
    DELTA_VERDICTS, DIMENSIONS, JOURNEY_PROJECTIONS, QUALITY_TIERS, REQUIRED_THEMES,
    canonical_sha256, compare_journey_structures, validate_baseline, validate_contrast_pairs,
    validate_journey_structure,
)

MAX_EVIDENCE_BYTES = 50 * 1024 * 1024
MIN_RASTER_DIM = 64
VISUAL_MEDIA_TYPES = frozenset({
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
    "image/svg+xml",
    "application/pdf",
})
SUPPORTED_MEDIA_TYPES = VISUAL_MEDIA_TYPES | frozenset({"text/html"})
CAPTURE_METHODS: tuple[str, ...] = (
    "screenshot",
    "browser_capture",
    "device_capture",
    "design_export",
    "saved_page",
    "video_frame",
)
_MEDIA_TYPE_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "image/png": (".png",),
    "image/jpeg": (".jpg", ".jpeg"),
    "image/webp": (".webp",),
    "image/gif": (".gif",),
    "image/svg+xml": (".svg",),
    "application/pdf": (".pdf",),
    "text/html": (".html", ".htm"),
}
_RESERVED_EXTERNAL_TLDS = frozenset({
    "localhost", "local", "localdomain", "internal", "home", "lan", "corp",
    "intranet", "private", "test", "invalid", "example", "arpa", "onion",
})
_RESERVED_EXTERNAL_DOMAINS = frozenset({
    "example.com", "example.org", "example.net", "example.edu",
})
_MULTI_LABEL_PUBLIC_SUFFIXES = frozenset({
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au",
    "co.jp", "ne.jp", "or.jp", "com.br", "com.mx", "co.nz", "co.kr",
    "com.cn", "com.tw", "com.hk", "com.sg", "co.in", "com.pl", "net.pl",
    "org.pl", "com.tr", "co.za", "co.il", "com.ar", "com.co", "com.es",
    "com.fr", "com.de", "github.io", "vercel.app", "netlify.app",
    "pages.dev", "web.app", "firebaseapp.com", "herokuapp.com",
    "framer.website", "webflow.io", "notion.site", "substack.com", "medium.com",
})
_PLACEHOLDER_EXACT = frozenset({
    "todo", "tbd", "fixme", "n/a", "na", "none", "nothing", "placeholder",
    "lorem ipsum", "same", "same as above", "see above", "various", "misc",
    "default", "standard", "generic", "dummy", "fake", "test", "sample",
    "xxx", "???", "...",
})
_PLACEHOLDER_PREFIX_RE = re.compile(r"^(?:todo|tbd|fixme)\s*[:\-]|^[\[<]\s*(?:todo|tbd|placeholder)\b", re.IGNORECASE)
_WORD_TOKEN_RE = re.compile(r"[A-Za-z0-9À-ÖØ-öø-ÿĄąĆćĘęŁłŃńÓóŚśŹźŻż]{2,}|[0-9]+")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class PartnerUnavailableError(RuntimeError):
    """Synthesis needs an independent partner."""


def require_partner_synthesis(partner_available: bool, reason: str = "") -> None:
    if partner_available is not True:
        raise PartnerUnavailableError("Partner unavailable for roadmap synthesis" + (f": {reason}" if reason else ""))


def _text(value: object, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _fields(obj: dict, *keys: str) -> None:
    if not isinstance(obj, dict):
        raise ValueError(f"expected an object with fields {', '.join(keys)}")
    for key in keys:
        _text(obj.get(key), key)


def _sha(obj: dict, key: str) -> str:
    value = _text(obj.get(key), key)
    if not re.fullmatch(r"[a-fA-F0-9]{64}", value):
        raise ValueError(f"{key} must be a 64-digit hexadecimal SHA-256")
    return value


def _header(data: dict, versions: tuple[int, ...] = (1,)) -> None:
    _fields(data, "baseline_id")
    if type(data.get("schema_version")) is not int or data["schema_version"] not in versions:
        raise ValueError(f"schema_version must be {' or '.join(map(str, versions))}")
    _sha(data, "baseline_sha256")


def _items(data: dict, key: str, minimum: int = 1) -> list:
    values = data.get(key)
    if not isinstance(values, list) or len(values) < minimum:
        raise ValueError(f"{key} must be a list with at least {minimum} entries")
    return values


def _strings(data: dict, key: str, minimum: int = 1) -> list[str]:
    values = _items(data, key, minimum)
    for value in values:
        _text(value, key)
    return values


def _unique_id(item: dict, seen: set[str]) -> None:
    identifier = item["id"]
    if identifier != identifier.strip() or identifier in seen:
        raise ValueError(f"duplicate id or surrounding whitespace: {identifier!r}")
    seen.add(identifier)


def _check_baseline(data: dict, baseline: dict, label: str) -> None:
    if data["baseline_id"] != baseline["baseline_id"]:
        raise ValueError(f"{label} baseline_id mismatch")
    if data["baseline_sha256"] != canonical_sha256(baseline):
        raise ValueError(f"{label} baseline_sha256 mismatch")


def _hostname(url: str) -> str:
    """Compare hosts independently of scheme, port, case, IPv4/IPv6 encoding and DNS trailing dot."""
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or re.search(r"[\s\\\x00-\x1f]", url)):
        raise ValueError("reference url requires an HTTP(S) hostname")
    # Accessing port also rejects malformed or out-of-range ports.
    _ = parsed.port
    host = parsed.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    if ":" in host:
        v6 = ipaddress.IPv6Address(host)
        return str(v6.ipv4_mapped) if v6.ipv4_mapped is not None else str(v6)
    if not re.fullmatch(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*", host):
        raise ValueError("invalid reference url hostname")
    labels = host.split(".")
    if labels and all(re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", part) for part in labels):
        try:
            return socket.inet_ntoa(socket.inet_aton(host))
        except OSError as exc:
            raise ValueError(f"invalid IPv4 reference hostname: {host!r}") from exc
    return host


_DRAG_PHRASE_RE = re.compile(
    r"\b(drag\w*|swipe\w*|panning|pinch\w*|przeciąg\w*|przesuw\w*)\b"
)
_NON_DRAG_ALT_RE = re.compile(
    r"\b(tap\w*|click\w*|press\w*|enter|space|button\w*|toggle\w*|segment\w*|switch\w*|picker\w*|"
    r"keyboard|key\w*|arrow\w*|tab\b|shortcut\w*|hotkey\w*|voiceover|talkback|assistive|"
    r"single[\s-]*pointer|stepper\w*|menu\w*|radio\w*|"
    r"przycisk\w*|przełącznik\w*|stuknięci\w*|klik\w*|naciśni\w*|klawiatur\w*|klawisz\w*|strzałk\w*|"
    r"wybór|wybierz|pojedyncz\w*)\b"
)


def _validate_accessible_alternative(value: object, field: str, *, gesture: str | None = None) -> str:
    text = _text(value, field).strip()
    norm = " ".join(text.casefold().split())
    if gesture is not None and norm == " ".join(gesture.casefold().split()):
        raise ValueError(f"{field} must provide a non-drag alternative, not repeat gesture")
    clauses = re.split(r"[,.;\n]|\b(?:or|alternatively|instead|lub|albo|zamiast)\b", norm)
    has_non_drag_clause = any(
        _NON_DRAG_ALT_RE.search(clause) and not _DRAG_PHRASE_RE.search(clause)
        for clause in clauses
        if clause.strip()
    )
    if not has_non_drag_clause:
        raise ValueError(
            f"{field} must specify a concrete non-drag single-pointer, keyboard, or assistive control"
        )
    return text


def _clean_fields(obj: dict, *keys: str) -> dict:
    _fields(obj, *keys)
    return {**obj, **{key: obj[key].strip() for key in keys}}


def _lower_sha(obj: dict, key: str) -> str:
    value = _sha(obj, key)
    if value != value.lower():
        raise ValueError(f"{key} must be lowercase hexadecimal SHA-256")
    return value


def _actionable_text(value: object, field: str, *, min_words: int = 3, min_chars: int = 12) -> str:
    text = _text(value, field).strip()
    norm = " ".join(text.casefold().split())
    if _PLACEHOLDER_PREFIX_RE.search(text) or norm in _PLACEHOLDER_EXACT or "lorem ipsum" in norm:
        raise ValueError(f"{field} contains placeholder or generic fluff text")
    non_space = re.sub(r"\s+", "", text)
    tokens = _WORD_TOKEN_RE.findall(text)
    distinct_tokens = {tok.casefold() for tok in tokens}
    if len(non_space) < min_chars or len(tokens) < min_words or len(distinct_tokens) < min(min_words, 3):
        raise ValueError(
            f"{field} must be concrete and actionable (>= {min_words} distinct words, >= {min_chars} non-space chars)"
        )
    return text


def _external_source_domain(url: str) -> str:
    """Return a canonical registrable public external domain; reject IPs, local/private, and placeholder hosts."""
    parsed = urlsplit(url)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("reference url must not contain embedded userinfo")
    host = _hostname(url)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError(f"reference url must use a public external domain name, not an IP address: {host!r}")
    labels = host.split(".")
    if len(labels) < 2:
        raise ValueError(f"reference url must use a public external FQDN: {host!r}")
    for lbl in labels:
        if not _DNS_LABEL_RE.fullmatch(lbl):
            raise ValueError(f"invalid external domain label in reference url: {host!r}")
    tld = labels[-1]
    if tld in _RESERVED_EXTERNAL_TLDS or (len(tld) < 2) or (not tld.isalpha() and not tld.startswith("xn--")):
        raise ValueError(f"reference url uses a reserved, local, or placeholder TLD: {host!r}")
    last2 = ".".join(labels[-2:])
    if last2 in _MULTI_LABEL_PUBLIC_SUFFIXES:
        if len(labels) < 3:
            raise ValueError(f"reference url cannot target a bare public suffix: {host!r}")
        source = ".".join(labels[-3:])
    else:
        source = last2
    if source in _RESERVED_EXTERNAL_DOMAINS:
        raise ValueError(f"reference url uses a reserved placeholder domain: {host!r}")
    return source


def _subject_domain(url: str) -> str | None:
    """A local preview is a valid subject but cannot be an external source."""
    if urlsplit(url).username is not None:
        raise ValueError("subject_url must not contain embedded userinfo")
    try:
        return _external_source_domain(url)
    except ValueError:
        _hostname(url)
        return None


def _safe_rel_path(value: object, field: str) -> str:
    raw = _text(value, field).strip()
    if "\\" in raw or "\x00" in raw or raw.startswith("/"):
        raise ValueError(f"{field} must be a safe relative POSIX path: {raw!r}")
    posix = PurePosixPath(raw)
    if posix.is_absolute() or not posix.parts:
        raise ValueError(f"{field} must be a safe relative POSIX path: {raw!r}")
    for idx, part in enumerate(posix.parts):
        if part in ("", ".", "..") or (idx == 0 and ":" in part):
            raise ValueError(f"{field} contains forbidden path segment: {raw!r}")
    return "/".join(posix.parts)


def _resolve_contained_file(root: Path, rel_path: str, label: str) -> Path:
    if not isinstance(root, Path):
        root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"{label} directory must be an existing non-symlink directory: {root}")
    root_resolved = root.resolve(strict=True)
    current = root
    for part in PurePosixPath(rel_path).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"{label} must not traverse or point to a symlink: {rel_path}")
    if not current.is_file():
        raise ValueError(f"{label} file not found or not a regular file: {rel_path}")
    target_resolved = current.resolve(strict=True)
    if not target_resolved.is_relative_to(root_resolved):
        raise ValueError(f"{label} escapes root directory: {rel_path}")
    return current


def _parse_png_dimensions(raw: bytes, rel_path: str) -> list[int]:
    if len(raw) < 45 or raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"corrupted PNG header: {rel_path}")
    pos = 8
    width = height = 0
    seen_ihdr = False
    seen_idat = False
    seen_iend = False
    while pos + 12 <= len(raw):
        length = struct.unpack(">I", raw[pos:pos + 4])[0]
        ctype = raw[pos + 4:pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        crc_end = data_end + 4
        if crc_end > len(raw):
            raise ValueError(f"truncated PNG chunk in {rel_path}")
        chunk_data = raw[data_start:data_end]
        expected_crc = struct.unpack(">I", raw[data_end:crc_end])[0]
        if (zlib.crc32(chunk_data, zlib.crc32(ctype)) & 0xFFFFFFFF) != expected_crc:
            raise ValueError(f"PNG {ctype.decode('ascii', 'replace')} CRC mismatch: {rel_path}")
        if not seen_ihdr:
            if ctype != b"IHDR" or length != 13:
                raise ValueError(f"PNG missing valid IHDR chunk: {rel_path}")
            width, height = struct.unpack(">II", chunk_data[:8])
            seen_ihdr = True
        elif ctype == b"IDAT" and length > 0:
            seen_idat = True
        if ctype == b"IEND":
            if length or crc_end != len(raw):
                raise ValueError(f"invalid PNG end chunk: {rel_path}")
            seen_iend = True
            break
        pos = crc_end
    if not seen_ihdr or not seen_idat or not seen_iend:
        raise ValueError(f"incomplete PNG (missing IHDR/IDAT/IEND): {rel_path}")
    if width < MIN_RASTER_DIM or height < MIN_RASTER_DIM:
        raise ValueError(f"PNG dimensions {width}x{height} below minimum {MIN_RASTER_DIM}x{MIN_RASTER_DIM}: {rel_path}")
    return [width, height]


def _parse_jpeg_dimensions(raw: bytes, rel_path: str) -> list[int]:
    if len(raw) < 16 or raw[:3] != b"\xff\xd8\xff" or b"\xff\xd9" not in raw:
        raise ValueError(f"corrupted JPEG structure: {rel_path}")
    sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    pos = 2
    n = len(raw)
    while pos < n:
        while pos < n and raw[pos] != 0xFF:
            pos += 1
        while pos < n and raw[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = raw[pos]
        pos += 1
        if marker in (0xD8, 0xD9, 0x01, 0x00) or (0xD0 <= marker <= 0xD7):
            if marker == 0xD9:
                break
            continue
        if marker == 0xDA:
            break
        if pos + 2 > n:
            raise ValueError(f"truncated JPEG segment length: {rel_path}")
        seg_len = struct.unpack(">H", raw[pos:pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            raise ValueError(f"invalid JPEG segment length: {rel_path}")
        if marker in sof_markers:
            if seg_len < 7:
                raise ValueError(f"truncated JPEG SOF segment: {rel_path}")
            height, width = struct.unpack(">HH", raw[pos + 3:pos + 7])
            if width < MIN_RASTER_DIM or height < MIN_RASTER_DIM:
                raise ValueError(
                    f"JPEG dimensions {width}x{height} below minimum {MIN_RASTER_DIM}x{MIN_RASTER_DIM}: {rel_path}"
                )
            return [width, height]
        pos += seg_len
    raise ValueError(f"JPEG missing SOF dimensions: {rel_path}")


def _parse_gif_dimensions(raw: bytes, rel_path: str) -> list[int]:
    if len(raw) < 32 or raw[:6] not in (b"GIF87a", b"GIF89a") or raw[-1:] != b";" or b"\x2c" not in raw[13:]:
        raise ValueError(f"corrupted GIF structure: {rel_path}")
    width, height = struct.unpack("<HH", raw[6:10])
    if width < MIN_RASTER_DIM or height < MIN_RASTER_DIM:
        raise ValueError(f"GIF dimensions {width}x{height} below minimum {MIN_RASTER_DIM}x{MIN_RASTER_DIM}: {rel_path}")
    return [width, height]


def _parse_webp_dimensions(raw: bytes, rel_path: str) -> list[int]:
    if len(raw) < 30 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
        raise ValueError(f"corrupted WebP header: {rel_path}")
    chunk = raw[12:16]
    if chunk == b"VP8 ":
        if len(raw) < 30 or raw[23:26] != b"\x9d\x01\x2a":
            raise ValueError(f"corrupted WebP VP8 frame: {rel_path}")
        width = struct.unpack("<H", raw[26:28])[0] & 0x3FFF
        height = struct.unpack("<H", raw[28:30])[0] & 0x3FFF
    elif chunk == b"VP8L":
        if len(raw) < 25 or raw[20] != 0x2F:
            raise ValueError(f"corrupted WebP VP8L header: {rel_path}")
        bits = struct.unpack("<I", raw[21:25])[0]
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
    elif chunk == b"VP8X":
        if len(raw) < 30:
            raise ValueError(f"corrupted WebP VP8X header: {rel_path}")
        width = int.from_bytes(raw[24:27], "little") + 1
        height = int.from_bytes(raw[27:30], "little") + 1
    else:
        raise ValueError(f"unsupported WebP chunk {chunk!r}: {rel_path}")
    if width < MIN_RASTER_DIM or height < MIN_RASTER_DIM:
        raise ValueError(f"WebP dimensions {width}x{height} below minimum {MIN_RASTER_DIM}x{MIN_RASTER_DIM}: {rel_path}")
    return [width, height]


def _sniff_evidence_bytes(raw: bytes, rel_path: str) -> tuple[str, list[int] | None]:
    if not raw:
        raise ValueError(f"evidence file is empty: {rel_path}")
    media_type: str | None = None
    dims: list[int] | None = None
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        media_type = "image/png"
        dims = _parse_png_dimensions(raw, rel_path)
    elif raw[:3] == b"\xff\xd8\xff":
        media_type = "image/jpeg"
        dims = _parse_jpeg_dimensions(raw, rel_path)
    elif raw[:6] in (b"GIF87a", b"GIF89a"):
        media_type = "image/gif"
        dims = _parse_gif_dimensions(raw, rel_path)
    elif len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        media_type = "image/webp"
        dims = _parse_webp_dimensions(raw, rel_path)
    elif raw.startswith(b"%PDF-"):
        if len(raw) < 128 or b"%%EOF" not in raw[-1024:]:
            raise ValueError(f"incomplete or corrupted PDF evidence: {rel_path}")
        media_type = "application/pdf"
    else:
        try:
            text = raw.decode("utf-8").lstrip("\ufeff \t\r\n")
        except UnicodeDecodeError as exc:
            raise ValueError(f"unsupported or corrupted binary evidence format: {rel_path}") from exc
        lower = text.casefold()
        if lower.startswith("<svg") or (lower.startswith("<?xml") and "<svg" in lower[:1024]):
            if "<!doctype" in lower or "<!entity" in lower:
                raise ValueError(f"SVG evidence must not contain DOCTYPE or ENTITY declarations: {rel_path}")
            if len(raw) < 64:
                raise ValueError(f"SVG evidence too small to be a real visual capture: {rel_path}")
            try:
                root = ET.fromstring(text)
            except ET.ParseError as exc:
                raise ValueError(f"malformed SVG XML evidence: {rel_path}") from exc
            local_tag = root.tag.rsplit("}", 1)[-1].casefold()
            if local_tag != "svg" or len(list(root)) < 1:
                raise ValueError(f"SVG evidence root element must be <svg> with drawing content: {rel_path}")
            media_type = "image/svg+xml"
        elif "<!doctype html" in lower[:512] or "<html" in lower[:1024]:
            if len(raw) < 128 or ("</html>" not in lower and "<body" not in lower):
                raise ValueError(f"incomplete or trivial HTML snapshot evidence: {rel_path}")
            media_type = "text/html"
        else:
            raise ValueError(f"unsupported or unrecognized evidence file format: {rel_path}")
    suffix = PurePosixPath(rel_path).suffix.lower()
    if suffix not in _MEDIA_TYPE_EXTENSIONS[media_type]:
        raise ValueError(
            f"evidence file extension {suffix!r} does not match detected media_type {media_type}: {rel_path}"
        )
    return media_type, dims


def inspect_evidence_file(evidence_dir: Path, rel_path: str) -> dict:
    """Verify actual bytes of a captured local evidence artifact without network access."""
    rel = _safe_rel_path(rel_path, "evidence.path")
    target = _resolve_contained_file(evidence_dir, rel, "evidence")
    size = target.stat().st_size
    if size <= 0 or size > MAX_EVIDENCE_BYTES:
        raise ValueError(f"evidence file size {size} out of bounds (1..{MAX_EVIDENCE_BYTES}): {rel}")
    raw = target.read_bytes()
    if len(raw) != size:
        raise ValueError(f"evidence file size changed during read: {rel}")
    media_type, dims = _sniff_evidence_bytes(raw, rel)
    record: dict = {
        "path": rel,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "byte_size": size,
        "media_type": media_type,
    }
    if dims is not None:
        record["dimensions"] = dims
    return record


def inspect_evidence_directory(evidence_dir: Path, files: list[str] | None = None) -> dict:
    """Inspect specified files or all non-hidden supported evidence files under evidence_dir."""
    root = Path(evidence_dir)
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"evidence directory must be an existing non-symlink directory: {root}")
    allowed_suffixes = {ext for exts in _MEDIA_TYPE_EXTENSIONS.values() for ext in exts}
    if files:
        rel_paths = [_safe_rel_path(f, "file") for f in files]
    else:
        rel_paths = []
        for candidate in sorted(root.rglob("*")):
            if candidate.is_symlink() or not candidate.is_file():
                continue
            rel_obj = candidate.relative_to(root)
            if any(part.startswith(".") for part in rel_obj.parts):
                continue
            if candidate.suffix.lower() in allowed_suffixes:
                rel_paths.append(rel_obj.as_posix())
        if not rel_paths:
            raise ValueError(f"no supported evidence files found in {root}")
    inspected = [inspect_evidence_file(root, rel) for rel in rel_paths]
    return {
        "evidence_dir": str(root),
        "count": len(inspected),
        "files": inspected,
    }


def compute_evidence_manifest_sha256(references: list[dict]) -> str:
    """Compute canonical SHA-256 over normalized reference evidence records."""
    entries = []
    for ref in references:
        ev = ref["evidence"]
        entries.append({
            "id": ref["id"],
            "path": ev["path"],
            "sha256": ev["sha256"],
            "byte_size": ev["byte_size"],
            "media_type": ev["media_type"],
        })
    entries.sort(key=lambda item: item["id"])
    return canonical_sha256(entries)


def _parse_iso_utc(value: object, field: str) -> datetime:
    raw = _text(value, field).strip()
    iso = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise ValueError(f"{field} must be a valid ISO-8601 timestamp with timezone: {raw!r}") from exc
    if dt.tzinfo is None:
        raise ValueError(f"{field} must include an explicit UTC/timezone offset: {raw!r}")
    return dt.astimezone(timezone.utc)


def _validate_evidence_age(
    captured_dt: datetime, field: str, *, max_evidence_age_days: int | None, now: datetime | None,
) -> None:
    if max_evidence_age_days is None:
        return
    if type(max_evidence_age_days) is not int or max_evidence_age_days < 1:
        raise ValueError("max_evidence_age_days must be a positive integer")
    ref_now = (now if now is not None else datetime.now(timezone.utc)).astimezone(timezone.utc)
    if captured_dt > ref_now + timedelta(minutes=5):
        raise ValueError(f"{field} is in the future relative to verification time")
    if ref_now - captured_dt > timedelta(days=max_evidence_age_days):
        raise ValueError(f"{field} is stale (older than {max_evidence_age_days} days)")


def _validate_research_v2(
    data: dict,
    *,
    baseline: dict | None = None,
    evidence_dir: Path | None = None,
    max_evidence_age_days: int | None = None,
    now: datetime | None = None,
) -> dict:
    _lower_sha(data, "baseline_sha256")
    declared_manifest_sha = _lower_sha(data, "evidence_manifest_sha256")
    findings = None
    if baseline is not None:
        baseline_v = validate_baseline(baseline)
        _check_baseline(data, baseline_v, "research")
        findings = _finding_ids(baseline_v)

    subject_domain: str | None = None
    normalized_subject_url: str | None = None
    if "subject_url" in data and data["subject_url"] is not None:
        normalized_subject_url = _text(data["subject_url"], "subject_url").strip()
        subject_domain = _subject_domain(normalized_subject_url)

    if evidence_dir is None:
        raise ValueError("research v2 requires evidence_dir to verify captured reference bytes")

    references = []
    ids: set[str] = set()
    sources: set[str] = set()
    visual_sources: set[str] = set()
    artifacts: set[str] = set()
    evidence_paths: set[str] = set()

    for raw in _items(data, "references", 2):
        _fields(raw, "id")
        _unique_id(raw, ids)
        ref = _clean_fields(raw, "title", "url", "adopt", "reject")
        ref["title"] = _actionable_text(ref["title"], f"{ref['id']}.title", min_words=2, min_chars=6)
        source_domain = _external_source_domain(ref["url"])
        if subject_domain is not None and source_domain == subject_domain:
            raise ValueError(f"{ref['id']}: reference url cannot share subject_url domain {subject_domain!r}")
        sources.add(source_domain)

        ref["adopt"] = _actionable_text(ref["adopt"], f"{ref['id']}.adopt")
        ref["reject"] = _actionable_text(ref["reject"], f"{ref['id']}.reject")
        if " ".join(ref["adopt"].casefold().split()) == " ".join(ref["reject"].casefold().split()):
            raise ValueError(f"{ref['id']}: adopt and reject cannot be identical")

        artifact = _lower_sha(ref, "artifact_sha256")
        if artifact in artifacts:
            raise ValueError("duplicate reference artifact_sha256")
        artifacts.add(artifact)
        ref["artifact_sha256"] = artifact

        raw_ev = ref.get("evidence")
        if not isinstance(raw_ev, dict):
            raise ValueError(f"{ref['id']}.evidence must be an object")
        ev_path = _safe_rel_path(raw_ev.get("path"), f"{ref['id']}.evidence.path")
        if ev_path in evidence_paths:
            raise ValueError(f"duplicate reference evidence.path: {ev_path!r}")
        evidence_paths.add(ev_path)
        ev_sha = _lower_sha(raw_ev, "sha256")
        if ev_sha != artifact:
            raise ValueError(f"{ref['id']}: evidence.sha256 must match artifact_sha256")
        ev_size = raw_ev.get("byte_size")
        if type(ev_size) is not int or ev_size <= 0 or ev_size > MAX_EVIDENCE_BYTES:
            raise ValueError(f"{ref['id']}.evidence.byte_size must be a positive integer within limit")
        ev_media = _text(raw_ev.get("media_type"), f"{ref['id']}.evidence.media_type").strip().lower()
        if ev_media not in SUPPORTED_MEDIA_TYPES:
            raise ValueError(f"{ref['id']}.evidence.media_type unsupported: {ev_media!r}")
        ev_method = _text(raw_ev.get("capture_method"), f"{ref['id']}.evidence.capture_method").strip().lower()
        if ev_method not in CAPTURE_METHODS:
            raise ValueError(
                f"{ref['id']}.evidence.capture_method must be one of {', '.join(CAPTURE_METHODS)}"
            )
        ev_captured_str = _text(raw_ev.get("captured_at"), f"{ref['id']}.evidence.captured_at").strip()
        ev_captured_dt = _parse_iso_utc(ev_captured_str, f"{ref['id']}.evidence.captured_at")
        _validate_evidence_age(
            ev_captured_dt,
            f"{ref['id']}.evidence.captured_at",
            max_evidence_age_days=max_evidence_age_days,
            now=now,
        )

        ev_norm = {
            **raw_ev,
            "path": ev_path,
            "sha256": ev_sha,
            "byte_size": ev_size,
            "media_type": ev_media,
            "capture_method": ev_method,
            "captured_at": ev_captured_str,
        }
        if "dimensions" in raw_ev and raw_ev["dimensions"] is not None:
            dims = raw_ev["dimensions"]
            if (
                not isinstance(dims, list)
                or len(dims) != 2
                or any(type(d) is not int or d < MIN_RASTER_DIM for d in dims)
            ):
                raise ValueError(
                    f"{ref['id']}.evidence.dimensions must be [width, height] ints >= {MIN_RASTER_DIM}"
                )
            ev_norm["dimensions"] = list(dims)

        actual = inspect_evidence_file(evidence_dir, ev_path)
        if actual["sha256"] != ev_sha:
            raise ValueError(
                f"{ref['id']}: evidence file SHA-256 mismatch for {ev_path} "
                f"(expected {ev_sha}, actual {actual['sha256']})"
            )
        if actual["byte_size"] != ev_size:
            raise ValueError(
                f"{ref['id']}: evidence file byte_size mismatch for {ev_path} "
                f"(expected {ev_size}, actual {actual['byte_size']})"
            )
        if actual["media_type"] != ev_media:
            raise ValueError(
                f"{ref['id']}: evidence file media_type mismatch for {ev_path} "
                f"(expected {ev_media}, actual {actual['media_type']})"
            )
        if "dimensions" in ev_norm:
            if "dimensions" not in actual or actual["dimensions"] != ev_norm["dimensions"]:
                raise ValueError(
                    f"{ref['id']}: evidence file dimensions mismatch for {ev_path}"
                )

        if ev_media in VISUAL_MEDIA_TYPES:
            visual_sources.add(source_domain)
        ref["evidence"] = ev_norm

        raw_grammar = ref.get("grammar")
        if not isinstance(raw_grammar, dict):
            raise ValueError(f"{ref['id']}.grammar must be an object")
        grammar = {
            **raw_grammar,
            "hierarchy": _actionable_text(raw_grammar.get("hierarchy"), f"{ref['id']}.grammar.hierarchy"),
            "navigation": _actionable_text(raw_grammar.get("navigation"), f"{ref['id']}.grammar.navigation"),
            "interaction": _actionable_text(raw_grammar.get("interaction"), f"{ref['id']}.grammar.interaction"),
            "state_transition": _actionable_text(
                raw_grammar.get("state_transition"), f"{ref['id']}.grammar.state_transition"
            ),
        }
        raw_typo = raw_grammar.get("typography")
        if not isinstance(raw_typo, dict):
            raise ValueError(f"{ref['id']}.grammar.typography must be an object")
        grammar["typography"] = {
            **raw_typo,
            "typefaces": _actionable_text(raw_typo.get("typefaces"), f"{ref['id']}.grammar.typography.typefaces"),
            "scale_and_weights": _actionable_text(
                raw_typo.get("scale_and_weights"), f"{ref['id']}.grammar.typography.scale_and_weights"
            ),
            "craft_rule": _actionable_text(raw_typo.get("craft_rule"), f"{ref['id']}.grammar.typography.craft_rule"),
        }
        raw_mat = raw_grammar.get("materials")
        if not isinstance(raw_mat, dict):
            raise ValueError(f"{ref['id']}.grammar.materials must be an object")
        grammar["materials"] = {
            **raw_mat,
            "surfaces": _actionable_text(raw_mat.get("surfaces"), f"{ref['id']}.grammar.materials.surfaces"),
            "elevation_and_borders": _actionable_text(
                raw_mat.get("elevation_and_borders"), f"{ref['id']}.grammar.materials.elevation_and_borders"
            ),
            "light_dark_behavior": _actionable_text(
                raw_mat.get("light_dark_behavior"), f"{ref['id']}.grammar.materials.light_dark_behavior"
            ),
        }
        ref["grammar"] = grammar
        ref["finding_ids"] = _strings(ref, "finding_ids")
        if findings is not None and not findings.issuperset(ref["finding_ids"]):
            raise ValueError(f"{ref['id']}: unknown baseline finding_ids")
        references.append(ref)

    if len(sources) < 2:
        raise ValueError("references must include at least two distinct external source domains")
    if len(visual_sources) < 2:
        raise ValueError(
            "references must include visual media captures (image/* or application/pdf) from at least two distinct external sources"
        )

    computed_manifest_sha = compute_evidence_manifest_sha256(references)
    if declared_manifest_sha != computed_manifest_sha:
        raise ValueError(
            f"research evidence_manifest_sha256 mismatch (expected {computed_manifest_sha}, got {declared_manifest_sha})"
        )

    raw_anti_slop = data.get("anti_slop_gate")
    if not isinstance(raw_anti_slop, dict):
        raise ValueError("anti_slop_gate must be an object")
    raw_cliches = _items(raw_anti_slop, "banned_cliches", 3)
    cliches: list[str] = []
    seen_cliches: set[str] = set()
    for idx, cliche in enumerate(raw_cliches):
        cleaned = _actionable_text(cliche, f"anti_slop_gate.banned_cliches[{idx}]", min_words=2, min_chars=8)
        norm = " ".join(cleaned.casefold().split())
        if norm in seen_cliches:
            raise ValueError(f"duplicate anti_slop_gate.banned_cliches entry: {cleaned!r}")
        seen_cliches.add(norm)
        cliches.append(cleaned)
    raw_checks = _items(raw_anti_slop, "slop_audit_checks", 2)
    slop_checks: list[dict] = []
    seen_check_ids: set[str] = set()
    for raw_chk in raw_checks:
        _fields(raw_chk, "id")
        _unique_id(raw_chk, seen_check_ids)
        slop_checks.append({
            **raw_chk,
            "cliche": _actionable_text(raw_chk.get("cliche"), f"anti_slop_gate.{raw_chk['id']}.cliche", min_words=2, min_chars=8),
            "replacement_rule": _actionable_text(
                raw_chk.get("replacement_rule"), f"anti_slop_gate.{raw_chk['id']}.replacement_rule"
            ),
            "verification": _actionable_text(
                raw_chk.get("verification"), f"anti_slop_gate.{raw_chk['id']}.verification"
            ),
        })
    if len({" ".join(check["verification"].casefold().split()) for check in slop_checks}) != len(slop_checks):
        raise ValueError("slop_audit_checks must describe distinct verification steps")
    anti_slop = {
        **raw_anti_slop,
        "banned_cliches": cliches,
        "differentiation_thesis": _actionable_text(
            raw_anti_slop.get("differentiation_thesis"), "anti_slop_gate.differentiation_thesis"
        ),
        "typography_commitment": _actionable_text(
            raw_anti_slop.get("typography_commitment"), "anti_slop_gate.typography_commitment"
        ),
        "material_commitment": _actionable_text(
            raw_anti_slop.get("material_commitment"), "anti_slop_gate.material_commitment"
        ),
        "interaction_signature": _actionable_text(
            raw_anti_slop.get("interaction_signature"), "anti_slop_gate.interaction_signature"
        ),
        "slop_audit_checks": slop_checks,
    }

    vision = _clean_fields(data.get("vision"), "product_thesis", "emotional_job", "anti_costume_check")
    for vkey in ("product_thesis", "emotional_job", "anti_costume_check"):
        vision[vkey] = _actionable_text(vision[vkey], f"vision.{vkey}")
    removals = []
    for raw in _items(vision, "sacred_cows_removed"):
        removal = _clean_fields(raw, "item", "projection", "reason")
        if removal["projection"] not in JOURNEY_PROJECTIONS:
            raise ValueError("unknown sacred_cows_removed projection")
        removal["item"] = _actionable_text(removal["item"], "vision.sacred_cows_removed.item", min_words=2, min_chars=5)
        removal["reason"] = _actionable_text(removal["reason"], "vision.sacred_cows_removed.reason")
        removals.append(removal)
    vision["sacred_cows_removed"] = removals
    sig = _clean_fields(
        vision.get("bespoke_signature_object"), "name", "object", "gesture", "data_binding", "accessible_alternative",
    )
    for skey in ("name", "object", "gesture", "data_binding", "accessible_alternative"):
        sig[skey] = _actionable_text(
            sig[skey], f"vision.bespoke_signature_object.{skey}", min_words=2, min_chars=5
        )
    sig["accessible_alternative"] = _validate_accessible_alternative(
        sig["accessible_alternative"],
        "vision.bespoke_signature_object.accessible_alternative",
        gesture=sig["gesture"],
    )
    vision["bespoke_signature_object"] = sig

    result = {
        **data,
        "evidence_manifest_sha256": computed_manifest_sha,
        "references": references,
        "anti_slop_gate": anti_slop,
        "vision": vision,
    }
    if normalized_subject_url is not None:
        result["subject_url"] = normalized_subject_url
    return result


def validate_research(
    data: dict,
    *,
    baseline: dict | None = None,
    evidence_dir: Path | None = None,
    require_verified_research: bool = False,
    max_evidence_age_days: int | None = None,
    now: datetime | None = None,
) -> dict:
    _header(data, (1, 2))
    version = data["schema_version"]
    if require_verified_research and version != 2:
        raise ValueError("verified research flow requires research schema_version 2 (legacy v1 downgrade forbidden)")
    if version == 2:
        return _validate_research_v2(
            data,
            baseline=baseline,
            evidence_dir=evidence_dir,
            max_evidence_age_days=max_evidence_age_days,
            now=now,
        )
    if evidence_dir is not None:
        raise ValueError("evidence_dir verification requires research schema_version 2 (legacy v1 cannot bind captured files)")
    if data["baseline_sha256"] != data["baseline_sha256"].lower():
        raise ValueError("research baseline_sha256 must be lowercase")
    findings = None
    if baseline is not None:
        baseline_v = validate_baseline(baseline)
        _check_baseline(data, baseline_v, "research")
        findings = _finding_ids(baseline_v)

    references = []
    ids, hosts, artifacts = set(), set(), set()
    for raw in _items(data, "references", 2):
        _fields(raw, "id")
        _unique_id(raw, ids)
        ref = _clean_fields(raw, "title", "url", "adopt", "reject")
        hosts.add(_hostname(ref["url"]))
        artifact = _sha(ref, "artifact_sha256").lower()
        if artifact in artifacts:
            raise ValueError("duplicate reference artifact_sha256")
        artifacts.add(artifact)
        ref["artifact_sha256"] = artifact
        ref["grammar"] = _clean_fields(ref.get("grammar"), "hierarchy", "navigation", "interaction", "state_transition")
        ref["finding_ids"] = _strings(ref, "finding_ids")
        if findings is not None and not findings.issuperset(ref["finding_ids"]):
            raise ValueError(f"{ref['id']}: unknown baseline finding_ids")
        references.append(ref)
    if len(hosts) < 2:
        raise ValueError("references must include at least two distinct hostnames")

    vision = _clean_fields(data.get("vision"), "product_thesis", "emotional_job", "anti_costume_check")
    removals = []
    for raw in _items(vision, "sacred_cows_removed"):
        removal = _clean_fields(raw, "item", "projection", "reason")
        if removal["projection"] not in JOURNEY_PROJECTIONS:
            raise ValueError("unknown sacred_cows_removed projection")
        removals.append(removal)
    vision["sacred_cows_removed"] = removals
    sig = _clean_fields(
        vision.get("bespoke_signature_object"), "name", "object", "gesture", "data_binding", "accessible_alternative",
    )
    sig["accessible_alternative"] = _validate_accessible_alternative(
        sig["accessible_alternative"],
        "vision.bespoke_signature_object.accessible_alternative",
        gesture=sig["gesture"],
    )
    vision["bespoke_signature_object"] = sig
    return {**data, "references": references, "vision": vision}


def pre_prototype_gate(
    research: dict,
    *,
    baseline: dict,
    evidence_dir: Path,
    max_evidence_age_days: int | None = None,
    now: datetime | None = None,
) -> dict:
    """Fail-closed pre-prototype gate required before generating target v3 and prototypes."""
    if baseline is None:
        raise ValueError("pre-prototype gate requires baseline")
    if evidence_dir is None:
        raise ValueError("pre-prototype gate requires evidence_dir")
    baseline_v = validate_baseline(baseline)
    if not baseline_v.get("journey_structure"):
        raise ValueError("pre-prototype gate requires baseline journey_structure")
    research_v = validate_research(
        research,
        baseline=baseline_v,
        evidence_dir=evidence_dir,
        require_verified_research=True,
        max_evidence_age_days=max_evidence_age_days,
        now=now,
    )
    verified_refs = []
    distinct_sources = set()
    for ref in research_v["references"]:
        source_domain = _external_source_domain(ref["url"])
        distinct_sources.add(source_domain)
        actual = ref["evidence"]
        entry = {
            "id": ref["id"],
            "source_domain": source_domain,
            "path": actual["path"],
            "media_type": actual["media_type"],
            "byte_size": actual["byte_size"],
            "sha256": actual["sha256"],
        }
        if "dimensions" in actual:
            entry["dimensions"] = actual["dimensions"]
        verified_refs.append(entry)
    return {
        "gate": "pre_prototype_research",
        "status": "PASS",
        "research_schema_version": 2,
        "required_target_schema_version": 3,
        "required_roadmap_schema_version": 2,
        "baseline_id": baseline_v["baseline_id"],
        "baseline_sha256": canonical_sha256(baseline_v),
        "research_sha256": canonical_sha256(research_v),
        "evidence_manifest_sha256": research_v["evidence_manifest_sha256"],
        "distinct_external_sources": sorted(distinct_sources),
        "verified_references": verified_refs,
        "banned_cliches_count": len(research_v["anti_slop_gate"]["banned_cliches"]),
        "anti_slop_checks_count": len(research_v["anti_slop_gate"]["slop_audit_checks"]),
    }


def scaffold_research(
    *,
    baseline: dict,
    evidence_dir: Path,
    references: list[tuple[str, str, str]],
    capture_method: str = "screenshot",
    captured_at: str | None = None,
    subject_url: str | None = None,
) -> dict:
    """Create a research.json v2 skeleton with verified evidence hashes and TODO deconstruction markers."""
    baseline_v = validate_baseline(baseline)
    if not baseline_v.get("journey_structure"):
        raise ValueError("scaffold_research requires baseline journey_structure")
    if len(references) < 2:
        raise ValueError("scaffold_research requires at least two references")
    method = _text(capture_method, "capture_method").strip().lower()
    if method not in CAPTURE_METHODS:
        raise ValueError(f"capture_method must be one of {', '.join(CAPTURE_METHODS)}")
    timestamp = (
        captured_at.strip()
        if captured_at is not None
        else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    _parse_iso_utc(timestamp, "captured_at")

    subject_domain: str | None = None
    if subject_url is not None:
        subject_url = _text(subject_url, "subject_url").strip()
        subject_domain = _subject_domain(subject_url)

    finding_ids = sorted(_finding_ids(baseline_v) or set())
    default_findings = [finding_ids[0]] if finding_ids else ["TODO-FINDING-ID"]

    ids: set[str] = set()
    paths: set[str] = set()
    shas: set[str] = set()
    sources: set[str] = set()
    visual_sources: set[str] = set()
    ref_docs: list[dict] = []

    for ref_id, rel_path, url in references:
        _fields({"id": ref_id}, "id")
        _unique_id({"id": ref_id}, ids)
        clean_url = _text(url, f"{ref_id}.url").strip()
        source = _external_source_domain(clean_url)
        if subject_domain is not None and source == subject_domain:
            raise ValueError(f"{ref_id}: reference url cannot share subject_url domain {subject_domain!r}")
        inspected = inspect_evidence_file(evidence_dir, rel_path)
        if inspected["path"] in paths:
            raise ValueError(f"duplicate reference evidence path: {inspected['path']!r}")
        if inspected["sha256"] in shas:
            raise ValueError(f"duplicate reference artifact_sha256: {inspected['sha256']}")
        paths.add(inspected["path"])
        shas.add(inspected["sha256"])
        sources.add(source)
        if inspected["media_type"] in VISUAL_MEDIA_TYPES:
            visual_sources.add(source)
        evidence_obj = {
            **inspected,
            "capture_method": method,
            "captured_at": timestamp,
        }
        ref_docs.append({
            "id": ref_id,
            "title": f"TODO: descriptive title for {source} reference",
            "url": clean_url,
            "artifact_sha256": inspected["sha256"],
            "evidence": evidence_obj,
            "finding_ids": list(default_findings),
            "grammar": {
                "hierarchy": f"TODO: deconstruct visual/information hierarchy observed in {inspected['path']}",
                "navigation": f"TODO: deconstruct navigation structure observed in {inspected['path']}",
                "interaction": f"TODO: deconstruct primary interaction mechanics in {inspected['path']}",
                "state_transition": f"TODO: deconstruct state transition and feedback pattern in {inspected['path']}",
                "typography": {
                    "typefaces": f"TODO: document typeface roles and pairings observed in {inspected['path']}",
                    "scale_and_weights": f"TODO: document size/leading/weight contrast observed in {inspected['path']}",
                    "craft_rule": f"TODO: distill one concrete typographic rule from {source}",
                },
                "materials": {
                    "surfaces": f"TODO: document surface layering and canvas tone in {inspected['path']}",
                    "elevation_and_borders": f"TODO: document border hairlines, tonal steps, or elevation restraint in {inspected['path']}",
                    "light_dark_behavior": f"TODO: document light/dark surface and contrast adaptation in {inspected['path']}",
                },
            },
            "adopt": f"TODO: concrete principle to adopt from {source}",
            "reject": f"TODO: concrete anti-pattern to reject from {source}",
        })

    if len(sources) < 2:
        raise ValueError("references must include at least two distinct external source domains")
    if len(visual_sources) < 2:
        raise ValueError(
            "references must include visual media captures (image/* or application/pdf) from at least two distinct external sources"
        )

    doc: dict = {
        "schema_version": 2,
        "baseline_id": baseline_v["baseline_id"],
        "baseline_sha256": canonical_sha256(baseline_v),
        "evidence_manifest_sha256": compute_evidence_manifest_sha256(ref_docs),
        "references": ref_docs,
        "anti_slop_gate": {
            "banned_cliches": [
                "TODO: banned AI-slop cliche 1 (e.g. purple-indigo gradient SaaS hero)",
                "TODO: banned AI-slop cliche 2 (e.g. decorative glassmorphism over dark mesh)",
                "TODO: banned AI-slop cliche 3 (e.g. generic KPI bento grid with sparkle icons)",
            ],
            "differentiation_thesis": "TODO: explain why this direction cannot be mistaken for a generic AI template",
            "typography_commitment": "TODO: state concrete typographic system grounded in captured references",
            "material_commitment": "TODO: state concrete surface/border/elevation craft grounded in captured references",
            "interaction_signature": "TODO: state bespoke interaction mechanic avoiding generic CRUD forms",
            "slop_audit_checks": [
                {
                    "id": "slop-check-1",
                    "cliche": "TODO: specific generic template cliche to prevent",
                    "replacement_rule": "TODO: structural and craft replacement rule",
                    "verification": "TODO: observable verification check on prototype frames",
                },
                {
                    "id": "slop-check-2",
                    "cliche": "TODO: second specific generic template cliche to prevent",
                    "replacement_rule": "TODO: second structural and craft replacement rule",
                    "verification": "TODO: second observable verification check on prototype frames",
                },
            ],
        },
        "vision": {
            "product_thesis": "TODO: state concrete structural product thesis",
            "emotional_job": "TODO: state the emotional job users hire this product for",
            "anti_costume_check": "TODO: state falsifiable structural test that proves this is not a reskin",
            "sacred_cows_removed": [
                {
                    "item": "TODO: legacy chrome or workflow element being removed",
                    "projection": "navigation",
                    "reason": "TODO: explain why removing this projection improves user decision speed",
                }
            ],
            "bespoke_signature_object": {
                "name": "TODO: signature object name",
                "object": "TODO: domain object manipulated directly",
                "gesture": "TODO: direct manipulation gesture",
                "data_binding": "TODO: real underlying data bound to this object",
                "accessible_alternative": "TODO: concrete non-drag keyboard and single-pointer button alternative",
            },
        },
    }
    if subject_url is not None:
        doc["subject_url"] = subject_url
    return doc


def _validate_directions(
    target: dict,
    baseline: dict,
    research: dict,
    *,
    prototype_dir: Path | None = None,
) -> set[str]:
    """Return only the projections changed by the chosen direction."""
    fingerprints, chosen_changes = set(), set()
    proto_paths: set[str] = set()
    sig_gesture = research["vision"]["bespoke_signature_object"]["gesture"]
    for proto in target["direction_prototypes"]:
        structure = validate_journey_structure(proto.get("journey_structure"))
        diff = compare_journey_structures(baseline["journey_structure"], structure)
        changed = set(diff["changed_projections"])
        if len(changed) < 2 or not diff["top3_changed"]:
            raise ValueError(f"{proto['id']}: change at least two projections including navigation, steps or primary_object")
        if diff["candidate_sha256"] in fingerprints:
            raise ValueError("duplicate prototype journey fingerprint")
        fingerprints.add(diff["candidate_sha256"])
        if proto["id"] == target["chosen_direction_id"]:
            chosen_changes = changed
        validate_contrast_pairs(proto.get("contrast_pairs"), require_themes=REQUIRED_THEMES)
        _validate_accessible_alternative(
            proto.get("accessible_alternative"),
            f"{proto['id']}.accessible_alternative",
            gesture=sig_gesture,
        )
        _fields(proto.get("buildability"), "data_source", "implementation_mechanism", "fallback_when_missing", "behavior_test")
        if "frame_path" in proto and proto["frame_path"] is not None:
            rel_frame = _safe_rel_path(proto["frame_path"], f"{proto['id']}.frame_path")
            if rel_frame in proto_paths:
                raise ValueError(f"duplicate prototype frame_path: {rel_frame!r}")
            proto_paths.add(rel_frame)
            if prototype_dir is not None:
                actual = inspect_evidence_file(prototype_dir, rel_frame)
                if actual["media_type"] not in VISUAL_MEDIA_TYPES:
                    raise ValueError(f"{proto['id']}: prototype frame must be visual media: {rel_frame}")
                if actual["sha256"] != proto["frame_sha256"].lower():
                    raise ValueError(
                        f"{proto['id']}: prototype frame SHA-256 mismatch for {rel_frame} "
                        f"(expected {proto['frame_sha256'].lower()}, actual {actual['sha256']})"
                    )
        elif prototype_dir is not None:
            raise ValueError(f"{proto['id']}: frame_path is required when verifying prototype_dir")
    claimed = {r["projection"] for r in research["vision"]["sacred_cows_removed"]}
    if claimed - chosen_changes:
        raise ValueError(f"sacred_cows_removed claims unchanged projections: {sorted(claimed - chosen_changes)}")
    return chosen_changes


def _validate_target_v3_bindings(target: dict, research_v: dict) -> None:
    """Enforce research v2 -> target v3 traceability, materials/typography, and anti-slop compliance."""
    declared_manifest = _lower_sha(target, "evidence_manifest_sha256")
    if declared_manifest != research_v["evidence_manifest_sha256"]:
        raise ValueError("target evidence_manifest_sha256 mismatch")

    for tkey in ("product_promise", "primary_owner_decision", "chosen_rationale"):
        _actionable_text(target[tkey], f"target.{tkey}")

    ref_by_id = {ref["id"]: ref for ref in research_v["references"]}
    ref_artifact_shas = {ref["artifact_sha256"] for ref in research_v["references"]}
    for proto in target["direction_prototypes"]:
        p_sha = _lower_sha(proto, "frame_sha256")
        if p_sha in ref_artifact_shas:
            raise ValueError(
                f"{proto['id']}: prototype frame_sha256 cannot reuse an external research reference artifact_sha256"
            )
    cited_sources: set[str] = set()
    for idx, pattern in enumerate(target["reference_patterns"]):
        ref_id = _text(pattern.get("reference_id"), f"reference_patterns[{idx}].reference_id").strip()
        if ref_id not in ref_by_id:
            raise ValueError(f"reference_patterns[{idx}].reference_id refers to unknown research reference: {ref_id!r}")
        _actionable_text(pattern["name"], f"reference_patterns[{idx}].name", min_words=2, min_chars=6)
        _actionable_text(pattern["rationale"], f"reference_patterns[{idx}].rationale")
        cited_sources.add(_external_source_domain(ref_by_id[ref_id]["url"]))
    if len(cited_sources) < 2:
        raise ValueError(
            "target v3 reference_patterns must cite researched references from at least two distinct external sources"
        )

    vs = target["visual_system"]
    _fields(vs, "hierarchy", "typography", "surfaces", "materials", "signature_motif")
    for key in ("hierarchy", "typography", "surfaces", "materials", "signature_motif"):
        _actionable_text(vs[key], f"visual_system.{key}")

    banned_norms = [" ".join(item.casefold().split()) for item in target["anti_patterns_banned"]]
    missing_cliches = [
        cliche
        for cliche in research_v["anti_slop_gate"]["banned_cliches"]
        if not any(" ".join(cliche.casefold().split()) in b for b in banned_norms)
    ]
    if missing_cliches:
        raise ValueError(
            f"target v3 anti_patterns_banned omits researched anti_slop_gate banned_cliches: {missing_cliches}"
        )

    expected_checks = {chk["id"] for chk in research_v["anti_slop_gate"]["slop_audit_checks"]}
    raw_compliance = _items(target, "anti_slop_compliance", len(expected_checks))
    seen_checks: set[str] = set()
    for idx, item in enumerate(raw_compliance):
        if not isinstance(item, dict):
            raise ValueError(f"anti_slop_compliance[{idx}] must be an object")
        cid = _text(item.get("check_id"), f"anti_slop_compliance[{idx}].check_id").strip()
        if cid in seen_checks:
            raise ValueError(f"duplicate anti_slop_compliance check_id: {cid!r}")
        if cid not in expected_checks:
            raise ValueError(f"unknown anti_slop_compliance check_id: {cid!r}")
        seen_checks.add(cid)
        _actionable_text(item.get("how_addressed"), f"anti_slop_compliance.{cid}.how_addressed")
        _actionable_text(item.get("prototype_evidence"), f"anti_slop_compliance.{cid}.prototype_evidence")
    if seen_checks != expected_checks:
        raise ValueError(
            f"target v3 anti_slop_compliance missing research slop_audit_checks: {sorted(expected_checks - seen_checks)}"
        )


def _validate_target_changes(
    data: dict,
    baseline: dict | None,
    research: dict | None,
    *,
    evidence_dir: Path | None = None,
    prototype_dir: Path | None = None,
    require_verified_research: bool = False,
    max_evidence_age_days: int | None = None,
    now: datetime | None = None,
) -> tuple[set[str] | None, dict | None]:
    """Validate against a normalized baseline. Legacy targets have no projection claims."""
    _header(data, (1, 2, 3))
    version = data["schema_version"]
    if require_verified_research and version != 3:
        raise ValueError("verified research flow requires target schema_version 3 (legacy downgrade forbidden)")
    if research is not None and isinstance(research, dict) and research.get("schema_version") == 2 and version != 3:
        raise ValueError("research v2 requires target schema_version 3 (legacy target downgrade forbidden)")
    if evidence_dir is not None and version != 3:
        raise ValueError("evidence_dir verification requires target schema_version 3 and research schema_version 2")
    if prototype_dir is not None and version != 3:
        raise ValueError("prototype_dir verification requires target schema_version 3")

    _fields(data, "product_promise", "primary_owner_decision", "chosen_direction_id", "chosen_rationale")
    for pattern in _items(data, "reference_patterns", 2):
        _fields(pattern, "name", "rationale")
    _fields(data.get("visual_system"), "hierarchy", "typography", "surfaces", "signature_motif")
    _strings(data, "anti_patterns_banned")
    _strings(data, "preserve_strengths", 0)
    _strings(data, "simplified_core_flow")
    ids, frames, theses = set(), set(), set()
    for prototype in _items(data, "direction_prototypes", 2):
        _fields(prototype, "id", "title", "structural_thesis", "journey_id")
        _unique_id(prototype, ids)
        frame = _sha(prototype, "frame_sha256").lower()
        thesis = " ".join(prototype["structural_thesis"].casefold().split())
        if frame in frames:
            raise ValueError("duplicate prototype frame_sha256")
        if thesis in theses:
            raise ValueError("duplicate prototype structural_thesis")
        frames.add(frame)
        theses.add(thesis)
    if data["chosen_direction_id"] not in ids:
        raise ValueError("chosen_direction_id must refer to a direction prototype")
    if version == 1:
        return None, None
    if version == 2:
        _sha(data, "research_sha256")
        if baseline is None or research is None:
            raise ValueError("target v2 requires baseline and research")
        if not baseline.get("journey_structure"):
            raise ValueError("target v2 requires baseline journey_structure")
        _check_baseline(data, baseline, "target")
        research_v = validate_research(research, baseline=baseline)
        if data["research_sha256"] != canonical_sha256(research_v):
            raise ValueError("target research_sha256 mismatch")
        return _validate_directions(data, baseline, research_v), research_v

    # Target schema_version 3 — Verified Visual & Brand Research bound flow.
    _lower_sha(data, "research_sha256")
    _lower_sha(data, "evidence_manifest_sha256")
    if baseline is None or research is None:
        raise ValueError("target v3 requires baseline and research")
    if evidence_dir is None:
        raise ValueError("target v3 requires evidence_dir to verify captured reference bytes")
    if not baseline.get("journey_structure"):
        raise ValueError("target v3 requires baseline journey_structure")
    if not isinstance(research, dict) or research.get("schema_version") != 2:
        raise ValueError("target v3 requires research schema_version 2 (legacy v1 research downgrade forbidden)")
    _check_baseline(data, baseline, "target")
    research_v = validate_research(
        research,
        baseline=baseline,
        evidence_dir=evidence_dir,
        require_verified_research=True,
        max_evidence_age_days=max_evidence_age_days,
        now=now,
    )
    if data["research_sha256"] != canonical_sha256(research_v):
        raise ValueError("target research_sha256 mismatch")
    _validate_target_v3_bindings(data, research_v)
    if prototype_dir is None:
        raise ValueError("target v3 requires --prototype-dir to verify rendered directions")
    return _validate_directions(data, baseline, research_v, prototype_dir=prototype_dir), research_v


def validate_target(
    data: dict,
    *,
    baseline: dict | None = None,
    research: dict | None = None,
    evidence_dir: Path | None = None,
    prototype_dir: Path | None = None,
    require_verified_research: bool = False,
    max_evidence_age_days: int | None = None,
    now: datetime | None = None,
) -> dict:
    baseline_v = validate_baseline(baseline) if baseline is not None else None
    _validate_target_changes(
        data,
        baseline_v,
        research,
        evidence_dir=evidence_dir,
        prototype_dir=prototype_dir,
        require_verified_research=require_verified_research,
        max_evidence_age_days=max_evidence_age_days,
        now=now,
    )
    return data


_COSMETIC = re.compile(
    r"\b(colou?rs?|recolou?r\w*|palettes?|hues?|gradients?|backgrounds?|borders?|radius|radii|"
    r"round(?:ed|ing)? corners?|paddings?|margins?|spacing|gaps?|fonts?|typeface|typography|"
    r"(?:text|font|type|icon)\s+sizes?|line\s+height|letter\s+spacing|icons?|iconography|"
    r"glyphs?|shadows?|tints?|opacity|strokes?|cosmetic|restyl\w*|reskin\w*|cień|tł(?:o|a|u|em)|tle|"
    r"(?:rozmiar|wielkoś\w*)\s+(?:tekstu|czcionk\w*|pisma|ikon\w*)|"
    r"(?:kolor|barw|palet|czcionk|obramow|cieni|zaokrągl|odstęp|margines|przemalow|"
    r"kosmetyczn|motyw|gradient|typografi|ikon|piktogram|interlini)\w*)\b"
)
_STRUCTURE = re.compile(
    r"\b(information architecture|ia|hierarchy|flows?|workflows?|navigation|layout|states?|"
    r"decisions?|steps?|screens?|panels?|sections?|columns?|routes?|tabs?|actions?|menus?|"
    r"sidebars?|forms?|journeys?|wizard|checkout|recovery|dashboard|queue|"
    r"(?:nawigacj|przepływ|układ|hierarchi|krok|etap|ekran|panel|sekcj|kolumn|zakładk|"
    r"kart|formularz|ścieżk|akcj|decyzj|widok|kolejk|proces|menu|pole|pola|pól)\w*)\b"
)
_RESHAPE = re.compile(
    r"\b(restructur|reorganiz|reorganis|redesign|rebuild|reorder|regroup|replac|rework|"
    r"rearrang|simplif|collaps|consolidat|merg|combin|split|flatten|remov|eliminat|"
    r"introduc|add|mov|reduc|promot|prioritiz|unif|convert|refram|rerout|"
    r"rethink|creat|shorten|streamlin|new|chang|updat|revis|"
    r"przebud|przeprojekt|przeorganiz|zmień|zmien|zmian|uproś|uprośc|uprosz|połącz|scal|"
    r"rozdziel|podziel|zastąp|usuń|usun|dodaj|przenieś|przenies|skróć|skróc|ogranicz)\w*\b"
)


_STRONG_STRUCT_VERB = re.compile(
    r"\b(replac\w*|restructur\w*|reorganiz\w*|reorganis\w*|redesign\w*|rebuild\w*|collaps\w*|"
    r"consolidat\w*|merg\w*|split\w*|flatten\w*|remov\w*|eliminat\w*|convert\w*|"
    r"zastąp\w*|przebud\w*|przeprojekt\w*|przeorganiz\w*|połącz\w*|scal\w*|rozdziel\w*|"
    r"usuń\w*|usun\w*|zamień\w*|zamien\w*)\b"
)
_COSMETIC_DIRECT_OBJECT = re.compile(
    r"\b(?:replac\w*|remov\w*|zastąp\w*|zamień\w*|zamien\w*|usuń\w*|usun\w*)\s+"
    r"(?:only\s+|just\s+|the\s+|wyłącznie\s+|jedynie\s+|tylko\s+)?"
    r"(?:colou?r\w*|palett\w*|font\w*|text\s+size|"
    r"icon\w*(?!\s+(?:only\s+)?(?:navigation|tab|side)?\s*(?:bar|rail|panel|menu|sidebar|strip)\b)|"
    r"shadow\w*|border\w*|background\w*|gradient\w*|"
    r"kolor\w*|barw\w*|palet\w*|czcionk\w*|rozmiar\w*|ikon\w*|cień|cieni\w*|obramow\w*|tł[oa]\w*|styl\w*)\b"
)


def is_cosmetic_only_change(text: str) -> bool:
    """Look for a separate structural change in English or Polish."""
    words = re.sub(r"[-_]+", " ", text.casefold())
    if not _COSMETIC.search(words):
        return False
    # Check whole-sentence structural replacement (e.g. "Replace icon-only navigation bar with sidebar"
    # or "Zastąp pasek ikon nawigacji bocznym panelem") while still rejecting cosmetic swaps
    # like "Zastąp ikony nawigacji" or "Replace the color of the form".
    positive_full = re.split(r"\b(?:without|no|not|keeping|preserving|bez|nie|zachowując|pozostawiając)\b", words)[0]
    if (
        _STRONG_STRUCT_VERB.search(positive_full)
        and _STRUCTURE.search(positive_full)
        and not _COSMETIC_DIRECT_OBJECT.search(positive_full)
    ):
        # Ensure at least one structural target exists outside cosmetic property nouns
        if re.search(
            r"\b(sidebar\w*|panel\w*|stack\w*|drawer\w*|wizard\w*|tab\s+bar|navigation\s+bar|"
            r"split\s+view|single\s+canvas|flow\w*|workflow\w*|step\w*|screen\w*|journey\w*|"
            r"przepływ\w*|krok\w*|ekran\w*|zakładk\w*|ścieżk\w*|układ\w*)\b",
            positive_full,
        ):
            return False
    separators = r"[,.;\n]|\b(?:and|but|then|plus|with|while|alongside|i|oraz|ale|następnie|przy czym|wraz z)\b"
    for clause in re.split(separators, words):
        clause = re.split(r"\b(?:without|no|not|keeping|preserving|bez|nie|zachowując|pozostawiając)\b", clause)[0]
        if not _COSMETIC.search(clause) and _RESHAPE.search(clause) and _STRUCTURE.search(clause):
            return False
    return True


def _validate_jumps(jumps: object) -> None:
    if not isinstance(jumps, dict) or not jumps:
        raise ValueError("target_dimension_jumps must be a non-empty object")
    for dim, pair in jumps.items():
        if dim not in DIMENSIONS:
            raise ValueError(f"unknown dimension {dim!r}")
        if not isinstance(pair, list) or len(pair) != 2 or any(t not in QUALITY_TIERS for t in pair):
            raise ValueError(f"{dim} requires two quality tiers")
        if QUALITY_TIERS.index(pair[1]) <= QUALITY_TIERS.index(pair[0]):
            raise ValueError(f"{dim} must jump to a strictly higher quality tier")


def _ordered_initiatives(
    data: dict,
    finding_ids: set[str] | None = None,
    *,
    target: dict | None = None,
    baseline: dict | None = None,
    research: dict | None = None,
    evidence_dir: Path | None = None,
    prototype_dir: Path | None = None,
    require_verified_research: bool = False,
    max_evidence_age_days: int | None = None,
    now: datetime | None = None,
) -> tuple[list[dict], dict | None]:
    """Validate all initiatives, then return a deterministic dependency-first order and verified research."""
    _header(data, (1, 2))
    version = data["schema_version"]
    _sha(data, "target_sha256")
    if require_verified_research and version != 2:
        raise ValueError("verified research flow requires roadmap schema_version 2 (legacy downgrade forbidden)")
    if version == 2:
        _lower_sha(data, "baseline_sha256")
        _lower_sha(data, "target_sha256")
        _lower_sha(data, "research_sha256")
        _lower_sha(data, "evidence_manifest_sha256")
    if require_verified_research and (target is None or baseline is None or research is None or evidence_dir is None):
        raise ValueError(
            "verified research roadmap validation requires --baseline, --target, --research, and --evidence-dir"
        )
    if target is not None and isinstance(target, dict) and target.get("schema_version") == 3 and version != 2:
        raise ValueError(
            "target v3 requires roadmap schema_version 2 with research_sha256 and evidence_manifest_sha256 "
            "(legacy roadmap downgrade forbidden)"
        )
    if research is not None and isinstance(research, dict) and research.get("schema_version") == 2 and version != 2:
        raise ValueError("research v2 requires roadmap schema_version 2 (legacy roadmap downgrade forbidden)")
    if evidence_dir is not None and version != 2:
        raise ValueError(
            "evidence_dir verification requires roadmap schema_version 2, target schema_version 3, and research schema_version 2"
        )
    if prototype_dir is not None and version != 2:
        raise ValueError("prototype_dir verification requires roadmap schema_version 2 and target schema_version 3")

    changes = None
    research_v = None
    if baseline is not None:
        known = _finding_ids(baseline)
        if known is not None:
            finding_ids = known if finding_ids is None else finding_ids & known
    if target is not None:
        if version == 2 and (not isinstance(target, dict) or target.get("schema_version") != 3):
            raise ValueError("roadmap v2 requires target schema_version 3 (legacy target downgrade forbidden)")
        changes, research_v = _validate_target_changes(
            target,
            baseline,
            research,
            evidence_dir=evidence_dir,
            prototype_dir=prototype_dir,
            require_verified_research=require_verified_research or (version == 2),
            max_evidence_age_days=max_evidence_age_days,
            now=now,
        )
        if baseline is not None and target["schema_version"] == 1:
            _check_baseline(target, baseline, "target")
        for key in ("baseline_id", "baseline_sha256"):
            if data[key] != target[key]:
                raise ValueError(f"roadmap {key} mismatch")
        if data["target_sha256"] != canonical_sha256(target):
            raise ValueError("roadmap target_sha256 mismatch")
        if version == 2:
            if data["research_sha256"] != target["research_sha256"]:
                raise ValueError("roadmap research_sha256 mismatch")
            if data["evidence_manifest_sha256"] != target["evidence_manifest_sha256"]:
                raise ValueError("roadmap evidence_manifest_sha256 mismatch")
    elif research is not None:
        if version == 2 and (not isinstance(research, dict) or research.get("schema_version") != 2):
            raise ValueError("roadmap v2 requires research schema_version 2 (legacy research downgrade forbidden)")
        research_v = validate_research(
            research,
            baseline=baseline,
            evidence_dir=evidence_dir,
            require_verified_research=require_verified_research or (version == 2),
            max_evidence_age_days=max_evidence_age_days,
            now=now,
        )
        if version == 2:
            if data["research_sha256"] != canonical_sha256(research_v):
                raise ValueError("roadmap research_sha256 mismatch")
            if data["evidence_manifest_sha256"] != research_v["evidence_manifest_sha256"]:
                raise ValueError("roadmap evidence_manifest_sha256 mismatch")
    elif evidence_dir is not None:
        raise ValueError("evidence_dir verification requires research")

    items = _items(data, "initiatives")
    seen = set()
    for item in items:
        _fields(item, "id", "title", "target_principle", "structural_change", "expected_delta")
        _unique_id(item, seen)
        wave = item.get("wave")
        if type(wave) is not int or wave not in (1, 2, 3):
            raise ValueError("wave must be 1, 2 or 3")
        if type(item.get("vertical_slice")) is not bool:
            raise ValueError("vertical_slice must be a boolean")
        if item.get("effort") not in ("S", "M", "L"):
            raise ValueError("effort must be S, M or L")
        for key in ("finding_ids", "affected_journeys", "acceptance_checks", "evidence_required"):
            _strings(item, key)
        for key in ("preserve", "dependencies", "risk"):
            _strings(item, key, 0)
        if "changed_projections" in item or changes is not None:
            declared = set(_strings(item, "changed_projections"))
            unknown_proj = declared - set(JOURNEY_PROJECTIONS)
            if unknown_proj:
                raise ValueError(f"{item['id']}: unknown changed_projections: {sorted(unknown_proj)}")
            if changes is not None:
                unsupported = declared - changes
                if unsupported:
                    raise ValueError(f"{item['id']}: unsupported changed_projections: {sorted(unsupported)}")
        if finding_ids is not None:
            missing = set(item["finding_ids"]) - finding_ids
            if missing:
                raise ValueError(f"unknown baseline finding_ids: {sorted(missing)}")
        _validate_jumps(item.get("target_dimension_jumps"))
        if (wave == 1 or item["vertical_slice"]) and is_cosmetic_only_change(item["structural_change"]):
            raise ValueError(f"{item['id']}: cosmetic-only structural_change is insufficient")
    if not any(item["wave"] == 1 and item["vertical_slice"] for item in items):
        raise ValueError("wave 1 must contain a vertical_slice initiative")

    by_id = {item["id"]: item for item in items}
    for item in items:
        for dep in item["dependencies"]:
            if dep not in by_id:
                raise ValueError(f"missing dependency {dep!r}")
            if by_id[dep]["wave"] > item["wave"]:
                raise ValueError(f"{item['id']} depends on a later wave: {dep}")
    sorter = TopologicalSorter({key: item["dependencies"] for key, item in by_id.items()})
    try:
        # Stable wave grouping preserves same-wave dependencies. Edges to later waves are forbidden.
        return sorted((by_id[key] for key in sorter.static_order()), key=lambda item: item["wave"]), research_v
    except CycleError as exc:
        raise ValueError(f"dependency cycle: {' -> '.join(exc.args[1])}") from exc


def validate_roadmap(
    data: dict,
    *,
    baseline_finding_ids: set[str] | None = None,
    target: dict | None = None,
    baseline: dict | None = None,
    research: dict | None = None,
    evidence_dir: Path | None = None,
    prototype_dir: Path | None = None,
    require_verified_research: bool = False,
    max_evidence_age_days: int | None = None,
    now: datetime | None = None,
) -> dict:
    # Standalone v1 roadmap checks also accept a findings-only baseline.
    if target is not None and baseline is not None:
        baseline = validate_baseline(baseline)
    if isinstance(data, dict) and data.get("schema_version") == 2 and target is None:
        raise ValueError("roadmap v2 validation requires --target, --baseline, --research and evidence files")
    _ordered_initiatives(
        data,
        baseline_finding_ids,
        target=target,
        baseline=baseline,
        research=research,
        evidence_dir=evidence_dir,
        prototype_dir=prototype_dir,
        require_verified_research=require_verified_research,
        max_evidence_age_days=max_evidence_age_days,
        now=now,
    )
    return data


def _select(items: list[dict], wave: int | None, initiative_ids: list[str] | None) -> list[dict]:
    if wave is not None and (type(wave) is not int or wave not in (1, 2, 3)):
        raise ValueError("wave must be 1, 2 or 3")
    selected = {i["id"] for i in items if wave is None or i["wave"] == wave}
    if initiative_ids is not None:
        requested = set(_strings({"initiative_ids": initiative_ids}, "initiative_ids"))
        if requested - selected:
            raise ValueError(f"unknown initiatives in selection: {sorted(requested - selected)}")
        selected = requested
    if not selected:
        raise ValueError("no initiatives in selected wave")
    for item in reversed(items):
        if item["id"] in selected:
            selected.update(item["dependencies"])
    return [i for i in items if i["id"] in selected]


def _finding_ids(baseline: dict) -> set[str] | None:
    if "findings" not in baseline:
        return None
    ids = set()
    for finding in _items(baseline, "findings", 0):
        if not isinstance(finding, dict):
            raise ValueError("baseline findings must be objects")
        ids.add(_text(finding.get("id", finding.get("finding_id")), "finding id"))
    return ids


def compile_roadmap_to_plan(
    *,
    roadmap: dict,
    target: dict,
    baseline: dict,
    goal: str,
    research: dict | None = None,
    wave: int | None = None,
    initiative_ids: list[str] | None = None,
    default_check: list[str],
    limits: dict | None = None,
    permissions: dict | None = None,
    evidence_dir: Path | None = None,
    prototype_dir: Path | None = None,
    require_verified_research: bool = False,
    max_evidence_age_days: int | None = None,
    now: datetime | None = None,
) -> dict:
    """Bind the complete source documents, even when compiling only a subset."""
    from nestra_profiles import resolve_profiles
    from nestra_run import normalize_and_validate_plan

    baseline_norm = validate_baseline(baseline)
    if target is None:
        raise ValueError("compile-plan requires a target")
    ordered, research_v = _ordered_initiatives(
        roadmap,
        target=target,
        baseline=baseline_norm,
        research=research,
        evidence_dir=evidence_dir,
        prototype_dir=prototype_dir,
        require_verified_research=require_verified_research,
        max_evidence_age_days=max_evidence_age_days,
        now=now,
    )
    selected = _select(ordered, wave, initiative_ids)
    criteria, milestones = [], []
    direction = next(p for p in target["direction_prototypes"] if p["id"] == target["chosen_direction_id"])
    for item in selected:
        covers = []
        for n, check in enumerate(item["acceptance_checks"], 1):
            cid = f"{item['id']}.{n}"
            covers.append(cid)
            criteria.append({"id": cid, "text": check, "check": default_check})
        risk = sorted({"ui", "ux-journey", *(r.lower().strip() for r in item["risk"])})
        jumps = ", ".join(f"{key} {a} -> {b}" for key, (a, b) in sorted(item["target_dimension_jumps"].items()))
        task_lines = [
            item["structural_change"],
            f"Direction: {direction['title']} — {direction['structural_thesis']}",
            f"Principle: {item['target_principle']}",
            f"Journeys: {', '.join(item['affected_journeys'])}",
            f"Expected delta: {item['expected_delta']} ({jumps})",
            f"Preserve: {', '.join(target['preserve_strengths'] + item['preserve'])}",
            f"Evidence: {', '.join(item['evidence_required'])}",
        ]
        if target["schema_version"] == 3 and research_v is not None:
            vs = target["visual_system"]
            task_lines.extend([
                f"Typography: {vs['typography']}",
                f"Materials: {vs['materials']}",
                f"Anti-AI-Slop banned: {', '.join(research_v['anti_slop_gate']['banned_cliches'])}",
                f"Research provenance: research={target['research_sha256'][:12]} evidence={target['evidence_manifest_sha256'][:12]}",
            ])
        task = "\n".join(task_lines)
        profiles = resolve_profiles(risk=risk, task=task + "\n" + " ".join(risk))["profiles"]
        milestones.append({"id": item["id"], "title": item["title"], "task": task,
                           "covers": covers, "risk": risk, "profiles": profiles})
    plan = normalize_and_validate_plan({
        "schema_version": "0.6", "goal": goal, "criteria": criteria, "milestones": milestones,
        "limits": {} if limits is None else limits,
        "permissions": {} if permissions is None else permissions,
    })
    plan["product_upgrade"] = {
        "baseline_id": baseline_norm["baseline_id"], "baseline_sha256": target["baseline_sha256"],
        "target_sha256": roadmap["target_sha256"], "roadmap_sha256": canonical_sha256(roadmap),
        "chosen_direction_id": direction["id"], "initiative_ids": [i["id"] for i in selected],
    }
    if target["schema_version"] == 3:
        plan["product_upgrade"]["evidence_manifest_sha256"] = target["evidence_manifest_sha256"]
    if target["schema_version"] in (2, 3):
        # Already verified against the canonical research document by _validate_target_changes.
        plan["product_upgrade"]["research_sha256"] = target["research_sha256"]
    elif research is not None:
        plan["product_upgrade"]["research_sha256"] = canonical_sha256(validate_research(research, baseline=baseline_norm))
    return plan


def export_initiatives_to_idea_hive_payload(roadmap: dict, *, version: str = "v0.18.0") -> list[dict]:
    # Exporting unapproved idea text only needs the shape, never a verification verdict.
    _ordered_initiatives(roadmap)
    if len(_text(version, "version")) > 32:
        raise ValueError("candidate_version exceeds 32 characters")
    ideas = []
    for item in roadmap["initiatives"]:
        note = f"Baseline {roadmap['baseline_id']} / initiative {item['id']} / wave {item['wave']}"
        if len(note) > 512:
            raise ValueError("candidate_note exceeds 512 characters")
        ideas.append({
            "text": f"{item['title']} — {item['structural_change']}"[:1024],
            "why": f"{item['expected_delta']} ({item['target_principle']})"[:1024],
            "candidate_version": version, "candidate_note": note,
        })
    return ideas


def _load(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path} must be a regular non-symlink JSON file")
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return obj


def _parse_reference_spec(raw: str) -> tuple[str, str, str]:
    parts = raw.split("=", 2)
    if len(parts) != 3 or not all(p.strip() for p in parts):
        raise ValueError(
            f"invalid --reference spec {raw!r}; expected id=relative_path=https://domain.example/path"
        )
    return parts[0].strip(), parts[1].strip(), parts[2].strip()


def _add_evidence_args(sub: argparse.ArgumentParser, *, include_prototype_dir: bool = False) -> None:
    sub.add_argument("--evidence-dir", type=Path, help="Local directory containing captured reference evidence files")
    if include_prototype_dir:
        sub.add_argument("--prototype-dir", type=Path, help="Directory of rendered prototype frames (required for target v3)")
    sub.add_argument(
        "--require-verified-research",
        action="store_true",
        help="Forbid legacy v1/v2 downgrades and enforce verified research v2 / target v3 / roadmap v2",
    )
    sub.add_argument(
        "--max-evidence-age-days",
        type=int,
        help="Optional maximum allowed age (days) for evidence.captured_at timestamps",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate-research", "validate-target", "validate-roadmap", "export-ideas"):
        sub = commands.add_parser(name)
        key = "roadmap" if name == "export-ideas" else name.removeprefix("validate-")
        inputs = sub.add_mutually_exclusive_group(required=True)
        inputs.add_argument("path", nargs="?", type=Path)
        inputs.add_argument(f"--{key}", dest="source", type=Path)
        if name.startswith("validate-"):
            sub.add_argument("--json", action="store_true", help="Emit JSON (default)")
            sub.add_argument("--baseline", type=Path)
            _add_evidence_args(sub, include_prototype_dir=(name in ("validate-target", "validate-roadmap")))
        if name == "validate-research":
            sub.add_argument(
                "--gate",
                action="store_true",
                help="Run strict pre-prototype gate check (requires v2 research, baseline journey_structure, and --evidence-dir)",
            )
            sub.add_argument("--out", "--output", type=Path)
        if name in ("validate-target", "validate-roadmap"):
            sub.add_argument("--research", type=Path)
        if name == "validate-roadmap":
            sub.add_argument("--target", type=Path)
        if name == "export-ideas":
            sub.add_argument("--version", default="v0.18.0")
            sub.add_argument("--out", "--output", type=Path)

    inspect_cmd = commands.add_parser(
        "inspect-evidence",
        help="Offline verify local captured evidence bytes, format integrity, dimensions, and SHA-256",
    )
    inspect_cmd.add_argument("--evidence-dir", type=Path, required=True)
    inspect_cmd.add_argument("--file", action="append", dest="files", help="Relative path inside --evidence-dir (repeatable)")
    inspect_cmd.add_argument("--all", action="store_true", help="Inspect all supported non-hidden evidence files")
    inspect_cmd.add_argument("--out", "--output", type=Path)
    inspect_cmd.add_argument("--json", action="store_true", help="Emit JSON (default)")

    init_cmd = commands.add_parser(
        "init-research",
        help="Scaffold a research.json v2 skeleton with verified offline evidence hashes and TODO deconstruction markers",
    )
    init_cmd.add_argument("--baseline", type=Path, required=True)
    init_cmd.add_argument("--evidence-dir", type=Path, required=True)
    init_cmd.add_argument(
        "--reference",
        action="append",
        dest="references",
        required=True,
        help="Repeatable id=relative_path=https://brand.com/page spec (>= 2 distinct external sources)",
    )
    init_cmd.add_argument("--subject-url", help="Optional subject app URL to prevent self-referential citations")
    init_cmd.add_argument("--capture-method", default="screenshot", choices=CAPTURE_METHODS)
    init_cmd.add_argument("--captured-at", help="Optional UTC ISO-8601 timestamp (defaults to current UTC time)")
    init_cmd.add_argument("--out", "--output", type=Path)

    gate_cmd = commands.add_parser(
        "pre-prototype-gate",
        help="Fail-closed pre-prototype gate verifying research v2, captured evidence bytes, deconstruction, and Anti-AI-Slop",
    )
    gate_cmd.add_argument("--research", type=Path, required=True)
    gate_cmd.add_argument("--baseline", type=Path, required=True)
    gate_cmd.add_argument("--evidence-dir", type=Path, required=True)
    gate_cmd.add_argument("--max-evidence-age-days", type=int)
    gate_cmd.add_argument("--out", "--output", type=Path)
    gate_cmd.add_argument("--json", action="store_true", help="Emit JSON (default)")

    compile_cmd = commands.add_parser("compile-plan")
    for key in ("baseline", "target", "roadmap"):
        compile_cmd.add_argument(f"--{key}", type=Path, required=True)
    compile_cmd.add_argument("--research", type=Path)
    compile_cmd.add_argument("--legacy", action="store_true",
                             help="Reproduce a pre-evidence roadmap v1 only. New plans require verified research.")
    _add_evidence_args(compile_cmd, include_prototype_dir=True)
    compile_cmd.add_argument("--goal", required=True)
    compile_cmd.add_argument("--wave", type=int, choices=(1, 2, 3))
    compile_cmd.add_argument("--initiative-id", action="append", dest="initiative_ids")
    compile_cmd.add_argument("--default-check", "--check-json", required=True, type=json.loads,
                             help='JSON argv, e.g. ["python3","-m","unittest"]')
    compile_cmd.add_argument("--limits", type=json.loads)
    compile_cmd.add_argument("--permissions", type=json.loads)
    compile_cmd.add_argument("--out", "--output", type=Path)
    args = parser.parse_args(argv)
    try:
        baseline = _load(args.baseline) if getattr(args, "baseline", None) else None
        research = _load(args.research) if getattr(args, "research", None) else None
        evidence_dir = getattr(args, "evidence_dir", None)
        prototype_dir = getattr(args, "prototype_dir", None)
        require_verified = bool(getattr(args, "require_verified_research", False))
        max_age = getattr(args, "max_evidence_age_days", None)

        if args.command == "inspect-evidence":
            if not args.files and not args.all:
                raise ValueError("inspect-evidence requires --file (repeatable) or --all")
            result = inspect_evidence_directory(args.evidence_dir, files=args.files)
        elif args.command == "init-research":
            refs = [_parse_reference_spec(spec) for spec in args.references]
            result = scaffold_research(
                baseline=baseline,
                evidence_dir=args.evidence_dir,
                references=refs,
                capture_method=args.capture_method,
                captured_at=args.captured_at,
                subject_url=args.subject_url,
            )
        elif args.command == "pre-prototype-gate":
            result = pre_prototype_gate(
                research,
                baseline=baseline,
                evidence_dir=args.evidence_dir,
                max_evidence_age_days=max_age,
            )
        elif args.command == "compile-plan":
            roadmap = _load(args.roadmap)
            if args.legacy and (require_verified or roadmap.get("schema_version") != 1):
                raise ValueError("--legacy is only for pre-evidence roadmap v1")
            result = compile_roadmap_to_plan(
                roadmap=roadmap,
                target=_load(args.target),
                baseline=baseline,
                research=research,
                goal=args.goal,
                wave=args.wave,
                initiative_ids=args.initiative_ids,
                default_check=args.default_check,
                limits=args.limits,
                permissions=args.permissions,
                evidence_dir=evidence_dir,
                prototype_dir=prototype_dir,
                require_verified_research=not args.legacy,
                max_evidence_age_days=max_age,
            )
        else:
            data = _load(args.path or args.source)
            if args.command == "validate-research":
                if args.gate:
                    result = pre_prototype_gate(
                        data,
                        baseline=baseline,
                        evidence_dir=evidence_dir,
                        max_evidence_age_days=max_age,
                    )
                else:
                    result = validate_research(
                        data,
                        baseline=baseline,
                        evidence_dir=evidence_dir,
                        require_verified_research=require_verified,
                        max_evidence_age_days=max_age,
                    )
            elif args.command == "validate-target":
                result = validate_target(
                    data,
                    baseline=baseline,
                    research=research,
                    evidence_dir=evidence_dir,
                    prototype_dir=prototype_dir,
                    require_verified_research=require_verified,
                    max_evidence_age_days=max_age,
                )
            elif args.command == "validate-roadmap":
                target = _load(args.target) if args.target else None
                result = validate_roadmap(
                    data,
                    target=target,
                    baseline=baseline,
                    research=research,
                    evidence_dir=evidence_dir,
                    prototype_dir=prototype_dir,
                    require_verified_research=require_verified,
                    max_evidence_age_days=max_age,
                )
            else:
                result = export_initiatives_to_idea_hive_payload(data, version=args.version)
        output = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
        if getattr(args, "out", None):
            if args.out.is_symlink():
                raise ValueError(f"refusing to write through symlink: {args.out}")
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(output, encoding="utf-8")
        else:
            print(output, end="")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
