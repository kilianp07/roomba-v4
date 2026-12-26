#!/usr/bin/env python3
"""Generate the Vacufy P1 brand headers and wordmark (deterministic).

Outputs:
  assets/brand/header-light.png   1280x320, flat PAPER background, <= 40 KB, <= 128 colours
  assets/brand/header-dark.png    1280x320, flat INK background,   <= 40 KB, <= 128 colours
  assets/brand/wordmark.svg       hand-built "Vacufy" monoline paths (no <text>, no font)

The wordmark is drawn from the cleaning-trajectory idea: the V is two passes joined
by a U-turn at the floor, the u repeats the U-turn, the c is an open pass and the y
returns to its dock with a hooked sweep. Letter spacing is set by hand (OFFSETS),
not by a font. Support lines use Geist Sans / Geist Mono (SIL OFL 1.1), fetched by
pinned URL and verified against a pinned SHA-256 into ~/.cache/vacufy-fonts; the
font binaries are never committed to this repository.

Rendering is pure Pillow at 2x supersampling, then median-cut quantised without
dither with the fixed brand colours pinned in the palette. No timestamps, no random
state: two runs produce identical SHA-256 digests.
"""

from __future__ import annotations

import argparse
import hashlib
import math
import os
import pathlib
import urllib.request
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont

ROOT = pathlib.Path(__file__).resolve().parent.parent
ASSETS_BRAND_DIR = ROOT / "assets" / "brand"

# Fixed brand palette (brief: no colours beyond these).
PAPER = (0xF4, 0xF0, 0xE6)  # #F4F0E6
INK = (0x0B, 0x24, 0x20)  # #0B2420
MUTED = (0x4A, 0x5A, 0x52)  # #4A5A52
MINT = (0x28, 0xD6, 0xA6)  # #28D6A6
MINT_SAFE = (0x0F, 0x7A, 0x61)  # #0F7A61
CORAL = (0xFF, 0x6B, 0x4A)  # #FF6B4A
CORAL_SAFE = (0xC4, 0x3E, 0x26)  # #C43E26
PALETTE = {
    "PAPER": PAPER,
    "INK": INK,
    "MUTED": MUTED,
    "MINT": MINT,
    "MINT_SAFE": MINT_SAFE,
    "CORAL": CORAL,
    "CORAL_SAFE": CORAL_SAFE,
}
# Colours each theme is allowed to emit exactly (no off-theme accents).
THEME_PINNED = {
    "light": [PAPER, INK, MUTED, MINT_SAFE, CORAL_SAFE],
    "dark": [INK, PAPER, MINT, CORAL],
}

# Copy: at most three text elements including the wordmark.
SUBTITLE = "Home Assistant integration for iRobot v4"
CAPTION = "SCHEMATIC · v0.3.0 · MIT"

WIDTH, HEIGHT = 1280, 320
SUPERSAMPLE = 2
MAX_COLORS = 128
MAX_BYTES = 40 * 1024


@dataclass(frozen=True)
class FontSpec:
    filename: str
    url: str
    sha256: str


# Geist Sans / Geist Mono variable fonts, pinned to vercel/geist-font commit
# d07fbc10040381664adb11ca590ba9402ee1914c (SIL Open Font License 1.1).
FONT_SPECS = {
    "sans": FontSpec(
        filename="Geist-Variable.ttf",
        url=(
            "https://raw.githubusercontent.com/vercel/geist-font/"
            "d07fbc10040381664adb11ca590ba9402ee1914c/"
            "fonts/Geist/variable/Geist%5Bwght%5D.ttf"
        ),
        sha256="73894e0448cae90a92b6c2f8732b7bb9acb7b94c418bff559dad4a18e1de9659",
    ),
    "mono": FontSpec(
        filename="GeistMono-Variable.ttf",
        url=(
            "https://raw.githubusercontent.com/vercel/geist-font/"
            "d07fbc10040381664adb11ca590ba9402ee1914c/"
            "fonts/GeistMono/variable/GeistMono%5Bwght%5D.ttf"
        ),
        sha256="87c2aff9723544a9adaea19d92e42a33705c9723624801b6e0224c2206a6af0d",
    ),
}


def font_cache_dir() -> pathlib.Path:
    env = os.environ.get("VACUFY_FONT_CACHE")
    if env:
        return pathlib.Path(env).expanduser()
    return pathlib.Path.home() / ".cache" / "vacufy-fonts"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ensure_font(spec: FontSpec) -> pathlib.Path:
    """Return a verified local copy of a pinned font (download if absent)."""
    cache = font_cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / spec.filename
    if path.is_file():
        if _sha256_bytes(path.read_bytes()) == spec.sha256:
            return path
        path.unlink()
    try:
        with urllib.request.urlopen(spec.url, timeout=60) as response:
            data = response.read()
    except OSError as exc:  # pragma: no cover - network failure path
        raise RuntimeError(
            f"cannot fetch {spec.url}; place the verified font at {path}"
        ) from exc
    digest = _sha256_bytes(data)
    if digest != spec.sha256:
        raise RuntimeError(
            f"font hash mismatch for {spec.filename}: {digest} != {spec.sha256}"
        )
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    return path


def load_font(kind: str, size: int, weight: int) -> ImageFont.FreeTypeFont:
    spec = FONT_SPECS[kind]
    font = ImageFont.truetype(str(ensure_font(spec)), size)
    font.set_variation_by_axes([weight])
    return font


# ---------------------------------------------------------------------------
# Wordmark geometry (viewBox 456 x 132, monoline stroke 13.5, round caps)
# ---------------------------------------------------------------------------

WM_WIDTH, WM_HEIGHT = 456.0, 132.0
WM_STROKE = 13.5
WM_OFFSETS = {"V": 0.0, "a": 96.0, "c": 178.0, "u": 248.0, "f": 328.0, "y": 394.0}
WM_ORDER = "Vacufy"


def wordmark_commands() -> dict[str, list[tuple]]:
    """Centerline path commands per letter; drawn, not typeset."""
    cx, cy, r = 34.25, 75.5, 27.5
    ang = math.radians(65.0)
    c_start = (cx + r * math.cos(-ang), cy + r * math.sin(-ang))
    c_end = (cx + r * math.cos(ang), cy + r * math.sin(ang))
    return {
        # V: left pass descends, U-turn at the floor, right pass climbs.
        "V": [
            ("M", [(6.75, 9.0)]),
            ("C", [(17.0, 39.5), (28.0, 69.0), (39.5, 93.5)]),
            ("A", [(10.5, 10.5, 0, 0, 0), (60.5, 93.5)]),
            ("C", [(71.5, 69.0), (82.5, 36.5), (95.0, 7.5)]),
        ],
        # a: round bowl with a right stem set on the same x-height.
        "a": [
            ("M", [(cx, cy - r)]),
            ("A", [(r, r, 0, 1, 1), (cx, cy + r)]),
            ("A", [(r, r, 0, 1, 1), (cx, cy - r)]),
            ("M", [(60.75, 48.0)]),
            ("L", [(60.75, 104.0)]),
        ],
        # c: an open pass, aperture facing the following letter.
        "c": [
            ("M", [(c_start[0], c_start[1])]),
            ("A", [(r, r, 0, 1, 0), (c_end[0], c_end[1])]),
        ],
        # u: a second U-turn that echoes the V.
        "u": [
            ("M", [(6.75, 48.0)]),
            ("L", [(6.75, 75.5)]),
            ("A", [(r, r, 0, 0, 0), (61.75, 75.5)]),
            ("L", [(61.75, 48.0)]),
        ],
        # f: tall stem, open hook turning down, crossbar at x-height.
        "f": [
            ("M", [(16.0, 104.0)]),
            ("L", [(16.0, 30.0)]),
            ("C", [(16.0, 16.0), (24.0, 8.0), (36.0, 8.0)]),
            ("C", [(40.0, 8.0), (42.0, 10.0), (43.0, 15.0)]),
            ("M", [(6.0, 48.0)]),
            ("L", [(43.0, 48.0)]),
        ],
        # y: two branches meet, then the right one sweeps home to dock.
        "y": [
            ("M", [(6.75, 48.0)]),
            ("C", [(11.0, 64.0), (19.0, 80.0), (30.0, 96.0)]),
            ("M", [(55.0, 48.0)]),
            ("C", [(51.0, 66.0), (43.5, 83.0), (33.0, 98.0)]),
            ("C", [(26.0, 111.0), (19.0, 120.0), (12.0, 120.0)]),
        ],
    }


WM_COMMANDS = wordmark_commands()


def _sample_arc(
    x1: float,
    y1: float,
    rx: float,
    ry: float,
    rot: float,
    large: int,
    sweep: int,
    x2: float,
    y2: float,
    steps: int = 32,
) -> list[tuple[float, float]]:
    """Sample a circular SVG arc (rx == ry) into points after its start."""
    r = rx
    dx = (x1 - x2) / 2.0
    dy = (y1 - y2) / 2.0
    d2 = dx * dx + dy * dy
    r2 = r * r
    if d2 > r2 + 1e-9:
        r = math.sqrt(d2)
        r2 = r * r
    rad = math.sqrt(max(0.0, (r2 - d2) / (d2 if d2 else 1e-12)))
    sign = -1 if large == sweep else 1
    cx = (x1 + x2) / 2.0 + sign * rad * (y1 - y2) / 2.0
    cy = (y1 + y2) / 2.0 + sign * rad * (x2 - x1) / 2.0
    a1 = math.atan2(y1 - cy, x1 - cx)
    a2 = math.atan2(y2 - cy, x2 - cx)
    da = a2 - a1
    if sweep == 0 and da > 0:
        da -= 2.0 * math.pi
    if sweep == 1 and da < 0:
        da += 2.0 * math.pi
    return [
        (cx + r * math.cos(a1 + da * i / steps), cy + r * math.sin(a1 + da * i / steps))
        for i in range(1, steps + 1)
    ]


def _sample_commands(
    commands: list[tuple], offset_x: float = 0.0
) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    current = (0.0, 0.0)
    for command in commands:
        kind = command[0]
        if kind in ("M", "L"):
            x, y = command[1][0]
            current = (x, y)
            points.append((x + offset_x, y))
        elif kind == "C":
            (x1, y1), (x2, y2), (x3, y3) = command[1]
            p0x, p0y = current
            for i in range(1, 49):
                t = i / 48.0
                mt = 1.0 - t
                x = mt**3 * p0x + 3 * mt * mt * t * x1 + 3 * mt * t * t * x2 + t**3 * x3
                y = mt**3 * p0y + 3 * mt * mt * t * y1 + 3 * mt * t * t * y2 + t**3 * y3
                points.append((x + offset_x, y))
            current = (x3, y3)
        elif kind == "A":
            (rx, ry, rot, large, sweep), (x2, y2) = command[1]
            points.extend(
                (px + offset_x, py)
                for px, py in _sample_arc(
                    current[0], current[1], rx, ry, rot, large, sweep, x2, y2
                )
            )
            current = (x2, y2)
    return points


WM_STROKES = {
    letter: _sample_commands(WM_COMMANDS[letter], WM_OFFSETS[letter])
    for letter in WM_ORDER
}


def render_wordmark(
    height: int, color: tuple[int, int, int], supersample: int = 4
) -> Image.Image:
    """Rasterise the monoline wordmark at the requested pixel height (RGBA)."""
    scale = height / WM_HEIGHT
    width = round(WM_WIDTH * scale)
    factor = supersample
    big = Image.new("RGBA", (width * factor, height * factor), (0, 0, 0, 0))
    draw = ImageDraw.Draw(big)
    stroke_px = max(1, round(WM_STROKE * scale * factor))
    radius = stroke_px / 2.0
    fill = (*color, 255)
    for letter in WM_ORDER:
        coords = [
            ((x * scale) * factor, (y * scale) * factor) for x, y in WM_STROKES[letter]
        ]
        draw.line(coords, fill=fill, width=stroke_px, joint="curve")
        for px, py in coords:
            draw.ellipse(
                [px - radius, py - radius, px + radius, py + radius], fill=fill
            )
    return big.resize((width, height), Image.Resampling.LANCZOS)


def wordmark_svg() -> str:
    """SVG source for the wordmark: six stroked <path> elements, no text."""
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 456 132" role="img" aria-label="Vacufy">',
        "  <title>Vacufy</title>",
        "  <desc>Drawn monoline wordmark derived from a cleaning trajectory: the V is two passes joined by a U-turn at the floor; the u repeats the turn, the c is an open pass and the y returns to dock. Stroked paths only, no font.</desc>",
        f'  <g fill="none" stroke="#0B2420" stroke-width="{WM_STROKE:g}" stroke-linecap="round" stroke-linejoin="round">',
    ]
    for letter in WM_ORDER:
        offset = WM_OFFSETS[letter]
        parts: list[str] = []
        for command in WM_COMMANDS[letter]:
            kind = command[0]
            if kind in ("M", "L"):
                x, y = command[1][0]
                parts.append(f"{kind}{x + offset:g} {y:g}")
            elif kind == "C":
                (x1, y1), (x2, y2), (x3, y3) = command[1]
                parts.append(
                    f"C{x1 + offset:g} {y1:g} {x2 + offset:g} {y2:g} {x3 + offset:g} {y3:g}"
                )
            elif kind == "A":
                (rx, ry, rot, large, sweep), (x2, y2) = command[1]
                parts.append(
                    f"A{rx:g} {ry:g} {rot:g} {large} {sweep} {x2 + offset:g} {y2:g}"
                )
        lines.append(f'    <path d="{" ".join(parts)}"/>')
    lines += ["  </g>", "</svg>", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Header layout (1280 x 320): brand block left, schematic proof right
# ---------------------------------------------------------------------------


def _bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int = 16,
) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        points.append(
            (
                mt**3 * p0[0]
                + 3 * mt * mt * t * p1[0]
                + 3 * mt * t * t * p2[0]
                + t**3 * p3[0],
                mt**3 * p0[1]
                + 3 * mt * mt * t * p1[1]
                + 3 * mt * t * t * p2[1]
                + t**3 * p3[1],
            )
        )
    return points


def _arc_points(
    cx: float,
    cy: float,
    radius: float,
    start_deg: float,
    end_deg: float,
    steps: int = 36,
) -> list[tuple[float, float]]:
    return [
        (
            cx
            + radius
            * math.cos(math.radians(start_deg + (end_deg - start_deg) * i / steps)),
            cy
            + radius
            * math.sin(math.radians(start_deg + (end_deg - start_deg) * i / steps)),
        )
        for i in range(steps + 1)
    ]


def _schema_constants(dark: bool) -> dict[str, tuple[int, int, int]]:
    return {
        "bg": INK if dark else PAPER,
        "fg": PAPER if dark else INK,
        "subtitle": PAPER if dark else MUTED,
        "accent": MINT if dark else MINT_SAFE,
        "route": MINT if dark else MINT_SAFE,
        "dock": CORAL if dark else CORAL_SAFE,
    }


def render_header(dark: bool) -> Image.Image:
    """Render the RGB header (before palette quantisation)."""
    colors = _schema_constants(dark)
    ss = SUPERSAMPLE
    canvas = Image.new("RGB", (WIDTH * ss, HEIGHT * ss), colors["bg"])
    draw = ImageDraw.Draw(canvas)

    # Wordmark: 132 px tall at 1x.
    wordmark = render_wordmark(132 * ss, colors["fg"], supersample=2)
    canvas.paste(wordmark, (56 * ss, 48 * ss), wordmark)

    subtitle_font = load_font("sans", 32 * ss, 450)
    draw.text(
        (56 * ss, 216 * ss), SUBTITLE, font=subtitle_font, fill=colors["subtitle"]
    )

    caption_font = load_font("mono", 36 * ss, 500)
    draw.text((706 * ss, 260 * ss), CAPTION, font=caption_font, fill=colors["accent"])

    def stroke(points, width: float, color, round_caps: bool = True) -> None:
        coords = [(x * ss, y * ss) for x, y in points]
        draw.line(coords, fill=color, width=max(1, round(width * ss)), joint="curve")
        if round_caps:
            radius = width * ss / 2.0
            for px, py in coords:
                draw.ellipse(
                    [px - radius, py - radius, px + radius, py + radius], fill=color
                )

    def rounded(box, radius: float, width: float, color) -> None:
        draw.rounded_rectangle(
            [value * ss for value in box],
            radius=radius * ss,
            outline=color,
            width=max(1, round(width * ss)),
        )

    # Room shell (x0..x1, y0..y1) with a door opening on the right wall.
    x0, x1, y0, y1 = 706, 1224, 38, 246
    wall = 4.5
    fg = colors["fg"]
    stroke([(x0, y1), (x0, y0), (x1, y0)], wall, fg)
    stroke([(x1, y0), (x1, 52)], wall, fg)
    stroke([(x1, 96), (x1, y1)], wall, fg)
    stroke([(x1, y1), (x0, y1)], wall, fg)
    # Door leaf open 90 degrees + swing arc (hinge at 1224,96).
    stroke([(x1, 96), (x1 - 44, 96)], 3.0, fg, round_caps=False)
    draw.line(
        [(x * ss, y * ss) for x, y in _arc_points(x1, 96, 44, 180, 270, 30)],
        fill=fg,
        width=max(1, round(2.2 * ss)),
    )

    furniture = 3.0
    # Sofa along the top wall: backrest line and a cushion split.
    rounded((724, 46, 928, 82), 7, furniture, fg)
    stroke([(733, 57), (919, 57)], 2.2, fg, round_caps=False)
    stroke([(826, 57), (826, 82)], 2.2, fg, round_caps=False)
    # Sideboard along the bottom wall: two doors and handles.
    rounded((730, 212, 884, 240), 3, furniture, fg)
    stroke([(807, 215), (807, 237)], 2.2, fg, round_caps=False)
    stroke([(752, 226), (768, 226)], 2.6, fg, round_caps=False)
    stroke([(846, 226), (862, 226)], 2.6, fg, round_caps=False)
    # Low table near the bottom wall.
    rounded((956, 214, 1040, 238), 4, furniture, fg)
    stroke([(970, 226), (1026, 226)], 2.0, fg, round_caps=False)
    # Dock base on the wall with a cradle bay facing the room.
    draw.rounded_rectangle(
        [1210 * ss, 192 * ss, 1224 * ss, 220 * ss],
        radius=3.5 * ss,
        fill=fg,
    )
    draw.ellipse(
        [1200 * ss, 195 * ss, 1220 * ss, 217 * ss],
        fill=colors["bg"],
    )

    # Cleaning route: dock -> trunk up -> four serpentine passes -> trunk down -> dock.
    route_width = 5.5
    x_left, x_right = 736.0, 1152.0
    turn = 12.0
    trunk = 1208.0
    dock_y = 206.0
    route: list[tuple[float, float]] = [(trunk, dock_y), (trunk, 128.0)]
    route += _bezier(
        (trunk, 128.0), (trunk, 120.0), (1201.0, 116.0), (1192.0, 116.0), 14
    )
    route += [(x_left, 116.0)]
    route += _arc_points(x_left, 128.0, turn, 270, 90, 22)[1:]
    route += [(x_right, 140.0)]
    route += _arc_points(x_right, 152.0, turn, -90, 90, 22)[1:]
    route += [(x_left, 164.0)]
    route += _arc_points(x_left, 176.0, turn, 270, 90, 22)[1:]
    route += [(x_right, 188.0), (1192.0, 188.0)]
    route += _bezier(
        (1192.0, 188.0), (1200.0, 188.0), (trunk, 192.0), (trunk, 202.0), 14
    )
    route += [(trunk, dock_y)]
    stroke(route, route_width, colors["route"])

    def arrow(x: float, y: float, direction: int) -> None:
        sign = 1 if direction > 0 else -1
        triangle = [
            (x + 10 * sign, y),
            (x - 6 * sign, y - 7.5),
            (x - 6 * sign, y + 7.5),
        ]
        draw.polygon([(px * ss, py * ss) for px, py in triangle], fill=colors["route"])

    arrow(900, 116, -1)
    arrow(980, 140, 1)
    arrow(940, 164, -1)
    arrow(980, 188, 1)

    # Dock arrival point: the single coral point in the image.
    dot_x, dot_y, dot_r = trunk, dock_y, 8.0
    draw.ellipse(
        [
            (dot_x - dot_r) * ss,
            (dot_y - dot_r) * ss,
            (dot_x + dot_r) * ss,
            (dot_y + dot_r) * ss,
        ],
        fill=colors["dock"],
    )

    return canvas.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)


def quantize_pinned(
    image: Image.Image, pinned: list[tuple[int, int, int]], max_colors: int = MAX_COLORS
) -> Image.Image:
    """Median-cut without dither, pinning the theme's brand colours exactly."""
    reduced_count = max_colors - len(pinned)
    reduced = image.quantize(
        colors=reduced_count,
        method=Image.Quantize.MEDIANCUT,
        dither=Image.Dither.NONE,
    )
    reduced_palette = reduced.getpalette()[: reduced_count * 3]
    palette: list[tuple[int, int, int]] = []
    for color in pinned + [
        tuple(reduced_palette[i : i + 3]) for i in range(0, len(reduced_palette), 3)
    ]:
        if color not in palette:
            palette.append(color)
    if len(palette) > max_colors:
        palette = palette[:max_colors]

    cache: dict[tuple[int, int, int], int] = {}
    data = image.tobytes()
    mapped = bytearray(WIDTH * HEIGHT)
    for pixel in range(0, len(data), 3):
        color = (data[pixel], data[pixel + 1], data[pixel + 2])
        index = cache.get(color)
        if index is None:
            best_index = 0
            best_distance = 1 << 60
            for candidate, entry in enumerate(palette):
                distance = (
                    (color[0] - entry[0]) ** 2
                    + (color[1] - entry[1]) ** 2
                    + (color[2] - entry[2]) ** 2
                )
                if distance < best_distance:
                    best_distance = distance
                    best_index = candidate
                    if distance == 0:
                        break
            index = best_index
            cache[color] = index
        mapped[pixel // 3] = index

    result = Image.frombytes("P", (WIDTH, HEIGHT), bytes(mapped))
    flat: list[int] = []
    for color in palette:
        flat.extend(color)
    flat += [0] * (768 - len(flat))
    result.putpalette(flat)
    return result


def write_outputs(out_dir: pathlib.Path | None = None) -> list[pathlib.Path]:
    target = out_dir if out_dir is not None else ASSETS_BRAND_DIR
    target.mkdir(parents=True, exist_ok=True)
    written: list[pathlib.Path] = []
    for dark, name, theme in (
        (False, "header-light.png", "light"),
        (True, "header-dark.png", "dark"),
    ):
        rgb = render_header(dark)
        quantized = quantize_pinned(rgb, THEME_PINNED[theme])
        path = target / name
        quantized.save(path, format="PNG", optimize=True)
        written.append(path)
    svg_path = target / "wordmark.svg"
    svg_path.write_text(wordmark_svg(), encoding="utf-8")
    written.append(svg_path)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out-dir",
        type=pathlib.Path,
        help="write header-light.png, header-dark.png and wordmark.svg into this directory",
    )
    args = parser.parse_args()
    for path in write_outputs(args.out_dir):
        print("wrote", path)


if __name__ == "__main__":
    main()
