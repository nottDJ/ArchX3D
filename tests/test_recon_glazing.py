"""Windows and doors on layers that say nothing.

A window is recognised by the glass standing in the thickness of a wall, and a
door by the break in a wall its swing closes. Each is tested on the ways it is
drawn, and on the things that look most like it and are not: a threshold, a
sliding door, a cavity, a stair, a shelf, a column, a step in the wall.
"""

from __future__ import annotations

import math
import os

import pytest

from modules.recon.pipeline import reconstruct
from test_recon_recall import SHELL, T, Sheet, found

HERE = os.path.dirname(os.path.abspath(__file__))
VARIETY = os.path.join(HERE, "fixtures", "variety")

#: The house in one wall layer called "0", with a hole in its south wall.
HOLE = (3.0, 0.0, 4.6, T)


class Plain(Sheet):
    """The same small house with every line on layer 0."""

    def outline(self, pts, layer):
        super().outline(pts, "0")

    def across(self, *offsets, x0=3.0, x1=4.6, layer="0"):
        for y in offsets:
            self.line((x0, y), (x1, y), layer)


def windows(d):
    return [(round(o.position[0] + d.origin_offset[0], 2),
             round(o.position[1] + d.origin_offset[1], 2), round(o.width, 2))
            for k, _x, _y, o in d.at if k == "window"]


ONE = [(3.8, 0.1, 1.6)]


class TestWaysAWindowIsDrawn:
    @pytest.mark.parametrize("offsets", [
        (0.0, 0.1, T),              # sill, glass, sill
        (0.0, 0.08, 0.12, T),       # sill, two panes, sill
        (0.08, 0.12),               # the panes alone
        (0.05, 0.1, 0.15),          # a frame and its pane
        (0.0, 0.1),                 # an outside sill and the glass
    ], ids=["three lines", "four lines", "two panes", "frame", "one sill"])
    def test_lines_from_jamb_to_jamb(self, tmp_path, offsets):
        s = Plain(SHELL, holes=[HOLE])
        s.across(*offsets)
        d = s.read(tmp_path)
        assert windows(d) == ONE
        assert {round(w.thickness, 3) for l in d.buildings[0].levels for w in l.walls} == {T}

    def test_a_frame_standing_off_its_jambs(self, tmp_path):
        s = Plain(SHELL, holes=[HOLE])
        s.rect(3.03, 0.06, 4.57, 0.14, "0")
        s.across(0.1, x0=3.03, x1=4.57)
        assert windows(s.read(tmp_path)) == ONE

    def test_in_a_wall_whose_ends_are_not_drawn(self, tmp_path):
        """Two bare lines for a wall, which just stop at the window."""
        s = Plain([])
        s.line((0, 0), (3.0, 0), "0"), s.line((4.6, 0), (8, 0), "0")
        s.line((T, T), (3.0, T), "0"), s.line((4.6, T), (8 - T, T), "0")
        s.rect(0, 0, 0, 0, "0")
        for a, b in (((8, 0), (8, 6)), ((8, 6), (0, 6)), ((0, 6), (0, 0)),
                     ((8 - T, T), (8 - T, 6 - T)), ((8 - T, 6 - T), (T, 6 - T)),
                     ((T, 6 - T), (T, T))):
            s.line(a, b, "0")
        s.across(0.0, 0.1, T)
        assert windows(s.read(tmp_path)) == ONE

    def test_beside_a_corner(self, tmp_path):
        s = Plain(SHELL, holes=[(T, 0, 1.8, T)])
        s.across(0.0, 0.1, T, x0=T, x1=1.8)
        assert windows(s.read(tmp_path)) == [(1.0, 0.1, 1.6)]

    def test_three_coupled_at_posts(self, tmp_path):
        s = Plain(SHELL, holes=[(2.0, 0, 3.0, T), (3.1, 0, 4.1, T), (4.2, 0, 5.2, T)])
        for x in (2.0, 3.1, 4.2):
            s.across(0.0, 0.1, T, x0=x, x1=x + 1.0)
        assert sorted(windows(s.read(tmp_path))) == [(2.5, 0.1, 1.0), (3.6, 0.1, 1.0),
                                                     (4.7, 0.1, 1.0)]

    def test_left_on_the_wall_layer(self, tmp_path):
        s = Sheet(SHELL, holes=[HOLE])
        for y in (0.0, 0.1, T):
            s.line((3.0, y), (4.6, y), "A-WALL")
        assert windows(s.read(tmp_path)) == ONE

    def test_the_guess_is_said(self, tmp_path):
        s = Plain(SHELL, holes=[HOLE])
        s.across(0.0, 0.1, T)
        assert any("recognised by the glazing" in w for w in s.read(tmp_path).warnings)


class TestThingsThatAreNotWindows:
    def test_a_threshold(self, tmp_path):
        s = Plain(SHELL, holes=[HOLE])
        s.across(0.0, T)
        assert windows(s.read(tmp_path)) == []

    def test_a_single_line(self, tmp_path):
        s = Plain(SHELL, holes=[HOLE])
        s.across(0.1)
        assert windows(s.read(tmp_path)) == []

    def test_a_door_with_a_threshold_and_a_track(self, tmp_path):
        s = Plain(SHELL, holes=[(3.0, 0, 3.9, T)])
        s.across(0.0, 0.1, T, x1=3.9)
        s.swing((3.0, T), 0, 90, 0.9, "0")
        d = s.read(tmp_path)
        assert windows(d) == [] and len(found(d, "door", 3.45, 0.1)) == 1

    def test_the_lines_of_a_cavity_in_every_stretch_of_the_wall(self, tmp_path):
        """Piers between two doorways, each closed at its ends, lined alike."""
        s = Plain(SHELL, holes=[(2.0, 0, 2.9, T), (5.0, 0, 5.9, T)])
        for x0, x1 in ((T, 2.0), (2.9, 5.0), (5.9, 8 - T)):
            s.across(0.08, 0.12, x0=x0, x1=x1)
        assert windows(s.read(tmp_path)) == []

    def test_stairs_between_two_walls(self, tmp_path):
        s = Plain(SHELL + [(3.0, 0, 3.2, 3.0), (4.2, 0, 4.4, 3.0)])
        for i in range(8):
            s.across(0.6 + 0.28 * i, x0=3.2, x1=4.2)
        assert windows(s.read(tmp_path)) == []

    def test_shelves_in_a_recess(self, tmp_path):
        s = Plain(SHELL + [(0, 2.8, 8, 3.2)], holes=[(3.0, 3.0, 4.2, 3.2)])
        s.across(3.1, x0=3.0, x1=4.2)
        assert windows(s.read(tmp_path)) == []

    def test_a_column_cast_in_the_wall(self, tmp_path):
        s = Plain(SHELL, holes=[(3.0, 0, 3.45, T)])
        s.rect(3.0, 0, 3.45, T, "0")
        s.across(0.1, x1=3.45)
        s.line((3.225, 0), (3.225, T), "0")
        assert windows(s.read(tmp_path)) == []

    def test_a_beam_crossed_out(self, tmp_path):
        s = Plain(SHELL, holes=[HOLE])
        s.rect(3.0, 0, 4.6, T, "0")
        s.line((3.0, 0), (4.6, T), "0"), s.line((3.0, T), (4.6, 0), "0")
        s.across(0.1)
        assert windows(s.read(tmp_path)) == []

    def test_a_stretch_where_the_wall_gets_thinner(self, tmp_path):
        s = Plain([])
        s.outline([(0, 0), (3.0, 0), (3.0, 0.04), (4.0, 0.04), (4.0, 0), (8, 0), (8, 6), (0, 6)], "0")
        s.outline([(0.3, 0.3), (3.0, 0.3), (3.0, 0.26), (4.0, 0.26), (4.0, 0.3), (7.7, 0.3),
                   (7.7, 5.7), (0.3, 5.7)], "0")
        assert windows(s.read(tmp_path)) == []

    def test_a_lining_on_a_drawing_that_names_its_windows(self, tmp_path):
        s = Sheet(SHELL, holes=[(1.0, 0, 2.0, T), (5.0, 0, 6.0, T), (1.0, 6 - T, 2.0, 6), HOLE])
        for x0, y0 in ((1.0, 0), (5.0, 0), (1.0, 6 - T)):
            s.rect(x0, y0, x0 + 1.0, y0 + T, "A-GLAZ")
            s.line((x0, y0 + 0.1), (x0 + 1.0, y0 + 0.1), "A-GLAZ")
        s.rect(3.0, 0, 4.6, T, "A-WALL")
        s.line((3.0, 0.15), (4.6, 0.15), "LINING")
        assert len(windows(s.read(tmp_path))) == 3


class TestUnnamedDoors:
    def test_a_bare_swing_across_a_break(self, tmp_path):
        s = Plain(SHELL, holes=[(3.0, 0, 3.9, T)])
        s.msp.add_arc((3.0, T), 0.9, 0, 90, dxfattribs={"layer": "0"})
        d = s.read(tmp_path)
        assert [(k, round(o.width, 2)) for k, _x, _y, o in d.at] == [("door", 0.9)]

    def test_a_header_drawn_over_the_doorway_does_not_brick_it_up(self, tmp_path):
        s = Plain(SHELL, holes=[(3.0, 0, 3.9, T)])
        s.rect(3.0, 0, 3.9, T, "0")
        s.msp.add_arc((3.0, 0.1), 0.9, 0, 90, dxfattribs={"layer": "0"})
        d = s.read(tmp_path)
        assert [(k, o.gap_confirmed) for k, _x, _y, o in d.at] == [("door", True)]

    def test_a_quarter_circle_in_the_room_is_not_a_door(self, tmp_path):
        s = Plain(SHELL)
        s.msp.add_arc((T, T), 1.0, 0, 90, dxfattribs={"layer": "0"})      # a corner bath
        s.msp.add_arc((4.0, 3.0), 0.9, 0, 90, dxfattribs={"layer": "0"})
        assert s.read(tmp_path).at == []

    def test_a_door_hung_clear_of_a_wide_break_opens_the_wall_behind_it(self, tmp_path):
        """Three doors side by side before the piers, 3.7 m of wall left open."""
        s = Sheet(SHELL, holes=[(2.0, 0, 5.7, T)])
        for x in (2.0, 3.25, 4.5):
            s.swing((x, -0.15), 0, 90, 1.2, "A-DOOR")
        d = s.read(tmp_path)
        doors = [(k, round(x, 2), round(o.width, 2)) for k, x, _y, o in d.at if o.kind == "door"]
        assert sorted(doors) == [("probable_door", x, 1.2) for x in (2.6, 3.85, 5.1)]


@pytest.mark.parametrize("name", ["02_all_layer0", "03_meaningless_layers"])
def test_the_flat_is_the_same_with_and_without_layer_names(name):
    def openings(n):
        d = reconstruct(os.path.join(VARIETY, n + ".dxf"))
        return sorted((o.kind, *(round(v, 2) for v in o.position), round(o.width, 2))
                      for o in d.openings)
    assert openings(name) == openings("01_plain_mm")
