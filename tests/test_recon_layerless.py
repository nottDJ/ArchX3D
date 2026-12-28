"""
Everything on layer 0: the drawing handed from one office to the next.

With no layer to say what is wall, the sheet's border, the column grid, loose
furniture and unnamed blocks are all line work like the walls. Each used to be
built. The same small house is drawn here with each of them, and has to come out
as the house: 9.23 x 6.23 m, three rooms, two doors and three windows.
"""
from __future__ import annotations

import math

import ezdxf
import pytest
from shapely.geometry import box
from shapely.ops import unary_union

from modules.recon.pipeline import reconstruct

ROOMS = {"HALL": 24.4, "KITCHEN": 10.7, "BED ROOM": 14.3}


def house(msp, x=0.0, y=0.0, *, title="GROUND FLOOR PLAN"):
    """Outside walls 230 and partitions 115 mm, centred on their lines."""
    def wall(x0, y0, x1, y1, t):
        return box(x0 - t / 2, y0 - t / 2, x1 + t / 2, y1 + t / 2)
    mass = unary_union([wall(0, 0, 9, 0, .23), wall(0, 6, 9, 6, .23), wall(0, 0, 0, 6, .23),
                        wall(9, 0, 9, 6, .23), wall(4.4, 0, 4.4, 6, .115), wall(4.4, 2.6, 9, 2.6, .115)])
    cuts = [box(.5, -.2, 1.5, .2), box(4.3, 3.6, 4.5, 4.5), box(2.2, -.2, 3.7, .2),
            box(6, -.2, 7.2, .2), box(6, 5.8, 7.5, 6.2)]
    for part in mass.difference(unary_union(cuts)).geoms:
        for ring in [part.exterior, *part.interiors]:
            pts = [(x + a, y + b) for a, b in ring.coords]
            for p, q in zip(pts, pts[1:]):
                msp.add_line(p, q)
    for x0, x1, at in ((2.2, 3.7, 0.0), (6, 7.2, 0.0), (6, 7.5, 6.0)):
        for d in (-.115, 0, .115):
            msp.add_line((x + x0, y + at + d), (x + x1, y + at + d))
    msp.add_line((x + .5, y + .115), (x + .5, y + 1.115))
    msp.add_arc((x + .5, y + .115), 1.0, 0, 90)
    msp.add_line((x + 4.4575, y + 3.6), (x + 5.3575, y + 3.6))
    msp.add_arc((x + 4.4575, y + 3.6), 0.9, 0, 90)
    for name, at in (("HALL", (2, 3)), ("KITCHEN", (6.6, 1.3)), ("BED ROOM", (6.6, 4.8))):
        msp.add_text(name, height=.2).set_placement((x + at[0], y + at[1]))
    msp.add_text(title, height=.35).set_placement((x + 3, y - 2))


def new():
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 6
    return doc, doc.modelspace()


def rect(space, x0, y0, x1, y1):
    space.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True)


def border(msp, x0, y0, x1, y1):
    rect(msp, x0, y0, x1, y1)
    rect(msp, x0 + .3, y0 + .3, x1 - .3, y1 - .3)
    rect(msp, x1 - 6.3, y0 + .3, x1 - .3, y0 + 3.3)      # the title block
    for k in (1, 2):
        msp.add_line((x1 - 6.3, y0 + .3 + k), (x1 - .3, y0 + .3 + k))


def grid(msp):
    for x in (0, 4.4, 9):
        msp.add_line((x, -1), (x, 8))
        msp.add_circle((x, 8.3), .3)
    for y in (0, 2.6, 6):
        msp.add_line((-1, y), (10, y))
        msp.add_circle((-1.3, y), .3)


def table(space, x=0.0, y=0.0):
    rect(space, x - .75, y - .45, x + .75, y + .45)
    for a in (-.45, .45):
        for b in (-.7, .7):
            rect(space, x + a - .2, y + b - .2, x + a + .2, y + b + .2)


def bed(space, x, y):
    rect(space, x - .8, y - 1, x + .8, y + 1)
    rect(space, x - .7, y + .6, x - .1, y + .95)
    rect(space, x + .1, y + .6, x + .7, y + .95)
    rect(space, x - 1.3, y + .5, x - .85, y + .95)


def build(tmp_path, doc, **kw):
    path = tmp_path / "s.dxf"
    doc.saveas(path)
    return reconstruct(str(path), **kw)


def is_the_house(level):
    got = {r.label: r.area for r in level.rooms}
    assert set(got) == set(ROOMS)
    for name, area in ROOMS.items():
        assert got[name] == pytest.approx(area, abs=0.2), name
    x = [v for w in level.walls for v in (w.start[0], w.end[0])]
    y = [v for w in level.walls for v in (w.start[1], w.end[1])]
    assert (max(x) - min(x), max(y) - min(y)) == pytest.approx((9.0, 6.0), abs=0.24)
    assert sum(o.kind == "door" for o in level.openings) == 2
    assert sum(o.kind == "window" for o in level.openings) == 3
    assert len(level.openings) == 5
    assert max(w.thickness for w in level.walls) == pytest.approx(0.23, abs=0.005)


def test_the_house_alone(tmp_path):
    doc, msp = new()
    house(msp)
    is_the_house(build(tmp_path, doc).buildings[0].levels[0])


def test_the_border_of_the_sheet_is_no_wall(tmp_path):
    """Two floors in one border were one building with a wall round it."""
    doc, msp = new()
    house(msp)
    house(msp, y=-14, title="FIRST FLOOR PLAN")
    border(msp, -5, -19, 18, 10)
    d = build(tmp_path, doc)
    assert [[l.name for l in b.levels] for b in d.buildings] == [["Ground floor", "First floor"]]
    for level in d.buildings[0].levels:
        is_the_house(level)


def test_a_grid_is_known_by_its_circles(tmp_path):
    """It cut the rooms up and hid the windows whose glass it lies along."""
    doc, msp = new()
    house(msp)
    grid(msp)
    is_the_house(build(tmp_path, doc).buildings[0].levels[0])


@pytest.mark.parametrize("turn", [0, 90])
def test_an_unnamed_block_in_a_room_is_no_wall(tmp_path, turn):
    doc, msp = new()
    house(msp)
    table(doc.blocks.new("DT-6"))
    msp.add_blockref("DT-6", (2.2, 4.4), dxfattribs={"rotation": turn})
    is_the_house(build(tmp_path, doc).buildings[0].levels[0])


def test_loose_furniture_is_no_wall(tmp_path):
    doc, msp = new()
    house(msp)
    table(msp, 2.2, 4.4)
    bed(msp, 7.4, 4.7)          # its name is written across it
    grid(msp)
    border(msp, -5, -6, 18, 12)
    is_the_house(build(tmp_path, doc).buildings[0].levels[0])


def test_a_shaft_drawn_as_a_rectangle_stays_a_shaft(tmp_path):
    """The size of a bed, but with a wall round it."""
    doc, msp = new()
    house(msp)
    rect(msp, 1, 6.115, 3.3, 8.23)
    rect(msp, 1.23, 6.115, 3.07, 8.0)
    level = build(tmp_path, doc).buildings[0].levels[0]
    assert max(max(w.start[1], w.end[1]) for w in level.walls) - \
        min(min(w.start[1], w.end[1]) for w in level.walls) == pytest.approx(8.115, abs=0.05)


def test_guessed_walls_are_put_to_the_user(tmp_path):
    """Single lines on layer 0: a wall and a worktop look the same."""
    doc, msp = new()
    rect(msp, 0, 0, 9, 6)
    msp.add_line((4.4, 0), (4.4, 6))
    msp.add_line((4.4, 2.6), (9, 2.6))
    for name, at in (("HALL", (2, 3)), ("KITCHEN", (6.6, 1.3)), ("BED ROOM", (6.6, 4.8))):
        msp.add_text(name, height=.2).set_placement(at)
    d = build(tmp_path, doc, strict=False)
    assert len(d.buildings[0].levels[0].rooms) == 3
    assert [r["code"] for r in d.review].count("WALLS_GUESSED") == 1
    assert math.isclose(sum(r.area for r in d.buildings[0].levels[0].rooms), 48.6, abs_tol=3)
