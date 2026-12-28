"""
Prove a built model against its building.json, in millimetres.

The reconstruction can be exact and the building still wrong: Blender cuts the
openings, joins the corners, lifts the storeys and writes the result as 32-bit
floats. This reads the finished GLB back and compares it with the
``building.json`` it was built from:

* **wall faces** - where the mesh has a surface against where each wall's face
  should be, away from corners and openings;
* **corners** - how far the walls' cut plan differs from the exact one, both
  ways: wall standing where there should be none, and the reverse, one figure
  for every place it does;
* **opening holes** - the reveals, sill and head of every hole, and that it is
  really open;
* **storeys** - the height of the bottom and the top of every storey's walls.

Only wall meshes are looked at. Doors, windows, floors and furniture can be
renamed or remodelled without this noticing or minding.

Usage::

    python tools/verify_build.py data/building.json output/model.glb
    python tools/verify_build.py --build plan.dxf [--out DIR]

``--build`` runs the whole pipeline (``main.py --offline --skip-render``) into
``--out``, or a temporary directory, and measures that. Exit code 1 when
anything is further than ``--tolerance`` millimetres out.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from modules.glb_validate import read_glb  # noqa: E402
from modules.recon.exactness import distribution  # noqa: E402
from modules.recon.ir import Wall  # noqa: E402
from modules.recon.topology import wall_solids  # noqa: E402

#: A surface farther than this from where it should be counts as missing, in
#: metres, rather than as an error of that size.
REACH = 0.12

_COMPONENT = {5120: "i1", 5121: "u1", 5122: "i2", 5123: "u2", 5125: "u4", 5126: "f4"}


# ---------------------------------------------------------------------------
# Reading the GLB
# ---------------------------------------------------------------------------

def _accessor(doc: dict, binary: bytes, index: int) -> np.ndarray:
    acc = doc["accessors"][index]
    view = doc["bufferViews"][acc["bufferView"]]
    dtype = np.dtype("<" + _COMPONENT[acc["componentType"]])
    width = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[acc["type"]]
    start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
    stride = view.get("byteStride") or dtype.itemsize * width
    if stride == dtype.itemsize * width:
        flat = np.frombuffer(binary, dtype, acc["count"] * width, start)
        return flat.reshape(-1, width)
    return np.stack([np.frombuffer(binary, dtype, width, start + i * stride)
                     for i in range(acc["count"])])


def _matrix(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.array(node["matrix"], dtype=float).reshape(4, 4).T
    x, y, z, w = node.get("rotation", (0, 0, 0, 1))
    rot = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                    [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                    [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    m = np.eye(4)
    m[:3, :3] = rot * np.array(node.get("scale", (1, 1, 1)), dtype=float)
    m[:3, 3] = node.get("translation", (0, 0, 0))
    return m


def wall_triangles(glb: str) -> Dict[str, np.ndarray]:
    """``level id -> (n, 3, 3)`` wall triangles in plan axes: x, y, z up."""
    doc, binary = read_glb(glb)
    if "KHR_draco_mesh_compression" in doc.get("extensionsRequired", []):
        raise SystemExit("the GLB is Draco compressed; export it uncompressed to measure it")
    nodes = doc.get("nodes", [])
    out: Dict[str, List[np.ndarray]] = {}

    def visit(i: int, above: np.ndarray) -> None:
        node = nodes[i]
        world = above @ _matrix(node)
        extras = node.get("extras") or {}
        if "mesh" in node and extras.get("archx3d_kind") == "wall":
            for prim in doc["meshes"][node["mesh"]]["primitives"]:
                p = _accessor(doc, binary, prim["attributes"]["POSITION"]).astype(float)
                p = p @ world[:3, :3].T + world[:3, 3]
                # glTF is Y up: (x, y, z) there is (x, z, -y) here.
                p = np.stack([p[:, 0], -p[:, 2], p[:, 1]], axis=1)
                idx = _accessor(doc, binary, prim["indices"]).ravel().astype(int) \
                    if "indices" in prim else np.arange(len(p))
                out.setdefault(extras.get("archx3d_level", ""), []).append(
                    p[idx.reshape(-1, 3)])
        for c in node.get("children", []):
            visit(c, world)

    children = {c for n in nodes for c in n.get("children", [])}
    for i in range(len(nodes)):
        if i not in children:
            visit(i, np.eye(4))
    return {k: np.concatenate(v) for k, v in out.items()}


# ---------------------------------------------------------------------------
# Surfaces
# ---------------------------------------------------------------------------

class _Surfaces:
    """A storey's wall triangles, by which way they face."""

    def __init__(self, tris: np.ndarray):
        cross = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
        area = np.linalg.norm(cross, axis=1)
        keep = area > 1e-10
        self.tris, self.normal = tris[keep], cross[keep] / area[keep][:, None]
        # A solid whose faces are wound the wrong way round encloses a negative
        # volume. Its surfaces are still where they are, so measure them - and
        # say so, because lighting and culling go by which way they face.
        middle = tris.reshape(-1, 3).mean(axis=0)
        a, b, c = (self.tris[:, i] - middle for i in range(3))
        self.inside_out = float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) < 0.0
        if self.inside_out:
            self.normal = -self.normal

    def distance(self, points: np.ndarray, normal: Sequence[float],
                 both_ways: bool = False) -> np.ndarray:
        """Signed distance along ``normal`` to the nearest surface facing it.

        ``nan`` where none is met within :data:`REACH`. Only surfaces that
        face the way ``normal`` does count, unless ``both_ways``: the inside
        of a wall is not its outside.
        """
        n = np.asarray(normal, dtype=float)
        best = np.full(len(points), np.nan)
        dot = self.normal @ n
        facing = (np.abs(dot) if both_ways else dot) > 1.0 - 1e-6
        offset = self.tris[:, 0] @ n
        lo, hi = (points @ n).min() - REACH, (points @ n).max() + REACH
        chosen = self.tris[facing & (offset >= lo) & (offset <= hi)]
        if not len(chosen):
            return best
        # Two axes across the normal; which two does not matter.
        u = np.cross(n, (0.0, 0.0, 1.0) if abs(n[2]) < 0.9 else (1.0, 0.0, 0.0))
        u /= np.linalg.norm(u)
        v = np.cross(n, u)
        pu, pv, pn = points @ u, points @ v, points @ n
        for t in chosen:
            tu, tv = t @ u, t @ v
            if tu.max() < pu.min() - 1e-6 or tu.min() > pu.max() + 1e-6 or \
                    tv.max() < pv.min() - 1e-6 or tv.min() > pv.max() + 1e-6:
                continue
            det = (tu[1] - tu[0]) * (tv[2] - tv[0]) - (tu[2] - tu[0]) * (tv[1] - tv[0])
            if abs(det) < 1e-14:
                continue
            a = ((pu - tu[0]) * (tv[2] - tv[0]) - (pv - tv[0]) * (tu[2] - tu[0])) / det
            b = ((tu[1] - tu[0]) * (pv - tv[0]) - (tv[1] - tv[0]) * (pu - tu[0])) / det
            inside = (a >= -1e-6) & (b >= -1e-6) & (a + b <= 1 + 1e-6)
            d = t[0] @ n - pn
            better = inside & (np.abs(d) <= REACH) & \
                (np.isnan(best) | (np.abs(d) < np.abs(best)))
            best[better] = d[better]
        return best


# ---------------------------------------------------------------------------
# Measuring
# ---------------------------------------------------------------------------

def _levels(model: dict):
    for b in model.get("buildings") or []:
        for level in b.get("levels", []):
            yield level


def _wall(d: dict) -> Wall:
    return Wall(id=d["id"], start=tuple(d["start"]), end=tuple(d["end"]),
                thickness=float(d["thickness"]))


def _merged_spans(openings: Sequence[dict], length: float, height: float
                  ) -> List[Tuple[float, float, float, float, List[str]]]:
    """Holes as they are cut: ``(u0, u1, sill, head, ids)``, overlaps joined."""
    spans: List[list] = []
    for o in sorted(openings, key=lambda o: o["offset"] - o["width"] / 2.0):
        u0 = max(0.0, o["offset"] - o["width"] / 2.0)
        u1 = min(length, o["offset"] + o["width"] / 2.0)
        sill = max(0.0, float(o.get("sill_height", 0.0)))
        head = min(height, sill + float(o.get("height", 2.0)))
        if u1 - u0 < 0.004 or head - sill < 0.004:
            continue
        if spans and u0 <= spans[-1][1] + 0.004:
            last = spans[-1]
            last[1], last[2], last[3] = max(last[1], u1), min(last[2], sill), max(last[3], head)
            last[4].append(o["id"])
        else:
            spans.append([u0, u1, sill, head, [o["id"]]])
    return [tuple(s) for s in spans]


def measure(model: dict, glb: str) -> dict:
    """Every deviation of the GLB from ``model``, in metres, with its worst."""
    import shapely
    from shapely.geometry import LineString, Point, Polygon
    from shapely.ops import unary_union

    built = wall_triangles(glb)
    raw: Dict[str, List[Tuple[float, str]]] = {k: [] for k in (
        "wall_face", "corner_excess", "corner_missing", "opening_side",
        "opening_sill_head", "storey_bottom", "storey_top")}
    missing: List[str] = []
    blocked: List[str] = []
    inside_out: List[str] = []
    counts = {"storeys": 0, "walls": 0, "openings": 0, "face_samples": 0}

    for level in _levels(model):
        if not level.get("walls"):
            continue
        lid = level["id"]
        tris = built.get(lid)
        if tris is None:
            missing.append("%s: no wall mesh" % lid)
            continue
        counts["storeys"] += 1
        surfaces = _Surfaces(tris)
        if surfaces.inside_out:
            inside_out.append(lid)
        px, py = level.get("placement") or (0.0, 0.0)
        z0 = float(level.get("elevation") or 0.0)
        default = float(level.get("height") or model.get("default_wall_height", 2.7))
        shift = np.array([px, py, z0])
        top = max(float(w.get("height") or default) for w in level["walls"])
        raw["storey_bottom"].append((tris[:, :, 2].min() - z0, lid))
        raw["storey_top"].append((tris[:, :, 2].max() - (z0 + top), lid))

        walls = [(_wall(w), float(w.get("height") or default)) for w in level["walls"]]
        by_wall: Dict[str, List[dict]] = {}
        for o in level.get("openings", []):
            by_wall.setdefault(o["wall_id"], []).append(o)
        boxes = {w.id: LineString([w.start, w.end]).buffer(
            w.thickness / 2.0 + 0.02, cap_style=3) for w, _h in walls if w.length > 1e-6}
        tree = shapely.STRtree(list(boxes.values()))
        ids = list(boxes)

        for w, height in walls:
            if w.length < 1e-6:
                continue
            counts["walls"] += 1
            d, n, h = w.direction, w.normal, w.thickness / 2.0
            near = [boxes[ids[int(k)]] for k in tree.query(boxes[w.id])
                    if ids[int(k)] != w.id]
            others = unary_union(near) if near else Polygon()
            spans = _merged_spans(by_wall.get(w.id, ()), w.length, height)

            # -- faces: where nothing else touches the wall -----------------
            count = max(3, int(w.length / 0.1))
            us = (np.arange(count) + 0.5) * w.length / count
            us = us[[not any(a - 0.02 <= u <= b + 0.02 for a, b, *_r in spans) for u in us]]
            for sign in (1.0, -1.0):
                xs = w.start[0] + d[0] * us + n[0] * h * sign
                ys = w.start[1] + d[1] * us + n[1] * h * sign
                free = ~shapely.contains_xy(others, xs, ys) if not others.is_empty else \
                    np.ones(len(us), bool)
                if not free.any():
                    continue
                for z in (0.05, height / 2.0, height - 0.05):
                    pts = np.stack([xs[free], ys[free], np.full(free.sum(), z)], 1) + shift
                    got = surfaces.distance(pts, (n[0] * sign, n[1] * sign, 0.0))
                    counts["face_samples"] += len(got)
                    raw["wall_face"] += [(float(e), w.id) for e in got[~np.isnan(got)]]
                    if np.isnan(got).any():
                        missing.append("%s %s: %d of %d face samples have no surface"
                                       % (lid, w.id, int(np.isnan(got).sum()), len(got)))

            # -- holes -------------------------------------------------------
            for u0, u1, sill, head, oids in spans:
                counts["openings"] += len(oids)
                name = "+".join(oids)
                mid_z = (sill + head) / 2.0

                def at(u: float, z: float) -> np.ndarray:
                    return np.array([[w.start[0] + d[0] * u, w.start[1] + d[1] * u, z]]) + shift
                for u, facing in ((u0, 1.0), (u1, -1.0)):
                    if u < 0.02 or u > w.length - 0.02:
                        continue            # it runs to the end of its wall
                    p = at(u, mid_z)
                    if not others.is_empty and shapely.contains_xy(
                            others, p[0, 0] - px, p[0, 1] - py):
                        continue            # its side is another wall's face
                    e = surfaces.distance(p, (d[0] * facing, d[1] * facing, 0.0))[0]
                    if math.isnan(e):
                        missing.append("%s %s: no reveal" % (lid, name))
                    else:
                        raw["opening_side"].append((float(e), name))
                inside = [u for u in np.linspace(u0, u1, 9)[1:-1]
                          if others.is_empty or not shapely.contains_xy(
                              others, *(at(u, 0.0)[0, :2] - (px, py)))]
                if not inside:
                    continue
                u = inside[len(inside) // 2]
                for z, facing, wanted in ((sill, 1.0, sill > 0.004),
                                          (head, -1.0, height - head > 0.004)):
                    if not wanted:
                        continue
                    e = surfaces.distance(at(u, z), (0.0, 0.0, facing))[0]
                    if math.isnan(e):
                        missing.append("%s %s: no %s" % (lid, name,
                                                         "sill" if facing > 0 else "head"))
                    else:
                        raw["opening_sill_head"].append((float(e), name))
                # Open: neither face of the wall is there in the middle of it.
                for sign in (1.0, -1.0):
                    p = at(u, mid_z) + np.array([[n[0] * h * sign, n[1] * h * sign, 0.0]])
                    e = surfaces.distance(p, (n[0] * sign, n[1] * sign, 0.0))[0]
                    if not math.isnan(e) and abs(e) < 0.005:
                        blocked.append("%s %s" % (lid, name))

        # -- the plan of the walls, corners included -------------------------
        exact = wall_solids([w for w, _h in walls])
        flat = surfaces.tris[surfaces.normal[:, 2] > 0.999]
        # Their tops, not the sills: whatever faces up at the head of a wall.
        heights = np.unique(np.round([z0 + h for _w, h in walls], 4))
        tops = [t for t in flat if np.min(np.abs(heights - t[0, 2])) < 0.01]
        if exact is None or not tops:
            continue
        plan = unary_union([Polygon(t[:, :2] - (px, py)).buffer(0) for t in tops])
        for key, a, b in (("corner_excess", plan, exact), ("corner_missing", exact, plan)):
            # How deep the difference is, not how long: a sliver a wall long
            # and a thousandth thick is a thousandth out.
            over = a.difference(b.buffer(1e-5))
            places = [g for g in getattr(over, "geoms", [over])
                      if g.geom_type == "Polygon" and g.area > 1e-9]
            for g in places:
                depth = max(b.distance(Point(p)) for p in g.exterior.coords)
                at_x, at_y = g.representative_point().coords[0]
                raw[key].append((depth, "%s at (%.2f, %.2f)" % (lid, at_x, at_y)))
            if not places:
                raw[key].append((0.0, lid))
    return {"raw": raw, "missing": missing, "blocked": sorted(set(blocked)),
            "inside_out": inside_out, "counts": counts}


def report(found: dict) -> dict:
    """``measure``'s result as distributions in millimetres, worst named."""
    out: dict = {"counts": found["counts"], "missing": found["missing"],
                 "blocked_openings": found["blocked"], "inside_out": found["inside_out"]}
    for key, rows in found["raw"].items():
        got = distribution([e for e, _who in rows])
        if got:
            e, who = max(rows, key=lambda r: abs(r[0]))
            got["worst_at"] = who
        out[key + "_mm"] = got
    return out


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def build(dxf: str, out: str, blender: Optional[str] = None) -> Tuple[str, str]:
    """Run the offline pipeline on ``dxf`` with ``out`` as its data root."""
    env = dict(os.environ, ARCHX3D_DATA_ROOT=out, ARCHX3D_OFFLINE="1")
    env.pop("GEMINI_API_KEY", None)
    cmd = [sys.executable, os.path.join(ROOT, "main.py"), os.path.abspath(dxf),
           "--offline", "--skip-render"]
    if blender:
        cmd += ["--blender", blender]
    done = subprocess.run(cmd, env=env, cwd=ROOT, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT)
    paths = (os.path.join(out, "data", "building.json"),
             os.path.join(out, "output", "model.glb"))
    if done.returncode or not all(os.path.exists(p) for p in paths):
        sys.stderr.write(done.stdout.decode("utf-8", "replace")[-4000:])
        raise SystemExit("the build failed (exit %d)" % done.returncode)
    return paths


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("building", nargs="?", help="building.json")
    ap.add_argument("glb", nargs="?", help="the model built from it")
    ap.add_argument("--build", metavar="DXF", help="build this drawing first, offline")
    ap.add_argument("--out", help="data root for --build (default: a temporary one)")
    ap.add_argument("--blender", help="Blender to build with")
    ap.add_argument("--tolerance", type=float, default=1.0, help="millimetres (1.0)")
    ap.add_argument("--json", help="write the result here as well")
    args = ap.parse_args(argv)

    temporary = None
    if args.build:
        if not args.out:
            temporary = tempfile.TemporaryDirectory(prefix="archx3d-verify-")
        out = os.path.abspath(args.out or temporary.name)
        os.makedirs(out, exist_ok=True)
        args.building, args.glb = build(args.build, out, args.blender)
    if not (args.building and args.glb):
        ap.error("give building.json and the GLB, or --build a drawing")
    with open(args.building, encoding="utf-8") as fh:
        model = json.load(fh)
    result = report(measure(model, args.glb))
    if temporary:
        temporary.cleanup()

    c = result["counts"]
    print("%d storey(s), %d walls, %d openings, %d face samples"
          % (c["storeys"], c["walls"], c["openings"], c["face_samples"]))
    worst = 0.0
    for key, got in result.items():
        if not key.endswith("_mm") or not got:
            continue
        worst = max(worst, got["max"])
        print("  %-22s median %8.3f  p95 %8.3f  worst %8.3f mm  (%s, n=%d)"
              % (key[:-3].replace("_", " "), got["median"], got["p95"], got["max"],
                 got["worst_at"], got["n"]))
    for title, rows in (("missing", result["missing"]),
                        ("not open", result["blocked_openings"])):
        for row in rows[:10]:
            print("  %s: %s" % (title, row))
        if len(rows) > 10:
            print("  %s: %d more" % (title, len(rows) - 10))
    if result["inside_out"]:
        print("  note: the wall meshes of %s are inside out (every face wound the "
              "wrong way); positions are unaffected" % ", ".join(result["inside_out"]))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=1)
    ok = worst <= args.tolerance and not result["missing"] and not result["blocked_openings"]
    print("%s: worst deviation %.3f mm, tolerance %.3f mm"
          % ("PASS" if ok else "FAIL", worst, args.tolerance))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
