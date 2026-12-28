"""
ArchX3D — DXF reading: entities in, classified metric geometry out
==================================================================
The only module that knows what a DXF is. Everything downstream sees
:class:`CadDrawing` — flat lists of classified polylines, labels and dimension
measurements, in metres, in a local frame.

What this stage is responsible for
----------------------------------
* **Flattening.** Architectural DXFs put the building inside blocks, blocks
  inside blocks, and blocks inside xrefs. A reader that only walks modelspace
  sees the INSERT markers and none of the geometry. Every INSERT is expanded
  recursively through its own transform, with a depth cap so a self-referential
  block cannot hang the process.
* **Curve flattening.** ARC, CIRCLE, ELLIPSE and SPLINE become polylines, since
  every stage after this one reasons about straight segments. Door swing arcs
  are kept as arcs *as well*, because their radius is the door width and their
  chord tells you the leaf direction — evidence that flattening destroys.
* **Coordinate correctness.** Entities carry an extrusion vector; an entity
  drawn on a flipped OCS has coordinates that mean nothing until the OCS->WCS
  transform is applied. Skipping this is how a plan comes out mirrored.
* **Every kind of drawn line.** Multilines are expanded into the lines they
  show, wide polylines into the outline they fill, hatches into their boundary
  however it is stored, and objects of add-on programs into the picture the
  file keeps of them. What cannot be read is named in a warning, never dropped
  in silence.
* **What is shown, and only that.** A dynamic block carries every state it can
  take, all but one hidden; and a frozen insert hides all of its contents.
* **Sheets.** A plan drawn on layout tabs instead of in model space is read
  from them, one floor to a tab, laid out side by side under the tabs' names.
* **Classification.** Every entity is labelled by :mod:`modules.recon.classify`
  before anything looks at its geometry, and the label travels with it.
* **Units and normalisation.** One scale factor, resolved from evidence, is
  applied once. The local frame's origin is the minimum corner of the
  *building* geometry — not of the sheet, which would put the origin somewhere
  in the title block half a kilometre away.

What this stage is explicitly *not* responsible for: deciding what is a wall.
It reports what the drawing contains and what each thing was classified as.

Sheet vs building
-----------------
The origin is derived from wall-ish geometry only. The failing plan's extents
run from (-725, -522) to (239, 416) because of notes and dimension strings,
while the building occupies (-649, -217) to (147, 347). Normalising to the
sheet would leave the building floating off-origin with a phantom margin, and
every "is this inside the envelope" test downstream would be answered against
the wrong box.
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, field, replace
from typing import Dict, FrozenSet, Iterator, List, Optional, Sequence, Set, Tuple

try:        # imported as ``recon`` by the pipeline, ``modules.recon`` elsewhere
    from cad.text import room_type_from_label
except ImportError:
    from modules.cad.text import room_type_from_label

from . import classify as C
from . import units as U
from .ir import ReconstructionError, UnitDecision

XY = Tuple[float, float]
Segment = Tuple[XY, XY]

#: How deep block nesting may go before we assume a cycle. Real drawings rarely
#: exceed three or four; xref-of-xref-of-block reaches six.
MAX_BLOCK_DEPTH = 12

#: Chord tolerance for flattening curves, as a fraction of the curve radius.
#: Applied before the unit scale is known, so an absolute distance would mean
#: different things in a millimetre drawing and a metre one.
CURVE_SAGITTA_RATIO = 0.02
MIN_CURVE_SEGMENTS = 8
MAX_CURVE_SEGMENTS = 64


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------

@dataclass
class Prim:
    """One flattened primitive: a polyline with its provenance and role.

    ``points`` is in the drawing's own units until the unit scale has been
    applied, and in metres in the local frame afterwards. Keeping one type for
    lines, polylines and flattened curves is what lets the wall detector treat
    "two parallel LINEs" and "one closed LWPOLYLINE" as the same problem.
    """

    id: str
    points: List[XY]
    closed: bool
    role: str
    confidence: float
    reason: str
    source: str
    dxftype: str
    layer: str
    block: Optional[str] = None
    depth: int = 0
    #: How wide the line itself is drawn. A wall drawn as one polyline 230 mm
    #: wide is a solid 230 mm thick; see :func:`_fill_out_wide_lines`.
    width: float = 0.0

    @property
    def segments(self) -> List[Segment]:
        pts = self.points + ([self.points[0]] if self.closed and len(self.points) > 2 else [])
        return [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]

    @property
    def length(self) -> float:
        return sum(math.dist(a, b) for a, b in self.segments)

    @property
    def is_wall(self) -> bool:
        return self.role in C.WALL_ROLES


@dataclass
class Arc:
    """A preserved arc. Door swings are arcs and lose their meaning as chords.

    ``radii`` are the distances to its two ends where they differ. A door block
    stretched to the width of its opening turns its quarter circle into a
    quarter ellipse, as wide as the doorway one way and as deep as the
    unstretched leaf the other, and it is a door swing all the same.
    """

    id: str
    centre: XY
    radius: float
    start_deg: float
    end_deg: float
    role: str
    layer: str
    block: Optional[str] = None
    radii: Optional[Tuple[float, float]] = None

    def point_at(self, deg: float) -> XY:
        r = math.radians(deg)
        size = self.radius
        if self.radii:
            # Between the ends, which stand at right angles, an ellipse.
            t = math.radians((deg - self.start_deg) % 360.0)
            a, b = self.radii
            size = a * b / max(math.hypot(b * math.cos(t), a * math.sin(t)), 1e-12)
        return (self.centre[0] + size * math.cos(r),
                self.centre[1] + size * math.sin(r))

    @property
    def end_radii(self) -> Tuple[float, float]:
        """How far the arc's start and its end lie from the centre."""
        return self.radii or (self.radius, self.radius)

    @property
    def start_point(self) -> XY:
        return self.point_at(self.start_deg)

    @property
    def end_point(self) -> XY:
        return self.point_at(self.end_deg)

    @property
    def sweep_deg(self) -> float:
        s = (self.end_deg - self.start_deg) % 360.0
        return s if s > 1e-9 else 360.0


@dataclass
class Label:
    """A TEXT/MTEXT string with the point it is anchored at.

    ``extent`` is the approximate box the string occupies, ``(x0, y0, x1,
    y1)``. It is estimated from the character height, the string length and the
    entity's own alignment, because no font metrics are available here — which
    is accurate enough for its one job: telling whether a plan title sits
    *under* a plan or merely *near* it. The insertion point alone cannot answer
    that for left-aligned titles, whose insertion point is at their far end.
    """

    id: str
    text: str
    point: XY
    height: float
    layer: str
    role: str = C.ROOM_LABEL
    rotation: float = 0.0
    extent: Optional[Tuple[float, float, float, float]] = None
    #: Where a justified string is really placed: its alignment point when it
    #: has one, its insertion point otherwise.
    anchor: Optional[XY] = None


@dataclass
class BlockRef:
    """An INSERT, kept as a record even though its geometry was flattened.

    Door and window symbols are usually blocks, and the insertion point plus
    the block's name and scale is far better opening evidence than the loose
    lines that fell out of it.
    """

    id: str
    name: str
    point: XY
    rotation: float
    xscale: float
    yscale: float
    layer: str
    role: str
    extents: Optional[Tuple[float, float, float, float]] = None
    #: ATTRIB tag -> value. ``ROOM_NAME: MASTER BEDROOM`` is structured
    #: metadata, stronger evidence than loose text inside a polygon.
    attributes: Dict[str, str] = field(default_factory=dict)
    #: The block this insert sits inside, when it is nested.
    parent: Optional[str] = None
    depth: int = 0


@dataclass
class HatchRef:
    """A HATCH's own facts: pattern and boundary. Its boundary is also a prim."""

    id: str
    pattern: str
    solid: bool
    layer: str
    boundary: List[XY] = field(default_factory=list)
    block: Optional[str] = None


@dataclass
class DimRef:
    """A DIMENSION as the drawing states it: measurement, printed text, place."""

    id: str
    measurement: float
    text: str
    position: XY
    layer: str
    kind: str = "linear"
    #: What the dimension reads on the sheet, raw: its drawn text, which has
    #: any override, factor and rounding already in it. Empty when the file
    #: carries neither, and for one inside a block, whose own scale the text
    #: does not follow.
    printed: str = ""


@dataclass
class CadDrawing:
    """Everything read from one DXF, classified, in metres, origin-normalised."""

    source_path: str = ""
    prims: List[Prim] = field(default_factory=list)
    arcs: List[Arc] = field(default_factory=list)
    labels: List[Label] = field(default_factory=list)
    inserts: List[BlockRef] = field(default_factory=list)
    dimensions: List[float] = field(default_factory=list)
    dimension_refs: List[DimRef] = field(default_factory=list)
    #: What :func:`modules.recon.dimensions.check` made of them.
    dimension_check: Dict[str, object] = field(default_factory=dict)
    hatches: List[HatchRef] = field(default_factory=list)
    dxf_version: str = ""
    #: Every layer in the DXF's layer table, ``name -> {"off", "frozen"}``,
    #: including layers that hold only block references and so never appear
    #: in ``layer_counts``.
    layer_table: Dict[str, Dict[str, bool]] = field(default_factory=dict)
    #: INSERTs per layer; kept apart from ``layer_counts``, which counts the
    #: geometry wall detection weighs.
    insert_counts: Dict[str, int] = field(default_factory=dict)
    units: Optional[UnitDecision] = None
    insunits: Optional[int] = None
    origin_offset: XY = (0.0, 0.0)
    bounds_min: XY = (0.0, 0.0)
    bounds_max: XY = (0.0, 0.0)
    north_deg: float = 0.0
    layer_survey: Dict[str, C.Classification] = field(default_factory=dict)
    layer_counts: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    #: The layout tabs the plan was read from, in order, when it was not in
    #: model space.
    sheets: List[str] = field(default_factory=list)
    #: Line work ``robust_bounds`` left outside the plan frame, when there is
    #: enough of it to be worth telling the user about. ``None`` when the
    #: drawing is a single coherent plan, which is the usual case. See
    #: :func:`survey_outlying`.
    outlying: Optional[Dict[str, object]] = None
    timings: Dict[str, float] = field(default_factory=dict)

    # -- selection helpers --------------------------------------------------

    def by_role(self, *roles: str) -> List[Prim]:
        want = set(roles)
        return [p for p in self.prims if p.role in want]

    def wall_prims(self) -> List[Prim]:
        return [p for p in self.prims if p.is_wall]

    def segments_of(self, prims: Sequence[Prim]) -> List[Segment]:
        out: List[Segment] = []
        for p in prims:
            out.extend(p.segments)
        return out

    @property
    def width(self) -> float:
        return self.bounds_max[0] - self.bounds_min[0]

    @property
    def depth(self) -> float:
        return self.bounds_max[1] - self.bounds_min[1]

    def summary(self) -> dict:
        roles: Dict[str, int] = {}
        for p in self.prims:
            roles[p.role] = roles.get(p.role, 0) + 1
        return {
            "source": os.path.basename(self.source_path),
            "primitives": len(self.prims),
            "arcs": len(self.arcs),
            "labels": len(self.labels),
            "inserts": len(self.inserts),
            "dimensions": len(self.dimensions),
            "roles": dict(sorted(roles.items(), key=lambda kv: -kv[1])),
            "size_m": [round(self.width, 3), round(self.depth, 3)],
            "units": self.units.as_dict() if self.units else None,
        }


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def _arc_points(cx: float, cy: float, r: float, a0: float, a1: float) -> List[XY]:
    """Flatten an arc from a0 to a1 (degrees, counter-clockwise)."""
    sweep = (a1 - a0) % 360.0
    if sweep < 1e-9:
        sweep = 360.0
    if r <= 0:
        return [(cx, cy)]
    # sagitta = r(1-cos(theta/2)); solve for the step that keeps it in budget
    budget = max(CURVE_SAGITTA_RATIO, 1e-6)
    step = 2.0 * math.degrees(math.acos(max(-1.0, min(1.0, 1.0 - budget))))
    n = int(math.ceil(sweep / max(step, 1e-6)))
    n = max(MIN_CURVE_SEGMENTS, min(MAX_CURVE_SEGMENTS, n))
    return [
        (cx + r * math.cos(math.radians(a0 + sweep * i / n)),
         cy + r * math.sin(math.radians(a0 + sweep * i / n)))
        for i in range(n + 1)
    ]


def _bulge_points(p1: XY, p2: XY, bulge: float) -> List[XY]:
    """Intermediate points for one bulged LWPOLYLINE span.

    A bulge is the tangent of a quarter of the included angle. Dropping bulges
    turns a rounded bay window into a straight chord, which then reads as a
    wall of the wrong length.
    """
    if abs(bulge) < 1e-9:
        return []
    try:
        from ezdxf.math import bulge_to_arc
        centre, start_a, end_a, radius = bulge_to_arc(p1, p2, bulge)
        pts = _arc_points(centre[0], centre[1], radius,
                          math.degrees(start_a), math.degrees(end_a))
        pts = [(p[0], p[1]) for p in pts[1:-1]]
        return pts if bulge > 0 else pts[::-1]
    except Exception:
        return []


def _ocs(e):
    """The entity's object coordinate system, or ``None`` when it is the WCS.

    ARC, CIRCLE, LWPOLYLINE, 2D POLYLINE, TEXT, INSERT, SOLID and HATCH are
    stored in an OCS defined by their extrusion vector. For a plan drawn the
    normal way that is the world, but a *mirrored* block — the usual way a
    drafter flips a door to swing the other way — writes its contents with
    extrusion ``(0, 0, -1)``, and read raw their x coordinates are negated.
    """
    try:
        ext = e.dxf.extrusion
    except Exception:
        return None
    if ext is None:
        return None
    if abs(ext[0]) < 1e-9 and abs(ext[1]) < 1e-9 and ext[2] > 0:
        return None
    try:
        return e.ocs()
    except Exception:
        return None


def _to_wcs(ocs, pts: Sequence[XY], elevation: float = 0.0) -> List[XY]:
    """OCS points at an elevation, in world plan coordinates."""
    if ocs is None:
        return list(pts)
    out: List[XY] = []
    for x, y in pts:
        v = ocs.to_wcs((x, y, elevation))
        out.append((float(v.x), float(v.y)))
    return out


def _mirrors(ocs) -> bool:
    """Whether the OCS reverses handedness in plan, turning CCW arcs CW."""
    o = ocs.to_wcs((0.0, 0.0, 0.0))
    ux = ocs.to_wcs((1.0, 0.0, 0.0))
    uy = ocs.to_wcs((0.0, 1.0, 0.0))
    return ((ux.x - o.x) * (uy.y - o.y) - (ux.y - o.y) * (uy.x - o.x)) < 0


#: Average advance of one character as a fraction of the text height. Plan
#: lettering is mostly capitals in a simplex or sans face, which runs close to
#: this; the estimate only has to place a title on the right side of a plan.
_CHAR_ADVANCE = 0.8


def _box_about(anchor: XY, dx0: float, dy0: float, dx1: float, dy1: float,
               rotation_deg: float) -> Tuple[float, float, float, float]:
    """Axis-aligned bounds of a box given relative to an anchor, rotated."""
    r = math.radians(rotation_deg or 0.0)
    c, s = math.cos(r), math.sin(r)
    xs, ys = [], []
    for px, py in ((dx0, dy0), (dx1, dy0), (dx1, dy1), (dx0, dy1)):
        xs.append(anchor[0] + px * c - py * s)
        ys.append(anchor[1] + px * s + py * c)
    return (min(xs), min(ys), max(xs), max(ys))


def _text_extent(e) -> Optional[Tuple[float, float, float, float]]:
    """Approximate bounds of a TEXT or ATTRIB, honouring its alignment."""
    try:
        text = str(e.dxf.text or "")
        h = float(e.dxf.height or 0.0)
        if not text.strip() or h <= 0:
            return None
        wf = float(getattr(e.dxf, "width", 1.0) or 1.0)
        halign = int(getattr(e.dxf, "halign", 0) or 0)
        valign = int(getattr(e.dxf, "valign", 0) or 0)
        rot = float(getattr(e.dxf, "rotation", 0.0) or 0.0)
        ins = (e.dxf.insert.x, e.dxf.insert.y)
        width = len(text.strip()) * h * _CHAR_ADVANCE * wf
        anchor = ins
        if halign or valign:
            try:
                ap = e.dxf.align_point
                anchor = (ap.x, ap.y)
            except Exception:
                anchor = ins
        if halign in (3, 5):            # aligned / fit: spans insert -> align
            width = max(math.dist(ins, anchor), 1e-9)
            anchor = ins
            x0 = 0.0
        elif halign in (1, 4):          # centre / middle
            x0 = -width / 2.0
        elif halign == 2:               # right
            x0 = -width
        else:
            x0 = 0.0
        y0 = {0: 0.0, 1: 0.0, 2: -h / 2.0, 3: -h}.get(valign, 0.0)
        if halign == 4:
            y0 = -h / 2.0
        return _box_about(anchor, x0, y0, x0 + width, y0 + h, rot)
    except Exception:
        return None


def _text_anchor(e) -> Optional[XY]:
    """A TEXT's real position: the alignment point when it is justified.

    A justified TEXT carries its placement in ``align_point``; some writers
    leave ``insert`` at the origin for such text, which would detach the
    label from the room it names.
    """
    try:
        halign = int(getattr(e.dxf, "halign", 0) or 0)
        valign = int(getattr(e.dxf, "valign", 0) or 0)
        if halign or valign:
            ap = e.dxf.align_point
            return (float(ap.x), float(ap.y))
        return (float(e.dxf.insert.x), float(e.dxf.insert.y))
    except Exception:
        return None


def _mtext_extent(e, text: str) -> Optional[Tuple[float, float, float, float]]:
    """Approximate bounds of an MTEXT from its attachment point and lines."""
    try:
        h = float(e.dxf.char_height or 0.0)
        lines = [ln for ln in (text or "").splitlines() if ln.strip()] or [text or ""]
        if h <= 0 or not any(ln.strip() for ln in lines):
            return None
        width = max(len(ln.strip()) for ln in lines) * h * _CHAR_ADVANCE
        ref = float(getattr(e.dxf, "width", 0.0) or 0.0)
        if ref > 0:
            width = min(width, ref)
        height = h * (1.0 + 0.66 * (len(lines) - 1))
        ap = int(getattr(e.dxf, "attachment_point", 1) or 1)
        col = (ap - 1) % 3            # 0 left, 1 centre, 2 right
        row = (ap - 1) // 3           # 0 top, 1 middle, 2 bottom
        x0 = (0.0, -width / 2.0, -width)[col]
        y1 = (0.0, height / 2.0, height)[row]
        return _box_about((e.dxf.insert.x, e.dxf.insert.y), x0, y1 - height,
                          x0 + width, y1,
                          float(getattr(e.dxf, "rotation", 0.0) or 0.0))
    except Exception:
        return None


def _room_kind(text: str) -> str:
    """The kind of room a string names, or nothing."""
    try:
        return room_type_from_label(text)[0]
    except Exception:
        return ""


def _circle_of(pts: Sequence[XY]) -> Optional[Tuple[XY, float]]:
    """The circle a run of points lies on, if it does lie on one."""
    (ax, ay), (bx, by), (cx, cy) = pts[0], pts[len(pts) // 2], pts[-1]
    d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    size = max(math.dist(pts[0], pts[-1]), 1e-12)
    if abs(d) < 1e-6 * size * size:
        return None
    # Measured from the first point: far from the origin the squares lose the
    # digits that matter.
    bx, by, cx, cy = bx - ax, by - ay, cx - ax, cy - ay
    d = 2.0 * (bx * cy - by * cx)
    ux = (cy * (bx * bx + by * by) - by * (cx * cx + cy * cy)) / d
    uy = (bx * (cx * cx + cy * cy) - cx * (bx * bx + by * by)) / d
    centre, r = (ax + ux, ay + uy), math.hypot(ux, uy)
    if any(abs(math.dist(p, centre) - r) > 0.01 * r for p in pts):
        return None
    return centre, r


def _turn(centre: XY, p: XY, q: XY) -> float:
    """Degrees turned about ``centre`` from ``p`` to ``q``, counter-clockwise."""
    a = math.atan2(p[1] - centre[1], p[0] - centre[0])
    b = math.atan2(q[1] - centre[1], q[0] - centre[0])
    return (math.degrees(b - a) + 180.0) % 360.0 - 180.0


#: A drawn curve this many degrees round may be a door swing.
_QUARTER = (75.0, 105.0)


def _dedupe_points(pts: Sequence[XY], tol: float) -> List[XY]:
    out: List[XY] = []
    for p in pts:
        q = (float(p[0]), float(p[1]))
        if not out or math.dist(out[-1], q) > tol:
            out.append(q)
    return out


# ---------------------------------------------------------------------------
# Entity expansion
# ---------------------------------------------------------------------------

class _Reader:
    """Walks one DXF document, producing classified primitives.

    Held as a class purely so the id counter, the warning list and the layer
    state table do not have to be threaded through every function.
    """

    def __init__(self, doc, languages: Optional[FrozenSet[str]] = None):
        self.doc = doc
        self.prims: List[Prim] = []
        self.arcs: List[Arc] = []
        self.labels: List[Label] = []
        self.inserts: List[BlockRef] = []
        self.dimensions: List[float] = []
        self.dim_refs: List[DimRef] = []
        self.hatches: List[HatchRef] = []
        self.warnings: List[str] = []
        #: Entity types seen and not read — 3D solids, meshes, images.
        self.unsupported: Dict[str, int] = {}
        self.layer_counts: Dict[str, int] = {}
        #: What could not be read, by kind and by the layers it lies on.
        self.unread: Dict[str, Dict[str, int]] = {}
        #: External drawings referred to but not part of the file.
        self.missing_refs: Dict[str, str] = {}
        #: Entities hidden by a switched-off layer, by layer.
        self.hidden: Dict[str, int] = {}
        #: Role lent by an enclosing symbol to nested parts that say nothing.
        self._symbol: Optional[C.Classification] = None
        self._frozen = False
        self._plans: Dict[str, bool] = {}
        self._n = 0
        #: What the drawing's layers are named in.
        self.languages: FrozenSet[str] = C.languages_of(_layer_names(doc)) \
            if languages is None else languages
        self._layer_state: Dict[str, Tuple[bool, bool]] = {}
        for layer in doc.layers:
            try:
                self._layer_state[layer.dxf.name] = (bool(layer.is_off()),
                                                     bool(layer.is_frozen()))
            except Exception:
                self._layer_state[layer.dxf.name] = (False, False)

    def _next_id(self, prefix: str) -> str:
        self._n += 1
        return "%s%d" % (prefix, self._n)

    def _state(self, layer: str) -> Tuple[bool, bool]:
        return self._layer_state.get(layer, (False, False))

    # -- classification ----------------------------------------------------

    def _classify(self, e, block: Optional[str]) -> C.Classification:
        layer = getattr(e.dxf, "layer", "0")
        off, frozen = self._state(layer)
        if block and self._holds_a_plan(block):
            block = None        # "2 BED FLAT" is not a bed
        cls = C.classify_entity(e.dxftype(), layer, block_name=block,
                                is_off=off, is_frozen=frozen or self._frozen,
                                languages=self.languages)
        # Geometry inside a block whose *own* name is a fixture or furniture
        # symbol is that symbol even when the block sits on a wall layer —
        # drafters routinely leave a toilet block on A-WALL. The block name is
        # the more specific statement, so it overrides a generic layer
        # classification, but it never overrides an explicit annotation type.
        if block and cls.role in (C.WALL, C.UNKNOWN):
            brole, bconf, breason = C.block_role(block)
            if brole not in (C.UNKNOWN, C.WALL) and bconf >= 0.7:
                return C.Classification(role=brole, confidence=bconf,
                                        reason=breason, source="block")
        # A part inside a symbol is part of the symbol, though it be a block
        # of its own whose name says nothing.
        if self._symbol is not None and cls.role == C.UNKNOWN:
            return self._symbol
        return cls

    def _holds_a_plan(self, name: str) -> bool:
        """Whether a block is a piece of building rather than a single thing.

        Apartment blocks are drawn once per flat type and inserted, and the
        block is called after the flat: ``2 BED TYPE A``, ``KITCHEN WING``. Its
        name matches a bed or a kitchen, and taken for one the whole flat is
        furniture. A thing has no walls with doors in them and no rooms.
        """
        if name not in self._plans:
            self._plans[name] = False       # a block inside itself holds nothing
            role = C.block_role(name)[0]
            self._plans[name] = role in (C.FURNITURE, C.FIXTURE, C.CASEWORK) \
                and self._is_a_plan(name)
        return self._plans[name]

    def _is_a_plan(self, name: str) -> bool:
        roles: Set[str] = set()
        rooms: Set[str] = set()
        todo, seen = [name], {name}
        while todo:
            try:
                content = self.doc.blocks.get(todo.pop()) or ()
            except Exception:
                continue
            for e in content:
                t = e.dxftype()
                if t in ("TEXT", "MTEXT"):
                    text = e.dxf.text if t == "TEXT" else e.plain_text()
                    kind = _room_kind(text)
                    if kind:
                        rooms.add(kind)
                    continue
                roles.add(C.layer_role(getattr(e.dxf, "layer", "0"), self.languages)[0])
                if t == "INSERT":
                    child = str(e.dxf.name)
                    roles.add(C.block_role(child)[0])
                    if child not in seen:
                        seen.add(child)
                        todo.append(child)
        return len(rooms) >= 2 or (C.WALL in roles and bool(
            roles & {C.DOOR, C.WINDOW, C.OPENING}))

    def _count(self, e) -> str:
        layer = getattr(e.dxf, "layer", "0")
        self.layer_counts[layer] = self.layer_counts.get(layer, 0) + 1
        return layer

    def _emit(self, e, pts: Sequence[XY], closed: bool, block: Optional[str],
              depth: int, cls: Optional[C.Classification] = None,
              kind: Optional[str] = None, width: float = 0.0) -> None:
        pts = _dedupe_points(pts, 1e-9)
        if len(pts) < 2:
            return
        cls = cls or self._classify(e, block)
        layer = self._count(e)
        self.prims.append(Prim(
            id=self._next_id("p"), points=list(pts), closed=closed,
            role=cls.role, confidence=cls.confidence, reason=cls.reason,
            source=cls.source, dxftype=kind or e.dxftype(), layer=layer,
            block=block, depth=depth, width=width,
        ))
        off, frozen = self._state(layer)
        if off or frozen or self._frozen:
            self.hidden[layer] = self.hidden.get(layer, 0) + 1

    def _keep_arc(self, e, centre: XY, start: XY, end: XY, block: Optional[str],
                  cls: C.Classification) -> None:
        """Record a curve that runs counter-clockwise from ``start`` to ``end``."""
        r0, r1 = math.dist(centre, start), math.dist(centre, end)
        if min(r0, r1) <= 0:
            return
        self.arcs.append(Arc(
            id=self._next_id("a"), centre=centre, radius=(r0 + r1) / 2.0,
            start_deg=math.degrees(math.atan2(start[1] - centre[1], start[0] - centre[0])),
            end_deg=math.degrees(math.atan2(end[1] - centre[1], end[0] - centre[0])),
            role=cls.role, layer=getattr(e.dxf, "layer", "0"), block=block,
            radii=(r0, r1) if abs(r0 - r1) > 0.01 * max(r0, r1) else None,
        ))

    def _curve(self, e, pts: List[XY], closed: bool, block, depth,
               width: float = 0.0) -> None:
        """A freely drawn curve, kept as an arc too when it is a quarter circle.

        Programs that write splines, or polylines of short chords, for every
        curve draw their door swings that way as well.
        """
        cls = self._classify(e, block)
        kind = None
        if not closed and len(pts) >= 5:
            found = _circle_of(pts)
            if found:
                centre, _r = found
                turn = sum(_turn(centre, p, q) for p, q in zip(pts, pts[1:]))
                if _QUARTER[0] <= abs(turn) <= _QUARTER[1]:
                    s, t = (pts[0], pts[-1]) if turn > 0 else (pts[-1], pts[0])
                    self._keep_arc(e, centre, s, t, block, cls)
                    kind = "ARC"
        self._emit(e, pts, closed, block, depth, cls, kind=kind, width=width)

    def _unread(self, kind: str, e) -> None:
        self._count(e)
        layer = getattr(e.dxf, "layer", "0")
        by = self.unread.setdefault(kind, {})
        by[layer] = by.get(layer, 0) + 1

    # -- dispatch -----------------------------------------------------------

    def entity(self, e, block: Optional[str] = None, depth: int = 0) -> None:
        t = e.dxftype()
        try:
            if getattr(e.dxf, "invisible", 0):
                # A dynamic block holds the parts of every state it can be put
                # in, and hides all but the current one: the left-hand and the
                # right-hand leaf, the single and the double door.
                return
            handler = getattr(self, "_do_" + t.lower(), None)
            if handler is not None:
                handler(e, block, depth)
            elif not self._picture(e, block, depth):
                # Unhandled types are still counted, so diagnostics can show
                # that something was seen and ignored rather than silently
                # vanishing.
                self._unread(t, e)
                self.unsupported[t] = self.unsupported.get(t, 0) + 1
        except Exception as exc:  # one bad entity must not lose the drawing
            self.warnings.append("skipped %s on %r: %s" % (
                t, getattr(e.dxf, "layer", "?"), exc))

    def _picture(self, e, block, depth) -> bool:
        """Read the picture a file keeps of an object it cannot describe.

        An object of an add-on program — an AutoCAD Architecture wall, a door
        from a national standard's toolset — is stored with a drawing of
        itself, for programs that do not have the add-on. That drawing is lines
        and arcs like any other.
        """
        if depth >= MAX_BLOCK_DEPTH or not getattr(e, "proxy_graphic", None):
            return False
        from ezdxf.proxygraphic import ProxyGraphic
        parts = list(ProxyGraphic(e.proxy_graphic, doc=self.doc).virtual_entities())
        layer = getattr(e.dxf, "layer", "0")
        for part in parts:
            if getattr(part.dxf, "layer", "0") == "0":
                part.dxf.layer = layer
            self.entity(part, block=block, depth=depth + 1)
        return bool(parts)

    # -- per-type handlers --------------------------------------------------

    def _do_line(self, e, block, depth) -> None:
        s, en = e.dxf.start, e.dxf.end
        self._emit(e, [(s.x, s.y), (en.x, en.y)], False, block, depth)

    def _do_lwpolyline(self, e, block, depth) -> None:
        const = float(getattr(e.dxf, "const_width", 0.0) or 0.0)
        raw = [(x, y, b, (s, t) if s or t else (const, const))
               for x, y, s, t, b in e.get_points("xyseb")]
        self._polyline(e, raw, bool(e.closed),
                       float(getattr(e.dxf, "elevation", 0.0) or 0.0), block, depth)

    def _polyline(self, e, raw: List[tuple], closed: bool, elevation: float,
                  block, depth) -> None:
        """A flat polyline: ``(x, y, bulge, (start width, end width))`` vertices.

        Drawn with its curves, and in pieces where one piece is not the same
        kind of thing as the next: where the width changes, because a wall 230
        wide may run on as a partition 115 wide in the same polyline, and at a
        quarter circle in a short polyline, which is a door swing with its leaf.
        """
        n = len(raw)
        closed = closed and n > 2
        ocs = _ocs(e)
        spans = []              # (points, width, quarter circle or None)
        for i in range(n if closed else n - 1):
            x, y, b, (w0, w1) = raw[i]
            x2, y2 = raw[(i + 1) % n][:2]
            pts = [(x, y), (x2, y2)]
            quarter = None
            if abs(b) > 1e-9:
                pts[1:1] = _bulge_points((x, y), (x2, y2), b)
                if _QUARTER[0] <= abs(math.degrees(4.0 * math.atan(b))) <= _QUARTER[1]:
                    quarter = _circle_of(pts)
            # Vertices and bulges are in the polyline's own OCS; the arcs are
            # interpolated there and the result carried to world coordinates.
            pts = _to_wcs(ocs, pts, elevation)
            if quarter:
                quarter = (_to_wcs(ocs, [quarter[0]], elevation)[0], quarter[1])
            # A span that tapers is an arrowhead.
            spans.append((pts, w0 if abs(w0 - w1) <= 0.01 * max(w0, w1) else 0.0, quarter))
        if not spans:
            return
        quarters = [s for s in spans if s[2]]
        if len(quarters) == 1 and n <= 8:
            cls = self._classify(e, block)
            for pts, _w, quarter in spans:
                if quarter:
                    centre = quarter[0]
                    s, t = pts[0], pts[-1]
                    if _turn(centre, s, pts[len(pts) // 2]) < 0:
                        s, t = t, s
                    self._keep_arc(e, centre, s, t, block, cls)
                self._emit(e, pts, False, block, depth, cls,
                           kind="ARC" if quarter else None)
            return
        if len({round(w, 9) for _p, w, _q in spans}) == 1:
            pts = [p for span, _w, _q in spans for p in span[:-1]]
            if not closed:
                pts.append(spans[-1][0][-1])
                if not any(b for _x, _y, b, _w in raw):
                    self._curve(e, pts, False, block, depth, spans[0][1])
                    return
            self._emit(e, pts, closed, block, depth, width=spans[0][1])
            return
        run: List[XY] = []
        for i, (span, w, _q) in enumerate(spans):
            run.extend(span if not run else span[1:])
            if i + 1 == len(spans) or abs(spans[i + 1][1] - w) > 1e-9:
                self._emit(e, run, False, block, depth, width=w)
                run = []

    def _do_polyline(self, e, block, depth) -> None:
        try:
            mode = e.get_mode()
        except Exception:
            mode = "AcDb2dPolyline"
        # Vertices that only steer a fitted curve are not on it.
        verts = [v for v in e.vertices if not int(getattr(v.dxf, "flags", 0) or 0) & 16]
        if mode == "AcDb2dPolyline" and verts:
            const = (float(getattr(e.dxf, "default_start_width", 0.0) or 0.0),
                     float(getattr(e.dxf, "default_end_width", 0.0) or 0.0))
            raw = []
            for v in verts:
                w = (float(getattr(v.dxf, "start_width", 0.0) or 0.0),
                     float(getattr(v.dxf, "end_width", 0.0) or 0.0))
                raw.append((v.dxf.location.x, v.dxf.location.y,
                            float(getattr(v.dxf, "bulge", 0.0) or 0.0),
                            w if any(w) else const))
            self._polyline(e, raw, bool(e.is_closed),
                           float(verts[0].dxf.location.z), block, depth)
        elif mode == "AcDb3dPolyline":
            self._emit(e, [(v.dxf.location.x, v.dxf.location.y) for v in verts],
                       bool(e.is_closed), block, depth)
        else:
            # Mesh and polyface polylines are 3D shapes, never plan walls.
            self._unread("3D mesh", e)

    def _do_mline(self, e, block, depth) -> None:
        """A multiline: every wall in one stroke, as parallel lines.

        The entity stores the line it was drawn along, a scale and a style that
        spaces the lines; ``virtual_entities`` works out where each line then
        lies, its mitres at corners and the caps at its ends. Hatched or filled
        styles add nothing but colour. Without a readable style the lines are
        laid out from the offsets stored at each vertex.
        """
        layer = getattr(e.dxf, "layer", "0")
        parts = []
        try:
            parts = [p for p in e.virtual_entities() if p.dxftype() in ("LINE", "ARC")]
        except Exception:
            pass
        if not parts:
            rows: List[List[XY]] = []
            for v in e.vertices:
                for i, params in enumerate(v.line_params):
                    if not params:
                        continue
                    while len(rows) <= i:
                        rows.append([])
                    q = v.location + v.miter_direction * float(params[0])
                    rows[i].append((q.x, q.y))
            for row in rows:
                if len(row) >= 2:
                    self._emit(e, row, bool(e.is_closed), block, depth)
            if not rows:
                self._unread("MLINE", e)
            return
        for part in parts:
            part.dxf.layer = layer
            self.entity(part, block=block, depth=depth)

    def _do_arc(self, e, block, depth) -> None:
        c = e.dxf.center
        cls = self._classify(e, block)
        r = float(e.dxf.radius)
        a0, a1 = float(e.dxf.start_angle), float(e.dxf.end_angle)
        pts = _arc_points(c.x, c.y, r, a0, a1)
        ocs = _ocs(e)
        centre = (c.x, c.y)
        if ocs is not None:
            # The arc is defined in its own coordinate system. A mirrored
            # door block gives its swing an extrusion of (0, 0, -1); read
            # raw, the hinge lands on the wrong side of the plan.
            centre = _to_wcs(ocs, [centre], c.z)[0]
            pts = _to_wcs(ocs, pts, c.z)
            sp, ep = pts[0], pts[-1]
            if _mirrors(ocs):
                sp, ep = ep, sp
                pts = list(reversed(pts))
            a0 = math.degrees(math.atan2(sp[1] - centre[1], sp[0] - centre[0]))
            a1 = math.degrees(math.atan2(ep[1] - centre[1], ep[0] - centre[0]))
        self.arcs.append(Arc(
            id=self._next_id("a"), centre=centre, radius=r,
            start_deg=a0, end_deg=a1,
            role=cls.role, layer=getattr(e.dxf, "layer", "0"), block=block,
        ))
        self._emit(e, pts, False, block, depth, cls)

    def _do_circle(self, e, block, depth) -> None:
        c = e.dxf.center
        pts = _arc_points(c.x, c.y, e.dxf.radius, 0.0, 360.0)
        self._emit(e, _to_wcs(_ocs(e), pts, c.z), True, block, depth)

    def _do_ellipse(self, e, block, depth) -> None:
        try:
            tol = float(e.minor_axis.magnitude) * CURVE_SAGITTA_RATIO + 1e-9
            pts = [(p.x, p.y) for p in e.flattening(distance=tol)]
        except Exception:
            self._unread("ELLIPSE", e)
            return
        closed = math.isclose(abs(e.dxf.end_param - e.dxf.start_param), 2.0 * math.pi,
                              rel_tol=1e-6)
        cls = self._classify(e, block)
        kind = None
        if not closed and len(pts) >= 3:
            centre = (e.dxf.center.x, e.dxf.center.y)
            turn = sum(_turn(centre, p, q) for p, q in zip(pts, pts[1:]))
            if _QUARTER[0] <= abs(turn) <= _QUARTER[1] and e.dxf.ratio >= 0.4:
                s, t = (pts[0], pts[-1]) if turn > 0 else (pts[-1], pts[0])
                self._keep_arc(e, centre, s, t, block, cls)
                kind = "ARC"
        self._emit(e, pts, closed, block, depth, cls, kind=kind)

    def _do_spline(self, e, block, depth) -> None:
        try:
            # As fine as the curve is large: half a unit is a hair in a
            # millimetre drawing and a door leaf in a metre one.
            ctrl = list(e.control_points) or list(e.fit_points)
            size = max(max(p[i] for p in ctrl) - min(p[i] for p in ctrl) for i in (0, 1))
            pts = [(p.x, p.y) for p in e.flattening(distance=max(size * 0.002, 1e-9),
                                                    segments=4)]
        except Exception:
            self._unread("SPLINE", e)
            return
        self._curve(e, pts, bool(e.closed), block, depth)

    def _do_3dface(self, e, block, depth) -> None:
        """A face of a 3D model, as it looks from above.

        An upright face — the side of a wall — is a line in plan, and a level
        one its outline.
        """
        pts = [(v.x, v.y) for v in e.wcs_vertices()]
        size = max((math.dist(p, q) for p in pts for q in pts), default=0.0)
        if size <= 0:
            return
        a, b = max(((p, q) for p in pts for q in pts), key=lambda s: math.dist(*s))
        area = abs(sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(pts, pts[1:] + pts[:1]))) / 2.0
        if area < 1e-6 * size * size:
            self._emit(e, [a, b], False, block, depth)
        else:
            self._emit(e, pts, True, block, depth)

    def _do_solid(self, e, block, depth) -> None:
        corners = []
        z = 0.0
        for name in ("vtx0", "vtx1", "vtx3", "vtx2"):   # DXF SOLID winding
            try:
                v = getattr(e.dxf, name)
                corners.append((v.x, v.y))
                z = v.z
            except Exception:
                pass
        self._emit(e, _to_wcs(_ocs(e), corners, z), True, block, depth)

    _do_trace = _do_solid

    def _do_hatch(self, e, block, depth) -> None:
        # Hatch *boundaries* can be the only closed outline of a wall poche on
        # drawings that hatch their walls. The fill itself is never geometry.
        boundary: List[XY] = []
        ocs = _ocs(e)
        try:
            elevation = float(e.dxf.elevation.z)
        except Exception:
            elevation = 0.0
        try:
            for path in e.paths:
                raw = getattr(path, "vertices", None)
                if raw is None:
                    pts = self._edge_boundary(e, path, elevation)
                else:
                    pts = []
                    for i, v in enumerate(raw):
                        pts.append((v[0], v[1]))
                        if len(v) > 2 and abs(v[2]) > 1e-9:
                            pts.extend(_bulge_points((v[0], v[1]),
                                                     tuple(raw[(i + 1) % len(raw)][:2]), v[2]))
                    pts = _to_wcs(ocs, pts, elevation)
                if len(pts) >= 3:
                    self._emit(e, pts, True, block, depth)
                    if not boundary:
                        boundary = pts
        except Exception:
            pass
        # The pattern is evidence of its own — ``AR-BRSTD`` is brick, a solid
        # fill in a wall band is poche — and it is recorded once, here, so no
        # later stage has to open the file to ask.
        self.hatches.append(HatchRef(
            id=self._next_id("h"),
            pattern=str(getattr(e.dxf, "pattern_name", "") or ""),
            solid=bool(getattr(e.dxf, "solid_fill", 0)),
            layer=getattr(e.dxf, "layer", "0"), boundary=boundary, block=block,
        ))

    _do_mpolygon = _do_hatch

    def _edge_boundary(self, e, path, elevation: float) -> List[XY]:
        """A hatch boundary kept as loose edges, when it is the outline of a wall.

        That is how a hatch picked by a point inside an area is stored, and on
        a drawing whose walls are nothing but their hatching it is the walls.
        A floor finish is stored the same way, and its boundary runs along
        every wall face and straight across every doorway. So the boundary has
        to be a wall's: named so by its layer, or a band many times longer than
        it is thick.
        """
        from ezdxf.path import from_hatch_edge_path
        role = self._classify(e, None).role
        if role not in (C.WALL, C.COLUMN, C.UNKNOWN):
            return []
        ring = [(p.x, p.y) for p in from_hatch_edge_path(
            path, ocs=_ocs(e), elevation=elevation).flattening(
                distance=1e9 if all(k.type == 1 for k in path.edges)
                else self._fineness(path))]
        if len(ring) > 3 and math.dist(ring[0], ring[-1]) < 1e-9:
            ring.pop()
        if len(ring) < 3 or role != C.UNKNOWN:
            return ring
        area = abs(sum(p[0] * q[1] - q[0] * p[1]
                       for p, q in zip(ring, ring[1:] + ring[:1]))) / 2.0
        around = sum(math.dist(p, q) for p, q in zip(ring, ring[1:] + ring[:1]))
        size = max(max(p[i] for p in ring) - min(p[i] for p in ring) for i in (0, 1))
        return ring if around > 0 and 2.0 * area / around < 0.1 * size else []

    @staticmethod
    def _fineness(path) -> float:
        """How closely to follow a boundary's curves: a hair of its own size."""
        size = max((float(getattr(k, "radius", 0.0) or 0.0) for k in path.edges), default=0.0)
        return max(size * 0.01, 1e-6)

    def _do_text(self, e, block, depth) -> None:
        ocs = _ocs(e)
        z = float(e.dxf.insert.z)
        extent = _text_extent(e)
        anchor = _text_anchor(e)
        point = (e.dxf.insert.x, e.dxf.insert.y)
        if ocs is not None:
            point = _to_wcs(ocs, [point], z)[0]
            anchor = _to_wcs(ocs, [anchor], z)[0] if anchor else None
            if extent:
                corners = _to_wcs(ocs, [(extent[0], extent[1]), (extent[2], extent[1]),
                                        (extent[2], extent[3]), (extent[0], extent[3])], z)
                extent = (min(c[0] for c in corners), min(c[1] for c in corners),
                          max(c[0] for c in corners), max(c[1] for c in corners))
        self._label(e, point, e.dxf.text, float(e.dxf.height or 0.0),
                    float(getattr(e.dxf, "rotation", 0.0) or 0.0),
                    extent=extent, anchor=anchor)

    def _do_mtext(self, e, block, depth) -> None:
        try:
            txt = e.plain_text()
        except Exception:
            txt = getattr(e, "text", "")
        self._label(e, (e.dxf.insert.x, e.dxf.insert.y), txt,
                    float(e.dxf.char_height or 0.0),
                    float(getattr(e.dxf, "rotation", 0.0) or 0.0),
                    extent=_mtext_extent(e, txt))

    def _do_attrib(self, e, block, depth) -> None:
        try:
            self._label(e, (e.dxf.insert.x, e.dxf.insert.y), e.dxf.text,
                        float(e.dxf.height or 0.0),
                        float(getattr(e.dxf, "rotation", 0.0) or 0.0),
                        extent=_text_extent(e), anchor=_text_anchor(e))
        except Exception:
            pass

    def _do_attdef(self, e, block, depth) -> None:
        pass   # a definition, not a value

    def _label(self, e, point: XY, text: str, height: float, rot: float,
               extent: Optional[Tuple[float, float, float, float]] = None,
               anchor: Optional[XY] = None) -> None:
        text = (text or "").strip()
        if not text:
            return
        layer = self._count(e)
        self.labels.append(Label(
            id=self._next_id("t"), text=text, point=point, height=height,
            layer=layer, rotation=rot, extent=extent, anchor=anchor,
        ))

    def _do_dimension(self, e, block, depth) -> None:
        self._count(e)
        m = 0.0
        try:
            value = e.get_measurement()
            if not isinstance(value, (tuple, list)):
                m = abs(float(value))
                if m > 0:
                    self.dimensions.append(m)
        except Exception:
            pass
        try:
            dp = e.dxf.defpoint
            position = (float(dp.x), float(dp.y))
        except Exception:
            position = (0.0, 0.0)
        try:
            code = int(e.dimtype) & 7
        except Exception:
            code = 0
        printed = str(getattr(e.dxf, "text", "") or "").strip()
        self.dim_refs.append(DimRef(
            id=self._next_id("d"), measurement=m,
            text="" if printed in ("<>", "") else printed,
            position=position, layer=getattr(e.dxf, "layer", "0"),
            kind={0: "linear", 1: "aligned", 2: "angular", 3: "diameter",
                  4: "radial", 5: "angular", 6: "ordinate"}.get(code, "linear"),
            printed=_printed_text(e, printed) if depth == 0 else "",
        ))
        # The dimension's geometry lives in an anonymous block (*D12). It is
        # never expanded: that block is exactly the 58-foot-wall trap.

    def _do_leader(self, e, block, depth) -> None:
        self._count(e)

    _do_mleader = _do_leader
    _do_multileader = _do_leader
    _do_tolerance = _do_leader

    def _do_insert(self, e, block, depth) -> None:
        if getattr(e, "mcount", 1) > 1:
            # A rectangular array placed in one stroke: a row of windows.
            for one in e.multi_insert():
                self._do_insert(one, block, depth)
            return
        name = self._block_name(e)
        cls = self._classify(e, name)
        self._check_present(e)
        ins = e.dxf.insert
        attributes: Dict[str, str] = {}
        try:
            for attrib in e.attribs:
                tag = str(attrib.dxf.tag).strip()
                if tag:
                    attributes[tag] = str(attrib.dxf.text or "").strip()
        except Exception:
            pass
        point = _to_wcs(_ocs(e), [(ins.x, ins.y)], ins.z)[0]
        ref = BlockRef(
            id=self._next_id("i"), name=name, point=point,
            rotation=float(getattr(e.dxf, "rotation", 0.0) or 0.0),
            xscale=float(getattr(e.dxf, "xscale", 1.0) or 1.0),
            yscale=float(getattr(e.dxf, "yscale", 1.0) or 1.0),
            layer=getattr(e.dxf, "layer", "0"), role=cls.role,
            attributes=attributes, parent=block, depth=depth,
        )
        self.inserts.append(ref)
        if depth >= MAX_BLOCK_DEPTH:
            self.warnings.append("block nesting deeper than %d at %r; not expanded"
                                 % (MAX_BLOCK_DEPTH, name))
            return
        before = len(self.prims)
        insert_layer = getattr(e.dxf, "layer", "0")
        # Freezing the layer of an insert hides everything in it, whatever
        # layers its parts are on. Switching it off hides only what is on it.
        frozen, symbol = self._frozen, self._symbol
        self._frozen = frozen or self._state(insert_layer)[1]
        role = C.UNKNOWN if self._holds_a_plan(name) else C.block_role(name)[0]
        if role in _SYMBOL_ROLES:
            self._symbol = C.Classification(
                role=role, confidence=0.7, source="block",
                reason="part of block %r" % name)
        elif role != C.UNKNOWN or self._holds_a_plan(name):
            self._symbol = None
        try:
            # virtual_entities applies the insert's full transform (scale,
            # rotation, OCS) to every nested entity, including nested INSERTs.
            for sub in e.virtual_entities():
                # Block content drawn on layer 0 takes the layer of the INSERT
                # that places it — AutoCAD's own rule, and the reason drafters
                # build symbols on 0. Read as "0", a window block inserted on
                # a window layer is geometry of no role at all.
                if getattr(sub.dxf, "layer", "0") == "0" and insert_layer != "0":
                    try:
                        sub.dxf.layer = insert_layer
                    except Exception:
                        pass
                self.entity(sub, block=name, depth=depth + 1)
        except Exception as exc:
            self.warnings.append("could not expand block %r: %s" % (name, exc))
        finally:
            self._frozen, self._symbol = frozen, symbol
        xs: List[float] = []
        ys: List[float] = []
        for p in self.prims[before:]:
            for x, y in p.points:
                xs.append(x)
                ys.append(y)
        if xs:
            ref.extents = (min(xs), min(ys), max(xs), max(ys))

    def _block_name(self, e) -> str:
        """The name the drafter gave the block, not the one the program did.

        A dynamic block set to anything but its default is inserted as an
        anonymous copy, ``*U37``, which says nothing; the copy points back to
        ``Door - Swing``.
        """
        name = str(e.dxf.name)
        if name.startswith("*"):
            try:
                from ezdxf.dynblkhelper import get_dynamic_block_definition
                original = get_dynamic_block_definition(e, self.doc)
                if original is not None and not original.name.startswith("*"):
                    return str(original.name)
            except Exception:
                pass
        return name

    def _check_present(self, e) -> None:
        """Note an insert whose contents the file does not have."""
        name = str(e.dxf.name)
        if name in self.missing_refs:
            return
        layout = self.doc.blocks.get(name)
        if layout is None:
            self.missing_refs[name] = ""
            return
        try:
            record = layout.block
            if len(layout) == 0 and record is not None and \
                    (record.is_xref or record.is_xref_overlay):
                self.missing_refs[name] = str(record.dxf.get("xref_path", "") or name)
        except Exception:
            pass

    def _do_acad_proxy_entity(self, e, block, depth) -> None:
        # Geometry from an application we do not have. Frequently AEC walls.
        # Unless the file keeps a picture of it, it is unreadable, and is
        # reported rather than guessed at.
        if not self._picture(e, block, depth):
            self._unread("ACAD_PROXY_ENTITY", e)

    def _do_viewport(self, e, block, depth) -> None:
        pass

    # -- assembling several sheets ------------------------------------------

    def take(self, other: "_Reader", dx: float, dy: float) -> None:
        """Add everything another reader read, moved by ``(dx, dy)``."""
        names: Dict[str, str] = {}

        def fresh(old: str) -> str:
            return names.setdefault(old, self._next_id(old.rstrip("0123456789")))

        for p in other.prims:
            p.id, p.points = fresh(p.id), [(x + dx, y + dy) for x, y in p.points]
        for a in other.arcs:
            a.id, a.centre = fresh(a.id), (a.centre[0] + dx, a.centre[1] + dy)
        for t in other.labels:
            t.id, t.point = fresh(t.id), (t.point[0] + dx, t.point[1] + dy)
            if t.extent:
                t.extent = (t.extent[0] + dx, t.extent[1] + dy,
                            t.extent[2] + dx, t.extent[3] + dy)
            if t.anchor:
                t.anchor = (t.anchor[0] + dx, t.anchor[1] + dy)
        for i in other.inserts:
            i.id, i.point = fresh(i.id), (i.point[0] + dx, i.point[1] + dy)
            if i.extents:
                i.extents = (i.extents[0] + dx, i.extents[1] + dy,
                             i.extents[2] + dx, i.extents[3] + dy)
        for h in other.hatches:
            h.id, h.boundary = fresh(h.id), [(x + dx, y + dy) for x, y in h.boundary]
        for d in other.dim_refs:
            d.id, d.position = fresh(d.id), (d.position[0] + dx, d.position[1] + dy)
        for name in ("prims", "arcs", "labels", "inserts", "hatches", "dim_refs",
                     "dimensions", "warnings"):
            getattr(self, name).extend(getattr(other, name))
        for name in ("layer_counts", "unsupported", "hidden"):
            mine = getattr(self, name)
            for k, n in getattr(other, name).items():
                mine[k] = mine.get(k, 0) + n
        for kind, by in other.unread.items():
            for layer, n in by.items():
                mine = self.unread.setdefault(kind, {})
                mine[layer] = mine.get(layer, 0) + n
        self.missing_refs.update(other.missing_refs)

    def title(self, name: str, box: Tuple[float, float, float, float]) -> None:
        """Write a tab's name under its plan, where a drafter writes a title.

        Only a name that says which floor or building it is, and only where the
        sheet does not say so itself: ``Layout1`` and ``A-101`` are not titles.
        """
        from .levels import parse_building, parse_level
        x0, y0, x1, y1 = box
        try:
            tag = parse_level(name)
            if tag is None and not parse_building(name):
                return
            reach = 0.35 * max(x1 - x0, y1 - y0)
            for t in self.labels:
                drawn = parse_level(t.text) if tag is not None else None
                if drawn is not None and drawn.key == tag.key and \
                        x0 - reach <= t.point[0] <= x1 + reach and \
                        y0 - reach <= t.point[1] <= y0:
                    return
        except Exception:
            return
        h = 0.03 * max(x1 - x0, y1 - y0)
        half = len(name) * h * _CHAR_ADVANCE / 2.0
        at = ((x0 + x1) / 2.0, y0 - 3.0 * h)
        self.labels.append(Label(
            id=self._next_id("t"), text=name, point=(at[0] - half, at[1]), height=h,
            layer="0", extent=(at[0] - half, at[1], at[0] + half, at[1] + h), anchor=at))

    # -- what to tell the user ----------------------------------------------

    def explain(self) -> List[str]:
        """What was in the file and could not be used, and what to do about it."""
        out: List[str] = []
        external = {n: p for n, p in self.missing_refs.items() if p}
        if external:
            out.append(
                "the drawing refers to %d other drawing%s that %s not part of this file (%s), "
                "so anything drawn there is missing: bind the external references (XREF, "
                "Bind) or export the drawing with them included"
                % (len(external), "" if len(external) == 1 else "s",
                   "is" if len(external) == 1 else "are", _some(external.values())))
        undefined = [n for n, p in self.missing_refs.items() if not p]
        if undefined:
            out.append("%d block%s used in the drawing %s not defined in the file (%s) and could "
                       "not be drawn" % (len(undefined), "" if len(undefined) == 1 else "s",
                                         "is" if len(undefined) == 1 else "are", _some(undefined)))
        for kind, by in sorted(self.unread.items()):
            # AEC_WALL and its kin are AutoCAD Architecture's own objects.
            advice = _UNREAD_ADVICE.get(
                "ACAD_PROXY_ENTITY" if kind.startswith("AEC") else kind)
            if advice is None:
                continue
            out.append("%d %s on %s could not be read: %s" % (
                sum(by.values()), kind, _some(by, "layer"), advice))
        return out


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

#: A model made of nothing but 3D faces has at least two sides to each of the
#: four walls of a room. Fewer faces are loose surfaces, not a building.
_FEWEST_FACES = 8

#: Blocks that are one thing, whose nested parts are parts of that thing.
_SYMBOL_ROLES = frozenset({C.FURNITURE, C.FIXTURE, C.CASEWORK, C.ELECTRICAL,
                           C.ANNOTATION, C.TITLE_BLOCK, C.STAIR})

_FLATTEN = ("it is a 3D object, not plan line work. Draw the plan as lines, or make a "
            "2D drawing of it (FLATSHOT or SECTIONPLANE) and use that")

#: What to do about line work of a kind no plan can be read from. A kind that is
#: not here is not worth a warning: an image, a wipeout, a table.
_UNREAD_ADVICE = {
    "ACAD_PROXY_ENTITY": "it belongs to an add-on program and the file keeps no picture of it. "
                         "Export the drawing from that program as plain AutoCAD "
                         "(-EXPORTTOAUTOCAD, or AECTOACAD), or explode it",
    "3DSOLID": _FLATTEN, "BODY": _FLATTEN, "SURFACE": _FLATTEN, "MESH": _FLATTEN,
    "EXTRUDEDSURFACE": _FLATTEN, "LOFTEDSURFACE": _FLATTEN, "REVOLVEDSURFACE": _FLATTEN,
    "SWEPTSURFACE": _FLATTEN, "PLANESURFACE": _FLATTEN, "3D mesh": _FLATTEN,
    "REGION": "it is a filled region. Explode it to lines, or draw its outline (BOUNDARY)",
    "MLINE": "its multiline style is missing. Explode it to lines",
    "SPLINE": "its curve is not defined. Convert it to a polyline",
    "ELLIPSE": "its curve is not defined. Convert it to a polyline",
}


def _some(names, what: str = "") -> str:
    """The first few of some names, for a message."""
    names = sorted(names)
    text = ", ".join("%r" % n for n in names[:4])
    if len(names) > 4:
        text += " and %d more" % (len(names) - 4)
    return "%s%s %s" % (what, "" if len(names) == 1 else "s", text) if what else text


def _dwg_version(path: str) -> Optional[str]:
    """The AutoCAD version tag if ``path`` is really a DWG, whatever its name."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(6)
    except OSError:
        return None
    if head.startswith(b"AC10") and head[4:6].isdigit():
        return head.decode("ascii")
    return None


def _open(path: str):
    """The parsed document, and whether it had to be repaired to be read."""
    import ezdxf
    from ezdxf import recover

    size = os.path.getsize(path)
    if size == 0:
        raise ReconstructionError(
            "the file is empty (0 bytes): export or upload the drawing again",
            stage="read", failures=["the file is empty"])
    recovered = False
    try:
        doc = ezdxf.readfile(path)
    except Exception:
        # Real-world DXFs are frequently slightly malformed. recover.readfile
        # repairs what it can; refusing them outright would fail on files every
        # CAD program opens without complaint.
        try:
            doc, _auditor = recover.readfile(path)
        except Exception as exc:
            raise ReconstructionError(
                "the file is not a readable DXF: %s. Open it in the program it came "
                "from, run AUDIT if it has that command, and save it again as DXF "
                "(AutoCAD 2010 or later)" % exc, stage="read",
                failures=["the file is not a readable DXF (%s)" % type(exc).__name__])
        recovered = True
        if len(doc.modelspace()) == 0:
            doc = _cut_short(path) or doc
    code = _wrong_encoding(doc)
    if code and not recovered:
        try:
            doc = ezdxf.readfile(path, encoding=code)
        except Exception:
            pass                # the names stay garbled; the lines are the same
    return doc, recovered


def _cut_short(path: str):
    """A file whose end is missing, read as far as it goes.

    A broken download stops in the middle of an entity. Everything before that
    is sound, but the section it is in has no end and is thrown away whole —
    which is the section with the drawing in it. So it is given its end back,
    after the last entity that is complete. ``None`` when the end is not what
    is wrong.
    """
    import io
    from ezdxf import recover
    with open(path, "rb") as fh:
        data = fh.read()
    if data.startswith(b"AutoCAD Binary DXF") or data.rstrip().endswith(b"EOF"):
        return None
    eol = b"\r\n" if b"\r\n" in data[:4096] else b"\n"
    lines = data.split(eol)
    # Group code 0 starts an entity; codes stand on every other line.
    last = next((i for i in range((len(lines) - 1) // 2 * 2, 0, -2)
                 if lines[i].strip() == b"0"), None)
    if last is None:
        return None
    whole = eol.join(lines[:last] + [b"  0", b"ENDSEC", b"  0", b"EOF", b""])
    try:
        doc, _auditor = recover.read(io.BytesIO(whole))
    except Exception:
        return None
    return doc if len(doc.modelspace()) else None


#: Encodings a drawing may be in without saying so, most telling first.
_ENCODINGS = ("utf-8", "gbk", "big5", "cp932", "cp949", "cp1251", "cp1256",
              "cp1254", "cp1258", "cp1250", "cp1252")


def _wrong_encoding(doc) -> Optional[str]:
    """The encoding the file's text is really in, when it states another.

    Exporters write the code page of the machine they were written on into the
    header and the user's own language into the text. The geometry is unharmed,
    but ``墙`` comes out as ``Ç½`` and no layer is recognised. Bytes that decode
    as UTF-8 are UTF-8, since nothing else does by accident; another encoding
    is believed only when it turns more layer names into building words.
    """
    names = _layer_names(doc)
    try:
        names += [str(e.dxf.text) for e in doc.modelspace().query("TEXT")][:500]
    except Exception:
        pass
    foreign = [n for n in names if any(ord(c) > 127 for c in n)]
    if not foreign:
        return None
    stated = "utf-8" if doc.dxfversion >= "AC1021" else doc.encoding
    raw = []
    for n in foreign:
        try:
            raw.append(n.encode(stated, "surrogateescape"))
        except (UnicodeError, LookupError):
            return None         # characters the stated encoding does not have

    def known(texts) -> int:
        spoken = C.languages_of(texts)
        return sum(1 for t in texts if C.layer_role(t, spoken)[0] != C.UNKNOWN)

    here = 0 if any("\ud800" <= c <= "\udfff" for n in foreign for c in n) else known(foreign)
    best: Optional[Tuple[int, str]] = None
    for code in _ENCODINGS:
        if code == stated.lower().replace("_", "-") or (code == "utf-8" and stated == "utf-8"):
            continue
        try:
            texts = [r.decode(code) for r in raw]
        except UnicodeDecodeError:
            continue
        if code == "utf-8":
            return code
        n = known(texts)
        if n > max(here, best[0] if best else 0):
            best = (n, code)
    return best[1] if best else None


def _layer_names(doc) -> List[str]:
    """Every layer in the drawing: those it lists and those only used."""
    names = {layer.dxf.name for layer in doc.layers}
    for block in doc.blocks:            # model space and the sheets are blocks too
        names.update(getattr(e.dxf, "layer", "0") for e in block)
    return sorted(names)


def _segments(reader: _Reader) -> int:
    return sum(max(len(p.points) - 1, 1) for p in reader.prims)


#: Fewer line segments than this in model space, with a plan's worth on the
#: layout tabs, and model space is empty but for a leftover.
_STRAY_SEGMENTS = 8


def _with_layouts(doc, model: _Reader) -> Tuple[_Reader, List[str]]:
    """Take the plan from the layout tabs when it is not in model space.

    Some drawings — often ones exported from a PDF or a sheet-based program —
    carry the plan in paper space and leave model space empty, and one with
    several floors has a tab for each. Every tab that holds a plan is read, and
    they are set out side by side as they would be on one sheet, each with its
    tab's name for a title: ``Ground Floor`` on a tab says what the same words
    under a plan say.

    A normal drawing is never read from its sheets. Its tabs hold title blocks
    and views onto model space, and the views are not geometry of their own.
    """
    own: List[Tuple[str, _Reader]] = []
    for name in doc.layout_names_in_taborder():
        if name == "Model":
            continue
        r = _Reader(doc, model.languages)
        for e in doc.layouts.get(name):
            if e.dxftype() != "VIEWPORT":
                r.entity(e)
        if r.prims:
            own.append((name, r))
    if not own:
        return model, []
    if _segments(model) >= _STRAY_SEGMENTS:
        # A tab may still hold drawing of its own, of the same building again
        # or of another floor. Which is not known, so it is said, not built.
        extra = [n for n, r in own if sum(p.is_wall for p in r.prims) >= 4]
        if extra:
            model.warnings.append(
                "the plan was read from model space; %s also %s walls of %s own, which were "
                "not read. If a floor is drawn only there, copy it into model space beside "
                "the others" % (_some(extra, "layout"), "has" if len(extra) == 1 else "have",
                                "its" if len(extra) == 1 else "their"))
        return model, []

    named = any(sum(p.is_wall for p in r.prims) >= 4 for _n, r in own)
    if named:
        plans = [(n, r) for n, r in own if any(p.is_wall for p in r.prims)]
    else:
        most = max(_segments(r) for _n, r in own)
        plans = [(n, r) for n, r in own if _segments(r) >= 0.3 * most]
    if _segments(model) >= max(_segments(r) for _n, r in plans):
        return model, []

    kept: List[Tuple[str, _Reader, Tuple[float, float, float, float]]] = []
    copies: List[str] = []
    seen: Dict[tuple, List[str]] = {}
    for name, r in plans:
        box = robust_bounds([p for p in r.prims if p.is_wall] or r.prims)
        shape = _shape_of(r, box)
        # The same drawing on a second tab is a second print of it, unless the
        # tabs say that they are different floors.
        if any(_storey_word(name) == _storey_word(other) for other in seen.get(shape, ())):
            copies.append(name)
            continue
        seen.setdefault(shape, []).append(name)
        kept.append((name, r, box))
    out = _Reader(doc, model.languages)
    out.warnings.append(
        "model space is empty; the plan was read from paper-space %s"
        % _some([n for n, _r, _b in kept], "layout"))
    if copies:
        out.warnings.append("%s repeated the same drawing and %s read once" % (
            _some(copies, "layout"), "was" if len(copies) == 1 else "were"))
    if len(kept) == 1:
        out.take(kept[0][1], 0.0, 0.0)
        out.title(kept[0][0], kept[0][2])
        return out, [kept[0][0]]
    # In rows and columns rather than one long line, so that the sheet as a
    # whole stays about as big as a sheet of plans is.
    wide = max(b[2] - b[0] for _n, _r, b in kept)
    deep = max(b[3] - b[1] for _n, _r, b in kept)
    gap = 0.8 * max(wide, deep)
    across = int(math.ceil(math.sqrt(len(kept))))
    x0, y0 = kept[0][2][0], kept[0][2][1]
    for i, (name, r, box) in enumerate(kept):
        dx = x0 + (i % across) * (wide + gap) - box[0]
        dy = y0 - (i // across) * (deep + gap) - box[1]
        out.take(r, dx, dy)
        out.title(name, (box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy))
    return out, [n for n, _r, _b in kept]


def _storey_word(name: str) -> Optional[object]:
    """What storey a tab's name says it is, if it says."""
    from .levels import parse_level
    try:
        tag = parse_level(name)
    except Exception:
        tag = None
    return tag.key if tag is not None else None


def _shape_of(reader: _Reader, box) -> tuple:
    """What a tab draws, whatever its place on the paper."""
    size = max(box[2] - box[0], box[3] - box[1], 1e-9)
    return tuple(sorted(
        tuple(int(round((v - o) / size * 2000)) for q in p.points[:3] for v, o in
              ((q[0], box[0]), (q[1], box[1])))
        for p in reader.prims))


def _nothing_to_read(reader: _Reader) -> ReconstructionError:
    """A refusal that says what the file holds instead, and what to do."""
    held = "%d text, %d dimension entities" % (len(reader.labels), len(reader.dim_refs))
    failures = ["the drawing contains no line work at all (%s)" % held]
    if reader.unsupported:
        failures.append("it holds only entity types a plan is not read from: %s"
                        % ", ".join("%d %s" % (n, t) for t, n in
                                    sorted(reader.unsupported.items())))
    if {"IMAGE", "PDFUNDERLAY", "PDFREFERENCE", "OLE2FRAME", "DWFUNDERLAY",
            "DGNUNDERLAY"} & set(reader.unsupported):
        failures.append("the plan is a picture or a PDF placed in the drawing: import it as "
                        "lines (PDFIMPORT for a PDF), or trace its walls, and save again")
    failures += reader.explain()
    unexplained = [w for w in reader.warnings if w.startswith("skipped")]
    if unexplained:
        failures.append("%d entities could not be read" % len(unexplained))
    if len(failures) == 1:
        failures.append("check that the plan was selected when the file was exported, and that "
                        "it is drawn in this file rather than in one it refers to")
    return ReconstructionError(
        "the drawing contains no usable geometry", stage="read",
        diagnostics={"warnings": reader.warnings,
                     "labels": len(reader.labels),
                     "dimensions": len(reader.dim_refs),
                     "unsupported": dict(reader.unsupported),
                     "layers": reader.layer_counts},
        failures=failures)


def _printed_text(e, override: str) -> str:
    """A dimension's text as it is drawn on the sheet, formatting included."""
    from .dimensions import parse
    texts: List[str] = []
    try:
        for t in e.get_geometry_block() or ():
            if t.dxftype() == "MTEXT":
                texts.append(str(t.text))
            elif t.dxftype() == "TEXT":
                texts.append(str(t.dxf.text))
    except Exception:
        texts = []
    # Tolerances and alternate units can be separate texts beside the figure.
    return next((t for t in texts if parse(t) is not None),
                "" if "<>" in override else override)


def _check_dimensions(drawing: CadDrawing) -> None:
    """Hold the drawing's written dimensions against its scale and its lines."""
    from . import dimensions as DM
    result = drawing.dimension_check = DM.check(
        drawing.dimension_refs, drawing.units.scale_to_m)
    drawing.warnings.extend(result["warnings"])
    if result["agree"] and not result.get("scale_conflict"):
        drawing.units.reason += "; %d of %d written dimensions match the drawing at " \
            "this scale" % (result["agree"], result["agree"] + len(result["disagree"]))


def read(path: str, *, user_scale: Optional[float] = None) -> CadDrawing:
    """Read a DXF into a classified, metric, origin-normalised :class:`CadDrawing`.

    ``user_scale`` overrides unit resolution entirely — the escape hatch for a
    drawing whose geometry is too unusual for the evidence to settle.
    """
    t0 = time.perf_counter()
    if not os.path.exists(path):
        raise ReconstructionError("DXF not found: %s" % path, stage="read")
    dwg = _dwg_version(path)
    if dwg:
        # ezdxf would report this as "invalid group code", which tells nobody
        # that the actual problem is the format. Callers that accept DWG
        # (main.py, project_api) convert it before reaching here; see
        # modules/cad/dwg.py.
        raise ReconstructionError(
            "the file is a DWG (%s), not a DXF: convert it to DXF first, or "
            "upload it with a .dwg extension so ArchX3D converts it" % dwg,
            stage="read", failures=["the file is a DWG, not a DXF"])
    doc, recovered = _open(path)

    reader = _Reader(doc)
    if recovered:
        reader.warnings.append("file needed structural recovery before reading: it is damaged, "
                               "so compare the result with the drawing")

    for e in doc.modelspace():
        reader.entity(e)
    reader, sheets = _with_layouts(doc, reader)
    t_read = time.perf_counter() - t0
    reader.warnings.extend(reader.explain())
    faces = [p for p in reader.prims if p.dxftype == "3DFACE"]
    if len(faces) == len(reader.prims) < _FEWEST_FACES:
        reader.prims = []
        if faces:
            reader.unsupported["3DFACE"] = len(faces)

    if not reader.prims:
        raise _nothing_to_read(reader)

    drawing = CadDrawing(
        source_path=os.path.abspath(path),
        prims=reader.prims, arcs=reader.arcs, labels=reader.labels,
        inserts=reader.inserts, dimensions=reader.dimensions,
        dimension_refs=reader.dim_refs, hatches=reader.hatches,
        dxf_version=str(getattr(doc, "dxfversion", "") or ""),
        layer_table={name: {"off": off, "frozen": frozen}
                     for name, (off, frozen) in reader._layer_state.items()},
        insert_counts=_histogram_of(i.layer for i in reader.inserts if i.depth == 0),
        insunits=doc.header.get("$INSUNITS"),
        warnings=reader.warnings, layer_counts=reader.layer_counts,
        sheets=sheets,
    )
    drawing.layer_survey = C.survey_layers(list(reader.layer_counts.keys()))
    drawing.north_deg = _north(doc)

    t1 = time.perf_counter()
    _resolve_units(drawing, doc, user_scale)
    _fill_out_wide_lines(drawing)
    _normalise(drawing)
    _name_grid_lines(drawing)
    _check_dimensions(drawing)
    drawing.timings = {
        "read": round(t_read, 4),
        "units": round(time.perf_counter() - t1, 4),
    }
    return drawing


def _histogram_of(values) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return out


def _north(doc) -> float:
    """Plan-north heading in degrees, 0 = up the page.

    ``$NORTHDIRECTION`` is measured counter-clockwise from the x axis, so the
    angle measured from *up* is 90 degrees less.
    """
    try:
        rad = float(doc.header.get("$NORTHDIRECTION", 0.0) or 0.0)
    except Exception:
        return 0.0
    return (math.degrees(rad) - 90.0) % 360.0


#: Roles whose geometry may define the building's frame, in preference order.
_FRAME_ROLES = (C.WALL, C.FOOTPRINT, C.STRUCTURE_BELOW, C.OPENING,
                C.WINDOW, C.DOOR, C.STRUCTURE_ABOVE)

#: A frame is grown from its robust core by at most this fraction of the
#: core's own size. Enough to take in a porch or a projecting bay; not enough
#: to take in a block inserted twenty kilometres away.
_FRAME_GROWTH = 0.35


def frame_prims(drawing: CadDrawing) -> List[Prim]:
    """The geometry that gets to say where the building is.

    Walls when there are enough of them, because walls are the building. A
    drawing with no wall layer falls back to the wider building roles.
    """
    walls = [p for p in drawing.prims if p.role == C.WALL]
    if len(walls) >= 8:
        return walls
    building = [p for p in drawing.prims if p.role in _FRAME_ROLES]
    return building or list(drawing.prims)


def robust_bounds(prims: Sequence[Prim]
                  ) -> Tuple[float, float, float, float]:
    """Bounds of the geometry's dense core, then grown to include its outskirts.

    A plain min/max is at the mercy of one stray entity, and real drawings
    have them: one test plan carries a door block inserted 23 km from the
    building, another a furniture block 2 km out. Either one, taken at face
    value, makes the plan appear 40 km wide — which then makes every candidate
    unit look absurd, so unit resolution collapses and the building is scaled
    by whatever survived. Trimming to a length-weighted percentile core and
    then re-including everything near it keeps genuine projections while
    discarding the strays.
    """
    xs: List[Tuple[float, float]] = []
    ys: List[Tuple[float, float]] = []
    for p in prims:
        for (x0, y0), (x1, y1) in p.segments:
            w = max(math.dist((x0, y0), (x1, y1)), 1e-6)
            xs.append((x0, w))
            xs.append((x1, w))
            ys.append((y0, w))
            ys.append((y1, w))
    if not xs:
        pts = [q for p in prims for q in p.points]
        if not pts:
            return (0.0, 0.0, 1.0, 1.0)
        return (min(q[0] for q in pts), min(q[1] for q in pts),
                max(q[0] for q in pts), max(q[1] for q in pts))

    def quantile(vals: List[Tuple[float, float]], q: float) -> float:
        total = sum(w for _, w in vals)
        target = total * q
        acc = 0.0
        for v, w in vals:
            acc += w
            if acc >= target:
                return v
        return vals[-1][0]

    def core(vals: List[Tuple[float, float]]) -> Tuple[float, float]:
        """Where the drawing's line work actually is, by weighted percentile.

        Two percent at each end, not a fraction of one: a single block
        inserted nine kilometres away is about one percent of the total wall
        length, and a half-percent cut leaves it in — which is the whole
        problem. An interquartile rule fails the other way, because a plan
        whose walls sit on three distinct gridlines has almost no quartile
        spread and gets trimmed to nothing. Two percent plus the growth pass
        below handles both, and a real projection is restored by the growth.
        """
        vals = sorted(vals)
        return quantile(vals, 0.02), quantile(vals, 0.98)

    x0, x1 = core(xs)
    y0, y1 = core(ys)
    gx = max((x1 - x0) * _FRAME_GROWTH, 1e-9)
    gy = max((y1 - y0) * _FRAME_GROWTH, 1e-9)
    keep_x = [v for v, _ in xs if x0 - gx <= v <= x1 + gx]
    keep_y = [v for v, _ in ys if y0 - gy <= v <= y1 + gy]
    if not keep_x or not keep_y:
        return (x0, y0, x1, y1)
    return (min(keep_x), min(keep_y), max(keep_x), max(keep_y))


#: Line work outside the frame is only worth reporting when there is enough of
#: it to be a drawing rather than a stray block. ``robust_bounds`` trims 2% at
#: each end before growing back, so anything that survives that and still lies
#: outside is deliberate geometry, not noise.
_OUTLYING_MIN_FRACTION = 0.02

#: ...and a second trigger by *count*, because length cannot see the case that
#: matters most. A plan copied at 1/1000 carries a thousandth of the drawing's
#: line length however many entities it has, so no length threshold will ever
#: reach it - but it has as many segments as the plan it copies. A genuine
#: stray (one door block inserted 23 km out) is a handful of entities among
#: hundreds and stays well under this.
_OUTLYING_MIN_COUNT_FRACTION = 0.10

#: Below this many outlying segments there is nothing to describe, whatever
#: the fractions say - it guards tiny drawings, where two segments are 10%.
_OUTLYING_MIN_SEGMENTS = 8

#: Below this ratio of diagonals the outlying cluster is not a detail drawn
#: beside the plan, it is the same thing drawn at a different scale.
_OUTLYING_SCALE_RATIO = 0.25


def survey_outlying(prims: Sequence[Prim],
                    frame: Tuple[float, float, float, float]
                    ) -> Optional[Dict[str, object]]:
    """Describe the line work ``robust_bounds`` excluded, if there is much.

    The trimming itself is right - a plan copied at 1/1000 beside the real one
    must not be allowed to decide how big the building is. What was wrong was
    doing it in silence: the user saw a valid single-building reconstruction
    and no hint that half their sheet had been set aside. This reports what was
    left out and how big it was, so the caller can say so.

    Returns ``None`` for the ordinary case of one coherent plan.
    """
    fx0, fy0, fx1, fy1 = frame
    tol_x = max((fx1 - fx0) * 1e-3, 1e-9)
    tol_y = max((fy1 - fy0) * 1e-3, 1e-9)

    def outside(pt) -> bool:
        x, y = pt
        return (x < fx0 - tol_x or x > fx1 + tol_x
                or y < fy0 - tol_y or y > fy1 + tol_y)

    total = 0.0
    out_len = 0.0
    xs: List[float] = []
    ys: List[float] = []
    count = 0
    seen = 0
    for p in prims:
        for a, b in p.segments:
            length = math.dist(a, b)
            total += length
            seen += 1
            # Both ends out, so a wall crossing the frame edge is not counted.
            if outside(a) and outside(b):
                out_len += length
                count += 1
                xs += [a[0], b[0]]
                ys += [a[1], b[1]]

    if total <= 0 or not xs or count < _OUTLYING_MIN_SEGMENTS:
        return None
    by_length = out_len / total >= _OUTLYING_MIN_FRACTION
    by_count = seen > 0 and count / seen >= _OUTLYING_MIN_COUNT_FRACTION
    if not (by_length or by_count):
        return None

    ox0, ox1 = min(xs), max(xs)
    oy0, oy1 = min(ys), max(ys)
    frame_diag = math.hypot(fx1 - fx0, fy1 - fy0)
    out_diag = math.hypot(ox1 - ox0, oy1 - oy0)
    ratio = (out_diag / frame_diag) if frame_diag > 0 else 0.0

    return {
        "segments": count,
        "segment_fraction": round(count / seen, 4) if seen else 0.0,
        "length_fraction": round(out_len / total, 4),
        "bounds": (ox0, oy0, ox1, oy1),
        "size": (ox1 - ox0, oy1 - oy0),
        "frame_size": (fx1 - fx0, fy1 - fy0),
        "diagonal_ratio": round(ratio, 4),
        # A copy of the plan at a fraction of its size is a second scale; a
        # cluster of comparable size beside it is another drawing on the sheet.
        "different_scale": ratio < _OUTLYING_SCALE_RATIO,
    }


#: Radius of the circle a grid line's number is written in, in metres.
GRID_BUBBLE = (0.1, 1.0)


def _name_grid_lines(drawing: CadDrawing) -> None:
    """Know a grid line on a layer of no known name by the circle at its end.

    A column grid runs down the middle of the walls and across every room. On a
    layer that says so it is never looked at; on any other it cut each room up
    and lay along the glass of every window.
    """
    prims = [p for p in drawing.prims if p.role == C.UNKNOWN]
    bubbles = []
    for p in prims:
        if p.dxftype != "CIRCLE" or len(p.points) < 8:
            continue
        xs, ys = [q[0] for q in p.points], [q[1] for q in p.points]
        r = (max(xs) - min(xs)) / 2.0
        if GRID_BUBBLE[0] <= r <= GRID_BUBBLE[1]:
            bubbles.append((((max(xs) + min(xs)) / 2.0, (max(ys) + min(ys)) / 2.0), r))
    for p in prims if len(bubbles) >= 2 else ():
        if len(p.points) != 2 or p.closed:
            continue
        a, b = p.points
        length = math.dist(a, b)
        for end, far in ((a, b), (b, a)):
            for c, r in bubbles:
                off = abs((c[0] - far[0]) * (end[1] - far[1])
                          - (c[1] - far[1]) * (end[0] - far[0])) / max(length, 1e-9)
                if length > 4.0 * r and off < 0.1 * r and \
                        abs(math.dist(end, c) - r) < 0.1 * r and math.dist(far, c) > length:
                    p.role, p.reason = C.GRID, "ends at the circle with its number"


def _written_lengths(drawing: CadDrawing) -> List[tuple]:
    """What each dimension says it measures, and what it measures."""
    from . import dimensions as DM
    out = []
    for ref in drawing.dimension_refs:
        if ref.kind in ("linear", "aligned") and ref.measurement > 0:
            w = DM.parse(ref.printed)
            if w is not None and w.value > 0:
                out.append((w.value, DM.UNITS.get(w.unit), ref.measurement))
    return out


def _resolve_units(drawing: CadDrawing, doc, user_scale: Optional[float]) -> None:
    """Decide metres-per-unit and apply it to every coordinate.

    The evidence handed to the resolver is deliberately *only* geometry that
    could be a wall. Feeding it furniture and hatching floods the parallel-pair
    distribution with 20 mm cabinet lines and the modal thickness stops meaning
    anything.
    """
    candidates = [p for p in drawing.prims
                  if p.role in (C.WALL, C.FOOTPRINT, C.STRUCTURE_BELOW,
                                C.OPENING, C.WINDOW, C.DOOR, C.UNKNOWN)]
    if not candidates:
        candidates = list(drawing.prims)
    # Clip to the frame so a block inserted far outside the building cannot
    # decide how big the plan is; the wall thickness evidence is unaffected
    # either way, but the extent evidence is entirely at its mercy.
    fx0, fy0, fx1, fy1 = robust_bounds(frame_prims(drawing))
    mx, my = (fx1 - fx0) * 0.25, (fy1 - fy0) * 0.25
    segs: List[Segment] = []
    for p in candidates:
        for a, b in p.segments:
            if fx0 - mx <= a[0] <= fx1 + mx and fy0 - my <= a[1] <= fy1 + my:
                segs.extend(_both_sides(a, b, p.width))
    if len(segs) < 4:
        segs = [s for p in candidates for a, b in p.segments
                for s in _both_sides(a, b, p.width)]

    # Door swings and room-name lettering carry scale independently of the
    # walls. Only arcs that could be swings count — a quarter circle on a
    # layer that is not furniture, fixtures, landscape or annotation.
    not_swing = {C.FURNITURE, C.FIXTURE, C.CASEWORK, C.LANDSCAPE, C.ELECTRICAL,
                 C.DIMENSION, C.ANNOTATION, C.STAIR, C.TITLE_BLOCK, C.GRID,
                 C.HATCH, C.CONSTRUCTION}
    swings = [a.radius for a in drawing.arcs
              if a.role not in not_swing and 75.0 <= a.sweep_deg <= 105.0]
    heights = [t.height for t in drawing.labels
               if t.height > 0 and 2 <= len(t.text.strip()) <= 24]

    decision = U.resolve(
        segs,
        insunits=drawing.insunits,
        dimensions=drawing.dimensions,
        user_scale=user_scale,
        measurement=doc.header.get("$MEASUREMENT"),
        swing_radii=swings,
        text_heights=heights,
        linear_format=doc.header.get("$LUNITS"),
        written=_written_lengths(drawing),
    )
    drawing.units = decision
    if decision.conflict:
        drawing.warnings.append(decision.conflict)

    s = decision.scale_to_m
    if s == 1.0:
        return
    for p in drawing.prims:
        p.points = [(x * s, y * s) for x, y in p.points]
        p.width *= s
    for a in drawing.arcs:
        a.centre = (a.centre[0] * s, a.centre[1] * s)
        a.radius *= s
        if a.radii:
            a.radii = (a.radii[0] * s, a.radii[1] * s)
    for t in drawing.labels:
        t.point = (t.point[0] * s, t.point[1] * s)
        t.height *= s
        if t.extent:
            t.extent = tuple(v * s for v in t.extent)
        if t.anchor:
            t.anchor = (t.anchor[0] * s, t.anchor[1] * s)
    for h in drawing.hatches:
        h.boundary = [(x * s, y * s) for x, y in h.boundary]
    for dref in drawing.dimension_refs:
        dref.position = (dref.position[0] * s, dref.position[1] * s)
    for i in drawing.inserts:
        i.point = (i.point[0] * s, i.point[1] * s)
        if i.extents:
            i.extents = tuple(v * s for v in i.extents)
    drawing.dimensions = [d * s for d in drawing.dimensions]


def _both_sides(a: XY, b: XY, width: float) -> List[Segment]:
    """The two edges of a wide line, or the line itself when it has no width."""
    length = math.dist(a, b)
    if width <= 0 or length < 2.0 * width:
        return [(a, b)]
    nx, ny = -(b[1] - a[1]) / length * width / 2.0, (b[0] - a[0]) / length * width / 2.0
    return [((a[0] + nx, a[1] + ny), (b[0] + nx, b[1] + ny)),
            ((a[0] - nx, a[1] - ny), (b[0] - nx, b[1] - ny))]


#: A polyline this wide, in metres, is a solid drawn in one stroke. Narrower,
#: its width is how heavy the line prints.
_SOLID_WIDTH = (0.05, 0.65)


def _fill_out_wide_lines(drawing: CadDrawing) -> None:
    """Replace each wall drawn as one wide polyline by the outline it fills.

    The line runs down the middle of the wall and its width is the thickness,
    so both faces are known exactly. Read as a bare line the wall is there and
    its thickness is a guess, the same for the 230 and the 115 walls of one
    drawing.
    """
    from shapely.geometry import LineString
    lo, hi = _SOLID_WIDTH
    out: List[Prim] = []
    for p in drawing.prims:
        if not (lo <= p.width <= hi) or p.role not in (C.WALL, C.COLUMN, C.UNKNOWN):
            out.append(p)
            continue
        pts = p.points + (p.points[:1] if p.closed and len(p.points) > 2 else [])
        try:
            shape = LineString(pts).buffer(p.width / 2.0, cap_style=2, join_style=2,
                                           mitre_limit=4.0)
            shape = shape if shape.geom_type == "Polygon" else None
        except Exception:
            shape = None
        if shape is None or shape.is_empty:
            out.append(p)
            continue
        if p.closed and len(p.points) > 2:
            # The stroke's own ends meet at the first corner and leave a notch.
            shape = shape.union(LineString([pts[-2], pts[0], pts[1]]).buffer(
                p.width / 2.0, cap_style=2, join_style=2, mitre_limit=4.0))
            if shape.geom_type != "Polygon":
                out.append(p)
                continue
        for i, ring in enumerate([shape.exterior, *shape.interiors]):
            out.append(replace(p, id=p.id if i == 0 else "%s.%d" % (p.id, i), closed=True,
                               points=[(x, y) for x, y in list(ring.coords)[:-1]]))
    drawing.prims = out


def _normalise(drawing: CadDrawing) -> None:
    """Translate so the building's minimum corner is the origin.

    Large CAD world coordinates are a genuine numerical hazard: this plan sits
    near (-725, -522), another test plan near (23000, 2900), and a survey
    drawing can be at (500000, 4000000) where float32 — which is what a GLB
    stores — has spacing of tens of millimetres. Everything downstream works in
    the local frame; ``origin_offset`` converts back.
    """
    frame = robust_bounds(frame_prims(drawing))
    drawing.outlying = survey_outlying(frame_prims(drawing), frame)
    ox, oy, mx, my = frame
    drawing.origin_offset = (ox, oy)

    for p in drawing.prims:
        p.points = [(x - ox, y - oy) for x, y in p.points]
    for a in drawing.arcs:
        a.centre = (a.centre[0] - ox, a.centre[1] - oy)
    for t in drawing.labels:
        t.point = (t.point[0] - ox, t.point[1] - oy)
        if t.extent:
            t.extent = (t.extent[0] - ox, t.extent[1] - oy,
                        t.extent[2] - ox, t.extent[3] - oy)
        if t.anchor:
            t.anchor = (t.anchor[0] - ox, t.anchor[1] - oy)
    for h in drawing.hatches:
        h.boundary = [(x - ox, y - oy) for x, y in h.boundary]
    for dref in drawing.dimension_refs:
        dref.position = (dref.position[0] - ox, dref.position[1] - oy)
    for i in drawing.inserts:
        i.point = (i.point[0] - ox, i.point[1] - oy)
        if i.extents:
            i.extents = (i.extents[0] - ox, i.extents[1] - oy,
                         i.extents[2] - ox, i.extents[3] - oy)

    drawing.bounds_min = (0.0, 0.0)
    drawing.bounds_max = (mx - ox, my - oy)
