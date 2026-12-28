"""
ArchX3D — Which storeys a plan title stands for
===============================================
One plan often stands for many storeys: ``TYPICAL FLOOR PLAN (1ST TO 9TH
FLOOR)`` is nine of them, ``2ND, 4TH & 6TH FLOOR`` three. This module reads
that out of a title and nothing else; what the storeys are for the building is
decided in :mod:`modules.recon.levels`.

Numbers in a title are mostly *not* storeys: a scale, a date, a sheet number,
``1-2 BHK``, ``TYPE 1-4``. So numbers count only beside a word for a storey, or
written as ordinals, or in a title that says it is typical; and never after a
word that numbers something else. What is not understood is left to the caller
to treat as an ordinary title, never half read: ``1ST TO 9TH FLOOR`` read as
"ninth floor" is a wrong building.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

#: No storey above this is believed. The tallest building there is has 163;
#: past this figure a "range" is a scale or a drawing number.
MAX_STOREY = 170

#: Most storeys one plan is repeated for. Past it the count is cut short and
#: the title reported, so a misread title costs a few storeys, not the machine.
MAX_REPEATS = 100

_UNITS = ("FIRST", "SECOND", "THIRD", "FOURTH", "FIFTH", "SIXTH", "SEVENTH",
          "EIGHTH", "NINTH", "TENTH", "ELEVENTH", "TWELFTH", "THIRTEENTH",
          "FOURTEENTH", "FIFTEENTH", "SIXTEENTH", "SEVENTEENTH", "EIGHTEENTH",
          "NINETEENTH")
_TENS = ("TWENTY", "THIRTY", "FORTY", "FIFTY", "SIXTY", "SEVENTY", "EIGHTY", "NINETY")

#: ``FIRST`` to ``NINETY NINTH``, two words for the compound ones.
ORDINALS: Dict[str, int] = {w: n for n, w in enumerate(_UNITS, 1)}
for _n, _w in enumerate(_TENS, 2):
    ORDINALS[_w[:-1] + "IETH"] = _n * 10
    for _m, _u in enumerate(_UNITS[:9], 1):
        ORDINALS["%s %s" % (_w, _u)] = _n * 10 + _m

FOREIGN_ORDINALS: Dict[str, int] = {
    "EERSTE": 1, "TWEEDE": 2, "DERDE": 3, "VIERDE": 4, "VIJFDE": 5, "ZESDE": 6,
    "ZEVENDE": 7, "ACHTSTE": 8, "NEGENDE": 9, "TIENDE": 10,
    "ERSTES": 1, "ZWEITES": 2, "DRITTES": 3, "VIERTES": 4, "FUNFTES": 5,
    "SECHSTES": 6, "SIEBTES": 7, "ACHTES": 8, "NEUNTES": 9, "ZEHNTES": 10,
    "PREMIER": 1, "PREMIERE": 1, "DEUXIEME": 2, "TROISIEME": 3, "QUATRIEME": 4,
    "CINQUIEME": 5, "SIXIEME": 6, "SEPTIEME": 7, "HUITIEME": 8, "NEUVIEME": 9,
    "DIXIEME": 10,
    "PRIMERA": 1, "PRIMER": 1, "PRIMEIRO": 1, "SEGUNDA": 2, "SEGUNDO": 2,
    "TERCERA": 3, "TERCER": 3, "TERCEIRO": 3, "CUARTA": 4, "CUARTO": 4,
    "QUINTA": 5, "SEXTA": 6, "SEXTO": 6, "SEPTIMA": 7, "SEPTIMO": 7,
    "OCTAVA": 8, "OCTAVO": 8, "OITAVO": 8, "NOVENA": 9, "NOVENO": 9, "NONO": 9,
    "DECIMA": 10, "DECIMO": 10,
    "PRIMO": 1, "SECONDO": 2, "TERZO": 3, "QUARTO": 4, "QUINTO": 5, "SESTO": 6,
    "SETTIMO": 7, "OTTAVO": 8,
}

_ONE = {"FLOOR", "FLR", "FL", "LEVEL", "LVL", "STOREY", "STORY", "ETAGE",
        "OBERGESCHOSS", "OG", "GESCHOSS", "STOCK", "STOCKWERK", "PLANTA", "PISO",
        "PIANO", "VERDIEPING", "ANDAR", "PAVIMENTO", "KORRUS", "KORRUSE",
        "NIVEAU", "NIVEL", "LIVELLO"}
_MANY = {"FLOORS", "FLRS", "LEVELS", "LVLS", "STOREYS", "STORIES", "STORYS", "ETAGES",
         "ETAGEN", "OBERGESCHOSSE", "OBERGESCHOSSEN", "GESCHOSSE", "PLANTAS", "PISOS",
         "PIANI", "VERDIEPINGEN", "ANDARES", "PAVIMENTOS", "KORRUSED", "NIVEAUX",
         "NIVELES", "LIVELLI"}
_BELOW = {"BASEMENT", "BASEMENTS"}
_RANGE = {"-", "TO", "THRU", "THROUGH", "TILL", "UNTIL", "UPTO", "BIS", "A", "AU",
          "AL", "AO", "ATE", "HASTA", "TM", "TOT"}
_AND = {",", "&", "/", "+", "AND", "UND", "ET", "Y", "EN", "E"}
_FROM = {"FROM", "VON", "VAN", "DU", "DE", "DEL", "DAL", "DO"}
_EXCEPT = {"EXCEPT", "EXCEPTING", "EXCLUDING", "EXCL", "WITHOUT", "AUSSER", "SAUF",
           "EXCEPTO", "ECCETTO", "BEHALVE"}
#: A number after one of these numbers something that is not a storey.
_NUMBERS_OTHERS = {
    "UNIT", "UNITS", "TYPE", "TYPES", "FLAT", "FLATS", "BLOCK", "BLOCKS", "TOWER",
    "TOWERS", "BLDG", "BUILDING", "BUILDINGS", "WING", "WINGS", "SHEET", "SHEETS",
    "SHT", "NO", "NOS", "PHASE", "PLOT", "HOUSE", "HOUSES", "VILLA", "VILLAS", "APT",
    "APARTMENT", "APARTMENTS", "DWG", "DRG", "DRAWING", "REV", "REVISION", "OPTION",
    "SECTION", "DETAIL", "CORE", "STAIR", "STAIRS", "STAIRCASE", "LIFT", "ROOM",
    "SERIES", "GRID", "AXIS", "SCALE", "STAGE", "HAUS", "MAISON", "CASA", "TORRE"}
#: And one before one of these counts something else.
_COUNTS_OTHERS = {
    "BHK", "BED", "BEDS", "BEDROOM", "BEDROOMS", "BR", "BDRM", "UNIT", "UNITS",
    "FLAT", "FLATS", "APARTMENT", "APARTMENTS", "HOUSE", "HOUSES", "MM", "CM", "M",
    "SQM", "SQFT", "FT", "BLOCK", "BLOCKS", "TOWER", "TOWERS", "CAR", "CARS"}
#: Words that may stand beside a bare "1ST TO 9TH FLOOR" that never says PLAN.
_PLAIN = {"LAYOUT", "RESIDENTIAL", "COMMERCIAL", "OFFICE", "OFFICES", "PARKING", "ODD",
          "EVEN", "NUMBERED", "UPPER", "TOWER", "BLOCK", "WING", "BUILDING", "BLDG"}

_PLAN = {"PLAN", "PLANS", "PLATTEGROND", "GRUNDRISS", "PIANTA", "PLAAN", "PLANTE",
         "PLANTA", "PLANTAS"}
TYPICAL = re.compile(
    r"\b(?:TYP|TYPICAL|TYPICALS|REGELGESCHOSS|NORMALGESCHOSS|STANDAARDVERDIEPING|"
    r"TYPISCHE|PLANTAS? (?:TIPO|TIPICA)|PAVIMENTO (?:TIPO|TIPICO)|PIANO (?:TIPO|TIPICO)|"
    r"PISO (?:TIPO|TIPICO)|ANDAR (?:TIPO|TIPICO)|ETAGES? (?:COURANTS?|TYPES?))\b")

_LEVEL_WORD = r"(?:F\.?F\.?L|S\.?S\.?L|LVL|LEVEL|LEV|EL|RL)"
_FIGURE = r"\d+(?:[.,]\d+)?\s*(?:MM|M)?\b"
#: A floor level written into a title: ``(LVL +3.00 TO +27.00)``. A dash is a
#: minus sign after a word for a level, and a range between two numbers.
_MARKS = re.compile(
    r"(?:\bAT\b|@)?\s*(?:\b%s\b\.?\s*[:=]?\s*[+\-\u00b1]|[+\u00b1])\s*"
    r"\d+(?:[.,]\d{1,3}|\d{2,})\s*(?:MM|M)?\b"
    r"(?:\s*(?:TO|THRU|-|&|,|/)?\s*[+\-\u00b1]\s*%s)*(?:\s*\b%s\b)?"
    % (_LEVEL_WORD, _FIGURE, _LEVEL_WORD))
_NOISE = (
    re.compile(r"\b(?:SCALE|SCALA|ESCALA|ECHELLE|MASSSTAB|SCHAAL|MOOTKAVA)\b.*$"),
    re.compile(r"(?:\b\d+ )?\b\d+(?:\s*/\s*\d+)?\s*(?:\"|''?|\bIN\b|\bINCH\b)?\s*=.*$"),   # 1/8" = 1'-0"
    re.compile(r"\b\d{1,2}[-/.]\d{1,2}[-/.](?:\d{4}|\d{2})\b"),       # a date
    re.compile(r"\b(?:19|20)\d\d[-/.]\d{1,2}(?:[-/.]\d{1,2})?\b"),
    re.compile(r"\b\d+\s*:\s*\d+\b"),                                 # 1:100
    re.compile(r"\b1\s*/\s*(?:5|10|20|25|50|75|100|125|150|200|250|500)\b(?!\s*[,&])"),
)
_TOKEN = re.compile(r"\d+(?:ST|ND|RD|TH|EME|ERE|ER|RE|ME|TE|DE|E|O|A)?\b\.?|[A-Z]+\d*|[-,&/+]")


@dataclass(frozen=True)
class Stated:
    """The storeys a title names, and what is left of it without them."""

    #: Every storey named, lowest first. Empty for a typical plan that does
    #: not say which floors it is.
    storeys: Tuple[int, ...]
    #: The title without the part that names them, for the caller's own checks.
    rest: str
    typical: bool = False
    parity: str = ""               # "odd" | "even" | ""
    #: How many storeys were written, when more than :data:`MAX_REPEATS`.
    written: int = 0
    #: The title heads a sheet of several plans, so it names none of them.
    several_plans: bool = False


def fold(text: str) -> str:
    """Upper case, accents folded, dashes and marks kept apart from words."""
    from .topology import clean_label
    s = clean_label(text or "")
    s = re.sub("[\u2010-\u2015\u2212]", "-", s).replace("\u00b1", "\x01")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").upper()
    return re.sub(r"\s+", " ", s.replace("\x01", "\u00b1")).strip()


def strip_marks(s: str) -> str:
    """A folded title without the floor levels written into it."""
    return re.sub(r"\s+", " ", _MARKS.sub(" ", s)).strip()


def _tokens(s: str) -> List[Tuple[str, object, str]]:
    """``(type, value, text)``: N number, F storey word, R range, S and, ..."""
    words = _TOKEN.findall(s)
    out: List[Tuple[str, object, str]] = []
    n = 0
    while n < len(words):
        w = words[n]
        pair = "%s %s" % (w, words[n + 1]) if n + 1 < len(words) else ""
        dashed = "%s %s" % (w, words[n + 2]) if n + 2 < len(words) and words[n + 1] == "-" else ""
        m = re.fullmatch(r"(\d+)([A-Z]*)(\.?)", w)
        low = re.fullmatch(r"B(\d)F?", w)
        high = re.fullmatch(r"(?:L|LVL|LEVEL)0?(\d{1,3})", w)
        if pair in ORDINALS:
            out.append(("N", (ORDINALS[pair], True), pair))
            n += 1
        elif dashed in ORDINALS and w in _TENS:
            out.append(("N", (ORDINALS[dashed], True), dashed))
            n += 2
        elif w in ORDINALS or w in FOREIGN_ORDINALS:
            out.append(("N", (ORDINALS.get(w) or FOREIGN_ORDINALS[w], True), w))
        elif w in ("GROUND", "GF"):
            out.append(("N", (0, True), w))
        elif m:
            # "5." is how German and Estonian write an ordinal.
            value = int(m.group(1))
            out.append(("N", (value, bool(m.group(2) or m.group(3))), w)
                       if value <= 999 else ("O", None, w))
        elif low:
            out.append(("B", (-int(low.group(1)), True), w))
        elif high:
            out.append(("N", (int(high.group(1)), True), w))
        elif w in _BELOW:
            out.append(("U", None, w))
        elif w in _ONE or w in _MANY:
            out.append(("F", w in _MANY, w))
        elif w in _RANGE:
            out.append(("R", None, w))
        elif w in _AND:
            out.append(("S", None, w))
        elif w in _FROM:
            out.append(("FROM", None, w))
        elif w in _EXCEPT:
            out.append(("X", None, w))
        else:
            out.append(("O", None, w))
        n += 1
    # "BASEMENT & GROUND FLOOR": there it is a storey itself, not a word before one.
    for k, t in enumerate(out):
        if t[0] == "U":
            after = next((j for j in range(k + 1, len(out)) if out[j][0] != "F"), None)
            joins = [j for j in (after, k - 1 if k else None) if j is not None
                     and out[j][0] in ("R", "S") and out[j][2] != "-"]
            if any(0 < j < len(out) - 1 or j == k - 1 for j in joins) and \
                    any(x[0] in ("N", "B") for x in out):
                out[k] = ("B", (-1, True), t[2])
    return out


class _Phrase:
    """A run of storeys in the token list: ``[start, end)`` and what it says."""

    def __init__(self) -> None:
        self.values: set = set()
        self.start = self.end = 0
        self.joined = False         # a range or a list, not one number
        self.ranged = False
        self.strong = True          # every number written as an ordinal
        self.any_strong = False
        self.before = self.after = self.many = self.between_plans = False
        self.bounds: List[int] = []


def _phrase(tokens, at: int) -> Optional[_Phrase]:
    """The longest list of storeys and ranges starting at a number."""
    p = _Phrase()
    p.start = at
    below = tokens[at][0] == "N" and (at > 0 and tokens[at - 1][0] == "U" or (
        not tokens[at][1][1] and any(t[0] == "U" for t in tokens)))
    if at > 0 and tokens[at - 1][0] in ("F", "U"):
        p.before, p.many = True, bool(tokens[at - 1][1])
        p.start -= 1
    if p.start > 0 and tokens[p.start - 1][0] == "FROM":
        p.start -= 1

    def number(i: int) -> Optional[Tuple[int, int, bool]]:
        """``(value, next, strong)``, past a storey word on either side."""
        if i < len(tokens) and tokens[i][0] == "F" and i > at:
            p.before = True
            i += 1
        if i >= len(tokens) or tokens[i][0] not in ("N", "B"):
            return None
        value, strong = tokens[i][1]
        i += 1
        if i < len(tokens) and tokens[i][0] == "F":
            p.after, p.many = True, p.many or bool(tokens[i][1])
            i += 1
            if i + 1 < len(tokens) and tokens[i][2] in _PLAN and tokens[i + 1][0] in ("S", "R") \
                    and [t[0] for t in tokens[i + 2:i + 4]] == ["N", "F"]:
                p.between_plans = True
                i += 1
        return (-value if below else value), i, strong

    i = at
    first = True
    while True:
        if not first:
            j = i
            if j < len(tokens) and tokens[j][0] == "S":
                while j < len(tokens) and tokens[j][0] == "S":      # ", &"
                    j += 1
            elif not (j < len(tokens) and tokens[j][0] == "N" and tokens[j][1][1] and p.any_strong):
                break
            got = number(j)
            if got is None:
                break
            p.joined = True
        else:
            got = number(i)
            if got is None:
                return None
        a, i, strong = got
        p.strong, p.any_strong = p.strong and strong, p.any_strong or strong
        p.values.add(a)
        p.bounds.append(a)
        if i < len(tokens) and tokens[i][0] == "R":
            got = number(i + 1)
            if got is not None:
                b, i, strong = got
                p.any_strong = p.any_strong or strong
                p.strong = p.strong and strong
                p.bounds.append(b)
                lo, hi = sorted((a, b))
                p.values.update(range(lo, min(hi, MAX_STOREY + 1) + 1))
                p.joined = p.ranged = True
        first = False
    p.end = i
    return p


def read(text: str) -> Optional[Stated]:
    """The storeys a title states, or ``None`` when it states no such thing.

    ``None`` also for a title naming a single storey, which the caller reads
    itself, unless the title calls that storey typical or splits it by parity.
    """
    s = fold(text)
    for pattern in _NOISE:
        s = pattern.sub(" ", s)
    s = re.sub(r"\bT ?/ ?M\b", "TM", s)
    s = re.sub(r"\bR ?\+ ?(\d{1,2})\b", r"ETAGE \1EME", s)     # French "R+2"
    s = re.sub(r"\bUP TO\b", "UP UPTO", s)
    s = strip_marks(s)
    if not s:
        return None
    spaced = re.sub(r"[^A-Z0-9]+", " ", s).strip()
    typical = bool(TYPICAL.search(spaced))
    odd, even = (bool(re.search(r"\b%s\b" % w, spaced)) for w in ("ODD", "EVEN"))
    parity = "odd" if odd and not even else "even" if even and not odd else ""
    tokens = _tokens(s)
    has_plan = any(t[2] in _PLAN for t in tokens)
    plans = any(t[2] in ("PLANS", "PLANTAS") for t in tokens)

    best: Optional[_Phrase] = None
    i = 0
    while i < len(tokens):
        if tokens[i][0] not in ("N", "B"):
            i += 1
            continue
        p = _phrase(tokens, i)
        if p is None:
            i += 1
            continue
        if _believed(p, tokens, i, typical, has_plan) and \
                (best is None or len(p.values) > len(best.values)):
            best = p
        i = max(p.end, i + 1)

    values = set(best.values) if best is not None else set()
    left = tokens
    if best is not None:
        end = best.end
        if end < len(tokens) and tokens[end][0] == "X":
            j = end + 1
            while j < len(tokens) and tokens[j][0] == "F":
                j += 1
            taken = _phrase(tokens, j) if j < len(tokens) and tokens[j][0] == "N" else None
            if taken is not None:
                values -= taken.values
                end = taken.end
        # The storey word stays, so the rest still reads as a title.
        left = tokens[:best.start] + [("F", False, "FLOOR")] + tokens[end:]
    rest = " ".join(t[2] for t in left if t[2] not in "-,&/+")
    rest = re.sub(r"\b(FLOOR|PLAN)(?: \1)+\b", r"\1", rest)
    storey_word = best is not None or any(t[0] == "F" for t in tokens) or \
        bool(re.search(r"\b(?:REGELGESCHOSS|NORMALGESCHOSS|STANDAARDVERDIEPING)\b", spaced))
    if values and parity:
        values = {v for v in values if v % 2 == (1 if parity == "odd" else 0)}
    if best is not None and not typical and not has_plan:
        others = {t[2] for t in left if t[0] in ("O", "R", "X", "FROM") and len(t[2]) > 1}
        if others - _PLAIN:
            return None                 # it says something about those floors
    if best is not None and best.joined and not values:
        return None
    if best is not None and (best.between_plans or
                             (plans and not typical and not best.ranged and best.joined)):
        return Stated((), rest, several_plans=True)
    if best is not None and (best.joined or typical or parity):
        ordered = tuple(sorted(values))
        # Skipping thirteen is left to the drawing: it is counted unless excepted.
        return Stated(ordered[:MAX_REPEATS], rest, typical, parity,
                      written=max(best.bounds) - min(best.bounds) + 1
                      if len(ordered) > MAX_REPEATS else 0)
    if storey_word and best is None and (typical or parity):
        return Stated((), rest, typical, parity)
    if typical and spaced in ("TYPICAL PLAN", "TYP PLAN"):
        return Stated((), rest, typical, parity)
    return None


def _believed(p: _Phrase, tokens, at: int, typical: bool, has_plan: bool) -> bool:
    """Whether a run of numbers is a run of storeys."""
    if max(p.bounds) > MAX_STOREY and not (p.many and max(p.bounds) <= 999):
        return False
    before = tokens[p.start - 1][2] if p.start > 0 else ""
    after = tokens[p.end][2] if p.end < len(tokens) else ""
    if before in _NUMBERS_OTHERS or \
            (after in _COUNTS_OTHERS and tokens[p.end - 1][0] == "N"):
        return False
    beside = p.before or p.after
    if any(tokens[k][0] == "B" for k in range(at, p.end)):
        return beside or any(t[0] == "U" for t in tokens)
    if p.any_strong:
        return beside or typical or has_plan
    if p.before and (p.joined or typical):
        return True if p.many else not _like_a_scale(p)
    if p.after and p.many and p.joined:
        return True
    return typical and p.joined and not _like_a_scale(p)


def _like_a_scale(p: _Phrase) -> bool:
    return len(p.bounds) == 2 and p.bounds[0] == 1 and \
        p.bounds[1] in (50, 75, 100, 125, 150, 200, 250, 500)
