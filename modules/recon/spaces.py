"""
ArchX3D — Enclosed spaces that are not rooms
============================================
A lift shaft, a duct and a courtyard are closed by walls exactly as a room is,
so the wall graph finds them as rooms. Nobody lives in them: a lift counted as
a room is furnished and priced as one, and a court with a floor over it is a
light well with the light shut out.

Only on evidence
----------------
Geometry cannot tell them apart. A lift is as big as a WC, a duct as big as a
broom cupboard, and a court is a room with no roof, which a plan does not draw.
So a space is taken out of the rooms only when the drawing says what it is: a
name written in it, a lift symbol, or line work on a layer of that name. The
two mistakes are not equal, either. A shaft left among the rooms is a wrong
label. A room taken for a court has no floor.

Names are matched whole, never by a word in them. ``LIFT LOBBY`` is where one
waits for a lift, ``DUCT ROOM`` is a room, and ``FORECOURT``, ``FOOD COURT`` and
``TENNIS COURT`` are none of them a court between the walls of a house.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

XY = Tuple[float, float]

SHAFT = "shaft"
COURTYARD = "courtyard"
KINDS = (SHAFT, COURTYARD)

#: The words that name a shaft, and those that may stand beside one without
#: making it something else.
_SHAFT_NAMES = frozenset({
    "LIFT", "LIFTS", "ELEVATOR", "ELEVATORS", "ELEV", "HOISTWAY", "DUMBWAITER",
    "SHAFT", "SHAFTS", "DUCT", "DUCTS", "CHASE", "RISER", "RISERS", "CHUTE",
    "LIFTSHAFT", "ASCENSOR", "ASCENSEUR", "AUFZUG", "SCHACHT", "AUFZUGSSCHACHT",
})
_SHAFT_WORDS = _SHAFT_NAMES | frozenset({
    "PASSENGER", "SERVICE", "SERVICES", "GOODS", "FREIGHT", "FIRE", "FIREMAN", "FIREMANS",
    "STRETCHER", "HOSPITAL", "BED", "CAR", "WELL", "PLUMBING", "PLBG", "PIPE", "PIPES",
    "SANITARY", "TOILET", "KITCHEN", "ELECTRICAL", "ELECTRIC", "ELEC", "ELE", "ELECT",
    "AC", "HVAC", "VENT", "VENTILATION", "AIR", "FRESH", "EXHAUST", "SMOKE", "WATER",
    "GAS", "GARBAGE", "REFUSE", "TRASH", "MEP", "OTS", "NO", "NOS", "PERSONS", "PERSON",
    "PAX", "SIZE",
})

_COURT = re.compile(
    r"\b(?:(?:(?:INNER|INTERNAL|INTERIOR|CENTRAL|CENTER|CENTRE|OPEN|LANDSCAPED|PAVED)\s+)*"
    r"(?:COURTYARD|COURT\s+YARD)(?:\s+\d+)?"
    r"|(?:INNER|INTERNAL|INTERIOR|CENTRAL|OPEN)\s+COURT(?:\s+\d+)?"
    r"|(?:OPEN\s+)?(?:LIGHT\s*WELL|AIR\s*WELL|LIGHT\s+COURT)(?:\s+\d+)?"
    r"|(?:CUTOUT\s+)?OPEN\s+TO\s+SKY|OTS|INNENHOF|LICHTHOF)\b")

#: A shaft holds one lift, or a riser. More floor than this to each name
#: written in it is a hall with a lift in it, in m^2.
SHAFT_MAX = 9.0

#: Names of layers and blocks that hold lifts and shafts. Not ducts: a layer of
#: those is the ventilation, and runs through every room.
_SYMBOL = re.compile(r"(?<![A-Z])(?:LIFTS?|ELEV|ELEVATORS?|EVTR|SHAFTS?|HOISTWAY|ASCENSOR"
                     r"|ASCENSEUR|AUFZUG)(?![A-Z])")


@dataclass
class Finding:
    """What a space is, and what says so."""

    kind: str
    label: Optional[str]
    evidence: str
    source_ids: List[str]


def _words(text: str) -> str:
    """Upper case, initials closed up (``O.T.S.``), punctuation to spaces."""
    s = re.sub(r"\b((?:[A-Z]\s*[./]\s*)+[A-Z])\b\.?",
               lambda m: re.sub(r"[^A-Z]", "", m.group(1)), text.upper())
    return re.sub(r"[^A-Z0-9]+", " ", s.replace("'", "")).strip()


def kind_of_name(text: str) -> Optional[str]:
    """``shaft``, ``courtyard`` or ``None`` for a name read off the drawing."""
    s = _words(text)
    if not s:
        return None
    words = s.split()
    if any(w in _SHAFT_NAMES for w in words):
        spare = [w for w in words if w not in _SHAFT_WORDS and not
                 re.fullmatch(r"[A-Z]|\d+(?:X\d+)*(?:MM|M|KG)?|[A-Z]?\d+[A-Z]?", w)]
        return SHAFT if not spare else None
    # Two of these together are still a court: COURTYARD / OPEN TO SKY.
    rest = _COURT.sub(" ", s)
    return COURTYARD if rest != s and not rest.strip() else None


class Evidence:
    """The lift symbols, shaft layers and crossed boxes of one drawing."""

    def __init__(self, drawing) -> None:
        from . import classify as C
        self.names = [t for t in drawing.labels if t.text]
        quiet = {C.WALL, C.DOOR, C.WINDOW, C.DIMENSION, C.GRID, C.TITLE_BLOCK, C.ANNOTATION}
        self.symbols = [
            (i.id, "block %s" % i.name, i.extents) for i in drawing.inserts
            if i.extents and _SYMBOL.search(i.name.upper().replace("_", " "))]
        self.symbols += [
            (p.id, "layer %s" % p.layer, _box(p.points)) for p in drawing.prims
            if p.role not in quiet and len(p.points) >= 2 and p.closed
            and _SYMBOL.search(p.layer.upper().replace("_", " "))]
        self.strokes = [p for p in drawing.prims
                        if p.role not in quiet and len(p.points) == 2 and not p.closed]
        self._tree = None

    def about(self, poly, room_type_of) -> Optional[Finding]:
        """What the drawing says about one enclosed space, if anything."""
        from shapely.geometry import Point, box
        x0, y0, x1, y1 = poly.bounds
        inside = [t for t in self.names if x0 <= t.point[0] <= x1 and y0 <= t.point[1] <= y1
                  and poly.contains(Point(*t.point))]
        kinds = [(kind_of_name(t.text), t) for t in inside]
        # Another name in the same space is somewhere a person goes: the lift
        # is then a thing in that room, drawn without walls of its own.
        if any(k is None and room_type_of(t.text)[0] != "unknown" for k, t in kinds):
            return None
        shafts = [t for k, t in kinds if k == SHAFT]
        if shafts:
            if poly.area > SHAFT_MAX * len(shafts):
                return None
            return Finding(SHAFT, shafts[0].text, "named %r" % shafts[0].text,
                           [t.id for t in shafts])
        courts = [t for k, t in kinds if k == COURTYARD]
        if courts:
            return Finding(COURTYARD, courts[0].text, "named %r" % courts[0].text,
                           [t.id for t in courts])
        if poly.area > SHAFT_MAX:
            return None
        for sid, what, (a, b, c, d) in self.symbols:
            if box(a, b, c, d).intersection(poly).area > 0.4 * poly.area:
                return Finding(SHAFT, None, what, [sid])
        crossed = self._crossed(poly)
        if crossed:
            return Finding(SHAFT, None, "crossed from corner to corner", crossed)
        return None

    def _crossed(self, poly) -> Optional[List[str]]:
        """The two diagonals drawn across a void, as every drafter marks one."""
        from shapely.geometry import LineString
        if not self.strokes:
            return None
        if self._tree is None:
            from shapely.strtree import STRtree
            self._tree = STRtree([LineString(p.points) for p in self.strokes])
        ring = list(poly.minimum_rotated_rectangle.exterior.coords)
        span = 0.8 * LineString([ring[0], ring[2]]).length
        near = poly.buffer(0.05)
        long_ = []
        for k in self._tree.query(poly):
            p = self.strokes[int(k)]
            line = LineString(p.points)
            if line.length >= span and near.covers(line):
                long_.append((p.id, line))
        for i, (ia, a) in enumerate(long_):
            for ib, b in long_[i + 1:]:
                cross = a.intersection(b)
                if cross.geom_type == "Point" and \
                        0.35 <= a.project(cross, normalized=True) <= 0.65:
                    return [ia, ib]
        return None


def _box(points: Sequence[XY]) -> Tuple[float, float, float, float]:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)
