"""One building issued as several drawings, one file per floor.

Every drawing here is the same known 12 x 9 m flat (centre lines; 230 mm outer
and 115 mm inner walls, five rooms, five doors, five windows), drawn in whatever
unit, place and layer convention a case needs. So what each floor must come out
as is known to the millimetre, whatever file it arrives in.
"""

from __future__ import annotations

import dataclasses
import math
import os
import shutil

import ezdxf
import pytest
from shapely.geometry import LineString, box
from shapely.ops import unary_union

from modules.recon import levels as LV
from modules.recon import multifile as MF
from modules.recon import read as RD
from modules.recon.ir import LEVELS_RESOLVED, ReconstructionError
from modules.recon.pipeline import reconstruct

HERE = os.path.dirname(os.path.abspath(__file__))
PLANS = os.path.join(HERE, "fixtures", "plans")
MULTI = os.path.join(HERE, "fixtures", "multi")
REAL = os.path.join(HERE, "fixtures", "real")

OUTER = [((0, 0), (12, 0)), ((12, 0), (12, 9)), ((12, 9), (0, 9)), ((0, 9), (0, 0))]
INNER = [((0, 4.5), (12, 4.5)), ((4, 0), (4, 4.5)), ((8, 0), (8, 4.5)), ((6, 4.5), (6, 9))]
DOORS = [((1.5, 4.5), .9, "h"), ((5.5, 4.5), .9, "h"), ((9.5, 4.5), .9, "h"),
         ((6, 6.5), .9, "v"), ((3, 9), 1.0, "h")]
WINDOWS = [((2, 0), 1.5, "h"), ((6, 0), 1.5, "h"), ((10, 0), 1.5, "h"),
           ((0, 7), 1.2, "v"), ((12, 7), 1.2, "v")]
#: Clear floor area of the five rooms, square metres.
AREA = 100.376

#: Metres in one drawing unit, by $INSUNITS.
UNIT = {4: .001, 5: .01, 6: 1.0, 1: .0254, 2: .3048}


def draw(msp, *, k, dx=0.0, dy=0.0, layers=("WALL", "DOOR", "WINDOW"), frame=()):
    """The flat, ``k`` drawing units to the metre, at ``(dx, dy)`` metres."""
    wall, door, window = layers

    def at(x, y):
        return (x + dx) * k, (y + dy) * k
    solid = unary_union([LineString(s).buffer(.115, cap_style=3) for s in OUTER] +
                        [LineString(s).buffer(.0575, cap_style=2) for s in INNER])
    for (x, y), w, way in DOORS + WINDOWS:
        solid = solid.difference(box(x - w / 2, y - .2, x + w / 2, y + .2) if way == "h"
                                 else box(x - .2, y - w / 2, x + .2, y + w / 2))
    for part in getattr(solid, "geoms", [solid]):
        for ring in [part.exterior, *part.interiors]:
            points = [at(*p) for p in ring.coords]
            for a, b in zip(points, points[1:]):
                msp.add_line(a, b, dxfattribs={"layer": wall})
    for (x, y), w, way in DOORS:
        hinge = (x - w / 2, y) if way == "h" else (x, y - w / 2)
        tip = (hinge[0], hinge[1] + w) if way == "h" else (hinge[0] + w, hinge[1])
        msp.add_line(at(*hinge), at(*tip), dxfattribs={"layer": door})
        msp.add_arc(at(*hinge), w * k, 0, 90, dxfattribs={"layer": door})
    for (x, y), w, way in WINDOWS:
        for off in (-.115, 0, .115):
            p, q = ((x - w / 2, y + off), (x + w / 2, y + off)) if way == "h" else \
                ((x + off, y - w / 2), (x + off, y + w / 2))
            msp.add_line(at(*p), at(*q), dxfattribs={"layer": window})
    for name, x, y in (("BEDROOM", 1, 2.2), ("KITCHEN", 9, 2.2), ("LIVING", 2, 6.8)):
        msp.add_text(name, height=.2 * k, dxfattribs={"layer": "TEXT"}).set_placement(at(x, y))


def title(msp, text, *, k, dx=0.0, dy=0.0):
    msp.add_text(text, height=.4 * k, dxfattribs={"layer": "TEXT"}).set_placement(
        ((dx + 2) * k, (dy - 3) * k))


@pytest.fixture
def plan(tmp_path):
    """``plan("GF.dxf", titled="GROUND FLOOR PLAN", unit=4, dx=0)`` -> path."""
    def make(name, *, titled=None, unit=4, dx=0.0, dy=0.0, more=None, **style):
        k = 1.0 / UNIT[unit]
        doc = ezdxf.new("R2010", setup=True)
        doc.header["$INSUNITS"] = unit
        msp = doc.modelspace()
        draw(msp, k=k, dx=dx, dy=dy, **style)
        if titled:
            title(msp, titled, k=k, dx=dx, dy=dy)
        if more:
            more(doc, msp, k)
        path = str(tmp_path / name)
        doc.saveas(path)
        return path
    return make


def entries(paths, **said):
    out = []
    for p in paths:
        name = os.path.basename(p)
        out.append(MF.Entry(path=p, name=name, found=MF.inspect(p), **said.get(name, {})))
    return out


def build(paths, **said):
    settled = MF.settle(entries(paths, **said))
    assert MF.problems(settled) == []
    return MF.reconstruct(MF.sheets(settled))


def floors(drawing):
    assert len(drawing.buildings) == 1, [b.name for b in drawing.buildings]
    return drawing.buildings[0].levels


def by_name(settled):
    return {e.name: e for e in settled}


def signature(level):
    """What a storey is, wherever on a sheet it was drawn."""
    x, y = level.bounds_min
    return {
        "rooms": sorted((r.label or "", r.room_type, round(r.area, 3)) for r in level.rooms),
        "walls": sorted((round(w.start[0] - x, 3), round(w.start[1] - y, 3),
                         round(w.end[0] - x, 3), round(w.end[1] - y, 3),
                         round(w.thickness, 4)) for w in level.walls),
        "openings": sorted((o.kind, round(o.position[0] - x, 3), round(o.position[1] - y, 3),
                            round(o.width, 3)) for o in level.openings),
    }


# ---------------------------------------------------------------------------
# File names
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,key", [
    ("02_first_floor.dxf", 1), ("GF.dxf", 0), ("Level 3.dxf", 3), ("FF.dxf", 1),
    ("B1.dxf", -1), ("basement2.dxf", -2), ("LGF.dxf", -.5), ("L03.dxf", 3),
    ("1F.dxf", 1), ("2nd-floor.dxf", 2), ("GroundFloorPlan.dxf", 0),
    ("A-101 Ground Floor.dxf", 0), ("Terrace.dxf", 99), ("mezzanine.dxf", .5),
    ("Erdgeschoss.dxf", 0), ("1. OG.dxf", 1), ("Level 14.dxf", 14), ("2 floor.dxf", 2),
    ("C:\\plans\\Sharma house Rev B 2024 GF plan for submission.dxf", 0),
])
def test_a_file_name_that_names_a_storey(name, key):
    assert MF.floors_from_filename(name) == [key]


@pytest.mark.parametrize("name", [
    "01.dxf", "plan 2.dxf", "ground and first floor.dxf", "2 floor house.dxf",
    "3BHK flat.dxf", "20260617_102040_sba.dxf", "floor plan rev 3.dxf", ".dxf", "",
])
def test_a_file_name_that_does_not(name):
    assert MF.floors_from_filename(name) == []


@pytest.mark.parametrize("name,view", [
    ("West Elevation.dxf", "elevation"), ("SECTION A-A.dxf", "section"),
    ("site plan.dxf", "site plan"), ("door_details.dxf", "detail"), ("GF.dxf", None)])
def test_a_file_name_that_says_it_is_no_floor_plan(name, view):
    assert MF.view_from_filename(name) == view


def test_every_storey_offered_has_a_title_that_reads_back_as_it():
    choices = MF.floor_choices()
    assert [k for k, _ in choices][:8] == [-4, -3, -2, -1, -.5, 0, .5, 1]
    assert len({n for _k, n in choices}) == len(choices)
    for key, _name in choices:
        assert LV.parse_level(MF.floor_title(key)).key == key
        with_block = MF.floor_title(key, "BLOCK A")
        assert LV.parse_level(with_block).key == key
        assert LV.parse_building(with_block) == "BLOCK A"


# ---------------------------------------------------------------------------
# Different units, different origins
# ---------------------------------------------------------------------------

def test_three_files_in_three_units_and_places_are_one_exact_building(plan):
    paths = [
        plan("roof plan.dxf", unit=6, dx=3000, dy=900),                          # metres
        plan("02_first_floor.dxf", unit=1, dx=-500, dy=300),                     # inches
        plan("anything.dxf", titled="GROUND FLOOR PLAN", unit=4, dx=40, dy=7),   # mm
    ]
    drawing = build(paths)
    assert drawing.level_structure["status"] == LEVELS_RESOLVED
    levels = floors(drawing)
    assert [(l.name, l.index, l.stats["drawing"]) for l in levels] == [
        ("Ground floor", 0, "anything.dxf"), ("First floor", 1, "02_first_floor.dxf"),
        ("Roof", 2, "roof plan.dxf")]
    base = levels[0]
    for n, level in enumerate(levels):
        assert len(level.rooms) == 5
        assert sorted(o.kind for o in level.openings).count("window") == 5
        assert len(level.openings) == 10
        assert sum(r.area for r in level.rooms) == pytest.approx(AREA, abs=.002)
        assert level.elevation == pytest.approx(n * drawing.default_wall_height)
        # Placed over the ground floor to a tenth of a millimetre.
        for axis in (0, 1):
            assert level.bounds_min[axis] + level.placement[axis] == \
                pytest.approx(base.bounds_min[axis], abs=1e-4)
            assert level.bounds_max[axis] - level.bounds_min[axis] == \
                pytest.approx((12.23, 9.23)[axis], abs=1e-3)
    assert [d["unit"] for d in drawing.stats["drawings"]] == [
        "millimetres", "inches", "metres"]
    assert drawing.units.scale_to_m == 1.0


def test_where_a_name_came_from_is_told_truthfully(plan):
    levels = floors(build([plan("x.dxf", titled="GROUND FLOOR PLAN"), plan("FF.dxf")]))
    assert levels[0].title == "GROUND FLOOR PLAN" and levels[0].designation == "title"
    assert levels[1].title is None and levels[1].designation == "file"
    assert "named from the file name 'FF.dxf'" in levels[1].evidence
    assert not any(e.startswith("titled") for e in levels[1].evidence)
    assert levels[1].source_path.endswith("FF.dxf")


def test_a_header_that_lies_in_one_file_does_not_touch_the_other(plan):
    def lie(doc, _msp, _k):
        doc.header["$INSUNITS"] = 1
    paths = [plan("GF.dxf", unit=4, more=lie), plan("FF.dxf", unit=6)]
    settled = by_name(MF.settle(entries(paths)))
    assert settled["GF.dxf"].found.unit == "millimetres"
    assert "millimetres" in settled["GF.dxf"].notes[0]
    for level in floors(build(paths)):
        assert sum(r.area for r in level.rooms) == pytest.approx(AREA, abs=.002)


# ---------------------------------------------------------------------------
# Being combined changes nothing about a drawing
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["t02_l_shape.dxf", "t05_irregular.dxf", "t08_blocks.dxf",
                                  "t09_feet_inches.dxf", "t10_millimetres.dxf",
                                  "t14_rotated.dxf", "residential_us.dxf"])
def test_a_floor_is_the_same_alone_and_among_others(name, plan, tmp_path):
    alone = reconstruct(os.path.join(PLANS, name), strict=False)
    path = shutil.copy(os.path.join(PLANS, name), tmp_path / "ground floor.dxf")
    drawing = build([str(path), plan("first floor.dxf", unit=6, dx=100)])
    levels = [l for b in drawing.buildings for l in b.levels
              if l.stats["drawing"] == "ground floor.dxf"]
    want = [l for b in alone.buildings for l in b.levels]
    assert len(levels) == len(want)
    assert sorted(map(str, map(signature, levels))) == sorted(map(str, map(signature, want)))
    assert drawing.units.unit_name == " and ".join(
        dict.fromkeys([alone.units.unit_name, "metres"]))


#: One flat drawn by offices with nothing in common: named layers, layers called
#: A1 and B2, everything on layer 0, Chinese, Spanish, filled and single-line walls.
STYLES = ("01_plain_mm.dxf", "03_meaningless_layers.dxf", "02_all_layer0.dxf",
          "04_chinese.dxf", "05_spanish.dxf", "09_hatch_only.dxf", "10_wide_polylines.dxf",
          "12_single_line.dxf", "13_rotated_far.dxf", "17_cm.dxf", "18_mirrored_block.dxf")


def test_floors_drawn_in_different_styles_do_not_disturb_each_other(tmp_path):
    """Read as one sheet, the named layers of one floor hid the walls of the next."""
    want, paths = {}, []
    for n, style in enumerate(STYLES):
        source = os.path.join(HERE, "fixtures", "variety", style)
        want["level %d.dxf" % n] = signature(floors(reconstruct(source, strict=False))[0])
        paths.append(str(shutil.copy(source, tmp_path / ("level %d.dxf" % n))))
    drawing = build(paths)
    levels = [l for b in drawing.buildings for l in b.levels]
    assert len(levels) == len(STYLES)
    for level in levels:
        assert signature(level) == want[level.stats["drawing"]], level.stats["drawing"]
    ids = [x.id for l in levels for x in (*l.walls, *l.rooms, *l.openings)]
    assert len(ids) == len(set(ids))
    for level in levels:
        own = {x.id for x in (*level.walls, *level.rooms, *level.openings)}
        for room in level.rooms:
            assert set(room.boundary_wall_ids + room.neighbour_ids + room.opening_ids) <= own
        for opening in level.openings:
            assert {opening.wall_id, *opening.rooms} <= own


def test_blocks_and_layers_of_the_same_name_do_not_mix(plan):
    """A DOOR block twice the size, and DOOR switched off in one file only."""
    def symbol(width):
        def add(doc, msp, k):
            block = doc.blocks.new("SEAT")
            block.add_circle((0, 0), width * k)
            msp.add_blockref("SEAT", (2 * k, 2 * k), dxfattribs={"layer": "FURN"})
        return add

    def off(doc, msp, k):
        symbol(.6)(doc, msp, k)
        doc.layers.add("DOOR").off()
    paths = [plan("GF.dxf", more=symbol(.3)), plan("FF.dxf", more=off)]
    alone = [RD.read(p) for p in paths]
    combined = MF._one_sheet(MF.combine(MF.sheets(MF.settle(entries(paths)))).sheets)
    roles = [sorted((p.role, p.layer) for p in cad.prims) for cad in alone]
    assert sorted((p.role, p.layer) for p in combined.prims) == sorted(roles[0] + roles[1])
    sizes = sorted(round(i.extents[2] - i.extents[0], 2) for i in combined.inserts)
    assert sizes == [.6, 1.2]
    assert len({p.id for p in combined.prims}) == len(combined.prims)


def test_every_place_in_a_drawing_is_moved():
    """The records of ``read`` and the copy made of them must keep in step.

    A new field that holds a position has to be shifted in ``multifile._clone``
    as well; add it there, and then here.
    """
    known = {
        RD.CadDrawing: {
            "source_path", "prims", "arcs", "labels", "inserts", "dimensions",
            "dimension_refs", "dimension_check", "hatches", "dxf_version", "layer_table",
            "insert_counts", "units", "insunits", "origin_offset", "bounds_min",
            "bounds_max", "north_deg", "layer_survey", "layer_counts", "warnings",
            "outlying", "timings", "sheets"},
        RD.Prim: {"id", "points", "closed", "role", "confidence", "reason", "source",
                  "dxftype", "layer", "block", "depth", "width"},
        RD.Arc: {"id", "centre", "radius", "radii", "start_deg", "end_deg", "role", "layer", "block"},
        RD.Label: {"id", "text", "point", "height", "layer", "role", "rotation", "extent",
                   "anchor"},
        RD.BlockRef: {"id", "name", "point", "rotation", "xscale", "yscale", "layer", "role",
                      "extents", "attributes", "parent", "depth"},
        RD.HatchRef: {"id", "pattern", "solid", "layer", "boundary", "block"},
        RD.DimRef: {"id", "measurement", "text", "position", "layer", "kind", "printed"},
    }
    for record, fields in known.items():
        assert {f.name for f in dataclasses.fields(record)} == fields, record.__name__


# ---------------------------------------------------------------------------
# A file that holds more, or something else
# ---------------------------------------------------------------------------

def test_a_file_with_two_titled_floors_and_a_third_in_its_own_file(plan):
    third = plan("second.dxf", unit=6)

    def upstairs(_doc, msp, k):
        draw(msp, k=k, dx=20)
        title(msp, "FIRST FLOOR PLAN", k=k, dx=20)
    both = plan("house.dxf", titled="GROUND FLOOR PLAN", more=upstairs)
    settled = MF.settle(entries([third, both]))
    assert [(e.name, e.keys) for e in settled] == [("house.dxf", [0, 1]), ("second.dxf", [2])]
    assert settled[0].as_dict()["movable"] is False
    levels = floors(build([third, both]))
    assert [(l.name, l.stats["drawing"]) for l in levels] == [
        ("Ground floor", "house.dxf"), ("First floor", "house.dxf"),
        ("Second floor", "second.dxf")]
    assert all(len(l.rooms) == 5 for l in levels)


def test_a_house_with_its_garage_keeps_the_garage_apart(tmp_path, plan):
    path = shutil.copy(os.path.join(MULTI, "m01_house_and_garage.dxf"), tmp_path / "GF.dxf")
    drawing = build([str(path), plan("FF.dxf", unit=6)])
    stacked = next(b for b in drawing.buildings if len(b.levels) == 2)
    assert [l.stats["drawing"] for l in stacked.levels] == ["GF.dxf", "FF.dxf"]
    assert len(stacked.levels[0].rooms) == 3
    other = next(b for b in drawing.buildings if b is not stacked)
    assert [r.room_type for r in other.rooms] == ["garage"]


def test_an_elevation_is_left_out_and_said_to_be(plan, tmp_path):
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    for x0, y0, x1, y1 in ((0, 0, 12000, 6000), (0, 3000, 12000, 3150),
                           (1000, 900, 2500, 2100), (5000, 900, 6500, 2100),
                           (9000, 0, 10000, 2100), (1000, 3900, 2500, 5100)):
        msp.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True,
                           dxfattribs={"layer": "ELEV"})
    msp.add_text("FRONT ELEVATION", height=400).set_placement((3000, -1500))
    path = str(tmp_path / "A-201.dxf")
    doc.saveas(path)
    settled = by_name(MF.settle(entries([plan("GF.dxf"), path, plan("FF.dxf")])))
    assert settled["A-201.dxf"].status == "left out"
    assert "an elevation, not a floor plan" in settled["A-201.dxf"].reason
    levels = floors(build([plan("GF.dxf"), path, plan("FF.dxf")]))
    assert [l.name for l in levels] == ["Ground floor", "First floor"]


def test_a_plan_whose_name_says_section_can_be_used_anyway(plan):
    path = plan("section one.dxf")
    assert MF.settle(entries([path]))[0].status == "left out"
    settled = MF.settle(entries([path], **{"section one.dxf": {"include": True}}))
    assert settled[0].status == "used" and settled[0].keys == [0]


@pytest.mark.parametrize("name", ["f03_text_only.dxf", "f06_corrupt.dxf",
                                  "f04_furniture_only.dxf"])
def test_a_file_without_a_plan_stops_the_build_and_is_named(name, plan):
    bad = os.path.join(HERE, "fixtures", "failures", name)
    settled = MF.settle(entries([plan("GF.dxf"), bad]))
    told = MF.problems(settled)
    assert len(told) == 1 and told[0].startswith(name + ": No floor plan could be read")
    assert "%" not in told[0] and "entities" not in told[0], "said for the person, not for us"


# ---------------------------------------------------------------------------
# The same floor twice
# ---------------------------------------------------------------------------

def test_the_same_file_twice_is_used_once(plan, tmp_path):
    path = plan("GF.dxf", titled="GROUND FLOOR PLAN")
    copy = shutil.copy(path, tmp_path / "GF (1).dxf")
    settled = by_name(MF.settle(entries([path, str(copy), plan("FF.dxf")])))
    assert settled["GF (1).dxf"].status == "left out"
    assert "same file as GF.dxf" in settled["GF (1).dxf"].reason
    assert len(floors(build([path, str(copy), plan("FF.dxf")]))) == 2


def test_one_plan_used_for_two_floors_by_its_file_names(plan, tmp_path):
    """First and second floor alike, saved twice: the title was copied too."""
    first = plan("first floor.dxf", titled="FIRST FLOOR PLAN")
    second = shutil.copy(first, tmp_path / "second floor.dxf")
    paths = [plan("ground floor.dxf"), first, str(second)]
    settled = by_name(MF.settle(entries(paths)))
    assert settled["second floor.dxf"].keys == [2]
    assert "file name was used" in settled["second floor.dxf"].notes[0]
    assert [l.name for l in floors(build(paths))] == [
        "Ground floor", "First floor", "Second floor"]


def test_two_different_plans_of_one_floor_are_not_guessed_between(plan):
    paths = [plan("a.dxf", titled="FIRST FLOOR PLAN"),
             plan("b.dxf", titled="FIRST FLOOR PLAN", dx=5)]
    told = MF.problems(MF.settle(entries(paths)))
    assert len(told) == 2 and all("a.dxf and b.dxf are both first floor" in t for t in told)
    levels = floors(build(paths, **{"b.dxf": {"floors": [2.0]}}))
    assert [(l.name, l.stats["drawing"]) for l in levels] == [
        ("First floor", "a.dxf"), ("Second floor", "b.dxf")]


def test_the_same_floor_of_two_blocks_is_two_buildings(plan):
    drawing = build([plan("a.dxf", titled="BLOCK A GROUND FLOOR PLAN"),
                     plan("b.dxf", titled="BLOCK B GROUND FLOOR PLAN", dx=5)])
    assert sorted(b.name for b in drawing.buildings) == ["Block A", "Block B"]


# ---------------------------------------------------------------------------
# The order given
# ---------------------------------------------------------------------------

def test_files_that_name_no_floor_are_taken_in_order_and_flagged(plan):
    paths = [plan("a.dxf"), plan("b.dxf", unit=6), plan("c.dxf", unit=1)]
    settled = MF.settle(entries(paths))
    assert [(e.name, e.keys, e.source) for e in settled] == [
        ("a.dxf", [0], "order"), ("b.dxf", [1], "order"), ("c.dxf", [2], "order")]
    drawing = build(paths)
    assert [l.stats["drawing"] for l in floors(drawing)] == ["a.dxf", "b.dxf", "c.dxf"]
    assert {l.designation for l in floors(drawing)} == {"assumed"}
    flagged = [r for r in drawing.review if r["code"] == "FILE_ORDER_ASSUMED"]
    assert len(flagged) == 1 and len(flagged[0]["structures"]) == 3


def test_one_unnamed_file_goes_between_its_neighbours_or_asks(plan):
    ground, unnamed = plan("GF.dxf"), plan("x.dxf", unit=6)
    second, first = plan("second.dxf"), plan("first.dxf", dx=1)
    assert by_name(MF.settle(entries([ground, unnamed, second])))["x.dxf"].keys == [1]
    assert by_name(MF.settle(entries([unnamed, first])))["x.dxf"].keys == [0]
    crowded = by_name(MF.settle(entries([ground, unnamed, first])))["x.dxf"]
    assert crowded.status == "problem" and "Choose its floor" in crowded.reason


def test_a_person_can_say_which_floor_against_the_title(plan):
    """The title in the drawing is wrong; what the person said is what is built."""
    paths = [plan("a.dxf", titled="FIRST FLOOR PLAN"), plan("b.dxf", titled="GROUND FLOOR PLAN")]
    levels = floors(build(paths, **{"a.dxf": {"floors": [0.0]}, "b.dxf": {"floors": [1.0]}}))
    assert [(l.name, l.stats["drawing"], l.designation) for l in levels] == [
        ("Ground floor", "a.dxf", "confirmed"), ("First floor", "b.dxf", "confirmed")]


def test_the_list_can_be_taken_as_the_order(plan):
    listed = entries([plan("b.dxf", titled="SECOND FLOOR PLAN"),
                      plan("a.dxf", titled="SECOND FLOOR PLAN", dx=3), plan("roof.dxf")])
    listed[0].found.storeys[0]["key"] = None        # as if untitled
    MF.in_order(listed)
    settled = MF.settle(listed)
    assert MF.problems(settled) == []
    assert [(e.name, e.keys) for e in settled] == [
        ("b.dxf", [0]), ("a.dxf", [1]), ("roof.dxf", [99])]


def test_forty_floors_in_forty_files(plan, tmp_path):
    ground = plan("Level 00.dxf")
    paths = [ground] + [shutil.copy(ground, tmp_path / ("Level %02d.dxf" % n))
                        for n in range(1, 40)]
    found = MF.inspect(ground)
    settled = MF.settle([MF.Entry(path=str(p), name=os.path.basename(str(p)), found=found)
                         for p in reversed(paths)])
    assert MF.problems(settled) == []
    levels = floors(MF.reconstruct(MF.sheets(settled)))
    assert len(levels) == 40
    assert [l.index for l in levels] == list(range(40))
    assert [l.stats["drawing"] for l in levels] == ["Level %02d.dxf" % n for n in range(40)]
    assert all(len(l.rooms) == 5 and len(l.openings) == 10 for l in levels)
    base = levels[0].bounds_min
    for level in levels:
        assert math.dist((level.bounds_min[0] + level.placement[0],
                          level.bounds_min[1] + level.placement[1]), base) < 2e-4


# ---------------------------------------------------------------------------
# One plan for several storeys
# ---------------------------------------------------------------------------

needs_repeats = pytest.mark.skipif(MF.ST is None, reason="storeys cannot repeat a plan yet")


@needs_repeats
def test_a_typical_plan_in_its_own_file_stands_for_its_floors(plan):
    paths = [plan("GF.dxf"), plan("typical.dxf", titled="TYPICAL FLOOR PLAN (1ST TO 9TH FLOOR)"),
             plan("roof.dxf")]
    settled = by_name(MF.settle(entries(paths)))
    assert settled["typical.dxf"].keys == list(range(1, 10))
    levels = floors(build(paths))
    assert len(levels) == 11
    assert [l.stats["drawing"] for l in levels] == ["GF.dxf"] + ["typical.dxf"] * 9 + ["roof.dxf"]
    assert {l.repeats for l in levels[2:10]} == {levels[1].id}


@needs_repeats
def test_two_floors_in_a_name_are_one_plan_only_if_the_file_holds_one(plan):
    one = MF.settle(entries([plan("first and second floor.dxf")]))[0]
    assert one.keys == [1, 2] and one.source == "file name"

    def beside(_doc, msp, k):
        draw(msp, k=k, dx=20)
    two = MF.settle(entries([plan("first and second floor.dxf", more=beside)]))[0]
    assert two.keys == [] and "does not say which floors" in two.notes[0]


@needs_repeats
def test_a_range_in_a_file_name_or_chosen_by_hand(plan):
    assert MF.floors_from_filename("typical floor 1-9.dxf") == list(range(1, 10))
    paths = [plan("GF.dxf"), plan("t.dxf", titled="TYPICAL FLOOR PLAN")]
    levels = floors(build(paths, **{"t.dxf": {"floors": [1.0, 2.0, 3.0]}}))
    assert [l.name for l in levels] == ["Ground floor", "First floor", "Second floor",
                                        "Third floor"]


# ---------------------------------------------------------------------------
# Odds and ends
# ---------------------------------------------------------------------------

def test_a_block_dropped_miles_away_does_not_land_on_the_next_floor(plan):
    def stray(_doc, msp, k):
        for n in range(2):
            msp.add_line(((9000 + n) * k, 0), ((9000 + n) * k, k), dxfattribs={"layer": "WALL"})
    paths = [plan("GF.dxf", more=stray), plan("FF.dxf")]
    drawing = build(paths)
    assert [len(l.rooms) for l in floors(drawing)] == [5, 5]
    assert drawing.bounds_max[0] < 100
    assert any("GF.dxf: 2 lines far away" in w for w in drawing.warnings)


def test_a_scale_given_by_hand_is_applied_to_every_file(plan):
    paths = [plan("GF.dxf", unit=4), plan("FF.dxf", unit=4)]
    settled = MF.settle(entries(paths))
    drawing = MF.reconstruct(MF.sheets(settled), user_scale=.002)
    assert [sum(r.area for r in l.rooms) for l in floors(drawing)] == \
        pytest.approx([4 * AREA, 4 * AREA], rel=1e-4)


def test_a_file_that_is_gone_is_named(plan):
    settled = MF.settle(entries([plan("GF.dxf"), plan("FF.dxf")]))
    chosen = MF.sheets(settled)
    os.remove(chosen[1].path)
    with pytest.raises(ReconstructionError, match="FF.dxf"):
        MF.reconstruct(chosen)


def test_the_two_floors_of_a_real_house_issued_separately(tmp_path):
    """The real two-storey house, cut into the two files an office would send."""
    source = os.path.join(REAL, "final_plan_19th_may.dxf")
    whole = floors(reconstruct(source))
    paths = []
    for level, name in zip(whole, ("a.dxf", "b.dxf")):
        doc = ezdxf.readfile(source)
        cad = RD.read(source)
        ox, oy = cad.origin_offset
        s = cad.units.scale_to_m
        x0, x1 = level.bounds_min[0] - 6, level.bounds_max[0] + 6
        other = whole[1 - whole.index(level)]
        if other.bounds_min[0] > level.bounds_min[0]:
            x1 = min(x1, other.bounds_min[0] - .5)
        else:
            x0 = max(x0, other.bounds_max[0] + .5)
        for e in list(doc.modelspace()):
            try:
                from ezdxf import bbox
                at = bbox.extents([e], fast=True).center.x * s - ox
            except Exception:
                at = None
            if at is None or not x0 <= at <= x1:
                doc.modelspace().delete_entity(e)
        path = str(tmp_path / name)
        doc.saveas(path)
        paths.append(path)
    levels = floors(build(paths))
    assert [l.name for l in levels] == ["Ground floor", "First floor"]
    assert [len(l.rooms) for l in levels] == [len(l.rooms) for l in whole]
    assert [sum(r.area for r in l.rooms) for l in levels] == pytest.approx(
        [sum(r.area for r in l.rooms) for l in whole], rel=1e-3)


def test_lifts_and_glass_of_every_file_keep_ids_of_their_own(plan):
    """Shafts are listed apart from the rooms, and a wall of glass is given its
    panes while its own sheet is read. Both have to survive being put together."""
    def core(_doc, msp, k):
        for a, b in (((12.115, 1), (14, 1)), ((14, 1), (14, 3)), ((14, 3), (12.115, 3)),
                     ((12.115, 1.115), (13.885, 1.115)), ((13.885, 1.115), (13.885, 2.885)),
                     ((13.885, 2.885), (12.115, 2.885))):
            msp.add_line((a[0] * k, a[1] * k), (b[0] * k, b[1] * k), dxfattribs={"layer": "WALL"})
        msp.add_text("LIFT", height=.2 * k, dxfattribs={"layer": "TEXT"}).set_placement(
            (12.7 * k, 1.9 * k))
    paths = [plan("ground.dxf", titled="GROUND FLOOR PLAN", more=core),
             plan("first.dxf", titled="FIRST FLOOR PLAN", unit=6, more=core)]
    levels = floors(build(paths))
    assert [[s.room_type for s in l.spaces] for l in levels] == [["shaft"], ["shaft"]]
    everything = [x.id for l in levels for x in (*l.rooms, *l.spaces)]
    assert len(set(everything)) == len(everything) == 12
    for l in levels:
        assert set(l.spaces[0].boundary_wall_ids) <= {w.id for w in l.walls}
