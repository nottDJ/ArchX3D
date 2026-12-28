"""
ArchX3D — Wall reconstruction from drawn line work
==================================================
Turns the lines a drafter drew into walls that have a thickness, a centreline
and ends that meet.

The mistake this replaces
------------------------
The old engine extruded every line segment on a wall layer into its own box.
That is not a wall system, it is a picture of one. A 150 mm wall is drawn as
*two* lines 150 mm apart, so extruding both gave two paper-thin slabs with a
void between them; a wall drawn as a closed rectangle gave four. Nothing
touched anything, so no room ever closed, and the "building" was a heap of
disconnected sheets — precisely the reported symptom.

The model here
--------------
A wall is a solid with two faces. So the reconstruction runs backwards from
the faces:

1. **Support lines.** Every segment is assigned to a maximal collinear run —
   its *face*. Eleven separate LINE entities along one side of a corridor are
   one face, which is what makes the rest of this tractable.
2. **Pairing.** Two parallel faces, a plausible wall thickness apart, that
   overlap along their shared direction, bound a wall. The overlap span is the
   wall; the midline is its centreline; the separation is its thickness.
   Greedy, best-scoring-first, with each span of each face consumable once —
   which is what lets one long exterior face pair with a 100 mm partition over
   part of its length and a 150 mm wall over the rest.
3. **Single-line fallback.** Some drawings — and most test fixtures — draw
   walls as single centrelines. If pairing explains too little of the wall
   line work, the unpaired runs are taken as centrelines directly, at the
   drawing's modal thickness. This decision is made *globally* and recorded,
   never per-segment, because mixing the two interpretations produces walls
   that are half real and half doubled.
4. **Cleanup.** Centrelines are extended to their true intersections and their
   ends brought together. This is the step that closes rooms: two walls that
   meet at a corner produce overlap spans that stop half a thickness short of
   each other, and without extension every corner of the building has a gap in
   it and no room polygon can ever be found.

Thickness is measured, never assumed. ``CONVENTIONS`` only breaks ties.

Tolerant decisions, exact measurements
--------------------------------------
Everything above compares line work loosely, because drafting is loose: lines
18 mm apart are one face, ends 120 mm apart are one corner. None of those
tolerances may leak into where a wall *stands*. They used to: a face took the
average offset of every line grouped into it, and welding two ends moved both
to their midpoint, which turned each wall a little about its far end. On the
corpus that put one wall face in nine more than a millimetre off the line it
was drawn as, and the worst 100 mm off.

So the rule is:

* **which** lines make a wall is decided with the tolerances above;
* **where** the wall is, and how thick, is then read from those very lines
  (:func:`_trace_lines`), and a face that genuinely steps by more than
  :data:`JOG_TOL` makes two walls, not one wall down the middle;
* after that a wall only ever moves **along its own direction** — lengthened
  to a corner, shortened to a crossing. No step moves it sideways or turns it.

Where a drawing is not consistent enough for that — a step too short to be a
wall of its own — the longer line wins and the difference is reported in
``stats["fit"]``.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import classify as C
from . import curves as CV
from .ir import Wall
from .read import CadDrawing, Prim

XY = Tuple[float, float]
Segment = Tuple[XY, XY]

#: Two faces are "parallel" within this angle, in degrees. Drafters snap to
#: orthogonal, but xref rotation and float error leave small residuals.
ANGLE_TOL_DEG = 1.5

#: Two segments lie on the same support line if their perpendicular offsets
#: differ by less than this, in metres. Must stay well under the thinnest wall
#: (60 mm) or the two faces of a thin partition collapse into one line.
OFFSET_TOL = 0.018

#: Gap along a support line that still counts as the same face, in metres. A
#: wall face is interrupted by every door and window in it; joining across
#: those gaps is what makes one face out of a wall with three windows.
FACE_JOIN_GAP = 1.25

#: A wall is at least this thick and at most this thick, in metres.
THICKNESS_BAND = (0.055, 0.62)

#: Thicknesses outside :data:`THICKNESS_BAND` that a wall can still have, in
#: metres: a glass or cubicle partition, a stone or party wall. Two lines that
#: far apart are not a wall by themselves - 40 mm is a door leaf, 800 mm is a
#: passage - so they are one only where the drawing closes the outline round
#: them (:func:`_outline_pairs`).
THIN_BAND = (0.02, THICKNESS_BAND[0])
THICK_BAND = (THICKNESS_BAND[1], 1.25)

#: Inside a wall drawn with more than two lines, a strip up to this wide is a
#: cavity or insulation, in metres. More is a space with a wall on each side.
CAVITY_MAX = 0.16

#: A line inside a wall runs along at least this share of it.
LAYER_COVER = 0.6

#: Shorter than this and it is a jamb, a wall end cap or a hatch tick, in
#: metres — not a wall.
MIN_WALL_LENGTH = 0.24

#: How far a centreline may be extended to reach an intersection, in metres.
#: Large enough to close a corner of the thickest wall, small enough that two
#: walls a doorway apart are not welded together.
EXTEND_TOL = 0.75

#: Endpoints closer than this become one node, in metres.
SNAP_TOL = 0.12

#: A face that steps sideways by more than this is two faces, in metres. This is
#: the accuracy the model promises: lines closer than this are taken as one.
JOG_TOL = 0.001

#: Below this share of wall line work explained by pairing, the drawing is
#: taken to be drawn in single-line centrelines.
PAIRED_SHARE_FOR_DOUBLE_LINE = 0.30
#: The same where no layer says what is wall: counters, treads and the title
#: block are then in the line work too, and pair with nothing.
PAIRED_SHARE_AMONG_ALL = 0.20

#: Thickness used when a single-line drawing offers no evidence at all.
DEFAULT_THICKNESS = 0.15

#: Exterior walls are the thick ones. A wall at or above this fraction of the
#: drawing's thickest common wall is treated as exterior when it also lies on
#: the envelope.
EXTERIOR_THICKNESS_RATIO = 0.85


# ---------------------------------------------------------------------------
# Faces
# ---------------------------------------------------------------------------

@dataclass
class Face:
    """A maximal collinear run of wall boundary line work.

    ``angle`` is in [0, 180) degrees; ``offset`` is the signed perpendicular
    distance from the origin to the support line. ``runs`` are disjoint
    ``(t0, t1)`` intervals along the line direction, sorted.
    """

    id: str
    angle: float
    offset: float
    runs: List[Tuple[float, float]] = field(default_factory=list)
    source_ids: List[str] = field(default_factory=list)
    layers: List[str] = field(default_factory=list)
    #: ``(t0, t1, prim_id, layer)`` for every segment on the line, so a wall
    #: built from part of the line can cite the entities of *that part*. Two
    #: plans drawn on one sheet share gridlines, and a wall that cited the
    #: whole line claimed the other plan's layer and entities as its own.
    rows: List[Tuple[float, float, str, str]] = field(default_factory=list)
    #: ``(t0, offset at t0, t1, offset at t1)`` for the same segments: where
    #: each was really drawn, which ``offset`` — one figure for the whole
    #: line, good enough to decide what pairs with what — does not say.
    traces: List[Tuple[float, float, float, float]] = field(default_factory=list)

    def param(self, p: XY) -> Tuple[float, float]:
        """``(t, offset)`` of a point in this face's frame."""
        d, n = self.direction, self.normal
        return (p[0] * d[0] + p[1] * d[1], p[0] * n[0] + p[1] * n[1])

    def provenance(self, a: float, b: float, pad: float = 0.02
                   ) -> Tuple[List[str], List[Tuple[str, float]]]:
        """Entity ids and per-layer overlap length for the span ``[a, b]``."""
        lo, hi = min(a, b), max(a, b)
        ids = set()
        by_layer: Dict[str, float] = {}
        for t0, t1, pid, layer in self.rows:
            overlap = min(t1, hi + pad) - max(t0, lo - pad)
            if overlap <= 0:
                continue
            ids.add(pid)
            by_layer[layer] = by_layer.get(layer, 0.0) + overlap
        if not ids:
            return list(self.source_ids), [(l, 0.0) for l in self.layers]
        return sorted(ids), sorted(by_layer.items(), key=lambda kv: (-kv[1], kv[0]))

    @property
    def direction(self) -> XY:
        r = math.radians(self.angle)
        return (math.cos(r), math.sin(r))

    @property
    def normal(self) -> XY:
        r = math.radians(self.angle)
        return (-math.sin(r), math.cos(r))

    def point(self, t: float) -> XY:
        d, n = self.direction, self.normal
        return (d[0] * t + n[0] * self.offset, d[1] * t + n[1] * self.offset)

    @property
    def length(self) -> float:
        return sum(b - a for a, b in self.runs)

    def covers(self, a: float, b: float) -> bool:
        return any(r0 <= a + 1e-6 and b <= r1 + 1e-6 for r0, r1 in self.runs)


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


def _bridge_cover(bridges: Optional[Sequence]):
    """One unioned cover for every bridge, built once per drawing.

    Unioning inside the per-face loop instead meant 494 unions of 101
    polygons on a large sheet, which was most of the wall stage's runtime.
    """
    if not bridges:
        return None
    try:
        from shapely.ops import unary_union
        return unary_union(list(bridges))
    except Exception:
        return None


def _bridge_runs(runs: Sequence[Tuple[float, float]], cover,
                 angle: float, offset: float) -> List[Tuple[float, float]]:
    """Join runs across a gap that a known opening spans.

    The test is on the gap itself rather than on the runs: the segment from
    one run's end to the next run's start must lie inside an opening
    rectangle. A door in the middle of a wall satisfies it; two walls either
    side of a corridor do not, because nothing was drawn across the corridor.
    """
    if len(runs) < 2 or cover is None:
        return list(runs)
    from shapely.geometry import LineString
    r = math.radians(angle)
    d = (math.cos(r), math.sin(r))
    n = (-math.sin(r), math.cos(r))

    def pt(t: float) -> XY:
        return (d[0] * t + n[0] * offset, d[1] * t + n[1] * offset)

    out = [list(runs[0])]
    for a, b in runs[1:]:
        gap = a - out[-1][1]
        joined = False
        if gap > 0:
            span = LineString([pt(out[-1][1] + 1e-4), pt(a - 1e-4)])
            if cover.covers(span):
                joined = True
            else:
                # An opening symbol is often drawn a little inside the
                # structural gap — a frame set in from the jambs — so its
                # rectangle stops a few centimetres short of the wall line at
                # each end. Most of the gap covered, with only a jamb's worth
                # left over at the ends, is still one wall through one hole.
                covered = span.intersection(cover).length
                if covered >= 0.8 * span.length and \
                        span.length - covered <= BRIDGE_SLACK:
                    joined = True
        if joined:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(x, y) for x, y in out]


#: How much of a gap an opening's evidence may leave uncovered and still join
#: the wall across it, in metres — two frame insets.
BRIDGE_SLACK = 0.3

#: A face continues through an opening that starts within this distance of
#: where the face stops, in metres — a frame set in from its jamb.
THROUGH_START = 0.1

#: The farthest a face is continued through openings, in metres: the widest
#: opening the openings stage accepts.
THROUGH_REACH = 7.0

#: A face continues only through an opening running its way, within this
#: angle, in degrees.
THROUGH_ANGLE_TOL = 5.0


def _extend_through(runs: Sequence[Tuple[float, float]], cover,
                    angle: float, offset: float) -> List[Tuple[float, float]]:
    """Continue each run through an opening that begins where the run ends.

    Unlike :func:`_bridge_runs` this needs no line work on the far side: the
    opening itself is the evidence that the wall goes on. It stops where the
    opening stops, and never past the next run.
    """
    if not runs or cover is None:
        return list(runs)
    from shapely.geometry import LineString, Point
    r = math.radians(angle)
    d = (math.cos(r), math.sin(r))
    n = (-math.sin(r), math.cos(r))

    def pt(t: float) -> XY:
        return (d[0] * t + n[0] * offset, d[1] * t + n[1] * offset)

    def reach(t_from: float, t_to: float) -> float:
        span = abs(t_to - t_from)
        if span <= 0.05:
            return 0.0
        probe = LineString([pt(t_from), pt(t_to)])
        hit = probe.intersection(cover)
        best = 0.0
        for g in getattr(hit, "geoms", [hit]):
            if g.is_empty or g.geom_type != "LineString":
                continue
            ends = sorted(probe.project(Point(c)) for c in (g.coords[0], g.coords[-1]))
            if ends[0] <= THROUGH_START:
                best = max(best, ends[1])
        return min(best, span)

    out = [list(x) for x in sorted(runs)]
    for i, run in enumerate(out):
        ahead = out[i + 1][0] if i + 1 < len(out) else run[1] + THROUGH_REACH
        run[1] += reach(run[1], ahead)
        behind = out[i - 1][1] if i > 0 else run[0] - THROUGH_REACH
        run[0] -= reach(run[0], behind)
    return _merge_intervals([(a, b) for a, b in out], 1e-6)


def _subtract(runs: Sequence[Tuple[float, float]], a: float, b: float
              ) -> List[Tuple[float, float]]:
    out: List[Tuple[float, float]] = []
    for r0, r1 in runs:
        if b <= r0 or a >= r1:
            out.append((r0, r1))
            continue
        if r0 < a:
            out.append((r0, a))
        if b < r1:
            out.append((b, r1))
    return [(x, y) for x, y in out if y - x > 1e-9]


def build_faces(prims: Sequence[Prim], *, join_gap: float = FACE_JOIN_GAP,
                bridges: Optional[Sequence] = None,
                through: Optional[Sequence] = None) -> List[Face]:
    """Group segments into maximal collinear runs.

    Clustering is done on angle first and offset second, both greedily over
    sorted values, so a face is never split by an arbitrary bucket boundary
    the way fixed-width binning would split one at 44.99 and 45.01 degrees.

    ``bridges`` are opening rectangles from :mod:`modules.recon.openings`. A
    gap wider than ``join_gap`` is joined anyway when a bridge covers it,
    which is how a wall survives a 4.9 m garage door. Without them the line
    work's gaps and the wall's ends are indistinguishable.

    ``through`` are the openings known to lie along a wall; a face that stops
    at one continues through it (see :func:`_extend_through`).
    """
    cover = _bridge_cover(bridges)
    through_covers: Dict[int, object] = {}

    def through_cover_for(angle: float):
        """The union of the openings that run along ``angle``."""
        key = int(round(angle / ANGLE_TOL_DEG))
        if key not in through_covers:
            through_covers[key] = _bridge_cover([
                poly for poly, a in through or ()
                if abs(((a - angle + 90.0) % 180.0) - 90.0) <= THROUGH_ANGLE_TOL])
        return through_covers[key]
    items: List[Tuple[float, float, float, float, str, str]] = []
    for p in prims:
        for (x0, y0), (x1, y1) in p.segments:
            dx, dy = x1 - x0, y1 - y0
            if abs(dx) < 1e-12 and abs(dy) < 1e-12:
                continue
            ang = math.degrees(math.atan2(dy, dx)) % 180.0
            items.append((ang, x0, y0, x1, y1, p.id, p.layer))  # type: ignore[arg-type]

    if not items:
        return []

    items.sort(key=lambda it: it[0])
    # Wrap-around: 179.5 and 0.2 degrees are 0.7 degrees apart, so the last
    # cluster may belong with the first. Handled after clustering.
    clusters: List[List[tuple]] = [[items[0]]]
    for it in items[1:]:
        if it[0] - clusters[-1][-1][0] <= ANGLE_TOL_DEG:
            clusters[-1].append(it)
        else:
            clusters.append([it])
    if len(clusters) > 1 and (items[0][0] + 180.0 - items[-1][0]) <= ANGLE_TOL_DEG:
        clusters[0].extend(clusters.pop())

    clusters = [part for cluster in clusters for part in _split_directions(cluster)]

    faces: List[Face] = []
    fid = 0
    for cluster in clusters:
        # A representative angle for the whole cluster, length-weighted so a
        # handful of stray short segments cannot tilt a wall run.
        sx = sy = 0.0
        for ang, x0, y0, x1, y1, _pid, _lay in cluster:
            w = math.dist((x0, y0), (x1, y1))
            sx += w * math.cos(2 * math.radians(ang))
            sy += w * math.sin(2 * math.radians(ang))
        angle = (math.degrees(math.atan2(sy, sx)) / 2.0) % 180.0
        r = math.radians(angle)
        d = (math.cos(r), math.sin(r))
        n = (-math.sin(r), math.cos(r))

        rows: List[tuple] = []
        for _ang, x0, y0, x1, y1, pid, lay in cluster:
            o0 = x0 * n[0] + y0 * n[1]
            o1 = x1 * n[0] + y1 * n[1]
            t0 = x0 * d[0] + y0 * d[1]
            t1 = x1 * d[0] + y1 * d[1]
            if t1 < t0:
                t0, o0, t1, o1 = t1, o1, t0, o0
            rows.append(((o0 + o1) / 2.0, t0, t1, pid, lay, o0, o1))
        rows.sort()

        groups: List[List[tuple]] = [[rows[0]]]
        for row in rows[1:]:
            if row[0] - groups[-1][-1][0] <= OFFSET_TOL:
                groups[-1].append(row)
            else:
                groups.append([row])

        for group in groups:
            offset = sum(g[0] for g in group) / len(group)
            runs = _merge_intervals([(g[1], g[2]) for g in group], join_gap)
            if cover is not None:
                runs = _bridge_runs(runs, cover, angle, offset)
            if through:
                runs = _extend_through(runs, through_cover_for(angle), angle, offset)
            fid += 1
            faces.append(Face(
                id="f%d" % fid, angle=angle, offset=offset, runs=runs,
                source_ids=sorted({g[3] for g in group}),
                layers=sorted({g[4] for g in group}),
                rows=[(g[1], g[2], g[3], g[4]) for g in group],
                traces=[(g[1], g[5], g[2], g[6]) for g in group],
            ))
    return faces


#: Line work this close in direction is drawn in one direction, in degrees:
#: a tenth of a millimetre of rounding over a 0.3 m stub.
DIRECTION_TOL = 0.02

#: A direction needs this much line work to count as one the drawing uses, in
#: metres. Less is a stub, and joins the nearest direction that has it.
DIRECTION_SUPPORT = 4.0


def _split_directions(cluster: List[tuple]) -> List[List[tuple]]:
    """Split near-parallel line work into the directions it is really drawn in.

    A site plan sets out each house along its own street, and two streets can
    differ by a degree. Taken as one cluster those houses share an average
    direction neither of them has, and because a face's offset is measured
    from the drawing's origin, half a degree at forty metres is 350 mm.
    """
    items = sorted(((((it[0] - cluster[0][0] + 90.0) % 180.0) - 90.0), n)
                   for n, it in enumerate(cluster))
    groups: List[List[int]] = [[items[0][1]]]
    rel = [items[0][0]]
    for (prev, _), (ang, n) in zip(items, items[1:]):
        if ang - prev <= DIRECTION_TOL:
            groups[-1].append(n)
        else:
            groups.append([n])
            rel.append(ang)
    if len(groups) == 1:
        return [cluster]

    def length(n: int) -> float:
        _a, x0, y0, x1, y1, _p, _l = cluster[n]
        return math.dist((x0, y0), (x1, y1))

    angle_of = dict((n, a) for a, n in items)
    stats = []
    for g in groups:
        total = sum(length(n) for n in g)
        stats.append((total, sum(angle_of[n] * length(n) for n in g) / max(total, 1e-12)))
    major = [i for i, (total, _a) in enumerate(stats) if total >= DIRECTION_SUPPORT]
    if len(major) < 2:
        return [cluster]
    out: Dict[int, List[tuple]] = {i: [] for i in major}
    for i, g in enumerate(groups):
        home = i if i in out else min(major, key=lambda j: (abs(stats[j][1] - stats[i][1]), j))
        out[home].extend(cluster[n] for n in g)
    return [out[i] for i in major]


# ---------------------------------------------------------------------------
# Pairing
# ---------------------------------------------------------------------------

@dataclass
class _Candidate:
    score: float
    thickness: float
    a: Face
    b: Face
    #: The span, along ``a``'s direction. ``b`` may be drawn a fraction of a
    #: degree off ``a``, and its own distances along the line then differ.
    t0: float
    t1: float
    #: Faces drawn inside this wall's thickness: its layers.
    inner: Tuple[Face, ...] = ()

    @property
    def aligned(self) -> bool:
        return self.a.angle == self.b.angle

    def on_b(self, t: float) -> float:
        """Where on ``b`` the point ``t`` along ``a`` lies."""
        return t if self.aligned else self.b.param(self.a.point(t))[0]

    def on_a(self, t: float) -> float:
        return t if self.aligned else self.a.param(self.b.point(t))[0]


def _thickness_plausibility(t: float, modal: Sequence[float],
                            band: Tuple[float, float] = THICKNESS_BAND) -> float:
    """How wall-like a measured separation is, in [0, 1].

    Being near a thickness the *drawing itself* uses repeatedly is the strong
    signal; being near a building convention is a weak tiebreak. Neither is
    allowed to reject a measurement inside the band, because unusual walls
    exist and the drawing is the authority on its own construction.
    """
    lo, hi = band
    if not (lo <= t <= hi):
        return 0.0
    best = 0.55
    for m in modal:
        if m > 0 and abs(t - m) <= max(0.012, 0.06 * m):
            best = max(best, 1.0)
    for c in (0.075, 0.089, 0.100, 0.102, 0.115, 0.125, 0.140, 0.150, 0.152,
              0.178, 0.200, 0.203, 0.229, 0.230, 0.250, 0.254, 0.300, 0.305):
        if abs(t - c) <= 0.012:
            best = max(best, 0.85)
    return best


def _drawn_opposite(c: _Candidate) -> bool:
    """Is there any stretch where both faces of the pair are really drawn?

    A face runs on across an opening, so two lines on *either side* of a
    window — the wall below it on one line, the pier above it on another —
    come out facing each other along the window alone, where neither is
    drawn. That is not a wall as thick as the distance between them; see
    :func:`carry_openings`.
    """
    for a0, a1, _pid, _layer in c.a.rows:
        a0, a1 = max(a0, c.t0), min(a1, c.t1)
        if a1 - a0 <= SNAP_TOL:
            continue
        b0, b1 = sorted((c.on_b(a0), c.on_b(a1)))
        if any(min(r[1], b1) - max(r[0], b0) > SNAP_TOL for r in c.b.rows):
            return True
    return False


def _layers_between(between: Sequence[Face], fa: Face, fb: Face,
                    s: float, e: float, outline: "_Outline"
                    ) -> Optional[Tuple[Face, ...]]:
    """The lines inside a wall drawn with more than two, or ``None``.

    A cavity wall is four lines, a plastered one four, brick with insulation
    and a lining five. Read two at a time they are several thin walls side by
    side with slots between them, and which two are read is chance. They are
    one wall, face to face, when nothing between could be a space: once the
    coats of finish are taken off the outside, every strip but the first and
    the last is no wider than a cavity.

    That alone would also describe a wall with a slot beside it. So each strip
    has to be closed as well: at the jambs and the corners of a wall drawn in
    layers something is drawn across them, while a slot is open to the room.
    """
    if e - s < fb.offset - fa.offset:
        return None
    inner = []
    for f in between:
        cover = sum(max(0.0, min(b, e) - max(a, s)) for a, b in f.runs)
        if cover >= LAYER_COVER * (e - s):
            inner.append(f)
        elif cover > 0.1 * (e - s):
            return None         # something stands in there for part of the way
    if not inner:
        return None
    at = [fa.offset] + [f.offset for f in inner] + [fb.offset]
    strips = [b - a for a, b in zip(at, at[1:])]
    while len(strips) > 1 and strips[0] < THICKNESS_BAND[0]:
        strips.pop(0)
    while len(strips) > 1 and strips[-1] < THICKNESS_BAND[0]:
        strips.pop()
    # Two strips and no finish are as likely a wall and the riser behind it.
    if len(strips) == 2 or any(w > CAVITY_MAX for w in strips[1:-1]):
        return None
    lines = [fa] + inner + [fb]
    total = fb.offset - fa.offset
    if not all(outline.closes(a, b, b.offset - a.offset, s, e, total, share=0.8)
               for a, b in zip(lines, lines[1:])):
        return None
    return tuple(inner)


class _Outline:
    """What the wall line work closes off, worked out when first asked."""

    def __init__(self, prims: Sequence[Prim], names: Sequence[XY] = ()):
        self.prims, self.names = prims, names
        self._cells: Optional[list] = None
        self._tree = None
        self._named: set = set()

    def _build(self) -> None:
        from shapely import polygonize as polygonize_all, union_all
        from shapely.geometry import LineString, Point
        from shapely.strtree import STRtree
        self._cells = []
        lines = [LineString(seg) for p in self.prims for seg in p.segments
                 if math.dist(*seg) > 1e-6]
        if not lines:
            return
        noded = union_all(lines, grid_size=1e-4)
        self._cells = [c for c in polygonize_all(
            list(getattr(noded, "geoms", [noded]))).geoms if c.area > 1e-4]
        if self._cells:
            self._tree = STRtree(self._cells)
            for p in (Point(*n) for n in self.names):
                self._named |= {int(k) for k in self._tree.query(p)
                                if self._cells[int(k)].contains(p)}

    def closed(self, fa: Face, fb: Face, t: float, s: float, e: float,
               broadest: float) -> Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]:
        """``(closed, open)``: which stretches of the strip between two faces
        lie inside cells no broader, on average, than ``broadest``, with no name
        written in them, and which do not.

        Only where both faces are really drawn. A face runs on across openings,
        where the strip is neither.
        """
        from shapely.geometry import LineString
        if self._cells is None:
            self._build()
        if self._tree is None:
            return [], []
        inside: List[Tuple[float, float]] = []
        drawn: List[Tuple[float, float]] = []
        n, d = fa.normal, fa.direction
        for a0, a1, _pid, _l in fa.rows:
            if a1 <= s or a0 >= e:
                continue
            for b0, b1, _pid2, _l2 in fb.rows:
                lo, hi = max(a0, b0, s), min(a1, b1, e)
                if hi - lo < 0.02:
                    continue
                drawn.append((lo, hi))
                mid = LineString([_shift(fa.point(lo), n, t / 2.0),
                                  _shift(fa.point(hi), n, t / 2.0)])
                # A wall that tees in closes the strip off into more than one.
                for k in self._tree.query(mid):
                    k, c = int(k), self._cells[int(k)]
                    if k in self._named or 2.0 * c.area / c.length > 1.05 * broadest:
                        continue
                    cut = c.intersection(mid)
                    for g in getattr(cut, "geoms", [cut]):
                        if g.geom_type == "LineString" and g.length > 1e-6:
                            at = [p[0] * d[0] + p[1] * d[1] for p in g.coords]
                            inside.append((min(at), max(at)))
        inside = _merge_intervals(inside, 0.03)
        outside = _merge_intervals(drawn, 1e-6)
        for lo, hi in inside:
            outside = _subtract(outside, lo, hi)
        return inside, [r for r in outside if r[1] - r[0] > 0.05]

    def closes(self, fa: Face, fb: Face, t: float, s: float, e: float,
               broadest: float, share: float) -> bool:
        """Is at least ``share`` of the strip closed?"""
        inside, outside = self.closed(fa, fb, t, s, e, broadest)
        got = sum(b - a for a, b in inside)
        return got > 0.0 and got >= share * (got + sum(b - a for a, b in outside))

    def closed_span(self, fa: Face, fb: Face, t: float, s: float, e: float,
                    broadest: float, least: float) -> Optional[Tuple[float, float]]:
        """The longest run of the strip that is closed wherever it is drawn, if
        at least ``least`` metres of it are."""
        inside, outside = self.closed(fa, fb, t, s, e, broadest)
        runs: List[List[Tuple[float, float]]] = []
        for r in inside:
            if runs and not any(runs[-1][-1][1] - 1e-6 <= o[0] and o[1] <= r[0] + 1e-6
                                for o in outside):
                runs[-1].append(r)
            else:
                runs.append([r])
        if not runs:
            return None
        best = max(runs, key=lambda run: sum(b - a for a, b in run))
        return (best[0][0], best[-1][1]) \
            if sum(b - a for a, b in best) >= least else None


def pair_faces(faces: Sequence[Face], *, modal: Sequence[float] = (),
               min_length: float = MIN_WALL_LENGTH,
               band: Tuple[float, float] = THICKNESS_BAND, accept=None,
               outline: Optional[_Outline] = None,
               ) -> Tuple[List[_Candidate], Dict[str, List[Tuple[float, float]]]]:
    """Match opposing faces into wall spans, best first.

    Returns the accepted pairings and the line work each face has left over.
    The leftovers matter as much as the matches: they are what the single-line
    fallback and the diagnostics work from.

    ``band`` is how far apart two faces may be, and ``accept(a, b, thickness,
    t0, t1)``, given, says what part of each pair is a wall, or ``None``.
    ``outline`` is what the line work closes off; without it no wall is read as
    drawn in layers.
    """
    frames: Dict[float, List[Face]] = {}
    for f in faces:
        frames.setdefault(f.angle, []).append(f)

    lo, hi = band
    cands: List[_Candidate] = []

    def consider(fa: Face, fb: Face, t: float, s: float, e: float,
                 between: Sequence[Face] = ()) -> None:
        if e - s < min_length:
            return
        plaus = _thickness_plausibility(t, modal, band)
        if plaus <= 0.0:
            return
        if accept is not None:
            span = accept(fa, fb, t, s, e)
            if span is None or span[1] - span[0] < min_length:
                return
            s, e = span
        inner = _layers_between(between, fa, fb, s, e, outline) \
            if between and outline is not None else None
        # A wall in layers outranks any two of its own lines.
        cands.append(_Candidate(score=(e - s) * (2.0 + t if inner else plaus), thickness=t,
                                a=fa, b=fb, t0=s, t1=e, inner=inner or ()))

    for group in frames.values():
        # One direction: offsets from the origin are directly comparable.
        group.sort(key=lambda f: f.offset)
        for i, fa in enumerate(group):
            for j in range(i + 1, len(group)):
                fb = group[j]
                t = fb.offset - fa.offset
                if t > hi:
                    break
                if t < lo:
                    continue
                for a0, a1 in fa.runs:
                    for b0, b1 in fb.runs:
                        if min(a1, b1) - max(a0, b0) >= min_length:
                            consider(fa, fb, t, max(a0, b0), min(a1, b1), group[i + 1:j])
    angles = sorted(frames)
    for i, aa in enumerate(angles):
        for ab in angles[i + 1:]:
            if abs(((aa - ab + 90.0) % 180.0) - 90.0) > ANGLE_TOL_DEG:
                continue
            # Two directions a fraction of a degree apart. Their offsets are
            # measured from the drawing's origin along different normals, so
            # the separation has to be taken where the two lines are.
            for fb in frames[ab]:
                ends = [(fa_t, fb.point(fa_t)) for run in fb.runs for fa_t in run]
                for fa in frames[aa]:
                    for k in range(0, len(ends), 2):
                        (tb0, ob0), (tb1, ob1) = sorted(
                            (fa.param(ends[k][1]), fa.param(ends[k + 1][1])))
                        if min(ob0, ob1) - fa.offset > hi or \
                                fa.offset - max(ob0, ob1) > hi or tb1 - tb0 < 1e-9:
                            continue
                        for a0, a1 in fa.runs:
                            s, e = max(a0, tb0), min(a1, tb1)
                            if e - s < min_length:
                                continue
                            mid = ((s + e) / 2.0 - tb0) / (tb1 - tb0)
                            t = abs(ob0 + (ob1 - ob0) * mid - fa.offset)
                            if lo <= t <= hi:
                                consider(fa, fb, t, s, e)

    cands.sort(key=lambda c: -c.score)
    remaining: Dict[str, List[Tuple[float, float]]] = {
        f.id: list(f.runs) for f in faces}
    accepted: List[_Candidate] = []
    for c in cands:
        # The span must still be available on *both* faces. Taking the largest
        # still-free sub-span rather than rejecting outright keeps a long wall
        # that a short partition already claimed a metre of.
        free_a = [iv for iv in remaining[c.a.id]
                  if min(iv[1], c.t1) - max(iv[0], c.t0) >= min_length]
        free_b = [tuple(sorted((c.on_a(iv[0]), c.on_a(iv[1]))))
                  for iv in remaining[c.b.id]]
        free_b = [iv for iv in free_b
                  if min(iv[1], c.t1) - max(iv[0], c.t0) >= min_length]
        if not free_a or not free_b:
            continue
        for ia in free_a:
            for ib in free_b:
                s = max(c.t0, ia[0], ib[0])
                e = min(c.t1, ia[1], ib[1])
                if e - s < min_length:
                    continue
                accepted.append(_Candidate(score=(e - s) * (c.score / max(c.t1 - c.t0, 1e-9)),
                                           thickness=c.thickness, a=c.a, b=c.b,
                                           t0=s, t1=e, inner=c.inner))
                for f in c.inner:
                    # Its layers are spoken for, and past each end too, where
                    # they turn the corner a leaf later than the face does.
                    remaining[f.id] = _subtract(remaining[f.id], s - c.thickness,
                                                e + c.thickness)
                remaining[c.a.id] = _subtract(remaining[c.a.id], s, e)
                remaining[c.b.id] = _subtract(remaining[c.b.id],
                                              *sorted((c.on_b(s), c.on_b(e))))
    return accepted, remaining


def _outline_pairs(faces: Sequence[Face], leftovers: Dict[str, List[Tuple[float, float]]],
                   outline: _Outline, modal: Sequence[float],
                   accepted: Sequence[_Candidate]) -> List[_Candidate]:
    """Walls too thin or too thick to be told by their two lines alone.

    A 700 mm stone wall, the party wall of a semi and a 38 mm cubicle partition
    are all drawn as what they are, a closed outline with wall inside it. So
    the line work no ordinary pair wanted is paired again outside the usual
    band, and a pair counts only where the strip between its lines lies inside
    one closed cell of the drawing's own line work.

    For the thick ones the cell must also be a wall and not a room: no broader
    on average than the wall claimed, with no name written in it. A cupboard as
    narrow as that does not get this far. Its sides are the faces of the walls
    round it, and those have been paired already.
    """
    left = []
    for f in faces:
        runs = [r for r in leftovers.get(f.id, ()) if r[1] - r[0] >= MIN_WALL_LENGTH]
        if runs:
            left.append(Face(id=f.id, angle=f.angle, offset=f.offset, runs=runs,
                             source_ids=f.source_ids, layers=f.layers, rows=f.rows,
                             traces=f.traces))
    if len(left) < 2:
        return []
    by_angle: Dict[float, List[Face]] = {}
    for f in left:
        by_angle.setdefault(f.angle, []).append(f)

    def possible(band: Tuple[float, float]) -> bool:
        for group in by_angle.values():
            group.sort(key=lambda f: f.offset)
            for i, fa in enumerate(group):
                for fb in group[i + 1:]:
                    if fb.offset - fa.offset > band[1]:
                        break
                    if fb.offset - fa.offset >= band[0]:
                        return True
        return False

    bands = [b for b in (THICK_BAND, THIN_BAND) if possible(b)]
    if not bands:
        return []

    def in_one_outline(fa: Face, fb: Face, t: float, s: float, e: float
                       ) -> Optional[Tuple[float, float]]:
        # Only as far as it is closed: these faces have been run on through the
        # openings beside them, and nothing else says a wall this thick goes on.
        if t <= THICKNESS_BAND[0]:
            return outline.closed_span(fa, fb, t, s, e, math.inf, MIN_WALL_LENGTH)
        # A wall is longer than it is thick; the pier between two windows is
        # that the other way round, and is found as the wall it is part of.
        return outline.closed_span(fa, fb, t, s, e, t, t)

    found: List[_Candidate] = []
    for band in bands:
        got, remaining = pair_faces(left, modal=modal, band=band, accept=in_one_outline)
        for f in left:
            f.runs = [r for r in remaining[f.id] if r[1] - r[0] >= MIN_WALL_LENGTH]
        found += got
    # The frame or the glass of an opening is a thin closed outline as well. It
    # lies in the line of the wall it is in.
    solid = [c for c in list(accepted) + found if c.thickness >= THICKNESS_BAND[0]]

    def in_an_opening(c: _Candidate) -> bool:
        p, q = (_shift(c.a.point(t), c.a.normal, c.thickness / 2.0) for t in (c.t0, c.t1))
        for w in solid:
            (t0, o0), (t1, o1) = w.a.param(p), w.a.param(q)
            across = [o - w.a.offset for o in (o0, o1)]
            if abs(across[0] - across[1]) > 0.01 or \
                    not -0.01 <= across[0] <= w.thickness + 0.01:
                continue
            t0, t1 = sorted((t0, t1))
            if min(t1, w.t1) - max(t0, w.t0) > 0.5 * (t1 - t0) or \
                    min(abs(t0 - w.t1), abs(w.t0 - t1)) < 0.06:
                return True
        return False

    return [c for c in found if c.thickness >= THICKNESS_BAND[0] or not in_an_opening(c)]


# ---------------------------------------------------------------------------
# Where the faces really are
# ---------------------------------------------------------------------------

#: ``(t, offset, slope)`` — the line ``offset + slope * (x - t)`` in a face's
#: own frame.
TraceLine = Tuple[float, float, float]


def _line_at(line: TraceLine, t: float) -> float:
    return line[1] + line[2] * (t - line[0])


def _fit_traces(traces: Sequence[Tuple[float, float, float, float]]) -> TraceLine:
    """The straight line through some drawn segments, longer ones counting more."""
    w = st = so = 0.0
    for t0, o0, t1, o1 in traces:
        k = max(t1 - t0, 1e-9)
        w += 2 * k
        st += k * (t0 + t1)
        so += k * (o0 + o1)
    tm, om = st / w, so / w
    lo = min(tr[0] for tr in traces)
    hi = max(tr[2] for tr in traces)
    slope = 0.0
    if hi - lo >= 1.0:
        # A stub shorter than this says where it is but not which way it
        # runs: a tenth of a millimetre of rounding would turn it.
        num = den = 0.0
        for t0, o0, t1, o1 in traces:
            k = max(t1 - t0, 1e-9)
            for t, o in ((t0, o0), (t1, o1)):
                num += k * (t - tm) * (o - om)
                den += k * (t - tm) ** 2
        slope = num / den if den > 1e-12 else 0.0
    return (tm, om, slope)


def _trace_lines(face: Face, lo: float, hi: float, clear: float
                 ) -> Tuple[List[Tuple[float, float, TraceLine]], float]:
    """The straight lines the face was drawn as across ``[lo, hi]``.

    Returns ``(from, to, line)`` pieces covering the span, and the worst
    distance of any drawn segment from the piece standing in for it. Usually
    one piece and no distance. A face that steps gives one piece either side
    of the step.

    Where the step is hidden by an opening — one pier 10 mm out of line with
    the other — the change is put ``clear`` inside a pier rather than at the
    jamb, so that the opening stays whole in one wall.
    """
    traces = [tr for tr in face.traces if min(tr[2], hi) - max(tr[0], lo) > 1e-6]
    if not traces:
        if not face.traces:
            return [(lo, hi, (lo, face.offset, 0.0))], 0.0
        near = min(face.traces, key=lambda tr: max(tr[0] - hi, lo - tr[2]))
        return [(lo, hi, _fit_traces([near]))], 0.0
    whole = _fit_traces(traces)
    if all(abs(o - _line_at(whole, t)) <= JOG_TOL
           for t0, o0, t1, o1 in traces for t, o in ((t0, o0), (t1, o1))):
        return [(lo, hi, whole)], 0.0

    def fits(members) -> Optional[TraceLine]:
        line = _fit_traces(members)
        ok = all(abs(o - _line_at(line, t)) <= JOG_TOL
                 for t0, o0, t1, o1 in members for t, o in ((t0, o0), (t1, o1)))
        return line if ok else None

    groups: List[List[tuple]] = []
    lines: List[TraceLine] = []
    owner: List[Tuple[float, float, int]] = []
    for tr in sorted(traces, key=lambda tr: (tr[0] - tr[2], tr)):
        for k, members in enumerate(groups):
            line = fits(members + [tr])
            if line is not None:
                members.append(tr)
                lines[k] = line
                break
        else:
            k = len(groups)
            groups.append([tr])
            lines.append(_fit_traces([tr]))
        owner.append((max(tr[0], lo), min(tr[2], hi), k))
    weight = [sum(min(tr[2], hi) - max(tr[0], lo) for tr in g) for g in groups]

    # Which line each stretch of the span is drawn on. Where two lines
    # overlap the one drawn over more of the span wins.
    cuts = sorted({t for a, b, _k in owner for t in (a, b)})
    stretches: List[List[float]] = []       # [from, to, line index]
    for a, b in zip(cuts, cuts[1:]):
        if b - a < 1e-9:
            continue
        here = [k for t0, t1, k in owner if t0 <= a + 1e-9 and t1 >= b - 1e-9]
        if not here:
            continue
        k = max(here, key=lambda i: (weight[i], -i))
        if stretches and stretches[-1][2] == k:
            stretches[-1][1] = b
        else:
            stretches.append([a, b, k])

    # A stretch too short to be a wall of its own takes the line beside it.
    while len(stretches) > 1:
        i = min(range(len(stretches)), key=lambda j: stretches[j][1] - stretches[j][0])
        if stretches[i][1] - stretches[i][0] >= MIN_WALL_LENGTH + clear:
            break
        beside = [j for j in (i - 1, i + 1) if 0 <= j < len(stretches)]
        j = max(beside, key=lambda m: weight[int(stretches[m][2])])
        stretches[j][0] = min(stretches[j][0], stretches[i][0])
        stretches[j][1] = max(stretches[j][1], stretches[i][1])
        del stretches[i]
        merged: List[List[float]] = []
        for s in stretches:
            if merged and merged[-1][2] == s[2]:
                merged[-1][1] = s[1]
            else:
                merged.append(s)
        stretches = merged

    pieces: List[Tuple[float, float, TraceLine]] = []
    start = lo
    for left, right in zip(stretches, stretches[1:]):
        if right[0] - left[1] <= 0.02:
            at = right[0]
        elif left[1] - left[0] >= right[1] - right[0]:
            at = left[1] - clear
        else:
            at = right[0] + clear
        pieces.append((start, at, lines[int(left[2])]))
        start = at
    pieces.append((start, hi, lines[int(stretches[-1][2])]))
    return pieces, _worst_misfit(pieces, traces, lo, hi)


def _worst_misfit(pieces, traces, lo: float, hi: float) -> float:
    worst = 0.0
    for a, b, line in pieces:
        for t0, o0, t1, o1 in traces:
            s, e = max(a, t0, lo), min(b, t1, hi)
            if e - s <= 0.005:
                continue
            k = (o1 - o0) / (t1 - t0) if t1 - t0 > 1e-9 else 0.0
            for t in (s, e):
                worst = max(worst, abs(o0 + k * (t - t0) - _line_at(line, t)))
    return worst


def _measured_walls(c: _Candidate) -> Tuple[List[Tuple[XY, XY, float, float, float]], float]:
    """The walls one accepted pairing really is.

    ``(start, end, thickness, t0, t1)`` for each, read from the line work the
    two faces were drawn with: the centreline midway between them and the
    thickness between them, *there* — not the averages the pairing was decided
    on. More than one when a face steps.
    """
    clear = c.thickness / 2.0 + 0.03
    pieces_a, off_a = _trace_lines(c.a, c.t0, c.t1, clear)
    b0, b1 = sorted((c.on_b(c.t0), c.on_b(c.t1)))
    pieces_b, off_b = _trace_lines(c.b, b0, b1, clear)
    if not c.aligned:
        def moved(piece):
            s, e, line = piece
            p = c.a.param(_on(c.b, s, line))
            q = c.a.param(_on(c.b, e, line))
            p, q = sorted((p, q))
            slope = (q[1] - p[1]) / (q[0] - p[0]) if q[0] - p[0] > 1e-9 else 0.0
            return (p[0], q[0], (p[0], p[1], slope))
        pieces_b = sorted(moved(p) for p in pieces_b)

    cuts = [c.t0]
    for t in sorted([p[1] for p in pieces_a[:-1]] + [p[1] for p in pieces_b[:-1]]):
        if t - cuts[-1] >= MIN_WALL_LENGTH and c.t1 - t >= MIN_WALL_LENGTH:
            cuts.append(t)
    cuts.append(c.t1)

    def line_over(pieces, s: float, e: float) -> TraceLine:
        return max(pieces, key=lambda p: min(p[1], e) - max(p[0], s))[2]

    out = []
    worst = max(off_a, off_b)
    for s, e in zip(cuts, cuts[1:]):
        la, lb = line_over(pieces_a, s, e), line_over(pieces_b, s, e)
        a0, a1 = _line_at(la, s), _line_at(la, e)
        o0, o1 = _line_at(lb, s), _line_at(lb, e)
        for pieces, own in ((pieces_a, la), (pieces_b, lb)):
            for p0, p1, line in pieces:
                lo, hi = max(p0, s), min(p1, e)
                if hi - lo > 0.005:
                    worst = max(worst, *(abs(_line_at(line, t) - _line_at(own, t))
                                         for t in (lo, hi)))
        # Two faces not quite parallel: thickness is taken halfway along.
        thickness = abs((o0 + o1) - (a0 + a1)) / 2.0
        worst = max(worst, abs(abs(o0 - a0) - thickness) / 2.0)
        out.append((_on(c.a, s, (s, (a0 + o0) / 2.0, 0.0)),
                    _on(c.a, e, (e, (a1 + o1) / 2.0, 0.0)), thickness, s, e))
    return out, worst


def _on(face: Face, t: float, line: TraceLine) -> XY:
    """The point ``t`` along a face's direction on one of its drawn lines."""
    d, n = face.direction, face.normal
    o = _line_at(line, t)
    return (d[0] * t + n[0] * o, d[1] * t + n[1] * o)


# ---------------------------------------------------------------------------
# Centreline cleanup
# ---------------------------------------------------------------------------

def _as_line(w: Wall) -> Tuple[XY, XY, float]:
    return w.start, w.end, w.length


def _intersect(p1: XY, p2: XY, p3: XY, p4: XY) -> Optional[Tuple[float, float, XY]]:
    """Parametric intersection of two infinite lines, or None if parallel."""
    x1, y1 = p1
    x2, y2 = p2
    x3, y3 = p3
    x4, y4 = p4
    d = (x2 - x1) * (y4 - y3) - (y2 - y1) * (x4 - x3)
    if abs(d) < 1e-12:
        return None
    t = ((x3 - x1) * (y4 - y3) - (y3 - y1) * (x4 - x3)) / d
    u = ((x3 - x1) * (y2 - y1) - (y3 - y1) * (x2 - x1)) / d
    return t, u, (x1 + t * (x2 - x1), y1 + t * (y2 - y1))


def drop_embedded(walls: List[Wall], tol: float = 0.02) -> List[Wall]:
    """Remove "walls" that lie wholly inside a thicker wall.

    The two jamb lines of a narrow pier between a door and a window face each
    other a pier's width apart, so they pair like a thin wall — one that runs
    straight across the thick wall it is part of. No real wall is drawn
    inside another; once extended to its neighbours it would cut the thick
    wall in two and seal a sliver room.
    """
    out = []
    for w in walls:
        inside = False
        for v in walls:
            if v is w or v.thickness <= w.thickness + 1e-6 or v.length < 1e-9:
                continue
            d = v.direction
            ok = True
            for p in (w.start, w.end):
                vx, vy = p[0] - v.start[0], p[1] - v.start[1]
                t = vx * d[0] + vy * d[1]
                if not (-tol <= t <= v.length + tol) or \
                        abs(-vx * d[1] + vy * d[0]) > v.thickness / 2.0 + tol:
                    ok = False
                    break
            if ok:
                inside = True
                break
        if not inside:
            out.append(w)
    return out


def _continues(a: Wall, b: Wall) -> bool:
    """Whether ``b`` is drawn on ``a``'s line and is as thick, to the millimetre."""
    if abs(a.thickness - b.thickness) > JOG_TOL:
        return False
    d = a.direction
    return all(abs((p[1] - a.start[1]) * d[0] - (p[0] - a.start[0]) * d[1]) <= JOG_TOL
               for p in (b.start, b.end))


def _extent_along(a: Wall, b: Wall) -> Tuple[float, float]:
    """Where ``b`` lies along ``a``, as distances from ``a``'s start."""
    d = a.direction
    t = [(p[0] - a.start[0]) * d[0] + (p[1] - a.start[1]) * d[1] for p in (b.start, b.end)]
    return min(t), max(t)


def _span(w: Wall, lo: float, hi: float) -> None:
    """Set a wall's ends to two points of its own line."""
    w.start, w.end = w.point_at(lo), w.point_at(hi)


def merge_collinear(walls: List[Wall]) -> List[Wall]:
    """Join walls that lie on one line and touch, so a run is one wall.

    Pairing produces a separate span wherever the opposing face changed, which
    splits one continuous wall into three whenever a partition tees into it.
    Those pieces have the same centreline and thickness and should be one wall
    with one set of openings.

    "The same" is to the millimetre. Pieces that merely nearly agree used to
    be joined along their average, which moved both; they are two walls, and
    they meet end to end.
    """
    if len(walls) < 2:
        return walls
    order = {id(w): n for n, w in enumerate(walls)}
    grid = _WallGrid(walls, lambda w: SNAP_TOL + 0.01)
    gone: set = set()
    # Longest first, and each keeps its own line, so joining never drifts.
    for w in sorted(walls, key=lambda w: -w.length):
        if id(w) in gone or w.length < 1e-9:
            continue
        grew = True
        while grew:
            grew = False
            x0, x1 = sorted((w.start[0], w.end[0]))
            y0, y1 = sorted((w.start[1], w.end[1]))
            for o in grid.near(x0 - SNAP_TOL, y0 - SNAP_TOL, x1 + SNAP_TOL, y1 + SNAP_TOL):
                if o is w or id(o) in gone or not _continues(w, o):
                    continue
                lo, hi = _extent_along(w, o)
                if lo > w.length + SNAP_TOL or hi < -SNAP_TOL:
                    continue
                gone.add(id(o))
                w.source_ids = sorted(set(w.source_ids) | set(o.source_ids))
                if lo < 0.0 or hi > w.length:
                    _span(w, min(lo, 0.0), max(hi, w.length))
                    grew = True
    return sorted((w for w in walls if id(w) not in gone), key=lambda w: order[id(w)])


#: A gap between two collinear wall centrelines up to this wide is a doorway,
#: in metres. Beyond it the two are separate walls with a space between them.
MAX_DOORWAY_GAP = 1.7


def close_collinear_gaps(walls: List[Wall], max_gap: float = MAX_DOORWAY_GAP
                         ) -> List[Tuple[str, float, float]]:
    """Join collinear walls across a doorway-sized gap, and report the gap.

    This runs on centrelines, not on line work, and that is what makes it
    safe. By this point the two pieces are known to be walls — each was built
    from its own matched pair of faces — and they are known to be collinear
    and the same thickness. Two such pieces with a metre between them are one
    wall with a door in it; there is no other construction they could be.

    The gaps are returned rather than swallowed, so each becomes an opening
    and the wall ends up with a hole in it instead of being quietly made
    solid. A drawing whose door layer says nothing still gets its doorways.
    """
    if len(walls) < 2:
        return []
    #: The gaps closed, as points on the plan: a wall that closes a second gap
    #: at its other end has a new start, and offsets from the old one are wrong.
    spans: List[Tuple[Wall, XY, XY]] = []

    ends = _free_ends(walls)
    by_angle: Dict[int, List[Wall]] = {}
    for w in walls:
        by_angle.setdefault(int(round((w.angle_deg % 180.0) / ANGLE_TOL_DEG)), []).append(w)

    absorbed: set = set()
    for key in sorted(by_angle):
        group = [w for k in (key - 1, key, key + 1) for w in by_angle.get(k, [])]
        for i, a in enumerate(group):
            if a.id in absorbed:
                continue
            for b in group[i + 1:]:
                if b.id in absorbed or a.id in absorbed:
                    continue
                if abs(((a.angle_deg - b.angle_deg + 90) % 180) - 90) > ANGLE_TOL_DEG:
                    continue
                if abs(a.thickness - b.thickness) > 0.35 * max(a.thickness, b.thickness):
                    continue
                r = math.radians(a.angle_deg % 180.0)
                d = (math.cos(r), math.sin(r))
                n = (-math.sin(r), math.cos(r))
                oa = a.start[0] * n[0] + a.start[1] * n[1]
                ob = b.start[0] * n[0] + b.start[1] * n[1]
                # Same wall line if the two solid bands still overlap across
                # the wall. That is the geometric statement of "one wall",
                # and it holds where a 230 mm wall continues as a 115 mm one
                # flush on a face, which a fraction-of-thickness test does not.
                if abs(oa - ob) > (a.thickness + b.thickness) / 2.0:
                    continue
                ta = sorted((a.start[0] * d[0] + a.start[1] * d[1],
                             a.end[0] * d[0] + a.end[1] * d[1]))
                tb = sorted((b.start[0] * d[0] + b.start[1] * d[1],
                             b.end[0] * d[0] + b.end[1] * d[1]))
                if tb[0] < ta[0]:
                    ta, tb = tb, ta
                gap = tb[0] - ta[1]
                if not (0.0 < gap <= max_gap):
                    continue
                # Both ends facing the gap must be free. A tee joining here
                # means the wall genuinely stops and another begins.
                pa = (d[0] * ta[1] + n[0] * oa, d[1] * ta[1] + n[1] * oa)
                pb = (d[0] * tb[0] + n[0] * ob, d[1] * tb[0] + n[1] * ob)
                if not (_is_free(ends, pa) and _is_free(ends, pb)):
                    continue

                keep, drop = (a, b) if a.length >= b.length else (b, a)
                lo, hi = _extent_along(keep, drop)
                before = lo < 0.0       # the gap is ahead of the kept wall's start
                near = hi if before else lo
                far = lo if before else hi
                edge = 0.0 if before else keep.length
                sign = -1.0 if before else 1.0
                p_edge, p_near = keep.point_at(edge), keep.point_at(near)
                clear = max(keep.thickness, drop.thickness) / 2.0 + 0.03
                p_drop = drop.start if math.dist(drop.start, p_near) < \
                    math.dist(drop.end, p_near) else drop.end
                p_keep = keep.start if before else keep.end
                if _continues(keep, drop) or drop.length < clear + MIN_WALL_LENGTH:
                    # One wall with a hole in it, along the longer piece's line.
                    reach = far
                    absorbed.add(drop.id)
                    keep.source_ids = sorted(set(keep.source_ids) | set(drop.source_ids))
                else:
                    # The far side of the doorway is drawn on another line, or
                    # another thickness. Both are kept as drawn: the longer
                    # wall carries the doorway and hands over just past it.
                    reach = near + sign * clear
                    dd = drop.direction
                    if p_drop == drop.start:
                        moved = (drop.start[0] + dd[0] * clear, drop.start[1] + dd[1] * clear)
                        drop.start = moved
                    else:
                        moved = (drop.end[0] - dd[0] * clear, drop.end[1] - dd[1] * clear)
                        drop.end = moved
                    _move_end(ends, p_drop, moved)
                new = keep.point_at(reach)
                if before:
                    keep.start = new
                else:
                    keep.end = new
                _move_end(ends, p_keep, new)
                # Doorways already closed in a wall that is now part of another.
                spans = [(keep if w.id in absorbed and w is drop else w, p, q)
                         for w, p, q in spans]
                spans.append((keep, p_edge, p_near))

    if absorbed:
        walls[:] = [w for w in walls if w.id not in absorbed]
    by_id = {w.id: w for w in walls}
    for wid, lo, hi in _close_end_doorways(walls, max_gap):
        w = by_id[wid]
        spans.append((w, w.point_at(lo), w.point_at(hi)))
    return [(w.id, *_project_span(w, p, q)) for w, p, q in spans
            if w.id not in absorbed]


def _project_span(w: Wall, p: XY, q: XY) -> Tuple[float, float]:
    """Two points of a wall's line as offsets from its start, in order."""
    d = w.direction
    a = (p[0] - w.start[0]) * d[0] + (p[1] - w.start[1]) * d[1]
    b = (q[0] - w.start[0]) * d[0] + (q[1] - w.start[1]) * d[1]
    return min(a, b), max(a, b)


def _close_end_doorways(walls: List[Wall], max_gap: float
                        ) -> List[Tuple[str, float, float]]:
    """Extend a wall that stops a doorway short of the wall it should meet.

    The commonest way to draw a doorway is not a gap in the middle of a wall
    but a wall that simply stops short of the one it runs into — the partition
    between two bedrooms ends a metre before the corridor wall, and the metre
    is the door. Geometrically the room is then not enclosed, and no amount of
    room-finding can recover it, because the boundary genuinely has a hole.

    The repair is to complete the wall and cut the doorway back out of it, so
    the room closes and the opening is still there. Only free ends qualify,
    and only when the extension actually lands on another wall's body rather
    than on the infinite line through it, which is what stops a wall from
    growing out into open space to meet something it never touched.
    """
    if len(walls) < 2:
        return []
    ends = _free_ends(walls)
    inferred: List[Tuple[str, float, float]] = []
    thickest = max(w.thickness for w in walls)
    # A hit lies on the other wall's body to within 2% of its length, and
    # walls repaired earlier in this pass have grown by up to ``max_gap``.
    grid = _WallGrid(walls, lambda o: 0.02 * o.length + max_gap + 0.1)
    for w in walls:
        # A mass of wall thicker than any partition was outlined from end to
        # end (:func:`_outline_pairs`), so what is beside it is not its doorway.
        if w.length < 1e-9 or w.thickness > THICKNESS_BAND[1]:
            continue
        d = w.direction
        for which in (0, 1):
            p = w.start if which == 0 else w.end
            if not _is_free(ends, p):
                continue
            best: Optional[Tuple[float, XY]] = None
            sign = -1.0 if which == 0 else 1.0
            back = thickest + 0.05
            qa = (p[0] - sign * d[0] * back, p[1] - sign * d[1] * back)
            qb = (p[0] + sign * d[0] * max_gap, p[1] + sign * d[1] * max_gap)
            for other in grid.near(min(qa[0], qb[0]), min(qa[1], qb[1]),
                                   max(qa[0], qb[0]), max(qa[1], qb[1])):
                if other is w or other.length < 1e-9:
                    continue
                hit = _intersect(w.start, w.end, other.start, other.end)
                if hit is None:
                    continue
                t, u, pt = hit
                if not (-0.02 <= u <= 1.02):
                    continue        # misses the other wall's body
                reach = (-t * w.length) if which == 0 else ((t - 1.0) * w.length)
                # Any wall at or just behind this end counts: an end that
                # already tees into a wall is not free, however far the next
                # wall beyond it lies.
                if reach < -max(w.thickness, other.thickness):
                    continue
                if best is None or reach < best[0]:
                    best = (reach, pt)
            # The nearest wall ahead is the only candidate. If it is already
            # within corner-closing reach, this end meets a wall and is no
            # doorway; looking past it would extend the wall *through* that
            # wall into whatever lies beyond — a courtyard, or the next
            # building on the sheet.
            if best is None or best[0] <= EXTEND_TOL or best[0] > max_gap:
                continue
            reach, pt = best
            old_len = w.length
            if which == 0:
                moved = (w.start[0] - d[0] * reach, w.start[1] - d[1] * reach)
                _move_end(ends, w.start, moved)
                w.start = moved
                inferred.append((w.id, 0.0, reach))
            else:
                moved = (w.end[0] + d[0] * reach, w.end[1] + d[1] * reach)
                _move_end(ends, w.end, moved)
                w.end = moved
                inferred.append((w.id, old_len, old_len + reach))
    return inferred


class _WallGrid:
    """Walls by grid cell, for "which walls could be near here" queries.

    Each wall is entered under its box grown by ``pad(wall)`` — as far from
    the wall as any test using the grid can accept a point — so a query
    returns every wall the exhaustive loop would have accepted, plus some it
    rejects. Candidates come back in list order, so ties still resolve as
    they did when every wall was visited.
    """

    CELL = 2.0

    def __init__(self, walls: Sequence[Wall], pad):
        self.walls = list(walls)
        self.cells: Dict[Tuple[int, int], List[int]] = {}
        for i, w in enumerate(self.walls):
            p = pad(w)
            x0 = min(w.start[0], w.end[0]) - p
            x1 = max(w.start[0], w.end[0]) + p
            y0 = min(w.start[1], w.end[1]) - p
            y1 = max(w.start[1], w.end[1]) + p
            for cx in range(int(math.floor(x0 / self.CELL)), int(math.floor(x1 / self.CELL)) + 1):
                for cy in range(int(math.floor(y0 / self.CELL)), int(math.floor(y1 / self.CELL)) + 1):
                    self.cells.setdefault((cx, cy), []).append(i)

    def near(self, x0: float, y0: float, x1: float, y1: float) -> List[Wall]:
        hits = set()
        for cx in range(int(math.floor(x0 / self.CELL)), int(math.floor(x1 / self.CELL)) + 1):
            for cy in range(int(math.floor(y0 / self.CELL)), int(math.floor(y1 / self.CELL)) + 1):
                hits.update(self.cells.get((cx, cy), ()))
        return [self.walls[i] for i in sorted(hits)]


def _move_end(cells: Dict[Tuple[int, int], List[XY]], old: XY, new: XY,
              tol: float = SNAP_TOL) -> None:
    """Keep the wall-end index current after one end moves.

    Rebuilding the whole index after every extension made this quadratic in
    the number of repairs, which on a 442-wall site plan was most of the wall
    stage's runtime.
    """
    key = (int(old[0] // tol), int(old[1] // tol))
    bucket = cells.get(key)
    if bucket:
        for i, p in enumerate(bucket):
            if p == old:
                bucket.pop(i)
                break
    cells.setdefault((int(new[0] // tol), int(new[1] // tol)), []).append(new)


def _free_ends(walls: Sequence[Wall], tol: float = SNAP_TOL
               ) -> Dict[Tuple[int, int], List[XY]]:
    """Index every wall end by grid cell, for a cheap "is anything here" test."""
    cells: Dict[Tuple[int, int], List[XY]] = {}
    for w in walls:
        for p in (w.start, w.end):
            key = (int(p[0] // tol), int(p[1] // tol))
            cells.setdefault(key, []).append(p)
    return cells


def _is_free(cells: Dict[Tuple[int, int], List[XY]], p: XY,
             tol: float = SNAP_TOL) -> bool:
    """Whether this wall end meets no other wall end.

    Tested by real distance rather than by cell occupancy: a tee junction two
    cells away is not this end's business, and counting it made every doorway
    beside a tee look like a deliberate wall end.
    """
    key = (int(p[0] // tol), int(p[1] // tol))
    n = 0
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for q in cells.get((key[0] + dx, key[1] + dy), ()):  # type: ignore[arg-type]
                if math.dist(p, q) <= tol:
                    n += 1
                    if n > 1:
                        return False
    return True


#: A wall steps sideways by at least this and at most :data:`STEP_MAX`, in
#: metres. Less is one face drawn twice; more is two walls and a passage.
STEP_MIN = 0.018
STEP_MAX = 0.9


def _stands_on(w: Wall, line: Tuple[XY, XY]) -> bool:
    """Does ``line`` run along ``w``, inside its thickness?"""
    if w.length < 1e-9:
        return False
    d, n = w.direction, w.normal
    for p in line:
        v = (p[0] - w.start[0], p[1] - w.start[1])
        if abs(v[0] * n[0] + v[1] * n[1]) > min(OFFSET_TOL, w.thickness / 4.0):
            return False
        if not -w.thickness <= v[0] * d[0] + v[1] * d[1] <= w.length + w.thickness:
            return False
    return True


def build_steps(walls: List[Wall], faces: Sequence[Face]) -> List[Wall]:
    """The short return where one wall steps sideways into the next.

    A wall that jogs — round a chimney, a duct, a change of alignment — is
    drawn with a pair of short cross lines, one in each face, one wall
    thickness apart. Their overlap is a few centimetres or nothing, so they
    are never paired, and the two halves of the wall stop a thickness short of
    each other with nothing between: a hole in the envelope, or, worse, a gap
    of doorway width in line with both, which was then *cut* as a doorway.

    Built only where the drawing shows it: both cross lines must be drawn, at
    the two ends, reaching from one half's face to the other's.
    """
    if len(walls) < 2:
        return []
    lo_t, hi_t = THICKNESS_BAND
    grid = _WallGrid(walls, lambda w: hi_t + STEP_MAX)
    order = {id(w): n for n, w in enumerate(walls)}
    crossing: Dict[int, List[Face]] = {}
    for f in faces:
        crossing.setdefault(int(round(f.angle)) % 180, []).append(f)

    def drawn_across(d: XY, p: XY, q: XY) -> List[str]:
        """Entities drawn along the short line from ``p`` to ``q``."""
        angle = math.degrees(math.atan2(d[1], d[0])) + 90.0
        for k in (-1, 0, 1):
            for f in crossing.get((int(round(angle)) + k) % 180, ()):
                if abs(((f.angle - angle + 90.0) % 180.0) - 90.0) > ANGLE_TOL_DEG:
                    continue
                (t0, o0), (t1, o1) = f.param(p), f.param(q)
                if max(abs(o0 - f.offset), abs(o1 - f.offset)) > OFFSET_TOL:
                    continue
                a, b = min(t0, t1), max(t0, t1)
                got = [(max(r0, a), min(r1, b), pid) for r0, r1, pid, _l in f.rows
                       if min(r1, b) - max(r0, a) > 0]
                if sum(e - s for s, e, _pid in got) >= 0.8 * (b - a):
                    return [pid for _s, _e, pid in got]
        return []

    taken: set = set()
    out: List[Wall] = []
    for a in walls:
        if a.length < 1e-9:
            continue
        d, n = a.direction, a.normal
        for which in (0, 1):
            if (id(a), which) in taken:
                continue
            p = a.start if which == 0 else a.end
            sign = -1.0 if which == 0 else 1.0
            for b in grid.near(p[0], p[1], p[0], p[1]):
                if b is a or b.length < 1e-9 or order[id(b)] < order[id(a)]:
                    continue
                bd = b.direction
                along = d[0] * bd[0] + d[1] * bd[1]
                if abs(along) < math.cos(math.radians(ANGLE_TOL_DEG)):
                    continue
                # The end of ``b`` that faces this end of ``a``.
                other = 0 if along * sign > 0 else 1
                if (id(b), other) in taken:
                    continue
                q = b.start if other == 0 else b.end
                ahead = ((q[0] - p[0]) * d[0] + (q[1] - p[1]) * d[1]) * sign
                side = (q[0] - p[0]) * n[0] + (q[1] - p[1]) * n[1]
                if not (lo_t <= ahead <= hi_t) or not (STEP_MIN <= abs(side) <= STEP_MAX):
                    continue
                # On the side it steps to, the wall's face turns where ``a``
                # stops; on the other it carries on and turns where ``b`` starts.
                up = 1.0 if side > 0 else -1.0
                ha, hb = a.thickness / 2.0 * up, b.thickness / 2.0 * up
                near = drawn_across(d, _shift(p, n, ha), _shift(p, n, side + hb))
                far = near and drawn_across(d, _shift(q, n, -side - ha), _shift(q, n, -hb))
                if not (near and far):
                    continue
                half = sign * ahead / 2.0
                across = (_shift(p, d, half), _shift(q, d, -half))
                if any(o is not a and o is not b and _stands_on(o, across)
                       for o in grid.near(p[0], p[1], p[0], p[1])):
                    continue        # the return is long enough to be a wall already
                taken.update({(id(a), which), (id(b), other)})
                _slide_end(a, which, ahead / 2.0)
                _slide_end(b, other, ahead / 2.0)
                out.append(Wall(
                    id="step%d" % (len(out) + 1),
                    start=a.start if which == 0 else a.end,
                    end=b.start if other == 0 else b.end,
                    thickness=ahead, source_ids=sorted(set(near) | set(far)),
                    layer=a.layer, confidence=0.9))
                break
    return out


#: A scrap of wall thicker than it is long goes when at least this share of it
#: already lies inside other walls.
COVERED = 0.95


def carry_openings(walls: List[Wall], hollow: Sequence[Wall]) -> int:
    """Put the strip of wall that only holds an opening on a real wall's line.

    Where a wall steps sideways *at* a window there is no wall drawn along the
    window at all: only the strip between the last face on one side and the
    first on the other, a few centimetres thick and on neither wall's line.
    The room needs something there to close it and the window needs a wall to
    sit in, so the strip stays, at the thickness and on the line of the
    longer wall it continues.
    """
    ids = {id(w) for w in hollow}
    real = [w for w in walls if id(w) not in ids and w.length > 1e-9]
    if not ids or not real:
        return 0
    reach = max(w.thickness for w in real) + 0.1
    grid = _WallGrid(real, lambda w: reach)
    moved = 0
    for w in walls:
        if id(w) not in ids or w.length < 1e-9:
            continue
        best = None
        for p in (w.start, w.end):
            for o in grid.near(p[0], p[1], p[0], p[1]):
                if abs(((w.angle_deg - o.angle_deg + 90) % 180) - 90) > ANGLE_TOL_DEG:
                    continue
                if o.thickness <= w.thickness:
                    continue
                m, on = w.midpoint, o.normal
                side = abs((m[0] - o.start[0]) * on[0] + (m[1] - o.start[1]) * on[1])
                if side > (o.thickness + w.thickness) / 2.0 + SNAP_TOL:
                    continue
                lo, hi = _extent_along(o, w)
                if max(lo - o.length, -hi) > reach:
                    continue
                if best is None or o.length > best.length:
                    best = o
        if best is None:
            continue
        lo, hi = _extent_along(best, w)
        w.start, w.end, w.thickness = best.point_at(lo), best.point_at(hi), best.thickness
        moved += 1
    return moved


def drop_covered_scraps(walls: List[Wall], keep: Sequence[Wall] = ()
                        ) -> List[Wall]:
    """Drop walls thicker than long that other walls already stand on.

    The end of a wall, and the pier between two windows, is a rectangle, and a
    rectangle can be read as a wall either way round. Read the short way it is
    a "wall" 30 cm long and 60 cm thick lying across the real one. It adds
    nothing to the model but an end for other walls to be moved to.

    ``keep`` are walls that are short on purpose (see :func:`build_steps`).
    """
    spared = {id(w) for w in keep}
    scraps = [w for w in walls
              if 1e-9 < w.length < w.thickness and id(w) not in spared]
    if not scraps:
        return walls
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    def solid(w: Wall):
        n, h = w.normal, w.thickness / 2.0
        return Polygon([_shift(w.start, n, h), _shift(w.end, n, h),
                        _shift(w.end, n, -h), _shift(w.start, n, -h)])

    reach = max(w.thickness for w in walls) + 0.1
    grid = _WallGrid(walls, lambda w: w.thickness / 2.0 + reach)
    gone: set = set()
    for s in sorted(scraps, key=lambda w: w.length):
        m = s.midpoint
        near = [w for w in grid.near(m[0], m[1], m[0], m[1])
                if w is not s and id(w) not in gone and w.length > 1e-9]
        if not near:
            continue
        own = solid(s)
        if own.intersection(unary_union([solid(w) for w in near])).area \
                >= COVERED * own.area:
            gone.add(id(s))
    return [w for w in walls if id(w) not in gone]


def _shift(p: XY, n: XY, by: float) -> XY:
    return (p[0] + n[0] * by, p[1] + n[1] * by)


#: Two walls meet at a corner when they differ in direction by at least this,
#: in degrees. Less, and where their centrelines cross says nothing about
#: where either of them stops.
CORNER_DEG = 10.0


def _slide_end(w: Wall, which: int, out: float) -> None:
    """Move one end of a wall along the wall's own line, outward by ``out``."""
    d = w.direction
    if which == 0:
        w.start = (w.start[0] - d[0] * out, w.start[1] - d[1] * out)
    else:
        w.end = (w.end[0] + d[0] * out, w.end[1] + d[1] * out)


def extend_to_intersections(walls: List[Wall], tol: float = EXTEND_TOL,
                            fixed: frozenset = frozenset()) -> None:
    """Stretch centrelines so walls that should meet actually do.

    Pairing stops each wall where its two faces stop overlapping, which at an
    L corner is half a wall thickness short of the corner point, and at a T
    junction is the full thickness short. Left alone, every room polygon has a
    gap at every corner and none of them close. Extension is capped so that
    two walls either side of a doorway are not joined across it.

    An end goes to the **nearest** wall ahead of it and no farther, and an end
    that already reaches a wall stays. Going on to the farthest wall within
    ``tol`` drove a partition clean through the wall it stops at and into the
    duct behind it.

    ``fixed`` ends, as ``(wall id, 0 or 1)``, already stand where they belong:
    the joints inside a curved wall.
    """
    # Per end: (distance ahead, how far short the other wall is, other, its end)
    hits: Dict[Tuple[int, int], List[Tuple[float, float, int, int]]] = {}
    met: set = set()
    sin_min = math.sin(math.radians(CORNER_DEG))
    grid = _WallGrid(walls, lambda w: 2.0 * tol + 0.7)
    order = {id(w): n for n, w in enumerate(walls)}
    for i, wa in enumerate(walls):
        la = wa.length
        if la < 1e-9:
            continue
        da = wa.direction
        x0, x1 = sorted((wa.start[0], wa.end[0]))
        y0, y1 = sorted((wa.start[1], wa.end[1]))
        for wb in grid.near(x0, y0, x1, y1):
            j = order[id(wb)]
            lb = wb.length
            if j == i or lb < 1e-9:
                continue
            db = wb.direction
            sine = abs(da[0] * db[1] - da[1] * db[0])
            if sine < sin_min:
                # A wall that carries on from this one's end, on its own line.
                for which, p in ((0, wa.start), (1, wa.end)):
                    for q in (wb.start, wb.end):
                        along = abs((q[0] - p[0]) * da[0] + (q[1] - p[1]) * da[1])
                        if along <= 0.005 and \
                                math.dist(p, q) <= (wa.thickness + wb.thickness) / 2.0:
                            met.add((i, which))
                continue
            hit = _intersect(wa.start, wa.end, wb.start, wb.end)
            if hit is None:
                continue
            t, u, _pt = hit
            which = 0 if t < 0.5 else 1
            ahead = -t * la if which == 0 else (t - 1.0) * la
            other = 0 if u < 0.5 else 1
            short = max(-u * lb if other == 0 else (u - 1.0) * lb, 0.0)
            if ahead > tol or short > tol:
                continue
            body = (wa.thickness / 2.0 + 0.02) / sine
            if ahead <= 1e-9:
                if -ahead <= (wb.thickness / 2.0 + 0.02) / sine and short <= body:
                    met.add((i, which))
                continue
            hits.setdefault((i, which), []).append((ahead, short, j, other))

    ext: Dict[Tuple[int, int], float] = {}
    for key, found in hits.items():
        i, _which = key
        w = walls[i]
        solid = [h for h in found
                 if h[1] <= w.thickness / 2.0 + walls[h[2]].thickness / 2.0 + 0.02]
        if key in met:
            # Already at a wall: only made to reach a crossing it is just shy of.
            chosen = [h for h in solid if h[0] <= w.thickness / 2.0]
        else:
            pool = solid or [h for h in found if h[1] <= 0.0 or (h[2], h[3]) not in met]
            if not pool:
                continue
            nearest = min(h[0] for h in pool)
            chosen = [h for h in pool if h[0] <= nearest + SNAP_TOL]
        for ahead, short, j, other in chosen:
            ext[key] = max(ext.get(key, 0.0), ahead)
            if short > 0.0:
                ext[(j, other)] = max(ext.get((j, other), 0.0), short)
    for (i, which), out in ext.items():
        if out > 0.0 and (walls[i].id, which) not in fixed:
            _slide_end(walls[i], which, out)


#: A wall end this close to another wall's body tees into it, in metres (or
#: that wall's thickness, if more).
TEE_TOL = 0.05

#: How far a welded end is carried past the body it meets, in metres, so the
#: two centrelines genuinely cross and the planar graph nodes them. The dangle
#: this leaves is a fifth of a millimetre and polygonisation discards it.
TEE_OVERSHOOT = 0.0002


def weld_tees(walls: List[Wall], tol: float = TEE_TOL,
              fixed: frozenset = frozenset()) -> int:
    """Put every wall end that stops against another wall *onto* that wall.

    Snapping averages clustered ends, which is exact at an L corner and
    slightly wrong at a T: the end of the tee is pulled towards the ends
    nearby and off the line of the wall it meets. On an axis-aligned plan the
    error is along that wall and harmless. On a plan drawn at 30 degrees it is
    six millimetres *off* the wall, the centrelines no longer touch, and not a
    single room closes. So, last of all, each end near another wall's body is
    moved along its own direction to cross that body.
    """
    moved = 0
    if not walls:
        return 0
    thickest = max(w.thickness for w in walls)
    # An accepted end lies within ``reach`` of the other wall's body, which is
    # itself allowed 2% of its length past each end; ends welded earlier in
    # this pass have moved by up to 2.5 reaches.
    reach_max = max(tol, thickest * 0.6)
    grid = _WallGrid(walls, lambda o: 0.02 * o.length + reach_max * 3.5 + 0.01)
    for w in walls:
        if w.length < 1e-9:
            continue
        d = w.direction
        for which in (0, 1):
            if (w.id, which) in fixed:
                continue
            p = w.start if which == 0 else w.end
            best = None
            for o in grid.near(p[0], p[1], p[0], p[1]):
                if o is w or o.length < 1e-9:
                    continue
                if abs(((w.angle_deg - o.angle_deg + 90) % 180) - 90) < 20.0:
                    continue
                reach = max(tol, o.thickness * 0.6)
                ox, oy = o.start
                ex, ey = o.end[0] - ox, o.end[1] - oy
                L2 = ex * ex + ey * ey
                t = ((p[0] - ox) * ex + (p[1] - oy) * ey) / L2
                if t < -0.02 or t > 1.02:
                    continue
                q = (ox + ex * t, oy + ey * t)
                dist = math.dist(p, q)
                # An end that already lies *on* the body is welded too: "on"
                # is only true to fifteen digits, and on a rotated plan the
                # planar graph does not node a point that far off the line.
                if dist > reach:
                    continue
                if t <= 1e-6 or t >= 1.0 - 1e-6:
                    continue        # an end meeting an end is a corner, snapped already
                hit = _intersect(w.start, w.end, o.start, o.end)
                if hit is None:
                    continue
                s, _u, pt = hit
                along = (-s * w.length) if which == 0 else ((s - 1.0) * w.length)
                # Never most of the wall itself: a step a few centimetres long
                # would be gone.
                if abs(along) > min(reach * 2.5, 0.4 * w.length):
                    continue
                if best is None or dist < best[0]:
                    best = (dist, along)
            if best is None:
                continue
            _dist, along = best
            ext = along + TEE_OVERSHOOT
            if which == 0:
                w.start = (w.start[0] - d[0] * ext, w.start[1] - d[1] * ext)
            else:
                w.end = (w.end[0] + d[0] * ext, w.end[1] + d[1] * ext)
            moved += 1
    return moved


#: How far an opening's drawn end may stand from the face of the wall it runs
#: up to, in metres: a frame set in from its jamb, or a symbol hinged on a
#: face rather than the centreline.
SPAN_REACH = 0.1

#: A wall crosses the end of an opening when it runs at least this far off the
#: opening's own direction, in degrees. Nearer than that it is a wall the
#: opening continues, which the bridging of faces already joins.
SPAN_CROSSING_DEG = 30.0


def span_openings(walls: List[Wall], spans: Sequence,
                  inferred: Sequence[Tuple[str, float, float]] = ()
                  ) -> Tuple[List[Wall], List[Tuple[str, float, float]]]:
    """Give a wall to each opening that fills the whole gap between two walls.

    A door at the end of a passage, or a window across the mouth of a recess,
    runs from the side of one wall to the side of another. There is no pier on
    either side of it, so there is no line work along its own direction, no
    face to pair and nothing to bridge: the opening is found and then dropped
    for want of a wall, and the room behind it never closes.

    Building that wall invents nothing. The drawing marks an opening there,
    and an opening is in a wall by definition. It is held to exactly that: the
    span is a door's or a window's own (never a beam's, which crosses open
    space between two walls and is drawn just like this), **both** its ends
    must arrive at walls that cross its line, and no wall may already run
    along it. A symbol with a free end stays without a wall, as before.

    ``spans`` are ``(centre, angle, width, thickness or None, source_ids)``;
    a missing thickness is taken from the thinner of the two walls it joins.
    Returns the walls added, and ``inferred`` with its offsets corrected for
    walls that were lengthened to a new corner.
    """
    added: List[Wall] = []
    shifts: Dict[str, float] = {}
    if not spans or len(walls) < 2:
        return added, list(inferred)
    thickest = max(w.thickness for w in walls)
    # A corner wall may be lengthened by at most half a thickness and the
    # reach, and every query below is within a thickness of a wall's body.
    grid = _WallGrid(walls, lambda o: 2.0 * thickest + 2.0 * SPAN_REACH)

    def crossing(p: XY, d: XY, outward: float, depth: float):
        """The wall whose body this end of the opening arrives at."""
        best = None
        for w in grid.near(p[0], p[1], p[0], p[1]):
            if w.length < 1e-9:
                continue
            wd = w.direction
            cross = d[0] * wd[1] - d[1] * wd[0]
            if abs(cross) < math.sin(math.radians(SPAN_CROSSING_DEG)):
                continue
            vx, vy = w.start[0] - p[0], w.start[1] - p[1]
            along = (vx * wd[1] - vy * wd[0]) / cross      # from p, along d
            at = (vx * d[1] - vy * d[0]) / cross           # from w.start, along w
            if abs(along) > w.thickness / 2.0 / abs(cross) + SPAN_REACH:
                continue
            # The wall must reach the opening's line: at a corner its
            # centreline stops up to half the opening's depth short of it.
            over = max(-at, at - w.length, 0.0)
            if over > depth / 2.0 + SPAN_REACH:
                continue
            key = (over, abs(along))
            if best is None or key < best[0]:
                best = (key, w, at, along * outward)
        return best

    for centre, angle, width, thickness, source_ids in spans:
        r = math.radians(angle)
        d = (math.cos(r), math.sin(r))
        if _wall_along(walls + added, centre, d, width):
            continue
        depth = thickness or DEFAULT_THICKNESS
        ends = []
        for sign in (-1.0, 1.0):
            p = (centre[0] + d[0] * width / 2.0 * sign,
                 centre[1] + d[1] * width / 2.0 * sign)
            hit = crossing(p, d, sign, depth)
            if hit is None:
                break
            ends.append((p, sign, hit))
        if len(ends) < 2 or ends[0][2][1] is ends[1][2][1]:
            continue
        points = []
        for p, sign, (_key, w, at, outward) in ends:
            x = (p[0] + d[0] * outward * sign, p[1] + d[1] * outward * sign)
            wd = w.direction
            if at < 0.0:
                w.start = (w.start[0] + wd[0] * at, w.start[1] + wd[1] * at)
                shifts[w.id] = shifts.get(w.id, 0.0) - at
                x = w.start
            elif at > w.length:
                extra = at - w.length
                w.end = (w.end[0] + wd[0] * extra, w.end[1] + wd[1] * extra)
                x = w.end
            points.append(x)
        added.append(Wall(
            # Not a "w" number: walls absorbed by gap repair leave holes in
            # that sequence, so the next one along may already be in use.
            id="span%d" % (len(added) + 1),
            start=points[0], end=points[1],
            thickness=thickness or min(e[2][1].thickness for e in ends),
            source_ids=sorted(source_ids), confidence=0.75))
    walls.extend(added)
    return added, [(wid, lo + shifts.get(wid, 0.0), hi + shifts.get(wid, 0.0))
                   for wid, lo, hi in inferred]


#: Whether glass walls are read at all. They need the pipeline to call
#: :func:`glaze` after them: without their windows they would be built solid.
GLASS_WALLS = True

#: A strip of glazing shorter than this is a window, not a wall of glass, in
#: metres. One that fills the gap between two walls is given a wall as an
#: opening (:func:`span_openings`), with the sill a window has.
GLAZED_MIN_LENGTH = 3.0

#: What is left of a glass wall once the walls it runs through are taken out of
#: it is kept if it is this long, in metres.
GLAZED_PIECE = 0.5

#: A glass wall is at most this deep, frame and all, in metres.
GLAZED_BAND = (0.02, 0.35)

#: The end of a glass wall reaches a wall when it stops this close to it, in
#: metres: a frame is set in from the face, and mullions stand clear of it.
GLAZED_REACH = 0.35


def glazed_walls(walls: List[Wall], drawing: CadDrawing,
                 exclude: Optional[set] = None, spans: Sequence = ()) -> List[Wall]:
    """Walls that are glass from end to end, drawn on the glazing layer only.

    A curtain wall or a shopfront has no masonry in it, so the wall layer stops
    at each side of it and the room behind is open. What is drawn is the glass:
    a strip as deep as its frame, cut up by mullions. It is a wall when it runs
    from one wall to another where no wall stands already, and both ends are
    asked for, because a legend, a sill line and the glass of a sliding door
    parked beside its opening are strips of glazing too.

    A window as wide as its room fits that description as well. ``spans``, as
    in :func:`span_openings`, are the windows that know their own extent, and
    one of those with no mullion drawn in it stays a window.
    """
    skip = exclude or set()
    prims = [p for p in drawing.prims if p.role == C.WINDOW and p.id not in skip]
    if not prims or not walls:
        return []
    strips, _left = pair_faces(build_faces(prims), band=GLAZED_BAND,
                               min_length=0.3)
    found: List[Wall] = []
    for c in strips:
        for s, e, thickness, t0, t1 in _measured_walls(c)[0]:
            ids_a, layers_a = c.a.provenance(t0, t1)
            ids_b, layers_b = c.b.provenance(*sorted((c.on_b(t0), c.on_b(t1))))
            found.append(Wall(id="glass%d" % (len(found) + 1), start=s, end=e,
                              thickness=thickness, source_ids=sorted({*ids_a, *ids_b}),
                              layer=_dominant_layer(layers_a + layers_b), confidence=0.75))
    found = merge_collinear(found) + _glazed_bodies(prims, len(found))
    found = [w for w in found if w.length >= GLAZED_MIN_LENGTH]

    reach = max(w.thickness for w in walls) + GLAZED_REACH
    grid = _WallGrid(walls, lambda w: reach)

    def clear_of_walls(w: Wall) -> List[Wall]:
        """The parts of a strip that no wall stands in already.

        One run of glazing line work may pass a corner of masonry, or carry on
        as the ordinary windows of the next wall along.
        """
        free = [(0.0, w.length)]
        d = w.direction
        x0, x1 = sorted((w.start[0], w.end[0]))
        y0, y1 = sorted((w.start[1], w.end[1]))
        for o in grid.near(x0, y0, x1, y1):
            if o.length < 1e-9 or \
                    abs(o.direction[0] * d[1] - o.direction[1] * d[0]) > 0.05:
                continue
            m = w.point_at(max(0.0, min(w.length, sum(_extent_along(w, o)) / 2.0)))
            off = abs((m[0] - o.start[0]) * o.normal[0] + (m[1] - o.start[1]) * o.normal[1])
            if off <= o.thickness / 2.0 + 0.05:
                free = _subtract(free, *_extent_along(w, o))
        if free == [(0.0, w.length)]:
            return [w]
        return [Wall(id="%s.%d" % (w.id, k), start=w.point_at(lo), end=w.point_at(hi),
                     thickness=w.thickness, source_ids=list(w.source_ids), layer=w.layer,
                     confidence=w.confidence)
                for k, (lo, hi) in enumerate(free, 1) if hi - lo >= GLAZED_PIECE]

    def beside(w: Wall) -> bool:
        """Does it run all along the face of a wall? Then it is a sill, or the
        panel of a sliding door."""
        n = max(4, int(w.length / 0.5))
        along = 0
        for k in range(n):
            p = w.point_at(w.length * (k + 0.5) / n)
            for o in grid.near(p[0], p[1], p[0], p[1]):
                d = o.direction
                if o.length < 1e-9 or abs(d[0] * w.direction[1] - d[1] * w.direction[0]) > 0.2:
                    continue
                vx, vy = p[0] - o.start[0], p[1] - o.start[1]
                if -0.05 <= vx * d[0] + vy * d[1] <= o.length + 0.05 and \
                        abs(-vx * d[1] + vy * d[0]) <= o.thickness / 2.0 + GLAZED_REACH:
                    along += 1
                    break
        return along > 0.75 * n

    def is_window(w: Wall) -> bool:
        m, d = w.midpoint, w.direction
        for centre, _angle, width, _thickness, _ids in spans:
            along = abs((centre[0] - m[0]) * d[0] + (centre[1] - m[1]) * d[1])
            if along + w.length / 2.0 <= width / 2.0 + 0.2 * w.length and \
                    _distance_to(w, centre) <= GLAZED_REACH:
                bars = _mullions(w, prims) or []
                inner = [b for b in bars if min(math.dist(b[0], w.start),
                                                math.dist(b[1], w.end)) > 0.3]
                return not inner
        return False

    def held(p: XY, others: Sequence[Wall], me: Wall) -> bool:
        return any(o is not me and _distance_to(o, p) <= o.thickness / 2.0 + GLAZED_REACH
                   for o in others)

    # The panes, the ends of the mullions and the whole frame are strips along
    # one line. They are one wall: the longest, and of those the slightest.
    single: List[Wall] = []
    for w in sorted((q for w in found for q in clear_of_walls(w) if not beside(q)),
                    key=lambda w: (-round(w.length, 1), w.thickness)):
        if not any(abs(w.direction[0] * o.direction[1] - w.direction[1] * o.direction[0]) < 0.05
                   and _distance_to(o, w.midpoint) <= (w.thickness + o.thickness) / 2.0 + 0.05
                   for o in single):
            single.append(w)
    found = [w for w in single if not is_window(w)]
    # A run of glass may turn a corner, so one strip may hold another's end; a
    # strip whose end nothing holds goes, and then what only it was holding.
    while True:
        kept = [w for w in found if all(
            held(p, list(grid.near(p[0], p[1], p[0], p[1])) + found, w)
            for p in (w.start, w.end))]
        if len(kept) == len(found):
            break
        found = kept
    return found


#: The bays a glass wall is given when the drawing does not show its mullions
#: are about this wide, in metres.
GLASS_BAY = 1.4

#: How wide a mullion drawn as a single line is taken to be, in metres.
MULLION = 0.05

#: Two cross lines this close are the sides of one mullion, in metres.
MULLION_MAX = 0.16

#: A pane wider than this has a mullion in it somewhere, in metres.
PANE_MAX = 3.0

#: Glass runs from the floor to this height, in metres, or to :data:`GLASS_TOP`
#: under the storey's own height where that is lower.
GLASS_HEAD = 2.4
GLASS_TOP = 0.2


def _mullions(w: Wall, prims: Sequence[Prim]) -> Optional[List[Tuple[XY, XY]]]:
    """The mullions drawn across a glass wall, as points on its line.

    Every short line across the strip is the side of one, and two sides within
    :data:`MULLION_MAX` are the same one. ``[]`` is a single pane drawn whole;
    ``None`` is glass too wide for that with nothing drawn across it, whose
    mullions the drawing leaves to be assumed.
    """
    d, n = w.direction, w.normal
    depth = w.thickness / 2.0 + 0.1
    marks: List[float] = []
    for p in prims:
        for a, b in p.segments:
            length = math.dist(a, b)
            if length < 0.4 * w.thickness or length < 0.012 or length > 2.0 * depth:
                continue
            if abs((b[0] - a[0]) * d[0] + (b[1] - a[1]) * d[1]) > 0.1 * length:
                continue
            m = ((a[0] + b[0]) / 2.0 - w.start[0], (a[1] + b[1]) / 2.0 - w.start[1])
            t = m[0] * d[0] + m[1] * d[1]
            if abs(m[0] * n[0] + m[1] * n[1]) <= depth and 0.0 <= t <= w.length:
                marks.append(t)
    bars: List[List[float]] = []
    for t in sorted(marks):
        if bars and t - bars[-1][0] <= MULLION_MAX:
            bars[-1][1] = t
        else:
            bars.append([t, t])
    for b in bars:
        if b[1] - b[0] < 0.01:
            b[0], b[1] = b[0] - MULLION / 2.0, b[1] + MULLION / 2.0
    edges = [0.0] + [t for b in bars for t in b] + [w.length]
    if max(hi - lo for lo, hi in zip(edges[::2], edges[1::2])) > PANE_MAX:
        return None
    return [(w.point_at(lo), w.point_at(hi)) for lo, hi in bars]


def glaze(walls: Sequence[Wall], glazed: Dict[str, Tuple[Optional[Tuple[XY, XY]],
                                                       Optional[List[Tuple[XY, XY]]]]],
          openings: Sequence, wall_height: Optional[float] = None) -> List:
    """The windows of the walls that are all glass.

    The rest of the pipeline cuts openings out of solid wall, so a wall of
    glass is a wall with a window in every bay, between mullions where the
    drawing puts them. Where it draws none and the glass is too wide to be one
    pane, the bays are even, and :func:`reconstruct` has said so in the
    drawing's warnings. A door already found in the wall keeps its place, and
    the bays stop at it. A window found in it is some of the same glass, read
    with a sill it does not have; the bays take its place, and it is removed
    from ``openings``. ``glazed`` gives each wall the ends of its glass, as
    drawn - the wall itself runs on into the corner - and its mullions.
    """
    from .ir import Opening
    taken = [int(o.id[1:]) for o in openings if o.id[:1] == "o" and o.id[1:].isdigit()]
    number = max(taken, default=0)
    head = GLASS_HEAD if wall_height is None else \
        min(GLASS_HEAD, max(wall_height - GLASS_TOP, 0.5 * wall_height))
    out: List = []
    for w in walls:
        if w.id not in glazed or w.length < 1e-9:
            continue
        ends, drawn = glazed[w.id]
        same = {o.id for o in openings if o.wall_id == w.id and o.kind == "window"}
        if same and isinstance(openings, list):
            openings[:] = [o for o in openings if o.id not in same]
            w.opening_ids = [i for i in w.opening_ids if i not in same]
        free = [(0.0, w.length)] if ends is None else [_project_span(w, *ends)]
        for o in openings:
            if o.wall_id == w.id:
                free = _subtract(free, o.offset - o.width / 2.0 - MULLION,
                                 o.offset + o.width / 2.0 + MULLION)
        for p, q in drawn or ():
            free = _subtract(free, *_project_span(w, p, q))
        # A frame at each end, where a mullion or a jamb is not drawn as one.
        free = [(max(lo, MULLION), min(hi, w.length - MULLION)) for lo, hi in free]
        for lo, hi in free:
            if hi - lo < 0.2:
                continue
            count = max(1, int(round((hi - lo + MULLION) / GLASS_BAY))) \
                if drawn is None else 1
            width = (hi - lo - MULLION * (count - 1)) / count
            for k in range(count):
                t = lo + k * (width + MULLION) + width / 2.0
                number += 1
                op = Opening(
                    id="o%d" % number, kind="window", wall_id=w.id,
                    position=w.point_at(t), offset=round(t, 4), width=round(width, 4),
                    height=round(head, 4), sill_height=0.0, thickness=w.thickness,
                    source_ids=list(w.source_ids), evidence="glazed wall", confidence=0.75,
                    classification="window", operation="fixed")
                out.append(op)
                w.opening_ids.append(op.id)
    return out


def _glazed_bodies(prims: Sequence[Prim], start: int) -> List[Wall]:
    """Straight runs of touching panes and mullions, each as one wall.

    The panes of a facade drawn from a model stand centimetres in front of one
    another, closer than two faces can be told apart, so no pair of lines says
    where the glass is. The whole run does: it is a strip.
    """
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    grow = 0.02
    panes = []
    for p in prims:
        if len(p.points) >= 4 and (p.closed or math.dist(p.points[0], p.points[-1]) < 1e-6):
            poly = Polygon(p.points).buffer(0)
            if 0.0 < poly.area:
                panes.append(poly.buffer(grow, join_style=2))
    if not panes:
        return []
    whole = unary_union(panes)
    out: List[Wall] = []
    for body in getattr(whole, "geoms", [whole]):
        ring = list(body.minimum_rotated_rectangle.exterior.coords)
        a, b, c = ring[0], ring[1], ring[2]
        if math.dist(a, b) < math.dist(b, c):
            a, b, c = b, c, ring[3]
        long_, short = math.dist(a, b), math.dist(b, c) - 2.0 * grow
        if long_ < GLAZED_MIN_LENGTH or not GLAZED_BAND[0] <= short <= GLAZED_BAND[1]:
            continue
        half = ((c[0] - b[0]) / 2.0, (c[1] - b[1]) / 2.0)
        s, e = (a[0] + half[0], a[1] + half[1]), (b[0] + half[0], b[1] + half[1])
        x0, y0, x1, y1 = body.bounds
        inside = [p for p in prims if x0 <= p.points[0][0] <= x1 and y0 <= p.points[0][1] <= y1]
        out.append(Wall(id="glass%d" % (start + len(out) + 1), start=s, end=e, thickness=short,
                        source_ids=sorted(p.id for p in inside), confidence=0.75,
                        layer=inside[0].layer if inside else prims[0].layer))
    return out


def _distance_to(w: Wall, p: XY) -> float:
    """From a point to a wall's centreline."""
    d = w.direction
    t = (p[0] - w.start[0]) * d[0] + (p[1] - w.start[1]) * d[1]
    return math.dist(p, w.point_at(min(max(t, 0.0), w.length)))


def _wall_along(walls: Sequence[Wall], centre: XY, d: XY, width: float) -> bool:
    """Whether a wall already runs along this opening, at its middle."""
    for w in walls:
        if w.length < 1e-9:
            continue
        wd = w.direction
        if abs(wd[0] * d[1] - wd[1] * d[0]) > math.sin(math.radians(SPAN_CROSSING_DEG)):
            continue
        vx, vy = centre[0] - w.start[0], centre[1] - w.start[1]
        if -0.05 <= vx * wd[0] + vy * wd[1] <= w.length + 0.05 and \
                abs(-vx * wd[1] + vy * wd[0]) <= w.thickness / 2.0 + SNAP_TOL / 2.0:
            return True
    return False


def snap_endpoints(walls: List[Wall], tol: float = SNAP_TOL,
                   fixed: frozenset = frozenset()) -> None:
    """Bring wall ends that are within ``tol`` of each other to one junction.

    Each wall is lengthened or shortened along its own line to where it
    crosses the others. It is never moved sideways: averaging the ends into
    one point, as this once did, turned every wall whose neighbours did not
    meet it exactly, and the turn is what put a wall's faces centimetres off
    the lines they were drawn as. Two parallel walls a few millimetres out of
    line therefore end level with each other and *not* at one point; the room
    graph bridges that step itself (:func:`modules.recon.topology.extract`).
    """
    pts: List[Tuple[Wall, str, XY]] = []
    for w in walls:
        pts.append((w, "start", w.start))
        pts.append((w, "end", w.end))
    clusters: List[List[Tuple[Wall, str, XY]]] = []
    # Grid hashing keeps this linear rather than quadratic on large plans.
    grid: Dict[Tuple[int, int], List[int]] = {}
    cell = max(tol, 1e-6)
    for item in pts:
        x, y = item[2]
        key = (int(x // cell), int(y // cell))
        found = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for ci in grid.get((key[0] + dx, key[1] + dy), []):
                    if math.dist(clusters[ci][0][2], item[2]) <= tol:
                        found = ci
                        break
                if found is not None:
                    break
            if found is not None:
                break
        if found is None:
            clusters.append([item])
            grid.setdefault(key, []).append(len(clusters) - 1)
        else:
            clusters[found].append(item)

    for cluster in clusters:
        if len(cluster) < 2:
            continue
        slides: List[Tuple[Wall, int, float]] = []
        for w, end, p in cluster:
            if w.length < 1e-9:
                continue
            which = 0 if end == "start" else 1
            if (w.id, which) in fixed:
                continue
            d = w.direction
            sign = -1.0 if which == 0 else 1.0
            crossing: List[float] = []
            level: List[float] = []
            for o, _oend, q in cluster:
                if o is w or o.length < 1e-9:
                    continue
                od = o.direction
                sine = d[0] * od[1] - d[1] * od[0]
                if abs(sine) >= math.sin(math.radians(CORNER_DEG)):
                    along = ((q[0] - p[0]) * od[1] - (q[1] - p[1]) * od[0]) / sine
                    crossing.append(along * sign)
                else:
                    level.append(((q[0] - p[0]) * d[0] + (q[1] - p[1]) * d[1]) * sign)
            reach = [s for s in crossing if abs(s) <= 2.5 * tol]
            if reach:
                slides.append((w, which, max(reach)))
            elif level and not crossing:
                slides.append((w, which, sum(level) / (len(level) + 1)))
        for w, which, out in slides:
            if -out < w.length - 1e-6:
                _slide_end(w, which, out)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

#: A second wall is taken to stand in an opening when it runs within this many
#: degrees of the opening's own wall.
OVERLAY_DEG = 5.0

#: What is left of a wall beside an opening cut through it is kept if it is at
#: least this long, in metres.
MIN_REMNANT = 0.05


def open_through(walls: List[Wall], openings: Sequence) -> Dict[str, List[Wall]]:
    """Take every other wall out of the openings of the wall that hosts them.

    Two walls can lie over one another: a stud wall and the lining drawn
    beside it, or two pieces of one wall a centimetre out of line that were
    each run on past the doorway between them. The opening is cut in the wall
    it was assigned to, and the other one stands across it - a door in the plan
    and a solid wall in the model. A hole in the drawing is a hole through
    everything, so the other wall is cut back to the opening's two sides.

    ``walls`` is changed in place. Returns, for each wall that was cut, by id,
    the pieces that now stand for it; the first keeps the id.
    """
    by_id = {w.id: w for w in walls}
    hosted: Dict[str, List] = {}
    for o in openings:
        hosted.setdefault(o.wall_id, []).append(o)
    grid = _WallGrid(walls, lambda w: w.thickness)
    limit = math.cos(math.radians(OVERLAY_DEG))
    cuts: Dict[str, List[Tuple[float, float]]] = {}
    for o in openings:
        w = by_id.get(o.wall_id)
        if w is None or w.length < 1e-9:
            continue
        a, b = w.point_at(o.offset - o.width / 2.0), w.point_at(o.offset + o.width / 2.0)
        m = w.point_at(o.offset)
        for v in grid.near(m[0], m[1], m[0], m[1]):
            if v is w or v.length < 1e-9:
                continue
            d, n = v.direction, v.normal
            if abs(d[0] * w.direction[0] + d[1] * w.direction[1]) < limit:
                continue
            t = (m[0] - v.start[0]) * d[0] + (m[1] - v.start[1]) * d[1]
            off = (m[0] - v.start[0]) * n[0] + (m[1] - v.start[1]) * n[1]
            # In the way if it covers the opening's own line, or if most of it
            # lies inside the thickness of the wall that is cut.
            shared = min(v.thickness, (v.thickness + w.thickness) / 2.0 - abs(off))
            if not 0.0 < t < v.length or \
                    (abs(off) >= v.thickness / 2.0 and shared < v.thickness / 2.0):
                continue
            lo, hi = _project_span(v, a, b)
            own = [(q.offset - q.width / 2.0, q.offset + q.width / 2.0)
                   for q in hosted.get(v.id, ())]
            if any(q0 < hi and q1 > lo for q0, q1 in own):
                continue            # open there already, or partly: leave it be
            cuts.setdefault(v.id, []).append((lo, hi))

    replaced: Dict[str, List[Wall]] = {}
    for wid, spans in cuts.items():
        v = by_id[wid]
        kept = [(0.0, v.length)]
        for lo, hi in spans:
            kept = _subtract(kept, lo, hi)
        kept = [(lo, hi) for lo, hi in kept if hi - lo >= MIN_REMNANT]
        start, d = v.start, v.direction
        pieces: List[Wall] = []
        for k, (lo, hi) in enumerate(kept):
            piece = v if k == 0 else Wall(
                id="%s.%d" % (wid, k + 1), start=v.start, end=v.end,
                thickness=v.thickness, kind=v.kind, height=v.height,
                source_ids=list(v.source_ids), layer=v.layer, confidence=v.confidence)
            pieces.append(piece)
        for q in hosted.get(wid, ()):
            for piece, (lo, hi) in zip(pieces, kept):
                if lo <= q.offset <= hi:
                    q.offset -= lo
                    q.wall_id = piece.id
                    break
        v.opening_ids = [q.id for q in hosted.get(wid, ()) if q.wall_id == wid]
        for piece, (lo, hi) in zip(pieces, kept):
            piece.start = (start[0] + d[0] * lo, start[1] + d[1] * lo)
            piece.end = (start[0] + d[0] * hi, start[1] + d[1] * hi)
            if piece is not v:
                piece.opening_ids = [q.id for q in hosted.get(wid, ())
                                     if q.wall_id == piece.id]
        replaced[wid] = pieces
    if replaced:
        walls[:] = [p for w in walls for p in replaced.get(w.id, [w])]
    return replaced


@dataclass
class WallResult:
    walls: List[Wall]
    faces: List[Face]
    method: str
    leftovers: Dict[str, List[Tuple[float, float]]]
    stats: Dict[str, object]
    #: ``(wall_id, offset_lo, offset_hi)`` for each doorway-sized gap that was
    #: closed to make a wall continuous. Each one is a hole that has to be cut
    #: back out, or the model gains a door-shaped piece of solid wall.
    inferred_openings: List[Tuple[str, float, float]] = field(default_factory=list)
    #: Walls that exist only as the opening filling them, from one wall to
    #: another (:func:`span_openings`). They have no faces of their own.
    spanning: set = field(default_factory=set)
    #: Walls that are glass from end to end (:func:`glazed_walls`), for
    #: :func:`glaze`, each with where its glass ends and its mullions.
    glazed: Dict[str, tuple] = field(default_factory=dict)


def _dominant_layer(layers: Sequence[Tuple[str, float]]) -> str:
    """The layer carrying most of a wall's line work."""
    total: Dict[str, float] = {}
    for name, length in layers:
        total[name] = total.get(name, 0.0) + length
    if not total:
        return ""
    return max(sorted(total), key=lambda k: total[k])


def _wall_source_prims(drawing: CadDrawing) -> Tuple[List[Prim], str]:
    """The line work wall detection is allowed to look at.

    Layers first. Only when the drawing's layers cannot identify enough wall
    geometry does this fall back to "anything that is not documentation", and
    that fallback is reported, because it is the case where a cabinet run can
    become a partition.
    """
    walls = drawing.wall_prims()
    if C.has_usable_wall_layers(drawing.layer_survey, drawing.layer_counts):
        return walls, "layer"
    allowed = {C.WALL, C.UNKNOWN, C.COLUMN, C.FOOTPRINT, C.STRUCTURE_BELOW, C.HATCH}
    geo = [p for p in drawing.prims if p.role in allowed]
    if walls:
        # Unclassified geometry may *add* to walls we already know about; it
        # may not describe a building somewhere else on the sheet. Without
        # this, a title block — a labelled rectangle on layer 0, which is
        # exactly what unclassified geometry looks like — came back as a room
        # called "GROUND FLOOR PLAN" floating beside the flat.
        x0 = min(x for p in walls for x, _ in p.points)
        y0 = min(y for p in walls for _, y in p.points)
        x1 = max(x for p in walls for x, _ in p.points)
        y1 = max(y for p in walls for _, y in p.points)
        mx, my = (x1 - x0) * 0.2 + 0.5, (y1 - y0) * 0.2 + 0.5
        geo = [p for p in geo
               if any(x0 - mx <= x <= x1 + mx and y0 - my <= y <= y1 + my
                      for x, y in p.points)]
    border = _sheet_border(geo)
    geo = [p for p in geo if p.id not in border]
    for loose in (_loose_things, _loose_outlines):
        things = loose(drawing, geo)
        geo = [p for p in geo if p.id not in things]
    return (geo, "geometry") if len(geo) > len(walls) else (walls, "layer")


#: A border keeps at least this far off the drawing inside it, on two sides or
#: more: a title block stands against the others. A wall has rooms against it.
BORDER_MARGIN = 1.0
#: The long side of the smallest sheet a building is drawn on, in metres.
BORDER_LENGTH = 14.0


def _sheet_border(prims: Sequence[Prim]) -> set:
    """Ids of the line work that is only the border round the sheet.

    With no wall layer to go by, the border's two lines pair into a wall round
    everything: the plans inside it became one building, or the drawing was
    refused for having more wall than rooms. A border is a rectangle at the very
    edge of the drawing, unbroken on all four sides, that nothing but the title
    block comes near.
    """
    segs = [(p.id, a, b) for p in prims for a, b in p.segments]
    rings: List[Tuple[Tuple[float, float, float, float], set]] = []
    border: set = set()
    left = segs
    while len(left) >= 12 and len(rings) < 6:
        x0 = min(min(a[0], b[0]) for _i, a, b in left)
        x1 = max(max(a[0], b[0]) for _i, a, b in left)
        y0 = min(min(a[1], b[1]) for _i, a, b in left)
        y1 = max(max(a[1], b[1]) for _i, a, b in left)
        if rings:                        # how clear the last ring stands of the rest
            (rx0, ry0, rx1, ry1), _ids = rings[-1]
            inside = sum(math.dist(a, b) for _i, a, b in left)
            if sum(m >= BORDER_MARGIN for m in (x0 - rx0, rx1 - x1, y0 - ry0, ry1 - y1)) >= 2 \
                    and inside > 2.0 * (rx1 - rx0 + ry1 - ry0):
                border = set().union(*(ids for _b, ids in rings))
        if max(x1 - x0, y1 - y0) < BORDER_LENGTH:
            break
        ids: set = set()
        for k, at, lo, hi in ((0, x0, y0, y1), (0, x1, y0, y1), (1, y0, x0, x1), (1, y1, x0, x1)):
            on = [(i, *sorted((a[1 - k], b[1 - k]))) for i, a, b in left
                  if abs(a[k] - at) < 1e-3 and abs(b[k] - at) < 1e-3]
            runs = _merge_intervals([(u, v) for _i, u, v in on], 1e-3)
            if len(runs) != 1 or runs[0][1] - runs[0][0] < hi - lo - 2e-3:
                return border
            ids |= {i for i, _u, _v in on}
        rings.append(((x0, y0, x1, y1), ids))
        left = [q for q in left if q[0] not in ids]
    return border


#: Least depth and greatest size of a piece of furniture, in metres.
THING_DEPTH, THING_SIZE = 0.35, 3.5


def _loose_things(drawing: CadDrawing, prims: Sequence[Prim]) -> set:
    """Ids of the line work of blocks that stand clear of everything in a room.

    A table with its chairs is a block whose name may say nothing (``DT-6``), on
    no layer that says anything either, and four chairs in a ring pair up into a
    thick little wall with doorways in it. A column stands alone too, but is one
    outline; a wall of a block meets the walls round it.
    """
    from shapely.geometry import LineString, MultiPoint, box
    from shapely.strtree import STRtree
    refs = [r for r in drawing.inserts if r.role == C.UNKNOWN and r.extents and
            THING_DEPTH <= min(r.extents[2] - r.extents[0], r.extents[3] - r.extents[1]) and
            max(r.extents[2] - r.extents[0], r.extents[3] - r.extents[1]) <= THING_SIZE]
    if not refs:
        return set()
    lines = [LineString(list(p.points) + ([p.points[0]] if p.closed else [])) for p in prims]
    tree = STRtree(lines)
    out: set = set()
    for r in refs:
        area = box(*r.extents)
        near = [int(i) for i in tree.query(area.buffer(0.02), predicate="intersects")]
        own = {i for i in near if prims[i].block == r.name and area.buffer(1e-6).covers(lines[i])}
        if len(own) < 2 or len(own) < len(near):
            continue
        for i in own:
            if prims[i].closed:
                q = list(MultiPoint(prims[i].points).minimum_rotated_rectangle
                         .boundary.coords)
                if len(q) > 4 and min(math.dist(q[0], q[1]), math.dist(q[1], q[2])) >= THING_DEPTH:
                    out |= {prims[j].id for j in own}
                    break
    return out


def _loose_outlines(drawing: CadDrawing, prims: Sequence[Prim]) -> set:
    """Ids of rectangles that are furniture by their shape, and what is in them.

    The same furniture with its blocks exploded: a bed, a wardrobe, a chair. A
    rectangle deeper than a wall and smaller than a room is one, unless it is as
    deep as this drawing's walls are thick (a pier), is joined to other lines and
    has a name in it, or has a wall round it: the inside of a shaft or small room.
    """
    from shapely.geometry import LineString, Point, Polygon
    from shapely.strtree import STRtree
    from . import units as U
    lines = [LineString(list(p.points) + ([p.points[0]] if p.closed else [])) for p in prims]
    shapes = []
    for i, p in enumerate(prims):
        if not p.closed or not 4 <= len(p.points) <= 6:
            continue
        shape = Polygon(p.points)
        frame = shape.minimum_rotated_rectangle
        if shape.area <= 0 or frame.geom_type != "Polygon" or shape.area < 0.95 * frame.area:
            continue
        q = list(frame.exterior.coords)
        size = sorted((math.dist(q[0], q[1]), math.dist(q[1], q[2])))
        if THING_DEPTH <= size[0] and size[1] <= THING_SIZE:
            shapes.append((i, frame, size[0]))
    # Two rectangles one inside the other, a wall apart and room to stand in the
    # inner one: a shaft. The seat of a sofa is as far from its frame, but small.
    shafts = set()
    for i, inner, depth in shapes:
        for j, outer, _depth in shapes if depth >= 1.0 else ():
            if i != j and outer.buffer(1e-3).contains(inner):
                x0, y0, x1, y1 = inner.bounds
                u0, v0, u1, v1 = outer.bounds
                if sum(THICKNESS_BAND[0] <= g <= 0.4
                       for g in (x0 - u0, u1 - x1, y0 - v0, v1 - y1)) >= 3:
                    shafts |= {i, j}
    shapes = [q for q in shapes if q[0] not in shafts]
    if not shapes:
        return set()
    skip = {i for i, _f, _d in shapes}
    modal = U.modal_thickness(U.parallel_pair_distances(
        [s for i, p in enumerate(prims) if i not in skip for s in p.segments]), 1.0)
    names = [Point(t.point) for t in drawing.labels if len(t.text.strip()) > 1]
    tree = STRtree(lines)
    out: set = set()
    for i, frame, depth in shapes:
        if any(abs(depth - t) < 0.02 for t in modal[:3]):
            continue
        # The room's own name is often written across its bed; what has a name
        # and other lines running up to it is a room.
        if any(frame.contains(n) for n in names) and any(
                not frame.buffer(1e-3).covers(lines[int(j)])
                for j in tree.query(frame.buffer(1e-3), predicate="intersects")):
            continue
        walled = 0
        q = list(frame.exterior.coords)
        mid = frame.centroid
        for a, b in zip(q, q[1:]):
            n = ((a[0] + b[0]) / 2.0 - mid.x, (a[1] + b[1]) / 2.0 - mid.y)
            k = 1.0 / math.hypot(*n)
            out_by = lambda c, d: (c[0] + n[0] * k * d, c[1] + n[1] * k * d)  # noqa: E731
            strip = Polygon([out_by(a, 0.04), out_by(b, 0.04), out_by(b, 0.5), out_by(a, 0.5)])
            along = 0.0
            side = math.dist(a, b)
            for j in tree.query(strip, predicate="intersects"):
                for c, d in prims[int(j)].segments if int(j) not in skip else ():
                    cut = LineString([c, d]).intersection(strip)
                    if abs((d[0] - c[0]) * n[0] + (d[1] - c[1]) * n[1]) * k < 0.01 * math.dist(c, d):
                        along = max(along, cut.length)
            walled += along >= 0.8 * side
        if walled <= 2:
            grown = frame.buffer(1e-3)
            out |= {prims[int(j)].id for j in tree.query(grown, predicate="contains")}
    return out


def reconstruct(drawing: CadDrawing, *,
                default_thickness: float = DEFAULT_THICKNESS,
                bridges: Optional[Sequence] = None,
                through: Optional[Sequence] = None,
                exclude: Optional[set] = None,
                spans: Sequence = (),
                ) -> WallResult:
    """Reconstruct wall systems from a read drawing.

    ``exclude`` are ids of line work already read as something else — the
    leaves of door symbols — which must not be read as wall as well.
    ``spans`` are the doors and windows that know their own extent, for the
    ones that fill a gap between two walls (see :func:`span_openings`).
    """
    t0 = time.perf_counter()
    prims, selection = _wall_source_prims(drawing)
    if exclude:
        prims = [p for p in prims if p.id not in exclude]
    from . import units as U
    segs: List[Segment] = []
    for p in prims:
        segs.extend(p.segments)
    modal = U.modal_thickness(U.parallel_pair_distances(segs), 1.0)

    # Curved walls first: what is left once their arcs are taken out is straight.
    bent, prims, curved_length = CV.build(
        prims, band=THICKNESS_BAND, bridges=bridges or (),
        plausibility=lambda t: _thickness_plausibility(t, modal),
        min_radius=CV.MIN_RADIUS if selection == "layer" else 1.0)
    faces = build_faces(prims, bridges=bridges, through=through)
    total_face_length = sum(f.length for f in faces) + 2.0 * curved_length

    outline = _Outline(prims, [t.point for t in drawing.labels]) \
        if selection == "layer" else None
    accepted, leftovers = pair_faces(faces, modal=modal, outline=outline)
    if outline is not None:
        accepted += _outline_pairs(faces, leftovers, outline, modal, accepted)
    # A wall drawn in layers explains more than two lines.
    paired_length = sum((c.t1 - c.t0) * (1.0 + len(c.inner) / 2.0)
                        for c in accepted) + curved_length
    share = paired_length / total_face_length if total_face_length else 0.0

    walls: List[Wall] = []
    n = 0
    misfits: List[Tuple[float, float]] = []
    stepped = 0
    hollow: List[Wall] = []
    for c in accepted:
        pieces, worst = _measured_walls(c)
        across_opening = not _drawn_opposite(c)
        stepped += len(pieces) - 1
        if worst > JOG_TOL:
            misfits.append((worst, c.t1 - c.t0))
        for s, e, thickness, t0_, t1_ in pieces:
            ids_a, layers_a = c.a.provenance(t0_, t1_)
            ids_b, layers_b = c.b.provenance(*sorted((c.on_b(t0_), c.on_b(t1_))))
            n += 1
            walls.append(Wall(
                id="w%d" % n, start=s, end=e, thickness=thickness,
                source_ids=sorted(set(ids_a) | set(ids_b)),
                layer=_dominant_layer(layers_a + layers_b), confidence=0.95,
            ))
            if across_opening:
                walls[-1].confidence = 0.7
                hollow.append(walls[-1])

    method = "paired"
    if share < (PAIRED_SHARE_FOR_DOUBLE_LINE if selection == "layer" else PAIRED_SHARE_AMONG_ALL):
        # Single-line drawing: the line work *is* the centrelines.
        thickness = modal[0] if modal and THICKNESS_BAND[0] <= modal[0] <= THICKNESS_BAND[1] \
            else default_thickness
        walls = []
        n = stepped = 0
        misfits = []
        for f in faces:
            for a, b in f.runs:
                if b - a < MIN_WALL_LENGTH:
                    continue
                pieces, worst = _trace_lines(f, a, b, thickness / 2.0 + 0.03)
                if worst > JOG_TOL:
                    misfits.append((worst, b - a))
                for lo, hi, line in pieces:
                    ids, layers = f.provenance(lo, hi)
                    n += 1
                    walls.append(Wall(
                        id="w%d" % n, start=_on(f, lo, line), end=_on(f, hi, line),
                        thickness=thickness, source_ids=ids,
                        layer=_dominant_layer(layers), confidence=0.7,
                    ))
        method = "single-line"

    carried = carry_openings(walls, hollow) if method == "paired" else 0
    walls = drop_embedded(merge_collinear(walls))
    for i, w in enumerate(walls, 1):
        w.id = "w%d" % i
    steps = build_steps(walls, faces) if method == "paired" else []
    walls = drop_covered_scraps(walls + steps, keep=steps)
    chords, fixed = _curved_walls(bent)
    walls += chords
    extend_to_intersections(walls, fixed=fixed)
    snap_endpoints(walls, fixed=fixed)
    # Two pieces of one wall may have been run out to the same corner.
    curved = {id(w) for w in chords}
    walls = merge_collinear([w for w in walls if id(w) not in curved]) + chords
    # A step in a wall is as short as it is drawn, and so is a chord of a curved
    # one; any other scrap is a jamb.
    walls = [w for w in walls if w.length >= MIN_WALL_LENGTH or id(w) in curved
             or (w.length > STEP_MIN / 2.0 and any(w is s for s in steps))]
    for i, w in enumerate(walls, 1):
        w.id = "w%d" % i
    fixed = frozenset((w.id, k) for w, q in zip(chords, bent) for k in (0, 1) if q.joints[k])
    # Last: doorway-sized gaps between collinear centrelines. Deliberately
    # after extension and snapping, so that a gap which was really a corner
    # has already been closed as one and is not mistaken for a doorway.
    #
    # Each doorway is held as two points on the plan until the walls have
    # stopped moving: an offset from a wall's start is wrong as soon as the
    # start is run out to a corner.
    by_id = {w.id: w for w in walls}
    doorways = [(wid, by_id[wid].point_at(lo), by_id[wid].point_at(hi))
                for wid, lo, hi in close_collinear_gaps(walls)]
    doorways += [(w.id, w.start, w.end) for w, q in zip(chords, bent) if q.inferred]
    extend_to_intersections(walls, fixed=fixed)
    snap_endpoints(walls, fixed=fixed)
    glazed = glazed_walls(walls, drawing, exclude, spans) if GLASS_WALLS else []
    sheets = {w.id: (w.start, w.end) for w in glazed}
    if glazed:
        walls += glazed
        extend_to_intersections(walls, fixed=fixed)
        snap_endpoints(walls, fixed=fixed)
    spanned, _none = span_openings(walls, spans)
    weld_tees(walls, fixed=fixed)
    inferred = [(wid, *_project_span(by_id[wid], p, q)) for wid, p, q in doorways]
    id_map = {w.id: "w%d" % i for i, w in enumerate(walls, 1)}
    panes = [p for p in drawing.prims if p.role == C.WINDOW] if glazed else []
    bars = {id_map[w.id]: _mullions(w, panes) for w in glazed}
    sheets = {id_map[k]: v for k, v in sheets.items()}
    assumed = [w for w in glazed if bars[id_map[w.id]] is None]
    if assumed:
        drawing.warnings.append(
            "%d wall%s of glass (%.1f m) %s drawn without mullions, so even bays of "
            "about %.1f m were assumed"
            % (len(assumed), "" if len(assumed) == 1 else "s",
               sum(w.length for w in assumed), "is" if len(assumed) == 1 else "are",
               GLASS_BAY))
    inferred = [(id_map.get(wid, wid), lo, hi) for wid, lo, hi in inferred]
    for w in walls:
        w.id = id_map[w.id]
    faces += _chord_faces(chords, bent)

    if misfits:
        drawing.warnings.append(
            "%d wall%s (%.1f m) could not be built exactly on the drawn lines: "
            "the two faces are not drawn parallel, or one steps within the "
            "wall. The furthest is %.1f mm from its line."
            % (len(misfits), "" if len(misfits) == 1 else "s",
               sum(l for _w, l in misfits), max(w for w, _l in misfits) * 1000))
    thicknesses = sorted({round(w.thickness, 3) for w in walls})
    stats = {
        "selection": selection,
        "method": method,
        "bridges": len(bridges) if bridges else 0,
        "faces": len(faces),
        "face_length_m": round(total_face_length, 2),
        "paired_length_m": round(paired_length, 2),
        "paired_share": round(share, 3),
        "modal_thickness_m": [round(m, 4) for m in modal[:5]],
        "distinct_thickness_m": thicknesses[:12],
        "walls": len(walls),
        "closed_doorway_gaps": len(inferred),
        "spanning_walls": len(spanned),
        "glazed_walls": len(glazed),
        "glazed_length_m": round(sum(w.length for w in glazed), 2),
        "wall_steps": len(steps),
        "carried_openings": carried,
        "curved_walls": len({q.curve for q in bent}),
        "layered_walls": sum(1 for c in accepted if c.inner),
        #: How far the walls had to depart from the lines they were read from.
        "fit": {
            "tolerance_mm": round(JOG_TOL * 1000, 3),
            "walls_split_at_steps": stepped,
            "approximated_walls": len(misfits),
            "approximated_length_m": round(sum(l for _w, l in misfits), 2),
            "worst_mm": round(max((w for w, _l in misfits), default=0.0) * 1000, 2),
        },
        "wall_length_m": round(sum(w.length for w in walls), 2),
        "seconds": round(time.perf_counter() - t0, 3),
    }
    return WallResult(walls=walls, faces=faces, method=method,
                      leftovers=leftovers, stats=stats,
                      inferred_openings=inferred,
                      spanning={w.id for w in spanned} | {w.id for w in glazed}
                      | {w.id for w, q in zip(chords, bent) if q.opening},
                      glazed={w.id: (sheets.get(w.id), bars.get(w.id)) for w in glazed})


def _curved_walls(bent: Sequence[CV.CurvePiece]) -> Tuple[List[Wall], frozenset]:
    """The chords of every curved wall as walls, and their joints as fixed ends."""
    chords = [Wall(id="c%d" % n, start=q.start, end=q.end, thickness=q.thickness,
                   source_ids=list(q.source_ids), layer=q.layer, confidence=0.95,
                   curve="c%d" % q.curve)
              for n, q in enumerate(bent, 1)]
    return chords, frozenset((w.id, k) for w, q in zip(chords, bent)
                             for k in (0, 1) if q.joints[k])


def _chord_faces(chords: Sequence[Wall], bent: Sequence[CV.CurvePiece]) -> List[Face]:
    """The two drawn faces beside each chord, for the stages that ask for them.

    The arcs left the line work when they became curved walls. Without these an
    opening beside a chord would be judged against no faces at all.
    """
    out: List[Face] = []
    for w, q in zip(chords, bent):
        if q.opening or w.length < 1e-9:
            continue
        angle = w.angle_deg % 180.0
        for side in (-1.0, 1.0):
            p = _shift(w.start, w.normal, side * w.thickness / 2.0)
            e = _shift(w.end, w.normal, side * w.thickness / 2.0)
            f = Face(id="cf%d" % (len(out) + 1), angle=angle, offset=0.0,
                     source_ids=list(q.source_ids), layers=[q.layer])
            (t0, o0), (t1, _o1) = f.param(p), f.param(e)
            t0, t1 = sorted((t0, t1))
            f.offset, f.runs = o0, [(t0, t1)]
            f.rows = [(t0, t1, pid, q.layer) for pid in q.source_ids[:1]]
            f.traces = [(t0, o0, t1, o0)]
            out.append(f)
    return out


def _wall_envelope_ring(walls: Sequence[Wall]):
    """Outer boundary of the union of every wall solid, or None."""
    try:
        from shapely.geometry import Polygon
        from shapely.ops import unary_union
    except Exception:
        return None
    polys = []
    for w in walls:
        if w.length < 1e-9:
            continue
        n = w.normal
        h = w.thickness / 2.0
        polys.append(Polygon([
            (w.start[0] + n[0] * h, w.start[1] + n[1] * h),
            (w.end[0] + n[0] * h, w.end[1] + n[1] * h),
            (w.end[0] - n[0] * h, w.end[1] - n[1] * h),
            (w.start[0] - n[0] * h, w.start[1] - n[1] * h),
        ]))
    if not polys:
        return None
    try:
        union = unary_union(polys)
        parts = [union] if union.geom_type == "Polygon" else list(union.geoms)
        best = max((p for p in parts if p.geom_type == "Polygon"),
                   key=lambda p: p.area, default=None)
        return best.exterior if best is not None else None
    except Exception:
        return None


def label_exterior(walls: Sequence[Wall],
                   footprint: Sequence[XY] = ()) -> None:
    """Mark walls on the building envelope as exterior.

    Thickness alone is not enough — a party wall can be as thick as an outside
    one — so the test is thickness *and* proximity to the footprint boundary.
    """
    if not walls:
        return
    thick = sorted((w.thickness for w in walls), reverse=True)
    ref = thick[max(0, len(thick) // 10)] if thick else DEFAULT_THICKNESS
    ring = None
    if footprint and len(footprint) >= 3:
        try:
            from shapely.geometry import Polygon
            ring = Polygon(footprint).exterior
        except Exception:
            ring = None
    if ring is None:
        # No footprint yet — derive one from the walls themselves. This runs
        # before rooms exist, because whether a wall is exterior is part of
        # deciding what the openings in it are, and that has to be settled
        # before rooms can be linked to them.
        ring = _wall_envelope_ring(walls)
    for w in walls:
        on_envelope = True
        if ring is not None:
            try:
                from shapely.geometry import Point
                mid = Point(*w.midpoint)
                on_envelope = ring.distance(mid) <= max(0.35, w.thickness * 1.5)
            except Exception:
                on_envelope = True
        if on_envelope and w.thickness >= ref * EXTERIOR_THICKNESS_RATIO:
            w.kind = "exterior"
        elif w.thickness <= 0.085:
            w.kind = "partition"
        else:
            w.kind = "interior"
