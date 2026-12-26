"""Brand icon generation, geometry, palette, legibility and reproducibility checks."""

from __future__ import annotations

import ast
import hashlib
import itertools
import math
import re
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

PAPER = (0xF4, 0xF0, 0xE6)  # #F4F0E6
INK = (0x0B, 0x24, 0x20)  # #0B2420
CORAL = (0xFF, 0x6B, 0x4A)  # #FF6B4A
MINT = (0x28, 0xD6, 0xA6)
MINT_SAFE = (0x0F, 0x7A, 0x61)
CORAL_SAFE = (0xC4, 0x3E, 0x26)
FORBIDDEN_COLORS = ((0x25, 0x63, 0xEB), (0x18, 0xBC, 0xF2), (0x64, 0xA7, 0x0B))

# Interior points in the 256-unit viewBox used to probe the sweep geometry.
GEOMETRY_SAMPLES = (
    ("top pass", (130, 60), INK),
    ("middle pass", (130, 129), INK),
    ("bottom pass", (120, 191), INK),
    ("right U-turn", (214, 95), INK),
    ("left U-turn", (43, 161), INK),
    ("dock dot", (168, 185), CORAL),
    ("gap top/middle", (110, 95), PAPER),
    ("gap middle/bottom", (120, 160), PAPER),
    ("paper top right", (226, 30), PAPER),
    ("paper bottom left", (30, 232), PAPER),
)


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


def _viewbox_pixel(size: int, pixels: bytes, vx: float, vy: float):
    """Sample the pixel covering a viewBox coordinate (canvas is size x size)."""
    scale = size / 256.0
    return _pixel(size, pixels, int(vx * scale), int(vy * scale))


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


def _composite(rgb: tuple[int, int, int], alpha: float, bg) -> tuple[int, int, int]:
    return tuple(round(rgb[i] * alpha + bg[i] * (1.0 - alpha)) for i in range(3))


def _downsample_16(size: int, pixels: bytes, bg) -> list[list[tuple[int, int, int]]]:
    """Premultiplied 16x16 box downsample of the RGBA render composited on bg."""
    factor = size // 16
    assert factor * 16 == size
    out = []
    for ty in range(16):
        row = []
        for tx in range(16):
            acc = [0.0, 0.0, 0.0]
            alpha_sum = 0.0
            for dy in range(factor):
                for dx in range(factor):
                    px = _pixel(size, pixels, tx * factor + dx, ty * factor + dy)
                    alpha = px[3] / 255.0
                    alpha_sum += alpha
                    for i in range(3):
                        acc[i] += px[i] * alpha
            count = factor * factor
            alpha_avg = alpha_sum / count
            if alpha_sum > 0:
                rgb = tuple(acc[i] / alpha_sum for i in range(3))
            else:
                rgb = (0.0, 0.0, 0.0)
            row.append(_composite(rgb, alpha_avg, bg))
        out.append(row)
    return out


def _in_palette_triangle(rgb: tuple[int, int, int], tolerance: float = 2.5) -> bool:
    """True when rgb lies in the PAPER/INK/CORAL convex hull (antialias blends)."""
    a = tuple(float(c) for c in PAPER)
    b = tuple(float(c) for c in INK)
    c = tuple(float(v) for v in CORAL)
    p = tuple(float(v) for v in rgb)
    v0 = tuple(b[i] - a[i] for i in range(3))
    v1 = tuple(c[i] - a[i] for i in range(3))
    v2 = tuple(p[i] - a[i] for i in range(3))
    d00 = sum(x * x for x in v0)
    d01 = sum(x * y for x, y in zip(v0, v1))
    d11 = sum(x * x for x in v1)
    d20 = sum(x * y for x, y in zip(v2, v0))
    d21 = sum(x * y for x, y in zip(v2, v1))
    denom = d00 * d11 - d01 * d01
    u = (d11 * d20 - d01 * d21) / denom
    v = (d00 * d21 - d01 * d20) / denom
    if u >= -0.02 and v >= -0.02 and u + v <= 1.02:
        return True

    def segment_distance(point, start, end) -> float:
        edge = tuple(end[i] - start[i] for i in range(3))
        rel = tuple(point[i] - start[i] for i in range(3))
        length2 = sum(x * x for x in edge)
        t = sum(rel[i] * edge[i] for i in range(3)) / length2
        t = max(0.0, min(1.0, t))
        return math.sqrt(sum((rel[i] - t * edge[i]) ** 2 for i in range(3)))

    return any(
        segment_distance(p, start, end) <= tolerance
        for start, end in ((a, b), (b, c), (c, a))
    )


@pytest.mark.parametrize(
    ("filename", "size"), [("icon.png", 256), ("icon@2x.png", 512)]
)
def test_icon_dimensions_alpha_and_tile(filename: str, size: int) -> None:
    width, height, pixels = _decode_rgba(BRAND_DIR / filename)
    assert (width, height) == (size, size)
    corners = [(0, 0), (size - 1, 0), (0, size - 1), (size - 1, size - 1)]
    for x, y in corners:
        assert _pixel(size, pixels, x, y) == (0, 0, 0, 0)
    # The rounded paper tile is exact PAPER away from the trajectory.
    assert _pixel(size, pixels, size // 10, size - size // 10) == (*PAPER, 255)
    assert _pixel(size, pixels, size - size // 10, size // 10) == (*PAPER, 255)
    alphas = set(pixels[3::4])
    assert 0 in alphas and 255 in alphas
    assert any(0 < a < 255 for a in alphas)


@pytest.mark.parametrize(("filename", "scale"), [("icon.png", 1), ("icon@2x.png", 2)])
def test_icon_sweep_geometry(filename: str, scale: int) -> None:
    size = 256 * scale
    _, _, pixels = _decode_rgba(BRAND_DIR / filename)
    for label, (vx, vy), expected in GEOMETRY_SAMPLES:
        actual = _pixel(size, pixels, int(vx * scale), int(vy * scale))
        assert actual == (*expected, 255), f"{label}: got {actual}"


@pytest.mark.parametrize("filename", ["icon.png", "icon@2x.png"])
def test_icon_uses_only_the_three_brand_colors(filename: str) -> None:
    _size, _, pixels = _decode_rgba(BRAND_DIR / filename)
    from collections import Counter

    opaque = Counter(
        tuple(pixels[i : i + 3])
        for i in range(0, len(pixels), 4)
        if pixels[i + 3] == 255
    )
    # All three brand colors are actually present, in meaningful quantity.
    assert opaque[PAPER] > 1000
    assert opaque[INK] > 1000
    assert opaque[CORAL] > 100
    # No mint, no safe variants, no forbidden blues/greens.
    for unused in (MINT, MINT_SAFE, CORAL_SAFE, *FORBIDDEN_COLORS):
        assert opaque[unused] == 0
    # Any flat opaque area belongs to the three-color palette.
    extra = [
        color
        for color, count in opaque.items()
        if count >= 500 and color not in (PAPER, INK, CORAL)
    ]
    assert extra == []
    # Every visible pixel (edges included) is a blend of PAPER/INK/CORAL only.
    outside = 0
    for i in range(0, len(pixels), 4):
        if pixels[i + 3] == 0:
            continue
        if not _in_palette_triangle(tuple(pixels[i : i + 3])):
            outside += 1
    assert outside == 0
    # Explicit forbidden color check over every pixel.
    for i in range(0, len(pixels), 4):
        assert tuple(pixels[i : i + 3]) not in FORBIDDEN_COLORS


def test_palette_contrast_on_paper_and_ink() -> None:
    ink_on_paper = _contrast(INK, PAPER)
    coral_on_paper = _contrast(CORAL, PAPER)
    coral_on_ink = _contrast(CORAL, INK)
    # Trajectory reads on the paper tile; tile separates from an INK page.
    assert ink_on_paper == pytest.approx(14.3, abs=0.1)
    assert ink_on_paper >= 7.0
    assert _contrast(PAPER, INK) == pytest.approx(14.3, abs=0.1)
    # Coral dock is a graphic accent: clear on ink, still visible on paper.
    assert coral_on_ink == pytest.approx(5.8, abs=0.1)
    assert coral_on_ink >= 3.0
    assert coral_on_paper == pytest.approx(2.5, abs=0.1)
    assert coral_on_paper >= 2.0


def test_trajectory_has_three_passes_and_dock_is_connected() -> None:
    size, _, pixels = _decode_rgba(BRAND_DIR / "icon.png")

    def is_ink(px) -> bool:
        return px[3] == 255 and _contrast(px[:3], INK) < _contrast(px[:3], PAPER)

    # Scan a vertical line through all three passes (x = 130 in viewBox units).
    runs = []
    start = None
    for y in range(32, 224):
        if is_ink(_pixel(size, pixels, 130, y)):
            if start is None:
                start = y
        elif start is not None:
            runs.append((start, y - 1))
            start = None
    if start is not None:
        runs.append((start, 223))
    assert len(runs) == 3, f"expected three passes, found {runs}"
    # Each pass is a solid ink band with clear PAPER gaps between passes.
    for first, second in itertools.pairwise(runs):
        assert first[1] - first[0] >= 18
        assert second[0] - first[1] >= 32

    # Scan the final pass into the dock: ink runs straight into the coral disc.
    ink_end = None
    coral_start = None
    coral_run = 0
    for x in range(74, 200):
        px = _pixel(size, pixels, x, 185)
        if is_ink(px):
            ink_end = x
        if px == (*CORAL, 255):
            if coral_start is None:
                coral_start = x
            coral_run += 1
    assert ink_end is not None and coral_start is not None
    assert coral_start - ink_end <= 2, "dock must attach to the trajectory"
    # No paper gap between the end of the ink stroke and the coral dock.
    between = [_pixel(size, pixels, x, 185)[:3] for x in range(ink_end, coral_start)]
    assert all(_contrast(rgb, PAPER) > 1.0 for rgb in between)
    assert coral_run >= 48  # solid coral dock, not a speck
    # Dock disc is a real circle ~52 px wide and tall.
    coral_rows = 0
    coral_width = 0
    for y in range(150, 220):
        xs = [x for x in range(130, 205) if _pixel(size, pixels, x, y) == (*CORAL, 255)]
        if xs:
            coral_rows += 1
            coral_width = max(coral_width, len(xs))
    assert coral_rows >= 44 and coral_width >= 44


def test_16px_legibility_on_paper_and_ink() -> None:
    size, _, pixels = _decode_rgba(BRAND_DIR / "icon.png")
    for bg in (PAPER, INK):
        grid = _downsample_16(size, pixels, bg)
        # At 16 px the tile is present (opaque interior, transparent corners).
        assert grid[8][8] is not None

        def is_dark(rgb) -> bool:
            return _relative_luminance(rgb) < 0.22

        def is_coral(rgb) -> bool:
            r, g, b = rgb
            return r - b >= 70 and r >= 170 and g <= 160

        # Three dark bands on a central column, separated by clear gaps.
        column = [is_dark(grid[y][6]) for y in range(2, 14)]
        bands = []
        start = None
        for index, dark in enumerate(column):
            if dark and start is None:
                start = index + 2
            elif not dark and start is not None:
                bands.append((start, index + 2))
                start = None
        if start is not None:
            bands.append((start, 14))
        assert len(bands) == 3, f"16px passes not distinct on {bg}: {bands}"
        for band, gap in itertools.pairwise(bands):
            assert band[1] - band[0] >= 2
            assert gap[0] - band[1] >= 2
        # Coral dock remains readable at 16 px on both backgrounds.
        coral_pixels = sum(1 for row in grid for rgb in row if is_coral(rgb))
        assert coral_pixels >= 2, f"dock not legible at 16px on {bg}"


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


def test_generator_uses_stdlib_only() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    allowed = {
        "__future__",
        "argparse",
        "itertools",
        "math",
        "pathlib",
        "struct",
        "zlib",
    }
    assert modules <= allowed, f"unexpected generator imports: {modules - allowed}"


def test_svg_source_is_flat_and_matches_brief() -> None:
    svg = SVG_PATH.read_text(encoding="utf-8")
    assert 'viewBox="0 0 256 256"' in svg
    assert 'role="img"' in svg and 'aria-label="Vacufy"' in svg
    assert "<title>Vacufy</title>" in svg
    assert '<rect width="256" height="256" rx="40" fill="#F4F0E6"/>' in svg
    assert (
        '<path d="M84 62C116 62 148 59 180 59A36 36 0 0 1 180 131'
        "C148 131 112 128 74 128A33 33 0 0 0 74 194"
        'C112 194 142 187 168 185" fill="none" stroke="#0B2420" '
        'stroke-width="26" stroke-linecap="round" stroke-linejoin="round"/>'
    ) in svg
    assert '<circle cx="168" cy="185" r="26" fill="#FF6B4A"/>' in svg
    # Exactly three flat brand colors, no forbidden constructs.
    assert set(re.findall(r"#[0-9A-Fa-f]{6}", svg)) == {
        "#F4F0E6",
        "#0B2420",
        "#FF6B4A",
    }
    lowered = svg.lower()
    for forbidden in (
        "gradient",
        "shadow",
        "filter",
        "<text",
        "<style",
        "font",
        "<image",
        "href",
        "script",
        "#2563eb",
        "#18bcf2",
        "#64a70b",
    ):
        assert forbidden not in lowered
    assert len(svg.encode("utf-8")) < 2048
