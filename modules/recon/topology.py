"""
ArchX3D — Planar topology and room extraction
=============================================
Turns a set of wall centrelines into a planar graph, and the graph's bounded
faces into rooms.

Why the graph comes first
-------------------------
Rooms are not found by looking for rooms. They are what is left over when the
walls are drawn: every bounded face of the planar subdivision induced by the
wall centrelines is a candidate room, and no candidate can exist that the
walls do not enclose. That ordering is the whole point — it is impossible for
this stage to invent a room in a place the drawing has no walls, and equally
impossible for it to miss one that the walls do enclose.

The old engine did the opposite. It had no topology at all: rooms came from
clustering text labels, so a plan with no labels had no rooms, a label in the
wrong place moved a room, and the room's extent was a bounding box around
whatever the clustering swept up. Labels are used here too — but only to *name*
a face that geometry has already found.

Centrelines, then interiors
---------------------------
Polygonising the centrelines gives faces that run down the middle of the
walls, so each is half a wall thickness too big on every side. The interior is
recovered by subtracting the wall solids from the face. Doing it this way
rather than by insetting a fixed amount is what keeps a room bounded by a
100 mm partition on one side and a 200 mm exterior wall on the other correct
on both sides.

Rooms the walls bound but do not close
--------------------------------------
The graph is exact, and exactness has a cost: one break in the wall line and a
face does not exist. Real drawings have such breaks — a doorway at the very
end of a wall, drawn with no symbol; a four-metre folding door shown as a thin
line on another layer; a living hall open to its stair. Measured against the
corpus truth, the rooms lost this way were not marginal ones: they were the
living rooms, and the building's floor went with them, because the floor is
the union of the rooms.

So after the faces, the space the wall *mass* bounds is found a second way:
the wall solids are closed over breaks up to ``OPEN_SPAN`` wide, and whatever
that encloses beyond the rooms already found is a candidate. A candidate is
kept only if walls run along at least ``MIN_ENCLOSURE`` of its boundary. That
threshold is measured, not chosen: over the corpus every candidate below it is
a notch in the outside of a building, and the lowest true room scores 0.93.
(It was 0.87 while walls were left short of their corners and rooms cut 4 mm
small, which blurred the two together.) A recovered
room records how much of its boundary is open (``enclosure``,
``open_length``) and validation reports it, so nothing is closed silently.

Openings do not divide rooms
----------------------------
A doorway is a hole in a wall, not a wall, so it never appears in the graph
and a room is never split by one. A cased opening between a dining room and a
great room likewise leaves one face — which is correct: architecturally that
*is* one space. Where such a face carries more than one room label the face is
partitioned between the labels and every part is marked ``open_plan``, so the
distinction between "a wall divides these" and "a drafter named two parts of
one space" survives into the model instead of being flattened away.

A corridor is lettered at every turn, and that is one name written several
times, not several rooms: repeats of one circulation name in one space are one
part. Only of a circulation name. Two spaces both called BEDROOM with no wall
between them are two bedrooms and a wall the engine did not find.
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import classify as C
from . import spaces as SP
from .ir import Node, Room, Wall
from .read import CadDrawing, Label, room_type_from_label

XY = Tuple[float, float]

#: Faces smaller than this are wall slivers and junction scraps, in m^2. A
#: genuine room — even a broom cupboard — clears it comfortably.
MIN_ROOM_AREA = 0.85

#: A face bigger than this is the outside world leaking in through a gap in
#: the envelope, not a room, in m^2.
MAX_ROOM_AREA = 400.0

#: Nor is anything narrower than twice this a room, in metres: it is the cavity
#: of a wall whose leaves were drawn as walls of their own.
SLIVER_HALF = 0.1

#: The widest break in the walls around a space that still leaves it a room,
#: in metres. Wide enough for a folding or sliding door wall, or a hall open to
#: a stair; beyond it the two sides are different spaces.
OPEN_SPAN = 3.25

#: Share of a recovered space's boundary that must be wall for it to be a
#: room. Measured on the corpus truth — see the module docstring.
MIN_ENCLOSURE = 0.90

#: A recovered space smaller than this is a notch or a jamb, in m^2.
MIN_RECOVERED_AREA = 3.0

#: A label must be at least this far inside a face to name it, in metres.
#: Keeps a label sitting on a wall from naming the room on the wrong side.
LABEL_INSET = 0.02

#: How far an outline may be simplified, in metres: enough to drop repeated
#: points, too little to move a corner the drawing has.
OUTLINE_TOL = 0.0005

#: Labels this close together, in metres, are lines of one name
#: ("MASTER" / "BEDROOM"). Scaled by text height, since a drawing's line
#: spacing is proportional to its text size.
LABEL_LINE_SPACING = 2.2

#: Text taller than this is a sheet title, not a room name, in metres.
MAX_LABEL_HEIGHT = 0.75


# ---------------------------------------------------------------------------
# Label cleaning and room typing
# ---------------------------------------------------------------------------

_FORMAT_CODES = re.compile(r"%%[uUoOdDpPcC]|\\[A-Za-z][^;]*;|[{}]")
_WS = re.compile(r"\s+")

#: Keyword -> room type. Ordered longest-first at match time so "MASTER BATH"
#: is a bathroom rather than a bedroom.
ROOM_TYPES: Dict[str, str] = {
    "master bath": "bathroom", "mstr. bath": "bathroom", "mstr bath": "bathroom",
    "powder": "bathroom", "bathroom": "bathroom", "bath": "bathroom",
    "toilet": "bathroom", "toil": "bathroom", "w.c": "bathroom", "wc": "bathroom",
    "ensuite": "bathroom", "en-suite": "bathroom", "shower": "bathroom",
    "master bedroom": "bedroom", "master": "bedroom", "bedroom": "bedroom",
    "bed room": "bedroom", "bdrm": "bedroom", "guest": "bedroom",
    "nursery": "bedroom",
    "kitchen": "kitchen", "kitchenette": "kitchen", "pantry": "pantry",
    "dining": "dining", "breakfast": "dining", "nook": "dining",
    "great room": "living", "family": "living", "living": "living",
    "lounge": "living", "den": "living", "study": "office", "office": "office",
    "library": "office",
    "garage": "garage", "carport": "garage",
    "porch": "porch", "deck": "deck", "patio": "patio", "balcony": "balcony",
    "terrace": "terrace", "veranda": "porch", "lanai": "porch",
    "hall": "circulation", "hallway": "circulation", "corridor": "circulation",
    "entry": "circulation", "foyer": "circulation", "vestibule": "circulation",
    "landing": "circulation", "stair": "stair", "stairs": "stair",
    "w.i.c": "closet", "wic": "closet", "closet": "closet", "clo.": "closet",
    "clo": "closet", "wardrobe": "closet", "storage": "storage",
    "store": "storage", "util": "utility", "utility": "utility",
    "passage": "circulation", "lobby": "circulation",
    "laundry": "laundry", "mud": "utility", "mech": "utility",
    "mechanical": "utility", "furnace": "utility",
}

#: Rooms that are outside the weather envelope. They get a floor but no
#: ceiling, and are excluded from the conditioned floor area.
EXTERIOR_TYPES = frozenset({"porch", "deck", "patio", "balcony", "terrace"})


def clean_label(text: str) -> str:
    """Strip CAD formatting codes and collapse whitespace.

    ``%%u`` is AutoCAD's underline toggle and appears in front of most room
    names on this plan; left in, every room would be called ``%%uKITCHEN``.
    """
    text = _FORMAT_CODES.sub("", text or "")
    text = text.replace("\\P", " ").replace("\\n", " ").replace("\n", " ")
    return _WS.sub(" ", text).strip()


def room_type_of(label: str) -> Tuple[str, float]:
    """Map a cleaned room name to a room type, with confidence.

    A keyword has to start a word: ``GARDEN`` is not a ``DEN``, nor a
    ``RESIDENCE``. It may run on (``STOREROOM``). What the keywords do not know
    is asked of :mod:`modules.cad.text`, which knows more names and more
    languages.
    """
    s = clean_label(label).lower().strip(" .:-")
    if not s:
        return "unknown", 0.0
    # LIVING / DINING is one room for both, and the larger is living.
    for key in sorted(ROOM_TYPES, key=lambda k: (-len(k), k != "living")):
        at = s.find(key)
        while at > 0 and s[at - 1].isalpha():
            at = s.find(key, at + 1)
        if at >= 0:
            exact = s == key
            return ROOM_TYPES[key], 0.95 if exact else 0.8
    if re.search(r"\b(lift|elevator)\b", s):
        return "unknown", 0.0            # a shaft, and not the stair beside it
    kind = _FROM_TEXT.get(room_type_from_label(s)[0])
    return (kind, 0.8) if kind else ("unknown", 0.0)


#: The names :mod:`modules.cad.text` gives room types, as they are called here.
_FROM_TEXT: Dict[str, str] = {
    "bathroom": "bathroom", "kitchen": "kitchen", "dining_room": "dining",
    "master_bedroom": "bedroom", "bedroom": "bedroom", "living_room": "living",
    "studio": "living", "office": "office", "hallway": "circulation",
    "staircase": "stair", "utility": "utility", "store": "storage",
    "garage": "garage", "balcony": "balcony",
}


#: Words that mark a construction note however short the string is.
_NOTE_WORDS = re.compile(
    r"\b(NOTE|NOTES|MIN|MAX|TYP|SIM|EQ|O\.?C|A\.?F\.?F|GYP|OSB|BD|PLYWD|CONT"
    r"|SEE|REF|DETAIL|SECT|SHT|SHEET|SCALE|REV|SPEC|CODE|GA|CLG|FIN|VERIFY"
    r"|EXIST|EXISTING|PROVIDE|INSTALL|ALL|EACH"
    # What a view is called, and where a stair goes: GROUND FLOOR PLAN, UP TO TERRACE.
    r"|PLANS?|ELEVATIONS?|SECTIONS?|(?:UP|DN|DOWN)\.? TO)\b", re.I)


def _is_room_name(text: str) -> bool:
    """Whether a string reads as a room name rather than a construction note.

    Notes are sentences; room names are one to three words, mostly letters,
    and rarely carry units or punctuation. Getting this wrong is cheap in one
    direction (an unnamed room keeps its geometry) and expensive in the other
    (a room called ``5/8" TYPE "X" GYP. BD. ON CEILING``).
    """
    s = clean_label(text)
    if not s or len(s) > 28:
        return False
    words = s.split()
    if len(words) > 3:
        return False
    # Abbreviations are the norm on plans — W.I.C., CLO., TOIL., MSTR. — so
    # full stops are not counted against the string, only digits and symbols.
    body = [c for c in s if not c.isspace() and c != "."]
    letters = sum(c.isalpha() for c in body)
    if letters < 2 or letters / max(len(body), 1) < 0.6:
        return False
    if any(ch in s for ch in '"#@\\*=%:;'):
        return False
    # LIVING/DINING is one room with two uses; D1/W2 is nothing to live in.
    if ("/" in s or "+" in s) and room_type_of(s)[0] == "unknown":
        return False
    if _NOTE_WORDS.search(s):
        return False
    if re.search(r"\d\s*['\"]|R-\d|\d\s*(MM|CM|FT|IN)\b", s, re.I):
        return False
    return True


#: A name that says it is a room is one at any size, whatever the room is for.
#: So is the name of a room there is no type for.
_SAYS_ROOM = re.compile(r"\b(ROOM|RM|PUJA|POOJAH?|PRAYER|MANDIR|GYM|LINEN)\b", re.I)


def _name_height_band(cands: Sequence[Label]) -> Tuple[float, float]:
    """The text height room names are drawn at on this sheet.

    A drafter letters every room name at one height, and it is the largest
    short text inside the plan — notes and callouts are set smaller so they do
    not compete with it. Selecting that band is what stops ``PLATFORM`` (the
    tail of ``18" MIN. RAISED PLATFORM``, set one size down) from naming the
    garage it happens to sit in. A vocabulary match overrides the band, so a
    room name at a size this rule did not anticipate is still honoured.
    """
    heights = sorted({round(t.height, 4) for t in cands if t.height > 0})
    if not heights:
        return (0.0, MAX_LABEL_HEIGHT)
    top = heights[-1]
    return (top * 0.88, top * 1.14)


def gather_room_labels(drawing: CadDrawing) -> List[Label]:
    """Candidate room names: short strings, merged across their own lines."""
    cands = [t for t in drawing.labels
             if 0.0 < t.height <= MAX_LABEL_HEIGHT and _is_room_name(t.text)]
    if not cands:
        return []
    lo, hi = _name_height_band(cands)
    cands = [t for t in cands
             if lo <= t.height <= hi or room_type_of(t.text)[0] != "unknown"
             or _SAYS_ROOM.search(clean_label(t.text))]
    if not cands:
        return []
    cands.sort(key=lambda t: (-t.point[1], t.point[0]))
    used = [False] * len(cands)
    merged: List[Label] = []
    for i, a in enumerate(cands):
        if used[i]:
            continue
        group = [a]
        used[i] = True
        for j in range(i + 1, len(cands)):
            if used[j]:
                continue
            b = cands[j]
            span = max(a.height, b.height) * LABEL_LINE_SPACING
            if abs(b.point[0] - a.point[0]) < span and \
                    0 <= a.point[1] - b.point[1] < span:
                group.append(b)
                used[j] = True
                a = b
        text = " ".join(clean_label(g.text) for g in group)
        cx = sum(g.point[0] for g in group) / len(group)
        cy = sum(g.point[1] for g in group) / len(group)
        merged.append(Label(id=group[0].id, text=text, point=(cx, cy),
                            height=group[0].height, layer=group[0].layer))
    return merged


# ---------------------------------------------------------------------------
# Graph
# ---------------------------------------------------------------------------

def build_nodes(walls: Sequence[Wall], tol: float = 0.12) -> List[Node]:
    """Cluster wall endpoints into shared nodes and record incidence."""
    clusters: List[List[XY]] = []
    members: List[List[Tuple[Wall, int]]] = []
    grid: Dict[Tuple[int, int], List[int]] = {}
    cell = max(tol, 1e-6)

    def add(p: XY, w: Wall, which: int) -> None:
        key = (int(p[0] // cell), int(p[1] // cell))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for ci in grid.get((key[0] + dx, key[1] + dy), []):
                    if math.dist(clusters[ci][0], p) <= tol:
                        clusters[ci].append(p)
                        members[ci].append((w, which))
                        return
        clusters.append([p])
        members.append([(w, which)])
        grid.setdefault(key, []).append(len(clusters) - 1)

    for w in walls:
        add(w.start, w, 0)
        add(w.end, w, 1)

    nodes: List[Node] = []
    for i, (pts, mem) in enumerate(zip(clusters, members), 1):
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        node = Node(id="n%d" % i, point=(cx, cy),
                    wall_ids=sorted({w.id for w, _ in mem}))
        nodes.append(node)
        for w, which in mem:
            ends = list(w.node_ids)
            ends[which] = node.id
            w.node_ids = (ends[0], ends[1])
    return nodes


#: Wall ends this close are the same corner, in metres.
CORNER_TOL = 0.003

#: Two walls in line with each other to within this pass through a junction
#: rather than turning at it, in degrees.
STRAIGHT_DEG = 10.0


def _corner_fillers(walls: Sequence[Wall]) -> List:
    """The piece of wall outside each corner, between the two outer faces.

    Two centrelines that end at one point leave a notch on the outside of the
    corner, as deep as each wall is thick. What fills it is bounded by the
    walls' own outer faces, carried on until they meet. Lengthening each wall
    by half its *own* thickness instead is right only when both are equally
    thick: a 300 mm wall meeting a 100 mm one then stood 100 mm proud of it.
    """
    from shapely.geometry import Polygon
    cells: Dict[Tuple[int, int], List[Tuple[Wall, XY, XY]]] = {}
    corners: List[List[Tuple[Wall, XY, XY]]] = []
    size = CORNER_TOL * 4.0
    for w in walls:
        if w.length < 1e-9:
            continue
        d = w.direction
        for p, u in ((w.start, d), (w.end, (-d[0], -d[1]))):
            key = (int(math.floor(p[0] / size)), int(math.floor(p[1] / size)))
            home = None
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for corner in cells.get((key[0] + dx, key[1] + dy), ()):
                        if math.dist(corner[0][1], p) <= CORNER_TOL:
                            home = corner
            if home is None:
                home = []
                corners.append(home)
                cells.setdefault(key, []).append(home)
            home.append((w, p, u))

    straight = math.cos(math.radians(STRAIGHT_DEG))
    out = []
    for corner in corners:
        # ``u`` points from the corner into each wall. A wall carried on by
        # another across the corner has no outside there.
        ends = [(w, p, u) for w, p, u in corner
                if not any(u[0] * v[0] + u[1] * v[1] < -straight
                           for _o, _q, v in corner)]
        for i, (wa, p, ua) in enumerate(ends):
            for wb, _q, ub in ends[i + 1:]:
                cross = ua[0] * ub[1] - ua[1] * ub[0]
                if abs(cross) < math.sin(math.radians(STRAIGHT_DEG)):
                    continue
                side = 1.0 if cross > 0 else -1.0
                ha, hb = wa.thickness / 2.0, wb.thickness / 2.0
                # Outer faces: on the side of each wall away from the other.
                a = (p[0] + ua[1] * side * ha, p[1] - ua[0] * side * ha)
                b = (p[0] - ub[1] * side * hb, p[1] + ub[0] * side * hb)
                t = ((b[0] - a[0]) * ub[1] - (b[1] - a[1]) * ub[0]) / cross
                m = (a[0] + ua[0] * t, a[1] + ua[1] * t)
                # A very sharp corner is cut square, as it is built.
                ring = [p, a, m, b] if math.dist(p, m) <= 4.0 * max(ha, hb) else [p, a, b]
                poly = Polygon(ring)
                out.append(poly if poly.is_valid else poly.buffer(0))
    return out


def wall_solids(walls: Sequence[Wall], grow: float = 0.0):
    """Every wall as drawn — its own length and thickness — unioned.

    Walls are cut square at their ends and corners are filled to the outer
    faces, so the result is the plan's cut section to the drawing's own
    precision.

    ``grow`` closes hairline cracks up to twice as wide at junctions, which
    would otherwise leak one room into the next when the interiors are cut.
    Faces do not move: the solid is grown and shrunk back by the same amount.
    It used to be left grown, and every room came out 4 mm short on each side.
    """
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    polys = []
    for w in walls:
        if w.length < 1e-9:
            continue
        n = w.normal
        h = w.thickness / 2.0
        s, t = w.start, w.end
        polys.append(Polygon([
            (s[0] + n[0] * h, s[1] + n[1] * h),
            (t[0] + n[0] * h, t[1] + n[1] * h),
            (t[0] - n[0] * h, t[1] - n[1] * h),
            (s[0] - n[0] * h, s[1] - n[1] * h),
        ]))
    if not polys:
        return None
    solid = unary_union(polys + _corner_fillers(walls))
    if grow > 0.0:
        solid = solid.buffer(grow, join_style=2).buffer(-grow, join_style=2)
    return solid


def _junction_links(nodes: Sequence[Node], walls: Sequence[Wall]) -> List[Tuple[XY, XY]]:
    """Short links joining wall ends that make one junction but not one point.

    Walls stand where they were drawn, so two that are a few millimetres out
    of line meet end to end without touching centreline to centreline. The
    room graph needs them joined; the walls do not need to move for that. A
    link lies inside the walls' own thickness, so no room is cut by one.
    """
    by_id = {w.id: w for w in walls}
    out: List[Tuple[XY, XY]] = []
    for node in nodes:
        points: List[XY] = []
        for wid in node.wall_ids:
            w = by_id[wid]
            points += [p for p, nid in ((w.start, w.node_ids[0]), (w.end, w.node_ids[1]))
                       if nid == node.id]
        hub = points[0]
        out += [(hub, p) for p in points[1:] if math.dist(hub, p) > 1e-7]
    return out


#: The widest slit beside the end of a wall that is still not a way through,
#: in metres.
SLIT = 0.25


def _slit_links(nodes: Sequence[Node], walls: Sequence[Wall]) -> List[Tuple[XY, XY]]:
    """Links from a loose wall end to the wall it all but reaches.

    A partition that stops at the lining of a riser, a few centimetres off the
    wall behind it, divides two rooms as surely as one that touches. Stretching
    the wall to say so would put it where it is not drawn, so only the room
    graph is told.
    """
    from shapely.geometry import LineString, Point
    from shapely.strtree import STRtree
    lines = {w.id: LineString([w.start, w.end]) for w in walls if w.length > 1e-9}
    ids = list(lines)
    if len(ids) < 2:
        return []
    by_id = {w.id: w for w in walls}
    tree = STRtree([lines[i] for i in ids])
    thickest = max(by_id[i].thickness for i in ids)
    out: List[Tuple[XY, XY]] = []
    for node in nodes:
        if len(node.wall_ids) != 1 or node.wall_ids[0] not in lines:
            continue
        w = by_id[node.wall_ids[0]]
        p = w.start if w.node_ids[0] == node.id else w.end
        at = Point(*p)
        near = [ids[int(k)] for k in tree.query(at.buffer(thickest + SLIT))]
        near = [(lines[i].distance(at), i) for i in near if i != w.id]
        if any(far < 0.005 for far, _i in near):
            continue                # it stands on a wall already
        for far, i in sorted(near):
            o = by_id[i]
            # Beside a wall that runs its way the slit is between their faces:
            # a curtain wall stands clear of the pier behind it, and the gap is
            # no more a way through for the pier being thick.
            level = abs(o.direction[0] * w.direction[1] - o.direction[1] * w.direction[0]) < 0.1
            if far > o.thickness / 2.0 + SLIT + (w.thickness / 2.0 if level else 0.0):
                continue
            if lines[i].distance(lines[w.id]) < 0.005:
                continue            # joined to this wall elsewhere along it
            line = lines[i]
            q = line.interpolate(line.project(at))
            # Run on a hair past the line, so that the two are sure to cross.
            k = (far + 1e-4) / far
            out.append((p, (p[0] + (q.x - p[0]) * k, p[1] + (q.y - p[1]) * k)))
            break
    return out


# ---------------------------------------------------------------------------
# Faces -> rooms
# ---------------------------------------------------------------------------

@dataclass
class RoomResult:
    rooms: List[Room]
    nodes: List[Node]
    footprint: List[XY]
    footprint_holes: List[List[XY]]
    #: Every outer ring of the envelope, largest first. ``footprint`` is the
    #: first of these; the rest are the detached structures on the same sheet.
    #: ``footprint_holes`` are the holes in any of them.
    footprint_parts: List[List[XY]] = field(default_factory=list)
    stats: Dict[str, object] = field(default_factory=dict)


def _poly_xy(poly) -> List[XY]:
    return [(round(x, 4), round(y, 4)) for x, y in poly.exterior.coords[:-1]]


def envelope_of(drawing: CadDrawing):
    """The building outline the drawing states, if it states one.

    A footprint layer is the drafter's own answer to "where does the building
    stop", and it includes the parts that walls do not enclose — the covered
    porch, the deck, the carport. Deriving the envelope from the rooms instead
    silently drops all of them, because a porch has posts rather than walls.
    Returns ``None`` when the drawing has no footprint layer, in which case
    the envelope is derived from the rooms and walls as before.
    """
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    polys = []
    for p in drawing.by_role(C.FOOTPRINT):
        if len(p.points) < 3:
            continue
        try:
            poly = Polygon(p.points)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if poly.area >= 1.0:
                polys.append(poly)
        except Exception:
            continue
    if not polys:
        return None
    return unary_union(polys)


def _grown(bounds: Tuple[float, float, float, float], pad: float
           ) -> Tuple[float, float, float, float]:
    x0, y0, x1, y1 = bounds
    return (x0 - pad, y0 - pad, x1 + pad, y1 + pad)


def extract(walls: Sequence[Wall], drawing: Optional[CadDrawing] = None, *,
            min_area: float = MIN_ROOM_AREA,
            max_area: float = MAX_ROOM_AREA,
            envelope=None,
            groups: Optional[Dict[str, str]] = None) -> RoomResult:
    """Find rooms as the bounded faces of the wall-centreline graph.

    ``groups`` maps a wall id to the connected wall group (structure) it is
    in. It lets the recovery of unclosed rooms tell a room from the gap
    between two buildings; without it every wall is taken as one group.
    """
    from shapely.geometry import LineString, MultiPolygon, Point, Polygon
    from shapely.ops import polygonize, unary_union

    t0 = time.perf_counter()
    nodes = build_nodes(walls)

    lines = [LineString([w.start, w.end]) for w in walls if w.length > 1e-9]
    lines += [LineString(link) for link in _junction_links(nodes, walls)]
    lines += [LineString(link) for link in _slit_links(nodes, walls)]
    if not lines:
        return RoomResult(rooms=[], nodes=nodes, footprint=[], footprint_holes=[],
                          stats={"faces": 0, "seconds": 0.0})

    # Noded on a 10 micron grid. Exact floating-point noding misses a wall end
    # that lies on another wall to fifteen digits but not sixteen, which is
    # the ordinary case on any plan drawn off the axes; the grid is far below
    # anything a drawing can mean.
    # ``shapely.ops.unary_union`` takes no grid size in shapely 2.x — the call
    # raised TypeError and this silently fell back to exact noding — so the
    # grid is applied through ``shapely.union_all``.
    try:
        from shapely import union_all
        noded = union_all(lines, grid_size=1e-5)
    except (ImportError, TypeError):  # shapely < 2.0
        noded = unary_union(lines)
    faces = [f for f in polygonize(noded) if f.is_valid and not f.is_empty]
    solids = wall_solids(walls, grow=0.004)

    labels = gather_room_labels(drawing) if drawing is not None else []

    rooms: List[Room] = []
    spaces: List[Room] = []
    said = SP.Evidence(drawing) if drawing is not None else None
    dropped_small = dropped_large = slivers = 0
    n = 0

    def set_aside(poly) -> bool:
        """Take a lift, a duct or a court out of the rooms, if it is one."""
        finding = said.about(poly, room_type_of) if said is not None else None
        if finding is None:
            return False
        spaces.append(_make_space("sp%d" % (len(spaces) + 1), poly, finding))
        return True

    try:
        from shapely import clip_by_rect
    except ImportError:          # shapely < 2.0
        clip_by_rect = None
    for face in faces:
        if face.area < min_area * 0.5:
            dropped_small += 1
            continue
        if solids is None:
            interior = face
        else:
            # Only the walls around this face can cut it; subtracting the
            # whole building's wall solid from every face was most of this
            # stage on a large plan.
            try:
                local = solids if clip_by_rect is None else clip_by_rect(
                    solids, *_grown(face.bounds, 0.01))
                interior = face.difference(local)
            except Exception:    # a clipped solid can be invalid; use it whole
                interior = face.difference(solids)
        parts = _as_polygons(interior)
        if not parts:
            dropped_small += 1
            continue
        for part in parts:
            if part.area < min_area:
                dropped_small += 1
                continue
            if part.buffer(-SLIVER_HALF).is_empty:
                slivers += 1
                continue
            if set_aside(part):
                continue
            if part.area > max_area and not _is_a_large_room(part, faces, labels):
                dropped_large += 1
                continue
            x0, y0, x1, y1 = part.bounds
            nearby = [t for t in labels
                      if x0 <= t.point[0] <= x1 and y0 <= t.point[1] <= y1]
            inset = part.buffer(-LABEL_INSET) if nearby else None
            inside = [t for t in nearby if inset.covers(Point(*t.point))]
            pieces = _split_open_plan(part, inside)
            for piece, text in pieces:
                n += 1
                rooms.append(_make_room("r%d" % n, piece, text,
                                        open_plan=len(pieces) > 1))

    recovered = _recover_bounded(rooms + spaces, solids, labels, start_index=n,
                                 max_area=max_area, walls=walls, groups=groups,
                                 set_aside=set_aside)
    rooms.extend(recovered)
    n += len(recovered)

    outside, unenclosed = _envelope_spaces(envelope, rooms + spaces, solids, labels,
                                           start_index=n)
    rooms.extend(outside)
    railed = _railed_spaces(drawing, walls, rooms + spaces, solids, labels,
                            start_index=n + len(outside))
    rooms.extend(railed)

    if envelope is not None:
        footprint, holes, parts = _rings_of(_less_courts(envelope, spaces))
    else:
        footprint, holes, parts = _footprint(rooms, solids, spaces)
    _settle_halls(rooms)
    _attach_walls(rooms, walls)
    # Apart, so that no room names a lift shaft among its neighbours.
    _attach_walls(spaces, walls)
    for sp in spaces:
        sp.neighbour_ids = []

    return RoomResult(
        # The spaces travel with the rooms until each is handed to the structure
        # whose walls enclose it, which is where they part (structure.distribute).
        rooms=rooms + spaces, nodes=nodes, footprint=footprint, footprint_holes=holes,
        footprint_parts=parts,
        stats={
            "faces": len(faces),
            "rooms": len(rooms),
            "dropped_small": dropped_small,
            "dropped_large": dropped_large,
            "labels": len(labels),
            "named": sum(1 for r in rooms if r.label),
            "exterior_spaces": len(outside) + len(railed),
            "shafts": sum(1 for sp in spaces if sp.room_type == SP.SHAFT),
            "courtyards": sum(1 for sp in spaces if sp.room_type == SP.COURTYARD),
            "slivers": slivers,
            "recovered": len(recovered),
            "recovered_m2": round(sum(r.area for r in recovered), 2),
            "recovered_open_m": round(sum(r.open_length for r in recovered), 2),
            "unenclosed_envelope_m2": round(unenclosed, 2),
            "seconds": round(time.perf_counter() - t0, 3),
        })


#: Share of a candidate's boundary a wall group must supply to count as one
#: of the things bounding it.
GROUP_SHARE = 0.15


#: Names of spaces that run to thousands of square metres. Beside
#: ``ROOM_TYPES`` and not in it: these say that a big space is indoors, not how
#: to divide one.
_LARGE_NAMES = re.compile(
    r"\b(PARKING|CAR\s*PARK|STILTS?|PODIUM|BASEMENT|WAREHOUSE|GODOWN|WORKSHOP|FACTORY"
    r"|SHOWROOM|SHOPS?|SUPERMARKET|AUDITORIUM|BALLROOM|BANQUET|GYM(?:NASIUM)?|CLASSROOM"
    r"|RESTAURANT|CAFETERIA|CANTEEN|FOOD\s+COURT|WARD|ATRIUM|EXHIBITION|PLANT)\b", re.I)


def _is_a_large_room(poly, faces, labels: Sequence[Label]) -> bool:
    """Whether a face beyond :data:`MAX_ROOM_AREA` is a room after all.

    The limit catches the ground inside a compound wall. That ground has the
    building standing in it, and no room name written on it. A long corridor, a
    warehouse or a car park is as large and has one or the other.
    """
    from shapely.geometry import Point
    if any((room_type_of(t.text)[0] != "unknown" or _LARGE_NAMES.search(clean_label(t.text)))
           and poly.contains(Point(*t.point)) for t in labels):
        return True
    if not poly.interiors:
        return True
    from shapely.geometry import Polygon
    holes = [Polygon(h) for h in poly.interiors]
    return not any(h.contains(f.representative_point()) for h in holes for f in faces)


def _make_space(sid: str, poly, finding: "SP.Finding") -> Room:
    """A shaft or a court, kept as the record a room is but not as a room."""
    return Room(
        id=sid, polygon=_poly_xy(poly), area=round(poly.area, 4),
        centroid=(round(poly.centroid.x, 4), round(poly.centroid.y, 4)),
        holes=[[(round(x, 4), round(y, 4)) for x, y in ring.coords[:-1]]
               for ring in poly.interiors],
        label=clean_label(finding.label) if finding.label else None,
        label_confidence=0.95 if finding.label else 0.0,
        room_type=finding.kind, is_exterior=finding.kind == SP.COURTYARD,
        source_ids=list(finding.source_ids),
    )


def _less_courts(geom, spaces: Sequence[Room]):
    """A building's outline with its open courts cut out of it."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    courts = [Polygon(sp.polygon).buffer(0) for sp in spaces if sp.room_type == SP.COURTYARD]
    return geom.difference(unary_union(courts)) if courts else geom


def _roomed_groups(rooms: Sequence[Room], walls: Sequence[Wall],
                   groups: Optional[Dict[str, str]]) -> Dict[str, object]:
    """The wall solids of every wall group that already encloses a room.

    Such a group is a building in its own right. Space bounded by two of them
    is what lies *between* buildings — an alley, a setback — however walled-in
    it looks from the middle.
    """
    if not groups:
        return {}
    from shapely.geometry import Polygon
    by_group: Dict[str, List[Wall]] = {}
    for w in walls:
        key = groups.get(w.id)
        if key is not None:
            by_group.setdefault(key, []).append(w)
    if len(by_group) < 2:
        return {}
    polys = []
    for r in rooms:
        try:
            polys.append(Polygon(r.polygon).buffer(0.08))
        except Exception:
            continue
    out: Dict[str, object] = {}
    for key, members in by_group.items():
        solid = wall_solids(members, grow=0.004)
        if solid is None:
            continue
        if any(p.intersects(solid) for p in polys):
            out[key] = solid.buffer(0.06)
    return out


def _recover_bounded(rooms: Sequence[Room], solids, labels: Sequence[Label], *,
                     start_index: int, max_area: float,
                     walls: Sequence[Wall] = (),
                     groups: Optional[Dict[str, str]] = None,
                     set_aside=None) -> List[Room]:
    """Rooms the walls bound without the wall graph closing around them.

    See "Rooms the walls bound but do not close" in the module docstring. The
    wall mass (solids plus the rooms already found) is closed morphologically
    — grown by half ``OPEN_SPAN`` and shrunk back, with square joins so wall
    faces stay where they are — which bridges every break up to ``OPEN_SPAN``
    wide. What lies inside that and is neither wall nor room is space the
    walls surround.

    Each piece keeps its exact shape: its edges are the wall faces themselves,
    and across a break, the straight line between the two wall ends.
    """
    if solids is None:
        return []
    from shapely.geometry import Point, Polygon
    from shapely.ops import unary_union

    taken = [solids]
    for r in rooms:
        try:
            taken.append(Polygon(r.polygon, r.holes).buffer(0))
        except Exception:
            continue
    try:
        mass = unary_union(taken)
        half = OPEN_SPAN / 2.0
        closed = mass.buffer(half, join_style=2).buffer(-half, join_style=2)
        shells = [Polygon(p.exterior) for p in _as_polygons(closed)]
        if not shells:
            return []
        leftover = unary_union(shells).difference(mass)
        # Wall faces, with a little slack for junctions that do not quite meet.
        faces = solids.buffer(0.06)
        buildings = _roomed_groups(rooms, walls, groups)
    except Exception:       # degenerate wall geometry: recover nothing
        return []

    out: List[Room] = []
    n = start_index
    for raw in _as_polygons(leftover):
        if raw.area < MIN_RECOVERED_AREA or raw.area > max_area:
            continue
        # The difference of two unions leaves hairline spikes and repeated
        # points along shared wall faces; a millimetre in and out removes
        # them, so the ring is still valid once rounded into the model. Square
        # joins, so the corners stay corners.
        cleaned = _as_polygons(raw.buffer(-0.001, join_style=2)
                               .buffer(0.001, join_style=2).simplify(OUTLINE_TOL))
        if not cleaned:
            continue
        part = max(cleaned, key=lambda p: p.area)
        if not part.is_valid or part.area < MIN_RECOVERED_AREA:
            continue
        # Something a person could stand in, not a sliver along a wall: it
        # must survive being shrunk by a forearm's length.
        core = part.buffer(-0.3)
        if core.is_empty or core.area < 0.25 * part.area:
            continue
        ring = part.exterior
        if ring.length <= 1e-9:
            continue
        walled = ring.intersection(faces).length
        enclosure = walled / ring.length
        if enclosure < MIN_ENCLOSURE:
            continue
        # Bounded by two buildings: the space between them, not a room.
        if sum(1 for band in buildings.values()
               if ring.intersection(band).length >= GROUP_SHARE * ring.length) >= 2:
            continue
        open_length = max(0.0, ring.length - walled)
        if set_aside is not None and set_aside(part):
            continue

        x0, y0, x1, y1 = part.bounds
        nearby = [t for t in labels
                  if x0 <= t.point[0] <= x1 and y0 <= t.point[1] <= y1]
        inset = part.buffer(-LABEL_INSET) if nearby else None
        inside = [t for t in nearby if inset.covers(Point(*t.point))]
        pieces = _split_open_plan(part, inside)
        for piece, text in pieces:
            n += 1
            room = _make_room("r%d" % n, piece, text, open_plan=len(pieces) > 1)
            room.enclosure = round(min(1.0, enclosure), 4)
            # A break of a few centimetres is the slack in the test above,
            # not an opening anyone drew.
            room.open_length = round(open_length, 3) if open_length >= 0.3 else 0.0
            out.append(room)
    return out


def _envelope_spaces(envelope, rooms: Sequence[Room], solids,
                     labels: Sequence[Label], *, start_index: int
                     ) -> Tuple[List[Room], float]:
    """Parts of the stated envelope that no wall encloses.

    Two quite different things land here and they must not be confused. A
    covered porch or a deck genuinely has no walls — posts and a roof are the
    whole construction — and the drawing says so by naming it. Anything else
    is a hole in the reconstruction: an envelope area the walls failed to
    close. The first becomes an exterior room; the second is measured and
    returned so validation can report it rather than quietly absorb it.
    """
    if envelope is None:
        return [], 0.0
    from shapely.geometry import Point, Polygon
    from shapely.ops import unary_union

    taken = []
    for r in rooms:
        try:
            taken.append(Polygon(r.polygon, r.holes))
        except Exception:
            continue
    if solids is not None:
        taken.append(solids)
    try:
        leftover = envelope.difference(unary_union(taken)) if taken else envelope
    except Exception:
        return [], 0.0

    out: List[Room] = []
    unenclosed = 0.0
    n = start_index
    for part in _as_polygons(leftover):
        # A long thin remainder is the gap between a wall solid and the
        # footprint line, not a space.
        if part.area < MIN_ROOM_AREA * 2 or \
                part.area / max(part.length, 1e-9) < 0.18:
            continue
        inside = [t for t in labels if part.covers(Point(*t.point))]
        exterior = [t for t in inside
                    if room_type_of(t.text)[0] in EXTERIOR_TYPES]
        if not exterior:
            unenclosed += part.area
            continue
        n += 1
        room = _make_room("r%d" % n, part, exterior[0], open_plan=False)
        room.is_exterior = True
        out.append(room)
    return out, unenclosed


#: Largest balcony or terrace taken from its railing, in square metres.
MAX_RAILED_AREA = 80.0
#: Two lines this close together are one railing or parapet, in metres.
RAIL_THICKNESS = 0.35


def _railed_spaces(drawing: CadDrawing, walls: Sequence[Wall], rooms: Sequence[Room], solids,
                   labels: Sequence[Label], *, start_index: int) -> List[Room]:
    """Balconies and terraces with a railing round them instead of a wall.

    A balcony stands out from the wall, and what goes round it is on a layer of
    railings or parapets, which is no wall. Its name says that somebody goes out
    there: the space round the name that the building and those lines close off is
    an outdoor room. A name with nothing closed round it is left alone.
    """
    from shapely.geometry import LineString, Point, Polygon
    from shapely.ops import polygonize, unary_union
    if solids is None:
        return []
    taken = unary_union([solids] + [Polygon(r.polygon).buffer(0) for r in rooms])
    names = [t for t in labels if room_type_of(t.text)[0] in EXTERIOR_TYPES
             and not taken.covers(Point(*t.point))]
    if not names:
        return []
    built = {i for w in walls for i in w.source_ids}
    far = math.sqrt(MAX_RAILED_AREA)
    near = unary_union([Point(*t.point).buffer(far) for t in names])
    lines = []
    for p in drawing.prims:
        if p.role not in (C.RAILING, C.UNKNOWN) or p.id in built:
            continue
        for a, b in p.segments:
            length = math.dist(a, b)
            if length < 1e-6 or not near.intersects(LineString([a, b])):
                continue
            # Run on a little, over the crack where it was drawn up to the wall.
            u = ((b[0] - a[0]) * 0.03 / length, (b[1] - a[1]) * 0.03 / length)
            lines.append(LineString([(a[0] - u[0], a[1] - u[1]), (b[0] + u[0], b[1] + u[1])]))
    if not lines:
        return []
    faces = [f for f in polygonize(unary_union(lines + [taken.boundary]))
             if not taken.contains(f.representative_point())]
    out: List[Room] = []
    for t in names:
        face = next((f for f in faces if f.contains(Point(*t.point))), None)
        if face is None or not MIN_ROOM_AREA <= face.area <= MAX_RAILED_AREA or \
                face.exterior.intersection(taken.buffer(0.01)).length < 0.5 or \
                any(Polygon(r.polygon).intersects(face.representative_point()) for r in out):
            continue
        # With the railing itself, when it is drawn with both its sides.
        reach = face.buffer(RAIL_THICKNESS, join_style=2)
        whole = unary_union([face] + [f for f in faces if f is not face and reach.covers(f)
                                      and f.area < RAIL_THICKNESS * f.length / 2.0])
        whole = max(_as_polygons(whole.buffer(1e-3, join_style=2).buffer(-1e-3, join_style=2)),
                    key=lambda q: q.area)
        room = _make_room("r%d" % (start_index + len(out) + 1),
                          Polygon(whole.exterior).simplify(OUTLINE_TOL), t, open_plan=False)
        room.is_exterior = True
        out.append(room)
    return out


def _rings_of(geom) -> Tuple[List[XY], List[List[XY]], List[List[XY]]]:
    """Exterior ring, holes, and every part's ring, largest part first."""
    from shapely.geometry import Polygon
    polys = sorted(_as_polygons(geom), key=lambda p: -p.area)
    if not polys:
        return [], [], []
    parts = [p.simplify(OUTLINE_TOL, preserve_topology=True) for p in polys
             if p.area > MIN_ROOM_AREA]
    if not parts:
        parts = [polys[0].simplify(OUTLINE_TOL, preserve_topology=True)]
    holes = [[(round(x, 4), round(y, 4)) for x, y in ring.coords[:-1]]
             for part in parts for ring in part.interiors if Polygon(ring).area > 0.5]
    return _poly_xy(parts[0]), holes, [_poly_xy(p) for p in parts]


def _as_polygons(geom) -> List:
    from shapely.geometry import MultiPolygon, Polygon
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return list(geom.geoms)
    return [g for g in getattr(geom, "geoms", []) if isinstance(g, Polygon)]


def _split_open_plan(poly, labels: Sequence[Label]) -> List[Tuple[object, Optional[Label]]]:
    """Partition one face between the several rooms named inside it.

    Only reached for open-plan space — a face with two or more room names and
    no wall between them. The partition is the Voronoi diagram of the label
    points clipped to the face, which is a deterministic reading of "this half
    is the dining room", and every part is flagged ``open_plan`` so no
    consumer mistakes the boundary for a wall.
    """
    # A lift drawn in the lobby with no wall round it is not part of the lobby.
    labels = [t for t in labels if SP.kind_of_name(t.text) is None]
    named = [t for t in labels if room_type_of(t.text)[0] != "unknown"]
    if len(named) >= 2 and len({_repeat_key(t) for t in named}) == 1:
        # One name lettered along one corridor.
        return [(poly, named[0])]
    if len(named) >= 2:
        labels = named
    elif len(named) == 1:
        # One recognised room name and some unrecognised strings: the
        # recognised one names the whole space. Splitting on a string the
        # vocabulary does not know would invent a room out of a stray word.
        return [(poly, named[0])]
    if len(labels) <= 1:
        return [(poly, labels[0] if labels else None)]
    from shapely.geometry import Point
    from shapely.ops import voronoi_diagram
    from shapely.geometry import MultiPoint
    try:
        cells = voronoi_diagram(MultiPoint([Point(*t.point) for t in labels]),
                                envelope=poly, tolerance=0.0)
    except Exception:
        return [(poly, labels[0])]
    # A cell is convex and the space is not, so a cell can reach round a wall
    # and take a corner of the space on the far side of it. The part holding
    # the label is the room; the corner is more of whichever room it opens to.
    owned: List[list] = []
    strays: List[object] = []
    free = list(labels)
    for cell in cells.geoms:
        for part in _as_polygons(cell.intersection(poly)):
            mine = next((t for t in free if part.covers(Point(*t.point))), None)
            if mine is None or part.area < MIN_ROOM_AREA:
                strays.append(part)
                continue
            free.remove(mine)
            owned.append([part, mine])
    if not owned:
        return [(poly, labels[0])]
    _give_strays_away(strays, owned)
    _join_repeats(owned)
    return [(part, label) for part, label in owned]


def _repeat_key(label: Label) -> str:
    """The same for two labels that are one name written twice, or else unique."""
    text = clean_label(label.text)
    return text.upper() if room_type_of(text)[0] == "circulation" else label.id


def _join_repeats(owned: List[list]) -> None:
    """Make one part of those that carry one circulation name and touch."""
    k = 0
    while k < len(owned):
        part, label = owned[k]
        for j in range(k + 1, len(owned)):
            other, name = owned[j]
            if _repeat_key(name) != _repeat_key(label) or \
                    part.buffer(0.001).intersection(other.boundary).length < STRAY_CONTACT:
                continue
            # Square joins: round ones wear the corners off a little at each turn,
            # until two parts no longer meet.
            whole = _as_polygons(part.buffer(1e-5, join_style=2).union(
                other.buffer(1e-5, join_style=2)).buffer(-1e-5, join_style=2))
            if len(whole) == 1:
                owned[k][0] = whole[0].simplify(1e-6)
                owned.pop(j)
                break
        else:
            k += 1


#: Two parts of one open space share a boundary at least this long, in metres:
#: narrower than any way through, so that only touching at a corner is ruled
#: out.
STRAY_CONTACT = 0.1


def _give_strays_away(strays: List[object], owned: List[list]) -> None:
    """Join each unnamed part to the named one it shares the most edge with.

    Repeated, because a part may touch a named room only through another part.
    Each was cut from one connected space, so in the end every one is taken;
    the exception is a sliver touching at a point, which is left out as floor
    too small to be a room always was.
    """
    pending = list(strays)
    while pending:
        best = None
        for i, part in enumerate(pending):
            for j, (room, _label) in enumerate(owned):
                contact = part.buffer(0.001).intersection(room.boundary).length
                if contact >= STRAY_CONTACT and (best is None or contact > best[0]):
                    best = (contact, i, j)
        if best is None:
            return
        _contact, i, j = best
        # Closed by a hair, so parts meeting along a cut fuse exactly.
        joined = owned[j][0].buffer(1e-6).union(pending.pop(i).buffer(1e-6)).buffer(-1e-6)
        whole = _as_polygons(joined)
        if len(whole) == 1:
            owned[j][0] = whole[0]


def _make_room(rid: str, poly, label: Optional[Label], *, open_plan: bool) -> Room:
    text = clean_label(label.text) if label is not None else None
    rtype, conf = room_type_of(text or "")
    holes = [[(round(x, 4), round(y, 4)) for x, y in ring.coords[:-1]]
             for ring in poly.interiors]
    return Room(
        id=rid, polygon=_poly_xy(poly), area=round(poly.area, 4),
        centroid=(round(poly.centroid.x, 4), round(poly.centroid.y, 4)),
        holes=holes, label=text, label_confidence=conf if text else 0.0,
        room_type=rtype, is_exterior=rtype in EXTERIOR_TYPES,
        open_plan=open_plan,
        source_ids=[label.id] if label is not None else [],
    )


def _footprint(rooms: Sequence[Room], solids, spaces: Sequence[Room] = ()
               ) -> Tuple[List[XY], List[List[XY]], List[List[XY]]]:
    """The building outline: the rooms plus the walls around them.

    Derived rather than taken from a bounding box, so an L-shaped plan with a
    garage wing and a porch comes out L-shaped with a garage wing and a porch.

    ``spaces`` are its shafts and courts. A shaft is floored like the rooms
    round it. A court is a hole, and besides a court only a gap as large as a
    room is one: a hollow in the wall is under the floor finish, not a pit.
    """
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    parts = []
    for r in list(rooms) + [sp for sp in spaces if sp.room_type != SP.COURTYARD]:
        try:
            # buffer(0): a ring rounded to tenths of a millimetre can touch
            # itself, and one invalid room must not cost the whole footprint.
            parts.append(Polygon(r.polygon, r.holes).buffer(0))
        except Exception:
            continue
    if solids is not None:
        parts.append(solids)
    if not parts:
        return [], [], []
    # Closed over the cavities of its walls, which open to the air at a jamb.
    union = unary_union(parts).buffer(SLIVER_HALF, join_style=2).buffer(-SLIVER_HALF, join_style=2)
    courts = [Polygon(sp.polygon).representative_point() for sp in spaces
              if sp.room_type == SP.COURTYARD]
    hollow = [h for p in _as_polygons(union) for h in map(Polygon, p.interiors)
              if (h.area < MIN_ROOM_AREA or h.buffer(-SLIVER_HALF).is_empty)
              and not any(h.contains(c) for c in courts)]
    if hollow:
        union = unary_union([union] + [h.buffer(1e-6) for h in hollow])
    return _rings_of(union)


#: A hall is a living room when it is at least this big, in square metres, and
#: this wide, in metres: wider than anything built only to be walked through.
LIVING_HALL_AREA, LIVING_HALL_WIDTH = 10.0, 2.4


def _settle_halls(rooms: Sequence[Room]) -> None:
    """Call a ``HALL`` the living room where the drawing names no other.

    On an American plan a hall is a corridor; on an Indian one it is where the
    family sits, and the corridor is a ``PASSAGE``. The drawing says which: a
    home with a bedroom and a kitchen but no living room anywhere on the sheet,
    and a hall far too large to be a way through, means the second.
    """
    from shapely.geometry import Polygon
    kinds = {r.room_type for r in rooms}
    if "living" in kinds or not {"bedroom", "kitchen"} <= kinds:
        return
    for r in rooms:
        if r.area < LIVING_HALL_AREA or not re.fullmatch(
                r"(MAIN )?HALL( ?-?\d+)?", clean_label(r.label or "").upper()):
            continue
        if not Polygon(r.polygon, r.holes).buffer(-LIVING_HALL_WIDTH / 2.0).is_empty:
            r.room_type, r.label_confidence = "living", min(r.label_confidence, 0.7)


def _attach_walls(rooms: Sequence[Room], walls: Sequence[Wall]) -> None:
    """Record which walls bound each room, and which rooms neighbour each other."""
    from shapely.geometry import LineString, Polygon
    polys = {}
    for r in rooms:
        try:
            polys[r.id] = Polygon(r.polygon, r.holes)
        except Exception:
            continue
    # Indexed: every wall against every room is 89,000 distance computations
    # on a large site plan, and the answer only ever involves the handful of
    # rooms the wall actually runs past.
    ids = [r.id for r in rooms if r.id in polys]
    shapes = [polys[i] for i in ids]
    tree = None
    if shapes:
        try:
            from shapely.strtree import STRtree
            tree = STRtree(shapes)
        except Exception:
            tree = None
    by_id = {r.id: r for r in rooms}

    for w in walls:
        if w.length < 1e-9:
            continue
        line = LineString([w.start, w.end])
        reach = w.thickness / 2.0 + 0.06
        if tree is not None:
            near = [by_id[ids[int(k)]] for k in tree.query(line.buffer(reach))]
        else:
            near = [r for r in rooms if r.id in polys]
        touching = [r for r in near if polys[r.id].distance(line) <= reach]
        for r in touching:
            r.boundary_wall_ids.append(w.id)
        for i, a in enumerate(touching):
            for b in touching[i + 1:]:
                if b.id not in a.neighbour_ids:
                    a.neighbour_ids.append(b.id)
                if a.id not in b.neighbour_ids:
                    b.neighbour_ids.append(a.id)
    for r in rooms:
        r.boundary_wall_ids = sorted(set(r.boundary_wall_ids))
