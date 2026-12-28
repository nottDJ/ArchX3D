"""
Balconies: outdoors, walked on, and closed by something lower than a wall.

A flat of 8 x 6 m over two rooms has a balcony of 3.0 x 1.4 m in the clear
before its living room. Round it goes a railing or a parapet, drawn in the ways
offices draw one, and it has to be there, outdoors and never walled to the ceiling.
"""
from __future__ import annotations

import ezdxf
import pytest
from shapely.geometry import box
from shapely.ops import unary_union

from modules.recon.pipeline import reconstruct


def flat(tmp_path, *, layer, thick=0.1, name="BALCONY", closed=True):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 6
    msp = doc.modelspace()
    mass = box(0, 0, 8, 6).difference(unary_union([box(.2, .2, 4.4, 5.8), box(4.5, .2, 7.8, 5.8)]))
    mass = mass.difference(unary_union([box(1.5, -.1, 3.3, .3), box(4.3, 3, 4.6, 3.9),
                                        box(5.5, 5.7, 7, 6.1), box(-.1, 4, .3, 5)]))
    for part in mass.geoms:
        ring = list(part.exterior.coords)
        for a, b in zip(ring, ring[1:]):
            msp.add_line(a, b, dxfattribs={"layer": "WALL"})
    for y in (0, .1, .2):
        msp.add_line((1.5, y), (3.3, y), dxfattribs={"layer": "WINDOW"})
    for y in (5.8, 5.9, 6):
        msp.add_line((5.5, y), (7, y), dxfattribs={"layer": "WINDOW"})
    for x0, x1, y in ((1, 4, -1.4),) + (((1 - thick, 4 + thick, -1.4 - thick),) if thick else ()):
        end = 0 if closed else -1.0
        msp.add_lwpolyline([(x0, 0), (x0, y), (x1, y), (x1, end)], dxfattribs={"layer": layer})
    for text, at in (("LIVING ROOM", (2.3, 3)), ("BED ROOM", (6.1, 3)), (name, (2.5, -.7))):
        msp.add_text(text, height=.2, dxfattribs={"layer": "TEXT"}).set_placement(at)
    path = tmp_path / "s.dxf"
    doc.saveas(path)
    d = reconstruct(str(path))
    return d, d.buildings[0].levels[0]


@pytest.mark.parametrize("layer", ["RAILING", "PARAPET", "A-BALC"])
@pytest.mark.parametrize("thick", [0.0, 0.1])
def test_a_balcony_is_read_from_its_railing(tmp_path, layer, thick):
    _d, level = flat(tmp_path, layer=layer, thick=thick)
    outside = [r for r in level.rooms if r.is_exterior]
    assert [(r.label, r.room_type) for r in outside] == [("BALCONY", "balcony")]
    # The railing stands on the slab, so the slab runs to its outer line.
    assert outside[0].area == pytest.approx((3 + 2 * thick) * (1.4 + thick), abs=0.02)
    assert sorted(round(r.area, 1) for r in level.rooms if not r.is_exterior) == [18.5, 23.5]
    assert all(w.height is None or w.height > 2.0 for w in level.walls)


def test_a_balcony_with_nothing_round_it_is_not_made_up(tmp_path):
    _d, level = flat(tmp_path, layer="RAILING", closed=False)
    assert not [r for r in level.rooms if r.is_exterior]


def test_a_parapet_drawn_as_wall_is_a_parapet(tmp_path):
    d, level = flat(tmp_path, layer="WALL", thick=0.115)
    low = [w for w in level.walls if w.height is not None and w.height < 2.0]
    assert sorted(round(w.length, 1) for w in low) == [1.6, 1.6, 3.1]
    assert {w.height for w in low} == {1.0}
    assert not any(w.opening_ids for w in low)
    assert sum("parapet" in w for w in d.warnings) == 1


def test_an_indoor_room_there_keeps_its_walls(tmp_path):
    _d, level = flat(tmp_path, layer="WALL", thick=0.115, name="STORE ROOM")
    assert len(level.rooms) == 3
    assert not [w for w in level.walls if w.height is not None and w.height < 2.0]
