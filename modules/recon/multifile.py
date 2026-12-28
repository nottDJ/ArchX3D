"""
ArchX3D — One building from several drawings
============================================
Most offices issue one drawing file per floor. This module turns such a set
into the single sheet the rest of the engine reads: every file is read on its
own, in its own unit, and laid out clear of the others under a storey title, so
that :mod:`modules.recon.levels` stacks them exactly as it stacks floors drawn
side by side in one file.

Why the plans are combined, and not the files
---------------------------------------------
Writing one DXF out of several means renaming blocks and layers that clash,
picking one state for a layer that is off in one file and on in another,
rescaling dimensions whose text says something else, and losing whatever the
writer does not support. All of those are questions the reader has already
answered, per file, by the time it returns a
:class:`~modules.recon.read.CadDrawing`: classified geometry in metres.

Nor is it enough to put those side by side and find the walls of the whole. The
wall stage learns from the sheet it looks at which layers hold walls and how
walls are drawn; asked about a floor with named layers and one without in one
go, it believes the first and loses the second. So every file goes through the
walls, openings and rooms stages alone (:func:`modules.recon.pipeline.read_plans`),
and what is combined is finished plans. A floor comes out the same whether it
arrives alone or among forty others.

Which floor a file is
---------------------
In this order, and always recorded with the answer:

1. what a person said;
2. the storey title (or wall layers) in the drawing itself;
3. the file's name: ``02_first_floor.dxf``, ``GF.dxf``, ``Level 3.dxf``;
4. its place in the list, bottom floor first. That is a guess and is
   reported as one.

A drawing outranks its file name, since a name is not drawn by the architect,
with one exception: when two drawings claim the same storey and their file
names do not, the title was copied along with the plan and the names are used.

What is refused
---------------
Two different drawings of the same floor, or a file with no readable plan, are
not worked around: leaving a floor out quietly makes a wrong building. An
elevation or a section *is* left out, because it says that it is not a floor,
and so is a second copy of the same file.
"""

from __future__ import annotations

import copy
import hashlib
import os
import re
from dataclasses import dataclass, field, fields, is_dataclass, replace
from typing import Dict, List, Optional, Sequence, Tuple

from . import levels as LV
from . import read as RD
from .explain import refusal

try:                            # titles that stand for several storeys
    from . import storey_titles as ST
except ImportError:             # pragma: no cover - always present in a release
    ST = None
from .ir import Drawing, ReconstructionError, UnitDecision

XY = Tuple[float, float]

#: Clear space between two drawings, metres, and as a share of the largest plan.
#: More than the reach of a title (``levels.TITLE_REACH``), or a title of one
#: drawing could name the plan of the next.
GAP = 8.0
GAP_RATIO = LV.TITLE_REACH_RATIO + 0.1

#: Line work further from the plan than this many times its size is a stray and
#: is not carried over; it would land on another floor.
STRAY_RATIO = 2.0
STRAY_MIN = 30.0

#: Layer of the titles written here, and their letter height in metres.
TITLE_LAYER = "ARCHX3D-FLOOR-TITLE"
TITLE_HEIGHT = 0.3

#: Most drawings accepted for one building.
MAX_DRAWINGS = 60

#: Where a file's floor came from.
YOU, TITLE, LAYER, NAME, ORDER = "you", "title", "layer", "file name", "order"


# ---------------------------------------------------------------------------
# File names
# ---------------------------------------------------------------------------

_ORDINAL_WORDS = "|".join(LV._ORDINALS)
_VIEW_WORDS = (
    (re.compile(r"\b(ELEVATIONS?|ELEV|ANSICHT|ALZADO|FACADES?)\b"), "elevation"),
    (re.compile(r"\b(SECTIONS?|SCHNITT|COUPE)\b"), "section"),
    (re.compile(r"\b(DETAILS?|SCHEDULES?|3D|PERSPECTIVE|RENDER)\b"), "detail"),
    (re.compile(r"\b(SITE|LOCATION|KEY) PLAN\b|\bSITE\b"), "site plan"),
)


def _name_words(filename: str) -> str:
    stem = os.path.splitext(os.path.basename((filename or "").replace("\\", "/")))[0]
    stem = re.sub(r"\.converted$", "", stem)
    stem = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stem)                # FirstFloor
    stem = re.sub(r"(?<=[A-Za-z]{3})(?=\d)", " ", stem)             # Level3
    words = LV._norm(stem)
    return re.sub(r"\bUGF\b", "UPPER GROUND", re.sub(r"\bLGF\b", "LOWER GROUND", words))


def level_from_filename(filename: str) -> Optional[LV.LevelTag]:
    """The storey a file name gives, or ``None``.

    The name is read with the same vocabulary as a plan title. A leading sheet
    number is not a storey (``02_first_floor`` is the first floor), a bare
    number is not one either, and a name that gives two is not evidence.
    """
    words = _name_words(filename).split()
    if not words:
        return None
    if re.fullmatch(r"\d{1,2} (FLOOR|FLR)", " ".join(words)):
        return LV.parse_level("LEVEL %s PLAN" % words[0])
    if len(words) > 1 and re.fullmatch(r"\d+", words[0]) and \
            not re.fullmatch(r"(FLOOR|FLR|LEVEL)", words[1]):
        words = words[1:]

    def read(text: str) -> Optional[LV.LevelTag]:
        for suffix in (" PLAN", " FLOOR PLAN"):
            tag = LV.parse_level(text + suffix)
            if tag is not None:
                return tag
        return None

    # Every shortest run of words that names a storey. "Basement 2" is one, not
    # a basement and something more; "ground and first" are two.
    runs: List[Tuple[int, int, LV.LevelTag]] = []
    for size in range(1, min(len(words), 6) + 1):
        for at in range(len(words) - size + 1):
            tag = read(" ".join(words[at:at + size]))
            if tag is None or tag.kind not in ("level", "roof", "typical"):
                continue
            inside = [r for r in runs if at <= r[0] and r[1] <= at + size]
            if any(r[2].key == tag.key for r in inside):
                continue
            runs = [r for r in runs if r not in inside] + [(at, at + size, tag)]
    if len({(tag.kind, tag.key) for _a, _b, tag in runs}) != 1:
        return None
    return replace(runs[0][2], text=os.path.basename(filename), source=NAME)


def floors_from_filename(filename: str) -> List[float]:
    """Every storey a file name gives: ``typical_1-9`` is nine. Often empty."""
    if ST is not None:
        stem = os.path.splitext(os.path.basename((filename or "").replace("\\", "/")))[0]
        words = re.sub(r"[_\s]+", " ", re.sub(r"\.converted$", "", stem))
        words = re.sub(r"^\d+[ -]+(?=[A-Za-z])", "", words)
        for text in (words + " PLAN", words + " FLOOR PLAN"):
            stated = ST.read(text)
            if stated is None or not stated.storeys or stated.several_plans:
                continue
            keys = [float(k) for k in stated.storeys]
            try:
                floors_title(keys)
            except ValueError:
                return []       # "ground and first": two plans, not one for both
            return keys
    tag = level_from_filename(filename)
    return [] if tag is None or tag.kind == "typical" else [tag.key]


def view_from_filename(filename: str) -> Optional[str]:
    """``elevation``, ``section``... when the name says it is not a floor plan."""
    words = _name_words(filename)
    return next((view for pattern, view in _VIEW_WORDS if pattern.search(words)), None)


def floor_name(key: float) -> str:
    if key == -0.5:
        return "Lower ground floor"
    return LV._canonical(key)


def floor_title(key: float, building: Optional[str] = None) -> str:
    """A plan title that :func:`levels.parse_level` reads back as ``key``."""
    if key >= 99:
        text = "ROOF PLAN"
    elif key == int(key) and key > 0:
        text = "LEVEL %d FLOOR PLAN" % key if key > 12 else \
            floor_name(key).upper() + " PLAN"
    else:
        text = floor_name(key).upper() + " PLAN"
    if building:
        text = "%s %s" % (building, text)
    tag = LV.parse_level(text)
    if tag is None or tag.key != key:
        raise ValueError("there is no plan title for storey %r" % key)
    return text


def floors_title(keys: Sequence[float], building: Optional[str] = None) -> str:
    """:func:`floor_title` for a plan that stands for one storey or several."""
    keys = sorted(keys)
    if len(keys) == 1:
        return floor_title(keys[0], building)

    def nth(key: float) -> str:
        n = int(key)
        return "%d%s" % (n, "TH" if 10 < n % 100 < 14 else
                         {1: "ST", 2: "ND", 3: "RD"}.get(n % 10, "TH"))
    whole = all(k == int(k) and 0 < k < 98 for k in keys)
    if whole and keys[-1] - keys[0] == len(keys) - 1:
        text = "TYPICAL FLOOR PLAN (%s TO %s FLOOR)" % (nth(keys[0]), nth(keys[-1]))
    else:
        text = "TYPICAL %s FLOOR PLAN" % ", ".join(nth(k) for k in keys)
    stated = ST.read(text) if ST is not None and whole else None
    if stated is None or [float(k) for k in stated.storeys] != keys:
        raise ValueError("one plan cannot stand for %s"
                         % ", ".join(floor_name(k).lower() for k in keys))
    return "%s %s" % (building, text) if building else text


#: Storeys a person can choose for a drawing, bottom to top.
def floor_choices(top: int = 60) -> List[Tuple[float, str]]:
    keys = [-4.0, -3.0, -2.0, -1.0, -0.5, 0.0, 0.5] + [float(n) for n in range(1, top + 1)]
    return [(k, floor_name(k)) for k in keys + [99.0]]


def is_floor(key: object) -> bool:
    return not isinstance(key, bool) and isinstance(key, (int, float)) and \
        any(key == k for k, _name in floor_choices())


# ---------------------------------------------------------------------------
# One file on its own
# ---------------------------------------------------------------------------

@dataclass
class Found:
    """What one file turned out to hold. Everything here survives as JSON."""

    #: plan | elevation | section | site plan | detail | none
    kind: str = "plan"
    reason: str = ""
    unit: str = ""
    scale_to_m: float = 1.0
    unit_conflict: Optional[str] = None
    size: Tuple[float, float] = (0.0, 0.0)
    rooms: int = 0
    #: One row per storey: ``{"key", "name", "copy", "source", "title"}``; a plan
    #: nothing names has ``key`` ``None``. A plan standing for several storeys has
    #: a row for each, all but the lowest marked ``copy``.
    storeys: List[dict] = field(default_factory=list)
    #: The plan's own title says "typical" without saying which floors.
    typical: bool = False
    #: It repeats one floor plate without saying which floors those are.
    repeated: bool = False
    building: Optional[str] = None
    sha256: str = ""

    def as_dict(self) -> dict:
        out = dict(self.__dict__)
        out["size"] = list(self.size)
        return out

    @classmethod
    def from_dict(cls, data: dict) -> "Found":
        known = {k: v for k, v in (data or {}).items() if k in cls.__dataclass_fields__}
        known["size"] = tuple(known.get("size") or (0.0, 0.0))
        return cls(**known)


def file_hash(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inspect(path: str, *, name: Optional[str] = None,
            user_scale: Optional[float] = None) -> Found:
    """Read one file and say what it holds. Never raises for a bad drawing.

    The file is reconstructed for real, alone: that is the only honest answer
    to "is there a floor plan in here", and it is the same engine that will
    build it.
    """
    from .pipeline import reconstruct

    name = name or os.path.basename(path)
    found = Found(sha256=file_hash(path))
    view = view_from_filename(name)
    try:
        cad = RD.read(path, user_scale=user_scale)
    except ReconstructionError as exc:
        found.kind, found.reason = "none", _first(exc)
        return found
    found.unit = cad.units.unit_name
    found.scale_to_m = cad.units.scale_to_m
    found.unit_conflict = cad.units.conflict
    try:
        drawing = reconstruct(path, sheets=[cad], strict=False)
        problem = None if drawing.validation.get("ok") else \
            (drawing.validation.get("errors") or ["no building was found in it"])[0]
    except ReconstructionError as exc:
        drawing, problem = None, _first(exc)

    detail = {s["id"]: s for s in
              (drawing.level_structure.get("structures") or [] if drawing else [])}
    levels = [l for b in (drawing.buildings if drawing else []) for l in b.levels]
    if not levels:
        views = {t["level"]["kind"] for t in
                 (drawing.level_structure.get("titles") or [] if drawing else [])
                 if t.get("level") and t["level"]["kind"] in ("elevation", "section")}
        if len(views) >= 1:
            found.kind = sorted(views)[0]
        else:
            found.kind = view or "none"
        found.reason = "" if found.kind != "none" else \
            problem or "no floor plan was found in it"
        return found

    for level in levels:
        tag = (detail.get(level.stats.get("structure")) or {}).get("level")
        copied = bool(getattr(level, "repeats", None))
        key = tag["key"] if tag else None
        if tag and tag["kind"] == "typical" and not copied:
            found.typical, key = True, None
        if copied:
            named = LV.parse_level(level.name + " PLAN")
            key = named.key if named else None
            if key is not None:
                found.typical = False
        found.storeys.append({
            "key": key, "name": level.name if key is not None else None, "copy": copied,
            "source": tag["source"] if tag else None, "title": level.title})
    originals = [l for l in levels if not getattr(l, "repeats", None)]
    found.rooms = sum(len(l.rooms) for l in originals)
    main = max(originals, key=lambda l: (len(l.rooms), l.bounds_max[0] - l.bounds_min[0]))
    found.size = (round(main.bounds_max[0] - main.bounds_min[0], 2),
                  round(main.bounds_max[1] - main.bounds_min[1], 2))
    found.repeated = bool(drawing.level_structure.get("congruent")) and \
        all(row["key"] is None for row in found.storeys)
    names = {b.designation for b in drawing.buildings if b.designation}
    found.building = names.pop() if len(names) == 1 else None

    if all(row["key"] is None for row in found.storeys) and not found.typical:
        # Nothing in the drawing calls it a floor. Its name may call it
        # something else, and a site plan's own title does.
        site = any(t.get("level") and t["level"]["kind"] == "site" and not t.get("rejected")
                   for t in drawing.level_structure.get("titles") or [])
        if view or site:
            found.kind = view or "site plan"
            return found
    if problem:
        found.kind, found.reason = "none", problem
    return found


def _first(exc: ReconstructionError) -> str:
    return str(exc.failures[0] if exc.failures else exc)


# ---------------------------------------------------------------------------
# Which floor each file is
# ---------------------------------------------------------------------------

@dataclass
class Entry:
    """One file of the set, what it holds and what a person said about it."""

    path: str
    name: str
    found: Found
    #: Storeys chosen by a person, or ``None`` to work them out. More than one
    #: when the one plan stands for all of them.
    floors: Optional[List[float]] = None
    #: ``True`` uses the file even if it does not look like a plan; ``False``
    #: leaves it out.
    include: Optional[bool] = None

    # -- settled by :func:`settle` ------------------------------------------
    #: used | left out | problem
    status: str = "used"
    reason: str = ""
    keys: List[float] = field(default_factory=list)
    source: Optional[str] = None
    notes: List[str] = field(default_factory=list)

    @property
    def names_itself(self) -> bool:
        """It holds several plans and its own titles say which floors they are."""
        return sum(1 for s in self.found.storeys
                   if s["key"] is not None and not s.get("copy")) > 1

    def as_dict(self) -> dict:
        return {
            "status": self.status, "reason": self.reason or None,
            "floors": [{"key": k, "name": self._called(k)} for k in self.keys],
            "source": self.source, "notes": list(self.notes),
            "movable": self.status != "left out" and not self.names_itself,
        }

    def _called(self, key: float) -> str:
        if self.source in (TITLE, LAYER):
            for row in self.found.storeys:
                if row["key"] == key and row["name"]:
                    return row["name"]
        return floor_name(key)


_A_VIEW = {"elevation": "an elevation", "section": "a section", "detail": "a detail sheet",
           "site plan": "a site plan"}


def settle(entries: Sequence[Entry]) -> List[Entry]:
    """Decide each file's storey. Returns the entries, bottom floor first.

    Files left out come last. ``problems`` says what has to be put right
    before the set can be built.
    """
    for e in entries:
        e.status, e.reason, e.keys, e.source, e.notes = "used", "", [], None, []
        if e.include is False:
            e.status, e.reason = "left out", "You left this drawing out."
        elif e.found.kind in _A_VIEW and e.include is not True:
            e.status = "left out"
            e.reason = "This is %s, not a floor plan, so it is not used." % _A_VIEW[e.found.kind]
        elif e.found.kind == "none":
            e.status = "problem"
            e.reason = "No floor plan could be read from it. %s" % (
                refusal([e.found.reason])["reason"])
        if e.found.unit_conflict and e.status == "used":
            e.notes.append("Its header states another unit; it was read in %s, which its "
                           "walls agree with." % e.found.unit)

    used = [e for e in entries if e.status == "used"]
    for e in used:
        own = sorted({s["key"] for s in e.found.storeys if s["key"] is not None})
        name = floors_from_filename(e.name)
        if e.names_itself:
            e.keys, e.source = own, TITLE
        elif e.floors:
            e.keys, e.source = sorted(float(k) for k in e.floors), YOU
        elif own:
            row = next(s for s in e.found.storeys if s["key"] is not None)
            e.keys, e.source = own, row["source"] or TITLE
            if name and name != own:
                e.notes.append("The file name says %s but the drawing is titled %r. "
                               "The title was used." % (_these(name), row["title"] or
                                                        row["name"]))
        elif len(name) == 1 or name and len(e.found.storeys) == 1:
            e.keys, e.source = name, NAME

    _copied_titles(used)
    _same_floor_twice(used)
    _by_order([e for e in used if e.status == "used"])

    def rank(e: Entry):
        return ({"used": 0, "problem": 1, "left out": 2}[e.status],
                min(e.keys) if e.keys else 1000.0)
    return sorted(entries, key=rank)


def _these(keys: Sequence[float]) -> str:
    """``first floor``, or ``first floor to ninth floor``."""
    keys = sorted(keys)
    first = floor_name(keys[0]).lower()
    return first if len(keys) == 1 else "%s to %s" % (first, floor_name(keys[-1]).lower())


def _claims(used: Sequence[Entry]) -> Dict[Tuple[Optional[str], float], List[Entry]]:
    out: Dict[Tuple[Optional[str], float], List[Entry]] = {}
    for e in used:
        if e.status == "used":
            for k in e.keys:
                out.setdefault((e.found.building, k), []).append(e)
    return out


def _copied_titles(used: Sequence[Entry]) -> None:
    """Drawings with the same title and different file names: use the names."""
    for (_b, key), group in sorted(_claims(used).items(), key=lambda kv: kv[0][1]):
        if len(group) < 2 or any(e.source not in (TITLE, NAME) or e.names_itself for e in group):
            continue
        names = [floors_from_filename(e.name) for e in group]
        keys = [k for n in names for k in n]
        taken = {k for e in used if e not in group and e.status == "used" for k in e.keys}
        if not all(names) or len(set(keys)) != len(keys) or taken & set(keys):
            continue
        for e, n in zip(group, names):
            if e.keys != n:
                e.notes = [t for t in e.notes if not t.startswith("The file name says")]
                e.notes.append("Titled %s like another drawing here, so the file name was "
                               "used instead. Check it." % floor_name(key).lower())
            e.keys, e.source = n, NAME


def _same_floor_twice(used: Sequence[Entry]) -> None:
    for (_b, key), group in sorted(_claims(used).items(), key=lambda kv: kv[0][1]):
        group = [e for e in group if e.status == "used"]
        kept: List[Entry] = []
        for e in group:
            twin = next((k for k in kept if k.found.sha256 == e.found.sha256), None)
            if twin is not None:
                e.status, e.keys = "left out", []
                e.reason = "This is the same file as %s, so it is used once." % twin.name
            else:
                kept.append(e)
        if len(kept) > 1:
            names = " and ".join((", ".join(e.name for e in kept[:-1]), kept[-1].name))
            for e in kept:
                e.status = "problem"
                e.reason = ("%s are both %s. Give one of them another floor, or remove it."
                            % (names, floor_name(key).lower()))


def _by_order(used: Sequence[Entry]) -> None:
    """A floor for each file that names none, from its place in the list."""
    open_ = [e for e in used if not e.keys]
    if not open_:
        return
    alone = len(used) == len(open_)
    taken = {k for e in used for k in e.keys}
    above: Optional[float] = None
    for at, e in enumerate(used):
        if e.keys:
            above = max(e.keys)
            continue
        if e.found.repeated:
            e.notes.append("It holds %d plans and does not say which floors they are. Put "
                           "them in order in the review step." % len(e.found.storeys))
            continue
        if above is None:
            following = next((min(o.keys) for o in used[at:] if o.keys), None)
            behind = sum(1 for o in used[:at] if not o.keys)
            ahead = next((n for n, o in enumerate(used[at:]) if o.keys), 0)
            key = float(behind) if following is None else float(following) - ahead
        else:
            key = float(int(above)) + 1.0 if above >= 0 else (
                0.0 if above == -0.5 else float(int(above)) + 1.0)
        if key in taken or not is_floor(key) or (above is not None and above >= 90):
            e.status = "problem"
            e.reason = ("Neither the drawing nor its file name says which floor this is. "
                        "Choose its floor.")
            continue
        e.keys, e.source = [key], ORDER
        taken.add(key)
        above = key
        if not (alone and len(used) == 1):
            e.notes.append("Neither the drawing nor its file name says which floor this is, "
                           "so it was taken from the order of the files. Check it.")


def in_order(entries: Sequence[Entry]) -> None:
    """Take the list itself as the answer: bottom floor first, as given."""
    settle(entries)
    listed = [e for e in entries if e.status != "left out" and e.found.kind != "none"]
    key = None
    for e in listed:
        if e.names_itself:
            key = max(e.keys)
            continue
        own = e.keys[0] if e.keys else None
        if key is None:
            key = own if own is not None and e.source != ORDER else 0.0
        elif own is not None and own >= 90 and e is listed[-1]:
            key = own
        else:
            key = float(int(key)) + 1.0 if key >= 0 else min(0.0, float(int(key)) + 1.0)
        span = len(e.keys) if len(e.keys) > 1 else 1
        e.floors = [key + n for n in range(span)]
        key = e.floors[-1]


def problems(entries: Sequence[Entry]) -> List[str]:
    """What stops this set from being one building; empty when nothing does."""
    out = ["%s: %s" % (e.name, e.reason) for e in entries if e.status == "problem"]
    if not any(e.status == "used" for e in entries) and not out:
        out.append("None of these drawings is a floor plan.")
    return out


# ---------------------------------------------------------------------------
# The set as the build is given it
# ---------------------------------------------------------------------------

@dataclass
class Sheet:
    """One file, settled: all the reconstruction needs to place it."""

    path: str
    name: str
    #: Written under its plan; ``None`` when its own titles are kept.
    title: Optional[str] = None
    source: Optional[str] = None

    def as_dict(self) -> dict:
        return {"file": os.path.basename(self.path), "name": self.name,
                "title": self.title, "source": self.source}


def sheets(entries: Sequence[Entry]) -> List[Sheet]:
    """The files to build from, with the titles they still need."""
    out = []
    for e in entries:
        if e.status != "used":
            continue
        title = None
        if e.source not in (TITLE, LAYER, None):
            title = floors_title(e.keys, e.found.building)
        out.append(Sheet(path=e.path, name=e.name, title=title,
                         source=e.source if title else None))
    return out


def _clone(cad: RD.CadDrawing, dx: float = 0.0, dy: float = 0.0,
           prefix: str = "") -> RD.CadDrawing:
    """A drawing moved by ``(dx, dy)``, sharing nothing with the original.

    Every field that holds a place on the sheet is listed here. The test
    ``test_every_place_in_a_drawing_is_moved`` compares this with the reader's
    records, so a field added there cannot be forgotten here.
    """
    def at(p):
        return None if p is None else (p[0] + dx, p[1] + dy)

    def box(b):
        return None if b is None else (b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy)

    out = copy.copy(cad)
    out.prims = [replace(p, id=prefix + p.id, points=[at(q) for q in p.points])
                 for p in cad.prims]
    out.arcs = [replace(a, id=prefix + a.id, centre=at(a.centre)) for a in cad.arcs]
    out.labels = [replace(t, id=prefix + t.id, point=at(t.point), extent=box(t.extent),
                          anchor=at(t.anchor)) for t in cad.labels]
    out.inserts = [replace(i, id=prefix + i.id, point=at(i.point), extents=box(i.extents),
                           attributes=dict(i.attributes)) for i in cad.inserts]
    out.dimension_refs = [replace(d, id=prefix + d.id, position=at(d.position))
                          for d in cad.dimension_refs]
    out.hatches = [replace(h, id=prefix + h.id, boundary=[at(q) for q in h.boundary])
                   for h in cad.hatches]
    out.dimensions, out.warnings = list(cad.dimensions), list(cad.warnings)
    out.sheets = list(cad.sheets)
    out.layer_table = {k: dict(v) for k, v in cad.layer_table.items()}
    out.insert_counts, out.layer_counts = dict(cad.insert_counts), dict(cad.layer_counts)
    out.layer_survey, out.timings = dict(cad.layer_survey), dict(cad.timings)
    out.bounds_min, out.bounds_max = at(cad.bounds_min), at(cad.bounds_max)
    if cad.outlying:
        out.outlying = dict(cad.outlying, bounds=box(cad.outlying["bounds"]))
    return out


def _near(cad: RD.CadDrawing) -> Tuple[RD.CadDrawing, int]:
    """The drawing without what lies far off its plan, and how much that was."""
    x0, y0 = cad.bounds_min
    x1, y1 = cad.bounds_max
    reach = max(STRAY_MIN, STRAY_RATIO * max(x1 - x0, y1 - y0))

    def near(p) -> bool:
        return x0 - reach <= p[0] <= x1 + reach and y0 - reach <= p[1] <= y1 + reach

    out = copy.copy(cad)
    out.prims = [p for p in cad.prims if p.points and all(near(q) for q in p.points)]
    out.arcs = [a for a in cad.arcs if near(a.centre)]
    out.labels = [t for t in cad.labels if near(t.point)]
    out.inserts = [i for i in cad.inserts if near(i.point)]
    out.dimension_refs = [d for d in cad.dimension_refs if near(d.position)]
    out.hatches = [h for h in cad.hatches if all(near(q) for q in h.boundary)]
    return out, len(cad.prims) - len(out.prims)


def _extent(cad: RD.CadDrawing) -> Tuple[float, float, float, float]:
    xs, ys = [cad.bounds_min[0], cad.bounds_max[0]], [cad.bounds_min[1], cad.bounds_max[1]]
    for p in cad.prims:
        xs += [q[0] for q in p.points]
        ys += [q[1] for q in p.points]
    for t in cad.labels:
        b = t.extent or (*t.point, *t.point)
        xs += [b[0], b[2]]
        ys += [b[1], b[3]]
    for p in [a.centre for a in cad.arcs] + [i.point for i in cad.inserts]:
        xs.append(p[0])
        ys.append(p[1])
    return min(xs), min(ys), max(xs), max(ys)


def _retitle(cad: RD.CadDrawing, title: str) -> RD.CadDrawing:
    """The drawing with ``title`` the only storey it names, under its main plan."""
    def names_a_storey(text: str) -> bool:
        tag = LV.parse_level(text)
        return tag is not None and tag.kind in ("level", "roof", "typical")

    cad = copy.copy(cad)
    cad.labels = [t for t in cad.labels if not names_a_storey(t.text)]
    x0, y0, x1, _y1 = _main_plan(cad)
    width = len(title) * TITLE_HEIGHT * 0.8
    left = (x0 + x1 - width) / 2.0
    base = y0 - 0.1 - TITLE_HEIGHT
    cad.labels.append(RD.Label(
        id=(cad.labels[0].id.partition(":")[0] if cad.labels else "f") + ":floor-title",
        text=title, point=(left, base), height=TITLE_HEIGHT,
        layer=TITLE_LAYER, extent=(left, base, left + width, base + TITLE_HEIGHT),
        anchor=(left, base)))
    return cad


def _main_plan(cad: RD.CadDrawing) -> Tuple[float, float, float, float]:
    """Bounds of the largest plan in a drawing: a house, not its garage."""
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    lines = [LineString(p.points).buffer(0.5) for p in RD.frame_prims(cad)
             if len(p.points) >= 2 and p.length > 0]
    if not lines:
        return (*cad.bounds_min, *cad.bounds_max)
    merged = unary_union(lines)
    parts = list(getattr(merged, "geoms", [merged]))
    big = max(parts, key=lambda g: g.envelope.area)
    x0, y0, x1, y1 = big.bounds
    return x0 + 0.5, y0 + 0.5, x1 - 0.5, y1 - 0.5


@dataclass
class Combined:
    #: Every sheet as read, in metres, laid out clear of the others.
    sheets: List[RD.CadDrawing]
    #: Where each lies, metres.
    regions: List[Tuple[Sheet, Tuple[float, float, float, float]]]


def combine(plan: Sequence[Sheet], *, user_scale: Optional[float] = None) -> Combined:
    """Every sheet in one frame, in metres, clear of one another."""
    if not plan:
        raise ReconstructionError("there is no floor plan to build from", stage="read",
                                  failures=["none of the drawings is a floor plan"])
    read: List[RD.CadDrawing] = []
    for sheet in plan:
        try:
            cad = RD.read(sheet.path, user_scale=user_scale)
        except ReconstructionError as exc:
            raise ReconstructionError("%s: %s" % (sheet.name, exc), stage=exc.stage,
                                      diagnostics=exc.diagnostics,
                                      failures=["%s: %s" % (sheet.name, f)
                                                for f in exc.failures or [str(exc)]]) from exc
        cad, strays = _near(cad)
        if strays:
            cad.warnings = cad.warnings + [
                "%d lines far away from the plan were left out" % strays]
        cad = _clone(cad)
        cad.source_path = os.path.join(os.path.dirname(cad.source_path), sheet.name)
        read.append(cad)

    gap = max(GAP, GAP_RATIO * max(
        max(c.bounds_max[0] - c.bounds_min[0], c.bounds_max[1] - c.bounds_min[1])
        for c in read)) + 2.0
    out = Combined([], [])
    x = 0.0
    for n, (sheet, cad) in enumerate(zip(plan, read), 1):
        x0, y0, x1, y1 = _extent(cad)
        # The first plan keeps its place, so one file reads as it would alone.
        dx = 0.0 if n == 1 else x - x0
        out.sheets.append(_clone(cad, dx, 0.0, prefix="f%d:" % n))
        out.regions.append((sheet, (x0 + dx, y0, x1 + dx, y1)))
        x = x1 + dx + gap
    return out


def _one_sheet(sheets: Sequence[RD.CadDrawing]) -> RD.CadDrawing:
    """The sheets as a single drawing, for the stages that look at all of it."""
    first = sheets[0]
    out = RD.CadDrawing(source_path=first.source_path, dxf_version=first.dxf_version,
                        north_deg=first.north_deg)
    checks: Dict[str, object] = {"written": 0, "agree": 0, "undecided": 0, "disagree": []}
    for cad in sheets:
        for name in ("prims", "arcs", "labels", "inserts", "dimensions",
                     "dimension_refs", "hatches", "sheets"):
            getattr(out, name).extend(getattr(cad, name))
        out.warnings += ["%s: %s" % (os.path.basename(cad.source_path), w)
                         for w in cad.warnings]
        for layer, state in cad.layer_table.items():
            seen = out.layer_table.setdefault(layer, dict(state))
            for flag, value in state.items():
                seen[flag] = seen.get(flag, value) and value
        for name in ("insert_counts", "layer_counts"):
            tally = getattr(out, name)
            for layer, count in getattr(cad, name).items():
                tally[layer] = tally.get(layer, 0) + count
        out.layer_survey.update(cad.layer_survey)
        for key in ("written", "agree", "undecided"):
            checks[key] += int(cad.dimension_check.get(key) or 0)
        checks["disagree"] += list(cad.dimension_check.get("disagree") or [])
        out.outlying = out.outlying or cad.outlying
        for step, seconds in cad.timings.items():
            out.timings[step] = round(out.timings.get(step, 0.0) + seconds, 4)
    out.dimension_check = checks
    out.bounds_min = (min(c.bounds_min[0] for c in sheets), min(c.bounds_min[1] for c in sheets))
    out.bounds_max = (max(c.bounds_max[0] for c in sheets), max(c.bounds_max[1] for c in sheets))
    units = [c.units for c in sheets]
    names = [os.path.basename(c.source_path) for c in sheets]
    # The scale is 1: the sheets are in metres, and converting back to "the"
    # drawing's units has no meaning for more than one.
    out.units = UnitDecision(
        scale_to_m=1.0, unit_name=" and ".join(dict.fromkeys(u.unit_name for u in units)),
        method="per drawing", confidence=min(u.confidence for u in units),
        reason="each drawing was read in its own unit: %s" % "; ".join(
            "%s in %s" % (n, u.unit_name) for n, u in zip(names, units)),
        conflict="; ".join("%s: %s" % (n, u.conflict)
                           for n, u in zip(names, units) if u.conflict) or None)
    return out


#: Ids the engine numbers per sheet: walls, rooms, openings, nodes, structures.
_NUMBERED = re.compile(r"([a-z]+)(\d+)")


def join(plans: Sequence, sheets: Sequence[Sheet]) -> object:
    """Finished plans of several sheets as if they had come from one.

    The floor titles are written only now. While a sheet is being read they
    would be one more piece of lettering in a drawing that did not have it.

    Each sheet numbers its walls and rooms from one, so the ids of every sheet
    after the first go on where the last one stopped.
    """
    from .pipeline import Plans
    from .structure import Partition
    from .topology import RoomResult
    from .walls import WallResult

    last: Dict[str, int] = {}
    structures, unassigned, close_pairs, dropped = [], [], [], {}
    walls, rooms = [], []
    for sheet in plans:
        own: Dict[str, str] = {}
        top = dict(last)
        for thing in [*sheet.part.structures, *sheet.walls.walls, *sheet.rooms.rooms,
                      *sheet.rooms.nodes,
                      *(x for s in sheet.part.structures
                        for x in (*s.walls, *s.rooms, *s.spaces, *s.openings, *s.nodes))]:
            m = _NUMBERED.fullmatch(thing.id)
            if m is None:           # pragma: no cover - ids are all numbered
                raise ValueError("cannot renumber id %r" % thing.id)
            number = last.get(m.group(1), 0) + int(m.group(2))
            own[thing.id] = "%s%d" % (m.group(1), number)
            top[m.group(1)] = max(top.get(m.group(1), 0), number)
        last = top
        done: set = set()
        for group in (sheet.part.structures, sheet.walls.walls, sheet.rooms.rooms,
                      sheet.rooms.nodes, sheet.part.unassigned, sheet.part.close_pairs):
            for thing in group:
                _renumber(thing, own, done)
        structures += sheet.part.structures
        unassigned += sheet.part.unassigned
        close_pairs += sheet.part.close_pairs
        walls += sheet.walls.walls
        rooms += sheet.rooms.rooms
        for key, value in sheet.dropped.items():
            dropped[key] = dropped.get(key, 0) + (len(value) if isinstance(value, list)
                                                  else value)
    return Plans(
        cad=_one_sheet([p.cad if not s.title else _retitle(p.cad, s.title)
                        for p, s in zip(plans, sheets)]),
        walls=WallResult(
            walls=walls, faces=[f for p in plans for f in p.walls.faces],
            method=" and ".join(dict.fromkeys(p.walls.method for p in plans)),
            leftovers={k: v for n, p in enumerate(plans, 1)
                       for k, v in (("f%d:%s" % (n, k), v)
                                    for k, v in p.walls.leftovers.items())},
            stats={"sheets": [p.walls.stats for p in plans]}),
        part=Partition(structures=structures, unassigned=unassigned, close_pairs=close_pairs,
                       plot_lines=set().union(*(p.part.plot_lines for p in plans)),
                       stats={"sheets": [p.part.stats for p in plans],
                              "structures": len(structures)}),
        rooms=RoomResult(**{**{f.name: getattr(plans[0].rooms, f.name)
                               for f in fields(plans[0].rooms)},
                            "rooms": rooms, "nodes": [n for p in plans for n in p.rooms.nodes],
                            "stats": {"sheets": [p.rooms.stats for p in plans]}}),
        dropped=dropped)


def _renumber(thing, own: Dict[str, str], done: set) -> None:
    """Replace every id in a record, wherever in it the id is written.

    Whole strings only: an id inside a sentence is not one. ``done`` keeps a
    wall that is listed twice from being renumbered twice.
    """
    if id(thing) in done:
        return
    done.add(id(thing))

    def of(value):
        if isinstance(value, str):
            return own.get(value, value)
        if isinstance(value, list):
            # In place: a structure's list of walls may be held elsewhere too.
            value[:] = [of(v) for v in value]
            return value
        if isinstance(value, tuple):
            return tuple(of(v) for v in value) if any(isinstance(v, (str, tuple))
                                                      for v in value) else value
        if isinstance(value, dict):
            return {of(k): of(v) for k, v in value.items()}
        if is_dataclass(value) and not isinstance(value, type):
            _renumber(value, own, done)
        return value

    if isinstance(thing, dict):
        for key in list(thing):
            thing[key] = of(thing[key])
    else:
        for f in fields(thing):
            setattr(thing, f.name, of(getattr(thing, f.name)))


def reconstruct(plan: Sequence[Sheet], *, user_scale: Optional[float] = None,
                **options) -> Drawing:
    """:func:`modules.recon.pipeline.reconstruct`, for a set of drawings."""
    from . import pipeline

    combined = combine(plan, user_scale=user_scale)
    drawing = pipeline.reconstruct(plan[0].path, sheets=combined.sheets,
                                   join=lambda plans: join(plans, plan), **options)
    _attribute(drawing, combined)
    return drawing


def _attribute(drawing: Drawing, combined: Combined) -> None:
    """Record which file each storey came from, and how it got its name.

    The titles written by :func:`_retitle` exist to be read by the storey
    logic; reported as they stand they would claim that the drawing named the
    floor. A floor taken from the order of the files is put up for review.
    """
    seen = set()
    guessed = []
    for building in drawing.buildings:
        for level in building.levels:
            cx = (level.bounds_min[0] + level.bounds_max[0]) / 2.0
            sheet = next((s for s, r in combined.regions if r[0] <= cx <= r[2]), None)
            if sheet is None:       # pragma: no cover - regions cover every plan
                continue
            seen.add(sheet.path)
            level.source_path = os.path.abspath(sheet.path)
            level.stats["drawing"] = sheet.name
            level.evidence.insert(0, "drawn in %s" % sheet.name)
            if not sheet.title or level.title != sheet.title:
                continue
            how = {NAME: "named from the file name %r" % sheet.name,
                   ORDER: "floor assumed from the order of the files",
                   YOU: "floor set by hand"}[sheet.source]
            level.evidence = [how if e == "titled %r" % sheet.title else e
                              for e in level.evidence]
            level.title = None
            if level.designation == "confirmed":
                continue            # put in order by hand in the review step
            level.designation = {NAME: "file", ORDER: "assumed", YOU: "confirmed"}[sheet.source]
            if sheet.source == ORDER:
                guessed.append((sheet, level))
    missing = [s.name for s, _r in combined.regions if s.path not in seen]
    if missing:
        raise ReconstructionError(
            "no floor was built from %s" % ", ".join(missing), stage="levels",
            failures=["%s gave no floor when the drawings were put together" % m
                      for m in missing])
    if guessed:
        drawing.review.append({
            "code": "FILE_ORDER_ASSUMED",
            "message": "neither the drawing nor the file name says which floor %s; the "
                       "order of the files was used. Check the floor order"
                       % " or ".join("%s is" % s.name for s, _l in guessed),
            "structures": [l.stats.get("structure") for _s, l in guessed]})
        drawing.validation["review"] = len(drawing.review)
    drawing.stats["drawings"] = [
        {"file": s.name, "unit": c.units.unit_name, "scale_to_m": c.units.scale_to_m}
        for (s, _r), c in zip(combined.regions, combined.sheets)]
