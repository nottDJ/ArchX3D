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
* One plan can stand for many storeys: ``TYPICAL FLOOR PLAN (1ST TO 9TH
  FLOOR)`` is nine. It becomes one storey each, all with that plan's geometry
  (see :mod:`modules.recon.storey_titles` for how the title is read, and
  :func:`_storeys_of` for how several titles settle one another). A typical
  plan that does not say which floors it is fills the ones the other titles
  leave open between them; with nothing to bound it, it is built once. Both
  are guesses and are put to the user.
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
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Sequence, Tuple

from . import storey_titles as T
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

_ORDINALS = T.ORDINALS
#: Longest first, so "TWENTY FIRST" is never read as "FIRST".
_ORDINAL = "|".join(sorted(_ORDINALS, key=len, reverse=True))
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
                   r"PIANO|KORRUSE|KORRUS|ANDAR|PAVIMENTO|NIVEAU|NIVEL|LIVELLO)")
_FOREIGN_ORDINALS = T.FOREIGN_ORDINALS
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
    kind: str = "level"        # level | roof | typical | sheet | site | elevation | section
    text: str = ""
    source: str = "title"      # title | layer
    #: Every storey the plan stands for, when the title names more than one or
    #: calls the plan typical. Lowest first; ``key`` is the first of them.
    storeys: Tuple[float, ...] = ()
    #: ``"odd"`` or ``"even"`` for a typical plan of only those floors.
    parity: str = ""
    #: The word that named a storey whose place depends on what else is drawn:
    #: a stilt floor is the ground floor unless a ground floor is drawn too.
    slot: str = ""
    #: How many storeys the title spans, when that was too many to believe.
    written: int = 0

    @property
    def top(self) -> bool:
        """At the top whatever the storeys below are numbered: roof, attic."""
        return self.kind == "roof" or self.slot in ("attic", "penthouse")

    @property
    def rank(self) -> float:
        """Where it sorts. A 99th floor is still below the roof."""
        return self.key + (1000.0 if self.top else 0.0)

    @property
    def numbered(self) -> bool:
        """Whether ``key`` is a storey number, not a place between two."""
        return not self.top and float(self.key).is_integer() and \
            self.kind != "typical" and not self.slot

    def as_dict(self) -> dict:
        out = {"key": self.key, "name": self.name, "kind": self.kind,
               "text": self.text, "source": self.source}
        if self.storeys:
            out["storeys"] = list(self.storeys)
        return out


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


def _storey_name(key: float) -> str:
    """What a numbered storey, or one between two of them, is called."""
    if key < 0 and float(key).is_integer():
        n = int(round(-key))
        return "Basement" if n <= 1 else "Basement %d" % n
    if key == 0:
        return "Ground floor"
    if PODIUM < key < PODIUM + 0.2:
        return "Podium %d" % round((key - PODIUM) * 1000)
    if key != int(key):
        return "Mezzanine"
    n = int(key)
    if n <= 12:
        return "%s floor" % next(k for k, v in _ORDINALS.items() if v == n).title()
    ending = "th" if 10 < n % 100 < 14 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return "%d%s floor" % (n, ending)


def _canonical(key: float) -> str:
    if key >= 99:
        return "Roof"
    if key >= 98:
        return "Attic"
    return _storey_name(key)


#: Where storeys without a number stand among those with one.
UPPER_GROUND, MEZZANINE, PODIUM = 0.3, 0.5, 0.6
PENTHOUSE, ATTIC, ROOF = 97.0, 98.0, 99.0

#: What stands on a roof, from the bottom up. A sheet set draws several of
#: them, and each of its plans would otherwise claim to be the one roof.
_ROOFS = (("lower roof", r"LOWER (?:ROOF|TERRACE)", "Lower roof"),
          ("terrace", r"TERRACE", "Terrace"),
          ("headroom", r"HEADROOM|HEAD ROOM|MUMTY|STAIR CABIN", "Headroom"),
          ("machine room", r"MACHINE ROOM|LMR", "Machine room"),
          ("tank", r"OHT|(?:OVERHEAD|OVER HEAD|WATER) TANK", "Tank"),
          ("roof", r"ROOF", "Roof"),
          ("upper roof", r"UPPER (?:ROOF|TERRACE)|TOP ROOF", "Upper roof"))
_ROOF_ORDER = ["lower roof", "terrace", "headroom", "machine room", "tank", "roof", "upper roof"]

_ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5}
_WHICH = r"(?:\d|I{1,3}|IV|V)"


def _which(word: Optional[str]) -> int:
    return 1 if not word else _ROMAN.get(word) or int(word)


def _place_word(s: str, has_plan: bool) -> Optional[Tuple[float, Optional[str], str, str]]:
    """``(key, name, kind, slot)`` for a storey named by a word, not a number."""
    storey = bool(re.search(_STOREY, s))
    m = re.search(r"\bBASEMENT(?: %s)?(?: (%s))?\b" % (_STOREY, _WHICH), s) or \
        re.search(r"\b(%s) BASEMENT\b" % _WHICH, s)
    if m:
        n = _which(m.group(1))
        ordinal = re.search(r"\b(?:(\d)(?:ST|ND|RD|TH)|(%s)) BASEMENT\b" % _ORDINAL, s)
        if ordinal:
            n = int(ordinal.group(1) or _ORDINALS[ordinal.group(2)])
        elif not m.group(1) and re.search(r"\b(?:LOWER|SUB) BASEMENT\b", s):
            return -2.0, "Lower basement", "level", ""
        elif not m.group(1) and re.search(r"\bUPPER BASEMENT\b", s):
            return -1.0, "Upper basement", "level", ""
        return -float(max(n, 1)), None, "level", ""
    if re.search(r"\bCELLAR\b", s):
        return -1.0, None, "level", ""
    if re.search(r"\bLOWER GROUND\b", s):
        return -0.5, "Lower ground floor", "level", ""
    if re.search(r"\bUPPER GROUND\b", s):
        return UPPER_GROUND, "Upper ground floor", "level", ""
    if re.search(r"\bSTILT\b", s):
        return 0.0, "Stilt floor", "level", "stilt"
    m = re.search(r"\bPODIUM(?: %s)?(?: (%s))?\b" % (_STOREY, _WHICH), s)
    if m and (storey or has_plan):
        if not m.group(1):
            return PODIUM, "Podium", "level", "podium"
        return PODIUM + _which(m.group(1)) / 1000.0, None, "level", "podium"
    m = re.search(r"\bPARKING %s(?: P?(\d))?\b" % _STOREY, s) or \
        re.search(r"\b(?:LEVEL|FLOOR) P(\d)\b", s)
    if m:
        if m.group(1):
            return -float(m.group(1)), "Parking %s" % m.group(1), "level", "parking level"
        return 0.0, "Parking floor", "level", "parking"
    if re.search(r"\bGROUND %s\b" % _STOREY, s) or \
            (has_plan and re.search(r"\bGF\b|\bGROUND\b", s)):
        return 0.0, None, "level", ""
    m = re.search(r"\bMEZZ(?:ANINE)?(?: %s)?(?: (%s))?\b" % (_STOREY, _WHICH), s)
    if m:
        n = _which(m.group(1))
        return MEZZANINE + (n - 1) / 1000.0, None if n == 1 else "Mezzanine %d" % n, "level", ""
    m = re.search(r"\b(LOWER |UPPER )?PENTHOUSE(?: (?:%s ?)?(%s)\b)?" % (_STOREY, _WHICH), s)
    if m and (storey or has_plan or len(s.split()) <= 2):
        n = 2 if m.group(1) == "UPPER " else _which(m.group(2))
        return PENTHOUSE + (n - 1) / 1000.0, "Penthouse" if n == 1 and not m.group(1) else \
            "Penthouse %d" % n, "level", "penthouse"
    return None


def _roof_word(s: str, has_plan: bool) -> Optional[Tuple[float, Optional[str], str, str]]:
    if not (has_plan or re.search(_STOREY, s)):
        return None
    for slot, pattern, _name in sorted(_ROOFS, key=lambda r: -len(r[0])):
        if re.search(r"\b(?:%s)\b" % pattern, s):
            return ROOF, "Roof", "roof", slot
    if re.search(r"\b(?:ATTIC|LOFT)\b", s):
        return ATTIC, "Attic", "level", "attic"
    return None


#: Storeys a building has one of, somewhere among the numbered ones.
_ONCE = re.compile(r"\b(REFUGE|SERVICE|MECHANICAL|TRANSFER|PLANT ROOM|AMENITY|AMENITIES) %s\b"
                   % _STOREY)
#: And ones that stand at the entrance, whatever the ground is called.
_ENTRANCE = re.compile(r"\b(MAIN|ENTRY|ENTRANCE|LOBBY|STREET) %s\b" % _STOREY)


def parse_level(text: str) -> Optional[LevelTag]:
    """Read a storey designation out of a plan title, or ``None``.

    Only title-shaped text qualifies: short, not a construction note, and
    either naming a plan or naming a storey outright.
    """
    s = _norm(text)
    if not s:
        return None
    s = re.sub(r"\bSCALE\b.*$", "", s).strip()
    if not s:
        return None

    def tag(key: float, name: Optional[str] = None, kind: str = "level", **more) -> LevelTag:
        return LevelTag(key=key, name=name or _canonical(key), kind=kind,
                        text=text.strip(), **more)

    stated = T.read(text)
    if stated is not None:
        rest = stated.rest
        if _NOT_A_TITLE.search(rest) or len(rest.split()) > 8 or \
                re.search(r"\b(?:SECTION(?:AL)?|ELEVATIONS?|STAIRS?|STAIRCASE|LIFT|SHAFT|"
                          r"TOILETS?|DOORS?|WINDOWS?|UNIT PLANS?)\b", rest):
            stated = None
            if len(s.split()) > 8 or _NOT_A_TITLE.search(s):
                return None
        elif stated.several_plans:
            return tag(0.0, "Several plans", "sheet")
        elif stated.storeys:
            keys = tuple(float(v) for v in stated.storeys)
            if re.search(r"\bPODIUM\b", rest) and min(keys) > 0 and max(keys) < 20 and \
                    not re.search(r"\d(?:ST|ND|RD|TH)\b", T.fold(text)):
                # "PODIUM LEVELS 1 TO 4" counts podiums, under the 1st floor.
                keys = tuple(PODIUM + k / 1000.0 for k in keys)
            return tag(keys[0], _storey_name(keys[0]), storeys=keys, parity=stated.parity,
                       written=stated.written)
        else:
            found = _place_word(rest, True) or _roof_word(rest, True)
            if found is not None and found[3] not in ("parking",):
                key, name, kind, slot = found
                return tag(key, name, kind, slot=slot)
            return tag(1.5, "Typical floor", "typical", parity=stated.parity)

    words = s.split()
    if len(words) > 8:
        return None
    if _NOT_A_TITLE.search(s):
        return None
    has_plan = bool(re.search(_PLAN_WORDS, s))

    if re.search(r"\bELEVATIONS?\b", s) and not re.search(_STOREY, s):
        return tag(0, "Elevation", "elevation")
    if re.search(r"\bSECTION(AL)?\b", s):
        return tag(0, "Section", "section")

    # "LEVEL -1", and not "LEVEL - 1" or "LEVEL-1", is below the ground.
    if re.search(r"\b(?:LEVEL|FLOOR|NIVEAU|NIVEL|LIVELLO|PLANTA|PISO|PIANO|ETAGE) -(\d)\b(?!\d)",
                 T.fold(text)):
        m = re.search(r" -(\d)\b", T.fold(text))
        return tag(-float(m.group(1)))

    number = _number_of(s, has_plan, words)
    if number is not None and not re.search(r"\bBASEMENT\b", s) and \
            (_roof_word(s, has_plan) is None or _WITH_TERRACE.search(T.fold(text))):
        placed = _place_word(s, has_plan)
        if placed is None or placed[3] in ("stilt", "podium", "parking"):
            return tag(number)          # "PODIUM FLOOR PLAN (2ND FLOOR)"
    placed = _place_word(s, has_plan) or _roof_word(s, has_plan)
    if placed is not None:
        key, name, kind, slot = placed
        return tag(key, name, kind, slot=slot)
    m = _ONCE.search(s)
    if m:
        return tag(1.5, "%s floor" % m.group(1).capitalize(), "typical", slot="once")
    if _ENTRANCE.search(s):
        return tag(0.0, "%s floor" % _ENTRANCE.search(s).group(1).capitalize(), slot="entrance")
    if re.search(r"\bGARDEN (?:LEVEL|LVL)\b", s):
        return tag(-0.5, "Garden level")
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
            return tag(1.0, "Upper floor", slot="upper")
        if re.search(r"\bLOWER %s\b" % _STOREY, s):
            return tag(0.0, "Lower floor", slot="lower")
        if re.search(r"\b(?:MIDDLE|MID|INTERMEDIATE) %s\b" % _STOREY, s):
            return tag(MEZZANINE, "Middle level")
        if re.search(r"\b(SITE|LOCATION|KEY|LAYOUT)\b", s):
            return tag(0.0, "Site plan", "site")
    foreign = _parse_foreign(s, has_plan)
    if foreign is not None:
        key, name, kind = foreign
        return tag(key, name, kind, slot="attic" if key == ATTIC else "")
    return None


#: A floor drawn together with its terrace is that floor, not the roof.
_WITH_TERRACE = re.compile(r"(?:&|/|,|\+|\bAND\b)\s*(?:OPEN )?(?:TERRACE|ROOF)\b")


def _number_of(s: str, has_plan: bool, words: Sequence[str]) -> Optional[float]:
    """The one storey a title numbers in English, by ordinal."""
    m = re.search(r"\b(%s) %s\b" % (_ORDINAL, _STOREY), s)
    if m:
        return float(_ORDINALS[m.group(1)])
    # "FLOOR - FIRST": the way a title block's form is filled in.
    m = re.search(r"\b%s (%s|GROUND)\b" % (_STOREY, _ORDINAL), s)
    if m and (has_plan or len(words) == 2):
        return float(_ORDINALS.get(m.group(1), 0))
    m = re.search(r"\b(\d{1,3}) ?(?:ST|ND|RD|TH) %s\b" % _STOREY, s)
    if m and int(m.group(1)) <= T.MAX_STOREY:
        return float(int(m.group(1)))
    return None


def parse_building(text: str) -> Optional[str]:
    """A building designation such as ``BLOCK A`` or ``TOWER 2``, or ``None``.

    Land-record references (``BLOCK NO. 10, T.S. NO. 78``) share the vocabulary
    and are excluded: they name a parcel, not a structure.
    """
    s = _norm(text)
    if not s or _SURVEY.search(s) or len(s.split()) > 10:
        return None
    m = _BUILDING.search(T.fold(text).replace(".", " ").replace("-", " "))
    if not m:
        return None
    word = {"BLDG": "BUILDING"}.get(m.group(1), m.group(1))
    names = [m.group(2)] + re.findall(r"\b([A-Z]|\d{1,3})\b", m.group(3))
    return "%s %s" % (word, " & ".join(names))


#: A designation of one building, or of several alike: ``TOWER A & B``.
_BUILDING = re.compile(
    r"\b(BLOCK|BLDG|BUILDING|TOWER|WING)(?:S\b)?\s+(?:NO\s+)?([A-Z]|\d{1,3})\b"
    r"((?:\s*(?:&|,|/|\bAND\b)\s*(?:[A-Z]|\d{1,3})\b(?!\s*(?:FLOORS?|LEVELS?|BHK)\b))*)")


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
    joined, spent = _joined_lines(labels)
    for t, text, extent in joined + [(t, t.text, _extent(t)) for t in labels
                                     if t.id not in spent]:
        level = parse_level(text)
        building = parse_building(text)
        if level is None and building is None:
            continue
        sheet = level is not None and level.kind == "sheet"
        out.append(Title(label_id=t.id, text=text.strip(), extent=extent,
                         height=max(t.height, 1e-6), point=t.point,
                         level=level, building=building,
                         rejected="it names several plans, not one of them" if sheet else ""))
    _reject_schedules(out)
    return out


def _extent(t) -> Tuple[float, float, float, float]:
    return t.extent or (t.point[0], t.point[1],
                        t.point[0] + max(t.height, 0.1), t.point[1] + max(t.height, 0.1))


#: A line that breaks off where the storeys of a title continue on the next.
_BREAKS_OFF = re.compile(r"(?:\b(?:TO|THRU|THROUGH|AND|FROM|TYP|TYPICAL)|[-,&/(])\W*$")


def _joined_lines(labels: Sequence) -> Tuple[List[tuple], set]:
    """Titles written on two lines, joined: ``(label, text, extent)``.

    ``TYPICAL FLOOR PLAN`` over ``(1ST TO 9TH FLOOR)`` is one title. Read
    apart, the first line does not say which storeys it means and the two look
    like rows of a floor schedule. Lines are joined only where the first one
    is unfinished: a typical plan that names no floor, or a line that breaks
    off in the middle of a range. Two rows of a schedule are neither.
    """
    def unfinished(text: str) -> bool:
        if _BREAKS_OFF.search(T.fold(text)):
            return True
        said = T.read(text)
        return said is not None and not said.several_plans and not said.storeys

    out: List[tuple] = []
    spent: set = set()
    firsts = [t for t in labels if len(t.text or "") <= 60 and unfinished(t.text)]
    if not firsts:
        return out, spent
    others = [t for t in labels if len(t.text or "") <= 60 and
              (re.search(r"\d", t.text or "") or T.read(t.text) is not None or
               parse_level(t.text) is not None)]
    for a in firsts:
        ax0, ay0, ax1, ay1 = _extent(a)
        best = None
        for b in others:
            if b is a or b.id in spent or a.id in spent:
                continue
            bx0, by0, bx1, by1 = _extent(b)
            h = max(a.height, b.height, 1e-6)
            if min(a.height, b.height) < 0.4 * h:
                continue
            below = by1 <= ay0 + 0.5 * h and ay0 - by1 <= 1.5 * h and \
                min(ax1, bx1) > max(ax0, bx0)
            beside = bx0 >= ax1 - 0.5 * h and bx0 - ax1 <= 3.0 * h and \
                min(ay1, by1) - max(ay0, by0) >= 0.5 * min(ay1 - ay0, by1 - by0)
            if not (below or beside):
                continue
            both = "%s %s" % (a.text.strip(), b.text.strip())
            said = T.read(both)
            alone = T.read(b.text)
            if said is None or len(said.storeys) < 2 or (
                    alone is None and parse_level(b.text) is not None
                    and not _BREAKS_OFF.search(T.fold(a.text))):
                continue            # the next row, naming a storey of its own
            gap = max(ay0 - by1, bx0 - ax1, 0.0)
            if best is None or gap < best[0]:
                best = (gap, b, both, (min(ax0, bx0), min(ay0, by0),
                                       max(ax1, bx1), max(ay1, by1)))
        if best is not None:
            spent.update((a.id, best[1].id))
            out.append((a, best[2], best[3]))
    return out, spent


def _reject_schedules(titles: List[Title]) -> None:
    """Floor names stacked in a column are a table, not plan titles.

    An area statement lists every storey one under another at one insertion
    x; a plan title stands alone under its plan. Two or more level
    designations in such a column are all rejected.
    """
    cands = [t for t in titles if t.level is not None and not t.rejected]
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
        # The same storey named twice is a title in two languages, not a list.
        if len({(t.level.kind, t.level.key, t.level.storeys) for t in column}) >= 2:
            for t in column:
                if id(t) not in used:
                    used.add(id(t))
                    t.rejected = _IN_SCHEDULE


def _enclosed(s: Structure) -> list:
    """Everything the walls close off: rooms, and the shafts and courtyards that
    are kept apart from them (``spaces``) because nobody lives in one."""
    return list(s.rooms) + list(getattr(s, "spaces", None) or ())


def _inside_room(point: XY, structures: Sequence[Structure]) -> bool:
    from shapely.geometry import Point, Polygon
    p = Point(*point)
    for s in structures:
        for r in _enclosed(s):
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


#: What stands in one place on every storey: a lift shaft, a stairwell. Each is
#: ``(x0, y0, x1, y1, sure)``, ``sure`` when the drawing says that is what it is
#: and not merely a small room.
Core = Tuple[float, float, float, float, bool]

_CORE = re.compile(r"\b(LIFT|ELEVATOR|ELEV|STAIR|STAIRS|STAIRCASE|STAIRWELL|SHAFT|DUCT|"
                   r"FIRE ESCAPE|TREPPE|TREPPENHAUS|AUFZUG|ESCALERA|ASCENSOR|ESCALIER|"
                   r"ASCENSEUR|SCALA|ASCENSORE|ESCADA|ELEVADOR|TRAPPENHUIS)\b")
#: A lift shaft or stairwell is this big, in square metres.
CORE_AREA = (1.0, 30.0)
#: Two storeys' cores are one core when they lie this near each other, metres.
CORE_AGREEMENT = 0.05
#: Plates this much alike in area are the same kind of storey, and their
#: outside walls can be trusted to line up.
SAME_PLATE = 0.6


def _cores(s: Structure, stairs: Sequence[Tuple[float, float, float, float]] = (),
           named: Sequence[XY] = ()) -> List[Core]:
    """The storey's possible cores. ``named`` is where the sheet writes ``LIFT``
    and the like: a note too small to be taken for a room's name still counts."""
    out: List[Core] = [(*b, True) for b in stairs]
    for r in _enclosed(s):
        if not CORE_AREA[0] <= r.area <= CORE_AREA[1]:
            continue
        xs, ys = [p[0] for p in r.polygon], [p[1] for p in r.polygon]
        sure = r.room_type in ("stair", "staircase", "shaft") or \
            bool(_CORE.search(_norm(r.label or ""))) or \
            any(min(xs) < x < max(xs) and min(ys) < y < max(ys) for x, y in named)
        if sure or r.area <= 0.5 * CORE_AREA[1]:
            out.append((min(xs), min(ys), max(xs), max(ys), sure))
    return out


def _over_cores(a: Sequence[Core], b: Sequence[Core], shift: XY) -> int:
    """How many of ``b``'s cores stand on ``a``'s: two for a sure one, else one."""
    found = 0
    for x0, y0, x1, y1, sure in b:
        for u0, v0, u1, v1, known in a:
            if max(abs(x0 + shift[0] - u0), abs(x1 + shift[0] - u1),
                   abs(y0 + shift[1] - v0), abs(y1 + shift[1] - v1)) <= CORE_AGREEMENT:
                found += 2 if sure and known else 1
                break
    return found


def register(base: Structure, other: Structure, cores: Sequence[Sequence[Core]] = ((), ())
             ) -> Tuple[XY, float, float, float]:
    """The translation that puts ``other`` over ``base``, its score, how many
    metres of wall face agree on it to the millimetre (0: none do), and how
    well the next best place would do, as a share of this one.

    Storeys share their structure — exterior walls, the stair and lift core,
    the party walls — so the walls are correlated, with the filled footprint
    added so a plan made of many identical units locks onto the whole plate
    rather than onto one unit's repeat. The integer-cell answer is then
    refined against the wall faces themselves, so the stacking error is a
    fraction of a millimetre rather than a raster cell.

    A tower and the podium under it share only the core. The most wall then
    coincides with the tower pushed into a corner of the podium, so where the
    plates differ, or agree poorly, ``cores`` have the say: the lift shafts and
    stairwells of the two storeys, which stand over one another in any building.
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
    zero = (oa[0] - ob[0], oa[1] - ob[1])
    H, W = corr.shape
    least = max(min(WA.sum(), WB.sum()), 1.0)

    def overlap(dx: int, dy: int) -> float:
        return float(walls_corr[dy % H, dx % W] / least)

    def settle(dx: int, dy: int) -> Tuple[XY, float, float]:
        shift = (zero[0] + dx * res, zero[1] + dy * res)
        shift, agreed = _refine(base.walls, other.walls, shift, tol=max(res * 2.0, 0.2))
        return shift, overlap(dx, dy), agreed

    found = settle(dx, dy)
    rival = _rival(corr, dx, dy, max(1, int(round(RIVAL_APART / res))))
    ca, cb = cores
    alike = _alike(base, other)
    if ca and cb and (found[1] < 0.8 or not alike):
        votes = _over_cores(ca, cb, found[0])
        tried: Dict[Tuple[int, int], int] = {}
        for x0, y0, x1, y1, sure in cb:
            for u0, v0, u1, v1, known in ca:
                if abs((x1 - x0) - (u1 - u0)) > CORE_AGREEMENT or \
                        abs((y1 - y0) - (v1 - v0)) > CORE_AGREEMENT:
                    continue
                at = (u0 - x0, v0 - y0)
                cell = (int(round((at[0] - zero[0]) / res)), int(round((at[1] - zero[1]) / res)))
                if cell not in tried:
                    tried[cell] = _over_cores(ca, cb, at)
        # A plate that fits in several places as well has no say in which.
        needed = 0.0 if rival >= RIVAL_SHARE and not alike else 0.4 * found[1]
        for cell, n in sorted(tried.items(), key=lambda kv: (-kv[1], kv[0]))[:6]:
            # One small room over another is chance; a named core, or two, is not.
            if n <= votes or n < 2 or overlap(*cell) < needed:
                continue
            got = settle(*cell)
            n = _over_cores(ca, cb, got[0])
            if n > votes:
                found, votes = got, n
    return (*found, rival)


#: Another place this far off, in metres, that does nearly as well makes the
#: first one a guess.
RIVAL_APART = 1.0
RIVAL_SHARE = 0.95


def _rival(corr, dx: int, dy: int, apart: int) -> float:
    """The best correlation further than ``apart`` cells away, over the best."""
    import numpy as np
    H, W = corr.shape
    best = float(corr[dy % H, dx % W])
    if best <= 0:
        return 1.0
    rest = corr.copy()
    ys = np.arange(dy - apart, dy + apart + 1) % H
    xs = np.arange(dx - apart, dx + apart + 1) % W
    rest[np.ix_(ys, xs)] = 0.0
    return float(rest.max()) / best


def _alike(a: Structure, b: Structure) -> bool:
    small, big = sorted((a.region.area, b.region.area))
    return big > 0 and small / big >= SAME_PLATE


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
    r"(?P<prefix>%s|%s|%s)?\s*[:=@]?\s*(?:(?P<sign>[+\u00b1])\s*|(?P<minus>[\-\u2212]))?"
    r"(?P<value>\d+'\s*-?\s*\d+(?:\s+\d+/\d+)?\"|\d+(?:[.,]\d+)?)\s*(?P<unit>MM|M)?\.?"
    r"(?:\s*(?P<suffix>%s|%s|%s)(?![A-Z0-9]))?"
    % ((_FLOOR_MARK, _SLAB_MARK, _PLAIN_MARK) * 2))


def parse_mark(text: str, *, within: bool = False) -> Optional[Tuple[float, int]]:
    """A floor level written on a plan, as ``(metres, rank)``.

    Rank 0 names a finished floor (``FFL +3.150``), 1 a structural one
    (``SSL +3.100``), 2 is a bare mark (``+3.150``, ``+3.00 LVL``). A bare
    number counts only with a sign and written the way levels are, to two or
    three decimals or in feet and inches: ``3150`` is a dimension, ``+3.150``
    is a level. ``within`` also finds a mark inside a longer text, such as a
    title.
    """
    return next(iter(_marks(text, within=within)), None)


def _marks(text: str, *, within: bool) -> List[Tuple[float, int]]:
    """Every floor level in a text, in the order written; see :func:`parse_mark`."""
    from .dimensions import parse, plain
    s = re.sub(r"%%[pP]", "\u00b1", text or "")
    s = plain(re.sub(r"[()\[\]]", " ", s))
    out: List[Tuple[float, int]] = []
    for m in ([_MARK.fullmatch(s)] if not within else _MARK.finditer(s)):
        if m is None:
            continue
        word = m.group("prefix") or m.group("suffix")
        sign, number = m.group("sign") or m.group("minus"), m.group("value")
        rank = 2
        if word:
            rank = 0 if re.fullmatch(_FLOOR_MARK, word) else \
                1 if re.fullmatch(_SLAB_MARK, word) else 2
        if within and not (rank < 2 or sign):
            continue
        if "'" in number:
            written = parse(number)
            if written is None or not (sign or word):
                continue
            value = written.value * 0.0254
        else:
            decimals = re.split(r"[.,]", number)
            value = float(number.replace(",", "."))
            if len(decimals) == 2 and m.group("unit") != "MM" and (
                    len(decimals[1]) in (2, 3) or word and sign):
                pass                                    # metres, as levels are written
            elif len(decimals) == 1 and m.group("unit") == "MM" or \
                    len(decimals) == 1 and rank < 2 and (value == 0 or value >= 100) or \
                    len(decimals) == 1 and word and sign and (value == 0 or value >= 1000):
                value *= 0.001                          # FFL 3150, +6400 LVL
            else:
                continue
            if not (sign or word):
                continue
        out.append((-value if sign in ("-", "\u2212") else value, rank))
    return out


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


def _plan_marks(specs: Sequence["LevelSpec"], labels: Sequence
                ) -> Tuple[Dict[int, Tuple[float, str]], str]:
    """Floor levels written on one plan for the storeys it stands for.

    ``(by position in specs, why not)``. A typical plan carries a level for
    every storey (``+3.00, +6.00, +9.00``), or its first and last, or only its
    first. Any other number of levels says nothing about which is which.
    """
    base = specs[0]
    titled = [v for v, _r in _marks(base.title or "", within=True)]
    if titled:
        values, why = titled, "its title %r" % base.title
    else:
        x0, y0, x1, y1 = base.structure.bounds
        ranked: Dict[int, List[float]] = {}
        for t in labels:
            if not (x0 - MARK_REACH <= t.point[0] <= x1 + MARK_REACH and
                    y0 - MARK_REACH <= t.point[1] <= y1 + MARK_REACH):
                continue
            got = _marks(t.text, within=False)
            if not got:
                several = _marks(t.text, within=True)
                got = several if len(several) >= 2 else []
            for value, rank in got:
                ranked.setdefault(rank, []).append(value)
        if not ranked:
            return {}, ""
        values, why = ranked[min(ranked)], "the levels marked on its plan"
    levels = sorted({round(v, 3) for v in values})
    last = len(specs) - 1
    if len(levels) == len(specs):
        return {n: (v, why) for n, v in enumerate(levels)}, ""
    if len(levels) == 2 and STOREY_BAND[0] <= (levels[1] - levels[0]) / last <= STOREY_BAND[1]:
        return {0: (levels[0], why), last: (levels[1], why)}, ""
    if len(levels) == 1:
        return {0: (levels[0], why)}, ""
    value, said = _storey_mark(base, labels)
    if value is not None:
        return {0: (value, said)}, ""
    return {}, "%d different levels are marked on it, for %d storeys" % (
        len(levels), len(specs))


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
        same = [m for m, other in enumerate(levels) if other.structure is spec.structure]
        if len(same) > 1:
            if n == same[0]:
                marks, why = _plan_marks([levels[m] for m in same], labels)
                found.update({same[k]: v for k, v in marks.items()})
                if why:
                    unclear.append("%s: %s" % (spec.tag.name, why))
            continue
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
    #: The storey this one copies, when their one plan stands for several.
    repeats: Optional["LevelSpec"] = None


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


def _tag_stack(specs: List["LevelSpec"], review: List[Dict[str, object]],
               top: Optional[int] = None) -> List["LevelSpec"]:
    """The storeys of plans put in order by hand, named as the drawing names them.

    A plan that stands for several storeys still does: the order says which
    plan is above which, not how many floors there are. Where the order given
    is the drawing's own, the storeys are the drawing's own too, so plans for
    odd and even floors go on alternating. Otherwise each plan's storeys are
    stacked together, in the order given.
    """
    if all(s.tag is not None for s in specs):
        mine: List[Dict[str, object]] = []
        storeys, _why = _storeys_of(specs, mine, top)
        if storeys is not None and [s.structure.id for s in storeys if s.repeats is None] == \
                [s.structure.id for s in specs]:
            review.extend(mine)
            return storeys
        review.extend(r for r in mine if r["code"] != "STOREYS_NOT_DRAWN")
    counts = [max(1, len(s.tag.storeys)) if s.tag is not None else 1 for s in specs]
    starts = [sum(counts[:n]) for n in range(len(specs))]
    first = next(((starts[n], s.tag.key) for n, s in enumerate(specs)
                  if s.tag is not None and float(s.tag.key).is_integer()
                  and s.tag.key < 90 and not s.tag.top), (0, 0.0))
    out: List[LevelSpec] = []
    for n, spec in enumerate(specs):
        base = None
        for k in range(counts[n]):
            key = float(first[1] + starts[n] + k - first[0])
            tag = spec.tag
            if tag is None or tag.key != key or tag.storeys:
                # A roof put on top is still a roof; it is not the tenth floor.
                keep = tag is not None and tag.top and n == len(specs) - 1 and max(counts) > 1
                if not keep:
                    tag = LevelTag(key=key, name=_canonical(key), source="confirmed")
            if base is None:
                spec.tag = tag
                base = spec
                out.append(spec)
            else:
                out.append(_copy_of(base, tag))
    return out


# ---------------------------------------------------------------------------
# Which storeys the plans of one building are
# ---------------------------------------------------------------------------

def _copy_of(original: "LevelSpec", tag: LevelTag) -> "LevelSpec":
    return LevelSpec(structure=original.structure, tag=tag,
                     designation=original.designation, title=original.title,
                     evidence=["repeats the plan of the %s" % original.tag.name.lower()],
                     repeats=original)


def _merge_tags(tags: Sequence[LevelTag]) -> Optional[LevelTag]:
    """One reading of a plan that carries several titles, or ``None``.

    Titles agree when they name the same storeys, or when one says more than
    the other: ``TYPICAL FLOOR PLAN`` beside ``1ST TO 9TH FLOOR``.
    """
    def covers(t: LevelTag) -> set:
        return set(t.storeys) or ({t.key} if t.kind != "typical" else set())
    best = max(tags, key=lambda t: (len(covers(t)), t.kind != "typical"))
    whole = covers(best)
    for t in tags:
        if t.kind != best.kind and t.kind != "typical":
            return None
        if not covers(t) <= whole:
            return None
    return best


def _names(keys: Sequence[float]) -> str:
    """Storeys for a sentence: ``first to ninth floor``."""
    keys = sorted(keys)
    said: List[str] = []
    n = 0
    while n < len(keys):
        m = n
        while m + 1 < len(keys) and keys[m + 1] - keys[m] == 1:
            m += 1
        a, b = _storey_name(keys[n]).lower(), _storey_name(keys[m]).lower()
        said += [a] if m == n else [a, b] if m == n + 1 else [
            "%s to %s" % (re.sub(r" floor$", "", a) if b.endswith(" floor") else a, b)]
        n = m + 1
    return ", ".join(said[:6]) + (" and %d more" % (len(said) - 6) if len(said) > 6 else "")


def _settle_words(specs: Sequence["LevelSpec"]) -> None:
    """Places for storeys named by a word, among the ones drawn beside them.

    ``STILT FLOOR`` is the ground floor, until the set has a ``GROUND FLOOR``
    as well; then it is the one under it. The same goes for the other words
    that take a number's place only where nothing else has it.
    """
    def others(spec, key):
        return any(o is not spec and o.tag.kind != "typical" and not o.tag.top and
                   key in (o.tag.storeys or (o.tag.key,)) for o in specs)

    def move(spec, key, name=None):
        spec.tag = replace(spec.tag, key=key, name=name or spec.tag.name)

    for spec in specs:
        slot = spec.tag.slot
        if slot == "stilt" and others(spec, 0.0):
            move(spec, -0.2)
        elif slot == "parking" and others(spec, 0.0):
            move(spec, -0.3)
        elif slot == "lower" and others(spec, 0.0):
            move(spec, -0.5)
        elif slot == "upper" and others(spec, 1.0):
            # "FIRST FLOOR" and "UPPER FLOOR" are the two floors of a house.
            move(spec, 1.0 + max(k for o in specs if o is not spec and not o.tag.top
                                 and o.tag.kind != "typical"
                                 for k in (o.tag.storeys or (o.tag.key,))))
    roofs = [s for s in specs if s.tag.kind == "roof"]
    if len(roofs) > 1 and len({s.tag.slot for s in roofs}) == len(roofs):
        for spec in roofs:
            place = _ROOF_ORDER.index(spec.tag.slot) if spec.tag.slot in _ROOF_ORDER else 5
            move(spec, ROOF + place / 100.0,
                 next((n for slot, _p, n in _ROOFS if slot == spec.tag.slot), None))


def _storeys_of(specs: Sequence["LevelSpec"], review: List[Dict[str, object]],
                top: Optional[int] = None
                ) -> Tuple[Optional[List["LevelSpec"]], str]:
    """Every storey of one building, lowest first, or ``None`` and why not.

    ``specs`` are its titled plans. One that stands for several storeys comes
    back as that many, the lowest being the plan itself and the rest marked as
    repeating it. ``top`` is the highest storey the sheet says the building has
    (``G+9``), if it says.

    Where two titles claim one storey, the narrower claim has it: a set with a
    typical plan for the 1st to 14th floors and one for the 7th means that the
    7th is different. A typical plan that names no storeys has the ones nobody
    claims.
    """
    _settle_words(specs)
    claims: Dict[int, set] = {}
    for n, spec in enumerate(specs):
        tag = spec.tag
        if tag.kind == "typical":
            claims[n] = set()
        else:
            claims[n] = {k + (1000.0 if tag.top else 0.0) for k in (tag.storeys or (tag.key,))}
        if tag.written:
            review.append({
                "code": "STOREY_COUNT_CAPPED",
                "message": "%r stands for %d storeys, which is more than are built "
                           "from one plan; the first %d were built"
                           % (tag.text, tag.written, len(tag.storeys)),
                "structures": [spec.structure.id]})

    size = {n: len(c) for n, c in claims.items()}
    shared: List[float] = []
    for key in sorted(set().union(*claims.values())):
        who = [n for n in claims if key in claims[n]]
        if len(who) < 2:
            continue
        narrow = min(size[n] for n in who)
        mine = [n for n in who if size[n] == narrow]
        if len(mine) > 1:
            return None, "the %s is titled more than once" % _claimed_name(specs, claims, key)
        if narrow > 1:
            shared.append(key)
        for n in who:
            if n != mine[0]:
                claims[n].discard(key)
                specs[n].evidence.append("the %s has a plan of its own" % _storey_name(key).lower())
    for n, spec in enumerate(specs):
        if not claims[n] and spec.tag.kind != "typical":
            return None, "every storey of %r is titled on another plan" % spec.title

    if shared:
        # Between two ranges neither is plainly the exception to the other.
        review.append({
            "code": "STOREY_TITLES_OVERLAP",
            "message": "more than one plan is titled as the %s; the plan for fewer floors "
                       "was used there. Check which plan those floors follow"
                       % _names(shared),
            "structures": [s.structure.id for s in specs if s.tag.storeys]})

    def whole(keys) -> List[int]:
        return sorted(int(k) for k in keys if float(k).is_integer() and k < 1000.0)

    taken = whole(set().union(*claims.values()))
    ground = any(-0.4 < k < 1.0 for c in claims.values() for k in c)
    below_top = max(taken, default=0)
    if top is not None and top > below_top and any(
            s.tag.kind == "typical" or (s.tag.storeys and T.read(s.title or "") and
                                        T.read(s.title or "").typical) for s in specs):
        below_top = top + 1
    start = 1 if ground else min((k for k in taken if k >= 1), default=1)
    gaps = [k for k in range(start, below_top) if k not in taken] if ground or taken else []

    typical = [n for n, s in enumerate(specs) if s.tag.kind == "typical" and s.tag.slot != "once"]
    once = [n for n, s in enumerate(specs) if s.tag.slot == "once" and s.tag.kind == "typical"]
    parities = [specs[n].tag.parity for n in typical]
    if len(set(parities)) < len(parities) or ("" in parities and len(parities) > 1):
        return None, "%d plans are titled typical and none says which floors it is" % len(typical)

    # A plan called typical that names one floor, below floors nobody drew.
    if gaps and not typical and not once:
        lead = [n for n, s in enumerate(specs) if len(claims[n]) == 1 and s.tag.storeys]
        if len(lead) == 1 and T.read(specs[lead[0]].title or "") and \
                T.read(specs[lead[0]].title or "").typical:
            here = next(iter(claims[lead[0]]))
            run = []
            while here + 1 + len(run) in gaps:
                run.append(int(here + 1 + len(run)))
            if run:
                claims[lead[0]].update(float(k) for k in run)
                gaps = [k for k in gaps if k not in run]
                review.append(_inferred(specs[lead[0]], run, top))

    def placed_once(n: int) -> None:
        spec = specs[n]
        above = max((k for c in claims.values() for k in c if k < 1000.0), default=0.0)
        key = float(math.floor(above) + 1) if above > -0.4 or not ground else 1.0
        claims[n] = {max(key, 1.0)}
        spec.tag = replace(spec.tag, key=max(key, 1.0))
        review.append({
            "code": "TYPICAL_FLOOR_COUNT_UNKNOWN",
            "message": "%r does not say which floors it is, and nothing else on the "
                       "sheet does; it was built once, above the %s. Write the floors "
                       "in its title, such as TYPICAL FLOOR PLAN (1ST TO 9TH FLOOR), to "
                       "build them all" % (spec.title or spec.tag.name,
                                           _storey_name(above).lower())
            if len(specs) > 1 else
            "%r stands for several floors but does not say which; it was built once"
            % (spec.title or spec.tag.name),
            "structures": [spec.structure.id]})

    for n in once:
        # The one floor left between the ranges written for the typical plans.
        if len(gaps) == 1 and not typical:
            claims[n] = {float(gaps[0])}
            specs[n].tag = replace(specs[n].tag, key=float(gaps[0]))
            specs[n].evidence.append("the one floor no other plan is titled as")
            gaps = []
    for n in typical:
        want = specs[n].tag.parity
        fill = [k for k in gaps if not want or k % 2 == (want == "odd")]
        if not fill:
            continue
        gaps = [k for k in gaps if k not in fill]
        claims[n] = {float(k) for k in fill}
        name = _storey_name(float(fill[0]))
        specs[n].tag = replace(specs[n].tag, key=float(fill[0]), name=name)
        review.append(_inferred(specs[n], fill, top))
    for n in typical + once:
        if not claims[n]:
            placed_once(n)

    if gaps:
        review.append({
            "code": "STOREYS_NOT_DRAWN",
            "message": "no plan is titled as the %s; the storeys above were built "
                       "directly on the ones below" % _names([float(k) for k in gaps]),
            "structures": [s.structure.id for s in specs]})

    out: List[LevelSpec] = []
    for n, spec in enumerate(specs):
        keys = sorted(claims[n])
        base = spec.tag
        for k in keys:
            real = k - 1000.0 if k >= 1000.0 else k
            tag = base
            if base.storeys or len(keys) > 1:
                tag = replace(base, key=real, name=_storey_name(real), kind="level",
                              storeys=tuple(keys), slot="" if base.slot == "once" else base.slot)
            if k == keys[0]:
                spec.tag = tag
                if len(keys) > 1:
                    spec.evidence.append("one plan for %d storeys: %s" % (len(keys), _names(keys)))
                out.append(spec)
            else:
                out.append(_copy_of(spec, tag))
    out.sort(key=lambda l: l.tag.rank)
    if any(s.tag.slot == "parking level" for s in specs) and len(specs) > 1:
        review.append({
            "code": "PARKING_ORDER_ASSUMED",
            "message": "numbered parking levels were taken to be below the ground; "
                       "check the floor order if they are above it",
            "structures": [s.structure.id for s in specs if s.tag.slot == "parking level"]})
    return out, ""


def _claimed_name(specs, claims, key: float) -> str:
    return next((s.tag.name.lower() for n, s in enumerate(specs)
                 if claims[n] == {key} and not s.tag.storeys), _storey_name(key % 1000.0).lower())


def _inferred(spec: "LevelSpec", keys: Sequence[int], top: Optional[int]) -> Dict[str, object]:
    return {"code": "TYPICAL_STOREYS_INFERRED",
            "message": "%r does not say which floors it is; it was built as the %s, the "
                       "floors the other titles leave open%s. Check the number of floors"
                       % (spec.title or spec.tag.name, _names([float(k) for k in keys]),
                          " up to the G+%d the sheet states" % top if top in keys else ""),
            "structures": [spec.structure.id]}


#: "G+9": a ground floor and nine above it.
_RISE = re.compile(r"\b(?:G|GF|GROUND|STILT|LG|UG) ?\+ ?(\d{1,2})\b(?! ?(?:MM|CM|M|BHK|\d)\b)")


def highest_storey(labels: Sequence) -> Optional[int]:
    """The top floor a sheet gives by writing the building as ``G+9``, if it does."""
    found = set()
    for t in labels:
        if len(t.text or "") <= 120 and "+" in t.text:
            found.update(int(n) for n in _RISE.findall(T.fold(t.text)))
    return found.pop() if len(found) == 1 and 2 <= max(found) <= T.MAX_REPEATS else None


# ---------------------------------------------------------------------------
# Which building each plan is of
# ---------------------------------------------------------------------------

#: A building's name belongs to the plans clearly nearer to it than to another's.
HEADING_MARGIN = 1.25


def _gap(a: Sequence[float], b: Sequence[float]) -> float:
    return math.hypot(max(a[0] - b[2], b[0] - a[2], 0.0), max(a[1] - b[3], b[1] - a[3], 0.0))


def _share_headings(titles: Sequence[Title], plans: Sequence[Structure],
                    level_of: Dict[str, "LevelSpec"], building_of: Dict[str, Optional[str]],
                    review: List[Dict[str, object]]) -> None:
    """Give plans titled only with a storey the building their sheet area names.

    ``TOWER A`` is written once, over a row of plans that each say only
    ``GROUND FLOOR PLAN``. Two such rows are two towers. A row's plans take the
    heading nearest to them, all of them or none: it is believed only when it
    leaves every building with each storey once, which is what the headings are
    there to do.
    """
    bare = [s for s in plans if level_of[s.id].tag is not None and building_of[s.id] is None]
    if not bare:
        return
    headings = [t for t in titles if t.building and t.level is None
                and not t.rejected.startswith("inside a room")]
    names = {t.building for t in headings} | {b for b in building_of.values() if b}
    if not names:
        return

    def storeys(s: Structure) -> set:
        tag = level_of[s.id].tag
        return set(tag.storeys) or ({tag.rank} if tag.kind != "typical" else {tag.parity or "typical"})

    if len(names) == 1:
        # One building has a name, and nothing else is a storey twice.
        name = next(iter(names))
        seen: set = set()
        for s in plans:
            if level_of[s.id].tag is None:
                continue
            if storeys(s) & seen:
                return
            seen |= storeys(s)
        for s in bare:
            building_of[s.id] = name
            level_of[s.id].evidence.append("%s is the only building the sheet names" % name)
        return

    # Each row is headed on the same side; plans that already carry a name
    # (the heading is under or over just one of them) vouch for its row.
    chosen: Dict[str, str] = {}
    for s in bare:
        near = {}
        for t in headings:
            d = _gap(t.extent, s.bounds)
            near[t.building] = min(d, near.get(t.building, d))
        order = sorted(near.items(), key=lambda kv: (kv[1], kv[0]))
        if not order:
            return
        if len(order) > 1 and order[1][1] < order[0][1] * HEADING_MARGIN + 0.5:
            chosen[s.id] = ""
        else:
            chosen[s.id] = order[0][0]
    # A plan as near to two headings follows the plans of its own row.
    for s in bare:
        if chosen[s.id] == "":
            row = [o for o in plans if o is not s and (chosen.get(o.id) or building_of[o.id])
                   and min(o.bounds[3], s.bounds[3]) - max(o.bounds[1], s.bounds[1])
                   > 0.5 * min(o.bounds[3] - o.bounds[1], s.bounds[3] - s.bounds[1])]
            said = {chosen.get(o.id) or building_of[o.id] for o in row}
            if len(said) != 1:
                return
            chosen[s.id] = said.pop()
    for name in names:
        seen = set()
        for s in plans:
            if level_of[s.id].tag is not None and (building_of[s.id] or chosen.get(s.id)) == name:
                if storeys(s) & seen:
                    return
                seen |= storeys(s)
    for s in bare:
        building_of[s.id] = chosen[s.id]
        level_of[s.id].evidence.append("drawn under the heading %s" % chosen[s.id])
    review.append({
        "code": "BUILDINGS_BY_HEADING",
        "message": "plans were sorted into %s by the heading each is drawn nearest to"
                   % ", ".join(sorted(names)),
        "structures": [s.id for s in bare]})


def infer(structures: Sequence[Structure], labels: Sequence, *,
          wall_height: float, storeys=None,
          rises: Optional[Dict[str, Tuple[float, str]]] = None,
          stairs: Optional[Dict[str, List[tuple]]] = None) -> LevelPlan:
    """Group structures into buildings and storeys, or say it cannot.

    ``storeys`` is a person's own answer (see ``_chosen``) and outranks
    everything the drawing says. ``rises`` is the storey height each structure's
    stairs give (see :func:`modules.recon.stairs.rises`), and ``stairs`` where
    on each plan they are drawn.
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
        spec = LevelSpec(structure=s, tag=None)
        merged = _merge_tags([t.level for t in levels]) if levels else None
        if merged is not None:
            t = next(t for t in levels if t.level is merged)
            spec.tag, spec.designation, spec.title = t.level, "title", t.text
            spec.evidence.append("titled %r" % t.text)
        elif levels:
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
    top = highest_storey(labels)
    for ids in chosen or ():
        specs = [level_of[i] for i in ids]
        if len(specs) > 1:
            specs = _tag_stack(specs, review, top)
        elif specs[0].tag is not None:
            specs = _storeys_of(specs, review, top)[0] or specs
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
    if chosen is None:
        _share_headings(titles, plans, level_of, building_of, review)
        _drop_sheet_titles(plans, level_of, building_of, review)
        for name in sorted({b for b in building_of.values() if b and "&" in b}):
            review.append({
                "code": "PLAN_OF_SEVERAL_BUILDINGS",
                "message": "the plans titled %s are of several alike buildings; one was "
                           "built, where the plans are drawn" % name,
                "structures": [s.id for s in plans if building_of[s.id] == name]})
    groups: Dict[Optional[str], List[str]] = {}
    for s in plans if chosen is None else ():
        groups.setdefault(building_of[s.id], []).append(s.id)

    for designation in sorted(groups, key=lambda d: (d is None, d or "")):
        ids = groups[designation]
        titled = [i for i in ids if level_of[i].tag is not None]
        untitled = [i for i in ids if level_of[i].tag is None]

        stack: List[str] = []
        storeyed_specs: List[LevelSpec] = []
        if titled:
            found, why = _storeys_of([level_of[i] for i in titled], review, top)
            if found is not None:
                storeyed_specs = found
                stack = [l.structure.id for l in found if l.repeats is None]
            else:
                review.append({
                    "code": LEVELS_AMBIGUOUS,
                    "message": "plans %s cannot be stacked: %s; they are kept as "
                               "separate buildings" % (", ".join(titled), why),
                    "structures": list(titled)})
                ambiguous = True
                untitled = untitled + titled
                titled = []

        singles = list(untitled)
        if designation is not None and not stack and len(singles) > 1:
            review.append({
                "code": LEVELS_AMBIGUOUS,
                "message": "%s has %d plans and nothing saying which storey "
                           "each is" % (designation, len(singles)),
                "structures": list(singles)})
            ambiguous = True

        if stack:
            b = BuildingSpec(levels=storeyed_specs, designation=designation)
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
        _place_levels(b, wall_height, review, labels, rises or {}, stairs or {})
        b.evidence.insert(0, "wall network %s" % ", ".join(
            l.structure.id for l in b.levels if l.repeats is None))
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

    loose = [s for s in plans if building_of[s.id] is None and level_of[s.id].tag is not None]
    if chosen is None and loose and len({b for b in building_of.values() if b}) > 1:
        review.append({
            "code": "STOREY_WITHOUT_BUILDING",
            "message": "%s name a storey but not which of the sheet's buildings it is "
                       "of; they were built apart"
                       % ", ".join(repr(level_of[s.id].title or level_of[s.id].tag.name)
                                   for s in loose),
            "structures": [s.id for s in loose]})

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


def _drop_sheet_titles(plans: Sequence[Structure], level_of: Dict[str, "LevelSpec"],
                       building_of: Dict[str, Optional[str]],
                       review: List[Dict[str, object]]) -> None:
    """Take back a title that names as many storeys as the sheet has plans.

    ``GROUND & FIRST FLOOR PLAN`` under two untitled plans is the sheet's
    title. Taken as the title of the plan nearest to it, it would build that
    one twice and leave the other out.
    """
    for s in plans:
        spec = level_of[s.id]
        if spec.tag is None or spec.designation != "title" or len(spec.tag.storeys) < 2:
            continue
        said = T.read(spec.title or "")
        if said is None or said.typical or said.parity:
            continue
        untitled = [o for o in plans if level_of[o.id].tag is None
                    and building_of[o.id] in (None, building_of[s.id])
                    and min(o.region.area, s.region.area) >
                    0.5 * max(o.region.area, s.region.area)]
        if len(untitled) + 1 == len(spec.tag.storeys):
            review.append({
                "code": "SHEET_TITLE_NOT_USED",
                "message": "%r names as many storeys as there are plans, so it is the "
                           "sheet's title and does not say which plan is which" % spec.title,
                "structures": [s.id] + [o.id for o in untitled]})
            spec.evidence.append("%r is the title of the whole sheet" % spec.title)
            spec.tag, spec.designation, spec.title = None, "assumed", None


def _heights(levels: Sequence[LevelSpec], wall_height: float,
             written: Dict[int, Tuple[float, str]],
             climbs: Dict[int, Tuple[float, str]]) -> Dict[int, float]:
    """Storey heights that follow from the levels written around a storey.

    Between two written levels some storeys may have none of their own, as
    most of a typical plan's do not. They share the height there is, unless
    their stairs already account for it: an assumed height would leave a gap
    under the next written level, or run past it.
    """
    out: Dict[int, float] = {}
    marks = sorted(written)
    for a, b in zip(marks, marks[1:]):
        total = written[b][0] - written[a][0]
        if b - a == 1:
            continue
        if all(n in climbs for n in range(a, b)) and \
                abs(sum(climbs[n][0] for n in range(a, b)) - total) < 0.02:
            continue
        out.update({n: total / (b - a) for n in range(a, b)})
    return out


def _elevations(levels: Sequence[LevelSpec], ground: int, wall_height: float,
                written: Dict[int, Tuple[float, str]],
                climbs: Dict[int, Tuple[float, str]] = {}) -> List[float]:
    """Every storey's elevation: as written, or one storey height further on.

    That height is what the storey's stairs climb, when they say.
    """
    shared = _heights(levels, wall_height, written, climbs)

    def height(n: int) -> float:
        return shared[n] if n in shared else climbs[n][0] if n in climbs else wall_height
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
                  rises: Dict[str, Tuple[float, str]] = {},
                  stairs: Dict[str, List[tuple]] = {}) -> None:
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

    levels.sort(key=lambda l: l.tag.rank)
    # A stilt or parking floor under a ground floor stands on the ground.
    ground = next((n for n, l in enumerate(levels) if l.tag.rank > -0.4), 0)
    base = levels[ground]
    written = written_elevations(levels, ground, labels, review)
    # The top storey has nothing above it for its stairs to give a height to.
    climbs = {n: rises[l.structure.id] for n, l in enumerate(levels[:-1])
              if l.structure.id in rises}
    elevations = _elevations(levels, ground, wall_height, written, climbs)
    if any(b <= a for a, b in zip(elevations, elevations[1:])):
        # An assumed height under a written one that leaves no room for it.
        written, elevations = {}, _elevations(levels, ground, wall_height, {}, climbs)
    shared = _heights(levels, wall_height, written, climbs)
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
        elif n in shared:
            spec.height = round(elevations[n + 1] - elevations[n], 4)
            spec.evidence = [e for e in spec.evidence if "is assumed" not in e]
            spec.evidence.append("storey height %.3f m, an equal share of the height between "
                                 "the floor levels written below and above" % spec.height)
        elif spec.repeats is not None and n + 1 == len(levels) and \
                (alike := next((l.height for l in reversed(levels[:n])
                                if l.structure is spec.structure), None)):
            spec.height = alike
            spec.evidence = [e for e in spec.evidence if "is assumed" not in e]
            spec.evidence.append("storey height %.3f m, as the storeys below it that are "
                                 "the same plan" % spec.height)
        if n in written and spec.index != 0:
            spec.elevation_source = "measured"
            spec.evidence.append("elevation %.3f m above the ground floor, from %s"
                                 % (spec.elevation, written[n][1]))
        elif spec.index != 0 and _climbed(n, ground, written, climbs):
            spec.elevation_source = "stairs"
            spec.evidence.append("elevation %.3f m above the ground floor, from the "
                                 "risers of the stairs between" % spec.elevation)
        elif spec.index != 0 and n in shared and n - 1 in shared and \
                _one_plan_between(levels, n, written):
            spec.elevation_source = "measured"
            spec.evidence.append("elevation %.3f m above the ground floor: the floor levels "
                                 "written below and above, shared equally by the storeys of "
                                 "one plan" % spec.elevation)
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
    named = [t.point for t in labels
             if len(t.text or "") <= 40 and _CORE.search(_norm(t.text))]
    cores = {l.structure.id: _cores(l.structure, stairs.get(l.structure.id, ()), named)
             for l in levels if l.repeats is None}
    for spec in levels:
        if spec is base:
            spec.placement = (0.0, 0.0)
            spec.evidence.append("reference storey for placement")
            continue
        if spec.repeats is not None:
            continue                    # placed with the plan it copies, below
        shift, score, agreed, over, cored, rival = _register_in(spec, levels, base, cores)
        spec.placement = (round(shift[0], 4), round(shift[1], 4))
        spec.confidence = round(max(0.0, min(1.0, score)), 3)
        spec.evidence.append("registered over %s by wall correlation "
                             "(score %.2f)" % (over.name, score))
        if agreed > 0.0:
            spec.evidence.append(
                "placed to the millimetre: at least %.1f m of wall in each "
                "direction carries on from %s" % (agreed, over.name))
        else:
            spec.evidence.append(
                "placed to the nearest few centimetres: too little wall "
                "carries on from %s to place it exactly" % over.name)
        if cored:
            spec.evidence.append("its stairs or shafts stand over those of %s" % over.name)
        # A small plate slides about on a large one: with no core to hold it, one
        # corner can be as good as another.
        adrift = rival >= RIVAL_SHARE and not _alike(spec.structure, over.structure)
        if not cored and (score < MIN_REGISTRATION or adrift):
            review.append({
                "code": "LOW_LEVEL_REGISTRATION",
                "message": "%s could not be reliably placed over %s (%s); "
                           "its position in 3D may be wrong"
                           % (spec.name, over.name, "score %.2f" % score if not adrift else
                              "it would fit in more than one place"),
                "structures": [spec.structure.id, over.structure.id]})
    for spec in levels:
        if spec.repeats is not None:
            spec.placement, spec.confidence = spec.repeats.placement, spec.repeats.confidence


def _one_plan_between(levels: Sequence[LevelSpec], n: int,
                      written: Dict[int, Tuple[float, str]]) -> bool:
    """Whether the storeys between the written levels around ``n`` are one plan."""
    lo = max(m for m in written if m < n)
    hi = min(m for m in written if m > n)
    return len({id(l.structure) for l in levels[lo:hi]}) == 1


#: A storey whose walls agree with the reference storey's this well is placed
#: by it; one that agrees less is tried against the storeys drawn since.
FIRM_REGISTRATION = 0.5


def _register_in(spec: LevelSpec, levels: Sequence[LevelSpec], base: LevelSpec,
                 cores: Dict[str, List[Core]]
                 ) -> Tuple[XY, float, float, LevelSpec, bool, float]:
    """Place a storey: ``(shift, score, metres agreed, over, by its cores, rival)``.

    The ground storey is the reference. A tower on a podium shares little
    with it, though, and everything with the tower floor below, and so do a
    penthouse and a roof; those are placed by the storey they agree with most,
    which has already been placed itself.
    """
    mine = cores[spec.structure.id]

    def over(origin: LevelSpec):
        theirs = cores[origin.structure.id]
        shift, score, agreed, rival = register(
            origin.structure, spec.structure, (theirs, mine))
        cored = _over_cores(theirs, mine, shift) >= 2
        firm = score >= FIRM_REGISTRATION and agreed > 0.0 and \
            _alike(origin.structure, spec.structure)
        return ((shift[0] + origin.placement[0], shift[1] + origin.placement[1]),
                score, agreed, origin, cored, rival), (firm, agreed > 0.0, score)

    best, merit = over(base)
    if merit[0]:
        return best
    n = next(i for i, l in enumerate(levels) if l is spec)
    at = next(i for i, l in enumerate(levels) if l is base)
    seen = {base.structure.id, spec.structure.id}
    # Nearest below first. A storey under the ground looks only to the ground.
    for other in reversed(levels[at + 1:n] if n > at else ()):
        if other.structure.id in seen:
            continue
        seen.add(other.structure.id)
        got, worth = over(other.repeats or other)
        if (worth[0], worth[1], worth[2]) > (merit[0], merit[1], merit[2] + 0.1):
            best, merit = got, worth
        if merit[0] or len(seen) > 5:
            break
    return best
