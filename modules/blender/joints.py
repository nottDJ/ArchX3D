"""
ArchX3D — Where walls end
=========================
The plan outline of every wall in a storey, with its ends cut to meet the walls
it joins. Pure arithmetic: no bpy, no shapely, tested outside Blender.

Why this exists
---------------
A wall record is a centreline and a thickness, so its faces are known exactly
but its *ends* are not: the centreline stops at a junction, and the solid has to
go on to wherever the other wall's face is. Growing each end by half the wall's
**own** thickness is right only when both walls are equally thick and meet at
a right angle. A 100 mm partition meeting a 400 mm wall came out 150 mm short of
the corner, and the 400 mm wall 150 mm past it.

The rule here is the only one that needs no assumption: a corner is where two
faces cross. Each end is cut along the lines through those crossings, so

* at a corner, both faces of both walls run exactly to their intersection,
  whatever the two thicknesses and the angle;
* at a T, the wall that stops is cut to the shape of the one that carries on;
* where three or more walls meet, each takes its own sector.

Walls keep their face lines exactly; only where they stop changes. An opening is
measured along its wall from ``start``, which does not move either.

An end is described by a *profile*: ``[(v, u), ...]``, the distance ``u``
along the wall at which it stops, for each offset ``v`` across it, with ``v``
running from the right face to the left.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

XY = Tuple[float, float]
Profile = List[Tuple[float, float]]

#: Coincident, for numbers rounded on their way through a file, in metres.
JOIN_TOLERANCE = 0.012

#: The distance over which the reconstruction calls two ends one node (see
#: ``topology.build_nodes``), in metres.
NODE_TOLERANCE = 0.12

#: A wall stopping short of the face it runs into by up to this is taken to
#: reach it, in metres: nothing anybody builds is a slot that narrow. More is a
#: gap the drawing has.
REACH_TOLERANCE = 0.04

#: Walls closer to parallel than this do not have a usable face crossing.
PARALLEL_SIN = math.sin(math.radians(8.0))

#: A corner sharper than this makes a spike, so it is squared off: how far a
#: face may run past the junction, in multiples of the thicker half-thickness.
MITRE_LIMIT = 4.0


#: Half the width given to a step in a wall's end, in metres, so that a profile
#: has one ``u`` for every ``v``.
STEP = 5e-5


class _End:
    """One end of one wall, seen from the junction looking into the wall."""

    __slots__ = ("wall", "which", "p", "a", "h", "length", "node")

    def __init__(self, wall: int, which: int, p: XY, a: XY, h: float,
                 length: float, node: Optional[str] = None):
        self.wall, self.which, self.p, self.a = wall, which, p, a
        self.h, self.length, self.node = h, length, node

    def local(self, q: XY) -> Tuple[float, float]:
        """``q`` as (distance into the wall, distance to its left)."""
        dx, dy = q[0] - self.p[0], q[1] - self.p[1]
        return (dx * self.a[0] + dy * self.a[1], -dx * self.a[1] + dy * self.a[0])


def _cross(a: XY, b: XY) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _joined(e: _End, f: _End) -> bool:
    """Whether two wall ends make one junction: each is in the other's wall."""
    if e.wall == f.wall:
        return False
    if math.dist(e.p, f.p) <= 1e-4:
        return True
    # The model names the junction each end belongs to. Where it says two ends
    # share one, a gap between them up to its own clustering distance is slack
    # in the drafting, not a gap in the building.
    same = e.node is not None and e.node == f.node
    slack = NODE_TOLERANCE if same else REACH_TOLERANCE
    ue, ve = e.local(f.p)
    uf, vf = f.local(e.p)
    if abs(ve) > e.h + slack or abs(vf) > f.h + slack:
        return False
    if abs(_cross(e.a, f.a)) < PARALLEL_SIN:
        return abs(ue) <= slack
    return abs(ue) <= f.h + slack and abs(uf) <= e.h + slack


def _line_crossing(e: _End, ve: float, f: _End, vf: float) -> Optional[float]:
    """How far into ``e`` its line at offset ``ve`` crosses ``f``'s at ``vf``."""
    s = _cross(e.a, f.a)
    if abs(s) < PARALLEL_SIN:
        return None
    ex, ey = e.p[0] - e.a[1] * ve, e.p[1] + e.a[0] * ve
    fx, fy = f.p[0] - f.a[1] * vf, f.p[1] + f.a[0] * vf
    return _cross((fx - ex, fy - ey), f.a) / s


def _centre(cluster: Sequence[_End]) -> XY:
    """Where the junction is: the crossing of its two least parallel walls."""
    best, pair = 0.0, None
    for i, e in enumerate(cluster):
        for f in cluster[:i]:
            s = abs(_cross(e.a, f.a))
            if s > best:
                best, pair = s, (e, f)
    if pair is not None and best >= PARALLEL_SIN:
        e, f = pair
        u = _line_crossing(e, 0.0, f, 0.0)
        return (e.p[0] + e.a[0] * u, e.p[1] + e.a[1] * u)
    n = float(len(cluster))
    return (sum(e.p[0] for e in cluster) / n, sum(e.p[1] for e in cluster) / n)


def _gap_corner(right: _End, left: _End, centre: XY) -> Tuple[float, float]:
    """Where the faces either side of one gap between walls meet.

    ``left`` is the next wall counter-clockwise from ``right``, so the faces that
    look at each other are ``right``'s left one and ``left``'s right one. Returns
    how far into each wall its face stops.
    """
    cr, cl = right.local(centre)[0], left.local(centre)[0]
    turn = math.atan2(_cross(right.a, left.a),
                      right.a[0] * left.a[0] + right.a[1] * left.a[1]) % (2 * math.pi)
    hmax = max(right.h, left.h)
    ur = _line_crossing(right, right.h, left, -left.h)
    if ur is None:
        # Running straight on, or as good as: they butt, overlapping by the few
        # millimetres that keep a slight bend from opening a crack.
        lap = min(hmax, hmax * abs(math.tan((math.pi - turn) / 2.0)))
        return cr - lap, cl - lap
    ul = _line_crossing(left, -left.h, right, right.h)
    # Nearly in line but of different thickness, the faces cross a long way
    # off and the true shape is a step. Nearly folded back, they make a spike.
    limit = hmax * (1.6 if abs(turn - math.pi) < math.radians(35) else MITRE_LIMIT)
    if abs(ur - cr) > limit or abs(ul - cl) > limit:
        lap = min(hmax, hmax * abs(math.tan((math.pi - turn) / 2.0)))
        return cr - lap, cl - lap
    return ur, ul


def _distinct(cluster: Sequence[_End]) -> List[_End]:
    """A junction's walls without the ones that would confuse its corners.

    A stub shorter than it is thick has both ends in one junction and so no
    direction of its own there. Two walls leaving the same way are one wall
    recorded twice; the thicker speaks for both. What is left out keeps its
    square end, inside the walls that stay.
    """
    seen: Dict[int, int] = {}
    for e in cluster:
        seen[e.wall] = seen.get(e.wall, 0) + 1
    kept: List[_End] = []
    for e in sorted((e for e in cluster if seen[e.wall] == 1),
                    key=lambda e: (-e.h, -e.length, e.wall)):
        if not any(abs(_cross(e.a, f.a)) < PARALLEL_SIN
                   and e.a[0] * f.a[0] + e.a[1] * f.a[1] > 0 for f in kept):
            kept.append(e)
    return kept


def _opening_reach(e: _End, spans: Sequence[Tuple[float, float]]) -> float:
    """How far into the wall the opening nearest this end starts."""
    if e.which == 0:
        return min([u0 for u0, _u1 in spans] or [math.inf])
    return min([e.length - u1 for _u0, u1 in spans] or [math.inf])


def _through_walls(ring: Sequence[_End], left_of: Dict[int, float],
                   right_of: Dict[int, float], spans) -> Tuple[int, ...]:
    """The walls of a junction that must run through it, when there are any.

    A shared cut leaves part of the neighbouring wall inside this one's corner.
    That is where it belongs until this wall has an opening so close to the
    corner that the neighbour would stick out into it. Then this wall, and the
    one in line with it if there is one, runs through and the rest stop at its
    face. Nothing about the outline changes, only which wall it belongs to.
    """
    worst, chosen = JOIN_TOLERANCE / 100.0, None
    for k, e in enumerate(ring):
        intrusion = max(left_of[k], right_of[k]) - _opening_reach(e, spans[e.wall])
        if intrusion > worst:
            worst, chosen = intrusion, k
    if chosen is None:
        return ()
    e = ring[chosen]
    if len(ring) == 2:
        return (chosen,) if abs(_cross(e.a, ring[1 - chosen].a)) >= 0.5 else ()
    for k, f in enumerate(ring):
        if k != chosen and abs(_cross(e.a, f.a)) < PARALLEL_SIN and \
                e.a[0] * f.a[0] + e.a[1] * f.a[1] < 0:
            return (chosen, k)
    return ()


def _far_edge(e: _End, f: _End) -> Profile:
    """``e`` run on to the far face of ``f``, the wall it makes a corner with."""
    face = -f.h if _cross(f.a, e.a) > 0 else f.h
    return [(v, _line_crossing(e, v, f, face)) for v in (-e.h, e.h)]


def _clusters(ends: Sequence[_End]) -> List[List[_End]]:
    """Ends grouped into junctions."""
    parent = list(range(len(ends)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    cell = 2 * max([e.h for e in ends] or [0.0]) + 2 * NODE_TOLERANCE
    grid: Dict[Tuple[int, int], List[int]] = {}
    for i, e in enumerate(ends):
        kx, ky = int(e.p[0] // cell), int(e.p[1] // cell)
        for gx in (kx - 1, kx, kx + 1):
            for gy in (ky - 1, ky, ky + 1):
                for j in grid.get((gx, gy), ()):
                    if find(i) != find(j) and _joined(e, ends[j]):
                        parent[find(i)] = find(j)
        grid.setdefault((kx, ky), []).append(i)
    groups: Dict[int, List[_End]] = {}
    for i, e in enumerate(ends):
        groups.setdefault(find(i), []).append(e)
    return list(groups.values())


def _passes(e: _End, f: _End) -> bool:
    """Whether a wall comes out past the far side of another it meets.

    A column drawn with the walls stands a little proud of them, and the wall in
    line with it ends where the column does. It neither stops against the other
    wall nor shares a corner with it: cut as if it did, the column lost its nib.
    """
    if abs(_cross(e.a, f.a)) < PARALLEL_SIN:
        return False
    v = f.local(e.p)[1]
    return abs(v) > f.h + 5e-3 and (v > 0) != (_cross(f.a, e.a) > 0)


def _run_into(e: _End, others: Sequence[Tuple[int, _End]], holes) -> Optional[Profile]:
    """The profile of a wall that stops against the side of another."""
    best = None
    for index, f in others:
        if index == e.wall or abs(_cross(e.a, f.a)) < PARALLEL_SIN:
            continue
        u, v = f.local(e.p)
        if not (0.0 <= u <= f.length) or abs(v) > f.h + REACH_TOLERANCE:
            continue
        if _passes(e, f):
            return None
        if best is None or abs(v) < best[0]:
            best = (abs(v), index, f)
    if best is None:
        return None
    _d, index, f = best
    # Which face of the other wall this one arrives at. Stop on its centreline,
    # so the two overlap and no light gets between them — unless there is an
    # opening right there, where the overlap would stick out into the hole.
    near = f.h if _cross(f.a, e.a) > 0 else -f.h
    reach = e.h / abs(_cross(e.a, f.a))
    u_at = f.local(e.p)[0]
    blocked = any(u0 < u_at + reach and u1 > u_at - reach for u0, u1 in holes[index])
    stop = near if blocked else 0.0
    right, left = (_line_crossing(e, s * e.h, f, stop) for s in (-1, 1))
    if max(abs(right), abs(left)) > f.h * MITRE_LIMIT + REACH_TOLERANCE + e.h * MITRE_LIMIT:
        return None
    return [(-e.h, right), (e.h, left)]


def _to_wall(e: _End, profile: Profile) -> Profile:
    """An end's own profile, restated along the wall from its ``start``."""
    if e.which == 0:
        return profile
    return [(-v, e.length - u) for v, u in reversed(profile)]


def square_ends(h: float, length: float) -> Tuple[Profile, Profile]:
    """The profiles of a wall that joins nothing."""
    return [(-h, 0.0), (h, 0.0)], [(-h, length), (h, length)]


def end_profiles(walls: Sequence[dict],
                 holes: Optional[Dict[str, Sequence[Tuple[float, float]]]] = None,
                 default_thickness: float = 0.15,
                 ) -> List[Optional[Tuple[Profile, Profile]]]:
    """``(start, end)`` profiles for each wall, or ``None`` for one of no length.

    ``holes`` gives the ``(u0, u1)`` spans of each wall's openings, by wall id; a
    wall running into the side of another is kept out of them.
    """
    ends: List[_End] = []
    bodies: List[Tuple[int, _End]] = []
    spans: List[Sequence[Tuple[float, float]]] = []
    out: List[Optional[Tuple[Profile, Profile]]] = []
    for i, w in enumerate(walls):
        sx, sy = float(w["start"][0]), float(w["start"][1])
        ex, ey = float(w["end"][0]), float(w["end"][1])
        length = math.hypot(ex - sx, ey - sy)
        spans.append((holes or {}).get(w.get("id"), ()))
        if length < 1e-6:
            out.append(None)
            continue
        d = ((ex - sx) / length, (ey - sy) / length)
        h = float(w.get("thickness", default_thickness)) / 2.0
        out.append(square_ends(h, length))
        nodes = tuple(w.get("node_ids") or ()) + (None, None)
        start = _End(i, 0, (sx, sy), d, h, length, nodes[0])
        bodies.append((i, start))
        ends.append(start)
        ends.append(_End(i, 1, (ex, ey), (-d[0], -d[1]), h, length, nodes[1]))

    def put(e: _End, profile: Profile) -> None:
        start, end = out[e.wall]
        out[e.wall] = ((_to_wall(e, profile), end) if e.which == 0
                       else (start, _to_wall(e, profile)))

    clusters: List[List[_End]] = []
    for cluster in _clusters(ends):
        past = [e for e in cluster if any(_passes(e, f) for f in cluster if f.wall != e.wall)]
        clusters += [[e for e in cluster if not any(e is q for q in past)]] + [[e] for e in past]
    for cluster in clusters:
        cluster = _distinct(cluster)
        if not cluster:
            continue
        if len(cluster) == 1:
            profile = _run_into(cluster[0], bodies, spans)
            if profile is not None:
                put(cluster[0], profile)
            continue
        centre = _centre(cluster)
        ring = sorted(cluster, key=lambda e: math.atan2(e.a[1], e.a[0]))
        n = len(ring)
        left_of: Dict[int, float] = {}
        right_of: Dict[int, float] = {}
        for k in range(n):
            j = (k + 1) % n
            left_of[k], right_of[j] = _gap_corner(ring[k], ring[j], centre)
        through = _through_walls(ring, left_of, right_of, spans)
        for k, e in enumerate(ring):
            cu, cv = e.local(centre)
            if k in through:
                # This wall carries on to the far side of the junction and the
                # others stop against it, so its opening's edge is its own.
                put(e, [(-e.h, min(cu, right_of[k])), (e.h, min(cu, left_of[k]))]
                    if len(through) == 2 else
                    _far_edge(e, ring[1 - k]))
                continue
            profile = [(-e.h, right_of[k]), (e.h, left_of[k])]
            if through and n == 2:
                f = ring[1 - k]
                face = f.h if _cross(f.a, e.a) > 0 else -f.h
                profile = [(v, _line_crossing(e, v, f, face)) for v in (-e.h, e.h)]
            elif through and abs(cv) < e.h * 0.98:
                # In line but not equally thick, the two through walls leave a
                # step, and this one is cut to fit it.
                r, l = profile[0][1], profile[1][1]
                profile[1:1] = [(cv - STEP, r), (cv + STEP, l)]
            elif n > 2 and abs(cv) < e.h * 0.98:
                profile.insert(1, (cv, cu))
            put(e, profile)

    # A wall shorter than its two mitres would come out inside out.
    for i, body in bodies:
        if not _ordered(*out[i]):
            out[i] = square_ends(body.h, body.length)
    return out


def _at(profile: Profile, v: float) -> float:
    """The profile's ``u`` at offset ``v``."""
    if v <= profile[0][0]:
        return profile[0][1]
    for (v0, u0), (v1, u1) in zip(profile, profile[1:]):
        if v <= v1:
            return u0 if v1 - v0 < 1e-12 else u0 + (u1 - u0) * (v - v0) / (v1 - v0)
    return profile[-1][1]


def _ordered(start: Profile, end: Profile) -> bool:
    vs = {v for v, _u in start} | {v for v, _u in end}
    return all(_at(end, v) - _at(start, v) >= -1e-9 for v in vs)


def strip(start: Profile, end: Profile, u0: float, u1: float) -> List[Tuple[float, float]]:
    """The part of a wall's outline between two cuts square across it.

    ``(u, v)`` points, counter-clockwise; empty when the cuts leave nothing.
    """
    vs = {v for v, _u in start} | {v for v, _u in end}
    for profile, cuts in ((start, (u0, u1)), (end, (u0, u1))):
        for (va, ua), (vb, ub) in zip(profile, profile[1:]):
            for c in cuts:
                if (ua - c) * (ub - c) < 0:
                    vs.add(va + (vb - va) * (c - ua) / (ub - ua))
    low: List[Tuple[float, float]] = []
    high: List[Tuple[float, float]] = []
    for v in sorted(vs):
        a = max(u0, _at(start, v))
        b = min(u1, _at(end, v))
        if b < a - 1e-9:
            if low:
                break
            continue
        low.append((a, v))
        high.append((max(a, b), v))
    ring = list(reversed(low)) + high       # up the start is clockwise
    out: List[Tuple[float, float]] = []
    for p in ring:
        if not out or math.dist(p, out[-1]) > 1e-6:
            out.append(p)
    while len(out) > 1 and math.dist(out[0], out[-1]) <= 1e-6:
        out.pop()
    # Points on a straight run add faces and nothing else.
    kept = [p for k, p in enumerate(out)
            if abs(_cross((p[0] - out[k - 1][0], p[1] - out[k - 1][1]),
                          (out[(k + 1) % len(out)][0] - p[0],
                           out[(k + 1) % len(out)][1] - p[1]))) > 1e-10]
    if len(kept) < 3:
        return []
    area = sum(_cross(kept[k - 1], kept[k]) for k in range(len(kept))) / 2.0
    return kept if area > 1e-7 else []
