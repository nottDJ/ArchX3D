"""
ArchX3D — The wall round the plot
=================================
A house plan very often shows its compound wall: the site is walled, the wall is
drawn like any other, on the same layer. The wall graph cannot tell it from the
house. A yard a metre or two wide closes into a room like any other, so the house
gained a storey-high wall round its garden and a roof over it; a wider yard left
more wall outside the building than in it, and the drawing was refused.

What says that ground is outside
--------------------------------
Two things, either of which is enough, and both of which need the house itself to
be there, with rooms of its own:

* **Windows look onto it, and it wraps round the house.** A room is not lit by
  the garden's windows. An unnamed space that turns a corner of the house, has a
  window of a room opening onto it and no window in its own outer wall is the
  open ground between house and boundary. Most of that outer wall has to be a
  wall of nothing else, or a terrace round the corner of a house would do.
* **A wall stands free round everything.** It touches the house nowhere, runs
  round most of it, and has no window in it.

A space that has a room's name is never taken: ``WAREHOUSE`` round an office with
windows is a warehouse. One on a single side of the house stays too, because an
unnamed verandah looks just like it.

The wall is then left out of the building and reported, not built.
"""

from __future__ import annotations

import math
from typing import Dict, List, Sequence, Set, Tuple

from .ir import Opening, Room, Wall

#: A space wraps round something when it fills less than this share of its hull.
WRAPS = 0.75

#: A free-standing wall goes round the house when it is at least this share as
#: long as the outline round it. A gate, or one side left to a neighbour, is open.
ROUND = 0.6

#: The share of the outline round open ground that its own wall has to make up.
FENCED = 0.45

#: What may be written on open ground, besides nothing.
_OPEN = frozenset({"unknown", "garage", "patio", "terrace", "deck", "porch", "balcony"})

REASON = "a wall round the plot, not part of the building"


def _windows(openings: Sequence[Opening]) -> Dict[str, List[Opening]]:
    out: Dict[str, List[Opening]] = {}
    for o in openings:
        if o.kind == "window":
            out.setdefault(o.wall_id, []).append(o)
    return out


def _wrapping(rooms: Sequence[Room], walls: Sequence[Wall],
              openings: Sequence[Opening]) -> Tuple[Set[str], Set[str]]:
    """Spaces that are open ground, and the walls only they are bounded by."""
    from shapely.geometry import Point, Polygon
    shapes = {r.id: Polygon(r.polygon, r.holes).buffer(0) for r in rooms}
    windows = _windows(openings)
    by_id = {w.id: w for w in walls}
    ground: Set[str] = set()

    def sides(w: Wall, o: Opening) -> List[str]:
        """The rooms just off each face of the wall at an opening."""
        n = w.normal if hasattr(w, "normal") else (-w.direction[1], w.direction[0])
        found = []
        for sign in (1.0, -1.0):
            d = sign * (w.thickness / 2.0 + 0.15)
            p = Point(o.position[0] + n[0] * d, o.position[1] + n[1] * d)
            found.append(next((i for i, s in shapes.items() if s.contains(p)), ""))
        return found

    looked_on: Dict[str, int] = {}
    looks_out: Set[str] = set()
    for wall_id, there in windows.items():
        w = by_id.get(wall_id)
        for o in there if w is not None else ():
            a, b = sides(w, o)
            if a and b:
                looked_on[a] = looked_on.get(a, 0) + 1
                looked_on[b] = looked_on.get(b, 0) + 1
            elif a or b:
                looks_out.add(a or b)
    for r in rooms:
        s = shapes[r.id]
        if _is_ground(r) and looked_on.get(r.id) and r.id not in looks_out and not s.is_empty and \
                s.area < WRAPS * s.convex_hull.area:
            ground.add(r.id)
    if not ground or len(rooms) - len(ground) < 2:
        return set(), set()
    kept = [shapes[r.id].buffer(0.05) for r in rooms if r.id not in ground]
    lone: Set[str] = set()
    for i in sorted(ground):          # a copy: some are given back
        near = shapes[i].buffer(0.05)
        fence = {w.id: w.length for w in walls if _body(w).intersects(near)
                 and not any(_body(w).intersects(s) for s in kept)}
        # Open ground is fenced by a wall that is nothing else's. A terrace or a
        # balcony round a corner of the house has the house's walls round it.
        if sum(fence.values()) >= FENCED * shapes[i].convex_hull.length:
            lone |= set(fence)
        else:
            ground.discard(i)
    return ground, lone


def _says_open(label: str) -> bool:
    import re
    return bool(re.search(r"\b(SET ?BACK|OPEN|YARD|SITE|PLOT|COMPOUND|BOUNDARY|LAWN|GARDEN|"
                          r"DRIVE ?WAY|ROAD|GATE|PATH|WAY|SUMP|SEPTIC|TANK|BORE ?WELL|WELL)\b", label.upper()))


def _body(w: Wall):
    from shapely.geometry import LineString
    return LineString([w.start, w.end]).buffer(w.thickness / 2.0, cap_style=2)


def _is_ground(r: Room) -> bool:
    """Whether what is written in a space, if anything, could be open ground."""
    if r.room_type not in _OPEN:
        return False
    return r.room_type != "unknown" or not r.label or _says_open(r.label)


def _standing_round(walls: Sequence[Wall], openings: Sequence[Opening],
                    rooms: Sequence[Room]) -> Set[str]:
    """Walls that touch the house nowhere and go round it."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    from .topology import wall_solids
    if len(walls) < 5:
        return set()
    solid = wall_solids(walls, grow=0.02)
    pieces = [p for p in getattr(solid, "geoms", [solid]) if not p.is_empty]
    if len(pieces) < 2:
        return set()
    windows = set(_windows(openings))
    named = [Polygon(r.polygon, r.holes).buffer(0.05) for r in rooms if not _is_ground(r)]
    members = [{w.id for w in walls if p.intersects(_body(w).centroid.buffer(1e-3))}
               for p in pieces]
    out: Set[str] = set()
    # From the outside in: a wall round the plot can only go round what is left.
    for i in sorted(range(len(pieces)), key=lambda i: -pieces[i].convex_hull.area):
        ids, hull = members[i], pieces[i].convex_hull
        rest = [pieces[j] for j in range(len(pieces)) if j != i and not members[j] <= out
                and hull.buffer(-0.05).contains(pieces[j])]
        if not ids or ids & windows or not rest:
            continue
        length = sum(w.length for w in walls if w.id in ids)
        cells = [r for q in rest for r in q.interiors]
        glazed = any(windows & members[j] for j in range(len(pieces))
                     if j != i and any(pieces[j] is q for q in rest))
        if len(cells) < 2 or not glazed or length < ROUND * hull.length or \
                len(pieces[i].interiors) > 1 or \
                unary_union(rest).convex_hull.area < 0.05 * hull.area:
            continue
        # A room with a name between this wall and the house makes it a building.
        if any(n.intersects(pieces[i]) for n in named):
            continue
        out |= ids
    return out


def _cut_back(walls: Sequence[Wall], lost: Sequence[Wall], openings: Sequence[Opening],
              result) -> None:
    """Take off a house wall what runs on past the house as the plot's wall.

    Built on the boundary and as thick as the wall round the plot, the two are
    one wall on paper. What is left of it past the last room, and past the last
    wall that meets it, went with the plot.
    """
    from shapely.geometry import LineString, Polygon
    rooms = [Polygon(r.polygon).buffer(0.05) for r in result.rooms]
    bodies = {w.id: _body(w) for w in walls}
    far = [_body(w).buffer(0.05) for w in lost]
    for w in walls:
        if not any(bodies[w.id].intersects(b) for b in far):
            continue
        wide = LineString([w.start, w.end]).buffer(w.thickness / 2.0 + 0.05, cap_style=2)
        held: List[float] = []
        for shape in rooms + [b for i, b in bodies.items() if i != w.id]:
            met = wide.intersection(shape)
            for q in getattr(met, "geoms", [met]):
                if not q.is_empty and q.geom_type == "Polygon":
                    held += [(x - w.start[0]) * w.direction[0] + (y - w.start[1]) * w.direction[1]
                             for x, y in q.exterior.coords]
        for o in openings:
            if o.wall_id == w.id:
                held += [o.offset - o.width / 2.0, o.offset + o.width / 2.0]
        if not held:
            continue
        lo, hi, length = max(0.0, min(held)), min(w.length, max(held)), w.length
        lo, hi = (lo if lo > 0.3 else 0.0), (hi if hi < length - 0.3 else length)
        if (lo, hi) == (0.0, length) or hi - lo < 0.3:
            continue
        ends = {w.start: w.point_at(lo), w.end: w.point_at(hi)}
        for n in result.nodes:
            if w.id in n.wall_ids:
                for old, new in ends.items():
                    if math.dist(n.point, old) < 0.05:
                        n.point = new
        w.start, w.end = ends[w.start], ends[w.end]
        for o in openings:
            if o.wall_id == w.id:
                o.offset = round(o.offset - lo, 6)


def set_apart(plan_walls: Sequence[Wall], walls: List[Wall], openings: List[Opening],
              result, part, prims: Sequence = ()) -> List[str]:
    """Take the wall round the plot, and the ground inside it, out of the plan.

    ``plan_walls`` are all the walls of the sheet, ``walls`` those that belong to
    a structure. Everything is changed in place; the ids taken are returned.
    """
    ground, gone = _wrapping(result.rooms, walls, openings)
    gone |= _standing_round([w for w in plan_walls if w.id not in gone], openings, result.rooms)
    if not gone:
        return []
    inside = [r for r in result.rooms if r.id not in ground]
    # A space left with nothing but the plot's wall on one side was the plot's.
    from shapely.geometry import Polygon
    bodies = [_body(w) for w in plan_walls if w.id in gone]
    kept = []
    for r in inside:
        s = Polygon(r.polygon, r.holes).buffer(0.05)
        if _is_ground(r) and any(s.intersects(b) for b in bodies) and \
                s.area < WRAPS * s.convex_hull.area:
            ground.add(r.id)
        else:
            kept.append(r)
    result.rooms[:] = kept
    for r in result.rooms:
        r.neighbour_ids = [i for i in r.neighbour_ids if i not in ground]
        r.boundary_wall_ids = [i for i in r.boundary_wall_ids if i not in gone]
    for n in result.nodes:
        n.wall_ids = [i for i in n.wall_ids if i not in gone]
    result.nodes[:] = [n for n in result.nodes if n.wall_ids]
    openings[:] = [o for o in openings if o.wall_id not in gone]
    lost = [w for w in walls if w.id in gone]
    walls[:] = [w for w in walls if w.id not in gone]
    _cut_back(walls, lost, openings, result)
    for s in part.structures:
        s.walls[:] = [w for w in s.walls if w.id not in gone]
    part.structures[:] = [s for s in part.structures if s.walls]
    from shapely.ops import unary_union
    from .topology import wall_solids
    bounded = {r.id: Polygon(r.polygon) for r in result.rooms}
    for s in part.structures:
        own = {w.id for w in s.walls}
        s.region = unary_union([wall_solids(s.walls)] + [
            bounded[r.id] for r in result.rooms if own & set(r.boundary_wall_ids)])
    part.plot_lines |= {i for w in plan_walls if w.id in gone for i in w.source_ids}
    # And what lies in it but made no wall: the ends beside a gate, a pier.
    from shapely.geometry import LineString
    along = unary_union([LineString([w.start, w.end]).buffer(w.thickness / 2.0 + 0.05, cap_style=3)
                         for w in plan_walls if w.id in gone])
    part.plot_lines |= {p.id for p in prims if len(p.points) >= 2
                        and along.covers(LineString(p.points))}
    left = []
    for u in part.unassigned:
        u["wall_ids"] = [i for i in u["wall_ids"] if i not in gone]
        if u["wall_ids"]:
            left.append(u)
    part.unassigned[:] = left + [{
        "wall_ids": sorted(gone), "reason": REASON, "kind": "plot",
        "length_m": round(sum(w.length for w in plan_walls if w.id in gone), 2)}]
    return sorted(gone)
