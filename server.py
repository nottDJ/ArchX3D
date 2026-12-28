"""
ArchX3D — FastAPI Server
=========================
Bridge between the Next.js frontend (localhost:3000) and the local
Python/Blender procedural generation pipeline.

Endpoints (see the README for the full list):
  /api/projects/...    — the wizard: upload, analyse, review, edit, generate
  /api/jobs/{id}       — poll a background job; /stream follows it over SSE
  POST /api/generate   — Upload a .dxf file and run the full pipeline
  GET  /output/*       — Static file access to generated assets (model.glb, etc.)

Run:
  python -m uvicorn server:app --host 127.0.0.1 --port 8000
"""

import asyncio
import json
import os
import sys
import subprocess
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import Body, FastAPI, Request, UploadFile, File, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "modules"))
import credentials  # noqa: E402
import limits  # noqa: E402
import project_api  # noqa: E402
from child_process import child_command  # noqa: E402
from version import __version__  # noqa: E402

# ---------------------------------------------------------------------------
# Paths — resolved relative to this file so it works regardless of CWD
# ---------------------------------------------------------------------------
from app_paths import CODE_ROOT, DATA_ROOT, code_path, data_path, ensure_data_dirs  # noqa: E402

# Code and data are the same directory in a source checkout and different ones
# inside a frozen bundle; see modules/app_paths.py.
BASE_DIR = CODE_ROOT
UPLOAD_DIR = data_path("uploads")
OUTPUT_DIR = data_path("output")
PIPELINE_SCRIPT = code_path("main.py")

# Ensure required directories exist on startup
ensure_data_dirs()

# Put a saved API key into the environment before anything spawns a pipeline
# stage. Every stage reads GEMINI_API_KEY from its inherited environment, so
# doing this once here is what makes a key entered in the UI take effect
# without restarting the app or threading a credential through six subprocess
# invocations.
credentials.apply_to_environment()

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("ArchX3D-Server")

# ---------------------------------------------------------------------------
# FastAPI Application
# ---------------------------------------------------------------------------
app = FastAPI(
    title="ArchX3D API",
    description="Converts 2D DXF floor plans into 3D GLB models and walkthrough videos.",
    version=__version__,
)

# ---------------------------------------------------------------------------
# CORS — allow the Next.js dev server and the desktop shell through
# ---------------------------------------------------------------------------
#
# The desktop build is a webview, not a terminal: it enforces the same-origin
# policy, and its pages are served from Tauri's custom scheme rather than from
# this server. Without its origin here every request from the installed app
# fails CORS while the identical request from curl succeeds — which is exactly
# how this was missed until the app was opened.
#
# The server binds 127.0.0.1 only and a desktop instance spawns its own copy on
# a private port, so this list widens what a *local* page may call, not what
# the network may reach.
def _configured(name: str) -> List[str]:
    """A comma-separated environment list, for deliberate local overrides."""
    return [item.strip() for item in os.environ.get(name, "").split(",") if item.strip()]


#: Pages allowed to call this API from a browser or webview.
ALLOWED_ORIGINS = [
    "http://localhost:3000",    # Next.js dev server
    "http://127.0.0.1:3000",    # alternate loopback
    "http://tauri.localhost",   # desktop shell (Windows)
    "https://tauri.localhost",  # desktop shell (Windows, https scheme)
    "tauri://localhost",        # desktop shell (macOS/Linux)
    *_configured("ARCHX3D_ALLOWED_ORIGINS"),
]

#: Host names this server answers to. Loopback only, unless the operator
#: names more (``ARCHX3D_ALLOWED_HOSTS=192.168.1.20`` or ``*``).
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "::1", "tauri.localhost",
                 *_configured("ARCHX3D_ALLOWED_HOSTS")}

#: Ceiling on one request body. Twelve reference images at their individual
#: limit, or the largest drawing accepted, with room for multipart framing.
MAX_REQUEST_BYTES = max(
    project_api.MAX_DXF_BYTES,
    project_api.MAX_DRAWINGS_BYTES,
    project_api.MAX_IMAGE_BYTES * project_api.MAX_IMAGES_PER_PROJECT,
) + 4 * 1024 * 1024


@app.middleware("http")
async def local_requests_only(request: Request, call_next):
    """Refuse requests a web page on another site could make on its own.

    The API has no login: it trusts whoever can reach 127.0.0.1. That is the
    user's own machine — but it is also every web page the user has open,
    because a browser will happily send a request to localhost on a page's
    behalf. CORS stops such a page *reading* the answer; it does not stop the
    request being made, and an upload form posted across origins needs no
    preflight at all. So any site could start Blender builds or fill the disk
    with uploads just by being visited. Two checks close that:

    * ``Origin`` — set by the browser on every cross-origin request and not
      forgeable by a page. If it is present on a request that changes
      something, it must be one of this app's own origins. Programs that are
      not browsers (curl, the test suite, scripts) send none and are let
      through: they are already running on the machine.
    * ``Host`` — must be a loopback name. A hostile site can point a DNS name
      of its own at 127.0.0.1 and so become "same-origin" with this server
      (DNS rebinding); it cannot make the browser send ``Host: localhost``.
    """
    host = request.headers.get("host", "")
    if host.startswith("["):
        hostname = host[1:host.find("]")]
    else:
        hostname = host.rsplit(":", 1)[0]
    if "*" not in ALLOWED_HOSTS and hostname.lower() not in ALLOWED_HOSTS:
        return JSONResponse(status_code=403, content={
            "detail": "This server only answers on localhost. Set ARCHX3D_ALLOWED_HOSTS "
                      "to serve it under another name."})

    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin is not None and origin not in ALLOWED_ORIGINS:
            return JSONResponse(status_code=403, content={
                "detail": "Requests from this page are not allowed."})
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > MAX_REQUEST_BYTES:
            return JSONResponse(status_code=413, content={
                "detail": "The upload is larger than this server accepts (%d MB)."
                          % (MAX_REQUEST_BYTES // (1024 * 1024))})

    return await call_next(request)


# Added after the guard so that it is the outermost layer: a refusal from the
# guard still carries CORS headers, and the app's own pages can read the
# reason instead of seeing an opaque network error.
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Static file serving — exposes output/ at /output/*
# e.g. http://localhost:8000/output/model.glb
# ---------------------------------------------------------------------------
app.mount("/output", StaticFiles(directory=OUTPUT_DIR), name="output")

# Per-project uploads and results, so the wizard can show thumbnails and the
# viewer can load the generated model.
os.makedirs(project_api.PROJECTS_DIR, exist_ok=True)
app.mount("/projects", StaticFiles(directory=project_api.PROJECTS_DIR), name="projects")


# ---------------------------------------------------------------------------
# Generation Wizard API
# ---------------------------------------------------------------------------
#
# Step 1  POST   /api/projects                      create + upload the DXF, or several
#         POST   /api/projects/{id}/drawings        add a floor's drawing
#         PUT    /api/projects/{id}/drawings        order, name and remove them
# Step 2  POST   /api/projects/{id}/images          upload one or more images
# Step 3  POST   /api/projects/{id}/analyse         start analysis (background)
#         GET    /api/jobs/{job_id}                 poll progress
#         GET    /api/projects/{id}/review          detections for review
#         POST   /api/projects/{id}/edits           apply the user's decisions
# Step 4  POST   /api/projects/{id}/generate        build the Blender scene
# Step 5  GET    /api/projects/{id}/model.glb       the finished model


def _read_limited(stream, limit: int) -> Optional[bytes]:
    """Read an upload, or ``None`` once it is known to exceed ``limit``.

    Reads at most one chunk past the limit. ``read()`` with no argument pulled
    the whole upload into memory first and measured it afterwards, so the
    limit bounded what was *kept*, not what a request could make the server
    hold.
    """
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = stream.read(1024 * 1024)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)


def _busy(exc: Exception) -> HTTPException:
    return HTTPException(status_code=409, detail=str(exc))


@app.post("/api/projects", tags=["Wizard"])
def create_project(file: Optional[UploadFile] = File(default=None),
                   files: Optional[List[UploadFile]] = File(default=None)):
    """Step 1 — create a project from a DXF (or DWG) floor plan.

    ``file`` is the one drawing a project usually has. ``files`` are the
    drawings of a building issued one per floor; the answer then also lists
    the files that could not be stored, under ``rejected``.

    Sync, so FastAPI runs it in the threadpool: a DWG is converted during the
    upload (see ``project_api.attach_dxf``), which can take tens of seconds
    and must not hold the event loop.
    """
    uploads = [u for u in [file, *(files or [])] if u is not None]
    if not uploads:
        # The answer the route has always given to a request without a file.
        raise RequestValidationError([{
            "type": "missing", "loc": ("body", "file"), "msg": "Field required",
            "input": None}])
    if len(uploads) == 1:
        contents = _read_limited(uploads[0].file, project_api.MAX_DXF_BYTES)
        if contents is None:
            raise HTTPException(
                status_code=413,
                detail="the drawing exceeds the %d MB limit"
                       % (project_api.MAX_DXF_BYTES // (1024 * 1024)))
        manifest = project_api.create_project()
        try:
            manifest = project_api.attach_dxf(
                manifest["project_id"], uploads[0].filename or "plan.dxf", contents
            )
        except ValueError as exc:
            project_api.delete_project(manifest["project_id"])
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception:
            project_api.delete_project(manifest["project_id"])
            raise
    else:
        manifest = project_api.create_project()
        try:
            result = project_api.attach_drawings(
                manifest["project_id"],
                ((u.filename or "plan.dxf",
                  _read_limited(u.file, project_api.MAX_DXF_BYTES)) for u in uploads))
        except Exception:
            project_api.delete_project(manifest["project_id"])
            raise
        if not result["accepted"]:
            project_api.delete_project(manifest["project_id"])
            raise HTTPException(status_code=400, detail="; ".join(
                "%s: %s" % (r["filename"], r["reason"]) for r in result["rejected"]))
        manifest = {**result["manifest"], "rejected": result["rejected"]}

    log.info(f"Project {manifest['project_id']} created from {manifest['dxf']['filename']}"
             + (f" and {len(uploads) - 1} more" if len(uploads) > 1 else ""))
    return manifest


@app.post("/api/projects/{project_id}/drawings", tags=["Wizard"])
def add_drawings(project_id: str, files: List[UploadFile] = File(...)):
    """Step 1 — add drawings to a building issued as one file per floor.

    Each is read once on its own, and the manifest that comes back says which
    floor each file is, how that is known, and what is wrong with the set.
    """
    try:
        result = project_api.attach_drawings(
            project_id, ((u.filename or "plan.dxf",
                          _read_limited(u.file, project_api.MAX_DXF_BYTES)) for u in files))
    except project_api.ProjectBusyError as exc:
        raise _busy(exc)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    log.info(f"Project {project_id}: +{len(result['accepted'])} drawings, "
             f"{len(result['rejected'])} rejected")
    return result


@app.put("/api/projects/{project_id}/drawings", tags=["Wizard"])
def set_drawings(project_id: str, changes: Dict[str, Any] = Body(...)):
    """Step 1 — which drawings the building has and which floor each one is.

    Body: ``{"drawings": [{"filename", "floors", "include"}, ...]}``, bottom
    floor first. A drawing left out of the list is removed.
    """
    try:
        return project_api.set_drawings(project_id, changes.get("drawings"))
    except project_api.ProjectBusyError as exc:
        raise _busy(exc)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/projects/{project_id}/images", tags=["Wizard"])
def upload_images(project_id: str, files: List[UploadFile] = File(...)):
    """Step 2 — attach one or more reference images.

    Accepts a multi-select or a drag-and-drop of several files in one request.
    Rejected files are returned with reasons rather than dropped silently.
    """
    uploads = []
    for upload in files:
        contents = _read_limited(upload.file, project_api.MAX_IMAGE_BYTES)
        # An oversized file is handed on as one byte too many, so that it is
        # rejected by name beside the other reasons instead of failing the
        # whole batch.
        uploads.append((upload.filename or "image.jpg",
                        contents if contents is not None
                        else bytes(project_api.MAX_IMAGE_BYTES + 1)))
    try:
        result = project_api.attach_images(project_id, uploads)
    except project_api.ProjectBusyError as exc:
        raise _busy(exc)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    log.info(f"Project {project_id}: +{len(result['accepted'])} images, "
             f"{len(result['rejected'])} rejected")
    return result


@app.delete("/api/projects/{project_id}/images/{filename}", tags=["Wizard"])
def delete_image(project_id: str, filename: str):
    try:
        return project_api.remove_image(project_id, filename)
    except project_api.ProjectBusyError as exc:
        raise _busy(exc)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.get("/api/projects", tags=["Wizard"])
async def list_projects():
    """Every project in the projects directory, newest first.

    The authoritative index: the dashboard discovers projects from here, so a
    project survives the browser or WebView forgetting it ever existed.
    """
    return project_api.list_projects()


@app.get("/api/projects/{project_id}", tags=["Wizard"])
async def get_project(project_id: str):
    """One project: its manifest, where its files are, and any running job."""
    try:
        return project_api.describe_project(project_id)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.patch("/api/projects/{project_id}", tags=["Wizard"])
async def update_project(project_id: str, changes: Dict[str, Any] = Body(...)):
    """Rename a project. The name is stored with the project, on disk."""
    if "name" not in changes:
        raise HTTPException(status_code=400, detail="nothing to change: send a name")
    try:
        return project_api.rename_project(project_id, changes["name"])
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        status = 404 if "invalid project id" in str(exc) else 400
        raise HTTPException(status_code=status, detail=str(exc))


@app.delete("/api/projects/{project_id}", tags=["Wizard"])
def delete_project(project_id: str):
    """Permanently delete a project and every file in its folder."""
    try:
        project_api.delete_project(project_id)
    except project_api.ProjectBusyError as exc:
        raise _busy(exc)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except OSError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    log.info(f"Project {project_id} deleted")
    return {"deleted": project_id}


@app.post("/api/projects/{project_id}/analyse", tags=["Wizard"])
def analyse_project(project_id: str, options: Optional[Dict[str, Any]] = Body(default=None)):
    """Step 3 — run DXF extraction and vision analysis in the background.

    A project whose review has been edited answers 409 with ``code``
    ``review_edited`` unless ``replace_edits`` is true, so the user is asked
    before their edits are set aside.
    """
    try:
        job = project_api.start_analysis(project_id, options or {})
    except project_api.ReviewEditedError as exc:
        return JSONResponse(status_code=409, content={
            "detail": str(exc), "code": "review_edited"})
    except project_api.ProjectBusyError as exc:
        raise _busy(exc)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return job.to_dict()


@app.get("/api/jobs/{job_id}", tags=["Wizard"])
async def get_job(job_id: str):
    """Poll a background job. Used by both the analysis and generate steps."""
    job = project_api.JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return job.to_dict()


@app.post("/api/jobs/{job_id}/cancel", tags=["Wizard"])
def cancel_job(job_id: str):
    """Stop a running job. Its project is left as it was before the job began.

    Idempotent: cancelling a job that has already finished returns it as it
    is. The job reports ``CANCELLED`` once its processes have actually gone,
    which the client sees by polling or on the stream.
    """
    job = project_api.cancel_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    log.info(f"Job {job_id} cancel requested ({job.kind}, project {job.project_id})")
    return job.to_dict()


#: Statuses after which a job emits nothing further.
_TERMINAL_JOB_STATUSES = project_api.TERMINAL_STATUSES


@app.get("/api/jobs/{job_id}/stream", tags=["Wizard"])
async def stream_job(job_id: str, request: Request):
    """Follow a background job as Server-Sent Events.

    Each event's ``data`` is ``{"status", "message"}`` — one per entry in the
    job's event log. A new connection first replays the log from the start, so
    a client that connects late (or reconnects) sees the whole history, then
    follows the job until it reaches a terminal status and the stream ends.
    The same information as polling ``GET /api/jobs/{id}``, pushed.
    """
    job = project_api.JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")

    async def events():
        sent = 0
        idle = 0.0
        while True:
            # Read the status *before* the log: if the job finishes between
            # the two reads, the next pass still drains what it appended.
            finished = job.status in _TERMINAL_JOB_STATUSES
            pending = job.events[sent:]
            for event in pending:
                payload = {"status": event.get("status"), "message": event.get("message", "")}
                yield "data: %s\n\n" % json.dumps(payload)
            sent += len(pending)
            if finished and sent >= len(job.events):
                return
            if await request.is_disconnected():
                return
            await asyncio.sleep(0.25)
            idle = 0.0 if pending else idle + 0.25
            if idle >= 15.0:
                # A comment line: ignored by EventSource, but it keeps proxies
                # and the WebView from closing a quiet connection mid-build.
                idle = 0.0
                yield ": keep-alive\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@app.get("/api/jobs/{job_id}/model.glb", tags=["Wizard"])
async def get_job_model(job_id: str):
    """The model a job produced, for the viewer's ``?job_id=`` entry.

    A job's model is its project's. A job this process no longer holds — the
    app was restarted since — is traced through the project that recorded it
    as its last job. An id that belongs to nothing is a 404: it used to be
    answered with whatever ``output/model.glb`` the last one-shot build had
    left, which showed the user a building that was not theirs.
    """
    project_id = project_api.project_for_job(job_id)
    if project_id is None:
        raise HTTPException(
            status_code=404,
            detail="this job is no longer known; open the project from the dashboard")
    path = os.path.join(project_api.project_dir(project_id), "output", "model.glb")
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="model not generated yet")
    return _file(path, "model/gltf-binary", "model.glb")


@app.get("/api/projects/{project_id}/review", tags=["Wizard"])
def get_review(project_id: str):
    """Step 3 — everything the validation page renders."""
    try:
        return project_api.get_review(project_id)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/projects/{project_id}/review/restore", tags=["Wizard"])
def restore_review(project_id: str):
    """Bring back the edited review that the last analysis replaced.

    The current review takes its place, so restoring twice changes nothing.
    """
    try:
        return project_api.restore_previous_review(project_id)
    except project_api.ProjectBusyError as exc:
        raise _busy(exc)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/projects/{project_id}/edits", tags=["Wizard"])
def apply_edits(project_id: str, edits: Dict[str, Any] = Body(...)):
    """Step 3 — apply the user's corrections before generation."""
    try:
        return project_api.apply_review_edits(project_id, edits)
    except project_api.ProjectBusyError as exc:
        raise _busy(exc)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        # Malformed edits (a string where an object belongs, a missing field)
        # are the caller's error, not a missing project and not a crash.
        raise HTTPException(status_code=400, detail=f"invalid edits: {exc}")


@app.post("/api/projects/{project_id}/validate", tags=["Wizard"])
def validate_project(
    project_id: str, options: Optional[Dict[str, Any]] = Body(default=None)
):
    """Step 3 — deterministic re-check of the edited scene graph.

    Runs no model and no network call, so it is safe to invoke after every
    edit. Report-only unless ``apply_corrections`` is set; even then a locked
    object is never moved, and a hand-edited one is only moved when
    ``respect_user_edits`` is explicitly false.
    """
    options = options or {}
    try:
        return project_api.recheck_project(
            project_id,
            apply_corrections=bool(options.get("apply_corrections", False)),
            respect_user_edits=bool(options.get("respect_user_edits", True)),
        )
    except project_api.ProjectBusyError as exc:
        raise _busy(exc)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/projects/{project_id}/generate", tags=["Wizard"])
def generate_project(project_id: str, options: Optional[Dict[str, Any]] = Body(default=None)):
    """Step 4 — build the Blender scene from the reviewed graph."""
    try:
        job = project_api.start_generation(project_id, options or {})
    except project_api.ProjectBusyError as exc:
        raise _busy(exc)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return job.to_dict()


@app.get("/api/projects/{project_id}/model.glb", tags=["Wizard"])
async def get_model(project_id: str):
    """Step 5 — the generated model, for the browser viewer."""
    try:
        # Validated like every other project route: without it `..\..` in
        # the id reached any `<dir>/output/model.glb` outside projects/.
        root = project_api.project_dir(project_api._safe_project_id(project_id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    path = os.path.join(root, "output", "model.glb")
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="model not generated yet")
    return _file(path, "model/gltf-binary", "model.glb")


#: Deliverables a project may be asked for by name, and how they are served.
_PROJECT_FILES = {
    "model.glb": "model/gltf-binary",
    "scene.blend": "application/x-blender",
    "walkthrough.mp4": "video/mp4",
    "build.log": "text/plain; charset=utf-8",
}


@app.get("/api/projects/{project_id}/files/{name}", tags=["Wizard"])
async def get_project_file(project_id: str, name: str):
    """One of a project's generated files, from a fixed list of names."""
    if name not in _PROJECT_FILES:
        raise HTTPException(status_code=404, detail="no such file")
    try:
        root = project_api.project_dir(project_api._safe_project_id(project_id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    path = os.path.join(root, "output", name)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail=f"{name} has not been generated")
    return _file(path, _PROJECT_FILES[name], name)


def _file(path: str, media_type: str, filename: str) -> FileResponse:
    """A generated file, never served from a cache.

    Every build of a project is served from the same URL. Cached, the viewer
    reopened after a rebuild showed the previous model with nothing to say it
    was stale.
    """
    return FileResponse(path, media_type=media_type, filename=filename,
                        headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------
@app.get("/api/health", tags=["System"])
async def health_check():
    """Simple liveness probe."""
    return {"status": "ok", "service": "ArchX3D API", "version": __version__}


@app.get("/api/capabilities", tags=["System"])
def capabilities():
    """What this machine can do beyond reading DXF.

    DXF input always works. DWG needs an external converter and generation
    needs Blender; the UI reads this to say so up front rather than letting a
    user discover it from a failed upload or build.
    """
    from cad import dwg as cad_dwg
    from render.renderer import blender_executable

    blender = blender_executable()
    return {
        "version": __version__,
        "formats": [".dxf", ".dwg"] if cad_dwg.converter_status()["available"] else [".dxf"],
        "dwg": cad_dwg.converter_status(),
        "blender": {"available": bool(blender), "path": blender,
                    "help": None if blender else project_api.BLENDER_MISSING},
        # Where projects and their generated files are kept on this machine.
        "storage": {"projects": project_api.PROJECTS_DIR},
        "limits": {
            "drawing_bytes": project_api.MAX_DXF_BYTES,
            "drawings_bytes": project_api.MAX_DRAWINGS_BYTES,
            "image_bytes": project_api.MAX_IMAGE_BYTES,
            "images_per_project": project_api.MAX_IMAGES_PER_PROJECT,
        },
    }


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------
#
# The desktop app has no shell to export GEMINI_API_KEY from, so the key can be
# saved through the UI instead. See modules/credentials.py for the precedence
# rules and what this does and does not protect.
#
# The key is never sent back to the client — only whether one is configured,
# where it came from, and a masked hint identifying which key it is.


@app.get("/api/settings/api-key", tags=["System"])
async def get_api_key_status():
    """Whether a Gemini key is configured, and where it came from."""
    return credentials.status()


@app.put("/api/settings/api-key", tags=["System"])
async def put_api_key(payload: Dict[str, Any] = Body(...)):
    """Save a Gemini API key for this machine."""
    # `externally_set()`, not a live read of os.environ: the server exports the
    # effective key for its subprocesses, so os.environ is set either way once
    # a key has been saved here.
    if credentials.externally_set():
        raise HTTPException(
            status_code=409,
            detail=(
                "GEMINI_API_KEY is set in the environment and takes precedence. "
                "Unset it to manage the key from here."
            ),
        )
    try:
        credentials.save_key(payload.get("key", ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    log.info("Gemini API key saved (%s)", credentials.masked())
    return credentials.status()


@app.delete("/api/settings/api-key", tags=["System"])
async def delete_api_key():
    """Forget the saved key. Leaves an environment-supplied key alone."""
    try:
        credentials.clear_key()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    log.info("Gemini API key removed")
    return credentials.status()


# ---------------------------------------------------------------------------
# POST /api/generate — core pipeline endpoint
# ---------------------------------------------------------------------------
@app.post("/api/generate", tags=["Pipeline"])
def generate_model(file: UploadFile = File(...)):
    """
    Accept a .dxf (or .dwg) upload, run the ArchX3D pipeline, and return
    the path to the generated GLB model.

    Flow:
      1. Validate the uploaded file is a .dxf or .dwg
      2. Save to uploads/ with a unique timestamped name
      3. Invoke `python main.py <file> --skip-styling --skip-vision` via subprocess
         (main.py converts a DWG first; see modules/cad/dwg.py)
      4. Return the output paths on success, or a 500 on failure

    A plain ``def``, not ``async def``: the pipeline runs for minutes in a
    blocking ``subprocess.run``. Declared async, that call ran on the event
    loop itself and froze every other request — job polling included — for
    the whole build. FastAPI runs a sync endpoint in its threadpool instead.

    It also holds ``project_api._GENERATION_LOCK`` for the run: main.py writes
    the shared ``data/`` and ``output/``, which a wizard generation stages its
    project through, so the two must not overlap.
    """

    # --- 1. Validate file extension -------------------------------------------
    if not file.filename or not file.filename.lower().endswith((".dxf", ".dwg")):
        raise HTTPException(
            status_code=400,
            detail="Invalid file type. Only .dxf or .dwg files are accepted.",
        )

    # --- 2. Save uploaded file with a unique timestamped name -----------------
    # The client's filename is untrusted: only its last component is used, and
    # only filename-safe characters of that. Joined as given, a name such as
    # `x\..\..\..\evil.dxf` wrote the upload outside uploads/.
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_name = os.path.basename(file.filename.replace("\\", "/"))
    safe_name = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in base_name)
    safe_name = safe_name.lstrip(".") or "plan.dxf"
    saved_filename = f"{timestamp}_{safe_name}"
    saved_path = os.path.join(UPLOAD_DIR, saved_filename)

    try:
        contents = file.file.read()
        with open(saved_path, "wb") as f:
            f.write(contents)
        log.info(f"Saved upload: {saved_path} ({len(contents):,} bytes)")
    except Exception as e:
        log.error(f"Failed to save upload: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to save file: {e}")

    # --- 3. Run the pipeline via subprocess -----------------------------------
    #
    # We deliberately shell out instead of importing main.py directly.
    # Blender's `bpy` module manipulates global state and can crash if loaded
    # inside a live ASGI server.  subprocess isolates the entire Blender
    # context in its own process.
    #
    cmd = child_command(
        PIPELINE_SCRIPT,
        [
            saved_path,
            "--skip-styling",  # skip Gemini AI styling by default for speed
            # This endpoint takes a drawing and nothing else, so there are no
            # photographs of *this* building to analyse. Without the flag,
            # main.py fell back to the sample reference_images/ folder whenever
            # a Gemini key was configured: an unrelated interior was sent to
            # the API, minutes were added to the request, and the upload came
            # back furnished from someone else's room. Photographs go through
            # the wizard (/api/projects/{id}/images).
            "--skip-vision",
        ],
    )

    log.info(f"Launching pipeline: {' '.join(cmd)}")

    # Not registered with the job registry — this endpoint answers when the
    # build is done — but run through the same child runner as a wizard job,
    # so a timeout ends Blender as well as main.py instead of orphaning it.
    one_shot = project_api.Job(id="one-shot", project_id="", kind="generate")
    try:
        with project_api._GENERATION_LOCK:
            result = project_api._run_child(
                one_shot,
                cmd,
                # The writable root: in a frozen build the code root is a
                # read-only temp directory (see modules/app_paths.py).
                cwd=DATA_ROOT,
                timeout=limits.build_limit(video=True),
            )
    except subprocess.TimeoutExpired:
        log.error("Pipeline timed out (>%ss)", limits.build_limit(video=True))
        raise HTTPException(
            status_code=500,
            detail="Pipeline timed out. The model may be too complex.",
        )
    except Exception as e:
        log.error(f"Pipeline execution error: {e}")
        raise HTTPException(status_code=500, detail=f"Pipeline error: {e}")

    # --- 4. Evaluate result ---------------------------------------------------
    if result.returncode != 0:
        # Log the last 20 lines of stderr for debugging
        stderr_tail = "\n".join(result.stderr.strip().split("\n")[-20:])
        log.error(f"Pipeline FAILED (exit {result.returncode}):\n{stderr_tail}")
        return JSONResponse(
            status_code=500,
            content={
                "status": "error",
                "message": "Pipeline failed: %s" % project_api._failure_summary(result.stderr),
                "stderr": stderr_tail,
            },
        )

    # Pipeline succeeded — log stdout summary
    if result.stdout:
        for line in result.stdout.strip().split("\n")[-10:]:
            log.info(f"  pipeline | {line}")

    # Build response with all available output paths
    output_glb = "/output/model.glb"
    output_video = "/output/walkthrough.mp4"

    response_data = {
        "status": "success",
        "message": "Generation complete",
        "output_glb": output_glb,
    }

    # Conditionally include video path if it was generated
    video_path = os.path.join(OUTPUT_DIR, "walkthrough.mp4")
    if os.path.exists(video_path):
        response_data["output_video"] = output_video

    log.info(f"Pipeline complete — GLB ready at {output_glb}")
    return response_data


# ---------------------------------------------------------------------------
# Entry point (alternative to `uvicorn server:app`)
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn

    # Loopback only: the API has no authentication and starts Blender builds,
    # so it is not offered to the network by default. Pass --host to uvicorn
    # yourself if you mean to expose it.
    uvicorn.run(
        "server:app",
        host="127.0.0.1",
        port=8000,
        reload=True,
        log_level="info",
    )
