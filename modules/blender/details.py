"""
ArchX3D — Finishing the shell
=============================
What makes an extruded plan read as a building: skirting boards, door casings,
window sills and boards, thresholds, the edge of every floor slab, guards on
balconies and stairs, and stairs with a sloping underside. Pure arithmetic: no
bpy, so every rule here is tested outside Blender.

What it may and may not do
--------------------------
Everything here is *added to* the architectural model and none of it changes the
model. A wall's faces, an opening's hole and a floor's level are where the
reconstruction put them; a casing stands on the wall's face beside the hole,
never in it. ``tools/verify_build.py`` measures the walls after all of this has
been built and has to find them where they were.

Nor is anything put where the plan gives no reason for it. A guard goes on the
edge of a floor somebody could fall off: an outdoor room's open side above the
ground, a stairwell, the side of a flight with no wall. Skirting goes where a
wall meets the floor of a room, stops at doors, and is left out of rooms that
are tiled. There is one rule for each of these and no exception for any drawing.

Keeping out of the way
----------------------
People walk through the model and its doors swing. Nothing here narrows a
doorway; casings are thin enough for a leaf hung on the same face to turn past
them, and guards leave the way on and off a stair open.
"""

from __future__ import annotations

import math
import re
from typing import Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

from . import openings as fills
from .outline import (Areas, clean, distance, grown, inside, runs, signed_area as ring_area,
                      within, without)

XY = Tuple[float, float]
Span = Tuple[float, float]

# ---------------------------------------------------------------------------
# Rooms
# ---------------------------------------------------------------------------

#: Rooms with tiled walls and a tiled floor, and so no skirting.
WET = frozenset({"bathroom"})
#: Rooms that are swept or hosed out rather than lived in.
BARE = frozenset({"garage"})

#: How far tiles go up the wall of a wet room, in metres: door height.
DADO = 2.1
#: The darker foot of an outside wall at the ground, in metres.
PLINTH = 0.45

#: What a wall's side faces, when it is not a room.
OUTSIDE, UNROOMED, COVERED = "outside", "unroomed", ""

#: How far off a wall's face to look for what is there, in metres.
PROBE = 0.02
#: A room whose outline stops short of the face is looked for this far off.
PROBE_FAR = 0.15


#: Spaces that are not rooms: open to the sky, or running up through the storeys.
COURTYARD, SHAFT = "courtyard", "shaft"
#: What a lift is called on a plan.
_LIFT = re.compile(r"\b(lifts?|elevators?|ascensor|ascenseur|aufzug|fahrstuhl|elevador|"
                   r"ascensore)\b(?!.*\b(lobby|hall|foyer|corridor|passage|room)\b)",
                   re.IGNORECASE)


def spaces(level: dict, kind: str) -> List[dict]:
    """A storey's courtyards, or its shafts: ``level["spaces"]``, when it has any."""
    return [s for s in level.get("spaces") or ()
            if s.get("room_type") == kind and len(s.get("polygon") or ()) >= 3]


def lifts(level: dict) -> List[dict]:
    """The lifts of a storey, whether listed as shafts or, as they were, as rooms."""
    return [r for r in list(level.get("spaces") or ()) + list(level.get("rooms") or ())
            if _LIFT.search(str(r.get("label") or "")) and len(r.get("polygon") or ()) >= 3]


def openings_through(level: dict) -> List[Sequence[Sequence[float]]]:
    """Every hole in a storey's outline: its courtyards and light wells.

    ``footprint_holes`` has them. A courtyard listed only among the spaces is
    one all the same; and a hole with an indoor room standing in it is a mistake
    in the outline, not a hole: the room has a floor and a roof.
    """
    indoors = Areas((r["polygon"], r.get("id")) for r in level.get("rooms") or ()
                    if not r.get("is_exterior") and len(r.get("polygon") or ()) >= 3)

    def lived_in(hole) -> bool:
        # Most of it, not some: a yard can have a building standing in it.
        ring, middle = clean(hole), within(hole)
        points = [middle] + [((3 * q[0] + middle[0]) / 4, (3 * q[1] + middle[1]) / 4)
                             for q in ring]
        points = [p for p in points if inside(p, hole)]
        return 2 * sum(bool(indoors.at(p)) for p in points) > len(points)

    holes = [h for h in level.get("footprint_holes") or ()
             if len(h) >= 3 and not lived_in(h)]
    return holes + [c["polygon"] for c in spaces(level, COURTYARD)
                    if not any(inside(within(c["polygon"]), h) for h in holes)]


def encloses(outer: Sequence[Sequence[float]], hole: Sequence[Sequence[float]]) -> bool:
    """Whether a hole is in an outline, rather than the outline in the hole."""
    middle = within(hole)
    return all(inside((q[0] + (middle[0] - q[0]) * 1e-3, q[1] + (middle[1] - q[1]) * 1e-3),
                      outer) for q in clean(hole))


def islands(level: dict) -> List[Sequence[Sequence[float]]]:
    """The parts of a storey that stand inside one of its own courtyards."""
    holes = openings_through(level)
    return [p for p in level.get("footprint_parts") or ()
            if len(p) >= 3 and any(encloses(h, p) for h in holes)]


class Setting:
    """What is around the walls of one storey.

    ``pieces`` gives a room's floor as ``(outline, holes)`` with any stairwell
    taken out, so that nothing is stood on the air above a stair.
    """

    def __init__(self, level: dict, solids: Dict[str, Sequence[XY]], pieces):
        self.level = level
        self.rooms = {str(r.get("id")): r for r in level.get("rooms", [])}
        self.walls = Areas((ring, wid) for wid, ring in solids.items())
        #: Parapets. A wall one of them runs into is in the open above it.
        self.low = {w.get("id") for w in level.get("walls", []) if w.get("height") and
                    float(w["height"]) < 0.75 * max(
                        float(x.get("height") or level.get("height") or 2.7) for x in level["walls"])}
        self.floors = Areas()
        self.missing = Areas()
        for rid, room in self.rooms.items():
            for outer, holes in pieces(room):
                self.floors.add(clean(outer), rid)
                for hole in holes or ():
                    self.missing.add(clean(hole), rid)
        parts = level.get("footprint_parts") or (
            [level["footprint"]] if level.get("footprint") else [])
        self.envelope = Areas((clean(p), "in") for p in parts if p)
        for hole in openings_through(level):
            self.envelope.add(clean(hole), "hole")
        #: Open to the sky, whatever else claims to be there.
        self.courts = Areas((clean(c["polygon"]), "court") for c in spaces(level, COURTYARD))
        #: Where a stair stands on this floor.
        self.treads = Areas((step["polygon"], stair.get("id"))
                            for stair in level.get("stairs") or ()
                            for step in stair["steps"])

    def is_exterior(self, answer: str) -> bool:
        return answer == OUTSIDE or bool(
            answer in self.rooms and self.rooms[answer].get("is_exterior"))

    def type_of(self, answer: str) -> str:
        return str((self.rooms.get(answer) or {}).get("room_type") or "")

    def _room(self, p: XY, floors: Areas) -> Optional[str]:
        for rid in floors.at(p):
            if rid not in self.missing.at(p):
                return str(rid)
        return None

    def look(self, p: XY, wall_id: str) -> str:
        """What a point just off a wall is in; see :meth:`along`."""
        return self._look(p, p, wall_id, self.walls, self.floors)

    def _look(self, p: XY, farther: XY, wall_id: str, walls: Areas, floors: Areas) -> str:
        against = [w for w in walls.at(p) if w != wall_id]
        if against:
            return OUTSIDE if wall_id not in self.low and self.low.issuperset(against) else COVERED
        if self.courts.at(p):
            return OUTSIDE
        found = self._room(p, floors) or self._room(farther, floors)
        if found is not None:
            return found
        where = self.envelope.at(p)
        return UNROOMED if where.count("in") > where.count("hole") else OUTSIDE

    def along(self, place, u0: float, u1: float, v: float, wall_id: str
              ) -> List[Tuple[float, float, str]]:
        """What one side of a wall faces, from ``u0`` to ``u1`` along it.

        ``place`` takes ``(u, v)`` to the plan and ``v`` is the face. Pieces are
        ``(from, to, answer)``: a room's id, or :data:`OUTSIDE`, or
        :data:`UNROOMED` for inside the building but in no room, or
        :data:`COVERED` where another wall stands against this one.
        """
        if u1 - u0 < 1e-6:
            return []
        out = math.copysign(1.0, v)
        a, b = place(u0, v + out * PROBE), place(u1, v + out * PROBE)
        walls = self.walls.near(a, b, 0.01)
        floors = self.floors.near(a, b, PROBE_FAR + 0.01)

        def say(u: float) -> str:
            return self._look(place(u0 + u, v + out * PROBE),
                              place(u0 + u, v + out * PROBE_FAR), wall_id, walls, floors)

        cuts = walls.crossings(a, b) + floors.crossings(a, b) + self.courts.crossings(a, b)
        return [(u0 + s, u0 + e, answer)
                for s, e, answer in runs(u1 - u0, cuts, say)]


class Side(NamedTuple):
    """One face of one wall: where it is, and what it looks at."""

    wall: dict
    v: float
    u0: float
    u1: float
    runs: List[Tuple[float, float, str]]

    def at(self, u: float) -> str:
        for a, b, answer in self.runs:
            if a <= u <= b:
                return answer
        return COVERED

    def clear(self, u0: float, u1: float) -> List[Span]:
        """The parts of ``u0``-``u1`` where the face is free."""
        return [(max(a, u0), min(b, u1)) for a, b, answer in self.runs
                if answer != COVERED and min(b, u1) - max(a, u0) > 1e-3]


# ---------------------------------------------------------------------------
# Boards on walls
# ---------------------------------------------------------------------------

#: Slots of the trim mesh.
SKIRTING, CASING, STONE = 0, 1, 2

SKIRTING_HEIGHT = 0.09
SKIRTING_DEPTH = 0.012
#: The room's floor surface, which everything on the floor stands on.
FLOOR_FINISH = 0.004

CASING_WIDTH = 0.065
CASING_DEPTH = 0.014
#: A window's casing inside.
SURROUND_WIDTH = 0.05

#: The board under a window inside, and how far it stands past the wall.
BOARD = 0.018
BOARD_OUT = 0.03
#: The sill outside: its depth, how far it stands out, and how far past each
#: side of the window it runs.
SILL_DEPTH = 0.05
SILL_OUT = 0.05
SILL_PAST = 0.05

#: A leaf that opens farther than this lies back over a casing on its own side.
PAST_CASING = 150.0


def _on_face(mesh: "fills.Mesh", place, side: Side, u0: float, u1: float,
             out: float, z0: float, z1: float, slot: int, hidden: str = "") -> None:
    """A board on a wall's face, from ``u0`` to ``u1`` and ``out`` off it."""
    if u1 - u0 < 1e-3 or z1 - z0 < 1e-3:
        return
    v0, v1 = (side.v, side.v + out) if side.v > 0 else (side.v - out, side.v)
    ring = [place(side.wall, u, v) for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))]
    mesh.prism(ring, z0, z1, slot, hidden=("v" if side.v > 0 else "V") + hidden)


def skirting(mesh: "fills.Mesh", place, side: Side, setting: Setting,
             gaps: Sequence[Span], cased: Sequence[Span]) -> None:
    """A board along the foot of a wall in every room that would have one.

    ``gaps`` are the doorways on this side. A board stops at one with a clean
    end, or at its casing when it is one of ``cased``.
    """
    # It carries on past the ends of the face: into the next wall at an inside
    # corner, and to meet its neighbour round an outside one. Where the same face
    # simply goes on in another wall, that wall's board begins.
    ends = {}
    for u, way in ((side.u0, -1.0), (side.u1, 1.0)):
        behind, before = (place(side.wall, u + way * PROBE,
                                side.v + math.copysign(PROBE, side.v) * s) for s in (-1, 1))
        if not setting.walls.at(behind) or setting.walls.at(before):
            ends[u] = u + way * SKIRTING_DEPTH
    stairs = setting.treads
    for a, b, answer in side.runs:
        room = setting.rooms.get(answer)
        if room is None or room.get("is_exterior") or \
                room.get("room_type") in WET or room.get("room_type") in BARE:
            continue
        spans = [(a, b)]
        if stairs.items:
            v = side.v + math.copysign(PROBE, side.v)
            p, q = place(side.wall, a, v), place(side.wall, b, v)
            beside = stairs.near(p, q, 0.01)
            if beside.items:
                spans = [(a + s, a + e) for s, e, on in runs(
                    b - a, beside.crossings(p, q),
                    lambda u: bool(beside.at(place(side.wall, a + u, v)))) if not on]
        holes = [(u0 - (CASING_WIDTH if (u0, u1) in cased else 0.0),
                  u1 + (CASING_WIDTH if (u0, u1) in cased else 0.0)) for u0, u1 in gaps]
        for u0, u1 in without(spans, holes):
            if u1 - u0 < 0.02:
                continue
            _on_face(mesh, place, side, ends.get(u0, u0), ends.get(u1, u1), SKIRTING_DEPTH,
                     FLOOR_FINISH, FLOOR_FINISH + SKIRTING_HEIGHT, SKIRTING, "z")


def door_casing(mesh: "fills.Mesh", place, side: Side, hole: "fills.Hole",
                top: float) -> None:
    """Boards up both sides of a doorway and over it, standing on the face."""
    foot = hole.z0 + (FLOOR_FINISH if hole.z0 < 0.01 else 0.0)
    head = min(top, hole.z1 + CASING_WIDTH)
    for u0, u1 in ((hole.u0 - CASING_WIDTH, hole.u0), (hole.u1, hole.u1 + CASING_WIDTH)):
        for a, b in side.clear(u0, u1):
            _on_face(mesh, place, side, a, b, CASING_DEPTH, foot, hole.z1, CASING, "zZ")
    for a, b in side.clear(hole.u0 - CASING_WIDTH, hole.u1 + CASING_WIDTH):
        _on_face(mesh, place, side, a, b, CASING_DEPTH, hole.z1, head, CASING)


def window_inside(mesh: "fills.Mesh", place, side: Side, hole: "fills.Hole",
                  top: float, back: float) -> None:
    """A casing round a window inside, and a board to stand things on.

    ``back`` is how far the wall's face is from the back of the window's frame,
    which is as deep as the board can go into the reveal.
    """
    w = SURROUND_WIDTH
    for u0, u1 in ((hole.u0 - w, hole.u0), (hole.u1, hole.u1 + w)):
        for a, b in side.clear(u0, u1):
            _on_face(mesh, place, side, a, b, CASING_DEPTH, hole.z0, hole.z1, CASING, "zZ")
    for a, b in side.clear(hole.u0 - w, hole.u1 + w):
        _on_face(mesh, place, side, a, b, CASING_DEPTH, hole.z1, min(top, hole.z1 + w), CASING)
    if hole.z0 < 0.2:
        return                      # it comes down to the floor: a glazed door
    for a, b in side.clear(hole.u0 - w, hole.u1 + w):
        _on_face(mesh, place, side, a, b, BOARD_OUT, hole.z0 - BOARD, hole.z0, CASING)
    # The part in the reveal lies on the wall under the window, flush with
    # nothing: the frame's own bottom rail stands higher.
    if back > 0.01:
        v0, v1 = (side.v - back, side.v + BOARD_OUT) if side.v > 0 else \
            (side.v - BOARD_OUT, side.v + back)
        ring = [place(side.wall, u, v) for u, v in
                ((hole.u0, v0), (hole.u1, v0), (hole.u1, v1), (hole.u0, v1))]
        mesh.prism(ring, hole.z0, hole.z0 + 0.006, CASING, hidden="uUz")


def window_outside(mesh: "fills.Mesh", place, side: Side, hole: "fills.Hole") -> None:
    """A stone sill under a window outside. The sashes swing clear above it."""
    if hole.z0 < 0.2:
        return
    for a, b in side.clear(hole.u0 - SILL_PAST, hole.u1 + SILL_PAST):
        _on_face(mesh, place, side, a, b, SILL_OUT, hole.z0 - SILL_DEPTH, hole.z0, STONE)


# ---------------------------------------------------------------------------
# Floors
# ---------------------------------------------------------------------------

#: How far the edge of a floor slab stands out past the wall below it. Flush,
#: the two are one plane twice over and flicker against each other all round
#: the building; the line it makes is what a floor of a framed building shows.
BAND_OUT = 0.015


def slab_edge(mesh: "fills.Mesh", ring: Sequence[Sequence[float]], z0: float, z1: float,
              hole: bool = False, slot: int = 0) -> None:
    """The exposed edge of a floor slab, as a shallow band all round it."""
    inner = clean(ring)
    if not inner:
        return
    if hole:
        inner = inner[::-1]
    outer = grown(inner, BAND_OUT)
    for k in range(len(inner)):
        band_piece(mesh, inner[k - 1], inner[k], outer[k], outer[k - 1], z0, z1, slot)


def band_piece(mesh: "fills.Mesh", a: XY, b: XY, b2: XY, a2: XY, z0: float, z1: float,
               slot: int = 0) -> None:
    """One edge of a band: ``a``-``b`` against the building, ``a2``-``b2`` out."""
    mesh.prism([a, a2, b2, b], z0, z1, slot, hidden="uvV")


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------

#: Slots of a railing mesh.
METAL = 0

GUARD_HEIGHT = 1.0
#: The handrail of a flight, above the line of its nosings.
FLIGHT_RAIL = 0.9
RAIL = 0.045
RAIL_DEPTH = 0.035
POST = 0.04
BAR = 0.016
#: Bars closer than this, middle to middle: a child's head does not pass.
BAR_SPACING = 0.125
POST_SPACING = 1.5
#: How far in from the edge it guards a railing stands.
GUARD_INSET = 0.035
#: No drop worth guarding, in metres.
STEP_DOWN = 0.6


def guard(mesh: "fills.Mesh", a: XY, b: XY, z: float, height: float = GUARD_HEIGHT) -> None:
    """A railing from ``a`` to ``b``: posts, two rails and upright bars."""
    length = math.dist(a, b)
    if length < 0.1:
        return
    dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length

    def box(u0: float, u1: float, half: float, z0: float, z1: float, hidden: str) -> None:
        mesh.prism([(a[0] + dx * u - dy * v, a[1] + dy * u + dx * v)
                    for u, v in ((u0, -half), (u1, -half), (u1, half), (u0, half))],
                   z0, z1, METAL, hidden=hidden)

    posts = max(1, int(math.ceil(length / POST_SPACING - 1e-6)))
    at = [length * k / posts for k in range(posts + 1)]
    at[0], at[-1] = POST / 2, length - POST / 2
    for u in at:
        box(u - POST / 2, u + POST / 2, POST / 2, z, z + height - RAIL_DEPTH, "zZ")
    box(0.0, length, RAIL / 2, z + height - RAIL_DEPTH, z + height, "")
    box(0.0, length, 0.012, z + 0.08, z + 0.105, "uU")
    for u0, u1 in zip(at, at[1:]):
        bars = int((u1 - u0) / BAR_SPACING)
        for k in range(1, bars + 1):
            u = u0 + (u1 - u0) * k / (bars + 1)
            box(u - BAR / 2, u + BAR / 2, BAR / 2, z + 0.105, z + height - RAIL_DEPTH, "zZ")


def _edges(ring: Sequence[XY]) -> Iterable[Tuple[XY, XY, XY]]:
    """Each side of a counter-clockwise ring with the way out of it."""
    for k in range(len(ring)):
        a, b = ring[k - 1], ring[k]
        n = math.dist(a, b)
        if n > 1e-6:
            yield a, b, ((b[1] - a[1]) / n, -(b[0] - a[0]) / n)


def _guard_edge(mesh: "fills.Mesh", setting: Setting, a: XY, b: XY, out: XY, z: float,
                open_at) -> float:
    """Guards along the parts of an edge that ``open_at`` says are open.

    Returns the length guarded. ``out`` is the way somebody would fall.
    """
    length = math.dist(a, b)
    dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    walls = setting.walls.near(a, b, 0.2)
    floors = setting.floors.near(a, b, 0.2)
    cuts: List[float] = []
    for off in (-0.10, -0.03, 0.03, 0.10):
        p = (a[0] + out[0] * off, a[1] + out[1] * off)
        q = (b[0] + out[0] * off, b[1] + out[1] * off)
        cuts += walls.crossings(p, q)
        cuts += floors.crossings(p, q)
    cuts += [length * k / 8.0 for k in range(1, 8)] if length > 1.0 else []

    def say(u: float) -> bool:
        p = (a[0] + dx * u, a[1] + dy * u)
        for off in (-0.10, -0.03, 0.03, 0.10):
            if walls.at((p[0] + out[0] * off, p[1] + out[1] * off)):
                return False
        return bool(open_at(p, floors))

    made = 0.0
    for u0, u1, is_open in runs(length, cuts, say, least=0.03):
        if not is_open or u1 - u0 < 0.15:
            continue
        p, q = ((a[0] + dx * u - out[0] * GUARD_INSET, a[1] + dy * u - out[1] * GUARD_INSET)
                for u in (u0, u1))
        guard(mesh, p, q, z)
        made += u1 - u0
    return made


def balcony_guards(mesh: "fills.Mesh", setting: Setting, z: float = FLOOR_FINISH) -> float:
    """Railings on the open sides of outdoor rooms; the metres of them made.

    An open side is one with neither a wall nor another room beyond it. The
    caller asks only for storeys above the ground: a porch at the ground is
    walked on to.
    """
    made = 0.0
    for rid, room in setting.rooms.items():
        ring = clean(room.get("polygon") or ())
        if not room.get("is_exterior") or not ring:
            continue
        for a, b, out in _edges(ring):
            made += _guard_edge(mesh, setting, a, b, out, z, lambda p, floors: not any(
                floors.at((p[0] + out[0] * off, p[1] + out[1] * off))
                for off in (0.05, 0.12)))
    return made


class Well(NamedTuple):
    """A hole in a floor, and how a stair comes up through it, if one does."""

    ring: List[XY]
    last: List[XY] = []     # the tread one steps off on to this floor
    climb: XY = (0.0, 0.0)  # the way one is going when stepping off


def well_guards(mesh: "fills.Mesh", setting: Setting, wells: Sequence[Well],
                z: float = FLOOR_FINISH) -> float:
    """Railings round holes in a floor, open where a stair arrives or goes on up.

    A courtyard seen from an upper storey is one of these: a gallery round it
    has no wall on that side.
    """
    made = 0.0
    onward = [(s["steps"][0]["polygon"], heading(s["steps"], 0))
              for s in setting.level.get("stairs") or () if s.get("steps")]
    for well in wells:
        ring = clean(well.ring)
        for a, b, out in _edges(ring):
            # The fall is into the well, so the railing stands outside it.
            back = (-out[0], -out[1])

            def open_at(p: XY, floors: Areas) -> bool:
                beyond = (p[0] + out[0] * 0.05, p[1] + out[1] * 0.05)
                if not floors.at(beyond):
                    return False
                if well.last and well.climb[0] * out[0] + well.climb[1] * out[1] > 0.5 and \
                        distance(p, well.last) < 0.35:
                    return False
                return not any(d[0] * out[0] + d[1] * out[1] < -0.5 and
                               distance(p, tread) < 0.35 for tread, d in onward)
            made += _guard_edge(mesh, setting, a, b, back, z, open_at)
    return made


# ---------------------------------------------------------------------------
# Stairs
# ---------------------------------------------------------------------------

#: Slots of a stair mesh.
TREAD, STRING = 0, 1
#: The least thickness of a flight, measured straight down from the back of a
#: tread to the underside, in metres.
WAIST = 0.15
LANDING = 0.15


def _middle(ring: Sequence[Sequence[float]]) -> XY:
    return (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))


def heading(steps: Sequence[dict], k: int) -> XY:
    """Which way a stair climbs at step ``k``, along the flight it is in."""
    def way(i: int, j: int) -> Optional[XY]:
        if not (0 <= i < len(steps) and 0 <= j < len(steps)) or \
                bool(steps[i].get("landing")) or bool(steps[j].get("landing")):
            return None
        a, b = _middle(steps[i]["polygon"]), _middle(steps[j]["polygon"])
        n = math.dist(a, b)
        return ((b[0] - a[0]) / n, (b[1] - a[1]) / n) if n > 1e-6 else None
    found = way(k, k + 1) or way(k - 1, k)
    if found is not None:
        return found
    i, j = (k, k + 1) if k + 1 < len(steps) else (k - 1, k)
    if i < 0:
        return (1.0, 0.0)
    a, b = _middle(steps[i]["polygon"]), _middle(steps[j]["polygon"])
    n = math.dist(a, b) or 1.0
    return ((b[0] - a[0]) / n, (b[1] - a[1]) / n)


def stair(mesh: "fills.Mesh", record: dict, floor: float = 0.0) -> None:
    """A stair as treads over a sloping underside, solid to the floor at its foot.

    Every tread's top is exactly the polygon and the height the model gives it.
    """
    riser = float(record["riser"])
    steps = record["steps"]
    for k, step in enumerate(steps):
        ring = [(float(x), float(y)) for x, y in step["polygon"]]
        if ring_area(ring) < 0:
            ring = ring[::-1]
        top = float(step["top"])
        if step.get("landing"):
            under = [max(floor, top - max(LANDING, riser))] * len(ring)
        else:
            d = heading(steps, k)
            along = [p[0] * d[0] + p[1] * d[1] for p in ring]
            lo, span = min(along), max(max(along) - min(along), 1e-6)
            under = [max(floor, top - riser - WAIST + riser * (s - lo) / span)
                     for s in along]
        mesh.loft([(x, y, z) for (x, y), z in zip(ring, under)],
                  [(x, y, top) for x, y in ring], STRING, top_slot=TREAD)


def stair_guards(mesh: "fills.Mesh", record: dict, setting: Setting) -> float:
    """Handrails on the open sides of a stair's flights and landings.

    A side against a wall gets none, and neither does the side of a tread with
    more stair beyond it. Returns the metres made.
    """
    steps = record["steps"]
    riser = float(record["riser"])
    treads = Areas((s["polygon"], k) for k, s in enumerate(steps))
    made = 0.0
    for k, step in enumerate(steps):
        ring = clean(step["polygon"])
        if not ring:
            continue
        top = float(step["top"])
        d = heading(steps, k)

        def free(p: XY, out: XY) -> bool:
            return not any(
                setting.walls.at(q) or [t for t in treads.at(q) if t != k] for q in (
                    (p[0] + out[0] * off, p[1] + out[1] * off) for off in (0.03, 0.08)))

        for a, b, out in _edges(ring):
            length = math.dist(a, b)
            slope = ((b[0] - a[0]) * d[0] + (b[1] - a[1]) * d[1]) / length
            middle = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            if step.get("landing"):
                if top < STEP_DOWN:
                    continue
                along = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
                near = treads.near(a, b, 0.1)
                spans = runs(length, setting.walls.near(a, b, 0.1).crossings(
                    *((p[0] + out[0] * 0.05, p[1] + out[1] * 0.05) for p in (a, b)))
                    + near.crossings(*((p[0] + out[0] * 0.05, p[1] + out[1] * 0.05)
                                       for p in (a, b))),
                    lambda u: free((a[0] + along[0] * u, a[1] + along[1] * u), out), 0.03)
                for u0, u1, is_open in spans:
                    if is_open and u1 - u0 > 0.15:
                        p, q = ((a[0] + along[0] * u - out[0] * GUARD_INSET,
                                 a[1] + along[1] * u - out[1] * GUARD_INSET) for u in (u0, u1))
                        guard(mesh, p, q, top)
                        made += u1 - u0
                continue
            if abs(slope) < 0.9 or not free(middle, out):
                continue
            low, high = (a, b) if slope > 0 else (b, a)
            low, high = ((p[0] - out[0] * GUARD_INSET, p[1] - out[1] * GUARD_INSET)
                         for p in (low, high))
            _rail(mesh, low, high, out, top, riser)
            made += length
    return made


def _rail(mesh: "fills.Mesh", a: XY, b: XY, out: XY, top: float, riser: float) -> None:
    """One tread's length of sloping handrail, and the bars holding it up."""
    h = RAIL / 2
    z0, z1 = top + FLIGHT_RAIL, top + riser + FLIGHT_RAIL
    ring = [(a[0] - out[0] * h, a[1] - out[1] * h, z0), (b[0] - out[0] * h, b[1] - out[1] * h, z1),
            (b[0] + out[0] * h, b[1] + out[1] * h, z1), (a[0] + out[0] * h, a[1] + out[1] * h, z0)]
    if ring_area([p[:2] for p in ring]) < 0:
        ring = ring[::-1]
    mesh.loft([(x, y, z - RAIL_DEPTH) for x, y, z in ring], ring, METAL)
    length = math.dist(a, b)
    dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    bars = max(1, int(round(length / BAR_SPACING)))
    for k in range(bars):
        t = (k + 0.5) / bars
        x, y = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
        half = BAR / 2
        mesh.prism([(x + dx * u - dy * v, y + dy * u + dx * v) for u, v in
                    ((-half, -half), (half, -half), (half, half), (-half, half))],
                   top, top + riser * t + FLIGHT_RAIL - RAIL_DEPTH / 2, METAL, hidden="zZ")


# ---------------------------------------------------------------------------
# Roofs
# ---------------------------------------------------------------------------

#: The slab over the top storey, and the finish on a lower one left open.
ROOF_SLAB = 0.15
ROOF_FINISH = 0.04
#: How far over the walls it closes, beyond the rooms it covers.
PARAPET_WIDTH = 0.15
#: The upstand round a flat roof. The plan says nothing about it; this is the
#: height that keeps the rain in its gutters and no guard to lean on.
UPSTAND = 0.45
COPING = 0.05
COPING_OUT = 0.025


def parapet(mesh: "fills.Mesh", loop: Sequence[XY], z0: float, height: float, wanted,
            wall_slot: int, coping_slot: int, width: float = PARAPET_WIDTH) -> float:
    """A low wall round the edge of a roof, with a coping; the metres made.

    ``loop`` has the roof on its left, and the wall stands just inside it.
    ``wanted(middle, outwards)`` says whether a side gets one: the side a taller part
    of the building stands on does not.
    """
    n = len(loop)
    ring = list(loop)
    back = grown(ring, -width)
    over, under = grown(ring, COPING_OUT), grown(ring, -width - COPING_OUT)
    made = 0.0
    for k in range(n):
        a, b = ring[k - 1], ring[k]
        length = math.dist(a, b)
        if length < 0.02:
            continue
        out = ((b[1] - a[1]) / length, -(b[0] - a[0]) / length)
        if not wanted(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), out):
            continue
        # Shorter inside than its own thickness it would come out inside out.
        turned = (back[k][0] - back[k - 1][0]) * (b[0] - a[0]) + \
            (back[k][1] - back[k - 1][1]) * (b[1] - a[1])
        if turned <= 0:
            continue
        mesh.prism([back[k - 1], a, b, back[k]], z0, z0 + height, wall_slot, hidden="zZ")
        mesh.prism([under[k - 1], over[k - 1], over[k], under[k]],
                   z0 + height, z0 + height + COPING, coping_slot)
        made += length
    return made
