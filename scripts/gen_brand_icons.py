#!/usr/bin/env python3
"""Generate the Vacufy "Flux" brand icon (pure stdlib, deterministic).

Writes:
  custom_components/vacufy/brand/icon.png    256x256 RGBA
  custom_components/vacufy/brand/icon@2x.png 512x512 RGBA
  assets/brand/icon.svg                      vector source (viewBox 0 0 256 256)

Geometry (256-unit canvas, no outer margin):
  rounded tile #0B2420 rx 62, transparent corners
  outer chevron #F4F0E6 M61 86 L128 180 L195 86, stroke 24, round caps/joins
  inner chevron #28D6A6 M81 70 L128 140 L175 70, stroke 11, round caps/joins
  coral dot #FF6B4A cx 194 cy 52 r 11
Flat fills only: no gradients, shadows, text or outer margin.
"""

from __future__ import annotations

import argparse
import math
import pathlib
import struct
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
BRAND_DIR = ROOT / "custom_components" / "vacufy" / "brand"
ASSETS_BRAND_DIR = ROOT / "assets" / "brand"

SIZES = {"icon.png": 256, "icon@2x.png": 512}

INK = (0x0B, 0x24, 0x20)  # #0B2420
CREAM = (0xF4, 0xF0, 0xE6)  # #F4F0E6
MINT = (0x28, 0xD6, 0xA6)  # #28D6A6
CORAL = (0xFF, 0x6B, 0x4A)  # #FF6B4A

# Geometry in the 256-unit viewBox.
VIEWBOX = 256.0
TILE_RADIUS = 62.0
OUTER_PATH = ((61.0, 86.0), (128.0, 180.0), (195.0, 86.0))
OUTER_STROKE = 24.0
INNER_PATH = ((81.0, 70.0), (128.0, 140.0), (175.0, 70.0))
INNER_STROKE = 11.0
DOT_CENTER = (194.0, 52.0)
DOT_RADIUS = 11.0

SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" role="img" aria-label="Vacufy">
  <title>Vacufy</title>
  <rect width="256" height="256" rx="62" fill="#0B2420"/>
  <path d="M61 86 L128 180 L195 86" fill="none" stroke="#F4F0E6" stroke-width="24" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M81 70 L128 140 L175 70" fill="none" stroke="#28D6A6" stroke-width="11" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="194" cy="52" r="11" fill="#FF6B4A"/>
</svg>
"""


def clamp(v: float) -> float:
    return 0.0 if v < 0.0 else min(v, 1.0)


def blend(dst: tuple[float, float, float], src, alpha: float) -> tuple[float, ...]:
    return tuple(d + (s - d) * alpha for d, s in zip(dst, src))


def rounded_rect_sdf(px: float, py: float, size: float, radius: float) -> float:
    """Signed distance (viewBox units) to a full-canvas rounded square."""
    half = size / 2.0 - radius
    qx = abs(px - size / 2.0) - half
    qy = abs(py - size / 2.0) - half
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - radius


def segment_distance(px: float, py: float, a, b) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    t = 0.0 if denom == 0.0 else clamp(((px - ax) * dx + (py - ay) * dy) / denom)
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def polyline_sdf(px: float, py: float, points, stroke: float) -> float:
    """Signed distance to a round-capped, round-joined stroke."""
    d = min(
        segment_distance(px, py, points[i], points[i + 1])
        for i in range(len(points) - 1)
    )
    return d - stroke / 2.0


def render(size: int) -> bytes:
    """Render RGBA rows (filter byte 0 per row) at the requested pixel size."""
    scale = size / VIEWBOX
    rows = bytearray()
    for y in range(size):
        rows.append(0)  # PNG filter: None
        for x in range(size):
            vx = (x + 0.5) / scale
            vy = (y + 0.5) / scale

            # Tile coverage (antialiased ~1 output pixel).
            tile_cov = clamp(
                0.5 - rounded_rect_sdf(vx, vy, VIEWBOX, TILE_RADIUS) * scale
            )
            if tile_cov <= 0.0:
                rows += b"\x00\x00\x00\x00"
                continue

            rgb = (float(INK[0]), float(INK[1]), float(INK[2]))
            shapes = (
                (polyline_sdf(vx, vy, OUTER_PATH, OUTER_STROKE), CREAM),
                (polyline_sdf(vx, vy, INNER_PATH, INNER_STROKE), MINT),
                (
                    math.hypot(vx - DOT_CENTER[0], vy - DOT_CENTER[1]) - DOT_RADIUS,
                    CORAL,
                ),
            )
            for sdf, color in shapes:
                cov = clamp(0.5 - sdf * scale)
                if cov > 0.0:
                    rgb = blend(rgb, color, cov)

            alpha = round(tile_cov * 255.0)
            rows += bytes(
                (
                    round(rgb[0]),
                    round(rgb[1]),
                    round(rgb[2]),
                    alpha,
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
