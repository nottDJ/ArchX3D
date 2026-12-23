"""
Hostile and unusual inputs found in the adversarial review, held fixed.

* A project id that walks out of ``projects/`` must not reach a file there
  (``GET /api/projects/{id}/model.glb`` skipped the id check every other
  route makes).
* Long-running endpoints must be sync so FastAPI runs them in its threadpool;
  as ``async def`` a one-shot build froze the server for its whole duration.
* Malformed options are a 400 up front, not a job that fails minutes later.
* A plan drawn only in paper space is read from the layout, with a warning,
  instead of being refused as empty.
"""

import inspect
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "modules"))


@pytest.fixture
def api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import server

    projects = tmp_path / "data" / "projects"
    projects.mkdir(parents=True)
    monkeypatch.setattr(server.project_api, "PROJECTS_DIR", str(projects))
    return TestClient(server.app), server, projects


def test_model_route_refuses_ids_that_leave_the_projects_directory(api):
    client, _server, projects = api
    decoy = projects.parent / "outside" / "output"
    decoy.mkdir(parents=True)
    (decoy / "model.glb").write_bytes(b"glTF secret")

    for bad in ("..%5Coutside", "..%5C..%5Cdata%5Coutside", "..", "a.b"):
        response = client.get(f"/api/projects/{bad}/model.glb")
        assert response.status_code in (400, 404), bad
        assert b"secret" not in response.content


def test_long_running_endpoints_do_not_block_the_event_loop():
    import server

    for endpoint in (server.generate_model, server.create_project, server.capabilities):
        assert not inspect.iscoroutinefunction(endpoint), endpoint.__name__


def test_malformed_options_are_a_400(api):
    client, server, _ = api
    project = server.project_api.create_project()["project_id"]
    with open(os.path.join(ROOT, "tests", "fixtures", "apartment.dxf"), "rb") as fh:
        server.project_api.attach_dxf(project, "plan.dxf", fh.read())

    for body in ({"wall_height": "tall"}, {"wall_height": 500}, {"scale": -1},
                 {"skip_render": "yes"}, {"model": 3}):
        response = client.post(f"/api/projects/{project}/analyse", json=body)
        assert response.status_code == 400, body
        assert "option" in response.json()["detail"]


def test_unknown_lighting_is_a_400_and_a_known_one_is_saved(api):
    client, server, _ = api
    project = server.project_api.create_project()["project_id"]
    data = os.path.join(server.project_api.project_dir(project), "data")
    with open(os.path.join(data, "scene_graph.json"), "w", encoding="utf-8") as fh:
        json.dump({}, fh)  # enough for the "analysed" check; the job itself is not awaited

    response = client.post(f"/api/projects/{project}/generate", json={"lighting": "disco"})
    assert response.status_code == 400
    assert "daylight" in response.json()["detail"]
    assert not os.path.exists(os.path.join(data, "lighting.json"))


def test_capabilities_describe_dxf_dwg_and_blender(api):
    client, _server, _ = api
    body = client.get("/api/capabilities").json()
    assert ".dxf" in body["formats"]
    assert set(body["dwg"]) == {"available", "converter", "path", "help"}
    assert set(body["blender"]) == {"available", "path", "help"}


def test_a_plan_drawn_only_in_paper_space_is_read(tmp_path):
    import ezdxf

    from modules.recon.pipeline import reconstruct

    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    sheet = doc.layout("Layout1")
    t = 0.2
    for ring in ([(0, 0), (10, 0), (10, 8), (0, 8)], [(t, t), (10 - t, t), (10 - t, 8 - t), (t, 8 - t)]):
        sheet.add_lwpolyline(ring, close=True, dxfattribs={"layer": "A-WALL"})
    sheet.add_line((5, t), (5, 8 - t), dxfattribs={"layer": "A-WALL"})
    sheet.add_line((5 + t, t), (5 + t, 8 - t), dxfattribs={"layer": "A-WALL"})
    path = str(tmp_path / "paper.dxf")
    doc.saveas(path)

    drawing = reconstruct(path)
    assert drawing.summary()["rooms"] == 2
    assert any("paper-space" in w for w in drawing.warnings)


def test_model_space_is_still_preferred_over_paper_space(tmp_path):
    """A normal drawing's paper space (title block, border) must not replace
    the plan in model space."""
    import ezdxf

    from modules.recon.pipeline import reconstruct

    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    t = 0.2
    for ring in ([(0, 0), (10, 0), (10, 8), (0, 8)], [(t, t), (10 - t, t), (10 - t, 8 - t), (t, 8 - t)]):
        doc.modelspace().add_lwpolyline(ring, close=True, dxfattribs={"layer": "A-WALL"})
    border = doc.layout("Layout1")
    border.add_lwpolyline([(0, 0), (420, 0), (420, 297), (0, 297)], close=True)
    path = str(tmp_path / "normal.dxf")
    doc.saveas(path)

    drawing = reconstruct(path)
    assert drawing.summary()["rooms"] == 1
    assert not any("paper-space" in w for w in drawing.warnings)
