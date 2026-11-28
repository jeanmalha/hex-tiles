"""Interlocking hexagonal wall tiles showing an AWS icon glyph.

Default --style skeleton: open-work tile (watch-skeleton look). Only a frame
band, the glyph strokes and a few bridges remain; everything else is cut
through. --style raised: solid tile with the glyph in relief (below).

Each tile is a flat-top hexagon with dovetail joints: tabs on edges 0/2/4,
matching slots on edges 1/3/5. Identical tiles in the same orientation lock
together on any side. Press neighbours together from above to assemble.

The glyph (the white artwork in an AWS Architecture icon; the coloured
background square is ignored) is raised above the base, so you can print
it in a second colour with an AMS / MMU or a manual filament change at the
layer height printed at the end.

Usage:
    uv run hex_tiles.py icons/*.svg            # one tile per SVG
    uv run hex_tiles.py icons/x.svg --flat 120 --logo 70
"""
from __future__ import annotations

import argparse
import io
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import shapely
import trimesh
from shapely import affinity
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import nearest_points, unary_union
from svgelements import SVG, Close, Line, Move, Path as SvgPath, Rect


# ---------------------------------------------------------------- geometry
def hexagon(flat: float) -> Polygon:
    """Flat-top hexagon centred on the origin; edge i faces 30 + 60*i deg."""
    r = flat / math.sqrt(3)  # circumradius
    return Polygon([(r * math.cos(math.radians(60 * k)), r * math.sin(math.radians(60 * k)))
                    for k in range(6)])


def dovetail(neck: float, head: float, depth: float, fillet: float) -> Polygon:
    """Tab in edge-local coords: x along the edge, +y pointing outward."""
    overlap = 0.5  # bury the root inside the tile so the union is clean
    p = Polygon([(-neck / 2, -overlap), (neck / 2, -overlap),
                 (neck / 2, 0), (head / 2, depth), (-head / 2, depth), (-neck / 2, 0)])
    return p.buffer(-fillet, join_style="round").buffer(fillet, join_style="round") if fillet else p


def place_on_edge(shape: Polygon, flat: float, i: int) -> Polygon:
    ang = 30 + 60 * i
    s = affinity.rotate(shape, ang - 90, origin=(0, 0))  # local +y -> edge normal
    a = math.radians(ang)
    return affinity.translate(s, flat / 2 * math.cos(a), flat / 2 * math.sin(a))


def tile_outline(flat: float, neck: float, head: float, depth: float,
                 clearance: float, fillet: float) -> Polygon:
    tab = dovetail(neck, head, depth, fillet)
    # Slot = the neighbour's tab mirrored into this tile, grown by the clearance.
    slot = affinity.scale(tab, yfact=-1, origin=(0, 0)).buffer(clearance, join_style="mitre")
    slot = affinity.translate(slot, 0, 0.01)  # make sure it breaks the edge
    shape = hexagon(flat)
    shape = unary_union([shape] + [place_on_edge(tab, flat, i) for i in (0, 2, 4)])
    shape = shape.difference(unary_union([place_on_edge(slot, flat, i) for i in (1, 3, 5)]))
    return shape


# Multi-cell tiles: several grid cells fused into one piece, for big artwork. Cell
# centres sit on the same grid as single tiles (neighbour i is `flat` away at 30 + 60*i
# deg), and every outer edge keeps the tab or slot its cell would have, so a
# multi-cell tile locks into the wall exactly like that many single tiles.
CLUSTERS = {
    1: [()],                          # a single tile
    2: [(), (0,)],                    # domino
    3: [(), (0,), (1,)],              # triangle: three mutually touching cells
    7: [(), *[(i,) for i in range(6)]],  # flower: centre + ring
}


def cluster_cells(flat: float, cells: int) -> list[tuple[float, float]]:
    """Cell centres (steps along neighbour directions), recentred on their centroid."""
    pts = []
    for steps in CLUSTERS[cells]:
        x = sum(flat * math.cos(math.radians(30 + 60 * i)) for i in steps)
        y = sum(flat * math.sin(math.radians(30 + 60 * i)) for i in steps)
        pts.append((x, y))
    cx, cy = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
    return [(x - cx, y - cy) for x, y in pts]


def cluster_shape(flat: float, cells: int) -> Polygon:
    """The fused plain hexagons (no joints)."""
    if cells == 1:
        return hexagon(flat)
    hexes = [affinity.translate(hexagon(flat), x, y) for x, y in cluster_cells(flat, cells)]
    # Snap to a micron grid so shared edges fuse exactly (no slivers, no growth).
    return shapely.set_precision(unary_union([shapely.set_precision(h, 1e-6) for h in hexes]), 1e-6)


def cluster_outline(flat: float, cells: int, neck: float, head: float, depth: float,
                    clearance: float, fillet: float) -> Polygon:
    """Outline of a multi-cell tile: tabs on outer edges 0/2/4, slots on 1/3/5."""
    if cells == 1:
        return tile_outline(flat, neck, head, depth, clearance, fillet)
    centres = cluster_cells(flat, cells)
    tab = dovetail(neck, head, depth, fillet)
    slot = affinity.scale(tab, yfact=-1, origin=(0, 0)).buffer(clearance, join_style="mitre")
    slot = affinity.translate(slot, 0, 0.01)
    tabs, slots = [], []
    for x, y in centres:
        for i in range(6):
            a = math.radians(30 + 60 * i)
            nx, ny = x + flat * math.cos(a), y + flat * math.sin(a)
            if any(math.hypot(nx - cx, ny - cy) < 1e-6 for cx, cy in centres):
                continue  # shared with another cell of this tile: no joint
            piece = place_on_edge(tab if i % 2 == 0 else slot, flat, i)
            (tabs if i % 2 == 0 else slots).append(affinity.translate(piece, x, y))
    return unary_union([cluster_shape(flat, cells), *tabs]).difference(unary_union(slots))


# ---------------------------------------------------------------- svg glyph
def _subpath_points(sub, samples: int = 24) -> list[tuple[float, float]]:
    pts = []
    for seg in sub:
        if isinstance(seg, Move):
            pts.append((seg.end.x, seg.end.y))
        elif isinstance(seg, (Line, Close)):
            if seg.end is not None:
                pts.append((seg.end.x, seg.end.y))
        else:
            for t in np.linspace(0, 1, samples)[1:]:
                p = seg.point(t)
                pts.append((p.x, p.y))
    return pts


def load_glyph(svg_file: Path, accent_only: bool = False) -> MultiPolygon:
    """White artwork of an AWS icon as shapely geometry (y up, SVG units).

    With accent_only, just the paths marked class="accent" (a third colour,
    e.g. a portrait's hair); returns None when the icon has none."""
    rings = []
    for el in SVG.parse(str(svg_file)).elements():
        if isinstance(el, Rect) or not isinstance(el, SvgPath):
            continue  # skip the coloured background square
        # Accent paths duplicate part of the main artwork in a third colour: read
        # them only when asked, so the even-odd rule below can't cancel them out.
        if accent_only != ("accent" in str(el.values.get("class") or "").split()):
            continue
        fill = el.fill
        if fill is None or fill.value is None or fill.alpha == 0:
            continue
        for sub in el.as_subpaths():
            pts = _subpath_points(SvgPath(sub))
            if len(pts) >= 3:
                ring = Polygon(pts).buffer(0)
                if not ring.is_empty:
                    rings.append(ring)
    if not rings:
        if accent_only:
            return None
        raise ValueError(f"{svg_file}: no filled artwork found")
    geom = rings[0]
    for r in rings[1:]:  # even-odd: holes are subpaths inside others
        geom = geom.symmetric_difference(r)
    geom = affinity.scale(geom, 1, -1, origin=(0, 0))  # SVG y is down
    return geom


def fit(geom, size: float, *others):
    """Scale + centre geom to `size`; any `others` get the same transform."""
    minx, miny, maxx, maxy = geom.bounds
    s = size / max(maxx - minx, maxy - miny)
    cx, cy = (minx + maxx) / 2 * s, (miny + maxy) / 2 * s

    def tf(g):
        return None if g is None else affinity.translate(affinity.scale(g, s, s, origin=(0, 0)), -cx, -cy)

    return tf(geom) if not others else (tf(geom), *map(tf, others))


# ---------------------------------------------------------------- skeleton
def _parts(geom):
    return [g for g in (geom.geoms if hasattr(geom, "geoms") else [geom]) if not g.is_empty]


def _bar(p, q, width):
    return LineString([p, q]).buffer(width / 2, cap_style="flat")


def skeleton(outline, glyph, flat: float, rim: float, bridge: float, spokes: int,
             into_frame: bool = False, shape=None):
    """Open-work tile: a frame band following the outline, the glyph strokes,
    and bridges holding every stroke to the frame (watch-skeleton look)."""
    # Opening follows the slots (frame wraps around them) but stays solid in the tabs.
    hexa = hexagon(flat) if shape is None else shape   # the plain tile shape, without joints
    hole = outline.buffer(-rim, join_style="round").intersection(hexa.buffer(-rim))
    hole = max(_parts(hole), key=lambda g: g.area)
    frame = outline.difference(hole)
    # Keep the glyph inside the opening; small overlap so it fuses with bridges.
    inner = hole.buffer(-bridge)
    clipped = glyph.intersection(inner)
    if into_frame:
        # Strokes the artwork itself runs past the opening (e.g. a portrait's
        # shoulders) carry on into the frame as raised lines, instead of stopping
        # a bridge-width short of it. Nothing else changes.
        band = glyph.intersection(hole.buffer(rim / 2)).difference(inner)
        runs = [g for g in _parts(band)
                if g.intersects(clipped.buffer(0.05)) and g.intersects(frame)]
        clipped = unary_union([clipped, *runs])
    glyph = clipped
    pieces = [frame] + _parts(glyph)

    bars = []
    # 1) Radial spokes from the hex corners toward the centre, stopped at the first stroke.
    for k in range(spokes):
        ang = math.radians(360 * k / spokes)
        far = (1000 * math.cos(ang), 1000 * math.sin(ang))
        ray = LineString([(0, 0), far])
        hit_frame = ray.intersection(hole.exterior)
        if hit_frame.is_empty:
            continue
        start = min(_parts(hit_frame), key=lambda g: g.distance(Point(0, 0))).coords[0]
        seg = LineString([start, (0, 0)])
        hit = seg.intersection(glyph.boundary)
        if hit.is_empty:
            continue
        end = min((Point(c) for g in _parts(hit) for c in g.coords),
                  key=lambda p: p.distance(Point(start)))
        # Skip spokes that would reach deep into a pocket of the artwork.
        if end.distance(Point(start)) > Point(start).distance(glyph.convex_hull) + 3:
            continue
        # Extend slightly into both bodies so the union fuses.
        d = (end.x - start[0], end.y - start[1])
        n = math.hypot(*d) or 1
        u = (d[0] / n, d[1] / n)
        bars.append(_bar((start[0] - u[0] * rim / 2, start[1] - u[1] * rim / 2),
                         (end.x + u[0] * 0.6, end.y + u[1] * 0.6), bridge))

    # 2) Anything still floating gets a shortest bridge to the connected body.
    body = unary_union([frame] + bars)
    loose = [g for g in pieces[1:]]
    while True:
        body = unary_union([body] + [g for g in loose if g.intersects(body)])
        loose = [g for g in loose if not g.intersects(body)]
        if not loose:
            break
        g = min(loose, key=lambda g: g.distance(body))
        a_pt, b_pt = nearest_points(g, body)
        d = (b_pt.x - a_pt.x, b_pt.y - a_pt.y)
        n = math.hypot(*d) or 1
        u = (d[0] / n, d[1] / n)
        body = unary_union([body, g, _bar((a_pt.x - u[0] * 0.6, a_pt.y - u[1] * 0.6),
                                          (b_pt.x + u[0] * 0.6, b_pt.y + u[1] * 0.6), bridge)])
        loose.remove(g)
    # The raised part: a plain hexagon rim band + glyph strokes, plus the root
    # of each tab out to one rim width past the edge. Once assembled, that tab
    # root fills the gap the slot leaves in the neighbour's band, so both rims
    # read as one continuous line. The rest of the tab, the band wrapping each
    # slot, and the bridges stay at base height.
    band = hexa.difference(hexa.buffer(-rim, join_style="mitre"))
    tab_roots = hexa.buffer(rim, join_style="mitre").difference(hexa)
    raised = unary_union([band, tab_roots, glyph]).intersection(body)
    return body, raised


# ---------------------------------------------------------------- meshes
def extrude(geom, height: float, z0: float = 0.0) -> trimesh.Trimesh:
    # Snap to a 1 micron grid: removes near-duplicate vertices from the SVG
    # sampling that otherwise make the triangulated caps miss the side walls.
    geom = shapely.set_precision(geom, 0.001)
    polys = list(geom.geoms) if hasattr(geom, "geoms") else [geom]
    meshes = [trimesh.creation.extrude_polygon(p, height) for p in polys if p.area > 1e-3]
    m = trimesh.util.concatenate(meshes)
    m.apply_translation((0, 0, z0))
    return m


def preview(outline, glyph, flat: float, out: Path, title: str):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path as MPath

    def patch(geom, **kw):
        polys = list(geom.geoms) if hasattr(geom, "geoms") else [geom]
        verts, codes = [], []
        for p in polys:
            for ring in [p.exterior, *p.interiors]:
                c = list(ring.coords)
                verts += c
                codes += [MPath.MOVETO] + [MPath.LINETO] * (len(c) - 2) + [MPath.CLOSEPOLY]
        return PathPatch(MPath(verts, codes), **kw)

    # Three tiles meeting at a vertex, to show the joints engage.
    offsets = [(0, 0)] + [(flat * math.cos(math.radians(a)), flat * math.sin(math.radians(a)))
                          for a in (30, 90)]
    fig, ax = plt.subplots(figsize=(7, 7), dpi=130)
    for dx, dy in offsets:
        ax.add_patch(patch(affinity.translate(outline, dx, dy), fc="#2b2f36", ec="#9aa3ad", lw=0.6))
        if glyph is not None:
            ax.add_patch(patch(affinity.translate(glyph, dx, dy), fc="#01A88D", ec="none"))
    ax.set_aspect("equal")
    ax.autoscale_view()
    ax.margins(0.05)
    ax.set_title(title, fontsize=10)
    ax.axis("off")
    fig.savefig(out, bbox_inches="tight", facecolor="white")
    plt.close(fig)


# ---------------------------------------------------------------- library API
@dataclass(frozen=True)
class TileOptions:
    style: str = "skeleton"     # "skeleton" (open-work) or "raised" (solid + relief)
    flat: float = 100.0         # hex size flat-to-flat, mm
    base: float = 4.0           # base / bridge thickness, mm (filament change here)
    relief: float = 2.0         # rim + logo height above base, mm
    logo: float = 58.0          # glyph's largest dimension, mm
    neck: float = 9.0           # dovetail width at the edge, mm
    head: float = 14.0          # dovetail width at the tip, mm
    depth: float = 7.0          # dovetail length, mm
    clearance: float = 0.15     # slot gap per side, mm
    min_line: float | None = None  # glyph stroke thickening per side, mm
    rim: float = 4.0            # skeleton frame band width, mm
    bridge: float = 2.4         # skeleton bridge width, mm
    spokes: int = 6             # skeleton radial bridges
    into_frame: bool = False    # skeleton: strokes that run past the opening join the frame
    accent: float = 1.0         # extra height of class="accent" artwork (third colour), mm
    cells: int = 1              # grid cells fused into one tile: 1, 2 (domino), 3 (triangle), 7 (flower)
    logo_dx: float = 0.0        # move the artwork from the tile's centre, mm
    logo_dy: float = 0.0

    def resolved_min_line(self) -> float:
        if self.min_line is not None:
            return self.min_line
        return 0.35 if self.style == "skeleton" else 0.0


@dataclass
class Tile:
    base: trimesh.Trimesh       # first colour: 0 .. opts.base
    top: trimesh.Trimesh        # second colour: opts.base .. opts.base + opts.relief
    base_2d: object             # shapely footprints, for previews
    top_2d: object
    pieces: int                 # connected pieces in the base (1 = prints as one part)
    opts: TileOptions
    accent: trimesh.Trimesh | None = None   # third colour: base .. base + relief + accent
    accent_2d: object = None

    def meshes(self) -> list:
        return [m for m in (self.base, self.top, self.accent) if m is not None]

    def stl(self) -> bytes:
        return mesh_bytes(trimesh.util.concatenate(self.meshes()), "stl")

    def threemf(self) -> bytes:
        scene = trimesh.Scene()
        scene.add_geometry(self.base, node_name="base", geom_name="base")
        scene.add_geometry(self.top, node_name="rim_and_logo", geom_name="rim_and_logo")
        if self.accent is not None:
            scene.add_geometry(self.accent, node_name="accent", geom_name="accent")
        return scene.export(file_type="3mf")

    def filament_changes(self) -> list[float]:
        """Heights (mm) where a single-nozzle print swaps colour."""
        o = self.opts
        return [o.base] + ([o.base + o.relief] if self.accent is not None else [])


def mesh_bytes(mesh: trimesh.Trimesh, file_type: str = "stl") -> bytes:
    buf = io.BytesIO()
    mesh.export(buf, file_type=file_type)
    return buf.getvalue()


def build_tile(svg: Path, opts: TileOptions = TileOptions()) -> Tile:
    outline = cluster_outline(opts.flat, opts.cells, opts.neck, opts.head, opts.depth, opts.clearance, fillet=0.6)
    glyph, accent = fit(load_glyph(svg), opts.logo, load_glyph(svg, accent_only=True))
    if opts.logo_dx or opts.logo_dy:
        glyph = affinity.translate(glyph, opts.logo_dx, opts.logo_dy)
        accent = None if accent is None else affinity.translate(accent, opts.logo_dx, opts.logo_dy)
    if opts.resolved_min_line():
        glyph = glyph.buffer(opts.resolved_min_line(), join_style="round")
        if accent is not None:
            accent = accent.buffer(opts.resolved_min_line(), join_style="round")
    if opts.style == "skeleton":
        base2d, top2d = skeleton(outline, glyph, opts.flat, opts.rim, opts.bridge, opts.spokes, opts.into_frame,
                                 shape=None if opts.cells == 1 else cluster_shape(opts.flat, opts.cells))
    elif opts.style == "raised":
        # Solid plate; the logo stands on it with the same raised rim (and tab
        # roots) as skeleton tiles, so the wall's hex lines run through this tile too.
        hexa = cluster_shape(opts.flat, opts.cells)
        band = hexa.difference(hexa.buffer(-opts.rim, join_style="mitre"))
        tab_roots = hexa.buffer(opts.rim, join_style="mitre").difference(hexa)
        art = glyph.intersection(hexa.buffer(-opts.rim - 1.5, join_style="mitre"))
        base2d, top2d = outline, unary_union([band, tab_roots, art]).intersection(outline)
    else:
        raise ValueError(f"unknown style {opts.style!r}")
    acc2d = acc = None
    if accent is not None:
        # Third colour stands `accent` mm taller. For multi-material it's its own
        # body from the base up; for one nozzle, change filament at base + relief.
        acc2d = accent.intersection(top2d)
        if not acc2d.is_empty:
            top2d = top2d.difference(acc2d)
            acc = extrude(acc2d, opts.relief + opts.accent, z0=opts.base)
    return Tile(base=extrude(base2d, opts.base), top=extrude(top2d, opts.relief, z0=opts.base),
                base_2d=base2d, top_2d=top2d, pieces=len(_parts(base2d)), opts=opts,
                accent=acc, accent_2d=acc2d)


def service_name(svg: Path) -> str:
    return svg.stem.removeprefix("Arch_").rsplit("_", 1)[0]


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("svgs", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, default=Path("out"))
    d = TileOptions()
    ap.add_argument("--style", choices=["skeleton", "raised"], default=d.style,
                    help="skeleton: open-work, everything but frame+strokes cut through; "
                         "raised: solid tile with glyph in relief")
    ap.add_argument("--flat", type=float, default=d.flat, help="hex size flat-to-flat, mm")
    ap.add_argument("--base", type=float, default=d.base, help="base thickness, mm")
    ap.add_argument("--relief", type=float, default=d.relief, help="rim/glyph height above base, mm")
    ap.add_argument("--logo", type=float, default=d.logo, help="glyph's largest dimension, mm")
    ap.add_argument("--neck", type=float, default=d.neck, help="dovetail width at the edge, mm")
    ap.add_argument("--head", type=float, default=d.head, help="dovetail width at the tip, mm")
    ap.add_argument("--depth", type=float, default=d.depth, help="dovetail length, mm")
    ap.add_argument("--clearance", type=float, default=d.clearance, help="slot gap per side, mm")
    ap.add_argument("--min-line", type=float, default=None,
                    help="thicken glyph strokes by this much per side, mm "
                         "(default 0.35 for skeleton, 0 for raised)")
    ap.add_argument("--rim", type=float, default=d.rim, help="skeleton frame band width, mm")
    ap.add_argument("--bridge", type=float, default=d.bridge, help="skeleton bridge width, mm")
    ap.add_argument("--spokes", type=int, default=d.spokes, help="skeleton radial bridges")
    ap.add_argument("--into-frame", action="store_true",
                    help="skeleton: strokes that run past the opening join the frame (portraits)")
    ap.add_argument("--accent", type=float, default=d.accent,
                    help="extra height of class=accent artwork (third colour), mm")
    ap.add_argument("--cells", type=int, choices=sorted(CLUSTERS), default=d.cells,
                    help="grid cells fused into one tile, for big artwork: 2 domino, 3 triangle, 7 flower")
    ap.add_argument("--logo-dx", type=float, default=0.0, help="move the artwork right, mm")
    ap.add_argument("--logo-dy", type=float, default=0.0, help="move the artwork up, mm")
    a = ap.parse_args()
    opts = TileOptions(**{k: v for k, v in vars(a).items() if k not in ("svgs", "out")})

    a.out.mkdir(parents=True, exist_ok=True)
    for svg in a.svgs:
        name = service_name(svg)
        t = build_tile(svg, opts)
        stem = a.out / f"{name}_{opts.style}" if opts.cells == 1 else a.out / f"{name}_{opts.style}_{opts.cells}cell"
        stem.with_suffix(".stl").write_bytes(t.stl())
        stem.with_suffix(".3mf").write_bytes(t.threemf())
        preview(t.base_2d, t.top_2d, opts.flat, a.out / f"{name}_{opts.style}_preview.png",
                f"{name.replace('-', ' ')} ({opts.style})")
        print(f"{name}: {stem}.stl  ({t.pieces} connected piece{'s' if t.pieces != 1 else ''}; "
              f"base {opts.base} mm, rim+logo +{opts.relief} mm; "
              f"filament change at {', '.join(f'{z:.2f}' for z in t.filament_changes())} mm)")


if __name__ == "__main__":
    main()
