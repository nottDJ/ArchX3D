"""
Furnishing storeys that repeat a plan: done once, right on every one of them.
"""

from __future__ import annotations

import json
import math
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "modules"))

from furnish import furnisher, repeat_storeys  # noqa: E402
from furnish.placement import point_in_polygon, rects_overlap  # noqa: E402
from vision import pipeline as vision  # noqa: E402
from vision.schema import SceneGraph, validate_graph  # noqa: E402

from modules.recon import compat  # noqa: E402
from modules.recon.pipeline import reconstruct  # noqa: E402
from storey_sheets import plate, risers, sheet  # noqa: E402

CORE = (6.0, 3.0)
NAMES = [("BEDROOM", (2.0, 7.0)), ("LIVING", (9.0, 10.5)), ("KITCHEN", (14.0, 6.0))]


def quiet(*_a, **_k):
    pass


def geometry_of(d):
    return json.loads(json.dumps(compat.to_geometry_json(d)))


def analyse(geometry, **kw):
    return vision.analyse([], geometry, vision.PipelineConfig(wall_height=3.0, **kw),
                          log=quiet).graph


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """Ground floor without a stair, five storeys of one plan with one, a roof."""
    path = tmp_path_factory.mktemp("f") / "f.dxf"
    plan = dict(walls=plate(16, 12, core=CORE, cross=(4.0, 12.0)), notes=NAMES)
    d = reconstruct(sheet(path, [
        dict(plan, title="GROUND FLOOR PLAN"),
        dict(plan, title="TYPICAL FLOOR PLAN (1ST TO 5TH FLOOR)", at=(22, 0), stairs=risers(CORE)),
        dict(plan, title="TERRACE FLOOR PLAN", at=(44, 0))]), wall_height=3.0)
    geometry = geometry_of(d)
    return d, geometry, analyse(geometry)


def of(level, items):
    rooms = {r.id for r in level.rooms}
    return {x.id: x for x in items if x.room_id in rooms}


class TestCopies:
    def test_every_room_of_every_storey_is_in_the_graph_once(self, built):
        d, _g, graph = built
        assert len(d.buildings[0].levels) == 7
        assert sorted(r.id for r in graph.rooms) == sorted(r.id for r in d.rooms)
        for items in (graph.objects, graph.lights, graph.openings):
            ids = [x.id for x in items]
            assert ids and len(ids) == len(set(ids))
        assert not validate_graph(graph)

    def test_a_copy_is_furnished_exactly_as_its_original(self, built):
        d, _g, graph = built
        first = d.level("b1.l1")
        plan = of(first, graph.objects)
        assert len(plan) >= 5
        for level in d.levels():
            if not level.repeats:
                continue
            end = "." + level.id.split(".")[1]
            mine = of(level, graph.objects)
            assert len(mine) == len(plan)
            for o in plan.values():
                room, rest = o.id.split("__", 1)
                copy = mine["%s%s__%s" % (room, end, rest)]
                same = ("category", "rotation_z", "asset", "color_hex", "material", "support",
                        "position", "dimensions")
                assert all(getattr(copy, k) == getattr(o, k) for k in same)
                assert copy.position is not o.position, "editing one must not move the other"
                if o.support_id:
                    assert copy.support_id in mine
            assert len(of(level, graph.lights)) == len(of(first, graph.lights))

    def test_relations_stay_on_their_own_storey(self, built):
        d, _g, graph = built
        room = {o.id: o.room_id for o in graph.objects}
        storey = {r.id: l.id for l in d.levels() for r in l.rooms}
        assert graph.relationships
        for r in graph.relationships:
            assert storey[room[r.subject]] == storey[room[r.object]]
        for r in graph.rooms:
            assert {storey[c] for c in r.connected_to} <= {storey[r.id]}

    def test_it_survives_the_file_and_is_not_done_twice(self, built):
        _d, geometry, graph = built
        again = SceneGraph.from_dict(json.loads(json.dumps(graph.to_dict())))
        before = len(again.objects)
        assert repeat_storeys(again, geometry)["storeys"] == 0
        assert len(again.objects) == before == len(graph.objects)

    def test_rooms_are_there_when_furnishing_is_off(self, built):
        d, geometry, _graph = built
        bare = analyse(geometry, furnish=False)
        assert not bare.objects and len(bare.rooms) == len(d.rooms)

    def test_the_top_storeys_lamps_hang_from_its_own_ceiling(self, tmp_path):
        plan = dict(walls=plate(10, 8), notes=[("BEDROOM", (2.0, 5.0))])
        d = reconstruct(sheet(tmp_path / "a.dxf", [
            dict(plan, title="GROUND FLOOR PLAN"),
            dict(plan, title="1ST TO 3RD FLOOR PLAN", at=(16, 0))]), wall_height=3.0)
        graph = analyse(geometry_of(d))
        heights = {l.index: {x.position.z for x in of(l, graph.lights).values()
                             if x.mounting == "ceiling"} for l in d.levels()}
        assert heights[1] == heights[2] and heights[1]
        assert max(heights[3]) == pytest.approx(max(heights[1]) + compat.CEILING_DROP)


class TestNothingIsInTheWay:
    def test_doors_and_stairs_are_clear_on_every_storey(self, built):
        d, _g, graph = built
        levels = d.buildings[0].levels
        checked = 0
        for n, level in enumerate(levels):
            standing = [o for o in of(level, graph.objects).values()
                        if o.support == "floor" and o.dimensions.height > 0.1]
            assert standing, level.id
            walls = {w.id: w for w in level.walls}
            for o in level.openings:
                if o.kind == "window":
                    continue
                # A person's width straight through the door, half a metre each way.
                w = walls[o.wall_id]
                (ux, uy), (nx, ny) = w.direction, w.normal
                half, reach = min(o.width, 0.8) / 2.0, w.thickness / 2.0 + 0.5
                way = [(o.position[0] + ux * a + nx * b, o.position[1] + uy * a + ny * b)
                       for a, b in ((-half, -reach), (half, -reach), (half, reach), (-half, reach))]
                for thing in standing:
                    assert not rects_overlap(way, thing.footprint_corners()), \
                        (level.id, o.id, thing.id)
                checked += 1
            wells = [s.void for s in level.stairs]
            if n:
                below = levels[n - 1]
                dx = below.placement[0] - level.placement[0]
                dy = below.placement[1] - level.placement[1]
                wells += [[(x + dx, y + dy) for x, y in s.void] for s in below.stairs]
            for well in wells:
                for thing in standing:
                    assert not point_in_polygon((thing.position.x, thing.position.y), well), \
                        (level.id, thing.id)
        assert checked >= 7 * 3

    def test_the_plan_keeps_clear_what_any_of_its_storeys_needs(self, built):
        d, geometry, _graph = built
        rooms = {r["id"]: r for r in geometry["rooms"]}
        first = d.level("b1.l1")
        assert first.stairs and not d.level("b1.l0").stairs
        well = [r for r in first.rooms if compat.in_room(r, first)[0]]
        assert len(well) == 1
        # The hall round the core has it for a hole, and that is kept clear too.
        hall = next(r for r in first.rooms if r.holes)
        assert len(rooms[hall.id]["keep_clear"]) == len(hall.holes)
        for level in d.levels():
            if level.repeats:
                below = d.buildings[0].levels[level.index - 1]
                room = next(r for r in level.rooms
                            if r.id == well[0].id + "." + level.id.split(".")[1])
                for ring in compat.in_room(room, level, below)[0]:
                    assert ring in [[tuple(p) for p in r] for r in rooms[well[0].id]["keep_clear"]]


def test_thirty_storeys_are_furnished_by_furnishing_three_plans(tmp_path, monkeypatch):
    calls = []
    inner = furnisher._furnish_room

    def counted(graph, room, *a, **kw):
        calls.append(room.id)
        return inner(graph, room, *a, **kw)
    monkeypatch.setattr(furnisher, "_furnish_room", counted)
    plan = dict(walls=plate(10, 8), notes=[("BEDROOM", (2.0, 5.0)), ("LIVING", (7.0, 5.0))])
    d = reconstruct(sheet(tmp_path / "a.dxf", [
        dict(plan, title=t, at=(16 * n, 0)) for n, t in enumerate(
            ["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN (1ST TO 28TH FLOOR)", "TERRACE PLAN"])]),
        wall_height=3.0)
    graph = analyse(geometry_of(d))
    assert len(list(d.levels())) == 30 and len(graph.rooms) == 60
    assert len(calls) == len(set(calls)) == 6
    per_storey = {l.id: len(of(l, graph.objects)) for l in d.levels()}
    assert min(per_storey[l.id] for l in d.levels() if l.repeats) == per_storey["b1.l1"] > 0


def test_the_solver_places_the_same_with_its_short_cuts():
    """Boxes only rule out what the full measurement would rule out."""
    from furnish import placement as P
    space = P.RoomSpace(polygon=[(0, 0), (5, 0), (5, 4), (0, 4)], bounds_min=(0, 0),
                        bounds_max=(5, 4), walls=[((0, 0), (5, 0)), ((5, 0), (5, 4)),
                                                  ((5, 4), (0, 4)), ((0, 4), (0, 0))],
                        doors=[((1.0, 0.0), 0.9)], windows=[((5.0, 2.0), 1.5)])
    solver = P.Solver(space)
    solver.place("bed", (1.6, 2.0, 0.5), 1.0)
    solver.place("wardrobe", (1.5, 0.6, 2.0), 1.0)
    for i in range(60):
        at, turn, size = ((i * 0.37) % 5, (i * 0.23) % 4), (i * 31) % 180, (0.8, 0.5, 0.9)
        corners = P.rect_corners(*at, size[0], size[1], turn)
        assert solver._collides(corners, 0.9) == any(
            P.rects_overlap(corners, o.corners) for o in solver.obstacles)
        nearest = min(P._rect_distance(corners, o.corners) for o in solver.obstacles)
        assert solver._circulation_margin(at, turn, size) == pytest.approx(
            min(1.0, nearest / P.MIN_CIRCULATION_M), abs=1e-12)
    assert math.isclose(solver.obstacles[0].box[2] - solver.obstacles[0].box[0], 0.9)
