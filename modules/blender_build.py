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

Finished, not just extruded
---------------------------
Skirting, casings, sills, the edges of floor slabs, guards and roofs are worked
out in :mod:`blender.details` from the same walls, rooms and openings, and are
objects of their own. The wall mesh is still exactly the walls; what changed in
it is that each face knows what it looks at, so the outside of a wall need not
be the colour of the bedroom behind it.

Buildings and storeys
---------------------
``building.json`` is a drawing of one or more buildings, each of one or more
storeys. Every storey is built from its own walls, rooms and openings exactly
as for a single plan, and its objects are then moved by the two numbers the
reconstruction recorded for it: its ``placement`` over the storey below and
its ``elevation``. Nothing here decides how storeys stack, which plans are
storeys, or where a building stands — those were settled, with evidence,
before this ran.

A storey that ``repeats`` another is that storey again: its objects are new
nodes holding the same meshes, moved to its own height. Twenty floors of one
plan cost the meshes of one, in the file and in the viewer's memory.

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
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

# In Blender this file is imported with modules/ on the path; from the project
# it is modules.blender_build. Both of these are free of bpy.
try:
    from blender import details, joints, outline, openings as fills
except ImportError:  # pragma: no cover - depends on how this was imported
    from modules.blender import details, joints, outline, openings as fills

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

def _object(name: str, mesh: Optional["fills.Mesh"], materials: Sequence[object],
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
    worn = [materials[slot] for slot in used
            if slot < len(materials) and materials[slot] is not None]
    if len(worn) == len(used) and len(used) > 1:
        # Slots that came to the same material are one surface, not two.
        distinct = list(dict.fromkeys(m.name for m in worn))
        index = {slot: distinct.index(m.name) for slot, m in zip(used, worn)}
        for name_ in distinct:
            data.materials.append(next(m for m in worn if m.name == name_))
        data.polygons.foreach_set("material_index", [index[s] for s in mesh.slots])
    else:
        for material in worn:
            data.materials.append(material)
    data.update()
    _lay_images(data)
    return data


def _lay_images(data) -> None:
    """Texture coordinates for the faces whose material has an image to show.

    In metres of the model, divided by the metres one image covers: along and
    across the plan for a floor, along and up a wall. So tiles are the size they
    say, line up from one room to the next, and need no unwrapping. A mesh with
    no such material gets none, and is no bigger for it.
    """
    spans = [_image_span(m) for m in data.materials]
    if not any(spans):
        return
    layer = data.uv_layers.new(name="UVMap")
    coords = [0.0] * (2 * len(data.loops))
    for polygon in data.polygons:
        span = spans[polygon.material_index]
        if span is None:
            continue
        n = polygon.normal
        flat = abs(n.z) > 0.7
        size = math.hypot(n.x, n.y) or 1.0
        tx, ty = -n.y / size, n.x / size
        for loop in polygon.loop_indices:
            x, y, z = data.vertices[data.loops[loop].vertex_index].co
            u, v = (x, y) if flat else (x * tx + y * ty, z)
            coords[2 * loop], coords[2 * loop + 1] = u / span[0], v / span[1]
    layer.data.foreach_set("uv", coords)


def _image_span(material) -> Optional[Tuple[float, float]]:
    if material is None or "archx3d_span_u" not in material:
        return None
    return float(material["archx3d_span_u"]), float(material["archx3d_span_v"])


#: Slots of the wall mesh, by what a face looks at.
WALL_INSIDE, WALL_OUTSIDE, WALL_PLINTH, WALL_TILES = 0, 1, 2, 3


class Shell:
    """One storey's walls worked out in plan: what is solid and what is cut.

    The walls and what stands in their openings are both built from this, so a
    frame cannot disagree with the hole it is in.
    """

    def __init__(self, level: dict, height: Optional[float] = None):
        self.level = level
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
        self.profiles = self._end_profiles()
        self.profile_of = {w.get("id"): p for w, p in zip(self.walls, self.profiles)}
        self.shared = self._shared_holes()
        self.solids = {w.get("id"): self.place(w, joints.strip(p[0], p[1], -1e9, 1e9))
                       for w, p in zip(self.walls, self.profiles) if p}
        self.rooms = level.get("rooms", [])
        self.setting = details.Setting(
            level, self.solids, lambda room: _pieces(level, "floor_cuts", room))
        self._sides: Dict[str, Dict[int, "details.Side"]] = {}
        self._plans: Optional[List[Tuple[dict, "fills.Fill"]]] = None
        self.around: Optional["fills.Surroundings"] = None

    def _end_profiles(self) -> list:
        """Each wall's ends, as the walls at least as tall as it leave them.

        A corner shared out between a wall and the parapet that meets it is
        open above the parapet. The wall has the corner to itself.
        """
        cuts = {k: [(h.u0, h.u1) for h in v] for k, v in self.holes.items()}
        out: list = [None] * len(self.walls)
        for height in sorted({self.height_of(w) for w in self.walls}):
            tall = [i for i, w in enumerate(self.walls) if self.height_of(w) >= height]
            for i, profile in zip(tall, joints.end_profiles([self.walls[i] for i in tall], cuts)):
                out[i] = profile
        return out

    def sides(self, wall: dict) -> Dict[int, "details.Side"]:
        """What each face of a wall looks at, along its whole length."""
        found = self._sides.get(wall.get("id"))
        if found is None:
            profile = self.profile_of[wall.get("id")]
            half = float(wall.get("thickness", 0.15)) / 2.0
            found = {}
            for sign in (1, -1):
                v = sign * half
                u0, u1 = (joints._at(p, v) for p in profile)
                found[sign] = details.Side(wall, v, u0, u1, self.setting.along(
                    lambda u, w: self.place(wall, [(u, w)])[0], u0, u1, v,
                    wall.get("id")))
            self._sides[wall.get("id")] = found
        return found

    def plans(self) -> List[Tuple[dict, "fills.Fill"]]:
        if self._plans is None:
            self._plans = plan_openings(self)
        return self._plans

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

    def mesh(self, ground: bool = False) -> "fills.Mesh":
        """Every wall as solid pieces with its holes left out.

        Faces carry a slot for what they look at: a room, the open air, or the
        tiles of a bathroom. ``ground`` gives the outside a darker foot. A face is
        divided where that changes and never moved.
        """
        mesh = fills.Mesh()
        for w, profile in zip(self.walls, self.profiles):
            if profile is None:
                continue
            start, end = profile
            sides = self.sides(w)
            cut = self.holes.get(w.get("id"), []) + self.shared.get(w.get("id"), [])
            for u0, u1, z0, z1 in wall_pieces(
                    _length(w), self.height_of(w), cut,
                    min(0.0, min(u for _v, u in start)),
                    max(_length(w), max(u for _v, u in end))):
                ring = joints.strip(start, end, u0, u1)
                if ring:
                    self._piece(mesh, w, sides, ring, (u0, u1), z0, z1, ground)
        return mesh

    def _piece(self, mesh: "fills.Mesh", wall: dict, sides, ring: List[XY],
               cuts: Tuple[float, float], z0: float, z1: float, ground: bool) -> None:
        """One solid piece of a wall, its faces divided by what they look at."""
        half = float(wall.get("thickness", 0.15)) / 2.0
        points: List[XY] = []
        looks: List[str] = []
        for k, a in enumerate(ring):
            b = ring[(k + 1) % len(ring)]
            sign = 1 if a[1] > 0 else -1
            on_face = abs(a[1] - sign * half) < 1e-6 and abs(b[1] - sign * half) < 1e-6
            if not on_face:
                points.append(a)
                looks.append(self._end_look(wall, sides, a, b, cuts))
                continue
            marks = [u for _s, u, _l in sides[sign].runs[:-1]
                     if min(a[0], b[0]) + 1e-3 < u < max(a[0], b[0]) - 1e-3]
            line = [a[0]] + sorted(marks, reverse=b[0] < a[0]) + [b[0]]
            for u, v in zip(line, line[1:]):
                points.append((u, a[1]))
                looks.append(sides[sign].at((u + v) / 2.0))
        tiled = [self.setting.type_of(l) in details.WET for l in looks]
        footed = [ground and l == details.OUTSIDE for l in looks]
        outside = [self.setting.is_exterior(l) for l in looks]
        levels = [z0, z1]
        for wanted, z in ((any(footed), details.PLINTH), (any(tiled), details.DADO)):
            if wanted and z0 + 0.01 < z < z1 - 0.01:
                levels.append(z)
        levels.sort()
        plan = self.place(wall, points)
        n, base = len(plan), len(mesh.verts)
        for z in levels:
            mesh.verts += [(x, y, z) for x, y in plan]
        top = base + n * (len(levels) - 1)
        mesh.faces.append(tuple(base + i for i in reversed(range(n))))
        mesh.faces.append(tuple(top + i for i in range(n)))
        mesh.slots += [WALL_INSIDE, WALL_OUTSIDE if any(outside) else WALL_INSIDE]
        for i in range(n):
            j = (i + 1) % n
            for k, (a, b) in enumerate(zip(levels, levels[1:])):
                low = base + n * k
                mesh.faces.append((low + i, low + j, low + n + j, low + n + i))
                middle = (a + b) / 2.0
                mesh.slots.append(
                    WALL_PLINTH if footed[i] and middle < details.PLINTH else
                    WALL_OUTSIDE if outside[i] else
                    WALL_TILES if tiled[i] and middle < details.DADO else WALL_INSIDE)

    def _end_look(self, wall: dict, sides, a: XY, b: XY,
                  cuts: Tuple[float, float]) -> str:
        """What the end of a piece looks at: a reveal, or whatever is past the wall."""
        u, v = (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0
        if abs(a[0] - b[0]) < 1e-6 and min(abs(u - c) for c in cuts) < 1e-6 and \
                sides[1].u0 < u < sides[1].u1:
            both = [sides[1].at(u), sides[-1].at(u)]
            return both[0] if all(self.setting.is_exterior(l) for l in both) else ""
        n = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
        out = ((b[1] - a[1]) / n * details.PROBE, -(b[0] - a[0]) / n * details.PROBE)
        (p,) = self.place(wall, [(u + out[0], v + out[1])])
        return self.setting.look(p, wall.get("id"))


def _length(wall: dict) -> float:
    return math.hypot(float(wall["end"][0]) - float(wall["start"][0]),
                      float(wall["end"][1]) - float(wall["start"][1]))


def build_walls(building: dict, material=None, *,
                height: Optional[float] = None, name: str = "Walls",
                shell: Optional[Shell] = None, outside=None, plinth=None,
                tiles=None, ground: bool = False):
    """Build every wall as a solid with its openings cut out.

    Walls are welded into one mesh rather than one object each: a residential
    plan has thirty to sixty of them, and thirty objects with thirty material
    slots is a heavier glTF and a slower viewer for no benefit. Provenance is
    kept in the IR, which is where a tool should look for it.

    ``material`` is the rooms' side; ``outside``, ``plinth`` and ``tiles`` are for
    the faces that look elsewhere, and are ``material`` when not given.
    """
    if not building.get("walls"):
        return None
    shell = shell or Shell(building, height)
    obj = _object(name, shell.mesh(ground), [
        material, outside or material, plinth or outside or material, tiles or material])
    print("[OK] Walls: %d built, %d openings cut, %d faces"
          % (len(shell.walls), len(shell.openings), len(obj.data.polygons)))
    if shell.skipped:
        print("[OK] Walls: %d stub(s) under %d mm long left out"
              % (shell.skipped, MIN_WALL * 1000))
    return obj


def _slab(mesh: "fills.Mesh", outer: Sequence[XY], holes: Sequence[Sequence[XY]],
          z_bottom: float, z_top: float, top_slot: int = 0, slot: int = 0,
          bare: Optional[Callable[[XY], bool]] = None) -> bool:
    """Add a prism between two z planes over a polygon with holes.

    ``slot`` is the underside and the edge. ``bare`` says, for the middle of a
    side, that something else already covers it and it need not be made.
    """
    from mathutils import Vector
    from mathutils.geometry import tessellate_polygon

    contours = []
    for k, ring in enumerate([outer] + list(holes or ())):
        flat = _without_repeats([(float(x), float(y)) for x, y in ring])
        if len(flat) < 3:
            if k == 0:
                return False
            continue
        flat = _ensure_ccw(flat)
        contours.append(flat if k == 0 else flat[::-1])
    try:
        tris = tessellate_polygon([[Vector((x, y, 0.0)) for x, y in ring]
                                   for ring in contours])
    except Exception:
        return False
    if not tris:
        return False

    flat = [p for ring in contours for p in ring]
    n, base = len(flat), len(mesh.verts)
    mesh.verts += [(x, y, z_bottom) for x, y in flat] + [(x, y, z_top) for x, y in flat]
    for a, b, c in tris:
        (ax, ay), (bx, by), (cx, cy) = flat[a], flat[b], flat[c]
        twice = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if abs(twice) < 1e-12:
            continue
        if twice < 0:
            b, c = c, b
        mesh.faces += [(base + a, base + c, base + b), (base + n + a, base + n + b, base + n + c)]
        mesh.slots += [slot, top_slot]
    # Sides, ring by ring, so the slab is closed rather than two loose sheets.
    # Outlines run counter-clockwise and holes clockwise: the slab is on the left.
    at = base
    for ring in contours:
        m = len(ring)
        for i in range(m):
            j = (i + 1) % m
            if bare is not None and bare(((ring[i][0] + ring[j][0]) / 2.0,
                                          (ring[i][1] + ring[j][1]) / 2.0)):
                continue
            mesh.faces.append((at + i, at + j, at + n + j, at + n + i))
            mesh.slots.append(slot)
        at += m
    return True


def _without_repeats(ring: List[XY]) -> List[XY]:
    """A ring without the points that repeat the one before: room outlines have them."""
    out = [p for k, p in enumerate(ring) if math.dist(p, ring[k - 1]) > 1e-6]
    return out or ring[:1]


def _pieces(level: dict, cuts: str, room: dict) -> List[tuple]:
    """A room's slab as (outline, holes) pieces, less any stairwell through it."""
    left = (level.get(cuts) or {}).get(room.get("id"))
    if left is None:
        return [(room.get("polygon") or [], room.get("holes", []))]
    return [(p["outer"], p["holes"]) for p in left]


def build_stairs(level: dict, material=None, string=None) -> list:
    """Every stair climbing from a storey: each tread and landing as a solid.

    ``string`` is for the risers, the sides and the underside.
    """
    made = []
    for stair in level.get("stairs") or []:
        mesh = fills.Mesh()
        details.stair(mesh, stair, FLOOR_TOP_Z)
        obj = _object("Stair.%s" % stair["id"], mesh, [material, string or material])
        obj["archx3d_part"] = "stair"
        obj["archx3d_stair"] = str(stair.get("id", ""))
        obj["archx3d_stair_direction"] = stair.get("direction_source", "assumed")
        made.append(obj)
    if made:
        print("[OK] Stairs: %d" % len(made))
    return made


#: How far the ground lies below the ground floor, in metres: one step.
GROUND_DROP = 0.15


def _envelope(level: dict) -> List[Sequence[XY]]:
    return [ring for ring in (level.get("footprint_parts") or
                              [level.get("footprint") or []]) if ring and len(ring) >= 3]


def build_floors(building: dict, material=None, *, name: str = "Floor", edge=None,
                 bottom: float = -SLAB_THICKNESS, voids: Sequence[Sequence[XY]] = ()):
    """The storey's slab, following the actual outlines.

    The footprint is used for the slab rather than a bounding box, so an
    L-shaped plan gets an L-shaped floor and the garden does not get paved.
    ``footprint_parts`` is honoured, so a detached garage on the same sheet
    gets its own slab instead of one rectangle swallowing the space between,
    and a courtyard is a hole in whichever part it is in. ``voids`` are the
    shafts that come up through this floor. An outdoor room the footprint does
    not take in, such as a balcony, gets a slab of its own to stand on.

    Its edge shows on the outside, in ``edge``, and stands a little proud. The
    storey below has walls up to the floor surface, so an edge flush with them
    would be a second face in the very same plane, and was: a black flickering
    band round every storey of every building.
    """
    mesh = fills.Mesh()
    made = 0
    cuts = building.get("floor_cuts") or {}
    parts = _envelope(building)
    rings = [outline.clean(p) for p in parts]
    through = details.openings_through(building)
    holes = [outline.clean(h) for h in through]

    def banded(p: XY) -> bool:
        return any(outline.distance(p, r) < 1e-3 for r in rings + holes if r)

    for i, ring in enumerate(parts):
        pieces = [(left["outer"], left["holes"]) for left in cuts["part:%d" % i]] \
            if "part:%d" % i in cuts else [(ring, [])]
        for outer, inner in pieces:
            # The part a hole is in, which need not be the first. One that a
            # stairwell's cut has already left out is not cut out twice.
            inner = list(inner or ()) + [
                h for h in through if details.encloses(outer, h) and
                not any(outline.inside(outline.within(h), done) for done in inner or ())]
            made += _slab_less(mesh, outer, inner, voids, banded)
    for k, ring in enumerate(rings + holes):
        if ring:
            details.slab_edge(mesh, ring, bottom, FLOOR_TOP_Z, k >= len(rings), 1)
    for room in building.get("rooms", []):
        ring = outline.clean(room.get("polygon") or ())
        if not room.get("is_exterior") or not ring or _stands_on(ring, rings):
            continue
        for outer, inner in _pieces(building, "floor_cuts", room):
            made += _slab(mesh, outer, inner, FLOOR_TOP_Z - SLAB_THICKNESS, FLOOR_TOP_Z, 0, 1,
                          lambda p, ring=ring: outline.distance(p, ring) < 1e-3)
        details.slab_edge(mesh, ring, bottom, FLOOR_TOP_Z, False, 1)
    if not made:
        return None
    obj = _object(name, mesh, [material, edge or material])
    print("[OK] Floor: %d slab(s) from the building envelope" % made)
    return obj


def _slab_less(mesh: "fills.Mesh", outer: Sequence[XY], holes: Sequence[Sequence[XY]],
               voids: Sequence[Sequence[XY]], bare) -> bool:
    """A floor slab with shafts taken out of it, however they lie across it."""
    if not any(outline.inside(outline.within(v), outer) for v in voids):
        return _slab(mesh, outer, holes, FLOOR_TOP_Z - SLAB_THICKNESS, FLOOR_TOP_Z,
                     0, 1, bare)
    left = outline.region({"slab": [outer], "gone": list(holes) + list(voids)},
                          lambda s: s == {"slab"})
    if left is None:
        return False
    n, base = len(left.verts), len(mesh.verts)
    mesh.verts += [(x, y, z) for z in (FLOOR_TOP_Z - SLAB_THICKNESS, FLOOR_TOP_Z)
                   for x, y in left.verts]
    for a, b, c in left.tris:
        mesh.faces += [(base + a, base + c, base + b), (base + n + a, base + n + b, base + n + c)]
        mesh.slots += [1, 0]
    for a, b in left.edges:
        (ax, ay), (bx, by) = left.verts[a], left.verts[b]
        if not bare(((ax + bx) / 2.0, (ay + by) / 2.0)):
            mesh.faces.append((base + a, base + b, base + n + b, base + n + a))
            mesh.slots.append(1)
    return True


def _stands_on(ring: Sequence[XY], rings: Sequence[Sequence[XY]]) -> bool:
    """Whether a room's floor is already part of the storey's slab."""
    n = len(ring)
    middle = (sum(p[0] for p in ring) / n, sum(p[1] for p in ring) / n)
    points = [((p[0] * 3 + middle[0]) / 4, (p[1] * 3 + middle[1]) / 4) for p in ring]
    points = [p for p in points if outline.inside(p, ring)] or [middle]
    on = sum(any(outline.inside(p, r) for r in rings if r) for p in points)
    return on * 2 >= len(points)


def room_floor_material(room: dict, by_type: Optional[Dict[str, object]] = None,
                        fallback=None):
    """The material a room's floor surface is built with.

    A material for the room itself when somebody saw or chose one, else for its
    type when the caller has one, else the storey's own floor. Never nothing: a room floor with no material exports as glTF's
    default — white, fully metallic, fully rough — and the viewer drew every
    room as grey metal laid a millimetre over the finished slab.
    """
    if by_type:
        chosen = by_type.get(room.get("id")) or by_type.get(room.get("room_type")) \
            or by_type.get("default")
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
        mesh = fills.Mesh()
        if not [1 for outer, holes in _pieces(building, "floor_cuts", room)
                if _slab(mesh, outer, holes, FLOOR_TOP_Z + 0.001,
                         FLOOR_TOP_Z + details.FLOOR_FINISH)]:
            continue
        mat = room_floor_material(room, materials, fallback)
        obj = _object("%s_%s" % (prefix, room.get("id", "r")), mesh, [mat])
        obj["archx3d_room_id"] = room.get("id", "")
        obj["archx3d_room_label"] = room.get("label") or ""
        obj["archx3d_room_type"] = room.get("room_type", "unknown")
        obj["archx3d_room_area"] = float(room.get("area", 0.0))
        made.append(obj)
    print("[OK] Room floors: %d" % len(made))
    return made


def build_shaft_floors(level: dict, voids: Sequence[Sequence[XY]] = (), material=None, *,
                       name: str = "ShaftFloors"):
    """The bottom of every lift and duct shaft that starts at this storey.

    A shaft is open from the lowest storey it is on to the roof: the floors above
    are cut for it (``voids``), as they are in the building, and the roof closes
    it. What it stands on is bare concrete and nobody's room.
    """
    mesh = fills.Mesh()
    for shaft in details.spaces(level, details.SHAFT):
        if not any(outline.inside(outline.within(shaft["polygon"]), v) for v in voids):
            _slab(mesh, shaft["polygon"], shaft.get("holes") or (),
                  FLOOR_TOP_Z + 0.001, FLOOR_TOP_Z + details.FLOOR_FINISH)
    return _object(name, mesh, [material]) if mesh.faces else None


def shafts_through(level: dict, below: Optional[dict]) -> List[Sequence[XY]]:
    """The shafts of a storey that go on down into the one below it."""
    if not below:
        return []
    dx, dy = (a - b for a, b in zip(level_transform(level)[:2], level_transform(below)[:2]))
    under = [s["polygon"] for s in details.spaces(below, details.SHAFT)]
    out = []
    for shaft in details.spaces(level, details.SHAFT):
        x, y = outline.within(shaft["polygon"])
        if any(outline.inside((x + dx, y + dy), ring) or
               outline.inside((p[0] - dx, p[1] - dy), shaft["polygon"])
               for ring in under for p in [outline.within(ring)]):
            out.append(shaft["polygon"])
    return out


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


#: A top storey's ceiling, under whatever roof is on it.
CEILING_SLAB = 0.06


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
    mesh = fills.Mesh()
    made = 0
    for room in building.get("rooms", []):
        if room.get("is_exterior"):
            continue
        poly = room.get("polygon") or []
        if len(poly) < 3:
            continue
        for outer, holes in _pieces(building, "ceiling_cuts", room):
            made += bool(_slab(mesh, outer, holes, z - CEILING_DROP, z - 0.002)
                         if under_floor else
                         _slab(mesh, outer, holes, z, z + CEILING_SLAB))
    if not made:
        return None
    obj = _object(name, mesh, [material])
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
        for wid, holes in shell.shared.items()},
        lifts=[lift["polygon"] for lift in details.lifts(shell.level)])
    shell.around = around
    around.count_doors((shell.by_id[o["wall_id"]], shell.hole(o)) for o in shell.openings
                       if opening_fill(o) == "leaf")
    out = []
    for o in shell.openings:
        if opening_fill(o) is None:
            continue        # a hole and nothing else
        wall = shell.by_id[o["wall_id"]]
        out.append((o, fills.plan(o, wall, shell.hole(o), around)))
    return out


def _opens_on(shell: Shell, wall: dict, hole: "fills.Hole",
              areas: Sequence[Sequence[XY]]) -> bool:
    """Whether an opening gives on to one of some areas of the plan."""
    if not areas:
        return False
    half = float(wall.get("thickness", 0.15)) / 2.0
    points = shell.place(wall, [((hole.u0 + hole.u1) / 2.0, s * (half + reach))
                                for s in (1, -1) for reach in (0.05, 0.2)])
    return any(outline.inside(p, ring) for p in points for ring in areas)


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
                         shared: Optional[dict] = None, over_nothing=()):
    """Frames, glass, and a separate object for every leaf that moves.

    All of it sits *inside* the holes the walls already have. Frames and fixed
    glass are one mesh each for the storey, since nothing about them is ever
    addressed singly. A leaf is an object of its own with its origin on its
    hinge, shut, so that turning it about its own axis opens it; leaves of the
    same size are the same mesh.

    ``names`` gives the label an opening's leaves are named by, when its id is
    not enough; ``shared`` carries meshes from storey to storey.

    ``over_nothing`` are the shafts with no floor on this storey. A door on to
    one is built shut and stays shut, and a gap on to one gets a railing: the
    model is walked through, and there is a lift for that in the real building.
    """
    materials = materials or {}
    frame_mat = materials.get("frame") or materials.get("door")
    slots = {"door": [materials.get("door"), materials.get("glass")],
             "panel": [materials.get("door"), materials.get("glass")],
             "sash": [frame_mat, materials.get("glass")],
             "lift": [materials.get("steel") or materials.get("door"), None]}
    shell = shell or Shell(building, height)
    shared = {} if shared is None else shared
    frames, glazing, fixed = fills.Mesh(), fills.Mesh(), fills.Mesh()
    made = []
    drawn = 0
    for o, fill in shell.plans():
        wall = shell.by_id[o["wall_id"]]
        for mesh, boxes in ((frames, fill.frame), (glazing, fill.glass)):
            for u0, u1, v0, v1, z0, z1, hidden in boxes:
                if min(u1 - u0, v1 - v0, z1 - z0) > 1e-5:
                    mesh.prism(shell.place(wall, ((u0, v0), (u1, v0), (u1, v1), (u0, v1))),
                               z0, z1, hidden=hidden)
        label = (names or {}).get(id(o), str(o.get("id", "")))
        if _opens_on(shell, wall, shell.hole(o), over_nothing):
            for leaf in fill.leaves:
                (x, y, z), turn = leaf_pose(wall, leaf)
                fixed.add(fills.leaf_mesh(leaf), x, y, z, turn,
                          2 if leaf.style == "lift" else None)
            continue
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
    if fixed.faces:
        made.append(_object("FixedDoors" + suffix, fixed, [
            materials.get("door"), materials.get("glass"), slots["lift"][0]]))
    print("[OK] Openings: %d moving leaves (%d as drawn, %d assumed)"
          % (leaves, drawn, leaves - drawn))
    return made


# ---------------------------------------------------------------------------
# Finishing
# ---------------------------------------------------------------------------

def _cased_sides(shell: Shell, opening: dict, fill: "fills.Fill") -> List[int]:
    """The faces of a wall a doorway can have a casing on.

    Not where a panel slides across that face, or a leaf folds right back on it.
    """
    out = []
    for sign in (1, -1):
        clash = False
        for leaf in fill.leaves:
            to = leaf.side * leaf.toward
            if leaf.motion == fills.OVERHEAD:
                clash = True
            elif leaf.motion == fills.SLIDE and leaf.style == "door":
                clash = clash or to == sign
            elif leaf.motion == fills.SWING and leaf.amount > details.PAST_CASING:
                clash = clash or to == sign
        if not clash:
            out.append(sign)
    return out


def trim_mesh(shell: Shell) -> "fills.Mesh":
    """Skirting, door casings, window boards and sills of a storey, as one mesh."""
    mesh = fills.Mesh()

    def place(wall: dict, u: float, v: float) -> XY:
        return shell.place(wall, [(u, v)])[0]

    cased: Dict[Tuple[str, int], List[Tuple[float, float]]] = {}
    for o, fill in shell.plans():
        wall = shell.by_id[o["wall_id"]]
        hole, sides, top = shell.hole(o), shell.sides(wall), shell.height_of(wall)
        if hole.z1 - hole.z0 < 0.05:
            continue                # above the top of its wall: there is no hole
        middle = (hole.u0 + hole.u1) / 2.0
        if o.get("kind") == "window":
            weather = fills.window_side(o, wall, hole, shell.around)
            deep = float(wall.get("thickness", 0.15))
            back = 0.0 if any(l.motion == fills.SLIDE for l in fill.leaves) else \
                deep - min(fills.WINDOW_DEPTH, deep)
            for sign, side in sides.items():
                look = side.at(middle)
                if look == details.COVERED:
                    continue
                if not shell.setting.is_exterior(look):
                    if sign != weather:
                        details.window_inside(mesh, place, side, hole, top, back)
                elif sign == weather:
                    details.window_outside(mesh, place, side, hole)
            continue
        if not fill.leaves:
            continue
        for sign in _cased_sides(shell, o, fill):
            side = sides[sign]
            if side.at(middle) != details.COVERED:
                details.door_casing(mesh, place, side, hole, top)
                cased.setdefault((wall["id"], sign), []).append((hole.u0, hole.u1))
    for wall in shell.walls:
        holes = shell.holes.get(wall.get("id"), []) + shell.shared.get(wall.get("id"), [])
        gaps = [(h.u0, h.u1) for h in holes
                if h.z0 < details.FLOOR_FINISH + details.SKIRTING_HEIGHT]
        for sign, side in shell.sides(wall).items():
            details.skirting(mesh, place, side, shell.setting, gaps,
                             cased.get((wall.get("id"), sign), []))
    return mesh


def build_trim(shell: Shell, materials: Dict[str, object], *, name: str = "Trim"):
    """One object for everything fixed to the walls of a storey."""
    mesh = trim_mesh(shell)
    if not mesh.faces:
        return None
    obj = _object(name, mesh, [materials.get("skirting"), materials.get("frame"),
                               materials.get("stone")])
    obj["archx3d_part"] = "trim"
    return obj


def build_thresholds(shell: Shell, materials: Dict[str, object], *,
                     name: str = "Thresholds"):
    """A piece of floor in every doorway, where neither room's floor reaches.

    Floors stop at the walls, so the thickness of the wall in a doorway was bare
    slab; upstairs it was the top of the wall below, in the same plane. A doorway
    between rooms with one floor carries it through, and any other has a stone.
    """
    mesh = fills.Mesh()
    worn: List[object] = [materials.get("stone")]
    for o in shell.openings:
        wall, hole = shell.by_id[o["wall_id"]], shell.hole(o)
        if hole.z0 > 0.01 or hole.z1 < 1.5:
            continue
        half = float(wall.get("thickness", 0.15)) / 2.0
        middle = (hole.u0 + hole.u1) / 2.0
        beside = [shell.setting.rooms.get(side.at(middle))
                  for side in shell.sides(wall).values()]
        slot = 0
        if all(beside):
            under = [room_floor_material(r, materials.get("rooms"), materials.get("floor"))
                     for r in beside]
            if under[0] is not None and under[0] is under[1]:
                if under[0] not in worn:
                    worn.append(under[0])
                slot = worn.index(under[0])
        mesh.prism(shell.place(wall, ((hole.u0, -half), (hole.u1, -half),
                                      (hole.u1, half), (hole.u0, half))),
                   FLOOR_TOP_Z, FLOOR_TOP_Z + details.FLOOR_FINISH + 0.001, slot, hidden="uUz")
    return _object(name, mesh, worn) if mesh.faces else None


def wells_of(level: dict, below: Optional[dict]) -> List["details.Well"]:
    """The stairwells in a storey's floor, in that storey's own coordinates."""
    if not below or not level.get("floor_cuts"):
        return []
    dx, dy = (a - b for a, b in zip(level_transform(below)[:2], level_transform(level)[:2]))
    out = []
    for stair in below.get("stairs") or ():
        if stair.get("to_level_id") not in (None, level.get("id")) or not stair.get("void"):
            continue
        steps = stair["steps"]
        out.append(details.Well(
            [(x + dx, y + dy) for x, y in stair["void"]],
            [(x + dx, y + dy) for x, y in steps[-1]["polygon"]],
            details.heading(steps, len(steps) - 1)))
    return out


def build_guards(shell: Shell, level: dict, below: Optional[dict], raised: bool,
                 material=None, *, name: str = "Guards", over_nothing=()):
    """Railings wherever somebody could fall: balconies, galleries, stairs, shafts."""
    mesh = fills.Mesh()
    metres = 0.0
    wells = wells_of(level, below)
    if raised:
        metres += details.balcony_guards(mesh, shell.setting)
        wells = wells + [details.Well(list(h)) for h in details.openings_through(level)]
    metres += details.well_guards(mesh, shell.setting, wells)
    for o in shell.openings:
        wall, hole = shell.by_id[o["wall_id"]], shell.hole(o)
        if opening_fill(o) is None and hole.z0 < 0.5 and \
                _opens_on(shell, wall, hole, over_nothing):
            a, b = shell.place(wall, ((hole.u0, 0.0), (hole.u1, 0.0)))
            details.guard(mesh, a, b, details.FLOOR_FINISH)
            metres += hole.u1 - hole.u0
    for stair in level.get("stairs") or ():
        metres += details.stair_guards(mesh, stair, shell.setting)
    if not mesh.faces:
        return None
    obj = _object(name, mesh, [material])
    obj["archx3d_part"] = "guard"
    print("[OK] Guards: %.1f m of railing" % metres)
    return obj


def _roofed_area(shell: Shell, level: dict, above: Sequence[Sequence[XY]],
                 sky: Sequence[Sequence[XY]] = ()):
    """The part of a storey that needs a roof of its own.

    What its indoor rooms and its shafts cover, out over the walls round them,
    less any outdoor room, any courtyard, and whatever another storey stands on.
    ``sky`` are that storey's own courtyards, where it stands on nothing.
    """
    reach = max([float(w.get("thickness", 0.15)) for w in shell.walls] or [0.2]) + 0.02
    layers: Dict[str, List[Sequence[XY]]] = {
        "envelope": _envelope(level), "above": list(above),
        "court": details.openings_through(level), "island": details.islands(level),
        "sky": list(sky), "rooms": [],
        "outdoor": [r["polygon"] for r in level.get("rooms", [])
                    if r.get("is_exterior") and r.get("polygon")],
        "well": [s["void"] for s in level.get("stairs") or () if s.get("void")]}
    for room in list(level.get("rooms", [])) + details.spaces(level, details.SHAFT):
        ring = outline.clean(room.get("polygon") or ())
        if room.get("is_exterior") or not ring:
            continue
        layers["rooms"].append(ring)
        for k in range(len(ring)):
            a, b = ring[k - 1], ring[k]
            n = math.dist(a, b)
            dx, dy = (b[0] - a[0]) / n * reach, (b[1] - a[1]) / n * reach
            layers["rooms"].append([(a[0] - dx, a[1] - dy), (a[0] - dx + dy, a[1] - dy - dx),
                                    (b[0] + dx + dy, b[1] + dy - dx), (b[0] + dx, b[1] + dy)])
    if not layers["rooms"] or not layers["envelope"]:
        return None

    def bare(s: frozenset) -> bool:
        return "rooms" in s and "envelope" in s and not s & {"outdoor", "well"} and \
            ("court" not in s or "island" in s) and ("above" not in s or "sky" in s)
    return outline.region(layers, bare)


def build_roof(shell: Shell, level: dict, materials: Dict[str, object], *,
               height: float, above: Sequence[Sequence[XY]] = (),
               sky: Sequence[Sequence[XY]] = (), stacked: bool = False, name: str = "Roof"):
    """A flat roof over what is not covered by another storey, with an upstand.

    One slab out to the faces of the walls. The ceilings alone used to be the
    roof: a lid for each room with a slot down to every wall between them.
    ``above`` is the outline of the storey on top, and ``stacked`` says there is
    one: the roof is then only a finish, level with the floor beside it.
    """
    area = _roofed_area(shell, level, above, sky)
    # A storey a hand's breadth narrower than the one below leaves a ledge, not
    # a roof.
    area = area and area.without_slivers(0.4)
    if not area or not area.tris:
        return None
    z0 = height if stacked else height + CEILING_SLAB
    z1 = z0 + (details.ROOF_FINISH if stacked else details.ROOF_SLAB)
    mesh = fills.Mesh()
    n = len(area.verts)
    mesh.verts = [(x, y, z0) for x, y in area.verts] + [(x, y, z1) for x, y in area.verts]
    for a, b, c in area.tris:
        mesh.faces += [(a, c, b), (n + a, n + b, n + c)]
        mesh.slots += [1, 0]

    def open_side(middle: XY, out: XY) -> bool:
        p = (middle[0] + out[0] * 0.05, middle[1] + out[1] * 0.05)
        return not any(outline.inside(p, ring) for ring in above) or \
            any(outline.inside(p, ring) for ring in sky)

    # The slab's own edge is behind the upstand, or against the storey above.

    metres = sum(details.parapet(mesh, loop, height, z1 - height + details.UPSTAND,
                                 open_side, 1, 2) for loop in area.loops())
    obj = _object(name, mesh, [materials.get("roof"), materials.get("exterior"),
                               materials.get("stone")])
    obj["archx3d_part"] = "roof"
    print("[OK] Roof: %.0f m2, %.0f m of upstand" % (area.area, metres))
    return obj


#: How much ground there is round the buildings, in metres. Enough to see that
#: they stand on something; the viewer has its own ground beyond it.
GROUND_MARGIN = 1.5


def build_columns(level: dict, material=None, *, height: float, ground: bool = False,
                  name: str = "Columns"):
    """The columns standing clear of the walls, from the floor to the storey above."""
    rings = [outline.clean(c) for c in level.get("columns") or ()]
    mesh = fills.Mesh()
    for ring in rings:
        if len(ring) >= 3:
            _slab(mesh, ring, (), -GROUND_DROP if ground else 0.0, height)
    return _object(name, mesh, [material]) if mesh.faces else None


def build_ground(model: dict, material=None):
    """The ground the buildings stand on, with holes where they stand.

    One step below the ground floor. A basement is under it, and the ground is
    wider then, so that the cellar walls are below grade rather than the ground
    floor on stilts.
    """
    storeys = list(iter_levels(model))
    heights = [level_transform(l)[2] for _b, l in storeys]
    if not heights:
        return None
    datum = min(heights, key=lambda z: (abs(z), z))
    x0, y0, x1, y1 = bounds(model)
    margin = GROUND_MARGIN + max(0.0, datum - min(heights))
    standing = [[(x + dx, y + dy) for x, y in ring]
                for _b, l in storeys for dx, dy, z in [level_transform(l)]
                if abs(z - datum) < 0.5 for ring in _envelope(l)]
    # The bottom of a courtyard is the ground, unless there is a cellar under it.
    courts = [[(x + dx, y + dy) for x, y in ring]
              for _b, l in storeys for dx, dy, z in [level_transform(l)]
              if abs(z - datum) < 0.5 for ring in details.openings_through(l)]
    islands = [[(x + dx, y + dy) for x, y in ring]
               for _b, l in storeys for dx, dy, z in [level_transform(l)]
               if abs(z - datum) < 0.5 for ring in details.islands(l)]
    if not standing:
        return None
    around = outline.region({"site": [[(x0 - margin, y0 - margin), (x1 + margin, y0 - margin),
                                       (x1 + margin, y1 + margin), (x0 - margin, y1 + margin)]],
                             "house": standing, "court": courts, "island": islands},
                            lambda s: "site" in s and "island" not in s and
                            ("house" not in s or "court" in s))
    if around is None:
        return None
    mesh = fills.Mesh()
    z = datum - GROUND_DROP
    mesh.verts = [(x, y, z) for x, y in around.verts]
    mesh.faces = list(around.tris)
    mesh.slots = [0] * len(around.tris)
    obj = _object("Ground", mesh, [material])
    obj["archx3d_kind"] = "floor"
    obj["archx3d_part"] = "ground"
    return obj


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


def same_storey(level: dict, other: dict) -> bool:
    """Whether two storeys are the same plan, drawn in the same place.

    ``repeats`` says so, but a copy may have been edited since; then it is not
    the same storey any more and gets geometry of its own. What may differ
    between storeys of one plan is left out - how high they are, the stairs, the
    cuts for them - and is part of what each piece is known by; see ``build``.
    """
    def plan(l: dict) -> list:
        return [
            l.get("footprint_parts"), l.get("footprint_holes") or [],
            l.get("columns") or [],
            [(r.get("polygon"), r.get("room_type"), r.get("label"))
             for r in l.get("spaces") or []],
            [(w["start"], w["end"], w.get("thickness"))
             for w in l.get("walls", [])],
            [(r.get("polygon"), r.get("holes"), r.get("room_type"), r.get("label"),
              r.get("is_exterior")) for r in l.get("rooms", [])],
            [[o.get(k) for k in ("kind", "offset", "width", "height", "sill_height",
                                 "classification", "operation", "leaves", "swing")]
             for o in l.get("openings", [])],
        ]
    return plan(level) == plan(other)


class _Storeys:
    """What has been built, for the storeys that are the same again.

    A part is made once for each thing that makes a difference to it. Made again
    it is a new object on the old mesh, with the ids of the storey it is on.
    """

    def __init__(self, names: Dict[int, str]):
        self.names = names
        self.made: Dict[tuple, Tuple[dict, List[Tuple[object, tuple]]]] = {}
        self.reused = 0

    def get(self, key: tuple, level: dict, make: Callable[[], object]) -> List[object]:
        if key in self.made:
            source, templates = self.made[key]
            self.reused += len(templates)
            return self._again(source, level, templates)
        found = make()
        objects = [o for o in (found if isinstance(found, list) else [found])
                   if o is not None]
        # Where each is before the storey is lifted into place: a door is hung
        # at its hinge, and its copy has to be too.
        self.made[key] = (level, [(o, tuple(o.location)) for o in objects])
        return objects

    def _again(self, source: dict, level: dict,
               templates: List[Tuple[object, tuple]]) -> List[object]:
        import bpy
        ids: Dict[str, Dict[str, str]] = {}
        for prop, what in (("archx3d_room_id", "rooms"), ("archx3d_opening", "openings"),
                           ("archx3d_stair", "stairs")):
            ids[prop] = {str(a.get("id", "")): str(b.get("id", ""))
                         for a, b in zip(source.get(what) or [], level.get(what) or [])}
        labels = {str(o.get("id", "")): self.names.get(id(o), str(o.get("id", "")))
                  for o in level.get("openings", [])}
        out = []
        for template, where in templates:
            obj = template.copy()
            obj.location = where
            base = template.name.split(".")[0]
            name = "%s.%s" % (base, level.get("id", "l"))
            for prop, table in ids.items():
                if prop not in obj:
                    continue
                obj[prop] = table.get(str(obj[prop]), str(obj[prop]))
                if prop == "archx3d_opening":
                    name = "%s.%s.%s" % (base, labels.get(obj[prop], obj[prop]),
                                         template.name.rsplit(".", 1)[1])
                elif prop == "archx3d_room_id":
                    name = "%s_%s" % (template.name.split("_")[0], obj[prop])
                else:
                    name = "%s.%s" % (base, obj[prop])
            obj.name = name
            bpy.context.collection.objects.link(obj)
            out.append(obj)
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
    objects: Dict[str, List[object]] = {}
    counts = {"walls": 0, "rooms": 0, "openings": 0}
    meshes: dict = {}
    built = _Storeys(leaf_names(model))
    shells: Dict[tuple, Shell] = {}
    by_id = {l.get("id"): l for _b, l in storeys}
    grounds = [level_transform(l)[2] for _b, l in storeys]
    datum = min(grounds, key=lambda z: (abs(z), z)) if grounds else 0.0
    stack: Dict[int, List[dict]] = {}
    for b, level in storeys:
        stack.setdefault(id(b), []).append(level)
    for b, level in storeys:
        # One storey keeps the historical object names, so a single-plan model
        # exports exactly as it always did.
        tag = "" if single else ".%s" % level.get("id", "l")
        here = stack[id(b)]
        at = here.index(level)
        below = here[at - 1] if at else None
        above = here[at + 1] if at + 1 < len(here) else None
        wall_height = storey_height(level, configured)
        dx, dy, z = level_transform(level)
        ground, raised = abs(z - datum) < 0.5, z - datum > details.STEP_DOWN

        source = by_id.get(level.get("repeats"))
        if source is None or source is level or not same_storey(level, source):
            source = level
        # Storeys that repeat one another still differ in what goes through them:
        # a stair arriving, one going on up, another storey on top. Each changes
        # a part or two and leaves the rest as it was, so a part is known by the
        # plan and by whatever else it depends on, and by nothing it does not.
        same = (b.get("id"), source.get("id"), wall_height, level.get("height"),
                tuple(w.get("height") for w in level.get("walls", [])))
        plan = same + (_cuts_by_place(level, "floor_cuts"),
                       json.dumps([(t.get("steps"), t.get("void"))
                                   for t in level.get("stairs") or []]))
        if plan not in shells:
            shells[plan] = Shell(level, wall_height)
        shell = shells[plan]
        cut_above = _cuts_by_place(level, "ceiling_cuts")
        covers, sky = ([[(x + level_transform(above)[0] - dx,
                          y + level_transform(above)[1] - dy) for x, y in ring]
                        for ring in rings] if above else []
                       for rings in (above and _envelope(above),
                                     above and details.openings_through(above)))
        # Shafts that have come up from below: no floor in them here.
        shafts = shafts_through(level, below)
        through = repr(shafts)

        made: Dict[str, List[object]] = {}
        made["walls"] = built.get(same + ("walls", ground), level, lambda: build_walls(
            level, materials.get("wall"), name="Walls" + tag, shell=shell,
            outside=materials.get("exterior"), plinth=materials.get("plinth"),
            tiles=materials.get("tiles"), ground=ground))
        made["columns"] = built.get(same + ("columns", ground), level, lambda: build_columns(
            level, materials.get("exterior") or materials.get("wall"), ground=ground,
            height=float(wall_height or level.get("height")
                         or level.get("default_wall_height", 2.7)), name="Columns" + tag))
        rooms = materials.get("rooms") if isinstance(materials.get("rooms"), dict) else None
        worn = tuple(getattr(room_floor_material(r, rooms, materials.get("floor")), "name", "")
                     for r in level.get("rooms", []))
        if generate_floor:
            made["floor"] = built.get(plan + ("floor", ground, through), level, lambda: build_floors(
                level, materials.get("floor"), name="Floor" + tag, edge=materials.get("trim"),
                bottom=-GROUND_DROP if ground else -SLAB_THICKNESS, voids=shafts))
            made["shaft_floors"] = built.get(same + ("shaft_floors", through), level, lambda:
                                             build_shaft_floors(
                level, shafts, materials.get("trim"), name="ShaftFloors" + tag))
            made["room_floors"] = built.get(plan + ("room_floors", worn), level, lambda:
                                            build_room_floors(
                level, rooms, fallback=materials.get("floor")))
            made["thresholds"] = built.get(plan + ("thresholds", worn), level, lambda:
                                           build_thresholds(
                shell, dict(materials, rooms=rooms), name="Thresholds" + tag))
        made["stairs"] = built.get(plan + ("stairs",), level, lambda: build_stairs(
            level, materials.get("tread") or materials.get("floor"), materials.get("trim")))
        if generate_ceiling:
            made["ceiling"] = built.get(same + ("ceiling", above is None, cut_above), level,
                                        lambda: build_ceilings(
                level, materials.get("ceiling"), height=wall_height, name="Ceiling" + tag,
                under_floor=above is not None))
            made["roof"] = built.get(plan + ("roof", cut_above, repr((covers, sky))), level,
                                     lambda: build_roof(
                shell, level, materials, name="Roof" + tag, above=covers, sky=sky,
                stacked=above is not None, height=float(
                    wall_height or level.get("height")
                    or level.get("default_wall_height", 2.7))))
        made["openings"] = built.get(same + ("openings", through), level, lambda: build_opening_frames(
            level, materials, suffix=tag, shell=shell, names=built.names, shared=meshes,
            over_nothing=shafts))
        made["trim"] = built.get(plan + ("trim",), level, lambda: build_trim(
            shell, materials, name="Trim" + tag))
        wells = [w.ring for w in wells_of(level, below)]
        made["guards"] = built.get(plan + ("guards", raised, repr(wells), through), level, lambda:
                                   build_guards(
            shell, level, below, raised, materials.get("metal"), name="Guards" + tag,
            over_nothing=shafts))

        kinds = {"walls": "wall", "floor": "floor", "room_floors": "floor",
                 "ceiling": "roof", "roof": "roof", "openings": "opening",
                 # Something to stand on, and never hidden with the roof.
                 "stairs": "floor", "thresholds": "floor", "shaft_floors": "floor",
                 # Fixed to the building; hidden and shown with its structure.
                 "trim": "structure", "guards": "structure", "columns": "structure"}
        for key, group in made.items():
            for o in group:
                o.location = (o.location[0] + dx, o.location[1] + dy,
                              o.location[2] + z)
                o["archx3d_kind"] = kinds[key]
                o["archx3d_building"] = b.get("id", "")
                o["archx3d_level"] = level.get("id", "")
                o["archx3d_elevation"] = z
            objects.setdefault(key, []).extend(group)
        for k in counts:
            counts[k] += len(level.get(k, []))
        print("[OK] %s %s: z=%.2f placement=(%.2f, %.2f)%s"
              % (b.get("id", ""), level.get("id", ""), z, dx, dy,
                 "" if source is level else ", the same as %s" % source.get("id")))
    if generate_floor and generate_ceiling:
        objects["ground"] = [o for o in [build_ground(model, materials.get("ground"))] if o]
    if built.reused:
        print("[OK] %d object(s) share the meshes of a storey they repeat" % built.reused)

    return {
        **counts,
        "buildings": len({b.get("id") for b, _ in storeys}),
        "levels": len(storeys),
        "objects": {k: len(v) for k, v in objects.items()},
        "_objects": objects,
    }


def _cuts_by_place(level: dict, which: str) -> str:
    """A storey's cuts by the room's place in the list, not its id.

    So that a copy's cuts and its original's can be compared.
    """
    index = {r.get("id"): str(n) for n, r in enumerate(level.get("rooms", []))}
    return json.dumps(sorted((index.get(k, str(k)), v)
                             for k, v in (level.get(which) or {}).items()))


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
