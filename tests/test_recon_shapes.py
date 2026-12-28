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
    "s23_glass_without_mullions": 5e-4, "s24_glass_that_is_no_wall": EXACT,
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
