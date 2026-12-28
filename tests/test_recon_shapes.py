"""Buildings that are not made of right angles (see fixtures/make_shapes.py).

Every number here is the truth's, not the engine's: the generator writes the
geometry it drew beside each drawing.
"""
import json
import math
import os
import sys

import pytest

from modules.recon import curves as CV
from modules.recon import spaces as SP
from modules.recon import validate as V
from modules.recon import walls as W
from modules.recon.ir import Opening, Wall, drawing_from_dict
from modules.recon.metrics import evaluate
from modules.recon.pipeline import reconstruct

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
SHAPES = os.path.join(FIXTURES, "shapes")
sys.path.insert(0, FIXTURES)
import make_shapes as M  # noqa: E402

_built = {}


def model(name, **kw):
    """``(drawing, truth, metrics)`` of a shape, reconstructed once."""
    key = (name, tuple(sorted(kw.items())))
    if key not in _built:
        path = os.path.join(SHAPES, name + ".dxf")
        with open(path[:-4] + ".truth.json", encoding="utf-8") as fh:
            truth = json.load(fh)
        d = reconstruct(path, **kw)
        _built[key] = (d, truth, evaluate(d, truth))
    return _built[key]


def at(d, p):
    return (p[0] - d.origin_offset[0], p[1] - d.origin_offset[1])


#: name -> the largest area error of any room, as a share. Straight walls are
#: exact to the rounding of the file; a curve is a chain of chords, and its
#: openings are flat.
EXACT, CURVED = 1e-4, 0.008
SHEETS = {
    "s01_apse": CURVED, "s02_bulged_polylines": CURVED, "s03_round_tower": CURVED,
    "s04_curved_corridor": CURVED, "s05_hexagon": EXACT, "s06_bay_windows": EXACT,
    "s07_diagonal_walls": EXACT, "s12_thin_partitions": EXACT, "s13_cavity_wall": EXACT,
    "s14_plaster_lines": EXACT, "s15_insulated_wall": EXACT, "s16_poche": EXACT,
    "s19_full_sheet": EXACT, "s21_shopfront": 0.002, "s22_curtain_wall": 5e-4,
    "s23_glass_without_mullions": 5e-4, "s08_courtyard": 3e-4, "s09_shafts": EXACT,
    "s25_courtyard_in_second_part": 5e-4, "s26_lift_in_the_middle": EXACT,
    "s27_stilt_parking": EXACT, "s28_great_hall": EXACT, "s24_glass_that_is_no_wall": EXACT,
}


@pytest.mark.parametrize("name", sorted(SHEETS))
def test_every_room_door_and_window_is_found_and_nothing_else(name):
    d, truth, m = model(name)
    assert d.validation["ok"], d.validation["errors"]
    assert m["structure"]["buildings_found"] == 1 and m["structure"]["levels_found"] == 1
    r = m["regions"]
    assert (r["matched"], r["reported"], r["supported"]) == (r["truth"],) * 3
    assert r["p95_area_error"] <= SHEETS[name]
    for kind in ("door", "window"):
        o = m["openings"][kind]
        assert o["true_positive"] == o["truth"] == o["reported"], (kind, o)
    assert m["openings"]["spurious_openings"] == 0
    assert m["footprint"]["iou"] >= 1.0 - SHEETS[name]
    assert m["walls"]["recall"] >= 0.995


class TestCurvedWalls:
    @pytest.mark.parametrize("name,radii", [
        ("s01_apse", {3.0}), ("s02_bulged_polylines", {3.0}), ("s03_round_tower", {4.0}),
        ("s04_curved_corridor", {12.0, 7.5, 5.7})])
    def test_the_chords_stand_on_the_circle_that_was_drawn(self, name, radii):
        d, _truth, _m = model(name)
        chords = [w for w in d.walls if w.curve]
        by_curve = {}
        for w in chords:
            by_curve.setdefault(w.curve, []).append(w)
        found = set()
        for run in by_curve.values():
            # The two loose ends run on along the last chord into the corner.
            pts = [w.start for w in run[1:]]
            centre, r = CV._circle_through(pts)
            found.add(round(r, 2))
            assert max(abs(math.dist(centre, p) - r) for p in pts) < 0.002
        assert found == radii

    def test_a_chain_has_no_gap_in_it_and_one_thickness(self):
        d, _t, _m = model("s04_curved_corridor")
        by_curve = {}
        for w in d.walls:
            if w.curve:
                by_curve.setdefault(w.curve, []).append(w)
        for run in by_curve.values():
            assert len({round(w.thickness, 4) for w in run}) == 1
            for a, b in zip(run, run[1:]):
                assert a.end == b.start

    def test_no_face_is_far_from_its_arc(self):
        d, _t, _m = model("s03_round_tower")
        openings = {o.wall_id for o in d.openings}
        cx, cy = at(d, (0.0, 0.0))
        for w in d.walls:
            if w.curve and w.id not in openings:
                off = 4.0 - math.dist(w.midpoint, (cx, cy))
                assert -1e-6 <= off <= CV.CHORD_TOL

    def test_an_opening_in_a_curve_has_one_chord_from_jamb_to_jamb(self):
        d, truth, _m = model("s01_apse")
        for o in truth["openings"]:
            if o["centre"][0] < 8.5:
                continue
            got = min(d.openings, key=lambda q: math.dist(q.position, at(d, o["centre"])))
            wall = next(w for w in d.walls if w.id == got.wall_id)
            assert wall.curve and wall.length == pytest.approx(o["width"], abs=0.002)
            assert got.width == pytest.approx(o["width"], abs=0.002)

    def test_the_curve_id_survives_a_round_trip_and_its_absence_is_read(self):
        d, _t, _m = model("s01_apse")
        data = d.as_dict()
        again = drawing_from_dict(json.loads(json.dumps(data)))
        assert [w.curve for w in again.walls] == [w.curve for w in d.walls]
        for level in (l for b in data["buildings"] for l in b["levels"]):
            for w in level["walls"]:
                w.pop("curve")
        assert {w.curve for w in drawing_from_dict(data).walls} == {None}

    def test_a_dodecagon_is_twelve_flat_walls(self):
        pts = [(4 * math.cos(math.radians(30 * k)), 4 * math.sin(math.radians(30 * k)))
               for k in range(13)]
        assert CV._runs_on_circles(pts) == []


class TestThickAndThinWalls:
    def test_stone_walls_are_as_thick_as_they_are_drawn(self):
        d, truth, m = model("s11_stone_700")
        assert {round(w.thickness, 3) for w in d.walls} == {0.7, 0.5}
        assert m["regions"]["matched"] == 2 and m["regions"]["p95_area_error"] < EXACT
        # Two doors and three windows are five holes, whatever they are called.
        assert len(d.openings) == len(truth["openings"]) == 5

    def test_thin_partitions_keep_their_thickness(self):
        d, _t, _m = model("s12_thin_partitions")
        assert {round(w.thickness, 3) for w in d.walls} == {0.2, 0.05, 0.038}

    @pytest.mark.parametrize("name,outer", [
        ("s13_cavity_wall", 0.26), ("s14_plaster_lines", 0.27), ("s15_insulated_wall", 0.35)])
    def test_a_wall_in_layers_is_one_wall(self, name, outer):
        d, _t, _m = model(name)
        assert len(d.walls) == 5
        assert sorted(round(w.thickness, 3) for w in d.walls)[1:] == [outer] * 4

    def test_the_party_wall_of_a_semi_is_built(self):
        """700 mm of masonry between two houses used to be dropped as too thick,
        and the rooms either side of it ran together."""
        path = os.path.join(os.path.dirname(FIXTURES), "corpus", "multistorey", "bsc_duplex_A.dxf")
        with open(path[:-4] + ".truth.json", encoding="utf-8") as fh:
            truth = json.load(fh)
        m = evaluate(reconstruct(path), truth)
        assert m["walls"]["recall"] > 0.99
        assert m["regions"]["matched"] == m["regions"]["truth"] == 14


class TestWallsOfGlass:
    def panes(self, d):
        return [o for o in d.openings if o.evidence == "glazed wall"]

    @pytest.mark.parametrize("name", ["s21_shopfront", "s22_curtain_wall"])
    def test_every_pane_is_where_the_mullions_put_it(self, name):
        d, truth, _m = model(name)
        panes = self.panes(d)
        assert len(panes) == len(truth["panes"])
        for x, y, width in truth["panes"]:
            got = min(panes, key=lambda o: math.dist(o.position, at(d, (x, y))))
            assert math.dist(got.position, at(d, (x, y))) < 0.004
            assert got.width == pytest.approx(width, abs=0.006)
        assert not [w for w in d.warnings if "mullion" in w]

    def test_a_door_in_a_shopfront_keeps_its_place(self):
        d, _t, _m = model("s21_shopfront")
        door = min((o for o in d.openings if o.classification == "door"),
                   key=lambda o: math.dist(o.position, at(d, (3.0, 0.0))))
        assert math.dist(door.position, at(d, (3.0, 0.0))) < 0.01
        assert door.width == pytest.approx(0.9, abs=0.005)
        lo, hi = door.offset - door.width / 2, door.offset + door.width / 2
        for o in d.openings:
            if o is not door and o.wall_id == door.wall_id:
                assert o.offset + o.width / 2 <= lo + 1e-6 or o.offset - o.width / 2 >= hi - 1e-6

    def test_glass_round_a_corner_is_two_walls_that_meet(self):
        d, _t, _m = model("s21_shopfront")
        glass = [w for w in d.walls if any(o.wall_id == w.id for o in self.panes(d))]
        assert len(glass) == 2
        corner = at(d, (14.0, 0.0))
        assert all(min(math.dist(corner, p) for p in (w.start, w.end)) < 0.01 for w in glass)

    def test_bays_are_assumed_only_where_no_mullion_is_drawn_and_it_is_said(self):
        d, _t, _m = model("s23_glass_without_mullions")
        panes = self.panes(d)
        assert len({o.width for o in panes}) == 1 and len(panes) == 6
        assert any("without mullions" in w and "assumed" in w for w in d.warnings)

    def test_windows_legends_sills_and_parked_panels_are_not_walls(self):
        d, _t, _m = model("s24_glass_that_is_no_wall")
        assert d.stats["walls"]["glazed_walls"] == 0 and not self.panes(d)
        assert len(d.walls) == 5

    @pytest.mark.parametrize("height", [1.5, 2.2, 3.0])
    def test_the_glass_stops_under_the_storey_above(self, height):
        d, _t, _m = model("s22_curtain_wall", wall_height=height)
        heads = {o.sill_height + o.height for o in self.panes(d)}
        assert len(heads) == 1 and heads.pop() < height

    def test_ids_are_new_when_the_numbers_have_holes_in_them(self):
        wall = Wall(id="w1", start=(0.0, 0.0), end=(6.0, 0.0), thickness=0.05)
        old = [Opening(id=i, kind="door", wall_id=w, position=(p, 0.0), offset=p, width=0.9,
                       height=2.0, sill_height=0.0, thickness=0.05)
               for i, w, p in (("o9", "w1", 3.0), ("o4", "w7", 1.0))]
        new = W.glaze([wall], {"w1": (None, None)}, old)
        ids = [o.id for o in old + new]
        assert len(new) >= 2 and len(set(ids)) == len(ids)
        assert all(abs(o.offset - 3.0) >= (o.width + 0.9) / 2 - 1e-6 for o in new)

    def test_a_window_read_in_the_glass_gives_way_to_the_panes(self):
        wall = Wall(id="w1", start=(0.0, 0.0), end=(4.0, 0.0), thickness=0.05, opening_ids=["o1"])
        old = [Opening(id="o1", kind="window", wall_id="w1", position=(2.0, 0.0), offset=2.0,
                       width=2.4, height=1.2, sill_height=0.9, thickness=0.05)]
        new = W.glaze([wall], {"w1": (((0.0, 0.0), (4.0, 0.0)), None)}, old)
        assert old == [] and wall.opening_ids == [o.id for o in new]


def spaces(d):
    return [s for l in d.levels() for s in l.spaces]


class TestSpacesThatAreNotRooms:
    @pytest.mark.parametrize("text", [
        "LIFT", "LIFT 1", "Lift No. 2", "LIFT SHAFT", "PASSENGER LIFT", "ELEV.", "FIRE LIFT",
        "LIFT 1500X1500", "DUCT", "A/C DUCT", "PLUMBING SHAFT", "ELEC. DUCT", "O.T.S. DUCT"])
    def test_names_of_shafts(self, text):
        assert SP.kind_of_name(text) == SP.SHAFT

    @pytest.mark.parametrize("text", [
        "COURT YARD", "COURTYARD", "INNER COURT", "OPEN TO SKY", "O.T.S.", "OTS",
        "LIGHT WELL", "COURTYARD OPEN TO SKY"])
    def test_names_of_courts(self, text):
        assert SP.kind_of_name(text) == SP.COURTYARD

    @pytest.mark.parametrize("text", [
        "LIFT LOBBY", "DUCT ROOM", "LIFT MACHINE ROOM", "FORECOURT", "TENNIS COURT",
        "FOOD COURT", "COURT", "COURT ROOM", "OPEN TO SKY TERRACE", "STAIR WELL",
        "SHAFTESBURY SUITE", "OPEN KITCHEN", "WATER", ""])
    def test_names_of_neither(self, text):
        assert SP.kind_of_name(text) is None

    def test_a_court_is_a_hole_in_the_floor(self):
        d, truth, _m = model("s08_courtyard")
        level = next(d.levels())
        assert [(s.room_type, s.is_exterior) for s in level.spaces] == [("courtyard", True)]
        assert len(level.footprint_holes) == 1
        assert level.footprint_area == pytest.approx(truth["footprint_area_m2"], rel=1e-4)

    def test_a_window_onto_the_court_looks_outside(self):
        d, _t, _m = model("s08_courtyard")
        centre = at(d, (7.0, 6.0))
        onto = [o for o in d.openings if math.dist(o.position, centre) < 2.6]
        assert len(onto) == 4 and all(len(o.rooms) == 1 for o in onto)

    def test_shafts_are_floored_and_a_light_well_is_not(self):
        d, _t, _m = model("s09_shafts")
        level = next(d.levels())
        assert sorted(s.room_type for s in level.spaces) == ["courtyard"] + ["shaft"] * 3
        from shapely.geometry import Point, Polygon
        assert len(level.footprint_holes) == 1
        assert Polygon(level.footprint_holes[0]).contains(Point(at(d, (5.0, 8.0))))

    def test_a_court_in_the_smaller_part_is_listed_and_seen_by_validation(self):
        d, _t, m = model("s25_courtyard_in_second_part")
        level = next(d.levels())
        assert len(level.footprint_parts) == 2 and len(level.footprint_holes) == 1
        from shapely.geometry import Polygon
        hole = Polygon(level.footprint_holes[0]).representative_point()
        assert [Polygon(p).contains(hole) for p in level.footprint_parts] == [False, True]
        assert m["footprint"]["iou"] > 0.999
        # The hole is where the court is, so rooms fill nearly all of the rest.
        solid = sum(Polygon(p).area for p in level.footprint_parts) - Polygon(
            level.footprint_holes[0]).area
        coverage = V.validate(level).checks["area_coverage"]
        assert coverage == pytest.approx(level.floor_area / solid, abs=2e-3)

    def test_a_lift_in_the_middle_of_a_floor_leaves_no_hole(self):
        d, truth, _m = model("s26_lift_in_the_middle")
        level = next(d.levels())
        assert [s.room_type for s in level.spaces] == ["shaft"]
        assert level.footprint_holes == []
        assert level.footprint_area == pytest.approx(18.23 * 12.23, rel=1e-4)

    @pytest.mark.parametrize("name", [
        "s08_courtyard", "s09_shafts", "s25_courtyard_in_second_part", "s26_lift_in_the_middle"])
    def test_nothing_points_at_a_room_that_is_not_there(self, name):
        from modules.recon.compat import to_geometry_json
        d, _t, _m = model(name)
        rooms = {r.id for r in d.rooms}
        shut = {s.id for s in spaces(d)}
        assert shut and not rooms & shut
        openings = {o.id for o in d.openings}
        for o in d.openings:
            assert set(o.rooms) <= rooms
        for r in d.rooms:
            assert set(r.neighbour_ids) <= rooms and set(r.opening_ids) <= openings
        geometry = to_geometry_json(d)
        assert {r["id"] for r in geometry["rooms"]} == rooms
        assert all(set(o["rooms"]) <= rooms for o in geometry["openings"])
        assert set(d.source_evidence["links"]["rooms"]) == rooms
        assert set(d.source_evidence["links"]["spaces"]) == shut

    def test_spaces_survive_a_round_trip_and_an_older_file_has_none(self):
        d, _t, _m = model("s09_shafts")
        data = json.loads(json.dumps(d.as_dict()))
        again = drawing_from_dict(data)
        assert [(s.id, s.room_type, s.label, s.polygon) for s in spaces(again)] == \
            [(s.id, s.room_type, s.label, s.polygon) for s in spaces(d)]
        assert all(s.level_id == l.id for l in again.levels() for s in l.spaces)
        for b in data["buildings"]:
            for l in b["levels"]:
                l.pop("spaces")
        assert spaces(drawing_from_dict(data)) == []


def small_plan(tmp_path, mark):
    """Four named rooms and a 2 x 2 m cell with no door; ``mark`` draws in it."""
    s = M.Shape("cell")
    s.box(0, 0, 12, 8, 0.23), s.wall((0, 4), (12, 4), 0.115), s.wall((6, 0), (6, 8), 0.115)
    s.wall((10, 4), (10, 6), 0.115), s.wall((10, 6), (12, 6), 0.115)
    s.door((3, 4), t=0.115), s.door((8, 4), t=0.115), s.door((6, 2), 90, t=0.115)
    s.door((3, 0), 0, 1.0), s.window((9, 0)), s.window((3, 8)), s.window((8, 8))
    for n, p in (("LIVING", (3, 2)), ("KITCHEN", (9, 2)), ("BEDROOM", (3, 6)), ("STUDY", (8, 6))):
        s.name_room(n, p)
    s.outline()
    mark(s)
    return reconstruct(s.save(str(tmp_path)))


class TestOnlyOnEvidence:
    def test_a_closed_cell_with_no_name_stays_a_room_and_is_asked_about(self, tmp_path):
        d = small_plan(tmp_path, lambda s: None)
        assert len(d.rooms) == 5 and not spaces(d)
        cell = min(d.rooms, key=lambda r: r.area)
        asked = [r for r in d.review if r["code"] == "POSSIBLE_SHAFT"]
        assert [r["room"] for r in asked] == [cell.id]

    @pytest.mark.parametrize("mark", [
        lambda s: s.text("DUCT", (11, 5)),
        lambda s: (s.line((10.06, 4.06), (11.88, 5.94), "0"), s.line((10.06, 5.94), (11.88, 4.06), "0")),
        lambda s: s.rect(10.2, 4.2, 11.7, 5.8, "A-LIFT")], ids=["name", "cross", "layer"])
    def test_a_name_a_cross_or_a_lift_layer_says_it_is_a_shaft(self, tmp_path, mark):
        d = small_plan(tmp_path, mark)
        assert len(d.rooms) == 4 and [s.room_type for s in spaces(d)] == ["shaft"]
        assert not [r for r in d.review if r["code"] == "POSSIBLE_SHAFT"]

    @pytest.mark.parametrize("name", ["LIFT LOBBY", "DUCT ROOM", "FOOD COURT"])
    def test_a_room_that_only_mentions_one_stays_a_room(self, tmp_path, name):
        d = small_plan(tmp_path, lambda s: s.text(name, (11, 5), 0.15))
        assert len(d.rooms) == 5 and not spaces(d)

    def test_a_lift_drawn_in_a_named_room_does_not_take_the_room_away(self, tmp_path):
        d = small_plan(tmp_path, lambda s: s.text("LIFT", (1.0, 1.0)))
        assert "LIVING" in {r.label for r in d.rooms} and not spaces(d)

    def test_an_unnamed_court_is_asked_about_and_keeps_its_floor(self, tmp_path):
        s = M.courtyard()
        for e in list(s.msp.query("TEXT")):
            if e.dxf.text in ("COURTYARD", "OPEN TO SKY"):
                s.msp.delete_entity(e)
        d = reconstruct(s.save(str(tmp_path)))
        assert len(d.rooms) == 5 and not spaces(d)
        assert next(d.levels()).footprint_holes == []
        assert [r["code"] for r in d.review].count("POSSIBLE_COURTYARD") == 1


class TestVeryLargeSpaces:
    def test_eight_hundred_square_metres_of_parking_is_a_room(self):
        d, _t, _m = model("s27_stilt_parking")
        parking = next(r for r in d.rooms if r.label == "STILT PARKING")
        assert parking.area > 800.0 and len(parking.holes) == 1
        assert next(d.levels()).footprint_area == pytest.approx(40.23 * 23.23, rel=1e-4)

    def test_a_hall_needs_no_name_to_be_one(self):
        d, _t, _m = model("s28_great_hall")
        assert max(r.area for r in d.rooms) == pytest.approx(586.58, abs=0.05)

    def test_the_ground_inside_a_compound_wall_is_not_a_room(self):
        d = reconstruct(os.path.join(SHAPES, "s29_compound_wall.dxf"), strict=False)
        assert sorted(r.label for r in d.rooms) == ["BEDROOM", "LIVING"]
        assert all(r.area < 52.0 for r in d.rooms)


class TestLargeApartmentFloors:
    @pytest.mark.parametrize("flats,walls,rooms,doors,shut", [
        (24, 232, 247, 250, 6), (60, 574, 616, 625, 15)])
    def test_a_double_loaded_corridor_floor_is_exact(self, tmp_path, flats, walls, rooms,
                                                     doors, shut):
        """Ten rooms a flat, cores of a stair, two lifts and a duct between them."""
        path = M.apartment_floor(flats).save(str(tmp_path))
        with open(path[:-4] + ".truth.json", encoding="utf-8") as fh:
            truth = json.load(fh)
        assert len(truth["rooms"]) == rooms and len(truth["not_rooms"]) == shut
        d = reconstruct(path)
        m = evaluate(d, truth)
        assert d.validation["status"] == "VALID", d.validation["warnings"]
        assert (len(d.buildings), sum(1 for _ in d.levels()), len(d.walls)) == (1, 1, walls)
        r = m["regions"]
        assert (r["matched"], r["reported"], r["supported"]) == (rooms,) * 3
        assert r["p95_area_error"] < 2e-4 and m["footprint"]["iou"] > 0.9999
        assert len(spaces(d)) == shut and next(d.levels()).footprint_holes == []
        door, window = m["openings"]["door"], m["openings"]["window"]
        assert door["false_positive"] == window["false_positive"] == window["missed"] == 0
        # Lift doors carry no symbol, so each is a hole and not called a door.
        assert door["missed"] == m["openings"]["door_outcomes"]["unknown_opening"] == shut * 2 // 3
        named = {x["label"] for x in truth["rooms"]}
        assert {x.label for x in d.rooms} == named


#: Sheets the engine does not get right yet, and what goes wrong. Strict, so a
#: fix has to delete its line.
KNOWN_GAPS = {
    "s18_balconies": "a balcony behind a parapet is no room and no exterior space",
    "s20_sheet_one_layer": "an elevation and a section drawn on the wall layer: refused",
    "s29_compound_wall": "a compound wall drawn as a building's walls: refused",
}


@pytest.mark.parametrize("name", [
    pytest.param(n, marks=pytest.mark.xfail(reason=why, strict=True))
    for n, why in sorted(KNOWN_GAPS.items())])
def test_known_gaps(name):
    d = reconstruct(os.path.join(SHAPES, name + ".dxf"), strict=False)
    assert d.validation["ok"]
    if name == "s18_balconies":
        assert sum(1 for r in d.rooms if r.is_exterior) == 2
