"""
Furnished rooms, audited as geometry.

The furnishing programme decides *what* goes in a room; these tests look at
*where it ended up*, on a real drawing, the way a person walking the model
would: nothing standing inside something else, nothing poking through a wall.

The first audit of a real build found both bedside tables in every bedroom at
the same coordinates — each had independently chosen the side of the bed
nearer its own starting guess — and halfway down the mattress rather than at
its head. That is pinned here, with the audit itself kept as the regression.
"""

from __future__ import annotations

import json
import math
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "modules"))

REAL_PLAN = os.path.join(ROOT, "tests", "fixtures", "real", "final_plan_19th_may.dxf")
APARTMENT = os.path.join(ROOT, "tests", "fixtures", "apartment.dxf")


def _furnished(path, tmp_path):
    """Reconstruct and furnish a drawing exactly as the wizard does, offline."""
    from recon import compat
    from recon.pipeline import reconstruct
    from vision import pipeline

    model = reconstruct(path, wall_height=3.0)
    geometry_path = tmp_path / "geometry.json"
    compat.write_geometry_json(model, str(geometry_path))
    with open(geometry_path, "r", encoding="utf-8") as fh:
        geometry = json.load(fh)
    result = pipeline.analyse([], geometry, pipeline.PipelineConfig(wall_height=3.0),
                              log=lambda *a: None)
    return json.loads(json.dumps(result.graph.to_dict()))


def _footprint(obj):
    from shapely import affinity
    from shapely.geometry import box

    d, p = obj["dimensions"], obj["position"]
    rect = box(-d["width"] / 2, -d["depth"] / 2, d["width"] / 2, d["depth"] / 2)
    return affinity.translate(affinity.rotate(rect, obj.get("rotation_z", 0), origin=(0, 0)),
                              p["x"], p["y"])


def _standing(graph):
    """Objects that occupy floor: not rugs, and not things resting on others."""
    return [o for o in graph["objects"]
            if not o.get("uncertain") and o.get("support", "floor") == "floor"
            and o["category"] != "rug"]


@pytest.fixture(scope="module", params=[REAL_PLAN, APARTMENT], ids=["two-storey", "apartment"])
def graph(request, tmp_path_factory):
    return _furnished(request.param, tmp_path_factory.mktemp("furnish"))


def test_no_two_pieces_of_furniture_stand_in_the_same_place(graph):
    standing = _standing(graph)
    assert len(standing) >= 10, "the drawing was furnished"
    clashes = []
    for i, a in enumerate(standing):
        shape = _footprint(a)
        for b in standing[i + 1:]:
            if a.get("room_id") != b.get("room_id"):
                continue
            overlap = shape.intersection(_footprint(b)).area
            if overlap > 0.02:
                clashes.append((a["id"], b["id"], round(overlap, 3)))
    assert clashes == []


def test_furniture_stays_inside_its_room(graph):
    from shapely.geometry import Polygon

    rooms = {r["id"]: Polygon(r["polygon"]).buffer(0.03)
             for r in graph["rooms"] if len(r.get("polygon", [])) >= 3}
    outside = []
    for obj in _standing(graph):
        room = rooms.get(obj.get("room_id"))
        if room is None:
            continue
        shape = _footprint(obj)
        inside = shape.intersection(room).area / shape.area
        if inside < 0.9:
            outside.append((obj["id"], round(inside, 2)))
    assert outside == []


def test_bedside_tables_flank_the_bed_at_its_head(graph):
    by_room = {}
    for obj in graph["objects"]:
        by_room.setdefault(obj.get("room_id"), []).append(obj)

    checked = 0
    for objects in by_room.values():
        beds = [o for o in objects if o["category"] == "bed"]
        tables = [o for o in objects if o["category"] == "bedside_table"]
        if len(beds) != 1 or not tables:
            continue
        bed = beds[0]
        theta = math.radians(bed["rotation_z"])
        across = (math.cos(theta), math.sin(theta))        # along the bed's width
        back = (math.sin(theta), -math.cos(theta))         # toward the headboard
        sides = []
        for table in tables:
            dx = table["position"]["x"] - bed["position"]["x"]
            dy = table["position"]["y"] - bed["position"]["y"]
            sides.append(dx * across[0] + dy * across[1])
            # Level with the head of the bed, give or take the room's walls.
            toward_head = dx * back[0] + dy * back[1]
            assert toward_head > 0.2, (table["id"], toward_head)
        if len(tables) == 2:
            assert sides[0] * sides[1] < 0, "one on each side, not both on one"
        # A bed in a corner has one free side, and then one table: the second
        # is left out rather than stood somewhere else in the room.
        assert len(tables) <= 2
        checked += 1
    if any(o["category"] == "bed" for o in graph["objects"]):
        assert checked >= 1, "at least one bed with a bedside table was examined"


def test_a_second_companion_takes_the_free_side():
    """The rule itself, without a drawing: two tables beside one bed."""
    from vision import relations
    from vision.schema import Dimensions, Relationship, SceneObject, Vec3

    class Room:
        def contains(self, point):
            return True

        def clamp_inside(self, point, margin=0.0):
            return point

    def obj(oid, category, x, y, w, d):
        return SceneObject(id=oid, category=category, position=Vec3(x, y, 0.0),
                           dimensions=Dimensions(w, d, 0.5), rotation_z=0.0)

    bed = obj("bed", "bed", 5.0, 5.0, 1.6, 2.0)
    # Both start on the same side of the bed, as the solver left them.
    left, right = obj("t0", "bedside_table", 3.0, 5.0, 0.45, 0.4), \
        obj("t1", "bedside_table", 3.2, 5.1, 0.45, 0.4)
    relations.apply_relationships(
        [bed, left, right],
        [Relationship(subject="t0", predicate="beside", object="bed"),
         Relationship(subject="t1", predicate="beside", object="bed")],
        Room())

    assert math.dist((left.position.x, left.position.y),
                     (right.position.x, right.position.y)) > 1.6
    assert (left.position.x - 5.0) * (right.position.x - 5.0) < 0
    # Rotation 0: the front faces +Y, so the head of the bed is toward -Y.
    assert left.position.y == pytest.approx(5.0 - (2.0 - 0.4) / 2)
    assert right.position.y == pytest.approx(left.position.y)


# ---------------------------------------------------------------------------
# Doors, windows and walls
# ---------------------------------------------------------------------------


def _near_wall_zone(graph, opening, reach):
    """Floor within ``reach`` of an opening, across the opening's width."""
    from shapely.geometry import LineString, Point

    at = Point(opening["position"]["x"], opening["position"]["y"])
    lines = [LineString([w["start"], w["end"]]) for w in graph["walls"]]
    (x0, y0), (x1, y1) = min(lines, key=lambda line: line.distance(at)).coords
    length = math.hypot(x1 - x0, y1 - y0)
    ux, uy = (x1 - x0) / length, (y1 - y0) / length
    half = opening["width"] / 2 - 0.05
    return LineString([(at.x - ux * half, at.y - uy * half),
                       (at.x + ux * half, at.y + uy * half)]).buffer(reach, cap_style=2)


@pytest.fixture(scope="module", params=[APARTMENT, REAL_PLAN], ids=["apartment", "real"])
def furnished(request, tmp_path_factory):
    return _furnished(request.param, tmp_path_factory.mktemp("plan"))


def test_the_scene_knows_its_doors_and_windows_without_photographs(furnished):
    kinds = {o["kind"] for o in furnished["openings"]}
    assert {"door", "window"} <= kinds


def test_no_door_is_blocked_from_either_side(furnished):
    doors = [_near_wall_zone(furnished, o, 0.6)
             for o in furnished["openings"] if o["kind"] == "door"]
    for obj in furnished["objects"]:
        if obj["category"] in ("rug", "chair", "dining_chair", "office_chair"):
            continue
        for door in doors:
            assert _footprint(obj).intersection(door).area < 0.03, obj["id"]


def test_nothing_tall_stands_across_a_window(furnished):
    windows = [_near_wall_zone(furnished, o, 0.4)
               for o in furnished["openings"] if o["kind"] == "window"]
    for obj in furnished["objects"]:
        if obj["support"] == "on_object" or obj["dimensions"]["height"] <= 1.1:
            continue
        for window in windows:
            assert _footprint(obj).intersection(window).area < 0.03, obj["id"]


def test_wall_items_hang_on_a_wall_at_eye_level(furnished):
    from shapely.geometry import Point, Polygon

    rooms = {r["id"]: Polygon(r["polygon"]) for r in furnished["rooms"]}
    hung = [o for o in furnished["objects"] if o["support"] == "wall"]
    assert hung
    for obj in hung:
        at = Point(obj["position"]["x"], obj["position"]["y"])
        assert rooms[obj["room_id"]].exterior.distance(at) < 0.3, obj["id"]
        middle = obj["position"]["z"] + obj["dimensions"]["height"] / 2
        assert 1.0 < middle < 2.4, obj["id"]


def test_a_coffee_table_is_square_to_its_sofa(furnished):
    by_room = {}
    for obj in furnished["objects"]:
        by_room.setdefault(obj["room_id"], {})[obj["category"]] = obj
    for contents in by_room.values():
        if {"sofa", "coffee_table"} <= contents.keys():
            turn = contents["sofa"]["rotation_z"] - contents["coffee_table"]["rotation_z"]
            assert min(turn % 90, 90 - turn % 90) < 1


def test_a_bathroom_has_its_fittings(tmp_path):
    graph = _furnished(APARTMENT, tmp_path)
    bathrooms = {r["id"] for r in graph["rooms"] if r["room_type"] == "bathroom"}
    assert bathrooms
    fitted = {o["category"] for o in graph["objects"] if o["room_id"] in bathrooms}
    assert {"toilet", "sink", "shower"} <= fitted
