"""
ArchX3D — 3D construction from the validated 2D building model
==============================================================
Runs inside Blender. Takes ``building.json`` — the output of
:mod:`modules.recon.pipeline` — and extrudes it. Nothing here decides what a
wall is, where a room is, or how thick anything should be: every one of those
questions was answered and validated before this module was called, and its
only job is to turn the answers into meshes.

Why this replaces the old geometry step
---------------------------------------
The generator this supersedes read a flat list of line segments and:

* extruded **every segment** into its own slab, so a wall drawn as two
  parallel lines became two thin sheets with a gap between them;
* gave every wall the **one thickness** in ``config.json``, so the drawing's
  own 100 mm and 150 mm walls both came out at 150 mm;
* made the floor a **rectangle around the bounding box**, so an L-shaped house
  with a garage and a porch got a floor over the garden as well;
* left walls **solid** and placed door meshes in front of them.

All four are fixed by construction here, not by patching: walls come from wall
records that already have a centreline and a measured thickness, floors come
from room polygons, and openings are holes.

Openings are holes, and no booleans
-----------------------------------
A wall with openings is built as the solid parts that remain: the piers
between openings, the lintel over each one, and the sill block under each
window. That is exact, it is manifold, and it is fast — a boolean modifier per
opening on a hundred-wall building is neither reliable nor quick, and it is
the usual reason a "3D floor plan" ships with doors painted on.

Doors and windows move
----------------------
What stands in a hole is worked out in :mod:`blender.openings`: a frame, fixed
glass, and leaves. Every leaf is an object of its own, shut, with its origin on
its hinge and custom properties saying which way it goes and how far, so the
viewer opens a door by turning one node and the .blend by moving one slider.

Buildings and storeys
---------------------
``building.json`` is a drawing of one or more buildings, each of one or more
storeys. Every storey is built from its own walls, rooms and openings exactly
as for a single plan, and its objects are then moved by the two numbers the
reconstruction recorded for it: its ``placement`` over the storey below and
its ``elevation``. Nothing here decides how storeys stack, which plans are
storeys, or where a building stands — those were settled, with evidence,
before this ran.

Standalone by necessity
-----------------------
Blender's interpreter has bpy but not shapely, ezdxf or numpy-in-our-venv, so
this module imports nothing from :mod:`modules.recon` and reads plain JSON.
The seam is the file.
"""

from __future__ import annotations

import json
import math
import os
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# In Blender this file is imported with modules/ on the path; from the project
# it is modules.blender_build. Both of these are free of bpy.
try:
    from blender import joints, openings as fills
except ImportError:  # pragma: no cover - depends on how this was imported
    from modules.blender import joints, openings as fills

XY = Tuple[float, float]

#: Floors and ceilings are modelled as slabs of this thickness, in metres.
SLAB_THICKNESS = 0.12

#: Slabs sit this far below z=0 so the floor surface is exactly z=0.
FLOOR_TOP_Z = 0.0

#: A pier, lintel or sill narrower than this is dropped, in metres. Below it
#: the piece is a sliver that only adds z-fighting.
MIN_PIECE = 0.004

#: A wall shorter than this is not built, in metres. The reconstruction leaves
#: a few 4 mm stubs at corners it had trouble closing, up to 600 mm thick; built,
#: each is a plate standing out of both faces of the walls it sits between.
MIN_WALL = 0.02


# ---------------------------------------------------------------------------
# Geometry helpers (no bpy)
# ---------------------------------------------------------------------------

def wall_pieces(length: float, height: float,
                openings: Sequence[Tuple[float, float, float, float]],
                lo: float = 0.0, hi: Optional[float] = None,
                ) -> List[Tuple[float, float, float, float]]:
    """Solid parts of one wall elevation, as ``(u0, u1, z0, z1)`` rectangles.

    ``openings`` are ``(u0, u1, sill, head)``. Where two overlap, the hole is
    exactly the two together: a door beside a window keeps the wall under the
    window. A pier between two holes too thin to build is left out, because it
    renders as a crack.

    ``lo`` and ``hi`` are how far the wall runs, when it goes past its own ends
    into the junctions there.
    """
    hi = length if hi is None else hi
    holes: List[Tuple[float, float, float, float]] = []
    for u0, u1, sill, head in openings:
        u0, u1 = max(lo, min(hi, u0)), max(lo, min(hi, u1))
        sill = max(0.0, sill)
        head = min(height, head if head > sill else height)
        if u1 - u0 >= MIN_PIECE and head - sill >= MIN_PIECE:
            holes.append((u0, u1, sill, head))

    cuts = sorted({lo, hi} | {h[0] for h in holes} | {h[1] for h in holes})
    pieces: List[Tuple[float, float, float, float]] = []
    open_runs: List[Tuple[float, float, Tuple[Tuple[float, float], ...]]] = []
    for k, (a, b) in enumerate(zip(cuts, cuts[1:])):
        here = [h for h in holes if h[0] < b and h[1] > a]
        if not here and b - a < MIN_PIECE:
            here = [h for h in holes if h[1] == a or h[0] == b]
        solid, z = [], 0.0
        for _u0, _u1, sill, head in sorted(here, key=lambda h: h[2]):
            if sill - z >= MIN_PIECE:
                solid.append((z, sill))
            z = max(z, head)
        if height - z >= MIN_PIECE:
            solid.append((z, height))
        run = (a, b, tuple(solid))
        if open_runs and open_runs[-1][2] == run[2]:
            open_runs[-1] = (open_runs[-1][0], b, run[2])
        else:
            open_runs.append(run)
    for a, b, solid in open_runs:
        pieces += [(a, b, z0, z1) for z0, z1 in solid]
    return pieces


def _ring_area(pts: Sequence[XY]) -> float:
    a = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        a += x1 * y2 - x2 * y1
    return a / 2.0


def _ensure_ccw(pts: List[XY]) -> List[XY]:
    return pts if _ring_area(pts) >= 0 else list(reversed(pts))


# ---------------------------------------------------------------------------
# Mesh construction (needs bpy)
# ---------------------------------------------------------------------------

def _new_bmesh():
    import bmesh
    return bmesh.new()


def _finish(bm, name: str, material=None, collection=None):
    import bpy
    mesh = bpy.data.meshes.new(name + "Mesh")
    bm.normal_update()
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    (collection or bpy.context.collection).objects.link(obj)
    if material is not None:
        obj.data.materials.append(material)
    return obj


def _object(name: str, mesh: "fills.Mesh", materials: Sequence[object],
            data=None):
    """An object from plain vertices and faces, or from an existing mesh."""
    import bpy
    if data is None:
        data = _mesh_data(name + "Mesh", mesh, materials)
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    return obj


def _mesh_data(name: str, mesh: "fills.Mesh", materials: Sequence[object]):
    import bpy
    data = bpy.data.meshes.new(name)
    data.from_pydata(mesh.verts, [], mesh.faces)
    used = sorted(set(mesh.slots))
    for slot in used:
        if slot < len(materials) and materials[slot] is not None:
            data.materials.append(materials[slot])
    if len(used) > 1 and len(data.materials) == len(used):
        data.polygons.foreach_set("material_index", [used.index(s) for s in mesh.slots])
    data.update()
    return data


class Shell:
    """One storey's walls worked out in plan: what is solid and what is cut.

    The walls and what stands in their openings are both built from this, so a
    frame cannot disagree with the hole it is in.
    """

    def __init__(self, level: dict, height: Optional[float] = None):
        self.default_height = float(height or level.get("height")
                                    or level.get("default_wall_height", 2.7))
        self.walls = [w for w in level.get("walls", []) if _length(w) >= MIN_WALL]
        self.skipped = len(level.get("walls", [])) - len(self.walls)
        self.by_id = {w.get("id"): w for w in self.walls}
        self.openings = [o for o in level.get("openings", [])
                         if o.get("wall_id") in self.by_id]
        #: Holes by wall id, exactly as the model gives them.
        self.holes: Dict[str, List["fills.Hole"]] = {}
        for o in self.openings:
            self.holes.setdefault(o["wall_id"], []).append(self.hole(o))
        self.profiles = joints.end_profiles(
            self.walls, {k: [(h.u0, h.u1) for h in v] for k, v in self.holes.items()})
        self.shared = self._shared_holes()
        self.solids = {w.get("id"): self.place(w, joints.strip(p[0], p[1], -1e9, 1e9))
                       for w, p in zip(self.walls, self.profiles) if p}
        self.rooms = level.get("rooms", [])

    def height_of(self, wall: dict) -> float:
        return float(wall.get("height") or self.default_height)

    def hole(self, opening: dict) -> "fills.Hole":
        return fills.hole_of(opening, self.height_of(self.by_id[opening["wall_id"]]))

    @staticmethod
    def place(wall: dict, ring: Sequence[XY]) -> List[XY]:
        """Points along and across a wall, in plan."""
        sx, sy = float(wall["start"][0]), float(wall["start"][1])
        length = _length(wall)
        dx = (float(wall["end"][0]) - sx) / length
        dy = (float(wall["end"][1]) - sy) / length
        return [(sx + dx * u - dy * v, sy + dy * u + dx * v) for u, v in ring]

    def _shared_holes(self) -> Dict[str, List["fills.Hole"]]:
        """Holes that also have to go through a second wall in the same place.

        A plan with a lining or a cavity can come back as two walls lying over
        each other, with the opening recorded in one of them. An opening is a
        way through, so it goes through both; otherwise the other wall bricks
        up the doorway.
        """
        out: Dict[str, List["fills.Hole"]] = {}
        for wid, holes in self.holes.items():
            host = self.by_id[wid]
            hx, hy, hl = float(host["start"][0]), float(host["start"][1]), _length(host)
            d = ((float(host["end"][0]) - hx) / hl, (float(host["end"][1]) - hy) / hl)
            half = float(host.get("thickness", 0.15)) / 2.0
            for w in self.walls:
                if w is host:
                    continue
                sx, sy, length = float(w["start"][0]), float(w["start"][1]), _length(w)
                e = ((float(w["end"][0]) - sx) / length, (float(w["end"][1]) - sy) / length)
                if abs(d[0] * e[1] - d[1] * e[0]) > joints.PARALLEL_SIN:
                    continue
                reach = half + float(w.get("thickness", 0.15)) / 2.0
                for h in holes:
                    ends = []
                    for u in (h.u0, h.u1):
                        px, py = hx + d[0] * u - sx, hy + d[1] * u - sy
                        ends.append((px * e[0] + py * e[1], -px * e[1] + py * e[0]))
                    if max(abs(v) for _u, v in ends) >= reach - 0.005:
                        continue
                    u0, u1 = sorted(u for u, _v in ends)
                    if min(u1, length) - max(u0, 0.0) > MIN_PIECE:
                        out.setdefault(w.get("id"), []).append(
                            fills.Hole(u0, u1, h.z0, h.z1))
        return out

    def mesh(self) -> "fills.Mesh":
        """Every wall as solid pieces with its holes left out."""
        mesh = fills.Mesh()
        for w, profile in zip(self.walls, self.profiles):
            if profile is None:
                continue
            start, end = profile
            cut = self.holes.get(w.get("id"), []) + self.shared.get(w.get("id"), [])
            for u0, u1, z0, z1 in wall_pieces(
                    _length(w), self.height_of(w), cut,
                    min(0.0, min(u for _v, u in start)),
                    max(_length(w), max(u for _v, u in end))):
                ring = joints.strip(start, end, u0, u1)
                if ring:
                    mesh.prism(self.place(w, ring), z0, z1)
        return mesh


def _length(wall: dict) -> float:
    return math.hypot(float(wall["end"][0]) - float(wall["start"][0]),
                      float(wall["end"][1]) - float(wall["start"][1]))


def build_walls(building: dict, material=None, *,
                height: Optional[float] = None, name: str = "Walls",
                shell: Optional[Shell] = None):
    """Build every wall as a solid with its openings cut out.

    Walls are welded into one mesh rather than one object each: a residential
    plan has thirty to sixty of them, and thirty objects with thirty material
    slots is a heavier glTF and a slower viewer for no benefit. Provenance is
    kept in the IR, which is where a tool should look for it.
    """
    if not building.get("walls"):
        return None
    shell = shell or Shell(building, height)
    obj = _object(name, shell.mesh(), [material])
    print("[OK] Walls: %d built, %d openings cut, %d faces"
          % (len(shell.walls), len(shell.openings), len(obj.data.polygons)))
    if shell.skipped:
        print("[OK] Walls: %d stub(s) under %d mm long left out"
              % (shell.skipped, MIN_WALL * 1000))
    return obj


def _slab(bm, outer: Sequence[XY], holes: Sequence[Sequence[XY]],
          z_bottom: float, z_top: float) -> bool:
    """Add a prism between two z planes over a polygon with holes."""
    from mathutils import Vector
    from mathutils.geometry import tessellate_polygon

    outer = _ensure_ccw([(float(x), float(y)) for x, y in outer])
    if len(outer) < 3:
        return False
    contours = [[Vector((x, y, 0.0)) for x, y in outer]]
    for hole in holes or ():
        ring = [(float(x), float(y)) for x, y in hole]
        if len(ring) >= 3:
            contours.append([Vector((x, y, 0.0)) for x, y in ring])
    try:
        tris = tessellate_polygon(contours)
    except Exception:
        return False
    if not tris:
        return False

    flat: List[XY] = []
    for ring in contours:
        flat.extend((v.x, v.y) for v in ring)

    bottom = [bm.verts.new((x, y, z_bottom)) for x, y in flat]
    top = [bm.verts.new((x, y, z_top)) for x, y in flat]
    for a, b, c in tris:
        try:
            bm.faces.new((bottom[a], bottom[c], bottom[b]))
        except (ValueError, IndexError):
            pass
        try:
            bm.faces.new((top[a], top[b], top[c]))
        except (ValueError, IndexError):
            pass
    # Sides, ring by ring, so the slab is closed rather than two loose sheets.
    base = 0
    for ring in contours:
        n = len(ring)
        for i in range(n):
            j = (i + 1) % n
            try:
                bm.faces.new((bottom[base + i], bottom[base + j],
                              top[base + j], top[base + i]))
            except (ValueError, IndexError):
                pass
        base += n
    return True


def _pieces(level: dict, cuts: str, room: dict) -> List[tuple]:
    """A room's slab as (outline, holes) pieces, less any stairwell through it."""
    left = (level.get(cuts) or {}).get(room.get("id"))
    if left is None:
        return [(room.get("polygon") or [], room.get("holes", []))]
    return [(p["outer"], p["holes"]) for p in left]


#: How far a tread is carried down behind the riser below it.
WAIST = 0.15


def build_stairs(level: dict, material=None) -> list:
    """Every stair climbing from a storey: each tread and landing as a solid."""
    made = []
    for stair in level.get("stairs") or []:
        bm = _new_bmesh()
        for step in stair["steps"]:
            top = float(step["top"])
            bottom = max(FLOOR_TOP_Z, top - float(stair["riser"]) - (
                0.0 if step.get("landing") else WAIST))
            _slab(bm, step["polygon"], [], bottom, top)
        obj = _finish(bm, "Stair.%s" % stair["id"], material)
        obj["archx3d_part"] = "stair"
        obj["archx3d_stair_direction"] = stair.get("direction_source", "assumed")
        made.append(obj)
    if made:
        print("[OK] Stairs: %d" % len(made))
    return made


def build_floors(building: dict, material=None, *, name: str = "Floor"):
    """One slab per room, plus the envelope, following the actual outlines.

    The footprint is used for the slab rather than a bounding box, so an
    L-shaped plan gets an L-shaped floor and the garden does not get paved.
    ``footprint_parts`` is honoured, so a detached garage on the same sheet
    gets its own slab instead of one rectangle swallowing the space between.
    """
    parts = building.get("footprint_parts") or (
        [building.get("footprint")] if building.get("footprint") else [])
    if not parts:
        parts = [[(r["polygon"]) for r in building.get("rooms", [])]]
    bm = _new_bmesh()
    made = 0
    cuts = building.get("floor_cuts") or {}
    for i, ring in enumerate(parts):
        if not ring or len(ring) < 3:
            continue
        if "part:%d" % i in cuts:
            for left in cuts["part:%d" % i]:
                made += bool(_slab(bm, left["outer"], left["holes"],
                                   FLOOR_TOP_Z - SLAB_THICKNESS, FLOOR_TOP_Z))
            continue
        holes = building.get("footprint_holes", []) if i == 0 else []
        if _slab(bm, ring, holes, FLOOR_TOP_Z - SLAB_THICKNESS, FLOOR_TOP_Z):
            made += 1
    if not made:
        bm.free()
        return None
    obj = _finish(bm, name, material)
    print("[OK] Floor: %d slab(s) from the building envelope" % made)
    return obj


def room_floor_material(room: dict, by_type: Optional[Dict[str, object]] = None,
                        fallback=None):
    """The material a room's floor surface is built with.

    A material for the room's type when the caller has one, else the storey's
    own floor. Never nothing: a room floor with no material exports as glTF's
    default — white, fully metallic, fully rough — and the viewer drew every
    room as grey metal laid a millimetre over the finished slab.
    """
    if by_type:
        chosen = by_type.get(room.get("room_type")) or by_type.get("default")
        if chosen is not None:
            return chosen
    return fallback


def build_room_floors(building: dict, materials: Optional[Dict[str, object]] = None,
                      *, prefix: str = "RoomFloor", fallback=None):
    """A thin per-room surface, so rooms can be coloured and picked separately.

    Sits a millimetre above the envelope slab. Kept separate from it because a
    viewer wants to highlight "the kitchen", and a single welded floor cannot
    answer which part that is. ``fallback`` is the storey's floor material; see
    :func:`room_floor_material`.
    """
    made = []
    for room in building.get("rooms", []):
        poly = room.get("polygon") or []
        if len(poly) < 3:
            continue
        bm = _new_bmesh()
        if not [1 for outer, holes in _pieces(building, "floor_cuts", room)
                if _slab(bm, outer, holes, FLOOR_TOP_Z + 0.001, FLOOR_TOP_Z + 0.004)]:
            bm.free()
            continue
        mat = room_floor_material(room, materials, fallback)
        obj = _finish(bm, "%s_%s" % (prefix, room.get("id", "r")), mat)
        obj["archx3d_room_id"] = room.get("id", "")
        obj["archx3d_room_label"] = room.get("label") or ""
        obj["archx3d_room_type"] = room.get("room_type", "unknown")
        obj["archx3d_room_area"] = float(room.get("area", 0.0))
        made.append(obj)
    print("[OK] Room floors: %d" % len(made))
    return made


def storey_height(level: dict, configured: Optional[float]) -> Optional[float]:
    """The height to build a storey at, ceiling and lamps included.

    A storey whose floor levels are written on the drawing keeps the height
    they give, which its walls then carry. ``configured`` is for the others.
    """
    if level.get("height") and any(w.get("height") for w in level.get("walls", [])):
        return float(level["height"])
    return configured


#: How far below the floor above a ceiling's underside is: that floor's slab and
#: a finish. ``recon.compat`` gives rooms their clear height with the same figure.
CEILING_DROP = SLAB_THICKNESS + 0.01


def build_ceilings(building: dict, material=None, *,
                   height: Optional[float] = None, name: str = "Ceiling",
                   under_floor: bool = False):
    """A ceiling over every interior room. Porches and decks get none.

    Roofing a covered deck at storey height would seal the model's daylight
    out and misrepresent the building; an exterior room is exterior.

    ``under_floor`` is for a storey with another on top. ``height`` is then the
    surface people upstairs walk on, so the ceiling closes the underside of that
    floor's slab. Laid on top of it, as it once was, it raised every upper floor
    by its own thickness and buried the foot of every door there.
    """
    z = float(height or building.get("height")
              or building.get("default_wall_height", 2.7))
    bm = _new_bmesh()
    made = 0
    for room in building.get("rooms", []):
        if room.get("is_exterior"):
            continue
        poly = room.get("polygon") or []
        if len(poly) < 3:
            continue
        for outer, holes in _pieces(building, "ceiling_cuts", room):
            made += bool(_slab(bm, outer, holes, z - CEILING_DROP, z - 0.002)
                         if under_floor else
                         _slab(bm, outer, holes, z, z + SLAB_THICKNESS / 2.0))
    if not made:
        bm.free()
        return None
    obj = _finish(bm, name, material)
    print("[OK] Ceilings: %d room(s)" % made)
    return obj


def opening_fill(opening: dict) -> Optional[str]:
    """What goes in a hole: ``"glass"``, ``"leaf"`` or ``None`` (nothing).

    The certainty tier decides, when the model carries one: a leaf only in a
    door the drawing confirms. A probable door or an unknown opening stays an
    open hole — a false leaf would wall off a passage the drawing may never
    have closed. A model written before tiers existed falls back on the kind.
    """
    kind = opening.get("kind")
    tier = opening.get("classification")
    if kind == "window" and tier in (None, "window"):
        return "glass"
    if kind in ("door", "garage") and tier in (None, "door", "garage_door"):
        return "leaf"
    return None


def plan_openings(shell: Shell) -> List[Tuple[dict, "fills.Fill"]]:
    """What stands in each confirmed opening of a storey, and how it moves."""
    around = fills.Surroundings(shell.rooms, shell.solids, {
        wid: [shell.place(shell.by_id[wid], ((h.u0, -9.0), (h.u1, -9.0),
                                             (h.u1, 9.0), (h.u0, 9.0))) for h in holes]
        for wid, holes in shell.shared.items()})
    around.count_doors((shell.by_id[o["wall_id"]], shell.hole(o)) for o in shell.openings
                       if opening_fill(o) == "leaf")
    out = []
    for o in shell.openings:
        if opening_fill(o) is None:
            continue        # a hole and nothing else
        wall = shell.by_id[o["wall_id"]]
        out.append((o, fills.plan(o, wall, shell.hole(o), around)))
    return out


def leaf_pose(wall: dict, leaf: "fills.Leaf") -> Tuple[Tuple[float, float, float], float]:
    """Where a shut leaf's hinge is on the plan, and which way it lies (radians)."""
    (x, y), = Shell.place(wall, [(leaf.u, leaf.v)])
    dx = (float(wall["end"][0]) - float(wall["start"][0])) * leaf.toward
    dy = (float(wall["end"][1]) - float(wall["start"][1])) * leaf.toward
    return (x, y, leaf.z), math.atan2(dy, dx)


#: The property that says how far each kind of leaf goes, in degrees or metres.
AMOUNT = {fills.SWING: "archx3d_open_angle", fills.SLIDE: "archx3d_slide_m",
          fills.OVERHEAD: "archx3d_lift_m"}

#: An overhead leaf also turns, in signed degrees about its local +X.
TILT = "archx3d_tilt_deg"


def build_opening_frames(building: dict, materials: Optional[Dict[str, object]] = None,
                         suffix: str = "", *, height: Optional[float] = None,
                         shell: Optional[Shell] = None,
                         names: Optional[Dict[int, str]] = None,
                         shared: Optional[dict] = None):
    """Frames, glass, and a separate object for every leaf that moves.

    All of it sits *inside* the holes the walls already have. Frames and fixed
    glass are one mesh each for the storey, since nothing about them is ever
    addressed singly. A leaf is an object of its own with its origin on its
    hinge, shut, so that turning it about its own axis opens it; leaves of the
    same size are the same mesh.

    ``names`` gives the label an opening's leaves are named by, when its id is
    not enough; ``shared`` carries meshes from storey to storey.
    """
    materials = materials or {}
    frame_mat = materials.get("frame") or materials.get("door")
    slots = {"door": [materials.get("door"), materials.get("glass")],
             "panel": [materials.get("door"), materials.get("glass")],
             "sash": [frame_mat, materials.get("glass")]}
    shell = shell or Shell(building, height)
    shared = {} if shared is None else shared
    frames, glazing = fills.Mesh(), fills.Mesh()
    made = []
    drawn = 0
    for o, fill in plan_openings(shell):
        wall = shell.by_id[o["wall_id"]]
        for mesh, boxes in ((frames, fill.frame), (glazing, fill.glass)):
            for u0, u1, v0, v1, z0, z1, hidden in boxes:
                if min(u1 - u0, v1 - v0, z1 - z0) > 1e-5:
                    mesh.prism(shell.place(wall, ((u0, v0), (u1, v0), (u1, v1), (u0, v1))),
                               z0, z1, hidden=hidden)
        label = (names or {}).get(id(o), str(o.get("id", "")))
        for n, leaf in enumerate(fill.leaves):
            key = fills.mesh_key(leaf) + (leaf.motion == fills.SLIDE,)
            if key not in shared:
                shared[key] = _mesh_data("%sMesh" % leaf.style.title(),
                                         fills.leaf_mesh(leaf), slots[leaf.style])
            obj = _object("%s.%s.%d" % ("Window" if leaf.part == "window_sash" else "Door",
                                        label, n), None, (), shared[key])
            obj.location, turn = leaf_pose(wall, leaf)
            obj.rotation_euler = (0.0, 0.0, turn)
            obj["archx3d_part"] = leaf.part
            obj["archx3d_opening"] = str(o.get("id", ""))
            obj["archx3d_motion"] = leaf.motion
            obj["archx3d_motion_source"] = leaf.source
            obj[AMOUNT[leaf.motion]] = (float(leaf.side) * leaf.amount
                                        if leaf.motion == fills.SWING else float(leaf.amount))
            if leaf.motion == fills.OVERHEAD:
                obj[TILT] = fills.tilt_of(leaf)
            drawn += leaf.source == fills.DRAWN
            made.append(obj)
    leaves = len(made)
    if glazing.faces:
        made.append(_object("Glazing" + suffix, glazing, [materials.get("glass")]))
    if frames.faces:
        made.append(_object("OpeningFrames" + suffix, frames, [frame_mat]))
    print("[OK] Openings: %d moving leaves (%d as drawn, %d assumed)"
          % (leaves, drawn, leaves - drawn))
    return made


def leaf_names(model: dict) -> Dict[int, str]:
    """What to call each opening's leaves, by the identity of its record.

    Its own id, unless another storey or building uses the same one.
    """
    seen: Dict[str, int] = {}
    for _b, level in iter_levels(model):
        for o in level.get("openings", []):
            seen[str(o.get("id", ""))] = seen.get(str(o.get("id", "")), 0) + 1
    out: Dict[int, str] = {}
    used: Dict[str, int] = {}
    for b, level in iter_levels(model):
        for o in level.get("openings", []):
            label = str(o.get("id", ""))
            if seen[label] > 1:
                where = str(level.get("id") or "")
                if not where.startswith(str(b.get("id", ""))):
                    where = "%s.%s" % (b.get("id", ""), where)
                label = "%s.%s" % (where, label)
                used[label] = used.get(label, 0) + 1
                if used[label] > 1:
                    label = "%s~%d" % (label, used[label])
            out[id(o)] = label
    return out


#: The property on a leaf that opens it, in the saved .blend.
OPEN = "open"


def add_open_controls(objects: Optional[Iterable[object]] = None) -> int:
    """Give every leaf an ``open`` slider, 0 shut to 1 open, in the .blend.

    A driver turns the slider into movement. Blender runs no scripts from a file
    it has not been told to trust, drivers included, unless the expression is
    arithmetic simple enough for it to work out without Python. These are.

    The movement goes on the *delta* transform, so the leaf's own location and
    rotation stay what the model says and the door can still be moved by hand.
    The tilt of an overhead door is the exception: it has to come before the
    leaf's rotation in plan, and a delta comes after, so it drives the leaf's own
    X rotation, which nothing else uses.

    Called after the GLB is written: the file for the viewer carries no trace of
    these, and there is nothing for the exporter to bake.
    """
    import bpy
    count = 0
    for obj in list(objects if objects is not None else bpy.data.objects):
        motion = obj.get("archx3d_motion")
        if motion not in AMOUNT or AMOUNT[motion] not in obj:
            continue
        obj[OPEN] = 0.0
        obj.id_properties_ui(OPEN).update(
            min=0.0, max=1.0, soft_min=0.0, soft_max=1.0, step=0.05, precision=2,
            description="0 is shut, 1 is open")
        amount = float(obj[AMOUNT[motion]])
        turn = obj.rotation_euler[2]
        if motion == fills.SWING:
            channels = [("delta_rotation_euler", 2, "open * %.9f" % math.radians(amount))]
        elif motion == fills.SLIDE:
            channels = [("delta_location", 0, "open * %.9f" % (amount * math.cos(turn))),
                        ("delta_location", 1, "open * %.9f" % (amount * math.sin(turn)))]
        else:
            tilt = math.radians(float(obj.get(TILT, 0.0)))
            channels = [("rotation_euler", 0, "open * %.9f" % tilt),
                        ("delta_location", 2,
                         "%.9f * (1 - cos(open * %.9f))" % (amount, abs(tilt)))]
        for path, index, expression in channels:
            driver = obj.driver_add(path, index).driver
            driver.type = "SCRIPTED"
            var = driver.variables.new()
            var.name = "open"
            var.targets[0].id = obj
            var.targets[0].data_path = '["%s"]' % OPEN
            driver.expression = expression
        count += 1
    return count


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def load_building(path: str) -> Optional[dict]:
    """The architectural model from ``building.json``, or ``None``.

    Accepts the current drawing document (``buildings`` → ``levels``) and
    the older single-plan document (``walls`` at the top level), which is one
    building of one storey.
    """
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:
        print("[WARN] could not read %s: %s" % (path, exc))
        return None
    if not isinstance(data, dict):
        return None
    if "buildings" in data and isinstance(data["buildings"], list):
        return data
    if "walls" in data:
        return data
    return None


#: Validation outcomes a model may be built from. ``AMBIGUOUS`` is buildable:
#: the geometry is sound and the model is built exactly as drawn, with the
#: open question carried in its review list. ``INVALID`` never is.
BUILDABLE = ("VALID", "VALID_WITH_WARNINGS", "AMBIGUOUS")


def check_buildable(model: Optional[dict]) -> Tuple[bool, str]:
    """Whether Blender may build this model, and if not, why.

    The last gate before geometry is made. The pipeline refuses to write an
    invalid model at all; this refuses again, from the file, so a model that
    reached ``building.json`` by any other route still cannot become a
    beautiful GLB of broken geometry.
    """
    if not model:
        return False, "no architectural model"
    validation = model.get("validation") or {}
    if not validation:
        return False, "the model carries no validation result"
    if not validation.get("ok", False):
        errors = validation.get("errors") or ["validation failed"]
        return False, "validation failed: %s" % errors[0]
    status = validation.get("status")
    if status is not None and status not in BUILDABLE:
        return False, "validation status %s is not buildable" % status
    if not any(l.get("walls") for _b, l in iter_levels(model)):
        return False, "the model has no walls"
    return True, str(status or "VALID")


def iter_levels(model: dict) -> Iterable[Tuple[dict, dict]]:
    """``(building, level)`` for every storey in the model, in build order."""
    if "buildings" in model:
        for b in model.get("buildings") or []:
            for l in sorted(b.get("levels") or [], key=lambda l: l.get("index", 0)):
                yield b, l
    elif "walls" in model:
        yield {"id": "b1", "name": "Building 1"}, model


def level_transform(level: dict) -> Tuple[float, float, float]:
    """Where a storey's drawn geometry goes in the model: ``(dx, dy, z)``."""
    px, py = (level.get("placement") or (0.0, 0.0))[:2]
    return float(px), float(py), float(level.get("elevation", 0.0) or 0.0)


def room_transforms(model: dict) -> Dict[str, Tuple[float, float, float]]:
    """Room id → its storey's transform, for anything placed in a room in 2D."""
    out: Dict[str, Tuple[float, float, float]] = {}
    for _b, l in iter_levels(model):
        t = level_transform(l)
        for r in l.get("rooms", []):
            out[r.get("id")] = t
    return out


def build(model: dict, materials: Optional[Dict[str, object]] = None, *,
          wall_height: Optional[float] = None,
          generate_floor: bool = True,
          generate_ceiling: bool = True) -> dict:
    """Build every storey of every building and report what was made."""
    materials = materials or {}
    storeys = list(iter_levels(model))
    single = len(storeys) == 1
    configured = wall_height
    # Storeys with another of the same building standing on them.
    below = {l.get("id") for b in {id(b): b for b, _l in storeys}.values()
             for l in sorted(b.get("levels", []), key=lambda l: l.get("index", 0))[:-1]}
    objects: Dict[str, object] = {}
    counts = {"walls": 0, "rooms": 0, "openings": 0}
    names = leaf_names(model)
    meshes: dict = {}
    for b, level in storeys:
        # One storey keeps the historical object names, so a single-plan model
        # exports exactly as it always did.
        tag = "" if single else ".%s" % level.get("id", "l")
        made: Dict[str, object] = {}
        wall_height = storey_height(level, configured)
        shell = Shell(level, wall_height)
        made["walls"] = build_walls(level, materials.get("wall"),
                                    name="Walls" + tag, shell=shell)
        if generate_floor:
            made["floor"] = build_floors(level, materials.get("floor"),
                                         name="Floor" + tag)
            made["room_floors"] = build_room_floors(
                level, materials.get("rooms") if isinstance(
                    materials.get("rooms"), dict) else None,
                fallback=materials.get("floor"))
        made["stairs"] = build_stairs(level, materials.get("floor"))
        if generate_ceiling:
            made["ceiling"] = build_ceilings(level, materials.get("ceiling"),
                                             height=wall_height, name="Ceiling" + tag,
                                             under_floor=level.get("id") in below)
        made["openings"] = build_opening_frames(level, materials, suffix=tag,
                                                shell=shell, names=names,
                                                shared=meshes)

        dx, dy, z = level_transform(level)
        kinds = {"walls": "wall", "floor": "floor", "room_floors": "floor",
                 "ceiling": "roof", "openings": "opening",
                 # Something to stand on, and never hidden with the roof.
                 "stairs": "floor"}
        for key, obj in made.items():
            for o in (obj if isinstance(obj, list) else [obj]):
                if o is None:
                    continue
                o.location = (o.location[0] + dx, o.location[1] + dy,
                              o.location[2] + z)
                o["archx3d_kind"] = kinds[key]
                o["archx3d_building"] = b.get("id", "")
                o["archx3d_level"] = level.get("id", "")
                o["archx3d_elevation"] = z
            if key in objects:
                prev = objects[key]
                objects[key] = (prev if isinstance(prev, list) else [prev]) + \
                    (obj if isinstance(obj, list) else [obj])
            else:
                objects[key] = obj
        for k in counts:
            counts[k] += len(level.get(k, []))
        print("[OK] %s %s: z=%.2f placement=(%.2f, %.2f)"
              % (b.get("id", ""), level.get("id", ""), z, dx, dy))

    return {
        **counts,
        "buildings": len({b.get("id") for b, _ in storeys}),
        "levels": len(storeys),
        "objects": {k: (len([o for o in v if o is not None]) if isinstance(v, list)
                        else int(v is not None))
                    for k, v in objects.items()},
        "_objects": objects,
    }


def bounds(model: dict) -> Tuple[float, float, float, float]:
    """Plan extents of the built model, for camera and lighting placement.

    Each storey is measured where it is built — its drawn geometry moved by
    its placement — so a first floor drawn beside the ground floor on the
    sheet does not double the extent of a building it actually sits on.
    """
    xs: List[float] = []
    ys: List[float] = []
    for _b, level in iter_levels(model):
        dx, dy, _z = level_transform(level)
        for w in level.get("walls", []):
            for p in (w["start"], w["end"]):
                xs.append(float(p[0]) + dx)
                ys.append(float(p[1]) + dy)
        for ring in (level.get("footprint_parts") or
                     [level.get("footprint") or []]):
            for p in ring:
                xs.append(float(p[0]) + dx)
                ys.append(float(p[1]) + dy)
    if not xs:
        return (0.0, 0.0, 1.0, 1.0)
    return (min(xs), min(ys), max(xs), max(ys))
