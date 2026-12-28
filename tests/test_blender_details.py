"""What is put round the walls, tested without Blender, by numbers.

The buildings are made by ``shell_cases``, which works out rooms and outlines
with shapely, so nothing here is checked against the code it tests.
"""

from __future__ import annotations

import copy
import math

import pytest

import shell_cases as cases
from modules import blender_build as bb
from modules.blender import details, openings as fills, outline

KINDS = {"a": ("living", "LIVING"), "b": ("bathroom", "BATH"), "y": ("balcony", "BALCONY"),
         "c": "courtyard", "s": ("shaft", "LIFT 1"), "h": ("circulation", "CORRIDOR")}


def shell(rows, **kw):
    return bb.Shell(cases.storey(rows, KINDS, **kw), 3.0)


def faces(mesh, slot):
    return [[mesh.verts[i] for i in f] for f, s in zip(mesh.faces, mesh.slots) if s == slot]


def size(face):
    """The area of a flat face."""
    x = y = z = 0.0
    for p, q in zip(face, face[1:] + face[:1]):
        x += p[1] * q[2] - p[2] * q[1]
        y += p[2] * q[0] - p[0] * q[2]
        z += p[0] * q[1] - p[1] * q[0]
    return math.sqrt(x * x + y * y + z * z) / 2.0


def volume(mesh):
    total = 0.0
    for f in mesh.faces:
        a = mesh.verts[f[0]]
        for i, j in zip(f[1:], f[2:]):
            b, c = mesh.verts[i], mesh.verts[j]
            total += (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
                      + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    return total


class TestOutline:
    def test_repeated_and_needless_points_go(self):
        ring = [(0, 0), (0, 0), (2, 0), (4, 0), (4, 3), (4, 3), (0, 3)]
        assert outline.clean(ring) == [(0, 0), (4, 0), (4, 3), (0, 3)]

    def test_a_ring_is_moved_out_by_the_same_distance_everywhere(self):
        ring = outline.clean([(0, 0), (6, 0), (6, 2), (2, 2), (2, 5), (0, 5)])
        moved = outline.grown(ring, 0.1)
        for k in range(len(ring)):
            a, b, p = ring[k - 1], ring[k], moved[k]
            n = math.dist(a, b)
            off = ((p[0] - a[0]) * (b[1] - a[1]) - (p[1] - a[1]) * (b[0] - a[0])) / n
            assert off == pytest.approx(0.1)

    def test_a_point_within_is_within(self):
        ring = [(0, 0), (6, 0), (6, 1), (1, 1), (1, 6), (0, 6)]
        assert outline.inside(outline.within(ring), ring)


class TestWallFaces:
    def test_the_walls_are_the_same_solid_whatever_their_faces_are_made_of(self):
        plan = shell(["aab", "aah"], doors=["ab"], windows=["a."])
        plain, footed = plan.mesh(), plan.mesh(ground=True)
        assert volume(plain) == pytest.approx(volume(footed), abs=1e-9)
        for axis in range(3):
            assert min(v[axis] for v in plain.verts) == min(v[axis] for v in footed.verts)
            assert max(v[axis] for v in plain.verts) == max(v[axis] for v in footed.verts)

    def test_the_outside_is_the_outside(self):
        """An 8 x 4 m box of two rooms: its outside is the outer rectangle's."""
        mesh = shell(["ah"]).mesh()
        round_it = 2 * ((8.2) + (4.2)) * 3.0
        upright = [f for f in faces(mesh, bb.WALL_OUTSIDE)
                   if max(p[2] for p in f) - min(p[2] for p in f) > 1.0]
        assert sum(map(size, upright)) == pytest.approx(round_it, abs=0.02)

    def test_a_bathroom_is_tiled_to_door_height_and_nowhere_else(self):
        mesh = shell(["ab"]).mesh()
        tiles = faces(mesh, bb.WALL_TILES)
        assert sum(map(size, tiles)) == pytest.approx(4 * 3.8 * details.DADO, abs=0.02)
        assert max(p[2] for f in tiles for p in f) == pytest.approx(details.DADO)
        assert min(p[0] for f in tiles for p in f) >= 4.1 - 1e-6

    def test_a_courtyard_and_a_balcony_are_outdoors(self):
        plan = shell(["aaa", "aca", "aaa"])
        looks = {l for w in plan.walls for side in plan.sides(w).values()
                 for _a, _b, l in side.runs}
        assert looks == {"b1.l0.a", details.OUTSIDE, details.COVERED} - \
            ({details.COVERED} if details.COVERED not in looks else set())
        mesh = plan.mesh()
        court = [f for f in faces(mesh, bb.WALL_OUTSIDE)
                 if all(4.0 < p[0] < 8.0 and 4.0 < p[1] < 8.0 for p in f)]
        assert sum(map(size, court)) == pytest.approx(4 * 3.8 * 3.0, abs=0.02)


class TestTrim:
    def test_skirting_goes_round_a_room_and_stops_at_the_door(self):
        plan = shell(["ah"], doors=["ah"])
        mesh = bb.trim_mesh(plan)
        fronts = [f for f in faces(mesh, details.SKIRTING)
                  if abs(size(f) / details.SKIRTING_HEIGHT) > 0.1 and
                  max(p[2] for p in f) - min(p[2] for p in f) > 0.05]
        # Both rooms' walls, less the doorway and its casings on either side; ends
        # run a board's depth into the corners.
        want = 2 * (4 * 3.8 - (0.9 + 2 * details.CASING_WIDTH))
        assert sum(map(size, fronts)) / details.SKIRTING_HEIGHT == pytest.approx(want, abs=0.35)
        # Nothing in the doorway.
        door = plan.openings[0]["position"]
        for f in mesh.faces:
            for i in f:
                x, y, z = mesh.verts[i]
                assert not (abs(y - door[1]) < 0.449 and z < 2.09 and 3.8 < x < 4.2)

    def test_nothing_is_fixed_farther_out_than_a_window_board(self):
        plan = shell(["aab", "aah"], doors=["ah", "bh"], windows=["a.", "b."])
        for x, y, _z in bb.trim_mesh(plan).verts:
            nearest = min(outline.distance((x, y), ring) if not outline.inside((x, y), ring)
                          else 0.0 for ring in plan.solids.values())
            assert nearest <= max(details.BOARD_OUT, details.SILL_OUT) + 1e-6

    def test_a_leaf_opens_clear_of_the_casing_beside_it(self):
        """The hinge is on the face, the casing beside the hole on the same face."""
        plan = shell(["ah"], doors=["ah"])
        (_o, fill), = plan.plans()
        hole = plan.hole(plan.openings[0])
        leaf, = fill.leaves
        jamb = hole.u0 if leaf.toward > 0 else hole.u1
        assert abs(leaf.u - jamb) == pytest.approx(0.038)
        # At 90 degrees the leaf and its handle are inside the hole's own width.
        assert abs(leaf.u - jamb) >= fills.HANDLE

    def test_an_opening_above_its_wall_is_cut_down_to_it_or_left_out(self):
        level = cases.storey(["ah"], KINDS, windows=["a."], doors=["ah"])
        for w in level["walls"]:
            w["height"] = 2.4
        door, window = level["openings"]
        window["height"], door["height"] = 2.0, 3.0
        plan = bb.Shell(level, 2.4)
        assert plan.hole(window).z1 == plan.hole(door).z1 == 2.4
        assert max(v[2] for v in bb.trim_mesh(plan).verts) <= 2.4 + 1e-9
        for _o, fill in plan.plans():
            assert all(leaf.z + leaf.height < 2.4 for leaf in fill.leaves)
        window["sill_height"] = 2.6
        plan = bb.Shell(level, 2.4)
        assert volume(plan.mesh()) == pytest.approx(
            volume(bb.Shell(dict(level, openings=[door]), 2.4).mesh()))
        assert all(not fill.leaves for o, fill in plan.plans() if o is window)


class TestGuards:
    def test_a_balcony_is_railed_on_its_three_open_sides(self):
        plan = shell(["ay"], doors=["ay"])
        mesh = fills.Mesh()
        metres = details.balcony_guards(mesh, plan.setting)
        assert metres == pytest.approx(3.9 + 4.0 + 3.9, abs=0.25)
        assert max(v[2] for v in mesh.verts) == pytest.approx(
            details.GUARD_HEIGHT + details.FLOOR_FINISH)

    def test_a_room_with_walls_all_round_needs_none(self):
        mesh = fills.Mesh()
        assert details.balcony_guards(mesh, shell(["ab"]).setting) == 0.0

    def test_a_stair_beside_a_wall_is_railed_on_the_other_side_only(self):
        steps = [{"polygon": [[1 + .28 * k, .1], [1.28 + .28 * k, .1], [1.28 + .28 * k, 1.1],
                              [1 + .28 * k, 1.1]], "top": (k + 1) * .15} for k in range(9)]
        record = {"id": "s", "riser": 0.15, "steps": steps}
        plan = shell(["aa"])
        mesh = fills.Mesh()
        assert details.stair_guards(mesh, record, plan.setting) == pytest.approx(9 * 0.28)
        assert all(1.0 < v[1] < 1.1 for v in mesh.verts)

    def test_every_tread_is_where_the_model_has_it(self):
        steps = [{"polygon": [[.28 * k, 0], [.28 * k, 1], [.28 * (k + 1), 1], [.28 * (k + 1), 0]],
                  "top": (k + 1) * .15} for k in range(4)]
        mesh = fills.Mesh()
        details.stair(mesh, {"riser": 0.15, "steps": steps})
        for step in steps:
            for x, y in step["polygon"]:
                assert (x, y, step["top"]) in mesh.verts
        assert min(v[2] for v in mesh.verts) == 0.0
        assert volume(mesh) > 0


class TestSpaces:
    ROWS = ["w.aaa", "w.aca", "w.aaa"]

    def test_a_courtyard_is_found_in_the_part_it_is_in(self):
        level = cases.storey(self.ROWS, KINDS)
        hole, = details.openings_through(level)
        assert [details.encloses(p, hole) for p in level["footprint_parts"]].count(True) == 1

    def test_a_courtyard_only_among_the_spaces_is_one_all_the_same(self):
        level = cases.storey(self.ROWS, KINDS)
        level["footprint_holes"] = []
        assert len(details.openings_through(level)) == 1

    def test_a_hole_that_is_a_room_is_a_room(self):
        level = cases.storey(["abh"], KINDS)
        level["footprint_holes"] = [level["rooms"][1]["polygon"]]
        assert details.openings_through(level) == []

    def test_a_window_on_a_courtyard_opens_into_it(self):
        level = cases.storey(self.ROWS, KINDS, windows=["ac"])
        plan = bb.Shell(level, 3.0)
        o = level["openings"][0]
        wall, hole = plan.by_id[o["wall_id"]], plan.hole(o)
        plan.plans()
        side = fills.window_side(o, wall, hole, plan.around)
        (p,) = plan.place(wall, [((hole.u0 + hole.u1) / 2, side * 0.5)])
        court, = [s for s in level["spaces"]]
        assert outline.inside(p, court["polygon"])
        assert any(size(f) for f in faces(bb.trim_mesh(plan), details.STONE)), "a sill"

    def test_a_lift_has_two_panels_that_part_into_the_wall(self):
        plan = shell(["ahs"], doors=["hs"])
        (_o, fill), = plan.plans()
        assert [l.style for l in fill.leaves] == ["lift", "lift"]
        assert {l.motion for l in fill.leaves} == {fills.SLIDE}
        assert all(l.source == fills.ASSUMED and l.thickness < 0.2 for l in fill.leaves)

    @pytest.mark.parametrize("label,is_lift", [("LIFT 1", True), ("Elevator", True),
                                               ("LIFT LOBBY", False), ("AUFZUG", True),
                                               ("LIFESTYLE", False)])
    def test_what_is_called_a_lift(self, label, is_lift):
        room = {"label": label, "polygon": [[0, 0], [2, 0], [2, 2]]}
        assert bool(details.lifts({"rooms": [room]})) is is_lift

    def test_a_shaft_goes_through_every_floor_but_its_lowest(self):
        low, high = (cases.storey(["ahs"], KINDS, level_id="b1.l%d" % i, index=i)
                     for i in range(2))
        assert bb.shafts_through(low, None) == []
        assert len(bb.shafts_through(high, low)) == 1
        low["spaces"] = []
        assert bb.shafts_through(high, low) == []


class TestRepeats:
    def test_a_copy_is_the_same_storey_until_it_is_changed(self):
        model = cases.repeated(cases.drawing(cases.storey(["ah"], KINDS, doors=["ah"])), 2)
        source, copied = model["buildings"][0]["levels"]
        assert copied["repeats"] == source["id"] and bb.same_storey(copied, source)
        taller = copy.deepcopy(copied)
        taller["height"] = 3.6
        assert bb.same_storey(taller, source), "height is part of the key, not the plan"
        copied["walls"][0]["end"][0] += 0.01
        assert not bb.same_storey(copied, source)
