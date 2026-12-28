"""
ArchX3D — Doors and windows that move
=====================================
Works out, for every opening of a storey, what stands in the hole: a fixed frame,
fixed glass, and leaves that turn, slide or lift. Pure arithmetic: no bpy, so
the dimensions are tested outside Blender.

What is measured and what is chosen
-----------------------------------
The hole belongs to the wall and is never altered here. The model says where it
is, how wide, how tall and how high off the floor, and :func:`hole_of` is the one
reading of that, used both to cut the wall and to fill the cut.

``leaves`` on an opening say how it moves, where the drawing shows it. Where the
drawing says nothing something ordinary is assumed and marked ``assumed``, so a
viewer can tell a hinge that was drawn from one that was guessed. Whether there
is a leaf at all is not guessed: see ``blender_build.opening_fill``.

Clearances
----------
Everything is made to fit inside the hole. Across the width of a hinged door:
the lining (35 mm), a 3 mm gap, the leaf, a 3 mm gap, the lining; 3 mm at the
head and 10 mm under the leaf. The free edge's gap grows a little on a very
narrow leaf, whose far corner swings wider.

Where the hinge is
------------------
On the face of the wall the leaf opens towards, at the corner of the leaf. A leaf
hinged there turns clear of its own frame from shut to flat against the wall,
however thick the wall is: no point of it ever crosses back over the hinge line
until it has turned past 180 degrees. Hinged in the middle of the wall it would
cut through the reveal long before 90.

The leaf's own frame
--------------------
Every moving part has its origin on its hinge axis, at the bottom. Local +X runs
from the hinge along the shut leaf to its free edge, +Z is up. The body lies on
the side it does not open towards. An opening angle is right-handed about up, so
a leaf that opens towards its own +Y has a positive one.

An overhead door is the exception to standing still at its axis: it turns about
its bottom edge while that edge rises, so that its top edge stays at head height.
"""

from __future__ import annotations

import math
from typing import Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

XY = Tuple[float, float]

DRAWN = "drawn"
ASSUMED = "assumed"

SWING = "swing"
SLIDE = "slide"
OVERHEAD = "overhead"
FIXED = "fixed"
OPERATIONS = (SWING, SLIDE, OVERHEAD, FIXED)

#: Lining around a door, each side and over the head, in metres.
DOOR_FRAME = 0.035
#: Outer frame and mullions of a window, in metres.
WINDOW_FRAME = 0.045
#: Depth of a window's frame through the wall, in metres.
WINDOW_DEPTH = 0.07
#: Gap between a moving leaf and its frame, in metres.
GAP = 0.003
#: Gap where two leaves meet, in metres.
MEETING_GAP = 0.004
#: Gap under a door. Clears the room's floor surface, which is 4 mm thick.
UNDERCUT = 0.010
#: Thickness of a door leaf and of a window sash, in metres.
LEAF = 0.040
#: Width of the bars around a sash's glass, in metres.
SASH_BAR = 0.045
GLASS = 0.006
#: The strip a leaf shuts against: how far it stands out of the frame, how deep
#: it is, and its distance behind the leaf.
STOP = 0.012
STOP_GAP = 0.002
#: How far a handle stands off its leaf. Just under the lining and the gap, so
#: a door open at 90 degrees clears a wall that starts at the edge of the hole.
HANDLE = 0.036
#: How far a sliding panel hangs off the wall's face.
HANG = 0.008

#: A door wider than this is a pair of leaves, when the drawing does not say.
SINGLE_DOOR_MAX = 1.25
#: No assumed door leaf is wider than this; what is left over is fixed glass.
DOOR_LEAF_MAX = 1.2
#: Likewise for the panes of a window.
SASH_MAX = 0.90
#: Panes smaller than this do not open.
SASH_MIN = 0.25
#: Drawn leaves that add up to less of the opening than this leave a fixed part.
LEAF_SHARE = 0.72
#: Rooms people pass through. A door between one of these and another room
#: opens into the other.
PASSAGES = frozenset({"circulation", "stair"})


class Hole(NamedTuple):
    """An opening in its wall: along the wall, then up from the storey's floor."""

    u0: float
    u1: float
    z0: float
    z1: float


class Bar(NamedTuple):
    """A fixed piece in an opening, in the wall's own frame.

    ``hidden`` names the faces that lie against the wall or another piece and are
    not worth making: ``u``/``U``, ``v``/``V`` and ``z``/``Z`` for the low and
    the high end of each axis. A frame is mostly such faces.
    """

    u0: float
    u1: float
    v0: float
    v1: float
    z0: float
    z1: float
    hidden: str = ""


class Leaf(NamedTuple):
    """One moving part, placed and dimensioned but not yet made.

    ``u``/``v`` place the hinge axis along and across the wall; ``toward`` is +1
    when the leaf runs from there in the wall's direction and -1 when it runs
    against it. ``side`` is the local Y the leaf opens to, so its body is at
    ``-side``. ``amount`` is degrees for a swing and metres otherwise. An overhead
    leaf's body is at ``-side`` too, but that is the way its top edge goes.
    """

    part: str
    motion: str
    source: str
    u: float
    v: float
    z: float
    toward: int
    side: int
    width: float
    height: float
    thickness: float
    amount: float
    style: str


class Fill(NamedTuple):
    leaves: List[Leaf]
    frame: List[Bar]
    glass: List[Bar]


# ---------------------------------------------------------------------------
# The hole
# ---------------------------------------------------------------------------

def hole_of(opening: dict, wall_height: float) -> Hole:
    """The hole an opening makes in its wall, exactly as the model gives it."""
    half = float(opening.get("width", 0.0)) / 2.0
    off = float(opening.get("offset", 0.0))
    sill = max(0.0, float(opening.get("sill_height") or 0.0))
    head = sill + float(opening.get("height", 2.0))
    return Hole(off - half, off + half, sill, min(head, wall_height))


# ---------------------------------------------------------------------------
# What is on either side
# ---------------------------------------------------------------------------

def inside(p: XY, ring: Sequence[Sequence[float]]) -> bool:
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


class Surroundings:
    """The rooms and walls of a storey, for choosing how a door opens.

    ``solids`` are the walls' plan outlines by wall id, and ``gaps`` the plan
    outlines of what another wall's openings cut through them. ``lifts`` are the
    outlines of lift shafts, whose doors are a kind of their own.
    """

    def __init__(self, rooms: Sequence[dict], solids: Dict[str, Sequence[XY]],
                 gaps: Optional[Dict[str, Sequence[Sequence[XY]]]] = None,
                 lifts: Sequence[Sequence[Sequence[float]]] = ()):
        self.gaps = gaps or {}
        self.lifts = lifts
        self.rooms = [(self._box(r["polygon"]), r) for r in rooms
                      if len(r.get("polygon") or ()) >= 3]
        #: How many doors each room has, by room id.
        self.doors: Dict[str, int] = {}
        self.solids = [(self._box(ring), wid, ring) for wid, ring in solids.items()
                       if len(ring) >= 3]

    def count_doors(self, doors: Iterable[Tuple[dict, Hole]]) -> None:
        """Learn which rooms are passages from the doors that open off them."""
        for wall, hole in doors:
            for room in _Site(wall, self).rooms((hole.u0 + hole.u1) / 2.0):
                if room is not None:
                    self.doors[room.get("id")] = self.doors.get(room.get("id"), 0) + 1

    @staticmethod
    def _box(ring) -> Tuple[float, float, float, float]:
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        return min(xs), min(ys), max(xs), max(ys)

    def room_at(self, p: XY) -> Optional[dict]:
        """The indoor room at a point, or ``None`` for outdoors and porches."""
        for (x0, y0, x1, y1), r in self.rooms:
            if x0 <= p[0] <= x1 and y0 <= p[1] <= y1 and not r.get("is_exterior") \
                    and inside(p, r["polygon"]) and \
                    not any(inside(p, hole) for hole in r.get("holes") or ()):
                return r
        return None

    def wall_at(self, p: XY, ignore: str) -> bool:
        return any(x0 <= p[0] <= x1 and y0 <= p[1] <= y1 and wid != ignore
                   and inside(p, ring)
                   and not any(inside(p, gap) for gap in self.gaps.get(wid, ()))
                   for (x0, y0, x1, y1), wid, ring in self.solids)


class _Site:
    """An opening's wall, as a frame to measure in."""

    def __init__(self, wall: dict, around: Surroundings):
        sx, sy = float(wall["start"][0]), float(wall["start"][1])
        ex, ey = float(wall["end"][0]), float(wall["end"][1])
        self.length = math.hypot(ex - sx, ey - sy)
        self.origin = (sx, sy)
        self.d = ((ex - sx) / self.length, (ey - sy) / self.length)
        self.half = float(wall.get("thickness", 0.15)) / 2.0
        self.wall_id = wall.get("id", "")
        self.around = around

    def at(self, u: float, v: float) -> XY:
        return (self.origin[0] + self.d[0] * u - self.d[1] * v,
                self.origin[1] + self.d[1] * u + self.d[0] * v)

    def rooms(self, u: float) -> Tuple[Optional[dict], Optional[dict]]:
        """The indoor rooms on the left (+1) and on the right (-1) at ``u``."""
        found = []
        for side in (1, -1):
            room = None
            for reach in (0.15, 0.40):
                room = room or self.around.room_at(
                    self.at(u, side * (self.half + reach)))
            found.append(room)
        return found[0], found[1]

    def clear_angle(self, u: float, toward: int, side: int, width: float,
                    angle: float) -> float:
        """How far a leaf can turn before it meets another wall, in degrees."""
        step = 7.5
        turned = 0.0
        while turned < angle - 1e-6:
            a = math.radians(min(angle, turned + step))
            for r in (0.4 * width, 0.7 * width, width):
                p = self.at(u + toward * r * math.cos(a),
                            side * (self.half + 0.01 + r * math.sin(a)))
                if self.around.wall_at(p, self.wall_id):
                    return turned
            turned = min(angle, turned + step)
        return angle

    def clear_run(self, u: float, direction: int, side: int, run: float) -> float:
        """How much of ``run`` along the wall's face, from ``u``, is free."""
        steps = max(1, int(math.ceil(run / 0.05)))
        for k in range(1, steps + 1):
            along = u + direction * run * k / steps
            if not (-self.half <= along <= self.length + self.half) or any(
                    self.around.wall_at(self.at(along, side * (self.half + out)),
                                        self.wall_id) for out in (0.02, 0.05)):
                return run * (k - 1) / steps
        return run


# ---------------------------------------------------------------------------
# How it opens
# ---------------------------------------------------------------------------

def _side_for_door(site: _Site, hole: Hole) -> int:
    """The side an undrawn door opens to: into the room it serves.

    That is indoors rather than out, and a room rather than a passage. Where
    the drawing names neither, the space more doors open off is the passage;
    failing that, the smaller of the two is the one being entered.
    """
    left, right = site.rooms((hole.u0 + hole.u1) / 2.0)
    if left is None or right is None:
        return -1 if right is not None else 1

    def passage(room: dict) -> Tuple[bool, int, float]:
        return (room.get("room_type") in PASSAGES,
                site.around.doors.get(room.get("id"), 0), float(room.get("area", 0.0)))

    return 1 if passage(left) <= passage(right) else -1


def _side_for_window(site: _Site, hole: Hole) -> int:
    """The side an undrawn window opens to: outwards."""
    left, right = site.rooms((hole.u0 + hole.u1) / 2.0)
    return 1 if left is None and right is not None else -1


def window_side(opening: dict, wall: dict, hole: Hole, around: Surroundings) -> int:
    """The side of its wall a window's frame is flush with: the weather side."""
    drawn = next((l["side"] for l in _read_leaves(opening) if l["side"]), None)
    return drawn or _side_for_window(_Site(wall, around), hole)


def _assume_swing(site: _Site, hole: Hole, side: Optional[int],
                  hinge: Optional[str], width: float) -> dict:
    """A side and a hinge for one leaf: the first way round that is clear.

    Preferred is into the room, hinged at the end nearer a corner so that the
    open door lies along the wall there. A way that would run into a wall is
    passed over for one that does not.
    """
    want = _side_for_door(site, hole)
    near = "start" if hole.u0 <= site.length - hole.u1 else "end"
    far = "end" if near == "start" else "start"
    best = None
    for s in ([side] if side else [want, -want]):
        for h in ([hinge] if hinge else [near, far]):
            u, toward = (hole.u0, 1) if h == "start" else (hole.u1, -1)
            clear = site.clear_angle(u + toward * (DOOR_FRAME + GAP), toward, s,
                                     width, 90.0)
            if best is None or clear > best[0] + 1e-6:
                best = (clear, s, h)
    clear, s, h = best
    # Nowhere to go at all is a crowded drawing, not a door that opens 10 degrees.
    return {"hinge": h, "side": s, "angle": clear if clear >= 45.0 else 90.0}


def _assume_pair(site: _Site, hole: Hole) -> List[dict]:
    """Two leaves, one hinged at each end, both opening to the clearer side."""
    each = min(DOOR_LEAF_MAX, (hole.u1 - hole.u0) / 2.0)
    want = _side_for_door(site, hole)
    best = None
    for s in (want, -want):
        clear = [site.clear_angle(u + toward * (DOOR_FRAME + GAP), toward, s,
                                  each - DOOR_FRAME, 90.0)
                 for u, toward in ((hole.u0, 1), (hole.u1, -1))]
        if best is None or min(clear) > min(best[1]) + 1e-6:
            best = (s, clear)
    side, clear = best
    return [dict(_blank(), side=side, hinge=h, width=each,
                 angle=c if c >= 45.0 else 90.0)
            for h, c in zip(("start", "end"), clear)]


def _read_leaves(opening: dict) -> List[dict]:
    """The model's leaves, with anything unusable left out as ``None``."""
    out = []
    for raw in opening.get("leaves") or []:
        if not isinstance(raw, dict):
            continue
        side = {"left": 1, "right": -1}.get(raw.get("side"))
        hinge = raw.get("hinge") if raw.get("hinge") in ("start", "end") else None

        def number(key: str) -> Optional[float]:
            try:
                value = abs(float(raw.get(key)))
            except (TypeError, ValueError):
                return None
            return value if math.isfinite(value) and value > 0 else None

        angle = number("angle")
        out.append({"side": side, "hinge": hinge, "width": number("width"),
                    "angle": min(angle, 180.0) if angle else None,
                    "source": DRAWN if raw.get("source") == DRAWN and side and hinge
                    else ASSUMED})
    return out


def _cells(leaves: List[dict], u0: float, u1: float, share_of: float,
           post: float) -> List[Tuple[Optional[dict], float, float]]:
    """Leaves laid out along the clear width: ``(leaf or None, from, to)``.

    Leaves that together nearly fill the opening share it in proportion. When
    they are drawn clearly narrower they keep their width, and what is left
    between the ones hinged at each end is a fixed part behind a post.
    """
    clear = u1 - u0
    ordered = ([l for l in leaves if l["hinge"] != "end"] +
               [l for l in leaves if l["hinge"] == "end"])
    widths = [l["width"] or share_of / len(ordered) for l in ordered]
    total = sum(widths)
    rest = clear - total - post
    keep = LEAF_SHARE if any(l["source"] == DRAWN for l in leaves) else 0.98
    if total >= keep * share_of or rest < SASH_MIN:
        scale = clear / total
        cells, at = [], u0
        for l, w in zip(ordered, widths):
            cells.append((l, at, at + w * scale))
            at += w * scale
        return cells
    starts = [(l, w) for l, w in zip(ordered, widths) if l["hinge"] != "end"]
    finish = [(l, w) for l, w in zip(ordered, widths) if l["hinge"] == "end"]
    cells, lo, hi = [], u0, u1
    for l, w in starts:
        cells.append((l, lo, lo + w))
        lo += w
    tail = []
    for l, w in reversed(finish):
        tail.insert(0, (l, hi - w, hi))
        hi -= w
    return cells + [(None, lo, hi)] + tail


def _swept_gap(width: float, thickness: float) -> float:
    """The free edge's gap: the far corner of a leaf swings wider than the leaf."""
    return max(GAP, thickness * thickness / (2.0 * max(width, 0.05)) + 0.0015)


def _lining(hole: Hole, bar: float, v0: float, v1: float,
            bottom: bool) -> List[Bar]:
    """A frame just inside a hole, from ``v0`` to ``v1`` through the wall."""
    u0, u1, z0, z1 = hole
    boxes = [Bar(u0, u0 + bar, v0, v1, z0, z1, "uzZ"),
             Bar(u1 - bar, u1, v0, v1, z0, z1, "UzZ"),
             Bar(u0 + bar, u1 - bar, v0, v1, z1 - bar, z1, "uUZ")]
    if bottom:
        boxes.append(Bar(u0 + bar, u1 - bar, v0, v1, z0, z0 + bar, "uUz"))
    return boxes


def _behind(face: float, side: int, near: float, far: float) -> Tuple[float, float]:
    """The span from ``near`` to ``far`` behind a face looking to ``side``."""
    a, b = face - side * near, face - side * far
    return (a, b) if a < b else (b, a)


def _stops(u0: float, u1: float, z0: float, z1: float, v: Tuple[float, float],
           jambs: Tuple[bool, bool], bottom: bool) -> List[Bar]:
    """The strips a leaf shuts against, around one cell."""
    if v[1] - v[0] < 0.004:
        return []
    boxes = [Bar(u0, u1, v[0], v[1], z1 - STOP, z1, "uUZ")]
    low = z0 + STOP if bottom else z0
    if bottom:
        boxes.append(Bar(u0, u1, v[0], v[1], z0, z0 + STOP, "uUz"))
    if jambs[0]:
        boxes.append(Bar(u0, u0 + STOP, v[0], v[1], low, z1 - STOP, "uzZ"))
    if jambs[1]:
        boxes.append(Bar(u1 - STOP, u1, v[0], v[1], low, z1 - STOP, "UzZ"))
    return boxes


def _hinged(part: str, style: str, leaf: dict, site: _Site, side: int, u0: float,
            u1: float, z0: float, z1: float, gaps: Tuple[float, float],
            under: float, thickness: float) -> Leaf:
    """A leaf that turns, filling ``u0``-``u1`` less its gaps."""
    toward = 1 if leaf["hinge"] != "end" else -1
    lo, hi = u0 + gaps[0], u1 - gaps[1]
    return Leaf(part, SWING, leaf["source"], lo if toward > 0 else hi,
                side * site.half, z0 + under, toward, side * toward,
                hi - lo, z1 - GAP - (z0 + under), thickness,
                leaf["angle"] or 90.0, style)


def _swing_door(hole: Hole, site: _Site, leaves: List[dict]) -> Fill:
    bar = min(DOOR_FRAME, 0.08 * (hole.u1 - hole.u0))
    u0, u1, top = hole.u0 + bar, hole.u1 - bar, hole.z1 - bar
    frame = _lining(hole, bar, -site.half, site.half, False)
    t = min(LEAF, 1.6 * site.half)
    glass: List[Bar] = []
    out: List[Leaf] = []
    width = hole.u1 - hole.u0
    for l in leaves:
        if l["side"] is None or l["hinge"] is None:
            chosen = _assume_swing(site, hole, l["side"], l["hinge"],
                                   (l["width"] or width) - 2 * bar)
            l["side"] = l["side"] or chosen["side"]
            l["hinge"] = l["hinge"] or chosen["hinge"]
            l["angle"] = l["angle"] or chosen["angle"]
    cells = _cells(leaves, u0, u1, width, WINDOW_FRAME)
    # The leaves of one door hang on one face; a pair drawn opposite ways, as
    # in a double-acting door, each on its own.
    for k, (l, a, b) in enumerate(cells):
        if l is None:
            side = next((c[0]["side"] for c in cells if c[0]), 1)
            v = _behind(side * site.half, side, 0.0, min(WINDOW_DEPTH, 2 * site.half))
            if k > 0:
                frame.append(Bar(a, a + WINDOW_FRAME, v[0], v[1], hole.z0, top, "zZ"))
                a += WINDOW_FRAME
            if k < len(cells) - 1:
                frame.append(Bar(b - WINDOW_FRAME, b, v[0], v[1], hole.z0, top, "zZ"))
                b -= WINDOW_FRAME
            mid = (v[0] + v[1]) / 2.0
            glass.append(Bar(a, b, mid - GLASS / 2, mid + GLASS / 2, hole.z0, top, "uUzZ"))
            continue
        side = l["side"]
        # Which of its two edges has a fixed thing beside it, and which another
        # leaf: that decides the gap.
        fixed = (k == 0 or cells[k - 1][0] is None,
                 k == len(cells) - 1 or cells[k + 1][0] is None)
        free = _swept_gap(b - a, t)
        hinge_at_start = l["hinge"] != "end"
        gaps = [GAP if fixed[0] else MEETING_GAP / 2,
                GAP if fixed[1] else MEETING_GAP / 2]
        edge = 1 if hinge_at_start else 0
        gaps[edge] = max(gaps[edge], free if fixed[edge] else free / 2)
        out.append(_hinged("door_leaf", "door", l, site, side, a, b, hole.z0, top,
                           (gaps[0], gaps[1]), UNDERCUT, t))
        v = _behind(side * site.half, side, t + STOP_GAP,
                    min(t + STOP_GAP + 0.03, 2 * site.half))
        frame += _stops(a, b, hole.z0, top, v, fixed, False)
    return Fill(out, frame, glass)


def _slider(hole: Hole, site: _Site, leaves: List[dict], part: str,
            window: bool) -> Fill:
    """Panels that slide: along the wall's face, or past a fixed half."""
    bar = WINDOW_FRAME if window else DOOR_FRAME
    bar = min(bar, 0.08 * (hole.u1 - hole.u0))
    width = hole.u1 - hole.u0
    around = _side_for_window(site, hole) if window else _side_for_door(site, hole)
    for l in leaves:
        l["side"] = l["side"] or around
        if l["hinge"] is None:
            l["hinge"] = "start" if hole.u0 >= site.length - hole.u1 else "end"
    if len(leaves) > 1 and len({l["hinge"] for l in leaves}) == 1:
        # Panels that all park at one end: they part instead.
        half = len(leaves) // 2
        for k, l in enumerate(leaves):
            l["hinge"] = "start" if k < half else "end"
    drawn = sum(l["width"] or width / len(leaves) for l in leaves)
    cells = _cells([dict(l, width=None) for l in leaves], hole.u0 + bar,
                   hole.u1 - bar, width, 0.0)
    out: List[Leaf] = []
    glass: List[Bar] = []
    frame = _lining(hole, bar, -site.half, site.half, window)
    lap = bar - 0.005
    on_face = not window and drawn > 0.66 * width
    for l, a, b in cells:
        parks = -1 if l["hinge"] == "start" else 1
        run = b - a + lap
        if on_face and site.clear_run(hole.u0 if parks < 0 else hole.u1, parks,
                                      l["side"], run) < run - 1e-6:
            on_face = False
    if on_face:
        # A panel hung on the face, lapping the lining so no light shows round
        # it, and running clear of the opening.
        for k, (l, a, b) in enumerate(cells):
            lo = a - lap if k == 0 else a + MEETING_GAP / 2
            hi = b + lap if k == len(cells) - 1 else b - MEETING_GAP / 2
            toward = 1 if l["hinge"] == "start" else -1
            out.append(Leaf(part, SLIDE, l["source"], lo if toward > 0 else hi,
                            l["side"] * (site.half + HANG + LEAF), hole.z0 + UNDERCUT,
                            toward, l["side"] * toward, hi - lo,
                            hole.z1 - 0.005 - (hole.z0 + UNDERCUT), LEAF,
                            -(b - a + lap), "door"))
        return Fill(out, frame, glass)
    # Two tracks inside the frame: the half nearer the parked end is fixed, and
    # the other half slides in front of it.
    low = hole.z0 + (bar if window else 0.0)
    top = hole.z1 - bar
    t = min(0.035, site.half - 0.004)
    for l, a, b in cells:
        side = l["side"]
        at_start = l["hinge"] == "start"
        mid = (a + b) / 2.0
        fa, fb = (a, mid + SASH_BAR / 2) if at_start else (mid - SASH_BAR / 2, b)
        ma, mb = (mid - SASH_BAR / 2, b) if at_start else (a, mid + SASH_BAR / 2)
        ma, mb = (ma, mb - GAP) if at_start else (ma + GAP, mb)
        back = _behind(side * site.half, side, t + 0.006, 2 * t + 0.006)
        frame += [Bar(fa, fa + SASH_BAR, back[0], back[1], low, top, "zZ"),
                  Bar(fb - SASH_BAR, fb, back[0], back[1], low, top, "zZ"),
                  Bar(fa + SASH_BAR, fb - SASH_BAR, back[0], back[1], low,
                      low + SASH_BAR, "uUz"),
                  Bar(fa + SASH_BAR, fb - SASH_BAR, back[0], back[1], top - SASH_BAR,
                      top, "uUZ")]
        v = (back[0] + back[1]) / 2.0
        glass.append(Bar(fa + SASH_BAR, fb - SASH_BAR, v - GLASS / 2, v + GLASS / 2,
                         low + SASH_BAR, top - SASH_BAR, "uUzZ"))
        toward = 1 if at_start else -1
        under = GAP if window else UNDERCUT
        out.append(Leaf(part, SLIDE, l["source"], ma if toward > 0 else mb,
                        side * site.half, low + under, toward, side * toward,
                        mb - ma, top - GAP - (low + under), t,
                        -((ma - a) if at_start else (b - mb)) + GAP, "sash"))
    return Fill(out, frame, glass)


def _overhead(hole: Hole, site: _Site, leaves: List[dict]) -> Fill:
    """An up-and-over garage door: one leaf that tips inwards under the lintel.

    Lifted straight up by its own height it would go through the floor above.
    Instead its bottom edge rises up the wall while its top edge runs inwards at
    head height, until it lies flat there. The axis is the bottom edge of the
    outer face and the body is on the inside of it, so nothing ever goes above
    the head or outside the wall. See :func:`lift_at` for the motion.
    """
    left, right = site.rooms((hole.u0 + hole.u1) / 2.0)
    if (left is None) != (right is None):
        inside_ = 1 if left is not None else -1
    else:
        inside_ = next((l["side"] for l in leaves if l["side"]), None) or 1
    source = DRAWN if leaves and all(l["source"] == DRAWN for l in leaves) else ASSUMED
    bar = min(DOOR_FRAME, 0.08 * (hole.u1 - hole.u0))
    t = min(LEAF, 1.6 * site.half)
    u0, u1, top = hole.u0 + bar, hole.u1 - bar, hole.z1 - bar
    frame = _lining(hole, bar, -site.half, site.half, False)
    frame += _stops(u0, u1, hole.z0, top,
                    _behind(inside_ * site.half, inside_, t + STOP_GAP,
                            min(t + STOP_GAP + 0.03, 2 * site.half)), (True, True), False)
    z = hole.z0 + UNDERCUT
    height = top - GAP - z
    leaf = Leaf("door_leaf", OVERHEAD, source, u0 + GAP,
                inside_ * (site.half - t), z, 1, -inside_,
                u1 - u0 - 2 * GAP, height, t, height, "panel")
    return Fill([leaf], frame, [])


def _lift(hole: Hole, site: _Site) -> Fill:
    """A lift's landing door: two steel panels that part into the wall.

    They run inside the wall's own thickness, where a landing door's do, so
    open they are out of sight and nothing stands in the lobby. No plan shows
    this, so it is assumed.
    """
    bar = min(DOOR_FRAME, 0.08 * (hole.u1 - hole.u0))
    u0, u1, top = hole.u0 + bar, hole.u1 - bar, hole.z1 - bar
    t = min(0.03, site.half)
    middle, z = (u0 + u1) / 2.0, hole.z0 + UNDERCUT
    leaves = []
    for outer, inner, toward, room in ((u0 + GAP, middle - MEETING_GAP / 2, 1, hole.u0),
                                       (u1 - GAP, middle + MEETING_GAP / 2, -1,
                                        site.length - hole.u1)):
        width = abs(inner - outer)
        leaves.append(Leaf("door_leaf", SLIDE, ASSUMED, outer, t / 2.0, z, toward, toward,
                           width, top - GAP - z, t, -max(0.0, min(width, room + site.half)),
                           "lift"))
    return Fill(leaves, _lining(hole, bar, -site.half, site.half, False), [])


def tilt_of(leaf: Leaf) -> float:
    """How an overhead leaf turns about its local +X, in signed degrees.

    Right-handed: a positive turn takes the top edge towards local -Y. The body
    is on the inside, which is ``-side``, and the top edge goes that way.
    """
    return 90.0 * leaf.side


def lift_at(leaf: Leaf, opened: float) -> Tuple[float, float]:
    """``(turn in degrees, rise in metres)`` of an overhead leaf at 0 to 1 open."""
    turn = tilt_of(leaf) * opened
    return turn, leaf.amount * (1.0 - math.cos(math.radians(abs(turn))))


def _window(hole: Hole, site: _Site, leaves: List[dict], fixed: bool) -> Fill:
    """A frame flush with the face the sashes open to, divided into panes."""
    width, height = hole.u1 - hole.u0, hole.z1 - hole.z0
    bar = min(WINDOW_FRAME, 0.08 * min(width, height))
    outward = next((l["side"] for l in leaves if l["side"]), None) or \
        _side_for_window(site, hole)     # as window_side() has it
    depth = min(WINDOW_DEPTH, 2 * site.half)
    face = outward * site.half
    t = min(LEAF, 0.6 * depth)
    v0, v1 = _behind(face, outward, 0.0, depth)
    u0, u1, low, top = hole.u0 + bar, hole.u1 - bar, hole.z0 + bar, hole.z1 - bar
    frame = _lining(hole, bar, v0, v1, True)
    if not leaves:
        panes = max(1, int(math.ceil(width / SASH_MAX - 1e-6)))
        opens = not fixed and min(width / panes, height) - 2 * bar >= SASH_MIN
        pane = (u1 - u0) / panes
        cells: List[Tuple[Optional[dict], float, float]] = []
        for k in range(panes):
            a, b = u0 + k * pane, u0 + (k + 1) * pane
            hinge = "start" if k == 0 else "end" if k == panes - 1 else None
            sash = None
            if opens and hinge:
                u, toward = (a, 1) if hinge == "start" else (b, -1)
                clear = site.clear_angle(u, toward, outward, pane, 90.0)
                # One that would swing straight into a wall is fixed glass.
                if clear >= 30.0:
                    sash = {"hinge": hinge, "side": outward, "angle": clear,
                            "width": pane, "source": ASSUMED}
            cells.append((sash, a, b))
    else:
        for k, l in enumerate(leaves):
            l["side"] = outward
            l["hinge"] = l["hinge"] or ("start" if k < (len(leaves) + 1) // 2 else "end")
        cells = _cells(leaves, u0, u1, width, 0.0)
    out: List[Leaf] = []
    glass: List[Bar] = []
    behind = _behind(face, outward, t + STOP_GAP, depth)
    mid = face - outward * t / 2.0
    for k, (l, a, b) in enumerate(cells):
        if k > 0:
            frame.append(Bar(a - bar / 2, a + bar / 2, v0, v1, low, top, "zZ"))
            a += bar / 2
        if k < len(cells) - 1:
            b -= bar / 2
        if l is None:
            glass.append(Bar(a, b, mid - GLASS / 2, mid + GLASS / 2, low, top, "uUzZ"))
            continue
        free = _swept_gap(b - a, t)
        gaps = (GAP, free) if l["hinge"] != "end" else (free, GAP)
        out.append(_hinged("window_sash", "sash", l, site, outward, a, b, low, top,
                           gaps, GAP, t))
        frame += _stops(a, b, low, top, behind, (True, True), True)
    return Fill(out, frame, glass)


def plan(opening: dict, wall: dict, hole: Hole, around: Surroundings) -> Fill:
    """What stands in one confirmed door or window, and how it moves."""
    if hole.u1 - hole.u0 < 0.02 or hole.z1 - hole.z0 < 0.02:
        return Fill([], [], [])
    site = _Site(wall, around)
    leaves = _read_leaves(opening)
    if opening.get("swing") == "bifold":
        # Not built as the folding pair it is, so not claimed to be as drawn.
        leaves = [dict(l, source=ASSUMED) for l in leaves]
    operation = opening.get("operation")
    if operation not in OPERATIONS:
        operation = None
    window = opening.get("kind") == "window"
    width = hole.u1 - hole.u0
    if window:
        if operation == SLIDE and width >= 4 * SASH_BAR + 2 * WINDOW_FRAME:
            return _slider(hole, site, leaves or [_blank()], "window_sash", True)
        return _window(hole, site, leaves, operation == FIXED)
    if operation == FIXED:
        fill = _window(hole, site, [], True)
        return Fill([], fill.frame, fill.glass)
    if operation is None and not leaves and (
            opening.get("kind") == "garage" or
            opening.get("classification") == "garage_door"):
        operation = OVERHEAD
    if operation == OVERHEAD:
        return _overhead(hole, site, leaves)
    if operation == SLIDE and width >= 4 * SASH_BAR + 2 * DOOR_FRAME:
        return _slider(hole, site, leaves or [_blank()], "door_leaf", False)
    if any(inside(site.at((hole.u0 + hole.u1) / 2.0, s * (site.half + reach)), ring)
           for ring in around.lifts for s in (1, -1) for reach in (0.05, 0.2)) and \
            not any(l["source"] == DRAWN for l in leaves):
        return _lift(hole, site)
    if not leaves:
        if width <= SINGLE_DOOR_MAX:
            leaves = [_blank()]
        else:
            leaves = _assume_pair(site, hole)
    return _swing_door(hole, site, leaves)


def _blank() -> dict:
    return {"side": None, "hinge": None, "width": None, "angle": None,
            "source": ASSUMED}


# ---------------------------------------------------------------------------
# Meshes, as plain lists
# ---------------------------------------------------------------------------

#: Material slots a mesh's faces refer to.
BODY, PANE = 0, 1

_BOX_FACES = ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
              (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))


class Mesh:
    """Vertices, faces and a material slot per face; outward-facing."""

    def __init__(self) -> None:
        self.verts: List[Tuple[float, float, float]] = []
        self.faces: List[Tuple[int, ...]] = []
        self.slots: List[int] = []

    def prism(self, ring: Sequence[XY], z0: float, z1: float, slot: int = BODY,
              hidden: str = "") -> None:
        """A counter-clockwise plan outline between two heights.

        ``hidden`` leaves faces out, named as for :class:`Bar`; the four sides
        only for an outline of four points starting at the low corner.
        """
        n, base = len(ring), len(self.verts)
        self.verts += [(x, y, z0) for x, y in ring] + [(x, y, z1) for x, y in ring]
        faces = [("z", tuple(base + i for i in reversed(range(n)))),
                 ("Z", tuple(base + n + i for i in range(n)))]
        for i in range(n):
            j = (i + 1) % n
            faces.append(("vUVu"[i] if n == 4 else "-",
                          (base + i, base + j, base + n + j, base + n + i)))
        kept = [f for side, f in faces if side not in hidden]
        self.faces += kept
        self.slots += [slot] * len(kept)

    def add(self, other: "Mesh", x: float, y: float, z: float, turn: float,
            slot: Optional[int] = None) -> None:
        """Another mesh, turned about up and put somewhere."""
        c, s, base = math.cos(turn), math.sin(turn), len(self.verts)
        self.verts += [(x + c * p[0] - s * p[1], y + s * p[0] + c * p[1], z + p[2])
                       for p in other.verts]
        self.faces += [tuple(base + i for i in f) for f in other.faces]
        self.slots += other.slots if slot is None else [slot] * len(other.slots)

    def loft(self, lower: Sequence[Tuple[float, float, float]],
             upper: Sequence[Tuple[float, float, float]], slot: int = BODY,
             top_slot: Optional[int] = None) -> None:
        """A solid between two outlines, point for point, that need not be level.

        Both counter-clockwise seen from above.
        """
        n, base = len(lower), len(self.verts)
        self.verts += [tuple(p) for p in lower] + [tuple(p) for p in upper]
        self.faces.append(tuple(base + i for i in reversed(range(n))))
        self.faces.append(tuple(base + n + i for i in range(n)))
        self.slots += [slot, slot if top_slot is None else top_slot]
        for i in range(n):
            j = (i + 1) % n
            self.faces.append((base + i, base + j, base + n + j, base + n + i))
        self.slots += [slot] * n

    def box(self, x0: float, x1: float, y0: float, y1: float, z0: float, z1: float,
            slot: int = BODY) -> None:
        if x1 - x0 < 1e-5 or y1 - y0 < 1e-5 or z1 - z0 < 1e-5:
            return
        base = len(self.verts)
        self.verts += [(x, y, z) for z in (z0, z1)
                       for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        self.faces += [tuple(base + i for i in f) for f in _BOX_FACES]
        self.slots += [slot] * 6

    def frame(self, x0: float, x1: float, y0: float, y1: float, z0: float, z1: float,
              bar: float, slot: int = BODY) -> None:
        """A rectangular ring standing in the xz plane."""
        base = len(self.verts)
        outer = ((x0, z0), (x1, z0), (x1, z1), (x0, z1))
        inner = ((x0 + bar, z0 + bar), (x1 - bar, z0 + bar),
                 (x1 - bar, z1 - bar), (x0 + bar, z1 - bar))
        for y in (y0, y1):
            self.verts += [(x, y, z) for x, z in outer + inner]
        for i in range(4):
            j = (i + 1) % 4
            for face in ((i, j, 4 + j, 4 + i),                       # front, -Y
                         (8 + j, 8 + i, 12 + i, 12 + j),             # back, +Y
                         (j, i, 8 + i, 8 + j),                       # outside
                         (4 + i, 4 + j, 12 + j, 12 + i)):            # inside
                self.faces.append(tuple(base + k for k in face))
        self.slots += [slot] * 16

    def quads(self, x0: float, x1: float, y0: float, y1: float, z0: float, z1: float,
              slot: int) -> None:
        """The two faces of a pane whose edges are hidden in its frame."""
        base = len(self.verts)
        self.verts += [(x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1),
                       (x0, y1, z0), (x1, y1, z0), (x1, y1, z1), (x0, y1, z1)]
        self.faces += [tuple(base + i for i in (0, 1, 2, 3)),
                       tuple(base + i for i in (7, 6, 5, 4))]
        self.slots += [slot] * 2


def mesh_key(leaf: Leaf) -> Tuple:
    """What two leaves must share to be made from one mesh, to 0.1 mm."""
    return (leaf.style, leaf.side, round(leaf.width, 4), round(leaf.height, 4),
            round(leaf.thickness, 4))


def leaf_mesh(leaf: Leaf) -> Mesh:
    """A leaf in its own frame: hinge at the origin, body behind its face."""
    m = Mesh()
    w, h, t = leaf.width, leaf.height, leaf.thickness
    y0, y1 = (-t, 0.0) if leaf.side > 0 else (0.0, t)
    bar = min(SASH_BAR, 0.3 * w, 0.3 * h)
    if leaf.style == "sash":
        m.frame(0.0, w, y0, y1, 0.0, h, bar)
        mid = (y0 + y1) / 2.0
        m.quads(bar - 0.002, w - bar + 0.002, mid - GLASS / 2, mid + GLASS / 2,
                bar - 0.002, h - bar + 0.002, PANE)
        return m
    m.box(0.0, w, y0, y1, 0.0, h)
    if leaf.style == "door" and w > 0.35 and h > 1.4:
        x = w - 0.06
        # A panel hung on a wall has no room for a handle behind it.
        faces = (1, -1) if leaf.motion == SWING else (leaf.side,)
        for s in faces:
            f = y1 if s > 0 else y0
            for a, b, near, far, low, high in (
                    (x - 0.010, x + 0.010, 0.0, HANDLE - 0.012, 0.99, 1.01),
                    (x - 0.110, x + 0.012, HANDLE - 0.012, HANDLE, 0.988, 1.012)):
                ya, yb = sorted((f + s * near, f + s * far))
                m.box(a, b, ya, yb, low, high)
    return m
