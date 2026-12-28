"""
Stairs: found from the risers drawn, and built between the storeys they join.

A stair in plan is a run of parallel lines, one for each riser, evenly spaced
by the going. That much is measured. A plan does not draw heights, but it often
writes them (``Riser - 0.125m``), and risers counted times riser written is the
height of the storey: usually the only place a floor plan gives it.

Two shapes are built, because each can be read without guessing where it goes:

* **straight** - one flight;
* **dog-leg** - two flights side by side, turning on a half landing against the
  wall that closes one end of the stairwell. They meet the landing together; at
  the other end one may start a step or two later, as an odd riser makes it.

Anything else drawn as a stair is reported and left out. So is one with nothing
above it to climb to: the top storey's plan shows the stair coming up from
below, which the storey below has built already.

What a plan leaves open is which way is up. The landing end is read from the
walls (a landing has a wall behind it, an entrance has a door or open floor).
Which flight is climbed first is taken from an ``UP`` written on one, and
otherwise assumed and recorded as assumed. It moves nothing in plan.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from . import classify as C
from .ir import Stair

XY = Tuple[float, float]
Segment = Tuple[XY, XY]

#: Going and riser of a stair a person can climb, in metres.
GOING = (0.20, 0.40)
RISER = (0.10, 0.23)
#: Clear width of a flight.
WIDTH = (0.55, 4.0)
#: Fewest risers in a flight. Two or three parallel lines are anything.
MIN_RISERS = 4
#: How far two risers of one flight may differ in length, end or spacing.
ALIGN = 0.02
#: Most risers one flight of a dog-leg may have over the other.
ODD_RISERS = 2
#: Widest well between the two flights of a dog-leg.
WELL = 1.2
#: How far past the last riser a landing's back wall may stand.
LANDING = (0.6, 3.0)
#: A slab edge this close to the stairwell's wall is taken to the wall.
SLIVER = 0.15
#: How far from a stair its note may be written.
NOTE_REACH = 2.5
#: Storey heights a written riser may add up to.
STOREY = (2.2, 6.0)

_RISER = re.compile(r"\bRISERS?\b\s*(?:HEIGHT)?\s*[-:=@]?\s*(\d*\.?\d+)\s*(MM|CM|M)?\b", re.I)
_UP = re.compile(r"^\W*UP\b", re.I)


@dataclass
class Flight:
    """Riser lines in order, in the frame of the stair: ``u`` along, ``v`` across."""

    us: List[float]
    v0: float
    v1: float
    ids: List[str]

    @property
    def going(self) -> float:
        return (self.us[-1] - self.us[0]) / (len(self.us) - 1)


@dataclass
class Run:
    """One stair as drawn, before it is known what it climbs to."""

    axis: XY                    # unit vector along the going
    flights: List[Flight]
    riser: Optional[float] = None
    note: str = ""
    up: Optional[int] = None    # which flight an UP is written on
    up_at: Optional[float] = None

    @property
    def risers(self) -> int:
        return sum(len(f.us) for f in self.flights)

    @property
    def rise(self) -> Optional[float]:
        return round(self.risers * self.riser, 4) if self.riser else None

    def place(self, u: float, v: float) -> XY:
        (x, y) = self.axis
        return (round(u * x - v * y, 5), round(u * y + v * x, 5))

    def local(self, p: XY) -> XY:
        (x, y) = self.axis
        return (p[0] * x + p[1] * y, -p[0] * y + p[1] * x)

    def rect(self, u0: float, u1: float, v0: float, v1: float) -> List[XY]:
        return [self.place(u0, v0), self.place(u1, v0),
                self.place(u1, v1), self.place(u0, v1)]

    @property
    def box(self) -> Tuple[float, float, float, float]:
        return (min(f.us[0] for f in self.flights), max(f.us[-1] for f in self.flights),
                min(f.v0 for f in self.flights), max(f.v1 for f in self.flights))


# ---------------------------------------------------------------------------
# Reading them from the drawing
# ---------------------------------------------------------------------------

def _flights(segments: Sequence[Tuple[Segment, str]], axis: XY) -> List[Flight]:
    """Evenly spaced risers square to ``axis``, lying one behind another."""
    x, y = axis
    rows: Dict[Tuple[int, int], List[Tuple[float, float, float, str]]] = defaultdict(list)
    for (a, b), pid in segments:
        va, vb = sorted((-a[0] * y + a[1] * x, -b[0] * y + b[1] * x))
        u = ((a[0] + b[0]) * x + (a[1] + b[1]) * y) / 2.0
        rows[(round(va / (2 * ALIGN)), round(vb / (2 * ALIGN)))].append((u, va, vb, pid))
    # A riser on the edge of two bins would be split from its flight.
    columns: List[List[Tuple[float, float, float, str]]] = []
    for row in sorted(rows.values(), key=len, reverse=True):
        home = next((c for c in columns if abs(c[0][1] - row[0][1]) <= ALIGN
                     and abs(c[0][2] - row[0][2]) <= ALIGN), None)
        (home.extend if home is not None else lambda r: columns.append(list(r)))(row)

    out: List[Flight] = []
    for column in columns:
        column.sort()
        lines = [column[0]]
        for line in column[1:]:
            if line[0] - lines[-1][0] > 1e-3:       # the same line drawn twice
                lines.append(line)
        start = 0
        for n in range(1, len(lines) + 1):
            if n < len(lines):
                gap = lines[n][0] - lines[n - 1][0]
                first = lines[start + 1][0] - lines[start][0]
                if GOING[0] <= gap <= GOING[1] and abs(gap - first) <= ALIGN:
                    continue
            if n - start >= MIN_RISERS:
                part = lines[start:n]
                out.append(Flight([p[0] for p in part], part[0][1], part[0][2],
                                  [p[3] for p in part]))
            start = n
    return out


def find(cad) -> Tuple[List[Run], int]:
    """Every stair that can be read, and how many flights could not be placed."""
    by_angle: Dict[int, List[Tuple[Segment, str]]] = defaultdict(list)
    for p in cad.prims:
        if p.role != C.STAIR:
            continue
        for a, b in p.segments:
            if WIDTH[0] <= math.dist(a, b) <= WIDTH[1]:
                angle = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0
                by_angle[round(angle) % 180].append(((a, b), p.id))

    runs: List[Run] = []
    odd = 0
    for segments in by_angle.values():
        if len(segments) < MIN_RISERS:
            continue
        (a, b), _pid = segments[0]
        d = math.dist(a, b)
        axis = ((b[1] - a[1]) / d, -(b[0] - a[0]) / d)
        if axis[0] < -1e-9 or (abs(axis[0]) <= 1e-9 and axis[1] < 0):
            axis = (-axis[0], -axis[1])
        flights = _flights(segments, axis)
        near: List[List[Flight]] = []
        for f in sorted(flights, key=lambda f: f.v0):
            group = next((g for g in near if any(_beside(f, o) for o in g)), None)
            group.append(f) if group is not None else near.append([f])
        for group in near:
            if len(group) == 1 or (len(group) == 2 and _level_ends(group)):
                runs.append(Run(axis, group))
            else:
                odd += len(group)
    for run in runs:
        _annotate(run, cad.labels)
    return runs, odd


def _level_ends(pair: Sequence[Flight]) -> List[int]:
    """The ends (1 far, -1 near) at which two flights could share a landing."""
    a, b = pair
    if max(a.v0, b.v0) < min(a.v1, b.v1) or abs(len(a.us) - len(b.us)) > ODD_RISERS:
        return []
    return [e for e, x, y in ((1, a.us[-1], b.us[-1]), (-1, a.us[0], b.us[0]))
            if abs(x - y) <= ALIGN]


def _beside(a: Flight, b: Flight) -> bool:
    """Whether two flights are parts of one stair."""
    across = max(a.v0, b.v0) - min(a.v1, b.v1)
    along = max(a.us[0], b.us[0]) - min(a.us[-1], b.us[-1])
    return (across <= WELL and along < 0.0) or (across < 0.0 and along <= LANDING[1])


def _annotate(run: Run, labels: Sequence) -> None:
    """The riser written beside a stair, and the flight marked ``UP``."""
    u0, u1, v0, v1 = run.box
    best = NOTE_REACH
    for t in labels:
        u, v = run.local(t.point)
        away = math.hypot(max(u0 - u, u - u1, 0.0), max(v0 - v, v - v1, 0.0))
        m = _RISER.search(t.text)
        if m and away <= best:
            value = float(m.group(1))
            unit = (m.group(2) or "").upper()
            scale = {"MM": 0.001, "CM": 0.01, "M": 1.0}.get(
                unit, 0.001 if value >= 50 else 1.0)
            if RISER[0] <= value * scale <= RISER[1]:
                run.riser, run.note, best = round(value * scale, 5), m.group(0).strip(), away
        if _UP.match(t.text) and len(t.text) <= 12:
            for n, f in enumerate(run.flights):
                if f.v0 <= v <= f.v1 and u0 - 1.0 <= u <= u1 + 1.0:
                    run.up, run.up_at = n, u


def rises(runs: Sequence[Run], structures: Sequence) -> Dict[str, Tuple[float, str]]:
    """Storey height by structure, where its stairs' own figures give one.

    Every stair on the plan has to agree: two that do not are not both flights
    from this floor to the next.
    """
    found: Dict[str, List[Run]] = defaultdict(list)
    for run in runs:
        s = _home(run, structures)
        if s is not None and run.rise and STOREY[0] <= run.rise <= STOREY[1]:
            found[s.id].append(run)
    out: Dict[str, Tuple[float, str]] = {}
    for sid, own in found.items():
        if max(r.rise for r in own) - min(r.rise for r in own) <= 0.01:
            out[sid] = (own[0].rise, "%d risers drawn, written %r"
                        % (own[0].risers, own[0].note))
    return out


def wells(runs: Sequence[Run], structures: Sequence
          ) -> Dict[str, List[Tuple[float, float, float, float]]]:
    """Where each structure's stairs are drawn, as boxes on the sheet."""
    out: Dict[str, List[Tuple[float, float, float, float]]] = defaultdict(list)
    for run in runs:
        s = _home(run, structures)
        if s is not None:
            u0, u1, v0, v1 = run.box
            pts = run.rect(u0, u1, v0, v1)
            out[s.id].append((min(p[0] for p in pts), min(p[1] for p in pts),
                              max(p[0] for p in pts), max(p[1] for p in pts)))
    return dict(out)


def _home(run: Run, structures: Sequence):
    u0, u1, v0, v1 = run.box
    x, y = run.place((u0 + u1) / 2, (v0 + v1) / 2)
    from shapely.geometry import Point
    at = Point(x, y)
    return next((s for s in structures if s.region is not None and
                 (s.region.covers(at) or any(
                     _ring(r.polygon).covers(at)
                     for r in list(s.rooms) + list(getattr(s, "spaces", None) or ())))),
                None)


def _ring(points, holes=()):
    from shapely.geometry import Polygon
    p = Polygon(points, holes)
    return p if p.is_valid else p.buffer(0)


# ---------------------------------------------------------------------------
# Building them between two storeys
# ---------------------------------------------------------------------------

def _closed_at(run: Run, level, end: int) -> Optional[float]:
    """Distance to an unbroken wall across the stairwell past one end, if any."""
    u0, u1, v0, v1 = run.box
    edge = u1 if end > 0 else u0
    cover: Dict[float, float] = defaultdict(float)
    for w in level.walls:
        (ua, va), (ub, vb) = run.local(w.start), run.local(w.end)
        if abs(ua - ub) > 0.05:
            continue
        away = (ua - edge) * end - w.thickness / 2.0
        if not LANDING[0] <= away <= LANDING[1]:
            continue
        lo, hi = max(min(va, vb), v0), min(max(va, vb), v1)
        if hi - lo <= 0.0:
            continue
        for o in level.openings:
            if o.wall_id == w.id and o.classification != "window":
                _u, v = run.local(o.position)
                if v0 < v < v1:
                    return None         # that is the way in
        cover[round(away, 2)] += hi - lo
    for away in sorted(cover):
        if cover[away] >= 0.8 * (v1 - v0):
            return away
    return None


def _to_walls(run: Run, level, box) -> Tuple[float, float]:
    """The stairwell's sides, taken out to walls standing against the flights."""
    u0, u1, v0, v1 = box
    lo, hi = v0, v1
    for w in level.walls:
        (ua, va), (ub, vb) = run.local(w.start), run.local(w.end)
        if abs(va - vb) > 0.05 or min(max(ua, ub), u1) - max(min(ua, ub), u0) < 0.5 * (u1 - u0):
            continue
        near, far = va + w.thickness / 2.0, va - w.thickness / 2.0
        if 0.0 < v0 - near <= SLIVER:
            lo = near
        if 0.0 < far - v1 <= SLIVER:
            hi = far
    return lo, hi


def _build(run: Run, sid: str, lower, upper, review: List[dict]) -> Optional[Stair]:
    height = upper.elevation - lower.elevation
    riser = height / run.risers
    if not RISER[0] <= riser <= RISER[1]:
        review.append(_left_out(
            lower, "its %d risers would each be %.0f mm over a %.2f m storey"
            % (run.risers, riser * 1000, height)))
        return None

    u0, u1, v0, v1 = run.box
    ends = {e: _closed_at(run, lower, e) for e in (1, -1)}
    evidence: List[str] = []
    direction = "layout"
    depth = 0.0
    if len(run.flights) == 2:
        closed = [e for e in _level_ends(run.flights) if ends[e] is not None]
        if not closed:
            review.append(_left_out(lower, "no wall closes the end its flights meet at, "
                                           "for a landing to stand on"))
            return None
        top = min(closed, key=lambda e: ends[e])
        depth = ends[top]
        evidence.append("half landing %.2f m deep, to the wall behind it" % depth)
        if len(closed) == 2:
            direction = "assumed"
        first = run.up
        if first is None:
            # Keep to the left going up, as people pass each other.
            direction = "assumed"
            first = 1 if top > 0 else 0
            evidence.append("which flight is climbed first is assumed")
        else:
            direction = "drawn"
        order = [run.flights[first], run.flights[1 - first]]
    else:
        order = list(run.flights)
        if run.up_at is not None:
            # UP is written where the climb begins.
            top = 1 if run.up_at < (u0 + u1) / 2 else -1
            direction = "drawn"
        else:
            closed = [e for e in ends if ends[e] is not None]
            top = -closed[0] if len(closed) == 1 else 1
            direction = "assumed"
            evidence.append("which end is the bottom is assumed")

    steps: List[dict] = []

    def climb(f: Flight, way: int, base: int) -> None:
        us = f.us if way > 0 else f.us[::-1]
        for i in range(len(us) - 1):
            a, b = sorted((us[i], us[i + 1]))
            steps.append({"polygon": run.rect(a, b, f.v0, f.v1),
                          "top": round((base + i + 1) * riser, 5), "landing": False})

    edge = u1 if top > 0 else u0
    lo, hi = _to_walls(run, lower, run.box)
    a, b = sorted((edge, edge + top * depth))
    climb(order[0], top, 0)
    if len(order) == 2:
        n = len(order[0].us)
        steps.append({"polygon": run.rect(a, b, lo, hi), "top": round(n * riser, 5),
                      "landing": True})
        climb(order[1], -top, n)
    return Stair(
        id=sid, kind="dog-leg" if len(order) == 2 else "straight",
        level_id=lower.id, to_level_id=upper.id, risers=run.risers, riser=round(riser, 5),
        going=round(run.flights[0].going, 4), width=round(order[0].v1 - order[0].v0, 4),
        rise=round(height, 4), steps=steps, void=_void(run, top, edge + top * depth, lo, hi),
        direction_source=direction,
        riser_source="written" if run.riser and abs(run.riser - riser) < 0.002 else "storey height",
        source_ids=[i for f in run.flights for i in f.ids], evidence=evidence)


def _void(run: Run, top: int, far: float, lo: float, hi: float) -> List[XY]:
    """The outline of the opening above: flights, well and landing.

    Where one flight begins later than the other, the floor above comes out to
    meet it, so the opening is stepped there rather than a rectangle.
    """
    sides = sorted(run.flights, key=lambda f: f.v0)
    near = [f.us[0] if top > 0 else f.us[-1] for f in sides]
    if len(sides) == 1:
        pts = [(far, lo), (near[0], lo), (near[0], hi), (far, hi)]
    else:
        (a, b), well = sides, (min(near) if top > 0 else max(near))
        pts = [(far, lo), (near[0], lo), (near[0], a.v1), (well, a.v1),
               (well, b.v0), (near[1], b.v0), (near[1], hi), (far, hi)]
    out: List[XY] = []
    for n, p in enumerate(pts):
        before, after = pts[n - 1], pts[(n + 1) % len(pts)]
        turn = (p[0] - before[0]) * (after[1] - p[1]) - (p[1] - before[1]) * (after[0] - p[0])
        if abs(turn) > 1e-9:            # a corner, not a point along an edge
            out.append(run.place(*p))
    return out


def _left_out(level, why: str) -> dict:
    return {"code": "STAIR_NOT_BUILT",
            "message": "a stair on %s was left out: %s" % (level.name, why),
            "structures": [level.stats.get("structure")]}


def settle(buildings: Sequence, runs: Sequence[Run], structures: Sequence, odd: int,
           review: List[dict]) -> None:
    """Build each stair to the storey above and open the floor it comes up through."""
    from shapely.geometry import Point

    if odd:
        review.append({"code": "STAIR_NOT_BUILT", "structures": [],
                       "message": "%d flight(s) of stairs turn in a way that is not read yet; "
                                  "they were left out" % odd})
    at: Dict[str, List[Run]] = defaultdict(list)
    for run in runs:
        s = _home(run, structures)
        if s is not None:
            at[s.id].append(run)
    made = 0
    said: set = set()

    def report(level, found: List[dict]) -> None:
        """Once for a plan, however many storeys repeat it."""
        for item in found:
            key = (level.repeats or level.id, item["message"].split(": ", 1)[-1])
            if key not in said:
                said.add(key)
                review.append(item)
    for b in buildings:
        levels = sorted(b.levels, key=lambda l: l.index)
        for n, level in enumerate(levels):
            own = at.get(level.stats.get("structure"), [])
            if n + 1 == len(levels):
                if own and len(levels) == 1:
                    review.append(_left_out(level, "there is no floor above for it to reach"))
                continue
            above = levels[n + 1]
            dx = level.placement[0] - above.placement[0]
            dy = level.placement[1] - above.placement[1]
            cover = [_ring(p) for p in above.footprint_parts]
            for run in own:
                refused: List[dict] = []
                stair = _build(run, "st%d" % (made + 1), level, above, refused)
                if stair is None:
                    report(level, refused)
                    continue
                shifted = [(round(x + dx, 5), round(y + dy, 5)) for x, y in stair.void]
                if not any(p.buffer(0.05).covers(Point(q)) for p in cover for q in shifted):
                    report(level, [_left_out(level, "%s does not reach over it" % above.name)])
                    continue
                made += 1
                level.stairs.append(stair)
                _open(level.ceiling_cuts, level, stair.void, ceiling=True)
                _open(above.floor_cuts, above, shifted, ceiling=False)


def _holes_by_part(parts: Sequence, holes: Sequence) -> List[list]:
    """The courtyards of each part of an envelope, whichever part they are in.

    A hole is in the smallest part that contains it: a pavilion standing in a
    courtyard is a part of its own inside another part's outline.
    """
    out: List[list] = [[] for _ in parts]
    shapes = [_ring(p) for p in parts]
    for hole in holes:
        inside = _ring(hole)
        at = inside.representative_point()
        home = min((n for n, s in enumerate(shapes)
                    if s.covers(at) and s.area > inside.area),
                   key=lambda n: shapes[n].area, default=None)
        if home is not None:
            out[home].append(hole)
    return out


def _open(cuts: Dict[str, List[dict]], level, void: Sequence[XY], *, ceiling: bool) -> None:
    """Cut a stairwell out of one storey's slabs.

    Worked out here because Blender's Python has no polygon library. ``cuts``
    holds only what changes, by room id or ``part:<n>`` for the envelope slab,
    as the pieces that are left.
    """
    hole = _ring(void)
    slabs = {r.id: _ring(r.polygon, r.holes) for r in level.rooms}
    if not ceiling:
        for n, holes in enumerate(_holes_by_part(level.footprint_parts, level.footprint_holes)):
            slabs["part:%d" % n] = _ring(level.footprint_parts[n], holes)
    for key, slab in slabs.items():
        if key in cuts:
            from shapely.ops import unary_union
            slab = unary_union([_ring(c["outer"], c["holes"]) for c in cuts[key]])
        if slab.intersection(hole).area < 1e-4:
            continue
        left = slab.difference(hole)
        cuts[key] = [{"outer": _open_ring(p.exterior), "holes": [_open_ring(h) for h in p.interiors]}
                     for p in getattr(left, "geoms", [left])
                     if p.geom_type == "Polygon" and p.area > 1e-4]


def in_room(room, level, below=None) -> Tuple[List[List[XY]], List[List[XY]]]:
    """What stairs take of a room: floor to keep clear, and ceiling left open.

    The floor is taken by a stair standing on it and by the well of one coming
    up through it from the storey below.
    """
    own = [s.void for s in level.stairs]
    up: List[List[XY]] = []
    if below is not None:
        dx = below.placement[0] - level.placement[0]
        dy = below.placement[1] - level.placement[1]
        up = [[(x + dx, y + dy) for x, y in s.void] for s in below.stairs
              if s.to_level_id == level.id]
    shape = _ring(room.polygon, room.holes)

    def inside(rings):
        return [[(round(x, 4), round(y, 4)) for x, y in r] for r in rings
                if _ring(r).intersection(shape).area > 1e-4]
    return inside(own + up), inside(own)


def _open_ring(ring) -> List[XY]:
    return [(round(x, 5), round(y, 5)) for x, y in list(ring.coords)[:-1]]
