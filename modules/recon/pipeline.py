"""
ArchX3D — The reconstruction pipeline
=====================================
One function, :func:`reconstruct`, runs the whole deterministic path:

    DXF -> read+classify -> units -> opening evidence -> walls
        -> structures -> openings -> rooms -> buildings and storeys
        -> validate -> Drawing

and one CLI runs it from a shell. No network, no API key, no model. That is
the point of the rewrite: the geometry engine is arithmetic, and arithmetic
does not need a credential.

Stage order, and why it is this order
-------------------------------------
Opening evidence is collected *before* walls, because a wall's line work is
cut at every opening and without knowing where the openings are the engine
cannot tell a doorway from the end of a wall. Walls are split into structures
before openings are classified, because whether a wall is on a building's
envelope depends on *which* building, and that decides what a wide hole in it
is. Rooms come after walls because a room is a consequence of walls. Storeys
come after rooms, because a title is only attached to a plan that exists.
Validation comes before anything is written, because the whole failure this
replaces was a pipeline that wrote confidently.

Every stage is timed and every stage's output is dumpable; pass
``diagnostics_dir`` and the bundle in :mod:`modules.recon.diagnostics` is
written whether the run succeeded or failed.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from dataclasses import dataclass, replace
from typing import Callable, Dict, List, Optional, Sequence

if __package__ in (None, ""):    # allow `python modules/recon/pipeline.py`
    sys.path.insert(0, os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))
    __package__ = "modules.recon"

from . import diagnostics as D
from . import evidence as EV
from . import levels as LV
from . import openings as OP
from . import read as RD
from . import stairs as SR
from . import structure as ST
from . import topology as TP
from . import validate as VA
from . import plot as PL
from . import walls as WL
from .ir import Building, Drawing, Level, ReconstructionError

DEFAULT_WALL_HEIGHT = 2.7


@dataclass
class Plans:
    """The plans on one sheet, before anything relates them as storeys."""

    cad: RD.CadDrawing
    walls: WL.WallResult
    part: ST.Partition
    rooms: TP.RoomResult
    dropped: Dict[str, object]


def read_plans(cad: RD.CadDrawing, timings: Dict[str, float], seen: List[Plans],
               wall_height: float = DEFAULT_WALL_HEIGHT) -> Plans:
    """Walls, structures, openings and rooms of one sheet, on its own evidence.

    What a sheet's walls look like, which layers they are on and how tall its
    room names are lettered are habits of whoever drew it. A building issued as
    several files is therefore read file by file up to here, and only its
    finished plans are put together (:mod:`modules.recon.multifile`).
    ``seen`` receives the result as soon as it has walls, for the diagnostics
    of a run that fails later.
    """
    out = Plans(cad, None, None, None, {})
    seen.append(out)
    total, timings = timings, {}
    try:
        t = time.perf_counter()
        evidence = OP.collect_evidence(cad)
        timings["openings_evidence"] = round(time.perf_counter() - t, 3)

        t = time.perf_counter()
        wall_result = WL.reconstruct(cad, bridges=OP.bridges(evidence),
                                     through=OP.through_spans(evidence),
                                     exclude=OP.symbol_lines(cad, evidence),
                                     spans=OP.wall_spans(evidence))
        out.walls = wall_result
        timings["walls"] = round(time.perf_counter() - t, 3)

        t = time.perf_counter()
        envelope = TP.envelope_of(cad)
        part = ST.partition(wall_result.walls,
                            connectors=ST._polygons(envelope) if envelope is not None else ())
        assigned = {w.id for s in part.structures for w in s.walls}
        walls = [w for w in wall_result.walls if w.id in assigned]
        # Whether a wall is exterior changes what an opening in it is — a
        # 3 m hole in an outside wall is a garage door, the same hole inside
        # is a cased opening between two rooms. So it is settled per
        # structure, from that structure's own walls, before openings are
        # classified, and settled again from its real footprint once rooms
        # exist. Settling it across the whole sheet made every building but
        # the largest one "interior".
        for s in part.structures:
            WL.label_exterior(s.walls)
        timings["structures"] = round(time.perf_counter() - t, 3)

        t = time.perf_counter()
        openings = OP.assign(evidence, walls, cad, faces=wall_result.faces,
                             spanning=wall_result.spanning)
        # Doorways the wall repair had to close over, so the model does not
        # gain a solid slab where the drawing left a way through.
        inferred = [span for span in wall_result.inferred_openings
                    if span[0] in assigned]
        openings += OP.from_inferred(walls, inferred, openings)
        # Doorways drawn as nothing but a break in both faces of a wall. Run
        # on every drawing, not only on one with no opening evidence at all:
        # a plan that marks most doors still leaves some as bare gaps, and
        # building solid wall across those seals the rooms behind them.
        openings += OP.from_gaps(walls, wall_result.faces, openings)
        OP.explain_gaps(openings, evidence, walls, cad, faces=wall_result.faces)
        openings += WL.glaze(walls, wall_result.glazed, openings, wall_height)
        # A second wall lying over the one an opening is in would stand across
        # the hole. It is cut back, in the structure it belongs to as well.
        cut = WL.open_through(walls, openings)
        for s in part.structures:
            if any(w.id in cut for w in s.walls):
                s.walls[:] = [q for w in s.walls for q in cut.get(w.id, [w])]
        timings["openings"] = round(time.perf_counter() - t, 3)

        t = time.perf_counter()
        rooms = TP.extract(walls, cad, envelope=envelope,
                           groups={w.id: s.id for s in part.structures for w in s.walls})
        PL.set_apart(wall_result.walls, walls, openings, rooms, part, cad.prims)
        # A room bounded by walls of two wall groups makes them one building.
        ST.join_bridged(part, rooms.rooms)
        dropped = ST.distribute(part, rooms=rooms.rooms, openings=openings,
                                nodes=rooms.nodes,
                                footprint_parts=rooms.footprint_parts,
                                footprint_holes=rooms.footprint_holes)
        ST.demote_roomless(part)
        _settle_envelopes(part, envelope)
        for s in part.structures:
            WL.label_exterior(s.walls, s.footprint)
        OP.link_rooms(openings, rooms.rooms, walls)
        timings["topology"] = round(time.perf_counter() - t, 3)
        out.part, out.rooms, out.dropped = part, rooms, dropped
        return out
    finally:
        for step, seconds in timings.items():
            total[step] = round(total.get(step, 0.0) + seconds, 3)


def reconstruct(path: str, *,
                wall_height: float = DEFAULT_WALL_HEIGHT,
                user_scale: Optional[float] = None,
                diagnostics_dir: Optional[str] = None,
                strict: bool = True,
                storeys=None,
                sheets: Optional[Sequence[RD.CadDrawing]] = None,
                join: Optional[Callable[[List[Plans]], Plans]] = None) -> Drawing:
    """Reconstruct a validated :class:`~modules.recon.ir.Drawing` from a DXF.

    Raises :class:`ReconstructionError` when the drawing cannot be turned into
    a model that passes validation. ``strict=False`` downgrades that to a
    returned drawing carrying the failures in ``validation`` — for tooling
    that wants to *see* the bad reconstruction, never for the build path.

    ``storeys`` settles by hand which plans are floors of which building: one
    list of structure ids (``level_structure["structures"]``) per building,
    bottom floor first, naming every plan once.

    ``sheets`` are drawings already read and laid out clear of each other, for
    a building issued as several files, and ``join`` makes one of their plans;
    ``path`` then only names the first. See :mod:`modules.recon.multifile`.
    """
    timings: Dict[str, float] = {}
    t_all = time.perf_counter()
    seen: List[Plans] = []
    cad = wall_result = drawing = None

    try:
        t = time.perf_counter()
        if not sheets:
            sheets = [RD.read(path, user_scale=user_scale)]
        timings["read"] = round(time.perf_counter() - t, 3)

        cad = sheets[0]
        for sheet in sheets:
            read_plans(sheet, timings, seen, wall_height)
        guessed = any(p.walls.stats.get("selection") == "geometry" and p.walls.method == "single-line"
                      for p in seen)
        if join is not None:
            seen = [join(seen)]
        cad, wall_result, part = seen[0].cad, seen[0].walls, seen[0].part
        rooms, dropped = seen[0].rooms, seen[0].dropped

        t = time.perf_counter()
        runs, odd = SR.find(cad)
        plan = LV.infer(part.structures, cad.labels, wall_height=wall_height,
                        storeys=storeys, rises=SR.rises(runs, part.structures),
                        stairs=SR.wells(runs, part.structures))
        timings["levels"] = round(time.perf_counter() - t, 3)

        drawing = _assemble(path, cad, part, plan, wall_height=wall_height)
        _lower_parapets(drawing)
        _stand_columns(drawing, cad.prims)
        SR.settle(drawing.buildings, runs, part.structures, odd, drawing.review)
        if guessed:
            drawing.review.append({
                "code": "WALLS_GUESSED",
                "message": "no layer says which lines are walls and most are drawn single, so "
                           "every line that nothing else explains was built as a wall; "
                           "counters and fittings may be among them"})
        t = time.perf_counter()
        # Of the storeys drawn: a copy rests on the same entities as its original.
        drawing.source_evidence = EV.source_evidence(cad, drawing.as_drawn())
        try:
            drawing.semantic_document = EV.to_cad_document(cad, drawing.as_drawn()).to_dict()
        except Exception as exc:  # enrichment must never cost the geometry
            drawing.warnings.append("semantic CAD document unavailable: %s" % exc)
        timings["evidence"] = round(time.perf_counter() - t, 3)
        drawing.stats.update({
            "drawing": cad.summary(),
            "walls": wall_result.stats,
            "rooms": rooms.stats,
            "structures": part.stats,
            "dropped_by_structure": {k: (len(v) if isinstance(v, list) else v)
                                     for k, v in dropped.items()},
        })

        t = time.perf_counter()
        if strict:
            VA.enforce(drawing, diagnostics=_diag_payload(cad, wall_result))
        else:
            VA.validate_drawing(drawing)
        timings["validate"] = round(time.perf_counter() - t, 3)
        timings["total"] = round(time.perf_counter() - t_all, 3)
        drawing.timings = dict(timings)
        if diagnostics_dir:
            D.write_bundle(diagnostics_dir, drawing=cad,
                           wall_result=wall_result, model=drawing)
        return drawing

    except ReconstructionError as exc:
        # Refusal is exactly when the stages are worth seeing, so the bundle
        # is written here too — with whatever got as far as existing.
        exc.diagnostics.setdefault("timings", timings)
        if seen and wall_result is None:
            cad, wall_result = seen[-1].cad, seen[-1].walls
        if diagnostics_dir:
            D.write_bundle(diagnostics_dir, drawing=cad,
                           wall_result=wall_result, model=drawing,
                           error=exc.as_dict())
        raise


#: How high a wall round a balcony is built, in metres: a plan does not say.
PARAPET_HEIGHT = 1.0
#: Outdoor rooms that are walled only to keep people from falling.
_RAILED = frozenset({"balcony", "terrace", "deck"})


def _lower_parapets(drawing: Drawing) -> None:
    """Build the wall between a balcony and the open air as a parapet.

    Drawn with two lines like any wall, it was built to the ceiling, and the
    balcony was a box without a roof. A wall with an indoor room anywhere along
    it, or with a window in it, or between two balconies, stays a wall.
    """
    from shapely.geometry import LineString, Polygon
    from shapely.ops import unary_union
    metres = 0.0
    for building in drawing.buildings:
        for level in building.levels:
            open_air = [Polygon(r.polygon).buffer(0) for r in level.rooms if r.room_type in _RAILED]
            if not open_air:
                continue
            indoors = unary_union([Polygon(r.polygon).buffer(0) for r in level.rooms + level.spaces
                                   if r.room_type not in _RAILED])
            for w in level.walls:
                if w.opening_ids or w.length < 0.2:
                    continue
                n, off = w.normal, w.thickness / 2.0 + 0.05
                a, b = (w.point_at(d) for d in (min(0.1, w.length / 4), w.length - min(0.1, w.length / 4)))
                sides = [LineString([(p[0] + k * n[0] * off, p[1] + k * n[1] * off) for p in (a, b)])
                         for k in (1.0, -1.0)]
                beside = [[r for r in open_air if r.intersection(s).length > 0.5 * s.length]
                          for s in sides]
                if any(indoors.intersects(s) for s in sides) or \
                        bool(beside[0]) == bool(beside[1]):
                    continue
                w.height = min(PARAPET_HEIGHT, level.height)
                if not level.repeats:
                    metres += w.length
    if metres:
        drawing.warnings.append(
            "%.1f m of wall between a balcony or terrace and the open air was built as a parapet "
            "%.1f m high; the plan does not give its height" % (metres, PARAPET_HEIGHT))


def _stand_columns(drawing: Drawing, prims) -> None:
    """Give each storey the columns that stand clear of its walls.

    One in a wall is part of it. The others are what a storey on stilts stands on.
    They are on a layer of their own, or are small closed rectangles on the wall
    layer. A column is drawn on the plan of its own storey, so the nearest plan has
    it where a storey of that building stands over it. The same mark in a column
    schedule or a grid beside the plan has nothing over it: that is reported, if it
    is on a column layer, and not built.
    """
    from shapely import affinity
    from shapely.geometry import MultiPoint, Polygon
    from shapely.ops import unary_union
    from .topology import wall_solids
    plans = [(b, l, wall_solids(l.walls)) for b in drawing.buildings for l in b.levels
             if not l.repeats and l.walls]
    if not plans:
        return
    over = {}
    for b, _l, _s in plans:
        if b.id not in over:
            over[b.id] = unary_union([
                affinity.translate(Polygon(ring).buffer(0), *l.placement)
                for l in b.levels for ring in l.footprint_parts if len(ring) >= 3]).buffer(0.3)
    seen, stray = set(), 0
    for p in prims:
        if p.role not in ("column", "wall") or len(p.points) < 4 or \
                (p.role == "wall" and not p.closed and math.dist(p.points[0], p.points[-1]) > 1e-3):
            continue
        shape = MultiPoint(p.points).convex_hull
        x0, y0, x1, y1 = shape.bounds
        if not (0.15 <= max(x1 - x0, y1 - y0) <= 2.0 and min(x1 - x0, y1 - y0) >= 0.1):
            continue
        if p.role == "wall" and shape.area > MAX_PIER:
            continue
        # Drawn twice, as an outline and its hatch.
        at = (round(shape.centroid.x, 1), round(shape.centroid.y, 1))
        if at in seen:
            continue
        near = sorted((s.distance(shape), n) for n, (_b, _l, s) in enumerate(plans))
        if near[0][0] < 0.02 or near[0][0] > COLUMN_REACH:
            continue
        seen.add(at)
        level = next((plans[n][1] for gap, n in near if gap <= COLUMN_REACH and over[
            plans[n][0].id].covers(affinity.translate(shape, *plans[n][1].placement))), None)
        if level is None:
            stray += p.role == "column"
        elif not any(Polygon(c).intersects(shape) for c in level.columns):
            level.columns.append([(round(x, 4), round(y, 4))
                                  for x, y in shape.exterior.coords[:-1]])
    for b in drawing.buildings:
        drawn = {l.id: l for l in b.levels}
        for l in b.levels:
            if l.repeats in drawn:
                l.columns = drawn[l.repeats].columns
    if stray:
        drawing.review.append({
            "code": "COLUMNS_NOT_BUILT",
            "message": "%d column%s with nothing above %s drawn beside the building and not "
                       "built" % (stray, *(("", "it, was") if stray == 1 else ("s", "them, were")))})


#: A column this far from every wall is no part of a plan, in metres. Stilts can
#: stand half a long block away from the core, which is all the wall there is.
COLUMN_REACH = 60.0

#: A closed shape on the wall layer larger than this is no column, in square metres.
MAX_PIER = 0.6


def _settle_envelopes(part: ST.Partition, envelope) -> None:
    """Give each structure the outline that is actually its own.

    With no stated footprint the outline is the structure's rooms plus its
    walls, exactly as for a lone building. A stated outline is only adopted
    when it is plausibly this building's: a site boundary on a layer named
    ``BOUNDARY`` would otherwise become the footprint of whichever building
    it happened to overlap most.
    """
    from shapely.geometry import Polygon
    from .topology import _footprint, wall_solids
    for s in part.structures:
        own = s.region.area if s.region is not None else 0.0
        if envelope is not None and s.footprint_parts:
            kept = [r for r in s.footprint_parts
                    if Polygon(r).area <= max(own * 2.5, 1.0)]
            if kept:
                s.footprint_parts = kept
                s.footprint = list(kept[0])
                continue
        footprint, holes, parts = _footprint(
            s.rooms, wall_solids(s.walls, grow=0.004), s.spaces)
        s.footprint, s.footprint_holes, s.footprint_parts = footprint, holes, parts


def _diag_payload(cad, wall_result) -> dict:
    out: dict = {}
    if cad is not None:
        out["drawing"] = cad.summary()
    if wall_result is not None:
        out["walls"] = wall_result.stats
    return out


def _bounds(walls, rings, extra=()) -> tuple:
    xs = [p[0] for w in walls for p in (w.start, w.end)]
    ys = [p[1] for w in walls for p in (w.start, w.end)]
    for ring in list(rings) + list(extra):
        xs.extend(p[0] for p in ring)
        ys.extend(p[1] for p in ring)
    if not xs:
        return (0.0, 0.0), (0.0, 0.0)
    return (min(xs), min(ys)), (max(xs), max(ys))


def _structure_extras(cad, structures, skip=frozenset()) -> Dict[str, List[list]]:
    """Building geometry each structure owns that did not become a wall.

    Porch posts, piers and columns are drawn on the wall layer and are part of
    the building's extent — a covered porch makes a house wider — but they
    are too small to reconstruct as walls. They belong to the structure they
    stand beside, and only to it.
    """
    from shapely.geometry import LineString, Point
    from shapely.strtree import STRtree
    prims = [p for p in RD.frame_prims(cad) if len(p.points) >= 1 and p.id not in skip]
    out: Dict[str, List[list]] = {s.id: [] for s in structures}
    if not prims or not structures:
        return out
    geoms = [LineString(p.points) if len(p.points) >= 2 else Point(p.points[0])
             for p in prims]
    tree = STRtree(geoms)
    for s in structures:
        if s.region is None or s.region.is_empty:
            continue
        reach = s.region.buffer(ST.FRAGMENT_REACH)
        for k in tree.query(reach):
            k = int(k)
            g = geoms[k]
            if not reach.covers(g):
                continue
            # Nearest structure only, so a post between two buildings is not
            # counted by both.
            d = s.region.distance(g)
            if any(o is not s and o.region is not None and o.region.distance(g) < d
                   for o in structures):
                continue
            out[s.id].append(list(prims[k].points))
    return out


def _repeat(original: Level, lid: str, ls: "LV.LevelSpec", wall_height: float) -> Level:
    """Another storey with the plan of ``original``, and ids of its own.

    An element's id is the original's with the storey's own ending, so
    ``w12`` on ``b1.l1`` is ``w12.l4`` on ``b1.l4``. The coordinates are shared
    rather than copied: they are the same plan, and are never changed.
    """
    end = "." + lid.split(".")[-1]
    height = ls.height or wall_height

    def of(ids):
        return [i + end for i in ids]
    return Level(
        id=lid, name=ls.name, index=ls.index, elevation=ls.elevation,
        elevation_source=ls.elevation_source, height=height,
        placement=ls.placement, title=ls.title, designation=ls.designation,
        evidence=list(ls.evidence), confidence=ls.confidence,
        building_id=original.building_id, repeats=original.id,
        walls=[replace(w, id=w.id + end, level_id=lid, opening_ids=of(w.opening_ids),
                       height=ls.height or (wall_height if w.height else None),
                       node_ids=tuple(n + end if n else n for n in w.node_ids))
               for w in original.walls],
        rooms=[replace(r, id=r.id + end, level_id=lid, opening_ids=of(r.opening_ids),
                       boundary_wall_ids=of(r.boundary_wall_ids),
                       neighbour_ids=of(r.neighbour_ids)) for r in original.rooms],
        spaces=[replace(r, id=r.id + end, level_id=lid, opening_ids=of(r.opening_ids),
                        boundary_wall_ids=of(r.boundary_wall_ids),
                        neighbour_ids=of(r.neighbour_ids)) for r in original.spaces],
        openings=[replace(o, id=o.id + end, level_id=lid, wall_id=o.wall_id + end,
                          rooms=of(o.rooms), leaves=[dict(leaf) for leaf in o.leaves])
                  for o in original.openings],
        nodes=[replace(n, id=n.id + end, wall_ids=of(n.wall_ids)) for n in original.nodes],
        footprint=original.footprint, footprint_holes=original.footprint_holes,
        footprint_parts=original.footprint_parts,
        bounds_min=original.bounds_min, bounds_max=original.bounds_max,
        units=original.units, source_path=original.source_path,
        stats={"structure": original.stats.get("structure")},
    )


def _assemble(path, cad, part: ST.Partition, plan: LV.LevelPlan, *,
              wall_height: float) -> Drawing:
    from .ir import LEVELS_AMBIGUOUS  # noqa: F401 - documented outcome
    drawing = Drawing(
        source_path=os.path.abspath(path),
        units=cad.units,
        origin_offset=cad.origin_offset,
        bounds_min=cad.bounds_min,
        bounds_max=cad.bounds_max,
        north_deg=cad.north_deg,
        default_wall_height=wall_height,
        warnings=list(cad.warnings),
        outlying=cad.outlying,
    )
    extras = _structure_extras(cad, [ls.structure for b in plan.buildings
                                     for ls in b.levels], part.plot_lines)

    for bn, spec in enumerate(plan.buildings, 1):
        bid = "b%d" % bn
        building = Building(
            id=bid,
            name=spec.designation.title() if spec.designation else "Building %d" % bn,
            designation=spec.designation,
            evidence=list(spec.evidence),
            confidence=spec.confidence,
        )
        ids = {id(ls): "%s.l%d" % (bid, ls.index) if ls.index >= 0 else
               "%s.b%d" % (bid, -ls.index) for ls in spec.levels}
        drawn: Dict[str, Level] = {}
        for ls in sorted(spec.levels, key=lambda ls: ls.repeats is not None):
            s = ls.structure
            lid = ids[id(ls)]
            if ls.repeats is not None:
                building.levels.append(_repeat(drawn[ids[id(ls.repeats)]], lid, ls, wall_height))
                continue
            bmin, bmax = _bounds(s.walls, s.footprint_parts, extras.get(s.id, ()))
            level = Level(
                id=lid, name=ls.name, index=ls.index, elevation=ls.elevation,
                elevation_source=ls.elevation_source,
                height=ls.height or wall_height, placement=ls.placement, title=ls.title,
                designation=ls.designation,
                evidence=list(s.evidence) + list(ls.evidence),
                confidence=ls.confidence, building_id=bid,
                walls=s.walls, rooms=s.rooms, spaces=s.spaces,
                openings=s.openings, nodes=s.nodes,
                footprint=s.footprint, footprint_holes=s.footprint_holes,
                footprint_parts=s.footprint_parts,
                bounds_min=bmin, bounds_max=bmax,
                units=cad.units, source_path=os.path.abspath(path),
            )
            for w in level.walls:
                w.level_id = lid
                if ls.height:
                    w.height = ls.height
            for r in level.rooms + level.spaces:
                r.level_id = lid
            for o in level.openings:
                o.level_id = lid
            level.stats["structure"] = s.id
            drawn[lid] = level
            building.levels.append(level)
        building.levels.sort(key=lambda l: l.index)
        drawing.buildings.append(building)

    drawing.level_structure = {
        "status": plan.status,
        "reason": plan.reason,
        **plan.detail,
    }
    drawing.review = list(plan.review)
    for pair in part.close_pairs:
        drawing.review.append({
            "code": "CLOSE_STRUCTURES",
            "message": "structures %s and %s are only %.2f m apart; they were "
                       "kept as separate structures because their walls do not "
                       "meet" % (pair["structures"][0], pair["structures"][1],
                                 pair["gap_m"]),
            "structures": list(pair["structures"])})
    drawing.unassigned = list(part.unassigned)
    for s, reason in plan.dropped:
        drawing.unassigned.append({
            "wall_ids": [w.id for w in s.walls],
            "length_m": round(sum(w.length for w in s.walls), 2),
            "reason": reason,
        })
    if drawing.unassigned:
        total = sum(float(u["length_m"]) for u in drawing.unassigned)
        drawing.review.append({
            "code": "UNASSIGNED_WALLS",
            "message": "%.1f m of wall in %d group(s) belongs to no building and "
                       "was not built" % (total, len(drawing.unassigned))})
    return drawing


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def describe(drawing: Drawing) -> List[str]:
    """Human-readable account of a reconstruction, one line per fact."""
    s = drawing.summary()
    lines = []
    u = drawing.units
    lines.append("units      %s (%s, confidence %.2f)" % (
        u.unit_name, u.method, u.confidence) if u else "units      ?")
    lines.append("buildings  %d   levels %d   status %s   level structure %s" % (
        s["buildings"], s["levels"], s.get("status"), s.get("level_structure")))
    q = drawing.validation.get("quality") or {}
    if q:
        lines.append("quality    confidence %.2f (unit %.2f, scale %.2f)   openings %s" % (
            q.get("confidence", 0.0), q.get("unit_confidence", 0.0),
            q.get("scale_confidence", 0.0), json.dumps(q.get("openings_by_class", {}))))
    for b in drawing.buildings:
        lines.append("  %s %s" % (b.id, b.name))
        for l in b.levels:
            if l.repeats:
                same = [x for x in b.levels if x.repeats == l.repeats]
                if l is same[0]:
                    lines.append("    %-8s repeated as %s, up to z=%.2f" % (
                        l.repeats, ", ".join(x.name for x in same[:3]) +
                        (" ... %s (%d in all)" % (same[-1].name, len(same))
                         if len(same) > 3 else ""), same[-1].elevation))
                continue
            ls = l.summary()
            lines.append("    %-8s %-18s %6.2f x %-6.2f m  z=%-5.2f walls %-4d rooms %-4d "
                         "doors %-3d windows %-3d%s" % (
                             l.id, l.name, l.width, l.depth, l.elevation,
                             ls["walls"], ls["rooms"], ls["doors"], ls["windows"],
                             ("  title %r" % l.title) if l.title else ""))
    for item in drawing.review[:8]:
        lines.append("  review: [%s] %s" % (item.get("code"), item.get("message")))
    return lines


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="modules.recon.pipeline",
        description="Reconstruct a validated architectural model from a DXF. "
                    "Deterministic and CPU-only: no API key, no network.")
    parser.add_argument("dxf", help="input DXF file")
    parser.add_argument("output", nargs="?", default=None,
                        help="where to write building.json "
                             "(default: alongside the DXF)")
    parser.add_argument("--wall-height", type=float, default=DEFAULT_WALL_HEIGHT,
                        help="storey height in metres (default: %(default)s)")
    parser.add_argument("--scale", type=float, default=None,
                        help="override unit resolution: metres per drawing unit")
    parser.add_argument("--diagnostics", default=None,
                        help="directory to write the diagnostics bundle into")
    parser.add_argument("--no-strict", action="store_true",
                        help="report validation failures instead of refusing")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    out = args.output or os.path.splitext(args.dxf)[0] + ".building.json"
    try:
        drawing = reconstruct(
            args.dxf, wall_height=args.wall_height, user_scale=args.scale,
            diagnostics_dir=args.diagnostics, strict=not args.no_strict)
    except ReconstructionError as exc:
        print("RECONSTRUCTION FAILED (%s): %s" % (exc.stage, exc), file=sys.stderr)
        for f in exc.failures:
            print("  - %s" % f, file=sys.stderr)
        if args.diagnostics:
            print("  diagnostics written to %s" % args.diagnostics, file=sys.stderr)
        return 2

    drawing.to_json(out)
    if not args.quiet:
        print("ArchX3D reconstruction (CPU / offline)")
        print("  source     %s" % os.path.basename(args.dxf))
        for line in describe(drawing):
            print("  " + line)
        for w in drawing.validation.get("warnings", [])[:6]:
            print("    ! %s" % w)
        print("  written    %s" % out)
        print("  timings    %s" % json.dumps(drawing.timings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
