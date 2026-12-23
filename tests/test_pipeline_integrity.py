"""
Failures that used to be reported as successes, held fixed.

* Blender exits 0 when its script raises unless told otherwise, so a build
  that crashed halfway was logged as ``SUCCESS`` — and a ``model.glb`` left
  over from an earlier run was then served as this run's result.
* The exported GLB is checked against the building it was built from. The
  README said so; nothing called the validator.
* The one-shot upload joined the client's filename into the uploads path as
  given, so ``x\\..\\..\\evil.dxf`` was written outside ``uploads/``.
* The walkthrough was stitched at a hard-coded 30 fps whatever ``render.fps``
  said, and a writer that never opened was still reported as a saved video.
* ``/generate?job_id=`` opened an SSE stream the server did not implement.
* A scale or storey height given at analysis was dropped at generation, which
  rebuilt the drawing at a different size from the one the user reviewed.
"""

import json
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "modules"))

APARTMENT = os.path.join(ROOT, "tests", "fixtures", "apartment.dxf")


@pytest.fixture
def api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import server

    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(server.project_api, "PROJECTS_DIR", str(projects))
    return TestClient(server.app), server, tmp_path


# ---------------------------------------------------------------------------
# main.py: a build that did not produce a model is a failed build
# ---------------------------------------------------------------------------


def _run_main(monkeypatch, tmp_path, argv, fake_step):
    """Run main.main() with Blender replaced by ``fake_step(command) -> bool``."""
    import main

    data, output = tmp_path / "data", tmp_path / "output"
    data.mkdir(exist_ok=True)
    output.mkdir(exist_ok=True)
    monkeypatch.setattr(main, "DATA_DIR", str(data))
    monkeypatch.setattr(main, "OUTPUT_DIR", str(output))
    monkeypatch.setattr(main, "ensure_data_dirs", lambda: None)
    monkeypatch.setattr(main, "resolve_blender", lambda explicit="": "blender")
    monkeypatch.delenv("ARCHX3D_WALL_HEIGHT", raising=False)
    monkeypatch.delenv("ARCHX3D_SKIP_RENDER", raising=False)
    # main.py edits os.environ directly; keep that from leaking between tests.
    monkeypatch.setattr(os, "environ", dict(os.environ))

    commands = []

    def run_step(command, description, critical=True):
        commands.append(list(command))
        return fake_step(command)

    monkeypatch.setattr(main, "run_step", run_step)
    monkeypatch.setattr(sys, "argv", ["main.py", *argv, "--diagnostics", ""])
    return main, commands, output


def test_blender_is_told_to_fail_when_its_script_raises(monkeypatch, tmp_path):
    main, commands, output = _run_main(
        monkeypatch, tmp_path, [APARTMENT, "--offline", "--skip-render"],
        lambda command: True)  # "succeeds" but writes nothing

    with pytest.raises(SystemExit) as exit_info:
        main.main()

    assert exit_info.value.code == 1, "no model.glb must fail the build"
    blender = commands[0]
    assert "--python-exit-code" in blender
    # Blender applies arguments in order: the flag only works before --python.
    assert blender.index("--python-exit-code") < blender.index("--python")


def test_a_stale_model_is_not_passed_off_as_this_builds_result(monkeypatch, tmp_path):
    output = tmp_path / "output"
    output.mkdir()
    (output / "model.glb").write_bytes(b"glTF from an earlier drawing")
    (output / "walkthrough.mp4").write_bytes(b"an earlier video")
    (output / "frames").mkdir()
    (output / "frames" / "frame_0001.png").write_bytes(b"old frame")

    main, _commands, output = _run_main(
        monkeypatch, tmp_path, [APARTMENT, "--offline", "--skip-render"],
        lambda command: True)

    with pytest.raises(SystemExit):
        main.main()

    assert not (output / "model.glb").exists()
    assert not (output / "walkthrough.mp4").exists()
    assert not (output / "frames").exists()


def test_an_unreadable_glb_fails_the_build(monkeypatch, tmp_path):
    def fake_blender(command):
        (tmp_path / "output" / "model.glb").write_bytes(b"this is not a GLB at all")
        return True

    main, _commands, output = _run_main(
        monkeypatch, tmp_path, [APARTMENT, "--offline", "--skip-render"], fake_blender)

    with pytest.raises(SystemExit) as exit_info:
        main.main()

    assert exit_info.value.code == 1
    report = json.loads((output / "glb_validation.json").read_text(encoding="utf-8"))
    assert report["ok"] is False


def test_validate_glb_reports_a_missing_building_without_failing(tmp_path):
    import main

    glb = tmp_path / "model.glb"
    glb.write_bytes(b"nope")
    usable, report = main.validate_glb(str(glb), str(tmp_path / "absent.json"))
    assert usable is False
    assert report["errors"]


def test_wall_height_override_reaches_reconstruction_and_blender(monkeypatch, tmp_path):
    seen = {}

    def fake_blender(command):
        seen["env"] = os.environ.get("ARCHX3D_WALL_HEIGHT")
        return True

    main, _commands, _output = _run_main(
        monkeypatch, tmp_path,
        [APARTMENT, "--offline", "--skip-render", "--wall-height", "2.4"], fake_blender)

    with pytest.raises(SystemExit):
        main.main()  # no GLB from the fake; the build is rightly refused

    assert float(seen["env"]) == 2.4
    building = json.loads((tmp_path / "data" / "building.json").read_text(encoding="utf-8"))
    assert building["default_wall_height"] == 2.4


def test_wall_height_out_of_range_is_refused(monkeypatch, tmp_path):
    main, commands, _output = _run_main(
        monkeypatch, tmp_path, [APARTMENT, "--offline", "--wall-height", "0.2"],
        lambda command: True)

    with pytest.raises(SystemExit) as exit_info:
        main.main()

    assert exit_info.value.code == 1
    assert commands == []


# ---------------------------------------------------------------------------
# Video stitching
# ---------------------------------------------------------------------------


def _write_frames(directory, count=6, size=(64, 48)):
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    os.makedirs(directory, exist_ok=True)
    for index in range(1, count + 1):
        image = np.full((size[1], size[0], 3), index * 30 % 255, dtype=np.uint8)
        cv2.imwrite(os.path.join(directory, "frame_%04d.png" % index), image)


def test_fps_comes_from_the_config(tmp_path):
    import video_stitcher

    config = tmp_path / "config.json"
    config.write_text(json.dumps({"render": {"fps": 24}}), encoding="utf-8")
    assert video_stitcher.configured_fps(str(config)) == 24

    config.write_text(json.dumps({"render": {"fps": 0}}), encoding="utf-8")
    assert video_stitcher.configured_fps(str(config)) == video_stitcher.DEFAULT_FPS
    config.write_text("{not json", encoding="utf-8")
    assert video_stitcher.configured_fps(str(config)) == video_stitcher.DEFAULT_FPS
    assert video_stitcher.configured_fps(str(tmp_path / "absent.json")) == video_stitcher.DEFAULT_FPS


def test_frames_are_ordered_numerically_and_strays_ignored(tmp_path):
    import video_stitcher

    for name in ("frame_0010.png", "frame_0002.png", "frame_0001.png",
                 "thumbs.db", "frame_final.png", "notes_1.png"):
        (tmp_path / name).write_bytes(b"x")
    assert video_stitcher.list_frames(str(tmp_path)) == [
        "frame_0001.png", "frame_0002.png", "frame_0010.png"]


@pytest.mark.parametrize("use_ffmpeg", [False, True])
def test_stitched_video_has_the_configured_frame_rate(tmp_path, monkeypatch, use_ffmpeg):
    cv2 = pytest.importorskip("cv2")
    import video_stitcher

    if use_ffmpeg and not video_stitcher.find_ffmpeg():
        pytest.skip("ffmpeg is not installed")
    if not use_ffmpeg:
        monkeypatch.setattr(video_stitcher, "find_ffmpeg", lambda: None)

    frames = tmp_path / "frames"
    _write_frames(str(frames), count=12)
    video = tmp_path / "walkthrough.mp4"

    video_stitcher.stitch_video(str(frames), str(video), fps=24)

    assert video.stat().st_size > 0
    assert not frames.exists(), "frames are removed once the video is written"
    capture = cv2.VideoCapture(str(video))
    try:
        assert capture.isOpened()
        assert round(capture.get(cv2.CAP_PROP_FPS)) == 24
        assert int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) == 12
    finally:
        capture.release()


def test_frames_are_kept_when_no_video_could_be_written(tmp_path, monkeypatch):
    import video_stitcher

    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / "frame_0001.png").write_bytes(b"not an image")
    monkeypatch.setattr(video_stitcher, "find_ffmpeg", lambda: None)

    with pytest.raises(SystemExit) as exit_info:
        video_stitcher.stitch_video(str(frames), str(tmp_path / "out.mp4"), fps=24)

    assert exit_info.value.code == 1
    assert (frames / "frame_0001.png").exists()


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------


def test_one_shot_upload_cannot_choose_its_directory(api, monkeypatch):
    client, server, tmp_path = api
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(server, "UPLOAD_DIR", str(uploads))
    monkeypatch.setattr(
        server.project_api, "_run_child",
        lambda *a, **k: types.SimpleNamespace(returncode=1, stdout="", stderr="stopped by the test"))

    for hostile in ("x\\..\\..\\..\\evil.dxf", "../../evil.dxf", "sub/dir/evil.dxf", "..dxf"):
        response = client.post("/api/generate", files={"file": (hostile, b"0\nEOF\n")})
        assert response.status_code == 500, hostile  # the fake pipeline "fails"

    written = [os.path.relpath(os.path.join(base, name), tmp_path)
               for base, _dirs, names in os.walk(tmp_path) for name in names]
    assert written, "the uploads were saved"
    assert all(os.path.dirname(path) == "uploads" for path in written), written
    assert not (tmp_path.parent / "evil.dxf").exists()


def test_job_stream_replays_the_log_and_ends(api):
    client, server, _ = api
    job = server.project_api.JOBS.create("p1", "generate")
    job.emit("BUILDING_SCENE", "Building…")
    job.emit("COMPLETED", "Generation complete (model.glb).")

    with client.stream("GET", f"/api/jobs/{job.id}/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())

    events = [json.loads(line[len("data: "):])
              for line in body.splitlines() if line.startswith("data: ")]
    assert [e["status"] for e in events] == ["QUEUED", "BUILDING_SCENE", "COMPLETED"]
    assert events[1]["message"] == "Building…"


def test_job_stream_ends_on_failure_and_unknown_jobs_are_404(api):
    client, server, _ = api
    job = server.project_api.JOBS.create("p1", "generate")
    job.emit("FAILED", "Blender generation failed: boom")

    with client.stream("GET", f"/api/jobs/{job.id}/stream") as response:
        body = "".join(response.iter_text())
    assert '"FAILED"' in body and "boom" in body

    assert client.get("/api/jobs/nope/stream").status_code == 404


def test_job_model_route_serves_the_jobs_own_project(api):
    client, server, tmp_path = api
    project = server.project_api.create_project()["project_id"]
    output = os.path.join(server.project_api.project_dir(project), "output")
    job = server.project_api.JOBS.create(project, "generate")

    assert client.get(f"/api/jobs/{job.id}/model.glb").status_code == 404
    with open(os.path.join(output, "model.glb"), "wb") as fh:
        fh.write(b"glTF project model")
    response = client.get(f"/api/jobs/{job.id}/model.glb")
    assert response.status_code == 200
    assert response.content == b"glTF project model"


def test_malformed_edits_are_a_400_not_a_404_or_a_crash(api):
    client, server, _ = api
    project = server.project_api.create_project()["project_id"]
    with open(APARTMENT, "rb") as fh:
        server.project_api.attach_dxf(project, "plan.dxf", fh.read())

    # No analysis yet: there is nothing to edit, which is "not found".
    assert client.post(f"/api/projects/{project}/edits", json={}).status_code == 404
    # An id that is not an id is the caller's mistake.
    assert client.post("/api/projects/a.b/edits", json={}).status_code == 400


# ---------------------------------------------------------------------------
# Wizard: generation rebuilds what the user reviewed
# ---------------------------------------------------------------------------


def test_generation_uses_the_scale_and_height_the_analysis_used(api, monkeypatch):
    _client, server, tmp_path = api
    project_api = server.project_api
    monkeypatch.setattr(project_api, "_blender_available", lambda: True)

    project = project_api.create_project()["project_id"]
    with open(APARTMENT, "rb") as fh:
        project_api.attach_dxf(project, "plan.dxf", fh.read())

    job = project_api.JOBS.create(project, "analyse")
    project_api._run_analysis(job, project, {"wall_height": 2.5, "scale": 0.001})
    assert job.status == "READY_FOR_REVIEW", job.error

    manifest = project_api.load_manifest(project)
    assert manifest["analysis_options"] == {"wall_height": 2.5, "scale": 0.001}

    captured = {}

    def fake_run(job, command, *, cwd, env=None, timeout=None):
        captured["command"] = list(command)
        # The build writes under the data root it was given, never a shared one.
        with open(os.path.join(env["ARCHX3D_DATA_ROOT"], "output", "model.glb"), "wb") as fh:
            fh.write(b"glTF")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(project_api, "_run_child", fake_run)
    job = project_api.JOBS.create(project, "generate")
    project_api._run_generation(job, project, {})
    assert job.status == "COMPLETED", job.error

    command = captured["command"]
    assert float(command[command.index("--scale") + 1]) == 0.001
    assert float(command[command.index("--wall-height") + 1]) == 2.5


def test_analysis_and_build_agree_on_the_default_storey_height(api):
    _client, server, _ = api
    project_api = server.project_api
    with open(os.path.join(ROOT, "config.json"), "r", encoding="utf-8") as fh:
        configured = float(json.load(fh)["wall_height"])

    project = project_api.create_project()["project_id"]
    with open(APARTMENT, "rb") as fh:
        project_api.attach_dxf(project, "plan.dxf", fh.read())
    job = project_api.JOBS.create(project, "analyse")
    project_api._run_analysis(job, project, {"wall_height": project_api._configured_wall_height()})
    assert job.status == "READY_FOR_REVIEW", job.error

    path = os.path.join(project_api.project_dir(project), "data", "building.json")
    with open(path, "r", encoding="utf-8") as fh:
        assert json.load(fh)["default_wall_height"] == configured


# ---------------------------------------------------------------------------
# --furnish: the wizard's deterministic furnishing, from the CLI
# ---------------------------------------------------------------------------


def test_furnish_writes_a_scene_graph_without_ai(monkeypatch, tmp_path):
    seen = {}

    def fake_blender(command):
        path = tmp_path / "data" / "scene_graph.json"
        seen["graph"] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        seen["key"] = os.environ.get("GEMINI_API_KEY")
        return True

    main, _commands, _output = _run_main(
        monkeypatch, tmp_path, [APARTMENT, "--offline", "--furnish", "--skip-render"],
        fake_blender)

    with pytest.raises(SystemExit):
        main.main()  # the fake writes no GLB

    assert seen["key"] is None, "--offline must not leave a key for any later step"
    assert seen["graph"] is not None, "--furnish must hand Blender a scene graph"
    assert len(seen["graph"]["objects"]) > 0
    assert len(seen["graph"]["rooms"]) == 6


def test_without_furnish_the_cli_build_stays_an_unfurnished_shell(monkeypatch, tmp_path):
    seen = {}

    def fake_blender(command):
        seen["exists"] = (tmp_path / "data" / "scene_graph.json").exists()
        return True

    main, _commands, _output = _run_main(
        monkeypatch, tmp_path, [APARTMENT, "--offline", "--skip-render"], fake_blender)
    with pytest.raises(SystemExit):
        main.main()
    assert seen["exists"] is False


def test_one_shot_build_never_analyses_the_sample_photographs(api, monkeypatch):
    client, server, tmp_path = api
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(server, "UPLOAD_DIR", str(uploads))
    captured = {}

    def fake_run(job, command, **kwargs):
        captured["command"] = list(command)
        return types.SimpleNamespace(returncode=1, stdout="", stderr="stopped by the test")

    monkeypatch.setattr(server.project_api, "_run_child", fake_run)
    client.post("/api/generate", files={"file": ("plan.dxf", b"0\nEOF\n")})

    # The endpoint accepts a drawing only; with a Gemini key configured it used
    # to furnish every upload from the repository's sample reference_images/.
    assert "--skip-vision" in captured["command"]
