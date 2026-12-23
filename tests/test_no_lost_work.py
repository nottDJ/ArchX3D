"""
Work the user has done is not lost.

What these tests are for
------------------------
Reviewing a scene is an afternoon's work, and a finished model is the thing the
whole product exists to make. Each test pins one way either could disappear:

* an edit saved while an analysis or a build was running was overwritten by the
  analysis, or left out of the model without a word;
* a successful re-analysis replaced every edit, with no warning and no copy;
* the scene graph was truncated before being rewritten, so a crash mid-save
  destroyed it;
* a walkthrough video that took too long threw away the finished model;
* the time limits of a build and of the steps inside it contradicted each other.

Nothing here needs Blender or the network.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "modules"))

from test_api_integrity import _output, _project, _wait, api  # noqa: E402,F401
from test_pipeline_integrity import APARTMENT, _run_main  # noqa: E402

REVIEW_FILES = ("geometry.json", "building.json", "scene_graph.json", "review.json")


def _read(project_api, project, name):
    with open(os.path.join(project_api.project_dir(project), "data", name), "rb") as fh:
        return fh.read()


def _objects(project_api, project):
    return [o["id"] for o in json.loads(_read(project_api, project, "scene_graph.json"))["objects"]]


def _remove_first_object(client, project_api, project):
    victim = _objects(project_api, project)[0]
    response = client.post(f"/api/projects/{project}/edits", json={"remove_objects": [victim]})
    return victim, response


# ---------------------------------------------------------------------------
# Edits and jobs do not overlap
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["analyse", "generate"])
def test_edits_are_refused_while_a_job_is_running(api, kind):
    client, project_api, _ = api
    project = _project(project_api)
    before = {name: _read(project_api, project, name) for name in REVIEW_FILES}
    job = project_api.JOBS.create(project, kind)

    _victim, response = _remove_first_object(client, project_api, project)
    assert response.status_code == 409
    assert "finish" in response.json()["detail"], "the user is told what to wait for"

    response = client.post(f"/api/projects/{project}/validate",
                           json={"apply_corrections": True})
    assert response.status_code == 409
    # Looking is not changing: the report alone is always available.
    assert client.post(f"/api/projects/{project}/validate", json={}).status_code == 200
    assert {name: _read(project_api, project, name) for name in REVIEW_FILES} == before

    job.emit("CANCELLED", "done")
    victim, response = _remove_first_object(client, project_api, project)
    assert response.status_code == 200, "and accepted again once the job has ended"
    assert victim not in _objects(project_api, project)


def test_a_job_cannot_start_in_the_middle_of_an_edit(api, monkeypatch):
    """The check and the save are one step: a job started between them would
    promote its own scene over an edit that had already been accepted."""
    client, project_api, _ = api
    project = _project(project_api)
    from vision import review as review_mod

    inside, proceed = threading.Event(), threading.Event()
    real = review_mod.apply_edits

    def slow(graph, edits):
        inside.set()
        assert proceed.wait(10)
        return real(graph, edits)

    monkeypatch.setattr(review_mod, "apply_edits", slow)
    monkeypatch.setattr(project_api, "_run_analysis", lambda job, *a: job.emit("CANCELLED", ""))
    victim = _objects(project_api, project)[0]
    results = {}
    edit = threading.Thread(target=lambda: results.update(
        edit=project_api.apply_review_edits(project, {"remove_objects": [victim]})))
    edit.start()
    assert inside.wait(10)

    start = threading.Thread(target=lambda: results.update(
        job=project_api.start_analysis(project, {"replace_edits": True})))
    start.start()
    start.join(0.5)
    assert "job" not in results, "the analysis waited for the edit to be saved"

    proceed.set()
    edit.join(10)
    start.join(10)
    assert "job" in results and victim not in _objects(project_api, project)


def test_photographs_cannot_change_under_a_running_analysis(api):
    client, project_api, _ = api
    project = _project(project_api, analysed=False)
    job = project_api.JOBS.create(project, "analyse")
    response = client.post(f"/api/projects/{project}/images",
                           files={"files": ("a.png", b"\x89PNG\r\n\x1a\n")})
    assert response.status_code == 409
    assert client.delete(f"/api/projects/{project}/images/a.png").status_code == 409
    job.emit("CANCELLED", "")


# ---------------------------------------------------------------------------
# Analysing again does not silently throw the review away
# ---------------------------------------------------------------------------


def test_reanalysing_an_edited_project_asks_first(api):
    client, project_api, _ = api
    project = _project(project_api)
    assert client.get(f"/api/projects/{project}").json()["review_edited"] is False
    victim, _ = _remove_first_object(client, project_api, project)
    assert client.get(f"/api/projects/{project}").json()["review_edited"] is True

    response = client.post(f"/api/projects/{project}/analyse", json={})
    assert response.status_code == 409
    assert response.json()["code"] == "review_edited"
    assert project_api.JOBS.active_for(project) is None
    assert victim not in _objects(project_api, project)


def test_a_confirmed_reanalysis_keeps_the_old_review_and_can_restore_it(api):
    client, project_api, _ = api
    project = _project(project_api)
    victim, _ = _remove_first_object(client, project_api, project)
    edited = {name: _read(project_api, project, name) for name in REVIEW_FILES}

    response = client.post(f"/api/projects/{project}/analyse",
                           json={"replace_edits": True, "wall_height": 2.7})
    assert response.status_code == 200
    job = _wait(project_api.JOBS.get(response.json()["job_id"]))
    assert job.status == "READY_FOR_REVIEW", job.error
    assert victim in _objects(project_api, project), "a fresh analysis"
    described = client.get(f"/api/projects/{project}").json()
    assert described["review_edited"] is False
    assert described["previous_review"]["saved_at"]
    assert described["analysis_options"]["wall_height"] == 2.7

    # Restoring swaps the two, so it can itself be undone.
    fresh = {name: _read(project_api, project, name) for name in REVIEW_FILES}
    assert client.post(f"/api/projects/{project}/review/restore").status_code == 200
    assert {name: _read(project_api, project, name) for name in REVIEW_FILES} == edited
    described = client.get(f"/api/projects/{project}").json()
    assert described["review_edited"] is True
    assert described["analysis_options"]["wall_height"] == 3.0, "height goes with the scene"

    assert client.post(f"/api/projects/{project}/review/restore").status_code == 200
    assert {name: _read(project_api, project, name) for name in REVIEW_FILES} == fresh


def test_an_unedited_project_is_reanalysed_without_ceremony(api):
    client, project_api, _ = api
    project = _project(project_api)
    # An edit request that changed nothing is not a review worth protecting.
    client.post(f"/api/projects/{project}/edits", json={"remove_objects": ["no-such-id"]})
    response = client.post(f"/api/projects/{project}/analyse", json={})
    assert response.status_code == 200
    _wait(project_api.JOBS.get(response.json()["job_id"]))
    assert client.get(f"/api/projects/{project}").json()["previous_review"] is None
    assert client.post(f"/api/projects/{project}/review/restore").status_code == 404


def test_a_failed_reanalysis_of_an_edited_project_changes_nothing(api, monkeypatch):
    client, project_api, _ = api
    project = _project(project_api)
    _remove_first_object(client, project_api, project)
    before = {name: _read(project_api, project, name) for name in REVIEW_FILES}

    def broken(*args, **kwargs):
        raise RuntimeError("furnishing blew up")

    monkeypatch.setattr(project_api, "_write_empty_review", broken)
    job = _wait(project_api.start_analysis(project, {"replace_edits": True}))
    assert job.status == "FAILED"
    assert {name: _read(project_api, project, name) for name in REVIEW_FILES} == before
    described = project_api.describe_project(project)
    assert described["review_edited"] is True and described["previous_review"] is None


def test_a_model_older_than_the_review_is_reported(api):
    client, project_api, _ = api
    project = _project(project_api)
    output = os.path.join(project_api.project_dir(project), "output")
    os.makedirs(output, exist_ok=True)
    with open(os.path.join(output, "model.glb"), "wb") as fh:
        fh.write(b"glTF")
    project_api.update_manifest(
        project, lambda m: m.update(stage="generated", generated_at="2026-01-01T00:00:00"))
    assert project_api.describe_project(project)["model_outdated"] is False
    _remove_first_object(client, project_api, project)
    assert project_api.describe_project(project)["model_outdated"] is True


# ---------------------------------------------------------------------------
# Saving is all or nothing
# ---------------------------------------------------------------------------


def test_a_crash_while_saving_an_edit_keeps_the_previous_scene(api, monkeypatch):
    client, project_api, _ = api
    project = _project(project_api)
    before = _read(project_api, project, "scene_graph.json")
    victim = _objects(project_api, project)[0]

    def torn(payload, fh, **kwargs):
        fh.write('{"rooms": [')
        raise OSError("the disk went away")

    with monkeypatch.context() as patch:
        patch.setattr(json, "dump", torn)
        with pytest.raises(OSError):
            project_api.apply_review_edits(project, {"remove_objects": [victim]})

    assert _read(project_api, project, "scene_graph.json") == before
    data = os.path.join(project_api.project_dir(project), "data")
    assert [n for n in os.listdir(data) if n.endswith(".tmp")] == []


def test_a_review_that_missed_the_last_edit_is_rebuilt_from_the_scene(api):
    """A crash between the two saves leaves the edit in the graph only."""
    client, project_api, _ = api
    project = _project(project_api)
    data = os.path.join(project_api.project_dir(project), "data")
    stale = _read(project_api, project, "review.json")
    victim, _ = _remove_first_object(client, project_api, project)
    with open(os.path.join(data, "review.json"), "wb") as fh:
        fh.write(stale)
    graph_time = os.path.getmtime(os.path.join(data, "scene_graph.json"))
    os.utime(os.path.join(data, "review.json"), (graph_time - 5, graph_time - 5))
    assert victim not in json.dumps(client.get(f"/api/projects/{project}/review").json()["rooms"])

    with open(os.path.join(data, "review.json"), "w", encoding="utf-8") as fh:
        fh.write('{"half": ')
    response = client.get(f"/api/projects/{project}/review")
    assert response.status_code == 200 and "vocabulary" in response.json()


# ---------------------------------------------------------------------------
# A video that fails does not take the model with it
# ---------------------------------------------------------------------------


def _model(output):
    """The smallest valid GLB: a header and an empty scene."""
    body = b'{"asset":{"version":"2.0"}}'
    body += b" " * (-len(body) % 4)
    glb = (b"glTF" + (2).to_bytes(4, "little") + (20 + len(body)).to_bytes(4, "little")
           + len(body).to_bytes(4, "little") + b"JSON" + body)
    (output / "model.glb").write_bytes(glb)
    (output / "scene.blend").write_bytes(b"BLENDER")


@pytest.mark.parametrize("outcome", ["render-fails", "no-frames", "stitch-fails", "works"])
def test_the_model_survives_whatever_happens_to_the_video(monkeypatch, tmp_path, outcome):
    output = tmp_path / "output"
    steps = []

    def fake(command):
        if "video_stitcher.py" in command[-1]:
            steps.append("stitch")
            if outcome == "stitch-fails":
                return False
            (output / "walkthrough.mp4").write_bytes(b"video")
            return True
        if any(str(part).endswith("scene.blend") for part in command):
            steps.append("frames")
            assert (output / "model.glb").exists(), "the model is finished first"
            if outcome != "no-frames":
                (output / "frames").mkdir(exist_ok=True)
                (output / "frames" / "frame_0001.png").write_bytes(b"png")
            return outcome != "render-fails"
        steps.append("model")
        _model(output)
        return True

    main, _commands, output = _run_main(monkeypatch, tmp_path, [APARTMENT, "--offline"], fake)
    main.main()   # must not exit with an error

    assert (output / "model.glb").exists()
    report = json.loads((output / "walkthrough.json").read_text(encoding="utf-8"))
    assert report["made"] is (outcome == "works")
    assert (output / "walkthrough.mp4").exists() is (outcome == "works")
    if outcome != "works":
        assert report["reason"]
    if outcome in ("render-fails", "no-frames"):
        assert "stitch" not in steps, "half a set of frames is not a walkthrough"


def test_a_model_step_that_fails_is_still_fatal(monkeypatch, tmp_path):
    main, commands, output = _run_main(
        monkeypatch, tmp_path, [APARTMENT, "--offline"], lambda command: False)
    with pytest.raises(SystemExit):
        main.main()
    assert len(commands) == 1, "nothing is rendered from a model that was not made"


def test_a_build_without_its_video_is_complete_and_says_so(api, monkeypatch):
    client, project_api, _ = api
    project = _project(project_api)

    def run(job, command, *, cwd, env=None, timeout=None):
        output = os.path.join(env["ARCHX3D_DATA_ROOT"], "output")
        for name in ("model.glb", "scene.blend"):
            with open(os.path.join(output, name), "wb") as fh:
                fh.write(b"glTF")
        with open(os.path.join(output, "walkthrough.json"), "w", encoding="utf-8") as fh:
            json.dump({"made": False, "reason": "it ran out of time"}, fh)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(project_api, "_run_child", run)
    job = _wait(project_api.start_generation(project, {"skip_render": False}))
    assert job.status == "COMPLETED"
    assert os.path.exists(_output(project_api, project, "model.glb"))
    assert "it ran out of time" in job.message
    assert "it ran out of time" in client.get(f"/api/projects/{project}").json()["video_problem"]

    # A later build that was not asked for a video has nothing to apologise for.
    job = _wait(project_api.start_generation(project, {}))
    assert job.status == "COMPLETED"
    assert "video_problem" not in project_api.load_manifest(project)


# ---------------------------------------------------------------------------
# Time limits agree with each other
# ---------------------------------------------------------------------------


def test_a_build_is_allowed_at_least_as_long_as_its_steps():
    import limits

    assert limits.build_limit(video=False) > limits.MODEL_STEP
    assert limits.build_limit(video=True) > (
        limits.MODEL_STEP + limits.VIDEO_STEP + limits.STITCH_STEP)


@pytest.mark.parametrize("video", [False, True])
def test_the_wizard_uses_the_shared_limit(api, monkeypatch, video):
    import limits

    _client, project_api, _ = api
    project = _project(project_api)
    seen = []

    def run(job, command, *, cwd, env=None, timeout=None):
        seen.append(timeout)
        return types.SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(project_api, "_run_child", run)
    _wait(project_api.start_generation(project, {"skip_render": not video}))
    assert seen == [limits.build_limit(video=video)]


def test_a_step_is_stopped_at_the_limit_it_was_given(monkeypatch):
    import main

    seen = []

    def run(command, **kwargs):
        seen.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(main.subprocess, "run", run)
    assert main.run_step(["x"], "a step", critical=False, timeout=7) is False
    with pytest.raises(SystemExit):
        main.run_step(["x"], "a step")
    assert seen == [7, main.STEP_TIMEOUT]
