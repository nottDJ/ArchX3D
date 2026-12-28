"""A building issued as one drawing per floor, through the wizard's API.

What :mod:`modules.recon.multifile` makes of a set of files is tested in
``test_multifile.py``. These tests hold the project around it: that the files
are kept as they came, that the client is told which floor each one is, that
what the user settles is what is analysed and built, and that a project with a
single drawing is exactly what it was before there could be several.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "modules"))

from test_api_integrity import APARTMENT, _wait, api  # noqa: E402,F401
from test_multifile import plan  # noqa: E402,F401

FAILURES = os.path.join(ROOT, "tests", "fixtures", "failures")


def upload(paths, field="files"):
    return [(field, (os.path.basename(p), open(p, "rb").read())) for p in paths]


def create(client, paths, **expect):
    response = client.post("/api/projects", files=upload(paths))
    assert response.status_code == expect.get("status", 200), response.text
    return response.json()


def rows(manifest):
    return [(d["name"], [f["name"] for f in d["floors"]], d["source"], d["status"])
            for d in manifest["drawings"]]


@pytest.fixture
def three(plan):
    return [plan("roof plan.dxf", unit=6, dx=300), plan("02_first_floor.dxf", unit=1),
            plan("house.dxf", titled="GROUND FLOOR PLAN")]


def analyse(client, project_api, project, **options):
    response = client.post(f"/api/projects/{project}/analyse", json=options)
    assert response.status_code == 200, response.text
    return _wait(project_api.JOBS.get(response.json()["job_id"]))


# ---------------------------------------------------------------------------
# Creating
# ---------------------------------------------------------------------------

def test_several_files_make_one_project_with_its_floors_told(api, three):
    client, project_api, _ = api
    made = create(client, three)
    assert rows(made) == [
        ("house.dxf", ["Ground floor"], "title", "used"),
        ("02_first_floor.dxf", ["First floor"], "file name", "used"),
        ("roof plan.dxf", ["Roof"], "file name", "used")]
    assert [d["unit"] for d in made["drawings"]] == ["millimetres", "inches", "metres"]
    assert [d["size"] for d in made["drawings"]] == [[12.23, 9.23]] * 3
    assert [d["rooms"] for d in made["drawings"]] == [5, 5, 5]
    assert made["drawings_ready"] is True and made["rejected"] == []
    assert made["dxf"]["filename"] == "house.dxf" and made["stage"] == "dxf_uploaded"
    assert made["name"] == "Building from 3 drawings"
    # The files themselves, untouched.
    root = project_api.project_dir(made["project_id"])
    for path in three:
        with open(path, "rb") as want, \
                open(os.path.join(root, os.path.basename(path).replace(" ", "_")), "rb") as got:
            assert got.read() == want.read()


@pytest.mark.parametrize("field", ["file", "files"])
def test_one_file_is_the_project_it_always_was(api, field):
    client, project_api, _ = api
    response = client.post("/api/projects", files=upload([APARTMENT], field))
    assert response.status_code == 200
    manifest = response.json()
    assert set(manifest) == {"project_id", "created_at", "dxf", "images", "stage", "name"}
    assert manifest["dxf"] == {"filename": "apartment.dxf",
                               "bytes": os.path.getsize(APARTMENT)}
    detail = client.get(f"/api/projects/{manifest['project_id']}").json()
    assert "drawings" not in detail and detail["drawings_changed"] is False


def test_no_file_at_all_is_a_422_as_before(api):
    client, project_api, _ = api
    assert client.post("/api/projects").status_code == 422
    assert os.listdir(project_api.PROJECTS_DIR) == []


def test_a_file_of_the_wrong_kind_is_named_and_the_rest_kept(api, three, tmp_path):
    client, _, _ = api
    notes = tmp_path / "notes.pdf"
    notes.write_bytes(b"%PDF-1.4")
    empty = tmp_path / "empty.dxf"
    empty.write_bytes(b"")
    made = create(client, [*three, str(notes), str(empty)])
    assert len(made["drawings"]) == 3
    assert [r["filename"] for r in made["rejected"]] == ["notes.pdf", "empty.dxf"]


def test_nothing_usable_leaves_no_project_behind(api, tmp_path):
    client, project_api, _ = api
    for name in ("a.pdf", "b.txt"):
        (tmp_path / name).write_bytes(b"x")
    create(client, [str(tmp_path / "a.pdf"), str(tmp_path / "b.txt")], status=400)
    assert os.listdir(project_api.PROJECTS_DIR) == []


def test_two_files_of_one_name_are_both_kept(api, plan, tmp_path):
    client, project_api, _ = api
    first = plan("plan.dxf", titled="GROUND FLOOR PLAN")
    with open(first, "rb") as fh:
        ground = fh.read()
    os.remove(first)
    with open(plan("plan.dxf", titled="FIRST FLOOR PLAN"), "rb") as fh:
        upper = fh.read()
    response = client.post("/api/projects", files=[
        ("files", ("plan.dxf", ground)), ("files", ("plan.dxf", upper))])
    made = response.json()
    assert [(d["filename"], d["floors"][0]["name"]) for d in made["drawings"]] == [
        ("plan.dxf", "Ground floor"), ("plan_2.dxf", "First floor")]


# ---------------------------------------------------------------------------
# Changing the set
# ---------------------------------------------------------------------------

def test_a_second_drawing_turns_a_project_into_a_set_and_back(api, plan):
    client, _, _ = api
    made = client.post("/api/projects", files=upload(
        [plan("GF.dxf", titled="GROUND FLOOR PLAN")], "file")).json()
    project = made["project_id"]
    added = client.post(f"/api/projects/{project}/drawings",
                        files=upload([plan("FF.dxf")])).json()
    assert rows(added["manifest"]) == [("GF.dxf", ["Ground floor"], "title", "used"),
                                       ("FF.dxf", ["First floor"], "file name", "used")]
    assert added["manifest"]["name"] == "GF", "a name already given is kept"
    back = client.put(f"/api/projects/{project}/drawings",
                      json={"drawings": [{"filename": "FF.dxf"}]}).json()
    assert "drawings" not in back
    assert back["dxf"]["filename"] == "FF.dxf"


def test_the_users_floors_win_over_the_drawings(api, three):
    client, project_api, _ = api
    project = create(client, three)["project_id"]
    settled = client.put(f"/api/projects/{project}/drawings", json={"drawings": [
        {"filename": "02_first_floor.dxf", "floors": [0]},
        {"filename": "house.dxf", "floors": [1]},
        {"filename": "roof_plan.dxf"}]}).json()
    assert rows(settled) == [
        ("02_first_floor.dxf", ["Ground floor"], "you", "used"),
        ("house.dxf", ["First floor"], "you", "used"),
        ("roof plan.dxf", ["Roof"], "file name", "used")]
    assert [d["chosen"] for d in settled["drawings"]] == [True, True, False]
    assert analyse(client, project_api, project).status == "READY_FOR_REVIEW"
    review = client.get(f"/api/projects/{project}/review").json()
    assert [(p["name"], p["drawing"]) for p in review["floors"]["plans"]] == [
        ("Ground floor", "02_first_floor.dxf"), ("First floor", "house.dxf"),
        ("Roof", "roof plan.dxf")]
    assert review["floors"]["settled"] is True


def test_a_set_with_a_floor_in_doubt_is_not_analysed(api, plan):
    client, _, _ = api
    made = create(client, [plan("a.dxf", titled="FIRST FLOOR PLAN"),
                           plan("b.dxf", titled="FIRST FLOOR PLAN", dx=4)])
    assert made["drawings_ready"] is False
    assert {d["status"] for d in made["drawings"]} == {"problem"}
    refused = client.post(f"/api/projects/{made['project_id']}/analyse", json={})
    assert refused.status_code == 400
    assert "a.dxf and b.dxf are both first floor" in refused.json()["detail"]


def test_a_file_with_no_plan_says_so_where_it_is_listed(api, plan):
    client, _, _ = api
    made = create(client, [plan("GF.dxf"), os.path.join(FAILURES, "f03_text_only.dxf")])
    bad = next(d for d in made["drawings"] if d["name"] == "f03_text_only.dxf")
    assert bad["status"] == "problem" and "No floor plan could be read" in bad["reason"]
    left = client.put(f"/api/projects/{made['project_id']}/drawings", json={"drawings": [
        {"filename": "GF.dxf"}, {"filename": "f03_text_only.dxf", "include": False}]}).json()
    assert left["drawings_ready"] is True
    assert [d["status"] for d in left["drawings"]] == ["used", "left out"]


@pytest.mark.parametrize("sent", [
    None, [], "GF.dxf", [{"filename": "../../manifest.json"}], [{"filename": "other.dxf"}],
    [{"filename": "GF.dxf"}, {"filename": "GF.dxf"}],
    [{"filename": "GF.dxf", "floors": "first"}], [{"filename": "GF.dxf", "floors": [0.3]}],
    [{"filename": "GF.dxf", "floors": [True]}], [{"filename": "GF.dxf", "floors": []}],
    [{"filename": "GF.dxf", "floors": [1, 1]}], [{"filename": "GF.dxf", "include": "yes"}]])
def test_a_malformed_set_is_refused_and_changes_nothing(api, plan, sent):
    client, _, _ = api
    project = create(client, [plan("GF.dxf"), plan("FF.dxf")])["project_id"]
    before = client.get(f"/api/projects/{project}").json()
    assert client.put(f"/api/projects/{project}/drawings",
                      json={"drawings": sent}).status_code == 400
    assert client.get(f"/api/projects/{project}").json() == before


def test_unknown_projects_are_404(api):
    client, _, _ = api
    assert client.put("/api/projects/abc/drawings",
                      json={"drawings": [{"filename": "a.dxf"}]}).status_code == 404
    assert client.post("/api/projects/abc/drawings",
                       files=upload([APARTMENT])).status_code == 404


# ---------------------------------------------------------------------------
# Analysis and build
# ---------------------------------------------------------------------------

def test_the_build_is_given_the_drawings_and_floors_that_were_analysed(api, three, monkeypatch):
    client, project_api, _ = api
    project = create(client, three)["project_id"]
    assert analyse(client, project_api, project, wall_height=3.2).status == "READY_FOR_REVIEW"
    seen = {}

    def run(job, command, *, cwd, env=None, timeout=None):
        seen["command"] = command
        for name in ("model.glb", "scene.blend"):
            with open(os.path.join(cwd, "output", name), "wb") as fh:
                fh.write(b"x")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(project_api, "_run_child", run)
    monkeypatch.setattr(project_api, "_blender_available", lambda: True)
    response = client.post(f"/api/projects/{project}/generate", json={})
    assert _wait(project_api.JOBS.get(response.json()["job_id"])).status == "COMPLETED"
    command = seen["command"]
    files = [os.path.basename(c) for c in command if c.endswith(".dxf")]
    assert files == ["house.dxf", "02_first_floor.dxf", "roof_plan.dxf"]
    titles = json.loads(command[command.index("--floor-titles") + 1])
    assert titles == [
        {"name": "house.dxf", "title": None, "source": None},
        {"name": "02_first_floor.dxf", "title": "FIRST FLOOR PLAN", "source": "file name"},
        {"name": "roof plan.dxf", "title": "ROOF PLAN", "source": "file name"}]

    # main.py, given exactly that, reads the building the review was made from.
    sys.path.insert(0, ROOT)
    import main
    from recon import multifile
    paths = [c for c in command if c.endswith(".dxf")]
    drawing = multifile.reconstruct(
        main.floor_drawings(paths, files, titles=titles), wall_height=3.2)
    with open(os.path.join(project_api.project_dir(project), "data", "building.json"),
              encoding="utf-8") as fh:
        reviewed = json.load(fh)
    built = json.loads(json.dumps(drawing.as_dict()))
    assert built["buildings"] == reviewed["buildings"]


def test_changed_drawings_must_be_analysed_before_building(api, three):
    client, project_api, _ = api
    project = create(client, three)["project_id"]
    analyse(client, project_api, project)
    client.put(f"/api/projects/{project}/drawings", json={"drawings": [
        {"filename": "house.dxf"}, {"filename": "02_first_floor.dxf"}]})
    assert client.get(f"/api/projects/{project}").json()["drawings_changed"] is True
    refused = client.post(f"/api/projects/{project}/generate", json={})
    assert refused.status_code == 400 and "Analyse them again" in refused.json()["detail"]
    root = project_api.project_dir(project)
    assert os.path.exists(os.path.join(root, "roof_plan.dxf")), "the review still rests on it"
    assert analyse(client, project_api, project).status == "READY_FOR_REVIEW"
    assert client.get(f"/api/projects/{project}").json()["drawings_changed"] is False
    assert not os.path.exists(os.path.join(root, "roof_plan.dxf"))


def test_restoring_a_review_brings_back_the_drawings_it_was_made_from(api, three):
    client, project_api, _ = api
    project = create(client, three)["project_id"]
    analyse(client, project_api, project)
    room = client.get(f"/api/projects/{project}/review").json()["rooms"][0]["id"]
    client.post(f"/api/projects/{project}/edits", json={"room_types": {room: "office"}})
    client.put(f"/api/projects/{project}/drawings",
               json={"drawings": [{"filename": "house.dxf"}]})
    assert analyse(client, project_api, project, replace_edits=True).status == "READY_FOR_REVIEW"
    assert len(client.get(f"/api/projects/{project}/review").json()["levels"]) == 1
    assert "drawings" not in client.get(f"/api/projects/{project}").json()

    restored = client.post(f"/api/projects/{project}/review/restore").json()
    assert [l["name"] for l in restored["levels"]] == ["Ground floor", "First floor", "Roof"]
    detail = client.get(f"/api/projects/{project}").json()
    assert len(detail["drawings"]) == 3 and detail["drawings_changed"] is False
    root = project_api.project_dir(project)
    assert all(os.path.exists(os.path.join(root, d["filename"])) for d in detail["drawings"])
    # And back again: the two change places, drawings and all.
    client.post(f"/api/projects/{project}/review/restore")
    detail = client.get(f"/api/projects/{project}").json()
    assert "drawings" not in detail and detail["drawings_changed"] is False


def test_a_project_analysed_before_this_existed_still_builds(api, plan):
    """No ``analysed_dxf`` in its manifest: that alone must not call it changed."""
    client, project_api, _ = api
    project = client.post("/api/projects", files=upload([APARTMENT], "file")).json()["project_id"]
    analyse(client, project_api, project)

    def forget(manifest):
        manifest.pop("analysed_dxf")
        manifest.pop("analysed_drawings", None)
    project_api.update_manifest(project, forget)
    assert client.get(f"/api/projects/{project}").json()["drawings_changed"] is False
    client.post(f"/api/projects/{project}/drawings", files=upload([plan("FF.dxf")]))
    assert client.get(f"/api/projects/{project}").json()["drawings_changed"] is True


def test_floors_taken_from_the_order_are_asked_about_until_confirmed(api, plan):
    client, project_api, _ = api
    project = create(client, [plan("a.dxf"), plan("b.dxf", unit=6)])["project_id"]
    analyse(client, project_api, project)
    floors = client.get(f"/api/projects/{project}/review").json()["floors"]
    assert floors["settled"] is False
    assert "order the files" in floors["message"]
    analyse(client, project_api, project, storeys=floors["buildings"])
    floors = client.get(f"/api/projects/{project}/review").json()["floors"]
    assert floors["settled"] is True


# ---------------------------------------------------------------------------
# A storey that repeats another
# ---------------------------------------------------------------------------

def test_repeated_storeys_are_one_plan_and_every_level_is_listed(api, plan):
    """Hand-made: the storeys of ``building.json`` as the contract writes them."""
    client, project_api, _ = api
    project = create(client, [plan("GF.dxf"), plan("FF.dxf")])["project_id"]
    analyse(client, project_api, project)
    path = os.path.join(project_api.project_dir(project), "data", "building.json")
    with open(path, encoding="utf-8") as fh:
        model = json.load(fh)
    levels = model["buildings"][0]["levels"]
    original = levels[1]
    for n in range(2, 10):
        copied = json.loads(json.dumps(original))
        copied.update(id="b1.l%d" % n, index=n, elevation=3.0 * n, repeats=original["id"],
                      name="Level %d" % n)
        for room in copied["rooms"]:
            room["id"] = "%s@%d" % (room["id"], n)
        levels.append(copied)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(model, fh)
    review = client.get(f"/api/projects/{project}/review").json()
    assert len(review["levels"]) == 10
    assert [l["repeats"] for l in review["levels"]] == [None, None] + [original["id"]] * 8
    assert [len(p["copies"]) for p in review["floors"]["plans"]] == [0, 8]
    assert review["floors"]["buildings"] == [["s1", "s2"]]


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,says,step", [
    ("f03_text_only.dxf", "There is no floor plan in this drawing", "external reference"),
    ("f06_corrupt.dxf", "This file cannot be read", "RECOVER"),
    ("f08_unsupported_entities.dxf", "holds a 3D model", "2D plan"),
    ("f04_furniture_only.dxf", "No walls were found", "layers with the walls"),
    ("f11_incomplete_walls.dxf", "The walls do not close into rooms", "switched on"),
])
def test_a_refused_drawing_says_what_is_wrong_and_what_to_do(api, name, says, step):
    client, project_api, _ = api
    project = client.post("/api/projects", files=upload(
        [os.path.join(FAILURES, name)], "file")).json()["project_id"]
    job = analyse(client, project_api, project)
    assert job.status == "FAILED"
    assert says in job.error
    told = job.to_dict()["result"]["refusal"]
    assert says in told["title"] and any(step in s for s in told["steps"]), told
    assert told["detail"], "the engine's own words are kept"
    # Still there after a restart, when the job itself is forgotten.
    assert client.get(f"/api/projects/{project}").json()["last_job"]["refusal"] == told


def test_a_failure_nobody_described_is_passed_on():
    from recon import explain
    told = explain.refusal(["the moon is in the wrong phase"])
    assert told["reason"] == "The moon is in the wrong phase."
    assert explain.refusal([])["reason"]
