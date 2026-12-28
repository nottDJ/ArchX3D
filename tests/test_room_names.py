"""Room names from anywhere, and what must not be taken for one."""
import pytest

from modules.cad.text import room_type_from_label
from modules.recon import topology as T
from tests.test_recon_rooms import box_walls, drawing_with, wall


@pytest.mark.parametrize("text, broad, exact", [
    ("MBR", "bedroom", "master_bedroom"), ("BED-1", "bedroom", "bedroom"),
    ("M.BED ROOM", "bedroom", "master_bedroom"), ("SERVANT ROOM", "bedroom", "bedroom"),
    ("DRG. ROOM", "living", "living_room"), ("LIVING/DINING", "living", "living_room"),
    ("SITOUT", "balcony", "balcony"), ("GARDEN", "balcony", "balcony"),
    ("WASH", "utility", "utility"), ("LOBBY", "circulation", "hallway"),
    ("DORMITORIO 1", "bedroom", "bedroom"), ("BAÑO", "bathroom", "bathroom"),
    ("SALA DE JANTAR", "dining", "dining_room"), ("SALA", "living", "living_room"),
    ("GÄSTEZIMMER", "bedroom", "bedroom"), ("KÜCHE", "kitchen", "kitchen"),
    ("SÉJOUR", "living", "living_room"), ("YATAK ODASI", "bedroom", "bedroom"),
    ("СПАЛЬНЯ", "bedroom", "bedroom"), ("主卧", "bedroom", "master_bedroom"),
    ("厨房", "kitchen", "kitchen"), ("LDK", "living", "living_room"),
    ("غرفة نوم", "bedroom", "bedroom"),
])
def test_a_name_is_understood(text, broad, exact):
    assert T.room_type_of(text)[0] == broad
    assert room_type_from_label(text)[0] == exact


@pytest.mark.parametrize("text", [
    "RESIDENCE", "DRAWING NO 4", "WASH BASIN", "SALA DE MAQUINAS", "CUARTO DE MAQUINAS",
    "CH 2400", "2 GANG SWITCH", "R.C.C. SLAB", "SCALE 1:100", "NORTH", "BADGE",
    "FINISHED FLOOR LEVEL", "ALL DIMENSIONS ARE IN MM"])
def test_a_note_is_not_a_room(text):
    assert T.room_type_of(text) == ("unknown", 0.0)
    assert room_type_from_label(text)[0] == ""


def _home(width, *names):
    """Three rooms in a row, the first ``width`` metres wide."""
    walls = box_walls(width + 8.0, 6.0) + [
        wall(5, (width, 0), (width, 6), 0.1), wall(6, (width + 4, 0), (width + 4, 6), 0.1)]
    at = (width / 2.0, width + 2.0, width + 6.0)
    rooms = T.extract(walls, drawing_with([(n, (x, 3.0)) for n, x in zip(names, at)])).rooms
    return {r.label: r.room_type for r in rooms}


def test_a_large_hall_is_the_living_room_where_there_is_no_other():
    assert _home(4.0, "HALL", "BED-1", "KITCHEN")["HALL"] == "living"


def test_a_hall_stays_a_hall_beside_a_living_room_or_when_narrow():
    assert _home(4.0, "HALL", "LIVING", "KITCHEN")["HALL"] == "circulation"
    assert _home(2.0, "HALL", "BED-1", "KITCHEN")["HALL"] == "circulation"
    assert _home(4.0, "HALL", "OFFICE", "STORE")["HALL"] == "circulation"


def test_the_furnisher_is_told_of_the_living_hall_too(tmp_path):
    """The furniture follows the semantic document, which reads the text itself."""
    import os
    from modules.recon.pipeline import reconstruct
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "make_variety.py")
    with open(path, encoding="utf-8") as fh:
        space = {"__file__": path}
        exec(compile(fh.read().split("\nexp={}")[0], path, "exec"), space)
    doc, msp = space["new"]()
    space["flat"](msp, names=[("MBR", 2, 2.2), ("BED-1", 6, 2.2), ("KITCHEN", 10, 2.2),
                              ("HALL", 3, 6.8), ("SITOUT", 9, 6.8)])
    out = str(tmp_path / "hall.dxf")
    doc.saveas(out)
    texts = {t["text"]: t["room_type"] for t in reconstruct(out).semantic_document["texts"]}
    assert texts == {"MBR": "master_bedroom", "BED-1": "bedroom", "KITCHEN": "kitchen",
                     "HALL": "living_room", "SITOUT": "balcony"}


@pytest.mark.parametrize("text, named", [
    ("LIVING/DINING", True), ("BATH/WC", True), ("KITCHEN+DINING", True),
    ("D1/W2", False), ("2X4 W/STUDS", False),
    ("GROUND FLOOR PLAN", False), ("SECTION A-A", False), ("UP TO TERRACE", False),
])
def test_what_may_name_a_room(text, named):
    assert T._is_room_name(text) is named


def test_a_room_without_a_type_keeps_its_name_beside_larger_text():
    """GYM and POOJA were lost whenever the sheet's title was lettered larger."""
    labels = [T.Label(id="t%d" % i, text=t, point=(x, 0.0), height=h, layer="TEXT")
              for i, (t, x, h) in enumerate([("GYM", 0, .18), ("POOJA", 9, .18), ("KITCHEN", 18, .18),
                                             ("PLATFORM", 27, .18), ("BLOCK ONE", 36, .35)])]
    got = T.gather_room_labels(type("Sheet", (), {"labels": labels})())
    assert [g.text for g in got] == ["GYM", "POOJA", "KITCHEN", "BLOCK ONE"]
