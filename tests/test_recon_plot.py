"""The wall round the plot, which is drawn like the house and is not part of it."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures"))
import make_shapes as M  # noqa: E402

from modules.recon.pipeline import reconstruct  # noqa: E402
from modules.recon.plot import REASON  # noqa: E402

W, H = 10, 12


def house(folder, name, sx, sy, *, gate=0.0, windows=True, note=None, shared=False, core=False,
          t=0.15):
    """A three-room house ``sx`` and ``sy`` metres inside a plot wall."""
    s = M.Shape(name)
    x0, y0 = (0 if shared else sx), sy
    s.box(x0, y0, x0 + W, y0 + H, 0.23)
    s.wall((x0, y0 + 5), (x0 + W, y0 + 5), 0.115)
    s.wall((x0 + 5, y0 + 5), (x0 + 5, y0 + H), 0.115)
    s.door((x0 + 2.5, y0 + 5), 0, t=0.115), s.door((x0 + 7.5, y0 + 5), 0, t=0.115)
    s.door((x0 + 5, y0), 0, 1.0)
    if windows:
        s.window((x0 + 2, y0)), s.window((x0 + W, y0 + 8), 90)
    if shared:
        s.window((x0, y0 + 2), 90)
    s.name_room("LIVING", (x0 + 5, y0 + 2.5)), s.name_room("BEDROOM", (x0 + 2.5, y0 + 8.5))
    s.name_room("KITCHEN", (x0 + 7.5, y0 + 8.5))
    s.outline()
    s.solids, s.holes = [], []
    a, b = x0 + W + sx, H + 2 * sy
    if gate:
        s.wall((0, 0), (a / 2 - gate / 2, 0), t), s.wall((a / 2 + gate / 2, 0), (a, 0), t)
        s.wall((a, 0), (a, b), t), s.wall((a, b), (0, b), t), s.wall((0, b), (0, 0), t)
    else:
        s.box(0, 0, a, b, t)
    if core:                       # windows all round the outer wall: a building
        for x in (3, 7, 11):
            s.window((x, 0)), s.window((x, b))
    s.outline()
    if note:
        s.text(note, (x0 + W + sx / 2, y0 + 3), 0.2)
    s.save(str(folder))
    return reconstruct(os.path.join(str(folder), name + ".dxf"))


@pytest.mark.parametrize("sx, sy, gate, note", [
    (1.0, 1.5, 0.0, None), (1.5, 3.0, 3.5, None), (3.0, 4.0, 0.0, "SETBACK"),
    (6.0, 8.0, 4.0, None), (4.0, 4.0, 0.0, "GARDEN")])
def test_only_the_house_is_built(tmp_path, sx, sy, gate, note):
    d = house(tmp_path, "plot", sx, sy, gate=gate, note=note)
    level, = d.levels()
    assert sorted(r.label for r in level.rooms) == ["BEDROOM", "KITCHEN", "LIVING"]
    assert len(level.walls) == 6
    size = [level.bounds_max[i] - level.bounds_min[i] for i in (0, 1)]
    assert size == pytest.approx([W + 0.23, H + 0.23], abs=0.01)
    assert sorted(o.kind for o in level.openings) == ["door"] * 3 + ["window"] * 2
    assert [u["reason"] for u in d.unassigned] == [REASON]
    assert any("belongs to no building" in w for w in d.validation["warnings"])


def test_a_named_space_round_an_office_is_a_room(tmp_path):
    d = house(tmp_path, "warehouse", 4.0, 4.0, note="WAREHOUSE")
    assert "WAREHOUSE" in {r.label for r in d.rooms} and not d.unassigned


def test_a_ring_with_windows_of_its_own_is_the_building(tmp_path):
    d = house(tmp_path, "gallery", 4.0, 4.0, core=True)
    assert len(d.rooms) == 4 and not d.unassigned


def test_a_ring_no_window_looks_onto_stays_and_is_not_guessed_at(tmp_path):
    d = house(tmp_path, "blind", 2.0, 2.0, windows=False)
    assert len(d.rooms) == 4 and not d.unassigned


def test_a_house_built_against_its_plot_wall_on_one_side(tmp_path):
    d = house(tmp_path, "shared", 2.0, 2.0, shared=True)
    assert sorted(r.label or "" for r in d.rooms) == ["BEDROOM", "KITCHEN", "LIVING"]


@pytest.mark.parametrize("gate", [0.0, 3.0])
def test_the_house_wall_ends_with_the_house(tmp_path, gate):
    """As thick as the plot's wall and in line with it, it ran on along the plot."""
    d = house(tmp_path, "in_line", 2.0, 2.0, shared=True, gate=gate, t=0.23)
    assert sorted(r.label or "" for r in d.rooms) == ["BEDROOM", "KITCHEN", "LIVING"]
    walls = {w.id: w for w in d.walls}
    for axis, size in ((0, W), (1, H)):
        at = [q[axis] for w in d.walls for q in (w.start, w.end)]
        assert max(at) - min(at) == pytest.approx(size, abs=0.24)
    assert sum(o.kind == "window" for o in d.openings) == 3
    for o in d.openings:            # an opening is where its wall says it is
        assert walls[o.wall_id].point_at(o.offset) == pytest.approx(o.position, abs=0.002)


def test_a_real_building_loses_no_terrace_to_the_rule():
    """Its terrace and two light wells turn corners and are looked onto, too."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "uploads",
                        "20260617_102040_sba.dxf")
    d = reconstruct(path, strict=False)
    assert not [u for u in d.unassigned if u.get("kind") == "plot"]
    assert "OPEN TERRACE" in {r.label for r in d.rooms}
