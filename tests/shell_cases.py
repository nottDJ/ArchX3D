"""Buildings made by hand, for testing what is built round and through a plan.

A storey is given as a little map, one letter a cell::

    storey(["aab",
            "a.b"], cell=4.0)

Cells with one letter are one room; ``.`` is outdoors; ``c`` in ``kinds`` can be
a courtyard, a shaft, a balcony. Walls stand on the lines between different
letters, and nowhere on the outdoor side of a balcony. It is worked out here with
shapely, which the builder does not have, so the two are independent.
"""

from __future__ import annotations

import copy
import math
from typing import Dict, List, Optional, Sequence, Tuple

from shapely.geometry import LineString, box
from shapely.ops import linemerge, unary_union

THICK = 0.2

SPACES = ("courtyard", "shaft")
OUTDOORS = ("balcony", "terrace", "porch")


def _ring(line) -> List[List[float]]:
    return [[round(x, 6), round(y, 6)] for x, y in list(line.simplify(1e-9).coords)[:-1]]


def storey(rows: Sequence[str], kinds: Optional[Dict[str, object]] = None, *,
           cell: float = 4.0, level_id: str = "b1.l0", index: int = 0, height: float = 3.0,
           origin: Tuple[float, float] = (0.0, 0.0), placement=(0.0, 0.0),
           doors: Sequence[str] = (), windows: Sequence[str] = (),
           gaps: Sequence[str] = ()) -> dict:
    """One storey. ``kinds`` gives a letter's room type, or ``(type, label)``.

    ``doors``, ``windows`` and ``gaps`` name the two letters either side, ``.``
    for outdoors, and put one opening in the longest wall between them.
    """
    kinds = kinds or {}
    x0, y0 = origin
    cells: Dict[str, list] = {}
    for j, row in enumerate(reversed(rows)):
        for i, letter in enumerate(row):
            if letter not in ". ":
                cells.setdefault(letter, []).append(box(
                    x0 + i * cell, y0 + j * cell, x0 + (i + 1) * cell, y0 + (j + 1) * cell))
    shapes = {k: unary_union(v) for k, v in sorted(cells.items())}

    def kind(letter: str) -> Tuple[str, str]:
        found = kinds.get(letter, "bedroom")
        return found if isinstance(found, tuple) else (found, "")

    whole = unary_union(list(shapes.values()))
    lines: Dict[Tuple[str, str], List[LineString]] = {}
    letters = list(shapes)
    for n, a in enumerate(letters):
        shared = [(b, shapes[a].boundary.intersection(shapes[b].boundary))
                  for b in letters[n + 1:]] + \
            [(".", shapes[a].boundary.intersection(whole.boundary))]
        for b, line in shared:
            if line.is_empty or line.length < 1e-6 or \
                    (b == "." and kind(a)[0] in OUTDOORS):
                continue
            parts = [g for g in getattr(line, "geoms", [line]) if g.length > 1e-6]
            joined = linemerge(parts) if len(parts) > 1 else parts[0]
            for piece in getattr(joined, "geoms", [joined]):
                points = list(piece.simplify(1e-9).coords)
                lines.setdefault((a, b), []).extend(
                    LineString(p) for p in zip(points, points[1:]))
    walls, openings, between = [], [], {}
    for pair, found in sorted(lines.items()):
        for line in found:
            (ax, ay), (bx, by) = line.coords[0], line.coords[-1]
            walls.append({"id": "%s.w%d" % (level_id, len(walls)), "start": [ax, ay],
                          "end": [bx, by], "thickness": THICK, "height": None})
            best = between.get(pair)
            if best is None or line.length > best[1]:
                between[pair] = (walls[-1], line.length)
    for names, spec in ((doors, ("door", 0.9, 2.1, 0.0)), (windows, ("window", 1.2, 1.2, 0.9)),
                        (gaps, ("cased", 1.0, 2.1, 0.0))):
        for n, pair in enumerate(names):
            wall, length = between.get((pair[0], pair[1])) or between[(pair[1], pair[0])]
            taken = [o for o in openings if o["wall_id"] == wall["id"]]
            what, width, tall, sill = spec
            offset = length * (0.5 if not taken else 0.2)
            (sx, sy), (ex, ey) = wall["start"], wall["end"]
            openings.append({
                "id": "%s.%s%d" % (level_id, what[0], n), "wall_id": wall["id"],
                "position": [sx + (ex - sx) * offset / length, sy + (ey - sy) * offset / length],
                "kind": what, "offset": offset,
                "width": width, "height": tall, "sill_height": sill, "thickness": THICK,
                "classification": "unknown_opening" if what == "cased" else what,
                "leaves": [], "operation": None})
    solid = unary_union([LineString([w["start"], w["end"]]).buffer(THICK / 2, cap_style=3)
                         for w in walls])
    rooms, spaces = [], []
    for letter, shape in shapes.items():
        inside = shape.difference(solid)
        what, label = kind(letter)
        (spaces if what in SPACES else rooms).append({
            "id": "%s.%s" % (level_id, letter), "polygon": _ring(inside.exterior),
            "holes": [_ring(h) for h in inside.interiors], "area": inside.area,
            "centroid": list(inside.representative_point().coords[0]),
            "label": label, "label_confidence": 0.9 if label else 0.0, "room_type": what, "is_exterior": what in OUTDOORS})
    courts = [shapes[k].difference(solid) for k in shapes if kind(k)[0] == "courtyard"]
    outline = unary_union([solid, whole]).difference(unary_union(courts)) if courts else \
        unary_union([solid, whole])
    parts = list(getattr(outline, "geoms", [outline]))
    return {"id": level_id, "name": level_id, "index": index, "elevation": index * height,
            "placement": list(placement), "height": height, "walls": walls, "rooms": rooms,
            "spaces": spaces, "openings": openings, "stairs": [],
            "footprint_parts": [_ring(p.exterior) for p in parts],
            "footprint_holes": [_ring(h) for p in parts for h in p.interiors],
            "floor_cuts": {}, "ceiling_cuts": {}}


def drawing(*levels: dict) -> dict:
    return {"buildings": [{"id": "b1", "name": "Building 1", "levels": list(levels)}],
            "units": {"unit_name": "metres"},
            "validation": {"ok": True, "status": "VALID"}}


def repeated(model: dict, storeys: int) -> dict:
    """A model with its top storey made into ``storeys`` alike, as ``repeats`` has it."""
    model = copy.deepcopy(model)
    levels = model["buildings"][0]["levels"]
    source = levels[-1]
    old = source["id"]
    for n in range(1, storeys):
        level = copy.deepcopy(source)
        new = "%s+%d" % (old, n)
        level.update(id=new, name=new, repeats=old, index=source["index"] + n,
                     elevation=source["elevation"] + n * source["height"])
        named: Dict[str, str] = {}
        for what in ("walls", "rooms", "spaces", "openings", "stairs"):
            for item in level.get(what) or []:
                named[item["id"]] = "%s+%d" % (item["id"], n)
                item["id"] = named[item["id"]]
        for o in level["openings"]:
            o["wall_id"] = named[o["wall_id"]]
        for which in ("floor_cuts", "ceiling_cuts"):
            level[which] = {named.get(k, k): v for k, v in (level.get(which) or {}).items()}
        levels.append(level)
    return model


def area(ring: Sequence[Sequence[float]]) -> float:
    return abs(sum(ring[k - 1][0] * ring[k][1] - ring[k][0] * ring[k - 1][1]
                   for k in range(len(ring)))) / 2.0


def length_of(wall: dict) -> float:
    return math.dist(wall["start"], wall["end"])
