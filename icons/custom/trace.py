"""Trace black-on-white line art (PNG/JPG) into a tile icon SVG.

The dark ink becomes the raised artwork. It's smoothed, specks are dropped, and
lines thinner than what prints at tile size are removed. The result uses the AWS
icon format (80x80, coloured square + white filled art), so hex_tiles.py and the
web app treat it like any service icon.

    uv run --with opencv-python-headless python icons/custom/trace.py in.png out.svg \
        [--color "#8C4FFF"] [--threshold 128] [--title "Name"] [--crop x0,y0,x1,y1]
"""
import argparse
from pathlib import Path

import cv2
import numpy as np
from shapely import set_precision
from shapely.affinity import scale, translate
from shapely.geometry import Polygon
from shapely.ops import unary_union

ap = argparse.ArgumentParser()
ap.add_argument("src", type=Path)
ap.add_argument("out", type=Path)
ap.add_argument("--color", default="#8C4FFF", help="background square colour")
ap.add_argument("--title", default="")
ap.add_argument("--threshold", type=int, default=128, help="0-255: darker than this is ink")
ap.add_argument("--crop", default="", help="x0,y0,x1,y1 in source pixels")
ap.add_argument("--min-line", type=float, default=0.8,
                help="thinnest line kept (after --bold), in 80-unit icon space (~0.7 units per mm "
                     "on a 58 mm logo)")
ap.add_argument("--bold", type=float, default=0.0,
                help="thicken the line art by this much per side first, icon units")
ap.add_argument("--smooth", type=float, default=0.5, help="corner rounding, icon units")
ap.add_argument("--margin", type=float, default=6, help="space around the art, icon units")
ap.add_argument("--accent-hue", default="", help="lo,hi OpenCV hue (0-180) traced as the accent "
                "colour, e.g. 120,165 for purple; empty = no accent")
ap.add_argument("--accent-color", default="#8C4FFF", help="accent colour in the icon")
ap.add_argument("--accent-mirror", type=float, default=None,
                help="x (source pixels) of the face's centre line: make the accent symmetric "
                     "by combining it with its mirror image")
a = ap.parse_args()

colour = cv2.imread(str(a.src))
if a.crop:
    x0, y0, x1, y1 = map(int, a.crop.split(","))
    colour = colour[y0:y1, x0:x1]
colour = cv2.GaussianBlur(colour, (3, 3), 0)
img = cv2.cvtColor(colour, cv2.COLOR_BGR2GRAY)
ink = (img < a.threshold).astype(np.uint8) * 255
acc_mask = None
if a.accent_hue:
    lo, hi = map(int, a.accent_hue.split(","))
    h, s_, v = cv2.split(cv2.cvtColor(colour, cv2.COLOR_BGR2HSV))
    acc_mask = ((h >= lo) & (h <= hi) & (s_ > 70) & (v > 50)).astype(np.uint8) * 255
    acc_mask = cv2.morphologyEx(acc_mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    if a.accent_mirror is not None:
        axis = a.accent_mirror - (int(a.crop.split(",")[0]) if a.crop else 0)
        xs = np.arange(acc_mask.shape[1])
        mx = np.round(2 * axis - xs).astype(int)
        ok = (mx >= 0) & (mx < acc_mask.shape[1])
        mirrored = np.zeros_like(acc_mask)
        mirrored[:, xs[ok]] = acc_mask[:, mx[ok]]
        acc_mask = cv2.bitwise_or(acc_mask, mirrored)
    ink = cv2.bitwise_or(ink, acc_mask)   # the accent is part of the artwork too


def trace(mask):
    """Binary mask -> shapely geometry (pixel space), holes included."""
    contours, hier = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    polys = []
    if hier is None:
        return Polygon()
    hier = hier[0]
    for i, c in enumerate(contours):
        if hier[i][3] != -1 or len(c) < 3:
            continue  # holes are handled with their parent
        shell = c[:, 0, :].astype(float)
        holes = []
        j = hier[i][2]
        while j != -1:
            if len(contours[j]) >= 3:
                holes.append(contours[j][:, 0, :].astype(float))
            j = hier[j][0]
        p = Polygon(shell, holes).buffer(0)
        if not p.is_empty:
            polys.append(p)
    return unary_union(polys)


art = trace(ink)
acc = trace(acc_mask) if acc_mask is not None else None

# Into icon space: fit the art's bounding square inside 80 - 2*margin, y stays down (SVG).
minx, miny, maxx, maxy = art.bounds
side = max(maxx - minx, maxy - miny)
k = (80 - 2 * a.margin) / side
cx, cy = (minx + maxx) / 2 * k, (miny + maxy) / 2 * k


def clean(g, bold=0.0):
    g = translate(scale(g, k, k, origin=(0, 0)), 40 - cx, 40 - cy)
    if bold:
        g = g.buffer(bold, join_style="round")
    # Drop lines thinner than min-line (morphological opening), round corners, remove specks.
    r = a.min_line / 2
    g = g.buffer(-r, join_style="round").buffer(r, join_style="round")
    if a.smooth:
        g = g.buffer(a.smooth).buffer(-2 * a.smooth).buffer(a.smooth)
    keep = [p for p in (g.geoms if hasattr(g, "geoms") else [g]) if p.area > 1.5]
    g = set_precision(unary_union(keep).simplify(0.08), 0.01)
    return [p for p in (g.geoms if hasattr(g, "geoms") else [g]) if not p.is_empty]


parts = clean(art, a.bold)
acc_parts = clean(acc) if acc is not None and not acc.is_empty else []
if acc_parts:  # keep the accent inside the (cleaned) artwork
    acc_parts = [p for p in
                                (lambda g: g.geoms if hasattr(g, "geoms") else [g])(
                                    unary_union(acc_parts).intersection(unary_union(parts)))
                                if p.area > 1.5]


def ring_d(coords):
    pts = list(coords)[:-1]
    return "M" + " L".join(f"{x:.2f},{y:.2f}" for x, y in pts) + " Z"


def path_d(ps):
    return " ".join(ring_d(rg.coords) for p in ps if p.geom_type == "Polygon"
                    for rg in [p.exterior, *p.interiors])


d = path_d(parts)
accent_path = (f'\n        <path class="accent" d="{path_d(acc_parts)}" fill="{a.accent_color}"></path>'
               if acc_parts else "")
a.out.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<svg width="80px" height="80px" viewBox="0 0 80 80" version="1.1" xmlns="http://www.w3.org/2000/svg">
    <title>{a.title}</title>
    <g stroke="none" stroke-width="1" fill="none" fill-rule="evenodd">
        <g fill="{a.color}"><rect x="0" y="0" width="80" height="80"></rect></g>
        <path d="{d}" fill="#FFFFFF"></path>{accent_path}
    </g>
</svg>
""")
print(f"{a.out}: {len(parts)} part(s), accent: {len(acc_parts)} part(s)")
