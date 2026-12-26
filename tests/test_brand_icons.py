"""Brand icon generation, geometry, contrast and reproducibility checks."""

from __future__ import annotations

import hashlib
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "gen_brand_icons.py"
BRAND_DIR = REPO_ROOT / "custom_components" / "vacufy" / "brand"
SVG_PATH = REPO_ROOT / "assets" / "brand" / "icon.svg"

INK = (0x0B, 0x24, 0x20)
CREAM = (0xF4, 0xF0, 0xE6)
MINT = (0x28, 0xD6, 0xA6)
CORAL = (0xFF, 0x6B, 0x4A)
FORBIDDEN_BLUE = (0x25, 0x63, 0xEB)


def _decode_rgba(path: Path) -> tuple[int, int, bytes]:
    """Decode an 8-bit RGBA PNG produced by the generator (filter 0 only)."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    offset = 8
    idat = bytearray()
    width = height = 0
    while offset < len(data):
        (length,) = struct.unpack(">I", data[offset : offset + 4])
        tag = data[offset + 4 : offset + 8]
        payload = data[offset + 8 : offset + 8 + length]
        offset += 12 + length
        if tag == b"IHDR":
            width, height, depth, color_type, _, _, _ = struct.unpack(
                ">IIBBBBB", payload
            )
            assert (depth, color_type) == (8, 6)
        elif tag == b"IDAT":
            idat += payload
        elif tag == b"IEND":
            break
    raw = zlib.decompress(bytes(idat))
    stride = 1 + width * 4
    assert len(raw) == stride * height
    rows = bytearray()
    for y in range(height):
        start = y * stride
        assert raw[start] == 0, "expected filter type 0"
        rows += raw[start + 1 : start + stride]
    return width, height, bytes(rows)


def _pixel(size: int, pixels: bytes, x: int, y: int) -> tuple[int, int, int, int]:
    i = (y * size + x) * 4
    return tuple(pixels[i : i + 4])


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    channels = []
    for value in rgb:
        c = value / 255.0
        channels.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    la, lb = _relative_luminance(a), _relative_luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    ("filename", "size"), [("icon.png", 256), ("icon@2x.png", 512)]
)
def test_icon_dimensions_alpha_and_corners(filename: str, size: int) -> None:
    width, height, pixels = _decode_rgba(BRAND_DIR / filename)
    assert (width, height) == (size, size)
    corners = [(0, 0), (size - 1, 0), (0, size - 1), (size - 1, size - 1)]
    for x, y in corners:
        assert _pixel(size, pixels, x, y) == (0, 0, 0, 0)
    # Tile interior is opaque ink; edges carry antialiased alpha values.
    assert _pixel(size, pixels, size // 20, size // 2) == (*INK, 255)
    alphas = set(pixels[3::4])
    assert 0 in alphas and 255 in alphas
    assert any(0 < a < 255 for a in alphas)


@pytest.mark.parametrize(("filename", "scale"), [("icon.png", 1), ("icon@2x.png", 2)])
def test_icon_geometry_colors(filename: str, scale: int) -> None:
    size = 256 * scale
    _, _, pixels = _decode_rgba(BRAND_DIR / filename)
    # Sample pixel centres that land inside the stroke/core, away from edges.
    samples = [
        (int(94.5 * scale), int(133.0 * scale), CREAM),
        (int(104.5 * scale), int(105.0 * scale), MINT),
        (int(194.0 * scale), int(52.0 * scale), CORAL),
    ]
    for x, y, color in samples:
        assert _pixel(size, pixels, x, y) == (*color, 255)


@pytest.mark.parametrize("filename", ["icon.png", "icon@2x.png"])
def test_icon_has_no_saas_blue(filename: str) -> None:
    size, _, pixels = _decode_rgba(BRAND_DIR / filename)
    for i in range(0, len(pixels), 4):
        assert tuple(pixels[i : i + 3]) != FORBIDDEN_BLUE
    # Brief palette checks: only the four brand colours plus blends on tile/bg.
    assert _pixel(size, pixels, 0, 0) == (0, 0, 0, 0)


def test_palette_contrast_at_least_three_to_one() -> None:
    cream_on_ink = _contrast(CREAM, INK)
    mint_on_ink = _contrast(MINT, INK)
    coral_on_ink = _contrast(CORAL, INK)
    assert cream_on_ink >= 3.0
    assert mint_on_ink >= 3.0
    assert coral_on_ink >= 3.0
    assert cream_on_ink == pytest.approx(14.3, abs=0.1)
    assert mint_on_ink == pytest.approx(8.8, abs=0.1)


def test_generator_is_deterministic_and_matches_committed_assets(
    tmp_path: Path,
) -> None:
    hashes = []
    for run in ("a", "b"):
        out_dir = tmp_path / run
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--out-dir", str(out_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
        assert "icon.png" in result.stdout
        hashes.append(
            {
                name: _sha256(out_dir / name)
                for name in ("icon.png", "icon@2x.png", "icon.svg")
            }
        )
    assert hashes[0] == hashes[1]
    assert hashes[0]["icon.png"] == _sha256(BRAND_DIR / "icon.png")
    assert hashes[0]["icon@2x.png"] == _sha256(BRAND_DIR / "icon@2x.png")
    assert hashes[0]["icon.svg"] == _sha256(SVG_PATH)


def test_svg_source_is_flat_and_matches_brief() -> None:
    svg = SVG_PATH.read_text(encoding="utf-8")
    assert 'viewBox="0 0 256 256"' in svg
    assert '<rect width="256" height="256" rx="62" fill="#0B2420"/>' in svg
    assert (
        '<path d="M61 86 L128 180 L195 86" fill="none" stroke="#F4F0E6" '
        'stroke-width="24" stroke-linecap="round" stroke-linejoin="round"/>'
    ) in svg
    assert (
        '<path d="M81 70 L128 140 L175 70" fill="none" stroke="#28D6A6" '
        'stroke-width="11" stroke-linecap="round" stroke-linejoin="round"/>'
    ) in svg
    assert '<circle cx="194" cy="52" r="11" fill="#FF6B4A"/>' in svg
    lowered = svg.lower()
    for forbidden in ("gradient", "shadow", "filter", "#2563eb", "<text"):
        assert forbidden not in lowered
