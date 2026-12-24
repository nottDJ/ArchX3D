"""
API and project data integrity, held fixed.

What these tests are for
------------------------
A project is the user's work: an uploaded drawing, a reviewed scene, a built
model. Each test here pins one way that work used to be at risk:

* a web page on another site could drive the local API (no ``Origin`` check);
* two jobs could run on one project at once, writing the same files;
* a failed or cancelled rebuild could leave half of a new build beside half
  of the old one, or delete a working model;
* a job could not be cancelled, and a timeout left Blender running;
* a manifest was truncated before being rewritten, so a crash mid-write lost
  the project;
* "remove" only hid a project in one browser — its files could never be
  deleted — and a name given to a project lived only in that browser;
* a job id the server did not know was answered with whatever model the last
  unrelated build had left behind.

No test here needs Blender: the child process is replaced at the one seam
that starts it (``project_api._run_child``), or by a real, harmless Python
child where the point is that a real process tree is killed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "modules"))

APARTMENT = os.path.join(ROOT, "tests", "fixtures", "apartment.dxf")
OUR_ORIGIN = "http://localhost:3000"


@pytest.fixture
def api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import server

    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(server.project_api, "PROJECTS_DIR", str(projects))
    monkeypatch.setattr(server.project_api, "JOBS", server.project_api.JobRegistry())
    monkeypatch.setattr(server.project_api, "_blender_available", lambda: True)
    return TestClient(server.app), server.project_api, tmp_path


def _project(project_api, analysed=True):
    """A project with the sample drawing, optionally analysed (no AI, no Blender)."""
    project = project_api.create_project()["project_id"]
    with open(APARTMENT, "rb") as fh:
        project_api.attach_dxf(project, "Apartment Plan.dxf", fh.read())
    if analysed:
        job = project_api.JOBS.create(project, "analyse")
        project_api._run_analysis(job, project, {"wall_height": 3.0})
        assert job.status == "READY_FOR_REVIEW", job.error
    return project


def _fake_build(files=("model.glb", "scene.blend"), returncode=0, stderr="", marker=b""):
    """A stand-in for main.py that writes ``files`` where a real build would."""
    seen = {"roots": [], "commands": []}

    def run(job, command, *, cwd, env=None, timeout=None):
        root = (env or {}).get("ARCHX3D_DATA_ROOT")
        seen["roots"].append(root)
        seen["commands"].append(list(command))
        if returncode == 0:
            for name in files:
                with open(os.path.join(root, "output", name), "wb") as fh:
                    fh.write(b"glTF " + marker + name.encode())
        return types.SimpleNamespace(returncode=returncode, stdout="", stderr=stderr)

    return run, seen


def _wait(job, timeout=30.0):
    deadline = time.time() + timeout
    while not job.finished and time.time() < deadline:
        time.sleep(0.05)
    assert job.finished, f"job still {job.status} after {timeout}s"
    return job


def _output(project_api, project, name):
    return os.path.join(project_api.project_dir(project), "output", name)


# ---------------------------------------------------------------------------
# The local API is not an open door to every web page
# ---------------------------------------------------------------------------


def test_a_page_on_another_site_cannot_change_anything(api):
    client, project_api, _ = api
    project = _project(project_api, analysed=False)

    for origin in ("https://evil.example", "http://localhost:9999", "null"):
        response = client.post("/api/projects", headers={"Origin": origin},
                               files={"file": ("plan.dxf", b"0\nEOF\n")})
        assert response.status_code == 403, origin
        response = client.delete(f"/api/projects/{project}", headers={"Origin": origin})
        assert response.status_code == 403, origin
        response = client.post(f"/api/projects/{project}/analyse", json={},
                               headers={"Origin": origin})
        assert response.status_code == 403, origin

    assert os.path.isdir(project_api.project_dir(project)), "nothing was deleted"
    assert len(os.listdir(project_api.PROJECTS_DIR)) == 1, "nothing was created"


def test_the_apps_own_pages_and_local_programs_are_allowed(api):
    client, project_api, _ = api
    with open(APARTMENT, "rb") as fh:
        drawing = fh.read()

    for headers in ({"Origin": OUR_ORIGIN}, {"Origin": "http://tauri.localhost"}, {}):
        response = client.post("/api/projects", headers=headers,
                               files={"file": ("plan.dxf", drawing)})
        assert response.status_code == 200, headers

    # A refusal still carries CORS headers for the app's own origin, so its
    # page can read why rather than seeing an opaque network failure.
    preflight = client.options("/api/projects", headers={
        "Origin": OUR_ORIGIN, "Access-Control-Request-Method": "POST"})
    assert preflight.headers.get("access-control-allow-origin") == OUR_ORIGIN


def test_reads_are_not_blocked_by_origin(api):
    client, _project_api, _ = api
    response = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert response.status_code == 200
    # ...but the browser will not let that page read it.
    assert "access-control-allow-origin" not in response.headers


def test_only_loopback_host_names_are_answered(api):
    client, _project_api, _ = api
    for host in ("attacker.example", "attacker.example:8000", "192.168.1.20:8000"):
        response = client.get("/api/health", headers={"Host": host})
        assert response.status_code == 403, host
        assert "localhost" in response.json()["detail"]
    for host in ("localhost:8000", "127.0.0.1:51234", "[::1]:8000", "LOCALHOST"):
        assert client.get("/api/health", headers={"Host": host}).status_code == 200, host


def test_an_oversized_request_is_refused_before_it_is_read(api):
    client, _project_api, _ = api
    import server

    response = client.post("/api/projects", content=b"x",
                           headers={"Content-Length": str(server.MAX_REQUEST_BYTES + 1),
                                    "Content-Type": "multipart/form-data; boundary=x"})
    assert response.status_code == 413


def test_upload_limits_bound_what_is_read(api, monkeypatch):
    client, project_api, _ = api
    import io
    import server

    assert server._read_limited(io.BytesIO(b"a" * 10), 10) == b"a" * 10
    assert server._read_limited(io.BytesIO(b"a" * 11), 10) is None

    project = _project(project_api, analysed=False)
    monkeypatch.setattr(project_api, "MAX_DXF_BYTES", 64)
    response = client.post("/api/projects", files={"file": ("plan.dxf", b"0" * 65)})
    assert response.status_code == 413
    assert os.listdir(project_api.PROJECTS_DIR) == [project], "no project was left behind"

    monkeypatch.setattr(project_api, "MAX_IMAGE_BYTES", 64)
    response = client.post(f"/api/projects/{project}/images", files=[
        ("files", ("big.jpg", b"0" * 65)), ("files", ("ok.jpg", b"0" * 10))])
    body = response.json()
    assert [i["filename"] for i in body["accepted"]] == ["ok.jpg"]
    assert [i["filename"] for i in body["rejected"]] == ["big.jpg"]


# ---------------------------------------------------------------------------
# File names from the client never choose where a file goes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("hostile, expected", [
    ("..\\..\\evil.dxf", "evil.dxf"),
    ("../../evil.dxf", "evil.dxf"),
    ("C:\\Users\\someone\\My Plan (final).dxf", "My_Plan_final_.dxf"),
    ("CON.dxf", "plan.dxf"),
    ("..hidden.dxf", "hidden.dxf"),
    ("___.dxf", "plan.dxf"),
    ("घर की योजना.dxf", "घर_की_योजना.dxf"),
    ("a/b/c/manifest.json.dxf", "manifest.json.dxf"),
])
def test_drawing_names_are_reduced_to_a_safe_file_name(api, hostile, expected):
    _client, project_api, tmp_path = api
    project = project_api.create_project()["project_id"]
    with open(APARTMENT, "rb") as fh:
        manifest = project_api.attach_dxf(project, hostile, fh.read())

    assert manifest["dxf"]["filename"] == expected
    root = project_api.project_dir(project)
    assert os.path.isfile(os.path.join(root, expected))
    # Nothing was written outside the project.
    outside = [name for name in os.listdir(tmp_path) if name != "projects"]
    assert outside == []
    assert os.listdir(project_api.PROJECTS_DIR) == [project]


def test_removing_an_image_cannot_delete_other_files(api):
    client, project_api, _ = api
    project = _project(project_api, analysed=False)
    project_api.attach_images(project, [("room.jpg", b"jpeg")])
    root = project_api.project_dir(project)
    stray = os.path.join(root, "images", "not_listed.jpg")
    with open(stray, "wb") as fh:
        fh.write(b"x")

    for name in ("..%2Fmanifest.json", "not_listed.jpg", "..%5C..%5Cmanifest.json"):
        client.delete(f"/api/projects/{project}/images/{name}")
    assert os.path.isfile(os.path.join(root, "manifest.json"))
    assert os.path.isfile(stray), "a file the project never recorded is left alone"

    assert client.delete(f"/api/projects/{project}/images/room.jpg").status_code == 200
    assert not os.path.exists(os.path.join(root, "images", "room.jpg"))
    assert project_api.load_manifest(project)["images"] == []


# ---------------------------------------------------------------------------
# The manifest is never half-written, and concurrent updates do not undo
# each other
# ---------------------------------------------------------------------------


def test_a_crash_while_saving_leaves_the_previous_manifest(api, monkeypatch):
    _client, project_api, _ = api
    project = _project(project_api, analysed=False)
    before = project_api.load_manifest(project)

    def boom(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(project_api.json, "dump", boom)
        with pytest.raises(OSError):
            project_api.rename_project(project, "A new name")

    assert project_api.load_manifest(project) == before
    leftovers = [n for n in os.listdir(project_api.project_dir(project)) if n.endswith(".tmp")]
    assert leftovers == []


def test_simultaneous_manifest_updates_all_survive(api):
    _client, project_api, _ = api
    project = _project(project_api, analysed=False)

    def add(index):
        def change(manifest):
            seen = manifest.setdefault("seen", [])
            time.sleep(0.001)
            seen.append(index)
        project_api.update_manifest(project, change)

    threads = [threading.Thread(target=add, args=(i,)) for i in range(24)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(project_api.load_manifest(project)["seen"]) == list(range(24))


# ---------------------------------------------------------------------------
# One job per project
# ---------------------------------------------------------------------------


def test_a_project_runs_one_job_at_a_time(api, monkeypatch):
    client, project_api, _ = api
    project = _project(project_api)
    other = _project(project_api)
    release = threading.Event()

    def slow_build(job, command, *, cwd, env=None, timeout=None):
        release.wait(20)
        with open(os.path.join(env["ARCHX3D_DATA_ROOT"], "output", "model.glb"), "wb") as fh:
            fh.write(b"glTF")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(project_api, "_run_child", slow_build)
    first = client.post(f"/api/projects/{project}/generate", json={})
    assert first.status_code == 200

    try:
        for path in ("generate", "analyse"):
            again = client.post(f"/api/projects/{project}/{path}", json={})
            assert again.status_code == 409, path
            assert "already running" in again.json()["detail"]
        # Another project is not blocked from *starting* (it queues).
        assert client.post(f"/api/projects/{other}/generate", json={}).status_code == 200
        # Nor can the busy project be deleted out from under its build.
        assert client.delete(f"/api/projects/{project}").status_code == 409
        assert client.get(f"/api/projects/{project}").json()["active_job"]["job_id"] \
            == first.json()["job_id"]
    finally:
        release.set()

    builds = [j for j in project_api.JOBS._jobs.values() if j.kind == "generate"]
    assert len(builds) == 2
    for job in builds:
        _wait(job)
        assert job.status == "COMPLETED", job.error
    assert client.get(f"/api/projects/{project}").json()["active_job"] is None
    # Finished, so the project is free again.
    monkeypatch.setattr(project_api, "_run_child", _fake_build()[0])
    assert client.post(f"/api/projects/{project}/generate", json={}).status_code == 200


def test_a_double_start_cannot_slip_through_together(api):
    _client, project_api, _ = api
    project = project_api.create_project()["project_id"]
    outcomes = []

    def start():
        try:
            outcomes.append(project_api.JOBS.create(project, "generate"))
        except project_api.ProjectBusyError as exc:
            outcomes.append(exc)

    threads = [threading.Thread(target=start) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(isinstance(o, project_api.Job) for o in outcomes) == 1
    assert sum(isinstance(o, project_api.ProjectBusyError) for o in outcomes) == 15


def test_finished_jobs_are_not_kept_forever(api, monkeypatch):
    _client, project_api, _ = api
    monkeypatch.setattr(project_api, "MAX_FINISHED_JOBS", 5)
    first = None
    for index in range(12):
        job = project_api.JOBS.create(f"p{index}", "generate")
        first = first or job
        job.finished_at = time.time() + index
        job.emit("COMPLETED", "done")
    running = project_api.JOBS.create("still-running", "generate")
    project_api.JOBS.create("one-more", "analyse")

    assert project_api.JOBS.get(first.id) is None, "the oldest finished job was dropped"
    assert project_api.JOBS.get(running.id) is running, "a running job never is"
    assert len(project_api.JOBS._jobs) <= 5 + 2


# ---------------------------------------------------------------------------
# A build sees only its own files, and a project's outputs change all at once
# ---------------------------------------------------------------------------


def test_each_build_gets_a_private_directory_inside_its_project(api, monkeypatch):
    _client, project_api, tmp_path = api
    shared_output = tmp_path / "output"
    shared_output.mkdir()
    (shared_output / "model.glb").write_bytes(b"glTF somebody else's building")
    monkeypatch.setattr(project_api, "OUTPUT_DIR", str(shared_output))

    a, b = _project(project_api), _project(project_api)
    run, seen = _fake_build()
    monkeypatch.setattr(project_api, "_run_child", run)
    for project in (a, b):
        job = project_api.JOBS.create(project, "generate")
        project_api._run_generation(job, project, {})
        assert job.status == "COMPLETED", job.error

    root_a, root_b = seen["roots"]
    assert root_a != root_b
    assert os.path.commonpath([root_a, project_api.project_dir(a)]) == project_api.project_dir(a)
    assert os.path.commonpath([root_b, project_api.project_dir(b)]) == project_api.project_dir(b)
    # The reviewed scene was staged into the build's own data directory...
    assert "--use-scene-graph" in seen["commands"][0]
    assert "--skip-render" in seen["commands"][0]
    # ...the working directories are gone...
    assert not os.path.exists(root_a) and not os.path.exists(root_b)
    assert not os.path.exists(os.path.join(project_api.project_dir(a), ".work"))
    # ...and the shared output directory was neither read nor written.
    assert (shared_output / "model.glb").read_bytes() == b"glTF somebody else's building"
    with open(_output(project_api, a, "model.glb"), "rb") as fh:
        assert fh.read() == b"glTF model.glb"


def test_a_failed_rebuild_keeps_the_previous_model(api, monkeypatch):
    client, project_api, _ = api
    project = _project(project_api)
    monkeypatch.setattr(project_api, "_run_child",
                        _fake_build(("model.glb", "scene.blend"), marker=b"v1 ")[0])
    job = project_api.JOBS.create(project, "generate")
    project_api._run_generation(job, project, {})
    assert job.status == "COMPLETED", job.error

    log = ("12:00:01 [INFO] Step 3\n"
           "12:00:02 [ERROR] [FAIL] Step 3: Blender 3D Generation & Export - FAILED (exit code 1)\n"
           "12:00:02 [ERROR]   STDERR: Traceback (most recent call last):\n"
           "12:00:02 [ERROR]   STDERR:   File \"blender_generator.py\", line 5, in <module>\n"
           "12:00:02 [ERROR]   STDERR: ValueError: wall 17 has no thickness\n")
    monkeypatch.setattr(project_api, "_run_child", _fake_build(returncode=1, stderr=log)[0])
    job = project_api.JOBS.create(project, "generate")
    project_api._run_generation(job, project, {})

    assert job.status == "FAILED"
    assert "wall 17 has no thickness" in job.error
    assert "Traceback" not in job.error and "12:00:02" not in job.error
    with open(_output(project_api, project, "model.glb"), "rb") as fh:
        assert fh.read() == b"glTF v1 model.glb", "the working model is untouched"

    manifest = client.get(f"/api/projects/{project}").json()
    assert manifest["stage"] == "generated" and manifest["has_model"] is True
    assert manifest["last_job"]["status"] == "FAILED"
    assert "wall 17" in manifest["last_job"]["error"]
    # The whole log is kept for the bug report, and is downloadable.
    served = client.get(f"/api/projects/{project}/files/build.log")
    assert served.status_code == 200 and "wall 17 has no thickness" in served.text


def test_a_rebuild_replaces_every_output_together(api, monkeypatch):
    _client, project_api, _ = api
    project = _project(project_api)
    monkeypatch.setattr(project_api, "_run_child", _fake_build(
        ("model.glb", "scene.blend", "walkthrough.mp4", "glb_validation.json"), marker=b"v1 ")[0])
    job = project_api.JOBS.create(project, "generate")
    project_api._run_generation(job, project, {"skip_render": False})
    assert project_api.load_manifest(project)["outputs"] == [
        "model.glb", "scene.blend", "walkthrough.mp4"]

    # The second build renders no video. The first build's video shows the
    # first model, so it must not survive as if it were the second's.
    monkeypatch.setattr(project_api, "_run_child",
                        _fake_build(("model.glb", "scene.blend"), marker=b"v2 ")[0])
    job = project_api.JOBS.create(project, "generate")
    project_api._run_generation(job, project, {})
    assert job.status == "COMPLETED", job.error

    assert project_api.load_manifest(project)["outputs"] == ["model.glb", "scene.blend"]
    assert not os.path.exists(_output(project_api, project, "walkthrough.mp4"))
    assert not os.path.exists(_output(project_api, project, "glb_validation.json"))
    with open(_output(project_api, project, "model.glb"), "rb") as fh:
        assert fh.read() == b"glTF v2 model.glb"


def test_a_build_that_writes_no_model_is_a_failure(api, monkeypatch):
    _client, project_api, _ = api
    project = _project(project_api)
    monkeypatch.setattr(project_api, "_run_child", _fake_build(("scene.blend",))[0])
    job = project_api.JOBS.create(project, "generate")
    project_api._run_generation(job, project, {})

    assert job.status == "FAILED" and "no model.glb" in job.error
    assert not os.path.exists(_output(project_api, project, "scene.blend"))
    assert project_api.load_manifest(project)["stage"] == "analysed"


def test_generation_without_blender_says_how_to_fix_it(api, monkeypatch):
    client, project_api, _ = api
    project = _project(project_api)
    monkeypatch.setattr(project_api, "_blender_available", lambda: False)
    started = []
    monkeypatch.setattr(project_api, "_run_child", lambda *a, **k: started.append(1))

    job = project_api.JOBS.create(project, "generate")
    project_api._run_generation(job, project, {})

    assert job.status == "FAILED"
    assert "blender.org" in job.error and "ARCHX3D_BLENDER" in job.error
    assert started == [], "nothing was launched"


def test_a_failed_reanalysis_keeps_the_reviewed_scene(api, monkeypatch):
    _client, project_api, _ = api
    project = _project(project_api)
    data = os.path.join(project_api.project_dir(project), "data")
    before = {name: open(os.path.join(data, name), "rb").read()
              for name in ("building.json", "geometry.json", "scene_graph.json", "review.json")}

    def broken(*args, **kwargs):
        raise RuntimeError("furnishing blew up")

    monkeypatch.setattr(project_api, "_write_empty_review", broken)
    job = project_api.JOBS.create(project, "analyse")
    project_api._run_analysis(job, project, {"wall_height": 2.4})

    assert job.status == "FAILED" and "furnishing blew up" in job.error
    after = {name: open(os.path.join(data, name), "rb").read() for name in before}
    assert after == before, "the new walls were not left beside the old furniture"
    manifest = project_api.load_manifest(project)
    assert manifest["stage"] == "analysed"
    assert manifest["analysis_options"]["wall_height"] == 3.0
    assert manifest["last_job"]["status"] == "FAILED"
    assert not os.path.exists(os.path.join(project_api.project_dir(project), ".work"))


# ---------------------------------------------------------------------------
# Cancelling
# ---------------------------------------------------------------------------

#: A child that starts a grandchild and then both sleep — the shape of
#: main.py starting Blender. Each writes its pid so the test can check both.
_TREE = (
    "import os, subprocess, sys, time\n"
    "root = sys.argv[1]\n"
    "open(os.path.join(root, 'parent.pid'), 'w').write(str(os.getpid()))\n"
    "child = subprocess.Popen([sys.executable, '-c', "
    "\"import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(120)\", "
    "os.path.join(root, 'child.pid')])\n"
    "time.sleep(120)\n"
)


def _alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                             capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def test_cancelling_a_build_stops_the_whole_process_tree(api, monkeypatch, tmp_path):
    client, project_api, _ = api
    project = _project(project_api)
    real_run_child = project_api._run_child
    with monkeypatch.context() as patch:
        patch.setattr(project_api, "_run_child", _fake_build(marker=b"v1 ")[0])
        job = project_api.JOBS.create(project, "generate")
        project_api._run_generation(job, project, {})

    pids = tmp_path / "pids"
    pids.mkdir()

    def run_tree(job, command, **kwargs):
        return real_run_child(job, [sys.executable, "-c", _TREE, str(pids)], **kwargs)

    monkeypatch.setattr(project_api, "_run_child", run_tree)
    started = client.post(f"/api/projects/{project}/generate", json={}).json()
    job = project_api.JOBS.get(started["job_id"])

    deadline = time.time() + 30
    while not (pids / "child.pid").exists() and time.time() < deadline:
        time.sleep(0.05)
    time.sleep(0.2)
    parent, child = (int((pids / name).read_text()) for name in ("parent.pid", "child.pid"))
    assert _alive(parent) and _alive(child)

    response = client.post(f"/api/jobs/{job.id}/cancel")
    assert response.status_code == 200
    _wait(job, 30)

    assert job.status == "CANCELLED" and job.error is None
    deadline = time.time() + 10
    while (_alive(parent) or _alive(child)) and time.time() < deadline:
        time.sleep(0.1)
    assert not _alive(parent), "main.py's stand-in was killed"
    assert not _alive(child), "and so was the process it had started"

    # The project is exactly as the last successful build left it.
    with open(_output(project_api, project, "model.glb"), "rb") as fh:
        assert fh.read() == b"glTF v1 model.glb"
    manifest = project_api.load_manifest(project)
    assert manifest["stage"] == "generated"
    assert manifest["last_job"]["status"] == "CANCELLED"
    assert not os.path.exists(os.path.join(project_api.project_dir(project), ".work"))
    assert not project_api._GENERATION_LOCK.locked(), "the build queue was released"

    # Cancelling again, or cancelling nothing, is harmless.
    assert client.post(f"/api/jobs/{job.id}/cancel").json()["status"] == "CANCELLED"
    assert client.post("/api/jobs/nope/cancel").status_code == 404


def test_a_queued_build_can_be_cancelled_while_it_waits(api, monkeypatch):
    client, project_api, _ = api
    project = _project(project_api)
    started = []
    monkeypatch.setattr(project_api, "_run_child", lambda *a, **k: started.append(1))

    project_api._GENERATION_LOCK.acquire()
    try:
        job_id = client.post(f"/api/projects/{project}/generate", json={}).json()["job_id"]
        job = project_api.JOBS.get(job_id)
        deadline = time.time() + 10
        while "Waiting" not in job.message and time.time() < deadline:
            time.sleep(0.05)
        assert "Waiting for another build" in job.message
        client.post(f"/api/jobs/{job_id}/cancel")
        _wait(job, 10)
    finally:
        project_api._GENERATION_LOCK.release()

    assert job.status == "CANCELLED"
    assert started == [], "it never reached Blender"
    assert not project_api._GENERATION_LOCK.locked()


def test_a_timed_out_child_is_killed_with_everything_it_started(api, tmp_path):
    _client, project_api, _ = api
    pids = tmp_path / "pids"
    pids.mkdir()
    job = project_api.Job(id="t", project_id="", kind="generate")

    with pytest.raises(subprocess.TimeoutExpired):
        project_api._run_child(job, [sys.executable, "-c", _TREE, str(pids)],
                               cwd=str(tmp_path), timeout=3)

    parent, child = (int((pids / name).read_text()) for name in ("parent.pid", "child.pid"))
    deadline = time.time() + 10
    while (_alive(parent) or _alive(child)) and time.time() < deadline:
        time.sleep(0.1)
    assert not _alive(parent) and not _alive(child)


# ---------------------------------------------------------------------------
# Projects persist, can be renamed, and can really be deleted
# ---------------------------------------------------------------------------


def test_projects_and_their_state_survive_a_restart(api, monkeypatch):
    client, project_api, _ = api
    project = _project(project_api)
    monkeypatch.setattr(project_api, "_run_child", _fake_build()[0])
    job = project_api.JOBS.create(project, "generate")
    project_api._run_generation(job, project, {})
    client.patch(f"/api/projects/{project}", json={"name": "  Lakeside   house "})

    # "Restart": everything held in memory is gone; only the disk remains.
    monkeypatch.setattr(project_api, "JOBS", project_api.JobRegistry())
    project_api._MANIFEST_LOCKS.clear()

    listed = client.get("/api/projects").json()["projects"]
    assert [p["project_id"] for p in listed] == [project]
    assert listed[0]["name"] == "Lakeside house"
    assert listed[0]["stage"] == "generated" and listed[0]["has_model"] is True

    detail = client.get(f"/api/projects/{project}").json()
    assert detail["last_job"]["status"] == "COMPLETED"
    assert detail["location"] == project_api.project_dir(project)
    assert [f["name"] for f in detail["files"]] == ["model.glb", "scene.blend"]
    assert client.get(f"/api/projects/{project}/model.glb").content == b"glTF model.glb"
    # The viewer link made before the restart still opens the same model.
    assert client.get(f"/api/jobs/{job.id}/model.glb").content == b"glTF model.glb"
    # And the reviewed scene is still there to edit or rebuild.
    assert client.get(f"/api/projects/{project}/review").status_code == 200


def test_an_unknown_job_is_never_answered_with_someone_elses_model(api, monkeypatch):
    client, project_api, tmp_path = api
    import server

    shared = tmp_path / "output"
    shared.mkdir()
    (shared / "model.glb").write_bytes(b"glTF the last one-shot build")
    monkeypatch.setattr(server, "OUTPUT_DIR", str(shared))

    response = client.get("/api/jobs/0123456789ab/model.glb")
    assert response.status_code == 404
    assert b"one-shot" not in response.content


def test_a_project_name_defaults_to_the_drawing_and_can_be_changed(api):
    client, project_api, _ = api
    project = _project(project_api, analysed=False)
    assert project_api.load_manifest(project)["name"] == "Apartment Plan"

    assert client.patch(f"/api/projects/{project}", json={"name": "   "}).status_code == 400
    assert client.patch(f"/api/projects/{project}", json={"name": 7}).status_code == 400
    assert client.patch(f"/api/projects/{project}", json={}).status_code == 400
    assert client.patch("/api/projects/nope/", json={"name": "x"}).status_code in (404, 405, 307)
    assert client.patch("/api/projects/a.b", json={"name": "x"}).status_code == 404

    renamed = client.patch(f"/api/projects/{project}", json={"name": "x" * 200}).json()
    assert renamed["name"] == "x" * 80
    assert project_api.load_manifest(project)["name"] == "x" * 80


def test_deleting_a_project_removes_its_files_and_only_its_files(api, monkeypatch):
    client, project_api, tmp_path = api
    doomed, kept = _project(project_api), _project(project_api)
    monkeypatch.setattr(project_api, "_run_child", _fake_build()[0])
    for project in (doomed, kept):
        job = project_api.JOBS.create(project, "generate")
        project_api._run_generation(job, project, {})
    outside = tmp_path / "keep.txt"
    outside.write_text("not a project")

    for hostile in ("..", "..%2F..", "..%5C..%5Ckeep.txt", "a.b", "%2E%2E"):
        assert client.delete(f"/api/projects/{hostile}").status_code in (400, 404, 405), hostile
    assert outside.read_text() == "not a project"
    assert sorted(os.listdir(project_api.PROJECTS_DIR)) == sorted([doomed, kept])

    response = client.delete(f"/api/projects/{doomed}")
    assert response.status_code == 200 and response.json() == {"deleted": doomed}
    assert not os.path.exists(project_api.project_dir(doomed))
    assert client.get(f"/api/projects/{doomed}").status_code == 404
    assert client.delete(f"/api/projects/{doomed}").status_code == 404
    assert [p["project_id"] for p in client.get("/api/projects").json()["projects"]] == [kept]
    assert os.path.isfile(_output(project_api, kept, "model.glb"))


def test_a_delete_that_cannot_finish_says_so_and_keeps_the_project_listed(api, monkeypatch):
    client, project_api, _ = api
    project = _project(project_api)
    real_rmtree = project_api.shutil.rmtree

    def held_open(path, ignore_errors=False, **kwargs):
        if os.path.basename(path) == "data":
            return  # as if a file inside were locked by another program
        return real_rmtree(path, ignore_errors=ignore_errors, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(project_api.shutil, "rmtree", held_open)
        response = client.delete(f"/api/projects/{project}")

    assert response.status_code == 409
    assert "in use" in response.json()["detail"]
    # Still a project: visible, and deletable once the file is released.
    assert os.path.isfile(os.path.join(project_api.PROJECTS_DIR, project, "manifest.json"))
    assert client.delete(f"/api/projects/{project}").status_code == 200
    assert not os.path.exists(project_api.project_dir(project))


# ---------------------------------------------------------------------------
# Small things
# ---------------------------------------------------------------------------


def test_generated_files_are_served_by_name_from_a_fixed_list(api, monkeypatch):
    client, project_api, _ = api
    project = _project(project_api)
    monkeypatch.setattr(project_api, "_run_child", _fake_build(
        ("model.glb", "scene.blend", "walkthrough.mp4"))[0])
    job = project_api.JOBS.create(project, "generate")
    project_api._run_generation(job, project, {"skip_render": False})

    video = client.get(f"/api/projects/{project}/files/walkthrough.mp4")
    assert video.status_code == 200 and video.headers["content-type"] == "video/mp4"
    assert video.headers["cache-control"] == "no-store"
    assert client.get(f"/api/projects/{project}/model.glb").headers["cache-control"] == "no-store"
    for name in ("manifest.json", "..%2Fmanifest.json", "scene_graph.json", "build.log.bak"):
        assert client.get(f"/api/projects/{project}/files/{name}").status_code == 404, name


def test_health_and_capabilities_report_the_version(api):
    client, project_api, _ = api
    from version import __version__

    assert client.get("/api/health").json()["version"] == __version__
    body = client.get("/api/capabilities").json()
    assert body["version"] == __version__
    assert body["storage"]["projects"] == project_api.PROJECTS_DIR
    assert body["limits"]["images_per_project"] == project_api.MAX_IMAGES_PER_PROJECT


def test_failure_summary_keeps_the_reason_and_drops_the_noise():
    import project_api

    assert "without saying why" in project_api._failure_summary("")
    assert project_api._failure_summary("plain text\nlast line") .endswith("last line")
    log = ("09:00:00 [INFO] ====\n"
           "09:00:01 [ERROR] Blender was not found. Searched:\n"
           "09:00:01 [ERROR]   - C:\\Program Files\\Blender Foundation\\Blender 5.0\\blender.exe\n"
           "09:00:01 [ERROR] Install Blender 4.2 or newer from https://www.blender.org/download/\n")
    summary = project_api._failure_summary(log)
    assert summary.startswith("Blender was not found.")
    assert "Install Blender 4.2" in summary and "09:00" not in summary and "[ERROR]" not in summary
    assert len(project_api._failure_summary("10:00:00 [ERROR] " + "x" * 5000)) <= 600


# ---------------------------------------------------------------------------
# Photographs leave the machine only with images, consent and a key
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("images, use_ai, key, expect_upload, reason", [
    (False, None, True, False, "no reference images"),
    (True, None, False, False, "no Gemini API key configured"),
    (True, False, True, False, "AI analysis switched off for this run"),
    (True, False, False, False, "AI analysis switched off for this run"),
    (True, None, True, True, "reference images analysed with Gemini"),
    (True, True, True, True, "reference images analysed with Gemini"),
])
def test_photographs_are_uploaded_only_with_images_consent_and_a_key(
        api, monkeypatch, images, use_ai, key, expect_upload, reason):
    _client, project_api, _ = api
    project = _project(project_api, analysed=False)
    if images:
        project_api.attach_images(project, [("room.jpg", b"jpeg bytes")])
    monkeypatch.setattr(project_api, "_ai_key_configured", lambda: key)

    launched = []

    def vision(job, command, *, cwd, env=None, timeout=None):
        """Stands in for scene_analyzer.py — the only step that uses the network."""
        launched.append(list(command))
        graph_path, review_path = command[command.index("--review-out") - 3], \
            command[command.index("--review-out") + 1]
        geometry_path = command[command.index("--review-out") - 4]
        project_api._write_empty_review(graph_path, review_path, geometry_path,
                                        {"wall_height": 3.0})
        return types.SimpleNamespace(returncode=0, stdout="[VISION] analysed", stderr="")

    monkeypatch.setattr(project_api, "_run_child", vision)
    options = {"wall_height": 3.0}
    if use_ai is not None:
        options["use_ai"] = use_ai
    job = project_api.JOBS.create(project, "analyse")
    project_api._run_analysis(job, project, options)

    assert job.status == "READY_FOR_REVIEW", job.error
    assert bool(launched) is expect_upload
    assert all("--use-ai" in command for command in launched)
    assert job.result["analysis"] == {
        "ai_used": expect_upload, "images_sent": 1 if expect_upload else 0, "reason": reason}
    said = " ".join(e["message"] for e in job.events)
    if expect_upload:
        assert "Sending 1 reference image(s) to Google Gemini" in said
        assert "drawing itself is not uploaded" in said
    else:
        assert "Gemini for analysis" not in said
        if images:
            assert "not sent anywhere" in said


def test_use_ai_must_be_a_boolean(api):
    client, project_api, _ = api
    project = _project(project_api, analysed=False)
    response = client.post(f"/api/projects/{project}/analyse", json={"use_ai": "yes"})
    assert response.status_code == 400 and "use_ai" in response.json()["detail"]
