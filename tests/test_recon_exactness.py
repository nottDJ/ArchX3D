"""Does the model stand where the drawing drew it?

Finding a wall is not placing it. The engine found every wall of these plans
long before it placed them: it averaged directions, slid ends sideways to meet
and shared one thickness along a whole line, and walls came out centimetres
from the lines they were read from while every count was right.

Each plan here is drawn the way a CAD program draws one - the outline of the
walls - so the answer is known to the micron, and "exact" means a millimetre.
"""

from __future__ import annotations

import json
import math
import os
import struct
import sys

import ezdxf
import pytest
from shapely import affinity
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from modules.recon import dimensions as DM  # noqa: E402
from modules.recon import exactness as X  # noqa: E402
from modules.recon import levels as LV  # noqa: E402
from modules.recon import read as RD  # noqa: E402
from modules.recon import walls as W  # noqa: E402
from modules.recon.ir import Opening, Wall  # noqa: E402
from modules.recon.pipeline import reconstruct  # noqa: E402
from tools import verify_build as VB  # noqa: E402

MM = 0.001


def rings(solid):
    for g in getattr(solid, "geoms", [solid]):
        yield list(g.exterior.coords)[:-1]
        for hole in g.interiors:
            yield list(hole.coords)[:-1]


def draw(path, *solids, texts=(), dims=(), insunits=6, unit=1.0):
    """A DXF with wall outlines, in drawing units of ``unit`` metres."""
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = insunits
    msp = doc.modelspace()
    for solid in solids:
        for ring in rings(solid):
            msp.add_lwpolyline([(x / unit, y / unit) for x, y in ring], close=True,
                               dxfattribs={"layer": "A-WALL"})
    for text, (x, y), height in texts:
        msp.add_text(text, height=height / unit, dxfattribs={
            "layer": "A-ANNO", "insert": (x / unit, y / unit)})
    for a, b, text, override in dims:
        d = msp.add_linear_dim(base=(a[0] / unit, a[1] / unit - 1.0 / unit),
                               p1=(a[0] / unit, a[1] / unit),
                               p2=(b[0] / unit, b[1] / unit), text=text,
                               override=override or {})
        d.render()
    doc.saveas(path)
    return str(path)


def house(w=10.0, h=8.0, ext=0.3, inner=0.1, at=6.0):
    """An outside wall and one partition, as a solid."""
    shell = box(0, 0, w, h).difference(box(ext, ext, w - ext, h - ext))
    return shell.union(box(at, ext, at + inner, h - ext))


def measured(path):
    d = reconstruct(path, strict=False)
    m = X.measure(d, RD.read(path))
    return d, m


def assert_exact(m, *, what=("wall_face_mm", "wall_thickness_mm", "room_edge_mm",
                             "extent_mm", "outline_drawing_to_model_mm",
                             "outline_model_to_drawing_mm"), within=1.0):
    off = {k: m[k] for k in what if m[k] and m[k]["max"] > within}
    assert not off, off
    assert m["wall_face_mm"]["n"] > 100, "the walls were compared with something"


# ---------------------------------------------------------------------------
# Walls
# ---------------------------------------------------------------------------

class TestWallsStandWhereTheyAreDrawn:
    def test_a_thin_partition_against_thick_outside_walls(self, tmp_path):
        """Corners and tees of unequal walls, which half-thickness joins miss."""
        d, m = measured(draw(tmp_path / "a.dxf", house()))
        assert_exact(m)
        assert sorted({round(w.thickness, 4) for w in d.walls}) == [0.1, 0.3]

    def test_rooms_are_the_space_between_the_faces(self, tmp_path):
        """They were 4 mm short on every side, from closing cracks by growing."""
        d, _m = measured(draw(tmp_path / "a.dxf", house()))
        want = [(6.0 - 0.3) * 7.4, (9.7 - 6.1) * 7.4]
        assert sorted((r.area for r in d.rooms), reverse=True) == pytest.approx(want, abs=1e-3)

    @pytest.mark.parametrize("angle", [0.4, 17.3, 45.0, 88.9])
    def test_a_plan_off_the_axes(self, tmp_path, angle):
        solid = affinity.rotate(house(), angle, origin=(0, 0))
        _d, m = measured(draw(tmp_path / "a.dxf", solid))
        assert_exact(m)

    def test_survey_coordinates_cost_nothing(self, tmp_path):
        solid = affinity.translate(affinity.rotate(house(), 12.0, origin=(0, 0)),
                                   512345.678, 4212345.678)
        _d, m = measured(draw(tmp_path / "a.dxf", solid))
        assert_exact(m)

    def test_two_buildings_a_fraction_of_a_degree_apart(self, tmp_path):
        """One averaged direction put both of them out, by more the longer they were."""
        a = house(24.0, 9.0)
        b = affinity.translate(affinity.rotate(house(24.0, 9.0), 0.35, origin=(0, 0)), 0, 14)
        _d, m = measured(draw(tmp_path / "a.dxf", a, b))
        assert_exact(m)

    @pytest.mark.parametrize("step", [0.004, 0.012, 0.06, 0.2, 0.34])
    def test_a_wall_that_steps_sideways_keeps_both_halves(self, tmp_path, step):
        """The outside wall jogs by ``step``. Neither half moves to meet the other,
        and the room behind still closes."""
        outer = Polygon([(0, 0), (12, 0), (12, 8), (6, 8), (6, 8 + step), (0, 8 + step)])
        solid = outer.difference(outer.buffer(-0.25, join_style=2))
        d, m = measured(draw(tmp_path / "a.dxf", solid))
        assert m["wall_face_mm"]["p95"] <= 1.0, m["wall_face_mm"]
        assert len(d.rooms) == 1
        assert d.rooms[0].area == pytest.approx(outer.buffer(-0.25, join_style=2).area,
                                                abs=0.02)
        (level,) = d.levels()
        assert Polygon(level.footprint).area == pytest.approx(outer.area, abs=0.02)

    def test_a_wall_of_two_thicknesses_is_two_walls(self, tmp_path):
        shell = box(0, 0, 14, 8).difference(box(0.3, 0.3, 13.7, 7.7))
        # The lower wall is lined on the inside along its right half.
        solid = shell.union(box(7, 0.3, 13.7, 0.36))
        d, m = measured(draw(tmp_path / "a.dxf", solid))
        assert m["wall_face_mm"]["max"] <= 1.0
        low = [w for w in d.walls if abs(w.direction[0]) > 0.99 and w.start[1] < 1]
        assert {round(w.thickness, 3) for w in low} == {0.3, 0.36}

    def test_faces_that_are_not_parallel_are_said_to_be_approximate(self, tmp_path):
        """A wall has one thickness here, so a tapering one cannot be exact - and
        the drawing's warnings say by how much."""
        outer = box(0, 0, 12, 8)
        inner = Polygon([(0.3, 0.3), (11.7, 0.36), (11.7, 7.7), (0.3, 7.7)])
        d = reconstruct(draw(tmp_path / "a.dxf", outer.difference(inner)), strict=False)
        assert d.stats["walls"]["fit"]["worst_mm"] == pytest.approx(15.0, abs=1.0)
        assert any("could not be built exactly" in w for w in d.warnings)

    def test_an_exact_plan_is_not_said_to_be_approximate(self, tmp_path):
        d = reconstruct(draw(tmp_path / "a.dxf", house()), strict=False)
        assert d.stats["walls"]["fit"]["approximated_walls"] == 0
        assert not any("could not be built exactly" in w for w in d.warnings)


class TestDoorwaysInRepairedWalls:
    def test_the_gap_stays_where_it_is_when_the_wall_grows_to_its_corner(self, tmp_path):
        """A doorway closed over by the repair was held as an offset from the wall's
        start, and the start then moved out to the corner."""
        solid = house(at=6.0).difference(box(5.9, 3.0, 6.2, 3.9))
        d, _m = measured(draw(tmp_path / "a.dxf", solid))
        (o,) = d.openings
        assert o.position == pytest.approx((6.05, 3.45), abs=MM)
        assert o.width == pytest.approx(0.9, abs=MM)

    def test_a_second_wall_does_not_stand_across_a_door(self):
        host = Wall(id="w1", start=(0, 0), end=(6, 0), thickness=0.12)
        lining = Wall(id="w2", start=(1, 0.05), end=(5, 0.05), thickness=0.3)
        door = Opening(id="o1", kind="door", wall_id="w1", position=(3, 0), offset=3.0,
                       width=0.9, height=2.1, sill_height=0.0, thickness=0.12)
        later = Opening(id="o2", kind="window", wall_id="w2", position=(4.5, 0.05),
                        offset=3.5, width=0.6, height=1.2, sill_height=0.9, thickness=0.3)
        walls = [host, lining]
        cut = W.open_through(walls, [door, later])
        # Each stood in the other's opening, so each gives way to it.
        assert [w.id for w in walls] == ["w1", "w1.2", "w2", "w2.2"]
        assert set(cut) == {"w1", "w2"}
        assert [(w.start[0], w.end[0]) for w in walls] == [
            pytest.approx(v) for v in ((0.0, 4.2), (4.8, 6.0), (1.0, 2.55), (3.45, 5.0))]
        # The window went with its piece of wall, and did not move.
        assert (door.wall_id, later.wall_id) == ("w1", "w2.2")
        assert walls[3].point_at(later.offset) == pytest.approx((4.5, 0.05))

    @pytest.mark.parametrize("off,cut", [(0.15, True), (0.31, False)])
    def test_a_thin_wall_inside_a_thick_one_gives_way_and_one_beside_it_does_not(
            self, off, cut):
        host = Wall(id="w1", start=(0, 0), end=(6, 0), thickness=0.46)
        thin = Wall(id="w2", start=(1, off), end=(5, off), thickness=0.12)
        door = Opening(id="o1", kind="door", wall_id="w1", position=(3, 0), offset=3.0,
                       width=0.9, height=2.1, sill_height=0.0, thickness=0.46)
        assert bool(W.open_through([host, thin], [door])) is cut

    def test_a_wall_crossing_beside_a_door_is_left_alone(self):
        host = Wall(id="w1", start=(0, 0), end=(6, 0), thickness=0.12)
        tee = Wall(id="w2", start=(3, 0), end=(3, 4), thickness=0.12)
        door = Opening(id="o1", kind="door", wall_id="w1", position=(3, 0), offset=3.0,
                       width=0.9, height=2.1, sill_height=0.0, thickness=0.12)
        assert W.open_through([host, tee], [door]) == {}


# ---------------------------------------------------------------------------
# The measure itself
# ---------------------------------------------------------------------------

class TestTheMeasure:
    def test_it_sees_a_wall_that_is_out_of_place(self, tmp_path):
        """A zero is only worth something from an instrument that can read otherwise."""
        path = draw(tmp_path / "a.dxf", house())
        d = reconstruct(path, strict=False)
        thin = next(w for w in d.walls if w.thickness < 0.2)
        thin.start = (thin.start[0] + 0.02, thin.start[1])
        thin.end = (thin.end[0] + 0.02, thin.end[1])
        m = X.measure(d, RD.read(path))
        assert m["wall_face_mm"]["max"] == pytest.approx(20.0, abs=0.1)
        assert m["wall_thickness_mm"]["max"] == pytest.approx(0.0, abs=0.1)

    def test_distributions_are_in_millimetres_and_ignore_sign(self):
        got = X.distribution([0.001, -0.002, 0.003, -0.1])
        assert got == {"n": 4, "median": 2.0, "p95": 100.0, "max": 100.0}
        assert X.distribution([]) is None

    def test_the_old_position_error_is_the_doorways(self):
        """The centimetres in the corpus report come from centreline samples inside
        openings, where solid truth has no wall."""
        from modules.recon.metrics import load_truth, wall_metrics
        path = os.path.join(ROOT, "tests", "corpus", "residential", "resplan_res_00668_D.dxf")
        got = wall_metrics(reconstruct(path, strict=False), load_truth(path))
        assert got["mean_position_error_m"] > 0.03
        assert got["position_error_outside_openings_m"] < 0.005


# ---------------------------------------------------------------------------
# Storeys
# ---------------------------------------------------------------------------

def two_storeys(tmp_path, texts=(), upper=None, dx=20.0):
    ground = house()
    upper = upper if upper is not None else house()
    return draw(tmp_path / "s.dxf", ground, affinity.translate(upper, dx, 0),
                texts=[("GROUND FLOOR PLAN", (3, -1.5), 0.3),
                       ("FIRST FLOOR PLAN", (dx + 3, -1.5), 0.3), *texts])


class TestStoreysStandOverOneAnother:
    def test_by_the_walls_that_carry_on_not_the_average_of_all(self, tmp_path):
        """The partition is 80 mm over upstairs and the outside walls are thinner.
        Averaged in, they carried the whole storey with them."""
        upper = box(0, 0, 10, 8).difference(box(0.2, 0.2, 9.8, 7.8)) \
            .union(box(6.08, 0.2, 6.18, 7.8)).union(box(3.05, 0.2, 3.15, 7.8))
        d = reconstruct(two_storeys(tmp_path, upper=upper, dx=20.0123), strict=False)
        ground, first = d.buildings[0].levels
        assert first.placement == pytest.approx((-20.0123, 0.0), abs=2e-4)
        assert any("to the millimetre" in e for e in first.evidence)

    def test_every_real_building_is_stacked_exactly(self):
        from modules.recon.metrics import load_truth
        for name in ("bsc_duplex_A", "bsc_schependomlaan_C"):
            path = os.path.join(ROOT, "tests", "corpus", "multistorey", name + ".dxf")
            errors = X.storey_errors(reconstruct(path, strict=False), load_truth(path))
            assert errors and max(errors) < MM, (name, errors)


class TestWrittenLevels:
    @pytest.mark.parametrize("text,want", [
        ("+3.150", (3.15, 2)), ("FFL +3.150", (3.15, 0)), ("F.F.L. 3150", (3.15, 0)),
        ("(+3.150)", (3.15, 2)), ("%%p0.000", (0.0, 2)), ("SSL +3.10", (3.1, 1)),
        ("-0.450", (-0.45, 2)), ("FFL 10'-6\"", (3.2004, 0)),
    ])
    def test_a_level_mark_is_read(self, text, want):
        value, rank = LV.parse_mark(text)
        assert (round(value, 6), rank) == want

    @pytest.mark.parametrize("text", ["3150", "3.150", "+3", "- 3.150", "LEVEL 2",
                                      "EL.KILP", "BEDROOM", "", "900 x 2100"])
    def test_anything_else_is_not(self, text):
        assert LV.parse_mark(text) is None

    def test_storeys_are_placed_by_them(self, tmp_path):
        path = two_storeys(tmp_path, texts=[
            ("FFL +42.150", (2, 4), 0.15), ("FFL +45.300", (22, 4), 0.15)])
        d = reconstruct(path, wall_height=2.7, strict=False)
        ground, first = d.buildings[0].levels
        assert (ground.elevation, first.elevation) == (0.0, pytest.approx(3.15))
        assert first.elevation_source == "measured"
        # The ground floor's walls reach the floor above; nothing says how high
        # the top storey is, so that one stays as asked for.
        assert (ground.height, first.height) == (pytest.approx(3.15), 2.7)
        assert {w.height for w in ground.walls} == {3.15}
        assert not any("estimated" in w for w in d.validation["warnings"])

    def test_a_mark_in_the_title_will_do(self, tmp_path):
        path = draw(tmp_path / "s.dxf", house(), affinity.translate(house(), 20, 0),
                    texts=[("GROUND FLOOR PLAN (LVL +0.000)", (1, -1.5), 0.3),
                           ("FIRST FLOOR PLAN (LVL +3.050)", (21, -1.5), 0.3)])
        first = reconstruct(path, strict=False).buildings[0].levels[1]
        assert (first.elevation, first.elevation_source) == (pytest.approx(3.05), "measured")

    @pytest.mark.parametrize("marks", [
        [("+3.150", (22, 4))],                              # the ground says nothing
        [("+0.000", (2, 4)), ("+0.450", (22, 4))],          # not a storey height
        [("+0.000", (2, 4)), ("+3.150", (22, 4)), ("+1.575", (23, 6))],   # which?
    ])
    def test_what_does_not_make_a_building_is_not_used(self, tmp_path, marks):
        path = two_storeys(tmp_path, texts=[(t, p, 0.15) for t, p in marks])
        d = reconstruct(path, wall_height=2.7, strict=False)
        first = d.buildings[0].levels[1]
        assert (first.elevation, first.elevation_source) == (2.7, "estimated")
        if len(marks) > 1:
            assert any(r["code"].startswith("LEVEL_MARKS") for r in d.review), d.review


# ---------------------------------------------------------------------------
# Written dimensions
# ---------------------------------------------------------------------------

class TestWrittenDimensions:
    @pytest.mark.parametrize("text,metres", [
        ("20'-9\"", 249 * 0.0254), ("5'-1{\\H0.7x;\\S1/2;}\"", 61.5 * 0.0254),
        ("10'", 3.048), ("6 1/2\"", 6.5 * 0.0254), ("3.20 m", 3.2), ("900mm", 0.9),
        ("\\A1;320cm", 3.2), ("3000MM TYP.", 3.0),
    ])
    def test_lengths_with_a_unit(self, text, metres):
        w = DM.parse(text)
        assert w.value * DM.UNITS[w.unit] == pytest.approx(metres)

    @pytest.mark.parametrize("text", ["EQ", "VARIES", "3000 MIN", "7,000", "", "<>"])
    def test_what_is_not_a_plain_length(self, text):
        assert DM.parse(text) is None

    def check(self, tmp_path, dims, **kw):
        path = draw(tmp_path / "d.dxf", house(), dims=dims, insunits=4, unit=MM)
        return RD.read(path, **kw)

    def test_dimensions_that_match_are_evidence_for_the_scale(self, tmp_path):
        d = self.check(tmp_path, [((0, 0), (10, 0), "10000mm", None),
                                  ((0, 0), (6, 0), "6.00 m", None)])
        assert d.dimension_check["agree"] == 2
        assert "2 of 2 written dimensions match" in d.units.reason
        assert not d.dimension_check["warnings"]

    def test_one_typed_over_is_pointed_out_and_nothing_moves(self, tmp_path):
        d = self.check(tmp_path, [((0, 0), (10, 0), "10000", None),
                                  ((0, 0), (6, 0), "6000", None),
                                  ((6, 0), (10, 0), "4250", None)])
        assert d.dimension_check["bare_unit"] == "mm"
        (wrong,) = d.dimension_check["disagree"]
        assert wrong["difference_mm"] == pytest.approx(250.0)
        (said,) = d.dimension_check["warnings"]
        assert "4250" in said and said in d.warnings
        assert d.bounds_max[0] - d.bounds_min[0] == pytest.approx(10.0, abs=MM)

    def test_a_scale_the_dimensions_contradict_is_said_once_and_kept(self, tmp_path):
        d = self.check(tmp_path, [((0, 0), (10, 0), "10.00 m", None),
                                  ((0, 0), (6, 0), "6.00 m", None)], user_scale=0.0254)
        (said,) = d.dimension_check["warnings"]
        assert "one millimetre" in said and "one inch" in said and "Nothing was rescaled" in said
        assert d.units.scale_to_m == 0.0254

    def test_a_factor_is_part_of_what_the_dimension_says(self, tmp_path):
        """Drawn in millimetres and dimensioned in centimetres by DIMLFAC."""
        style = {"dimlfac": 0.1, "dimdec": 0, "dimtxt": 2.5}
        d = self.check(tmp_path, [((0, 0), (10, 0), "<>", style),
                                  ((0, 0), (6, 0), "<>", style)])
        assert d.dimension_check["bare_unit"] == "cm"
        assert d.dimension_check["agree"] == 2 and not d.dimension_check["warnings"]

    def test_a_factor_that_fits_no_unit_proves_nothing(self, tmp_path):
        style = {"dimlfac": 7.0, "dimdec": 0, "dimtxt": 2.5}
        d = self.check(tmp_path, [((0, 0), (10, 0), "<>", style),
                                  ((0, 0), (6, 0), "<>", style)])
        assert d.dimension_check["undecided"] == 2 and not d.dimension_check["warnings"]

    def test_the_real_house_agrees_with_its_own_dimensions(self):
        d = RD.read(os.path.join(ROOT, "tests", "fixtures", "real",
                                 "final_plan_19th_may.dxf"))
        assert d.dimension_check["agree"] == 12
        assert d.dimension_check["stated_scale_to_m"] == pytest.approx(0.0254)


# ---------------------------------------------------------------------------
# The built model
# ---------------------------------------------------------------------------

def glb_of(path, model, *, nudge=0.0, lift=0.0):
    """A GLB with the walls of ``model`` as boxes, as Blender would export it."""
    from modules.blender_build import wall_pieces
    level = model["buildings"][0]["levels"][0]
    tris = []
    for w in level["walls"]:
        (sx, sy), (ex, ey) = w["start"], w["end"]
        length = math.dist((sx, sy), (ex, ey))
        d = ((ex - sx) / length, (ey - sy) / length)
        spans = [(o["offset"] - o["width"] / 2, o["offset"] + o["width"] / 2,
                  o["sill_height"], o["sill_height"] + o["height"])
                 for o in level["openings"] if o["wall_id"] == w["id"]]
        for u0, u1, z0, z1 in wall_pieces(length, level["height"], spans):
            c = [(sx + d[0] * u - d[1] * v + nudge, sy + d[1] * u + d[0] * v, z + lift)
                 for z in (z0, z1)
                 for u, v in ((u0, -w["thickness"] / 2), (u1, -w["thickness"] / 2),
                              (u1, w["thickness"] / 2), (u0, w["thickness"] / 2))]
            for a, b, e, f in ((3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4),
                               (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
                tris += [c[a], c[b], c[e], c[a], c[e], c[f]]
    data = b"".join(struct.pack("<fff", x, z, -y) for x, y, z in tris)
    doc = {"asset": {"version": "2.0"}, "nodes": [{
        "name": "AnyName", "mesh": 0,
        "extras": {"archx3d_kind": "wall", "archx3d_level": level["id"]}}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": len(tris),
                       "type": "VEC3"}],
        "bufferViews": [{"buffer": 0, "byteLength": len(data)}],
        "buffers": [{"byteLength": len(data)}]}
    head = json.dumps(doc).encode()
    head += b" " * (-len(head) % 4)
    with open(path, "wb") as fh:
        fh.write(struct.pack("<III", 0x46546C67, 2, 28 + len(head) + len(data)))
        fh.write(struct.pack("<II", len(head), 0x4E4F534A) + head)
        fh.write(struct.pack("<II", len(data), 0x004E4942) + data)
    return str(path)


class TestVerifyBuild:
    @pytest.fixture()
    def model(self):
        def wall(i, a, b):
            return {"id": i, "start": a, "end": b, "thickness": 0.2}
        return {"buildings": [{"id": "b1", "levels": [{
            "id": "b1.l0", "elevation": 0.0, "height": 2.7, "placement": [0, 0],
            "walls": [wall("w1", [0, 0], [5, 0]), wall("w2", [0, 3], [5, 3])],
            "openings": [{"id": "o1", "wall_id": "w1", "offset": 2.0, "width": 0.9,
                          "sill_height": 0.0, "height": 2.1},
                         {"id": "o2", "wall_id": "w2", "offset": 2.0, "width": 1.2,
                          "sill_height": 0.9, "height": 1.2}]}]}]}

    def test_an_exact_build_measures_zero(self, tmp_path, model):
        got = VB.report(VB.measure(model, glb_of(tmp_path / "m.glb", model)))
        assert not got["missing"] and not got["blocked_openings"] and not got["inside_out"]
        assert got["opening_side_mm"]["n"] == 4 and got["opening_sill_head_mm"]["n"] == 3
        assert max(v["max"] for k, v in got.items() if k.endswith("_mm")) < 0.01

    def test_it_measures_what_is_wrong(self, tmp_path, model):
        got = VB.report(VB.measure(model, glb_of(tmp_path / "m.glb", model,
                                                 nudge=0.007, lift=0.02)))
        assert got["opening_side_mm"]["max"] == pytest.approx(7.0, abs=0.01)
        assert got["opening_sill_head_mm"]["max"] == pytest.approx(20.0, abs=0.01)
        assert got["storey_bottom_mm"]["max"] == pytest.approx(20.0, abs=0.01)
        assert got["storey_top_mm"]["max"] == pytest.approx(20.0, abs=0.01)

    def test_a_hole_that_was_not_cut_is_found(self, tmp_path, model):
        solid = json.loads(json.dumps(model))
        solid["buildings"][0]["levels"][0]["openings"].pop(0)
        got = VB.report(VB.measure(model, glb_of(tmp_path / "m.glb", solid)))
        assert got["blocked_openings"] == ["b1.l0 o1"]
