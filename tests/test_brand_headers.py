"""Contract tests for the Vacufy P1 wordmark and README headers (Lot H).

Owns: assets/brand/header-light.png, assets/brand/header-dark.png,
assets/brand/wordmark.svg, scripts/gen_brand_headers.py.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets" / "brand"
GENERATOR = ROOT / "scripts" / "gen_brand_headers.py"
WORDMARK_SVG = ASSETS / "wordmark.svg"

# Fixed brand palette (brief).
PAPER = (0xF4, 0xF0, 0xE6)
INK = (0x0B, 0x24, 0x20)
MUTED = (0x4A, 0x5A, 0x52)
MINT = (0x28, 0xD6, 0xA6)
MINT_SAFE = (0x0F, 0x7A, 0x61)
CORAL = (0xFF, 0x6B, 0x4A)
CORAL_SAFE = (0xC4, 0x3E, 0x26)
FORBIDDEN = [(0x25, 0x63, 0xEB), (0x18, 0xBC, 0xF2), (0x64, 0xA7, 0x0B)]

HEADER_SPECS = {
    "light": {
        "path": ASSETS / "header-light.png",
        "background": PAPER,
        "required": [PAPER, INK, MUTED, MINT_SAFE, CORAL_SAFE],
        "absent": [MINT, CORAL],
        "ink": INK,
        "route": MINT_SAFE,
        "dock": CORAL_SAFE,
    },
    "dark": {
        "path": ASSETS / "header-dark.png",
        "background": INK,
        "required": [INK, PAPER, MINT, CORAL],
        "absent": [MUTED, MINT_SAFE, CORAL_SAFE],
        "ink": PAPER,
        "route": MINT,
        "dock": CORAL,
    },
}


def _load_generator():
    name = "vacufy_gen_brand_headers_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, GENERATOR)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _luminance(pixel: tuple[int, int, int]) -> float:
    return 0.2126 * pixel[0] + 0.7152 * pixel[1] + 0.0722 * pixel[2]


def _is_accent_green(pixel: tuple[int, int, int]) -> bool:
    return pixel[1] > pixel[0] + 35 and pixel[1] > pixel[2] + 12 and pixel[1] > 70


def _is_coral(pixel: tuple[int, int, int]) -> bool:
    return pixel[0] > pixel[1] + 45 and pixel[0] > pixel[2] + 45 and pixel[0] > 110


def _count_pixels(image: Image.Image, box, predicate) -> int:
    x0, y0, x1, y1 = box
    return sum(
        1
        for y in range(y0, y1)
        for x in range(x0, x1)
        if predicate(image.getpixel((x, y)))
    )


def _pixel_centroid(image: Image.Image, box, predicate) -> tuple[float, float]:
    x0, y0, x1, y1 = box
    points = [
        (x, y)
        for y in range(y0, y1)
        for x in range(x0, x1)
        if predicate(image.getpixel((x, y)))
    ]
    assert points, f"no matching pixels in {box}"
    return (
        sum(x for x, _ in points) / len(points),
        sum(y for _, y in points) / len(points),
    )


# ---------------------------------------------------------------------------
# Header PNG contracts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_header_png_size_palette_and_budget(theme):
    path = HEADER_SPECS[theme]["path"]
    assert path.is_file(), f"missing {path}"
    assert path.stat().st_size <= 40_000, "headers must stay under 40 KB"

    with Image.open(path) as image:
        assert image.format == "PNG"
        assert image.size == (1280, 320)
        assert image.mode == "P", "must be a pre-quantised palette PNG (no dither)"
        assert "transparency" not in image.info
        rgb = image.convert("RGB")
        colors = rgb.getcolors(maxcolors=10_000)
    assert colors is not None
    unique = len(colors)
    assert 1 < unique <= 128, f"{theme} header uses {unique} colours"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_header_flat_background_and_palette_exactness(theme):
    spec = HEADER_SPECS[theme]
    background = spec["background"]
    with Image.open(spec["path"]) as image:
        rgb = image.convert("RGB")
    width, height = rgb.size

    # Flat background: all corners, edge midpoints and a large majority of pixels.
    samples = [
        (0, 0),
        (width - 1, 0),
        (0, height - 1),
        (width - 1, height - 1),
        (width // 2, 0),
        (width // 2, height - 1),
        (0, height // 2),
        (width - 1, height // 2),
        (2, 2),
        (width - 3, 2),
        (2, height - 3),
        (width - 3, height - 3),
    ]
    assert all(rgb.getpixel(xy) == background for xy in samples)
    colors = dict((color, count) for count, color in rgb.getcolors(maxcolors=10_000))
    assert colors[background] / (width * height) > 0.7

    # Theme brand colours are present exactly (no drift through quantisation).
    for color in spec["required"]:
        assert colors.get(color, 0) > 0, f"{theme} missing exact {color}"
    # Off-theme brand colours never leak in.
    for color in spec["absent"]:
        assert colors.get(color, 0) == 0, f"{theme} leaks {color}"
    # Explicitly forbidden colours.
    for color in FORBIDDEN:
        assert colors.get(color, 0) == 0


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_header_composition_regions(theme):
    spec = HEADER_SPECS[theme]
    with Image.open(spec["path"]) as image:
        rgb = image.convert("RGB")

    is_ink = (
        (lambda pixel: _luminance(pixel) < 110)
        if theme == "light"
        else (lambda pixel: _luminance(pixel) > 180)
    )

    # 1. Hand-drawn wordmark occupies the upper-left brand block.
    assert _count_pixels(rgb, (56, 48, 512, 180), is_ink) > 5000
    # 2. Subtitle sits below it (MUTED on light, PAPER on dark).
    assert _count_pixels(rgb, (56, 210, 700, 256), is_ink) > 1500
    # 3. Floor plan + route + caption on the right, caption aligned under the plan.
    assert _count_pixels(rgb, (700, 34, 1226, 250), is_ink) > 5000
    assert _count_pixels(rgb, (700, 34, 1226, 250), _is_accent_green) > 3000
    assert _count_pixels(rgb, (700, 256, 1230, 300), _is_accent_green) > 1500
    # 4. Single coral dock point seated in the wall dock bay (x ~1208, y ~206).
    dock_box = (1180, 185, 1230, 230)
    assert _count_pixels(rgb, dock_box, _is_coral) > 120
    cx, cy = _pixel_centroid(rgb, dock_box, _is_coral)
    assert abs(cx - 1208) <= 2.5 and abs(cy - 206) <= 2.5


# ---------------------------------------------------------------------------
# Wordmark SVG contract
# ---------------------------------------------------------------------------


def test_wordmark_svg_is_vector_paths_not_font_text():
    assert WORDMARK_SVG.is_file()
    text = WORDMARK_SVG.read_text(encoding="utf-8")
    assert len(text.encode()) < 8000
    assert 'viewBox="0 0 456 132"' in text
    assert "<title>Vacufy</title>" in text
    assert 'aria-label="Vacufy"' in text

    lower = text.lower()
    for banned in (
        "<text",
        "<tspan",
        "<image",
        "font-family",
        "@font-face",
        "<style",
        "href",
        "gradient",
        "filter",
        "shadow",
        "class=",
    ):
        assert banned not in lower

    paths = re.findall(r'<path d="([^"]+)"\s*/>', text)
    assert len(paths) == 6, "one stroke path per letter of Vacufy"
    commands = set()
    for path in paths:
        commands.update(re.findall(r"[A-Za-z]", path))
        assert "Z" not in commands
    assert commands <= {"M", "L", "C", "A"}
    # The V and u carry arc turns (U-turn at the floor), the y carries its return sweep.
    assert any("A10.5 10.5 0 0 0" in path for path in paths)
    assert sum("A27.5 27.5" in path for path in paths) >= 2

    hex_colors = set(re.findall(r"#[0-9A-Fa-f]{6}", text))
    assert hex_colors == {"#0B2420"}
    assert 'stroke="#0B2420"' in text
    assert 'stroke-width="13.5"' in text
    assert 'fill="none"' in text
    assert 'stroke-linecap="round"' in text
    assert 'stroke-linejoin="round"' in text


# ---------------------------------------------------------------------------
# Wordmark geometry and raster legibility checks
# ---------------------------------------------------------------------------


def test_wordmark_geometry_spacing_and_raster():
    generator = _load_generator()
    assert generator.WM_ORDER == "Vacufy"
    assert generator.WM_STROKE == 13.5
    assert generator.WM_OFFSETS == {
        "V": 0.0,
        "a": 96.0,
        "c": 178.0,
        "u": 248.0,
        "f": 328.0,
        "y": 394.0,
    }

    # Every letter has ink in its own horizontal band.
    alpha = generator.render_wordmark(132, INK).getchannel("A")
    width, height = alpha.size
    assert (width, height) == (456, 132)
    bands = {
        "V": (0, 103),
        "a": (96, 165),
        "c": (178, 235),
        "u": (248, 318),
        "f": (328, 381),
        "y": (394, 456),
    }
    for letter, (x0, x1) in bands.items():
        ink = sum(
            1
            for x in range(x0, min(x1, width))
            for y in range(height)
            if alpha.getpixel((x, y)) > 0
        )
        assert ink > 500, f"letter {letter} looks empty in its band"

    # Ink column runs: V+a join, then c, u, f, y are cleanly separated.
    columns = [max(alpha.getpixel((x, y)) for y in range(height)) for x in range(width)]
    runs = []
    start = None
    for x, value in enumerate(columns):
        if value > 0 and start is None:
            start = x
        elif value == 0 and start is not None:
            runs.append((start, x - 1))
            start = None
    if start is not None:
        runs.append((start, width - 1))
    assert len(runs) == 5, f"expected V+a, c, u, f, y runs, got {runs}"
    gaps = [runs[i + 1][0] - runs[i][1] - 1 for i in range(len(runs) - 1)]
    assert min(gaps) >= 4, f"letters touch: gaps {gaps}"

    # Bounds stay inside the viewBox with no clipping.
    bbox = alpha.getbbox()
    assert bbox is not None
    assert bbox[0] <= 2 and bbox[1] <= 2
    assert bbox[2] >= 452 and bbox[3] <= 132


def test_wordmark_f_hook_turns_down():
    generator = _load_generator()
    curves = [command for command in generator.WM_COMMANDS["f"] if command[0] == "C"]
    assert len(curves) == 2, "f must draw an open curved hook, not a flat top bar"
    hook_end = curves[-1][1][-1]
    assert hook_end[1] >= 13.0, "f hook must turn down so it cannot read as a flat F"


@pytest.mark.parametrize("height", [24, 32, 48])
def test_wordmark_legible_at_small_heights(height):
    generator = _load_generator()
    image = generator.render_wordmark(height, INK)
    alpha = image.getchannel("A")
    width, expected_height = image.size
    assert expected_height == height
    assert width >= round(456 * height / 132) - 1

    bbox = alpha.getbbox()
    assert bbox is not None
    assert bbox[0] <= 1 and bbox[1] <= 1
    assert bbox[2] >= width - 2 and bbox[3] >= height - 2
    ink = sum(1 for value in alpha.tobytes() if value > 127) / (width * height)
    assert 0.12 < ink < 0.40, f"unexpected ink coverage {ink:.3f}"

    # Repeated renders are identical (no hidden state).
    assert image.tobytes() == generator.render_wordmark(height, INK).tobytes()


# ---------------------------------------------------------------------------
# Copy budget and generator provenance
# ---------------------------------------------------------------------------


def test_copy_budget_is_honest_technical_metadata():
    generator = _load_generator()
    assert generator.SUBTITLE == "Home Assistant integration for iRobot v4"
    assert generator.CAPTION == "SCHEMATIC · v0.3.0 · MIT"
    assert len(generator.SUBTITLE) <= 60
    parts = generator.CAPTION.split(" · ")
    assert len(parts) <= 3, "no microbar with more than three items"
    assert parts[0].isupper()
    assert "v0.3.0" in parts and "MIT" in parts
    copy = (generator.SUBTITLE + " " + generator.CAPTION).lower()
    for marketing in (
        "revolution",
        "ultimate",
        "best-in-class",
        "powerful",
        "smartest",
        "effortless",
        "roomba",
    ):
        assert marketing not in copy

    source = GENERATOR.read_text(encoding="utf-8")
    # Two text draw calls plus the vector wordmark = three text elements maximum.
    assert source.count("draw.text(") == 2

    # Fixed palette declared in the generator matches the brief exactly.
    assert generator.PALETTE == {
        "PAPER": PAPER,
        "INK": INK,
        "MUTED": MUTED,
        "MINT": MINT,
        "MINT_SAFE": MINT_SAFE,
        "CORAL": CORAL,
        "CORAL_SAFE": CORAL_SAFE,
    }


def test_generator_fonts_pinned_and_not_committed():
    source = GENERATOR.read_text(encoding="utf-8")
    assert "raw.githubusercontent.com/vercel/geist-font/" in source
    assert "d07fbc10040381664adb11ca590ba9402ee1914c" in source
    assert "73894e0448cae90a92b6c2f8732b7bb9acb7b94c418bff559dad4a18e1de9659" in source
    assert "87c2aff9723544a9adaea19d92e42a33705c9723624801b6e0224c2206a6af0d" in source
    assert "sans" in source and "mono" in source

    # No font binaries belong in the repository.
    font_suffixes = {".ttf", ".otf", ".woff", ".woff2"}
    fonts = [
        path
        for path in ROOT.rglob("*")
        if path.is_file() and path.suffix.lower() in font_suffixes
    ]
    assert fonts == [], f"font binaries must not be committed: {fonts}"


def test_generator_is_deterministic_and_matches_committed_assets(tmp_path):
    runs = []
    for label in ("a", "b"):
        out_dir = tmp_path / label
        result = subprocess.run(
            [sys.executable, str(GENERATOR), "--out-dir", str(out_dir)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        assert "wrote" in result.stdout
        runs.append(out_dir)

    names = ["header-light.png", "header-dark.png", "wordmark.svg"]
    committed = {
        "header-light.png": ASSETS / "header-light.png",
        "header-dark.png": ASSETS / "header-dark.png",
        "wordmark.svg": WORDMARK_SVG,
    }
    for name in names:
        hashes = {_sha256(out / name) for out in runs} | {_sha256(committed[name])}
        assert len(hashes) == 1, f"{name} is not reproducible: {hashes}"
    assert sorted(path.name for path in runs[0].iterdir()) == sorted(names)
