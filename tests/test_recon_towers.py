"""
Multi-storey buildings: every plan title becomes the storeys it stands for.

A sheet draws a floor once and says how many floors it is. Taken literally that
is one storey; these tests pin that it becomes all of them, in order, at the
right heights and exactly over one another, that a number which is not a storey
is never taken for one, and that whatever had to be guessed is put to the user.
"""

from __future__ import annotations

import json
import os

import pytest
from shapely.geometry import Point, Polygon

from modules.recon import compat
from modules.recon import levels as LV
from modules.recon import storey_titles as ST
from modules.recon.ir import LEVELS_AMBIGUOUS, LEVELS_RESOLVED, drawing_from_dict
from modules.recon.pipeline import describe, reconstruct
from storey_sheets import plate, risers, row, sheet


def build(tmp_path, plans, *, wall_height=3.0, storeys=None, **kw):
    return reconstruct(sheet(tmp_path / "s.dxf", plans, **kw), wall_height=wall_height,
                       storeys=storeys)


def names(building):
    return [l.name for l in building.levels]


def codes(d):
    return [r["code"] for r in d.review]


# ---------------------------------------------------------------------------
# Reading a title
# ---------------------------------------------------------------------------

def span(a, b):
    return tuple(range(a, b + 1))


class TestWhatATitleStandsFor:
    @pytest.mark.parametrize("text,storeys", [
        ("TYPICAL FLOOR PLAN (1ST TO 9TH FLOOR)", span(1, 9)),
        ("2nd-14th FLOOR PLAN", span(2, 14)),
        ("FLOORS 3 \u2013 12", span(3, 12)),
        ("LEVEL 03-12", span(3, 12)),
        ("LEVEL 3 TO LEVEL 12 PLAN", span(3, 12)),
        ("L2-L9 PLAN", span(2, 9)),
        ("1st & 2nd FLOOR PLAN", (1, 2)),
        ("TYPICAL 2ND, 4TH, 6TH FLOOR PLAN", (2, 4, 6)),
        ("TYPICAL FLOOR PLAN (2ND TO 7TH & 9TH TO 14TH)", span(2, 7) + span(9, 14)),
        ("TYPICAL FLOOR PLAN 2ND TO 14TH FLOOR (EXCEPT 7TH & 13TH FLOOR)",
         (2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 14)),
        ("EVEN FLOOR PLAN (2ND TO 12TH)", (2, 4, 6, 8, 10, 12)),
        ("ODD FLOORS (1ST TO 9TH)", (1, 3, 5, 7, 9)),
        ("FIRST TO FIFTH FLOOR PLAN", span(1, 5)),
        ("TWENTY FIRST TO THIRTIETH FLOOR PLAN", span(21, 30)),
        ("TYPICAL FLOOR PLAN FROM 2ND FLOOR TO 20TH FLOOR", span(2, 20)),
        ("TYPICAL FLOOR PLAN (1ST TO 9TH) LVL +3.00 TO +27.00", span(1, 9)),
        ("TOWER A TYPICAL FLOOR PLAN 3RD-20TH", span(3, 20)),
        ("TYPICAL FLOOR PLAN (1ST TO 9TH FLOOR) UNIT 2 BHK", span(1, 9)),
        ("9TH TO 1ST FLOOR PLAN", span(1, 9)),
        ("GROUND TO 3RD FLOOR PLAN", span(0, 3)),
        ("BASEMENT 1 TO 3 PLAN", (-3, -2, -1)),
        ("B1 & B2 FLOOR PLAN", (-2, -1)),
        # German, Spanish, French, Dutch, Portuguese
        ("1. - 5. OBERGESCHOSS", span(1, 5)), ("GRUNDRISS 1.-5. OG", span(1, 5)),
        ("PLANTAS 1 A 9", span(1, 9)), ("PLANTA TIPO (1 A 9)", span(1, 9)),
        ("\u00c9TAGES 2 \u00c0 8", span(2, 8)), ("1ER AU 5EME ETAGE", span(1, 5)),
        ("Plan R+1 \u00e0 R+8", span(1, 8)), ("1e t/m 5e verdieping", span(1, 5)),
        ("1\u00ba AO 9\u00ba ANDAR", span(1, 9)),
    ])
    def test_ranges_and_lists(self, text, storeys):
        assert ST.read(text).storeys == storeys
        tag = LV.parse_level(text)
        assert tag.storeys == tuple(float(v) for v in storeys)
        assert (tag.key, tag.kind) == (storeys[0], "level")

    @pytest.mark.parametrize("text", [
        "TYPICAL FLOOR PLAN", "TYP. FLR. PLAN", "REGELGESCHOSS", "PLANTA TIPO",
        "ETAGE COURANT", "TYPICAL FLOOR PLAN SCALE 1-100", "TYPICAL FLOOR PLAN 1:100",
        "TYPICAL FLOOR PLAN 1-100", "TYPE 1-4 TYPICAL FLOOR PLAN",
        "SHEET 3-12 TYPICAL FLOOR PLAN", "TYPICAL FLOOR PLAN A-101",
        "TOWER 1 & 2 TYPICAL FLOOR PLAN", "TYPICAL FLOOR PLAN 12-03-2024",
        "TYPICAL FLOOR PLAN LVL +3000", "TYPICAL FLOOR PLAN 1/8\"=1'-0\"",
        "TYPICAL FLOOR PLAN (G+9)",
    ])
    def test_a_typical_plan_that_names_no_floor(self, text):
        assert ST.read(text).storeys == () and ST.read(text).typical
        assert LV.parse_level(text).kind == "typical"

    @pytest.mark.parametrize("text", [
        "SCALE 1-100", "FLOOR PLAN 12-03-2024", "1-2 BHK FLOOR PLAN", "LEVEL 1 - 2 BHK",
        "UNIT 1-4 PLAN", "A-101", "UP TO 9TH FLOOR", "STAIR FROM 1ST TO 9TH FLOOR",
        "1ST TO 9TH FLOOR SLAB", "1ST TO 9TH FLOOR AREA", "LIFT 1ST TO 9TH FLOOR",
        "TYPICAL DOOR DETAIL", "TYPICAL TOILET PLAN", "TYPICAL UNIT PLAN", "BEDROOM 1",
        "12'-0\" X 10'-6\"", "3000 - 4500", "FFL +3.150", "SCHNITT 1-1", "GRID 1-9 LEVEL 2",
        "2ND FLOOR PLAN, 1/8\" = 1'-0\"", "FIRST FLOOR PLAN 1/4\" = 1'-0\"",
        "SECOND FLOOR PLAN - 2ND STAGE", "LEVEL 2 PLAN - UNITS 201-212", "UNITS 101-112 FLOOR PLAN",
    ])
    def test_numbers_that_are_not_storeys(self, text):
        assert ST.read(text) is None, ST.read(text)
        tag = LV.parse_level(text)
        assert tag is None or not tag.storeys

    @pytest.mark.parametrize("text", ["GROUND & FIRST FLOOR PLANS",
                                      "GROUND FLOOR PLAN & FIRST FLOOR PLAN"])
    def test_a_title_over_several_plans_names_none_of_them(self, text):
        assert ST.read(text).several_plans
        assert LV.parse_level(text).kind == "sheet"

    @pytest.mark.parametrize("text,key,name", [
        ("PODIUM FLOOR PLAN", 0.6, "Podium"), ("PODIUM LEVEL 2 PLAN", 0.602, "Podium 2"),
        ("PARKING FLOOR PLAN", 0.0, "Parking floor"),
        ("BASEMENT PARKING PLAN", -1.0, "Basement"),
        ("LOWER BASEMENT FLOOR PLAN", -2.0, "Lower basement"),
        ("2ND BASEMENT PLAN", -2.0, "Basement 2"), ("BASEMENT II PLAN", -2.0, "Basement 2"),
        ("TYPICAL BASEMENT FLOOR PLAN", -1.0, "Basement"),
        ("PENTHOUSE FLOOR PLAN", 97.0, "Penthouse"), ("ATTIC FLOOR PLAN", 98.0, "Attic"),
        ("REFUGE FLOOR PLAN (8TH FLOOR)", 8.0, "Eighth floor"),
        ("MAIN FLOOR PLAN", 0.0, "Main floor"), ("LEVEL -1", -1.0, "Basement"),
        ("LEVEL - 1", 1.0, "First floor"), ("13TH FLOOR PLAN", 13.0, "13th floor"),
        ("TWENTY FIRST FLOOR PLAN", 21.0, "21st floor"), ("NIVEL 3", 3.0, "Third floor"),
        ("FIRST FLOOR ROOF PLAN", 99.0, "Roof"),
        ("3RD FLOOR & TERRACE PLAN", 3.0, "Third floor"),
        ("2ND FLOOR PLAN, 1/8\" = 1'-0\"", 2.0, "Second floor"),
        ("SECOND FLOOR PLAN - 2ND STAGE", 2.0, "Second floor"),
    ])
    def test_storeys_named_by_a_word(self, text, key, name):
        tag = LV.parse_level(text)
        assert (round(tag.key, 6), tag.name) == (key, name)

    @pytest.mark.parametrize("text,expected", [
        ("TOWER A & B TYPICAL FLOOR PLAN", "TOWER A & B"), ("TOWERS A, B AND C", "TOWER A & B & C"),
        ("TOWER 1, 2ND FLOOR PLAN", "TOWER 1"), ("TOWER A TYPICAL FLOOR PLAN (1ST TO 9TH FLOOR)", "TOWER A"),
    ])
    def test_buildings_in_titles(self, text, expected):
        assert LV.parse_building(text) == expected


# ---------------------------------------------------------------------------
# From titles to a stack of storeys
# ---------------------------------------------------------------------------

class TestTypicalFloors:
    def test_one_plan_becomes_every_storey_it_names(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN (1ST TO 9TH FLOOR)",
                                 "TERRACE FLOOR PLAN"]))
        b, = d.buildings
        assert [l.index for l in b.levels] == list(range(11))
        assert [l.id for l in b.levels] == ["b1.l%d" % n for n in range(11)]
        assert names(b)[1:4] == ["First floor", "Second floor", "Third floor"]
        assert [round(l.elevation, 6) for l in b.levels] == [3.0 * n for n in range(11)]
        assert [l.repeats for l in b.levels] == [None, None] + ["b1.l1"] * 8 + [None]
        assert d.level_structure["status"] == LEVELS_RESOLVED
        assert not d.review

    def test_a_copy_is_a_whole_storey_with_ids_of_its_own(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "1ST TO 4TH FLOOR PLAN"]))
        first, second = d.level("b1.l1"), d.level("b1.l2")
        for kind in ("walls", "rooms", "openings", "nodes"):
            ids = [x.id for l in d.levels() for x in getattr(l, kind)]
            assert ids and len(ids) == len(set(ids)), kind
            assert len(getattr(first, kind)) == len(getattr(second, kind))
        for a, b in zip(first.walls, second.walls):
            assert (a.start, a.end, a.thickness, a.kind) == (b.start, b.end, b.thickness, b.kind)
            assert b.level_id == "b1.l2"
        for a, b in zip(first.rooms, second.rooms):
            assert (a.polygon, a.area, a.label) == (b.polygon, b.area, b.label)
        assert first.placement == second.placement
        # Whatever a copy refers to is on the same storey.
        walls = {w.id: w for w in second.walls}
        rooms, holes = {r.id for r in second.rooms}, {o.id for o in second.openings}
        nodes = {n.id for n in second.nodes}
        for o in second.openings:
            assert o.id in walls[o.wall_id].opening_ids and set(o.rooms) <= rooms
        for r in second.rooms:
            assert set(r.boundary_wall_ids) <= set(walls) and set(r.opening_ids) <= holes
            assert set(r.neighbour_ids) <= rooms
        for w in second.walls:
            assert {n for n in w.node_ids if n} <= nodes
        for n in second.nodes:
            assert set(n.wall_ids) <= set(walls)

    def test_it_survives_the_model_file(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "1ST TO 4TH FLOOR PLAN"]))
        data = json.loads(json.dumps(d.as_dict()))
        assert [l["repeats"] for l in data["buildings"][0]["levels"]] == \
            [None, None, "b1.l1", "b1.l1", "b1.l1"]
        again = drawing_from_dict(data)
        assert [l.repeats for l in again.levels()] == [l.repeats for l in d.levels()]

    def test_odd_and_even_floors_alternate(self, tmp_path):
        d = build(tmp_path, row(["STILT FLOOR PLAN", "TYPICAL 2ND, 4TH, 6TH FLOOR PLAN",
                                 "TYPICAL 1ST, 3RD, 5TH FLOOR PLAN"]))
        b, = d.buildings
        plans = [l.stats["structure"] for l in b.levels]
        assert plans[1:] == [plans[1], plans[2]] * 3 and len(set(plans)) == 3
        assert [l.repeats for l in b.levels] == \
            [None, None, None, "b1.l1", "b1.l2", "b1.l1", "b1.l2"]

    def test_a_title_on_two_lines_is_one_title(self, tmp_path):
        for lines in (("TYPICAL FLOOR PLAN", "(1ST TO 9TH FLOOR)"), ("1ST TO", "9TH FLOOR PLAN")):
            d = build(tmp_path, row(["GROUND FLOOR PLAN", lines, "TERRACE PLAN"]))
            assert [len(b.levels) for b in d.buildings] == [11], lines

    def test_a_floor_with_a_plan_of_its_own_is_built_from_it(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN (1ST TO 6TH FLOOR)",
                                 "REFUGE FLOOR PLAN (4TH FLOOR)"]))
        b, = d.buildings
        assert len(b.levels) == 7 and names(b)[4] == "Fourth floor"
        assert b.levels[4].repeats is None
        assert b.levels[4].stats["structure"] != b.levels[3].stats["structure"]
        assert [l.repeats for l in b.levels[5:]] == ["b1.l1", "b1.l1"]

    def test_a_refuge_floor_fills_the_gap_left_for_it(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "REFUGE FLOOR PLAN",
                                 "TYPICAL FLOOR PLAN (1ST TO 3RD & 5TH TO 7TH FLOOR)"]))
        b, = d.buildings
        assert names(b)[4] == "Refuge floor" and len(b.levels) == 8

    def test_floors_past_belief_are_cut_short_and_said_so(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "LEVELS 1 TO 300 PLAN"]))
        assert len(d.buildings[0].levels) == 1 + ST.MAX_REPEATS
        said = next(r for r in d.review if r["code"] == "STOREY_COUNT_CAPPED")
        assert "300" in said["message"]


    def test_two_ranges_that_overlap_are_put_to_the_user(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "1ST TO 5TH FLOOR PLAN",
                                 "3RD TO 9TH FLOOR PLAN"]))
        assert len(d.buildings[0].levels) == 10
        assert codes(d) == ["STOREY_TITLES_OVERLAP"]
        assert "third to fifth floor" in d.review[0]["message"]


class TestTypicalFloorsThatDoNotSay:
    def test_they_fill_what_the_other_titles_leave_open(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN", "5TH FLOOR PLAN",
                                 "TERRACE FLOOR PLAN"]))
        b, = d.buildings
        assert names(b) == ["Ground floor", "First floor", "Second floor", "Third floor",
                            "Fourth floor", "Fifth floor", "Roof"]
        assert [bool(l.repeats) for l in b.levels] == [False, False, True, True, True, False, False]
        assert codes(d) == ["TYPICAL_STOREYS_INFERRED"], "a guess is put to the user"

    def test_or_what_the_sheet_says_the_building_has(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN", "TERRACE PLAN"]),
                  texts=[("PROPOSED RESIDENTIAL BUILDING (G+9)", (5, -14))])
        assert len(d.buildings[0].levels) == 11
        assert codes(d) == ["TYPICAL_STOREYS_INFERRED"] and "G+9" in d.review[0]["message"]

    def test_with_nothing_to_go_by_it_is_built_once_between_its_neighbours(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "TERRACE PLAN", "TYPICAL FLOOR PLAN"]))
        assert names(d.buildings[0]) == ["Ground floor", "Typical floor", "Roof"]
        assert codes(d) == ["TYPICAL_FLOOR_COUNT_UNKNOWN"]

    def test_alone_it_is_one_storey_and_flagged(self, tmp_path):
        d = build(tmp_path, row(["TYPICAL FLOOR PLAN"]))
        assert [len(b.levels) for b in d.buildings] == [1]
        assert codes(d) == ["TYPICAL_FLOOR_COUNT_UNKNOWN"]

    def test_two_of_them_are_not_stacked_on_a_guess(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN", "TYPICAL FLOOR PLAN"]))
        assert [len(b.levels) for b in d.buildings] == [1, 1, 1]
        assert d.level_structure["status"] == LEVELS_AMBIGUOUS


class TestTheOrderOfStoreys:
    @pytest.mark.parametrize("titles,expected,first", [
        (["PENTHOUSE FLOOR PLAN", "MEZZANINE FLOOR PLAN", "FIRST FLOOR PLAN",
          "BASEMENT FLOOR PLAN", "GROUND FLOOR PLAN"],
         ["Basement", "Ground floor", "Mezzanine", "First floor", "Penthouse"], -1),
        (["UPPER BASEMENT PLAN", "LOWER BASEMENT PLAN", "GROUND FLOOR PLAN", "STILT FLOOR PLAN",
          "FIRST FLOOR PLAN"],
         ["Lower basement", "Upper basement", "Stilt floor", "Ground floor", "First floor"], -2),
        (["TERRACE FLOOR PLAN", "ROOF PLAN", "HEADROOM PLAN", "GROUND FLOOR PLAN"],
         ["Ground floor", "Terrace", "Headroom", "Roof"], 0),
        (["B1 FLOOR PLAN", "B2 FLOOR PLAN", "PODIUM PLAN", "GROUND FLOOR PLAN", "FIRST FLOOR PLAN"],
         ["Basement 2", "Basement", "Ground floor", "Podium", "First floor"], -2),
        (["UPPER LEVEL PLAN", "MAIN LEVEL PLAN", "LOWER LEVEL PLAN"],
         ["Lower floor", "Main floor", "Upper floor"], -1),
        (["UPPER FLOOR PLAN", "FIRST FLOOR PLAN"], ["First floor", "Upper floor"], 0),
        (["MID LEVEL PLAN", "UPPER LEVEL PLAN", "LOWER LEVEL PLAN"],
         ["Lower floor", "Middle level", "Upper floor"], 0),
        (["ROOF PLAN", "LEVELS 98-100 PLAN"],
         ["98th floor", "99th floor", "100th floor", "Roof"], 0),
    ])
    def test_words_and_numbers_together(self, tmp_path, titles, expected, first):
        d = build(tmp_path, row(titles))
        b, = d.buildings
        assert names(b) == expected
        assert [l.index for l in b.levels] == list(range(first, first + len(expected)))
        assert [round(l.elevation, 6) for l in b.levels] == \
            [3.0 * n for n in range(first, first + len(expected))]

    def test_a_storey_nobody_drew_is_missed_out_loud(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "FIRST FLOOR PLAN", "THIRD FLOOR PLAN"]))
        assert [l.elevation for l in d.buildings[0].levels] == [0.0, 3.0, 6.0]
        assert codes(d) == ["STOREYS_NOT_DRAWN"] and "second floor" in d.review[0]["message"]

    def test_the_title_of_a_sheet_does_not_double_one_of_its_plans(self, tmp_path):
        d = build(tmp_path, row([None, None]), texts=[("GROUND & FIRST FLOOR PLAN", (1, -1.6))])
        assert sum(len(b.levels) for b in d.buildings) == 2
        assert d.level_structure["status"] == LEVELS_AMBIGUOUS


class TestTowers:
    PLANS = (row(["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN (1ST TO 4TH)", "TERRACE PLAN"]) +
             row(["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN (1ST TO 6TH)", "TERRACE PLAN"],
                 y=-26, w=11.0))

    def test_named_in_every_title(self, tmp_path):
        plans = (row(["TOWER A - GROUND FLOOR PLAN", "TOWER A - TYPICAL FLOOR PLAN (1ST TO 4TH)"])
                 + row(["TOWER B - GROUND FLOOR PLAN", "TOWER B - TYPICAL FLOOR PLAN (1ST TO 6TH)"],
                       y=-20, w=11.0))
        d = build(tmp_path, plans)
        assert {b.name: len(b.levels) for b in d.buildings} == {"Tower A": 5, "Tower B": 7}
        assert not d.review
        ids = [w.id for w in d.walls]
        assert len(ids) == len(set(ids))

    def test_named_once_over_each_row(self, tmp_path):
        d = build(tmp_path, self.PLANS, texts=[("TOWER A", (20, 11.5)), ("TOWER B", (20, -14.5))])
        assert {b.name: len(b.levels) for b in d.buildings} == {"Tower A": 6, "Tower B": 8}
        for b in d.buildings:
            rows = {round(l.bounds_min[1]) for l in b.levels}
            assert len(rows) == 1, "a tower is drawn on one row"
        assert codes(d) == ["BUILDINGS_BY_HEADING"]

    def test_not_named_at_all_they_are_not_guessed_at(self, tmp_path):
        d = build(tmp_path, self.PLANS)
        assert d.level_structure["status"] == LEVELS_AMBIGUOUS
        assert all(len(b.levels) == 1 for b in d.buildings)


# ---------------------------------------------------------------------------
# Heights
# ---------------------------------------------------------------------------

def marked(titles, marks):
    return [dict(p, notes=[(t, (3.0, 4.0 - 0.4 * n)) for n, t in enumerate(m)])
            for p, m in zip(row(titles), marks)]


class TestHeights:
    @pytest.mark.parametrize("text,want", [
        ("+3.00 LVL", (3.0, 2)), ("LVL +3.0", (3.0, 2)), ("(+) 3.150", (3.15, 2)),
        ("FFL +6400", (6.4, 0)), ("+6400 LVL", (6.4, 2)), ("+3.00 M LVL", (3.0, 2)),
        ("+3.150 FFL", (3.15, 0)),
    ])
    def test_ways_of_writing_a_level(self, text, want):
        value, rank = LV.parse_mark(text)
        assert (round(value, 6), rank) == want

    @pytest.mark.parametrize("text", ["+3 LVL", "LEVEL 2", "+100", "- 3.150", "2.1 LVL PLAN"])
    def test_and_what_is_not_one(self, text):
        assert LV.parse_mark(text) is None

    def test_a_level_for_every_storey_of_the_plan(self, tmp_path):
        d = build(tmp_path, marked(
            ["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN (1ST TO 4TH FLOOR)", "TERRACE PLAN"],
            [["+0.00 LVL"], ["+3.60 LVL", "+6.80 LVL", "+10.00 LVL", "+13.20 LVL"],
             ["+16.40 LVL"]]))
        levels = d.buildings[0].levels
        assert [l.elevation for l in levels] == pytest.approx([0, 3.6, 6.8, 10.0, 13.2, 16.4])
        assert [l.height for l in levels[:-1]] == pytest.approx([3.6, 3.2, 3.2, 3.2, 3.2])
        assert {l.elevation_source for l in levels[1:]} == {"measured"}

    def test_written_in_one_line(self, tmp_path):
        d = build(tmp_path, marked(
            ["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN (1ST TO 4TH FLOOR)"],
            [["+0.00 LVL"], ["LVL +3.60, +6.80, +10.00, +13.20"]]))
        assert [l.elevation for l in d.buildings[0].levels] == \
            pytest.approx([0, 3.6, 6.8, 10.0, 13.2])

    def test_the_first_and_the_next_plans_are_enough(self, tmp_path):
        d = build(tmp_path, marked(
            ["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN (1ST TO 4TH FLOOR)", "TERRACE PLAN"],
            [["FFL +0"], ["FFL +4200"], ["FFL +16600"]]))
        levels = d.buildings[0].levels
        assert [l.elevation for l in levels] == pytest.approx([0, 4.2, 7.3, 10.4, 13.5, 16.6])
        assert [l.height for l in levels[1:5]] == pytest.approx([3.1] * 4)
        assert {round(w.height, 4) for w in levels[3].walls} == {3.1}

    def test_the_first_and_last_in_the_title(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN (LVL +0.00)",
                                 "TYPICAL FLOOR PLAN (1ST TO 4TH) LVL +4.20 TO +13.50"]))
        levels = d.buildings[0].levels
        assert [l.elevation for l in levels] == pytest.approx([0, 4.2, 7.3, 10.4, 13.5])
        assert levels[-1].height == pytest.approx(3.1), "the top one is as high as the rest"

    def test_with_nothing_written_they_rise_by_the_height_asked_for(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "1ST TO 4TH FLOOR PLAN"]), wall_height=3.3)
        assert [l.elevation for l in d.buildings[0].levels] == \
            pytest.approx([0, 3.3, 6.6, 9.9, 13.2])
        assert {l.elevation_source for l in d.buildings[0].levels[1:]} == {"estimated"}


# ---------------------------------------------------------------------------
# Standing over one another
# ---------------------------------------------------------------------------

CORE = (14.0, 12.0)


@pytest.fixture(scope="module")
def tower(tmp_path_factory):
    """A 40 x 30 m podium, twelve floors of a 15 x 14 m tower on it, and a roof."""
    path = tmp_path_factory.mktemp("tower") / "t.dxf"
    small = dict(x=9.0, y=8.0, core=CORE)
    return reconstruct(sheet(path, [
        dict(walls=plate(40, 30, core=CORE, cross=(10.0, 25.0)), title="PODIUM FLOOR PLAN",
             stairs=risers(CORE)),
        dict(walls=plate(15, 14, cross=(12.0,), **small), at=(50.013, 3.007),
             title="TYPICAL FLOOR PLAN (1ST TO 12TH FLOOR)", stairs=risers(CORE)),
        dict(walls=plate(15, 14, cross=(), **small), at=(80.0, 1.0), title="TERRACE FLOOR PLAN"),
    ]), wall_height=3.0)


class TestATowerOnAPodium:
    def test_every_storey_is_where_it_stands(self, tower):
        """The most wall coincides with the tower in a corner of the podium; the
        core says where it really is."""
        podium, *floors, roof = tower.buildings[0].levels
        assert podium.placement == (0.0, 0.0) and len(floors) == 12
        for l in floors:
            assert l.placement == pytest.approx((-50.013, -3.007), abs=0.002)
        assert roof.placement == pytest.approx((-80.0, -1.0), abs=0.002)
        assert "LOW_LEVEL_REGISTRATION" not in codes(tower)

    def test_a_stair_climbs_out_of_every_storey_below_the_top(self, tower):
        levels = tower.buildings[0].levels
        assert [len(l.stairs) for l in levels] == [1] * 13 + [0]
        ids = [s.id for l in levels for s in l.stairs]
        assert len(ids) == len(set(ids))
        for l, above in zip(levels, levels[1:]):
            stair, = l.stairs
            assert (stair.level_id, stair.to_level_id) == (l.id, above.id)
            assert stair.rise == pytest.approx(above.elevation - l.elevation)

    def test_the_wells_line_up_and_every_slab_is_open_over_them(self, tower):
        levels = tower.buildings[0].levels
        wells = []
        for l, above in zip(levels, levels[1:]):
            void = Polygon([(x + l.placement[0], y + l.placement[1])
                            for x, y in l.stairs[0].void])
            wells.append(void.bounds)
            for part, rest in above.floor_cuts.items():
                for piece in rest:
                    left = Polygon([(x + above.placement[0], y + above.placement[1])
                                    for x, y in piece["outer"]],
                                   [[(x + above.placement[0], y + above.placement[1])
                                     for x, y in h] for h in piece["holes"]])
                    assert left.intersection(void).area < 1e-3, (above.id, part)
            assert any(k.startswith("part:") for k in above.floor_cuts), above.id
            assert l.ceiling_cuts, l.id
        for well in wells[1:]:
            assert well == pytest.approx(wells[0], abs=0.003)

    def test_what_differs_between_copies_belongs_to_each(self, tower):
        """The cuts name rooms, and a copy's rooms have names of their own."""
        for l in tower.buildings[0].levels:
            own = {r.id for r in l.rooms}
            for cuts in (l.floor_cuts, l.ceiling_cuts):
                assert {k for k in cuts if not k.startswith("part:")} <= own

    def test_shafts_kept_apart_from_the_rooms_still_line_it_up(self, tmp_path):
        """Shafts are listed as ``spaces`` rather than rooms. With no stair
        drawn they are all there is to hold the tower in its place."""
        small = dict(x=9.0, y=8.0, core=CORE, stair=False)
        plans = [dict(walls=plate(40, 30, core=CORE, stair=False, cross=(10.0, 25.0)),
                      title="PODIUM FLOOR PLAN"),
                 dict(walls=plate(15, 14, cross=(12.0,), **small), at=(50.013, 3.007),
                      title="1ST TO 3RD FLOOR PLAN")]
        for p in plans:
            p["notes"] = [("LIFT", (CORE[0] + 0.7, CORE[1] + 0.9))]
        d = build(tmp_path, plans)
        assert d.level("b1.l1").placement == pytest.approx((-50.013, -3.007), abs=0.002)
        assert "LOW_LEVEL_REGISTRATION" not in codes(d)
        levels = d.buildings[0].levels
        assert [[sp.room_type for sp in l.spaces] for l in levels] == [["shaft"]] * 4
        # A copied storey has shafts of its own, that say where they are.
        assert len({sp.id for l in levels for sp in l.spaces}) == 4
        assert all(sp.level_id == l.id for l in levels for sp in l.spaces)

    def test_a_plate_with_nothing_in_common_is_not_placed_in_silence(self, tmp_path):
        d = build(tmp_path, [
            dict(walls=plate(40, 30, cross=(10.0, 25.0)), title="PODIUM FLOOR PLAN"),
            dict(walls=plate(15, 14, cross=(7.0,)), at=(50, 0), title="1ST TO 3RD FLOOR PLAN")])
        assert codes(d).count("LOW_LEVEL_REGISTRATION") == 1

    def test_a_stair_left_out_is_reported_once_for_a_repeated_plan(self, tmp_path):
        core = (2.0, 2.0)
        few = risers(core, count=4)
        d = build(tmp_path, [
            dict(walls=plate(15, 14, core=core, cross=(9.0,)), at=(n * 20.0, 0), title=t, stairs=few)
            for n, t in enumerate(["GROUND FLOOR PLAN", "1ST TO 8TH FLOOR PLAN"])])
        assert not any(l.stairs for l in d.levels())
        assert codes(d).count("STAIR_NOT_BUILT") == 2, "once for each plan that draws it"


# ---------------------------------------------------------------------------
# The order set by hand
# ---------------------------------------------------------------------------

class TestAnOrderSetByHand:
    TITLES = ["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN (1ST TO 3RD FLOOR)", "TERRACE PLAN"]

    def order(self, d):
        return [[l.stats["structure"] for l in b.levels if not l.repeats] for b in d.buildings]

    def test_confirming_the_drawings_own_changes_nothing(self, tmp_path):
        for titles in (self.TITLES, ["STILT FLOOR PLAN", "TYPICAL 2ND, 4TH FLOOR PLAN",
                                     "TYPICAL 1ST, 3RD FLOOR PLAN"]):
            plans = row(titles)
            d = build(tmp_path, plans)
            again = build(tmp_path, plans, storeys=self.order(d))
            assert [(l.name, l.repeats, l.elevation) for l in again.levels()] == \
                [(l.name, l.repeats, l.elevation) for l in d.levels()]
            assert {l.designation for l in again.levels()} == {"confirmed"}

    def test_a_plan_moved_takes_its_storeys_with_it(self, tmp_path):
        plans = row(self.TITLES)
        (ground, typical, roof), = self.order(build(tmp_path, plans))
        d = build(tmp_path, plans, storeys=[[typical, ground, roof]])
        assert [l.stats["structure"] for l in d.levels()] == [typical] * 3 + [ground, roof]
        assert [l.elevation for l in d.levels()] == [0.0, 3.0, 6.0, 9.0, 12.0]
        assert names(d.buildings[0])[-1] == "Roof"

    def test_a_plan_taken_out_leaves_the_rest_repeated(self, tmp_path):
        plans = row(self.TITLES)
        (ground, typical, roof), = self.order(build(tmp_path, plans))
        d = build(tmp_path, plans, storeys=[[ground, typical], [roof]])
        assert sorted(len(b.levels) for b in d.buildings) == [1, 4]


# ---------------------------------------------------------------------------
# What reads the model
# ---------------------------------------------------------------------------

class TestReaders:
    def test_geometry_holds_each_plan_once_and_every_storey(self, tower):
        g = json.loads(json.dumps(compat.to_geometry_json(tower)))
        levels = g["metadata"]["levels"]
        assert len(levels) == 14
        assert {r["level_id"] for r in g["rooms"]} == {l["id"] for l in levels if not l["repeats"]}
        assert len(g["walls"]) == sum(len(l.walls) for l in tower.levels() if not l.repeats)
        # The ending turns a drawn room's id into its copy's.
        by_id = {l.id: l for l in tower.levels()}
        for l in levels:
            if l["repeats"]:
                assert [r.id + l["suffix"] for r in by_id[l["repeats"]].rooms] == \
                    [r.id for r in by_id[l["id"]].rooms]

    def test_findings_are_said_once_for_a_repeated_plan(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "1ST TO 9TH FLOOR PLAN"]))
        assert not [w for w in d.validation["warnings"] if w.startswith("b1.l5")]
        assert d.validation["quality"]["level_count"] == 10
        assert len([l for l in describe(d) if "repeated as" in l]) == 1

    def test_the_evidence_cites_the_storeys_drawn(self, tmp_path):
        d = build(tmp_path, row(["GROUND FLOOR PLAN", "1ST TO 9TH FLOOR PLAN"]))
        drawn = {w.id for l in d.levels() if not l.repeats for w in l.walls}
        assert set(d.source_evidence["links"]["walls"]) == drawn


def test_a_tower_costs_what_its_plans_cost(tmp_path):
    """Thirty storeys from three plans: the work is three storeys' work."""
    plans = [dict(walls=plate(60, 18, cross=tuple(4.0 * n for n in range(1, 15))),
                  at=(0, -30.0 * n), title=t)
             for n, t in enumerate(["GROUND FLOOR PLAN", "TYPICAL FLOOR PLAN (1ST TO 28TH FLOOR)",
                                    "TERRACE PLAN"])]
    three = [dict(p, title=t) for p, t in zip(plans, ["GROUND FLOOR PLAN", "FIRST FLOOR PLAN",
                                                      "TERRACE PLAN"])]
    low, high = build(tmp_path, three), build(tmp_path, plans)
    assert (len(list(low.levels())), len(list(high.levels()))) == (3, 30)
    assert high.timings["total"] < 2.0 * low.timings["total"] + 2.0


# ---------------------------------------------------------------------------
# The floors as the review page asks about them
# ---------------------------------------------------------------------------

def test_the_review_page_orders_plans_not_storeys(tmp_path):
    import os
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                    "modules"))
    import project_api
    plans = row(["STILT FLOOR PLAN", "TYPICAL 2ND, 4TH FLOOR PLAN", "TYPICAL 1ST, 3RD FLOOR PLAN"])
    d = build(tmp_path, plans)
    os.makedirs(tmp_path / "p" / "data")
    d.to_json(str(tmp_path / "p" / "data" / "building.json"))
    floors = project_api._floors(str(tmp_path / "p"))
    assert [(p["name"], p["storeys"], p["top_name"]) for p in floors["plans"]] == [
        ("Stilt floor", 1, "Stilt floor"), ("First floor", 2, "Third floor"),
        ("Second floor", 2, "Fourth floor")]
    # What the page sends back is the same building.
    again = build(tmp_path, plans, storeys=floors["buildings"])
    assert [(l.name, l.stats["structure"]) for l in again.levels()] == \
        [(l.name, l.stats["structure"]) for l in d.levels()]


def test_columns_with_nothing_over_them_are_said_and_not_built(tmp_path):
    """Twelve stand clear of a house no wider than its walls, and one is in a wall."""
    import ezdxf
    path = sheet(tmp_path / "s.dxf", row(["STILT FLOOR PLAN", "FIRST FLOOR PLAN"]))
    doc = ezdxf.readfile(path)
    k = {4: 1000.0, 6: 1.0}[doc.header["$INSUNITS"]]
    for x, y in [(-5 + 4 * i, y) for i in range(6) for y in (-4, 13)] + [(0.1, 4.0)]:
        doc.modelspace().add_lwpolyline(
            [((x + a) * k, (y + b) * k) for a, b in ((0, 0), (.3, 0), (.3, .6), (0, .6))],
            close=True, dxfattribs={"layer": "COLUMN"})
    doc.saveas(path)
    d = reconstruct(path)
    assert [len(b.levels) for b in d.buildings] == [2]
    said = [r["message"] for r in d.review if r["code"] == "COLUMNS_NOT_BUILT"]
    assert len(said) == 1 and said[0].startswith("12 columns ")
    assert not [c for l in d.levels() for c in l.columns]


def _on_stilts(tmp_path, layer):
    """A stair core among twelve columns, under three storeys of 24 x 14 m."""
    import ezdxf
    core = (10.0, 5.0)
    path = str(tmp_path / "stilts.dxf")
    plans = [dict(walls=plate(4, 4, x=10.0, y=5.0, core=core, stair=False), title="STILT FLOOR PLAN"),
             dict(walls=plate(24, 14, core=core, stair=False, cross=(8.0, 16.0)), at=(40.0, 0.0),
                  title="1ST TO 3RD FLOOR PLAN")]
    for p in plans:
        p["notes"] = [("LIFT", (core[0] + 0.7, core[1] + 0.9))]
    d0 = build(tmp_path, plans)
    source = d0.source_path
    doc = ezdxf.readfile(source)
    k = 1.0 / d0.units.scale_to_m
    box = doc.modelspace().query('LINE LWPOLYLINE')
    assert len(box)
    for x in (1.0, 6.0, 17.0, 22.0):
        for y in (0.5, 6.5, 12.5):
            doc.modelspace().add_lwpolyline(
                [((x + a) * k, (y + b) * k) for a, b in ((0, 0), (.3, 0), (.3, .6), (0, .6))],
                close=True, dxfattribs={"layer": layer})
    doc.saveas(path)
    return reconstruct(path)


@pytest.mark.parametrize("layer", ["COLUMN", "WALL"])
def test_a_building_on_stilts_stands_on_its_columns(tmp_path, layer):
    d = _on_stilts(tmp_path, layer)
    b, = d.buildings
    stilts = b.levels[0]
    assert [len(l.columns) for l in b.levels[1:]] == [0, 0, 0]
    # On the wall layer, one close by the core is read as a stub of wall instead.
    # Either way it is built, and built once.
    from modules.recon.topology import wall_solids
    walls = wall_solids(stilts.walls)
    for x in (1.0, 6.0, 17.0, 22.0):
        for y in (0.5, 6.5, 12.5):
            at = Point(x + 0.15 - d.origin_offset[0], y + 0.3 - d.origin_offset[1])
            assert sum(Polygon(c).contains(at) for c in stilts.columns) + walls.contains(at) == 1
    assert "COLUMNS_NOT_BUILT" not in codes(d)
    assert {round(Polygon(c).area, 4) for c in b.levels[0].columns} == {0.18}
    again = drawing_from_dict(d.as_dict())
    assert again.buildings[0].levels[0].columns == b.levels[0].columns


def test_the_columns_of_a_real_stilt_floor_are_found_on_its_wall_layer():
    d = reconstruct(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "uploads",
                                 "20260617_102040_sba.dxf"))
    from modules.recon.read import read
    from modules.recon.topology import wall_solids
    stilts = d.buildings[0].levels[0]
    walls = wall_solids(stilts.walls)
    drawn = [Polygon(p.points) for p in read(d.source_path).prims
             if p.role == "wall" and p.closed and len(p.points) >= 4 and p.points[0][0] < 90.0
             and round(Polygon(p.points).area, 3) == 0.14]
    assert len(drawn) == 69, "230 x 610 mm, all over the stilt floor"
    # Standing free, or part of a wall: each is there one way or the other.
    free = [c for c in drawn if walls.distance(c) >= 0.02]
    assert len(free) == len(stilts.columns) == 48
