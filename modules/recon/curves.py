"""
ArchX3D — Walls that curve
==========================
Finds the arcs in a drawing's wall line work and turns each concentric pair
into a wall: the same two-faces-make-a-wall reasoning as
:mod:`modules.recon.walls`, in polar coordinates.

Why curves need their own reading
---------------------------------
The reader flattens an arc to chords, because everything downstream reasons
about straight segments. A door swing survives that. A wall does not: its two
faces are chopped at the same angles but different radii into pieces a hand's
width long, every piece on a support line of its own, and the pairing - which
works on long collinear runs - finds a few scraps, too short to be walls and
too tilted to meet. A round tower came out with no rooms at all.

So the arcs are recovered from the flattened points, which lie *on* the circle
and give it back exactly; two arcs about one centre, a wall's thickness apart,
are a wall; and the curved wall is then written out as straight ones.

A chain of straight walls
-------------------------
The model has no curved wall. It has a chain of short straight walls whose
ends lie on the true centreline and coincide exactly, each carrying the same
``curve`` id, so the builder can mitre the joints and shade the run as one
surface. Chords are short enough that a face is never more than
:data:`CHORD_TOL` off the arc it was drawn as.

A door or a window in a curved wall gets one chord to itself, from jamb to
jamb. An opening has to sit in one straight wall, and a 1.2 m window does not
fit in a 300 mm chord; nor, in a building, is a window curved.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

XY = Tuple[float, float]
Interval = Tuple[float, float]

#: The reader never turns more than this between two chords of an arc, in
#: degrees (``read.CURVE_SAGITTA_RATIO``). A polygon someone drew turns more: a
#: dodecagon turns 30, and its walls are flat.
MAX_CHORD_TURN = 24.0

#: An arc is at least this many chords. Two equal turns in a row happen by
#: chance - a shallow bay window has them.
MIN_CHORDS = 4

#: Points this close to a circle lie on it, in metres.
ON_CIRCLE = 0.0015

#: Arcs whose centres are this close are concentric, in metres.
CONCENTRIC = 0.012

#: Two arcs whose radii differ by less than this are one face, in metres.
SAME_RADIUS = 0.006

#: The tightest curve a wall is built to, at its centreline, in metres. Below
#: it are pipes, basins and rounded corners.
MIN_RADIUS = 0.55

#: The farthest a chord may stand off the arc it replaces, in metres.
CHORD_TOL = 0.004

#: A break in *one* face up to this long is where another wall joins, in metres.
FACE_BREAK = 1.25

#: A break in both faces with nothing drawn in it is a doorway up to this wide,
#: in metres (as :data:`modules.recon.walls.MAX_DOORWAY_GAP`).
DOORWAY = 1.7

#: The widest opening believed to lie in a curved wall, in metres.
OPENING_REACH = 7.0


@dataclass
class ArcFace:
    """Every stretch drawn of one circle: a face of a curved wall."""

    centre: XY
    radius: float
    #: ``(from, to, prim id, layer)``, counter-clockwise, in degrees, ``to``
    #: always the larger.
    rows: List[Tuple[float, float, str, str]] = field(default_factory=list)


@dataclass
class CurvePiece:
    """One chord of a curved wall."""

    start: XY
    end: XY
    thickness: float
    curve: int
    source_ids: List[str]
    layer: str
    #: The span is an opening from jamb to jamb: nothing is drawn along it.
    opening: bool = False
    #: The opening has no evidence but the break itself.
    inferred: bool = False
    #: Whether the start and the end are joints inside the chain.
    joints: Tuple[bool, bool] = (False, False)


# ---------------------------------------------------------------------------
# Arcs from chords
# ---------------------------------------------------------------------------

def _circle_through(points: Sequence[XY]) -> Optional[Tuple[XY, float]]:
    """Least-squares circle through points known to lie close to one."""
    n = len(points)
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    suu = svv = suv = suuu = svvv = suvv = svuu = 0.0
    for x, y in points:
        u, v = x - mx, y - my
        uu, vv = u * u, v * v
        suu += uu
        svv += vv
        suv += u * v
        suuu += uu * u
        svvv += vv * v
        suvv += u * vv
        svuu += v * uu
    det = suu * svv - suv * suv
    if abs(det) < 1e-12 * max(suu, svv, 1e-12) ** 2:
        return None
    a, b = (suuu + suvv) / 2.0, (svvv + svuu) / 2.0
    uc = (a * svv - b * suv) / det
    vc = (b * suu - a * suv) / det
    return (mx + uc, my + vc), math.sqrt(uc * uc + vc * vc + (suu + svv) / n)


def _runs_on_circles(points: Sequence[XY]) -> List[Tuple[int, int, XY, float]]:
    """``(first, last, centre, radius)`` of the arcs a chain of points holds.

    An arc flattened by the reader is chords of one length turning by one
    angle. That is looked for first, being cheap and exact, and the circle is
    then fitted to the run and has to pass through every point of it.
    """
    n = len(points)
    if n < MIN_CHORDS + 1:
        return []
    seg = [(points[i + 1][0] - points[i][0], points[i + 1][1] - points[i][1])
           for i in range(n - 1)]
    length = [math.hypot(*s) for s in seg]
    turn: List[Optional[float]] = [None]
    for i in range(1, n - 1):
        a, b = seg[i - 1], seg[i]
        if length[i - 1] < 1e-9 or length[i] < 1e-9:
            turn.append(None)
            continue
        turn.append(math.degrees(math.atan2(a[0] * b[1] - a[1] * b[0],
                                            a[0] * b[0] + a[1] * b[1])))
    out: List[Tuple[int, int, XY, float]] = []
    i = 0
    while i < n - 1:
        j = i + 1
        while j < n - 1 and turn[j] is not None and 0.05 < abs(turn[j]) <= MAX_CHORD_TURN \
                and abs(length[j] - length[i]) <= 0.01 * length[i] + 1e-4 \
                and (j == i + 1 or abs(turn[j] - turn[i + 1]) <= 0.02 * abs(turn[i + 1]) + 0.05):
            j += 1
        if j - i >= MIN_CHORDS:
            got = _circle_through(points[i:j + 1])
            if got is not None:
                c, r = got
                if all(abs(math.dist(c, p) - r) <= ON_CIRCLE for p in points[i:j + 1]):
                    out.append((i, j, c, r))
                    i = j
                    continue
        i += 1
    return out


def _angle(c: XY, p: XY) -> float:
    return math.degrees(math.atan2(p[1] - c[1], p[0] - c[0])) % 360.0


def find_arcs(prims: Sequence) -> List[Tuple[object, int, int, XY, float, float, float]]:
    """``(prim, first, last, centre, radius, from, to)`` for every arc drawn."""
    out = []
    for p in prims:
        pts = list(p.points)
        if p.closed and len(pts) > 2:
            if math.dist(pts[0], pts[-1]) > 1e-9:
                pts.append(pts[0])
        if len(pts) < MIN_CHORDS + 1:
            continue
        for i, j, c, r in _runs_on_circles(pts):
            a, b = _angle(c, pts[i]), _angle(c, pts[j])
            u = _angle(c, pts[i + 1])
            if (u - a) % 360.0 > 180.0:
                a, b = b, a                     # drawn clockwise
            whole = j - i >= 8 and math.dist(pts[i], pts[j]) < 1e-6
            out.append((p, i, j, c, r, a, a + (360.0 if whole else (b - a) % 360.0)))
    return out


# ---------------------------------------------------------------------------
# Intervals of a circle
# ---------------------------------------------------------------------------

def _merged(rows: Sequence[Interval], gap: float) -> List[Interval]:
    """Intervals joined across breaks up to ``gap`` degrees, round the circle."""
    iv = sorted((a % 360.0, a % 360.0 + min(b - a, 360.0)) for a, b in rows if b > a)
    if not iv:
        return []
    out = [list(iv[0])]
    for a, b in iv[1:]:
        if a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    # The last may run on through zero into the first.
    while len(out) > 1 and out[-1][1] + gap >= out[0][0] + 360.0:
        out[-1][1] = max(out[-1][1], out[0][1] + 360.0)
        out.pop(0)
    if len(out) == 1 and out[0][1] - out[0][0] + gap >= 360.0:
        return [(out[0][0], out[0][0] + 360.0)]
    return [(a, b) for a, b in out]


def _common(a: Sequence[Interval], b: Sequence[Interval]) -> List[Interval]:
    out = []
    for a0, a1 in a:
        for b0, b1 in b:
            for k in (-360.0, 0.0, 360.0):
                lo, hi = max(a0, b0 + k), min(a1, b1 + k)
                if hi - lo > 1e-6:
                    out.append((lo, hi))
    return _merged(out, 1e-6)


def _covers(rows: Sequence[Interval], lo: float, hi: float) -> bool:
    return any(a + k <= lo + 1e-6 and hi - 1e-6 <= b + k
               for a, b in rows for k in (-360.0, 0.0, 360.0))


# ---------------------------------------------------------------------------
# Pairs of arcs
# ---------------------------------------------------------------------------

def _faces(arcs) -> List[List[ArcFace]]:
    """Arcs grouped into circles, and circles about one centre together."""
    groups: List[List[ArcFace]] = []
    for p, _i, _j, c, r, a, b in sorted(arcs, key=lambda t: (-t[4] * (t[6] - t[5]), t[0].id)):
        home = next((g for g in groups if math.dist(g[0].centre, c) <= CONCENTRIC), None)
        if home is None:
            home = []
            groups.append(home)
        face = next((f for f in home if abs(f.radius - r) <= SAME_RADIUS), None)
        if face is None:
            face = ArcFace(centre=home[0].centre if home else c, radius=r)
            home.append(face)
        face.rows.append((a, b, p.id, p.layer))
    return groups


def build(prims: Sequence, *, band: Tuple[float, float], plausibility=None,
          bridges: Sequence = (), min_radius: float = MIN_RADIUS
          ) -> Tuple[List[CurvePiece], List, float]:
    """Curved walls as chains of chords, and the line work left for straight ones.

    Returns ``(pieces, prims, length)``: ``prims`` with every arc that became a
    face of a wall taken out, and the length of curved wall, for the caller's
    account of how much line work was explained.
    """
    arcs = [t for t in find_arcs(prims) if t[4] >= min_radius - band[1]]
    if len(arcs) < 2:
        return [], list(prims), 0.0

    pieces: List[CurvePiece] = []
    used: Dict[str, List[Tuple[XY, float]]] = {}
    total = 0.0
    curve = 0
    for group in _faces(arcs):
        group.sort(key=lambda f: f.radius)
        pairs = []
        for i, fa in enumerate(group):
            for fb in group[i + 1:]:
                t = fb.radius - fa.radius
                if not band[0] <= t <= band[1] or (fa.radius + fb.radius) / 2.0 < min_radius:
                    continue
                both = _common([r[:2] for r in fa.rows], [r[:2] for r in fb.rows])
                span = sum(b - a for a, b in both)
                if math.radians(span) * fb.radius < 0.3:
                    continue
                pairs.append((span * (plausibility(t) if plausibility else 1.0), t, fa, fb))
        taken: Dict[int, bool] = {}
        for _score, t, fa, fb in sorted(pairs, key=lambda q: (-q[0], q[1])):
            if taken.get(id(fa)) or taken.get(id(fb)):
                continue
            taken[id(fa)] = taken[id(fb)] = True
            for f in (fa, fb):
                for _a, _b, pid, _layer in f.rows:
                    used.setdefault(pid, []).append((f.centre, f.radius))
            for chain in _chains(fa, fb, t, bridges):
                curve += 1
                for c in chain:
                    c.curve = curve
                    total += math.dist(c.start, c.end)
                pieces.extend(chain)
    if not pieces:
        return [], list(prims), 0.0
    return pieces, _without(prims, arcs, used), total


def _chains(fa: ArcFace, fb: ArcFace, t: float, bridges: Sequence) -> List[List[CurvePiece]]:
    """The curved walls one pair of arcs makes, cut into chords."""
    c, r = fa.centre, (fa.radius + fb.radius) / 2.0
    per_deg = math.radians(1.0) * r
    drawn = [_merged([row[:2] for row in f.rows], 0.02 / per_deg) for f in (fa, fb)]
    both = _common(*drawn)
    if not both:
        return []

    def at(deg: float) -> XY:
        a = math.radians(deg)
        return (c[0] + r * math.cos(a), c[1] + r * math.sin(a))

    def hole(lo: float, hi: float) -> float:
        """How wide the straight opening between two jamb angles is."""
        return 2.0 * r * math.sin(math.radians(min(hi - lo, 180.0)) / 2.0)

    def jambs(lo: float, hi: float) -> Tuple[float, float]:
        """The angles at which an opening's jambs cross the centreline.

        Jambs are square to the opening, not radial, so each face is broken at
        its own angles and the break both share is as wide as the inner face's.
        The width of the hole is what the two agree on.
        """
        widths, middles = [], []
        for f, iv in zip((fa, fb), drawn):
            for (_a, end), (start, _b) in zip(iv, iv[1:] + [(iv[0][0] + 360.0, 0.0)]):
                for k in (-360.0, 0.0, 360.0):
                    a, b = end + k, start + k
                    if a <= (lo + hi) / 2.0 <= b and b - a < 180.0:
                        widths.append(2.0 * f.radius * math.sin(math.radians(b - a) / 2.0))
                        middles.append((a + b) / 2.0)
        if len(widths) != 2 or abs(widths[0] - widths[1]) > 0.05:
            return lo, hi
        half = math.degrees(math.asin(min(1.0, sum(widths) / 4.0 / r)))
        mid = sum(middles) / 2.0
        return mid - half, mid + half

    def evidenced(lo: float, hi: float) -> bool:
        from shapely.geometry import Point
        middle = Point(*at((lo + hi) / 2.0))
        return any(b.distance(middle) <= t / 2.0 + 0.05 for b in bridges)

    # Joined across every break the wall runs on through; each break in both
    # faces that is joined is an opening.
    spans: List[List[float]] = [list(both[0])]
    holes: List[Tuple[float, float, bool]] = []

    def gap_kind(lo: float, hi: float) -> Optional[str]:
        width = hole(lo, hi)
        if any(_covers(f, lo, hi) for f in drawn) and width <= FACE_BREAK:
            return "wall"
        if width <= OPENING_REACH and evidenced(lo, hi):
            return "evidence"
        return "inferred" if width <= DOORWAY else None

    for lo, hi in both[1:]:
        kind = gap_kind(spans[-1][1], lo)
        if kind is None:
            spans.append([lo, hi])
            continue
        if kind != "wall":
            holes.append((*jambs(spans[-1][1], lo), kind == "inferred"))
        spans[-1][1] = hi
    first, last = spans[0], spans[-1]
    # Round through zero, from the last back to the first. A half circle whose
    # two ends happen to be a doorway apart is not a ring.
    if last[1] - first[0] < 360.0 - 1e-6 and (first[0] + 360.0) - last[1] < 120.0:
        kind = gap_kind(last[1], first[0] + 360.0)
        if kind is not None:
            if kind != "wall":
                holes.append((*jambs(last[1], first[0] + 360.0), kind == "inferred"))
            if len(spans) == 1:
                first[1] = first[0] + 360.0
            else:
                last[1] = first[1] + 360.0
                spans.pop(0)

    out: List[List[CurvePiece]] = []
    step_most = 2.0 * math.degrees(math.acos(max(0.0, 1.0 - CHORD_TOL / (r + t / 2.0))))
    for lo, hi in spans:
        mine = sorted((a + k, b + k, inf) for a, b, inf in holes for k in (-360.0, 0.0, 360.0)
                      if lo - 1e-6 <= a + k and b + k <= hi + 1e-6)
        kept: List[Tuple[float, float, bool]] = []
        for h in mine:
            if not kept or h[0] >= kept[-1][1] - 1e-6:
                kept.append(h)
        # A closed ring starts at a jamb if it has one, so no opening is cut.
        if hi - lo >= 360.0 - 1e-6 and kept:
            shift = kept[0][0] - lo
            lo, hi = lo + shift, hi + shift
        marks: List[Tuple[float, float, Optional[bool]]] = []
        at_deg = lo
        for a, b, inf in kept:
            if a > at_deg + 1e-6:
                marks.append((at_deg, a, None))
            marks.append((a, b, inf))
            at_deg = b
        if hi > at_deg + 1e-6:
            marks.append((at_deg, hi, None))
        chain: List[CurvePiece] = []
        for a, b, inf in marks:
            n = 1 if inf is not None else max(1, int(math.ceil((b - a) / step_most - 1e-9)))
            for k in range(n):
                a0, a1 = a + (b - a) * k / n, a + (b - a) * (k + 1) / n
                ids, layers = _provenance((fa, fb), a0, a1)
                chain.append(CurvePiece(start=at(a0), end=at(a1), thickness=t, curve=0,
                                        source_ids=ids, layer=layers,
                                        opening=inf is not None, inferred=bool(inf)))
        closed = hi - lo >= 360.0 - 1e-6 and len(chain) > 2
        for k, q in enumerate(chain):
            q.joints = (closed or k > 0, closed or k < len(chain) - 1)
            # One point, to the last bit, or the plan's graph does not close.
            q.end = chain[(k + 1) % len(chain)].start if q.joints[1] else q.end
        out.append(chain)
    return out


def _provenance(faces: Sequence[ArcFace], lo: float, hi: float) -> Tuple[List[str], str]:
    ids, by_layer = set(), {}
    for f in faces:
        for a, b, pid, layer in f.rows:
            over = max((min(b + k, hi) - max(a + k, lo)) for k in (-360.0, 0.0, 360.0))
            if over > 1e-6:
                ids.add(pid)
                by_layer[layer] = by_layer.get(layer, 0.0) + over
    if not ids:
        near = min((row for f in faces for row in f.rows),
                   key=lambda row: min(abs((row[0] + row[1] - lo - hi) / 2.0 + k)
                                       for k in (-360.0, 0.0, 360.0)))
        return [near[2]], near[3]
    return sorted(ids), max(sorted(by_layer), key=lambda k: by_layer[k])


def _without(prims: Sequence, arcs, used: Dict[str, List[Tuple[XY, float]]]) -> List:
    """The line work with the arcs that became curved walls taken out."""
    from dataclasses import replace
    gone: Dict[str, List[Tuple[int, int]]] = {}
    for p, i, j, c, r, _a, _b in arcs:
        if any(math.dist(c, uc) <= CONCENTRIC and abs(r - ur) <= SAME_RADIUS
               for uc, ur in used.get(p.id, ())):
            gone.setdefault(p.id, []).append((i, j))
    out = []
    for p in prims:
        cut = gone.get(p.id)
        if not cut:
            out.append(p)
            continue
        pts = list(p.points)
        if p.closed and len(pts) > 2 and math.dist(pts[0], pts[-1]) > 1e-9:
            pts.append(pts[0])
        start = 0
        for i, j in sorted(cut) + [(len(pts) - 1, len(pts) - 1)]:
            if i > start:
                out.append(replace(p, points=pts[start:i + 1], closed=False))
            start = j
    return out
