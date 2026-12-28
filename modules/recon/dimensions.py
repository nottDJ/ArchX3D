"""
ArchX3D — Written dimensions against the lines they measure
============================================================
The strongest statement a drawing makes about its own size is a dimension:
``21'-6"`` written across two points says how far apart they are, in the
drafter's own words. This module compares the two. It answers two questions:

* **Is the scale right?** A dimension with its unit written on it fixes the
  size of a drawing unit outright. If most of them say an inch and the plan was
  read in millimetres, the building is being built 25 times too small.
* **Is the drawing itself consistent?** A dimension typed over by hand, or
  left behind when a wall moved, no longer matches the lines. The model follows
  the lines, so the person who believes the number has to be told.

It only ever *reports*. Which of the two is right is not something a program
can know, and rescaling a building because a number disagreed would turn one
wrong dimension into a whole wrong model.

What counts as evidence
-----------------------
What is compared is the text a reader sees — the text in the dimension's own
drawn block, which already carries any override, ``DIMLFAC`` factor, prefix
and rounding — against the distance between the dimension's definition points.

* Text with a unit on it (``21'-6"``, ``3.20 m``, ``900mm``) is absolute.
* A bare number (``7000``) is not: the unit is whichever one makes most of the
  drawing's bare numbers true, and the rest are checked against that. When no
  unit does, which is what an unusual ``DIMLFAC`` looks like, nothing is
  concluded.
* ``EQ``, ``VARIES``, ``3000 MIN`` and anything else that is not a plain length
  is passed over, as are angles, radii and ordinates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

#: Metres per unit, for the units a bare number may be written in.
UNITS: Dict[str, float] = {"mm": 0.001, "cm": 0.01, "m": 1.0,
                           "in": 0.0254, "ft": 0.3048}

_UNIT_NAMES = {"mm": "millimetre", "cm": "centimetre", "m": "metre",
               "in": "inch", "ft": "foot"}

#: Two scales are the same scale within this ratio.
SCALE_TOL = 0.01

#: At least this many written dimensions have to agree on something before it
#: is said of the whole drawing, and at least this share of them.
MIN_VOTES = 2
VOTE_SHARE = 0.6

#: Words after a length that do not change what it says.
_HARMLESS = r"(?:\s*(?:TYP|CLR|CLEAR|OVERALL|C/C|O/C|CRS|CTRS|NOM)\.?)*"

_FEET = re.compile(
    r"^(?P<feet>\d+)\s*(?:'|FT\.?)\s*(?:-?\s*(?P<inches>\d+(?:\.\d+)?)?"
    r"\s*-?\s*(?P<frac>\d+/\d+)?\s*(?:\"|''|IN\.?)?)?" + _HARMLESS + "$")
_INCHES = re.compile(
    r"^(?P<inches>\d+(?:\.\d+)?)?\s*-?\s*(?P<frac>\d+/\d+)?\s*(?:\"|''|IN\.?)"
    + _HARMLESS + "$")
_METRIC = re.compile(
    r"^(?P<value>\d+(?:[.,]\d+)?|[.,]\d+)\s*(?P<unit>MM|CM|M)?\.?" + _HARMLESS + "$")


@dataclass(frozen=True)
class Written:
    """A length as written: ``value`` in ``unit`` (``None``: not stated).

    ``rounding`` is the most the text can differ from the truth by having been
    rounded, in the same unit.
    """

    value: float
    unit: Optional[str]
    rounding: float


def plain(text: str) -> str:
    """Dimension text without its formatting codes, upper case, first line."""
    s = text or ""
    s = re.sub(r"\\S([^;]*?)[\^#/]([^;]*?);", r" \1/\2", s)       # stacked fraction
    s = re.split(r"\\X|\\P|\n", s)[0]                             # above the line
    s = re.sub(r"\\[ACFfHQTWp][^;]*;", "", s)
    s = re.sub(r"\\[LlOoKk~]", "", s)
    s = re.sub(r"%%[uUoO]", "", s)
    s = re.sub(r"[{}]", "", s)
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", "", s)                    # alternate units
    s = s.replace("\u2032", "'").replace("\u2033", '"').replace("\u2019", "'") \
         .replace("\u201d", '"').replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s).strip().upper()


def parse(text: str) -> Optional[Written]:
    """The length a dimension's text states, or ``None`` if it is not one."""
    s = plain(text)
    if not s or not any(ch.isdigit() for ch in s):
        return None
    for pattern in (_FEET, _INCHES):
        m = pattern.match(s)
        if not m:
            continue
        inches, step = 0.0, 1.0
        if m.group("inches"):
            inches = float(m.group("inches"))
            if "." in m.group("inches"):
                step = 10.0 ** -len(m.group("inches").split(".")[1])
        if m.group("frac"):
            top, bottom = (int(v) for v in m.group("frac").split("/"))
            if not bottom or top >= bottom:
                return None
            inches += top / bottom
            step = 1.0 / bottom
        feet = m.groupdict().get("feet")
        return Written(inches + 12.0 * float(feet or 0), "in", step / 2.0)
    m = _METRIC.match(s)
    if not m:
        return None
    number = m.group("value")
    digits = re.split(r"[.,]", number)
    if "," in number and len(digits[1]) == 3 and not m.group("unit"):
        return None                 # 7,000 is seven thousand, or seven
    decimals = len(digits[1]) if len(digits) > 1 else 0
    return Written(float(number.replace(",", ".")),
                   m.group("unit").lower() if m.group("unit") else None,
                   0.5 * 10.0 ** -decimals)


def _agrees(w: Written, unit: float, length: float) -> bool:
    # A tenth of a millimetre on top of the rounding, for a definition point
    # that was picked rather than typed.
    return abs(w.value * unit - length) <= w.rounding * unit * 1.02 + 1e-4


def check(refs: Sequence, scale_to_m: float) -> dict:
    """Compare every written dimension with the distance it is drawn across.

    ``refs`` are :class:`~modules.recon.read.DimRef`; their ``measurement`` is
    still in drawing units and their ``position`` in metres. Returns counts,
    the disagreements, and ``warnings`` in words for the person.
    """
    rows: List[Tuple[object, Written]] = []
    for ref in refs:
        if ref.kind not in ("linear", "aligned") or ref.measurement <= 0:
            continue
        w = parse(ref.printed)
        if w is not None and w.value > 0:
            rows.append((ref, w))
    out: dict = {"written": len(rows), "agree": 0, "disagree": [], "undecided": 0,
                 "bare_unit": None, "stated_scale_to_m": None, "warnings": []}
    if not rows:
        return out

    # -- the scale ----------------------------------------------------------
    marked = [(r, w) for r, w in rows if w.unit]
    ratios = sorted(w.value * UNITS[w.unit] / r.measurement for r, w in marked)
    if len(ratios) >= MIN_VOTES:
        middle = ratios[len(ratios) // 2]
        same = sum(1 for v in ratios if abs(v / middle - 1.0) <= SCALE_TOL)
        if same >= MIN_VOTES and same >= VOTE_SHARE * len(ratios):
            out["stated_scale_to_m"] = middle
            if abs(middle / scale_to_m - 1.0) > SCALE_TOL:
                example = next(r for r, w in marked
                               if abs(w.value * UNITS[w.unit] / r.measurement / middle
                                      - 1.0) <= SCALE_TOL)
                out["warnings"].append(
                    "the drawing's own dimensions disagree with the scale it was "
                    "read at: %d of %d say one drawing unit is %s, and the model "
                    "was built with %s. For example %r is written across %.3f m of "
                    "the model. Nothing was rescaled - check the drawing's units"
                    % (same, len(ratios), _unit_text(middle), _unit_text(scale_to_m),
                       plain(example.printed), example.measurement * scale_to_m))
                out["scale_conflict"] = True
                # Every dimension is out by the one factor; listing them all
                # as separate mistakes would bury the only thing that matters.
                return out

    # -- each dimension -----------------------------------------------------
    bare = [(r, w) for r, w in rows if not w.unit]
    unit = None
    if bare:
        votes = {name: sum(1 for r, w in bare
                           if _agrees(w, u, r.measurement * scale_to_m))
                 for name, u in UNITS.items()}
        name = max(UNITS, key=lambda k: votes[k])
        if votes[name] >= min(MIN_VOTES, len(bare)) and \
                votes[name] >= VOTE_SHARE * len(bare):
            unit = out["bare_unit"] = name
        else:
            out["undecided"] = len(bare)
    for ref, w in rows:
        if w.unit is None and unit is None:
            continue
        u = UNITS[w.unit or unit]
        length = ref.measurement * scale_to_m
        if _agrees(w, u, length):
            out["agree"] += 1
        else:
            out["disagree"].append({
                "text": plain(ref.printed), "written_m": round(w.value * u, 5),
                "drawn_m": round(length, 5),
                "difference_mm": round((w.value * u - length) * 1000, 2),
                "position": [round(ref.position[0], 3), round(ref.position[1], 3)],
                "layer": ref.layer})
    wrong = sorted(out["disagree"], key=lambda d: -abs(d["difference_mm"]))
    if wrong:
        w = wrong[0]
        compared = out["agree"] + len(wrong)
        out["warnings"].append(
            "%d of the drawing's %d written dimensions %s not match the lines "
            "%s drawn across: the furthest reads %s where the drawing measures "
            "%.3f m (%+.0f mm), near (%.2f, %.2f). The model follows the lines"
            % (len(wrong), compared, "does" if len(wrong) == 1 else "do",
               "it is" if len(wrong) == 1 else "they are", w["text"],
               w["drawn_m"], w["difference_mm"], *w["position"]))
    return out


def _unit_text(scale: float) -> str:
    for name, u in UNITS.items():
        if abs(scale / u - 1.0) <= SCALE_TOL:
            return "one %s" % _UNIT_NAMES[name]
    return "%.6g m" % scale
