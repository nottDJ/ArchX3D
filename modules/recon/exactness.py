"""
ArchX3D — How exactly the model reproduces the drawing
======================================================
Measures a reconstruction against the **line work it was made from**, in
millimetres: where each wall face stands, how thick each wall is, where each
opening starts and stops, how big each room is and how large the building is.

Why this exists beside :mod:`modules.recon.metrics`
---------------------------------------------------
:mod:`modules.recon.metrics` scores a reconstruction against a truth document,
and answers "did it find the building". Its wall position figure cannot answer
"is the wall where it was drawn", for two reasons:

* It samples wall **centrelines** and measures how far they lie *outside* the
  truth's wall solid. A centreline runs on through every doorway and window,
  where a solid cut 1.2 m above the floor has no wall, so a wall with a 0.9 m
  door in it scores up to 0.45 m of "error" in the middle of the door however
  exactly it stands.
* A centreline *inside* the solid scores zero wherever it is, so a wall 80 mm
  off its place in a 200 mm solid scores zero as well.

So that number is both too large and too small. What a person means by exact
is the wall's two **faces**, and those are in the drawing: they are the lines
the drafter drew. This module compares the two, away from openings (where no
face is drawn) and away from junctions (where a face is inside another wall).

What is reported
----------------
Every figure is a distribution — median, 95th percentile, worst — because a
mean hides one wall in the wrong place among a hundred in the right one. What
cannot be compared is counted, never dropped quietly: ``unsupported_share`` is
the share of model wall face with no drawn line within :data:`FACE_REACH`.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

XY = Tuple[float, float]

#: A drawn line farther than this from a model face is a different line, in
#: metres: the farthest the wall repair may move an end. The nearest line wins,
#: so a wider reach only ever reports an error that a narrower one would hide.
FACE_REACH = 0.12

#: A drawn line is a wall's face when it runs within this angle of it, degrees.
FACE_ANGLE = 3.0

#: Spacing of the sampled points along a face, in metres.
STEP = 0.05

#: An opening's jamb is looked for this far from where the model puts it, in
#: metres.
JAMB_REACH = 0.25


def distribution(values: Sequence[float], unit: float = 1000.0) -> Optional[dict]:
    """``{n, median, p95, max}`` of absolute values, in millimetres."""
    if not len(values):
        return None
    v = sorted(abs(float(x)) * unit for x in values)

    def pick(q: float) -> float:
        return v[min(len(v) - 1, int(math.ceil(q * len(v))) - 1 if q > 0 else 0)]
    return {"n": len(v), "median": round(pick(0.5), 3),
            "p95": round(pick(0.95), 3), "max": round(v[-1], 3)}


def drawn_wall_segments(cad) -> List[Tuple[XY, XY]]:
    """The line work walls were read from, in the model's local frame."""
    from .walls import _wall_source_prims
    prims, _how = _wall_source_prims(cad)
    return [s for p in prims for s in p.segments if math.dist(*s) > 1e-6]


def is_single_line(drawing) -> bool:
    """Were the walls read from centrelines, with no faces drawn at all?

    Such a drawing states where a wall runs and nothing about its thickness,
    so only its centreline can be compared.
    """
    return (drawing.stats.get("walls") or {}).get("method") == "single-line"


class _Lines:
    """Drawn segments as arrays, for "which run along here" questions."""

    def __init__(self, segments: Sequence[Tuple[XY, XY]]):
        import numpy as np
        self.np = np
        arr = np.array([[a[0], a[1], b[0], b[1]] for a, b in segments],
                       dtype=float).reshape(-1, 4)
        self.a, self.b = arr[:, :2], arr[:, 2:]
        d = self.b - self.a
        length = np.hypot(d[:, 0], d[:, 1])
        self.length = length
        self.d = d / np.where(length > 0, length, 1.0)[:, None]

    def beside(self, wall, reach: float):
        """Parallel segments near a wall, as ``(t0, t1, across_at_t0, slope)``.

        ``t`` runs along the wall's centreline from its start; ``across`` is
        the signed distance to its left.
        """
        np = self.np
        if not len(self.a):
            return np.zeros((0, 4))
        d, n = wall.direction, wall.normal
        cross = np.abs(self.d[:, 0] * d[1] - self.d[:, 1] * d[0])
        ok = cross <= math.sin(math.radians(FACE_ANGLE))
        ra, rb = self.a[ok] - wall.start, self.b[ok] - wall.start
        ta, tb = ra @ np.array(d), rb @ np.array(d)
        ca, cb = ra @ np.array(n), rb @ np.array(n)
        near = (np.minimum(np.abs(ca), np.abs(cb)) <= reach) & \
            (np.maximum(ta, tb) >= -reach) & (np.minimum(ta, tb) <= wall.length + reach)
        ta, tb, ca, cb = ta[near], tb[near], ca[near], cb[near]
        swap = tb < ta
        t0, t1 = np.where(swap, tb, ta), np.where(swap, ta, tb)
        c0, c1 = np.where(swap, cb, ca), np.where(swap, ca, cb)
        slope = np.where(t1 > t0, (c1 - c0) / np.where(t1 > t0, t1 - t0, 1.0), 0.0)
        return np.stack([t0, t1, c0, slope], axis=1)


def _other_solids(walls):
    """For each wall, a prepared solid of the walls that touch it."""
    from shapely.geometry import LineString
    from shapely.strtree import STRtree
    from shapely.ops import unary_union
    import shapely
    boxes = []
    for w in walls:
        # Butt ended: what stands past a wall's end is the other wall's own.
        boxes.append(LineString([w.start, w.end]).buffer(
            w.thickness / 2.0 + 0.003, cap_style=2)
            if w.length > 1e-9 else LineString([w.start, w.end]).buffer(1e-6))
    tree = STRtree(boxes) if boxes else None
    out = []
    for i, w in enumerate(walls):
        near = [boxes[int(k)] for k in tree.query(boxes[i]) if int(k) != i]
        g = unary_union(near) if near else None
        if g is not None:
            shapely.prepare(g)
        out.append(g)
    return out


def face_errors(drawing, segments) -> dict:
    """Signed errors of face position, thickness and centreline, in metres."""
    import numpy as np
    import shapely
    lines = _Lines(segments)
    single = is_single_line(drawing)
    face: List[float] = []
    thick: List[float] = []
    centre: List[float] = []
    walls_worst: List[Tuple[float, str]] = []
    sampled = unsupported = 0
    for level in drawing.levels():
        solids = _other_solids(level.walls)
        by_wall: Dict[str, list] = {}
        for o in level.openings:
            by_wall.setdefault(o.wall_id, []).append(
                (o.offset - o.width / 2.0 - 0.01, o.offset + o.width / 2.0 + 0.01))
        for w, other in zip(level.walls, solids):
            if w.length < 1e-6:
                continue
            count = max(2, int(w.length / STEP) + 1)
            t = (np.arange(count) + 0.5) * (w.length / count)
            keep = np.ones(count, dtype=bool)
            for lo, hi in by_wall.get(w.id, ()):
                keep &= ~((t >= lo) & (t <= hi))
            t = t[keep]
            if not len(t):
                continue
            rows = lines.beside(w, w.thickness / 2.0 + FACE_REACH)
            d, n = w.direction, w.normal
            h = 0.0 if single else w.thickness / 2.0
            sides = []
            for sign in (1.0, -1.0):
                xs = w.start[0] + d[0] * t + n[0] * h * sign
                ys = w.start[1] + d[1] * t + n[1] * h * sign
                exposed = np.ones(len(t), dtype=bool) if other is None or single else \
                    ~shapely.contains_xy(other, xs, ys)
                best = np.full(len(t), np.nan)
                for t0, t1, c0, slope in rows:
                    on = (t >= t0 - 1e-6) & (t <= t1 + 1e-6)
                    err = c0 + slope * (t - t0) - h * sign
                    better = on & (np.abs(err) <= FACE_REACH) & \
                        (np.isnan(best) | (np.abs(err) < np.abs(best)))
                    best[better] = err[better]
                sampled += int(exposed.sum())
                unsupported += int((exposed & np.isnan(best)).sum())
                good = exposed & ~np.isnan(best)
                if not single:
                    face.extend(best[good].tolist())
                if good.any():
                    walls_worst.append((float(np.abs(best[good]).max()), w.id))
                sides.append(np.where(exposed, best, np.nan))
            both = ~np.isnan(sides[0]) & ~np.isnan(sides[1])
            if not single:
                thick.extend((sides[0][both] - sides[1][both]).tolist())
            centre.extend(((sides[0][both] + sides[1][both]) / 2.0).tolist())
    walls_worst.sort(reverse=True)
    return {"face": face, "thickness": thick, "centreline": centre,
            "sampled": sampled, "unsupported": unsupported,
            "worst_walls": [(wid, round(e * 1000, 2)) for e, wid in walls_worst[:5]]}


def opening_errors(drawing, segments) -> dict:
    """How far each opening's two ends stand from the jambs the drawing shows.

    A jamb is where the host wall's own face lines stop. An opening drawn over
    unbroken wall lines has none and is counted as ``no_jamb``.
    """
    lines = _Lines(segments)
    single = is_single_line(drawing)
    ends: List[float] = []
    width: List[float] = []
    position: List[float] = []
    missing = 0
    worst: List[Tuple[float, str]] = []
    for level in drawing.levels():
        walls = {w.id: w for w in level.walls}
        for o in level.openings:
            w = walls.get(o.wall_id)
            if w is None or w.length < 1e-6:
                continue
            lo, hi = o.offset - o.width / 2.0, o.offset + o.width / 2.0
            rows = lines.beside(w, w.thickness / 2.0 + FACE_REACH)
            stops_lo, stops_hi = [], []
            for t0, t1, c0, slope in rows:
                for t, toward in ((t1, stops_lo), (t0, stops_hi)):
                    across = abs(c0 + slope * (t - t0))
                    if abs(across - (0.0 if single else w.thickness / 2.0)) <= FACE_REACH:
                        toward.append(t)
            # The wall beside the opening ends at its near jamb and begins
            # again at its far one.
            a = min(stops_lo, key=lambda t: abs(t - lo), default=None)
            b = min(stops_hi, key=lambda t: abs(t - hi), default=None)
            a = a if a is not None and abs(a - lo) <= JAMB_REACH else None
            b = b if b is not None and abs(b - hi) <= JAMB_REACH else None
            if a is None and b is None:
                missing += 1
                continue
            e = [lo - a] if a is not None else []
            e += [hi - b] if b is not None else []
            ends.extend(e)
            if a is not None and b is not None:
                width.append((hi - lo) - (b - a))
                position.append((lo + hi) / 2.0 - (a + b) / 2.0)
            worst.append((max(abs(x) for x in e), o.id))
    worst.sort(reverse=True)
    return {"ends": ends, "width": width, "position": position, "no_jamb": missing,
            "worst": [(oid, round(e * 1000, 2)) for e, oid in worst[:5]]}


def opening_truth_errors(drawing, truth: dict) -> Optional[dict]:
    """Opening position along the wall, and width, against the truth document."""
    real = [(tuple(o["centre"]), float(o.get("width", 0.0)), o["kind"])
            for o in truth.get("openings", [])]
    if not real:
        return None
    ox, oy = drawing.origin_offset
    walls = {w.id: w for w in drawing.walls}
    along, across, width = [], [], []
    free = set(range(len(real)))
    pairs = []
    for o in drawing.openings:
        p = (o.position[0] + ox, o.position[1] + oy)
        for i, (c, _w, _k) in enumerate(real):
            dist = math.dist(p, c)
            if dist <= 0.35:
                pairs.append((dist, o.id, i, o))
    used = set()
    for _dist, oid, i, o in sorted(pairs, key=lambda r: r[:3]):
        if oid in used or i not in free:
            continue
        used.add(oid)
        free.discard(i)
        w = walls.get(o.wall_id)
        if w is None:
            continue
        c, wide, _kind = real[i]
        vx, vy = o.position[0] + ox - c[0], o.position[1] + oy - c[1]
        along.append(vx * w.direction[0] + vy * w.direction[1])
        across.append(vx * w.normal[0] + vy * w.normal[1])
        if wide:
            width.append(o.width - wide)
    return {"along": along, "across": across, "width": width}


def _truth_solid(truth: dict):
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    walls = truth.get("walls") or []
    if not walls or "polygon" not in walls[0]:
        return None
    return unary_union([Polygon(w["polygon"], w.get("holes") or []).buffer(0)
                        for w in walls])


def room_errors(drawing, segments, truth: Optional[dict] = None) -> dict:
    """Room area against the space the drawn wall faces actually bound.

    Each room's floor is compared with the distance from its own edges to the
    nearest drawn wall line: a room traced along the faces is the room as
    drawn. Where the truth records the room's outline (``polygon``), the areas
    are compared directly; where it records only a figure, the figure is
    reported as the source gave it, which may be measured to another face.
    """
    import shapely
    from shapely.geometry import LineString, Point, Polygon
    from shapely.strtree import STRtree
    lines = [LineString(s) for s in segments]
    tree = STRtree(lines) if lines else None
    edge: List[float] = []
    area_line: List[float] = []
    for r in drawing.rooms:
        if r.is_exterior or r.open_plan or r.enclosure < 1.0 or len(r.polygon) < 3:
            continue
        ring = Polygon(r.polygon).exterior
        n = max(4, int(ring.length / 0.1))
        pts = [ring.interpolate((k + 0.5) / n, normalized=True) for k in range(n)]
        if tree is None:
            continue
        near = tree.nearest(pts)
        dists = [float(shapely.distance(p, lines[int(i)])) for p, i in zip(pts, near)]
        # Across an opening the room's edge runs along the wall face's own
        # line with nothing drawn there; only drawn face counts.
        good = [d for d in dists if d <= FACE_REACH]
        edge.extend(good)
        if good and r.area:
            # What the edge error amounts to over the whole room.
            area_line.append(sum(good) / len(good) * ring.length / r.area)
    out = {"edge": edge, "area_share": area_line}
    if truth and truth.get("rooms"):
        ox, oy = drawing.origin_offset
        polys = [(r, Polygon([(x + ox, y + oy) for x, y in r.polygon],
                             [[(x + ox, y + oy) for x, y in h] for h in r.holes]).buffer(0))
                 for r in drawing.rooms if len(r.polygon) >= 3]
        solid = _truth_solid(truth)
        source, outline = [], []
        for t in truth["rooms"]:
            if not t.get("enclosed", True) or t.get("exterior") or t.get("spaces", 1) > 1:
                continue
            p = Point(*t["point"])
            hit = next(((r, g) for r, g in polys if g.contains(p)), None)
            if hit is None or not t.get("area_m2") or hit[0].open_plan:
                continue
            source.append((hit[0].area - t["area_m2"]) / t["area_m2"])
            if t.get("polygon"):
                g = Polygon(t["polygon"]).buffer(0)
                outline.append((hit[1].area - g.area) / g.area)
        out["against_source"] = source
        out["against_outline"] = outline
        if solid is not None:
            # Floor that the model has where the truth has wall, and nothing
            # else: a room traced to the right face overlaps no wall at all.
            shapely.prepare(solid)
            out["overlap_with_wall"] = [
                g.intersection(solid).area / g.area for _r, g in polys if g.area > 0]
    return out


def outline_errors(drawing, segments) -> dict:
    """The whole cut plan against the drawing, both ways round.

    The model's wall solids with their openings taken out are what a section
    1.2 m up would show. Its outline is compared with the drawn wall lines and
    the drawn wall lines with it, so this sees what a face-by-face comparison
    cannot: a wall that runs past its end, a missing return, a filled notch.
    """
    import shapely
    from shapely.geometry import LineString, MultiLineString, Point, Polygon, box
    from shapely.ops import unary_union
    from .topology import wall_solids
    parts = []
    for level in drawing.levels():
        solid = wall_solids(level.walls)
        if solid is None:
            continue
        cuts = []
        walls = {w.id: w for w in level.walls}
        for o in level.openings:
            w = walls.get(o.wall_id)
            if w is None:
                continue
            a = w.point_at(o.offset - o.width / 2.0)
            b = w.point_at(o.offset + o.width / 2.0)
            cuts.append(LineString([a, b]).buffer(w.thickness / 2.0 + 0.002, cap_style=2))
        parts.append(solid.difference(unary_union(cuts)) if cuts else solid)
    if not parts:
        return {"model_to_drawing": [], "drawing_to_model": []}
    solid = unary_union(parts)
    drawn = unary_union([LineString(s) for s in segments])
    edge = solid.boundary
    shapely.prepare(drawn)
    shapely.prepare(edge)

    def sample(geom) -> list:
        pts = []
        for g in getattr(geom, "geoms", [geom]):
            n = max(1, int(g.length / STEP))
            pts.extend(shapely.line_interpolate_point(g, [(k + 0.5) / n for k in range(n)],
                                                      normalized=True))
        return pts
    zone = solid.buffer(0.3)
    shapely.prepare(zone)
    here = [p for p in sample(drawn) if zone.contains(p)]
    return {"model_to_drawing": [float(x) for x in shapely.distance(sample(edge), drawn)],
            "drawing_to_model": [float(x) for x in shapely.distance(here, edge)]}


def extent_errors(drawing, segments) -> List[float]:
    """Each storey's overall size, wall face to wall face, against the drawing."""
    from shapely.geometry import LineString
    from .topology import wall_solids
    out: List[float] = []
    for level in drawing.levels():
        solid = wall_solids(level.walls)
        if solid is None:
            continue
        reach = solid.buffer(0.3)
        x0, y0, x1, y1 = solid.bounds
        near = [s for s in segments if reach.covers(LineString(s))]
        if not near:
            continue
        xs = [p[0] for s in near for p in s]
        ys = [p[1] for s in near for p in s]
        out += [(x1 - x0) - (max(xs) - min(xs)), (y1 - y0) - (max(ys) - min(ys))]
    return out


def storey_errors(drawing, truth: dict) -> Optional[List[float]]:
    """How far each storey is placed from where the building really has it.

    Needs truth storeys that say where each plan was laid on the sheet
    (``sheet_offset_m``, from the converted BIM models, or ``drawn_at``). The
    right placement of a storey over the base one is then the difference of
    their offsets, exactly.
    """
    levels = truth.get("levels") or []
    offsets = {int(l["index"]): tuple(l["sheet_offset_m"]) for l in levels
               if isinstance(l, dict) and l.get("sheet_offset_m")}
    if len(offsets) < 2:
        return None
    out = []
    for b in drawing.buildings:
        base = next((l for l in b.levels if tuple(l.placement) == (0.0, 0.0)), None)
        if base is None or base.index not in offsets:
            continue
        for l in b.levels:
            if l is base or l.index not in offsets:
                continue
            want = (offsets[base.index][0] - offsets[l.index][0],
                    offsets[base.index][1] - offsets[l.index][1])
            out.append(math.dist(want, l.placement))
    return out


def measure(drawing, cad, truth: Optional[dict] = None, *, outline: bool = True) -> dict:
    """Every distribution for one drawing, in millimetres (areas in per cent)."""
    segments = drawn_wall_segments(cad)
    faces = face_errors(drawing, segments)
    openings = opening_errors(drawing, segments)
    rooms = room_errors(drawing, segments, truth)
    if is_single_line(drawing):
        # Room edges and the outline are faces, and no face is drawn.
        rooms["edge"], outline = [], False
    raw: Dict[str, Sequence[float]] = {
        "wall_face_mm": faces["face"],
        "wall_thickness_mm": faces["thickness"],
        "wall_centreline_mm": faces["centreline"],
        "opening_end_mm": openings["ends"],
        "opening_position_mm": openings["position"],
        "opening_width_mm": openings["width"],
        "room_edge_mm": rooms["edge"],
        "extent_mm": [] if is_single_line(drawing) else extent_errors(drawing, segments),
    }
    if outline:
        o = outline_errors(drawing, segments)
        raw["outline_model_to_drawing_mm"] = o["model_to_drawing"]
        raw["outline_drawing_to_model_mm"] = o["drawing_to_model"]
    if truth:
        t = opening_truth_errors(drawing, truth)
        if t:
            raw["opening_truth_position_mm"] = t["along"]
            raw["opening_truth_width_mm"] = t["width"]
        s = storey_errors(drawing, truth)
        if s:
            raw["storey_placement_mm"] = s
    out: Dict[str, object] = {k: distribution(v) for k, v in raw.items()}
    for key in ("against_source", "against_outline", "overlap_with_wall"):
        if rooms.get(key):
            out["room_area_%s_pct" % key] = distribution(rooms[key], unit=100.0)
    out["unsupported_share"] = round(faces["unsupported"] / faces["sampled"], 4) \
        if faces["sampled"] else None
    out["openings_without_jamb"] = openings["no_jamb"]
    out["worst_walls"] = faces["worst_walls"]
    out["worst_openings"] = openings["worst"]
    out["_raw"] = {k: list(map(float, v)) for k, v in raw.items()}
    for key in ("against_source", "against_outline", "overlap_with_wall"):
        out["_raw"]["room_area_%s_pct" % key] = list(rooms.get(key) or [])
    return out
