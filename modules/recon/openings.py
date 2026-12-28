"""
ArchX3D — Doors, windows and the holes they make in walls
=========================================================
Finds openings from CAD evidence, and — just as importantly — tells the wall
builder where a wall continues *through* a gap in its line work.

The circular problem, and how it is broken
------------------------------------------
A wall's line work stops at every door and window: that is what an opening is
on a plan. So the wall faces arrive already cut into pieces, and a naive
reconstruction produces a dozen short walls per elevation with holes between
them where the doors were. No room then closes, because the enclosing loop is
broken everywhere there is a door. But you cannot find openings from the
walls, because the walls are what you are trying to build.

The way out is that openings are drawn *positively*, not as absence:

* a **header** or lintel — a rectangle exactly as thick as its wall and as
  long as the opening it spans (``A-HEADER``, ``R-BEAM``, ``S-LINTEL``)
* an **opening band** on an openings layer, the same rectangle by another name
* a **door swing arc**, whose radius is the door width and whose centre is the
  hinge
* **glazing lines** — the two or three parallel lines drawn across a window
* a **door or window block**, placed at the opening

Every one of these is evidence that exists independently of the walls. So this
module runs *first*, on the drawing alone, and hands the wall builder a set of
bridges: places where a gap in the line work is a hole in a wall rather than
the end of one. The walls then come back complete, and the same evidence is
matched onto them to become :class:`~modules.recon.ir.Opening` records.

Anything left over — a gap with no positive evidence at all — is only taken as
an opening when both sides of it are unambiguously the same wall and the gap
is a plausible opening width. That is the weakest rule here and it is applied
last, with a confidence to match.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import classify as C
from .ir import Opening, Wall
from .read import Arc, CadDrawing, Prim

try:        # imported as ``recon`` by the pipeline, ``modules.recon`` elsewhere
    from cad.blocks import door_operation
except ImportError:
    from modules.cad.blocks import door_operation

XY = Tuple[float, float]

#: An opening is at least this wide and at most this wide, in metres. The top
#: end has to admit a 16 ft garage door and a wide sliding wall.
WIDTH_BAND = (0.35, 7.0)

#: A band of geometry this thin, in metres, is a wall-thickness band — a
#: header, a lintel or an opening marker — rather than a room-sized shape.
BAND_THICKNESS_BAND = (0.04, 0.70)

#: How far an opening's centre may sit from a wall centreline and still be
#: hosted by it, as a multiple of the wall's thickness.
HOST_DISTANCE_RATIO = 1.35

#: An opening whose depth is drawn must touch the wall that hosts it, to
#: within this, in metres. The band across a doorway is the wall's own
#: thickness, so a band standing clear beside a wall is in some other wall.
HOST_CONTACT_TOL = 0.02

#: An opening must be parallel to its host wall within this angle, in degrees.
HOST_ANGLE_TOL = 8.0

#: A door symbol's bridge reaches this far into its wall from the chord — the
#: thickest wall the wall stage accepts, with a little over — and this far
#: behind it, in metres, for symbols hinged on the centreline.
BRIDGE_REACH = 0.66
BRIDGE_BACK = 0.3

#: Conventional heights, in metres. Used only as defaults: an opening's
#: elevation is not present in a plan view, and inventing a per-opening value
#: would be a fabrication, whereas the conventions are what the building code
#: assumes when the drawing is silent.
DOOR_HEIGHT = 2.032           # 6'-8"
GARAGE_HEIGHT = 2.134         # 7'-0"
WINDOW_HEAD = 2.032
WINDOW_SILL = 0.914           # 3'-0"
CASED_HEIGHT = 2.134

#: A door this wide is a garage door rather than a patio slider, in metres.
GARAGE_MIN_WIDTH = 2.6


# ---------------------------------------------------------------------------
# Evidence
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Swing:
    """One drawn door swing, in plan coordinates.

    Kept as points rather than as "left" or "right" until the opening has its
    final wall. Handedness is relative to a wall's direction, and between the
    symbol and the finished opening a wall may be merged, turned round or
    exchanged for another; the hinge is where it was drawn throughout.
    """

    id: str                       # the arc it was read from
    hinge: XY
    shut: XY                      # where the leaf's free edge is when closed
    middle: XY                    # a point half way round the swing
    width: float                  # leaf width: the arc's radius
    sweep: float                  # degrees the leaf turns through
    role: str = ""                # the arc's own classification

    @classmethod
    def of(cls, arc: Arc, shut_at_start: bool) -> "Swing":
        return cls(id=arc.id, hinge=arc.centre,
                   shut=arc.start_point if shut_at_start else arc.end_point,
                   middle=arc.point_at(arc.start_deg + arc.sweep_deg / 2.0),
                   width=arc.end_radii[0 if shut_at_start else 1],
                   sweep=arc.sweep_deg, role=arc.role)


@dataclass
class Evidence:
    """One piece of positive evidence that an opening exists somewhere.

    ``centre``/``angle``/``width``/``band`` describe the rectangle it occupies:
    ``width`` along the wall, ``band`` across it. Two pieces of evidence in the
    same place (a header *and* a swing arc) are merged, and their kinds vote.
    """

    id: str
    centre: XY
    angle: float                  # degrees, along the opening
    width: float
    band: float
    kind: str                     # door | window | garage | cased | unknown
    confidence: float
    source: str
    layer: str = ""
    source_ids: List[str] = field(default_factory=list)
    swing: Optional[str] = None
    #: Evidence from one symbol that offers two mutually exclusive readings
    #: shares a group; at most one member of a group becomes an opening.
    group: str = ""
    #: Unit vector across the opening towards the wall body, when the symbol
    #: says which side that is: a door leaf swings out of its wall, so the
    #: wall lies on the side away from the leaf.
    wall_side: Optional[XY] = None
    #: The drawn swings this evidence rests on: one per leaf, or several where
    #: the drawing repeats a symbol.
    swings: List[Swing] = field(default_factory=list)
    #: Layer and block names the evidence was drawn under, for the few words
    #: that say how a door operates.
    names: List[str] = field(default_factory=list)

    @property
    def direction(self) -> XY:
        r = math.radians(self.angle)
        return (math.cos(r), math.sin(r))

    def span(self) -> Tuple[XY, XY]:
        d = self.direction
        h = self.width / 2.0
        return ((self.centre[0] - d[0] * h, self.centre[1] - d[1] * h),
                (self.centre[0] + d[0] * h, self.centre[1] + d[1] * h))

    @property
    def band_measured(self) -> bool:
        """Whether ``band`` was read off the drawing across the wall.

        A header, a glazing band and a jamb mark are as deep as their wall. A
        swing says nothing about depth and its band is a nominal value.
        """
        return any(s == "jambs" or s.startswith("band:")
                   for s in self.source.split("+"))

    @property
    def bridge_band(self) -> float:
        """Perpendicular reach when used to join a wall's line work.

        A swing arc's chord lies along one face of its wall, not down the
        middle, and its own band is nominal. Bridging with that nominal value
        reaches one face and not the other, so the wall is joined on one side
        and split on the other. Widening to a generous wall thickness costs
        nothing — a bridge only permits joining runs that are already
        collinear and already have a gap — and is what lets a door in a
        230 mm wall bridge both of its faces.
        """
        return max(self.band, 0.55)

    def bridge_box(self, pad: float = 0.0):
        """The region this evidence lets the wall builder join across.

        A door symbol is hinged on one face of its wall, so a band centred on
        its chord reaches the far face only of a thin wall; a 417 mm cavity
        wall stayed split on one side and the house never closed. When the
        symbol says where the wall is, the region runs from a little behind
        the chord to the far face of the thickest wall, on that side only.
        """
        if self.wall_side is None:
            return self.box(pad, band=self.bridge_band)
        from shapely.geometry import Polygon
        d = self.direction
        s = self.wall_side
        hw = self.width / 2.0 + pad
        back, reach = BRIDGE_BACK + pad, BRIDGE_REACH + pad
        c = self.centre
        corners = []
        for u, v in ((hw, -back), (-hw, -back), (-hw, reach), (hw, reach)):
            corners.append((c[0] + d[0] * u + s[0] * v, c[1] + d[1] * u + s[1] * v))
        return Polygon(corners)

    def box(self, pad: float = 0.0, band: Optional[float] = None):
        from shapely.geometry import Polygon
        d = self.direction
        n = (-d[1], d[0])
        hw = self.width / 2.0 + pad
        hb = (self.band if band is None else band) / 2.0 + pad
        return Polygon([
            (self.centre[0] + d[0] * hw + n[0] * hb, self.centre[1] + d[1] * hw + n[1] * hb),
            (self.centre[0] - d[0] * hw + n[0] * hb, self.centre[1] - d[1] * hw + n[1] * hb),
            (self.centre[0] - d[0] * hw - n[0] * hb, self.centre[1] - d[1] * hw - n[1] * hb),
            (self.centre[0] + d[0] * hw - n[0] * hb, self.centre[1] + d[1] * hw - n[1] * hb),
        ])


def _oriented_box(points: Sequence[XY]) -> Optional[Tuple[XY, float, float, float]]:
    """Minimum-area rectangle of a point set: (centre, angle, long, short).

    Used rather than an axis-aligned box so an opening in a wall running at
    23 degrees is measured along the wall instead of across the page.
    """
    from shapely.geometry import MultiPoint
    try:
        rect = MultiPoint([(float(x), float(y)) for x, y in points]) \
            .minimum_rotated_rectangle
    except Exception:
        return None
    coords = list(getattr(getattr(rect, "exterior", None), "coords", []) or [])
    if len(coords) < 5:
        return None
    p0, p1, p2 = coords[0], coords[1], coords[2]
    e1 = math.dist(p0, p1)
    e2 = math.dist(p1, p2)
    if e1 >= e2:
        long_, short, a, b = e1, e2, p0, p1
    else:
        long_, short, a, b = e2, e1, p1, p2
    angle = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0
    c = rect.centroid
    return ((c.x, c.y), angle, long_, short)


#: Opening geometry closer together than this is one symbol, in metres. A
#: window's two or three glazing lines are a few tens of millimetres apart; the
#: next window along is at least a pier away.
CLUSTER_GAP = 0.32


def _prim_axis(p: Prim) -> Optional[float]:
    """The direction a primitive runs in, degrees in [0, 180), if it has one."""
    if len(p.points) == 2 and not p.closed:
        (x0, y0), (x1, y1) = p.points
        if math.dist((x0, y0), (x1, y1)) < 1e-9:
            return None
        return math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180.0
    box = _oriented_box(p.points) if len(p.points) >= 3 else None
    if box is None or box[2] < 1.5 * max(box[3], 1e-9):
        return None
    return box[1]


def _cluster_by_proximity(prims: Sequence[Prim], gap: float) -> List[List[Prim]]:
    """Group primitives that are genuinely close and run the same way.

    Distance is measured between the geometries themselves. Bounding boxes
    were used before, and on a plan drawn at 30 degrees a thin diagonal
    window's box is big enough to reach the windows on the next wall and
    round the corner — seven windows fused into one square and none of them
    was read. Two marks that clearly run in different directions are never
    one symbol either: a corner has a window on each wall, not one window.
    """
    if not prims:
        return []
    from shapely.geometry import LineString, Point, Polygon
    from shapely.strtree import STRtree

    geoms = []
    for p in prims:
        if len(p.points) == 1:
            geoms.append(Point(p.points[0]))
        elif p.closed and len(p.points) >= 3:
            poly = Polygon(p.points)
            geoms.append(poly if poly.is_valid else LineString(p.points + [p.points[0]]))
        else:
            geoms.append(LineString(p.points))
    axes = [_prim_axis(p) for p in prims]
    parent = list(range(len(prims)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    tree = STRtree(geoms)
    for i, g in enumerate(geoms):
        for j in tree.query(g.buffer(gap)):
            j = int(j)
            if j <= i:
                continue
            a, b = axes[i], axes[j]
            if a is not None and b is not None and \
                    20.0 < abs(((a - b) % 180)) < 160.0:
                # Allow the jamb line across the end of a glazing band: it is
                # no longer than the wall is thick and meets the band, rather
                # than running beside it. Bounding it by the cluster gap left
                # the jambs of a 417 mm wall to pair with each other across
                # every pier, as a window the width of the wall.
                short = min(prims[i].length, prims[j].length)
                if short > max(gap, BAND_THICKNESS_BAND[1]):
                    continue
            if g.distance(geoms[j]) <= gap:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj
    groups: Dict[int, List[Prim]] = {}
    for i, p in enumerate(prims):
        groups.setdefault(find(i), []).append(p)
    return list(groups.values())


def _band_evidence(drawing: CadDrawing, skip: Optional[set] = None) -> List[Evidence]:
    """Openings as thin rectangles that span a wall.

    Clusters before measuring, because the same opening is drawn three
    different ways depending on the office. A header is one closed rectangle.
    A window is commonly two or three parallel glazing lines with a jamb line
    at each end — no rectangle anywhere, but the *group* of them is exactly
    the rectangle. Measuring per entity finds the first and misses the second
    entirely, which is how a plan with 24 windows yielded no window evidence
    and then failed to close a single room.
    """
    out: List[Evidence] = []
    roles = (C.STRUCTURE_ABOVE, C.OPENING, C.DOOR, C.WINDOW)
    lo_w, hi_w = WIDTH_BAND
    lo_b, hi_b = BAND_THICKNESS_BAND

    by_role: Dict[str, List[Prim]] = {}
    for p in drawing.prims:
        # A door symbol's leaf lies right beside the header band of the same
        # door. Clustered together they make a square, which reads as a
        # symbol rather than a span, and the band is lost. The leaf has
        # already said what it has to say as part of its symbol.
        if skip and p.id in skip:
            continue
        if p.role in roles and len(p.points) >= 2 and p.dxftype != "ARC":
            by_role.setdefault(p.role, []).extend(
                _legs(p) if p.role == C.WINDOW else [p])

    def read(group: List[Prim], role: str) -> bool:
        box = _oriented_box([q for p in group for q in p.points])
        if box is None:
            return False
        centre, angle, long_, short = box
        pane = _pane_axis(group, box)
        if pane == "across":
            # Narrower than its wall is thick: it runs the way its glass
            # does, not the way its outline is longer.
            angle, long_, short = (angle + 90.0) % 180.0, short, long_
        if not (lo_w <= long_ <= hi_w) or not (lo_b <= short <= (DEEP_FRAME if pane else hi_b)):
            return False
        if short > long_ * 0.85 and not pane:
            return False        # a square is a symbol, not a span
        if role == C.DOOR and short < MIN_DOOR_BAND:
            return False        # a drawn door leaf, which says nothing about where the hole is
        first = group[0]
        kind, conf = _kind_from_names(first.layer, first.block, role)
        out.append(Evidence(
            id="e_%s" % first.id, centre=centre, angle=angle, width=long_,
            band=short, kind=kind, confidence=conf,
            source="band:%s" % role, layer=first.layer,
            source_ids=sorted(p.id for p in group), names=_names_of(group),
        ))
        return True

    for role, prims in by_role.items():
        for group in _cluster_by_proximity(prims, CLUSTER_GAP):
            got = [read(sub, role) for leaf in _split_leaves(group) for sub in _split_along(leaf)]
            if not any(got):
                for wing in _corner_wings(group):
                    for sub in _split_along(wing):
                        read(sub, role)
    return out


#: A leg of a pane that turns a corner is at least this long, in metres.
CORNER_LEG = 0.4


def _legs(p: Prim) -> List[Prim]:
    """A pane drawn as one line round a corner, as the two it stands for.

    A corner window has glass in two walls. Drawn in separate lines it reads as
    two windows; drawn as one L-shaped polyline it measured as a square, which is
    no opening, and with neither window the room behind it never closed.
    """
    pts = p.points
    if p.closed or len(pts) < 3 or p.block:
        return [p]
    cuts = [0]
    for i in range(1, len(pts) - 1):
        a = math.atan2(pts[i][1] - pts[i - 1][1], pts[i][0] - pts[i - 1][0])
        b = math.atan2(pts[i + 1][1] - pts[i][1], pts[i + 1][0] - pts[i][0])
        if 45.0 <= abs((math.degrees(b - a) + 180.0) % 360.0 - 180.0) <= 135.0:
            cuts.append(i)
    legs = [pts[i:j + 1] for i, j in zip(cuts, cuts[1:] + [len(pts) - 1])]
    if len(legs) < 2 or any(math.dist(leg[0], leg[-1]) < CORNER_LEG for leg in legs):
        return [p]
    return [replace(p, points=list(leg)) for leg in legs]


#: A frame with its pane drawn in it is an opening however deep it stands, up
#: to this, in metres: a window in a deep reveal is deeper than any one wall.
DEEP_FRAME = 0.85


def _corner_wings(group: List[Prim]) -> List[List[Prim]]:
    """The two windows of a corner that were clustered into one figure.

    Windows on the two walls of a corner touch at it, and a pane short enough
    to pass for the other's jamb ties them together. Each has a frame of its
    own, a closed outline running its own way, so the cluster comes apart
    along them. Anything without two such frames is left alone.
    """
    frames = [(p, _prim_axis(p)) for p in group if p.closed and len(p.points) >= 4]
    axes = [a for _p, a in frames if a is not None]
    if len(axes) < 2 or not any(abs(((a - axes[0] + 90) % 180) - 90) > 20.0 for a in axes):
        return []
    from shapely.geometry import LineString, Polygon
    wings = []
    for frame, axis in frames:
        body = Polygon(frame.points).buffer(JOINT_TOL)
        if axis is None or not body.is_valid:
            continue
        wings.append([frame] + [p for p in group if p is not frame
                                and body.covers(LineString(p.points))])
    return wings


def _pane_axis(group: Sequence[Prim], box) -> Optional[str]:
    """Which way the glass of a frame runs: ``along`` its longer side, ``across``.

    A slit window in a thick wall is deeper than it is wide, and taking the
    longer side for its direction turns it a quarter turn, into whatever wall
    runs past its end. The pane settles it: two lines a glass or sash apart in
    the body of the frame, from one side to the other. A single line across is
    a mullion, and lines at the ends are jambs. ``None`` when no pane is drawn.
    """
    centre, angle, long_, short = box
    r = math.radians(angle)
    along = (math.cos(r), math.sin(r))
    for name, d, reach, depth in (("across", along, short, long_),
                                  ("along", (-along[1], along[0]), long_, short)):
        # ``d`` crosses the pane; ``reach`` is how far the pane runs.
        if name == "across" and short < 0.5 * long_:
            continue
        at = []
        for p in group:
            if p.closed or len(p.points) != 2:
                continue
            a, b = p.points
            size = math.dist(a, b)
            if size < 0.8 * reach or \
                    abs((b[0] - a[0]) * d[0] + (b[1] - a[1]) * d[1]) > 0.1 * size:
                continue
            t = (a[0] + b[0]) / 2.0 * d[0] + (a[1] + b[1]) / 2.0 * d[1] \
                - centre[0] * d[0] - centre[1] * d[1]
            if abs(t) < 0.3 * depth:
                at.append(t)
        at.sort()
        if any(JOINT_TOL < t1 - t0 <= MIN_DOOR_BAND for t0, t1 in zip(at, at[1:])):
            return name
    return None


#: A swing is hinged at an opening's end when its centre lies this close to
#: it, in metres — a hinge drawn on the wall face rather than the centreline.
SWING_HINGE_REACH = 0.25

#: A door-layer band thinner than this is a door leaf, not a header, in
#: metres: a header spans its wall, and no wall is this thin.
MIN_DOOR_BAND = 0.055

#: Along a wall, line work of one cluster separated by more than this is two
#: openings, in metres. A window's glazing lines and jambs overlap along the
#: wall; two windows either side of a mullion pier do not.
SPLIT_GAP = 0.05

#: Lines meant to meet are drawn within this of each other, in metres; a joint
#: between two coupled frames is wider.
JOINT_TOL = 0.005


def _split_leaves(group: List[Prim]) -> List[List[Prim]]:
    """Split a cluster into the leaves of a cavity wall it was drawn across.

    A cavity wall is two walls with a space between them, and a window through
    it is drawn as a frame in each. The frames are closer together than two
    windows ever are, so they cluster into one band as deep as the whole wall,
    centred on the cavity; it went to whichever leaf was nearer, and the other
    leaf kept a floor-to-head hole where its window is.

    A leaf's frame is known by its ends: lines across the wall, as deep as a
    wall can be, closing the band at two places. Only frames closed at both
    ends and standing clear of each other are leaves. The glazing lines of one
    window, or the two sashes of a deep box window drawn as bare lines, have
    no such ends of their own and stay together.
    """
    if len(group) < 2:
        return [group]
    box = _oriented_box([q for p in group for q in p.points])
    if box is None:
        return [group]
    r = math.radians(box[1])
    d = (math.cos(r), math.sin(r))

    def local(q: XY) -> XY:
        return (q[0] * d[0] + q[1] * d[1], -q[0] * d[1] + q[1] * d[0])

    # (across from, across to, along) of every line closing a band's end.
    ends = []
    for p in group:
        for a, b in p.segments:
            (ta, ca), (tb, cb) = local(a), local(b)
            if abs(cb - ca) >= MIN_DOOR_BAND and abs(tb - ta) <= 0.2 * abs(cb - ca):
                ends.append((min(ca, cb), max(ca, cb), (ta + tb) / 2.0))
    if len(ends) < 4:
        return [group]
    leaves = _merge_intervals([(lo, hi) for lo, hi, _t in ends], SPLIT_GAP)
    if len(leaves) < 2:
        return [group]
    for lo, hi in leaves:
        at = [t for a, b, t in ends if a >= lo - 1e-6 and b <= hi + 1e-6]
        if max(at) - min(at) < WIDTH_BAND[0]:
            return [group]
    out: List[List[Prim]] = [[] for _ in leaves]
    for p in group:
        cs = [local(q)[1] for q in p.points]
        k = next((i for i, (lo, hi) in enumerate(leaves)
                  if min(cs) >= lo - SPLIT_OVERLAP and max(cs) <= hi + SPLIT_OVERLAP), None)
        if k is None:
            return [group]      # something runs across the cavity: one band
        out[k].append(p)
    return out


def _split_along(group: List[Prim]) -> List[List[Prim]]:
    """Split a cluster where its line work leaves a gap along the wall.

    Proximity clusters a window's glazing lines with its jambs, and it also
    clusters two windows a 100 mm pier apart — which then read as one window
    of their combined width, centred on neither.

    Windows coupled frame to frame leave less than that, down to the width of
    a mullion joint. Such a gap still separates two windows when the line work
    stops at a jamb on each side of it: nothing runs across the joint, and
    each side is closed. (:func:`_split_frames` says the same of frames drawn
    as closed outlines.)
    """
    if len(group) < 2:
        return [group]
    pts = [q for p in group for q in p.points]
    box = _oriented_box(pts)
    if box is None:
        return [group]
    r = math.radians(box[1])
    d = (math.cos(r), math.sin(r))
    spans = []
    for p in group:
        ts = [q[0] * d[0] + q[1] * d[1] for q in p.points]
        spans.append((min(ts), max(ts), p))
    spans.sort(key=lambda s: s[0])
    # Where a line as deep as the band closes it: the jambs.
    jambs = []
    for p in group:
        for a, b in p.segments:
            along = abs((b[0] - a[0]) * d[0] + (b[1] - a[1]) * d[1])
            if math.dist(a, b) >= 0.8 * box[3] and along <= 0.2 * math.dist(a, b):
                jambs.append(((a[0] + b[0]) * d[0] + (a[1] + b[1]) * d[1]) / 2.0)

    def jamb_at(t: float) -> bool:
        return any(abs(j - t) <= JOINT_TOL for j in jambs)

    out: List[List[Prim]] = [[spans[0][2]]]
    reach = spans[0][1]
    for lo, hi, p in spans[1:]:
        if lo > reach + SPLIT_GAP or \
                (lo > reach + JOINT_TOL and jamb_at(lo) and jamb_at(reach)):
            out.append([p])
        else:
            out[-1].append(p)
        reach = max(reach, hi)
    return [unit for sub in out for unit in _split_frames(sub, d)]


def _split_frames(group: List[Prim], d: XY) -> List[List[Prim]]:
    """Split a run of window units drawn frame against frame.

    Two units mulled together leave no gap between them, but each is drawn
    as its own closed frame, and the frames meet end to end rather than
    overlapping. A header over a window is also a closed rectangle, but it
    overlaps the window's span, so it never splits one.
    """
    frames = []
    for p in group:
        if p.closed and len(p.points) >= 4:
            ts = [q[0] * d[0] + q[1] * d[1] for q in p.points]
            if max(ts) - min(ts) >= 0.3:
                frames.append((min(ts), max(ts)))
    if len(frames) < 2:
        return [group]
    frames.sort()
    cuts = []
    for (a0, a1), (b0, b1) in zip(frames, frames[1:]):
        if b0 < a1 - SPLIT_OVERLAP:
            return [group]          # overlapping frames: one opening, drawn twice
        cuts.append((a1 + b0) / 2.0)
    units: List[List[Prim]] = [[] for _ in range(len(cuts) + 1)]
    for p in group:
        ts = [q[0] * d[0] + q[1] * d[1] for q in p.points]
        lo, hi = min(ts), max(ts)
        k = sum(1 for c in cuts if (lo + hi) / 2.0 > c)
        if any(lo < c - SPLIT_OVERLAP and hi > c + SPLIT_OVERLAP for c in cuts):
            return [group]          # a line runs across the joint: one opening
        units[k].append(p)
    return [u for u in units if u]


#: Frames overlapping by no more than this along the wall meet end to end, in
#: metres: a shared jamb line drawn twice.
SPLIT_OVERLAP = 0.02


def _names_of(items) -> List[str]:
    """Distinct layer and block names of some primitives or inserts."""
    out: List[str] = []
    for it in items:
        for name in (it.layer, getattr(it, "block", None) or getattr(it, "name", None)):
            if name and name not in out:
                out.append(name)
    return out


def _kind_from_names(layer: str, block: Optional[str], role: str
                     ) -> Tuple[str, float]:
    """Read door/window/garage out of a layer or block name."""
    text = "%s %s" % (C.normalise_layer(layer or ""), (block or "").upper())
    if "GARAGE" in text or "OHD" in text or "OVERHEAD" in text:
        return "garage", 0.9
    if any(k in text for k in ("GLAZ", "WIND", "WDW", "GLASS", "FENSTER",
                               "VENTANA", "SASH")):
        return "window", 0.9
    if "DOOR" in text or "DR-" in text or text.endswith(" DR"):
        return "door", 0.9
    if role == C.WINDOW:
        return "window", 0.85
    if role == C.DOOR:
        return "door", 0.85
    return "unknown", 0.35


def _arc_evidence(drawing: CadDrawing, skip: Optional[set] = None) -> List[Evidence]:
    """Door swings. The radius is the leaf width, the centre is the hinge.

    A quarter-circle drawn on an openings or door layer is the single most
    reliable door marker in architectural drafting, and it also gives the
    swing direction for free. Arcs already read as a complete door symbol
    (``skip``) have a known doorway chord and are not offered twice.
    """
    out: List[Evidence] = []
    lo_w, hi_w = WIDTH_BAND
    breaks: Optional[_WallBreaks] = None
    for a in drawing.arcs:
        if skip and a.id in skip:
            continue
        unnamed = a.role == C.UNKNOWN and 75.0 <= a.sweep_deg <= 105.0 \
            and LEAF_BAND[0] <= a.radius <= WIDE_LEAF_MAX
        if a.role not in (C.OPENING, C.DOOR, C.WALL) and not unnamed:
            continue
        if unnamed:
            # A quarter circle on a layer that says nothing may be a counter or
            # a path. It is a door where it closes a break in a wall.
            if breaks is None:
                breaks = _WallBreaks(drawing, skip={
                    p.id for p in drawing.prims if p.dxftype == "ARC"})
            shut = {tip for tip in (a.start_point, a.end_point)
                    if breaks.filled_by(a.centre, tip, framed=True)}
            if not shut:
                continue
        if not (lo_w <= a.radius <= hi_w):
            continue
        sweep = a.sweep_deg
        if not (55.0 <= sweep <= 190.0):
            continue
        # The opening runs from the hinge towards the arc's start point: that
        # chord is the closed-door position.
        s = a.start_point
        e = a.end_point
        # A swing has two chords from the hinge — one lies in the wall (the
        # closed door) and one is where the leaf ends up (open). Which is
        # which cannot be known without the walls, so both are emitted as one
        # group and the wall matching later picks whichever actually lies in a
        # wall. Emitting only one would be a coin flip on every door.
        for tip, which, handed in ((s, "s", "left"), (e, "e", "right")):
            if unnamed and tip not in shut:
                continue
            angle = math.degrees(math.atan2(tip[1] - a.centre[1],
                                            tip[0] - a.centre[0])) % 180.0
            mid = ((a.centre[0] + tip[0]) / 2.0, (a.centre[1] + tip[1]) / 2.0)
            out.append(Evidence(
                id="e_%s_%s" % (a.id, which), centre=mid,
                angle=angle, width=a.end_radii[0 if which == "s" else 1], band=0.12, kind="door",
                confidence=0.75, source="swing", layer=a.layer,
                source_ids=[a.id], swing=handed, group="g_%s" % a.id,
                swings=[Swing.of(a, which == "s")], names=_names_of([a]),
            ))
    return out


def _block_evidence(drawing: CadDrawing) -> List[Evidence]:
    """Door and window symbols placed as blocks."""
    out: List[Evidence] = []
    lo_w, hi_w = WIDTH_BAND
    for ins in drawing.inserts:
        kind, conf = _kind_from_names(ins.layer, ins.name, ins.role)
        if kind == "unknown":
            continue
        if not ins.extents:
            continue
        x0, y0, x1, y1 = ins.extents
        w, h = x1 - x0, y1 - y0
        long_, short = max(w, h), min(w, h)
        if not (lo_w <= long_ <= hi_w):
            continue
        if short > long_ * 0.62:
            # A door block's extents enclose its swing, so the box is square
            # and says nothing about which way the opening runs. The arc
            # inside the block is read separately and carries that answer;
            # guessing an orientation here would place half the doors across
            # the wrong wall.
            continue
        angle = 0.0 if w >= h else 90.0
        out.append(Evidence(
            id="e_%s" % ins.id, centre=((x0 + x1) / 2.0, (y0 + y1) / 2.0),
            angle=angle, width=long_, band=max(short, 0.1), kind=kind,
            confidence=conf * 0.9, source="block", layer=ins.layer,
            source_ids=[ins.id], names=_names_of([ins]),
        ))
    return out


#: A door leaf is this wide, in metres: a narrow cupboard door at the low end,
#: a wide single leaf at the top. Double doors are two symbols.
LEAF_BAND = (0.5, 1.35)

#: The widest single leaf, in metres. Pivot doors, gates and double-width
#: leaves drafted as one swing are wider than ``LEAF_BAND`` allows, but so are
#: many things that are not doors, so past that band the shape alone is not
#: enough: the doorway it states must also be a break in a wall
#: (:class:`_WallBreaks`).
WIDE_LEAF_MAX = 3.0

#: Roles whose arcs are never door swings, whatever their shape: a chair back,
#: a basin, a round table, a planting bed, a dimension arc.
_NOT_SWING_ROLES = frozenset({
    C.FURNITURE, C.FIXTURE, C.CASEWORK, C.LANDSCAPE, C.ELECTRICAL,
    C.DIMENSION, C.ANNOTATION, C.STAIR, C.TITLE_BLOCK, C.GRID, C.HATCH,
    C.CONSTRUCTION, C.ROOM_LABEL,
})


#: Lines that mark a doorway begin and end within this of its jambs, in metres.
JAMB_SLACK = 0.03


class _WallBreaks:
    """Whether a stretch between two points is a break in the wall line work."""

    #: How far a doorway's end may lie from the wall it stops at, in metres:
    #: half the thickest wall (``THICKNESS_BAND`` in walls.py), for a symbol
    #: hinged on the centreline.
    END_REACH = 0.31

    def __init__(self, drawing: CadDrawing, skip: set):
        from shapely.geometry import LineString
        from shapely.strtree import STRtree
        from .walls import _wall_source_prims
        prims, _how = _wall_source_prims(drawing)
        kept = [(p.id, LineString(s)) for p in prims if p.id not in skip
                for s in p.segments if math.dist(*s) > 1e-6]
        self.ids = [pid for pid, _line in kept]
        self.lines = [line for _pid, line in kept]
        self.tree = STRtree(self.lines) if self.lines else None

    def filled_by(self, a: XY, b: XY, framed: bool = False, but: Iterable[str] = ()) -> bool:
        """Wall at both ends of ``a``-``b``, and none drawn along it between.

        ``framed`` allows lines that begin and end with the doorway itself: a
        threshold, or the outline of a header, drawn from one jamb to the other.
        ``but`` are the lines that ask: the door's own.
        """
        from shapely.geometry import LineString, Point
        if self.tree is None:
            return False
        length = math.dist(a, b)
        d = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
        for p, away in ((a, -1.0), (b, 1.0)):
            probe = Point(p)
            if not any(self._stands_beyond(self.lines[int(k)], p, d, away)
                       for k in self.tree.query(probe.buffer(self.END_REACH))
                       if self.ids[int(k)] not in but
                       and self.lines[int(k)].distance(probe) <= self.END_REACH):
                return False
        inset = min(self.END_REACH, length / 4.0)
        corridor = LineString([
            (a[0] + d[0] * inset, a[1] + d[1] * inset),
            (b[0] - d[0] * inset, b[1] - d[1] * inset)]).buffer(0.1, cap_style=2)
        for k in self.tree.query(corridor):
            line = self.lines[int(k)]
            if self.ids[int(k)] in but or not line.intersects(corridor):
                continue
            along = sorted((x - a[0]) * d[0] + (y - a[1]) * d[1] for x, y in line.coords)
            if not (framed and along[0] >= -JAMB_SLACK and along[1] <= length + JAMB_SLACK
                    and along[1] - along[0] >= length - 2 * JAMB_SLACK):
                return False
        return True

    def _stands_beyond(self, line, p: XY, d: XY, away: float) -> bool:
        """The line reaches past ``p`` on the side away from the doorway, or
        crosses its end: a wall going on, or a wall the doorway runs up to."""
        along = [((x - p[0]) * d[0] + (y - p[1]) * d[1]) * away for x, y in line.coords]
        return max(along) > 0.05 or max(along) - min(along) < 0.05


def _grid_index(items: Sequence, key, cell: float) -> Dict[Tuple[int, int], List[int]]:
    grid: Dict[Tuple[int, int], List[int]] = {}
    for i, it in enumerate(items):
        x, y = key(it)
        grid.setdefault((int(math.floor(x / cell)), int(math.floor(y / cell))), []).append(i)
    return grid


def _near(grid, p: XY, cell: float, reach: int = 1) -> List[int]:
    cx, cy = int(math.floor(p[0] / cell)), int(math.floor(p[1] / cell))
    out: List[int] = []
    for dx in range(-reach, reach + 1):
        for dy in range(-reach, reach + 1):
            out.extend(grid.get((cx + dx, cy + dy), ()))
    return out


def _leaf_axes(p: Prim) -> List[Tuple[XY, XY]]:
    """The straight leaf a primitive could be: its segment, or a thin rectangle's axis."""
    if not p.closed and len(p.points) == 2:
        return [(p.points[0], p.points[1])]
    if p.closed and len(p.points) == 4:
        a, b, c, d = p.points
        e1, e2 = math.dist(a, b), math.dist(b, c)
        if min(e1, e2) <= 0.08 and max(e1, e2) >= 0.3:
            if e1 < e2:     # a-b is a short side
                return [(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2),
                         ((c[0] + d[0]) / 2, (c[1] + d[1]) / 2))]
            return [(((b[0] + c[0]) / 2, (b[1] + c[1]) / 2),
                     ((d[0] + a[0]) / 2, (d[1] + a[1]) / 2))]
    return []


def _symbol_evidence(drawing: CadDrawing) -> Tuple[List[Evidence], set, set]:
    """Door symbols recognised by their shape: a quarter swing and its leaf.

    The drafted door is an arc of about ninety degrees whose radius is the leaf
    width, and a straight leaf of the same length from the arc's centre to one
    of its ends. That pairing is specific — a chair back is a half circle, a
    basin a closed curve, a quarter-round counter has no leaf — so it names a
    door even when the symbol sits in an anonymous block on layer ``0``, which
    is where real drawings put it and where layer and block names say nothing.

    The leaf also settles which chord is the doorway: the leaf shows the door
    open, so the doorway runs from the hinge to the *other* end of the swing.

    Returns the evidence, the arcs it used, and every line that reads as a
    leaf of one of them — a leaf drawn twice is two entities and one leaf, and
    the spare copy, left lying about, reads as a door band of its own.
    """
    lo, hi = LEAF_BAND[0], WIDE_LEAF_MAX
    breaks: Optional[_WallBreaks] = None
    arcs = [a for a in drawing.arcs
            if a.role not in _NOT_SWING_ROLES and lo <= a.radius <= hi
            and 75.0 <= a.sweep_deg <= 105.0]
    if not arcs:
        return [], set(), set()
    cell = 0.5
    leaves = []
    for p in drawing.prims:
        if p.role in _NOT_SWING_ROLES or p.dxftype == "ARC":
            continue
        for axis in _leaf_axes(p):
            if lo * 0.9 <= math.dist(*axis) <= hi * 1.1:
                leaves.append((p, axis))
    grid: Dict[Tuple[int, int], List[int]] = {}
    for i, (_p, (s, e)) in enumerate(leaves):
        for q in (s, e):
            grid.setdefault((int(math.floor(q[0] / cell)), int(math.floor(q[1] / cell))), []).append(i)

    out: List[Evidence] = []
    used: set = set()
    leaf_ids: set = set()
    for a in arcs:
        tol = max(0.03, 0.06 * a.radius)
        ends = (a.start_point, a.end_point)
        best: Dict[int, Tuple[float, Prim]] = {}
        fits: set = set()
        for i in set(_near(grid, a.centre, cell)):
            p, (s, e) = leaves[i]
            for hinge, tip in ((s, e), (e, s)):
                if math.dist(hinge, a.centre) > tol:
                    continue
                k = min(range(2), key=lambda j: math.dist(tip, ends[j]))
                if abs(math.dist(hinge, tip) - a.end_radii[k]) > max(0.05, 0.1 * a.radius):
                    continue
                if math.dist(tip, ends[k]) > max(0.06, 0.12 * a.radius):
                    continue
                fits.add(p.id)
                score = math.dist(hinge, a.centre) + math.dist(tip, ends[k])
                if 1 - k not in best or score < best[1 - k][0]:
                    best[1 - k] = (score, p)
        # A line on both straight sides is a leaf and a threshold, and which
        # is which is not drawn: both doorways are offered, as for a bare arc.
        both = len(best) == 2
        for closed_end in sorted(best):
            leaf = best[closed_end][1]
            tip = ends[closed_end]
            # The doorway is as wide as the swing reaches when shut.
            width = a.end_radii[closed_end]
            if not (lo <= width <= hi):
                continue
            if width > LEAF_BAND[1]:
                if breaks is None:
                    breaks = _WallBreaks(drawing, skip={p.id for p, _axis in leaves})
                if not breaks.filled_by(a.centre, tip):
                    continue
            angle = math.degrees(math.atan2(tip[1] - a.centre[1],
                                            tip[0] - a.centre[0])) % 180.0
            opened = ends[1 - closed_end]
            ol = math.dist(opened, a.centre) or 1.0
            used.add(a.id)
            leaf_ids |= fits
            out.append(Evidence(
                id="e_sym_%s%s" % (a.id, "se"[closed_end] if both else ""),
                centre=((a.centre[0] + tip[0]) / 2.0, (a.centre[1] + tip[1]) / 2.0),
                angle=angle, width=width, band=0.12, kind="door", confidence=0.85,
                source="symbol", layer=a.layer, source_ids=[a.id, leaf.id],
                swing="left" if closed_end == 0 else "right",
                group="g_%s" % a.id if both else "",
                swings=[Swing.of(a, closed_end == 0)], names=_names_of([a, leaf]),
                wall_side=((a.centre[0] - opened[0]) / ol, (a.centre[1] - opened[1]) / ol)))
    return _pair_double_doors(out), used, leaf_ids


def _pair_double_doors(leaves: List[Evidence]) -> List[Evidence]:
    """Two leaves on one line whose closed positions meet are one double door.

    A pair of doors is drafted as two swings hinged at the outer jambs; their
    closed chords lie end to end on the wall line. Left as two openings, each
    half-width opening sits a quarter of the doorway away from its centre and
    neither is where the door is.

    The hinges must be at the outer ends. Two doors hinged back to back on one
    post also lie end to end, and they are two doors.
    """
    done = set()
    out: List[Evidence] = []
    for i, a in enumerate(leaves):
        if i in done:
            continue
        if a.group:
            out.append(a)
            continue
        partner = None
        for j in range(i + 1, len(leaves)):
            b = leaves[j]
            if j in done or b.group:
                continue
            if _leaves_meet(a, b):
                partner = j
                break
        if partner is None:
            out.append(a)
            continue
        b = leaves[partner]
        done.update((i, partner))
        out.append(_double_door(a, b, "symbol"))
    return out


#: The free edges of a double door's two leaves come this close when shut, in
#: metres: the clearance, a meeting stile, and leaves drawn on their own line.
LEAVES_MEET = 0.16


def _leaves_meet(a: Evidence, b: Evidence) -> bool:
    """Whether two single swings are the leaves of one double door."""
    if len(a.swings) != 1 or len(b.swings) != 1:
        return False
    if abs(((a.angle - b.angle + 90) % 180) - 90) > 5.0:
        return False
    d = a.direction
    n = (-d[1], d[0])
    dx, dy = b.centre[0] - a.centre[0], b.centre[1] - a.centre[1]
    if abs(dx * n[0] + dy * n[1]) > 0.1:
        return False
    gap = abs(dx * d[0] + dy * d[1]) - (a.width + b.width) / 2.0
    if not (-0.1 <= gap <= 0.12):
        return False
    return math.dist(a.swings[0].shut, b.swings[0].shut) <= LEAVES_MEET


def _double_door(a: Evidence, b: Evidence, source: str) -> Evidence:
    """The one opening two meeting leaves close."""
    pa, pb = a.span(), b.span()
    ends = sorted([pa[0], pa[1], pb[0], pb[1]],
                  key=lambda p: p[0] * a.direction[0] + p[1] * a.direction[1])
    s, e = ends[0], ends[-1]
    return Evidence(
        id="%s_%s" % (a.id, b.id.split("_")[-1]),
        centre=((s[0] + e[0]) / 2.0, (s[1] + e[1]) / 2.0),
        angle=a.angle, width=math.dist(s, e), band=max(a.band, b.band),
        kind="door", confidence=max(a.confidence, b.confidence),
        source=source, layer=a.layer, source_ids=a.source_ids + b.source_ids,
        swing="double", wall_side=_common_side(a.wall_side, b.wall_side),
        swings=a.swings + b.swings, names=_union(a.names, b.names))


def _union(a: Sequence, b: Sequence) -> list:
    return list(a) + [x for x in b if x not in a]


def _common_side(a: Optional[XY], b: Optional[XY]) -> Optional[XY]:
    """The wall side two leaves agree on; none when they swing opposite ways."""
    if a is None or b is None or a[0] * b[0] + a[1] * b[1] < 0.9:
        return None
    return a


#: A jamb marker is a small mark at the end of an opening: no longer than this
#: across the wall and no longer than ``JAMB_ALONG`` along it, in metres.
JAMB_ACROSS = 0.40
JAMB_ALONG = 0.20

#: Two jambs this far apart, centre to centre, may frame one opening.
JAMB_SPAN = (0.5, 2.2)

#: A door's may stand this close, in metres: a cupboard or service door. The
#: jambs of two neighbouring windows stand as close across their mullion, so
#: windows keep the wider limit.
NARROW_DOOR = 0.4


def _jamb_marks(drawing: CadDrawing) -> List[tuple]:
    """Small frame marks on opening layers: ``(prim, centre, angle, across, along)``."""
    roles = (C.DOOR, C.WINDOW, C.OPENING)
    marks = []
    for p in drawing.prims:
        if p.role not in roles or len(p.points) < 2:
            continue
        box = _oriented_box(p.points) if len(p.points) >= 3 else None
        if box is None:
            if len(p.points) != 2:
                continue
            a, b = p.points
            length = math.dist(a, b)
            if not (0.05 <= length <= JAMB_ACROSS):
                continue
            centre = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
            angle = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0
            marks.append((p, centre, angle, length, 0.0))
            continue
        centre, angle, long_, short = box
        if long_ > JAMB_ACROSS or short > JAMB_ALONG or long_ < 0.03:
            continue
        if long_ < short * 1.4:
            angle = None            # a square mark has no facing of its own
        marks.append((p, centre, angle, long_, short))
    return marks


def _jamb_evidence(drawing: CadDrawing) -> List[Evidence]:
    """Openings framed by a pair of jamb marks, one at each side of the gap.

    Many offices draw a door not as a swing but as two small frame marks on
    the door layer, facing each other across the hole in the wall. Neither
    mark is an opening; the *pair* is, and its span is the opening width.

    Pairing is deliberately strict, because a wrong pair is a false door:

    * the two marks are mutually nearest among compatible marks;
    * each mark's long axis runs across the pair's axis — they face each
      other rather than sitting side by side;
    * the space between them is clear of wall line work. A pier between two
      doors has wall lines along it, so the jamb of one door and the jamb of
      the next can never be read as a door in the pier.
    """
    marks = _jamb_marks(drawing)
    if len(marks) < 2:
        return []

    walls = [s for p in drawing.wall_prims() for s in p.segments]
    wall_tree = None
    if walls:
        from shapely.geometry import LineString
        from shapely.strtree import STRtree
        wall_lines = [LineString(s) for s in walls]
        wall_tree = STRtree(wall_lines)

    def clear_between(m1, m2, axis: float, cut_through: bool) -> bool:
        if wall_tree is None:
            return True
        from shapely.geometry import LineString
        (x1, y1), (x2, y2) = m1[1], m2[1]
        d = (math.cos(math.radians(axis)), math.sin(math.radians(axis)))
        inset1 = m1[4] / 2.0 + 0.02
        inset2 = m2[4] / 2.0 + 0.02
        s = (x1 + d[0] * inset1, y1 + d[1] * inset1)
        e = (x2 - d[0] * inset2, y2 - d[1] * inset2)
        gap = math.dist(s, e)
        if gap <= 0.1:
            return False
        across = max(m1[3], m2[3]) / 2.0 + 0.02
        corridor = LineString([s, e]).buffer(across, cap_style=2)
        covered = {True: 0.0, False: 0.0}
        for k in wall_tree.query(corridor):
            seg = wall_lines[int(k)]
            sa = math.degrees(math.atan2(seg.coords[1][1] - seg.coords[0][1],
                                         seg.coords[1][0] - seg.coords[0][0])) % 180.0
            if abs(((sa - axis + 90) % 180) - 90) > 10.0:
                continue
            side = ((seg.coords[0][0] - x1) * -d[1] + (seg.coords[0][1] - y1) * d[0]) > 0
            covered[side] = max(covered[side], seg.intersection(corridor).length)
        # A threshold runs across the doorway along one face. Across a pier
        # both faces run on, so one line is allowed only where the wall is cut
        # square through at both jambs.
        most = min(covered.values()) if cut_through else max(covered.values())
        return most < 0.35 * gap

    def face_ends_at(m, axis: float, away: float) -> bool:
        """The wall stops at this mark: a face ends on each side of it.

        A jamb is where a wall stops. Both faces of the wall end at it and
        carry on away from the gap, one either side of the jamb, because the
        jamb stands inside the wall's thickness. Two tick marks inside a door
        symbol, or a pair of tags in a room, have at most a wall on one side,
        however well they face each other.
        """
        if wall_tree is None:
            return False
        from shapely.geometry import Point
        d = (math.cos(math.radians(axis)), math.sin(math.radians(axis)))
        # A frame mark need not sit flush with the end of the wall line: a
        # frame is often drawn a little inside the structural opening.
        along_tol = m[4] / 2.0 + 0.2
        across_tol = 0.35               # half the thickest wall a jamb frames
        probe = Point(m[1]).buffer(along_tol + across_tol)
        sides = set()
        for k in wall_tree.query(probe):
            (x0, y0), (x1, y1) = wall_lines[int(k)].coords
            sa = math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180.0
            if abs(((sa - axis + 90) % 180) - 90) > 10.0:
                continue
            for (ex, ey), (fx, fy) in (((x0, y0), (x1, y1)), ((x1, y1), (x0, y0))):
                vx, vy = ex - m[1][0], ey - m[1][1]
                t = vx * d[0] + vy * d[1]
                perp = -vx * d[1] + vy * d[0]
                if abs(t) > along_tol or abs(perp) > across_tol or abs(perp) < 0.01:
                    continue
                # The rest of the face must lie away from the gap.
                if ((fx - ex) * d[0] + (fy - ey) * d[1]) * away > 0.05:
                    sides.add(perp > 0)
        return len(sides) == 2

    def abuts_wall(m, axis: float, away: float) -> bool:
        """The gap ends against a wall crossing its line, just past this mark.

        A door beside a corner has no wall *continuing* beyond one jamb: the
        opening runs up to the face of the wall it meets. That face crosses the
        opening's line within the mark's reach and spans the mark.
        """
        if wall_tree is None:
            return False
        from shapely.geometry import LineString, Point
        d = (math.cos(math.radians(axis)), math.sin(math.radians(axis)))
        n = (-d[1], d[0])
        reach = m[4] / 2.0 + 0.2
        half = max(m[3] / 2.0, 0.05)
        probe = Point(m[1]).buffer(reach + half)
        for k in wall_tree.query(probe):
            seg = wall_lines[int(k)]
            (x0, y0), (x1, y1) = seg.coords
            sa = math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180.0
            if abs(((sa - axis) % 180) - 90) > 10.0:
                continue
            mid = ((x0 + x1) / 2.0, (y0 + y1) / 2.0)
            t = (mid[0] - m[1][0]) * d[0] + (mid[1] - m[1][1]) * d[1]
            # The mark may straddle the wall's end; a pier's end lies against
            # its inner edge instead.
            if not (-max(0.01, m[4] / 2.0 - 0.01) <= t * away <= reach):
                continue
            across = LineString([(m[1][0] + d[0] * t - n[0] * half, m[1][1] + d[1] * t - n[1] * half),
                                 (m[1][0] + d[0] * t + n[0] * half, m[1][1] + d[1] * t + n[1] * half)])
            if seg.buffer(0.01).intersection(across).length >= 1.3 * half:
                return True
        return False

    cell = JAMB_SPAN[1]
    grid = _grid_index(marks, lambda m: m[1], cell)
    lo, hi = JAMB_SPAN

    def compatible(i: int, j: int) -> Optional[float]:
        a, b = marks[i], marks[j]
        if a[0].layer != b[0].layer:
            return None
        dist = math.dist(a[1], b[1])
        least = NARROW_DOOR if a[0].role == b[0].role == C.DOOR else lo
        if not (least <= dist <= hi):
            return None
        axis = math.degrees(math.atan2(b[1][1] - a[1][1], b[1][0] - a[1][0])) % 180.0
        for m in (a, b):
            if m[2] is not None and abs(((m[2] - axis) % 180) - 90) > 15.0:
                return None
        if a[2] is None and b[2] is None:
            return None             # two squares say nothing about facing
        return dist

    # Clearance is tested before nearness. The inner jambs of two doors a pier
    # apart are each other's nearest mark; rejecting that pair only after
    # choosing it would leave both real doors unpaired.
    clear: Dict[Tuple[int, int], bool] = {}

    def is_clear(i: int, j: int) -> bool:
        key = (i, j) if i < j else (j, i)
        if key not in clear:
            a, b = marks[key[0]], marks[key[1]]
            raw = math.degrees(math.atan2(b[1][1] - a[1][1], b[1][0] - a[1][0]))
            axis = raw % 180.0
            # ``away`` for a is back along the axis from b; for b, onward.
            sign = 1.0 if abs(((raw - axis) + 180) % 360 - 180) < 90 else -1.0
            ends_a = face_ends_at(a, axis, -sign)
            ends_b = face_ends_at(b, axis, sign)
            # A jamb is a true wall end, or where the opening meets a crossing
            # wall: at one end for a door beside a corner, at both for a door
            # that fills a passage from side to side. With no wall end to
            # orient the pair, both marks must say themselves that they face
            # each other: the frames of two doors opposite one another across
            # a corridor also stand between its two walls, but turned the
            # other way, along the opening they belong to.
            facing = a[2] is not None and b[2] is not None
            cut_a, cut_b = abuts_wall(a, axis, -sign), abuts_wall(b, axis, sign)
            bounded = (ends_a and ends_b) or (ends_a and cut_b) or \
                (ends_b and cut_a) or (facing and cut_a and cut_b)
            clear[key] = bounded and clear_between(a, b, axis, facing and cut_a and cut_b)
        return clear[key]

    nearest: Dict[int, Tuple[float, int]] = {}
    for i, m in enumerate(marks):
        for j in _near(grid, m[1], cell):
            if j == i:
                continue
            dist = compatible(i, j)
            if dist is None:
                continue
            if i in nearest and dist >= nearest[i][0]:
                continue
            if not is_clear(i, j):
                continue
            nearest[i] = (dist, j)

    out: List[Evidence] = []
    for i, (dist, j) in nearest.items():
        if j <= i or nearest.get(j, (None, None))[1] != i:
            continue
        a, b = marks[i], marks[j]
        axis = math.degrees(math.atan2(b[1][1] - a[1][1], b[1][0] - a[1][0])) % 180.0
        # The frame stands in the hole, against its two sides, so the hole runs
        # from the outside of one mark to the outside of the other. What is
        # between them is the clear width, which is not where the wall stops.
        width = dist + (a[4] + b[4]) / 2.0
        if dist - (a[4] + b[4]) / 2.0 < WIDTH_BAND[0]:
            continue
        kind, conf = _kind_from_names(a[0].layer, a[0].block, a[0].role)
        out.append(Evidence(
            id="e_jmb_%s_%s" % (a[0].id, b[0].id),
            centre=((a[1][0] + b[1][0]) / 2.0, (a[1][1] + b[1][1]) / 2.0),
            angle=axis, width=width, band=max(a[3], b[3]), kind=kind,
            confidence=min(conf, 0.8), source="jambs", layer=a[0].layer,
            source_ids=[a[0].id, b[0].id], names=_names_of([a[0], b[0]])))
    return out


# ---------------------------------------------------------------------------
# Windows known by their glass
# ---------------------------------------------------------------------------

#: Roles whose lines may be the glazing of a window nobody named: lines on a
#: layer that says nothing, and lines left on the wall's own layer.
_UNNAMED_GLASS_ROLES = frozenset({C.WALL, C.UNKNOWN, C.COLUMN, C.OPENING})

#: Glazing lines stop this close to the end of the wall they are set in, in
#: metres: at it, or at a frame standing in front of it.
GLASS_REACH = 0.06

#: A line closer than this to a wall's face runs along the face, in metres; it
#: may be a sill or a threshold, and only one further in is glass.
GLASS_INSET = 0.012

#: The narrowest window known by its glass alone, in metres, and by how much it
#: is wider than its wall is deep. A column cast in a wall is a short square
#: figure in the wall's thickness, crossed by its own centre lines.
GLASS_WIDTH = 0.4
GLASS_SLENDER = 1.3

#: A drawing with this many windows known by name is one that names them.
NAMED_WINDOWS = 3

#: Under this width a line through the middle, from face to face, is a centre
#: line and no mullion, in metres.
CROSSED_WIDTH = 0.8

#: More lines across the wall than this is a pattern, not a window.
GLASS_LINES = 8


@dataclass
class _WallEnd:
    """What of a wall stands where a line stops."""

    along: float                  # how far beyond the line's own end it is
    low: float                    # the wall's two faces, as offsets from
    high: float                   # the line, or the crossing wall's reach
    goes_on: bool                 # the wall carries on from here
    crossing: bool = False        # it is the side of a wall that runs across


class _Lines:
    """The unnamed and wall line work of a drawing, to be asked what is where."""

    def __init__(self, drawing: CadDrawing):
        from shapely.geometry import LineString
        from shapely.strtree import STRtree
        self.rows: List[Tuple[Prim, XY, XY, float]] = []
        self.of: Dict[str, List[int]] = {}
        for p in drawing.prims:
            if p.role not in _UNNAMED_GLASS_ROLES or p.dxftype == "ARC":
                continue
            for a, b in p.segments:
                size = math.dist(a, b)
                if size > 0.02:
                    self.of.setdefault(p.id, []).append(len(self.rows))
                    self.rows.append((p, a, b, size))
        self.tree = STRtree([LineString([a, b]) for _p, a, b, _s in self.rows]) \
            if self.rows else None

    def near(self, p: XY, q: XY, pad: float) -> List[int]:
        from shapely.geometry import box
        return sorted(int(k) for k in self.tree.query(box(
            min(p[0], q[0]) - pad, min(p[1], q[1]) - pad,
            max(p[0], q[0]) + pad, max(p[1], q[1]) + pad)))

    def local(self, k: int, o: XY, d: XY) -> Tuple[float, float, float, float]:
        """A line's ends as ``(t0, c0, t1, c1)``: along ``d`` and across it from ``o``."""
        _p, a, b, _s = self.rows[k]
        (ta, ca), (tb, cb) = (((q[0] - o[0]) * d[0] + (q[1] - o[1]) * d[1],
                               (q[1] - o[1]) * d[0] - (q[0] - o[0]) * d[1]) for q in (a, b))
        return (ta, ca, tb, cb) if ta <= tb else (tb, cb, ta, ca)

    def wall_end(self, p: XY, d: XY) -> Optional[_WallEnd]:
        """The wall that a line running along ``d`` meets with its end at ``p``.

        Three things say that a wall stands there. Its cut end, drawn across
        as deep as the wall is. Its two faces, both beginning there, one on
        each side of the line. Or the side of another wall running across,
        which is where a window next to a corner stops.
        """
        deep = BAND_THICKNESS_BAND[1]
        reach = GLASS_REACH + 0.01
        faces: List[float] = []
        caps: List[Tuple[float, float, float]] = []
        side: Optional[Tuple[float, float, float]] = None
        turns: List[float] = []
        cross: Dict[int, List[Tuple[float, float]]] = {}
        for k in self.near(p, p, deep):
            t0, c0, t1, c1 = self.local(k, p, d)
            if abs(c1 - c0) <= 0.05 * (t1 - t0):
                # Runs the same way, and begins here going on.
                if -0.01 <= t0 <= reach and t1 > 0.08 and GLASS_INSET < abs(c0) <= deep:
                    faces.append((c0 + c1) / 2.0)
            elif abs(t1 - t0) <= 0.05 * abs(c1 - c0) and -0.01 <= t0 <= reach:
                lo, hi = min(c0, c1), max(c0, c1)
                cross.setdefault(int(round(t0 / 0.01)), []).append((lo, hi))
                if lo < -GLASS_INSET and hi > GLASS_INSET and hi - lo <= deep:
                    caps.append((t0, lo, hi))
                if abs(t0) <= 0.01 and (abs(lo) <= 0.005 or abs(hi) <= 0.005):
                    turns.append(lo + hi)
        # One side of a wall may be drawn as several lines end to end.
        for t, parts in cross.items():
            for lo, hi in _merge_intervals(parts, JOINT_TOL):
                if lo < -GLASS_INSET and hi > GLASS_INSET and hi - lo > deep and \
                        (side is None or t * 0.01 < side[0]):
                    side = (t * 0.01, lo, hi)
        below = [c for c in faces if c < 0]
        above = [c for c in faces if c > 0]
        if caps:
            # The deepest is the wall's; a shallower one is the window's frame.
            t, lo, hi = max(caps, key=lambda c: (round(c[2] - c[1], 2), c[0]))
            on = any(abs(c - lo) <= 0.03 for c in below) and \
                any(abs(c - hi) <= 0.03 for c in above)
            # With no wall behind it, it is the end of the window's own frame,
            # standing against whatever is there.
            if on or side is None:
                return _WallEnd(t, lo, hi, on)
        if side is not None:
            return _WallEnd(side[0], side[1], side[2], True, crossing=True)
        if any(abs(c - t) <= 0.01 for t in turns for c in faces):
            # The line turns a corner to the wall's face: it *is* the face,
            # where the wall gets thinner.
            return None
        if below and above:
            return _WallEnd(0.0, max(below), min(above), True)
        return None


def _glazing_evidence(drawing: CadDrawing, known: Sequence[Evidence]) -> List[Evidence]:
    """Windows recognised by how they are drawn, whatever their layer is called.

    A window is drawn as glass standing in the thickness of a wall: one line or
    more from one cut end of the wall to the other, between its two faces. That
    is a statement no other thing in a plan makes, once its near neighbours are
    told apart:

    * a **threshold** lies along the faces of the wall, with nothing between;
    * the panels of a **sliding door** each cover half of the opening, and no
      line runs from side to side;
    * a **cavity** or a lining has the same lines, but in every stretch of the
      wall: they are met again beyond the ends, or the stretch ends in the
      open, at a doorway. Glass is set in plain wall;
    * **stairs** and **shelves** run from the side of one wall to the side of
      another, where no wall is cut;
    * a **column** cast in a wall is square, or crossed corner to corner;
    * and a **door** has its swing.

    ``known`` is what the other rules have found. They read what the drafter
    named, which is better evidence, so nothing is said where they have spoken.
    And where the drafter does name windows, one left unnamed is the exception:
    it has to be drawn in full, two lines of glass or more on one layer in a gap
    with wall at both ends. A lift shaft with a lining, or a floor's edge drawn
    past a corner, comes close to less than that.
    """
    lines = _Lines(drawing)
    if lines.tree is None:
        return []
    named = sum(e.kind == "window" for e in known) >= NAMED_WINDOWS
    swings = [a for a in drawing.arcs if a.role not in _NOT_SWING_ROLES
              and 55.0 <= a.sweep_deg <= 190.0]
    out: List[Evidence] = []
    for prim, a, b, size in lines.rows:
        if not (GLASS_WIDTH - 2 * GLASS_REACH <= size <= WIDTH_BAND[1]):
            continue
        d = ((b[0] - a[0]) / size, (b[1] - a[1]) / size)
        far = lines.wall_end(b, d)
        if far is None or not far.goes_on:
            continue
        near = lines.wall_end(a, (-d[0], -d[1]))
        if near is None or not near.goes_on or (near.crossing and far.crossing) or \
                (named and (near.crossing or far.crossing)):
            continue
        # Turned round, the near end's faces change sides.
        n_lo, n_hi = -near.high, -near.low
        if near.crossing:
            lo, hi = far.low, far.high
        elif far.crossing:
            lo, hi = n_lo, n_hi
        elif abs(n_lo - far.low) <= 0.05 and abs(n_hi - far.high) <= 0.05:
            lo, hi = (n_lo + far.low) / 2.0, (n_hi + far.high) / 2.0
        else:
            continue
        band, width = hi - lo, size + near.along + far.along
        if not (BAND_THICKNESS_BAND[0] <= band <= BAND_THICKNESS_BAND[1]) or \
                width < max(GLASS_WIDTH, GLASS_SLENDER * band):
            continue
        start = (a[0] - d[0] * near.along, a[1] - d[1] * near.along)
        ids = _glass_between(lines, start, d, width, lo, hi, named)
        if ids is None:
            continue
        mid = (lo + hi) / 2.0
        e = Evidence(
            id="e_gls_%s" % ids[0],
            centre=(start[0] + d[0] * width / 2.0 - d[1] * mid,
                    start[1] + d[1] * width / 2.0 + d[0] * mid),
            angle=math.degrees(math.atan2(d[1], d[0])) % 180.0, width=width, band=band,
            kind="window", confidence=0.8, source="band:glazing", layer=prim.layer,
            source_ids=ids)
        if not any(_same_opening(e, k) for k in (*known, *out)) and \
                not _swung_across(e, swings):
            out.append(e)
    return out


def _glass_between(lines: _Lines, start: XY, d: XY, width: float, lo: float, hi: float,
                   in_full: bool = False) -> Optional[List[str]]:
    """The lines standing in a gap of a wall, if they are glass.

    ``start`` is one end of the gap on a line running along ``d``; the wall's
    faces are at ``lo`` and ``hi`` across it. Returns the primitives that are the
    window's own and not the wall's. ``in_full`` asks for two lines of glass, on
    one layer.
    """
    end = (start[0] + d[0] * width, start[1] + d[1] * width)
    glass: List[float] = []
    layers: Dict[str, List[float]] = {}
    uncut = [False, False]                  # a face that runs on past both ends
    held: Dict[str, bool] = {}
    for k in lines.near(start, end, max(abs(lo), abs(hi)) + 0.05):
        t0, c0, t1, c1 = lines.local(k, start, d)
        c_lo, c_hi = min(c0, c1), max(c0, c1)
        pid = lines.rows[k][0].id
        held[pid] = held.get(pid, True) and t0 >= -0.02 and t1 <= width + 0.02 \
            and c_lo >= lo - 0.12 and c_hi <= hi + 0.12
        if t1 <= 0.05 or t0 >= width - 0.05 or c_hi <= lo - 0.02 or c_lo >= hi + 0.02:
            continue
        if abs(c1 - c0) <= 0.05 * (t1 - t0):
            c = (c0 + c1) / 2.0
            runs_on = t0 < -0.1 and t1 > width + 0.1
            if min(c - lo, hi - c) <= GLASS_INSET:
                uncut[c > (lo + hi) / 2.0] |= runs_on
            elif runs_on:
                return None                 # a line of the wall's own
            elif min(t1, width) - max(t0, 0.0) >= width - 3 * GLASS_REACH:
                glass.append(c)
                layers.setdefault(lines.rows[k][0].layer, []).append(c)
        elif width < CROSSED_WIDTH and abs((t0 + t1) / 2.0 - width / 2.0) <= 0.25 * width \
                and c_lo <= lo + GLASS_INSET and c_hi >= hi - GLASS_INSET:
            return None                     # a column, on its two centre lines
        elif t1 - t0 >= 0.5 * width and c_hi - c_lo >= 0.5 * (hi - lo):
            return None                     # crossed out: a duct, a column, a beam
    def thin_outline(ids: List[str]) -> bool:
        """The two sides of one panel, which is a leaf as likely as a pane."""
        return all(_leaf_axes(lines.rows[lines.of[pid][0]][0]) for pid in ids) and \
            lines.rows[lines.of[ids[0]][0]][0].closed if ids else True

    glass = _distinct(glass, 0.004)
    if not glass or len(glass) > GLASS_LINES:
        return None                         # an empty gap, or a pattern
    if in_full and max(len(_distinct(v, 0.004)) for v in layers.values()) < 2:
        return None
    if len(glass) == 1 and uncut[0] != uncut[1]:
        return None                         # a shelf in a niche
    # A cavity or a lining is met again beyond the wall's ends.
    for p, out in ((start, -1.0), (end, 1.0)):
        if not _plain_beyond(lines, p, (d[0] * out, d[1] * out), glass, lo, hi, out):
            return None
    # What only lies across the end of the gap is the wall's cut end.
    own = [pid for pid, inside in held.items() if inside and _extent(
        [lines.local(k, start, d) for k in lines.of[pid]]) >= 0.2 * width]
    if len(own) < 2 and (len(glass) < 2 or thin_outline(own)):
        return None                         # one line, or one leaf, says too little
    return sorted(own) or None


def _plain_beyond(lines: _Lines, p: XY, u: XY, glass: Sequence[float],
                  lo: float, hi: float, out: float) -> bool:
    """Whether the wall past an end of a window is plain wall.

    Windows coupled post to post repeat their lines, and so does a cavity. The
    next window comes to an end in its turn with plain wall behind it, and the
    lines of a cavity never do.
    """
    at, mid = p, (lo + hi) / 2.0 * out
    for _post in range(12):
        ends = []
        for k in lines.near(at, at, max(abs(lo), abs(hi)) + 0.35):
            t0, c0, t1, c1 = lines.local(k, at, u)
            c = (c0 + c1) / 2.0 * out
            if abs(c1 - c0) <= 0.05 * (t1 - t0) and -0.02 <= t0 <= 0.3 and \
                    t1 > t0 + 0.2 and any(abs(c - g) <= GLASS_INSET for g in glass):
                ends.append(t1)
        if not ends:
            return True
        step = min(ends)
        if step > WIDTH_BAND[1]:
            return False
        at = (at[0] + u[0] * step, at[1] + u[1] * step)
        here = lines.wall_end((at[0] - u[1] * mid, at[1] + u[0] * mid), u)
        if here is None or not here.goes_on:
            return False
        if here.crossing:
            return True
    return False


def _extent(rows: Sequence[Tuple[float, float, float, float]]) -> float:
    return max(r[2] for r in rows) - min(r[0] for r in rows)


def _distinct(values: Sequence[float], tol: float) -> List[float]:
    out: List[float] = []
    for v in sorted(values):
        if not out or v - out[-1] > tol:
            out.append(v)
    return out


def _swung_across(e: Evidence, arcs: Sequence[Arc]) -> bool:
    """Whether a door swings shut across this opening, alone or as one of a pair."""
    ends = e.span()
    reach = max(SWING_HINGE_REACH, e.band * 0.75 + 0.1)
    for a in arcs:
        if not (0.4 * e.width <= max(a.end_radii) <= 1.2 * e.width):
            continue
        for hinge, far in (ends, ends[::-1]):
            if math.dist(a.centre, hinge) > reach:
                continue
            for tip in (a.start_point, a.end_point):
                # Shut, the leaf lies along the opening.
                along = ((tip[0] - a.centre[0]) * (far[0] - hinge[0])
                         + (tip[1] - a.centre[1]) * (far[1] - hinge[1]))
                if along >= 0.95 * math.dist(tip, a.centre) * e.width:
                    return True
    return False


# ---------------------------------------------------------------------------
# Doors that fold and slide, and doors standing half open
# ---------------------------------------------------------------------------

#: One leaf of a folding door is this long, in metres.
FOLD_LEAF = (0.15, 0.75)

#: A sliding panel or a leaf drawn shut is no thicker than this, in metres.
PANEL_THICKNESS = 0.08

#: Roles whose lines may be a door nobody named.
_LEAF_ROLES = frozenset({C.DOOR, C.OPENING, C.UNKNOWN})


def _leaf_segments(drawing: CadDrawing, taken: Iterable[str] = ()
                   ) -> List[Tuple[Prim, XY, XY]]:
    """Every straight piece that could be a door leaf, as its own axis."""
    out = []
    for p in drawing.prims:
        if p.role not in _LEAF_ROLES or p.dxftype == "ARC" or p.id in taken:
            continue
        axes = _leaf_axes(p)
        if not axes and not p.closed and 3 <= len(p.points) <= 9:
            axes = p.segments           # the folds of one zigzag
        out.extend((p, a, b) for a, b in axes)
    return out


def _fold_evidence(drawing: CadDrawing, breaks: "_WallBreaks",
                   taken: Iterable[str] = ()) -> List[Evidence]:
    """Folding doors: leaves in pairs, standing out from the wall like a tent.

    Two leaves of one length meet at a point off the wall, and their other ends
    are on its line, the first of them at the jamb it is hung from. Shut, the
    pair is twice as long as a leaf; two pairs facing each other close the
    doorway between them. The doorway found this way has to be a break in a wall,
    which the back of a chair and the arrow on a stair are not. ``taken`` are the
    leaves of doors already read.
    """
    leaves = [(p, a, b) for p, a, b in _leaf_segments(drawing, taken)
              if FOLD_LEAF[0] <= math.dist(a, b) <= FOLD_LEAF[1]]
    if len(leaves) < 2:
        return []
    cell = 0.25
    ends = [(i, q, o) for i, (_p, a, b) in enumerate(leaves) for q, o in ((a, b), (b, a))]
    grid = _grid_index(ends, lambda e: e[1], cell)
    tents = []      # (foot, other foot, leaf length, ids)
    for k, (i, apex, foot) in enumerate(ends):
        for m in _near(grid, apex, cell):
            j, apex2, foot2 = ends[m]
            if m <= k or j == i or math.dist(apex, apex2) > JAMB_SLACK:
                continue
            la, lb = math.dist(apex, foot), math.dist(apex2, foot2)
            base = math.dist(foot, foot2)
            if abs(la - lb) > 0.1 * max(la, lb) or not (0.1 * la <= base <= 1.9 * la):
                continue
            tents.append((foot, foot2, (la + lb) / 2.0,
                          sorted({leaves[i][0].id, leaves[j][0].id}), leaves[i][0]))
    out: List[Evidence] = []

    def add(a: XY, b: XY, ids: List[str], prim: Prim) -> None:
        width = math.dist(a, b)
        angle = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0
        out.append(Evidence(
            id="e_fld_%s" % ids[0], centre=((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0),
            angle=angle, width=width, band=0.12, kind="door", confidence=0.8, source="fold",
            layer=prim.layer, source_ids=ids, names=_names_of([prim]) + ["FOLDING"]))

    paired: set = set()
    for i, (p, q, leaf, ids, prim) in enumerate(tents):
        for j in range(i + 1, len(tents)):
            p2, q2, leaf2, ids2, _prim = tents[j]
            if abs(leaf - leaf2) > 0.1 * leaf:
                continue
            a, b = max(((x, y) for x in (p, q) for y in (p2, q2)), key=lambda s: math.dist(*s))
            if abs(math.dist(a, b) - 4.0 * leaf) <= 0.2 * leaf and \
                    breaks.filled_by(a, b, framed=True, but={*ids, *ids2}):
                paired |= {i, j}
                add(a, b, sorted({*ids, *ids2}), prim)
    for i, (p, q, leaf, ids, prim) in enumerate(tents):
        if i in paired:
            continue
        base = math.dist(p, q)
        for a, b in ((p, q), (q, p)):
            u = ((b[0] - a[0]) / base, (b[1] - a[1]) / base)
            far = (a[0] + u[0] * 2.0 * leaf, a[1] + u[1] * 2.0 * leaf)
            if breaks.filled_by(a, far, framed=True, but=ids):
                add(a, far, ids, prim)
                break
    return out


def _panel_evidence(drawing: CadDrawing, breaks: "_WallBreaks",
                    taken: Iterable[str] = ()) -> List[Evidence]:
    """Sliding panels, and a leaf drawn shut, on layers that do not say so.

    Panels are thin closed outlines. Two or more that stand one behind another,
    each covering its part of a break in a wall and a little of the next, slide
    past each other. One as long as the break itself is a leaf standing shut.
    When a sill is drawn along both faces of the wall besides, the wall goes on
    below the panels: they are the sashes of a window.

    ``taken`` are the leaves of doors already read. One that stands open against
    the wall beside its doorway looks shut across whatever break is behind it.
    """
    panels = []
    for p in drawing.prims:
        if p.role in (C.UNKNOWN, C.DOOR) and p.closed and len(p.points) == 4 \
                and p.id not in taken:
            axes = _leaf_axes(p)
            if axes and math.dist(*axes[0]) >= 0.3:
                panels.append((p, *axes[0]))
    if not panels:
        return []
    from shapely.geometry import LineString
    from shapely.strtree import STRtree
    tree = STRtree([LineString([a, b]) for _p, a, b in panels])
    lines = _Lines(drawing)
    out: List[Evidence] = []
    done: set = set()
    for i, (p, a, b) in enumerate(panels):
        if i in done:
            continue
        size = math.dist(a, b)
        d = ((b[0] - a[0]) / size, (b[1] - a[1]) / size)
        run = [(0.0, size, 0.0, i)]
        # Gather the panels that overlap this one end to end, both ways along.
        grew = True
        while grew:
            grew = False
            lo, hi = min(r[0] for r in run), max(r[1] for r in run)
            s = (a[0] + d[0] * lo, a[1] + d[1] * lo)
            e = (a[0] + d[0] * hi, a[1] + d[1] * hi)
            for k in tree.query(LineString([s, e]).buffer(0.25)):
                k = int(k)
                if k in done or any(r[3] == k for r in run):
                    continue
                _q, a2, b2 = panels[k]
                t = sorted((x - a[0]) * d[0] + (y - a[1]) * d[1] for x, y in (a2, b2))
                c = [(y - a[1]) * d[0] - (x - a[0]) * d[1] for x, y in (a2, b2)]
                if abs(c[0] - c[1]) > 0.05 * (t[1] - t[0]) or abs(c[0]) > 0.2 or \
                        abs((t[1] - t[0]) - size) > 0.15 * size:
                    continue
                over = min(t[1], hi) - max(t[0], lo)
                if -0.01 <= over <= 0.35 * size:
                    run.append((t[0], t[1], sum(c) / 2.0, k))
                    grew = True
        run.sort()
        lo, hi = run[0][0], max(r[1] for r in run)
        if not (0.6 <= hi - lo <= WIDTH_BAND[1]):
            continue
        slides = len(run) >= 2 and all(abs(x[2] - y[2]) >= 0.02 for x, y in zip(run, run[1:]))
        if len(run) >= 2 and not slides:
            continue
        c = sum(r[2] for r in run) / len(run)
        s = (a[0] + d[0] * lo - d[1] * c, a[1] + d[1] * lo + d[0] * c)
        e = (a[0] + d[0] * hi - d[1] * c, a[1] + d[1] * hi + d[0] * c)
        prims = [panels[r[3]][0] for r in run]
        if not breaks.filled_by(s, e, framed=True, but={q.id for q in prims}):
            continue
        done |= {r[3] for r in run}
        named = any(q.role == C.DOOR for q in prims)
        if named and slides:
            continue                    # read as a band already, and settled there
        sills = _sills(lines, s, e, {q.id for q in prims}) if lines.tree is not None else []
        ids = sorted({q.id for q in prims} | {k for side in sills for k in side})
        base = dict(centre=((s[0] + e[0]) / 2.0, (s[1] + e[1]) / 2.0),
                    angle=math.degrees(math.atan2(d[1], d[0])) % 180.0, width=hi - lo,
                    layer=p.layer, source_ids=ids, names=_names_of(prims))
        if len(sills) == 2 and not named:
            out.append(Evidence(id="e_sash_%s" % p.id, kind="window", confidence=0.7,
                                band=0.12, source="glazing", **base))
        elif slides:
            out.append(Evidence(id="e_pnl_%s" % p.id, kind="door", confidence=0.75,
                                band=0.12, source="panels", **base))
        elif named:
            out.append(Evidence(id="e_shut_%s" % p.id, kind="door", confidence=0.75,
                                band=0.12, source="panels", **base))
        else:
            # A leaf or a pane: something stands in this hole, and which of the
            # two is not drawn.
            out.append(Evidence(id="e_pan_%s" % p.id, kind="unknown", confidence=0.4,
                                band=0.12, source="panel", **base))
    return out


def _sills(lines: _Lines, s: XY, e: XY, skip: set) -> List[List[str]]:
    """Lines from end to end of a hole along the faces of its wall, by side."""
    width = math.dist(s, e)
    d = ((e[0] - s[0]) / width, (e[1] - s[1]) / width)
    sides: Dict[bool, List[str]] = {}
    for k in lines.near(s, e, 0.45):
        pid = lines.rows[k][0].id
        t0, c0, t1, c1 = lines.local(k, s, d)
        if pid not in skip and abs(c1 - c0) <= 0.05 * (t1 - t0) and 0.02 < abs(c0) <= 0.45 \
                and abs(t0) <= GLASS_REACH and abs(t1 - width) <= GLASS_REACH:
            sides.setdefault(c0 > 0, []).append(pid)
    return list(sides.values())


def _ajar_evidence(drawing: CadDrawing, used: set, breaks: "_WallBreaks",
                   found: Sequence[Evidence]) -> List[Evidence]:
    """Swings that are not a quarter turn, and the small leaf of a pair.

    A door may be drawn open at thirty degrees, or folded back flat, or
    swinging both ways. Its arc is then no quarter circle, and an arc of any
    size is drawn for much else besides, so more is asked of it: a leaf from
    the hinge to where it stands open, and a break in a wall that it closes.
    The narrow leaf of an unequal pair is a quarter circle too small to be
    taken for a door by itself; it is one where it meets the other when shut.
    """
    arcs = [a for a in drawing.arcs if a.id not in used and a.role not in _NOT_SWING_ROLES]
    if not arcs:
        return []
    leaves = _leaf_segments(drawing)
    cell = 0.5
    ends = [(i, q, o) for i, (_p, a, b) in enumerate(leaves) for q, o in ((a, b), (b, a))]
    grid = _grid_index(ends, lambda e: e[1], cell)

    def leaf_to(a: Arc, tip: XY) -> Optional[Prim]:
        size = math.dist(a.centre, tip)
        for m in _near(grid, a.centre, cell):
            i, hinge, far = ends[m]
            if math.dist(hinge, a.centre) <= max(0.03, 0.06 * size) and \
                    math.dist(far, tip) <= max(0.06, 0.12 * size):
                return leaves[i][0]
        return None

    def door(a: Arc, shut: XY, swing: Swing, ids: List[str], opened: Optional[XY]) -> Evidence:
        side = None
        if opened is not None:
            d = math.dist(a.centre, shut)
            u = ((shut[0] - a.centre[0]) / d, (shut[1] - a.centre[1]) / d)
            off = (opened[1] - a.centre[1]) * u[0] - (opened[0] - a.centre[0]) * u[1]
            side = (u[1], -u[0]) if off > 0 else (-u[1], u[0])
        return Evidence(
            id="e_ajr_%s" % a.id, centre=((a.centre[0] + shut[0]) / 2.0,
                                          (a.centre[1] + shut[1]) / 2.0),
            angle=math.degrees(math.atan2(shut[1] - a.centre[1],
                                          shut[0] - a.centre[0])) % 180.0,
            width=math.dist(a.centre, shut), band=0.12, kind="door", confidence=0.8,
            source="symbol", layer=a.layer, source_ids=ids, swings=[swing],
            names=_names_of([a]), wall_side=side)

    singles = [e for e in found if len(e.swings) == 1 and not e.group]
    out: List[Evidence] = []
    for a in arcs:
        ends2 = (a.start_point, a.end_point)
        if 20.0 <= a.sweep_deg < 75.0 or 105.0 < a.sweep_deg <= 190.0:
            if not (LEAF_BAND[0] <= a.radius <= LEAF_BAND[1]):
                continue
            got = None
            for k in (0, 1):
                shut, opened = ends2[k], ends2[1 - k]
                leaf = leaf_to(a, opened)
                if leaf is not None and breaks.filled_by(a.centre, shut, framed=True, but={leaf.id}):
                    got = door(a, shut, Swing.of(a, k == 0), [a.id, leaf.id],
                               opened if a.sweep_deg < 150.0 else None)
                    break
            if got is None and a.sweep_deg > 150.0:
                # Both ways: shut half way round, open to either side.
                shut = a.point_at(a.start_deg + a.sweep_deg / 2.0)
                leaf = leaf_to(a, ends2[0]) or leaf_to(a, ends2[1])
                if leaf is not None and breaks.filled_by(a.centre, shut, framed=True, but={leaf.id}):
                    got = door(a, shut, Swing(
                        id=a.id, hinge=a.centre, shut=shut,
                        middle=a.point_at(a.start_deg + 0.75 * a.sweep_deg), width=a.radius,
                        sweep=a.sweep_deg / 2.0, role=a.role), [a.id, leaf.id], None)
            if got is not None:
                out.append(got)
        elif a.radius < LEAF_BAND[0] and a.radius >= FOLD_LEAF[0] and a.role == C.UNKNOWN:
            for k in (0, 1):
                shut, opened = ends2[k], ends2[1 - k]
                leaf = leaf_to(a, opened)
                e = door(a, shut, Swing.of(a, k == 0), [a.id] + ([leaf.id] if leaf else []), opened)
                if leaf is not None and any(_leaves_meet(e, big) for big in singles):
                    out.append(e)
                    break
    return out


def _claim_frames(drawing: CadDrawing, evidence: Sequence[Evidence]) -> None:
    """Give each swinging door the unnamed lines that fill its doorway.

    A threshold, or the outline of the header over it, is drawn from jamb to
    jamb in the wall's thickness. On a door layer it is evidence of a door. On a
    layer that says nothing it is one more line along the wall's face, and read
    as wall it bricks up the doorway it was drawn to mark.
    """
    loose = [p for p in drawing.prims if p.role == C.UNKNOWN and p.dxftype != "ARC"
             and WIDTH_BAND[0] <= p.length]
    if not loose:
        return
    from shapely.geometry import Point
    from shapely.strtree import STRtree
    tree = STRtree([Point(sum(x for x, _y in p.points) / len(p.points),
                          sum(y for _x, y in p.points) / len(p.points)) for p in loose])
    for e in evidence:
        if not e.swings:
            continue
        d, half = e.direction, e.width / 2.0
        for k in tree.query(Point(e.centre).buffer(BAND_THICKNESS_BAND[1])):
            p = loose[int(k)]
            along = [(x - e.centre[0]) * d[0] + (y - e.centre[1]) * d[1] for x, y in p.points]
            across = [(y - e.centre[1]) * d[0] - (x - e.centre[0]) * d[1] for x, y in p.points]
            if abs(min(along) + half) <= JAMB_SLACK and abs(max(along) - half) <= JAMB_SLACK \
                    and max(across) - min(across) <= BAND_THICKNESS_BAND[1] \
                    and max(map(abs, across)) <= BAND_THICKNESS_BAND[1] \
                    and p.id not in e.source_ids:
                e.source_ids.append(p.id)


def collect_evidence(drawing: CadDrawing) -> List[Evidence]:
    """All positive opening evidence in the drawing, merged where it coincides.

    Runs before wall reconstruction, because its output is what lets the wall
    builder bridge the gaps that openings cut in the line work.
    """
    symbols, used_arcs, leaves = _symbol_evidence(drawing)
    # Whether a doorway is a break in a wall is asked without the lines that
    # are not wall: curves, and the leaves just found.
    breaks = _WallBreaks(drawing, skip=leaves | {
        p.id for p in drawing.prims if p.dxftype == "ARC"})
    ajar = _ajar_evidence(drawing, used_arcs, breaks, symbols)
    used_arcs |= {s.id for e in ajar for s in e.swings}
    swung = _pair_double_doors(symbols + ajar) + _arc_evidence(drawing, skip=used_arcs)
    _claim_frames(drawing, swung)
    taken = leaves | {i for e in swung for i in e.source_ids}
    drawn = swung + _fold_evidence(drawing, breaks, taken)
    drawn += [e for e in _panel_evidence(drawing, breaks, taken)
              if not any(_same_opening(e, k) for k in drawn)]
    ev = (_band_evidence(drawing, skip=leaves) + drawn
          + _block_evidence(drawing) + _jamb_evidence(drawing))
    glass = _glazing_evidence(drawing, [e for e in ev if e.source != "panel"])
    ev = [e for e in ev if e.source != "panel" or not any(_same_opening(e, g) for g in glass)]
    if glass:
        drawing.warnings.append(
            "%d window%s recognised by the glazing drawn in the wall, because no layer or block "
            "names %s: check them" % (len(glass), " was" if len(glass) == 1 else "s were",
                                      "it" if len(glass) == 1 else "them"))
    return _merge_evidence(ev + glass)


def symbol_lines(drawing: CadDrawing, evidence: Sequence[Evidence]) -> set:
    """Line work that is part of a door symbol, and so is not a wall's.

    When a drawing's layers do not say which lines are walls, the wall stage
    reads all the unclassified ones, and a door leaf on layer ``0`` is one of
    them. Two doors sharing a corner then deny each other: each one's open
    leaf lies along the other's doorway and reads as wall drawn across it.
    Only lines nothing else has classified are claimed; a line on a wall
    layer stays a wall's.

    The glass of a window found by its shape is taken out of a wall layer too.
    It is known to stand *in* a wall, and left there it pairs with the wall's
    faces into two walls half as thick.
    """
    ids = {sid for e in evidence if set(e.source.split("+")) & {
               "symbol", "swing", "fold", "panels", "panel", "glazing"}
           for sid in e.source_ids}
    glass = {sid for e in evidence if "band:glazing" in e.source.split("+")
             for sid in e.source_ids}
    return {p.id for p in drawing.prims
            if (p.id in ids and p.role == C.UNKNOWN) or p.id in glass}


#: Two door symbols whose doorways lie on parallel lines further apart than
#: this are two doors, one behind the other, in metres. Copies of one symbol
#: coincide.
SYMBOLS_APART = 0.15


def _same_opening(a: Evidence, b: Evidence) -> bool:
    """Whether two pieces of evidence describe one opening.

    The test is overlap, not proximity. An earlier version compared centre
    distances against a radius scaled by width, which merged a 1.83 m window
    with a 4.5 m porch beam two and a half metres away on a different wall —
    and the window's evidence, once absorbed, stopped bridging its own wall.
    Two rectangles are the same opening only if they lie on the same line and
    their spans genuinely overlap.
    """
    if abs(((a.angle - b.angle + 90) % 180) - 90) > 15.0:
        return False
    d = a.direction
    n = (-d[1], d[0])
    dx, dy = b.centre[0] - a.centre[0], b.centre[1] - a.centre[1]
    perp = abs(dx * n[0] + dy * n[1])
    if perp > max(a.band, b.band) / 2.0 + 0.18:
        return False
    if a.band_measured and b.band_measured and \
            perp > (a.band + b.band) / 2.0 + SPLIT_GAP:
        return False        # one in each leaf of a cavity wall
    if a.swings and b.swings and not (a.band_measured or b.band_measured) \
            and perp > SYMBOLS_APART:
        return False        # likewise, as two symbols
    if {a.kind, b.kind} == {"door", "window"} and a.band_measured and b.band_measured:
        # A door frame and a window frame that each reach well past the other
        # are two openings whose outlines collide, not one drawn twice.
        shift = abs(dx * d[0] + dy * d[1])
        if shift - abs(a.width - b.width) / 2.0 > 0.2:
            return False
    along = abs(dx * d[0] + dy * d[1])
    overlap = (a.width + b.width) / 2.0 - along
    return overlap >= 0.4 * min(a.width, b.width)


def _merge_evidence(ev: Sequence[Evidence]) -> List[Evidence]:
    """Fuse evidence describing the same opening.

    A header and a swing arc at the same doorway must not become two doors.
    The merged record keeps the band evidence's geometry — it is measured from
    the wall itself — and the arc's kind, which is the better classifier.
    """
    order = sorted(ev, key=lambda e: (-e.confidence, -e.width))
    kept: List[Evidence] = []
    for e in order:
        host = None
        for k in kept:
            if _same_opening(e, k):
                host = k
                break
        if host is None:
            kept.append(e)
            continue
        if e.group != host.group:
            host.group = host.group or e.group
        host.source_ids.extend(e.source_ids)
        host.source = "%s+%s" % (host.source, e.source)
        # A header bears on the piers either side of the hole it spans, so it
        # is never narrower than the opening and is often wider — the garage
        # front's beam runs the whole elevation. When a more specific piece of
        # evidence disagrees about the width, the narrower one is the opening.
        if e.width < host.width and not e.source.startswith("band:structure"):
            host.centre, host.angle, host.width = e.centre, e.angle, e.width
            host.band = max(host.band, e.band)
        if host.kind in ("unknown", "cased") and e.kind not in ("unknown",):
            host.kind = e.kind
            host.confidence = max(host.confidence, e.confidence)
        elif host.kind == e.kind:
            host.confidence = min(0.99, host.confidence + 0.1)
        host.swings = _union(host.swings, e.swings)
        host.names = _union(host.names, e.names)
        if e.swing and not host.swing:
            host.swing = e.swing
        if e.wall_side and not host.wall_side:
            host.wall_side = e.wall_side
    return kept


def bridges(evidence: Sequence[Evidence], pad: float = 0.06) -> List:
    """Evidence rectangles as polygons, for the wall builder to join across."""
    out = []
    for e in evidence:
        try:
            out.append(e.bridge_box(pad))
        except Exception:
            continue
    return out


def through_spans(evidence: Sequence[Evidence], pad: float = 0.06) -> List:
    """Openings that certainly lie along a wall, for faces to continue through.

    A window drawn right up to an inside corner leaves the wall's inner face
    with no line work beyond it, so there is no gap to bridge — the face just
    stops. The window says the wall carries on to the corner. Only evidence
    that is itself a span of wall counts: a band, a jamb pair, a symbol whose
    doorway chord is known. A bare swing arc offers two chords, one of them
    pointing into the room, and a face must not follow that one.

    Each span is ``(polygon, angle)``: only faces running along the opening
    continue through it. The jamb lines at a doorway's ends lie inside its
    region too, across the wall, and continued they pair into a wall as wide
    as the door.
    """
    out = []
    for e in evidence:
        if e.group:
            continue
        try:
            out.append((e.bridge_box(pad) if e.wall_side else e.box(pad), e.angle))
        except Exception:
            continue
    return out


def wall_spans(evidence: Sequence[Evidence]) -> List[tuple]:
    """Doors and windows that say where they start and stop, as wall spans.

    For :func:`modules.recon.walls.span_openings`, which gives a wall to the
    ones that reach from one wall to another. Two kinds of evidence are left
    out. A bare swing offers two chords and only one is a doorway. And a
    header or lintel band says there is a beam: over a doorway it lies in a
    wall that is found anyway, and with no wall under it it is a beam across
    a room.
    """
    from .walls import THICKNESS_BAND
    out = []
    for e in evidence:
        if e.kind not in ("door", "window", "garage"):
            continue
        sources = [s for s in e.source.split("+") if s != "band:%s" % C.STRUCTURE_ABOVE]
        if not sources or (e.group and not e.band_measured):
            continue
        depth = e.band if e.band_measured and \
            THICKNESS_BAND[0] <= e.band <= THICKNESS_BAND[1] else None
        out.append((e.centre, e.angle, e.width, depth, sorted(set(e.source_ids))))
    return out + _coupled_runs(out)


#: Openings this close end to end along one line are coupled, in metres: a
#: door and its sidelight share a post.
COUPLED_GAP = 0.12


def _coupled_runs(spans: Sequence[tuple]) -> List[tuple]:
    """Openings standing end to end in one line, as the single span they fill.

    A glazed front is a door and a sidelight, or two windows, between two
    walls. Neither reaches from wall to wall by itself, so neither gets a wall
    of its own; together they do. The run is only offered. Whether it does
    reach a wall at both ends is for the wall stage to find, as for one alone.
    """
    out: List[tuple] = []
    todo = list(range(len(spans)))
    grid = _grid_index(spans, lambda s: s[0], WIDTH_BAND[1])
    seen: set = set()

    def coupled(i: int, j: int) -> bool:
        (c, angle, width, _t, _i), (c2, angle2, width2, _t2, _i2) = spans[i], spans[j]
        if abs(((angle - angle2 + 90) % 180) - 90) > 3.0:
            return False
        r = math.radians(angle)
        dx, dy = c2[0] - c[0], c2[1] - c[1]
        t = abs(dx * math.cos(r) + dy * math.sin(r))
        # A symbol lies on its wall's face and a frame down its middle.
        across = abs(-dx * math.sin(r) + dy * math.cos(r))
        return abs(t - (width + width2) / 2.0) <= COUPLED_GAP and across <= BRIDGE_BACK

    for i in todo:
        if i in seen:
            continue
        run, queue = [i], [i]
        seen.add(i)
        while queue:
            k = queue.pop()
            for j in _near(grid, spans[k][0], WIDTH_BAND[1]):
                if j not in seen and coupled(k, j):
                    seen.add(j)
                    run.append(j)
                    queue.append(j)
        if len(run) < 2:
            continue
        # The line of a frame, which stands in the wall, before a symbol's.
        lead = min(run, key=lambda k: (spans[k][3] is None, spans[k][3] or 0.0, k))
        r = math.radians(spans[lead][1])
        d = (math.cos(r), math.sin(r))
        c0 = spans[lead][0]
        ends = []
        for k in run:
            t = (spans[k][0][0] - c0[0]) * d[0] + (spans[k][0][1] - c0[1]) * d[1]
            ends += [t - spans[k][2] / 2.0, t + spans[k][2] / 2.0]
        lo, hi = min(ends), max(ends)
        mid = (lo + hi) / 2.0
        out.append(((c0[0] + d[0] * mid, c0[1] + d[1] * mid), spans[lead][1], hi - lo,
                    spans[lead][3], sorted({i for k in run for i in spans[k][4]})))
    return out


# ---------------------------------------------------------------------------
# Matching evidence onto walls
# ---------------------------------------------------------------------------

def _host_for(e: Evidence, walls: Sequence[Wall]
              ) -> Optional[Tuple[Wall, float, float]]:
    """The wall this opening sits in, the offset along it, and how well it fits.

    The fit score is how far the evidence sits off the centreline, less a
    small bonus for length. It is what decides, for a door swing, which of the
    two chords is the doorway: the one lying in a wall scores, the one
    pointing into the room finds no host at all.
    """
    best: Optional[Tuple[float, Wall, float]] = None
    for w in walls:
        if w.length < 1e-9:
            continue
        if abs(((e.angle - w.angle_deg + 90) % 180) - 90) > HOST_ANGLE_TOL:
            continue
        d = w.direction
        vx, vy = e.centre[0] - w.start[0], e.centre[1] - w.start[1]
        t = vx * d[0] + vy * d[1]
        if t < -0.15 or t > w.length + 0.15:
            continue
        across = -vx * d[1] + vy * d[0]
        perp = abs(across)
        if perp > max(w.thickness * HOST_DISTANCE_RATIO, 0.12):
            continue
        if e.band_measured:
            if perp > (w.thickness + e.band) / 2.0 + HOST_CONTACT_TOL:
                continue    # drawn wholly outside this wall
        elif e.wall_side is not None:
            # How far the centreline lies on the leaf's side of the chord.
            leafward = across * (-d[1] * e.wall_side[0] + d[0] * e.wall_side[1])
            if leafward > w.thickness / 2.0 + HOST_CONTACT_TOL:
                continue    # the whole wall is on the side the leaf opens to
        score = perp - 0.01 * min(e.width, w.length)
        if best is None or score < best[0]:
            best = (score, w, max(0.0, min(w.length, t)))
    if best is None:
        return None
    return best[1], best[2], best[0]


def _wall_open_beside(e: Evidence, walls: Sequence[Wall], faces
                      ) -> Optional[Tuple[Wall, float, float]]:
    """The wall just behind a door symbol that is drawn open where the door is."""
    if e.kind != "door" or "symbol" not in e.source.split("+") or not faces:
        return None
    best: Optional[Tuple[float, Wall, float, float]] = None
    for w in walls:
        if abs(((e.angle - w.angle_deg + 90) % 180) - 90) > HOST_ANGLE_TOL:
            continue
        d, n = w.direction, w.normal
        vx, vy = e.centre[0] - w.start[0], e.centre[1] - w.start[1]
        t, across = vx * d[0] + vy * d[1], abs(vx * n[0] + vy * n[1])
        lo, hi = t - e.width / 2.0, t + e.width / 2.0
        if lo < -JAMB_SLACK or hi > w.length + JAMB_SLACK or \
                across > w.thickness / 2.0 + GAP_STANDOFF:
            continue
        lo, hi = max(lo, 0.0), min(hi, w.length)
        if (best is None or across < best[0]) and wall_gap(w, lo, hi, faces) is True:
            best = (across, w, lo, hi)
    return best[1:] if best else None


#: Two marks for one doorway stand further apart than this across the wall
#: only when each is in a wall of its own, in metres: the leaves of a cavity
#: wall are at least a thin leaf apart, centre to centre.
LEAF_APART = 0.1


def _other_leaf(e: Evidence, claimant: Evidence, walls: Sequence[Wall], skip: str,
                free) -> Optional[Tuple[Wall, float]]:
    """The second wall a door or window goes through, when it has one.

    A cavity wall is two walls, and a door through it is drawn in each. Both
    drawings lie nearest the same centreline often enough, and dropping the
    second one leaves its wall solid behind the first one's hole. It is given
    the other wall only when it stands clear of the first across the wall, and
    that other wall is at it or between the two, where a view through both
    openings has to pass.
    """
    d = e.direction
    vx, vy = claimant.centre[0] - e.centre[0], claimant.centre[1] - e.centre[1]
    if abs(-vx * d[1] + vy * d[0]) < LEAF_APART:
        return None
    for w in walls:
        if w.id == skip or w.length < 1e-9 or \
                abs(((e.angle - w.angle_deg + 90) % 180) - 90) > HOST_ANGLE_TOL:
            continue
        u, n = w.direction, w.normal
        offset = (e.centre[0] - w.start[0]) * u[0] + (e.centre[1] - w.start[1]) * u[1]
        if not (0.0 <= offset <= w.length):
            continue
        across = (w.start[0] - e.centre[0]) * n[0] + (w.start[1] - e.centre[1]) * n[1]
        apart = vx * n[0] + vy * n[1]
        between = 0.0 <= across * (1.0 if apart > 0 else -1.0) <= abs(apart)
        if (between or abs(across) <= w.thickness / 2.0 + HOST_CONTACT_TOL) and \
                free(w, offset - e.width / 2.0, offset + e.width / 2.0):
            return w, offset
    return None


#: How much of an opening's width a line has to run to be its glass. The leaf of
#: a sliding door is half as long, and as much more as it laps over the other.
GLASS_SHARE = 0.7


class _KindIndex:
    """Opening-layer line work and swings, indexed once per drawing.

    :func:`_refine_kind` asks, for every opening, which glazing lines cross
    it and which swings sit beside it. Scanning the whole drawing each time
    was most of the openings stage on a 250-door clinic.
    """

    def __init__(self, drawing: CadDrawing):
        from shapely.geometry import LineString
        from shapely.strtree import STRtree
        self.segments: List[Tuple[float, float, object]] = []
        # Glazing is drawn on an opening or window layer. Counting wall and
        # header line work made every header read as glazed, because a header
        # rectangle's own two long edges are, unavoidably, a pair of lines
        # running the length of the opening.
        for p in drawing.prims:
            if p.role not in (C.OPENING, C.WINDOW, C.DOOR):
                continue
            for (x0, y0), (x1, y1) in p.segments:
                seg_len = math.dist((x0, y0), (x1, y1))
                if seg_len < 1e-9:
                    continue
                ang = math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180.0
                self.segments.append((seg_len, ang, LineString([(x0, y0), (x1, y1)])))
        self.tree = STRtree([s[2] for s in self.segments]) if self.segments else None
        self.arcs = [a for a in drawing.arcs if a.role in (C.OPENING, C.DOOR)]

    def parallel_lines(self, area, e: Evidence) -> int:
        if self.tree is None:
            return 0
        count = 0
        for i in sorted(int(k) for k in self.tree.query(area)):
            seg_len, ang, line = self.segments[i]
            if seg_len < e.width * GLASS_SHARE:
                continue
            if abs(((ang - e.angle + 90) % 180) - 90) > 10.0:
                continue
            if area.intersects(line):
                count += 1
        return count

    def has_swing(self, area, e: Evidence) -> bool:
        """Whether a door swing belongs to this opening: hinged at one of its ends.

        A swing merely *near* an opening is not its swing. The entrance door
        beside a window swings past the window's end, and counting it turned
        the window into a door. Nor is being hinged at the opening's end
        enough: a door and a window sharing one jamb are both hinged there.
        The door's own swing reaches, when shut, from one end of the opening
        to the other; the neighbour's reaches the other way.
        """
        ends = e.span()
        reach = max(SWING_HINGE_REACH, e.band * 0.75 + 0.1)
        for a in self.arcs:
            if abs(a.radius - e.width) > max(0.12, e.width * 0.25):
                continue
            for hinge, far in (ends, ends[::-1]):
                if math.dist(a.centre, hinge) <= reach and \
                        min(math.dist(a.start_point, far),
                            math.dist(a.end_point, far)) <= reach:
                    return True
        return False


def _refine_kind(e: Evidence, wall: Wall, drawing: CadDrawing,
                 index: Optional[_KindIndex] = None) -> Tuple[str, float]:
    """Settle door vs window vs cased opening from local drawing evidence.

    Glazing is drawn as two or three lines running the length of the opening;
    a door has a swing. When the drawing says neither, a cased opening is the
    honest answer rather than a guessed door.
    """
    if e.kind in ("garage",):
        return e.kind, e.confidence

    try:
        area = e.box(0.10)
    except Exception:
        return e.kind, e.confidence

    index = index or _KindIndex(drawing)
    parallel = index.parallel_lines(area, e)
    swing = index.has_swing(area, e)

    if swing:
        return "door", max(e.confidence, 0.85)
    if parallel >= 3:
        return "window", max(e.confidence, 0.8)
    if e.kind != "unknown":
        return e.kind, e.confidence
    if e.width >= GARAGE_MIN_WIDTH and wall.kind == "exterior":
        return "garage", 0.6
    # A wide hole in an interior wall is a cased opening between two rooms —
    # the way a kitchen opens onto a dining room. Calling it a garage door
    # because of its width alone put roller doors inside houses.
    return "cased", 0.5


def _heights(kind: str) -> Tuple[float, float]:
    if kind == "window":
        return WINDOW_HEAD - WINDOW_SILL, WINDOW_SILL
    if kind == "garage":
        return GARAGE_HEIGHT, 0.0
    if kind == "cased":
        return CASED_HEIGHT, 0.0
    return DOOR_HEIGHT, 0.0


#: Evidence families that say "door". Cues from the same family are one cue:
#: a header band and a door-layer band at one doorway are one statement, a
#: swing and a jamb pair are two.
_DOOR_CUES = {
    "swing": "swing", "symbol": "swing", "block": "block", "jambs": "jambs",
    "band:door": "door-layer", "band:opening": "opening-layer",
    "fold": "panels", "panels": "panels",
}


def _cue_families(e: Evidence) -> set:
    return {_DOOR_CUES[s] for s in e.source.split("+") if s in _DOOR_CUES}


#: A wall's face lies half a thickness off its centreline to within this, in
#: metres: drafting slop, and the averaging of faces a few millimetres apart.
WALL_FACE_TOL = 0.03

#: Welding a wall's end to its neighbours' can turn a short wall a few degrees
#: off its own faces: ``SNAP_TOL`` (0.12 m) over the 2.5 m of a short partition
#: is 2.7 degrees.
WALL_FACE_ANGLE_TOL = 3.0


def _own_faces(beside, thickness: float) -> list:
    """Which of the faces beside a wall are the wall's own two.

    ``beside`` holds ``(offset from the centreline, face)``. Normally they are
    the faces half a thickness away. But a centreline is moved after it is
    measured: its ends are welded to its neighbours' and two offset stretches
    of one wall are joined along their average. The wall then stands a few
    centimetres off its own faces and neither is where it should be. What the
    move cannot change is that the two faces are one thickness apart, so a
    pair that far apart, with the centreline still between them, is the wall's
    own pair however far off the middle it sits.
    """
    half = thickness / 2.0
    own = [f for rel, f in beside if abs(abs(rel) - half) <= WALL_FACE_TOL]
    if own:
        return own
    best = None
    for rel_a, fa in beside:
        for rel_b, fb in beside:
            if rel_a >= rel_b or rel_a > WALL_FACE_TOL or rel_b < -WALL_FACE_TOL:
                continue
            if abs((rel_b - rel_a) - thickness) > WALL_FACE_TOL:
                continue
            shift = abs(rel_a + rel_b) / 2.0
            if best is None or shift < best[0]:
                best = (shift, fa, fb)
    return [best[1], best[2]] if best else []


def wall_gap(wall: Wall, lo: float, hi: float, faces,
             spanning: bool = False) -> Optional[bool]:
    """Whether the drawing's own wall lines stop where this opening is.

    A doorway or a window is drawn as a break in both faces of its wall. The
    raw segments on the faces beside the wall — not the joined runs, which
    deliberately bridge openings — are measured across ``[lo, hi]``. ``None``
    means no face could be found to ask, which is the answer for a wall drawn
    as a single centreline.

    ``spanning`` says the wall is nothing but this opening, reaching from one
    wall to another. It has no faces, and that is not ignorance: the drawing
    leaves the way open from side to side. Only line work lying within the
    wall's thickness could say otherwise.
    """
    if not faces or hi - lo <= 0.05:
        return None
    d = wall.direction
    n = wall.normal
    w_angle = math.degrees(math.atan2(d[1], d[0])) % 180.0
    # How far each face lies from the opening, measured at the opening along
    # the face's own normal. Comparing offsets from the drawing's origin
    # instead amplifies any angle between wall and face by the distance to
    # the origin: a wall snapped 0.8 degrees off its faces, 20 m out, read
    # its own faces as 0.28 m away and its doorway as unconfirmed.
    here = wall.point_at((lo + hi) / 2.0)
    beside = []
    for f in faces:
        if abs(((f.angle - w_angle + 90) % 180) - 90) > WALL_FACE_ANGLE_TOL:
            continue
        fn = f.normal
        rel = f.offset - (here[0] * fn[0] + here[1] * fn[1])
        if abs(rel) <= wall.thickness + WALL_FACE_TOL:
            # Signed along the wall's normal, so faces of one side agree.
            sign = 1.0 if fn[0] * n[0] + fn[1] * n[1] >= 0 else -1.0
            beside.append((rel * sign, f))
    own = _own_faces(beside, wall.thickness)
    if spanning and not own:
        own = [f for rel, f in beside if abs(rel) <= wall.thickness / 2.0]
        if not own:
            return True
    coverages = []
    for f in own:
        fd = f.direction
        pa, pb = wall.point_at(lo), wall.point_at(hi)
        ta = pa[0] * fd[0] + pa[1] * fd[1]
        tb = pb[0] * fd[0] + pb[1] * fd[1]
        t0, t1 = min(ta, tb), max(ta, tb)
        spans = sorted((max(r0, t0), min(r1, t1)) for r0, r1, _pid, _l in f.rows
                       if min(r1, t1) > max(r0, t0))
        covered = 0.0
        cursor = t0
        for a, b in spans:
            a = max(a, cursor)
            if b > a:
                covered += b - a
                cursor = b
        coverages.append(covered / (t1 - t0))
    if not coverages:
        return None
    if max(coverages) < 0.35:
        return True
    # A threshold or a sill is one line across the opening, along one face.
    # The wall is still cut when it is drawn cut: the other face broken, and
    # an end as deep as the wall itself drawn at both sides of the hole.
    return len(own) >= 2 and min(coverages) < 0.05 and \
        _wall_ends_at(wall, lo, -1.0, faces) and _wall_ends_at(wall, hi, 1.0, faces)


#: A door frame stands this far, in metres, between the clear opening and the
#: cut end of its wall.
FRAME_DEPTH = 0.1


def _wall_ends_at(wall: Wall, t: float, outward: float, faces) -> bool:
    """Whether a line as deep as the wall crosses it at ``t``: its cut end.

    Or a little further ``outward``, behind the frame.
    """
    p, n = wall.point_at(t), wall.normal
    for f in faces:
        fd = f.direction
        if abs(fd[0] * n[0] + fd[1] * n[1]) < math.cos(math.radians(WALL_FACE_ANGLE_TOL)):
            continue
        fn, d = f.normal, wall.direction
        beyond = (f.offset - (p[0] * fn[0] + p[1] * fn[1])) * outward * \
            (1.0 if fn[0] * d[0] + fn[1] * d[1] > 0 else -1.0)
        if not (-WALL_FACE_TOL <= beyond <= FRAME_DEPTH):
            continue
        at = p[0] * fd[0] + p[1] * fd[1]
        half = wall.thickness / 2.0 - WALL_FACE_TOL
        if any(r0 <= at - half and r1 >= at + half for r0, r1, _pid, _l in f.rows):
            return True
    return False


def classify_opening(kind: str, e: Optional[Evidence], gap: Optional[bool]) -> str:
    """The certainty tier of one opening; see :attr:`Opening.classification`.

    Precision first. A door needs two independent statements — door evidence
    and a second family of door evidence, or door evidence and a wall that is
    genuinely open there. One unconfirmed statement is a probable door. A hole
    that no evidence explains is an unknown opening, never a door.
    """
    if e is None:
        return "unknown_opening"
    if kind == "window":
        return "window"
    families = _cue_families(e)
    if kind == "garage":
        named = e.kind == "garage" or bool(families)
        return "garage_door" if named else "unknown_opening"
    if kind == "door":
        if len(families) >= 2 or (families and gap is True):
            return "door"
        if families or e.kind == "door":
            return "probable_door"
        return "unknown_opening"
    return "unknown_opening"


def assign(evidence: Sequence[Evidence], walls: Sequence[Wall],
           drawing: CadDrawing, faces=None, spanning=frozenset()) -> List[Opening]:
    """Turn evidence into openings hosted by actual walls.

    ``faces`` are the wall stage's faces; given them, each opening is checked
    against the drawing's own wall lines and classified accordingly.
    ``spanning`` are the ids of walls that consist of their opening alone.
    """
    out: List[Opening] = []
    n = 0
    claimed: Dict[str, List[Tuple[float, float, Evidence]]] = {w.id: [] for w in walls}
    swings: Dict[str, List[Swing]] = {}
    names: Dict[str, List[str]] = {}
    spare: List[Tuple[Evidence, Wall, float]] = []
    index: Optional[_KindIndex] = None

    # Resolve each evidence group down to its single best-hosted member first,
    # so a door swing contributes one doorway and not two at right angles.
    hosted: List[Tuple[Evidence, Wall, float]] = []
    best_of_group: Dict[str, Tuple[tuple, int]] = {}
    for e in evidence:
        host = _host_for(e, walls)
        if host is None:
            continue
        wall, offset, fit = host
        if e.group:
            # Which chord of a swing is the doorway: the one the drawing
            # corroborates — a wall that is really open there, more than one
            # kind of door evidence — before the one that merely sits closest
            # to a centreline. The open leaf lies along the neighbouring wall
            # and fits it well; choosing on fit alone cut the door there.
            gap = wall_gap(wall, offset - e.width / 2.0, offset + e.width / 2.0, faces,
                           wall.id in spanning)
            score = ({True: 0, None: 1, False: 2}[gap], -len(_cue_families(e)), fit)
            prev = best_of_group.get(e.group)
            if prev is not None and prev[0] <= score:
                continue
            if prev is not None:
                hosted[prev[1]] = (e, wall, offset)
                best_of_group[e.group] = (score, prev[1])
                continue
            best_of_group[e.group] = (score, len(hosted))
        hosted.append((e, wall, offset))

    def rival(w: Wall, lo: float, hi: float) -> Optional[Evidence]:
        """What already holds this stretch of wall, if anything does."""
        return next((r for a, b, r in claimed[w.id]
                     if not (hi <= a + 0.05 or lo >= b - 0.05)), None)

    def clear_of(w: Wall, lo: float, hi: float) -> Tuple[float, float]:
        """The stretch, less the sliver its neighbours already hold of it.

        Two cupboard doors drawn to the outside of their frames share the post
        between them. An eighth of a door is a shared post; more is one place
        claimed twice.
        """
        sliver = 0.125 * (hi - lo)
        for a, b, _r in claimed[w.id]:
            if a < lo < b < hi and b - lo <= sliver:
                lo = b
            elif lo < a < hi < b and hi - a <= sliver:
                hi = a
        return lo, hi

    for e, wall, offset in sorted(_pair_hosted(hosted), key=lambda h: -h[0].confidence):
        half = e.width / 2.0
        lo, hi = clear_of(wall, offset - half, offset + half)
        holder = rival(wall, lo, hi)
        if holder is not None:
            other = _other_leaf(e, holder, walls, wall.id,
                                lambda w, a, b: rival(w, a, b) is None)
            if other is None:
                spare.append((e, wall, offset))
                continue        # this stretch of wall already has an opening
            wall, offset = other
            lo, hi = offset - half, offset + half
        if index is None:
            index = _KindIndex(drawing)
        kind, conf = _refine_kind(e, wall, drawing, index)
        # Clamp inside the wall: an opening cannot be longer than its wall.
        lo = max(0.0, lo)
        hi = min(wall.length, hi)
        width = hi - lo
        if width < WIDTH_BAND[0]:
            continue
        claimed[wall.id].append((lo, hi, e))
        centre_t = (lo + hi) / 2.0
        height, sill = _heights(kind)
        gap = wall_gap(wall, lo, hi, faces, wall.id in spanning)
        classification = classify_opening(kind, e, gap)
        n += 1
        op = Opening(
            id="o%d" % n, kind=kind, wall_id=wall.id,
            position=wall.point_at(centre_t), offset=round(centre_t, 4),
            width=round(width, 4), height=height, sill_height=sill,
            thickness=wall.thickness, swing=e.swing, source_ids=e.source_ids,
            evidence=e.source, confidence=round(min(0.99, conf), 3),
            classification=classification, gap_confirmed=gap,
        )
        out.append(op)
        wall.opening_ids.append(op.id)
        swings[op.id], names[op.id] = list(e.swings), list(e.names)

    # A swing that lost its place to a header or a jamb pair at the same
    # doorway is still that doorway's swing.
    for e, wall, offset in spare:
        for op in out:
            if op.wall_id == wall.id and abs(op.offset - offset) < op.width / 2.0:
                swings[op.id] = _union(swings[op.id], e.swings)
    by_id = {w.id: w for w in walls}
    panels = _panels(drawing, [i for o in out for i in o.source_ids]) if out else []
    for op in out:
        settle_operation(op, by_id[op.wall_id], swings[op.id], names[op.id], panels)
    return out


def _pair_hosted(hosted: List[Tuple[Evidence, Wall, float]]
                 ) -> List[Tuple[Evidence, Wall, float]]:
    """Join the bare swings of a double door, now that their wall is known.

    :func:`_pair_double_doors` does this for symbols that show their leaf. A
    bare arc offers two doorways until one of them is found in a wall, so its
    pair can only be recognised here.
    """
    out: List[Tuple[Evidence, Wall, float]] = []
    done: set = set()
    for i, (a, wall, _t) in enumerate(hosted):
        if i in done:
            continue
        for j in range(i + 1, len(hosted)):
            b, other, _u = hosted[j]
            if j in done or other is not wall or not _leaves_meet(a, b):
                continue
            done.add(j)
            a = _double_door(a, b, "+".join(_union(a.source.split("+"),
                                                   b.source.split("+"))))
            _t = max(0.0, min(wall.length, sum(
                (a.centre[k] - wall.start[k]) * wall.direction[k] for k in (0, 1))))
            break
        out.append((a, wall, _t))
    return out


# ---------------------------------------------------------------------------
# How a door works
# ---------------------------------------------------------------------------

#: A leaf fits its opening when it is no wider than this many metres over it:
#: a leaf is drawn to the frame's outside, or the opening measured between
#: its jambs. It is then built as wide as the hole.
LEAF_FIT = 0.12


def _leaf(hinge: str, width: float, side: str, angle: float) -> Dict[str, object]:
    return {"hinge": hinge, "width": round(width, 4), "side": side,
            "angle": round(angle, 1), "source": "drawn"}


def _swing_leaves(o: Opening, wall: Wall, swings: Sequence[Swing]
                  ) -> List[Dict[str, object]]:
    """The leaves of one opening, from the swings drawn at it.

    Measured from the drawn points against the wall as it finally is. A swing
    counts when it is hinged at one of the opening's ends and closes along
    the wall. Two at opposite ends that share the opening are a double door;
    two that would each fill it are one door drawn twice over, and the first
    is kept.
    """
    d, n = wall.direction, wall.normal

    def local(p: XY) -> XY:
        vx, vy = p[0] - wall.start[0], p[1] - wall.start[1]
        return (vx * d[0] + vy * d[1], vx * n[0] + vy * n[1])

    lo, hi = o.offset - o.width / 2.0, o.offset + o.width / 2.0
    found: Dict[str, List[Tuple[float, Dict[str, object]]]] = {"start": [], "end": []}
    for s in swings:
        if s.width > o.width + max(LEAF_FIT, 0.15 * o.width):
            continue
        (th, ch), (ts, cs), (_tm, cm) = local(s.hinge), local(s.shut), local(s.middle)
        if abs(cs - ch) > math.sin(math.radians(HOST_ANGLE_TOL)) * s.width:
            continue                    # this chord is the leaf standing open
        hinge = "start" if ts > th else "end"
        off = abs(th - (lo if hinge == "start" else hi))
        if off > SWING_HINGE_REACH:
            continue
        found[hinge].append((off, _leaf(hinge, s.width, "left" if cm > ch else "right",
                                        s.sweep)))
    pairs = [(abs(o.width - a["width"] - b["width"]), fa + fb, a, b)
             for fa, a in found["start"] for fb, b in found["end"]
             if a["width"] + b["width"] <= o.width + LEAF_FIT]
    if pairs:
        leaves = list(min(pairs, key=lambda p: (round(p[0], 2), round(p[1], 2)))[2:])
    else:
        single = found["start"] + found["end"]
        if not single:
            return []
        leaves = [min(single, key=lambda f: (round(abs(o.width - f[1]["width"]), 2),
                                             round(f[0], 2)))[1]]
    total = sum(leaf["width"] for leaf in leaves)
    if total > o.width:
        for leaf in leaves:
            leaf["width"] = round(leaf["width"] * o.width / total, 4)
    return leaves


def _panels(drawing: CadDrawing, ids: Iterable[str] = ()) -> List[Tuple[XY, XY]]:
    """Door panels drawn as thin closed outlines, as axes.

    Those on a door layer, and those already read as a door's, by id.
    """
    known = set(ids)
    return [axis for p in drawing.prims
            if p.closed and (p.role in (C.DOOR, C.OPENING) or p.id in known)
            for axis in _leaf_axes(p)]


def _slides(o: Opening, wall: Wall, panels: Sequence[Tuple[XY, XY]]
            ) -> Optional[List[Dict[str, object]]]:
    """Whether a sliding door is drawn here, and its leaf if that can be read.

    Two drawings say so without a word. A panel as wide as the opening,
    parked along the wall beside it: a surface slider, whose parking end and
    face are both drawn, or a pocket door when the panel lies inside the wall,
    which leaves its face unsaid. And panels that overlap side by side within
    the opening, one in front of the other: they slide past each other, and
    which of them moves is not drawn. ``None`` when neither is there.
    """
    d, n = wall.direction, wall.normal
    lo, hi = o.offset - o.width / 2.0, o.offset + o.width / 2.0
    parked, inside = [], []
    for a, b in panels:
        ta, ca = [(a[0] - wall.start[0]) * v[0] + (a[1] - wall.start[1]) * v[1] for v in (d, n)]
        tb, cb = [(b[0] - wall.start[0]) * v[0] + (b[1] - wall.start[1]) * v[1] for v in (d, n)]
        t0, t1, c = min(ta, tb), max(ta, tb), (ca + cb) / 2.0
        size = t1 - t0
        if abs(cb - ca) > 0.05 * max(size, 1e-9) or abs(c) > wall.thickness / 2.0 + 0.15:
            continue
        if t0 >= lo - 0.05 and t1 <= hi + 0.05:
            if size >= 0.3 * o.width:
                inside.append((t0, t1, c))
        elif abs(size - o.width) <= 0.15 * o.width:
            if abs(t1 - lo) <= 0.1:
                parked.append(("start", size, c))
            elif abs(t0 - hi) <= 0.1:
                parked.append(("end", size, c))
    if len(parked) == 1 and not inside:
        end, size, c = parked[0]
        if abs(c) < wall.thickness / 2.0 - HOST_CONTACT_TOL:
            return []
        return [_leaf(end, min(size, o.width), "left" if c > 0 else "right", 0.0)]
    inside.sort()
    if len(inside) >= 2 and inside[0][0] - lo <= 0.1 and \
            hi - max(t1 for _t0, t1, _c in inside) <= 0.1 and \
            all(0.0 <= a[1] - b[0] <= 0.35 * o.width and 0.02 <= abs(a[2] - b[2]) <= 0.2
                for a, b in zip(inside, inside[1:])):
        return []
    return None


def settle_operation(o: Opening, wall: Wall, swings: Sequence[Swing],
                     names: Sequence[str], panels: Sequence[Tuple[XY, XY]] = ()) -> None:
    """Record how a door works, as far as the drawing says and no further.

    What is drawn comes before what is written: a swing on a layer called
    ``SLIDING`` is still a swing. A name alone gives the operation without the
    leaves, since it does not say which end or which face.
    """
    o.swing = None
    if o.kind == "window":
        # A door's swing crosses the window beside it; a casement's own is
        # drawn with the glazing.
        swings = [s for s in swings if s.role == C.WINDOW]
    elif o.kind not in ("door", "garage"):
        return
    o.leaves = _swing_leaves(o, wall, swings)
    if o.leaves:
        o.operation = "swing"
        if len(o.leaves) == 2:
            o.swing = "double"
        else:
            leaf = o.leaves[0]
            # Seen from the hinge along the shut leaf, the way it turns.
            o.swing = "left" if (leaf["hinge"] == "start") == (leaf["side"] == "left") \
                else "right"
        return
    named = next((op for op in map(door_operation, names) if op), None)
    slide = _slides(o, wall, panels) if o.kind == "door" and not swings else None
    if slide is not None:
        o.operation, o.swing, o.leaves = "slide", "slide", slide
    elif named == "bifold":
        # Folding is none of the operations the model has; the word is kept.
        o.swing = "bifold"
    elif named == "slide":
        o.operation, o.swing = "slide", "slide"
    elif named == "swing" or (named == "overhead" and o.kind != "window") \
            or (named == "fixed" and o.kind == "window"):
        o.operation = named


def from_inferred(walls: Sequence[Wall],
                  spans: Sequence[Tuple[str, float, float]],
                  existing: Sequence[Opening]) -> List[Opening]:
    """Cut back out the doorways that wall repair closed over.

    :func:`modules.recon.walls.close_collinear_gaps` completes walls across
    doorway-sized gaps so rooms can close, and reports each gap. If those
    reports were dropped the model would gain a door-shaped slab of solid wall
    at every doorway the drawing left open — the room would be enclosed and
    unreachable. So each reported span becomes an opening here, unless
    positive evidence already put one there.
    """
    out: List[Opening] = []
    by_id = {w.id: w for w in walls}
    taken: Dict[str, List[Tuple[float, float]]] = {}
    for o in existing:
        taken.setdefault(o.wall_id, []).append(
            (o.offset - o.width / 2, o.offset + o.width / 2))

    n = len(existing)
    for wall_id, lo, hi in spans:
        w = by_id.get(wall_id)
        if w is None:
            continue
        lo, hi = max(0.0, min(lo, hi)), min(w.length, max(lo, hi))
        width = hi - lo
        if width < WIDTH_BAND[0] or width > WIDTH_BAND[1]:
            continue
        if any(not (hi <= a + 0.05 or lo >= b - 0.05)
               for a, b in taken.get(wall_id, ())):
            continue
        taken.setdefault(wall_id, []).append((lo, hi))
        n += 1
        centre_t = (lo + hi) / 2.0
        op = Opening(
            id="o%d" % n, kind="cased", wall_id=wall_id,
            position=w.point_at(centre_t), offset=round(centre_t, 4),
            width=round(width, 4), height=CASED_HEIGHT, sill_height=0.0,
            thickness=w.thickness, evidence="wall-gap", confidence=0.45,
            classification="unknown_opening", gap_confirmed=True,
        )
        out.append(op)
        w.opening_ids.append(op.id)
    return out


def _face_spans(w: Wall, faces) -> Dict[bool, List[Tuple[float, float]]]:
    """Where each side of a wall is drawn, as distances from the wall's start."""
    d, nrm = w.direction, w.normal
    w_angle = math.degrees(math.atan2(d[1], d[0])) % 180.0
    here = w.point_at(w.length / 2.0)
    u0 = w.start[0] * d[0] + w.start[1] * d[1]
    sides: Dict[bool, List[Tuple[float, float]]] = {True: [], False: []}
    for f in faces or ():
        if abs(((f.angle - w_angle + 90) % 180) - 90) > 2.0:
            continue
        fn = f.normal
        sign = 1.0 if fn[0] * nrm[0] + fn[1] * nrm[1] >= 0 else -1.0
        rel = (f.offset - (here[0] * fn[0] + here[1] * fn[1])) * sign
        if abs(abs(rel) - w.thickness / 2.0) > 0.03:
            continue
        for r0, r1, _pid, _layer in f.rows:
            pa, pb = f.point(r0), f.point(r1)
            a = pa[0] * d[0] + pa[1] * d[1] - u0
            b = pb[0] * d[0] + pb[1] * d[1] - u0
            sides[rel > 0].append((min(a, b), max(a, b)))
    return sides


def from_gaps(walls: Sequence[Wall], faces, existing: Sequence[Opening],
              min_width: float = 0.6, max_width: float = 3.2) -> List[Opening]:
    """Openings nothing explains but the wall's own line work.

    A doorway drawn as nothing but a break in the wall — no swing, no header,
    no jambs — is still a doorway, and building solid wall across it seals the
    room. So every wall is scanned for a span where **both** of its drawn
    faces stop and start again, at a width a person passes through, with
    wall drawn on either side. Both faces, because one broken face is a
    partition teeing in or a drafting break; bounded on both sides, because a
    face that simply ends is the end of the wall.

    Faces are read from their raw segments, not from the joined runs: runs
    are joined across exactly these gaps so that walls come out whole.

    The result is an ``unknown_opening`` — a hole — and never a door: nothing
    says what, if anything, fills it.
    """
    from collections import defaultdict
    out: List[Opening] = []
    taken: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
    for o in existing:
        taken[o.wall_id].append((o.offset - o.width / 2, o.offset + o.width / 2))

    n = len(existing)
    for w in walls:
        if w.length < min_width + 0.4:
            continue
        sides = _face_spans(w, faces)
        if not sides[True] or not sides[False]:
            continue

        def gaps_of(spans):
            merged = _merge_intervals(spans, 0.01)
            return [(a1, b0) for (_a0, a1), (b0, _b1) in zip(merged, merged[1:])
                    if b0 - a1 >= min_width * 0.9]

        for lo_p, hi_p in gaps_of(sides[True]):
            for lo_n, hi_n in gaps_of(sides[False]):
                lo, hi = max(lo_p, lo_n), min(hi_p, hi_n)
                if not (min_width <= hi - lo <= max_width):
                    continue
                if lo < 0.05 or hi > w.length - 0.05:
                    continue
                if any(not (hi <= a + 0.05 or lo >= b - 0.05) for a, b in taken[w.id]):
                    continue
                taken[w.id].append((lo, hi))
                n += 1
                centre_t = (lo + hi) / 2.0
                op = Opening(
                    id="o%d" % n, kind="cased", wall_id=w.id,
                    position=w.point_at(centre_t), offset=round(centre_t, 4),
                    width=round(hi - lo, 4), height=CASED_HEIGHT, sill_height=0.0,
                    thickness=w.thickness, evidence="gap", confidence=0.4,
                    classification="unknown_opening", gap_confirmed=True,
                )
                out.append(op)
                w.opening_ids.append(op.id)
    return out


#: A door drawn beside its hole stands off the wall by no more than this,
#: measured from the wall's face, in metres: a symbol hung on the face of a
#: lining, or frame marks set out from the wall's own line.
GAP_STANDOFF = 0.25


def explain_gaps(openings: List[Opening], evidence: Sequence[Evidence],
                 walls: Sequence[Wall], drawing: CadDrawing, faces=None) -> int:
    """Name the unexplained holes that have a door drawn against them.

    A door is matched to a wall by lying in it. Drawn a little to one side,
    against the face of a lining or on a frame set out from the wall, it finds
    no wall, while the hole it belongs to is found by itself as a break in the
    wall and reported as unknown. The two are one opening when they agree:
    door evidence that found no other place, parallel to the hole, beside it,
    and beginning and ending where the hole does. Agreement at both ends is
    what a neighbouring door or a passing symbol does not have.

    Frame marks facing each other are read here even where they do not meet
    the wall, which a pair in open floor must: the hole vouches for them.
    Given the wall stage's ``faces``, doors standing before a stretch of wall
    that is drawn open open it (:func:`_open_behind`). Returns how many
    openings were named or added.
    """
    holes = [o for o in openings if o.classification == "unknown_opening"
             and o.evidence in ("gap", "wall-gap")]
    if not holes and not faces:
        return 0
    used = {i for o in openings for i in o.source_ids}
    loose = [e for e in evidence if e.kind == "door" and not used & set(e.source_ids)
             and _cue_families(e) & {"swing", "jambs"}]
    marks = [m for m in _jamb_marks(drawing) if m[0].id not in used
             and m[0].role == C.DOOR and m[2] is not None]
    by_id = {w.id: w for w in walls}
    panels = _panels(drawing)
    loose_panels = [p for p in drawing.prims if p.closed and p.id not in used
                    and p.role in _LEAF_ROLES and _leaf_axes(p)]
    named = 0
    for o in holes:
        w = by_id.get(o.wall_id)
        if w is None:
            continue
        d, n = w.direction, w.normal
        lo, hi = o.offset - o.width / 2.0, o.offset + o.width / 2.0

        def local(p: XY) -> XY:
            vx, vy = p[0] - w.start[0], p[1] - w.start[1]
            return (vx * d[0] + vy * d[1], vx * n[0] + vy * n[1])

        reach = w.thickness / 2.0 + GAP_STANDOFF
        best: Optional[Tuple[float, Evidence]] = None
        for e in loose:
            if abs(((e.angle - w.angle_deg + 90) % 180) - 90) > HOST_ANGLE_TOL:
                continue
            t, across = local(e.centre)
            miss = max(abs(t - e.width / 2.0 - lo), abs(t + e.width / 2.0 - hi))
            if abs(across) <= reach and miss <= 0.1 and \
                    (best is None or abs(across) < best[0]):
                best = (abs(across), e)
        if best is None:
            pair = _marks_filling(marks, w, lo, hi, reach, local)
            parked = _parked_beside(loose_panels, w, lo, hi, local) if pair is None else None
            if parked is not None:
                # A panel as wide as the hole, standing along the wall just
                # past its end: it slides across.
                o.kind = "door"
                o.height, o.sill_height = _heights("door")
                o.evidence = "%s+panels" % o.evidence
                o.confidence = 0.75
                o.source_ids = [parked.id]
                o.classification = "door" if o.gap_confirmed else "probable_door"
                settle_operation(o, w, (), _names_of([parked]) if parked.role != C.UNKNOWN else (),
                                 _panels(drawing, [parked.id]))
                used.add(parked.id)
                loose_panels = [p for p in loose_panels if p.id != parked.id]
                named += 1
                continue
            if pair is None:
                continue
            lo, hi, a, b = pair
            e = Evidence(
                id="e_jmb_%s_%s" % (a.id, b.id), centre=w.point_at((lo + hi) / 2.0),
                angle=w.angle_deg % 180.0, width=hi - lo, band=w.thickness, kind="door",
                confidence=0.8, source="jambs", layer=a.layer, source_ids=[a.id, b.id],
                names=_names_of([a, b]))
            # A hole that runs into a corner is measured to the middle of the
            # wall it meets; the frame is where the doorway is.
            o.offset, o.width = round((lo + hi) / 2.0, 4), round(hi - lo, 4)
            o.position = w.point_at(o.offset)
        else:
            e = best[1]
        o.kind = "door"
        o.height, o.sill_height = _heights("door")
        o.evidence = "%s+%s" % (o.evidence, e.source)
        o.confidence = round(min(0.99, e.confidence), 3)
        o.source_ids = list(e.source_ids)
        o.classification = classify_opening("door", e, o.gap_confirmed)
        settle_operation(o, w, e.swings, e.names, panels)
        used |= set(e.source_ids)
        loose = [x for x in loose if not used & set(x.source_ids)]
        marks = [m for m in marks if m[0].id not in used]
        named += 1
    return named + _open_behind(openings, evidence, walls, faces, panels)


def _open_behind(openings: List[Opening], evidence: Sequence[Evidence],
                 walls: Sequence[Wall], faces, panels) -> int:
    """Open a wall behind the doors that are drawn clear of it.

    A door hung on the face of a deep reveal is drawn in no wall at all. When
    two stand side by side the hole is too wide to be found as one doorway
    either, and the wall was built solid across the way through. They belong to
    the wall that the drawing leaves open behind them. Never more than probable:
    that the two go together is read from their positions alone.
    """
    used = {i for o in openings for i in o.source_ids}
    n = len(openings)
    for e in evidence:
        if used & set(e.source_ids):
            continue
        beside = _wall_open_beside(e, walls, faces)
        if beside is None:
            continue
        wall, lo, hi = beside
        if any(o.wall_id == wall.id and lo < o.offset + o.width / 2.0 - 0.05
               and hi > o.offset - o.width / 2.0 + 0.05 for o in openings):
            continue
        height, sill = _heights("door")
        op = Opening(
            id="o%d" % (len(openings) + 1), kind="door", wall_id=wall.id,
            position=wall.point_at((lo + hi) / 2.0), offset=round((lo + hi) / 2.0, 4),
            width=round(hi - lo, 4), height=height, sill_height=sill,
            thickness=wall.thickness, source_ids=list(e.source_ids),
            evidence=e.source, confidence=0.6,
            classification="probable_door", gap_confirmed=True,
        )
        openings.append(op)
        wall.opening_ids.append(op.id)
        settle_operation(op, wall, e.swings, e.names, panels)
        used |= set(e.source_ids)
    return len(openings) - n


def _parked_beside(panels: Sequence[Prim], w: Wall, lo: float, hi: float, local
                   ) -> Optional[Prim]:
    """The one panel standing open beside a hole, as wide as the hole is."""
    out = []
    for p in panels:
        (ta, ca), (tb, cb) = (local(q) for q in _leaf_axes(p)[0])
        t0, t1 = min(ta, tb), max(ta, tb)
        if abs(cb - ca) <= 0.05 * (t1 - t0) and \
                abs(ca + cb) / 2.0 <= w.thickness / 2.0 + 0.15 and \
                abs((t1 - t0) - (hi - lo)) <= 0.15 * (hi - lo) and \
                min(abs(t1 - lo), abs(t0 - hi)) <= 0.1:
            out.append(p)
    return out[0] if len(out) == 1 else None


def _marks_filling(marks, w: Wall, lo: float, hi: float, reach: float, local):
    """The one pair of frame marks that stands at the two ends of a hole."""
    ends: Dict[bool, List[tuple]] = {True: [], False: []}
    slack = w.thickness / 2.0 + 0.05      # a hole measured into a corner
    for prim, centre, angle, across, along in marks:
        if abs(abs(((angle - w.angle_deg + 90) % 180) - 90) - 90.0) > 15.0:
            continue
        t, c = local(centre)
        if abs(c) > reach or across > w.thickness + 0.1:
            continue
        if abs(t - along / 2.0 - lo) <= slack:
            ends[True].append((t, c, along, prim))
        elif abs(t + along / 2.0 - hi) <= slack:
            ends[False].append((t, c, along, prim))
    if len(ends[True]) != 1 or len(ends[False]) != 1:
        return None
    (ta, ca, la, a), (tb, cb, lb, b) = ends[True][0], ends[False][0]
    if abs(ca - cb) > 0.05 or a.layer != b.layer:
        return None
    t0, t1 = max(ta - la / 2.0, lo), min(tb + lb / 2.0, hi)
    if not (NARROW_DOOR <= tb - ta <= JAMB_SPAN[1]):
        return None
    return t0, t1, a, b


def _merge_intervals(iv: Sequence[Tuple[float, float]], gap: float
                     ) -> List[Tuple[float, float]]:
    if not iv:
        return []
    iv = sorted(iv)
    out = [list(iv[0])]
    for a, b in iv[1:]:
        if a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _dedupe_spans(spans: Sequence[Tuple[float, float]]
                  ) -> List[Tuple[float, float]]:
    out: List[Tuple[float, float]] = []
    for lo, hi in sorted(spans):
        if out and lo <= out[-1][1] + 0.05:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


def link_rooms(openings: Sequence[Opening], rooms, walls: Sequence[Wall]) -> None:
    """Record which rooms each opening connects.

    An opening's two sides are the rooms either side of its host wall, which
    is what makes the model navigable: it is the difference between "a hole"
    and "the way from the hall to bedroom 2".
    """
    try:
        from shapely.geometry import Point, Polygon
    except Exception:
        return
    polys = []
    for r in rooms:
        try:
            polys.append((r, Polygon(r.polygon, r.holes)))
        except Exception:
            continue
    by_id = {w.id: w for w in walls}
    for o in openings:
        w = by_id.get(o.wall_id)
        if w is None:
            continue
        n = w.normal
        reach = w.thickness / 2.0 + 0.30
        for sign in (1, -1):
            probe = Point(o.position[0] + n[0] * reach * sign,
                          o.position[1] + n[1] * reach * sign)
            for r, poly in polys:
                if poly.covers(probe) and r.id not in o.rooms:
                    o.rooms.append(r.id)
                    if o.id not in r.opening_ids:
                        r.opening_ids.append(o.id)
                    break
