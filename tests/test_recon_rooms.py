"""Rooms from topology, and the labels that name them.

The claim under test: a room is a bounded face of the wall graph. Geometry
finds it; text only names it. A plan with no labels still has rooms, and a
label in the wrong place cannot move a wall.
"""

from __future__ import annotations

import pytest

from modules.recon import topology as T
from modules.recon.ir import Wall
from modules.recon.read import CadDrawing, Label


def wall(i, a, b, t=0.15):
    return Wall(id="w%d" % i, start=a, end=b, thickness=t)


def box_walls(w=10.0, h=8.0, t=0.2):
    return [wall(1, (0, 0), (w, 0), t), wall(2, (w, 0), (w, h), t),
            wall(3, (w, h), (0, h), t), wall(4, (0, h), (0, 0), t)]


def drawing_with(labels):
    d = CadDrawing(source_path="test.dxf")
    d.labels = [Label(id="t%d" % i, text=text, point=pt, height=0.22,
                      layer="A-ANNO-TEXT")
                for i, (text, pt) in enumerate(labels)]
    return d


class TestRoomsComeFromWalls:
    def test_a_closed_ring_is_one_room(self):
        res = T.extract(box_walls())
        assert len(res.rooms) == 1
        # Centreline face less the wall solids: 9.8 x 7.8 for 200 mm walls.
        assert res.rooms[0].area == pytest.approx(9.8 * 7.8, rel=0.02)

    def test_a_partition_makes_two_rooms(self):
        walls = box_walls() + [wall(5, (4, 0), (4, 8), 0.1)]
        res = T.extract(walls)
        assert len(res.rooms) == 2
        assert sum(r.area for r in res.rooms) == pytest.approx(9.8 * 7.8, rel=0.05)

    def test_an_open_ring_makes_no_room(self):
        """A wall missing from the ring means the space is not enclosed."""
        res = T.extract(box_walls()[:3])
        assert res.rooms == []

    def test_rooms_exist_without_any_labels(self):
        res = T.extract(box_walls() + [wall(5, (4, 0), (4, 8), 0.1)])
        assert len(res.rooms) == 2
        assert all(r.label is None for r in res.rooms)

    def test_an_l_shape_stays_l_shaped(self):
        walls = [
            wall(1, (0, 0), (12, 0)), wall(2, (12, 0), (12, 5)),
            wall(3, (12, 5), (7, 5)), wall(4, (7, 5), (7, 9)),
            wall(5, (7, 9), (0, 9)), wall(6, (0, 9), (0, 0)),
        ]
        res = T.extract(walls)
        assert len(res.rooms) == 1
        # 12x9 minus the 5x4 bite = 88 m^2 gross, less the wall solids.
        assert res.rooms[0].area == pytest.approx(88.0, rel=0.06)
        assert len(res.footprint) >= 6, "the footprint must not be a rectangle"


class TestLabels:
    def test_a_label_inside_a_room_names_it(self):
        walls = box_walls() + [wall(5, (4, 0), (4, 8), 0.1)]
        d = drawing_with([("KITCHEN", (2.0, 4.0)), ("LIVING", (7.0, 4.0))])
        res = T.extract(walls, d)
        names = {r.label for r in res.rooms}
        assert names == {"KITCHEN", "LIVING"}

    def test_room_type_is_derived_from_the_name(self):
        walls = box_walls()
        d = drawing_with([("MSTR. BATH", (5.0, 4.0))])
        res = T.extract(walls, d)
        assert res.rooms[0].room_type == "bathroom"

    def test_a_construction_note_does_not_name_a_room(self):
        walls = box_walls()
        d = drawing_with([('5/8" TYPE X GYP. BD.', (5.0, 4.0))])
        res = T.extract(walls, d)
        assert res.rooms[0].label is None

    def test_abbreviations_survive(self):
        assert T.room_type_of("W.I.C.")[0] == "closet"
        assert T.room_type_of("TOIL.")[0] == "bathroom"
        assert T.room_type_of("UTIL.")[0] == "utility"
        assert T.room_type_of("2 CAR GARAGE")[0] == "garage"

    def test_autocad_formatting_codes_are_stripped(self):
        assert T.clean_label("%%uKITCHEN") == "KITCHEN"
        assert T.clean_label("MASTER\\PBEDROOM") == "MASTER BEDROOM"

    def test_two_lines_of_one_name_are_joined(self):
        walls = box_walls()
        d = drawing_with([("MASTER", (5.0, 4.2)), ("BEDROOM", (5.0, 3.9))])
        res = T.extract(walls, d)
        assert res.rooms[0].label == "MASTER BEDROOM"
        assert res.rooms[0].room_type == "bedroom"

    def test_a_label_cannot_create_a_room(self):
        """Three walls and a label is still not a room."""
        d = drawing_with([("KITCHEN", (5.0, 4.0))])
        res = T.extract(box_walls()[:3], d)
        assert res.rooms == []


class TestOpenPlan:
    def test_two_named_areas_in_one_space_are_split_and_flagged(self):
        walls = box_walls(16.0, 8.0)
        d = drawing_with([("KITCHEN", (3.0, 4.0)), ("DINING ROOM", (13.0, 4.0))])
        res = T.extract(walls, d)
        assert len(res.rooms) == 2
        assert all(r.open_plan for r in res.rooms)
        assert {r.label for r in res.rooms} == {"KITCHEN", "DINING ROOM"}

    def test_one_name_and_one_stray_word_do_not_split_it(self):
        walls = box_walls(16.0, 8.0)
        d = drawing_with([("KITCHEN", (3.0, 4.0)), ("BOLLARD", (13.0, 4.0))])
        res = T.extract(walls, d)
        assert len(res.rooms) == 1
        assert res.rooms[0].label == "KITCHEN"
        assert not res.rooms[0].open_plan


class TestOneCorridorLetteredTwice:
    def labels_of(self, walls, *names):
        return sorted((r.label, r.open_plan) for r in T.extract(walls, drawing_with(names)).rooms)

    def test_four_corridors_and_a_lobby_are_two_rooms(self):
        walls = box_walls(40.0, 2.0)
        names = [("CORRIDOR", (x, 1.0)) for x in (3.0, 11.0, 19.0, 27.0)]
        res = T.extract(walls, drawing_with(names + [("LOBBY", (36.0, 1.0))]))
        assert sorted(r.label for r in res.rooms) == ["CORRIDOR", "LOBBY"]
        assert all(r.open_plan for r in res.rooms)
        assert sum(r.area for r in res.rooms) == pytest.approx(39.8 * 1.8, rel=1e-3)

    def test_one_corridor_alone_is_not_open_plan(self):
        names = [("CORRIDOR", (x, 1.0)) for x in (3.0, 11.0, 19.0, 27.0)]
        assert self.labels_of(box_walls(40.0, 2.0), *names) == [("CORRIDOR", False)]

    def test_numbered_corridors_stay_apart(self):
        assert self.labels_of(box_walls(40.0, 2.0), ("CORRIDOR 1", (5.0, 1.0)),
                              ("CORRIDOR 2", (35.0, 1.0))) == \
            [("CORRIDOR 1", True), ("CORRIDOR 2", True)]

    def test_two_bedrooms_with_no_wall_between_them_stay_two(self):
        assert self.labels_of(box_walls(16.0, 8.0), ("BEDROOM", (3.0, 4.0)),
                              ("BEDROOM", (13.0, 4.0))) == [("BEDROOM", True)] * 2

    def test_an_l_shaped_corridor_is_one_room(self):
        ring = [(0, 0), (20, 0), (20, 2), (2, 2), (2, 20), (0, 20)]
        walls = [wall(i, a, b, 0.2) for i, (a, b) in enumerate(zip(ring, ring[1:] + ring[:1]))]
        res = T.extract(walls, drawing_with([
            ("PASSAGE", (18.0, 1.0)), ("PASSAGE", (1.0, 1.0)), ("PASSAGE", (1.0, 18.0))]))
        assert [r.label for r in res.rooms] == ["PASSAGE"]
        assert res.rooms[0].area == pytest.approx(19.8 * 1.8 + 18.0 * 1.8, rel=0.01)

    def test_a_corridor_round_a_core_is_one_room_with_a_hole(self):
        def loop(n, x0, y0, x1, y1):
            pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            return [wall(n + i, a, b, 0.2) for i, (a, b) in enumerate(zip(pts, pts[1:] + pts[:1]))]
        walls = loop(1, 0, 0, 16, 12) + loop(5, 2, 2, 14, 10)
        res = T.extract(walls, drawing_with([
            ("CORRIDOR", (8.0, 1.0)), ("CORRIDOR", (15.0, 6.0)), ("CORRIDOR", (8.0, 11.0)),
            ("CORRIDOR", (1.0, 6.0)), ("STORE", (8.0, 6.0))]))
        assert sorted(r.label for r in res.rooms) == ["CORRIDOR", "STORE"]
        ringed = next(r for r in res.rooms if r.label == "CORRIDOR")
        assert len(ringed.holes) == 1 and not ringed.open_plan


class TestValidatedShapes:
    def test_room_polygons_are_closed_and_simple(self):
        from shapely.geometry import Polygon
        walls = box_walls() + [wall(5, (4, 0), (4, 8), 0.1)]
        res = T.extract(walls)
        for room in res.rooms:
            poly = Polygon(room.polygon)
            assert poly.is_valid
            assert poly.area > 0

    def test_rooms_do_not_overlap(self):
        from shapely.geometry import Polygon
        walls = box_walls() + [wall(5, (4, 0), (4, 8), 0.1)]
        res = T.extract(walls)
        a, b = (Polygon(r.polygon) for r in res.rooms)
        assert a.intersection(b).area == pytest.approx(0.0, abs=1e-6)

    def test_boundary_walls_are_recorded(self):
        res = T.extract(box_walls())
        assert len(res.rooms[0].boundary_wall_ids) == 4


class TestRoomsTheWallsBoundButDoNotClose:
    """One break in a wall line used to cost the room, and its floor with it.

    The face graph is exact: a doorway drawn with no symbol at the end of a
    wall, or a wide opening onto a stair, and the face does not exist. Against
    the corpus truth the rooms lost this way were the living rooms. They are
    recovered from what the wall mass surrounds — and only when walls run
    along at least ``MIN_ENCLOSURE`` of the boundary, a threshold measured on
    that truth (see the module docstring).
    """

    def broken_box(self, gap=2.0):
        """A 10 x 8 room whose bottom wall has a ``gap`` metre break in it."""
        a = (10.0 - gap) / 2.0
        return [wall(1, (0, 0), (a, 0), 0.2), wall(6, (a + gap, 0), (10, 0), 0.2),
                wall(2, (10, 0), (10, 8), 0.2), wall(3, (10, 8), (0, 8), 0.2),
                wall(4, (0, 8), (0, 0), 0.2)]

    def test_a_room_with_a_two_metre_break_is_still_a_room(self):
        res = T.extract(self.broken_box(2.0))
        assert len(res.rooms) == 1
        room = res.rooms[0]
        assert room.area == pytest.approx(9.8 * 7.8, rel=0.03)
        assert 0.87 <= room.enclosure < 1.0
        # What is open is said, to within the wall thickness at each jamb.
        assert room.open_length == pytest.approx(2.0, abs=0.5)
        assert res.stats["recovered"] == 1

    def test_the_floor_follows_the_recovered_room(self):
        """No room meant no floor: the slab is the union of the rooms."""
        from shapely.geometry import Point, Polygon

        res = T.extract(self.broken_box(2.0))
        footprint = Polygon(res.footprint)
        assert footprint.area == pytest.approx(10.2 * 8.2, rel=0.03)
        assert footprint.contains(Point(5, 4)), "the middle of the room has a floor"

    def test_a_break_wider_than_the_limit_is_not_closed(self):
        res = T.extract(self.broken_box(T.OPEN_SPAN + 1.0))
        assert res.rooms == []
        assert res.stats["recovered"] == 0

    def test_a_space_open_along_a_whole_side_is_not_a_room(self):
        """Three walls of a small alcove: bounded on 3/4 of its outline."""
        walls = [wall(1, (0, 0), (2.5, 0), 0.2), wall(2, (2.5, 0), (2.5, 2.5), 0.2),
                 wall(3, (0, 2.5), (0, 0), 0.2)]
        res = T.extract(walls)
        assert res.rooms == []

    def test_a_closed_room_is_untouched_and_fully_enclosed(self):
        res = T.extract(box_walls())
        assert len(res.rooms) == 1
        assert res.rooms[0].enclosure == 1.0 and res.rooms[0].open_length == 0.0
        assert res.stats["recovered"] == 0

    def test_a_recovered_room_takes_its_name_from_the_drawing(self):
        res = T.extract(self.broken_box(1.5), drawing_with([("LIVING ROOM", (5, 4))]))
        assert [r.label for r in res.rooms] == ["LIVING ROOM"]
        assert res.rooms[0].room_type == "living"

    def test_the_gap_between_two_buildings_is_not_a_room(self):
        """Two houses 0.9 m apart: the alley is walled on both sides, and is
        still the outside. Each wall group already encloses rooms of its own,
        which is what tells an alley from a room with a break in its wall."""
        def house(x0, prefix):
            return [Wall(id="%s1" % prefix, start=(x0, 0), end=(x0 + 6, 0), thickness=0.2),
                    Wall(id="%s2" % prefix, start=(x0 + 6, 0), end=(x0 + 6, 9), thickness=0.2),
                    Wall(id="%s3" % prefix, start=(x0 + 6, 9), end=(x0, 9), thickness=0.2),
                    Wall(id="%s4" % prefix, start=(x0, 9), end=(x0, 0), thickness=0.2)]

        walls = house(0.0, "a") + house(7.1, "b")
        groups = {w.id: w.id[0] for w in walls}
        res = T.extract(walls, groups=groups)
        assert len(res.rooms) == 2, [(r.id, r.area) for r in res.rooms]
        assert res.stats["recovered"] == 0

    def test_validation_reports_a_room_closed_across_a_break(self):
        from modules.recon import validate as V
        from modules.recon.ir import Level

        res = T.extract(self.broken_box(2.0))
        level = Level(id="l0", name="Ground", walls=self.broken_box(2.0), rooms=res.rooms,
                      footprint=res.footprint, footprint_parts=res.footprint_parts)
        report = V.Report()
        V._check_rooms(level, report)
        assert report.checks["rooms_closed_across_a_break"] == 1
        assert any("break" in w and "m open" in w for w in report.warnings), report.warnings

    def test_the_new_fields_survive_a_round_trip(self):
        from modules.recon.ir import Room

        room = T.extract(self.broken_box(2.0)).rooms[0]
        data = room.as_dict()
        assert data["enclosure"] == room.enclosure and data["open_length"] == room.open_length
        # A model written before the fields existed reads as fully enclosed.
        assert Room(id="r", polygon=[(0, 0), (1, 0), (1, 1)], area=0.5,
                    centroid=(0.5, 0.5)).enclosure == 1.0
