#!/usr/bin/env python3
"""Generate the brand icons (pure stdlib, deterministic).

Writes custom_components/roomba_v4/brand/icon.png (256x256) and
icon@2x.png (512x512): a round robot disc on a rounded dark tile.
"""

from __future__ import annotations

import math
import pathlib
import struct
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
BRAND_DIR = ROOT / "custom_components" / "roomba_v4" / "brand"

BG = (31, 41, 55)  # slate 800
LIGHT = (229, 231, 235)  # gray 200
ACCENT = (37, 99, 235)  # blue 600


def clamp(v: float) -> float:
    return 0.0 if v < 0 else 1.0 if v > 1 else v


def over(dst, src, alpha):
    return tuple(round(d + (s - d) * alpha) for d, s in zip(dst, src))


def rounded_rect_cov(
    px: float, py: float, size: float, half: float, rad: float
) -> float:
    hx = abs(px - size / 2) - (half - rad)
    hy = abs(py - size / 2) - (half - rad)
    dist = math.hypot(max(hx, 0.0), max(hy, 0.0)) + min(max(hx, hy), 0.0) - rad
    return clamp(0.5 - dist)


def circle_cov(px: float, py: float, cx: float, cy: float, r: float) -> float:
    return clamp(r - math.hypot(px - cx, py - cy) + 0.5)


def render(size: int) -> bytes:
    rows = []
    cx = cy = size / 2
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            px, py = x + 0.5, y + 0.5
            r, g, b, a = 0.0, 0.0, 0.0, 0.0
            # rounded tile background
            c = rounded_rect_cov(px, py, size, size * 0.48, size * 0.22)
            if c > 0:
                r, g, b, a = (*BG, 255)
            # robot disc: light ring, dark body, accent core, top sensor dot
            for ox, oy, rad, col in (
                (0.0, 0.02, 0.31, LIGHT),
                (0.0, 0.02, 0.245, BG),
                (0.0, 0.02, 0.165, ACCENT),
                (0.0, -0.285, 0.05, LIGHT),
            ):
                c2 = circle_cov(px, py, cx + ox * size, cy + oy * size, rad * size)
                if c2 > 0:
                    base = (r, g, b)
                    nr, ng, nb = over(base, col, c2)
                    r, g, b = nr, ng, nb
                    a = max(
                        a,
                        255 * c2
                        if col == LIGHT and ox == 0.0 and oy == -0.285
                        else 255,
                    )
            row += bytes((int(r), int(g), int(b), int(a)))
        rows.append(bytes(row))
    return b"".join(rows)


def write_png(path: pathlib.Path, size: int) -> None:
    raw = render(size)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
    png += chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    path.write_bytes(png)


def main() -> None:
    BRAND_DIR.mkdir(parents=True, exist_ok=True)
    write_png(BRAND_DIR / "icon.png", 256)
    write_png(BRAND_DIR / "icon@2x.png", 512)
    print("wrote", BRAND_DIR / "icon.png", "and", BRAND_DIR / "icon@2x.png")


if __name__ == "__main__":
    main()
