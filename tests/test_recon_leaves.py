"""How a door works, carried from the drawing to the model.

Every expected value here is a point in the drawing's own coordinates, known
because the test drew it: where the hinge is, where the leaf's free edge is
when shut, and where it is when open. The model stores the same facts relative
to a wall ("hinged at its end, opens to its left"), and a wall may run either
way, so the stored words alone cannot be checked. They are turned back into
points and those are compared.
"""

from __future__ import annotations

import itertools
import json
import math

import ezdxf
import pytest

from modules.cad.blocks import door_operation
from modules.recon import classify as C
from modules.recon import openings as O
from modules.recon.compat import to_geometry_json
from modules.recon.ir import (Building, Drawing, Level, Opening, Wall,
                              drawing_from_dict)
from modules.recon.pipeline import reconstruct
from modules.recon.read import Arc, CadDrawing, Prim
from modules.recon.validate import validate_drawing

T = 0.2
WALL_Y = 3.0


# ---------------------------------------------------------------------------
# A house with one door, drawn at any angle
# ---------------------------------------------------------------------------

class House:
    """An 8 x 6 m house with a wall across it and one hole in that wall."""

    def __init__(self, turn=0.0, backwards=False, hole=(3.0, 3.9), per_m=1000.0):
        self.turn, self.backwards, self.hole, self.per_m = turn, backwards, hole, per_m
        self.doc = ezdxf.new("R2010", setup=True)
        self.doc.header["$INSUNITS"] = {1000.0: 4, 1.0: 6}[per_m]
        self.msp = self.doc.modelspace()
        h = T / 2
        for a, b in (((0, 0), (8, 0)), ((8, 0), (8, 6)), ((8, 6), (0, 6)), ((0, 6), (0, 0))):
            d = ((b[0] - a[0]) / math.dist(a, b), (b[1] - a[1]) / math.dist(a, b))
            for s in (h, -h):       # the inner face is short by the corner
                p = (a[0] + d[0] * s - d[1] * s, a[1] + d[1] * s + d[0] * s)
                q = (b[0] - d[0] * s - d[1] * s, b[1] - d[1] * s + d[0] * s)
                self.line(p, q, "A-WALL")
        for y in (WALL_Y - h, WALL_Y + h):
            self.line((h, y), (hole[0], y), "A-WALL")
            self.line((hole[1], y), (8 - h, y), "A-WALL")
        for x in hole:
            self.line((x, WALL_Y - h), (x, WALL_Y + h), "A-WALL")

    def world(self, p):
        """Plan metres to the drawing's frame, in metres."""
        r = math.radians(self.turn)
        return (p[0] * math.cos(r) - p[1] * math.sin(r) + 40.0,
                p[0] * math.sin(r) + p[1] * math.cos(r) - 15.0)

    def u(self, p):
        x, y = self.world(p)
        return (x * self.per_m, y * self.per_m)

    def line(self, a, b, layer):
        if self.backwards:
            a, b = b, a
        self.msp.add_line(self.u(a), self.u(b), dxfattribs={"layer": layer})

    def rect(self, x0, y0, x1, y1, layer):
        self.msp.add_lwpolyline([self.u(p) for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))],
                                close=True, dxfattribs={"layer": layer})

    def header(self):
        self.rect(self.hole[0], WALL_Y - T / 2, self.hole[1], WALL_Y + T / 2, "A-DOOR")

    def door(self, at_left, up, width, how):
        """One leaf hinged at an end of the hole. Returns the truth, in plan:
        its hinge, its free edge shut, and its free edge open."""
        x = self.hole[0] if at_left else self.hole[1]
        i, j = (1 if at_left else -1), (1 if up else -1)
        hinge = (x, WALL_Y + j * T / 2)
        shut, opened = (x + i * width, hinge[1]), (x, hinge[1] + j * width)
        a_shut = (0.0 if at_left else 180.0) + self.turn
        a_open = (90.0 if up else -90.0) + self.turn
        r = width * self.per_m
        if how in ("arc", "symbol"):
            ccw = i * j > 0
            lo, hi = (a_shut, a_open) if ccw else (a_open, a_shut)
            layer = "A-DOOR" if how == "arc" else "0"
            self.msp.add_arc(self.u(hinge), r, lo, hi, dxfattribs={"layer": layer})
            if how == "symbol":
                self.line(hinge, opened, "0")
        else:
            name = "A$C%08X" % int(round(width * 1000))
            if name not in self.doc.blocks:
                blk = self.doc.blocks.new(name)
                blk.add_arc((0, 0), r, 0, 90, dxfattribs={"layer": "0"})
                blk.add_line((0, 0), (0, r), dxfattribs={"layer": "0"})
            # Turning the other way takes a mirrored insert, by either axis.
            scale = {"rotation": a_shut}
            if i * j < 0:
                scale = {"rotation": a_shut, "yscale": -1.0} if how == "block-y" else \
                    {"rotation": a_shut + 180.0, "xscale": -1.0}
            self.msp.add_blockref(name, self.u(hinge), dxfattribs={"layer": "0", **scale})
        return hinge, shut, opened

    def read(self, tmp_path):
        path = str(tmp_path / "house.dxf")
        self.doc.saveas(path)
        return reconstruct(path, strict=False)


def drawn_points(d, o):
    """The model's leaves as points in the drawing's frame."""
    w = d.wall(o.wall_id)
    ox, oy = d.origin_offset
    return [tuple((x + ox, y + oy) for x, y in o.leaf_line(leaf, w)) for leaf in o.leaves]


def assert_leaves(d, house, truth, tol=0.02):
    doors = [o for o in d.openings if o.classification == "door"]
    assert len(doors) == 1, [(o.classification, o.evidence) for o in d.openings]
    got = drawn_points(d, doors[0])
    want = [tuple(house.world(p) for p in leaf) for leaf in truth]
    assert len(got) == len(want)
    got.sort()
    want.sort()
    for g, w in zip(got, want):
        for a, b in zip(g, w):
            assert math.dist(a, b) <= tol, (g, w)
    return doors[0]


TURNS = [0.0, 90.0, 30.0, 217.0]
FOUR = list(itertools.product((True, False), (True, False)))


@pytest.mark.parametrize("turn", TURNS)
@pytest.mark.parametrize("backwards", [False, True])
@pytest.mark.parametrize("at_left,up", FOUR)
@pytest.mark.parametrize("how", ["arc", "symbol", "block-y", "block-x"])
def test_the_leaf_is_where_it_was_drawn(tmp_path, turn, backwards, at_left, up, how):
    h = House(turn, backwards)
    truth = h.door(at_left, up, 0.9, how)
    o = assert_leaves(h.read(tmp_path), h, [truth])
    assert o.operation == "swing"
    assert o.leaves[0]["width"] == pytest.approx(0.9, abs=0.001)
    assert o.leaves[0]["angle"] == pytest.approx(90.0)
    assert o.leaves[0]["source"] == "drawn"
    # The older field agrees: seen from the hinge, along the shut leaf.
    assert o.swing == ("left" if at_left == up else "right")


@pytest.mark.parametrize("at_left,up", FOUR)
def test_a_header_over_the_same_door_does_not_change_its_leaf(tmp_path, at_left, up):
    h = House(30.0)
    h.header()
    truth = h.door(at_left, up, 0.9, "arc")
    o = assert_leaves(h.read(tmp_path), h, [truth])
    assert "band:door" in o.evidence


class TestDoubleDoors:
    @pytest.mark.parametrize("turn", TURNS)
    @pytest.mark.parametrize("how", ["arc", "symbol", "block-x"])
    @pytest.mark.parametrize("widths", [(0.75, 0.75), (0.9, 0.6)])
    def test_one_leaf_at_each_end(self, tmp_path, turn, how, widths):
        h = House(turn, hole=(3.0, 4.5))
        truth = [h.door(True, True, widths[0], how), h.door(False, True, widths[1], how)]
        o = assert_leaves(h.read(tmp_path), h, truth)
        assert o.width == pytest.approx(1.5, abs=0.01) and o.swing == "double"
        assert sorted(leaf["hinge"] for leaf in o.leaves) == ["end", "start"]
        assert sorted(leaf["width"] for leaf in o.leaves) == pytest.approx(sorted(widths), abs=0.001)
        assert len({leaf["side"] for leaf in o.leaves}) == 1

    def test_under_one_header(self, tmp_path):
        h = House(hole=(3.0, 4.5))
        h.header()
        truth = [h.door(True, False, 0.75, "arc"), h.door(False, False, 0.75, "arc")]
        assert_leaves(h.read(tmp_path), h, truth)

    def test_two_doors_hinged_on_one_post_are_not_a_pair(self):
        """Back to back, their free edges are at the far ends."""
        def swing(x, a0, a1, tag):
            return Arc(id=tag, centre=(x, 0.0), radius=0.8, start_deg=a0, end_deg=a1,
                       role=C.DOOR, layer="A-DOOR")

        def leaf(x, tag):
            return Prim(id=tag, points=[(x, 0.0), (x, 0.8)], closed=False, role=C.DOOR,
                        confidence=1.0, reason="t", source="layer", dxftype="LINE",
                        layer="A-DOOR")
        d = CadDrawing(arcs=[swing(0.05, 0, 90, "a"), swing(-0.05, 90, 180, "b")],
                       prims=[leaf(0.05, "l"), leaf(-0.05, "m")])
        assert [len(e.swings) for e in O.collect_evidence(d)] == [1, 1]


# ---------------------------------------------------------------------------
# Against a wall, whichever way it runs
# ---------------------------------------------------------------------------

def arc_drawing(shut=0.0, opened=90.0, hinge=(1.0, 0.0), r=0.9, role=C.DOOR):
    ccw = (opened - shut) % 360 < 180
    a, b = (shut, opened) if ccw else (opened, shut)
    return CadDrawing(arcs=[Arc(id="a1", centre=hinge, radius=r, start_deg=a, end_deg=b,
                                role=role, layer="A-DOOR")])


def only_opening(d, wall, faces=None):
    out = O.assign(O.collect_evidence(d), [wall], d, faces=faces)
    assert len(out) == 1
    return out[0]


class TestAgainstTheWall:
    def test_the_contract_in_words(self):
        """Hinged nearer the wall's start and opening to +y, on a wall
        running along +x: ``start`` and ``left``. Turn the wall round and both
        words change; the door does not."""
        d = arc_drawing()
        ahead = Wall(id="w", start=(0.0, 0.0), end=(5.0, 0.0), thickness=0.1)
        back = Wall(id="w", start=(5.0, 0.0), end=(0.0, 0.0), thickness=0.1)
        a, b = only_opening(d, ahead), only_opening(d, back)
        assert (a.leaves[0]["hinge"], a.leaves[0]["side"]) == ("start", "left")
        assert (b.leaves[0]["hinge"], b.leaves[0]["side"]) == ("end", "right")
        assert a.swing == b.swing == "left"
        for o, w in ((a, ahead), (b, back)):
            _hinge, shut, opened = o.leaf_line(o.leaves[0], w)
            assert shut == pytest.approx((1.9, 0.05), abs=1e-6)
            assert opened == pytest.approx((1.0, 0.95), abs=1e-6)

    def test_the_angle_is_the_one_drawn(self):
        o = only_opening(arc_drawing(opened=70.0),
                         Wall(id="w", start=(0.0, 0.0), end=(5.0, 0.0), thickness=0.1))
        assert o.leaves[0]["angle"] == pytest.approx(70.0)

    def test_a_leaf_that_folds_flat_opens_to_the_side_it_passes_through(self):
        o = only_opening(arc_drawing(shut=0.0, opened=179.9, hinge=(2.5, 0.0)),
                         Wall(id="w", start=(0.0, 0.0), end=(5.0, 0.0), thickness=0.1))
        assert o.leaves[0]["side"] == "left"
        assert o.leaves[0]["angle"] == pytest.approx(179.9)

    def test_a_leaf_is_never_wider_than_its_hole(self):
        """Drawn to the outside of its frame, as wide as the wall allows."""
        o = only_opening(arc_drawing(hinge=(0.0, 0.0), r=0.95),
                         Wall(id="w", start=(0.0, 0.0), end=(0.9, 0.0), thickness=0.1))
        assert o.leaves[0]["width"] == pytest.approx(o.width) == pytest.approx(0.9)

    def test_a_door_drawn_twice_with_opposite_hinges_has_one_leaf(self):
        w = Wall(id="w", start=(0.0, 0.0), end=(5.0, 0.0), thickness=0.1)
        o = Opening(id="o", kind="door", wall_id="w", position=(1.45, 0.0), offset=1.45,
                    width=0.9, height=2.0, sill_height=0.0, thickness=0.1)
        swings = [O.Swing("a", (1.0, 0.0), (1.9, 0.0), (1.6, 0.6), 0.9, 90.0),
                  O.Swing("b", (1.9, 0.0), (1.0, 0.0), (1.3, 0.6), 0.9, 90.0)]
        O.settle_operation(o, w, swings, [])
        assert len(o.leaves) == 1 and o.leaves[0]["width"] == pytest.approx(0.9)

    def test_a_threshold_line_does_not_decide_which_way_the_door_stands(self, tmp_path):
        """A line along both straight sides: one is the leaf, and the wall
        says which."""
        h = House()
        truth = h.door(True, True, 0.9, "symbol")
        h.line(truth[0], truth[1], "0")
        assert_leaves(h.read(tmp_path), h, [truth])


# ---------------------------------------------------------------------------
# What the drawing does not say
# ---------------------------------------------------------------------------

class TestSilence:
    def test_jambs_alone_leave_the_operation_unknown(self, tmp_path):
        h = House()
        for x in (3.0, 3.85):
            h.rect(x, WALL_Y - T / 2, x + 0.05, WALL_Y + T / 2, "A-DOOR")
        door = [o for o in h.read(tmp_path).openings if o.classification == "door"]
        assert len(door) == 1
        assert (door[0].operation, door[0].leaves, door[0].swing) == (None, [], None)

    def test_a_bare_hole_has_no_leaves(self, tmp_path):
        d = House().read(tmp_path)
        assert [(o.classification, o.operation, o.leaves) for o in d.openings] == \
            [("unknown_opening", None, [])]

    def test_a_window_does_not_borrow_the_door_beside_it(self):
        w = Wall(id="w", start=(0.0, 0.0), end=(5.0, 0.0), thickness=0.1)
        o = Opening(id="o", kind="window", wall_id="w", position=(1.45, 0.0), offset=1.45,
                    width=0.9, height=1.0, sill_height=0.9, thickness=0.1)
        swing = O.Swing("a", (1.0, 0.0), (1.9, 0.0), (1.6, 0.6), 0.9, 90.0, C.DOOR)
        O.settle_operation(o, w, [swing], [])
        assert o.leaves == [] and o.operation is None


# ---------------------------------------------------------------------------
# Sliding, folding, overhead
# ---------------------------------------------------------------------------

class TestOtherOperations:
    @pytest.mark.parametrize("name,operation", [
        ("SLIDING DOOR 1800", "slide"), ("A-DOOR-SLID", ""), ("M_Pocket_Door-750", "slide"),
        ("BIFOLD-4PANEL", "bifold"), ("DOOR_BI-FOLD", "bifold"), ("OHD-16x7", "overhead"),
        ("A-DOOR-OVERHEAD", "overhead"), ("ROLLER SHUTTER", "overhead"),
        ("GARAGE-DOOR", "overhead"), ("DOOR-SINGLE-SWING", "swing"),
        ("WINDOW-FIXED", "fixed"), ("A-DOOR", ""), ("DOOR 900", ""), ("", ""),
        ("A$C5F0A1B2C", ""), ("LANDSLIDE", ""), ("SHUTTER", "")])
    def test_names(self, name, operation):
        assert door_operation(name) == operation

    def slider(self, tmp_path, *panels, turn=0.0, frames=True):
        h = House(turn, hole=(3.0, 4.0))
        for x in (3.0, 3.95) if frames else ():
            h.rect(x, WALL_Y - T / 2, x + 0.05, WALL_Y + T / 2, "A-DOOR")
        for p in panels:
            h.rect(*p, "A-DOOR")
        d = h.read(tmp_path)
        door = [o for o in d.openings if o.classification == "door"]
        assert len(door) == 1
        return h, d, door[0]

    @pytest.mark.parametrize("turn", TURNS)
    @pytest.mark.parametrize("at_left,up", FOUR)
    def test_a_panel_parked_on_the_face_of_the_wall(self, tmp_path, turn, at_left, up):
        x = 2.0 if at_left else 4.0
        y = WALL_Y + (T / 2 + 0.02 if up else -T / 2 - 0.06)
        h, d, o = self.slider(tmp_path, (x, y, x + 1.0, y + 0.04), turn=turn)
        assert o.operation == o.swing == "slide" and len(o.leaves) == 1
        assert o.leaves[0]["angle"] == 0.0
        # Open, the panel's free edge is over the wall, a panel's width away,
        # less what the 50 mm frames either side take off hole and leaf.
        parked = h.world((2.0 if at_left else 5.0, WALL_Y + (T / 2 if up else -T / 2)))
        assert math.dist(drawn_points(d, o)[0][2], parked) < 0.151

    def test_a_pocket_door_does_not_say_its_face(self, tmp_path):
        _h, _d, o = self.slider(tmp_path, (4.0, WALL_Y - 0.02, 5.0, WALL_Y + 0.02))
        assert o.operation == "slide" and o.leaves == []

    def test_panels_that_pass_each_other(self, tmp_path):
        _h, _d, o = self.slider(tmp_path, (3.0, WALL_Y - 0.05, 3.55, WALL_Y - 0.01),
                                (3.45, WALL_Y + 0.01, 4.0, WALL_Y + 0.05), frames=False)
        assert o.operation == "slide" and o.leaves == []

    def test_two_shut_leaves_in_one_line_do_not_slide(self):
        w = Wall(id="w", start=(0.0, 0.0), end=(9.0, 0.0), thickness=0.2)
        o = Opening(id="o", kind="door", wall_id="w", position=(3.5, 0.0), offset=3.5,
                    width=1.0, height=2.0, sill_height=0.0, thickness=0.2)
        passing = [((3.0, -0.03), (3.55, -0.03)), ((3.45, 0.03), (4.0, 0.03))]
        meeting = [((3.0, 0.0), (3.5, 0.0)), ((3.5, 0.0), (4.0, 0.0))]
        assert O._slides(o, w, passing) == []
        assert O._slides(o, w, meeting) is None

    def named(self, kind, name, swings=()):
        w = Wall(id="w", start=(0.0, 0.0), end=(9.0, 0.0), thickness=0.1)
        o = Opening(id="o", kind=kind, wall_id="w", position=(2.0, 0.0), offset=2.0,
                    width=2.0, height=2.0, sill_height=0.0, thickness=0.1)
        O.settle_operation(o, w, list(swings), [name])
        return o

    def test_a_name_gives_the_operation_and_no_leaves(self):
        assert (self.named("garage", "OHD 16X7").operation,
                self.named("door", "SLIDING-DOOR").operation,
                self.named("window", "WIN FIXED").operation,
                self.named("cased", "SLIDING-DOOR").operation) == \
            ("overhead", "slide", "fixed", None)
        assert self.named("door", "SLIDING-DOOR").leaves == []

    def test_a_folding_door_is_none_of_the_operations(self):
        o = self.named("door", "BIFOLD DOOR")
        assert (o.operation, o.swing, o.leaves) == (None, "bifold", [])

    def test_a_drawn_swing_outranks_a_name(self):
        o = self.named("door", "SLIDING-DOOR", [
            O.Swing("a", (1.0, 0.0), (3.0, 0.0), (2.4, 1.4), 2.0, 90.0, C.DOOR)])
        assert o.operation == "swing" and len(o.leaves) == 1


# ---------------------------------------------------------------------------
# In the files
# ---------------------------------------------------------------------------

class TestSerialised:
    def test_the_leaves_survive_building_json(self, tmp_path):
        h = House()
        h.door(True, True, 0.9, "symbol")
        d = h.read(tmp_path)
        data = json.loads(json.dumps(d.as_dict()))
        stored = data["buildings"][0]["levels"][0]["openings"][0]
        assert stored["operation"] == "swing"
        assert set(stored["leaves"][0]) == {"hinge", "width", "side", "angle", "source"}
        again = drawing_from_dict(data).openings[0]
        assert again.leaves == d.openings[0].leaves and again.operation == "swing"
        flat = to_geometry_json(d)["openings"][0]
        assert flat["leaves"] == stored["leaves"] and flat["operation"] == "swing"

    def test_an_older_file_still_loads(self, tmp_path):
        h = House()
        h.door(True, True, 0.9, "symbol")
        data = h.read(tmp_path).as_dict()
        for o in data["buildings"][0]["levels"][0]["openings"]:
            del o["operation"], o["leaves"]
        o = drawing_from_dict(data).openings[0]
        assert (o.operation, o.leaves, o.swing) == (None, [], "left")

    @pytest.mark.parametrize("leaf", [
        {"hinge": "middle"}, {"side": "up"}, {"width": 0.0}, {"width": 1.2}, {"angle": -90.0}])
    def test_a_leaf_that_does_not_fit_is_reported(self, leaf):
        good = {"hinge": "start", "width": 0.9, "side": "left", "angle": 90.0, "source": "drawn"}

        def check(entry):
            w = Wall(id="w1", start=(0.0, 0.0), end=(5.0, 0.0), thickness=0.1)
            o = Opening(id="o1", kind="door", wall_id="w1", position=(1.45, 0.0), offset=1.45,
                        width=0.9, height=2.0, sill_height=0.0, thickness=0.1,
                        operation="swing", leaves=[entry])
            d = Drawing(buildings=[Building(levels=[Level(walls=[w], openings=[o])])])
            validate_drawing(d)
            return d.buildings[0].levels[0].validation["checks"]["openings_with_unfit_leaves"]
        assert check(good) == 0
        assert check({**good, **leaf}) == 1
