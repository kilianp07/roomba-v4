#!/usr/bin/env python3
"""Generate the Vacufy "sweep" brand icon (pure stdlib, deterministic).

Writes:
  custom_components/vacufy/brand/icon.png    256x256 RGBA
  custom_components/vacufy/brand/icon@2x.png 512x512 RGBA
  assets/brand/icon.svg                      vector source (viewBox 0 0 256 256)

Geometry (256-unit canvas, no outer margin):
  paper tile #F4F0E6, rounded square rx 40, transparent corners
  sweep trajectory #0B2420, stroke 26, round caps/joins:
      three passes across the tile joined by two U-turns, drawn with a
      slight hand bow, returning into the dock
  dock dot #FF6B4A, circle r 26 centred on the trajectory endpoint

Flat fills only: no gradients, shadows, text or outer margin.
"""

from __future__ import annotations

import argparse
import itertools
import math
import pathlib
import struct
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
BRAND_DIR = ROOT / "custom_components" / "vacufy" / "brand"
ASSETS_BRAND_DIR = ROOT / "assets" / "brand"

SIZES = {"icon.png": 256, "icon@2x.png": 512}

PAPER = (0xF4, 0xF0, 0xE6)  # #F4F0E6
INK = (0x0B, 0x24, 0x20)  # #0B2420
CORAL = (0xFF, 0x6B, 0x4A)  # #FF6B4A

# Geometry in the 256-unit viewBox.
VIEWBOX = 256.0
TILE_RADIUS = 40.0
STROKE = 26.0
DOT_CENTER = (168.0, 185.0)
DOT_RADIUS = 26.0

# Sweep trajectory: three passes joined by two U-turns, ending in the dock.
# Cubic passes keep horizontal tangents so they flow into the circular turns.
PASSES = (
    # top pass: entry inset from the left turn, slight lift to the right
    ((84.0, 62.0), (116.0, 62.0), (148.0, 59.0), (180.0, 59.0)),
    # middle pass: longer return, slight lift to the left
    ((180.0, 131.0), (148.0, 131.0), (112.0, 128.0), (74.0, 128.0)),
    # bottom pass: final run curving up into the dock
    ((74.0, 194.0), (112.0, 194.0), (142.0, 187.0), (168.0, 185.0)),
)
# U-turns: (centre x, centre y, radius, start degrees, end degrees).
TURNS = (
    (180.0, 95.0, 36.0, -90.0, 90.0),  # right turn, top -> middle
    (74.0, 161.0, 33.0, 270.0, 90.0),  # left turn, middle -> bottom
)
CURVE_STEPS = 32
TURN_STEPS = 40

SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" role="img" aria-label="Vacufy">
  <title>Vacufy</title>
  <rect width="256" height="256" rx="40" fill="#F4F0E6"/>
  <path d="M84 62C116 62 148 59 180 59A36 36 0 0 1 180 131C148 131 112 128 74 128A33 33 0 0 0 74 194C112 194 142 187 168 185" fill="none" stroke="#0B2420" stroke-width="26" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="168" cy="185" r="26" fill="#FF6B4A"/>
</svg>
"""


def clamp(v: float) -> float:
    return 0.0 if v < 0.0 else min(v, 1.0)


def cubic_point(p0, p1, p2, p3, t: float) -> tuple[float, float]:
    mt = 1.0 - t
    x = (
        mt**3 * p0[0]
        + 3.0 * mt * mt * t * p1[0]
        + 3.0 * mt * t * t * p2[0]
        + t**3 * p3[0]
    )
    y = (
        mt**3 * p0[1]
        + 3.0 * mt * mt * t * p1[1]
        + 3.0 * mt * t * t * p2[1]
        + t**3 * p3[1]
    )
    return x, y


def trajectory_points() -> list[tuple[float, float]]:
    """Sample the continuous sweep trajectory top-left -> dock."""
    points: list[tuple[float, float]] = []

    def add(point: tuple[float, float]) -> None:
        if (
            not points
            or abs(points[-1][0] - point[0]) > 1e-9
            or abs(points[-1][1] - point[1]) > 1e-9
        ):
            points.append(point)

    for i in range(CURVE_STEPS + 1):
        add(cubic_point(*PASSES[0], i / CURVE_STEPS))
    for cx, cy, radius, a0, a1 in TURNS[:1]:
        for i in range(TURN_STEPS + 1):
            angle = math.radians(a0 + (a1 - a0) * i / TURN_STEPS)
            add((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    for i in range(CURVE_STEPS + 1):
        add(cubic_point(*PASSES[1], i / CURVE_STEPS))
    for cx, cy, radius, a0, a1 in TURNS[1:]:
        for i in range(TURN_STEPS + 1):
            angle = math.radians(a0 + (a1 - a0) * i / TURN_STEPS)
            add((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    for i in range(CURVE_STEPS + 1):
        add(cubic_point(*PASSES[2], i / CURVE_STEPS))
    return points


def rounded_rect_sdf(px: float, py: float, size: float, radius: float) -> float:
    """Signed distance (viewBox units) to a full-canvas rounded square."""
    half = size / 2.0 - radius
    qx = abs(px - size / 2.0) - half
    qy = abs(py - size / 2.0) - half
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - radius


def _segments(points: list[tuple[float, float]]):
    segments = []
    for (ax, ay), (bx, by) in itertools.pairwise(points):
        segments.append(
            (
                ax,
                ay,
                bx - ax,
                by - ay,
                min(ax, bx),
                min(ay, by),
                max(ax, bx),
                max(ay, by),
                (bx - ax) ** 2 + (by - ay) ** 2,
            )
        )
    return segments


def _build_grid(
    points: list[tuple[float, float]], cell: float = 16.0, pad: float = 15.0
):
    """Bucket trajectory segments into cells expanded by pad (viewBox units)."""
    segments = _segments(points)
    grid: dict[tuple[int, int], list[tuple]] = {}
    for seg in segments:
        _, _, _, _, minx, miny, maxx, maxy, _ = seg
        x0 = math.floor((minx - pad) / cell)
        x1 = math.floor((maxx + pad) / cell)
        y0 = math.floor((miny - pad) / cell)
        y1 = math.floor((maxy + pad) / cell)
        for gx in range(x0, x1 + 1):
            for gy in range(y0, y1 + 1):
                grid.setdefault((gx, gy), []).append(seg)
    return grid, cell


def _polyline_distance(px: float, py: float, segments) -> float:
    best = math.inf
    for ax, ay, dx, dy, _, _, _, _, length2 in segments:
        if length2 == 0.0:
            t = 0.0
        else:
            t = ((px - ax) * dx + (py - ay) * dy) / length2
            t = max(0.0, min(1.0, t))
        d = math.hypot(px - (ax + t * dx), py - (ay + t * dy))
        best = min(best, d)
    return best


def render(size: int) -> bytes:
    """Render RGBA rows (filter byte 0 per row) at the requested pixel size."""
    scale = size / VIEWBOX
    grid, cell = _build_grid(trajectory_points())
    half = STROKE / 2.0
    cx, cy = DOT_CENTER
    r = DOT_RADIUS

    rows = bytearray()
    for y in range(size):
        rows.append(0)  # PNG filter: None
        vy = (y + 0.5) / scale
        gy = math.floor(vy / cell)
        for x in range(size):
            vx = (x + 0.5) / scale

            tile_cov = clamp(
                0.5 - rounded_rect_sdf(vx, vy, VIEWBOX, TILE_RADIUS) * scale
            )
            if tile_cov <= 0.0:
                rows += b"\x00\x00\x00\x00"
                continue

            rgb = (float(PAPER[0]), float(PAPER[1]), float(PAPER[2]))

            segs = grid.get((math.floor(vx / cell), gy))
            if segs:
                d = _polyline_distance(vx, vy, segs)
                cov = clamp(0.5 - (d - half) * scale)
                if cov > 0.0:
                    rgb = tuple(c + (INK[i] - c) * cov for i, c in enumerate(rgb))

            dot_cov = clamp(0.5 - (math.hypot(vx - cx, vy - cy) - r) * scale)
            if dot_cov > 0.0:
                rgb = tuple(c + (CORAL[i] - c) * dot_cov for i, c in enumerate(rgb))

            rows += bytes(
                (
                    round(rgb[0]),
                    round(rgb[1]),
                    round(rgb[2]),
                    round(tile_cov * 255.0),
                )
            )
    return bytes(rows)


def png_bytes(size: int) -> bytes:
    raw = render(size)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def write_outputs(
    out_dir: pathlib.Path | None = None, svg_path: pathlib.Path | None = None
) -> list[pathlib.Path]:
    """Write icon PNGs and SVG. With out_dir, all files land flat in that dir."""
    written: list[pathlib.Path] = []
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, size in SIZES.items():
            path = out_dir / name
            path.write_bytes(png_bytes(size))
            written.append(path)
        svg_target = out_dir / "icon.svg"
    else:
        BRAND_DIR.mkdir(parents=True, exist_ok=True)
        for name, size in SIZES.items():
            path = BRAND_DIR / name
            path.write_bytes(png_bytes(size))
            written.append(path)
        ASSETS_BRAND_DIR.mkdir(parents=True, exist_ok=True)
        svg_target = ASSETS_BRAND_DIR / "icon.svg"

    if svg_path is not None:
        svg_target = svg_path
    svg_target.parent.mkdir(parents=True, exist_ok=True)
    svg_target.write_text(SVG, encoding="utf-8")
    written.append(svg_target)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out-dir",
        type=pathlib.Path,
        help="write icon.png, icon@2x.png and icon.svg into this directory",
    )
    args = parser.parse_args()
    for path in write_outputs(args.out_dir):
        print("wrote", path)


if __name__ == "__main__":
    main()
