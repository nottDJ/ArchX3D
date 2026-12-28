"""Courtyards, shafts and repeated storeys in a real Blender, read back from the GLB.

Opt-in, like ``test_doors_blender.py``::

    ARCHX3D_RENDER_INTEGRATION=1 python -m pytest tests/test_blender_tower.py -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import numpy as np
import pytest

import shell_cases as cases
from modules import glb_validate
from modules.blender import details, outline
from modules.render.renderer import blender_executable

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import verify_build  # noqa: E402

pytestmark = pytest.mark.skipif(
    os.environ.get("ARCHX3D_RENDER_INTEGRATION") != "1",
    reason="set ARCHX3D_RENDER_INTEGRATION=1 to build towers in a real Blender",
)

BLENDER = blender_executable()
KINDS = {"a": ("living", "LIVING"), "b": ("bathroom", "BATH"), "y": ("balcony", "BALCONY"),
         "c": "courtyard", "s": ("shaft", "LIFT"), "h": ("circulation", "CORRIDOR"),
         "w": "garage"}
#: A garage of its own, and a house round a courtyard with a lift and a balcony.
ROWS = ["w.aaabb",
        "w.acahy",
        "..aaahs"]


def generate(model, where):
    if not BLENDER:
        pytest.skip("Blender is not installed")
    (where / "data").mkdir(parents=True, exist_ok=True)
    (where / "data" / "building.json").write_text(json.dumps(model), encoding="utf-8")
    done = subprocess.run(
        [BLENDER, "--background", "--factory-startup", "--python-exit-code", "1", "--python",
         os.path.join(ROOT, "modules", "blender_generator.py")],
        env=dict(os.environ, ARCHX3D_BASE_DIR=str(where), ARCHX3D_SKIP_PREVIEW="1"),
        capture_output=True, text=True, errors="replace", timeout=900)
    assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]
    return str(where / "output" / "model.glb"), done.stdout


def tower(storeys):
    levels = [cases.storey(ROWS, KINDS, level_id="b1.l%d" % i, index=i,
                           doors=["ah", "bh", "hs", "w."], windows=["a.", "ac", "b."])
              for i in range(2)]
    return cases.repeated(cases.drawing(*levels), storeys - 1)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = {}
    for storeys in (3, 12):
        model = tower(storeys)
        out[storeys] = (model,) + generate(model, tmp_path_factory.mktemp("t%d" % storeys))
    return out


class Scene:
    """The triangles of a GLB by node, in plan axes."""

    def __init__(self, path):
        self.doc, binary = glb_validate.read_glb(path)
        self.nodes = {}
        for n in self.doc["nodes"]:
            if "mesh" not in n:
                continue
            world = verify_build._matrix(n)
            tris = []
            for prim in self.doc["meshes"][n["mesh"]]["primitives"]:
                p = verify_build._accessor(self.doc, binary, prim["attributes"]["POSITION"])
                p = p.astype(float) @ world[:3, :3].T + world[:3, 3]
                p = np.stack([p[:, 0], -p[:, 2], p[:, 1]], axis=1)
                index = verify_build._accessor(self.doc, binary, prim["indices"]).ravel()
                tris.append(p[index.astype(int).reshape(-1, 3)])
            self.nodes[n["name"]] = np.concatenate(tris)

    def above(self, point, names=("",)):
        """Heights at which something flat covers a place in the plan."""
        found = set()
        for name, tris in self.nodes.items():
            if not name.startswith(tuple(names)):
                continue
            for t in tris:
                if np.ptp(t[:, 2]) < 1e-6 and outline.inside(point, t[:, :2].tolist()):
                    found.add(round(float(t[0, 2]), 3))
        return sorted(found)


@pytest.fixture(scope="module")
def scene(built):
    return Scene(built[3][1])


def middle(model, letter, level=0):
    found = model["buildings"][0]["levels"][level]
    item, = [r for r in found["rooms"] + found["spaces"] if r["id"].endswith("." + letter)]
    return tuple(item["centroid"])


def test_the_walls_are_the_models_on_every_storey(built):
    for storeys, (model, glb, _log) in built.items():
        assert glb_validate.validate(glb, model)["ok"]
        found = verify_build.measure(model, glb)
        assert not found["blocked"] and not found["inside_out"] and not found["missing"]
        errors = [abs(e) for rows in found["raw"].values() for e, _who in rows]
        assert len(errors) > 1000 and max(errors) < 1e-4


def test_a_courtyard_has_ground_and_sky_and_nothing_between(built, scene):
    at = scene.above(middle(built[3][0], "c"))
    assert at == [-0.15]


def test_a_shaft_has_one_floor_and_a_roof(built, scene):
    at = scene.above(middle(built[3][0], "s"), ("Floor", "ShaftFloors", "Ceiling", "RoomFloor"))
    assert max(at) == pytest.approx(details.FLOOR_FINISH)
    assert max(scene.above(middle(built[3][0], "s"), ("Roof",))) > 9.0


def test_a_room_has_a_floor_and_a_ceiling_on_every_storey(built, scene):
    at = scene.above(middle(built[3][0], "b"), ("RoomFloor", "Ceiling"))
    for k in range(3):
        assert any(abs(z - (3.0 * k + 0.004)) < 1e-3 for z in at)
    assert any(abs(z - 9.0) < 1e-3 for z in at), "the top ceiling closes its walls"


def test_nothing_but_the_roof_is_a_roof(built, scene):
    for n in scene.doc["nodes"]:
        e = n.get("extras") or {}
        if n["name"].startswith(("Trim", "Guards")):
            assert e["archx3d_kind"] == "structure"
        if n["name"].startswith("Roof"):
            assert e["archx3d_kind"] == "roof"
        if n["name"] == "Ground":
            assert e["archx3d_kind"] == "floor"


def test_lift_doors_open_only_where_the_shaft_has_a_floor(built, scene):
    model = built[3][0]
    lifts = {l["id"]: [o["id"] for o in l["openings"] if ".d2" in o["id"]]
             for l in model["buildings"][0]["levels"]}
    moving = [(n["extras"]["archx3d_level"], n["extras"]["archx3d_opening"])
              for n in scene.doc["nodes"]
              if "archx3d_motion" in (n.get("extras") or {})]
    assert moving.count(("b1.l0", lifts["b1.l0"][0])) == 2
    for lid, (oid,) in lifts.items():
        if lid != "b1.l0":
            assert (lid, oid) not in moving
            assert any(name.startswith("FixedDoors") for name in scene.nodes)


def test_nine_more_storeys_cost_nodes_and_no_meshes(built):
    small, large = (glb_validate.read_glb(built[k][1])[0] for k in (3, 12))
    assert len(large["meshes"]) == len(small["meshes"])
    assert os.path.getsize(built[12][1]) < 1.6 * os.path.getsize(built[3][1])
    levels = [n["extras"]["archx3d_level"] for n in large["nodes"]
              if n["name"].startswith("Walls")]
    assert len(set(levels)) == 12


def test_a_copy_answers_for_its_own_openings_and_rooms(built):
    model, glb, _log = built[12]
    doc, _binary = glb_validate.read_glb(glb)
    names = [n["name"] for n in doc["nodes"]]
    assert len(set(names)) == len(names)
    for level in model["buildings"][0]["levels"]:
        mine = [n["extras"] for n in doc["nodes"]
                if (n.get("extras") or {}).get("archx3d_level") == level["id"]]
        rooms = {e["archx3d_room_id"] for e in mine if "archx3d_room_id" in e}
        assert rooms == {r["id"] for r in level["rooms"]}
        opened = {e["archx3d_opening"] for e in mine if "archx3d_opening" in e}
        assert opened <= {o["id"] for o in level["openings"]} and len(opened) >= 6


def test_a_storey_of_another_height_is_not_shared(tmp_path):
    model = tower(3)
    top = model["buildings"][0]["levels"][-1]
    top["height"] = 3.6
    for w in top["walls"]:
        w["height"] = 3.6
    glb, _log = generate(model, tmp_path)
    assert glb_validate.validate(glb, model)["ok"]
    heights = {n["name"]: n["max"][1] - n["min"][1]
               for n in glb_validate.node_bounds(glb_validate.read_glb(glb)[0])}
    assert heights["Walls." + top["id"]] == pytest.approx(3.6, abs=1e-3)
    assert heights["Walls.b1.l1"] == pytest.approx(3.0, abs=1e-3)
