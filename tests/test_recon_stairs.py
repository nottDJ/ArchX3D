"""
Stairs: read from the risers drawn, and climbing exactly from floor to floor.

Each sheet here is a two-storey house drawn side by side, so the right answer is
known: every tread is where its risers are, the last step is one riser below the
floor above, and the floor above is open over the stair and nowhere else.
"""

from __future__ import annotations

import json
import os

import ezdxf
import pytest
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

from modules import blender_build
from modules.recon import compat
from modules.recon.ir import drawing_from_dict
from modules.recon.pipeline import reconstruct

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SBA = os.path.join(ROOT, "uploads", "20260617_102040_sba.dxf")
T, G = 0.2, 0.3
DX = 20.0


def house(path, *, flights=((6.3, 10), (7.7, 10)), start=4.0, notes=(), titles=True,
          going=G, layer="A-STAIR", upper=True, door=(6.4, 7.3)):
    """A 10 x 8 m house with a stairwell 6.2-9.0 along its east side.

    ``flights`` are (x, risers): lines 1.2 m wide running up to y = start + 9
    goings, where the landing begins; a flight with fewer risers starts later.
    """
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 6
    msp = doc.modelspace()
    for n in range(2 if upper else 1):
        solid = box(0, 0, 10, 8).difference(box(T, T, 10 - T, 8 - T))
        solid = unary_union([solid, box(6.0, T, 6.2, 8 - T), box(9.0, T, 9.2, 8 - T)])
        solid = solid.difference(box(door[0], 0, door[1], T))
        solid = solid.difference(box(2, 0, 2.9, T))
        for part in getattr(solid, "geoms", [solid]):
            for ring in [part.exterior, *part.interiors]:
                msp.add_lwpolyline([(x + n * DX, y) for x, y in list(ring.coords)[:-1]],
                                   close=True, dxfattribs={"layer": "A-WALL"})
        far = start + 9 * going
        for x, risers in flights:
            for i in range(risers):
                y = far - i * going
                msp.add_line((x + n * DX, y), (x + 1.2 + n * DX, y), dxfattribs={"layer": layer})
        for text, (x, y) in notes:
            msp.add_text(text, height=0.15, dxfattribs={
                "layer": "A-TEXT", "insert": (x + n * DX, y)})
        if titles:
            msp.add_text(("GROUND FLOOR PLAN", "FIRST FLOOR PLAN")[n], height=0.4,
                         dxfattribs={"layer": "A-TEXT", "insert": (3 + n * DX, -1.2)})
    doc.saveas(path)
    return str(path)


def read(path, **kw):
    return reconstruct(path, wall_height=3.0, strict=False, **kw)


def left_out(d):
    return [r["message"] for r in d.review if r["code"] == "STAIR_NOT_BUILT"]


class TestDogLeg:
    def test_it_climbs_exactly_one_storey(self, tmp_path):
        d = read(house(tmp_path / "s.dxf"))
        ground, first = d.buildings[0].levels
        (stair,), ox = ground.stairs, d.origin_offset
        assert (stair.kind, stair.risers, first.stairs) == ("dog-leg", 20, [])
        assert stair.riser == pytest.approx(3.0 / 20)
        assert stair.rise == pytest.approx(first.elevation)
        tops = [s["top"] for s in stair.steps]
        assert tops == pytest.approx([0.15 * (i + 1) for i in range(19)])
        assert [i for i, s in enumerate(stair.steps) if s["landing"]] == [9]
        # Each tread is one going deep and as wide as its risers are drawn.
        for s in stair.steps:
            if not s["landing"]:
                p = Polygon(s["polygon"])
                assert p.area == pytest.approx(1.2 * G, abs=1e-4)
        # Drawn from x = 6.3 to 8.9; the landing runs on to the wall behind.
        x0, y0, x1, y1 = Polygon(stair.void).bounds
        assert (x0 + ox[0], x1 + ox[0]) == pytest.approx((6.2, 9.0), abs=1e-3)
        assert (y0 + ox[1], y1 + ox[1]) == pytest.approx((4.0, 7.8), abs=1e-3)

    def test_what_is_assumed_says_so(self, tmp_path):
        stair, = read(house(tmp_path / "s.dxf")).buildings[0].levels[0].stairs
        assert stair.direction_source == "assumed"
        assert stair.riser_source == "storey height"

    @pytest.mark.parametrize("x", [6.9, 8.3])
    def test_the_flight_marked_up_is_climbed_first(self, tmp_path, x):
        d = read(house(tmp_path / "s.dxf", notes=[("UP", (x, 4.3))]))
        stair, = d.buildings[0].levels[0].stairs
        assert stair.direction_source == "drawn"
        first = Polygon(stair.steps[0]["polygon"]).centroid.x + d.origin_offset[0]
        assert (first < 7.6) == (x < 7.6)

    def test_a_written_riser_gives_the_storey_its_height(self, tmp_path):
        d = read(house(tmp_path / "s.dxf", notes=[("RISER - 0.170M", (6.4, 3.2))]))
        ground, first = d.buildings[0].levels
        assert ground.height == pytest.approx(3.4)
        assert (first.elevation, first.elevation_source) == (pytest.approx(3.4), "stairs")
        assert {round(w.height, 6) for w in ground.walls} == {3.4}
        assert first.height == 3.0, "nothing says how high the top storey is"
        assert ground.stairs[0].riser_source == "written"

    def test_an_odd_riser_starts_one_flight_later(self, tmp_path):
        d = read(house(tmp_path / "s.dxf", flights=((6.3, 9), (7.7, 10))))
        ground, first = d.buildings[0].levels
        stair, = ground.stairs
        assert stair.risers == 19
        assert stair.steps[-1]["top"] == pytest.approx(3.0 - 3.0 / 19, abs=1e-4)
        void = Polygon(stair.void)
        assert len(stair.void) == 6, "the floor above comes out to the later flight"
        assert void.area == pytest.approx(2.8 * 3.8 - 1.3 * G, abs=1e-3)


class TestStraight:
    def test_one_flight(self, tmp_path):
        d = read(house(tmp_path / "s.dxf", flights=((6.3, 16),),
                       notes=[("UP", (6.9, 2.4))]))
        stair, = d.buildings[0].levels[0].stairs
        assert (stair.kind, stair.risers, len(stair.steps)) == ("straight", 16, 15)
        ys = [Polygon(s["polygon"]).centroid.y for s in stair.steps]
        assert ys == sorted(ys), "UP is at the bottom"
        assert stair.direction_source == "drawn"


class TestSlabs:
    def test_the_floor_above_is_open_over_the_stair_and_nowhere_else(self, tmp_path):
        d = read(house(tmp_path / "s.dxf"))
        ground, first = d.buildings[0].levels
        stair, = ground.stairs
        dx = [ground.placement[k] - first.placement[k] for k in (0, 1)]
        void = Polygon([(x + dx[0], y + dx[1]) for x, y in stair.void])
        whole = Polygon(first.footprint_parts[0])
        left = unary_union([Polygon(p["outer"], p["holes"]) for p in first.floor_cuts["part:0"]])
        assert left.area == pytest.approx(whole.area - void.area, abs=1e-3)
        assert left.intersection(void).area < 1e-6
        assert not ground.floor_cuts and ground.ceiling_cuts
        assert not first.ceiling_cuts

    def test_rooms_are_told_what_the_stair_takes(self, tmp_path):
        rooms = compat.to_geometry_json(read(house(tmp_path / "s.dxf")))["rooms"]
        taken = [r for r in rooms if r["keep_clear"]]
        assert len(taken) == 2, "the stairwell on each floor"
        assert [bool(r["open_above"]) for r in taken] == [True, False]
        assert compat.CEILING_DROP == blender_build.CEILING_DROP
        assert {r["ceiling_height"] for r in rooms} == {3.0, 2.87}

    def test_it_survives_the_model_file(self, tmp_path):
        d = read(house(tmp_path / "s.dxf"))
        again = drawing_from_dict(json.loads(json.dumps(d.as_dict())))
        assert again.buildings[0].levels[0].stairs[0].as_dict() == \
            d.buildings[0].levels[0].stairs[0].as_dict()
        assert again.buildings[0].levels[1].floor_cuts


    def test_a_courtyard_belongs_to_the_part_it_is_in(self):
        """Each of two parts has one, and a stair comes up beside the second."""
        from modules.recon import stairs as SR
        from modules.recon.ir import Level

        def ring(x0, y0, x1, y1):
            return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        level = Level(footprint_parts=[ring(0, 0, 20, 20), ring(30, 0, 42, 12),
                                       ring(6, 6, 9, 9)],
                      footprint_holes=[ring(34, 4, 38, 8), ring(5, 5, 15, 15), ring(7, 7, 8, 8)])
        assert SR._holes_by_part(level.footprint_parts, level.footprint_holes) == [
            [ring(5, 5, 15, 15)], [ring(34, 4, 38, 8)], [ring(7, 7, 8, 8)]]
        for void, part, area in ((ring(31, 1, 33, 4), "part:1", 144 - 16 - 6),
                                 (ring(1, 1, 3, 4), "part:0", 400 - 100 - 6)):
            cuts = {}
            SR._open(cuts, level, void, ceiling=False)
            assert set(cuts) == {part}
            left = unary_union([Polygon(p["outer"], p["holes"]) for p in cuts[part]])
            assert left.area == pytest.approx(area)


class TestLeftOut:
    def test_with_no_floor_above(self, tmp_path):
        d = read(house(tmp_path / "s.dxf", upper=False, titles=False))
        assert not any(l.stairs for l in d.levels()) and len(left_out(d)) == 1

    def test_risers_nobody_could_climb(self, tmp_path):
        d = read(house(tmp_path / "s.dxf", flights=((6.3, 5), (7.7, 5))))
        assert not any(l.stairs for l in d.levels())
        assert "300 mm" in left_out(d)[0]

    def test_three_flights(self, tmp_path):
        d = read(house(tmp_path / "s.dxf", flights=((6.25, 10), (6.9, 10), (7.7, 10))))
        assert not any(l.stairs for l in d.levels()) and left_out(d)

    def test_decking_is_not_a_stair(self, tmp_path):
        d = read(house(tmp_path / "s.dxf", going=0.12))
        assert not any(l.stairs for l in d.levels())


@pytest.mark.skipif(not os.path.exists(SBA), reason="sba.dxf not present")
class TestRealStairs:
    """``sba.dxf``: 14 and 13 risers to a stair, and ``Riser - 0.125m`` beside it."""

    @pytest.fixture(scope="class")
    def tower(self):
        return max(reconstruct(SBA, wall_height=3.0).buildings, key=lambda b: len(b.levels))

    def test_its_storeys_are_as_high_as_its_stairs(self, tower):
        assert [l.elevation for l in tower.levels] == pytest.approx([0.0, 3.375, 6.75])
        assert [l.elevation_source for l in tower.levels] == ["datum", "stairs", "stairs"]

    def test_the_stairs_stand_over_one_another(self, tower):
        """Drawn on three separate plans, and stacked by their walls alone."""
        def placed(l):
            return sorted(Polygon([(x + l.placement[0], y + l.placement[1])
                                   for x, y in s.void]).bounds for s in l.stairs)
        stilt, first, _second = tower.levels
        assert len(stilt.stairs) == len(first.stairs) == 2
        for a, b in zip(placed(stilt), placed(first)):
            assert a == pytest.approx(b, abs=0.001)
