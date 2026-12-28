"""
ArchX3D — Plan outlines
=======================
The little plane geometry the shell's finishing needs: how far along a line
something changes, what is a hand's breadth to one side of it, a ring moved
outwards by the width of a band, and which part of one floor another covers.

Why it is written out
---------------------
Blender's Python has no polygon library, so whatever is known exactly is settled
by the reconstruction, which has one. What is here is for finishing: where
a skirting board stops, or which stretch of a balcony's edge is open. It asks
"what is there" along a line, which needs crossings and a point-in-polygon test
and nothing cleverer. Only :func:`region` overlays whole areas, and that goes to
Blender's own constrained triangulation, so it is the one function here that
does not run outside Blender.
"""

from __future__ import annotations

import math
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

XY = Tuple[float, float]
Ring = Sequence[Sequence[float]]

#: Points of an outline closer together than this are one, in metres. Room
#: outlines arrive with a corner written up to a dozen times over.
SAME = 1e-3

#: A corner sharper than this is cut off when a ring is moved, in multiples of
#: the distance it is moved.
MITRE_LIMIT = 3.0


def clean(ring: Ring) -> List[XY]:
    """A ring counter-clockwise, without repeated or needless points."""
    out: List[XY] = []
    for p in ring:
        q = (float(p[0]), float(p[1]))
        if not out or math.dist(q, out[-1]) > SAME:
            out.append(q)
    while len(out) > 1 and math.dist(out[0], out[-1]) <= SAME:
        out.pop()
    changed = True
    while changed and len(out) > 3:
        changed = False
        for k in range(len(out)):
            a, b, c = out[k - 1], out[k], out[(k + 1) % len(out)]
            base = math.dist(a, c)
            area = abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))
            # Off the line between its neighbours by less than a tenth of a
            # millimetre, or a spike that goes out and comes straight back.
            if base <= SAME or area / base < 1e-4:
                del out[k]
                changed = True
                break
    if len(out) < 3:
        return []
    return out if signed_area(out) >= 0 else out[::-1]


def signed_area(ring: Ring) -> float:
    return sum(ring[k - 1][0] * ring[k][1] - ring[k][0] * ring[k - 1][1]
               for k in range(len(ring))) / 2.0


def inside(p: XY, ring: Ring) -> bool:
    """Whether a point is inside a polygon."""
    x, y = p
    hit = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            hit = not hit
        j = i
    return hit


def within(ring: Ring) -> XY:
    """Some point well inside a polygon: its middle, when that is inside it."""
    tidy = clean(ring) or [(float(p[0]), float(p[1])) for p in ring]
    n = len(tidy)
    middle = (sum(p[0] for p in tidy) / n, sum(p[1] for p in tidy) / n)
    if inside(middle, tidy):
        return middle
    best, found = -1.0, middle
    for k in range(n):
        a, b, c = tidy[k - 1], tidy[k], tidy[(k + 1) % n]
        p = ((a[0] + b[0] + c[0]) / 3.0, (a[1] + b[1] + c[1]) / 3.0)
        if inside(p, tidy) and distance(p, tidy) > best:
            best, found = distance(p, tidy), p
    return found


def distance(p: XY, ring: Ring) -> float:
    """How far a point is from a ring's line, inside or out."""
    best = math.inf
    for k in range(len(ring)):
        a, b = ring[k - 1], ring[k]
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = dx * dx + dy * dy
        t = 0.0 if n < 1e-18 else max(0.0, min(1.0, ((p[0] - a[0]) * dx +
                                                    (p[1] - a[1]) * dy) / n))
        best = min(best, math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy))
    return best


class Areas:
    """Polygons, each with something to say about whoever is standing in it."""

    def __init__(self, items: Iterable[Tuple[Ring, object]] = ()):
        self.items: List[Tuple[Tuple[float, float, float, float], Ring, object]] = []
        for ring, tag in items:
            self.add(ring, tag)

    def add(self, ring: Ring, tag: object) -> None:
        if len(ring) >= 3:
            xs, ys = [p[0] for p in ring], [p[1] for p in ring]
            self.items.append(((min(xs), min(ys), max(xs), max(ys)), ring, tag))

    def at(self, p: XY) -> List[object]:
        """The tags of every polygon a point is in, in the order they were given."""
        x, y = p
        return [tag for (x0, y0, x1, y1), ring, tag in self.items
                if x0 <= x <= x1 and y0 <= y <= y1 and inside(p, ring)]

    def near(self, a: XY, b: XY, reach: float) -> "Areas":
        """Only the polygons within ``reach`` of a segment's own box."""
        x0, x1 = min(a[0], b[0]) - reach, max(a[0], b[0]) + reach
        y0, y1 = min(a[1], b[1]) - reach, max(a[1], b[1]) + reach
        out = Areas()
        out.items = [i for i in self.items
                     if i[0][0] <= x1 and i[0][2] >= x0 and i[0][1] <= y1 and i[0][3] >= y0]
        return out

    def crossings(self, a: XY, b: XY) -> List[float]:
        """How far along ``a``-``b`` a polygon's edge is crossed, in metres."""
        length = math.dist(a, b)
        if length < 1e-9:
            return []
        dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        out = []
        for _box, ring, _tag in self.items:
            for k in range(len(ring)):
                p, q = ring[k - 1], ring[k]
                vp = -(p[0] - a[0]) * dy + (p[1] - a[1]) * dx
                vq = -(q[0] - a[0]) * dy + (q[1] - a[1]) * dx
                if (vp > 0) == (vq > 0):
                    continue
                t = vp / (vp - vq)
                u = ((p[0] + (q[0] - p[0]) * t - a[0]) * dx +
                     (p[1] + (q[1] - p[1]) * t - a[1]) * dy)
                if 0.0 < u < length:
                    out.append(u)
        return out


def runs(length: float, cuts: Iterable[float], say: Callable[[float], object],
         least: float = 0.002) -> List[Tuple[float, float, object]]:
    """A line divided wherever ``say`` may change its answer: ``(from, to, answer)``.

    ``say`` is asked once in the middle of every piece, so it is exact as long as
    ``cuts`` holds every place it can change. Neighbours that agree are joined,
    and a piece too short to matter goes with the one before it.
    """
    marks = [0.0]
    for c in sorted(cuts):
        if c - marks[-1] > least and length - c > least:
            marks.append(c)
    marks.append(length)
    out: List[Tuple[float, float, object]] = []
    for u0, u1 in zip(marks, marks[1:]):
        answer = say((u0 + u1) / 2.0)
        if out and out[-1][2] == answer:
            out[-1] = (out[-1][0], u1, answer)
        else:
            out.append((u0, u1, answer))
    return out


def without(spans: Sequence[Tuple[float, float]],
            gaps: Iterable[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """Spans of a line with the gaps taken out of them."""
    out = list(spans)
    for g0, g1 in gaps:
        out = [part for a, b in out
               for part in ((a, min(b, g0)), (max(a, g1), b)) if part[1] - part[0] > 1e-6]
    return out


def grown(ring: Ring, by: float) -> List[XY]:
    """A counter-clockwise ring with every edge moved outwards by ``by``.

    Point for point, so the band between the two is one quadrilateral an edge. A
    corner too sharp to be mitred is cut short instead of running off.
    """
    n = len(ring)
    out: List[XY] = []
    for k in range(n):
        a, b, c = ring[k - 1], ring[k], ring[(k + 1) % n]
        d0, d1 = _unit(a, b), _unit(b, c)
        n0, n1 = (d0[1], -d0[0]), (d1[1], -d1[0])
        mx, my = n0[0] + n1[0], n0[1] + n1[1]
        size = mx * mx + my * my
        if size < 1e-6:                     # it turns straight back
            out.append((b[0] + n0[0] * by, b[1] + n0[1] * by))
            continue
        scale = min(2.0 / size, MITRE_LIMIT / math.sqrt(size)) * by
        out.append((b[0] + mx * scale, b[1] + my * scale))
    return out


def _unit(a: Sequence[float], b: Sequence[float]) -> XY:
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = math.hypot(dx, dy) or 1.0
    return dx / n, dy / n


# ---------------------------------------------------------------------------
# Whole areas (in Blender)
# ---------------------------------------------------------------------------

class Region:
    """An area as triangles, and the lines round it.

    ``edges`` run with the area on their left. ``loops`` are the same edges
    joined up, so outlines come counter-clockwise and holes clockwise.
    """

    def __init__(self, verts: Sequence[XY], tris: Sequence[Tuple[int, int, int]]):
        self.verts = list(verts)
        self.tris = list(tris)
        sides = {(t[k], t[(k + 1) % 3]) for t in self.tris for k in range(3)}
        self.edges = sorted((a, b) for a, b in sides if (b, a) not in sides)

    @property
    def area(self) -> float:
        return sum(signed_area([self.verts[i] for i in t]) for t in self.tris)

    def without_slivers(self, width: float) -> "Region":
        """The region less any separate piece narrower than ``width``.

        Narrow by its area over half its outline, which is a strip's width.
        """
        joined = {}

        def find(i: int) -> int:
            while joined.setdefault(i, i) != i:
                joined[i] = joined[joined[i]]
                i = joined[i]
            return i
        for a, b, c in self.tris:
            joined[find(a)] = find(b)
            joined[find(b)] = find(c)
        area: Dict[int, float] = {}
        around: Dict[int, float] = {}
        for t in self.tris:
            area[find(t[0])] = area.get(find(t[0]), 0.0) + \
                signed_area([self.verts[i] for i in t])
        for a, b in self.edges:
            around[find(a)] = around.get(find(a), 0.0) + math.dist(self.verts[a], self.verts[b])
        kept = [t for t in self.tris
                if 2.0 * area[find(t[0])] >= width * around[find(t[0])]]
        used = sorted({i for t in kept for i in t})
        number = {i: k for k, i in enumerate(used)}
        return Region([self.verts[i] for i in used],
                      [tuple(number[i] for i in t) for t in kept])

    def loops(self) -> List[List[XY]]:
        """The outlines, each point where the line really turns."""
        after: Dict[int, List[int]] = {}
        for a, b in self.edges:
            after.setdefault(a, []).append(b)
        out = []
        while after:
            first = min(after)
            chain, at = [first], first
            while at in after:
                nexts = after[at]
                if len(nexts) > 1 and len(chain) > 1:
                    # Two outlines touch here: keep to the one we came along.
                    back = _unit(self.verts[at], self.verts[chain[-2]])
                    nexts.sort(key=lambda j: _turn(back, _unit(self.verts[at], self.verts[j])),
                               reverse=True)
                to = nexts.pop(0)
                if not nexts:
                    del after[at]
                at = to
                if at == first:
                    break
                chain.append(at)
            loop = [self.verts[i] for i in chain]
            wound = signed_area(loop)
            tidy = clean(loop)
            if tidy:
                out.append(tidy if wound >= 0 else tidy[::-1])
        return out


def _turn(a: XY, b: XY) -> float:
    """The angle counter-clockwise from ``a`` to ``b``, 0 to 2 pi."""
    return math.atan2(a[0] * b[1] - a[1] * b[0], a[0] * b[0] + a[1] * b[1]) % (2 * math.pi)


def region(layers: Dict[str, Sequence[Ring]],
           keep: Callable[[frozenset], bool]) -> Optional[Region]:
    """The part of the plan where ``keep`` likes the layers that are there.

    ``layers`` are named sets of rings, which may overlap; ``keep`` is given the
    names of those covering a place. ``None`` when nothing is left. Needs
    ``mathutils``, so it runs only in Blender.
    """
    from mathutils import Vector
    from mathutils.geometry import delaunay_2d_cdt

    verts: List[object] = []
    faces: List[List[int]] = []
    names: List[str] = []
    index: Dict[Tuple[int, int], int] = {}
    x0 = y0 = None
    for name in sorted(layers):
        for ring in layers[name]:
            tidy = clean(ring)
            if not tidy:
                continue
            if x0 is None:
                x0, y0 = tidy[0]
            # About the origin: a sheet can be kilometres from its own. And to
            # a tenth of a millimetre, one point for each place: two storeys with
            # one outline are placed a rounding error apart, and the overlay then
            # loses track of which side of which line it is on.
            face: List[int] = []
            for x, y in tidy:
                key = (round((x - x0) * 1e4), round((y - y0) * 1e4))
                if key not in index:
                    index[key] = len(verts)
                    verts.append(Vector((key[0] / 1e4, key[1] / 1e4)))
                if not face or index[key] != face[-1]:
                    face.append(index[key])
            if len(set(face)) < 3:
                continue
            faces.append(face)
            names.append(name)
    if not faces:
        return None
    points, _edges, tris, _ov, _oe, origin = delaunay_2d_cdt(verts, [], faces, 0, 1e-4)
    kept = []
    for tri, source in zip(tris, origin):
        if len(tri) != 3 or not keep(frozenset(names[i] for i in source)):
            continue
        kept.append(tuple(tri))
    if not kept:
        return None
    used = sorted({i for t in kept for i in t})
    number = {i: k for k, i in enumerate(used)}
    out = Region([(points[i][0] + x0, points[i][1] + y0) for i in used],
                 [tuple(number[i] for i in t) for t in kept])
    if out.area < 0:
        out = Region(out.verts, [t[::-1] for t in out.tris])
    return out
