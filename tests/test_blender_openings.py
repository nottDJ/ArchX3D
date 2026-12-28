"""Doors and windows that open, and walls that meet, without Blender.

``modules/blender/openings.py`` decides what stands in every hole and
``modules/blender/joints.py`` where every wall stops. Both are arithmetic, so the
things that make a door usable are measured here: it fits its hole, it turns about
the right corner, and nothing is in its way. The same doors are measured again in
an exported GLB by ``test_doors_blender.py``.
"""

from __future__ import annotations

import json
import math
import os

import pytest
from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union

import door_cases as cases
from modules.blender import joints, openings
from modules.blender_build import (Shell, iter_levels, leaf_names, leaf_pose,
                                   plan_openings, wall_pieces)

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
CORPUS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "corpus")


def planned(level, height=3.0):
    shell = Shell(level, height)
    return shell, {o["id"]: (shell.by_id[o["wall_id"]], shell.hole(o), fill)
                   for o, fill in plan_openings(shell)}


@pytest.fixture(scope="module")
def storey():
    return planned(cases.level())


def one(opening, thickness=0.2, rooms=(), walls=(), height=3.0, length=10.0):
    """The fill of a single opening in a wall along +X from the origin."""
    w = {"id": "w", "start": [0.0, 0.0], "end": [length, 0.0], "thickness": thickness}
    o = dict({"id": "o", "wall_id": "w", "kind": "door", "classification": "door",
              "offset": 5.0, "width": 0.9, "height": 2.03, "sill_height": 0.0}, **opening)
    shell, fills = planned({"walls": [w] + list(walls), "openings": [o],
                            "rooms": list(rooms)}, height)
    return fills["o"][2]


def footprint(leaf, thickness_axis, amount):
    """A leaf's plan outline in its wall's frame, moved by ``amount``."""
    t = leaf.thickness
    y0, y1 = (-t, 0.0) if leaf.side > 0 else (0.0, t)
    a = math.radians(leaf.side * amount) if leaf.motion == "swing" else 0.0
    dx = amount if leaf.motion == "slide" else 0.0
    out = []
    for x, y in ((0, y0), (leaf.width, y0), (leaf.width, y1), (0, y1)):
        x += dx
        rx, ry = x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)
        out.append((leaf.u + leaf.toward * rx, leaf.v + leaf.toward * ry))
    return Polygon(out)


# ---------------------------------------------------------------------------
# Fit
# ---------------------------------------------------------------------------

class TestLeavesFit:
    def test_every_leaf_is_inside_its_hole(self, storey):
        _shell, fills = storey
        for oid, (_w, hole, fill) in fills.items():
            for leaf in fill.leaves:
                ends = sorted((leaf.u, leaf.u + leaf.toward * leaf.width))
                assert hole.u0 < ends[0] and ends[1] < hole.u1, oid
                assert hole.z0 < leaf.z and leaf.z + leaf.height < hole.z1 + 0.0151, oid

    def test_the_stated_clearances(self):
        """35 mm lining, 3 mm gap, leaf, 3 mm gap, lining; 3 mm over, 10 under."""
        leaf, = one({"leaves": [cases.leaf("start", "left", 0.9)],
                     "operation": "swing"}).leaves
        assert leaf.u == pytest.approx(4.55 + 0.038)
        assert leaf.width == pytest.approx(0.9 - 2 * 0.038)
        assert leaf.z == pytest.approx(0.010)
        assert leaf.height == pytest.approx(2.03 - 0.035 - 0.003 - 0.010)
        assert leaf.thickness == pytest.approx(0.040)

    def test_thickness_is_a_doors_not_a_share_of_the_wall(self):
        for t in (0.1, 0.2, 0.46):
            leaf, = one({}, thickness=t).leaves
            assert leaf.thickness == pytest.approx(0.040)

    def test_a_very_thin_wall_gets_a_leaf_that_stays_inside_it(self):
        leaf, = one({}, thickness=0.04).leaves
        assert leaf.thickness < 0.04

    def test_static_parts_are_inside_the_hole_and_the_wall(self, storey):
        _shell, fills = storey
        for oid, (w, hole, fill) in fills.items():
            half = w["thickness"] / 2 + 1e-9
            for b in fill.frame + fill.glass:
                assert hole.u0 - 1e-9 <= b.u0 < b.u1 <= hole.u1 + 1e-9, oid
                assert hole.z0 - 1e-9 <= b.z0 < b.z1 <= hole.z1 + 1e-9, oid
                assert -half <= b.v0 < b.v1 <= half, oid

    def test_nothing_gets_in_the_way_of_a_moving_leaf(self, storey):
        """From shut to open, no leaf cuts its frame, its glass or its wall."""
        shell, fills = storey
        for oid, (w, hole, fill) in fills.items():
            half = w["thickness"] / 2
            for leaf in fill.leaves:
                if leaf.motion == "overhead":
                    continue
                z = leaf.z + leaf.height / 2
                still = [box(b.u0, b.v0, b.u1, b.v1) for b in fill.frame + fill.glass
                         if b.z0 < z < b.z1]
                still += [box(hole.u0 - 5, -half, hole.u0, half),
                          box(hole.u1, -half, hole.u1 + 5, half)]
                still = unary_union(still)
                for step in range(41):
                    moved = footprint(leaf, half, leaf.amount * step / 40.0)
                    assert moved.intersection(still).area < 1e-9, (oid, step)

    def test_a_narrow_leafs_far_corner_clears_the_jamb(self):
        for width in (0.35, 0.5, 0.7, 1.2):
            leaf, = one({"width": width, "operation": "swing",
                         "leaves": [cases.leaf("start", "left", width)]}).leaves
            jamb = 5.0 + width / 2 - min(0.035, 0.08 * width)
            assert leaf.u + math.hypot(leaf.width, leaf.thickness) < jamb


# ---------------------------------------------------------------------------
# Motion
# ---------------------------------------------------------------------------

class TestSwing:
    @pytest.mark.parametrize("hinge,side", cases.COMBINATIONS)
    def test_the_hinge_is_at_the_drawn_end_on_the_drawn_face(self, hinge, side):
        leaf, = one({"operation": "swing", "leaves": [cases.leaf(hinge, side, 0.9)]}).leaves
        assert (leaf.u < 5.0) == (hinge == "start")
        assert leaf.v == pytest.approx(0.1 if side == "left" else -0.1)
        assert leaf.source == "drawn"

    @pytest.mark.parametrize("hinge,side", cases.COMBINATIONS)
    @pytest.mark.parametrize("angle_deg", (0, 90, 180, 270, 37))
    def test_opening_by_the_signed_angle_goes_to_the_drawn_side(self, hinge, side, angle_deg):
        """The viewer's sum: hinge + width along local X turned about up."""
        w = cases.wall("w", (3.0, -2.0), angle_deg, 10.0, 0.3)
        o = cases.opening("o", w, 5.0, 0.9, operation="swing",
                          leaves=[cases.leaf(hinge, side, 0.9)])
        _shell, fills = planned({"walls": [w], "openings": [o], "rooms": []})
        leaf, = fills["o"][2].leaves
        (x, y, _z), turn = leaf_pose(w, leaf)
        a = turn + math.radians(leaf.side * leaf.amount)
        free = (x + leaf.width * math.cos(a), y + leaf.width * math.sin(a))
        ux, uy = math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))
        out = (free[0] - 3.0) * -uy + (free[1] + 2.0) * ux
        assert out == pytest.approx((1 if side == "left" else -1) * (0.15 + leaf.width))

    def test_a_pair_is_hinged_at_both_ends_and_meets_in_the_middle(self, storey):
        a, b = storey[1]["pair"][2].leaves
        assert (a.toward, b.toward) == (1, -1)
        assert a.v == b.v
        gap = (b.u - b.width) - (a.u + a.width)
        assert 0.0 < gap < 0.008

    def test_a_drawn_angle_is_kept(self):
        leaf, = one({"operation": "swing",
                     "leaves": [cases.leaf("start", "left", 0.9, angle=45)]}).leaves
        assert leaf.amount == 45.0

    def test_a_leaf_drawn_narrower_than_the_opening_leaves_a_fixed_light(self, storey):
        _w, hole, fill = storey[1]["sidelight"]
        leaf, = fill.leaves
        assert 0.85 < leaf.width < 0.9
        assert len(fill.glass) == 1 and fill.glass[0].u0 > leaf.u + leaf.width


class TestOtherMotions:
    def test_a_sliding_panel_runs_along_the_face_it_was_drawn_on(self, storey):
        _w, hole, fill = storey[1]["slide"]
        leaf, = fill.leaves
        assert leaf.motion == "slide" and leaf.amount < 0 and leaf.toward == 1
        assert leaf.v - leaf.thickness > 0.125, "clear of the wall, on its left"
        assert leaf.u + leaf.width + leaf.amount <= hole.u0 + 0.0351, "and clear of the way"

    def test_with_no_wall_to_run_along_half_of_it_is_fixed(self):
        block = {"id": "x", "start": [4.0, -3.0], "end": [4.0, 3.0], "thickness": 0.2}
        fill = one({"operation": "slide", "leaves": [cases.leaf("start", "left", 0.9)]},
                   walls=[block])
        leaf, = fill.leaves
        assert fill.glass and leaf.width < 0.5
        assert leaf.u + leaf.amount > 4.55, "it never leaves its own opening"

    def test_a_garage_door_tips_up_inside_the_storey(self, storey):
        """Through the whole motion: never above the head, outside, or in its frame."""
        for oid in ("garage", "rightgarage"):
            w, hole, fill = storey[1][oid]
            leaf, = fill.leaves
            assert leaf.motion == "overhead" and leaf.source == "drawn"
            assert leaf.amount == pytest.approx(leaf.height)
            half, inwards = w["thickness"] / 2, 1 if oid == "garage" else -1
            still = [box(-half, hole.z1, half, 3.0), box(-half, -1.0, half, 0.0)]
            still += [box(b.v0, b.z0, b.v1, b.z1) for b in fill.frame
                      if b.u1 - b.u0 > leaf.width / 2]
            still = unary_union(still)
            body = [(0, 0), (-leaf.side * leaf.thickness, 0),
                    (-leaf.side * leaf.thickness, leaf.height), (0, leaf.height)]
            for step in range(41):
                turn, rise = openings.lift_at(leaf, step / 40.0)
                a = math.radians(turn)
                moved = Polygon([(leaf.v + y * math.cos(a) - z * math.sin(a),
                                  leaf.z + rise + y * math.sin(a) + z * math.cos(a))
                                 for y, z in body])
                assert moved.intersection(still).area < 1e-9, (oid, step)
                assert moved.bounds[3] < hole.z1
                top = leaf.v - leaf.height * math.sin(a)
                assert (top - leaf.v) * inwards >= 0.0
            assert (moved.bounds[2 if inwards > 0 else 0]) * inwards > 2.0
            assert moved.bounds[1] > hole.z1 - 0.09, "flat, just under the head"

    def test_the_inside_is_where_the_room_is(self):
        """The rooms settle it, whichever side the leaf was drawn on."""
        o = {"kind": "garage", "classification": "garage_door", "width": 2.5,
             "operation": "overhead", "leaves": [cases.leaf("start", "right", 2.5, 0.0)]}
        leaf, = one(o, rooms=[ROOM]).leaves
        assert openings.tilt_of(leaf) == -90.0 and leaf.v > 0.0
        leaf, = one(o, rooms=[HALL]).leaves
        assert openings.tilt_of(leaf) == 90.0 and leaf.v < 0.0

    @pytest.mark.parametrize("operation,motion", [("slide", "slide"), ("swing", "swing"),
                                                  ("overhead", "overhead")])
    def test_an_operation_without_leaves_is_kept(self, operation, motion):
        """Known from a block's name: how it moves is stated, which way is not."""
        fill = one({"operation": operation, "leaves": []})
        assert {l.motion for l in fill.leaves} == {motion}
        assert {l.source for l in fill.leaves} == {"assumed"}
        sash = one({"operation": operation, "leaves": [], "kind": "window", "width": 1.2,
                    "classification": "window", "sill_height": 0.9, "height": 1.1})
        if operation != "overhead":
            assert {l.motion for l in sash.leaves} == {motion}

    def test_a_sliding_leafs_zero_angle_does_not_make_it_a_guess(self):
        leaf, = one({"operation": "slide",
                     "leaves": [cases.leaf("end", "left", 0.9, 0.0)]}).leaves
        assert leaf.source == "drawn" and leaf.amount < 0

    def test_a_bifold_is_an_assumed_swing(self):
        for leaves in ([], [cases.leaf("start", "left", 0.9)]):
            leaf, = one({"swing": "bifold", "operation": None, "leaves": leaves}).leaves
            assert (leaf.motion, leaf.source) == ("swing", "assumed")

    def test_a_garage_door_with_no_leaves_still_lifts(self):
        fill = one({"kind": "garage", "classification": "garage_door", "width": 2.5})
        assert {l.motion for l in fill.leaves} == {"overhead"}
        assert {l.source for l in fill.leaves} == {"assumed"}

    def test_fixed_means_no_leaf(self, storey):
        _w, _hole, fill = storey[1]["fixeddoor"]
        assert not fill.leaves and fill.glass and fill.frame


class TestWindows:
    def test_a_window_opens_outwards(self):
        inside = {"id": "r", "polygon": [[0, 0.1], [10, 0.1], [10, 5], [0, 5]], "area": 49.0}
        fill = one({"kind": "window", "classification": "window", "width": 0.7,
                    "height": 1.1, "sill_height": 0.9}, rooms=[inside])
        sash, = fill.leaves
        assert sash.part == "window_sash" and sash.source == "assumed"
        assert sash.v == pytest.approx(-0.1) and sash.side * sash.toward == -1

    def test_a_wide_window_opens_at_its_ends_and_is_fixed_between(self, storey):
        _w, hole, fill = storey[1]["bay"]
        assert len(fill.leaves) == 2 and len(fill.glass) == 2
        assert all(l.width < 0.9 for l in fill.leaves)

    def test_a_drawn_window_is_marked_drawn(self, storey):
        assert [l.source for l in storey[1]["drawnwindow"][2].leaves] == ["drawn"] * 2

    def test_a_slot_too_small_to_open_is_fixed(self):
        fill = one({"kind": "window", "classification": "window", "width": 0.25,
                    "height": 0.25, "sill_height": 1.8})
        assert not fill.leaves and fill.glass


# ---------------------------------------------------------------------------
# When the drawing does not say
# ---------------------------------------------------------------------------

ROOM = {"id": "room", "room_type": "bedroom", "area": 20.0,
        "polygon": [[0, 0.1], [10, 0.1], [10, 4], [0, 4]]}
HALL = {"id": "hall", "room_type": "circulation", "area": 5.0,
        "polygon": [[0, -0.1], [10, -0.1], [10, -2], [0, -2]]}


class TestAssumed:
    @pytest.mark.parametrize("extra", [{}, {"operation": None, "leaves": []},
                                       {"leaves": None}, {"operation": "nonsense"}])
    def test_an_older_model_gets_one_assumed_leaf(self, extra):
        leaf, = one(extra).leaves
        assert (leaf.motion, leaf.source, leaf.amount) == ("swing", "assumed", 90.0)

    def test_it_opens_into_the_room_and_not_the_passage(self):
        leaf, = one({}, rooms=[ROOM, HALL]).leaves
        assert leaf.v > 0
        leaf, = one({}, rooms=[dict(ROOM, room_type="circulation"),
                               dict(HALL, room_type="bathroom")]).leaves
        assert leaf.v < 0

    def test_with_no_names_the_room_with_more_doors_is_the_passage(self):
        """A small lobby three doors open off is not what they open into."""
        big = dict(ROOM, room_type="unknown")
        lobby = dict(HALL, room_type="unknown")
        w = {"id": "w", "start": [0.0, 0.0], "end": [10.0, 0.0], "thickness": 0.2}
        back = {"id": "k", "start": [0.0, -2.1], "end": [10.0, -2.1], "thickness": 0.2}
        doors = [cases.opening("o", w, 5.0, 0.9)] + [
            cases.opening("p%d" % k, back, 2.0 + 3 * k, 0.9) for k in range(2)]
        _shell, fills = planned({"walls": [w, back], "openings": doors,
                                 "rooms": [big, lobby]})
        assert fills["o"][2].leaves[0].v > 0

    def test_a_front_door_opens_inwards(self):
        leaf, = one({}, rooms=[ROOM]).leaves
        assert leaf.v > 0

    def test_it_does_not_open_into_a_wall(self):
        """A return wall 300 mm from the jamb: hinge on that side, not into it."""
        blocks = [{"id": "x", "start": [4.4, 0.2], "end": [4.4, 3.0], "thickness": 0.1},
                  {"id": "y", "start": [4.4, 0.55], "end": [5.2, 0.55], "thickness": 0.1}]
        leaf, = one({}, rooms=[ROOM, HALL], walls=blocks).leaves
        shell, fills = planned({"walls": [{"id": "w", "start": [0, 0], "end": [10, 0],
                                           "thickness": 0.2}] + blocks,
                                "openings": [], "rooms": []})
        solids = unary_union([Polygon(shell.solids[k]) for k in ("x", "y")])
        for step in range(19):
            assert footprint(leaf, 0.1, 5.0 * step).intersection(solids).area < 1e-9

    def test_a_wide_door_is_a_pair(self):
        assert [l.toward for l in one({"width": 1.8}).leaves] == [1, -1]

    def test_no_assumed_leaf_is_wider_than_a_door(self):
        fill = one({"width": 4.0})
        assert len(fill.leaves) == 2 and all(l.width <= 1.2 for l in fill.leaves)
        assert fill.glass

    def test_a_half_described_leaf_is_not_called_drawn(self):
        leaf, = one({"operation": "swing",
                     "leaves": [{"hinge": "end", "width": 0.9, "source": "drawn"}]}).leaves
        assert leaf.toward == -1 and leaf.source == "assumed"

    def test_only_a_confirmed_opening_is_filled(self, storey):
        _shell, fills = storey
        assert "maybe" not in fills and "hole" not in fills
        assert "plain" in fills


class TestNames:
    def test_ids_used_once_name_their_leaves(self):
        model = {"buildings": [{"id": "b1", "levels": [
            {"id": "b1.l0", "openings": [{"id": "o1"}]},
            {"id": "b1.l1", "openings": [{"id": "o2"}]}]}]}
        assert sorted(leaf_names(model).values()) == ["o1", "o2"]

    def test_repeated_ids_are_told_apart(self):
        model = {"buildings": [
            {"id": "b1", "levels": [{"id": "l0", "openings": [{"id": "o1"}, {"id": "o1"}]}]},
            {"id": "b2", "levels": [{"id": "l0", "openings": [{"id": "o1"}]}]}]}
        names = list(leaf_names(model).values())
        assert len(set(names)) == 3 and all("o1" in n for n in names)


# ---------------------------------------------------------------------------
# Meshes
# ---------------------------------------------------------------------------

def volume(mesh):
    total = 0.0
    for f in mesh.faces:
        a = mesh.verts[f[0]]
        for i in range(1, len(f) - 1):
            b, c = mesh.verts[f[i]], mesh.verts[f[i + 1]]
            total += (a[0] * (b[1] * c[2] - b[2] * c[1]) + a[1] * (b[2] * c[0] - b[0] * c[2])
                      + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    return total


class TestMeshes:
    def test_faces_look_outwards(self, storey):
        for _oid, (_w, _hole, fill) in storey[1].items():
            for leaf in fill.leaves:
                mesh = openings.leaf_mesh(leaf)
                assert volume(mesh) > 0
                xs, ys, zs = zip(*mesh.verts)
                assert min(xs) == 0.0 and max(xs) == pytest.approx(leaf.width)
                assert min(zs) == 0.0 and max(zs) == pytest.approx(leaf.height)

    def test_the_walls_volume_is_the_walls_less_the_holes(self, storey):
        shell, fills = storey
        solid = sum(Polygon(r).area for r in shell.solids.values()) * 3.0
        cut = sum((h.u1 - h.u0) * (h.z1 - h.z0) * shell.by_id[wid]["thickness"]
                  for wid, holes in shell.holes.items() for h in holes)
        assert volume(shell.mesh()) == pytest.approx(solid - cut, rel=1e-9)

    def test_identical_leaves_are_one_mesh(self, storey):
        keys = {openings.mesh_key(l) for oid, (_w, _h, f) in storey[1].items()
                for l in f.leaves if oid.startswith("s") and oid[1].isdigit()}
        assert len(keys) == 2, "one for each hand, over eight walls of four thicknesses"


# ---------------------------------------------------------------------------
# Walls
# ---------------------------------------------------------------------------

def outline(walls, openings_=()):
    shell = Shell({"walls": walls, "openings": list(openings_)}, 3.0)
    return shell, unary_union([Polygon(r) for r in shell.solids.values()])


def W(wid, a, b, t, **extra):
    return dict({"id": wid, "start": list(a), "end": list(b), "thickness": t}, **extra)


class TestJunctions:
    @pytest.mark.parametrize("ta,tb", [(0.2, 0.2), (0.1, 0.4), (0.46, 0.12)])
    def test_a_corner_is_square_whatever_the_thicknesses(self, ta, tb):
        _s, shape = outline([W("a", (0, 0), (5, 0), ta), W("b", (0, 0), (0, 4), tb)])
        want = unary_union([box(-tb / 2, -ta / 2, 5, ta / 2), box(-tb / 2, -ta / 2, tb / 2, 4)])
        assert shape.symmetric_difference(want).area < 1e-9

    @pytest.mark.parametrize("angle", (40, 60, 120, 150))
    def test_faces_meet_at_an_angle(self, angle):
        a = math.radians(angle)
        _s, shape = outline([W("a", (0, 0), (5, 0), 0.3),
                             W("b", (0, 0), (5 * math.cos(a), 5 * math.sin(a)), 0.3)])
        # The outer corner is where the two outer faces cross.
        d = 0.15 / math.sin(a / 2)
        corner = (-d * math.cos(a / 2), -d * math.sin(a / 2))
        assert shape.distance(Point(corner)) < 1e-9
        assert shape.exterior.distance(Point(corner)) < 1e-9

    def test_a_wall_ending_in_a_column_keeps_what_stands_proud(self):
        """A 230 x 300 column on a corner and on a junction of 230 and 115 walls."""
        _s, shape = outline([W("a", (0, 0), (0, 5.7), .23), W("b", (0, .15), (6, .15), .23),
                             W("c", (-4, 5.55), (0, 5.55), .115), W("d", (0, 5.55), (4, 5.55), .23)])
        want = unary_union([box(-.115, 0, .115, 5.7), box(-.115, .035, 6, .265),
                            box(-4, 5.4925, 0, 5.6075), box(0, 5.435, 4, 5.665)])
        assert shape.symmetric_difference(want).area < 1e-6

    def test_the_corner_above_a_parapet_is_the_walls(self):
        """A corner shared with a parapet was open from the parapet to the ceiling."""
        walls = [W("a", (0, 0), (5, 0), .23), W("b", (5, 0), (5, 4), .23),
                 W("p", (5, .0575), (8, .0575), .115, height=1.0)]
        shell, _shape = outline(walls)
        full = unary_union([Polygon(shell.solids[i]) for i in "ab"])
        want = unary_union([box(0, -.115, 5.115, .115), box(4.885, -.115, 5.115, 4)])
        assert full.symmetric_difference(want).area < 1e-9
        assert max(v[2] for v in shell.mesh().verts) == 3.0
        # What the parapet runs into is in the open above it, not covered by it.
        assert {look for side in shell.sides(shell.by_id["b"]).values()
                for _a, _b, look in side.runs} == {"outside"}

    def test_a_tee_adds_nothing_to_the_wall_it_meets(self):
        _s, shape = outline([W("a", (0, 0), (6, 0), 0.4), W("b", (3, 0), (3, 4), 0.1)])
        want = unary_union([box(0, -0.2, 6, 0.2), box(2.95, 0, 3.05, 4)])
        assert shape.symmetric_difference(want).area < 1e-9

    def test_three_and_four_way_junctions_are_solid(self):
        for arms in (3, 4):
            walls = [W("w%d" % k, (0, 0), (4 * math.cos(math.pi / 2 * k),
                                           4 * math.sin(math.pi / 2 * k)), 0.1 + 0.1 * (k % 2))
                     for k in range(arms)]
            _s, shape = outline(walls)
            shape = shape.buffer(1e-6)      # sectors share edges to within rounding
            assert shape.geom_type == "Polygon" and not shape.interiors
            assert shape.contains(box(-0.049, -0.049, 0.049, 0.049))

    def test_ends_the_drawing_missed_by_a_few_millimetres_close_up(self):
        _s, shape = outline([W("a", (0.02, 0), (5, 0), 0.2), W("b", (0, 0.13), (0, 4), 0.2)])
        assert shape.geom_type == "Polygon"
        assert shape.distance(Point(-0.1, -0.1)) < 1e-9

    def test_a_free_end_stays_where_the_model_puts_it(self):
        _s, shape = outline([W("a", (0, 0), (5, 0), 0.2), W("b", (0, 1), (5, 1), 0.2)])
        assert shape.bounds == pytest.approx((0, -0.1, 5, 1.1))

    def test_a_door_hard_against_a_corner_is_not_sealed(self):
        """The neighbour's end would stand in it; the outline must not change."""
        walls = [W("a", (0, 0), (5, 0), 0.2), W("b", (0, 0), (0, 4), 0.4)]
        door = {"id": "o", "wall_id": "a", "offset": 0.55, "width": 0.9, "height": 2.0,
                "sill_height": 0.0, "kind": "door"}
        shell, shape = outline(walls, [door])
        assert Polygon(shell.solids["b"]).intersection(
            box(0.1, -0.1, 1.0, 0.1)).area < 1e-9
        _s, plain = outline(walls)
        assert shape.symmetric_difference(plain).area < 1e-9

    def test_a_stub_too_short_to_be_a_wall_is_left_out(self):
        shell, shape = outline([W("a", (0, 0), (5, 0), 0.2),
                                W("s", (2, 0), (2.004, 0), 0.6)])
        assert shell.skipped == 1 and shape.bounds[3] == pytest.approx(0.1)

    def test_an_opening_goes_through_a_wall_recorded_twice(self):
        walls = [W("a", (0, 0), (5, 0), 0.1), W("b", (0, 0.05), (5, 0.05), 0.3)]
        door = {"id": "o", "wall_id": "a", "offset": 2.0, "width": 0.9, "height": 2.0,
                "sill_height": 0.0, "kind": "door"}
        shell = Shell({"walls": walls, "openings": [door]}, 3.0)
        hole, = shell.shared["b"]
        assert (hole.u0, hole.u1) == pytest.approx((1.55, 2.45))


class TestHolesAreExact:
    def test_a_door_beside_a_window_keeps_the_wall_under_the_window(self):
        pieces = wall_pieces(10.0, 3.0, [(2.0, 3.0, 0.0, 2.0), (3.0, 4.0, 0.9, 2.0)])
        assert (3.0, 4.0, 0.0, 0.9) in pieces
        assert not any(p[2] < 0.9 and p[0] < 3.0 < p[1] for p in pieces)

    def test_a_wall_running_past_its_ends_keeps_its_openings_in_place(self):
        pieces = wall_pieces(4.0, 3.0, [(0.0, 1.0, 0.0, 2.0)], lo=-0.2, hi=4.3)
        assert (-0.2, 0.0, 0.0, 3.0) in pieces and (1.0, 4.3, 0.0, 3.0) in pieces


# ---------------------------------------------------------------------------
# Real plans
# ---------------------------------------------------------------------------

def reconstructed(path):
    from modules.recon.pipeline import reconstruct
    if not os.path.exists(path):
        pytest.skip("fixture missing")
    return json.loads(json.dumps(reconstruct(path, wall_height=3.0).as_dict()))


REAL = [os.path.join(FIXTURES, "plans", "residential_us.dxf"),
        os.path.join(FIXTURES, "real", "final_plan_19th_may.dxf"),
        os.path.join(FIXTURES, "multi", "m05_two_storey_titled.dxf"),
        os.path.join(CORPUS, "multistorey", "bsc_duplex_A.dxf"),
        os.path.join(CORPUS, "residential", "resplan_res_12624_A.dxf")]


@pytest.mark.parametrize("path", REAL, ids=[os.path.basename(p) for p in REAL])
def test_real_plans(path):
    """On drawings nobody made for this: corners meet, leaves fit, names differ."""
    model = reconstructed(path)
    corners = 0
    for _b, level in iter_levels(model):
        shell, fills = planned(level)
        shape = unary_union([Polygon(r) for r in shell.solids.values()])
        ends = []
        for i, w in enumerate(shell.walls):
            length = math.dist(w["start"], w["end"])
            d = tuple((w["end"][k] - w["start"][k]) / length for k in (0, 1))
            for which, p, a in ((0, w["start"], d), (1, w["end"], (-d[0], -d[1]))):
                ends.append(joints._End(i, which, tuple(p), a, w["thickness"] / 2, length,
                                        (w.get("node_ids") or (None, None))[which]))
        for pair in joints._clusters(ends):
            if len(pair) != 2 or abs(joints._cross(pair[0].a, pair[1].a)) < 0.5:
                continue
            e, f = pair
            s = 1 if joints._cross(e.a, f.a) < 0 else -1
            u = joints._line_crossing(e, s * e.h, f, -s * f.h)
            corner = Point(e.p[0] + e.a[0] * u - e.a[1] * s * e.h,
                           e.p[1] + e.a[1] * u + e.a[0] * s * e.h)
            assert shape.distance(corner) < 1e-4, "outer faces run to where they cross"
            corners += 1
        for oid, (_w, hole, fill) in fills.items():
            for leaf in fill.leaves:
                ends_ = sorted((leaf.u, leaf.u + leaf.toward * leaf.width))
                assert hole.u0 < ends_[0] and ends_[1] < hole.u1, oid
    assert corners
    names = list(leaf_names(model).values())
    assert len(set(names)) == len(names)
