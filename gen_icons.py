#!/usr/bin/env python3
"""Regenerate the FTP Sync app icons.

Renders the icon programmatically via Pillow and writes PNGs at the
freedesktop hicolor sizes into ./icons/. Run this only when you want
to change the icon design — install.sh just copies the PNGs.

    pip install --user pillow   # (only needed for this script)
    python3 gen_icons.py
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

SIZES = [16, 22, 24, 32, 48, 64, 128, 256, 512]
OUT_DIR = Path(__file__).resolve().parent / "icons"

ACCENT = (37, 99, 235)        # #2563eb
WHITE = (255, 255, 255)


def _arrow_tip(cx: float, cy: float, r: float, angle_deg: float,
               head: float) -> list[tuple[float, float]]:
    """Triangle pointing tangent-clockwise at the arc endpoint."""
    a = math.radians(angle_deg)
    x = cx + r * math.cos(a)
    y = cy + r * math.sin(a)
    tx, ty = -math.sin(a), math.cos(a)         # clockwise tangent
    nx, ny = math.cos(a), math.sin(a)          # outward normal
    tip = (x + tx * head, y + ty * head)
    bw = head * 0.85                            # half-width of arrow base
    c1 = (x + nx * bw, y + ny * bw)
    c2 = (x - nx * bw, y - ny * bw)
    return [tip, c1, c2]


def render(size: int) -> Image.Image:
    """Render at 4× then Lanczos-downsample for crisp anti-aliasing."""
    scale = 4
    big = size * scale
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = big / 256.0

    # 1. Blue rounded square background
    radius = round(56 * s)
    d.rounded_rectangle((0, 0, big, big), radius=radius, fill=ACCENT)

    # 2. Circular two-arrow sync glyph in white
    cx, cy = big / 2.0, big / 2.0
    r = 66 * s
    sw = max(2, int(round(22 * s)))
    head = 30 * s

    bbox = (cx - r, cy - r, cx + r, cy + r)
    # PIL angle convention: 0 = 3 o'clock, increases clockwise (in image coords).
    # Top arc (200° → 340°) crosses the top of the image.
    d.arc(bbox, start=200, end=340, fill=WHITE, width=sw)
    # Bottom arc (20° → 160°) crosses the bottom.
    d.arc(bbox, start=20, end=160, fill=WHITE, width=sw)

    # Arrowheads at the trailing end of each arc (clockwise motion).
    d.polygon(_arrow_tip(cx, cy, r, 340, head), fill=WHITE)
    d.polygon(_arrow_tip(cx, cy, r, 160, head), fill=WHITE)

    return img.resize((size, size), Image.LANCZOS)


def main():
    OUT_DIR.mkdir(exist_ok=True)
    for sz in SIZES:
        out = OUT_DIR / f"ftpsync-{sz}.png"
        render(sz).save(out, "PNG", optimize=True)
        print(f"wrote {out}")


if __name__ == "__main__":
    main()
