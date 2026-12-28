"""
ArchX3D — Buildings and storeys from the drawing's own evidence
===============================================================
Decides, for the structures :mod:`modules.recon.structure` separated, which
are separate buildings and which are storeys of one building — and says so
when the drawing does not settle it.

The problem
-----------
A sheet with two disconnected floor plans on it is one of three things:

* two buildings on one site — a house and its detached garage;
* two storeys of one building, drawn side by side because paper is flat;
* genuinely unclear — two congruent floor plates with nothing saying which.

Geometry alone cannot tell the first two apart. A house beside its garage and
a ground floor beside its first floor are both "two closed wall networks a few
metres apart". What tells them apart is what the drafter wrote: a title under
each plan (``GROUND FLOOR PLAN``), level tokens in the layer names
(``GF-WALL``), a building designation (``BLOCK A``).

The rule
--------
Storeys are only ever inferred from **positive evidence**. Disconnected
geometry is never stacked because it happens to be disconnected.

* Structures carrying distinct level designations become storeys of one
  building, ordered by the designations and registered over each other by
  their walls.
* Structures with no level evidence are separate buildings.
* Structures with no level evidence whose footprints are *congruent* — the
  same floor plate repeated — could be storeys or twin buildings. That is
  :data:`~modules.recon.ir.LEVELS_AMBIGUOUS`: they are kept apart exactly as
  drawn and flagged for a person to decide, because stacking them is a guess
  and merging them is wrong.

Heights
-------
A plan rarely says how high its storeys are, and then every elevation is an
estimate and is labelled one. When it does say — ``FFL +3.150`` in each plan,
or the level in the title — the storeys are placed by those marks instead (see
:func:`written_elevations`), but only if every rule for reading them agrees.

Text is only evidence when it is placed like a title. A floor-area schedule
lists ``FLOOR - FIRST`` and ``FLOOR - SECOND`` one above the other in a table,
and a stair is labelled ``UP TO FIRST FLOOR``; neither names a plan, and both
are rejected with the reason recorded.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .structure import Structure

XY = Tuple[float, float]

#: A title may sit this far from the plan it names, in metres, or this
#: fraction of the plan's own size if that is more. Titles clear the plan's
#: dimension strings, which on a large plan run several metres out.
TITLE_REACH = 6.0
TITLE_REACH_RATIO = 0.75

#: A title is ambiguous if a second plan is nearly as close as the first.
TITLE_AMBIGUITY_RATIO = 1.3

#: Footprints whose best-aligned overlap reaches this IoU are the same floor
#: plate repeated.
CONGRUENT_IOU = 0.8

#: Below this wall-registration score the storeys' relative placement is
#: reported as unreliable.
MIN_REGISTRATION = 0.25

#: Largest raster used for footprint correlation, in cells per side.
MAX_CELLS = 640


# ---------------------------------------------------------------------------
# Designations in text
# ---------------------------------------------------------------------------

_ORDINALS = {
    "FIRST": 1, "SECOND": 2, "THIRD": 3, "FOURTH": 4, "FIFTH": 5, "SIXTH": 6,
    "SEVENTH": 7, "EIGHTH": 8, "NINTH": 9, "TENTH": 10, "ELEVENTH": 11,
    "TWELFTH": 12,
}
_STOREY = r"(?:FLOOR|FLR|LEVEL|LVL|STOREY|STORY)"

#: Strings that mention a floor without naming a plan.
_NOT_A_TITLE = re.compile(
    r"\b(UP|DN|DOWN|TO|FROM|SLAB|FFL|SFL|SILL|LINTEL|BEAM|COLUMN|AREA|SQ|SQM|"
    r"SQFT|M2|NET|FSI|FAR|BUILT|BUILTUP|DEDUCTION|HEIGHT|HT|THK|THICK|FINISH|"
    r"NAME|TOTAL|NO|TILE|TILES|SKIRTING|DETAIL|SCHEDULE)\b")

_SURVEY = re.compile(r"\b(T\s*S|S\s*F|SURVEY|PLOT|WARD|VILLAGE|PATTA|KHASRA)\b")

# Storey vocabulary of the other languages drawings are commonly titled in.
# Language, not drafting convention: "eerste verdieping" names the first floor
# on every Dutch sheet. Text is accent-folded before matching (see _norm).
_PLAN_WORDS = r"\b(?:PLANS?|PLATTEGROND|GRUNDRISS|PLANTA|PIANTA|PLAAN|PLANTE)\b"
_FOREIGN_STOREY = (r"(?:VERDIEPING|ETAGE|OBERGESCHOSS|STOCKWERK|STOCK|PLANTA|PISO|"
                   r"PIANO|KORRUSE|KORRUS|ANDAR|PAVIMENTO)")
_FOREIGN_ORDINALS = {
    "EERSTE": 1, "TWEEDE": 2, "DERDE": 3, "VIERDE": 4, "VIJFDE": 5, "ZESDE": 6,
    "ERSTES": 1, "ZWEITES": 2, "DRITTES": 3, "VIERTES": 4, "FUNFTES": 5,
    "PREMIER": 1, "PREMIERE": 1, "DEUXIEME": 2, "TROISIEME": 3, "QUATRIEME": 4,
    "CINQUIEME": 5,
    "PRIMERA": 1, "PRIMER": 1, "PRIMEIRO": 1, "SEGUNDA": 2, "SEGUNDO": 2,
    "TERCERA": 3, "TERCER": 3, "TERCEIRO": 3, "CUARTA": 4, "QUINTA": 5,
    "PRIMO": 1, "SECONDO": 2, "TERZO": 3, "QUARTO": 4, "QUINTO": 5,
}
_FOREIGN_GROUND = re.compile(
    r"\b(BEGANE GROND|GELIJKVLOERS|ERDGESCHOSS|REZ DE CHAUSSEE|PLANTA BAJA|"
    r"PIANO TERRA|PIANTERRENO|RES DO CHAO|PAVIMENTO TERREO|PARTERRE)\b")
_FOREIGN_BASEMENT = re.compile(
    r"\b(KELDER|KELLER|KELLERGESCHOSS|UNTERGESCHOSS|SOUS SOL|SOTANO|"
    r"SEMINTERRATO|INTERRATO|CAVE|KELDRIKORRUS|KELDER VERDIEPING)\b")
_FOREIGN_ROOF = re.compile(
    r"\b(DAK|DAKAANZICHT|DAKVLOER|DACHAUFSICHT|TOITURE|TOITURE TERRASSE|CUBIERTA|"
    r"AZOTEA|COPERTURA|KATUS)\b")
_FOREIGN_ATTIC = re.compile(r"\b(ZOLDER|DACHGESCHOSS|COMBLES|BUHARDILLA|SOTTOTETTO)\b")


def _parse_foreign(s: str, has_plan: bool) -> Optional[Tuple[float, Optional[str], str]]:
    """``(key, name, kind)`` for a non-English storey title, or ``None``."""
    if _FOREIGN_BASEMENT.search(s):
        return -1.0, None, "level"
    if _FOREIGN_GROUND.search(s) or (has_plan and re.search(r"\b(EG|RDC|PB)\b", s)):
        return 0.0, None, "level"
    m = re.search(r"\b(\d{1,2}) ?(?:E|ER|RE|EME|ME|O|A|ST|TE)? ?(?:%s|OG)\b" % _FOREIGN_STOREY, s)
    if m:
        return float(int(m.group(1))), None, "level"
    m = re.search(r"\b(%s) %s\b" % ("|".join(_FOREIGN_ORDINALS), _FOREIGN_STOREY), s) or \
        re.search(r"\b%s (%s)\b" % (_FOREIGN_STOREY, "|".join(_FOREIGN_ORDINALS)), s)
    if m:
        return float(_FOREIGN_ORDINALS[m.group(1)]), None, "level"
    m = re.search(r"\b%s (\d{1,2})\b" % _FOREIGN_STOREY, s)
    if m and (has_plan or len(s.split()) <= 3):
        return float(int(m.group(1))), None, "level"
    if has_plan:
        m = re.search(r"\bR ?\+ ?(\d{1,2})\b", s)       # French "R+2"
        if m:
            return float(int(m.group(1))), None, "level"
        if re.search(r"\b(UG|KG)\b", s):
            return -1.0, None, "level"
        if re.search(r"\bOG\b", s):
            return 1.0, None, "level"
    if _FOREIGN_ATTIC.search(s) or (has_plan and re.search(r"\bDG\b", s)):
        return 98.0, "Attic", "level"
    if _FOREIGN_ROOF.search(s) and (has_plan or len(s.split()) <= 3):
        return 99.0, "Roof", "roof"
    return None


@dataclass
class LevelTag:
    """What a piece of text or a layer name says about a storey."""

    key: float                 # ordering: basement < ground < first < ... < roof
    name: str                  # canonical, e.g. "First floor"
    kind: str = "level"        # level | roof | typical | site | elevation | section
    text: str = ""
    source: str = "title"      # title | layer

    def as_dict(self) -> dict:
        return {"key": self.key, "name": self.name, "kind": self.kind,
                "text": self.text, "source": self.source}


def _norm(text: str) -> str:
    import unicodedata
    from .topology import clean_label
    s = clean_label(text or "")
    # Accents folded, so "Étage" and "Sótano" match like their plain spellings.
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").upper()
    s = re.sub(r"(?<=\b[A-Z])\.(?=[A-Z]\b)", "", s)     # G.F. -> GF
    s = s.replace(".", " ")
    s = re.sub(r"[^A-Z0-9+]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _canonical(key: float) -> str:
    if key >= 99:
        return "Roof"
    if key >= 98:
        return "Attic"
    if key < 0:
        n = int(round(-key))
        return "Basement" if n <= 1 else "Basement %d" % n
    if key == 0:
        return "Ground floor"
    if key != int(key):
        return "Mezzanine"
    names = {v: k.title() for k, v in _ORDINALS.items()}
    return "%s floor" % names.get(int(key), "Level %d" % int(key))


def parse_level(text: str) -> Optional[LevelTag]:
    """Read a storey designation out of a plan title, or ``None``.

    Only title-shaped text qualifies: short, not a construction note, and
    either naming a plan or naming a storey outright.
    """
    s = _norm(text)
    if not s:
        return None
    s = re.sub(r"\bSCALE\b.*$", "", s).strip()
    words = s.split()
    if not words or len(words) > 8:
        return None
    if _NOT_A_TITLE.search(s):
        return None
    has_plan = bool(re.search(_PLAN_WORDS, s))

    def tag(key: float, name: Optional[str] = None, kind: str = "level") -> LevelTag:
        return LevelTag(key=key, name=name or _canonical(key), kind=kind,
                        text=text.strip())

    if re.search(r"\bELEVATIONS?\b", s) and not re.search(_STOREY, s):
        return tag(0, "Elevation", "elevation")
    if re.search(r"\bSECTION(AL)?\b", s):
        return tag(0, "Section", "section")

    m = re.search(r"\bBASEMENT(?:\s+(\d+))?\b", s)
    if m:
        return tag(-float(m.group(1) or 1))
    if re.search(r"\bCELLAR\b", s):
        return tag(-1.0)
    if re.search(r"\bLOWER GROUND\b", s):
        return tag(-0.5, "Lower ground floor")
    if re.search(r"\bUPPER GROUND\b", s):
        return tag(0.5, "Upper ground floor")
    if re.search(r"\bSTILT\b|\bPARKING %s\b|\bPODIUM\b" % _STOREY, s):
        return tag(0.0, "Stilt floor")
    if re.search(r"\bGROUND %s\b" % _STOREY, s) or \
            (has_plan and re.search(r"\bGF\b|\bGROUND\b", s)):
        return tag(0.0)
    if re.search(r"\bMEZZ(ANINE)?\b", s):
        return tag(0.5)
    if re.search(r"\bTYPICAL %s\b" % _STOREY, s):
        return tag(1.5, "Typical floor", "typical")
    if re.search(r"\b(ROOF|TERRACE|HEADROOM)\b", s) and \
            (has_plan or re.search(_STOREY, s)):
        return tag(99.0, "Roof", "roof")
    m = re.search(r"\b(%s) %s\b" % ("|".join(_ORDINALS), _STOREY), s)
    if m:
        return tag(float(_ORDINALS[m.group(1)]))
    # "FLOOR - FIRST": the way a title block's form is filled in.
    m = re.search(r"\b%s (%s|GROUND)\b" % (_STOREY, "|".join(_ORDINALS)), s)
    if m and (has_plan or len(words) == 2):
        return tag(float(_ORDINALS.get(m.group(1), 0)))
    m = re.search(r"\b(\d{1,2}) ?(?:ST|ND|RD|TH) %s\b" % _STOREY, s)
    if m:
        return tag(float(int(m.group(1))))
    m = re.search(r"\b%s (\d{1,2})\b" % _STOREY, s)
    if m and (has_plan or len(words) <= 3):
        return tag(float(int(m.group(1))))
    if has_plan:
        m = re.search(r"\bL ?(\d{1,2})\b|\b(\d{1,2})F\b", s)
        if m:
            return tag(float(int(m.group(1) or m.group(2))))
        m = re.search(r"\bB(\d)F?\b", s)
        if m:
            return tag(-float(int(m.group(1))))
        for token, key in (("FF", 1.0), ("SF", 2.0), ("TF", 3.0)):
            if re.search(r"\b%s\b" % token, s):
                return tag(key)
        if re.search(r"\bUPPER %s\b" % _STOREY, s):
            return tag(1.0, "Upper floor")
        if re.search(r"\bLOWER %s\b" % _STOREY, s):
            return tag(0.0, "Lower floor")
        if re.search(r"\b(SITE|LOCATION|KEY|LAYOUT)\b", s):
            return tag(0.0, "Site plan", "site")
    foreign = _parse_foreign(s, has_plan)
    if foreign is not None:
        key, name, kind = foreign
        return tag(key, name, kind)
    return None


def parse_building(text: str) -> Optional[str]:
    """A building designation such as ``BLOCK A`` or ``TOWER 2``, or ``None``.

    Land-record references (``BLOCK NO. 10, T.S. NO. 78``) share the vocabulary
    and are excluded: they name a parcel, not a structure.
    """
    s = _norm(text)
    if not s or _SURVEY.search(s) or len(s.split()) > 8:
        return None
    m = re.search(r"\b(BLOCK|BLDG|BUILDING|TOWER|WING)\s+(?:NO\s+)?([A-Z]|\d{1,3})\b", s)
    if not m:
        return None
    word = {"BLDG": "BUILDING"}.get(m.group(1), m.group(1))
    return "%s %s" % (word, m.group(2))


#: Level tokens in layer names: ``GF-WALL``, ``L02_A-WALL``, ``1F-WALLS``.
_LAYER_TOKENS = (
    (re.compile(r"^(GF|GRD|GROUND)$"), 0.0),
    (re.compile(r"^(FF|FIRST|1ST)$"), 1.0),
    (re.compile(r"^(SF|SECOND|2ND)$"), 2.0),
    (re.compile(r"^(TF|THIRD|3RD)$"), 3.0),
    (re.compile(r"^(BSMT|BASEMENT|B1|B1F)$"), -1.0),
)


def layer_level(layer: str) -> Optional[float]:
    from .classify import normalise_layer
    tokens = [t for t in re.split(r"[-_ .|/$]+", normalise_layer(layer).upper()) if t]
    for tok in tokens:
        for pattern, key in _LAYER_TOKENS:
            if pattern.match(tok):
                return key
        m = re.match(r"^(?:L|LVL|LEVEL|FL|FLR)(\d{1,2})$", tok) or \
            re.match(r"^(\d{1,2})F$", tok)
        if m:
            return float(int(m.group(1)))
    return None


# ---------------------------------------------------------------------------
# Titles on the sheet
# ---------------------------------------------------------------------------

@dataclass
class Title:
    label_id: str
    text: str
    extent: Tuple[float, float, float, float]
    height: float
    point: XY
    level: Optional[LevelTag] = None
    building: Optional[str] = None
    structure_id: Optional[str] = None
    rejected: str = ""

    def as_dict(self) -> dict:
        return {
            "text": self.text,
            "point": [round(self.point[0], 3), round(self.point[1], 3)],
            "level": self.level.as_dict() if self.level else None,
            "building": self.building,
            "structure": self.structure_id,
            "rejected": self.rejected or None,
        }


def collect_titles(labels: Sequence) -> List[Title]:
    """Every label that reads as a plan or building title, schedules removed."""
    out: List[Title] = []
    for t in labels:
        level = parse_level(t.text)
        building = parse_building(t.text)
        if level is None and building is None:
            continue
        extent = t.extent or (t.point[0], t.point[1],
                              t.point[0] + max(t.height, 0.1),
                              t.point[1] + max(t.height, 0.1))
        out.append(Title(label_id=t.id, text=t.text.strip(), extent=extent,
                         height=max(t.height, 1e-6), point=t.point,
                         level=level, building=building))
    _reject_schedules(out)
    return out


def _reject_schedules(titles: List[Title]) -> None:
    """Floor names stacked in a column are a table, not plan titles.

    An area statement lists every storey one under another at one insertion
    x; a plan title stands alone under its plan. Two or more level
    designations in such a column are all rejected.
    """
    cands = [t for t in titles if t.level is not None]
    cands.sort(key=lambda t: (round(t.point[0], 1), -t.point[1]))
    used = set()
    for i, a in enumerate(cands):
        column = [a]
        for b in cands:
            if b is a:
                continue
            h = max(a.height, b.height)
            if abs(b.point[0] - a.point[0]) <= 2.0 * h and \
                    abs(b.point[1] - a.point[1]) <= 3.0 * h * max(len(column), 1):
                column.append(b)
        if len(column) >= 2:
            for t in column:
                if id(t) not in used:
                    used.add(id(t))
                    t.rejected = _IN_SCHEDULE


def _inside_room(point: XY, structures: Sequence[Structure]) -> bool:
    from shapely.geometry import Point, Polygon
    p = Point(*point)
    for s in structures:
        for r in s.rooms:
            try:
                if Polygon(r.polygon).contains(p):
                    return True
            except Exception:
                continue
    return False


def associate(titles: Sequence[Title], structures: Sequence[Structure]) -> None:
    """Attach each title to the one plan it is placed under, above or beside.

    Alignment is required, not mere proximity: a title shares the plan's
    column (placed above or below it) or its row (placed beside it). Two plans
    side by side are each nearest to the other's title often enough that
    distance alone mislabels one of them.
    """
    for t in titles:
        if t.rejected:
            continue
        tx0, ty0, tx1, ty1 = t.extent
        cands: List[Tuple[float, Structure]] = []
        for s in structures:
            sx0, sy0, sx1, sy1 = s.bounds
            ox = min(tx1, sx1) - max(tx0, sx0)
            oy = min(ty1, sy1) - max(ty0, sy0)
            if ox > 0 and oy > 0:
                gap = 0.0
            elif ox > 0:
                gap = max(sy0 - ty1, ty0 - sy1)
            elif oy > 0:
                gap = max(sx0 - tx1, tx0 - sx1)
            else:
                continue
            if gap <= max(TITLE_REACH, TITLE_REACH_RATIO * s.size):
                cands.append((gap, s))
        if not cands:
            t.rejected = "not aligned with any reconstructed plan"
            continue
        cands.sort(key=lambda c: (c[0], c[1].id))
        best_gap, best = cands[0]
        if best_gap == 0.0 and _inside_room(t.point, [best]):
            t.rejected = "inside a room, so it names the room rather than the plan"
            continue
        if len(cands) > 1 and cands[1][0] <= best_gap * TITLE_AMBIGUITY_RATIO + 0.5:
            t.rejected = ("equally close to %s and %s"
                          % (best.id, cands[1][1].id))
            continue
        t.structure_id = best.id


# ---------------------------------------------------------------------------
# Footprint congruence and registration
# ---------------------------------------------------------------------------

def _raster(geom, origin: XY, res: float, shape: Tuple[int, int]):
    import numpy as np
    import shapely
    ny, nx = shape
    xs = origin[0] + (np.arange(nx) + 0.5) * res
    ys = origin[1] + (np.arange(ny) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    shapely.prepare(geom)
    return shapely.contains_xy(geom, X, Y).astype(np.float64)


def _grid(geoms, res: float, pad: float) -> Tuple[XY, Tuple[int, int]]:
    x0 = min(g.bounds[0] for g in geoms) - pad
    y0 = min(g.bounds[1] for g in geoms) - pad
    x1 = max(g.bounds[2] for g in geoms) + pad
    y1 = max(g.bounds[3] for g in geoms) + pad
    return (x0, y0), (int(math.ceil((y1 - y0) / res)) + 1,
                      int(math.ceil((x1 - x0) / res)) + 1)


def _fast_len(n: int) -> int:
    """The smallest 5-smooth number at least ``n``.

    An FFT of a length with a large prime factor is many times slower than
    one a few cells longer; padding further changes no overlap.
    """
    best = 1 << max(0, (n - 1).bit_length())
    p5 = 1
    while p5 < best:
        p35 = p5
        while p35 < best:
            m = p35
            while m < n:
                m *= 2
            best = min(best, m)
            p35 *= 3
        p5 *= 5
    return best


def _correlate(a, b):
    """Overlap of ``a`` with ``b`` shifted by every integer cell offset."""
    import numpy as np
    H = _fast_len(a.shape[0] + b.shape[0])
    W = _fast_len(a.shape[1] + b.shape[1])
    fa = np.fft.fft2(a, s=(H, W))
    fb = np.fft.fft2(b, s=(H, W))
    return np.real(np.fft.ifft2(fa * np.conj(fb)))


def _peak_shift(corr, a_shape, b_shape) -> Tuple[int, int, float]:
    import numpy as np
    H, W = corr.shape
    iy, ix = np.unravel_index(int(np.argmax(corr)), corr.shape)
    dy = iy if iy < a_shape[0] else iy - H
    dx = ix if ix < a_shape[1] else ix - W
    return int(dx), int(dy), float(corr[iy, ix])


def _resolution(*geoms) -> float:
    size = max(max(g.bounds[2] - g.bounds[0], g.bounds[3] - g.bounds[1])
               for g in geoms)
    return max(0.1, size / MAX_CELLS)


def congruence(a: Structure, b: Structure) -> Tuple[float, XY]:
    """Best-aligned footprint IoU of two structures, and the aligning shift.

    The shift is the translation that carries ``b``'s drawn position onto
    ``a``'s.
    """
    fa, fb = a.region, b.region
    if fa is None or fb is None or fa.is_empty or fb.is_empty:
        return 0.0, (0.0, 0.0)
    res = _resolution(fa, fb)
    oa, sa = _grid([fa], res, res)
    ob, sb = _grid([fb], res, res)
    A = _raster(fa, oa, res, sa)
    B = _raster(fb, ob, res, sb)
    dx, dy, peak = _peak_shift(_correlate(A, B), A.shape, B.shape)
    union = A.sum() + B.sum() - peak
    iou = peak / union if union > 0 else 0.0
    shift = (oa[0] - ob[0] + dx * res, oa[1] - ob[1] + dy * res)
    return float(iou), shift


def register(base: Structure, other: Structure) -> Tuple[XY, float, float]:
    """The translation that puts ``other`` over ``base``, its score, and how
    many metres of wall face agree on it to the millimetre (0: none do).

    Storeys share their structure — exterior walls, the stair and lift core,
    the party walls — so the walls are correlated, with the filled footprint
    added so a plan made of many identical units locks onto the whole plate
    rather than onto one unit's repeat. The integer-cell answer is then
    refined against the wall faces themselves, so the stacking error is a
    fraction of a millimetre rather than a raster cell.
    """
    import numpy as np
    from .topology import wall_solids
    wa = wall_solids(base.walls)
    wb = wall_solids(other.walls)
    if wa is None or wb is None:
        return (0.0, 0.0), 0.0, 0.0
    res = _resolution(base.region, other.region)
    grow = res * 0.75
    wa_g, wb_g = wa.buffer(grow), wb.buffer(grow)
    oa, sa = _grid([base.region, wa_g], res, res)
    ob, sb = _grid([other.region, wb_g], res, res)
    WA, WB = _raster(wa_g, oa, res, sa), _raster(wb_g, ob, res, sb)
    FA, FB = _raster(base.region, oa, res, sa), _raster(other.region, ob, res, sb)
    walls_corr = _correlate(WA, WB)
    corr = (walls_corr / max(min(WA.sum(), WB.sum()), 1.0) +
            _correlate(FA, FB) / max(min(FA.sum(), FB.sum()), 1.0))
    dx, dy, _ = _peak_shift(corr, WA.shape, WB.shape)
    shift = (oa[0] - ob[0] + dx * res, oa[1] - ob[1] + dy * res)
    H, W = corr.shape
    wall_overlap = walls_corr[dy % H, dx % W]
    score = float(wall_overlap / max(min(WA.sum(), WB.sum()), 1.0))
    shift, agreed = _refine(base.walls, other.walls, shift, tol=max(res * 2.0, 0.2))
    return shift, score, agreed


#: Faces that carry on from one storey to the next agree on the shift between
#: them to within this, in metres; faces that merely run near each other do not.
FACE_AGREEMENT = 0.0015

#: The shift most faces agree on is trusted when they make up at least this
#: many metres of wall, and this share of all the wall that could be compared.
MIN_AGREED_LENGTH = 3.0
MIN_AGREED_SHARE = 0.1


def _refine(base_walls, other_walls, shift: XY, tol: float) -> Tuple[XY, float]:
    """The raster's shift, corrected to the one the wall faces agree on.

    Every pair of faces that could be one face carried up a storey says how
    far apart the two are drawn. Those that *are* one face all say the same,
    to the fraction of a millimetre; a corridor wall that stands 80 mm further
    over upstairs says something else. So the answer is the figure most wall
    agrees on, not the average of them all — averaging put storeys up to 55 mm
    out on drawings whose outside walls line up exactly. Faces are compared
    rather than centrelines, because a wall that is thinner upstairs keeps one
    face in line, never its middle.

    Returns the shift and how many metres of wall face agree on it, taking
    the worse of the two directions; 0 when neither settles it.
    """
    groups: List[dict] = []
    longest = [w for w in other_walls if w.length >= 1.0]
    longest.sort(key=lambda w: -w.length)
    base = [b for b in base_walls if b.length >= 1.0]
    for w in longest:
        a = w.angle_deg % 180.0
        group = next((g for g in groups
                      if abs(((a - g["angle"] + 90) % 180) - 90) <= 2.0), None)
        if group is None:
            r = math.radians(a)
            group = {"angle": a, "n": (-math.sin(r), math.cos(r)), "rows": []}
            groups.append(group)
        d, n = w.direction, w.normal
        flip = 1.0 if n[0] * group["n"][0] + n[1] * group["n"][1] > 0 else -1.0
        s = (w.start[0] + shift[0], w.start[1] + shift[1])
        for b in base:
            if abs(((w.angle_deg - b.angle_deg + 90) % 180) - 90) > 0.5:
                continue
            t0, t1 = sorted(((b.start[0] - s[0]) * d[0] + (b.start[1] - s[1]) * d[1],
                             (b.end[0] - s[0]) * d[0] + (b.end[1] - s[1]) * d[1]))
            overlap = min(t1, w.length) - max(t0, 0.0)
            if overlap < 0.5:
                continue
            mid = (max(t0, 0.0) + min(t1, w.length)) / 2.0
            p = (s[0] + d[0] * mid, s[1] + d[1] * mid)
            bd, bn = b.direction, b.normal
            off = (b.start[0] - p[0]) * bn[0] + (b.start[1] - p[1]) * bn[1]
            if bn[0] * n[0] + bn[1] * n[1] < 0:
                off = -off
            half = (b.thickness - w.thickness) / 2.0
            # One vote for each side whose faces could be one face. A wall as
            # thick upstairs as down agrees on both, but it is one wall and
            # its second face is not a second opinion: two walls that agree
            # on one face each outvote a partition that was moved bodily.
            size = min(overlap, 10.0)
            votes = [(off, 1.5 * size)] if abs(half) < FACE_AGREEMENT / 2.0 else \
                [(off + half, size), (off - half, size)]
            group["rows"] += [(delta * flip, weight) for delta, weight in votes
                              if abs(delta) <= tol]

    solved: List[Tuple[XY, float, float]] = []      # normal, correction, metres
    for g in groups:
        rows = sorted(g["rows"])
        if not rows:
            continue
        total = sum(weight for _d, weight in rows)
        best = (0.0, 0, 0)
        lo, inside = 0, 0.0
        for hi, (delta, weight) in enumerate(rows):
            inside += weight
            while delta - rows[lo][0] > 2.0 * FACE_AGREEMENT:
                inside -= rows[lo][1]
                lo += 1
            if inside > best[0] + 1e-9:
                best = (inside, lo, hi + 1)
        agreed = best[0] / 1.5          # metres of wall, at both faces
        if agreed < MIN_AGREED_LENGTH or best[0] < MIN_AGREED_SHARE * total:
            # Nothing carries on: the middle of what there is.
            solved.append((g["n"], _weighted_median(rows), 0.0))
        else:
            solved.append((g["n"], _weighted_median(rows[best[1]:best[2]]), agreed))
    if not solved:
        return shift, 0.0
    # Two directions fix the shift; the ones with most agreement behind them.
    solved.sort(key=lambda r: -r[2])
    n1, c1, m1 = solved[0]
    second = next((r for r in solved[1:]
                   if abs(n1[0] * r[0][1] - n1[1] * r[0][0]) > 0.3), None)
    if second is None:
        cx, cy, agreed = n1[0] * c1, n1[1] * c1, 0.0
    else:
        n2, c2, m2 = second
        det = n1[0] * n2[1] - n1[1] * n2[0]
        cx = (c1 * n2[1] - c2 * n1[1]) / det
        cy = (n1[0] * c2 - n2[0] * c1) / det
        agreed = min(m1, m2)
    if math.hypot(cx, cy) > tol * 1.5:
        return shift, 0.0
    return (shift[0] + cx, shift[1] + cy), agreed


def _weighted_median(rows: Sequence[Tuple[float, float]]) -> float:
    half = sum(weight for _v, weight in rows) / 2.0
    for value, weight in sorted(rows):
        half -= weight
        if half <= 0:
            return value
    return rows[-1][0]


# ---------------------------------------------------------------------------
# Written floor levels
# ---------------------------------------------------------------------------

#: A storey this high, floor to floor, is believed when it is written, in
#: metres. A mark outside it belongs to something else - a landing, a sill.
STOREY_BAND = (2.0, 8.0)

#: How far outside its own plan a storey's level mark may be written, metres.
MARK_REACH = 0.5

_FLOOR_MARK = r"(?:F\.? ?F\.? ?L|F\.? ?G\.? ?L|FIN(?:ISHED|\.)? FLOOR LEVEL)\.?"
_SLAB_MARK = r"(?:S\.? ?S\.? ?L|S\.? ?F\.? ?L|T\.? ?O\.? ?S)\.?"
_PLAIN_MARK = r"(?:LVL|LEVEL|LEV|EL|ELEV|RL)\.?"
_MARK = re.compile(
    r"(?P<prefix>%s|%s|%s)?\s*[:=@]?\s*(?P<sign>[+\-\u00b1\u2212])?"
    r"(?P<value>\d+'\s*-?\s*\d+(?:\s+\d+/\d+)?\"|\d+(?:[.,]\d+)?)\s*(?P<unit>MM|M)?\.?"
    % (_FLOOR_MARK, _SLAB_MARK, _PLAIN_MARK))


def parse_mark(text: str, *, within: bool = False) -> Optional[Tuple[float, int]]:
    """A floor level written on a plan, as ``(metres, rank)``.

    Rank 0 names a finished floor (``FFL +3.150``), 1 a structural one
    (``SSL +3.100``), 2 is a bare mark (``+3.150``). A bare number counts only
    with a sign and written the way levels are, to two or three decimals or in
    feet and inches: ``3150`` is a dimension, ``+3.150`` is a level.
    ``within`` also finds a mark inside a longer text, such as a title.
    """
    from .dimensions import parse, plain
    s = re.sub(r"%%[pP]", "\u00b1", text or "")
    s = plain(re.sub(r"[()\[\]]", " ", s))
    for m in ([_MARK.fullmatch(s)] if not within else _MARK.finditer(s)):
        if m is None:
            continue
        prefix, sign, number = m.group("prefix"), m.group("sign"), m.group("value")
        rank = 2
        if prefix:
            rank = 0 if re.fullmatch(_FLOOR_MARK, prefix) else \
                1 if re.fullmatch(_SLAB_MARK, prefix) else 2
        if within and not (rank < 2 or sign):
            continue
        if "'" in number:
            written = parse(number)
            if written is None or not (sign or prefix):
                continue
            value = written.value * 0.0254
        else:
            decimals = re.split(r"[.,]", number)
            value = float(number.replace(",", "."))
            if len(decimals) == 2 and len(decimals[1]) in (2, 3) and m.group("unit") != "MM":
                pass                                    # metres, as levels are written
            elif len(decimals) == 1 and m.group("unit") == "MM" or \
                    len(decimals) == 1 and rank < 2 and (value == 0 or value >= 100):
                value *= 0.001                          # FFL 3150
            else:
                continue
            if not (sign or prefix):
                continue
        return (-value if sign in ("-", "\u2212") else value), rank
    return None


def _storey_mark(spec: "LevelSpec", labels: Sequence) -> Tuple[Optional[float], str]:
    """The one floor level a storey's own plan states, or why there is none."""
    if spec.title:
        got = parse_mark(spec.title, within=True)
        if got is not None:
            return got[0], "its title %r" % spec.title
    x0, y0, x1, y1 = spec.structure.bounds
    ranked: Dict[int, List[Tuple[float, str]]] = {}
    for t in labels:
        if not (x0 - MARK_REACH <= t.point[0] <= x1 + MARK_REACH and
                y0 - MARK_REACH <= t.point[1] <= y1 + MARK_REACH):
            continue
        got = parse_mark(t.text)
        if got is not None:
            ranked.setdefault(got[1], []).append((got[0], t.text))
    if not ranked:
        return None, ""
    marks = ranked[min(ranked)]
    counts: Dict[float, int] = {}
    for value, _text in marks:
        counts[round(value, 3)] = counts.get(round(value, 3), 0) + 1
    best = max(sorted(counts), key=lambda v: counts[v])
    # Steps, landings and porches carry marks of their own. The floor's is the
    # one that is written most, by a clear majority, or the only one.
    if len(counts) > 1 and (counts[best] < 2 or counts[best] < 0.6 * len(marks)):
        return None, "%d different levels are marked on it (%s)" % (
            len(counts), ", ".join("%+.3f" % v for v in sorted(counts)))
    text = next(t for v, t in marks if round(v, 3) == best)
    return best, "%d level mark%s reading %r" % (
        counts[best], "" if counts[best] == 1 else "s", text.strip())


def written_elevations(levels: Sequence["LevelSpec"], ground: int, labels: Sequence,
                       review: List[Dict[str, object]]
                       ) -> Dict[int, Tuple[float, str]]:
    """Storey elevations the drawing itself states: ``{n: (metres, why)}``.

    Relative to the ground storey, which therefore has to carry a mark too:
    a first floor at ``+45.300`` says nothing until the ground floor says
    ``+42.150``. Empty unless what is written makes a building - every storey
    above the one below by a height a storey can have.
    """
    found: Dict[int, Tuple[float, str]] = {}
    unclear: List[str] = []
    for n, spec in enumerate(levels):
        value, why = _storey_mark(spec, labels)
        if value is not None:
            found[n] = (value, why)
        elif why:
            unclear.append("%s: %s" % (spec.tag.name, why))
    if unclear and len(found) < len(levels):
        review.append({
            "code": "LEVEL_MARKS_UNCLEAR",
            "message": "the drawing marks floor levels but not one per storey (%s); "
                       "those storeys are placed by an assumed height"
                       % "; ".join(unclear),
            "structures": [l.structure.id for l in levels]})
    if ground not in found or len(found) < 2:
        return {}
    keys = sorted(found)
    for a, b in zip(keys, keys[1:]):
        rise = (found[b][0] - found[a][0]) / (b - a)
        if not STOREY_BAND[0] <= rise <= STOREY_BAND[1]:
            review.append({
                "code": "LEVEL_MARKS_CONFLICT",
                "message": "the levels written on the plans put %s %.3f m above %s, "
                           "which is not a storey height; the marks were not used "
                           "and the storeys are placed by an assumed height"
                           % (levels[b].tag.name, found[b][0] - found[a][0],
                              levels[a].tag.name),
                "structures": [l.structure.id for l in levels]})
            return {}
    zero = found[ground][0]
    return {n: (round(v - zero, 4), why) for n, (v, why) in found.items()}


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------

@dataclass
class LevelSpec:
    structure: Structure
    tag: Optional[LevelTag]
    designation: str = "assumed"      # title | layer | assumed
    title: Optional[str] = None
    placement: XY = (0.0, 0.0)
    elevation: float = 0.0
    #: How ``elevation`` was arrived at: ``"datum"`` for the ground storey,
    #: which defines zero; ``"measured"`` when the drawing states this
    #: storey's floor level and the ground's; or ``"estimated"`` when it was
    #: derived from an assumed storey height because the drawing does not.
    elevation_source: str = "datum"
    #: Floor to floor, where the drawing states this floor and the next one
    #: up; ``None`` leaves the storey at the height the build was asked for.
    height: Optional[float] = None
    index: int = 0
    name: str = "Level 0"
    confidence: float = 1.0
    evidence: List[str] = field(default_factory=list)


@dataclass
class BuildingSpec:
    levels: List[LevelSpec]
    designation: Optional[str] = None
    evidence: List[str] = field(default_factory=list)
    confidence: float = 1.0
    ambiguous_with: List[str] = field(default_factory=list)


@dataclass
class LevelPlan:
    buildings: List[BuildingSpec]
    status: str
    reason: str
    review: List[Dict[str, object]] = field(default_factory=list)
    dropped: List[Tuple[Structure, str]] = field(default_factory=list)
    detail: Dict[str, object] = field(default_factory=dict)


def _layer_tag(s: Structure) -> Optional[LevelTag]:
    total = sum(w.length for w in s.walls)
    if total <= 0:
        return None
    by_key: Dict[float, float] = {}
    for w in s.walls:
        k = layer_level(w.layer)
        if k is not None:
            by_key[k] = by_key.get(k, 0.0) + w.length
    if not by_key:
        return None
    key = max(sorted(by_key), key=lambda k: by_key[k])
    if by_key[key] / total < 0.8 or len(by_key) > 1 and \
            sorted(by_key.values())[-2] / total > 0.1:
        return None
    return LevelTag(key=key, name=_canonical(key), source="layer",
                    text="wall layers")


#: What a rejected column of floor names says of itself; see ``title_block``.
_IN_SCHEDULE = "part of a floor schedule, not a plan title"

#: A plan that labels a room as being below it is drawn above that room, and a
#: room of double height reaches up into the plan above.
_ROOM_BELOW = re.compile(r"\bBELOW\b")
_ROOM_TALL = re.compile(r"\bDOUBLE HEIGHT\b|\bDOUBLE HT\b")


def _over(a: Structure, b: Structure, labels: Sequence) -> int:
    """1 when the plans' own labels put ``a`` above ``b``, -1 below, 0 unknown."""
    def says(s: Structure) -> Tuple[bool, bool]:
        x0, y0, x1, y1 = s.bounds
        texts = [_norm(t.text) for t in labels
                 if x0 <= t.point[0] <= x1 and y0 <= t.point[1] <= y1]
        below = any(_ROOM_BELOW.search(t) for t in texts)
        tall = any(_ROOM_TALL.search(t) and not _ROOM_BELOW.search(t) for t in texts)
        return below, tall
    (a_below, a_tall), (b_below, b_tall) = says(a), says(b)
    votes = (a_below - b_below) + (b_tall - a_tall)
    return (votes > 0) - (votes < 0)


def title_block(titles: Sequence[Title], untitled: Sequence[Structure],
                pairs: Dict[Tuple[str, str], float], labels: Sequence
                ) -> Optional[Tuple[List[Tuple[Structure, Title]], bool]]:
    """Plans named together in their sheet's title block, bottom storey first.

    A sheet carrying two floors often names both in the form at its side -
    ``FLOOR - FIRST``, ``FLOOR - SECOND`` - and neither under its own plan. A
    list of floors is no title by itself: an area statement lists them too. It
    is one when it stands beside exactly as many repeats of one floor plate as
    it names floors. That the plans are storeys is then settled. Which is which
    is not, unless the plans say so (``_over``); the second value returned is
    whether they do. Otherwise they are taken in the order they are listed,
    for a person to confirm.
    """
    column = [t for t in titles if t.rejected == _IN_SCHEDULE and t.level is not None
              and t.level.kind == "level"]
    keys = {t.level.key for t in column}
    if len(keys) < 2 or len(keys) != len(column) or len(untitled) < len(column):
        return None
    linked = {s.id for s in untitled
              if any(s.id in p for p in pairs)}
    plans = [s for s in untitled if s.id in linked]
    if len(plans) != len(column) or any(
            (a.id, b.id) not in pairs and (b.id, a.id) not in pairs
            for i, a in enumerate(plans) for b in plans[i + 1:]):
        return None
    x0, y0 = min(s.bounds[0] for s in plans), min(s.bounds[1] for s in plans)
    x1, y1 = max(s.bounds[2] for s in plans), max(s.bounds[3] for s in plans)
    reach = max(TITLE_REACH, TITLE_REACH_RATIO * max(s.size for s in plans))
    for t in column:
        px, py = t.point
        dx, dy = max(x0 - px, px - x1, 0.0), max(y0 - py, py - y1, 0.0)
        if (dx > 0.0) == (dy > 0.0) or dx + dy > reach:
            return None         # over a plan, off a corner, or out of reach

    column.sort(key=lambda t: t.level.key)
    settled = False
    if len(plans) == 2:
        up = _over(plans[0], plans[1], labels)
        if up:
            settled = True
            if up > 0:
                plans.reverse()
    if not settled:
        # Listed and drawn in the same order, read down the sheet or across it.
        down = y1 - y0 - max(s.bounds[3] - s.bounds[1] for s in plans) > \
            x1 - x0 - max(s.bounds[2] - s.bounds[0] for s in plans)
        plans.sort(key=lambda s: -s.bounds[3] if down else s.bounds[0])
        listed = sorted(column, key=lambda t: -t.point[1])
        order = {id(t): s for t, s in zip(listed, plans)}
        plans = [order[id(t)] for t in column]
    return list(zip(plans, column)), settled


def _chosen(storeys, plans: Sequence[Structure]) -> Optional[List[List[str]]]:
    """A person's answer to which plans are storeys of what, if it fits.

    One list of structure ids per building, bottom storey first. It has to
    account for every plan exactly once: an answer given for another version of
    the drawing must not be half applied.
    """
    try:
        groups = [[str(i) for i in g] for g in storeys if g]
    except TypeError:
        return None
    named = [i for g in groups for i in g]
    if sorted(named) != sorted(s.id for s in plans):
        return None
    return groups


def _tag_stack(specs: List["LevelSpec"]) -> None:
    """Names for storeys put in order by hand, keeping those the drawing gives."""
    keys = [s.tag.key if s.tag is not None else None for s in specs]
    if None not in keys and all(a < b for a, b in zip(keys, keys[1:])):
        return
    first = next(((n, k) for n, k in enumerate(keys)
                  if k is not None and float(k).is_integer() and k < 90), (0, 0.0))
    for n, spec in enumerate(specs):
        key = float(first[1] + n - first[0])
        if spec.tag is None or spec.tag.key != key:
            spec.tag = LevelTag(key=key, name=_canonical(key), source="confirmed")


def infer(structures: Sequence[Structure], labels: Sequence, *,
          wall_height: float, storeys=None,
          rises: Optional[Dict[str, Tuple[float, str]]] = None) -> LevelPlan:
    """Group structures into buildings and storeys, or say it cannot.

    ``storeys`` is a person's own answer (see ``_chosen``) and outranks
    everything the drawing says. ``rises`` is the storey height each structure's
    stairs give (see :func:`modules.recon.stairs.rises`).
    """
    from .ir import LEVELS_AMBIGUOUS, LEVELS_RESOLVED, LEVELS_SINGLE

    titles = collect_titles(labels)
    associate(titles, structures)
    review: List[Dict[str, object]] = []
    dropped: List[Tuple[Structure, str]] = []

    level_of: Dict[str, LevelSpec] = {}
    building_of: Dict[str, Optional[str]] = {}
    for s in structures:
        mine = [t for t in titles if t.structure_id == s.id]
        levels = [t for t in mine if t.level is not None]
        blds = sorted({t.building for t in mine if t.building})
        building_of[s.id] = blds[0] if len(blds) == 1 else None
        if len(blds) > 1:
            review.append({"code": "CONFLICTING_BUILDING_TITLES",
                           "message": "%s is titled as more than one building (%s)"
                                      % (s.id, ", ".join(blds)),
                           "structures": [s.id]})
        keys = sorted({(t.level.kind, t.level.key) for t in levels})
        spec = LevelSpec(structure=s, tag=None)
        if len(keys) == 1:
            t = levels[0]
            spec.tag, spec.designation, spec.title = t.level, "title", t.text
            spec.evidence.append("titled %r" % t.text)
        elif len(keys) > 1:
            review.append({"code": "CONFLICTING_LEVEL_TITLES",
                           "message": "%s carries titles naming different storeys (%s)"
                                      % (s.id, "; ".join(t.text for t in levels)),
                           "structures": [s.id]})
            spec.evidence.append("conflicting level titles ignored")
        if spec.tag is None:
            lt = _layer_tag(s)
            if lt is not None:
                spec.tag, spec.designation = lt, "layer"
                spec.evidence.append("wall layers carry the %s designation" % lt.name)
        level_of[s.id] = spec

    # Views that are not plans contribute no building.
    plans: List[Structure] = []
    for s in structures:
        tag = level_of[s.id].tag
        if tag is not None and tag.kind in ("elevation", "section"):
            dropped.append((s, "titled as an %s, not a plan" % tag.kind))
            continue
        if tag is not None and tag.kind == "site":
            level_of[s.id].tag = None
            level_of[s.id].evidence.append("drawn on the site plan")
        plans.append(s)

    by_id = {s.id: s for s in plans}
    congruent: List[Dict[str, object]] = []

    def congruent_pairs(ids: Sequence[str]) -> Dict[Tuple[str, str], float]:
        out: Dict[Tuple[str, str], float] = {}
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                sa, sb = by_id[a], by_id[b]
                small, big = sorted((sa.region.area, sb.region.area))
                if big <= 0 or small / big < CONGRUENT_IOU:
                    continue        # areas alone rule congruence out
                iou, _ = congruence(sa, sb)
                if iou >= CONGRUENT_IOU:
                    out[(a, b)] = iou
        return out

    buildings: List[BuildingSpec] = []
    ambiguous = False

    chosen = _chosen(storeys, plans) if storeys else None
    if storeys and chosen is None:
        review.append({
            "code": "STOREYS_NOT_APPLIED",
            "message": "the floors set by hand do not match the plans in this "
                       "drawing, so they were not used",
            "structures": [s.id for s in plans]})
    for ids in chosen or ():
        specs = [level_of[i] for i in ids]
        if len(specs) > 1:
            _tag_stack(specs)
        for spec in specs:
            spec.designation = "confirmed"
            spec.evidence.append("floor order set by hand")
        named = {building_of[i] for i in ids} - {None}
        buildings.append(BuildingSpec(
            levels=specs, designation=named.pop() if len(named) == 1 else None))

    # -- a sheet that names its floors in the title block ---------------------
    if chosen is None:
        bare_plans = [s for s in plans if level_of[s.id].tag is None]
        block = title_block(titles, bare_plans,
                            congruent_pairs([s.id for s in bare_plans]), labels) \
            if len(bare_plans) > 1 else None
        if block is not None:
            pairs_named, settled = block
            for s, t in pairs_named:
                spec = level_of[s.id]
                t.structure_id, t.rejected = s.id, ""
                spec.tag, spec.designation, spec.title = t.level, "title", t.text
                spec.evidence.append("named %r in the sheet's title block" % t.text)
                spec.evidence.append(
                    "order read from the rooms the plans show below them or in "
                    "double height" if settled else
                    "order assumed from the title block's own")
            if not settled:
                ambiguous = True
                review.append({
                    "code": "STOREY_ORDER_ASSUMED",
                    "message": "the sheet names %s but not which plan is which; they "
                               "were taken in the order listed. Check the floor order"
                               % " and ".join(repr(t.text) for _s, t in pairs_named),
                    "structures": [s.id for s, _t in pairs_named]})

    # -- group into buildings ------------------------------------------------
    groups: Dict[Optional[str], List[str]] = {}
    for s in plans if chosen is None else ():
        groups.setdefault(building_of[s.id], []).append(s.id)

    for designation in sorted(groups, key=lambda d: (d is None, d or "")):
        ids = groups[designation]
        titled = [i for i in ids if level_of[i].tag is not None]
        untitled = [i for i in ids if level_of[i].tag is None]

        stack: List[str] = []
        keys = [level_of[i].tag.key for i in titled]
        if len(titled) >= 2 and len(set(keys)) == len(keys):
            stack = sorted(titled, key=lambda i: level_of[i].tag.key)
        elif len(titled) >= 2:
            review.append({
                "code": LEVELS_AMBIGUOUS,
                "message": "plans %s are titled with the same storey more than "
                           "once; they are kept as separate buildings"
                           % ", ".join(titled),
                "structures": list(titled)})
            ambiguous = True
            untitled = untitled + titled
            titled = []
        elif len(titled) == 1:
            stack = titled

        singles = list(untitled)
        if designation is not None and not stack and len(singles) > 1:
            review.append({
                "code": LEVELS_AMBIGUOUS,
                "message": "%s has %d plans and nothing saying which storey "
                           "each is" % (designation, len(singles)),
                "structures": list(singles)})
            ambiguous = True

        if stack:
            b = BuildingSpec(levels=[level_of[i] for i in stack],
                             designation=designation)
            if len(stack) > 1:
                b.evidence.append("%d plans titled as distinct storeys: %s" % (
                    len(stack), ", ".join(repr(level_of[i].title or level_of[i].tag.name)
                                          for i in stack)))
            buildings.append(b)

        # Untitled plans congruent with anything else in the group cannot be
        # placed: they are either storeys of it or its twin.
        pool = stack + singles
        pairs = congruent_pairs(pool) if len(pool) > 1 else {}
        flagged = set()
        for (a, b_id), iou in sorted(pairs.items()):
            if a in singles or b_id in singles:
                flagged.update(x for x in (a, b_id) if x in singles)
                congruent.append({"structures": [a, b_id], "iou": round(iou, 3)})
        if flagged:
            ambiguous = True
            members = sorted({x for pair in congruent for x in pair["structures"]
                              if x in pool})
            review.append({
                "code": LEVELS_AMBIGUOUS,
                "message": "plans %s repeat the same floor plate (footprint IoU "
                           "%s) with no title or layer saying whether they are "
                           "storeys of one building or separate buildings; they "
                           "are kept apart as drawn"
                           % (", ".join(members),
                              ", ".join("%.2f" % c["iou"] for c in congruent
                                        if set(c["structures"]) <= set(members))),
                "structures": members})

        for i in singles:
            spec = level_of[i]
            b = BuildingSpec(levels=[spec], designation=designation)
            if i in flagged:
                b.ambiguous_with = sorted(
                    {x for c in congruent for x in c["structures"]
                     if i in c["structures"] and x != i})
                b.confidence = 0.5
                b.evidence.append("repeated floor plate; storey relationship "
                                  "undetermined")
            buildings.append(b)

    # -- storeys: order, elevation, registration ------------------------------
    for b in buildings:
        _place_levels(b, wall_height, review, labels, rises or {})
        b.evidence.insert(0, "wall network %s" % ", ".join(
            l.structure.id for l in b.levels))
        if b.designation:
            b.evidence.append("designated %r in the drawing" % b.designation)

    storeyed = [l for b in buildings for l in b.levels if l.tag is not None]
    bare = [l for b in buildings for l in b.levels
            if l.tag is None and not b.ambiguous_with]
    if storeyed and bare:
        review.append({
            "code": "UNDESIGNATED_PLANS",
            "message": "%s carry no storey designation while other plans do; "
                       "they are treated as separate single-storey buildings"
                       % ", ".join(l.structure.id for l in bare),
            "structures": [l.structure.id for l in bare]})

    # Order: largest building first, stable by structure id.
    buildings.sort(key=lambda b: (-sum(l.structure.floor_area for l in b.levels),
                                  b.levels[0].structure.id))

    named_levels = [t for t in titles if t.level is not None and not t.rejected
                    and t.level.kind in ("level", "roof", "typical")]
    if len(plans) == 1 and len({t.level.key for t in named_levels}) > 1:
        review.append({
            "code": "LEVEL_TITLES_WITHOUT_PLANS",
            "message": "the drawing titles %d storeys but only one plan was "
                       "reconstructed" % len({t.level.key for t in named_levels})})

    multi = any(len(b.levels) > 1 for b in buildings)
    if ambiguous:
        status = LEVELS_AMBIGUOUS
        reason = "the drawing does not establish how its plans relate as storeys"
    elif multi:
        status = LEVELS_RESOLVED
        reason = "storeys identified from %s" % ", ".join(sorted({
            l.designation for b in buildings for l in b.levels if len(b.levels) > 1}))
    else:
        status = LEVELS_SINGLE
        reason = ("one plan" if len(plans) == 1 else
                  "%d separate single-storey structures" % len(plans))

    return LevelPlan(
        buildings=buildings, status=status, reason=reason, review=review,
        dropped=dropped,
        detail={
            "titles": [t.as_dict() for t in titles],
            "congruent": congruent,
            "structures": [{
                "id": s.id,
                "bounds": [round(v, 3) for v in s.bounds],
                "enclosed_m2": round(s.enclosed_area, 2),
                "walls": len(s.walls),
                "rooms": len(s.rooms),
                "level": level_of[s.id].tag.as_dict() if level_of[s.id].tag else None,
                "building": building_of[s.id],
            } for s in structures],
        })


def _elevations(levels: Sequence[LevelSpec], ground: int, wall_height: float,
                written: Dict[int, Tuple[float, str]],
                climbs: Dict[int, Tuple[float, str]] = {}) -> List[float]:
    """Every storey's elevation: as written, or one storey height further on.

    That height is what the storey's stairs climb, when they say.
    """
    def height(n: int) -> float:
        return climbs[n][0] if n in climbs else wall_height
    out = [0.0] * len(levels)
    for n in range(ground + 1, len(levels)):
        out[n] = written[n][0] if n in written else out[n - 1] + height(n - 1)
    for n in range(ground - 1, -1, -1):
        out[n] = written[n][0] if n in written else out[n + 1] - height(n)
    return [round(v, 4) for v in out]


def _climbed(n: int, ground: int, written: Dict[int, Tuple[float, str]],
             climbs: Dict[int, Tuple[float, str]]) -> bool:
    """Whether stated heights lead all the way from storey ``n`` to a known one."""
    step = -1 if n > ground else 1
    while n != ground and n not in written:
        if (n - 1 if step < 0 else n) not in climbs:
            return False
        n += step
    return True


def _place_levels(b: BuildingSpec, wall_height: float,
                  review: List[Dict[str, object]], labels: Sequence = (),
                  rises: Dict[str, Tuple[float, str]] = {}) -> None:
    """Order a building's storeys, give each an elevation and a placement."""
    levels = b.levels
    for spec in levels:
        spec.evidence.append("wall height %.2f m is assumed: a plan does not show it"
                             % wall_height)
    if len(levels) == 1:
        spec = levels[0]
        spec.index, spec.elevation, spec.placement = 0, 0.0, (0.0, 0.0)
        spec.name = spec.tag.name if spec.tag else "Level 0"
        if spec.tag is not None and spec.tag.key < 0:
            spec.index = int(round(spec.tag.key))
        spec.evidence.append("single storey of this building")
        return

    levels.sort(key=lambda l: l.tag.key)
    ground = next((n for n, l in enumerate(levels) if l.tag.key >= 0), 0)
    base = levels[ground]
    written = written_elevations(levels, ground, labels, review)
    # The top storey has nothing above it for its stairs to give a height to.
    climbs = {n: rises[l.structure.id] for n, l in enumerate(levels[:-1])
              if l.structure.id in rises}
    elevations = _elevations(levels, ground, wall_height, written, climbs)
    if any(b <= a for a, b in zip(elevations, elevations[1:])):
        # An assumed height under a written one that leaves no room for it.
        written, elevations = {}, _elevations(levels, ground, wall_height, {}, climbs)
    for n, spec in enumerate(levels):
        spec.index = n - ground
        spec.elevation = elevations[n]
        spec.name = spec.tag.name
        if n in written and n + 1 in written:
            spec.height = round(elevations[n + 1] - elevations[n], 4)
            spec.evidence = [e for e in spec.evidence if "is assumed" not in e]
            spec.evidence.append("storey height %.3f m, from the floor levels "
                                 "written on the plans" % spec.height)
        elif n in climbs and abs(elevations[n + 1] - elevations[n] - climbs[n][0]) < 1e-3:
            spec.height = climbs[n][0]
            spec.evidence = [e for e in spec.evidence if "is assumed" not in e]
            spec.evidence.append("storey height %.3f m, from its stairs: %s"
                                 % climbs[n])
        if n in written and spec.index != 0:
            spec.elevation_source = "measured"
            spec.evidence.append("elevation %.3f m above the ground floor, from %s"
                                 % (spec.elevation, written[n][1]))
        elif spec.index != 0 and _climbed(n, ground, written, climbs):
            spec.elevation_source = "stairs"
            spec.evidence.append("elevation %.3f m above the ground floor, from the "
                                 "risers of the stairs between" % spec.elevation)
        elif spec.index != 0:
            # Most plans do not state their level heights, and then this is a
            # stack of equal storeys, not a measurement. Say which it is: a
            # user told "First floor at 3.00 m" is entitled to assume the
            # drawing said so.
            spec.elevation_source = "estimated"
            spec.evidence.append(
                "elevation %.3f m estimated from the %.3f m storey height; "
                "the drawing states no level heights"
                % (spec.elevation, wall_height) if not written else
                "elevation %.3f m estimated from the %.3f m storey height; "
                "the drawing does not state this storey's level"
                % (spec.elevation, wall_height))
        if spec is base:
            spec.placement = (0.0, 0.0)
            spec.evidence.append("reference storey for placement")
            continue
        shift, score, agreed = register(base.structure, spec.structure)
        spec.placement = (round(shift[0], 4), round(shift[1], 4))
        spec.confidence = round(max(0.0, min(1.0, score)), 3)
        spec.evidence.append("registered over %s by wall correlation "
                             "(score %.2f)" % (base.name, score))
        if agreed > 0.0:
            spec.evidence.append(
                "placed to the millimetre: at least %.1f m of wall in each "
                "direction carries on from %s" % (agreed, base.name))
        else:
            spec.evidence.append(
                "placed to the nearest few centimetres: too little wall "
                "carries on from %s to place it exactly" % base.name)
        if score < MIN_REGISTRATION:
            review.append({
                "code": "LOW_LEVEL_REGISTRATION",
                "message": "%s could not be reliably placed over %s (score %.2f); "
                           "its position in 3D may be wrong" % (spec.name, base.name, score),
                "structures": [spec.structure.id, base.structure.id]})
