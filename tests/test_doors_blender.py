"""Doors and windows in a real Blender, and in the GLB and .blend it writes.

Opt-in, like ``test_render_blender.py``::

    ARCHX3D_RENDER_INTEGRATION=1 python -m pytest tests/test_doors_blender.py -v

The generator is run as main.py runs it. Each leaf is then found in the exported
GLB and its hinge, its shut span and its free edge when opened are measured
against the model, by ``door_cases.measure``, which knows the contract and not
the builder. The saved .blend is opened with scripts disabled and its doors are
opened by their sliders.
"""

from __future__ import annotations

import json
import math
import os
import struct
import subprocess

import pytest

import door_cases as cases
from modules import glb_validate
from modules.blender_build import CEILING_DROP, Shell, iter_levels
from modules.render.renderer import blender_executable

pytestmark = pytest.mark.skipif(
    os.environ.get("ARCHX3D_RENDER_INTEGRATION") != "1",
    reason="set ARCHX3D_RENDER_INTEGRATION=1 to build doors in a real Blender",
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")
BLENDER = blender_executable()

#: A tenth of a millimetre: single-precision rounding at the far end of a
#: sheet 400 m wide is a third of that.
WORST_MM = 0.1


def run_blender(args, **env):
    done = subprocess.run([BLENDER, "--background", "--factory-startup"] + args,
                          env=dict(os.environ, **env), capture_output=True, text=True,
                          errors="replace", timeout=900)
    assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]
    return done.stdout


def generate(model, where):
    """Build a model exactly as main.py does; the folder it was built in."""
    if not BLENDER:
        pytest.skip("Blender is not installed")
    (where / "data").mkdir(parents=True, exist_ok=True)
    (where / "data" / "building.json").write_text(json.dumps(model), encoding="utf-8")
    log = run_blender(["--python-exit-code", "1", "--python",
                       os.path.join(ROOT, "modules", "blender_generator.py")],
                      ARCHX3D_BASE_DIR=str(where), ARCHX3D_SKIP_PREVIEW="1")
    assert "[WARN] No 'open'" not in log
    return where


def fixture_model(*parts):
    from modules.recon.pipeline import reconstruct
    drawing = reconstruct(os.path.join(FIXTURES, *parts), wall_height=3.0)
    return cases.add_leaves(json.loads(json.dumps(drawing.as_dict())))


@pytest.fixture(scope="module")
def every_case(tmp_path_factory):
    model = cases.building()
    return model, generate(model, tmp_path_factory.mktemp("cases"))


def glb(where):
    return str(where / "output" / "model.glb")


def check(model, where):
    report = cases.measure(glb(where), model)
    assert max(report["worst_mm"].values()) < WORST_MM, report["worst_mm"]
    valid = glb_validate.validate(glb(where), model)
    assert valid["ok"], valid["errors"]
    assert valid["checks"]["moving_leaves"] == report["leaves"]
    return report


def test_every_hinge_side_and_direction_on_both_storeys(every_case):
    report = check(*every_case)
    assert set(report["per_level"]) == {"b1.l0", "b1.l1"}
    assert len(set(report["per_level"].values())) == 1, "the storeys are alike"
    assert all(report["openings"][("b1.l1", "s%d_%d" % (k, j))] == 1
               for k in range(8) for j in range(4))


@pytest.mark.parametrize("parts", [("doors", "d01_jamb_doors.dxf"),
                                   ("doors", "d02_symbol_blocks.dxf"),
                                   ("plans", "t14_rotated.dxf"),
                                   ("multi", "m05_two_storey_titled.dxf")],
                         ids=lambda p: p[1][:-4])
def test_a_reconstructed_plan(parts, tmp_path):
    model = fixture_model(*parts)
    report = check(model, generate(model, tmp_path))
    levels = [l["id"] for _b, l in iter_levels(model)]
    assert set(report["per_level"]) == set(levels), "leaves on every storey"


def test_a_written_storey_height_reaches_the_ceiling_too(tmp_path):
    """The walls took the height the drawing states; the ceiling did not."""
    model = fixture_model("multi", "m05_two_storey_titled.dxf")
    ground, first = model["buildings"][0]["levels"]
    ground["height"] = 3.6
    first["elevation"] = 3.6
    for wall in ground["walls"]:
        wall["height"] = 3.6
    generate(model, tmp_path)
    doc, _binary = glb_validate.read_glb(glb(tmp_path))
    nodes = {n["name"]: n for n in glb_validate.node_bounds(doc)}
    # The ground floor's ceiling is under the slab of the floor above, whose
    # surface is where the storey ends; the top one closes its walls.
    for level, top, under in ((ground, 3.6, CEILING_DROP), (first, 3.6 + 3.0, 0.0)):
        ceiling = next(n for name, n in nodes.items()
                       if name.startswith("Ceiling") and name.endswith(level["id"]))
        walls = nodes["Walls." + level["id"]]
        assert ceiling["min"][1] == pytest.approx(top - under, abs=1e-3), level["id"]
        assert walls["max"][1] == pytest.approx(top, abs=1e-3), level["id"]
    # Nothing of the ground floor's stands above the floor people walk on.
    assert next(n for name, n in nodes.items() if name.startswith("Ceiling")
                and name.endswith(ground["id"]))["max"][1] < 3.6


def test_a_stair_is_built_where_its_risers_are_drawn(tmp_path):
    """Every tread at its height, up through an opening in the floor above."""
    from modules.recon.pipeline import reconstruct
    from test_recon_stairs import house
    path = house(tmp_path / "s.dxf", notes=[("UP", (6.9, 4.3))])
    model = json.loads(json.dumps(reconstruct(path, wall_height=3.0).as_dict()))
    ground, first = model["buildings"][0]["levels"]
    stair, = ground["stairs"]
    generate(model, tmp_path)
    doc, binary = glb_validate.read_glb(glb(tmp_path))
    assert glb_validate.validate(glb(tmp_path), model)["ok"]

    def points(name):
        node, = [n for n in doc["nodes"] if n["name"] == name]
        found = set()
        for prim in doc["meshes"][node["mesh"]]["primitives"]:
            acc = doc["accessors"][prim["attributes"]["POSITION"]]
            view = doc["bufferViews"][acc["bufferView"]]
            at = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
            flat = struct.unpack_from("<%df" % (3 * acc["count"]), binary, at)
            t = node.get("translation", [0, 0, 0])
            found |= {(flat[i] + t[0], -(flat[i + 2] + t[2]), flat[i + 1] + t[1])
                      for i in range(0, len(flat), 3)}
        return found

    def has(cloud, want):
        return min(math.dist(want, p) for p in cloud) * 1000 < WORST_MM

    treads = points("Stair." + stair["id"])
    for step in stair["steps"]:
        for x, y in step["polygon"]:
            assert has(treads, (x, y, step["top"]))
    floor = points("Floor." + first["id"])
    dx, dy = first["placement"]
    assert first["floor_cuts"]["part:0"]
    for x, y in stair["void"]:
        assert has(floor, (x, y, first["elevation"])), "the opening's corner"
    assert (dx, dy) != (0.0, 0.0)


def test_the_nodes_say_what_the_viewer_needs(every_case):
    _model, where = every_case
    doc = cases.read_glb(glb(where))
    leaves = cases.leaves_of(doc)
    assert len({l["name"] for l in leaves}) == len(leaves), "ids repeat; names do not"
    for l in leaves:
        e = l["extras"]
        assert e["archx3d_kind"] == "opening"
        assert e["archx3d_building"] == "b1" and e["archx3d_level"] in ("b1.l0", "b1.l1")
        assert e["archx3d_elevation"] == (3.0 if e["archx3d_level"] == "b1.l1" else 0.0)
        assert e["archx3d_part"] == ("window_sash" if l["name"].startswith("Window.")
                                     else "door_leaf")
        assert l["name"].startswith(("Door.", "Window."))
        assert e["archx3d_opening"] in l["name"]
        assert e["archx3d_motion_source"] in ("drawn", "assumed")
        amounts = [k for k in glb_validate.MOTIONS.values() if k in e]
        assert amounts == [glb_validate.MOTIONS[e["archx3d_motion"]]]
        if e["archx3d_motion"] == "overhead":
            assert abs(e["archx3d_tilt_deg"]) == 90.0
            assert e["archx3d_lift_m"] == pytest.approx(l["height"], abs=1e-5)
        else:
            assert "archx3d_tilt_deg" not in e
        assert "open" not in e, "the .blend's slider is not for the viewer"
    parts = [n for n in doc["nodes"] if "archx3d_part" not in (n.get("extras") or {})
             and (n.get("extras") or {}).get("archx3d_kind") == "opening"]
    assert {n["name"].split(".")[0] for n in parts} == {"OpeningFrames", "Glazing"}


def test_an_overhead_door_stays_below_its_frame_and_goes_inwards(every_case):
    """Every corner of the exported leaf, all the way from shut to open."""
    model, where = every_case
    doc, _binary = glb_validate.read_glb(glb(where))
    place = glb_validate.placer(doc)
    levels = {l["id"]: l for _b, l in iter_levels(model)}
    seen = 0
    for i, node in enumerate(doc["nodes"]):
        e = node.get("extras") or {}
        if e.get("archx3d_motion") != "overhead":
            continue
        seen += 1
        level = levels[e["archx3d_level"]]
        o, = [o for o in level["openings"] if o["id"] == e["archx3d_opening"]]
        # The wall runs along +X, so across it is plan y, which is glTF -z.
        wall_y = [w for w in level["walls"] if w["id"] == o["wall_id"]][0]["start"][1] \
            + level["placement"][1]
        inwards = 1 if o["leaves"][0]["side"] == "left" else -1
        head = level["elevation"] + o["height"] - 0.035
        lo, hi = glb_validate.local_bounds(doc, node)
        for step in range(51):
            t = step / 50.0
            a = math.radians(e["archx3d_tilt_deg"] * t)
            rise = e["archx3d_lift_m"] * (1.0 - math.cos(abs(a)))
            corners = [place(i, (x, rise + y * math.cos(a) - z * math.sin(a),
                                 y * math.sin(a) + z * math.cos(a)))
                       for x in (lo[0], hi[0]) for y in (lo[1], hi[1])
                       for z in (lo[2], hi[2])]
            assert max(c[1] for c in corners) < head - 0.0025
            assert min(c[1] for c in corners) > level["elevation"] + 0.004
            across = [(-c[2] - wall_y) * inwards for c in corners]
            assert min(across) > -o["thickness"] / 2, "never outside the wall"
        assert min(c[1] for c in corners) > head - 0.05, "lies flat under the head"
        assert max(across) > 0.95 * hi[1]
    assert seen == 4


def test_nothing_is_animated_but_the_camera(every_case):
    doc = cases.read_glb(glb(every_case[1]))
    moving = {c["target"]["node"] for a in doc.get("animations", []) for c in a["channels"]}
    assert not any("archx3d_motion" in (doc["nodes"][i].get("extras") or {}) for i in moving)


def test_the_holes_in_the_wall_mesh_are_the_models(every_case):
    """Every corner of every hole is a vertex of the exported wall."""
    model, where = every_case
    doc, binary = glb_validate.read_glb(glb(where))
    for _b, level in iter_levels(model):
        node, = [n for n in doc["nodes"] if n["name"] == "Walls." + level["id"]]
        points = set()
        for prim in doc["meshes"][node["mesh"]]["primitives"]:
            acc = doc["accessors"][prim["attributes"]["POSITION"]]
            view = doc["bufferViews"][acc["bufferView"]]
            at = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
            flat = struct.unpack_from("<%df" % (3 * acc["count"]), binary, at)
            t = node.get("translation", [0, 0, 0])
            points |= {(flat[i] + t[0], -(flat[i + 2] + t[2]), flat[i + 1] + t[1])
                       for i in range(0, len(flat), 3)}
        shell = Shell(level, 3.0)
        px, py = level["placement"]
        for wid, holes in shell.holes.items():
            wall = shell.by_id[wid]
            half = wall["thickness"] / 2
            for h in holes:
                for u in (h.u0, h.u1):
                    for v in (-half, half):
                        (x, y), = shell.place(wall, [(u, v)])
                        for z in (h.z0, h.z1):
                            want = (x + px, y + py, z + level["elevation"])
                            near = min(math.dist(want, p) for p in points)
                            assert near * 1000 < WORST_MM


def test_a_door_out_of_its_opening_is_reported(every_case):
    """The build's own check has to notice, or it is no check."""
    model, where = every_case
    doc, _binary = glb_validate.read_glb(glb(where))
    storeys = [(b, l) for b in model["buildings"] for l in b["levels"]]
    assert not glb_validate.check_leaves(doc, storeys)[1]
    node = next(n for n in doc["nodes"] if n["name"].startswith("Door."))
    node["translation"][0] += 0.05
    _found, problems = glb_validate.check_leaves(doc, storeys)
    assert len(problems) == 1 and node["name"] in problems[0]


OPENER = """
import bpy, json, sys
from mathutils import Vector
out = {"autoexec": bpy.app.autoexec_fail, "leaves": {}}
leaves = [o for o in bpy.data.objects if "archx3d_motion" in o]
def edge(o):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    m = o.evaluated_get(depsgraph).matrix_world
    w = max(c[0] for c in o.bound_box)
    h = max(c[2] for c in o.bound_box)
    return [list(m @ Vector(p)) for p in ((0, 0, 0), (w, 0, 0), (0, 0, h))]
for o in leaves:
    out["leaves"][o.name] = {"shut": edge(o), "at": o["open"],
        "simple": all(f.driver.is_simple_expression for f in o.animation_data.drivers),
        "valid": all(f.driver.is_valid for f in o.animation_data.drivers)}
for value in (1.0, 0.5, 0.0):
    for o in leaves:
        o["open"] = value
        o.update_tag()
    bpy.context.view_layer.update()
    for o in leaves:
        out["leaves"][o.name][str(value)] = edge(o)
print("RESULT" + json.dumps(out))
"""


def test_the_sliders_open_the_doors_with_scripts_disabled(every_case, tmp_path):
    _model, where = every_case
    script = tmp_path / "open.py"
    script.write_text(OPENER, encoding="utf-8")
    log = run_blender(["--disable-autoexec", str(where / "output" / "scene.blend"),
                       "--python-exit-code", "1", "--python", str(script)])
    line, = [l for l in log.splitlines() if l.startswith("RESULT")]
    got = json.loads(line[len("RESULT"):])
    assert not got["autoexec"], "Blender refused to run something in the file"
    leaves = {l["name"]: l for l in cases.leaves_of(cases.read_glb(glb(where)))}
    assert set(got["leaves"]) == set(leaves)
    for name, seen in got["leaves"].items():
        want = leaves[name]
        assert seen["at"] == 0.0 and seen["simple"] and seen["valid"], name
        for key, hinge, free in (("shut", want["hinge"], want["shut"]),
                                 ("1.0", want["parked"], want["open"]),
                                 ("0.0", want["hinge"], want["shut"])):
            assert math.dist(seen[key][0], hinge) * 1000 < WORST_MM, (name, key)
            assert math.dist(seen[key][1], free) * 1000 < WORST_MM, (name, key)
        assert math.dist(seen["0.5"][1], want["shut"]) > 0.1, "half open is part way"
        if want["extras"]["archx3d_motion"] == "overhead":
            for key, head in zip(("shut", "0.5", "1.0"), want["head"]):
                assert math.dist(seen[key][2], head) * 1000 < WORST_MM, (name, key)
