"""
Generate the *shapes* set: buildings that are not made of right angles.

``make_plans.py`` varies the building within an ordinary house and
``make_variety.py`` varies the drafter. This varies what the walls themselves
do: curve, meet at 40 degrees, stand 900 mm thick or 40 mm thin, ring a
courtyard, carry a cavity and two coats of plaster, or share the sheet with an
elevation of the same house.

Every sheet is built from solids. The walls are laid out as centrelines with a
thickness, the openings cut out of their union, and *that* outline is what is
drawn, arcs as arcs. So the truth beside each drawing is the geometry it was
drawn from, not an estimate: a room's area is the hole its walls leave.

Written to ``tests/fixtures/shapes/*.dxf`` with a ``.truth.json`` beside each,
in the format of :mod:`modules.recon.metrics`::

    python tests/fixtures/make_shapes.py

:func:`apartment_floor` is not written out. The large floors it makes are
several megabytes of DXF, and a test can draw one in under a second.
"""

from __future__ import annotations

import json
import math
import os
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import ezdxf
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shapes")

XY = Tuple[float, float]

#: Degrees per chord when a curve is made into a polygon to be cut and
#: measured. The outline is drawn with real arcs; this only bounds the truth's
#: own error, to 0.02 mm at a radius of 5 m.
FINE = 0.25


def polygons(g) -> List[Polygon]:
    if g.is_empty:
        return []
    return [g] if g.geom_type == "Polygon" else \
        [p for p in g.geoms if p.geom_type == "Polygon"]


class Shape:
    """One plan under construction, in metres, drawn in millimetres."""

    def __init__(self, name: str, *, wall: str = "WALL", at: XY = (0.0, 0.0),
                 like: Optional["Shape"] = None):
        self.name = name
        self.wall_layer = wall
        self.at = at
        self.doc = like.doc if like else ezdxf.new("R2010", setup=True)
        self.msp = self.doc.modelspace()
        self.doc.header["$INSUNITS"] = 4
        self.solids: List[Polygon] = []
        self.holes: List[Polygon] = []
        self.circles: List[Tuple[XY, float]] = []
        self.openings: List[dict] = []
        self.names: List[Tuple[str, XY]] = []
        #: Points in spaces the walls close that are not rooms, with a reason.
        self.not_rooms: List[Tuple[XY, str]] = []
        self.courts: List[XY] = []
        #: Walls of glass: they close a room and are on no wall layer.
        self.glass: List[Polygon] = []
        #: The holes that glass stands in: only as deep as the glass is.
        self.unfilled: List[Polygon] = []
        self.extra_truth: Dict[str, object] = {}
        #: The truth settled before something that is no part of it was drawn.
        self.fixed_truth: Optional[dict] = None
        self._mass = None

    # -- building ----------------------------------------------------------

    def wall(self, a: XY, b: XY, t: float) -> None:
        self.solids.append(LineString([a, b]).buffer(t / 2.0, cap_style=2))

    def path(self, pts: Sequence[XY], t: float, close: bool = False) -> None:
        """Walls along a polyline, mitred where they turn."""
        if close:
            self.solids.append(Polygon(pts).buffer(t / 2.0, join_style=2, mitre_limit=20)
                               .difference(Polygon(pts).buffer(-t / 2.0, join_style=2,
                                                               mitre_limit=20)))
        else:
            self.solids.append(LineString(pts).buffer(t / 2.0, cap_style=2, join_style=2,
                                                      mitre_limit=20))

    def box(self, x0: float, y0: float, x1: float, y1: float, t: float) -> None:
        self.path([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], t, close=True)

    def curve(self, c: XY, r: float, a0: float, a1: float, t: float) -> None:
        """A wall along an arc, counter-clockwise from ``a0`` to ``a1`` degrees."""
        n = int(math.ceil((a1 - a0) / FINE))
        ring = [(c[0] + q * math.cos(math.radians(a)), c[1] + q * math.sin(math.radians(a)))
                for q, order in ((r + t / 2.0, 1), (r - t / 2.0, -1))
                for a in [a0 + (a1 - a0) * k / n for k in range(n + 1)][::order]]
        self.solids.append(Polygon(ring).buffer(0))
        self.circles += [(c, r + t / 2.0), (c, r - t / 2.0)]

    def opening(self, kind: str, at: XY, angle: float, width: float, t: float,
                *, hinge: int = 0, side: int = 1, drawn: bool = True) -> None:
        """Cut an opening through the wall at ``at``, which runs at ``angle``."""
        r = math.radians(angle)
        d, n = (math.cos(r), math.sin(r)), (-math.sin(r), math.cos(r))

        def p(u: float, v: float) -> XY:
            return (at[0] + d[0] * u + n[0] * v, at[1] + d[1] * u + n[1] * v)

        h = width / 2.0
        depth = t / 2.0 + 0.15
        self.holes.append(Polygon([p(-h, -depth), p(h, -depth), p(h, depth), p(-h, depth)]))
        self.openings.append({"kind": kind, "centre": list(at), "width": width})
        if not drawn:
            return
        if kind == "window":
            for off in (-t / 2.0, 0.0, t / 2.0):
                self.line(p(-h, off), p(h, off), "WINDOW")
            return
        s = -1.0 if hinge else 1.0
        self.line(p(-h * s, 0.0), p(-h * s, width * side), "DOOR")
        shut, leaf = angle + (180.0 if hinge else 0.0), angle + 90.0 * side
        a, b = (shut, leaf) if (leaf - shut) % 360.0 < 180.0 else (leaf, shut)
        c = self.out(p(-h * s, 0.0))
        self.msp.add_arc(c, width * 1000.0, a, b, dxfattribs={"layer": "DOOR"})

    def door(self, at: XY, angle: float = 0.0, width: float = 0.9, t: float = 0.23, **kw) -> None:
        self.opening("door", at, angle, width, t, **kw)

    def window(self, at: XY, angle: float = 0.0, width: float = 1.5, t: float = 0.23) -> None:
        self.opening("window", at, angle, width, t)

    # -- drawing -----------------------------------------------------------

    def out(self, p: XY) -> XY:
        return ((p[0] + self.at[0]) * 1000.0, (p[1] + self.at[1]) * 1000.0)

    def line(self, a: XY, b: XY, layer: str) -> None:
        self.msp.add_line(self.out(a), self.out(b), dxfattribs={"layer": layer})

    def rect(self, x0: float, y0: float, x1: float, y1: float, layer: str) -> None:
        self.msp.add_lwpolyline([self.out(p) for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))],
                                close=True, dxfattribs={"layer": layer})

    def text(self, s: str, at: XY, h: float = 0.2, layer: str = "TEXT") -> None:
        from ezdxf.enums import TextEntityAlignment
        self.msp.add_text(s, height=h * 1000.0, dxfattribs={"layer": layer}).set_placement(
            self.out(at), align=TextEntityAlignment.MIDDLE_CENTER)

    def name_room(self, s: str, at: XY) -> None:
        self.names.append((s, at))
        self.text(s, at)

    @property
    def mass(self):
        """The walls as they are cut, openings out of them."""
        key = (len(self.solids), len(self.holes))
        if self._mass is None or self._mass[0] != key:
            whole = unary_union(self.solids)
            if self.holes:
                whole = whole.buffer(1e-5, join_style=2).buffer(-1e-5, join_style=2) \
                    .difference(unary_union(self.holes))
            self._mass = (key, whole)
        return self._mass[1]

    def _circle_of(self, a: XY, b: XY) -> Optional[int]:
        for i, (c, r) in enumerate(self.circles):
            if abs(math.dist(c, a) - r) < 2e-4 and abs(math.dist(c, b) - r) < 2e-4 and \
                    math.dist(a, b) < 2.5 * r * math.radians(FINE):
                return i
        return None

    def outline(self, polylines: bool = False) -> None:
        """Draw the cut section of the walls: lines where straight, arcs where not."""
        for poly in polygons(self.mass):
            for ring in [poly.exterior] + list(poly.interiors):
                pts = list(ring.simplify(1e-6).coords[:-1])
                on = [self._circle_of(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]
                # Start where the ring changes from one line or arc to the next.
                first = next((i for i in range(len(pts)) if on[i] is None
                              or on[i] != on[i - 1]), None)
                if first is None:       # a whole circle
                    c, r = self.circles[on[0]]
                    self.msp.add_circle(self.out(c), r * 1000.0,
                                        dxfattribs={"layer": self.wall_layer})
                    continue
                order = [(first + k) % len(pts) for k in range(len(pts))]
                runs: List[Tuple[Optional[int], XY, XY, XY]] = []
                for i in order:
                    a, b = pts[i], pts[(i + 1) % len(pts)]
                    if on[i] is not None and runs and runs[-1][0] == on[i]:
                        runs[-1] = (on[i], runs[-1][1], b, runs[-1][3])
                    else:
                        runs.append((on[i], a, b, b))
                if polylines:
                    self._bulged(runs)
                else:
                    self._loose(runs)

    def _sweep(self, k: int, a: XY, b: XY, second: XY) -> Tuple[XY, float, float, float, bool]:
        c, r = self.circles[k]
        ang = [math.degrees(math.atan2(p[1] - c[1], p[0] - c[0])) for p in (a, b, second)]
        ccw = (ang[2] - ang[0]) % 360.0 < 180.0
        return c, r, ang[0], ang[1], ccw

    def _loose(self, runs) -> None:
        for k, a, b, second in runs:
            if k is None:
                self.line(a, b, self.wall_layer)
                continue
            c, r, a0, a1, ccw = self._sweep(k, a, b, second)
            if not ccw:
                a0, a1 = a1, a0
            self.msp.add_arc(self.out(c), r * 1000.0, a0, a1,
                             dxfattribs={"layer": self.wall_layer})

    def _bulged(self, runs) -> None:
        pts = []
        for k, a, b, second in runs:
            bulge = 0.0
            if k is not None:
                _c, _r, a0, a1, ccw = self._sweep(k, a, b, second)
                sweep = (a1 - a0) % 360.0 if ccw else -((a0 - a1) % 360.0)
                bulge = math.tan(math.radians(sweep) / 4.0)
            pts.append((*self.out(a), bulge))
        self.msp.add_lwpolyline(pts, format="xyb", close=True,
                                dxfattribs={"layer": self.wall_layer})

    # -- truth ---------------------------------------------------------------

    def truth(self) -> dict:
        if self.fixed_truth is not None:
            return self.fixed_truth
        ox, oy = self.at
        mass = self.mass
        whole = unary_union(self.solids).buffer(1e-4)
        shut = unary_union([mass] + self.glass + [h.intersection(whole)
                                     for h in self.holes if h not in self.unfilled]).buffer(1e-4, join_style=2)
        regions = [unary_union([Polygon(p.exterior) for p in polygons(shut)]).difference(shut)]
        for g in self.glass:
            regions = [r.difference(g) for r in regions]
        regions = [q.buffer(1e-4, join_style=2) for r in regions
                   for q in polygons(r) if q.area > 0.02]
        rooms, spaces = [], []
        for reg in regions:
            why = [w for p, w in self.not_rooms if reg.contains(Point(p))]
            if why:
                spaces.append({"label": why[0], "area_m2": round(reg.area, 4)})
                continue
            names = [n for n, p in self.names if reg.contains(Point(p))]
            pt = reg.representative_point()
            rooms.append({"label": " / ".join(names) or None, "names": names,
                          "area_m2": round(reg.area, 4),
                          "point": [round(pt.x + ox, 4), round(pt.y + oy, 4)],
                          "enclosed": True, "exterior": False,
                          "spaces": max(1, len(names)),
                          "polygon": _ring(reg.exterior, ox, oy),
                          "holes": [_ring(h, ox, oy) for h in reg.interiors]})
        fp = unary_union([Polygon(p.exterior) for p in polygons(shut)])
        for c in self.courts:
            fp = unary_union([p for p in polygons(fp)]).difference(
                unary_union([r for r in regions if r.contains(Point(c))]))
        fp = fp.buffer(-1e-4, join_style=2)
        out = {
            "openings": [dict(o, centre=[round(o["centre"][0] + ox, 4),
                                         round(o["centre"][1] + oy, 4)]) for o in self.openings],
            "walls": [{"polygon": _ring(p.exterior, ox, oy),
                       "holes": [_ring(h, ox, oy) for h in p.interiors],
                       "area_m2": round(p.area, 4)} for p in polygons(mass)],
            "rooms": rooms, "not_rooms": spaces,
            "footprint": [_ring(p.exterior, ox, oy) for p in polygons(fp)],
            "footprint_holes": [_ring(h, ox, oy) for p in polygons(fp) for h in p.interiors],
            "footprint_area_m2": round(fp.area, 4),
            "expect": {"buildings": 1, "levels": 1}, "units": "mm", "frame": "drawing",
            "source": {"dataset": "generated", "category": "shapes", "native_cad": False},
        }
        if self.glass:
            out["glazing"] = [{"polygon": _ring(g.exterior, ox, oy)} for g in self.glass]
            out["panes"] = [[round(x + ox, 4), round(y + oy, 4), w]
                            for x, y, w in getattr(self, "panes", [])]
        out.update(self.extra_truth)
        return out

    def save(self, folder: str = OUT_DIR) -> str:
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, self.name + ".dxf")
        self.doc.saveas(path)
        with open(path[:-4] + ".truth.json", "w", encoding="utf-8") as fh:
            json.dump(self.truth(), fh, separators=(",", ":"))
        return path


def _ring(ring, ox: float, oy: float) -> List[List[float]]:
    pts = ring.simplify(1e-5).coords[:-1]
    return [[round(x + ox, 5), round(y + oy, 5)] for x, y in pts]


# ---------------------------------------------------------------------------
# Curves
# ---------------------------------------------------------------------------

def apse(name: str = "s01_apse", polylines: bool = False) -> Shape:
    """A house with a half-round end: a window in the curve and a door in it."""
    s = Shape(name)
    t = 0.23
    s.path([(8, 0), (0, 0), (0, 6), (8, 6)], t)
    s.curve((8, 3), 3.0, -90, 90, t)
    s.wall((8, 0), (8, 6), 0.115)
    s.wall((4, 0), (4, 6), 0.115)
    s.window((2, 0)), s.window((6, 0)), s.window((0, 3), 90)
    s.door((8, 3), 90, t=0.115), s.door((4, 2), 90, t=0.115), s.door((2, 6))
    a = math.radians(-35)
    s.window((8 + 3 * math.cos(a), 3 + 3 * math.sin(a)), -35 + 90, 1.2)
    a = math.radians(40)
    s.door((8 + 3 * math.cos(a), 3 + 3 * math.sin(a)), 40 + 90, 0.9, hinge=1, side=-1)
    s.name_room("BEDROOM", (2, 3)), s.name_room("LIVING", (6, 3)), s.name_room("STUDY", (9.3, 3))
    s.outline(polylines)
    return s


def bulged() -> Shape:
    """The same house as closed polylines with bulges, the other way it is drawn."""
    return apse("s02_bulged_polylines", polylines=True)


def round_tower() -> Shape:
    """A wholly round building, cut in three by straight walls."""
    s = Shape("s03_round_tower")
    t = 0.3
    s.curve((0, 0), 4.0, 0, 360, t)
    s.wall((-4, 0), (4, 0), 0.12)
    s.wall((0, 0), (0, 4), 0.12)
    s.door((-2, 0), 0, t=0.12), s.door((0, 2.4), 90, 0.8, t=0.12)
    s.door((0, -4), 0, 1.0, t=t, side=-1)
    for a in (45, 135, 215, 325):
        r = math.radians(a)
        s.window((4 * math.cos(r), 4 * math.sin(r)), a + 90, 1.2, t)
    s.name_room("HALL", (0, -1.6)), s.name_room("BEDROOM", (-1.5, 1.4)), s.name_room("STUDY", (1.6, 1.4))
    s.outline()
    return s


def curved_corridor() -> Shape:
    """A quarter ring of rooms off a curved passage: long arcs, radial walls."""
    s = Shape("s04_curved_corridor")
    te, ti = 0.25, 0.12
    c = (0.0, 0.0)
    s.curve(c, 12.0, 0, 90, te), s.curve(c, 7.5, 0, 90, ti), s.curve(c, 5.7, 0, 90, te)
    for a in (0, 90):
        r = math.radians(a)
        # Past the outer face, so that the corner is square as it is built.
        s.wall((5.575 * math.cos(r), 5.575 * math.sin(r)),
               (12.125 * math.cos(r), 12.125 * math.sin(r)), te)
    for a in (22.5, 45, 67.5):
        r = math.radians(a)
        s.wall((7.5 * math.cos(r), 7.5 * math.sin(r)), (12 * math.cos(r), 12 * math.sin(r)), ti)
    for k, a in enumerate((11.25, 33.75, 56.25, 78.75)):
        r = math.radians(a)
        s.door((7.5 * math.cos(r), 7.5 * math.sin(r)), a + 90, 0.9, ti, side=-1)
        s.window((12 * math.cos(r), 12 * math.sin(r)), a + 90, 1.8, te)
        s.name_room("ROOM %d" % (k + 1), (9.8 * math.cos(r), 9.8 * math.sin(r)))
    s.door((6.6, 0), 0, 1.0, te)
    s.name_room("CORRIDOR", (6.6 * math.cos(0.4), 6.6 * math.sin(0.4)))
    s.outline()
    return s


# ---------------------------------------------------------------------------
# Angles
# ---------------------------------------------------------------------------

def hexagon() -> Shape:
    """Six walls at sixty degrees with a rectangular wing off one of them."""
    s = Shape("s05_hexagon")
    t, r = 0.23, 4.0
    pts = [(r * math.cos(math.radians(60 * k)), r * math.sin(math.radians(60 * k)))
           for k in range(6)]
    s.path(pts, t, close=True)
    y = r * math.sin(math.radians(60))
    s.path([(-2, y), (-2, y + 4), (2, y + 4), (2, y)], t)
    for k in (0, 2, 3, 5):
        a, b = pts[k], pts[(k + 1) % 6]
        s.window(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2),
                 math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])), 1.5)
    s.door((0, y)), s.door((0, -y), 0, 1.0, side=-1), s.window((0, y + 4))
    s.name_room("LIVING", (0, 0)), s.name_room("BEDROOM", (0, y + 2))
    s.outline()
    return s


def bay_window() -> Shape:
    """Two canted bays, one shallow, each cant with its own window."""
    s = Shape("s06_bay_windows")
    t = 0.23
    s.path([(0, 0), (1, 0), (2, -1), (4, -1), (5, 0), (7, 0), (7.6, -0.6), (9.4, -0.6), (10, 0),
            (11, 0), (11, 5), (0, 5)], t, close=True)
    s.wall((6, 0), (6, 5), 0.115)
    s.window((3, -1), 0, 1.4), s.window((1.5, -0.5), -45, 0.8), s.window((4.5, -0.5), 45, 0.8)
    s.window((8.5, -0.6), 0, 1.2)
    s.door((6, 2.5), 90, t=0.115), s.door((2, 5)), s.window((9, 5))
    s.name_room("LIVING", (3, 2.5)), s.name_room("DINING", (8.5, 2.5))
    s.outline()
    return s


def diagonals() -> Shape:
    """Partitions at 37 degrees: a 53 degree corner, an acute one, a skew tee."""
    s = Shape("s07_diagonal_walls")
    t, ti = 0.23, 0.115
    s.box(0, 0, 12, 8, t)
    s.wall((4, 0), (4, 8), ti)
    s.wall((4, 2), (12, 8), ti)            # runs into the outside corner
    k = 0.6
    mid = (4 + 8 * k, 2 + 6 * k)
    s.wall(mid, (mid[0] + 3.0, 0), ti)
    s.door((4, 1), 90, t=ti), s.door((4, 5.5), 90, t=ti)
    s.door((6, 3.5), 36.8699, t=ti)
    e = (mid[0] + 3.0, 0)
    a = math.degrees(math.atan2(e[1] - mid[1], e[0] - mid[0]))
    s.door(((mid[0] + e[0]) / 2, (mid[1] + e[1]) / 2), a, t=ti)
    s.window((2, 0)), s.window((7, 0)), s.window((12, 3), 90), s.window((8, 8)), s.door((0, 4), 90, 1.0)
    s.name_room("HALL", (2, 4)), s.name_room("LIVING", (6.5, 6.5))
    s.name_room("KITCHEN", (7, 1.8)), s.name_room("STUDY", (11, 3.5))
    s.outline()
    return s


# ---------------------------------------------------------------------------
# Spaces that are not rooms
# ---------------------------------------------------------------------------

def courtyard() -> Shape:
    """Rooms on four sides of a court that is open to the sky."""
    s = Shape("s08_courtyard")
    t, ti = 0.23, 0.115
    s.box(0, 0, 14, 12, t), s.box(4.5, 4, 9.5, 8, t)
    for a, b in (((4.5, 0), (4.5, 4)), ((9.5, 8), (9.5, 12)), ((9.5, 4), (14, 4)), ((0, 8), (4.5, 8))):
        s.wall(a, b, ti)
    s.door((4.5, 2), 90, t=ti), s.door((9.5, 10), 90, t=ti), s.door((12, 4), t=ti), s.door((2, 8), t=ti)
    s.door((7, 4), 0, 1.0), s.window((4.5, 6), 90), s.window((9.5, 6), 90), s.window((7, 8))
    s.door((7, 0), 0, 1.0), s.window((2, 0)), s.window((14, 8), 90), s.window((0, 10), 90)
    s.name_room("BEDROOM", (2.2, 4)), s.name_room("HALL", (9, 2))
    s.name_room("LIVING", (11.8, 8)), s.name_room("KITCHEN", (4, 10))
    s.not_rooms.append(((7, 6), "COURTYARD")), s.courts.append((7, 6))
    s.text("COURTYARD", (7, 6)), s.text("OPEN TO SKY", (7, 5.6))
    s.outline()
    return s


def shafts() -> Shape:
    """A lift, a duct and an open-to-sky light well among ordinary rooms."""
    s = Shape("s09_shafts")
    t, ti = 0.23, 0.115
    s.box(0, 0, 12, 9, t)
    s.wall((0, 5), (12, 5), ti)
    s.wall((4, 5), (4, 9), ti), s.wall((6, 5), (6, 9), ti), s.wall((8, 5), (8, 9), ti)
    s.wall((4, 7), (8, 7), ti), s.wall((6, 0), (6, 5), ti)
    s.door((2, 5), t=ti), s.door((10, 5), t=ti), s.door((5, 5), t=ti)
    s.door((6, 2.5), 90, t=ti), s.window((3, 0)), s.window((9, 0)), s.window((0, 7), 90)
    s.window((12, 7), 90), s.door((0, 2.5), 90, 1.0)
    s.name_room("BEDROOM", (2, 7)), s.name_room("KITCHEN", (10, 7))
    s.name_room("LIVING", (3, 2.5)), s.name_room("DINING", (9, 2.5))
    s.text("LIFT", (5, 6)), s.text("O.T.S.", (5, 8)), s.text("DUCT", (7, 6)), s.text("SHAFT", (7, 8))
    s.not_rooms += [((5, 6), "LIFT"), ((5, 8), "O.T.S."), ((7, 6), "DUCT"), ((7, 8), "SHAFT")]
    s.courts.append((5, 8))
    s.outline()
    return s


def two_part_courtyard() -> Shape:
    """A house in two parts that do not touch: the court is in the smaller.

    They stand 370 mm apart, too close to be two buildings, so this is one
    whose largest footprint part is not the one with the hole in it.
    """
    s = Shape("s25_courtyard_in_second_part")
    t, ti = 0.23, 0.115
    s.box(0, 0, 16, 12, t), s.wall((8, 0), (8, 12), ti)
    s.door((8, 6), 90, t=ti), s.door((4, 0), 0, 1.0), s.window((12, 0)), s.window((4, 12))
    s.name_room("LIVING", (4, 6)), s.name_room("BEDROOM", (12, 6))
    # Set back from the first, so that no wall of one runs on into the other.
    x, y = 16.6, 1.5
    s.box(x, y, x + 10, y + 10, t), s.box(x + 3, y + 3, x + 7, y + 7, t)
    s.wall((x, y + 5), (x + 3, y + 5), ti), s.wall((x + 7, y + 5), (x + 10, y + 5), ti)
    s.door((x + 1.5, y + 5), t=ti), s.door((x + 8.5, y + 5), t=ti), s.door((x + 5, y + 3), 0, 1.0)
    s.window((x + 5, y + 7)), s.door((x + 5, y), 0, 1.0), s.window((x + 5, y + 10))
    s.name_room("STUDIO", (x + 5, y + 1.5)), s.name_room("GUEST BEDROOM", (x + 5, y + 8.5))
    s.text("COURT YARD", (x + 5, y + 5))
    s.not_rooms.append(((x + 5, y + 5), "COURT YARD")), s.courts.append((x + 5, y + 5))
    s.outline()
    return s


def lift_core() -> Shape:
    """A lift standing free in the middle of an office floor, named and crossed."""
    s = Shape("s26_lift_in_the_middle")
    t = 0.23
    s.box(0, 0, 18, 12, t), s.box(8, 5, 10.2, 7.2, 0.2), s.wall((13, 0), (13, 12), 0.115)
    s.door((9.1, 5), 0, 1.0, 0.2, side=-1), s.door((13, 6), 90, t=0.115)
    s.door((4, 0), 0, 1.0), s.window((9, 12)), s.window((15.5, 0)), s.window((0, 6), 90)
    s.line((8.1, 5.1), (10.1, 7.1), "LIFT"), s.line((8.1, 7.1), (10.1, 5.1), "LIFT")
    s.text("LIFT", (9.1, 6.4)), s.not_rooms.append(((9.1, 6.1), "LIFT"))
    s.name_room("OFFICE", (4, 9)), s.name_room("STORE", (15.5, 6))
    s.outline()
    return s


def stilt_parking() -> Shape:
    """800 m2 of parking under a block, columns in it and a core beside it."""
    s = Shape("s27_stilt_parking")
    t = 0.23
    s.box(0, 0, 40, 23, t), s.box(16, 9, 24, 14, t), s.wall((20, 9), (20, 14), 0.115)
    s.door((18, 9), 0, 1.0, side=-1), s.door((20, 11.5), 90, t=0.115)
    s.opening("door", (6, 0), 0, 3.0, t), s.window((30, 23)), s.window((10, 23))
    s.name_room("STILT PARKING", (8, 17)), s.name_room("LOBBY", (18, 12)), s.name_room("STORE", (22, 12))
    s.outline()
    for x in (6, 12, 28, 34):
        for y in (5, 17):
            s.rect(x - 0.2, y - 0.2, x + 0.2, y + 0.2, "COLUMN")
    return s


def great_hall() -> Shape:
    """One hall of 30 x 20 m with no name in it, and a foyer that has one."""
    s = Shape("s28_great_hall")
    t = 0.3
    s.box(0, 0, 30, 26, t), s.wall((0, 20), (30, 20), 0.2)
    s.door((15, 20), 0, 1.8, 0.2), s.door((15, 26), 0, 1.8, t), s.window((0, 10), 90, 3.0, t)
    s.window((30, 10), 90, 3.0, t), s.window((5, 26), 0, 1.5, t)
    s.name_room("FOYER", (15, 23))
    s.outline()
    return s


def compound() -> Shape:
    """A house inside a boundary wall drawn like any other wall: the ground
    between them is 700 m2, enclosed, and not a room."""
    s = Shape("s29_compound_wall")
    t, ti = 0.23, 0.115
    s.box(8, 8, 20, 17, t), s.wall((14, 8), (14, 17), ti)
    s.door((14, 12), 90, t=ti), s.door((11, 8), 0, 1.0), s.window((17, 8)), s.window((11, 17))
    s.name_room("LIVING", (11, 12.5)), s.name_room("BEDROOM", (17, 12.5))
    s.outline()
    house = s.truth()
    s.solids, s.holes = [], []
    s.box(0, 0, 30, 28, 0.2)
    s.outline()
    s.text("SITE BOUNDARY", (4, 26))
    s.fixed_truth = house
    return s


def open_plan() -> Shape:
    """Kitchen, dining and living in one space: one room that has three names."""
    s = Shape("s10_open_plan")
    t, ti = 0.23, 0.115
    s.box(0, 0, 12, 7, t), s.wall((8, 0), (8, 7), ti)
    s.door((8, 3), 90, t=ti), s.door((4, 0), 0, 1.0), s.window((2, 7)), s.window((6, 7))
    s.window((12, 3.5), 90)
    s.name_room("LIVING", (2, 2)), s.name_room("DINING", (6, 2)), s.name_room("KITCHEN", (4, 5.5))
    s.name_room("BEDROOM", (10, 3.5))
    s.outline()
    return s


# ---------------------------------------------------------------------------
# How a wall is made
# ---------------------------------------------------------------------------

def _two_rooms(name: str, t: float, ti: float, *, w: float = 9.0, h: float = 6.0) -> Shape:
    s = Shape(name)
    s.box(0, 0, w, h, t), s.wall((w / 2, 0), (w / 2, h), ti)
    s.door((w / 2, 2), 90, t=ti), s.door((2, 0), 0, 1.0, t)
    s.window((w * 0.75, 0), 0, 1.5, t), s.window((2, h), 0, 1.5, t), s.window((w, 3), 90, 1.5, t)
    s.name_room("LIVING", (w / 4, h / 2)), s.name_room("BEDROOM", (w * 0.75, h / 2))
    return s


def stone() -> Shape:
    """A stone house: walls 700 mm outside and 500 mm in."""
    s = _two_rooms("s11_stone_700", 0.7, 0.5)
    s.outline()
    return s


def thin() -> Shape:
    """Blockwork outside, 50 mm glass and 38 mm board partitions within."""
    s = Shape("s12_thin_partitions")
    t = 0.2
    s.box(0, 0, 10, 6, t)
    s.wall((5, 0), (5, 6), 0.05), s.wall((5, 3), (10, 3), 0.038), s.wall((7.5, 0), (7.5, 3), 0.038)
    s.door((5, 4.5), 90, t=0.05), s.door((6.25, 3), 0, 0.7, t=0.038), s.door((8.75, 3), 0, 0.7, t=0.038)
    s.door((2, 0), 0, 1.0, t), s.window((2.5, 6), t=t), s.window((7.5, 6), t=t)
    s.name_room("OFFICE", (2.5, 3)), s.name_room("LOBBY", (7.5, 4.5))
    s.name_room("WC", (6.25, 1.5)), s.name_room("WC", (8.75, 1.5))
    s.outline()
    return s


def _inner_lines(s: Shape, offsets: Iterable[float], t: float, layer: Optional[str] = None) -> None:
    """Lines inside the thickness of the outside walls, as a layered wall has."""
    outer = unary_union([Polygon(p.exterior) for p in polygons(unary_union(s.solids))])
    cut = unary_union(s.holes)
    for off in offsets:
        ring = LineString(outer.buffer(-off, join_style=2).exterior.coords).difference(cut)
        for part in getattr(ring, "geoms", [ring]):
            pts = list(part.coords)
            for a, b in zip(pts, pts[1:]):
                s.line(a, b, layer or s.wall_layer)


def cavity() -> Shape:
    """A cavity wall: two 100 mm leaves 60 mm apart, four lines in all."""
    s = _two_rooms("s13_cavity_wall", 0.26, 0.1)
    s.outline(), _inner_lines(s, (0.1, 0.16), 0.26)
    return s


def plastered() -> Shape:
    """Brick with a coat drawn on each side: 20 + 230 + 20."""
    s = _two_rooms("s14_plaster_lines", 0.27, 0.115)
    s.outline(), _inner_lines(s, (0.02, 0.25), 0.27)
    return s


def insulated() -> Shape:
    """Brick, insulation, block: five lines, no two leaves alike."""
    s = _two_rooms("s15_insulated_wall", 0.35, 0.115)
    s.outline(), _inner_lines(s, (0.1, 0.18, 0.33), 0.35)
    return s


def poche() -> Shape:
    """Outlines with a hatch over them, solid outside and lined within."""
    s = _two_rooms("s16_poche", 0.23, 0.115)
    s.outline()
    for k, p in enumerate(polygons(s.mass)):
        h = s.msp.add_hatch(color=8, dxfattribs={"layer": s.wall_layer})
        if k % 2:
            h.set_pattern_fill("ANSI31", scale=20)
        h.paths.add_polyline_path([s.out(q) for q in p.exterior.coords], is_closed=True)
        for i in p.interiors:
            h.paths.add_polyline_path([s.out(q) for q in i.coords], is_closed=True, flags=16)
    return s


def columns() -> Shape:
    """A pillared hall: columns stand in it, on the wall layer and on their own,
    beside a 300 mm shear wall that touches nothing."""
    s = Shape("s17_columns")
    t = 0.23
    s.box(0, 0, 15, 10, t), s.wall((10, 0), (10, 10), 0.115)
    s.door((10, 2), 90, t=0.115), s.door((5, 0), 0, 1.8), s.window((2.5, 10)), s.window((7.5, 10))
    s.window((15, 5), 90)
    s.wall((12.5, 3.5), (12.5, 6.5), 0.3)
    s.name_room("HALL", (4, 5)), s.name_room("STORE", (11.3, 8))
    s.outline()
    for k, x in enumerate((3.0, 6.5)):
        for y in (3.0, 7.0):
            s.rect(x - 0.2, y - 0.2, x + 0.2, y + 0.2, "COLUMN" if k else s.wall_layer)
    s.msp.add_circle(s.out((8.5, 5.0)), 250.0, dxfattribs={"layer": "COLUMN"})
    s.extra_truth["columns"] = 5
    return s


def balcony() -> Shape:
    """A flat with a balcony behind a 100 mm parapet and one behind a rail."""
    s = Shape("s18_balconies")
    t, ti = 0.23, 0.115
    s.box(0, 0, 10, 6, t), s.wall((5, 0), (5, 6), ti)
    s.door((5, 2), 90, t=ti), s.door((2.5, 6), 0, 1.0), s.window((7.5, 6))
    s.door((2.5, 0), 0, 1.2), s.door((7.5, 0), 0, 1.2)
    s.name_room("LIVING", (2.5, 3)), s.name_room("BEDROOM", (7.5, 3))
    s.outline()
    for off in (0.0, 0.1):
        s.line((1.0 + off, -0.115), (1.0 + off, -1.5 + off), "PARAPET")
        s.line((1.0 + off, -1.5 + off), (4.0 - off, -1.5 + off), "PARAPET")
        s.line((4.0 - off, -1.5 + off), (4.0 - off, -0.115), "PARAPET")
    for off in (0.0, 0.05):
        s.line((6.0 + off, -0.115), (6.0 + off, -1.5 + off), "RAILING")
        s.line((6.0 + off, -1.5 + off), (9.0 - off, -1.5 + off), "RAILING")
        s.line((9.0 - off, -1.5 + off), (9.0 - off, -0.115), "RAILING")
    s.text("BALCONY", (2.5, -0.8)), s.text("BALCONY", (7.5, -0.8))
    return s


# ---------------------------------------------------------------------------
# Walls of glass
# ---------------------------------------------------------------------------

def _glass(s: Shape, a: XY, b: XY, bays: Sequence[float], *, depth: float = 0.05,
           bar: float = 0.05, mullions: bool = True) -> None:
    """A glass wall from ``a`` to ``b`` on the glazing layer only.

    ``bays`` are the panes in order, in proportion: they are stretched to fill
    the length, less a mullion ``bar`` wide at each end and between each two.
    The truth records it as glazing and the wall layer has nothing there.
    """
    length = math.dist(a, b)
    k = (length - bar * (len(bays) + 1)) / sum(bays)
    bays = [w * k for w in bays]
    d = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
    n = (-d[1], d[0])

    def ring(lo: float, hi: float, h: float) -> List[XY]:
        return [(a[0] + d[0] * u + n[0] * v, a[1] + d[1] * u + n[1] * v)
                for u, v in ((lo, -h), (hi, -h), (hi, h), (lo, h))]

    s.holes.append(Polygon(ring(0.0, length, 0.3)))
    s.unfilled.append(s.holes[-1])
    s.glass.append(Polygon(ring(0.0, length, depth / 2.0)))
    at = bar
    s.panes = getattr(s, "panes", [])
    for w in bays:
        s.panes.append((a[0] + d[0] * (at + w / 2.0), a[1] + d[1] * (at + w / 2.0), w))
        at += w + bar
    for side in (-1.0, 1.0):
        q = ring(0.0, length, depth / 2.0)
        s.line(*(q[:2] if side < 0 else q[2:]), "WINDOW")
    if not mullions:
        return
    at = 0.0
    for w in [0.0] + bays:
        at += w
        s.msp.add_lwpolyline([s.out(p) for p in ring(at, at + bar, depth / 2.0 + 0.03)],
                             close=True, dxfattribs={"layer": "WINDOW"})
        at += bar


def shopfront() -> Shape:
    """A shop with a front of glass and a door in it, and glass round a corner."""
    s = Shape("s21_shopfront")
    t = 0.23
    s.box(0, 0, 14, 7, t), s.wall((7, 0), (7, 7), 0.115)
    s.door((7, 5), 90, t=0.115), s.door((3.5, 7)), s.window((10, 7))
    # The shop: glass either side of the door.
    _glass(s, (0.115, 0), (2.55, 0), (1.1, 1.1)), _glass(s, (3.45, 0), (6.9425, 0), (1.1, 1.1, 1.1))
    s.openings.append({"kind": "door", "centre": [3.0, 0.0], "width": 0.9})
    s.holes.append(box(2.5, -0.3, 3.5, 0.3))
    s.line((2.55, 0), (2.55, -0.9), "DOOR")
    s.msp.add_arc(s.out((2.55, 0)), 900.0, 270, 0, dxfattribs={"layer": "DOOR"})
    # The showroom next door: glass on two sides, meeting at the corner.
    _glass(s, (7.0575, 0), (14.0, 0), (1.3, 1.3, 1.3, 1.3, 1.3))
    _glass(s, (14.0, 0), (14.0, 6.885), (1.5, 1.5, 1.5, 1.5))
    s.name_room("SHOP", (3.5, 3.5)), s.name_room("SHOWROOM", (10.5, 3.5))
    s.outline()
    return s


def curtain_wall() -> Shape:
    """An office with one long side all glass: uneven bays, and nothing else in it."""
    s = Shape("s22_curtain_wall")
    t = 0.2
    s.box(0, 0, 12, 7, t), s.wall((4, 0), (4, 7), 0.1)
    s.door((4, 5), 90, t=0.1), s.door((2, 7), t=t), s.window((8, 7), t=t), s.window((2, 0), t=t)
    _glass(s, (4.05, 0), (11.9, 0), (0.9, 1.8, 1.8, 1.8, 0.9), bar=0.08)
    s.name_room("LOBBY", (2, 3.5)), s.name_room("OFFICE", (8, 3.5))
    s.outline()
    return s


def bare_glass() -> Shape:
    """The same side with two lines and no mullions drawn."""
    s = Shape("s23_glass_without_mullions")
    t = 0.2
    s.box(0, 0, 12, 7, t), s.wall((4, 0), (4, 7), 0.1)
    s.door((4, 5), 90, t=0.1), s.door((2, 7), t=t), s.window((8, 7), t=t), s.window((2, 0), t=t)
    _glass(s, (4.05, 0), (11.9, 0), (7.0,), mullions=False)
    s.name_room("LOBBY", (2, 3.5)), s.name_room("OFFICE", (8, 3.5))
    s.outline()
    return s


def not_glass_walls() -> Shape:
    """Glazing line work that is no wall: ordinary windows, a sliding panel
    parked along the inside of its wall, a sill line, and a window legend."""
    s = Shape("s24_glass_that_is_no_wall")
    t = 0.23
    s.box(0, 0, 12, 7, t), s.wall((6, 0), (6, 7), 0.115)
    s.door((6, 5), 90, t=0.115), s.door((3, 7)), s.window((3, 0), 0, 2.4), s.window((9, 0), 0, 1.8)
    s.window((12, 3.5), 90)
    s.name_room("LIVING", (3, 3.5)), s.name_room("BEDROOM", (9, 3.5))
    s.outline()
    s.rect(4.6, 0.16, 5.8, 0.20, "WINDOW")                  # the parked panel
    s.line((7.9, -0.25), (10.1, -0.25), "WINDOW")          # a sill outside the wall
    for k in range(3):                                     # the legend
        s.rect(15.0, 1.0 + 1.2 * k, 17.0, 1.1 + 1.2 * k, "WINDOW")
        s.text("W%d" % (k + 1), (18, 1.05 + 1.2 * k))
    s.rect(1.5, 2.4, 2.9, 2.5, "WINDOW")                   # a glass table top
    return s


# ---------------------------------------------------------------------------
# A sheet that holds more than the plan
# ---------------------------------------------------------------------------

def full_sheet(walls_only: bool = False) -> Shape:
    """One floor plan among everything else an architect prints with it.

    Around it stand a front elevation, a section with 230 mm walls cut through,
    an enlarged wall detail at 1:10, a door schedule, a site boundary, a column
    grid with bubbles, dimensions, a north point and the sheet's own frame.

    With ``walls_only`` the elevation and the section are drawn on the wall
    layer, which is how a drawing with one line-work layer arrives.
    """
    s = Shape("s20_sheet_one_layer" if walls_only else "s19_full_sheet")
    t, ti = 0.23, 0.115
    s.box(0, 0, 12, 9, t), s.wall((0, 4.5), (12, 4.5), ti), s.wall((4, 0), (4, 4.5), ti)
    s.wall((8, 0), (8, 4.5), ti), s.wall((6, 4.5), (6, 9), ti)
    s.door((1.5, 4.5), t=ti), s.door((5.5, 4.5), t=ti), s.door((9.5, 4.5), t=ti)
    s.door((6, 6.5), 90, t=ti), s.door((3, 9), 0, 1.0)
    for x in (2, 6, 10):
        s.window((x, 0))
    s.window((0, 7), 90, 1.2), s.window((12, 7), 90, 1.2)
    for n, p in (("BEDROOM 1", (2, 2.2)), ("BEDROOM 2", (6, 2.2)), ("KITCHEN", (10, 2.2)),
                 ("LIVING", (3, 7.2)), ("DINING", (9, 7.2))):
        s.name_room(n, p)
    s.outline()
    s.text("GROUND FLOOR PLAN", (6, -3.2), 0.45), s.text("SCALE 1:100", (6, -3.9), 0.25)
    view = "WALL" if walls_only else "ELEVATION"
    cut = "WALL" if walls_only else "SECTION"

    # Front elevation: ground line, wall face, roof, windows, door.
    ex, ey = 22.0, 0.0
    s.line((ex - 2, ey), (ex + 14, ey), view)
    s.rect(ex, ey, ex + 12.23, ey + 3.0, view)
    s.rect(ex - 0.6, ey + 3.0, ex + 12.83, ey + 3.15, view)
    s.line((ex - 0.6, ey + 3.15), (ex + 6.1, ey + 5.6), view)
    s.line((ex + 6.1, ey + 5.6), (ex + 12.83, ey + 3.15), view)
    for x in (1.4, 5.4, 9.4):
        s.rect(ex + x, ey + 0.9, ex + x + 1.5, ey + 2.1, view)
        s.rect(ex + x + 0.06, ey + 0.96, ex + x + 1.44, ey + 2.04, view)
    s.text("FRONT ELEVATION", (ex + 6, ey - 1.6), 0.45)

    # Section: walls, slab and footings cut through.
    sx, sy = 22.0, 12.0
    for x in (0.0, 4.4, 12.0):
        s.rect(sx + x, sy, sx + x + 0.23, sy + 3.0, cut)
        s.rect(sx + x - 0.3, sy - 0.9, sx + x + 0.53, sy - 0.6, cut)
    s.rect(sx - 0.6, sy + 3.0, sx + 12.83, sy + 3.15, cut)
    s.rect(sx, sy - 0.15, sx + 12.23, sy, cut)
    s.text("SECTION A-A", (sx + 6, sy - 2.2), 0.45)
    s.text("LIVING", (sx + 2.2, sy + 1.5)), s.text("KITCHEN", (sx + 8, sy + 1.5))
    s.text("+3.00", (sx - 1.5, sy + 3.0), 0.18), s.text("+0.00", (sx - 1.5, sy), 0.18)

    # A wall detail ten times life size.
    dx, dy = 0.0, 14.0
    for x in (0.0, 0.2, 2.3, 2.5):
        s.line((dx + x, dy), (dx + x, dy + 4.0), "DETAIL")
    s.text("DETAIL 1 - WALL SECTION (1:10)", (dx + 1.5, dy - 0.8), 0.3)

    # Schedule of openings.
    tx, ty = 8.0, 14.0
    for k in range(6):
        s.line((tx, ty + 0.6 * k), (tx + 7.0, ty + 0.6 * k), "TABLE")
    for x in (0.0, 1.5, 4.0, 7.0):
        s.line((tx + x, ty), (tx + x, ty + 3.0), "TABLE")
    for k, row in enumerate((("MARK", "SIZE", "TYPE"), ("D1", "900 X 2100", "FLUSH DOOR"),
                             ("W1", "1500 X 1200", "SLIDING WINDOW"), ("W2", "1200 X 1200", "WINDOW"))):
        for x, cell in zip((0.7, 2.7, 5.5), row):
            s.text(cell, (tx + x, ty + 2.7 - 0.6 * k), 0.18)
    s.text("SCHEDULE OF DOORS AND WINDOWS", (tx + 3.5, ty + 3.5), 0.3)

    # Site boundary, grid, dimensions, frame and title block.
    s.rect(-3.0, -2.0, 15.0, 11.5, "SITE")
    s.text("SITE BOUNDARY", (13, 11.2), 0.2)
    for k, x in enumerate((0, 4, 8, 12)):
        s.line((x, -1.2), (x, 10.2), "GRID")
        s.msp.add_circle(s.out((x, 10.6)), 400.0, dxfattribs={"layer": "GRID"})
        s.text(str(k + 1), (x, 10.6), 0.25, "GRID")
    for k, y in enumerate((0, 4.5, 9)):
        s.line((-1.2, y), (13.2, y), "GRID")
        s.msp.add_circle(s.out((-1.6, y)), 400.0, dxfattribs={"layer": "GRID"})
        s.text("ABC"[k], (-1.6, y), 0.25, "GRID")
    s.msp.add_linear_dim(base=s.out((0, -1.6)), p1=s.out((-0.115, 0)), p2=s.out((12.115, 0)),
                         dxfattribs={"layer": "DIMENSIONS"}).render()
    s.rect(-6, -8, 40, 21, "SHEET"), s.rect(-5.7, -7.7, 39.7, 20.7, "SHEET")
    s.rect(28, -7.7, 39.7, -4.5, "SHEET")
    s.line((28, -6.1), (39.7, -6.1), "SHEET")
    s.text("PROPOSED RESIDENCE", (33.8, -5.3), 0.4), s.text("DRG NO. A-101", (33.8, -6.9), 0.3)
    return s


def one_layer_sheet() -> Shape:
    return full_sheet(walls_only=True)


# ---------------------------------------------------------------------------
# Large floors
# ---------------------------------------------------------------------------

def apartment_floor(flats: int = 24, name: Optional[str] = None, per_core: int = 12) -> Shape:
    """A double-loaded corridor floor: ``flats`` flats, half on either side.

    Each flat is 9.0 x 8.0 m and has ten rooms: hall, WC, bath, kitchen, utility,
    living, two bedrooms and their closets. After every ``per_core`` flats stands
    a core of a stair, two lifts, a duct and a meter room, opposite a store.
    """
    s = Shape(name or "apartment_floor_%d" % flats)
    te, tp, ti = 0.23, 0.2, 0.115
    fw, fd, cw = 9.0, 8.0, 1.8
    per_side = flats // 2
    core_w = 6.0
    # Bays along the building: flats on both sides, or a core opposite a store.
    bays: List[Tuple[str, float]] = []
    x = 0.0
    for k in range(per_side):
        bays.append(("flat", x))
        x += fw
        if (k + 1) % (per_core // 2) == 0 or k == per_side - 1:
            bays.append(("core", x))
            x += core_w
    length = x
    y0, y1, y2, y3 = 0.0, fd, fd + cw, 2 * fd + cw
    s.box(0, y0, length, y3, te)
    s.wall((0, y1), (length, y1), tp), s.wall((0, y2), (length, y2), tp)
    for _kind, bx in bays[1:]:
        s.wall((bx, y0), (bx, y1), tp), s.wall((bx, y2), (bx, y3), tp)
    s.name_room("CORRIDOR", (length / 2.0, (y1 + y2) / 2.0))
    s.window((0, (y1 + y2) / 2.0), 90, 1.0, te), s.window((length, (y1 + y2) / 2.0), 90, 1.0, te)

    def flat(bx: float, up: bool, n: int) -> None:
        def q(u: float, v: float) -> XY:       # v runs from the corridor outwards
            return (bx + u, y2 + v if up else y1 - v)
        sg = 1 if up else -1
        h = 3.0 + 0.2 * (n % 3)                # no two neighbours line up
        s.wall(q(0, h), q(fw, h), ti)
        for u in (2.5, 5.0):
            s.wall(q(u, 0), q(u, h), ti)
        for u in (3.0, 6.0):
            s.wall(q(u, h), q(u, fd), ti)
        s.wall(q(2.5, 1.6), q(5.0, 1.6), ti)                    # bath over WC
        s.wall(q(7.4, 0), q(7.4, h), ti)                       # utility off the kitchen
        s.wall(q(0, h + 0.8), q(3.0, h + 0.8), ti)             # closets
        s.wall(q(3.0, h + 0.8), q(6.0, h + 0.8), ti)
        s.door(q(1.2, 0), 0, 1.0, tp, side=sg)
        s.door(q(2.5, 0.8), 90, 0.75, ti, side=-1)              # hall to WC
        s.door(q(2.5, 2.3), 90, 0.75, ti, side=-1)              # hall to bath
        s.door(q(0.8, h), 0, 0.9, ti, side=sg)                  # hall to closet 1
        s.door(q(2.0, h + 0.8), 0, 0.9, ti, side=sg)            # closet 1 to bedroom 1
        s.door(q(5.0, 0.8), 90, 0.8, ti, side=-1)               # WC to kitchen
        s.door(q(7.4, 0.8), 90, 0.8, ti, side=-1)               # kitchen to utility
        s.door(q(6.6, h), 0, 0.9, ti, side=sg)                  # kitchen to living
        s.door(q(6.0, h + 2.4), 90, 0.9, ti, side=1)            # living to bedroom 2
        s.door(q(4.5, h + 0.8), 0, 0.9, ti, side=sg)            # bedroom 2 to closet 2
        for u in (1.5, 4.5, 7.5):
            s.window(q(u, fd), 0, 1.5, te)
        for label, u, v in (("HALL", 1.25, 1.2), ("WC", 3.75, 0.5), ("BATH", 3.75, 2.3),
                            ("KITCHEN", 6.2, 1.8), ("UTILITY", 8.2, 1.8),
                            ("CLOSET 1", 1.4, h + 0.4), ("CLOSET 2", 4.0, h + 0.4),
                            ("BEDROOM 1", 1.5, 6.3), ("BEDROOM 2", 4.5, 6.3),
                            ("LIVING", 7.5, 6.3)):
            s.name_room(label, q(u, v))
        s.text("FLAT %d" % n, q(1.25, 2.4), 0.25)

    n = 0
    for kind, bx in bays:
        if kind == "flat":
            for up in (False, True):
                n += 1
                flat(bx, up, n)
            continue
        # The core: stair, two lifts, duct, on the south; a store on the north.
        s.wall((bx + 3.0, y0), (bx + 3.0, y1), ti)
        s.wall((bx + 3.0, y1 - 2.2), (bx + core_w, y1 - 2.2), ti)
        s.wall((bx + 3.0, y1 - 4.4), (bx + core_w, y1 - 4.4), ti)
        s.wall((bx + 3.0, y1 - 5.4), (bx + core_w, y1 - 5.4), ti)
        s.door((bx + 3.0, y1 - 6.4), 90, 0.9, ti)
        s.name_room("METER ROOM", (bx + 4.5, y1 - 6.6))
        s.door((bx + 1.5, y1), 0, 1.0, tp, side=-1)
        s.name_room("STAIRCASE", (bx + 1.5, y1 - 1.2))
        s.opening("door", (bx + 4.5, y1), 0, 1.0, tp, side=-1, drawn=False)
        s.text("LIFT", (bx + 4.5, y1 - 1.1)), s.text("LIFT", (bx + 4.5, y1 - 3.3))
        s.text("DUCT", (bx + 4.5, y1 - 4.9))
        s.not_rooms += [((bx + 4.5, y1 - 1.1), "LIFT"), ((bx + 4.5, y1 - 3.3), "LIFT"),
                        ((bx + 4.5, y1 - 4.9), "DUCT")]
        s.opening("door", (bx + 3.0, y1 - 3.3), 90, 1.0, ti, drawn=False)
        for k in range(12):
            yy = y1 - 2.4 - 0.27 * k
            s.line((bx + 0.115, yy), (bx + 2.94, yy), "STAIR")
        s.door((bx + 3.0, y2), 0, 0.9, tp, side=1)
        s.name_room("STORE", (bx + 3.0, y2 + 4.0))
        s.window((bx + 3.0, y3), 0, 1.5, te)
    s.outline()
    s.text("FIRST FLOOR PLAN", (length / 2.0, -2.5), 0.45)
    return s


SHAPES = [apse, bulged, round_tower, curved_corridor, hexagon, bay_window, diagonals, courtyard,
          shafts, open_plan, stone, thin, cavity, plastered, insulated, poche, columns, balcony,
          full_sheet, one_layer_sheet, shopfront, curtain_wall, bare_glass, not_glass_walls,
          two_part_courtyard, lift_core, stilt_parking, great_hall, compound]


def main() -> None:
    for make in SHAPES:
        print("wrote", make().save())


if __name__ == "__main__":
    main()
