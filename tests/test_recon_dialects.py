"""The same house from other programs, offices and countries.

``make_variety.py`` draws one flat in 29 styles; these are the ways of storing
a drawing that need closer looking at, each asserted on numbers: how thick the
wall came out, how wide the door, how many of what.
"""

from __future__ import annotations

import math
import os
import struct

import ezdxf
import pytest

from modules.cad import vocabulary as V
from modules.recon import classify as C
from modules.recon import read as R
from modules.recon.ir import ReconstructionError
from modules.recon.pipeline import reconstruct
from test_recon_recall import SHELL, T, Sheet, found


def saved(doc, tmp_path, name="plan.dxf", **kw):
    path = str(tmp_path / name)
    doc.saveas(path, **kw)
    return path


def new(insunits=6, version="R2010"):
    doc = ezdxf.new(version, setup=True)
    if version != "R12":
        doc.header["$INSUNITS"] = insunits
    return doc, doc.modelspace()


def thicknesses(d):
    return sorted({round(w.thickness, 3) for b in d.buildings for l in b.levels for w in l.walls})


def counts(d):
    levels = [l for b in d.buildings for l in b.levels]
    kinds = [o.kind for l in levels for o in l.openings]
    return (len(d.buildings), len(levels), sum(len(l.rooms) for l in levels),
            kinds.count("door"), kinds.count("window"))


def flat(msp, **layers):
    """The five-room flat of the variety set: 5 rooms, 5 doors, 5 windows."""
    FLAT(msp, **layers)


def _variety():
    # The generator writes its files on import; only its flat is wanted.
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "make_variety.py")
    with open(path, encoding="utf-8") as fh:
        source = fh.read().split("\nexp={}")[0]
    space = {"__file__": path}
    exec(compile(source, path, "exec"), space)
    return space["flat"]


FLAT = _variety()


# ---------------------------------------------------------------------------
# Layer names
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("language, wall, door, window, column, stair, text, dimension, furniture", [
    ("Spanish", "MUROS", "PUERTAS", "VENTANAS", "PILARES", "ESCALERA", "TEXTOS", "COTAS", "MUEBLES"),
    ("Portuguese", "PAREDES", "PORTAS", "JANELAS", "PILARES", "ESCADA", "TEXTOS", "COTAS", "MÓVEIS"),
    ("French", "Cloisons", "Portes", "Fenêtres", "POTEAUX", "Escalier", "Textes", "Cotation", "Mobilier"),
    ("Italian", "MURI", "PORTE", "FINESTRE", "PILASTRI", "SCALA", "TESTI", "QUOTE", "ARREDI"),
    ("German", "Außenwände", "Innentüren", "Fenster", "Stützen", "Treppe", "Beschriftung", "Bemaßung",
     "Möblierung"),
    ("Dutch", "binnenmuren", "deuren", "ramen", "kolommen", "trappenhuis", "tekst", "maatvoering",
     "meubilair"),
    ("Polish", "ŚCIANY", "DRZWI", "OKNA", "SŁUPY", "SCHODY", "OPISY", "WYMIARY", "MEBLE"),
    ("Turkish", "DUVARLAR", "KAPI", "PENCERE", "KOLONLAR", "MERDİVEN", "YAZI", "ÖLÇÜ", "MOBİLYA"),
    ("Russian", "Стены", "Двери", "Окна", "Колонны", "Лестница", "Текст", "Размеры", "Мебель"),
    ("Arabic", "الجدران", "أبواب", "نوافذ", "أعمدة", "درج", "نصوص", "أبعاد", "أثاث"),
    ("Hindi", "DEEWAR", "DARWAZA", "KHIDKI", "KHAMBA", "SEEDHI", None, None, None),
    ("Devanagari", "दीवार", "दरवाज़ा", "खिड़की", "खंभा", "सीढ़ी", None, None, None),
    ("Chinese", "外墙", "门", "窗户", "柱", "楼梯", "文字标注", "尺寸标注", "家具"),
    ("Japanese", "壁", "ドア", "窓", "柱", "階段", "文字", "寸法", "家具"),
    ("Korean", "벽체", "문", "창문", "기둥", "계단", "문자", "치수", "가구"),
    ("Indonesian", "DINDING", "PINTU", "JENDELA", "KOLOM", "TANGGA", "TEKS", "DIMENSI", "PERABOT"),
    ("Vietnamese", "TƯỜNG", "CỬA ĐI", "CỬA SỔ", "CỘT", "CẦU THANG", "GHI CHÚ", "KÍCH THƯỚC", "NỘI THẤT"),
])
def test_layers_named_in(language, wall, door, window, column, stair, text, dimension, furniture):
    names = [n for n in (wall, door, window, column, stair, text, dimension, furniture) if n]
    spoken = C.languages_of(names)
    want = dict(zip((wall, door, window, column, stair, text, dimension, furniture),
                    (C.WALL, C.DOOR, C.WINDOW, C.COLUMN, C.STAIR, C.ANNOTATION, C.DIMENSION,
                     C.FURNITURE)))
    for name in names:
        # With and without the affixes offices put round them.
        for dressed in (name, "A-" + name, name + "_01", "01 " + name, "xref$0$" + name):
            assert C.layer_role(dressed, spoken)[0] == want[name], (language, dressed)


@pytest.mark.parametrize("name, role", [
    ("A-WALL", C.WALL), ("WALLS_EXT", C.WALL), ("INTERIORWALLS", C.WALL),
    ("CURTAIN WALL", C.WINDOW), ("A-WALL-PATT", C.HATCH), ("A-DOOR-IDEN", C.ANNOTATION),
    ("DOORS", C.DOOR), ("OVERHEAD DOORS", C.DOOR), ("STAIRCASE", C.STAIR),
    ("DOOR & WINDOW", C.OPENING), ("WALL SECTION", C.WALL), ("SECTION", C.ANNOTATION),
    ("HANDRAIL", C.RAILING), ("S-COLS", C.COLUMN), ("COLUMN GRID", C.GRID),
])
def test_english_layers(name, role):
    assert C.layer_role(name)[0] == role


@pytest.mark.parametrize("name", [
    "P-TRAP", "SCALE", "SYSTEM", "STREET", "TEXTURE", "MOTOR", "PORTABLE", "ARCHITEKTUR",
    "FLOOR", "PLANTA BAJA", "RAM", "CAM", "TOUR", "PLAT", "FORMAT", "WANDERING", "MURAL",
    "PARENT", "COTTAGE", "MOBILE", "DATUM", "MASTER", "Layer1", "0",
])
def test_a_word_that_only_looks_like_one_says_nothing(name):
    assert C.layer_role(name)[0] == C.UNKNOWN


def test_a_word_shared_with_english_is_read_only_among_its_own():
    assert C.layer_role("TRAP")[0] == C.UNKNOWN
    assert C.layer_role("TRAP", C.languages_of(["MUREN", "DEUREN", "TRAP"]))[0] == C.STAIR
    assert C.layer_role("SCALE", C.languages_of(["MURI", "FINESTRE"]))[0] == C.STAIR
    assert C.layer_role("SCALE", C.languages_of(["MUREN"]))[0] == C.UNKNOWN


@pytest.mark.parametrize("name, concept", [
    ("COTAS PUERTAS", "dimension"), ("MUROS EN CORTE", "wall"), ("CORTE", "section"),
    ("PUERTAS Y VENTANAS", "opening"), ("门窗", "opening"), ("门窗表", "annotation"),
    ("外墙填充", "hatch"), ("玻璃幕墙", "window"), ("창호", "opening"), ("MENUISERIES", "opening"),
])
def test_names_that_say_two_things(name, concept):
    assert V.lookup(name)[0] == concept


# ---------------------------------------------------------------------------
# Kinds of line
# ---------------------------------------------------------------------------

BOX = [(0.0, 0.0), (8.0, 0.0), (8.0, 6.0), (0.0, 6.0)]


class TestMultilines:
    #: ``justification``: the line drawn is the top, the middle or the bottom of the wall.
    @pytest.mark.parametrize("just, inside", [(0, None), (1, 7.7 * 5.7), (2, None)])
    def test_a_closed_multiline_is_a_room_whatever_it_was_drawn_along(self, tmp_path, just, inside):
        doc, msp = new()
        msp.add_mline(BOX, close=True, dxfattribs={
            "layer": "MUROS", "scale_factor": 0.3, "justification": just})
        d = reconstruct(saved(doc, tmp_path))
        assert thicknesses(d) == [0.3] and counts(d)[:3] == (1, 1, 1)
        room = d.buildings[0].levels[0].rooms[0]
        if inside is None:
            # Drawn along a face: a third of a metre in or out all round.
            assert room.area == pytest.approx(7.4 * 5.4, abs=0.1) or \
                room.area == pytest.approx(8.0 * 6.0, abs=0.1)
        else:
            assert room.area == pytest.approx(inside, abs=0.1)

    def test_a_style_with_its_own_offsets(self, tmp_path):
        """Offsets of 200 and 100 at a scale of one: a 300 wall off its axis."""
        doc, msp = new(insunits=4)
        style = doc.mline_styles.new("WALL300")
        style.elements.append(200.0), style.elements.append(-100.0)
        msp.add_mline([(x * 1000, y * 1000) for x, y in BOX], close=True, dxfattribs={
            "layer": "A-WALL", "scale_factor": 1.0, "justification": 1, "style_name": "WALL300"})
        assert thicknesses(reconstruct(saved(doc, tmp_path))) == [0.3]


class TestWidePolylines:
    def test_each_wall_is_as_thick_as_its_line_is_wide(self, tmp_path):
        doc, msp = new()
        msp.add_lwpolyline(BOX, close=True, dxfattribs={"layer": "A-WALL", "const_width": 0.23})
        msp.add_lwpolyline([(4, 0), (4, 6)], dxfattribs={"layer": "A-WALL", "const_width": 0.115})
        d = reconstruct(saved(doc, tmp_path))
        assert thicknesses(d) == [0.115, 0.23] and counts(d)[2] == 2

    def test_one_polyline_that_changes_width(self, tmp_path):
        doc, msp = new()
        msp.add_lwpolyline([(*p, 0.23, 0.23) for p in BOX + BOX[:1]] + [(4, 0, 0.0, 0.0)],
                           format="xyse", dxfattribs={"layer": "A-WALL"})
        d = R.read(saved(doc, tmp_path))
        assert [p.closed for p in d.prims if p.width > 0]

    def test_a_heavy_line_is_still_a_line(self, tmp_path):
        """25 mm is how thick it prints, not a wall."""
        doc, msp = new()
        for off in (0.0, 0.2):
            msp.add_lwpolyline([(off, off), (8 - off, off), (8 - off, 6 - off), (off, 6 - off)],
                               close=True, dxfattribs={"layer": "A-WALL", "const_width": 0.025})
        assert thicknesses(reconstruct(saved(doc, tmp_path))) == [0.2]


class TestHatches:
    def test_walls_that_are_only_a_hatch_with_loose_edges(self, tmp_path):
        doc, msp = new()
        hatch = msp.add_hatch(color=8, dxfattribs={"layer": "0"})
        for off in (0.0, 0.2):
            ring = [(off, off), (8 - off, off), (8 - off, 6 - off), (off, 6 - off)]
            path = hatch.paths.add_edge_path()
            for a, b in zip(ring, ring[1:] + ring[:1]):
                path.add_line(a, b)
        for x in (3.0, 3.2):
            msp.add_line((x, 0.2), (x, 5.8), dxfattribs={"layer": "A-WALL"})
        d = R.read(saved(doc, tmp_path))
        # A room's floor would be stored the same; this is not wall-like.
        assert not [p for p in d.prims if p.dxftype == "HATCH"]
        for h in msp.query("HATCH"):
            h.dxf.layer = "MUROS"
        d = R.read(saved(doc, tmp_path))
        assert len([p for p in d.prims if p.dxftype == "HATCH" and p.role == C.WALL]) == 2


class TestCurves:
    def doorway(self):
        return Sheet(SHELL, holes=[(3.0, 0, 3.9, T)])

    def one_door(self, s, tmp_path, width=0.9):
        d = s.read(tmp_path)
        doors = found(d, "door", 3.45, 0.1)
        assert [round(o.width, 2) for o in doors] == [width]
        assert doors[0].operation == "swing"
        return doors[0]

    def quarter(self, n):
        return [(3.0 + 0.9 * math.cos(math.radians(90 * i / n)),
                 T + 0.9 * math.sin(math.radians(90 * i / n))) for i in range(n + 1)]

    def test_a_swing_drawn_as_one_polyline_with_its_leaf(self, tmp_path):
        s = self.doorway()
        s.msp.add_lwpolyline([(3.0, T, 0), (3.0, T + 0.9, -math.tan(math.radians(22.5))), (3.9, T, 0)],
                             format="xyb", dxfattribs={"layer": "A-DOOR"})
        self.one_door(s, tmp_path)

    def test_a_swing_drawn_as_short_chords(self, tmp_path):
        s = self.doorway()
        s.msp.add_lwpolyline(self.quarter(12), dxfattribs={"layer": "A-DOOR"})
        s.line((3.0, T), (3.0, T + 0.9), "A-DOOR")
        self.one_door(s, tmp_path)

    def test_a_swing_drawn_as_a_spline(self, tmp_path):
        s = self.doorway()
        s.msp.add_spline(self.quarter(8), dxfattribs={"layer": "A-DOOR"})
        s.line((3.0, T), (3.0, T + 0.9), "A-DOOR")
        self.one_door(s, tmp_path)

    @pytest.mark.parametrize("xscale, yscale", [(0.9, 0.9), (-0.9, 0.9), (0.9, 0.75), (0.9, 1.3)],
                             ids=["even", "mirrored", "squat", "tall"])
    def test_a_door_block_stretched_to_its_opening(self, tmp_path, xscale, yscale):
        s = self.doorway()
        b = s.doc.blocks.new("DR1")
        b.add_line((0, 0), (0, 1)), b.add_arc((0, 0), 1.0, 0, 90)
        s.msp.add_blockref("DR1", (3.0 if xscale > 0 else 3.9, T), dxfattribs={
            "layer": "A-DOOR", "xscale": xscale, "yscale": yscale})
        door = self.one_door(s, tmp_path)
        assert door.leaves[0]["hinge"] == ("start" if xscale > 0 else "end") or \
            door.leaves[0]["side"] in ("left", "right")

    def test_a_curved_wall_in_an_old_style_polyline(self, tmp_path):
        doc, msp = new()
        msp.add_polyline2d([(0, 0, 0), (4, 0, 1.0), (4, 4, 0)], format="xyb",
                           dxfattribs={"layer": "A-WALL"})
        d = R.read(saved(doc, tmp_path))
        assert max(x for p in d.prims for x, _y in p.points) == pytest.approx(6.0, abs=0.05)


# ---------------------------------------------------------------------------
# Blocks
# ---------------------------------------------------------------------------

class TestBlocks:
    def test_a_row_of_windows_placed_as_one_array(self, tmp_path):
        s = Sheet(SHELL, holes=[(x, 0, x + 1.0, T) for x in (1.0, 3.0, 5.0)])
        b = s.doc.blocks.new("WIN1")
        for y in (0.0, 0.1, T):
            b.add_line((0, y), (1.0, y))
        s.msp.add_blockref("WIN1", (1.0, 0), dxfattribs={
            "layer": "A-GLAZ", "column_count": 3, "column_spacing": 2.0})
        d = s.read(tmp_path)
        assert [len(found(d, "window", x, 0.1)) for x in (1.5, 3.5, 5.5)] == [1, 1, 1]

    def test_the_hidden_states_of_a_dynamic_door_are_not_drawn(self, tmp_path):
        s = Sheet(SHELL, holes=[(3.0, 0, 3.9, T)])
        b = s.doc.blocks.new("DOOR_DYN")
        b.add_line((0, 0), (0, 0.9)), b.add_arc((0, 0), 0.9, 0, 90)
        for hidden in (b.add_line((0.9, 0), (0.9, -0.9)), b.add_arc((0.9, 0), 0.9, 180, 270)):
            hidden.dxf.invisible = 1
        s.msp.add_blockref("DOOR_DYN", (3.0, T), dxfattribs={"layer": "A-DOOR"})
        d = s.read(tmp_path)
        assert len(d.openings) == 1 and len(d.openings[0].leaves) == 1

    def test_everything_in_a_frozen_insert_is_frozen(self, tmp_path):
        doc, msp = new()
        for x, layer in ((0.0, "0"), (20.0, "OLD")):
            b = doc.blocks.new("HOUSE%d" % x)
            for off in (0.0, 0.2):
                b.add_lwpolyline([(off, off), (8 - off, off), (8 - off, 6 - off), (off, 6 - off)],
                                 close=True, dxfattribs={"layer": "A-WALL"})
            msp.add_blockref("HOUSE%d" % x, (x, 0), dxfattribs={"layer": layer})
        assert counts(reconstruct(saved(doc, tmp_path)))[0] == 2
        doc.layers.add("OLD") if "OLD" not in doc.layers else None
        doc.layers.get("OLD").freeze()
        assert counts(reconstruct(saved(doc, tmp_path)))[0] == 1

    @pytest.mark.parametrize("name", ["2 BED FLAT", "KITCHEN WING", "TYPE A BATH"])
    @pytest.mark.parametrize("layers", ["named", "zero"])
    def test_a_flat_kept_as_a_block_is_not_a_bed(self, tmp_path, name, layers):
        doc, msp = new(insunits=4)
        b = doc.blocks.new(name)
        flat(b, **({} if layers == "named" else dict(lw="0", ld="0", lwn="0", lt="0")))
        msp.add_blockref(name, (0, 0)), msp.add_blockref(name, (12000, 0))
        assert counts(reconstruct(saved(doc, tmp_path)))[2:] == (10, 10, 9)

    def test_a_bed_is_a_bed_with_all_its_parts(self, tmp_path):
        s = Sheet(SHELL)
        inner = s.doc.blocks.new("X12")
        inner.add_lwpolyline([(0, 0), (1.5, 0), (1.5, 2), (0, 2)], close=True)
        s.doc.blocks.new("CAMA DOBLE").add_blockref("X12", (0, 0))
        s.msp.add_blockref("CAMA DOBLE", (2, 2))
        path = saved(s.doc, tmp_path)
        assert {p.role for p in R.read(path).prims if p.block} == {C.FURNITURE}

    def test_what_is_missing_from_the_file_is_named(self, tmp_path):
        s = Sheet(SHELL)
        s.doc.add_xref_def("..\\struct\\columns.dwg", "COLUMNS")
        s.msp.add_blockref("COLUMNS", (0, 0))
        s.msp.add_blockref("NOWHERE", (0, 0))
        text = " ".join(s.read(tmp_path).warnings)
        assert "columns.dwg" in text and "bind" in text.lower() and "NOWHERE" in text


# ---------------------------------------------------------------------------
# What cannot be read
# ---------------------------------------------------------------------------

def acis(body):
    body.sat = ["400 0 1 0", "End-of-ACIS-data"]


class TestUnreadable:
    def test_solids_and_regions_are_named_with_what_to_do(self, tmp_path):
        s = Sheet(SHELL)
        acis(s.msp.add_3dsolid(dxfattribs={"layer": "WALL3D"}))
        acis(s.msp.add_region(dxfattribs={"layer": "R"}))
        text = " ".join(s.read(tmp_path).warnings)
        assert "1 3DSOLID on layer 'WALL3D'" in text and "FLATSHOT" in text
        assert "1 REGION on layer 'R'" in text and "Explode" in text

    def test_an_add_on_object_is_read_from_the_picture_the_file_keeps_of_it(self):
        """Stored as a chunk stream: a closed outline is type 7, points as doubles."""
        doc, msp = new()
        ring = [(0, 0), (8, 0), (8, 0.2), (0, 0.2)]
        body = struct.pack("<i", 4) + b"".join(struct.pack("<3d", x, y, 0) for x, y in ring)
        chunk = struct.pack("<2i", len(body) + 8, 7) + body
        wall = msp.add_point((0, 0), dxfattribs={"layer": "A-WALL"})
        wall.proxy_graphic = struct.pack("<2i", len(chunk) + 8, 1) + chunk
        bare = msp.add_point((0, 0), dxfattribs={"layer": "A-WALL"})
        r = R._Reader(doc)
        r.entity(wall)
        assert [(p.role, p.closed, len(p.points)) for p in r.prims] == [(C.WALL, True, 4)]
        r.entity(bare)
        assert r.unsupported == {"POINT": 1}
        r._unread("AEC_WALL", bare)
        assert "EXPORTTOAUTOCAD" in r.explain()[0]

    def test_walls_modelled_as_3d_faces(self, tmp_path):
        doc, msp = new()
        for off in (0.0, 0.2):
            ring = [(off, off), (8 - off, off), (8 - off, 6 - off), (off, 6 - off)]
            for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
                msp.add_3dface([(x0, y0, 0), (x1, y1, 0), (x1, y1, 2.7), (x0, y0, 2.7)],
                               dxfattribs={"layer": "A-WALL"})
        d = reconstruct(saved(doc, tmp_path))
        assert thicknesses(d) == [0.2] and counts(d)[:3] == (1, 1, 1)

    @pytest.mark.parametrize("build, says", [
        (lambda m: None, "exported"),
        (lambda m: acis(m.add_3dsolid()), "FLATSHOT"),
    ], ids=["nothing", "a solid"])
    def test_a_refusal_says_what_to_do(self, tmp_path, build, says):
        doc, msp = new()
        build(msp)
        with pytest.raises(ReconstructionError) as e:
            R.read(saved(doc, tmp_path))
        assert says in " ".join(e.value.failures)

    def test_an_empty_file(self, tmp_path):
        path = tmp_path / "empty.dxf"
        path.write_bytes(b"")
        with pytest.raises(ReconstructionError, match="empty"):
            R.read(str(path))


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

class TestFiles:
    @pytest.mark.parametrize("version", ["R12", "R2000", "R2004", "R2007", "R2010", "R2013", "R2018"])
    def test_every_version(self, tmp_path, version):
        doc, msp = new(insunits=4, version=version)
        flat(msp)
        assert counts(reconstruct(saved(doc, tmp_path))) == (1, 1, 5, 5, 5)

    def test_binary(self, tmp_path):
        doc, msp = new(insunits=4)
        flat(msp)
        assert counts(reconstruct(saved(doc, tmp_path, fmt="bin"))) == (1, 1, 5, 5, 5)

    def test_cut_short(self, tmp_path):
        doc, msp = new(insunits=4)
        flat(msp)
        path = saved(doc, tmp_path)
        with open(path, "rb") as fh:
            data = fh.read()
        end = data.rindex(b"ENDSEC", 0, data.index(b"\nOBJECTS"))
        with open(path, "wb") as fh:
            fh.write(data[:end])
        assert counts(reconstruct(path)) == (1, 1, 5, 5, 5)

    @pytest.mark.parametrize("code, layers", [
        ("gbk", ("墙体", "门窗", "窗")), ("cp1251", ("СТЕНЫ", "ДВЕРИ", "ОКНА")),
        ("utf-8", ("墙体", "门", "窗")), ("cp1254", ("DUVAR", "KAPI", "ÖLÇÜ")),
    ])
    @pytest.mark.parametrize("version", ["R12", "R2004", "R2010"])
    def test_text_in_an_encoding_the_header_does_not_admit(self, tmp_path, code, layers, version):
        doc, msp = new(insunits=4, version=version)
        flat(msp, lw="LAYERW", ld="LAYERD", lwn="LAYERN")
        path = saved(doc, tmp_path)
        with open(path, "rb") as fh:
            data = fh.read()
        for old, name in zip((b"LAYERW", b"LAYERD", b"LAYERN"), layers):
            data = data.replace(old, name.encode(code))
        with open(path, "wb") as fh:
            fh.write(data)
        assert set(layers) <= set(R.read(path).layer_counts)

    def test_far_from_the_origin_in_a_national_grid(self, tmp_path):
        doc, msp = new(insunits=6)
        flat(msp, k=1, dx=4500000.0, dy=6200000.0)
        d = reconstruct(saved(doc, tmp_path))
        assert counts(d) == (1, 1, 5, 5, 5) and thicknesses(d) == [0.115, 0.23]


# ---------------------------------------------------------------------------
# Layout tabs
# ---------------------------------------------------------------------------

class TestLayouts:
    def test_each_tab_is_a_floor_and_a_copy_is_not(self, tmp_path):
        doc, _msp = new(insunits=4)
        for name in ("Ground Floor", "First Floor", "First Floor (2)", "Second Floor"):
            flat(doc.layouts.new(name))
        d = reconstruct(saved(doc, tmp_path))
        assert counts(d) == (1, 3, 15, 15, 15)
        assert [l.name for l in d.buildings[0].levels] == \
            ["Ground floor", "First floor", "Second floor"]
        assert any("'First Floor (2)'" in w for w in d.warnings)

    def test_tabs_that_only_look_at_model_space(self, tmp_path):
        doc, msp = new(insunits=4)
        flat(msp)
        for name in ("Ground Floor", "First Floor"):
            tab = doc.layouts.new(name)
            tab.add_viewport((100, 100), (200, 150), (6000, 4500), 9000)
            tab.add_lwpolyline([(0, 0), (420, 0), (420, 297), (0, 297)], close=True)
            tab.add_text("SHEET 1", height=5)
        d = reconstruct(saved(doc, tmp_path))
        assert counts(d) == (1, 1, 5, 5, 5)

    def test_the_building_in_model_space_is_not_read_twice(self, tmp_path):
        doc, msp = new(insunits=4)
        flat(msp)
        flat(doc.layouts.new("Ground Floor"))
        d = reconstruct(saved(doc, tmp_path))
        assert counts(d) == (1, 1, 5, 5, 5)
        assert any("model space" in w and "'Ground Floor'" in w for w in d.warnings)

    def test_a_stray_line_in_model_space_does_not_hide_the_tabs(self, tmp_path):
        doc, msp = new(insunits=4)
        msp.add_line((0, 0), (100, 0))
        flat(doc.layouts.new("Ground Floor"))
        assert counts(reconstruct(saved(doc, tmp_path))) == (1, 1, 5, 5, 5)

    def test_a_cover_sheet_is_not_a_plan(self, tmp_path):
        doc, _msp = new(insunits=4)
        cover = doc.layouts.new("Cover")
        for i in range(30):
            cover.add_line((0, i * 300), (9000, i * 300))
        flat(doc.layouts.new("Ground Floor"))
        assert counts(reconstruct(saved(doc, tmp_path))) == (1, 1, 5, 5, 5)


# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------

class TestUnits:
    @pytest.mark.parametrize("name, per_metre, code", [
        ("feet", 1 / 0.3048, 2), ("feet called millimetres", 1 / 0.3048, 4),
        ("inches, unitless", 39.37, 0), ("decimetres", 10.0, 14), ("yards", 1 / 0.9144, 10),
        ("centimetres, unitless", 100.0, 0),
    ])
    def test_a_drawing_unit(self, tmp_path, name, per_metre, code):
        doc, msp = new(insunits=code)
        flat(msp, k=per_metre)
        d = reconstruct(saved(doc, tmp_path))
        assert thicknesses(d) == [0.115, 0.23], name
        assert d.units.scale_to_m * per_metre == pytest.approx(1.0, rel=1e-3)

    @pytest.mark.parametrize("n", [50, 75, 100, 200])
    def test_a_plan_drawn_at_the_size_it_prints(self, tmp_path, n):
        """120 mm of flat. Read in feet it would be a plausible 36 m house."""
        doc, msp = new(insunits=4)
        flat(msp, k=1000.0 / n)
        d = reconstruct(saved(doc, tmp_path))
        assert thicknesses(d) == [0.115, 0.23] and counts(d) == (1, 1, 5, 5, 5)
        assert d.units.method == "paper-scale" and d.units.confidence <= 0.5
        assert any("1:%d" % n in w and "Check one known length" in w for w in d.warnings)

    def test_written_dimensions_settle_which_scale_it_prints_at(self, tmp_path):
        """At 1:125 the doors of a nursery would be doors at 1:100 as well."""
        doc, msp = new(insunits=4)
        flat(msp, k=8.0)
        for (x0, y0), (x1, y1), text in (((0, -1), (12, -1), "12000"), ((0, -1), (4, -1), "4000"),
                                         ((4, -1), (8, -1), "4000")):
            msp.add_linear_dim(base=(0, -16), p1=(x0 * 8, y0 * 8), p2=(x1 * 8, y1 * 8),
                               text=text).render()
        d = reconstruct(saved(doc, tmp_path))
        assert d.units.scale_to_m == pytest.approx(0.125) and d.units.confidence == 0.8

    def test_narrow_doors_do_not_overturn_a_stated_unit(self, tmp_path):
        s = Sheet(SHELL, holes=[(1.0, 0, 1.45, T), (3.0, 0, 3.45, T)])
        for x in (1.0, 3.0):
            s.swing((x, T), 0, 90, 0.45, "A-DOOR")
        assert R.read(saved(s.doc, tmp_path)).units.unit_name == "metres"

    def test_architectural_lengths_are_inches(self):
        from modules.recon import units as U
        box = [((0, 0), (300, 0)), ((0, 4), (300, 4)), ((0, 0), (0, 300)), ((4, 0), (4, 300))]
        plain = U.resolve(box, insunits=0)
        feet = U.resolve(box, insunits=0, linear_format=4)
        def inches(d):
            return next(c["score"] for c in d.candidates if c["unit"] == "inches")
        assert inches(feet) == pytest.approx(inches(plain) + 1.0)
