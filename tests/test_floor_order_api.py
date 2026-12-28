"""
The floors a user puts in order, from the review page to the build.

A sheet often draws its floors side by side without saying how they stack. The
review shows how the engine read them; these tests pin that the user's own order
is accepted only when it makes sense, is used, is remembered, and is what the
model is built from.
"""

from __future__ import annotations

import json
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "modules"))

from test_api_integrity import _project, _wait, api  # noqa: E402,F401

TWINS = os.path.join(ROOT, "tests", "fixtures", "multi", "m07_repeated_untitled.dxf")


def _twins(project_api, **options):
    """A project holding two alike plans that nothing names, analysed."""
    project = project_api.create_project()["project_id"]
    with open(TWINS, "rb") as fh:
        project_api.attach_dxf(project, "Twins.dxf", fh.read())
    job = _wait(project_api.start_analysis(project, options))
    assert job.status == "READY_FOR_REVIEW", job.error
    return project


def test_the_review_shows_the_plans_and_asks_when_unsure(api):
    client, project_api, _ = api
    floors = client.get(f"/api/projects/{_twins(project_api)}/review").json()["floors"]
    assert floors["settled"] is False and floors["message"]
    assert sorted(p["id"] for p in floors["plans"]) == ["s1", "s2"]
    assert all(p["rooms"] and p["outline"] and p["size"][0] > 5 for p in floors["plans"])
    assert sorted(map(tuple, floors["buildings"])) == [("s1",), ("s2",)]


def test_a_sheet_with_one_plan_has_no_floors_to_order(api):
    client, project_api, _ = api
    assert client.get(f"/api/projects/{_project(project_api)}/review").json()["floors"] is None


def test_the_users_order_is_used_remembered_and_built(api, monkeypatch):
    client, project_api, _ = api
    project = _twins(project_api)
    order = [["s2", "s1"]]
    response = client.post(f"/api/projects/{project}/analyse", json={"storeys": order})
    assert response.status_code == 200
    job = _wait(project_api.JOBS.get(response.json()["job_id"]))
    assert job.status == "READY_FOR_REVIEW", job.error

    floors = client.get(f"/api/projects/{project}/review").json()["floors"]
    assert floors["buildings"] == order and floors["settled"] is True
    described = client.get(f"/api/projects/{project}").json()
    assert described["analysis_options"]["storeys"] == order

    commands = []

    def run(job, command, *, cwd, env=None, timeout=None):
        commands.append(list(command))
        return types.SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(project_api, "_run_child", run)
    _wait(project_api.start_generation(project, {"skip_render": True}))
    command = commands[0]
    assert json.loads(command[command.index("--storeys") + 1]) == order


@pytest.mark.parametrize("storeys", ["s1", [], [[]], [["s1", "s1"]], [["../x"]], [[1]], {"a": 1}])
def test_a_malformed_order_is_refused_at_once(api, storeys):
    client, project_api, _ = api
    project = _twins(project_api)
    response = client.post(f"/api/projects/{project}/analyse", json={"storeys": storeys})
    if storeys == []:
        assert response.status_code == 200, "no order is the drawing's own"
        _wait(project_api.JOBS.get(response.json()["job_id"]))
    else:
        assert response.status_code == 400, response.text
