"""Openings the drawing states and the engine used to drop.

Every rule here was added because a group of real plans lost doors or windows
the same way. Each one is tested twice: on the construction it is for, and on
the thing that looks most like it and is not an opening — because a recall
rule that also fires on a beam, a recess or a chair is worse than none.
"""

from __future__ import annotations

import math
import os

import ezdxf
import pytest
from shapely.geometry import box
from shapely.ops import unary_union

from modules.recon import classify as C
from modules.recon import openings as O
from modules.recon import walls as W
from modules.recon.ir import Wall
from modules.recon.pipeline import reconstruct
from modules.recon.read import Arc, CadDrawing, Prim

CORPUS = os.path.join(os.path.dirname(__file__), "corpus")

T = 0.2                                  # wall thickness of the test house


# ---------------------------------------------------------------------------
# Small drawings
# ---------------------------------------------------------------------------

class Sheet:
    """A house drawn in metres: wall outlines cut by the holes given."""

    def __init__(self, walls, holes=()):
        self.doc = ezdxf.new("R2010", setup=True)
        self.doc.header["$INSUNITS"] = 6
        self.msp = self.doc.modelspace()
        solid = unary_union([box(*w) for w in walls])
        for h in holes:
            solid = solid.difference(box(*h))
        for part in getattr(solid, "geoms", [solid]):
            for ring in [part.exterior, *part.interiors]:
                self.outline(list(ring.coords)[:-1], "A-WALL")

    def outline(self, pts, layer):
        self.msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": layer})

    def rect(self, x0, y0, x1, y1, layer):
        self.outline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer)

    def line(self, a, b, layer):
        self.msp.add_line(a, b, dxfattribs={"layer": layer})

    def swing(self, hinge, shut_deg, open_deg, r, layer):
        """A quarter swing and its leaf, hinged at ``hinge``."""
        lo, hi = sorted((shut_deg, open_deg))
        self.msp.add_arc(hinge, r, lo, hi, dxfattribs={"layer": layer})
        a = math.radians(open_deg)
        self.line(hinge, (hinge[0] + r * math.cos(a), hinge[1] + r * math.sin(a)), layer)

    def read(self, tmp_path):
        path = str(tmp_path / "plan.dxf")
        self.doc.saveas(path)
        d = reconstruct(path, strict=False)
        ox, oy = d.origin_offset
        d.at = [(o.classification, o.position[0] + ox, o.position[1] + oy, o)
                for o in d.openings]
        return d


def found(d, kind, x, y, tol=0.25):
    return [o for k, ox, oy, o in d.at if k == kind and math.dist((ox, oy), (x, y)) <= tol]


SHELL = [(0, 0, 8, T), (0, 6 - T, 8, 6), (0, 0, T, 6), (8 - T, 0, 8, 6)]
#: A passage 1 m wide from side to side of the house, y from 2.2 to 3.2.
PASSAGE = SHELL + [(0, 2.0, 8, 2.2), (0, 3.2, 8, 3.4)]


def line(a, b, role=C.WINDOW, pid="p", layer="A-GLAZ", closed=False, pts=None):
    return Prim(id=pid, points=list(pts or (a, b)), closed=closed, role=role,
                confidence=1.0, reason="test", source="layer", dxftype="LINE", layer=layer)


def frame(x0, y0, x1, y1, tag, role=C.WINDOW, layer="A-GLAZ"):
    """A window frame as four loose lines, the way exploded blocks arrive."""
    c = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return [line(c[i], c[(i + 1) % 4], role, "%s%d" % (tag, i), layer) for i in range(4)]


# ---------------------------------------------------------------------------
# An opening from wall to wall
# ---------------------------------------------------------------------------

class TestOpeningBetweenTwoWalls:
    """A door across a passage has no pier either side to be hosted by."""

    def door(self, s, x=4.0):
        s.rect(x, 2.2, x + T, 3.2, "A-DOOR")
        s.swing((x + T / 2, 2.2), 90, 180, 1.0, "A-DOOR")

    def test_a_door_across_a_passage_gets_a_wall_and_divides_it(self, tmp_path):
        s = Sheet(PASSAGE)
        self.door(s)
        d = s.read(tmp_path)
        doors = found(d, "door", 4.1, 2.7)
        assert len(doors) == 1
        assert doors[0].width == pytest.approx(1.0, abs=0.05)
        assert len(d.rooms) == 4                # above, below, and two halves
        assert len({w.id for w in d.walls}) == len(d.walls)

    def test_a_window_across_a_recess(self, tmp_path):
        s = Sheet(SHELL, holes=[(3.0, 5.8, 4.5, 6.0)])
        # The recess: two cheeks standing in front of the gap.
        for x in (2.8, 4.5):
            s.rect(x, 6.0, x + T, 6.8, "A-WALL")
        s.rect(3.0, 6.5, 4.5, 6.7, "A-GLAZ")
        s.line((3.0, 6.6), (4.5, 6.6), "A-GLAZ")
        assert len(found(s.read(tmp_path), "window", 3.75, 6.6)) == 1

    def test_a_beam_across_the_passage_is_not_a_wall(self, tmp_path):
        s = Sheet(PASSAGE)
        s.rect(4.0, 2.2, 4.2, 3.2, "A-HEADER")
        d = s.read(tmp_path)
        assert d.at == []
        assert len(d.rooms) == 3

    def test_furniture_across_the_passage_is_not_a_door(self, tmp_path):
        s = Sheet(PASSAGE)
        s.rect(4.0, 2.2, 4.2, 3.2, "A-FURN")
        d = s.read(tmp_path)
        assert d.at == [] and len(d.rooms) == 3

    def test_a_door_with_a_free_end_gets_no_wall(self, tmp_path):
        """One end at a wall and the other in open floor is not in a wall."""
        s = Sheet(SHELL + [(0, 2.0, 8, 2.2)])
        self.door(s)
        d = s.read(tmp_path)
        assert not found(d, "door", 4.1, 2.7) and len(d.rooms) == 2

    def test_the_new_wall_does_not_take_an_existing_walls_name(self):
        """It did once, and two buildings 20 m apart became one."""
        walls = [Wall(id=i, start=a, end=b, thickness=T) for i, a, b in (
            ("w1", (0.0, 0.0), (5.0, 0.0)), ("w3", (0.0, 1.2), (5.0, 1.2)),
            ("w4", (0.0, 9.0), (5.0, 9.0)))]
        added, _ = W.span_openings(walls, [((2.0, 0.6), 90.0, 1.0, T, ["a"])])
        assert len(added) == 1 and len({w.id for w in walls}) == 4

    def test_lengthening_a_wall_carries_its_doorways_with_it(self):
        """Doorway offsets run from a wall's start, which a corner may move."""
        walls = [Wall(id="w1", start=(0.15, 0.0), end=(5.0, 0.0), thickness=T),
                 Wall(id="w2", start=(0.0, 1.2), end=(5.0, 1.2), thickness=T)]
        added, inferred = W.span_openings(
            walls, [((0.0, 0.6), 90.0, 1.0, T, ["a"])], [("w1", 2.0, 2.9)])
        assert len(added) == 1
        assert walls[0].start == pytest.approx((0.0, 0.0))
        assert inferred == [("w1", pytest.approx(2.15), pytest.approx(3.05))]


class TestJambsBetweenTwoWalls:
    def test_marks_against_both_walls_are_a_door(self, tmp_path):
        s = Sheet(PASSAGE)
        s.rect(4.0, 2.2, 4.2, 2.25, "A-DOOR")
        s.rect(4.0, 3.15, 4.2, 3.2, "A-DOOR")
        d = s.read(tmp_path)
        assert len(found(d, "door", 4.1, 2.7)) == 1 and len(d.rooms) == 4

    def test_the_frames_of_two_opposite_doors_are_not(self, tmp_path):
        """Two doors face each other across the passage. The nearest jambs are
        across it too, but lie the other way."""
        s = Sheet(PASSAGE, holes=[(4.0, 2.0, 4.9, 2.2), (4.0, 3.2, 4.9, 3.4)])
        for y in (2.0, 3.2):
            s.rect(4.0, y, 4.05, y + T, "A-DOOR")
            s.rect(4.85, y, 4.9, y + T, "A-DOOR")
        d = s.read(tmp_path)
        assert sorted(k for k, *_ in d.at) == ["door", "door"]
        assert len(d.rooms) == 3
        # The frame stands inside the hole, so the hole is as wide as the
        # marks are apart at their outsides, not at their middles.
        for _kind, x, _y, o in d.at:
            assert (x, o.width) == (pytest.approx(4.45, abs=1e-3), pytest.approx(0.9, abs=1e-3))


# ---------------------------------------------------------------------------
# Swings
# ---------------------------------------------------------------------------

class TestWideLeaves:
    HOLE = (3.0, 2.9, 4.7, 3.1)
    WALLS = SHELL + [(0, 2.9, 8, 3.1)]

    def test_a_wide_leaf_filling_a_break_in_a_wall_is_a_door(self, tmp_path):
        s = Sheet(self.WALLS, holes=[self.HOLE])
        s.swing((3.0, 3.0), 0, 90, 1.7, "0")
        assert len(found(s.read(tmp_path), "door", 3.85, 3.0)) == 1

    @pytest.mark.parametrize("hinge", [(3.0, 1.0), (3.0, 3.0)],
                             ids=["open floor", "solid wall"])
    def test_the_same_shape_anywhere_else_is_not(self, tmp_path, hinge):
        s = Sheet(self.WALLS)
        s.swing(hinge, 0, 90, 1.7, "0")
        assert s.read(tmp_path).at == []


class TestSwingsAndTheirNeighbours:
    def index(self, *arcs):
        return O._KindIndex(CadDrawing(arcs=list(arcs)))

    def window(self):
        return O.Evidence(id="e", centre=(1.5, 0.0), angle=0.0, width=1.0, band=0.2,
                          kind="window", confidence=0.9, source="band:window")

    def swing(self, x, a0, a1):
        return Arc(id="a", centre=(x, 0.0), radius=1.0, start_deg=a0, end_deg=a1,
                   role=C.DOOR, layer="A-DOOR")

    def test_a_door_sharing_the_windows_jamb_leaves_it_a_window(self):
        e = self.window()
        assert not self.index(self.swing(2.0, 0.0, 90.0)).has_swing(e.box(0.1), e)

    def test_a_swing_across_the_opening_itself_still_makes_it_a_door(self):
        e = self.window()
        assert self.index(self.swing(2.0, 90.0, 180.0)).has_swing(e.box(0.1), e)

    def test_window_beside_door_end_to_end(self, tmp_path):
        s = Sheet(SHELL, holes=[(2.0, 0, 4.0, T)])
        s.rect(2.0, 0, 3.0, T, "A-GLAZ")
        s.line((2.0, 0.1), (3.0, 0.1), "A-GLAZ")
        s.rect(3.0, 0, 4.0, T, "A-DOOR")
        s.swing((3.0, T), 0, 90, 1.0, "A-DOOR")
        d = s.read(tmp_path)
        assert len(found(d, "window", 2.5, 0.1)) == 1
        assert len(found(d, "door", 3.5, 0.1)) == 1


class TestLeavesAreNotWalls:
    def drawing(self, leaf_role, copies=1):
        leaf = [line((0, 0), (0, 0.9), leaf_role, "leaf%d" % i, "0") for i in range(copies)]
        return CadDrawing(prims=leaf, arcs=[
            Arc(id="a1", centre=(0.0, 0.0), radius=0.9, start_deg=0.0, end_deg=90.0,
                role=C.UNKNOWN, layer="0")])

    def test_an_unclassified_leaf_is_kept_from_the_wall_stage(self):
        d = self.drawing(C.UNKNOWN)
        assert O.symbol_lines(d, O.collect_evidence(d)) == {"leaf0"}

    def test_a_line_on_a_wall_layer_stays_a_walls(self):
        d = self.drawing(C.WALL)
        assert O.symbol_lines(d, O.collect_evidence(d)) == set()

    def test_doors_sharing_a_corner_do_not_deny_each_other(self):
        """Each one's open leaf lies along the other's doorway."""
        d = reconstruct(os.path.join(CORPUS, "apartment", "resplan_apa_04806_C.dxf"))
        assert [o.classification for o in d.openings].count("door") == 4

    def test_a_leaf_drawn_twice_is_not_a_second_door(self):
        """Two thin leaves either side of a pier made a band as deep as one."""
        def leaf(x, tag):
            pts = [(x, 0), (x + 0.04, 0), (x + 0.04, 0.9), (x, 0.9)]
            return [line(None, None, C.DOOR, "%s%d" % (tag, i), "A-DOOR", True, pts)
                    for i in range(2)]
        d = CadDrawing(prims=leaf(0.0, "l") + leaf(-0.24, "m"), arcs=[
            Arc(id="a1", centre=(0.0, 0.0), radius=0.9, start_deg=0.0, end_deg=90.0,
                role=C.DOOR, layer="A-DOOR"),
            Arc(id="a2", centre=(-0.2, 0.0), radius=0.9, start_deg=90.0, end_deg=180.0,
                role=C.DOOR, layer="A-DOOR")])
        assert {e.source for e in O.collect_evidence(d)} == {"symbol"}


# ---------------------------------------------------------------------------
# Which wall, and whether it is open there
# ---------------------------------------------------------------------------

class TestHosting:
    WALL = [Wall(id="w1", start=(0.0, 0.0), end=(6.0, 0.0), thickness=0.3)]

    def band(self, y):
        return O.Evidence(id="e", centre=(3.0, y), angle=0.0, width=1.0, band=0.3,
                          kind="door", confidence=0.9, source="band:door")

    def test_a_band_standing_clear_of_a_wall_is_not_in_it(self):
        assert O._host_for(self.band(0.38), self.WALL) is None

    def test_a_band_overlapping_the_wall_still_is(self):
        assert O._host_for(self.band(0.2), self.WALL) is not None

    @pytest.mark.parametrize("y,hosted", [(0.15, True), (0.0, True), (-0.2, False)])
    def test_the_wall_is_behind_the_leaf(self, y, hosted):
        """Hinged on the near face or the centreline, but never beyond the wall
        it closes: the leaf opens towards +y, so the wall is not up there."""
        e = O.Evidence(id="e", centre=(3.0, y), angle=0.0, width=0.9, band=0.12,
                       kind="door", confidence=0.85, source="symbol", wall_side=(0.0, -1.0))
        assert (O._host_for(e, self.WALL) is not None) is hosted


class TestWallGap:
    def faces(self, lower_broken=True):
        rows = [((0, 0.1), (2, 0.1)), ((3, 0.1), (5, 0.1))]
        rows += [((0, -0.1), (2, -0.1)), ((3, -0.1), (5, -0.1))] if lower_broken \
            else [((0, -0.1), (5, -0.1))]
        return W.build_faces([line(a, b, C.WALL, "f%d" % i, "A-WALL")
                              for i, (a, b) in enumerate(rows)])

    @pytest.mark.parametrize("shift", [0.0, 0.045, 0.1])
    def test_a_wall_moved_off_its_faces_still_finds_them(self, shift):
        """Welding corners and joining offset stretches moves a centreline."""
        w = Wall(id="w", start=(0.0, shift), end=(5.0, shift), thickness=0.2)
        assert O.wall_gap(w, 2.0, 3.0, self.faces()) is True

    @pytest.mark.parametrize("shift", [0.0, 0.045])
    def test_one_broken_face_is_not_an_open_wall(self, shift):
        w = Wall(id="w", start=(0.0, shift), end=(5.0, shift), thickness=0.2)
        assert O.wall_gap(w, 2.0, 3.0, self.faces(lower_broken=False)) is False

    def test_lines_the_wrong_distance_apart_are_not_its_faces(self):
        w = Wall(id="w", start=(0.0, 0.0), end=(5.0, 0.0), thickness=0.3)
        assert O.wall_gap(w, 2.0, 3.0, self.faces()) is None

    def test_a_wall_that_is_only_its_opening_is_open_unless_drawn_across(self):
        w = Wall(id="w", start=(0.0, 0.0), end=(1.0, 0.0), thickness=0.1)
        across = W.build_faces([line((0, 0), (1, 0), C.WALL, "x", "A-WALL")])
        assert O.wall_gap(w, 0.0, 1.0, self.faces(), spanning=True) is True
        assert O.wall_gap(w, 0.0, 1.0, across, spanning=True) is False


# ---------------------------------------------------------------------------
# Windows drawn as loose lines
# ---------------------------------------------------------------------------

class TestWindowFrames:
    def windows(self, prims):
        return sorted(O.collect_evidence(CadDrawing(prims=prims)),
                      key=lambda e: (round(e.centre[1], 3), e.centre[0]))

    def test_each_leaf_of_a_cavity_wall_has_its_window(self):
        ev = self.windows(frame(0, 0, 1.2, 0.2, "i") + frame(0, 0.3, 1.2, 0.4, "o"))
        assert [round(e.centre[1], 2) for e in ev] == [0.1, 0.35]
        assert all(e.width == pytest.approx(1.2) for e in ev)

    def test_one_frame_with_its_glazing_lines_is_one_window(self):
        prims = frame(0, 0, 1.2, 0.3, "i") + [
            line((0, y), (1.2, y), pid="g%d" % i) for i, y in enumerate((0.05, 0.25))]
        assert len(self.windows(prims)) == 1

    def test_two_sashes_without_ends_of_their_own_are_one_window(self):
        prims = [line((0, y), (1.2, y), pid="g%d" % i)
                 for i, y in enumerate((0.0, 0.03, 0.25, 0.28))]
        assert len(self.windows(prims)) == 1

    def test_windows_coupled_at_a_mullion_joint_are_two(self):
        ev = self.windows(frame(0, 0, 1.2, 0.2, "a") + frame(1.24, 0, 2.44, 0.2, "b"))
        assert [round(e.centre[0], 2) for e in ev] == [0.6, 1.84]

    def test_a_mullion_inside_one_frame_does_not_split_it(self):
        prims = frame(0, 0, 2.44, 0.2, "a") + [
            line((x, 0), (x, 0.2), pid="m%d" % i) for i, x in enumerate((1.2, 1.24))]
        assert len(self.windows(prims)) == 1

    def test_a_slit_deeper_than_it_is_wide_runs_with_its_glass(self):
        prims = frame(0, 0, 0.5, 0.65, "s") + [
            line((0, y), (0.5, y), pid="g%d" % i) for i, y in enumerate((0.31, 0.35))]
        box_ = O._oriented_box([q for p in prims for q in p.points])
        assert box_[1] == pytest.approx(90.0)
        assert O._pane_axis(prims, box_) == "across"

    def test_a_single_mullion_does_not_turn_a_window(self):
        prims = frame(0, 0, 0.5, 0.65, "s") + [line((0, 0.33), (0.5, 0.33), pid="m")]
        assert O._pane_axis(
            prims, O._oriented_box([q for p in prims for q in p.points])) is None


# ---------------------------------------------------------------------------
# Frames that say more than their outline
# ---------------------------------------------------------------------------

class TestDeepAndCornerFrames:
    windows = TestWindowFrames.windows

    def outline(self, tag):
        return line(None, None, pid=tag, closed=True,
                    pts=[(0, 0), (0.9, 0), (0.9, 0.8), (0, 0.8)])

    def pane(self, x0, x1, y, tag):
        return line((x0, y), (x1, y), pid=tag)

    def test_a_frame_nearly_as_deep_as_wide_is_a_window_when_glazed(self):
        """0.9 m wide in a wall 0.8 m deep, with its two glass lines."""
        prims = [self.outline("s"), self.pane(0, 0.9, 0.38, "g0"),
                 self.pane(0, 0.9, 0.42, "g1")]
        ev = self.windows(prims)
        assert [round(e.width, 2) for e in ev] == [0.9]
        assert ev[0].angle % 180 == pytest.approx(0.0, abs=1e-6)

    def test_the_same_square_without_glass_is_a_symbol(self):
        assert self.windows([self.outline("s")]) == []

    def test_the_two_windows_of_a_corner(self):
        """Frames on the two walls of a corner, touching at it."""
        def closed(pts, tag):
            return line(None, None, pid=tag, closed=True, pts=pts)
        prims = [closed([(0, 0), (1.2, 0), (1.2, 0.2), (0, 0.2)], "a"),
                 closed([(0, 0.2), (0.2, 0.2), (0.2, 1.1), (0, 1.1)], "b"),
                 self.pane(0, 1.2, 0.1, "ga"), line((0.1, 0.2), (0.1, 1.1), pid="gb")]
        got = sorted((round(e.angle % 180), round(e.width, 2)) for e in self.windows(prims))
        assert got == [(0, 1.2), (90, 0.9)]


class TestOutlinesThatCollide:
    def band(self, centre, width, kind, y=0.0):
        return O.Evidence(id="e%s%s" % (kind, centre), centre=(centre, y), angle=0.0,
                          width=width, band=0.2, kind=kind, confidence=0.8,
                          source="band:%s" % kind)

    def test_a_door_and_a_window_that_each_reach_past_the_other_are_two(self):
        assert not O._same_opening(self.band(0.5, 1.0, "door"), self.band(1.05, 1.0, "window"))

    def test_a_door_drawn_twice_or_glazed_within_its_frame_is_one(self):
        assert O._same_opening(self.band(0.5, 1.0, "door"), self.band(1.05, 1.0, "door"))
        assert O._same_opening(self.band(0.5, 1.0, "door"), self.band(0.55, 0.9, "window"))


# ---------------------------------------------------------------------------
# Glazed fronts
# ---------------------------------------------------------------------------

class TestCoupledRuns:
    def span(self, x, width, y=0.0, angle=0.0, tag="a"):
        return ((x, y), angle, width, 0.2, [tag])

    def test_openings_end_to_end_are_offered_as_one_span(self):
        run = O._coupled_runs([self.span(0.5, 1.0, tag="a"), self.span(1.53, 1.0, tag="b")])
        assert len(run) == 1
        (centre, _angle, width, _t, ids) = run[0]
        assert centre[0] == pytest.approx(1.015) and width == pytest.approx(2.03)
        assert ids == ["a", "b"]

    @pytest.mark.parametrize("other", [
        dict(x=1.8, width=1.0), dict(x=1.5, width=1.0, y=0.6),
        dict(x=1.5, width=1.0, angle=90.0)])
    def test_openings_a_pier_apart_or_out_of_line_are_not(self, other):
        assert O._coupled_runs([self.span(0.5, 1.0), self.span(tag="b", **other)]) == []

    def test_a_front_of_door_and_window_across_a_passage(self, tmp_path):
        s = Sheet(SHELL + [(0, 2.0, 8, 2.2), (0, 4.2, 8, 4.4)])
        s.rect(4.0, 2.2, 4.2, 3.2, "A-DOOR")
        s.swing((4.1, 2.2), 90, 180, 1.0, "A-DOOR")
        s.rect(4.0, 3.2, 4.2, 4.2, "A-GLAZ")
        s.line((4.1, 3.2), (4.1, 4.2), "A-GLAZ")
        d = s.read(tmp_path)
        assert len(found(d, "door", 4.1, 2.7)) == 1
        assert len(found(d, "window", 4.1, 3.7)) == 1


# ---------------------------------------------------------------------------
# A wall drawn cut, with a line across the cut
# ---------------------------------------------------------------------------

class TestThresholds:
    def wall_faces(self, ends=True):
        rows = [((0, 0.1), (2, 0.1)), ((3, 0.1), (5, 0.1)), ((0, -0.1), (5, -0.1))]
        if ends:
            rows += [((2, -0.1), (2, 0.1)), ((3, -0.1), (3, 0.1))]
        return W.build_faces([line(a, b, C.WALL, "f%d" % i, "A-WALL")
                              for i, (a, b) in enumerate(rows)])

    def test_a_wall_ended_at_both_jambs_is_open_despite_the_line(self):
        w = Wall(id="w", start=(0.0, 0.0), end=(5.0, 0.0), thickness=0.2)
        assert O.wall_gap(w, 2.0, 3.0, self.wall_faces()) is True

    def test_a_recess_in_one_face_is_not_an_opening(self):
        w = Wall(id="w", start=(0.0, 0.0), end=(5.0, 0.0), thickness=0.2)
        assert O.wall_gap(w, 2.0, 3.0, self.wall_faces(ends=False)) is False


class TestNarrowPairs:
    def pair(self, gap, role, layer):
        """A wall cut square through, a frame mark at each side of the cut."""
        def ln(a, b, tag):
            return line(a, b, C.WALL, tag, "A-WALL")

        def mark(x, tag):
            return line(None, None, role, tag, layer, True,
                        [(x, -0.1), (x + 0.03, -0.1), (x + 0.03, 0.1), (x, 0.1)])
        prims = [ln((0, y), (2, y), "l%s" % y) for y in (-0.1, 0.1)] + \
            [ln((2 + gap, y), (4, y), "r%s" % y) for y in (-0.1, 0.1)] + \
            [ln((x, -0.1), (x, 0.1), "e%s" % x) for x in (2, 2 + gap)] + \
            [mark(2.0, "m1"), mark(2 + gap - 0.03, "m2")]
        return O._jamb_evidence(CadDrawing(prims=prims))

    def test_a_cupboard_door_may_be_narrower_than_a_window_may(self):
        assert len(self.pair(0.48, C.DOOR, "A-DOOR")) == 1
        assert self.pair(0.48, C.WINDOW, "A-GLAZ") == []      # a mullion
        assert len(self.pair(0.6, C.WINDOW, "A-GLAZ")) == 1

    def test_nothing_narrower_than_a_door_is_one(self):
        assert self.pair(0.4, C.DOOR, "A-DOOR") == []


# ---------------------------------------------------------------------------
# Two openings asking for one place
# ---------------------------------------------------------------------------

class TestSharedPlaces:
    def symbol(self, x, y, width=0.9, tag="a"):
        """A door lying along x at ``y``, hinged at its left end."""
        hinge, shut = (x - width / 2, y), (x + width / 2, y)
        half = width * math.sqrt(0.5)
        return O.Evidence(id="e" + tag, centre=(x, y), angle=0.0, width=width, band=0.12,
                          kind="door", confidence=0.85, source="symbol", source_ids=[tag],
                          swings=(O.Swing(tag, hinge, shut, (hinge[0] + half, y + half),
                                          width, 90.0, C.DOOR),))

    def wall(self, name, y):
        return Wall(id=name, start=(0.0, y), end=(5.0, y), thickness=0.1)

    def test_a_door_through_a_cavity_wall_opens_both_walls(self):
        ev = [self.symbol(2.0, 0.02, tag="a"), self.symbol(2.0, 0.14, tag="b")]
        out = O.assign(ev, [self.wall("inner", 0.0), self.wall("outer", 0.24)], CadDrawing())
        assert sorted(o.wall_id for o in out) == ["inner", "outer"]

    def test_a_door_drawn_twice_in_place_opens_one(self):
        ev = [self.symbol(2.0, 0.02, tag="a"), self.symbol(2.0, 0.03, tag="b")]
        out = O.assign(ev, [self.wall("inner", 0.0), self.wall("outer", 0.24)], CadDrawing())
        assert [o.wall_id for o in out] == ["inner"]

    def test_neighbours_sharing_a_post_are_both_kept(self):
        ev = [self.symbol(1.0, 0.0, tag="a"), self.symbol(1.82, 0.0, tag="b")]
        out = O.assign(ev, [self.wall("w", 0.0)], CadDrawing())
        assert len(out) == 2
        lo, hi = sorted(out, key=lambda o: o.offset)
        assert lo.offset + lo.width / 2 <= hi.offset - hi.width / 2 + 1e-6

    def test_one_place_claimed_twice_is_one_door(self):
        ev = [self.symbol(1.0, 0.0, tag="a"), self.symbol(1.5, 0.0, tag="b")]
        assert len(O.assign(ev, [self.wall("w", 0.0)], CadDrawing())) == 1


class TestDoorsDrawnBesideTheirHole:
    """The symbol stands off the wall; the hole in the wall is where it goes."""

    def house(self, tmp_path, x0, width=0.9, stand=0.2):
        s = Sheet(SHELL + [(0, 3.0, 8, 3.2)], holes=[(3.0, 3.0, 3.9, 3.2)])
        s.swing((x0, 3.2 + stand), 0, 90, width, "A-DOOR")
        return s.read(tmp_path)

    def test_a_symbol_that_begins_and_ends_with_the_hole_names_it(self, tmp_path):
        d = self.house(tmp_path, 3.0)
        doors = found(d, "door", 3.45, 3.1)
        assert len(doors) == 1 and len(doors[0].leaves) == 1
        assert doors[0].evidence.startswith("gap") or doors[0].evidence.startswith("wall-gap")
        assert not found(d, "unknown_opening", 3.45, 3.1)

    @pytest.mark.parametrize("x0,width,stand", [(3.3, 0.9, 0.2), (3.0, 0.7, 0.2), (3.0, 0.9, 1.0)])
    def test_one_that_does_not_leaves_it_unknown(self, tmp_path, x0, width, stand):
        d = self.house(tmp_path, x0, width, stand)
        assert not found(d, "door", 3.45, 3.1, 0.6)
        assert found(d, "unknown_opening", 3.45, 3.1)


# ---------------------------------------------------------------------------
# Open-plan space named in several places
# ---------------------------------------------------------------------------

class TestOneNameOneRoom:
    def split(self, space, *names):
        from modules.recon.read import Label
        from modules.recon.topology import _split_open_plan
        labels = [Label(id="t%d" % i, text=t, point=p, height=0.2, role=C.ROOM_LABEL,
                        layer="ROOM-NAMES")
                  for i, (t, p) in enumerate(names)]
        return _split_open_plan(space, labels)

    #: Two bays off one hall, with a wall between them.
    SPACE = box(0, 0, 8, 6).difference(box(3.9, 2, 4.1, 6))

    def test_a_name_does_not_claim_floor_behind_a_wall(self):
        """The kitchen's cell reached round the wall's end into the next bay,
        which came back as a second kitchen."""
        pieces = self.split(self.SPACE, ("KITCHEN", (3.0, 5.0)), ("HALL", (7.0, 1.0)))
        assert sorted(t.text for _p, t in pieces) == ["HALL", "KITCHEN"]
        assert sum(p.area for p, _t in pieces) == pytest.approx(self.SPACE.area, rel=1e-3)

    def test_two_rooms_of_one_name_stay_two(self):
        pieces = self.split(self.SPACE, ("BEDROOM", (2.0, 4.0)), ("BEDROOM", (6.0, 4.0)))
        assert [t.text for _p, t in pieces] == ["BEDROOM", "BEDROOM"]


# ---------------------------------------------------------------------------
# A native drawing
# ---------------------------------------------------------------------------

def test_no_door_between_two_leaves_standing_back_to_back():
    """Bedroom doors either side of a partition both stand open against it.

    Their leaves were read together as one door in that partition, which then
    carried it across the hall and cut the hall in two.
    """
    d = reconstruct(os.path.join(os.path.dirname(__file__), "fixtures", "plans",
                                 "residential_us.dxf"), strict=False)
    assert not [o for o in d.openings if math.dist(o.position, (4.32, 8.36)) < 0.3]
